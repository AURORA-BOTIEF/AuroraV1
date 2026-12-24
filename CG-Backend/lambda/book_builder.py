#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import sys
import json
import re
import yaml
import boto3
import time
import urllib.request
import urllib.error
from datetime import datetime
from botocore.exceptions import ClientError

def lambda_handler(event, context):
    """
    Lambda handler for building a complete book from generated content and images.

    Expected event format:
    {
        "course_bucket": "bucket-name",
        "project_folder": "250916-course-name-01",
        "lesson_keys": ["path/to/lesson1.md", "path/to/lesson2.md"],
        "image_mappings": {
            "lesson1.md": {
                "[VISUAL: diagram1]": "path/to/image1.png",
                "[VISUAL: diagram2]": "path/to/image2.png"
            }
        },
        "book_title": "Course Book Title",
        "author": "Author Name"
    }
    """
    try:
        print("--- Starting Book Builder ---")
        print(f"Event: {json.dumps(event, indent=2)}")

        # Handle API Gateway events where body is in event['body']
        if 'body' in event:
            if event.get('isBase64Encoded', False):
                import base64
                body = base64.b64decode(event['body']).decode('utf-8')
            else:
                body = event['body']
            request_data = json.loads(body)
        else:
            request_data = event

        # Extract parameters
        course_bucket = request_data.get('course_bucket')
        project_folder = request_data.get('project_folder')
        lesson_keys = request_data.get('lesson_keys', [])
        image_mappings = request_data.get('image_mappings', {})
        book_title = request_data.get('book_title', 'Generated Course Book')
        author = request_data.get('author', 'Aurora AI')
        model_provider = request_data.get('model_provider', 'bedrock')
        outline_s3_key = request_data.get('outline_s3_key')

        if not course_bucket:
            raise ValueError("course_bucket is required")
        if not project_folder:
            raise ValueError("project_folder is required")

        # Initialize S3 client
        s3_client = boto3.client('s3', region_name=os.getenv('AWS_DEFAULT_REGION', 'us-east-1'))

        # Load outline metadata and detect course language
        outline_data = load_outline_data(s3_client, course_bucket, outline_s3_key)
        is_spanish = detect_spanish_course(s3_client, course_bucket, outline_s3_key)
        module_term = "Capítulo" if is_spanish else "Module"

        # If no lesson_keys provided, auto-discover lessons from S3
        if not lesson_keys:
            print(f"Auto-discovering lessons in {project_folder}/lessons/")
            lessons_prefix = f"{project_folder}/lessons/"
            response = s3_client.list_objects_v2(
                Bucket=course_bucket,
                Prefix=lessons_prefix
            )

            if 'Contents' in response:
                lesson_keys = [obj['Key'] for obj in response['Contents'] if obj['Key'].endswith('.md')]
                print(f"Found {len(lesson_keys)} lesson files: {lesson_keys}")
            else:
                print(f"No lesson files found in {lessons_prefix}")
                lesson_keys = []

        # Normalize image_mappings: if it's a list of dicts, merge them into one dict
        print(f"DEBUG: image_mappings type: {type(image_mappings)}")
        print(f"DEBUG: image_mappings value: {json.dumps(image_mappings, default=str)[:500]}")
        
        if isinstance(image_mappings, list):
            print(f"✓ image_mappings is a list with {len(image_mappings)} items, merging...")
            merged_mappings = {}
            for idx, mapping_dict in enumerate(image_mappings):
                print(f"  - Batch {idx}: type={type(mapping_dict)}, keys={len(mapping_dict) if isinstance(mapping_dict, dict) else 'N/A'}")
                if isinstance(mapping_dict, dict):
                    merged_mappings.update(mapping_dict)
            image_mappings = merged_mappings
            print(f"✓ Merged result: {len(image_mappings)} total image mappings")
            print(f"DEBUG: Sample keys: {list(image_mappings.keys())[:5]}")
        else:
            print(f"  image_mappings is NOT a list, using as-is with {len(image_mappings) if isinstance(image_mappings, dict) else 0} mappings")
        
        # ALWAYS augment the provided mappings by scanning S3 (prompts/, then images/).
        # Rationale: partial/resumed executions only accumulate image mappings for the
        # batches they actually ran, so lessons generated in earlier runs would otherwise
        # keep their [VISUAL: ...] tags unresolved. Merging closes that gap idempotently.
        scanned_mappings = scan_s3_image_mappings(s3_client, course_bucket, project_folder)
        if scanned_mappings:
            if isinstance(image_mappings, dict) and image_mappings:
                added = 0
                for img_id, img_data in scanned_mappings.items():
                    if img_id not in image_mappings:
                        image_mappings[img_id] = img_data
                        added += 1
                print(f"✓ Merged {added} scanned mapping(s) into provided mappings")
            else:
                image_mappings = scanned_mappings
                print(f"✓ Built {len(image_mappings)} image mappings by scanning S3")
        else:
            print("No image mappings found on S3 to merge")

        print(f"Using {len(image_mappings) if isinstance(image_mappings, dict) else 0} image mappings for visual tag replacement")

        # Collect all lessons content and organize by module
        modules = {}  # module_number -> {'title': str, 'lessons': []}
        all_lessons = []

        # lesson_keys may be a list of strings (s3 keys) or list of objects with 's3_key'
        for entry in lesson_keys:
            # Normalize to s3_key string
            if isinstance(entry, dict):
                lesson_key = entry.get('s3_key') or entry.get('key') or entry.get('path')
            else:
                lesson_key = entry

            if not lesson_key:
                print(f"Skipping invalid lesson entry: {entry}")
                continue

            try:
                # Download lesson content
                response = s3_client.get_object(Bucket=course_bucket, Key=lesson_key)
                lesson_content = response['Body'].read().decode('utf-8')

                # Extract lesson title from filename or content
                lesson_filename = lesson_key.split('/')[-1]
                raw_title = extract_lesson_title(lesson_content, lesson_filename)

                # Extract module and lesson numbers from filename
                # Expected format: module-1-lesson-1-title.md or module-01-lesson-01-title.md
                module_num, lesson_num = extract_module_lesson_numbers(lesson_filename)
                
                # Normalize the title to remove incorrect "Lesson X.Y:" prefixes
                lesson_title = normalize_lesson_title(raw_title, lesson_num)
                lesson_title = normalize_spanish_terms(lesson_title, is_spanish)

                # Replace visual tags with images for this lesson
                processed_content = replace_visual_tags(lesson_content, image_mappings, course_bucket)
                processed_content = normalize_spanish_terms(processed_content, is_spanish)
                processed_content, bib_urls = extract_and_strip_bibliography(processed_content)
                processed_content = sanitize_resources_links_in_resources(processed_content)
                processed_content = strip_primary_lesson_heading(processed_content)

                lesson_data = {
                    'title': lesson_title,
                    'filename': lesson_filename,
                    'content': processed_content,
                    'word_count': len(processed_content.split()),
                    'module_number': module_num,
                    'lesson_number': lesson_num,
                    'ref_urls': bib_urls,
                }

                all_lessons.append(lesson_data)

                # Organize by module
                if module_num not in modules:
                    modules[module_num] = {
                        'title': f"{module_term} {module_num}",  # Will try to extract better title later
                        'lessons': []
                    }
                modules[module_num]['lessons'].append(lesson_data)

            except Exception as e:
                print(f"Warning: Failed to process lesson {lesson_key}: {e}")
                # continue processing remaining lessons instead of failing
                continue

        # Sort modules and lessons within each module
        sorted_modules = sorted(modules.items(), key=lambda x: x[0])
        for module_num, module_data in sorted_modules:
            module_data['lessons'].sort(key=lambda x: x['lesson_number'])

        # Try to extract module titles from first lesson of each module
        for module_num, module_data in sorted_modules:
            if module_data['lessons']:
                first_lesson = module_data['lessons'][0]
                # Look for module title in lesson content
                module_title = extract_module_title(first_lesson['content'], module_num, is_spanish)
                if module_title:
                    module_data['title'] = normalize_spanish_terms(module_title, is_spanish)

        # Build display lessons including mandatory module introduction and summary tab
        for module_num, module_data in sorted_modules:
            intro_title = "Introducción" if is_spanish else "Introduction"
            intro_content = generate_module_intro(module_num, module_data['title'], module_data['lessons'], is_spanish)
            summary_content = generate_module_summary(module_num, module_data['title'], module_data['lessons'], is_spanish)

            intro_lesson = {
                'title': intro_title,
                'filename': f"module-{module_num}-lesson-0-intro.md",
                'content': intro_content,
                'word_count': len(intro_content.split()),
                'module_number': module_num,
                'lesson_number': 0,
                'is_intro': True
            }

            summary_lesson = {
                'title': "Resumen del Capítulo" if is_spanish else "Chapter Summary",
                'filename': f"module-{module_num}-lesson-summary.md",
                'content': summary_content,
                'word_count': len(summary_content.split()),
                'module_number': module_num,
                'lesson_number': (module_data['lessons'][-1]['lesson_number'] + 1) if module_data['lessons'] else 1,
                'is_summary': True
            }

            module_data['display_lessons'] = [intro_lesson] + module_data['lessons'] + [summary_lesson]

        # Generate hierarchical table of contents
        toc_lines = []
        for module_num, module_data in sorted_modules:
            toc_lines.append(f"\n## {module_data['title']}")
            for lesson in module_data.get('display_lessons', module_data['lessons']):
                if lesson.get('is_intro'):
                    toc_lines.append(f"  - {lesson['title']}")
                elif lesson.get('is_summary'):
                    toc_lines.append(f"  - {lesson['title']}")
                else:
                    toc_lines.append(f"  - {module_num}.{lesson['lesson_number']}: {lesson['title']}")
        
        toc_title = "Tabla de Contenido" if is_spanish else "Table of Contents"
        toc_content = f"# {toc_title}\n" + "\n".join(toc_lines) + "\n\n---\n\n"

        # Generate book front matter
        total_lessons = len(all_lessons)
        front_matter = generate_front_matter(book_title, author, total_lessons)

        # Build course introduction from outline
        course_intro_content = generate_course_introduction(outline_data, is_spanish)

        # Combine all content with module hierarchy
        full_book_content = front_matter
        if course_intro_content:
            full_book_content += course_intro_content + "\n\n---\n\n"
        full_book_content += toc_content

        for module_num, module_data in sorted_modules:
            # Add module header
            full_book_content += f"\n\n# {module_data['title']}\n\n"
            full_book_content += "---\n\n"

            module_urls = collect_urls_for_module(module_data.get('lessons', []))
            
            # Add module introduction + lessons within this module
            for lesson in module_data.get('display_lessons', module_data['lessons']):
                if lesson.get('is_intro'):
                    full_book_content += f"## {lesson['title']}\n\n"
                elif lesson.get('is_summary'):
                    summary_title = f"Resumen del Capítulo {module_num}" if is_spanish else f"Chapter {module_num} Summary"
                    full_book_content += f"## {summary_title}\n\n"
                else:
                    full_book_content += f"## {module_num}.{lesson['lesson_number']}: {lesson['title']}\n\n"
                full_book_content += lesson['content']
                full_book_content += "\n\n---\n\n"

            ref_block = format_chapter_references_section(module_urls, model_provider, is_spanish)
            if ref_block:
                full_book_content += ref_block + "\n\n---\n\n"

        # Add book statistics
        total_words = sum(lesson['word_count'] for lesson in all_lessons)
        stats_content = f"""## Book Statistics

- **Total Modules**: {len(modules)}
- **Total Lessons**: {len(all_lessons)}
- **Total Words**: {total_words}
- **Average Words per Lesson**: {total_words // len(all_lessons) if all_lessons else 0}
- **Generated on**: {datetime.now().strftime('%Y-%m-%d %H:%M:%S UTC')}
- **Generated by**: Aurora AI Course Generator

---
"""

        full_book_content += stats_content

        # Add end-of-course glossary
        glossary_entries = extract_glossary_entries(
            sorted_modules, is_spanish=is_spanish, max_entries=80, outline_data=outline_data
        )
        glossary_content = format_glossary_section(glossary_entries, is_spanish)
        full_book_content += glossary_content

        # Save the complete book to S3
        book_filename = f"{project_folder}/book/{book_title.replace(' ', '_')}_complete.md"
        s3_client.put_object(
            Bucket=course_bucket,
            Key=book_filename,
            Body=full_book_content.encode('utf-8'),
            ContentType='text/markdown'
        )

        # Also save as JSON for easier frontend consumption
        special_sections = []
        if course_intro_content and course_intro_content.strip():
            special_sections.append({
                'section_type': 'course_intro',
                'title': 'Introducción del Curso' if is_spanish else 'Course Introduction',
                'content': course_intro_content.strip()
            })
        special_sections.append({
            'section_type': 'glossary',
            'title': 'Glosario' if is_spanish else 'Glossary',
            'content': (glossary_content or '').strip() or generate_default_glossary(is_spanish)
        })

        course_info = outline_data.get('course', outline_data) if outline_data else {}
        total_duration_minutes = course_info.get('total_duration_minutes')
        try:
            dur_val = float(total_duration_minutes) if total_duration_minutes else 0.0
            course_duration_hours = (dur_val / 60.0) if dur_val > 0 else None
        except (TypeError, ValueError):
            course_duration_hours = None

        course_metadata = {
            'title': course_info.get('title', book_title),
            'description': course_info.get('description', ''),
            'audience': course_info.get('audience', []),
            'prerequisites': course_info.get('prerequisites', []),
            'learning_outcomes': course_info.get('learning_outcomes', []),
            'level': course_info.get('level', ''),
            'duration': total_duration_minutes,
            'total_duration_minutes': total_duration_minutes,
            'course_duration_hours': course_duration_hours,
            'language': course_info.get('language', 'es' if is_spanish else 'en')
        }

        book_json = {
            'metadata': {
                'title': book_title,
                'author': author,
                'generated_at': datetime.now().isoformat(),
                'total_modules': len(modules),
                'total_lessons': len(all_lessons),
                'total_words': total_words,
                'total_duration_minutes': total_duration_minutes,
                'course_duration_hours': course_duration_hours,
                'course_introduction': course_intro_content,
                'course_glossary': glossary_content,
                'project_folder': project_folder
            },
            'course_metadata': course_metadata,
            'modules': [
                {
                    'module_number': module_num,
                    'module_title': module_data['title'],
                    'lessons': module_data.get('display_lessons', module_data['lessons'])
                }
                for module_num, module_data in sorted_modules
            ],
            'special_sections': special_sections,
            's3_key': book_filename,
            'bucket': course_bucket
        }

        # Artículo legible por máquina para el DeckBuilder (y para revisión).
        glossary_key = f"{project_folder}/book/glosario.json"
        s3_client.put_object(
            Bucket=course_bucket,
            Key=glossary_key,
            Body=json.dumps(
                {
                    "terminos": glossary_entries,
                    "total": len(glossary_entries),
                    "por_fuente": {
                        "temario": sum(1 for e in glossary_entries if e["fuente"] == "temario"),
                        "leccion": sum(1 for e in glossary_entries if e["fuente"] == "leccion"),
                    },
                },
                ensure_ascii=False,
                indent=2,
            ).encode("utf-8"),
            ContentType="application/json",
        )

        book_json_key = f"{project_folder}/book/{book_title.replace(' ', '_')}_data.json"
        s3_client.put_object(
            Bucket=course_bucket,
            Key=book_json_key,
            Body=json.dumps(book_json, indent=2, ensure_ascii=False),
            ContentType='application/json'
        )

        response = {
            "statusCode": 200,
            "message": f"Successfully built book '{book_title}' with {len(all_lessons)} lessons",
            "book_title": book_title,
            "book_s3_key": book_filename,
            "book_json_key": book_json_key,
            "course_bucket": course_bucket,
            "project_folder": project_folder,
            "module_count": len(modules),
            "lesson_count": len(all_lessons),
            "total_words": total_words
            # Note: book_content removed to avoid States.DataLimitExceeded error
            # Full book content is already saved to S3 at book_s3_key and book_json_key
        }

        print(f"--- Book Builder Complete ---")
        print(f"Generated book: {book_filename}")
        print(f"Modules included: {len(modules)}")
        print(f"Lessons included: {len(all_lessons)}")

        # Check if this is a Step Functions invocation (no 'body' in event) or API Gateway (has 'body')
        # Step Functions passes parameters directly, API Gateway wraps them in 'body'
        is_step_functions = 'body' not in event
        
        if is_step_functions:
            # Return data directly for Step Functions (no API Gateway wrapper)
            return response
        else:
            # Return API Gateway response format
            return {
                "statusCode": 200,
                "headers": {
                    "Content-Type": "application/json",
                    "Access-Control-Allow-Origin": "*",
                    "Access-Control-Allow-Headers": "Content-Type,X-Amz-Date,Authorization,X-Api-Key,X-Amz-Security-Token",
                    "Access-Control-Allow-Methods": "OPTIONS,POST"
                },
                "body": json.dumps(response)
            }

    except Exception as e:
        error_msg = f"Error in book building: {str(e)}"
        print(f"ERROR: {error_msg}")
        return {
            "statusCode": 500,
            "headers": {
                "Content-Type": "application/json",
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Headers": "Content-Type,X-Amz-Date,Authorization,X-Api-Key,X-Amz-Security-Token",
                "Access-Control-Allow-Methods": "OPTIONS,POST"
            },
            "body": json.dumps({
                "error": error_msg,
                "request_id": context.aws_request_id if context else "unknown"
            })
        }

def detect_spanish_course(s3_client, course_bucket, outline_s3_key):
    """Spanish by default; English only when outline metadata explicitly requests English."""
    if not outline_s3_key:
        return True

    try:
        response = s3_client.get_object(Bucket=course_bucket, Key=outline_s3_key)
        outline_text = response['Body'].read().decode('utf-8')
        outline_data = yaml.safe_load(outline_text) or {}
        course_info = outline_data.get('course', outline_data)
        language = str(course_info.get('language', outline_data.get('language', ''))).strip().lower()
        if not language:
            return True
        if language.startswith('en') or 'english' in language or 'inglés' in language or 'ingles' in language:
            return False
        return True
    except Exception as e:
        print(f"Warning: Could not detect course language from outline: {e}")
        return True


def load_outline_data(s3_client, course_bucket, outline_s3_key):
    """Load outline structure from S3 when available."""
    if not outline_s3_key:
        return {}

    try:
        response = s3_client.get_object(Bucket=course_bucket, Key=outline_s3_key)
        outline_text = response['Body'].read().decode('utf-8')
        return yaml.safe_load(outline_text) or {}
    except Exception as e:
        print(f"Warning: Could not load outline data: {e}")
        return {}


def normalize_spanish_terms(content: str, is_spanish: bool) -> str:
    """Normalize terms for Spanish theory books: Module/Módulo->Capítulo, Lesson->Lección."""
    if not is_spanish or not content:
        return content

    updated = content
    updated = re.sub(r'\b(M[oó]dulo|Module)\b', 'Capítulo', updated, flags=re.IGNORECASE)
    updated = re.sub(r'\bLesson\b', 'Lección', updated, flags=re.IGNORECASE)
    return updated


_BIB_SECTION_HEADER = re.compile(
    r'^##\s*(Bibliograf[ií]a|Referencias\s+Bibliográficas|Bibliography|References)\s*$',
    re.MULTILINE | re.IGNORECASE,
)


def extract_and_strip_bibliography(content: str) -> tuple[str, list[str]]:
    """Extract per-lesson bibliography URLs (but no longer strips the section)."""
    if not content:
        return '', []

    urls: list[str] = []

    for m in _BIB_SECTION_HEADER.finditer(content):
        rest = content[m.end():]
        nxt = re.search(r'^##\s+\S', rest, re.MULTILINE)
        block_len = nxt.start() if nxt else len(rest)
        block = rest[:block_len]
        for raw_u in re.findall(r'https?://[^\s\)\]\>\"\']+', block):
            u = raw_u.rstrip('.,);')
            if u not in urls:
                urls.append(u)

    return content, urls


_url_reach_cache: dict[str, bool] = {}


def _check_url_reachable(url: str, timeout: float = 5.0) -> bool:
    """GET-based reachability (HEAD alone fails on many CDNs). Cached per process."""
    u = url.strip().rstrip('.,);')
    if not u.lower().startswith(('http://', 'https://')):
        return False
    if u in _url_reach_cache:
        return _url_reach_cache[u]
    ua = (
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
        '(KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36'
    )
    ok = False
    try:
        req = urllib.request.Request(u, headers={'User-Agent': ua})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ok = 200 <= int(resp.getcode()) < 400
    except urllib.error.HTTPError as e:
        ok = 200 <= int(e.code) < 400
    except Exception:
        ok = False
    _url_reach_cache[u] = ok
    return ok


_LEGACY_UNVERIFIED_MARK = re.compile(
    r'\s*\*\(enlace no verificado[^\)]*\)\*\s*',
    re.IGNORECASE,
)


def sanitize_resources_links_in_resources(content: str, max_checks: int = 20) -> str:
    """Under Recursos Adicionales: drop unreachable links (no footnotes). Bounded GET checks."""
    if not content:
        return content

    m = re.search(
        r'(^##\s*Recursos\s+Adicionales\s*$|^##\s*Additional\s+Resources\s*$|^##\s*Referencias\s+Bibliográficas\s*$|^##\s*Bibliographic\s+References\s*$)',
        content,
        re.MULTILINE | re.IGNORECASE,
    )
    if not m:
        return content

    rest = content[m.end():]
    nxt_sec = re.search(r'^##\s+\S', rest, re.MULTILINE)
    sec_body = rest[: nxt_sec.start()] if nxt_sec else rest

    sec_body = _LEGACY_UNVERIFIED_MARK.sub('', sec_body)

    checks_left = [max_checks]

    def reachable(raw_url: str) -> bool:
        u = raw_url.strip().rstrip('.,);')
        if checks_left[0] <= 0:
            return True  # budget exhausted: leave remaining URLs unchanged
        checks_left[0] -= 1
        return _check_url_reachable(u)

    md_link = re.compile(r'\[([^\]]+)\]\((https?://[^)]+)\)')

    def md_sub(mm: re.Match) -> str:
        label, url = mm.group(1).strip(), mm.group(2).strip()
        if reachable(url):
            return mm.group(0)
        return label if label else ''

    sec_body = md_link.sub(md_sub, sec_body)

    bare = re.compile(r'https?://[^\s\)\]\>\"\',\]]+')

    def bare_sub(bm: re.Match) -> str:
        raw = bm.group(0)
        url = raw.rstrip('.,);')
        if reachable(url):
            return raw
        return ''

    sec_body = bare.sub(bare_sub, sec_body)

    cleaned_lines: list[str] = []
    for line in sec_body.splitlines():
        s = line.strip()
        if re.match(r'^[-*]\s*$', s):
            continue
        cleaned_lines.append(line.rstrip())

    sec_body = '\n'.join(cleaned_lines)
    sec_body = re.sub(r'\n{3,}', '\n\n', sec_body).rstrip() + '\n'

    tail = rest[nxt_sec.start():] if nxt_sec else ''
    return content[: m.end()] + sec_body + tail


def collect_urls_for_module(lessons: list) -> list[str]:
    """Aggregate unique URLs from lesson bodies + extracted bibliography URLs."""
    seen = set()
    out = []
    url_re = re.compile(r'https?://[^\s\)\]\>\"\']+')

    for les in lessons:
        if les.get('is_intro') or les.get('is_summary'):
            continue
        for u in les.get('ref_urls') or []:
            u = u.rstrip('.,);')
            if u not in seen:
                seen.add(u)
                out.append(u)
        for raw in url_re.findall(les.get('content', '')):
            u = raw.rstrip('.,);')
            if u not in seen:
                seen.add(u)
                out.append(u)
    return out


def format_chapter_references_section(urls: list[str], model_provider: str, is_spanish: bool) -> str:
    """Single Referencias Bibliográficas block per chapter (THOR requirement)."""
    model_name = "OpenAI GPT-5" if str(model_provider).lower() == 'openai' else "Anthropic Claude Sonnet 4.6 (Amazon Bedrock)"
    if is_spanish:
        lines = ['## Referencias Bibliográficas', '']
        if urls:
            lines.extend(f'- {u}' for u in urls)
        else:
            lines.append(f'- Contenido elaborado con el modelo: {model_name}.')
    else:
        lines = ['## References', '']
        if urls:
            lines.extend(f'- {u}' for u in urls)
        else:
            lines.append(f'- Content developed using: {model_name}.')

    return '\n'.join(lines)


def normalize_lesson_title(title, lesson_num):
    """Normalize lesson title to use correct lesson numbering.
    
    Converts titles like:
    - "Lesson 1.6: Title" -> "Title"
    - "Lesson 2.3: Title" -> "Title"
    - "Lesson 1: Title" -> "Title"
    
    The lesson number will be added separately in the book structure.
    """
    import re
    
    # Remove "Lesson X.Y:" or "Lesson X:" patterns (in English and Spanish)
    patterns = [
        r'^Lesson\s+\d+\.\d+:\s*',  # Lesson 1.6:
        r'^Lesson\s+\d+:\s*',        # Lesson 1:
        r'^Lección\s+\d+\.\d+:\s*',  # Lección 1.6:
        r'^Lección\s+\d+:\s*',       # Lección 1:
        r'^\d+\.\d+\s*[:\-–]\s*',      # 1.1: (the book adds its own number)
    ]
    
    cleaned_title = title
    for pattern in patterns:
        cleaned_title = re.sub(pattern, '', cleaned_title, flags=re.IGNORECASE)
    
    return cleaned_title.strip()

def extract_lesson_title(content, filename):
    """Extract lesson title from content or filename."""
    # Try to find title in first heading
    lines = content.split('\n')
    for line in lines[:10]:  # Check first 10 lines
        if line.strip().startswith('# '):
            return line.strip()[2:].strip()

    # Fallback to filename
    return filename.replace('.md', '').replace('_', ' ').title()

def extract_module_lesson_numbers(filename):
    """Extract module and lesson numbers from filename.
    
    Expected formats:
    - module-1-lesson-1-title.md
    - module-01-lesson-01-title.md
    
    Returns: (module_num, lesson_num) as integers
    """
    import re
    
    # Pattern: module-X-lesson-Y (with optional leading zeros)
    pattern = r'module-(\d+)-lesson-(\d+)'
    match = re.search(pattern, filename.lower())
    
    if match:
        module_num = int(match.group(1))
        lesson_num = int(match.group(2))
        return module_num, lesson_num
    
    # Fallback: return 1, 1
    print(f"Warning: Could not extract module/lesson numbers from {filename}, using defaults")
    return 1, 1

def extract_module_title(lesson_content, module_num, is_spanish=False):
    """Try to extract module title from lesson content metadata or headings.
    
    Looks for patterns like:
    - **Module:** Title
    - Module X: Title
    - # Module X: Title
    """
    import re
    
    lines = lesson_content.split('\n')
    
    # Look in first 20 lines for module title
    for line in lines[:20]:
        # Pattern 1: **Module:** Title or **Módulo:** Title
        if re.match(r'\*\*M[oó]dulo:?\*\*', line, re.IGNORECASE):
            title = re.sub(r'\*\*M[oó]dulo:?\*\*\s*', '', line, flags=re.IGNORECASE).strip()
            if title:
                module_term = "Capítulo" if is_spanish else "Module"
                return f"{module_term} {module_num}: {title}"
        
        # Pattern 2: # Module X: Title
        match = re.match(r'#\s*M[oó]dulo\s+\d+:?\s*(.+)', line, re.IGNORECASE)
        if match:
            module_term = "Capítulo" if is_spanish else "Module"
            return f"{module_term} {module_num}: {match.group(1).strip()}"
    
    # Fallback
    module_term = "Capítulo" if is_spanish else "Module"
    return f"{module_term} {module_num}"


def strip_primary_lesson_heading(content: str) -> str:
    """Remove first H1 heading to avoid duplicated lesson title blocks in final book."""
    if not content:
        return content

    lines = content.splitlines()
    cleaned = []
    removed = False
    for line in lines:
        if not removed and re.match(r'^\s*#\s+.+', line):
            removed = True
            continue
        cleaned.append(line)

    cleaned_text = "\n".join(cleaned).lstrip()
    return cleaned_text if cleaned_text else content


def generate_module_intro(module_num: int, module_title: str, module_lessons: list, is_spanish: bool) -> str:
    """Generate contextual introduction section (internal lesson 0) for each module."""
    lesson_titles = [
        (f"{module_num}.{lesson.get('lesson_number')}: " if str(lesson.get('lesson_number') or '').isdigit() else '')
        + normalize_lesson_title(lesson.get('title', '').strip(), lesson.get('lesson_number'))
        for lesson in module_lessons if lesson.get('title')
    ]
    lesson_preview = "\n".join([f"- {title}" for title in lesson_titles]) if lesson_titles else "- (Sin lecciones definidas)"

    module_topics = extract_module_key_topics(module_lessons, is_spanish=is_spanish, max_items=6)
    topic_preview = "\n".join([f"- {topic}" for topic in module_topics]) if module_topics else lesson_preview

    module_objectives = extract_module_objectives(module_lessons, max_items=4)
    objectives_preview = "\n".join([f"- {obj}" for obj in module_objectives]) if module_objectives else "- Comprender y aplicar los contenidos del capítulo."

    if is_spanish:
        return f"""### Objetivos del capítulo

{objectives_preview}

### Información general

Este capítulo desarrolla de forma aplicada el tema **{module_title}**. A continuación se muestran los contenidos reales que se abordan en las lecciones del capítulo.

### Temas principales del capítulo

{topic_preview}

### Lecciones incluidas

{lesson_preview}
"""

    return f"""### Chapter objectives

{objectives_preview}

### General information

This chapter develops **{module_title}** through practical and conceptual progression. The sections below summarize the real content covered in this chapter.

### Main chapter topics

{topic_preview}

### Included lessons

{lesson_preview}
"""


def extract_takeaway_bullets_from_lesson(content: str, max_bullets: int = 8) -> list:
    """Collect bullets from ### Puntos Clave / Key Takeaways blocks."""
    if not content:
        return []
    lines = content.splitlines()
    in_section = False
    bullets = []
    pk_headers = frozenset({
        'puntos clave', 'key takeaways', 'key takeaway', 'takeaways', 'ideas clave', 'ideas principales',
    })
    for line in lines:
        line_st = line.strip()
        if re.match(r'^###\s+', line_st):
            title = re.sub(r'^###\s+', '', line_st).strip().lower().rstrip(':').strip()
            in_section = title in pk_headers
            continue
        if in_section:
            if re.match(r'^##\s+', line_st):
                break
            if re.match(r'^###\s+', line_st):
                break
            mb = re.match(r'^[-*]\s+(.+)$', line_st)
            if mb:
                bullets.append(mb.group(1).strip())
                if len(bullets) >= max_bullets:
                    break
    return bullets


def _dedupe_strings_preserve_order(items: list, max_n: int, min_len: int = 10) -> list:
    seen = set()
    out = []
    for x in items:
        if not isinstance(x, str):
            continue
        s = x.strip()
        if len(s) < min_len:
            continue
        key = re.sub(r'\s+', ' ', s.lower())
        if key in seen:
            continue
        seen.add(key)
        out.append(s)
        if len(out) >= max_n:
            break
    return out


def _format_lesson_title_run(titles: list, is_spanish: bool) -> str:
    clean = [t for t in titles if t and len(t.strip()) > 1]
    if not clean:
        return 'el contenido planificado para este capítulo' if is_spanish else 'the planned lessons for this chapter'
    if len(clean) == 1:
        return clean[0]
    if len(clean) == 2:
        return f'{clean[0]} y {clean[1]}' if is_spanish else f'{clean[0]} and {clean[1]}'
    sep = ', '
    conj = ' y ' if is_spanish else ', and '
    return sep.join(clean[:-1]) + conj + clean[-1]


def generate_module_summary(module_num: int, module_title: str, module_lessons: list, is_spanish: bool) -> str:
    """Chapter summary: reinforce learning with takeaways from lessons + topic map (not template headings)."""
    lessons = [
        l for l in module_lessons
        if not l.get('is_intro') and not l.get('is_summary')
    ]
    takeaways: list = []
    for les in lessons:
        takeaways.extend(extract_takeaway_bullets_from_lesson(les.get('content', '')))
        if len(takeaways) >= 24:
            break
    takeaways = _dedupe_strings_preserve_order(takeaways, 10, min_len=8)

    topics = extract_module_key_topics(module_lessons, is_spanish=is_spanish, max_items=10)
    titles = [les.get('title', '').strip() for les in lessons if les.get('title')]
    title_run = _format_lesson_title_run(titles, is_spanish)

    if is_spanish:
        lines = [
            f'Este resumen te ayuda a **recordar y aplicar** lo esencial de **{module_title}**.',
            '',
            f'Las lecciones de este capítulo abordan: {title_run}.',
            '',
        ]
        if takeaways:
            lines.extend([
                '### Ideas clave para reforzar tu aprendizaje',
                '',
                *[f'- {t}' for t in takeaways],
                '',
            ])
        lines.extend([
            '### Mapa de contenidos',
            '',
        ])
        if topics:
            lines.extend(f'- {t}' for t in topics)
        else:
            lines.append('- Consulta las lecciones del capítulo para repasar objetivos y práctica.')
        lines.append('')
        return '\n'.join(lines).strip() + '\n'

    lines = [
        f'This summary helps you **remember and apply** what matters in **{module_title}**.',
        '',
        f'Lessons in this chapter cover: {title_run}.',
        '',
    ]
    if takeaways:
        lines.extend([
            '### Key ideas to reinforce your learning',
            '',
            *[f'- {t}' for t in takeaways],
            '',
        ])
    lines.extend([
        '### Content map',
        '',
    ])
    if topics:
        lines.extend(f'- {t}' for t in topics)
    else:
        lines.append('- Review the chapter lessons for objectives and hands-on practice.')
    lines.append('')
    return '\n'.join(lines).strip() + '\n'


def generate_course_glossary(sorted_modules: list, is_spanish: bool, outline_data: dict | None = None) -> str:
    """Sección de glosario del book; el JSON de términos lo escribe el handler."""
    glossary_entries = extract_glossary_entries(
        sorted_modules, is_spanish=is_spanish, max_entries=80, outline_data=outline_data
    )
    glossary_title = "Glosario" if is_spanish else "Glossary"

    lines = [f"\n## {glossary_title}\n"]
    if not glossary_entries:
        lines.extend(generate_default_glossary_lines(is_spanish))
        return "\n".join(lines) + "\n"

    for entrada in glossary_entries:
        lines.append(f"- **{entrada['term']}**: {entrada['definition']}")

    return "\n".join(lines) + "\n"


def format_glossary_section(entries: list, is_spanish: bool) -> str:
    """Sección de glosario desde pares estructurados."""
    glossary_title = "Glosario" if is_spanish else "Glossary"
    lines = [f"\n## {glossary_title}\n"]
    if not entries:
        lines.extend(generate_default_glossary_lines(is_spanish))
        return "\n".join(lines) + "\n"
    for entrada in entries:
        lines.append(f"- **{entrada['term']}**: {entrada['definition']}")
    return "\n".join(lines) + "\n"


def generate_course_introduction(outline_data: dict, is_spanish: bool) -> str:
    """Create a course introduction section using metadata from the outline file."""
    if not outline_data:
        return ""

    course = outline_data.get('course', outline_data)
    title = course.get('title') or course.get('name') or ""
    description = course.get('description') or course.get('summary') or ""
    level = course.get('level') or course.get('difficulty') or ""
    audience = normalize_to_list(course.get('audience') or course.get('target_audience'))
    prerequisites = normalize_to_list(course.get('prerequisites'))
    objectives = normalize_to_list(
        course.get('objectives')
        or course.get('learning_objectives')
        or course.get('learning_outcomes')
        or course.get('learning outcomes')
        or outline_data.get('learning_outcomes')
        or outline_data.get('learning outcomes')
    )
    modules = course.get('modules') or outline_data.get('modules') or []

    agenda_items = []
    for idx, module in enumerate(modules, 1):
        module_title = module.get('title', f"{('Capítulo' if is_spanish else 'Module')} {idx}")
        agenda_items.append(f"{idx}. {module_title}")

    audience_text = "\n".join([f"- {item}" for item in audience]) if audience else ("- No especificada" if is_spanish else "- Not specified")
    prereq_text = "\n".join([f"- {item}" for item in prerequisites]) if prerequisites else ("- No especificado" if is_spanish else "- Not specified")
    objective_text = "\n".join([f"- {item}" for item in objectives]) if objectives else ("- No especificado" if is_spanish else "- Not specified")
    agenda_text = "\n".join(agenda_items) if agenda_items else ("- No especificado" if is_spanish else "- Not specified")

    if is_spanish:
        return f"""## Introducción del Curso

### Título del curso

{title or 'No especificado'}

### Descripción

{description or 'No especificada'}

### Nivel

{level or 'No especificado'}

### Audiencia

{audience_text}

### Prerrequisitos

{prereq_text}

### Objetivos

{objective_text}

### Temario

{agenda_text}
"""

    return f"""## Course Introduction

### Course title

{title or 'Not specified'}

### Description

{description or 'Not specified'}

### Level

{level or 'Not specified'}

### Audience

{audience_text}

### Prerequisites

{prereq_text}

### Objectives

{objective_text}

### Agenda

{agenda_text}
"""


def normalize_to_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str):
        value = value.strip()
        return [value] if value else []
    if isinstance(value, dict):
        items = []
        for k, v in value.items():
            text = f"{k}: {v}" if v else str(k)
            if text.strip():
                items.append(text.strip())
        return items
    return [str(value).strip()]


def extract_module_key_topics(module_lessons: list, is_spanish: bool, max_items: int = 6) -> list:
    """Extract key topic headings (H2/H3) from real module lesson content."""
    stop_words_es = {
        'objetivos de aprendizaje', 'introducción', 'resumen', 'puntos clave', 'próximos pasos',
        'recursos adicionales', 'referencias bibliográficas', 'bibliografía', 'metadatos', 'validación y pruebas', 'solución de problemas',
        'visión general del concepto', 'detalles técnicos', 'aplicación práctica',
        'información general', 'temas principales del capítulo', 'lecciones incluidas',
        # Secciones fijas de una lección de demostración: estructura, no temas.
        'referencia a la demostración del instructor', 'resumen de la demostración',
        'resultado esperado', 'resultados esperados', 'conceptos demostrados', 'referencias',
        'limpieza', 'objetivos del capítulo', 'mapa de contenidos',
    }
    stop_words_en = {
        'learning objectives', 'introduction', 'summary', 'key takeaways', "what's next",
        'additional resources', 'bibliographic references', 'bibliography', 'metadata', 'validation & testing', 'troubleshooting',
        'concept overview', 'technical details', 'practical application',
        'general information', 'main chapter topics', 'included lessons',
        'instructor demo reference', 'instructor demonstration reference', 'demo summary',
        'demonstration summary', 'expected result', 'expected results', 'concepts demonstrated',
        'references', 'cleanup', 'chapter objectives', 'content map',
    }
    stop_words = stop_words_es if is_spanish else stop_words_en

    topics = []
    seen = set()

    for lesson in module_lessons:
        content = lesson.get('content', '')
        for line in content.splitlines():
            match = re.match(r'^###?\s+(.+)$', line.strip())
            if not match:
                continue
            heading = match.group(1).strip().rstrip(':').strip()
            normalized = re.sub(r'\s+', ' ', heading.lower())
            if normalized in stop_words:
                continue
            if len(heading) < 3 or len(heading) > 90:
                continue
            if normalized not in seen:
                seen.add(normalized)
                topics.append(heading)
            if len(topics) >= max_items:
                return topics

    return topics


_OBJETIVOS_RE = re.compile(r'^#{2,4}\s+(?:objetivos|learning objectives|objectives)\b', re.IGNORECASE)
_SOLO_ENLACE_RE = re.compile(r'^\s*(?:\[[^\]]*\]\(\s*https?://[^)]*\)|https?://\S+)\s*\.?\s*$')


def _bullet_de_objetivo_valido(bullet: str) -> bool:
    """A chapter objective is a sentence, not a reference link or a bare URL."""
    if not (8 <= len(bullet) <= 160):
        return False
    if _SOLO_ENLACE_RE.match(bullet) or re.search(r'\]\(\s*https?://', bullet):
        return False
    return True


def extract_module_objectives(module_lessons: list, max_items: int = 4) -> list:
    """Objective bullets of the module's lessons.

    Bullets under an "Objetivos" / "Learning Objectives" heading come first; any
    other bullet is only a fallback. Reference links are never objectives (a
    chapter slide used to show "[Microsoft Learn: …](https://…)" as one).
    """
    en_objetivos: list = []
    otros: list = []
    for lesson in module_lessons:
        content = lesson.get('content', '')
        dentro = False
        for line in content.splitlines():
            if re.match(r'^#{1,6}\s', line.strip()):
                dentro = bool(_OBJETIVOS_RE.match(line.strip()))
                continue
            if re.match(r'^\s*[-*]\s+.+', line):
                bullet = re.sub(r'^\s*[-*]\s+', '', line).strip()
                if not _bullet_de_objetivo_valido(bullet):
                    continue
                destino = en_objetivos if dentro else otros
                if bullet not in destino:
                    destino.append(bullet)
    elegidos = en_objetivos or otros
    return elegidos[:max_items]


def _definicion_por_encabezado(contenido: str, titulo: str) -> str:
    """Párrafo explicativo bajo el encabezado que titula el tópico del temario.

    Las lecciones titulan sus secciones `` ## <tópico>`` y a continuación ponen un
    párrafo (``### Visión General del Concepto``). Eso es una definición real: se
    toma de ahí, no se inventa. Sin encabezado, vacío (el término se descarta o
    se infere del contenido con el validador normal).
    """
    limpio = clean_glossary_term(titulo)
    if not limpio or not contenido:
        return ""
    patron = re.compile(r"(?im)^\s*#{1,4}\s.*" + re.escape(limpio) + r".*$")
    coincidencia = patron.search(contenido)
    if not coincidencia:
        return ""
    # El bloque respira: ``## topico`` / ``### Visión General del Concepto`` / párrafo.
    # Los ``###`` internos se saltan; una ``## `` nueva o una cerca terminan.
    for salida in contenido[coincidencia.end():].splitlines():
        salida = salida.strip()
        if not salida:
            continue
        if re.match(r"^##\s+", salida):
            break  # se salió de la sección del tópico
        if salida.startswith("```") or salida.startswith("---"):
            break
        if re.match(r"^###\s", salida):
            continue  # etiqueta interna del bloque
        if re.match(r"^\s*[-*]\s", salida):
            continue  # lista de objetivos u otros puntos
        if len(salida) < 25:
            continue
        return salida
    return ""


def _termino_del_temario(titulo) -> str:
    """Tópico del temario a término aceptable: sin numeración, paréntesis ni ¿?.

    «Arquitectura de Docker (Cliente, Host, Registry)» → «Arquitectura de Docker»;
    «¿Qué es una imagen en Docker?» → «Imagen de Docker». La definición conserva
    el detalle; el término queda corto y buscable.
    """
    if not titulo:
        return ""
    texto = titulo.strip()
    texto = re.sub(r"[\(\(][^)]*\)", " ", texto)
    texto = texto.replace("¿", "").replace("?", "")
    texto = re.sub(r"^\s*\d+(?:[\.-]\d+)+\s*", " ", texto)
    texto = " ".join(texto.split())
    return texto.strip()


# Secciones de una demo: lo que el instructor muestra, no lo que el curso define.
_SECCION_DEMO_RE = re.compile(
    r"(?im)^#{2,3}\s+(?:resumen de la demostraci[oó]n|conceptos demostrados|"
    r"qu[eé] mostrar[áa] el instructor|demostraci[oó]n del instructor|"
    r"demonstration summary|what the instructor (?:will )?shows?)\b[^\n]*$"
)
_ETIQUETA_EN_VINETA_RE = re.compile(
    r"(?m)^\s*[-*+]\s+\*\*([^*\n]{2,80}?)\s*:?\s*\*\*\s*:?\s*([^\n]+)$"
)
# «… una tabla de ejemplo …», «… la cuenta de demostración …», «… que el
# instructor contrasta …»: the sentence points at what happens in the demo.
# «un agente toma las notas…» or «conviene cuando…» describe the term and stay.
_NARRA_EJEMPLO_RE = re.compile(
    r"(?i)\b(?:el instructor|la instructora|the instructor|de ejemplo|de muestra|"
    r"de (?:la )?demostraci[oó]n|en pantalla|on screen|sample|example|demo)\b"
)


def _ejemplos_de_demo(contenido: str) -> list:
    """Definitions of bold labels that, in a demo section, narrate an example.

    The rerun of 23/12/2026 put «Premium: el agente Analista compara los tiempos…»
    in the glossary. ``GLOSSARY_DEMO_EXAMPLES=1`` keeps them, as before.
    """
    if os.environ.get("GLOSSARY_DEMO_EXAMPLES") == "1" or not contenido:
        return []
    ejemplos = []
    for m in _SECCION_DEMO_RE.finditer(contenido):
        siguiente = re.search(r"(?m)^#{1,2}\s", contenido[m.end():])
        bloque = contenido[m.end(): m.end() + siguiente.start()] if siguiente else contenido[m.end():]
        for etiqueta in _ETIQUETA_EN_VINETA_RE.finditer(bloque):
            texto = clean_glossary_definition(etiqueta.group(2))
            # Only the first sentence becomes the definition: a later «el
            # instructor muestra…» does not make «se elige cuando…» an example.
            primera = re.split(r"(?<=[.!?])\s+", texto, maxsplit=1)[0]
            if _NARRA_EJEMPLO_RE.search(primera):
                ejemplos.append(primera)
    return ejemplos


def _es_ejemplo_de_demo(definicion: str, ejemplos: list) -> bool:
    clave = " ".join((definicion or "").lower().split())[:60]
    if not clave:
        return False
    return any(" ".join(e.lower().split()).startswith(clave) for e in ejemplos)


# ---------------------------------------------------------------------------
# Terms from the outline (rerun 23/12/2026, sixth run).
#
# Bold labels in the lessons («**Premium:** ilustra cómo…») kept entering the
# glossary as terms with example sentences as definitions. With an outline, the
# glossary now takes its terms from the outline only, and a term gets an entry
# only when the course text explains it. ``GLOSSARY_TERMS_FROM=lessons`` restores
# the earlier lesson-driven extraction.
# ---------------------------------------------------------------------------

# A sentence of the outline that forbids something does not name a course term.
_PROHIBICION_TEMARIO_RE = re.compile(
    r"(?i)^\s*(?:no\s+(?:usar|utilizar|se\s+debe|incluir|mencionar|recomendar)|"
    r"evitar|prohibido|do\s+not|don'?t|never|avoid)\b"
)
_TOKEN_NOMBRE_RE = re.compile(r"[A-ZÁÉÍÓÚÑ][\wÁÉÍÓÚÑáéíóúñü+#\-]*|[A-Z0-9][A-Z0-9+#\-]*|\d+")
# Capitalised words that only start a sentence or a title.
_INICIOS_DE_FRASE = {
    "como", "cuando", "que", "por", "para", "principios", "casos", "introduccion", "practica",
    "modulo", "demostracion", "presentacion", "al", "el", "la", "los", "las", "un", "una",
    "este", "esta", "estos", "estas", "en", "con", "de", "del", "mejores", "uso", "usos",
    "how", "when", "what", "why", "the", "a", "an", "introduction", "practice", "module",
    "demo", "lab", "using", "use", "best", "in", "with", "of", "for",
}
_MOD_LOWER = r"(?:de\s+(?!(?:los|las|una|unos|unas|sus)\b)[a-záéíóúñ]{3,}|[a-záéíóúñ]{3,}(?:os|as))"
_MOD_ANY = r"(?:" + _MOD_LOWER + r"|[A-ZÁÉÍÓÚÑ][\wáéíóúñ]+(?:\s+[A-ZÁÉÍÓÚÑ][\wáéíóúñ]+)?)"
# «los agentes gratuitos, de plantilla y Premium», «de agentes personalizados»
_COORDINACION_RE = re.compile(
    r"\b(?:los|las|unos|unas|de|sus)\s+([a-záéíóúñ]{4,}s)\s+("
    + _MOD_ANY + r"(?:\s*,\s*" + _MOD_ANY + r")*(?:\s+y\s+" + _MOD_ANY + r")?)"
)
_VERBOS_DEFINICION_ES = (
    "es", "son", "permite", "permiten", "sirve", "sirven", "ayuda", "ayudan", "consiste",
    "consisten", "se usa", "se usan", "se utiliza", "se utilizan", "se refiere", "define",
    "definen", "indica", "indican", "agiliza", "agilizan", "combina", "combinan", "reúne",
    "reúnen", "analiza", "analizan", "genera", "generan", "propone", "proponen", "organiza",
    "organizan", "produce", "producen", "prepara", "preparan", "sintetiza", "sintetizan",
    "configura", "configuran", "crea", "crean", "mejora", "mejoran", "busca", "buscan",
    "compara", "comparan", "resume", "resumen", "representa", "representan", "describe",
)
_VERBOS_DEFINICION_EN = (
    "is", "are", "lets", "let", "allows", "allow", "helps", "help", "refers to", "consists",
    "defines", "define", "combines", "gathers", "analyzes", "analyses", "generates", "suggests",
    "creates", "builds", "improves", "summarizes", "compares", "represents", "describes",
)


def _norm_glosario(texto: str) -> str:
    import unicodedata
    base = unicodedata.normalize("NFD", str(texto or ""))
    base = "".join(c for c in base if unicodedata.category(c) != "Mn").lower()
    return re.sub(r"[^a-z0-9+#]+", " ", base).strip()


def _textos_del_temario(temario: dict) -> list:
    """Titles, topics, lab titles and descriptions, description and outcomes."""
    textos = []
    for modulo in temario.get("modules") or ():
        if not isinstance(modulo, dict):
            continue
        for leccion in modulo.get("lessons") or ():
            if isinstance(leccion, dict):
                textos.append(leccion.get("title") or "")
                for topico in leccion.get("topics") or ():
                    textos.append(topico.get("title") if isinstance(topico, dict) else str(topico))
                    for sub in (topico.get("subtopics") or ()) if isinstance(topico, dict) else ():
                        textos.append(sub.get("title") if isinstance(sub, dict) else str(sub))
            else:
                textos.append(str(leccion))
        for actividad in modulo.get("lab_activities") or ():
            if isinstance(actividad, dict):
                textos.append(actividad.get("title") or "")
                textos.append(actividad.get("description") or "")
    textos.append(temario.get("description") or "")
    resultados = temario.get("learning_outcomes") or ()
    textos.extend(resultados if isinstance(resultados, (list, tuple)) else [str(resultados)])
    return [str(t) for t in textos if t]


def _frases_del_temario(texto: str) -> list:
    """Sentences of an outline text, without URLs, numbering or prohibitions."""
    texto = re.sub(r"https?://\S+", " ", texto or "")
    frases = []
    for frase in re.split(r"(?<=[.!?:;])\s+|\s*\n\s*", texto):
        frase = re.sub(r"^\s*(?:\d+(?:[.\-]\d+)*\.?|[-*•])\s+", "", frase).strip()
        if frase and not _PROHIBICION_TEMARIO_RE.search(frase):
            frases.append(frase)
    return frases


def _terminos_de_lecciones_en_el_temario(sorted_modules: list, temario: dict) -> list:
    """Terms the lessons mark (bold, headings) that the outline also names.

    «software libre» or «ruta absoluta» are defined in a lesson; they count as
    outline terms when the outline text names them.
    """
    texto_temario = " " + " ".join(
        _norm_glosario(f) for t in _textos_del_temario(temario) for f in _frases_del_temario(t)
    ) + " "
    terminos = []
    for _, module_data in sorted_modules:
        for lesson in (module_data or {}).get("lessons", []):
            contenido = lesson.get("content", "")
            candidatos = re.findall(r"\*\*([^*\n]{2,60}?)\s*:?\s*\*\*", contenido)
            candidatos += [m.group(1) for m in re.finditer(r"(?m)^#{2,3}\s+(.+?)\s*$", contenido)]
            for candidato in candidatos:
                termino = clean_glossary_term(candidato.strip().rstrip(":"))
                if not termino or len(termino.split()) > 5:
                    continue
                if any(f" {v} " in texto_temario for v in _variantes_de_termino(termino)):
                    terminos.append(termino)
    return terminos


def _terminos_del_temario(temario: dict) -> list:
    """Names the outline uses: products, features and named kinds of things.

    Capitalised runs («Agent Builder», «Prompt Coach», «Microsoft 365 Copilot Chat»)
    and the items of a coordinated noun phrase («los agentes gratuitos, de
    plantilla y Premium» → «agentes gratuitos», «agentes de plantilla», «Premium»).
    Sentences that forbid something are skipped («No usar Power Automate»).
    """
    vistos: dict = {}

    def agregar(termino: str) -> None:
        termino = " ".join(termino.split()).strip(" ,.;:")
        clave = _norm_glosario(termino)
        if len(clave) >= 3 and clave not in vistos:
            vistos[clave] = termino

    for texto in _textos_del_temario(temario):
        for frase in _frases_del_temario(texto):
            # Capitalised runs; the first word of a sentence is not a name by itself.
            tokens = [(m.group(0), m.start(), m.end()) for m in re.finditer(r"\S+", frase)]
            corrida: list = []

            def cerrar():
                if not corrida:
                    return
                palabras = [p for p, _ in corrida]
                if corrida[0][1] == 0 and _norm_glosario(palabras[0]) in _INICIOS_DE_FRASE:
                    palabras = palabras[1:]
                elif corrida[0][1] == 0 and len(palabras) == 1:
                    palabras = []
                while palabras and _norm_glosario(palabras[0]) in _INICIOS_DE_FRASE:
                    palabras = palabras[1:]
                if palabras and not (len(palabras) == 1 and palabras[0].isdigit()):
                    agregar(" ".join(palabras))
                corrida.clear()

            for indice, (palabra, _, _) in enumerate(tokens):
                limpia = palabra.strip("«»\"'()[],.;:¿?¡!")
                if limpia and _TOKEN_NOMBRE_RE.fullmatch(limpia):
                    corrida.append((limpia, indice))
                    if limpia != palabra.rstrip("»\"')]") or palabra.endswith((",", ".", ";", ":")):
                        cerrar()
                else:
                    cerrar()
            cerrar()
            for m in _COORDINACION_RE.finditer(frase):
                cabeza = m.group(1)
                for mod in re.split(r"\s*,\s*|\s+y\s+", m.group(2)):
                    mod = mod.strip()
                    if mod and mod[0].islower():
                        agregar(f"{cabeza} {mod}")
    return list(vistos.values())


def _variantes_de_termino(termino: str) -> list:
    """The term and its singular («agentes personalizados» → «agente personalizado»)."""
    palabras = _norm_glosario(termino).split()
    # Acronyms keep their «s»: HTTPS is not the plural of HTTP.
    siglas = {_norm_glosario(w) for w in termino.split() if w.isupper() or any(c.isdigit() for c in w)}
    singular = []
    for p in palabras:
        if p not in siglas and len(p) > 4 and p.endswith("s") and not p.endswith("ss"):
            q = p[:-1]
            if q.endswith("e") and len(q) > 3 and q[-2] in "rlnd":
                q = q[:-1]
            singular.append(q)
        else:
            singular.append(p)
    variantes = [" ".join(palabras)]
    if singular != palabras:
        variantes.append(" ".join(singular))
    return variantes


def _primera_frase_glosario(definicion: str) -> str:
    """The first sentence of a definition, normalized, to spot two terms with one meaning."""
    texto = str(definicion or "").strip()
    frase = re.split(r"(?<=[.!?])\s+", texto, maxsplit=1)[0] if texto else ""
    return _norm_glosario(frase)


_ARTICULOS_GLOSARIO = {"un", "una", "unos", "unas", "el", "la", "los", "las", "a", "an", "the"}
_VERBOS_SUJETO_GLOSARIO = {"es", "son", "is", "are"}


def _clave_de_termino(termino: str) -> str:
    """«Volúmenes» and «volumen» share a key: the singular, without parentheses."""
    return _variantes_de_termino(re.sub(r"\([^)]*\)", " ", str(termino or "")))[-1]


_PALABRAS_VACIAS_GLOSARIO = {
    "de", "del", "la", "las", "el", "los", "un", "una", "y", "o", "e", "en", "con", "para", "por",
    "a", "al", "entre", "sin", "sobre", "su", "sus", "que", "como", "of", "the", "and", "or", "in",
    "with", "for", "to", "on", "an", "a", "introduccion", "introduction", "fundamentos", "basics",
    "operaciones", "uso", "trabajo", "gestion", "manejo",
}


_INICIOS_NO_DEFINICION = {
    "antes", "despues", "cuando", "si", "para", "al", "mientras", "aunque", "primero", "luego",
    "before", "after", "when", "if", "to", "while", "first", "then",
}


def _titulos_del_temario(temario: dict) -> set:
    """Module, lesson, topic and subtopic titles, as glossary keys."""
    titulos = set()

    def anotar(valor):
        titulo = valor.get("title") if isinstance(valor, dict) else valor
        if titulo:
            titulos.add(_norm_glosario(_termino_del_temario(str(titulo)) or titulo))

    for modulo in (temario or {}).get("modules") or ():
        if not isinstance(modulo, dict):
            continue
        anotar(modulo)
        for leccion in modulo.get("lessons") or ():
            anotar(leccion)
            for topico in (leccion.get("topics") or ()) if isinstance(leccion, dict) else ():
                anotar(topico)
                for sub in (topico.get("subtopics") or ()) if isinstance(topico, dict) else ():
                    anotar(sub)
    titulos.discard("")
    return titulos


def _definicion_trata_de(termino: str, definicion: str, ventana: int = 8) -> bool:
    """The first words of the definition name one of the term's own words.

    «Operaciones con Contenedores»: «Una imagen contiene…» is about images, so
    it is not this title's definition (Docker, 24/12/2026). «Comunicación entre
    contenedores»: «Una red puente conecta contenedores…» names it. Words are
    compared by their first six letters, so «gráfica» matches «Gráfico».
    """
    propias = [
        w[:6] for w in _norm_glosario(re.sub(r"\([^)]*\)", " ", termino)).split()
        if w not in _PALABRAS_VACIAS_GLOSARIO and len(w) > 2
    ]
    palabras = _primera_frase_glosario(definicion).split()
    # «Antes de operar sobre un contenedor, decide…» is advice, not a definition.
    if palabras and palabras[0] in _INICIOS_NO_DEFINICION:
        return False
    if not propias:
        return True
    inicio = [w[:6] for w in palabras[:ventana]]
    return any(w in inicio for w in propias)


def _sujeto_de_definicion(definicion: str) -> str:
    """«Un volumen es un recurso…» → «volumen»: what the first sentence defines."""
    palabras = _primera_frase_glosario(definicion).split()
    for i, palabra in enumerate(palabras[:8]):
        if palabra in _VERBOS_SUJETO_GLOSARIO and i:
            sujeto = palabras[1:i] if palabras[0] in _ARTICULOS_GLOSARIO else palabras[:i]
            return _clave_de_termino(" ".join(sujeto)) if sujeto else ""
    return ""


def _depurar_glosario(entries: list) -> list:
    """One entry per meaning.

    Two entries with the same first sentence keep the term that sentence defines
    («Docker es…» keeps «Docker», not «Introducción a la Contenerización»), or the
    shorter term. A heading-like term whose sentence defines another entry's term
    («Almacenamiento y Redes»: «Un volumen es…» next to «Volúmenes») is dropped.
    """
    def preferencia(e):
        definido = _sujeto_de_definicion(e["definition"]) == _clave_de_termino(e["term"])
        return (0 if definido else 1, len(e["term"].split()))

    por_frase = {}
    orden = []
    for e in entries:
        frase = _primera_frase_glosario(e["definition"]) or id(e)
        if frase not in por_frase:
            orden.append(frase)
            por_frase[frase] = e
        elif preferencia(e) < preferencia(por_frase[frase]):
            por_frase[frase] = e
    unicos = [por_frase[f] for f in orden]

    claves = {_clave_de_termino(e["term"]) for e in unicos}
    resultado = []
    for e in unicos:
        sujeto = _sujeto_de_definicion(e["definition"])
        if sujeto and sujeto != _clave_de_termino(e["term"]) and sujeto in claves:
            continue
        resultado.append(e)
    return resultado


def _texto_plano(linea: str) -> str:
    linea = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", linea)
    linea = re.sub(r"[*`_]+", "", linea)
    return " ".join(linea.split()).strip()


def _definicion_completa(candidato: str, is_spanish: bool) -> bool:
    """A definition is a finished sentence: «acepta la siguiente sintaxis:» is not."""
    return bool(candidato) and not candidato.rstrip().endswith(":") and is_valid_glossary_definition(
        candidato, is_spanish=is_spanish
    )


def _definicion_desde_el_curso(termino: str, contenido: str, is_spanish: bool) -> str:
    """A sentence of the course that explains the term, or ``""``.

    In this order: a heading named after the term with its paragraph; a
    glossary-style bullet «**Term**: definition» outside a demo section (a demo
    shows examples); a sentence whose subject is the term followed by a
    defining verb («La plantilla agiliza la configuración…»). Nothing is made up.
    """
    if not contenido or not termino:
        return ""
    variantes = _variantes_de_termino(termino)
    lineas = contenido.splitlines()

    # Demo sections, as line ranges.
    en_demo = [False] * len(lineas)
    dentro = False
    for i, linea in enumerate(lineas):
        if re.match(r"^#{1,3}\s", linea):
            dentro = bool(_SECCION_DEMO_RE.match(linea))
        en_demo[i] = dentro

    # 1) Heading named after the term.
    for i, linea in enumerate(lineas):
        m = re.match(r"^#{2,4}\s+(.+)$", linea.strip())
        if not m:
            continue
        titulo = _norm_glosario(re.sub(r"^\s*\d+(?:\.\d+)*\s*:?\s*", "", m.group(1)))
        if not any(titulo == v or titulo.startswith(v + " ") and len(titulo.split()) <= len(v.split()) + 2 for v in variantes):
            continue
        for siguiente in lineas[i + 1:]:
            s = siguiente.strip()
            if not s or re.match(r"^###\s", s):
                continue
            if s.startswith(("#", "```", "---", "|", ">")) or re.match(r"^\s*[-*+]\s", s):
                break
            candidato = clean_glossary_definition(_primera_frase_completa(_texto_plano(s)))
            if _definicion_completa(candidato, is_spanish):
                return candidato
            break

    # 2) «**Term**: definition» bullet or line, outside demo sections.
    for i, linea in enumerate(lineas):
        if en_demo[i]:
            continue
        m = re.match(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)?\*\*([^*\n]{2,80}?)(?:\s*:\s*\*\*|\*\*\s*:)\s*(.{20,})$", linea)
        if m and _norm_glosario(m.group(1)) in variantes:
            candidato = clean_glossary_definition(_primera_frase_completa(_texto_plano(m.group(2))))
            if _definicion_completa(candidato, is_spanish):
                return candidato

    # 3) A sentence whose subject is the term.
    verbos = _VERBOS_DEFINICION_ES if is_spanish else _VERBOS_DEFINICION_EN
    articulos = r"(?:el|la|los|las|un|una|unos|unas|cada)" if is_spanish else r"(?:the|a|an|each)"
    patrones = [
        re.compile(
            r"^(?:" + articulos + r"\s+)?" + re.escape(v) + r"\s+(?:(?:no|tambien|solo|ya|se)\s+)?(?:"
            + "|".join(re.escape(_norm_glosario(x)) for x in verbos) + r")\b"
        )
        for v in variantes
    ]
    for i, linea in enumerate(lineas):
        s = linea.strip()
        if not s or s.startswith(("#", "```", "|", ">", "[VISUAL", "- [", "* [")):
            continue
        s = re.sub(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)", "", s)
        if re.match(r"^\*\*[^*\n]{1,80}\*\*\s*:|^\*\*[^*\n]{1,80}:\s*\*\*", s):
            continue  # a bold label: step 2 decides, and only outside demos
        for frase in re.split(r"(?<=[.!?])\s+", _texto_plano(s)):
            if not (30 <= len(frase) <= 260):
                continue
            normal = _norm_glosario(frase)
            if any(p.match(normal) for p in patrones):
                candidato = clean_glossary_definition(frase)
                if _definicion_completa(candidato, is_spanish):
                    return candidato
    return ""


def _glosario_desde_el_temario() -> bool:
    return os.environ.get("GLOSSARY_TERMS_FROM", "outline").strip().lower() not in ("lessons", "lecciones")


def extract_glossary_entries(sorted_modules: list, is_spanish: bool, max_entries: int = 20, outline_data: dict | None = None) -> list:
    """Pares término-definición de alta confianza, anclados al temario y a las lecciones.

    Tres [@:pasos:] en este orden: los tópicos del **temario** (la materia aprobada
    por el instructor; las definiciones se infieren de la lección correspondiente),
    después las viñetas de glosario explícitas y después encabezados con párrafo.
    Cada entrada lleva su fuente para el auditor: ``temario`` o ``leccion``.
    """
    entries = []
    ejemplos_demo = [
        ejemplo
        for _, module_data in sorted_modules
        for lesson in (module_data or {}).get('lessons', [])
        for ejemplo in _ejemplos_de_demo(lesson.get('content', ''))
    ]

    def add_entry(term: str, definition: str, source_content: str = "", fuente: str = "leccion"):
        cleaned_term = clean_glossary_term(term)
        if not is_valid_glossary_term(cleaned_term, is_spanish=is_spanish):
            return

        cleaned_def = clean_glossary_definition(definition)
        if not is_valid_glossary_definition(cleaned_def, is_spanish=is_spanish):
            if source_content:
                cleaned_def = infer_definition_from_content(cleaned_term, source_content, is_spanish=is_spanish)

        if not is_valid_glossary_definition(cleaned_def, is_spanish=is_spanish):
            return
        if _es_ejemplo_de_demo(cleaned_def, ejemplos_demo):
            return

        # «Comunicación entre Contenedores (Bridge Networks)» repeats «Comunicación
        # entre contenedores»: the parenthesis does not make a new term.
        # «volumen» and «Volúmenes» are one term: the key is the singular form.
        if _clave_de_termino(cleaned_term) in {_clave_de_termino(e["term"]) for e in entries}:
            return
        # An outline title is a glossary term only when its definition is about it.
        if (
            _norm_glosario(cleaned_term) in titulos_del_temario
            and not _definicion_trata_de(cleaned_term, cleaned_def)
        ):
            return

        entries.append({"term": cleaned_term, "definition": cleaned_def, "fuente": fuente})

    # Paso 0: tópicos del temario. El código del tópico (N.M.K) identifica el
    # módulo y la lección: la definición se infiere de esa lección concreta.
    temario = (outline_data or {}).get("course") if isinstance((outline_data or {}).get("course"), dict) else (outline_data or {})
    titulos_del_temario = _titulos_del_temario(temario) if os.environ.get("GLOSSARY_KEEP_TOPIC_TITLES") != "1" else set()
    for module_idx, modulo in enumerate(temario.get("modules") or ()):
        lesson_data = (sorted_modules[module_idx][1] or {}) if module_idx < len(sorted_modules) else {}
        # El temario agrupa los topicos distinto que el book: no se alinean lección a
        # lección. La búsqueda del encabezado corre sobre TODO el módulo.
        contenido_modulo = "\n\n".join(
            leccion.get('content', '') for leccion in lesson_data.get('lessons', [])
        )
        for leccion in modulo.get('lessons') or ():
            contenido = contenido_modulo
            for topico in leccion.get('topics') or ():
                titulo = topico.get('title') if isinstance(topico, dict) else str(topico)
                if titulo:
                    termino = _termino_del_temario(titulo) or titulo
                    add_entry(
                        termino,
                        _definicion_por_encabezado(contenido, titulo),
                        contenido,
                        fuente="temario",
                    )
                for subtopico in (topico.get('subtopics') or ()):
                    subtitulo = subtopico.get('title') if isinstance(subtopico, dict) else str(subtopico)
                    if subtitulo:
                        add_entry(
                            _termino_del_temario(subtitulo) or subtitulo,
                            _definicion_por_encabezado(contenido, subtitulo),
                            contenido,
                            fuente="temario",
                        )
                if len(entries) >= max_entries:
                    return _depurar_glosario(entries)[:max_entries]

    # With an outline, the terms come from the outline only: its named products,
    # features and kinds of things, each defined by a sentence of the course.
    if temario.get("modules") and _glosario_desde_el_temario():
        contenido_curso = "\n\n".join(
            leccion.get('content', '')
            for _, module_data in sorted_modules
            for leccion in (module_data or {}).get('lessons', [])
        )
        terminos = _terminos_del_temario(temario) + _terminos_de_lecciones_en_el_temario(sorted_modules, temario)
        for termino in terminos:
            definicion = _definicion_desde_el_curso(termino, contenido_curso, is_spanish)
            if definicion:
                add_entry(termino, definicion, "", fuente="temario")
            if len(entries) >= max_entries:
                break
        _completar_glosario(entries, sorted_modules, is_spanish, outline_data, add_entry)
        entries = _depurar_glosario(entries)
        entries.sort(key=lambda e: e["term"].lower())
        return entries[:max_entries]

    for _, module_data in sorted_modules:
        for lesson in module_data.get('lessons', []):
            content = lesson.get('content', '')
            lines = content.splitlines()

            # Priority 1: explicit glossary-style bullets.
            # Example: - **SAST**: Análisis estático de seguridad...
            for line in lines:
                bullet_match = re.match(r'^\s*[-*]\s+\*\*([^*]{2,80})\*\*\s*:\s*(.+)$', line.strip())
                if bullet_match:
                    add_entry(bullet_match.group(1), bullet_match.group(2), content)

                if len(entries) >= max_entries:
                    return _depurar_glosario(entries)[:max_entries]

            # Priority 2: candidate terms from headings with contextual definition.
            for idx, line in enumerate(lines):
                heading_match = re.match(r'^###?\s+(.+)$', line.strip())
                if heading_match:
                    candidate = heading_match.group(1).strip().rstrip(':').strip()
                    definition = extract_definition_after_heading(lines, idx)
                    add_entry(candidate, definition, content)

                if len(entries) >= max_entries:
                    return _depurar_glosario(entries)[:max_entries]

            # Priority 3: candidate terms from bold markers inside running text.
            for candidate in re.findall(r'\*\*([^*]{2,80})\*\*', content):
                add_entry(candidate, "", content)

                if len(entries) >= max_entries:
                    return _depurar_glosario(entries)[:max_entries]

    _completar_glosario(entries, sorted_modules, is_spanish, outline_data, add_entry)
    entries = _depurar_glosario(entries)
    entries.sort(key=lambda e: e["term"].lower())
    return entries[:max_entries]


_EVALUACION_RE = re.compile(
    r"(?i)evaluaci[oó]n del m[oó]dulo|m[oó]dulo de evaluaci[oó]n|module (?:assessment|evaluation)|knowledge check"
)
_RESUMEN_H_RE = re.compile(
    r"(?im)^#{2,4}\s*(?:resumen(?: de la demostraci[oó]n)?|contexto|summary|demonstration summary|"
    r"context|visi[oó]n general[^\n]*|overview)\s*$"
)


def _resumen_de_leccion(contenido: str) -> str:
    """First explanatory paragraph of a lesson summary or context section, plain text."""
    for m in _RESUMEN_H_RE.finditer(contenido or ""):
        for linea in contenido[m.end():].splitlines():
            s = linea.strip()
            if not s:
                continue
            if s.startswith(("#", "```", "---")):
                break
            if re.match(r"^\s*[-*|>]", s):
                continue
            s = re.sub(r"[*`_]+", "", s)
            s = re.sub(r"\s+", " ", s).strip()
            if len(s) < 40:
                continue
            if len(s) <= 260:
                return s
            corte = s.rfind(". ", 0, 258)
            if corte >= 60:
                return s[: corte + 1]
            return s[:256].rsplit(" ", 1)[0] + "…"
    return ""


def _completar_glosario(entries: list, sorted_modules: list, is_spanish: bool, outline_data, add_entry) -> None:
    """Reach a reasonable minimum of real terms when the lessons give few.

    Lesson titles of the syllabus (or of the book when there is no syllabus) become
    terms; the definition is the lesson's own summary or context paragraph. They
    spread across modules, never include evaluations, and are marked with their
    source. ``GLOSSARY_MIN_TERMS`` (default 10) sets the floor; ``0`` turns this off.
    """
    try:
        minimo = int(os.environ.get("GLOSSARY_MIN_TERMS", "10"))
    except ValueError:
        minimo = 10
    if minimo <= 0 or len(entries) >= minimo:
        return
    import unicodedata

    def _norm(texto):
        base = unicodedata.normalize("NFD", str(texto or ""))
        base = "".join(c for c in base if unicodedata.category(c) != "Mn").lower()
        return re.sub(r"[^a-z0-9]+", " ", base).strip()

    candidatos_por_modulo: list = []
    temario = None
    if isinstance(outline_data, dict):
        temario = outline_data.get("course") if isinstance(outline_data.get("course"), dict) else outline_data
    modulos_temario = list((temario or {}).get("modules") or ())
    for idx, (_, datos) in enumerate(sorted_modules):
        lecciones = [l for l in (datos or {}).get("lessons", []) if not l.get("is_intro")]
        lista = []
        outline_lessons = (modulos_temario[idx].get("lessons") or ()) if idx < len(modulos_temario) else ()
        if outline_lessons:
            for j, ol in enumerate(outline_lessons):
                titulo = ol.get("title") if isinstance(ol, dict) else str(ol)
                if not titulo or _EVALUACION_RE.search(titulo):
                    continue
                contenido = ""
                for leccion in lecciones:
                    if _norm(titulo) and _norm(titulo) in _norm(leccion.get("title")):
                        contenido = leccion.get("content", "")
                        break
                else:
                    if j < len(lecciones):
                        contenido = lecciones[j].get("content", "")
                lista.append((_termino_del_temario(titulo) or titulo, contenido, "temario"))
        else:
            for leccion in lecciones:
                titulo = leccion.get("title") or ""
                titulo = re.sub(
                    r"(?i)^\s*(?:\d+(?:\.\d+)*\s*:?\s*)?(?:demo(?:straci[oó]n)?|demonstration|lab)\s*:\s*", "", titulo
                )
                if titulo and not _EVALUACION_RE.search(titulo):
                    lista.append((_termino_del_temario(titulo) or titulo, leccion.get("content", ""), "leccion"))
        candidatos_por_modulo.append(lista)
    posicion = 0
    while len(entries) < minimo and any(posicion < len(l) for l in candidatos_por_modulo):
        for lista in candidatos_por_modulo:
            if posicion < len(lista) and len(entries) < minimo:
                termino, contenido, fuente = lista[posicion]
                add_entry(termino, _resumen_de_leccion(contenido), "", fuente=fuente)
        posicion += 1


def clean_glossary_term(term: str) -> str:
    if not term:
        return ""

    t = term.strip()
    t = re.sub(r'^\d+(?:[\.-]\d+)+\s*[:\-]?\s*', '', t)
    t = re.sub(r'\s*\(\s*duraci[oó]n\s*:[^)]+\)', '', t, flags=re.IGNORECASE)
    t = re.sub(r'\s*\(\s*duration\s*:[^)]+\)', '', t, flags=re.IGNORECASE)
    t = re.sub(r'\s+', ' ', t).strip(' :.-')
    return t


def clean_glossary_definition(definition: str) -> str:
    if not definition:
        return ""

    d = definition.strip()
    d = re.sub(r'^[-*>]+\s*', '', d)
    d = re.sub(r'\[([^\]]+)\]\([^\)]+\)', r'\1', d)
    d = re.sub(r'\]\([^\)]+\)', '', d)
    d = re.sub(r'\s+', ' ', d).strip()
    return d


def is_valid_glossary_definition(definition: str, is_spanish: bool) -> bool:
    if not definition:
        return False
    if len(definition) < 20 or len(definition) > 260:
        return False

    generic_es = (
        'concepto clave abordado en este curso',
        'glosario en preparación',
        'término técnico tratado durante el curso, contextualizado con ejemplos prácticos',
    )
    generic_en = (
        'key concept covered in this course',
        'glossary in preparation',
        'technical term covered in the course and contextualized with practical examples',
    )
    d = definition.lower()
    generic = generic_es if is_spanish else generic_en
    if any(g in d for g in generic):
        return False
    # Una nota de uso («para una tarea recurrente…», «for a task that…») no define
    # nada: el glosario del deck mostraba esos fragmentos como definiciones.
    if _INICIO_DE_NOTA_RE.match(definition):
        return False
    # Un prompt de ejemplo entre comillas («Para la reunión…») no es una definición.
    if definition[:1] in '«"“\'':
        return False
    # Cortada a media frase por el tope de longitud («…de la org»).
    if len(definition) >= 200 and not re.search(r'[.!?…)»"]\s*$', definition):
        return False
    # Filas de tabla coladas: « | Tipo | Descripción | Acceso |…» no es una definición.
    return " | " not in definition


_INICIO_DE_NOTA_RE = re.compile(
    r"^(?:para|por|cuando|en|con|de|del|a|al|si|que|y|o|como|sobre|seg[uú]n|mediante|sin|entre|"
    r"for|to|when|in|with|of|if|and|or|by|as|on|about|like|via)\s",
)


_NOTA_DE_USO_RE = re.compile(r"^(para|for)\s+", re.IGNORECASE)


def _definicion_de_nota(texto: str, is_spanish: bool) -> str:
    """Inline "**Término:** …" text as a definition: its first sentence only.

    A usage note ("para una tarea recurrente que…") becomes "Se usa para una
    tarea recurrente que…"; the narration that follows it ("El instructor
    contrasta…") is not part of the definition.
    """
    t = re.sub(r'^[\s*_]+', '', re.sub(r'\s+', ' ', texto or '')).strip()
    fin = re.search(r'[.!?](?=\s|$)', t)
    if fin:
        t = t[:fin.end()]
    if _NOTA_DE_USO_RE.match(t):
        t = ("Se usa " if is_spanish else "Used ") + t[0].lower() + t[1:]
    return _primera_frase_completa(t)


def _primera_frase_completa(texto: str, tope: int = 260) -> str:
    """The text up to the last full sentence that fits in ``tope`` characters."""
    t = re.sub(r'\s+', ' ', (texto or '')).strip()
    if len(t) <= tope:
        return t
    corte = max(t.rfind('. ', 0, tope), t.rfind('? ', 0, tope), t.rfind('! ', 0, tope))
    return t[:corte + 1] if corte >= 20 else ""


def extract_definition_after_heading(lines: list, heading_idx: int) -> str:
    """Get first explanatory paragraph after a heading, skipping lists/code/headers."""
    for j in range(heading_idx + 1, min(len(lines), heading_idx + 8)):
        line = lines[j].strip()
        if not line:
            continue
        if line.startswith('#'):
            break
        if re.match(r'^[-*]\s+', line):
            continue
        if line.startswith('```'):
            break
        return line
    return ""

_PLANTILLA_GLOSARIO_RE = re.compile(
    r"^(?:"
    r"conceptos? demostrados?(?: por el instructor)?|concepts? demonstrated(?: by the instructor)?|"
    r"referencia a la demostracion(?: del instructor)?|"
    r"(?:reference to the )?instructor demonstration(?: reference)?|"
    r"resumen de la demostracion|(?:summary of the |the )?demonstration summary|summary of the demonstration|"
    r"resultados? esperados?|expected (?:results?|outcomes?)|"
    r"contexto|context|duracion estimada|estimated duration|"
    r"objetivos? del capitulo|chapter objectives?|mapa de contenidos|content map|"
    r"criterios? (?:comprobables?|de [a-z ]+)|confirmacion(?: para los alumnos)?|"
    r"actividad de demostracion|demostracion del instructor|nota importante.*|"
    r"referencias bibliograficas|bibliographic references|"
    r"objetivos de aprendizaje|learning objectives"
    r")$"
)


def _es_encabezado_de_plantilla(term: str) -> bool:
    """A demo/lab template heading is not a glossary term.

    ``GLOSSARY_TEMPLATE_FILTER=0`` turns the filter off.
    """
    if os.environ.get("GLOSSARY_TEMPLATE_FILTER", "1") == "0":
        return False
    import unicodedata
    texto = unicodedata.normalize("NFD", str(term or ""))
    texto = "".join(c for c in texto if unicodedata.category(c) != "Mn").lower()
    texto = re.sub(r"[^a-z0-9]+", " ", texto).strip()
    return bool(texto) and _PLANTILLA_GLOSARIO_RE.match(texto) is not None


def is_valid_glossary_term(term: str, is_spanish: bool = True) -> bool:
    """Basic filter for glossary candidate terms."""
    if not term:
        return False
    t = term.strip()
    if _es_encabezado_de_plantilla(t):
        return False
    if len(t) < 3 or len(t) > 80:
        return False
    if len(t.split()) > 7:
        return False

    if re.match(r'^\d+(?:[\.-]\d+)+$', t):
        return False

    if re.match(r'^\d+(?:[\.-]\d+)+\s+', t):
        return False

    forbidden_common = (
        r'^(objetivos de aprendizaje|introducci[oó]n|resumen(?: del cap[ií]tulo)?|bibliograf[íi]a|metadatos|'
        r'puntos clave|nota importante|tabla de comparaci[oó]n|detalles t[eé]cnicos|referencias bibliogr[aá]ficas|visi[oó]n general del concepto|'
        r'aplicaci[oó]n pr[aá]ctica|recursos adicionales|pr[oó]ximos pasos|nota|advertencia|ejemplo|observaci[oó]n|'
        r'precio|compatibilidad t[eé]cnica|madurez del ecosistema|latencia geogr[aá]fica|'
        r'learning objectives|introduction|summary|chapter summary|bibliography|metadata|table of contents|'
        r'key takeaways|technical details|bibliographic references|concept overview|practical application|'
        r'additional resources|what''s next|note|warning|example|observation|'
        r'price|technical compatibility|ecosystem maturity|geographic latency)$'
    )
    if re.match(forbidden_common, t, re.IGNORECASE):
        return False

    forbidden_context_es = r'(cap[ií]tulo|lecci[oó]n|pr[aá]ctica|duraci[oó]n|temario|agenda|pr[oó]ximos pasos)'
    forbidden_context_en = r'(chapter|lesson|practice|duration|table of contents|next steps|agenda)'
    forbidden_context = forbidden_context_es if is_spanish else forbidden_context_en
    if re.search(forbidden_context, t, re.IGNORECASE):
        return False

    if re.match(r'^[A-Za-zÁÉÍÓÚÑáéíóúñ0-9][A-Za-zÁÉÍÓÚÑáéíóúñ0-9\s\-/()]+$', t) is None:
        return False

    # Avoid full-sentence style entries.
    if any(p in t for p in ('.', ';', ' - ')):
        return False

    if t.lower() in {'información general', 'temas principales del capítulo', 'lecciones incluidas'}:
        return False

    generic_single_words_es = {
        'nota', 'advertencia', 'ejemplo', 'observación', 'conclusión', 'modelo', 'modelos'
    }
    generic_single_words_en = {
        'note', 'warning', 'example', 'observation', 'conclusion', 'model', 'models'
    }
    generic_single_words = generic_single_words_es if is_spanish else generic_single_words_en
    if ' ' not in t and t.lower() in generic_single_words:
        return False

    return True


def infer_definition_from_content(term: str, content: str, is_spanish: bool) -> str:
    """Infer a concise definition from the first sentence that mentions the term."""
    if content:
        # Prefer explicit inline definitions first.
        # Solo una etiqueta al inicio de línea o de viñeta define el término: un
        # «**exactamente tres viñetas**: una sobre…» a media frase o en una celda
        # de tabla continúa la frase, no define nada. GLOSSARY_INLINE_ANYWHERE=1
        # vuelve al comportamiento anterior.
        inicio = '' if os.environ.get("GLOSSARY_INLINE_ANYWHERE") == "1" else r'(?m)^\s*(?:[-*+]\s+|\d+[.)]\s+)?'
        inline_patterns = [
            inicio + rf'\*\*{re.escape(term)}\*\*\s*:\s*([^\n]{{20,}})',
            # «**Término:** definición»: los dos puntos van dentro de la negrita.
            inicio + rf'\*\*{re.escape(term)}\s*:\s*\*\*\s*([^\n]{{20,}})',
            inicio + rf'\b{re.escape(term)}\b\s*:\s*(?!\*)([^\n]{{20,}})',
        ]
        for pattern in inline_patterns:
            match = re.search(pattern, content, flags=re.IGNORECASE)
            if match:
                candidate = clean_glossary_definition(_definicion_de_nota(match.group(1), is_spanish))
                if is_valid_glossary_definition(candidate, is_spanish=is_spanish):
                    return candidate

        sentences = re.split(r'(?<=[.!?])\s+', re.sub(r'\s+', ' ', content))
        term_lower = term.lower()
        leading_patterns = [
            rf'^\s*(?:un|una|el|la|los|las)?\s*{re.escape(term_lower)}\b',
        ] if is_spanish else [
            rf'^\s*(?:a|an|the)?\s*{re.escape(term_lower)}\b',
        ]
        for sentence in sentences:
            lowered = sentence.lower()
            if term_lower in lowered and 30 <= len(sentence) <= 220:
                if is_spanish:
                    if not any(k in lowered for k in (' es ', ' son ', ' se refiere ', ' consiste ', ' permite ', ' define ')):
                        continue
                else:
                    if not any(k in lowered for k in (' is ', ' are ', ' refers to ', ' consists ', ' enables ', ' defines ')):
                        continue
                if not any(re.search(pattern, lowered) for pattern in leading_patterns):
                    continue
                cleaned = sentence.strip()
                cleaned = re.sub(r'^[-*]\s*', '', cleaned)
                if is_valid_glossary_definition(cleaned, is_spanish=is_spanish):
                    return cleaned

    if is_spanish:
        return "Término técnico tratado durante el curso, contextualizado con ejemplos prácticos."
    return "Technical term covered in the course and contextualized with practical examples."


def generate_default_glossary_lines(is_spanish: bool) -> list:
    """Neutral note when no term has a trustworthy definition.

    It used to list Docker terms (Contenedor, Imagen, Volumen…) for every course,
    so a Copilot course with no extractable terms got a Docker glossary.
    """
    if is_spanish:
        return [
            "- Las lecciones de este curso no definen términos propios. "
            "Consulta las referencias bibliográficas de cada capítulo."
        ]
    return [
        "- The lessons of this course define no terms of their own. "
        "See the bibliographic references of each chapter."
    ]


def generate_default_glossary(is_spanish: bool) -> str:
    """Return fallback glossary markdown content."""
    title = "## Glosario" if is_spanish else "## Glossary"
    return title + "\n\n" + "\n".join(generate_default_glossary_lines(is_spanish)) + "\n"

def scan_s3_image_mappings(s3_client, course_bucket, project_folder):
    """Build ``{image_id: {s3_key, description}}`` mappings by scanning S3.

    Prefers ``prompts/*.json`` (rich descriptions) and falls back to the
    ``images/*.png`` folder when prompts are missing. Returns the NEW format so
    visual tags can be matched by ID via regex, independently of description text.
    """
    mappings = {}

    prompts_prefix = f"{project_folder}/prompts/"
    try:
        paginator = s3_client.get_paginator('list_objects_v2')
        for page in paginator.paginate(Bucket=course_bucket, Prefix=prompts_prefix):
            for prompt_obj in page.get('Contents', []):
                prompt_key = prompt_obj['Key']
                if not prompt_key.endswith('.json'):
                    continue
                try:
                    prompt_response = s3_client.get_object(Bucket=course_bucket, Key=prompt_key)
                    prompt_data = json.loads(prompt_response['Body'].read().decode('utf-8'))
                    img_id = prompt_data.get('id') or prompt_key.split('/')[-1].replace('.json', '')
                    if not img_id:
                        continue
                    mappings[str(img_id)] = {
                        's3_key': f"{project_folder}/images/{img_id}.png",
                        'description': prompt_data.get('description', ''),
                    }
                except Exception as e:
                    print(f"Warning: Could not parse prompt {prompt_key}: {e}")
                    continue
    except Exception as e:
        print(f"Warning: Could not scan prompts folder: {e}")

    if mappings:
        print(f"✓ Scanned {len(mappings)} image mapping(s) from prompts/")
        return mappings

    # Fallback: derive IDs from image filenames when no prompt JSONs exist
    print("No prompt JSONs found; falling back to image filename scan...")
    images_prefix = f"{project_folder}/images/"
    try:
        paginator = s3_client.get_paginator('list_objects_v2')
        for page in paginator.paginate(Bucket=course_bucket, Prefix=images_prefix):
            for img_obj in page.get('Contents', []):
                img_key = img_obj['Key']
                if not img_key.endswith('.png'):
                    continue
                img_id = img_key.split('/')[-1].replace('.png', '')
                mappings[str(img_id)] = {'s3_key': img_key, 'description': ''}
        print(f"✓ Scanned {len(mappings)} image mapping(s) from images/")
    except Exception as e:
        print(f"Warning: Could not scan images folder: {e}")

    return mappings


def replace_visual_tags(content, mappings, bucket):
    """
    Replace [VISUAL: description] tags with actual image references.

    Handles each mapping entry independently so it works with mixed formats:
    - NEW format: { "image_id": { "s3_key": "...", "description": "..." } } (matched by ID)
    - OLD format: { "[VISUAL: ...]": "s3_key" } (exact match)
    Also tolerates a list of mapping dicts (as produced by Step Functions Map states).
    """
    processed_content = content

    if isinstance(mappings, list):
        merged = {}
        for mapping_dict in mappings:
            if isinstance(mapping_dict, dict):
                merged.update(mapping_dict)
        mappings = merged

    if not mappings:
        return processed_content

    print(f"DEBUG replace_visual_tags: Processing {len(mappings)} mappings")

    for img_id, img_data in mappings.items():
        if isinstance(img_data, dict):
            # NEW FORMAT: { "image_id": { "s3_key": "path", "description": "text" } }
            s3_key = img_data.get('s3_key', '')
            if not s3_key:
                continue

            # Match [VISUAL: img_id - ...] or [VISUAL: img_id] (ignores description text)
            pattern = rf'\[VISUAL:\s*{re.escape(str(img_id))}(?:\s*-[^\]]+)?\]'

            matches = re.findall(pattern, processed_content)
            if matches:
                print(f"  ✓ Found {len(matches)} instance(s) of visual tag for {img_id}")
                image_url = f"https://{bucket}.s3.amazonaws.com/{s3_key}"
                image_markdown = f"\n\n![{img_id}]({image_url})\n\n"
                processed_content = re.sub(pattern, image_markdown, processed_content)
            else:
                print(f"  ✗ No visual tag found for {img_id}")
        else:
            # OLD FORMAT: { "visual_tag": "s3_key" }
            visual_tag, image_key = img_id, img_data
            if image_key and visual_tag in processed_content:
                image_url = f"https://{bucket}.s3.amazonaws.com/{image_key}"
                image_markdown = f"\n\n![{visual_tag}]({image_url})\n\n"
                processed_content = processed_content.replace(visual_tag, image_markdown)

    return processed_content

def generate_front_matter(title, author, lesson_count):
    """Generate book front matter."""
    return f"""# {title}

**Author:** {author}  
**Generated by:** Aurora AI Course Generator  
**Total Lessons:** {lesson_count}  
**Publication Date:** {datetime.now().strftime('%B %d, %Y')}

---

## About This Book

This book was automatically generated using Aurora's AI-powered course generation system. It combines structured lesson content with relevant visual aids to create a comprehensive learning resource.

---

"""