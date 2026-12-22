"""Decisiones de Juan sobre el curso de prueba (18/12/2026).

1. Las diapositivas fijas del curso (portada, legal, descripción, objetivos,
   temario, divisores, actividades, resumen, referencias, glosario, cierre) no
   cuentan en el tope por hora de ``ppt_quality``.
2. Las lecciones de demostración no llevan teoría: una diapositiva con la
   información de la actividad, sin anclas rotas ni "Resultados Esperados" vacíos.
3. Un laboratorio con hallazgos graves sin reparar tras el último intento se
   retiene para revisión (no se publica); A2e ya no se rebaja por defecto.

    python test_decisiones_dic2026.py
"""

import importlib.util
import io
import os
import sys

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
_HERE = os.path.dirname(os.path.abspath(__file__))
_GEN = os.path.join(_HERE, "lambda", "strands_infographic_generator")
_MERGER = os.path.join(_HERE, "lambda", "ppt_merger")
for _p in (_MERGER, _GEN):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ppt_quality  # noqa: E402


def _cargar(nombre, carpeta, archivo):
    ruta = os.path.join(_HERE, "lambda", carpeta, archivo)
    spec = importlib.util.spec_from_file_location(nombre, ruta)
    modulo = importlib.util.module_from_spec(spec)
    carpeta_abs = os.path.dirname(ruta)
    if carpeta_abs not in sys.path:
        sys.path.insert(0, carpeta_abs)
    spec.loader.exec_module(modulo)
    return modulo


def _curso_de_una_hora(contenido=0):
    fijas = [{"layout": l, "title": t, "content_blocks": []} for l, t in [
        ("intro-cover", "Curso"), ("intro-intellectual-property", "Propiedad"), ("intro-description", "Descripción"),
        ("intro-objectives", "Objetivos"), ("intro-prerequisites", "Prerrequisitos"), ("intro-audience", "Audiencia"),
        ("intro-agenda", "Temario"), ("intro-group-presentation", "Presentación"), ("module-title", "Capítulo 1"),
        ("lab-intro", "Práctica 1"), ("text-only", "Resultados Esperados"), ("lab-intro", "Práctica 2"),
        ("text-only", "Resultados Esperados"), ("chapter-summary", "Resumen del capítulo"),
        ("single-column", "Referencias Bibliográficas"), ("glossary", "Glosario"), ("gracias", "¡Gracias!")]]
    temas = [{"layout": "text-only", "title": f"Tema {i}",
              "content_blocks": [{"type": "bullets", "items": [f"Idea distinta número {i} sobre Copilot"]}]}
             for i in range(contenido)]
    return fijas[:9] + temas + fijas[9:]


def test_el_tope_no_cuenta_las_fijas():
    slides = _curso_de_una_hora(contenido=12)
    r = ppt_quality.validate_slide_structure(slides, course_duration_hours=1.0, reject_on_issues=False)
    tope = [i for i in r["issues"] if i["code"] == "slide_count_cap"]
    assert r["fixed_slide_count"] == 17 and not tope, r
    slides = _curso_de_una_hora(contenido=15)
    r = ppt_quality.validate_slide_structure(slides, course_duration_hours=1.0, reject_on_issues=False)
    tope = [i for i in r["issues"] if i["code"] == "slide_count_cap"]
    assert len(tope) == 1 and tope[0]["content_slide_count"] == 15 and tope[0]["cap"] == 14


def test_el_tope_html_usa_la_marca_de_fija():
    from bs4 import BeautifulSoup

    html = "".join(
        f'<div class="slide" data-slide="{i}"{" data-fixed=\"1\"" if i < 20 else ""}>'
        f'<div class="slide-title">T{i}</div><p>Contenido distinto número {i} de la diapositiva</p></div>'
        for i in range(30)
    )
    slides = BeautifulSoup(html, "html.parser").find_all("div", class_="slide")
    r = ppt_quality.validate_html_slides(slides, course_duration_hours=1.0, reject_on_issues=False)
    assert r["fixed_slide_count"] == 20 and not r["issues"], r


def test_el_tope_pptx_recibe_las_fijas():
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    for i in range(30):
        s = prs.slides.add_slide(prs.slide_layouts[6])
        s.shapes.add_textbox(Inches(1), Inches(1), Inches(5), Inches(1)).text_frame.text = f"Diapositiva distinta {i}"
    assert ppt_quality.validate_presentation(prs, course_duration_hours=1.0, reject_on_issues=False)["issues"]
    r = ppt_quality.validate_presentation(prs, course_duration_hours=1.0, reject_on_issues=False,
                                          fixed_slide_count=20)
    assert not r["issues"], r


def test_las_copias_de_ppt_quality_son_identicas():
    canon = open(os.path.join(_HERE, "ppt_quality.py"), encoding="utf-8").read()
    for carpeta in ("deck_builder", "ppt_merger", "strands_infographic_generator"):
        assert open(os.path.join(_HERE, "lambda", carpeta, "ppt_quality.py"), encoding="utf-8").read() == canon


_DEMO = """## Objetivos de Aprendizaje

- **Identificar** los componentes de Agent Builder.
- **Describir** el flujo para crear un agente.

## Referencia a la Demostración del Instructor

> Esta lección corresponde a una **demostración en vivo realizada por el instructor**.

## Resumen de la Demostración

### Conceptos demostrados por el instructor

| Concepto demostrado | Qué se observa en pantalla |
|---|---|
| Acceso a Agent Builder | La pestaña Crear agente |
| Fuentes de conocimiento | Un archivo de SharePoint como fuente |
"""


def test_demo_sin_teoria_ni_anclas_rotas():
    import html_first_generator as hfg

    leccion = {"title": "1.6: Demo: Introducción a Agent Builder", "content": _DEMO, "module_number": 1,
               "project_folder": "261218-THOR-TEST", "github_org": "Netec-Mx"}
    assert hfg.is_demo_lesson(leccion)
    slides = hfg.create_demo_slides_from_content(leccion, True, 10)
    assert len(slides) == 1, "una demo no lleva 'Resultados Esperados' vacío"
    s = slides[0]
    assert s["layout"] == "lab-intro" and s["activity_kind"] == "demo"
    items = [i for b in s["content_blocks"] for i in b["items"]]
    assert "**Acceso a Agent Builder:** La pestaña Crear agente" in items
    assert any(i.startswith("**Fuentes de conocimiento:**") for i in items)
    enlaces = [i for i in items if "github.com" in i]
    assert enlaces and all("#" not in e for e in enlaces), enlaces
    assert ppt_quality.is_fixed_slide(s)


def test_una_demo_solo_toma_la_guia_que_le_corresponde():
    import html_first_generator as hfg

    otra = {"title": "Práctica: El instructor mostrará cómo mejorar los resultados de Copilot",
            "normalized_title": hfg._normalize_text("Práctica: El instructor mostrará cómo mejorar los resultados de Copilot")}
    suya = {"title": "Demo: Introducción a Agent Builder",
            "normalized_title": hfg._normalize_text("Demo: Introducción a Agent Builder")}
    assert not hfg._demo_matches_guide("1.6: Demo: Introducción a Agent Builder", otra)
    assert hfg._demo_matches_guide("1.6: Demo: Introducción a Agent Builder", suya)
    assert not hfg.is_demo_lesson({"title": "1.2: Principios para crear prompts", "content": "teoría"})


def test_el_constructor_dibuja_la_demo_y_no_cuenta_las_fijas():
    import direct_pptx_builder as dpb
    import html_first_generator as hfg
    from pptx import Presentation

    leccion = {"title": "1.6: Demo: Introducción a Agent Builder", "content": _DEMO, "module_number": 1,
               "project_folder": "261218-THOR-TEST", "github_org": "Netec-Mx"}
    estructura = {"course_metadata": {"title": "Curso", "course_duration_hours": 1.0},
                  "slides": _curso_de_una_hora(contenido=10) + hfg.create_demo_slides_from_content(leccion, True, 1)}
    prs = Presentation(io.BytesIO(dpb.build_pptx_from_structure(estructura)))
    textos = [" ".join(sh.text_frame.text for sh in s.shapes if sh.has_text_frame) for s in prs.slides]
    demo = [t for t in textos if "DEMOSTRACIÓN" in t]
    assert demo and "Qué mostrará el instructor" in demo[0] and "1.6: Demo:" not in demo[0]


def test_el_writer_retiene_el_lab_con_hallazgos_graves():
    w = _cargar("strands_lab_writer_dec", "strands_lab_writer", "strands_lab_writer.py")
    texto = w.markdown_de_laboratorio_retenido(
        "01-00-01", "Mejorar prompts", [{"verificacion": "A2e", "valor": "falta Generadora Metropolitana"}])
    assert w.MARCA_PLACEHOLDER in texto and "retenido para revisión" in texto
    assert "A2e: falta Generadora Metropolitana" in texto
    os.environ.pop("HOLD_LABS_NEEDING_REVIEW", None)
    assert w._retener_labs_en_revision()
    os.environ["HOLD_LABS_NEEDING_REVIEW"] = "0"
    try:
        assert not w._retener_labs_en_revision()
    finally:
        os.environ.pop("HOLD_LABS_NEEDING_REVIEW", None)
    codigo = open(os.path.join(_HERE, "lambda", "strands_lab_writer", "strands_lab_writer.py"), encoding="utf-8").read()
    assert "guardar_borrador_en_revision(" in codigo and "'held_labs': held_labs" in codigo


def test_a2e_no_se_rebaja_por_defecto():
    os.environ.pop("A2E_DEGRADE", None)
    rc = _cargar("referent_check_dec", "strands_lab_writer", "referent_check.py")
    informe = {"violaciones": [{"verificacion": "A2e", "confianza": "alta", "detalle": "omision", "rol": "lugar"}]}
    assert rc.degradar_a2e_residual(informe) == 0
    assert informe["violaciones"][0]["confianza"] == "alta"
    a = open(os.path.join(_HERE, "lambda", "strands_lab_planner", "referent_check.py"), encoding="utf-8").read()
    b = open(os.path.join(_HERE, "lambda", "strands_lab_writer", "referent_check.py"), encoding="utf-8").read()
    assert a == b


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
