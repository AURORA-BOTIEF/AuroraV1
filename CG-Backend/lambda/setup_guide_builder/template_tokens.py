"""Bracketed Setup Guide template tokens.

A token such as ``[VERSIÓN POR VALIDAR]`` is a blank, not course content.
The guide fills it from the outline, the lab plan, or the labs when that
value is already known. One optional model call may fill the rest. Anything
still blank is replaced with a bilingual neutral sentence so the PDF never
keeps the raw brackets. Those leftovers are the quality warning.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import unicodedata
from collections import Counter
from typing import Any, Callable, Optional

NEUTRO = "Verificar con el instructor / Verify with the instructor"
INSTRUCCION_CLAVE = (
    "Use la clave proporcionada por el instructor / Use the key provided by the instructor"
)

# Official vendor documentation. A row is used only when the course text names
# that product. These are not guessed per execution.
_PRODUCTOS = (
    {
        "nombres": ("copilot chat", "microsoft 365 copilot", "m365 copilot"),
        "url": "https://learn.microsoft.com/microsoft-365/copilot/",
        "download": "https://www.microsoft.com/microsoft-365/copilot",
        "support": "https://learn.microsoft.com/microsoft-365/copilot/",
        "license": (
            "Licencia de Microsoft 365 Copilot asignada al alumno. / "
            "Microsoft 365 Copilot license assigned to the learner."
        ),
    },
    {
        "nombres": ("github copilot",),
        "url": "https://docs.github.com/copilot",
        "download": "https://github.com/features/copilot",
        "support": "https://docs.github.com/copilot",
        "license": "Licencia de GitHub Copilot. / GitHub Copilot license.",
    },
    {
        "nombres": ("visual studio code", "vscode"),
        "url": "https://code.visualstudio.com/docs",
        "download": "https://code.visualstudio.com/download",
        "support": "https://code.visualstudio.com/docs",
        "license": "Licencia MIT de Visual Studio Code. / Visual Studio Code MIT license.",
    },
    {
        "nombres": ("python",),
        "url": "https://www.python.org/doc/",
        "download": "https://www.python.org/downloads/",
        "support": "https://www.python.org/doc/",
        "license": "Licencia PSF de Python. / Python PSF license.",
    },
    {
        "nombres": ("ubuntu",),
        "url": "https://ubuntu.com/download",
        "download": "https://ubuntu.com/download/desktop",
        "support": "https://ubuntu.com/download",
        "license": "Licencia de Ubuntu (código abierto). / Ubuntu open-source license.",
    },
    {
        "nombres": ("postgresql", "postgres"),
        "url": "https://www.postgresql.org/docs/",
        "download": "https://www.postgresql.org/download/",
        "support": "https://www.postgresql.org/docs/",
        "license": "Licencia PostgreSQL. / PostgreSQL license.",
    },
    {
        "nombres": ("docker",),
        "url": "https://docs.docker.com/get-started/",
        "download": "https://docs.docker.com/get-docker/",
        "support": "https://docs.docker.com/get-started/",
        "license": "Licencia de Docker según el plan del instructor. / Docker license for the instructor's plan.",
    },
    {
        "nombres": ("git",),
        "url": "https://git-scm.com/doc",
        "download": "https://git-scm.com/downloads",
        "support": "https://git-scm.com/doc",
        "license": "Licencia GPL de Git. / Git GPL license.",
    },
    {
        "nombres": ("node.js", "nodejs"),
        "url": "https://nodejs.org/en/docs",
        "download": "https://nodejs.org/en/download",
        "support": "https://nodejs.org/en/docs",
        "license": "Licencia MIT de Node.js. / Node.js MIT license.",
    },
    {
        "nombres": ("microsoft 365", "office 365"),
        "url": "https://learn.microsoft.com/microsoft-365/",
        "download": "https://www.microsoft.com/microsoft-365",
        "support": "https://learn.microsoft.com/microsoft-365/",
        "license": "Licencia de Microsoft 365. / Microsoft 365 license.",
    },
)

_TOKEN_RE = re.compile(r"\[([^\[\]\n]{1,160})\]")
_VAGO_RE = re.compile(
    r"(?i)(latest|ultima|última|current|actual|reciente|^v?[\dx]+\.x|>=|\+)"
)
_MARCADORES = (
    "POR VALIDAR",
    "POR CONFIRMAR",
    "POR DEFINIR",
    "POR COMPLETAR",
    "INSERTAR",
    "CLAVE COMPLETA",
    "COMANDO DE PRUEBA",
    "LICENCIA POR",
    "FECHA DE VALIDACION",
    "ENLACE OFICIAL",
    "USUARIO POR",
    "REGION POR",
    "RESULTADO POR",
    "EVIDENCIA POR",
    # Planner wording seen in run 11 (25/12/2026): «[VERSIÓN NO PUBLICADA PARA
    # FIJACIÓN POR EL CLIENTE]» reached the Setup Guide and two labs.
    "NO PUBLICADA",
    "PARA FIJACION",
    "POR FIJAR",
    "POR INDICAR",
    "POR ESTABLECER",
    "A CONFIRMAR",
    "A DEFINIR",
    "TO BE CONFIRMED",
    "TO BE DEFINED",
)
_EXACTOS = {"ENLACE", "V1.0"}


def _sin_acentos(texto: str) -> str:
    normal = unicodedata.normalize("NFKD", texto or "")
    return "".join(c for c in normal if not unicodedata.combining(c))


def es_token_de_plantilla(interior: str) -> bool:
    """True for a fill-in bracket, not for an ordinary label such as a lab id."""
    bruto = (interior or "").strip()
    if not bruto or len(bruto) > 160:
        return False
    plano = _sin_acentos(bruto).upper()
    if plano in _EXACTOS:
        return True
    if any(marca in plano for marca in _MARCADORES):
        return True
    letras = [caracter for caracter in bruto if caracter.isalpha()]
    if not letras or sum(caracter.isupper() for caracter in letras) / len(letras) < 0.8:
        return False
    return bool(re.search(r"\b(FALTANTE|MISSING)\b", plano))


def tokens_en_texto(texto: str) -> list:
    """Every template token, one entry per occurrence, in reading order."""
    if not texto:
        return []
    hallados = []
    for coincidencia in _TOKEN_RE.finditer(str(texto)):
        if es_token_de_plantilla(coincidencia.group(1)):
            hallados.append(f"[{coincidencia.group(1).strip()}]")
    return hallados


def tokens_en_objeto(nodo: Any) -> list:
    """Walk strings. Skip the placeholders list so the record is not a token."""
    hallados = []

    def caminar(valor, clave=None):
        if clave in ("placeholders", "template_tokens"):
            return
        if isinstance(valor, dict):
            for llave, item in valor.items():
                caminar(item, llave)
        elif isinstance(valor, list):
            for item in valor:
                caminar(item)
        elif isinstance(valor, str):
            hallados.extend(tokens_en_texto(valor))

    caminar(nodo)
    return hallados


def _concreto(valor: Any) -> Optional[str]:
    if valor is None:
        return None
    texto = " ".join(str(valor).split())
    if not texto or tokens_en_texto(texto) or _VAGO_RE.search(texto):
        return None
    return texto


def _norm(texto: str) -> str:
    return " ".join(_sin_acentos(texto or "").lower().split())


def _version_cerca(nombre: str, texto: str) -> Optional[str]:
    if not nombre or not texto:
        return None
    patron = re.compile(re.escape(nombre) + r".{0,60}?(\d+\.\d+(?:\.\d+)*)", re.I)
    coincidencia = patron.search(texto)
    if not coincidencia:
        return None
    version = coincidencia.group(1)
    if re.fullmatch(r"\d{2}\.\d{2}(?:\.\d{2})?", version):
        return None
    return version


def _comando_cerca(nombre: str, texto: str) -> Optional[str]:
    if not nombre or not texto:
        return None
    posicion = texto.lower().find(nombre.lower())
    if posicion < 0:
        return None
    ventana = texto[posicion:posicion + 800]
    bloque = re.search(r"```[a-zA-Z0-9]*\n(.*?)```", ventana, re.S)
    if not bloque:
        return None
    linea = next((fila.strip() for fila in bloque.group(1).splitlines() if fila.strip()), "")
    if not linea or tokens_en_texto(linea) or len(linea) > 180:
        return None
    return linea


def _corpus(*partes) -> str:
    trozos = []
    for parte in partes:
        if isinstance(parte, str):
            trozos.append(parte)
        elif isinstance(parte, dict):
            trozos.append(json.dumps(parte, ensure_ascii=False, default=str))
    return "\n".join(trozos)


def _nombre_en(nombre: str, plano: str) -> bool:
    return re.search(
        r"(?:^|[^a-z0-9])" + re.escape(nombre) + r"(?:[^a-z0-9]|$)",
        plano or "",
    ) is not None


def _productos_en(texto: str) -> list:
    plano = _norm(texto)
    hallados = []
    for producto in _PRODUCTOS:
        if any(_nombre_en(nombre, plano) for nombre in producto["nombres"]):
            hallados.append(producto)
    # A longer name wins over a shorter one that is its prefix ("copilot" vs "microsoft 365").
    hallados.sort(key=lambda item: max(len(nombre) for nombre in item["nombres"]), reverse=True)
    return hallados


def _comandos_de_labs(texto: str) -> list:
    comandos = []
    for bloque in re.findall(r"```[a-zA-Z0-9]*\n(.*?)```", texto or "", re.S):
        linea = next((fila.strip() for fila in bloque.splitlines() if fila.strip()), "")
        if linea and not tokens_en_texto(linea) and len(linea) <= 180:
            comandos.append(linea)
    for coincidencia in re.finditer(
        r"(?im)^(?:compruebe|verifique|valide|check|verify|prompt de prueba)\b.{0,180}",
        texto or "",
    ):
        linea = " ".join(coincidencia.group(0).split())
        if linea and not tokens_en_texto(linea):
            comandos.append(linea[:180])
    return comandos


def _urls_en(texto: str) -> list:
    halladas = []
    for url in re.findall(r"https?://[^\s)\]>'\"]+", texto or ""):
        limpia = url.rstrip(".,;")
        if "example.invalid" in limpia or tokens_en_texto(limpia):
            continue
        halladas.append(limpia)
    return halladas


def construir_catalogo(
    course_meta: dict,
    master_plan: dict,
    labs: dict,
    generated_on: Optional[str] = None,
    repo_url: Optional[str] = None,
) -> dict:
    """Values the course already stated, plus official docs for a named product."""
    meta = course_meta or {}
    plan = master_plan or {}
    texto_labs = "\n".join(str(cuerpo) for cuerpo in (labs or {}).values())
    corpus = _corpus(meta.get("title"), meta.get("description"), texto_labs, plan)
    software = {}
    for item in plan.get("software_requirements") or []:
        if not isinstance(item, dict):
            continue
        nombre = _norm(str(item.get("name") or ""))
        if not nombre:
            continue
        ficha = software.setdefault(nombre, {})
        for destino, origen in (
            ("version", item.get("version")),
            ("license", item.get("license")),
            ("source", item.get("source") or item.get("url")),
            ("command", item.get("validation") or item.get("test_command") or item.get("installation_notes")),
        ):
            valor = _concreto(origen)
            if valor and not ficha.get(destino):
                if destino == "command" and len(valor) > 180:
                    valor = valor[:180].rstrip()
                ficha[destino] = valor
    for nombre, ficha in list(software.items()):
        visible = str(item_name(nombre, plan))
        if not ficha.get("version"):
            version = _version_cerca(visible, texto_labs)
            if version:
                ficha["version"] = version
        if not ficha.get("command"):
            comando = _comando_cerca(visible, texto_labs)
            if comando:
                ficha["command"] = comando
        producto = _productos_en(visible)
        if producto:
            ficha.setdefault("source", producto[0]["url"])
            ficha.setdefault("download", producto[0]["download"])
            ficha.setdefault("license", producto[0]["license"])
    productos = _productos_en(corpus)
    producto = productos[0] if productos else None
    comandos = _comandos_de_labs(texto_labs)
    urls = _urls_en(corpus)
    if producto:
        urls.extend([producto["url"], producto["download"], producto["support"]])
    if repo_url:
        urls.append(repo_url)
    fecha = None
    for candidato in (
        meta.get("last_validation"),
        meta.get("validation_date"),
        (plan.get("validation") or {}).get("date") if isinstance(plan.get("validation"), dict) else None,
    ):
        fecha = _concreto(candidato)
        if fecha:
            break
    generada = (generated_on or "")[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", generada):
        generada = datetime.datetime.utcnow().date().isoformat()
    return {
        "course_key": _concreto(meta.get("key")),
        "course_version": _concreto(meta.get("version")),
        "validation_date": fecha,
        "generated_on": generada,
        "software": software,
        "commands": comandos,
        "official_url": (producto or {}).get("url") or (urls[0] if urls else ""),
        "download_url": (producto or {}).get("download") or "",
        "support_url": (producto or {}).get("support") or "",
        "license": (producto or {}).get("license") or "",
        "repo_url": repo_url or "",
        "urls_permitidas": list(dict.fromkeys(urls)),
        "corpus": corpus[:8000],
        "llm": {},
    }


def item_name(nombre_norm: str, plan: dict) -> str:
    for item in (plan or {}).get("software_requirements") or []:
        if isinstance(item, dict) and _norm(str(item.get("name") or "")) == nombre_norm:
            return str(item.get("name") or nombre_norm)
    return nombre_norm


def _relleno_aceptable(valor: Any) -> Optional[str]:
    texto = _concreto(valor)
    if not texto or len(texto) > 240:
        return None
    return texto


def _ficha_de(fila: Optional[dict], catalogo: dict) -> dict:
    if not isinstance(fila, dict):
        return {}
    nombre = fila.get("name") or fila.get("capability") or ""
    return (catalogo.get("software") or {}).get(_norm(str(nombre))) or {}


def _buscar(token: str, fila: Optional[dict], catalogo: dict) -> Optional[str]:
    plano = _sin_acentos(token).upper()
    if "CLAVE COMPLETA" in plano:
        return INSTRUCCION_CLAVE
    if plano.strip("[]") == "V1.0" and catalogo.get("course_version"):
        return catalogo["course_version"]
    if "FECHA DE VALIDACION" in plano:
        return catalogo.get("generated_on") or datetime.datetime.utcnow().date().isoformat()
    ficha = _ficha_de(fila, catalogo)
    if "VERSION POR VALIDAR" in plano and ficha.get("version"):
        return ficha["version"]
    if "COMANDO DE PRUEBA" in plano:
        if ficha.get("command"):
            return ficha["command"]
        comandos = catalogo.get("commands") or []
        if comandos:
            return comandos[0]
    if "LICENCIA POR" in plano:
        if ficha.get("license"):
            return ficha["license"]
        if catalogo.get("license"):
            return catalogo["license"]
    if re.search(r"\b(FALTANTE|MISSING)\b", plano):
        if os.environ.get("ORG_NAME_INJECT", "1") == "0":
            return None
        org = str(catalogo.get("organization") or "").strip()
        if org and any(
            marca in plano
            for marca in (
                "ORGANISMO", "ORGANIZACION", "EMPRESA", "COMPANY",
                "NOMBRE", "NAME", "ENTITY", "ENTIDAD",
            )
        ):
            return org
        return None
    if "ENLACE" in plano or "INSERTAR" in plano:
        if ficha.get("source"):
            return ficha["source"]
        if catalogo.get("official_url"):
            return catalogo["official_url"]
        if catalogo.get("repo_url"):
            return catalogo["repo_url"]
    sugerido = (catalogo.get("llm") or {}).get(token)
    return _relleno_aceptable(sugerido)


# A lab guide is written in one language: the neutral wording follows the
# course language and fits the sentence around the blank (rerun 23/12/2026,
# sixth run: «Idea Coach (ideas) y Verificar con el instructor / Verify with
# the instructor (mejora de prompts)»). ``LAB_NEUTRAL_BILINGUAL=1`` restores
# the bilingual phrase. The Setup Guide, bilingual by design, keeps ``NEUTRO``.
_FRASES_NEUTRAS = {
    "es": {
        "sola": "Por confirmar con el instructor",
        "tras_nombre": "(por confirmar con el instructor)",
        "en_parentesis": "por confirmar con el instructor",
        "hueco": "la opción que indique el instructor",
        "tras_articulo": "opción que indique el instructor",
        # Step headings and bold labels: «**Ideas (por confirmar; 2 min):**».
        "sola_titulo": "Por confirmar",
        "tras_nombre_titulo": "(por confirmar)",
        "en_parentesis_titulo": "por confirmar",
        "hueco_titulo": "opción por confirmar",
        # Inside code: a placeholder, never a sentence.
        "codigo": "POR_CONFIRMAR",
    },
    "en": {
        "sola": "To be confirmed with the instructor",
        "tras_nombre": "(to be confirmed with the instructor)",
        "en_parentesis": "to be confirmed with the instructor",
        "hueco": "the option the instructor indicates",
        "tras_articulo": "option the instructor indicates",
        "sola_titulo": "To be confirmed",
        "tras_nombre_titulo": "(to be confirmed)",
        "en_parentesis_titulo": "to be confirmed",
        "hueco_titulo": "option to be confirmed",
        "codigo": "TO_BE_CONFIRMED",
    },
}
# «Ideas (por confirmar) (2 min):» → «Ideas (por confirmar; 2 min):».
_PARENTESIS_SEGUIDOS_RE = re.compile(
    r"\((por confirmar(?: con el instructor)?|to be confirmed(?: with the instructor)?)\)"
    r"[ \t]*\((?=[^()\n]{1,60}\))"
)
# Fenced blocks, inline code spans and bracketed tokens, in one pass, so a blank
# inside code is told apart from one in prose.
_CODIGO_O_TOKEN_RE = re.compile(
    r"(?P<valla>^[ \t]*(?P<marca>```|~~~)[^\n]*\n.*?^[ \t]*(?P=marca)[ \t]*$)"
    r"|(?P<span>`+)(?P<cuerpo>[^`\n]+?)(?P=span)"
    r"|\[(?P<tok>[^\[\]\n]{1,160})\]",
    re.M | re.S,
)


def _es_titulo(antes: str, linea: str) -> bool:
    """A Markdown heading, or inside a bold label such as «1. **Ideas … (2 min):**»."""
    return bool(re.match(r"\s*#{1,6}\s", linea)) or antes.count("**") % 2 == 1
_ARTICULOS_NEUTRO = {
    "el", "la", "los", "las", "un", "una", "unos", "unas", "su", "sus", "the", "a", "an", "its",
}
_NEXOS_NEUTRO = {
    "y", "o", "e", "u", "ni", "de", "del", "en", "con", "a", "al", "para", "por", "sin", "entre",
    "desde", "hasta", "sobre", "como", "que", "use", "usa", "abra", "abre", "elija", "elige",
    "seleccione", "selecciona", "pulse", "pulsa", "haga", "clic",
    "and", "or", "of", "in", "with", "to", "for", "by", "from", "on", "as", "select", "open",
    "choose", "click",
}
_ES_RE = re.compile(r"(?i)\b(?:el|la|los|las|de|que|y|para|con|una|del|se|en)\b")
_EN_RE = re.compile(r"(?i)\b(?:the|of|and|to|with|for|is|are|this|that|in)\b")


def idioma_de_texto(texto: str, sugerido: str = "") -> str:
    """``es`` or ``en``: the course language when known, else by function words."""
    codigo = str(sugerido or "").strip().lower()[:2]
    if codigo in _FRASES_NEUTRAS:
        return codigo
    muestra = (texto or "")[:6000]
    return "en" if len(_EN_RE.findall(muestra)) > len(_ES_RE.findall(muestra)) else "es"


_VERSION_RE = re.compile(r"(?i)\bversi[oó]n(?:es)?\b|\bversions?\b|--version\b")


def _habla_de_version(token: str, antes: str, despues: str) -> bool:
    """The blank stands for a version: the token says so, or its cell or sentence does.

    «versiones de cliente y motor: [POR CONFIRMAR] con `docker version`» needs
    «la versión que indique el instructor», not «la opción…» (Docker, 24/12/2026).
    """
    if _VERSION_RE.search(token):
        return True
    previo = re.split(r"\||(?<=[.!?])\s", antes)[-1]
    siguiente = re.split(r"\||(?<=[.!?;])\s", despues, maxsplit=1)[0]
    return bool(_VERSION_RE.search(previo) or _VERSION_RE.search(siguiente))


def frase_neutra_en_contexto(texto: str, inicio: int, fin: int, idioma: str) -> str:
    """Neutral wording for the blank at ``texto[inicio:fin]``, fitted to its sentence."""
    frases = _FRASES_NEUTRAS.get(idioma) or _FRASES_NEUTRAS["es"]
    linea_ini = texto.rfind("\n", 0, inicio) + 1
    linea_fin = texto.find("\n", fin)
    antes = texto[linea_ini:inicio]
    despues = texto[fin:] if linea_fin < 0 else texto[fin:linea_fin]
    titulo = _es_titulo(antes, texto[linea_ini:] if linea_fin < 0 else texto[linea_ini:linea_fin])
    if titulo:
        frases = {
            **frases,
            "sola": frases["sola_titulo"],
            "tras_nombre": frases["tras_nombre_titulo"],
            "en_parentesis": frases["en_parentesis_titulo"],
            "hueco": frases["hueco_titulo"],
            "tras_articulo": frases["hueco_titulo"],
        }
    if _habla_de_version(texto[inicio:fin], antes, despues):
        frases = {
            clave: (valor.replace("opción", "versión").replace("option", "version")
                    if clave in ("hueco", "tras_articulo", "hueco_titulo") else valor)
            for clave, valor in frases.items()
        }
    antes_util = re.sub(r"^\s*(?:>\s*)*(?:[-*+]\s+|\d+[.)]\s+)?(?:\[[ xX]\]\s+)?", "", antes)
    antes_util = antes_util.replace("*", "").replace("_", "")
    despues_util = despues.replace("*", "").replace("_", "")
    # Alone on its line or in a table cell.
    if (not antes_util.strip() or antes_util.rstrip().endswith("|")) and (
        not despues_util.strip(" \t.;:") or despues_util.lstrip().startswith("|")
    ):
        return frases["sola"]
    if antes_util.rstrip().endswith(("(", "[")) and despues_util.lstrip().startswith((")", "]")):
        return frases["en_parentesis"]
    cola = antes_util.rstrip()
    if titulo and cola.endswith(":"):
        return frases["sola"]
    if not cola or cola.endswith((".", ":", "!", "?", "|", "—", "-")):
        hueco = frases["hueco"]
        return hueco[0].upper() + hueco[1:]
    ultima = re.search(r"([^\W\d_]+)\W*$", cola)
    palabra = (ultima.group(1).lower() if ultima else "")
    if palabra in _ARTICULOS_NEUTRO and cola.endswith(ultima.group(1)):
        return frases["tras_articulo"]
    if cola.endswith((",", ";")) or (palabra in _NEXOS_NEUTRO and cola.endswith(ultima.group(1))):
        return frases["hueco"]
    return frases["tras_nombre"]


def _sustituir(texto: str, catalogo: dict, fila: Optional[dict], sin_relleno: list, rellenos: list) -> str:
    idioma = catalogo.get("idioma_neutro") if os.environ.get("LAB_NEUTRAL_BILINGUAL") != "1" else None

    def cambio(coincidencia):
        interior = coincidencia.group(1)
        if not es_token_de_plantilla(interior):
            return coincidencia.group(0)
        token = f"[{interior.strip()}]"
        relleno = _buscar(token, fila, catalogo)
        if relleno:
            rellenos.append(token)
            return relleno
        sin_relleno.append(token)
        if idioma:
            return frase_neutra_en_contexto(texto, coincidencia.start(), coincidencia.end(), idioma)
        return NEUTRO

    if not idioma:
        return _TOKEN_RE.sub(cambio, texto)

    frases = _FRASES_NEUTRAS.get(idioma) or _FRASES_NEUTRAS["es"]

    def en_codigo(coincidencia):
        # A blank inside code becomes a placeholder, never a sentence.
        interior = coincidencia.group(1)
        if not es_token_de_plantilla(interior):
            return coincidencia.group(0)
        token = f"[{interior.strip()}]"
        relleno = _buscar(token, fila, catalogo)
        if relleno:
            rellenos.append(token)
            return relleno
        sin_relleno.append(token)
        return frases["codigo"]

    def pieza(coincidencia):
        if coincidencia.group("valla"):
            return _TOKEN_RE.sub(en_codigo, coincidencia.group(0))
        if coincidencia.group("span"):
            cuerpo = coincidencia.group("cuerpo")
            solo = _TOKEN_RE.fullmatch(cuerpo.strip())
            if solo and es_token_de_plantilla(solo.group(1)):
                token = f"[{solo.group(1).strip()}]"
                relleno = _buscar(token, fila, catalogo)
                if relleno:
                    rellenos.append(token)
                    return coincidencia.group("span") + relleno + coincidencia.group("span")
                # «versiones exactas `[VERSION]`»: the span held only the blank,
                # so the neutral wording is prose, without the backticks.
                sin_relleno.append(token)
                return frase_neutra_en_contexto(texto, coincidencia.start(), coincidencia.end(), idioma)
            marca = coincidencia.group("span")
            return marca + _TOKEN_RE.sub(en_codigo, cuerpo) + marca
        # A blank in prose: ``cambio`` reads the sentence around it in ``texto``.
        return cambio(_TOKEN_RE.match(texto, coincidencia.start()))

    salida = _CODIGO_O_TOKEN_RE.sub(pieza, texto)
    return _PARENTESIS_SEGUIDOS_RE.sub(r"(\1; ", salida)


def _fila_local(valor: dict, fila):
    if valor.get("name") and any(clave in valor for clave in ("version", "pending", "license", "source")):
        return valor
    if valor.get("capability"):
        return {"name": valor.get("capability"), **valor}
    return fila


def reemplazar_texto(texto: str, catalogo: dict) -> tuple:
    sin_relleno = []
    rellenos = []
    if texto is None:
        return texto, sin_relleno, rellenos
    return _sustituir(str(texto), catalogo, None, sin_relleno, rellenos), sin_relleno, rellenos


def reemplazar_objeto(nodo: Any, catalogo: dict) -> tuple:
    """Return the tree, the neutralized tokens, and the tokens that were filled."""
    sin_relleno = []
    rellenos = []

    def caminar(valor, fila=None, clave=None):
        if clave in ("placeholders", "template_tokens"):
            return valor
        if isinstance(valor, dict):
            fila_local = _fila_local(valor, fila)
            return {llave: caminar(item, fila_local, llave) for llave, item in valor.items()}
        if isinstance(valor, list):
            return [caminar(item, fila) for item in valor]
        if isinstance(valor, str):
            return _sustituir(valor, catalogo, fila, sin_relleno, rellenos)
        return valor

    return caminar(nodo), sin_relleno, rellenos


def mensaje_de_tokens(tokens: list, rellenados: int = 0, paso: str = "Setup Guide") -> str:
    cuentas = Counter(tokens)
    detalle = ", ".join(
        f"{token} x{cuenta}" if cuenta > 1 else token for token, cuenta in cuentas.items()
    ) or "ninguno / none"
    return (
        f"La {paso} se entregó. Tokens rellenados: {rellenados}. "
        f"Tokens neutralizados: {len(tokens)}: {detalle}. "
        f"The {paso} was delivered. Tokens filled: {rellenados}. "
        f"Tokens neutralized: {len(tokens)}: {detalle}."
    )


def quality_issue_de_tokens(tokens: list, rellenados: int = 0) -> Optional[dict]:
    if not tokens and not rellenados:
        return None
    if not tokens:
        return None
    return {
        "step": "InvokeSetupGuide",
        "severity": "warning",
        "deliverable": "Setup Guide",
        "error": mensaje_de_tokens(tokens, rellenados),
        "tokens_filled": rellenados,
        "tokens_neutralized": len(tokens),
    }


def _valor_de_modelo(token: str, valor: Any, catalogo: dict) -> Optional[str]:
    texto = _relleno_aceptable(valor)
    if not texto:
        return None
    if re.search(r"(?i)(api[_-]?key|secret|password|BEGIN PRIVATE|\bsk-[a-z0-9]|AKIA)", texto):
        return None
    plano = _sin_acentos(token).upper()
    if "CLAVE COMPLETA" in plano:
        return None
    if texto.startswith("http://") or texto.startswith("https://"):
        if texto not in set(catalogo.get("urls_permitidas") or []):
            return None
    if "VERSION" in plano or plano.strip("[]") == "V1.0":
        numero = re.search(r"\d+\.\d+(?:\.\d+)*", texto)
        corpus = catalogo.get("corpus") or ""
        if not numero or numero.group(0) not in corpus:
            return None
    if "COMANDO DE PRUEBA" in plano:
        corpus = (catalogo.get("corpus") or "").lower()
        conocidos = [cmd.lower() for cmd in (catalogo.get("commands") or [])]
        if texto.lower() not in conocidos and texto.lower() not in corpus:
            return None
    return texto


def aplicar_sugerencia_llm(tokens: list, sugeridos: Any, catalogo: Optional[dict] = None) -> dict:
    """Keep model values that are concrete, already in the course, and not secrets."""
    catalogo = catalogo or {}
    if isinstance(sugeridos, str):
        try:
            sugeridos = json.loads(sugeridos)
        except json.JSONDecodeError:
            return {}
    if not isinstance(sugeridos, dict):
        return {}
    validos = set(tokens)
    salida = {}
    for token in validos:
        valor = _valor_de_modelo(token, sugeridos.get(token), catalogo)
        if valor:
            salida[token] = valor
    return salida


def _url_para_etiqueta(etiqueta: str, catalogo: dict) -> str:
    """Pick a URL the course already has. This document has no public URL."""
    plano = _norm(etiqueta)
    if "este documento" in plano or "this document" in plano or plano.startswith("setup guide"):
        return ""
    if any(palabra in plano for palabra in ("repositorio", "readme", "github", "capitulo")):
        return catalogo.get("repo_url") or catalogo.get("official_url") or ""
    if any(palabra in plano for palabra in ("instal", "download", "descarga", "archivo")):
        return catalogo.get("download_url") or catalogo.get("official_url") or ""
    if any(palabra in plano for palabra in ("soporte", "incidencia", "support")):
        return catalogo.get("support_url") or catalogo.get("official_url") or ""
    if any(palabra in plano for palabra in ("documentacion", "oficial", "official", "docs")):
        return catalogo.get("official_url") or ""
    return catalogo.get("official_url") or catalogo.get("repo_url") or ""


def asignar_enlaces(doc: dict, catalogo: dict) -> int:
    """Write known URLs into empty link fields before HTML turns them into tokens."""
    if not isinstance(doc, dict):
        return 0
    rellenos = 0

    def poner(objeto, etiqueta=""):
        nonlocal rellenos
        if not isinstance(objeto, dict) or objeto.get("url"):
            return
        url = _url_para_etiqueta(etiqueta or str(objeto.get("label") or ""), catalogo)
        if url:
            objeto["url"] = url
            rellenos += 1

    identificacion = doc.get("identification") or {}
    for enlace in identificacion.get("links") or []:
        poner(enlace)
    for enlace in doc.get("references") or []:
        poner(enlace)
    for fila in doc.get("software") or []:
        if not isinstance(fila, dict) or fila.get("source"):
            continue
        ficha = _ficha_de(fila, catalogo)
        url = ficha.get("source") or ficha.get("download") or ""
        if url:
            fila["source"] = url
            rellenos += 1
    for fila in doc.get("capabilities") or []:
        if not isinstance(fila, dict):
            continue
        acceso = fila.get("access")
        if isinstance(acceso, str) and not acceso:
            ficha = _ficha_de({"name": fila.get("capability") or fila.get("name")}, catalogo)
            url = ficha.get("source") or catalogo.get("official_url") or ""
            if url:
                fila["access"] = url
                rellenos += 1
        elif isinstance(acceso, dict):
            poner(acceso, etiqueta=str(fila.get("capability") or fila.get("name") or "repositorio"))
    for fila in doc.get("lab_matrix") or []:
        if isinstance(fila, dict):
            poner(fila.get("access") if isinstance(fila.get("access"), dict) else {}, etiqueta="repositorio")
    return rellenos


def finalizar_tokens(
    doc: dict,
    catalogo: dict,
    html: Optional[str] = None,
    llm: Optional[Callable] = None,
    render_html: Optional[Callable] = None,
) -> tuple:
    """Fill what the catalog and one model call know. Neutralize the rest.

    ``placeholders`` lists every occurrence that could not be filled, and
    ``placeholders_count`` is the length of that list. When ``render_html`` is
    given, the PDF HTML is rendered again from the filled document and only
    the template's own brackets are scanned, so a filled field is not counted
    twice. The returned HTML has no raw template brackets.
    """
    catalogo = dict(catalogo or {})
    catalogo.setdefault("llm", {})
    enlaces_rellenos = asignar_enlaces(doc, catalogo)
    vistos = tokens_en_objeto(doc)
    if render_html is not None:
        html = render_html(doc)
    if html:
        vistos.extend(tokens_en_texto(html))
    unicos = list(dict.fromkeys(vistos))
    if llm and unicos:
        try:
            sugeridos = llm(unicos, catalogo)
        except Exception:
            sugeridos = {}
        catalogo["llm"] = {
            **catalogo.get("llm", {}),
            **aplicar_sugerencia_llm(unicos, sugeridos, catalogo),
        }
    doc_listo, sin_doc, rellenos_doc = reemplazar_objeto(doc, catalogo)
    if render_html is not None:
        html = render_html(doc_listo)
    if html is not None:
        html_listo, sin_html, rellenos_html = reemplazar_texto(html, catalogo)
    else:
        html_listo, sin_html, rellenos_html = None, [], []
    if render_html is not None:
        pendientes = list(sin_doc) + list(sin_html)
        rellenos = list(rellenos_doc) + list(rellenos_html)
    else:
        restos = Counter(sin_html)
        for token in sin_doc:
            if restos[token]:
                restos[token] -= 1
        pendientes = list(sin_doc) + list(restos.elements())
        restos_ok = Counter(rellenos_html)
        for token in rellenos_doc:
            if restos_ok[token]:
                restos_ok[token] -= 1
        rellenos = list(rellenos_doc) + list(restos_ok.elements())
    metadata = dict(doc_listo.get("metadata") or {})
    metadata["placeholders_count"] = len(pendientes)
    metadata["tokens_filled"] = len(rellenos) + enlaces_rellenos
    metadata["tokens_neutralized"] = len(pendientes)
    doc_listo["metadata"] = metadata
    doc_listo["placeholders"] = pendientes
    doc_listo["template_tokens"] = {
        "filled": len(rellenos) + enlaces_rellenos,
        "neutralized": len(pendientes),
    }
    return doc_listo, html_listo


def _urls_de_catalogo() -> set:
    permitidas = set()
    for producto in _PRODUCTOS:
        for clave in ("url", "download", "support"):
            if producto.get(clave):
                permitidas.add(producto[clave])
    return permitidas


def sanear_markdown(
    texto: str,
    course_meta: Optional[dict] = None,
    plan: Optional[dict] = None,
    labs: Optional[dict] = None,
) -> tuple:
    """Fill lab Markdown tokens from allowlisted official URLs, then neutralize.

    ``LAB_TOKEN_REPAIR=0`` leaves the text. A failure returns the original
    text and an error flag so the lab is still saved.
    """
    original = texto or ""
    vacio = {"filled": 0, "neutralized": 0, "placeholders": []}
    if os.environ.get("LAB_TOKEN_REPAIR", "1") == "0":
        return original, vacio
    try:
        catalogo = construir_catalogo(course_meta or {}, plan or {}, labs or {})
        org = str((course_meta or {}).get("organization") or "").strip()
        if org:
            catalogo["organization"] = org
        permitidas = _urls_de_catalogo()
        if catalogo.get("official_url") not in permitidas:
            catalogo["official_url"] = ""
        catalogo["repo_url"] = ""
        for ficha in (catalogo.get("software") or {}).values():
            if isinstance(ficha, dict) and ficha.get("source") not in permitidas:
                ficha["source"] = ""
        catalogo["idioma_neutro"] = idioma_de_texto(
            original, (course_meta or {}).get("language") or (course_meta or {}).get("idioma") or ""
        )
        nuevo, sin_relleno, rellenos = reemplazar_texto(original, catalogo)
        return nuevo, {
            "filled": len(rellenos),
            "neutralized": len(sin_relleno),
            "placeholders": list(sin_relleno),
        }
    except Exception:
        return original, {**vacio, "error": True}


def sanear_plan_maestro(
    plan: dict,
    course_meta: Optional[dict] = None,
    labs: Optional[dict] = None,
) -> tuple:
    """Fill template tokens in the lab master plan, then neutralize the rest.

    Returns the plan and a quality warning when any token was neutralized.
    A failure must be caught by the caller so planning still saves the plan.
    """
    catalogo = construir_catalogo(course_meta or {}, plan or {}, labs or {})
    saneado, neutralizados, rellenos = reemplazar_objeto(plan or {}, catalogo)
    if not isinstance(saneado, dict):
        saneado = {}
    saneado["template_tokens"] = {
        "filled": len(rellenos),
        "neutralized": len(neutralizados),
        "placeholders": list(neutralizados),
    }
    hallazgo = None
    if neutralizados:
        hallazgo = {
            "step": "InvokeLabPlanner",
            "severity": "warning",
            "deliverable": "",
            "error": mensaje_de_tokens(
                neutralizados,
                len(rellenos),
                paso="plan de laboratorios / lab master plan",
            ),
            "tokens_filled": len(rellenos),
            "tokens_neutralized": len(neutralizados),
        }
    return saneado, hallazgo
