"""2027 round: the report's open items after the ninth run (25/12/2026).

1. Blank count: the deck pipeline no longer overwrites the course's quality
   report, and the lab writer's per-batch counts reach it.
2. A2e: names do not depend on how the outline wraps; titles, licence tiers
   and «X y Y» lists are not taken as scenario names.
3. Demo slides show their duration once; notes have no double period.
4. Fictitious data: the appendix becomes downloadable files (.xlsx, .csv,
   text) linked from the guide; empty appendix subheadings are dropped with
   a warning.

    python test_2027_open_items.py
"""

import importlib.util
import io
import json
import os
import sys
import zipfile

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
if not os.environ.get("AWS_PROFILE"):
    os.environ.pop("AWS_PROFILE", None)
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
_HERE = os.path.dirname(os.path.abspath(__file__))
_LAMBDA = os.path.join(_HERE, "lambda")


def _cargar(relativa, nombre):
    ruta = os.path.join(_LAMBDA, relativa)
    carpeta = os.path.dirname(ruta)
    if carpeta not in sys.path:
        sys.path.insert(0, carpeta)
    spec = importlib.util.spec_from_file_location(nombre, ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


qr = _cargar("strands_notification/quality_report.py", "qr_2027")
noti = _cargar("strands_notification/strands_notification.py", "noti_2027")
rc = _cargar("strands_lab_writer/referent_check.py", "rc_2027")
polish = _cargar("strands_lab_writer/lab_polish.py", "polish_2027")
hfg = _cargar("strands_infographic_generator/html_first_generator.py", "hfg_2027")
datos = _cargar("datos_ficticios.py", "datos_2027")
publicar = _cargar("publish_to_github.py", "publicar_2027")


# --- 1. Blank count -------------------------------------------------------------

def test_el_informe_suma_los_tokens_de_cada_lote_de_laboratorios():
    evento = {
        "input": {
            "project_folder": "C1",
            "lab_template_token_counts": [
                {"filled": 0, "neutralized": 2},
                {"filled": 1, "neutralized": 7},
                {"filled": 0, "neutralized": 3},
            ],
            "setup_guide_result": {"Payload": {"template_token_counts": {"filled": 21, "neutralized": 5}}},
        }
    }
    assert qr._tokens_del_evento(evento["input"])["neutralized"] == 17
    assert qr._tokens_del_evento(evento["input"])["filled"] == 22


def test_las_dos_copias_del_informe_son_iguales():
    with open(os.path.join(_LAMBDA, "quality_report.py"), encoding="utf-8") as a, \
            open(os.path.join(_LAMBDA, "strands_notification", "quality_report.py"), encoding="utf-8") as b:
        assert a.read() == b.read()


def test_el_flujo_de_presentaciones_escribe_su_propio_informe():
    presentacion = {"project_folder": "C1", "course_bucket": "b", "ppt_batch_results": [],
                    "ppt_merger_result": {}, "total_batches": 1}
    curso = {"project_folder": "C1", "book_result": {}, "lab_guide_result": {}, "setup_guide_result": {}}
    assert noti.es_evento_de_presentacion(presentacion)
    assert noti.clave_del_informe("C1", presentacion) == "C1/validation/ppt-quality-report.json"
    assert not noti.es_evento_de_presentacion(curso)
    assert noti.clave_del_informe("C1", curso) == "C1/validation/quality-report.json"
    # A course event that somehow carries deck keys is still the course.
    assert not noti.es_evento_de_presentacion({**curso, "ppt_merger_result": {}})


def test_la_maquina_de_estados_lleva_los_tokens_de_los_laboratorios():
    with open(os.path.join(_HERE, "current_state_machine.json"), encoding="utf-8") as f:
        definicion = json.load(f)
    texto = json.dumps(definicion)
    assert texto.count('"template_token_counts.$": "$.lab_result.Payload.template_token_counts"') == 2
    assert texto.count('"lab_template_token_counts.$": "$.all_lab_batches_results[*].template_token_counts"') == 2


def test_el_escritor_devuelve_los_tokens_junto_a_models_used():
    with open(os.path.join(_LAMBDA, "strands_lab_writer", "strands_lab_writer.py"), encoding="utf-8") as f:
        codigo = f.read()
    # LabBatchComplete reads both fields from the same response.
    assert "'models_used': models_used,\n            'template_token_counts': cuentas_tokens," in codigo


# --- 2. A2e -----------------------------------------------------------------------

_TEMARIO_CORTO = """course:
  title: Aprovecha Microsoft 365 Copilot para aumentar tu productividad
  description: Dirigido a personas con licenciamiento Microsoft 365 Copilot Básico o Premium que trabajan en Generadora Metropolitana.
  modules:
  - title: Almacenamiento y Redes
    lessons:
    - title: Casos de uso de los agentes Analista, Investigador, Ideas y Prompt Coach para distintas áreas de negocio.
      description: Se usa Agent Builder y Copilot Chat con Excel y Teams.
"""


def _plegar(texto, ancho):
    """Wrap long values the way a YAML dump does, keeping indentation."""
    salida = []
    for linea in texto.splitlines():
        sangria = len(linea) - len(linea.lstrip())
        palabras = linea.split(" ")
        actual = ""
        primera = True
        for palabra in palabras:
            candidato = (actual + " " + palabra) if actual else palabra
            if len(candidato) > ancho and actual.strip():
                salida.append(actual)
                actual = " " * (sangria + 2) + palabra if primera or True else palabra
                primera = False
            else:
                actual = candidato
        salida.append(actual)
    return "\n".join(salida)


def _nombres(texto):
    return sorted(e["nombre"] for e in rc.extraer_anclajes(texto)["entidades"])


def test_los_nombres_no_dependen_del_ancho_de_linea():
    resultados = {tuple(_nombres(_plegar(_TEMARIO_CORTO, ancho))) for ancho in (40, 55, 70, 90, 400)}
    assert len(resultados) == 1, resultados


def test_titulos_niveles_y_listas_no_son_nombres():
    nombres = _nombres(_TEMARIO_CORTO)
    for falso in ("Aprovecha Microsoft", "Almacenamiento y Redes", "Copilot Básico",
                  "Básico y Premium", "Ideas y Prompt Coach", "Ideas y Prompt"):
        assert falso not in nombres, (falso, nombres)
    for real in ("Generadora Metropolitana", "Agent Builder", "Copilot Chat"):
        assert real in nombres, (real, nombres)


def test_los_interruptores_devuelven_el_comportamiento_anterior():
    os.environ["A2E_TITLE_NAMES"] = "1"
    try:
        assert "Aprovecha Microsoft" in _nombres(_TEMARIO_CORTO)
    finally:
        del os.environ["A2E_TITLE_NAMES"]
    assert rc._sin_nivel_de_licencia("Copilot Básico") == "Copilot"
    assert rc._sin_nivel_de_licencia("Generadora Premium") == "Generadora Premium"  # not a product
    assert rc._partes_de_lista("Ideas y Prompt Coach") == ["Prompt Coach"]
    assert rc._partes_de_lista("Agent Builder y Copilot Chat") == ["Agent Builder", "Copilot Chat"]


def test_las_dos_copias_de_referent_check_son_iguales():
    with open(os.path.join(_LAMBDA, "strands_lab_writer", "referent_check.py"), encoding="utf-8") as a, \
            open(os.path.join(_LAMBDA, "strands_lab_planner", "referent_check.py"), encoding="utf-8") as b:
        assert a.read() == b.read()


_TEMARIO_PROHIBE = """course:
  description: Optimiza actividades de Generadora Metropolitana con Copilot Chat. No usar Power Automate
    en este curso.
"""


def test_no_usar_en_este_curso_es_una_prohibicion():
    prohibiciones = [p["texto"] for p in rc.extraer_anclajes(_TEMARIO_PROHIBE)["prohibiciones"]]
    assert prohibiciones == ["Power Automate"], prohibiciones
    usa = "# Lab\n\nEn Generadora Metropolitana, abre Power Automate y crea un flujo con Copilot Chat.\n"
    hallazgos = rc.auditar_anclajes(_TEMARIO_PROHIBE, usa, "Copilot Chat")
    assert [h["detalle"] for h in hallazgos] == ["prohibicion"], hallazgos
    assert "Do not use" not in str(rc.extraer_anclajes("course:\n  description: Do not use Power Automate in this course.\n"))
    assert [p["texto"] for p in rc.extraer_anclajes(
        "course:\n  description: Do not use Power Automate in this course.\n")["prohibiciones"]] == ["Power Automate"]


def test_una_herramienta_prohibida_no_se_exige_ni_se_da_por_sustituida():
    """Run 10 held lab 3 for «Power Automate … lo sustituye por Ideas»."""
    guia = ("# Demo\n\nEn Generadora Metropolitana, el agente Ideas propone tres temas "
            "y Prompt Coach mejora la instrucción con Copilot Chat.\n")
    assert rc.auditar_anclajes(_TEMARIO_PROHIBE, guia, "Copilot Chat") == []
    os.environ["A2E_PROHIBITED_REQUIRED"] = "1"
    try:
        # Old behaviour: the forbidden tool is still asked for.
        assert any("Power Automate" in h["valor"] and h.get("detalle") != "prohibicion"
                   for h in rc.auditar_anclajes(_TEMARIO_PROHIBE, guia, "Copilot Chat"))
    finally:
        del os.environ["A2E_PROHIBITED_REQUIRED"]


def test_una_mencion_condicional_al_lab_anterior_no_es_dependencia():
    orden = ["01-00-01", "02-00-01"]
    condicional = ("## Paso 1\n\n**Salida esperada:** Los contenedores de NGINX de la práctica anterior, "
                   "si los hay, figuran como `Exited`.\n")
    real = "## Paso 1\n\nUsa el archivo creado en la práctica anterior para construir la imagen.\n"
    assert [r["confianza"] for r in rc.referencias_a_labs_anteriores(condicional, 1, orden)] == ["baja"]
    assert "alta" in [r["confianza"] for r in rc.referencias_a_labs_anteriores(real, 1, orden)]


def test_el_corchete_del_planificador_para_la_version_se_neutraliza():
    """Run 11: «[VERSIÓN NO PUBLICADA PARA FIJACIÓN POR EL CLIENTE]» reached two labs."""
    sys.path.insert(0, os.path.join(_LAMBDA, "strands_lab_writer"))
    import template_tokens as tt
    assert tt.es_token_de_plantilla("VERSIÓN NO PUBLICADA PARA FIJACIÓN POR EL CLIENTE")
    assert not tt.es_token_de_plantilla("LAB 01-00-02")
    md = ("## Entorno\n\n| Tecnología | Versión |\n|---|---|\n"
          "| Copilot Chat | Servicio web administrado; [VERSIÓN NO PUBLICADA PARA FIJACIÓN POR EL CLIENTE] |\n")
    limpio, _resumen = tt.sanear_markdown(md)
    assert "NO PUBLICADA" not in limpio and "[" not in limpio, limpio
    copias = [open(os.path.join(_LAMBDA, d, "template_tokens.py"), encoding="utf-8").read()
              for d in ("", "setup_guide_builder", "strands_lab_planner", "strands_lab_writer")]
    assert len(set(copias)) == 1


def test_una_etiqueta_en_negrita_declara_un_archivo_de_datos():
    import datos_ficticios as df
    md = ("# Lab\n\n### Anexo (datos ficticios)\n\n**Nota del Día 1:** Plan: 120 MWh.\n\n"
          "**Libro `Generacion_demo.xlsx`:**\n\n| Día | Plan (MWh) |\n|---|---:|\n| Día 1 | 120 |\n\n"
          "## Instrucciones\n")
    archivos = df.extraer_archivos(md)
    assert [a["nombre"] for a in archivos] == ["Generacion_demo.xlsx"]
    assert "Descargar: [Generacion_demo.xlsx](datos/Generacion_demo.xlsx)" in df.enlazar_descargas(md, archivos, "datos")
    os.environ["LAB_DATA_BOLD_LABELS"] = "0"
    try:
        assert df.extraer_archivos(md) == []
    finally:
        del os.environ["LAB_DATA_BOLD_LABELS"]


# --- 3. Demo duration once -------------------------------------------------------

_DEMO = """## Objetivos

- Identificar los elementos del agente.

## Conceptos demostrados

- **Duración estimada: 2 minutos.** El instructor presenta **Apoyo para entregas de turno**.
- Su propósito es responder preguntas sobre el turno.

**Duración estimada:** 2 minutos.
"""


def test_la_demo_muestra_la_duracion_una_vez():
    leccion = {"title": "1.6: Demo: Agent Builder.", "content": _DEMO, "module_number": 1}
    s = hfg.create_demo_slides_from_content(leccion, True, 1)[0]
    texto = json.dumps(s["content_blocks"], ensure_ascii=False)
    assert texto.count("2 minutos") == 1, texto
    assert "El instructor presenta **Apoyo para entregas de turno**." in texto
    assert ".." not in s["notes"]


def test_la_frase_de_duracion_solo_se_quita_al_principio():
    assert hfg._sin_frase_de_duracion("Tiempo estimado: 3 minutos") == ""
    assert hfg._sin_frase_de_duracion("El paso dura: 2 min") == "El paso dura: 2 min"
    os.environ["DEMO_DURATION_ONCE"] = "0"
    try:
        assert hfg._sin_frase_de_duracion("Duración: 4 min. Sigue") == "Duración: 4 min. Sigue"
    finally:
        del os.environ["DEMO_DURATION_ONCE"]


# --- 4. Fictitious data files -----------------------------------------------------

_LAB = """# Práctica 1

## Objetivo

Comparar respuestas.

### Anexo (datos ficticios)

Todo el material es ficticio.

#### Libro «Cierre semanal de muestra.xlsx» — tabla «GeneracionSemanal»

| Día | Generación (MWh) |
|---|---:|
| lunes | 120 |
| martes | 110,5 |

#### Archivo «avisos.csv»

| Turno | Aviso |
|---|---|
| noche | **Revisar** |

#### Nota «instrucciones.txt»

```text
Lea el cierre y redacte dos frases.
```

#### Ficha para el agente — Cierre semanal

#### Hilo de Outlook

**Operaciones:** «Se revisó el registro».

## Instrucciones Paso a Paso

### Paso 1: Abrir «otro.xlsx»
"""


def test_el_anexo_se_convierte_en_archivos():
    archivos = {a["nombre"]: a["contenido"] for a in datos.extraer_archivos(_LAB)}
    assert sorted(archivos) == ["Cierre semanal de muestra.xlsx", "avisos.csv", "instrucciones.txt"]
    libro = zipfile.ZipFile(io.BytesIO(archivos["Cierre semanal de muestra.xlsx"]))
    assert 'name="GeneracionSemanal"' in libro.read("xl/workbook.xml").decode("utf-8")
    hoja = libro.read("xl/worksheets/sheet1.xml").decode("utf-8")
    assert "<v>120</v>" in hoja and "<v>110.5</v>" in hoja and "Generación (MWh)" in hoja
    assert archivos["avisos.csv"].decode("utf-8-sig") == "Turno,Aviso\nnoche,Revisar\n"
    assert archivos["instrucciones.txt"] == "Lea el cierre y redacte dos frases.\n".encode("utf-8")


def test_el_libro_se_abre_con_openpyxl():
    try:
        import openpyxl
    except ImportError:
        return
    contenido = datos.extraer_archivos(_LAB)[0]["contenido"]
    libro = openpyxl.load_workbook(io.BytesIO(contenido))
    filas = [[c.value for c in fila] for fila in libro.active.iter_rows()]
    assert libro.sheetnames == ["GeneracionSemanal"]
    assert filas == [["Día", "Generación (MWh)"], ["lunes", 120], ["martes", 110.5]]


def test_la_guia_enlaza_cada_archivo():
    archivos = datos.extraer_archivos(_LAB)
    guia = datos.enlazar_descargas(_LAB, archivos, "datos")
    assert "Descargar: [Cierre semanal de muestra.xlsx](datos/Cierre%20semanal%20de%20muestra.xlsx)" in guia
    assert guia.count("Descargar:") == 3
    assert datos.enlazar_descargas(guia, archivos, "datos") == guia  # idempotent


def test_sin_anexo_o_apagado_no_hay_archivos():
    assert datos.extraer_archivos("# Lab\n\n### Paso 1: Abrir «otro.xlsx»\n") == []
    os.environ["LAB_DATA_FILES"] = "0"
    try:
        assert datos.extraer_archivos(_LAB) == []
    finally:
        del os.environ["LAB_DATA_FILES"]


def test_el_publicador_renombra_un_archivo_repetido_con_otro_contenido():
    capitulo = {}
    guia1 = publicar.attach_lab_data_files(_LAB, {"lesson": 0, "lab": 1}, capitulo)
    otro = _LAB.replace("| lunes | 120 |", "| lunes | 99 |")
    guia2 = publicar.attach_lab_data_files(otro, {"lesson": 0, "lab": 2}, capitulo)
    assert "Cierre semanal de muestra.xlsx" in capitulo
    assert "Cierre semanal de muestra (00-02).xlsx" in capitulo
    assert "datos/Cierre%20semanal%20de%20muestra%20%2800-02%29.xlsx" in guia2
    assert "Descargar:" in guia1
    # The same file in two labs is published once.
    capitulo2 = {}
    publicar.attach_lab_data_files(_LAB, {"lesson": 0, "lab": 1}, capitulo2)
    publicar.attach_lab_data_files(_LAB, {"lesson": 0, "lab": 3}, capitulo2)
    assert sorted(capitulo2) == ["Cierre semanal de muestra.xlsx", "avisos.csv", "instrucciones.txt"]


def test_los_subtitulos_vacios_del_anexo_se_quitan():
    texto, cambios = polish.quitar_subtitulos_vacios_del_anexo(_LAB)
    assert cambios == 1
    assert "#### Ficha para el agente" not in texto
    assert "#### Hilo de Outlook" in texto and "#### Libro «Cierre semanal" in texto
    # Headings outside an annex are never touched.
    sin_anexo = "# Lab\n\n## Objetivo\n\n## Paso 1\n\nTexto.\n"
    assert polish.quitar_subtitulos_vacios_del_anexo(sin_anexo) == (sin_anexo, 0)


def test_un_anexo_que_solo_tenia_titulos_vacios_desaparece():
    md = "# Lab\n\n### Anexo (datos ficticios)\n\n#### Ficha\n\n#### Hilo\n\n## Instrucciones\n\nTexto.\n"
    texto, cambios = polish.quitar_subtitulos_vacios_del_anexo(md)
    texto, anexos = polish.quitar_anexo_vacio(texto)
    assert cambios == 2 and anexos == 1
    assert "Anexo" not in texto and "## Instrucciones" in texto


def test_el_escritor_avisa_cuando_quita_material_vacio():
    with open(os.path.join(_LAMBDA, "strands_lab_writer", "strands_lab_writer.py"), encoding="utf-8") as f:
        codigo = f.read()
    i = codigo.index("quitar_subtitulos_vacios_del_anexo(saneado)")
    assert '"verificacion": "anexo"' in codigo[i:i + 900]
    assert codigo.index("quitar_subtitulos_vacios_del_anexo(saneado)") < codigo.index("quitar_anexo_vacio(saneado)")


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
