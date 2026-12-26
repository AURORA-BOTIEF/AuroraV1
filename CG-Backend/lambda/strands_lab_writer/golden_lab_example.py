"""
Few-shot golden lab slice for the compact lab writer prompt (THOR audit item 9).

Loads a small on-disk fixture and injects it when the lab plan looks like a fully
specified technical practice (duration + declared outline contract + technologies).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from typing import Any, Dict, Tuple

# Stable marker for unit tests (also appears in the prompt header).
GOLDEN_LAB_SECTION_MARKER = "QUALITY REFERENCE LAB (FEW-SHOT — LPI-010 target)"

_FIXTURE_NAME = "golden_lab_lpi010_slice.md"


def _fixture_path() -> str:
    return os.path.join(os.path.dirname(__file__), "fixtures", _FIXTURE_NAME)


def load_golden_lab_slice() -> str:
    """Return the curated markdown slice; empty string if the fixture is missing."""
    path = _fixture_path()
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def _is_spanish_target(target_language: str) -> bool:
    tl = (target_language or "").lower()
    return "spanish" in tl or "español" in tl or tl.startswith("es")


def _plan_is_fully_specified(lab_plan: dict) -> bool:
    """Outline contract + duration: the syllabus supplied enough structure to anchor quality."""
    duration = lab_plan.get("estimated_duration") or lab_plan.get("duration_minutes")
    try:
        duration_ok = duration is not None and int(duration) > 0
    except (TypeError, ValueError):
        duration_ok = False
    if not duration_ok:
        return False

    objective = (lab_plan.get("outline_objective") or "").strip()
    descripcion = (lab_plan.get("outline_description") or "").strip()
    if objective or descripcion:
        return True

    objectives = lab_plan.get("objectives") or []
    technologies = lab_plan.get("key_technologies") or []
    return bool(objectives and technologies)


def _is_demo_lab(lab_plan: dict) -> bool:
    if lab_plan.get("is_demo"):
        return True
    if str(lab_plan.get("lab_type", "")).lower() == "demo":
        return True
    title = str(lab_plan.get("lab_title", "")).lower()
    return "demo" in title or "demostración" in title or "demostracion" in title


def _plan_is_technical(lab_plan: dict) -> bool:
    if _is_demo_lab(lab_plan):
        return False

    tech_blob = " ".join(
        str(x) for x in (lab_plan.get("key_technologies") or []) + (lab_plan.get("objectives") or [])
    ).lower()
    scope = str(lab_plan.get("scope") or "").lower()
    combined = f"{tech_blob} {scope}"
    technical_tokens = (
        "linux",
        "bash",
        "shell",
        "python",
        "docker",
        "kubernetes",
        "sql",
        "powershell",
        "cli",
        "ubuntu",
        "red hat",
        "rhel",
        "lpi",
        "devops",
        "git",
        "network",
        "seguridad",
        "sistema operativo",
    )
    return any(token in combined for token in technical_tokens)


def should_include_golden_lab_example(lab_plan: dict, master_context: Dict[str, Any]) -> bool:
    """Gate: inject the few-shot only for non-demo technical labs with syllabus anchors."""
    if _is_demo_lab(lab_plan):
        return False
    if not _plan_is_fully_specified(lab_plan):
        return False
    if not _plan_is_technical(lab_plan):
        return False
    if not load_golden_lab_slice():
        return False
    return True


_CLOUD_SLICE = """
# Cloud console reference (shape only)
- Objective: open the console and confirm one resource.
- Step: sign in to the cloud console.
- Expected output: the resource `golden-bucket-aurora` is listed on `vm-golden-01`.
- Check: the account `admin-golden` sees the resource state.
No copie estos nombres. / Do not copy these names.
""".strip()

_M365_SLICE = """
# Microsoft 365 Copilot reference (shape only)
- Objective: open the app and produce one visible result.
- Step: the instructor opens the workbook.
- Expected output: `ContosoGolden.xlsx` shows the drafted table on `golden-host-m365`.
- Check: the user `adele.golden@contoso.example` sees the table.
No copie estos nombres. / Do not copy these names.
""".strip()

# Names that belong to the fixture, not to the course. Longer tokens first.
_TOKENS_POR_TIPO = {
    "cli": (
        "/home/alumno/lab-permisos/",
        "scripts/backup.sh",
        "informe.txt",
    ),
    "cloud": (
        "golden-bucket-aurora",
        "vm-golden-01",
        "admin-golden",
    ),
    "m365": (
        "adele.golden@contoso.example",
        "ContosoGolden.xlsx",
        "golden-host-m365",
    ),
}


def curso_para_tipo(course_info=None, audience=None) -> dict:
    """The same fields the planner classifies, plus a Copilot audience.

    A course code such as MS-4019 does not say Copilot. The audience profile
    and the description do, and the planner already used them.
    """
    info = dict(course_info or {})
    perfil = audience or {}
    if perfil.get("is_copilot_productivity"):
        info["description"] = (
            str(info.get("description") or "") + " Microsoft 365 Copilot"
        ).strip()
    return info


def tipo_de_ejemplo(course_info=None) -> str:
    """Pick CLI/Linux, cloud console, or M365/Copilot from the course text."""
    if isinstance(course_info, str):
        texto = course_info
    else:
        info = course_info or {}
        texto = " ".join(
            str(info.get(clave) or "")
            for clave in ("title", "description", "level", "name", "language")
        )
    bajo = texto.lower()
    if any(marca in bajo for marca in ("copilot", "microsoft 365", "m365", "office 365")):
        return "m365"
    if any(
        marca in bajo
        for marca in (
            "aws",
            "azure",
            "gcp",
            "cloud console",
            "consola cloud",
            "cloud",
            "nube",
            "portal.azure",
        )
    ):
        return "cloud"
    return "cli"


def _slice_por_tipo(tipo: str) -> str:
    if tipo == "cloud":
        return _CLOUD_SLICE
    if tipo == "m365":
        return _M365_SLICE
    return load_golden_lab_slice()


def build_planner_golden_section(course_info=None) -> str:
    """Few-shot for the lab planner. ``PLANNER_GOLDEN_LAB=0`` returns empty.

    ``GOLDEN_BY_TYPE=1`` selects the CLI/Linux, cloud console, or M365/Copilot
    slice. The LPI-010 marker stays on every slice. The planner is told not to
    copy the fixture's file names, hostnames, or user names.
    """
    if os.environ.get("PLANNER_GOLDEN_LAB", "1") == "0":
        return ""
    tipo = "cli"
    if os.environ.get("GOLDEN_BY_TYPE", "1") != "0":
        tipo = tipo_de_ejemplo(course_info)
    slice_md = _slice_por_tipo(tipo)
    if not slice_md:
        return ""
    return (
        f"{GOLDEN_LAB_SECTION_MARKER}:\n"
        "Use this slice as the shape of a lab plan: "
        "metadata, one objective, numbered steps, expected output and a check. "
        "Do not copy its file names, hostnames, user names, paths or commands into this course. "
        "Úselo como forma del plan (metadatos, objetivo, pasos, salida esperada "
        "y comprobación). No copie sus ficheros, nombres de equipo, usuarios, rutas ni comandos.\n\n"
        f"{slice_md}\n"
    )


_SECRETO_RE = re.compile(
    r"(?i)(api[_-]?key\s*[:=]|secret\s*[:=]|password\s*[:=]|bearer\s+[a-z0-9]|akia[0-9a-z]{8}|BEGIN (?:RSA |OPENSSH )?PRIVATE)"
)
_SLICE_ID = {"cli": "lpi010", "cloud": "cloud-console", "m365": "m365-copilot"}


def construir_manifiesto_prompt(
    texto: str,
    *,
    rol: str,
    course_info=None,
    audience=None,
    lab_id: str = "",
) -> dict:
    """Evidence of the prompt that was sent. ``PROMPT_MANIFEST=0`` returns nothing.

    The stored text is truncated and dropped when it looks like a secret.
    """
    if os.environ.get("PROMPT_MANIFEST", "1") == "0":
        return {}
    cuerpo = texto or ""
    secreto = bool(_SECRETO_RE.search(cuerpo))
    tipo = tipo_de_ejemplo(curso_para_tipo(course_info, audience))
    perfil = audience or {}
    guardado = "" if secreto else cuerpo[:20000]
    return {
        "role": rol,
        "lab_id": lab_id or "",
        "golden_slice_id": _SLICE_ID.get(tipo, tipo),
        "lpi010_marker": GOLDEN_LAB_SECTION_MARKER in cuerpo,
        "course_type": tipo,
        "audience": {
            "profile": perfil.get("profile") or "",
            "is_copilot_productivity": bool(perfil.get("is_copilot_productivity")),
            "is_short_course": bool(perfil.get("is_short_course")),
            "is_business_course": bool(perfil.get("is_business_course")),
        },
        "prompt_chars": len(cuerpo),
        "prompt_included": bool(guardado),
        "prompt_sha256": hashlib.sha256(guardado.encode("utf-8")).hexdigest() if guardado else "",
        "prompt": guardado,
    }


def reparar_copia_del_ejemplo(plan, course_info=None) -> Tuple[Any, list]:
    """Replace fixture names copied into a plan. ``GOLDEN_ANTI_COPY=0`` leaves it.

    A failed rewrite keeps the plan and still returns the names that were found,
    so the caller can record a low warning. This never raises.
    """
    if os.environ.get("GOLDEN_ANTI_COPY", "1") == "0" or not isinstance(plan, dict):
        return plan, []
    tipo = "cli"
    if os.environ.get("GOLDEN_BY_TYPE", "1") != "0":
        tipo = tipo_de_ejemplo(course_info)
    try:
        texto = json.dumps(plan, ensure_ascii=False)
    except TypeError:
        return plan, []
    avisos = []
    for token in _TOKENS_POR_TIPO.get(tipo) or ():
        if token in texto:
            texto = texto.replace(token, "[DEL TEMARIO] / [FROM THE SYLLABUS]")
            avisos.append(token)
    if not avisos:
        return plan, []
    try:
        return json.loads(texto), avisos
    except json.JSONDecodeError:
        return plan, avisos


def build_golden_lab_prompt_section(
    lab_plan: dict,
    master_context: Dict[str, Any],
) -> str:
    """Spanish/English wrapper around the fixture; empty when gated off."""
    if not should_include_golden_lab_example(lab_plan, master_context):
        return ""

    tipo = "cli"
    if os.environ.get("GOLDEN_BY_TYPE", "1") != "0":
        tipo = tipo_de_ejemplo(
            curso_para_tipo(
                {
                    "title": master_context.get("course_title") or "",
                    "description": master_context.get("course_description") or "",
                    "level": master_context.get("course_level") or "",
                    "language": master_context.get("target_language") or "",
                },
                master_context.get("audience_profile"),
            )
        )
    slice_md = _slice_por_tipo(tipo)
    if not slice_md:
        return ""

    is_spanish = _is_spanish_target(master_context.get("target_language", ""))
    if is_spanish:
        intro = (
            f"{GOLDEN_LAB_SECTION_MARKER}:\n"
            "**Imite la estructura de secciones, la tabla de metadatos y el "
            "formato de cada paso** (Objetivo, Instrucciones numeradas, Salida esperada, Verificación). "
            "No copie nombres de ficheros, equipos ni usuarios: adapte al temario actual.\n"
        )
    else:
        intro = (
            f"{GOLDEN_LAB_SECTION_MARKER}:\n"
            "**Mirror section headings, the metadata table, and per-step fields** (Objective, "
            "numbered Instructions, Expected output, Verification). Do not copy file names, "
            "hostnames, or user names; adapt to the current lab specification.\n"
        )
    return f"{intro}\n---BEGIN GOLDEN LAB SLICE---\n{slice_md}\n---END GOLDEN LAB SLICE---\n"