"""Derivadas del MDT y clases de pendiente (H61 paso 1).

- Algoritmo: gdal.DEMProcessing con Horn, sin computeEdges (el borde y las celdas con algún vecino sin dato quedan sin
  dato). Pendiente, orientación y sombreado son los de gdaldem al bit.
- Orientación: la convención de gdaldem: azimut de la máxima pendiente DESCENDENTE, desde el norte, en sentido horario, en
  [0, 360). Un plano que sube hacia el este da 270°. Con pendiente por debajo del umbral de llano (el P95 del suelo de
  ruido si hay σ; 0 si no), orientación indefinida (sin dato).
- Suelo de ruido: con ruido iid σ en las cotas, Horn da en cada componente del gradiente σ_g = √12/8·σ/res = 0,433·σ/res; un
  terreno llano parece inclinado, con media σ_g·√(π/2) y P95 2,448·σ_g (Rayleigh). Con ruido correlacionado es menor: cota
  conservadora.
- analysis_cell_m: el MDT se agrega antes por la media de bloques k×k (un bloque sin todos sus valores queda sin dato),
  en una rejilla alineada con la original; el suelo de ruido usa σ/k y res·k.
- Clases de pendiente: cortes del usuario (no hay clases normativas por defecto), intervalos [0, c₁), [c₁, c₂), …,
  [cₙ, ∞); ráster uint8 (0 = sin dato), tabla de áreas con las fracciones de H50 y polígonos en GPKG.
"""

from __future__ import annotations

import csv
import math
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from osgeo import gdal, ogr, osr

from .workspace import ToolError

PRODUCTS = ("pendiente", "orientacion", "sombreado")
UNITS = ("pct", "deg")
NODATA = -9999.0
SIGMA_G = math.sqrt(12) / 8                  # 0,433
MEAN_K = math.sqrt(math.pi / 2)              # media de una Rayleigh / σ
P95_K = math.sqrt(-2 * math.log(0.05))       # 2,448
ASPECT_CONV = ("azimut de la máxima pendiente descendente, desde el norte y en sentido horario, en [0, 360) (convención de "
               "gdaldem): un plano que sube hacia el este da 270°")
HILLSHADE_LABEL = "producto visual, sin valor métrico"
NO_NOISE = "suelo de ruido desconocido: no se dio sigma_z_m ni accuracy_json"


def _to_units(g: float, units: str) -> float:
    """Pendiente desde el módulo del gradiente (m/m)."""
    return 100.0 * g if units == "pct" else math.degrees(math.atan(g))


def noise_floor(sigma: float | None, res: float, units: str) -> dict[str, Any] | None:
    if sigma is None:
        return None
    sg = SIGMA_G * sigma / res
    return {"sigma_m": sigma, "resolucion_m": res, "sigma_g_m_m": sg,
            "media_llano": _to_units(sg * MEAN_K, units), "p95_llano": _to_units(P95_K * sg, units), "unidades": units,
            "supuesto": "ruido iid en las cotas; con ruido correlacionado el suelo es menor (cota conservadora)",
            "formulas": "σ_g = √12/8·σ/res = 0,433·σ/res; media σ_g·√(π/2); P95 √(−2·ln 0,05)·σ_g = 2,448·σ_g"}


def aggregate(src: Path, k: int, dst: Path) -> None:
    """Media de bloques k×k en una rejilla alineada con la original; un bloque incompleto (o fuera) queda sin dato."""
    with rasterio.open(src) as ds:
        a = ds.read(1).astype("float64")
        nod = ds.nodata
        T, prof = ds.transform, ds.profile.copy()
    valid = np.isfinite(a) if nod is None else (a != nod) & np.isfinite(a)
    h, w = a.shape
    H, W = -(-h // k), -(-w // k)
    pa = np.zeros((H * k, W * k)); pv = np.zeros((H * k, W * k), bool)
    pa[:h, :w] = np.where(valid, a, 0.0); pv[:h, :w] = valid
    s = pa.reshape(H, k, W, k).sum(axis=(1, 3))
    n = pv.reshape(H, k, W, k).sum(axis=(1, 3))
    out = np.where(n == k * k, s / (k * k), NODATA)
    prof = {kk: v for kk, v in prof.items() if kk not in ("blockxsize", "blockysize", "tiled", "interleave")}
    prof.update(height=H, width=W, transform=T @ rasterio.Affine.scale(k, k), dtype="float64", nodata=NODATA, count=1)
    with rasterio.open(dst, "w", **prof) as d:
        d.write(out, 1)


def dem(src: Path, dst: Path, mode: str, units: str = "pct", azimuth: float = 315.0, altitude: float = 45.0) -> None:
    """gdal.DEMProcessing con Horn, sin computeEdges."""
    kw: dict[str, Any] = {"alg": "Horn", "computeEdges": False, "format": "GTiff", "creationOptions": ["COMPRESS=DEFLATE"]}
    if mode == "slope":
        kw["slopeFormat"] = "percent" if units == "pct" else "degree"
    elif mode == "hillshade":
        kw.update(azimuth=azimuth, altitude=altitude)
    ds = gdal.DEMProcessing(str(dst), str(src), mode, **kw)
    if ds is None:
        raise ToolError(f"gdal.DEMProcessing ({mode}) falló sobre {src.name}.")
    ds = None


def read(p: Path) -> tuple[np.ndarray, Any, float | None]:
    with rasterio.open(p) as ds:
        return ds.read(1), ds.transform, ds.nodata


def check_classes(cuts: list[float] | None, units: str) -> list[float] | None:
    if cuts is None:
        return None
    c = [float(v) for v in cuts]
    if not c:
        raise ToolError("slope_classes no puede estar vacía.")
    if any(not math.isfinite(v) or v <= 0 for v in c):
        raise ToolError("slope_classes: cada corte debe ser un número > 0 (la primera clase empieza en 0).")
    if any(b <= a for a, b in zip(c, c[1:])):
        raise ToolError("slope_classes debe ser una lista estrictamente creciente de cortes.")
    if len(c) > 250:
        raise ToolError("slope_classes admite hasta 250 cortes.")
    if units == "deg" and c[-1] >= 90:
        raise ToolError("Con slope_units='deg', los cortes deben ser < 90.")
    return c


def classify(slope: np.ndarray, valid: np.ndarray, cuts: list[float]) -> np.ndarray:
    """Clase 1 = [0, c₁), 2 = [c₁, c₂), …, n + 1 = [cₙ, ∞); 0 = sin dato."""
    cls = np.searchsorted(np.asarray(cuts), slope, side="right").astype("int64") + 1
    return np.where(valid, cls, 0).astype("uint8")


def class_table(cls: np.ndarray, cuts: list[float], T, ds_for_weights, polygon_wkt: str | None,
                footprint: np.ndarray, units: str) -> dict[str, Any]:
    from .terrain import _polygon_weights
    cell = abs(T.a * T.e)
    if polygon_wkt:
        w = _polygon_weights(ds_for_weights, polygon_wkt)
        area_type = "poligono"
    else:
        w = footprint.astype("float64")
        area_type = "huella con dato"
    total = float(w.sum() * cell)
    edges = [0.0] + cuts + [None]
    rows = []
    for i in range(len(cuts) + 1):
        a = float(w[cls == i + 1].sum() * cell)
        rows.append({"clase": i + 1, "desde": edges[i], "hasta": edges[i + 1], "area_m2": a,
                     "pct": 100.0 * a / total if total > 0 else None})
    nod = float(w[cls == 0].sum() * cell)
    return {"area": area_type, "area_total_m2": total, "unidades": units, "intervalos": "[c_i, c_{i+1}), el último abierto",
            "clases": rows, "sin_dato_m2": nod, "sin_dato_pct": 100.0 * nod / total if total > 0 else None}


def write_classes(path: Path, cls: np.ndarray, ref: Path) -> None:
    with rasterio.open(ref) as ds:
        prof = {k: v for k, v in ds.profile.items() if k not in ("blockxsize", "blockysize", "tiled", "interleave")}
    prof.update(dtype="uint8", nodata=0, count=1, compress="deflate")
    with rasterio.open(path, "w", **prof) as d:
        d.write(cls, 1)


def _memory_driver():
    """Controlador vectorial en memoria: «MEM» (GDAL ≥ 3.11, donde «Memory» está obsoleto) o «Memory» en versiones
    anteriores."""
    d = ogr.GetDriverByName("MEM")
    if d is not None and d.GetMetadataItem("DCAP_VECTOR") == "YES":
        return d
    return ogr.GetDriverByName("Memory")


def polygonize(cls_tif: Path, gpkg: Path, cuts: list[float], units: str) -> int:
    src = gdal.Open(str(cls_tif))
    band = src.GetRasterBand(1)
    srs = None
    if src.GetProjection():
        srs = osr.SpatialReference(); srs.ImportFromWkt(src.GetProjection())
    # Polygonize a una capa en memoria y una sola transacción en el GPKG: escribir decenas de miles de polígonos de uno en
    # uno en un GPKG (una transacción por polígono) costaba ~220 s en una tesela de 1 km² a 0,5 m
    mem = _memory_driver().CreateDataSource("")
    tmp = mem.CreateLayer("p", srs, ogr.wkbPolygon)
    tmp.CreateField(ogr.FieldDefn("clase", ogr.OFTInteger))
    gdal.Polygonize(band, band, tmp, 0, [], callback=None)       # máscara = la propia banda: sin la clase 0
    out = ogr.GetDriverByName("GPKG").CreateDataSource(str(gpkg))
    lyr = out.CreateLayer("clases_pendiente", srs, ogr.wkbPolygon)
    lyr.CreateField(ogr.FieldDefn("clase", ogr.OFTInteger))
    for name in ("desde", "hasta"):
        lyr.CreateField(ogr.FieldDefn(name, ogr.OFTReal))
    lyr.CreateField(ogr.FieldDefn("unidades", ogr.OFTString))
    lyr.CreateField(ogr.FieldDefn("intervalo", ogr.OFTString))
    edges = [0.0] + cuts + [None]
    n = 0
    defn = lyr.GetLayerDefn()
    lyr.StartTransaction()
    tmp.ResetReading()
    for f in tmp:
        c = f.GetField("clase")
        lo, hi = edges[c - 1], edges[c]
        g = ogr.Feature(defn)
        g.SetGeometry(f.GetGeometryRef())
        g.SetField("clase", c)
        g.SetField("desde", lo)
        if hi is not None:
            g.SetField("hasta", hi)
        g.SetField("unidades", units)
        g.SetField("intervalo", f"[{lo:g}, {hi:g})" if hi is not None else f"[{lo:g}, ∞)")
        lyr.CreateFeature(g)
        n += 1
    lyr.CommitTransaction()
    out = None
    mem = None
    src = None
    return n


def write_csv(path: Path, table: dict[str, Any]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["clase", "desde", "hasta", "unidades", "area_m2", "pct"])
        for r in table["clases"]:
            w.writerow([r["clase"], r["desde"], "" if r["hasta"] is None else r["hasta"], table["unidades"], r["area_m2"],
                        r["pct"]])
        w.writerow(["sin_dato", "", "", "", table["sin_dato_m2"], table["sin_dato_pct"]])
