"""B11: la salida de un asistente de IA se valida con criterios (informe 15/10, punto 5).

Los laboratorios de Copilot mostraban «la respuesta exacta» que el alumno debía
obtener, y nunca coincidía. Ahora:

- regla 10 del writer («SALIDAS DE IA POR CRITERIOS»);
- ``salidas_exactas_de_ia`` (B11): alta si se exige texto exacto/idéntico/palabra
  por palabra, baja si «Salida esperada:» va seguida de un bloque sin marcarlo
  como orientativo. Solo en laboratorios con asistente;
- reintento del writer (``LAB_RETRY_AI_CRITERIA``) y aviso ``ai_exact_output`` en
  content_validator.

    python test_criterios_salida_ia.py
"""

import os
import sys

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.join(_HERE, "lambda", "strands_lab_writer"))

from referent_check import auditar_laboratorio, mensaje_de_correccion, salidas_exactas_de_ia  # noqa: E402
from test_referent_check import _LAB_PLAN, _ejecutar_writer, _cargar_modulo  # noqa: E402
import test_content_validator as tcv  # noqa: E402

_EXACTO = """# Lab 01-01-01: Resumir con Copilot

### Paso 1: Resumen
Escribe en Copilot:
```prompt
Resume datos_ventas.xlsx en tres viñetas.
```
Copilot responderá exactamente lo siguiente:
```text
- Ventas +12 %
```
La respuesta debe ser idéntica a la de la guía.
"""

_POR_CRITERIOS = """# Lab 01-01-01: Resumir con Copilot

### Paso 1: Resumen
Escribe en Copilot:
```prompt
Resume datos_ventas.xlsx en tres viñetas.
```
**Criterios de validación:** la respuesta tiene tres viñetas, cita cifras de
datos_ventas.xlsx y no incluye datos que no estén en el archivo. La respuesta no
será idéntica en cada ejecución.

Ejemplo orientativo (la respuesta variará):
```text
- Ventas +12 %
```
"""


def test_detecta_la_salida_exacta_de_alta():
    hallazgos = salidas_exactas_de_ia(_EXACTO)
    altas = [h for h in hallazgos if h["confianza"] == "alta"]
    assert len(altas) == 2, hallazgos
    assert any("responderá exactamente" in h["valor"] for h in altas)
    assert any("idéntica" in h["valor"] for h in altas)


def test_no_marca_criterios_ni_negaciones_ni_ejemplos_orientativos():
    assert salidas_exactas_de_ia(_POR_CRITERIOS) == []


def test_salida_esperada_con_bloque_es_de_baja():
    md = "### Paso 1\nSalida esperada:\n```text\n- Ventas +12 %\n```\n"
    assert salidas_exactas_de_ia(md) == [
        {"valor": "Salida esperada:", "inicio": 0, "confianza": "baja"}
    ]


def test_exacto_del_prompt_no_es_salida_exacta():
    """Rerun 23/12: «Preparar la respuesta de Investigador con el prompt exacto»
    retuvo un laboratorio correcto; lo exacto es la entrada, no la salida."""
    for frase in (
        "- Preparar la respuesta de Investigador con el prompt exacto y una referencia revisada.\n",
        "Proyecte el resultado obtenido con la instrucción exacta del paso 2.\n",
        "Keep a backup of the response to the exact prompt.\n",
    ):
        assert salidas_exactas_de_ia(frase) == [], frase
    # La salida sigue siendo exacta aunque luego aparezca un prompt.
    altas = salidas_exactas_de_ia("La respuesta debe ser exacta a la del prompt de la guía.\n")
    assert [h["confianza"] for h in altas] == ["alta"]
    os.environ["B11_EXACT_INPUT_OK"] = "0"
    try:
        assert salidas_exactas_de_ia("Preparar la respuesta de Investigador con el prompt exacto.\n")
    finally:
        del os.environ["B11_EXACT_INPUT_OK"]


def test_solo_audita_laboratorios_con_asistente():
    shell = "### Paso 1\nLa salida debe ser exactamente `3`.\n```bash\nwc -l f\n```\n"
    assert not [
        v for v in auditar_laboratorio(shell, fuentes="f")["violaciones"]
        if v["verificacion"] == "B11"
    ]
    informe = auditar_laboratorio(_EXACTO, fuentes="datos_ventas.xlsx", asistido=True)
    b11 = [v for v in informe["violaciones"] if v["verificacion"] == "B11"]
    assert b11 and all(v["tipo"] == "salida_ia" for v in b11), b11
    mensaje = mensaje_de_correccion(b11, "lab")
    assert "criterios" in mensaje and "Ejemplo orientativo" in mensaje, mensaje


def test_el_writer_reintenta_hasta_validar_por_criterios():
    plan = {"lab_plans": [{**_LAB_PLAN, "lab_title": "Resumir con Copilot", "key_technologies": ["Copilot"]}]}
    resultado, informes, contextos = _ejecutar_writer(
        plan, [_EXACTO, _POR_CRITERIOS], max_intentos=3,
    )
    assert resultado["statusCode"] == 200, resultado
    assert len(contextos) == 2, "B11 de alta debe reintentar"
    assert "Ejemplo orientativo" in (contextos[1].get("referential_correction") or "")


def test_el_interruptor_deja_b11_en_solo_informe():
    os.environ["LAB_RETRY_AI_CRITERIA"] = "0"
    try:
        plan = {"lab_plans": [{**_LAB_PLAN, "lab_title": "Resumir con Copilot", "key_technologies": ["Copilot"]}]}
        _, _, contextos = _ejecutar_writer(plan, [_EXACTO, _POR_CRITERIOS], max_intentos=3)
        assert len(contextos) == 1
    finally:
        os.environ.pop("LAB_RETRY_AI_CRITERIA", None)


def test_la_regla_10_esta_en_las_dos_copias_del_prompt():
    modulo = _cargar_modulo("strands_lab_writer", os.path.join("lambda", "strands_lab_writer"))
    assert "SALIDAS DE IA POR CRITERIOS" in modulo.THOR_QUALITY_RULES
    with open(modulo.__file__, encoding="utf-8") as f:
        assert f.read().count("10. SALIDAS DE IA POR CRITERIOS") == 2


def test_content_validator_avisa_de_la_salida_exacta():
    informe = tcv.cv.ContentValidator().validate_lab(tcv._LAB_COMPLETO + "\n" + _EXACTO)
    assert "ai_exact_output" in tcv._reglas(informe, tcv.cv.ValidationSeverity.WARNING)
    limpio = tcv.cv.ContentValidator().validate_lab(tcv._LAB_COMPLETO + "\n" + _POR_CRITERIOS)
    assert "ai_exact_output" not in tcv._reglas(limpio, tcv.cv.ValidationSeverity.WARNING)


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
