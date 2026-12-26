"""Pruebas del glosario del deck (QA6, 30/11/2026).

El BookBuilder escribió 3 términos y los tres eran encabezados de la plantilla de demo
(«Conceptos demostrados por el instructor», «Referencia a la Demostración del Instructor»,
«Resultado esperado»). Estas pruebas fijan que esos encabezados no son términos y que el
glosario alcanza un mínimo de términos reales tomados del temario o de las lecciones.

No requieren AWS ni red:

    python test_glossary_filter.py
    pytest test_glossary_filter.py
"""

import json
import os
import sys

import yaml

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "lambda"))

import book_builder as bb  # noqa: E402

_QA6 = os.path.join(_HERE, "test_data", "qa6")

_PLANTILLA = (
    "Conceptos demostrados por el instructor",
    "Referencia a la Demostración del Instructor",
    "Resultado esperado",
    "Resultado Esperado",
    "Resumen de la Demostración",
    "Duración estimada",
    "Contexto",
    "Concepts demonstrated by the instructor",
    "Instructor demonstration reference",
    "Expected result",
    "Demonstration summary",
    "Estimated duration",
)


def _modulos():
    with open(os.path.join(_QA6, "book_modules.json"), encoding="utf-8") as fh:
        datos = json.load(fh)
    return [
        (m["module_number"], {"title": m["module_title"], "lessons": m["lessons"]})
        for m in datos
    ]


def _temario():
    with open(os.path.join(_QA6, "outline.yaml"), encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def test_los_encabezados_de_plantilla_no_son_terminos():
    for titulo in _PLANTILLA:
        assert not bb.is_valid_glossary_term(titulo, is_spanish=True), titulo
        assert not bb.is_valid_glossary_term(titulo, is_spanish=False), titulo
    assert bb.is_valid_glossary_term("Agente de Copilot", is_spanish=True)
    assert bb.is_valid_glossary_term("Retrieval Augmented Generation", is_spanish=False)
    os.environ["GLOSSARY_TEMPLATE_FILTER"] = "0"
    try:
        assert bb.is_valid_glossary_term("Resultado esperado", is_spanish=True)
    finally:
        os.environ.pop("GLOSSARY_TEMPLATE_FILTER", None)


def _titulos_como_antes(prueba):
    """Before 26/12/2026 a definition that only touched a title's words was enough."""
    def con_interruptor():
        os.environ["GLOSSARY_STRICT_TITLES"] = "0"
        try:
            prueba()
        finally:
            os.environ.pop("GLOSSARY_STRICT_TITLES", None)
    con_interruptor.__name__ = prueba.__name__
    return con_interruptor


def test_un_titulo_del_temario_solo_entra_si_una_frase_lo_define():
    entradas = bb.extract_glossary_entries(_modulos(), True, max_entries=80, outline_data=_temario())
    assert {e["term"] for e in entradas} == {"Microsoft 365 Copilot", "Microsoft Teams", "SharePoint"}


@_titulos_como_antes
def test_qa6_el_glosario_ya_no_tiene_encabezados_de_plantilla_y_llega_al_minimo():
    entradas = bb.extract_glossary_entries(_modulos(), True, max_entries=80, outline_data=_temario())
    terminos = [e["term"] for e in entradas]
    assert len(entradas) >= 10, terminos
    assert not [t for t in terminos if bb._es_encabezado_de_plantilla(t)], terminos
    assert len(set(t.lower() for t in terminos)) == len(terminos)
    for e in entradas:
        assert bb.is_valid_glossary_definition(e["definition"], is_spanish=True), e
        assert e["fuente"] in ("temario", "leccion")
    assert not any("evaluaci" in t.lower() for t in terminos), terminos
    # Since 24/12/2026 an outline title needs a definition about it. This one's
    # «definition» is an introduction («En el entorno empresarial actual, las
    # organizaciones buscan…»), so it stays out; the switch restores it.
    assert "Qué son los agentes" not in terminos
    os.environ["GLOSSARY_KEEP_TOPIC_TITLES"] = "1"
    try:
        antes = bb.extract_glossary_entries(_modulos(), True, max_entries=80, outline_data=_temario())
    finally:
        os.environ.pop("GLOSSARY_KEEP_TOPIC_TITLES", None)
    assert "Qué son los agentes" in [e["term"] for e in antes]


def test_qa6_sin_temario_los_titulos_de_las_lecciones_dan_los_terminos():
    entradas = bb.extract_glossary_entries(_modulos(), True, max_entries=80, outline_data=None)
    terminos = [e["term"] for e in entradas]
    assert len(entradas) >= 10, terminos
    assert not [t for t in terminos if t.lower().startswith(("demo", "1.", "2."))], terminos
    assert all(e["fuente"] == "leccion" for e in entradas)


@_titulos_como_antes
def test_los_terminos_de_respaldo_se_reparten_entre_modulos():
    entradas = bb.extract_glossary_entries(_modulos(), True, max_entries=80, outline_data=_temario())
    por_modulo = set()
    temario = _temario()["course"]["modules"]
    titulos = {
        bb._termino_del_temario(l["title"]): i
        for i, m in enumerate(temario)
        for l in m.get("lessons") or ()
    }
    for e in entradas:
        if e["term"] in titulos:
            por_modulo.add(titulos[e["term"]])
    assert len(por_modulo) >= 3, por_modulo


def test_glossary_min_terms_cero_solo_filtra():
    os.environ["GLOSSARY_MIN_TERMS"] = "0"
    try:
        entradas = bb.extract_glossary_entries(_modulos(), True, max_entries=80, outline_data=_temario())
        os.environ["GLOSSARY_TERMS_FROM"] = "lessons"
        de_lecciones = bb.extract_glossary_entries(_modulos(), True, max_entries=80, outline_data=_temario())
    finally:
        os.environ.pop("GLOSSARY_MIN_TERMS", None)
        os.environ.pop("GLOSSARY_TERMS_FROM", None)
    assert de_lecciones == []
    # Since 23/12/2026 the terms come from the outline: the names it uses that the
    # lessons explain (Microsoft Teams, SharePoint…). No lesson title fills a floor.
    titulos = {
        bb._termino_del_temario(l["title"])
        for m in _temario()["course"]["modules"]
        for l in m.get("lessons") or ()
    }
    assert not [e for e in entradas if e["term"] in titulos], entradas
    assert all(e["fuente"] == "temario" for e in entradas), entradas


def test_si_las_lecciones_ya_dan_terminos_el_respaldo_no_agrega_nada():
    contenido = "\n".join(
        f"- **Termino{chr(65 + i)}**: Definición completa del concepto número {i} del curso." for i in range(12)
    )
    modulos = [(1, {"title": "M1", "lessons": [{"title": "Lección uno", "content": contenido}]})]
    entradas = bb.extract_glossary_entries(modulos, True, max_entries=80, outline_data=None)
    assert len(entradas) == 12
    assert all(e["fuente"] == "leccion" for e in entradas)
    assert not any(e["term"] == "Lección uno" for e in entradas)


def test_el_resumen_de_leccion_toma_el_primer_parrafo_explicativo():
    contenido = (
        "## Objetivos de Aprendizaje\n- Identificar\n\n## Resumen de la Demostración\n\n"
        "| a | b |\n> cita\n"
        "El instructor muestra cómo un agente se crea desde Copilot Chat y se comparte con el equipo.\n"
    )
    resumen = bb._resumen_de_leccion(contenido)
    assert resumen.startswith("El instructor muestra") and 20 <= len(resumen) <= 260, resumen
    assert bb._resumen_de_leccion("## Otra sección\ntexto") == ""


def test_el_book_builder_sigue_escribiendo_glosario_json_con_la_funcion():
    ruta = os.path.join(_HERE, "lambda", "book_builder.py")
    codigo = open(ruta, encoding="utf-8").read()
    assert "extract_glossary_entries(" in codigo and "_completar_glosario(" in codigo


if __name__ == "__main__":
    pruebas = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    fallos = 0
    for nombre, funcion in pruebas:
        try:
            funcion()
        except Exception as exc:  # noqa: BLE001
            fallos += 1
            print(f"FALLO  {nombre}: {exc}")
    print(f"{len(pruebas) - fallos}/{len(pruebas)} pruebas correctas")
    sys.exit(1 if fallos else 0)
