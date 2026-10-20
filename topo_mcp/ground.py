"""Refinamiento del suelo tras el filtro principal (SMRF/CSF/PMF).

Los filtros geométricos aceptan como suelo la capa de matorral y hierba densa (retornos únicos a
pocos centímetros del terreno) y algunos puntos bajos agrupados (multitrayectoria). Hay dos
algoritmos (``algorithm``):

``"envelope"`` (por defecto, comportamiento histórico)
    1. Semillas: el punto de suelo más bajo de cada celda (``cell``), con su posición REAL. Usar el
       centro de la celda hundiría la envolvente en ladera (en 50 % de pendiente y celda de 2 m, el
       mínimo está ~0,5 m por debajo del centro) y eliminaría suelo bueno.
    2. Pozos: semillas más de ``pit_threshold`` por debajo de la mediana de las semillas vecinas
       (5×5 celdas). Se descartan como semillas.
    3. Envolvente: TIN de las semillas, evaluado en cada punto de suelo. Los puntos más de
       ``threshold`` por encima pasan a no clasificados (1); los que quedan más de ``pit_threshold``
       por debajo, a ruido bajo (7).
    Con umbral fijo recorta el suelo de ladera fuerte y de escarpes: el TIN de semillas corta en
    cuerda las convexidades (validación PNOA 4515: el tipo I pasa de 2,8 % con SMRF solo a 9,5 %,
    y a 37-70 % en pendientes > 100 %).

``"axelsson"`` (opcional; ver docs/fundamentos.md, R2-R4)
    1. Grupos de puntos bajos (R4): grupos de hasta ``low_group_max`` puntos que quedan más de
       ``low_group_delta`` por debajo de los demás candidatos en un radio ``low_group_radius`` →
       clase 7. En ladera el criterio se cumple solo si el grupo está por debajo de TODO el
       entorno, así que no castiga la pendiente.
    2. Semillas (mínimo por celda) y prueba de pozos con plano local robusto (R2): plano por
       mínimos cuadrados con las semillas vecinas (5×5 sin la central, dos pasadas excluyendo
       atípicos), y además prueba direccional: un pozo queda bajo el plano en TODAS las
       direcciones, una vaguada solo en la transversal (a lo largo del cauce la semilla está
       alineada con sus vecinas). Umbral de pozo = ``pit_threshold + slope_k·s·cell``.
    3. Densificación progresiva del TIN (R3): ``densify_iterations`` pasadas. En cada una se evalúan
       los candidatos contra el TIN aceptado (distancia vertical a la faceta y ángulo con el vértice
       más cercano, como Axelsson) y se añade el mejor candidato de cada subcelda (``cell``/2,
       /4...). Las subceldas evitan añadir de golpe un matorral entero.
    4. Clasificación final contra el TIN densificado con umbral adaptado a la pendiente:
       ``t = threshold + slope_k·s·L`` (L = distancia al vértice más cercano, tope
       ``threshold_cap``). En pendientes > ``steep_slope`` un punto solo se degrada si está por
       encima de la faceta que lo contiene Y de sus vecinas (salvaguarda de escarpes y crestas).
"""

from __future__ import annotations

import time
from typing import Any

import numpy as np
from scipy import ndimage
from scipy.interpolate import LinearNDInterpolator, NearestNDInterpolator
from scipy.spatial import Delaunay, cKDTree


def refine(arr: np.ndarray, cell: float = 2.0, threshold: float = 0.15,
           pit_threshold: float = 1.0, *, algorithm: str = "envelope",
           slope_k: float | None = None, threshold_cap: float | None = None,
           steep_slope: float | None = None,
           densify_iterations: int | None = None, densify_angle: float | None = None,
           densify_angle_steep: float | None = None, densify_min_spacing: float | None = None,
           low_groups: bool | None = None, low_group_max: int | None = None,
           low_group_delta: float | None = None, low_group_radius: float | None = None,
           seed_tolerance: float | None = None, vertex_planes: bool | None = None,
           seed_rank: int | None = None, densify_floor: float | None = None,
           steep_keep: bool | None = None, envelope_steep_keep: float | None = None,
           debug: bool = False) -> dict[str, Any]:
    """Refina la clase 2 de ``arr`` (in situ). ``algorithm``: "envelope" (por defecto) o "axelsson".
    Los parámetros con None toman el valor por defecto del algoritmo (ver AXELSSON_DEFAULTS).
    envelope_steep_keep (solo "envelope", EXPERIMENTAL y vetado, E0): salvaguarda de escarpes; ver
    ENVELOPE_DEFAULTS, que explica por qué la pendiente sale de la rejilla de semillas y no de la faceta.
    debug=True (solo axelsson) añade ``_tin_vertices``: índices en ``arr`` de los vértices del TIN
    final (semillas y densificados), para validación."""
    if algorithm == "envelope":
        sk = envelope_steep_keep if envelope_steep_keep is not None else ENVELOPE_DEFAULTS["steep_keep"]
        return _refine_envelope(arr, cell, threshold, pit_threshold, steep_keep=sk,
                                seed_rank=int(ENVELOPE_DEFAULTS.get("seed_rank") or 0),
                                seed_cap=ENVELOPE_DEFAULTS.get("seed_cap"),
                                below=dict(ENVELOPE_DEFAULTS) if ENVELOPE_DEFAULTS.get("below_surface") else None)
    if algorithm != "axelsson":
        raise ValueError(f"algoritmo de refinamiento desconocido: {algorithm!r}")
    given = {"slope_k": slope_k, "threshold_cap": threshold_cap, "steep_slope": steep_slope,
             "densify_iterations": densify_iterations, "densify_angle": densify_angle,
             "densify_angle_steep": densify_angle_steep, "densify_min_spacing": densify_min_spacing,
             "low_groups": low_groups, "low_group_max": low_group_max, "low_group_delta": low_group_delta,
             "low_group_radius": low_group_radius, "seed_tolerance": seed_tolerance,
             "vertex_planes": vertex_planes, "seed_rank": seed_rank, "densify_floor": densify_floor,
             "steep_keep": steep_keep}
    opts = {**AXELSSON_DEFAULTS, **{k: v for k, v in given.items() if v is not None}}
    return _refine_axelsson(arr, cell, threshold, pit_threshold, debug=debug, **opts)


# Valores elegidos con el arnés offline sobre PNOA 4512 (calibración) y 4515 (prueba), SMRF perfil
# montana (concordancia con el CNIG, no exactitud). Notas de la calibración:
# - slope_k > 0 (umbral que crece con la pendiente) bajó el tipo I pero subió más el tipo II:
#   con k = 0,2 el kappa no cambió y con k = 0,5 bajó (0,84 → 0,81 en 4512). Queda en 0.
# - Los planos tangentes de los vértices y la salvaguarda de facetas vecinas en todas las
#   pendientes aceptaban matorral (tipo II 10-12 %); la salvaguarda se limita a pendiente > 100 %.
# - La semilla «segundo punto más bajo» evita el TIN hundido por retornos débiles bajo el terreno
#   (kappa 0,842 → 0,888 en 4515 con el resto igual).
# Opciones del refinado por envolvente (por defecto, el comportamiento histórico).
# steep_keep (m/m, EXPERIMENTAL, E0, vetado): donde la pendiente local de las semillas supera este
# valor, no se degrada (ni a 1 ni a 7) el suelo que aceptó el filtro principal. None = desactivado.
# La pendiente es la media 3×3 del |gradiente| de la rejilla de semillas, NO la de la faceta del TIN:
# en un talweg, la faceta que cruza la V une semillas de los dos flancos a la misma cota y sale casi
# horizontal (≈ 0,05 en un valle al 300 %), así que con ella el suelo del cauce seguía pasando a 7.
# En PNOA recupera suelo en paredones (tipo I con pendiente > 150 %: 66 -> 47 % y 74 -> 45 % con
# 1,0), pero conserva la vegetación que SMRF aceptó allí: el suelo falso con h > 1 m sube +302 / +558 %
# (con 1,5: +17 / +314 %). Vetado; ver bench/README.md.
# seed_rank (EXPERIMENTAL, H30): semilla = el seed_rank-ésimo punto más bajo de la celda (0 = el mínimo,
# el comportamiento histórico). Con ruido bajo sin marcar, el mínimo hunde la envolvente unos
# centímetros y con refine_threshold pequeño se recorta suelo bueno en llano.
# below_surface (EXPERIMENTAL, E-below, H30/H32): limpieza de semillas al estilo TerraScan «Below surface»
# / LP360: por cada semilla, plano por mínimos cuadrados con sus below_k semillas vecinas; se descarta si
# queda por debajo más de máx(below_limit × media|residuo| de los vecinos, below_ztol); below_passes pasadas.
ENVELOPE_DEFAULTS: dict[str, Any] = {"steep_keep": None, "seed_rank": 0, "below_surface": False,
                                     "below_k": 25, "below_limit": 3.0, "below_ztol": 0.05, "below_passes": 2,
                                     "seed_cap": None}
# seed_cap (EXPERIMENTAL, E-dens, H32): en celdas con más de seed_cap puntos de suelo, la semilla es el mínimo
# de una submuestra DETERMINISTA de seed_cap puntos (los de menor hash de GpsTime/X/Y). El mínimo de n puntos se
# hunde con n (simulación de la DT, σ 3,5 cm: -6,6 cm con n = 20, -11,6 cm con n = 1200); el de 10, ~-5,4 cm.
# seed_cap = "auto": se activa (SEED_CAP_AUTO["k"]) solo si la densidad del suelo de SMRF en las celdas ocupadas
# supera SEED_CAP_AUTO["min_density"] (pts/m²): nubes densas de dron. En PNOA (8-20 pts/m²) no se activa nunca.
# DESACTIVADO por defecto (seed_cap None) hasta validarlo en una segunda nube DJI con referencia (DT, 2026-10-19).
SEED_CAP_AUTO = {"k": 10, "min_density": 50.0}


def _point_hash(arr: np.ndarray, idx: np.ndarray) -> np.ndarray:
    """Hash determinista (splitmix64) de (GpsTime, X, Y) cuantizados; sin estado ni aleatoriedad."""
    names = arr.dtype.names
    h = np.zeros(idx.size, dtype=np.uint64)
    with np.errstate(over="ignore"):
        for name, q in (("GpsTime", 1e6), ("X", 1e3), ("Y", 1e3)):
            if name in names:
                v = np.round(arr[name][idx].astype(np.float64) * q).astype(np.int64).view(np.uint64)
                h ^= v + np.uint64(0x9E3779B97F4A7C15) + (h << np.uint64(6)) + (h >> np.uint64(2))
                h ^= h >> np.uint64(30); h *= np.uint64(0xBF58476D1CE4E5B9)
                h ^= h >> np.uint64(27); h *= np.uint64(0x94D049BB133111EB); h ^= h >> np.uint64(31)
    return h


TIN_JITTER_M = 1e-6


def tin_points(arr: np.ndarray) -> np.ndarray:
    """(X, Y, Z) para triangular, con una perturbación determinista de ±1 µm por punto (hash de sus
    propias coordenadas y GpsTime). Con coordenadas cuantizadas a 1 cm hay cuadriláteros EXACTAMENTE
    cocirculares, cuya diagonal el Delaunay elige según el orden de inserción, que depende de TODA la
    nube: quitar puntos a cientos de metros cambiaba celdas del MDT (L-H33, ii-b). Con los puntos en
    posición general la triangulación es única y solo cambia cerca de lo que cambió."""
    out = np.zeros(len(arr), dtype=[("X", "f8"), ("Y", "f8"), ("Z", "f8")])
    hs = _point_hash(arr, np.arange(len(arr)))
    out["X"] = arr["X"] + ((hs & np.uint64(0xFFFFF)).astype(np.float64) / 0xFFFFF - 0.5) * 2 * TIN_JITTER_M
    out["Y"] = arr["Y"] + (((hs >> np.uint64(20)) & np.uint64(0xFFFFF)).astype(np.float64) / 0xFFFFF - 0.5) * 2 * TIN_JITTER_M
    out["Z"] = arr["Z"]
    return out


def _below_surface(x: np.ndarray, y: np.ndarray, z: np.ndarray, k: int, limit: float, ztol: float,
                   passes: int) -> np.ndarray:
    """Máscara de semillas que se conservan tras la limpieza «Below surface» (E-below)."""
    keep = np.ones(x.size, bool)
    for _ in range(max(1, passes)):
        idx = np.flatnonzero(keep)
        if idx.size <= k + 3:
            break
        kk = min(k, idx.size - 1)
        _, nb = cKDTree(np.c_[x[idx], y[idx]]).query(np.c_[x[idx], y[idx]], k=kk + 1, workers=-1)
        nb = idx[nb[:, 1:]]                                   # sin la propia semilla
        dx, dy = x[nb] - x[idx, None], y[nb] - y[idx, None]   # plano centrado en la semilla
        zn = z[nb]
        Sxx, Sxy, Syy = (dx * dx).sum(1), (dx * dy).sum(1), (dy * dy).sum(1)
        Sx, Sy, n = dx.sum(1), dy.sum(1), np.full(idx.size, float(kk))
        Sxz, Syz, Sz = (dx * zn).sum(1), (dy * zn).sum(1), zn.sum(1)
        A = np.stack([np.stack([Sxx, Sxy, Sx], -1), np.stack([Sxy, Syy, Sy], -1), np.stack([Sx, Sy, n], -1)], -2)
        rhs = np.stack([Sxz, Syz, Sz], -1)
        ok = np.abs(np.linalg.det(A)) > 1e-9
        coef = np.zeros((idx.size, 3))
        coef[ok] = np.linalg.solve(A[ok], rhs[ok][..., None])[..., 0]
        res_n = zn - (coef[:, :1] * dx + coef[:, 1:2] * dy + coef[:, 2:3])
        tol = np.maximum(limit * np.abs(res_n).mean(1), ztol)
        drop = ok & (z[idx] - coef[:, 2] < -tol)
        if not drop.any():
            break
        keep[idx[drop]] = False
    return keep

AXELSSON_DEFAULTS: dict[str, Any] = {
    "slope_k": 0.0,               # t = threshold + k·s·L (k > 0: umbral adaptado a la pendiente)
    "threshold_cap": 1.0,         # tope del umbral adaptado (m)
    "steep_slope": 1.0,           # pendiente (m/m) a partir de la cual rige la salvaguarda de escarpes
    "densify_iterations": 2,
    "densify_angle": 6.0,         # ángulo de iteración (°) de Axelsson
    "densify_angle_steep": 20.0,  # en pendientes > steep_slope
    "densify_min_spacing": 1.0,   # subcelda mínima de densificación (m)
    "densify_floor": 0.03,        # tolerancia mínima de la densificación (ruido del sensor, m)
    "low_groups": True,
    "low_group_max": 5,
    "low_group_delta": 0.5,
    "low_group_radius": 3.0,
    "seed_rank": 1,               # 0 = punto más bajo de la celda, 1 = el segundo más bajo...
    "seed_tolerance": 0.2,        # semillas más bajas que esto bajo el plano local no forman el TIN
    "vertex_planes": False,       # usar también los planos tangentes de los vértices (crestas suaves)
    "steep_keep": False,          # en pendiente > steep_slope no degradar nunca puntos del filtro
}


# --------------------------------------------------------------------------- envolvente (histórico)

def _refine_envelope(arr: np.ndarray, cell: float, threshold: float, pit_threshold: float,
                     steep_keep: float | None = None, seed_rank: int = 0,
                     below: dict | None = None, seed_cap: int | None = None) -> dict[str, Any]:
    cls = arr["Classification"]
    g = np.flatnonzero(cls == 2)
    if g.size < 10:
        return {"applied": False, "reason": "menos de 10 puntos de suelo"}
    x, y, z = arr["X"][g], arr["Y"][g], arr["Z"][g]
    # H33: rejilla anclada a múltiplos de la celda (como H11), no al mínimo de los datos: el resultado
    # no depende del recorte de la nube y el teselado (F3d) reproduce el procesamiento completo.
    x0, y0 = np.floor(x.min() / cell) * cell, np.floor(y.min() / cell) * cell
    ix = np.floor((x - x0) / cell).astype(np.int64)
    iy = np.floor((y - y0) / cell).astype(np.int64)
    w, h = int(ix.max()) + 1, int(iy.max()) + 1
    key = iy * w + ix

    # 1) Semilla = punto más bajo de cada celda (posición real)
    order = np.lexsort((z, key))
    first = np.r_[True, key[order][1:] != key[order][:-1]]
    capped_cells = 0
    auto_info = None
    if seed_cap == "auto":
        occupied = int(first.sum())
        dens = g.size / max(occupied * cell * cell, 1e-9)
        active = dens > SEED_CAP_AUTO["min_density"]
        auto_info = {"seed_cap_auto": {"ground_density_pts_m2": round(float(dens), 1), "activated": bool(active),
                                       **SEED_CAP_AUTO}}
        seed_cap = SEED_CAP_AUTO["k"] if active else None
    if seed_cap:
        # E-dens: en celdas con más de seed_cap puntos, mínimo de los seed_cap de menor hash (determinista)
        K = int(seed_cap)
        hsh = _point_hash(arr, g)
        oh = np.lexsort((hsh, key))
        fh = np.r_[True, key[oh][1:] != key[oh][:-1]]
        start_h = np.flatnonzero(fh); cnt = np.diff(np.r_[start_h, oh.size])
        rank = np.arange(oh.size) - np.repeat(start_h, cnt)
        sub = oh[rank < K]                                    # submuestra: <= K puntos por celda
        osub = sub[np.lexsort((z[sub], key[sub]))]
        fs = np.r_[True, key[osub][1:] != key[osub][:-1]]
        order, first = osub, fs
        capped_cells = int((cnt > K).sum())
    if seed_rank > 0:   # el seed_rank-ésimo más bajo de cada celda (o el último si tiene menos puntos)
        start = np.flatnonzero(first)
        count = np.diff(np.r_[start, order.size])
        seeds = order[start + np.minimum(seed_rank, count - 1)]
    else:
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
    below_info = {}
    if below:
        keep = _below_surface(x[good], y[good], z[good], int(below["below_k"]), float(below["below_limit"]),
                              float(below["below_ztol"]), int(below["below_passes"]))
        below_info = {"below_surface_seeds_removed": int((~keep).sum()),
                      **{k: below[k] for k in ("below_k", "below_limit", "below_ztol", "below_passes")}}
        good = good[keep]
    if good.size < 3:
        return {"applied": False, "reason": "semillas insuficientes"}

    # 3) Envolvente TIN de las semillas evaluada en cada punto de suelo
    # Coordenadas locales (origen anclado): con UTM, Qhull resolvía los cuadriláteros casi
    # cocirculares de la rejilla de semillas según el conjunto completo, y quitar 0,5 m del borde
    # cambiaba ~14 000 puntos en toda la tesela (H33). Centradas, 0 cambios a > 16 m del borde.
    # Además, perturbación determinista de 1 µm por semilla (hash de sus propias coordenadas): en
    # rejillas casi regulares hay cuadriláteros EXACTAMENTE cocirculares, cuya diagonal Qhull elige
    # según el conjunto; con los puntos en posición general la triangulación de Delaunay es única.
    xl, yl = x - x0, y - y0
    hs = _point_hash(arr, g[good])
    jx = ((hs & np.uint64(0xFFFFF)).astype(np.float64) / 0xFFFFF - 0.5) * 2e-6
    jy = (((hs >> np.uint64(20)) & np.uint64(0xFFFFF)).astype(np.float64) / 0xFFFFF - 0.5) * 2e-6
    tri = Delaunay(np.c_[xl[good] + jx, yl[good] + jy])
    ez = LinearNDInterpolator(tri, z[good])(xl, yl)
    out = ~np.isfinite(ez)
    if out.any():  # fuera del casco convexo de las semillas
        ez[out] = NearestNDInterpolator(np.c_[xl[good], yl[good]], z[good])(xl[out], yl[out])
    res = z - ez

    low = res < -pit_threshold
    high = res > threshold
    kept = {}
    if steep_keep is not None:
        # E0: en escarpes la cuerda del TIN de semillas no representa el terreno (H9/H14): ahí se
        # respeta la decisión del filtro principal y no se degrada nada.
        # Pendiente local de las semillas: media 3×3 del |gradiente| de la rejilla de semillas. No se
        # anula en talwegs ni crestas, donde la faceta que cruza la V es casi horizontal.
        gy_, gx_ = np.gradient(filled, cell)
        slope_cell = ndimage.uniform_filter(np.hypot(gx_, gy_), size=3, mode="nearest").ravel()
        steep = slope_cell[key] > steep_keep
        kept = {"steep_keep_m_per_m": steep_keep, "steep_points": int(steep.sum()),
                "kept_steep_high": int((high & steep).sum()), "kept_steep_low": int((low & steep).sum())}
        high &= ~steep
        low &= ~steep
    new = cls.copy()
    new[g[high]] = 1
    new[g[low]] = 7
    arr["Classification"] = new
    return {"applied": True, "algorithm": "envelope", "cell_m": cell, "threshold_m": threshold,
            "pit_threshold_m": pit_threshold, "seed_rank": seed_rank,
            **({"seed_cap": int(seed_cap), "seed_cap_cells": capped_cells} if seed_cap else {}),
            **(auto_info or {}),
            **below_info, **kept,
            "ground_before": int(g.size), "ground_after": int(g.size - high.sum() - low.sum()),
            "removed_above_envelope": int(high.sum()), "removed_as_pits": int(low.sum()),
            "pit_seeds": int(pit_seed.sum()), "seeds": int(good.size)}


# --------------------------------------------------------------------------- utilidades de rejilla

def _ring_kernel(r_out: int, r_in: int = -1) -> np.ndarray:
    """Ventana cuadrada (2·r_out+1)² con el cuadrado central de radio r_in a cero (r_in < 0: sin hueco)."""
    k = np.ones((2 * r_out + 1, 2 * r_out + 1))
    if r_in >= 0:
        k[r_out - r_in:r_out + r_in + 1, r_out - r_in:r_out + r_in + 1] = 0
    return k


def _plane_fit(gx: np.ndarray, gy: np.ndarray, gz: np.ndarray, w: np.ndarray, kernel: np.ndarray,
               min_n: int = 4) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Plano z = a·x + b·y + c por mínimos cuadrados con los valores (x, y, z) de las celdas vecinas
    según ``kernel`` y pesos ``w`` (0 = excluida). Vectorizado con correlaciones. Devuelve a, b, c
    y el número de vecinas; si hay pocas o están alineadas, el plano es horizontal (media)."""
    w = np.where(np.isfinite(gz), w, 0.0)
    X = np.where(w > 0, gx, 0.0); Y = np.where(w > 0, gy, 0.0); Z = np.where(w > 0, gz, 0.0)

    def S(v):
        return ndimage.correlate(w * v, kernel, mode="constant", cval=0.0)

    n = S(np.ones_like(w))
    nn = np.maximum(n, 1e-12)
    mx, my, mz = S(X) / nn, S(Y) / nn, S(Z) / nn
    cxx = S(X * X) / nn - mx * mx; cyy = S(Y * Y) / nn - my * my; cxy = S(X * Y) / nn - mx * my
    cxz = S(X * Z) / nn - mx * mz; cyz = S(Y * Z) / nn - my * mz
    det = cxx * cyy - cxy * cxy
    ok = (n >= min_n) & (det > 1e-6 * np.maximum(cxx + cyy, 1e-12) ** 2)
    sd = np.where(ok, det, 1.0)
    a = np.where(ok, (cxz * cyy - cyz * cxy) / sd, 0.0)
    b = np.where(ok, (cyz * cxx - cxz * cxy) / sd, 0.0)
    c = mz - a * mx - b * my
    c = np.where(n > 0, c, np.nan)
    return a, b, c, n


def _shift(g: np.ndarray, di: int, dj: int) -> np.ndarray:
    """out[i, j] = g[i + di, j + dj] (NaN fuera)."""
    h, w = g.shape
    out = np.full_like(g, np.nan, dtype=float)
    i0, i1 = max(0, -di), min(h, h - di)
    j0, j1 = max(0, -dj), min(w, w - dj)
    if i0 < i1 and j0 < j1:
        out[i0:i1, j0:j1] = g[i0 + di:i1 + di, j0 + dj:j1 + dj]
    return out


AXES = ((0, 1), (1, 0), (1, 1), (1, -1))


def _pit_test(gx, gy, gz, valid, pit_eff, radius=2, robust_passes=2):
    """Prueba de pozos con plano local robusto + prueba direccional.

    Devuelve (pit, residual, a, b): residual de cada semilla respecto al plano de sus vecinas.
    Una semilla es pozo si queda más de ``pit_eff`` bajo el plano Y su profundidad direccional
    (mínima entre 4 ejes de la media de las vecinas opuestas menos ella, sobre residuos al plano)
    también supera ``pit_eff``: un thalweg está alineado con sus vecinas a lo largo del cauce."""
    kern = _ring_kernel(radius, 0)
    w = valid.astype(float)
    for _ in range(robust_passes):
        a, b, c, n = _plane_fit(gx, gy, gz, w, kern)
        r = gz - (a * gx + b * gy + c)
        w = (valid & ~(np.abs(r) > pit_eff)).astype(float)
    cand = valid & (r < -pit_eff)
    depth = np.full(gz.shape, np.nan)
    if cand.any():
        rP = r
        axis_depth = []
        for di, dj in AXES:
            best = np.full(gz.shape, np.nan)
            for k in range(1, radius + 1):
                xa, ya, za = (_shift(v, k * di, k * dj) for v in (gx, gy, gz))
                xb, yb, zb = (_shift(v, -k * di, -k * dj) for v in (gx, gy, gz))
                ra = za - (a * xa + b * ya + c)
                rb = zb - (a * xb + b * yb + c)
                # con las dos vecinas, su media; en el borde de los datos, la que haya
                d = np.where(np.isfinite(ra) & np.isfinite(rb), 0.5 * (ra + rb), np.fmax(ra, rb)) - rP
                best = np.fmax(best, d)
            axis_depth.append(best)
        st = np.stack(axis_depth)
        depth = np.where(np.isfinite(st), st, np.inf).min(axis=0)     # mínimo entre ejes con datos
        depth = np.where(np.isfinite(depth), depth, -r)
    pit = cand & (depth > pit_eff)
    return pit, r, a, b




# --------------------------------------------------------------------------- R4: grupos bajos

def low_point_groups(x: np.ndarray, y: np.ndarray, z: np.ndarray, max_group: int = 5, delta: float = 0.5,
                     radius: float = 3.0, min_neighbors: int | None = None, k_pre: int = 16) -> np.ndarray:
    """Máscara de puntos que forman un grupo de <= max_group puntos más de ``delta`` por debajo del
    resto de puntos en un radio ``radius`` (estilo *Low points* de TerraScan, modo grupos).

    Un punto es bajo si dentro del radio como mucho max_group puntos (él incluido) tienen
    z < z_p + delta. En ladera la mitad de los vecinos queda por debajo y en una vaguada los puntos
    del cauce están a la misma cota, así que no se marcan. Se confirma con un plano por mínimos
    cuadrados de los vecinos de fuera del grupo: el punto debe quedar más de ``delta`` por debajo
    (evita marcar el borde de la nube, con vecinos solo ladera arriba).
    Primero se filtra con los k_pre vecinos más cercanos (un subconjunto: si ya hay más de
    max_group por debajo, el radio completo también los tiene) y solo los candidatos se evalúan
    con todos los vecinos del radio."""
    n = len(x)
    out = np.zeros(n, bool)
    if n < max_group + 2:
        return out
    min_neighbors = min_neighbors or max(2 * max_group + 2, 8)
    tree = cKDTree(np.c_[x, y])
    k = min(k_pre, n)
    pre = []
    step = 2_000_000
    for s0 in range(0, n, step):
        sl = np.arange(s0, min(n, s0 + step))
        dist, idx = tree.query(np.c_[x[sl], y[sl]], k=k, distance_upper_bound=radius, workers=-1)
        zn = np.where(np.isfinite(dist), z[np.minimum(idx, n - 1)], np.inf)
        pre.append(sl[(zn < z[sl, None] + delta).sum(axis=1) <= max_group])
    ci = np.concatenate(pre)
    if ci.size == 0:
        return out
    lists = tree.query_ball_point(np.c_[x[ci], y[ci]], r=radius, workers=-1)
    cnt = np.fromiter((len(v) for v in lists), np.int64, len(lists))
    nb = np.concatenate([np.asarray(v, np.int64) for v in lists]) if cnt.sum() else np.zeros(0, np.int64)
    owner = np.repeat(np.arange(ci.size), cnt)
    zr = z[nb] - z[ci[owner]]
    grp = zr < delta                                        # miembros del grupo (incluye al punto)
    n_grp = np.bincount(owner, grp, minlength=ci.size)
    w = (~grp).astype(float)
    X, Y = x[nb] - x[ci[owner]], y[nb] - y[ci[owner]]

    def S(v):
        return np.bincount(owner, w * v, minlength=ci.size)

    sw = S(np.ones_like(X))
    nn = np.maximum(sw, 1e-12)
    mx, my, mz = S(X) / nn, S(Y) / nn, S(zr) / nn
    cxx, cyy, cxy = S(X * X) / nn - mx * mx, S(Y * Y) / nn - my * my, S(X * Y) / nn - mx * my
    cxz, cyz = S(X * zr) / nn - mx * mz, S(Y * zr) / nn - my * mz
    det = cxx * cyy - cxy ** 2
    good = (sw >= min_neighbors) & (det > 1e-6 * np.maximum(cxx + cyy, 1e-12) ** 2)
    sd = np.where(good, det, 1.0)
    a = np.where(good, (cxz * cyy - cyz * cxy) / sd, 0.0)
    b = np.where(good, (cyz * cxx - cxz * cxy) / sd, 0.0)
    plane_at_p = mz - a * mx - b * my                       # cota del plano en el punto (relativa)
    out[ci] = good & (n_grp <= max_group) & (plane_at_p > delta)
    return out


# --------------------------------------------------------------------------- TIN

def _facet_planes(pts: np.ndarray, zv: np.ndarray, simplices: np.ndarray):
    """Coeficientes (a, b, c) de z = a·x + b·y + c de cada triángulo."""
    p0, p1, p2 = (pts[simplices[:, i]] for i in range(3))
    z0, z1, z2 = (zv[simplices[:, i]] for i in range(3))
    ux, uy, uz = p1[:, 0] - p0[:, 0], p1[:, 1] - p0[:, 1], z1 - z0
    vx, vy, vz = p2[:, 0] - p0[:, 0], p2[:, 1] - p0[:, 1], z2 - z0
    nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
    nz = np.where(np.abs(nz) < 1e-12, 1e-12, nz)
    a, b = -nx / nz, -ny / nz
    c = z0 - a * p0[:, 0] - b * p0[:, 1]
    return a, b, c


def _evaluate(tri: Delaunay, pts: np.ndarray, zv: np.ndarray, gv: np.ndarray, sv: np.ndarray,
              qx: np.ndarray, qy: np.ndarray, qz: np.ndarray, steep: float,
              vertex_planes: bool = True) -> dict[str, np.ndarray]:
    """Residuos de cada consulta respecto a varios modelos locales del terreno:
    - dz_f: faceta que la contiene (TIN);
    - dz_v: planos tangentes de sus 3 vértices (cota + gradiente del vértice), mín. y máx.;
    - dz_nb / dz_nb_hi: facetas vecinas (mín. y máx.), solo usadas en pendiente > ``steep``.
    ``hi`` = el modelo que deja el punto más bajo (para decidir «está por encima»: se degrada solo
    si TODOS los modelos lo ven alto); ``lo`` = el que lo deja más alto (pozos: todos lo ven bajo).
    Fuera del casco convexo se usa el plano tangente del vértice más cercano."""
    q = np.c_[qx, qy]
    simp = tri.find_simplex(q)
    inside = simp >= 0
    a, b, c = _facet_planes(pts, zv, tri.simplices)
    si = np.where(inside, simp, 0)
    dz_f = qz - (a[si] * qx + b[si] * qy + c[si])
    V = tri.simplices[si]
    dx = qx[:, None] - pts[V, 0]; dy = qy[:, None] - pts[V, 1]
    dzv_all = qz[:, None] - (zv[V] + gv[V, 0] * dx + gv[V, 1] * dy)
    L2 = np.hypot(dx, dy)
    L3 = np.sqrt(L2 ** 2 + (qz[:, None] - zv[V]) ** 2)
    T = tri.transform[si]
    bary = np.einsum("nij,nj->ni", T[:, :2, :], q - T[:, 2, :])
    bary = np.clip(np.c_[bary, 1 - bary.sum(axis=1)], 0, 1)
    s = (bary * sv[V]).sum(axis=1) / np.maximum(bary.sum(axis=1), 1e-12)
    slope_f = np.hypot(a[si], b[si])
    dz_nb = dz_f.copy()
    dz_nb_hi = dz_f.copy()
    nbr = tri.neighbors[si]
    for j in range(3):
        f = nbr[:, j]
        okf = f >= 0
        fs = np.where(okf, f, 0)
        dzj = qz - (a[fs] * qx + b[fs] * qy + c[fs])
        dz_nb = np.where(okf, np.minimum(dz_nb, dzj), dz_nb)
        dz_nb_hi = np.where(okf, np.maximum(dz_nb_hi, dzj), dz_nb_hi)
    l2, l3 = L2.min(axis=1), L3.min(axis=1)
    dv_min, dv_max = dzv_all.min(axis=1), dzv_all.max(axis=1)
    if (~inside).any():
        o = np.flatnonzero(~inside)
        dd, ii = cKDTree(pts).query(q[o], workers=-1)
        dzt = qz[o] - (zv[ii] + gv[ii, 0] * (qx[o] - pts[ii, 0]) + gv[ii, 1] * (qy[o] - pts[ii, 1]))
        dz_f[o] = dz_nb[o] = dz_nb_hi[o] = dv_min[o] = dv_max[o] = dzt
        s[o] = sv[ii]; slope_f[o] = sv[ii]; l2[o] = dd; l3[o] = np.hypot(dd, qz[o] - zv[ii])
    steep_m = np.maximum(s, slope_f) > steep
    hi = np.minimum(dz_f, dv_min) if vertex_planes else dz_f
    hi = np.where(steep_m, np.minimum(hi, dz_nb), hi)
    lo = np.maximum(dz_f, dv_max) if vertex_planes else dz_f
    # H14: en pendiente, un punto solo es pozo si TODOS los modelos (también las facetas vecinas)
    # lo ven bajo, simétrico a ``hi``. Antes, en un talweg o al pie de un paredón, el suelo bajo
    # la cuerda de su faceta pasaba a 7 con pit_threshold fijo.
    lo = np.where(steep_m, np.maximum(lo, dz_nb_hi), lo)
    return {"dz_f": dz_f, "hi": hi, "lo": lo, "s": np.maximum(s, 0.0), "slope_f": slope_f,
            "steep": steep_m, "l2": l2, "l3": l3}


# --------------------------------------------------------------------------- Axelsson

def _refine_axelsson(arr: np.ndarray, cell: float, threshold: float, pit_threshold: float, *,
                     slope_k: float, threshold_cap: float, steep_slope: float, densify_iterations: int,
                     densify_angle: float, densify_angle_steep: float, densify_min_spacing: float,
                     low_groups: bool, low_group_max: int, low_group_delta: float,
                     low_group_radius: float, seed_tolerance: float, vertex_planes: bool,
                     seed_rank: int, densify_floor: float, steep_keep: bool,
                     debug: bool = False) -> dict[str, Any]:
    t_start = time.time()
    timings: dict[str, float] = {}
    cls = arr["Classification"]
    g = np.flatnonzero(cls == 2)
    if g.size < 10:
        return {"applied": False, "reason": "menos de 10 puntos de suelo"}
    # H33: origen anclado a la red de la celda (también sirve de origen local, mejor condicionamiento)
    x0, y0 = float(np.floor(arr["X"][g].min() / cell) * cell), float(np.floor(arr["Y"][g].min() / cell) * cell)
    xl = arr["X"][g].astype(float) - x0           # coordenadas locales (mejor condicionamiento)
    yl = arr["Y"][g].astype(float) - y0
    z = arr["Z"][g].astype(float)
    new_g = np.full(g.size, 2, np.uint8)

    # 1) R4: grupos de puntos bajos
    n_low = 0
    if low_groups:
        t = time.time()
        low = low_point_groups(xl, yl, z, low_group_max, low_group_delta, low_group_radius)
        new_g[low] = 7
        n_low = int(low.sum())
        timings["low_groups_s"] = round(time.time() - t, 2)
    alive = new_g == 2
    ia = np.flatnonzero(alive)
    if ia.size < 10:
        return {"applied": False, "reason": "menos de 10 puntos de suelo tras los grupos bajos"}

    # 2) Semillas y prueba de pozos (R2)
    t = time.time()
    ix = np.floor(xl / cell).astype(np.int64)
    iy = np.floor(yl / cell).astype(np.int64)
    w, h = int(ix.max()) + 1, int(iy.max()) + 1
    key = iy * w + ix
    order = ia[np.lexsort((z[ia], key[ia]))]
    ko = key[order]
    start = np.flatnonzero(np.r_[True, ko[1:] != ko[:-1]])
    count = np.diff(np.r_[start, ko.size])
    # semilla = el seed_rank-ésimo punto más bajo de la celda (0 = el mínimo): el mínimo recoge con
    # frecuencia retornos débiles o multitrayectoria unos decímetros bajo el terreno
    seeds = order[start + np.minimum(seed_rank, count - 1)]
    sk = key[seeds]
    gx = np.full(h * w, np.nan); gy = gx.copy(); gz = gx.copy()
    gx[sk], gy[sk], gz[sk] = xl[seeds], yl[seeds], z[seeds]
    gx, gy, gz = gx.reshape(h, w), gy.reshape(h, w), gz.reshape(h, w)
    valid = np.isfinite(gz)
    # gradiente local: plano 3×3 (con la central); pendiente = media de |gradiente| en 3×3, que no
    # se anula en crestas y vaguadas (el gradiente medio sí)
    a3, b3, _, n3 = _plane_fit(gx, gy, gz, valid.astype(float), _ring_kernel(1), min_n=3)
    g3 = np.where(valid & (n3 >= 3), np.hypot(a3, b3), np.nan)
    num = ndimage.correlate(np.nan_to_num(g3), np.ones((3, 3)), mode="constant")
    den = ndimage.correlate(np.isfinite(g3).astype(float), np.ones((3, 3)), mode="constant")
    s_grid = np.where(den > 0, num / np.maximum(den, 1), 0.0)
    # H14: en pendiente > steep_slope la prueba de grupos bajos no distingue un talweg de un pozo (el
    # plano de los vecinos de una V simétrica queda por encima del cauce). Allí los grupos vuelven
    # a ser candidatos y los decide la prueba final con todos los modelos (facetas vecinas incluidas).
    low_restored = 0
    if low_groups and n_low:
        back = (new_g == 7) & (s_grid.ravel()[key] > steep_slope)
        new_g[back] = 2
        alive = alive | back
        low_restored = int(back.sum())
        n_low -= low_restored
    # semillas bajas: el mínimo por celda recoge también retornos débiles y ruido bajo unos
    # centímetros-decímetros bajo el terreno; con ellos el TIN queda hundido y se rechaza suelo
    # bueno. Se excluyen como semillas (siguen siendo candidatas) las que quedan más de
    # seed_tolerance bajo el plano local Y en todas las direcciones (las de vaguada se conservan).
    pit_eff = pit_threshold + slope_k * s_grid * cell
    seed_eff = seed_tolerance + 0.5 * slope_k * s_grid * cell
    low_seed, _, _, _ = _pit_test(gx, gy, gz, valid, seed_eff)
    pit, _, _, _ = _pit_test(gx, gy, gz, valid, pit_eff)
    pit_seed = pit.ravel()[sk]
    excl = low_seed.ravel()[sk] | pit_seed
    good = seeds[~excl]
    if good.size < 3:
        return {"applied": False, "reason": "semillas insuficientes"}
    timings["seeds_s"] = round(time.time() - t, 2)

    # 3) Densificación progresiva (R3) y 4) clasificación final
    in_tin = np.zeros(g.size, bool); in_tin[good] = True
    s_pt = np.zeros(g.size); s_pt[good] = s_grid.ravel()[key[good]]
    # gradiente de cada vértice: el del plano 3×3 de su celda (suave; en una cresta, el de la
    # celda del flanco correspondiente)
    ga, gb = np.nan_to_num(a3.ravel()), np.nan_to_num(b3.ravel())
    grad = np.c_[ga[key], gb[key]]
    seed_tol_pt = seed_eff.ravel()[key]
    cand = alive & ~in_tin
    tan_a, tan_as = np.tan(np.radians(densify_angle)), np.tan(np.radians(densify_angle_steep))
    iters = []
    sub = cell
    for it in range(densify_iterations + 1):
        final = it == densify_iterations
        t = time.time()
        v = np.flatnonzero(in_tin)
        v = v[np.argsort(key[v], kind="stable")]
        pts = np.c_[xl[v], yl[v]]
        tri = Delaunay(pts)
        c_idx = np.flatnonzero(cand)
        c_idx = c_idx[np.argsort(key[c_idx], kind="stable")]   # orden espacial: find_simplex rápido
        e = _evaluate(tri, pts, z[v], grad[v], s_pt[v], xl[c_idx], yl[c_idx], z[c_idx], steep_slope, vertex_planes)
        t_eff = np.minimum(threshold + slope_k * e["s"] * np.minimum(e["l2"], cell), threshold_cap)
        p_eff = pit_threshold + slope_k * e["s"] * cell
        if final:
            break
        tol = np.where(e["steep"], tan_as, tan_a) * e["l3"]       # d <= L·tan(α) (Axelsson)
        # solo puntos cercanos a la faceta (ni muy bajos, que volverían a hundir el TIN, ni sobre
        # ella más de L·tan(α)) y, en cada subcelda, el más cercano
        dzf = e["dz_f"]
        ok = (dzf >= -seed_tol_pt[c_idx]) & (dzf <= np.minimum(t_eff, np.maximum(tol, densify_floor)))
        sub = max(sub / 2, densify_min_spacing)
        nx_sub = int(np.floor(xl.max() / sub)) + 1
        oi = np.flatnonzero(ok)
        rec = {"subcell_m": sub, "tin_vertices": int(v.size)}
        if oi.size:
            ci = c_idx[oi]
            skey = np.floor(yl[ci] / sub).astype(np.int64) * nx_sub + np.floor(xl[ci] / sub).astype(np.int64)
            oo = np.lexsort((np.abs(dzf[oi]), skey))
            best = oo[np.r_[True, skey[oo][1:] != skey[oo][:-1]]]
            acc, bi = ci[best], oi[best]
            in_tin[acc] = True; cand[acc] = False
            s_pt[acc] = e["s"][bi]
            rec["accepted"] = int(acc.size)
        else:
            rec["accepted"] = 0
        rec["s"] = round(time.time() - t, 2)
        iters.append(rec)
        if rec["accepted"] == 0:
            break

    high = e["hi"] > t_eff
    if steep_keep:   # en escarpes el TIN de semillas corta en cuerda: se respeta la decisión del filtro
        high &= ~e["steep"]
    lowp = e["lo"] < -p_eff
    new_g[c_idx[high]] = 1
    new_g[c_idx[lowp]] = 7
    iters.append({"final": True, "tin_vertices": int(v.size), "s": round(time.time() - t, 2)})
    new = cls.copy()
    new[g] = new_g
    arr["Classification"] = new
    extra = {"_tin_vertices": g[np.flatnonzero(in_tin)]} if debug else {}
    return {**extra, "applied": True, "algorithm": "axelsson", "cell_m": cell, "threshold_m": threshold,
            "pit_threshold_m": pit_threshold, "slope_k": slope_k, "threshold_cap_m": threshold_cap,
            "steep_slope": steep_slope, "densify_angle_deg": densify_angle,
            "densify_angle_steep_deg": densify_angle_steep,
            "ground_before": int(g.size), "ground_after": int((new_g == 2).sum()),
            "seed_tolerance_m": seed_tolerance,
            "low_groups": n_low, "low_groups_restored_steep": low_restored,
            "seeds": int(good.size), "pit_seeds": int(pit_seed.sum()),
            "low_seeds_excluded": int(excl.sum()),
            "densified_vertices": int(in_tin.sum() - good.size),
            "removed_above_envelope": int(high.sum()), "removed_as_pits": int(lowp.sum()),
            "iterations": iters, "timings": {**timings, "total_s": round(time.time() - t_start, 2)}}
