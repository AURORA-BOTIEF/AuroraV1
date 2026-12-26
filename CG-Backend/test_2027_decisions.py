"""Decisiones del 26/12/2026: glosario definido a propósito, archivos nombrados con
origen y un reintento propio para lo que el temario exige y la guía omite."""

import os
import re
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
for _carpeta in ("lambda", os.path.join("lambda", "strands_lab_writer")):
    sys.path.insert(0, os.path.join(_HERE, _carpeta))
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

import book_builder as bb  # noqa: E402
import terminos_clave as tc  # noqa: E402
from archivos_nombrados import (  # noqa: E402
    aplicar_completados,
    archivos_sin_origen,
    hallazgos_de_archivos,
    regla_para_prompt,
)
from test_referent_check import (  # noqa: E402
    _CARPETA_WRITER,
    _LAB_PLAN,
    _cargar_modulo,
    _ejecutar_writer,
)


def _leer(*partes):
    with open(os.path.join(_HERE, *partes), encoding="utf-8") as f:
        return f.read()


# --------------------------------------------------------------------------- #
# 1. Glosario: «Define the terms»
# --------------------------------------------------------------------------- #

_TEMARIO = {
    "course": {
        "title": "Docker desde cero",
        "modules": [
            {
                "title": "Fundamentos",
                "lessons": [
                    {"title": "Introducción a la Contenerización",
                     "topics": [{"title": "Arquitectura de Docker: Cliente, Daemon"}]},
                    {"title": "Gestión de Contenedores",
                     "topics": [{"title": "Persistencia de datos con Volúmenes"}]},
                ],
            }
        ],
    }
}


def _modulos(seccion_1, seccion_2=""):
    return [
        (1, {"title": "Fundamentos", "lessons": [
            {"title": "Introducción a la Contenerización", "content": seccion_1},
            {"title": "Gestión de Contenedores", "content": seccion_2},
        ]})
    ]


def test_las_dos_copias_de_terminos_clave_son_iguales():
    assert _leer("lambda", "terminos_clave.py") == _leer(
        "lambda", "strands_content_gen", "terminos_clave.py"
    )


@pytest.mark.parametrize("termino, frase, vale", [
    ("Dockerfile", "Un Dockerfile es un archivo de texto con las instrucciones de una imagen.", True),
    ("Volúmenes", "Un volumen es un almacenamiento que sobrevive al contenedor.", True),
    ("Daemon", "El daemon de Docker escucha las órdenes del cliente.", False),
    ("Docker", "Docker permite separar la aplicación del sistema.", False),
    ("Cliente", "Un cliente de Docker es un programa que envía solicitudes a Docker Engine.", True),
    ("Bridge", "Una red de tipo `bridge` es una red virtual que conecta contenedores.", True),
    ("Docker", "Un contenedor de Docker es un proceso aislado.", False),
    ("Cliente", "El cliente de la empresa que compra es temporal.", False),
    ("Bridge", "A bridge is a private network on one host.", True),
])
def test_define_exige_que_la_frase_diga_que_es(termino, frase, vale):
    assert tc.define(termino, frase) is vale


def test_cada_termino_lo_define_una_sola_leccion():
    reparto = tc.terminos_por_leccion(_TEMARIO["course"])
    definidos = [t for v in reparto.values() for t in v["definir"]]
    assert "Docker" in reparto[(1, 1)]["definir"]
    assert len(definidos) == len({tc._clave_de_termino(t) for t in definidos})


def test_el_glosario_usa_solo_lo_definido_a_proposito():
    leccion_1 = """# 1.1: Introducción
## Introducción
La contenerización cambia la forma de desplegar.

## Términos clave

- **Contenedor**: Un contenedor es un proceso aislado que comparte el núcleo del sistema.
- **Daemon**: El daemon es el servicio que crea y ejecuta los contenedores.
- **Kubernetes**: Kubernetes es un orquestador de contenedores.
- **Cliente**: El cliente envía órdenes.

## Arquitectura
Docker permite separar la aplicación del sistema operativo.
"""
    leccion_2 = """## Términos clave
- **Volumen**: Un volumen es un almacenamiento que sobrevive al contenedor.
"""
    entradas = bb.extract_glossary_entries(
        _modulos(leccion_1, leccion_2), True, max_entries=80, outline_data=_TEMARIO
    )
    # Kubernetes no lo nombra el temario; «Cliente» no está definido.
    assert [e["term"] for e in entradas] == ["Contenedor", "Daemon", "Volumen"]


def test_un_titulo_entra_junto_a_los_terminos_solo_si_se_define():
    def terminos(primera_frase):
        contenido = (
            "## Términos clave\n- **Daemon**: El daemon es el servicio que ejecuta los contenedores.\n\n"
            f"## Introducción a la Contenerización\n\n{primera_frase}\n"
        )
        return [e["term"] for e in bb.extract_glossary_entries(
            _modulos(contenido), True, max_entries=80, outline_data=_TEMARIO)]

    assert terminos("La contenerización cambia la forma de desplegar software en la empresa.") == ["Daemon"]


def test_el_interruptor_quita_la_seccion(monkeypatch):
    monkeypatch.setenv("LESSON_KEY_TERMS", "0")
    contenido = "## Términos clave\n- **Contenedor**: Un contenedor es un proceso aislado del sistema.\n"
    assert not tc.terminos_clave_activos()
    entradas = bb.extract_glossary_entries(_modulos(contenido), True, max_entries=80, outline_data=_TEMARIO)
    # Sin la sección como fuente, vuelve el camino anterior: nada marca el corte.
    assert all(e["fuente"] in ("temario", "leccion") for e in entradas)


def _prompt_de_lecciones(monkeypatch, demo=False):
    modulo = _cargar_modulo("strands_content_gen", os.path.join("lambda", "strands_content_gen"))
    curso = {"title": "Docker desde cero", "language": "es", "modules": _TEMARIO["course"]["modules"]}
    if demo:
        curso = {"title": "Curso", "language": "es", "modules": [
            {"title": "M", "lessons": [{"title": "Demo: Cómo piensa Microsoft 365 Copilot"}]}]}
    visto = {}

    class _Basta(Exception):
        pass

    def _espia(prompt, *a, **k):
        visto["prompt"] = prompt
        raise _Basta

    monkeypatch.setattr(modulo, "call_openai", _espia)
    with pytest.raises(Exception):
        modulo.generate_batch_single_call(
            1, 0, len(curso["modules"][0]["lessons"]), curso["modules"][0], curso, "openai", "clave"
        )
    return visto["prompt"]


def test_el_prompt_de_la_leccion_pide_los_terminos(monkeypatch):
    prompt = _prompt_de_lecciones(monkeypatch)
    assert "## Términos clave" in prompt or "## Key terms" in prompt
    assert re.search(r"(?:Candidatos que nombra el temario|Candidates the outline names): [^\n]*Docker", prompt)
    monkeypatch.setenv("LESSON_KEY_TERMS", "0")
    apagado = _prompt_de_lecciones(monkeypatch)
    assert "Términos clave" not in apagado and "Key terms" not in apagado


def test_la_demo_tambien_los_define_con_su_estructura_numerada(monkeypatch):
    prompt = _prompt_de_lecciones(monkeypatch, demo=True)
    assert "5. ## Términos clave" in prompt and "6. ## Referencias Bibliográficas" in prompt
    assert "7. ## Resultado esperado" in prompt
    monkeypatch.setenv("LESSON_KEY_TERMS", "0")
    apagado = _prompt_de_lecciones(monkeypatch, demo=True)
    assert "5. ## Referencias Bibliográficas" in apagado and "6. ## Resultado esperado" in apagado


@pytest.mark.parametrize("carpeta", ["strands_infographic_generator", "ppt_merger"])
@pytest.mark.parametrize("titulo, se_salta", [
    ("Introducción", True),
    ("Introducción del Curso", True),
    ("Introducción al capítulo", True),
    ("Introducción a la Contenerización", False),
    ("Introducción a la creación de agentes personalizados", False),
    ("Introduction to Docker", False),
    ("Introduction to this module", True),
    ("Resumen del Capítulo", True),
])
def test_una_leccion_real_llamada_introduccion_a_llega_a_la_presentacion(carpeta, titulo, se_salta):
    codigo = _leer("lambda", carpeta, "html_first_generator.py")
    inicio = codigo.index("def _lesson_title_is_bookend_skip")
    espacio = {"re": re}
    exec(codigo[inicio:codigo.index("\ndef ", inicio + 10)], espacio)  # noqa: S102 - código propio
    assert espacio["_lesson_title_is_bookend_skip"](titulo) is se_salta


# --------------------------------------------------------------------------- #
# 3. Archivos nombrados: «Add the rule»
# --------------------------------------------------------------------------- #

_ABRE = "# Lab\n\n## Instrucciones Paso a Paso\n\n### Paso 1: Abrir\n\n1. Abra `ventas.xlsx` y revise.\n"


@pytest.mark.parametrize("extra", [
    "\n## Anexo (datos ficticios)\n\n#### Libro «ventas.xlsx»\n\n| a | b |\n|---|---|\n| 1 | 2 |\n",
    "\n2. Cree `ventas.xlsx` y pegue la tabla del anexo.\n",
    "\n2. Guarde el libro como `ventas.xlsx`.\n",
    "\n```bash\necho 'a,b' > ventas.xlsx\n```\n",
    "\n2. Save the workbook as `ventas.xlsx`.\n",
    "\n2. Crea `ventas.xlsx` en la raíz de `docker/`, no en `app/`. Bajo `Caché`, pega las líneas del segundo build.\n",
])
def test_un_archivo_con_datos_o_creado_tiene_origen(extra):
    assert archivos_sin_origen(_ABRE + extra) == []


@pytest.mark.parametrize("extra", [
    "",
    "\n## Anexo (datos ficticios)\n\n#### Libro «ventas.xlsx»\n\n#### Hilo «Otro»\n\ntexto\n",
    "\n2. Cree `ventas.xlsx`.\n",
    "\n2. No guarde `ventas.xlsx`.\n",
])
def test_un_archivo_solo_abierto_o_titulado_sin_datos_no_lo_tiene(extra):
    assert [a["nombre"] for a in archivos_sin_origen(_ABRE + extra)] == ["ventas.xlsx"]


def test_no_son_archivos_del_alumno():
    texto = (
        "# Lab\n\nCon Node.js, si no existe `falta.csv` aparece un error. "
        "Nginx lee `/etc/nginx/nginx.conf` y `/usr/share/nginx/html/index.html`.\n"
    )
    assert archivos_sin_origen(texto) == []


def test_el_archivo_que_nombra_el_curso_va_aparte_y_el_resto_es_aviso_medio():
    faltan = archivos_sin_origen(_ABRE + "2. Abra `otro.docx`.\n", "El instructor entrega ventas.xlsx")
    assert {a["nombre"]: a["del_curso"] for a in faltan} == {"ventas.xlsx": True, "otro.docx": False}
    hallazgos = hallazgos_de_archivos(faltan)
    assert [(h["verificacion"], h["confianza"]) for h in hallazgos] == [("B12", "media")]


def test_completar_pone_los_datos_en_el_anexo_o_el_paso_que_crea():
    anexo = (
        "---FILE: ventas.xlsx---\nMODE: ANNEX\n| Región | Total |\n|---|---|\n| Norte | 5 |\n---END---"
    )
    texto, hechos = aplicar_completados(_ABRE, anexo, ["ventas.xlsx"])
    assert hechos == ["ventas.xlsx"] and "#### «ventas.xlsx»" in texto and "| Norte | 5 |" in texto
    assert archivos_sin_origen(texto) == []

    paso = (
        "---FILE: ventas.xlsx---\nMODE: STEP\n"
        "Cree `ventas.xlsx` con la tabla «Ventas» del anexo.\n---END---"
    )
    texto, hechos = aplicar_completados(_ABRE, paso, ["ventas.xlsx"])
    assert "1. Cree `ventas.xlsx` con la tabla «Ventas» del anexo. Abra `ventas.xlsx`" in texto
    assert archivos_sin_origen(texto) == []


def test_completar_sustituye_el_relleno_generico_y_no_trae_archivos_nuevos():
    generico = _ABRE + "\n## Anexo (datos ficticios)\n\n### ventas.xlsx\n\ncat > ventas.xlsx\n\n| x |\n|---|\n| Alfa |\n"
    r = "---FILE: ventas.xlsx---\nMODE: ANNEX\n| Planta | MWh |\n|---|---|\n| A | 9 |\n---END---"
    texto, hechos = aplicar_completados(generico, r, ["ventas.xlsx"])
    assert hechos and "Alfa" not in texto and "| A | 9 |" in texto
    malo = "---FILE: ventas.xlsx---\nMODE: ANNEX\nCopie todo desde secreto.xlsx.\n---END---"
    assert aplicar_completados(_ABRE, malo, ["ventas.xlsx"]) == (_ABRE, [])
    assert aplicar_completados(_ABRE, None, ["ventas.xlsx"]) == (_ABRE, [])


def test_la_regla_esta_en_el_prompt_del_writer(monkeypatch):
    modulo = _cargar_modulo("strands_lab_writer", _CARPETA_WRITER)
    contexto = {"target_language": "Spanish (Español)"}
    assert "NAMED FILES" in modulo._compact_single_lab_prompt(_LAB_PLAN, contexto, "", "r")
    monkeypatch.setenv("LAB_NAMED_FILES", "0")
    assert regla_para_prompt("Anexo") == ""
    assert "NAMED FILES" not in modulo._compact_single_lab_prompt(_LAB_PLAN, contexto, "", "r")


# --------------------------------------------------------------------------- #
# 5. Omisión: «Retry once»
# --------------------------------------------------------------------------- #

_SIN = """# Lab 01-01-01: Automatizar

## Descripcion General
El alumno automatiza un informe.

### Paso 1: Preparar
**Instructions:**
1. Revise el escenario.
**Expected output:** El escenario revisado.
"""
_CON = _SIN.replace("automatiza un informe", "automatiza un informe con Power Automate")
_PLAN = {"lab_plans": [{**_LAB_PLAN, "elementos_del_temario": [{"valor": "Power Automate", "tipo": "nombre"}]}]}


def _informe(informes):
    return informes[0]["por_laboratorio"]["01-01-01"]


def test_la_omision_en_el_ultimo_intento_tiene_su_reintento():
    resultado, informes, contextos = _ejecutar_writer(_PLAN, [_SIN, _CON], max_intentos=1)
    assert len(contextos) == 2
    assert not contextos[0].get("omission_correction")
    assert "Power Automate" in contextos[1]["omission_correction"]
    assert resultado["quality_status"] == "passed"
    assert _informe(informes)["omission_retry"]["resolved"] is True


def test_si_vuelve_a_faltar_se_retiene_y_no_hay_un_segundo_reintento():
    resultado, informes, contextos = _ejecutar_writer(_PLAN, [_SIN, _SIN, _CON], max_intentos=1)
    assert len(contextos) == 2
    assert resultado["quality_status"] == "needs_review"
    assert _informe(informes)["omission_retry"]["resolved"] is False


def test_si_el_intento_extra_no_da_guia_queda_el_borrador_anterior():
    guias = []
    resultado, informes, contextos = _ejecutar_writer(_PLAN, [_SIN, ""], max_intentos=1, guias=guias)
    assert len(contextos) == 2
    assert resultado["quality_status"] == "needs_review"
    assert resultado["statusCode"] == 200
    assert "omission_retry" in _informe(informes)


def test_sin_interruptor_se_retiene_como_antes(monkeypatch):
    monkeypatch.setenv("LAB_OMISSION_RETRY", "0")
    resultado, _informes, contextos = _ejecutar_writer(_PLAN, [_SIN, _CON], max_intentos=1)
    assert len(contextos) == 1 and resultado["quality_status"] == "needs_review"


def test_una_guia_completa_no_gasta_reintentos():
    _resultado, informes, contextos = _ejecutar_writer(_PLAN, [_CON], max_intentos=3)
    assert len(contextos) == 1 and "omission_retry" not in _informe(informes)


def test_que_cuenta_como_omision_del_temario():
    modulo = _cargar_modulo("strands_lab_writer", _CARPETA_WRITER)
    alta = {"confianza": "alta"}
    si = [
        {**alta, "verificacion": "A2e", "detalle": "omision", "valor": "a"},
        {**alta, "verificacion": "A2e", "detalle": "reemplazo", "valor": "b"},
        {**alta, "verificacion": "B10", "tipo": "elemento_del_temario", "valor": "c"},
        {**alta, "verificacion": "A5", "valor": "d"},
        {**alta, "verificacion": "B3p", "valor": "Informe.docx"},
    ]
    no = [
        {**alta, "verificacion": "A2e", "detalle": "prohibicion", "valor": "e"},
        {**alta, "verificacion": "B10", "tipo": "prohibicion", "valor": "f"},
        {**alta, "verificacion": "B6", "valor": "g"},
        {**alta, "verificacion": "B3p", "valor": "Otro.docx"},
        {"confianza": "baja", "verificacion": "A5", "valor": "h"},
        None,
    ]
    assert modulo.omisiones_del_temario(si + no, "entrega informe.docx") == si
