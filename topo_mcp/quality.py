"""Control de calidad del MDT: huecos, confianza de la interpolación, despike y suavizado.

Conceptos:
- Celda medida: contiene al menos un punto de suelo.
- Hueco: grupo conectado de celdas sin suelo dentro de la huella de datos.
  * ocluido_edificacion / ocluido_vegetacion: hay puntos, pero ninguno de suelo (bajo techos o dosel).
  * sin_datos: no hay ningún punto (agua, sombras de escaneo, pérdida de señal).
- Distancia de interpolación: distancia de cada celda al punto de suelo más cercano. Es la medida
  de confianza del MDT: cuanto mayor, más "inventada" está la cota.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pdal
import rasterio
from osgeo import gdal, ogr, osr
from scipy import ndimage

from .pdal_engine import reader_for
from .workspace import ToolError

gdal.UseExceptions()

CAUSE_LABELS = {
    1: "ocluido_edificacion",
    2: "ocluido_vegetacion",
    3: "sin_datos",
}
ACTION_LABELS = {0: "medido", 1: "interpolado", 2: "enmascarado"}


# --------------------------------------------------------------------------- rejillas

def _points_xy_class(cloud: Path) -> np.ndarray:
    pipe = pdal.Pipeline(json.dumps([reader_for(cloud)]))
    pipe.execute()
    a = pipe.arrays[0]
    keep = (a["Classification"] != 7) & (a["Classification"] != 18)
    return a[keep]


def grid_of_raster(path: Path):
    with rasterio.open(path) as ds:
        return ds.transform, ds.width, ds.height, ds.crs


def grid_from_bounds(minx: float, miny: float, maxx: float, maxy: float, res: float):
    width = int(np.floor((maxx - minx) / res)) + 1
    height = int(np.floor((maxy - miny) / res)) + 1
    transform = rasterio.transform.from_origin(minx, miny + height * res, res, res)
    return transform, width, height


def _bin(a: np.ndarray, transform, width: int, height: int, mask: np.ndarray | None = None) -> np.ndarray:
    x, y = a["X"], a["Y"]
    if mask is not None:
        x, y = x[mask], y[mask]
    col = np.floor((x - transform.c) / transform.a).astype(np.int64)
    row = np.floor((y - transform.f) / transform.e).astype(np.int64)
    ok = (col >= 0) & (col < width) & (row >= 0) & (row < height)
    counts = np.zeros((height, width), dtype=np.int32)
    np.add.at(counts, (row[ok], col[ok]), 1)
    return counts


def analyze(cloud: Path, transform, width: int, height: int,
            fill_max_area: float, max_interp_dist: float,
            void_policy: str = "mask_large") -> dict[str, Any]:
    """Calcula medida/hueco/causa/acción por celda en la rejilla indicada."""
    if void_policy not in ("mask_large", "interpolate_all", "mask_all"):
        raise ToolError("void_policy debe ser mask_large, interpolate_all o mask_all.")
    res = abs(transform.a)
    pts = _points_xy_class(cloud)
    cls = pts["Classification"]
    ground = _bin(pts, transform, width, height, cls == 2)
    if ground.sum() == 0:
        raise ToolError("La nube no tiene puntos de suelo (clase 2). Ejecuta classify_ground primero.")
    allpts = _bin(pts, transform, width, height)
    building = _bin(pts, transform, width, height, cls == 6)
    veg = _bin(pts, transform, width, height, (cls >= 3) & (cls <= 5))

    # Huella: zona con datos, cerrando los huecos internos (los huecos son internos por definición).
    # border_value=1 en la erosión: el cierre no debe recortar el perímetro del levantamiento.
    st = np.ones((3, 3))
    has_data = ndimage.binary_erosion(ndimage.binary_dilation(allpts > 0, st, iterations=2),
                                      st, iterations=2, border_value=1)
    footprint = ndimage.binary_fill_holes(has_data)

    measured = ground > 0
    dist = ndimage.distance_transform_edt(~measured) * res  # m al centro de celda con suelo

    gap_mask = footprint & ~measured
    labels, n = ndimage.label(gap_mask, structure=np.ones((3, 3)))
    cause = np.zeros(labels.shape, dtype=np.uint8)
    action = np.zeros(labels.shape, dtype=np.uint8)
    action[~footprint] = 2
    gaps: list[dict[str, Any]] = []
    if n:
        idx = np.arange(1, n + 1)
        cells = ndimage.sum_labels(np.ones_like(labels), labels, idx)
        with_pts = ndimage.sum_labels(allpts > 0, labels, idx)
        bld = ndimage.sum_labels(building, labels, idx)
        vg = ndimage.sum_labels(veg, labels, idx)
        maxd = ndimage.maximum(dist, labels, idx)
        centers = ndimage.center_of_mass(np.ones_like(labels), labels, idx)
        for i, k in enumerate(idx):
            area = float(cells[i] * res * res)
            if with_pts[i] / cells[i] >= 0.5:
                c = 1 if bld[i] >= vg[i] else 2
            else:
                c = 3
            if void_policy == "interpolate_all":
                act = 1
            elif void_policy == "mask_all":
                act = 2
            else:
                act = 1 if (area <= fill_max_area or maxd[i] <= max_interp_dist or c == 1) else 2
            sel = labels == k
            cause[sel] = c
            action[sel] = act
            r, cl = centers[i]
            x = transform.c + (cl + 0.5) * transform.a
            y = transform.f + (r + 0.5) * transform.e
            gaps.append({"id": int(k), "area_m2": round(area, 1), "cause": CAUSE_LABELS[c],
                         "max_interp_dist_m": round(float(maxd[i]), 2),
                         "action": ACTION_LABELS[act], "center": [round(x, 2), round(y, 2)]})
    inside = footprint.sum()
    stats = {
        "cells_in_footprint": int(inside),
        "measured_pct": round(100 * float(measured[footprint].mean()), 2) if inside else 0,
        "interpolated_pct": round(100 * float((action[footprint] == 1).mean()), 2) if inside else 0,
        "masked_pct": round(100 * float((action[footprint] == 2).mean()), 2) if inside else 0,
        "gaps_total": len(gaps),
        "gaps_significant": sum(1 for g in gaps if g["area_m2"] > fill_max_area or g["action"] == "enmascarado"),
        "gaps_small_interpolated": sum(1 for g in gaps if g["area_m2"] <= fill_max_area and g["action"] == "interpolado"),
        "gaps_by_cause": {lbl: sum(1 for g in gaps if g["cause"] == lbl) for lbl in CAUSE_LABELS.values()},
        "largest_gaps": sorted(gaps, key=lambda g: -g["area_m2"])[:10],
        "mean_ground_pts_per_cell": round(float(ground[measured].mean()), 2),
        "max_interp_dist_m": round(float(dist[footprint].max()), 2) if inside else 0,
    }
    return {"stats": stats, "gaps": gaps, "labels": labels, "cause": cause, "action": action,
            "dist": dist, "footprint": footprint, "measured": measured, "ground_count": ground}


# --------------------------------------------------------------------------- escritura

def write_raster(path: Path, arr: np.ndarray, transform, crs, nodata: float | None = -9999.0,
                 dtype: str = "float32") -> Path:
    profile = {"driver": "GTiff", "height": arr.shape[0], "width": arr.shape[1], "count": 1,
               "dtype": dtype, "crs": crs, "transform": transform, "compress": "deflate",
               "tiled": True}
    if nodata is not None:
        profile["nodata"] = nodata
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(arr.astype(dtype), 1)
    return path


def write_gaps_vector(path: Path, labels: np.ndarray, gaps: list[dict], transform, crs_wkt: str | None) -> Path:
    """Polígonos de huecos con atributos (área, causa, distancia máxima, acción)."""
    h, w = labels.shape
    mem = gdal.GetDriverByName("MEM").Create("", w, h, 1, gdal.GDT_Int32)
    mem.SetGeoTransform(transform.to_gdal())
    if crs_wkt:
        mem.SetProjection(crs_wkt)
    band = mem.GetRasterBand(1)
    band.WriteArray(labels.astype(np.int32))
    band.SetNoDataValue(0)

    srs = osr.SpatialReference()
    if crs_wkt:
        srs.ImportFromWkt(crs_wkt)
    drv = ogr.GetDriverByName("GPKG")
    ds = drv.CreateDataSource(str(path))
    layer = ds.CreateLayer("huecos", srs, ogr.wkbPolygon)
    layer.CreateField(ogr.FieldDefn("gap_id", ogr.OFTInteger))
    gdal.Polygonize(band, band, layer, 0, [])
    info = {g["id"]: g for g in gaps}
    for name, typ in (("area_m2", ogr.OFTReal), ("causa", ogr.OFTString),
                      ("dist_max_m", ogr.OFTReal), ("accion", ogr.OFTString)):
        layer.CreateField(ogr.FieldDefn(name, typ))
    layer.ResetReading()
    feats = list(layer)
    for f in feats:
        g = info.get(f.GetField("gap_id"))
        if g:
            f.SetField("area_m2", g["area_m2"])
            f.SetField("causa", g["cause"])
            f.SetField("dist_max_m", g["max_interp_dist_m"])
            f.SetField("accion", g["action"])
            layer.SetFeature(f)
    ds = None
    return path


# --------------------------------------------------------------------------- refinamiento

def _nan_filter(arr: np.ndarray, valid: np.ndarray, kind: str, size: float) -> np.ndarray:
    if kind == "gaussian":
        num = ndimage.gaussian_filter(np.where(valid, arr, 0.0), size, mode="nearest")
        den = ndimage.gaussian_filter(valid.astype(float), size, mode="nearest")
        with np.errstate(invalid="ignore", divide="ignore"):
            return np.where(den > 0, num / den, arr)
    if kind == "median":
        k = max(3, int(size) | 1)
        # Rellena sin-dato con el vecino válido más cercano y usa el filtro en C (rápido en MDT grandes).
        idx = ndimage.distance_transform_edt(~valid, return_distances=False, return_indices=True)
        filled = arr[tuple(idx)]
        return ndimage.median_filter(filled, size=k, mode="nearest")
    raise ToolError("Filtro desconocido.")


def refine(dtm: Path, out: Path, despike_threshold: float, despike_window: int,
           smooth: str, sigma: float, max_change: float | None) -> dict[str, Any]:
    with rasterio.open(dtm) as ds:
        z = ds.read(1).astype("float64")
        nodata = ds.nodata
        transform, crs = ds.transform, ds.crs
    valid = np.isfinite(z) if nodata is None else (z != nodata) & np.isfinite(z)
    if not valid.any():
        raise ToolError("El MDT no tiene celdas válidas.")
    orig = z.copy()
    report: dict[str, Any] = {}

    if despike_threshold and despike_threshold > 0:
        win = max(3, int(despike_window) | 1)
        med = _nan_filter(z, valid, "median", win)
        resid = z - med
        spikes = valid & (resid > despike_threshold)
        pits = valid & (resid < -despike_threshold)
        z = np.where(spikes | pits, med, z)
        report["despike"] = {"window_px": win, "threshold_m": despike_threshold,
                             "spikes_removed": int(spikes.sum()), "pits_removed": int(pits.sum())}

    if smooth != "none":
        sm = _nan_filter(z, valid, smooth, sigma)
        if max_change is not None and max_change > 0:
            sm = z + np.clip(sm - z, -max_change, max_change)
        z = np.where(valid, sm, z)
        report["smooth"] = {"method": smooth, "size": sigma, "max_change_m": max_change}

    diff = np.where(valid, z - orig, 0.0)
    out_arr = np.where(valid, z, nodata if nodata is not None else np.nan)
    write_raster(out, out_arr, transform, crs, nodata=nodata)
    changed = valid & (np.abs(diff) > 1e-4)
    report.update({
        "file": str(out),
        "cells_changed": int(changed.sum()),
        "cells_changed_pct": round(100 * float(changed[valid].mean()), 2),
        "rms_change_m": round(float(np.sqrt(np.mean(diff[valid] ** 2))), 4),
        "max_raise_m": round(float(diff.max()), 3),
        "max_lower_m": round(float(diff.min()), 3),
    })
    return {"report": report, "diff": np.where(valid, diff, np.nan), "transform": transform, "crs": crs}
