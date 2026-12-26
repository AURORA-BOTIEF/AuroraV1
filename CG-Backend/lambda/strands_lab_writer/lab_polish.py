"""Final polish of a lab guide: empty tail sections and demo wording in a practice.

Every pass is a deterministic text change that never blocks generation.

* ``LAB_TAIL_FIX=0`` leaves empty trailing headings alone.
* ``PRACTICE_NO_DEMO=0`` leaves "demostracion" and "Demo" wording in a practice.
* ``LAB_RESOURCES_SECTION=0`` does not add the ``## Recursos Adicionales`` section.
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


# --- Neutral token phrase in prose ----------------------------------------------

_FRASE_NEUTRA = "Verificar con el instructor / Verify with the instructor"
_NEUTRO_AL_FINAL_RE = re.compile(
    r"[ \t]*[\(\[]?" + re.escape(_FRASE_NEUTRA) + r"[\)\]]?(?=[ \t]*[.;:]?[ \t]*$)"
)


def quitar_frase_neutra_en_prosa(markdown: str) -> tuple:
    """Drop the bilingual neutral phrase when it ends a prose line.

    The token pass writes "Verificar con el instructor / Verify with the
    instructor" for any blank it cannot fill. Alone on a line or in a table
    cell it still says something; glued to the end of a sentence it reads as
    a stray fragment. ``LAB_NEUTRAL_IN_PROSE=1`` keeps it. Returns
    ``(texto, cambios)``.
    """
    texto = markdown or ""
    if os.environ.get("LAB_NEUTRAL_IN_PROSE", "0") == "1" or _FRASE_NEUTRA not in texto:
        return texto, 0
    salida = []
    cambios = 0
    en_valla = False
    for linea in texto.split("\n"):
        if _es_valla(linea):
            en_valla = not en_valla
        limpia = linea.strip()
        if (
            not en_valla
            and _FRASE_NEUTRA in linea
            and not limpia.startswith("|")
            and limpia.lstrip("-*> ").strip(" .") != _FRASE_NEUTRA
        ):
            nueva = _NEUTRO_AL_FINAL_RE.sub("", linea).rstrip()
            if nueva != linea.rstrip():
                nueva = nueva.rstrip(" ,;:")
                if nueva and nueva[-1] not in ".!?)»”":
                    nueva += "."
                cambios += 1
                linea = nueva
        salida.append(linea)
    return "\n".join(salida), cambios


# --- Empty annex heading ------------------------------------------------------

_ANEXO_TITULO_RE = re.compile(
    r"^(#{2,6})\s+(?:\*\*)?(?:anexos?|annex(?:es)?)\b[^\n]*$", re.IGNORECASE
)


def quitar_subtitulos_vacios_del_anexo(markdown: str) -> tuple:
    """Drop annex subheadings with nothing under them.

    The ninth THOR run (24/12/2026) left «#### Ficha para el agente — Cierre
    semanal» and «#### Hilo y transcripción de muestra» with no content: the
    writer named the material and never wrote it. A subheading is empty when no
    text, table or code sits under it before the next heading of the same or a
    higher level. Only headings inside an annex are touched. Run it before
    ``quitar_anexo_vacio`` so an annex left with nothing is dropped too.
    ``LAB_KEEP_EMPTY_ANNEX=1`` keeps them. Returns ``(texto, cambios)``.
    """
    texto = markdown or ""
    if os.environ.get("LAB_KEEP_EMPTY_ANNEX") == "1" or not re.search(r"(?im)^#{2,6}\s+(?:\*\*)?ann?ex", texto):
        return texto, 0
    lineas = texto.split("\n")
    encabezados = []  # (indice, nivel) fuera de vallas
    en_valla = False
    for i, linea in enumerate(lineas):
        if _es_valla(linea):
            en_valla = not en_valla
            continue
        if en_valla:
            continue
        m = re.match(r"^(#{1,6})\s", linea.strip())
        if m:
            encabezados.append((i, len(m.group(1))))
    borrar = set()
    nivel_anexo = None
    for pos, (i, nivel) in enumerate(encabezados):
        if _ANEXO_TITULO_RE.match(lineas[i].strip()):
            nivel_anexo = nivel
            continue
        if nivel_anexo is None or nivel <= nivel_anexo:
            nivel_anexo = None
            continue
        # Content before the next heading of the same or a higher level.
        fin = len(lineas)
        for j, otro in encabezados[pos + 1:]:
            if otro <= nivel:
                fin = j
                break
        cuerpo = [
            l for l in lineas[i + 1:fin]
            if l.strip() and not re.match(r"^#{1,6}\s", l.strip())
        ]
        if not cuerpo:
            borrar.add(i)
    if not borrar:
        return texto, 0
    salida = [l for i, l in enumerate(lineas) if i not in borrar]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(salida)), len(borrar)


def quitar_anexo_vacio(markdown: str) -> tuple:
    """Drop an annex heading with nothing under it.

    Lab 1 of the sixth THOR run (23/12/2026) had «### Anexo (datos ficticios)»
    followed directly by the next section. A heading counts as empty when no
    text, table or code sits under it before the next heading of the same or a
    higher level; one subheading with content is enough to keep it.
    ``LAB_KEEP_EMPTY_ANNEX=1`` keeps it. Returns ``(texto, cambios)``.
    """
    texto = markdown or ""
    if os.environ.get("LAB_KEEP_EMPTY_ANNEX") == "1" or not re.search(r"(?im)^#{2,6}\s+(?:\*\*)?ann?ex", texto):
        return texto, 0
    lineas = texto.split("\n")
    borrar = set()
    en_valla = False
    for i, linea in enumerate(lineas):
        if _es_valla(linea):
            en_valla = not en_valla
            continue
        if en_valla:
            continue
        m = _ANEXO_TITULO_RE.match(linea.strip())
        if not m:
            continue
        nivel = len(m.group(1))
        vacio = True
        for siguiente in lineas[i + 1:]:
            limpia = siguiente.strip()
            if not limpia:
                continue
            otro = re.match(r"^(#{1,6})\s", limpia)
            if otro and len(otro.group(1)) <= nivel:
                break
            if otro:
                continue  # a subheading alone is not content
            vacio = False
            break
        if vacio:
            borrar.add(i)
    if not borrar:
        return texto, 0
    salida = []
    for i, linea in enumerate(lineas):
        if i in borrar:
            # also drop one blank line left behind
            if salida and not salida[-1].strip() and i + 1 < len(lineas) and not lineas[i + 1].strip():
                salida.pop()
            continue
        salida.append(linea)
    return "\n".join(salida), len(borrar)


# --- Additional resources -----------------------------------------------------

_MAX_RECURSOS = 3
_ENLACE_MD_RE = re.compile(r"\[([^\]\n]{2,160})\]\((https?://[^)\s]+)\)")
_URL_RE = re.compile(r"https?://[^\s)\]>»\"'`,;]+")
_HOST_DOC_RE = re.compile(
    r"^https?://(?:[\w-]+\.)*(?:learn\.microsoft\.com|support\.microsoft\.com|"
    r"adoption\.microsoft\.com|docs\.[\w.-]+|developer\.[\w.-]+|[\w-]+\.readthedocs\.io|"
    r"[\w.-]+/docs?/)",
    re.IGNORECASE,
)


def _es_enlace_de_documentacion(url: str) -> bool:
    return bool(_HOST_DOC_RE.match(url or "")) or "/docs/" in (url or "").lower()


def _limpiar_url(url: str) -> str:
    return (url or "").rstrip(".:")


def _titulo_de_url(url: str) -> str:
    ruta = re.sub(r"^https?://", "", url).split("?")[0].split("#")[0].rstrip("/")
    partes = [p for p in ruta.split("/") if p and not re.fullmatch(r"[a-z]{2}-[a-z]{2}", p)]
    ultimo = partes[-1] if len(partes) > 1 else partes[0] if partes else url
    return re.sub(r"[-_]+", " ", ultimo).strip().capitalize() or url


def _enlaces_del_texto(texto: str) -> list:
    """(title, url) of documentation links the text already cites, in order."""
    vistos = []
    for titulo, url in _ENLACE_MD_RE.findall(texto or ""):
        vistos.append((titulo.strip(), _limpiar_url(url)))
    sin_md = _ENLACE_MD_RE.sub(" ", texto or "")
    for url in _URL_RE.findall(sin_md):
        url = _limpiar_url(url)
        vistos.append((_titulo_de_url(url), url))
    return [(t, u) for t, u in vistos if _es_enlace_de_documentacion(u)]


def _enlaces_del_catalogo(texto: str) -> list:
    """Official doc pages of the Copilot catalog features the lab names."""
    try:
        from copilot_currency import cargar_catalogo
        features = (cargar_catalogo() or {}).get("features") or []
    except Exception:
        return []
    plegado = (texto or "").casefold()
    salida = []
    for feature in features:
        url = feature.get("doc_url") or ""
        if not url or feature.get("status") not in (None, "available", "preview"):
            continue
        nombres = [feature.get("canonical_name") or ""] + list(feature.get("aliases") or [])
        if any(n and n.casefold() in plegado for n in nombres):
            salida.append((feature.get("doc_title") or feature.get("canonical_name") or url, url))
    return salida


def asegurar_recursos_adicionales(
    markdown: str, en_espanol: bool = True, texto_temario: str = ""
) -> tuple:
    """Make sure the guide ends with ``## Recursos Adicionales`` (LPI-010 section 11).

    A resources heading at another level is promoted to H2. Otherwise up to three
    documentation links are listed: links the lab already cites first, then the
    official pages of the Copilot features it names, then links in the syllabus.
    No link is invented: with no source, nothing is added. Returns
    ``(texto, info)``.
    """
    texto = markdown or ""
    info = {"accion": None, "enlaces": 0}
    if os.environ.get("LAB_RESOURCES_SECTION", "1") == "0" or not texto.strip():
        return texto, info
    lineas = texto.split("\n")
    for indice, nivel, titulo in _encabezados(lineas):
        if _clave(titulo) in ("recursos adicionales", "additional resources"):
            if nivel == 2:
                return texto, info
            lineas[indice] = "## " + ("Recursos Adicionales" if en_espanol else "Additional Resources")
            info["accion"] = "promovido"
            return "\n".join(lineas), info
    candidatos = (
        _enlaces_del_texto(texto)
        + _enlaces_del_catalogo(texto)
        + _enlaces_del_texto(texto_temario)
    )
    elegidos = []
    vistos = set()
    for titulo, url in candidatos:
        clave = url.rstrip("/").lower()
        if clave in vistos:
            continue
        vistos.add(clave)
        elegidos.append((titulo, url))
        if len(elegidos) >= _MAX_RECURSOS:
            break
    if not elegidos:
        return texto, info
    encabezado = "## Recursos Adicionales" if en_espanol else "## Additional Resources"
    cuerpo = "\n".join(f"- [{t}]({u})" for t, u in elegidos)
    nuevo = texto.rstrip() + "\n\n" + encabezado + "\n\n" + cuerpo + "\n"
    info.update(accion="agregado", enlaces=len(elegidos))
    return nuevo, info


def pulir_laboratorio(
    markdown: str,
    es_demo: bool,
    en_espanol: bool = True,
    practicas: Optional[Iterable[str]] = None,
    texto_temario: str = "",
) -> tuple:
    """Run the polish passes in order. Returns ``(texto, informe)``; never raises."""
    informe = {"cola": {}, "practica_cambios": 0, "referencias": 0, "recursos": {}}
    texto = markdown or ""
    try:
        texto, informe["practica_cambios"] = normalizar_practica(texto, es_demo=es_demo)
        texto, informe["referencias"] = corregir_referencias_a_practicas(texto, practicas or [])
        texto, informe["cola"] = completar_cola_vacia(texto, en_espanol=en_espanol, es_demo=es_demo)
        texto, informe["anexo_vacio"] = quitar_anexo_vacio(texto)
        texto, informe["recursos"] = asegurar_recursos_adicionales(
            texto, en_espanol=en_espanol, texto_temario=texto_temario
        )
    except Exception as exc:  # pragma: no cover - a polish error must not stop a lab
        informe["error"] = str(exc)
        return markdown or "", informe
    return texto, informe