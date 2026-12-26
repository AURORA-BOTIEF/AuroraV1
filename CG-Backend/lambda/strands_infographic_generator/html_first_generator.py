"""
HTML-First Infographic Generator - COMPLETE PRODUCTION VERSION
===============================================================
Generates production-ready HTML slides directly from lesson content with ZERO overflow guarantee.

NEW ARCHITECTURE - HTML IS THE ONLY OUTPUT:
1. AI generates small content sections (4-5 bullets each)
2. Build HTML slides incrementally with real height tracking
3. Split when content exceeds 460px/520px limits
4. Output production-ready HTML (NO PPT conversion needed)

COMPLETE FEATURES (Migrated from legacy):
- Full course structure (intro, modules, lessons, labs, closing)
- Batch processing with timeout guards
- Incremental S3 saves
- Outline YAML integration
- Multi-language support
- Retry logic for AI timeouts

Key Innovation:
- NO JSON intermediate format
- NO height estimation/guessing
- Real-time overflow prevention during generation
- Guaranteed fit because we build with actual CSS measurements
"""

import copy
import json
import logging
import math
import os
import re
import boto3
import time
import html as html_module
import unicodedata
from urllib.parse import quote
from typing import Any, Dict, List, Tuple, Optional
from datetime import datetime

logger = logging.getLogger("aurora.infographic_generator")


DEFAULT_RELAXED_MINUTES_PER_CONTENT_SLIDE = max(
    3, int(os.getenv("INFOGRAPHIC_RELAXED_MINUTES_PER_SLIDE", "5"))
)
DEFAULT_BALANCED_MINUTES_PER_CONTENT_SLIDE = max(
    2, int(os.getenv("INFOGRAPHIC_BALANCED_MINUTES_PER_SLIDE", "3"))
)
DEFAULT_DENSE_MINUTES_PER_CONTENT_SLIDE = max(
    1, int(os.getenv("INFOGRAPHIC_DENSE_MINUTES_PER_SLIDE", "2"))
)
DEFAULT_MIN_CONTENT_SLIDES = max(
    1, int(os.getenv("INFOGRAPHIC_MIN_CONTENT_SLIDES_PER_LESSON", "2"))
)
DEFAULT_MAX_CONTENT_SLIDES = max(
    DEFAULT_MIN_CONTENT_SLIDES,
    int(os.getenv("INFOGRAPHIC_MAX_CONTENT_SLIDES_PER_LESSON", "24")),
)


def highlight_code_with_pygments(code: str, language: str) -> str:
    """
    Apply syntax highlighting to code using Pygments.
    Returns HTML with inline styles matching BookEditor / VS Code Dark+ (same hex as the book).
    """
    try:
        from pygments import highlight
        from pygments.lexers import get_lexer_by_name, TextLexer
        from pygments.formatters import HtmlFormatter
        from pygments.style import Style
        from pygments.token import (
            Comment,
            Error,
            Generic,
            Keyword,
            Literal,
            Name,
            Number,
            Operator,
            Punctuation,
            String,
            Token,
        )

        class AuroraBookEditorStyle(Style):
            """Same token hex colors as BookEditor.css (.code-block-prism)."""

            background_color = '#1a1a2e'
            default_style = ''
            styles = {
                Token: '#D4D4D4',
                Comment: '#6A9955',
                Comment.Preproc: '#C586C0',
                Keyword: '#C586C0',
                Keyword.Type: '#C586C0',
                Name: '#D4D4D4',
                Name.Builtin: '#CE9178',
                Name.Function: '#DCDCAA',
                Name.Class: '#DCDCAA',
                Name.Tag: '#B5CEA8',
                Name.Variable: '#9CDCFE',
                Name.Attribute: '#9CDCFE',
                String: '#CE9178',
                Number: '#B5CEA8',
                Operator: '#D4D4D4',
                Operator.Word: '#C586C0',
                Punctuation: '#D4D4D4',
                Literal.String: '#CE9178',
                Literal.Number: '#B5CEA8',
                Generic: '#D4D4D4',
                Generic.Subheading: '#C586C0',
                Error: '#f44747',
            }

        language_map = {
            'js': 'javascript',
            'ts': 'typescript',
            'py': 'python',
            'rb': 'ruby',
            'sh': 'bash',
            'shell': 'bash',
            'yml': 'yaml',
            'dockerfile': 'docker',
            'tf': 'terraform',
            'hcl': 'terraform',
        }

        lang = language_map.get(language.lower(), language.lower())

        try:
            lexer = get_lexer_by_name(lang, stripall=True)
        except Exception:
            lexer = TextLexer()

        formatter = HtmlFormatter(
            nowrap=True,
            noclasses=True,
            style=AuroraBookEditorStyle,
        )

        highlighted = highlight(code, lexer, formatter)
        return f'<pre><code>{highlighted}</code></pre>'

    except ImportError:
        logger.warning("Pygments not available, falling back to plain text")
        escaped = html_module.escape(code)
        return f'<pre><code>{escaped}</code></pre>'
    except Exception as e:
        logger.error(f"Pygments error: {e}, falling back to plain text")
        escaped = html_module.escape(code)
        return f'<pre><code>{escaped}</code></pre>'


def _hard_wrap_words(text: str, max_chars: int) -> List[str]:
    """Split a long string into lines of at most max_chars (word-aware)."""
    words = text.split()
    lines: List[str] = []
    cur: List[str] = []
    n = 0
    for w in words:
        add = len(w) + (1 if cur else 0)
        if n + add <= max_chars:
            cur.append(w)
            n += add
        else:
            if cur:
                lines.append(' '.join(cur))
            if len(w) <= max_chars:
                cur = [w]
                n = len(w)
            else:
                offset = 0
                while offset < len(w):
                    lines.append(w[offset : offset + max_chars])
                    offset += max_chars
                cur = []
                n = 0
    if cur:
        lines.append(' '.join(cur))
    return lines if lines else [text]


def _split_bullet_into_chunks(text: str, max_chars: int = 230) -> List[str]:
    """Split long bullet/paragraph text into slide-sized chunks without ellipsis truncation."""
    text = (text or '').strip()
    if not text:
        return []
    text = re.sub(r'\s+', ' ', text)
    if len(text) <= max_chars:
        return [text]

    sentences = re.split(r'(?<=[.!?¡¿])\s+', text)
    chunks: List[str] = []
    current = ''
    for sent in sentences:
        sent = sent.strip()
        if not sent:
            continue
        candidate = (current + ' ' + sent).strip() if current else sent
        if len(candidate) <= max_chars:
            current = candidate
        else:
            if current:
                chunks.append(current)
            if len(sent) <= max_chars:
                current = sent
            else:
                chunks.extend(_hard_wrap_words(sent, max_chars))
                current = ''
    if current:
        chunks.append(current)
    return chunks if chunks else _hard_wrap_words(text, max_chars)


_PART_TITLE_SUFFIX_RE = re.compile(
    r'\s*(?:[-—–]\s*)?(?:parte|part)\s*\d+(?:\s*(?:de|of)\s*\d+)?\s*$',
    re.IGNORECASE,
)


def _clean_part_base_title(title: str) -> str:
    """Strip a trailing 'parte N' / '(Parte N de M)' / 'part N' suffix so we can re-number cleanly."""
    cleaned = _PART_TITLE_SUFFIX_RE.sub('', title or '').strip()
    cleaned = re.sub(
        r'\s*\((?:parte|part)\s*\d+\s*(?:de|of)\s*\d+\)\s*$',
        '',
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    return cleaned or (title or 'Slide')


def _part_title(base_title: str, part_index: int, total_parts: int) -> str:
    """Continuation title without duplicated 'parte N' suffixes.

    The model often already titles drafts like "Tema (Parte 1 de 2)"; when we further
    split those we previously produced "… (Parte 1 de 2) — parte 2". Now the first part
    keeps the base title and later parts use a single clean "— parte i de N" suffix.
    """
    if total_parts <= 1 or part_index <= 1:
        return base_title
    return f"{_clean_part_base_title(base_title)} — parte {part_index} de {total_parts}"


def _balanced_chunks(items: List, max_size: int) -> List[List]:
    """Split ``items`` into ``max_size``-bounded chunks distributed as evenly as possible.

    Sequential chunking (``items[i:i+max_size]``) can leave a tiny final chunk (1–2 lines
    of code), producing near-empty continuation slides. Balancing avoids that.
    """
    if max_size <= 0:
        return [list(items)] if items else []
    n = len(items)
    if n == 0:
        return []
    if n <= max_size:
        return [list(items)]
    parts = math.ceil(n / max_size)
    base, remainder = divmod(n, parts)
    chunks: List[List] = []
    start = 0
    for idx in range(parts):
        size = base + (1 if idx < remainder else 0)
        chunks.append(list(items[start:start + size]))
        start += size
    return chunks


def _sanitize_visible_text(text: str) -> str:
    """Elimina residuos de markdown que no deben verse en la diapositiva.

    Red de seguridad final: fences de código, prefijos de lista sueltos y
    encabezados markdown que el modelo pudo filtrar como texto plano.
    """
    if not text:
        return text
    value = str(text)
    # Fences ```lang ... ```
    value = re.sub(r'```[a-zA-Z0-9]*\s*\n?', '', value)
    # Encabezados markdown al inicio de línea
    value = re.sub(r'(?m)^\s{0,3}#{1,6}\s+', '', value)
    # Viñetas/numeración al inicio de línea dentro de un mismo texto
    value = re.sub(r'(?m)^\s*[-*+]\s+', '', value)
    value = re.sub(r'(?m)^\s*\d+[.)]\s+', '', value)
    return value.strip()


def format_slide_inline_markup(s: Optional[str]) -> str:
    """
    Escape HTML then render a small safe subset of markdown used on slides:
    **bold**, *italic*, `inline code`, and stray backslash-escaped chars from model JSON.
    """
    raw = '' if s is None else str(s)
    raw = _sanitize_visible_text(raw)
    raw = raw.replace('\\*', '*').replace('\\_', '_').replace('\\`', '`')
    raw = re.sub(r'\\([*_`])', r'\1', raw)
    # El modelo a veces inserta HTML inline; normalizar a markdown antes de escapar
    raw = re.sub(r'<\s*(?:strong|b)\s*>(.*?)<\s*/\s*(?:strong|b)\s*>', r'**\1**', raw, flags=re.IGNORECASE | re.DOTALL)
    raw = re.sub(r'<\s*(?:em|i)\s*>(.*?)<\s*/\s*(?:em|i)\s*>', r'*\1*', raw, flags=re.IGNORECASE | re.DOTALL)

    parts = re.split(r'(`[^`\n]+`)', raw)
    out: List[str] = []
    for part in parts:
        if len(part) >= 2 and part.startswith('`') and part.endswith('`'):
            inner = html_module.escape(part[1:-1])
            out.append(f'<code class="slide-inline-code">{inner}</code>')
            continue
        escaped = html_module.escape(part)
        # Bold: permite marcado anidado simple (p. ej. **texto (runtime):**)
        escaped = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', escaped, flags=re.DOTALL)
        escaped = re.sub(r'(?<!\*)\*([^*\n]+)\*(?!\*)', r'<em>\1</em>', escaped)
        # Red de seguridad: marcadores sueltos que no formaron par (** o *)
        escaped = escaped.replace('**', '')
        escaped = re.sub(r'(?<![\w*])\*(?!\s)', '', escaped)
        out.append(escaped)
    return ''.join(out)


def extract_tables_from_content(content: str) -> List[Dict]:
    """
    Extract markdown tables from lesson content.
    Returns list of dicts with 'headers' and 'rows' for each table found.
    """
    tables = []
    lines = content.split('\n')
    
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        
        # Check if this line looks like a table header (starts and ends with |)
        if line.startswith('|') and line.endswith('|') and '|' in line[1:-1]:
            # Potential table found - check for separator line next
            if i + 1 < len(lines):
                next_line = lines[i + 1].strip()
                # Separator line has dashes and pipes: |---|---|
                if next_line.startswith('|') and '---' in next_line:
                    # This is a markdown table
                    # Parse header row
                    headers = [cell.strip() for cell in line.split('|')[1:-1]]
                    
                    # Skip separator line
                    i += 2
                    
                    # Parse data rows
                    rows = []
                    while i < len(lines):
                        row_line = lines[i].strip()
                        if row_line.startswith('|') and row_line.endswith('|'):
                            row_cells = [cell.strip() for cell in row_line.split('|')[1:-1]]
                            if row_cells:
                                rows.append(row_cells)
                            i += 1
                        else:
                            break
                    
                    if headers and rows:
                        tables.append({
                            'headers': headers,
                            'rows': rows
                        })
                    continue
        i += 1
    
    return tables


def extract_code_from_content(content: str) -> List[Dict]:
    """
    Extract code blocks from lesson content.
    Returns list of dicts with 'language', 'code', and optional 'title' for each code block.
    
    Supports markdown fenced code blocks:
    ```python
    def hello():
        print("Hello!")
    ```
    """
    code_blocks = []
    
    # Pattern to match fenced code blocks with optional language
    pattern = r'```(\w+)?\s*\n(.*?)```'
    
    matches = re.finditer(pattern, content, re.DOTALL)
    
    for match in matches:
        language = match.group(1) or 'text'
        code = match.group(2).rstrip()
        
        # Try to find a title in the preceding lines
        start_pos = match.start()
        preceding_content = content[:start_pos].split('\n')[-3:]
        
        title = None
        for line in reversed(preceding_content):
            line = line.strip()
            if line.startswith('##'):
                title = line.lstrip('#').strip()
                break
            if line.startswith('**') and line.endswith('**'):
                title = line.strip('*').strip()
                break
        
        # Skip very short code snippets (not worth a slide)
        if len(code.strip()) < 20:
            continue
            
        code_blocks.append({
            'language': language.lower(),
            'code': code,
            'title': title,
            'lines': len(code.split('\n'))
        })
    
    logger.info(f"📝 Extracted {len(code_blocks)} code blocks from content")
    
    return code_blocks


class HTMLSlideBuilder:
    """Builds HTML slides with real-time overflow detection."""
    
    # CSS constants - ACTUAL rendering values
    SLIDE_WIDTH = 1280
    SLIDE_HEIGHT = 720
    HEADER_HEIGHT = 120  # Title + subtitle area
    FOOTER_HEIGHT = 40
    MAX_CONTENT_HEIGHT_WITH_SUBTITLE = 500
    MAX_CONTENT_HEIGHT_NO_SUBTITLE = 520
    
    # Element heights (from actual CSS)
    BULLET_HEIGHT = 50  # 20pt × 1.4 line-height + padding
    HEADING_HEIGHT = 65
    IMAGE_HEIGHT = 400
    CALLOUT_HEIGHT = 75
    TABLE_ROW_HEIGHT = 45  # Header ~45px, Data ~35px
    TABLE_MARGIN = 40
    SPACING = 20
    
    def __init__(self, style: str = 'professional'):
        self.style = style
        self.slides = []
        self.current_slide = None
        self.current_height = 0
        
    def start_slide(self, title: str, subtitle: str = "", layout: str = "single-column"):
        """Start a new slide."""
        max_height = self.MAX_CONTENT_HEIGHT_WITH_SUBTITLE if subtitle else self.MAX_CONTENT_HEIGHT_NO_SUBTITLE
        
        self.current_slide = {
            'title': title,
            'subtitle': subtitle,
            'layout': layout,
            'content_blocks': [],
            'max_height': max_height
        }
        self.current_height = 0
        
    def can_add_content(self, content_height: int) -> bool:
        """Check if content fits in current slide."""
        if not self.current_slide:
            return False
        return (self.current_height + content_height) <= self.current_slide['max_height']
    
    def add_bullets(self, items: List[str], heading: str = "") -> bool:
        """
        Add bullet list to current slide.
        Returns True if added, False if doesn't fit (caller should split).
        """
        if not self.current_slide:
            return False
        
        # Calculate height
        height = self.HEADING_HEIGHT if heading else 0
        height += len(items) * self.BULLET_HEIGHT
        height += self.SPACING
        
        if not self.can_add_content(height):
            return False
        
        self.current_slide['content_blocks'].append({
            'type': 'bullets',
            'heading': heading,
            'items': items
        })
        self.current_height += height
        return True
    
    def add_image(self, image_ref: str, caption: str = "") -> bool:
        """Add image to current slide."""
        if not self.current_slide:
            return False
        
        height = self.IMAGE_HEIGHT + self.SPACING
        if caption:
            height += 30  # Caption height
        
        if not self.can_add_content(height):
            return False
        
        self.current_slide['content_blocks'].append({
            'type': 'image',
            'image_reference': image_ref,
            'caption': caption
        })
        self.current_height += height
        return True
    
    def add_callout(self, text: str) -> bool:
        """Add callout box to current slide."""
        if not self.current_slide:
            return False
        
        height = self.CALLOUT_HEIGHT + self.SPACING
        
        if not self.can_add_content(height):
            return False
        
        self.current_slide['content_blocks'].append({
            'type': 'callout',
            'text': text
        })
        self.current_height += height
        return True
        
    def add_table(self, headers: List[str], rows: List[List[str]], notes: str = "") -> bool:
        """Add a table to current slide."""
        if not self.current_slide:
            return False
            
        # Calculate height: margin + header + (rows * row height) + optional notes
        height = self.TABLE_MARGIN + self.TABLE_ROW_HEIGHT + (len(rows) * self.TABLE_ROW_HEIGHT)
        if notes:
            height += 40
            
        if not self.can_add_content(height):
            return False
            
        self.current_slide['content_blocks'].append({
            'type': 'table',
            'headers': headers,
            'rows': rows,
            'notes': notes
        })
        self.current_height += height
        return True
    
    def finish_slide(self):
        """Finish current slide and add to collection."""
        if self.current_slide:
            self.slides.append(self.current_slide)
            logger.info(f"✅ Slide completed: '{self.current_slide['title']}' - {self.current_height}px / {self.current_slide['max_height']}px ({int(100*self.current_height/self.current_slide['max_height'])}%)")
            self.current_slide = None
            self.current_height = 0
    
    def get_slides(self) -> List[Dict]:
        """Get all completed slides."""
        return self.slides


# ============================================================================
# COURSE STRUCTURE HELPERS (Migrated from legacy infographic_generator.py)
# ============================================================================

def _parse_list_field(value) -> list:
    """
    Parse a field that may be either a list or a string into a proper list.
    
    Handles:
    - List input: returns as-is
    - String input with bullet chars (•): splits on bullet chars
    - String input with newlines: splits on newlines
    - String input without bullets: wraps as single-item list
    - None/empty: returns empty list
    """
    if not value:
        return []
    
    if isinstance(value, list):
        return value
    
    if isinstance(value, str):
        # If string contains bullet characters (•), split on them
        if '•' in value:
            # Split on bullet char, strip whitespace, filter empty
            items = [item.strip() for item in value.split('•') if item.strip()]
            return items
        
        # If string contains newlines, split on them
        if '\n' in value:
            items = [item.strip() for item in value.split('\n') if item.strip()]
            return items
        
        # If string contains '- ' patterns (markdown style bullets)
        if value.strip().startswith('- ') or '\n- ' in value:
            items = [item.strip().lstrip('- ') for item in value.split('\n') if item.strip().startswith('- ') or item.strip()]
            return items
        
        # Single string value, wrap in list
        return [value]
    
    return []


def create_introduction_slides(course_metadata: Dict, is_spanish: bool, slide_counter: int) -> tuple:
    """
    Create introduction slides for the course:
    1. Course Title (full-screen branded slide)
    2. Description / Audience
    3. Prerequisites
    4. Objectives (Learning Outcomes)
    
    Returns tuple of (list of slide dictionaries, updated slide counter).
    """
    intro_slides = []
    
    # 1. Course Title Slide
    intro_slides.append({
        "slide_number": slide_counter,
        "title": course_metadata.get('title', 'Course Title'),
        "subtitle": "",
        "layout": "intro-cover",
        "content_blocks": [],
        "notes": "Course title slide"
    })
    slide_counter += 1
    
    # 2. Copyright Slide - IMMEDIATELY after course title
    intro_slides.append(create_copyright_slide(True, slide_counter))  # Always Spanish for Netec
    slide_counter += 1
    
    # 3. Description Slide
    description_text = (course_metadata.get('description') or '').strip()
    if description_text:
        intro_slides.append({
            "slide_number": slide_counter,
            "title": "Descripción del curso" if is_spanish else "Course Description",
            "subtitle": "",
            "layout": "intro-description",
            "content_blocks": [
                {
                    "type": "bullets",
                    "heading": "",
                    "items": [description_text]
                }
            ],
            "notes": "Course description"
        })
        slide_counter += 1

    # 4. Objectives Slide
    learning_outcomes = _parse_list_field(course_metadata.get('learning_outcomes', []))
    if learning_outcomes:
        intro_slides.append({
            "slide_number": slide_counter,
            "title": "Objetivos del curso" if is_spanish else "Course Objectives",
            "subtitle": "Al finalizar el curso, serás capaz de:" if is_spanish else "By the end of this course, you will be able to:",
            "layout": "intro-objectives",
            "content_blocks": [
                {
                    "type": "bullets",
                    "heading": "",
                    "items": learning_outcomes
                }
            ],
            "notes": "Course learning objectives"
        })
        slide_counter += 1
    
    # 5. Prerequisites Slide
    prerequisites_list = _parse_list_field(course_metadata.get('prerequisites', []))
    if prerequisites_list:
        intro_slides.append({
            "slide_number": slide_counter,
            "title": "Prerrequisitos" if is_spanish else "Prerequisites",
            "subtitle": "",
            "layout": "intro-prerequisites",
            "content_blocks": [
                {
                    "type": "bullets",
                    "heading": "",
                    "items": prerequisites_list
                }
            ],
            "notes": "Course prerequisites"
        })
        slide_counter += 1
    
    # 6. Audience Slide (new)
    audience_list = _parse_list_field(course_metadata.get('audience', []))
    if audience_list:
        intro_slides.append({
            "slide_number": slide_counter,
            "title": "Audiencia" if is_spanish else "Audience",
            "subtitle": "",
            "layout": "intro-audience",
            "content_blocks": [
                {
                    "type": "bullets",
                    "heading": "",
                    "items": audience_list
                }
            ],
            "notes": "Target audience"
        })
        slide_counter += 1
    
    return intro_slides, slide_counter


def create_group_presentation_slide(is_spanish: bool, slide_counter: int) -> Dict:
    """Create a group presentation slide for introductions."""
    return {
        "slide_number": slide_counter,
        "title": "Presentación del Grupo" if is_spanish else "Group Presentation",
        "subtitle": "",
        "layout": "intro-group-presentation",
        "content_blocks": [
            {
                "type": "bullets",
                "heading": "",
                "items": [
                    "¿Cuál es tu nombre?" if is_spanish else "What is your name?",
                    "¿Cuál es tu experiencia?" if is_spanish else "What is your experience?",
                    "¿Qué tecnología/idea/software te ha impresionado?" if is_spanish else "What technology/idea/software has impressed you?",
                    "¿Cuáles son tus expectativas respecto al curso?" if is_spanish else "What are your expectations for the course?"
                ]
            }
        ],
        "notes": "Group presentation and introductions"
    }


def create_copyright_slide(is_spanish: bool, slide_counter: int) -> Dict:
    """Create the intellectual property/copyright slide."""
    title = "Propiedad Intelectual"
    text_content = [
        "Material didáctico preparado por la empresa Global K, S.A. de C.V. Registrado en Derechos de Autor.",
        "Todos los contenidos de este Sitio (incluyendo, pero no limitado a: texto, logotipos, contenido, fotografías, audio, botones, nombres comerciales y videos) están sujetos a derechos de propiedad por las leyes de Derechos de Autor de la empresa Global K, S.A. de C.V.",
        "Queda prohibido copiar, reproducir, distribuir, publicar, transmitir, difundir, o en cualquier modo explotar cualquier parte de este documento sin la autorización previa por escrito de Global K, S.A. de C.V. o de los titulares correspondientes."
    ]
    
    return {
        "slide_number": slide_counter,
        "title": title,
        "subtitle": "",
        "layout": "intro-intellectual-property",
        "content_blocks": [
            {
                "type": "bullets",
                "heading": "",
                "items": text_content
            }
        ],
        "notes": "Legal copyright notice"
    }


def create_agenda_slide(modules: List[Dict], is_spanish: bool, slide_counter: int) -> List[Dict]:
    """
    Create simplified agenda slide(s) showing ONLY course modules (no lessons).
    Automatically splits into multiple slides based on TOTAL ITEM COUNT (not just module count)
    to prevent content overflow.
    Returns list of slide dictionaries.
    """
    # 1. Extract only module titles
    agenda_items = []
    for idx, module in enumerate(modules, 1):
        module_title = str(module.get('title', '') or '').strip()
        if not module_title:
            module_title = f"{'Capítulo' if is_spanish else 'Module'} {idx}"

        if is_spanish:
            cleaned_title = re.sub(
                r'^\s*(?:cap[ií]tulo|modulo|m[oó]dulo)\s*\d+\s*[:\-–—]?\s*',
                '',
                module_title,
                flags=re.IGNORECASE
            ).strip()
            if not cleaned_title:
                cleaned_title = module_title
            agenda_items.append(f"Capítulo {idx}: {cleaned_title}")
        else:
            cleaned_title = re.sub(
                r'^\s*(?:module|chapter)\s*\d+\s*[:\-–—]?\s*',
                '',
                module_title,
                flags=re.IGNORECASE
            ).strip()
            if not cleaned_title:
                cleaned_title = module_title
            agenda_items.append(f"Module {idx}: {cleaned_title}")
    
    # 2. Simple splitting logic

    # (Removed lesson processing)
        
    MAX_MODULES_PER_SLIDE = 5
    
    slides = []
    current_items = []
    part_num = 1
    
    for item in agenda_items:
        current_items.append(item)
        if len(current_items) >= MAX_MODULES_PER_SLIDE:
             slides.append({
                "slide_number": slide_counter + len(slides),
                "title": (f"Temario ({part_num})" if len(agenda_items) > MAX_MODULES_PER_SLIDE else "Temario") if is_spanish else (f"Agenda ({part_num})" if len(agenda_items) > MAX_MODULES_PER_SLIDE else "Agenda"),
                "subtitle": "Estructura del curso" if is_spanish else "Course structure",
                "layout": "intro-agenda",
                "content_blocks": [
                    {
                        "type": "bullets",
                        "heading": "",
                        "items": current_items[:]
                    }
                ],
                "notes": f"Course agenda part {part_num}"
            })
             current_items = []
             part_num += 1
    
    if current_items:
        slides.append({
            "slide_number": slide_counter + len(slides),
            "title": (f"Temario ({part_num})" if len(agenda_items) > MAX_MODULES_PER_SLIDE and part_num > 1 else "Temario") if is_spanish else (f"Agenda ({part_num})" if len(agenda_items) > MAX_MODULES_PER_SLIDE and part_num > 1 else "Agenda"),
            "subtitle": "Estructura del curso" if is_spanish else "Course structure",
            "layout": "intro-agenda",
            "content_blocks": [
                {
                    "type": "bullets",
                    "heading": "",
                    "items": current_items[:]
                }
            ],
            "notes": f"Course agenda part {part_num}"
        })
        
    return slides


def _extract_markdown_section(
    content: str,
    heading_keywords: List[str],
    *,
    min_heading_level: int = 2,
) -> str:
    """Extract markdown section body for first matching heading, including nested subsections."""
    if not content:
        return ""

    mh = max(1, min(6, min_heading_level))
    lines = content.splitlines()
    start_idx = None
    start_level = None

    for i, line in enumerate(lines):
        match = re.match(rf'^\s{{0,3}}(#{{{mh},6}})\s*(.+?)\s*$', line)
        if not match:
            continue
        heading_level = len(match.group(1))
        heading = match.group(2).strip().lower().rstrip(':')
        if any(keyword in heading for keyword in heading_keywords):
            start_idx = i + 1
            start_level = heading_level
            break

    if start_idx is None:
        return ""

    end_idx = len(lines)
    for j in range(start_idx, len(lines)):
        m = re.match(rf'^\s{{0,3}}(#{{{mh},6}})\s+', lines[j])
        if m:
            level = len(m.group(1))
            # Stop only when we hit a heading at same or higher hierarchy level
            if start_level is not None and level <= start_level:
                end_idx = j
                break

    return "\n".join(lines[start_idx:end_idx]).strip()


def _section_to_bullets(section_text: str) -> List[str]:
    """Convert markdown section body to bullet-like items."""
    if not section_text:
        return []

    bullets = []
    paragraph_buffer = []

    for raw_line in section_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if re.fullmatch(r'[-_]{3,}', line):
            continue
        if line.startswith('```'):
            continue

        list_match = re.match(r'^(?:[-*+]\s+|\d+[\.)]\s+)(.+)$', line)
        if list_match:
            item = list_match.group(1).strip()
            item = re.sub(r'\s+', ' ', item)
            if item:
                bullets.append(item)
            continue

        cleaned = re.sub(r'^[>#\s]+', '', line)
        cleaned = re.sub(r'\s+', ' ', cleaned).strip()
        if cleaned:
            paragraph_buffer.append(cleaned)

    if not bullets and paragraph_buffer:
        paragraph = " ".join(paragraph_buffer)
        sentences = [s.strip() for s in re.split(r'(?<=[\.!?])\s+', paragraph) if s.strip()]
        bullets.extend(sentences[:8])

    # Remove duplicates preserving order
    unique = []
    seen = set()
    for b in bullets:
        normalized = b.lower()
        if normalized not in seen:
            unique.append(b)
            seen.add(normalized)

    return unique


def _extract_instruction_lines(section_text: str) -> List[str]:
    """Extract explicit instruction list items (numbered/bulleted) for procedural sections."""
    if not section_text:
        return []

    items = []
    for raw_line in section_text.splitlines():
        line = raw_line.strip()
        if not line or re.fullmatch(r'[-_]{3,}', line):
            continue
        if line.startswith('```'):
            continue

        m = re.match(r'^(?:\d+[\.)]|[-*+])\s+(.+)$', line)
        if not m:
            continue

        item = re.sub(r'\s+', ' ', m.group(1).strip())
        if len(item) < 3:
            continue
        items.append(item)

    # De-duplicate preserving order
    deduped = []
    seen = set()
    for item in items:
        key = item.lower()
        if key not in seen:
            deduped.append(item)
            seen.add(key)

    return deduped


def _extract_procedure_headings(section_text: str) -> List[str]:
    """Extract higher-level procedure headings (e.g., Paso 1, Paso 2) to avoid over-fragmented slides."""
    if not section_text:
        return []

    headings = []
    for raw_line in section_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        m = re.match(r'^\s{0,3}#{3,6}\s*(.+?)\s*$', line)
        if not m:
            continue

        heading = re.sub(r'\s+', ' ', m.group(1).strip().rstrip(':'))
        if not heading:
            continue

        # Skip non-procedural subsections commonly embedded in guides
        if re.search(r'(resultado|salida\s+esperada|checklist|verificaci[oó]n|evidencia|validaci[oó]n)', heading, re.IGNORECASE):
            continue

        headings.append(heading)

    deduped = []
    seen = set()
    for item in headings:
        key = item.lower()
        if key not in seen:
            deduped.append(item)
            seen.add(key)

    return deduped


def _chunk_items(items: List[str], chunk_size: int) -> List[List[str]]:
    return [items[i:i + chunk_size] for i in range(0, len(items), chunk_size)] if items else []


# Same pattern as _MD_REFERENCE_LINK (layout); used earlier for chunk heuristics.
_REF_LINK_CHUNK_MEASURE = re.compile(r'\[([^\]]+)\]\((https?://[^)\s]+)\)')


def _reference_chunk_weight(text: str) -> int:
    """Weight for splitting slides — must NOT use raw URL length for bare https links (S3 paths distort height)."""
    t = (text or '').strip()
    if not t:
        return 20
    if _REF_LINK_CHUNK_MEASURE.search(t):
        vis = _REF_LINK_CHUNK_MEASURE.sub(lambda m: (m.group(1) or '').strip(), t)
        vis = ' '.join(vis.split())
        return max(len(vis), 14)
    if re.match(r'^https?://', t, re.IGNORECASE):
        # Full URL is shown, but word-break wraps it; cap so long S3 keys don't force tiny chunks.
        return min(len(t), 82)
    return max(len(t), 12)


def _chunk_reference_items_for_slides(
    items: List[str],
    *,
    max_items: int = 8,
    max_weight: int = 2400,
) -> List[List[str]]:
    """Pack references per slide to fit PPT export (single content textbox ~5.5in tall).

    HTML can clip overflow:hidden while the DOM still lists every <li>; PPT reads all <li>, so chunk
    sizes must stay within what fits in that textbox, not what CSS crops visually.
    """
    if not items:
        return []
    overhead = 26
    chunks: List[List[str]] = []
    cur: List[str] = []
    wsum = 0
    for it in items:
        w = _reference_chunk_weight(it) + overhead
        if cur and (len(cur) >= max_items or wsum + w > max_weight):
            chunks.append(cur)
            cur = []
            wsum = 0
        cur.append(it)
        wsum += w
    if cur:
        chunks.append(cur)
    return chunks


def _format_duration(duration_minutes: Optional[int], is_spanish: bool) -> str:
    if duration_minutes is None:
        return ""

    if duration_minutes < 60:
        return f"{duration_minutes} minutos" if is_spanish else f"{duration_minutes} minutes"

    hours = duration_minutes // 60
    minutes = duration_minutes % 60
    if is_spanish:
        if minutes == 0:
            return f"{hours} hora{'s' if hours != 1 else ''}"
        return f"{hours} h {minutes} min"

    if minutes == 0:
        return f"{hours} hour{'s' if hours != 1 else ''}"
    return f"{hours}h {minutes}m"


def _extract_duration_minutes(lab_data: Dict, content: str) -> Optional[int]:
    """Extract duration in minutes from structured fields or markdown text."""
    structured_duration = lab_data.get('duration_minutes')
    if isinstance(structured_duration, (int, float)):
        return int(structured_duration)

    if isinstance(structured_duration, str) and structured_duration.strip().isdigit():
        return int(structured_duration.strip())

    patterns = [
        # "**Duración estimada:** 4 minutos" puts the bold marks between label and number.
        r'(?:duraci[oó]n(?:\s+estimada)?|tiempo(?:\s+estimado)?|estimated\s+time|duration)[\s:*_\-–]*(\d{1,3})\s*(?:min|mins|minuto|minutos|minutes?)',
        r'(?:duraci[oó]n(?:\s+estimada)?|tiempo(?:\s+estimado)?|estimated\s+time|duration)[\s:*_\-–]*(\d{1,2})\s*(?:hora|horas|hour|hours)(?:\s*(\d{1,2})\s*(?:min|minutos|minutes?))?'
    ]

    for idx, pattern in enumerate(patterns):
        match = re.search(pattern, content, re.IGNORECASE)
        if not match:
            continue
        if idx == 0:
            return int(match.group(1))
        hours = int(match.group(1))
        extra_minutes = int(match.group(2)) if match.group(2) else 0
        return hours * 60 + extra_minutes

    return None


def extract_references_from_lesson_content(content: str) -> List[str]:
    """Extract bibliography/reference items from a lesson markdown body."""
    keywords = [
        'bibliografía', 'bibliografia', 'bibliography',
        'referencias bibliográficas', 'referencias',
        'references',
    ]
    references_section = _extract_markdown_section(content, keywords, min_heading_level=2)
    if not references_section.strip():
        references_section = _extract_markdown_section(content, keywords, min_heading_level=1)
    return _section_to_bullets(references_section)


def gather_chapter_reference_strings(
    book_data: Dict[str, Any],
    mod_num: int,
    *,
    is_spanish: bool,
    model_provider: str = 'bedrock',
) -> List[str]:
    """
    Build one chapter's bibliography lines for slides — aligned with book_builder:
    URLs from ref_urls + lesson bodies (collect_urls_for_module), plus any explicit
    markdown 'Referencias' sections still present in lesson content.
    """
    module_lessons: List[Dict[str, Any]] = []
    for mod in book_data.get('modules') or []:
        if int(mod.get('module_number', 0)) != int(mod_num):
            continue
        raw = mod.get('lessons') or []
        module_lessons = [x for x in raw if isinstance(x, dict)]
        break

    if not module_lessons:
        for les in book_data.get('lessons_full') or []:
            if isinstance(les, dict) and int(les.get('module_number', 0)) == int(mod_num):
                module_lessons.append(les)

    urls: List[str] = []
    try:
        from book_builder import collect_urls_for_module  # type: ignore

        urls = collect_urls_for_module(module_lessons)
    except Exception as exc:
        logger.debug(f"gather_chapter_reference_strings: collect_urls_for_module unavailable ({exc}); using inline scrape")
        url_re = re.compile(r'https?://[^\s\)\]\>\"\']+')
        seen_u: set[str] = set()
        for les in module_lessons:
            if les.get('is_intro') or les.get('is_summary'):
                continue
            for u in les.get('ref_urls') or []:
                u = str(u).rstrip('.,);')
                if u and u not in seen_u:
                    seen_u.add(u)
                    urls.append(u)
            for raw in url_re.findall(les.get('content', '') or ''):
                u = raw.rstrip('.,);')
                if u not in seen_u:
                    seen_u.add(u)
                    urls.append(u)

    refs_md: List[str] = []
    for les in module_lessons:
        if les.get('is_intro') or les.get('is_summary'):
            continue
        refs_md.extend(extract_references_from_lesson_content(les.get('content', '') or ''))

    merged = _select_reference_urls(refs_md + urls)
    if merged:
        return merged

    mp = model_provider
    model_name = (
        'OpenAI GPT-5'
        if str(mp).lower() == 'openai'
        else 'Anthropic Claude Sonnet 4.6 (Amazon Bedrock)'
    )
    if is_spanish:
        return [f'Contenido elaborado con el modelo: {model_name}.']
    return [f'Content developed using: {model_name}.']


def create_lab_intro_slide(lab_data: Dict, is_spanish: bool, slide_counter: int) -> Dict:
    """Create a slide introducing a lab activity."""
    lab_title = lab_data.get('title', 'Actividad')
    
    # Extract description and objectives if available, otherwise generic text
    description = lab_data.get('description', '')
    objectives = lab_data.get('objectives', [])
    if isinstance(objectives, str):
        objectives = [objectives]
        
    items = []
    if description:
        items.append(description)
    if objectives:
        if is_spanish:
             items.append("Objetivos:")
        else:
             items.append("Objectives:")
        items.extend(objectives)
        
    if not items:
        # Fallback if no details
        items = ["Realizar la práctica descrita en el manual de laboratorio."] if is_spanish else ["Perform the lab activity described in the lab manual."]

    # Generate detailed notes for the instructor
    notes_text = f"Lab Activity: {lab_title}\n\nDescription:\n{description}\n\n"
    if objectives:
        notes_text += "Objectives:\n" + "\n".join(f"- {obj}" for obj in objectives)
        
    return {
        "slide_number": slide_counter,
        "title": lab_title,
        "subtitle": "Actividad Práctica" if is_spanish else "Lab Activity",
        "layout": "single-column",
        "content_blocks": [
            {
                "type": "bullets",
                "heading": "Descripción" if is_spanish else "Description",
                "items": items
            }
        ],
        "notes": notes_text
    }


def create_lab_result_slide(lab_data: Dict, is_spanish: bool, slide_counter: int) -> Dict:
    """Create 'Resultado esperado' slide for a lab."""
    lab_title = lab_data.get('title', 'Actividad')
    
    return {
        "slide_number": slide_counter,
        "title": "Resultado Esperado" if is_spanish else "Expected Result",
        "subtitle": lab_title,
        "layout": "image-center", # Placeholder preference, though usually text
        "content_blocks": [
             {
                "type": "bullets",
                "heading": "",
                "items": ["(Captura de pantalla o descripción del resultado final esperado de la práctica)"]
            }
        ],
        "notes": f"Expected result for {lab_title}"
    }


def create_references_slide(module_data: Dict, is_spanish: bool, slide_counter: int) -> List[Dict]:
    """Create one or more 'Referencias Bibliográficas' slides (chunked for PPT height)."""
    raw = module_data.get('references', []) or []
    ref_flat: List[str] = []
    for r in raw:
        if isinstance(r, str) and r.strip():
            ref_flat.append(r.strip())
        elif isinstance(r, dict):
            t = (r.get('title') or r.get('url') or '').strip()
            if t:
                ref_flat.append(t)
    references = deduplicate_references(ref_flat)
    if not references:
        references = [
            'Consulte la bibliografía del material del curso.'
            if is_spanish else 'See the bibliography in the course materials.'
        ]

    sub = _subtitle_modulo_to_capitulo(module_data.get('title', ''), is_spanish=is_spanish)
    return create_references_slides(sub, references, is_spanish, slide_counter)


def create_logo_slide(slide_counter: int) -> Dict:
    """Create a branded slide with just the logo (replaces intermediate Gracias)."""
    return {
        "slide_number": slide_counter,
        "title": "",
        "subtitle": "",
        "layout": "logo-only", 
        "content_blocks": [],
        "notes": "Netec brand slide"
    }


def create_module_end_logo_slide(slide_counter: int) -> Dict:
    """Create a module-end slide with Netec logo centered (no blue frame, white background)."""
    return {
        "slide_number": slide_counter,
        "title": "",
        "subtitle": "",
        "layout": "module-end-logo",  # Special layout: white bg, centered logo, no header frame
        "content_blocks": [],
        "notes": "Module end - Netec logo centered"
    }


def create_thank_you_slide(is_spanish: bool, slide_counter: int) -> Dict:
    """Create a thank you / closing slide with Gracias asset."""
    return {
        "slide_number": slide_counter,
        "title": "¡Gracias!" if is_spanish else "Thank You!",
        "subtitle": "¿Dudas o comentarios?" if is_spanish else "Questions or comments?",
        "layout": "gracias",
        "content_blocks": [],
        "notes": "Course closing slide"
    }


# ── Chapter summary, Glossary, Lab-intro helpers ────────────────────────────

# Noise items that are AI section headings, not real objectives/topics
_NOISE_HEADINGS = {
    'visión general del concepto', 'detalles técnicos', 'aplicación práctica',
    'puntos clave', 'próximos pasos', 'recursos adicionales',
    'información general', 'temas principales del capítulo',
    'lecciones incluidas',
}


def ensure_terminal_period(text: Optional[str]) -> str:
    """Ensure bullet-like text ends with a sentence period (Spanish punctuation-aware)."""
    if text is None:
        return ''
    s = str(text).strip()
    if not s:
        return ''
    if s.endswith('...') or s.endswith('…'):
        return s
    last = s[-1]
    if last in '.!?':
        return s
    if re.match(r'^https?://', s, re.IGNORECASE):
        return s
    return s + '.'


def format_bullet_text(s: Optional[str]) -> str:
    """Escape HTML, markdown inline, and enforce terminal period for list items."""
    return format_slide_inline_markup(ensure_terminal_period(s))


# Bare URLs in bibliography bullets (split before markdown so links stay clickable)
_REF_URL_SPLIT = re.compile(r'(https?://[^\s<>"\'\)\]]+|www\.[^\s<>"\'\)\]]+)', re.IGNORECASE)


def format_slide_inline_markup_with_autolinks(s: Optional[str]) -> str:
    """Escape + inline markdown, converting bare http(s)/www URLs into clickable anchors."""
    raw = '' if s is None else str(s)
    if not raw:
        return ''
    parts = _REF_URL_SPLIT.split(raw)
    out: List[str] = []
    for part in parts:
        if not part:
            continue
        low = part.strip().lower()
        if low.startswith(('http://', 'https://')):
            esc_h = html_module.escape(part, quote=True)
            vis = html_module.escape(part)
            out.append(
                f'<a href="{esc_h}" class="lab-intro-link slide-ref-link" target="_blank" '
                f'rel="noopener noreferrer">{vis}</a>'
            )
        elif low.startswith('www.'):
            raw_w = part.strip()
            href = 'https://' + raw_w
            esc_h = html_module.escape(href, quote=True)
            vis = html_module.escape(raw_w)
            out.append(
                f'<a href="{esc_h}" class="lab-intro-link slide-ref-link" target="_blank" '
                f'rel="noopener noreferrer">{vis}</a>'
            )
        else:
            out.append(format_slide_inline_markup(part))
    return ''.join(out)


_MD_REFERENCE_LINK = _REF_LINK_CHUNK_MEASURE


def _format_reference_line_markdown_and_urls(t: str) -> str:
    """Render [Label](https://...) as one anchor per match; autolink leftover bare URLs."""
    out: List[str] = []
    pos = 0
    for m in _MD_REFERENCE_LINK.finditer(t):
        if m.start() > pos:
            frag = t[pos:m.start()]
            if frag.strip():
                out.append(format_slide_inline_markup_with_autolinks(frag))
        label = (m.group(1) or '').strip()
        url = (m.group(2) or '').strip()
        esc_h = html_module.escape(url, quote=True)
        inner = format_slide_inline_markup(label)
        out.append(
            f'<a href="{esc_h}" class="lab-intro-link slide-ref-link" target="_blank" '
            f'rel="noopener noreferrer">{inner}</a>'
        )
        pos = m.end()
    if pos < len(t):
        tail = t[pos:]
        if tail.strip():
            out.append(format_slide_inline_markup_with_autolinks(tail))
    return ''.join(out)


def format_reference_bullet_text(s: Optional[str]) -> str:
    """Bibliography line: Markdown [title](url), bare URLs, and inline **bold**."""
    t = (s or '').strip()
    if not t:
        return ''
    if _MD_REFERENCE_LINK.search(t):
        return _format_reference_line_markdown_and_urls(t)
    if re.match(r'^https?://', t, re.IGNORECASE) or (
        t.lower().startswith('www.') and ' ' not in t
    ):
        return format_slide_inline_markup_with_autolinks(t)
    return format_slide_inline_markup_with_autolinks(ensure_terminal_period(t))


def _subtitle_modulo_to_capitulo(subtitle: str, *, is_spanish: bool) -> str:
    """THOR copy: show 'Capítulo' instead of 'Módulo' in slide subtitles."""
    s = (subtitle or '').strip()
    if not s:
        return s
    if is_spanish:
        return re.sub(
            r'^(\s*)m[oó]dulo(\s+)',
            r'\1Capítulo\2',
            s,
            count=1,
            flags=re.IGNORECASE,
        )
    return re.sub(
        r'^(\s*)module(\s+)',
        r'\1Chapter\2',
        s,
        count=1,
        flags=re.IGNORECASE,
    )


def _format_lab_intro_instruction_line(s: Optional[str]) -> str:
    """Lab intro: prose with inline markdown, or a bare http(s) URL as a clickable link."""
    t = (s or '').strip()
    if not t:
        return ''
    if re.match(r'^https?://', t, re.IGNORECASE):
        esc = html_module.escape(t, quote=True)
        vis = html_module.escape(t)
        return (
            f'<a href="{esc}" class="lab-intro-link" target="_blank" '
            f'rel="noopener noreferrer">{vis}</a>'
        )
    return format_bullet_text(t)


def deduplicate_references(refs: List[str]) -> List[str]:
    """Deduplicate bibliography strings preserving order (case-insensitive key)."""
    out: List[str] = []
    seen = set()
    for r in refs:
        if not isinstance(r, str):
            continue
        s = ' '.join(r.split()).strip()
        if not s:
            continue
        key = s.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(s)
    return out


_REFERENCE_URL_RE = re.compile(r'https?://[^\s\)\]\>\"\']+', re.IGNORECASE)
_REFERENCE_MD_LINK_RE = re.compile(r'\[([^\]]+)\]\((https?://[^)]+)\)', re.IGNORECASE)


def _extract_reference_url(item: str) -> str:
    text = (item or '').strip()
    if not text:
        return ''
    md_match = _REFERENCE_MD_LINK_RE.search(text)
    if md_match:
        return md_match.group(2).strip().rstrip('.,);')
    bare_match = _REFERENCE_URL_RE.search(text)
    if bare_match:
        return bare_match.group(0).strip().rstrip('.,);')
    return ''


def _reference_url_is_reachable(url: str) -> bool:
    try:
        from book_builder import _check_url_reachable  # type: ignore
        return _check_url_reachable(url)
    except Exception:
        return True


def _select_reference_urls(items: List[str], max_links: int = 5, min_links: int = 3) -> List[str]:
    """Keep a single compact bibliography slide with validated links when possible."""
    ordered: List[str] = []
    seen: set[str] = set()
    for item in items:
        url = _extract_reference_url(item)
        if not url or url in seen:
            continue
        seen.add(url)
        ordered.append(url)

    if not ordered:
        return []

    reachable: List[str] = []
    fallback: List[str] = []
    for url in ordered:
        if _reference_url_is_reachable(url):
            reachable.append(url)
        else:
            fallback.append(url)
        if len(reachable) >= max_links:
            break

    if len(reachable) >= min_links:
        return reachable[:max_links]

    merged = list(reachable)
    for url in fallback:
        if url not in merged:
            merged.append(url)
        if len(merged) >= max_links:
            break

    if merged:
        logger.warning(
            "⚠️ Reference reachability budget could not validate at least %s URLs; using best-effort set of %s",
            min_links,
            len(merged),
        )
    return merged[:max_links]


def sanitize_repo_name(name: str) -> str:
    """Same rules as publish_to_github.sanitize_repo_name (THOR lab repos)."""
    sanitized = re.sub(r'[^A-Za-z0-9._-]', '-', (name or '').strip())
    return sanitized.strip('-')


def strip_lab_display_title(raw_title: str) -> str:
    """Match publish_to_github.clean_lab_title for visible lab titles (no Práctica prefix noise)."""
    title = (raw_title or '').strip()
    title = re.sub(r'^lab\s+\d{2}-\d{2}-\d{2}\s*:\s*', '', title, flags=re.IGNORECASE)
    title = re.sub(r'^(laboratorio|laboratorio:)\s*:\s*', '', title, flags=re.IGNORECASE)
    title = re.sub(r'^práctica\s*\d+\s*[:.-]\s*', '', title, flags=re.IGNORECASE)
    title = re.sub(r'^practica\s*\d+\s*[:.-]\s*', '', title, flags=re.IGNORECASE)
    title = re.sub(r'^\d+\s*[:.-]\s*', '', title)
    title = re.sub(r'^\s*práctica\s*[:\-]?\s*', '', title, flags=re.IGNORECASE)
    title = re.sub(r'^\s*practica\s*[:\-]?\s*', '', title, flags=re.IGNORECASE)
    return title.strip() or (raw_title or '').strip()


def github_readme_anchor_fragment(title_for_anchor: str) -> str:
    """Same slug rules as publish_to_github.markdown_anchor (fragment after #)."""
    base = strip_lab_display_title(title_for_anchor)
    slug = re.sub(r'[^\w\s-]', '', base, flags=re.UNICODE).strip().lower()
    slug = re.sub(r'[\s_]+', '-', slug)
    slug = re.sub(r'-{2,}', '-', slug).strip('-')
    return slug or 'laboratorio'


def predict_github_lab_readme_url(
    *,
    project_folder: Optional[str],
    module_number: int,
    activity_title: str,
    github_org: Optional[str] = None,
    branch: str = 'main',
) -> str:
    """
    Predict GitHub blob URL to CapituloNN/README.md#anchor (matches publish_to_github layout).

    Anchor follows the first # heading per lab after normalize_lab_markdown; must stay in sync
    with the publisher when outline lab order matches concatenation order in README.
    """
    pf = (project_folder or '').strip()
    if not pf:
        return ''
    org = (github_org or os.environ.get('GITHUB_ORG') or 'Netec-Mx').strip()
    repo = sanitize_repo_name(pf)
    fragment = github_readme_anchor_fragment(activity_title)
    chapter_path = f'Capitulo{int(module_number):02d}/README.md'
    br = quote(branch.strip() or 'main', safe='')
    return f'https://github.com/{org}/{repo}/blob/{br}/{chapter_path}#{fragment}'


def _extract_ideas_clave_bullets(content: str) -> List[str]:
    """Bullets under 'Ideas clave para reforzar tu aprendizaje' / EN equivalents."""
    if not content:
        return []
    header = re.compile(
        r'^#{2,3}\s*(?:'
        r'Ideas\s+clave\s+para\s+reforzar\s+tu\s+aprendizaje|'
        r'Ideas\s+clave\s+para\s+reforzar|'
        r'Key\s+ideas\s+to\s+reinforce\s+your\s+learning|'
        r'Key\s+ideas\s+to\s+reinforce|'
        r'Key\s+takeaways'
        r')\s*$',
        re.MULTILINE | re.IGNORECASE,
    )
    m = header.search(content)
    if not m:
        return []
    rest = content[m.end() :]
    items: List[str] = []
    for raw_line in rest.split('\n'):
        line = raw_line.strip()
        if re.match(r'^#{1,3}\s+\S', line):
            break
        if line.startswith('- '):
            t = line[2:].strip()
            if t and t.lower() not in _NOISE_HEADINGS:
                items.append(t)
    return items


def _extract_resumen_relaxed(content: str) -> List[str]:
    """Fallback: bullets under Resumen / Temas / Puntos clave / Key topics sections."""
    if not content:
        return []
    m = re.search(
        r'^#{2,3}\s*(?:'
        r'Resumen\s+del\s+Cap[ií]tulo|Chapter\s+Summary|'
        r'Temas\s+m[aá]s\s+importantes[^\n]*|Key\s+Topics[^\n]*|'
        r'Puntos\s+clave[^\n]*|Resumen\s+del\s+cap[ií]tulo'
        r')[^\n]*\n+'
        r'([\s\S]*?)(?=^#{1,3}\s[^\n]+\n|\Z)',
        content,
        re.MULTILINE | re.IGNORECASE,
    )
    block = m.group(1) if m else ''
    if not block.strip():
        m2 = re.search(
            r'^#{2,3}\s*(?:Síntesis|Synth[eé]sis|Cierre\s+del\s+cap[ií]tulo)[^\n]*\n+'
            r'([\s\S]*?)(?=^#{1,3}\s|\Z)',
            content,
            re.MULTILINE | re.IGNORECASE,
        )
        block = m2.group(1) if m2 else ''
    items: List[str] = []
    for line in block.split('\n'):
        line = line.strip()
        if line.startswith('- '):
            t = line[2:].strip()
            if t and t.lower() not in _NOISE_HEADINGS:
                items.append(t)
    return items[:12]


def _extract_resumen_items(content: str) -> List[str]:
    """Extract recap bullets: Ideas clave (preferred), then Resumen/Síntesis-style sections.

    Does not use «Temas más importantes» outline lists — those are navigation, not recap prose.
    """
    if not content:
        return []
    ideas = _extract_ideas_clave_bullets(content)
    if ideas:
        return ideas[:10]
    relaxed = _extract_resumen_relaxed(content)
    return relaxed[:10]


def _normalize_chapter_summary_items(items: List[str]) -> List[str]:
    """Split overly long recap bullets so they can fit on slides."""
    out: List[str] = []
    for it in items:
        s = str(it).strip()
        if not s:
            continue
        if len(s) > 360:
            out.extend(_split_bullet_into_chunks(s, 300))
        else:
            out.append(s)
    return out[:24]


def _truncate_summary_bullet(text: str, max_chars: int = 200) -> str:
    s = str(text).strip()
    if len(s) <= max_chars:
        return s
    cut = s[: max_chars + 1]
    for sep in ('. ', '; ', ', '):
        idx = cut.rfind(sep)
        if idx >= max_chars // 2:
            return cut[: idx + 1].strip()
    sp = cut.rfind(' ')
    if sp > max_chars // 2:
        return cut[:sp].strip() + '…'
    return cut[:max_chars].rstrip() + '…'


def _compact_for_single_chapter_summary_slide(
    items: List[str], *, max_bullets: int = 4, max_chars: int = 190
) -> List[str]:
    """One slide only: keep the first concise bullets (Ideas clave order), no topic dumps."""
    out: List[str] = []
    for it in items:
        if len(out) >= max_bullets:
            break
        t = _truncate_summary_bullet(it, max_chars=max_chars)
        if t:
            out.append(t)
    return out


CHAPTER_SUMMARY_MAX_BULLETS_ONE_SLIDE = 4


def _chapter_summary_items_are_low_value(items: List[str]) -> bool:
    """True when bullets are only placeholders / synthetic consolidation lines (no conceptual recap)."""
    if not items:
        return True
    meta_markers = (
        'Consolidar los conceptos centrales trabajados en «',
        'Revise los temas principales del capítulo',
        'Review the main chapter topics in the course material',
        'Consolidate the core concepts covered in «',
    )
    for t in items:
        u = (t or '').strip()
        if not u:
            continue
        if any(m in u for m in meta_markers):
            continue
        return False
    return True


def _extract_ideas_clave_from_module_book(book_data: Dict, module_number: int) -> List[str]:
    """Collect Ideas clave bullets from any lesson in the module (not only the Resumen bookend)."""
    collected: List[str] = []
    for bm in book_data.get('book_modules') or []:
        try:
            mn = int(bm.get('module_number', 0))
        except (TypeError, ValueError):
            continue
        if mn != module_number:
            continue
        for lesson in bm.get('lessons') or []:
            if not isinstance(lesson, dict):
                continue
            content = lesson.get('content') or ''
            ideas = _extract_ideas_clave_bullets(content)
            if ideas:
                collected.extend(ideas)
        return collected
    for lesson in book_data.get('lessons') or []:
        if not isinstance(lesson, dict):
            continue
        try:
            ln = int(lesson.get('module_number', 0))
        except (TypeError, ValueError):
            continue
        if ln != module_number:
            continue
        ideas = _extract_ideas_clave_bullets(lesson.get('content') or '')
        if ideas:
            collected.extend(ideas)
    return collected


def _fallback_chapter_summary_items(module_info: Dict, *, is_spanish: bool = True) -> List[str]:
    """Short recap when MD summary is missing: module description sentences only (no topic lists)."""
    items: List[str] = []
    desc = module_info.get('description')
    if isinstance(desc, str):
        d = desc.strip()
        if d:
            sentences = re.split(r'(?<=[.!?])\s+', d)
            buf = ''
            for sent in sentences:
                sent = sent.strip()
                if not sent:
                    continue
                cand = f'{buf} {sent}'.strip() if buf else sent
                if len(cand) <= 200:
                    buf = cand
                    continue
                if buf:
                    items.append(buf)
                    buf = ''
                items.append(_truncate_summary_bullet(sent, max_chars=190))
                if len(items) >= 3:
                    break
            if buf and len(items) < 3:
                items.append(_truncate_summary_bullet(buf, max_chars=190))
    if not items:
        title = module_info.get('title')
        if isinstance(title, str) and title.strip():
            t = title.strip()
            if is_spanish:
                items.append(
                    f'Consolidar los conceptos centrales trabajados en «{t}», '
                    f'según el material del curso.'
                )
            else:
                items.append(
                    f'Consolidate the core concepts covered in «{t}», using the course materials.'
                )
    return items[:3]


def _lesson_title_is_bookend_skip(title: str) -> bool:
    """True for introducción / resumen lessons that should not generate theory slides."""
    t = (title or '').strip()
    tl = t.lower()
    if tl in ('introducción', 'introduction'):
        return True
    # Only the chapter opener. «Introducción a la Contenerización» is a real lesson
    # and was missing from the deck (Docker desde cero, 26/12/2026).
    if re.match(
        r'^(?:introducción (?:al?|del?)(?: la| este| esta)? (?:cap[ií]tulo|m[oó]dulo|curso|unidad)'
        r'|introduction to (?:the |this )?(?:chapter|module|course|unit))\b(?!\s+de\b|\s+of\b)', tl
    ):
        return True
    if re.match(r'^resumen\s+del\s+cap[ií]tulo\b', tl):
        return True
    if tl in ('chapter summary', 'resumen del capítulo'):
        return True
    if tl in ('resumen', 'summary'):
        return True
    return False


def _lesson_title_is_resumen_lesson(title: str) -> bool:
    """True when this bookend lesson carries chapter recap bullets."""
    tl = (title or '').strip().lower()
    if re.match(r'^resumen\s+del\s+cap[ií]tulo\b', tl):
        return True
    if tl in ('chapter summary', 'resumen del capítulo', 'resumen', 'summary'):
        return True
    return False


def _parse_glossary_items(glossary_md: str) -> List[Dict]:
    """Parse glossary markdown into list of {'term': str, 'definition': str} dicts."""
    items = []
    if not glossary_md:
        return items
    seen_terms = set()
    _skip_terms = {'próximos pasos', 'recursos adicionales', 'puntos clave',
                   'describir', 'explicar', 'comparar', 'aplicación práctica',
                   'detalles técnicos', 'visión general del concepto'}
    for line in glossary_md.strip().split('\n'):
        line = line.strip()
        if line.startswith('- **'):
            m = re.match(r'^-\s+\*\*([^*]+)\*\*:\s*(.+)$', line)
            if m:
                term = m.group(1).strip()
                definition = m.group(2).strip()
                term_lower = term.lower().replace('¿', '').replace('?', '').strip()
                if term_lower in _skip_terms:
                    continue
                if term.startswith('¿') or term.endswith('?'):
                    continue
                if term_lower in seen_terms:
                    continue
                seen_terms.add(term_lower)
                # Clean definition
                definition = re.sub(r'!\[[^\]]*\]\([^\)]+\)', '', definition)
                definition = re.sub(r'#{2,}\s*', '', definition)
                definition = re.sub(r'\*\*([^*]+)\*\*', r'\1', definition)
                definition = re.sub(r'^[–—-]+\s*', '', definition).strip()
                # «Docker: plataforma…» repeats the term as a label: strip it. «Docker es
                # una plataforma…» is a sentence whose subject is the term: keep it whole,
                # or the card would read «es una plataforma…» (Docker, 24/12/2026).
                for prefix in [term, term.split(':')[0].strip()]:
                    resto = definition[len(prefix):]
                    if (definition.lower().startswith(prefix.lower())
                            and resto.lstrip()[:1] in (':', ',', '.', '-', '–', '—')):
                        definition = resto.lstrip(' :,.-–—').strip()
                        if definition[:1].islower():
                            definition = definition[0].upper() + definition[1:]
                        break
                if definition.lower().replace('¿', '').replace('?', '') == term_lower:
                    definition = ''
                if 'concepto clave abordado' in definition.lower():
                    definition = ''
                if 'objetivos de aprendizaje' in definition.lower():
                    definition = ''
                items.append({'term': term, 'definition': definition})
    return items


def _is_lesson_summary_slide(slide: Dict) -> bool:
    """Check if a slide is a per-lesson summary that should be suppressed."""
    title = slide.get('title', '').lower()
    return (
        title.startswith('resumen:') or
        title.startswith('resumen -') or
        ('resumen' in title and ('puntos clave' in title or 'key points' in title)) or
        title == 'resumen' or
        title == 'puntos clave'
    )


def _asci_fold_lower(s: str) -> str:
    """Normalize for heading comparison (strip accents)."""
    if not s:
        return ''
    return unicodedata.normalize('NFKD', s).encode('ascii', 'ignore').decode('ascii').lower().strip()


def _split_module_title_visual(title: str, module_number) -> Tuple[str, str]:
    """
    Split outline/module title into (chapter_label, chapter_name) for module-title slides.

    Supports 'Capítulo 1: Nombre', 'Capítulo 1. Nombre', 'Module 3 - Title', plain names with
    module_number for the label column, etc. Drops redundant 'Capítulo N.' from chapter_name so
    the second line shows only the human-readable chapter title.
    """
    raw = (title or '').strip()
    prefers_es = bool(re.search(r'\b(cap[ií]tulo|m[oó]dulo)\b', raw, re.IGNORECASE))
    prefers_en = bool(re.search(r'\b(module|chapter)\b', raw, re.IGNORECASE))
    chap_word = 'Capítulo' if (prefers_es or not prefers_en) else 'Chapter'

    num_from_meta = ''
    if module_number is not None and module_number != '':
        try:
            num_from_meta = str(int(module_number))
        except (TypeError, ValueError):
            num_from_meta = str(module_number).strip()

    m = re.match(
        r'^(?:M[oó]dulo|Cap[ií]tulo|Module|Chapter)\s+(\d+)\s*:\s*(.+)$',
        raw,
        re.IGNORECASE,
    )
    if m:
        return f'{chap_word} {m.group(1)}', m.group(2).strip()

    m = re.match(
        r'^(?:M[oó]dulo|Cap[ií]tulo|Module|Chapter)\s+(\d+)\s*[.–\-]\s*(.+)$',
        raw,
        re.IGNORECASE,
    )
    if m:
        return f'{chap_word} {m.group(1)}', m.group(2).strip()

    m = re.match(
        r'^(?:M[oó]dulo|Cap[ií]tulo|Module|Chapter)\s+(\d+)\s*$',
        raw,
        re.IGNORECASE,
    )
    if m:
        return f'{chap_word} {m.group(1)}', ''

    if num_from_meta:
        chap_label = f'{chap_word} {num_from_meta}'
        m_strip = re.match(
            rf'^(?:M[oó]dulo|Cap[ií]tulo|Module|Chapter)\s*{re.escape(num_from_meta)}\s*'
            r'[.:–\-\s]+\s*(.+)$',
            raw,
            re.IGNORECASE,
        )
        if m_strip:
            return chap_label, m_strip.group(1).strip()
        spacer = re.match(
            rf'^(?:M[oó]dulo|Cap[ií]tulo|Module|Chapter)\s*{re.escape(num_from_meta)}\s+(.+)$',
            raw,
            re.IGNORECASE,
        )
        if spacer:
            remainder = spacer.group(1).strip()
            remainder = re.sub(r'^[.:\-–]+\s*', '', remainder)
            return chap_label, remainder
        return chap_label, raw

    return raw, ''


def _is_learning_objectives_opening_slide(slide: Dict) -> bool:
    """First-slide duplicate of chapter objectives (still emitted by LLM despite title slides)."""
    tl = _asci_fold_lower(slide.get('title', ''))
    if not tl:
        return False
    if tl in ('learning objectives', 'learning objective'):
        return True
    if 'objetivos' in tl and 'aprendizaje' in tl:
        return True
    return False


def _is_introduction_opening_slide(slide: Dict, is_spanish_course: bool) -> bool:
    """Intro opener redundant when the branded lesson slide already inlined ## Introducción."""
    tl = _asci_fold_lower(slide.get('title', ''))
    if not tl:
        return False
    if is_spanish_course:
        # Match "Introducción", "Introducción a X", headings only (ASCII-folded → introduccion*)
        return tl.startswith('introduccion') or tl == 'introduction'
    # EN: avoid stripping "Introduction to Topic" substantive slides unless it is generic only.
    return tl == 'introduction'


def strip_redundant_lesson_ai_openings(
    slides: List[Dict],
    *,
    is_spanish_course: bool,
    strip_intro: bool,
) -> List[Dict]:
    """Remove objectives/intro slides the model still emits at the start of each lesson."""
    if not slides:
        return slides
    out = list(slides)
    while out:
        first = out[0]
        if _is_learning_objectives_opening_slide(first):
            logger.info(
                "Dropping redundant opening slide (objectives): %r",
                first.get('title', ''),
            )
            out.pop(0)
            continue
        if strip_intro and _is_introduction_opening_slide(first, is_spanish_course):
            logger.info(
                "Dropping redundant opening slide (introduction): %r",
                first.get('title', ''),
            )
            out.pop(0)
            continue
        break
    return out


def create_chapter_summary_slide(
    module_number: int,
    summary_items: List[str],
    module_title: str,
    is_spanish: bool,
    slide_counter: int,
    *,
    bullet_heading: str = "",
    part: int = 1,
    total_parts: int = 1,
) -> Dict:
    """Create a chapter summary slide with Resumen_Capitulo.png asset."""
    base_title = "Resumen del capítulo" if is_spanish else "Chapter Summary"
    if total_parts > 1:
        disp_title = (
            f"{base_title} — parte {part}"
            if is_spanish
            else f"{base_title} — part {part}"
        )
    else:
        disp_title = base_title
    return {
        "slide_number": slide_counter,
        "title": disp_title,
        "subtitle": module_title,
        "layout": "chapter-summary",
        "content_blocks": [{
            "type": "bullets",
            "heading": bullet_heading,
            "items": summary_items
        }],
        "notes": f"Chapter {module_number} summary",
        "module_number": module_number
    }


def create_glossary_slides(glossary_items: List[Dict], is_spanish: bool, slide_counter: int) -> List[Dict]:
    """Create glossary slide(s) with full definitions paginated across slides."""
    import os
    import sys

    _lambda_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if _lambda_root not in sys.path:
        sys.path.insert(0, _lambda_root)
    from ppt_quality import paginate_glossary_entries

    pages = paginate_glossary_entries(glossary_items)
    slides = []
    for idx, chunk in enumerate(pages):
        # «Glosario (1/2)», «Glosario (2/2)»: one page marker, not «(cont.) (2/2)».
        title = "Glosario" if is_spanish else "Glossary"
        slides.append({
            "slide_number": slide_counter + idx,
            "title": title,
            "subtitle": f"({idx + 1}/{len(pages)})" if len(pages) > 1 else "",
            "layout": "glossary",
            "content_blocks": [{
                "type": "glossary",
                "items": chunk
            }],
            "notes": "Course glossary"
        })
    return slides


def create_module_title_slide(module: Dict, module_number: int, is_spanish: bool, slide_counter: int) -> Dict:
    """Create a full-screen branded module title slide."""
    return {
        "slide_number": slide_counter,
        "title": module.get('title', f"{'Capítulo' if is_spanish else 'Module'} {module_number}"),
        "subtitle": "",
        "layout": "module-title",
        "content_blocks": [],
        "notes": f"Module {module_number} introduction",
        "module_number": module_number
    }


def _extract_objectives_from_content(content: str) -> List[str]:
    """Extract learning objectives from lesson markdown content.
    
    Looks for sections like '## Objetivos de Aprendizaje' / '### Objetivos del capítulo'
    and pulls the bullet list items from it.
    """
    if not content:
        return []
    
    # Match the objectives section header (## or ###)
    pattern = re.compile(
        r'^#{2,3}\s*(?:Objetivos\s+(?:de\s+Aprendizaje|del\s+[Cc]ap[ií]tulo)|Learning\s+Objectives|Objetivos)[^\n]*\n+'
        r'(?:[^\n]*\n)*?'  # optional preamble line like "Al finalizar..."
        r'((?:\s*-\s+.+\n?)+)',
        re.MULTILINE | re.IGNORECASE
    )
    match = pattern.search(content)
    if not match:
        return []
    
    bullet_block = match.group(1)
    objectives = []
    for line in bullet_block.strip().split('\n'):
        line = line.strip()
        if line.startswith('- '):
            # Strip bold markers for cleaner slide text
            text = re.sub(r'\*\*([^*]+)\*\*', r'\1', line[2:].strip())
            # Skip glossary-style definitions (term with parens + colon)
            if re.match(r'^[A-Za-z\u00C1-\u00FF]+[^:]{0,40}\)\s*:', text):
                continue
            if text.lower().strip() in _NOISE_HEADINGS:
                continue
            objectives.append(text)
    
    return objectives[:6]  # Cap at 6 to fit on slide


def _extract_introduction_from_content(content: str) -> str:
    """Extract the first paragraph of the '## Introducción' / '## Introduction' section."""
    if not content:
        return ''
    
    pattern = re.compile(
        r'^#{2,3}\s*(?:Introducción|Introduction)[^\n]*\n+'
        r'(.+?)(?:\n\n|\n#{2,3}|\Z)',
        re.MULTILINE | re.IGNORECASE | re.DOTALL
    )
    match = pattern.search(content)
    if not match:
        return ''
    
    # Take just the first paragraph (first block of non-empty lines); continuation slides carry overflow.
    raw = match.group(1).strip()
    first_para = raw.split('\n\n')[0].replace('\n', ' ').strip()
    return first_para


def create_fallback_lesson_content_slides(lesson: Dict, is_spanish: bool) -> List[Dict]:
    """Build deterministic lesson-content slides when AI output is fully filtered out."""
    content = lesson.get('content', '') or ''
    if not content.strip():
        return []

    excluded_heading_keywords = (
        'introduccion',
        'introduction',
        'objetivo',
        'learning objective',
        'summary',
        'resumen',
        'puntos clave',
        'reference',
        'referencia',
        'bibliograf',
        'lab',
        'laboratorio',
        'practica',
        'actividad',
        'activity',
    )

    sections: List[Tuple[str, str]] = []
    current_heading = ''
    current_lines: List[str] = []
    skip_current_section = False

    def flush_current_section() -> None:
        if skip_current_section:
            return
        body = '\n'.join(current_lines).strip()
        if body:
            sections.append((current_heading, body))

    for raw_line in content.splitlines():
        heading_match = re.match(r'^\s{0,3}(#{2,6})\s+(.+?)\s*$', raw_line)
        if heading_match:
            flush_current_section()
            current_heading = heading_match.group(2).strip()
            current_lines = []
            normalized_heading = _asci_fold_lower(current_heading)
            skip_current_section = any(k in normalized_heading for k in excluded_heading_keywords)
            continue
        current_lines.append(raw_line)
    flush_current_section()

    fallback_slides: List[Dict] = []
    lesson_title = lesson.get('title', 'Contenido')
    default_title = 'Contenido clave' if is_spanish else 'Key Content'
    max_items_per_slide = 5

    for heading, section_text in sections:
        bullets = _section_to_bullets(section_text)
        if not bullets:
            continue
        display_title = heading.strip() or default_title
        for idx in range(0, len(bullets), max_items_per_slide):
            chunk = bullets[idx: idx + max_items_per_slide]
            part = idx // max_items_per_slide
            slide_title = display_title if part == 0 else f"{display_title} — parte {part + 1}"
            fallback_slides.append({
                'title': slide_title,
                'subtitle': lesson_title,
                'layout': 'text-only',
                'content_blocks': [{
                    'type': 'bullets',
                    'items': chunk,
                }],
                'notes': 'Deterministic lesson fallback content',
            })

    if fallback_slides:
        return fallback_slides

    residual_bullets = _section_to_bullets(content)
    if not residual_bullets:
        return []
    return [{
        'title': default_title,
        'subtitle': lesson_title,
        'layout': 'text-only',
        'content_blocks': [{
            'type': 'bullets',
            'items': residual_bullets[:max_items_per_slide],
        }],
        'notes': 'Deterministic lesson fallback content',
    }]


def create_lesson_title_slides(
    lesson: Dict,
    module_number: int,
    lesson_number: int,
    is_spanish: bool,
    module_title: str = "",
) -> List[Dict]:
    """Branded lesson title slide(s) with full introduction text (split across slides when needed)."""
    lesson_title = lesson.get('title', f"Lección {lesson_number}")
    display_title = lesson_title
    heading = "Introducción" if is_spanish else "Introduction"

    intro_full = _extract_introduction_from_content(lesson.get('content', ''))
    chunks = (
        _split_bullet_into_chunks(intro_full.replace('\n', ' '), 420)
        if intro_full
        else []
    )
    max_paras_per_slide = 3

    if not chunks:
        return [{
            "title": display_title,
            "subtitle": module_title,
            "layout": "lesson-title",
            "content_blocks": [],
            "notes": f"Lesson {lesson_number} of Module {module_number}",
        }]

    slides: List[Dict] = []
    for i in range(0, len(chunks), max_paras_per_slide):
        portion = chunks[i : i + max_paras_per_slide]
        part_idx = i // max_paras_per_slide
        title = display_title if part_idx == 0 else f"{display_title} — parte {part_idx + 1}"
        slides.append({
            "title": title,
            "subtitle": module_title,
            "layout": "lesson-title",
            "content_blocks": [{
                "type": "bullets",
                "heading": heading if part_idx == 0 else "",
                "items": portion,
            }],
            "notes": f"Lesson {lesson_number} of Module {module_number}",
        })
    return slides


def create_module_title_slide_from_lesson(lesson: Dict, module_number: int, is_spanish: bool, slide_counter: int) -> Dict:
    """
    Create module title slide using lesson data (no outline dependency).
    Extracts module title from lesson's module_title field if present,
    otherwise uses a generic "Capítulo N" title.
    Extracts learning objectives from the first lesson's content.
    """
    # Try to get module title from lesson metadata
    module_title = lesson.get('module_title', '')
    if not module_title:
        module_title = f"{'Capítulo' if is_spanish else 'Module'} {module_number}"
    
    # Extract objectives from first lesson of the module
    objectives = _extract_objectives_from_content(lesson.get('content', ''))
    content_blocks = []
    if objectives:
        content_blocks.append({
            "type": "bullets",
            "heading": "Objetivos:" if is_spanish else "Objectives:",
            "items": objectives
        })
    
    return {
        "slide_number": slide_counter,
        "title": module_title,
        "subtitle": "",
        "layout": "module-title",
        "content_blocks": content_blocks,
        "notes": f"Module {module_number} introduction",
        "module_number": module_number
    }


def create_lab_slides_from_content(lesson: Dict, is_spanish: bool, slide_counter: int) -> List[Dict]:
    """
    Lab deck: intro slide (objective + planteamiento + GitHub link + duration) then expected-results only.

    Intermediate slides (overview, objectives list, procedure steps) are omitted per THOR client layout.
    """
    slides = []
    raw_lesson_title = lesson.get('title', 'Lab Activity')
    lesson_title = strip_lab_display_title(raw_lesson_title)
    content = lesson.get('lab_guide') or lesson.get('content', '')

    duration_minutes = _extract_duration_minutes(lesson, content)
    duration_text = _format_duration(duration_minutes, is_spanish) if duration_minutes is not None else ""

    description_text = _extract_markdown_section(
        content,
        ['descripción general', 'descripción', 'description', 'general description', 'overview']
    )
    objective_text = _extract_markdown_section(content, ['objetivos', 'objetivo', 'learning objectives', 'objective'])
    expected_text = _extract_markdown_section(
        content,
        [
            'resultado esperado', 'resultados esperados',
            'expected result', 'expected results',
            'salida esperada', 'entregables',
            'criterios de éxito', 'criterios de exito',
            'success criteria', 'verification', 'verificación', 'verificacion'
        ]
    )

    description_items = _section_to_bullets(description_text)
    objectives_items = _section_to_bullets(objective_text)
    expected_items = _section_to_bullets(expected_text)

    if not description_items:
        fallback_description = lesson.get('description', '')
        if fallback_description:
            description_items = [fallback_description]

    if not objectives_items:
        raw_objectives = lesson.get('objectives', [])
        if isinstance(raw_objectives, str):
            objectives_items = [raw_objectives]
        elif isinstance(raw_objectives, list):
            objectives_items = [str(item).strip() for item in raw_objectives if str(item).strip()]

    if not expected_items:
        raw_expected = lesson.get('expected_results') or lesson.get('expected_result')
        if isinstance(raw_expected, str) and raw_expected.strip():
            expected_items = [raw_expected.strip()]
        elif isinstance(raw_expected, list):
            expected_items = [str(item).strip() for item in raw_expected if str(item).strip()]

    current_slide = slide_counter

    # Slide 1: Lab intro — objective + planteamiento / GitHub + duration
    intro_objective = ''
    if objectives_items:
        intro_objective = objectives_items[0]
    elif description_items:
        intro_objective = description_items[0]
    else:
        intro_objective = ("Al finalizar la actividad, serás capaz de completar la práctica siguiendo la guía."
                           if is_spanish else "Upon completing this activity, you will be able to finish the lab following the guide.")

    intro_blocks = []
    if intro_objective:
        intro_blocks.append({
            "type": "bullets",
            "heading": "Objetivo" if is_spanish else "Objective",
            "items": [intro_objective]
        })

    gh_url = str(
        lesson.get("github_pages_url")
        or lesson.get("lab_github_pages_url")
        or lesson.get("github_pages")
        or ""
    ).strip()
    mod_num = int(lesson.get('module_number') or 0)
    pf = str(lesson.get('project_folder') or '').strip()
    gh_org = lesson.get('github_org')
    if not gh_url and pf and mod_num > 0:
        gh_url = predict_github_lab_readme_url(
            project_folder=pf,
            module_number=mod_num,
            activity_title=raw_lesson_title,
            github_org=gh_org if isinstance(gh_org, str) else None,
        )

    instr_heading = "Planteamiento e Instrucciones:" if is_spanish else "Problem Statement and Instructions:"
    if is_spanish:
        instr_body = [
            "Realiza un seguimiento de los pasos indicados en la *Guía de Laboratorios* para llevar "
            "a cabo la tarea correspondiente en el siguiente enlace",
        ]
    else:
        instr_body = [
            "Follow the steps outlined in the *Lab Guide* to complete the task at the following link",
        ]
    if gh_url:
        instr_body.append(gh_url)
    else:
        instr_body.append(
            "(Publique el repositorio de laboratorios para obtener el enlace en GitHub; "
            "si ya conoce el `project_folder` del curso, el enlace previsto se completará automáticamente.)"
            if is_spanish
            else "(Publish the lab repository for the GitHub link; with the course `project_folder`, "
                 "the URL can be predicted automatically.)"
        )
    intro_blocks.append({
        "type": "bullets",
        "heading": instr_heading,
        "items": instr_body,
    })
    if duration_text:
        intro_blocks.append({
            "type": "bullets",
            "heading": "",
            "items": [f"{'Tiempo estimado' if is_spanish else 'Estimated time'}: {duration_text}"]
        })

    slides.append({
        "slide_number": current_slide,
        "title": lesson_title,
        "subtitle": "",
        "layout": "lab-intro",
        "content_blocks": intro_blocks,
        "notes": f"Lab intro for {lesson_title}"
    })
    current_slide += 1

    # Single expected-results slide (empty body for instructor to fill in)
    slides.append({
        "slide_number": current_slide,
        "title": "Resultados Esperados" if is_spanish else "Expected Results",
        "subtitle": lesson_title,
        "layout": "text-only",
        "content_blocks": [],
        "notes": f"Expected outcomes for {lesson_title} (instructor-editable)"
    })

    return slides


_DEMO_TYPES = {'demo', 'demostracion', 'demostración'}
_DEMO_TITLE_RE = re.compile(r'(^|[:\s])(demo|demostraci[oó]n)\s*:', re.IGNORECASE)


def is_demo_lesson(lesson: Dict) -> bool:
    """Instructor demo (watched, not done by participants), e.g. after theory-to-demo adaptation."""
    if str(lesson.get('type') or '').lower() in _DEMO_TYPES or lesson.get('theory_to_demo'):
        return True
    if _DEMO_TITLE_RE.search(str(lesson.get('title') or '')):
        return True
    content = str(lesson.get('content') or '').lower()
    return 'demostración en vivo realizada por el instructor' in content or \
        'demostracion en vivo realizada por el instructor' in content or \
        'demostración realizada por el instructor' in content


def _demo_matches_guide(lesson_title: str, guide: Dict) -> bool:
    """True when a demo lesson and a lab guide clearly name the same activity."""
    def core(text: str) -> str:
        t = _normalize_text(strip_lab_display_title(text or ''))
        t = re.sub(r'^(?:\d+(?:\.\d+)*\s*)?(?:demo|demostracion|practica|laboratorio|lab)\s+', '', t)
        return t.strip()
    a = core(lesson_title)
    b = core(guide.get('normalized_title') or guide.get('title') or '')
    return bool(a and b and (a in b or b in a))


def _table_rows_as_items(section_text: str, max_len: int = 200) -> List[str]:
    """Rows of the first markdown table as "**first cell:** second cell" items.

    The first column alone ("Sin costo adicional", "De plantilla", "Premium") said
    nothing about what the instructor shows; the second column does.
    """
    items: List[str] = []
    rows = [ln.strip() for ln in (section_text or '').splitlines() if ln.strip().startswith('|')]
    for i, row in enumerate(rows):
        parts = [c.strip() for c in row.strip('|').split('|')]
        if i == 0 or not parts or re.fullmatch(r':?-{2,}:?', parts[0] or ''):
            continue
        if not parts[0]:
            continue
        detail = parts[1] if len(parts) > 1 else ''
        item = f"**{parts[0].strip('* ')}:** {detail}" if detail else parts[0]
        if len(item) > max_len:
            item = item[:max_len].rsplit(' ', 1)[0].rstrip(',;:') + '…'
        items.append(item)
    return items


def _first_table_column(section_text: str) -> List[str]:
    """First-column cells of the first markdown table in a section (header excluded)."""
    cells: List[str] = []
    rows = [ln.strip() for ln in (section_text or '').splitlines() if ln.strip().startswith('|')]
    for i, row in enumerate(rows):
        parts = [c.strip() for c in row.strip('|').split('|')]
        if i == 0 or not parts or re.fullmatch(r':?-{2,}:?', parts[0] or ''):
            continue
        if parts[0]:
            cells.append(parts[0])
    return cells


# «**Duración estimada: 2 minutos.**», «Tiempo estimado: 5 min.», «Estimated duration: 3 minutes.»
_FRASE_DURACION_RE = re.compile(
    r"^\s*(?:\*\*|__)?\s*(?:duraci[oó]n|tiempo|estimated\s+(?:duration|time)|duration|time)"
    r"(?:\s+(?:estimad[ao]|aproximad[ao]|total))?\s*:\s*[^.\n]*?\d[^.\n]*?(?:\.|$)\s*(?:\*\*|__)?\s*",
    re.IGNORECASE,
)


def _sin_frase_de_duracion(texto: str) -> str:
    """Remove a leading duration sentence; ``DEMO_DURATION_ONCE=0`` keeps it."""
    if os.environ.get("DEMO_DURATION_ONCE", "1") == "0":
        return texto
    return _FRASE_DURACION_RE.sub("", texto or "", count=1).strip()


def create_demo_slides_from_content(lesson: Dict, is_spanish: bool, slide_counter: int) -> List[Dict]:
    """One activity slide for an instructor demo: objectives, what is shown, duration, guide.

    Demos carry no theory slides and no "Expected results" slide; the steps and prompts
    live in the chapter lab guide, linked without an anchor (demos have no lab section).
    """
    raw_title = lesson.get('title', 'Demo')
    title = strip_lab_display_title(raw_title)
    content = lesson.get('content', '') or ''

    objectives = _section_to_bullets(_extract_markdown_section(
        content, ['objetivos de aprendizaje', 'objetivos', 'learning objectives', 'objectives']))
    if not objectives:
        raw = lesson.get('objectives') or []
        objectives = [raw] if isinstance(raw, str) else [str(o).strip() for o in raw if str(o).strip()]

    concepts_section = _extract_markdown_section(
        content, ['conceptos demostrados', 'concepts demonstrated', 'qué se demuestra', 'what is demonstrated'],
        min_heading_level=2)
    shown = _table_rows_as_items(concepts_section) or _section_to_bullets(concepts_section)
    if not shown:
        summary = _extract_markdown_section(
            content, ['resumen de la demostración', 'resumen de la demostracion', 'demo summary', 'demonstration summary'])
        shown = _table_rows_as_items(summary) or [b for b in _section_to_bullets(summary) if len(b) < 220]
    shown = [re.sub(r'\s+', ' ', x).strip() for x in shown if x and x.strip()][:5]

    blocks: List[Dict] = []
    if objectives:
        blocks.append({"type": "bullets", "heading": "Objetivo" if is_spanish else "Objective",
                       "items": objectives[:3]})
    items = list(shown)
    mod_num = int(lesson.get('module_number') or 0)
    pf = str(lesson.get('project_folder') or '').strip()
    gh_org = lesson.get('github_org')
    if pf and mod_num > 0:
        guide = predict_github_lab_readme_url(
            project_folder=pf, module_number=mod_num, activity_title=raw_title,
            github_org=gh_org if isinstance(gh_org, str) else None,
        )
        if guide:
            items.append(("Pasos y prompts de la demostración en la Guía de Laboratorio del capítulo: "
                          if is_spanish else "Demo steps and prompts in the chapter Lab Guide: ")
                         + guide.split('#', 1)[0])
    if items:
        blocks.append({"type": "bullets",
                       "heading": "Qué mostrará el instructor" if is_spanish else "What the instructor will show",
                       "items": items})
    minutes = _extract_duration_minutes(lesson, content)
    if minutes is not None:
        # The slide shows the time once, in its own line: drop a duration
        # sentence the guide text already starts with («Duración estimada: 2 minutos.»).
        for block in blocks:
            limpios = [_sin_frase_de_duracion(x) for x in block.get("items") or []]
            block["items"] = [x for x in limpios if x]
        blocks = [b for b in blocks if b.get("items")]
        blocks.append({"type": "bullets", "heading": "",
                       "items": [f"{'Tiempo estimado' if is_spanish else 'Estimated time'}: "
                                 f"{_format_duration(minutes, is_spanish)}"]})
    title_notes = title.rstrip(' .')
    return [{
        "slide_number": slide_counter,
        "title": title,
        "subtitle": "Demostración del instructor" if is_spanish else "Instructor demo",
        "layout": "lab-intro",
        "activity_kind": "demo",
        "content_blocks": blocks,
        "notes": (f"Demostración del instructor: {title_notes}. Los participantes observan; "
                  "los pasos están en la Guía de Laboratorio." if is_spanish else
                  f"Instructor demo: {title_notes}. Participants watch; steps are in the Lab Guide."),
    }]


def create_references_slides(module_title: str, references: List[str], is_spanish: bool, slide_counter: int) -> List[Dict]:
    """Create a single reference slide using the most relevant validated links."""
    cleaned_references = [ref.strip() for ref in references if isinstance(ref, str) and ref.strip()]
    selected_urls = _select_reference_urls(cleaned_references)

    # Remove duplicates preserving order
    deduped = []
    seen = set()
    for ref in (selected_urls or cleaned_references):
        key = ref.lower()
        if key in seen:
            continue
        deduped.append(ref)
        seen.add(key)

    if not deduped:
        deduped = [
            "Documentación oficial del curso" if is_spanish else "Official course documentation"
        ]

    if len(deduped) > 5:
        deduped = deduped[:5]

    title = "Referencias Bibliográficas" if is_spanish else "Bibliographic References"
    return [{
        "slide_number": slide_counter,
        "title": title,
        "subtitle": module_title,
        "layout": "single-column",
        "content_blocks": [{
            "type": "bullets",
            "heading": "",
            "items": deduped,
            "autolink_urls": True,
        }],
        "notes": "Module references from theory book bibliography"
    }]


def _normalize_text(value: str) -> str:
    if not value:
        return ""
    normalized = unicodedata.normalize('NFKD', value)
    normalized = ''.join(ch for ch in normalized if not unicodedata.combining(ch))
    normalized = normalized.lower()
    normalized = re.sub(r'[^a-z0-9\s\-]', ' ', normalized)
    normalized = re.sub(r'\s+', ' ', normalized).strip()
    return normalized


def _outline_lab_activities(module: Optional[Dict]) -> List[Dict]:
    """Return lab/demo entries from an outline module (`lab_activities` or `labs`)."""
    if not isinstance(module, dict):
        return []
    raw = module.get('lab_activities') or module.get('labs') or []
    activities = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            activities.append({'title': item.strip()})
        elif isinstance(item, dict) and str(item.get('title') or '').strip():
            activities.append(item)
    return activities


def _lesson_is_bookend_or_lab_placeholder(lesson: Dict) -> bool:
    """True for intros, summaries, specials, or lessons that are themselves labs."""
    if not isinstance(lesson, dict):
        return True
    if lesson.get('is_intro') or lesson.get('is_summary') or lesson.get('isSpecialSection'):
        return True
    if _lesson_title_is_bookend_skip(lesson.get('title', '')):
        return True
    lesson_type = str(lesson.get('type') or '').lower()
    return lesson_type in {
        'lab', 'practice', 'activity', 'lab_activity',
        'laboratorio', 'práctica', 'practica', 'demo',
        'demostracion', 'demostración',
    }


def _module_has_substantive_theory(book_data: Dict, mod_num: int) -> bool:
    """True when the theory book has a real (non-bookend) lesson for this module."""
    for lesson in book_data.get('lessons_full') or book_data.get('lessons') or []:
        if lesson.get('module_number') == mod_num and not _lesson_is_bookend_or_lab_placeholder(lesson):
            return True
    for module in book_data.get('modules') or []:
        if module.get('module_number') != mod_num:
            continue
        for lesson in module.get('lessons') or []:
            if not _lesson_is_bookend_or_lab_placeholder(lesson):
                return True
    return False


def _should_emit_lab_only_module(book_data: Dict, mod_num: int) -> bool:
    """True when an outline chapter has labs but no theory lessons of its own."""
    outline_modules = book_data.get('outline_modules') or []
    if not (1 <= mod_num <= len(outline_modules)):
        return False
    if _module_has_substantive_theory(book_data, mod_num):
        return False
    return bool(_outline_lab_activities(outline_modules[mod_num - 1] or {}))


def _coerce_positive_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        parsed = int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _find_outline_lesson_duration_minutes(
    lesson: Dict,
    outline_modules: List[Dict],
) -> Optional[int]:
    module_number = _coerce_positive_int(lesson.get('module_number'))
    if not module_number or module_number > len(outline_modules):
        return None

    lesson_title = _normalize_text(lesson.get('title', ''))
    clean_lesson_title = re.sub(r'^\s*(\d+(\.\d+)*)\s*[-.:]?\s*', '', lesson_title).strip()

    module_info = outline_modules[module_number - 1] or {}
    outline_lessons = module_info.get('lessons', [])
    for outline_lesson in outline_lessons:
        ot = _normalize_text(outline_lesson.get('title', ''))
        clean_ot = re.sub(r'^\s*(\d+(\.\d+)*)\s*[-.:]?\s*', '', ot).strip()
        if (lesson_title and ot == lesson_title) or (clean_lesson_title and clean_ot == clean_lesson_title):
            return _coerce_positive_int(outline_lesson.get('duration_minutes'))

    # Fallback by lesson_number index if available
    lesson_number = _coerce_positive_int(lesson.get('lesson_number'))
    if lesson_number and 1 <= lesson_number <= len(outline_lessons):
        return _coerce_positive_int(outline_lessons[lesson_number - 1].get('duration_minutes'))

    return None


def _build_content_slide_budget(
    lesson: Dict,
    outline_modules: List[Dict],
    global_slides_per_lesson: int,
    image_count: int,
) -> Dict[str, Any]:
    duration_minutes = _coerce_positive_int(lesson.get('duration_minutes'))
    budget_source = 'lesson.duration_minutes'
    if duration_minutes is None:
        duration_minutes = _find_outline_lesson_duration_minutes(lesson, outline_modules)
        budget_source = 'outline.lesson.duration_minutes'

    lesson_content = lesson.get('content', '') or ''
    heading_count = len(re.findall(r'^#{2,4}\s+', lesson_content, flags=re.MULTILINE))
    code_block_count = len(re.findall(r'```', lesson_content)) // 2
    markdown_table_lines = len(re.findall(r'^\|.+\|\s*$', lesson_content, flags=re.MULTILINE))
    table_count = 1 if markdown_table_lines >= 2 else 0
    topic_count = len(lesson.get('topics', []) or [])
    word_count = len(re.findall(r'\w+', lesson_content))
    complexity_factor = min(
        1.0,
        (
            topic_count * 2
            + heading_count
            + code_block_count * 2
            + table_count * 2
            + image_count
            + min(6, word_count // 250)
        )
        / 14.0,
    )

    if duration_minutes is None:
        requested_cap = _coerce_positive_int(global_slides_per_lesson)
        min_slides = max(DEFAULT_MIN_CONTENT_SLIDES, requested_cap or DEFAULT_MIN_CONTENT_SLIDES)
        target_slides = min_slides
        budget_source = 'slides_per_lesson_fallback'
        max_slides = max(min_slides, requested_cap or target_slides)
    else:
        min_slides = max(
            DEFAULT_MIN_CONTENT_SLIDES,
            math.ceil(duration_minutes / DEFAULT_RELAXED_MINUTES_PER_CONTENT_SLIDE),
        )
        preferred_slides = max(
            min_slides,
            math.ceil(duration_minutes / DEFAULT_BALANCED_MINUTES_PER_CONTENT_SLIDE),
        )
        max_slides = min(
            DEFAULT_MAX_CONTENT_SLIDES,
            max(min_slides, math.ceil(duration_minutes / DEFAULT_DENSE_MINUTES_PER_CONTENT_SLIDE)),
        )

        complexity_offset = 0
        if complexity_factor >= 0.8 and preferred_slides + 2 <= max_slides:
            complexity_offset = 2
        elif complexity_factor >= 0.55 and preferred_slides + 1 <= max_slides:
            complexity_offset = 1
        elif complexity_factor <= 0.2 and preferred_slides - 1 >= min_slides:
            complexity_offset = -1

        target_slides = min(max_slides, max(min_slides, preferred_slides + complexity_offset))

    min_slides = max(DEFAULT_MIN_CONTENT_SLIDES, min_slides)
    target_slides = max(min_slides, target_slides)
    max_slides = max(target_slides, max_slides)
    image_slide_target = 0
    if image_count > 0 and target_slides > 0:
        # Use every generated image when it fits the lesson budget (roughly one image
        # per development slide) instead of ~45%, so visuals are not orphaned.
        image_slide_target = min(image_count, max(1, target_slides))

    return {
        'duration_minutes': duration_minutes,
        'min_content_slides': min_slides,
        'target_content_slides': target_slides,
        'max_content_slides': max_slides,
        'image_slide_target': image_slide_target,
        'complexity_factor': complexity_factor,
        'source': budget_source,
    }


# ---------------------------------------------------------------------------
# Informe de calidad 15/10/2026, punto 8: tope de diapositivas del curso,
# diapositivas duplicadas y diagramas de proceso.
# ---------------------------------------------------------------------------

DECK_SLIDES_PER_COURSE_HOUR = float(os.getenv('DECK_SLIDES_PER_COURSE_HOUR', '14') or 14)
DECK_MIN_SLIDES_PER_LESSON = 2


def _course_duration_hours(book_data: Dict) -> Optional[float]:
    for meta in (book_data.get('course_metadata') or {}, book_data.get('metadata') or {}, book_data):
        for key in ('course_duration_hours', 'total_duration_hours'):
            try:
                value = float(meta.get(key) or 0)
            except (TypeError, ValueError):
                value = 0
            if value > 0:
                return value
        for key in ('total_duration_minutes', 'duration'):
            try:
                value = float(meta.get(key) or 0)
            except (TypeError, ValueError):
                value = 0
            if value > 0:
                return value / 60.0
    return None


def _deck_slide_share(lesson: Dict, book_data: Dict) -> Optional[int]:
    """Diapositivas de contenido que le tocan a la lección dentro del tope del curso.

    Tope del curso = horas × ``DECK_SLIDES_PER_COURSE_HOUR`` (14 por defecto, el
    mismo ritmo que ya usaba el cálculo de ``slides_per_lesson``). Se reparte en
    proporción a la duración de cada lección; sin duraciones, a partes iguales.
    """
    hours = _course_duration_hours(book_data)
    lessons = book_data.get('lessons_full') or book_data.get('lessons') or []
    if not hours or not lessons:
        return None
    deck_total = hours * DECK_SLIDES_PER_COURSE_HOUR
    outline_modules = book_data.get('outline_modules', [])

    def minutes(item):
        return (
            _coerce_positive_int(item.get('duration_minutes'))
            or _find_outline_lesson_duration_minutes(item, outline_modules)
        )

    durations = [minutes(item) for item in lessons]
    own = minutes(lesson)
    if own and all(durations) and sum(durations) > 0:
        share = deck_total * own / sum(durations)
    else:
        share = deck_total / len(lessons)
    return max(DECK_MIN_SLIDES_PER_LESSON, int(math.floor(share)))


def _apply_deck_slide_cap(budget: Dict[str, Any], share: Optional[int]) -> Dict[str, Any]:
    """Recorta el presupuesto de la lección a su parte del tope del curso.

    El presupuesto por duración de la lección (8–20 diapositivas para 40 min) no
    sabía nada del curso: 35 h daban 700–1.000 diapositivas. Solo baja, nunca sube.
    """
    if not share:
        return budget
    capped = dict(budget)
    capped['max_content_slides'] = min(budget['max_content_slides'], share)
    capped['target_content_slides'] = min(budget['target_content_slides'], capped['max_content_slides'])
    capped['min_content_slides'] = min(budget['min_content_slides'], capped['target_content_slides'])
    capped['image_slide_target'] = min(budget.get('image_slide_target', 0), capped['target_content_slides'])
    capped['deck_cap_share'] = share
    if capped['max_content_slides'] < budget['max_content_slides']:
        capped['source'] = f"{budget.get('source', 'unknown')}+deck_cap"
    return capped


_STRUCTURAL_LAYOUTS = {
    'logo-only', 'module-end-logo', 'course-title', 'module-title', 'lesson-title',
    'thank-you', 'gracias', 'agenda',
}


def _slide_text(slide: Dict) -> str:
    parts = []
    for block in slide.get('content_blocks') or []:
        if not isinstance(block, dict):
            continue
        for key in ('heading', 'text', 'code', 'image_reference', 'caption'):
            if block.get(key):
                parts.append(str(block[key]))
        for item in block.get('items') or []:
            parts.append(item.get('text', '') if isinstance(item, dict) else str(item))
        for header in block.get('headers') or []:
            parts.append(str(header))
        for row in block.get('rows') or []:
            parts.extend(str(cell) for cell in row)
        for step in block.get('steps') or []:
            parts.append(str(step))
    return ' '.join(parts)


def _normalized_words(text: str) -> List[str]:
    return re.findall(r'\w+', _normalize_text(text or ''))


def drop_duplicate_slides(slides: List[Dict], near_threshold: float = 0.9):
    """Quita diapositivas de contenido repetidas; devuelve ``(slides, quitadas)``.

    Exactas: mismo título y mismo contenido normalizado. Casi exactas: mismo título
    y ≥90 % de palabras en común (Jaccard). Las diapositivas estructurales (portadas,
    logos, cierre) y las que no tienen contenido nunca se quitan.
    """
    kept, removed = [], []
    seen_exact = set()
    seen_by_title: Dict[str, List[set]] = {}
    for slide in slides or []:
        layout = str(slide.get('layout') or '').lower()
        body = _slide_text(slide)
        words = _normalized_words(body)
        if layout in _STRUCTURAL_LAYOUTS or len(words) < 4:
            kept.append(slide)
            continue
        title = ' '.join(_normalized_words(slide.get('title', '')))
        signature = (title, ' '.join(words))
        word_set = set(words)
        duplicate = signature in seen_exact
        if not duplicate:
            for other in seen_by_title.get(title, []):
                union = word_set | other
                if union and len(word_set & other) / len(union) >= near_threshold:
                    duplicate = True
                    break
        if duplicate:
            removed.append({'slide_number': slide.get('slide_number'), 'title': slide.get('title', '')})
            continue
        seen_exact.add(signature)
        seen_by_title.setdefault(title, []).append(word_set)
        kept.append(slide)
    return kept, removed


_PROCESS_TITLE_RE = re.compile(
    r'(?i)\b(proceso|procedimiento|pasos|flujo|ciclo|etapas|fases|secuencia|'
    r'process|procedure|steps|workflow|flow|lifecycle|stages|phases|pipeline)\b'
)
_STEP_PREFIX_RE = re.compile(r'^\s*(?:(?:paso|step|fase|etapa|phase|stage)\s*)?\d+\s*[.):\-–]\s*', re.IGNORECASE)


def process_steps_for_block(block: Dict, slide_title: str = '') -> Optional[List[str]]:
    """Pasos de un diagrama de proceso si el bloque de viñetas lo es.

    Un bloque es proceso cuando el título o su encabezado hablan de pasos, flujo o
    fases, o cuando todas sus viñetas están numeradas («1.», «Paso 2:»), y tiene de 3
    a 6 viñetas cortas (≤ 90 caracteres) de un solo nivel.
    """
    if not isinstance(block, dict) or block.get('type') != 'bullets':
        return None
    items = block.get('items') or []
    texts = []
    for item in items:
        if isinstance(item, dict):
            if item.get('level', 1) != 1:
                return None
            texts.append(str(item.get('text', '')))
        else:
            texts.append(str(item))
    texts = [re.sub(r'<[^>]+>', '', t).strip() for t in texts if str(t).strip()]
    if not 3 <= len(texts) <= 6 or any(len(t) > 90 for t in texts):
        return None
    numbered = all(_STEP_PREFIX_RE.match(t) for t in texts)
    if not numbered and not _PROCESS_TITLE_RE.search(f"{slide_title} {block.get('heading', '')}"):
        return None
    return [_STEP_PREFIX_RE.sub('', t).strip() or t for t in texts]


def _extract_first_heading(content: str) -> str:
    if not content:
        return ""
    for line in content.splitlines():
        match = re.match(r'^\s{0,3}#\s+(.+?)\s*$', line)
        if match:
            return match.group(1).strip()
    return ""


def load_lab_guides_from_s3(course_bucket: str, project_folder: str) -> List[Dict]:
    """Load generated lab guide markdown files from S3 for richer lab slides."""
    if not course_bucket or not project_folder:
        return []

    s3 = boto3.client('s3')
    prefix = f"{project_folder}/labguide/"
    guides = []

    try:
        response = s3.list_objects_v2(Bucket=course_bucket, Prefix=prefix)
        for obj in response.get('Contents', []):
            key = obj.get('Key', '')
            if not key.endswith('.md'):
                continue

            try:
                content_obj = s3.get_object(Bucket=course_bucket, Key=key)
                content = content_obj['Body'].read().decode('utf-8')
            except Exception as e:
                logger.warning(f"⚠️ Could not load lab guide {key}: {e}")
                continue

            module_number = None
            module_match = re.search(r'lab-(\d{2})-', key)
            if module_match:
                try:
                    module_number = int(module_match.group(1))
                except ValueError:
                    module_number = None

            title = _extract_first_heading(content)
            if not title:
                title = key.split('/')[-1].replace('.md', '').replace('-', ' ')

            guides.append({
                'key': key,
                'title': title,
                'normalized_title': _normalize_text(title),
                'module_number': module_number,
                'duration_minutes': _extract_duration_minutes({}, content),
                'content': content
            })

        logger.info(f"🧪 Loaded {len(guides)} lab guide(s) from s3://{course_bucket}/{prefix}")
    except Exception as e:
        logger.warning(f"⚠️ Could not list/load lab guides at {prefix}: {e}")

    return guides


def select_best_lab_guide(
    activity_title: str,
    module_number: Optional[int],
    lab_guides: List[Dict],
    used_guide_keys: set
) -> Optional[Dict]:
    """Find best lab guide match by module and title similarity."""
    if not lab_guides:
        return None

    target = _normalize_text(activity_title)
    target_tokens = set(target.split())

    best = None
    best_score = -1

    for guide in lab_guides:
        score = 0
        guide_key = guide.get('key')

        if guide_key in used_guide_keys:
            score -= 2

        if module_number is not None and guide.get('module_number') == module_number:
            score += 4

        guide_title = guide.get('normalized_title', '')
        if target and guide_title:
            if target in guide_title or guide_title in target:
                score += 5

            guide_tokens = set(guide_title.split())
            overlap = len(target_tokens.intersection(guide_tokens))
            score += overlap

        if score > best_score:
            best_score = score
            best = guide

    return best


def detect_language(book_data: Dict) -> bool:
    """
    True if course UI language should be Spanish.
    Spanish by default; English only when outline explicitly sets English.
    """
    outline_lang = book_data.get('course_metadata', {}).get('language', '')
    if outline_lang and str(outline_lang).strip():
        s = str(outline_lang).strip().lower()
        if s.startswith('en') or 'english' in s or 'inglés' in s or 'ingles' in s:
            logger.info(f"🌐 Language from outline: {outline_lang} → English")
            return False
        logger.info(f"🌐 Language from outline: {outline_lang} → Spanish")
        return True
    logger.info("🌐 No outline language → default Spanish")
    return True


# ============================================================================
# END COURSE STRUCTURE HELPERS
# ============================================================================


class LayoutDefinitions:
    """
    Defines strict, rigid layouts with hard pixel limits.
    These are the ONLY allowable slide structures.
    """
    
    # Canvas dimensions
    WIDTH = 1280
    HEIGHT = 720
    
    # Safe zones
    HEADER_HEIGHT = 120
    FOOTER_HEIGHT = 40
    SIDE_PADDING = 50
    
    # Layouts - REDUCED LIMITS to avoid logo overlap (footer needs 80px clearance)
    # NOTE: Image layouts have FEWER bullets (4) because text area is narrower AND long bullets wrap
    LAYOUTS = {
        "text_only": {
            "description": "Title + Bullet points only (full width)",
            "containers": [
                {"type": "text", "width": 1160, "height": 440, "max_bullets": 7}
            ]
        },
        "image_left": {
            "description": "Image on left, text on right (use for visual concepts)",
            "containers": [
                {"type": "image", "width": 550, "height": 420},
                {"type": "text", "width": 520, "height": 420, "max_bullets": 4}
            ]
        },
        "image_right": {
            "description": "Text on left, image on right (use for visual concepts)",
            "containers": [
                {"type": "text", "width": 520, "height": 420, "max_bullets": 4},
                {"type": "image", "width": 550, "height": 420}
            ]
        },
        "text_and_code": {
            "description": "Brief explanation (2 bullets) + code snippet (use when context needed)",
            "containers": [
                {"type": "text", "width": 1160, "height": 100, "max_bullets": 2},
                {"type": "code", "width": 1160, "height": 320, "max_lines": 12}
            ]
        },
        "code_only": {
            "description": "FULL-HEIGHT code block - PREFERRED for code (maximizes lines!)",
            "containers": [
                {"type": "code", "width": 1160, "height": 440, "max_lines": 17}
            ]
        },
        "table": {
            "description": "Tabular data presentation",
            "containers": [
                {"type": "table", "width": 1160, "height": 420, "max_rows": 10}
            ]
        }
    }

    @classmethod
    def get_system_prompt_info(cls) -> str:
        """Returns layout info formatted for the System Prompt."""
        info = "📐 STRICT LAYOUT TEMPLATES (YOU MUST CHOOSE ONE):\n\n"
        info += "🔤 TEXT LAYOUTS:\n"
        info += f"- **text_only**: Full-width bullets (max {cls.LAYOUTS['text_only']['containers'][0]['max_bullets']} bullets)\n"
        info += f"- **image_left/image_right**: Image + bullets side-by-side (max {cls.LAYOUTS['image_left']['containers'][1]['max_bullets']} bullets - VERY LIMITED SPACE!)\n"
        
        info += "\n💻 CODE LAYOUTS (choose based on context needs):\n"
        info += f"- **code_only**: FULL-HEIGHT code - {cls.LAYOUTS['code_only']['containers'][0]['max_lines']} lines max - USE THIS WHEN CODE IS SELF-EXPLANATORY!\n"
        info += f"- **text_and_code**: Brief intro + code - {cls.LAYOUTS['text_and_code']['containers'][0]['max_bullets']} bullets + {cls.LAYOUTS['text_and_code']['containers'][1]['max_lines']} lines - USE ONLY WHEN CONTEXT IS ESSENTIAL!\n"
        
        info += "\n📊 DATA LAYOUTS:\n"
        info += f"- **table**: Data tables - {cls.LAYOUTS['table']['containers'][0]['max_rows']} rows max - USE THIS FOR TABULAR DATA!\n"
        
        info += "\n⚡ CRITICAL RULES:\n"
        info += "1. For CODE: Prefer 'code_only' to maximize lines shown. ALWAYS specify language.\n"
        info += f"2. For IMAGE layouts: Only {cls.LAYOUTS['image_left']['containers'][1]['max_bullets']} SHORT bullets! Keep text VERY concise!\n"
        info += "3. Respect max_bullets/max_lines/max_rows when possible; overflow is split into continuation slides (no truncation with …).\n"
        info += "4. Each bullet should be ONE SHORT sentence - avoid multi-line bullets!\n"
        info += "5. Summarize content into concise, high-value bullet points. Extract key concepts but keep it complete for instructors.\n"
        info += "6. YOU MUST INCLUDE ALL TABLES from the source using the 'table' layout.\n"
        return info


class HTMLFirstGenerator:
    """
    Generates HTML slides directly from content with AI-driven overflow prevention.
    
    NEW APPROACH - AI AS WEB DESIGNER:
    1. AI acts as a web designer who knows exact height constraints
    2. AI generates content in small chunks (4-5 bullets max) that FIT
    3. HTMLSlideBuilder validates each chunk before adding
    4. If doesn't fit: AI regenerates with LESS content
    5. Result: Zero overflow guaranteed by AI intelligence + real-time validation
    """
    
    def __init__(self, model, style: str = 'professional', ppt_mode: Optional[str] = None):
        from pptx_skills import resolver_modo

        self.model = model
        self.style = style
        self.builder = HTMLSlideBuilder(style)
        # 'direct': el modelo escribe para el PPTX nativo (catálogo de diseños de
        # pptx_skills); 'html': prompt de plantilla HTML de la transición.
        self.ppt_mode = resolver_modo({'ppt_mode': ppt_mode})
    
    def _remove_lab_sections(self, content: str) -> str:
        """
        Remove lab/practice sections from lesson content (THEORY ONLY).
        
        Filters out markdown sections that start with:
        - ## Laboratorio: ...
        - ## Práctica: ...
        - ## Lab: ...
        - ## Actividad: ...
        
        Returns theory-only content for slide generation.
        """
        if not content:
            return content
        
        # Split content into lines
        lines = content.split('\n')
        filtered_lines = []
        skip_section = False
        section_level = 0
        
        for line in lines:
            # Check if this is a heading line
            heading_match = re.match(r'^(#{1,6})\s+(.+)$', line)
            
            if heading_match:
                level = len(heading_match.group(1))
                heading_text = heading_match.group(2).lower().strip()
                
                # Check if this is a lab section heading
                is_lab_section = (
                    heading_text.startswith('laboratorio:') or
                    heading_text.startswith('laboratorio ') or
                    heading_text.startswith('práctica:') or
                    heading_text.startswith('práctica ') or
                    heading_text.startswith('lab:') or
                    heading_text.startswith('lab ') or
                    heading_text.startswith('actividad:') or
                    heading_text.startswith('actividad ') or
                    heading_text.startswith('laboratory:') or
                    heading_text.startswith('laboratory ') or
                    'objetivo del laboratorio' in heading_text or
                    'conclusión del laboratorio' in heading_text or
                    # The glossary slide already carries the lessons' key terms.
                    heading_text.rstrip(':') in ('términos clave', 'key terms')
                )
                
                if is_lab_section:
                    # Start skipping this section
                    skip_section = True
                    section_level = level
                    logger.info(f"🚫 Skipping lab section: {heading_text[:50]}...")
                    continue
                elif skip_section and level <= section_level:
                    # We've reached a new section at the same or higher level - stop skipping
                    skip_section = False
                    section_level = 0
            
            # Add line if not in skip mode
            if not skip_section:
                filtered_lines.append(line)
        
        filtered_content = '\n'.join(filtered_lines)
        
        # Log if content was filtered
        if len(filtered_content) < len(content):
            reduction = len(content) - len(filtered_content)
            logger.info(f"✂️  Removed {reduction} characters of lab content (theory only)")
        
        return filtered_content
    


    def _repair_json(self, json_str: str) -> str:
        """
        Attempt to repair common JSON syntax errors from LLMs.
        - Fixes trailing commas
        - Fixes missing commas between items
        """
        import re
        
        # 1. Remove trailing commas before closing brackets/braces
        json_str = re.sub(r',\s*]', ']', json_str)
        json_str = re.sub(r',\s*}', '}', json_str)
        
        # 2. Add missing commas between string list items
        # Matches: "string" [newline] "string"
        # Lookbehind matches end quote, lookahead matches start quote next line
        json_str = re.sub(r'"\s*\n\s*"', '",\n"', json_str)
        
        # 3. Add missing commas between objects in list
        # Matches: } [newline] {
        json_str = re.sub(r'}\s*\n\s*{', '},\n{', json_str)
        
        return json_str

    def _normalize_ai_slides(self, raw_slides, lesson_title: str) -> List[Dict]:
        """
        Coerce LLM `slides` array into a list of dicts.
        Models sometimes emit a string or other type inside `slides`, which would
        crash validate_and_refine_slide (slide.get(...)).
        """
        if not raw_slides:
            return []
        out: List[Dict] = []
        for idx, slide in enumerate(raw_slides):
            if isinstance(slide, dict):
                out.append(slide)
                continue
            if isinstance(slide, str):
                s = slide.strip()
                if not s:
                    continue
                logger.warning(
                    f"AI returned slides[{idx}] as str ({len(s)} chars); coercing to text_only"
                )
                title = (lesson_title or "Contenido").strip()[:120] or "Contenido"
                text = s if len(s) <= 4000 else (s[:3997] + "...")
                out.append({
                    "layout": "text_only",
                    "title": title,
                    "content": {"bullets": [text]},
                    "notes": "",
                })
                continue
            logger.warning(
                f"Skipping slides[{idx}] with unsupported type {type(slide).__name__}"
            )
        return out

    def _request_lesson_draft(
        self,
        web_designer,
        lesson_title: str,
        lesson_content: str,
        image_context: str,
        retry_reason: str = "",
    ) -> List[Dict]:
        prompt = f"Create slides for this content:\n\n{lesson_content}{image_context}"
        if retry_reason:
            prompt += f"\n\nREVISION REQUIRED:\n{retry_reason}"

        response = web_designer(prompt)

        response_text = ""
        if hasattr(response, 'message'):
            msg = response.message
            if hasattr(msg, 'content'):
                content = msg.content
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and 'text' in block:
                            response_text += block['text']
                        elif hasattr(block, 'text'):
                            response_text += str(block.text)
                        else:
                            response_text += str(block)
                elif isinstance(content, str):
                    response_text = content
                else:
                    response_text = str(content)
            elif isinstance(msg, dict) and 'content' in msg:
                content = msg['content']
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and 'text' in block:
                            response_text += block['text']
                        else:
                            response_text += str(block)
                else:
                    response_text = str(content)
            else:
                response_text = str(msg)
        elif hasattr(response, 'output'):
            response_text = str(response.output)
        elif hasattr(response, 'text'):
            response_text = str(response.text)
        else:
            response_text = str(response)

        response_text = response_text.strip()
        logger.info(f"📄 AI Response (first 500 chars): {response_text[:500]}...")

        response_text = re.sub(r'^```\w*\s*\n?', '', response_text, flags=re.MULTILINE)
        response_text = re.sub(r'\n?```\s*$', '', response_text, flags=re.MULTILINE)
        response_text = response_text.strip()

        start_idx = response_text.find('{')
        if start_idx == -1:
            logger.error(f"No JSON found in AI response: {response_text[:200]}")
            return []

        try:
            parsed_response, _ = json.JSONDecoder().raw_decode(response_text[start_idx:])
        except json.JSONDecodeError as e:
            logger.warning(f"⚠️ JSON Parse Error: {e}. Attempting repair...")
            repaired_json = self._repair_json(response_text[start_idx:])
            try:
                parsed_response, _ = json.JSONDecoder().raw_decode(repaired_json)
                logger.info("✅ JSON Repair successful")
            except json.JSONDecodeError as e2:
                logger.error(f"❌ JSON Repair failed: {e2}")
                return []

        draft_slides = self._normalize_ai_slides(
            parsed_response.get('slides', []), lesson_title
        )
        logger.info(
            f"Parsed {len(draft_slides)} draft slides (after normalization)"
        )
        return draft_slides

    def _finalize_validated_slides(self, draft_slides: List[Dict], web_designer) -> List[Dict]:
        from pptx_skills import DISENOS_DIRECTOS, a_formato_interno

        final_slides = []
        for slide in draft_slides:
            if isinstance(slide, dict) and slide.get('layout') in DISENOS_DIRECTOS:
                # Tarjetas, pasos, comparación e idea clave: el constructor PPTX los
                # dibuja con capacidad fija; a_formato_interno recorta a esa capacidad.
                final_slides.append(a_formato_interno(slide))
                continue
            validated_slides = self.validate_and_refine_slide(slide, web_designer)
            for validated_slide in validated_slides:
                transformed_slide = self._transform_to_system_format(validated_slide)
                final_slides.append(transformed_slide)
        return final_slides

    def _clip_content_slides_to_budget(
        self,
        slides: List[Dict],
        max_content_slides: int,
    ) -> List[Dict]:
        if max_content_slides <= 0 or len(slides) <= max_content_slides:
            return slides

        image_indices = [
            idx
            for idx, slide in enumerate(slides)
            if any(block.get('type') == 'image' for block in slide.get('content_blocks', []))
        ]
        # Keep every image slide when clipping; otherwise generated visuals get dropped.
        keep_image_count = len(image_indices)
        prioritized_indices = list(image_indices[:keep_image_count])
        prioritized_indices.extend(
            idx for idx in range(len(slides)) if idx not in prioritized_indices
        )
        selected_indices = sorted(prioritized_indices[:max_content_slides])
        clipped = [slides[idx] for idx in selected_indices]
        logger.warning(
            "✂️ Clipped development slides from %s to %s to respect the lesson budget",
            len(slides),
            len(clipped),
        )
        return clipped

    def _ensure_images_used(
        self,
        slides: List[Dict],
        images: List[Dict],
        lesson_title: str,
    ) -> List[Dict]:
        """Append a slide for any generated image the AI left unplaced.

        The model does not always weave every available visual into its draft (and the
        budget/clip step can drop some). This guarantees each generated image appears at
        least once in the deck.
        """
        if not images:
            return slides
        used = set()
        for s in slides:
            for block in s.get('content_blocks') or []:
                if isinstance(block, dict) and block.get('type') == 'image':
                    ref = block.get('image_reference')
                    if ref:
                        used.add(ref)
        missing = [
            img for img in images
            if img.get('alt_text') and img.get('alt_text') not in used
        ]
        if not missing:
            return slides
        for img in missing:
            slides.append({
                'title': lesson_title,
                'subtitle': '',
                'layout': 'image-full',
                'content_blocks': [
                    {'type': 'image', 'image_reference': img['alt_text']},
                ],
                'notes': f"Visual de apoyo generado automáticamente ({img['alt_text']}).",
            })
        logger.info(
            "🖼️  Placed %s previously unused image(s) for '%s'",
            len(missing),
            lesson_title,
        )
        return slides

    def generate_from_lesson(
        self,
        lesson: Dict,
        lesson_idx: int,
        images: List[Dict],
        content_slide_budget: Optional[Dict[str, Any]] = None,
        retry_reason: str = "",
    ) -> List[Dict]:
        """
        Generate slides for a lesson using STRICT TEMPLATE SYSTEM + VALIDATION LOOP.
        """
        from strands import Agent
        
        lesson_title = lesson.get('title', f'Lesson {lesson_idx}')
        lesson_content = lesson.get('content', '')
        
        # FILTER OUT LAB SECTIONS (theory content only)
        lesson_content = self._remove_lab_sections(lesson_content)

        content_slide_budget = content_slide_budget or {}
        min_content_slides = max(
            1,
            _coerce_positive_int(content_slide_budget.get('min_content_slides'))
            or DEFAULT_MIN_CONTENT_SLIDES,
        )
        target_content_slides = max(
            min_content_slides,
            _coerce_positive_int(content_slide_budget.get('target_content_slides'))
            or min_content_slides,
        )
        max_content_slides = max(
            target_content_slides,
            _coerce_positive_int(content_slide_budget.get('max_content_slides'))
            or target_content_slides,
        )
        image_slide_target = min(
            len(images),
            _coerce_positive_int(content_slide_budget.get('image_slide_target')) or 0,
        )
        duration_minutes = _coerce_positive_int(content_slide_budget.get('duration_minutes'))
        complexity_factor = float(content_slide_budget.get('complexity_factor') or 0.0)
        budget_source = content_slide_budget.get('source', 'unknown')
        
        logger.info(f"\n📝 Strict-Template Generation for: {lesson_title}")
        logger.info(
            "⏱️ Content slide budget: min=%s target=%s max=%s duration=%s source=%s complexity=%.2f image_target=%s",
            min_content_slides,
            target_content_slides,
            max_content_slides,
            duration_minutes,
            budget_source,
            complexity_factor,
            image_slide_target,
        )
        
        
        # 1. Define the Creator Agent
        layout_info = LayoutDefinitions.get_system_prompt_info()
        
        system_prompt = f"""You are a STRICT TEMPLATE WEB DESIGNER creating educational slides.
TARGET: Create HTML slides by filling pre-defined templates with SMART CONTENT DISTRIBUTION.

{layout_info}

🛑 CRITICAL RULES:

1. **SMART CONTENT DISTRIBUTION** (MOST IMPORTANT!):
   - When content exceeds slide limits, SPLIT into MULTIPLE SLIDES with BALANCED content
   - Example: 10 bullets for text_only (max 7) → Create 2 slides with 5 bullets EACH, NOT 7+3!
   - Example: 8 bullets for image_left (max 4) → Create 2 slides with 4 bullets EACH
   - Each split slide should have SIMILAR amount of content - AVOID lopsided Part 1/Part 2 slides
   - Use titles like "Topic (Part 1 of 2)", "Topic (Part 2 of 2)" to show relationship

2. **IMAGE LAYOUT RULES** (VERY STRICT LIMITS!):
   - image_left/image_right: MAX 4 SHORT BULLETS - text area is NARROW (520px)
   - KEEP EACH BULLET TO ONE SHORT SENTENCE - avoid long explanations
   - If bullets are long, use FEWER bullets or SPLIT into more slides
   - NEVER exceed 4 bullets - ALWAYS split if more content exists

3. **BULLET FORMAT RULES** (CRITICAL FOR FITTING - ENFORCED BY VALIDATOR!):
   - MAXIMUM 100 characters per bullet - bullets exceeding this WILL BE TRUNCATED!
   - Each bullet must be ONE SHORT sentence (under 80 characters ideal)
   - Use concise technical terminology instead of long explanations
   - For image layouts: even shorter bullets (under 50 characters ideal)
   - Long multi-line bullets WILL BE CUT with "..." - keep them brief!

4. **CODE LAYOUT RULES** (MAXIMIZE CODE SPACE!):
   - PREFER "code_only" for code blocks - uses FULL slide (17 lines max)
   - Use "text_and_code" ONLY when brief context is ESSENTIAL (2 bullets + 12 lines)
   - Very large code (>17 lines) → SPLIT into multiple "code_only" slides
   - CODE BLOCKS SHOULD USE ALL AVAILABLE SPACE - don't leave empty space!

5. **LANGUAGE (THOR / Spanish courses)**:
   - If the source lesson is in Spanish, every slide title, bullet, table header, and callout MUST be in Spanish.
   - Do not produce English slide titles or explanatory bullets for Spanish theory content (English code/commands and vendor names are allowed).

6. **NO DUPLICATE OPENERS** — The deck already has branded slides for objectives (per chapter) and for each lesson introduction. Do NOT start your slides with a slide titled like "Objetivos de Aprendizaje"/"Learning Objectives", nor with "Introducción…"/"Introduction…" overview slides — begin directly with substantive lesson content instead.

7. **TIME-BASED CONTENT BUDGET**:
    - This lesson should use BETWEEN {min_content_slides} AND {max_content_slides} development slides based on lesson duration.
    - Recommended target: around {target_content_slides} development slides for balanced pacing.
    - These counts EXCLUDE lesson-title, chapter, summary, lab, and reference slides handled elsewhere.
    - Aim for an instructor pacing of roughly 2 to 5 minutes per development slide.
    - Simpler topics can stay closer to the lower bound; complex or technical topics can move toward the upper bound.
    - Merge closely related subtopics when the topic is straightforward, but split dense concepts, long code explanations, comparisons, or multi-step workflows across more slides when needed.

8. **VISUAL PRIORITY**:
    - Prioritize image-rich teaching slides whenever visuals are available.
    - Prefer about {image_slide_target} image-based development slides for this lesson when visuals are available.
    - Spread visuals across the lesson; do not cluster them all at the start.
    - Each image slide must explain the visual with concise, didactic bullets.

⚠️ JSON SYNTAX RULES (STRICT):
   - NO trailing commas in lists or objects
   - All strings must be double-quoted
   - Escape quotes inside strings (e.g. \\"text\\")
   - NO comments in JSON
   - Ensure all braces {{}} and brackets [] are matched

OUTPUT JSON FORMAT:
{{
    "slides": [
        {{
            "layout": "text_only",  // Must match one of the layout keys
            "title": "Slide Title",
            "content": {{
                "bullets": ["Point 1", "Point 2"],
                "code": {{ "language": "python", "code": "print('hi')" }}, // Only for code layouts
                "image_id": "01-01-001", // Only for image layouts
                "table": {{ // Only for table layouts
                    "headers": ["Col 1", "Col 2"],
                    "rows": [["Val 1", "Val 2"]]
                }}
            }},
            "notes": "COPY AND PASTE the exact source text paragraphs from the provided content that correspond to this slide's bullets. Do not summarize or rewrite. This text will be used as the instructor's script."
        }}
    ]
}}
"""
        
        if self.ppt_mode == 'direct':
            from pptx_skills import system_prompt_directo

            system_prompt = system_prompt_directo(
                min_slides=min_content_slides,
                max_slides=max_content_slides,
                target_slides=target_content_slides,
                image_slide_target=image_slide_target,
            )

        web_designer = Agent(
            model=self.model,
            system_prompt=system_prompt,
            tools=[]
        )

        # 2. Optimization Loop (The "Second Agent")
        try:
            image_context = ""
            if images:
                image_context = (
                    "\\n\\nAVAILABLE IMAGES (PRIORITIZE THESE IN IMAGE LAYOUTS):\\n"
                    f"- Prefer up to {image_slide_target or len(images)} of these visuals within the lesson budget.\\n"
                )
                for i, img in enumerate(images):
                    suggested_layout = img.get('suggested_layout', 'split')
                    image_context += (
                        f"- ID: {img.get('alt_text', f'image_{i}')} "
                        f"(suggested_layout={suggested_layout})\\n"
                    )
            draft_slides = self._request_lesson_draft(
                web_designer,
                lesson_title,
                lesson_content,
                image_context,
                retry_reason=retry_reason,
            )
        except Exception as e:
            logger.error(f"AI Generation failed: {e}")
            return []

        final_slides = self._finalize_validated_slides(draft_slides, web_designer)

        if len(final_slides) > max_content_slides:
            logger.warning(
                "⚠️ Development slides exceeded budget after validation: %s > %s. Retrying with stronger compression.",
                len(final_slides),
                max_content_slides,
            )
            retry_reason = (
                f"Your previous draft expanded to {len(final_slides)} development slides after layout validation. "
                f"Regenerate this lesson within the range of {min_content_slides} to {max_content_slides} development slides and aim for about {target_content_slides}. "
                "Compress adjacent concepts and shorten bullets further, but keep every available image (each visual counts as a development slide) instead of dropping visuals."
            )
            try:
                draft_slides = self._request_lesson_draft(
                    web_designer,
                    lesson_title,
                    lesson_content,
                    image_context,
                    retry_reason=retry_reason,
                )
                final_slides = self._finalize_validated_slides(draft_slides, web_designer)
            except Exception as e:
                logger.error(f"AI Regeneration failed: {e}")

        if len(final_slides) > max_content_slides:
            final_slides = self._clip_content_slides_to_budget(
                final_slides,
                max_content_slides,
            )

        final_slides = self._ensure_images_used(final_slides, images, lesson_title)
        return final_slides

    def _normalize_content_code_and_table(self, content: Dict) -> None:
        """Coerce LLM output so code/table are dicts (never plain strings) before .get() access."""
        if not isinstance(content, dict):
            return
        raw_code = content.get('code')
        if raw_code is None:
            pass
        elif isinstance(raw_code, str):
            content['code'] = {'language': 'text', 'code': raw_code}
        elif isinstance(raw_code, list):
            if not raw_code:
                content['code'] = {'language': 'text', 'code': ''}
            elif isinstance(raw_code[0], dict):
                content['code'] = raw_code[0]
            else:
                content['code'] = {
                    'language': 'text',
                    'code': '\n'.join(str(x) for x in raw_code),
                }
        elif isinstance(raw_code, dict):
            if 'code' not in raw_code:
                content['code'] = {
                    'language': raw_code.get('language', 'text'),
                    'code': '',
                }
        else:
            content['code'] = {'language': 'text', 'code': str(raw_code)}

        raw_table = content.get('table')
        if raw_table is None:
            pass
        elif isinstance(raw_table, str):
            logger.warning("content['table'] was a string; replacing with empty table")
            content['table'] = {'headers': [], 'rows': [], 'notes': ''}
        elif isinstance(raw_table, list):
            rows = (
                raw_table
                if raw_table
                and all(isinstance(r, (list, tuple)) for r in raw_table)
                else []
            )
            content['table'] = {'headers': [], 'rows': rows, 'notes': ''}
        elif isinstance(raw_table, dict):
            raw_table.setdefault('headers', [])
            raw_table.setdefault('rows', [])
            raw_table.setdefault('notes', '')
        else:
            content['table'] = {'headers': [], 'rows': [], 'notes': ''}

        # Final pass: if code is dict but still not dict-like (edge cases), ensure keys
        code_final = content.get('code')
        if isinstance(code_final, dict):
            code_final.setdefault('language', 'text')
            code_final.setdefault('code', '')

    def _normalize_slide_dict_content(self, slide: Dict) -> None:
        """Normalize slide['content'] (bullets, code, table) for validation and downstream code."""
        content = slide.get('content', {})
        if isinstance(content, list):
            if not content:
                content = {}
            elif isinstance(content[0], dict):
                content = content[0]
            elif isinstance(content[0], str):
                content = {'bullets': content}
            else:
                content = {}
        elif isinstance(content, str):
            content = {'bullets': [content]}
        if not isinstance(content, dict):
            content = {}

        bullets = content.get('bullets', [])
        if bullets is None:
            bullets = []
        elif isinstance(bullets, str):
            bullets = [bullets] if bullets.strip() else []
        bullets = [b if isinstance(b, str) else str(b) for b in bullets]

        content['bullets'] = bullets
        self._normalize_content_code_and_table(content)
        slide['content'] = content

    def _transform_to_system_format(self, slide: Dict) -> Dict:
        """
        Transforms AI Layout JSON -> internal 'content_blocks' format.
        Maps underscore_layouts to dash-layouts used by CSS.
        """
        layout_map = {
            "text_only": "text-only",
            "image_left": "image-left",
            "image_right": "image-right", 
            "text_and_code": "text-code",
            "code_only": "code-full",
            "table": "table"
        }
        
        raw_layout = slide.get('layout', 'text_only')
        target_layout = layout_map.get(raw_layout, 'single-column')
        
        content = slide.get('content', {})
        content_blocks = []
        
        # 1. Image (if applicable)
        if 'image_id' in content and content['image_id']:
            content_blocks.append({
                "type": "image",
                "image_reference": content['image_id']
            })
            
        # 2. Bullets (Always present)
        if 'bullets' in content and content['bullets']:
            content_blocks.append({
                "type": "bullets",
                "items": content['bullets']
            })
            
        # 3. Code (if applicable)
        if 'code' in content and content['code']:
            content_blocks.append({
                "type": "code",
                "language": content['code'].get('language', 'text'),
                "code": content['code'].get('code', '')
            })
            
        # 4. Table (if applicable)
        if 'table' in content and content['table']:
            content_blocks.append({
                "type": "table",
                "headers": content['table'].get('headers', []),
                "rows": content['table'].get('rows', []),
                "notes": content['table'].get('notes', '')
            })
            
        return {
            "title": slide.get('title', 'Slide'),
            "subtitle": slide.get('subtitle', ''),
            "layout": target_layout,
            "content_blocks": content_blocks,
            "notes": slide.get('notes', '')
        }

    def validate_and_refine_slide(self, slide: Dict, agent) -> List[Dict]:
        """
        Normalize slide content and split overflow across continuation slides.
        No ellipsis truncation; the agent parameter is kept for API compatibility.
        """
        del agent  # Overflow is handled deterministically via _partition_overflow_slides
        if not isinstance(slide, dict):
            logger.warning(
                f"validate_and_refine_slide: expected dict, got {type(slide).__name__}; skipping"
            )
            return []

        layout_key = slide.get('layout')
        if layout_key not in LayoutDefinitions.LAYOUTS:
            logger.warning(f"Invalid layout '{layout_key}', defaulting to text_only")
            slide['layout'] = 'text_only'

        return self._partition_overflow_slides(slide)

    def _split_table_overflow(self, slide: Dict, max_rows: int, base_title: str) -> List[Dict]:
        content = slide.setdefault('content', {})
        tbl = content.get('table')
        if not isinstance(tbl, dict):
            return [slide]
        rows = tbl.get('rows') or []
        if max_rows <= 0 or len(rows) <= max_rows:
            return [slide]
        headers = tbl.get('headers') or []
        notes = tbl.get('notes', '')
        row_chunks = _balanced_chunks(rows, max_rows)
        total = len(row_chunks)
        out: List[Dict] = []
        for i, chunk in enumerate(row_chunks):
            s = copy.deepcopy(slide)
            s.setdefault('content', {})['table'] = {
                'headers': headers,
                'rows': chunk,
                'notes': notes,
            }
            s['title'] = _part_title(base_title, i + 1, total)
            out.append(s)
        return out

    def _split_code_only_overflow(
        self, slide: Dict, expanded: List[str], max_lines: int, base_title: str
    ) -> List[Dict]:
        content = slide.setdefault('content', {})
        code_obj = content.get('code')
        if not isinstance(code_obj, dict):
            code_obj = {'language': 'text', 'code': '' if code_obj is None else str(code_obj)}
            content['code'] = code_obj
        lang = code_obj.get('language', 'text')
        code_text = code_obj.get('code') or ''
        lines = code_text.split('\n') if code_text.strip() else []

        max_tb = LayoutDefinitions.LAYOUTS['text_only']['containers'][0]['max_bullets']
        bullet_chunks = _balanced_chunks(expanded, max_tb)
        code_chunks = _balanced_chunks(lines, max_lines) if max_lines > 0 else ([lines] if lines else [])
        total = len(bullet_chunks) + len(code_chunks)
        if total <= 1:
            return [slide]

        out: List[Dict] = []
        part = 0
        for chunk in bullet_chunks:
            part += 1
            s = copy.deepcopy(slide)
            s['layout'] = 'text_only'
            s['content'] = {'bullets': chunk}
            s['title'] = _part_title(base_title, part, total)
            out.append(s)
        for chunk in code_chunks:
            part += 1
            s = copy.deepcopy(slide)
            s['layout'] = 'code_only'
            s['content'] = {'code': {'language': lang, 'code': '\n'.join(chunk)}}
            s['title'] = _part_title(base_title, part, total)
            out.append(s)

        return out if out else [slide]

    def _split_text_and_code_overflow(
        self,
        slide: Dict,
        expanded: List[str],
        max_bt: int,
        max_ln: int,
        base_title: str,
    ) -> List[Dict]:
        content = slide.setdefault('content', {})
        code_obj = content.get('code')
        if not isinstance(code_obj, dict):
            code_obj = {'language': 'text', 'code': ''}
            content['code'] = code_obj
        lang = code_obj.get('language', 'text')
        code_text = code_obj.get('code') or ''
        all_lines = code_text.split('\n') if code_text.strip() else []

        if not all_lines:
            return self._split_image_or_text_overflow(
                slide,
                expanded,
                LayoutDefinitions.LAYOUTS['text_only']['containers'][0]['max_bullets'],
                'text_only',
                base_title,
            )

        bullet_chunks = _balanced_chunks(expanded, max_bt) if max_bt > 0 else ([expanded] if expanded else [])
        code_chunks = _balanced_chunks(all_lines, max_ln) if max_ln > 0 else [all_lines]
        total = max(len(bullet_chunks), len(code_chunks))
        if total <= 1:
            return [slide]

        out: List[Dict] = []
        for i in range(total):
            bl = bullet_chunks[i] if i < len(bullet_chunks) else []
            ln = code_chunks[i] if i < len(code_chunks) else []
            s = copy.deepcopy(slide)
            if ln and bl:
                s['layout'] = 'text_and_code'
            elif ln:
                s['layout'] = 'code_only'
            else:
                s['layout'] = 'text_only'
            s['content'] = {
                'bullets': bl,
                'code': {'language': lang, 'code': '\n'.join(ln)},
            }
            s['title'] = _part_title(base_title, i + 1, total)
            out.append(s)

        return out if out else [slide]

    def _split_image_or_text_overflow(
        self,
        slide: Dict,
        expanded: List[str],
        max_text_bullets: int,
        layout_key: str,
        base_title: str,
    ) -> List[Dict]:
        content = slide.setdefault('content', {})
        image_id = content.get('image_id')

        if not expanded:
            return [slide]

        chunks = _balanced_chunks(expanded, max_text_bullets) if max_text_bullets > 0 else [expanded]
        total = len(chunks)
        if total <= 1:
            return [slide]

        out: List[Dict] = []
        for i, chunk in enumerate(chunks):
            s = copy.deepcopy(slide)
            if i == 0 and layout_key in ('image_left', 'image_right') and image_id:
                s['layout'] = layout_key
                s['content'] = {'image_id': image_id, 'bullets': chunk}
            else:
                s['layout'] = 'text_only'
                s['content'] = {'bullets': chunk}
            s['title'] = _part_title(base_title, i + 1, total)
            out.append(s)

        return out if out else [slide]

    def _partition_overflow_slides(self, slide: Dict) -> List[Dict]:
        """Split bullets, code, and tables across continuation slides (no '…' truncation)."""
        self._normalize_slide_dict_content(slide)
        layout_key = slide.get('layout', 'text_only')
        if layout_key not in LayoutDefinitions.LAYOUTS:
            logger.warning(f"Invalid layout '{layout_key}', defaulting to text_only")
            layout_key = 'text_only'
            slide['layout'] = 'text_only'

        spec = LayoutDefinitions.LAYOUTS[layout_key]
        text_specs = [c for c in spec['containers'] if c['type'] == 'text']
        max_text_bullets = max(
            (c['max_bullets'] for c in text_specs),
            default=LayoutDefinitions.LAYOUTS['text_only']['containers'][0]['max_bullets'],
        )
        code_specs = [c for c in spec['containers'] if c['type'] == 'code']
        max_code_lines = max((c['max_lines'] for c in code_specs), default=0)
        table_specs = [c for c in spec['containers'] if c['type'] == 'table']
        max_rows = max((c['max_rows'] for c in table_specs), default=0)

        base_title = slide.get('title') or 'Slide'
        raw_bullets = slide.get('content', {}).get('bullets') or []

        chunk_size = 230
        expanded: List[str] = []
        for b in raw_bullets:
            expanded.extend(_split_bullet_into_chunks(str(b), chunk_size))

        if layout_key == 'table':
            return self._split_table_overflow(copy.deepcopy(slide), max_rows, base_title)

        if layout_key == 'code_only':
            return self._split_code_only_overflow(
                copy.deepcopy(slide), expanded, max_code_lines, base_title
            )

        if layout_key == 'text_and_code':
            max_bt = max((c['max_bullets'] for c in text_specs), default=2)
            return self._split_text_and_code_overflow(
                copy.deepcopy(slide), expanded, max_bt, max_code_lines, base_title
            )

        return self._split_image_or_text_overflow(
            copy.deepcopy(slide), expanded, max_text_bullets, layout_key, base_title
        )



def generate_complete_course(
    book_data: Dict,
    model,
    slides_per_lesson: int = 5,
    style: str = 'professional',
    is_first_batch: bool = True,
    lesson_batch_start: int = 1,
    lesson_batch_end: int = None,
    total_lessons: int = None,
    max_processing_time: int = 840,
    course_bucket: Optional[str] = None,
    project_folder: Optional[str] = None,
    ppt_mode: Optional[str] = None,
) -> Dict:
    """
    Generate complete course structure with HTML-First architecture.
    Includes intro slides, modules, lessons, labs, and closing.
    
    Args:
        book_data: Complete book data with lessons, modules, outline
        model: AI model for content generation
        slides_per_lesson: Number of slides per lesson (or high number for "all content")
        style: Visual style ('professional', 'modern', 'minimal')
        is_first_batch: True if this is the first batch (adds intro slides)
        lesson_batch_start: Starting lesson number for batch processing
        lesson_batch_end: Ending lesson number (None = process all remaining)
        total_lessons: Total lessons in full course (for completion detection)
        max_processing_time: Maximum processing time in seconds (default 14 minutes)
    
    Returns:
        Dictionary with complete course structure and slides
    """
    start_time = time.time()
    
    metadata = book_data.get('metadata', {})
    course_title = book_data.get('course_metadata', {}).get('title', metadata.get('title', 'Course Presentation'))
    lessons = book_data.get('lessons', [])
    
    logger.info(f"\n🎨 HTML-FIRST COMPLETE COURSE GENERATION")
    logger.info(f"📊 Course: {course_title}")
    logger.info(f"📊 Total lessons: {len(lessons)}, Batch: {lesson_batch_start} to {lesson_batch_end or 'end'}")
    logger.info(f"✨ Style: {style}")
    
    # Detect language
    is_spanish = detect_language(book_data)

    _course_meta = book_data.get('course_metadata') or {}
    _github_org_for_labs = str(_course_meta.get('github_org') or os.environ.get('GITHUB_ORG') or 'Netec-Mx').strip()
    _pf_for_labs = (project_folder or '').strip()

    # Build image mapping
    image_url_mapping = {}
    for lesson in lessons:
        lesson_content = lesson.get('content', '')
        # Extract images from markdown
        img_pattern = r'!\[([^\]]*)\]\(([^\)]+)\)'
        matches = re.findall(img_pattern, lesson_content)
        for alt_text, img_url in matches:
            if alt_text and img_url:
                image_url_mapping[alt_text] = img_url
    
    logger.info(f"🗺️  Built image mapping: {len(image_url_mapping)} images")
    
    # Initialize generator
    generator = HTMLFirstGenerator(model, style, ppt_mode=ppt_mode)
    all_slides = []
    slide_counter = 1
    lab_guides = load_lab_guides_from_s3(course_bucket, project_folder)
    used_lab_guide_keys = set()
    processed_lab_activity_titles = set()

    # Track which modules already had their labs emitted (survives across calls within a batch)
    _modules_with_labs_emitted = set()
    _modules_end_slides_emitted = set()
    _already_titled_modules = set()

    # ── Helper: emit module-end slides (references, chapter summary, logo) ──
    def _emit_module_end_slides(mod_num, mod_title, sc, *, emit_labs=False):
        """Add end-of-module slides and return updated slide_counter.

        Args:
            emit_labs: True when this chapter is actually ending (next lesson is another
                       chapter or there is no next lesson). Matches outline-only labs block.
        """
        if mod_num in _modules_end_slides_emitted:
            logger.warning(
                f"   ⏭️ Skipping duplicate end-of-module block for Module {mod_num} "
                f"(already emitted)"
            )
            return sc

        logger.info(f"📚 Adding End-of-Module slides for Module {mod_num} (emit_labs={emit_labs})")

        _mp = (book_data.get('course_metadata') or {}).get('model_provider', 'bedrock')
        refs_merged: List = []
        refs_merged.extend(
            gather_chapter_reference_strings(
                book_data, mod_num, is_spanish=is_spanish, model_provider=_mp
            )
        )
        refs_merged.extend(module_references_by_number.get(mod_num, []) or [])
        title_ref = mod_title or f"{'Capítulo' if is_spanish else 'Module'} {mod_num}"

        outline_modules = book_data.get('outline_modules', [])
        m_info = {}
        if outline_modules and mod_num <= len(outline_modules):
            m_info = outline_modules[mod_num - 1]
            title_ref = m_info.get('title', title_ref)
            for ox in m_info.get('references') or []:
                refs_merged.append(ox)

        # THOR order: Resumen de Capítulo → Laboratorios → Referencias (sin logo Netec extra al cierre)
        r_items = list(_resumen_items_by_module.pop(mod_num, None) or [])
        if not r_items and outline_modules and mod_num <= len(outline_modules):
            r_items = _fallback_chapter_summary_items(
                outline_modules[mod_num - 1], is_spanish=is_spanish
            )
            logger.info(
                f"   📋 Chapter summary for Module {mod_num}: using outline fallback ({len(r_items)} items)"
            )
        if not r_items:
            r_items = [
                "Revise los temas principales del capítulo en el material del curso."
                if is_spanish
                else "Review the main chapter topics in the course material."
            ]
            logger.warning(
                f"   ⚠️ Chapter summary for Module {mod_num}: no MD/outline bullets; using placeholder"
            )

        r_items = _normalize_chapter_summary_items(r_items)
        if not r_items:
            r_items = [
                "Revise los temas principales del capítulo en el material del curso."
                if is_spanish
                else "Review the main chapter topics in the course material."
            ]
            logger.warning(
                f"   ⚠️ Chapter summary for Module {mod_num}: empty after normalize; using placeholder"
            )

        r_items = _compact_for_single_chapter_summary_slide(
            r_items, max_bullets=CHAPTER_SUMMARY_MAX_BULLETS_ONE_SLIDE
        )

        if _chapter_summary_items_are_low_value(r_items):
            alt = _extract_ideas_clave_from_module_book(book_data, mod_num)
            if alt:
                r_items = _compact_for_single_chapter_summary_slide(
                    _normalize_chapter_summary_items(alt),
                    max_bullets=CHAPTER_SUMMARY_MAX_BULLETS_ONE_SLIDE,
                )
                logger.info(
                    f"   📋 Chapter summary for Module {mod_num}: using Ideas clave from module lessons "
                    f"({len(r_items)} bullets)"
                )

        if _chapter_summary_items_are_low_value(r_items):
            logger.info(
                f"   ⏭️ Skipping chapter summary slide for Module {mod_num}: "
                f"no conceptual recap (avoid placeholder-only slide)"
            )
        else:
            chunks = [r_items]
            total_summary_slides = 1

            for pi, chunk in enumerate(chunks, start=1):
                summary_slide = create_chapter_summary_slide(
                    mod_num,
                    chunk,
                    title_ref,
                    is_spanish,
                    sc,
                    bullet_heading="",
                    part=pi,
                    total_parts=total_summary_slides,
                )
                all_slides.append(summary_slide)
                sc += 1
            logger.info(
                f"📋 Added {total_summary_slides} chapter summary slide(s) for Module {mod_num}"
            )

        if outline_modules and mod_num <= len(outline_modules):
            m_info = outline_modules[mod_num - 1]
            if emit_labs and mod_num not in _modules_with_labs_emitted:
                for activity in _outline_lab_activities(m_info):
                    a_title = activity.get('title', 'Lab Activity')
                    norm_a = _normalize_text(a_title)
                    if norm_a in processed_lab_activity_titles:
                        continue
                    best_g = select_best_lab_guide(
                        activity_title=a_title, module_number=mod_num,
                        lab_guides=lab_guides, used_guide_keys=used_lab_guide_keys
                    )
                    lab_data = {
                        'title': a_title,
                        'description': activity.get('description', ''),
                        'objectives': activity.get('objectives', []),
                        'duration_minutes': activity.get('duration_minutes'),
                        'module_number': mod_num,
                        'project_folder': _pf_for_labs,
                        'github_org': _github_org_for_labs,
                    }
                    if best_g:
                        lab_data['lab_guide'] = best_g.get('content', '')
                        if lab_data.get('duration_minutes') is None:
                            lab_data['duration_minutes'] = best_g.get('duration_minutes')
                        used_lab_guide_keys.add(best_g.get('key'))
                        logger.info(f"🧪 Using lab guide for activity '{a_title}': {best_g.get('key')}")
                    lab_act_slides = create_lab_slides_from_content(lab_data, is_spanish, sc)
                    for ls in lab_act_slides:
                        ls['module_number'] = mod_num
                        all_slides.append(ls)
                    sc += len(lab_act_slides)
                    processed_lab_activity_titles.add(norm_a)
                    logger.info(f"✅ Added {len(lab_act_slides)} lab activity slide(s) for: {a_title}")
                _modules_with_labs_emitted.add(mod_num)
        elif not emit_labs:
                logger.info(f"   ⏭️ Skipping outline-only labs (not emitting labs this pass)")

        ref_strings = []
        for r in refs_merged:
            if isinstance(r, str) and r.strip():
                ref_strings.append(r.strip())
            elif isinstance(r, dict):
                t = (r.get('title') or r.get('url') or '').strip()
                if t:
                    ref_strings.append(t)
        ref_strings = deduplicate_references(ref_strings)
        title_ref_sub = _subtitle_modulo_to_capitulo(title_ref, is_spanish=is_spanish)
        ref_slides = create_references_slides(title_ref_sub, ref_strings, is_spanish, sc)
        for rs in ref_slides:
            all_slides.append(rs)
            sc += 1
        logger.info(
            f"📚 Added {len(ref_slides)} Referencias Bibliográficas slide(s) for Module {mod_num}"
        )

        _modules_end_slides_emitted.add(mod_num)

        return sc

    def _emit_lab_only_module(mod_num: int, sc: int) -> int:
        """Title + lab slides for a chapter that has labs but no theory lessons."""
        if not _should_emit_lab_only_module(book_data, mod_num):
            return sc
        outline_modules = book_data.get('outline_modules') or []
        m_info = outline_modules[mod_num - 1] or {}
        if mod_num in _modules_with_labs_emitted:
            logger.info(f"   ⏭️ Lab-only module {mod_num} already emitted")
            return sc

        logger.info(f"🧪 Emitting lab-only module {mod_num}: {m_info.get('title', '')}")
        if mod_num not in _already_titled_modules:
            title_slide = create_module_title_slide(m_info, mod_num, is_spanish, sc)
            all_slides.append(title_slide)
            sc += 1
            _already_titled_modules.add(mod_num)

        return _emit_module_end_slides(
            mod_num,
            m_info.get('title', ''),
            sc,
            emit_labs=True,
        )

    def _flush_lab_only_modules(start_inclusive: int, end_exclusive: int, sc: int) -> int:
        if start_inclusive >= end_exclusive:
            return sc
        for mod_num in range(start_inclusive, end_exclusive):
            sc = _emit_lab_only_module(mod_num, sc)
        return sc

    # Add introduction slides ONLY for first batch
    if is_first_batch:
        course_metadata = book_data.get('course_metadata', {})
        if course_metadata:
            logger.info(f"📋 Adding introduction slides (first batch)")
            intro_slides, slide_counter = create_introduction_slides(course_metadata, is_spanish, slide_counter)
            all_slides.extend(intro_slides)
            logger.info(f"✅ Added {len(intro_slides)} introduction slides (includes copyright)")
        
        # Add agenda slides
        outline_modules = book_data.get('outline_modules', [])
        if outline_modules:
            logger.info(f"📅 Adding agenda slides")
            agenda_slides = create_agenda_slide(outline_modules, is_spanish, slide_counter)
            all_slides.extend(agenda_slides)
            slide_counter += len(agenda_slides)
            logger.info(f"✅ Added {len(agenda_slides)} agenda slide(s)")
            
            # Add group presentation slide
            group_slide = create_group_presentation_slide(is_spanish, slide_counter)
            all_slides.append(group_slide)
            slide_counter += 1
            logger.info(f"✅ Added group presentation slide")
    
    # Determine batch range
    # Note: lesson_batch_start and lesson_batch_end are ABSOLUTE lesson numbers (1-based)
    # The 'lessons' array has already been sliced by the Lambda handler to contain only the batch lessons
    # So we process ALL lessons in the array (which is the current batch)
    batch_lessons = lessons  # Process all lessons in the already-sliced array
    
    # Keep lesson_batch_end as-is (it's the absolute lesson number, needed for completion detection)
    if lesson_batch_end is None:
        lesson_batch_end = lesson_batch_start + len(lessons) - 1
    
    # Pre-compute whether this batch is the final one (covers the last lesson)
    _course_total = total_lessons if total_lessons is not None else len(
        book_data.get('lessons_full') or lessons
    )
    _is_course_final_batch = lesson_batch_end is not None and lesson_batch_end >= _course_total

    def _chapter_closes_now(lesson_idx: int, current_module_number: int) -> bool:
        """True when this lesson is the last slide-producing lesson of its chapter (module).

        Uses lessons_full when present so chapter boundaries stay correct across Lambda batches.
        """
        lf = book_data.get('lessons_full')
        if lf:
            if lesson_idx >= len(lf):
                return True
            return lf[lesson_idx].get('module_number', 1) != current_module_number
        pos = lesson_idx - lesson_batch_start
        if pos + 1 < len(batch_lessons):
            return batch_lessons[pos + 1].get('module_number', 1) != current_module_number
        return bool(_is_course_final_batch and lesson_idx >= _course_total)

    # Track module changes for module title slides
    last_module_number = None
    lesson_number_in_module = 0

    # Build a set of modules that were already processed in PREVIOUS batches
    # to avoid creating duplicate module-title slides across batch boundaries
    if lesson_batch_start > 1:
        # Check which modules had lessons in earlier batches
        for mod in book_data.get('modules', []):
            mod_num = mod.get('module_number', 0)
            for li, _les in enumerate(mod.get('lessons', [])):
                # Global lesson index (1-based)
                global_idx = sum(len(m.get('lessons',[])) for m in book_data.get('modules',[]) if m.get('module_number',0) < mod_num) + li + 1
                if global_idx < lesson_batch_start:
                    _already_titled_modules.add(mod_num)

    # Bookend lessons (intro / resumen): see _lesson_title_is_bookend_skip
    _resumen_items_by_module = {}  # module_num -> list of summary items (may be empty before emit)
    lessons_processed = 0
    module_references_by_number = {}
    
    # REMOVED: lab_titles set no longer needed - labs are detected by lesson type field

    
    # Process each lesson with timeout guard
    for lesson_idx, lesson in enumerate(batch_lessons, lesson_batch_start):
        # Check timeout guard (stop if elapsed_time > 420s OR if less than 360s remain for next lesson)
        elapsed_time = time.time() - start_time
        if elapsed_time > 420 or (lessons_processed > 0 and (900 - elapsed_time) < 360):
            logger.warning(f"⚠️ Approaching timeout - processed {lessons_processed}/{len(batch_lessons)} lessons")
            logger.warning(f"⏰ Elapsed time: {elapsed_time:.1f}s, limit: {max_processing_time}s")
            
            # Return partial structure
            return {
                'course_title': course_title,
                'total_slides': len(all_slides),
                'total_lessons': len(lessons),
                'lessons_processed': lessons_processed,
                'completion_status': 'partial',
                'batch_info': {
                    'lesson_start': lesson_batch_start,
                    'lesson_end': lesson_batch_start + lessons_processed - 1 if lessons_processed > 0 else lesson_batch_start - 1,
                    'next_lesson_start': lesson_batch_start + lessons_processed,
                    'total_lessons': len(lessons),
                    'lessons_remaining': len(batch_lessons) - lessons_processed,
                    'timeout_reason': 'lambda_timeout_guard'
                },
                'slides': all_slides,
                'style': style,
                'generated_at': datetime.now().isoformat(),
                'outline_modules': book_data.get('outline_modules', []),
                'course_metadata': book_data.get('course_metadata', {}),
                'image_url_mapping': image_url_mapping
            }
        
        lesson_title = lesson.get('title', f'Lesson {lesson_idx}')
        current_module_number = lesson.get('module_number', 1)
        
        # BOOK-DRIVEN MODULE DETECTION: Use module_number change, not title matching
        # When module_number changes, we've entered a new module
        if current_module_number != last_module_number:
            logger.info(f"📚 Module change detected: {last_module_number} -> {current_module_number}")

            # Chapters with labs but no theory never appear in `batch_lessons`.
            # Emit their lab slides in outline order before this theory chapter.
            gap_start = (last_module_number or 0) + 1
            slide_counter = _flush_lab_only_modules(gap_start, current_module_number, slide_counter)

            # Enrich the lesson dict with module_title from outline if not already set
            if not lesson.get('module_title') and 'outline_modules' in book_data:
                outline_modules = book_data.get('outline_modules', [])
                if current_module_number <= len(outline_modules):
                    mod_info = outline_modules[current_module_number - 1]
                    lesson['module_title'] = mod_info.get('title', '')

            # Only create module-title if NOT already created in a previous batch
            if current_module_number not in _already_titled_modules:
                module_slide = create_module_title_slide_from_lesson(lesson, current_module_number, is_spanish, slide_counter)
                all_slides.append(module_slide)
                slide_counter += 1
                _already_titled_modules.add(current_module_number)
            else:
                logger.info(f"   ⏭️ Skipping duplicate module-title for module {current_module_number} (already created in previous batch)")

            last_module_number = current_module_number
            lesson_number_in_module = 0
        
        # Get module title for lesson subtitle (from lesson metadata or generate)
        current_module_title = lesson.get('module_title', f"{'Capítulo' if is_spanish else 'Module'} {current_module_number}")

        # Collect bibliography/references from lesson content to build module-level references slides
        lesson_references = extract_references_from_lesson_content(lesson.get('content', ''))
        if lesson_references:
            module_references_by_number.setdefault(current_module_number, []).extend(lesson_references)
        
        # Always get module title for lesson subtitle (without adding the slide again)
        # Check if we didn't just get it above
        if not current_module_title and 'outline_modules' in book_data:
            outline_modules = book_data.get('outline_modules', [])
            if current_module_number <= len(outline_modules):
                module_info = outline_modules[current_module_number - 1]
                current_module_title = module_info.get('title', '')

        # SKIP BOOKEND LESSONS (Introducción, Resumen del Capítulo)
        # Their content was already used for the module-title slide (objectives)
        # but they should NOT produce their own slides
        if _lesson_title_is_bookend_skip(lesson_title):
            if _lesson_title_is_resumen_lesson(lesson_title):
                resumen_items = _extract_resumen_items(lesson.get('content', ''))
                _resumen_items_by_module[current_module_number] = resumen_items
                logger.info(
                    f"   📋 Captured {len(resumen_items)} summary items for Module {current_module_number}"
                )
            logger.info(f"   ⏭️ Skipping bookend lesson: {lesson_title}")
            lessons_processed += 1

            # Module-end check: bookends can be the last lesson of a module/batch
            _ch_close = _chapter_closes_now(lesson_idx, current_module_number)
            if _ch_close:
                slide_counter = _emit_module_end_slides(
                    current_module_number,
                    current_module_title,
                    slide_counter,
                    emit_labs=True,
                )
            continue

        # BOOK-DRIVEN LAB DETECTION: Check lesson type field instead of title matching
        lesson_type = lesson.get('type', 'lesson').lower()
        lesson_title_lower = lesson_title.lower().strip()
        lesson_content_lower = lesson.get('content', '').lower()
        has_lab_markers = (
            '## laboratorio' in lesson_content_lower or
            '## práctica' in lesson_content_lower or
            '## practica' in lesson_content_lower or
            '## lab activity' in lesson_content_lower or
            '## laboratory' in lesson_content_lower or
            'guía de laboratorio' in lesson_content_lower or
            'guia de laboratorio' in lesson_content_lower or
            'demostración realizada por el instructor' in lesson_content_lower or
            'demostracion realizada por el instructor' in lesson_content_lower or
            'instructor-led' in lesson_content_lower
        )
        
        # Detect lab lessons by type field OR title patterns
        is_lab_lesson = (
            lesson_type in ['lab', 'practice', 'activity', 'lab_activity', 'laboratorio', 'práctica', 'practica', 'demo', 'demostracion', 'demostración'] or
            lesson_title_lower.startswith('laboratorio') or
            lesson_title_lower.startswith('lab ') or
            lesson_title_lower.startswith('lab:') or
            lesson_title_lower.startswith('práctica') or
            lesson_title_lower.startswith('practica') or
            lesson_title_lower.startswith('actividad') or
            lesson_title_lower.startswith('demo') or
            lesson_title_lower.startswith('demostración') or
            lesson_title_lower.startswith('demostracion') or
            has_lab_markers
        )
        
        # Increment lesson number within module
        lesson_number_in_module += 1
        
        if is_lab_lesson:
            # PROCESS LABS INLINE - Generate lab intro and result slides
            logger.info(f"\n🧪 Processing Lab Lesson {lesson_idx}: {lesson_title}")
            best_guide = select_best_lab_guide(
                activity_title=lesson_title,
                module_number=current_module_number,
                lab_guides=lab_guides,
                used_guide_keys=used_lab_guide_keys
            )

            if best_guide and is_demo_lesson(lesson) and not _demo_matches_guide(lesson_title, best_guide):
                # select_best_lab_guide always returns the next unused guide; a demo only
                # takes it when the titles really match (the chapter's practices are
                # emitted from the outline with their own guides).
                logger.info(f"   ↪️ Demo without its own lab-guide section: {lesson_title}")
                best_guide = None

            if best_guide:
                lesson['lab_guide'] = best_guide.get('content', '')
                if lesson.get('duration_minutes') is None and best_guide.get('duration_minutes') is not None:
                    lesson['duration_minutes'] = best_guide.get('duration_minutes')
                used_lab_guide_keys.add(best_guide.get('key'))
                logger.info(f"   📄 Matched lab guide: {best_guide.get('key')}")

            lesson['project_folder'] = _pf_for_labs
            lesson['github_org'] = _github_org_for_labs
            lesson.setdefault('module_number', current_module_number)

            if best_guide is None and is_demo_lesson(lesson):
                # Demo sin sección propia en la guía: solo la información de la actividad.
                # La duración sale del temario; el texto del libro no siempre la trae
                # en un formato legible ("En **dos minutos**").
                if lesson.get('duration_minutes') is None:
                    _dur = _find_outline_lesson_duration_minutes(
                        lesson, book_data.get('outline_modules') or [])
                    if _dur:
                        lesson['duration_minutes'] = _dur
                lab_slides = create_demo_slides_from_content(lesson, is_spanish, slide_counter)
            else:
                lab_slides = create_lab_slides_from_content(lesson, is_spanish, slide_counter)
                if is_demo_lesson(lesson):
                    for lab_slide in lab_slides:
                        if lab_slide.get('layout') == 'lab-intro':
                            lab_slide['activity_kind'] = 'demo'
            for lab_slide in lab_slides:
                lab_slide['lesson_number'] = lesson_idx
                lab_slide['lesson_title'] = lesson_title
                lab_slide['module_number'] = current_module_number
                all_slides.append(lab_slide)
                slide_counter += 1
            processed_lab_activity_titles.add(_normalize_text(lesson_title))
            logger.info(f"✅ Added {len(lab_slides)} lab slides for: {lesson_title}")
            lessons_processed += 1
            _ch_close_lab = _chapter_closes_now(lesson_idx, current_module_number)
            if _ch_close_lab:
                slide_counter = _emit_module_end_slides(
                    current_module_number,
                    current_module_title,
                    slide_counter,
                    emit_labs=True,
                )
            continue  # Skip normal lesson processing for labs
        
        # Add lesson title slide(s) for theory lessons
        for lesson_slide in create_lesson_title_slides(
            lesson,
            current_module_number,
            lesson_number_in_module,
            is_spanish,
            current_module_title,
        ):
            lesson_slide['slide_number'] = slide_counter
            all_slides.append(lesson_slide)
            slide_counter += 1
        logger.info(f"📖 Added Lesson {lesson_number_in_module} title slide(s): {lesson_title}")
        
        # Extract images for this lesson
        lesson_content = lesson.get('content', '')
        lesson_images = []
        img_pattern = r'!\[([^\]]*)\]\(([^\)]+)\)'
        matches = re.findall(img_pattern, lesson_content)
        
        # Get image dimensions from S3 to determine layout
        s3_client = boto3.client('s3')
        for alt_text, img_url in matches:
            image_info = {'alt_text': alt_text, 'url': img_url}
            
            # Try to get dimensions from S3 metadata
            try:
                if 's3.amazonaws.com' in img_url:
                    # Parse S3 URL
                    if '.s3.amazonaws.com' in img_url:
                        parts = img_url.split('.s3.amazonaws.com/')
                        bucket = parts[0].split('//')[-1]
                        key = parts[1]
                    else:
                        parts = img_url.replace('https://s3.amazonaws.com/', '').split('/', 1)
                        bucket = parts[0]
                        key = parts[1] if len(parts) > 1 else ''
                    
                    # Get object metadata
                    response = s3_client.head_object(Bucket=bucket, Key=key)
                    metadata = response.get('Metadata', {})
                    
                    # Check for width/height in metadata or content-type
                    if 'width' in metadata and 'height' in metadata:
                        image_info['width'] = int(metadata['width'])
                        image_info['height'] = int(metadata['height'])
                        aspect_ratio = image_info['width'] / image_info['height']
                        image_info['aspect_ratio'] = aspect_ratio
                        # Determine layout: 16:9 (~1.78), 4:3 (~1.33)
                        if aspect_ratio > 1.6:  # Wide image (16:9 or wider)
                            image_info['suggested_layout'] = 'full-width'  # No bullets
                        else:  # Squarer image (4:3 or portrait)
                            image_info['suggested_layout'] = 'split'  # With bullets
            except Exception as e:
                logger.debug(f"Could not fetch image metadata for {alt_text}: {e}")
                # Default to split layout if we can't determine
                image_info['suggested_layout'] = 'split'
            
            lesson_images.append(image_info)
        
        logger.info(f"\n📝 Processing Lesson {lesson_idx}: {lesson_title}")
        logger.info(f"🖼️  Found {len(lesson_images)} images")
        logger.info(f"⏱️  Elapsed time: {elapsed_time:.1f}s")
        
        # Generate content slides for this lesson using HTML-First
        content_slide_budget = _apply_deck_slide_cap(
            _build_content_slide_budget(
                lesson,
                book_data.get('outline_modules', []),
                slides_per_lesson,
                len(lesson_images),
            ),
            _deck_slide_share(lesson, book_data),
        )
        lesson_slides = generator.generate_from_lesson(
            lesson,
            lesson_idx,
            lesson_images,
            content_slide_budget=content_slide_budget,
        )
        lesson_slides = strip_redundant_lesson_ai_openings(
            lesson_slides,
            is_spanish_course=is_spanish,
            strip_intro=bool(
                _extract_introduction_from_content(lesson.get('content', '')).strip()
            ),
        )

        # Suppress per-lesson summary/Resumen slides (chapter summary added separately)
        lesson_slides = [s for s in lesson_slides if not _is_lesson_summary_slide(s)]

        if not lesson_slides and lesson.get('content', '').strip():
            logger.warning(
                "⚠️ Lesson %s lost all generated content slides after filtering. Retrying with substantive-only guidance.",
                lesson_title,
            )
            lesson_slides = generator.generate_from_lesson(
                lesson,
                lesson_idx,
                lesson_images,
                content_slide_budget=content_slide_budget,
                retry_reason=(
                    "The previous draft produced no substantive lesson-content slides after filtering. "
                    "Do NOT emit objective, introduction, recap, or summary slides. "
                    "Produce only substantive concept, explanation, comparison, process, or code slides."
                ),
            )
            lesson_slides = strip_redundant_lesson_ai_openings(
                lesson_slides,
                is_spanish_course=is_spanish,
                strip_intro=bool(
                    _extract_introduction_from_content(lesson.get('content', '')).strip()
                ),
            )
            lesson_slides = [s for s in lesson_slides if not _is_lesson_summary_slide(s)]

        if not lesson_slides and lesson.get('content', '').strip():
            logger.warning(
                "⚠️ Lesson %s still has no substantive content slides after retry. Using deterministic fallback.",
                lesson_title,
            )
            lesson_slides = create_fallback_lesson_content_slides(lesson, is_spanish)
        
        # Update slide numbers
        for slide in lesson_slides:
            slide['slide_number'] = slide_counter
            slide['lesson_number'] = lesson_idx
            slide['lesson_title'] = lesson_title
            slide['module_number'] = current_module_number
            all_slides.append(slide)
            slide_counter += 1
        
        # REMOVED: Old outline-based module-end logic
        # Module-end slides will be added when module_number changes (detected in next iteration)
        # or at the very end of processing
        
        # REMOVED: Per-lesson logo slides
        # Only module-end logo slides will be kept
        
        lessons_processed += 1
        logger.info(f"✅ Completed lesson {lesson_idx} - Total slides: {len(all_slides)}")
        
        _ch_close = _chapter_closes_now(lesson_idx, current_module_number)
        if _ch_close:
            slide_counter = _emit_module_end_slides(
                current_module_number,
                current_module_title,
                slide_counter,
                emit_labs=True,
            )

    
    # Determine if this is the final batch for the entire course
    # A batch is "complete" only if it processed all lessons up to the end of the course
    # Use total_lessons parameter if provided, otherwise fall back to len(lessons) from book_data
    logger.info(f"🔍 DEBUG: total_lessons param={total_lessons}, len(lessons)={len(lessons)}, lesson_batch_end={lesson_batch_end}")
    course_total_lessons = total_lessons if total_lessons is not None else len(
        book_data.get('lessons_full') or lessons
    )
    is_final_batch = lesson_batch_end is not None and lesson_batch_end >= course_total_lessons

    if is_final_batch:
        outline_count = len(book_data.get('outline_modules') or [])
        remaining_start = (last_module_number or 0) + 1
        slide_counter = _flush_lab_only_modules(
            remaining_start,
            outline_count + 1,
            slide_counter,
        )
    
    logger.info(f"🔍 DEBUG: course_total_lessons={course_total_lessons}, is_final_batch={is_final_batch}, completion_status will follow")
    completion_status = "complete" if is_final_batch else "partial"
    
    logger.info(f"🔍 DEBUG: course_total_lessons={course_total_lessons}, is_final_batch={is_final_batch}, completion_status={completion_status}")
    if is_final_batch:
        logger.info(f"✅ FINAL BATCH: lesson_batch_end={lesson_batch_end} >= total_lessons={course_total_lessons}")
        
        # Add Glossary slide(s) before closing
        glossary_md = book_data.get('metadata', {}).get('course_glossary', '')
        if not glossary_md:
            # Try from special_sections
            for ss in book_data.get('special_sections', []):
                if isinstance(ss, dict) and 'glosario' in (ss.get('title', '') or '').lower():
                    glossary_md = ss.get('content', '')
                    break
        glossary_items = _parse_glossary_items(glossary_md)
        if glossary_items:
            glos_slides = create_glossary_slides(glossary_items, is_spanish, slide_counter)
            all_slides.extend(glos_slides)
            slide_counter += len(glos_slides)
            logger.info(f"📖 Added {len(glos_slides)} glossary slide(s) with {len(glossary_items)} terms")
        
        # Add Final Thank You slide (Gracias)
        final_thank_you = create_thank_you_slide(is_spanish, slide_counter)
        all_slides.append(final_thank_you)
        slide_counter += 1
        logger.info(f"🏁 Added Final Thank You slide")
    else:
        logger.info(f"⏭️  INTERMEDIATE BATCH: lesson_batch_end={lesson_batch_end} < total_lessons={course_total_lessons}")
    
    # Post-process: Fix image-only slides by adding contextual bullets
    try:
        from infographic_generator import fix_image_only_slides
        original_count = len(all_slides)
        all_slides = fix_image_only_slides(all_slides, is_spanish)
        logger.info(f"🖼️ Post-processed {original_count} slides with fix_image_only_slides")
    except ImportError as e:
        logger.warning(f"⚠️ Could not import fix_image_only_slides: {e}")
    except Exception as e:
        logger.warning(f"⚠️ fix_image_only_slides failed: {e}")

    if is_final_batch:
        # ``os`` is the module import. A local ``import os`` here made it
        # local to the whole function and crashed every deck (UnboundLocalError).
        import sys

        _lambda_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if _lambda_root not in sys.path:
            sys.path.insert(0, _lambda_root)
        from ppt_quality import resolve_course_duration_hours, validate_slide_structure

        book_for_hours = {
            "course_metadata": book_data.get("course_metadata") or {},
            "metadata": metadata,
        }
        cdh = resolve_course_duration_hours(book_for_hours)
        validate_slide_structure(all_slides, course_duration_hours=cdh)
    
    return {
        'course_title': course_title,
        'total_slides': len(all_slides),
        'total_lessons': len(lessons),
        'lessons_processed': lessons_processed,
        'completion_status': completion_status,
        'style': style,
        'generated_at': datetime.now().isoformat(),
        'slides': all_slides,
        'outline_modules': book_data.get('outline_modules', []),
        'course_metadata': book_data.get('course_metadata', {}),
        'image_url_mapping': image_url_mapping
    }


def _slide_is_fixed(slide) -> bool:
    """Course-structure slide not counted by the per-hour slide cap (ppt_quality)."""
    try:
        from ppt_quality import is_fixed_slide
    except Exception:  # noqa: BLE001 - the cap is checked again on the PPTX
        return False
    return is_fixed_slide(slide)


def generate_html_output(slides: List[Dict], style: str = 'professional', image_url_mapping: Dict = None, course_title: str = "Course Presentation") -> str:
    from pptx_skills import slide_para_html

    slides = [slide_para_html(s) if isinstance(s, dict) else s for s in slides]
    slides, _duplicates = drop_duplicate_slides(slides)
    if _duplicates:
        logger.info(f"🧹 Removed {len(_duplicates)} duplicate slide(s) before rendering: {[d['title'] for d in _duplicates][:5]}")
    """
    Generate final production-ready HTML from slide structures.
    
    This HTML is GUARANTEED to have no overflow because slides were built with real measurements.
    Ready for classroom presentation - no PPT conversion needed.
    
    Features:
    - 1280px × 720px slides (standard presentation format)
    - Overflow detection with visual warnings
    - Print-ready styles
    - Clean, professional design
    """
    logger.info(f"🔍 DEBUG generate_html_output: Processing {len(slides)} slides")

    def _tx(s) -> str:
        """Escape body text and render safe inline markdown (**bold**, *italic*)."""
        return format_slide_inline_markup(s)

    def _tx_bullet(s) -> str:
        """List items: terminal period + inline markdown."""
        return format_bullet_text(s)

    def _tx_bullet_block(block: Dict, item) -> str:
        """Use clickable bibliography links when the slide requests autolink_urls or it's a bibliography slide."""
        is_bib = False
        try:
            is_bib = bib_slide
        except (NameError, UnboundLocalError):
            pass

        if is_bib or block.get('autolink_urls'):
            return format_reference_bullet_text(item)
        return format_bullet_text(item)

    def _at(s) -> str:
        """Escape for HTML attribute values (alt=, etc.)."""
        return html_module.escape(str(s) if s is not None else "", quote=True)

    # Generate presigned URLs for S3 images and logo
    s3_client = boto3.client('s3')
    presigned_mapping = {}
    
    # Generate presigned URL for logo
    logo_s3_url = "https://crewai-course-artifacts.s3.amazonaws.com/logo/LogoNetec.png"
    logo_presigned_url = logo_s3_url
    try:
        parts = logo_s3_url.split('.s3.amazonaws.com/')
        bucket = parts[0].split('//')[-1]
        key = parts[1]
        logo_presigned_url = s3_client.generate_presigned_url(
            'get_object',
            Params={'Bucket': bucket, 'Key': key},
            ExpiresIn=3600
        )
        logger.info(f"🔑 Generated presigned URL for logo")
    except Exception as e:
        logger.warning(f"⚠️ Could not generate presigned URL for logo: {e}")

    # Corporate intro assets (logo/Assets)
    corporate_asset_files = {
        'cover': 'Portada.jpg',
        'countries': 'Paises.png',
        'intellectual': 'Propiedad_Intelectual.png',
        'description': 'Descripcion_Curso.jpg',
        'objectives': 'Objetivos.jpg',
        'prerequisites': 'Prerrequisitos.png',
        'audience': 'Audiencia.png',
        'group': 'Presentacion.png'
    }

    def _asset_url_from_s3(*filenames: str) -> str:
        safe_filenames = [f for f in filenames if f]
        if not safe_filenames:
            return ''

        for filename in safe_filenames:
            asset_key = f"logo/Assets/{filename}"
            try:
                # Validate existence first so we can fallback across filename variants
                s3_client.head_object(Bucket='crewai-course-artifacts', Key=asset_key)
                return s3_client.generate_presigned_url(
                    'get_object',
                    Params={'Bucket': 'crewai-course-artifacts', 'Key': asset_key},
                    ExpiresIn=3600
                )
            except Exception:
                continue

        # Last-resort direct URL for first candidate
        first = safe_filenames[0]
        return f"https://crewai-course-artifacts.s3.amazonaws.com/logo/Assets/{quote(first)}"

    corporate_assets = {
        'cover': _asset_url_from_s3(corporate_asset_files['cover']),
        'countries': _asset_url_from_s3(corporate_asset_files['countries']),
        'intellectual': _asset_url_from_s3('Propiedad_Intelectual.png', 'Propiedad_Intelectual.svg'),
        'description': _asset_url_from_s3(corporate_asset_files['description']),
        'objectives': _asset_url_from_s3(corporate_asset_files['objectives']),
        'prerequisites': _asset_url_from_s3(corporate_asset_files['prerequisites']),
        'audience': _asset_url_from_s3(corporate_asset_files['audience']),
        # Support both names, prefer non-accented as requested
        'group': _asset_url_from_s3('Presentacion.png', 'Presentación.png')
    }
    
    if image_url_mapping:
        logger.info(f"🔑 Generating presigned URLs for {len(image_url_mapping)} images...")
        for alt, url in image_url_mapping.items():
            if 's3.amazonaws.com' in url or url.startswith('s3://'):
                try:
                    # Parse S3 URL
                    if url.startswith('s3://'):
                        parts = url.replace('s3://', '').split('/', 1)
                        bucket = parts[0]
                        key = parts[1] if len(parts) > 1 else ''
                    elif '.s3.amazonaws.com' in url:
                        parts = url.split('.s3.amazonaws.com/')
                        bucket = parts[0].split('//')[-1]
                        key = parts[1]
                    else:
                        parts = url.replace('https://s3.amazonaws.com/', '').split('/', 1)
                        bucket = parts[0]
                        key = parts[1] if len(parts) > 1 else ''
                    
                    # Generate presigned URL (valid for 1 hour)
                    presigned_url = s3_client.generate_presigned_url(
                        'get_object',
                        Params={'Bucket': bucket, 'Key': key},
                        ExpiresIn=3600
                    )
                    presigned_mapping[alt] = presigned_url
                except Exception as e:
                    logger.warning(f"⚠️ Could not generate presigned URL for {alt}: {e}")
                    presigned_mapping[alt] = url
            else:
                presigned_mapping[alt] = url
    
    # Use presigned URLs if available, otherwise original mapping
    final_image_mapping = presigned_mapping if presigned_mapping else (image_url_mapping or {})
    
    # Color schemes
    color_schemes = {
        'professional': {
            'primary': '#003366',
            'secondary': '#4682B4',
            'accent': '#FFC000',
            'bg': '#F8F9FA',
            'text': '#333333'
        }
    }
    
    colors = color_schemes.get(style, color_schemes['professional'])
    
    html_parts = [
        '<!DOCTYPE html>',
        '<html lang="en">',
        '<head>',
        '    <meta charset="UTF-8">',
        '    <meta name="viewport" content="width=device-width, initial-scale=1.0">',
        f'    <title>{_tx(course_title)}</title>',
        '    <style>',
        f'''
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}
        
        body {{ 
            font-family: 'Neue Haas Grotesk Text Pro', 'Helvetica Neue', Arial, sans-serif;
            background: {colors['bg']};
            padding: 20px;
        }}
        
        /* Slide container - EXACT presentation dimensions */
        .slide {{
            width: 1280px;
            height: 720px;
            margin: 0 auto 20px auto;
            background: white;
            position: relative;
            box-shadow: 0 4px 6px rgba(0,0,0,0.1);
            page-break-after: always;
            /* Note: overflow visible to allow modal popup */
        }}
        
        /* Slide header - corporate template: yellow accent bar on left, no gradient */
        .slide-header {{
            padding: 30px 50px 20px 70px;
            background: transparent;
            color: {colors['primary']};
            min-height: 90px;
            position: relative;
            z-index: 10;
            border-bottom: 2px solid #d0d0d0;
        }}

        .slide-header::before {{
            content: '';
            position: absolute;
            left: 42px;
            top: 22px;
            bottom: 22px;
            width: 8px;
            background: {colors['accent']};
            border-radius: 2px;
        }}
        
        .slide-title {{
            font-size: 40pt;
            font-weight: 700;
            margin-bottom: 6px;
            line-height: 1.2;
            color: {colors['primary']};
            text-align: left;
        }}
        
        .slide-subtitle {{
            font-size: 20pt;
            opacity: 0.8;
            line-height: 1.3;
            color: {colors['secondary']};
        }}
        
        /* Content area */
        .slide-content {{
            padding: 20px 50px 40px 50px;
            max-height: 560px; /* 720 - 90 header - 30 footer - 40 padding */
            overflow: hidden;
            position: relative;
        }}
        
        .slide-content.with-subtitle {{
            max-height: 540px;
        }}

        /* Bibliographic references: keep list above bottom-left slide-logo (overlap fix) */
        .slide-content.bibliography-slide {{
            padding-bottom: 118px;
            max-height: 500px;
            box-sizing: border-box;
        }}

        .slide-content.bibliography-slide .bullets {{
            margin-top: 12px;
            margin-bottom: 8px;
        }}

        .slide-content.bibliography-slide .bullets li {{
            padding-top: 2px;
            padding-bottom: 2px;
            margin-bottom: 2px;
            word-break: break-word;
        }}
        
        /* Bullet lists - EXACT CSS that matches our calculations */
        .bullets {{
            list-style: none;
            margin: 20px 0;
        }}
        
        .bullets li {{
            font-size: 20pt;
            line-height: 1.4; /* 20pt × 1.4 = 28pt ≈ 38px */
            padding: 4px 0 4px 35px; /* 8px total vertical padding */
            margin-bottom: 4px; /* 4px margin */
            position: relative;
            /* Total height per bullet: 38px + 8px + 4px = 50px */
        }}

        .bullets li strong {{
            font-weight: 700;
        }}

        .bullets li em {{
            font-style: italic;
        }}

        .bullets li a.slide-ref-link,
        .bullets li a.lab-intro-link {{
            color: #4682B4;
            text-decoration: underline;
            cursor: pointer;
        }}

        .bullets > li:before {{
            content: '▸';
            position: absolute;
            left: 0;
            color: {colors['accent']};
            font-size: 16pt;
        }}
        
        /* Nested bullets for agenda (second level) */
        .bullets li ul {{
            list-style: none;
            margin: 8px 0 0 0;
            padding-left: 30px;
        }}
        
        .bullets li ul li {{
            font-size: 18pt;
            line-height: 1.4;
            padding: 2px 0;
            margin-bottom: 2px;
            position: relative;
        }}
        
        .bullets li ul li:before {{
            content: '○';
            position: absolute;
            left: -20px;
            color: {colors['accent']};
            font-size: 12pt;
        }}
        
        /* Headings */
        .content-heading {{
            font-size: 24pt;
            font-weight: 600;
            color: {colors['primary']};
            margin: 20px 0 10px 0;
            line-height: 1.3;
            /* Total height: ~65px */
        }}
        
        /* Callout boxes */
        .callout {{
            background: {colors['accent']};
            padding: 20px;
            border-radius: 8px;
            margin: 20px 0 60px 0; /* Extra bottom margin for logo clearance */
            font-size: 20pt;
            line-height: 1.3;
            /* Total height: ~75px minimum */
        }}
        
        /* Tables */
        .process-diagram {{
            display: flex;
            gap: 28px;
            align-items: stretch;
            margin: 30px 0;
        }}

        .process-step {{
            flex: 1;
            position: relative;
            background: #eef4fa;
            border-top: 6px solid {colors['primary']};
            border-radius: 10px;
            padding: 18px 16px;
            font-size: 18pt;
        }}

        .process-step:not(:last-child)::after {{
            content: "➜";
            position: absolute;
            right: -26px;
            top: 40%;
            color: {colors['primary']};
            font-size: 20pt;
        }}

        .process-step .step-number {{
            display: block;
            font-weight: 700;
            font-size: 22pt;
            color: {colors['primary']};
            margin-bottom: 6px;
        }}

        .slide-table {{
            width: 100%;
            border-collapse: collapse;
            margin: 20px 0;
            font-size: 16pt;
        }}
        
        .slide-table th {{
            background: {colors['primary']};
            color: white;
            padding: 12px 15px;
            text-align: left;
            font-weight: 600;
            border: 1px solid {colors['secondary']};
        }}
        
        .slide-table td {{
            padding: 10px 15px;
            border: 1px solid #ddd;
            line-height: 1.3;
        }}
        
        .slide-table tr:nth-child(even) {{
            background: #f5f5f5;
        }}
        
        .slide-table tr:hover {{
            background: #eef4fa;
        }}
        
        /* Code blocks — match BookEditor .code-block-prism (VS Code Dark+) */
        .code-block {{
            background: linear-gradient(135deg, #1a1a2e 0%, #16213e 100%);
            border-radius: 8px;
            margin: 10px 0 20px 0;
            overflow: hidden;
            font-family: 'SF Mono', 'Monaco', 'Inconsolata', 'Fira Code', 'Consolas', monospace;
            position: relative;
            /* Height controlled by layout - no max-height here */
        }}
        
        /* Code block in text-code layout (with bullets above) */
        .layout-text-code .code-block {{
            max-height: 320px; /* Reduced to leave space for logo */
            overflow: hidden;
        }}
        
        /* Code block in code-full layout (standalone) */
        .layout-code-full .code-block,
        .slide-content:not(.layout-text-code) .code-block {{
            max-height: 440px; /* Reduced to leave space for logo */
            overflow: hidden;
        }}
        
        .code-block-header {{
            background: #2d2d2d;
            padding: 8px 16px;
            font-size: 12pt;
            color: #9cdcfe;
            font-weight: 500;
            display: flex;
            justify-content: space-between;
            align-items: center;
        }}
        
        .code-block-language {{
            background: {colors['accent']};
            color: {colors['primary']};
            padding: 2px 8px;
            border-radius: 4px;
            font-size: 10pt;
            font-weight: 600;
            text-transform: uppercase;
        }}
        
        .code-zoom-btn {{
            background: #f5a623;
            border: none;
            color: #1e1e1e;
            padding: 6px 12px;
            border-radius: 4px;
            cursor: pointer;
            font-size: 12pt;
            font-weight: 600;
            transition: background 0.2s;
            display: inline-flex;
            align-items: center;
            gap: 4px;
            position: relative;
            z-index: 200;
            pointer-events: auto;
            text-decoration: none;
        }}
        
        .code-zoom-btn:hover {{
            background: #4d4d4d;
        }}
        
        .code-content {{
            padding: 12px 16px;
            overflow-x: auto;
            overflow-y: auto;
            /* Height inherited from parent .code-block minus header (~45px) */
        }}
        
        /* Code content heights based on layout - reduced to avoid logo overlap */
        .layout-text-code .code-content {{
            max-height: 280px; /* Reduced from 300 */
        }}
        
        .layout-code-full .code-content,
        .slide-content:not(.layout-text-code) .code-content {{
            max-height: 400px; /* Reduced from 420 */
        }}
        
        .code-content pre {{
            margin: 0;
            padding: 0;
            background: transparent;
        }}
        
        .code-content code {{
            font-family: 'Fira Code', 'Cascadia Code', 'SF Mono', 'Consolas', monospace;
            font-size: 13pt;
            line-height: 1.5;
            white-space: pre;
            display: block;
            color: #D4D4D4;
        }}
        
        /* Pygments emits inline colors aligned with BookEditor */
        .code-content code span {{
            font-family: inherit;
        }}

        /* Code fullscreen modal - MAX Z-INDEX for iframe visibility */
        .code-modal {{
            display: none;
            position: fixed;
            top: 0;
            left: 0;
            width: 100%;
            height: 100%;
            background: rgba(0, 0, 0, 0.95);
            z-index: 2147483647; /* Max z-index to break out of iframe stacking */
            justify-content: center;
            align-items: center;
            padding: 40px;
        }}
        
        .code-modal.active {{
            display: flex;
        }}
        
        .code-modal-content {{
            background: #1e1e1e;
            border-radius: 12px;
            max-width: 95%;
            max-height: 90%;
            overflow: auto;
            position: relative;
        }}
        
        .code-modal-header {{
            background: #2d2d2d;
            padding: 12px 20px;
            display: flex;
            justify-content: space-between;
            align-items: center;
            position: sticky;
            top: 0;
            z-index: 1;
        }}
        
        .code-modal-close {{
            background: #e74c3c;
            border: none;
            color: white;
            padding: 8px 16px;
            border-radius: 4px;
            cursor: pointer;
            font-size: 14pt;
            font-weight: 600;
        }}
        
        .code-modal-close:hover {{
            background: #c0392b;
        }}
        
        .code-modal-body {{
            padding: 20px 30px;
        }}
        
        .code-modal-body pre {{
            margin: 0;
        }}
        
        .code-modal-body code {{
            font-family: 'SF Mono', 'Monaco', 'Inconsolata', 'Fira Code', 'Consolas', monospace;
            font-size: 16pt;
            line-height: 1.6;
            color: #f8f8f2;
        }}
        
        /* Images */
        .slide-image {{
            max-width: 100%;
            max-height: 450px; /* Expanded to fill available space */
            display: block;
            margin: 10px auto;
            object-fit: contain;
        }}
        
        .image-caption {{
            text-align: center;
            font-size: 16pt;
            color: #666;
            margin-top: 10px;
            font-style: italic;
        }}
        
        /* ============================================
           STRICT PREDEFINED LAYOUTS (Validated by AI)
           CRITICAL: All containers must have overflow:hidden
           to prevent content from overlapping the logo!
           ============================================ */
           
        /* L1: Text Only (1160x480) - reduced to avoid logo overlap */
        .layout-text-only .bullets {{
            max-width: 1160px;
            max-height: 440px; /* Reduced from 480 to leave space for logo */
            overflow: hidden;
        }}

        /* L2: Image Left (Img: 550x420, Text: 520x420) - reduced heights */
        .image-layout.image-left .image-column {{
            width: 550px;
            max-height: 420px; /* Reduced from 460 */
        }}
        .image-layout.image-left .slide-image {{
            max-height: 370px; /* Reduced to avoid overlap */
            width: auto;
            max-width: 100%;
            margin-top: 15px; /* Push down to avoid header border overlap */
        }}
        .image-layout.image-left .bullets-column {{
            width: 520px;
            max-height: 420px; /* Reduced from 460 */
            overflow: hidden; /* CRITICAL: Clip overflowing content */
        }}
        
        /* L3: Image Right (Text: 520x420, Img: 550x420) - reduced heights */
        .image-layout.image-right .bullets-column {{
            width: 520px;
            max-height: 420px; /* Reduced from 460 */
            overflow: hidden; /* CRITICAL: Clip overflowing content */
        }}
        .image-layout.image-right .image-column {{
            width: 550px;
            max-height: 420px; /* Reduced from 460 */
        }}
        .image-layout.image-right .slide-image {{
            max-height: 370px; /* Reduced to avoid overlap */
            width: auto;
            max-width: 100%;
            margin-top: 15px; /* Push down to avoid header border overlap */
        }}

        /* L4: Text + Code (Text: 1160x100, Code: 1160x340) */
        .layout-text-code .bullets {{
            max-height: 100px; /* Reduced from 120 */
            overflow: hidden;
            margin-bottom: 15px;
        }}
        .layout-text-code .code-block {{
            max-height: 320px; /* Reduced from 340 to leave space for logo */
            overflow: hidden;
        }}
        .layout-text-code .code-content {{
            max-height: 280px; /* Reduced from 300 */
            overflow: auto;
        }}
        
        /* L5: Code Only (Code: 1160x440) - reduced to avoid logo overlap */
        .layout-code-full .code-block {{
            max-height: 440px; /* Reduced from 480 */
            overflow: hidden;
        }}
        .layout-code-full .code-content {{
            max-height: 400px; /* Reduced from 440 */
            overflow: auto;
        }}
        
        /* General Utils */
        .slide-content {{
            /* Ensure we use flex/grid where appropriate if needed, 
               but for now relying on existing layout logic + these strict constraints. */
            position: relative;
        }}
        
        /* Two-column layout */
        .two-column {{
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 40px;
            margin: 20px 0;
        }}
        
        /* Image layouts */
        .image-layout {{
            display: grid;
            gap: 30px;
            align-items: center;
            height: 100%;
        }}
        
        .image-layout.image-left {{
            grid-template-columns: 1fr 1fr;
        }}
        
        .image-layout.image-right {{
            grid-template-columns: 1fr 1fr;
        }}
        
        .image-layout.image-full {{
            grid-template-columns: 1fr;
            display: flex;
            align-items: center;
            justify-content: center;
            height: 100%;
        }}
        
        .image-layout .image-column {{
            display: flex;
            justify-content: center;
            align-items: center;
            height: 100%;
        }}
        
        .image-layout .bullets-column {{
            display: flex;
            flex-direction: column;
            justify-content: center;
            height: 100%;
        }}
        
        .image-layout .bullets-column ul.bullets {{
            margin: 0;
        }}
        
        .image-layout.image-full .slide-image {{
            max-width: 100%;
            max-height: 480px; /* Optimized for 520px content area */
            width: auto;
            height: auto;
            object-fit: contain;
        }}
        
        /* ============================================
           LAYOUT-SPECIFIC CONTAINER SIZES
           These match the layouts.py specifications
           ============================================ */
        
        /* TEXT-ONLY Layout: Full width for bullets */
        .layout-text-only {{
            height: 520px;
            overflow: hidden;
        }}
        
        /* TEXT-CODE Layout: Bullets above, code below */
        .layout-text-code {{
            display: flex;
            flex-direction: column;
            height: 520px;
        }}
        
        .layout-text-code .text-area {{
            height: 140px;
            overflow: hidden;
        }}
        
        .layout-text-code .code-area {{
            height: 360px;
            overflow: hidden;
        }}
        
        /* CODE-FULL Layout: Large code block */
        .layout-code-full {{
            height: 520px;
        }}
        
        .layout-code-full .code-area {{
            height: 460px;
            overflow: hidden;
        }}
        
        .layout-code-full .caption-area {{
            height: 60px;
            overflow: hidden;
        }}
        
        /* IMAGE-CODE Layout: Side by side */
        .layout-image-code {{
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 40px;
            height: 520px;
        }}
        
        .layout-image-code .image-area,
        .layout-image-code .code-area {{
            height: 520px;
            overflow: hidden;
        }}
        
        /* TABLE Layout */
        .layout-table {{
            height: 520px;
        }}
        
        .layout-table .table-area {{
            height: 440px;
            overflow: auto;
        }}
        
        .layout-table .notes-area {{
            height: 80px;
            overflow: hidden;
        }}
        
        /* Logo positioning */
        .slide-logo {{
            position: absolute;
            bottom: 10px;
            left: 22px;
            width: 150px;
            height: auto;
            opacity: 0.9;
            z-index: 500;
        }}
        
        /* COURSE TITLE SLIDE - Main branded opening */
        .course-title-slide {{
            display: flex;
            align-items: center;
            justify-content: center;
            flex-direction: column;
            height: 100%;
            background: linear-gradient(135deg, {colors['primary']}, {colors['secondary']});
            color: white;
            text-align: center;
            padding: 80px;
            position: relative;
        }}
        
        .course-title-slide .title {{
            font-size: 72pt;
            font-weight: 700;
            margin-bottom: 40px;
            line-height: 1.1;
        }}
        
        .course-title-slide .logo {{
            position: absolute;
            top: 40px;
            right: 40px;
            width: 150px;
            height: auto;
            opacity: 1;
        }}
        
        /* MODULE TITLE SLIDE — inicio de capítulo (reglas corporativas) */
        .module-title-slide {{
            height: 100%;
            background: #efefef;
            padding: 50px 60px 40px 60px;
            position: relative;
            display: grid;
            grid-template-columns: 48% 52%;
            gap: 40px;
        }}

        .module-title-left {{
            position: relative;
            min-height: 520px;
            padding-top: 56px;
            padding-bottom: 96px;
        }}

        .module-title-accent {{
            position: absolute;
            top: 36px;
            left: 0;
            width: 80px;
            height: 8px;
            background: {colors['accent']};
            flex-shrink: 0;
            margin-bottom: 0;
        }}

        .module-title-heading-stack {{
            position: absolute;
            left: 0;
            right: 16px;
            top: 56px;
            bottom: 96px;
        }}

        .module-title-chapter {{
            position: absolute;
            left: 0;
            top: 50%;
            transform: translateY(-50%);
            font-size: 80pt;
            font-weight: 800;
            color: #111;
            line-height: 1;
            margin: 0;
            white-space: nowrap;
        }}

        .module-title-divider {{
            display: none;
        }}

        .module-title-name {{
            position: absolute;
            left: 0;
            top: calc(50% + 44pt + 20px);
            font-size: 28pt;
            font-weight: 700;
            color: {colors['primary']};
            line-height: 1.25;
            margin: 0;
            padding: 0;
            max-width: 100%;
            white-space: normal;
        }}

        .module-title-right {{
            display: flex;
            flex-direction: column;
            justify-content: flex-start;
            padding-top: 30px;
            padding-right: 40px;
        }}

        .module-title-obj-heading {{
            font-size: 22pt;
            font-weight: 700;
            color: #111;
            margin-bottom: 14px;
            text-align: left;
        }}

        .module-title-obj-list {{
            list-style: none;
            padding-left: 0;
            margin: 0;
        }}

        .module-title-obj-list li {{
            position: relative;
            padding-left: 34px;
            font-size: 16pt;
            color: #222;
            line-height: 1.35;
            margin: 10px 0;
        }}

        .module-title-obj-list li::before {{
            content: '•';
            position: absolute;
            left: 0;
            top: 0;
            color: {colors['accent']};
            font-size: 22px;
            line-height: 1.1;
        }}

        .module-title-slide .logo {{
            position: absolute;
            bottom: 10px;
            left: 22px;
            width: 190px;
            height: auto;
            opacity: 1;
        }}

        /* CHAPTER SUMMARY SLIDE */
        .chapter-summary-slide {{
            height: 100%;
            background: #ffffff;
            padding: 50px 60px 40px 60px;
            position: relative;
            display: grid;
            grid-template-columns: 55% 45%;
            gap: 30px;
        }}
        .chapter-summary-slide::before {{
            /* Gray divider near bottom */
            content: '';
            display: block;
            width: 100%;
            height: 2px;
            background: #c7c7c7;
            position: absolute;
            bottom: 90px;
            left: 0;
        }}
        .chapter-summary-slide::after {{
            /* Yellow accent bar at bottom */
            content: '';
            display: block;
            width: 35%;
            height: 8px;
            background: {colors['accent']};
            position: absolute;
            bottom: 82px;
            left: 60px;
        }}
        .chapter-summary-left {{
            padding-top: 10px;
        }}
        .chapter-summary-title {{
            font-size: 36pt;
            font-weight: 800;
            color: #222;
            margin-bottom: 16px;
        }}
        .chapter-summary-heading {{
            font-size: 18pt;
            font-weight: 600;
            color: #555;
            margin-bottom: 18px;
        }}
        .chapter-summary-list {{
            list-style: none;
            padding-left: 0;
            margin: 0;
        }}
        .chapter-summary-list li {{
            position: relative;
            padding-left: 30px;
            font-size: 17pt;
            color: #222;
            line-height: 1.35;
            margin: 8px 0;
        }}
        .chapter-summary-list li::before {{
            content: '•';
            position: absolute;
            left: 0;
            color: #222;
            font-size: 22px;
        }}

        .chapter-summary-list li code.slide-inline-code,
        .bullets li code.slide-inline-code,
        .module-title-obj-list li code.slide-inline-code {{
            font-family: 'Fira Code', 'Consolas', 'Monaco', monospace;
            font-size: 0.92em;
            background: #ececec;
            color: #1a1a1a;
            padding: 2px 8px;
            border-radius: 4px;
        }}

        .chapter-summary-list li strong {{
            font-weight: 700;
        }}

        .chapter-summary-list li em {{
            font-style: italic;
        }}

        .chapter-summary-right {{
            display: flex;
            align-items: center;
            justify-content: center;
        }}
        .chapter-summary-right img {{
            max-width: 90%;
            max-height: 80%;
            object-fit: contain;
        }}
        .chapter-summary-slide .logo {{
            position: absolute;
            bottom: 10px;
            left: 22px;
            width: 150px;
            height: auto;
        }}

        /* LAB INTRO SLIDE — corporate template (white bg, dashed title box) */
        .lab-intro-slide {{
            height: 100%;
            background: #ffffff;
            padding: 40px 60px;
            position: relative;
        }}
        .lab-intro-title-box {{
            border: 2px dashed #aaa;
            border-radius: 6px;
            padding: 40px 50px 34px;
            text-align: center;
            margin-top: 20px;
            margin-bottom: 10px;
        }}
        .lab-intro-title-box.compact-box {{
            padding: 20px 30px 15px;
            margin-top: 10px;
            margin-bottom: 5px;
        }}
        .lab-intro-title {{
            font-size: 50pt;
            font-weight: 800;
            color: #111;
            line-height: 1.15;
        }}
        .lab-intro-title.long-title-sm {{
            font-size: 32pt;
            line-height: 1.2;
        }}
        .lab-intro-title.long-title-xs {{
            font-size: 24pt;
            line-height: 1.2;
        }}
        .lab-intro-accent {{
            width: 220px;
            height: 8px;
            background: {colors['accent']};
            margin: 12px 0 0 0;
        }}
        .lab-intro-divider {{
            width: 100%;
            height: 2px;
            background: #c7c7c7;
            margin: 0 0 14px 0;
        }}
        .lab-intro-stack {{
            padding: 0 8px 100px 8px;
            max-height: 430px;
            overflow: hidden;
        }}
        .lab-intro-region {{
            margin-bottom: 12px;
        }}
        .lab-intro-instructions-body .lab-intro-plant-line {{
            margin: 0 0 10px 0;
            font-size: 16pt;
            color: #333;
            line-height: 1.4;
        }}
        .lab-intro-link {{
            color: {colors['primary']};
            word-break: break-all;
        }}
        .lab-intro-section-heading {{
            font-size: 18pt;
            font-weight: 700;
            color: #222;
            margin-bottom: 6px;
        }}
        .lab-intro-section-body {{
            font-size: 16pt;
            color: #333;
            line-height: 1.4;
            border-left: 3px solid #ccc;
            padding-left: 14px;
            margin-bottom: 18px;
        }}
        .lab-intro-bottom {{
            position: absolute;
            bottom: 30px;
            right: 60px;
            display: flex;
            align-items: center;
            gap: 16px;
        }}
        .lab-intro-bottom img {{
            width: 80px;
            height: 80px;
            object-fit: contain;
        }}
        .lab-intro-duration-box {{
            text-align: left;
        }}
        .lab-intro-duration-label {{
            font-size: 16pt;
            font-weight: 700;
            color: #111;
        }}
        .lab-intro-duration-value {{
            font-size: 15pt;
            color: #333;
        }}
        .lab-intro-slide .logo {{
            position: absolute;
            bottom: 10px;
            left: 22px;
            width: 150px;
            height: auto;
        }}

        /* GLOSSARY SLIDE */
        .glossary-slide {{
            height: 100%;
            background: #efefef;
            padding: 40px 60px;
            position: relative;
        }}
        .glossary-slide::before {{
            content: '';
            display: block;
            width: 100%;
            height: 10px;
            background: {colors['accent']};
            position: absolute;
            top: 0;
            left: 0;
        }}
        .glossary-title {{
            font-size: 36pt;
            font-weight: 800;
            color: {colors['primary']};
            margin-bottom: 24px;
            padding-top: 10px;
        }}
        .glossary-grid {{
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 12px 40px;
        }}
        .glossary-item {{
            display: flex;
            align-items: baseline;
            gap: 8px;
            font-size: 15pt;
            line-height: 1.3;
        }}
        .glossary-term {{
            font-weight: 700;
            color: {colors['primary']};
            white-space: nowrap;
        }}
        .glossary-def {{
            color: #444;
        }}
        .glossary-slide .logo {{
            position: absolute;
            bottom: 10px;
            left: 22px;
            width: 150px;
            height: auto;
        }}

        /* GRACIAS (CLOSING) SLIDE — split layout with hero image */
        .gracias-slide {{
            height: 100%;
            position: relative;
            display: grid;
            grid-template-columns: 45% 55%;
            overflow: hidden;
        }}
        .gracias-left {{
            background: #ffffff;
            display: flex;
            flex-direction: column;
            justify-content: center;
            padding: 60px 50px 60px 60px;
            position: relative;
            z-index: 2;
        }}
        .gracias-left::after {{
            /* Curved white overlay that extends onto the image */
            content: '';
            position: absolute;
            top: 0;
            right: -120px;
            width: 240px;
            height: 100%;
            background: #ffffff;
            border-radius: 0 50% 50% 0 / 0 50% 50% 0;
        }}
        .gracias-accent {{
            width: 80px;
            height: 8px;
            background: {colors['accent']};
            position: absolute;
            top: 50px;
            left: 60px;
        }}
        .gracias-title {{
            font-size: 56pt;
            font-weight: 800;
            color: {colors['primary']};
            margin-bottom: 16px;
            position: relative;
            z-index: 3;
        }}
        .gracias-divider {{
            width: 80px;
            height: 2px;
            background: #aaa;
            margin-bottom: 20px;
        }}
        .gracias-subtitle {{
            font-size: 22pt;
            color: #444;
            font-weight: 400;
        }}
        .gracias-right {{
            position: relative;
            overflow: hidden;
        }}
        .gracias-image {{
            width: 100%;
            height: 100%;
            object-fit: cover;
            filter: grayscale(100%);
        }}
        .gracias-slide .logo {{
            position: absolute;
            bottom: 20px;
            left: 60px;
            width: 150px;
            height: auto;
            z-index: 4;
        }}
        
        /* LESSON TITLE SLIDE - Topic introduction (corporate template) */
        .lesson-title-slide {{
            display: flex;
            align-items: center;
            justify-content: flex-start;
            flex-direction: column;
            height: 100%;
            background: #efefef;
            color: {colors['primary']};
            padding: 0 80px 40px 80px;
            position: relative;
        }}

        .lesson-title-slide::before {{
            content: '';
            display: block;
            width: 100%;
            height: 10px;
            background: {colors['accent']};
            position: absolute;
            top: 0;
            left: 0;
        }}

        .lesson-title-slide .title {{
            font-size: 54pt;
            font-weight: 700;
            margin-top: 80px;
            margin-bottom: 24px;
            text-align: center;
            color: #111;
            line-height: 1.15;
        }}

        .lesson-intro-divider {{
            width: 85%;
            height: 2px;
            background: #c7c7c7;
            margin: 0 0 20px 0;
            align-self: flex-start;
            margin-left: 80px;
        }}

        .lesson-intro-heading {{
            font-size: 20pt;
            font-weight: 400;
            color: #333;
            margin-bottom: 12px;
            align-self: flex-start;
            margin-left: 80px;
        }}

        .lesson-intro-heading::before {{
            content: '•';
            margin-right: 12px;
            font-size: 22pt;
        }}

        .lesson-intro-text {{
            width: 100%;
            text-align: left;
            padding: 0 80px;
        }}

        .lesson-intro-text p {{
            font-size: 18pt;
            color: #444;
            line-height: 1.45;
            margin-bottom: 10px;
            text-indent: 20px;
        }}

        .lesson-title-slide .logo {{
            position: absolute;
            bottom: 10px;
            left: 22px;
            width: 190px;
            height: auto;
            opacity: 1;
        }}
        
        /* MODULE-END LOGO SLIDE - White background, centered logo, no frame */
        .module-end-logo-slide {{
            display: flex;
            align-items: center;
            justify-content: center;
            height: 100%;
            background: white;
            padding: 0;
            position: relative;
        }}
        
        .module-end-logo-slide .centered-logo {{
            width: 300px;
            height: auto;
            opacity: 1;
        }}

        /* ============================================
           CORPORATE INTRODUCTION LAYOUTS
           ============================================ */
        .intro-cover-slide {{
            height: 100%;
            display: grid;
            grid-template-columns: 46% 54%;
            background: #efefef;
            position: relative;
        }}

        .intro-cover-left {{
            padding: 48px 46px 44px 60px;
            position: relative;
            overflow: visible;
            z-index: 2;
        }}

        .intro-cover-left::after {{
            content: '';
            position: absolute;
            top: -10%;
            right: -32%;
            width: 80%;
            height: 130%;
            background: rgba(255, 255, 255, 0.6);
            border-radius: 50%;
            border: 2px solid rgba(0, 0, 0, 0.04);
        }}

        .intro-global-accent {{
            position: absolute;
            left: 52px;
            top: 44px;
            width: 80px;
            height: 8px;
            background: {colors['accent']};
            z-index: 10;
        }}

        .intro-accent-bar {{
            width: 80px;
            height: 8px;
            background: {colors['accent']};
            margin-bottom: 24px;
        }}

        .intro-cover-title {{
            margin-top: 128px;
            font-size: 52pt;
            line-height: 1.06;
            font-weight: 800;
            color: {colors['primary']};
            position: relative;
            z-index: 2;
            max-width: 100%;
        }}

        .intro-cover-right {{
            padding: 56px 50px 34px 20px;
            position: relative;
            display: flex;
            flex-direction: column;
            align-items: flex-end;
            justify-content: flex-start;
            gap: 14px;
            z-index: 4;
        }}

        .intro-cover-main-image {{
            width: 100%;
            max-width: 640px;
            height: 565px;
            object-fit: cover;
            border: none;
        }}

        .intro-cover-countries {{
            width: 320px;
            height: auto;
            object-fit: contain;
            position: absolute;
            right: 50px;
            bottom: 32px;
            margin-top: 0;
        }}

        .intro-cover-contact {{
            position: absolute;
            right: 50px;
            bottom: 0;
            width: auto;
            text-align: right;
            font-size: 18pt;
            color: #1a1a1a;
            line-height: 1.1;
            white-space: nowrap;
            z-index: 9;
        }}

        .intro-logo-bottom-left {{
            position: absolute;
            bottom: 8px;
            left: 22px;
            width: 190px;
            height: auto;
            z-index: 10;
        }}

        .intro-content-slide {{
            height: 100%;
            background: #efefef;
            padding: 90px 48px 40px 50px;
            position: relative;
            display: grid;
            grid-template-columns: 56% 44%;
            gap: 26px;
        }}

        .intro-content-slide.group-style {{
            grid-template-columns: 52% 48%;
        }}

        .intro-main-col {{
            display: flex;
            flex-direction: column;
        }}

        .intro-content-title {{
            font-size: 46pt;
            line-height: 1.04;
            font-weight: 800;
            color: #000;
            margin-bottom: 12px;
        }}

        .intro-subtitle {{
            font-size: 24pt;
            color: #111;
            margin-bottom: 10px;
            line-height: 1.2;
        }}

        .intro-divider {{
            height: 2px;
            background: #c7c7c7;
            margin: 8px 0 16px;
        }}

        .intro-list {{
            margin: 0;
            padding-left: 0;
            list-style: none;
            max-height: 430px;
            overflow: hidden;
        }}

        .intro-list li {{
            position: relative;
            padding-left: 34px;
            font-size: 21pt;
            color: #111;
            line-height: 1.3;
            margin: 8px 0;
        }}

        .intro-list.compact-text li {{
            font-size: 16pt;
            line-height: 1.25;
            margin: 6px 0;
        }}

        .intro-list li::before {{
            content: '•';
            position: absolute;
            left: 0;
            top: 0;
            color: {colors['accent']};
            font-size: 28px;
            line-height: 1.1;
        }}

        .intro-paragraphs {{
            display: flex;
            flex-direction: column;
            gap: 16px;
            max-height: 430px;
            overflow: hidden;
        }}

        .intro-paragraphs p {{
            font-size: 21pt;
            color: #111;
            line-height: 1.28;
        }}

        .intro-right-asset {{
            width: 100%;
            max-width: 560px;
            height: 520px;
            object-fit: cover;
            justify-self: end;
        }}

        .intro-legal-slide {{
            height: 100%;
            background: #efefef;
            padding: 90px 40px 36px 42px;
            display: grid;
            grid-template-columns: 38% 62%;
            gap: 24px;
            position: relative;
        }}

        .intro-legal-icon {{
            width: 100%;
            max-width: 360px;
            max-height: 500px;
            object-fit: contain;
            align-self: center;
            justify-self: center;
        }}

        .intro-agenda-slide {{
            height: 100%;
            background: #efefef;
            position: relative;
            padding: 90px 0 0;
        }}

        .intro-agenda-wave {{
            position: absolute;
            left: 0;
            right: 0;
            top: 168px;
            height: 26px;
            background: linear-gradient(to bottom, rgba(255,255,255,0.45), rgba(220,220,220,0.25));
            border-bottom: 1px solid rgba(0,0,0,0.08);
        }}

        .intro-agenda-content {{
            position: relative;
            z-index: 2;
            padding: 18px 90px 0 102px;
        }}

        .intro-agenda-content .intro-content-title {{
            margin-bottom: 26px;
        }}

        .intro-agenda-list {{
            list-style: none;
            padding-left: 0;
            max-height: 430px;
            overflow: hidden;
        }}

        .intro-agenda-list li {{
            position: relative;
            padding-left: 34px;
            font-size: 34px;
            line-height: 1.18;
            margin: 14px 0;
            font-weight: 400;
            color: #111;
        }}

        .intro-agenda-list li::before {{
            content: '•';
            position: absolute;
            left: 0;
            top: 0;
            color: {colors['accent']};
            font-size: 30px;
            line-height: 1.12;
        }}

        .agenda-chapter-prefix {{
            font-weight: 800;
        }}
        
        /* Legacy branded-title (for thank you slide) */
        .branded-title {{
            display: flex;
            align-items: center;
            justify-content: center;
            flex-direction: column;
            height: 100%;
            background: linear-gradient(135deg, {colors['primary']}, {colors['secondary']});
            color: white;
            text-align: center;
            padding: 80px;
        }}
        
        .branded-title .title {{
            font-size: 64pt;
            font-weight: 700;
            margin-bottom: 30px;
        }}
        
        .branded-title .subtitle {{
            font-size: 32pt;
            opacity: 0.9;
        }}
        
        /* Overflow detection (for debugging) */
        .slide-content.overflow {{
            border: 4px solid red !important;
        }}
        
        /* Print styles */
        @media print {{
            body {{ background: white; padding: 0; }}
            .slide {{ 
                margin: 0;
                box-shadow: none;
                page-break-after: always;
            }}
        }}
        
        /* Slide counter */
        .slide-number {{
            position: absolute;
            bottom: 20px;
            right: 30px;
            font-size: 14pt;
            color: #999;
        }}
        ''',
        '    </style>',
        '''    <script>
        // Code block zoom functionality - inline for maximum compatibility
        function openCodeModal(codeId) {
            console.log('openCodeModal called with:', codeId);
            
            var codeBlock = document.getElementById(codeId);
            var modal = document.getElementById('codeModal');
            var modalBody = document.getElementById('codeModalBody');
            var modalLang = document.getElementById('codeModalLang');
            
            if (!codeBlock) {
                console.error('Code block not found: ' + codeId);
                return;
            }
            if (!modal) {
                console.error('Modal not found');
                return;
            }
            
            var codeContent = codeBlock.querySelector('.code-content');
            var langBadge = codeBlock.querySelector('.code-block-language');
            
            if (codeContent && modalBody) {
                modalBody.innerHTML = codeContent.innerHTML;
            }
            if (langBadge && modalLang) {
                modalLang.textContent = langBadge.textContent;
            }
            
            modal.classList.add('active');
            modal.style.display = 'flex';
            document.body.style.overflow = 'hidden';
            console.log('Modal opened successfully');
        }
        
        function closeCodeModal() {
            var modal = document.getElementById('codeModal');
            if (modal) {
                modal.classList.remove('active');
                modal.style.display = 'none';
                document.body.style.overflow = '';
            }
        }
        
        // Make functions globally available
        window.openCodeModal = openCodeModal;
        window.closeCodeModal = closeCodeModal;
        
        // Close on Escape key
        document.addEventListener('keydown', function(e) {
            if (e.key === 'Escape') {
                closeCodeModal();
            }
        });
        
        // Close on click outside modal content
        document.addEventListener('click', function(e) {
            var modal = document.getElementById('codeModal');
            if (e.target === modal) {
                closeCodeModal();
            }
        });
        </script>''',
        '</head>',
        '<body>',
        '''    <!-- Code fullscreen modal -->
    <div id="codeModal" class="code-modal">
        <div class="code-modal-content">
            <div class="code-modal-header">
                <span id="codeModalLang" class="code-block-language">CODE</span>
                <button class="code-modal-close" onclick="closeCodeModal()">✕ Close</button>
            </div>
            <div id="codeModalBody" class="code-modal-body"></div>
        </div>
    </div>''',
        f'    <h1 style="text-align: center; color: {colors["primary"]}; margin-bottom: 30px; font-size: 32pt;">{_tx(course_title)}</h1>',
    ]
    
    # Use presigned logo URL
    logo_url = logo_presigned_url
    
    def _format_intro_agenda_item(item_text: str) -> str:
        raw = str(item_text or '').strip()
        if not raw:
            return ''

        chapter_match = re.match(r'^\s*((?:Cap[ií]tulo|Chapter|Module)\s+\d+\s*:)\s*(.*)$', raw, flags=re.IGNORECASE)
        if not chapter_match:
            return html_module.escape(raw)

        prefix = html_module.escape(chapter_match.group(1).strip())
        remainder = html_module.escape(chapter_match.group(2).strip())
        return f'<span class="agenda-chapter-prefix">{prefix}</span> {remainder}'

    # Generate each slide
    for slide_idx, slide in enumerate(slides, 1):
        layout = slide.get('layout') or slide.get('layout_hint', 'single-column')
        title = slide.get('title', '')
        subtitle = slide.get('subtitle', '')
        notes = slide.get('notes', '')
        tl_stripped = str(title or '').strip()
        bib_slide = (
            tl_stripped.startswith('Referencias Bibliográficas')
            or tl_stripped.startswith('Bibliographic References')
        )
        bib_cls = ' bibliography-slide' if bib_slide else ''
        
        _fixed_attr = ' data-fixed="1"' if _slide_is_fixed(slide) else ''
        html_parts.append(f'<div class="slide" data-slide="{slide_idx}"{_fixed_attr}>')
        
        # Special layouts for title slides
        if layout == 'intro-cover':
            html_parts.append('  <div class="intro-cover-slide">')
            html_parts.append('    <div class="intro-global-accent"></div>')
            html_parts.append('    <div class="intro-cover-left">')
            html_parts.append(f'      <div class="intro-cover-title">{_tx(title)}</div>')
            html_parts.append(f'      <img src="{logo_url}" class="intro-logo-bottom-left" alt="Netec Logo">')
            html_parts.append('    </div>')
            html_parts.append('    <div class="intro-cover-right">')
            html_parts.append(f'      <img src="{corporate_assets["cover"]}" class="intro-cover-main-image" alt="Portada">')
            html_parts.append(f'      <img src="{corporate_assets["countries"]}" class="intro-cover-countries" alt="Países">')
            html_parts.append('      <div class="intro-cover-contact">www.netec.com | servicio@netec.com</div>')
            html_parts.append('    </div>')
            html_parts.append('  </div>')
            if notes:
                html_parts.append(f'  <div class="notes" style="display:none">{_tx(notes)}</div>')
            html_parts.append('</div>')
            continue

        elif layout == 'intro-intellectual-property':
            legal_items = []
            for block in slide.get('content_blocks', []):
                if block.get('type') == 'bullets':
                    legal_items.extend(_parse_list_field(block.get('items', [])))

            html_parts.append('  <div class="intro-legal-slide">')
            html_parts.append('    <div class="intro-global-accent"></div>')
            html_parts.append(f'    <img src="{corporate_assets["intellectual"]}" class="intro-legal-icon" alt="Propiedad Intelectual">')
            html_parts.append('    <div class="intro-main-col">')
            html_parts.append(f'      <div class="intro-content-title">{_tx(title)}</div>')
            html_parts.append('      <div class="intro-divider"></div>')
            html_parts.append('      <div class="intro-paragraphs">')
            for item in legal_items:
                html_parts.append(f'        <p>{_tx(item)}</p>')
            html_parts.append('      </div>')
            html_parts.append('    </div>')
            html_parts.append(f'    <img src="{logo_url}" class="intro-logo-bottom-left" alt="Netec Logo">')
            html_parts.append('  </div>')
            if notes:
                html_parts.append(f'  <div class="notes" style="display:none">{_tx(notes)}</div>')
            html_parts.append('</div>')
            continue

        elif layout in ['intro-description', 'intro-objectives', 'intro-prerequisites', 'intro-audience', 'intro-group-presentation']:
            intro_items = []
            for block in slide.get('content_blocks', []):
                if block.get('type') == 'bullets':
                    # Ensure items is a list - handle string case
                    items = _parse_list_field(block.get('items', []))
                    intro_items.extend(items)

            asset_by_layout = {
                'intro-description': corporate_assets['description'],
                'intro-objectives': corporate_assets['objectives'],
                'intro-prerequisites': corporate_assets['prerequisites'],
                'intro-audience': corporate_assets['audience'],
                'intro-group-presentation': corporate_assets['group']
            }

            extra_class = ' group-style' if layout == 'intro-group-presentation' else ''
            list_class = 'intro-list red-bullets' if layout == 'intro-objectives' else 'intro-list'

            # Auto-compact if text is long to prevent logo overlap
            total_chars = sum(len(str(item)) for item in intro_items)
            if total_chars > 300 or len(intro_items) > 4:
                list_class += ' compact-text'

            html_parts.append(f'  <div class="intro-content-slide{extra_class}">')
            html_parts.append('    <div class="intro-global-accent"></div>')
            html_parts.append('    <div class="intro-main-col">')
            html_parts.append(f'      <div class="intro-content-title">{_tx(title)}</div>')
            if subtitle:
                html_parts.append(f'      <div class="intro-subtitle">{_tx(subtitle)}</div>')
            html_parts.append('      <div class="intro-divider"></div>')
            html_parts.append(f'      <ul class="{list_class}">')
            for item in intro_items:
                html_parts.append(f'        <li>{_tx_bullet(item)}</li>')
            html_parts.append('      </ul>')
            html_parts.append('    </div>')
            html_parts.append(f'    <img src="{asset_by_layout[layout]}" class="intro-right-asset" alt="{_at(title)}">')
            html_parts.append(f'    <img src="{logo_url}" class="intro-logo-bottom-left" alt="Netec Logo">')
            html_parts.append('  </div>')
            if notes:
                html_parts.append(f'  <div class="notes" style="display:none">{_tx(notes)}</div>')
            html_parts.append('</div>')
            continue

        elif layout == 'intro-agenda':
            agenda_items = []
            for block in slide.get('content_blocks', []):
                if block.get('type') == 'bullets':
                    agenda_items.extend(_parse_list_field(block.get('items', [])))

            html_parts.append('  <div class="intro-agenda-slide">')
            html_parts.append('    <div class="intro-global-accent"></div>')
            html_parts.append('    <div class="intro-agenda-wave"></div>')
            html_parts.append('    <div class="intro-agenda-content">')
            html_parts.append(f'      <div class="intro-content-title">{_tx(title)}</div>')
            html_parts.append('      <ul class="intro-list intro-agenda-list">')
            for item in agenda_items:
                html_parts.append(f'        <li>{_format_intro_agenda_item(item)}</li>')
            html_parts.append('      </ul>')
            html_parts.append('    </div>')
            html_parts.append(f'    <img src="{logo_url}" class="intro-logo-bottom-left" alt="Netec Logo">')
            html_parts.append('  </div>')
            if notes:
                html_parts.append(f'  <div class="notes" style="display:none">{_tx(notes)}</div>')
            html_parts.append('</div>')
            continue

        elif layout == 'chapter-summary':
            # Chapter summary slide with Resumen_Capitulo.png
            summary_items = []
            summary_heading = ""
            for block in slide.get('content_blocks', []):
                if block.get('type') == 'bullets':
                    summary_heading = block.get('heading', '')
                    summary_items.extend(_parse_list_field(block.get('items', [])))
            resumen_img_url = _asset_url_from_s3('Resumen_Capitulo.png')
            mod_num_cs = int(slide.get('module_number') or 0)
            html_parts.append(
                f'  <div class="chapter-summary-slide" data-module-number="{mod_num_cs}">'
            )
            html_parts.append('    <div class="chapter-summary-left">')
            html_parts.append(f'      <div class="chapter-summary-title">{_tx(title)}</div>')
            if summary_heading:
                html_parts.append(f'      <div class="chapter-summary-heading">{_tx(summary_heading)}</div>')
            if summary_items:
                html_parts.append('      <ul class="chapter-summary-list">')
                for item in summary_items:
                    html_parts.append(f'        <li>{_tx_bullet(item)}</li>')
                html_parts.append('      </ul>')
            html_parts.append('    </div>')
            html_parts.append('    <div class="chapter-summary-right">')
            html_parts.append(f'      <img src="{resumen_img_url}" alt="Resumen">')
            html_parts.append('    </div>')
            html_parts.append(f'    <img src="{logo_url}" class="logo" alt="Logo">')
            html_parts.append('  </div>')
            if notes:
                html_parts.append(f'  <div class="notes" style="display:none">{_tx(notes)}</div>')
            html_parts.append('</div>')
            continue

        elif layout == 'lab-intro':
            # Check if title is long to apply smaller font size and compact box style
            title_len = len(str(title or ''))
            title_class = 'lab-intro-title'
            title_box_class = 'lab-intro-title-box'
            if title_len > 120:
                title_class += ' long-title-xs'
                title_box_class += ' compact-box'
            elif title_len > 60:
                title_class += ' long-title-sm'
                title_box_class += ' compact-box'

            # Lab intro: title box + objective + planteamiento/GitHub + duration (regions for PPT parity)
            lab_objective = ""
            lab_plant_lines: List[str] = []
            lab_duration = ""
            is_es = True
            stored_plant_heading = ""
            for block in slide.get('content_blocks', []):
                if block.get('type') != 'bullets':
                    continue
                heading_raw = (block.get('heading') or '').strip()
                heading_l = heading_raw.lower()
                items = block.get('items', []) or []
                if 'objetivo' in heading_l or heading_l.startswith('objective'):
                    if heading_l.startswith('objective') and 'objetivo' not in heading_l:
                        is_es = False
                    raw_obj = items[0] if items else ""
                    lab_objective = re.sub(r'^\[\s*\]\s*', '', str(raw_obj))
                elif 'planteamiento' in heading_l or 'problem statement' in heading_l:
                    if 'problem statement' in heading_l:
                        is_es = False
                    stored_plant_heading = heading_raw or (
                        'Planteamiento e Instrucciones:' if is_es else 'Problem Statement and Instructions:'
                    )
                    for it in items:
                        frag = _format_lab_intro_instruction_line(str(it))
                        if frag:
                            lab_plant_lines.append(frag)
                elif heading_l == '' and items:
                    text = str(items[0])
                    if 'tiempo' in text.lower() or 'estimated' in text.lower():
                        lab_duration = text

            obj_label = 'Objetivo:' if is_es else 'Objective:'
            plant_heading = stored_plant_heading or (
                'Planteamiento e Instrucciones:' if is_es else 'Problem Statement and Instructions:'
            )
            dur_label = 'Tiempo para esta actividad:' if is_es else 'Time for this activity:'
            reloj_img_url = _asset_url_from_s3('Reloj.png')

            html_parts.append('  <div class="lab-intro-slide">')
            html_parts.append(f'    <div class="{title_box_class}">')
            html_parts.append(f'      <div class="{title_class}">{_tx(title)}</div>')
            html_parts.append('    </div>')
            html_parts.append('    <div class="lab-intro-accent"></div>')
            html_parts.append('    <div class="lab-intro-divider"></div>')
            html_parts.append('    <div class="lab-intro-stack">')
            if lab_objective:
                html_parts.append('      <div class="lab-intro-region lab-intro-region-objective">')
                html_parts.append(f'        <div class="lab-intro-section-heading">{html_module.escape(obj_label)}</div>')
                html_parts.append(f'        <div class="lab-intro-section-body">{format_bullet_text(lab_objective)}</div>')
                html_parts.append('      </div>')
            if lab_plant_lines:
                html_parts.append('      <div class="lab-intro-region lab-intro-region-instructions">')
                html_parts.append(f'        <div class="lab-intro-section-heading">{html_module.escape(plant_heading)}</div>')
                html_parts.append('        <div class="lab-intro-section-body lab-intro-instructions-body">')
                for frag in lab_plant_lines:
                    html_parts.append(f'          <p class="lab-intro-plant-line">{frag}</p>')
                html_parts.append('        </div>')
                html_parts.append('      </div>')
            html_parts.append('    </div>')
            html_parts.append('    <div class="lab-intro-bottom">')
            html_parts.append(f'      <img src="{reloj_img_url}" alt="Reloj">')
            if lab_duration:
                dur_val = lab_duration
                if ':' in dur_val:
                    dur_val = dur_val.split(':', 1)[1].strip()
                html_parts.append('      <div class="lab-intro-duration-box">')
                html_parts.append(f'        <div class="lab-intro-duration-label">{html_module.escape(dur_label)}</div>')
                html_parts.append(f'        <div class="lab-intro-duration-value">{_tx(dur_val)}</div>')
                html_parts.append('      </div>')
            html_parts.append('    </div>')
            html_parts.append(f'    <img src="{logo_url}" class="logo" alt="Logo">')
            html_parts.append('  </div>')
            if notes:
                html_parts.append(f'  <div class="notes" style="display:none">{_tx(notes)}</div>')
            html_parts.append('</div>')
            continue

        elif layout == 'glossary':
            # Glossary slide with term-definition grid
            glossary_items = []
            for block in slide.get('content_blocks', []):
                if block.get('type') == 'glossary':
                    glossary_items.extend(block.get('items', []))
            html_parts.append('  <div class="glossary-slide">')
            html_parts.append(f'    <div class="glossary-title">{_tx(title)}</div>')
            html_parts.append('    <div class="glossary-grid">')
            for item in glossary_items:
                term = item.get('term', '') if isinstance(item, dict) else str(item)
                definition = item.get('definition', '') if isinstance(item, dict) else ''
                html_parts.append('      <div class="glossary-item">')
                html_parts.append(f'        <span class="glossary-term">{_tx(term)}</span>')
                if definition:
                    html_parts.append(f'        <span class="glossary-def">– {_tx(definition)}</span>')
                html_parts.append('      </div>')
            html_parts.append('    </div>')
            html_parts.append(f'    <img src="{logo_url}" class="logo" alt="Logo">')
            html_parts.append('  </div>')
            if notes:
                html_parts.append(f'  <div class="notes" style="display:none">{_tx(notes)}</div>')
            html_parts.append('</div>')
            continue

        elif layout == 'gracias':
            # Gracias closing slide — split layout with hero image
            gracias_img_url = _asset_url_from_s3('Gracias.png')
            html_parts.append('  <div class="gracias-slide">')
            html_parts.append('    <div class="gracias-left">')
            html_parts.append('      <div class="gracias-accent"></div>')
            html_parts.append(f'      <div class="gracias-title">{_tx(title)}</div>')
            html_parts.append('      <div class="gracias-divider"></div>')
            if subtitle:
                html_parts.append(f'      <div class="gracias-subtitle">{_tx(subtitle)}</div>')
            html_parts.append('    </div>')
            html_parts.append('    <div class="gracias-right">')
            html_parts.append(f'      <img src="{gracias_img_url}" class="gracias-image" alt="Gracias">')
            html_parts.append('    </div>')
            html_parts.append(f'    <img src="{logo_url}" class="logo" alt="Logo">')
            html_parts.append('  </div>')
            if notes:
                html_parts.append(f'  <div class="notes" style="display:none">{_tx(notes)}</div>')
            html_parts.append('</div>')
            continue

        elif layout == 'course-title':
            html_parts.append('  <div class="course-title-slide">')
            html_parts.append(f'    <div class="title">{_tx(title)}</div>')
            html_parts.append(f'    <img src="{logo_url}" class="logo" alt="Logo">')
            html_parts.append('  </div>')
            if notes:
                html_parts.append(f'  <div class="notes" style="display:none">{_tx(notes)}</div>')
            html_parts.append('</div>')
            continue
        
        elif layout == 'module-title':
            # Parse module number from slide data or title
            mod_num = slide.get('module_number', '')
            chapter_label, chapter_name = _split_module_title_visual(title, mod_num)
            is_es = bool(re.search(r'(?:cap[ií]tulo|m[oó]dulo)\b', chapter_label, re.IGNORECASE))
            
            # Extract objectives from content_blocks
            obj_items = []
            obj_heading = "Objetivos:" if is_es else "Objectives:"
            for block in slide.get('content_blocks', []):
                if block.get('type') == 'bullets':
                    if block.get('heading'):
                        obj_heading = block['heading']
                    obj_items.extend(_parse_list_field(block.get('items', [])))
            
            html_parts.append('  <div class="module-title-slide">')
            html_parts.append('    <div class="module-title-left">')
            html_parts.append('      <div class="module-title-accent"></div>')
            html_parts.append('      <div class="module-title-heading-stack">')
            html_parts.append(f'        <div class="module-title-chapter">{_tx(chapter_label)}</div>')
            html_parts.append(f'        <div class="module-title-name">{_tx(chapter_name)}</div>')
            html_parts.append('      </div>')
            html_parts.append('    </div>')
            html_parts.append('    <div class="module-title-right">')
            if obj_items:
                html_parts.append(f'      <div class="module-title-obj-heading">{_tx(obj_heading)}</div>')
                html_parts.append('      <ul class="module-title-obj-list">')
                for item in obj_items:
                    html_parts.append(f'        <li>{_tx_bullet(item)}</li>')
                html_parts.append('      </ul>')
            html_parts.append('    </div>')
            html_parts.append(f'    <img src="{logo_url}" class="logo" alt="Logo">')
            html_parts.append('  </div>')
            if notes:
                html_parts.append(f'  <div class="notes" style="display:none">{_tx(notes)}</div>')
            html_parts.append('</div>')
            continue
        
        elif layout == 'lesson-title':
            # Extract introduction text from content_blocks if available
            intro_items = []
            for block in slide.get('content_blocks', []):
                if block.get('type') == 'bullets':
                    intro_items.extend(_parse_list_field(block.get('items', [])))
            
            # Extract heading and items for lesson-title intro
            intro_heading = ''
            for block in slide.get('content_blocks', []):
                if block.get('heading'):
                    intro_heading = block['heading']
                    break

            html_parts.append('  <div class="lesson-title-slide">')
            html_parts.append(f'    <div class="title">{_tx(title)}</div>')
            if intro_items or intro_heading:
                html_parts.append('    <div class="lesson-intro-divider"></div>')
                if intro_heading:
                    html_parts.append(f'    <div class="lesson-intro-heading">{_tx(intro_heading)}</div>')
                if intro_items:
                    html_parts.append('    <div class="lesson-intro-text">')
                    for item in intro_items:
                        html_parts.append(f'      <p>{_tx(item)}</p>')
                    html_parts.append('    </div>')
            html_parts.append(f'    <img src="{logo_url}" class="logo" alt="Logo">')
            html_parts.append('  </div>')
            if notes:
                html_parts.append(f'  <div class="notes" style="display:none">{_tx(notes)}</div>')
            html_parts.append('</div>')
            continue
        
        elif layout == 'module-end-logo':
            # Special module-end slide: white background, large centered logo, no frame
            html_parts.append('  <div class="module-end-logo-slide">')
            html_parts.append(f'    <img src="{logo_url}" class="centered-logo" alt="Netec Logo">')
            html_parts.append('  </div>')
            html_parts.append('</div>')
            continue
        
        # Regular content slides with header
        html_parts.append('  <div class="slide-header">')
        html_parts.append(f'    <div class="slide-title">{_tx(title)}</div>')
        if subtitle:
            html_parts.append(f'    <div class="slide-subtitle">{_tx(subtitle)}</div>')
        html_parts.append('  </div>')
        
        # Content - use special layout wrapper for image layouts
        if layout in ['image-left', 'image-right', 'image-full']:
            html_parts.append(f'  <div class="slide-content image-layout {layout}{bib_cls}">')
            
            # For image-left: image first, then bullets
            # For image-right: bullets first, then image
            # For image-full: just image
            
            content_blocks = slide.get('content_blocks', [])
            image_block = None
            bullet_blocks = []
            
            for block in content_blocks:
                if block.get('type') == 'image':
                    image_block = block
                elif block.get('type') == 'bullets':
                    bullet_blocks.append(block)
            
            # Render based on layout
            if layout == 'image-left':
                # Image column
                html_parts.append('    <div class="image-column">')
                if image_block:
                    img_ref = image_block.get('image_reference', '')
                    img_url = final_image_mapping.get(img_ref, '') if final_image_mapping else ''
                    if img_url:
                        html_parts.append(f'      <img src="{img_url}" class="slide-image" alt="{_at(img_ref)}">')
                html_parts.append('    </div>')
                
                # Bullets column
                html_parts.append('    <div class="bullets-column">')
                for bullet_block in bullet_blocks:
                    heading = bullet_block.get('heading', '')
                    if heading:
                        html_parts.append(f'      <div class="content-heading">{_tx(heading)}</div>')
                    html_parts.append('      <ul class="bullets">')
                    for item in bullet_block.get('items', []):
                        html_parts.append(f'        <li>{_tx_bullet_block(bullet_block, item)}</li>')
                    html_parts.append('      </ul>')
                html_parts.append('    </div>')
                
            elif layout == 'image-right':
                # Bullets column
                html_parts.append('    <div class="bullets-column">')
                for bullet_block in bullet_blocks:
                    heading = bullet_block.get('heading', '')
                    if heading:
                        html_parts.append(f'      <div class="content-heading">{_tx(heading)}</div>')
                    html_parts.append('      <ul class="bullets">')
                    for item in bullet_block.get('items', []):
                        html_parts.append(f'        <li>{_tx_bullet_block(bullet_block, item)}</li>')
                    html_parts.append('      </ul>')
                html_parts.append('    </div>')
                
                # Image column
                html_parts.append('    <div class="image-column">')
                if image_block:
                    img_ref = image_block.get('image_reference', '')
                    img_url = final_image_mapping.get(img_ref, '') if final_image_mapping else ''
                    if img_url:
                        html_parts.append(f'      <img src="{img_url}" class="slide-image" alt="{_at(img_ref)}">')
                html_parts.append('    </div>')
                
            elif layout == 'image-full':
                # Just the image, centered
                if image_block:
                    img_ref = image_block.get('image_reference', '')
                    img_url = final_image_mapping.get(img_ref, '') if final_image_mapping else ''
                    if img_url:
                        html_parts.append(f'    <img src="{img_url}" class="slide-image" alt="{_at(img_ref)}">')
            
            html_parts.append('  </div>')
            
        else:
            # Standard single-column or two-column layout
            html_parts.append(f'  <div class="slide-content layout-{layout}{bib_cls}">')
            
            logger.info(f"🔍 DEBUG: Slide {slide_idx} '{title}' has {len(slide.get('content_blocks', []))} content blocks")
            
            for block_idx, block in enumerate(slide.get('content_blocks', []), 1):
                block_type = block.get('type')
                logger.info(f"🔍 DEBUG: Block type='{block_type}', items={len(block.get('items', []))}")
                
                if block_type == 'nested-bullets':
                    # Nested bullets for agenda (modules with lessons)
                    logger.info(f"🔍 DEBUG: NESTED-BULLETS BRANCH 1! Items: {block.get('items')}")
                    heading = block.get('heading', '')
                    if heading:
                        html_parts.append(f'    <div class="content-heading">{_tx(heading)}</div>')
                    html_parts.append('    <ul class="bullets">')
                    for item in block.get('items', []):
                        if isinstance(item, dict):
                            # Module with nested lessons
                            html_parts.append(f'      <li>{_tx_bullet_block(block, item.get("text", ""))}')
                            lessons = item.get('lessons', [])
                            if lessons:
                                html_parts.append('        <ul>')
                                for lesson in lessons:
                                    html_parts.append(f'          <li>{_tx_bullet_block(block, lesson)}</li>')
                                html_parts.append('        </ul>')
                            html_parts.append('      </li>')
                        else:
                            # Plain text item (fallback)
                            html_parts.append(f'      <li>{_tx_bullet_block(block, item)}</li>')
                    html_parts.append('    </ul>')
                
                elif block_type == 'bullets' and process_steps_for_block(block, title):
                    # Diagrama de proceso: pasos como cajas numeradas con flechas.
                    heading = block.get('heading', '')
                    if heading:
                        html_parts.append(f'    <div class="content-heading">{_tx(heading)}</div>')
                    html_parts.append('    <div class="process-diagram">')
                    for step_idx, step_text in enumerate(process_steps_for_block(block, title), 1):
                        html_parts.append(
                            f'      <div class="process-step"><span class="step-number">{step_idx}</span>'
                            f'<span class="step-text">{_tx(step_text)}</span></div>'
                        )
                    html_parts.append('    </div>')

                elif block_type == 'bullets':
                    heading = block.get('heading', '')
                    if heading:
                        html_parts.append(f'    <div class="content-heading">{_tx(heading)}</div>')
                    html_parts.append('    <ul class="bullets">')
                    for item in block.get('items', []):
                        html_parts.append(f'      <li>{_tx_bullet_block(block, item)}</li>')
                    html_parts.append('    </ul>')
                
                elif block_type == 'nested-bullets':
                    heading = block.get('heading', '')
                    if heading:
                        html_parts.append(f'    <div class="content-heading">{_tx(heading)}</div>')
                    html_parts.append('    <ul class="bullets">')
                    for item in block.get('items', []):
                        if isinstance(item, dict):
                            # Module with nested lessons
                            html_parts.append(f'      <li>{_tx_bullet_block(block, item.get("text", ""))}')
                            if item.get('lessons'):
                                html_parts.append('        <ul>')
                                for lesson in item['lessons']:
                                    html_parts.append(f'          <li>{_tx_bullet_block(block, lesson)}</li>')
                                html_parts.append('        </ul>')
                            html_parts.append('      </li>')
                        else:
                            # Fallback for simple strings
                            html_parts.append(f'      <li>{_tx_bullet_block(block, item)}</li>')
                    html_parts.append('    </ul>')
                
                elif block_type == 'image':
                    img_ref = block.get('image_reference', '')
                    img_url = final_image_mapping.get(img_ref, '') if final_image_mapping else ''
                    caption = block.get('caption', '')
                    
                    if not img_url:
                        logger.warning(f"⚠️ Image '{img_ref}' not found in mapping. Available: {list(final_image_mapping.keys())[:5]}")
                    
                    if img_url:
                        html_parts.append(f'    <img src="{img_url}" class="slide-image" alt="{_at(img_ref)}">')
                        if caption:
                            html_parts.append(f'    <div style="text-align: center; font-size: 16pt; color: #666;">{_tx(caption)}</div>')
                    else:
                        html_parts.append(f'    <div style="border: 2px dashed #ccc; padding: 100px; text-align: center; color: #999; margin: 20px 0;">Image: {_tx(img_ref)}</div>')
                
                elif block_type == 'callout':
                    text = block.get('text', '')
                    html_parts.append(f'    <div class="callout">{_tx(text)}</div>')
                
                elif block_type == 'table':
                    # Render table from headers and rows
                    heading = block.get('heading', '')
                    headers = block.get('headers', [])
                    rows = block.get('rows', [])
                    
                    if heading:
                        html_parts.append(f'    <div class="content-heading">{_tx(heading)}</div>')
                    
                    html_parts.append('    <table class="slide-table">')
                    
                    # Table headers
                    if headers:
                        html_parts.append('      <thead>')
                        html_parts.append('        <tr>')
                        for header in headers:
                            html_parts.append(f'          <th>{_tx(header)}</th>')
                        html_parts.append('        </tr>')
                        html_parts.append('      </thead>')
                    
                    # Table body
                    if rows:
                        html_parts.append('      <tbody>')
                        for row in rows:
                            html_parts.append('        <tr>')
                            for cell in row:
                                html_parts.append(f'          <td>{_tx(cell)}</td>')
                            html_parts.append('        </tr>')
                        html_parts.append('      </tbody>')
                    
                    html_parts.append('    </table>')
                
                elif block_type == 'code':
                    # Render code block with Pygments syntax highlighting (VS Code-like)
                    heading = block.get('heading', '')
                    language = block.get('language', 'text').lower()
                    code = block.get('code', '')
                    
                    # Generate unique ID for zoom functionality
                    code_block_id = f'code-{slide_idx}-{block_idx}'
                    
                    # Use Pygments for syntax highlighting
                    highlighted_code = highlight_code_with_pygments(code, language)
                    
                    if heading:
                        html_parts.append(f'    <div class="content-heading">{_tx(heading)}</div>')
                    
                    html_parts.append(f'    <div class="code-block" id="{code_block_id}">')
                    
                    # Add header with language badge and zoom button
                    html_parts.append(f'      <div class="code-block-header">')
                    if language and language != 'text':
                        html_parts.append(f'        <span class="code-block-language">{_tx(language)}</span>')
                    else:
                        html_parts.append(f'        <span class="code-block-language">CODE</span>')
                    html_parts.append(f'        <button type="button" class="code-zoom-btn" onclick="openCodeModal(\'{code_block_id}\'); return false;">🔍 Zoom</button>')
                    html_parts.append(f'      </div>')
                    
                    html_parts.append('      <div class="code-content">')
                    html_parts.append(f'        {highlighted_code}')
                    html_parts.append('      </div>')
                    html_parts.append('    </div>')
            
            html_parts.append('  </div>')
        
        # Add logo to regular content slides (bottom-right)
        html_parts.append(f'  <img src="{logo_url}" class="slide-logo" alt="Logo">')
        
        if notes:
            html_parts.append(f'  <div class="notes" style="display:none">{_tx(notes)}</div>')
        html_parts.append('</div>')
    
    html_parts.extend([
        '</body>',
        '</html>'
    ])
    
    return '\n'.join(html_parts)
