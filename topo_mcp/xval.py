"""Validación cruzada del MDT por bloques (H60 paso 2).

*_confianza.tif dice a qué distancia del suelo medido está cada celda; esto mide cuánto se equivoca el MDT a esa
distancia, con los datos de la propia entrega. Se retienen puntos de suelo (al azar o por bloques cuadrados), se rehace
el MDT con los conservados con la MISMA cadena que create_surface y se compara la predicción con cada punto retenido.

- Cadena: tin_points, filters.delaunay y filters.faceraster en la rejilla anclada, con la huella de los datos de
  quality.data_footprint, que es lo que entrega create_surface(kind="dtm", method="tin", fill_gaps=False,
  gap_control=False). La predicción es la bilineal de check_accuracy (terrain._bilinear).
- e = MDT − punto (positivo: el MDT queda por encima). d = distancia horizontal del punto retenido al punto de suelo
  CONSERVADO más cercano. Los puntos sin predicción (fuera de la triangulación, en un triángulo excluido por
  tin_max_edge_m o en una celda sin dato) se cuentan aparte.
- Bloques: cuadrados de lado B anclados a múltiplos de B (B múltiplo de la resolución: caen en la rejilla anclada del
  MDT). Cada bloque se retiene con probabilidad f con todos sus puntos de suelo. La elección es un hash de (bloque,
  semilla, repetición, B): la misma semilla da lo mismo, sea cual sea la extensión leída.
- Incluye el ruido de los propios puntos y no es exactitud absoluta: un sesgo común a todos los puntos (datum,
  desplazamiento del vuelo) no se ve. Sin veredicto ni umbral.
"""

from __future__ import annotations

import csv
import json
import math
import time
from pathlib import Path
from typing import Any, Callable

import laspy
import numpy as np
from scipy import ndimage
from scipy.spatial import cKDTree

from . import ground, quality, terrain
from .qc import _chunks, load_polygons
from .workspace import ToolError, sibling_output

NODATA = -9999.0
NOISE = (7, 18)                      # las mismas clases de ruido que la huella de create_surface (data_footprint)
EDGES = (0.0, 0.5, 1.0, 2.0, 3.0, 5.0, 7.5, 10.0, 15.0, 20.0, 30.0, math.inf)
MIN_N = 30
INSUF = "insuficiente"
RANDOM = "azar"
MAX_CELLS = 400e6
LABEL = ("error de predicción del MDT frente a puntos de suelo retenidos: incluye el ruido de los propios puntos; "
         "no es exactitud absoluta")
LABEL_RANDOM = "optimista: casi no mide lejos de los datos"
CHAIN = ("misma cadena que create_surface(kind='dtm', method='tin', fill_gaps=False, gap_control=False): tin_points, "
         "filters.delaunay y filters.faceraster en la rejilla anclada, huella de los datos y bilineal de check_accuracy")
NOT_APPLIED = "no se aplican el control de huecos ni las líneas de quiebre"
BLOCKS = ("cuadrados de lado B anclados a múltiplos de B, sobre la rejilla anclada del MDT; cada bloque se retiene con "
          "probabilidad f, con todos sus puntos de suelo")
SIGN = "e = MDT − punto: positivo cuando el MDT queda por encima del punto"
DIST = "d = distancia horizontal de cada punto retenido al punto de suelo conservado más cercano"
BLOCK_IDS = "bloque (i, j) = (floor(X / B), floor(Y / B)), con X e Y leídas del archivo (sin la perturbación de tin_points)"
# E2 (Enmienda 1 de la DT): con bloques grandes en áreas pequeñas el RMSE varía mucho entre sorteos (PNOA, 40 m, 16
# sorteos: de 50 a 134 cm). Umbrales elegidos por la DT, no normativos.
MIN_BLOCKS = 30
MAX_RATIO = 1.5
UNSTABLE = "estimación inestable"
UNSTABLE_HINT = "Sube repeats (o usa un área mayor) antes de citar esta cifra; la mediana y el P95 de |e| son más estables."
AREA = ("fracción del área del MDT (con todos los puntos de suelo) por distancia al suelo; la misma magnitud que la "
        "banda 1 de *_confianza.tif: de centro de celda a centro de celda con suelo, en saltos discretos (0, res, "
        "res·√2, 2·res…); un valor justo en un límite cae en el intervalo superior (a 0,5 m, las vecinas de una celda "
        "con suelo caen en [0,5, 1)). La d de la tabla de error es de punto a punto y continua: las dos pueden diferir "
        "hasta res·√2/2")

_GOLD = np.uint64(0x9E3779B97F4A7C15)
_M1, _M2 = np.uint64(0xBF58476D1CE4E5B9), np.uint64(0x94D049BB133111EB)


# ------------------------------------------------------------------------------------------------- azar determinista

def _mix(h: np.ndarray) -> np.ndarray:
    with np.errstate(over="ignore"):
        h = h + _GOLD
        h = h ^ (h >> np.uint64(30))
        h = h * _M1
        h = h ^ (h >> np.uint64(27))
        h = h * _M2
        return h ^ (h >> np.uint64(31))


def _uniform(keys: list[np.ndarray]) -> np.ndarray:
    """Número en [0, 1) por elemento, función solo de sus claves (splitmix64 encadenado)."""
    h = np.zeros(len(keys[0]), np.uint64)
    for k in keys:
        h = _mix(h ^ np.asarray(k).astype(np.int64).view(np.uint64))
    return (h >> np.uint64(11)).astype(np.float64) * 2.0 ** -53


def block_index(block: float, x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Índices (i, j) del bloque de lado B: i = floor(X / B), j = floor(Y / B), con las coordenadas leídas."""
    return np.floor(x / block).astype(np.int64), np.floor(y / block).astype(np.int64)


def hold_mask(block: float | None, x: np.ndarray, y: np.ndarray, phash: np.ndarray, f: float, seed: int,
              rep: int) -> tuple[np.ndarray, np.ndarray | None]:
    """Puntos retenidos y bloques retenidos (con puntos de suelo), (i, j) ordenados. block None: cada punto al azar."""
    n = len(x)
    s, r = np.full(n, seed, np.int64), np.full(n, rep, np.int64)
    if block is None:
        return _uniform([phash.view(np.int64), s, r, np.zeros(n, np.int64)]) < f, None
    bi, bj = block_index(block, x, y)
    held = _uniform([bi, bj, s, r, np.full(n, int(round(block * 1000)), np.int64)]) < f
    blocks = np.unique(np.c_[bi[held], bj[held]], axis=0) if held.any() else np.zeros((0, 2), np.int64)
    return held, blocks


def mask_from_blocks(block: float, x: np.ndarray, y: np.ndarray, blocks: list[list[int]]) -> np.ndarray:
    """Máscara de los puntos de los bloques listados (para rehacer una repetición desde el JSON)."""
    bi, bj = block_index(block, x, y)
    if not len(blocks):
        return np.zeros(len(x), bool)
    b = np.asarray(blocks, np.int64)
    key = lambda i, j: (i.astype(np.int64) << 32) ^ (j.astype(np.int64) & 0xFFFFFFFF)  # noqa: E731
    return np.isin(key(bi, bj), key(b[:, 0], b[:, 1]))


# ------------------------------------------------------------------------------------------------- datos

class Data:
    """Suelo de la entrega (clase 2 sin withheld, dentro del aoi) y la rejilla anclada con la huella."""

    def __init__(self) -> None:
        self.files: list[str] = []
        self.warns: list[str] = []
        self.arr: np.ndarray | None = None
        self.tp: np.ndarray | None = None
        self.T = None
        self.w = self.h = 0
        self.res = 0.0
        self.foot: np.ndarray | None = None
        self.geom = None
        self.crs = None
        self.withheld_ground = 0


def _crs_of(path: Path):
    try:
        with laspy.open(path) as f:
            return f.header.parse_crs()
    except Exception as e:  # noqa: BLE001 - se declara: el archivo no tiene CRS legible
        raise ToolError(f"{path.name}: no se pudo leer la cabecera ({type(e).__name__}: {e}).") from e


def prepare(files: list[Path], aoi: str | None, resolution: float, allow_unknown_crs: bool) -> Data:
    d = Data()
    d.res = resolution
    d.files = [p.name for p in files]
    crss = []
    lo, hi = np.full(2, np.inf), np.full(2, -np.inf)
    gps = True
    for p in files:
        c = _crs_of(p)
        if c is not None:
            hc = c.sub_crs_list[0] if c.is_compound else c
            if not hc.is_projected:
                raise ToolError(f"{p.name} está en coordenadas geográficas ({c.name}): reproyecta la entrega antes.")
            crss.append(c)
        with laspy.open(p) as f:
            hd = f.header
            lo = np.minimum(lo, hd.mins[:2])
            hi = np.maximum(hi, hd.maxs[:2])
            gps &= "gps_time" in hd.point_format.dimension_names
    if any(c != crss[0] for c in crss[1:]):
        raise ToolError("Los archivos de la entrega tienen CRS distintos: reproyéctalos a uno solo.")
    d.crs = crss[0] if crss else None
    if d.crs is None:
        if not allow_unknown_crs:
            raise ToolError("Ningún archivo declara CRS. Asígnalo o confirma que las coordenadas ya están en metros con "
                            "allow_unknown_crs=True.")
        d.warns.append("Ningún archivo declara CRS: se asume que las coordenadas están en metros (allow_unknown_crs).")
    elif len(crss) < len(files):
        d.warns.append("Algún archivo no declara CRS: se toma el de los demás.")
    bx0, by0, bx1, by1 = float(lo[0]), float(lo[1]), float(hi[0]), float(hi[1])
    if aoi:
        d.geom = load_polygons(aoi, d.crs, d.warns, "aoi")
        a0, b0, a1, b1 = d.geom.bounds
        bx0, by0, bx1, by1 = max(bx0, a0), max(by0, b0), min(bx1, a1), min(by1, b1)
        if bx0 >= bx1 or by0 >= by1:
            raise ToolError("El aoi no se solapa con la extensión de la entrega.")
    T, w, h = quality.grid_from_bounds(bx0, by0, bx1, by1, resolution)
    if w * h > MAX_CELLS:
        raise ToolError(f"Saldrían ~{w * h / 1e6:.0f} millones de celdas; aumenta la resolución o usa un aoi.")
    d.T, d.w, d.h = T, w, h
    allc = np.zeros((h, w), np.int32)
    parts: list[tuple[np.ndarray, ...]] = []
    if d.geom is not None:
        import shapely
        shapely.prepare(d.geom)
    for p in files:
        try:
            for ch in _chunks(p):
                cls = np.asarray(ch.classification, np.uint8)
                x, y = np.asarray(ch.x, np.float64), np.asarray(ch.y, np.float64)
                keep = ~np.isin(cls, NOISE)
                col = np.floor((x[keep] - T.c) / T.a).astype(np.int64)
                row = np.floor((y[keep] - T.f) / T.e).astype(np.int64)
                ok = (col >= 0) & (col < w) & (row >= 0) & (row < h)
                np.add.at(allc, (row[ok], col[ok]), 1)
                wh = np.asarray(ch.withheld, bool)
                g = cls == 2
                d.withheld_ground += int((g & wh).sum())
                g &= ~wh
                if d.geom is not None and g.any():
                    import shapely
                    gi = np.flatnonzero(g)
                    g[gi] = shapely.contains_xy(d.geom, x[gi], y[gi])
                if g.any():
                    t = np.asarray(ch.gps_time, np.float64)[g] if gps else None
                    parts.append((x[g], y[g], np.asarray(ch.z, np.float64)[g], t))
        except Exception as e:  # noqa: BLE001 - se declara: se usan los puntos legibles
            d.warns.append(f"{p.name}: lectura incompleta ({type(e).__name__}: {e}); se usan los puntos legibles.")
    fields = [("X", "f8"), ("Y", "f8"), ("Z", "f8")] + ([("GpsTime", "f8")] if gps else [])
    arr = np.zeros(sum(len(q[0]) for q in parts), dtype=fields)
    if parts:
        arr["X"] = np.concatenate([q[0] for q in parts])
        arr["Y"] = np.concatenate([q[1] for q in parts])
        arr["Z"] = np.concatenate([q[2] for q in parts])
        if gps:
            arr["GpsTime"] = np.concatenate([q[3] for q in parts])
    if len(arr) < 10:
        raise ToolError(f"Hay {len(arr)} puntos de suelo (clase 2 sin withheld"
                        + (" dentro del aoi" if d.geom is not None else "") + "): se necesitan al menos 10.")
    if d.withheld_ground:
        d.warns.append(f"{d.withheld_ground} puntos de suelo withheld excluidos; create_surface sí los triangula, así que "
                       "este MDT no es el suyo al bit.")
    d.arr = arr
    d.tp = ground.tin_points(arr)
    # Huella de quality.data_footprint: celdas con puntos sin ruido, cierre de 2 celdas y agujeros rellenos
    st = np.ones((3, 3))
    d.foot = ndimage.binary_fill_holes(ndimage.binary_erosion(ndimage.binary_dilation(allc > 0, st, iterations=2),
                                                              st, iterations=2, border_value=1))
    return d


# ------------------------------------------------------------------------------------------------- MDT y predicción

def tin_grid(tp: np.ndarray, T, w: int, h: int, res: float, tmp: Path, max_edge: float | None = None) -> np.ndarray:
    """TIN de los puntos en la rejilla (T, w, h) con la cadena de create_surface; sin dato: NODATA."""
    import pdal
    import rasterio
    if len(tp) < 3:
        return np.full((h, w), NODATA, np.float32)
    face = {"type": "filters.faceraster", "resolution": res, "origin_x": T.c, "origin_y": T.f + h * T.e,
            "width": w, "height": h}
    if max_edge:
        face["max_triangle_edge_length"] = max_edge
    tif = tmp / f"_xval_{time.time_ns()}.tif"
    try:
        pdal.Pipeline(json.dumps([{"type": "filters.delaunay"}, face,
                                  {"type": "writers.raster", "filename": str(tif), "data_type": "float32",
                                   "nodata": NODATA}]), arrays=[tp]).execute()
        with rasterio.open(tif) as ds:
            return ds.read(1)
    finally:
        tif.unlink(missing_ok=True)


def mdt(d: Data, keep: np.ndarray | None, tmp: Path, max_edge: float | None = None) -> np.ndarray:
    """El MDT con los puntos conservados (keep None: todos), con la huella de la entrega completa."""
    z = tin_grid(d.tp if keep is None else d.tp[keep], d.T, d.w, d.h, d.res, tmp, max_edge)
    z[~d.foot] = NODATA
    return z


def predict(d: Data, held: np.ndarray, tmp: Path, max_edge: float | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Predicción del MDT de los conservados en cada punto retenido (NaN: sin predicción) y su distancia d."""
    keep = ~held
    z = mdt(d, keep, tmp, max_edge)
    # Coordenadas leídas, no las perturbadas de tin_points: un punto justo en el borde de la rejilla cae siempre del
    # mismo lado, como al muestrear el MDT con check_accuracy
    xy = np.c_[d.arr["X"][held], d.arr["Y"][held]]
    pred = terrain._bilinear(z, d.T, xy, NODATA)
    if keep.sum() == 0:
        return pred, np.full(len(xy), np.inf)
    dist, _ = cKDTree(np.c_[d.arr["X"][keep], d.arr["Y"][keep]]).query(xy, workers=-1)
    return pred, dist


# ------------------------------------------------------------------------------------------------- estadística

def _f(v: float) -> float | None:
    return None if v is None or not math.isfinite(v) else float(v)


def _stats(e: np.ndarray) -> dict[str, Any]:
    if e.size == 0:
        return {"rmse_m": None, "sesgo_m": None, "mediana_abs_m": None, "p95_abs_m": None}
    a = np.abs(e)
    return {"rmse_m": float(np.sqrt(np.mean(e ** 2))), "sesgo_m": float(np.mean(e)), "mediana_abs_m": float(np.median(a)),
            "p95_abs_m": float(np.percentile(a, 95))}


def _bins(d: np.ndarray) -> np.ndarray:
    return np.searchsorted(np.asarray(EDGES[1:-1]), d, side="right")


def _table(e: np.ndarray, de: np.ndarray, dn: np.ndarray) -> list[dict[str, Any]]:
    """Por intervalo de distancia: n con predicción, sin predicción, y RMSE y sesgo solo con n >= MIN_N."""
    be, bn = _bins(de), _bins(dn)
    rows = []
    for i in range(len(EDGES) - 1):
        ei = e[be == i]
        n = int(ei.size)
        ok = n >= MIN_N
        rows.append({"desde_m": EDGES[i], "hasta_m": _f(EDGES[i + 1]), "n": n, "sin_prediccion": int((bn == i).sum()),
                     "rmse_m": float(np.sqrt(np.mean(ei ** 2))) if ok else INSUF,
                     "sesgo_m": float(np.mean(ei)) if ok else INSUF})
    return rows


def area_by_distance(d: Data, full: np.ndarray) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Área del MDT con todos los puntos (dentro del aoi o de la huella) por distancia al suelo, como la banda 1 de
    *_confianza.tif: distancia euclídea de cada celda a la celda con suelo más cercana, en m."""
    T = d.T
    col = np.floor((d.arr["X"] - T.c) / T.a).astype(np.int64)
    row = np.floor((d.arr["Y"] - T.f) / T.e).astype(np.int64)
    ok = (col >= 0) & (col < d.w) & (row >= 0) & (row < d.h)
    src = np.zeros((d.h, d.w), bool)
    src[row[ok], col[ok]] = True
    dist = ndimage.distance_transform_edt(~src) * d.res
    if d.geom is not None:
        from rasterio.features import geometry_mask
        region = geometry_mask([d.geom.__geo_interface__], (d.h, d.w), T, invert=True)
    else:
        region = d.foot
    area = region & (full != NODATA)
    vals = dist[area]
    b = _bins(vals)
    n = int(area.sum())
    rows = [{"desde_m": EDGES[i], "hasta_m": _f(EDGES[i + 1]), "celdas": int((b == i).sum()),
             "fraccion": float((b == i).sum() / n) if n else None} for i in range(len(EDGES) - 1)]
    return rows, {"area": "aoi" if d.geom is not None else "huella de los datos", "celdas": n,
                  "area_m2": float(n * d.res ** 2)}


# ------------------------------------------------------------------------------------------------- productos

def _write_csv(path: Path, confs: list[dict[str, Any]], area: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["configuracion", "bloque_m", "desde_m", "hasta_m", "n", "sin_prediccion", "rmse_m", "sesgo_m",
                    "fraccion_area"])
        for c in confs:
            for r, a in zip(c["por_distancia"], area):
                w.writerow([c["configuracion"], "" if c["bloque_m"] is None else c["bloque_m"], r["desde_m"],
                            "" if r["hasta_m"] is None else r["hasta_m"], r["n"], r["sin_prediccion"], r["rmse_m"],
                            r["sesgo_m"], "" if a["fraccion"] is None else a["fraccion"]])


def _write_png(path: Path, confs: list[dict[str, Any]]) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    labels = [f"{a:g}–{b:g}" if math.isfinite(b) else f"≥ {a:g}" for a, b in zip(EDGES[:-1], EDGES[1:])]
    fig, ax = plt.subplots(figsize=(9, 5), dpi=110)
    for c in confs:
        ys = [r["rmse_m"] * 100 if isinstance(r["rmse_m"], float) else np.nan for r in c["por_distancia"]]
        name = "azar (optimista)" if c["bloque_m"] is None else f"bloques de {c['bloque_m']:g} m"
        ax.plot(range(len(labels)), ys, ":" if c["bloque_m"] is None else "-", marker="o", ms=3, label=name)
    ax.set_xticks(range(len(labels)), labels, rotation=35, ha="right", fontsize=8)
    ax.set_xlabel("distancia del punto retenido al suelo conservado (m)")
    ax.set_ylabel("RMSE (cm), solo intervalos con n ≥ 30")
    ax.set_title("Error de predicción del MDT frente a puntos de suelo retenidos\n"
                 "(incluye el ruido de los puntos; no es exactitud absoluta)", fontsize=10)
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


# ------------------------------------------------------------------------------------------------- ejecución

def run(files: list[Path], out_json: Path, aoi: str | None, resolution: float, block_sizes: list[float], f: float,
        repeats: int, seed: int, max_edge: float | None, allow_unknown_crs: bool,
        step: Callable[[str, float], None] = lambda *_: None) -> tuple[dict[str, Any], list[Path]]:
    step("Lectura del suelo", 0.02)
    d = prepare(files, aoi, resolution, allow_unknown_crs)
    tmp = out_json.parent
    step("MDT con todos los puntos", 0.15)
    full = mdt(d, None, tmp, max_edge)
    area, area_info = area_by_distance(d, full)
    del full
    x, y, zp = d.arr["X"], d.arr["Y"], d.arr["Z"]      # bloques con las coordenadas leídas, no las perturbadas
    phash = ground._point_hash(d.arr, np.arange(len(d.arr)))
    confs: list[dict[str, Any]] = []
    plan = [None] + list(block_sizes)
    total = len(plan) * repeats
    k = 0
    for block in plan:
        es, des, dns, reps = [], [], [], []
        held_n = nb_tot = 0
        name = RANDOM if block is None else f"bloques_{block:g}m"
        for rep in range(repeats):
            step(f"{'azar' if block is None else f'bloques de {block:g} m'}, repetición {rep + 1}", 0.2 + 0.75 * k / total)
            k += 1
            held, blocks = hold_mask(block, x, y, phash, f, seed, rep)
            pred, dist = predict(d, held, tmp, max_edge)
            has = np.isfinite(pred)
            e = pred[has] - zp[held][has]
            es.append(e); des.append(dist[has]); dns.append(dist[~has])
            held_n += int(held.sum())
            st = _stats(e)
            r = {"repeticion": rep, "retenidos": int(held.sum()), "con_prediccion": int(has.sum()),
                 "sin_prediccion": int((~has).sum()), "rmse_m": st["rmse_m"], "sesgo_m": st["sesgo_m"]}
            if blocks is not None:
                nb_tot += len(blocks)
                r["bloques_retenidos"] = int(len(blocks))
                r["bloques"] = blocks.tolist()
            reps.append(r)
        e, de, dn = np.concatenate(es), np.concatenate(des), np.concatenate(dns)
        dall = np.r_[de, dn]
        rm = [r["rmse_m"] for r in reps if r["rmse_m"] is not None]
        sg = [r["sesgo_m"] for r in reps if r["sesgo_m"] is not None]
        cv = float(np.std(rm, ddof=1) / np.mean(rm)) if len(rm) >= 2 and np.mean(rm) > 0 else None
        ratio = (max(rm) / min(rm)) if len(rm) >= 2 and min(rm) > 0 else None
        why = []
        if block is not None:
            few = [r["bloques_retenidos"] for r in reps if r["bloques_retenidos"] < MIN_BLOCKS]
            if few:
                why.append(f"{len(few)} de {repeats} repeticiones con menos de {MIN_BLOCKS} bloques (mínimo {min(few)})")
        if ratio is not None and ratio > MAX_RATIO:
            why.append(f"RMSE máx./mín. entre repeticiones = {ratio:.2f} > {MAX_RATIO:g}")
        unstable = {"inestable": bool(why), "motivo": "; ".join(why) if why else None,
                    "aviso": f"{UNSTABLE}: {'; '.join(why)}. {UNSTABLE_HINT}" if why else None}
        if why:
            d.warns.append(f"{name}: {unstable['aviso']}")
        c = {"configuracion": name, "bloque_m": block,
             "rotulo": LABEL_RANDOM if block is None else None,
             "retenidos": held_n, "con_prediccion": int(e.size), "sin_prediccion": int(dn.size),
             "bloques_retenidos": None if block is None else nb_tot, **_stats(e),
             "d_p50_m": _f(float(np.median(dall))) if dall.size else None,
             "d_max_m": _f(float(dall.max())) if dall.size else None,
             "rmse_min_m": min(rm) if rm else None, "rmse_max_m": max(rm) if rm else None,
             "rmse_cv": cv, "rmse_max_min": ratio,
             "sesgo_min_m": min(sg) if sg else None, "sesgo_max_m": max(sg) if sg else None,
             "estabilidad": unstable, "repeticiones": reps, "por_distancia": _table(e, de, dn)}
        confs.append(c)
    res = {"herramienta": "cross_validate_dtm", "rotulo": LABEL,
           "declaracion": {"resolucion_m": resolution, "tamanos_bloque_m": list(block_sizes), "fraccion_retenida": f,
                           "repeticiones": repeats, "semilla": seed, "tin_max_edge_m": max_edge, "cadena": CHAIN,
                           "no_aplicado": NOT_APPLIED, "bloques": BLOCKS, "indice_bloque": BLOCK_IDS,
                           "estabilidad": {"min_bloques_por_repeticion": MIN_BLOCKS, "max_razon_rmse": MAX_RATIO,
                                           "cv": "desviación típica muestral (n − 1) / media del RMSE de las repeticiones",
                                           "origen": "umbrales elegidos por la DT, no normativos"},
                           "signo": SIGN, "distancia": DIST,
                           "area": AREA, "intervalos_m": [[a, _f(b)] for a, b in zip(EDGES[:-1], EDGES[1:])],
                           "n_minimo_por_intervalo": MIN_N, "veredicto": "sin veredicto ni umbral"},
           "entrega": {"archivos": d.files, "puntos_suelo": int(len(d.arr)), "suelo_withheld_excluido": d.withheld_ground,
                       "crs": d.crs.name if d.crs is not None else None, **area_info},
           "resumen": [{k: c[k] for k in ("configuracion", "retenidos", "con_prediccion", "sin_prediccion", "rmse_m",
                                           "sesgo_m", "mediana_abs_m", "p95_abs_m", "rmse_min_m", "rmse_max_m", "rmse_cv")}
                       | {"inestable": c["estabilidad"]["inestable"]} for c in confs],
           "configuraciones": confs, "area_por_distancia": area, "avisos": d.warns}
    step("Productos", 0.97)
    out_json.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    csv_path = sibling_output(out_json, "tabla", ".csv")
    _write_csv(csv_path, confs, area)
    png = sibling_output(out_json, "rmse", ".png")
    _write_png(png, confs)
    outs = [out_json, csv_path, png]
    # La lista de bloques (E1) queda en el JSON; la respuesta y jobs.jsonl llevan solo su número
    slim = [dict(c, repeticiones=[{k: v for k, v in r.items() if k != "bloques"} for r in c["repeticiones"]])
            for c in confs]
    return dict(res, configuraciones=slim, archivos_salida={"json": str(out_json), "csv": str(csv_path), "png": str(png)}), outs
