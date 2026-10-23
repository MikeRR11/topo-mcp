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
