"""H58: superficie TIN de un MDT en LandXML 1.2, con el núcleo Rust topo_core (ver export_surface en server.py).

- TIN₀ (`tol = 0`): un nodo por celda válida que use alguna cara, en su centro, con la cota del MDT; caras con
  diagonal constante NO-SE, solo con sus 3 vértices válidos, antihorarias en (E, N); ids desde 1 sin huecos. Los
  nodos aislados (celdas válidas sin ninguna cara) no se escriben y se cuentan.
- Simplificado (`tol > 0`): inserción voraz restringida al contorno y los huecos de TIN₀, con
  |TIN − TIN₀| ≤ tol en todo punto (nodos y cruces de aristas, exacto). Las cotas se escriben redondeadas a mm, así
  que el núcleo trabaja con tol − mín(1 mm, tol/2): el error entre los dos archivos, cada uno redondeado, sigue
  ≤ tol.
- `P` = norte este cota (Y X Z), como manda LandXML. La fecha y la hora del archivo son las de modificación del MDT
  (UTC), para que la misma entrada dé siempre los mismos bytes.
"""
from __future__ import annotations

import datetime as _dt
import os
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
# RAM por celda del MDT (lectura, copia en float64, máscaras e ids; con tol > 0, la malla en el peor caso).
BYTES_PER_CELL_TIN0 = 24
BYTES_PER_CELL_SIMPLIFIED = 160


def xy_decimals(gt: tuple) -> int:
    """Decimales de E y N con los que el centro de cada celda sale exacto (mínimo 3, máximo 6)."""
    vals = (gt[0], gt[3], gt[1] / 2, gt[5] / 2)
    for d in range(3, 7):
        if all(abs(v * 10 ** d - round(v * 10 ** d)) < 1e-6 for v in vals):
            return d
    return 6


def internal_tol(tol: float) -> float:
    """Cota que usa el núcleo: descuenta el redondeo a mm de las cotas del archivo."""
    return 0.0 if tol == 0 else tol - min(ROUND_MARGIN_M, tol / 2)


def crs_info(ds: gdal.Dataset) -> dict:
    """EPSG del CRS horizontal (también si es compuesto), su nombre y el datum vertical. Exige metros."""
    srs = ds.GetSpatialRef()
    if srs is None:
        return {"epsg": None, "name": "sin CRS", "vertical_datum": "no declarado"}
    h = srs.Clone()
    if h.IsCompound():
        h.StripVertical()
    if not h.IsProjected() or abs(h.GetLinearUnits() - 1.0) > 1e-12:
        raise ToolError("La superficie LandXML va en metros: el MDT debe estar en un CRS proyectado en metros.")
    if srs.IsCompound() and abs(srs.GetTargetLinearUnits("VERT_CS") - 1.0) > 1e-12:
        raise ToolError("El datum vertical del MDT no está en metros.")
    h.AutoIdentifyEPSG()
    epsg = h.GetAuthorityCode(None) if (h.GetAuthorityName(None) or "").upper() == "EPSG" else None
    vd = (srs.GetAttrValue("VERT_DATUM") if srs.IsCompound() else None) or "no declarado"
    return {"epsg": epsg, "name": h.GetName() or "", "vertical_datum": vd,
            "vertical_cs": (srs.GetAttrValue("VERT_CS") if srs.IsCompound() else None)}


def describe(tol: float, stats: dict) -> str:
    if tol == 0:
        return "topo-mcp: TIN0, malla completa del MDT (un nodo por celda con dato, diagonal NO-SE)"
    return (f"topo-mcp: TIN simplificado con tolerancia vertical {tol:.3f} m; frente a la malla completa del MDT, "
            f"error máximo {stats['max_err_m']:.4f} m, RMS {stats['rms_m']:.4f} m y media con signo "
            f"{stats['mean_m']:+.5f} m (TIN - MDT, en los nodos)")


def header_xml(name: str, crs: dict, desc: str, zmin: float, zmax: float, stamp: _dt.datetime) -> bytes:
    cs = [f"name={quoteattr(crs['name'])}", f"verticalDatum={quoteattr(crs['vertical_datum'])}"]
    if crs.get("epsg"):
        cs.insert(0, f'epsgCode="{crs["epsg"]}"')
    if crs.get("vertical_cs"):
        cs.append(f"verticalCoordinateSystemName={quoteattr(crs['vertical_cs'])}")
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<LandXML xmlns="http://www.landxml.org/schema/LandXML-1.2" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        'xsi:schemaLocation="http://www.landxml.org/schema/LandXML-1.2 '
        'http://www.landxml.org/schema/LandXML-1.2/LandXML-1.2.xsd" '
        f'version="1.2" date="{stamp:%Y-%m-%d}" time="{stamp:%H:%M:%S}">\n'
        '<Units><Metric areaUnit="squareMeter" linearUnit="meter" volumeUnit="cubicMeter" '
        'temperatureUnit="celsius" pressureUnit="milliBars" diameterUnit="millimeter" '
        'angularUnit="decimal degrees" directionUnit="decimal degrees"/></Units>\n'
        f"<CoordinateSystem {' '.join(cs)}/>\n"
        f'<Application name="topo-mcp" version="{__version__}" manufacturer="topo-mcp"/>\n'
        f"<Surfaces>\n<Surface name={quoteattr(name)} desc={quoteattr(desc)}>\n"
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


def estimate_bytes(cells: int, tol: float) -> int:
    return cells * (BYTES_PER_CELL_TIN0 if tol == 0 else BYTES_PER_CELL_SIMPLIFIED)


def export(raster: str | Path, out: str | Path, tol: float = 0.05, surface_name: str | None = None,
           allow_large: bool = False) -> dict:
    """Escribe la superficie TIN del MDT `raster` en `out` (LandXML 1.2). Ver la docstring del módulo."""
    from .batch import MEMORY_MARGIN_BYTES, free_ram_bytes
    if not (np.isfinite(tol) and tol >= 0):
        raise ToolError("tin_tolerance_m debe ser ≥ 0 (m).")
    t0 = time.perf_counter()
    info = gdal.Info(str(raster), format="json")
    cells = int(info["size"][0]) * int(info["size"][1])
    need, avail = estimate_bytes(cells, tol) + MEMORY_MARGIN_BYTES, free_ram_bytes()
    if need > avail and not allow_large:
        raise ToolError(f"La superficie de este MDT ({cells:,} celdas) necesitaría ~{need / 1e9:.1f} GB de RAM y hay "
                        f"{avail / 1e9:.1f} GB disponibles. No se ha leído nada. Recórtalo (clip sobre la nube o un MDT "
                        "más pequeño) o remuestréalo a una celda mayor. Si sabes lo que haces, allow_large=True salta "
                        "esta comprobación.")
    z, valid, gt, ds = read_dtm(raster)
    crs = crs_info(ds)
    if not valid.any():
        raise ToolError("El MDT no tiene ninguna celda con dato.")
    zs = z[valid]
    zmin, zmax = float(zs.min()), float(zs.max())
    del zs
    dec = xy_decimals(gt)
    name = surface_name or Path(raster).stem
    stamp = _dt.datetime.fromtimestamp(os.stat(raster).st_mtime, _dt.timezone.utc)
    t1 = time.perf_counter()
    with core.Tin(z, valid, internal_tol(tol)) as tin:
        s = tin.stats
        if s["faces"] == 0:
            raise ToolError("El MDT no tiene ningún bloque de 2 × 2 celdas con dato: no hay triángulos.")
        t2 = time.perf_counter()
        nbytes = tin.write(out, gt[0], gt[3], gt[1], -gt[5], dec,
                           header_xml(name, crs, describe(tol, s), zmin, zmax, stamp), FOOTER)
    t3 = time.perf_counter()
    cell = gt[1] * -gt[5]
    return {
        "file": str(out), "file_bytes": nbytes, "tin_tolerance_m": tol, "tol_internal_m": internal_tol(tol),
        "nodes": s["nodes"], "faces": s["faces"], "tin0_faces": s["tin0_faces"],
        "isolated_nodes_omitted": s["isolated_nodes_omitted"], "domain_nodes": s["domain_nodes"],
        "boundary_nodes": s["boundary_nodes"], "max_error_m": s["max_err_m"], "rms_m": s["rms_m"],
        "mean_signed_m": s["mean_m"], "error_measured_at": "nodos del MDT y cruces de aristas (máximo); nodos (RMS y media)",
        "area_m2": s["area2_cells"] / 2 * cell, "valid_cells": int(valid.sum()), "cells": cells,
        "epsg": crs["epsg"], "crs_name": crs["name"], "vertical_datum": crs["vertical_datum"], "xy_decimals": dec,
        "diagonal": DIAGONAL, "insertions": s["insertions"], "final_over_tol": s["final_over_tol"],
        "locate_fail": s["locate_fail"], "file_date_utc": stamp.strftime("%Y-%m-%dT%H:%M:%S"),
        "seconds": {"read": round(t1 - t0, 3), "build": round(t2 - t1, 3), "write": round(t3 - t2, 3)},
    }
