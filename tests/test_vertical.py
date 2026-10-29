"""H17: las transformaciones verticales nunca dejan Z sin cambiar en silencio.

- Tipo de altura de cada CRS.
- Origen sin tipo de altura declarado y destino con vertical -> ToolError.
- Sin la rejilla del geoide -> ToolError (subproceso con PROJ_DATA aislado: siempre corre).
- Con la rejilla QGeoidCOL2023 instalada: H = h - ζ en 4 ciudades, con ζ leído de la rejilla por
  separado (GDAL, bilineal), ida y vuelta exacta.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from topo_mcp import env  # noqa: E402

env.configure()
import pdal  # noqa: E402
import pyproj  # noqa: E402
import rasterio  # noqa: E402

from topo_mcp import server as s  # noqa: E402
from topo_mcp import vertical  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402

GRID = "co_igac_QGeoidCOL2023.tif"
# lon, lat, H esperada para h = 2600 m (comprobada por la dirección técnica con pyproj)
CITIES = {"Bogota": (-74.08, 4.60, 2576.644), "Cali": (-76.53, 3.45, 2571.810),
          "Cucuta": (-72.50, 7.89, 2599.197), "Pasto": (-77.28, 1.21, 2571.402)}


def _grid_path() -> Path | None:
    for d in {pyproj.datadir.get_data_dir(), os.environ.get("PROJ_DATA", "")}:
        p = Path(d) / GRID if d else None
        if p and p.exists():
            return p
    return None


def _cloud(path: Path, srs: str, lonlat_h: list[tuple[float, float, float]], software: str = "topo-mcp") -> Path:
    a = np.zeros(len(lonlat_h), dtype=[("X", "f8"), ("Y", "f8"), ("Z", "f8"), ("Classification", "u1")])
    a["X"], a["Y"], a["Z"] = np.array(lonlat_h).T
    a["Classification"] = 2
    p = pdal.Pipeline(json.dumps([{"type": "writers.las", "filename": str(path), "a_srs": srs, "minor_version": 4,
                                   "dataformat_id": 6, "scale_x": 1e-7, "scale_y": 1e-7, "scale_z": 0.001,
                                   "offset_x": "auto", "offset_y": "auto", "offset_z": "auto",
                                   "software_id": software}]), arrays=[a])
    p.execute()
    return path


def _z(path: str) -> np.ndarray:
    p = pdal.Pipeline(json.dumps([{"type": "readers.las", "filename": path}])); p.execute()
    return p.arrays[0]["Z"]


def test_vertical_kind():
    k = vertical.vertical_kind
    assert k("EPSG:4979") == k("EPSG:20045") == "elipsoidal"            # geográficos 3D (DJI)
    assert k(pyproj.CRS("EPSG:9377").to_3d()) == "elipsoidal"
    assert k("EPSG:9377+11513") == k("EPSG:11895") == "vertical:11513"  # COLGVD2023
    assert k("EPSG:4326") == k("EPSG:9377") == k(None) == "desconocido"


def test_unknown_source_heights_refused(tmp_path):
    src = _cloud(tmp_path / "sin_tipo.las", "EPSG:4326", [(-74.08, 4.60, 2600.0)])
    with pytest.raises(ToolError, match="no declara"):
        s.reproject(str(src), target_crs="EPSG:9377+11513")


def test_missing_grid_refused(tmp_path):
    """Con PROJ_DATA aislado (solo proj.db), 4979 -> 9377+11513 debe fallar, no dejar Z igual."""
    proj_db = Path(pyproj.datadir.get_data_dir()) / "proj.db"
    iso = tmp_path / "proj_sin_rejillas"; iso.mkdir()
    shutil.copy(proj_db, iso / "proj.db")
    src = _cloud(tmp_path / "elipsoidal.las", "EPSG:4979", [(-74.08, 4.60, 2600.0)])
    code = (f"import sys; sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\n"
            "from topo_mcp import server as s\nfrom topo_mcp.workspace import ToolError\n"
            f"try:\n    s.reproject({str(src)!r}, target_crs='EPSG:9377+11513')\n    print('SIN_ERROR')\n"
            "except ToolError as e:\n    print('TOOLERROR', e)\n")
    envv = {**os.environ, "PROJ_DATA": str(iso), "PROJ_LIB": str(iso), "PROJ_NETWORK": "OFF",
            "PROJ_USER_WRITABLE_DIRECTORY": str(iso), "TOPO_MCP_UI_AUTOOPEN": "0",
            "PYTHONIOENCODING": "utf-8"}                   # el hijo escribe en UTF-8 aunque el padre corra con -X utf8 o sin él
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env=envv, timeout=300)
    assert "TOOLERROR" in r.stdout and GRID in r.stdout, (r.stdout, r.stderr[-2000:])


@pytest.mark.skipif(_grid_path() is None, reason=f"needs_grid: falta {GRID} (ver docs/instalacion.md)")
def test_ellipsoidal_to_colgvd2023_with_grid(tmp_path):
    pts = [(lon, lat, 2600.0) for lon, lat, _ in CITIES.values()]
    src = _cloud(tmp_path / "dji_elipsoidal.las", "EPSG:4979", pts)
    out = s.reproject(str(src), target_crs="EPSG:9377+11513")
    assert out["vertical"]["aviso"] == vertical.H34_WARNING   # H34: H en el marco de QGeoidCOL2023
    z = _z(out["output"])
    # ζ independiente: rejilla leída con GDAL e interpolada en bilineal entre centros de celda
    with rasterio.open(_grid_path()) as g:
        zeta_grid, T = g.read(1).astype("f8"), g.transform
    for (name, (lon, lat, h_exp)), zi in zip(CITIES.items(), z):
        inv = ~T
        c = inv.a * lon + inv.b * lat + inv.c - 0.5   # columna/fila continuas respecto a los centros
        r = inv.d * lon + inv.e * lat + inv.f - 0.5
        c0, r0 = int(np.floor(c)), int(np.floor(r))
        fc, fr = c - c0, r - r0
        q = zeta_grid[r0:r0 + 2, c0:c0 + 2]
        zeta = (q[0, 0] * (1 - fc) * (1 - fr) + q[0, 1] * fc * (1 - fr) + q[1, 0] * (1 - fc) * fr + q[1, 1] * fc * fr)
        assert abs(zi - (2600.0 - zeta)) <= 0.001, (name, zi, 2600.0 - zeta)
        assert abs(zi - h_exp) <= 0.001, (name, zi, h_exp)
    # Ida y vuelta: de COLGVD2023 a elipsoidal de nuevo
    back = s.reproject(out["output"], target_crs="EPSG:4979")
    assert np.allclose(_z(back["output"]), 2600.0, atol=0.001)


def test_heights_report_h7(tmp_path):
    """H7 «lite»: inspect_cloud informa el tipo de altura y avisa; nunca lo asigna."""
    # Solo horizontal (como la tesela PNOA de Zaragoza, EPSG:25830): no_declarado, con aviso, sin Colombia
    h = s.inspect_cloud(str(_cloud(tmp_path / "utm.las", "EPSG:25830", [(675000.0, 4614000.0, 250.0)])))["heights"]
    assert h["tipo"] == "no_declarado" and "no declara" in h["aviso"] and not h["en_area_colombia"]
    assert "Colombia" not in h["aviso"]
    # Geográfico 3D en Bogotá, generado por DJI: elipsoidal, aviso de Colombia y heurística DJI
    h = s.inspect_cloud(str(_cloud(tmp_path / "dji.las", "EPSG:4979", [(-74.08, 4.60, 2600.0)], "DJI Terra")))["heights"]
    assert h["tipo"] == "elipsoidal" and h["en_area_colombia"] and "COLGVD2023" in h["aviso"] and "DJI" in h["evidencia"]
    # Compuestos
    assert vertical.describe_heights("EPSG:9377+11513")["tipo"] == "normal_COLGVD2023"
    h34 = vertical.describe_heights("EPSG:9377+11513")
    assert h34["oficial_colombia"] and "Buenaventura" in h34["aviso"] and "0515/2026" in h34["aviso"]   # H34
    g = vertical.describe_heights("EPSG:9377+5773")
    assert g["tipo"] == "geoide_global" and "no es el datum vertical oficial" in g["aviso"]
    assert vertical.describe_heights("EPSG:25830+5782")["tipo"] == "otra_gravedad"
    assert vertical.describe_heights(None)["tipo"] == "no_declarado"


def test_heights_dji_terra(tmp_path):
    """Heurística DJI TERRA: cabecera sintética «DJI TERRA 4.1.4.0», leída de la cabecera LAS."""
    sw = "DJI TERRA 4.1.4.0"
    # Solo horizontal (MAGNA-SIRGAS Origen Nacional, Bogotá): el tipo sigue no_declarado; la heurística va aparte
    f = _cloud(tmp_path / "terra_h.las", "EPSG:9377", [(4880000.0, 2075000.0, 2600.0)], sw)
    h = s.inspect_cloud(str(f))["heights"]
    assert h["software"] == sw and h["tipo"] == "no_declarado" and h["tipo_probable"] == "elipsoidal"
    assert "Geoid=Default" in h["evidencia"] and "DJI Terra" in h["aviso"] and h["en_area_colombia"]
    # Geográfico 3D: elipsoidal por la cabecera y la heurística lo refuerza (sin tipo_probable: ya es el tipo)
    h = s.inspect_cloud(str(_cloud(tmp_path / "terra_e.las", "EPSG:4979", [(-74.08, 4.60, 2600.0)], sw)))["heights"]
    assert h["tipo"] == "elipsoidal" and "tipo_probable" not in h and "DJI TERRA" in h["evidencia"]
    # Compuesto declarado: manda la cabecera, sin aviso ni tipo_probable
    h = vertical.describe_heights("EPSG:9377+11513", software=sw)
    assert h["tipo"] == "normal_COLGVD2023" and "tipo_probable" not in h and h["aviso"] == vertical.H34_WARNING
    assert "manda" in h["evidencia"]
    # Otro software DJI (no Terra): heurística genérica, sin tipo_probable
    h = vertical.describe_heights("EPSG:9377", software="DJI Pilot")
    assert "software DJI" in h["evidencia"] and "tipo_probable" not in h


def test_h34_expected_offset_is_indicative_and_interpolated():
    """H34 a escala nacional: diferencia esperada por la altura media (tabla DT 2026-10-22), solo indicativa."""
    assert "+0,2 a +0,45 m en zona andina" in vertical.H34_WARNING and "6.116 vértices IGAC" in vertical.H34_WARNING
    assert vertical.h34_expected(None) is None
    e = vertical.h34_expected(2600.0)
    assert e["rotulo"] == "indicativo, no es una transformación" and e["diferencia_esperada_m"] == 0.32 + round(0.11 * 350 / 500, 2)
    assert vertical.h34_expected(0.0)["diferencia_esperada_m"] == 0.04          # constante fuera de la tabla
    assert vertical.h34_expected(5000.0)["diferencia_esperada_m"] == 0.43
    assert vertical.h34_expected(1000.0)["diferencia_esperada_m"] == 0.24        # entre 750 (0,22) y 1250 (0,26)
    h = vertical.describe_heights("EPSG:9377+11513", {"minx": 4880000, "maxx": 4880100, "miny": 2070000, "maxy": 2070100,
                                                      "minz": 2550.0, "maxz": 2650.0})
    d = h["diferencia_esperada_frente_a_nivelacion_IGAC"]
    assert d["altura_media_m"] == 2600.0 and d["rotulo"] == "indicativo, no es una transformación"
