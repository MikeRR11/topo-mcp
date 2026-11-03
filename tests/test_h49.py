"""H49 (paso 1): simplificación de vértices de las curvas (Douglas-Peucker con protección entre curvas).
Con tolerancia 0, las curvas son las de GDAL tras el filtro de bucles; con tolerancia, los vértices son un subconjunto de
los de entrada (con su Z), la desviación en planta es ≤ la tolerancia, sale el mismo número de curvas, los bucles siguen
cerrados, ninguna curva toca a otra ni a sí misma y ninguna se aparta del MDT entregado más que
max(0,5 × equidistancia, lo que ya se apartaba sin simplificar), medido por tramo (C1-A)."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from topo_mcp import env  # noqa: E402

env.configure()                                           # antes de GDAL: GDAL_DATA (cabecera del DXF)

import rasterio  # noqa: E402
import shapely  # noqa: E402
from osgeo import gdal, ogr  # noqa: E402
from rasterio.transform import from_origin  # noqa: E402

from topo_mcp import server as s, terrain  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402


def _dem(path: Path, z: np.ndarray) -> Path:
    n_rows, n_cols = z.shape
    with rasterio.open(path, "w", driver="GTiff", width=n_cols, height=n_rows, count=1, dtype="float32",
                       crs="EPSG:25830", transform=from_origin(500000, 4000000 + n_rows, 1.0, 1.0)) as ds:
        ds.write(z[::-1].astype("float32"), 1)
    return path


def _slope(tmp_path) -> Path:
    """Ladera empinada (pendiente 1,5) con ondulación oblicua: curvas de 1 m separadas ~0,6 m, menos que la tolerancia."""
    yy, xx = np.mgrid[0:160, 0:160].astype(float)
    return _dem(tmp_path / "ladera.tif", 1.5 * yy + 2.0 * np.sin(xx / 5 + yy / 3))


def _read(path) -> list[tuple[np.ndarray, dict]]:
    ds = ogr.Open(str(path))
    lyr = ds.GetLayer(0)
    names = [lyr.GetLayerDefn().GetFieldDefn(i).GetName() for i in range(lyr.GetLayerDefn().GetFieldCount())]
    return [(np.array(f.GetGeometryRef().GetPoints(), dtype=float),
             {k: f.GetField(k) for k in names if k in ("ELEV", "TIPO", "Layer")}) for f in lyr]


def _contacts(curves) -> tuple[int, int]:
    g = [shapely.LineString(c[:, :2]) for c, _ in curves]
    a, b = shapely.STRtree(g).query(g, predicate="intersects")
    return int((a < b).sum()), sum(not x.is_simple for x in g)


def _curves(tmp_path, dem, tol, fmt="gpkg", **kw):
    out = tmp_path / f"c_{tol:g}_{len(list(tmp_path.glob('c_*')))}.{fmt}"
    kw = {"smooth_sigma_px": 0.0, "min_closed_length": 0.0, **kw}
    r = terrain.contours(dem, out, 1.0, simplify_tolerance_m=tol, **kw)
    return r, _read(out)


@pytest.mark.parametrize("fmt", ["gpkg", "dxf"])
def test_zero_tolerance_is_gdal_output(tmp_path, fmt):
    """Regresión con 0: las curvas son, vértice a vértice y en orden, las que traza GDAL (con el filtro de bucles)."""
    dem = _slope(tmp_path)
    r, got = _curves(tmp_path, dem, 0.0, fmt, min_closed_length=10.0)
    src = gdal.Open(str(dem))
    mem = (ogr.GetDriverByName("MEM") or ogr.GetDriverByName("Memory")).CreateDataSource("x")
    lyr = mem.CreateLayer("c", None, ogr.wkbLineString25D)
    lyr.CreateField(ogr.FieldDefn("ID", ogr.OFTInteger))
    lyr.CreateField(ogr.FieldDefn("ELEV", ogr.OFTReal))
    gdal.ContourGenerateEx(src.GetRasterBand(1), lyr, options=["LEVEL_INTERVAL=1.0", "LEVEL_BASE=0.0", "ID_FIELD=0",
                                                                "ELEV_FIELD=1"])
    ref = []
    for f in lyr:
        g = f.GetGeometryRef()
        pts = np.array(g.GetPoints(), dtype=float)
        if len(pts) > 2 and np.allclose(pts[0, :2], pts[-1, :2], atol=1e-6, rtol=0) and g.Length() < 10.0:
            continue
        ref.append(pts)
    assert len(got) == len(ref) == r["contours"] and r["dropped_small_loops"] >= 0
    same = np.array_equal if fmt == "gpkg" else (lambda a, b: np.allclose(a, b, atol=1e-6, rtol=0))   # DXF: texto
    assert all(same(a, b) for (a, _), b in zip(got, ref))
    assert r["vertices_before"] == r["vertices_after"] == sum(len(p) for p in ref)
    assert r["unsimplified_by_contact"] == 0 and r["file_bytes"] == Path(r["file"]).stat().st_size


def test_steep_slope_no_crossings_where_naive_dp_crosses(tmp_path):
    """Curvas separadas menos que la tolerancia: un DP ingenuo, curva a curva, las cruza; la protección de contactos
    (sola, sin el tope vertical, que en esta ladera también rechazaría esas curvas) no deja ningún contacto: las curvas en
    conflicto quedan sin simplificar y se cuentan. El flujo completo, con los dos controles, tampoco deja contactos."""
    dem, tol = _slope(tmp_path), 1.0
    _, base = _curves(tmp_path, dem, 0.0)
    assert _contacts(base) == (0, 0)
    naive = [(terrain.simplify_line(c, tol), a) for c, a in base]
    assert _contacts(naive)[0] > 0                        # el caso de verdad provoca cruces sin la protección
    new, n_contact, n_dtm = terrain.simplify_contours([c for c, _ in base], tol)
    assert _contacts([(c if s is None else s, a) for (c, a), s in zip(base, new)]) == (0, 0)
    assert n_contact > 0 and n_dtm == 0
    r, got = _curves(tmp_path, dem, tol)
    assert _contacts(got) == (0, 0)
    assert r["vertices_after"] < r["vertices_before"] and len(got) == len(base)


def test_steep_slope_vertical_cap(tmp_path):
    """C1-A: en una ladera empinada, el DP ingenuo aparta curvas del MDT más de media equidistancia. Con el tope por
    tramo, cada curva simplificada se queda a ≤ max(0,5 × equidistancia, su propio máximo sin simplificar) del MDT
    entregado, medido cada 0,1 × celda; los tramos que no cumplen se parten (y se cuentan)."""
    dem, tol, iv = _slope(tmp_path), 1.0, 1.0
    _, base = _curves(tmp_path, dem, 0.0)
    smp = terrain._DtmSampler(dem)
    lim = [max(0.5 * iv, smp.misfit(c, 0.1).max(initial=0.0)) for c, _ in base]
    naive = [smp.misfit(terrain.simplify_line(c, tol), 0.1).max(initial=0.0) for c, _ in base]
    assert max(naive) > 0.5 * iv and sum(n > m for n, m in zip(naive, lim)) > 0      # sin el tope se supera
    r, got = _curves(tmp_path, dem, tol)
    assert all(smp.misfit(c, 0.1).max(initial=0.0) <= m + 1e-9 for (c, _), m in zip(got, lim))
    assert r["segments_split_by_dtm"] > 0 and r["vertices_after"] < r["vertices_before"]
    before, after = r["dtm_misfit_before"], r["dtm_misfit_after"]
    assert after["max_m"] <= max(0.5 * iv, before["max_m"]) + 1e-3 and after["p95_m"] is not None


def test_vertices_subset_exact_z_and_hausdorff(tmp_path):
    dem, tol = _slope(tmp_path), 1.0
    _, base = _curves(tmp_path, dem, 0.0)
    r, got = _curves(tmp_path, dem, tol)
    assert len(got) == len(base) == r["contours"]
    for (c0, a0), (c1, a1) in zip(base, got):
        assert a0 == a1
        src = {tuple(p) for p in c0}
        assert all(tuple(p) in src for p in c1)           # subconjunto, con la Z exacta de su nivel
        assert np.all(c1[:, 2] == c0[0, 2])
        assert np.array_equal(c1[0], c0[0]) and np.array_equal(c1[-1], c0[-1])
        h = shapely.hausdorff_distance(shapely.LineString(c0[:, :2]), shapely.LineString(c1[:, :2]), densify=0.02)
        assert h <= tol + 1e-9


def test_small_closed_loop_stays_closed(tmp_path):
    """Un bucle cerrado pequeño frente a la tolerancia sigue cerrado y con ≥ 4 vértices (3 distintos)."""
    yy, xx = np.mgrid[0:40, 0:40].astype(float)
    dem = _dem(tmp_path / "cono.tif", 10.0 - 0.8 * np.hypot(xx - 20.3, yy - 19.7))
    _, base = _curves(tmp_path, dem, 0.0)
    loops = [c for c, _ in base if np.allclose(c[0, :2], c[-1, :2], atol=1e-6, rtol=0)]
    assert loops and max(len(c) for c in loops) > 8
    r, got = _curves(tmp_path, dem, 50.0)                 # tolerancia mucho mayor que los bucles
    for (c0, _), (c1, _) in zip(base, got):
        if np.allclose(c0[0, :2], c0[-1, :2], atol=1e-6, rtol=0):
            assert np.array_equal(c1[0], c1[-1]) and len(c1) >= 4
            assert len({tuple(p) for p in c1[:-1, :2]}) >= 3
            assert shapely.LineString(c1[:, :2]).is_simple
    assert _contacts(got) == (0, 0) and r["vertices_after"] < r["vertices_before"]


def test_make_contours_reports_and_validates(tmp_path):
    dem = _slope(tmp_path)
    r = s.make_contours(str(dem), interval=1.0, smooth_sigma_px=0.0, simplify_tolerance_m=0.5, output_format="dxf")
    assert r["simplify_tolerance_m"] == 0.5 and r["vertices_after"] < r["vertices_before"]
    assert r["file_bytes"] == Path(r["file"]).stat().st_size and "unsimplified_by_contact" in r
    assert "segments_split_by_dtm" in r and set(r["dtm_misfit_after"]) == {"p95_m", "max_m", "pct_over_half_interval"}
    with pytest.raises(ToolError, match="no pueden ser negativos"):
        s.make_contours(str(dem), interval=1.0, simplify_tolerance_m=-1.0)
