"""False alarms from the fifth THOR run (23/12/2026).

1. A2e asked every lab for the 12 names of the whole course outline, so a lab was
   held for not naming another lab's licences or a theory lesson's title. A lab
   now needs the names of its own outline entry plus those of the course-level
   part (title, description, audience): a company or country stated for the
   course still binds every lab. Prohibitions still bind every lab. An outline
   without ``modules:`` and ``A2E_LAB_SCOPE=0`` keep the course-wide check.
2. B11 read «sin exigir redacción idéntica» as a demand for an exact AI answer.
   «sin exigir / pedir / requerir / esperar» and «without requiring / expecting»
   now count as negations. ``B11_SIN_EXIGIR_OK=0`` turns this off.
3. The glossary took bold example labels from demo panels («**Premium:** el agente
   Analista compara los tiempos de una tabla de ejemplo…») as terms. In a demo
   section, a label whose first sentence points at the demo is left out.
   ``GLOSSARY_DEMO_EXAMPLES=1`` keeps them.

    python test_falsas_alarmas_run5.py
"""

import filecmp
import importlib.util
import os
import sys

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
_HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.join(_HERE, "lambda", "strands_lab_writer"), os.path.join(_HERE, "lambda"), _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import referent_check as rc  # noqa: E402


def _cargar_book_builder():
    ruta = os.path.join(_HERE, "lambda", "book_builder.py")
    spec = importlib.util.spec_from_file_location("book_builder_run5", ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


class _Entorno:
    """Set environment variables for one block and restore them afterwards."""

    def __init__(self, **valores):
        self.valores = valores
        self.antes = {}

    def __enter__(self):
        for clave, valor in self.valores.items():
            self.antes[clave] = os.environ.get(clave)
            os.environ[clave] = valor

    def __exit__(self, *_):
        for clave, valor in self.antes.items():
            if valor is None:
                os.environ.pop(clave, None)
            else:
                os.environ[clave] = valor


# The outline of the THOR test course, trimmed to what A2e reads.
_TEMARIO = """course:
  title: Mejores prácticas con Microsoft 365 Copilot
  description: Los participantes conocerán técnicas para obtener mejores resultados
    con Microsoft 365 Copilot Chat.
  audience:
  - Esta charla está dirigida a colaboradores de Generadora Metropolitana de distintas
    áreas de la organización que cuentan con licenciamiento Microsoft 365 Copilot
    Básico o Premium y desean aprovechar sus capacidades.
  modules:
  - title: Módulo. Mejores prácticas para utilizar Microsoft 365 Copilot
    lessons:
    - title: Cómo los agentes gratuitos, de plantilla y Premium de Microsoft 365 Copilot
        amplían las capacidades de la inteligencia artificial.
    lab_activities:
    - title: 'Práctica: El instructor mostrará cómo mejorar los resultados de Microsoft
        365 Copilot mediante técnicas de prompting utilizando Copilot Chat.'
      description: Demostración del instructor sobre cómo mejorar los resultados mediante
        Copilot Chat.
    - title: 'Práctica: El instructor mostrará ejemplos del uso de Copilot en Outlook,
        Excel y Teams con el licenciamiento Básico y Premium.'
      description: Demostración de ejemplos del uso de Copilot en Outlook, Excel y Teams
        con licenciamiento Básico y Premium.
"""

_PLAN_1 = {
    "lab_id": "01-00-01",
    "lab_title": "Práctica: El instructor mostrará cómo mejorar los resultados de Microsoft 365 "
    "Copilot mediante técnicas de prompting utilizando Copilot Chat.",
    "outline_description": "Demostración del instructor sobre cómo mejorar los resultados mediante Copilot Chat.",
    "scope": "Demostración en vivo; el instructor usa Copilot Chat.",
}
_PLAN_2 = {
    "lab_id": "01-00-02",
    "lab_title": "Práctica: El instructor mostrará ejemplos del uso de Copilot en Outlook, Excel y "
    "Teams con el licenciamiento Básico y Premium.",
    "outline_description": "Demostración de ejemplos del uso de Copilot en Outlook, Excel y Teams "
    "con licenciamiento Básico y Premium.",
}

_LAB_1 = """# Práctica 1

## Descripción General

El instructor abre Copilot Chat con una cuenta de demostración y compara dos solicitudes
sobre un aviso de mantenimiento de Generadora Metropolitana, una empresa ficticia.

## Instrucciones Paso a Paso

1. Escriba una solicitud abierta en Copilot Chat y lea la respuesta en voz alta.
2. Añada contexto, formato y fuente, y compare las dos respuestas en pantalla.
"""

_LAB_2 = """# Práctica 2

## Descripción General

El instructor muestra Copilot Chat, Copilot en Outlook, Excel y Teams con los perfiles Básico y Premium
validados para Generadora Metropolitana, y compara qué acciones ofrece cada perfil.

## Instrucciones Paso a Paso

1. En Outlook, pida un borrador de respuesta a un hilo ficticio.
2. Revisen la salida contra la fuente, sin exigir redacción idéntica.
"""


def _altas_a2e(temario, lab, temario_del_lab=None):
    return [
        h["valor"]
        for h in rc.auditar_anclajes(temario, lab, temario_del_lab)
        if h.get("confianza") == "alta" and h.get("detalle") != "prohibicion"
    ]


def test_a2e_solo_pide_los_nombres_de_la_entrada_del_lab():
    propios = rc.temario_del_laboratorio(_PLAN_1)
    assert "Copilot Chat" in propios
    assert "Básico y Premium" not in propios
    # Fields that are not the outline entry (scope, objectives) are left out.
    assert "Demostración en vivo" not in propios

    assert _altas_a2e(_TEMARIO, _LAB_1, propios) == []
    assert _altas_a2e(_TEMARIO, _LAB_2, rc.temario_del_laboratorio(_PLAN_2)) == []


# Since 25/12/2026 licence tiers («Básico y Premium») are not names (see
# test_2027_open_items.py), so the lab-only name here is an agent.
_TEMARIO_AGENTE = _TEMARIO.replace(
    "con el licenciamiento Básico y Premium.'", "con el agente Prompt Coach.'"
).replace("con licenciamiento Básico y Premium.", "con el agente Prompt Coach.")
_PLAN_2_AGENTE = {
    **_PLAN_2,
    "lab_title": _PLAN_2["lab_title"].replace("con el licenciamiento Básico y Premium", "con el agente Prompt Coach"),
    "outline_description": _PLAN_2["outline_description"].replace(
        "con licenciamiento Básico y Premium", "con el agente Prompt Coach"),
}


def test_a2e_sigue_pidiendo_el_nombre_propio_del_lab():
    hallazgos = _altas_a2e(_TEMARIO_AGENTE, _LAB_2, rc.temario_del_laboratorio(_PLAN_2_AGENTE))
    assert any("Prompt Coach" in h for h in hallazgos), hallazgos
    con_agente = _LAB_2.replace("y compara qué acciones", "con el agente Prompt Coach, y compara qué acciones")
    assert not any("Prompt Coach" in h for h in _altas_a2e(
        _TEMARIO_AGENTE, con_agente, rc.temario_del_laboratorio(_PLAN_2_AGENTE)))


def test_a2e_los_nombres_del_curso_siguen_valiendo_para_todos_los_labs():
    """The company of the audience is not another lab's name: every lab keeps it."""
    otra_empresa = _LAB_1.replace("Generadora Metropolitana", "Northstar Energía")
    hallazgos = _altas_a2e(_TEMARIO, otra_empresa, rc.temario_del_laboratorio(_PLAN_1))
    assert any("Generadora Metropolitana" in h for h in hallazgos), hallazgos


def test_a2e_sin_modulos_en_el_temario_usa_todo_el_temario():
    """A plain-text syllabus (no ``modules:``) cannot be split by lab: nothing changes."""
    plano = "En el contexto de CIBEST CAPITAL, una revisión de fondos. El escenario se sitúa en El Salvador.\n"
    lab = "## Descripción General\nEn el contexto de Northstar Digital, el estudiante compara los fondos.\n"
    assert _altas_a2e(plano, lab, "Alta de fondos") == _altas_a2e(plano, lab)
    assert _altas_a2e(plano, lab)


def test_a2e_sin_entrada_del_lab_o_con_el_interruptor_usa_todo_el_temario():
    completo = _altas_a2e(_TEMARIO_AGENTE, _LAB_1)
    assert any("Prompt Coach" in h for h in completo), completo
    assert _altas_a2e(_TEMARIO_AGENTE, _LAB_1, "") == completo
    with _Entorno(A2E_LAB_SCOPE="0"):
        assert _altas_a2e(_TEMARIO_AGENTE, _LAB_1, rc.temario_del_laboratorio(_PLAN_1)) == completo
    # With the lab's own entry, the other lab's agent is not asked for.
    assert not any("Prompt Coach" in h for h in _altas_a2e(
        _TEMARIO_AGENTE, _LAB_1, rc.temario_del_laboratorio(_PLAN_1)))


_TEMARIO_CON_PROHIBICION = _TEMARIO.replace(
    "con Microsoft 365 Copilot Chat.",
    "con Microsoft 365 Copilot Chat. No se debe recomendar Power Automate en este curso.",
)


def test_a2e_las_prohibiciones_siguen_valiendo_para_todos_los_labs():
    con_prohibido = _LAB_1 + "\n3. Automatice el envío del resumen con Power Automate.\n"
    hallazgos = rc.auditar_anclajes(
        _TEMARIO_CON_PROHIBICION, con_prohibido, rc.temario_del_laboratorio(_PLAN_1)
    )
    assert any(h.get("detalle") == "prohibicion" for h in hallazgos), hallazgos


def test_a2e_por_lab_en_auditar_laboratorio_reparar_y_prompt():
    propios = rc.temario_del_laboratorio(_PLAN_1)
    informe = rc.auditar_laboratorio(_LAB_1, _TEMARIO, temario=_TEMARIO, temario_del_lab=propios)
    assert not [v for v in informe["violaciones"] if v.get("verificacion") == "A2e" and v.get("confianza") == "alta"]
    assert rc.reparar_anclajes_en_guia(_LAB_1, _TEMARIO, temario_del_lab=propios) == _LAB_1
    bloque = rc.texto_de_anclajes(_TEMARIO_CON_PROHIBICION, True, temario_del_lab=propios)
    assert "Copilot Chat" in bloque and "Generadora Metropolitana" in bloque
    assert "Básico y Premium" not in bloque
    assert "Power Automate" in bloque


def test_el_writer_pasa_la_entrada_del_lab_a_a2e():
    with open(os.path.join(_HERE, "lambda", "strands_lab_writer", "strands_lab_writer.py"), encoding="utf-8") as f:
        fuente = f.read()
    assert fuente.count("temario_del_lab=temario_del_laboratorio(lab_plan)") == 3


def test_b11_sin_exigir_es_una_negacion():
    assert rc.salidas_exactas_de_ia("Revisen la salida contra la fuente, sin exigir redacción idéntica.") == []
    assert rc.salidas_exactas_de_ia("Compare the output with the source without requiring identical wording.") == []
    assert rc.salidas_exactas_de_ia("La respuesta debe ser idéntica a la de la guía.")
    with _Entorno(B11_SIN_EXIGIR_OK="0"):
        assert rc.salidas_exactas_de_ia("Revisen la salida contra la fuente, sin exigir redacción idéntica.")


def test_las_dos_copias_de_referent_check_son_iguales():
    assert filecmp.cmp(
        os.path.join(_HERE, "lambda", "strands_lab_writer", "referent_check.py"),
        os.path.join(_HERE, "lambda", "strands_lab_planner", "referent_check.py"),
        shallow=False,
    )


_DEMO = """# 1.4: Demo: Cómo los agentes gratuitos, de plantilla y Premium amplían las capacidades

## Resumen de la Demostración

**Conceptos demostrados.** El instructor muestra un ejemplo visible de cada opción:

- **Sin costo adicional:** un agente disponible para la cuenta de demostración propone una agenda a partir de los puntos que el instructor le proporciona.
- **Premium:** el agente Analista compara los tiempos de atención de una tabla de ejemplo y muestra un resultado que el instructor contrasta.
- **Modo edición en Excel:** se elige cuando el resultado debe quedar escrito en el libro. Si está habilitado, el instructor muestra cómo pasar a una fórmula.
- **Gratuito:** un agente toma las notas incluidas en la solicitud y las convierte en una lista de compromisos.

## Resultado esperado

Quedan visibles en pantalla tres ejemplos rotulados.
"""


def _terminos(bb, contenido):
    modulos = [(1, {"lessons": [{"title": "Demo", "content": contenido}]})]
    return {e["term"] for e in bb.extract_glossary_entries(modulos, True, 20, None)}


def test_el_glosario_deja_fuera_los_ejemplos_de_la_demo():
    bb = _cargar_book_builder()
    terminos = _terminos(bb, _DEMO)
    assert not terminos & {"Sin costo adicional", "Premium"}, terminos
    # «se elige cuando…» explains the term; the instructor appears only later.
    assert "Modo edición en Excel" in terminos
    # «un agente toma las notas…» describes the kind of agent, not the demo.
    assert "Gratuito" in terminos


def test_la_misma_etiqueta_fuera_de_una_demo_se_queda():
    bb = _cargar_book_builder()
    teoria = _DEMO.replace("## Resumen de la Demostración", "## Conceptos clave")
    assert "Premium" in _terminos(bb, teoria)


def test_el_interruptor_devuelve_los_ejemplos_al_glosario():
    bb = _cargar_book_builder()
    with _Entorno(GLOSSARY_DEMO_EXAMPLES="1"):
        terminos = _terminos(bb, _DEMO)
    assert {"Sin costo adicional", "Premium"} <= terminos, terminos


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
