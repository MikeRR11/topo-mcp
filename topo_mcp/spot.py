"""Cotas puntuales y extremos del MDT (H61 paso 2).

- Rejilla: puntos (i·s, j·s), múltiplos exactos de s en el CRS, dentro del polígono (estrictamente: el contorno no cuenta)
  o, sin él, en las celdas con dato del MDT. La cota es la bilineal de check_accuracy (terrain._bilinear).
- Confianza: banda 1 de *_confianza.tif (distancia al suelo medido) en la celda del punto. Con d > max_ground_dist_m el
  punto se excluye: ahí el MDT es una interpolación lejos del suelo y la cota no se rotula. Sin confianza no se excluye
  nada y se avisa.
- Extremos, en la rejilla del MDT: una celda es cumbre si es el máximo ESTRICTO en el disco de radio R (celdas con el
  centro a ≤ R), el disco está entero dentro del dato y la celda supera en al menos Δh la media del anillo de radio R
  (celdas con el centro a una distancia en (R − res, R]). El fondo, al revés. Una meseta de techo plano no da cumbre.
  Cálculo: un máximo estricto del disco es también máximo del cuadrado inscrito; ese filtro (separable, rápido) da los
  candidatos, y en cada candidato se comprueba la definición exacta sobre el disco.
"""

from __future__ import annotations

import csv
import math
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
import shapely
from osgeo import gdal, ogr, osr
from scipy import ndimage

from . import dxf_civil3d
from .workspace import ToolError

DXF_LAYERS = (("COTA_REJILLA", 7, 18), ("COTA_CUMBRE", 1, 25), ("COTA_FONDO", 5, 25))
LAYER_OF = {"rejilla": "COTA_REJILLA", "cumbre": "COTA_CUMBRE", "fondo": "COTA_FONDO"}
NOISE_K = 10.0                       # aviso si Δh < 10·σ (umbral de la DT, hecho 2)
MAX_POINTS = 5_000_000
NO_CONF = "sin *_confianza.tif no se sabe qué cotas están interpoladas: no se excluye ninguna"
PLATEAU = "una meseta de techo plano no da cumbre (máximo estricto); un fondo plano no da fondo"
RING = "anillo: celdas con el centro a una distancia en (R − res, R] del punto (una celda de ancho)"


def read_dtm(p: Path) -> tuple[np.ndarray, Any, Any]:
    with rasterio.open(p) as ds:
        a = ds.read(1).astype("float64")
        if ds.nodata is not None:
            a[a == ds.nodata] = np.nan
        return a, ds.transform, ds.crs


def grid_points(z: np.ndarray, T, s: float, geom) -> tuple[np.ndarray, np.ndarray]:
    """Puntos (i·s, j·s) dentro del polígono (estricto) o en celdas con dato."""
    h, w = z.shape
    x0, x1 = sorted((T.c, T.c + w * T.a))
    y0, y1 = sorted((T.f, T.f + h * T.e))
    if geom is not None:
        gx0, gy0, gx1, gy1 = geom.bounds
        x0, y0, x1, y1 = max(x0, gx0), max(y0, gy0), min(x1, gx1), min(y1, gy1)
    i0, i1 = math.ceil(x0 / s), math.floor(x1 / s)
    j0, j1 = math.ceil(y0 / s), math.floor(y1 / s)
    n = max(0, i1 - i0 + 1) * max(0, j1 - j0 + 1)
    if n > MAX_POINTS:
        raise ToolError(f"Saldrían ~{n:,} puntos de rejilla: aumenta spacing_m o usa un polígono.")
    if n == 0:
        return np.zeros(0), np.zeros(0)
    ii, jj = np.meshgrid(np.arange(i0, i1 + 1), np.arange(j1, j0 - 1, -1))
    x, y = (ii * s).ravel().astype("float64"), (jj * s).ravel().astype("float64")
    if geom is not None:
        keep = shapely.contains_xy(geom, x, y)
    else:
        inv = ~T
        c = np.floor(inv.a * x + inv.b * y + inv.c).astype(np.int64)
        r = np.floor(inv.d * x + inv.e * y + inv.f).astype(np.int64)
        ok = (c >= 0) & (c < w) & (r >= 0) & (r < h)
        keep = np.zeros(x.size, bool)
        keep[ok] = np.isfinite(z[r[ok], c[ok]])
    return x[keep], y[keep]


def cell_value(path: Path, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Valor de la banda 1 en la celda que contiene cada punto; NaN fuera o sin dato."""
    with rasterio.open(path) as ds:
        a = ds.read(1).astype("float64")
        if ds.nodata is not None:
            a[a == ds.nodata] = np.nan
        T = ds.transform
    inv = ~T
    c = np.floor(inv.a * x + inv.b * y + inv.c).astype(np.int64)
    r = np.floor(inv.d * x + inv.e * y + inv.f).astype(np.int64)
    h, w = a.shape
    ok = (c >= 0) & (c < w) & (r >= 0) & (r < h)
    out = np.full(x.shape, np.nan)
    out[ok] = a[r[ok], c[ok]]
    return out


def extremes(z: np.ndarray, T, R: float, dh: float, kind: str) -> list[tuple[int, int, float, float]]:
    """(fila, columna, cota, Δh) de las cumbres (kind='cumbre') o los fondos ('fondo')."""
    res = abs(T.a)
    a = z if kind == "cumbre" else -z
    valid = np.isfinite(a)
    rr = int(math.floor(R / res + 1e-9))
    if rr < 1:
        raise ToolError(f"extreme_radius_m ({R:g}) debe ser al menos la resolución del MDT ({res:g} m).")
    di, dj = np.mgrid[-rr:rr + 1, -rr:rr + 1]
    dist = np.hypot(di, dj) * res
    disk = dist <= R + 1e-9
    ring = disk & (dist > R - res + 1e-9)
    others = disk.copy()
    others[rr, rr] = False
    k = int(math.floor(R / math.sqrt(2) / res + 1e-9))      # cuadrado inscrito en el disco: (2k + 1)² celdas
    filled = np.where(valid, a, -np.inf)
    mf = ndimage.maximum_filter(filled, size=2 * k + 1, mode="constant", cval=-np.inf)
    cand = valid & (filled == mf)
    h, w = a.shape
    cand[:rr, :] = cand[h - rr:, :] = False                   # el disco tiene que caber en el ráster
    cand[:, :rr] = cand[:, w - rr:] = False
    out = []
    for r, c in zip(*np.nonzero(cand)):
        win = a[r - rr:r + rr + 1, c - rr:c + rr + 1]
        if not np.isfinite(win[disk]).all():                  # disco entero dentro del dato
            continue
        v = win[rr, rr]
        if not v > win[others].max():                          # máximo estricto
            continue
        rel = v - win[ring].mean()
        if rel >= dh:
            out.append((int(r), int(c), float(z[r, c]), float(rel)))
    return out


def write_gpkg(path: Path, crs_wkt: str | None, kept: list[dict], excluded: list[dict]) -> None:
    srs = None
    if crs_wkt:
        srs = osr.SpatialReference(); srs.ImportFromWkt(crs_wkt)
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(str(path))
    for name, rows, extra in (("cotas", kept, ()), ("excluidas", excluded, ("motivo",))):
        lyr = ds.CreateLayer(name, srs, ogr.wkbPoint25D)
        lyr.CreateField(ogr.FieldDefn("z", ogr.OFTReal))
        for f in ("tipo", "etiqueta") + extra:
            lyr.CreateField(ogr.FieldDefn(f, ogr.OFTString))
        lyr.CreateField(ogr.FieldDefn("d_suelo_m", ogr.OFTReal))
        lyr.CreateField(ogr.FieldDefn("relieve_m", ogr.OFTReal))          # cumbres y fondos: Δh frente al anillo
        defn = lyr.GetLayerDefn()
        lyr.StartTransaction()
        for p in rows:
            f = ogr.Feature(defn)
            g = ogr.Geometry(ogr.wkbPoint25D)
            g.AddPoint(p["x"], p["y"], p["z"] if math.isfinite(p["z"]) else 0.0)
            f.SetGeometry(g)
            if math.isfinite(p["z"]):
                f.SetField("z", p["z"])
            f.SetField("tipo", p["tipo"])
            f.SetField("etiqueta", p["etiqueta"])
            if p["d"] is not None and math.isfinite(p["d"]):
                f.SetField("d_suelo_m", p["d"])
            if "dh_m" in p:
                f.SetField("relieve_m", p["dh_m"])
            for e in extra:
                f.SetField(e, p[e])
            lyr.CreateFeature(f)
        lyr.CommitTransaction()
    ds = None


def write_pnezd(path: Path, kept: list[dict]) -> None:
    """PNEZD para Civil 3D, sin cabecera: número, NORTE (y), ESTE (x), cota y descripción; coordenadas y cota con 3 decimales."""
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        for i, p in enumerate(kept, start=1):
            w.writerow([i, f"{p['y']:.3f}", f"{p['x']:.3f}", f"{p['z']:.3f}", p["tipo"]])


def write_dxf(path: Path, crs_wkt: str | None, kept: list[dict], height: float) -> dict[str, int]:
    template = dxf_civil3d.header_template(DXF_LAYERS)
    try:
        srs = None
        if crs_wkt:
            srs = osr.SpatialReference(); srs.ImportFromWkt(crs_wkt)
        ds = ogr.GetDriverByName("DXF").CreateDataSource(str(path), options=[f"HEADER={template}"])
        lyr = ds.CreateLayer("entities", srs, ogr.wkbUnknown)
        defn = lyr.GetLayerDefn()
        for p in kept:
            layer = LAYER_OF[p["tipo"]]
            f = ogr.Feature(defn)
            f.SetGeometry(ogr.CreateGeometryFromWkt(f"POINT Z ({p['x']!r} {p['y']!r} {p['z']!r})"))
            f.SetField("Layer", layer)
            lyr.CreateFeature(f)
            t = ogr.Feature(defn)
            t.SetGeometry(ogr.CreateGeometryFromWkt(f"POINT Z ({p['x'] + 0.5 * height!r} {p['y']!r} {p['z']!r})"))
            t.SetField("Layer", layer)
            t.SetStyleString(dxf_civil3d.label_style(p["etiqueta"], 0.0, height))
            lyr.CreateFeature(t)
        ds = None
    finally:
        gdal.Unlink(template)
    return dxf_civil3d.rewrite_entities(path, text_layers=tuple(LAYER_OF.values()))
