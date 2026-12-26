"""Key terms of the outline: which ones each lesson defines, and how the glossary reads them.

Decision of 26/12/2026 («Define the terms»): every theory or demo lesson defines
the outline's key terms on purpose, one sentence each, under «## Términos clave»
(«## Key terms»). The book's glossary uses those sentences. An outline title
enters the glossary only when a sentence has that title as its subject and says
what it is («La contenerización es…»).

Two identical copies: ``lambda/`` (book_builder) and ``lambda/strands_content_gen/``
(each Lambda package only sees its own folder). ``LESSON_KEY_TERMS=0`` turns the
lesson section and its use in the glossary off. Standard library only.
"""

import os
import re


# A sentence of the outline that forbids something does not name a course term.
_PROHIBICION_TEMARIO_RE = re.compile(
    r"(?i)^\s*(?:no\s+(?:usar|utilizar|se\s+debe|incluir|mencionar|recomendar)|"
    r"evitar|prohibido|do\s+not|don'?t|never|avoid)\b"
)
_TOKEN_NOMBRE_RE = re.compile(r"[A-ZÁÉÍÓÚÑ][\wÁÉÍÓÚÑáéíóúñü+#\-]*|[A-Z0-9][A-Z0-9+#\-]*|\d+")
# Capitalised words that only start a sentence or a title.
_INICIOS_DE_FRASE = {
    "como", "cuando", "que", "por", "para", "principios", "casos", "introduccion", "practica",
    "modulo", "demostracion", "presentacion", "al", "el", "la", "los", "las", "un", "una",
    "este", "esta", "estos", "estas", "en", "con", "de", "del", "mejores", "uso", "usos",
    "how", "when", "what", "why", "the", "a", "an", "introduction", "practice", "module",
    "demo", "lab", "using", "use", "best", "in", "with", "of", "for",
}
_MOD_LOWER = r"(?:de\s+(?!(?:los|las|una|unos|unas|sus)\b)[a-záéíóúñ]{3,}|[a-záéíóúñ]{3,}(?:os|as))"
_MOD_ANY = r"(?:" + _MOD_LOWER + r"|[A-ZÁÉÍÓÚÑ][\wáéíóúñ]+(?:\s+[A-ZÁÉÍÓÚÑ][\wáéíóúñ]+)?)"
# «los agentes gratuitos, de plantilla y Premium», «de agentes personalizados»
_COORDINACION_RE = re.compile(
    r"\b(?:los|las|unos|unas|de|sus)\s+([a-záéíóúñ]{4,}s)\s+("
    + _MOD_ANY + r"(?:\s*,\s*" + _MOD_ANY + r")*(?:\s+y\s+" + _MOD_ANY + r")?)"
)


def _norm_glosario(texto: str) -> str:
    import unicodedata
    base = unicodedata.normalize("NFD", str(texto or ""))
    base = "".join(c for c in base if unicodedata.category(c) != "Mn").lower()
    return re.sub(r"[^a-z0-9+#]+", " ", base).strip()


def _textos_del_temario(temario: dict) -> list:
    """Titles, topics, lab titles and descriptions, description and outcomes."""
    textos = []
    for modulo in temario.get("modules") or ():
        if not isinstance(modulo, dict):
            continue
        for leccion in modulo.get("lessons") or ():
            if isinstance(leccion, dict):
                textos.append(leccion.get("title") or "")
                for topico in leccion.get("topics") or ():
                    textos.append(topico.get("title") if isinstance(topico, dict) else str(topico))
                    for sub in (topico.get("subtopics") or ()) if isinstance(topico, dict) else ():
                        textos.append(sub.get("title") if isinstance(sub, dict) else str(sub))
            else:
                textos.append(str(leccion))
        for actividad in modulo.get("lab_activities") or ():
            if isinstance(actividad, dict):
                textos.append(actividad.get("title") or "")
                textos.append(actividad.get("description") or "")
    textos.append(temario.get("description") or "")
    resultados = temario.get("learning_outcomes") or ()
    textos.extend(resultados if isinstance(resultados, (list, tuple)) else [str(resultados)])
    return [str(t) for t in textos if t]


def _frases_del_temario(texto: str) -> list:
    """Sentences of an outline text, without URLs, numbering or prohibitions."""
    texto = re.sub(r"https?://\S+", " ", texto or "")
    frases = []
    for frase in re.split(r"(?<=[.!?:;])\s+|\s*\n\s*", texto):
        frase = re.sub(r"^\s*(?:\d+(?:[.\-]\d+)*\.?|[-*•])\s+", "", frase).strip()
        if frase and not _PROHIBICION_TEMARIO_RE.search(frase):
            frases.append(frase)
    return frases


def _terminos_del_temario(temario: dict) -> list:
    """Names the outline uses: products, features and named kinds of things.

    Capitalised runs («Agent Builder», «Prompt Coach», «Microsoft 365 Copilot Chat»)
    and the items of a coordinated noun phrase («los agentes gratuitos, de
    plantilla y Premium» → «agentes gratuitos», «agentes de plantilla», «Premium»).
    Sentences that forbid something are skipped («No usar Power Automate»).
    """
    vistos: dict = {}

    def agregar(termino: str) -> None:
        termino = " ".join(termino.split()).strip(" ,.;:")
        clave = _norm_glosario(termino)
        if len(clave) >= 3 and clave not in vistos:
            vistos[clave] = termino

    for texto in _textos_del_temario(temario):
        for frase in _frases_del_temario(texto):
            # Capitalised runs; the first word of a sentence is not a name by itself.
            tokens = [(m.group(0), m.start(), m.end()) for m in re.finditer(r"\S+", frase)]
            corrida: list = []

            def cerrar():
                if not corrida:
                    return
                palabras = [p for p, _ in corrida]
                if corrida[0][1] == 0 and _norm_glosario(palabras[0]) in _INICIOS_DE_FRASE:
                    palabras = palabras[1:]
                elif corrida[0][1] == 0 and len(palabras) == 1:
                    palabras = []
                while palabras and _norm_glosario(palabras[0]) in _INICIOS_DE_FRASE:
                    palabras = palabras[1:]
                if palabras and not (len(palabras) == 1 and palabras[0].isdigit()):
                    agregar(" ".join(palabras))
                corrida.clear()

            for indice, (palabra, _, _) in enumerate(tokens):
                limpia = palabra.strip("«»\"'()[],.;:¿?¡!")
                if limpia and _TOKEN_NOMBRE_RE.fullmatch(limpia):
                    corrida.append((limpia, indice))
                    if limpia != palabra.rstrip("»\"')]") or palabra.endswith((",", ".", ";", ":")):
                        cerrar()
                else:
                    cerrar()
            cerrar()
            for m in _COORDINACION_RE.finditer(frase):
                cabeza = m.group(1)
                for mod in re.split(r"\s*,\s*|\s+y\s+", m.group(2)):
                    mod = mod.strip()
                    if mod and mod[0].islower():
                        agregar(f"{cabeza} {mod}")
    return list(vistos.values())


def _variantes_de_termino(termino: str) -> list:
    """The term and its singular («agentes personalizados» → «agente personalizado»)."""
    palabras = _norm_glosario(termino).split()
    # Acronyms keep their «s»: HTTPS is not the plural of HTTP.
    siglas = {_norm_glosario(w) for w in termino.split() if w.isupper() or any(c.isdigit() for c in w)}
    singular = []
    for p in palabras:
        if p not in siglas and len(p) > 4 and p.endswith("s") and not p.endswith("ss"):
            q = p[:-1]
            if q.endswith("e") and len(q) > 3 and q[-2] in "rlnd":
                q = q[:-1]
            singular.append(q)
        else:
            singular.append(p)
    variantes = [" ".join(palabras)]
    if singular != palabras:
        variantes.append(" ".join(singular))
    return variantes


def _clave_de_termino(termino: str) -> str:
    """«Volúmenes» and «volumen» share a key: the singular, without parentheses."""
    return _variantes_de_termino(re.sub(r"\([^)]*\)", " ", str(termino or "")))[-1]


def terminos_clave_activos() -> bool:
    return os.environ.get("LESSON_KEY_TERMS", "1").strip().lower() not in ("0", "false", "no", "off")


# Words the outline capitalises or pluralises that are not concepts to define.
_NO_SON_CONCEPTOS = {
    "basico", "premium", "gratuito", "gratis", "basic", "free", "pro", "enterprise",
}
_GENERICOS_RE = re.compile(
    r"^(?:laboratorio|practica|modulo|capitulo|leccion|unidad|lab|module|chapter|lesson|unit)\b|"
    r"^(?:distint|diferent|divers|vari|otr|principal|different|several|various|other|main)\w*\s"
)


def terminos_por_leccion(temario: dict) -> dict:
    """``{(module, lesson): {"definir": [...], "ya_definidos": [...]}}``, 1-based.

    A term belongs to the first lesson whose title or topics name it, so two
    lessons written in parallel do not define the same term twice.
    """
    duenos: dict = {}
    reparto: dict = {}
    for m, modulo in enumerate((temario or {}).get("modules") or (), 1):
        if not isinstance(modulo, dict):
            continue
        for l, leccion in enumerate(modulo.get("lessons") or (), 1):
            definir, ya = [], []
            for termino in _terminos_del_temario({"modules": [{"lessons": [leccion]}]}):
                norma = _norm_glosario(termino)
                if norma in _NO_SON_CONCEPTOS or _GENERICOS_RE.search(norma):
                    continue
                clave = _clave_de_termino(termino)
                if clave not in duenos:
                    duenos[clave] = (m, l)
                    definir.append(termino)
                elif duenos[clave] != (m, l):
                    ya.append(termino)
            reparto[(m, l)] = {"definir": definir, "ya_definidos": ya}
    return reparto


def linea_de_terminos(reparto: dict, modulo: int, leccion: int, en_espanol: bool = True) -> str:
    """The lines a lesson's specification carries: its candidates and what others define."""
    datos = (reparto or {}).get((modulo, leccion)) or {}
    definir = ", ".join(datos.get("definir") or [])
    ya = ", ".join(datos.get("ya_definidos") or [])
    if en_espanol:
        lineas = ["    TÉRMINOS CLAVE (sección obligatoria «## Términos clave»):"]
        lineas.append(
            f"    - Candidatos que nombra el temario: {definir}." if definir
            else "    - Elige los conceptos que nombran el título y los temas de esta lección."
        )
        if ya:
            lineas.append(f"    - Los define otra lección; no los repitas aquí: {ya}.")
    else:
        lineas = ['    KEY TERMS (mandatory section "## Key terms"):']
        lineas.append(
            f"    - Candidates the outline names: {definir}." if definir
            else "    - Choose the concepts named by this lesson's title and topics."
        )
        if ya:
            lineas.append(f"    - Another lesson defines these; do not repeat them here: {ya}.")
    return "\n".join(lineas) + "\n"


def regla_de_terminos(en_espanol: bool = True) -> str:
    """Prompt block: how the key terms section is written."""
    if en_espanol:
        return """═══════════════════════════════════════════════════════════════════════════════
TÉRMINOS CLAVE (OBLIGATORIO: EL GLOSARIO DEL CURSO SALE DE AQUÍ)
═══════════════════════════════════════════════════════════════════════════════
- Cada lección, también las de demostración, incluye UNA sección `## Términos clave`: después de «Introducción» o, en una demostración, después de «Resumen de la Demostración».
- Entre 2 y 5 viñetas con este formato exacto: `- **Término**: frase`.
- Define los conceptos que el temario nombra en el título y los temas de la lección. Empieza por los candidatos indicados en cada lección; omite los que no enseñe esta lección y añade otros conceptos que el temario nombre en minúscula. No definas niveles de licencia, palabras corrientes ni el título completo de la lección.
- Cada definición es UNA frase completa de 35 palabras como máximo que empieza por el propio término y dice qué es: «Un índice es una estructura que ordena las claves de una tabla para localizar filas sin recorrerla entera.»
- No sirve como definición: un beneficio («Un índice permite trabajar mejor»), un consejo, un ejemplo, ni lo que hace el instructor o la lección.
- El término va en singular, salvo que el temario lo use como nombre propio.
"""
    return """═══════════════════════════════════════════════════════════════════════════════
KEY TERMS (MANDATORY: THE COURSE GLOSSARY COMES FROM HERE)
═══════════════════════════════════════════════════════════════════════════════
- Every lesson, demos included, has ONE `## Key terms` section: after "Introduction" or, in a demo, after the demo summary.
- 2 to 5 bullets in this exact format: `- **Term**: sentence`.
- Define the concepts the outline names in the lesson's title and topics. Start with the candidates given for each lesson; skip those this lesson does not teach and add other concepts the outline names in lower case. Do not define licence tiers, everyday words or the full lesson title.
- Each definition is ONE complete sentence of at most 35 words that starts with the term and says what it is: "An index is a structure that orders a table's keys so rows are found without scanning it."
- Not a definition: a benefit ("An index lets you work better"), advice, an example, or what the instructor or the lesson does.
- Write the term in the singular unless the outline uses it as a proper name.
"""


_SECCION_TERMINOS_RE = re.compile(
    r"(?im)^(?P<nivel>#{2,4})\s+(?:t[ée]rminos?\s+clave|conceptos\s+clave|key\s+terms?)\s*:?\s*$"
)
_VINETA_TERMINO_RE = re.compile(
    r"(?m)^\s*(?:[-*+]\s+|\d+[.)]\s+)?\*\*(?P<termino>[^*\n]{2,80}?)\s*:?\s*\*\*\s*[:—–-]?\s*(?P<definicion>\S[^\n]{15,})$"
)
_ES_DEFINICION = (
    r"(?:es|son|consiste en|consisten en|se refiere a|se refieren a|significa|designa|"
    r"is|are|refers to|refer to|consists of|consist of|means|denotes)"
)


_CLASE_ANTES = (
    r"(?:(?:red|comando|instruccion|archivo|servicio|modo|opcion|agente|herramienta|funcion)\s+(?:de\s+)?(?:tipo\s+)?"
    r"|(?:network|command|instruction|file|service|mode|option|agent|tool|feature)\s+(?:of\s+)?(?:type\s+)?)?"
)
_COMPLEMENTO = r"(?:\s+(?:de|del|en|of|in|for)(?:\s+(?!(?:es|son|is|are|que|that|which)\b)[a-z0-9+#]+){1,3})?"


def define(termino: str, definicion: str) -> bool:
    """The first sentence has the term as its subject and says what it is.

    «La caché de construcción es…» defines «caché de construcción»; «Docker
    permite separar…» and «Lee un Dockerfile como…» define nothing.
    """
    primera = re.split(r"(?<=[.!?])\s+", str(definicion or "").strip(), maxsplit=1)[0]
    # «Docker Engine (el motor) es…»: an aside does not change the subject.
    frase = _norm_glosario(re.sub(r"\([^)]*\)", " ", primera))
    nombre = re.sub(r"\([^)]*\)", " ", str(termino or ""))
    formas = {v for v in _variantes_de_termino(nombre) if v}
    # Term in the singular, sentence in the plural («Los volúmenes son…»).
    frases = {frase, " ".join(_clave_de_termino(p) for p in frase.split())}
    for forma in formas:
        # «Un daemon de Docker es…» and «Una red de tipo bridge es…» keep the term
        # as the subject: a short complement or its class goes around it.
        patron = re.compile(
            r"^(?:(?:el|la|los|las|un|una|unos|unas|the|a|an)\s+)?" + _CLASE_ANTES + re.escape(forma)
            + _COMPLEMENTO + r"\s+" + _ES_DEFINICION + r"\s"
        )
        if any(patron.match(f + " ") for f in frases):
            return True
    return False


def terminos_definidos(contenido: str) -> list:
    """``[(term, sentence)]`` of a lesson's key terms section that really define the term."""
    m = _SECCION_TERMINOS_RE.search(contenido or "")
    if not m:
        return []
    resto = contenido[m.end():]
    fin = re.search(r"(?m)^#{1," + str(len(m.group("nivel"))) + r"}\s", resto)
    bloque = resto[: fin.start()] if fin else resto
    salida = []
    for v in _VINETA_TERMINO_RE.finditer(bloque):
        termino = re.sub(r"[`_]", "", v.group("termino")).strip()
        definicion = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", v.group("definicion"))
        definicion = re.sub(r"\*\*|`", "", definicion).strip()
        if termino and define(termino, definicion):
            salida.append((termino, definicion))
    return salida


_CONECTORES = {
    "de", "del", "la", "las", "el", "los", "un", "una", "y", "o", "e", "en", "con", "para", "por", "a", "al",
    "of", "the", "and", "or", "in", "with", "for", "to", "on", "an",
}


def nombrado_en_el_temario(termino: str, temario: dict) -> bool:
    """One outline sentence holds every word of the term, in singular or plural.

    «agente de plantilla» is named by «los agentes gratuitos, de plantilla y
    Premium», although the outline never writes those words in a row.
    """
    palabras = {p for p in _clave_de_termino(termino).split() if p not in _CONECTORES}
    if not palabras:
        return False
    for texto in _textos_del_temario(temario or {}):
        for frase in _frases_del_temario(texto):
            propias = {_clave_de_termino(p) for p in _norm_glosario(frase).split()}
            if palabras <= propias:
                return True
    return False
