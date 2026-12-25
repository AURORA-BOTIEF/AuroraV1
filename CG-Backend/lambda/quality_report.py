"""Build the owner-facing quality report for one course execution.

The course is delivered either way. This report is what the owner reads.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Optional


def _texto(valor: Any, limite: int = 4000) -> str:
    if valor is None:
        return ""
    if isinstance(valor, str):
        texto = valor
    else:
        try:
            texto = json.dumps(valor, ensure_ascii=False, default=str)
        except TypeError:
            texto = str(valor)
    return texto[:limite]


def _entrada(event: dict) -> dict:
    bruto = event.get("input") if isinstance(event, dict) else None
    if isinstance(bruto, dict):
        return bruto
    return event if isinstance(event, dict) else {}


def _issues_desde_objeto(quality_issues: Any) -> list:
    if not isinstance(quality_issues, dict):
        return []
    issues = []
    for clave, valor in quality_issues.items():
        if clave in ("ready",) and not isinstance(valor, dict):
            continue
        if isinstance(valor, dict):
            issues.append(
                {
                    "step": valor.get("step") or clave,
                    "error": _texto(valor.get("error") if "error" in valor else valor),
                    "severity": valor.get("severity") or "warning",
                    "deliverable": valor.get("deliverable") or "",
                }
            )
        elif valor not in (None, "", [], {}):
            issues.append(
                {
                    "step": clave,
                    "error": _texto(valor),
                    "severity": "warning",
                    "deliverable": "",
                }
            )
    return issues


def _anadir_si_falta(issues: list, step: str, error: Any, severity: str, deliverable: str = "") -> None:
    if error in (None, "", [], {}):
        return
    if any(item.get("step") == step for item in issues):
        return
    issues.append(
        {
            "step": step,
            "error": _texto(error),
            "severity": severity,
            "deliverable": deliverable,
        }
    )


def _cuerpo_setup(datos: dict) -> dict:
    """Read the Setup Guide payload. The Lambda body is a JSON string."""
    resultado = datos.get("setup_guide_result")
    if not isinstance(resultado, dict):
        return {}
    payload = resultado.get("Payload") if isinstance(resultado.get("Payload"), dict) else resultado
    if not isinstance(payload, dict):
        return {}
    cuerpo = payload.get("body")
    if isinstance(cuerpo, str):
        try:
            cuerpo = json.loads(cuerpo)
        except json.JSONDecodeError:
            cuerpo = {}
    if not isinstance(cuerpo, dict):
        cuerpo = {}
    else:
        cuerpo = dict(cuerpo)
    if isinstance(payload.get("quality_issue"), dict):
        cuerpo["quality_issue"] = payload["quality_issue"]
    if payload.get("placeholders") and not cuerpo.get("placeholders"):
        cuerpo["placeholders"] = payload["placeholders"]
    return cuerpo


# A content warning names the deliverable. Only an absent file uses a "missing" label.
_AUSENTES = {"PDF missing", "PPT missing", "book missing", "lab guide missing"}


def _pdf_de_setup_existe(datos: dict) -> bool:
    cuerpo = _cuerpo_setup(datos)
    if cuerpo.get("setup_guide_pdf_key"):
        return True
    resultado = datos.get("setup_guide_result")
    payload = resultado.get("Payload") if isinstance(resultado, dict) else None
    if isinstance(payload, dict) and payload.get("setup_guide_pdf_key"):
        return True
    return False


def entregables_ausentes(issues: list, datos: Optional[dict] = None) -> list:
    """File labels for artifacts that were not produced.

    ``deliverable: "Setup Guide"`` is the token warning. It is not a missing
    PDF. A missing PDF is ``PDF missing``, and only when that file is absent.
    """
    datos = datos or {}
    pdf_existe = _pdf_de_setup_existe(datos)
    ausentes = set()
    for item in issues or []:
        entrega = (item or {}).get("deliverable") or ""
        if not entrega:
            continue
        if entrega == "Setup Guide":
            continue
        if entrega == "PDF missing" and pdf_existe:
            continue
        if entrega in _AUSENTES or entrega.endswith(" missing"):
            ausentes.add(entrega)
    return sorted(ausentes)


def _hallazgo_de_payload(datos: dict, nodo: str) -> Optional[dict]:
    resultado = datos.get(nodo)
    if not isinstance(resultado, dict):
        return None
    payload = resultado.get("Payload") if isinstance(resultado.get("Payload"), dict) else resultado
    if not isinstance(payload, dict):
        return None
    hallazgo = payload.get("quality_issue")
    return hallazgo if isinstance(hallazgo, dict) else None


def _sumar_ratio(nodo, acum: dict, vistos: set) -> None:
    """Add every theory_demo_ratio dict found under the execution state."""
    if id(nodo) in vistos:
        return
    vistos.add(id(nodo))
    if isinstance(nodo, dict):
        ratio = nodo.get("theory_demo_ratio")
        if isinstance(ratio, dict) and "theory" in ratio and "demo" in ratio:
            acum["theory"] += int(ratio.get("theory") or 0)
            acum["demo"] += int(ratio.get("demo") or 0)
        for valor in nodo.values():
            if isinstance(valor, (dict, list)):
                _sumar_ratio(valor, acum, vistos)
    elif isinstance(nodo, list):
        for item in nodo:
            if isinstance(item, (dict, list)):
                _sumar_ratio(item, acum, vistos)


def _sumar_tokens(nodo, acum: dict, vistos: set) -> None:
    if id(nodo) in vistos:
        return
    vistos.add(id(nodo))
    if isinstance(nodo, dict):
        cuentas = nodo.get("template_token_counts")
        if isinstance(cuentas, dict) and ("filled" in cuentas or "neutralized" in cuentas):
            acum["filled"] += int(cuentas.get("filled") or 0)
            acum["neutralized"] += int(cuentas.get("neutralized") or 0)
        # One count per lab batch, collected by CombineLabResults (the writer
        # neutralizes each lab; the lab guide builder then finds nothing left).
        por_lote = nodo.get("lab_template_token_counts")
        if isinstance(por_lote, list):
            for cuenta in por_lote:
                if isinstance(cuenta, dict):
                    acum["filled"] += int(cuenta.get("filled") or 0)
                    acum["neutralized"] += int(cuenta.get("neutralized") or 0)
        for valor in nodo.values():
            if isinstance(valor, (dict, list)):
                _sumar_tokens(valor, acum, vistos)
    elif isinstance(nodo, list):
        for item in nodo:
            if isinstance(item, (dict, list)):
                _sumar_tokens(item, acum, vistos)


def _payload_setup(datos: dict) -> dict:
    resultado = datos.get("setup_guide_result")
    if not isinstance(resultado, dict):
        return {}
    payload = resultado.get("Payload") if isinstance(resultado.get("Payload"), dict) else resultado
    return payload if isinstance(payload, dict) else {}


def _tokens_del_evento(datos: dict) -> dict:
    acum = {"filled": 0, "neutralized": 0}
    _sumar_tokens(datos, acum, set())
    # The Setup Guide stores filled/neutralized on its JSON body. The walker
    # does not parse that string, so QA2's 10 neutralized tokens were missing.
    # Skip them when the payload already carries template_token_counts.
    cuerpo = _cuerpo_setup(datos)
    payload = _payload_setup(datos)
    ya_contados = isinstance(payload.get("template_token_counts"), dict)
    if not ya_contados and (
        "tokens_filled" in cuerpo or "tokens_neutralized" in cuerpo
    ):
        acum["filled"] += int(cuerpo.get("tokens_filled") or 0)
        acum["neutralized"] += int(cuerpo.get("tokens_neutralized") or 0)
    rellenos = acum["filled"]
    neutralizados = acum["neutralized"]
    return {
        "filled": rellenos,
        "neutralized": neutralizados,
        "label": (
            f"{rellenos} rellenos, {neutralizados} neutralizados. / "
            f"{rellenos} filled, {neutralizados} neutralized."
        ),
    }


def _es_titulo_demo(titulo: str) -> bool:
    """A syllabus title or label, not a passing mention of the word demo."""
    texto = (titulo or "").lower().strip()
    if not texto:
        return False
    if texto.startswith(("demo", "demostración", "demostracion")):
        return True
    return bool(re.search(r"(demo\s*:|\[demo\]|\(demo\))", texto))


def _titulos_de_lecciones(datos: dict) -> list:
    """Syllabus titles that survived into the execution. Prefer the flat list."""
    planos = datos.get("all_lesson_keys")
    if isinstance(planos, list) and planos:
        return [
            str(item.get("lesson_title") or item.get("title") or "")
            for item in planos
            if isinstance(item, dict)
        ]
    titulos = []

    def caminar(nodo, vistos: set) -> None:
        if id(nodo) in vistos:
            return
        vistos.add(id(nodo))
        if isinstance(nodo, dict):
            claves = nodo.get("lesson_keys")
            if isinstance(claves, list):
                for item in claves:
                    if isinstance(item, dict):
                        titulos.append(str(item.get("lesson_title") or item.get("title") or ""))
            for valor in nodo.values():
                if isinstance(valor, (dict, list)):
                    caminar(valor, vistos)
        elif isinstance(nodo, list):
            for item in nodo:
                if isinstance(item, (dict, list)):
                    caminar(item, vistos)

    caminar(datos, set())
    return titulos


def _ratio_de_titulos(datos: dict) -> dict:
    """Count lessons whose syllabus title is Demo. The map drops theory_demo_ratio."""
    teoria = 0
    demo = 0
    for titulo in _titulos_de_lecciones(datos):
        if not titulo:
            continue
        if _es_titulo_demo(titulo):
            demo += 1
        else:
            teoria += 1
    total = teoria + demo
    return {
        "theory": teoria,
        "demo": demo,
        "demo_share": round(demo / total, 2) if total else 0,
        "label": f"{demo} demos / {teoria} teoría. / {demo} demos / {teoria} theory.",
        "source": "syllabus_titles",
    }


def _ratio_de_lista(titulos: list, fuente: str) -> dict:
    teoria = 0
    demo = 0
    for titulo in titulos:
        if not titulo:
            continue
        if _es_titulo_demo(titulo):
            demo += 1
        else:
            teoria += 1
    total = teoria + demo
    return {
        "theory": teoria,
        "demo": demo,
        "demo_share": round(demo / total, 2) if total else 0,
        "label": f"{demo} demos / {teoria} teoría. / {demo} demos / {teoria} theory.",
        "source": fuente,
    }


def _es_seccion_fuera_de_leccion(leccion, titulo: str) -> bool:
    """Module intros and generated sections are not lessons.

    ``BOOK_LESSON_ONLY=0`` counts every entry. Book Statistics is the lesson
    count; intros (``is_intro``) and summaries must not inflate it.
    """
    if os.environ.get("BOOK_LESSON_ONLY", "1") == "0":
        return False
    if isinstance(leccion, dict) and (
        leccion.get("is_intro")
        or leccion.get("is_summary")
        or leccion.get("isSpecialSection")
        or leccion.get("is_special")
    ):
        return True
    nombre = str(titulo or "").strip().lower()
    if nombre.startswith((
        "resumen del capítulo",
        "resumen del capitulo",
        "chapter summary",
        "book statistics",
    )):
        return True
    numero = leccion.get("lesson_number") if isinstance(leccion, dict) else None
    if nombre in {"introducción", "introduccion", "introduction"} and numero in (0, "0", None):
        return True
    fichero = str((leccion or {}).get("filename") or "").lower() if isinstance(leccion, dict) else ""
    if "lesson-0-intro" in fichero or "lesson-summary" in fichero:
        return True
    return False


def _titulos_del_libro(libro: dict) -> list:
    titulos = []
    for modulo in (libro or {}).get("modules") or []:
        if not isinstance(modulo, dict):
            continue
        for leccion in modulo.get("lessons") or []:
            if isinstance(leccion, dict):
                titulo = str(leccion.get("title") or leccion.get("lesson_title") or "")
            elif isinstance(leccion, str):
                titulo = leccion
            else:
                continue
            if _es_seccion_fuera_de_leccion(leccion if isinstance(leccion, dict) else None, titulo):
                continue
            titulos.append(titulo)
    return titulos


def _libro_del_evento(datos: dict) -> dict:
    """Book JSON already on the event, or Generated_Course_Book_data.json in S3.

    ``THEORY_DEMO_FROM_BOOK=0`` skips this. A missing file or missing
    credentials leaves the ratio unchanged. It never fails the report.
    """
    if os.environ.get("THEORY_DEMO_FROM_BOOK", "1") == "0":
        return {}
    libro = datos.get("theory_book")
    if isinstance(libro, dict) and libro.get("modules"):
        return libro
    clave = str(datos.get("theory_book_json_key") or "")
    bucket = str(datos.get("course_bucket") or "")
    if not clave or not bucket:
        return {}
    try:
        import boto3
        cuerpo = boto3.client("s3").get_object(Bucket=bucket, Key=clave)["Body"].read()
        cargado = json.loads(cuerpo)
    except Exception:
        return {}
    return cargado if isinstance(cargado, dict) else {}


def _es_fichero_demo(nombre: str) -> bool:
    base = str(nombre or "").rsplit("/", 1)[-1].lower()
    if base.startswith("demo"):
        return True
    return bool(re.search(r"lesson-\d+-demo(?:-|\.)", base))


def _nombres_de_lecciones(datos: dict) -> list:
    """Lesson file names already listed, or the lessons/ prefix in S3."""
    if os.environ.get("THEORY_DEMO_FROM_BOOK", "1") == "0":
        return []
    nombres = [
        str(item)
        for item in (datos.get("lesson_filenames") or [])
        if item
    ]
    if nombres:
        return nombres
    bucket = str(datos.get("course_bucket") or "")
    project = str(datos.get("project_folder") or "").strip("/")
    if not bucket or not project:
        return []
    try:
        import boto3
        respuesta = boto3.client("s3").list_objects_v2(
            Bucket=bucket, Prefix=f"{project}/lessons/"
        )
    except Exception:
        return []
    return [
        str(item.get("Key") or "")
        for item in respuesta.get("Contents") or []
        if str(item.get("Key") or "").endswith(".md")
    ]


def _ratio_del_evento(datos: dict) -> dict:
    acum = {"theory": 0, "demo": 0}
    _sumar_ratio(datos, acum, set())
    teoria = acum["theory"]
    demo = acum["demo"]
    total = teoria + demo
    if total == 0 and os.environ.get("THEORY_DEMO_RATIO", "1") != "0":
        por_titulo = _ratio_de_titulos(datos)
        if por_titulo["theory"] + por_titulo["demo"]:
            return por_titulo
        titulos_libro = _titulos_del_libro(_libro_del_evento(datos))
        if any(titulos_libro):
            return _ratio_de_lista(titulos_libro, "book_titles")
        ficheros = _nombres_de_lecciones(datos)
        if ficheros:
            return _ratio_de_lista(
                ["Demo: " + nombre if _es_fichero_demo(nombre) else nombre for nombre in ficheros],
                "lesson_files",
            )
    return {
        "theory": teoria,
        "demo": demo,
        "demo_share": round(demo / total, 2) if total else 0,
        "label": f"{demo} demos / {teoria} teoría. / {demo} demos / {teoria} theory.",
    }


def construir_informe_de_calidad(event: dict) -> dict:
    """Flatten warnings, placeholders, fallback models, and missing files."""
    datos = _entrada(event)
    issues = _issues_desde_objeto(datos.get("quality_issues"))
    _anadir_si_falta(issues, "InvokeSetupGuide", datos.get("setup_guide_error"), "error", "PDF missing")
    cuerpo_setup = _cuerpo_setup(datos)
    hallazgo_setup = cuerpo_setup.get("quality_issue")
    if isinstance(hallazgo_setup, dict):
        _anadir_si_falta(
            issues,
            hallazgo_setup.get("step") or "InvokeSetupGuide",
            hallazgo_setup.get("error"),
            hallazgo_setup.get("severity") or "warning",
            hallazgo_setup.get("deliverable") or "Setup Guide",
        )
    for nodo in ("lab_planner_result", "master_lab_plan_result"):
        hallazgo_plan = _hallazgo_de_payload(datos, nodo)
        if isinstance(hallazgo_plan, dict):
            _anadir_si_falta(
                issues,
                hallazgo_plan.get("step") or "InvokeLabPlanner",
                hallazgo_plan.get("error"),
                hallazgo_plan.get("severity") or "warning",
                hallazgo_plan.get("deliverable") or "",
            )
    _anadir_si_falta(issues, "InvokeDeckBuilder", datos.get("decks_error"), "error", "PPT missing")
    hallazgo_deck = _hallazgo_de_payload(datos, "decks_result")
    if isinstance(hallazgo_deck, dict):
        _anadir_si_falta(
            issues,
            hallazgo_deck.get("step") or "InvokeDeckBuilder",
            hallazgo_deck.get("error"),
            hallazgo_deck.get("severity") or "warning",
            hallazgo_deck.get("deliverable") or "",
        )
    _anadir_si_falta(issues, "InvokePostGenerationAudit", datos.get("audit_error"), "warning", "")
    _anadir_si_falta(issues, "InvokeBookBuilder", datos.get("book_error"), "error", "book missing")
    _anadir_si_falta(issues, "InvokeLabGuideBuilder", datos.get("lab_guide_error"), "error", "lab guide missing")

    for aviso in datos.get("quality_warnings") or []:
        if isinstance(aviso, dict):
            issues.append(
                {
                    "step": "lab_quality",
                    "error": _texto(aviso),
                    "severity": "warning",
                    "deliverable": "",
                }
            )
    for revision in datos.get("labs_needing_review") or []:
        if isinstance(revision, dict):
            issues.append(
                {
                    "step": "lab_quality",
                    "error": _texto(revision),
                    "severity": "warning",
                    "deliverable": "",
                }
            )

    placeholders = list(datos.get("placeholders") or [])
    for token in cuerpo_setup.get("placeholders") or []:
        if isinstance(token, str) and token:
            placeholders.append({"kind": "setup_guide", "token": token})
        elif isinstance(token, dict) and token.get("token"):
            placeholders.append({"kind": "setup_guide", "token": token["token"]})
    for marca in datos.get("theory_placeholders") or []:
        if marca in (True, "true"):
            placeholders.append({"kind": "lesson", "placeholder": True})
    for aviso in datos.get("theory_warnings") or []:
        if aviso:
            _anadir_si_falta(issues, "GenerateBatchContent", aviso, "warning", "")
    failed = list(datos.get("failed_lab_ids") or [])
    models = datos.get("models_used") or []
    if isinstance(models, dict):
        models = [models]

    cuentas_tokens = _tokens_del_evento(datos)
    if cuentas_tokens["neutralized"]:
        issues.append(
            {
                "step": "template_tokens",
                "error": cuentas_tokens["label"],
                "severity": "warning",
                "deliverable": "",
            }
        )

    entregado = event.get("status", "success") != "failed"
    return {
        "project_folder": datos.get("project_folder") or event.get("project_folder") or "",
        "delivered": bool(entregado),
        "quality_issues": issues,
        "placeholders": placeholders,
        "failed_lab_ids": failed,
        "models_used": models,
        "missing_deliverables": entregables_ausentes(issues, datos),
        "theory_demo_ratio": _ratio_del_evento(datos),
        "template_token_counts": cuentas_tokens,
        "resume": {
            "lab_ids_to_regenerate": failed,
            "LAB_SKIP_IF_EXISTS": "true",
            "note": (
                "Start a new execution with lab_ids_to_regenerate set to failed_lab_ids. "
                "LAB_SKIP_IF_EXISTS=true reuses finished labs. A lab whose file contains "
                "AURORA_PLACEHOLDER_PENDING_REGENERATION is regenerated. "
                "Inicie una ejecución con lab_ids_to_regenerate igual a failed_lab_ids. "
                "LAB_SKIP_IF_EXISTS=true reutiliza los laboratorios ya terminados. "
                "Un laboratorio cuya ficha contiene AURORA_PLACEHOLDER_PENDING_REGENERATION se regenera."
            ),
        },
    }


def informe_tiene_hallazgos(informe: dict) -> bool:
    if not isinstance(informe, dict):
        return False
    return bool(
        informe.get("quality_issues")
        or informe.get("placeholders")
        or informe.get("failed_lab_ids")
        or informe.get("missing_deliverables")
    )


def alerta_al_propietario(informe: dict, execution_arn: str = "", project_folder: str = "") -> tuple:
    """Bilingual owner alert. Spanish first, then English. Not sent to the learner."""
    proyecto = project_folder or informe.get("project_folder") or "proyecto"
    arn = execution_arn or "N/A"
    lineas = []
    for item in informe.get("quality_issues") or []:
        entrega = f" [{item.get('deliverable')}]" if item.get("deliverable") else ""
        lineas.append(f"- {item.get('severity', 'warning')} {item.get('step')}{entrega}: {item.get('error')}")
    if informe.get("failed_lab_ids"):
        lineas.append("- failed_lab_ids: " + ", ".join(str(x) for x in informe["failed_lab_ids"]))
    if informe.get("placeholders"):
        lineas.append("- placeholders: " + _texto(informe["placeholders"], 1500))
    if informe.get("models_used"):
        lineas.append("- models_used: " + _texto(informe["models_used"], 1500))
    detalle = "\n".join(lineas) or "(sin detalle / no detail)"
    subject = f"Aurora quality report / informe de calidad: {proyecto}"
    texto = f"""Informe de calidad para el propietario. El curso se entregó al usuario.
Quality report for the owner. The course was delivered to the learner.

Proyecto / Project: {proyecto}
Execution ARN: {arn}
Informe / Report: {proyecto}/validation/quality-report.json

{detalle}

Para regenerar solo los laboratorios fallidos, inicie una ejecución con
lab_ids_to_regenerate igual a failed_lab_ids y LAB_SKIP_IF_EXISTS=true.
To regenerate only the failed labs, start an execution with
lab_ids_to_regenerate set to failed_lab_ids and LAB_SKIP_IF_EXISTS=true.
"""
    return subject, texto
