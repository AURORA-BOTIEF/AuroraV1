"""
Content Validator Lambda
========================
Validates generated lesson and lab content against the standard Aurora schemas.
Ensures proper heading hierarchy, required sections, and formatting rules.

Integration:
- Called by Step Functions after content generation
- Can trigger retry if validation fails
- Logs validation results for quality tracking
"""

import os
import re
import json
import boto3
import yaml
from typing import Dict, List, Any, Tuple, Optional
from dataclasses import dataclass
from enum import Enum

from markdown_repair import reparar_markdown
from measurable_evidence import (
    INVENTED_SECRET_RE,
    UNMEASURABLE_PHRASE_RE,
    hallazgos_validacion_no_medible,
)

# AWS Clients
s3_client = boto3.client('s3')

# Load validation rules from schema
SCHEMA_BUCKET = os.environ.get('SCHEMA_BUCKET', 'crewai-course-artifacts')
SCHEMA_PREFIX = os.environ.get('SCHEMA_PREFIX', 'schemas')


class ValidationSeverity(Enum):
    ERROR = "error"      # Must fix - reject content
    WARNING = "warning"  # Should fix - flag but accept
    INFO = "info"        # Informational - log only


@dataclass
class ValidationResult:
    """Single validation result."""
    rule: str
    severity: ValidationSeverity
    message: str
    line_number: Optional[int] = None
    suggestion: Optional[str] = None


@dataclass
class ContentValidationReport:
    """Complete validation report for a piece of content."""
    content_type: str  # "lesson" or "lab"
    content_key: str
    is_valid: bool
    errors: List[ValidationResult]
    warnings: List[ValidationResult]
    info: List[ValidationResult]
    
    def to_dict(self) -> dict:
        return {
            "content_type": self.content_type,
            "content_key": self.content_key,
            "is_valid": self.is_valid,
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "info_count": len(self.info),
            "errors": [{"rule": e.rule, "message": e.message, "line": e.line_number} for e in self.errors],
            "warnings": [{"rule": w.rule, "message": w.message, "line": w.line_number} for w in self.warnings],
            "info": [{"rule": i.rule, "message": i.message} for i in self.info]
        }


class ContentValidator:
    """Validates markdown content against Aurora schemas."""
    
    # Heading patterns
    H1_PATTERN = re.compile(r'^# (.+)$', re.MULTILINE)
    H2_PATTERN = re.compile(r'^## (.+)$', re.MULTILINE)
    H3_PATTERN = re.compile(r'^### (.+)$', re.MULTILINE)
    H4_PATTERN = re.compile(r'^#### (.+)$', re.MULTILINE)
    ALL_HEADINGS_PATTERN = re.compile(r'^(#{1,6}) (.+)$', re.MULTILINE)
    
    # Lesson patterns - supports English and Spanish
    LESSON_TITLE_PATTERN = re.compile(r'^# (Lesson|Lección) (\d+)\.(\d+): (.+)$', re.MULTILINE)
    
    # Lab patterns
    LAB_TITLE_PATTERN = re.compile(r'^# Lab (\d{2})-(\d{2})-(\d{2}): (.+)$', re.MULTILINE)
    # El formato de la casa usa los tres niveles (H2, H3 y H4) y varios nombres para
    # el paso: «Paso 1:», «Fase 1:», «Paso A1:», «PASO 1 —». Aceptar solo
    # `### Paso N:` marcaba 256 laboratorios que sí tienen procedimiento.
    LAB_STEP_PATTERN = re.compile(
        r'^(#{2,4})\s+(?:Step|Paso|Fase|Parte|Ejercicio|Actividad|Etapa)\s+'
        r'([A-Za-z]?[\d.\-]+)\s*[:.—–-]?\s*(.+)$',
        re.IGNORECASE | re.MULTILINE,
    )
    
    # Visual tag pattern
    VISUAL_TAG_PATTERN = re.compile(r'\[VISUAL: (\d{2})-(\d{2})-(\d{4}) - ([^\]]{10,100})\]')
    INVALID_VISUAL_PATTERNS = [
        (re.compile(r'\[(?!VISUAL\s*:)[Vv]isual\s*:'), "Lowercase 'visual' - must be uppercase VISUAL"),
        (re.compile(r'\[VISUAL:[^\s]'), "No space after colon in VISUAL tag"),
        (re.compile(r'\[VISUAL: \d+-\d+-\d+\]'), "Missing description in VISUAL tag"),
        (re.compile(r'\[VISUAL: [^\d]'), "VISUAL tag must start with ID (MM-LL-XXXX)"),
    ]
    
    # Fenced code: a `#` inside a fence is a comment, not a heading.
    FENCE_PATTERN = re.compile(r'^\s*```')

    # Code block pattern
    CODE_BLOCK_PATTERN = re.compile(r'```(\w*)\n', re.MULTILINE)
    CODE_BLOCK_NO_LANG = re.compile(r'```\s*\n[^`]+\n```', re.MULTILINE)
    
    # Table pattern
    TABLE_PATTERN = re.compile(r'\|.+\|.*\n\|[-:]+\|', re.MULTILINE)
    
    # Required lesson sections (English and Spanish variants)
    LESSON_REQUIRED_SECTIONS_EN = [
        "Learning Objectives",
        "Introduction",
        "Summary"
    ]
    
    LESSON_REQUIRED_SECTIONS_ES = [
        "Objetivos de Aprendizaje",
        "Introducción",
        "Resumen"
    ]
    
    # Combined for validation (will match either language)
    LESSON_REQUIRED_SECTIONS = [
        ("Learning Objectives", "Objetivos de Aprendizaje"),
        ("Introduction", "Introducción"),
        ("Summary", "Resumen")
    ]
    
    # Required lab sections (English and Spanish variants)
    LAB_REQUIRED_SECTIONS = [
        ("Metadata", "Metadatos"),
        ("Overview", "Descripción General"),
        ("Learning Objectives", "Objetivos de Aprendizaje"),
        ("Prerequisites", "Prerrequisitos", "Requisitos previos"),
        ("Lab Environment", "Entorno de Laboratorio", "Entorno del Laboratorio"),
        ("Step-by-Step Instructions", "Instrucciones Paso a Paso", "Procedimiento paso a paso"),
        ("Validation & Testing", "Validación y Pruebas"),
        ("Troubleshooting", "Solución de Problemas"),
        ("Cleanup", "Limpieza"),
        ("Summary", "Resumen")
    ]
    
    # Bloom verbs for validation (English and Spanish)
    BLOOM_VERBS = {
        'remember': ['define', 'list', 'identify', 'name', 'recall', 'recognize', 'state', 'describe',
                     'definir', 'listar', 'identificar', 'nombrar', 'recordar', 'reconocer', 'describir'],
        'understand': ['describe', 'explain', 'summarize', 'interpret', 'classify', 'discuss', 'paraphrase',
                       'describir', 'explicar', 'resumir', 'interpretar', 'clasificar', 'discutir'],
        'apply': ['implement', 'execute', 'use', 'demonstrate', 'solve', 'apply', 'practice', 'operate',
                  'implementar', 'ejecutar', 'usar', 'demostrar', 'resolver', 'aplicar', 'practicar', 'operar'],
        'analyze': ['compare', 'differentiate', 'examine', 'investigate', 'distinguish', 'analyze', 'organize',
                    'comparar', 'diferenciar', 'examinar', 'investigar', 'distinguir', 'analizar', 'organizar'],
        'evaluate': ['assess', 'critique', 'judge', 'justify', 'recommend', 'evaluate', 'defend', 'argue',
                     'evaluar', 'criticar', 'juzgar', 'justificar', 'recomendar', 'defender', 'argumentar'],
        'create': ['design', 'develop', 'construct', 'produce', 'compose', 'create', 'build', 'generate',
                   'diseñar', 'desarrollar', 'construir', 'producir', 'componer', 'crear', 'generar']
    }
    
    # --- Reglas alineadas al informe de mejoras THOR ---
    VAGUE_VERSION_PATTERN = re.compile(
        r'(?i)\b(latest|\u00faltima|ultima|current|actual|versi\u00f3n actual|reciente|v?\d+\.x|>=|m\u00e1s reciente)\b'
    )
    UNMEASURABLE_PATTERN = UNMEASURABLE_PHRASE_RE
    INVENTED_SECRET_PATTERN = INVENTED_SECRET_RE
    AI_LIMITATION_PATTERN = re.compile(
        r'(?i)(inexistente|contradictor|prompt\s*injection|inyecci\u00f3n de (prompt|instrucciones)|'
        r'instrucciones incrustadas|sin evidencia|informaci\u00f3n falsa)'
    )
    PLACEHOLDER_PATTERN = re.compile(r'\[[A-Z\u00c1\u00c9\u00cd\u00d3\u00da\u00d10-9 _/\-]{3,}\]|<[a-z_]{3,}>')

    def __init__(self):
        self.results: List[ValidationResult] = []
    
    def _add_result(self, rule: str, severity: ValidationSeverity, message: str, 
                   line_number: int = None, suggestion: str = None):
        """Add a validation result."""
        self.results.append(ValidationResult(
            rule=rule,
            severity=severity,
            message=message,
            line_number=line_number,
            suggestion=suggestion
        ))
    
    def _find_line_number(self, content: str, pattern: str) -> Optional[int]:
        """Find the line number of a pattern in content."""
        lines = content.split('\n')
        for i, line in enumerate(lines, 1):
            if pattern in line:
                return i
        return None
    
    def _strip_fenced_code(self, content: str) -> str:
        """Devuelve el contenido sin los bloques cercados, conservando las líneas.

        Un `# comentario` dentro de un bloque de bash no es un título de Markdown,
        pero el análisis de encabezados contaba cada uno como H1: 620 de 1.294
        laboratorios reales tenían alguno, y en 602 el único H1 real era el título.
        Se vacía el contenido de la cerca, no las líneas, para no desplazar los
        números de línea de los avisos.
        """
        lineas = []
        dentro = False
        for linea in content.split('\n'):
            if self.FENCE_PATTERN.match(linea):
                dentro = not dentro
                lineas.append('')
                continue
            lineas.append('' if dentro else linea)
        return '\n'.join(lineas)

    def _get_all_headings(self, content: str) -> List[Tuple[int, int, str]]:
        """Get all headings with their level and line number."""
        headings = []
        lines = content.split('\n')
        for i, line in enumerate(lines, 1):
            match = self.ALL_HEADINGS_PATTERN.match(line)
            if match:
                level = len(match.group(1))
                title = match.group(2)
                headings.append((i, level, title))
        return headings
    
    def validate_heading_hierarchy(self, content: str) -> None:
        """Validate that heading levels don't skip."""
        headings = self._get_all_headings(content)
        
        if not headings:
            self._add_result(
                "heading_hierarchy",
                ValidationSeverity.ERROR,
                "No headings found in content"
            )
            return
        
        prev_level = 0
        for line_num, level, title in headings:
            if level > prev_level + 1 and prev_level > 0:
                # Saltarse un nivel es estilo, no rotura: el formato de la casa pone
                # los pasos en H2-H4 bajo el título y eso produce H1 → H3 legítimos.
                self._add_result(
                    "heading_hierarchy",
                    ValidationSeverity.WARNING,
                    f"Heading level skipped: H{prev_level} → H{level} ('{title}')",
                    line_number=line_num,
                    suggestion=f"Add intermediate H{prev_level + 1} heading before this"
                )
            prev_level = level
    
    def validate_single_h1(self, content: str, expected_pattern: re.Pattern) -> None:
        """Validate exactly one H1 heading exists."""
        h1_matches = self.H1_PATTERN.findall(content)
        
        if len(h1_matches) == 0:
            self._add_result(
                "single_h1",
                ValidationSeverity.ERROR,
                "No H1 heading found"
            )
        elif len(h1_matches) > 1:
            self._add_result(
                "single_h1",
                ValidationSeverity.ERROR,
                f"Multiple H1 headings found ({len(h1_matches)}). Only one is allowed."
            )
        else:
            # Check format
            if not expected_pattern.search(content):
                self._add_result(
                    "h1_format",
                    ValidationSeverity.WARNING,
                    f"H1 heading format doesn't match expected pattern"
                )
    
    def validate_required_sections(self, content: str, required_sections) -> None:
        """Validate all required H2 sections exist.
        
        Args:
            content: The markdown content to validate
            required_sections: Can be a list of strings or list of tuples (en, es)
        """
        h2_sections = [title.strip() for _, level, title in self._get_all_headings(content) if level == 2]
        h2_sections_lower = [h2.lower() for h2 in h2_sections]
        
        for section in required_sections:
            # Handle both tuple format (en, es) and string format
            if isinstance(section, tuple):
                section_variants = section  # (English, Spanish)
            else:
                section_variants = (section,)  # Single language
            
            # Check if any variant is found
            found = False
            for variant in section_variants:
                for h2 in h2_sections:
                    if variant.lower() in h2.lower() or h2.lower() in variant.lower():
                        found = True
                        break
                if found:
                    break
            
            if not found:
                section_name = section_variants[0] if isinstance(section, tuple) else section
                alt_name = f" / {section_variants[1]}" if isinstance(section, tuple) and len(section_variants) > 1 else ""
                # Medición 21/10/2026: 503 de 1.294 laboratorios (38,9 %) no tienen
                # alguna de las diez secciones, casi siempre porque el curso las
                # titula de otra forma («Pasos del laboratorio», «Validación del
                # laboratorio»). Es una guía de formato, no una rotura: aviso.
                self._add_result(
                    "required_section",
                    ValidationSeverity.WARNING,
                    f"Required section missing: '{section_name}'{alt_name}",
                    suggestion=f"Add '## {section_name}' section (or equivalent in course language)"
                )
    
    def validate_visual_tags(self, content: str) -> None:
        """Validate VISUAL tag format."""
        # Check for valid visual tags
        valid_tags = self.VISUAL_TAG_PATTERN.findall(content)
        
        # Check for invalid patterns
        for pattern, message in self.INVALID_VISUAL_PATTERNS:
            matches = pattern.findall(content)
            for match in matches:
                line_num = self._find_line_number(content, match if isinstance(match, str) else match[0])
                self._add_result(
                    "visual_tag_format",
                    ValidationSeverity.WARNING,
                    message,
                    line_number=line_num,
                    suggestion="Use format: [VISUAL: MM-LL-XXXX - description]"
                )
        
        if valid_tags:
            self._add_result(
                "visual_tags",
                ValidationSeverity.INFO,
                f"Found {len(valid_tags)} valid VISUAL tags"
            )
    
    def validate_code_blocks(self, content: str) -> None:
        """Validate code blocks have language specification.

        Sólo cuentan las vallas de **apertura**. Antes se contaban también las de
        cierre (no llevan lenguaje por definición), lo que inflaba el recuento: un
        bloque sin lenguaje se informaba como dos. En 120 laboratorios reales el
        mensaje decía 59-81 bloques cuando el número real era la mitad.
        """
        sin_lenguaje = 0
        dentro = False
        for linea in content.splitlines():
            despojada = linea.lstrip()
            if not despojada.startswith("```"):
                continue
            if dentro:
                dentro = False
                continue
            dentro = True
            if not despojada[3:].strip():
                sin_lenguaje += 1

        if sin_lenguaje:
            self._add_result(
                "code_block_language",
                ValidationSeverity.WARNING,
                f"Found {sin_lenguaje} code block(s) without language specification",
                suggestion="Add language after ``` (e.g., ```python, ```bash)"
            )
    
    def validate_tables(self, content: str) -> None:
        """Validate tables use native Markdown."""
        tables = self.TABLE_PATTERN.findall(content)
        if tables:
            self._add_result(
                "tables",
                ValidationSeverity.INFO,
                f"Found {len(tables)} properly formatted Markdown table(s)"
            )
    
    def validate_learning_objectives(self, content: str) -> None:
        """Validate learning objectives use Bloom verbs."""
        # Find Learning Objectives section
        obj_match = re.search(r'## Learning Objectives\s*\n(.*?)(?=\n## |\Z)', content, re.DOTALL)
        
        if not obj_match:
            return
        
        obj_content = obj_match.group(1)
        objectives = re.findall(r'^[-*\[\] ]+(.+)$', obj_content, re.MULTILINE)
        
        all_verbs = []
        for verbs in self.BLOOM_VERBS.values():
            all_verbs.extend(verbs)
        
        objectives_with_bloom_verbs = 0
        for obj in objectives:
            first_word = obj.split()[0].lower().rstrip(',.:')
            if first_word in all_verbs:
                objectives_with_bloom_verbs += 1
        
        if objectives and objectives_with_bloom_verbs < len(objectives) / 2:
            self._add_result(
                "bloom_verbs",
                ValidationSeverity.WARNING,
                f"Only {objectives_with_bloom_verbs}/{len(objectives)} objectives start with Bloom taxonomy verbs",
                suggestion="Start objectives with verbs like: Define, Explain, Implement, Compare, Evaluate, Design"
            )
    
    def validate_word_count(self, content: str, min_words: int = 500, max_words: int = 6000) -> None:
        """Validate word count is within range."""
        words = len(content.split())
        
        if words < min_words:
            self._add_result(
                "word_count",
                ValidationSeverity.WARNING,
                f"Content has {words} words, which is below minimum ({min_words})"
            )
        elif words > max_words:
            self._add_result(
                "word_count",
                ValidationSeverity.WARNING,
                f"Content has {words} words, which exceeds maximum ({max_words})"
            )
        else:
            self._add_result(
                "word_count",
                ValidationSeverity.INFO,
                f"Word count: {words} (within acceptable range)"
            )
    
    def validate_lab_steps(self, content: str) -> None:
        """Validate lab step structure."""
        steps = self.LAB_STEP_PATTERN.findall(content)
        
        if not steps:
            self._add_result(
                "lab_steps",
                ValidationSeverity.ERROR,
                "No steps found in Step-by-Step Instructions section",
                suggestion="Add steps using: ### Step N: [Title]"
            )
            return
        
        self._add_result(
            "lab_steps",
            ValidationSeverity.INFO,
            f"Found {len(steps)} step(s)"
        )
        
        # Check each step for required elements
        step_sections = re.split(r'### (?:Step|Paso) \d+[:.]', content)

        # Las guías se generan en el idioma del curso: exigir las etiquetas en inglés
        # marcaba como defectuosas todas las guías en español. Y la etiqueta aparece
        # con los dos estilos reales del corpus: `**Objetivo:**` y `**Objetivo**:`.
        # Medido sobre 120 laboratorios (22/10/2026): 1.459 de 1.657 avisos eran este
        # falso positivo antes de aceptar ambos idiomas y ambos estilos.
        required_in_step = [
            ("Objective", ("Objective", "Objetivo")),
            ("Instructions", ("Instructions", "Instrucciones")),
            ("Verification", ("Verification", "Verificación", "Verificacion")),
        ]

        for i, section in enumerate(step_sections[1:], 1):  # Skip content before first step
            for etiqueta, variantes in required_in_step:
                patron = "|".join(re.escape(v) for v in variantes)
                if not re.search(rf"\*\*\s*(?:{patron})\s*:?\s*\*\*", section, re.IGNORECASE):
                    self._add_result(
                        "step_structure",
                        ValidationSeverity.WARNING,
                        f"Step {i} missing '{etiqueta}' section"
                    )
    
    def validate_troubleshooting(self, content: str, min_issues: int = 2) -> None:
        """Validate troubleshooting section has enough issues."""
        # Find troubleshooting section
        trouble_match = re.search(r'## Troubleshooting\s*\n(.*?)(?=\n## |\Z)', content, re.DOTALL)
        
        if not trouble_match:
            return
        
        trouble_content = trouble_match.group(1)
        issues = re.findall(r'### Issue \d+:|### Issue:', trouble_content)
        
        if len(issues) < min_issues:
            self._add_result(
                "troubleshooting",
                ValidationSeverity.WARNING,
                f"Found {len(issues)} troubleshooting issue(s), minimum is {min_issues}",
                suggestion="Add more common issues and their solutions"
            )
    
    def validate_lesson(self, content: str) -> ContentValidationReport:
        """Validate lesson content against schema."""
        self.results = []

        cuerpo = self._strip_fenced_code(content)

        # Validate heading hierarchy
        self.validate_heading_hierarchy(cuerpo)
        
        # Validate single H1 with correct format
        self.validate_single_h1(cuerpo, self.LESSON_TITLE_PATTERN)
        
        # Validate required sections
        self.validate_required_sections(cuerpo, self.LESSON_REQUIRED_SECTIONS)
        
        # Validate visual tags
        self.validate_visual_tags(content)
        
        # Validate code blocks
        self.validate_code_blocks(content)
        
        # Validate tables
        self.validate_tables(content)
        
        # Validate learning objectives
        self.validate_learning_objectives(content)
        
        # Validate word count
        self.validate_word_count(content, min_words=800, max_words=6000)
        
        # Build report
        errors = [r for r in self.results if r.severity == ValidationSeverity.ERROR]
        warnings = [r for r in self.results if r.severity == ValidationSeverity.WARNING]
        info = [r for r in self.results if r.severity == ValidationSeverity.INFO]
        
        return ContentValidationReport(
            content_type="lesson",
            content_key="",
            is_valid=len(errors) == 0,
            errors=errors,
            warnings=warnings,
            info=info
        )
    
    def validate_vague_versions(self, content: str) -> None:
        """Mejora THOR: versiones exactas. Detecta versiones vagas ('latest', '1.x', '>=')."""
        for match in self.VAGUE_VERSION_PATTERN.finditer(content):
            # Ignorar comparaciones de código fuera de tablas de requisitos
            line_start = content.rfind('\n', 0, match.start()) + 1
            line = content[line_start:content.find('\n', match.start()) if content.find('\n', match.start()) != -1 else len(content)]
            if '|' not in line and 'version' not in line.lower() and 'versi\u00f3n' not in line.lower():
                continue
            self._add_result(
                "vague_version",
                ValidationSeverity.WARNING,
                f"Versi\u00f3n no exacta detectada: '{match.group(0)}'",
                line_number=self._find_line_number(content, match.group(0)),
                suggestion="Registrar versi\u00f3n exacta (edici\u00f3n, arquitectura) o dejarla como [VERSI\u00d3N POR VALIDAR]."
            )

    def validate_evidence_quality(self, content: str) -> None:
        """Mejora THOR: validaci\u00f3n medible y evidencia suficiente."""
        for mensaje in hallazgos_validacion_no_medible(content):
            sugerencia = (
                "Definir criterios medibles y evidencia verificable (comando, salida, captura)."
            )
            if "Salida esperada determinista" in mensaje:
                sugerencia = (
                    "En pasos con IA, describa elementos requeridos (lista), no el texto literal del modelo."
                )
            elif mensaje.startswith("Credencial"):
                sugerencia = (
                    "Usar [POR CONFIRMAR] o un valor declarado en el manual; no inventar secretos."
                )
            self._add_result(
                "unmeasurable_validation",
                ValidationSeverity.WARNING,
                mensaje,
                suggestion=sugerencia,
            )
        if "validaci" not in content.lower() and "testing" not in content.lower():
            return
        has_evidence = re.search(r'(?i)(evidencia|expected (output|result)|resultado esperado|salida esperada)', content)
        if not has_evidence:
            self._add_result(
                "missing_evidence",
                ValidationSeverity.WARNING,
                "La validaci\u00f3n no declara evidencia ni resultado esperado.",
                suggestion="Indicar comando, archivo, salida o captura que comprueba el resultado."
            )

    def validate_ai_limitations(self, content: str) -> None:
        """Mejora THOR: evaluar limitaciones de IA (info inexistente, contradictoria, prompt injection)."""
        if self.AI_LIMITATION_PATTERN.search(content):
            return
        self._add_result(
            "missing_ai_limitations",
            ValidationSeverity.INFO,
            "No se detectan pruebas frente a limitaciones de IA (informaci\u00f3n inexistente/contradictoria, falta de evidencia o instrucciones incrustadas).",
            suggestion="Incluir al menos un caso que eval\u00fae incertidumbre, contradicci\u00f3n o instrucciones incrustadas en documentos."
        )

    AI_LAB_PATTERN = re.compile(
        r"(?i)\b(copilot|chatgpt|gemini|asistente de ia|ai assistant)\b"
    )
    AI_EXACT_OUTPUT_PATTERN = re.compile(
        r"(?i)\b(?:respuesta|salida|resultado|output|response|answer)\b[^.\n]{0,70}?"
        r"\b(?:exact\w*|id[\u00e9e]ntic\w*|literal\w*|verbatim|palabra por palabra|word for word)"
    )
    AI_EXACT_NEGATION = re.compile(r"(?i)\b(?:no|nunca|never|not|var[\u00edi]a\w*|vary)\b")

    def validate_ai_output_criteria(self, content: str) -> None:
        """Informe de calidad 15/10: la salida de un asistente de IA se valida con
        criterios, no pidiendo una respuesta exacta (la del modelo cambia cada vez)."""
        if not self.AI_LAB_PATTERN.search(content):
            return
        sin_codigo = re.sub(r"```.*?```", " ", content, flags=re.S)
        for match in self.AI_EXACT_OUTPUT_PATTERN.finditer(sin_codigo):
            inicio = max(sin_codigo.rfind(".", 0, match.start()), sin_codigo.rfind("\n", 0, match.start())) + 1
            if self.AI_EXACT_NEGATION.search(sin_codigo[inicio:match.end()]):
                continue
            self._add_result(
                "ai_exact_output",
                ValidationSeverity.WARNING,
                f"Se exige una salida exacta a un asistente de IA: '{match.group(0)}'",
                line_number=self._find_line_number(content, match.group(0)),
                suggestion=(
                    "Validar con criterios: qu\u00e9 debe contener y qu\u00e9 no, y c\u00f3mo "
                    "comprobarlo; marcar los ejemplos como orientativos."
                ),
            )

    def validate_placeholders(self, content: str) -> None:
        """Mejora THOR: los datos no confirmados deben quedar como marcadores visibles."""
        found = self.PLACEHOLDER_PATTERN.findall(content)
        if found:
            unique = sorted(set(found))
            self._add_result(
                "unresolved_placeholders",
                ValidationSeverity.INFO,
                f"Marcadores pendientes de confirmar: {', '.join(unique[:10])}",
                suggestion="Confirmar los datos y reemplazar los marcadores antes de liberar el material."
            )

    def validate_duration_consistency(self, content: str) -> None:
        """Mejora THOR: la duraci\u00f3n debe ser realista respecto al contenido."""
        duration_match = re.search(r'(?i)duraci[oó]n[^\d]{0,15}(\d{1,3})\s*(min|minutos|minutes)', content)
        if not duration_match:
            return
        duration = int(duration_match.group(1))
        word_count = len(re.findall(r"\w+", content))
        # ~40-60 palabras por minuto de pr\u00e1ctica guiada; margen amplio
        min_words = max(120, int(duration * 20))
        max_words = max(600, int(duration * 160) + 600)
        if word_count < min_words:
            self._add_result(
                "duration_mismatch",
                ValidationSeverity.INFO,
                f"Duraci\u00f3n declarada ({duration} min) posiblemente sobreestimada para {word_count} palabras.",
                suggestion="Ajustar la duraci\u00f3n al tiempo real del temario o ampliar el contenido."
            )
        elif word_count > max_words:
            self._add_result(
                "duration_mismatch",
                ValidationSeverity.INFO,
                f"Duraci\u00f3n declarada ({duration} min) posiblemente subestimada para {word_count} palabras.",
                suggestion="Ajustar la duraci\u00f3n al tiempo real del temario."
            )

    def validate_lab(self, content: str) -> ContentValidationReport:
        """Validate lab guide content against schema."""
        self.results = []

        # Los encabezados se analizan sobre el texto sin bloques cercados: un `#`
        # de un comando no es un título.
        cuerpo = self._strip_fenced_code(content)

        # Validate heading hierarchy
        self.validate_heading_hierarchy(cuerpo)
        
        # Validate single H1 with correct format
        self.validate_single_h1(cuerpo, self.LAB_TITLE_PATTERN)
        
        # Validate required sections
        self.validate_required_sections(cuerpo, self.LAB_REQUIRED_SECTIONS)
        
        # Validate code blocks
        self.validate_code_blocks(content)
        
        # Validate tables
        self.validate_tables(content)
        
        # Validate learning objectives
        self.validate_learning_objectives(content)
        
        # Validate lab steps
        self.validate_lab_steps(cuerpo)
        
        # Validate troubleshooting
        self.validate_troubleshooting(content, min_issues=2)
        
        # Validate word count (labs tend to be longer)
        self.validate_word_count(content, min_words=1000, max_words=10000)

        # Mejoras THOR: versiones exactas, evidencia medible, limitaciones IA,
        # marcadores pendientes y consistencia de duraci\u00f3n.
        self.validate_vague_versions(content)
        self.validate_evidence_quality(content)
        self.validate_ai_limitations(content)
        self.validate_ai_output_criteria(content)
        self.validate_placeholders(content)
        self.validate_duration_consistency(content)
        
        # Build report
        errors = [r for r in self.results if r.severity == ValidationSeverity.ERROR]
        warnings = [r for r in self.results if r.severity == ValidationSeverity.WARNING]
        info = [r for r in self.results if r.severity == ValidationSeverity.INFO]
        
        return ContentValidationReport(
            content_type="lab",
            content_key="",
            is_valid=len(errors) == 0,
            errors=errors,
            warnings=warnings,
            info=info
        )


def load_content_from_s3(bucket: str, key: str) -> str:
    """Load markdown content from S3."""
    response = s3_client.get_object(Bucket=bucket, Key=key)
    return response['Body'].read().decode('utf-8')


def save_validation_report(bucket: str, project_folder: str, report: ContentValidationReport, content_key: str) -> str:
    """Save validation report to S3."""
    report_dict = report.to_dict()
    report_dict['content_key'] = content_key
    
    # Generate report key
    content_filename = content_key.split('/')[-1].replace('.md', '')
    report_key = f"{project_folder}/validation/{content_filename}-validation.json"
    
    s3_client.put_object(
        Bucket=bucket,
        Key=report_key,
        Body=json.dumps(report_dict, indent=2),
        ContentType='application/json'
    )
    
    return report_key


def lambda_handler(event, context):
    """
    AWS Lambda handler for content validation.
    
    Input event:
    {
        "course_bucket": "bucket-name",
        "project_folder": "project-name",
        "content_keys": ["path/to/lesson.md", "path/to/lab.md"],
        "content_type": "lesson" | "lab" | "auto",  // auto-detect if not specified
        "fail_on_error": true  // Whether to return error status if validation fails
    }
    
    Output:
    {
        "statusCode": 200 | 400,
        "validation_results": [...],
        "all_valid": true | false,
        "total_errors": N,
        "total_warnings": N
    }
    """
    
    print("=" * 70)
    print("📋 CONTENT VALIDATOR")
    print("=" * 70)
    print(f"Event: {json.dumps(event, indent=2)}")
    
    try:
        # Extract parameters
        course_bucket = event.get('course_bucket', 'crewai-course-artifacts')
        project_folder = event.get('project_folder')
        content_keys = event.get('content_keys', [])
        content_type = event.get('content_type', 'auto')
        fail_on_error = event.get('fail_on_error', True)
        
        if not content_keys:
            # Auto-discover content if no keys provided
            print("No content_keys provided, checking for lesson_keys or lab_keys...")
            content_keys = event.get('lesson_keys', []) or event.get('lab_keys', [])
            
            # Handle structured lesson_keys (list of dicts with s3_key)
            if content_keys and isinstance(content_keys[0], dict):
                content_keys = [k.get('s3_key') for k in content_keys if k.get('s3_key')]
        
        if not content_keys:
            return {
                'statusCode': 400,
                'error': 'No content_keys provided for validation'
            }
        
        validator = ContentValidator()
        validation_results = []
        total_errors = 0
        total_warnings = 0
        
        for key in content_keys:
            print(f"\n📄 Validating: {key}")
            
            try:
                content = load_content_from_s3(course_bucket, key)
                try:
                    reparado = reparar_markdown(content)
                except Exception as repair_exc:
                    print(f"  ⚠️ Markdown repair skipped: {repair_exc}")
                    reparado = content
                if reparado != content:
                    try:
                        s3_client.put_object(
                            Bucket=course_bucket,
                            Key=key,
                            Body=reparado.encode("utf-8"),
                            ContentType="text/markdown",
                        )
                        print(f"  ✏️  Repaired fences or VISUAL markers in {key}")
                    except Exception as escritura:
                        print(f"  ⚠️ Could not write the repair back to {key}: {escritura}")
                    content = reparado
                
                # Auto-detect content type
                detected_type = content_type
                if content_type == 'auto':
                    if '/lessons/' in key or key.endswith('-lesson.md'):
                        detected_type = 'lesson'
                    elif '/labguide/' in key or 'lab-' in key.lower():
                        detected_type = 'lab'
                    else:
                        # Default to lesson
                        detected_type = 'lesson'
                
                print(f"  Type: {detected_type}")
                
                # Validate
                if detected_type == 'lesson':
                    report = validator.validate_lesson(content)
                else:
                    report = validator.validate_lab(content)
                
                report.content_key = key
                
                # Log results
                print(f"  ✓ Valid: {report.is_valid}")
                print(f"  ❌ Errors: {len(report.errors)}")
                print(f"  ⚠️  Warnings: {len(report.warnings)}")
                
                for error in report.errors:
                    print(f"    ❌ {error.rule}: {error.message}")
                
                for warning in report.warnings[:3]:  # Limit warning output
                    print(f"    ⚠️  {warning.rule}: {warning.message}")
                
                # Save report
                if project_folder:
                    report_key = save_validation_report(course_bucket, project_folder, report, key)
                    print(f"  📝 Report saved: {report_key}")
                
                validation_results.append(report.to_dict())
                total_errors += len(report.errors)
                total_warnings += len(report.warnings)
                
            except Exception as e:
                print(f"  ❌ Error validating {key}: {e}")
                validation_results.append({
                    "content_key": key,
                    "is_valid": False,
                    "errors": [{"rule": "load_error", "message": str(e)}],
                    "warnings": [],
                    "info": []
                })
                total_errors += 1
        
        all_valid = total_errors == 0
        invalid_lab_ids = []
        for item in validation_results:
            if item.get("is_valid"):
                continue
            clave = str(item.get("content_key") or "")
            hallado = re.search(r"lab-(\d{2}-\d{2}-\d{2})", clave)
            if hallado and hallado.group(1) not in invalid_lab_ids:
                invalid_lab_ids.append(hallado.group(1))
        
        print(f"\n{'=' * 70}")
        print(f"📊 VALIDATION SUMMARY")
        print(f"  Files validated: {len(content_keys)}")
        print(f"  All valid: {all_valid}")
        print(f"  Total errors: {total_errors}")
        print(f"  Total warnings: {total_warnings}")
        print(f"{'=' * 70}")
        
        response = {
            'statusCode': 200 if (all_valid or not fail_on_error) else 400,
            'validation_results': validation_results,
            'all_valid': all_valid,
            'is_valid': all_valid,
            'invalid_lab_ids': invalid_lab_ids,
            'total_errors': total_errors,
            'total_warnings': total_warnings,
            'files_validated': len(content_keys)
        }
        
        return response
        
    except Exception as e:
        print(f"❌ Error in validation: {e}")
        import traceback
        traceback.print_exc()
        
        return {
            'statusCode': 500,
            'error': str(e),
            'errorType': type(e).__name__,
            'all_valid': False,
            'invalid_lab_ids': [],
        }


# For local testing
if __name__ == "__main__":
    # Test with sample content
    sample_lesson = """
# Lesson 1.1: Introduction to Python

## Learning Objectives

By the end of this lesson, you will be able to:

- Define what Python is and its main use cases
- Explain the difference between Python 2 and Python 3
- Implement a simple Python program

## Introduction

Python is a high-level programming language known for its simplicity and readability.

It was created by Guido van Rossum and first released in 1991.

## Getting Started with Python

### Concept Overview

Python is an interpreted language, which means code is executed line by line.

### Technical Details

Python uses indentation to define code blocks instead of braces.

```python
def hello():
    print("Hello, World!")
```

### Practical Application

Here's a simple example:

```python
name = input("What is your name? ")
print(f"Hello, {name}!")
```

[VISUAL: 01-01-0001 - Diagram showing Python interpreter execution flow]

## Summary

### Key Takeaways

- Python is beginner-friendly
- It uses indentation for code blocks
- It's widely used in data science and web development

## Review Questions

1. What is Python?
2. Who created Python?
"""
    
    validator = ContentValidator()
    report = validator.validate_lesson(sample_lesson)
    
    print(f"\nValidation Report:")
    print(f"Valid: {report.is_valid}")
    print(f"Errors: {len(report.errors)}")
    print(f"Warnings: {len(report.warnings)}")
    
    for error in report.errors:
        print(f"  ❌ {error.rule}: {error.message}")
    
    for warning in report.warnings:
        print(f"  ⚠️  {warning.rule}: {warning.message}")
