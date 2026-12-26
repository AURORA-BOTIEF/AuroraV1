"""PPTX directo (sin HTML) con gpt-6.2-sol como primera opción y HTML de respaldo.

- ``pptx_skills``: modo (body > estructura > PPT_MODE > 'direct'), prompt con la
  estructura del curso Netec y el catálogo de diseños, conversión de los diseños
  nuevos (tarjetas, proceso, comparación, idea clave) y vista previa HTML.
- ``direct_pptx_builder``: dibuja todos los tipos de diapositiva de la estructura
  con logo y colores Netec, notas, enlaces, tablas nativas y reparto de desbordes.
- ``ppt_merger`` / ``export_ppt``: eligen el modo y vuelven a HTML si el
  constructor directo falla; el control de calidad decide igual en las dos rutas.

    python test_pptx_directo.py
"""

import importlib
import io
import json
import os
import sys

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
_HERE = os.path.dirname(os.path.abspath(__file__))
_GEN = os.path.join(_HERE, "lambda", "strands_infographic_generator")
_MERGER = os.path.join(_HERE, "lambda", "ppt_merger")
for _p in (_MERGER, _GEN):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from pptx import Presentation  # noqa: E402

import direct_pptx_builder as dpb  # noqa: E402
import pptx_skills  # noqa: E402

_PNG = None


def _png():
    global _PNG
    if _PNG is None:
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (400, 200), (0, 64, 160)).save(buf, "PNG")
        _PNG = buf.getvalue()
    return _PNG


def _estructura():
    bl = lambda items, heading="": {"type": "bullets", "heading": heading, "items": items}  # noqa: E731
    return {
        "course_title": "Curso de prueba",
        "course_metadata": {"title": "Curso de prueba", "duration": "60", "level": "intermediate", "language": "es"},
        "image_url_mapping": {"01-01-0001": "https://crewai-course-artifacts.s3.amazonaws.com/p/images/01-01-0001.png"},
        "slides": [
            {"layout": "intro-cover", "title": "Curso de prueba", "content_blocks": [], "notes": "Course title slide"},
            {"layout": "intro-intellectual-property", "title": "Propiedad Intelectual", "content_blocks": [bl(["Texto legal."])]},
            {"layout": "intro-description", "title": "Descripción del curso", "content_blocks": [bl(["Descripción."])]},
            {"layout": "intro-objectives", "title": "Objetivos del curso", "content_blocks": [bl(["Objetivo uno", "Objetivo dos"])]},
            {"layout": "intro-prerequisites", "title": "Prerrequisitos", "content_blocks": [bl(["Ninguno"])]},
            {"layout": "intro-audience", "title": "Audiencia", "content_blocks": [bl(["Colaboradores"])]},
            {"layout": "intro-agenda", "title": "Temario", "content_blocks": [bl(["Capítulo 1: Fundamentos"])]},
            {"layout": "intro-group-presentation", "title": "Presentación del Grupo", "content_blocks": [bl(["¿Cuál es tu nombre?"])]},
            {"layout": "module-title", "title": "Módulo 1. Fundamentos", "module_number": 1, "content_blocks": [bl(["Describir X"], "Objetivos:")]},
            {"layout": "lesson-title", "title": "1.1: Primera lección", "content_blocks": [bl(["Introducción de la lección."], "Introducción")]},
            {"layout": "text-only", "title": "Lista larga", "notes": "Guion del instructor",
             "content_blocks": [bl([f"Viñeta número {i} con bastante texto para ocupar varias líneas en la diapositiva y obligar a repartir el contenido en más páginas." for i in range(14)])]},
            {"layout": "image-right", "title": "Con imagen", "content_blocks": [{"type": "image", "image_reference": "01-01-0001"}, bl(["Explica la imagen"])]},
            {"layout": "table", "title": "Tabla", "content_blocks": [{"type": "table", "headers": ["Herramienta", "Uso"], "rows": [["Copilot Chat", "Explorar"], ["Outlook", "Correo"]]}]},
            {"layout": "code-full", "title": "Código", "content_blocks": [{"type": "code", "language": "bash", "code": "echo hola\nls -la"}]},
            pptx_skills.a_formato_interno({"layout": "key_points", "title": "Tarjetas", "content": {"items": [{"title": "Uno", "text": "a"}, {"title": "Dos", "text": "b"}, {"title": "Tres", "text": "c"}]}}),
            pptx_skills.a_formato_interno({"layout": "process", "title": "Proceso", "content": {"steps": [{"title": f"Paso {i}", "text": "t"} for i in range(4)]}}),
            pptx_skills.a_formato_interno({"layout": "comparison", "title": "Comparación", "content": {"left": {"title": "Antes", "items": ["x"]}, "right": {"title": "Después", "items": ["y"]}}}),
            pptx_skills.a_formato_interno({"layout": "key_idea", "title": "Idea", "content": {"statement": "La calidad depende del contexto", "support": "apoyo"}}),
            {"layout": "lab-intro", "title": "Práctica de prueba", "content_blocks": [
                bl(["[ ] Objetivo de la práctica"], "Objetivo"),
                bl(["Siga la guía", "https://github.com/Netec-Mx/x/blob/main/Capitulo01/README.md#" + "a" * 120], "Planteamiento e Instrucciones:"),
                bl(["Tiempo estimado: 6 minutos"])]},
            {"layout": "text-only", "title": "Resultados Esperados", "subtitle": "Práctica de prueba", "content_blocks": []},
            {"layout": "chapter-summary", "title": "Resumen del capítulo", "content_blocks": [bl(["Idea uno", "Idea dos"])]},
            {"layout": "single-column", "title": "Referencias Bibliográficas", "content_blocks": [bl(["https://learn.microsoft.com/es-es/copilot/"])]},
            {"layout": "glossary", "title": "Glosario", "content_blocks": [{"type": "glossary", "items": [{"term": "Prompt", "definition": "Instrucción"}]}]},
            {"layout": "gracias", "title": "¡Gracias!", "subtitle": "¿Dudas?", "content_blocks": []},
        ],
    }


def _construir(estructura=None, **kw):
    pedidos = []

    def asset(key):
        pedidos.append(key)
        return _png()

    datos = dpb.build_pptx_from_structure(estructura or _estructura(), asset_loader=asset,
                                          image_loader=lambda url: (pedidos.append(url), _png())[1], **kw)
    return Presentation(io.BytesIO(datos)), pedidos


def _textos(slide):
    return " ".join(sh.text_frame.text for sh in slide.shapes if sh.has_text_frame)


def test_modo_por_defecto_y_precedencia():
    os.environ.pop("PPT_MODE", None)
    assert pptx_skills.resolver_modo({}) == "direct"
    assert pptx_skills.resolver_modo({"ppt_mode": "html"}) == "html"
    assert pptx_skills.resolver_modo({}, {"ppt_mode": "html"}) == "html"
    assert pptx_skills.resolver_modo({"ppt_mode": "direct"}, {"ppt_mode": "html"}) == "direct"
    os.environ["PPT_MODE"] = "html"
    try:
        assert pptx_skills.resolver_modo({}) == "html"
        assert pptx_skills.resolver_modo({"ppt_mode": "nonsense"}) == "html"
    finally:
        os.environ.pop("PPT_MODE")


def test_prompt_directo_con_estructura_y_catalogo():
    p = pptx_skills.system_prompt_directo(min_slides=3, max_slides=7, target_slides=5, image_slide_target=2)
    for clave in ("NETEC COURSE STRUCTURE", "chapter summary", "glossary", "key_points", "process",
                  "comparison", "key_idea", "between 3 and 7", "about 5", "about 2", "notes"):
        assert clave in p, clave
    assert "520px" not in p and "HTML slides" not in p


def test_disenos_nuevos_se_recortan_y_degradan():
    tarjetas = pptx_skills.a_formato_interno({"layout": "key_points", "title": "T", "content": {
        "items": [{"title": str(i), "text": "x"} for i in range(7)]}})
    assert tarjetas["layout"] == "key-points" and len(tarjetas["content_blocks"][0]["items"]) == 4
    pocos = pptx_skills.a_formato_interno({"layout": "process", "title": "T", "content": {"steps": [{"title": "a"}]}})
    assert pocos["layout"] == "text-only" and pocos["content_blocks"][0]["items"] == ["a"]
    vacia = pptx_skills.a_formato_interno({"layout": "comparison", "title": "T", "content": {"left": {"items": ["x"]}}})
    assert vacia["layout"] == "text-only"


def test_vista_previa_html_conserva_el_contenido():
    s = pptx_skills.a_formato_interno({"layout": "process", "title": "P", "content": {
        "steps": [{"title": "Uno", "text": "a"}, {"title": "Dos", "text": "b"}, {"title": "Tres", "text": "c"}]}})
    h = pptx_skills.slide_para_html(s)
    assert h["layout"] == "text-only"
    assert h["content_blocks"][0]["items"][0].startswith("**1. Uno**")
    idea = pptx_skills.slide_para_html(pptx_skills.a_formato_interno(
        {"layout": "key_idea", "title": "I", "content": {"statement": "Frase", "support": "Apoyo"}}))
    assert idea["content_blocks"][0] == {"type": "callout", "text": "Frase"}


def test_el_constructor_dibuja_todo_el_curso_con_marca_netec():
    prs, pedidos = _construir()
    # 24 diapositivas de entrada; la lista larga se reparte en varias páginas.
    assert len(prs.slides) >= 25
    assert dpb.LOGO_KEY in pedidos and dpb.ASSETS["portada"] in pedidos
    assert any("images/01-01-0001.png" in str(p) for p in pedidos)
    portada = prs.slides[0]
    assert "60 min" in _textos(portada) and "Intermedio" in _textos(portada)
    # todas llevan el logo (imagen) salvo ninguna
    for idx, slide in enumerate(prs.slides):
        assert any(sh.shape_type == 13 for sh in slide.shapes), f"sin logo en {idx + 1}"
    textos = [_textos(s) for s in prs.slides]
    assert any("(1/" in t and "Lista larga" in t for t in textos), "la lista larga no se repartió"
    assert any("Espacio para la captura" in t for t in textos)
    assert any("CAPÍTULO" in t and "01" in t for t in textos)
    assert any("PRÁCTICA" in t and "6 minutos" in t for t in textos)
    tablas = [sh for s in prs.slides for sh in s.shapes if sh.has_table]
    assert tablas and tablas[0].table.cell(0, 0).text == "Herramienta"


def test_notas_y_enlaces():
    prs, _ = _construir()
    notas = [s.notes_slide.notes_text_frame.text for s in prs.slides if s.has_notes_slide]
    assert "Guion del instructor" in notas
    assert "Course title slide" not in notas
    enlaces = [r.hyperlink.address for s in prs.slides for sh in s.shapes if sh.has_text_frame
               for p in sh.text_frame.paragraphs for r in p.runs if r.hyperlink.address]
    assert "https://learn.microsoft.com/es-es/copilot/" in enlaces
    # la URL larga de la práctica no se muestra entera pero sigue enlazada
    assert any(e.startswith("https://github.com/Netec-Mx/x/") for e in enlaces)
    visibles = " ".join(_textos(s) for s in prs.slides)
    assert "a" * 120 not in visibles


def test_diapositiva_rota_no_tumba_la_presentacion():
    est = _estructura()
    est["slides"].insert(3, {"layout": "table", "title": "Mala", "content_blocks": [{"type": "table", "headers": None, "rows": "x"}]})
    prs, _ = _construir(est)
    assert any("Mala" in _textos(s) for s in prs.slides)


def test_el_control_de_calidad_es_el_mismo():
    from ppt_quality import PptQualityError

    est = _estructura()
    est["course_metadata"]["course_duration_hours"] = 0.1
    # Las fijas no cuentan: hacen falta más de 10 diapositivas de contenido.
    est["slides"][10:10] = [
        {"layout": "text-only", "title": f"Tema {i}",
         "content_blocks": [{"type": "bullets", "items": [f"Idea distinta número {i} del tema"]}]}
        for i in range(12)
    ]
    try:
        _construir(est)
    except PptQualityError as e:
        assert e.report["issues"][0]["code"] == "slide_count_cap"
    else:
        raise AssertionError("el tope de diapositivas debía rechazar la presentación")
    prs, _ = _construir(est, reject_on_issues=False)
    assert len(prs.slides) > 0


def test_el_generador_finaliza_disenos_directos():
    import html_first_generator as hfg

    gen = hfg.HTMLFirstGenerator(model=None, ppt_mode="direct")
    assert gen.ppt_mode == "direct"
    finales = gen._finalize_validated_slides([
        {"layout": "key_points", "title": "K", "content": {"items": [{"title": "a", "text": "b"}, {"title": "c", "text": "d"}]}},
        {"layout": "text_only", "title": "T", "content": {"bullets": ["uno", "dos"]}},
    ], None)
    assert finales[0]["content_blocks"][0]["type"] == "cards"
    assert finales[1]["layout"] == "text-only"
    html = hfg.generate_html_output(finales, image_url_mapping={})
    assert "<strong>a</strong>" in html or "a</strong>" in html


class _S3:
    def __init__(self, objetos):
        self.objetos = objetos
        self.puestos = {}

    def get_object(self, Bucket, Key):
        if Key not in self.objetos:
            raise KeyError(Key)
        return {"Body": io.BytesIO(self.objetos[Key])}

    def put_object(self, Bucket, Key, Body, **_):
        self.puestos[Key] = Body

    def generate_presigned_url(self, *a, **k):
        return "https://firmado"


def test_export_usa_directo_y_vuelve_a_html_si_falla():
    export = importlib.import_module("export_ppt")
    est = _estructura()
    s3 = _S3({"p/infographics/infographic_structure.json": json.dumps(est).encode(),
              dpb.LOGO_KEY: _png(), "p/images/01-01-0001.png": _png()})
    export._load_supplementary_data = lambda *a: {}
    datos = export._try_direct_export(s3, "b", "p", {})
    assert datos and Presentation(io.BytesIO(datos)).slides
    assert export._try_direct_export(s3, "b", "p", {"ppt_mode": "html"}) is None
    original = dpb.build_pptx_from_structure
    dpb.build_pptx_from_structure = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    try:
        assert export._try_direct_export(s3, "b", "p", {}) is None
    finally:
        dpb.build_pptx_from_structure = original
    r = export._upload_and_presign(s3, "b", "p/exports/p.pptx", "p.pptx", datos, "direct")
    assert json.loads(r["body"])["ppt_mode"] == "direct" and "p/exports/p.pptx" in s3.puestos


def test_copias_y_despliegue():
    with open(os.path.join(_GEN, "pptx_skills.py"), encoding="utf-8") as a, \
            open(os.path.join(_MERGER, "pptx_skills.py"), encoding="utf-8") as b:
        assert a.read() == b.read(), "ppt_merger/pptx_skills.py debe ser copia del canónico"
    with open(os.path.join(_HERE, "deploy.ps1"), encoding="utf-8") as fh:
        assert "strands_infographic_generator\\pptx_skills.py" in fh.read()
    with open(os.path.join(_HERE, "template.yaml"), encoding="utf-8") as fh:
        plantilla = fh.read()
    assert plantilla.count("PPT_MODE: direct") == 3 and "PPT_DIRECT_MODEL_PROVIDER: openai" in plantilla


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
