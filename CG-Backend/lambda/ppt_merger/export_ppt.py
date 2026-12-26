import json
from datetime import datetime, timezone
import boto3
import os
import logging
import time
import urllib.parse
from html_to_ppt_styled import convert_html_to_pptx

import os
import sys

_LAMBDA_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _LAMBDA_ROOT not in sys.path:
    sys.path.insert(0, _LAMBDA_ROOT)

from ppt_quality import PptQualityError

# Configure logging
logger = logging.getLogger()
logger.setLevel(logging.INFO)

s3_client = boto3.client('s3')

def lambda_handler(event, context):
    """
    Export infographic to PowerPoint.
    
    Query Parameters:
        check_only=true: Skip generation, just return presigned URL if file exists
    
    Returns JSON with download_url for presigned S3 URL.
    """
    try:
        logger.info(f"Event: {json.dumps(event)}")

        path_params = event.get('pathParameters') or {}
        query_params = event.get('queryStringParameters') or {}

        # Get project folder and URL-decode it (API Gateway may pass it encoded)
        raw_project_folder = path_params.get('folder')
        project_folder = urllib.parse.unquote(raw_project_folder) if raw_project_folder else None

        logger.info(f"Raw folder: {raw_project_folder}, Decoded folder: {project_folder}")

        check_only = query_params.get('check_only', '').lower() == 'true'

        if not project_folder:
            return {
                'statusCode': 400,
                'headers': cors_headers(),
                'body': json.dumps({'error': 'Missing folder parameter'})
            }
            
        course_bucket = os.environ.get('COURSE_BUCKET', 'crewai-course-artifacts')
        filename = f"{project_folder}.pptx"
        ppt_key = f"{project_folder}/exports/{filename}"
        source_last_modified = _get_export_source_last_modified(course_bucket, project_folder)
        
        # Check-only mode: return URL if file exists (fast retry after timeout)
        if check_only:
            logger.info(f"Check-only mode: looking for {ppt_key}")
            try:
                try:
                    head = _wait_for_fresh_export(course_bucket, ppt_key, source_last_modified)
                except RuntimeError as e:
                    return {
                        'statusCode': 409,
                        'headers': cors_headers(),
                        'body': json.dumps({
                            'error': str(e),
                            'stale': True,
                        })
                    }
                size_bytes = head['ContentLength']
                
                presigned_url = s3_client.generate_presigned_url(
                    'get_object',
                    Params={
                        'Bucket': course_bucket,
                        'Key': ppt_key,
                        'ResponseContentDisposition': f'attachment; filename="{filename}"'
                    },
                    ExpiresIn=3600
                )
                
                logger.info(f"✅ File exists, returning presigned URL")
                return {
                    'statusCode': 200,
                    'headers': cors_headers(),
                    'body': json.dumps({
                        'download_url': presigned_url,
                        'filename': filename,
                        'size_bytes': size_bytes,
                        'cached': True
                    })
                }
            except s3_client.exceptions.ClientError as e:
                if e.response['Error']['Code'] == '404':
                    return {
                        'statusCode': 404,
                        'headers': cors_headers(),
                        'body': json.dumps({'error': 'PPT not found. Please generate it first.'})
                    }
                raise
        
        # Full generation mode
        # PPT directo desde la estructura (por defecto); la ruta HTML queda como
        # respaldo de la transición (?ppt_mode=html o PPT_MODE=html).
        try:
            pptx_bytes = _try_direct_export(s3_client, course_bucket, project_folder, query_params)
        except PptQualityError as qe:
            logger.error("PPT quality gate failed (direct): %s", qe)
            return {
                'statusCode': 422,
                'headers': cors_headers(),
                'body': json.dumps({
                    'error': 'PPT quality validation failed',
                    'quality_report': qe.report,
                }),
            }
        if pptx_bytes is not None:
            return _upload_and_presign(s3_client, course_bucket, ppt_key, filename, pptx_bytes, 'direct')

        html_key = f"{project_folder}/infographics/infographic_final.html"
        logger.info(f"Downloading HTML from {html_key}")
        
        try:
            html_obj = s3_client.get_object(Bucket=course_bucket, Key=html_key)
            html_content = html_obj['Body'].read().decode('utf-8')
        except s3_client.exceptions.NoSuchKey:
            logger.error(f"HTML file not found: {html_key}")
            return {
                'statusCode': 404,
                'headers': cors_headers(),
                'body': json.dumps({'error': 'Infographic HTML not found. Please generate it first.'})
            }

        book_data = _load_supplementary_data(s3_client, course_bucket, project_folder)

        # Convert to PPT
        logger.info("Converting HTML to PPT with style mapping...")
        try:
            pptx_bytes = convert_html_to_pptx(
                html_content,
                s3_client=s3_client,
                course_bucket=course_bucket,
                book_data=book_data,
            )
        except PptQualityError as qe:
            logger.error("PPT quality gate failed: %s", qe)
            return {
                'statusCode': 422,
                'headers': cors_headers(),
                'body': json.dumps({
                    'error': 'PPT quality validation failed',
                    'quality_report': qe.report,
                }),
            }
        
        # Upload PPT to S3
        logger.info(f"Uploading PPT to S3: {ppt_key} ({len(pptx_bytes)} bytes)")
        s3_client.put_object(
            Bucket=course_bucket,
            Key=ppt_key,
            Body=pptx_bytes,
            ContentType='application/vnd.openxmlformats-officedocument.presentationml.presentation',
            ContentDisposition=f'attachment; filename="{filename}"',
            CacheControl='no-cache'
        )
        
        # Generate presigned URL
        presigned_url = s3_client.generate_presigned_url(
            'get_object',
            Params={
                'Bucket': course_bucket,
                'Key': ppt_key,
                'ResponseContentDisposition': f'attachment; filename="{filename}"'
            },
            ExpiresIn=3600
        )
        
        logger.info(f"✅ PPT uploaded, presigned URL generated")
        
        return {
            'statusCode': 200,
            'headers': cors_headers(),
            'body': json.dumps({
                'download_url': presigned_url,
                'filename': filename,
                'size_bytes': len(pptx_bytes)
            })
        }

    except Exception as e:
        logger.error(f"Error exporting PPT: {str(e)}")
        import traceback
        logger.error(traceback.format_exc())
        return {
            'statusCode': 500,
            'headers': cors_headers(),
            'body': json.dumps({'error': str(e)})
        }
def _try_direct_export(s3_client, course_bucket, project_folder, query_params):
    """PPTX directo desde infographic_structure.json; None = usar la ruta HTML.

    Un PptQualityError se propaga: el control de calidad decide igual en las dos rutas.
    """
    from pptx_skills import resolver_modo

    structure_key = f"{project_folder}/infographics/infographic_structure.json"
    try:
        obj = s3_client.get_object(Bucket=course_bucket, Key=structure_key)
        structure = json.loads(obj['Body'].read().decode('utf-8'))
    except Exception as e:
        logger.warning(f"Direct export: structure not available ({e}); using HTML path")
        return None
    if resolver_modo(query_params, structure) != 'direct':
        return None
    try:
        from direct_pptx_builder import build_pptx_from_structure

        book_data = _load_supplementary_data(s3_client, course_bucket, project_folder) or {}
        horas = (book_data.get('course_metadata') or {}).get('course_duration_hours') or (
            book_data.get('metadata') or {}).get('course_duration_hours')
        if horas:
            structure.setdefault('course_metadata', {})['course_duration_hours'] = horas
        logger.info("Building PPT directly from structure (ppt_mode=direct)")
        return build_pptx_from_structure(structure, s3_client=s3_client, bucket=course_bucket)
    except PptQualityError:
        raise
    except Exception as e:
        logger.exception(f"Direct PPT build failed ({e}); falling back to HTML conversion")
        return None


def _upload_and_presign(s3_client, course_bucket, ppt_key, filename, pptx_bytes, ppt_mode):
    s3_client.put_object(
        Bucket=course_bucket,
        Key=ppt_key,
        Body=pptx_bytes,
        ContentType='application/vnd.openxmlformats-officedocument.presentationml.presentation',
        ContentDisposition=f'attachment; filename="{filename}"',
        CacheControl='no-cache'
    )
    presigned_url = s3_client.generate_presigned_url(
        'get_object',
        Params={
            'Bucket': course_bucket,
            'Key': ppt_key,
            'ResponseContentDisposition': f'attachment; filename="{filename}"'
        },
        ExpiresIn=3600
    )
    return {
        'statusCode': 200,
        'headers': cors_headers(),
        'body': json.dumps({
            'download_url': presigned_url,
            'filename': filename,
            'size_bytes': len(pptx_bytes),
            'ppt_mode': ppt_mode,
        })
    }


def _load_supplementary_data(s3_client, course_bucket, project_folder):
    """Load outline YAML and book JSON so the PPT converter can enrich
    module-title and lesson-title slides that were generated with older HTML."""
    import yaml

    result = {'outline_modules': [], 'book_modules': []}
    try:
        prefix = f"{project_folder}/outline/"
        resp = s3_client.list_objects_v2(Bucket=course_bucket, Prefix=prefix)
        yaml_keys = [o['Key'] for o in resp.get('Contents', []) if o['Key'].endswith('.yaml')]
        if yaml_keys:
            obj = s3_client.get_object(Bucket=course_bucket, Key=yaml_keys[0])
            outline = yaml.safe_load(obj['Body'].read().decode('utf-8'))
            result['outline_modules'] = outline.get('course', {}).get('modules', [])
            logger.info(f"Loaded outline with {len(result['outline_modules'])} modules")
    except Exception as e:
        logger.warning(f"Could not load outline YAML: {e}")

    try:
        book_key = f"{project_folder}/book/Generated_Course_Book_data.json"
        obj = s3_client.get_object(Bucket=course_bucket, Key=book_key)
        book = json.loads(obj['Body'].read().decode('utf-8'))
        result['book_modules'] = book.get('modules', [])
        result['metadata'] = book.get('metadata', {})
        result['special_sections'] = book.get('special_sections', [])
        logger.info(f"Loaded book data with {len(result['book_modules'])} modules")
    except Exception as e:
        logger.warning(f"Could not load book data JSON: {e}")
    return result


def _get_export_source_last_modified(course_bucket, project_folder):
    latest = None
    for key in (
        f"{project_folder}/infographics/infographic_final.html",
        f"{project_folder}/infographics/infographic_structure.json",
    ):
        try:
            head = s3_client.head_object(Bucket=course_bucket, Key=key)
            last_modified = head.get('LastModified')
            if last_modified and (latest is None or last_modified > latest):
                latest = last_modified
        except Exception as e:
            logger.warning(f"Could not read source timestamp for {key}: {e}")
    return latest


def _is_stale_export(ppt_last_modified, source_last_modified):
    if not ppt_last_modified or not source_last_modified:
        return False
    return ppt_last_modified < source_last_modified


def _wait_for_fresh_export(course_bucket, ppt_key, source_last_modified, max_attempts=6, delay_seconds=5):
    last_head = None
    for attempt in range(1, max_attempts + 1):
        head = s3_client.head_object(Bucket=course_bucket, Key=ppt_key)
        last_head = head
        ppt_last_modified = head.get('LastModified')
        if not _is_stale_export(ppt_last_modified, source_last_modified):
            return head
        logger.info(
            "Cached PPT is stale on attempt %s/%s (ppt=%s, source=%s)",
            attempt,
            max_attempts,
            _isoformat_utc(ppt_last_modified),
            _isoformat_utc(source_last_modified),
        )
        if attempt < max_attempts:
            time.sleep(delay_seconds)

    raise RuntimeError(
        f"PPT export is still stale after waiting (ppt={_isoformat_utc(last_head.get('LastModified') if last_head else None)}, "
        f"source={_isoformat_utc(source_last_modified)})"
    )


def _isoformat_utc(value):
    if not value:
        return None
    try:
        return value.astimezone(timezone.utc).isoformat()
    except Exception:
        return str(value)


def cors_headers():
    return {
        'Access-Control-Allow-Origin': '*',
        'Access-Control-Allow-Methods': 'GET,OPTIONS',
        'Access-Control-Allow-Headers': 'Content-Type,Authorization',
        'Content-Type': 'application/json'
    }

