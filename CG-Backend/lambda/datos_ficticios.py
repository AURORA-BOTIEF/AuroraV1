"""Downloadable files from a lab's fictitious-data appendix (25/12/2026).

Labs describe their sample material in "### Anexo (datos ficticios)": a heading
names the file in «…» and the table, code block or text under it is its
content, for example::

    #### Libro «Cierre semanal de muestra.xlsx» — tabla «GeneracionSemanal»

    | Día | Generación (MWh) |
    |---|---:|
    | lunes | 120 |

``extraer_archivos(md)`` turns each such heading into a real file: a workbook
for .xlsx (one sheet, named after «tabla» when given), CSV for .csv, and plain
text for .txt/.md/.json/.yaml/.csv without a table. ``enlazar_descargas(md,
archivos, carpeta)`` adds a download link under each heading. The GitHub
publisher puts the files in ``CapituloXX/datos/``. ``LAB_DATA_FILES=0`` turns
the whole step off. Nothing here calls a model: the files hold exactly what
the guide shows.
"""

from __future__ import annotations

import csv
import io
import os
import re
import unicodedata
import zipfile
from xml.sax.saxutils import escape

_ANEXO_RE = re.compile(
    r"^(?P<nivel>#{2,4})\s+(?:Anexo|Ap[ée]ndice|Appendix|Annex)\b[^\n]*\n", re.IGNORECASE | re.MULTILINE
)
_ENCABEZADO_RE = re.compile(r"^(?P<nivel>#{1,6})\s+(?P<texto>.+?)\s*$", re.MULTILINE)
_NOMBRE_RE = re.compile(r"[«\"“`]([^«»\"“”`]+?\.(xlsx|csv|txt|md|json|ya?ml))[»\"”`]", re.IGNORECASE)
_HOJA_RE = re.compile(r"(?:tabla|hoja|sheet|table)\s+[«\"“`]([^«»\"“”`]+)[»\"”`]", re.IGNORECASE)
# A whole line in bold works as a subheading: «**Libro `Generacion_demo.xlsx`:**»
# (run 11, 25/12/2026). ``LAB_DATA_BOLD_LABELS=0`` reads subheadings only.
_ETIQUETA_RE = re.compile(r"^\*\*(?P<texto>[^*\n]+?)\*\*\s*:?\s*$", re.MULTILINE)
_BLOQUE_RE = re.compile(r"```[^\n]*\n(.*?)\n\s*```", re.DOTALL)
_MAX_ARCHIVOS = 12
_MAX_BYTES = 200_000


def activo() -> bool:
    return os.environ.get("LAB_DATA_FILES", "1") != "0"


def _seccion_anexo(md: str) -> tuple[int, int] | None:
    """Start and end of the appendix: up to the next heading at its level or above."""
    m = _ANEXO_RE.search(md or "")
    if not m:
        return None
    nivel = len(m.group("nivel"))
    for siguiente in _ENCABEZADO_RE.finditer(md, m.end()):
        if len(siguiente.group("nivel")) <= nivel:
            return m.start(), siguiente.start()
    return m.start(), len(md)


def _tabla(texto: str) -> list[list[str]] | None:
    filas = []
    for linea in texto.splitlines():
        linea = linea.strip()
        if not (linea.startswith("|") and linea.endswith("|")):
            if filas:
                break
            continue
        celdas = [c.strip() for c in linea.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) for c in celdas if c):
            continue
        filas.append([re.sub(r"\*\*|__", "", c) for c in celdas])
    return filas if len(filas) >= 2 else None


def _texto_plano(texto: str) -> str:
    bloque = _BLOQUE_RE.search(texto)
    if bloque:
        return bloque.group(1).strip() + "\n"
    lineas = [l for l in texto.strip().splitlines() if not l.strip().startswith("|")]
    plano = "\n".join(lineas).strip()
    return (plano + "\n") if plano else ""


def nombre_seguro(nombre: str) -> str:
    """A file name that works on GitHub, Windows and in a URL path segment."""
    base = unicodedata.normalize("NFC", nombre).strip()
    base = re.sub(r'[\\/:*?"<>|]+', "-", base)
    return re.sub(r"\s+", " ", base)[:120]


def _numero(valor: str):
    limpio = valor.replace("\u00a0", " ").strip()
    if re.fullmatch(r"-?\d+", limpio):
        return int(limpio)
    if re.fullmatch(r"-?\d+[.,]\d+", limpio):
        return float(limpio.replace(",", "."))
    return None


def xlsx_de_tabla(filas: list[list[str]], hoja: str = "Hoja1") -> bytes:
    """A minimal, valid .xlsx (one sheet, inline strings, numbers as numbers)."""
    hoja = re.sub(r"[\[\]:*?/\\]", "", hoja or "Hoja1")[:31] or "Hoja1"

    def columna(i: int) -> str:
        letras = ""
        i += 1
        while i:
            i, resto = divmod(i - 1, 26)
            letras = chr(65 + resto) + letras
        return letras

    xml_filas = []
    for r, fila in enumerate(filas, 1):
        celdas = []
        for c, valor in enumerate(fila):
            ref = f"{columna(c)}{r}"
            numero = _numero(valor) if r > 1 else None
            if numero is not None:
                celdas.append(f'<c r="{ref}"><v>{numero}</v></c>')
            else:
                celdas.append(f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{escape(valor)}</t></is></c>')
        xml_filas.append(f'<row r="{r}">{"".join(celdas)}</row>')
    hoja_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(xml_filas)}</sheetData></worksheet>'
    )
    archivos = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '</Types>'
        ),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            'officeDocument" Target="xl/workbook.xml"/></Relationships>'
        ),
        "xl/workbook.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets><sheet name="{escape(hoja)}" sheetId="1" r:id="rId1"/></sheets></workbook>'
        ),
        "xl/_rels/workbook.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            'worksheet" Target="worksheets/sheet1.xml"/></Relationships>'
        ),
        "xl/worksheets/sheet1.xml": hoja_xml,
    }
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as z:
        for ruta, contenido in archivos.items():
            z.writestr(ruta, contenido)
    return salida.getvalue()


def _csv_de_tabla(filas: list[list[str]]) -> bytes:
    salida = io.StringIO()
    csv.writer(salida, lineterminator="\n").writerows(filas)
    return ("\ufeff" + salida.getvalue()).encode("utf-8")


def extraer_archivos(md: str) -> list[dict]:
    """Files declared in the appendix: [{"nombre", "contenido" (bytes), "encabezado"}]."""
    if not activo():
        return []
    tramo = _seccion_anexo(md or "")
    if not tramo:
        return []
    inicio, fin = tramo
    anexo = md[inicio:fin]
    encabezados = list(_ENCABEZADO_RE.finditer(anexo))[1:]
    if os.environ.get("LAB_DATA_BOLD_LABELS") != "0":
        encabezados = sorted(encabezados + list(_ETIQUETA_RE.finditer(anexo)), key=lambda m: m.start())
    archivos: list[dict] = []
    vistos: set[str] = set()
    for i, enc in enumerate(encabezados):
        nombre_m = _NOMBRE_RE.search(enc.group("texto"))
        if not nombre_m:
            continue
        nombre = nombre_seguro(nombre_m.group(1))
        if nombre.lower() in vistos:
            continue
        cuerpo = anexo[enc.end(): encabezados[i + 1].start() if i + 1 < len(encabezados) else len(anexo)]
        extension = nombre_m.group(2).lower()
        filas = _tabla(cuerpo)
        if extension == "xlsx":
            if not filas:
                continue
            hoja_m = _HOJA_RE.search(enc.group("texto"))
            contenido = xlsx_de_tabla(filas, hoja_m.group(1) if hoja_m else "Hoja1")
        elif extension == "csv" and filas:
            contenido = _csv_de_tabla(filas)
        else:
            texto = _texto_plano(cuerpo)
            if not texto:
                continue
            contenido = texto.encode("utf-8")
        if len(contenido) > _MAX_BYTES:
            continue
        vistos.add(nombre.lower())
        archivos.append({"nombre": nombre, "contenido": contenido, "encabezado": enc.group(0)})
        if len(archivos) >= _MAX_ARCHIVOS:
            break
    return archivos


def enlazar_descargas(md: str, archivos: list[dict], carpeta_url: str, en_espanol: bool = True) -> str:
    """Add «Descargar: [nombre](carpeta/nombre)» under each file's heading."""
    if not archivos:
        return md
    from urllib.parse import quote

    salida = md
    for archivo in archivos:
        enlace = f"{carpeta_url.rstrip('/')}/{quote(archivo['nombre'])}"
        etiqueta = "Descargar" if en_espanol else "Download"
        linea = f"\n\n{etiqueta}: [{archivo['nombre']}]({enlace})\n"
        if enlace in salida:
            continue
        salida = salida.replace(archivo["encabezado"], archivo["encabezado"].rstrip("\n") + linea, 1)
    return salida
