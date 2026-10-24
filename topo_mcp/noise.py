"""Detección de ruido estadístico en paralelo.

Mismo criterio que ``filters.outlier`` (method=statistical) de PDAL: para cada punto, la distancia
media a sus ``k`` vecinos más cercanos; es atípico si supera media + multiplier·σ de esas
distancias en toda la nube. PDAL lo calcula en un solo hilo (196 s en 14,6 M puntos); aquí la
búsqueda de vecinos usa ``scipy.spatial.cKDTree`` con todos los núcleos (~11 s).

Además separa el ruido por posición (ASPRS): un atípico por encima de la mediana de cotas de sus
vecinos es ruido alto (18: aves, nubes, niebla, reflejos) y por debajo, ruido bajo (7:
multitrayectoria). El ruido alto no afecta al MDT pero sí a un MDS; separarlo evita confundir
puntos de dosel dispersos con errores bajo el terreno.
"""

from __future__ import annotations

import os
from typing import Any

import numpy as np
from scipy.spatial import cKDTree

# H37: la consulta de vecinos se hace por bloques de puntos. tree.query sobre toda la nube devolvía dos
# arrays de N × (k+1) (distancias float64 e índices int64: 144 B/punto con k = 8), 13,6 GB con 101 M de
# puntos DJI. Cada fila es independiente: el resultado por bloques es idéntico al bit al de una consulta.
KNN_BLOCK = 2_000_000


def mean_knn(tree: cKDTree, xyz: np.ndarray, k: int, workers: int) -> np.ndarray:
    """Distancia media a los k vecinos (sin contar el propio punto) de cada fila de xyz, por bloques."""
    out = np.empty(len(xyz), dtype=np.float64)
    for a in range(0, len(xyz), KNN_BLOCK):
        dist, _ = tree.query(xyz[a:a + KNN_BLOCK], k=k + 1, workers=workers)   # el primero es el propio punto
        out[a:a + KNN_BLOCK] = dist[:, 1:].mean(axis=1)
    return out


def mean_knn_distance(arr: np.ndarray, k: int = 8, workers: int | None = None) -> tuple[np.ndarray, np.ndarray]:
    """(índices de los candidatos, distancia media a sus k vecinos) de los puntos que no son ruido."""
    if workers is None:
        workers = int(os.environ.get("TOPO_MCP_THREADS", "-1"))
    cls = arr["Classification"]
    idx = np.flatnonzero((cls != 7) & (cls != 18))
    if idx.size <= k:
        return idx, np.empty(0)
    xyz = np.c_[arr["X"][idx], arr["Y"][idx], arr["Z"][idx]]
    tree = cKDTree(xyz, leafsize=32, balanced_tree=False, compact_nodes=False)
    return idx, mean_knn(tree, xyz, k, workers)


def statistical(arr: np.ndarray, k: int = 8, multiplier: float = 2.5, workers: int | None = None,
                split_high_low: bool = True, threshold: float | None = None,
                origin: tuple[float, float] | None = None, mean_d: np.ndarray | None = None) -> dict[str, Any]:
    """threshold y origin solo para el teselado (F3d): el umbral (media + multiplier·σ) y el origen
    de la rejilla de 5 m son los de la nube completa, no los de la tesela. mean_d (F3d, H39): la distancia media a
    los k vecinos de los candidatos, ya calculada en la pasada 1 sobre la MISMA tesela (mismos puntos y orden): se
    reutiliza en vez de reconstruir el árbol y repetir la consulta; el resultado es idéntico."""
    if workers is None:  # en lotes paralelos cada proceso recibe su parte de los núcleos
        workers = int(os.environ.get("TOPO_MCP_THREADS", "-1"))
    cls = arr["Classification"]
    cand = (cls != 7) & (cls != 18)
    idx = np.flatnonzero(cand)
    if idx.size <= k:
        return {"outliers": 0, "high": 0, "low": 0}
    xyz = np.c_[arr["X"][idx], arr["Y"][idx], arr["Z"][idx]]
    if mean_d is None:
        tree = cKDTree(xyz, leafsize=32, balanced_tree=False, compact_nodes=False)
        mean_d = mean_knn(tree, xyz, k, workers)
        del tree
    elif len(mean_d) != idx.size:
        raise ValueError(f"mean_d tiene {len(mean_d)} valores y hay {idx.size} candidatos: no es la misma tesela.")
    thr = mean_d.mean() + multiplier * mean_d.std() if threshold is None else float(threshold)
    out = mean_d > thr
    new = cls.copy()
    high = low = 0
    if split_high_low:
        oi = np.flatnonzero(out)
        # Superficie inferior local: mínimo de los puntos NO atípicos en celdas de 5 m (3×3 celdas).
        # Ruido bajo = por debajo de esa superficie; el resto (dosel disperso, aves, nubes) es alto.
        cell = 5.0
        mx, my = (xyz[:, 0].min(), xyz[:, 1].min()) if origin is None else origin
        x0, y0 = np.floor(mx / cell) * cell, np.floor(my / cell) * cell   # H33: anclada a la red de 5 m
        ix = ((xyz[:, 0] - x0) // cell).astype(np.int64); iy = ((xyz[:, 1] - y0) // cell).astype(np.int64)
        w, h = int(ix.max()) + 1, int(iy.max()) + 1
        zmin = np.full((h, w), np.inf)
        ok = ~out
        np.minimum.at(zmin, (iy[ok], ix[ok]), xyz[ok, 2])
        from scipy import ndimage
        zmin = ndimage.minimum_filter(zmin, size=3, mode="nearest")
        floor = zmin[iy[oi], ix[oi]]
        is_high = ~(xyz[oi, 2] < floor)          # sin superficie (inf) cuenta como alto
        new[idx[oi[is_high]]] = 18
        new[idx[oi[~is_high]]] = 7
        high, low = int(is_high.sum()), int((~is_high).sum())
    else:
        new[idx[out]] = 7
        low = int(out.sum())
    arr["Classification"] = new
    return {"outliers": int(out.sum()), "high": high, "low": low, "threshold_m": round(float(thr), 4),
            "k": k, "multiplier": multiplier}


# --------------------------------------------------------------------------- H42: ruido bajo grosero
# Constantes declaradas por la DT el 2026-10-23, ANTES de ver datos (geometría, no calibración). En E, 1915 puntos de
# ruido bajo agrupado (~100-180 m bajo el suelo) pasaron la limpieza estadística + ELM: CSF los tomó como suelo y el
# MDT quedó 133 m por debajo, sin aviso. La dispersión de T se eligió con una regla declarada sobre escenarios
# sintéticos (tests/test_h42.py): p90 − p10 dejaba pasar grupos de radio ≥ 8 m (el ruido inflaba T); p75 − p25 los
# marca sin marcar más suelo real que la variante «sin celdas candidatas», que borraba fondos de quebradas estrechas.
GROSS_LOW = {
    "cell_m": 5.0,          # rejilla anclada a la red de 5 m (H33)
    "pct": 10.0,            # Z de referencia por celda: percentil 10 ...
    "min_pts": 5,           # ... con ≥ 5 puntos (con menos, la celda no aporta)
    "win": 7,               # R = mediana de los p10 en 7 × 7 celdas (35 m)
    "spread_pct": (25.0, 75.0),   # dispersión local: p75 − p25 de los p10 de la misma vecindad 7 × 7
    "t_min_m": 20.0,        # T = máx(20 m, 3 · dispersión local)
    "t_k": 3.0,
    "gap_m": 10.0,          # hueco vertical: sin puntos (no ruido, no candidatos) entre z + 10 m y R − 10 m ...
    "gap_win": 3,           # ... en su vecindad 3 × 3 (15 m)
}


class _Lattice:
    """Celdas de 'cell' m ancladas a la red absoluta del CRS (H33: no dependen de dónde empiece la nube)."""

    def __init__(self, x: np.ndarray, y: np.ndarray, cell: float):
        self.cell = cell
        self.x0, self.y0 = np.floor(x.min() / cell) * cell, np.floor(y.min() / cell) * cell
        self.ix = ((x - self.x0) // cell).astype(np.int64)
        self.iy = ((y - self.y0) // cell).astype(np.int64)
        self.w, self.h = int(self.ix.max()) + 1, int(self.iy.max()) + 1

    def percentile(self, z: np.ndarray, mask: np.ndarray, pct: float, min_pts: int) -> np.ndarray:
        """Percentil (interpolación lineal, como numpy) de z por celda, con los puntos de 'mask'; NaN con < min_pts."""
        out = np.full(self.h * self.w, np.nan)
        key = (self.iy * self.w + self.ix)[mask]
        zz = z[mask]
        if not key.size:
            return out.reshape(self.h, self.w)
        o = np.lexsort((zz, key))
        key, zz = key[o], zz[o]
        u, start, n = np.unique(key, return_index=True, return_counts=True)
        ok = n >= min_pts
        u, start, n = u[ok], start[ok], n[ok]
        pos = pct / 100.0 * (n - 1)
        lo = np.floor(pos).astype(np.int64)
        hi = np.minimum(lo + 1, n - 1)
        frac = pos - lo
        out[u] = zz[start + lo] + frac * (zz[start + hi] - zz[start + lo])
        return out.reshape(self.h, self.w)


def _window_stats(grid: np.ndarray, win: int, spread: tuple[float, float]) -> tuple[np.ndarray, np.ndarray]:
    """(mediana, p_alto − p_bajo) de las celdas válidas en la ventana win × win centrada en cada celda."""
    import warnings
    r = win // 2
    pad = np.pad(grid, r, constant_values=np.nan)
    v = np.lib.stride_tricks.sliding_window_view(pad, (win, win)).reshape(grid.shape[0], grid.shape[1], -1)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)          # ventanas sin celdas válidas: NaN
        med = np.nanmedian(v, axis=-1)
        lo, hi = np.nanpercentile(v, list(spread), axis=-1)
    return med, hi - lo


def reference_surface(x, y, z, mask, p: dict | None = None):
    """R y T de H42 con los puntos de 'mask': (rejilla, R, T) en la red de p['cell_m']."""
    p = p or GROSS_LOW
    g = _Lattice(x, y, p["cell_m"])
    return (g, *_ref_from_p10(g.percentile(z, mask, p["pct"], p["min_pts"]), p))


def _ref_from_p10(p10: np.ndarray, p: dict):
    """(R, T) a partir de la rejilla de p10: R = mediana de la vecindad, T = máx(t_min, t_k · dispersión)."""
    med, spread = _window_stats(p10, p["win"], p["spread_pct"])
    return med, np.maximum(p["t_min_m"], p["t_k"] * spread)


def gross_low(arr: np.ndarray, p: dict | None = None) -> dict[str, Any]:
    """H42: marca como ruido bajo (7) los puntos que no son ruido con z < R − T y aislados en Z: sin puntos que no
    sean ruido ni candidatos con Z entre z + gap y R − gap en su vecindad gap_win × gap_win. Una quebrada real tiene
    paredes con puntos a alturas intermedias; el ruido, no. Va después de la limpieza estadística y ELM."""
    p = p or GROSS_LOW
    c = arr["Classification"]
    nn = np.flatnonzero((c != 7) & (c != 18))
    info = {"marked": 0, "candidates": 0, "protected_by_gap": 0}
    if nn.size < p["min_pts"]:
        return info
    x, y, z = arr["X"][nn], arr["Y"][nn], arr["Z"][nn]
    g, R, T = reference_surface(x, y, z, np.ones(nn.size, bool), p)
    Rp, Tp = R[g.iy, g.ix], T[g.iy, g.ix]
    with np.errstate(invalid="ignore"):
        cand = z < Rp - Tp                                     # NaN (sin referencia) -> no candidato
    info["candidates"] = int(cand.sum())
    if not cand.any():
        return info
    # Puntos que pueden demostrar que hay terreno intermedio: no ruido y no candidatos, ordenados por (celda, z)
    ok = ~cand
    key_ok = (g.iy * g.w + g.ix)[ok]
    o = np.lexsort((z[ok], key_ok))
    key_ok, z_ok = key_ok[o], z[ok][o]
    ci = np.flatnonzero(cand)
    ckey = g.iy[ci] * g.w + g.ix[ci]
    iso = np.zeros(ci.size, bool)
    r = p["gap_win"] // 2
    for k in np.unique(ckey):
        cy, cx = divmod(int(k), g.w)
        parts = []
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                yy, xx = cy + dy, cx + dx
                if 0 <= yy < g.h and 0 <= xx < g.w:
                    kk = yy * g.w + xx
                    a, b = np.searchsorted(key_ok, kk, "left"), np.searchsorted(key_ok, kk, "right")
                    parts.append(z_ok[a:b])
        zn = np.sort(np.concatenate(parts)) if parts else np.empty(0)
        sel = np.flatnonzero(ckey == k)
        lo = z[ci[sel]] + p["gap_m"]
        hi = Rp[ci[sel]] - p["gap_m"]
        n_between = np.searchsorted(zn, hi, "right") - np.searchsorted(zn, lo, "left")
        iso[sel] = (n_between <= 0) | (hi < lo)
    new = c.copy()
    marked = nn[ci[iso]]
    new[marked] = 7
    arr["Classification"] = new
    info.update(marked=int(iso.sum()), protected_by_gap=int((~iso).sum()),
                pct=round(100 * float(iso.sum()) / nn.size, 4))
    if marked.size:
        mx, my = arr["X"][marked], arr["Y"][marked]
        info["bbox"] = [round(float(v), 2) for v in (mx.min(), my.min(), mx.max(), my.max())]
        info["_xy"] = np.c_[mx, my]          # W3: posiciones para la capa ruido_bajo_marcado (no va al JSON)
    return info


def low_review_prepare(arr: np.ndarray, p: dict | None = None) -> dict | None:
    """W2 (H42), parte que necesita los puntos (se calcula antes de liberarlos en F3d): puntos de suelo (2) bajo
    R − T (la misma R de gross_low, con los puntos que no son ruido) y, como comprobación independiente por si R se
    contamina, la referencia de TODOS los puntos (mediana 7 × 7 de sus p10) − T en la red de 5 m."""
    p = p or GROSS_LOW
    if len(arr) < p["min_pts"]:
        return None
    x, y, z, c = arr["X"], arr["Y"], arr["Z"], arr["Classification"]
    nn = (c != 7) & (c != 18)
    if nn.sum() < p["min_pts"]:
        return None
    g, R, T = reference_surface(x, y, z, nn, p)
    with np.errstate(invalid="ignore"):
        low_g = (c == 2) & (z < R[g.iy, g.ix] - T[g.iy, g.ix])
    p10_all = g.percentile(z, np.ones(len(z), bool), p["pct"], p["min_pts"])
    # Referencia local de TODOS los puntos (también los ya marcados como ruido): la mediana 7 × 7 de sus p10, con la
    # misma regla de T. El p10 de la propia celda no sirve: es justo el que contamina una capa de ruido densa.
    r_all, t_all = _ref_from_p10(p10_all, p)
    return {"x0": g.x0, "y0": g.y0, "cell": g.cell, "w": g.w, "h": g.h, "ref_all": r_all - t_all,
            "low_x": x[low_g].copy(), "low_y": y[low_g].copy()}


def low_review(arr: np.ndarray, z_dtm: np.ndarray, transform, nodata: float, p: dict | None = None):
    """W2 (H42), tras clasificar: celdas del MDT (ventana z_dtm con su transform) a revisar por posible ruido bajo
    tomado como suelo. Devuelve (máscara, conteos)."""
    return low_review_apply(low_review_prepare(arr, p), z_dtm, transform, nodata)


def low_review_apply(prep: dict | None, z_dtm: np.ndarray, transform, nodata: float):
    """W2 sobre una ventana del MDT: (a) celdas con puntos de suelo bajo R − T; (b) MDT < p10 de todos − T."""
    hh, ww = z_dtm.shape
    mask = np.zeros((hh, ww), bool)
    info = {"ground_points_below_R": 0, "dtm_cells_below_p10_all": 0}
    if prep is None:
        return mask, info
    col = np.floor((prep["low_x"] - transform.c) / transform.a).astype(np.int64)
    row = np.floor((prep["low_y"] - transform.f) / transform.e).astype(np.int64)
    inside = (col >= 0) & (col < ww) & (row >= 0) & (row < hh)
    mask[row[inside], col[inside]] = True
    info["ground_points_below_R"] = int(inside.sum())
    cx = transform.c + (np.arange(ww) + 0.5) * transform.a
    cy = transform.f + (np.arange(hh) + 0.5) * transform.e
    gx = ((cx - prep["x0"]) // prep["cell"]).astype(np.int64)
    gy = ((cy - prep["y0"]) // prep["cell"]).astype(np.int64)
    okx, oky = (gx >= 0) & (gx < prep["w"]), (gy >= 0) & (gy < prep["h"])
    ref = np.full((hh, ww), np.nan)
    sub = np.ix_(np.flatnonzero(oky), np.flatnonzero(okx))
    ref[sub] = prep["ref_all"][np.ix_(gy[oky], gx[okx])]
    with np.errstate(invalid="ignore"):
        below = (z_dtm != nodata) & (z_dtm < ref)
    info["dtm_cells_below_p10_all"] = int(below.sum())
    return mask | below, info
