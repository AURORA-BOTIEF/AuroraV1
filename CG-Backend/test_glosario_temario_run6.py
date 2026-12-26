"""Fixes after the sixth THOR run (23/12/2026).

1. Glossary terms come from the course outline. With an outline, a term is a
   name the outline uses (a product, a feature, a named kind of thing) or a
   term a lesson marks that the outline also names. It enters the glossary only
   when the course explains it: a heading named after it, a «**Term**: …» line
   outside a demo section, or a sentence whose subject is the term. Bold labels
   of demo panels («**Premium:** ilustra cómo…») are no longer a source.
   ``GLOSSARY_TERMS_FROM=lessons`` restores the lesson-driven extraction.
2. A blank the lab writer cannot fill ([POR CONFIRMAR]) becomes one phrase in
   the course language, worded to fit the sentence. The Setup Guide keeps the
   bilingual phrase. ``LAB_NEUTRAL_BILINGUAL=1`` restores it in labs.
3. An annex heading with nothing under it is dropped.
   ``LAB_KEEP_EMPTY_ANNEX=1`` keeps it.

    python test_glosario_temario_run6.py
"""

import filecmp
import importlib.util
import os
import sys

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
_HERE = os.path.dirname(os.path.abspath(__file__))
_WRITER = os.path.join(_HERE, "lambda", "strands_lab_writer")
for _p in (_WRITER, os.path.join(_HERE, "lambda"), _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import lab_polish as lp  # noqa: E402
import template_tokens as tt  # noqa: E402


def _cargar_book_builder():
    ruta = os.path.join(_HERE, "lambda", "book_builder.py")
    spec = importlib.util.spec_from_file_location("book_builder_run6", ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


class _Entorno:
    def __init__(self, **valores):
        self.valores = valores
        self.antes = {}

    def __enter__(self):
        for clave, valor in self.valores.items():
            self.antes[clave] = os.environ.get(clave)
            os.environ[clave] = valor
        return self

    def __exit__(self, *_):
        for clave, valor in self.antes.items():
            if valor is None:
                os.environ.pop(clave, None)
            else:
                os.environ[clave] = valor


# --- 1. Glossary from the outline ------------------------------------------------

_TEMARIO = {
    "course": {
        "title": "Aprovecha Microsoft 365 Copilot para aumentar tu productividad",
        "description": (
            "Técnicas de prompting y agentes integrados de Microsoft 365 Copilot. "
            "No usar Power Automate en este curso."
        ),
        "language": "es",
        "modules": [
            {
                "title": "Módulo. Mejores prácticas para utilizar Microsoft 365 Copilot",
                "lessons": [
                    {
                        "title": "Cómo piensa Microsoft 365 Copilot y por qué no siempre responde igual.",
                        "topics": [{"title": "Cómo piensa Microsoft 365 Copilot y por qué no siempre responde igual."}],
                    },
                    {
                        "title": (
                            "Cómo los agentes gratuitos, de plantilla y Premium de Microsoft 365 Copilot "
                            "amplían las capacidades de la inteligencia artificial."
                        ),
                    },
                    {"title": "Introducción a la creación de agentes personalizados mediante Agent Builder."},
                    {"title": "1.4 Identificar el software libre y sus licencias"},
                ],
                "lab_activities": [
                    {"title": "Práctica: uso de HTTPS y de HTTP en Copilot Chat y Copilot en Outlook.", "description": ""},
                ],
            }
        ],
    }
}

_LECCION_DEMO = """# 1.1: Demo: Cómo piensa Microsoft 365 Copilot

## Objetivos de Aprendizaje

- **Identificar** cuándo iniciar una consulta en Microsoft 365 Copilot Chat y cuándo trabajar desde Outlook.

## Qué mostrará el instructor

- Copilot genera texto a partir de la petición y del contexto disponible; no recupera necesariamente una respuesta fija.

## Resumen de la Demostración

- **Gratuito:** ilustra cómo un agente disponible sin cargo adicional puede organizar las notas que se le proporcionan.
- **De plantilla:** muestra cómo una configuración predefinida puede servir de punto de partida para obtener informes.
- **Premium:** ilustra cuándo conviene evaluar capacidades adicionales, como sintetizar información de varias fuentes.
- **Agent Builder:** el instructor abre la vista previa y muestra el agente de seguimiento operativo en pantalla.

En pantalla, el instructor distingue el **nombre** del agente de sus **instrucciones**. El nombre permite reconocerlo; las instrucciones definen la tarea.

Power Automate es una herramienta de automatización de flujos que este curso no usa.
"""

_LECCION_TEORIA = """# 1.4: Software libre

## Conceptos clave

- **Agent Builder:** herramienta de Microsoft 365 Copilot para crear agentes personalizados con instrucciones y fuentes propias.

El **software libre** es aquel que respeta la libertad del usuario para ejecutarlo, estudiarlo y compartirlo.

Las **licencias permisivas** permiten incorporar el código en software propietario sin publicar los cambios.

HTTP es un protocolo sin estado basado en el modelo solicitud-respuesta.
"""


def _glosario(bb, lecciones, temario=_TEMARIO):
    modulos = [(1, {"lessons": [{"title": f"L{i}", "content": c} for i, c in enumerate(lecciones)]})]
    return {e["term"]: e for e in bb.extract_glossary_entries(modulos, True, 20, temario)}


def test_los_terminos_salen_del_temario():
    bb = _cargar_book_builder()
    terminos = bb._terminos_del_temario(_TEMARIO["course"])
    for esperado in ("Microsoft 365 Copilot", "Agent Builder", "Premium", "agentes de plantilla",
                     "agentes gratuitos", "agentes personalizados", "Copilot Chat", "HTTPS", "HTTP"):
        assert esperado in terminos, (esperado, terminos)
    # Sentence starters and numbered titles do not become names.
    for ajeno in ("Cómo", "Introducción", "Práctica", "Identificar", "Módulo"):
        assert ajeno not in terminos, (ajeno, terminos)


def test_una_prohibicion_del_temario_no_da_terminos():
    bb = _cargar_book_builder()
    assert "Power Automate" not in bb._terminos_del_temario(_TEMARIO["course"])
    assert "Power Automate" not in _glosario(bb, [_LECCION_DEMO])


def test_las_etiquetas_de_la_demo_no_entran():
    bb = _cargar_book_builder()
    glosario = _glosario(bb, [_LECCION_DEMO])
    # Outline terms, but the demo panel only gives examples of them.
    for etiqueta in ("Gratuito", "De plantilla", "Premium", "Agent Builder"):
        assert etiqueta not in glosario, (etiqueta, glosario)
    # Bold words in running text and objective verbs are not outline terms.
    assert "nombre" not in glosario and "Identificar" not in glosario, glosario


def test_una_frase_que_explica_el_termino_lo_define():
    bb = _cargar_book_builder()
    glosario = _glosario(bb, [_LECCION_DEMO])
    assert "Copilot" in glosario, glosario
    assert glosario["Copilot"]["definition"].startswith("Copilot genera texto")
    assert glosario["Copilot"]["fuente"] == "temario"


def test_la_misma_etiqueta_fuera_de_una_demo_define():
    bb = _cargar_book_builder()
    glosario = _glosario(bb, [_LECCION_DEMO, _LECCION_TEORIA])
    assert "Agent Builder" in glosario, glosario
    assert glosario["Agent Builder"]["definition"].startswith("herramienta de Microsoft 365")


def test_un_termino_de_leccion_que_el_temario_nombra_entra():
    bb = _cargar_book_builder()
    glosario = _glosario(bb, [_LECCION_TEORIA])
    assert "software libre" in glosario, glosario
    # The outline never names permissive licences: a lesson term alone is not enough.
    assert "licencias permisivas" not in {t.lower() for t in glosario}, glosario


def test_una_sigla_no_toma_la_definicion_de_otra():
    bb = _cargar_book_builder()
    glosario = _glosario(bb, [_LECCION_TEORIA])
    assert "HTTP" in glosario, glosario
    assert "HTTPS" not in glosario, glosario


def test_una_definicion_sin_terminar_no_entra():
    bb = _cargar_book_builder()
    leccion = "## Comandos\n\nAgent Builder acepta la siguiente sintaxis general:\n\n```\nagent build\n```\n"
    assert "Agent Builder" not in _glosario(bb, [leccion])


def test_el_interruptor_vuelve_a_las_lecciones():
    bb = _cargar_book_builder()
    with _Entorno(GLOSSARY_TERMS_FROM="lessons", GLOSSARY_DEMO_EXAMPLES="1"):
        glosario = _glosario(bb, [_LECCION_DEMO])
    assert "Premium" in glosario, glosario


def test_sin_temario_se_usan_las_lecciones():
    bb = _cargar_book_builder()
    glosario = _glosario(bb, [_LECCION_TEORIA], temario=None)
    assert "Agent Builder" in glosario, glosario


# --- 2. Neutral wording for unconfirmed names -------------------------------------

def _neutro(texto, **meta):
    return tt.sanear_markdown(texto, course_meta=meta or None)[0]


def test_la_frase_neutra_encaja_en_la_frase():
    casos = {
        "Distinga Idea Coach (ideas) y [POR CONFIRMAR] (mejora de prompts).":
            "Distinga Idea Coach (ideas) y la opción que indique el instructor (mejora de prompts).",
        "2. Si la opción de edición [POR CONFIRMAR] está habilitada, trabaje en una copia.":
            "2. Si la opción de edición (por confirmar con el instructor) está habilitada, trabaje en una copia.",
        "Abra la [POR CONFIRMAR] y revise el resultado.":
            "Abra la opción que indique el instructor y revise el resultado.",
        "[POR CONFIRMAR] permite mejorar un prompt.":
            "La opción que indique el instructor permite mejorar un prompt.",
        "| Prompt Coach | [POR CONFIRMAR] |":
            "| Prompt Coach | Por confirmar con el instructor |",
        "- [POR CONFIRMAR]":
            "- Por confirmar con el instructor",
        "Use el agente ([POR CONFIRMAR]) para esta tarea.":
            "Use el agente (por confirmar con el instructor) para esta tarea.",
    }
    for entrada, esperado in casos.items():
        assert _neutro(entrada) == esperado, (entrada, _neutro(entrada))


def test_la_guia_de_laboratorio_queda_en_un_solo_idioma():
    texto = "## Paso 1\n\nEn la vista de prueba [POR CONFIRMAR], ejecute los dos prompts del anexo."
    salida = _neutro(texto)
    assert "Verify" not in salida and "/" not in salida, salida
    ingles = _neutro("Open the chat and select [POR CONFIRMAR] for this task.", language="en")
    assert ingles == "Open the chat and select the option the instructor indicates for this task.", ingles


def test_el_interruptor_devuelve_la_frase_bilingue():
    with _Entorno(LAB_NEUTRAL_BILINGUAL="1"):
        salida = _neutro("Distinga Idea Coach y [POR CONFIRMAR] (mejora de prompts).")
    assert tt.NEUTRO in salida, salida


def test_la_setup_guide_conserva_la_frase_bilingue():
    arbol, tokens, _ = tt.reemplazar_objeto({"note": "Instale [VERSIÓN POR VALIDAR]"}, {})
    assert arbol["note"] == f"Instale {tt.NEUTRO}", arbol
    assert tokens == ["[VERSIÓN POR VALIDAR]"]


def test_las_cuatro_copias_de_template_tokens_son_iguales():
    base = os.path.join(_HERE, "lambda", "template_tokens.py")
    for carpeta in ("setup_guide_builder", "strands_lab_planner", "strands_lab_writer"):
        copia = os.path.join(_HERE, "lambda", carpeta, "template_tokens.py")
        assert filecmp.cmp(base, copia, shallow=False), copia


# --- 3. Empty annex heading -----------------------------------------------------

_LAB_ANEXO_VACIO = """## Entorno de Laboratorio

Navegador e Internet.

### Anexo (datos ficticios)

## Instrucciones Paso a Paso

1. Envíe el prompt.
"""


def test_el_anexo_vacio_desaparece():
    salida, cambios = lp.quitar_anexo_vacio(_LAB_ANEXO_VACIO)
    assert cambios == 1 and "Anexo" not in salida, salida
    assert "Navegador e Internet.\n\n## Instrucciones Paso a Paso" in salida, salida


def test_el_anexo_con_datos_se_queda():
    con_datos = _LAB_ANEXO_VACIO.replace(
        "### Anexo (datos ficticios)\n", "### Anexo (datos ficticios)\n\n| Unidad | Horas |\n|---|---|\n| A | 6 |\n"
    )
    assert lp.quitar_anexo_vacio(con_datos) == (con_datos, 0)
    con_subtitulo = _LAB_ANEXO_VACIO.replace(
        "### Anexo (datos ficticios)\n", "### Anexo (datos ficticios)\n\n#### relevo.csv\n\nUnidad,Horas\n"
    )
    assert lp.quitar_anexo_vacio(con_subtitulo)[1] == 0


def test_un_anexo_dentro_de_codigo_no_se_toca():
    texto = "```markdown\n## Anexo\n```\n\n## Resumen\n\nFin."
    assert lp.quitar_anexo_vacio(texto) == (texto, 0)


def test_el_interruptor_conserva_el_anexo_vacio():
    with _Entorno(LAB_KEEP_EMPTY_ANNEX="1"):
        assert lp.quitar_anexo_vacio(_LAB_ANEXO_VACIO) == (_LAB_ANEXO_VACIO, 0)


def test_el_writer_quita_el_anexo_vacio_antes_de_guardar():
    fuente = open(os.path.join(_WRITER, "strands_lab_writer.py"), encoding="utf-8").read()
    quitar = fuente.index("saneado, _anexos_vacios = quitar_anexo_vacio(saneado)")
    guardar = fuente.index("lab_key = _guardar_guia_con_reintento(", quitar)
    assert quitar < guardar
    texto, informe = lp.pulir_laboratorio(_LAB_ANEXO_VACIO, es_demo=True)
    assert informe.get("anexo_vacio") == 1 and "Anexo" not in texto, informe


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
