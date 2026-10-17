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


def statistical(arr: np.ndarray, k: int = 8, multiplier: float = 2.5, workers: int | None = None,
                split_high_low: bool = True) -> dict[str, Any]:
    if workers is None:  # en lotes paralelos cada proceso recibe su parte de los núcleos
        workers = int(os.environ.get("TOPO_MCP_THREADS", "-1"))
    cls = arr["Classification"]
    cand = (cls != 7) & (cls != 18)
    idx = np.flatnonzero(cand)
    if idx.size <= k:
        return {"outliers": 0, "high": 0, "low": 0}
    xyz = np.c_[arr["X"][idx], arr["Y"][idx], arr["Z"][idx]]
    tree = cKDTree(xyz, leafsize=32, balanced_tree=False, compact_nodes=False)
    dist, nb = tree.query(xyz, k=k + 1, workers=workers)        # el primer vecino es el propio punto
    mean_d = dist[:, 1:].mean(axis=1)
    thr = mean_d.mean() + multiplier * mean_d.std()
    out = mean_d > thr
    new = cls.copy()
    high = low = 0
    if split_high_low:
        oi = np.flatnonzero(out)
        # Superficie inferior local: mínimo de los puntos NO atípicos en celdas de 5 m (3×3 celdas).
        # Ruido bajo = por debajo de esa superficie; el resto (dosel disperso, aves, nubes) es alto.
        cell = 5.0
        x0, y0 = xyz[:, 0].min(), xyz[:, 1].min()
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
