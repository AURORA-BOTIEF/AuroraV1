"""Fixes after the eighth THOR run and Docker desde cero again (24/12/2026).

1. Glossary slides:
   - a definition that is a sentence about the term keeps the term
     («Docker es una plataforma…», not «es una plataforma…»); a label
     («Docker: plataforma…») is still stripped, and what is left is capitalized;
   - pages are titled «Glosario (1/2)», «Glosario (2/2)», not «Glosario (cont.) (2/2)»;
   - each card is as tall as its text, so a long definition no longer runs into
     the card below and two entries are no longer stretched to full height.
2. Neutral phrase: a blank that stands for a version reads «la versión que
   indique el instructor», not «la opción…».

    python test_run8_fixes.py
"""

import filecmp
import importlib.util
import io
import os
import sys

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
_HERE = os.path.dirname(os.path.abspath(__file__))
_LAMBDA = os.path.join(_HERE, "lambda")
for _p in (os.path.join(_LAMBDA, "ppt_merger"), _LAMBDA):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from pptx import Presentation  # noqa: E402
from pptx.util import Emu  # noqa: E402

import direct_pptx_builder as dpb  # noqa: E402
import template_tokens as tt  # noqa: E402


def _cargar(ruta, nombre):
    spec = importlib.util.spec_from_file_location(nombre, ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


_GENERADORES = [
    _cargar(os.path.join(_LAMBDA, carpeta, "html_first_generator.py"), f"hfg_{carpeta}")
    for carpeta in ("ppt_merger", "strands_infographic_generator")
]

_LARGA = (
    "En un mismo anfitrión Docker, una red de puente conecta las interfaces virtuales de varios "
    "contenedores. Cada uno mantiene su propio entorno de red, pero puede enviar tráfico a otros "
    "miembros de la red."
)
_ENTRADAS = [
    ("Cliente", "El cliente es temporal: desaparece al terminar, así que es normal no verlo después."),
    ("Comunicación entre contenedores (Bridge networks)", _LARGA),
    ("Contenedores", "Un contenedor es una instancia creada a partir de esa imagen."),
    ("Docker", "Docker es una plataforma que proporciona herramientas para construir imágenes."),
    ("Docker Engine", "Docker Engine es la tecnología cliente-servidor que gestiona imágenes y contenedores."),
    ("Dockerfile", "Un Dockerfile describe la preparación de la imagen y el comportamiento del contenedor."),
    ("Imágenes", "Una imagen es un paquete de solo lectura que reúne archivos y dependencias."),
    ("Volúmenes", "Los volúmenes separan el ciclo de vida de los datos del ciclo de vida del contenedor."),
]


# --- 1a. Definitions keep their subject ----------------------------------------------

def test_definicion_que_es_una_frase_conserva_el_termino():
    md = "- **Docker**: Docker es una plataforma que proporciona herramientas para construir imágenes."
    for hfg in _GENERADORES:
        items = hfg._parse_glossary_items(md)
        assert items[0]["definition"].startswith("Docker es una plataforma"), items


def test_etiqueta_repetida_se_quita_y_se_capitaliza():
    md = "- **Docker**: Docker: plataforma para construir y ejecutar contenedores en un anfitrión."
    for hfg in _GENERADORES:
        assert hfg._parse_glossary_items(md)[0]["definition"] == (
            "Plataforma para construir y ejecutar contenedores en un anfitrión."
        )


def test_termino_dentro_de_otra_palabra_no_se_corta():
    md = "- **Docker**: Dockerfile describe cómo preparar la imagen de una aplicación paso a paso."
    for hfg in _GENERADORES:
        assert hfg._parse_glossary_items(md)[0]["definition"].startswith("Dockerfile describe")


# --- 1b. One page marker --------------------------------------------------------------

def test_titulos_de_pagina_sin_cont():
    items = [{"term": t, "definition": d} for t, d in _ENTRADAS]
    for hfg in _GENERADORES:
        slides = hfg.create_glossary_slides(items, True, 1)
        assert len(slides) == 2
        titulos = [f"{s['title']} {s['subtitle']}".strip() for s in slides]
        assert titulos == ["Glosario (1/2)", "Glosario (2/2)"], titulos
        unica = hfg.create_glossary_slides(items[:2], False, 1)
        assert [f"{s['title']} {s['subtitle']}".strip() for s in unica] == ["Glossary"]


def test_otros_caminos_sin_cont():
    for ruta in ("deck_builder/deck_builder.py", "ppt_merger/html_to_ppt_styled.py"):
        with open(os.path.join(_LAMBDA, ruta), encoding="utf-8") as f:
            assert "Glosario (cont.)" not in f.read(), ruta


# --- 1c. Cards as tall as their text --------------------------------------------------

def _solapan(a, b):
    return not (a[0] + a[2] <= b[0] or b[0] + b[2] <= a[0] or a[1] + a[3] <= b[1] or b[1] + b[3] <= a[1])


def test_tarjetas_sin_solaparse_y_dentro_del_area():
    alto = 4.9
    colocadas, _, _ = dpb._disposicion_glosario(_ENTRADAS[:6], alto)
    assert len(colocadas) == 6
    for i, a in enumerate(colocadas):
        assert a[1] + a[3] <= alto + 1e-6, a
        for b in colocadas[i + 1:]:
            assert not _solapan(a[:4], b[:4]), (a[4], b[4])


def test_tarjeta_larga_es_mas_alta_y_la_fila_comparte_altura():
    colocadas, _, _ = dpb._disposicion_glosario(_ENTRADAS[:4], 4.9)
    altos = {c[4]: c[3] for c in colocadas}
    assert altos["Comunicación entre contenedores (Bridge networks)"] == altos["Cliente"]
    assert altos["Comunicación entre contenedores (Bridge networks)"] > altos["Contenedores"]


def test_pocas_entradas_no_ocupan_toda_la_altura():
    colocadas, _, _ = dpb._disposicion_glosario(_ENTRADAS[6:], 4.9)
    assert len(colocadas) == 2
    assert all(c[3] < 2.0 for c in colocadas), colocadas


def test_la_letra_baja_si_no_cabe():
    _, pt_holgado, _ = dpb._disposicion_glosario(_ENTRADAS[:2], 4.9)
    _, pt_justo, _ = dpb._disposicion_glosario([(t, _LARGA) for t, _ in _ENTRADAS[:6]], 4.9)
    assert pt_justo < pt_holgado


def test_diapositiva_construida_sin_solapes():
    from PIL import Image

    def png():
        buf = io.BytesIO()
        Image.new("RGB", (40, 20), (0, 64, 160)).save(buf, "PNG")
        return buf.getvalue()

    items = [{"term": t, "definition": d} for t, d in _ENTRADAS]
    slides = _GENERADORES[0].create_glossary_slides(items, True, 1)
    datos = dpb.build_pptx_from_structure(
        {"course_title": "Docker", "course_metadata": {"title": "Docker", "language": "es"}, "slides": slides},
        asset_loader=lambda k: png(), image_loader=lambda u: png(),
    )
    prs = Presentation(io.BytesIO(datos))
    for slide in prs.slides:
        cajas = [
            tuple(Emu(v).inches for v in (sh.left, sh.top, sh.width, sh.height))
            for sh in slide.shapes
            if sh.has_text_frame and sh.text_frame.text.strip() and any(t in sh.text_frame.text for t, _ in _ENTRADAS)
        ]
        assert cajas
        for i, a in enumerate(cajas):
            for b in cajas[i + 1:]:
                assert not _solapan(a, b)


# --- 2. Version wording ---------------------------------------------------------------

_CAT = {"idioma_neutro": "es"}


def _r(texto, catalogo=_CAT):
    return tt.reemplazar_texto(texto, catalogo)[0]


def test_hueco_de_version():
    assert _r("| Docker | Versiones de cliente y motor del contexto: [POR CONFIRMAR] con `docker version`. |") == (
        "| Docker | Versiones de cliente y motor del contexto: La versión que indique el instructor con `docker version`. |"
    )
    assert _r("Incluido en la imagen de Node.js; [POR CONFIRMAR] con `npm --version`.") == (
        "Incluido en la imagen de Node.js; la versión que indique el instructor con `npm --version`."
    )
    assert _r("Client versions: [POR CONFIRMAR] with `docker version`.", {"idioma_neutro": "en"}) == (
        "Client versions: The version the instructor indicates with `docker version`."
    )


def test_hueco_que_no_es_version_sigue_siendo_opcion():
    assert _r("Abra la [POR CONFIRMAR] y continúe.") == "Abra la opción que indique el instructor y continúe."
    # A version mentioned in another sentence does not count.
    assert _r("Elija [POR CONFIRMAR]. Luego revise la versión.") == (
        "Elija la opción que indique el instructor. Luego revise la versión."
    )


def test_copias_de_template_tokens_identicas():
    base = os.path.join(_LAMBDA, "template_tokens.py")
    for carpeta in ("setup_guide_builder", "strands_lab_planner", "strands_lab_writer"):
        assert filecmp.cmp(base, os.path.join(_LAMBDA, carpeta, "template_tokens.py"), shallow=False), carpeta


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
