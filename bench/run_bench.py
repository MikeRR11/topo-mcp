"""Arnés de validación reproducible: clasificación de suelo y MDT de topo-mcp frente a una
clasificación de referencia (p. ej. PNOA/CNIG).

Mide CONCORDANCIA con la referencia, no exactitud absoluta (para eso hacen falta puntos de
control GNSS independientes, ASPRS 2.ª ed.).

Uso:
    python bench/run_bench.py                          # todas las teselas de bench/datasets.json
    python bench/run_bench.py --tiles 4515 --config montana_axelsson
    python bench/run_bench.py --list

Flujo por tesela:
  1. Nube "en bruto": todas las clases a 1 (simula una nube sin clasificar).
  2. clean_noise y classify_ground con la configuración elegida (bench/configs.json).
  3. MDT TIN 1 m propio y MDT TIN 1 m de la referencia (mismo proceso, se cachea).
  4. Métricas de clasificación punto a punto (emparejado por GpsTime, X, Y) y del MDT.
Escribe bench/results/<fecha>_<config>.json y una tabla resumen por consola.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

os.environ.setdefault("TOPO_MCP_UI_AUTOOPEN", "0")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pdal  # noqa: E402
import rasterio  # noqa: E402
from rasterio.windows import from_bounds  # noqa: E402

from topo_mcp import server as s  # noqa: E402

BENCH = Path(__file__).resolve().parent
sys.path.insert(0, str(BENCH))
from benchpaths import portable, resolve  # noqa: E402  (rutas «<DATA>/...» en los resultados)
REF_GROUND, REF_NONGROUND = (2,), (3, 4, 5)       # 1, 7 y 12 (solape sin depurar) no se usan
BORDER_M = 25
# H11: el MDT propio y el de referencia deben compartir rejilla (misma transformación y tamaño).
# Solo --allow-grid-mismatch lo relaja, para re-puntuar resultados anteriores al anclaje.
ALLOW_GRID_MISMATCH = False
REF_DTM = "{}_ref_dtm_1m_anclado.tif"


def _sorted_classes(path: Path) -> tuple[np.ndarray, np.ndarray]:
    p = pdal.Pipeline(json.dumps([{"type": "readers.las", "filename": str(path)}]))
    p.execute()
    a = p.arrays[0]
    o = np.lexsort((a["Y"], a["X"], a["GpsTime"]))
    return a["Classification"][o], np.c_[a["X"][o], a["Y"][o], a["Z"][o]]


SLOPE_BINS = {"pendiente_0_15": (0, 15), "pendiente_15_50": (15, 50),
              "pendiente_50_100": (50, 100), "pendiente_100_150": (100, 150), "pendiente_150_mas": (150, 1e9)}


def slope_raster(ref_tif: Path):
    """Pendiente (%) del MDT de referencia, con su transformación."""
    with rasterio.open(ref_tif) as r:
        z = r.read(1, masked=True); T = r.transform; res = abs(r.res[0])
    zf = z.filled(np.nan)
    gy, gx = np.gradient(np.nan_to_num(zf, nan=np.nanmean(zf)), res)
    return np.hypot(gx, gy) * 100, T


def sample(raster: np.ndarray, T, xy: np.ndarray) -> np.ndarray:
    col = np.clip(np.floor((xy[:, 0] - T.c) / T.a).astype(int), 0, raster.shape[1] - 1)
    row = np.clip(np.floor((xy[:, 1] - T.f) / T.e).astype(int), 0, raster.shape[0] - 1)
    return raster[row, col]


def sample_bilinear(raster: np.ndarray, T, xy: np.ndarray) -> np.ndarray:
    """Interpolación bilineal entre centros de celda (H16). La celda más cercana cambiaba las
    alturas por punto hasta un 24 % al mover la rejilla medio píxel: en un escarpe del 200 %,
    0,5 m en planta son 1 m en altura. Donde algún vecino es NaN se usa la celda más cercana."""
    c = (xy[:, 0] - T.c) / T.a - 0.5
    r = (xy[:, 1] - T.f) / T.e - 0.5
    h, w = raster.shape
    c0 = np.clip(np.floor(c).astype(int), 0, w - 2); r0 = np.clip(np.floor(r).astype(int), 0, h - 2)
    fc = np.clip(c - c0, 0, 1); fr = np.clip(r - r0, 0, 1)
    z = (raster[r0, c0] * (1 - fc) * (1 - fr) + raster[r0, c0 + 1] * fc * (1 - fr)
         + raster[r0 + 1, c0] * (1 - fc) * fr + raster[r0 + 1, c0 + 1] * fc * fr)
    bad = ~np.isfinite(z)
    if bad.any():
        z[bad] = sample(raster, T, xy[bad])
    return z


def classification_by_slope(ref: np.ndarray, ours: np.ndarray, slope_pts: np.ndarray) -> dict:
    out = {}
    for lbl, (lo, hi) in SLOPE_BINS.items():
        m = (slope_pts >= lo) & (slope_pts < hi)
        if m.sum() > 100:
            c = classification_metrics(ref[m], ours[m])
            out[lbl] = {k: c[k] for k in ("tipo_I_pct", "tipo_II_pct", "kappa", "ref_ground_pts")}
    return out


def classification_metrics(ref: np.ndarray, ours: np.ndarray) -> dict:
    valid = np.isin(ref, REF_GROUND + REF_NONGROUND)
    rg, og = np.isin(ref, REF_GROUND), ours == 2
    tp = int((og & rg & valid).sum()); fn = int((~og & rg & valid).sum())
    fp = int((og & ~rg & valid).sum()); tn = int((~og & ~rg & valid).sum())
    n = tp + fn + fp + tn
    po = (tp + tn) / n
    pe = ((tp + fn) * (tp + fp) + (fp + tn) * (fn + tn)) / n ** 2
    mcc_den = np.sqrt(float(tp + fp) * (tp + fn) * (tn + fp) * (tn + fn)) or 1.0
    by_class = {int(k): round(100 * float(og[ref == k].mean()), 2) for k in (3, 4, 5, 6, 7, 12, 18) if (ref == k).any()}
    return {"tipo_I_pct": round(100 * fn / max(tp + fn, 1), 2), "tipo_II_pct": round(100 * fp / max(fp + tn, 1), 2),
            "error_total_pct": round(100 * (fn + fp) / n, 2), "kappa": round((po - pe) / (1 - pe), 4),
            "mcc": round((tp * tn - fp * fn) / mcc_den, 4), "ground_pts": int(og.sum()),
            "ref_ground_pts": int(rg.sum()), "pct_marked_ground_by_ref_class": by_class}


def dz_stats(e: np.ndarray) -> dict:
    if e.size == 0:
        return {"cells": 0}
    a = np.abs(e)
    med = float(np.median(e))
    return {"cells": int(e.size), "bias_m": round(float(e.mean()), 4), "median_m": round(med, 4),
            "rmse_m": round(float(np.sqrt((e ** 2).mean())), 4),
            "nmad_m": round(float(1.4826 * np.median(np.abs(e - med))), 4),
            "p95_abs_m": round(float(np.percentile(a, 95)), 4), "max_abs_m": round(float(a.max()), 3),
            "pct_gt_0_5m": round(100 * float((a > 0.5).mean()), 3), "pct_gt_1m": round(100 * float((a > 1).mean()), 3)}


def dtm_metrics(ours_tif: Path, ref_tif: Path, ref_cls: np.ndarray, ref_xy: np.ndarray,
                our_ground_xy: np.ndarray | None = None) -> dict:
    with rasterio.open(ours_tif) as a, rasterio.open(ref_tif) as r:
        if (a.transform != r.transform or a.shape != r.shape) and not ALLOW_GRID_MISMATCH:
            raise RuntimeError(f"Rejilla distinta de la referencia (H11): propia {a.shape} {tuple(a.transform)[:6]}, "
                               f"referencia {r.shape} {tuple(r.transform)[:6]}")
        za = a.read(1, masked=True)
        zr = r.read(1, window=from_bounds(*a.bounds, transform=r.transform), masked=True, boundless=True)
        T, res = a.transform, abs(a.res[0])
    dz = (za - zr)
    valid = ~np.ma.getmaskarray(dz)
    d = dz.filled(np.nan)
    h, w = d.shape
    b = int(round(BORDER_M / res))
    interior = np.zeros_like(valid); interior[b:h - b, b:w - b] = True
    # Pendiente de la referencia
    zf = np.where(np.ma.getmaskarray(zr), np.nan, zr.filled(np.nan))
    gy, gx = np.gradient(np.nan_to_num(zf, nan=np.nanmean(zf)), res)
    slope = np.hypot(gx, gy) * 100
    # Cobertura: fracción de puntos de vegetación (3-5) de la referencia por celda
    col = np.floor((ref_xy[:, 0] - T.c) / T.a).astype(int); row = np.floor((ref_xy[:, 1] - T.f) / T.e).astype(int)
    ok = (col >= 0) & (col < w) & (row >= 0) & (row < h)
    allc = np.zeros((h, w)); vegc = np.zeros((h, w))
    np.add.at(allc, (row[ok], col[ok]), 1)
    np.add.at(vegc, (row[ok], col[ok]), np.isin(ref_cls[ok], (3, 4, 5)))
    forest = vegc / np.maximum(allc, 1) > 0.5
    out = {"total": dz_stats(d[valid]), "interior": dz_stats(d[valid & interior]), "borde": dz_stats(d[valid & ~interior])}
    # Cobertura: % de celdas con cota propia donde la referencia tiene cota. Las métricas solo
    # miden celdas válidas: más cobertura con celdas difíciles puede empeorarlas, y menos (enmascarar)
    # mejorarlas. Hay que leerlas juntas.
    ref_ok = ~np.ma.getmaskarray(zr)
    own_ok = ~np.ma.getmaskarray(za)
    out["cobertura_pct"] = {k: round(100 * float((own_ok & ref_ok & m).sum()) / max(int((ref_ok & m).sum()), 1), 3)
                            for k, m in (("total", np.ones_like(valid)), ("interior", interior))}
    # Poblaciones del interior: «medidas» (la celda tiene suelo propio, confianza = 0) e
    # «interpoladas» (sin suelo propio). Un cambio de política de enmascarado solo debe mover las
    # interpoladas y la cobertura; un cambio de calidad mueve también las medidas.
    if our_ground_xy is not None:
        col = np.floor((our_ground_xy[:, 0] - T.c) / T.a).astype(int)
        row = np.floor((our_ground_xy[:, 1] - T.f) / T.e).astype(int)
        ok = (row >= 0) & (row < h) & (col >= 0) & (col < w)
        measured = np.zeros((h, w), dtype=bool); measured[row[ok], col[ok]] = True
        out["interior_medidas"] = dz_stats(d[valid & interior & measured])
        out["interior_interpoladas"] = dz_stats(d[valid & interior & ~measured])
    for lbl, (lo, hi) in SLOPE_BINS.items():
        out[lbl] = dz_stats(d[valid & interior & (slope >= lo) & (slope < hi)])
    # En pendiente > 100 % el error vertical es engañoso: error horizontal equivalente |dz|/tan(α)
    steep = valid & interior & (slope >= 100)
    if steep.any():
        eh = np.abs(d[steep]) / (slope[steep] / 100)
        out["pendiente_100_mas_error_horizontal"] = {
            "cells": int(steep.sum()), "p50_m": round(float(np.percentile(eh, 50)), 3),
            "p95_m": round(float(np.percentile(eh, 95)), 3), "max_m": round(float(eh.max()), 2)}
    out["cobertura_abierto"] = dz_stats(d[valid & interior & ~forest])
    out["cobertura_bosque"] = dz_stats(d[valid & interior & forest])
    # Peores celdas (para diagnóstico de errores groseros)
    idx = np.argsort(-np.nan_to_num(np.abs(d), nan=0).ravel())[:15]
    out["peores"] = [{"x": round(T.c + (i % w + 0.5) * T.a, 1), "y": round(T.f + (i // w + 0.5) * T.e, 1),
                      "dz_m": round(float(d.ravel()[i]), 2), "pendiente_pct": round(float(slope.ravel()[i]), 0)}
                     for i in idx if np.isfinite(d.ravel()[i])]
    return out


def run_tile(tile: dict, cfg: dict, cache: Path) -> dict:
    src = Path(tile["reference_cloud"])
    t0 = time.time()
    timings = {}
    # Referencia: MDT del suelo de la referencia (se cachea)
    ref_dtm = cache / REF_DTM.format(tile["name"])
    if not ref_dtm.exists():
        r = s.create_surface(str(src), kind="dtm", resolution=1.0, gap_control=False)
        Path(r["output"]).replace(ref_dtm)
    # Nube en bruto + ruido (se cachea: no depende de la configuración de suelo)
    noise_key = cfg.get("noise", {})
    # Clave estable: configuración + código del detector de ruido (si cambia, se recalcula)
    impl = (ROOT / "topo_mcp" / "noise.py").read_bytes() if (ROOT / "topo_mcp" / "noise.py").exists() else b""
    key = hashlib.sha1(json.dumps(noise_key, sort_keys=True).encode() + impl).hexdigest()[:8]
    noise_path = cache / f"{tile['name']}_bruta_ruido_{key}.laz"
    if not noise_path.exists():
        t = time.time()
        raw_path = cache / f"{tile['name']}_bruta.laz"
        if not raw_path.exists():
            raw = s.run_pipeline([{"type": "readers.las", "filename": str(src)},
                                  {"type": "filters.assign", "value": "Classification = 1"},
                                  {"type": "writers.las", "filename": f"{tile['name']}_bruta_tmp.laz",
                                   "forward": "all", "compression": "true"}])
            Path(raw["outputs"][0]).replace(raw_path)
        n = s.clean_noise(str(raw_path), **noise_key)
        Path(n["output"]).replace(noise_path)
        timings["noise_s"] = round(time.time() - t, 1)
    t = time.time()
    # "axelsson" / "envelope": valores de AXELSSON_DEFAULTS / ENVELOPE_DEFAULTS solo para esta corrida (experimentos del arnés; la
    # herramienta no los expone). Se restauran después.
    from topo_mcp import ground as _ground
    saved = dict(_ground.AXELSSON_DEFAULTS), dict(_ground.ENVELOPE_DEFAULTS)
    _ground.AXELSSON_DEFAULTS.update(cfg.get("axelsson", {}))
    _ground.ENVELOPE_DEFAULTS.update(cfg.get("envelope", {}))
    try:
        g = s.classify_ground(str(noise_path), **cfg.get("ground", {}))
    finally:
        for d, v in zip((_ground.AXELSSON_DEFAULTS, _ground.ENVELOPE_DEFAULTS), saved):
            d.clear(); d.update(v)
    timings["classify_ground_s"] = round(time.time() - t, 1)
    if "above_ground" in cfg:
        # Opcional: como el flujo completo, clasifica sobre el suelo (vegetación y edificios) antes del
        # MDT, de modo que bajo los edificios se interpola (ocluido_edificacion) en vez de enmascarar.
        # No cambia la clase 2: la clasificación puntuada es la misma.
        t = time.time()
        g = {**g, "output": s.classify_above_ground(g["output"], **cfg["above_ground"])["output"]}
        timings["classify_above_ground_s"] = round(time.time() - t, 1)
    t = time.time()
    d = s.create_surface(g["output"], kind="dtm", resolution=1.0, **cfg.get("dtm", {}))
    timings["create_surface_s"] = round(time.time() - t, 1)

    return {"tile": tile["name"], "holdout": bool(tile.get("holdout")), "profile": g.get("profile"), "seconds": round(time.time() - t0, 1), "timings": timings,
            "ground_parameters": g.get("parameters"), "refine": g.get("refine"),
            **score(src, ref_dtm, Path(g["output"]), Path(d["output"])),
            "outputs": {"cloud": portable(g["output"]), "dtm": portable(d["output"]), "ref_dtm": portable(ref_dtm)}}


def score(src: Path, ref_dtm: Path, cloud: Path, dtm: Path) -> dict:
    ref_cls, ref_xy = _sorted_classes(src)
    our_cls, our_xy = _sorted_classes(cloud)
    if len(ref_cls) != len(our_cls) or not np.allclose(ref_xy[:, :2], our_xy[:, :2]):
        raise RuntimeError("No se pudieron emparejar los puntos con la referencia")
    slope, T = slope_raster(ref_dtm)
    sp = sample(slope, T, ref_xy)
    return {"classification": {**classification_metrics(ref_cls, our_cls),
                               "por_pendiente": classification_by_slope(ref_cls, our_cls, sp),
                               "ruido_CNIG_como_suelo": noise_as_ground(ref_cls, our_cls, ref_xy, ref_dtm, sp),
                               "tipo_II_altura": commission_height(ref_cls, our_cls, ref_xy, ref_dtm, sp),
                               "edificios_ref": buildings_footprint(ref_cls, our_cls, ref_xy, ref_dtm, dtm)},
            "dtm": dtm_metrics(dtm, ref_dtm, ref_cls, ref_xy, our_xy[our_cls == 2, :2])}


def buildings_footprint(ref: np.ndarray, ours: np.ndarray, xyz: np.ndarray, ref_dtm: Path, our_dtm: Path,
                        buffer_m: float = 2.0) -> dict | None:
    """Tipo I y II dentro y fuera de la huella de edificios de la referencia (clase 6, con un
    buffer de buffer_m) y huecos del MDT bajo los edificios. La clase 6 cuenta aquí como no suelo;
    en classification_metrics no entra, para mantener comparable la línea base. None si la
    referencia no trae edificios."""
    from scipy import ndimage
    b6 = ref == 6
    if not b6.any():
        return None
    with rasterio.open(ref_dtm) as r, rasterio.open(our_dtm) as a:
        if (a.transform != r.transform or a.shape != r.shape) and not ALLOW_GRID_MISMATCH:
            raise RuntimeError(f"Rejilla distinta de la referencia (H11): propia {a.shape} {tuple(a.transform)[:6]}, "
                               f"referencia {r.shape} {tuple(r.transform)[:6]}")
        T, shape = r.transform, r.shape
        ref_nod, our_nod = r.read_masks(1) == 0, a.read_masks(1) == 0
    res = abs(T.a)
    roof = np.zeros(shape, dtype=bool)
    col = np.floor((xyz[b6, 0] - T.c) / T.a).astype(int); row = np.floor((xyz[b6, 1] - T.f) / T.e).astype(int)
    ok = (row >= 0) & (row < shape[0]) & (col >= 0) & (col < shape[1])
    roof[row[ok], col[ok]] = True
    rad = max(1, int(round(buffer_m / res)))
    yy, xx = np.mgrid[-rad:rad + 1, -rad:rad + 1]
    foot = ndimage.binary_dilation(roof, structure=(xx ** 2 + yy ** 2) <= rad ** 2)
    inside = sample(foot, T, xyz).astype(bool)
    rg, og = ref == 2, ours == 2
    valid = np.isin(ref, (2, 3, 4, 5, 6))

    def m(sel):
        v = valid & sel
        tp = int((og & rg & v).sum()); fn = int((~og & rg & v).sum())
        fp = int((og & ~rg & v).sum()); tn = int((~og & ~rg & v).sum())
        return {"puntos": int(v.sum()), "tipo_I_pct": round(100 * fn / max(tp + fn, 1), 2),
                "tipo_II_pct": round(100 * fp / max(fp + tn, 1), 2)}
    return {"buffer_m": buffer_m, "puntos_clase_6": int(b6.sum()),
            "clase_6_como_suelo_pct": round(100 * float(og[b6].mean()), 3),
            "dentro_huella": m(inside), "fuera_huella": m(~inside),
            "mdt_celdas_huella": int(roof.sum()),
            "mdt_sin_dato_bajo_edificios_pct": {"propio": round(100 * float(our_nod[roof].mean()), 2),
                                                "referencia": round(100 * float(ref_nod[roof].mean()), 2)}}


def noise_as_ground(ref: np.ndarray, ours: np.ndarray, xyz: np.ndarray, ref_dtm: Path, slope_pts: np.ndarray) -> dict:
    """Puntos que la referencia marca como ruido (7/18) y nosotros como suelo: el tipo II no los ve."""
    with rasterio.open(ref_dtm) as r:
        zr = r.read(1, masked=True).filled(np.nan); T = r.transform
    m = np.isin(ref, (7, 18)) & (ours == 2)
    out = {"puntos": int(m.sum()), "pct_del_ruido_ref": round(100 * float(m.sum() / max(np.isin(ref, (7, 18)).sum(), 1)), 3)}
    if m.any():
        dh = xyz[m, 2] - sample_bilinear(zr, T, xyz[m])
        dh = dh[np.isfinite(dh)]
        if dh.size:
            # |h| <= 0,3 m: retornos débiles bajo vegetación (informativo, no se corrige; ver
            # diagnóstico R4/H10). h < -1 m: pozos reales; objetivo -> 0.
            out["cerca_del_mdt_ref_0_3m"] = int((np.abs(dh) <= 0.3).sum())
            out["pozos_bajo_1m"] = int((dh < -1).sum())
            out["altura_sobre_mdt_ref_m"] = {"p5": round(float(np.percentile(dh, 5)), 2), "p50": round(float(np.percentile(dh, 50)), 2),
                                             "p95": round(float(np.percentile(dh, 95)), 2)}
        out["por_pendiente"] = {lbl: int((m & (slope_pts >= lo) & (slope_pts < hi)).sum()) for lbl, (lo, hi) in SLOPE_BINS.items()}
    return out


H_BINS = {"h_le_0_3m": (-np.inf, 0.3), "h_0_3_1m": (0.3, 1.0), "h_gt_1m": (1.0, np.inf)}


def _h_bins(h: np.ndarray) -> dict:
    n = max(h.size, 1)
    return {k: {"puntos": int(((h > lo) & (h <= hi)).sum()), "pct": round(100 * float(((h > lo) & (h <= hi)).sum()) / n, 2)}
            for k, (lo, hi) in H_BINS.items()}


def commission_height(ref: np.ndarray, ours: np.ndarray, xyz: np.ndarray, ref_dtm: Path, slope_pts: np.ndarray) -> dict:
    """Altura sobre el MDT de referencia de los puntos de tipo II (nuestro suelo que la referencia
    clasifica como vegetación 3/4/5), por tramos h <= 0,3 / 0,3-1 / > 1 m: global, por pendiente y
    por clase de la referencia. «otras» = nuestro suelo en clases que no cuentan en el tipo II
    (1, 12...; sin 2 ni ruido 7/18), solo informativo."""
    with rasterio.open(ref_dtm) as r:
        zr = r.read(1, masked=True).filled(np.nan); T = r.transform
    og = ours == 2
    m = og & np.isin(ref, REF_NONGROUND)
    h = np.full(len(ref), np.nan)
    sel = np.flatnonzero(og & ~np.isin(ref, REF_GROUND + (7, 18)))
    h[sel] = xyz[sel, 2] - sample_bilinear(zr, T, xyz[sel])
    hm = h[m]
    ok = np.isfinite(hm)
    out = {"puntos": int(m.sum()), **_h_bins(hm[ok])}
    out["por_pendiente"] = {}
    for lbl, (lo, hi) in SLOPE_BINS.items():
        mm = m & (slope_pts >= lo) & (slope_pts < hi) & np.isfinite(h)
        out["por_pendiente"][lbl] = {"puntos": int(mm.sum()), **_h_bins(h[mm])}
    out["por_clase_ref"] = {}
    for lbl, cl in {"3": (3,), "4": (4,), "5": (5,)}.items():
        mm = og & np.isin(ref, cl) & np.isfinite(h)
        out["por_clase_ref"][lbl] = {"puntos": int(mm.sum()), **_h_bins(h[mm])}
    mm = og & ~np.isin(ref, REF_GROUND + REF_NONGROUND + (7, 18)) & np.isfinite(h)
    out["por_clase_ref"]["otras_fuera_de_tipo_II"] = {"puntos": int(mm.sum()), **_h_bins(h[mm])}
    return out


def load_datasets(holdout: bool = False) -> dict:
    """Teselas de bench/datasets.json. Las de retención (bench/datasets_holdout.json, o con
    "holdout": true) solo se cargan con holdout=True: nunca se usan para calibrar."""
    ds = json.loads((BENCH / "datasets.json").read_text(encoding="utf-8"))
    tiles = [t for t in ds["tiles"] if holdout or not t.get("holdout")]
    hf = BENCH / "datasets_holdout.json"
    if holdout and hf.exists():
        tiles += [{**t, "holdout": True} for t in json.loads(hf.read_text(encoding="utf-8"))["tiles"]]
    return {**ds, "tiles": tiles}


def rescore(result_json: Path) -> None:
    """Recalcula las métricas de un resultado existente sin volver a procesar."""
    res = json.loads(result_json.read_text(encoding="utf-8"))
    ds = load_datasets(holdout=any(t.get("holdout") for t in res["tiles"]))
    datasets = {t["name"]: t for t in ds["tiles"]}
    cache = Path(ds.get("cache_dir", BENCH / "cache"))
    for t in res["tiles"]:
        ref_dtm = resolve(t["outputs"].get("ref_dtm") or cache / REF_DTM.format(t["tile"]))
        t.update(score(Path(datasets[t["tile"]]["reference_cloud"]), ref_dtm,
                       resolve(t["outputs"]["cloud"]), resolve(t["outputs"]["dtm"])))
        t["outputs"]["ref_dtm"] = portable(ref_dtm)
        _print(t)
    res["rescored"] = datetime.now().isoformat(timespec="seconds")
    res["rescored_commit"] = git_state()
    out = result_json.with_name(result_json.stem + "_rescored.json")
    if out.exists():  # nunca sobrescribir un resultado anterior (puede estar en git)
        out = result_json.with_name(f"{result_json.stem}_rescored_{datetime.now():%Y%m%d_%H%M%S}.json")
    out.write_text(json.dumps(res, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print("resultado:", out)


def _print(r: dict) -> None:
    c, di = r["classification"], r["dtm"]["interior"]
    print(f"   {r['tile']}: kappa {c['kappa']}  tipo I {c['tipo_I_pct']} %  tipo II {c['tipo_II_pct']} %  |  interior: "
          f"sesgo {di['bias_m']}  NMAD {di['nmad_m']}  RMSE {di['rmse_m']}  p95 {di['p95_abs_m']}  máx {di['max_abs_m']}  "
          f">1 m {di['pct_gt_1m']} %  cobertura {r['dtm'].get('cobertura_pct', {}).get('interior')} %", flush=True)
    for k, v in c.get("por_pendiente", {}).items():
        print(f"      {k:<20} tipo I {v['tipo_I_pct']:>6} %  tipo II {v['tipo_II_pct']:>6} %", flush=True)
    ng = c.get("ruido_CNIG_como_suelo")
    if ng:
        print(f"      ruido de la referencia tomado como suelo: {ng['puntos']} pts ({ng['pct_del_ruido_ref']} %)  "
              f"|h|<=0,3 m: {ng.get('cerca_del_mdt_ref_0_3m')}  pozos h<-1 m: {ng.get('pozos_bajo_1m')}  "
              f"altura {ng.get('altura_sobre_mdt_ref_m')}", flush=True)
    eb = c.get("edificios_ref")
    if eb:
        di_, fu_ = eb["dentro_huella"], eb["fuera_huella"]
        print(f"      edificios ref (+{eb['buffer_m']} m): dentro tipo I {di_['tipo_I_pct']} %  tipo II {di_['tipo_II_pct']} %  |  "
              f"fuera tipo I {fu_['tipo_I_pct']} %  tipo II {fu_['tipo_II_pct']} %  |  clase 6 como suelo "
              f"{eb['clase_6_como_suelo_pct']} %  MDT sin dato bajo edificios {eb['mdt_sin_dato_bajo_edificios_pct']}", flush=True)
    dm, dp = r["dtm"].get("interior_medidas"), r["dtm"].get("interior_interpoladas")
    if dm and dp:
        print(f"      MDT interior medidas: {dm['cells']} celdas  p95 {dm.get('p95_abs_m')}  >1 m {dm.get('pct_gt_1m')} %  |  "
              f"interpoladas: {dp['cells']} celdas  p95 {dp.get('p95_abs_m')}  >1 m {dp.get('pct_gt_1m')} %", flush=True)
    th = c.get("tipo_II_altura")
    if th:
        print(f"      tipo II por altura sobre MDT ref: {th['puntos']} pts  h<=0,3 m {th['h_le_0_3m']['puntos']} "
              f"({th['h_le_0_3m']['pct']} %)  0,3-1 m {th['h_0_3_1m']['puntos']} ({th['h_0_3_1m']['pct']} %)  "
              f">1 m {th['h_gt_1m']['puntos']} ({th['h_gt_1m']['pct']} %)", flush=True)
    h = r["dtm"].get("pendiente_100_mas_error_horizontal")
    if h:
        print(f"      error horizontal (>100 %): p50 {h['p50_m']} m  p95 {h['p95_m']} m  máx {h['max_m']} m", flush=True)


def git_state() -> dict:
    """Commit que generó el resultado y si había cambios sin confirmar en el código. Si git falla, FALLA: un resultado
    sin commit conocido no se puede reproducir (antes devolvía hash vacío o None sin avisar)."""
    import re
    import subprocess

    def g(*a):
        try:
            return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, check=True).stdout
        except (OSError, subprocess.CalledProcessError) as e:
            detail = getattr(e, "stderr", "") or e
            raise RuntimeError(f"git {' '.join(a)} falló en {ROOT}: {str(detail).strip()[:300]}") from e
    # Sin strip(): en --porcelain la 1.ª columna puede ser un espacio y forma parte del estado.
    # Código y configuración que determinan el resultado (no bench/results ni tests/).
    dirty = [l for l in g("status", "--porcelain", "--", "topo_mcp", "bench/*.py", "bench/configs.json").splitlines() if l]
    h = g("rev-parse", "HEAD").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", h):
        raise RuntimeError(f"git rev-parse HEAD no devolvió un hash: {h[:80]!r}")
    return {"hash": h, "dirty": bool(dirty), "dirty_files": [l[3:] for l in dirty][:30]}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tiles", nargs="*", help="nombres de tesela (por defecto, todas)")
    ap.add_argument("--config", default="actual", help="configuración de bench/configs.json")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--rescore", type=Path, help="recalcula las métricas de un JSON de resultados existente")
    ap.add_argument("--holdout", action="store_true",
                    help="incluye las teselas de retención (bench/datasets_holdout.json); uso único, no calibrar")
    ap.add_argument("--allow-grid-mismatch", action="store_true",
                    help="permite rejillas distintas de la referencia (solo para resultados anteriores a H11)")
    args = ap.parse_args()
    global ALLOW_GRID_MISMATCH
    ALLOW_GRID_MISMATCH = args.allow_grid_mismatch
    if args.rescore:
        rescore(args.rescore); return
    datasets = load_datasets(holdout=args.holdout)
    configs = json.loads((BENCH / "configs.json").read_text(encoding="utf-8"))
    if args.list:
        print("teselas:", [t["name"] for t in datasets["tiles"]]); print("configs:", list(configs)); return
    cfg = configs[args.config]
    # Sin --tiles: solo las teselas por defecto (no las de calibración de otros perfiles ni las reservadas).
    if args.tiles:
        tiles = [t for t in datasets["tiles"] if t["name"] in args.tiles]
    else:
        tiles = [t for t in datasets["tiles"] if t.get("en_defecto", True) and not t.get("reservada")]
    if any(t.get("reservada") for t in tiles):
        raise SystemExit("Tesela reservada: no se usa hasta que la dirección técnica lo indique.")
    cache = Path(datasets.get("cache_dir", BENCH / "cache")); cache.mkdir(parents=True, exist_ok=True)
    results = {"date": datetime.now().isoformat(timespec="seconds"), "commit": git_state(),
               "config": args.config, "config_values": cfg,
               "note": "Concordancia con la clasificación de referencia; no es exactitud absoluta.", "tiles": []}
    for tile in tiles:
        print(f"== {tile['name']} ({args.config})", flush=True)
        r = run_tile(tile, cfg, cache)
        results["tiles"].append(r)
        _print(r)
        print(f"      tiempo {r['seconds']} s  {r['timings']}", flush=True)
    out = BENCH / "results" / f"{datetime.now():%Y%m%d_%H%M%S}_{args.config}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(results, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print("resultado:", out)


if __name__ == "__main__":
    main()
