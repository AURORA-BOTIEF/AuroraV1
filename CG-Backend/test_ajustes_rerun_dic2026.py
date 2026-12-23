"""Fixes from the 19/12/2026 re-run of the THOR test course.

1. Labs end with ``## Recursos Adicionales`` (LPI-010 section 11), built from links
   the lab or the syllabus already cite, or from the Copilot catalog; never invented.
2. The reading-budget trim keeps at least one paragraph per section, so
   Troubleshooting and Cleanup no longer come out empty, and never removes a
   verification line.
3. The bilingual neutral phrase is not glued to the end of a prose sentence.
4. The LPI-010 words-per-minute ceiling scales with the lab length.
5. Deck: demo duration from "**Duración estimada:** N minutos" and from the
   syllabus; demo panel shows what each table row means; markdown links render as
   linked text; titles show no raw URLs.
6. Book: chapter objectives are not reference links; the glossary takes the first
   sentence of a "**Término:** …" note; the fallback glossary is not Docker;
   "1.1: 1.1:" is gone.

    python test_ajustes_rerun_dic2026.py
"""

import importlib.util
import io
import os
import sys

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
_HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (
    os.path.join(_HERE, "lambda", "ppt_merger"),
    os.path.join(_HERE, "lambda", "strands_infographic_generator"),
    os.path.join(_HERE, "lambda", "strands_lab_writer"),
    os.path.join(_HERE, "lambda"),
    _HERE,
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import lab_polish  # noqa: E402
import reading_budget as rb  # noqa: E402


_LAB = """# Práctica 1

## Metadatos

| Duración | 6 minutos |

## Descripción General

Comparas dos respuestas de Copilot a la misma nota y compruebas el formato pedido.

## Instrucciones Paso a Paso

### Paso 1: Probar una solicitud abierta

1. Abre Copilot Chat y pega la nota.

**Verificación:** La respuesta resume la nota en un párrafo.

Contexto adicional que alarga el paso sin aportar nada que el alumno necesite para completar la tarea propuesta en este momento.

Otra explicación larga sobre cómo funciona el modelo de lenguaje por dentro y por qué las respuestas cambian entre ejecuciones sucesivas.

## Validación y Pruebas

Compara ambas respuestas y guarda el prompt refinado en la ficha del curso.

## Solución de Problemas

- **Copilot no responde:** recarga la página y vuelve a enviar la solicitud desde el principio.

## Limpieza

Borra la conversación de prueba si no la necesitas.

## Resumen

Una solicitud con contexto y formato da una respuesta comprobable.
"""


def test_el_recorte_no_vacia_secciones_ni_verificaciones():
    recortado = rb._recortar_prosa(_LAB, 60)
    for seccion in ("## Solución de Problemas", "## Limpieza", "## Validación y Pruebas", "## Resumen"):
        cuerpo = recortado.split(seccion, 1)[1].split("\n## ", 1)[0].strip()
        assert cuerpo, f"{seccion} quedó vacía:\n{recortado}"
    assert "**Verificación:** La respuesta resume" in recortado
    assert "Otra explicación larga" not in recortado, "el recorte debe quitar prosa sobrante"


def test_recursos_adicionales_desde_el_laboratorio_y_el_catalogo():
    texto = _LAB + "\nMás en [Copilot Chat](https://learn.microsoft.com/es-es/copilot/overview).\n"
    nuevo, info = lab_polish.asegurar_recursos_adicionales(texto, True, "")
    assert info["accion"] == "agregado" and 1 <= info["enlaces"] <= 3
    cola = nuevo.split("## Recursos Adicionales", 1)[1]
    assert "- [Copilot Chat](https://learn.microsoft.com/es-es/copilot/overview)" in cola
    # Idempotente.
    otra, info2 = lab_polish.asegurar_recursos_adicionales(nuevo, True, "")
    assert otra == nuevo and info2["accion"] is None


def test_recursos_adicionales_no_inventa_ni_duplica():
    sin_fuentes = "# Lab\n\n## Resumen\n\nTexto sin enlaces ni productos.\n"
    nuevo, info = lab_polish.asegurar_recursos_adicionales(sin_fuentes, True, "")
    assert nuevo == sin_fuentes and info["accion"] is None
    con_h3 = "# Lab\n\n## Resumen\n\nTexto.\n\n### Recursos adicionales\n\n- https://learn.microsoft.com/x\n"
    nuevo, info = lab_polish.asegurar_recursos_adicionales(con_h3, True, "")
    assert info["accion"] == "promovido" and "\n## Recursos Adicionales\n" in nuevo
    # Un enlace de aplicación (no documentación) no es un recurso.
    app = "# Lab\n\n## Resumen\n\nAbre https://m365.cloud.microsoft/ y trabaja.\n"
    assert lab_polish.asegurar_recursos_adicionales(app, True, "")[1]["accion"] is None


def test_la_seccion_de_recursos_cumple_el_benchmark():
    import benchmark_calidad as bc

    nuevo, _ = lab_polish.pulir_laboratorio(
        _LAB, es_demo=False, en_espanol=True,
        texto_temario="Referencia: https://learn.microsoft.com/es-es/copilot/overview",
    )
    assert "Recursos Adicionales" in bc._secciones_presentes(nuevo)


def test_la_frase_neutra_no_se_pega_a_la_prosa():
    frase = lab_polish._FRASE_NEUTRA
    texto = (
        f"Reserva Agent Builder para instrucciones persistentes {frase}.\n"
        f"| Versión | {frase} |\n"
        f"- {frase}\n"
        f"```\necho {frase}\n```\n"
    )
    nuevo, cambios = lab_polish.quitar_frase_neutra_en_prosa(texto)
    assert cambios == 1
    assert "Reserva Agent Builder para instrucciones persistentes.\n" in nuevo
    assert f"| Versión | {frase} |" in nuevo and f"- {frase}" in nuevo and f"echo {frase}" in nuevo


def test_el_tope_de_lectura_escala_con_la_duracion():
    import benchmark_calidad as bc

    banda = {"min": 9.1, "max": 27.2}
    assert bc.banda_de_lectura(banda, 6)["max"] == 110.5
    assert bc.banda_de_lectura(banda, 252)["max"] == 29.2
    assert bc.banda_de_lectura(banda, None) == banda
    ref = {"proyecto": "ref", "umbrales": {"obligatorias": {}, "orientativas": {"palabras_por_minuto": banda}}}
    corto = {"lab_id": "x", "duracion_min": 6, "palabras_por_minuto": 81.8}
    largo = {"lab_id": "y", "duracion_min": 240, "palabras_por_minuto": 81.8}
    r = bc.comparar([corto, largo], ref)
    assert r["labs"][0]["avisos"] == [] and r["labs"][1]["avisos"] == ["palabras_por_minuto"]
    os.environ["BENCH_LAB_FIXED_WORDS"] = "0"
    try:
        assert bc.banda_de_lectura(banda, 6) == banda
    finally:
        del os.environ["BENCH_LAB_FIXED_WORDS"]


_DEMO_TABLA = """## Objetivos de Aprendizaje

- **Diferenciar** los agentes sin costo adicional, de plantilla y Premium.

## Resumen de la Demostración

| Opción | Ejemplo visible en pantalla |
|---|---|
| Sin costo adicional | Un agente propone temas introductorios sobre eficiencia energética. |
| Premium | Investigador presenta una síntesis con fuentes. |

**Duración estimada:** 3 minutos.
"""


def test_la_demo_trae_duracion_y_que_muestra_cada_fila():
    import html_first_generator as hfg

    leccion = {"title": "1.4: Demo: Agentes", "content": _DEMO_TABLA, "module_number": 1}
    s = hfg.create_demo_slides_from_content(leccion, True, 1)[0]
    items = [i for b in s["content_blocks"] for i in b["items"]]
    assert "**Sin costo adicional:** Un agente propone temas introductorios sobre eficiencia energética." in items
    assert any(i.startswith("Tiempo estimado: 3") for i in items), items
    assert hfg._extract_duration_minutes({}, "**Duración estimada:** 4 minutos.") == 4


def test_la_duracion_de_la_demo_sale_del_temario():
    import html_first_generator as hfg

    leccion = {"title": "1.6: Demo: Agent Builder", "lesson_number": 2, "module_number": 1,
               "content": "En **dos minutos**, el instructor muestra Agent Builder."}
    modulos = [{"lessons": [{"title": "Otra", "duration_minutes": 4},
                            {"title": "Agent Builder", "duration_minutes": 2}]}]
    assert hfg._find_outline_lesson_duration_minutes(leccion, modulos) == 2


def test_enlaces_markdown_y_titulos_sin_urls_en_el_deck():
    import direct_pptx_builder as dpb
    from pptx import Presentation

    segmentos = dpb._segmentos("Ver [Microsoft Learn](https://learn.microsoft.com/x) hoy")
    assert ("Microsoft Learn", False, "https://learn.microsoft.com/x") in segmentos
    assert all("[" not in t and "](" not in t for t, _, _ in segmentos)
    titulo = dpb._titulo_sin_urls(
        "Ejemplos de Copilot en https://m365.cloud.microsoft/, Copilot en Outlook y Teams")
    assert titulo == "Ejemplos de Copilot, Copilot en Outlook y Teams"
    estructura = {"course_metadata": {"title": "Curso", "course_duration_hours": 1.0}, "slides": [
        {"layout": "lab-intro", "title": "Práctica en https://m365.cloud.microsoft/ con Copilot",
         "content_blocks": [{"type": "bullets", "heading": "Objetivo", "items": ["Comparar respuestas."]}]},
        {"layout": "single-column", "title": "Objetivos",
         "content_blocks": [{"type": "bullets", "items": ["[Microsoft Learn](https://learn.microsoft.com/x)"]}]},
    ]}
    prs = Presentation(io.BytesIO(dpb.build_pptx_from_structure(estructura)))
    texto = " ".join(sh.text_frame.text for s in prs.slides for sh in s.shapes if sh.has_text_frame)
    assert "https://m365" not in texto and "](" not in texto and "Microsoft Learn" in texto


def _cargar_book_builder():
    spec = importlib.util.spec_from_file_location("book_builder_rerun", os.path.join(_HERE, "lambda", "book_builder.py"))
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def test_libro_objetivos_glosario_y_numeracion():
    bb = _cargar_book_builder()
    leccion = {"title": "1.1: Demo: X", "lesson_number": 1, "content": (
        "## Objetivos de Aprendizaje\n\n- Identificar una diferencia entre dos respuestas.\n"
        "- [Microsoft Learn: Copilot](https://learn.microsoft.com/x)\n\n"
        "## Resumen de la Demostración\n\n"
        "- **Agente:** para una tarea recurrente que debe seguir criterios definidos. El instructor "
        "contrasta una consulta puntual con un agente configurado.\n")}
    objetivos = bb.extract_module_objectives([leccion])
    assert objetivos == ["Identificar una diferencia entre dos respuestas."]
    assert bb.extract_module_key_topics([leccion], True) == []
    entradas = bb.extract_glossary_entries([(1, {"lessons": [leccion]})], True, 20, None)
    agente = [e for e in entradas if e["term"] == "Agente"]
    assert agente and agente[0]["definition"] == "Se usa para una tarea recurrente que debe seguir criterios definidos."
    assert not any(e["definition"].lower().startswith("para ") for e in entradas)
    assert not bb.is_valid_glossary_definition("para modificar el libro " + "x" * 200 + " de la org", True)
    assert "Contenedor" not in bb.generate_default_glossary(True)
    assert bb.normalize_lesson_title("1.1: Demo: Cómo piensa Copilot", 1) == "Demo: Cómo piensa Copilot"
    assert bb.normalize_lesson_title("Web 2.0 para equipos", 1) == "Web 2.0 para equipos"
    intro = bb.generate_module_intro(1, "Capítulo 1", [leccion], True)
    assert "- 1.1: Demo: X" in intro and "1.1: 1.1" not in intro
    assert "Microsoft Learn: Copilot" not in intro.split("### Información general")[0]


def test_el_glosario_ignora_negritas_a_media_frase_y_prompts():
    """Rerun 22/12: «**exactamente tres viñetas**: una sobre…» or a table cell
    «**Copilot en Excel**: como asistente…» became glossary entries."""
    bb = _cargar_book_builder()
    leccion = {"title": "Agentes", "content": (
        "En la respuesta quedan **exactamente tres viñetas**: una sobre el avance principal, "
        "una sobre el bloqueo y una sobre la decisión pendiente.\n"
        "La solicitud fija el **formato**: «Para la reunión semanal del equipo, resume la nota.»\n"
        "| Tarea | **Copilot en Excel**: como asistente para interpretar los datos del libro. |\n"
        "- **Gratuito:** un agente disponible sin cargo adicional que organiza las notas.\n"
    )}
    terminos = {e["term"] for e in bb.extract_glossary_entries([(1, {"lessons": [leccion]})], True, 20, None)}
    assert "Gratuito" in terminos
    assert not terminos & {"exactamente tres viñetas", "formato", "Copilot en Excel"}
    assert not bb.is_valid_glossary_definition("como asistente para interpretar los datos del libro.", True)
    assert not bb.is_valid_glossary_definition("«Para la reunión semanal, resume la nota adjunta.»", True)


def test_el_panel_de_la_demo_no_se_desborda():
    import direct_pptx_builder as dpb
    largo = ("**Paso con etiqueta larga:** primera frase con bastante detalle para el panel. "
             "Segunda frase que alarga el elemento todavía más con contexto adicional para la demo.")
    items = [largo] * 8
    ajustados = dpb._items_que_caben(items, 4.6, 3.0)
    assert 1 <= len(ajustados) < len(items)
    assert all("Segunda frase" not in i for i in ajustados)
    assert dpb._tamano_que_cabe([dpb._limpiar(i) for i in ajustados], 4.6, 3.0, dpb._TAMANOS_PANEL)
    cortos = ["Uno.", "Dos."]
    assert dpb._items_que_caben(cortos, 4.6, 3.0) == cortos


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
