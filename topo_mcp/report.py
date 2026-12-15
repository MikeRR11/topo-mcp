"""H53: informe técnico de entrega (HTML autocontenido) y manifiesto, desde jobs.jsonl.

Reglas (criterios de la DT, con la enmienda 1):
- Nada se recalcula. Toda cifra sale de `result` o `params` del registro, con todos sus decimales (solo cambian el
  separador decimal y la agrupación de miles). De los archivos solo se lee la cabecera (CRS) y el sha256, y la cabecera
  solo se usa si el sha256 coincide con la huella vigente registrada.
- Productor de un archivo: el PRIMER trabajo que lo lista como salida. Huella vigente: la del ÚLTIMO trabajo que lo lista
  como salida (una compuesta puede actualizarlo, p. ej. process_terrain etiqueta el MDT; se declara en la fila).
- Cadena: los productores del linaje; los consumidores sin salidas (compute_volume) y las evaluaciones (check_accuracy,
  compare_surfaces, cross_sections) cuyas entradas están en el linaje; las compuestas que vuelven a listar salidas del
  linaje, como «resumen de» su hija. Todas las ejecuciones, rotuladas «ejecución i de N»; los make_report anteriores, no.
- Con include_paths=False, toda cadena pasa por el mismo saneado de rutas: relativa a la carpeta del proyecto, o solo
  el nombre si está fuera. El resto del texto queda literal.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import html
import json
import math
import ntpath
import os
import re
from datetime import datetime
from pathlib import Path, PurePath, PureWindowsPath
from typing import Any

from . import __version__
from .progress import norm_path
from .workspace import ToolError, parse_jobs

THIN = " "                                   # espacio fino entre grupos de miles
ANALYSIS_TOOLS = ("compute_volume", "check_accuracy", "compare_surfaces", "cross_sections")
RASTER_EXT = (".tif", ".tiff", ".vrt", ".img", ".asc")
CLOUD_EXT = (".las", ".laz")
KINDS = {".tif": "ráster GeoTIFF", ".tiff": "ráster GeoTIFF", ".vrt": "ráster VRT", ".img": "ráster", ".asc": "ráster ASCII",
         ".las": "nube LAS", ".laz": "nube LAZ", ".gpkg": "vector GeoPackage", ".shp": "vector Shapefile",
         ".dxf": "dibujo DXF", ".csv": "tabla CSV", ".png": "figura PNG", ".json": "JSON", ".txt": "texto",
         ".xml": "LandXML", ".html": "HTML", ".geojson": "vector GeoJSON"}
NO_CRS_FORMATS = (".csv", ".png", ".json", ".txt", ".dxf", ".html", ".xml")
NO_VERIFICABLE = "no verificable (la huella no coincide o no está registrada)"
FROM_FILE = "leído del archivo al generar el informe"
OUTSIDE = "fuera de la carpeta informada: no se lee"
LONG_TOKEN = re.compile(r"\S{25,}")        # O3: solo se parten los elementos largos sin espacios (sha256, rutas, ids)

# Resultados principales por herramienta (rutas con puntos dentro de `result`); las que no estén, se omiten. Si no
# queda ninguna, la tabla genérica con todos los escalares.
SUMMARY: dict[str, tuple[str, ...]] = {
    "create_surface": ("summary.resolution", "summary.size_px", "summary.crs", "summary.z_min", "summary.z_max",
                       "summary.z_mean", "summary.valid_cells", "summary.nodata_cells", "gap_control.measured_pct",
                       "gap_control.interpolated_pct", "gap_control.masked_pct", "gap_control.policy",
                       "gap_control.gaps_significant", "filled_cells", "tin_stability.unstable_pct"),
    "analyze_gaps": ("resolution", "policy", "measured_pct", "interpolated_pct", "masked_pct", "gaps_total",
                     "gaps_significant", "sampling_pct"),
    "refine_dtm": ("summary.mode", "summary.cells_changed", "summary.changed_pct", "summary.max_abs_change_m",
                   "summary.mean_abs_change_m", "summary.max_change_m", "summary.despike_threshold_m"),
    "classify_ground": ("parameters.method", "parameters.slope", "parameters.window", "parameters.threshold",
                        "parameters.scalar", "classes", "points_processed"),
    "make_contours": ("interval", "contours", "index_contours", "z_range", "smooth_sigma_px", "smooth_max_change_m",
                      "smooth_max_dev_m", "simplify_tolerance_m", "dropped_small_loops", "min_closed_length"),
    "compute_volume": ("reference", "base_perimetro.modelo", "base_perimetro.muestras", "base_perimetro.paso_m",
                       "base_perimetro.plano.rms_perimetro_m", "base_perimetro.caida_hacia_fuera.caida_media_hacia_fuera_m_m",
                       "base_perimetro.caida_hacia_fuera.fraccion_caida_mayor_m", "base_perimetro.rotulo",
                       "cut_m3", "fill_m3", "net_m3", "area_m2", "cell_m2", "coverage.cobertura_pct",
                       "incertidumbre"),
    "compare_surfaces": ("cut_m3", "fill_m3", "net_m3", "area_m2", "lod_m", "significativo", "incertidumbre",
                         "registro.archivo", "registro.modelo", "registro.desplazamiento", "registro.lod95_estable_m",
                         "registro.umbral"),
    "spot_heights": ("rejilla", "extremos", "confianza", "max_ground_dist_m", "cotas", "excluidas", "excluidas_por_motivo",
                     "d_suelo_m", "csv_formato"),
    "terrain_derivatives": ("resolucion_analisis_m", "agregacion_k", "unidades_pendiente", "suelo_ruido", "pendiente",
                            "orientacion.convencion", "orientacion.umbral_llano", "clases.area", "clases.clases",
                            "clases.sin_dato_m2", "sombreado.rotulo"),
    "hydrology": ("resolucion_m", "area_con_dato_m2", "conservacion.error_relativo", "acumulacion_max_m2", "relleno",
                  "depresiones.n", "depresiones.mayores_100m2", "depresiones.prof_max_m", "depresiones.volumen_m3",
                  "depresiones.mayor_area_m2", "cauces.umbral_m2", "cauces.tramos", "cauces.orden_max",
                  "cauces.longitud_total_m", "cuencas.snap_distance_m", "cuencas.puntos"),
    "register_surfaces": ("modelo", "desplazamiento", "iteraciones", "observabilidad.lambda_min", "observabilidad.umbral",
                          "zonas_estables", "residuo_estable", "lod95_estable_m", "validacion"),
    "check_accuracy": ("clase_cm", "RMSEV2_cm", "NVA.veredicto", "NVA.usados.n", "NVA.usados.RMSEV_cm",
                       "NVA.usados.error_medio_cm", "VVA.veredicto", "VVA.usados.n", "VVA.usados.RMSEV_cm"),
    "cross_sections": ("sections", "axis_length_m", "station_start", "station_end", "interval_m", "left_m", "right_m",
                       "volumes.cut_m3", "volumes.fill_m3", "volumes.net_m3", "sections_incomplete"),
    "extract_profile": ("length_m", "samples", "z_min", "z_max", "step", "no_data"),
    "export_surface": ("faces", "points", "tin_tolerance_m", "max_error_m", "file_bytes"),
    "reproject": ("out_srs", "points_processed", "vertical.tipo_origen", "vertical.tipo_destino"),
    "qc_delivery": ("veredicto.global", "veredicto.requisitos", "entrega.archivos", "entrega.archivos_con_defectos", "entrega.puntos",
                    "densidad.media_pts_m2", "densidad.p05_pts_m2", "densidad.p50_pts_m2", "densidad.p95_pts_m2",
                    "densidad.lecturas", "densidad.bruta_media_pts_m2", "huecos.n", "huecos.mayor_m2", "huecos.cobertura_pct",
                    "huecos.cobertura_relativa_a", "huecos.excluidos", "franjas.estado",
                    "franjas.n_celdas_lisas", "franjas.media_m", "franjas.rmsd_m", "franjas.p95_abs_m", "franjas.motivo",
                    "regularidad", "retornos_por_pulso"),
    "cross_validate_dtm": ("rotulo", "entrega.puntos_suelo", "entrega.area", "entrega.area_m2", "declaracion.resolucion_m",
                           "declaracion.tamanos_bloque_m", "declaracion.fraccion_retenida", "declaracion.repeticiones",
                           "declaracion.semilla", "declaracion.no_aplicado", "resumen", "area_por_distancia"),
}


# ------------------------------------------------------------------------------------------------- utilidades

def _key(p: str) -> str:
    """Ruta comparable: resuelta (realpath expande los nombres 8.3 de la parte existente) y, en Windows, sin
    distinguir mayúsculas."""
    return os.path.normcase(norm_path(p))


def _sha_now(p: Path) -> str | None:
    """sha256 actual, sin caché (la integridad no puede fiarse de una huella anterior)."""
    try:
        if not p.is_file():
            return None
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for b in iter(lambda: f.read(1 << 20), b""):
                h.update(b)
        return h.hexdigest()
    except OSError:
        return None


def _get(d: Any, path: str) -> Any:
    for k in path.split("."):
        if not isinstance(d, dict) or k not in d:
            return _MISSING
        d = d[k]
    return d


_MISSING = object()


def _scalars(d: Any, prefix: str = "") -> list[tuple[str, Any]]:
    """Todos los escalares de un resultado, con su ruta (las listas de escalares cuentan como un valor)."""
    out: list[tuple[str, Any]] = []
    if isinstance(d, dict):
        for k, v in d.items():
            p = f"{prefix}.{k}" if prefix else str(k)
            if isinstance(v, dict):
                out += _scalars(v, p)
            elif isinstance(v, list) and any(isinstance(x, (dict, list)) for x in v):
                for i, x in enumerate(v):
                    out += _scalars(x, f"{p}[{i}]") if isinstance(x, (dict, list)) else [(f"{p}[{i}]", x)]
            else:
                out.append((p, v))
    elif isinstance(d, list):
        for i, x in enumerate(d):
            out += _scalars(x, f"{prefix}[{i}]")
    return out


def collect_warnings(o: Any) -> list[str]:
    """Toda cadena de las listas `warnings` y `avisos`, a cualquier profundidad (B5), en orden de aparición."""
    out: list[str] = []
    if isinstance(o, dict):
        for k, v in o.items():
            if k in ("warnings", "avisos") and isinstance(v, list):
                for w in v:
                    out.append(w if isinstance(w, str) else json.dumps(w, ensure_ascii=False, default=str))
            else:
                out += collect_warnings(v)
    elif isinstance(o, list):
        for x in o:
            out += collect_warnings(x)
    return out


def collect_gross(o: Any, path: str = "") -> list[tuple[str, Any]]:
    """Listas `groseros` (errores groseros de check_accuracy), con su ruta."""
    out: list[tuple[str, Any]] = []
    if isinstance(o, dict):
        for k, v in o.items():
            p = f"{path}.{k}" if path else k
            if k == "groseros" and isinstance(v, list):
                out.append((p, v))
            else:
                out += collect_gross(v, p)
    elif isinstance(o, list):
        for i, x in enumerate(o):
            out += collect_gross(x, f"{path}[{i}]")
    return out


def fmt_number(x: float | int, sep: str) -> str:
    """Un número con TODOS sus decimales registrados (repr de Python, el más corto que reproduce el valor), con el
    separador decimal elegido y los miles agrupados con un espacio fino a partir de cinco cifras."""
    if isinstance(x, bool):
        return "sí" if x else "no"
    if isinstance(x, int):
        s = str(x)
        neg, s = s.startswith("-"), s.lstrip("-")
        frac = ""
    else:
        r = repr(float(x))
        if not math.isfinite(x) or "e" in r or "E" in r:
            return r.replace(".", sep)
        neg, r = r.startswith("-"), r.lstrip("-")
        s, _, frac = r.partition(".")
    if len(s) >= 5:
        g = []
        while s:
            g.insert(0, s[-3:])
            s = s[:-3]
        s = THIN.join(g)
    return ("-" if neg else "") + s + (sep + frac if frac else "")


# ------------------------------------------------------------------------------------------------- saneado de rutas

_DRIVE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:(?:\\\\|\\|/)(?:[^\s\\/:*?\"<>|,;()\[\]]+(?:\\\\|\\|/))*"
                    r"[^\s\\/:*?\"<>|,;()\[\]]*")
_UNC = re.compile(r"(?<![\w\\])(?:\\\\\\\\|\\\\)[^\s\\/]+(?:\\\\|\\)(?:[^\s\\/:*?\"<>|,;()\[\]]+(?:\\\\|\\|/))*"
                  r"[^\s\\/:*?\"<>|,;()\[\]]*")
_ABS = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|/)")
_WIN_ABS = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")


def _as_path(s: str | os.PathLike[str]) -> PurePath:
    """Ruta del registro con el formato del sistema que la escribió. En Linux o macOS, una ruta con letra de unidad
    o UNC (un registro escrito en Windows) se lee como ruta de Windows: si no, se pegaría a la carpeta actual y su
    nombre sería la ruta entera, que el saneador dejaría a la vista en el informe."""
    s = os.fspath(s)
    if os.name != "nt" and _WIN_ABS.match(s):
        return PureWindowsPath(ntpath.normpath(s))
    return Path(norm_path(s))


def _short(p: str) -> str | None:
    if os.name != "nt":
        return None
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(32768)
        n = ctypes.windll.kernel32.GetShortPathNameW(p, buf, 32768)
        return buf.value if 0 < n < 32768 else None
    except Exception:  # noqa: BLE001
        return None


class Sanitizer:
    """Sustituye las rutas absolutas por la relativa a la carpeta del proyecto (o solo el nombre fuera de ella).
    1) Rutas conocidas del registro, exactas (en sus formas larga, corta 8.3, con «\\», «/» y «\\» escapada);
    2) prefijos de carpeta conocidos (la del proyecto, las de las rutas del registro y sus ascendientes);
    3) un último barrido de rutas con letra de unidad o UNC que no tengan espacios: solo el nombre."""

    def __init__(self, root: Path, known: list[str], enabled: bool = True, alt_roots: tuple | list = ()):
        self.enabled = enabled
        self.root = _as_path(root)
        # O1: la raíz donde se escribió el registro (si la carpeta se copió o movió) también es «el proyecto»
        self.roots = [self.root] + [_as_path(r) for r in alt_roots if r is not None]
        files: dict[str, str] = {}
        dirs: dict[str, str] = {}
        for s in known:
            if not _ABS.match(s):
                continue
            disp = self.display(s)
            for v in self._variants(s):
                files.setdefault(v.lower(), disp)
            p = _as_path(s).parent
            while len(p.parts) > 1:
                d = self._dir_display(p)
                for v in self._variants(str(p)) | self._variants(_short(str(p)) or str(p)):
                    for sep in ("\\", "/", "\\\\"):
                        dirs.setdefault((v.rstrip("\\/") + sep).lower(), d)
                if p.parent == p:
                    break
                p = p.parent
        for r in self.roots:
            for v in self._variants(str(r)) | self._variants(_short(str(r)) or str(r)):
                for sep in ("\\", "/", "\\\\"):
                    dirs[(v.rstrip("\\/") + sep).lower()] = ""
        self.files = files
        self.dirs = dirs
        alts = sorted(set(files) | set(dirs), key=len, reverse=True)
        self.rx = re.compile("|".join(re.escape(a) for a in alts), re.IGNORECASE) if alts else None

    def _variants(self, s: str) -> set[str]:
        out = set()
        for base in {s, str(_as_path(s)), _short(s) or s}:
            out |= {base, base.replace("\\", "/"), base.replace("/", "\\"), base.replace("/", "\\").replace("\\", "\\\\")}
        return out

    def _rel(self, p: PurePath) -> PurePath | None:
        for r in self.roots:
            try:
                return p.relative_to(r)
            except ValueError:
                continue
        return None

    def _dir_display(self, p: PurePath) -> str:
        rel = self._rel(p)
        return (rel.as_posix() + "/") if rel is not None and str(rel) != "." else ""

    def display(self, s: str) -> str:
        """Nombre que se muestra de una ruta del registro."""
        if not self.enabled:
            return s
        p = _as_path(s)
        rel = self._rel(p)
        return rel.as_posix() if rel is not None else p.name

    def __call__(self, text: str) -> str:
        if not self.enabled or not isinstance(text, str):
            return text
        if self.rx is not None:
            text = self.rx.sub(lambda m: self.files.get(m.group(0).lower(), self.dirs.get(m.group(0).lower(), "")), text)
        text = _DRIVE.sub(lambda m: re.split(r"\\\\|\\|/", m.group(0))[-1], text)
        text = _UNC.sub(lambda m: re.split(r"\\\\|\\|/", m.group(0))[-1], text)
        return text


# ------------------------------------------------------------------------------------------------- modelo

class Registry:
    """Entradas válidas de jobs.jsonl (sin los make_report) con productor, huella vigente y consumidores."""

    def __init__(self, log: Path):
        entries, self.bad_lines = parse_jobs(log)
        self.all = [dict(e, _line=n) for n, e in entries]
        self.jobs = [j for j in self.all if j.get("tool") != "make_report"]
        self.producer: dict[str, dict] = {}
        self.regs: dict[str, list[tuple[dict, dict | None]]] = {}
        self.path: dict[str, str] = {}
        self.order: list[str] = []
        self.consumed: set[str] = set()
        self.first_input_meta: dict[str, dict | None] = {}
        for j in self.jobs:
            metas = j.get("outputs_meta") if isinstance(j.get("outputs_meta"), list) else None
            for i, o in enumerate(j.get("outputs") or []):
                k = _key(o)
                self.path.setdefault(k, o)
                if k not in self.producer:
                    self.producer[k] = j
                    self.order.append(k)
                self.regs.setdefault(k, []).append((j, metas[i] if metas and i < len(metas) else None))
            imetas = j.get("inputs_meta") if isinstance(j.get("inputs_meta"), list) else None
            for i, x in enumerate(j.get("inputs") or []):
                k = _key(x)
                self.path.setdefault(k, x)
                self.consumed.add(k)
                if k not in self.first_input_meta or self.first_input_meta[k] is None:
                    self.first_input_meta[k] = imetas[i] if imetas and i < len(imetas) else None

    def current_registration(self, k: str) -> tuple[dict | None, dict | None]:
        """(trabajo, meta) del ÚLTIMO registro que lista el archivo como salida (huella vigente)."""
        r = self.regs.get(k) or []
        return r[-1] if r else (None, None)

    def producer_meta(self, k: str) -> dict | None:
        r = self.regs.get(k) or []
        return r[0][1] if r else None

    def by_id(self) -> dict[str, dict]:
        return {j["job_id"]: j for j in self.all if j.get("job_id")}

    def recorded_out(self) -> Path | None:
        """O1: la carpeta topo_out donde se escribió el registro: la más frecuente entre las carpetas de las salidas que
        se llaman topo_out (None si no hay ninguna)."""
        count: dict[str, int] = {}
        first: dict[str, str] = {}
        for j in self.all:
            for o in j.get("outputs") or []:
                par = Path(norm_path(o)).parent
                if par.name.lower() == "topo_out":
                    k = os.path.normcase(str(par))
                    count[k] = count.get(k, 0) + 1
                    first.setdefault(k, str(par))
        if not count:
            return None
        return Path(first[max(count, key=lambda k: (count[k], k))])

    def related(self, k: str) -> list[str]:
        """O2: el archivo, los que su productor escribió a la vez y, hacia atrás, sus entradas (con lo mismo)."""
        seen: list[str] = []
        stack = [k]
        while stack:
            x = stack.pop()
            if x in seen:
                continue
            seen.append(x)
            p = self.producer.get(x)
            if p is not None:
                stack += [_key(o) for o in p.get("outputs") or []] + [_key(i) for i in p.get("inputs") or []]
        return seen


def _lineage(reg: Registry, products: list[str]) -> tuple[list[dict], set[str], dict[str, dict]]:
    """Productores del linaje (por _line), archivos del linaje y datos originales (archivo -> primer trabajo que lo
    lee)."""
    jobs: dict[int, dict] = {}
    files: set[str] = set(products)
    originals: dict[str, dict] = {}
    stack = list(products)
    seen: set[str] = set()
    while stack:
        k = stack.pop()
        if k in seen:
            continue
        seen.add(k)
        p = reg.producer.get(k)
        if p is None:
            continue
        jobs[p["_line"]] = p
        for x in p.get("inputs") or []:
            kx = _key(x)
            files.add(kx)
            if kx in reg.producer:
                stack.append(kx)
            elif kx not in originals:
                originals[kx] = p
    return sorted(jobs.values(), key=lambda j: j["_line"]), files, originals


# ------------------------------------------------------------------------------------------------- HTML

CSS = """
:root { --fg:#1b1b1b; --muted:#555; --line:#c9c9c9; --head:#f0f0f0; --ok:#1b5e20; --bad:#b71c1c; --warn:#8a5a00; }
body { font-family: "Segoe UI", Arial, sans-serif; color: var(--fg); margin: 24px auto; max-width: 1000px;
       font-size: 10.5pt; line-height: 1.4; padding: 0 16px; background: #fff; }
h1 { font-size: 18pt; margin: 0 0 4px; } h2 { font-size: 13.5pt; border-bottom: 2px solid #333; padding-bottom: 3px;
margin-top: 28px; } h3 { font-size: 11pt; margin: 18px 0 6px; }
table { border-collapse: collapse; width: 100%; margin: 6px 0 12px; font-size: 9.5pt; }
th, td { border: 1px solid var(--line); padding: 3px 6px; text-align: left; vertical-align: top; }
th { background: var(--head); } td.v { overflow-wrap: normal; word-break: normal; }
.brk { overflow-wrap: anywhere; word-break: break-all; } .num { white-space: nowrap; font-variant-numeric: tabular-nums; }
.muted { color: var(--muted); } .ok { color: var(--ok); font-weight: 600; } .bad { color: var(--bad); font-weight: 600; }
.warn { color: var(--warn); } ul.avisos li { margin-bottom: 3px; } code, .hash { font-family: Consolas, monospace;
font-size: 8.5pt; } figure { margin: 10px 0; } figure img { max-width: 100%; border: 1px solid var(--line); }
.lit { font-style: italic; }
@media print {
  @page { size: A4; margin: 18mm 15mm 18mm 15mm; }
  body { margin: 0; max-width: none; padding: 0; font-size: 9.5pt; }
  section { page-break-before: always; } section.first { page-break-before: avoid; }
  tr, figure, li { page-break-inside: avoid; } h2, h3 { page-break-after: avoid; }
}
"""


class Doc:
    def __init__(self, sanitize: Sanitizer, sep: str):
        self.s = sanitize
        self.sep = sep

    def t(self, text: Any) -> str:
        """Texto saneado y escapado; los elementos largos sin espacios (sha256, rutas, job_id) pueden partirse al imprimir,
        las palabras normales no (O3)."""
        esc = html.escape(self.s(str(text)), quote=False)
        return LONG_TOKEN.sub(lambda m: f'<span class="brk">{m.group(0)}</span>', esc)

    def n(self, x: Any) -> str:
        return f'<span class="num">{html.escape(fmt_number(x, self.sep))}</span>'

    def v(self, x: Any) -> str:
        """Un valor del registro: números con todos sus decimales, cadenas saneadas, estructuras en línea."""
        if x is None:
            return '<span class="muted">null</span>'
        if isinstance(x, bool):
            return self.t("sí" if x else "no")
        if isinstance(x, (int, float)):
            return self.n(x)
        if isinstance(x, str):
            return self.t(x)
        if isinstance(x, list):
            return "[" + "; ".join(self.v(e) for e in x) + "]"
        if isinstance(x, dict):
            return "{" + "; ".join(f"{self.t(k)}: {self.v(e)}" for k, e in x.items()) + "}"
        return self.t(x)

    def table(self, head: list[str], rows: list[list[str]]) -> str:
        h = "".join(f"<th>{c}</th>" for c in head)
        b = "".join("<tr>" + "".join(f'<td class="v">{c}</td>' for c in r) + "</tr>" for r in rows)
        return f"<table><thead><tr>{h}</tr></thead><tbody>{b}</tbody></table>"


def _date_ns(ns: Any) -> str:
    return datetime.fromtimestamp(ns / 1e9).isoformat(timespec="seconds") if isinstance(ns, int) else "no registrada"


def _kind(name: str) -> str:
    n = name.lower()
    if n.endswith(".copc.laz"):
        return "nube COPC"
    return KINDS.get(Path(n).suffix, Path(n).suffix.lstrip(".").upper() or "archivo")


def _header_crs(p: Path) -> tuple[str | None, str | None]:
    """(CRS en WKT o None, motivo si no hay). Solo la cabecera."""
    suf = p.suffix.lower()
    if suf in RASTER_EXT:
        import rasterio
        with rasterio.open(p) as ds:
            return (ds.crs.to_wkt() if ds.crs else None), "ráster sin CRS en la cabecera"
    if suf in CLOUD_EXT:
        from . import pdal_engine as eng
        srs = (eng.quickinfo(p).get("srs") or {})
        w = srs.get("compoundwkt") or srs.get("wkt") or srs.get("horizontal")
        return (w or None), "nube sin CRS en la cabecera"
    if suf in (".gpkg", ".shp", ".geojson"):
        from osgeo import ogr
        ds = ogr.Open(str(p))
        if ds is None or ds.GetLayerCount() == 0:
            return None, "vector sin capas legibles"
        sr = ds.GetLayer(0).GetSpatialRef()
        return (sr.ExportToWkt() if sr else None), "vector sin CRS en la cabecera"
    return None, None


def _crs_text(wkt: str) -> tuple[str, str]:
    """(horizontal, vertical) en texto."""
    from pyproj import CRS
    from . import vertical as vt
    c = CRS.from_user_input(wkt)
    h = c.sub_crs_list[0] if c.is_compound else c
    he = h.to_epsg()
    hz = f"{h.name} ({'EPSG:' + str(he) if he else 'sin EPSG'})"
    try:
        fr = vt.vertical_frame(c)
    except Exception:  # noqa: BLE001
        fr = {"tipo": "no_declarado"}
    if fr.get("tipo") in (None, "no_declarado", "desconocido"):
        return hz, "marco vertical no declarado"
    code = f"EPSG:{fr['epsg']}" if fr.get("epsg") else "sin EPSG"
    kind = "alturas normales, cuasigeoide QGeoidCOL2023" if fr["tipo"] == "normal_COLGVD2023" else \
        vt._FRAME_TEXT.get(fr["tipo"], fr["tipo"])
    return hz, f"{fr['nombre']} ({code}); {kind}"


def _declarations(reg: "Registry") -> dict[str, list[dict]]:
    """O2: declaraciones del marco vertical en el registro, por archivo: el MDT de check_accuracy (marco_vertical.mdt o,
    en registros sin él, dtm_crs) y las salidas de reproject (target_crs o assign_crs). Solo las que declaran un
    vertical; nada se lee de los archivos."""
    from . import vertical as vt

    def frame(crs: Any) -> dict | None:
        try:
            fr = vt.vertical_frame(crs)
        except Exception:  # noqa: BLE001
            return None
        return fr if fr.get("tipo") not in (None, "no_declarado", "desconocido") else None

    out: dict[str, list[dict]] = {}

    def add(path: Any, j: dict, fr: dict) -> None:
        code = f"EPSG:{fr['epsg']}" if fr.get("epsg") else "sin EPSG"
        kind = ("alturas normales, cuasigeoide QGeoidCOL2023" if fr["tipo"] == "normal_COLGVD2023"
                else vt._FRAME_TEXT.get(fr["tipo"], fr["tipo"]))
        out.setdefault(_key(path), []).append({
            "tool": j.get("tool"), "job_id": j.get("job_id") or f"no registrado; línea {j['_line']}",
            "nombre": fr.get("nombre"), "epsg": fr.get("epsg"), "tipo": fr["tipo"],
            "texto": f"{fr.get('nombre')} ({code}); {kind}"})

    for j in reg.jobs:
        prm = j.get("params") if isinstance(j.get("params"), dict) else {}
        res = j.get("result") if isinstance(j.get("result"), dict) else {}
        if j.get("tool") == "check_accuracy" and j.get("inputs"):
            mv = ((res.get("marco_vertical") or {}).get("mdt")) if isinstance(res.get("marco_vertical"), dict) else None
            fr = mv if isinstance(mv, dict) and mv.get("tipo") not in (None, "no_declarado", "desconocido") else None
            if fr is None and prm.get("dtm_crs"):
                fr = frame(prm["dtm_crs"])
            if fr is not None:
                add(j["inputs"][0], j, fr)
        elif j.get("tool") == "reproject":
            crs = prm.get("target_crs") or prm.get("assign_crs")
            fr = frame(crs) if crs else None
            if fr is not None:
                for o in j.get("outputs") or []:
                    add(o, j, fr)
    return out


def _attribution(jobs: list[dict]) -> str | None:
    def find(o):
        if isinstance(o, dict):
            m = o.get("modelo_alturas")
            if isinstance(m, dict) and isinstance(m.get("atribucion"), str):
                return m["atribucion"]
            for v in o.values():
                r = find(v)
                if r:
                    return r
        elif isinstance(o, list):
            for v in o:
                r = find(v)
                if r:
                    return r
        return None
    for j in jobs:
        r = find(j.get("result"))
        if r:
            return r
    return None


# ------------------------------------------------------------------------------------------------- informe

def _sanitizer(reg: Registry, root: Path, out_dir: Path, include_paths: bool) -> Sanitizer:
    """El saneado del informe: rutas conocidas = la carpeta del proyecto, topo_out y toda ruta absoluta del registro."""
    known: list[str] = [str(root), str(out_dir)]
    for j in reg.all:
        known += [x for x in (j.get("inputs") or []) + (j.get("outputs") or []) if isinstance(x, str)]
        for _, v in _scalars({"p": j.get("params"), "r": j.get("result")}):
            if isinstance(v, str) and _ABS.match(v) and len(v) < 1000:
                known.append(v)
    rec = reg.recorded_out()
    return Sanitizer(root, known, enabled=not include_paths, alt_roots=[rec.parent] if rec is not None else [])


def sanitizer_for(folder: Path, include_paths: bool = False) -> Sanitizer:
    """El mismo saneado que aplica make_report a una carpeta (para comprobar B5 contra el aviso saneado)."""
    out_dir = folder if folder.name.lower() == "topo_out" else folder / "topo_out"
    return _sanitizer(Registry(out_dir / "jobs.jsonl"), out_dir.parent, out_dir, include_paths)


def build(folder: Path, products: list[str] | None, title: str | None, project: str | None, client: str | None,
          author: str | None, decimal_sep: str, include_paths: bool, exclude_job_ids: list[str] | None,
          own_job_id: str, now: datetime) -> dict[str, Any]:
    out_dir = folder if folder.name.lower() == "topo_out" else folder / "topo_out"
    root = out_dir.parent
    log = out_dir / "jobs.jsonl"
    if not log.exists():
        raise ToolError(f"No hay registro de trabajos en {out_dir}: make_report necesita topo_out/jobs.jsonl.")
    reg = Registry(log)
    if not reg.jobs:
        raise ToolError("El registro no tiene ninguna entrada válida: no hay nada que informar.")
    rep_warn: list[str] = list(reg.bad_lines)
    san = _sanitizer(reg, root, out_dir, include_paths)
    D = Doc(san, decimal_sep)

    # O1: carpeta copiada o movida. Lo que el registro sitúa en su topo_out (o en su carpeta de proyecto) se resuelve en
    # la carpeta informada; nunca se lee un producto fuera de ella.
    cur_root, cur_out = Path(norm_path(root)), Path(norm_path(out_dir))
    rec_out = reg.recorded_out()
    rec_root = rec_out.parent if rec_out is not None else None
    moved = rec_out is not None and os.path.normcase(str(rec_out)) != os.path.normcase(str(cur_out))
    if moved:
        rep_warn.append("El registro se escribió en otra ubicación; los productos se resolvieron en la carpeta actual.")

    def actual(k: str) -> Path:
        p = Path(norm_path(reg.path.get(k, k)))
        if moved:
            for base, cur in ((rec_out, cur_out), (rec_root, cur_root)):
                try:
                    return cur / p.relative_to(base)
                except ValueError:
                    continue
        return p

    def inside(p: Path) -> bool:
        try:
            p.relative_to(cur_root)
            return True
        except ValueError:
            return False

    def to_registered(c: Path) -> Path:
        c = Path(norm_path(c))
        if moved:
            for base, cur in ((rec_out, cur_out), (rec_root, cur_root)):
                try:
                    return base / c.relative_to(cur)
                except ValueError:
                    continue
        return c

    # productos
    if products:
        pk = []
        for p in products:
            q = Path(p)
            cands = [q] if q.is_absolute() else [root / q, out_dir / q]
            regs = [to_registered(c) for c in cands]
            pick = next((c for c in regs if _key(str(c)) in reg.producer), regs[0])
            pk.append(_key(str(pick)))
            reg.path.setdefault(pk[-1], str(pick))
    else:
        pk = [k for k in reg.order if k not in reg.consumed]
    pk = list(dict.fromkeys(pk))
    if not pk:
        raise ToolError("No hay productos que informar: ninguna salida registrada queda sin usar y no se dio products.")
    lineage, lfiles, originals = _lineage(reg, pk)
    for k in pk:
        if k not in reg.producer:
            rep_warn.append(f"{san.display(reg.path[k])}: ningún trabajo del registro lo produjo (sin linaje).")

    # cadena: productores, análisis sobre el linaje y compuestas que resumen
    excl = set(exclude_job_ids or [])
    lineage_lines = {j["_line"] for j in lineage}
    bad_excl = [j for j in lineage if j.get("job_id") in excl]
    if bad_excl:
        raise ToolError("exclude_job_ids solo puede excluir evaluaciones (compute_volume, check_accuracy, "
                        "compare_surfaces, cross_sections), no productores del linaje: "
                        + ", ".join(f"{j['tool']} ({j['job_id']})" for j in bad_excl) + ".")
    chain: dict[int, tuple[dict, str]] = {j["_line"]: (j, "productor") for j in lineage}
    by_line = {j["_line"]: j for j in reg.jobs}
    excluded: list[dict] = []
    for j in reg.jobs:
        if j["_line"] in chain:
            continue
        ins = {_key(x) for x in (j.get("inputs") or [])}
        outs = [_key(x) for x in (j.get("outputs") or [])]
        if (j.get("tool") in ANALYSIS_TOOLS or not outs) and ins & lfiles:
            if j.get("job_id") in excl:
                excluded.append(j)
                continue
            chain[j["_line"]] = (j, "evaluación sobre el linaje")
        elif any(o in lfiles for o in outs):
            kids = sorted({reg.producer[o]["_line"] for o in outs if o in lfiles and reg.producer[o]["_line"] != j["_line"]})
            names = [f"{by_line[x]['tool']} ({by_line[x].get('job_id') or f'job_id no registrado; línea {x}'})"
                     for x in kids]
            chain[j["_line"]] = (j, "resumen de " + (", ".join(names) if names else "trabajos anteriores"))
    missing_ex = sorted(excl - {j.get("job_id") for j in excluded})
    if missing_ex:
        raise ToolError("exclude_job_ids: no hay ninguna evaluación del linaje con estos job_id: "
                        + ", ".join(missing_ex) + ".")
    chain_jobs = [chain[k] for k in sorted(chain)]
    cj = [j for j, _ in chain_jobs]

    # ejecución i de N: misma herramienta sobre las mismas entradas
    groups: dict[tuple, list[int]] = {}
    for j in cj:
        groups.setdefault((j.get("tool"), tuple(sorted(_key(x) for x in (j.get("inputs") or [])))), []).append(j["_line"])
    run_label: dict[int, str] = {}
    for lines in groups.values():
        if len(lines) > 1:
            for i, ln in enumerate(sorted(lines), start=1):
                run_label[ln] = f"ejecución {i} de {len(lines)}"

    ids = reg.by_id()

    def jid(j: dict) -> str:
        return j.get("job_id") or "no registrado"

    def parent(j: dict) -> str:
        if "parent_id" not in j:
            return "no registrado"
        if j["parent_id"] is None:
            return "ninguno"
        p = ids.get(j["parent_id"])
        return f"{p['tool']} ({j['parent_id']})" if p else f"{j['parent_id']} (no está en el registro)"

    no_version = [j for j in cj if not j.get("version")]
    if no_version:
        rep_warn.append(f"{len(no_version)} trabajos sin versión registrada (registro anterior a H53).")

    # estado de los productos
    sha_cache: dict[str, str | None] = {}

    def sha_now(k: str) -> str | None:
        if k not in sha_cache:
            sha_cache[k] = _sha_now(actual(k))
        return sha_cache[k]

    def status(k: str) -> tuple[str, str | None, str | None, str]:
        """(estado, sha registrado vigente, sha actual, nota)."""
        job, meta = reg.current_registration(k)
        rsha = (meta or {}).get("sha256") if meta else None
        p = actual(k)
        if not inside(p):                                   # O1: nunca se lee fuera de la carpeta informada
            return OUTSIDE, rsha, None, ""
        if not p.exists():
            return "no encontrado", rsha, None, ""
        now_sha = sha_now(k)
        if not rsha:
            return "sha256 no registrado: integridad no verificable", None, now_sha, ""
        note = ""
        pm = reg.producer_meta(k)
        prod = reg.producer.get(k)
        if pm and pm.get("sha256") and pm["sha256"] != rsha and job is not prod:
            note = (f"actualizado por {job['tool']} (job_id {jid(job)}) después de {prod['tool']}: cambio registrado, "
                    "no externo")
        return ("coincide" if now_sha == rsha else "modificado después de registrarse"), rsha, now_sha, note

    st = {k: status(k) for k in pk}
    for k in pk:
        s0 = st[k][0]
        if s0 in ("no encontrado", "modificado después de registrarse", OUTSIDE):
            rep_warn.append(f"{san.display(reg.path[k])}: {s0}.")
        elif s0.startswith("sha256 no registrado"):
            rep_warn.append(f"{san.display(reg.path[k])}: sha256 no registrado: integridad no verificable.")

    def verified(k: str) -> bool:
        return (st[k] if k in st else status(k))[0] == "coincide"

    parts: list[str] = []
    title = title or "Informe técnico de entrega"
    versions = sorted({j.get("version") for j in cj if j.get("version")})
    commits = sorted({j.get("commit") for j in cj if j.get("commit")})
    from .workspace import code_commit
    own_commit, own_why = code_commit()
    # 1. identificación
    parts.append('<section class="first" id="identificacion"><h1>' + D.t(title) + "</h1>"
                 + "<h2>1. Identificación</h2>"
                 + D.table(["Campo", "Valor"], [
                     ["Proyecto", D.t(project or "no indicado")], ["Cliente", D.t(client or "no indicado")],
                     ["Autor", D.t(author or "no indicado")],
                     ["Fecha de generación", D.t(now.isoformat(timespec="seconds"))],
                     ["Generado con", D.t(f"topo-mcp {__version__}")],
                     ["Commit del código del informe", D.t(own_commit or f"no registrado: {own_why}")],
                     ["job_id del informe", D.t(own_job_id)],
                     ["Versiones registradas en los trabajos", D.t(", ".join(versions) or "ninguna")
                      + (D.t(f"; {len(no_version)} trabajos sin versión: no registrada") if no_version else "")],
                     ["Commits registrados en los trabajos", D.t(", ".join(commits) or "ninguno (registro anterior a la versión 0.5.0 o sin git)")],
                     ["Carpeta del proyecto", D.t(san.display(str(root)) or ".") if not include_paths else D.t(str(root))],
                     ["Registro", D.t(f"topo_out/jobs.jsonl: {len(reg.jobs)} entradas válidas, sin contar informes"
                                      + (f", {len(reg.bad_lines)} líneas dañadas omitidas" if reg.bad_lines else ""))],
                 ]) + "</section>")
    # 2. datos originales
    rows = []
    for k, j in sorted(originals.items(), key=lambda kv: san.display(reg.path[kv[0]])):
        m = reg.first_input_meta.get(k)
        rows.append([D.t(san.display(reg.path[k])), D.t(_kind(reg.path[k])),
                     D.n(m["size_bytes"]) + " B" if m and m.get("size_bytes") is not None else D.t("no registrado"),
                     D.t(_date_ns(m.get("mtime_ns")) if m else "no registrada"),
                     D.t(f"{j['tool']} ({jid(j)})")])
    parts.append('<section id="originales"><h2>2. Datos originales</h2>'
                 + '<p class="muted">Archivos que ningún trabajo del registro produjo. Tamaño y fecha de modificación, '
                 "tal como se registraron al leerlos.</p>"
                 + (D.table(["Archivo", "Tipo", "Tamaño", "Fecha", "Leído primero por"], rows) if rows
                    else "<p>Ninguno en el linaje.</p>") + "</section>")
    # 3. sistema de referencia
    rows = []
    colgvd = False
    decl = _declarations(reg)
    for k in pk:
        p = actual(k)
        if p.suffix.lower() in NO_CRS_FORMATS:
            rows.append([D.t(san.display(reg.path[k])), D.t("no aplica (el formato no guarda CRS)"), D.t("—"), D.t("—")])
            continue
        if not verified(k):
            rows.append([D.t(san.display(reg.path[k])), D.t(NO_VERIFICABLE), D.t(NO_VERIFICABLE), D.t("—")])
            continue
        try:
            wkt, why = _header_crs(p)
        except Exception as e:  # noqa: BLE001
            wkt, why = None, f"cabecera ilegible ({type(e).__name__})"
        if wkt is None:
            if why:
                rep_warn.append(f"{san.display(reg.path[k])}: {why}.")
            hz, vz = why or "sin CRS", "marco vertical no declarado"
        else:
            hz, vz = _crs_text(wkt)
        src = FROM_FILE
        if vz == "marco vertical no declarado":
            # O2: la cabecera no trae vertical; las declaraciones del registro para el producto o su MDT de origen
            ds: list[dict] = []
            for f in reg.related(k):
                for d in decl.get(f, []):
                    if (d["job_id"], d["epsg"], d["nombre"]) not in {(x["job_id"], x["epsg"], x["nombre"]) for x in ds}:
                        ds.append(d)
            if ds:
                vz = " | ".join(f"declarado en {d['tool']} (job_id {d['job_id']}): {d['texto']}" for d in ds)
                src = "horizontal: " + FROM_FILE + "; vertical: declarado en el registro"
                colgvd |= any(d["tipo"] == "normal_COLGVD2023" for d in ds)
                if len({(d["epsg"], d["nombre"]) for d in ds}) > 1:
                    rep_warn.append(f"{san.display(reg.path[k])}: declaraciones de marco vertical contradictorias en el "
                                    "registro: " + "; ".join(f"{d['tool']} ({d['job_id']}): {d['texto']}" for d in ds) + ".")
        colgvd |= "QGeoidCOL2023" in vz
        rows.append([D.t(san.display(reg.path[k])), D.t(hz), D.t(vz), D.t(src)])
    attr = _attribution(cj)
    attr_html = ""
    if attr:
        attr_html = f'<p class="lit">{D.t(attr)}</p><p class="muted">Atribución copiada del registro.</p>'
    elif colgvd:
        from . import vertical as vt
        attr_html = (f'<p class="lit">{D.t(vt.modelo_alturas()["atribucion"])}</p><p class="muted">Texto de topo-mcp: '
                     "el registro no trae la atribución.</p>")
    parts.append('<section id="referencia"><h2>3. Sistema de referencia</h2>'
                 + D.table(["Producto", "Horizontal", "Vertical", "Fuente"], rows) + attr_html + "</section>")
    # 4. cadena de procesamiento
    blocks = []
    for n, (j, role) in enumerate(chain_jobs, start=1):
        res = j.get("result") if isinstance(j.get("result"), dict) else {}
        keys = SUMMARY.get(j.get("tool"), ())
        main = [(k, _get(res, k)) for k in keys if _get(res, k) is not _MISSING]
        generic = not main
        if generic:
            main = _scalars(res)
        par = [(k, v) for k, v in (j.get("params") or {}).items()] if isinstance(j.get("params"), dict) else []
        warns = collect_warnings(res)
        gross = collect_gross(res)
        head = (f"<h3>{n}. {D.t(j.get('tool', '?'))}"
                + (f' <span class="muted">({D.t(run_label[j["_line"]])})</span>' if j["_line"] in run_label else "")
                + "</h3>")
        meta = D.table(["Fecha", "job_id", "Padre", "Papel", "Versión (commit)", "Duración"], [[
            D.t(j.get("timestamp", "no registrada")), D.t(jid(j)), D.t(parent(j)), D.t(role),
            D.t((j.get("version") or "no registrada") + (f" ({j['commit']})" if j.get("commit") else "")),
            (D.n(j["seconds"]) + " s") if isinstance(j.get("seconds"), (int, float)) else D.t("no registrada")]])
        io = D.table(["Entradas", "Salidas"], [[
            "<br>".join(D.t(san.display(x)) for x in j.get("inputs") or []) or D.t("—"),
            "<br>".join(D.t(san.display(x)) for x in j.get("outputs") or []) or D.t("—")]])
        ptab = D.table(["Parámetro", "Valor"], [[D.t(k), D.v(v)] for k, v in par]) if par else ""
        rtab = D.table(["Resultado" + (" (todos los escalares)" if generic else " principal"), "Valor"],
                       [[D.t(k), D.v(v)] for k, v in main]) if main else "<p class=\"muted\">Sin resultado registrado.</p>"
        wl = ("<p><b>Avisos</b></p><ul class=\"avisos\">" + "".join(f"<li>{D.t(w)}</li>" for w in warns) + "</ul>") if warns else ""
        gl = ""
        for path, lst in gross:
            gl += f"<p><b>Errores groseros ({D.t(path)})</b>: " + (D.v(lst) if lst else D.t("ninguno")) + "</p>"
        blocks.append(head + meta + io + ptab + rtab + wl + gl)
    parts.append('<section id="cadena"><h2>4. Cadena de procesamiento</h2>'
                 + '<p class="muted">En orden cronológico. Cifras tal como están en el registro; nada se recalcula.</p>'
                 + "".join(blocks) + "</section>")
    # 5. productos
    rows, figs = [], []
    for k in pk:
        s0, rsha, nsha, note = st[k]
        cls = "ok" if s0 == "coincide" else "bad"
        prod = reg.producer.get(k)
        _, meta = reg.current_registration(k)
        size = (meta or {}).get("size_bytes") if meta else None
        rows.append([D.t(san.display(reg.path[k])), D.t(_kind(reg.path[k])),
                     (D.n(size) + " B") if isinstance(size, int) else D.t("no registrado"),
                     f'<span class="hash">{D.t(rsha or "no registrado")}</span>',
                     f'<span class="{cls}">{D.t(s0)}</span>' + (f'<br><span class="muted">{D.t(note)}</span>' if note else ""),
                     D.t(f"{prod['tool']} ({jid(prod)})" if prod else "sin productor registrado")])
    for k in [x for x in sorted(lfiles, key=lambda q: reg.producer.get(q, {"_line": 0})["_line"])
              if reg.path.get(x, "").lower().endswith(".png")]:
        if status(k)[0] == "coincide":
            b64 = base64.b64encode(actual(k).read_bytes()).decode("ascii")
            figs.append(f'<figure><img alt="{html.escape(san.display(reg.path[k]))}" src="data:image/png;base64,{b64}">'
                        f"<figcaption>{D.t(san.display(reg.path[k]))}</figcaption></figure>")
    parts.append('<section id="productos"><h2>5. Productos entregables</h2>'
                 + D.table(["Producto", "Tipo", "Tamaño", "sha256 registrado", "Estado", "Productor"], rows)
                 + ('<h3>Figuras del linaje</h3><p class="muted">Solo las que coinciden con su huella registrada.</p>'
                    + "".join(figs) if figs else "") + "</section>")
    # 6. exactitud
    acc = [j for j in cj if j.get("tool") == "check_accuracy"]
    if acc:
        b = []
        for j in acc:
            r = j.get("result") or {}
            lab = f" ({run_label[j['_line']]})" if j["_line"] in run_label else ""
            rows = [["MDT evaluado", D.t(san.display((j.get("inputs") or ["?"])[0]))], ["job_id", D.t(jid(j))]]
            for cov in ("NVA", "VVA"):
                c = r.get(cov) or {}
                u = c.get("usados") or {}
                rows += [[f"{cov}: veredicto", D.v(c.get("veredicto", "no registrado"))],
                         [f"{cov}: RMSEV (cm)", D.v(u.get("RMSEV_cm", "no registrado"))],
                         [f"{cov}: puntos", D.v(u.get("n", "no registrado"))]]
            fr = r.get("frase_informe", "no registrada")
            if fr is None:
                fr = "check_accuracy no emitió frase de cumplimiento (null en el registro); ver el veredicto"
            b.append(f"<h3>check_accuracy{D.t(lab)}</h3>" + D.table(["", "Valor"], rows)
                     + f'<p><b>Frase del informe (literal):</b></p><p class="lit">{D.t(fr)}</p>')
        acc_html = "".join(b)
    else:
        acc_html = "<p>Sin control de exactitud absoluta: no se ejecutó check_accuracy sobre este MDT.</p>"
    parts.append('<section id="exactitud"><h2>6. Exactitud</h2>' + acc_html + "</section>")
    # 7. volúmenes
    vol = [j for j in cj if j.get("tool") in ("compute_volume", "compare_surfaces", "cross_sections")
           and isinstance(j.get("result"), dict)]
    vb = []
    for j in vol:
        r, prm = j["result"], j.get("params") or {}
        lab = f" ({run_label[j['_line']]})" if j["_line"] in run_label else ""
        if j["tool"] == "compute_volume":
            base = r.get("reference")
            if base is None:
                if prm.get("base_elevation") is not None:
                    base = f"cota {prm['base_elevation']}"
                elif prm.get("base_surface"):
                    base = f"superficie {prm['base_surface']}"
            fig = [r.get(k, "no registrado") for k in ("cut_m3", "fill_m3", "net_m3")]
            unc = r.get("incertidumbre", "sin incertidumbre")
        elif j["tool"] == "compare_surfaces":
            base = f"superficie anterior {prm.get('surface_old', 'no registrada')}"
            fig = [r.get(k, "no registrado") for k in ("cut_m3", "fill_m3", "net_m3")]
            unc = r.get("incertidumbre", "sin incertidumbre")
        else:
            if "volumes" not in r:
                continue
            base = "sección típica de diseño colgada de la rasante (grade_line y template)"
            vv = r.get("volumes") or {}
            fig = [vv.get(k, "no registrado") for k in ("cut_m3", "fill_m3", "net_m3")]
            unc = r.get("incertidumbre", "sin incertidumbre")
        if base is None:
            base = "base no registrada"
            rep_warn.append(f"{j['tool']} ({jid(j)}): volumen sin base registrada.")
        vb.append(f"<h3>{D.t(j['tool'])}{D.t(lab)}</h3>" + D.table(["", "Valor"], [
            ["job_id", D.t(jid(j))], ["Superficie", D.t(san.display((j.get("inputs") or ["?"])[0]))],
            ["Referencia (base)", D.v(base)], ["Corte (m³)", D.v(fig[0])], ["Relleno (m³)", D.v(fig[1])],
            ["Neto (m³)", D.v(fig[2])], ["Incertidumbre", D.v(unc)]]))
    parts.append('<section id="volumenes"><h2>7. Volúmenes e incertidumbre</h2>'
                 + ("".join(vb) if vb else "<p>No hay volúmenes en el linaje.</p>") + "</section>")
    # 8. limitaciones y avisos
    allw = []
    for j, _ in chain_jobs:
        for w in collect_warnings(j.get("result")):
            allw.append(f"{j.get('tool')} ({jid(j)}): {w}")
    if excluded:
        rep_warn.append(f"{len(excluded)} ejecuciones excluidas por selección del usuario (exclude_job_ids): "
                        + ", ".join(f"{j['tool']} ({jid(j)})" for j in excluded) + ".")
    parts.append('<section id="limitaciones"><h2>8. Limitaciones y avisos</h2>'
                 + "<h3>Avisos del procesamiento</h3>"
                 + ("<ul class=\"avisos\">" + "".join(f"<li>{D.t(w)}</li>" for w in allw) + "</ul>" if allw else "<p>Ninguno.</p>")
                 + "<h3>Avisos del informe</h3>"
                 + ("<ul class=\"avisos\">" + "".join(f"<li>{D.t(w)}</li>" for w in rep_warn) + "</ul>" if rep_warn else "<p>Ninguno.</p>")
                 + "<h3>Alcance del informe</h3><ul>"
                 "<li>Todas las cifras salen del registro (jobs.jsonl); el informe no recalcula nada.</li>"
                 "<li>De los archivos solo se leen la cabecera (CRS) y la huella sha256; la cabecera solo se usa si la "
                 "huella coincide con la registrada.</li>"
                 "<li>El informe no compara los resultados con ninguna norma de diseño ni de entrega.</li></ul>"
                 + "</section>")
    doc = ("<!DOCTYPE html>\n<html lang=\"es\"><head><meta charset=\"utf-8\"><title>" + D.t(title) + "</title><style>"
           + CSS + "</style></head><body>\n" + "\n".join(parts) + "\n</body></html>\n")
    manifest = [[san.display(reg.path[k]), _kind(reg.path[k]),
                 str((reg.current_registration(k)[1] or {}).get("size_bytes") or ""), st[k][1] or "", st[k][2] or "",
                 st[k][0], (reg.producer[k].get("job_id") or "no registrado") if k in reg.producer else "sin productor"]
                for k in pk]
    return {"html": doc, "manifest": manifest, "root": root, "out_dir": out_dir, "log": log, "products": pk,
            "states": {s0: sum(1 for k in pk if st[k][0] == s0) for s0 in sorted({st[k][0] for k in pk})},
            "chain": len(chain_jobs), "warnings": rep_warn}


MANIFEST_COLS = ["producto", "tipo", "tamano_bytes", "sha256_registrado", "sha256_actual", "estado", "job_id_productor"]


def write_manifest(rows: list[list[str]], out: Path) -> None:
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(MANIFEST_COLS)
        w.writerows(rows)
