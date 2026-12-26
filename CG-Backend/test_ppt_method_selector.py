"""The PPT method chosen in the dialog reaches every step (24/12/2026).

The "Generar Presentación del Curso" dialog sends ``ppt_mode``: ``direct``
(default, the new method) or ``html`` (the earlier HTML conversion).
PptBatchOrchestrator puts it on every batch task and in the state machine
input; the state machine passes it to the slide generator, which keeps it in
the deck structure for the merge and the export.

    python test_ppt_method_selector.py
"""

import importlib.util
import json
import os
import sys

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
# The orchestrator creates AWS clients when it loads: no profile, fake keys.
if not os.environ.get("AWS_PROFILE"):
    os.environ.pop("AWS_PROFILE", None)
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
_HERE = os.path.dirname(os.path.abspath(__file__))
_LAMBDA = os.path.join(_HERE, "lambda")


def _cargar(ruta, nombre):
    carpeta = os.path.dirname(ruta)
    if carpeta not in sys.path:
        sys.path.insert(0, carpeta)
    spec = importlib.util.spec_from_file_location(nombre, ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


orq = _cargar(os.path.join(_LAMBDA, "ppt_batch_orchestrator", "ppt_batch_orchestrator.py"), "orq_metodo")
skills = _cargar(os.path.join(_LAMBDA, "strands_infographic_generator", "pptx_skills.py"), "skills_metodo")

_LOTES = [{"batch_index": 0, "lesson_start": 1, "lesson_end": 3, "batch_size": 3, "total_lessons": 3}]


def test_normaliza_el_metodo():
    assert orq.normalize_ppt_mode("direct") == "direct"
    assert orq.normalize_ppt_mode(" HTML ") == "html"
    assert orq.normalize_ppt_mode(None) == ""
    assert orq.normalize_ppt_mode("pdf") == ""


def test_cada_lote_lleva_el_metodo():
    for modo in ("direct", "html"):
        tareas = orq.create_ppt_batch_tasks("b", "p", _LOTES, ppt_mode=modo)
        assert [t["ppt_mode"] for t in tareas] == [modo]
    # A request without a method still has the key, so the state machine's
    # "$.ppt_mode" path always resolves.
    assert orq.create_ppt_batch_tasks("b", "p", _LOTES)[0]["ppt_mode"] == ""


def test_la_maquina_de_estados_pasa_el_metodo_al_generador():
    with open(os.path.join(_HERE, "ppt_batch_orchestrator_state_machine.json"), encoding="utf-8") as f:
        definicion = f.read()
    assert '"ppt_mode.$": "$.ppt_mode"' in definicion
    json.loads(definicion)


def test_el_generador_respeta_el_metodo_pedido():
    antes = os.environ.pop("PPT_MODE", None)
    try:
        assert skills.resolver_modo({"ppt_mode": "html"}) == "html"
        assert skills.resolver_modo({"ppt_mode": "direct"}) == "direct"
        assert skills.resolver_modo({"ppt_mode": ""}) == "direct"
        # The export reads the method kept in the deck structure.
        assert skills.resolver_modo({}, {"ppt_mode": "html"}) == "html"
    finally:
        if antes is not None:
            os.environ["PPT_MODE"] = antes


def test_el_orquestador_lee_el_metodo_del_cuerpo():
    with open(os.path.join(_LAMBDA, "ppt_batch_orchestrator", "ppt_batch_orchestrator.py"), encoding="utf-8") as f:
        codigo = f.read()
    assert "normalize_ppt_mode(body.get('ppt_mode'))" in codigo
    assert "'ppt_mode': ppt_mode," in codigo.split("state_machine_input = {", 1)[1].split("}", 1)[0]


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
