"""Benchmark LPI-010 (informe 15/10, punto 9): ``benchmark_calidad.py``.

- La referencia versionada (``benchmarks/lpi010_reference.json``) es coherente: sus
  propios laboratorios caen dentro de sus bandas.
- Un laboratorio con la estructura de LPI-010 pasa; uno con secciones de menos, un
  hueco sin rellenar, una dependencia de un lab anterior o una salida de IA exigida
  al pie de la letra queda fuera de banda en esa métrica exacta.
- Falsos positivos que vimos en LPI-010: «todo» en español y los heredocs de bash
  (``<< 'EOF'``) no cuentan como marcadores.
- La CLI lee una carpeta local, imprime la tabla y sale con 1 si hay fallos.

    python test_benchmark_calidad.py
"""

import contextlib
import io
import json
import os
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)

import benchmark_calidad as bc  # noqa: E402


def _referencia():
    with open(bc.REFERENCIA_POR_DEFECTO, encoding="utf-8") as fh:
        return json.load(fh)


def _lab(numero=1, secciones=None, extra_pasos="", duracion=60):
    secciones = secciones if secciones is not None else bc.SECCIONES_DE_REFERENCIA
    cuerpo = []
    for s in secciones:
        cuerpo.append(f"## {s}\n")
        if s == "Metadatos":
            cuerpo.append(f"| Duración | {duracion} minutos |\n")
        elif s == "Instrucciones Paso a Paso":
            for i in range(1, 7):
                cuerpo.append(
                    f"### Paso {i}: Configurar el elemento {i}\n\n"
                    f"1. Ejecuta el comando para preparar todo el directorio del paso {i}:\n\n"
                    f"```bash\nmkdir -p ~/lab/paso{i} && ls -la ~/lab\n```\n\n"
                    f"**Salida esperada:** el directorio paso{i} aparece en la lista.\n\n"
                    f"2. Verifica que el directorio existe con `test -d ~/lab/paso{i}`.\n"
                    f"**Resultado esperado:** el comando termina sin error.\n\n"
                )
            cuerpo.append(extra_pasos)
        else:
            cuerpo.append(
                "Texto de la sección con explicación suficiente para el participante, "
                "con contexto, motivo y lo que se espera lograr en esta parte. " * 8 + "\n"
            )
    return "\n".join(cuerpo)


def test_la_referencia_es_coherente():
    ref = _referencia()
    assert ref["proyecto"] == "260302 LINUX-ESSENTIALS LPI-010"
    assert len(ref["laboratorios"]) == 3
    comparacion = bc.comparar(ref["laboratorios"], ref)
    assert comparacion["resumen"]["ok"], comparacion
    assert ref["umbrales"]["obligatorias"]["secciones"]["min"] == 1.0
    assert ref["umbrales"]["obligatorias"]["marcadores"]["max"] == 0
    assert ref["umbrales"]["obligatorias"]["dependencias"]["max"] == 0


def test_un_lab_con_la_estructura_de_lpi_pasa():
    metricas = bc.medir_proyecto({"lab-01-00-01-a.md": _lab()})
    m = metricas[0]
    assert m["secciones"] == 1.0 and m["marcadores"] == 0 and m["dependencias"] == 0, m
    assert m["verificaciones_por_paso"] >= 2, m
    comparacion = bc.comparar(metricas, _referencia())
    assert comparacion["resumen"]["ok"], comparacion["labs"]


def test_cada_defecto_cae_en_su_metrica():
    labs = {
        "lab-01-00-01-a.md": _lab(),
        "lab-02-00-01-b.md": _lab(secciones=bc.SECCIONES_DE_REFERENCIA[:-3]),
        "lab-03-00-01-c.md": _lab(extra_pasos="Abre la guía en [INSERTAR ENLACE] y continúa.\n"),
        "lab-04-00-01-d.md": _lab(extra_pasos=(
            "Usa el archivo de ventas que creaste en el laboratorio 1 para este paso.\n")),
    }
    comparacion = bc.comparar(bc.medir_proyecto(labs), _referencia())
    fuera = {l["lab_id"]: l["fuera_de_banda"] for l in comparacion["labs"]}
    assert fuera["01-00-01"] == []
    assert fuera["02-00-01"] == ["secciones"]
    assert fuera["03-00-01"] == ["marcadores"]
    assert fuera["04-00-01"] == ["dependencias"], comparacion["labs"][3]
    assert not comparacion["resumen"]["ok"]
    faltantes = comparacion["labs"][1]["secciones_faltantes"]
    assert faltantes == ["Limpieza", "Resumen", "Recursos Adicionales"]


def test_salidas_de_ia_solo_en_labs_asistidos():
    texto = "Copilot responderá exactamente: «El total es 4.500».\n"
    plan = {"lab_plans": [
        {"lab_id": "01-00-01", "title": "Resumir con Microsoft Copilot", "estimated_duration": 60,
         "tools_required": ["Microsoft 365 Copilot"]},
        {"lab_id": "02-00-01", "title": "Permisos en Linux", "estimated_duration": 60},
    ]}
    metricas = bc.medir_proyecto(
        {"lab-01-00-01-a.md": _lab(extra_pasos=texto), "lab-02-00-01-b.md": _lab(extra_pasos=texto)}, plan)
    assert metricas[0]["salidas_ia_exactas"] >= 1
    assert metricas[1]["salidas_ia_exactas"] == 0


def test_sin_falsos_marcadores():
    md = _lab(extra_pasos=(
        "Para limpiar TODO el caché y borrar todo:\n\n```bash\ncat >> ~/.bashrc << 'EOF'\n"
        "alias ll='ls -la'\nEOF\n```\n"))
    assert bc.medir_proyecto({"lab-01-00-01-a.md": md})[0]["marcadores"] == 0
    assert len(bc._MARCADOR_RE.findall("TODO: revisar {{nombre_usuario}} [Insertar URL]")) == 3


def test_cli_lee_carpeta_y_sale_con_1_si_hay_fallos():
    with tempfile.TemporaryDirectory() as carpeta:
        os.makedirs(os.path.join(carpeta, "labguide", "inputs", "01-00-01"))
        with open(os.path.join(carpeta, "labguide", "lab-01-00-01-a.md"), "w", encoding="utf-8") as fh:
            fh.write(_lab())
        salida = io.StringIO()
        with contextlib.redirect_stdout(salida):
            assert bc.main(["--dir", carpeta, "--json", os.path.join(carpeta, "r.json")]) == 0
        assert "1/1** laboratorios en banda" in salida.getvalue()
        with open(os.path.join(carpeta, "r.json"), encoding="utf-8") as fh:
            assert json.load(fh)["resumen"]["ok"]
        with open(os.path.join(carpeta, "labguide", "lab-02-00-01-b.md"), "w", encoding="utf-8") as fh:
            fh.write(_lab(secciones=["Metadatos"]))
        with contextlib.redirect_stdout(io.StringIO()):
            assert bc.main(["--dir", carpeta]) == 1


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
