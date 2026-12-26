"""Cobertura temario ↔ laboratorios y prohibiciones del temario (informe 15/10, punto 3).

- ``elementos_requeridos``: citas y nombres propios que la actividad del temario
  nombra; el planificador los deja en ``elementos_del_temario`` de cada lab.
- ``prohibiciones_del_temario`` / ``usos_prohibidos``: lo que el temario prohíbe
  («no se usará VBA ni macros»); va al prompt del planificador y del writer.
- B10 en el writer: prohibición usada → reintento (por defecto); elemento ausente →
  informe (reintento con ``LAB_RETRY_SYLLABUS_ITEMS=1``).
- ``validation/syllabus-coverage.json`` en la auditoría posterior.

    python test_cobertura_temario.py
"""

import json
import os
import sys

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.join(_HERE, "lambda", "strands_lab_writer"))

from referent_check import (  # noqa: E402
    auditar_laboratorio,
    elementos_ausentes,
    elementos_requeridos,
    mensaje_de_correccion,
    prohibiciones_del_temario,
    usos_prohibidos,
)
from test_referent_check import _LAB_PLAN, _cargar_modulo, _ejecutar_writer  # noqa: E402
import test_post_generation_audit as tpga  # noqa: E402

_ACTIVIDAD = (
    'Crear un flujo en Power Automate que lea el archivo "Ventas Q1" y publique '
    "el resumen en Microsoft Teams. Usar SharePoint como origen."
)
_TEMARIO_PROHIBE = "Este curso no usará macros VBA ni Power Query. Fuera del alcance: Copilot Studio."


def _valores(elementos):
    return [e["valor"] for e in elementos]


def test_elementos_requeridos_citas_y_nombres_propios():
    assert _valores(elementos_requeridos(_ACTIVIDAD)) == [
        "Ventas Q1", "Power Automate", "Microsoft Teams", "SharePoint",
    ]


def test_al_principio_de_frase_la_primera_mayuscula_no_cuenta():
    assert _valores(elementos_requeridos("Crear Tablas Dinámicas en Excel.")) == ["Tablas Dinámicas"]
    assert elementos_requeridos("Revisar el informe y crear un resumen.") == []


def test_elementos_ausentes_ignora_acentos_mayusculas_y_espacios():
    md = "Abre ventas q1 en Sharepoint y publícalo en microsoft teams."
    assert elementos_ausentes(md, elementos_requeridos(_ACTIVIDAD)) == ["Power Automate"]


def test_prohibiciones_y_usos():
    prohibiciones = prohibiciones_del_temario(_TEMARIO_PROHIBE)
    assert prohibiciones == [
        {"frase": "no usará macros VBA ni Power Query", "terminos": ["macros VBA", "Power Query"]},
        {"frase": "Fuera del alcance: Copilot Studio", "terminos": ["Copilot Studio"]},
    ], prohibiciones
    assert prohibiciones_del_temario("No se requiere experiencia previa.") == []
    md = "Paso 1: abre el editor de macros VBA.\nSin usar Power Query, filtra la tabla."
    assert [u["termino"] for u in usos_prohibidos(md, prohibiciones)] == ["macros VBA"]


def test_b10_en_la_auditoria_y_en_la_correccion():
    informe = auditar_laboratorio(
        "### Paso 1\nAbre el editor de macros VBA y publica en Microsoft Teams.",
        fuentes="",
        elementos_del_temario=elementos_requeridos(_ACTIVIDAD),
        prohibiciones=prohibiciones_del_temario(_TEMARIO_PROHIBE),
    )
    b10 = [v for v in informe["violaciones"] if v["verificacion"] == "B10"]
    tipos = sorted({v["tipo"] for v in b10})
    assert tipos == ["elemento_del_temario", "prohibicion"], b10
    mensaje = mensaje_de_correccion(b10, "lab")
    assert "Power Automate" in mensaje and "PROHÍBE" in mensaje and "macros VBA" in mensaje


_LAB_CON_VBA = """# Lab 01-01-01: Analizar la demanda historica

### Paso 1: Preparar el analisis
Abra el archivo datos_ventas.xlsx y grabe una macro con macros VBA.
"""
_LAB_SIN_VBA = _LAB_CON_VBA.replace("grabe una macro con macros VBA", "filtre la tabla")


def _plan_con(**extra):
    return {
        "lab_plans": [{**_LAB_PLAN, **extra}],
        "prohibiciones_del_temario": prohibiciones_del_temario(_TEMARIO_PROHIBE),
    }


def test_el_writer_reintenta_si_usa_algo_prohibido_por_el_temario():
    resultado, _, contextos = _ejecutar_writer(_plan_con(), [_LAB_CON_VBA, _LAB_SIN_VBA], max_intentos=3)
    assert resultado["statusCode"] == 200, resultado
    assert len(contextos) == 2, "B10 (prohibición) reintenta por defecto"
    assert "macros VBA" in (contextos[1].get("referential_correction") or "")
    assert contextos[0]["prohibiciones_del_temario"], "las prohibiciones llegan al contexto del prompt"


def test_elemento_ausente_solo_reintenta_con_el_interruptor():
    plan = _plan_con(elementos_del_temario=[{"valor": "Power Automate", "tipo": "nombre"}])
    _, informes, contextos = _ejecutar_writer(plan, [_LAB_SIN_VBA, _LAB_SIN_VBA], max_intentos=3)
    assert len(contextos) == 2, "por defecto se reintenta una sola vez, señalándolo (26/12/2026)"
    assert "Power Automate" in contextos[1]["omission_correction"]
    os.environ["LAB_OMISSION_RETRY"] = "0"
    try:
        _, _, contextos = _ejecutar_writer(plan, [_LAB_SIN_VBA, _LAB_SIN_VBA], max_intentos=3)
        assert len(contextos) == 1, "sin el reintento propio, el elemento ausente solo se informa"
    finally:
        os.environ.pop("LAB_OMISSION_RETRY", None)
    os.environ["LAB_RETRY_SYLLABUS_ITEMS"] = "1"
    try:
        _, _, contextos = _ejecutar_writer(plan, [_LAB_SIN_VBA, _LAB_SIN_VBA], max_intentos=3)
        assert len(contextos) == 3, "con el interruptor reintenta hasta agotar intentos"
    finally:
        os.environ.pop("LAB_RETRY_SYLLABUS_ITEMS", None)


def test_el_prompt_del_writer_lista_elementos_y_prohibiciones():
    modulo = _cargar_modulo("strands_lab_writer", os.path.join("lambda", "strands_lab_writer"))
    lab = {**_LAB_PLAN, "elementos_del_temario": [{"valor": "Power Automate"}]}
    prompt = modulo._compact_single_lab_prompt(
        lab,
        {"target_language": "Spanish",
         "prohibiciones_del_temario": prohibiciones_del_temario(_TEMARIO_PROHIBE)},
        "", "resumen",
    )
    assert "SYLLABUS ITEMS THIS LAB MUST COVER" in prompt and "Power Automate" in prompt
    assert "SYLLABUS PROHIBITIONS" in prompt and "Copilot Studio" in prompt


def test_el_planificador_deja_elementos_prohibiciones_e_inventario():
    modulo = _cargar_modulo("strands_lab_planner", os.path.join("lambda", "strands_lab_planner"))
    temario = {
        "course": {
            "title": "Automatización con Microsoft 365",
            "description": _TEMARIO_PROHIBE,
            "modules": [{"title": "Flujos", "lab_activities": [
                {"title": "Flujo de ventas", "duration_minutes": 30, "objective": _ACTIVIDAD},
            ]}],
        }
    }
    peticiones = []

    def plan_simulado(labs, additional_requirements=None, **kwargs):
        peticiones.append(additional_requirements or "")
        return {"lab_plans": [{"lab_id": l["lab_id"], "lab_title": l["lab_title"],
                               "estimated_duration": 30, "objectives": ["x"]} for l in labs]}

    guardado = {}
    modulo.load_outline_from_s3 = lambda bucket, key: temario
    modulo.generate_lab_master_plan = plan_simulado
    modulo.save_master_plan_to_s3 = lambda bucket, project_folder, master_plan: (
        guardado.update(plan=json.loads(json.dumps(master_plan))) or "k")
    modulo.guardar_informe_referencial = lambda *a, **k: ""
    respuesta = modulo.lambda_handler({"outline_s3_key": "p/o.yaml", "project_folder": "p"}, None)
    assert respuesta["statusCode"] == 200, respuesta
    assert "SYLLABUS PROHIBITIONS" in peticiones[0] and "macros VBA" in peticiones[0]
    plan = guardado["plan"]
    assert [p["frase"] for p in plan["prohibiciones_del_temario"]] == [
        "no usará macros VBA ni Power Query", "Fuera del alcance: Copilot Studio"]
    assert _valores(plan["lab_plans"][0]["elementos_del_temario"]) == [
        "Ventas Q1", "Power Automate", "Microsoft Teams", "SharePoint"]
    assert plan["metadata"]["labs_del_temario"] == [
        {"lab_id": "01-00-01", "titulo": "Flujo de ventas", "modulo": 1, "duracion": 30}]


def test_la_auditoria_escribe_la_cobertura_del_temario():
    modulo = tpga._cargar_modulo("post_generation_audit", os.path.join("lambda", "post_generation_audit"))
    plan = {
        "metadata": {"labs_del_temario": [
            {"lab_id": "01-00-01", "titulo": "A"}, {"lab_id": "01-00-02", "titulo": "B"},
            {"lab_id": "02-00-01", "titulo": "C"},
        ]},
        "prohibiciones_del_temario": prohibiciones_del_temario(_TEMARIO_PROHIBE),
        "lab_plans": [
            {"lab_id": "01-00-01", "lab_title": "A y B", "fusionado_de": ["01-00-01", "01-00-02"],
             "elementos_del_temario": [{"valor": "Power Automate"}, {"valor": "SharePoint"}]},
            {"lab_id": "02-00-01", "lab_title": "C"},
        ],
    }
    s3 = tpga._S3Simulado({
        "p/labguide/lab-master-plan.json": json.dumps(plan).encode("utf-8"),
        "p/labguide/lab-01-00-01-flujo.md": "Usa Power Automate con macros VBA.".encode("utf-8"),
        "p/labguide/inputs/01-00-01/Ventas.xlsx": b"PK",
    })
    modulo.s3 = s3
    modulo.revisar_enlaces = lambda bucket, project_folder: {"resumen": {"publicos": 0, "muertos": 0}}
    respuesta = modulo.lambda_handler({"project_folder": "p", "course_bucket": "b"}, None)
    assert respuesta["statusCode"] == 200, respuesta
    informe = json.loads(s3.objetos["p/validation/syllabus-coverage.json"])
    assert informe["resumen"] == {
        "practicas_del_temario": 3, "practicas_cubiertas": 2, "practicas_fusionadas": 1,
        "practicas_descartadas_por_formato": 0, "elementos_del_temario": 2, "elementos_cubiertos": 1, "cobertura_elementos": 0.5,
        "prohibiciones": 2, "prohibiciones_incumplidas": 1, "ok": False,
    }, informe["resumen"]
    estados = {p["lab_id"]: (p["estado"], p["fusionado_en"]) for p in informe["practicas"]}
    assert estados == {"01-00-01": ("cubierta", None), "01-00-02": ("cubierta", "01-00-01"),
                       "02-00-01": ("sin_laboratorio", None)}
    assert informe["incumplimientos"][0]["termino"] == "macros VBA"
    assert respuesta["resumen_cobertura"]["practicas_cubiertas"] == 2


def test_la_cobertura_lee_el_presupuesto_de_formato():
    """format_budget.py fusiona con ``syllabus_items_combined`` y descarta en
    ``metadata.format_budget``: el informe distingue fusionada, descartada y ausente."""
    modulo = tpga._cargar_modulo("post_generation_audit", os.path.join("lambda", "post_generation_audit"))
    plan = {
        "metadata": {
            "labs_del_temario": [
                {"lab_id": "01-00-01"}, {"lab_id": "01-00-02"}, {"lab_id": "02-00-01"},
                {"lab_id": "03-00-01"},
            ],
            "format_budget": {"modulos": [{"descartados": [{"lab_id": "02-00-01", "titulo": "C"}]}]},
        },
        "lab_plans": [
            {"lab_id": "01-00-01", "lab_title": "A y B",
             "syllabus_items_combined": [{"lab_id": "01-00-01"}, {"lab_id": "01-00-02"}]},
        ],
    }
    s3 = tpga._S3Simulado({
        "p/labguide/lab-master-plan.json": json.dumps(plan).encode("utf-8"),
        "p/labguide/lab-01-00-01-a.md": b"Laboratorio.",
    })
    modulo.s3 = s3
    informe = modulo.cobertura_del_temario("b", "p")
    estados = {p["lab_id"]: (p["estado"], p["fusionado_en"]) for p in informe["practicas"]}
    assert estados == {
        "01-00-01": ("cubierta", None), "01-00-02": ("cubierta", "01-00-01"),
        "02-00-01": ("descartada_por_formato", None), "03-00-01": ("sin_laboratorio", None),
    }, estados
    assert informe["resumen"]["practicas_descartadas_por_formato"] == 1
    assert not informe["resumen"]["ok"]


def test_prohibiciones_con_ambito():
    assert prohibiciones_del_temario("No usar Power Automate en este curso.") == [
        {"frase": "No usar Power Automate en este curso", "terminos": ["Power Automate"]}]
    assert prohibiciones_del_temario("Do not use Copilot Studio in this course.")[0]["terminos"] == [
        "Copilot Studio"]


if __name__ == "__main__":
    pruebas = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    fallos = []
    for nombre, funcion in pruebas:
        try:
            funcion()
        except Exception as exc:  # noqa: BLE001
            fallos.append(nombre)
            print(f"FALLO  {nombre}: {exc!r}")
        else:
            print(f"ok     {nombre}")
    print(f"\n{len(pruebas) - len(fallos)}/{len(pruebas)} pruebas correctas")
    sys.exit(1 if fallos else 0)
