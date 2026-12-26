"""Presentaciones (informe 15/10, punto 8): tope por curso, duplicadas, diagramas y tablas.

- ``_deck_slide_share`` / ``_apply_deck_slide_cap``: horas × 14 diapositivas de
  contenido repartidas por duración de lección. El presupuesto por lección (8–20
  para 40 min) ya no puede sumar 700–1.000 diapositivas en un curso de 35 h.
- ``drop_duplicate_slides``: exactas y casi exactas (mismo título, ≥90 % palabras).
- ``process_steps_for_block`` → ``.process-diagram`` en el HTML → cajas numeradas y
  flechas nativas en el PPTX (``add_process_diagram``).
- Tablas nativas con anchos proporcionales y letra según densidad.

Camino vivo: ``generate_complete_course`` real (modelo simulado), ``generate_html_output``
real y ``convert_html_to_pptx`` real (el exportador de la descarga de PPT), abriendo
el .pptx con python-pptx.

    python test_ppt_calidad.py
"""

import io
import json
import logging
import os
import sys

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
logging.disable(logging.CRITICAL)
_HERE = os.path.dirname(os.path.abspath(__file__))
# ppt_merger trae su propia copia (antigua) de html_first_generator: va detrás.
sys.path.insert(0, os.path.join(_HERE, "lambda", "strands_infographic_generator"))
sys.path.append(os.path.join(_HERE, "lambda", "ppt_merger"))

import html_first_generator as hfg  # noqa: E402
import html_to_ppt_styled as styled  # noqa: E402
from pptx import Presentation  # noqa: E402
from pptx.enum.shapes import MSO_SHAPE_TYPE  # noqa: E402


def _lecciones(minutos):
    return [
        {"title": f"Lección {i}", "module_number": 1, "lesson_number": i, "duration_minutes": m,
         "content": "## Tema\nContenido de la lección."}
        for i, m in enumerate(minutos, 1)
    ]


# --------------------------------------------------------------------------- #
# Tope de diapositivas del curso
# --------------------------------------------------------------------------- #

def test_reparto_del_tope_por_duracion():
    lecciones = _lecciones([30, 30, 60])
    book = {"course_metadata": {"course_duration_hours": 2}, "lessons_full": lecciones}
    # 2 h × 14 = 28 diapositivas: 7, 7 y 14.
    assert [hfg._deck_slide_share(l, book) for l in lecciones] == [7, 7, 14]
    assert hfg._deck_slide_share(lecciones[0], {"lessons_full": lecciones}) is None
    sin_duracion = [{"title": "a"}, {"title": "b"}]
    assert hfg._deck_slide_share(sin_duracion[0], {"course_metadata": {"total_duration_minutes": 60},
                                                   "lessons_full": sin_duracion}) == 7


def test_el_tope_solo_baja_el_presupuesto():
    presupuesto = hfg._build_content_slide_budget(
        {"title": "x", "duration_minutes": 40}, [], 5, 4)
    assert presupuesto["max_content_slides"] == 20
    recortado = hfg._apply_deck_slide_cap(presupuesto, 6)
    assert recortado["max_content_slides"] == 6 and recortado["target_content_slides"] == 6
    assert recortado["min_content_slides"] <= 6 and recortado["image_slide_target"] <= 6
    assert recortado["source"].endswith("+deck_cap")
    assert hfg._apply_deck_slide_cap(presupuesto, 50)["max_content_slides"] == 20
    assert hfg._apply_deck_slide_cap(presupuesto, None) is presupuesto


def test_generate_complete_course_aplica_el_tope():
    vistos = []

    def generar(self, lesson, lesson_idx, images, content_slide_budget=None, **kwargs):
        vistos.append(content_slide_budget)
        return [{"title": lesson["title"], "layout": "single-column",
                 "content_blocks": [{"type": "bullets", "items": [f"Idea {lesson['title']} uno dos tres"]}]}]

    original = hfg.HTMLFirstGenerator.generate_from_lesson
    hfg.HTMLFirstGenerator.generate_from_lesson = generar
    try:
        lecciones = _lecciones([40, 40, 40])
        book = {"course_metadata": {"title": "Curso", "course_duration_hours": 1.5, "language": "es"},
                "lessons": lecciones, "lessons_full": lecciones, "outline_modules": []}
        hfg.generate_complete_course(book, model=None, is_first_batch=False,
                                     lesson_batch_start=1, lesson_batch_end=3, total_lessons=3)
    finally:
        hfg.HTMLFirstGenerator.generate_from_lesson = original
    assert vistos, "el generador no recibió presupuestos"
    # 1,5 h × 14 = 21 → 7 por lección de 40 min (sin tope serían 20).
    assert all(b["max_content_slides"] == 7 for b in vistos), vistos


# --------------------------------------------------------------------------- #
# Duplicadas
# --------------------------------------------------------------------------- #

def _diapo(titulo, items, layout="single-column"):
    return {"title": titulo, "layout": layout,
            "content_blocks": [{"type": "bullets", "items": items}] if items else []}


def test_quita_duplicadas_exactas_y_casi_exactas():
    base = ["El flujo lee datos de ventas", "Publica un resumen semanal", "Notifica al equipo comercial"]
    slides = [
        _diapo("Logo", [], layout="logo-only"),
        _diapo("Automatizar informes", base),
        _diapo("Automatizar informes", list(base)),
        _diapo("Automatizar informes", base[:2] + ["Notifica al equipo comercial hoy"]),
        _diapo("Automatizar informes", ["Otra idea distinta", "Con otras palabras", "Y otro contenido"]),
        _diapo("Logo", [], layout="logo-only"),
    ]
    kept, removed = hfg.drop_duplicate_slides(slides)
    assert [s["layout"] for s in kept] == ["logo-only", "single-column", "single-column", "logo-only"]
    assert len(removed) == 2


# --------------------------------------------------------------------------- #
# Diagramas de proceso
# --------------------------------------------------------------------------- #

def test_deteccion_de_procesos():
    bloque = {"type": "bullets", "items": ["Solicitar", "Revisar", "Aprobar", "Publicar"]}
    assert hfg.process_steps_for_block(bloque, "Proceso de aprobación") == bloque["items"]
    assert hfg.process_steps_for_block(bloque, "Ventajas del producto") is None
    numerado = {"type": "bullets", "items": ["1. Abrir Excel", "2. Crear la tabla", "Paso 3: Filtrar"]}
    assert hfg.process_steps_for_block(numerado, "Tabla") == ["Abrir Excel", "Crear la tabla", "Filtrar"]
    largo = {"type": "bullets", "items": [f"Paso {i}" for i in range(1, 9)]}
    assert hfg.process_steps_for_block(largo, "Proceso") is None
    anidado = {"type": "bullets", "items": [{"text": "a", "level": 1}, {"text": "b", "level": 2}, {"text": "c"}]}
    assert hfg.process_steps_for_block(anidado, "Proceso") is None


_SLIDES = [
    {"slide_number": 1, "title": "Proceso de aprobación", "layout": "single-column",
     "content_blocks": [{"type": "bullets", "items": ["Solicitar", "Revisar", "Aprobar", "Publicar"]}]},
    {"slide_number": 2, "title": "Comparativa", "layout": "single-column",
     "content_blocks": [{"type": "table", "headers": ["Herramienta", "Uso principal en el curso"],
                         "rows": [["Excel", "Análisis de datos de ventas con tablas dinámicas"],
                                  ["Word", "Informes"]]}]},
    {"slide_number": 3, "title": "Comparativa", "layout": "single-column",
     "content_blocks": [{"type": "table", "headers": ["Herramienta", "Uso principal en el curso"],
                         "rows": [["Excel", "Análisis de datos de ventas con tablas dinámicas"],
                                  ["Word", "Informes"]]}]},
]


def test_html_y_pptx_con_diagrama_tabla_y_sin_duplicadas():
    html = hfg.generate_html_output(_SLIDES)
    assert html.count('class="process-step"') == 4
    assert html.count('class="slide-table"') == 1, "la diapositiva duplicada no se pinta"
    pptx = styled.convert_html_to_pptx(html, s3_client=None, course_bucket=None, book_data=None)
    prs = Presentation(io.BytesIO(pptx))
    formas = [shape for slide in prs.slides for shape in slide.shapes]
    cajas = [f for f in formas if f.shape_type == MSO_SHAPE_TYPE.AUTO_SHAPE and f.has_text_frame
             and f.text_frame.text.strip().split("\n")[0] in {"1", "2", "3", "4"}]
    assert len(cajas) == 4, [f.text_frame.text for f in formas if f.has_text_frame]
    tablas = [f.table for f in formas if f.has_table]
    assert len(tablas) == 1
    anchos = [c.width for c in tablas[0].columns]
    assert anchos[1] > anchos[0] * 2, anchos


def test_tamano_de_letra_y_anchos_de_tabla():
    assert styled.table_font_sizes(5, 3) == (14, 12)
    assert styled.table_font_sizes(9, 4) == (12, 11)
    assert styled.table_font_sizes(14, 5) == (11, 10)
    fracciones = styled.table_column_fractions(["A", "Descripción larga"], [["x", "y" * 50]], 2)
    assert abs(sum(fracciones) - 1) < 1e-9 and fracciones[1] > fracciones[0]


def test_la_estructura_final_queda_sin_duplicadas():
    import infographic_generator as ig

    puestos = {}

    class S3:
        def put_object(self, **kw):
            puestos[kw["Key"]] = kw["Body"]

    estructura = {"slides": [dict(s) for s in _SLIDES], "total_slides": 3}
    quitadas = ig._quitar_duplicadas_de_la_estructura(estructura, S3(), "b", "p/infographics/s.json")
    assert len(quitadas) == 1 and estructura["total_slides"] == 2
    assert json.loads(puestos["p/infographics/s.json"])["duplicate_slides_removed"] == quitadas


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
