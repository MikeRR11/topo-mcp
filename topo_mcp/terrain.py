"""Operaciones sobre superficies ráster: relleno de huecos, curvas de nivel,
perfiles, volúmenes y diferencias entre superficies."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from osgeo import gdal, ogr, osr
from rasterio.features import geometry_mask
from rasterio.warp import Resampling, reproject
from shapely import wkt as shapely_wkt
from shapely.geometry import LineString, mapping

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
             min_closed_length: float = 0.0, max_change: float | None = None) -> dict[str, Any]:
    """smooth_sigma_px: suavizado gaussiano del MDT (en celdas) solo para generar las curvas;
    el MDT en disco no cambia. min_closed_length: descarta bucles cerrados más cortos (m),
    típicos de rugosidad o micro-relieve que no aporta a la cartografía."""
    if interval <= 0:
        raise ToolError("El intervalo debe ser positivo.")
    if smooth_sigma_px < 0 or min_closed_length < 0:
        raise ToolError("smooth_sigma_px y min_closed_length no pueden ser negativos.")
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
    dst = drv.CreateDataSource(str(out))
    if drv_name == "DXF":
        dst_layer = dst.CreateLayer("entities", srs, ogr.wkbLineString25D)
    else:
        dst_layer = dst.CreateLayer("curvas", srs, ogr.wkbLineString25D)
        dst_layer.CreateField(ogr.FieldDefn("ELEV", ogr.OFTReal))
        f = ogr.FieldDefn("TIPO", ogr.OFTString)
        f.SetWidth(12)
        dst_layer.CreateField(f)
    n = n_index = dropped = 0
    layer.ResetReading()
    for feat in layer:
        geom = feat.GetGeometryRef()
        if min_closed_length > 0 and geom.GetPointCount() > 2:
            first, last = geom.GetPoint_2D(0), geom.GetPoint_2D(geom.GetPointCount() - 1)
            closed = abs(first[0] - last[0]) < 1e-6 and abs(first[1] - last[1]) < 1e-6
            if closed and geom.Length() < min_closed_length:
                dropped += 1
                continue
        elev = feat.GetField("ELEV")
        k = round((elev - base) / interval)
        is_index = index_every > 0 and k % index_every == 0
        out_feat = ogr.Feature(dst_layer.GetLayerDefn())
        out_feat.SetGeometry(geom.Clone())
        if drv_name == "DXF":
            out_feat.SetField("Layer", "CURVA_MAESTRA" if is_index else "CURVA_INTERMEDIA")
        else:
            out_feat.SetField("ELEV", elev)
            out_feat.SetField("TIPO", "maestra" if is_index else "intermedia")
        dst_layer.CreateFeature(out_feat)
        n += 1
        n_index += int(is_index)
    dst = None
    return {"file": str(out), "contours": n, "index_contours": n_index,
            "dropped_small_loops": dropped, "smooth_sigma_px": smooth_sigma_px, **smooth_stats,
            "interval": interval, "z_range": [round(zmin, 3), round(zmax, 3)]}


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


def _polygon_mask(ds, polygon_wkt: str | None) -> np.ndarray | None:
    if not polygon_wkt:
        return None
    geom = shapely_wkt.loads(polygon_wkt)
    if geom.geom_type not in ("Polygon", "MultiPolygon"):
        raise ToolError("El área de cálculo debe ser POLYGON o MULTIPOLYGON.")
    # True = fuera del polígono
    return geometry_mask([mapping(geom)], out_shape=(ds.height, ds.width), transform=ds.transform)


def volume(surface: Path, base_elevation: float | None = None, base_surface: Path | None = None,
           polygon_wkt: str | None = None, allow_partial: bool = False, fill_nodata: bool = False,
           min_coverage_pct: float = 99.0) -> dict[str, Any]:
    """Corte = material por encima de la referencia; relleno = vacío por debajo.
    El área de cálculo es el polígono o, sin polígono, la huella de datos de la superficie (celdas
    válidas con sus huecos interiores; el exterior sin dato no cuenta).
    Un hueco abierto al borde de la huella no se detecta: en ese caso usa un polígono. Las celdas sin dato de la
    superficie o de la base, y la parte del polígono fuera del ráster, no tienen volumen: si cubren
    más del (100 - min_coverage_pct) % del área, falla (H18), salvo allow_partial (se informa) o
    fill_nodata (se interpolan antes los huecos de las superficies, y se informa)."""
    if (base_elevation is None) == (base_surface is None):
        raise ToolError("Indica una sola referencia: base_elevation (cota) o base_surface (ráster).")
    with rasterio.open(surface) as ds:
        top = ds.read(1, masked=True).astype("float64")
        cell = abs(ds.res[0] * ds.res[1])
        outside = _polygon_mask(ds, polygon_wkt)
        nodata = ds.nodata if ds.nodata is not None else -9999.0
    if outside is None:
        # Sin polígono, el área de cálculo es la huella de datos: las celdas válidas con sus huecos
        # INTERIORES rellenos. El exterior sin dato de un levantamiento no cuenta; un hueco
        # interior (p. ej. enmascarado por mask_large) sí falta en la cobertura.
        from scipy import ndimage
        aoi = ndimage.binary_fill_holes(~np.ma.getmaskarray(top))
        aoi_type = "huella"
    else:
        aoi, aoi_type = ~outside, "poligono"
    if not aoi.any():
        raise ToolError("El polígono no cae dentro del ráster (¿mismo CRS?)." if polygon_wkt
                        else "La superficie no tiene celdas con dato.")
    aoi_area = float(shapely_wkt.loads(polygon_wkt).area) if polygon_wkt else float(aoi.sum() * cell)
    if base_surface is not None:
        ref = _read_aligned(surface, base_surface)
        ref_label = str(base_surface)
    else:
        ref = np.ma.masked_array(np.full(top.shape, float(base_elevation)))
        ref_label = f"cota {base_elevation}"
    gaps = {"surface_nodata_m2": round(float((np.ma.getmaskarray(top) & aoi).sum() * cell), 3),
            "base_nodata_m2": round(float((np.ma.getmaskarray(ref) & ~np.ma.getmaskarray(top) & aoi).sum() * cell), 3)}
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
    valid_area = valid * cell
    coverage = 100.0 * valid_area / aoi_area if aoi_area > 0 else 0.0
    report = {"aoi_tipo": aoi_type, "aoi_area_m2": round(aoi_area, 3),
              "nodata_area_m2": round(max(aoi_area - valid_area, 0.0), 3), "cobertura_pct": round(coverage, 2),
              **gaps, "filled_cells": filled}
    if coverage < min_coverage_pct and not allow_partial:
        raise ToolError(
            f"El volumen solo cubriría el {coverage:.1f} % del área de cálculo ({report['nodata_area_m2']} m² sin dato: "
            f"superficie {gaps['surface_nodata_m2']} m², base {gaps['base_nodata_m2']} m², o polígono fuera del ráster). "
            "Las celdas sin dato no tienen volumen y lo subestimarían. Usa un polígono dentro del área con datos, "
            "fill_nodata=True (interpola los huecos, se declara) o allow_partial=True (volumen parcial, se declara).")
    cut = float(np.ma.sum(np.ma.clip(diff, 0, None)) * cell)
    fill = float(-np.ma.sum(np.ma.clip(diff, None, 0)) * cell)
    warnings = []
    if coverage < min_coverage_pct:
        warnings.append(f"Volumen PARCIAL: solo el {coverage:.1f} % del área tiene datos (allow_partial).")
    if filled:
        warnings.append(f"{filled} celdas sin dato se interpolaron antes de calcular (fill_nodata).")
    return {
        "surface": str(surface), "reference": ref_label,
        "cut_m3": round(cut, 3), "fill_m3": round(fill, 3), "net_m3": round(cut - fill, 3),
        "area_m2": round(valid_area, 3), "cell_m2": round(cell, 4), "coverage": report,
        **({"warnings": warnings} if warnings else {}),
        "note": "Corte: superficie por encima de la referencia. Relleno: por debajo.",
    }


def difference(surface_new: Path, surface_old: Path, out: Path,
               threshold: float = 0.0) -> dict[str, Any]:
    """Diferencia de superficies (DoD): nueva - antigua, en la malla de la nueva (H25).
    - out: la DoD COMPLETA en todas las celdas comunes (las estables no se borran).
    - Con threshold > 0 (nivel de detección): *_significativo.tif marca con 1 las celdas con
      |cambio| >= threshold; los volúmenes ganados y perdidos solo cuentan esas celdas.
    - Las estadísticas (cambio medio, RMSE, subida y bajada máximas) se calculan sobre TODAS las celdas
      comunes; max_rise >= 0 y max_drop <= 0."""
    with rasterio.open(surface_new) as ds:
        new = ds.read(1, masked=True).astype("float64")
        profile_ = ds.profile.copy()
        cell = abs(ds.res[0] * ds.res[1])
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
    return res
