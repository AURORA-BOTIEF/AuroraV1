"""Final polish of a lab guide: empty tail sections and demo wording in a practice.

Every pass is a deterministic text change that never blocks generation.

* ``LAB_TAIL_FIX=0`` leaves empty trailing headings alone.
* ``PRACTICE_NO_DEMO=0`` leaves "demostracion" and "Demo" wording in a practice.
"""
from __future__ import annotations

import os
import re
from typing import Iterable, Optional

_ENCABEZADO_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_PASO_RE = re.compile(r"^###\s+(?:Paso|Step)\s+\d+\s*[.:]?\s*(.*)$", re.IGNORECASE)
_RESUMEN_CLAVES = ("resumen", "summary")
_RECURSOS_CLAVES = (
    "recursos adicionales",
    "recursos",
    "additional resources",
    "resources",
    "referencias",
    "references",
)


def _clave(titulo: str) -> str:
    return re.sub(r"\s+", " ", (titulo or "").strip().lower().rstrip(":"))


def _es_valla(linea: str) -> bool:
    return linea.lstrip().startswith("```")


def _encabezados(lineas: list) -> list:
    """(indice, nivel, titulo) of every heading outside a fenced block."""
    salida = []
    en_valla = False
    for indice, linea in enumerate(lineas):
        if _es_valla(linea):
            en_valla = not en_valla
            continue
        if en_valla:
            continue
        coincidencia = _ENCABEZADO_RE.match(linea)
        if coincidencia:
            salida.append((indice, len(coincidencia.group(1)), coincidencia.group(2)))
    return salida


def _pasos(lineas: list) -> list:
    pasos = []
    for _indice, nivel, titulo in _encabezados(lineas):
        if nivel != 3:
            continue
        coincidencia = _PASO_RE.match("### " + titulo)
        if coincidencia and coincidencia.group(1).strip():
            pasos.append(coincidencia.group(1).strip())
    return pasos


def _resumen_de_pasos(pasos: list, hay_validacion: bool, en_espanol: bool, es_demo: bool) -> str:
    if not pasos:
        return ""
    lista = "\n".join(f"- {paso}" for paso in pasos[:8])
    if en_espanol:
        intro = (
            "En esta demostración se presentaron los pasos siguientes:"
            if es_demo
            else "En esta práctica completaste los pasos siguientes:"
        )
        cierre = (
            "Revisa la sección Validación y Pruebas para confirmar que cada resultado "
            "coincide con lo esperado."
            if hay_validacion
            else ""
        )
    else:
        intro = (
            "This demonstration covered the following steps:"
            if es_demo
            else "In this practice you completed the following steps:"
        )
        cierre = (
            "Review the Validation & Testing section to confirm that each result "
            "matches what is expected."
            if hay_validacion
            else ""
        )
    cuerpo = f"{intro}\n\n{lista}"
    if cierre:
        cuerpo += f"\n\n{cierre}"
    return cuerpo


def _es_hoja_vacia(lineas: list, encabezados: list, posicion: int) -> bool:
    indice, nivel, _titulo = encabezados[posicion]
    fin = encabezados[posicion + 1][0] if posicion + 1 < len(encabezados) else len(lineas)
    if posicion + 1 < len(encabezados) and encabezados[posicion + 1][1] > nivel:
        return False
    return not any(linea.strip() for linea in lineas[indice + 1:fin])


def completar_cola_vacia(
    markdown: str, en_espanol: bool = True, es_demo: bool = False
) -> tuple:
    """Fill an empty ``## Resumen`` from the lab's own steps; drop other empty tail headings.

    Only the closing part of the guide is touched: the summary heading and the
    headings after it, plus an empty resources heading anywhere. When the guide
    has no steps to summarise, the empty summary is dropped as well. Returns
    ``(texto, info)`` where ``info`` lists what changed.
    """
    texto = markdown or ""
    info = {"resumen_completado": False, "encabezados_eliminados": []}
    if os.environ.get("LAB_TAIL_FIX", "1") == "0" or not texto.strip():
        return texto, info
    lineas = texto.split("\n")
    hay_validacion = any(
        _clave(titulo) in ("validación y pruebas", "validacion y pruebas", "validation & testing", "validation and testing")
        for _i, _n, titulo in _encabezados(lineas)
    )
    pasos = _pasos(lineas)
    for _vuelta in range(8):
        encabezados = _encabezados(lineas)
        inicio_cola = None
        for indice, nivel, titulo in encabezados:
            if _clave(titulo) in _RESUMEN_CLAVES and nivel == 2:
                inicio_cola = indice
        cambiado = False
        for posicion in range(len(encabezados) - 1, -1, -1):
            indice, nivel, titulo = encabezados[posicion]
            clave = _clave(titulo)
            en_cola = inicio_cola is not None and indice >= inicio_cola
            if nivel == 1 or not (en_cola or clave in _RECURSOS_CLAVES):
                continue
            if not _es_hoja_vacia(lineas, encabezados, posicion):
                continue
            if clave in _RESUMEN_CLAVES and nivel == 2:
                cuerpo = _resumen_de_pasos(pasos, hay_validacion, en_espanol, es_demo)
                if cuerpo:
                    lineas[indice + 1:indice + 1] = ["", cuerpo, ""]
                    info["resumen_completado"] = True
                    cambiado = True
                    break
            fin = encabezados[posicion + 1][0] if posicion + 1 < len(encabezados) else len(lineas)
            del lineas[indice:fin]
            info["encabezados_eliminados"].append(titulo)
            cambiado = True
            break
        if not cambiado:
            break
    nuevo = "\n".join(lineas).rstrip() + "\n"
    nuevo = re.sub(r"\n{3,}", "\n\n", nuevo)
    if nuevo.rstrip() == texto.rstrip():
        return texto, info
    return nuevo, info


# --- Demo wording in a practice -------------------------------------------------

_NOMBRE_DEMO_RES = [
    # "Agente SharePoint Demo CIBEST", "Agente_Demo_Ventas"
    (re.compile(r"(?<=\w)([ _])Demo(?=[ _][A-ZÁÉÍÓÚÑ0-9])"), ""),
    # "Demo_Fondos.xlsx"
    (re.compile(r"\bDemo_(?=\w)"), ""),
    # "Agente Demo" before a closing quote, backtick, dash or end of line
    (re.compile(r"(?<=\w) Demo(?=\s*[–—]|[`\"»”’)\]\*]|\s*$)", re.MULTILINE), ""),
]

_PALABRAS_DEMO_ES = [
    (re.compile(r"\bdemostraciones\b", re.IGNORECASE), "prácticas"),
    # A capitalised "Demostración:" / "Demo:" is another lab's title; lowercase is prose.
    (re.compile(r"\b[Dd]emostraci[oó]n\b(?!\s*:)|\bdemostraci[oó]n\b|\bDEMOSTRACI[OÓ]N\b(?!\s*:)"), "práctica"),
    (re.compile(r"\bdemo\b"), "práctica"),
]
_PALABRAS_DEMO_EN = [
    (re.compile(r"\bdemonstrations\b", re.IGNORECASE), "practices"),
    (re.compile(r"\b[Dd]emonstration\b(?!\s*:)|\bdemonstration\b|\bDEMONSTRATION\b(?!\s*:)"), "practice"),
]


def _conservar_mayuscula(original: str, nuevo: str) -> str:
    if original.isupper() and len(original) > 1:
        return nuevo.upper()
    if original[:1].isupper():
        return nuevo[:1].upper() + nuevo[1:]
    return nuevo


def _sustituir(patron: re.Pattern, nuevo: str, texto: str) -> tuple:
    cambios = 0

    def cambiar(coincidencia: re.Match) -> str:
        nonlocal cambios
        cambios += 1
        return _conservar_mayuscula(coincidencia.group(0), nuevo)

    return patron.sub(cambiar, texto), cambios


_LENGUAJES_DE_TEXTO = ("text", "txt", "markdown", "md", "plaintext", "plain")


def _por_tramos(texto: str) -> list:
    """Split into (en_valla, trozo) so wording changes skip fenced commands.

    A fence whose language is plain text (what the learner types or pastes) counts
    as prose.
    """
    tramos = []
    actual: list = []
    en_valla = False
    for linea in texto.split("\n"):
        if _es_valla(linea):
            if actual and not en_valla:
                tramos.append((False, "\n".join(actual)))
                actual = []
            actual.append(linea)
            if en_valla:
                tramos.append((True, "\n".join(actual)))
                actual = []
            en_valla = not en_valla
            continue
        actual.append(linea)
    if actual:
        tramos.append((en_valla, "\n".join(actual)))
    return tramos


def normalizar_practica(markdown: str, es_demo: bool = False) -> tuple:
    """A practice does not call itself a demonstration and no name carries ``Demo``.

    A demo is returned unchanged. A title written as ``Demo: ...`` or
    ``Demostración: ...`` (another lab's title) keeps its colon form. Returns
    ``(texto, cambios)``. ``PRACTICE_NO_DEMO=0`` disables it.
    """
    texto = markdown or ""
    if es_demo or os.environ.get("PRACTICE_NO_DEMO", "1") == "0" or not texto.strip():
        return texto, 0
    cambios = 0
    for patron, nuevo in _NOMBRE_DEMO_RES:
        texto, n = patron.subn(nuevo, texto)
        cambios += n
    tramos = []
    for en_valla, trozo in _por_tramos(texto):
        primera = trozo.split("\n", 1)[0].strip().lstrip("`").strip().lower()
        es_texto = en_valla and primera in _LENGUAJES_DE_TEXTO
        if not en_valla or es_texto:
            for patron, nuevo in _PALABRAS_DEMO_ES + _PALABRAS_DEMO_EN:
                trozo, n = _sustituir(patron, nuevo, trozo)
                cambios += n
        tramos.append(trozo)
    return "\n".join(tramos), cambios


_REFERENCIA_RE = re.compile(
    r"(?i)(\b(?:laboratorio|lab|practice|pr[aá]ctica)\s+)(\d{2}-\d{2}-\d{2})(\s*\()(?:Demo|Demostraci[oó]n)(\s*:)"
)


def corregir_referencias_a_practicas(markdown: str, practicas: Iterable[str]) -> tuple:
    """``laboratorio 03-00-02 (Demo: X)`` becomes ``(Práctica: X)`` when 03-00-02 is a practice."""
    texto = markdown or ""
    ids = {str(p) for p in (practicas or [])}
    if not ids or os.environ.get("PRACTICE_NO_DEMO", "1") == "0":
        return texto, 0
    cambios = 0

    def cambiar(coincidencia: re.Match) -> str:
        nonlocal cambios
        if coincidencia.group(2) not in ids:
            return coincidencia.group(0)
        cambios += 1
        return (
            coincidencia.group(1)
            + coincidencia.group(2)
            + coincidencia.group(3)
            + "Práctica"
            + coincidencia.group(4)
        )

    return _REFERENCIA_RE.sub(cambiar, texto), cambios


def pulir_laboratorio(
    markdown: str,
    es_demo: bool,
    en_espanol: bool = True,
    practicas: Optional[Iterable[str]] = None,
) -> tuple:
    """Run the three passes in order. Returns ``(texto, informe)``; never raises."""
    informe = {"cola": {}, "practica_cambios": 0, "referencias": 0}
    texto = markdown or ""
    try:
        texto, informe["practica_cambios"] = normalizar_practica(texto, es_demo=es_demo)
        texto, informe["referencias"] = corregir_referencias_a_practicas(texto, practicas or [])
        texto, informe["cola"] = completar_cola_vacia(texto, en_espanol=en_espanol, es_demo=es_demo)
    except Exception as exc:  # pragma: no cover - a polish error must not stop a lab
        informe["error"] = str(exc)
        return markdown or "", informe
    return texto, informe