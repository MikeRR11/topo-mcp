"""H62 paso 2: área de uso por punto en check_accuracy y marco vertical siempre declarado.

- Caso de la DT: MDT en 9377+11513 que cruza el borde este del área de uso de la operación 11896 (lon −66,87) y puntos
  GNSS en 20045 correctos (h = H + ζ). Antes, los del este salían sin convertir como errores groseros falsos; ahora,
  ToolError con sus id antes de evaluar (sin excluirlos solos). Con todos dentro, se evalúa como antes.
- Sin cambio de tipo de altura (o con origen igual al destino) no hay comprobación nueva.
- marco_vertical en el JSON y «Marco vertical: …» en el informe en todos los casos; con COLGVD2023 en el MDT, la línea de
  H62 tal cual; con puntos transformados, una línea con la operación.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from topo_mcp import env  # noqa: E402

env.configure()
import rasterio  # noqa: E402
from pyproj import CRS, Transformer  # noqa: E402
from rasterio.transform import from_origin  # noqa: E402

import test_accuracy as TA  # noqa: E402
import test_vertical as TV  # noqa: E402
from topo_mcp import server as s  # noqa: E402
from topo_mcp import vertical  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402

NEEDS_GRID = pytest.mark.skipif(TV._grid_path() is None, reason=f"needs_grid: falta {TV.GRID} (ver docs/instalacion.md)")
TO9377 = Transformer.from_crs("EPSG:4326", "EPSG:9377", always_xy=True)


def _border_dtm(path: Path):
    """MDT de la DT: 9377, celdas de 10 m, de lon −66,95 a −66,79 y lat 1,95 a 2,05 (cruza −66,87)."""
    x0, y0 = TO9377.transform(-66.95, 1.95)
    x1, y1 = TO9377.transform(-66.79, 2.05)
    x0, y0, x1, y1 = np.floor(x0), np.floor(y0), np.ceil(x1), np.ceil(y1)
    cs = 10.0
    w, h = int((x1 - x0) / cs), int((y1 - y0) / cs)
    xs = x0 + (np.arange(w) + 0.5) * cs
    ys = y1 - (np.arange(h) + 0.5) * cs
    z = (100.0 + 0.001 * (xs[None, :] - x0) + 0.002 * (ys[:, None] - y0)).astype("float32")
    with rasterio.open(path, "w", driver="GTiff", width=w, height=h, count=1, dtype="float32", crs="EPSG:9377",
                       transform=from_origin(x0, y1, cs, cs), nodata=-9999) as d:
        d.write(z, 1)
    return path, (x0, y0)


def _border_points(n_west: int, n_east: int, origin, seed: int = 7):
    """Puntos en 20045 con h = H + ζ: O* al oeste de −66,87, con ζ por PROJ (bilineal, como la conversión), y E* al este,
    con ζ de la rejilla por vecino más cercano, como la DT (PROJ no la aplica fuera del área de uso)."""
    g = np.random.default_rng(seed)
    lon = np.r_[-66.94 + 0.06 * g.random(n_west), -66.86 + 0.06 * g.random(n_east)]
    lat = 1.96 + 0.08 * g.random(n_west + n_east)
    px, py = TO9377.transform(lon, lat)
    hn = 100.0 + 0.001 * (np.asarray(px) - origin[0]) + 0.002 * (np.asarray(py) - origin[1]) + g.normal(0, 0.03, lon.size)
    with rasterio.open(TV._grid_path()) as d:
        zeta = np.array([v[0] for v in d.sample(zip(lon, lat))])
    t = Transformer.from_crs("EPSG:9377+11513", "EPSG:20045", always_xy=True)
    for i in range(n_west):
        zeta[i] = t.transform(px[i], py[i], 0.0)[2]
    return [{"id": f"{'O' if i < n_west else 'E'}{i}", "X": f"{lon[i]:.9f}", "Y": f"{lat[i]:.9f}", "Z": f"{hn[i] + zeta[i]:.4f}",
             "cobertura": "NVA"} for i in range(lon.size)]


@NEEDS_GRID
def test_dt_case_points_outside_area_of_use_refused(tmp_path):
    dtm, origin = _border_dtm(tmp_path / "mdt.tif")
    c = TA._csv(tmp_path / "p.csv", _border_points(30, 30, origin))
    with pytest.raises(ToolError) as e:
        s.check_accuracy(str(dtm), str(c), "EPSG:20045", 10, 2, dtm_crs="EPSG:9377+11513")
    msg = str(e.value)
    assert "30 de 60 puntos de chequeo quedan fuera del área de uso" in msg
    assert "MAGNA-SIRGAS 2018 to COLGVD2023 height (1)" in msg and "Colombia - mainland onshore" in msg
    assert all(f"E{i}" in msg for i in range(30, 50)) and "E50" not in msg and "los 20 primeros de 30" in msg
    assert not any(f"O{i}," in msg or msg.endswith(f"O{i}") for i in range(30)) and "Quítalos del CSV" in msg
    assert not list(tmp_path.rglob("*exactitud*"))                       # antes de evaluar: sin salidas
    # Pocos fuera: se listan todos
    c5 = TA._csv(tmp_path / "p5.csv", _border_points(30, 5, origin, seed=3))
    with pytest.raises(ToolError) as e:
        s.check_accuracy(str(dtm), str(c5), "EPSG:20045", 10, 2, dtm_crs="EPSG:9377+11513")
    assert "5 de 35" in str(e.value) and all(f"E{i}" in str(e.value) for i in range(30, 35)) and "primeros" not in str(e.value)


@NEEDS_GRID
def test_dt_case_all_inside_is_evaluated(tmp_path):
    dtm, origin = _border_dtm(tmp_path / "mdt.tif")
    c = TA._csv(tmp_path / "o.csv", _border_points(30, 0, origin))
    r = s.check_accuracy(str(dtm), str(c), "EPSG:20045", 10, 2, dtm_crs="EPSG:9377+11513")
    assert r["transformacion"]["vertical_change"] and r["NVA"]["usados"]["n"] == 30
    assert not r["NVA"].get("groseros") and r["NVA"]["usados"]["RMSEV1_cm"] < 10


def test_no_area_check_without_vertical_change(tmp_path):
    """Puntos fuera del área de la 11896, sin cambio de tipo de altura: ni con origen igual al destino ni con un cambio
    solo horizontal (4686+11513 -> 9377+11513) hay comprobación nueva."""
    dtm, origin = _border_dtm(tmp_path / "mdt.tif")
    lon, lat = -66.82 + 0.02 * np.arange(1, 4) / 4, np.full(3, 2.0)
    px, py = TO9377.transform(lon, lat)
    zz = [100.0 + 0.001 * (x - origin[0]) + 0.002 * (y - origin[1]) for x, y in zip(px, py)]
    same = [{"id": f"E{i}", "X": f"{x:.3f}", "Y": f"{y:.3f}", "Z": f"{z:.4f}", "cobertura": "NVA"} for i, (x, y, z) in enumerate(zip(px, py, zz))]
    r = s.check_accuracy(str(dtm), str(TA._csv(tmp_path / "s.csv", same)), "EPSG:9377+11513", 10, 2, dtm_crs="EPSG:9377+11513")
    assert r["NVA"]["usados"]["n"] == 3 and r["marco_vertical"]["operacion"] is None
    geo = [{"id": f"E{i}", "X": f"{lo:.9f}", "Y": f"{la:.9f}", "Z": f"{z:.4f}", "cobertura": "NVA"} for i, (lo, la, z) in enumerate(zip(lon, lat, zz))]
    r = s.check_accuracy(str(dtm), str(TA._csv(tmp_path / "g.csv", geo)), "EPSG:4686+11513", 10, 2, dtm_crs="EPSG:9377+11513")
    assert r["transformacion"]["transformed"] and not r["transformacion"]["vertical_change"] and r["NVA"]["usados"]["n"] == 3


def _run(tmp_path, tag, points_crs, dtm_crs, rows):
    d = TA._dtm(tmp_path / f"mdt_{tag}.tif")
    r = s.check_accuracy(str(d), str(TA._csv(tmp_path / f"{tag}.csv", rows)), points_crs, 10, 2, dtm_crs=dtm_crs)
    return r, Path(r["archivos"]["informe"]).read_text(encoding="utf-8").splitlines()


def _keys(m):
    assert set(m) >= {"mdt", "puntos", "comparacion", "operacion"} and m["comparacion"] == m["mdt"]
    return m


def test_frame_colgvd2023_both(tmp_path):                                     # (i)
    r, txt = _run(tmp_path, "i", "EPSG:9377+11513", "EPSG:9377+11513", TA._points(40, 0.05))
    m = _keys(r["marco_vertical"])
    assert m["mdt"] == {"nombre": "COLGVD2023 height", "epsg": 11513, "tipo": "normal_COLGVD2023"} and m["puntos"] == m["mdt"]
    assert m["operacion"] is None
    assert txt[1] == vertical.COLGVD2023_REPORT_LINES[0] == "Marco vertical: alturas normales, cuasigeoide QGeoidCOL2023, Res. IGAC 0515/2026."
    assert txt[2] == vertical.COLGVD2023_REPORT_LINES[1] and txt[3] == ""     # igual que en H62


@NEEDS_GRID
def test_frame_colgvd2023_mdt_ellipsoidal_points(tmp_path):                   # (ii)
    t = Transformer.from_crs("EPSG:9377+11513", "EPSG:20045", always_xy=True)
    rows = []
    for p in TA._points(40, 0.05):
        lon, lat, h = t.transform(p["este"], p["norte"], p["cota"])
        rows.append({**p, "este": f"{lon:.9f}", "norte": f"{lat:.9f}", "cota": f"{h:.4f}"})
    r, txt = _run(tmp_path, "ii", "EPSG:20045", "EPSG:9377+11513", rows)
    m = _keys(r["marco_vertical"])
    assert m["mdt"]["tipo"] == "normal_COLGVD2023" and m["puntos"] == {"nombre": "MAGNA-SIRGAS 2018", "epsg": 20045, "tipo": "elipsoidal"}
    assert "MAGNA-SIRGAS 2018 to COLGVD2023 height (1)" in m["operacion"]
    assert txt[1] == vertical.COLGVD2023_REPORT_LINES[0]
    assert txt[2] == f"Puntos de chequeo transformados desde MAGNA-SIRGAS 2018 (operación: {m['operacion']})."
    assert txt[3] == vertical.COLGVD2023_REPORT_LINES[1]


def test_frame_global_geoid(tmp_path):                                        # (iii)
    r, txt = _run(tmp_path, "iii", "EPSG:9377+3855", "EPSG:9377+3855", TA._points(40, 0.05))
    m = _keys(r["marco_vertical"])
    assert m["mdt"] == {"nombre": "EGM2008 height", "epsg": 3855, "tipo": "geoide_global"} and m["operacion"] is None
    assert txt[1] == ("Marco vertical: alturas sobre un geoide global, EGM2008 height (EPSG:3855); "
                      "no es el datum vertical oficial de Colombia.")
    assert txt[2] == "" and "modelo_alturas" not in r and not any("CC BY" in q for q in txt)


def test_frame_ellipsoidal_mdt(tmp_path):                                     # (iv)
    dtm3d = CRS("EPSG:9377").to_3d().to_wkt()   # MDT en Origen Nacional con alturas elipsoidales
    t = Transformer.from_crs(dtm3d, "EPSG:20045", always_xy=True)
    rows = []
    for p in TA._points(40, 0.05):
        lon, lat, h = t.transform(p["este"], p["norte"], p["cota"])
        rows.append({**p, "este": f"{lon:.9f}", "norte": f"{lat:.9f}", "cota": f"{h:.4f}"})
    r, txt = _run(tmp_path, "iv", "EPSG:20045", dtm3d, rows)
    m = _keys(r["marco_vertical"])
    assert m["mdt"]["tipo"] == "elipsoidal" and m["puntos"]["tipo"] == "elipsoidal" and m["operacion"]
    assert not r["transformacion"]["vertical_change"]
    assert txt[1] == f"Marco vertical: alturas elipsoidales, {m['mdt']['nombre']} (sin EPSG)."
    assert txt[2].startswith("Puntos de chequeo transformados desde MAGNA-SIRGAS 2018 (operación: ") and txt[3] == ""
    assert abs(r["NVA"]["usados"]["RMSEV1_cm"] - 5.0) < 1.5                   # la transformación solo es horizontal


def test_vertical_frame_unit():
    assert vertical.vertical_frame("EPSG:4979") == {"nombre": "WGS 84", "epsg": 4979, "tipo": "elipsoidal"}
    assert vertical.vertical_frame("EPSG:9377+5773")["tipo"] == "geoide_global"
    assert vertical.vertical_frame("EPSG:11895") == {"nombre": "COLGVD2023 height", "epsg": 11513, "tipo": "normal_COLGVD2023"}
    assert os.path.basename(vertical.__file__) == "vertical.py"
