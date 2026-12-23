"""Pruebas de los tres detalles de QA7 (30/11/2026), con los artefactos reales de QA7.

* El lab 03-00-02 terminó en «## Resumen / ### Recursos adicionales» sin cuerpo: el
  recorte de lectura quitaba párrafos desde el final y vaciaba el cierre.
* La frase «Esta práctica usa …» se añadía al final de cada lab con términos de todo el
  temario («Fondo A-F» en labs de agentes).
* 03-00-02 se llamaba «demostración» y nombraba un agente «… Demo CIBEST …» aunque era una
  práctica.
* «no está listo para producción» (uso negado) se marcaba como frase no medible.

No requieren AWS ni red:

    pytest test_qa7_polish.py
"""

import json
import os
import re
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "lambda", "strands_lab_writer"))

import lab_polish as lp  # noqa: E402
import measurable_evidence as me  # noqa: E402
import reading_budget as rb  # noqa: E402
import referent_check as rc  # noqa: E402

_QA7 = os.path.join(_HERE, "test_data", "qa7")


def _leer(nombre: str) -> str:
    with open(os.path.join(_QA7, nombre), encoding="utf-8") as f:
        return f.read()


def _plan(lab_id: str) -> dict:
    plan = json.loads(_leer("lab-master-plan.json"))
    return next(p for p in plan["lab_plans"] if p["lab_id"] == lab_id)


@pytest.fixture(autouse=True)
def _sin_flags(monkeypatch):
    for nombre in (
        "LAB_TAIL_FIX", "PRACTICE_NO_DEMO", "READING_TRIM_KEEP_CLOSING",
        "A2E_RELEVANT_ONLY", "NEGATED_VAGUE_OK", "READING_TRIM",
    ):
        monkeypatch.delenv(nombre, raising=False)


# ---------------------------------------------------------------- (a) cierre vacío


def test_qa7_03_00_02_termina_con_encabezados_vacios_y_se_completa_desde_los_pasos():
    lab = _leer("lab-03-00-02.md")
    assert lab.rstrip().endswith("## Resumen\n\n### Recursos adicionales")
    nuevo, info = lp.completar_cola_vacia(lab)
    assert info["resumen_completado"] is True
    assert info["encabezados_eliminados"] == ["Recursos adicionales"]
    assert "Recursos adicionales" not in nuevo
    resumen = nuevo.split("## Resumen", 1)[1]
    pasos = re.findall(r"(?m)^### Paso \d+: (.+)$", lab)
    assert len(pasos) == 7
    for paso in pasos:
        assert f"- {paso}" in resumen
    assert nuevo.startswith(lab.split("## Resumen")[0])
    # idempotente
    assert lp.completar_cola_vacia(nuevo)[0] == nuevo


def test_el_resumen_vacio_sin_pasos_se_poda_y_el_flag_lo_desactiva(monkeypatch):
    texto = "# Lab\n\n## Descripción General\n\nTexto.\n\n## Resumen\n\n### Recursos adicionales\n"
    nuevo, info = lp.completar_cola_vacia(texto)
    assert info["resumen_completado"] is False
    assert nuevo.rstrip().endswith("Texto.")
    monkeypatch.setenv("LAB_TAIL_FIX", "0")
    assert lp.completar_cola_vacia(texto)[0] == texto


def test_un_resumen_con_cuerpo_y_recursos_vacios_solo_pierde_los_recursos():
    texto = "## Resumen\n\nSe completó la práctica.\n\n### Recursos adicionales\n"
    nuevo, info = lp.completar_cola_vacia(texto)
    assert nuevo.strip() == "## Resumen\n\nSe completó la práctica."
    assert info["encabezados_eliminados"] == ["Recursos adicionales"]


def test_los_labs_completos_de_qa7_no_cambian_en_el_cierre():
    for nombre in ("lab-02-00-01.md", "lab-02-00-03.md", "lab-03-00-01.md"):
        lab = _leer(nombre)
        assert lp.completar_cola_vacia(lab)[0] == lab, nombre


def test_resumen_de_una_demo_y_en_ingles():
    texto = "### Step 1: Open the site\n\n## Summary\n"
    nuevo, _ = lp.completar_cola_vacia(texto, en_espanol=False, es_demo=True)
    assert "This demonstration covered the following steps:" in nuevo
    assert "- Open the site" in nuevo


def _con_cierre_poblado(lab: str) -> str:
    base = lab.split("## Resumen")[0]
    cierre = (
        "## Resumen\n\nEn esta práctica creaste un agente de SharePoint y comprobaste "
        "que responde con los archivos elegidos.\n\n### Recursos adicionales\n\n"
        "- Documentación del agente de SharePoint\n- Guía de Copilot Studio\n"
    )
    return base + cierre


def test_el_recorte_de_lectura_ya_no_vacia_el_resumen_ni_los_recursos(monkeypatch):
    lab = _con_cierre_poblado(_leer("lab-03-00-02.md"))
    minutos = 20  # presupuesto bajo: obliga a recortar prosa
    assert rb.medir_lectura(lab, minutos)["excede"]
    recortado = rb.recortar_a_presupuesto(lab, minutos)
    assert "creaste un agente de SharePoint" in recortado
    assert "- Guía de Copilot Studio" in recortado
    assert len(recortado) < len(lab)
    monkeypatch.setenv("READING_TRIM_KEEP_CLOSING", "0")
    # Desde el rerun de dic 2026 el recorte también conserva el último párrafo de
    # cada sección H2; el defecto antiguo solo aparece sin las dos protecciones.
    monkeypatch.setenv("READING_TRIM_KEEP_SECTIONS", "0")
    antiguo = rb.recortar_a_presupuesto(lab, minutos)
    assert "creaste un agente de SharePoint" not in antiguo  # el defecto de QA7


# ------------------------------------------------- (b) frase «Esta práctica usa …»


def _sin_frase(lab: str) -> str:
    return re.sub(r"\n\nEsta pr[aá]ctica (?:también )?usa [^\n]*\n?", "\n", lab).rstrip() + "\n"


def test_la_frase_lista_solo_terminos_del_lab_y_va_en_la_introduccion():
    temario = _leer("outline.yaml")
    lab = _sin_frase(_leer("lab-03-00-01.md"))
    relevante = rc.texto_relevante_del_lab(_plan("03-00-01"), temario)
    antigua = rc.reparar_anclajes_en_guia(lab, temario, True)
    nueva = rc.reparar_anclajes_en_guia(lab, temario, True, relevante=relevante)
    assert "Esta práctica usa Fondo A-F" in antigua  # QA7: ruido en un lab de agentes
    assert "Esta práctica usa" not in nueva


def test_la_frase_de_02_00_01_es_una_sola_bilingue_corta_y_en_la_descripcion():
    temario = _leer("outline.yaml")
    lab = _sin_frase(_leer("lab-02-00-01.md"))
    relevante = rc.texto_relevante_del_lab(_plan("02-00-01"), temario)
    nueva = rc.reparar_anclajes_en_guia(lab, temario, True, relevante=relevante)
    frases = [l for l in nueva.split("\n") if l.startswith("Esta práctica usa")]
    assert len(frases) == 1
    es, en = frases[0].split(" / ")
    assert en.startswith("This practice uses ")
    assert es.count(",") <= 2  # como máximo tres términos
    assert not nueva.rstrip().endswith(frases[0])
    descripcion = nueva.split("## Descripción General", 1)[1].split("\n## ", 1)[0]
    assert frases[0] in descripcion
    assert rc.reparar_anclajes_en_guia(nueva, temario, True, relevante=relevante) == nueva


def test_sin_texto_relevante_o_con_el_flag_apagado_se_conserva_la_conducta_anterior(monkeypatch):
    temario = _leer("outline.yaml")
    lab = _sin_frase(_leer("lab-03-00-01.md"))
    relevante = rc.texto_relevante_del_lab(_plan("03-00-01"), temario)
    monkeypatch.setenv("A2E_RELEVANT_ONLY", "0")
    assert "Esta práctica usa Fondo A-F" in rc.reparar_anclajes_en_guia(
        lab, temario, True, relevante=relevante
    )


def test_los_terminos_relevantes_incluyen_el_plan_y_el_modulo_del_temario():
    temario = _leer("outline.yaml")
    texto = rc.texto_relevante_del_lab(_plan("03-00-02"), temario)
    assert "SharePoint" in texto
    assert "Módulo 3" in texto and "Módulo 2" not in texto


def test_las_dos_copias_de_referent_check_son_identicas():
    base = os.path.join(_HERE, "lambda")
    with open(os.path.join(base, "strands_lab_writer", "referent_check.py"), "rb") as a, open(
        os.path.join(base, "strands_lab_planner", "referent_check.py"), "rb"
    ) as b:
        assert a.read() == b.read()


# ------------------------------------------------------- (c) práctica sin «demo»


def test_la_practica_03_00_02_no_se_llama_demostracion_ni_lleva_demo_en_nombres():
    lab = _leer("lab-03-00-02.md")
    assert re.search(r"(?i)demostraci", lab) and "Demo CIBEST" in lab
    nuevo, cambios = lp.normalizar_practica(lab)
    assert cambios >= 8
    assert not re.search(r"(?i)demostraci|\bdemo\b", nuevo), re.findall(r"(?i).{30}demo.{20}", nuevo)
    assert "Agente SharePoint CIBEST – Capacitación" in nuevo
    assert "Agente SharePoint Demo" not in nuevo
    assert "Práctica guiada por el instructor" in nuevo
    assert nuevo.count("```") == lab.count("```")


def test_una_demo_no_cambia_y_el_flag_lo_desactiva(monkeypatch):
    lab = _leer("lab-03-00-02.md")
    assert lp.normalizar_practica(lab, es_demo=True) == (lab, 0)
    monkeypatch.setenv("PRACTICE_NO_DEMO", "0")
    assert lp.normalizar_practica(lab) == (lab, 0)


def test_los_titulos_con_dos_puntos_de_otros_labs_se_respetan_y_los_codigos_no_cambian():
    texto = "Ver Demo: Otro lab y Demostración: Otro.\n\n```bash\ndemo --run\n```\n\nLa demo cierra."
    nuevo, _ = lp.normalizar_practica(texto)
    assert "Demo: Otro lab" in nuevo and "Demostración: Otro" in nuevo
    assert "demo --run" in nuevo
    assert "La práctica cierra." in nuevo


def test_una_referencia_a_una_practica_no_se_escribe_como_demo():
    lab = _leer("lab-03-00-01.md")
    assert "laboratorio 03-00-02 (Demo:" in lab
    nuevo, cambios = lp.corregir_referencias_a_practicas(lab, ["03-00-02"])
    assert cambios == 1 and "laboratorio 03-00-02 (Práctica:" in nuevo
    assert lp.corregir_referencias_a_practicas(lab, ["03-00-09"]) == (lab, 0)


def test_los_labs_de_qa7_sin_lenguaje_demo_no_cambian_con_el_pulido_completo(monkeypatch):
    """Polishing changes nothing in these labs except the "Recursos Adicionales"
    section the LPI-010 benchmark requires (rerun 12/2026)."""
    for nombre, lab_id in (("lab-02-00-01.md", "02-00-01"), ("lab-02-00-03.md", "02-00-03")):
        lab = _leer(nombre)
        nuevo, informe = lp.pulir_laboratorio(lab, es_demo=False, practicas=["02-00-01", "02-00-03"])
        assert informe["practica_cambios"] == 0
        if nuevo != lab:
            assert informe.get("recursos"), nombre
            assert "## Recursos Adicionales" in nuevo and "## Recursos Adicionales" not in lab, nombre
            assert lab.rstrip() in nuevo or lab.split("## Recursos")[0].rstrip() in nuevo, nombre
    monkeypatch.setenv("LAB_RESOURCES_SECTION", "0")
    for nombre in ("lab-02-00-01.md", "lab-02-00-03.md"):
        lab = _leer(nombre)
        nuevo, _ = lp.pulir_laboratorio(lab, es_demo=False, practicas=["02-00-01", "02-00-03"])
        assert nuevo == lab, nombre


def test_el_pulido_completo_de_03_00_02_es_idempotente_y_no_rompe():
    lab = _leer("lab-03-00-02.md")
    nuevo, informe = lp.pulir_laboratorio(lab, es_demo=False, practicas=["03-00-02"])
    assert informe["practica_cambios"] >= 8 and informe["cola"]["resumen_completado"]
    assert lp.pulir_laboratorio(nuevo, es_demo=False, practicas=["03-00-02"])[0] == nuevo
    assert not re.search(r"(?i)demostraci|\bdemo\b", nuevo)


def test_el_prompt_de_practica_pide_no_usar_demo():
    import strands_lab_writer as w

    assert "NOT A DEMO" in w._PRACTICE_NO_DEMO_DIRECTIVE
    assert w._practice_no_demo_enabled() is True


# --------------------------------------------------- (d) uso negado de frase vaga


def test_el_uso_negado_de_listo_para_produccion_no_es_una_frase_no_medible(monkeypatch):
    lab = _leer("lab-03-00-01.md")
    assert re.search(r"(?i)no[^.\n]{0,50}listo para producci", lab)
    assert me.hallazgos_validacion_no_medible(lab) == []
    monkeypatch.setenv("NEGATED_VAGUE_OK", "0")
    assert any("listo para producción" in h for h in me.hallazgos_validacion_no_medible(lab))


def test_el_uso_afirmado_sigue_marcandose():
    assert me.hallazgos_validacion_no_medible("El agente está listo para producción.")
    assert me.hallazgos_validacion_no_medible("Todo funciona correctamente.")
    assert me.hallazgos_validacion_no_medible("The bot is production-ready.")
    assert me.hallazgos_validacion_no_medible("The bot is not production-ready.") == []