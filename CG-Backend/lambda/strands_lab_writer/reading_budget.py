"""Reading budget for a lab, tied to its declared duration.

A student reads technical Spanish at about 200 words per minute. That is the
same rate ``referent_check`` already uses to turn prose into minutes. The
October instructor report described a lab that took 17 minutes just to read,
and live QA on the release candidate measured the same shape: MS-4004.1 labs
of 12–13 minutes ran 2,300–3,000 words (11–15 minutes of reading) and MS-4019
lab 02-00-01 ran 5,900 words in a 55-minute slot.

The budget is therefore not the reading speed. It is how many words of
student-facing prose are allowed per declared minute, chosen so reading stays
a minority of the slot:

- ``LAB_READING_WORDS_PER_MINUTE`` defaults to 60.
- 60 / 200 = 30% of the slot spent reading, 70% left for doing (prompts,
  clicks, waiting on the model, checking evidence).
- A 12-minute lab may contain 720 words of prose (about 4 minutes of reading),
  not 2,300–3,000. A 55-minute lab may contain 3,300, not 5,900.

The fictitious-data annex is not part of that prose. It is sample rows the
student pastes, so it has its own cap (``LAB_ANNEX_MAX_WORDS``, default 500:
about two and a half minutes of reading, enough for the rows the steps use).

Short labs get a floor (``LAB_READING_MIN_WORDS``, default 500). A 6-minute
lab at 60 words a minute was allowed 360 words, less than the mandatory sections
(description, objectives, prerequisites, environment, steps, validation,
troubleshooting, cleanup, resources) need; the writer met it by emptying
sections. ``LAB_READING_MIN_WORDS=0`` removes the floor.

The numbers are read from the environment on each call so a deploy can tune
them without a code change. ``READING_BUDGET_RETRY=0`` records the finding and
does not ask the model again. The last attempt never fails the lab: the
finding is medium confidence and the quality gate only blocks on high.
"""

from __future__ import annotations

import math
import os
import re
from typing import Optional

_APAGADO = ("0", "false", "no", "off")
_VELOCIDAD_LECTURA = 200
_PRESUPUESTO_POR_MINUTO = 60
_TOPE_ANEXO = 500
_PISO_PALABRAS = 500
_ANEXO_RE = re.compile(
    r"^##\s+(?:Anexo \(datos ficticios\)|Annex \(fictitious data\))\s*$",
    re.MULTILINE,
)
_CERCA_RE = re.compile(r"```.*?```", re.DOTALL)
_PALABRA_RE = re.compile(r"\w+", re.UNICODE)


def _entero(nombre: str, defecto: int, minimo: int = 1) -> int:
    crudo = os.getenv(nombre, str(defecto))
    try:
        valor = int(str(crudo).strip())
    except (TypeError, ValueError):
        valor = defecto
    return max(minimo, valor)


def velocidad_de_lectura() -> int:
    """Words a student reads per minute. Justifies the budget; it is not the budget."""
    return _entero("LAB_READING_SPEED_WPM", _VELOCIDAD_LECTURA)


def palabras_por_minuto_presupuesto() -> int:
    """Student-facing words allowed per declared minute. Default leaves most of the slot for doing."""
    return _entero("LAB_READING_WORDS_PER_MINUTE", _PRESUPUESTO_POR_MINUTO)


def piso_de_palabras() -> int:
    """Minimum body budget for any lab with a declared duration (0 = no floor)."""
    return _entero("LAB_READING_MIN_WORDS", _PISO_PALABRAS, minimo=0)


def tope_de_anexo() -> int:
    return _entero("LAB_ANNEX_MAX_WORDS", _TOPE_ANEXO)


def tope_de_anexo_datos() -> int:
    """Cap for a data-table annex. ``ANNEX_DATA_MAX_WORDS=0`` disables it (default 700)."""
    try:
        valor = int(os.environ.get("ANNEX_DATA_MAX_WORDS", "700"))
    except (TypeError, ValueError):
        valor = 700
    return max(0, valor)


def _anexo_es_de_datos(anexo: str) -> bool:
    """A table the student pastes: a pipe table or a fence with three or more delimited rows."""
    filas = [
        linea for linea in (anexo or "").splitlines()
        if linea.strip() and not linea.lstrip().startswith("#")
        and ("|" in linea or linea.count(",") >= 3 or "\t" in linea)
    ]
    return len(filas) >= 4


def tope_efectivo_de_anexo(anexo: str, base: int) -> int:
    """Base cap, or the data-table cap when the annex is a data table and it is higher."""
    tope = int(base or 0)
    datos = tope_de_anexo_datos()
    if datos > tope and anexo and _anexo_es_de_datos(anexo):
        return datos
    return tope


def reintento_habilitado() -> bool:
    """``READING_BUDGET_RETRY=0`` records the overrun and ships the lab."""
    return os.getenv("READING_BUDGET_RETRY", "1").strip().lower() not in _APAGADO


def presupuesto_de_lectura(minutos) -> dict:
    """Word ceilings for one lab. ``{}`` when the lab has no declared duration."""
    try:
        declarada = int(minutos or 0)
    except (TypeError, ValueError):
        declarada = 0
    if declarada <= 0:
        return {}
    velocidad = velocidad_de_lectura()
    por_minuto = palabras_por_minuto_presupuesto()
    por_duracion = declarada * por_minuto
    palabras_max = max(por_duracion, piso_de_palabras())
    return {
        "declarada": declarada,
        "palabras_por_minuto": por_minuto,
        "velocidad_lectura": velocidad,
        "palabras_max": palabras_max,
        "piso_aplicado": palabras_max > por_duracion,
        "minutos_lectura": math.ceil(palabras_max / velocidad) if velocidad else 0,
        "fraccion": round(por_minuto / velocidad, 2) if velocidad else 0,
        "anexo_max": tope_de_anexo(),
    }


def partir_anexo(markdown: str) -> tuple[str, str]:
    """Split the fictitious-data annex off the student-facing body.

    The annex runs from its heading until the next level-2 heading, or to the
    end of the guide when the writer appended it there.
    """
    texto = markdown or ""
    coincidencia = _ANEXO_RE.search(texto)
    if not coincidencia:
        return texto, ""
    inicio = coincidencia.start()
    resto = texto[coincidencia.end():]
    siguiente = re.search(r"\n##\s+(?!#)", resto)
    if siguiente:
        fin = coincidencia.end() + siguiente.start()
        return (texto[:inicio] + texto[fin:]).strip(), texto[inicio:fin].strip()
    return texto[:inicio].strip(), texto[inicio:].strip()


def contar_palabras(texto: str, incluir_cercas: bool = False) -> int:
    """Words the student reads. Fenced commands are not prose unless ``incluir_cercas``."""
    cuerpo = texto or ""
    if not incluir_cercas:
        cuerpo = _CERCA_RE.sub(" ", cuerpo)
    return len(_PALABRA_RE.findall(cuerpo))


def medir_lectura(markdown: str, minutos) -> dict:
    """Count body and annex against the budget. The annex never spends the body budget."""
    presupuesto = presupuesto_de_lectura(minutos)
    cuerpo, anexo = partir_anexo(markdown)
    palabras = contar_palabras(cuerpo, incluir_cercas=False)
    palabras_anexo = contar_palabras(anexo, incluir_cercas=True) if anexo else 0
    if not presupuesto:
        return {
            "excede": False,
            "motivo": "sin duración declarada",
            "palabras": palabras,
            "palabras_anexo": palabras_anexo,
            "palabras_max": 0,
            "anexo_max": 0,
            "duracion": 0,
        }
    excede_cuerpo = palabras > presupuesto["palabras_max"]
    presupuesto = dict(presupuesto)
    presupuesto["anexo_max"] = tope_efectivo_de_anexo(anexo, presupuesto["anexo_max"])
    excede_anexo = palabras_anexo > _tope_con_tolerancia(presupuesto["anexo_max"])
    informe = {
        "excede": excede_cuerpo or excede_anexo,
        "excede_cuerpo": excede_cuerpo,
        "excede_anexo": excede_anexo,
        "palabras": palabras,
        "palabras_anexo": palabras_anexo,
        **presupuesto,
        "duracion": presupuesto["declarada"],
    }
    return informe


def texto_para_prompt(minutos, en_espanol: bool = True) -> str:
    """The budget the writer sees before it drafts the lab."""
    presupuesto = presupuesto_de_lectura(minutos)
    if not presupuesto:
        if en_espanol:
            return (
                "PRESUPUESTO DE LECTURA: no hay duración declarada. "
                "No pases de 1200 palabras de prosa que el alumno lee "
                "(sin cercas de código). No rellenes con teoría.\n"
            )
        return (
            "READING BUDGET: this lab has no declared duration. "
            "Stay under 1200 words of prose the student reads "
            "(code fences excluded). Do not pad with theory.\n"
        )
    if en_espanol:
        return f"""PRESUPUESTO DE LECTURA (REQUISITO DURO: LA MAYOR PARTE DEL TIEMPO ES PARA HACER):
El alumno lee unas {presupuesto['velocidad_lectura']} palabras por minuto. Esta práctica dura {presupuesto['declarada']} minutos.
- Prosa que el alumno lee, sin cercas de código y sin el anexo de datos ficticios: como máximo {presupuesto['palabras_max']} palabras ({presupuesto['palabras_por_minuto']} palabras por minuto declarado). Eso son unos {presupuesto['minutos_lectura']} minutos de lectura, el {int(presupuesto['fraccion'] * 100)}% del hueco. El resto es para ejecutar, esperar y comprobar.
- El apartado «Anexo (datos ficticios)» no entra en esas {presupuesto['palabras_max']} palabras. Su tope propio es {presupuesto['anexo_max']} palabras: solo las filas que los pasos usan.
- Si el anexo es una tabla de datos por fondo o entidad, incluye al menos {_min_filas_anexo()} filas de datos por cada fondo o entidad (un anexo de tablas de datos puede llegar a {tope_de_anexo_datos()} palabras). Si hay que recortar, recorta el texto, no esas filas.
- No añadas contexto, teoría ni ejemplos para alargar. Si no cabe, recorta las explicaciones y deja los pasos.
"""
    return f"""READING BUDGET (HARD REQUIREMENT: MOST OF THE SLOT IS FOR DOING):
A student reads about {presupuesto['velocidad_lectura']} words per minute. This lab lasts {presupuesto['declarada']} minutes.
- Prose the student reads, excluding code fences and the fictitious-data annex: at most {presupuesto['palabras_max']} words ({presupuesto['palabras_por_minuto']} words per declared minute). That is about {presupuesto['minutos_lectura']} minutes of reading, {int(presupuesto['fraccion'] * 100)}% of the slot. The rest is for doing, waiting, and checking.
- The "Annex (fictitious data)" section does not count toward those {presupuesto['palabras_max']} words. Its own cap is {presupuesto['anexo_max']} words: only the rows the steps use.
- If the annex is a data table per fund or entity, include at least {_min_filas_anexo()} data rows for every fund or entity (a data-table annex may reach {tope_de_anexo_datos()} words). If something must be cut, cut prose, not those rows.
- Do not add context, theory, or examples to make the lab longer. If it does not fit, cut the explanations and keep the steps.
"""


def mensaje_acortar(medida: dict, en_espanol: bool = True) -> str:
    """Concrete shorten instruction: the counts from this draft and the ceilings."""
    if en_espanol:
        return (
            "CORRECCIÓN (presupuesto de lectura):\n"
            f"- Esta práctica dura {medida.get('duracion', 0)} minutos y el borrador "
            f"tiene {medida.get('palabras', 0)} palabras de prosa "
            f"(sin cercas de código y sin el anexo). El presupuesto es "
            f"{medida.get('palabras_max', 0)} palabras "
            f"({medida.get('palabras_por_minuto', 0)} por minuto declarado, "
            f"lectura a {medida.get('velocidad_lectura', _VELOCIDAD_LECTURA)} palabras/min, "
            f"como máximo {medida.get('minutos_lectura', 0)} minutos de lectura).\n"
            f"- El anexo de datos ficticios tiene {medida.get('palabras_anexo', 0)} palabras "
            f"y su tope propio es {medida.get('anexo_max', 0)}. No cuenta dentro de las "
            f"{medida.get('palabras_max', 0)} de la práctica.\n"
            "- Acorta la prosa hasta el presupuesto: quita contexto, teoría y ejemplos que el paso no usa. "
            "No muevas párrafos al anexo para esquivar el presupuesto. "
            "Si el anexo se pasa, deja solo las filas que los pasos usan.\n"
            f"- Esta corrección debe dejar como máximo {medida.get('palabras_max', 0)} palabras de prosa "
            f"y {medida.get('anexo_max', 0)} palabras en el anexo."
        )
    return (
        "CORRECTION (reading budget):\n"
        f"- This lab lasts {medida.get('duracion', 0)} minutes and the draft has "
        f"{medida.get('palabras', 0)} words of prose (code fences and the annex excluded). "
        f"The budget is {medida.get('palabras_max', 0)} words "
        f"({medida.get('palabras_por_minuto', 0)} per declared minute, "
        f"reading at {medida.get('velocidad_lectura', _VELOCIDAD_LECTURA)} words/min, "
        f"at most {medida.get('minutos_lectura', 0)} minutes of reading).\n"
        f"- The fictitious-data annex has {medida.get('palabras_anexo', 0)} words "
        f"and its own cap is {medida.get('anexo_max', 0)}. It does not count toward the "
        f"{medida.get('palabras_max', 0)} words of the practice.\n"
        "- Shorten the prose to the budget: drop context, theory, and examples a step does not use. "
        "Do not move paragraphs into the annex to dodge the budget. "
        "If the annex is over its cap, keep only the rows the steps use.\n"
        f"- This correction must leave at most {medida.get('palabras_max', 0)} words of prose "
        f"and {medida.get('anexo_max', 0)} words in the annex."
    )


_CIERRE_PROTEGIDO = (
    "resumen", "summary", "recursos adicionales", "additional resources",
)


def _indices_de_cierre_protegidos(partes: list) -> set:
    """Paragraphs under ``## Resumen`` and ``### Recursos adicionales``.

    The trim removes prose from the end of the guide, which used to empty the
    closing summary first. ``READING_TRIM_KEEP_CLOSING=0`` restores that.
    """
    if os.environ.get("READING_TRIM_KEEP_CLOSING", "1") == "0":
        return set()
    protegidos = set()
    activo = False
    for indice, parte in enumerate(partes):
        for linea in parte.split("\n"):
            coincidencia = re.match(r"^(#{1,6})\s+(.*?)\s*$", linea.strip())
            if coincidencia:
                nivel = len(coincidencia.group(1))
                titulo = coincidencia.group(2).strip().lower().rstrip(":")
                if titulo in _CIERRE_PROTEGIDO:
                    activo = True
                elif nivel <= 2:
                    activo = False
        if activo:
            protegidos.add(indice)
    return protegidos


def _parrafos_con_cercas_enteras(cuerpo: str) -> list:
    """Blank-line paragraphs, but a fenced block (even with blank lines inside) is one part.

    Splitting inside a fence let the trim delete the closing ``` and keep the opening
    one, which left the rest of the guide inside an unclosed code block.
    """
    partes: list = []
    actual: list = []
    en_cerca = False
    for linea in (cuerpo or "").split("\n"):
        if _linea_de_valla(linea):
            en_cerca = not en_cerca
        if not en_cerca and not linea.strip() and not _linea_de_valla(linea):
            if actual:
                partes.append("\n".join(actual))
                actual = []
            continue
        actual.append(linea)
    if actual:
        partes.append("\n".join(actual))
    return partes


_VERIFICACION_RE = re.compile(
    r"^\*\*(?:verificaci[oó]n|verification|salida esperada|resultado esperado|expected output)",
    re.IGNORECASE,
)


def _seccion_por_parte(partes: list) -> list:
    """Index of the H2 section each paragraph belongs to (-1 before the first H2)."""
    seccion = -1
    secciones = []
    for parte in partes:
        for linea in parte.split("\n"):
            if re.match(r"^##\s+\S", linea.strip()):
                seccion += 1
        secciones.append(seccion)
    return secciones


def _es_contenido(trozo: str) -> bool:
    return bool(trozo) and not trozo.startswith("#")


def _ultimo_de_su_seccion(partes: list, secciones: list, indice: int) -> bool:
    """True if no other content paragraph shares this paragraph's H2 section.

    ``READING_TRIM_KEEP_SECTIONS=0`` restores the old trim, which emptied
    Troubleshooting and Cleanup before anything else.
    """
    if os.environ.get("READING_TRIM_KEEP_SECTIONS", "1") == "0":
        return False
    propia = secciones[indice]
    if propia < 0:  # prosa bajo el título, antes del primer H2: no es una sección
        return False
    for otro, parte in enumerate(partes):
        if otro != indice and secciones[otro] == propia and _es_contenido(parte.strip()):
            return False
    return True


def _recortar_prosa(cuerpo: str, max_palabras: int) -> str:
    partes = _parrafos_con_cercas_enteras(cuerpo)
    def cuenta(items: list[str]) -> int:
        return contar_palabras("\n\n".join(items))

    while len(partes) > 2 and cuenta(partes) > max_palabras:
        eliminado = False
        protegidos = _indices_de_cierre_protegidos(partes)
        secciones = _seccion_por_parte(partes)
        for indice in range(len(partes) - 1, 0, -1):
            if indice in protegidos:
                continue
            trozo = partes[indice].strip()
            if not trozo or trozo.startswith("#") or trozo.startswith("```"):
                continue
            if re.match(r"\d+\.", trozo) or _VERIFICACION_RE.match(trozo):
                continue
            if _ultimo_de_su_seccion(partes, secciones, indice):
                continue
            del partes[indice]
            eliminado = True
            break
        if not eliminado:
            break
    return "\n\n".join(partes)


def _linea_de_valla(linea: str) -> bool:
    return bool(linea) and linea.lstrip().startswith("```")


def _tope_con_tolerancia(max_palabras: int) -> int:
    """Nominal cap, plus a small slack before any row is deleted.

    ``ANNEX_PROPORTIONAL=0`` or ``ANNEX_WORD_TOLERANCE=0`` keeps the exact cap.
    The default slack is 15 percent, so 513 words against a 500 cap is left.
    """
    tope = int(max_palabras or 0)
    if tope <= 0 or os.environ.get("ANNEX_PROPORTIONAL", "1") == "0":
        return tope
    try:
        porcentaje = int(os.environ.get("ANNEX_WORD_TOLERANCE", "15"))
    except (TypeError, ValueError):
        porcentaje = 15
    if porcentaje <= 0:
        return tope
    return tope + (tope * porcentaje) // 100


def _min_filas_anexo() -> int:
    try:
        return max(1, int(os.environ.get("ANNEX_MIN_ROWS", "3")))
    except (TypeError, ValueError):
        return 3


_NOTA_ANEXO = (
    "> El anexo se recortó al tope de palabras. El resto de la práctica sigue. / "
    "The annex was trimmed to the word cap. The rest of the practice continues."
)


def _es_nota_anexo(linea: str) -> bool:
    return (
        "El anexo se recortó al tope de palabras" in (linea or "")
        or "The annex was trimmed to the word cap" in (linea or "")
    )


def una_sola_nota_de_anexo(texto: str) -> str:
    """Keep a single trim note. A second pass must not append another."""
    lineas = (texto or "").splitlines()
    vista = False
    salida = []
    for linea in lineas:
        if _es_nota_anexo(linea):
            if vista:
                continue
            vista = True
        salida.append(linea)
    cuerpo = "\n".join(salida)
    if (texto or "").endswith("\n"):
        cuerpo += "\n"
    return cuerpo


def _anotar_recorte(lineas: list) -> None:
    if any(_es_nota_anexo(linea or "") for linea in lineas):
        return
    lineas.append(_NOTA_ANEXO)


_TITULO_HOJA = re.compile(r"(?i)^\s*(?:fondo|fund|sheet|hoja|tabla|table)\b")


def _es_fila_delimitada(linea: str) -> bool:
    texto = (linea or "").strip()
    if not texto or texto.startswith("#"):
        return False
    return ("," in texto) or ("|" in texto) or ("\t" in texto)


def _bloques_de_datos(lineas: list) -> list:
    """Fences that still have a header line and data rows."""
    bloques = []
    indice = 0
    total = len(lineas)
    while indice < total:
        linea = lineas[indice]
        if not _linea_de_valla(linea or ""):
            indice += 1
            continue
        indice += 1
        datos = []
        while indice < total and not _linea_de_valla(lineas[indice] or ""):
            if lineas[indice]:
                datos.append(indice)
            indice += 1
        if indice < total and _linea_de_valla(lineas[indice] or ""):
            indice += 1
        if datos:
            bloques.append(datos)
    return bloques


def _grupos_de_hoja(indices: list, lineas: list) -> list:
    """Split one fence into sheets. A blank line or a fund title starts the next."""
    grupos = []
    actual = []
    previa_delimitada = False
    for indice in indices:
        if lineas[indice] is None:
            continue
        texto = lineas[indice] or ""
        nueva = False
        if actual and (_TITULO_HOJA.match(texto) or indice - actual[-1] > 1):
            nueva = True
        elif actual and previa_delimitada and not _es_fila_delimitada(texto):
            nueva = True
        if nueva:
            grupos.append(actual)
            actual = []
            previa_delimitada = False
        actual.append(indice)
        previa_delimitada = _es_fila_delimitada(texto)
    if actual:
        grupos.append(actual)
    return grupos


def _filas_recortables(indices: list, lineas: list) -> list:
    """Data rows. The sheet title and the column header stay."""
    if len(indices) <= 1:
        return []
    if not any(_es_fila_delimitada(lineas[indice] or "") for indice in indices):
        return indices[1:]
    vistos = 0
    recortables = []
    for indice in indices:
        if _es_fila_delimitada(lineas[indice] or ""):
            vistos += 1
            if vistos >= 2:
                recortables.append(indice)
        elif vistos:
            recortables.append(indice)
    return recortables


def _recortar_anexo(anexo: str, max_palabras: int) -> str:
    """Shorten annex tables without emptying a sheet.

    ``ANNEX_PROPORTIONAL=1`` (default) leaves the annex alone inside the
    tolerance. ``ANNEX_ROUND_ROBIN=1`` (default) then removes one data row at
    a time from the sheet that still has the most rows, so every fund keeps
    its header and at least ``ANNEX_MIN_ROWS`` data rows. ``ANNEX_ROUND_ROBIN=0``
    removes a row from the largest fence by word count.
    ``ANNEX_PROPORTIONAL=0`` deletes the last in-fence line, as before.
    ``FENCE_CLOSE=0`` leaves an already-open fence open.
    """
    lineas = []
    dentro = False
    for linea in (anexo or "").splitlines():
        if _linea_de_valla(linea):
            dentro = not dentro
            lineas.append(linea)
            continue
        if dentro and linea.lstrip().startswith("#"):
            lineas.append("```")
            dentro = False
        lineas.append(linea)

    def cuenta() -> int:
        return contar_palabras("\n".join(linea for linea in lineas if linea is not None), incluir_cercas=True)

    recorto = False
    if os.environ.get("ANNEX_PROPORTIONAL", "1") == "0":
        while len([linea for linea in lineas if linea is not None]) > 3 and cuenta() > max_palabras:
            dentro = False
            indice_dato = None
            for indice, linea in enumerate(lineas):
                if linea is None:
                    continue
                if _linea_de_valla(linea):
                    dentro = not dentro
                    continue
                if dentro and linea.strip():
                    indice_dato = indice
            if indice_dato is None:
                break
            lineas[indice_dato] = None
            recorto = True
    elif cuenta() > _tope_con_tolerancia(max_palabras):
        minimo = _min_filas_anexo()
        turno = 0
        en_ronda = os.environ.get("ANNEX_ROUND_ROBIN", "1") != "0"
        while cuenta() > max_palabras:
            if en_ronda:
                grupos = []
                for bloque in _bloques_de_datos(lineas):
                    grupos.extend(_grupos_de_hoja(bloque, lineas))
                opciones = []
                for grupo in grupos:
                    filas = _filas_recortables(grupo, lineas)
                    if len(filas) > minimo:
                        opciones.append(filas)
                if not opciones:
                    break
                tope = max(len(filas) for filas in opciones)
                largas = [filas for filas in opciones if len(filas) == tope]
                elegida = largas[turno % len(largas)]
                turno += 1
                lineas[elegida[-1]] = None
            else:
                bloques = _bloques_de_datos(lineas)
                recortables = [datos for datos in bloques if len(datos) > 1 + minimo]
                if not recortables:
                    break
                mayor = max(
                    recortables,
                    key=lambda datos: contar_palabras(
                        "\n".join(lineas[indice] for indice in datos if lineas[indice]),
                        incluir_cercas=True,
                    ),
                )
                lineas[mayor[-1]] = None
            recorto = True
    if os.getenv("FENCE_CLOSE", "1") != "0":
        abiertas = 0
        for linea in lineas:
            if linea is not None and _linea_de_valla(linea):
                abiertas ^= 1
        if abiertas:
            lineas.append("```")
    vivas = [linea for linea in lineas if linea is not None]
    if recorto:
        _anotar_recorte(vivas)
    return "\n".join(vivas)


_MESES_RELLENO = (12, 6, 18, 3, 9, 15, 21, 24, 1)


def _celdas_de_fila(linea: str) -> list:
    texto = linea.strip()
    if texto.startswith("|"):
        texto = texto[1:]
    if texto.endswith("|"):
        texto = texto[:-1]
    return [celda.strip() for celda in texto.split("|")]


def _es_separador_tabla(linea: str) -> bool:
    return bool(re.match(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$", linea or ""))


def completar_filas_anexo(markdown: str) -> tuple:
    """Give every fund or entity of a sampled data table at least ``ANNEX_MIN_ROWS`` rows.

    Only pipe tables whose first column repeats (several rows per fund) and whose
    second column is a month number are touched. A fund with fewer rows gets copies
    of its own first row (bold anomaly marks are dropped in the copy; the marked
    rows themselves stay as written) at unused months. ``ANNEX_FILL_ROWS=0`` leaves the annex as written. Nothing is deleted,
    nothing is raised: it returns ``(text, {entity: rows_added})``.
    """
    texto = markdown or ""
    if os.environ.get("ANNEX_FILL_ROWS", "1") == "0":
        return texto, {}
    coincidencia = _ANEXO_RE.search(texto)
    if not coincidencia:
        return texto, {}
    minimo = _min_filas_anexo()
    resto = texto[coincidencia.end():]
    siguiente = re.search(r"\n##\s+(?!#)", resto)
    fin = coincidencia.end() + (siguiente.start() if siguiente else len(resto))
    cabeza = texto[:coincidencia.end()]
    cuerpo = texto[coincidencia.end():fin]
    cola = texto[fin:]
    lineas = cuerpo.split("\n")
    agregadas: dict = {}
    salida: list = []
    i = 0
    while i < len(lineas):
        if not lineas[i].lstrip().startswith("|"):
            salida.append(lineas[i])
            i += 1
            continue
        j = i
        while j < len(lineas) and lineas[j].lstrip().startswith("|"):
            j += 1
        bloque = lineas[i:j]
        i = j
        if len(bloque) < 4 or not _es_separador_tabla(bloque[1]):
            salida.extend(bloque)
            continue
        filas = []
        for linea in bloque[2:]:
            celdas = _celdas_de_fila(linea)
            entidad = celdas[0].replace("*", "").strip() if celdas else ""
            filas.append((entidad, celdas, "**" in linea))
        entidades = [f[0] for f in filas if f[0]]
        mes_ok = all(len(f[1]) > 1 and f[1][1].replace("*", "").strip().isdigit() for f in filas)
        repetida = any(entidades.count(e) >= 2 for e in set(entidades))
        if len(set(entidades)) < 2 or not mes_ok or not repetida:
            salida.extend(bloque)
            continue
        nuevo = bloque[:2]
        ultimo = {}
        for k, (entidad, _celdas, _neg) in enumerate(filas):
            ultimo[entidad] = k
        extras: dict = {}
        for entidad in dict.fromkeys(entidades):
            propias = [f for f in filas if f[0] == entidad]
            faltan = minimo - len(propias)
            if faltan <= 0:
                continue
            base = next((f for f in propias if not f[2]), None) or propias[0]
            usados = {f[1][1].replace("*", "").strip() for f in propias}
            candidatos = [str(m) for m in _MESES_RELLENO if str(m) not in usados]
            nuevas = []
            for mes in candidatos[:faltan]:
                celdas = [celda.replace("**", "").strip() for celda in base[1]]
                celdas[1] = mes
                nuevas.append("| " + " | ".join(celdas) + " |")
            if nuevas:
                extras[entidad] = nuevas
                agregadas[entidad] = agregadas.get(entidad, 0) + len(nuevas)
        for k, linea in enumerate(bloque[2:]):
            nuevo.append(linea)
            entidad = filas[k][0]
            if entidad in extras and ultimo.get(entidad) == k:
                nuevo.extend(extras[entidad])
        salida.extend(nuevo)
    if not agregadas:
        return texto, {}
    return cabeza + "\n".join(salida) + cola, agregadas


def hallazgo_filas_completadas(agregadas: dict) -> Optional[dict]:
    """Low-confidence note: rows were copied so each fund keeps the minimum."""
    if not agregadas:
        return None
    detalle = ", ".join(f"{k} +{v}" for k, v in agregadas.items())
    return {
        "valor": f"Anexo: filas completadas hasta el mínimo por fondo ({detalle})",
        "tipo": "anexo",
        "inicio": 0,
        "confianza": "baja",
        "verificacion": "R7",
    }


def recortar_a_presupuesto(markdown: str, minutos) -> str:
    """One trim of prose and annex rows. ``READING_TRIM=0`` leaves the guide.

    Headings, fenced commands and numbered steps stay. If the text is still
    over the budget, the caller records the existing reading warning.
    """
    texto = markdown or ""
    if os.environ.get("READING_TRIM", "1") == "0":
        return texto
    texto = una_sola_nota_de_anexo(texto)
    medida = medir_lectura(texto, minutos)
    if not medida.get("excede"):
        return texto
    cuerpo, anexo = partir_anexo(texto)
    if medida.get("excede_cuerpo"):
        cuerpo = _recortar_prosa(cuerpo, int(medida.get("palabras_max") or 0))
    if medida.get("excede_anexo") and anexo:
        anexo = _recortar_anexo(anexo, int(medida.get("anexo_max") or 0))
    if anexo:
        return una_sola_nota_de_anexo(cuerpo.rstrip() + "\n\n" + anexo.strip() + "\n")
    return una_sola_nota_de_anexo(cuerpo)


def hallazgo_lectura(medida: dict) -> Optional[dict]:
    """Medium finding. The quality gate blocks only on high confidence."""
    if not medida or not medida.get("excede"):
        return None
    return {
        "valor": (
            f"{medida.get('duracion', 0)} min: {medida.get('palabras', 0)} palabras de lectura "
            f"(presupuesto {medida.get('palabras_max', 0)}, "
            f"{medida.get('palabras_por_minuto', 0)} palabras/min) "
            f"y anexo de {medida.get('palabras_anexo', 0)} "
            f"(tope {medida.get('anexo_max', 0)})"
        ),
        "tipo": "lectura",
        "inicio": 0,
        "confianza": "media",
        "verificacion": "R1",
    }
