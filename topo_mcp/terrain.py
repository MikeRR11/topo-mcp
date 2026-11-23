"""Operaciones sobre superficies ráster: relleno de huecos, curvas de nivel,
perfiles, volúmenes y diferencias entre superficies."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
import shapely
from osgeo import gdal, ogr, osr
from rasterio.features import geometry_mask, rasterize
from rasterio.warp import Resampling, reproject
from shapely import wkt as shapely_wkt
from shapely.geometry import LineString, mapping

from . import dxf_civil3d
from . import uncertainty as unc_mod
from .workspace import ToolError

gdal.UseExceptions()
ogr.UseExceptions()


def require_projected_raster(path: Path, allow_unknown: bool = False) -> None:
    """Las medidas (volúmenes, perfiles, curvas, diferencias) exigen un CRS proyectado en metros,
    también en la componente vertical si la declara (H19): en pies, un volumen saldría en ft³
    etiquetado como m³."""
    from .pdal_engine import require_metre_units
    with rasterio.open(path) as ds:
        if ds.crs is None:
            if not allow_unknown:
                raise ToolError(f"{path.name} no tiene CRS. Usa allow_unknown_crs=True si está en metros.")
            return
        if not ds.crs.is_projected:
            raise ToolError(f"{path.name} está en coordenadas geográficas; reproyecta antes de medir.")
        require_metre_units(ds.crs.to_wkt(), path.name)


def require_same_crs(a: Path, b: Path, allow_unknown: bool = False) -> None:
    """Dos superficies que se restan deben estar en el mismo CRS: el remuestreo no transforma alturas."""
    require_projected_raster(a, allow_unknown)
    require_projected_raster(b, allow_unknown)
    with rasterio.open(a) as da, rasterio.open(b) as db:
        if da.crs is None and db.crs is None:
            return
        if da.crs is None or db.crs is None or da.crs != db.crs:
            raise ToolError(f"{a.name} y {b.name} no están en el mismo CRS ({da.crs} frente a {db.crs}). "
                            "Genera las dos superficies en el mismo sistema antes de compararlas.")


def fill_nodata(path: Path, max_distance_px: int = 20) -> int:
    """Rellena huecos internos por interpolación (gdal.FillNodata). Devuelve celdas rellenadas."""
    ds = gdal.Open(str(path), gdal.GA_Update)
    band = ds.GetRasterBand(1)
    before = _count_nodata(band)
    gdal.FillNodata(band, None, maxSearchDist=max_distance_px, smoothingIterations=0)
    band.FlushCache()
    after = _count_nodata(band)
    ds = None
    return int(before - after)


def fill_array(arr: np.ndarray, nodata: float, max_distance_px: int) -> np.ndarray:
    """Igual que fill_nodata pero sobre un array en memoria (devuelve una copia rellenada)."""
    mem = gdal.GetDriverByName("MEM").Create("", arr.shape[1], arr.shape[0], 1, gdal.GDT_Float32)
    band = mem.GetRasterBand(1)
    band.SetNoDataValue(float(nodata))
    band.WriteArray(arr.astype("float32"))
    gdal.FillNodata(band, None, maxSearchDist=int(max_distance_px), smoothingIterations=0)
    return band.ReadAsArray()


def _count_nodata(band) -> int:
    arr = band.ReadAsArray()
    nd = band.GetNoDataValue()
    return int(np.sum(arr == nd)) if nd is not None else 0


def raster_stats(path: Path) -> dict[str, Any]:
    with rasterio.open(path) as ds:
        arr = ds.read(1, masked=True)
        valid = arr.count()
        return {
            "file": str(path),
            "size_px": [ds.width, ds.height],
            "resolution": [round(ds.res[0], 4), round(ds.res[1], 4)],
            "crs": ds.crs.to_string() if ds.crs else None,
            "bounds": [round(v, 3) for v in ds.bounds],
            "valid_cells": int(valid),
            "nodata_cells": int(arr.size - valid),
            "z_min": round(float(arr.min()), 3) if valid else None,
            "z_max": round(float(arr.max()), 3) if valid else None,
            "z_mean": round(float(arr.mean()), 3) if valid else None,
        }


def contours(raster: Path, out: Path, interval: float, base: float = 0.0,
             index_every: int = 5, smooth_sigma_px: float = 0.0,
             min_closed_length: float = 0.0, max_change: float | None = None,
             simplify_tolerance_m: float = 0.0, dxf_style: str = "simple", label_height_m: float = 2.0,
             label_spacing_m: float = 250.0, label_decimal_sep: str = ",") -> dict[str, Any]:
    """smooth_sigma_px: suavizado gaussiano del MDT (en celdas) solo para generar las curvas;
    el MDT en disco no cambia. min_closed_length: descarta bucles cerrados más cortos (m),
    típicos de rugosidad o micro-relieve que no aporta a la cartografía. simplify_tolerance_m (H49):
    Douglas-Peucker sobre los vértices de cada curva, después de ese filtro (ver simplify_contours).
    dxf_style (H49-2): "simple" (el DXF de siempre) o "civil3d" (capas con color y grosor, bandera de cerrada,
    rótulos TEXT sobre las maestras y $MEASUREMENT métrico; ver dxf_civil3d). Solo con salida DXF."""
    if interval <= 0:
        raise ToolError("El intervalo debe ser positivo.")
    civil3d = check_dxf_style(out, dxf_style, label_height_m, label_spacing_m, label_decimal_sep)
    if smooth_sigma_px < 0 or min_closed_length < 0 or simplify_tolerance_m < 0:
        raise ToolError("smooth_sigma_px, min_closed_length y simplify_tolerance_m no pueden ser negativos.")
    src = gdal.Open(str(raster))
    smooth_stats: dict[str, Any] = {}
    if smooth_sigma_px > 0:
        src = _smoothed_copy(src, smooth_sigma_px, max_change, smooth_stats)
    band = src.GetRasterBand(1)
    zmin, zmax = band.ComputeRasterMinMax(False)
    n_levels = (zmax - zmin) / interval
    if n_levels > 5000:
        raise ToolError(f"Saldrían ~{int(n_levels)} curvas; aumenta el intervalo.")

    drivers = {".gpkg": "GPKG", ".shp": "ESRI Shapefile", ".dxf": "DXF", ".geojson": "GeoJSON"}
    drv_name = drivers.get(out.suffix.lower())
    if not drv_name:
        raise ToolError(f"Formato de curvas no soportado: {out.suffix}. Usa {list(drivers)}")

    srs = osr.SpatialReference()
    if src.GetProjection():
        srs.ImportFromWkt(src.GetProjection())

    mem_drv = ogr.GetDriverByName("MEM") or ogr.GetDriverByName("Memory")  # 'Memory' obsoleto en GDAL 3.11+
    mem = mem_drv.CreateDataSource("c")
    layer = mem.CreateLayer("curvas", srs, ogr.wkbLineString25D)
    layer.CreateField(ogr.FieldDefn("ID", ogr.OFTInteger))
    layer.CreateField(ogr.FieldDefn("ELEV", ogr.OFTReal))
    nodata = band.GetNoDataValue()
    opts = [f"LEVEL_INTERVAL={interval}", f"LEVEL_BASE={base}", "ID_FIELD=0", "ELEV_FIELD=1"]
    if nodata is not None:
        opts.append(f"NODATA={nodata}")
    gdal.ContourGenerateEx(band, layer, options=opts)

    # Copia al formato final marcando curvas maestras (índice) e intermedias.
    drv = ogr.GetDriverByName(drv_name)
    template = dxf_civil3d.header_template() if civil3d else None
    dst = drv.CreateDataSource(str(out), options=[f"HEADER={template}"]) if civil3d else drv.CreateDataSource(str(out))
    if civil3d:                                 # puntos de rótulo además de curvas
        dst_layer = dst.CreateLayer("entities", srs, ogr.wkbUnknown)
    elif drv_name == "DXF":
        dst_layer = dst.CreateLayer("entities", srs, ogr.wkbLineString25D)
    else:
        dst_layer = dst.CreateLayer("curvas", srs, ogr.wkbLineString25D)
        dst_layer.CreateField(ogr.FieldDefn("ELEV", ogr.OFTReal))
        f = ogr.FieldDefn("TIPO", ogr.OFTString)
        f.SetWidth(12)
        dst_layer.CreateField(f)
    n = n_index = dropped = 0
    kept = []                                   # (elev, geometría) tras el filtro de bucles pequeños
    layer.ResetReading()
    for feat in layer:
        geom = feat.GetGeometryRef()
        if min_closed_length > 0 and geom.GetPointCount() > 2:
            first, last = geom.GetPoint_2D(0), geom.GetPoint_2D(geom.GetPointCount() - 1)
            closed = abs(first[0] - last[0]) < 1e-6 and abs(first[1] - last[1]) < 1e-6
            if closed and geom.Length() < min_closed_length:
                dropped += 1
                continue
        kept.append((feat.GetField("ELEV"), geom.Clone()))
    v_before = sum(g.GetPointCount() for _, g in kept)
    simp = {"vertices_before": v_before, "vertices_after": v_before, "simplify_tolerance_m": simplify_tolerance_m,
            "unsimplified_by_contact": 0, "segments_split_by_dtm": 0}
    if simplify_tolerance_m > 0:
        coords = [np.array(g.GetPoints(), dtype=float) for _, g in kept]
        # C1-A (H49): tope vertical por tramo contra el MDT ENTREGADO (no la copia suavizada, como en H23), muestreado
        # cada 0,1 × celda; L = max(0,5 × equidistancia, el máximo de la curva sin simplificar), que la original cumple
        dtm = _DtmSampler(raster)
        step = 0.1 * dtm.cell
        d0 = [dtm.misfit(c, step) for c in coords]
        limit = [max(0.5 * interval, d.max(initial=0.0)) for d in d0]
        new, simp["unsimplified_by_contact"], simp["segments_split_by_dtm"] = simplify_contours(
            coords, simplify_tolerance_m,
            lambda i: (lambda pq: dtm.misfit(pq, step).max(initial=0.0) <= limit[i]))
        d1 = [d if c is None else dtm.misfit(c, step) for d, c in zip(d0, new)]
        simp["dtm_misfit_before"], simp["dtm_misfit_after"] = _misfit_stats(d0, interval), _misfit_stats(d1, interval)
        kept = [(e, g if c is None else ogr.CreateGeometryFromWkb(shapely.to_wkb(shapely.LineString(c))))
                for (e, g), c in zip(kept, new)]
        simp["vertices_after"] = sum(g.GetPointCount() for _, g in kept)
    n_dec = dxf_civil3d.decimals(interval, base)
    not_straight = 0
    for elev, geom in kept:
        k = round((elev - base) / interval)
        is_index = index_every > 0 and k % index_every == 0
        out_feat = ogr.Feature(dst_layer.GetLayerDefn())
        out_feat.SetGeometry(geom)
        if drv_name == "DXF":
            out_feat.SetField("Layer", "CURVA_MAESTRA" if is_index else "CURVA_INTERMEDIA")
        else:
            out_feat.SetField("ELEV", elev)
            out_feat.SetField("TIPO", "maestra" if is_index else "intermedia")
        dst_layer.CreateFeature(out_feat)
        n += 1
        n_index += int(is_index)
        if civil3d and is_index:
            text = dxf_civil3d.label_text(elev, n_dec, label_decimal_sep)
            for x, y, ang, dev in dxf_civil3d.label_positions(np.array(geom.GetPoints(), dtype=float),
                                                              label_spacing_m,
                                                              dxf_civil3d.text_length(text, label_height_m)):
                not_straight += dev > dxf_civil3d.STRAIGHT_FRACTION * label_height_m
                lab = ogr.Feature(dst_layer.GetLayerDefn())
                lab.SetGeometry(ogr.CreateGeometryFromWkt(f"POINT Z ({x!r} {y!r} {elev!r})"))
                lab.SetField("Layer", dxf_civil3d.TEXT_LAYER)
                lab.SetStyleString(dxf_civil3d.label_style(text, ang, label_height_m))
                dst_layer.CreateFeature(lab)
    dst = None
    extra: dict[str, Any] = {}
    if civil3d:
        gdal.Unlink(template)
        fixed = dxf_civil3d.rewrite_entities(out)
        extra = {"dxf_style": "civil3d", "labels": fixed["labels"], "labels_not_straight": not_straight,
                 "closed_contours": fixed["closed_contours"],
                 "label_height_m": label_height_m, "label_spacing_m": label_spacing_m,
                 "label_decimal_sep": label_decimal_sep, "label_decimals": n_dec}
    return {"file": str(out), "contours": n, "index_contours": n_index,
            "dropped_small_loops": dropped, "smooth_sigma_px": smooth_sigma_px, **smooth_stats,
            "interval": interval, "z_range": [round(zmin, 3), round(zmax, 3)],
            **simp, **extra, "file_bytes": out.stat().st_size}


def check_dxf_style(out: Path, dxf_style: str, label_height_m: float, label_spacing_m: float,
                     label_decimal_sep: str) -> bool:
    if dxf_style not in ("simple", "civil3d"):
        raise ToolError(f"dxf_style debe ser 'simple' o 'civil3d', no {dxf_style!r}.")
    if dxf_style == "simple":
        return False
    if out.suffix.lower() != ".dxf":
        raise ToolError(f"dxf_style='civil3d' solo se aplica a la salida DXF (aquí es {out.suffix}); "
                        "usa output_format='dxf' o deja dxf_style='simple'.")
    if not (label_height_m > 0 and label_spacing_m > 0):
        raise ToolError("label_height_m y label_spacing_m deben ser positivos.")
    if label_decimal_sep not in (",", "."):
        raise ToolError("label_decimal_sep debe ser ',' o '.'.")
    return True


def _dp_keep(coords: np.ndarray, i0: int, i1: int, tol: float, keep: np.ndarray, seg_ok=None) -> int:
    """Douglas-Peucker entre los vértices i0 e i1 (ya conservados), con distancia al SEGMENTO: marca en keep los que
    se apartan más de tol. Así cada tramo original queda a ≤ tol del simplificado, y viceversa (Hausdorff ≤ tol).
    seg_ok(vértices (2, 3)): además, un tramo que cumple en planta solo se acepta si cumple el tope vertical; si no, se
    parte igual, en el vértice original más alejado de la cuerda (converge a la curva original, que lo cumple).
    Devuelve cuántos tramos se partieron por seg_ok."""
    xy = coords[:, :2]
    stack = [(i0, i1)]
    n_split = 0
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        p, v, x = xy[a], xy[b] - xy[a], xy[a + 1:b]
        vv = float(v @ v)
        t = np.clip(((x - p) @ v) / vv, 0.0, 1.0) if vv > 0 else np.zeros(len(x))
        d = np.hypot(*(x - p - t[:, None] * v).T)
        m = int(np.argmax(d))
        split = d[m] > tol
        if not split and seg_ok is not None and not seg_ok(coords[[a, b]]):
            split = True
            n_split += 1
        if split:
            keep[a + 1 + m] = True
            stack += [(a, a + 1 + m), (a + 1 + m, b)]
    return n_split


def simplify_line(coords: np.ndarray, tol: float, seg_ok=None, stats: dict | None = None) -> np.ndarray:
    """Vértices conservados de una curva (subconjunto de los de entrada, con su Z intacta). Un bucle cerrado se parte
    en el vértice más lejano del inicio y sigue cerrado, con ≥ 4 vértices (3 distintos). seg_ok: tope vertical por
    tramo (ver _dp_keep); en stats["segments_split_by_dtm"] se suman los tramos partidos por él."""
    xy = coords[:, :2]
    n = len(xy)
    keep = np.zeros(n, dtype=bool)
    keep[[0, n - 1]] = True
    closed = n > 3 and np.allclose(xy[0], xy[-1], atol=1e-6, rtol=0)
    if not closed:
        spans = [(0, n - 1)]
    else:
        k = int(np.argmax(np.hypot(*(xy - xy[0]).T)))
        keep[k] = True
        spans = [(0, k), (k, n - 1)]
    n_split = sum(_dp_keep(coords, a, b, tol, keep, seg_ok) for a, b in spans)
    if closed and keep.sum() < 4:              # un bucle pequeño frente a tol: el vértice más lejano de su cuerda
        best = None
        for a, b in spans:
            if b - a < 2:
                continue
            p, v, x = xy[a], xy[b] - xy[a], xy[a + 1:b]
            d = np.abs(v[0] * (x[:, 1] - p[1]) - v[1] * (x[:, 0] - p[0]))
            m = int(np.argmax(d))
            if best is None or d[m] > best[0]:
                best = (d[m], a + 1 + m, a, b)
        _, m, a, b = best
        keep[m] = True                          # y sus dos mitades vuelven a pasar por los dos controles
        n_split += _dp_keep(coords, a, m, tol, keep, seg_ok) + _dp_keep(coords, m, b, tol, keep, seg_ok)
    if stats is not None:
        stats["segments_split_by_dtm"] = stats.get("segments_split_by_dtm", 0) + n_split
    return coords[keep]


def simplify_contours(coords: list[np.ndarray], tol: float, seg_ok_for=None) -> tuple[list[np.ndarray | None], int, int]:
    """Simplifica cada curva (con el tope vertical por tramo seg_ok_for(i), si se da) y solo acepta la simplificada si
    no se corta a sí misma ni toca a ninguna otra curva en su estado final. El orden es el de las curvas: cada candidata
    se compara con las anteriores ya decididas y con las siguientes tal como son, así que cada par se comprueba en su
    estado final. La que no cumple se queda sin simplificar (no se reduce la tolerancia). Devuelve, por curva, los
    vértices nuevos (None = sin cambio), cuántas no se aceptaron por contacto y cuántos tramos partió el tope vertical.
    Las vecinas posibles se buscan con las cajas de las originales ampliadas en 2·tol: cada simplificada está a ≤ tol
    de su original."""
    orig = [shapely.LineString(c[:, :2]) for c in coords]
    current = list(orig)
    tree = shapely.STRtree(orig)
    out: list[np.ndarray | None] = []
    refused = 0
    stats = {"segments_split_by_dtm": 0}
    for i, c in enumerate(coords):
        s = simplify_line(c, tol, None if seg_ok_for is None else seg_ok_for(i), stats)
        if len(s) == len(c):
            out.append(None)
            continue
        cand = shapely.LineString(s[:, :2])
        ok = cand.is_simple
        if ok:
            shapely.prepare(cand)
            x0, y0, x1, y1 = orig[i].bounds
            for jj in tree.query(shapely.box(x0 - 2 * tol, y0 - 2 * tol, x1 + 2 * tol, y1 + 2 * tol)):
                if jj != i and cand.intersects(current[jj]):
                    ok = False
                    break
        if ok:
            current[i] = cand
            out.append(s)
        else:
            refused += 1
            out.append(None)
    return out, refused, stats["segments_split_by_dtm"]


class _DtmSampler:
    """MDT en memoria para medir |MDT bilineal − cota| a lo largo de las curvas (C1-A de H49). Sin dato -> NaN."""

    def __init__(self, raster: Path):
        with rasterio.open(raster) as ds:
            a = ds.read(1).astype(float)
            if ds.nodata is not None:
                a[a == ds.nodata] = np.nan
            self.a, self.inv = a, ~ds.transform
            self.cell = min(abs(ds.res[0]), abs(ds.res[1]))

    def misfit(self, coords: np.ndarray, step: float) -> np.ndarray:
        """|MDT − cota| en los puntos de la curva densificada a ≤ step (la cota es la de su nivel); sin los NaN. Cada
        segmento se reparte en ceil(longitud / step) partes iguales, así que un tramo se muestrea igual suelto que dentro
        de la curva: la curva original cumple por construcción el máximo medido sobre ella."""
        p = coords[:, :2]
        seg = np.diff(p, axis=0)
        k = np.maximum(1, np.ceil(np.hypot(*seg.T) / step).astype(int))
        idx = np.repeat(np.arange(len(seg)), k)
        f = (np.arange(k.sum()) - np.repeat(np.cumsum(k) - k, k)) / np.repeat(k, k)
        xy = np.vstack([p[:-1][idx] + f[:, None] * seg[idx], p[-1:]])
        inv, a = self.inv, self.a
        c = inv.a * xy[:, 0] + inv.b * xy[:, 1] + inv.c - 0.5
        r = inv.d * xy[:, 0] + inv.e * xy[:, 1] + inv.f - 0.5
        c0, r0 = np.floor(c).astype(int), np.floor(r).astype(int)
        ok = (c0 >= 0) & (r0 >= 0) & (c0 < a.shape[1] - 1) & (r0 < a.shape[0] - 1)
        fc, fr, i, j = c[ok] - c0[ok], r[ok] - r0[ok], r0[ok], c0[ok]
        z = (a[i, j] * (1 - fc) * (1 - fr) + a[i, j + 1] * fc * (1 - fr)
             + a[i + 1, j] * (1 - fc) * fr + a[i + 1, j + 1] * fc * fr)
        d = np.abs(z - coords[0, 2])
        return d[np.isfinite(d)]


def _misfit_stats(d: list[np.ndarray], interval: float) -> dict[str, Any]:
    v = np.concatenate(d) if d else np.zeros(0)
    if not v.size:
        return {"p95_m": None, "max_m": None, "pct_over_half_interval": None}
    return {"p95_m": round(float(np.percentile(v, 95)), 3), "max_m": round(float(v.max()), 3),
            "pct_over_half_interval": round(100 * float((v > 0.5 * interval).mean()), 3)}


def _smoothed_copy(src, sigma: float, max_change: float | None = None, stats: dict | None = None):
    """Copia en memoria del ráster con suavizado gaussiano que respeta las celdas sin dato. Con
    max_change, el suavizado no aparta ninguna celda más de max_change del original (H23); en stats
    se informa la desviación máxima y el % de celdas recortadas por el tope."""
    from scipy.ndimage import gaussian_filter

    band = src.GetRasterBand(1)
    nodata = band.GetNoDataValue()
    arr = band.ReadAsArray().astype("float64")
    valid = np.ones_like(arr, dtype=bool) if nodata is None else arr != nodata
    filled = np.where(valid, arr, 0.0)
    num = gaussian_filter(filled, sigma, mode="nearest")
    den = gaussian_filter(valid.astype("float64"), sigma, mode="nearest")
    with np.errstate(invalid="ignore", divide="ignore"):
        smooth = np.where(valid & (den > 0), num / den, nodata if nodata is not None else np.nan)
    ok = valid & (den > 0)
    raw_dev = np.where(ok, smooth - arr, 0.0)
    if max_change is not None and max_change > 0:
        smooth = np.where(ok, arr + np.clip(raw_dev, -max_change, max_change), smooth)
    if stats is not None:
        dev = np.where(ok, smooth - arr, 0.0)
        stats.update({"smooth_max_change_m": max_change,
                      "smooth_max_dev_m": round(float(np.abs(dev).max()), 3) if ok.any() else 0.0,
                      "smooth_cells_capped_pct": round(100 * float((np.abs(raw_dev) > (max_change or np.inf))[ok].mean()), 2)
                      if ok.any() else 0.0})
    mem = gdal.GetDriverByName("MEM").Create("", src.RasterXSize, src.RasterYSize, 1, gdal.GDT_Float32)
    mem.SetGeoTransform(src.GetGeoTransform())
    mem.SetProjection(src.GetProjection())
    out_band = mem.GetRasterBand(1)
    if nodata is not None:
        out_band.SetNoDataValue(nodata)
    out_band.WriteArray(smooth.astype("float32"))
    return mem


def profile(raster: Path, line_wkt_or_coords: str | list[list[float]], step: float,
            out_csv: Path) -> dict[str, Any]:
    line = _as_line(line_wkt_or_coords)
    if step <= 0:
        raise ToolError("El paso debe ser positivo.")
    length = line.length
    if length / step > 200_000:
        raise ToolError("Demasiadas muestras; aumenta el paso.")
    # H24: muestras cada `step` más los vértices de la línea y el extremo final.
    coords = np.asarray(line.coords)
    vert_d = np.r_[0.0, np.cumsum(np.hypot(*np.diff(coords[:, :2], axis=0).T))]
    dists = np.unique(np.r_[np.arange(0, length, step), vert_d, length].round(9))
    pts = [line.interpolate(d) for d in dists]
    xy = np.array([(p.x, p.y) for p in pts])
    with rasterio.open(raster) as ds:
        nodata = ds.nodata
        band = ds.read(1).astype("float64")
        T = ds.transform
    vals = _bilinear(band, T, xy, nodata)
    rows = []
    for d, (x, y), z in zip(dists, xy, vals):
        rows.append((round(float(d), 3), round(float(x), 3), round(float(y), 3), None if not np.isfinite(z) else round(float(z), 3)))
    with open(out_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["distancia", "x", "y", "z"])
        w.writerows(rows)
    zs = [r[3] for r in rows if r[3] is not None]
    return {"file": str(out_csv), "length": round(length, 3), "samples": len(rows),
            "z_min": min(zs) if zs else None, "z_max": max(zs) if zs else None,
            "no_data_samples": len(rows) - len(zs), "rows": rows}


def _bilinear(band: np.ndarray, T, xy: np.ndarray, nodata) -> np.ndarray:
    """Interpolación bilineal entre centros de celda (H24; la celda más cercana erraba 0,25 m en un plano
    al 50 % a 1 m). Si alguna de las 4 celdas no tiene dato, se usa la más cercana; fuera, NaN."""
    a = band.copy()
    if nodata is not None:
        a[a == nodata] = np.nan
    h, w = a.shape
    inv = ~T
    c = inv.a * xy[:, 0] + inv.b * xy[:, 1] + inv.c
    r = inv.d * xy[:, 0] + inv.e * xy[:, 1] + inv.f
    out = np.full(len(xy), np.nan)
    inside = (c >= 0) & (c < w) & (r >= 0) & (r < h)
    cn, rn = np.floor(c).astype(int), np.floor(r).astype(int)
    out[inside] = a[rn[inside], cn[inside]]                       # celda más cercana (contenedora)
    cc, rr = c - 0.5, r - 0.5
    c0, r0 = np.floor(cc).astype(int), np.floor(rr).astype(int)
    ok = inside & (c0 >= 0) & (c0 < w - 1) & (r0 >= 0) & (r0 < h - 1)
    if ok.any():
        fc, fr = (cc - c0)[ok], (rr - r0)[ok]
        q = [a[r0[ok] + i, c0[ok] + j] for i in (0, 1) for j in (0, 1)]
        bil = q[0] * (1 - fc) * (1 - fr) + q[1] * fc * (1 - fr) + q[2] * (1 - fc) * fr + q[3] * fc * fr
        good = np.isfinite(bil)
        idx = np.flatnonzero(ok)[good]
        out[idx] = bil[good]
    return out


def _as_line(value: str | list[list[float]]) -> LineString:
    if isinstance(value, str):
        geom = shapely_wkt.loads(value)
        if geom.geom_type != "LineString":
            raise ToolError("La geometría del perfil debe ser un LINESTRING.")
        return geom
    if len(value) < 2:
        raise ToolError("El perfil necesita al menos dos vértices.")
    return LineString(value)


def _read_aligned(reference: Path, other: Path) -> np.ma.MaskedArray:
    """Remuestrea 'other' a la malla de 'reference'."""
    with rasterio.open(reference) as ref, rasterio.open(other) as src:
        dst = np.full((ref.height, ref.width), np.nan, dtype="float64")
        reproject(
            source=rasterio.band(src, 1), destination=dst,
            src_transform=src.transform, src_crs=src.crs, src_nodata=src.nodata,
            dst_transform=ref.transform, dst_crs=ref.crs or src.crs, dst_nodata=np.nan,
            resampling=Resampling.bilinear)
    return np.ma.masked_invalid(dst)


def _polygon_weights(ds, polygon_wkt: str | None) -> np.ndarray | None:
    """Fracción del área de cada celda dentro del polígono (H50): 1 en las interiores, 0 fuera y, en las que toca su
    contorno, la intersección exacta celda ∩ polígono / área de la celda. Así el volumen y la cobertura usan el área
    real del polígono y no el centro de la celda (con un polígono alineado con las celdas, todas valen 0 o 1)."""
    if not polygon_wkt:
        return None
    geom = shapely_wkt.loads(polygon_wkt)
    if geom.geom_type not in ("Polygon", "MultiPolygon"):
        raise ToolError("El área de cálculo debe ser POLYGON o MULTIPOLYGON.")
    shape, T = (ds.height, ds.width), ds.transform
    touched = ~geometry_mask([mapping(geom)], out_shape=shape, transform=T, all_touched=True)
    edge = rasterize([mapping(geom.boundary)], out_shape=shape, transform=T, all_touched=True, fill=0,
                     default_value=1, dtype="uint8").astype(bool)
    w = (touched & ~edge).astype("float64")
    r, c = np.nonzero(edge)
    if r.size:
        x0, y0 = T.c + c * T.a + r * T.b, T.f + c * T.d + r * T.e
        x1, y1 = x0 + T.a + T.b, y0 + T.d + T.e
        cells = shapely.box(np.minimum(x0, x1), np.minimum(y0, y1), np.maximum(x0, x1), np.maximum(y0, y1))
        area = np.empty(r.size)
        gx0, _, gx1, _ = geom.bounds
        # Cada celda se interseca con el polígono recortado a SU fila (pocos vértices), no con el polígono entero: es la
        # misma área, porque la celda está dentro de la franja, y es mucho más rápido con polígonos de muchos vértices.
        for row in np.unique(r):
            k = np.nonzero(r == row)[0]
            ylo, yhi = sorted((T.f + row * T.e, T.f + (row + 1) * T.e))
            piece = shapely.clip_by_rect(geom, gx0, ylo, gx1, yhi)
            if not piece.is_valid:                        # clip_by_rect no garantiza validez: intersección exacta
                piece = geom.intersection(shapely.box(gx0, ylo, gx1, yhi))
            area[k] = shapely.area(shapely.intersection(cells[k], piece))
        w[r, c] = np.clip(area / abs(T.a * T.e), 0.0, 1.0)
    return w


def volume(surface: Path, base_elevation: float | None = None, base_surface: Path | None = None,
           polygon_wkt: str | None = None, allow_partial: bool = False, fill_nodata: bool = False,
           min_coverage_pct: float = 99.0, unc: dict[str, Any] | None = None,
           perimeter: dict[str, Any] | None = None) -> dict[str, Any]:
    """Corte = material por encima de la referencia; relleno = vacío por debajo.
    El área de cálculo es el polígono o, sin polígono, la huella de datos de la superficie (celdas
    válidas con sus huecos interiores; el exterior sin dato no cuenta).
    Un hueco abierto al borde de la huella no se detecta: en ese caso usa un polígono. Las celdas sin dato de la
    superficie o de la base, y la parte del polígono fuera del ráster, no tienen volumen: si cubren
    más del (100 - min_coverage_pct) % del área, falla (H18), salvo allow_partial (se informa) o
    fill_nodata (se interpolan antes los huecos de las superficies, y se informa). Con polígono, cada celda del borde
    cuenta por la fracción de su área dentro (H50, _polygon_weights).
    unc (H51): {"sources": [uncertainty.Source], "L": alcance o None}; sin él, incertidumbre = «sin incertidumbre».
    perimeter (H68): la base desde el perímetro ya construida (stockpile.build); sustituye a base_elevation y base_surface."""
    if perimeter is None and (base_elevation is None) == (base_surface is None):
        raise ToolError("Indica una sola referencia: base_elevation (cota) o base_surface (ráster).")
    with rasterio.open(surface) as ds:
        top = ds.read(1, masked=True).astype("float64")
        cell = abs(ds.res[0] * ds.res[1])
        dx, dy = abs(ds.res[0]), abs(ds.res[1])
        weights = _polygon_weights(ds, polygon_wkt)
        nodata = ds.nodata if ds.nodata is not None else -9999.0
    if weights is None:
        # Sin polígono, el área de cálculo es la huella de datos: las celdas válidas con sus huecos
        # INTERIORES rellenos. El exterior sin dato de un levantamiento no cuenta; un hueco
        # interior (p. ej. enmascarado por mask_large) sí falta en la cobertura.
        from scipy import ndimage
        aoi = ndimage.binary_fill_holes(~np.ma.getmaskarray(top))
        aoi_type = "huella"
    else:
        aoi, aoi_type = weights > 0, "poligono"
    if not aoi.any():
        raise ToolError("El polígono no cae dentro del ráster (¿mismo CRS?)." if polygon_wkt
                        else "La superficie no tiene celdas con dato.")
    aoi_area = float(shapely_wkt.loads(polygon_wkt).area) if polygon_wkt else float(aoi.sum() * cell)
    if perimeter is not None:
        ref = perimeter["ref"]
        ref_label = f"base desde el perímetro ({perimeter['info']['modelo']})"
    elif base_surface is not None:
        ref = _read_aligned(surface, base_surface)
        ref_label = str(base_surface)
    else:
        ref = np.ma.masked_array(np.full(top.shape, float(base_elevation)))
        ref_label = f"cota {base_elevation}"
    def _area(m):
        """Área de las celdas m del área de cálculo; con polígono, ponderada por la fracción dentro (H50)."""
        return float((m & aoi).sum() * cell) if weights is None else float(weights[m & aoi].sum() * cell)
    gaps = {"surface_nodata_m2": round(_area(np.ma.getmaskarray(top)), 3),
            "base_nodata_m2": round(_area(np.ma.getmaskarray(ref) & ~np.ma.getmaskarray(top)), 3)}
    filled = 0
    if fill_nodata:
        def _fill(a):
            nonlocal filled
            holes = np.ma.getmaskarray(a) & aoi
            if not holes.any():
                return a
            f = np.ma.masked_equal(fill_array(a.filled(nodata), nodata, int(max(a.shape))).astype("float64"), nodata)
            filled += int((holes & ~np.ma.getmaskarray(f)).sum())
            return f
        top, ref = _fill(top), _fill(ref)
    diff = np.ma.masked_where(~aoi, top - ref)
    valid = diff.count()
    if valid == 0:
        raise ToolError("No hay celdas válidas en el área de cálculo.")
    valid_area = valid * cell if weights is None else _area(~np.ma.getmaskarray(diff))
    coverage = 100.0 * valid_area / aoi_area if aoi_area > 0 else 0.0
    report = {"aoi_tipo": aoi_type, "aoi_area_m2": round(aoi_area, 3),
              **({} if weights is None else {"aoi_area_ponderada_m2": round(float(weights.sum() * cell), 3)}),
              "nodata_area_m2": round(max(aoi_area - valid_area, 0.0), 3), "cobertura_pct": round(coverage, 2),
              **gaps, "filled_cells": filled}
    if coverage < min_coverage_pct and not allow_partial:
        raise ToolError(
            f"El volumen solo cubriría el {coverage:.1f} % del área de cálculo ({report['nodata_area_m2']} m² sin dato: "
            f"superficie {gaps['surface_nodata_m2']} m², base {gaps['base_nodata_m2']} m², o polígono fuera del ráster). "
            "Las celdas sin dato no tienen volumen y lo subestimarían. Usa un polígono dentro del área con datos, "
            "fill_nodata=True (interpola los huecos, se declara) o allow_partial=True (volumen parcial, se declara).")
    w = 1.0 if weights is None else weights      # H50: cada celda del borde cuenta por su fracción dentro
    cut = float(np.ma.sum(np.ma.clip(diff, 0, None) * w) * cell)
    fill = float(-np.ma.sum(np.ma.clip(diff, None, 0) * w) * cell)
    warnings = []
    if coverage < min_coverage_pct:
        warnings.append(f"Volumen PARCIAL: solo el {coverage:.1f} % del área tiene datos (allow_partial).")
    if filled:
        warnings.append(f"{filled} celdas sin dato se interpolaron antes de calcular (fill_nodata).")
    if perimeter is not None:
        from . import stockpile
        warnings += stockpile.warnings_for(perimeter["info"], cut, fill)
        return {
            "surface": str(surface), "reference": ref_label,
            "cut_m3": round(cut, 3), "fill_m3": round(fill, 3), "net_m3": round(cut - fill, 3),
            "area_m2": round(valid_area, 3), "cell_m2": round(cell, 4), "coverage": report,
            "warnings": warnings, "base_perimetro": perimeter["info"],
            "note": "Corte: superficie por encima de la base del perímetro. Relleno: por debajo.",
            "incertidumbre": (unc_mod.NO_UNCERTAINTY if unc is None else
                              stockpile.uncertainty(diff, w, cell, dx, dy, unc)),
        }
    return {
        "surface": str(surface), "reference": ref_label,
        "cut_m3": round(cut, 3), "fill_m3": round(fill, 3), "net_m3": round(cut - fill, 3),
        "area_m2": round(valid_area, 3), "cell_m2": round(cell, 4), "coverage": report,
        **({"warnings": warnings} if warnings else {}),
        "note": "Corte: superficie por encima de la referencia. Relleno: por debajo.",
        "incertidumbre": (unc_mod.NO_UNCERTAINTY if unc is None else
                          _volume_uncertainty(diff, w, cell, dx, dy, unc, coverage < min_coverage_pct, filled,
                                              base_elevation is not None)),
    }


def _volume_uncertainty(diff: np.ma.MaskedArray, w, cell: float, dx: float, dy: float, unc: dict[str, Any],
                        partial: bool, filled: int, fixed_base: bool) -> dict[str, Any]:
    """H51: u y U95 del corte (pesos w·[d > 0]), el relleno (w·[d < 0]) y el neto (w), y la zona ambigua
    (|d| < 1,96·σ_celda, con σ_celda² = σ²_sup + σ²_base): ahí la división corte/relleno es lineal solo de forma aproximada."""
    sources, L = unc["sources"], unc.get("L")
    valid = ~np.ma.getmaskarray(diff)
    d = diff.filled(0.0)
    wv = np.where(valid, np.broadcast_to(np.asarray(w, dtype="float64"), d.shape), 0.0)
    w_cut, w_fill = np.where(d > 0, wv, 0.0), np.where(d < 0, wv, 0.0)
    res = unc_mod.header(sources, L)
    if fixed_base:
        res["fuentes"]["base"] = {"fuente": "base_elevation", "tratamiento": "cota fija: exacta (σ = 0)"}
    for name, ww in (("corte", w_cut), ("relleno", w_fill), ("neto", wv)):
        res[name] = unc_mod.volume_u(ww, cell, dx, dy, sources, L)
    sig_cell = float(np.sqrt(sum(s.var_cell for s in sources)))
    amb = valid & (np.abs(d) < unc_mod.K95 * sig_cell)
    a_amb, a_amb_c, a_amb_f = (float(np.sum(wv[m]) * cell) for m in (amb, amb & (d > 0), amb & (d < 0)))
    a_cut, a_fill = float(np.sum(w_cut) * cell), float(np.sum(w_fill) * cell)
    pc = 100.0 * a_amb_c / a_cut if a_cut > 0 else 0.0
    pf = 100.0 * a_amb_f / a_fill if a_fill > 0 else 0.0
    res["zona_ambigua"] = {"criterio": "|d| < 1,96·σ_celda", "sigma_celda_m": unc_mod._num(sig_cell),
                           "umbral_m": unc_mod._num(unc_mod.K95 * sig_cell), "area_m2": round(a_amb, 3),
                           "area_corte_m2": round(a_amb_c, 3), "pct_del_corte": round(pc, 2),
                           "area_relleno_m2": round(a_amb_f, 3), "pct_del_relleno": round(pf, 2)}
    warns = list(unc.get("warnings", []))
    lim = 100.0 * unc_mod.AMBIGUOUS_WARN_FRACTION
    if pc > lim or pf > lim:
        warns.append(f"Zona ambigua grande: {pc:.1f} % del área de corte y {pf:.1f} % del área de relleno tienen "
                     f"|d| < 1,96·σ_celda ({unc_mod.K95 * sig_cell:.3f} m). Ahí no se sabe si es corte o relleno, y la "
                     f"incertidumbre de cada uno es lineal solo de forma aproximada (aviso a partir del {lim:g} %, valor "
                     "de la herramienta).")
    if partial:
        warns.append("Volumen PARCIAL: el área sin dato no entra en el volumen ni en su incertidumbre.")
    if filled:
        warns.append(f"Las {filled} celdas interpoladas (fill_nodata) usan la misma σ que las medidas: es optimista.")
    res["avisos"] = warns
    return res


def difference(surface_new: Path, surface_old: Path, out: Path,
               threshold: float | str = 0.0, unc: dict[str, Any] | None = None) -> dict[str, Any]:
    """Diferencia de superficies (DoD): nueva - antigua, en la malla de la nueva (H25).
    - out: la DoD COMPLETA en todas las celdas comunes (las estables no se borran).
    - Con threshold > 0 (nivel de detección): *_significativo.tif marca con 1 las celdas con
      |cambio| >= threshold; los volúmenes ganados y perdidos solo cuentan esas celdas.
    - Las estadísticas (cambio medio, RMSE, subida y bajada máximas) se calculan sobre TODAS las celdas
      comunes; max_rise >= 0 y max_drop <= 0.
    - unc (H51): {"new": Source, "old": Source, "L": alcance o None}. threshold="lod95" usa como umbral el
      LoD95 = 1,96·√(σ²_nueva + σ²_antigua); con un umbral numérico se respeta y se informa lod95_m al lado."""
    lod = unc_mod.lod95(unc["new"], unc["old"]) if unc is not None else None
    threshold_in = threshold
    if threshold == "lod95":
        if lod is None:
            raise ToolError("threshold=\"lod95\" necesita la σ de las dos superficies (sigma_z_new_m/accuracy_json_new y "
                            "sigma_z_old_m/accuracy_json_old).")
        threshold = lod
    with rasterio.open(surface_new) as ds:
        new = ds.read(1, masked=True).astype("float64")
        profile_ = ds.profile.copy()
        cell = abs(ds.res[0] * ds.res[1])
        dx, dy = abs(ds.res[0]), abs(ds.res[1])
    old = _read_aligned(surface_new, surface_old)
    dod = new - old
    profile_.update(dtype="float32", nodata=-9999.0, count=1, compress="deflate", num_threads="all_cpus")
    with rasterio.open(out, "w", **profile_) as dst:
        dst.write(dod.filled(-9999.0).astype("float32"), 1)
    valid = dod.compressed()
    sig = np.ma.masked_where(np.abs(dod) < threshold, dod) if threshold > 0 else dod
    sv = sig.compressed()
    res = {
        "file": str(out),
        "common_cells": int(valid.size),
        "mean_change": round(float(valid.mean()), 3) if valid.size else None,
        "rmse": round(float(np.sqrt(np.mean(valid ** 2))), 3) if valid.size else None,
        "max_rise": round(max(float(valid.max()), 0.0), 3) if valid.size else None,
        "max_drop": round(min(float(valid.min()), 0.0), 3) if valid.size else None,
        "gain_m3": round(float(sv[sv > 0].sum() * cell), 3),
        "loss_m3": round(float(-sv[sv < 0].sum() * cell), 3),
        "threshold": threshold,
    }
    if threshold > 0:
        sig_path = out.with_name(out.stem + "_significativo.tif")
        mask = np.where(np.ma.getmaskarray(dod), 255, (np.abs(dod.filled(0)) >= threshold).astype("uint8"))
        p2 = {**profile_, "dtype": "uint8", "nodata": 255}
        with rasterio.open(sig_path, "w", **p2) as dst:
            dst.write(mask.astype("uint8"), 1)
        res.update({"significance_raster": str(sig_path), "significant_cells": int(sv.size),
                    "significant_pct": round(100 * sv.size / valid.size, 2) if valid.size else 0.0,
                    "note": "Volúmenes solo con las celdas significativas (|cambio| >= threshold); estadísticas con todas."})
    if unc is None:
        res["incertidumbre"] = unc_mod.NO_UNCERTAINTY
        return res
    sources, L = [unc["new"], unc["old"]], unc.get("L")
    sm = np.ma.getmaskarray(sig)
    s = sig.filled(0.0)
    u = unc_mod.header(sources, L)
    u.update({"lod95_m": unc_mod._num(lod), "umbral": "lod95" if threshold_in == "lod95" else "numerico",
              "threshold_m": unc_mod._num(threshold)})
    for name, m in (("ganancia", ~sm & (s > 0)), ("perdida", ~sm & (s < 0)), ("neto", ~sm)):
        u[name] = unc_mod.volume_u(m.astype("float64"), cell, dx, dy, sources, L)
    warns = list(unc.get("warnings", []))
    if threshold > 0:
        warns.append("La incertidumbre no incluye el sesgo que introduce el propio umbral: los cambios menores que "
                     "él quedan excluidos de los volúmenes.")
    if 0 < threshold < lod and threshold_in != "lod95":
        warns.append(f"El umbral ({threshold:g} m) es menor que el LoD95 ({lod:.3f} m): parte de las celdas "
                     "significativas pueden ser ruido.")
    u["avisos"] = warns
    res["incertidumbre"] = u
    return res
