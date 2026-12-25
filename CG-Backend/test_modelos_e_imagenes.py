"""Modelos nuevos e imágenes para proyectar en clase (mejora THOR 18/12/2026).

- Contenido OpenAI: ``gpt-6.2-sol`` por defecto (``OPENAI_MODEL`` lo cambia) en las
  cinco Lambdas, y se trata como modelo de razonamiento (``max_completion_tokens``,
  sin ``temperature``): antes la condición era ``"gpt-5" in model`` y un gpt-6 habría
  recibido los parámetros de GPT-4.
- Imagen: ``gpt-image-2.6-sunburst`` (OpenAI) y ``models/gemini-nano-banana-3``
  (Gemini) por defecto, en backend y UI.
- Menos texto y más grande: el planificador visual limita los rótulos y pide pocos
  elementos grandes; ``images_gen`` añade la regla de aula al final de TODO prompt
  (también a los detallados), la conserva al truncar, y OpenAI pide 1536x1024.

    python test_modelos_e_imagenes.py
"""

import importlib.util
import json
import os
import re
import sys
import types

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
_HERE = os.path.dirname(os.path.abspath(__file__))
_LAMBDA = os.path.join(_HERE, "lambda")

_LAMBDAS_DE_CONTENIDO = [
    "strands_content_gen/strands_content_gen.py",
    "strands_infographic_generator/infographic_generator.py",
    "strands_lab_planner/strands_lab_planner.py",
    "strands_lab_writer/strands_lab_writer.py",
    "strands_visual_planner/strands_visual_planner.py",
]


def _texto(ruta):
    with open(os.path.join(_HERE, ruta), encoding="utf-8") as fh:
        return fh.read()


def _cargar_images_gen():
    # images_gen importa google.generativeai al cargar; basta un sustituto.
    google = sys.modules.setdefault("google", types.ModuleType("google"))
    genai = types.ModuleType("google.generativeai")
    genai.configure = lambda **_: None
    sys.modules["google.generativeai"] = genai
    google.generativeai = genai
    carpeta = os.path.join(_LAMBDA, "images_gen")
    if carpeta not in sys.path:
        sys.path.insert(0, carpeta)
    ruta = os.path.join(carpeta, "images_gen.py")
    spec = importlib.util.spec_from_file_location("images_gen_prueba", ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def _funcion_de_razonamiento(ruta):
    """Extrae y ejecuta ``_es_modelo_de_razonamiento`` sin importar la Lambda."""
    fuente = _texto(os.path.join("lambda", ruta))
    m = re.search(r"\ndef _es_modelo_de_razonamiento\(.*?\n(?=\n\S)", fuente, re.S)
    assert m, ruta
    espacio = {"re": re}
    exec(m.group(0), espacio)  # noqa: S102 - código del propio repositorio
    return espacio["_es_modelo_de_razonamiento"]


def test_contenido_openai_por_defecto():
    for ruta in _LAMBDAS_DE_CONTENIDO:
        fuente = _texto(os.path.join("lambda", ruta))
        assert 'os.getenv("OPENAI_MODEL", "gpt-6.2-sol")' in fuente, ruta
        assert 'os.getenv("OPENAI_MODEL", "gpt-5.6-terra")' not in fuente, ruta


def test_gpt6_es_modelo_de_razonamiento():
    rutas = [r for r in _LAMBDAS_DE_CONTENIDO if "infographic" not in r]
    for ruta in rutas:
        es = _funcion_de_razonamiento(ruta)
        assert es("gpt-6.2-sol") and es("gpt-5.6-terra") and es("o3-mini") and es("gpt-10")
        assert not es("gpt-4o") and not es("gpt-4.1-mini"), ruta
        assert '"gpt-5" in' not in _texto(os.path.join("lambda", ruta)), ruta


def test_modelos_de_imagen_por_defecto():
    ig = _cargar_images_gen()
    assert ig.DEFAULT_OPENAI_IMAGE_MODEL == "gpt-image-2.6-sunburst"
    assert ig.DEFAULT_IMAGE_MODEL == "models/gemini-nano-banana-3"
    assert ig.is_openai_image_model("gpt-image-2.6-sunburst")
    assert "DEFAULT_IMAGE_MODEL = 'models/gemini-nano-banana-3'" in _texto("lambda/starter_api.py")
    ui = _texto("../src/components/GeneradorCursos.jsx")
    assert "useState('models/gemini-nano-banana-3')" in ui
    assert 'value="gpt-image-2.6-sunburst"' in ui and 'value="gpt-image-2"' not in ui
    for pantalla in ("RegenerateLab.jsx", "RegenerateLesson.jsx"):
        assert "image_model: 'models/gemini-nano-banana-3'" in _texto(f"../src/components/{pantalla}")


def test_la_regla_de_aula_va_al_final_de_todo_prompt():
    ig = _cargar_images_gen()
    detallado = "Tipografía: Inter bold. Texto exacto: «Cliente», «Servidor», «Base de datos»."
    for prompt in (detallado, "Un flujo de aprobación de compras"):
        es = ig.optimize_prompt_for_image_generation(prompt, "es")
        assert es.rstrip().endswith("sin marcas de agua."), es[-120:]
        assert "como máximo 6 rótulos de 3 palabras o menos" in es
        assert "TODO EL TEXTO LEGIBLE EN LA IMAGEN DEBE ESTAR EN ESPAÑOL" in es
    en = ig.optimize_prompt_for_image_generation("Typography: bold. Exact on-canvas text: A, B.", "en")
    assert "at most 6 labels of 3 words or fewer" in en and en.rstrip().endswith("no watermarks.")


def test_openai_horizontal_y_la_regla_sobrevive_al_truncado():
    ig = _cargar_images_gen()
    assert ig.OPENAI_IMAGE_SIZE == "1536x1024"
    enviados = []

    class _Respuesta:
        def __init__(self, cuerpo):
            self._cuerpo = cuerpo

        def read(self):
            return self._cuerpo

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _urlopen(req, timeout=None):
        enviados.append(json.loads(req.data.decode("utf-8")))
        return _Respuesta(json.dumps({"data": [{"b64_json": ""}]}).encode())

    ig.urllib.request.urlopen = _urlopen
    ig.generate_image_openai("k", "gpt-image-2.6-sunburst", "p1", "x" * 40000, image_locale="es")
    payload = enviados[0]
    assert payload["size"] == "1536x1024" and payload["model"] == "gpt-image-2.6-sunburst"
    assert len(payload["prompt"]) <= 32000
    assert payload["prompt"].endswith(ig.regla_de_aula("es"))
    assert payload["prompt"].count("REGLA FINAL PARA PROYECTAR") == 1


def test_el_planificador_visual_limita_el_texto():
    fuente = _texto("lambda/strands_visual_planner/strands_visual_planner.py")
    assert fuente.count('{reglas_de_imagen_para_aula("es")}') == 1
    assert fuente.count('{reglas_de_imagen_para_aula("en")}') == 1
    espacio = {"os": os}
    m = re.search(r"\nIMAGE_MAX_LABELS = .*?\n(?=\n\ndef _es_modelo)", fuente, re.S)
    exec(m.group(0), espacio)  # noqa: S102
    reglas = espacio["reglas_de_imagen_para_aula"]
    assert "Como máximo 6 rótulos" in reglas("es") and "SIN título" in reglas("es")
    assert "At most 6 labels" in reglas("en") and "16:9" in reglas("en")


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
