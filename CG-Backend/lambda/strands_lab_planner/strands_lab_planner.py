"""
Lab Planner - Agent 1: Master Planning
Reads course outline and creates comprehensive lab guide plan.

Features:
- Extracts all lab_activities from outline
- Generates master plan with objectives, scope, duration
- Identifies hardware and software requirements
- Integrates user's additional requirements
- Outputs structured JSON plan for Lab Writer
"""

import os
import json
import random
import time
import yaml
import re
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from datetime import datetime
from typing import Dict, List, Any, Optional

from bedrock_fallback import fallback_model_ids, run_model_chain
from optional_fields import leer_campos_opcionales
from template_tokens import sanear_plan_maestro

from format_budget import aplicar_presupuesto_de_formato, escalar_plan_existente, sin_ajuste
from manual_context import select_manual_context, flatten_to_text
from audience_adaptation import planner_audience_block, resolve_audience_profile
from referent_check import (
    auditar_contrato,
    auditar_duraciones_curso,
    auditar_plan,
    elementos_requeridos,
    entorno_de_peticion,
    mensaje_de_correccion,
    preflight_duracion,
    presupuesto_de_duracion,
    prohibiciones_del_temario,
    reconciliar_cantidades,
    reconciliar_contrato,
    reconciliar_duraciones,
)

# AWS Clients with extended timeout for Bedrock (complex prompts can take 3-5 minutes)
bedrock_config = Config(
    read_timeout=600,  # 10 minutes
    connect_timeout=60,
    retries={'max_attempts': 3}
)
s3_client = boto3.client('s3')
bedrock_client = boto3.client('bedrock-runtime', region_name='us-east-1', config=bedrock_config)
secrets_client = boto3.client('secretsmanager', region_name='us-east-1')

# Model Configuration
DEFAULT_BEDROCK_MODEL = os.getenv("BEDROCK_MODEL", "us.anthropic.claude-sonnet-4-6")
DEFAULT_OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-6.2-sol")

def _es_modelo_de_razonamiento(model_id: str) -> bool:
    """Modelos que piden ``max_completion_tokens`` y no aceptan ``temperature``:
    o1/o3 y la familia GPT de la 5 en adelante (gpt-5.6-terra, gpt-6.2-sol...)."""
    m = (model_id or "").lower()
    return m.startswith(("o1-", "o3-")) or bool(re.match(r"gpt-(?:[5-9]|\d{2,})", m))



def get_secret(secret_name: str) -> dict:
    """Retrieve secret from AWS Secrets Manager."""
    try:
        response = secrets_client.get_secret_value(SecretId=secret_name)
        return json.loads(response['SecretString'])
    except Exception as e:
        print(f"⚠️  Error retrieving secret {secret_name}: {e}")
        # Return empty dict if secret not found
        return {}


def get_google_api_key() -> str:
    """Get Google API key from Secrets Manager or environment."""
    try:
        secret = get_secret("aurora/google-api-key")
        api_key = secret.get('api_key')
        if api_key:
            return api_key
    except Exception as e:
        print(f"⚠️ Failed to retrieve Google key from Secrets Manager: {e}")
    return os.getenv('GOOGLE_API_KEY')


def call_gemini_agent(prompt: str, api_key: str, model_id: str = "gemini-3.5-flash", max_attempts: int = 4) -> str:
    """Call Google Gemini API with retries.

    Retries transient errors AND empty/recitation responses (finish_reason 4),
    which otherwise abort the whole run on a single unlucky generation.
    """
    import time
    import google.generativeai as genai
    genai.configure(api_key=api_key)

    last_err = None
    for attempt in range(1, max_attempts + 1):
        try:
            model = genai.GenerativeModel(model_id)
            response = model.generate_content(prompt)
            text = ""
            try:
                text = getattr(response, "text", None) or ""
            except Exception as txt_err:
                print(f"⚠️ Gemini response.text unavailable: {txt_err}")
            if not text.strip():
                parts = []
                for candidate in getattr(response, "candidates", None) or []:
                    content = getattr(candidate, "content", None)
                    for part in getattr(content, "parts", None) or []:
                        part_text = getattr(part, "text", None)
                        if part_text:
                            parts.append(part_text)
                text = "\n".join(parts)
            if text.strip():
                if attempt > 1:
                    print(f"✅ Gemini succeeded on attempt {attempt}/{max_attempts}")
                return text
            last_err = ValueError("Empty Gemini response (recitation or safety block)")
        except Exception as e:
            last_err = e
        print(f"⚠️ Gemini attempt {attempt}/{max_attempts} failed: {last_err}")
        if attempt < max_attempts:
            time.sleep(3 * attempt)

    print(f"❌ Gemini API error after {max_attempts} attempts: {last_err}")
    raise last_err


def outline_language_code(course_info: Optional[dict]) -> str:
    """Spanish by default; English only when outline explicitly sets English."""
    raw = (course_info or {}).get("language")
    if raw is None or not str(raw).strip():
        return "es"
    s = str(raw).strip().lower()
    if s.startswith("en") or "english" in s or "inglés" in s or "ingles" in s:
        return "en"
    return "es"


def load_outline_from_s3(bucket: str, key: str) -> dict:
    """Load and parse course outline YAML from S3."""
    try:
        print(f"📥 Loading outline from s3://{bucket}/{key}")
        response = s3_client.get_object(Bucket=bucket, Key=key)
        yaml_content = response['Body'].read().decode('utf-8')

        try:
            outline_data = yaml.safe_load(yaml_content)
        except yaml.YAMLError as parse_err:
            print(f"⚠️  YAML parse failed, trying recovery for unquoted scalar values: {parse_err}")
            recovered_yaml = recover_yaml_unquoted_scalars(yaml_content)
            outline_data = yaml.safe_load(recovered_yaml)
            print("✅ YAML recovered successfully after auto-quoting plain scalar values")

        print(f"✅ Outline loaded successfully")
        return outline_data
    except Exception as e:
        print(f"❌ Error loading outline: {e}")
        raise


def recover_yaml_unquoted_scalars(yaml_content: str) -> str:
    """Quote plain scalar values that contain colon-space and are likely YAML-breaking.

    This recovers common malformed lines such as:
      title: Práctica 13: API + RAG avanzado
    """
    repaired_lines = []
    key_value_pattern = re.compile(r'^(\s*-?\s*[A-Za-z_][\w\-]*\s*:\s*)(.+)$')

    for raw_line in yaml_content.splitlines():
        line = raw_line.rstrip('\n')
        match = key_value_pattern.match(line)
        if not match:
            repaired_lines.append(line)
            continue

        prefix, value = match.group(1), match.group(2).strip()

        # Skip empty values and already-safe/structured YAML values.
        if not value or value[0] in ("'", '"', '{', '[', '|', '>', '&', '*', '!'):
            repaired_lines.append(line)
            continue

        # If scalar contains ": " it can be misinterpreted as nested mapping.
        if ': ' in value:
            escaped = value.replace("'", "''")
            repaired_lines.append(f"{prefix}'{escaped}'")
            continue

        repaired_lines.append(line)

    return '\n'.join(repaired_lines)


def is_demo_activity(title: str, item_type: str = "") -> bool:
    """Check if an activity/lesson is an instructor demonstration/demo.

    ``LAB_KEEP_PRACTICE=1`` (default) does not let a leaked demo type rename a
    plain practice. A title that already says the instructor will demonstrate
    stays a demo. ``LAB_KEEP_PRACTICE=0`` trusts the type first.
    """
    t_lower = (title or "").lower().strip()
    type_lower = (item_type or "").lower().strip()
    if os.environ.get("LAB_KEEP_PRACTICE", "1") == "0" and type_lower in ['demo', 'demostracion', 'demostración']:
        return True
    if t_lower.startswith('demo') or t_lower.startswith('demostración') or t_lower.startswith('demostracion'):
        return True
    if 'demo:' in t_lower or 'demo -' in t_lower or 'demo ' in t_lower:
        return True
    if 'demostración:' in t_lower or 'demostración -' in t_lower or 'demostración ' in t_lower:
        return True
    if 'demostracion:' in t_lower or 'demostracion -' in t_lower or 'demostracion ' in t_lower:
        return True
    if '(demo)' in t_lower or '[demo]' in t_lower:
        return True
    if 'instructor-led' in t_lower or 'instructor led' in t_lower:
        return True
    if re.search(r'instructor\s+dem(?:o|ue)str', t_lower):
        return True
    if 'demostración realizada por el instructor' in t_lower or 'demostracion realizada por el instructor' in t_lower:
        return True
    if os.environ.get("LAB_KEEP_PRACTICE", "1") != "0" and re.match(
        r"^(pr[aá]ctica|practica|laboratorio|lab|practice)\b",
        (title or "").strip(),
        flags=re.IGNORECASE,
    ):
        return False
    if type_lower in ['demo', 'demostracion', 'demostración']:
        return True
    return False


def ensure_demo_title(title: str) -> str:
    """Ensure a demo title includes the word 'Demo'."""
    t = (title or "").strip()
    t_lower = t.lower()
    if t_lower.startswith("demostración:") or t_lower.startswith("demostracion:"):
        return re.sub(r'^(demostración|demostracion)\s*:\s*', 'Demo: ', t, flags=re.IGNORECASE).strip()
    if t_lower.startswith("demostración -") or t_lower.startswith("demostracion -"):
        return re.sub(r'^(demostración|demostracion)\s*-\s*', 'Demo - ', t, flags=re.IGNORECASE).strip()
    if t_lower.startswith("demostración") or t_lower.startswith("demostracion"):
        return re.sub(r'^(demostración|demostracion)\s*', 'Demo: ', t, flags=re.IGNORECASE).strip()
    if re.search(r'\bdemo\b', t_lower):
        return t
    t = re.sub(
        r'^(práctica|practica|laboratorio|lab)\s*[:\-–]\s*',
        '',
        t,
        flags=re.IGNORECASE,
    ).strip()
    return f"Demo: {t}"


def extract_all_labs(
    outline_data: any,
    modules_to_generate: any = "all",
    lab_ids_to_filter: List[str] = None
) -> List[Dict[str, Any]]:
    """
    Extract lab activities from the outline, optionally filtering by modules or specific lab IDs.
    
    Args:
        outline_data: The course outline dictionary or list of modules
        modules_to_generate: 
            - "all": Extract from all modules
            - int (e.g., 3): Single module
            - list of ints (e.g., [1, 3, 5]): Multiple modules
        lab_ids_to_filter:
            - None: No lab ID filtering (use module filtering if specified)
            - list of lab IDs (e.g., ["01-00-01", "02-00-01"]): Only extract these specific labs
    
    Returns list of lab info with context:
    [
        {
            'module_number': 1,
            'module_title': 'Introduction',
            'lesson_number': 1,
            'lesson_title': 'Getting Started',
            'lab_index': 1,
            'lab_title': 'Setup environment',
            'duration_minutes': 30,
            'bloom_level': 'Apply',
            'context_topics': ['topic1', 'topic2']
        },
        ...
    ]
    """
    labs = []
    
    # Parse module filter
    target_modules = set()
    if modules_to_generate == "all" or modules_to_generate is None:
        target_modules = None  # Include all
    elif isinstance(modules_to_generate, list):
        target_modules = set(int(m) for m in modules_to_generate)
    elif isinstance(modules_to_generate, (int, str)):
        try:
            target_modules = {int(modules_to_generate)}
        except (ValueError, TypeError):
            print(f"⚠️  Invalid modules_to_generate value: {modules_to_generate}, treating as 'all'")
            target_modules = None
    
    # Get modules from standard normalized format (course.modules) or direct list/dict
    # Note: StarterApiFunction normalizes the outline before execution
    if isinstance(outline_data, list):
        modules = outline_data
    elif isinstance(outline_data, dict):
        course_data = outline_data.get('course', outline_data)
        modules = course_data.get('modules', []) if isinstance(course_data, dict) else []
    else:
        modules = []
    
    print(f"\n{'='*70}")
    print(f"🔍 EXTRACTING LAB ACTIVITIES FROM OUTLINE")
    print(f"📊 Found {len(modules)} modules in outline")
    if target_modules is None:
        print(f"🎯 Filtering: All modules")
    else:
        print(f"🎯 Filtering: Modules {sorted(target_modules)} only")
    print(f"{'='*70}")
    
    for mod_idx, module in enumerate(modules, 1):
        # Skip modules that don't match the filter
        if target_modules is not None and mod_idx not in target_modules:
            continue
            
        module_title = module.get('title', f'Module {mod_idx}')
        lessons = module.get('lessons', [])
        
        # OPTION 1: Extract labs from lessons (old format: lab_activities inside lessons)
        for les_idx, lesson in enumerate(lessons, 1):
            lesson_title = lesson.get('title', f'Lesson {les_idx}')
            lesson_bloom = lesson.get('bloom_level', module.get('bloom_level', 'Understand'))
            
            # Extract topics for context
            topics = lesson.get('topics', [])
            context_topics = []
            for topic in topics:
                if isinstance(topic, dict):
                    context_topics.append(topic.get('title', ''))
                else:
                    context_topics.append(str(topic))
            
            # Extract lab activities from lesson
            lab_activities = lesson.get('lab_activities', [])
            
            if not lab_activities:
                lesson_type = str(lesson.get('type', '')).lower().strip()
                l_title_lower = lesson_title.lower().strip()
                is_demo = is_demo_activity(lesson_title, lesson_type)
                is_lab_lesson_entry = (
                    lesson_type in ['lab', 'practice', 'activity', 'lab_activity', 'laboratorio', 'práctica', 'practica', 'demo', 'demostracion', 'demostración'] or
                    l_title_lower.startswith('laboratorio') or
                    l_title_lower.startswith('lab:') or
                    l_title_lower.startswith('lab ') or
                    l_title_lower.startswith('práctica') or
                    l_title_lower.startswith('practica') or
                    is_demo
                )
                if is_lab_lesson_entry:
                    final_title = ensure_demo_title(lesson_title) if is_demo else lesson_title
                    lab_info = {
                        'module_number': mod_idx,
                        'module_title': module_title,
                        'lesson_number': les_idx,
                        'lesson_title': lesson_title,
                        'lab_index': 1,
                        'lab_title': final_title,
                        'duration_minutes': lesson.get('duration_minutes', 30),
                        'bloom_level': lesson_bloom,
                        'context_topics': context_topics,
                        'lab_id': f"{mod_idx:02d}-{les_idx:02d}-01",
                        'objectives': lesson.get('objectives', []),
                        'activities': [],
                        'objective': lesson.get('objective', ''),
                        'description': lesson.get('description', ''),
                        'is_demo': is_demo
                    }
                    labs.append(lab_info)
                    label = "Demo" if is_demo else "Lab"
                    print(f"  ✓ {label} {lab_info['lab_id']}: {final_title} ({lesson.get('duration_minutes', 30)} min)")
            else:
                for lab_idx, lab in enumerate(lab_activities, 1):
                    if isinstance(lab, dict):
                        lab_title = lab.get('title', f'Lab {lab_idx}')
                        lab_duration = lab.get('duration_minutes', 30)
                        lab_bloom = lab.get('bloom_level', lesson_bloom)
                        lab_objectives = lab.get('objectives', [])
                        lab_activities_list = lab.get('activities', [])
                        lab_description = lab.get('description', '')
                        lab_objective = lab.get('objective', '')
                        lab_type = lab.get('type', '')
                    else:
                        lab_title = str(lab)
                        lab_duration = 30
                        lab_bloom = lesson_bloom
                        lab_objectives = []
                        lab_activities_list = []
                        lab_description = ''
                        lab_objective = ''
                        lab_type = ''
                    
                    is_demo = is_demo_activity(lab_title, lab_type)
                    final_title = ensure_demo_title(lab_title) if is_demo else lab_title
                    
                    lab_info = {
                        'module_number': mod_idx,
                        'module_title': module_title,
                        'lesson_number': les_idx,
                        'lesson_title': lesson_title,
                        'lab_index': lab_idx,
                        'lab_title': final_title,
                        'duration_minutes': lab_duration,
                        'bloom_level': lab_bloom,
                        'context_topics': context_topics,
                        'lab_id': f"{mod_idx:02d}-{les_idx:02d}-{lab_idx:02d}",
                        'objectives': lab_objectives,
                        'activities': lab_activities_list,
                        'objective': lab_objective,
                        'description': lab_description,
                        'is_demo': is_demo
                    }
                    
                    labs.append(lab_info)
                    label = "Demo" if is_demo else "Lab"
                    print(f"  ✓ {label} {lab_info['lab_id']}: {final_title} ({lab_duration} min)")
        
        # OPTION 2: Extract labs from module level (supports both 'labs' and 'lab_activities' keys)
        module_labs = module.get('labs', []) or module.get('lab_activities', [])
        if module_labs:
            print(f"  📋 Found {len(module_labs)} module-level labs")
            
            # Collect all topics from all lessons for context
            all_context_topics = []
            for lesson in lessons:
                topics = lesson.get('topics', [])
                for topic in topics:
                    if isinstance(topic, dict):
                        all_context_topics.append(topic.get('title', ''))
                    else:
                        all_context_topics.append(str(topic))
            
            for lab_idx, lab in enumerate(module_labs, 1):
                # Handle both dict and string formats
                if isinstance(lab, dict):
                    lab_number = lab.get('number', lab_idx)
                    lab_title = lab.get('title', f'Lab {lab_number}')
                    lab_duration = lab.get('duration_minutes', 30)
                    lab_bloom = lab.get('bloom_level', module.get('bloom_level', 'Apply'))
                    lab_objectives = lab.get('objectives', [])
                    lab_activities_list = lab.get('activities', [])
                    lab_description = lab.get('description', '')
                    lab_objective = lab.get('objective', '')
                    lab_type = lab.get('type', '')
                else:
                    # String format (simple lab title)
                    lab_number = lab_idx
                    lab_title = str(lab)
                    lab_duration = 30
                    lab_bloom = module.get('bloom_level', 'Apply')
                    lab_objectives = []
                    lab_activities_list = []
                    lab_description = ''
                    lab_objective = ''
                    lab_type = ''
                
                is_demo = is_demo_activity(lab_title, lab_type)
                final_title = ensure_demo_title(lab_title) if is_demo else lab_title
                
                lab_info = {
                    'module_number': mod_idx,
                    'module_title': module_title,
                    'lesson_number': 0,  # Module-level lab, not tied to specific lesson
                    'lesson_title': 'Module Lab',
                    'lab_index': lab_number,
                    'lab_title': final_title,
                    'duration_minutes': lab_duration,
                    'bloom_level': lab_bloom,
                    'context_topics': all_context_topics,
                    'lab_id': f"{mod_idx:02d}-00-{lab_number:02d}",
                    'objectives': lab_objectives,
                    'activities': lab_activities_list,
                    'description': lab_description,
                    'objective': lab_objective,
                    'is_demo': is_demo
                }
                
                labs.append(lab_info)
                label = "Demo" if is_demo else "Lab"
                print(f"  ✓ {label} {lab_info['lab_id']}: {final_title} ({lab_duration} min)")
    
    print(f"\n📊 Total labs found: {len(labs)}")
    
    # NEW: Filter by specific lab IDs if requested
    if lab_ids_to_filter:
        print(f"🎯 Filtering for specific lab IDs: {lab_ids_to_filter}")
        original_count = len(labs)
        labs = [lab for lab in labs if lab['lab_id'] in lab_ids_to_filter]
        print(f"✓ Filtered from {original_count} to {len(labs)} lab(s)")
    
    print(f"{'='*70}\n")
    
    return labs


_PLANNER_BEDROCK_ATTEMPTS = max(1, int(os.getenv("BEDROCK_APP_MAX_ATTEMPTS", "5")))
_modelo_que_respondio: dict = {"id": None}


def _planner_error_es_transitorio(exc: Exception) -> bool:
    if isinstance(exc, ClientError):
        code = (exc.response.get("Error") or {}).get("Code", "") or ""
        return code in (
            "ThrottlingException",
            "TooManyRequestsException",
            "ServiceUnavailableException",
            "ModelTimeoutException",
            "InternalServerException",
        )
    mensaje = str(exc)
    return any(
        token in mensaje
        for token in (
            "ThrottlingException",
            "TooManyRequestsException",
            "ServiceUnavailableException",
            "ModelTimeoutException",
            "InternalServerException",
        )
    )


def _planner_backoff(attempt_index: int) -> None:
    delay = min(90.0, 3.0 * (2 ** attempt_index))
    time.sleep(delay + random.uniform(0, min(8.0, delay * 0.25)))


def _invoke_bedrock_planner(prompt: str, model_id: str) -> str:
    payload = {
        "anthropic_version": "bedrock-2023-05-31",
        "max_tokens": 32000,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.7,
    }
    response = bedrock_client.invoke_model(
        modelId=model_id,
        body=json.dumps(payload),
        contentType="application/json",
        accept="application/json",
    )
    response_body = json.loads(response["body"].read())
    return response_body["content"][0]["text"]


def _respaldo_openai_o_gemini_planner(prompt: str) -> Optional[str]:
    try:
        secret_data = get_secret("aurora/openai-api-key")
        api_key = (secret_data or {}).get("api_key") or os.environ.get("OPENAI_API_KEY")
        if api_key:
            text = call_openai_agent(prompt, api_key, DEFAULT_OPENAI_MODEL)
            _modelo_que_respondio["id"] = DEFAULT_OPENAI_MODEL
            return text
    except Exception as exc:
        print(f"⚠️ OpenAI fallback unavailable: {exc}")
    try:
        google_key = get_google_api_key()
        if google_key:
            text = call_gemini_agent(prompt, google_key)
            _modelo_que_respondio["id"] = "gemini"
            return text
    except Exception as exc:
        print(f"⚠️ Gemini fallback unavailable: {exc}")
    return None


def call_bedrock_agent(prompt: str, model_id: str) -> str:
    """Bedrock with per-minute backoff, then BEDROCK_FALLBACK_MODELS, then OpenAI/Gemini."""
    try:
        text, used = run_model_chain(
            lambda mid: _invoke_bedrock_planner(prompt, mid),
            fallback_model_ids(model_id),
            max_attempts=_PLANNER_BEDROCK_ATTEMPTS,
            sleep=_planner_backoff,
            is_transient=_planner_error_es_transitorio,
        )
        _modelo_que_respondio["id"] = used
        if used != model_id:
            print(f"🔄 Planner answered with fallback model {used}")
        return text
    except Exception as bedrock_err:
        print(f"❌ Planner Bedrock chain failed: {bedrock_err}")
        alterno = _respaldo_openai_o_gemini_planner(prompt)
        if alterno:
            return alterno
        raise


def _heredar_del_temario(lab_plan: dict, original_lab: dict) -> None:
    """Copia al plan del laboratorio lo que solo el temario sabe.

    El modelo devuelve los lab_plans sin ``context_topics``: los tópicos se
    extraen del outline (lección, o todas las lecciones del módulo si el lab es
    de módulo) y se perdían al agregar los lotes. Sin ellos, el writer solo tenía
    el ``scope`` y la teoría como ancla de materia.
    """
    lab_plan['lab_title'] = original_lab['lab_title']
    lab_plan['module_number'] = original_lab.get('module_number')
    lab_plan['context_topics'] = original_lab.get('context_topics') or []
    lab_plan['lesson_title'] = original_lab.get('lesson_title') or ''
    lab_plan['module_title'] = original_lab.get('module_title') or ''
    # The outline decides. A model flag must not survive a practice title.
    lab_plan['is_demo'] = bool(original_lab.get('is_demo'))


def build_fallback_lab_plans_from_outline(
    labs: List[Dict[str, Any]],
    course_language: str = "es",
) -> List[Dict[str, Any]]:
    """
    Minimal lab_plans when the LLM returns nothing or unparsable JSON, so LabBatchExpander
    still receives lab_id entries and the writer can run.
    """
    spanish = str(course_language).lower().startswith("es")
    out: List[Dict[str, Any]] = []
    for lab in labs:
        lab_id = lab.get("lab_id")
        if not lab_id:
            continue
        duration = int(lab.get("duration_minutes") or 30)
        title = lab.get("lab_title") or "Lab"
        is_demo = is_demo_activity(title)
        if os.environ.get("LAB_KEEP_PRACTICE", "1") == "0":
            is_demo = bool(lab.get("is_demo")) or is_demo
        if is_demo:
            title = ensure_demo_title(title)
        lesson_title = lab.get("lesson_title") or ""
        objectives = lab.get("objectives") or []
        if not objectives:
            if is_demo:
                objectives = (
                    [f"Demostrar en vivo por parte del instructor: {title}."]
                    if spanish
                    else [f"Live demonstration by instructor: {title}."]
                )
            else:
                objectives = (
                    [f"Aplicar en la práctica: {title}."]
                    if spanish
                    else [f"Hands-on practice: {title}."]
                )
        if spanish:
            if is_demo:
                scope = (
                    f"Demostración guiada realizada por el instructor: «{title}». "
                    f"El instructor ejecutará los pasos y comandos mientras los alumnos observan, toman notas y analizan el procedimiento."
                )
                outcomes = [f"Comprender y analizar la demostración {lab_id} realizada por el instructor."]
            else:
                scope = (
                    f"Práctica alineada con la lección «{lesson_title}», enfocada en {title}. "
                    f"Usa los conceptos del módulo y el material teórico de la lección."
                )
                outcomes = [f"Completar los objetivos del laboratorio {lab_id}."]
        else:
            if is_demo:
                scope = (
                    f"Instructor-led demonstration: «{title}». "
                    f"The instructor demonstrates the steps and commands while students observe, take notes, and analyze the procedure."
                )
                outcomes = [f"Understand and analyze demonstration {lab_id} performed by the instructor."]
            else:
                scope = (
                    f"Hands-on practice aligned with lesson «{lesson_title}», focused on {title}. "
                    f"Apply module concepts and lesson theory."
                )
                outcomes = [f"Complete the practical objectives for lab {lab_id}."]
        topics = [t for t in (lab.get("context_topics") or []) if t][:8]
        out.append(
            {
                "lab_id": lab_id,
                "lab_title": title,
                "is_demo": is_demo,
                "objectives": objectives,
                "scope": scope,
                "estimated_duration": duration,
                "bloom_level": lab.get("bloom_level") or "Apply",
                "prerequisites": [],
                "key_technologies": topics,
                "expected_outcomes": outcomes,
                "complexity": "medium",
                "module_number": lab.get("module_number"),
                "context_topics": topics,
                "lesson_title": lesson_title,
                "module_title": lab.get("module_title") or "",
            }
        )
    return out


def _parse_batch_plan_json(response_text: str) -> dict:
    """Parse JSON from model output; tolerate fenced blocks and trailing text."""
    text = response_text.strip()
    if "```json" in text:
        text = text.split("```json", 1)[1].split("```", 1)[0]
    elif "```" in text:
        text = text.split("```", 1)[1].split("```", 1)[0]
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        return json.loads(text[start : end + 1])
    raise json.JSONDecodeError("No JSON object found in model response", text, 0)


def call_openai_agent(prompt: str, api_key: str, model_id: str = DEFAULT_OPENAI_MODEL) -> str:
    """Call OpenAI API with GPT-5.6-terra compatibility."""
    try:
        import openai
        client = openai.OpenAI(api_key=api_key)
        
        # GPT-5.6-terra and reasoning models use max_completion_tokens
        if _es_modelo_de_razonamiento(model_id):
            response = client.chat.completions.create(
                model=model_id,
                messages=[
                    {"role": "user", "content": prompt}
                ],
                max_completion_tokens=32000
            )
        else:
            # GPT-4 and earlier models
            response = client.chat.completions.create(
                model=model_id,
                messages=[
                    {"role": "system", "content": "You are an expert technical instructor and lab designer."},
                    {"role": "user", "content": prompt}
                ],
                max_tokens=32000,
                temperature=0.7
            )
        
        return response.choices[0].message.content
    
    except Exception as e:
        print(f"❌ OpenAI API error: {e}")
        raise


def generate_lab_master_plan(
    labs: List[Dict[str, Any]],
    course_info: dict,
    additional_requirements: Optional[str],
    manual_reference_excerpt: Optional[str] = None,
    model_provider: str = "bedrock",
    batch_size: int = 5,
    correction: str = ""
) -> dict:
    """
    Generate comprehensive master plan for all labs using AI with batching for large courses.
    
    The AI will analyze labs in batches and create:
    - Overall objectives for the lab guide
    - Hardware requirements (aggregated)
    - Software requirements (aggregated)
    - Detailed plan for each lab with objectives and scope
    
    Args:
        labs: List of lab dictionaries
        course_info: Course metadata
        additional_requirements: User-specified requirements
        manual_reference_excerpt: Secciones relevantes del manual de referencia (fuente de verdad)
        model_provider: "bedrock" or "openai"
        batch_size: Number of labs to process per AI call (default 5)
        correction: Instrucción de corrección para el reintento de integridad referencial (A1)
    """
    
    print(f"\n{'='*70}")
    print(f"🤖 GENERATING MASTER LAB PLAN (OPTIMIZED FOR LARGE COURSES)")
    print(f"{'='*70}")
    print(f"Model Provider: {model_provider}")
    print(f"Total Labs: {len(labs)}")
    print(f"Batch Size: {batch_size} labs per AI call")
    
    # Build course context
    course_title = course_info.get('title', 'Course')
    course_description = course_info.get('description', '')
    course_level = course_info.get('level', 'intermediate')
    prerequisites = course_info.get('prerequisites', [])
    audience_profile = resolve_audience_profile(course_info)
    generate_lab_master_plan.ultimos_prompts = []
    
    # For large courses, process labs in batches to avoid token limits and timeouts
    num_batches = (len(labs) + batch_size - 1) // batch_size
    print(f"📦 Processing {len(labs)} labs in {num_batches} batch(es)")

    course_language = outline_language_code(course_info)
    BATCH_MAX_ATTEMPTS = 3

    # Paso 0 de calidad: el manual es la fuente de verdad. Se incluye el extracto
    # seleccionado por relevancia (antes se recortaba por encabezado y el modelo inventaba).
    manual_block = (
        "\nREFERENCE MANUAL (fuente de verdad para escenarios, datos, comandos y entregables):\n"
        "=== REFERENCE MANUAL CONTENT ===\n"
        f"{manual_reference_excerpt}\n"
        "=== END REFERENCE MANUAL ===\n"
        "CRITICAL: Base every lab scenario, dataset, tool, command and expected result 100% strictly "
        "on the reference manual above. Do NOT invent entities, names, figures, deliverables or "
        "procedures that are not present in the manual.\n"
        if manual_reference_excerpt and manual_reference_excerpt.strip()
        else ""
    )

    # Reintento correctivo de A1: se le devuelven al modelo los referentes que no
    # existen en ninguna fuente para que los elimine o los marque.
    correction_block = (
        "\nCORRECCIÓN OBLIGATORIA (integridad referencial):\n"
        f"{correction}\n"
        "Regla de tres niveles: solo puedes afirmar un dato si (a) está en el temario o en el "
        "manual, o (b) el propio laboratorio lo crea antes de usarlo. Si no se cumple, omítelo o "
        "escríbelo como [POR CONFIRMAR]. No inventes nombres de fichero, carpetas ni rutas.\n"
        if correction and correction.strip()
        else ""
    )

    all_lab_plans = []
    all_hardware_reqs = set()
    all_software_reqs = []
    all_overall_objectives = set()
    all_special_considerations = []
    
    for batch_idx in range(num_batches):
        start_idx = batch_idx * batch_size
        end_idx = min((batch_idx + 1) * batch_size, len(labs))
        batch_labs = labs[start_idx:end_idx]
        
        print(f"\n🔄 Processing batch {batch_idx + 1}/{num_batches} ({len(batch_labs)} labs)...")
        
        # Build labs summary for this batch
        labs_summary = []
        for lab in batch_labs:
            resumen = (
                f"[{lab['lab_id']}] Module {lab['module_number']}.{lab['lesson_number']} - "
                f"{lab['lab_title']} ({lab['duration_minutes']} min, {lab['bloom_level']})\n"
                f"  Context Topics: {', '.join(lab['context_topics']) if lab['context_topics'] else 'N/A'}"
            )
            # A5: lo que el temario declara del laboratorio se le entrega al modelo. Antes
            # no se pasaba, así que el plan escribía su propio objetivo: en el corpus real
            # 857 de 1.279 laboratorios declaran `objective` y 972 `description`.
            if lab.get("objective"):
                resumen += f"\n  DECLARED OBJECTIVE (outline, verbatim): {lab['objective']}"
            if lab.get("description"):
                resumen += f"\n  DECLARED DESCRIPTION (outline, verbatim): {lab['description']}"
            labs_summary.append(resumen)
        
        # Build prompt for AI - OPTIMIZED with shorter instructions for batches
        if num_batches == 1:
            # Single batch - full prompt
            prompt_prefix = "Create a comprehensive master plan for the entire laboratory guide."
        else:
            # Multiple batches - streamlined prompt
            prompt_prefix = f"Create a detailed plan for this batch of labs (batch {batch_idx + 1} of {num_batches})."
        
        # Build prompt for AI - OPTIMIZED with shorter instructions for batches
        if num_batches == 1:
            # Single batch - full prompt
            prompt_prefix = "Create a comprehensive master plan for the entire laboratory guide."
        else:
            # Multiple batches - streamlined prompt
            prompt_prefix = f"Create a detailed plan for this batch of labs (batch {batch_idx + 1} of {num_batches})."
        
        golden_block = ""
        if os.environ.get("PLANNER_GOLDEN_LAB", "1") != "0":
            try:
                from golden_lab_example import build_planner_golden_section

                golden_block = build_planner_golden_section(course_info)
            except Exception as exc:
                print(f"Planner golden example skipped: {exc}")
                golden_block = ""

        prompt = f"""
You are an expert technical instructor designing laboratory guides.

COURSE: {course_title}
Level: {course_level}
{'Prerequisites: ' + ', '.join(prerequisites) if prerequisites else ''}
{planner_audience_block(audience_profile, course_info)}

LABS IN THIS BATCH ({len(batch_labs)} labs):
{chr(10).join(labs_summary)}

REQUIREMENTS: {additional_requirements if additional_requirements else 'None specified'}
{manual_block}{correction_block}
{golden_block}
THOR ALIGNMENT & DEEP TECH SPEC:
- Software Version Locking: Lock ALL software requirements to exact, explicit version numbers (e.g., PostgreSQL 16.2, Python 3.12.1, Docker 26.0.0). No vague versions like "latest" or "1.x".
- Licensing & Official Sources: For every software requirement provide the official source URL and the license type. If a value is not confirmed, use [ENLACE OFICIAL] / [LICENCIA POR VALIDAR]. Never invent versions, licenses, capabilities or availability; verify against official documentation.
- Tool Separation: For courses about Copilot/assistants, distinguish Microsoft 365 Copilot, Copilot Chat, Designer, Planner and similar tools, each with its own license and configuration.
- Environmental Constants: Explicitly predefine global environment defaults in special_considerations (e.g., default database name, container names, default ports, working directories).
- Setup Guide capabilities: Express requirements as licenses, service accounts, permissions and access — not OS, IDE, shell, local paths or folder trees unless REQUIREMENTS or the syllabus explicitly names them. Use [LICENCIA POR VALIDAR] / [ENLACE OFICIAL] when unconfirmed.
- Outline Contract (A5): when a lab carries a DECLARED OBJECTIVE or DECLARED DESCRIPTION, they are the instructor's approved contract. `objectives[0]` MUST be the DECLARED OBJECTIVE copied exactly as written — do not reword, summarise, translate or split it; you may add further objectives after it. `scope` must build on the DECLARED DESCRIPTION and must not contradict it. When the outline declares nothing, derive objectives and scope from the title and topics.
- Continuity: Ensure each lab's scope builds logically on the outputs and state created by the previous lab.
- Demos & Demostraciones: For any lab designated as a Demo or containing 'Demo' in its title, this activity is an INSTRUCTOR-LED DEMONSTRATION (performed live by the instructor while students observe and take notes, NOT an individual student lab). The lab_title MUST contain the word 'Demo' and its scope/objectives must explicitly specify that it is demonstrated by the instructor.

{prompt_prefix}

Return JSON with:
{{
  "overall_objectives": ["objective 1", "objective 2"],
  "hardware_requirements": ["requirement 1", "requirement 2"],
  "software_requirements": [{{"name": "Software", "version": "Exact Version (e.g. 16.2)", "purpose": "Why needed", "installation_notes": "Brief notes", "source": "Official URL or [ENLACE OFICIAL]", "license": "License type or [LICENCIA POR VALIDAR]"}}],
  "lab_plans": [
    {{
      "lab_id": "01-01-01",
      "lab_title": "Title",
      "objectives": ["objective 1", "objective 2"],
      "scope": "Detailed description and sequential dependency description",
      "estimated_duration": 30,
      "bloom_level": "Apply",
      "prerequisites": ["prereq 1"],
      "key_technologies": ["tech 1"],
      "expected_outcomes": ["outcome 1"],
      "complexity": "easy|medium|hard"
    }}
  ],
  "special_considerations": ["Environment constants (ports, credentials, container names, DB names, directory paths)", "consideration 2"]
}}

BE SPECIFIC. Include all {len(batch_labs)} labs. Return ONLY JSON.
"""
        generate_lab_master_plan.ultimos_prompts.append(prompt)

        batch_plan = None
        for attempt in range(BATCH_MAX_ATTEMPTS):
            try:
                effective_provider = model_provider
                if effective_provider == "openai":
                    secret_data = get_secret("aurora/openai-api-key")
                    api_key = secret_data.get('api_key') or os.environ.get('OPENAI_API_KEY')
                    if not api_key:
                        print("⚠️  OpenAI API key not found, falling back to Bedrock")
                        effective_provider = "bedrock"
                    else:
                        response_text = call_openai_agent(prompt, api_key, DEFAULT_OPENAI_MODEL)

                elif effective_provider in ("google", "gemini"):
                    google_key = get_google_api_key()
                    if not google_key:
                        print("⚠️  Google API key not found, falling back to Bedrock")
                        effective_provider = "bedrock"
                    else:
                        response_text = call_gemini_agent(prompt, google_key)

                if effective_provider == "bedrock":
                    response_text = call_bedrock_agent(prompt, DEFAULT_BEDROCK_MODEL)

                batch_plan = _parse_batch_plan_json(response_text)
                lp = batch_plan.get("lab_plans") or []
                if not lp:
                    raise ValueError("Model returned empty lab_plans")
                if len(lp) < len(batch_labs):
                    raise ValueError(
                        f"Incomplete lab_plans: expected {len(batch_labs)}, got {len(lp)}"
                    )
                break
            except Exception as e:
                print(
                    f"❌ Batch {batch_idx + 1} attempt {attempt + 1}/{BATCH_MAX_ATTEMPTS}: {e}"
                )
                if attempt == BATCH_MAX_ATTEMPTS - 1:
                    print("⚠️  Batch failed after retries; continuing to next batch")
                    batch_plan = None
                else:
                    print("🔁 Retrying batch with same prompt...")

        if not batch_plan:
            continue

        try:
            # Aggregate results from this batch
            # IMPORTANT: Override AI-generated titles with exact titles from outline
            # AND extract module_number from lab_id (format: "MM-LL-NN")
            for lab_plan in batch_plan.get('lab_plans', []):
                lab_id = lab_plan.get('lab_id')
                # Find the original lab from outline to get exact title and module number
                original_lab = next((l for l in batch_labs if l['lab_id'] == lab_id), None)
                if original_lab:
                    # El título y los tópicos son del temario, no del modelo.
                    _heredar_del_temario(lab_plan, original_lab)
                    print(f"  ✓ Lab {lab_id}: Module {lab_plan['module_number']}, Title '{original_lab['lab_title']}', Demo={lab_plan.get('is_demo', False)}")
                elif lab_id:
                    # Fallback: Extract module number from lab_id (format: MM-LL-NN)
                    try:
                        module_num = int(lab_id.split('-')[0])
                        lab_plan['module_number'] = module_num
                        print(f"  ⚠️ Lab {lab_id}: Extracted module {module_num} from ID (not found in outline)")
                    except (ValueError, IndexError):
                        lab_plan['module_number'] = None
                        print(f"  ❌ Lab {lab_id}: Could not extract module number")

            all_lab_plans.extend(batch_plan.get('lab_plans', []))
            all_hardware_reqs.update(batch_plan.get('hardware_requirements', []))

            # Merge software requirements (avoid duplicates by name)
            for sw in batch_plan.get('software_requirements', []):
                if isinstance(sw, dict) and sw.get('name'):
                    if not any(s.get('name') == sw['name'] for s in all_software_reqs):
                        all_software_reqs.append(sw)

            all_overall_objectives.update(batch_plan.get('overall_objectives', []))
            all_special_considerations.extend(batch_plan.get('special_considerations', []))

            print(f"✅ Batch {batch_idx + 1} completed: {len(batch_plan.get('lab_plans', []))} lab plans generated")

        except Exception as e:
            print(f"❌ Error merging batch {batch_idx + 1} results: {e}")
            continue

    outline_fallback = False
    if labs and not all_lab_plans:
        print(
            "⚠️ No lab_plans from model after all batches — using outline-derived fallback "
            "(downstream lab generation will still run)."
        )
        all_lab_plans = build_fallback_lab_plans_from_outline(labs, course_language=course_language)
        outline_fallback = True

    # Compile final master plan
    master_plan = {
        'overall_objectives': list(all_overall_objectives),
        'hardware_requirements': list(all_hardware_reqs),
        'software_requirements': all_software_reqs,
        'lab_plans': all_lab_plans,
        'special_considerations': all_special_considerations,
        'additional_requirements': additional_requirements or ''
    }
    if outline_fallback:
        master_plan['_outline_fallback_used'] = True

    print(f"\n✅ Master plan generation complete")
    print(f"   - Overall objectives: {len(master_plan['overall_objectives'])}")
    print(f"   - Hardware requirements: {len(master_plan['hardware_requirements'])}")
    print(f"   - Software requirements: {len(master_plan['software_requirements'])}")
    print(f"   - Lab plans: {len(master_plan['lab_plans'])}")
    print(f"   - Special considerations: {len(master_plan['special_considerations'])}")
    
    return master_plan


def load_master_plan_from_s3(bucket: str, project_folder: str) -> Optional[dict]:
    """Load existing lab-master-plan.json if present (for partial regeneration)."""
    key = f"{project_folder}/labguide/lab-master-plan.json"
    try:
        response = s3_client.get_object(Bucket=bucket, Key=key)
        data = json.loads(response["Body"].read().decode("utf-8"))
        print(f"📥 Loaded existing master plan from s3://{bucket}/{key}")
        return data
    except Exception as e:
        print(f"⚠️  No existing master plan to merge (ok for full runs): {e}")
        return None


def save_master_plan_to_s3(
    bucket: str,
    project_folder: str,
    master_plan: dict
) -> str:
    """Save master plan JSON to S3."""
    try:
        key = f"{project_folder}/labguide/lab-master-plan.json"
        
        print(f"💾 Saving master plan to s3://{bucket}/{key}")
        
        s3_client.put_object(
            Bucket=bucket,
            Key=key,
            Body=json.dumps(master_plan, indent=2),
            ContentType='application/json'
        )
        
        print(f"✅ Master plan saved successfully")
        return key
    
    except Exception as e:
        print(f"❌ Error saving master plan: {e}")
        raise


def guardar_informe_referencial(
    bucket: str, project_folder: str, informe: dict, nombre: str = "referential-integrity.json"
) -> str:
    """Escribe el informe de integridad referencial del plan junto al resto de validaciones.

    Se guarda en ``{project_folder}/validation/``, el mismo prefijo que usa
    ``content_validator.save_validation_report``, para que ambos queden juntos.
    """
    try:
        key = f"{project_folder}/validation/{nombre}"
        s3_client.put_object(
            Bucket=bucket,
            Key=key,
            Body=json.dumps(informe, indent=2, ensure_ascii=False),
            ContentType='application/json',
        )
        print(f"📝 Informe de integridad referencial guardado: {key}")
        return key
    except Exception as e:
        # Un fallo al guardar el informe no debe tumbar la generación del curso.
        print(f"⚠️  No se pudo guardar el informe de integridad referencial: {e}")
        return ""


def _reintento_habilitado() -> bool:
    """Interruptor operativo: ``REFERENTIAL_RETRY=0`` deja la verificación en solo
    registro (informe), sin reintento correctivo ni cambio de contenido."""
    return os.getenv("REFERENTIAL_RETRY", "1").strip().lower() not in (
        "0", "false", "no", "off",
    )


def auditar_y_corregir_plan(master_plan: dict, fuentes: str, regenerar, max_intentos: int = 2):
    """Verificación A1 con reintento correctivo **solo sobre lo que aporta el curso**.

    A1: todo referente de fichero que el plan presenta como **entrada aportada por
    el curso** debe existir en las fuentes (temario, manual, documentos). Los que
    no existen son datos inventados: el plano donde nace el problema, porque el
    Writer los obedece después.

    El informe registra **todas** las violaciones, pero el reintento correctivo se
    dispara únicamente con las de ``confianza == "alta"`` (el contexto dice que el
    fichero lo proporciona el curso). La calibración del 19/10/2026 midió que el
    ~90 % de los marcados son ficheros que el propio laboratorio crea, que
    pertenecen al proyecto o que son salidas esperadas: reintentar sobre ellos
    haría que el modelo borrase entregables legítimos.

    Se conserva el plan con **menos** referentes de alta confianza sin declarar:
    un reintento que empeora nunca sustituye al plan anterior.

    Returns:
        ``(master_plan, informe)``
    """
    informe = auditar_plan(master_plan, fuentes)
    altas = [v for v in informe["violaciones"] if v.get("confianza") == "alta"]
    print(
        f"\n🔎 A1 integridad referencial del plan: {informe['total']} referente(s) de fichero, "
        f"{len(informe['violaciones'])} sin declarar "
        f"({len(altas)} de alta confianza: aportados por el curso)"
    )
    for v in informe["violaciones"][:10]:
        print(f"   ⚠️  {v['valor']}  (campo {v['campo']}, confianza {v.get('confianza', 'baja')})")
    if len(informe["violaciones"]) > 10:
        print(f"   … y {len(informe['violaciones']) - 10} más")

    intento = 1
    retry_altas = list(altas)
    if retry_altas and not _reintento_habilitado():
        print(
            "\nℹ️  A1: REFERENTIAL_RETRY=0 — sin reintento correctivo; "
            f"{len(retry_altas)} referente(s) de alta confianza quedan solo registrados."
        )
        retry_altas = []
    while retry_altas and intento < max_intentos:
        intento += 1
        print(f"\n🔁 Reintento correctivo del plan ({intento}/{max_intentos})")
        candidato = regenerar(mensaje_de_correccion(altas, "plan"))
        if not candidato or not candidato.get("lab_plans"):
            print("   ⚠️  El reintento no devolvió un plan utilizable; se conserva el anterior")
            break
        candidato_informe = auditar_plan(candidato, fuentes)
        altas_candidato = [
            v for v in candidato_informe["violaciones"] if v.get("confianza") == "alta"
        ]
        print(
            f"   → reintento: {len(altas_candidato)} referente(s) de alta confianza sin declarar "
            f"(anterior: {len(altas)})"
        )
        if len(altas_candidato) < len(altas):
            master_plan, informe, altas = candidato, candidato_informe, altas_candidato
            retry_altas = altas
        else:
            print("   ⚠️  El reintento no mejora; se conserva el plan anterior")
            break

    if altas and not _reintento_habilitado():
        print(
            f"\nℹ️  A1: {len(altas)} referente(s) de alta confianza sin declarar; "
            f"registrados sin reintento (REFERENTIAL_RETRY=0)."
        )
    elif altas:
        print(
            f"\n⚠️  A1: el plan conserva {len(altas)} referente(s) de alta confianza sin declarar "
            f"tras {intento} intento(s). Queda registrado en el informe de validación."
        )
    elif informe["violaciones"]:
        print(
            f"\nℹ️  A1: {len(informe['violaciones'])} referente(s) sin declarar, todos de baja "
            f"confianza (creados o existentes en el laboratorio). Solo se registran."
        )
    else:
        print("\n✅ A1: todos los referentes del plan están declarados en las fuentes")
    return master_plan, informe


def _ficha_de_hallazgo(violacion: dict, verificacion: str = "A1") -> dict:
    return {
        "verificacion": violacion.get("verificacion") or verificacion,
        "confianza": violacion.get("confianza") or "baja",
        "valor": str(violacion.get("valor") or "")[:300],
        "lab_id": violacion.get("lab_id"),
        "campo": violacion.get("campo"),
    }


def _minutos_plan_por_modulo(planes) -> dict:
    """Minutes the saved plan assigns to each module prefix (``01``, ``02``)."""
    salida: dict = {}
    for plan in planes or []:
        if not isinstance(plan, dict):
            continue
        prefijo = str(plan.get("lab_id") or "")[:2]
        if len(prefijo) != 2 or not prefijo.isdigit():
            continue
        bruto = plan.get("estimated_duration")
        if bruto in (None, ""):
            bruto = plan.get("duration_minutes") or 0
        try:
            minutos = int(bruto or 0)
        except (TypeError, ValueError):
            minutos = 0
        if minutos < 0:
            minutos = 0
        salida[prefijo] = salida.get(prefijo, 0) + minutos
    return salida


def clasificar_hallazgos_de_plan(
    referential_report: dict,
    duraciones_curso: dict,
    contrato_informe: dict,
    preflight: dict | None = None,
    ajuste_formato: dict | None = None,
) -> dict:
    """Plan-level gate after the last A1 retry and the A2/A3/A5 copies.

    High confidence blocks: undeclared files (A1), a syllabus quantity or
    duration mismatch that reconciliation did not clear (A2/A3), and an
    objective or other contract field that still disagrees (A5). Low-confidence
    referents and pre-flight signals stay warnings.

    A shorter lab count is not a mismatch when the format budget merged or
    dropped practices on purpose, or when a selective update kept a plan that
    already records that merge. A total that still exceeds the course stays blocking.
    """
    bloquean: List[dict] = []
    advertencias: List[dict] = []
    for violacion in (referential_report or {}).get("violaciones") or ():
        if not isinstance(violacion, dict):
            continue
        ficha = _ficha_de_hallazgo(violacion)
        if ficha["confianza"] == "alta":
            bloquean.append(ficha)
        else:
            advertencias.append(ficha)

    if duraciones_curso and not duraciones_curso.get("ok", True):
        ajuste = ajuste_formato or {}
        conteo_del_formato = (
            not duraciones_curso.get("excede_total")
            and not duraciones_curso.get("sobran")
            and (
                bool(ajuste.get("ajustado"))
                or bool(ajuste.get("conteo_preservado"))
            )
        )
        detalle_conteo = (
            f"cantidad/duracion: plan {duraciones_curso.get('suma_plan')} min "
            f"frente a curso {duraciones_curso.get('total_curso')}; "
            f"{duraciones_curso.get('labs_plan')} laboratorio(s) frente a "
            f"{duraciones_curso.get('labs_temario')} practica(s) del temario "
            f"(faltan {duraciones_curso.get('faltan')}, sobran {duraciones_curso.get('sobran')})"
        )
        if conteo_del_formato:
            advertencias.append({
                "verificacion": "A3",
                "confianza": "baja",
                "valor": (
                    "el presupuesto de formato reunió prácticas del temario; "
                    + detalle_conteo
                )[:300],
                "lab_id": None,
                "campo": "format_budget",
            })
        else:
            bloquean.append({
                "verificacion": "A3",
                "confianza": "alta",
                "valor": detalle_conteo,
                "lab_id": None,
                "campo": "duration",
            })

    for conflicto in (contrato_informe or {}).get("conflictos") or ():
        if not isinstance(conflicto, dict):
            continue
        bloquean.append({
            "verificacion": "A5",
            "confianza": "alta",
            "valor": (
                f"{conflicto.get('campo')}: temario «{conflicto.get('temario')}» "
                f"vs plan «{conflicto.get('plan')}»"
            )[:300],
            "lab_id": conflicto.get("lab_id"),
            "campo": conflicto.get("campo"),
        })

    for modulo in (preflight or {}).get("modulos") or ():
        senales = modulo.get("senales") or []
        if not senales:
            continue
        advertencias.append({
            "verificacion": "preflight",
            "confianza": "baja",
            "valor": (
                f"modulo {modulo.get('modulo')}: {', '.join(senales)} "
                f"({modulo.get('por_laboratorio')} min/lab)"
            )[:300],
            "lab_id": None,
            "campo": "preflight",
        })

    if bloquean:
        partes = [
            f"{h.get('verificacion')}: {h.get('valor')}"
            for h in bloquean[:12]
        ]
        resumen = ("NEEDS_REVIEW " + "; ".join(partes))[:1800]
        estado = "needs_review"
    else:
        resumen = "passed"
        estado = "passed"
    return {
        "quality_status": estado,
        "quality_summary": resumen,
        "quality_findings": bloquean,
        "quality_warnings": advertencias,
    }


def _registrar_puerta_de_plan(puerta: dict) -> None:
    estado = puerta.get("quality_status")
    hallazgos = puerta.get("quality_findings") or []
    advertencias = puerta.get("quality_warnings") or []
    if estado == "needs_review":
        print(
            f"\n🚫 QUALITY GATE: plan needs_review. {len(hallazgos)} high-confidence "
            f"finding(s) remain after retry/reconciliation and the course will not "
            f"be delivered as passed."
        )
        for hallazgo in hallazgos[:12]:
            print(f"     🚫 {hallazgo.get('verificacion')} {hallazgo.get('valor')}")
        return
    if advertencias:
        print(
            f"\n⚠️  QUALITY GATE: plan passed with {len(advertencias)} "
            f"low-confidence warning(s); generation continues."
        )
        return
    print("\n✅ QUALITY GATE: plan passed")


def lambda_handler(event, context):
    """
    Lambda handler for Lab Planner (Agent 1).
    
    Input event:
    {
        "course_bucket": "crewai-course-artifacts",
        "outline_s3_key": "uploads/xxx/outline.yaml",
        "project_folder": "251014-kubernetes-course",
        "model_provider": "bedrock",
        "lab_requirements": "Use Docker containers, focus on AWS services"
    }
    
    Output:
    {
        "statusCode": 200,
        "master_plan_key": "project/labguide/lab-master-plan.json",
        "total_labs": 15,
        "total_duration_minutes": 600,
        "project_folder": "251014-kubernetes-course",
        "bucket": "crewai-course-artifacts",
        "model_provider": "bedrock"
    }
    """
    
    print("\n" + "="*70)
    print("🧪 LAB PLANNER - AGENT 1: MASTER PLANNING")
    print("="*70)
    
    try:
        # Extract parameters. The state machine passes the whole state, so extra
        # keys are ignored and optional start fields are read with .get.
        course_bucket = event.get('course_bucket', 'crewai-course-artifacts')
        outline_key = event['outline_s3_key']
        project_folder = event['project_folder']
        model_provider = event.get('model_provider', 'bedrock')
        opcionales = leer_campos_opcionales(event)
        lab_requirements = opcionales['lab_requirements']
        manual_text_s3_key = opcionales['manual_text_s3_key']
        manual_s3_keys = opcionales['manual_s3_keys']

        # Support bedrock, openai, and google/gemini providers
        original_provider = event.get('model_provider', 'bedrock').lower()
        if original_provider in ('google', 'gemini', 'openai'):
            model_provider = original_provider
        else:
            model_provider = 'bedrock'
        
        # Support both old (modules) and new (lab_ids) parameters
        modules_to_generate = event.get('modules_to_generate')
        if modules_to_generate is None:
            # Fallback to old single-module parameter
            module_to_generate = event.get('module_to_generate', 'all')
            if module_to_generate == 'all':
                modules_to_generate = 'all'
            else:
                modules_to_generate = [int(module_to_generate)]
        elif not isinstance(modules_to_generate, list):
            modules_to_generate = [int(modules_to_generate)]
        
        # NEW: Get lab IDs to regenerate (takes priority over module filtering)
        lab_ids_to_regenerate = opcionales['lab_ids_to_regenerate']
        
        print(f"📦 Bucket: {course_bucket}")
        print(f"📄 Outline: {outline_key}")
        print(f"📁 Project: {project_folder}")
        print(f"🤖 Model: {model_provider}")
        print(f"🎯 Module Scope: {modules_to_generate}")
        if lab_ids_to_regenerate:
            print(f"🆔 Lab IDs to Regenerate: {lab_ids_to_regenerate}")
        print(f"📋 Additional Requirements: {lab_requirements if lab_requirements else 'None'}")
        print(f"📎 manual_s3_keys: {manual_s3_keys if manual_s3_keys else 'None'}")
        
        # Step 1: Load outline
        outline_data = load_outline_from_s3(course_bucket, outline_key)
        course_info = outline_data.get('course', {})
        
        # Step 2: Extract labs (filtered by lab_ids if specified, otherwise by modules)
        labs = extract_all_labs(
            outline_data,
            modules_to_generate=modules_to_generate,
            lab_ids_to_filter=lab_ids_to_regenerate
        )
        
        if not labs:
            print("⚠️  No labs found in outline! Returning success with empty plan.")
            # Return success with empty lab plan instead of error
            # This allows the workflow to continue with theory-only content
            return {
                'statusCode': 200,
                'master_plan_key': None,
                'total_labs': 0,
                'total_duration_minutes': 0,
                'project_folder': project_folder,
                'bucket': course_bucket,
                'model_provider': model_provider,
                'message': 'No lab activities found in outline - skipping lab generation',
                'quality_status': 'passed',
                'quality_summary': 'passed',
                'quality_findings': [],
                'quality_warnings': [],
            }
        
        # Inventario del temario antes del presupuesto de formato: base del informe
        # de cobertura (post_generation_audit.cobertura_del_temario).
        labs_del_temario = [
            {"lab_id": l.get("lab_id"), "titulo": l.get("lab_title"),
             "modulo": l.get("module_number"), "duracion": l.get("duration_minutes")}
            for l in labs
        ]
        # Prohibiciones explícitas del temario (informe 15/10/2026): van al prompt
        # del planificador y del writer, y el writer las audita (B10).
        prohibiciones = prohibiciones_del_temario(flatten_to_text(outline_data))
        if prohibiciones:
            print(f"🚫 Prohibiciones del temario: {[p['frase'] for p in prohibiciones]}")
        requisitos_para_el_plan = lab_requirements
        if prohibiciones:
            requisitos_para_el_plan = (
                (lab_requirements or "")
                + "\nSYLLABUS PROHIBITIONS (never plan these): "
                + "; ".join(p["frase"] for p in prohibiciones)
            ).strip()

        # Step 2b: Selección del manual de referencia (paso 0 de calidad).
        # Antes se recortaba por encabezado (man_text[:10000]) ANTES de conocer los
        # labs, así que el planeador veía ~4% de un manual real y el resto lo inventaba.
        # Ahora se seleccionan las secciones relevantes a los labs que se van a planificar.
        manual_reference_excerpt = ''
        man_text = ''
        if manual_text_s3_key:
            try:
                man_obj = s3_client.get_object(Bucket=course_bucket, Key=manual_text_s3_key)
                man_text = man_obj['Body'].read().decode('utf-8')
                manual_reference_excerpt = select_manual_context(
                    man_text,
                    query_text=f"{flatten_to_text(labs)} {flatten_to_text(course_info)}",
                    title_text=course_info.get('title', ''),
                    label='lab-planner',
                )
                print(f"📚 Manual reference text loaded in Lab Planner ({len(man_text):,} chars)")
            except Exception as man_err:
                print(f"⚠️ Could not load manual reference text in lab planner: {man_err}")
        
        # Step 3: Generate master plan with AI (with retries + outline fallback if model yields nothing)
        master_plan = generate_lab_master_plan(
            labs=labs,
            course_info=course_info,
            additional_requirements=requisitos_para_el_plan,
            manual_reference_excerpt=manual_reference_excerpt,
            model_provider=model_provider
        )

        # Step 3b (A1): integridad referencial del plan.
        # Las fuentes son el temario completo + el manual completo (no el extracto):
        # comprobar contra el extracto marcaría como inventado lo que el manual sí
        # declara pero quedó fuera de la selección por relevancia.
        referential_sources = flatten_to_text(outline_data) + "\n" + man_text
        # A2: el plan no puede cambiar una cantidad que el temario declara. Se copia
        # del temario de forma determinista, como A3 copia la duración y A5 el
        # objetivo: así el reintento de A1 no gasta una llamada en algo que se
        # arregla copiando. Va antes de la auditoría para que esta lo vea ya alineado.
        cantidades = reconciliar_cantidades(master_plan, referential_sources)
        if cantidades["corregidos"]:
            print(
                f"🔢 A2: {len(cantidades['corregidos'])} cantidad(es) del plan "
                f"ajustadas al temario"
            )
            master_plan = cantidades["plan"]
        master_plan, referential_report = auditar_y_corregir_plan(
            master_plan,
            fuentes=referential_sources,
            regenerar=lambda correccion: generate_lab_master_plan(
                labs=labs,
                course_info=course_info,
                additional_requirements=requisitos_para_el_plan,
                manual_reference_excerpt=manual_reference_excerpt,
                model_provider=model_provider,
                correction=correccion,
            ),
        )

        outline_fallback = master_plan.pop('_outline_fallback_used', False)

        plan_previo = None
        if lab_ids_to_regenerate:
            regen_set = {x for x in lab_ids_to_regenerate if x}
            existing = load_master_plan_from_s3(course_bucket, project_folder)
            plan_previo = existing
            if not existing or not existing.get("lab_plans"):
                raise ValueError(
                    "lab_ids_to_regenerate requires existing "
                    f"{project_folder}/labguide/lab-master-plan.json on s3://{course_bucket}"
                )
            fresh_by_id = {
                p["lab_id"]: p
                for p in master_plan.get("lab_plans", [])
                if p.get("lab_id")
            }
            merged_plans: List[Dict[str, Any]] = []
            for p in existing["lab_plans"]:
                lid = p.get("lab_id")
                if lid in regen_set and lid in fresh_by_id:
                    merged_plans.append(fresh_by_id[lid])
                else:
                    merged_plans.append(p)
            existing_ids = {p.get("lab_id") for p in existing["lab_plans"]}
            for lid, plan in fresh_by_id.items():
                if lid in regen_set and lid not in existing_ids:
                    merged_plans.append(plan)
            master_plan = {
                **existing,
                "lab_plans": merged_plans,
                "additional_requirements": lab_requirements or existing.get("additional_requirements", "")
            }
            print(
                f"🔀 Merged replan: {len(fresh_by_id)} lab(s) refreshed, "
                f"{len(merged_plans)} total in master plan"
            )

        # A3: el temario es el contrato de duración. Se fija antes de auditar para
        # que lo que se guarda (y lo que el Writer obedece) sea lo declarado.
        duraciones = reconciliar_duraciones(master_plan, labs)
        if duraciones["corregidos"]:
            print(
                f"⏱️  A3: {len(duraciones['corregidos'])} duración(es) del plan "
                f"ajustadas a lo que declara el temario"
            )
        # Presupuesto de volumen por laboratorio: cuántos pasos y bloques caben en
        # la duración ya fijada. Viaja en el plan para que el Writer (y quien revise
        # el curso) vea el mismo número, calculado una sola vez.
        for plan_lab in master_plan.get("lab_plans") or ():
            plan_lab["presupuesto_duracion"] = presupuesto_de_duracion(
                plan_lab.get("estimated_duration") or plan_lab.get("duration_minutes")
            )

        # A5: el temario como contrato. Lo que el temario declara del laboratorio
        # (objetivo y descripción) se copia al plan; la IA solo complementa. Va después
        # de A3 para que la duración ya esté fijada y el informe no la cuente dos veces.
        contrato = reconciliar_contrato(master_plan, labs)
        if contrato["anadidos"] or contrato["reordenados"]:
            print(
                f"📌 A5: {len(contrato['anadidos'])} objetivo(s) del temario copiados al plan"
                f"{f', {len(contrato['reordenados'])} reordenados' if contrato['reordenados'] else ''} "
                f"sobre {contrato['con_declaracion']} laboratorio(s) con declaración"
            )
        contrato_informe = auditar_contrato(master_plan, labs)
        if not contrato_informe["ok"]:
            print(
                f"📌 A5: {len(contrato_informe['conflictos'])} conflicto(s) entre el plan y el "
                f"temario en {contrato_informe['labs']} laboratorio(s)"
            )

        # B10: lo que la actividad del temario nombra (citas y nombres propios de su
        # objetivo y descripción) queda en el plan para el writer y el informe de
        # cobertura. Se calcula sobre lo que A5 copió del temario, antes de que el
        # presupuesto de formato fusione prácticas.
        elementos_por_lab = {}
        for plan_lab in master_plan.get("lab_plans") or ():
            elementos = elementos_requeridos(
                f"{plan_lab.get('outline_objective') or ''}. "
                f"{plan_lab.get('outline_description') or ''}"
            )
            if elementos:
                plan_lab["elementos_del_temario"] = elementos
                elementos_por_lab[plan_lab.get("lab_id")] = elementos
        master_plan["prohibiciones_del_temario"] = prohibiciones

        # Format budget gate. Pre-flight used to print and continue; practices that
        # do not fit the syllabus profile are merged or dropped before the writer runs.
        # A selective update keeps the labs the caller asked to regenerate.
        if lab_ids_to_regenerate:
            if os.environ.get("FORMAT_RECAP_SELECTIVE", "1") == "0":
                ajuste_formato = sin_ajuste(
                    course_info, master_plan, motivo="actualizacion_selectiva"
                )
            else:
                ajuste_formato = escalar_plan_existente(course_info, master_plan)
            preflight = preflight_duracion(
                course_info,
                master_plan.get("lab_plans") or [],
                minutos_plan=_minutos_plan_por_modulo(master_plan.get("lab_plans")),
            )
        else:
            preflight_previo = preflight_duracion(
                course_info, master_plan.get("lab_plans") or []
            )
            ajuste_formato = aplicar_presupuesto_de_formato(course_info, master_plan)
            preflight = preflight_duracion(
                course_info,
                master_plan.get("lab_plans") or [],
                minutos_plan=_minutos_plan_por_modulo(master_plan.get("lab_plans")),
            )
            if ajuste_formato.get("ajustado"):
                preflight["antes"] = {
                    "avisos": preflight_previo.get("avisos"),
                    "modulos": preflight_previo.get("modulos"),
                }
                print(
                    f"⏱️  Formato {ajuste_formato.get('perfil')}: "
                    f"{ajuste_formato.get('labs_antes')} práctica(s) / "
                    f"{ajuste_formato.get('suma_antes')} min → "
                    f"{ajuste_formato.get('labs_despues')} / "
                    f"{ajuste_formato.get('suma_despues')} min"
                )
        preflight["gate"] = {
            "aplicado": bool(ajuste_formato.get("ajustado")),
            "perfil": ajuste_formato.get("perfil"),
            "excede": bool(ajuste_formato.get("excede")),
        }
        if ajuste_formato.get("excede"):
            # The format cap never fails the course. The plan ships and the
            # overrun is a warning on the quality report.
            aviso = (
                "format budget could not fit the plan inside the syllabus "
                f"({ajuste_formato.get('suma_despues')} min, "
                f"ceiling {ajuste_formato.get('techo_curso')})"
            )
            print(f"⚠️  {aviso}")
            ajuste_formato["quality_warning"] = aviso
            preflight.setdefault("avisos", 0)
            if isinstance(preflight.get("avisos"), int):
                preflight["avisos"] = preflight["avisos"] + 1
        if preflight["avisos"] and not ajuste_formato.get("ajustado"):
            print(
                f"⏱️  Pre-flight: {preflight['avisos']} aviso(s) de duración en "
                f"{preflight['modulos_con_aviso']} módulo(s) del temario"
            )

        # Una práctica fusionada por el presupuesto conserva los elementos del
        # temario de todas sus fuentes.
        for plan_lab in master_plan.get("lab_plans") or ():
            fuentes = [
                f.get("lab_id") for f in plan_lab.get("syllabus_items_combined") or ()
                if isinstance(f, dict)
            ]
            if fuentes:
                unidos = []
                for fuente in fuentes:
                    for elemento in elementos_por_lab.get(fuente) or ():
                        if elemento not in unidos:
                            unidos.append(elemento)
                if unidos:
                    plan_lab["elementos_del_temario"] = unidos

        # Selective regeneration plans only the requested labs, then merges them
        # into the saved plan. The count audit has to see the whole syllabus,
        # not that subset, or every partial update looks like extra labs.
        labs_para_conteo = labs
        if lab_ids_to_regenerate:
            labs_para_conteo = extract_all_labs(
                outline_data, modules_to_generate="all"
            )
        duraciones_curso = auditar_duraciones_curso(
            master_plan, labs_para_conteo, course_info.get("total_duration_minutes")
        )
        if not duraciones_curso["ok"]:
            print(
                f"⏱️  A3: plan de {duraciones_curso['suma_plan']} min sobre un curso de "
                f"{duraciones_curso['total_curso']} min; "
                f"{duraciones_curso['labs_plan']} laboratorio(s) frente a "
                f"{duraciones_curso['labs_temario']} práctica(s) del temario"
            )

        # Reauditoría sobre el plan final (tras el merge parcial, si lo hubo): es el
        # plan que realmente se guarda y el que el Writer va a obedecer.
        referential_report = auditar_plan(master_plan, referential_sources)

        lab_plan_list = master_plan.get("lab_plans") or []
        duration_sum = sum(
            int(p.get("estimated_duration") or p.get("duration_minutes") or 30)
            for p in lab_plan_list
        )

        # CRITICAL: Add total_labs to root level for State Machine validation
        master_plan["total_labs"] = len(lab_plan_list)
        master_plan["additional_requirements"] = lab_requirements or master_plan.get("additional_requirements", "")

        # Add metadata (including language for LabWriter)
        course_language = outline_language_code(course_info)
        master_plan['metadata'] = {
            'generated_at': datetime.utcnow().isoformat(),
            'model_provider': model_provider,
            'course_title': course_info.get('title', 'Unknown'),
            'course_description': course_info.get('description') or '',
            'course_level': course_info.get('level') or '',
            'course_language': course_language,  # Pass language to LabWriter
            'audience_profile': resolve_audience_profile(course_info),
            'total_labs': len(lab_plan_list),
            'total_duration_minutes': duration_sum,
            'additional_requirements': lab_requirements,
            'lab_plans_source': 'outline_fallback' if outline_fallback else 'ai',
            'lab_plans_count': len(lab_plan_list),
            'labs_del_temario': labs_del_temario,
            'referential_integrity': {
                'check': 'A1',
                'total_referentes': referential_report['total'],
                'violaciones': referential_report['violaciones'],
                'ok': referential_report['ok'],
            },
            'duration_integrity': {
                'check': 'A3',
                **duraciones_curso,
                'corregidos': duraciones['corregidos'],
                'con_contrato': duraciones['con_contrato'],
                'sin_contrato': duraciones['sin_contrato'],
            },
            'contract_integrity': contrato_informe,
            'quantity_integrity': {
                'check': 'A2',
                'corregidos': cantidades['corregidos'],
            },
            'preflight_duracion': preflight,
            'format_budget': ajuste_formato,
            # C2: el entorno que la petición declara, extraído de forma
            # determinista. Es la misma lista que auditará el Writer.
            'entorno_declarado': entorno_de_peticion(lab_requirements),
        }

        ajuste_para_puerta = dict(ajuste_formato or {})
        if lab_ids_to_regenerate and not ajuste_para_puerta.get("ajustado"):
            presupuesto_previo = ((plan_previo or {}).get("metadata") or {}).get("format_budget") or {}
            ya_reunido = bool(presupuesto_previo.get("ajustado")) or any(
                isinstance(plan, dict) and plan.get("syllabus_items_combined")
                for plan in (master_plan.get("lab_plans") or ())
            )
            if ya_reunido:
                ajuste_para_puerta["conteo_preservado"] = True
        puerta = clasificar_hallazgos_de_plan(
            referential_report,
            duraciones_curso,
            contrato_informe,
            preflight,
            ajuste_formato=ajuste_para_puerta,
        )
        master_plan['metadata']['quality_gate'] = puerta
        _registrar_puerta_de_plan(puerta)

        guardar_informe_referencial(course_bucket, project_folder, referential_report)
        guardar_informe_referencial(
            course_bucket,
            project_folder,
            {**duraciones_curso, "corregidos": duraciones["corregidos"]},
            nombre="duration-integrity.json",
        )
        guardar_informe_referencial(
            course_bucket,
            project_folder,
            contrato_informe,
            nombre="contract-integrity.json",
        )
        
        # Template tokens are filled from the course, then neutralized. The plan
        # is saved either way; a leftover is a warning, not a failure.
        hallazgo_tokens = None
        try:
            master_plan, hallazgo_tokens = sanear_plan_maestro(master_plan, course_info)
        except Exception as token_exc:
            print(f"⚠️  No se pudo sanear el plan de laboratorios: {token_exc}")

        try:
            from golden_lab_example import reparar_copia_del_ejemplo

            master_plan, copiados = reparar_copia_del_ejemplo(master_plan, course_info)
            if copiados:
                puerta.setdefault("quality_warnings", []).append({
                    "verificacion": "golden_copy",
                    "confianza": "baja",
                    "valor": (
                        "El plan reutilizaba nombres del ejemplo: "
                        + ", ".join(copiados)
                        + ". / The plan reused example names: "
                        + ", ".join(copiados)
                        + "."
                    )[:300],
                    "lab_id": None,
                    "campo": "golden_example",
                })
        except Exception as copia_exc:
            print(f"⚠️  No se pudo revisar la copia del ejemplo: {copia_exc}")

        # Step 4: Save to S3
        master_plan_key = save_master_plan_to_s3(
            bucket=course_bucket,
            project_folder=project_folder,
            master_plan=master_plan
        )
        try:
            if os.environ.get("PROMPT_MANIFEST", "1") != "0":
                from golden_lab_example import construir_manifiesto_prompt

                prompts = getattr(generate_lab_master_plan, "ultimos_prompts", None) or []
                manifiesto = construir_manifiesto_prompt(
                    prompts[-1] if prompts else "",
                    rol="planner",
                    course_info=course_info,
                    audience=resolve_audience_profile(course_info),
                )
                if manifiesto:
                    s3_client.put_object(
                        Bucket=course_bucket,
                        Key=f"{project_folder}/labguide/planner-prompt-manifest.json",
                        Body=json.dumps(manifiesto, ensure_ascii=False, indent=2).encode("utf-8"),
                        ContentType="application/json",
                    )
        except Exception as manifiesto_exc:
            print(f"⚠️  No se pudo guardar el manifiesto del planner: {manifiesto_exc}")
        
        print(f"\n{'='*70}")
        if puerta["quality_status"] == "needs_review":
            print(
                "🚫 LAB PLANNING NEEDS REVIEW: high-confidence syllabus findings "
                "remain. The plan is saved and the course continues."
            )
        else:
            print(f"✅ LAB PLANNING COMPLETED SUCCESSFULLY")
        print(f"   quality_status: {puerta['quality_status']}")
        print(f"{'='*70}\n")
        
        respuesta = {
            'statusCode': 200,
            'master_plan_key': master_plan_key,
            'total_labs': len(lab_plan_list),
            'total_duration_minutes': duration_sum,
            'project_folder': project_folder,
            'bucket': course_bucket,
            'model_provider': model_provider,
            'lab_plans_source': master_plan['metadata'].get('lab_plans_source', 'ai'),
            'quality_status': puerta['quality_status'],
            'quality_summary': puerta['quality_summary'],
            'quality_findings': puerta['quality_findings'],
            'quality_warnings': puerta['quality_warnings'],
        }
        if hallazgo_tokens:
            respuesta['quality_issue'] = hallazgo_tokens
        return respuesta
    
    except KeyError as e:
        print(f"❌ Missing required parameter: {e}")
        return {
            'statusCode': 400,
            'error': f'Missing required parameter: {e}'
        }
    
    except Exception as e:
        print(f"❌ Unexpected error: {e}")
        import traceback
        traceback.print_exc()
        return {
            'statusCode': 500,
            'error': str(e)
        }
