"""Hidrología del MDT (H61 paso 3): relleno de depresiones, dirección D8, acumulación, cauces con orden de Strahler y
cuencas. Implementación propia con NumPy y SciPy (en el entorno no hay bibliotecas hidrológicas).

- Relleno por inundación con prioridad: las salidas son las celdas del borde del ráster y las que lindan (en 8) con sin
  dato. En orden de cota creciente (cola de prioridad, desempate por índice de celda), cada vecino sin visitar toma
  max(su cota, cota actual + ε·distancia), con ε = 1e-5 m/m y distancia res o √2·res. Ninguna celda queda sin salida:
  las zonas llanas y las rellenas drenan hacia la salida. En la misma pasada se arrastra el nivel sin ε,
  max(su cota, nivel del padre), que da las depresiones, su volumen y su cota de derrame sin la contribución del ε.
- D8: el vecino con dato de máxima pendiente (z − z_vecino)/distancia, sobre la superficie rellena en float64. Códigos
  de ESRI: 1 = E, 2 = SE, 4 = S, 8 = SO, 16 = O, 32 = NO, 64 = N, 128 = NE; 0 = salida (sin vecino más bajo). Empate:
  gana el primero en ese orden.
- Acumulación: área aportante en m², incluida la propia celda (número de celdas × área de celda, contado en enteros).
- Cauces: celdas con acumulación ≥ stream_threshold_m2, vectorizados siguiendo D8 entre confluencias. Orden de Strahler:
  1 en las cabeceras; aguas abajo de una confluencia, el mayor orden que llega, más 1 solo si llegan dos o más tramos
  con ese mayor orden.
- Cuencas: cada punto de desagüe se ajusta a la celda de mayor acumulación cuyo centro está a ≤ snap_distance_m del
  punto (0: la celda que lo contiene); la cuenca es el conjunto de celdas que drenan a esa celda.
"""

from __future__ import annotations

import heapq
import math
from array import array
from pathlib import Path
from typing import Any

import numpy as np
from osgeo import gdal, ogr, osr
from scipy import ndimage

from .workspace import ToolError

EPS = 1e-5                                   # m por metro (criterio de la DT)
# código de ESRI y desplazamiento (fila, columna), en el orden de desempate
CODES = ((1, 0, 1), (2, 1, 1), (4, 1, 0), (8, 1, -1), (16, 0, -1), (32, -1, -1), (64, -1, 0), (128, -1, 1))
D8_NODATA = 255
ACC_NODATA = -9999.0
BIG_DEPRESSION_M2 = 100.0                    # aviso por depresión mayor (criterio 3)
# Guardia de memoria (criterio 10): incremento del pico de memoria (de trabajo o privado, el mayor) sobre la base del
# proceso, en B por celda del MDT, medido en PNOA 4512 con todos los productos (cauces y la cuenca mayor) y el MDT de
# create_surface generado en otro proceso; la guardia usa el máximo medido + 10 %, redondeado a 10.
MEASURED_PEAK_BYTES_PER_CELL = {"0.5": 115.8, "1": 134.7}
BYTES_PER_CELL = 150
CODES_TEXT = "ESRI: 1 = E, 2 = SE, 4 = S, 8 = SO, 16 = O, 32 = NO, 64 = N, 128 = NE; 0 = salida; 255 = sin dato"
DEPRESSION_NOTE = ("casi todas son microdepresiones de ruido (su número crece al afinar la celda); revisa las grandes, sobre "
                   "todo en vías: un terraplén sin alcantarilla en el MDT represa el flujo")
STRAHLER_TEXT = "Strahler: 1 en las cabeceras; sube en 1 solo cuando confluyen dos tramos de igual orden"
SEGMENT_TEXT = ("tramo entre confluencias siguiendo D8; la confluencia es el último vértice del tramo que llega; área "
                "aportante en la última celda propia del tramo; los tramos de una sola celda (longitud 0: una cabecera o "
                "una confluencia en una celda de salida) no se escriben ni se cuentan")
SNAP_TEXT = "cada punto se ajusta a la celda de mayor acumulación con el centro a ≤ snap_distance_m (empate: la más cercana)"
NO_SNAP_TEXT = "sin ajuste (snap_distance_m = 0): la celda que contiene el punto"
NOT_DONE = ("sin apertura de terraplenes (breaching), sin alcantarillas ni puentes, sin D∞ ni flujo múltiple y sin "
            "escorrentía: un terraplén sin alcantarilla en el MDT represa el flujo")


def check_memory(p: Path, allow_large: bool) -> None:
    """Guardia de memoria ANTES de leer (criterio 10): la misma función de memoria disponible y el mismo margen que las
    demás herramientas (batch.free_ram_bytes y MEMORY_MARGIN_BYTES)."""
    import rasterio
    from .batch import MEMORY_MARGIN_BYTES, free_ram_bytes
    with rasterio.open(p) as ds:
        cells = int(ds.width) * int(ds.height)
    need = BYTES_PER_CELL * cells + MEMORY_MARGIN_BYTES
    avail = free_ram_bytes()
    if need > avail and not allow_large:
        raise ToolError(f"La hidrología necesitaría ~{need / 1e9:.1f} GB de RAM ({BYTES_PER_CELL} B × {cells:,} celdas del "
                        f"MDT + margen) y hay {avail / 1e9:.1f} GB disponibles. No se ha leído nada. Recorta el MDT al área "
                        "de interés (con la cuenca completa) o agrégalo a una celda mayor. Si sabes lo que haces, "
                        "allow_large=True salta esta comprobación.")


def flood(z: np.ndarray, res: float, eps: float = EPS) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Relleno por inundación con prioridad. z: float64 con NaN sin dato. Devuelve (relleno con ε, nivel sin ε, salidas)."""
    h, w = z.shape
    W = w + 2
    zp = np.full((h + 2, W), np.nan)
    zp[1:-1, 1:-1] = z
    valid = np.isfinite(zp)
    seeds = valid & ndimage.binary_dilation(~valid, structure=np.ones((3, 3), bool))
    zp[~valid] = 0.0
    F = array("d", zp.ravel().tobytes())          # relleno con ε (in situ)
    L = array("d", zp.ravel().tobytes())          # nivel sin ε
    closed = bytearray((~valid | seeds).ravel().tobytes())
    sq = math.sqrt(2.0)
    offs = [(-W - 1, eps * res * sq), (-W, eps * res), (-W + 1, eps * res * sq), (-1, eps * res), (1, eps * res),
            (W - 1, eps * res * sq), (W, eps * res), (W + 1, eps * res * sq)]
    idx = np.flatnonzero(seeds.ravel())
    heap = list(zip(zp.ravel()[idx].tolist(), idx.tolist()))
    heapq.heapify(heap)
    pop, push = heapq.heappop, heapq.heappush
    while heap:
        f, p = pop(heap)
        lv = L[p]
        for o, d in offs:
            q = p + o
            if closed[q]:
                continue
            closed[q] = 1
            v = f + d
            zq = F[q]
            if zq < v:
                F[q] = v
            else:
                v = zq
            if zq < lv:
                L[q] = lv
            push(heap, (v, q))
    Fa = np.frombuffer(F, dtype=np.float64).reshape(h + 2, W)[1:-1, 1:-1].copy()
    La = np.frombuffer(L, dtype=np.float64).reshape(h + 2, W)[1:-1, 1:-1].copy()
    inv = ~valid[1:-1, 1:-1]
    Fa[inv] = np.nan
    La[inv] = np.nan
    return Fa, La, seeds[1:-1, 1:-1]


def d8(F: np.ndarray, res: float) -> np.ndarray:
    """Códigos de ESRI sobre la superficie rellena (NaN = sin dato → 255)."""
    h, w = F.shape
    P = np.full((h + 2, w + 2), np.inf)
    P[1:-1, 1:-1] = np.where(np.isfinite(F), F, np.inf)
    best = np.zeros((h, w))
    code = np.zeros((h, w), np.uint8)
    for c, di, dj in CODES:
        dist = res * (math.sqrt(2.0) if di and dj else 1.0)
        s = (F - P[1 + di:1 + di + h, 1 + dj:1 + dj + w]) / dist
        m = s > best
        best[m] = s[m]
        code[m] = c
    code[~np.isfinite(F)] = D8_NODATA
    return code


def receivers(code: np.ndarray) -> np.ndarray:
    """Índice plano de la celda a la que drena cada celda; −1 en las salidas y sin dato."""
    h, w = code.shape
    rr, cc = np.divmod(np.arange(h * w), w)
    flat = code.ravel()
    out = np.full(h * w, -1, np.int64)
    for c, di, dj in CODES:
        m = flat == c
        out[m] = (rr[m] + di) * w + cc[m] + dj
    return out


def accumulation(F: np.ndarray, rcv: np.ndarray) -> np.ndarray:
    """Número de celdas aportantes (incluida la propia), en orden de cota rellena decreciente: el receptor siempre está
    más bajo, así que cada celda se suma antes de que se sume su receptor."""
    f = F.ravel()
    valid = np.isfinite(f)
    order = np.flatnonzero(valid)
    order = order[np.argsort(-f[order], kind="stable")]
    acc = array("q", valid.astype(np.int64).tobytes())
    r = array("q", rcv.tobytes())
    for c in order.tolist():
        t = r[c]
        if t >= 0:
            acc[t] += acc[c]
    return np.frombuffer(acc, dtype=np.int64).reshape(F.shape).copy()


def depressions(z: np.ndarray, level: np.ndarray, cell_area: float) -> tuple[np.ndarray, list[dict[str, Any]]]:
    """Depresiones rellenadas (nivel sin ε > cota), conexas en 8: etiquetas y, por cada una, área, profundidad máxima,
    volumen y cota de derrame."""
    d = np.where(np.isfinite(z), level - z, 0.0)
    m = d > 0
    lab, n = ndimage.label(m, structure=np.ones((3, 3), bool))
    if n == 0:
        return lab, []
    ids = np.arange(1, n + 1)
    cnt = ndimage.sum_labels(np.ones_like(d), lab, ids)
    dmax = ndimage.maximum(d, lab, ids)
    vol = ndimage.sum_labels(d, lab, ids)
    spill = ndimage.maximum(np.where(m, level, -np.inf), lab, ids)
    rows = [{"id": int(i), "area_m2": float(c * cell_area), "prof_max_m": float(dm), "volumen_m3": float(v * cell_area),
             "cota_derrame_m": float(s)} for i, c, dm, v, s in zip(ids, cnt, dmax, vol, spill)]
    return lab, rows


def strahler(acc: np.ndarray, rcv: np.ndarray, F: np.ndarray, thr_cells: float) -> tuple[np.ndarray, np.ndarray]:
    """Celdas de cauce (acumulación ≥ umbral) y su orden de Strahler (0 fuera de los cauces)."""
    a = acc.ravel()
    stream = a >= thr_cells
    idx = np.flatnonzero(stream)
    f = F.ravel()
    idx = idx[np.argsort(-f[idx], kind="stable")]                 # de aguas arriba a aguas abajo
    order = np.zeros(a.size, np.int64)
    top = {}                                                     # celda → [mayor orden que llega, cuántos con ese orden]
    r = rcv
    for c in idx.tolist():
        t = top.get(c)
        o = 1 if t is None else (t[0] + 1 if t[1] >= 2 else t[0])
        order[c] = o
        q = int(r[c])
        if q >= 0 and stream[q]:
            u = top.get(q)
            if u is None or o > u[0]:
                top[q] = [o, 1]
            elif o == u[0]:
                u[1] += 1
    return stream.reshape(acc.shape), order.reshape(acc.shape)


def segments(stream: np.ndarray, order: np.ndarray, rcv: np.ndarray, acc: np.ndarray, T, cell_area: float
             ) -> list[dict[str, Any]]:
    """Tramos entre confluencias: empiezan en una cabecera o en la celda de una confluencia y siguen D8 hasta la salida o
    hasta la siguiente confluencia (incluida como último vértice, para que la red quede unida). Longitud por los centros;
    área aportante en la última celda propia del tramo. Un tramo de una sola celda (una cabecera o una confluencia en una
    celda de salida) tiene longitud 0 y no es una línea: se omite (O1 de la DT)."""
    h, w = stream.shape
    s = stream.ravel()
    ins = np.zeros(s.size, np.int64)
    src = np.flatnonzero(s & (rcv >= 0))
    dst = rcv[src]
    ok = s[dst]
    np.add.at(ins, dst[ok], 1)
    starts = np.flatnonzero(s & (ins != 1))
    o = order.ravel()
    a = acc.ravel()
    out = []
    for c0 in starts.tolist():
        cells = [c0]
        c = c0
        while True:
            q = int(rcv[c])
            if q < 0 or not s[q]:                                # salida del ráster
                break
            cells.append(q)
            if ins[q] != 1:                                      # confluencia: vértice final; ahí empieza otro tramo
                break
            c = q
        last_own = c
        if len(cells) < 2:                                       # longitud 0: no es una línea, no se escribe ni se cuenta
            continue
        rr, cc = np.divmod(np.array(cells), w)
        x = T.c + (cc + 0.5) * T.a
        y = T.f + (rr + 0.5) * T.e
        length = float(np.sum(np.hypot(np.diff(x), np.diff(y))))
        out.append({"orden": int(o[c0]), "longitud_m": length, "area_aportante_m2": float(a[last_own] * cell_area),
                    "x": x, "y": y})
    return out


def snap(points: list[tuple[float, float]], acc: np.ndarray, T, snap_m: float) -> list[dict[str, Any]]:
    """Ajuste de cada punto a la celda de mayor acumulación con el centro a ≤ snap_m (desempate: la más cercana)."""
    h, w = acc.shape
    res = abs(T.a)
    out = []
    for x, y in points:
        c = int(math.floor((x - T.c) / T.a))
        r = int(math.floor((y - T.f) / T.e))
        if snap_m <= 0:
            if not (0 <= r < h and 0 <= c < w) or acc[r, c] <= 0:
                raise ToolError(f"El punto de desagüe ({x:.3f}, {y:.3f}) cae fuera del MDT o en una celda sin dato.")
            out.append({"x": x, "y": y, "fila": r, "col": c})
            continue
        k = int(math.ceil(snap_m / res)) + 1
        r0, r1, c0, c1 = max(r - k, 0), min(r + k + 1, h), max(c - k, 0), min(c + k + 1, w)
        if r0 >= r1 or c0 >= c1:
            raise ToolError(f"El punto de desagüe ({x:.3f}, {y:.3f}) cae fuera del MDT.")
        rr, cc = np.mgrid[r0:r1, c0:c1]
        cx = T.c + (cc + 0.5) * T.a
        cy = T.f + (rr + 0.5) * T.e
        dist = np.hypot(cx - x, cy - y)
        win = acc[r0:r1, c0:c1]
        ok = (dist <= snap_m + 1e-9) & (win > 0)
        if not ok.any():
            raise ToolError(f"No hay celdas con dato a ≤ {snap_m:g} m del punto de desagüe ({x:.3f}, {y:.3f}).")
        best = win[ok].max()
        cand = ok & (win == best)
        i = np.argmin(np.where(cand, dist, np.inf))
        rs, cs = np.unravel_index(i, win.shape)
        out.append({"x": x, "y": y, "fila": int(r0 + rs), "col": int(c0 + cs)})
    return out


def basins(rcv: np.ndarray, cells: list[int]) -> list[np.ndarray]:
    """Por cada celda de desagüe, la máscara plana de las celdas que drenan a ella (incluida), por frentes sobre el grafo
    inverso de D8. Las cuencas de puntos anidados se solapan: cada una es su área aportante completa."""
    n = rcv.size
    src = np.flatnonzero(rcv >= 0)
    dst = rcv[src]
    o = np.argsort(dst, kind="stable")
    src, dst = src[o], dst[o]
    starts = np.searchsorted(dst, np.arange(n), "left")
    ends = np.searchsorted(dst, np.arange(n), "right")
    out = []
    for cell in cells:
        m = np.zeros(n, bool)
        m[cell] = True
        front = np.array([cell], np.int64)
        while front.size:
            s0 = starts[front]
            cnt = ends[front] - s0
            tot = int(cnt.sum())
            if tot == 0:
                break
            rep = np.repeat(s0 - np.concatenate(([0], np.cumsum(cnt)[:-1])), cnt) + np.arange(tot)
            front = src[rep]
            m[front] = True
        out.append(m)
    return out


def load_points(value: str, crs: Any, warns: list[str]) -> list[tuple[float, float]]:
    """Puntos de desagüe en WKT (POINT o MULTIPOINT) o en un archivo vectorial (GPKG, SHP, GeoJSON) en el CRS del MDT."""
    from shapely import wkt as swkt
    from shapely.geometry import MultiPoint, Point
    p = Path(value).expanduser()
    geoms = []
    if len(value) < 260 and p.is_file():
        from pyproj import CRS
        ds = ogr.Open(str(p))
        if ds is None or ds.GetLayerCount() == 0:
            raise ToolError(f"pour_points: no se pudo leer {p.name}.")
        lyr = ds.GetLayer(0)
        sr = lyr.GetSpatialRef()
        if sr is None:
            warns.append(f"pour_points ({p.name}) no declara CRS: se toma el del MDT.")
        elif crs is not None:
            a, b = CRS.from_wkt(sr.ExportToWkt()), crs
            a, b = (a.sub_crs_list[0] if a.is_compound else a), (b.sub_crs_list[0] if b.is_compound else b)
            if a != b:
                raise ToolError(f"pour_points ({p.name}) está en {a.name} y el MDT en {b.name}: reproyéctalo antes.")
        geoms = [swkt.loads(f.GetGeometryRef().ExportToWkt()) for f in lyr if f.GetGeometryRef() is not None]
    else:
        try:
            geoms = [swkt.loads(value)]
        except Exception as e:  # noqa: BLE001
            raise ToolError("pour_points debe ser un POINT o MULTIPOINT en WKT o un archivo vectorial que exista.") from e
    pts: list[tuple[float, float]] = []
    for g in geoms:
        if isinstance(g, Point) and not g.is_empty:
            pts.append((g.x, g.y))
        elif isinstance(g, MultiPoint) and not g.is_empty:
            pts.extend((q.x, q.y) for q in g.geoms)
        else:
            raise ToolError("pour_points debe contener solo puntos (POINT o MULTIPOINT).")
    if not pts:
        raise ToolError("pour_points no contiene ningún punto.")
    return pts


# --------------------------------------------------------------------------------------------------- escritura

def _srs(crs_wkt: str | None):
    if not crs_wkt:
        return None
    srs = osr.SpatialReference()
    srs.ImportFromWkt(crs_wkt)
    return srs


def _mem_raster(a: np.ndarray, T, crs_wkt: str | None, gtype=gdal.GDT_Int32):
    ds = gdal.GetDriverByName("MEM").Create("", a.shape[1], a.shape[0], 1, gtype)
    ds.SetGeoTransform((T.c, T.a, T.b, T.f, T.d, T.e))
    if crs_wkt:
        ds.SetProjection(crs_wkt)
    ds.GetRasterBand(1).WriteArray(a)
    return ds


def _mem_layer(srs):
    d = ogr.GetDriverByName("MEM")
    if d is None or d.GetMetadataItem("DCAP_VECTOR") != "YES":
        d = ogr.GetDriverByName("Memory")
    mem = d.CreateDataSource("")
    lyr = mem.CreateLayer("p", srs, ogr.wkbPolygon)
    lyr.CreateField(ogr.FieldDefn("id", ogr.OFTInteger))
    return mem, lyr


def write_depressions(path: Path, lab: np.ndarray, rows: list[dict[str, Any]], T, crs_wkt: str | None) -> None:
    srs = _srs(crs_wkt)
    out = ogr.GetDriverByName("GPKG").CreateDataSource(str(path))
    lyr = out.CreateLayer("depresiones", srs, ogr.wkbMultiPolygon)
    lyr.CreateField(ogr.FieldDefn("id", ogr.OFTInteger))
    for f in ("area_m2", "prof_max_m", "volumen_m3", "cota_derrame_m"):
        lyr.CreateField(ogr.FieldDefn(f, ogr.OFTReal))
    if rows:
        src = _mem_raster(lab.astype(np.int32), T, crs_wkt)
        band = src.GetRasterBand(1)
        mem, tmp = _mem_layer(srs)
        gdal.Polygonize(band, band, tmp, 0, ["8CONNECTED=8"], callback=None)
        geoms: dict[int, Any] = {}
        for f in tmp:
            i = f.GetField("id")
            g = f.GetGeometryRef().Clone()
            if i in geoms:
                geoms[i] = geoms[i].Union(g)
            else:
                geoms[i] = g
        by = {r["id"]: r for r in rows}
        defn = lyr.GetLayerDefn()
        lyr.StartTransaction()
        for i in sorted(geoms):
            r = by[i]
            f = ogr.Feature(defn)
            f.SetGeometry(ogr.ForceToMultiPolygon(geoms[i]))
            for k, v in r.items():
                f.SetField(k, v)
            lyr.CreateFeature(f)
        lyr.CommitTransaction()
        mem = src = None
    out = None


def write_streams(path: Path, segs: list[dict[str, Any]], crs_wkt: str | None) -> None:
    srs = _srs(crs_wkt)
    out = ogr.GetDriverByName("GPKG").CreateDataSource(str(path))
    lyr = out.CreateLayer("cauces", srs, ogr.wkbLineString)
    lyr.CreateField(ogr.FieldDefn("orden", ogr.OFTInteger))
    for f in ("longitud_m", "area_aportante_m2"):
        lyr.CreateField(ogr.FieldDefn(f, ogr.OFTReal))
    defn = lyr.GetLayerDefn()
    lyr.StartTransaction()
    for s in segs:
        g = ogr.Geometry(ogr.wkbLineString)
        for x, y in zip(s["x"].tolist(), s["y"].tolist()):
            g.AddPoint_2D(x, y)
        f = ogr.Feature(defn)
        f.SetGeometry(g)
        f.SetField("orden", s["orden"])
        f.SetField("longitud_m", s["longitud_m"])
        f.SetField("area_aportante_m2", s["area_aportante_m2"])
        lyr.CreateFeature(f)
    lyr.CommitTransaction()
    out = None


def write_basins(path: Path, basins: list[dict[str, Any]], shape: tuple[int, int], T, crs_wkt: str | None) -> None:
    srs = _srs(crs_wkt)
    out = ogr.GetDriverByName("GPKG").CreateDataSource(str(path))
    lyr = out.CreateLayer("cuencas", srs, ogr.wkbMultiPolygon)
    lyr.CreateField(ogr.FieldDefn("id", ogr.OFTInteger))
    for f in ("area_m2", "x_punto", "y_punto", "x_ajustado", "y_ajustado", "distancia_ajuste_m"):
        lyr.CreateField(ogr.FieldDefn(f, ogr.OFTReal))
    pts = out.CreateLayer("puntos_ajustados", srs, ogr.wkbPoint)
    pts.CreateField(ogr.FieldDefn("id", ogr.OFTInteger))
    pts.CreateField(ogr.FieldDefn("area_m2", ogr.OFTReal))
    defn, pdefn = lyr.GetLayerDefn(), pts.GetLayerDefn()
    for b in basins:
        src = _mem_raster(b["mask"].reshape(shape).astype(np.int32), T, crs_wkt)
        band = src.GetRasterBand(1)
        mem, tmp = _mem_layer(srs)
        gdal.Polygonize(band, band, tmp, 0, ["8CONNECTED=8"], callback=None)
        g = None
        for f in tmp:
            gg = f.GetGeometryRef().Clone()
            g = gg if g is None else g.Union(gg)
        f = ogr.Feature(defn)
        f.SetGeometry(ogr.ForceToMultiPolygon(g))
        f.SetField("id", b["id"])
        for k in ("area_m2", "x_punto", "y_punto", "x_ajustado", "y_ajustado", "distancia_ajuste_m"):
            f.SetField(k, b[k])
        lyr.CreateFeature(f)
        p = ogr.Feature(pdefn)
        pg = ogr.Geometry(ogr.wkbPoint)
        pg.AddPoint_2D(b["x_ajustado"], b["y_ajustado"])
        p.SetGeometry(pg)
        p.SetField("id", b["id"])
        p.SetField("area_m2", b["area_m2"])
        pts.CreateFeature(p)
        mem = src = None
    out = None
