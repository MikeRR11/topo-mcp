"""Control de huecos y refinamiento del MDT sobre datos sintéticos con lago, bosque denso y techo."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from topo_mcp import env  # noqa: E402

env.configure()  # antes de importar rasterio: si no, GDAL arranca sin GDAL_DATA (falla el DXF)
import rasterio  # noqa: E402

from topo_mcp import server as s  # noqa: E402
from make_sample import FOREST, LAKE, ROOF, X0, make  # noqa: E402


@pytest.fixture(scope="module")
def clouds(tmp_path_factory):
    cloud = make(tmp_path_factory.mktemp("gaps") / "huecos.laz", seed=3, gaps=True)
    noise = s.clean_noise(str(cloud))
    g = s.classify_ground(noise["output"])["output"]
    return {"ground_only": g, "above": s.classify_above_ground(g)["output"]}


@pytest.fixture(scope="module")
def ground(clouds):
    return clouds["above"]


def _find(gaps, x, y, r):
    return [g for g in gaps if abs(g["center"][0] - x) < r and abs(g["center"][1] - y) < r]


def test_analyze_gaps(ground):
    res = s.analyze_gaps(ground, resolution=1.0)
    st = json.loads(res[1])
    gaps = st["largest_gaps"]
    lake = _find(gaps, LAKE[0], LAKE[1], 6)
    forest = _find(gaps, FOREST[0] + FOREST[2] / 2, FOREST[1] + FOREST[3] / 2, 6)
    roof = _find(gaps, ROOF[0] + ROOF[2] / 2, ROOF[1] + ROOF[3] / 2, 6)
    assert lake and lake[0]["cause"] == "sin_datos" and lake[0]["action"] == "enmascarado", lake
    assert forest and forest[0]["cause"] == "ocluido_vegetacion" and forest[0]["action"] == "enmascarado", forest
    assert roof and roof[0]["cause"] == "ocluido_edificacion" and roof[0]["action"] == "interpolado", roof
    assert 80 < st["measured_pct"] < 99
    assert Path(st["map"]).exists()


def test_dtm_gap_control(ground):
    dtm = s.create_surface(ground, kind="dtm", resolution=1.0)
    gc = dtm["gap_control"]
    assert gc["masked_cells"] > 900          # lago (~700 m²) + bosque (~625 m²)
    assert Path(gc["confidence_raster"]).exists() and Path(gc["gaps_vector"]).exists()
    with rasterio.open(dtm["output"]) as ds:
        z = ds.read(1)
        row, col = ds.index(LAKE[0], LAKE[1])
        assert z[row, col] == ds.nodata       # el lago queda sin dato, no inventado
        row, col = ds.index(ROOF[0] + 10, ROOF[1] + 7)
        assert z[row, col] != ds.nodata       # bajo el techo se interpola
    # Política alternativa: todo interpolado
    full = s.create_surface(ground, kind="dtm", resolution=1.0, void_policy="interpolate_all")
    assert full["gap_control"]["masked_cells"] < gc["masked_cells"]


def test_refine_dtm(ground, tmp_path):
    dtm = s.create_surface(ground, kind="dtm", resolution=1.0, void_policy="interpolate_all")["output"]
    # Inyecta picos y pozos artificiales
    with rasterio.open(dtm, "r+") as ds:
        z = ds.read(1)
        z[50, 50] += 2.0
        z[120, 80] -= 1.5
        ds.write(z, 1)
    rep = json.loads(s.refine_dtm(dtm, despike_threshold=0.3)[1])
    assert rep["despike"]["spikes_removed"] >= 1 and rep["despike"]["pits_removed"] >= 1
    with rasterio.open(rep["file"]) as ds:
        z2 = ds.read(1)
    assert abs(z2[50, 50] - np.median(z2[49:52, 49:52])) < 0.3

    sm = json.loads(s.refine_dtm(dtm, despike_threshold=0, smooth="gaussian", sigma=1.5, max_change=0.05)[1])
    assert sm["max_raise_m"] <= 0.0501 and sm["max_lower_m"] >= -0.0501


def test_gaps_without_above_ground(clouds):
    # Sin clases 3-6 no se sabe qué ocluye el suelo: el bosque no debe tomarse por edificación
    st = json.loads(s.analyze_gaps(clouds["ground_only"], resolution=1.0)[1])
    forest = _find(st["largest_gaps"], FOREST[0] + FOREST[2] / 2, FOREST[1] + FOREST[3] / 2, 6)
    assert forest and forest[0]["cause"] == "ocluido_sin_clasificar", forest
    assert forest[0]["action"] == "enmascarado", forest
    assert st["gaps_by_cause"]["ocluido_edificacion"] == 0


def test_create_surface_log_and_interpolated_fill(ground):
    # TIN limitado y relleno previo corto: el techo ('interpolado') debe quedar con cota igualmente
    dtm = s.create_surface(ground, kind="dtm", resolution=1.0, tin_max_edge_m=2.0, max_fill_px=2)
    gc = dtm["gap_control"]
    assert gc["filled_interpolated_cells"] > 0 and gc["interpolated_cells_left_empty"] == 0, gc
    with rasterio.open(dtm["output"]) as ds:
        z = ds.read(1)
        assert z[ds.index(ROOF[0] + 10, ROOF[1] + 7)] != ds.nodata
        assert z[ds.index(LAKE[0], LAKE[1])] == ds.nodata
    log = Path(dtm["output"]).parent / "jobs.jsonl"
    entry = [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines()
             if json.loads(l)["tool"] == "create_surface"][-1]
    assert entry["outputs"][0] == dtm["output"]
    for k in ("void_policy", "fill_max_area_m2", "max_interp_dist_m", "tin_max_edge_m", "max_fill_px", "gap_control"):
        assert k in entry["params"], k
    assert entry["params"]["tin_max_edge_m"] == 2.0
    assert gc["confidence_raster"] in entry["outputs"] and gc["gaps_vector"] in entry["outputs"]
    assert entry["result"]["gap_control"]["masked_cells"] == gc["masked_cells"]


def test_derived_outputs_not_overwritten(ground):
    a = s.create_surface(ground, kind="dtm", resolution=2.0)
    b = s.create_surface(ground, kind="dtm", resolution=2.0)
    assert a["gap_control"]["confidence_raster"] != b["gap_control"]["confidence_raster"]
    # Si se borra el MDT principal, el nuevo reutiliza su nombre pero no pisa los derivados viejos
    conf_a = Path(a["gap_control"]["confidence_raster"])
    stamp = conf_a.stat().st_mtime_ns
    Path(a["output"]).unlink()
    c = s.create_surface(ground, kind="dtm", resolution=2.0)
    assert c["output"] == a["output"]
    assert Path(c["gap_control"]["confidence_raster"]) != conf_a and conf_a.stat().st_mtime_ns == stamp
    assert c["gap_control"]["gaps_vector"] != a["gap_control"]["gaps_vector"]


def test_above_ground_preserves_other_classes(clouds, tmp_path):
    import laspy

    las = laspy.read(clouds["ground_only"])
    cls = np.asarray(las.classification)
    water = (cls == 1) & (np.asarray(las.x) < X0 + 20)
    assert water.sum() > 100
    cls[water] = 9
    las.classification = cls
    src = tmp_path / "con_agua.laz"
    las.write(src)
    res = s.classify_above_ground(str(src))
    assert res["classes"].get("9 Agua") == int(water.sum()), res["classes"]
    assert res["classes"].get("2 Suelo") == int((cls == 2).sum())
    assert "below_ground_points" in res


def test_grid_anchored_convention():
    """H11: esquina en múltiplos de la resolución; una tesela de 1 km a 1 m tiene 1000 columnas."""
    from topo_mcp import quality
    T, w, h = quality.grid_from_bounds(260000.0, 4511000.0, 261000.0, 4512000.0, 1.0)
    assert (w, h) == (1000, 1000) and T.c == 260000.0 and T.f == 4512000.0
    T, w, h = quality.grid_from_bounds(260000.3, 4511000.2, 260999.6, 4511999.9, 1.0)
    assert (w, h) == (1000, 1000) and T.c == 260000.0 and T.f == 4512000.0
    T, w, h = quality.grid_from_bounds(260000.3, 4511000.2, 260999.6, 4511999.9, 2.0)
    assert (w, h) == (500, 500) and T.c == 260000.0
    g = quality.pdal_grid(260000.3, 4511000.2, 260999.6, 4511999.9, 1.0)
    assert g == {"origin_x": 260000.0, "origin_y": 4511000.0, "width": 1000, "height": 1000}


def test_surfaces_share_anchored_grid(ground):
    """MDT (TIN), MDS (writers.gdal) y confianza comparten la misma rejilla anclada."""
    dtm = s.create_surface(ground, kind="dtm", resolution=1.0)
    dsm = s.create_surface(ground, kind="dsm", resolution=1.0)
    grids = []
    for f in (dtm["output"], dsm["output"], dtm["gap_control"]["confidence_raster"]):
        with rasterio.open(f) as ds:
            grids.append((tuple(ds.transform), ds.shape))
    assert grids[0] == grids[1] == grids[2], grids
    T = grids[0][0]
    assert T[2] % 1.0 == 0 and T[5] % 1.0 == 0 and T[2] == X0, T


def _box_raster(path, z, res=0.5, crs="EPSG:9377", x0=1000.0, y0=2000.0):
    from rasterio.transform import from_origin
    with rasterio.open(path, "w", driver="GTiff", height=z.shape[0], width=z.shape[1], count=1, dtype="float32",
                       crs=crs, transform=from_origin(x0, y0, res, res), nodata=-9999.0) as d:
        d.write(z.astype("float32"), 1)
    return path


def test_volume_coverage_h18(tmp_path):
    """H18: una caja de 20 x 20 x 2 m = 800 m³; un hueco no puede convertirla en 600 m³ en silencio."""
    from topo_mcp.workspace import ToolError
    z = np.full((100, 100), 100.0); z[30:70, 30:70] = 102.0           # 50 x 50 m a 0,5 m
    full = _box_raster(tmp_path / "caja.tif", z)
    assert s.compute_volume(str(full), base_elevation=100.0)["cut_m3"] == pytest.approx(800.0)
    zh = z.copy(); zh[40:60, 40:60] = -9999.0                          # hueco de 10 x 10 m en el acopio
    hole = _box_raster(tmp_path / "caja_hueco.tif", zh)
    poly = "POLYGON((1010 1960, 1040 1960, 1040 1990, 1010 1990, 1010 1960))"   # 30 x 30 m
    with pytest.raises(ToolError, match="cubriría"):
        s.compute_volume(str(hole), base_elevation=100.0, polygon_wkt=poly)
    part = s.compute_volume(str(hole), base_elevation=100.0, polygon_wkt=poly, allow_partial=True)
    assert part["cut_m3"] == pytest.approx(600.0) and part["warnings"]
    assert part["coverage"]["nodata_area_m2"] == pytest.approx(100.0)
    assert part["coverage"]["cobertura_pct"] == pytest.approx(100 * 800 / 900, abs=0.01)
    filled = s.compute_volume(str(hole), base_elevation=100.0, polygon_wkt=poly, fill_nodata=True)
    assert filled["cut_m3"] == pytest.approx(800.0, rel=0.02) and filled["coverage"]["filled_cells"] == 400
    # Base que cubre solo la mitad
    half = _box_raster(tmp_path / "base_mitad.tif", np.full((100, 50), 100.0))
    with pytest.raises(ToolError, match="base"):
        s.compute_volume(str(full), base_surface=str(half))
    # Polígono más grande que el ráster
    big = "POLYGON((990 1940, 1060 1940, 1060 2010, 990 2010, 990 1940))"
    with pytest.raises(ToolError, match="polígono fuera"):
        s.compute_volume(str(full), base_elevation=100.0, polygon_wkt=big)
    # Polígono en otro CRS (no se solapa)
    with pytest.raises(ToolError, match="no cae dentro"):
        s.compute_volume(str(full), base_elevation=100.0, polygon_wkt="POLYGON((-73 4, -72.9 4, -72.9 4.1, -73 4.1, -73 4))")


def test_units_and_crs_checks_h19(tmp_path):
    """H19: en pies, el volumen saldría en ft³ como si fueran m³; un perfil en grados mediría 0,004."""
    from topo_mcp.workspace import ToolError
    z = np.full((100, 100), 100.0); z[30:70, 30:70] = 102.0
    feet = _box_raster(tmp_path / "caja_ft.tif", z, crs="EPSG:2236")          # NAD83 Florida East (ftUS)
    for call in (lambda: s.compute_volume(str(feet), base_elevation=100.0),
                 lambda: s.make_contours(str(feet), interval=1.0),
                 lambda: s.refine_dtm(str(feet)),
                 lambda: s.extract_profile(str(feet), [[1005, 1995], [1045, 1955]])):
        with pytest.raises(ToolError, match="foot|pie"):
            call()
    geo = _box_raster(tmp_path / "caja_geo.tif", z, res=1e-5, crs="EPSG:4326", x0=-74.1, y0=4.6)
    with pytest.raises(ToolError, match="geográficas"):
        s.extract_profile(str(geo), [[-74.0999, 4.5999], [-74.0996, 4.5996]])
    m1 = _box_raster(tmp_path / "a.tif", z)
    m2 = _box_raster(tmp_path / "b.tif", z, crs="EPSG:32618", x0=500000.0, y0=500000.0)
    with pytest.raises(ToolError, match="mismo CRS"):
        s.compare_surfaces(str(m1), str(m2))
    with pytest.raises(ToolError, match="mismo CRS"):
        s.compute_volume(str(m1), base_surface=str(m2))


def test_metre_units_horizontal_and_vertical_h19():
    from topo_mcp import pdal_engine as eng
    from topo_mcp.workspace import ToolError
    eng.require_metre_units("EPSG:9377+11513", "ok")                 # metros en los tres ejes
    for crs in ("EPSG:2236", "EPSG:9377+6360"):                      # pies horizontales / NAVD88 en pies
        with pytest.raises(ToolError, match="foot"):
            eng.require_metre_units(crs, "x")


def test_volume_footprint_without_polygon_h18():
    """Sin polígono: un borde irregular sin dato no cuenta (100 %); un hueco interior sí (error)."""
    import tempfile
    from topo_mcp.workspace import ToolError
    tmp = Path(tempfile.mkdtemp())
    z = np.full((100, 100), 100.0); z[30:70, 30:70] = 102.0
    yy, xx = np.mgrid[0:100, 0:100]
    z[(xx - 50) ** 2 + (yy - 50) ** 2 > 45 ** 2] = -9999.0            # levantamiento de borde circular
    ragged = _box_raster(tmp / "irregular.tif", z)
    r = s.compute_volume(str(ragged), base_elevation=100.0)
    assert r["coverage"]["aoi_tipo"] == "huella" and r["coverage"]["cobertura_pct"] == 100.0
    assert r["cut_m3"] == pytest.approx(800.0)
    z[45:55, 45:55] = -9999.0                                          # hueco interior de 5 x 5 m
    holed = _box_raster(tmp / "irregular_hueco.tif", z)
    with pytest.raises(ToolError, match="cubriría"):
        s.compute_volume(str(holed), base_elevation=100.0)


def test_despike_keeps_real_relief_h21(tmp_path):
    """H21: el despike corrige picos y pozos aislados, pero no talwegs, cunetas, crestas ni esquinas."""
    n = 60
    X = np.tile(np.arange(n) + 0.5, (n, 1)); Y = np.tile((np.arange(n) + 0.5)[:, None], (1, n))
    cases = {"cauce_V_40": 100 + 0.4 * np.abs(X - 30.0) + 0.01 * Y, "cresta_40": 100 - 0.4 * np.abs(X - 30.0)}
    plat = np.full((n, n), 100.0); plat[20:40, 20:40] = 101.0; cases["plataforma_1m"] = plat
    cun = np.full((n, n), 100.0); cun[:, 30] = 99.5; cases["cuneta_0_5m"] = cun
    for name, z in cases.items():
        rep = json.loads(s.refine_dtm(str(_box_raster(tmp_path / f"{name}.tif", z, res=1.0)), despike_threshold=0.3)[1])
        assert rep["cells_changed"] == 0, (name, rep["despike"], rep["max_raise_m"], rep["max_lower_m"])
    # Picos y pozos reales sobre una ladera del 40 %: se corrigen
    z = 100 + 0.4 * X
    z[10, 10] += 2.0; z[30:32, 30:32] += 1.0; z[45, 15] -= 1.5
    rep = json.loads(s.refine_dtm(str(_box_raster(tmp_path / "ladera_picos.tif", z, res=1.0)), despike_threshold=0.3)[1])
    assert rep["despike"]["spikes_removed"] == 5 and rep["despike"]["pits_removed"] == 1, rep["despike"]
    with rasterio.open(rep["file"]) as ds:
        z2 = ds.read(1)
    assert abs(z2[10, 10] - (100 + 0.4 * 10.5)) < 0.3 and abs(z2[45, 15] - (100 + 0.4 * 15.5)) < 0.3
    # Las correcciones > 1 m (el pico de 2 m y el pozo de 1,5 m) se listan con su posición
    big = {(c["x"], c["y"]): c["dz_m"] for c in rep["despike"]["corrections_gt_1m_list"]}
    assert rep["despike"]["corrections_gt_1m"] == 2 and big[(1010.5, 1989.5)] == pytest.approx(-2.0, abs=0.05)
    assert big[(1015.5, 1954.5)] == pytest.approx(1.5, abs=0.05)
    # Por defecto no hay despike
    assert "despike" not in json.loads(s.refine_dtm(str(_box_raster(tmp_path / "def.tif", z, res=1.0)))[1])


def _plane_cloud_with_holes(path):
    """4 pts/m² sobre un plano, con un hueco sin datos de 15 x 15 m (225 m²) y otro bajo vegetación."""
    import json as _json
    import pdal
    from make_sample import X0, Y0
    rng = np.random.default_rng(1)
    n = 100 * 100 * 4
    x, y = rng.uniform(0, 100, n), rng.uniform(0, 100, n)
    z = 1500 + 0.05 * x + 0.02 * y
    cls = np.full(n, 2, np.uint8)
    keep = ~((x > 60) & (y > 60)) & ~((x > 10) & (x < 25) & (y > 10) & (y < 25))
    veg = (x > 40) & (x < 55) & (y > 20) & (y < 35)
    cls[veg] = 5; z[veg] += 8
    a = np.zeros(int(keep.sum()), dtype=[("X", "f8"), ("Y", "f8"), ("Z", "f8"), ("Classification", "u1")])
    a["X"], a["Y"], a["Z"], a["Classification"] = x[keep] + X0, y[keep] + Y0, z[keep], cls[keep]
    pdal.Pipeline(_json.dumps([{"type": "writers.las", "filename": str(path), "a_srs": "EPSG:9377",
                                "scale_x": 0.001, "scale_y": 0.001, "scale_z": 0.001,
                                "offset_x": "auto", "offset_y": "auto"}]), arrays=[a]).execute()
    return path


def test_gaps_not_merged_with_sampling_h20(tmp_path):
    """H20: a 0,5 m con 4 pts/m², las celdas vacías por muestreo no inflan ni cambian los huecos."""
    from make_sample import X0, Y0
    cloud = _plane_cloud_with_holes(tmp_path / "plano_huecos.las")
    st = json.loads(s.analyze_gaps(str(cloud), resolution=0.5)[1])
    hole = _find(st["largest_gaps"], X0 + 17.5, Y0 + 17.5, 3)
    veg = _find(st["largest_gaps"], X0 + 47.5, Y0 + 27.5, 3)
    assert hole and 200 <= hole[0]["area_m2"] <= 235 and hole[0]["cause"] == "sin_datos", hole   # antes ~372 m²
    assert veg and veg[0]["cause"] == "ocluido_vegetacion", veg
    dtm = s.create_surface(str(cloud), kind="dtm", resolution=0.5)
    with rasterio.open(dtm["output"]) as ds:
        z = ds.read(1, masked=True)
        rows, cols = np.indices(z.shape)
        xs, ys = rasterio.transform.xy(ds.transform, rows.ravel(), cols.ravel())
    xs = np.asarray(xs).reshape(z.shape) - X0; ys = np.asarray(ys).reshape(z.shape) - Y0
    masked = np.ma.getmaskarray(z)
    # Fuera del hueco (a 0-1 m de su borde) hay suelo medido y celdas vacías por muestreo: no se
    # enmascaran. Solo queda la ambigüedad de una celda cuando la celda ≈ el espaciado del suelo
    # (dos celdas vacías seguidas por azar junto al borde): < 10 % del anillo (antes, el 35 %).
    ring = (xs > 9) & (xs < 26) & (ys > 9) & (ys < 26) & ~((xs > 10) & (xs < 25) & (ys > 10) & (ys < 25))
    assert masked[ring].sum() < 0.1 * ring.sum(), int(masked[ring].sum())
    # Lo enmascarado del hueco es como mucho el propio hueco (225 m² = 900 celdas)
    inner = (xs > 9) & (xs < 26) & (ys > 9) & (ys < 26)
    assert 0 < masked[inner].sum() <= 900



def _wall_cloud(path, wall_slope=3.0, lost=1.0, seed=4, slope_band=(43.75, 46.25), lost_band=(41, 49), shrubs=0.0):
    """Plano bajo, pared (slope_band, pendiente wall_slope) y plano alto. En lost_band, la fracción
    `lost` del suelo está mal clasificada como 1. Por defecto, una pared de 2,5 m al 300 % (sube 7,5 m)
    queda sin suelo en una franja de 8 m: el hueco se interpola (a <= 4 m del suelo) y el MDT la
    cruza en cuerda al ~94 %, por debajo del umbral de escarpe."""
    import json as _json
    import pdal
    from make_sample import X0, Y0
    rng = np.random.default_rng(seed)
    n = 100 * 100 * 4
    x, y = rng.uniform(0, 100, n), rng.uniform(0, 100, n)
    y0, y1 = slope_band
    z = 100 + wall_slope * np.clip(y - y0, 0, y1 - y0)
    cls = np.full(n, 2, np.uint8)
    sh = rng.uniform(size=n) < shrubs
    z[sh] += rng.uniform(0.5, 2.0, int(sh.sum())); cls[sh] = 3
    face = (y > lost_band[0]) & (y < lost_band[1])
    cls[face & (rng.uniform(size=n) < lost)] = 1
    a = np.zeros(n, dtype=[("X", "f8"), ("Y", "f8"), ("Z", "f8"), ("Classification", "u1"),
                           ("ReturnNumber", "u1"), ("NumberOfReturns", "u1")])
    a["X"], a["Y"], a["Z"], a["Classification"] = x + X0, y + Y0, z, cls
    a["ReturnNumber"] = a["NumberOfReturns"] = 1
    pdal.Pipeline(_json.dumps([{"type": "writers.las", "filename": str(path), "a_srs": "EPSG:9377", "minor_version": 4,
                                "scale_x": 0.001, "scale_y": 0.001, "scale_z": 0.001,
                                "offset_x": "auto", "offset_y": "auto"}]), arrays=[a]).execute()
    return path


def test_steep_review_flags_chord_wall_h15(tmp_path):
    """H15 (limitación conocida): una pared al 300 % con su suelo mal clasificado (el MDT la cruza en
    cuerda) se marca en la capa escarpe_revision y avisa. Una ladera del 60 % con arbustos, no."""
    from make_sample import Y0
    wall = _wall_cloud(tmp_path / "pared.las")
    r = s.create_surface(str(wall), kind="dtm", resolution=1.0)
    with rasterio.open(r["output"]) as ds:
        zz = ds.read(1, masked=True)
        col = zz.shape[1] // 2
        chord = (zz[ds.index(ds.bounds.left + 50, Y0 + 41.5)[0], col] - zz[ds.index(ds.bounds.left + 50, Y0 + 48.5)[0], col]) / 7
    assert abs(chord) < 1.0, chord                      # el MDT ve la pared atenuada (cuerda < 100 %)
    er = r["gap_control"]["escarpe_revision"]
    assert er["poligonos"] >= 1 and er["area_m2"] >= 100, er
    assert any(abs(zn["center"][1] - (Y0 + 45)) < 10 for zn in er["zonas_mayores"]), er["zonas_mayores"]
    assert any("escarpe" in w for w in r["gap_control"].get("warnings", []))
    from osgeo import ogr
    ds = ogr.Open(r["gap_control"]["gaps_vector"])
    assert ds.GetLayerByName("escarpe_revision").GetFeatureCount() >= 1
    # Ladera del 60 % con arbustos (clase 3, 0,5-2 m sobre el suelo): nada
    lad = _wall_cloud(tmp_path / "ladera.las", wall_slope=0.6, lost=0.0, slope_band=(0, 100), lost_band=(0, 0), shrubs=0.15)
    r2 = s.create_surface(str(lad), kind="dtm", resolution=1.0)
    assert r2["gap_control"]["escarpe_revision"]["poligonos"] == 0, r2["gap_control"]["escarpe_revision"]


def _building_cloud(path, cls6: bool, seed=6):
    """Terreno llano con un edificio de 20 x 20 m y 10 m de alto: sin suelo bajo el tejado, cuyos
    puntos van como 1 (sin clasificar) o como 6."""
    import json as _json
    import pdal
    from make_sample import X0, Y0
    rng = np.random.default_rng(seed)
    n = 100 * 100 * 4
    x, y = rng.uniform(0, 100, n), rng.uniform(0, 100, n)
    z = 100 + 0.01 * x
    roof = (x > 40) & (x < 60) & (y > 40) & (y < 60)
    z[roof] += 10.0
    cls = np.where(roof, 6 if cls6 else 1, 2).astype(np.uint8)
    a = np.zeros(n, dtype=[("X", "f8"), ("Y", "f8"), ("Z", "f8"), ("Classification", "u1"),
                           ("ReturnNumber", "u1"), ("NumberOfReturns", "u1")])
    a["X"], a["Y"], a["Z"], a["Classification"] = x + X0, y + Y0, z, cls
    a["ReturnNumber"] = a["NumberOfReturns"] = 1
    pdal.Pipeline(_json.dumps([{"type": "writers.las", "filename": str(path), "a_srs": "EPSG:9377", "minor_version": 4,
                                "scale_x": 0.001, "scale_y": 0.001, "scale_z": 0.001,
                                "offset_x": "auto", "offset_y": "auto"}]), arrays=[a]).execute()
    return path


@pytest.mark.parametrize("cls6", [False, True])
def test_steep_review_ignores_buildings(tmp_path, cls6):
    """El borde de un tejado, en la superficie de mínimos, parece un paredón con poco suelo. No se marca:
    sin clase 6, porque el MDT bajo el edificio es plano (desnivel < 3 m); con clase 6, por la huella."""
    b = _building_cloud(tmp_path / f"edificio_{cls6}.las", cls6)
    r = s.create_surface(str(b), kind="dtm", resolution=1.0, void_policy="interpolate_all")
    er = r["gap_control"]["escarpe_revision"]
    assert er["poligonos"] == 0, er
    if cls6:
        assert er["celdas_excluidas_por_edificios"] > 0, er


@pytest.mark.parametrize("kind, kw", [("dsm", {"method": "max"}), ("dtm", {"gap_control": False}), ("intensity", {})])
def test_fill_never_outside_footprint_h22(tmp_path, kind, kw):
    """H22: el relleno de MDS, intensidad y MDT sin control de huecos no extrapola fuera de la huella
    (la muesca cóncava sin datos queda sin dato) y se entrega el ráster de confianza."""
    from make_sample import X0, Y0
    cloud = _plane_cloud_with_holes(tmp_path / f"plano_{kind}.las")
    r = s.create_surface(str(cloud), kind=kind, resolution=0.5, **kw)
    fc = r["footprint_control"]
    with rasterio.open(r["output"]) as ds:
        z = ds.read(1, masked=True)
        rows, cols = np.indices(z.shape)
        xs, ys = rasterio.transform.xy(ds.transform, rows.ravel(), cols.ravel())
    xs = np.asarray(xs).reshape(z.shape) - X0; ys = np.asarray(ys).reshape(z.shape) - Y0
    notch = (xs > 62) & (ys > 62)
    assert np.ma.getmaskarray(z)[notch].all(), int((~np.ma.getmaskarray(z))[notch].sum())
    assert fc["masked_outside_footprint_cells"] > 0 and Path(fc["confidence_raster"]).exists()
    assert r["filled_cells"] == fc["filled_inside_footprint_cells"]


def test_contour_smoothing_capped_h23(tmp_path):
    """H23: el suavizado para curvas no aparta ninguna celda más de max_change (por defecto
    0,5 × intervalo) del MDT entregado; sin tope, un escalón de 3 m se desplaza más."""
    z = np.full((80, 80), 100.0); z[:, 40:] = 103.0
    dtm = _box_raster(tmp_path / "escalon.tif", z, res=1.0)
    capped = s.make_contours(str(dtm), interval=1.0, smooth_sigma_px=2.0)
    assert capped["smooth_max_change_m"] == 0.5 and capped["smooth_max_dev_m"] <= 0.5 + 1e-3, capped
    assert capped["smooth_cells_capped_pct"] > 0
    free = s.make_contours(str(dtm), interval=1.0, smooth_sigma_px=2.0, max_change=100.0)
    assert free["smooth_max_dev_m"] > 0.5, free


def test_profile_bilinear_with_vertices_and_end_h24(tmp_path):
    """H24: perfil bilineal (exacto sobre un plano), con los vértices y el extremo final."""
    yy, xx = np.mgrid[0:60, 0:60]
    xc, yc = 1000.0 + xx + 0.5, 2000.0 - yy - 0.5
    plane = 100.0 + 0.5 * (xc - 1000.0) + 0.2 * (2000.0 - yc)
    dtm = _box_raster(tmp_path / "plano.tif", plane, res=1.0)
    line = [[1005.3, 1994.7], [1030.0, 1980.2], [1047.9, 1960.1]]
    r = s.extract_profile(str(dtm), line, step=2.0)
    meta = json.loads(r[1])
    import csv
    rows = list(csv.DictReader(open(meta["file"], encoding="utf-8")))
    d = [float(x["distancia"]) for x in rows]
    assert d[0] == 0 and abs(d[-1] - meta["length"]) < 1e-3                  # incluye el extremo final
    from shapely.geometry import LineString
    assert any(abs(v - LineString(line[:2]).length) < 1e-3 for v in d)        # incluye el vértice intermedio
    err = [abs(float(x["z"]) - (100 + 0.5 * (float(x["x"]) - 1000) + 0.2 * (2000 - float(x["y"])))) for x in rows]
    assert max(err) < 0.005, max(err)                                          # vecino más cercano: hasta 0,25 m


def test_compare_surfaces_full_dod_h25(tmp_path):
    """H25: con umbral, la DoD es completa, las estadísticas usan todas las celdas, max_drop <= 0 y los
    volúmenes solo cuentan las celdas significativas."""
    rng = np.random.default_rng(3)
    old = np.full((50, 50), 100.0)
    new = old + rng.uniform(-0.05, 0.05, old.shape)
    new[10:20, 10:20] += 1.0                     # acopio de 1 m en 100 celdas (25 m² a 0,5 m)
    a = _box_raster(tmp_path / "nueva.tif", new); b = _box_raster(tmp_path / "antigua.tif", old)
    r = json.loads(s.compare_surfaces(str(a), str(b), threshold=0.2)[1])
    with rasterio.open(r["file"]) as ds:
        dod = ds.read(1, masked=True)
    assert dod.count() == 2500                                   # las celdas estables no se borran
    assert r["common_cells"] == 2500 and r["significant_cells"] == 100
    assert r["max_drop"] <= 0 and r["max_rise"] >= 1.0
    assert abs(r["mean_change"] - float((new - old).mean())) < 1e-3
    assert r["gain_m3"] == pytest.approx(100 * 0.25 * 1.0, rel=0.05) and r["loss_m3"] == 0
    with rasterio.open(r["significance_raster"]) as ds:
        assert int((ds.read(1) == 1).sum()) == 100


def test_h31_tin_ambiguity_marks_all_unstable_cells():
    """H31: con una perturbación de 0,5 mm, ninguna celda NO marcada cambia más de 0,1 m.
    Rejilla regular de puntos con una pared de 3 m: cuadriláteros exactamente cocirculares y no coplanares."""
    import json
    import pdal
    from topo_mcp import quality
    xs, ys = np.meshgrid(np.arange(0, 60, 0.7), np.arange(0, 60, 0.7))
    x, y = xs.ravel() + 500000.0, ys.ravel() + 4600000.0
    # Pared de 3 m a 45°: en los cuadrados que corta, una esquina queda alta y tres bajas, y las dos
    # diagonales dan Z distintas (1,5 m en el centro)
    z = 100 + 0.02 * (x - 500000) + np.where((x - 500000) + (y - 4600000) > 60.35, 3.0, 0.0)
    T, w, h = quality.grid_from_bounds(x.min(), y.min(), x.max(), y.max(), 1.0)
    grid = quality.pdal_grid(x.min(), y.min(), x.max(), y.max(), 1.0)

    import tempfile
    def tin_raster(xx, yy):
        a = np.zeros(len(xx), dtype=[("X", "f8"), ("Y", "f8"), ("Z", "f8")])
        a["X"], a["Y"], a["Z"] = xx, yy, z
        with tempfile.TemporaryDirectory() as td:
            f = str(Path(td) / "t.tif")
            pdal.Pipeline(json.dumps([{"type": "filters.delaunay"}, {"type": "filters.faceraster", "resolution": 1.0, **grid},
                                      {"type": "writers.raster", "filename": f, "data_type": "float32", "nodata": -9999}]),
                          arrays=[a]).execute()
            with rasterio.open(f) as ds:
                return ds.read(1)
    z0 = tin_raster(x, y)
    mask, info = quality.tin_ambiguous_cells(x, y, z, T, w, h)
    assert mask.any() and info["cuadrilateros_ambiguos"] > 0
    rng = np.random.default_rng(3)
    for _ in range(3):
        zp = tin_raster(x + rng.uniform(-5e-4, 5e-4, len(x)), y + rng.uniform(-5e-4, 5e-4, len(y)))
        ok = (z0 != -9999) & (zp != -9999)
        ok[[0, -1], :] = False; ok[:, [0, -1]] = False   # anillo exterior: el casco convexo cambia (no es H31)
        assert not (ok & ~mask & (np.abs(z0 - zp) > 0.1)).any()
