"""Fix after the ninth THOR run and Docker desde cero a third time (24/12/2026).

An outline title (module, lesson, topic or subtopic) enters the glossary only
when its definition is about it: the first words of the definition's first
sentence name one of the title's own words, and the sentence is not advice
(«Antes de…», «Cuando…»). «Operaciones con Contenedores» defined by «Una imagen
contiene…» is left out. ``GLOSSARY_KEEP_TOPIC_TITLES=1`` keeps titles as before.

    python test_run9_fixes.py
"""

import importlib.util
import os
import sys

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
_HERE = os.path.dirname(os.path.abspath(__file__))
_LAMBDA = os.path.join(_HERE, "lambda")
if _LAMBDA not in sys.path:
    sys.path.insert(0, _LAMBDA)

_spec = importlib.util.spec_from_file_location("book_builder_run9", os.path.join(_LAMBDA, "book_builder.py"))
bb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bb)


# --- The rule ------------------------------------------------------------------------

def test_definicion_sobre_otra_cosa_no_trata_del_titulo():
    assert not bb._definicion_trata_de(
        "Operaciones con Contenedores", "Una imagen contiene los archivos y la configuración inicial."
    )
    assert not bb._definicion_trata_de(
        "Introducción a la Contenerización", "Docker proporciona herramientas para construir y ejecutar aplicaciones."
    )
    assert not bb._definicion_trata_de(
        "Persistencia de datos con Volúmenes",
        "Cuando una aplicación escribe en el sistema de archivos del contenedor, lo hace en una capa propia.",
    )


def test_definicion_que_nombra_el_titulo_trata_de_el():
    assert bb._definicion_trata_de(
        "Comunicación entre contenedores (Bridge networks)",
        "Una red puente conecta contenedores que se ejecutan en el mismo anfitrión.",
    )
    assert bb._definicion_trata_de(
        "Administración Remota Segura", "La administración remota segura consiste en operar un sistema a distancia."
    )
    # Six-letter stems: «gráfica» matches «Gráfico».
    assert bb._definicion_trata_de(
        "Arquitectura del Entorno Gráfico", "La arquitectura gráfica de Linux puede entenderse como capas."
    )


def test_consejo_no_es_definicion():
    assert not bb._definicion_trata_de(
        "Operaciones con Contenedores", "Antes de operar sobre un contenedor, decide si necesitas crear uno nuevo."
    )


def test_titulos_del_temario():
    temario = {"modules": [{"title": "Almacenamiento y Redes", "lessons": [{
        "title": "Persistencia de datos con Volúmenes",
        "topics": [{"title": "1.1.1 Comunicación entre contenedores (Bridge networks)",
                    "subtopics": [{"title": "¿Qué es un volumen?"}]}],
    }]}]}
    titulos = bb._titulos_del_temario(temario)
    assert "almacenamiento y redes" in titulos
    assert "persistencia de datos con volumenes" in titulos
    assert "comunicacion entre contenedores" in titulos
    assert "que es un volumen" in titulos


# --- In the glossary -----------------------------------------------------------------

_TEMARIO = {"course": {"title": "Docker desde cero", "language": "es", "modules": [{
    "title": "Módulo 1. Contenedores",
    "lessons": [{
        "title": "Operaciones con Contenedores",
        "topics": [{"title": "Operaciones con Contenedores"}, {"title": "Volúmenes"}],
    }],
}]}}

_LECCION = (
    "## Operaciones con Contenedores\n\n"
    "Una imagen contiene los archivos y la configuración inicial necesarios para ejecutar una aplicación.\n\n"
    "## Volúmenes\n\n"
    "Un volumen es un recurso de almacenamiento que Docker administra por separado del contenedor.\n"
)


def _glosario(**entorno):
    antes = {k: os.environ.get(k) for k in entorno}
    os.environ.update(entorno)
    try:
        modulos = [(1, {"lessons": [{"title": "Operaciones con Contenedores", "content": _LECCION}]})]
        return bb.extract_glossary_entries(modulos, True, 20, _TEMARIO)
    finally:
        for clave, valor in antes.items():
            if valor is None:
                os.environ.pop(clave, None)
            else:
                os.environ[clave] = valor


def test_titulo_con_definicion_ajena_queda_fuera():
    terminos = [e["term"] for e in _glosario()]
    assert "Operaciones con Contenedores" not in terminos, terminos
    assert "Volúmenes" in terminos, terminos


def test_interruptor_conserva_el_comportamiento_anterior():
    terminos = [e["term"] for e in _glosario(GLOSSARY_KEEP_TOPIC_TITLES="1")]
    assert "Operaciones con Contenedores" in terminos, terminos


def test_termino_que_no_es_titulo_no_cambia():
    # «Docker» is not an outline title: the title rule does not apply to it.
    assert bb._norm_glosario("Docker") not in bb._titulos_del_temario(_TEMARIO["course"])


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
