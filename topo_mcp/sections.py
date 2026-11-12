"""H52: eje con abscisado (K0+000), perfil longitudinal y secciones transversales sobre un MDT.

- Abscisa = start_station_m + distancia a lo largo del eje en el sentido digitalizado (reverse=True lo invierte).
- Secciones en las abscisas múltiplos redondos de interval_m, en el inicio, en el fin y, con at_vertices, en los vértices
  del eje que giran al menos vertex_min_deflection_deg (5° por defecto; con 0, en todos): los puntos singulares (PI de
  tangentes), no los vértices densos con que se aproxima una curva. Sin duplicar abscisas a menos de 1 mm.
- Dirección: perpendicular a la tangente; en un vértice, perpendicular a la bisectriz de las direcciones de los dos
  tramos (en un polígono regular, radial). Convención (la de Civil 3D): desplazamiento negativo a la IZQUIERDA y positivo a
  la DERECHA, mirando en el sentido del abscisado.
- Muestras de −left_m a +right_m cada step_m (0, los extremos incluidos). Cota con terrain._bilinear, el mismo de
  extract_profile; fuera del dato, vacía. Confianza: banda 1 de *_confianza.tif (distancia al dato), si existe.
- El perfil longitudinal muestrea el eje cada step_m, en sus vértices y en las abscisas de las secciones, con la misma
  función de punto: la cota de una sección en el desplazamiento 0 es la del perfil en su abscisa.
Los intervalos y anchos por defecto son valores de la herramienta, no de una norma.
"""
from __future__ import annotations

import csv
import math
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from osgeo import gdal, ogr, osr
from shapely import wkt as shapely_wkt
from shapely.geometry import LineString
from shapely.strtree import STRtree

from . import dxf_civil3d
from .terrain import _bilinear
from .workspace import ToolError

DEDUPE_M = 1e-3              # dos abscisas a menos de 1 mm son la misma sección
MAX_SAMPLES = 20_000_000
# Capas del DXF (nombre, color ACI, grosor en centésimas de mm): convención editable en CAD, no una norma.
DXF_LAYERS = (("EJE", 1, 35), ("SECCION_PLANTA", 8, 18), ("ABSCISA_TEXTO", 7, 18), ("SECCION_PERFIL", 30, 25),
              ("SECCION_EJE", 1, 18), ("SECCION_TEXTO", 7, 18), ("SECCION_ORIGEN", 8, 13))
DXF_TEXT_LAYERS = ("ABSCISA_TEXTO", "SECCION_TEXTO")
DXF_DESIGN_LAYER = ("SECCION_DISENO", 5, 30)                      # H52 paso 2: rasante y sección de diseño


# ------------------------------------------------------------------------------------------------- eje

def _same_horizontal(srs: osr.SpatialReference, dtm_crs) -> bool:
    from .breaklines import _same_horizontal as same
    return same(srs, dtm_crs)


def load_axis(axis: str | list, dtm_crs) -> tuple[np.ndarray, list[str]]:
    """Vértices (n, 2) del eje: archivo OGR con UNA línea, WKT LINESTRING o lista de coordenadas. La Z se ignora."""
    warns: list[str] = []
    if isinstance(axis, (list, tuple)):
        v = np.array([[float(p[0]), float(p[1])] for p in axis], dtype=np.float64)
    elif isinstance(axis, str) and Path(axis).exists():
        p = Path(axis)
        ds = ogr.Open(str(p))
        if ds is None:
            raise ToolError(f"No puedo abrir el eje con OGR: {p}")
        found = []
        for li in range(ds.GetLayerCount()):
            lyr = ds.GetLayerByIndex(li)
            srs = lyr.GetSpatialRef()
            lyr.ResetReading()
            for f in lyr:
                g = f.GetGeometryRef()
                if g is None:
                    continue
                t = ogr.GT_Flatten(g.GetGeometryType())
                if t not in (ogr.wkbLineString, ogr.wkbMultiLineString):
                    continue
                parts = [g] if t == ogr.wkbLineString else [g.GetGeometryRef(i) for i in range(g.GetGeometryCount())]
                name = None
                for fld in ("name", "Name", "NAME", "nombre", "Layer"):
                    if f.GetFieldIndex(fld) >= 0 and f.GetField(fld):
                        name = str(f.GetField(fld))
                        break
                for k, part in enumerate(parts):
                    lab = f"{lyr.GetName()}#{f.GetFID()}" + (f".{k}" if len(parts) > 1 else "") + (f" ({name})" if name else "")
                    found.append((lab, np.array(part.GetPoints(), dtype=np.float64)[:, :2], srs))
        if not found:
            raise ToolError(f"{p.name} no tiene ninguna línea para el eje.")
        if len(found) > 1:
            raise ToolError(f"{p.name} tiene {len(found)} líneas y el eje debe ser una sola: "
                            + ", ".join(x[0] for x in found[:20]) + (" …" if len(found) > 20 else "")
                            + ". Deja solo el eje en el archivo o únelo en una polilínea.")
        lab, v, srs = found[0]
        if srs is None:
            warns.append(f"{p.name} no declara CRS: se asume el del MDT.")
        elif dtm_crs is not None and not _same_horizontal(srs, dtm_crs):
            raise ToolError(f"El eje ({p.name}) está en «{srs.GetName()}» y el MDT en otro CRS. Reproyéctalo al CRS del MDT.")
    elif isinstance(axis, str):
        try:
            g = shapely_wkt.loads(axis)
        except Exception as e:  # noqa: BLE001 - se informa como error de entrada
            raise ToolError(f"El eje no es un archivo existente ni un WKT válido: {e}") from None
        if g.geom_type != "LineString":
            raise ToolError("El eje en WKT debe ser un LINESTRING.")
        v = np.asarray(g.coords, dtype=np.float64)[:, :2]
    else:
        raise ToolError("axis debe ser un archivo, un WKT LINESTRING o una lista de coordenadas.")
    if len(v):
        v = v[np.r_[True, np.hypot(*np.diff(v, axis=0).T) > 1e-9]]
    if len(v) < 2:
        raise ToolError("El eje necesita al menos dos vértices distintos.")
    return v, warns


class Axis:
    """Polilínea del eje con su abscisado."""

    def __init__(self, v: np.ndarray, start_station: float):
        self.v = v
        seg = np.diff(v, axis=0)
        self.len = np.hypot(seg[:, 0], seg[:, 1])
        self.u = seg / self.len[:, None]
        self.cum = np.r_[0.0, np.cumsum(self.len)]
        self.length = float(self.cum[-1])
        self.st0 = float(start_station)
        self.closed = len(v) > 3 and float(np.hypot(*(v[0] - v[-1]))) <= 1e-9

    def _seg(self, s: np.ndarray) -> np.ndarray:
        return np.clip(np.searchsorted(self.cum, s, side="right") - 1, 0, len(self.len) - 1)

    def point(self, s: np.ndarray) -> np.ndarray:
        """Punto del eje a la distancia s (la MISMA función para secciones y perfil)."""
        s = np.asarray(s, dtype=np.float64)
        k = self._seg(s)
        return self.v[k] + (s - self.cum[k])[:, None] * self.u[k]

    def deflection_deg(self) -> np.ndarray:
        """Giro |Δazimut| en cada vértice interior (grados); en un eje cerrado, también en el de cierre (índice 0)."""
        d = np.zeros(len(self.v))
        for i in range(1, len(self.v) - 1):
            c = float(np.clip(np.dot(self.u[i - 1], self.u[i]), -1.0, 1.0))
            d[i] = math.degrees(math.acos(c))
        if self.closed:
            c = float(np.clip(np.dot(self.u[-1], self.u[0]), -1.0, 1.0))
            d[0] = d[-1] = math.degrees(math.acos(c))
        return d

    def tangent(self, s: np.ndarray, vertex: np.ndarray) -> np.ndarray:
        """Tangente unitaria; en un vértice interior (vertex[i] = índice o −1), la bisectriz de las dos direcciones."""
        k = self._seg(np.asarray(s, dtype=np.float64))
        t = self.u[k].copy()
        n = len(self.v)
        for i, vi in enumerate(vertex):
            if 0 < vi < n - 1 or (self.closed and vi in (0, n - 1)):
                prev, nxt = (len(self.u) - 1, 0) if vi in (0, n - 1) else (vi - 1, vi)
                b = self.u[prev] + self.u[nxt]
                nb = math.hypot(*b)
                t[i] = b / nb if nb > 1e-12 else self.u[nxt]
        return t


def station_label(st: float, n_dec: int, sep: str) -> str:
    """K{km}+{m:03d} con n_dec decimales y el separador sep; p. ej. K1+240, K0+012,5."""
    q = round(abs(st), n_dec)
    km = int(q // 1000)
    m = q - 1000 * km
    if round(m, n_dec) >= 1000:
        km, m = km + 1, 0.0
    width = 3 + (n_dec + 1 if n_dec else 0)
    txt = f"{m:0{width}.{n_dec}f}".replace(".", sep)
    return f"{'-' if st < 0 and q > 0 else ''}K{km}+{txt}"


NON_ROUND_DEC = 2                                                  # inicio, fin y vértices: al centímetro


def station_text(st: float, interval: float, n_dec: int, sep: str) -> str:
    """Rótulo de una abscisa cualquiera: con los decimales del intervalo si es redonda (múltiplo de interval a < 1 mm),
    y si no, al centímetro (K1+234,57): un rótulo nunca redondea una abscisa que no es redonda."""
    rnd = abs(st - interval * round(st / interval)) < DEDUPE_M
    return station_label(st, n_dec if rnd else NON_ROUND_DEC, sep)


def section_positions(ax: Axis, interval: float, at_vertices: bool,
                      min_deflection_deg: float = 5.0) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """(s, índice de vértice o −1, tipo) de cada sección, ordenadas. Candidatas a menos de 1 mm se unen en una sola:
    se queda la abscisa (y el vértice) de la de más prioridad (inicio o fin > vértice > redonda), y el tipo lleva
    todos los de la unión («redonda+vertice»). Una redonda que cae en un vértice usa así la bisectriz del vértice."""
    st_a, st_b = ax.st0, ax.st0 + ax.length
    k0, k1 = math.ceil(st_a / interval - 1e-12), math.floor(st_b / interval + 1e-12)
    cand: list[tuple[float, int, str, int]] = [(0.0, 0, "inicio", 0), (ax.length, len(ax.v) - 1, "fin", 0)]
    cand += [(min(max(k * interval - st_a, 0.0), ax.length), -1, "redonda", 2) for k in range(k0, k1 + 1)]
    if at_vertices:
        defl = ax.deflection_deg()
        cand += [(float(ax.cum[i]), i, "vertice", 1) for i in range(1, len(ax.v) - 1)
                 if defl[i] >= min_deflection_deg - 1e-12]
    cand.sort(key=lambda c: c[0])
    groups: list[list[tuple[float, int, str, int]]] = []
    for c in cand:
        if groups and c[0] - groups[-1][0][0] < DEDUPE_M:
            groups[-1].append(c)
        else:
            groups.append([c])
    s_out, v_out, k_out = [], [], []
    for g in groups:
        best = min(g, key=lambda c: c[3])
        vi = best[1] if best[1] >= 0 else next((c[1] for c in g if c[1] >= 0), -1)
        kinds = []
        for kk in ("inicio", "fin", "vertice", "redonda"):
            if any(c[2] == kk for c in g):
                kinds.append(kk)
        s_out.append(best[0])
        v_out.append(vi)
        k_out.append("+".join(kinds))
    return np.array(s_out), np.array(v_out, dtype=np.int64), k_out


def _offsets(left: float, right: float, step: float) -> np.ndarray:
    o = np.r_[-np.arange(0, left, step)[1:], np.arange(0, right, step), -left, right, 0.0]
    return np.unique(np.round(o, 9))


def _sample_conf(conf: Path | None, xy: np.ndarray) -> np.ndarray | None:
    if conf is None or not conf.exists():
        return None
    with rasterio.open(conf) as ds:
        b1 = ds.read(1).astype(np.float64)
        T, nod = ds.transform, ds.nodata
    inv = ~T
    c = np.floor(inv.a * xy[:, 0] + inv.b * xy[:, 1] + inv.c).astype(np.int64)
    r = np.floor(inv.d * xy[:, 0] + inv.e * xy[:, 1] + inv.f).astype(np.int64)
    ok = (c >= 0) & (c < b1.shape[1]) & (r >= 0) & (r < b1.shape[0])
    out = np.full(len(xy), np.nan)
    out[ok] = b1[r[ok], c[ok]]
    if nod is not None:
        out[out == nod] = np.nan
    return out


# ------------------------------------------------------------------------------------------------- cálculo

def compute(raster: Path, axis_v: np.ndarray, interval: float, left: float, right: float, step: float | None,
            start_station: float, at_vertices: bool, reverse: bool, sep: str,
            min_deflection_deg: float = 5.0) -> dict[str, Any]:
    with rasterio.open(raster) as ds:
        band = ds.read(1).astype("float64")
        T, nodata, crs = ds.transform, ds.nodata, ds.crs
        res = abs(T.a)
    step = 0.5 * res if step is None else float(step)
    v = axis_v[::-1].copy() if reverse else axis_v
    ax = Axis(v, start_station)
    s, vert, kind = section_positions(ax, interval, at_vertices, min_deflection_deg)
    offs = _offsets(left, right, step)
    n_samp = len(s) * len(offs)
    if n_samp > MAX_SAMPLES:
        raise ToolError(f"Saldrían {n_samp:,} muestras de sección (tope {MAX_SAMPLES:,}): aumenta step_m o interval_m.")
    P = ax.point(s)
    t = ax.tangent(s, vert)
    nrm = np.c_[t[:, 1], -t[:, 0]]                                 # derecha, mirando en el sentido del abscisado
    xy = (P[:, None, :] + offs[None, :, None] * nrm[:, None, :]).reshape(-1, 2)
    z = _bilinear(band, T, xy, nodata).reshape(len(s), len(offs))
    conf = Path(raster).with_name(Path(raster).stem + "_confianza.tif")
    dist = _sample_conf(conf, xy)
    dist = dist.reshape(len(s), len(offs)) if dist is not None else None
    # Perfil longitudinal: cada paso, vértices, fin y las abscisas de las secciones; misma función de punto.
    base = np.unique(np.r_[np.arange(0.0, ax.length, step), ax.cum, ax.length])
    j = np.clip(np.searchsorted(s, base), 1, max(len(s) - 1, 1))
    near = np.minimum(np.abs(base - s[np.minimum(j, len(s) - 1)]), np.abs(base - s[j - 1]))
    sp = np.unique(np.r_[base[near > 1e-9], s])                    # las abscisas de las secciones, sin redondeos
    Pp = ax.point(sp)
    zp = _bilinear(band, T, Pp, nodata)
    distp = _sample_conf(conf, Pp)
    # Cruces entre secciones dentro de su ancho (en planta).
    a = P - left * nrm
    b = P + right * nrm
    lines = [LineString([tuple(a[i]), tuple(b[i])]) for i in range(len(s))]
    tree = STRtree(lines)
    pairs = set()
    for i, g in enumerate(lines):
        for j in tree.query(g, predicate="intersects"):
            j = int(j)
            if j > i and float(np.hypot(*(P[i] - P[j]))) > DEDUPE_M:
                pairs.add((i, j))
    crosses = np.zeros(len(s), np.int64)
    for i, j in pairs:
        crosses[i] += 1
        crosses[j] += 1
    n_dec = dxf_civil3d.decimals(interval)
    st = ax.st0 + s
    labels = [station_label(x, n_dec if "redonda" in k else NON_ROUND_DEC, sep) for x, k in zip(st, kind)]
    return {"axis": ax, "s": s, "station": st, "labels": labels, "kind": kind, "interval": interval,
            "vertex": vert, "P": P, "tangent": t, "normal": nrm, "offsets": offs, "z": z, "dist": dist,
            "profile": {"s": sp, "station": ax.st0 + sp, "xy": Pp, "z": zp, "dist": distp},
            "crossing_pairs": sorted(pairs), "crosses": crosses, "step": step, "res": res, "crs": crs,
            "n_dec": n_dec, "sep": sep, "conf_file": str(conf) if conf.exists() else None}


# ------------------------------------------------------------------------------------------------- salidas

def _fmt(x: float, nd: int = 4) -> str:
    return "" if x is None or not np.isfinite(x) else f"{x:.{nd}f}"


def write_csv(c: dict, out: Path, summary: Path, sheet: dict | None, design: dict | None = None) -> None:
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["abscisa_m", "abscisa", "desplazamiento_m", "x", "y", "z", "dist_dato_m"])
        for i in range(len(c["s"])):
            for j, o in enumerate(c["offsets"]):
                x, y = c["P"][i] + o * c["normal"][i]
                d = c["dist"][i, j] if c["dist"] is not None else np.nan
                w.writerow([f"{c['station'][i]:.4f}", c["labels"][i], f"{o:.4f}", f"{x:.4f}", f"{y:.4f}",
                            _fmt(c["z"][i, j]), _fmt(d, 3)])
    with open(summary, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["abscisa_m", "abscisa", "tipo", "x_eje", "y_eje", "dir_derecha_x", "dir_derecha_y", "muestras",
                    "sin_cota", "frac_medida", "frac_a_1_celda", "cruces", "dxf_origen_x", "dxf_origen_y",
                    "dxf_cota_base"] + (["cota_rasante_m", "terreno_menos_rasante_m"] if design is not None else []))
        j0 = int(np.flatnonzero(np.abs(c["offsets"]) < 1e-12)[0])
        for i, st in enumerate(_section_stats(c)):
            o = (sheet or {}).get(i, (None, None, None))
            w.writerow([f"{c['station'][i]:.4f}", c["labels"][i], c["kind"][i], f"{c['P'][i, 0]:.4f}",
                        f"{c['P'][i, 1]:.4f}", f"{c['normal'][i, 0]:.12f}", f"{c['normal'][i, 1]:.12f}",
                        st["samples"], st["no_data"], f"{st['frac_measured']:.4f}",
                        "" if st["frac_within_1_cell"] is None else f"{st['frac_within_1_cell']:.4f}",
                        int(c["crosses"][i]), _fmt(o[0], 4), _fmt(o[1], 4), _fmt(o[2], 3)]
                       + ([_fmt(design["zr"][i]), _fmt(c["z"][i, j0] - design["zr"][i])] if design is not None else []))


def _section_stats(c: dict) -> list[dict]:
    out = []
    for i in range(len(c["s"])):
        zi = c["z"][i]
        ok = np.isfinite(zi)
        d = c["dist"][i] if c["dist"] is not None else None
        out.append({"samples": int(len(zi)), "no_data": int((~ok).sum()), "frac_measured": float(ok.mean()),
                    "frac_within_1_cell": None if d is None else float(np.mean(np.isfinite(d) & (d <= c["res"] + 1e-9)))})
    return out


def write_profile(c: dict, out_csv: Path, design: dict | None = None) -> None:
    p = c["profile"]
    zr = design["zr_profile"] if design is not None else None
    gr = 100 * design["grade"].slope(p["station"]) if design is not None else None   # H52 paso 3: derivada analítica
    with open(out_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["abscisa_m", "abscisa", "x", "y", "z", "dist_dato_m"]
                   + (["cota_rasante_m", "terreno_menos_rasante_m", "pendiente_rasante_pct"] if zr is not None else []))
        for k in range(len(p["s"])):
            d = p["dist"][k] if p["dist"] is not None else np.nan
            w.writerow([f"{p['station'][k]:.4f}", station_text(p["station"][k], c["interval"], c["n_dec"], c["sep"]), f"{p['xy'][k, 0]:.4f}",
                        f"{p['xy'][k, 1]:.4f}", _fmt(p["z"][k]), _fmt(d, 3)]
                       + ([_fmt(zr[k]), _fmt(p["z"][k] - zr[k]), _fmt(round(gr[k], 6) + 0.0, 6)]   # sin «-0.000000»
                          if zr is not None else []))


def _grade_labels(axp, g, lo: float, hi: float, sep: str) -> None:
    """H52 paso 3, criterio 8: sobre cada curva (en el PIV, donde iba «Lv = … m»; en un columpio, debajo del PIV para no
    cruzar la rasante ni tapar el punto bajo), A, K y Lv; sobre cada tangente, su
    pendiente (en el centro de su parte dentro del eje, debajo de la línea); el punto alto o bajo, marcado."""
    from .design import fmt_pct
    tol = 1e-6
    for i in range(1, len(g.s) - 1):
        sp, zp, lv = float(g.s[i]), float(g.z[i]), float(g.lv[i])
        if lv <= 0 or not (lo - tol <= sp <= hi + tol):
            continue
        cv = g.curve(i)
        k = "–" if cv["k_m_por_pct"] is None else f"{cv['k_m_por_pct']:.1f}".replace(".", sep)
        sag = cv["a_pct"] > 0                      # columpio: el PIV queda debajo de la rasante; el rótulo, debajo del PIV
        axp.annotate(f"A = {fmt_pct(cv['a_pct'], sep)} %  K = {k}  Lv = {f'{lv:g}'.replace('.', sep)} m", (sp, zp),
                     textcoords="offset points", xytext=(0, -8 if sag else 8), ha="center", va="top" if sag else "baseline",
                     fontsize=7, color="#1565c0")
    for t in g.tangents():
        a, b = max(t["abscisa_inicio_m"], lo), min(t["abscisa_fin_m"], hi)
        if b - a <= tol:
            continue
        m = (a + b) / 2
        axp.annotate(f"{fmt_pct(t['pendiente_pct'], sep)} %", (m, float(g(m)[0])), textcoords="offset points",
                     xytext=(0, -12), ha="center", va="top", fontsize=7, color="#0d47a1")
    hi_lo = [(g.curve(i)["punto_alto_bajo"], g.curve(i)["a_pct"] < 0) for i in range(1, len(g.s) - 1)]
    for alto in (True, False):
        pts = [v for v, a in hi_lo if v is not None and a == alto and lo - tol <= v["abscisa_m"] <= hi + tol]
        if pts:
            axp.plot([v["abscisa_m"] for v in pts], [v["cota"] for v in pts], "^" if alto else "v", color="#c62828",
                     ms=5, label="punto alto" if alto else "punto bajo")


def _fit_annotations(fig, ax, pad_px: float = 4.0) -> None:
    """Amplía los límites de los ejes hasta que todos los rótulos (annotate) queden dentro del marco, con pad_px de
    margen. Los rótulos van desplazados en puntos, así que se itera: al ampliar, la escala de los datos cambia."""
    for _ in range(6):
        fig.canvas.draw()
        r = fig.canvas.get_renderer()
        a = ax.get_window_extent(r)
        boxes = [t.get_window_extent(r) for t in ax.texts]
        if not boxes:
            return
        d = [max(0.0, a.x0 + pad_px - min(b.x0 for b in boxes)), max(0.0, max(b.x1 for b in boxes) + pad_px - a.x1),
             max(0.0, a.y0 + pad_px - min(b.y0 for b in boxes)), max(0.0, max(b.y1 for b in boxes) + pad_px - a.y1)]
        if max(d) <= 0.5:
            return
        (x0, x1), (y0, y1) = ax.get_xlim(), ax.get_ylim()
        sx, sy = (x1 - x0) / a.width, (y1 - y0) / a.height
        ax.set_xlim(x0 - 1.1 * d[0] * sx, x1 + 1.1 * d[1] * sx)
        ax.set_ylim(y0 - 1.1 * d[2] * sy, y1 + 1.1 * d[3] * sy)


def render_profile(c: dict, out_png: Path, title: str, sep: str, design: dict | None = None) -> Path:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    p = c["profile"]
    fig, axp = plt.subplots(figsize=(12, 4))
    axp.plot(p["station"], p["z"], color="#5d4037", lw=1.3)
    zf = p["z"][np.isfinite(p["z"])]
    if len(zf):
        axp.fill_between(p["station"], p["z"], zf.min(), color="#d7ccc8", alpha=0.6)
    if design is not None:
        g = design["grade"]
        axp.plot(p["station"], design["zr_profile"], color="#1565c0", lw=1.4, label="rasante")
        inr = (g.s >= p["station"][0] - 1e-6) & (g.s <= p["station"][-1] + 1e-6)
        axp.plot(g.s[inr], g.z[inr], "o", color="#1565c0", ms=4, mfc="white", label="PIV")
        _grade_labels(axp, g, float(p["station"][0]), float(p["station"][-1]), sep)
        axp.legend(loc="best", fontsize=8)
    red = [k for k, kk in enumerate(c["kind"]) if "redonda" in kk]
    ticks = c["station"][red] if red else c["station"]
    if len(ticks) > 12:
        ticks = ticks[:: math.ceil(len(ticks) / 12)]
    axp.set_xticks(ticks)
    axp.set_xticklabels([station_text(x, c["interval"], c["n_dec"], sep) for x in ticks], rotation=30, ha="right")
    axp.set_xlabel("Abscisa")
    axp.set_ylabel("Cota (m)")
    axp.grid(alpha=0.3)
    axp.set_title(title)
    fig.tight_layout()
    if design is not None:                                         # H52 paso 3: los rótulos, dentro del marco
        _fit_annotations(fig, axp)
        fig.tight_layout()
        _fit_annotations(fig, axp)
    fig.savefig(out_png, dpi=130)
    plt.close(fig)
    return out_png


def _srs(crs) -> osr.SpatialReference | None:
    if crs is None:
        return None
    s = osr.SpatialReference()
    s.ImportFromWkt(crs.to_wkt())
    s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s


def write_gpkg(c: dict, out: Path, interval: float, design: dict | None = None) -> None:
    srs = _srs(c["crs"])
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(str(out))
    ax = c["axis"]
    le = ds.CreateLayer("eje", srs, ogr.wkbLineString)
    for name, t in (("abscisa_inicial_m", ogr.OFTReal), ("abscisa_final_m", ogr.OFTReal), ("longitud_m", ogr.OFTReal)):
        le.CreateField(ogr.FieldDefn(name, t))
    f = ogr.Feature(le.GetLayerDefn())
    f.SetGeometry(ogr.CreateGeometryFromWkt(LineString(ax.v).wkt))
    f.SetField("abscisa_inicial_m", ax.st0)
    f.SetField("abscisa_final_m", ax.st0 + ax.length)
    f.SetField("longitud_m", ax.length)
    le.CreateFeature(f)
    ls = ds.CreateLayer("secciones", srs, ogr.wkbLineString)
    for name, t in (("abscisa_m", ogr.OFTReal), ("abscisa", ogr.OFTString), ("tipo", ogr.OFTString),
                    ("muestras", ogr.OFTInteger), ("sin_cota", ogr.OFTInteger), ("frac_medida", ogr.OFTReal),
                    ("cruces", ogr.OFTInteger), ("cruza", ogr.OFTInteger)):
        ls.CreateField(ogr.FieldDefn(name, t))
    left, right = -c["offsets"][0], c["offsets"][-1]
    for i, st in enumerate(_section_stats(c)):
        a = c["P"][i] - left * c["normal"][i]
        b = c["P"][i] + right * c["normal"][i]
        f = ogr.Feature(ls.GetLayerDefn())
        f.SetGeometry(ogr.CreateGeometryFromWkt(LineString([tuple(a), tuple(b)]).wkt))
        f.SetField("abscisa_m", float(c["station"][i]))
        f.SetField("abscisa", c["labels"][i])
        f.SetField("tipo", c["kind"][i])
        f.SetField("muestras", st["samples"])
        f.SetField("sin_cota", st["no_data"])
        f.SetField("frac_medida", st["frac_measured"])
        f.SetField("cruces", int(c["crosses"][i]))
        f.SetField("cruza", int(c["crosses"][i] > 0))
        ls.CreateFeature(f)
    lp = ds.CreateLayer("abscisas", srs, ogr.wkbPoint)
    lp.CreateField(ogr.FieldDefn("abscisa_m", ogr.OFTReal))
    lp.CreateField(ogr.FieldDefn("abscisa", ogr.OFTString))
    st_a, st_b = ax.st0, ax.st0 + ax.length
    ks = range(math.ceil(st_a / interval - 1e-12), math.floor(st_b / interval + 1e-12) + 1)
    stations = sorted({st_a, st_b, *[k * interval for k in ks]})
    pts = ax.point(np.clip(np.array(stations) - st_a, 0, ax.length))
    for st, (x, y) in zip(stations, pts):
        f = ogr.Feature(lp.GetLayerDefn())
        f.SetGeometry(ogr.CreateGeometryFromWkt(f"POINT ({float(x)!r} {float(y)!r})"))
        f.SetField("abscisa_m", float(st))
        f.SetField("abscisa", station_text(st, interval, c["n_dec"], c["sep"]))
        lp.CreateFeature(f)
    if design is not None and design.get("sections") is not None:
        lc = ds.CreateLayer("chaflanes", srs, ogr.wkbLineString)
        for name, t in (("lado", ogr.OFTString), ("abscisa_inicial_m", ogr.OFTReal), ("abscisa_final_m", ogr.OFTReal),
                        ("secciones", ogr.OFTInteger)):
            lc.CreateField(ogr.FieldDefn(name, t))
        for side, key in (("izquierda", "xl"), ("derecha", "xr")):
            runs, run = [], []
            for i, r in enumerate(design["sections"]):
                if r["complete"]:
                    run.append(i)
                elif run:
                    runs.append(run)
                    run = []
            if run:
                runs.append(run)
            for run in runs:
                pts = [tuple(c["P"][i] + design["sections"][i][key] * c["normal"][i]) for i in run]
                f = ogr.Feature(lc.GetLayerDefn())
                f.SetGeometry(ogr.CreateGeometryFromWkt(LineString(pts if len(pts) > 1 else [pts[0], pts[0]]).wkt))
                f.SetField("lado", side)
                f.SetField("abscisa_inicial_m", float(c["station"][run[0]]))
                f.SetField("abscisa_final_m", float(c["station"][run[-1]]))
                f.SetField("secciones", len(run))
                lc.CreateFeature(f)
    ds = None


def sheet_layout(c: dict, exaggeration: float, label_height: float,
                 design: dict | None = None) -> dict[int, tuple[float, float, float]]:
    """Origen (x, y) y cota de referencia de cada sección en la cuadrícula de hojas del DXF, a la derecha de la planta.
    Vértice de la sección: (x_origen + desplazamiento, y_origen + (z − cota_base) × exageración)."""
    left, right = -c["offsets"][0], c["offsets"][-1]
    allx = np.r_[c["P"][:, 0] - left, c["P"][:, 0] + right, c["axis"].v[:, 0]]
    ally = np.r_[c["P"][:, 1] - left, c["P"][:, 1] + right, c["axis"].v[:, 1]]
    zr = []
    base = []
    for i in range(len(c["s"])):
        zi = c["z"][i][np.isfinite(c["z"][i])]
        if design is not None:
            zi = np.r_[zi, design["zr"][i], design_vertices(design, i)[1]]
        b = math.floor(zi.min()) if len(zi) else 0.0
        base.append(b)
        zr.append((zi.max() - b) if len(zi) else 0.0)
    cw = left + right + 4 * label_height + 5.0
    ch = max(zr, default=0.0) * exaggeration + (8 if design is not None else 6) * label_height + 5.0
    ncol = max(1, min(8, int(math.ceil(math.sqrt(len(c["s"]))))))
    gx0 = float(np.max(allx)) + 2 * cw
    gy0 = float(np.max(ally))
    out = {}
    for i in range(len(c["s"])):
        col, row = i % ncol, i // ncol
        out[i] = (gx0 + col * cw + left + 2 * label_height, gy0 - (row + 1) * ch + 3 * label_height, float(base[i]))
    return out


def design_vertices(design: dict, i: int) -> tuple[np.ndarray, np.ndarray]:
    """(x, z) de la sección de diseño de la sección i entre chaflanes; vacío si no hay sección típica o está incompleta."""
    from . import design as dsg
    if design.get("sections") is None or not design["sections"][i]["complete"]:
        return np.zeros(0), np.zeros(0)
    return dsg.design_polyline(design["sections"][i], design["template"])


def area_label(r: dict, sep: str) -> str:
    if not r["complete"]:
        return "incompleta"
    return (f"C = {r['a_cut']:.2f} m2  R = {r['a_fill']:.2f} m2").replace(".", sep)


def write_dxf(c: dict, out: Path, sheet: dict, exaggeration: float, label_height: float,
              design: dict | None = None) -> dict[str, int]:
    template = dxf_civil3d.header_template(DXF_LAYERS + ((DXF_DESIGN_LAYER,) if design is not None else ()))
    try:
        ds = ogr.GetDriverByName("DXF").CreateDataSource(str(out), options=[f"HEADER={template}"])
        lyr = ds.CreateLayer("entities", _srs(c["crs"]), ogr.wkbUnknown)

        def add(wkt: str, layer: str, style: str | None = None) -> None:
            f = ogr.Feature(lyr.GetLayerDefn())
            f.SetGeometry(ogr.CreateGeometryFromWkt(wkt))
            f.SetField("Layer", layer)
            if style:
                f.SetStyleString(style)
            lyr.CreateFeature(f)

        ax = c["axis"]
        add(LineString(ax.v).wkt, "EJE")
        left, right = -c["offsets"][0], c["offsets"][-1]
        n_poly = n_design = 0
        for i in range(len(c["s"])):
            a = c["P"][i] - left * c["normal"][i]
            b = c["P"][i] + right * c["normal"][i]
            add(LineString([tuple(a), tuple(b)]).wkt, "SECCION_PLANTA")
            # Rótulo en planta, junto al extremo izquierdo, girado con la sección y legible.
            ang = dxf_civil3d.normalize_angle(math.degrees(math.atan2(c["normal"][i, 1], c["normal"][i, 0])))
            q = a - 1.5 * label_height * c["normal"][i]
            add(f"POINT Z ({float(q[0])!r} {float(q[1])!r} 0)", "ABSCISA_TEXTO", dxf_civil3d.label_style(c["labels"][i], ang, label_height))
            # Hoja de la sección.
            ox, oy, zb = sheet[i]
            zi = c["z"][i]
            ok = np.isfinite(zi)
            run: list[tuple[float, float]] = []
            for o, z, g in zip(c["offsets"], zi, ok):
                if g:
                    run.append((ox + float(o), oy + (float(z) - zb) * exaggeration))
                elif run:
                    if len(run) >= 2:
                        add(LineString(run).wkt, "SECCION_PERFIL")
                        n_poly += 1
                    run = []
            if len(run) >= 2:
                add(LineString(run).wkt, "SECCION_PERFIL")
                n_poly += 1
            zmax = float(np.nanmax(zi)) if ok.any() else zb
            add(LineString([(ox, oy), (ox, oy + (zmax - zb) * exaggeration + label_height)]).wkt, "SECCION_EJE")
            add(f"POINT ({float(ox)!r} {float(oy)!r})", "SECCION_ORIGEN")
            add(f"POINT Z ({float(ox)!r} {float(oy - 1.5 * label_height)!r} 0)", "SECCION_TEXTO",
                dxf_civil3d.label_style(f"{c['labels'][i]}  base {zb:g} m", 0.0, label_height))
            if design is not None:
                xv, zv = design_vertices(design, i)
                if len(xv):
                    add(LineString([(ox + float(x), oy + (float(z) - zb) * exaggeration) for x, z in zip(xv, zv)]).wkt,
                        "SECCION_DISENO")
                    n_design += 1
                else:                       # rasante sola (o sección incompleta): marca de la rasante en el eje
                    yr = oy + (float(design["zr"][i]) - zb) * exaggeration
                    add(LineString([(ox - label_height, yr), (ox + label_height, yr)]).wkt, "SECCION_DISENO")
                if design.get("sections") is not None:
                    add(f"POINT Z ({float(ox)!r} {float(oy - 3.0 * label_height)!r} 0)", "SECCION_TEXTO",
                        dxf_civil3d.label_style(area_label(design["sections"][i], c["sep"]), 0.0, label_height))
        ds = None
    finally:
        gdal.Unlink(template)
    fixed = dxf_civil3d.rewrite_entities(out, DXF_TEXT_LAYERS)
    return {"profile_polylines": n_poly, "labels": fixed["labels"],
            **({"design_polylines": n_design} if design is not None else {})}
