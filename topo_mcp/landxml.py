"""H58 paso 0 (prototipo de medición): superficie TIN de un MDT en LandXML 1.2, con el núcleo Rust topo_core.

Todavía no es una herramienta MCP: la API (`export_surface`, `surface_format`), la tolerancia por defecto y el
tope de tamaño se fijan en el paso 1, con las cifras de esta medición.

- TIN₀ (`tol = 0`): un nodo por celda válida, en su centro, con la cota del MDT; caras con diagonal constante
  NO-SE, solo con sus 3 vértices válidos, antihorarias en (E, N); ids desde 1 sin huecos.
- Simplificado (`tol > 0`): |TIN − TIN₀| ≤ tol en todo punto, con el mismo contorno y los mismos huecos que
  TIN₀. Las cotas se escriben redondeadas a mm, así que el núcleo trabaja con tol − min(1 mm, tol/2): el error
  medido entre los dos archivos, con el redondeo de ambos, sigue ≤ tol.
- `P` = norte este cota (Y X Z), como manda LandXML.
"""
from __future__ import annotations

import datetime as _dt
import time
from pathlib import Path
from xml.sax.saxutils import quoteattr

import numpy as np
from osgeo import gdal

from . import __version__, core
from .workspace import ToolError

ROUND_MARGIN_M = 0.001
DIAGONAL = "NO-SE"
FOOTER = b"</Definition>\n</Surface>\n</Surfaces>\n</LandXML>\n"


def xy_decimals(gt: tuple) -> int:
    """Decimales de E y N con los que el centro de cada celda sale exacto (mínimo 3, máximo 6)."""
    vals = (gt[0], gt[3], gt[1] / 2, gt[5] / 2)
    for d in range(3, 7):
        if all(abs(v * 10 ** d - round(v * 10 ** d)) < 1e-6 for v in vals):
            return d
    return 6


def internal_tol(tol: float) -> float:
    """Cota que usa el núcleo: descuenta el redondeo a mm de los dos archivos."""
    return 0.0 if tol == 0 else tol - min(ROUND_MARGIN_M, tol / 2)


def _crs(ds: gdal.Dataset) -> tuple[str | None, str, str]:
    srs = ds.GetSpatialRef()
    if srs is None:
        return None, "sin CRS", "datum vertical: no declarado"
    s = srs.Clone()
    s.AutoIdentifyEPSG()
    if s.IsCompound():
        epsg = s.GetAuthorityCode("COMPD_CS") or s.GetAuthorityCode(None)
        vert = s.GetAttrValue("VERT_CS") or "no declarado"
        return epsg, s.GetName() or "", f"datum vertical: {vert}"
    return s.GetAuthorityCode(None), s.GetName() or "", "datum vertical: no declarado"


def header_xml(name: str, epsg: str | None, crs_name: str, crs_desc: str, zmin: float, zmax: float) -> bytes:
    now = _dt.datetime.now()
    cs = [f"name={quoteattr(crs_name)}", f"desc={quoteattr(crs_desc)}"]
    if epsg:
        cs.insert(0, f'epsgCode="{epsg}"')
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<LandXML xmlns="http://www.landxml.org/schema/LandXML-1.2" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        'xsi:schemaLocation="http://www.landxml.org/schema/LandXML-1.2 '
        'http://www.landxml.org/schema/LandXML-1.2/LandXML-1.2.xsd" '
        f'version="1.2" date="{now:%Y-%m-%d}" time="{now:%H:%M:%S}">\n'
        '<Units><Metric areaUnit="squareMeter" linearUnit="meter" volumeUnit="cubicMeter" '
        'temperatureUnit="celsius" pressureUnit="milliBars" diameterUnit="millimeter" '
        'angularUnit="decimal degrees" directionUnit="decimal degrees"/></Units>\n'
        f"<CoordinateSystem {' '.join(cs)}/>\n"
        f'<Application name="topo-mcp" version="{__version__}" manufacturer="topo-mcp"/>\n'
        f"<Surfaces>\n<Surface name={quoteattr(name)}>\n"
        f'<Definition surfType="TIN" elevMin="{zmin:.3f}" elevMax="{zmax:.3f}">\n'
    ).encode("utf-8")


def read_dtm(raster: str | Path) -> tuple[np.ndarray, np.ndarray, tuple, gdal.Dataset]:
    ds = gdal.Open(str(raster))
    if ds is None:
        raise ToolError(f"No puedo abrir {raster}")
    gt = ds.GetGeoTransform()
    if gt[2] != 0 or gt[4] != 0 or gt[1] <= 0 or gt[5] >= 0:
        raise ToolError("El MDT debe estar norte arriba, sin rotación.")
    b = ds.GetRasterBand(1)
    z = b.ReadAsArray().astype(np.float64)
    nd = b.GetNoDataValue()
    valid = np.isfinite(z)
    if nd is not None:
        valid &= z != nd
    return z, valid, gt, ds


def write_surface(raster: str | Path, out: str | Path, tol: float = 0.0, surface_name: str | None = None) -> dict:
    """Escribe la superficie TIN del MDT `raster` en `out` (LandXML 1.2). Ver la docstring del módulo."""
    if not (tol >= 0 and np.isfinite(tol)):
        raise ToolError("tol debe ser ≥ 0 (m).")
    t0 = time.perf_counter()
    z, valid, gt, ds = read_dtm(raster)
    epsg, crs_name, crs_desc = _crs(ds)
    zs = z[valid]
    zmin, zmax = (float(zs.min()), float(zs.max())) if zs.size else (0.0, 0.0)
    dec = xy_decimals(gt)
    name = surface_name or Path(raster).stem
    t1 = time.perf_counter()
    s = core.tin_landxml(z, valid, gt[0], gt[3], gt[1], -gt[5], dec, internal_tol(tol), out,
                         header_xml(name, epsg, crs_name, crs_desc, zmin, zmax), FOOTER)
    t2 = time.perf_counter()
    return {**s, "file": str(out), "tol_m": tol, "tol_internal_m": internal_tol(tol), "xy_decimals": dec,
            "diagonal": DIAGONAL, "valid_cells": int(valid.sum()), "cells": int(valid.size),
            "epsg": epsg, "read_s": round(t1 - t0, 3), "core_s": round(t2 - t1, 3)}
