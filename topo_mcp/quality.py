"""Control de calidad del MDT: huecos, confianza de la interpolación, despike y suavizado.

Conceptos:
- Celda medida: contiene al menos un punto de suelo.
- Hueco: grupo conectado de celdas sin suelo dentro de la huella de datos.
  * ocluido_edificacion / ocluido_vegetacion: hay puntos, pero ninguno de suelo (bajo techos o dosel).
  * ocluido_sin_clasificar: hay puntos, pero ninguno de clases 3-6 (falta classify_above_ground);
    se trata como vegetación: no se interpola automáticamente.
  * sin_datos: no hay ningún punto (agua, sombras de escaneo, pérdida de señal).
  * muestreo: celdas vacías solo por la densidad (todas a <= 2 celdas de un punto de suelo y área
    <= fill_max_area). No es una oclusión: se interpola siempre y no se lista como hueco.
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
    4: "ocluido_sin_clasificar",
    5: "muestreo",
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
    """Rejilla anclada a múltiplos de la resolución (H11): la esquina inferior izquierda es
    floor(min/res)·res y la rejilla cubre hasta max. Una tesela de 260000-261000 a 1 m da
    1000 columnas con la esquina en 260000,0 y centros de celda en 260000,5, 260001,5...
    Todos los rásteres de una misma nube (MDT, MDS, CHM, confianza, huecos) comparten rejilla,
    y nubes distintas con la misma extensión coinciden celda a celda."""
    ox, oy = np.floor(minx / res) * res, np.floor(miny / res) * res
    width = max(1, int(np.ceil((maxx - ox) / res - 1e-9)))
    height = max(1, int(np.ceil((maxy - oy) / res - 1e-9)))
    transform = rasterio.transform.from_origin(ox, oy + height * res, res, res)
    return transform, width, height


def pdal_grid(minx: float, miny: float, maxx: float, maxy: float, res: float) -> dict:
    """Opciones de filters.faceraster / writers.gdal para la rejilla de grid_from_bounds.
    En PDAL, origin_x/origin_y son la esquina inferior izquierda (comprobado con PDAL 2.10)."""
    transform, width, height = grid_from_bounds(minx, miny, maxx, maxy, res)
    return {"origin_x": float(transform.c), "origin_y": float(transform.f - height * res),
            "width": width, "height": height}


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
    # Tablas por hueco (índice = etiqueta): todo vectorizado. Recorrer el ráster una vez por hueco
    # era O(huecos × celdas) y tardaba minutos en nubes reales con decenas de miles de huecos.
    cause_k = np.zeros(n + 1, dtype=np.uint8)
    act_k = np.zeros(n + 1, dtype=np.uint8)
    gaps: list[dict[str, Any]] = []
    sampling = 0
    if n:
        idx = np.arange(1, n + 1)
        cells = np.bincount(labels.ravel(), minlength=n + 1)[1:].astype(float)
        with_pts = np.bincount(labels.ravel(), weights=(allpts > 0).ravel(), minlength=n + 1)[1:]
        bld = np.bincount(labels.ravel(), weights=building.ravel(), minlength=n + 1)[1:]
        vg = np.bincount(labels.ravel(), weights=veg.ravel(), minlength=n + 1)[1:]
        maxd = ndimage.maximum(dist, labels, idx)
        area = cells * res * res

        # Edificación solo con puntos de clase 6; sin clases 3-6 no se sabe qué ocluye.
        occluded = with_pts / cells >= 0.5
        c = np.where(occluded, np.where((bld > 0) & (bld >= vg), 1, np.where(vg > 0, 2, 4)), 3)
        # Muestreo: celdas vacías solo por la densidad (todas a <= 2 celdas de un punto de suelo).
        # No son oclusiones; se interpolan siempre y no se listan una por una.
        samp = (maxd <= 2 * res + 1e-9) & (area <= fill_max_area)
        c = np.where(samp, 5, c)
        if void_policy == "interpolate_all":
            a = np.ones(n, dtype=np.uint8)
        elif void_policy == "mask_all":
            a = np.where(samp, 1, 2)
        else:
            a = np.where(samp | (area <= fill_max_area) | (maxd <= max_interp_dist) | (c == 1), 1, 2)
        cause_k[1:], act_k[1:] = c, a
        sampling = int(samp.sum())

        # Detalle solo de los huecos reales (no de muestreo)
        real = np.flatnonzero(~samp)
        if real.size:
            centers = ndimage.center_of_mass(np.ones_like(labels), labels, idx[real])
            for j, (r, cl) in zip(real, centers):
                x = transform.c + (cl + 0.5) * transform.a
                y = transform.f + (r + 0.5) * transform.e
                gaps.append({"id": int(idx[j]), "area_m2": round(float(area[j]), 1),
                             "cause": CAUSE_LABELS[int(c[j])], "max_interp_dist_m": round(float(maxd[j]), 2),
                             "action": ACTION_LABELS[int(a[j])], "center": [round(x, 2), round(y, 2)]})
    cause = cause_k[labels]
    action = act_k[labels]
    action[~footprint] = 2
    inside = footprint.sum()
    stats = {
        "cells_in_footprint": int(inside),
        "measured_pct": round(100 * float(measured[footprint].mean()), 2) if inside else 0,
        "interpolated_pct": round(100 * float((action[footprint] == 1).mean()), 2) if inside else 0,
        "masked_pct": round(100 * float((action[footprint] == 2).mean()), 2) if inside else 0,
        "sampling_gaps": sampling,
        "sampling_pct": round(100 * float((cause[footprint] == 5).mean()), 2) if inside else 0,
        "gaps_total": len(gaps),
        "gaps_significant": sum(1 for g in gaps if g["area_m2"] > fill_max_area or g["action"] == "enmascarado"),
        "gaps_small_interpolated": sum(1 for g in gaps if g["area_m2"] <= fill_max_area and g["action"] == "interpolado"),
        "gaps_by_cause": {lbl: sum(1 for g in gaps if g["cause"] == lbl)
                          for k, lbl in CAUSE_LABELS.items() if k != 5},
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
               "dtype": dtype, "crs": crs, "transform": transform, "compress": "deflate", "num_threads": "all_cpus",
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
    # Solo los huecos listados (los de muestreo se omiten: serían miles de polígonos sin interés)
    keep = np.zeros(int(labels.max()) + 1, dtype=bool)
    keep[[g["id"] for g in gaps]] = True
    band.WriteArray(np.where(keep[labels], labels, 0).astype(np.int32))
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
