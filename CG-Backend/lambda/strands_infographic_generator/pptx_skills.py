"""Habilidades del LLM para generar PPTX directo (sin HTML).

En modo ``direct`` el modelo (gpt-6.2-sol por defecto) ya no recibe límites en
píxeles de una plantilla HTML: recibe un catálogo de diseños de diapositiva con su
capacidad (cuántas tarjetas, pasos, filas o palabras caben) y las reglas de la
estructura de curso de Netec. ``ppt_merger/direct_pptx_builder.py`` dibuja cada
diseño con python-pptx.

Estructura del curso (la arman las funciones deterministas de
``html_first_generator``; el modelo solo escribe las diapositivas de desarrollo):

    portada → propiedad intelectual → descripción → objetivos → prerrequisitos →
    audiencia → temario → presentación del grupo →
    por capítulo: portadilla (objetivos) → por lección: título + introducción →
    DESARROLLO (modelo) → prácticas (+ resultado esperado) → resumen del capítulo →
    referencias → glosario → cierre.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List

PPT_MODES = ("direct", "html")

# Diseños nuevos que solo dibuja el constructor directo. Los demás
# (text_only, image_left, image_right, table, code_only, text_and_code) son los de
# siempre y siguen pasando por la partición determinista de desbordes.
DISENOS_DIRECTOS = ("key_points", "process", "comparison", "key_idea")

LIMITES = {
    "key_points": {"min": 2, "max": 4},
    "process": {"min": 3, "max": 6},
    "comparison_items": {"max": 5},
}


def resolver_modo(body: Dict[str, Any] | None = None, structure: Dict[str, Any] | None = None) -> str:
    """``direct`` salvo que la petición, la estructura o ``PPT_MODE`` pidan ``html``."""
    for fuente in ((body or {}).get("ppt_mode"), (structure or {}).get("ppt_mode"),
                   os.environ.get("PPT_MODE")):
        valor = str(fuente or "").strip().lower()
        if valor in PPT_MODES:
            return valor
    return "direct"


HABILIDAD_ESTRUCTURA = """## SKILL 1 — NETEC COURSE STRUCTURE
The deck already contains, built by the system, every structural slide: cover, intellectual
property, course description, objectives, prerequisites, audience, agenda, group introductions,
chapter divider with objectives, lesson title + introduction, practice (lab) slides, expected
result, chapter summary, references, glossary and closing.
YOU WRITE ONLY THE DEVELOPMENT SLIDES OF ONE LESSON, between its title slide and the practices.
- Never create slides titled Objectives, Introduction, Agenda, Summary, Glossary, References,
  Practice/Lab, "Next steps" or "Thank you": they already exist.
- Open with the first substantive idea of the lesson; close with its most practical idea.
- Follow the order of the source content; one main idea per slide.
"""

HABILIDAD_DISENOS = """## SKILL 2 — SLIDE LAYOUT CATALOGUE (16:9, Netec brand, rendered natively in PowerPoint)
Pick the layout that best TEACHES each idea. Respect each capacity: text that does not fit is
split by the system into extra slides, which weakens the deck.

| layout | use it for | content fields | capacity |
|---|---|---|---|
| key_points | 2-4 parallel concepts, pillars, benefits | items: [{title, text}] | 2-4 cards; title <= 5 words; text <= 22 words |
| process | ordered steps, workflows, lifecycles | steps: [{title, text}] | 3-6 steps; title <= 4 words; text <= 14 words |
| comparison | A vs B, before/after, do/don't | left: {title, items[]}, right: {title, items[]} | 2-5 items per side, <= 14 words each |
| key_idea | ONE memorable statement worth a full slide | statement, support | statement <= 22 words; support <= 30 words; max 1 per lesson |
| text_only | explanations that need a list | bullets[] | 3-5 bullets, <= 22 words each |
| image_left / image_right | explain an available image | image_id, bullets[] | 2-4 bullets, <= 16 words each |
| table | structured facts across 2-4 attributes | table: {headers[], rows[][]} | <= 4 columns, <= 6 rows, cells <= 12 words |
| code_only | code, commands, prompts to copy | code: {language, code} | <= 16 lines, <= 80 chars per line |
| text_and_code | code that needs a short lead-in | bullets[], code | 1-2 bullets + <= 12 lines |

VISUAL RHYTHM (modern and elegant):
- Vary layouts: never more than 2 consecutive slides with the same layout.
- Prefer key_points, process, comparison and image layouts over plain bullet lists; use text_only
  for at most 40% of the slides.
- Use **bold** only for the key term of a bullet or card, never whole sentences.
- No emojis, no decorative symbols, no ALL-CAPS sentences, no trailing periods in card titles.
"""

HABILIDAD_NOTAS = """## SKILL 3 — INSTRUCTOR NOTES
"notes" holds the instructor script for that slide: COPY the exact source paragraphs that the
slide covers (no summary, no rewriting). The slide shows the essentials; the notes keep the detail.
"""


def system_prompt_directo(*, min_slides: int, max_slides: int, target_slides: int,
                          image_slide_target: int) -> str:
    """Prompt de sistema para que el modelo escriba la lección directamente para PPTX."""
    return f"""You are a senior instructional designer at Netec building PowerPoint slides for a live,
instructor-led class. The slides are rendered natively in PowerPoint (no HTML): you only choose a
layout from the catalogue and fill its fields with clean, concise text.

{HABILIDAD_ESTRUCTURA}
{HABILIDAD_DISENOS}
{HABILIDAD_NOTAS}
## SKILL 4 — LESSON RULES
1. LANGUAGE: write every title, card, step, cell and bullet in the language of the source lesson
   (Spanish lessons -> Spanish slides; product names, code and commands stay as they are).
2. BUDGET: between {min_slides} and {max_slides} development slides; aim for about {target_slides}
   (about 2-5 minutes of class per slide).
3. IMAGES: when images are listed, use about {image_slide_target} of them in image_left/image_right,
   spread across the lesson, with bullets that explain the image. Use only listed image IDs.
4. TITLES: specific and short (<= 8 words), never "Part 1/2"; the system numbers continuations.
5. FIDELITY: use only facts present in the source content; do not invent numbers, versions or URLs.

## OUTPUT — JSON ONLY (no markdown fences, no comments, no trailing commas)
{{
  "slides": [
    {{"layout": "key_points", "title": "...", "content": {{"items": [{{"title": "...", "text": "..."}}]}}, "notes": "..."}},
    {{"layout": "process", "title": "...", "content": {{"steps": [{{"title": "...", "text": "..."}}]}}, "notes": "..."}},
    {{"layout": "comparison", "title": "...", "content": {{"left": {{"title": "...", "items": ["..."]}}, "right": {{"title": "...", "items": ["..."]}}}}, "notes": "..."}},
    {{"layout": "key_idea", "title": "...", "content": {{"statement": "...", "support": "..."}}, "notes": "..."}},
    {{"layout": "text_only", "title": "...", "content": {{"bullets": ["..."]}}, "notes": "..."}},
    {{"layout": "image_right", "title": "...", "content": {{"image_id": "01-01-0001", "bullets": ["..."]}}, "notes": "..."}},
    {{"layout": "table", "title": "...", "content": {{"table": {{"headers": ["..."], "rows": [["..."]]}}}}, "notes": "..."}},
    {{"layout": "code_only", "title": "...", "content": {{"code": {{"language": "text", "code": "..."}}}}, "notes": "..."}}
  ]
}}
"""


# ---------------------------------------------------------------------------
# Conversión de los diseños nuevos al formato interno ``content_blocks``
# ---------------------------------------------------------------------------

def _texto(valor: Any) -> str:
    return " ".join(str(valor or "").split())


def _pares(lista: Any, maximo: int) -> List[Dict[str, str]]:
    salida = []
    for it in lista or []:
        if isinstance(it, dict):
            titulo, texto = _texto(it.get("title")), _texto(it.get("text") or it.get("description"))
        else:
            titulo, texto = _texto(it), ""
        if titulo or texto:
            salida.append({"title": titulo, "text": texto})
    return salida[:maximo]


def a_formato_interno(slide: Dict[str, Any]) -> Dict[str, Any]:
    """Slide del modelo con diseño directo → slide interno con ``content_blocks``.

    Recorta a la capacidad del diseño (el constructor no parte tarjetas ni pasos) y, si
    el diseño no tiene contenido usable, degrada a viñetas para no perder la diapositiva.
    """
    layout = slide.get("layout")
    contenido = slide.get("content") or {}
    bloques: List[Dict[str, Any]] = []
    if layout == "key_points":
        items = _pares(contenido.get("items"), LIMITES["key_points"]["max"])
        if len(items) >= LIMITES["key_points"]["min"]:
            bloques.append({"type": "cards", "items": items})
    elif layout == "process":
        pasos = _pares(contenido.get("steps") or contenido.get("items"), LIMITES["process"]["max"])
        if len(pasos) >= LIMITES["process"]["min"]:
            bloques.append({"type": "process", "steps": pasos})
    elif layout == "comparison":
        lados = []
        for lado in ("left", "right"):
            d = contenido.get(lado) or {}
            lados.append({"title": _texto(d.get("title")),
                          "items": [_texto(i) for i in (d.get("items") or []) if _texto(i)][:LIMITES["comparison_items"]["max"]]})
        if all(l["items"] for l in lados):
            bloques.append({"type": "comparison", "left": lados[0], "right": lados[1]})
    elif layout == "key_idea":
        frase = _texto(contenido.get("statement"))
        if frase:
            bloques.append({"type": "key_idea", "statement": frase, "support": _texto(contenido.get("support"))})

    if not bloques:  # degradar sin perder contenido
        vinetas = [_texto(b) for b in (contenido.get("bullets") or []) if _texto(b)]
        vinetas = vinetas or [f"**{p['title']}**: {p['text']}" if p["text"] else p["title"]
                              for p in _pares(contenido.get("items") or contenido.get("steps"), 8)]
        bloques.append({"type": "bullets", "items": vinetas})
        layout_interno = "text-only"
    else:
        layout_interno = layout.replace("_", "-")

    return {
        "title": slide.get("title", "Slide"),
        "subtitle": slide.get("subtitle", ""),
        "layout": layout_interno,
        "content_blocks": bloques,
        "notes": slide.get("notes", ""),
    }


def slide_para_html(slide: Dict[str, Any]) -> Dict[str, Any]:
    """Vista previa HTML (transición): los bloques nuevos se muestran como viñetas."""
    bloques = slide.get("content_blocks") or []
    if not any(isinstance(b, dict) and b.get("type") in ("cards", "process", "comparison", "key_idea")
               for b in bloques):
        return slide
    nuevos: List[Dict[str, Any]] = []
    for b in bloques:
        tipo = b.get("type") if isinstance(b, dict) else None
        if tipo == "cards":
            nuevos.append({"type": "bullets", "items": [
                f"**{i['title']}**: {i['text']}" if i.get("text") else i.get("title", "") for i in b.get("items", [])]})
        elif tipo == "process":
            nuevos.append({"type": "bullets", "items": [
                f"**{n}. {p['title']}**" + (f": {p['text']}" if p.get("text") else "")
                for n, p in enumerate(b.get("steps", []), 1)]})
        elif tipo == "comparison":
            for lado in ("left", "right"):
                d = b.get(lado) or {}
                nuevos.append({"type": "bullets", "heading": d.get("title", ""), "items": d.get("items", [])})
        elif tipo == "key_idea":
            nuevos.append({"type": "callout", "text": b.get("statement", "")})
            if b.get("support"):
                nuevos.append({"type": "bullets", "items": [b["support"]]})
        else:
            nuevos.append(b)
    copia = dict(slide)
    copia["content_blocks"] = nuevos
    copia["layout"] = "text-only" if slide.get("layout") in ("key-points", "process", "comparison", "key-idea") else slide.get("layout")
    return copia
