"""Benchmark de calidad de laboratorios contra LPI-010 (informe 15/10/2026, punto 9).

El informe toma «260302 LINUX-ESSENTIALS LPI-010» como referencia: un temario técnico
bien definido dio laboratorios casi listos. Este script mide cualquier curso con las
mismas métricas y lo compara con las bandas sacadas de esos laboratorios
(``benchmarks/lpi010_reference.json``). No regenera nada y solo lee.

Métricas por laboratorio (con las mismas funciones que usa el pipeline):

- ``secciones``: fracción de las 11 secciones de LPI-010 presentes (Metadatos …
  Recursos Adicionales).
- ``marcadores``: huecos sin rellenar ([INSERTAR …], [ENLACE], TODO, XXX…).
- ``dependencias``: menciones de **alta** confianza a laboratorios anteriores (B9).
- ``salidas_ia_exactas``: salidas de IA exigidas al pie de la letra, alta (B11);
  solo cuenta en laboratorios asistidos por IA.
- ``duracion_ok``: duración declarada coherente con la carga de trabajo (B6).
- ``verificaciones_por_paso``: «Salida/Resultado esperado» y «verifica» por paso.
- ``palabras_por_minuto``: palabras de prosa (sin bloques de código) por minuto. El tope
  de la banda crece con ``palabras_fijas / duración`` para laboratorios cortos.

Uso:

    python benchmark_calidad.py --dir <carpeta del proyecto con labguide/>
    python benchmark_calidad.py --s3 "<proyecto>" [--bucket …] [--profile Netec]
    python benchmark_calidad.py --dir <carpeta> --generar-referencia <salida.json>

Sale con código 1 si alguna métrica obligatoria queda fuera de banda.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "lambda", "strands_lab_writer"))

import referent_check as rc  # noqa: E402

REFERENCIA_POR_DEFECTO = os.path.join(_HERE, "benchmarks", "lpi010_reference.json")

SECCIONES_DE_REFERENCIA = [
    "Metadatos", "Descripción General", "Objetivos de Aprendizaje", "Prerrequisitos",
    "Entorno de Laboratorio", "Instrucciones Paso a Paso", "Validación y Pruebas",
    "Solución de Problemas", "Limpieza", "Resumen", "Recursos Adicionales",
]
# Equivalentes en inglés para cursos en ese idioma.
_SECCIONES_EN = [
    "Metadata", "Overview", "Learning Objectives", "Prerequisites", "Lab Environment",
    "Step-by-Step Instructions", "Validation", "Troubleshooting", "Cleanup", "Summary",
    "Additional Resources",
]

# «todo» es una palabra en español: TODO/TBD/XXX solo cuentan en mayúsculas y como
# marca («TODO:», «XXX»), los corchetes solo con palabras de hueco y las plantillas
# como {{variable}} (no «<< 'EOF'», que es un heredoc de bash).
_HUECO_RE = re.compile(
    r"(?i:\[(?:INSERTAR|COMPLETAR|PENDIENTE|PLACEHOLDER|TODO|TBD|ENLACE|URL|LINK|NOMBRE|INSERT)[^\]]*\])"
)
_MARCADOR_RE = re.compile(
    _HUECO_RE.pattern + r"|\b(?:TODO|TBD|FIXME)\s*:|\bXXX\b|\{\{\s*[\w.]+\s*\}\}"
)
# Code is not prose: «docker ps --format '{{.Id}}'» is a Go template and «# TODO:»
# can be part of a sample file (Docker desde cero, 23/12/2026: 13 false markers).
# Inside fenced blocks and inline code only a bracketed fill-in word counts.
_BLOQUE_O_SPAN_RE = re.compile(r"(?ms)^[ \t]*(```|~~~).*?^[ \t]*\1[ \t]*$|`[^`\n]+`")
_VERIFICACION_RE = re.compile(r"(?i)salida esperada|resultado esperado|expected output|expected result|verific")
_CODIGO_RE = re.compile(r"```.*?```", re.S)


def contar_marcadores(md: str) -> int:
    """Unfilled blanks: any marker in prose, only bracketed fill-ins inside code."""
    en_codigo = sum(len(_HUECO_RE.findall(m.group(0))) for m in _BLOQUE_O_SPAN_RE.finditer(md))
    return len(_MARCADOR_RE.findall(_BLOQUE_O_SPAN_RE.sub(" ", md))) + en_codigo


def _secciones_presentes(md: str) -> list[str]:
    titulos = [rc.normalizar(t) for t in re.findall(r"(?m)^##\s+(.+?)\s*$", md)]
    presentes = []
    for es, en in zip(SECCIONES_DE_REFERENCIA, _SECCIONES_EN):
        claves = (rc.normalizar(es), rc.normalizar(en))
        if any(any(t.lstrip("0123456789. ").startswith(c) for c in claves) for t in titulos):
            presentes.append(es)
    return presentes


def metricas_de_laboratorio(md: str, lab_id: str, posicion: int, orden: list[str],
                            duracion_plan=None, asistido: bool = False) -> dict:
    duracion = rc.duracion_declarada(md) or duracion_plan
    carga = rc.carga_de_laboratorio(md)
    pasos = max(1, carga.get("pasos") or 0)
    prosa = len(re.findall(r"\w+", _CODIGO_RE.sub(" ", md)))
    presentes = _secciones_presentes(md)
    salidas_ia = [s for s in rc.salidas_exactas_de_ia(md) if s.get("confianza") == "alta"] if asistido else []
    return {
        "lab_id": lab_id,
        "duracion_min": duracion,
        "secciones": round(len(presentes) / len(SECCIONES_DE_REFERENCIA), 3),
        "secciones_faltantes": [s for s in SECCIONES_DE_REFERENCIA if s not in presentes],
        "marcadores": contar_marcadores(md),
        "dependencias": len([r for r in rc.referencias_a_labs_anteriores(md, posicion, orden)
                             if r.get("confianza") == "alta"]),
        "salidas_ia_exactas": len(salidas_ia),
        "duracion_ok": bool(rc.auditar_duracion(md, duracion_plan or duracion)["ok"]),
        "pasos": carga.get("pasos") or 0,
        "verificaciones_por_paso": round(len(_VERIFICACION_RE.findall(md)) / pasos, 2),
        "palabras_por_minuto": round(prosa / duracion, 1) if duracion else None,
    }


def _lab_id_de_archivo(nombre: str) -> str:
    m = re.search(r"lab-(\d{2}-\d{2}-\d{2})", nombre)
    return m.group(1) if m else os.path.splitext(nombre)[0]


def medir_proyecto(labs: dict[str, str], plan: dict | None = None) -> list[dict]:
    """``labs``: {nombre de archivo: markdown}. ``plan``: lab-master-plan.json."""
    planes = {p.get("lab_id"): p for p in (plan or {}).get("lab_plans", [])}
    nombres = sorted(labs)
    orden = [_lab_id_de_archivo(n) for n in nombres]
    resultado = []
    for i, nombre in enumerate(nombres):
        lab_id = orden[i]
        lab_plan = planes.get(lab_id) or {}
        resultado.append(metricas_de_laboratorio(
            labs[nombre], lab_id, i, orden,
            duracion_plan=lab_plan.get("estimated_duration"),
            asistido=rc.es_laboratorio_asistido(lab_plan) if lab_plan else False,
        ))
    return resultado


def umbrales_desde(metricas: list[dict]) -> dict:
    """Bandas de la referencia. Las obligatorias exigen lo que LPI-010 cumple en todos
    sus labs; las orientativas dejan margen (la mitad de su mínimo, ±40 % en palabras)."""
    ppm = [m["palabras_por_minuto"] for m in metricas if m["palabras_por_minuto"]]
    vpp = [m["verificaciones_por_paso"] for m in metricas]
    return {
        "obligatorias": {
            "secciones": {"min": min(m["secciones"] for m in metricas)},
            "marcadores": {"max": max(m["marcadores"] for m in metricas)},
            "dependencias": {"max": max(m["dependencias"] for m in metricas)},
            "salidas_ia_exactas": {"max": 0},
            "duracion_ok": {"igual": True},
        },
        "orientativas": {
            "verificaciones_por_paso": {"min": round(min(vpp) / 2, 2)},
            "palabras_por_minuto": {"min": round(min(ppm) * 0.6, 1), "max": round(max(ppm) * 1.4, 1)},
        },
    }


def _cumple(valor, banda: dict) -> bool:
    if valor is None:
        return True
    if "igual" in banda and valor != banda["igual"]:
        return False
    if "min" in banda and valor < banda["min"]:
        return False
    if "max" in banda and valor > banda["max"]:
        return False
    return True


# Palabras que cualquier laboratorio completo necesita (metadatos, objetivos, entorno,
# validación, solución de problemas, limpieza, resumen, recursos), sea cual sea su
# duración. Es el mismo piso que aplica el escritor (LAB_READING_MIN_WORDS).
_PALABRAS_FIJAS_POR_DEFECTO = 500


def palabras_fijas_de_laboratorio() -> int:
    """``BENCH_LAB_FIXED_WORDS`` (o ``LAB_READING_MIN_WORDS``); 0 desactiva el escalado."""
    for nombre in ("BENCH_LAB_FIXED_WORDS", "LAB_READING_MIN_WORDS"):
        valor = os.environ.get(nombre)
        if valor not in (None, ""):
            try:
                return max(0, int(valor))
            except ValueError:
                pass
    return _PALABRAS_FIJAS_POR_DEFECTO


def banda_de_lectura(banda: dict, duracion) -> dict:
    """Banda de palabras/min escalada a la duración del laboratorio.

    Los laboratorios de LPI-010 duran 210–252 minutos, así que su banda no incluye
    la parte fija que todo laboratorio lleva. El tope pasa a ser
    ``max_referencia + palabras_fijas / duración``: en 4 horas apenas cambia y en
    6 minutos admite un laboratorio completo. El mínimo no se toca.
    """
    fijas = palabras_fijas_de_laboratorio()
    if not duracion or "max" not in banda or fijas <= 0:
        return dict(banda)
    return {**banda, "max": round(banda["max"] + fijas / float(duracion), 1)}


def comparar(metricas: list[dict], referencia: dict) -> dict:
    umbrales = referencia["umbrales"]
    labs = []
    fallos = avisos = 0
    for m in metricas:
        fuera = [k for k, b in umbrales["obligatorias"].items() if not _cumple(m.get(k), b)]
        bandas = dict(umbrales["orientativas"])
        if "palabras_por_minuto" in bandas:
            bandas["palabras_por_minuto"] = banda_de_lectura(
                bandas["palabras_por_minuto"], m.get("duracion_min")
            )
        orientativas = [k for k, b in bandas.items() if not _cumple(m.get(k), b)]
        fallos += len(fuera)
        avisos += len(orientativas)
        labs.append({
            **m,
            "palabras_por_minuto_max": (bandas.get("palabras_por_minuto") or {}).get("max"),
            "fuera_de_banda": fuera,
            "avisos": orientativas,
        })
    return {
        "referencia": referencia.get("proyecto"),
        "labs": labs,
        "resumen": {
            "laboratorios": len(labs),
            "labs_en_banda": sum(1 for l in labs if not l["fuera_de_banda"]),
            "fallos": fallos,
            "avisos": avisos,
            "ok": fallos == 0,
        },
    }


def informe_markdown(comparacion: dict) -> str:
    filas = [
        f"# Benchmark contra {comparacion['referencia']}",
        "",
        "| Lab | Secciones | Marcadores | Dependencias | Salidas IA exactas | Duración | Verif./paso | Palabras/min (tope) | Fuera de banda | Avisos |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for l in comparacion["labs"]:
        filas.append(
            f"| {l['lab_id']} | {l['secciones']:.0%} | {l['marcadores']} | {l['dependencias']} | "
            f"{l['salidas_ia_exactas']} | {'sí' if l['duracion_ok'] else 'no'} | {l['verificaciones_por_paso']} | "
            f"{l['palabras_por_minuto'] if l['palabras_por_minuto'] is not None else '—'}"
            f"{' (' + str(l['palabras_por_minuto_max']) + ')' if l.get('palabras_por_minuto_max') else ''} | "
            f"{', '.join(l['fuera_de_banda']) or '—'} | {', '.join(l['avisos']) or '—'} |"
        )
    r = comparacion["resumen"]
    filas += ["", f"**{r['labs_en_banda']}/{r['laboratorios']}** laboratorios en banda; "
                  f"{r['fallos']} fallo(s), {r['avisos']} aviso(s)."]
    return "\n".join(filas) + "\n"


# --------------------------------------------------------------------------- #
# Carga
# --------------------------------------------------------------------------- #

def cargar_de_carpeta(carpeta: str):
    base = os.path.join(carpeta, "labguide")
    labs = {}
    for nombre in sorted(os.listdir(base)):
        if nombre.startswith("lab-") and nombre.endswith(".md"):
            with open(os.path.join(base, nombre), encoding="utf-8") as fh:
                labs[nombre] = fh.read()
    plan = None
    ruta_plan = os.path.join(base, "lab-master-plan.json")
    if os.path.exists(ruta_plan):
        with open(ruta_plan, encoding="utf-8") as fh:
            plan = json.load(fh)
    return labs, plan


def cargar_de_s3(proyecto: str, bucket: str, perfil: str | None):
    import boto3  # solo lectura: list_objects_v2 y get_object

    sesion = boto3.Session(profile_name=perfil) if perfil else boto3.Session()
    s3 = sesion.client("s3")
    prefijo = f"{proyecto.rstrip('/')}/labguide/"
    labs, plan = {}, None
    for pagina in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefijo):
        for obj in pagina.get("Contents", []):
            clave = obj["Key"]
            nombre = clave[len(prefijo):]
            if "/" in nombre:
                continue  # inputs/ y demás subcarpetas
            if nombre.startswith("lab-") and nombre.endswith(".md"):
                labs[nombre] = s3.get_object(Bucket=bucket, Key=clave)["Body"].read().decode("utf-8")
            elif nombre == "lab-master-plan.json":
                plan = json.loads(s3.get_object(Bucket=bucket, Key=clave)["Body"].read())
    return labs, plan


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    fuente = p.add_mutually_exclusive_group(required=True)
    fuente.add_argument("--dir", help="carpeta local del proyecto (con labguide/)")
    fuente.add_argument("--s3", help="carpeta del proyecto en el bucket")
    p.add_argument("--bucket", default="crewai-course-artifacts")
    p.add_argument("--profile", default=os.environ.get("AWS_PROFILE", "Netec"))
    p.add_argument("--referencia", default=REFERENCIA_POR_DEFECTO)
    p.add_argument("--generar-referencia", metavar="SALIDA",
                   help="escribe una referencia nueva con las métricas de este proyecto")
    p.add_argument("--json", metavar="SALIDA", help="guarda la comparación en JSON")
    args = p.parse_args(argv)

    if args.dir:
        labs, plan = cargar_de_carpeta(args.dir)
        proyecto = os.path.basename(os.path.normpath(args.dir))
    else:
        labs, plan = cargar_de_s3(args.s3, args.bucket, args.profile)
        proyecto = args.s3
    if not labs:
        print("No hay laboratorios (labguide/lab-*.md) en el proyecto.", file=sys.stderr)
        return 2
    metricas = medir_proyecto(labs, plan)

    if args.generar_referencia:
        referencia = {
            "proyecto": proyecto,
            "generada": date.today().isoformat(),
            "laboratorios": metricas,
            "umbrales": umbrales_desde(metricas),
        }
        with open(args.generar_referencia, "w", encoding="utf-8") as fh:
            json.dump(referencia, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        print(f"Referencia escrita en {args.generar_referencia} ({len(metricas)} laboratorios).")
        return 0

    with open(args.referencia, encoding="utf-8") as fh:
        referencia = json.load(fh)
    comparacion = comparar(metricas, referencia)
    print(informe_markdown(comparacion))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(comparacion, fh, indent=2, ensure_ascii=False)
    return 0 if comparacion["resumen"]["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
