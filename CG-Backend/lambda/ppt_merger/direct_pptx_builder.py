"""PPTX directo desde la estructura del curso (sin pasar por HTML).

La estructura (``infographics/infographic_structure.json``) ya trae el curso completo:
portada, propiedad intelectual, descripción, objetivos, prerrequisitos, audiencia,
temario, presentación del grupo, portadillas de capítulo, títulos de lección,
diapositivas de desarrollo, prácticas, resumen del capítulo, referencias, glosario y
cierre. Este módulo dibuja cada tipo con python-pptx y la identidad de Netec, sin la
conversión HTML→PPTX (fuente de los errores de exportación).

Identidad visual
    - Logo oficial: ``s3://<bucket>/logo/LogoNetec.png`` (el mismo que usa la ruta HTML).
    - Imágenes de apoyo de la introducción: ``logo/Assets/*`` (Portada, Objetivos...).
    - Colores: azul y turquesa medidos en los píxeles del logo oficial (#0040A0,
      #0098A8) más el ámbar de acento (#FFC000) que ya usan las diapositivas HTML.
      En el repositorio no hay un manual de marca; si existe uno oficial, basta con
      cambiar ``MARCA``.

Uso::

    pptx_bytes = build_pptx_from_structure(structure, s3_client=s3, bucket=bucket)
"""

from __future__ import annotations

import io
import logging
import math
import os
import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import unquote, urlparse

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Identidad visual
# ---------------------------------------------------------------------------

def _rgb(hex_color: str) -> RGBColor:
    return RGBColor.from_string(hex_color.lstrip("#").upper())


MARCA = {
    "azul": "#0040A0",        # azul del logotipo Netec
    "turquesa": "#0098A8",    # turquesa del isotipo Netec
    "ambar": "#FFC000",       # acento de las diapositivas Netec actuales
    "noche": "#0B1F44",       # fondo oscuro de portadas y portadillas
    "tinta": "#1F2937",       # texto principal
    "gris": "#5B6575",        # texto secundario
    "linea": "#DDE3EC",
    "fondo": "#F4F7FB",
    "tinte_azul": "#E8EEF9",
    "tinte_turquesa": "#E3F4F6",
    "blanco": "#FFFFFF",
    "codigo_fondo": "#0F172A",
    "codigo_texto": "#E2E8F0",
}
FUENTE = "Segoe UI"
FUENTE_TITULO = "Segoe UI Semibold"
FUENTE_CODIGO = "Consolas"

LOGO_KEY = "logo/LogoNetec.png"
ASSETS = {
    "portada": "logo/Assets/Portada.jpg",
    "descripcion": "logo/Assets/Descripcion_Curso.jpg",
    "objetivos": "logo/Assets/Objetivos.jpg",
    "prerrequisitos": "logo/Assets/Prerrequisitos.png",
    "audiencia": "logo/Assets/Audiencia.png",
    "presentacion": "logo/Assets/Presentacion.png",
    "propiedad": "logo/Assets/Propiedad_Intelectual.png",
    "resumen": "logo/Assets/Resumen_Capitulo.png",
    "reloj": "logo/Assets/Reloj.png",
    "gracias": "logo/Assets/Gracias.png",
}

ANCHO = 13.333
ALTO = 7.5
MARGEN = 0.6
TOPE_CONTENIDO = 1.75      # bajo el título
PIE = 0.55                 # franja inferior reservada al pie
TAMANOS_CUERPO = (22, 20, 18, 16, 14)

Loader = Callable[[str], Optional[bytes]]


# ---------------------------------------------------------------------------
# Utilidades de texto
# ---------------------------------------------------------------------------

_NEGRITA_RE = re.compile(r"\*\*(.+?)\*\*")
_URL_RE = re.compile(r"https?://[^\s)\]>]+")


def _limpiar(texto: Any) -> str:
    s = "" if texto is None else str(texto)
    s = re.sub(r"<[^>]+>", "", s)
    s = s.replace("`", "")
    s = re.sub(r"^\s*\[\s?[xX ]?\s?\]\s*", "", s)  # casillas de verificación del lab
    return re.sub(r"\s+", " ", s).strip()


_URL_EN_TITULO_RE = re.compile(
    r"\s*(?:\b(?:en|in|at|desde|from|via)\s+)?https?://[^\s,;)]+",
    re.IGNORECASE,
)


def _titulo_sin_urls(texto: Any) -> str:
    """A title never shows a raw URL.

    "…uso de Copilot en https://m365.cloud.microsoft/, Copilot en Outlook…" comes
    from the syllabus wording; the header keeps "…uso de Copilot, Copilot en Outlook…".
    """
    t = re.sub(r"\[([^\]\n]+)\]\(\s*https?://[^)]*\)", r"\1", _limpiar(texto))
    t = _URL_EN_TITULO_RE.sub("", t)
    t = re.sub(r"\s+([,.;:])", r"\1", t)
    t = re.sub(r",\s*,", ",", t)
    return re.sub(r"\s{2,}", " ", t).strip(" ,;:")


def _segmentos(texto: str) -> List[Tuple[str, bool, Optional[str]]]:
    """Divide en (texto, negrita, url) a partir de **negrita** y URLs."""
    salida: List[Tuple[str, bool, Optional[str]]] = []
    pos = 0
    for m in _NEGRITA_RE.finditer(texto):
        if m.start() > pos:
            salida.extend(_con_urls(texto[pos:m.start()], False))
        salida.extend(_con_urls(m.group(1), True))
        pos = m.end()
    if pos < len(texto):
        salida.extend(_con_urls(texto[pos:], False))
    return [s for s in salida if s[0]]


# "[texto](url)" se dibuja como el texto con el enlace, nunca con los corchetes.
_ENLACE_O_URL_RE = re.compile(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)|https?://[^\s)\]>]+")


def _con_urls(texto: str, negrita: bool) -> List[Tuple[str, bool, Optional[str]]]:
    out: List[Tuple[str, bool, Optional[str]]] = []
    pos = 0
    for m in _ENLACE_O_URL_RE.finditer(texto):
        if m.start() > pos:
            out.append((texto[pos:m.start()], negrita, None))
        if m.group(1):
            out.append((m.group(1).strip(), negrita, m.group(2)))
            pos = m.end()
            continue
        url = m.group(0).rstrip(".,;:")
        out.append((url, negrita, url))
        pos = m.start() + len(url)
    if pos < len(texto):
        out.append((texto[pos:], negrita, None))
    return out


def _lineas_estimadas(texto: str, pt: float, ancho_in: float) -> int:
    """Líneas aproximadas que ocupa un texto (ancho medio de carácter ~0.5 em)."""
    por_linea = max(8, int(ancho_in * 72 / (pt * 0.52)))
    return max(1, math.ceil(len(texto) / por_linea))


def _alto_estimado(items: Sequence[str], pt: float, ancho_in: float, espacio_pt: float = 8) -> float:
    lineas = sum(_lineas_estimadas(t, pt, ancho_in) for t in items)
    return (lineas * pt * 1.22 + len(items) * espacio_pt) / 72


def _tamano_que_cabe(items: Sequence[str], ancho_in: float, alto_in: float,
                     tamanos: Sequence[int] = TAMANOS_CUERPO) -> Optional[int]:
    for pt in tamanos:
        if _alto_estimado(items, pt, ancho_in) <= alto_in:
            return pt
    return None


_TAMANOS_PANEL = (20, 18, 16, 15, 14, 13, 12)
_FIN_DE_FRASE_RE = re.compile(r"(?<=[.!?])\s+(?=[A-ZÁÉÍÓÚÑ¿¡«*])")


def _items_que_caben(items: List[str], ancho_in: float, alto_in: float) -> List[str]:
    """Items for a fixed panel that must fit at 12 pt at most.

    First each item is cut to its first sentence; if that is still too much the
    last items are dropped. The full text stays in the lab guide and the notes.
    ``PPT_PANEL_FIT=0`` turns this off (the panel then overflows as before).
    """
    if os.environ.get("PPT_PANEL_FIT", "1") == "0":
        return items

    def cabe(lista):
        return _tamano_que_cabe([_limpiar(i) for i in lista], ancho_in, alto_in, _TAMANOS_PANEL) is not None

    if not items or cabe(items):
        return items
    cortos = [_FIN_DE_FRASE_RE.split(i.strip(), maxsplit=1)[0] for i in items]
    while len(cortos) > 1 and not cabe(cortos):
        cortos = cortos[:-1]
    return cortos


def _repartir(items: List[str], ancho_in: float, alto_in: float) -> List[List[str]]:
    """Reparte viñetas en páginas equilibradas que quepan al tamaño mínimo."""
    if not items or _tamano_que_cabe(items, ancho_in, alto_in) is not None:
        return [items]
    paginas = 2
    while paginas < len(items):
        tam = math.ceil(len(items) / paginas)
        trozos = [items[i:i + tam] for i in range(0, len(items), tam)]
        if all(_tamano_que_cabe(t, ancho_in, alto_in) is not None for t in trozos):
            return trozos
        paginas += 1
    return [[i] for i in items]


# ---------------------------------------------------------------------------
# Primitivas de dibujo
# ---------------------------------------------------------------------------

def _rect(slide, x, y, w, h, color: str, forma=MSO_SHAPE.RECTANGLE, linea: Optional[str] = None):
    shp = slide.shapes.add_shape(forma, Inches(x), Inches(y), Inches(w), Inches(h))
    shp.fill.solid()
    shp.fill.fore_color.rgb = _rgb(color)
    if linea:
        shp.line.color.rgb = _rgb(linea)
        shp.line.width = Pt(1)
    else:
        shp.line.fill.background()
    shp.shadow.inherit = False
    if forma == MSO_SHAPE.ROUNDED_RECTANGLE:
        shp.adjustments[0] = 0.08
    return shp


def _caja(slide, x, y, w, h, *, ancla=MSO_ANCHOR.TOP, margen=0.05):
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = ancla
    for lado in ("margin_left", "margin_right", "margin_top", "margin_bottom"):
        setattr(tf, lado, Inches(margen))
    return tb, tf


_TAMANOS_GLOSARIO = ((18, 16), (16, 14), (15, 13), (14, 12), (13, 11), (12, 10))


def _disposicion_glosario(entradas: Sequence[Tuple[str, str]], alto_disponible: float):
    """Cards in rows of two, each row as tall as its longer card.

    A card is as tall as its text, not a share of the slide: a long definition
    no longer runs into the card below (Docker, 24/12/2026, slide 43) and a page
    with two entries no longer stretches them to full height (slide 44). The
    font shrinks a step at a time until the rows fit. Returns the cards as
    ``(x, y, width, height, term, definition)`` with ``y`` from the top of the
    area, and the two font sizes.
    """
    columnas, hueco_col, hueco_fila = 2, 0.4, 0.18
    w = (ANCHO - 2 * MARGEN - hueco_col) / columnas
    interior = w - 0.4 - 0.1

    def alto_de(term, defin, pt_term, pt_def):
        lineas_t = _lineas_estimadas(term, pt_term, interior)
        lineas_d = _lineas_estimadas(defin, pt_def, interior) if defin else 0
        return (lineas_t * pt_term * 1.2 + lineas_d * pt_def * 1.22) / 72 + 0.3

    tamanos = _TAMANOS_GLOSARIO if len(entradas) <= 6 else _TAMANOS_GLOSARIO[1:]
    for pt_term, pt_def in tamanos:
        filas = []
        for i in range(0, len(entradas), columnas):
            filas.append(max(alto_de(t, d, pt_term, pt_def) for t, d in entradas[i:i + columnas]))
        total = sum(filas) + hueco_fila * max(0, len(filas) - 1)
        if total <= alto_disponible:
            break
    colocadas = []
    yy = 0.0
    for fila, alto in enumerate(filas):
        for col, (term, defin) in enumerate(entradas[fila * columnas:(fila + 1) * columnas]):
            colocadas.append((MARGEN + col * (w + hueco_col), yy, w, alto, term, defin))
        yy += alto + hueco_fila
    return colocadas, pt_term, pt_def


def _autoajuste(tf) -> None:
    """Pide a PowerPoint que reduzca el texto si aún así no cupiera (red de seguridad)."""
    body = tf._txBody.find(qn("a:bodyPr"))
    for hijo in list(body):
        if hijo.tag in (qn("a:spAutoFit"), qn("a:noAutofit"), qn("a:normAutofit")):
            body.remove(hijo)
    body.append(body.makeelement(qn("a:normAutofit"), {}))


def _runs(parrafo, texto: str, *, pt: float, color: str, fuente: str = FUENTE,
          negrita: bool = False, color_enlace: Optional[str] = None) -> None:
    for trozo, es_negrita, url in _segmentos(texto):
        run = parrafo.add_run()
        run.text = trozo
        f = run.font
        f.size = Pt(pt)
        f.name = fuente
        f.bold = negrita or es_negrita
        f.color.rgb = _rgb(color_enlace if (url and color_enlace) else color)
        if url:
            run.hyperlink.address = url
            f.underline = True


def _texto(slide, x, y, w, h, texto: str, *, pt: float, color: str, fuente: str = FUENTE,
           negrita: bool = False, alinear=PP_ALIGN.LEFT, ancla=MSO_ANCHOR.TOP,
           ajustar: bool = True, color_enlace: str = MARCA["azul"]):
    tb, tf = _caja(slide, x, y, w, h, ancla=ancla)
    p = tf.paragraphs[0]
    p.alignment = alinear
    _runs(p, _limpiar(texto) if "**" not in str(texto) else str(texto).strip(),
          pt=pt, color=color, fuente=fuente, negrita=negrita, color_enlace=color_enlace)
    if ajustar:
        _autoajuste(tf)
    return tb


def _vineta(parrafo, caracter: str, color: str) -> None:
    pPr = parrafo._p.get_or_add_pPr()
    pPr.set("marL", str(Emu(Inches(0.32))))
    pPr.set("indent", str(-Emu(Inches(0.32))))
    for tag in ("a:buNone", "a:buChar", "a:buAutoNum", "a:buClr", "a:buFont"):
        for e in pPr.findall(qn(tag)):
            pPr.remove(e)
    clr = pPr.makeelement(qn("a:buClr"), {})
    srgb = clr.makeelement(qn("a:srgbClr"), {"val": color.lstrip("#").upper()})
    clr.append(srgb)
    pPr.append(clr)
    pPr.append(pPr.makeelement(qn("a:buFont"), {"typeface": "Arial"}))
    pPr.append(pPr.makeelement(qn("a:buChar"), {"char": caracter}))


def _lista(slide, x, y, w, h, items: Sequence[str], *, pt: Optional[float] = None,
           color: str = MARCA["tinta"], vineta_color: str = MARCA["turquesa"],
           caracter: str = "■", espacio_pt: float = 10, enlace: bool = True):
    items = [i for i in (str(t).strip() for t in items) if i]
    pt = pt or _tamano_que_cabe([_limpiar(i) for i in items], w - 0.4, h) or TAMANOS_CUERPO[-1]
    tb, tf = _caja(slide, x, y, w, h)
    for n, item in enumerate(items):
        p = tf.paragraphs[0] if n == 0 else tf.add_paragraph()
        _vineta(p, caracter, vineta_color)
        p.space_after = Pt(espacio_pt)
        p.line_spacing = 1.1
        texto = item if "**" in item else _limpiar(item)
        texto = re.sub(r"^[-•*]\s+", "", texto)
        _runs(p, texto, pt=pt, color=color, color_enlace=MARCA["azul"] if enlace else None)
    _autoajuste(tf)
    return tb


def _imagen_ajustada(slide, datos: Optional[bytes], x, y, w, h) -> bool:
    """Coloca la imagen centrada en la caja respetando su proporción."""
    if not datos:
        return False
    try:
        from PIL import Image

        with Image.open(io.BytesIO(datos)) as im:
            iw, ih = im.size
        escala = min(w / iw, h / ih)
        dw, dh = iw * escala, ih * escala
        slide.shapes.add_picture(io.BytesIO(datos), Inches(x + (w - dw) / 2),
                                 Inches(y + (h - dh) / 2), Inches(dw), Inches(dh))
        return True
    except Exception as exc:  # imagen corrupta o formato no soportado
        logger.warning("No se pudo insertar la imagen: %s", exc)
        return False


def _imagen_recortada(slide, datos: Optional[bytes], x, y, w, h) -> bool:
    """Rellena la caja con la imagen recortando lo que sobra (fondos de portada)."""
    if not datos:
        return False
    try:
        from PIL import Image

        with Image.open(io.BytesIO(datos)) as im:
            iw, ih = im.size
        pic = slide.shapes.add_picture(io.BytesIO(datos), Inches(x), Inches(y), Inches(w), Inches(h))
        caja, img = w / h, iw / ih
        if img > caja:
            sobra = (1 - caja / img) / 2
            pic.crop_left = pic.crop_right = sobra
        else:
            sobra = (1 - img / caja) / 2
            pic.crop_top = pic.crop_bottom = sobra
        return True
    except Exception as exc:
        logger.warning("No se pudo insertar la imagen de fondo: %s", exc)
        return False


def _notas(slide, texto: Any) -> None:
    t = _limpiar(texto)
    if not t or t.lower() in _NOTAS_DE_SISTEMA:
        return
    slide.notes_slide.notes_text_frame.text = str(texto).strip()


_NOTAS_DE_SISTEMA = {
    "course title slide", "course agenda part 1", "course prerequisites",
    "group presentation and introductions", "course closing slide",
}


# ---------------------------------------------------------------------------
# Constructor
# ---------------------------------------------------------------------------

class DirectDeckBuilder:
    """Dibuja la presentación completa a partir de la lista de diapositivas."""

    def __init__(self, structure: Dict[str, Any], *, asset_loader: Loader,
                 image_loader: Loader, es: bool = True):
        self.structure = structure
        self.asset_loader = asset_loader
        self.image_loader = image_loader
        self.es = es
        self.prs = Presentation()
        self.prs.slide_width = Inches(ANCHO)
        self.prs.slide_height = Inches(ALTO)
        self._vacia = self.prs.slide_layouts[6]
        self._cache: Dict[str, Optional[bytes]] = {}
        self.mapa_imagenes = structure.get("image_url_mapping") or {}
        self.numero = 0
        self.fijas = 0  # diapositivas fijas del curso dibujadas (no cuentan en el tope por hora)
        self.modulo_actual: Optional[int] = None
        self.leccion_actual = ""

    # -- recursos ---------------------------------------------------------
    def _asset(self, nombre: str) -> Optional[bytes]:
        key = LOGO_KEY if nombre == "logo" else ASSETS.get(nombre)
        if not key:
            return None
        if key not in self._cache:
            self._cache[key] = self.asset_loader(key)
        return self._cache[key]

    def _imagen(self, referencia: str) -> Optional[bytes]:
        ref = str(referencia or "").strip()
        if not ref:
            return None
        url = self.mapa_imagenes.get(ref) or ref
        if url not in self._cache:
            self._cache[url] = self.image_loader(url)
        return self._cache[url]

    # -- piezas comunes -----------------------------------------------------
    def _nueva(self, fondo: str = MARCA["blanco"]):
        slide = self.prs.slides.add_slide(self._vacia)
        bg = slide.background.fill
        bg.solid()
        bg.fore_color.rgb = _rgb(fondo)
        self.numero += 1
        return slide

    def _pie(self, slide, oscuro: bool = False) -> None:
        color = MARCA["blanco"] if oscuro else MARCA["gris"]
        if not oscuro:
            _rect(slide, MARGEN, ALTO - PIE, ANCHO - 2 * MARGEN, 0.012, MARCA["linea"])
        _texto(slide, MARGEN, ALTO - PIE + 0.08, 1.2, 0.35, str(self.numero), pt=10,
               color=color, ajustar=False)
        curso = _limpiar(self.structure.get("course_title")
                         or (self.structure.get("course_metadata") or {}).get("title"))
        if curso and not oscuro:
            _texto(slide, MARGEN + 0.6, ALTO - PIE + 0.08, 8.5, 0.35, _recortar(curso, 95),
                   pt=10, color=MARCA["gris"], ajustar=False)
        self._logo(slide, ANCHO - MARGEN - 1.25, ALTO - PIE + 0.04, 1.25, 0.42, oscuro)

    def _logo(self, slide, x, y, w, h, sobre_oscuro: bool = False) -> None:
        logo = self._asset("logo")
        if not logo:
            return
        if sobre_oscuro:  # el logotipo es azul: necesita una ficha clara sobre fondo oscuro
            _rect(slide, x - 0.12, y - 0.05, w + 0.24, h + 0.1, MARCA["blanco"],
                  MSO_SHAPE.ROUNDED_RECTANGLE)
        _imagen_ajustada(slide, logo, x, y, w, h)

    def _titulo(self, slide, titulo: str, antetitulo: str = "", subtitulo: str = "") -> float:
        """Antetítulo turquesa + título + subrayado ámbar. Devuelve dónde empieza el cuerpo."""
        y = 0.42
        if antetitulo:
            _texto(slide, MARGEN, y, ANCHO - 2 * MARGEN, 0.3, _recortar(_titulo_sin_urls(antetitulo), 100).upper(), pt=11,
                   color=MARCA["turquesa"], negrita=True, ajustar=False)
            y += 0.3
        titulo = _titulo_sin_urls(titulo)
        pt = 30 if len(titulo) <= 60 else 26 if len(titulo) <= 95 else 22
        alto = 0.62 * _lineas_estimadas(titulo, pt, ANCHO - 2 * MARGEN) * pt / 30
        _texto(slide, MARGEN, y, ANCHO - 2 * MARGEN, max(0.6, alto), titulo, pt=pt,
               color=MARCA["azul"], fuente=FUENTE_TITULO)
        y += max(0.6, alto) + 0.08
        _rect(slide, MARGEN, y, 0.9, 0.06, MARCA["ambar"])
        y += 0.18
        if subtitulo:
            _texto(slide, MARGEN, y, ANCHO - 2 * MARGEN, 0.4, subtitulo, pt=15,
                   color=MARCA["gris"])
            y += 0.45
        return max(y, 1.45)

    def _antetitulo(self, slide_data: Dict[str, Any]) -> str:
        return self.leccion_actual

    # -- despacho -----------------------------------------------------------
    def construir(self, slides: Iterable[Dict[str, Any]]) -> Presentation:
        try:
            from ppt_quality import is_fixed_slide
        except ImportError:  # pragma: no cover - el paquete Lambda siempre lo incluye
            is_fixed_slide = None
        for s in slides:
            if not isinstance(s, dict):
                continue
            layout = str(s.get("layout") or "text-only")
            if s.get("module_number") not in (None, ""):
                self.modulo_actual = s.get("module_number")
            antes = len(self.prs.slides)
            try:
                self._despachar(layout, s)
            except Exception:  # una diapositiva rota no debe tumbar la presentación
                logger.exception("Diapositiva '%s' (%s) no se pudo dibujar; se usa la genérica",
                                 s.get("title"), layout)
                self.contenido_generico(s)
            if is_fixed_slide and is_fixed_slide(s):
                # Las fijas del curso (portada, temario, prácticas, glosario...) no cuentan en el tope.
                self.fijas += len(self.prs.slides) - antes
        return self.prs

    def _despachar(self, layout: str, s: Dict[str, Any]) -> None:
        especiales = {
            "intro-cover": self.portada,
            "intro-intellectual-property": self.legal,
            "intro-copyright": self.legal,
            "intro-agenda": self.temario,
            "module-title": self.portadilla_modulo,
            "lesson-title": self.titulo_leccion,
            "chapter-summary": self.resumen,
            "glossary": self.glosario,
            "lab-intro": self.practica,
            "lab-result": self.practica,
            "gracias": self.cierre,
            "logo-only": self.solo_logo,
            "module-end-logo": self.solo_logo,
        }
        intro = {
            "intro-description": "descripcion",
            "intro-objectives": "objetivos",
            "intro-prerequisites": "prerrequisitos",
            "intro-audience": "audiencia",
            "intro-group-presentation": "presentacion",
        }
        fuera_de_leccion = layout.startswith("intro-") or layout in (
            "lab-intro", "lab-result", "chapter-summary", "glossary", "gracias", "module-title")
        if fuera_de_leccion or re.match(r"^(referencias|references|bibliograf)", _limpiar(s.get("title")).lower()):
            self.leccion_actual = ""
        if _es_resultado_esperado(s):
            self.resultado_esperado(s)
        elif layout in especiales:
            especiales[layout](s)
        elif layout in intro:
            self.seccion_intro(s, intro[layout])
        else:
            self.contenido(s)

    # -- portada e introducción --------------------------------------------
    def portada(self, s: Dict[str, Any]) -> None:
        slide = self._nueva(MARCA["noche"])
        panel = ANCHO * 0.42
        if _imagen_recortada(slide, self._asset("portada"), ANCHO - panel, 0, panel, ALTO):
            velo = _rect(slide, ANCHO - panel, 0, panel, ALTO, MARCA["azul"])
            _transparencia(velo, 55)
        _rect(slide, 0, 0, 0.18, ALTO, MARCA["turquesa"])
        self._logo(slide, MARGEN + 0.12, 0.55, 1.9, 0.64, sobre_oscuro=True)
        cm = self.structure.get("course_metadata") or {}
        _texto(slide, MARGEN, 2.1, ANCHO - panel - 1.2, 2.6, s.get("title") or cm.get("title", ""),
               pt=40, color=MARCA["blanco"], fuente=FUENTE_TITULO, ancla=MSO_ANCHOR.MIDDLE)
        _rect(slide, MARGEN, 4.85, 1.2, 0.07, MARCA["ambar"])
        datos = [d for d in (_duracion(cm.get("duration"), self.es), _nivel(cm.get("level"), self.es)) if d]
        if datos:
            _texto(slide, MARGEN, 5.05, ANCHO - panel - 1.2, 0.5, "  ·  ".join(datos), pt=16,
                   color="#BFD7F5")
        _notas(slide, s.get("notes"))

    def seccion_intro(self, s: Dict[str, Any], asset: str) -> None:
        slide = self._nueva()
        panel = 4.1
        _rect(slide, 0, 0, panel, ALTO, MARCA["tinte_azul"])
        _imagen_ajustada(slide, self._asset(asset), 0.55, 1.6, panel - 1.1, 3.6)
        x = panel + 0.6
        w = ANCHO - x - MARGEN
        titulo = _limpiar(s.get("title"))
        _texto(slide, x, 0.6, w, 0.7, titulo, pt=32, color=MARCA["azul"], fuente=FUENTE_TITULO)
        _rect(slide, x, 1.38, 0.9, 0.06, MARCA["ambar"])
        y = 1.65
        if s.get("subtitle"):
            _texto(slide, x, y, w, 0.45, s["subtitle"], pt=16, color=MARCA["gris"])
            y += 0.55
        items = _items(s)
        if asset == "objetivos" and items:
            self._numerados(slide, x, y, w, ALTO - PIE - 0.3 - y, items)
        else:
            _lista(slide, x, y, w, ALTO - PIE - 0.3 - y, items)
        self._pie(slide)
        _notas(slide, s.get("notes"))

    def _numerados(self, slide, x, y, w, h, items: List[str]) -> None:
        textos = [_limpiar(i) for i in items]
        pt = _tamano_que_cabe(textos, w - 0.8, h, (20, 18, 16, 14)) or 14
        paso = min(1.2, h / max(1, len(items)))
        for n, t in enumerate(textos):
            yy = y + n * paso
            c = _rect(slide, x, yy + 0.05, 0.46, 0.46, MARCA["turquesa"], MSO_SHAPE.OVAL)
            _centrado(c, str(n + 1), 15, MARCA["blanco"])
            _texto(slide, x + 0.65, yy, w - 0.65, paso - 0.05, t, pt=pt, color=MARCA["tinta"])

    def legal(self, s: Dict[str, Any]) -> None:
        slide = self._nueva()
        _imagen_ajustada(slide, self._asset("propiedad"), ANCHO / 2 - 0.45, 0.45, 0.9, 0.9)
        _texto(slide, MARGEN, 1.45, ANCHO - 2 * MARGEN, 0.6, s.get("title"), pt=26,
               color=MARCA["azul"], fuente=FUENTE_TITULO, alinear=PP_ALIGN.CENTER)
        textos = [_limpiar(i) for i in _items(s)]
        _texto(slide, 1.3, 2.2, ANCHO - 2.6, ALTO - PIE - 2.5, "\n\n".join(textos)
               if False else " ".join(textos), pt=_tamano_que_cabe(textos, ANCHO - 2.6,
               ALTO - PIE - 2.5, (14, 13, 12, 11, 10)) or 10, color=MARCA["gris"],
               alinear=PP_ALIGN.JUSTIFY)
        self._pie(slide)

    def temario(self, s: Dict[str, Any]) -> None:
        slide = self._nueva()
        y = self._titulo(slide, s.get("title") or ("Temario" if self.es else "Agenda"),
                         subtitulo=_limpiar(s.get("subtitle")))
        items = [_limpiar(i) for i in _items(s)]
        columnas = 2 if len(items) > 6 else 1
        por_col = math.ceil(len(items) / columnas) if items else 0
        w = (ANCHO - 2 * MARGEN - 0.4 * (columnas - 1)) / columnas
        alto = ALTO - PIE - 0.3 - y
        fila = min(1.15 if por_col <= 4 else 0.95, alto / max(1, por_col))
        for n, t in enumerate(items):
            col, fil = divmod(n, por_col) if por_col else (0, 0)
            xx = MARGEN + col * (w + 0.4)
            yy = y + fil * fila
            _rect(slide, xx, yy, w, fila - 0.12, MARCA["fondo"], MSO_SHAPE.ROUNDED_RECTANGLE)
            _rect(slide, xx, yy, 0.09, fila - 0.12, MARCA["turquesa"])
            t = re.sub(r"^(Cap[ií]tulo|Chapter)\s+(\d+)\s*:\s*", r"\2  ", t)
            m = re.match(r"^(\d+)\s+(.*)$", t)
            if m:
                _texto(slide, xx + 0.25, yy, 0.7, fila - 0.12, m.group(1).zfill(2), pt=20,
                       color=MARCA["turquesa"], fuente=FUENTE_TITULO, ancla=MSO_ANCHOR.MIDDLE)
                t = m.group(2)
            _texto(slide, xx + 0.95, yy, w - 1.1, fila - 0.12, t,
                   pt=(20 if por_col <= 4 else 16) if len(t) < 90 else 14, color=MARCA["tinta"],
                   ancla=MSO_ANCHOR.MIDDLE)
        self._pie(slide)
        _notas(slide, s.get("notes"))

    # -- capítulos y lecciones ---------------------------------------------
    def portadilla_modulo(self, s: Dict[str, Any]) -> None:
        self.leccion_actual = ""
        slide = self._nueva(MARCA["noche"])
        numero = s.get("module_number") or self.modulo_actual or ""
        _rect(slide, 0, 0, 0.18, ALTO, MARCA["turquesa"])
        etiqueta = ("CAPÍTULO" if self.es else "CHAPTER")
        _texto(slide, MARGEN + 0.1, 0.9, 5, 0.4, etiqueta, pt=14, color=MARCA["turquesa"],
               negrita=True, ajustar=False)
        _texto(slide, MARGEN, 1.2, 4.6, 2.2, str(numero).zfill(2) if str(numero).isdigit() else str(numero),
               pt=120, color=MARCA["turquesa"], fuente=FUENTE_TITULO, ajustar=False)
        titulo = re.sub(r"^(M[oó]dulo|Module)\s*\d*\s*[.:]\s*", "", _limpiar(s.get("title")))
        _texto(slide, MARGEN + 0.1, 3.6, 6.2, 2.0, titulo, pt=32, color=MARCA["blanco"],
               fuente=FUENTE_TITULO)
        _rect(slide, MARGEN + 0.1, 5.75, 1.2, 0.07, MARCA["ambar"])
        items = _items(s)
        if items:
            x = 7.3
            tarjeta = _rect(slide, x, 0.9, ANCHO - x - MARGEN, ALTO - 2.0, "#16305E",
                            MSO_SHAPE.ROUNDED_RECTANGLE)
            del tarjeta
            _texto(slide, x + 0.35, 1.15, 5, 0.4, "Objetivos" if self.es else "Objectives",
                   pt=16, color=MARCA["ambar"], negrita=True, ajustar=False)
            _lista(slide, x + 0.35, 1.7, ANCHO - x - MARGEN - 0.7, ALTO - 3.2, items,
                   color=MARCA["blanco"], vineta_color=MARCA["turquesa"], enlace=False)
        self._pie(slide, oscuro=True)
        _notas(slide, s.get("notes"))

    def titulo_leccion(self, s: Dict[str, Any]) -> None:
        titulo = _limpiar(s.get("title"))
        self.leccion_actual = titulo
        slide = self._nueva(MARCA["fondo"])
        _rect(slide, 0, 0, 0.18, ALTO, MARCA["azul"])
        m = re.match(r"^(\d+(?:\.\d+)?)\s*[:.]\s*(.*)$", titulo)
        numero, texto = (m.group(1), m.group(2)) if m else ("", titulo)
        etiqueta = ("LECCIÓN " if self.es else "LESSON ") + numero if numero else (
            "LECCIÓN" if self.es else "LESSON")
        _texto(slide, MARGEN + 0.2, 0.9, 6, 0.4, etiqueta, pt=14, color=MARCA["turquesa"],
               negrita=True, ajustar=False)
        _texto(slide, MARGEN + 0.2, 1.35, ANCHO - 2 * MARGEN - 0.4, 1.9, texto,
               pt=36 if len(texto) < 70 else 30 if len(texto) < 120 else 26,
               color=MARCA["azul"], fuente=FUENTE_TITULO, ancla=MSO_ANCHOR.BOTTOM)
        _rect(slide, MARGEN + 0.2, 3.4, 1.2, 0.07, MARCA["ambar"])
        intro = " ".join(_limpiar(i) for i in _items(s))
        if intro:
            _texto(slide, MARGEN + 0.2, 3.7, ANCHO - 2 * MARGEN - 0.4, ALTO - PIE - 4.0, intro,
                   pt=_tamano_que_cabe([intro], ANCHO - 2 * MARGEN - 0.4, ALTO - PIE - 4.0,
                                       (20, 18, 16, 14)) or 14, color=MARCA["gris"])
        self._pie(slide)
        _notas(slide, s.get("notes"))

    def resumen(self, s: Dict[str, Any]) -> None:
        slide = self._nueva()
        y = self._titulo(slide, s.get("title") or ("Resumen del capítulo" if self.es else "Chapter summary"),
                         subtitulo=_limpiar(s.get("subtitle")))
        _imagen_ajustada(slide, self._asset("resumen"), ANCHO - MARGEN - 1.3, 0.35, 1.3, 1.3)
        items = [_limpiar(i) for i in _items(s)]
        h = ALTO - PIE - 0.3 - y
        w = ANCHO - 2 * MARGEN
        pt = _tamano_que_cabe(items, w - 0.9, h, (20, 18, 16, 14)) or 14
        alturas = [_alto_estimado([t], pt, w - 0.9, 14) for t in items]
        escala = min(1.0, h / max(0.1, sum(alturas)))
        yy = y
        for t, a in zip(items, alturas):
            a *= escala
            c = _rect(slide, MARGEN, yy + 0.04, 0.42, 0.42, MARCA["turquesa"], MSO_SHAPE.OVAL)
            _centrado(c, "✓", 14, MARCA["blanco"])
            _texto(slide, MARGEN + 0.65, yy, w - 0.65, max(0.5, a), t, pt=pt, color=MARCA["tinta"])
            yy += max(0.5, a)
        self._pie(slide)
        _notas(slide, s.get("notes"))

    def glosario(self, s: Dict[str, Any]) -> None:
        slide = self._nueva()
        titulo = _limpiar(s.get("title")) + (f" {s['subtitle']}" if s.get("subtitle") else "")
        y = self._titulo(slide, titulo)
        entradas: List[Tuple[str, str]] = []
        for b in s.get("content_blocks") or []:
            if b.get("type") == "glossary":
                for it in b.get("items") or []:
                    if isinstance(it, dict):
                        entradas.append((_limpiar(it.get("term")), _limpiar(it.get("definition"))))
        if not entradas:
            for t in _items(s):
                term, _, defin = _limpiar(t).partition(":")
                entradas.append((term, defin))
        colocadas, pt_term, pt_def = _disposicion_glosario(entradas, ALTO - PIE - 0.3 - y)
        for xx, yy, w, alto, term, defin in colocadas:
            _rect(slide, xx, y + yy, w, alto, MARCA["fondo"], MSO_SHAPE.ROUNDED_RECTANGLE)
            tb, tf = _caja(slide, xx + 0.2, y + yy + 0.06, w - 0.4, alto - 0.12)
            p = tf.paragraphs[0]
            _runs(p, term, pt=pt_term, color=MARCA["azul"], fuente=FUENTE_TITULO)
            p2 = tf.add_paragraph()
            _runs(p2, defin, pt=pt_def, color=MARCA["tinta"])
            _autoajuste(tf)
        self._pie(slide)

    def practica(self, s: Dict[str, Any]) -> None:
        demo = str(s.get("activity_kind") or "").lower() == "demo"
        slide = self._nueva()
        titulo = _titulo_sin_urls(s.get("title"))
        if demo:  # la etiqueta ya dice DEMOSTRACIÓN: fuera el "6: Demo:" del título
            titulo = re.sub(r"^\s*(?:\d+(?:\.\d+)*\s*[:.]\s*)?(?:demo|demostraci[oó]n)\s*:\s*", "",
                            titulo, flags=re.I) or titulo
        ancho_titulo = ANCHO - 2 * MARGEN - 2.8
        pt_titulo = 24 if len(titulo) < 90 else 20 if len(titulo) < 180 else 17
        lineas = _lineas_estimadas(titulo, pt_titulo, ancho_titulo)
        alto_titulo = lineas * pt_titulo * 1.25 / 72 + 0.1
        banda = max(1.55, 0.75 + alto_titulo + 0.25)
        _rect(slide, 0, 0, ANCHO, banda, MARCA["turquesa"])
        if demo:
            etiqueta = "DEMOSTRACIÓN" if self.es else "INSTRUCTOR DEMO"
        else:
            etiqueta = "PRÁCTICA" if self.es else "HANDS-ON"
        _texto(slide, MARGEN, 0.3, 4, 0.35, etiqueta, pt=13, color=MARCA["blanco"], negrita=True,
               ajustar=False)
        _texto(slide, MARGEN, 0.7, ancho_titulo, alto_titulo, titulo, pt=pt_titulo,
               color=MARCA["blanco"], fuente=FUENTE_TITULO, color_enlace=MARCA["blanco"])
        objetivo, instrucciones, duracion, otros = [], [], "", []
        for b in s.get("content_blocks") or []:
            cab = _limpiar(b.get("heading")).lower()
            items = [str(i) for i in b.get("items") or []]
            if cab.startswith(("objetivo", "objective")):
                objetivo += items
            elif "instruc" in cab or "planteamiento" in cab:
                instrucciones += items
            else:
                for i in items:
                    if re.search(r"(tiempo|duraci[oó]n|time|duration)", i, re.I):
                        duracion = _limpiar(i)
                    else:
                        otros.append(i)
        if duracion:
            caja = _rect(slide, ANCHO - MARGEN - 2.4, 0.45, 2.4, 0.65, MARCA["blanco"],
                         MSO_SHAPE.ROUNDED_RECTANGLE)
            del caja
            _imagen_ajustada(slide, self._asset("reloj"), ANCHO - MARGEN - 2.3, 0.53, 0.5, 0.5)
            minutos = re.search(r"\d+\s*\w+", duracion)
            _texto(slide, ANCHO - MARGEN - 1.75, 0.45, 1.7, 0.65,
                   minutos.group(0) if minutos else duracion, pt=16, color=MARCA["azul"],
                   negrita=True, ancla=MSO_ANCHOR.MIDDLE, ajustar=False)
        y = banda + 0.35
        if demo and objetivo and (instrucciones or otros):
            self._cuerpo_demo(slide, y, objetivo, instrucciones + otros)
            self._pie(slide)
            _notas(slide, s.get("notes"))
            return
        if objetivo:
            _texto(slide, MARGEN, y, 6, 0.4, "Objetivo" if self.es else "Objective", pt=16,
                   color=MARCA["turquesa"], negrita=True, ajustar=False)
            alto_obj = min(1.6, _alto_estimado([_limpiar(o) for o in objetivo], 18, ANCHO - 2 * MARGEN - 0.4) + 0.2)
            _lista(slide, MARGEN, y + 0.45, ANCHO - 2 * MARGEN, alto_obj, objetivo, pt=18)
            y += 0.6 + alto_obj
        resto = instrucciones + otros
        if resto:
            if demo:
                rotulo = "Qué mostrará el instructor" if self.es else "What the instructor will show"
            else:
                rotulo = "Instrucciones" if self.es else "Instructions"
            _texto(slide, MARGEN, y, 8, 0.4, rotulo,
                   pt=16, color=MARCA["turquesa"], negrita=True, ajustar=False)
            visibles = []
            for i in resto:
                url = _URL_RE.search(i)
                if url and len(url.group(0)) > 80:  # URL larga: se muestra un enlace corto
                    visibles.append(f"{'Abrir la guía de laboratorio' if self.es else 'Open the lab guide'}: {url.group(0)}")
                else:
                    visibles.append(i)
            tb = _lista(slide, MARGEN, y + 0.45, ANCHO - 2 * MARGEN, ALTO - PIE - y - 0.7,
                        [_acortar_urls(v) for v in visibles], pt=16)
            _enlazar_cortos(tb, visibles)
        self._pie(slide)
        _notas(slide, s.get("notes"))

    def _cuerpo_demo(self, slide, y: float, objetivo: List[str], resto: List[str]) -> None:
        """Demostración: objetivos a la izquierda, lo que se muestra a la derecha, guía abajo."""
        guias = [i for i in resto if _URL_RE.search(i)]
        muestra = [i for i in resto if i not in guias]
        fondo = ALTO - PIE - 0.3 - (0.55 if guias else 0)
        gap = 0.45
        ancho_izq = (ANCHO - 2 * MARGEN - gap) * 0.56
        ancho_der = ANCHO - 2 * MARGEN - gap - ancho_izq
        alto = fondo - y - 0.45
        columnas = [(MARGEN, ancho_izq, "Objetivo" if self.es else "Objective", objetivo, None),
                    (MARGEN + ancho_izq + gap, ancho_der,
                     "Qué mostrará el instructor" if self.es else "What the instructor will show",
                     muestra, MARCA["tinte_turquesa"])]
        for x, w, rotulo, items, color in columnas:
            if not items:
                continue
            if color:
                _rect(slide, x, y - 0.1, w, fondo - y + 0.1, color, MSO_SHAPE.ROUNDED_RECTANGLE)
                x, w = x + 0.25, w - 0.5
            _texto(slide, x, y, w, 0.4, rotulo, pt=16, color=MARCA["turquesa"], negrita=True, ajustar=False)
            items = _items_que_caben(items, w - 0.4, alto - 0.1)
            limpios = [_limpiar(i) for i in items]
            pt = _tamano_que_cabe(limpios, w - 0.4, alto - 0.1, _TAMANOS_PANEL) or 12
            _lista(slide, x, y + 0.45, w, alto, items, pt=pt)
        if guias:
            visibles = [f"{'Pasos y prompts: abrir la guía de laboratorio' if self.es else 'Steps and prompts: open the lab guide'}: "
                        f"{_URL_RE.search(guias[0]).group(0)}"]
            tb = _lista(slide, MARGEN, fondo + 0.1, ANCHO - 2 * MARGEN, 0.45,
                        [_acortar_urls(v) for v in visibles], pt=15)
            _enlazar_cortos(tb, visibles)

    def cierre(self, s: Dict[str, Any]) -> None:
        slide = self._nueva(MARCA["noche"])
        if _imagen_recortada(slide, self._asset("gracias"), 0, 0, ANCHO, ALTO):
            _transparencia(_rect(slide, 0, 0, ANCHO, ALTO, MARCA["noche"]), 25)
        _texto(slide, 0, 2.2, ANCHO, 1.4, s.get("title") or ("¡Gracias!" if self.es else "Thank you!"),
               pt=60, color=MARCA["blanco"], fuente=FUENTE_TITULO, alinear=PP_ALIGN.CENTER,
               ajustar=False)
        _rect(slide, ANCHO / 2 - 0.6, 3.7, 1.2, 0.07, MARCA["ambar"])
        if s.get("subtitle"):
            _texto(slide, 0, 3.95, ANCHO, 0.6, s["subtitle"], pt=22, color="#BFD7F5",
                   alinear=PP_ALIGN.CENTER, ajustar=False)
        self._logo(slide, ANCHO / 2 - 1.0, 5.6, 2.0, 0.68, sobre_oscuro=True)

    def resultado_esperado(self, s: Dict[str, Any]) -> None:
        """Diapositiva reservada para la captura del resultado de la práctica."""
        slide = self._nueva()
        y = self._titulo(slide, s.get("title"), antetitulo=_limpiar(s.get("subtitle")))
        items = _items(s)
        alto = ALTO - PIE - 0.35 - y
        if items and not all("captura de pantalla" in _limpiar(i).lower() for i in items):
            _lista(slide, MARGEN, y, ANCHO - 2 * MARGEN, alto, items)
        else:
            marco = _rect(slide, MARGEN, y, ANCHO - 2 * MARGEN, alto, MARCA["fondo"],
                          MSO_SHAPE.ROUNDED_RECTANGLE, linea=MARCA["linea"])
            marco.line.dash_style = 4  # guiones
            _centrado(marco, "Espacio para la captura del resultado de la práctica" if self.es
                      else "Space for a screenshot of the practice result", 16, MARCA["gris"], negrita=False)
        self._pie(slide)
        _notas(slide, s.get("notes"))

    def solo_logo(self, s: Dict[str, Any]) -> None:
        slide = self._nueva()
        self._logo(slide, ANCHO / 2 - 2.0, ALTO / 2 - 0.7, 4.0, 1.4)

    # -- desarrollo ---------------------------------------------------------
    def contenido(self, s: Dict[str, Any]) -> None:
        bloques = [b for b in (s.get("content_blocks") or []) if isinstance(b, dict)]
        tipos = {b.get("type") for b in bloques}
        layout = str(s.get("layout") or "")
        if "cards" in tipos:
            return self.tarjetas(s, _bloque(bloques, "cards"))
        if "process" in tipos:
            return self.proceso(s, _bloque(bloques, "process"))
        if "comparison" in tipos:
            return self.comparacion(s, _bloque(bloques, "comparison"))
        if "key_idea" in tipos:
            return self.idea_clave(s, _bloque(bloques, "key_idea"))
        if "table" in tipos:
            return self.tabla(s, _bloque(bloques, "table"), _items_de(bloques))
        if "code" in tipos:
            return self.codigo(s, _bloque(bloques, "code"), _items_de(bloques))
        if "image" in tipos:
            return self.con_imagen(s, _bloque(bloques, "image"), _items_de(bloques), layout)
        return self.vinetas(s, _items_de(bloques), _bloque(bloques, "callout"))

    def contenido_generico(self, s: Dict[str, Any]) -> None:
        self.vinetas(s, _items(s), None)

    def _encabezado(self, s: Dict[str, Any], sufijo: str = "") -> Tuple[Any, float]:
        slide = self._nueva()
        titulo = _limpiar(s.get("title")) + sufijo
        y = self._titulo(slide, titulo, antetitulo=self.leccion_actual)
        return slide, y

    def vinetas(self, s: Dict[str, Any], items: List[str], callout: Optional[Dict[str, Any]]) -> None:
        items = [i for i in items if _limpiar(i)]
        cortos = items and len(items) <= 4 and all(len(_limpiar(i)) <= 170 for i in items)
        if cortos and len(items) >= 2 and not callout and _parece_tarjetas(items):
            return self.tarjetas(s, {"items": [_tarjeta_de_vineta(i) for i in items]})
        ancho = ANCHO - 2 * MARGEN
        alto_cuerpo = ALTO - PIE - 0.3 - 1.9 - (0.9 if callout else 0)
        paginas = _repartir([_limpiar(i) for i in items], ancho - 0.4, alto_cuerpo) if items else [[]]
        originales = iter(items)
        for n, pagina in enumerate(paginas):
            pagina_original = [next(originales) for _ in pagina]
            sufijo = f" ({n + 1}/{len(paginas)})" if len(paginas) > 1 else ""
            slide, y = self._encabezado(s, sufijo)
            alto = ALTO - PIE - 0.3 - y - (0.9 if callout and n == len(paginas) - 1 else 0)
            if pagina_original:
                _lista(slide, MARGEN, y, ancho, alto, pagina_original)
            if callout and n == len(paginas) - 1:
                self._destacado(slide, ALTO - PIE - 1.1, callout)
            self._pie(slide)
            _notas(slide, s.get("notes"))

    def _destacado(self, slide, y: float, callout: Dict[str, Any]) -> None:
        texto = _limpiar(callout.get("text") or callout.get("content") or " ".join(
            str(i) for i in callout.get("items") or []))
        if not texto:
            return
        _rect(slide, MARGEN, y, ANCHO - 2 * MARGEN, 0.8, "#FFF7DB", MSO_SHAPE.ROUNDED_RECTANGLE)
        _rect(slide, MARGEN, y, 0.1, 0.8, MARCA["ambar"])
        _texto(slide, MARGEN + 0.3, y, ANCHO - 2 * MARGEN - 0.5, 0.8, texto, pt=16,
               color=MARCA["tinta"], ancla=MSO_ANCHOR.MIDDLE)

    def tarjetas(self, s: Dict[str, Any], bloque: Dict[str, Any]) -> None:
        tarjetas = [t for t in (bloque.get("items") or []) if isinstance(t, dict)][:4]
        slide, y = self._encabezado(s)
        n = max(1, len(tarjetas))
        columnas = 2 if n == 4 else n
        filas = 2 if n == 4 else 1
        gap = 0.3
        w = (ANCHO - 2 * MARGEN - gap * (columnas - 1)) / columnas
        h = (ALTO - PIE - 0.35 - y - gap * (filas - 1)) / filas
        for i, t in enumerate(tarjetas):
            fila, col = divmod(i, columnas)
            x = MARGEN + col * (w + gap)
            yy = y + fila * (h + gap)
            _rect(slide, x, yy, w, h, MARCA["fondo"], MSO_SHAPE.ROUNDED_RECTANGLE)
            _rect(slide, x, yy, w, 0.08, MARCA["turquesa"] if i % 2 == 0 else MARCA["azul"])
            num = _rect(slide, x + 0.3, yy + 0.35, 0.5, 0.5, MARCA["tinte_turquesa"], MSO_SHAPE.OVAL)
            _centrado(num, str(i + 1), 15, MARCA["turquesa"])
            _texto(slide, x + 0.3, yy + 1.0, w - 0.6, 0.8, t.get("title"), pt=20 if filas == 1 else 18,
                   color=MARCA["azul"], fuente=FUENTE_TITULO)
            cuerpo = _limpiar(t.get("text"))
            alto_txt = h - 1.95
            _texto(slide, x + 0.3, yy + 1.85, w - 0.6, alto_txt, cuerpo,
                   pt=_tamano_que_cabe([cuerpo], w - 0.6, alto_txt, (18, 16, 15, 14, 13)) or 13,
                   color=MARCA["tinta"])
        self._pie(slide)
        _notas(slide, s.get("notes"))

    def proceso(self, s: Dict[str, Any], bloque: Dict[str, Any]) -> None:
        pasos = [p for p in (bloque.get("steps") or bloque.get("items") or [])][:6]
        pasos = [p if isinstance(p, dict) else {"title": _limpiar(p), "text": ""} for p in pasos]
        slide, y = self._encabezado(s)
        n = max(1, len(pasos))
        gap = 0.35
        w = (ANCHO - 2 * MARGEN - gap * (n - 1)) / n
        disponible = ALTO - PIE - 0.35 - y
        textos = [_limpiar(p.get("text")) for p in pasos]
        alto_txt = min(2.2, disponible - 2.0)
        pt_txt = _tamano_que_cabe([t for t in textos if t] or ["x"], w, alto_txt, (18, 16, 15, 14, 13, 12)) or 12
        usado = max(_alto_estimado([t], pt_txt, w, 0) for t in textos if t) if any(textos) else 0
        bloque = 0.8 + 0.25 + 0.9 + usado
        cy = y + max(0.3, (disponible - bloque) / 2)
        _rect(slide, MARGEN + w / 2, cy + 0.38, ANCHO - 2 * MARGEN - w, 0.05, MARCA["linea"])
        for i, p in enumerate(pasos):
            x = MARGEN + i * (w + gap)
            c = _rect(slide, x + w / 2 - 0.4, cy, 0.8, 0.8,
                      MARCA["azul"] if i < n - 1 else MARCA["turquesa"], MSO_SHAPE.OVAL)
            _centrado(c, str(i + 1), 22, MARCA["blanco"])
            _texto(slide, x, cy + 1.05, w, 0.85, p.get("title"), pt=20 if n <= 4 else 17,
                   color=MARCA["azul"], fuente=FUENTE_TITULO, alinear=PP_ALIGN.CENTER)
            if textos[i]:
                _texto(slide, x, cy + 1.95, w, alto_txt, textos[i], pt=pt_txt,
                       color=MARCA["gris"], alinear=PP_ALIGN.CENTER)
        self._pie(slide)
        _notas(slide, s.get("notes"))

    def comparacion(self, s: Dict[str, Any], bloque: Dict[str, Any]) -> None:
        lados = [bloque.get("left") or {}, bloque.get("right") or {}]
        slide, y = self._encabezado(s)
        gap = 0.4
        w = (ANCHO - 2 * MARGEN - gap) / 2
        h = ALTO - PIE - 0.35 - y
        for i, lado in enumerate(lados):
            x = MARGEN + i * (w + gap)
            color = MARCA["azul"] if i == 0 else MARCA["turquesa"]
            _rect(slide, x, y, w, h, MARCA["fondo"], MSO_SHAPE.ROUNDED_RECTANGLE)
            cab = _rect(slide, x, y, w, 0.7, color, MSO_SHAPE.ROUNDED_RECTANGLE)
            _centrado(cab, _limpiar(lado.get("title")), 19, MARCA["blanco"], negrita=True)
            _lista(slide, x + 0.25, y + 0.95, w - 0.5, h - 1.15, lado.get("items") or [],
                   vineta_color=color)
        self._pie(slide)
        _notas(slide, s.get("notes"))

    def idea_clave(self, s: Dict[str, Any], bloque: Dict[str, Any]) -> None:
        slide = self._nueva(MARCA["tinte_azul"])
        _texto(slide, MARGEN, 0.5, ANCHO - 2 * MARGEN, 0.4,
               (self.leccion_actual or _limpiar(s.get("title"))).upper(), pt=11,
               color=MARCA["turquesa"], negrita=True, ajustar=False)
        _texto(slide, 1.1, 0.95, 1.2, 1.4, "“", pt=110, color=MARCA["ambar"],
               fuente=FUENTE_TITULO, ajustar=False)
        frase = _limpiar(bloque.get("statement") or s.get("title"))
        _texto(slide, 1.6, 1.9, ANCHO - 3.2, 2.6, frase, pt=34 if len(frase) < 110 else 28,
               color=MARCA["azul"], fuente=FUENTE_TITULO, ancla=MSO_ANCHOR.MIDDLE)
        apoyo = _limpiar(bloque.get("support"))
        if apoyo:
            _rect(slide, 1.6, 4.75, 1.0, 0.06, MARCA["ambar"])
            _texto(slide, 1.6, 4.95, ANCHO - 3.2, 1.4, apoyo, pt=18, color=MARCA["gris"])
        self._pie(slide)
        _notas(slide, s.get("notes"))

    def con_imagen(self, s: Dict[str, Any], bloque: Dict[str, Any], items: List[str], layout: str) -> None:
        datos = self._imagen(bloque.get("image_reference") or bloque.get("src") or "")
        if not datos:
            return self.vinetas(s, items, None)
        slide, y = self._encabezado(s)
        alto = ALTO - PIE - 0.35 - y
        if layout in ("image-center", "image-full") or not items:
            _imagen_ajustada(slide, datos, MARGEN, y, ANCHO - 2 * MARGEN, alto - (0.7 if items else 0))
            if items:
                _texto(slide, MARGEN, y + alto - 0.6, ANCHO - 2 * MARGEN, 0.6,
                       " · ".join(_limpiar(i) for i in items[:3]), pt=15, color=MARCA["gris"],
                       alinear=PP_ALIGN.CENTER)
        else:
            ancho_img = (ANCHO - 2 * MARGEN) * 0.56
            ancho_txt = ANCHO - 2 * MARGEN - ancho_img - 0.4
            izquierda = layout == "image-left"
            xi = MARGEN if izquierda else ANCHO - MARGEN - ancho_img
            xt = MARGEN + ancho_img + 0.4 if izquierda else MARGEN
            _rect(slide, xi, y, ancho_img, alto, MARCA["fondo"], MSO_SHAPE.ROUNDED_RECTANGLE)
            _imagen_ajustada(slide, datos, xi + 0.1, y + 0.1, ancho_img - 0.2, alto - 0.2)
            _lista(slide, xt, y + 0.1, ancho_txt, alto - 0.1, items)
        self._pie(slide)
        _notas(slide, s.get("notes"))

    def tabla(self, s: Dict[str, Any], bloque: Dict[str, Any], items: List[str]) -> None:
        cab = [_limpiar(c) for c in bloque.get("headers") or []]
        filas = [[_limpiar(c) for c in f] for f in bloque.get("rows") or [] if isinstance(f, (list, tuple))]
        ncol = max([len(cab)] + [len(f) for f in filas] + [1])
        cab = (cab + [""] * ncol)[:ncol]
        filas = [(f + [""] * ncol)[:ncol] for f in filas]
        filas = [f for f in filas if any(c for c in f)]
        if not filas:  # tabla sin datos: no se dibuja una tabla vacía
            return self.vinetas(s, items or [c for c in cab if c], None)
        por_pagina = 7
        paginas = [filas[i:i + por_pagina] for i in range(0, len(filas), por_pagina)] or [[]]
        for n, pagina in enumerate(paginas):
            sufijo = f" ({n + 1}/{len(paginas)})" if len(paginas) > 1 else ""
            slide, y = self._encabezado(s, sufijo)
            if items and n == 0:
                _texto(slide, MARGEN, y, ANCHO - 2 * MARGEN, 0.5, " ".join(_limpiar(i) for i in items[:2]),
                       pt=16, color=MARCA["gris"])
                y += 0.6
            alto_disp = ALTO - PIE - 0.35 - y
            largo = max([len(c) for f in pagina for c in f] + [len(c) for c in cab] + [1])
            pt = 18 if largo < 40 and ncol <= 3 else 16 if largo < 70 else 14
            filas_tot = len(pagina) + 1
            alto_fila = min(0.75, alto_disp / filas_tot)
            gf = slide.shapes.add_table(filas_tot, ncol, Inches(MARGEN), Inches(y),
                                        Inches(ANCHO - 2 * MARGEN), Inches(alto_fila * filas_tot))
            tabla = gf.table
            pesos = [_peso_columna([cab[c]] + [f[c] for f in pagina]) for c in range(ncol)]
            total = sum(pesos)
            for c in range(ncol):
                tabla.columns[c].width = Inches((ANCHO - 2 * MARGEN) * pesos[c] / total)
            for r in range(filas_tot):
                for c in range(ncol):
                    celda = tabla.cell(r, c)
                    texto = cab[c] if r == 0 else pagina[r - 1][c]
                    celda.fill.solid()
                    celda.fill.fore_color.rgb = _rgb(MARCA["azul"] if r == 0 else (
                        MARCA["fondo"] if r % 2 == 0 else MARCA["blanco"]))
                    tf = celda.text_frame
                    tf.word_wrap = True
                    celda.margin_left = celda.margin_right = Inches(0.1)
                    celda.vertical_anchor = MSO_ANCHOR.MIDDLE
                    p = tf.paragraphs[0]
                    _runs(p, texto, pt=pt, color=MARCA["blanco"] if r == 0 else MARCA["tinta"],
                          negrita=(r == 0 or c == 0))
            self._pie(slide)
            _notas(slide, s.get("notes"))

    def codigo(self, s: Dict[str, Any], bloque: Dict[str, Any], items: List[str]) -> None:
        lineas = str(bloque.get("code") or "").rstrip().splitlines() or [""]
        por_pagina = 16 if not items else 12
        paginas = [lineas[i:i + por_pagina] for i in range(0, len(lineas), por_pagina)]
        lenguaje = _limpiar(bloque.get("language")) or "code"
        for n, pagina in enumerate(paginas):
            sufijo = f" ({n + 1}/{len(paginas)})" if len(paginas) > 1 else ""
            slide, y = self._encabezado(s, sufijo)
            if items and n == 0:
                _lista(slide, MARGEN, y, ANCHO - 2 * MARGEN, 1.0, items[:2], pt=16)
                y += 1.05
            alto = ALTO - PIE - 0.35 - y
            _rect(slide, MARGEN, y, ANCHO - 2 * MARGEN, alto, MARCA["codigo_fondo"],
                  MSO_SHAPE.ROUNDED_RECTANGLE)
            chip = _rect(slide, ANCHO - MARGEN - 1.5, y + 0.15, 1.3, 0.34, MARCA["turquesa"],
                         MSO_SHAPE.ROUNDED_RECTANGLE)
            _centrado(chip, lenguaje.lower(), 11, MARCA["blanco"])
            largo = max(len(l) for l in pagina) if pagina else 1
            pt = min(16, max(10, int((ANCHO - 2 * MARGEN - 0.6) * 72 / (max(largo, 40) * 0.6))))
            pt = min(pt, int(alto * 72 / (max(len(pagina), 1) * 1.25)))
            tb, tf = _caja(slide, MARGEN + 0.3, y + 0.25, ANCHO - 2 * MARGEN - 2.0, alto - 0.4)
            for k, linea in enumerate(pagina):
                p = tf.paragraphs[0] if k == 0 else tf.add_paragraph()
                run = p.add_run()
                run.text = linea.replace("\t", "    ") or " "
                run.font.name = FUENTE_CODIGO
                run.font.size = Pt(max(9, pt))
                run.font.color.rgb = _rgb(MARCA["codigo_texto"])
            self._pie(slide)
            _notas(slide, s.get("notes"))


# ---------------------------------------------------------------------------
# Auxiliares de contenido
# ---------------------------------------------------------------------------

def _recortar(texto: str, maximo: int) -> str:
    return texto if len(texto) <= maximo else texto[:maximo - 1].rsplit(" ", 1)[0] + "…"


def _duracion(valor: Any, es: bool) -> str:
    t = _limpiar(valor)
    if re.fullmatch(r"\d+(?:\.\d+)?", t):
        minutos = float(t)
        if minutos >= 120:
            horas = minutos / 60
            return f"{horas:g} {'horas' if es else 'hours'}"
        return f"{minutos:g} min"
    return t


_NIVELES = {"beginner": ("Básico", "Beginner"), "basic": ("Básico", "Basic"),
            "intermediate": ("Intermedio", "Intermediate"), "advanced": ("Avanzado", "Advanced"),
            "expert": ("Experto", "Expert")}


def _nivel(valor: Any, es: bool) -> str:
    t = _limpiar(valor)
    par = _NIVELES.get(t.lower())
    return (par[0] if es else par[1]) if par else t


def _peso_columna(celdas: List[str]) -> float:
    """Ancho relativo: el contenido manda, pero nunca menos que su palabra más larga."""
    largo = max([len(c) for c in celdas] + [1])
    palabra = max([len(p) for c in celdas for p in c.split()] + [1])
    return max(palabra * 1.15, min(largo, 60) ** 0.85)


def _es_resultado_esperado(s: Dict[str, Any]) -> bool:
    t = re.sub(r"\s*\(\d+\s*/\s*\d+\)\s*$", "", _limpiar(s.get("title"))).lower()
    return t.startswith(("resultados esperados", "resultado esperado", "expected result"))


def _bloque(bloques: List[Dict[str, Any]], tipo: str) -> Dict[str, Any]:
    return next((b for b in bloques if b.get("type") == tipo), {})


def _items_de(bloques: List[Dict[str, Any]]) -> List[str]:
    salida: List[str] = []
    for b in bloques:
        if b.get("type") in ("bullets", "nested-bullets"):
            for it in b.get("items") or []:
                if isinstance(it, dict):
                    salida.append(str(it.get("text") or it.get("title") or ""))
                    salida.extend(f"   {x}" for x in it.get("children") or it.get("items") or [])
                else:
                    salida.append(str(it))
    return [s for s in salida if s.strip()]


def _items(s: Dict[str, Any]) -> List[str]:
    return _items_de([b for b in s.get("content_blocks") or [] if isinstance(b, dict)])


_TARJETA_RE = re.compile(r"^\*\*(.{2,60}?)\*\*\s*[:.\-–—]\s*(.+)$")


def _parece_tarjetas(items: List[str]) -> bool:
    """Viñetas del tipo "**Concepto**: explicación" se ven mejor como tarjetas."""
    return all(_TARJETA_RE.match(str(i).strip()) for i in items)


def _tarjeta_de_vineta(item: str) -> Dict[str, str]:
    m = _TARJETA_RE.match(str(item).strip())
    return {"title": m.group(1), "text": m.group(2)} if m else {"title": "", "text": item}


def _centrado(forma, texto: str, pt: float, color: str, negrita: bool = True) -> None:
    tf = forma.text_frame
    tf.margin_left = tf.margin_right = Inches(0.05)
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    run = p.add_run()
    run.text = texto
    run.font.size = Pt(pt)
    run.font.bold = negrita
    run.font.name = FUENTE
    run.font.color.rgb = _rgb(color)


def _transparencia(forma, porcentaje: int) -> None:
    """Deja el relleno sólido de la forma con ``porcentaje`` de transparencia."""
    srgb = forma.fill._xPr.find(qn("a:solidFill")).find(qn("a:srgbClr"))
    alpha = srgb.makeelement(qn("a:alpha"), {"val": str((100 - porcentaje) * 1000)})
    srgb.append(alpha)


def _acortar_urls(texto: str) -> str:
    return _URL_RE.sub(lambda m: m.group(0) if len(m.group(0)) <= 80 else "", texto).rstrip(": ")


def _enlazar_cortos(tb, originales: List[str]) -> None:
    """Las URL largas se quitaron del texto visible; el texto del ítem pasa a ser el enlace."""
    for p, original in zip(tb.text_frame.paragraphs, originales):
        url = _URL_RE.search(original)
        if url and len(url.group(0)) > 80 and p.runs:
            for run in p.runs:
                run.hyperlink.address = url.group(0).rstrip(".,;:")
                run.font.underline = True
                run.font.color.rgb = _rgb(MARCA["azul"])


# ---------------------------------------------------------------------------
# Entrada pública
# ---------------------------------------------------------------------------

def _es_espanol(structure: Dict[str, Any]) -> bool:
    idioma = str((structure.get("course_metadata") or {}).get("language") or "es").lower()
    return not (idioma.startswith("en") or "english" in idioma or "ingl" in idioma)


def s3_loaders(s3_client, bucket: str) -> Tuple[Loader, Loader]:
    """Cargadores de logo/recursos e imágenes del curso desde S3 (o HTTP como respaldo)."""

    def asset(key: str) -> Optional[bytes]:
        try:
            return s3_client.get_object(Bucket=bucket, Key=key)["Body"].read()
        except Exception as exc:
            logger.warning("Recurso de marca no disponible %s: %s", key, exc)
            return None

    def imagen(url: str) -> Optional[bytes]:
        key = unquote(urlparse(url).path).lstrip("/") if "://" in url else url
        datos = asset(key) if key else None
        if datos or "://" not in url:
            return datos
        try:
            import urllib.request

            with urllib.request.urlopen(url, timeout=15) as r:  # noqa: S310 - URL del propio curso
                return r.read()
        except Exception as exc:
            logger.warning("Imagen no disponible %s: %s", url, exc)
            return None

    return asset, imagen


def build_pptx_from_structure(structure: Dict[str, Any], *, s3_client=None, bucket: Optional[str] = None,
                              asset_loader: Optional[Loader] = None,
                              image_loader: Optional[Loader] = None,
                              validate: bool = True, reject_on_issues: bool = True) -> bytes:
    """Construye el PPTX completo a partir de la estructura del curso."""
    if (asset_loader is None or image_loader is None) and s3_client is not None and bucket:
        a, i = s3_loaders(s3_client, bucket)
        asset_loader = asset_loader or a
        image_loader = image_loader or i
    vacio: Loader = lambda _key: None  # noqa: E731
    builder = DirectDeckBuilder(structure, asset_loader=asset_loader or vacio,
                                image_loader=image_loader or vacio, es=_es_espanol(structure))
    prs = builder.construir(structure.get("slides") or [])
    if validate:
        # Mismo control de calidad que la exportación HTML (ppt_quality.validate_presentation):
        # tope de diapositivas por duración, duplicadas y tablas vacías.
        try:
            from ppt_quality import validate_presentation
        except ImportError:  # pragma: no cover - el paquete Lambda siempre lo incluye
            validate_presentation = None
        if validate_presentation:
            horas = (structure.get("course_metadata") or {}).get("course_duration_hours")
            validate_presentation(prs, course_duration_hours=horas, reject_on_issues=reject_on_issues,
                                  fixed_slide_count=builder.fijas)
    salida = io.BytesIO()
    prs.save(salida)
    logger.info("PPTX directo: %d diapositivas", len(prs.slides))
    return salida.getvalue()
