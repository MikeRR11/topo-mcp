"""Rasgos geométricos locales por vecindad k-NN (H29).

Sustituye a filters.covariancefeatures (Dimensionality, modo sqrtnormalized) + filters.normal
(always_up) de PDAL: ambos construían su propio índice y calculaban la misma covarianza de las
k vecinas, en un solo hilo. Aquí se hace una sola consulta k-NN multihilo (cKDTree) y una sola
descomposición propia por punto, por bloques para acotar la memoria.
"""

from __future__ import annotations

import numpy as np

CHUNK = 400_000


def planarity_normalz(x: np.ndarray, y: np.ndarray, z: np.ndarray, k: int = 20,
                      workers: int = -1) -> tuple[np.ndarray, np.ndarray]:
    """Planaridad (√λ2 − √λ3)/√λ1 y |NormalZ| de cada punto con el punto y sus k vecinas, como
    PDAL (su knn=k usa k+1 puntos), con λ1 ≥ λ2 ≥ λ3 los valores propios de la covarianza local.
    Equivale a PDAL en Planarity y NormalZ (prueba en tests/test_features.py). Con menos de
    3 puntos devuelve NaN."""
    from scipy.spatial import cKDTree

    n = len(x)
    plan = np.full(n, np.nan)
    nz = np.full(n, np.nan)
    if n < 3:
        return plan, nz
    kk = min(k + 1, n)
    # Centrado: la covarianza no cambia y se evita perder precisión con coordenadas UTM grandes
    pts = np.column_stack([x - x.mean(), y - y.mean(), z - z.mean()])
    tree = cKDTree(pts)
    for s in range(0, n, CHUNK):
        _, idx = tree.query(pts[s:s + CHUNK], k=kk, workers=workers)
        nb = pts[idx]
        c = nb - nb.mean(axis=1, keepdims=True)
        w, v = np.linalg.eigh(np.einsum("mki,mkj->mij", c, c))  # ascendente
        sq = np.sqrt(np.clip(w, 0.0, None))
        with np.errstate(invalid="ignore", divide="ignore"):
            plan[s:s + CHUNK] = (sq[:, 1] - sq[:, 0]) / sq[:, 2]
        nz[s:s + CHUNK] = np.abs(v[:, 2, 0])
    return plan, nz
