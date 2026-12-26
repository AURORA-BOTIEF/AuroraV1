"""B12: cada archivo que un laboratorio nombra viene con sus datos o lo crea el alumno.

Decisión del usuario (26/12/2026). Hasta ahora B1 daba por bueno un archivo si
cerca de su nombre había cualquier marca de creación, así que «Abra
``Generacion_demo.xlsx``» en la preparación del instructor, o una nota suelta del
anexo, llegaban al alumno sin datos ni paso que los produjera.

Un archivo nombrado en la prosa tiene origen si:

- el anexo lo titula («#### Archivo «ventas.xlsx»») y debajo hay contenido, o
- un comando lo crea (``cat >``, ``tee``, ``touch``, ``Out-File``…), o
- un paso lo crea o lo guarda diciendo con qué: contenido, tabla, fuente u origen.

Lo que falte se pide al modelo una sola vez con el borrador ya aceptado, y lo que
aun así quede es una advertencia media: nunca retiene el laboratorio.
``LAB_NAMED_FILES=0`` apaga la regla, la auditoría y esa llamada.
"""

import os
import re

from referent_check import (
    _BIBLIOTECAS_JS,
    _FICHERO_RE,
    _MARCADORES_AUSENCIA_RE,
    _MARCAS_ANDAMIAJE,
    _bloques_cercados,
    canonico,
    extraer_referentes,
    normalizar,
)

VERIFICACION = "B12"
MAX_ARCHIVOS = 8


def activo() -> bool:
    return os.environ.get("LAB_NAMED_FILES", "1").strip().lower() not in ("0", "false", "no", "off")


def regla_para_prompt(etiqueta_anexo: str) -> str:
    """Regla que acompaña a la práctica autocontenida del prompt."""
    if not activo():
        return ""
    return f"""NAMED FILES (HARD REQUIREMENT, demonstrations included):
Every file this lab names must come from one of these two places:
1. Included with its data: under "{etiqueta_anexo}", one heading per file with its exact name (#### «ventas.xlsx») and the full content right below it (a table for a workbook, a code block for text, CSV or code).
2. Created by the student (or by the instructor in a demonstration) in a clear numbered step that says how and with what content: "Create `notes.docx`, paste the table from the annex and save it", or the command that writes it.
A file that appears only in "open", "use" or "attach" is an error. If the lab needs an editable copy of a file, a step creates the copy. If a file name is not needed, describe the document without naming a file.
"""


# --------------------------------------------------------------------------- #
# Auditoría
# --------------------------------------------------------------------------- #

_ANEXO_H_RE = re.compile(
    r"(?im)^(#{1,3})\s+[^\n]*\b(?:anexo|ap[eé]ndice|annex|appendix|datos ficticios|fictitious data)\b[^\n]*$"
)
_ENCABEZADO_RE = re.compile(r"^#{1,6}\s+")
_ITEM_RE = re.compile(r"^\s{0,3}(?:\d+[.)]|[-*+])\s+")
_FILA_RE = re.compile(r"^\s*\|.*\|\s*$")

# Guardar, exportar o descargar ya dice de dónde sale el archivo.
_VERBO_GUARDAR_RE = re.compile(
    r"\b(?:guard(?:a|ar|e|elo|arlo|alo|aras|ara)|export(?:a|ar|e|elo)|descarg(?:a|ar|elo|alo)|descargue(?:lo)?"
    r"|renombr(?:a|ar|e|elo)|nombr(?:alo|elo)|copi(?:a|ar|e)|duplic(?:a|ar)|duplique|gener(?:a|ar|e|ara)"
    r"|sav(?:e|ing)|export|download|rename|copy|duplicate|generate[sd]?)\b"
)
# Crear exige además contenido u origen.
_VERBO_CREAR_RE = re.compile(
    r"\b(?:cre(?:a|ar|e|elo|alo|arlo|aras|ara)|escrib(?:a|e|ir)|elabor(?:a|e|ar)|prepar(?:a|e|ar)|constru(?:ya|ye|ir)"
    r"|create|write|prepare|build)\b"
)
_CON_QUE_RE = re.compile(
    r"\b(?:contenido|datos|tabla|filas|columnas|texto|codigo|siguientes?|anexo|apendice|vaci[oa]|en blanco|nuev[oa]"
    r"|a partir de|desde|respuesta|plantilla|pega|pegue|pegar|copie|copia|lineas?|salidas?|resultados?"
    r"|anot[ae]|agreg(?:a|ue)|anad[ae]|registr[ae]|inclu(?:ye|ya)"
    r"|content|contents|data|table|rows|columns|text|code|following|annex|appendix|blank|empty|new|from"
    r"|response|template|paste|lines?|outputs?|results?|add|record|include)\b"
)
_NEGADO_RE = re.compile(r"\b(?:no|sin|never|not|without|nunca)\s+(?:\w+\s+)?$")

_COMANDO_CREA_RE = re.compile(
    r"(?:>{1,2}\s*[\"']?|\btee\s+(?:-a\s+)?[\"']?|\btouch\s+[^\n|;&]*"
    r"|\b(?:out-file|set-content|add-content|new-item|export-csv|export-excel|copy-item|move-item)\b[^\n|;]*"
    r"|-outfile\s+[\"']?|--output[= ]\s*[\"']?|(?<![\w-])-o\s+[\"']?"
    r"|\b(?:nano|vim?|notepad|code)\s+[\"']?"
    r"|\b(?:cp|mv|copy|move)\s+[^\n|;&]*\s[\"']?"
    r"|(?:to_csv|to_excel|to_json|to_parquet|savefig|write_text|\bsave)\s*\([^\n)]*"
    r"|\bopen\s*\(\s*[\"'])[\w./\\~$-]*$",
    re.IGNORECASE,
)

_RUTA_DE_SISTEMA_RE = re.compile(
    r"^/(?:etc|usr|var|opt|proc|sys|lib|bin|sbin|app|srv|dev|run|root|docker-entrypoint)", re.IGNORECASE
)
_NO_ES_ARCHIVO = frozenset(
    {"node.js", "next.js", "vue.js", "react.js", "nuxt.js", "express.js", "three.js", "d3.js", "chart.js", "nest.js"}
)


def _nombre(valor: str) -> str:
    return re.split(r"[\\/]", (valor or "").rstrip("\\/"))[-1].strip()


def _tramo_del_anexo(lineas: list) -> tuple:
    """(inicio, fin) en líneas del anexo; (n, n) si no hay."""
    texto = "\n".join(lineas)
    m = _ANEXO_H_RE.search(texto)
    if not m:
        return len(lineas), len(lineas)
    inicio = texto.count("\n", 0, m.start())
    nivel = len(m.group(1))
    for i in range(inicio + 1, len(lineas)):
        h = re.match(r"^(#{1,6})\s", lineas[i])
        if h and len(h.group(1)) <= nivel and not (nivel == 3 and _FICHERO_RE.search(lineas[i])):
            # El anexo automático titula sus archivos con ### bajo un ##.
            return inicio, i
    return inicio, len(lineas)


def _es_titulo_de_archivo(linea: str) -> bool:
    limpia = linea.strip()
    if _ENCABEZADO_RE.match(limpia):
        return True
    return bool(re.match(r"^(?:[-*+]\s+)?\*\*[^*]+\*\*[^.]{0,60}$", limpia))


def _hay_contenido(lineas: list, desde: int, hasta: int) -> bool:
    """Una tabla con datos, un bloque con algo dentro o texto propio."""
    filas = 0
    prosa = 0
    en_bloque = False
    for i in range(desde, hasta):
        linea = lineas[i]
        if linea.lstrip().startswith("```"):
            en_bloque = not en_bloque
            continue
        if en_bloque:
            if linea.strip():
                return True
            continue
        if _es_titulo_de_archivo(linea) and _ENCABEZADO_RE.match(linea.strip()):
            break
        if _FILA_RE.match(linea):
            filas += 1
            if filas >= 3:  # cabecera, separador y una fila
                return True
        elif linea.strip():
            prosa += len(linea.strip())
    return prosa >= 80


def _con_origen_en_comando(texto: str, nombre: str) -> bool:
    for inicio, fin in _bloques_cercados(texto):
        bloque = texto[inicio:fin]
        for m in re.finditer(re.escape(nombre) + r"(?![\w])", bloque, re.IGNORECASE):
            linea = bloque[bloque.rfind("\n", 0, m.start()) + 1:m.start()]
            if _COMANDO_CREA_RE.search(linea):
                return True
    # Un comando corto también puede ir en línea: `touch notas.txt`.
    for m in re.finditer(r"`([^`\n]+)`", texto):
        posicion = m.group(1).lower().find(nombre.lower())
        if posicion > 0 and _COMANDO_CREA_RE.search(m.group(1)[:posicion]):
            return True
    # O en su propia línea sin cerca: «cat > ventas.csv».
    for linea in texto.split("\n"):
        posicion = linea.lower().find(nombre.lower())
        if posicion > 0 and re.match(r"\s*(?:\$\s*)?(?:cat|echo|printf|tee|touch)\s", linea) \
                and _COMANDO_CREA_RE.search(linea[:posicion]):
            return True
    return False


def _bloque_de(lineas: list, i: int, limite: int) -> tuple:
    """Tramo de líneas del punto que contiene ``i``: su texto y lo que cuelga de él."""
    inicio = i
    while inicio > 0 and not _ITEM_RE.match(lineas[inicio]) and lineas[inicio - 1].strip() \
            and not _ENCABEZADO_RE.match(lineas[inicio - 1]):
        inicio -= 1
    fin = i + 1
    en_bloque = False
    while fin < limite:
        linea = lineas[fin]
        if linea.lstrip().startswith("```"):
            en_bloque = not en_bloque
        elif not en_bloque and (_ENCABEZADO_RE.match(linea) or _ITEM_RE.match(linea)):
            break
        fin += 1
    return inicio, fin


def _lo_crea_un_paso(lineas: list, prosa: list, i: int, nombre: str, limite: int, en_anexo: bool = False) -> bool:
    inicio, fin = _bloque_de(lineas, i, limite)
    punto = normalizar(" ".join(prosa[inicio:fin]))
    nombre_norm = normalizar(nombre)
    cuelga = _hay_contenido(lineas, i + 1, fin)
    for m in re.finditer(re.escape(nombre_norm), punto):
        antes = punto[max(0, m.start() - 160):m.start()]
        despues = punto[m.end():m.end() + 160]
        for patron, basta in ((_VERBO_GUARDAR_RE, True), (_VERBO_CREAR_RE, False)):
            for verbo in list(patron.finditer(antes)) + list(patron.finditer(despues[:80])):
                origen = antes if verbo.string is antes else despues
                if _NEGADO_RE.search(origen[:verbo.start()]):
                    continue
                if (basta and not en_anexo) or cuelga or _CON_QUE_RE.search(punto):
                    return True
    return False


def archivos_sin_origen(laboratorio_md: str, declarados: str = "") -> list:
    """Archivos nombrados en la prosa sin datos en el anexo ni paso que los cree.

    ``declarados`` es el texto del temario y del manual: un archivo que ellos
    entregan se devuelve con ``del_curso=True`` porque no se le inventan datos.
    """
    texto = (laboratorio_md or "").replace("\r\n", "\n")
    if not texto.strip():
        return []
    lineas = texto.split("\n")
    # Prosa con las mismas líneas: los bloques de código quedan en blanco.
    prosa_texto = list(texto)
    for inicio, fin in _bloques_cercados(texto):
        for k in range(inicio, min(fin, len(prosa_texto))):
            if prosa_texto[k] != "\n":
                prosa_texto[k] = " "
    prosa = "".join(prosa_texto).split("\n")
    anexo_ini, anexo_fin = _tramo_del_anexo(lineas)
    andamiaje = any(m in canonico(texto) for m in _MARCAS_ANDAMIAJE)
    declarados_norm = canonico(declarados or "")

    apariciones: dict = {}
    # En texto plano: los acentos graves y comillas no cambian el nombre.
    for referente in extraer_referentes("\n".join(prosa), deduplicar=False):
        valor = referente["valor"]
        nombre = _nombre(valor)
        if not _FICHERO_RE.fullmatch(nombre):
            continue
        if nombre.lower() in _NO_ES_ARCHIVO or nombre.lower() in _BIBLIOTECAS_JS:
            continue
        if _RUTA_DE_SISTEMA_RE.match(valor):
            continue
        clave = canonico(nombre)
        linea = "\n".join(prosa)[:referente["inicio"]].count("\n")
        apariciones.setdefault(clave, {"nombre": nombre, "lineas": []})["lineas"].append(linea)

    faltan = []
    for clave, dato in apariciones.items():
        nombre = dato["nombre"]
        utiles = [
            i for i in dato["lineas"] if not _MARCADORES_AUSENCIA_RE.search(normalizar(prosa[i]))
        ]
        if not utiles:
            continue
        titulado = any(
            anexo_ini <= i < anexo_fin
            and _es_titulo_de_archivo(lineas[i])
            and _hay_contenido(lineas, i + 1, anexo_fin)
            for i in utiles
        )
        if titulado or _con_origen_en_comando(texto, nombre):
            continue
        if any(
            # En el anexo solo vale si dice con qué datos («Cree X con esta tabla»).
            _lo_crea_un_paso(lineas, prosa, i, nombre, len(lineas), anexo_ini <= i < anexo_fin)
            for i in utiles
        ):
            continue
        if andamiaje and nombre.rsplit(".", 1)[-1].lower() in ("json", "js", "ts", "html", "css", "yaml", "yml", "xml"):
            continue
        faltan.append(
            {
                "nombre": nombre,
                "linea": lineas[utiles[0]].strip()[:240],
                "del_curso": bool(clave and clave in declarados_norm),
            }
        )
    return faltan


def hallazgos_de_archivos(faltan: list) -> list:
    """Advertencias medias para el informe. Los que nombra el temario o el manual van
    aparte (``archivos_del_curso``): los entrega el curso y no se les inventan datos."""
    return [
        {
            "verificacion": VERIFICACION,
            "tipo": "archivo_sin_origen",
            "inicio": 0,
            "confianza": "media",
            "valor": (
                f"{archivo['nombre']}: la guía lo nombra sin incluir sus datos ni el paso que lo crea. / "
                f"{archivo['nombre']}: named without its data or a step that creates it."
            ),
        }
        for archivo in faltan or ()
        if not archivo.get("del_curso")
    ]


def mensaje_de_archivos(faltan: list) -> str:
    """Se añade a un reintento que ya ocurre por otro motivo; no provoca uno propio."""
    nombres = [a["nombre"] for a in faltan or () if not a.get("del_curso")][:MAX_ARCHIVOS]
    if not nombres:
        return ""
    return (
        "La guía nombra estos archivos sin incluir sus datos ni crearlos en un paso. Para cada uno, "
        "ponga su contenido completo en el anexo bajo un encabezado con su nombre exacto, o añada el "
        "paso numerado que lo crea y diga con qué contenido:\n"
        + "\n".join(f"- «{n}»" for n in nombres)
    )


# --------------------------------------------------------------------------- #
# Completar lo que falta (una llamada al modelo, con el borrador ya aceptado)
# --------------------------------------------------------------------------- #

_BLOQUE_RESPUESTA_RE = re.compile(
    r"---FILE:\s*(?P<nombre>[^\n]+?)\s*---\s*\n\s*MODE:\s*(?P<modo>ANNEX|STEP)\s*\n(?P<cuerpo>.*?)(?=\n---FILE:|\n---END---|\Z)",
    re.DOTALL | re.IGNORECASE,
)


def prompt_para_completar(laboratorio_md: str, nombres: list, idioma: str) -> str:
    lista = "\n".join(f"- {n}" for n in nombres[:MAX_ARCHIVOS])
    return f"""A lab guide names these files, but it neither includes their data nor has a step that creates them:
{lista}

Read the lab guide and give, for each file, ONE of these two answers:
- MODE: ANNEX when the student needs it as an input and its data is nowhere in the guide. Write the complete fictitious content: a Markdown table (header plus 4 to 8 rows) for a workbook or CSV, a fenced code block for text, code, JSON or mail, short plain paragraphs for a document. Use the same organizations, places, columns, dates and figures the guide already uses, so every step and expected result still holds.
- MODE: STEP when the file is produced during the activity, or when its data is already in the guide under another title. Write one or two sentences, in the voice of the guide, that say how to create the file and with what content (name the exact table or text to copy), and include the exact file name.

Rules: write in {idioma}. Do not name any other file. No headings, no comments about these instructions, no products or tools the guide does not use.

Answer only in this format, one block per file:
---FILE: exact_name.ext---
MODE: ANNEX or STEP
content
---END---

LAB GUIDE:
{laboratorio_md}
"""


def aplicar_completados(laboratorio_md: str, respuesta: str, nombres: list, en_espanol: bool = True) -> tuple:
    """Inserta la respuesta del modelo. Devuelve ``(markdown, [nombres completados])``."""
    if not isinstance(respuesta, str):
        return laboratorio_md, []
    pedidos = {n.lower(): n for n in nombres}
    texto = laboratorio_md or ""
    hechos = []
    for m in _BLOQUE_RESPUESTA_RE.finditer(respuesta.replace("\r\n", "\n")):
        nombre = pedidos.pop(m.group("nombre").strip(" `«»\"'").lower(), None)
        cuerpo = re.sub(r"\n---END---.*\Z", "", m.group("cuerpo"), flags=re.DOTALL).strip()
        if not nombre or not cuerpo or cuerpo.count("```") % 2:
            continue
        otros = {
            canonico(f.group(0)) for f in _FICHERO_RE.finditer(cuerpo)
        } - {canonico(nombre)}
        if any(o not in canonico(texto) for o in otros):
            continue  # arreglar un archivo no puede traer otro nuevo
        if m.group("modo").upper() == "ANNEX":
            nuevo = _insertar_en_anexo(texto, nombre, cuerpo, en_espanol)
        else:
            nuevo = _insertar_en_paso(texto, nombre, cuerpo)
            if nuevo == texto and _hay_contenido(cuerpo.split("\n"), 0, cuerpo.count("\n") + 1):
                # Un paso con tabla o código no cabe en una frase: va al anexo.
                nuevo = _insertar_en_anexo(texto, nombre, cuerpo, en_espanol)
        if nuevo != texto:
            texto = nuevo
            hechos.append(nombre)
    return texto, hechos


def _insertar_en_anexo(texto: str, nombre: str, cuerpo: str, en_espanol: bool) -> str:
    # Un encabezado dentro del contenido partiría la guía.
    cuerpo = re.sub(r"(?m)^#{1,6}\s+(.+)$", r"**\1**", cuerpo) if "```" not in cuerpo else cuerpo
    lineas = texto.split("\n")
    inicio, fin = _tramo_del_anexo(lineas)
    # La sección de relleno automático de este archivo, si existe, se sustituye.
    for i in range(inicio, fin):
        if lineas[i].strip() == f"### {nombre}":
            j = i + 1
            en_bloque = False
            while j < fin:
                if lineas[j].lstrip().startswith("```"):
                    en_bloque = not en_bloque
                elif not en_bloque and _ENCABEZADO_RE.match(lineas[j]):
                    break
                j += 1
            return "\n".join(lineas[:i] + _seccion(nombre, cuerpo, en_espanol, "###") + lineas[j:])
    if inicio == fin:
        titulo = "## Anexo (datos ficticios)" if en_espanol else "## Annex (fictitious data)"
        return texto.rstrip() + "\n\n" + titulo + "\n\n" + "\n".join(_seccion(nombre, cuerpo, en_espanol, "####"))
    previas = lineas[:fin]
    while previas and not previas[-1].strip():
        previas.pop()
    return "\n".join(previas + [""] + _seccion(nombre, cuerpo, en_espanol, "####") + lineas[fin:])


def _seccion(nombre: str, cuerpo: str, en_espanol: bool, nivel: str) -> list:
    intro = (
        "Datos ficticios. Guarde este contenido con ese nombre antes de empezar."
        if en_espanol
        else "Fictitious data. Save this content under that name before you start."
    )
    return [f"{nivel} «{nombre}»", "", intro, "", *cuerpo.split("\n"), ""]


def _insertar_en_paso(texto: str, nombre: str, cuerpo: str) -> str:
    """Pone la frase que crea el archivo donde la guía lo nombra por primera vez."""
    frase = " ".join(re.sub(r"^\s*(?:\d+[.)]|[-*+])\s+", "", l) for l in cuerpo.split("\n") if l.strip())
    if "```" in cuerpo or "|" in cuerpo or canonico(nombre) not in canonico(frase) or len(frase) > 600:
        return texto
    lineas = texto.split("\n")
    anexo_ini, anexo_fin = _tramo_del_anexo(lineas)
    en_bloque = False
    en_item = suelta = None
    for i, linea in enumerate(lineas):
        if linea.lstrip().startswith("```"):
            en_bloque = not en_bloque
            continue
        if (
            en_bloque
            or anexo_ini <= i < anexo_fin
            or nombre.lower() not in linea.lower()
            or _ENCABEZADO_RE.match(linea)
            or _FILA_RE.match(linea)
        ):
            continue
        if re.match(r"^\s*\d+[.)]\s+", linea):
            en_item = i
            break
        if suelta is None:
            suelta = i
    destino = en_item if en_item is not None else suelta
    if destino is None:
        return texto
    m = re.match(r"^(\s*(?:\d+[.)]|[-*+])\s+(?:\[[ xX]\]\s+)?|\s*(?:>\s*)?)(.*)$", lineas[destino])
    lineas[destino] = f"{m.group(1)}{frase.rstrip()} {m.group(2)}"
    return "\n".join(lineas)
