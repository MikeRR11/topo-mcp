"""Refinamiento del suelo tras el filtro principal (SMRF/CSF/PMF).

Los filtros geométricos aceptan como suelo la capa de matorral y hierba densa (retornos únicos a
pocos centímetros del terreno) y algunos puntos bajos agrupados (multitrayectoria). En la
validación con PNOA (montaña con bosque) eso producía un MDT sesgado unos +11 cm y pozos de
varios metros. El refinamiento:

1. Semillas: el punto de suelo más bajo de cada celda (``cell``), con su posición REAL. Usar el
   centro de la celda hundiría la envolvente en ladera (en 50 % de pendiente y celda de 2 m, el
   mínimo está ~0,5 m por debajo del centro) y eliminaría suelo bueno.
2. Pozos: semillas más de ``pit_threshold`` por debajo de la mediana de las semillas vecinas
   (5×5 celdas); en una ladera plana la mediana coincide con el centro, así que no castiga la
   pendiente. Se descartan como semillas.
3. Envolvente: TIN de las semillas, evaluado en cada punto de suelo. Los puntos más de
   ``threshold`` por encima pasan a no clasificados (1); los que quedan más de ``pit_threshold``
   por debajo, a ruido bajo (7).
"""

from __future__ import annotations

from typing import Any

import numpy as np
from scipy import ndimage
from scipy.interpolate import LinearNDInterpolator, NearestNDInterpolator
from scipy.spatial import Delaunay


def refine(arr: np.ndarray, cell: float = 2.0, threshold: float = 0.15,
           pit_threshold: float = 1.0) -> dict[str, Any]:
    cls = arr["Classification"]
    g = np.flatnonzero(cls == 2)
    if g.size < 10:
        return {"applied": False, "reason": "menos de 10 puntos de suelo"}
    x, y, z = arr["X"][g], arr["Y"][g], arr["Z"][g]
    x0, y0 = x.min(), y.min()
    ix = np.floor((x - x0) / cell).astype(np.int64)
    iy = np.floor((y - y0) / cell).astype(np.int64)
    w, h = int(ix.max()) + 1, int(iy.max()) + 1
    key = iy * w + ix

    # 1) Semilla = punto más bajo de cada celda (posición real)
    order = np.lexsort((z, key))
    first = np.r_[True, key[order][1:] != key[order][:-1]]
    seeds = order[first]
    sk = key[seeds]

    # 2) Pozos: semilla muy por debajo de la mediana de las semillas vecinas
    grid = np.full(h * w, np.nan)
    grid[sk] = z[seeds]
    grid = grid.reshape(h, w)
    valid = np.isfinite(grid)
    idx = ndimage.distance_transform_edt(~valid, return_distances=False, return_indices=True)
    filled = grid[tuple(idx)]
    med = ndimage.median_filter(filled, size=5, mode="nearest").ravel()
    pit_seed = z[seeds] < med[sk] - pit_threshold
    good = seeds[~pit_seed]
    if good.size < 3:
        return {"applied": False, "reason": "semillas insuficientes"}

    # 3) Envolvente TIN de las semillas evaluada en cada punto de suelo
    tri = Delaunay(np.c_[x[good], y[good]])
    ez = LinearNDInterpolator(tri, z[good])(x, y)
    out = ~np.isfinite(ez)
    if out.any():  # fuera del casco convexo de las semillas
        ez[out] = NearestNDInterpolator(np.c_[x[good], y[good]], z[good])(x[out], y[out])
    res = z - ez

    low = res < -pit_threshold
    high = res > threshold
    new = cls.copy()
    new[g[high]] = 1
    new[g[low]] = 7
    arr["Classification"] = new
    return {"applied": True, "cell_m": cell, "threshold_m": threshold, "pit_threshold_m": pit_threshold,
            "ground_before": int(g.size), "ground_after": int(g.size - high.sum() - low.sum()),
            "removed_above_envelope": int(high.sum()), "removed_as_pits": int(low.sum()),
            "pit_seeds": int(pit_seed.sum()), "seeds": int(good.size)}
