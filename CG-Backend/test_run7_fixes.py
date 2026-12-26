"""Fixes after the seventh THOR run and the Docker desde cero course (23/12/2026).

1. Glossary: one entry per term and per meaning. «volumen» and «Volúmenes» are
   one term (the key is the singular). Two entries with the same first sentence
   keep the term that sentence defines («Docker es…» keeps «Docker», not
   «Introducción a la Contenerización»). A heading-like term whose sentence
   defines another entry's term is dropped.
2. Neutral phrase: in a step heading or bold label it is short, and it merges
   with a parenthesis that follows («Ideas (por confirmar; 2 min):»). A code
   span holding only the blank becomes prose; a blank inside larger code becomes
   a placeholder (POR_CONFIRMAR), never a sentence.
3. Benchmark: Go templates such as {{.Id}} inside code are not unfilled blanks.

    python test_run7_fixes.py
"""

import filecmp
import importlib.util
import os
import sys

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
_HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.join(_HERE, "lambda"), _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import benchmark_calidad as bc  # noqa: E402
import template_tokens as tt  # noqa: E402


def _cargar_book_builder():
    ruta = os.path.join(_HERE, "lambda", "book_builder.py")
    spec = importlib.util.spec_from_file_location("book_builder_run7", ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


bb = _cargar_book_builder()


# --- 1. Glossary overlaps -----------------------------------------------------------

_DEF_DOCKER = "Docker es un conjunto de herramientas para construir y ejecutar aplicaciones en contenedores."
_DEF_VOLUMEN = "Un volumen es un recurso de almacenamiento administrado por Docker que se monta en el contenedor."
_DEF_VOLUMENES = "Los volúmenes permiten separar el ciclo de vida de los datos del ciclo de vida del proceso."
_DEF_IMAGEN = "Una imagen es la plantilla a partir de la cual Docker crea contenedores. Se construye con docker build."


def _e(term, definition):
    return {"term": term, "definition": definition, "fuente": "temario"}


def test_singular_y_plural_son_un_termino():
    assert bb._clave_de_termino("Volúmenes") == bb._clave_de_termino("volumen")
    assert bb._clave_de_termino("Imágenes") == bb._clave_de_termino("imagen")
    # Acronyms keep their «s».
    assert bb._clave_de_termino("HTTPS") != bb._clave_de_termino("HTTP")


def test_sujeto_de_la_definicion():
    assert bb._sujeto_de_definicion(_DEF_VOLUMEN) == "volumen"
    assert bb._sujeto_de_definicion(_DEF_DOCKER) == "docker"
    assert bb._sujeto_de_definicion("Permite separar los datos.") == ""


def test_misma_frase_conserva_el_termino_definido():
    salida = bb._depurar_glosario([
        _e("Introducción a la Contenerización", _DEF_DOCKER),
        _e("Docker", _DEF_DOCKER),
        _e("Construcción de Imágenes con Dockerfile", _DEF_IMAGEN),
        _e("Imágenes", "Una imagen es la plantilla a partir de la cual Docker crea contenedores."),
    ])
    assert [e["term"] for e in salida] == ["Docker", "Imágenes"], salida


def test_misma_frase_sin_sujeto_conserva_el_termino_corto():
    definicion = "Permite separar el ciclo de vida de los datos del proceso."
    salida = bb._depurar_glosario([_e("Persistencia de datos", definicion), _e("Persistencia", definicion)])
    assert [e["term"] for e in salida] == ["Persistencia"]


def test_titulo_que_define_otro_termino_se_descarta():
    salida = bb._depurar_glosario([
        _e("Almacenamiento y Redes", _DEF_VOLUMEN),
        _e("Volúmenes", _DEF_VOLUMENES),
    ])
    assert [e["term"] for e in salida] == ["Volúmenes"], salida


def test_terminos_distintos_se_conservan():
    salida = bb._depurar_glosario([_e("Docker", _DEF_DOCKER), _e("Volúmenes", _DEF_VOLUMENES)])
    assert len(salida) == 2


def test_extract_glossary_sin_solapes_de_plural():
    contenido = (
        "## Volúmenes\n\n"
        f"- **volumen**: {_DEF_VOLUMEN}\n"
        f"- **Volúmenes**: {_DEF_VOLUMENES}\n"
        f"- **Docker**: {_DEF_DOCKER}\n"
    )
    modulos = [(1, {"lessons": [{"title": "Persistencia", "content": contenido}]})]
    antes = os.environ.get("GLOSSARY_TERMS_FROM")
    os.environ["GLOSSARY_TERMS_FROM"] = "lessons"
    try:
        entradas = bb.extract_glossary_entries(modulos, True, 20, None)
    finally:
        if antes is None:
            os.environ.pop("GLOSSARY_TERMS_FROM", None)
        else:
            os.environ["GLOSSARY_TERMS_FROM"] = antes
    claves = [bb._clave_de_termino(e["term"]) for e in entradas]
    assert claves.count("volumen") == 1, entradas
    assert "docker" in claves


# --- 2. Neutral phrase in headings and code ------------------------------------------

_CAT = {"idioma_neutro": "es"}


def _r(texto, catalogo=_CAT):
    return tt.reemplazar_texto(texto, catalogo)[0]


def test_etiqueta_de_paso_corta_y_sin_parentesis_dobles():
    assert _r("1. **Ideas [POR CONFIRMAR] (2 min):** Envíe:") == "1. **Ideas (por confirmar; 2 min):** Envíe:"
    assert _r("2. **Prompt Coach [POR CONFIRMAR] (2 min):** Muestre") == (
        "2. **Prompt Coach (por confirmar; 2 min):** Muestre"
    )


def test_encabezado_markdown():
    assert _r("## Paso 2: [POR CONFIRMAR]") == "## Paso 2: Por confirmar"
    assert _r("### Abra el panel [POR CONFIRMAR]") == "### Abra el panel (por confirmar)"


def test_prosa_conserva_la_frase_completa():
    assert _r("El dato queda [POR CONFIRMAR].") == "El dato queda (por confirmar con el instructor)."
    assert _r("Ideas [POR CONFIRMAR] (2 min) en prosa.") == "Ideas (por confirmar con el instructor; 2 min) en prosa."


def test_span_de_codigo_solo_con_el_hueco_pasa_a_prosa():
    salida = _r("| Docker | versiones exactas `[POR CONFIRMAR]`. |")
    assert salida == "| Docker | versiones exactas (por confirmar con el instructor). |", salida
    assert "`" not in _r("curl 8.14.1; Bash `[POR CONFIRMAR]`. Ambos")


def test_hueco_dentro_de_codigo_es_un_marcador():
    assert _r("Ejecute `docker run [POR CONFIRMAR] -d` ahora.") == "Ejecute `docker run POR_CONFIRMAR -d` ahora."
    bloque = _r("```bash\ndocker pull [POR CONFIRMAR]\n```\nDespués [POR CONFIRMAR].")
    assert bloque == "```bash\ndocker pull POR_CONFIRMAR\n```\nDespués (por confirmar con el instructor).", bloque


def test_codigo_y_enlaces_sin_huecos_no_cambian():
    texto = "Use [Docker](https://docs.docker.com) y `docker ps --format '{{.Id}}'`.\n```\nls [a-z]*\n```"
    assert _r(texto) == texto


def test_ingles_y_recuento():
    nuevo, informe = tt.sanear_markdown("Bash `[POR CONFIRMAR]`.\n```\nx [POR CONFIRMAR]\n```", {"language": "en"})
    assert nuevo == "Bash (to be confirmed with the instructor).\n```\nx TO_BE_CONFIRMED\n```", nuevo
    assert informe["neutralized"] == 2


def test_modo_bilingue_sin_cambios():
    antes = os.environ.get("LAB_NEUTRAL_BILINGUAL")
    os.environ["LAB_NEUTRAL_BILINGUAL"] = "1"
    try:
        assert _r("Ejecute `docker run [POR CONFIRMAR]`.") == f"Ejecute `docker run {tt.NEUTRO}`."
    finally:
        if antes is None:
            os.environ.pop("LAB_NEUTRAL_BILINGUAL", None)
        else:
            os.environ["LAB_NEUTRAL_BILINGUAL"] = antes


def test_copias_de_template_tokens_identicas():
    base = os.path.join(_HERE, "lambda", "template_tokens.py")
    for carpeta in ("setup_guide_builder", "strands_lab_planner", "strands_lab_writer"):
        copia = os.path.join(_HERE, "lambda", carpeta, "template_tokens.py")
        assert filecmp.cmp(base, copia, shallow=False), carpeta


# --- 3. Benchmark markers outside code -----------------------------------------------

def test_plantillas_go_en_codigo_no_son_marcadores():
    md = (
        "Liste los contenedores:\n\n```bash\ndocker ps --format '{{.ID}} {{.Names}}'\n"
        "docker inspect -f '{{.State.Status}}' web\n# TODO: no es un hueco\n```\n\n"
        "Y en línea: `docker images --format '{{.Repository}}'`.\n"
    )
    assert bc.contar_marcadores(md) == 0


def test_marcadores_en_prosa_y_huecos_en_codigo_siguen_contando():
    md = (
        "Revise {{nombre_usuario}} y TODO: completar.\n\n"
        "```bash\nexport CLAVE=[INSERTAR CLAVE]\n```\n"
        "Abra `[ENLACE OFICIAL]`.\n"
    )
    assert bc.contar_marcadores(md) == 4, bc.contar_marcadores(md)


def test_metricas_usan_el_recuento_sin_codigo():
    md = "## Pasos\n\n```bash\ndocker ps --format '{{.Id}}'\n```\n"
    assert bc.metricas_de_laboratorio(md, "01-00-01", 0, ["01-00-01"])["marcadores"] == 0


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
