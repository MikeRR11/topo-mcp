"""H59 paso 1: líneas de quiebre del usuario (bordes de vía, cunetas, crestas, pies de talud) impuestas en el MDT TIN.

Método (DT, criterios_H59_lineas_quiebre.md):
1. Cada línea se densifica con paso s (por defecto 0,5 × celda), con Z interpolada linealmente entre los vértices
   del usuario. Cada tramo del usuario se parte en ⌈L/s⌉ partes iguales.
2. Se quitan los puntos de suelo a distancia < c de la línea (el pasillo; por defecto c = s).
3. Los puntos de la línea entran como datos en el mismo filters.delaunay de PDAL que el suelo.
Entre dos puntos consecutivos de la línea (a ≤ s), el círculo de diámetro el tramo tiene radio ≤ s/2 < c: no contiene
puntos de suelo, y así cada tramo es arista de Gabriel y por tanto del Delaunay; no hace falta triangulación
restringida.

Enmienda de la DT (antes de cualquier resultado): el argumento de Gabriel exige pasos iguales a los dos lados de cada
vértice (si no, el vecino cae dentro del círculo diametral cuando ℓ₂ < ℓ₁·cos θ).
(a) Cruces: dos líneas que se cruzan comparten el punto de cruce como vértice (Z = media de las dos; se exige
    |ΔZ| ≤ 1 cm). Líneas cercanas (dos tramos que no comparten vértice a d < s en planta): su paso baja a ≤ d/2; con
    d < 1 cm y ΔZ > 1 cm (una cara vertical) es un error.
(b′) Capas concéntricas: desde cada vértice, todos sus tramos llevan puntos a las mismas distancias k·h hasta
    R(θ) = s / (2·sin(θ/2)), con θ el ángulo más cerrado del vértice; después, partes iguales. Con distancias iguales,
    (A − B)·(A′ − B) = h²·[k² − (2j+1)·k·cos θ + j(j+1)] ≥ h²·(k − j)(k − j − 1) ≥ 0: ningún punto cae dentro.
(d) Ángulo mínimo de 5° entre dos tramos de un mismo vértice; por debajo, error.
(c) Comprobación de Gabriel (criterio duro): ningún punto dentro del círculo diametral de un tramo densificado.
(e) Esa comprobación se hace siempre, en exacto, sobre los puntos que entran a la triangulación; con alguna violación,
    error con su ubicación (gabriel_error). Así toda entrada aceptada deja cada tramo como arista de Gabriel.
Lo que cae fuera del MDT se recorta.

Salvaguarda del datum vertical: residuo línea − TIN de la nube sin líneas en cada vértice del usuario; con la mediana
de |residuo| > 0,25 m se detiene (salvo allow_breakline_offset=True).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from osgeo import ogr, osr
from scipy.spatial import Delaunay, cKDTree
from shapely.geometry import LineString, box
from shapely.ops import nearest_points
from shapely.strtree import STRtree

from .workspace import ToolError

CROSS_DZ_M = 0.01          # cruce aceptado con |ΔZ| ≤ 1 cm
VERTICAL_D_M = 0.01        # dos tramos a < 1 cm en planta con ΔZ > 1 cm: cara vertical
MIN_GAP_M = 0.001          # a < 1 mm sin cruzarse: deben compartir vértice
DATUM_MEDIAN_M = 0.25      # salvaguarda del datum vertical (mediana de |residuo|)
DISCREPANCY_M = 0.30       # vértices a la capa quiebres_discrepancia
SNAP_M = 1e-6              # dos vértices a menos de esto en planta son el mismo
MIN_ANGLE_DEG = 5.0        # (d) ángulo mínimo entre dos tramos de un mismo vértice
MAX_POINTS = 20_000_000    # tope de puntos densificados (un CRS equivocado o un vértice lejano)


@dataclass
class Lines:
    """Líneas del usuario ya validadas: vértices (n, 3) por línea, con los cruces como vértices comunes."""
    verts: list[np.ndarray]
    labels: list[str]
    warnings: list[str] = field(default_factory=list)
    crossings: list[dict] = field(default_factory=list)
    ignored: int = 0
    total_length: float | None = None     # longitud de las líneas leídas, antes de recortarlas
    kept_length: float | None = None      # de ella, la que cae dentro del MDT


@dataclass
class Prepared:
    pts: np.ndarray            # (m, 3) puntos densificados dentro del MDT
    segs: np.ndarray           # (k, 2) índices de tramos densificados consecutivos
    user_vertices: np.ndarray  # (u, 3) vértices del usuario dentro del MDT (con los cruces)
    user_vertex_line: np.ndarray
    info: dict[str, Any]


# ------------------------------------------------------------------------------------------------- lectura

def _horizontal(crs):
    return crs.sub_crs_list[0] if crs.is_compound else crs


def _same_horizontal(srs: osr.SpatialReference, dtm_crs) -> bool:
    from pyproj import CRS
    a = _horizontal(CRS.from_wkt(srs.ExportToWkt()))
    return a.equals(_horizontal(CRS.from_user_input(dtm_crs)), ignore_axis_order=True)


def _line_parts(g: ogr.Geometry) -> list[ogr.Geometry] | None:
    t = ogr.GT_Flatten(g.GetGeometryType())
    if t == ogr.wkbLineString:
        return [g]
    if t == ogr.wkbMultiLineString:
        return [g.GetGeometryRef(i) for i in range(g.GetGeometryCount())]
    return None


def clip_margin(spacing: float, clearance: float) -> float:
    """Margen alrededor del MDT al recortar las líneas antes de densificar: el pasillo, el mayor R(θ) admisible
    (θ ≥ 5°) y un paso. Lo que queda más lejos no puede cambiar ni la densificación ni el TIN dentro del MDT."""
    return clearance + spacing / (2 * math.sin(math.radians(MIN_ANGLE_DEG) / 2)) + spacing


def _clip_polyline(v: np.ndarray, xmin: float, ymin: float, xmax: float, ymax: float) -> list[np.ndarray]:
    """Recorte de Liang–Barsky tramo a tramo, con la cota lineal. Un tramo que queda entero dentro conserva sus
    vértices exactos; uno que sale se corta en el borde. Devuelve los trozos (≥ 2 vértices distintos)."""
    pieces: list[list[np.ndarray]] = []
    cur: list[np.ndarray] = []
    for k in range(len(v) - 1):
        a, b = v[k], v[k + 1]
        d = b - a
        t0, t1, ok = 0.0, 1.0, True
        for p, q in ((-d[0], a[0] - xmin), (d[0], xmax - a[0]), (-d[1], a[1] - ymin), (d[1], ymax - a[1])):
            if p == 0:
                if q < 0:
                    ok = False
                    break
            else:
                r = q / p
                if p < 0:
                    t0 = max(t0, r)
                else:
                    t1 = min(t1, r)
        if not ok or t0 > t1:
            if cur:
                pieces.append(cur)
                cur = []
            continue
        pa = a if t0 == 0.0 else a + t0 * d
        pb = b if t1 == 1.0 else a + t1 * d
        if cur and np.array_equal(cur[-1], pa):
            cur.append(pb)
        else:
            if cur:
                pieces.append(cur)
            cur = [pa, pb]
        if t1 < 1.0:
            pieces.append(cur)
            cur = []
    if cur:
        pieces.append(cur)
    out = []
    for pc in pieces:
        arr = np.array(pc, dtype=np.float64)
        keep = np.r_[True, np.hypot(np.diff(arr[:, 0]), np.diff(arr[:, 1])) > SNAP_M]
        arr = arr[keep]
        if len(arr) >= 2:
            out.append(arr)
    return out


def _clip_lines(lines: Lines, extent: tuple[float, float, float, float], margin: float) -> None:
    """Recorta las líneas al MDT ampliado con el margen ANTES de comprobar cruces, cercanía y ángulos y antes de
    densificar: el coste deja de depender de lo que cae fuera. Guarda la longitud total y la que cae en el MDT."""
    minx, miny, maxx, maxy = extent
    rect = box(minx, miny, maxx, maxy)
    lines.total_length = float(sum(LineString(v[:, :2]).length for v in lines.verts))
    lines.kept_length = float(sum(LineString(v[:, :2]).intersection(rect).length for v in lines.verts))
    verts, labels = [], []
    for v, lab in zip(lines.verts, lines.labels):
        ps = _clip_polyline(v, minx - margin, miny - margin, maxx + margin, maxy + margin)
        for i, pc in enumerate(ps):
            verts.append(pc)
            labels.append(lab if len(ps) == 1 else f"{lab}[{i}]")
    lines.verts, lines.labels = verts, labels


def load(path: str | Path, dtm_crs, extent: tuple[float, float, float, float] | None = None,
         margin: float = 0.0) -> Lines:
    """Lee las líneas (OGR: DXF, GPKG, SHP, GeoJSON…). Exige Z y el CRS horizontal del MDT. Con extent, las recorta
    al MDT ampliado con margin antes de las demás comprobaciones (ver _clip_lines)."""
    p = Path(path)
    if not p.exists():
        raise ToolError(f"No existe el archivo de líneas de quiebre: {p}")
    ds = ogr.Open(str(p))
    if ds is None:
        raise ToolError(f"No puedo abrir las líneas de quiebre con OGR: {p}")
    out = Lines([], [])
    for li in range(ds.GetLayerCount()):
        lyr = ds.GetLayerByIndex(li)
        srs = lyr.GetSpatialRef()
        if srs is None:
            out.warnings.append(f"{p.name} (capa {lyr.GetName()}) no declara CRS: se asume el del MDT.")
        elif dtm_crs is not None and not _same_horizontal(srs, dtm_crs):
            raise ToolError(f"Las líneas de quiebre ({p.name}, capa {lyr.GetName()}) están en «{srs.GetName()}» y el MDT "
                            "en otro CRS. Reproyéctalas al CRS del MDT antes de usarlas.")
        lyr.ResetReading()
        for f in lyr:
            g = f.GetGeometryRef()
            if g is None:
                continue
            label = f"{p.name}:{lyr.GetName()}#{f.GetFID()}"
            parts = _line_parts(g)
            if parts is None:
                out.ignored += 1
                continue
            if not g.Is3D():
                x, y = g.GetPoint_2D(0) if g.GetPointCount() else (g.GetGeometryRef(0).GetPoint_2D(0))
                raise ToolError(f"La línea de quiebre {label} (cerca de {x:.2f}, {y:.2f}) no tiene Z. Una línea de "
                                "quiebre necesita la cota de cada vértice (levantamiento 3D).")
            for k, part in enumerate(parts):
                v = np.array(part.GetPoints(), dtype=np.float64).reshape(-1, 3)
                lab = label if len(parts) == 1 else f"{label}.{k}"
                if len(v):
                    keep = np.r_[True, np.hypot(np.diff(v[:, 0]), np.diff(v[:, 1])) > SNAP_M]
                    dz = np.r_[0.0, np.abs(np.diff(v[:, 2]))]
                    bad = ~keep & (dz > CROSS_DZ_M)
                    if bad.any():
                        i = int(np.flatnonzero(bad)[0])
                        raise ToolError(f"La línea de quiebre {lab} tiene dos vértices seguidos en el mismo punto "
                                        f"({v[i, 0]:.2f}, {v[i, 1]:.2f}) con cotas distintas ({dz[i]:.3f} m): es una "
                                        "cara vertical, que un MDT no representa.")
                    v = v[keep]
                if len(v) < 2:
                    xy = f" (en {v[0, 0]:.2f}, {v[0, 1]:.2f})" if len(v) else ""
                    raise ToolError(f"La línea de quiebre {lab}{xy} tiene menos de 2 vértices distintos.")
                out.verts.append(v)
                out.labels.append(lab)
    if out.ignored:
        out.warnings.append(f"Se ignoraron {out.ignored} entidades de {p.name} que no son líneas.")
    if not out.verts:
        raise ToolError(f"{p.name} no tiene ninguna línea.")
    if extent is not None:
        _clip_lines(out, extent, margin)
        if not out.verts:
            raise ToolError(f"Ninguna línea de quiebre de {p.name} cae dentro del MDT.")
    _check_self_intersections(out)
    _split_crossings(out)
    return out


def _z_at(v: np.ndarray, x: float, y: float) -> float:
    """Cota de la línea v en el punto (x, y), que está sobre ella (tramo más cercano)."""
    a, b = v[:-1, :2], v[1:, :2]
    ab = b - a
    L2 = (ab ** 2).sum(1)
    t = np.clip(((np.array([x, y]) - a) * ab).sum(1) / np.where(L2 > 0, L2, 1), 0, 1)
    d = np.hypot(*(a + t[:, None] * ab - np.array([x, y])).T)
    k = int(np.argmin(d))
    return float(v[k, 2] + t[k] * (v[k + 1, 2] - v[k, 2]))


def _check_self_intersections(lines: Lines) -> None:
    for v, lab in zip(lines.verts, lines.labels):
        ls = LineString(v[:, :2])
        if ls.is_simple:
            continue
        segs = [LineString(v[k:k + 2, :2]) for k in range(len(v) - 1)]
        closed = np.hypot(*(v[0, :2] - v[-1, :2])) <= SNAP_M
        tree = STRtree(segs)
        for i, s in enumerate(segs):
            for j in tree.query(s, predicate="intersects"):
                j = int(j)
                if j <= i + 1 or (closed and i == 0 and j == len(segs) - 1):
                    continue
                q = s.intersection(segs[j])
                c = q.representative_point()
                raise ToolError(f"La línea de quiebre {lab} se corta a sí misma cerca de ({c.x:.2f}, {c.y:.2f}). "
                                "Pártela en dos líneas o corrígela.")
        raise ToolError(f"La línea de quiebre {lab} se corta a sí misma. Pártela en dos líneas o corrígela.")


def _insert_vertex(v: np.ndarray, x: float, y: float, z: float) -> np.ndarray:
    d = np.hypot(v[:, 0] - x, v[:, 1] - y)
    k = int(np.argmin(d))
    if d[k] <= SNAP_M:
        v = v.copy()
        v[k] = (v[k, 0], v[k, 1], z)
        return v
    a, b = v[:-1, :2], v[1:, :2]
    ab = b - a
    L2 = (ab ** 2).sum(1)
    t = np.clip(((np.array([x, y]) - a) * ab).sum(1) / np.where(L2 > 0, L2, 1), 0, 1)
    dd = np.hypot(*(a + t[:, None] * ab - np.array([x, y])).T)
    s = int(np.argmin(dd))
    return np.insert(v, s + 1, [x, y, z], axis=0)


def _split_crossings(lines: Lines) -> None:
    """Cruces y contactos entre líneas: |ΔZ| ≤ 1 cm o error; el punto pasa a ser vértice común (Z = media)."""
    geoms = [LineString(v[:, :2]) for v in lines.verts]
    tree = STRtree(geoms)
    found: list[tuple[int, int, float, float]] = []
    for i, gi in enumerate(geoms):
        for j in tree.query(gi, predicate="intersects"):
            j = int(j)
            if j <= i:
                continue
            q = gi.intersection(geoms[j])
            pts = []
            for part in getattr(q, "geoms", [q]):
                if part.geom_type == "Point":
                    pts.append((part.x, part.y))
                elif not part.is_empty:
                    c = part.representative_point()
                    raise ToolError(f"Las líneas de quiebre {lines.labels[i]} y {lines.labels[j]} se superponen cerca "
                                    f"de ({c.x:.2f}, {c.y:.2f}). Une los tramos comunes en una sola línea.")
            for x, y in pts:
                found.append((i, j, x, y))
    for i, j, x, y in found:
        zi, zj = _z_at(lines.verts[i], x, y), _z_at(lines.verts[j], x, y)
        if abs(zi - zj) > CROSS_DZ_M:
            raise ToolError(f"Las líneas de quiebre {lines.labels[i]} y {lines.labels[j]} se cruzan en ({x:.2f}, {y:.2f}) "
                            f"con cotas distintas: {zi:.3f} y {zj:.3f} m (|ΔZ| = {abs(zi - zj):.3f} m > {CROSS_DZ_M} m). "
                            "En un cruce las dos líneas deben tener la misma cota.")
        zm = 0.5 * (zi + zj)
        lines.verts[i] = _insert_vertex(lines.verts[i], x, y, zm)
        lines.verts[j] = _insert_vertex(lines.verts[j], x, y, zm)
        lines.crossings.append({"lines": [lines.labels[i], lines.labels[j]], "x": round(x, 3), "y": round(y, 3),
                                "dz_m": round(abs(zi - zj), 4)})


# ------------------------------------------------------------------------------------------------- densificación

def prepare(lines: Lines, extent: tuple[float, float, float, float], spacing: float, clearance: float) -> Prepared:
    """Densifica (paso s, ≤ d/2 en tramos cercanos) y recorta al MDT (extent = minx, miny, maxx, maxy)."""
    segs_user = []   # (línea, k, geometría 2D)
    for li, v in enumerate(lines.verts):
        for k in range(len(v) - 1):
            segs_user.append((li, k, LineString(v[k:k + 2, :2])))
    geoms = [s[2] for s in segs_user]
    step = np.full(len(segs_user), float(spacing))
    tree = STRtree(geoms)
    close = []
    for a, (la, ka, ga) in enumerate(segs_user):
        for b in tree.query(ga, predicate="dwithin", distance=spacing):
            b = int(b)
            if b <= a:
                continue
            lb, kb, gb = segs_user[b]
            if la == lb and abs(ka - kb) <= 1:
                continue
            va = lines.verts[la][ka:ka + 2, :2]
            vb = lines.verts[lb][kb:kb + 2, :2]
            dmin = min(np.hypot(*(p - q)) for p in va for q in vb)
            if dmin <= SNAP_M:
                continue          # comparten vértice (cruce, contacto o vértice de cierre)
            d = ga.distance(gb)
            if d >= spacing:
                continue
            pa, pb = nearest_points(ga, gb)
            za = _z_at(lines.verts[la][ka:ka + 2], pa.x, pa.y)
            zb = _z_at(lines.verts[lb][kb:kb + 2], pb.x, pb.y)
            if d < VERTICAL_D_M and abs(za - zb) > CROSS_DZ_M:
                raise ToolError(f"Las líneas de quiebre {lines.labels[la]} y {lines.labels[lb]} están a {d * 100:.1f} cm en "
                                f"planta cerca de ({pa.x:.2f}, {pa.y:.2f}) con {abs(za - zb):.3f} m de diferencia de cota: es "
                                "una cara vertical (p. ej., un bordillo dibujado a plomo), que un MDT 2,5D no representa. "
                                "Separa las dos líneas al menos 2 cm en planta.")
            if d < MIN_GAP_M:
                raise ToolError(f"Las líneas de quiebre {lines.labels[la]} y {lines.labels[lb]} casi se tocan ({d * 1000:.2f} mm) "
                                f"cerca de ({pa.x:.2f}, {pa.y:.2f}) sin compartir un vértice. Únelas en un vértice común o "
                                "sepáralas.")
            step[a] = min(step[a], d / 2)
            step[b] = min(step[b], d / 2)
            close.append(d)
    # Densificación con capas concéntricas (enmienda (b′) de la DT). En cada vértice V (del usuario o de un cruce)
    # con dos o más tramos, θ es el ángulo más cerrado entre ellos y R(θ) = s / (2·sin(θ/2)) la distancia a partir de
    # la cual dos tramos de V distan ≥ s. Todos los tramos que salen de V llevan puntos a las mismas distancias k·h_V
    # (h_V = mínimo de los pasos adyacentes) hasta R(θ); desde ahí, partes iguales ≤ el paso del tramo. Un tramo cuyas
    # capas de los dos extremos se solapan va entero a paso h, y sus dos vértices toman el menor de sus h (punto fijo:
    # gana el menor en toda la cadena de tramos cortos); se reparte desde el vértice de ángulo más cerrado.
    # (d) Con θ < 5° en un vértice, error: cerca de θ = 0 la triangulación en coma flotante no es fiable.
    def vkey(x: float, y: float) -> tuple[int, int]:
        return (int(round(x / SNAP_M)), int(round(y / SNAP_M)))

    nseg = len(segs_user)
    lens = np.array([float(np.hypot(*(lines.verts[li][k + 1, :2] - lines.verts[li][k, :2]))) for li, k, _ in segs_user])
    eq = lens / np.maximum(1, np.ceil(lens / step - 1e-9))          # paso de las partes iguales de cada tramo
    ends: list[tuple[tuple[int, int], tuple[int, int]]] = []
    dirs: dict[tuple[int, int], list[tuple[np.ndarray, int]]] = {}
    for si, (li, k, _) in enumerate(segs_user):
        a, b = lines.verts[li][k], lines.verts[li][k + 1]
        ka, kb = vkey(a[0], a[1]), vkey(b[0], b[1])
        ends.append((ka, kb))
        u = (b[:2] - a[:2]) / lens[si]
        dirs.setdefault(ka, []).append((u, si))
        dirs.setdefault(kb, []).append((-u, si))
    hv: dict[tuple[int, int], float] = {}
    rv: dict[tuple[int, int], float] = {}
    angles = []
    for kk, ds_ in dirs.items():
        hv[kk] = min(eq[si] for _, si in ds_)
        if len(ds_) < 2:
            rv[kk] = 0.0
            continue
        th = math.pi
        for i in range(len(ds_)):
            for j in range(i + 1, len(ds_)):
                c_ = float(np.clip(np.dot(ds_[i][0], ds_[j][0]), -1.0, 1.0))
                th = min(th, math.acos(c_))
        angles.append(th)
        if th < math.radians(MIN_ANGLE_DEG) - 1e-9:
            x_, y_ = kk[0] * SNAP_M, kk[1] * SNAP_M
            raise ToolError(f"Ángulo de {math.degrees(th):.1f}° entre dos tramos de líneas de quiebre en ({x_:.2f}, {y_:.2f}): "
                            f"por debajo de {MIN_ANGLE_DEG:g}° el MDT no puede garantizar que la línea quede como arista del "
                            "TIN. Ábrelo o separa las líneas.")
        rv[kk] = spacing / (2 * math.sin(th / 2))

    def shells(si: int) -> tuple[int, int]:
        ka, kb = ends[si]
        na = max(1, math.floor(rv[ka] / hv[ka] + 1e-9)) if rv[ka] > 0 else 0
        nb = max(1, math.floor(rv[kb] / hv[kb] + 1e-9)) if rv[kb] > 0 else 0
        return na, nb

    def is_short(si: int) -> bool:
        ka, kb = ends[si]
        na, nb = shells(si)
        return na * hv[ka] + nb * hv[kb] >= lens[si] - 1e-9

    changed = True
    while changed:                      # punto fijo: en los tramos cortos, sus dos vértices toman el menor h
        changed = False
        for si in range(nseg):
            if is_short(si):
                ka, kb = ends[si]
                m = min(hv[ka], hv[kb])
                if hv[ka] > m or hv[kb] > m:
                    hv[ka] = hv[kb] = m
                    changed = True
    est = float(sum(math.ceil(lens[i] / min(step[i], hv[ends[i][0]], hv[ends[i][1]])) for i in range(nseg))) + len(lines.verts)
    if est > MAX_POINTS:
        raise ToolError(f"Las líneas de quiebre darían ~{est / 1e6:.0f} millones de puntos densificados (tope: "
                        f"{MAX_POINTS / 1e6:.0f} millones). Revisa el CRS de las líneas o recorta el archivo a la zona del "
                        "MDT.")
    key: dict[tuple[int, int], int] = {}
    pts: list[tuple[float, float, float]] = []

    def idx(x: float, y: float, z: float) -> int:
        kk = vkey(x, y)
        if kk not in key:
            key[kk] = len(pts)
            pts.append((x, y, z))
        return key[kk]

    segs: list[tuple[int, int]] = []
    n_short = 0
    s = 0
    for li, v in enumerate(lines.verts):
        prev = idx(*v[0])
        for k in range(len(v) - 1):
            a, b = v[k], v[k + 1]
            L = lens[s]
            ka, kb = ends[s]
            if is_short(s):
                n_short += 1
                h = min(hv[ka], hv[kb])
                n = math.floor(L / h + 1e-9)
                if rv[ka] >= rv[kb]:                # desde el vértice de ángulo más cerrado
                    ds_ = [j * h for j in range(1, n + 1) if j * h < L - 1e-9]
                else:
                    ds_ = sorted(L - j * h for j in range(1, n + 1) if j * h < L - 1e-9)
            else:
                na, nb = shells(s)
                ra, rb = na * hv[ka], nb * hv[kb]
                ds_ = [j * hv[ka] for j in range(1, na + 1)]
                M = L - ra - rb
                n = max(1, math.ceil(M / step[s] - 1e-9))
                ds_ += [ra + M * j / n for j in range(1, n)]
                ds_ += sorted(L - j * hv[kb] for j in range(0, nb + 1))
                ds_ = [d_ for d_ in ds_ if d_ < L - 1e-9]
            for d_ in ds_ + [L]:
                cur = idx(*b) if d_ >= L - 1e-9 else idx(*(a + (b - a) * (d_ / L)))
                if cur != prev:
                    segs.append((prev, cur))
                prev = cur
            s += 1
    P = np.array(pts, dtype=np.float64)
    S = np.array(segs, dtype=np.int64).reshape(-1, 2)
    # Recorte al MDT: solo los tramos con los dos extremos dentro.
    minx, miny, maxx, maxy = extent
    inside = (P[:, 0] >= minx) & (P[:, 0] <= maxx) & (P[:, 1] >= miny) & (P[:, 1] <= maxy)
    S = S[inside[S[:, 0]] & inside[S[:, 1]]]
    used = np.unique(S)
    remap = np.full(len(P), -1, np.int64)
    remap[used] = np.arange(len(used))
    P, S = P[used], remap[S]
    rect = box(minx, miny, maxx, maxy)
    total = lines.total_length if lines.total_length is not None else sum(LineString(v[:, :2]).length for v in lines.verts)
    kept = (lines.kept_length if lines.kept_length is not None
            else sum(LineString(v[:, :2]).intersection(rect).length for v in lines.verts))
    uv = np.concatenate(lines.verts)
    uvl = np.concatenate([np.full(len(v), i) for i, v in enumerate(lines.verts)])
    uin = (uv[:, 0] >= minx) & (uv[:, 0] <= maxx) & (uv[:, 1] >= miny) & (uv[:, 1] <= maxy)
    seglen = np.hypot(*(P[S[:, 1], :2] - P[S[:, 0], :2]).T) if len(S) else np.zeros(0)
    info = {"lines": len(lines.verts), "user_vertices": int(sum(len(v) for v in lines.verts)),
            "densified_points": int(len(P)), "segments": int(len(S)), "spacing_m": spacing, "clearance_m": clearance,
            "length_m": round(total, 3), "clipped_length_m": round(total - kept, 3),
            "crossings": len(lines.crossings), "crossings_detail": lines.crossings[:20],
            "close_pairs": len(close), "close_min_distance_m": round(min(close), 4) if close else None,
            "min_vertex_angle_deg": round(math.degrees(min(angles)), 2) if angles else None,
            "short_segments_at_step_h": n_short,
            "min_step_m": round(float(seglen.min()), 4) if len(seglen) else None,
            "max_step_m": round(float(seglen.max()), 4) if len(seglen) else None,
            "ignored_entities": lines.ignored}
    if total - kept > 1e-6:
        lines.warnings.append(f"{info['clipped_length_m']} m de líneas de quiebre caen fuera del MDT y se recortan.")
    return Prepared(P, S, uv[uin], uvl[uin], info)


# ------------------------------------------------------------------------------------------------- pasillo y TIN

def _seg_dist(px, py, ax, ay, bx, by):
    abx, aby = bx - ax, by - ay
    L2 = abx * abx + aby * aby
    t = np.clip(((px - ax) * abx + (py - ay) * aby) / np.where(L2 > 0, L2, 1), 0, 1)
    return np.hypot(ax + t * abx - px, ay + t * aby - py)


def corridor(ground_xy: np.ndarray, prep: Prepared, clearance: float, tree: cKDTree | None = None,
             seg_mask: np.ndarray | None = None) -> dict[str, Any]:
    """Máscara de los puntos de suelo que se conservan (a ≥ c de toda línea) y comprobación de Gabriel (en los
    tramos de seg_mask, si se da: por teselas, los de su núcleo)."""
    n = len(ground_xy)
    keep = np.ones(n, bool)
    if len(prep.segs) == 0:
        return {"keep": keep, "removed": 0, "gabriel_violations": 0}
    tree = tree if tree is not None else cKDTree(ground_xy)
    P, S = prep.pts, prep.segs
    a, b = P[S[:, 0], :2], P[S[:, 1], :2]
    mid = 0.5 * (a + b)
    half = 0.5 * np.hypot(*(b - a).T)
    # Candidatos: un punto a < c de un tramo está a < c + ℓ/2 de su punto medio.
    lists = tree.query_ball_point(mid, clearance + half)
    ci = np.fromiter((i for lst in lists for i in lst), dtype=np.int64)
    si = np.repeat(np.arange(len(S)), [len(lst) for lst in lists])
    if len(ci):
        d = _seg_dist(ground_xy[ci, 0], ground_xy[ci, 1], a[si, 0], a[si, 1], b[si, 0], b[si, 1])
        keep[np.unique(ci[d < clearance])] = False
    # Gabriel: ningún punto (suelo conservado ni otro punto de la línea) dentro del círculo diametral de un tramo.
    viol = np.zeros(len(S), bool)
    check = np.ones(len(S), bool) if seg_mask is None else seg_mask
    lists_g = tree.query_ball_point(mid, half)
    for k, lst in enumerate(lists_g):
        if lst and check[k]:
            q = np.asarray(lst)
            q = q[keep[q]]
            if len(q) and (np.hypot(*(ground_xy[q] - mid[k]).T) < half[k] * (1 - 1e-12)).any():
                viol[k] = True
    tl = cKDTree(P[:, :2])
    for k, lst in enumerate(tl.query_ball_point(mid, half)):
        if not check[k]:
            continue
        for q in lst:
            if q != S[k, 0] and q != S[k, 1] and math.hypot(*(P[q, :2] - mid[k])) < half[k] * (1 - 1e-12):
                viol[k] = True
                break
    return {"keep": keep, "removed": int((~keep).sum()), "gabriel_violations": int(viol.sum()),
            "gabriel_violation_xy": [[round(float(x), 3), round(float(y), 3)] for x, y in mid[viol][:10]]}


def line_points(prep: Prepared) -> np.ndarray:
    """Puntos de la línea con el mismo tipo que ground.tin_points (sin perturbación: ya están en posición general
    respecto del suelo, que lleva la suya)."""
    out = np.zeros(len(prep.pts), dtype=[("X", "f8"), ("Y", "f8"), ("Z", "f8")])
    out["X"], out["Y"], out["Z"] = prep.pts[:, 0], prep.pts[:, 1], prep.pts[:, 2]
    return out


def _tin_at(tree: cKDTree, xyz: np.ndarray, q: np.ndarray) -> float:
    """Cota del TIN de Delaunay de xyz en q, con una triangulación local cuyo triángulo se comprueba global (su
    círculo circunscrito no contiene otro punto). NaN si q queda fuera del casco."""
    n = len(xyz)
    for k in (24, 64, 160, 400):
        kk = min(k, n)
        if kk < 3:
            return float("nan")
        _, ii = tree.query(q, k=kk)
        ii = np.atleast_1d(ii)
        loc = xyz[ii].copy()
        loc[:, :2] -= q            # coordenadas relativas a q: Qhull pierde precisión con coordenadas absolutas
        try:
            tri = Delaunay(loc[:, :2])
        except Exception:  # noqa: BLE001 - puntos degenerados en la vecindad: se amplía
            continue
        s = int(tri.find_simplex(np.zeros(2)))
        if s < 0:
            if kk == n:
                return float("nan")
            continue
        v = loc[tri.simplices[s]]
        (x1, y1), (x2, y2), (x3, y3) = v[:, :2]
        dd = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
        if dd == 0:
            continue
        ux = ((x1 ** 2 + y1 ** 2) * (y2 - y3) + (x2 ** 2 + y2 ** 2) * (y3 - y1) + (x3 ** 2 + y3 ** 2) * (y1 - y2)) / dd
        uy = ((x1 ** 2 + y1 ** 2) * (x3 - x2) + (x2 ** 2 + y2 ** 2) * (x1 - x3) + (x3 ** 2 + y3 ** 2) * (x2 - x1)) / dd
        r = math.hypot(x1 - ux, y1 - uy)
        inner = tree.query_ball_point([ux + q[0], uy + q[1]], r * (1 - 1e-9))
        if set(inner) <= set(ii[tri.simplices[s]].tolist()):
            T = tri.transform[s]
            l2 = T[:2].dot(-T[2])
            lam = np.r_[l2, 1 - l2.sum()]
            return float(lam.dot(v[:, 2]))
        if kk == n:
            break
    return float("nan")


def residuals(prep: Prepared, ground_tin: np.ndarray, tree: cKDTree | None = None,
              mask: np.ndarray | None = None) -> np.ndarray:
    """Residuo línea − TIN de la nube sin líneas en cada vértice del usuario dentro del MDT (NaN fuera del casco;
    con mask, solo en esos vértices y NaN en el resto)."""
    xyz = np.c_[ground_tin["X"], ground_tin["Y"], ground_tin["Z"]]
    out = np.full(len(prep.user_vertices), np.nan)
    if len(xyz) < 3:
        return out
    tree = tree if tree is not None else cKDTree(xyz[:, :2])
    for i, v in enumerate(prep.user_vertices):
        if mask is None or mask[i]:
            out[i] = v[2] - _tin_at(tree, xyz, v[:2])
    return out


def datum_check(res: np.ndarray, allow_offset: bool) -> dict[str, Any]:
    """Salvaguarda del datum vertical (principio 14)."""
    ok = np.isfinite(res)
    a = np.abs(res[ok])
    st = {"vertices_checked": int(ok.sum()), "vertices_outside_cloud": int((~ok).sum()),
          "residual_median_abs_m": round(float(np.median(a)), 4) if len(a) else None,
          "residual_p95_abs_m": round(float(np.percentile(a, 95)), 4) if len(a) else None,
          "residual_max_abs_m": round(float(a.max()), 4) if len(a) else None,
          "residual_median_signed_m": round(float(np.median(res[ok])), 4) if len(a) else None,
          "discrepant_vertices": int((a > DISCREPANCY_M).sum()), "allow_breakline_offset": bool(allow_offset)}
    med = st["residual_median_abs_m"]
    if med is not None and med > DATUM_MEDIAN_M:
        sg = st["residual_median_signed_m"]
        cause = ("alturas elipsoidales (GNSS sin geoide) frente a alturas del datum vertical del MDT (en Colombia, "
                 "COLGVD2023: decenas de metros)" if abs(sg) > 5 else
                 "otro datum vertical (en Colombia, el antiguo de Buenaventura frente a COLGVD2023: del orden de decímetros) "
                 "o líneas de otro proyecto o de otra fecha")
        msg = (f"Las líneas de quiebre no casan con la nube: la mediana de |línea − TIN de la nube| en sus vértices es "
               f"{med:.3f} m (con signo, {sg:+.3f} m; p95 {st['residual_p95_abs_m']:.3f} m) y el límite es "
               f"{DATUM_MEDIAN_M} m. Causa probable: {cause}. Revisa el datum vertical de las líneas.")
        if not allow_offset:
            raise ToolError(msg + " Si la diferencia es real (obra nueva, otro estado del terreno) y quieres imponerlas "
                                  "igualmente, usa allow_breakline_offset=True.")
        st["warning"] = msg + " Se imponen igualmente (allow_breakline_offset=True)."
    return st


def gabriel_error(n: int, xy: list) -> None:
    """(e) Regla de entrada: una violación de Gabriel es un error, no un aviso (no hay parámetro para saltarlo)."""
    if n <= 0:
        return
    where = "; ".join(f"({x:.2f}, {y:.2f})" for x, y in xy[:10]) + (" …" if n > len(xy[:10]) else "")
    raise ToolError(f"{n} tramos de las líneas de quiebre no pueden quedar como arista del TIN: tramos cortos plegados en "
                    f"ángulo agudo cerca de {where}. Simplifica la línea o separa sus tramos (una polilínea doblada sobre sí "
                    "misma en menos de 1 m suele ser ruido de digitalización).")


def write_discrepancy(gpkg: Path, prep: Prepared, res: np.ndarray, labels: list[str], crs_wkt: str | None) -> int:
    """Capa quiebres_discrepancia: vértices con |residuo| > 0,30 m, con su residuo."""
    sel = np.isfinite(res) & (np.abs(res) > DISCREPANCY_M)
    if not sel.any():
        return 0
    drv = ogr.GetDriverByName("GPKG")
    ds = ogr.Open(str(gpkg), 1) if gpkg.exists() else drv.CreateDataSource(str(gpkg))
    srs = None
    if crs_wkt:
        srs = osr.SpatialReference()
        srs.ImportFromWkt(crs_wkt)
        srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    if ds.GetLayerByName("quiebres_discrepancia") is not None:
        ds.DeleteLayer("quiebres_discrepancia")
    lyr = ds.CreateLayer("quiebres_discrepancia", srs, ogr.wkbPoint25D)
    for name, t in (("linea", ogr.OFTString), ("z_linea_m", ogr.OFTReal), ("residuo_m", ogr.OFTReal),
                    ("aviso", ogr.OFTString)):
        lyr.CreateField(ogr.FieldDefn(name, t))
    for v, li, r in zip(prep.user_vertices[sel], prep.user_vertex_line[sel], res[sel]):
        f = ogr.Feature(lyr.GetLayerDefn())
        f.SetField("linea", labels[int(li)])
        f.SetField("z_linea_m", float(v[2]))
        f.SetField("residuo_m", round(float(r), 4))
        f.SetField("aviso", f"línea de quiebre a {r:+.2f} m del TIN de la nube (> {DISCREPANCY_M} m): revísala")
        g = ogr.Geometry(ogr.wkbPoint25D)
        g.AddPoint(float(v[0]), float(v[1]), float(v[2]))
        f.SetGeometry(g)
        lyr.CreateFeature(f)
    ds = None
    return int(sel.sum())


def check_params(spacing: float | None, clearance: float | None, resolution: float) -> tuple[float, float]:
    s = 0.5 * resolution if spacing is None else float(spacing)
    c = s if clearance is None else float(clearance)
    if not (s > 0 and math.isfinite(s)):
        raise ToolError("breakline_spacing_m debe ser > 0 (m).")
    if not (c >= s / 2 and math.isfinite(c)):
        raise ToolError(f"breakline_clearance_m debe ser ≥ breakline_spacing_m / 2 ({s / 2:g} m): con un pasillo más "
                        "estrecho los tramos de la línea dejan de ser aristas del TIN.")
    return s, c
