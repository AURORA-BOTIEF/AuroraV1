"""
PPT Batch Orchestrator Lambda Function

Automatically generates PowerPoint presentations for all lessons in a course
by coordinating multiple invocations of the StrandsInfographicGenerator.

This function:
1. Loads the course book from S3
2. Determines total lesson count
3. Creates a Step Functions execution to process lessons in batches
4. Each batch is processed independently to respect Lambda 15-minute timeout
5. Combines all PPT batches into a single final presentation
"""

import json
import boto3
import logging
import os
import re
import uuid
from datetime import datetime
from typing import Optional

s3_client = boto3.client('s3', region_name=os.environ.get('AWS_REGION', 'us-east-1'))
stepfunctions_client = boto3.client('stepfunctions', region_name=os.environ.get('AWS_REGION', 'us-east-1'))
lambda_client = boto3.client('lambda', region_name=os.environ.get('AWS_REGION', 'us-east-1'))

logger = logging.getLogger()
logger.setLevel(logging.INFO)

# Configuration
MAX_LESSONS_PER_BATCH_LIMIT = int(os.environ.get('MAX_LESSONS_PER_BATCH', '50'))  # Increased for HTML-First architecture
MAX_CONCURRENT_BATCHES = 2  # Step Functions concurrency
PPT_ORCHESTRATOR_STATE_MACHINE_ARN = os.environ.get(
    'PPT_ORCHESTRATOR_STATE_MACHINE_ARN',
    'arn:aws:states:us-east-1:746434296869:stateMachine:PptBatchOrchestrator'
)
INFOGRAPHIC_GENERATOR_FUNCTION = 'StrandsInfographicGenerator'


def sanitize_for_execution_name(project_name: str, max_length: int = 45) -> str:
    """
    Sanitize project folder name for use in Step Functions execution names.
    AWS Step Functions execution names can only contain:
    - Alphanumeric characters (a-z, A-Z, 0-9)
    - Hyphens (-)
    - Underscores (_)
    Spaces and other special characters are not allowed.
    """
    # Replace spaces with hyphens
    sanitized = project_name.replace(' ', '-')
    # Remove any characters that are not alphanumeric, hyphens, or underscores
    sanitized = re.sub(r'[^a-zA-Z0-9\-_]', '', sanitized)
    # Replace multiple consecutive hyphens with a single one
    sanitized = re.sub(r'-+', '-', sanitized)
    # Remove leading/trailing hyphens
    sanitized = sanitized.strip('-')
    # Truncate to max length
    if len(sanitized) > max_length:
        sanitized = sanitized[:max_length]
    return sanitized


def find_running_orchestration(sanitized_project: str, max_pages: int = 3) -> Optional[str]:
    """
    Return the ARN of a RUNNING ppt orchestration for this project, if any.

    Two concurrent orchestrations for the same project collide on the shared
    ``infographic_structure.json``: the late one fails with an
    ``incremental_merge_conflict`` (batch N cannot merge into a stale/complete
    structure). This guard prevents that race at the trigger.
    """
    prefix = f"ppt-orchestration-{sanitized_project}-"
    token = None
    for _ in range(max_pages):
        kwargs = {
            'stateMachineArn': PPT_ORCHESTRATOR_STATE_MACHINE_ARN,
            'statusFilter': 'RUNNING',
            'maxResults': 100,
        }
        if token:
            kwargs['nextToken'] = token
        try:
            resp = stepfunctions_client.list_executions(**kwargs)
        except Exception as e:
            logger.warning(f"⚠️ Could not list running executions for concurrency guard: {e}")
            return None
        for ex in resp.get('executions', []):
            if str(ex.get('name', '')).startswith(prefix):
                return ex.get('executionArn')
        token = resp.get('nextToken')
        if not token:
            break
    return None


def resolve_batch_size(requested_batch_size: Optional[int]) -> int:
    if requested_batch_size is None:
        return MAX_LESSONS_PER_BATCH_LIMIT
    try:
        size = int(requested_batch_size)
    except (TypeError, ValueError):
        return MAX_LESSONS_PER_BATCH_LIMIT
    if size <= 0:
        return 1
    if size > MAX_LESSONS_PER_BATCH_LIMIT:
        logger.warning(
            f"Requested batch size {size} exceeds limit {MAX_LESSONS_PER_BATCH_LIMIT}; capping to limit"
        )
        return MAX_LESSONS_PER_BATCH_LIMIT
    return size


def load_book_from_s3(course_bucket: str, project_folder: str, book_version_key: str = None, book_type: str = 'theory') -> tuple:
    """Load the course book from S3.
    
    Args:
        course_bucket: S3 bucket name
        project_folder: Project folder path
        book_version_key: Optional specific book version key (full S3 path)
        book_type: 'theory' or 'lab'
        
    Returns:
        tuple: (book_data (dict), book_key (str))
    """
    try:
        if book_version_key:
            # Use specific version provided
            book_key = book_version_key
            logger.info(f"📚 Loading specific book version from s3://{course_bucket}/{book_key}")
        else:
            # FIXED: Search ALL folders and pick the NEWEST book by LastModified date
            # This ensures we always use the most recent version regardless of folder
            possible_folders = [
                f"{project_folder}/{book_type}-book/",
                f"{project_folder}/book/",
                f"{project_folder}/versions/",
                f"{project_folder}/"
            ]
            
            all_book_files = []
            for folder in possible_folders:
                try:
                    response = s3_client.list_objects_v2(Bucket=course_bucket, Prefix=folder, Delimiter='/')
                    for obj in response.get('Contents', []):
                        key = obj['Key']
                        filename = key.split('/')[-1].lower()
                        if key.endswith('.json'):
                            if book_type == 'lab':
                                # For lab books, filename must contain 'lab'
                                is_match = 'lab' in filename
                            else:
                                # For theory books, filename must contain 'book' or 'course' and NOT contain 'lab'
                                is_match = ('book' in filename or 'course' in filename) and 'lab' not in filename
                            
                            if is_match:
                                all_book_files.append({
                                    'Key': key,
                                    'LastModified': obj.get('LastModified'),
                                    'Size': obj.get('Size', 0)
                                })
                                logger.info(f"   Found: {key} (modified: {obj.get('LastModified')}, size: {obj.get('Size', 0)})")
                except Exception as e:
                    logger.debug(f"Could not search {folder}: {e}")
                    continue
            
            if not all_book_files:
                raise ValueError(f"No book found in: {', '.join(possible_folders)}")
            
            # Sort by LastModified (newest first) to always use the latest version
            all_book_files.sort(key=lambda x: x.get('LastModified') or '', reverse=True)
            
            logger.info(f"📚 Found {len(all_book_files)} book candidates:")
            for idx, bf in enumerate(all_book_files[:3]):
                logger.info(f"   #{idx+1}: {bf['Key']} (modified: {bf.get('LastModified')}, size: {bf.get('Size')})")
            
            book_key = all_book_files[0]['Key']
            logger.info(f"✅ Selected NEWEST book: {book_key}")
        
        response = s3_client.get_object(Bucket=course_bucket, Key=book_key)
        book_data = json.loads(response['Body'].read().decode('utf-8'))
        return book_data, book_key
    except Exception as e:
        logger.error(f"❌ Error loading book: {str(e)}")
        raise


def calculate_batch_configuration(total_lessons: int, batch_size: int = MAX_LESSONS_PER_BATCH_LIMIT) -> list:
    """
    Calculate batch configuration for all lessons.
    
    Returns: List of dicts with lesson_start, lesson_end, batch_index
    """
    batches = []
    batch_index = 0
    
    for lesson_start in range(1, total_lessons + 1, batch_size):
        lesson_end = min(lesson_start + batch_size - 1, total_lessons)
        batches.append({
            'batch_index': batch_index,
            'lesson_start': lesson_start,
            'lesson_end': lesson_end,
            'total_lessons': total_lessons,
            'batch_size': lesson_end - lesson_start + 1
        })
        batch_index += 1
    
    return batches


PPT_MODES = ('direct', 'html')


def normalize_ppt_mode(value) -> str:
    """'direct' or 'html' as asked; anything else is '' (each batch then uses PPT_MODE or direct)."""
    mode = str(value or '').strip().lower()
    return mode if mode in PPT_MODES else ''


def create_ppt_batch_tasks(
    course_bucket: str,
    project_folder: str,
    batches: list,
    model_provider: str = 'bedrock',
    html_first: bool = True,
    book_version_key: str = None,
    book_type: str = 'theory',
    execution_id: str = None,
    course_duration_hours: float = None,
    ppt_mode: str = '',
) -> list:
    """Create Lambda invocation tasks for each batch."""
    tasks = []
    
    for batch in batches:
        task = {
            'batch_index': batch['batch_index'],
            'course_bucket': course_bucket,
            'project_folder': project_folder,
            'lesson_start': batch['lesson_start'],
            'lesson_end': batch['lesson_end'],
            'max_lessons_per_batch': batch['batch_size'],
            'total_lessons': batch['total_lessons'],
            'model_provider': model_provider,
            'html_first': html_first,  # NEW: Enable HTML-first architecture
            'timeout_seconds': 840,  # 14 minutes, leaves 1 min buffer before 900s hard limit
            'book_version_key': book_version_key,  # Pass specific version to use
            'book_type': book_type,  # 'theory' or 'lab'
            'execution_id': execution_id,
            'course_duration_hours': course_duration_hours,
            # 'direct' or 'html'; '' lets each batch fall back to PPT_MODE / direct.
            'ppt_mode': ppt_mode,
        }
        tasks.append(task)
    
    return tasks


def reset_html_first_infographic_artifacts(course_bucket: str, project_folder: str) -> None:
    """
    Remove prior HTML-first slide artifacts so a new orchestration starts clean.

    Prevents incremental merge from inheriting a completed/partial structure and
    dropping introduction slides when batches are re-run.
    """
    keys = [
        f"{project_folder}/infographics/infographic_structure.json",
        f"{project_folder}/infographics/infographic_final.html",
    ]
    for key in keys:
        try:
            s3_client.delete_object(Bucket=course_bucket, Key=key)
            logger.info(f"🗑️ Cleared prior slide artifact: s3://{course_bucket}/{key}")
        except Exception as e:
            logger.warning(f"⚠️ Could not delete {key}: {e}")


def lambda_handler(event, context):
    """
    Main handler for PPT batch orchestration.
    
    Input event:
    {
        "course_bucket": "crewai-course-artifacts",
        "project_folder": "251031-databricks-ciencia-datos",
        "model_provider": "bedrock",  # optional, defaults to bedrock
        "auto_combine": true  # optional, automatically combine PPTs at end
    }
    """
    try:
        logger.info("=" * 80)
        logger.info("🎨 PPT BATCH ORCHESTRATOR")
        logger.info("=" * 80)
        
        # Parse event - handle both API Gateway format and direct invocation
        body = {}
        try:
            raw_body = event.get('body')
            
            # handle base64 encoding
            if event.get('isBase64Encoded') and raw_body:
                import base64
                raw_body = base64.b64decode(raw_body).decode('utf-8')

            if isinstance(raw_body, str):
                if raw_body.strip():
                    body = json.loads(raw_body)
                else:
                    body = {}
            else:
                body = raw_body or event
        except Exception as e:
            logger.error(f"❌ Error parsing request body: {e}")
            body = {}
        
        # Parse input
        course_bucket = body.get('course_bucket')
        project_folder = body.get('project_folder')
        model_provider = body.get('model_provider', 'bedrock')
        html_first = body.get('html_first', True)
        user_email = body.get('user_email')  # Optional: for end-user notifications
        book_version_key = body.get('book_version_key')  # Specific book version to use
        book_type = body.get('book_type', 'theory')  # 'theory' or 'lab'
        course_duration_hours = body.get('course_duration_hours')
        # PPT method chosen in the dialog: 'direct' (default) or 'html' (earlier method).
        ppt_mode = normalize_ppt_mode(body.get('ppt_mode'))
        
        # HTML-first architecture: Invoke merger to compile final HTML presentation
        # Legacy architecture: Merge batches and convert to PPT
        auto_combine = body.get('auto_combine', True)
        
        if not course_bucket or not project_folder:
            return {
                'statusCode': 400,
                'headers': {
                    'Access-Control-Allow-Origin': '*',
                    'Access-Control-Allow-Headers': 'Content-Type',
                    'Access-Control-Allow-Methods': 'POST,OPTIONS',
                    'Content-Type': 'application/json'
                },
                'body': json.dumps({
                    'error': 'Missing required parameters: course_bucket, project_folder'
                })
            }
        
        logger.info(f"🚀 Starting PPT batch orchestration")
        logger.info(f"📚 Course: {project_folder} in {course_bucket}")
        if book_version_key:
            logger.info(f"📖 Using specific book version: {book_version_key}")
        else:
            logger.info(f"📖 Using auto-discovered book ({book_type})")
        
        # Load book to determine lesson count
        book_data, book_version_key = load_book_from_s3(course_bucket, project_folder, book_version_key, book_type)
        
        # Resolve course duration hours if not provided directly in request
        if course_duration_hours is None:
            cm = book_data.get('course_metadata') or {}
            bm = book_data.get('metadata') or {}
            course_duration_hours = cm.get('course_duration_hours') or bm.get('course_duration_hours')
            if course_duration_hours is None:
                dur_min = cm.get('total_duration_minutes') or cm.get('duration') or bm.get('total_duration_minutes')
                if dur_min:
                    try:
                        course_duration_hours = float(dur_min) / 60.0
                    except (TypeError, ValueError):
                        pass

            # If still None, look for outline YAML in S3
            if course_duration_hours is None:
                try:
                    import yaml
                    outline_prefix = f"{project_folder}/outline/"
                    outline_resp = s3_client.list_objects_v2(Bucket=course_bucket, Prefix=outline_prefix)
                    for obj in outline_resp.get('Contents', []):
                        if obj['Key'].endswith('.yaml') or obj['Key'].endswith('.yml'):
                            o_data = s3_client.get_object(Bucket=course_bucket, Key=obj['Key'])
                            outline_yaml = yaml.safe_load(o_data['Body'].read().decode('utf-8')) or {}
                            c_info = outline_yaml.get('course', outline_yaml)
                            dur_min = c_info.get('total_duration_minutes')
                            if dur_min:
                                course_duration_hours = float(dur_min) / 60.0
                                logger.info(f"⏱️ Discovered course_duration_hours={course_duration_hours}h from {obj['Key']}")
                                break
                except Exception as e:
                    logger.warning(f"Could not discover course duration from outline: {e}")

        if course_duration_hours is not None:
            logger.info(f"⏱️ Using course_duration_hours: {course_duration_hours}h")
        
        # Count total lessons - prefer top-level 'lessons' array (newer/more reliable format)
        # Fall back to counting from 'modules' for older books
        total_lessons = 0
        if 'lessons' in book_data and len(book_data.get('lessons', [])) > 0:
            total_lessons = len(book_data.get('lessons', []))
            logger.info(f"📖 Found {total_lessons} lessons in top-level array")
        else:
            # Fall back to counting from modules
            modules = book_data.get('modules', [])
            for module in modules:
                lessons_in_module = len(module.get('lessons', []))
                total_lessons += lessons_in_module
            logger.info(f"📖 Found {total_lessons} lessons across {len(modules)} modules")
        
        logger.info(f"📖 Total lessons in course: {total_lessons}")

        requested_batch_size = body.get('batch_size')
        batch_size = resolve_batch_size(requested_batch_size)
        logger.info(f"📦 Using batch size = {batch_size} lessons (env limit {MAX_LESSONS_PER_BATCH_LIMIT})")

        logger.info(f"🔧 Architecture: {'HTML-FIRST (new)' if html_first else 'JSON-based (legacy)'}")
        if html_first:
            logger.info(f"   ✅ HTML is FINAL OUTPUT (no PPT conversion)")
            logger.info(f"   ✅ auto_combine disabled (HTML-first doesn't need merging)")
        else:
            logger.info(f"   ⚠️  Legacy mode: Will generate JSON + PPT")
            logger.info(f"   ⚠️  auto_combine={auto_combine}")

        if total_lessons == 0:
            logger.info("📖 No theory lessons — generating lab slides from outline if present")
            batches = [{
                'batch_index': 0,
                'lesson_start': 1,
                'lesson_end': 0,
                'total_lessons': 0,
                'batch_size': 0,
            }]
        else:
            batches = calculate_batch_configuration(total_lessons, batch_size)
        num_batches = len(batches)
        
        logger.info(f"📦 Batch configuration:")
        for batch in batches:
            logger.info(f"   Batch {batch['batch_index']}: Lessons {batch['lesson_start']}-{batch['lesson_end']} ({batch['batch_size']} lessons)")

        # Check if existing partial structure is present in S3 and resume requested/possible
        resume_mode = body.get('resume', False)
        force_reset = body.get('force_reset', False)
        
        shared_structure_key = f"{project_folder}/infographics/infographic_structure.json"
        existing_structure = None
        
        if html_first and not force_reset:
            try:
                resp = s3_client.get_object(Bucket=course_bucket, Key=shared_structure_key)
                existing_structure = json.loads(resp['Body'].read().decode('utf-8'))
                logger.info(f"🔍 Found existing slide structure in S3: {len(existing_structure.get('slides', []))} slides, last_batch = {existing_structure.get('last_batch_index')}")
            except Exception:
                existing_structure = None
        
        if existing_structure and (resume_mode or existing_structure.get('completion_status') == 'partial'):
            logger.info("🔄 Resuming existing presentation generation without resetting S3 artifacts!")
            orchestration_execution_id = existing_structure.get('execution_id') or str(uuid.uuid4())[:8]
            last_batch_index = existing_structure.get('last_batch_index', -1)
            # Filter batches to only process remaining uncompleted batches
            batches = [b for b in batches if b['batch_index'] > last_batch_index]
            logger.info(f"📦 Resuming from batch {last_batch_index + 1} ({len(batches)} batches remaining)")
        else:
            orchestration_execution_id = str(uuid.uuid4())[:8]
            if html_first:
                reset_html_first_infographic_artifacts(course_bucket, project_folder)
                logger.info(f"🆔 Fresh HTML-first orchestration execution_id: {orchestration_execution_id}")
        
        # Create batch tasks
        ppt_batch_tasks = create_ppt_batch_tasks(
            course_bucket=course_bucket,
            project_folder=project_folder,
            batches=batches,
            model_provider=model_provider,
            html_first=html_first,  # Pass html_first to all batches
            book_version_key=book_version_key,  # Pass specific book version
            book_type=book_type,  # 'theory' or 'lab'
            execution_id=orchestration_execution_id,
            course_duration_hours=course_duration_hours,
            ppt_mode=ppt_mode,
        )
        
        # Prepare Step Functions execution input
        state_machine_input = {
            'course_bucket': course_bucket,
            'project_folder': project_folder,
            'model_provider': model_provider,
            'auto_combine': auto_combine,
            'ppt_batch_tasks': ppt_batch_tasks,
            'total_batches': num_batches,
            'total_lessons': total_lessons,
            'max_concurrent_batches': MAX_CONCURRENT_BATCHES,
            'book_version_key': book_version_key,  # Pass through for each batch
            'book_type': book_type,  # 'theory' or 'lab'
            'execution_id': orchestration_execution_id,
            'ppt_mode': ppt_mode,
        }
        
        # Add user_email for notifications
        state_machine_input['user_email'] = user_email or ""
        if user_email:
            logger.info(f"📧 User email for notifications: {user_email}")
        
        # Start Step Functions execution
        # AWS Step Functions execution name max length: 80 characters
        # Format: "ppt-orchestration-{project}-{timestamp}"
        # Reserve: 18 (prefix) + 1 (dash) + 15 (timestamp) + 1 (dash) = 35 chars
        # Available for project folder: 80 - 35 = 45 chars
        timestamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        max_project_length = 45
        # Sanitize project folder name (remove spaces and special characters)
        sanitized_project = sanitize_for_execution_name(project_folder, max_project_length)
        execution_name = f"ppt-orchestration-{sanitized_project}-{timestamp}"
        logger.info(f"Generated execution name: {execution_name} (from project: {project_folder})")

        # Concurrency guard: never start a second orchestration for the same project
        # while another one is RUNNING. Overlapping runs race on the shared
        # infographic_structure.json and the loser fails with 'incremental_merge_conflict'.
        # Pass "force": true to bypass (e.g. after confirming a run is hanging).
        if not body.get('force'):
            running_arn = find_running_orchestration(sanitized_project)
            if running_arn:
                logger.warning(
                    f"⛔ Refusing to start: orchestration already RUNNING for {project_folder} ({running_arn})"
                )
                return {
                    'statusCode': 409,
                    'headers': {
                        'Access-Control-Allow-Origin': '*',
                        'Access-Control-Allow-Headers': 'Content-Type',
                        'Access-Control-Allow-Methods': 'POST,OPTIONS',
                        'Content-Type': 'application/json'
                    },
                    'body': json.dumps({
                        'error': 'An orchestration for this project is already running',
                        'error_type': 'orchestration_in_progress',
                        'running_execution_arn': running_arn,
                        'message': 'Wait for the running orchestration to finish, or pass "force": true to start another one.'
                    })
                }

        try:
            sf_response = stepfunctions_client.start_execution(
                stateMachineArn=PPT_ORCHESTRATOR_STATE_MACHINE_ARN,
                name=execution_name,
                input=json.dumps(state_machine_input)
            )
            
            execution_arn = sf_response['executionArn']
            logger.info(f"✅ Step Functions execution started")
            logger.info(f"   Execution ARN: {execution_arn}")
            logger.info(f"   Name: {execution_name}")
            
            return {
                'statusCode': 202,  # Accepted
                'headers': {
                    'Access-Control-Allow-Origin': '*',
                    'Access-Control-Allow-Headers': 'Content-Type',
                    'Access-Control-Allow-Methods': 'POST,OPTIONS',
                    'Content-Type': 'application/json'
                },
                'body': json.dumps({
                    'message': f'PPT batch orchestration started',
                    'execution_arn': execution_arn,
                    'execution_name': execution_name,
                    'total_lessons': total_lessons,
                    'total_batches': num_batches,
                    'batch_size': batch_size,
                    'batches': [
                        {
                            'batch_index': b['batch_index'],
                            'lesson_start': b['lesson_start'],
                            'lesson_end': b['lesson_end']
                        }
                        for b in batches
                    ]
                })
            }
        
        except Exception as e:
            logger.error(f"❌ Error starting Step Functions execution: {str(e)}")
            raise
    
    except Exception as e:
        logger.error(f"❌ Error in PPT batch orchestrator: {str(e)}")
        return {
            'statusCode': 500,
            'headers': {
                'Access-Control-Allow-Origin': '*',
                'Access-Control-Allow-Headers': 'Content-Type',
                'Access-Control-Allow-Methods': 'POST,OPTIONS',
                'Content-Type': 'application/json'
            },
            'body': json.dumps({
                'error': str(e)
            })
        }
