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
# En E, 1915 puntos de ruido bajo agrupado (~100-180 m bajo el suelo) pasaron la limpieza estadística + ELM: CSF los
# tomó como suelo y el MDT quedó 133 m por debajo, sin aviso. Con una sola escala y un solo umbral no se separa una capa
# fantasma de una depresión real (escenarios sintéticos, tests/test_h42.py): la decisión es por COMPONENTE, con el
# anillo exterior como juez (H42-c, DT 2026-10-23). Constantes declaradas por la DT ANTES de ver datos (geometría).
GROSS_LOW = {
    "cell_m": 5.0,          # rejilla anclada a la red de 5 m (H33); estadístico por celda: zmin (tras estadística y ELM)
    "depth_m": 20.0,        # componente: celdas 8-conexas con zmin > 20 m bajo la referencia del anillo exterior
    "band_m": 10.0,         # alturas intermedias (paredes, taludes): entre el componente + 10 m y R_anillo − 10 m
    "ring": 2,              # anillo exterior de 1-2 celdas: R_anillo = mediana de sus zmin
    "perimeter_frac": 0.5,  # real si hay alturas intermedias en ≥ 50 % del perímetro; fantasma si hay hueco en > 50 %
    "max_width_m": 40.0,    # más ancho que esto: indeciso (invariancia H38 con el buffer de F3d); ver max_width_for
}


def max_width_for(buffer_m: float, p: dict | None = None) -> float:
    """Ancho máximo de un componente decidible: el buffer de F3d menos el anillo, para que todo componente que toque un
    núcleo quepa entero, con su anillo, en la tesela con buffer (misma decisión con y sin teselado, H38)."""
    p = p or GROSS_LOW
    return max(0.0, float(buffer_m) - p["ring"] * p["cell_m"])


class _Lattice:
    """Celdas de 'cell' m ancladas a la red absoluta del CRS (H33: no dependen de dónde empiece la nube)."""

    def __init__(self, x: np.ndarray, y: np.ndarray, z: np.ndarray, cell: float):
        self.cell = cell
        self.x0, self.y0 = np.floor(x.min() / cell) * cell, np.floor(y.min() / cell) * cell
        self.ix = ((x - self.x0) // cell).astype(np.int64)
        self.iy = ((y - self.y0) // cell).astype(np.int64)
        self.w, self.h = int(self.ix.max()) + 1, int(self.iy.max()) + 1
        self.key = self.iy * self.w + self.ix
        self.order = np.lexsort((z, self.key))          # puntos ordenados por (celda, z)
        self.skey, self.sz = self.key[self.order], z[self.order]
        zmin = np.full(self.h * self.w, np.nan)
        u, start = np.unique(self.skey, return_index=True)
        zmin[u] = self.sz[start]
        self.zmin = zmin.reshape(self.h, self.w)

    def z_of(self, cells: np.ndarray) -> np.ndarray:
        """Cotas (ordenadas por celda) de los puntos de las celdas (máscara h × w)."""
        ks = np.flatnonzero(cells.ravel())
        a, b = np.searchsorted(self.skey, ks, "left"), np.searchsorted(self.skey, ks, "right")
        return np.concatenate([self.sz[i:j] for i, j in zip(a, b)]) if ks.size else np.empty(0)

    def any_between(self, cells: np.ndarray, lo: float, hi: float) -> np.ndarray:
        """Por celda de la máscara (en orden de np.flatnonzero): ¿hay algún punto con lo ≤ z ≤ hi?"""
        ks = np.flatnonzero(cells.ravel())
        out = np.zeros(ks.size, bool)
        for n, k in enumerate(ks):
            a, b = np.searchsorted(self.skey, k, "left"), np.searchsorted(self.skey, k, "right")
            zz = self.sz[a:b]
            out[n] = bool(((zz >= lo) & (zz <= hi)).any())
        return out


def _components(g: _Lattice, p: dict, max_width_m: float) -> list[dict]:
    """Componentes bajos: semillas (zmin > depth bajo la mediana 5 × 5) que crecen por celdas 8-conexas con zmin bajo
    R_anillo − depth, recalculando R_anillo, hasta estabilizarse. Cada uno se clasifica como 'fantasma', 'real' o
    'indeciso' con su anillo (ver gross_low)."""
    import warnings

    from scipy import ndimage
    Z = g.zmin
    st8 = np.ones((3, 3), bool)
    max_cells = max(1, int(np.ceil(max_width_m / p["cell_m"])))
    # Semillas: zmin > depth bajo la mediana del anillo cuadrado a distancia rs = medio ancho máximo + 1 celda. Así la
    # celda central de cualquier componente decidible (ancho ≤ max_width) tiene su anillo fuera del componente: una
    # quebrada o una capa más anchas que la mitad de una ventana pequeña también siembran.
    rs = max_cells // 2 + 1
    pad = np.pad(Z, rs, constant_values=np.nan)
    hh_, ww_ = Z.shape
    ring_vals = [pad[rs + dy:rs + dy + hh_, rs + dx:rs + dx + ww_] for dy in range(-rs, rs + 1)
                 for dx in range(-rs, rs + 1) if max(abs(dy), abs(dx)) == rs]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        med_ring = np.nanmedian(np.stack(ring_vals, axis=-1), axis=-1)
    with np.errstate(invalid="ignore"):
        seeds = Z < med_ring - p["depth_m"]
    done = np.zeros_like(seeds)
    comps = []
    lab, n_lab = ndimage.label(seeds, st8)
    for sl_lab in range(1, n_lab + 1):
        comp = lab == sl_lab
        if (comp & done).any():
            continue
        status = None
        for _ in range(4 * max_cells + 8):
            ring = ndimage.binary_dilation(comp, st8, iterations=p["ring"]) & ~comp
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                R = float(np.nanmedian(Z[ring])) if np.isfinite(Z[ring]).any() else np.nan
            if not np.isfinite(R):
                status = "indeciso"
                break
            with np.errstate(invalid="ignore"):
                grow = ndimage.binary_dilation(comp, st8) & ~comp & (Z < R - p["depth_m"])
            if not grow.any():
                break
            comp |= grow
            rows, cols = np.flatnonzero(comp.any(axis=1)), np.flatnonzero(comp.any(axis=0))
            if rows[-1] - rows[0] + 1 > max_cells or cols[-1] - cols[0] + 1 > max_cells:
                status = "indeciso"           # más ancho que el buffer: no se decide (H38)
                break
        done |= comp
        rows, cols = np.flatnonzero(comp.any(axis=1)), np.flatnonzero(comp.any(axis=0))
        edge = rows[0] == 0 or cols[0] == 0 or rows[-1] == g.h - 1 or cols[-1] == g.w - 1
        ring = ndimage.binary_dilation(comp, st8, iterations=p["ring"]) & ~comp
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            R = float(np.nanmedian(Z[ring])) if np.isfinite(Z[ring]).any() else np.nan
            level = float(np.nanmedian(Z[comp]))
        if np.isfinite(R) and R - level < p["depth_m"]:
            continue                          # con su anillo final no está > depth por debajo: no es un componente
        perim = ndimage.binary_dilation(comp, st8) & ~comp            # perímetro: anillo de 1 celda
        avail = perim & np.isfinite(Z)
        c = {"cells": comp, "R": R, "level": level, "edge": bool(edge), "status": status}
        if status is None and (edge or avail.sum() < p["perimeter_frac"] * perim.sum()):
            status = "indeciso"               # toca el borde o < 50 % del perímetro disponible
        if np.isfinite(R):
            # margen de la banda intermedia: band_m, o la cuarta parte del desnivel si es menor (con un desnivel de
            # 20 m y band_m = 10 la banda tendría ancho cero: una mina con bancos de 10 m parecería sin paredes)
            m_ = min(p["band_m"], (R - level) / 4)
            lo, hi = level + m_, R - m_
            # paredes / taludes: puntos a alturas intermedias en la vecindad 3 × 3 de cada celda del perímetro
            zone = ndimage.binary_dilation(perim, st8)
            inter = np.zeros(Z.size, bool)
            if hi > lo:
                inter[np.flatnonzero(zone.ravel())] = g.any_between(zone, lo, hi)
            near = ndimage.maximum_filter(inter.reshape(Z.shape), size=3) & avail
            frac = float(near.sum()) / max(int(avail.sum()), 1)
            c["walls_frac"] = round(frac, 3)
            if status is None:
                status = "real" if frac >= p["perimeter_frac"] else "fantasma"
            elif near.sum() >= p["perimeter_frac"] * perim.sum():
                # indeciso (borde, ancho) pero con paredes en ≥ 50 % del perímetro COMPLETO: depresión real; no se
                # marca nada y no hace falta W2
                status = "real"
        # «dos superficies en la misma celda»: puntos a la altura del anillo SOBRE el fondo, con hueco vertical entre
        # ambos (puente, cueva, viaducto); una celda de pared tiene puntos intermedios y no cuenta
        if np.isfinite(R):
            m_ = min(p["band_m"], (R - level) / 4)
            two = g.any_between(comp, R - m_, np.inf) & ~g.any_between(comp, level + m_, R - m_)
            c["two_surfaces"] = int(two.sum())
            tw = np.zeros(Z.size, bool)
            tw[np.flatnonzero(comp.ravel())[two]] = True
            c["two_cells"] = tw.reshape(Z.shape)
        c["status"] = status
        comps.append(c)
    return comps


def _lattice_of(arr: np.ndarray, mask: np.ndarray, p: dict) -> _Lattice | None:
    if mask.sum() == 0:
        return None
    return _Lattice(arr["X"][mask], arr["Y"][mask], arr["Z"][mask], p["cell_m"])


def gross_low(arr: np.ndarray, p: dict | None = None, max_width_m: float | None = None) -> dict[str, Any]:
    """H42-c: marca como ruido bajo (7) los puntos de los componentes FANTASMA: celdas 8-conexas con zmin > depth bajo
    su anillo exterior, cuyo perímetro muestra hueco vertical (sin puntos a alturas intermedias) en > 50 %. Se marcan
    los puntos del componente a más de depth bajo R_anillo. Una depresión real (quebrada, pozo, mina) tiene paredes o
    taludes con puntos intermedios: no se marca. Los indecisos (toca el borde, < 50 % del perímetro disponible, más
    ancho que max_width_m) no se marcan: quedan para W2. Va después de la estadística y ELM."""
    p = p or GROSS_LOW
    max_width_m = p["max_width_m"] if max_width_m is None else max_width_m
    c = arr["Classification"]
    nn = np.flatnonzero((c != 7) & (c != 18))
    info = {"marked": 0, "components": {"fantasma": 0, "real": 0, "indeciso": 0}, "max_width_m": max_width_m}
    if nn.size < 3:
        return info
    g = _lattice_of(arr, (c != 7) & (c != 18), p)
    comps = _components(g, p, max_width_m)
    ghost_cells = np.zeros(g.h * g.w, bool)
    marked = np.zeros(nn.size, bool)
    for k in comps:
        info["components"][k["status"]] += 1
        if k["status"] == "fantasma":
            in_c = k["cells"].ravel()[g.key]
            marked |= in_c & (arr["Z"][nn] < k["R"] - p["depth_m"])
            ghost_cells |= k["cells"].ravel()
    if marked.any():
        new = c.copy()
        new[nn[marked]] = 7
        arr["Classification"] = new
        mx, my = arr["X"][nn[marked]], arr["Y"][nn[marked]]
        info["bbox"] = [round(float(v), 2) for v in (mx.min(), my.min(), mx.max(), my.max())]
        info["_xy"] = np.c_[mx, my]          # W3: posiciones para la capa ruido_bajo_marcado (no va al JSON)
    info["marked"] = int(marked.sum())
    info["pct"] = round(100 * float(marked.sum()) / nn.size, 4)
    return info


def low_review_prepare(arr: np.ndarray, p: dict | None = None, max_width_m: float | None = None) -> dict | None:
    """W2 y «dos superficies» (H42-c), tras clasificar, con la nube clasificada (en F3d, la tesela con su buffer, antes
    de liberarla): componentes recalculados con los puntos que no son ruido. W2: suelo (2) a más de depth bajo R_anillo
    en componentes indecisos o no resueltos. Dos superficies: componentes reales con puntos a la altura del anillo."""
    p = p or GROSS_LOW
    max_width_m = p["max_width_m"] if max_width_m is None else max_width_m
    c = arr["Classification"]
    nn = (c != 7) & (c != 18)
    if nn.sum() < 3:
        return None
    g = _lattice_of(arr, nn, p)
    comps = _components(g, p, max_width_m)
    x, y, z = arr["X"][nn], arr["Y"][nn], arr["Z"][nn]
    ground = c[nn] == 2
    low = np.zeros(nn.sum(), bool)
    two_xy, deep = [], []
    for k in comps:
        if k["status"] in ("indeciso", "fantasma"):
            low |= k["cells"].ravel()[g.key] & ground & (z < k["R"] - p["depth_m"])
        if k["status"] == "real" and k.get("two_surfaces"):
            tc = k["two_cells"].ravel()[g.key]
            two_xy.append(np.c_[x[tc], y[tc]])
        if k["status"] == "real" and np.isfinite(k["R"]):
            # depresión real de más de depth (solo salida): esquina SO de sus celdas, profundidad y paredes
            ys, xs = np.nonzero(k["cells"])
            deep.append({"corners": np.c_[g.x0 + xs * g.cell, g.y0 + ys * g.cell], "cell": g.cell,
                         "depth_m": round(float(k["R"] - k["level"]), 1), "walls_frac": k.get("walls_frac")})
    return {"low_x": x[low].copy(), "low_y": y[low].copy(),
            "two_xy": np.concatenate(two_xy) if two_xy else np.empty((0, 2)), "deep": deep,
            "components": {s_: sum(k["status"] == s_ for k in comps) for s_ in ("fantasma", "real", "indeciso")}}


def _cells_of(xy_x, xy_y, transform, hh, ww) -> np.ndarray:
    m = np.zeros((hh, ww), bool)
    col = np.floor((xy_x - transform.c) / transform.a).astype(np.int64)
    row = np.floor((xy_y - transform.f) / transform.e).astype(np.int64)
    ok = (col >= 0) & (col < ww) & (row >= 0) & (row < hh)
    m[row[ok], col[ok]] = True
    return m


def low_review_apply(prep: dict | None, z_dtm: np.ndarray, transform, nodata: float):
    """Sobre una ventana del MDT: (máscara W2, máscara de dos superficies, conteos). En los conteos, '_deep_mask' (celdas
    de las depresiones reales de más de depth, solo salida) y 'deep_depressions' (profundidad y paredes de cada una que
    toca la ventana); quien llama retira '_deep_mask'."""
    hh, ww = z_dtm.shape
    info = {"ground_points_below_ring": 0, "two_surfaces_cells": 0, "deep_depressions": [],
            "_deep_mask": np.zeros((hh, ww), bool)}
    if prep is None:
        return np.zeros((hh, ww), bool), np.zeros((hh, ww), bool), info
    w2 = _cells_of(prep["low_x"], prep["low_y"], transform, hh, ww)
    two = _cells_of(prep["two_xy"][:, 0], prep["two_xy"][:, 1], transform, hh, ww)
    info["ground_points_below_ring"] = int(len(prep["low_x"]))
    info["two_surfaces_cells"] = int(two.sum())
    for d in prep.get("deep", []):
        m = np.zeros((hh, ww), bool)
        for x0, y0 in d["corners"]:      # celdas del MDT cuyo centro cae en la celda de 5 m
            c0 = int(np.ceil((x0 - transform.c) / transform.a - 0.5)); c1 = int(np.ceil((x0 + d["cell"] - transform.c) / transform.a - 0.5))
            r0 = int(np.ceil((y0 + d["cell"] - transform.f) / transform.e - 0.5)); r1 = int(np.ceil((y0 - transform.f) / transform.e - 0.5))
            m[max(r0, 0):max(min(r1, hh), 0), max(c0, 0):max(min(c1, ww), 0)] = True
        if m.any():
            info["_deep_mask"] |= m
            info["deep_depressions"].append({"depth_m": d["depth_m"], "walls_frac": d["walls_frac"], "cells": int(m.sum())})
    return w2, two, info


def low_review(arr: np.ndarray, z_dtm: np.ndarray, transform, nodata: float, p: dict | None = None,
               max_width_m: float | None = None):
    """W2 y dos superficies sobre el MDT entero (flujo sin teselar)."""
    return low_review_apply(low_review_prepare(arr, p, max_width_m), z_dtm, transform, nodata)
