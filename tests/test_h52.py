"""H52: eje con abscisado (K0+000), perfil longitudinal y secciones transversales (criterios_H52_secciones.md).

Casos exactos: plano con eje oblicuo (bilineal de una función lineal), abscisado (suma de longitudes), circunferencia
de 360 tramos (bisectriz radial por simetría), talud a más de 1,5 celdas de la arista, sección en el 0 = perfil.
Además: cruces, huecos y bordes, errores de entrada, DXF leído de vuelta, resultado y registro.
"""
from __future__ import annotations

import csv
import json
import math
import sys
from pathlib import Path

from topo_mcp import env  # noqa: E402

env.configure()
import numpy as np  # noqa: E402
import pytest  # noqa: E402
from osgeo import gdal, ogr, osr  # noqa: E402

from topo_mcp import sections as sec  # noqa: E402
from topo_mcp import server as s  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_h49_2 import all_of, first, parse  # noqa: E402

X0, Y0 = 4880000.0, 2070000.0


# ------------------------------------------------------------------------------------------------ utilidades

def write_dtm(path: Path, f, size: float = 120.0, cell: float = 0.5, dtype=gdal.GDT_Float64, valid=None,
              epsg: int = 9377) -> Path:
    n = int(round(size / cell))
    c = np.arange(n) + 0.5
    xx, yy = np.meshgrid(X0 + c * cell, Y0 + size - c * cell)
    z = f(xx, yy)
    if valid is not None:
        z = np.where(valid(xx, yy), z, -9999.0)
    path.parent.mkdir(parents=True, exist_ok=True)
    ds = gdal.GetDriverByName("GTiff").Create(str(path), n, n, 1, dtype)
    ds.SetGeoTransform((X0, cell, 0.0, Y0 + size, 0.0, -cell))
    sr = osr.SpatialReference()
    sr.ImportFromEPSG(epsg)
    ds.SetSpatialRef(sr)
    b = ds.GetRasterBand(1)
    b.SetNoDataValue(-9999.0)
    b.WriteArray(z)
    ds = None
    return path


def plane(x, y):
    return 1000.0 + 0.03 * (x - X0) - 0.02 * (y - Y0)


def straight_axis(deg: float, x: float, y: float, L: float) -> list[list[float]]:
    a = math.radians(deg)
    return [[X0 + x, Y0 + y], [X0 + x + L * math.cos(a), Y0 + y + L * math.sin(a)]]


def run(dtm: Path, axis, **kw) -> dict:
    v, _ = sec.load_axis(axis, None)
    return sec.compute(dtm, v, kw.pop("interval", 20.0), kw.pop("left", 15.0), kw.pop("right", 15.0),
                       kw.pop("step", None), kw.pop("start", 0.0), kw.pop("at_vertices", True), kw.pop("reverse", False),
                       kw.pop("sep", ","), kw.pop("deflection", 5.0))


def sample_xy(c: dict) -> np.ndarray:
    return c["P"][:, None, :] + c["offsets"][None, :, None] * c["normal"][:, None, :]


def write_axis_file(path: Path, lines: list, epsg: int | None = 9377, driver: str = "GPKG", names=None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    ds = ogr.GetDriverByName(driver).CreateDataSource(str(path))
    sr = None
    if epsg:
        sr = osr.SpatialReference()
        sr.ImportFromEPSG(epsg)
    lyr = ds.CreateLayer("eje", sr, ogr.wkbLineString)
    if names and driver != "DXF":
        lyr.CreateField(ogr.FieldDefn("name", ogr.OFTString))
    for k, pts in enumerate(lines):
        f = ogr.Feature(lyr.GetLayerDefn())
        g = ogr.Geometry(ogr.wkbLineString)
        for x, y in pts:
            g.AddPoint_2D(float(x), float(y))
        f.SetGeometry(g)
        if names and driver != "DXF":
            f.SetField("name", names[k])
        lyr.CreateFeature(f)
    ds = None
    return path


# ------------------------------------------------------------------------------------------------ criterio 2

@pytest.mark.parametrize("dtype,tol", [(gdal.GDT_Float64, 1e-6), (gdal.GDT_Float32, 1e-4)])
def test_plane_oblique_axis(tmp_path, dtype, tol):
    dtm = write_dtm(tmp_path / "plano.tif", plane, dtype=dtype)
    c = run(dtm, straight_axis(31, 30, 30, 50.0))
    xy = sample_xy(c)
    err = np.abs(c["z"] - plane(xy[..., 0], xy[..., 1]))
    assert np.isfinite(c["z"]).all() and err.max() <= tol, err.max()
    # Perpendicular a la tangente y desplazamientos exactos.
    assert np.abs((c["tangent"] * c["normal"]).sum(1)).max() <= 1e-9
    d = np.hypot(*(xy - c["P"][:, None, :]).transpose(2, 0, 1))
    assert np.abs(d - np.abs(c["offsets"])[None, :]).max() <= 1e-9
    # Derecha = desplazamiento positivo, mirando en el sentido del abscisado.
    t, n = c["tangent"][0], c["normal"][0]
    assert t[0] * n[1] - t[1] * n[0] < 0                           # la normal está a la derecha de la tangente


# ------------------------------------------------------------------------------------------------ criterio 3

def seven_segments():
    rng = np.random.default_rng(52)
    pts = [np.array([X0 + 10.0, Y0 + 10.0])]
    h = 0.4
    for L in (11.37, 7.913, 13.21, 9.07, 12.663, 8.41, 10.999):
        d = rng.uniform(0.1, 0.5)                                   # giro de 6° a 29°: todos son PI
        h += d if rng.random() < 0.5 else -d
        pts.append(pts[-1] + L * np.array([math.cos(h), math.sin(h)]))
    return [list(p) for p in pts], 11.37 + 7.913 + 13.21 + 9.07 + 12.663 + 8.41 + 10.999


def test_stationing_and_reverse(tmp_path):
    dtm = write_dtm(tmp_path / "plano.tif", plane)
    axis, L = seven_segments()
    c = run(dtm, axis, start=1234.567, left=5, right=5)
    st = c["station"]
    assert abs(st[-1] - (1234.567 + L)) <= 1e-3 and abs(st[0] - 1234.567) <= 1e-9
    red = [i for i, k in enumerate(c["kind"]) if "redonda" in k]
    assert [c["labels"][i] for i in red[:3]] == ["K1+240", "K1+260", "K1+280"]
    # las abscisas no redondas (inicio, fin, vértices) van al centímetro: un rótulo no redondea una abscisa
    assert c["labels"][0] == "K1+234,57" and c["kind"][0] == "inicio"
    iv = next(i for i, k in enumerate(c["kind"]) if k == "vertice")
    assert c["labels"][iv] == sec.station_label(st[iv], 2, ",") and abs(st[iv] - round(st[iv])) > 0.005
    assert c["labels"][-1] == sec.station_label(1234.567 + L, 2, ",") == "K1+308,20"
    assert all(abs(st[i] / 20 - round(st[i] / 20)) * 20 <= 1e-3 for i in red)
    assert len(red) == int(math.floor((1234.567 + L) / 20) - math.ceil(1234.567 / 20) + 1)
    assert sum("vertice" in k for k in c["kind"]) == 6
    # reverse: abscisas desde el otro extremo y lados intercambiados.
    r = run(dtm, axis, start=1234.567, left=5, right=5, reverse=True)
    assert abs(r["station"][-1] - st[-1]) <= 1e-9
    np.testing.assert_allclose(r["P"][0], c["P"][-1], atol=1e-9)
    np.testing.assert_allclose(r["normal"][0], -c["normal"][-1], atol=1e-12)
    np.testing.assert_allclose(r["z"][0], c["z"][-1][::-1], atol=1e-9)   # la izquierda de uno es la derecha del otro


def test_station_label():
    assert sec.station_label(1240.0, 0, ",") == "K1+240"
    assert sec.station_label(12.5, 1, ",") == "K0+012,5"
    assert sec.station_label(999.96, 1, ".") == "K1+000.0"
    assert sec.station_label(0.0, 0, ",") == "K0+000"
    assert sec.station_label(1234.567, 2, ",") == "K1+234,57"
    assert sec.station_text(1240.0000004, 20.0, 0, ",") == "K1+240"
    assert sec.station_text(1234.567, 20.0, 0, ",") == "K1+234,57"
    assert sec.station_text(12.5, 2.5, 1, ",") == "K0+012,5"


def test_mtext_codes_to_plain_text():
    from topo_mcp import dxf_civil3d
    from topo_mcp.workspace import ToolError
    assert dxf_civil3d.mtext_plain("K1+235\\~\\~base\\~812\\~m") == "K1+235  base 812 m"
    assert dxf_civil3d.mtext_plain("a\\\\b\\{c\\}") == "a\\b{c}"
    assert dxf_civil3d.mtext_plain("812,5") == "812,5"
    for bad in ("uno\\Pdos", "\\H2;x", "{x}", "fin\\"):
        with pytest.raises(ToolError):
            dxf_civil3d.mtext_plain(bad)


# ------------------------------------------------------------------------------------------------ criterio 4

def circle(R: float, n: int = 360, cx: float = 60.0, cy: float = 60.0) -> list[list[float]]:
    a = np.arange(n + 1) * 2 * np.pi / n
    pts = np.c_[X0 + cx + R * np.cos(a), Y0 + cy + R * np.sin(a)]
    pts[-1] = pts[0]
    return pts.tolist()


def test_circle_sections_radial(tmp_path):
    dtm = write_dtm(tmp_path / "plano.tif", plane, size=160.0)
    c = run(dtm, circle(50.0, cx=80.0, cy=80.0), left=20, right=20, deflection=0.0)   # todos los vértices
    C = np.array([X0 + 80.0, Y0 + 80.0])
    rad = (c["P"] - C) / np.hypot(*(c["P"] - C).T)[:, None]
    ang = np.degrees(np.arcsin(np.clip(np.abs(rad[:, 0] * c["normal"][:, 1] - rad[:, 1] * c["normal"][:, 0]), 0, 1)))
    at_v = np.array([("vertice" in k) or k in ("inicio", "fin") or "inicio" in k or "fin" in k for k in c["kind"]])
    assert at_v.sum() >= 359 and ang[at_v].max() <= 1e-6, ang[at_v].max()
    # Entre vértices, perpendicular a su tramo.
    ax = c["axis"]
    k = ax._seg(c["s"])
    assert np.abs((ax.u[k] * c["normal"]).sum(1))[~at_v].max() <= 1e-9


def test_dense_curve_has_no_vertex_sections_by_default(tmp_path):
    """Con el umbral de deflexión por defecto (5°), los vértices de una curva densa (1° por vértice) no son PI: no hay
    secciones de vértice y, con R = 50 y ±20 m, 0 cruces (criterio 5)."""
    dtm = write_dtm(tmp_path / "plano.tif", plane, size=160.0)
    c = run(dtm, circle(50.0, cx=80.0, cy=80.0), left=20, right=20)
    assert not any("vertice" in k for k in c["kind"]) and len(c["crossing_pairs"]) == 0
    r = json.loads(s.cross_sections(str(dtm), circle(50.0, cx=80.0, cy=80.0), left_m=20, right_m=20)[1])
    assert r["crossing_pairs"] == 0 and r["vertex_sections"] == 0


def test_real_pi_30deg_crossing_is_reported(tmp_path):
    """Un PI real de 30° con una sección redonda a 0,5 m: se cruzan dentro del ancho y el aviso lo cuenta."""
    dtm = write_dtm(tmp_path / "plano.tif", plane)
    p0 = np.array([X0 + 10.0, Y0 + 30.0])
    pi = p0 + [40.5, 0.0]                                             # el PI a 40,5 m: la redonda K0+040 a 0,5 m
    p2 = pi + 40.0 * np.array([math.cos(math.radians(30)), math.sin(math.radians(30))])
    axis = [list(p0), list(pi), list(p2)]
    c = run(dtm, axis, left=20, right=20)
    i_pi = next(i for i, k in enumerate(c["kind"]) if "vertice" in k)
    i_40 = int(np.argmin(np.abs(c["station"] - 40.0)))
    assert abs(c["station"][i_pi] - 40.5) <= 1e-9 and abs(c["station"][i_40] - 40.0) <= 1e-9
    assert (min(i_pi, i_40), max(i_pi, i_40)) in c["crossing_pairs"]
    r = json.loads(s.cross_sections(str(dtm), axis, left_m=20, right_m=20)[1])
    assert r["crossing_pairs"] >= 1 and any("se cruzan" in w for w in r["warnings"])


# ------------------------------------------------------------------------------------------------ criterio 5

def test_crossing_sections_warned(tmp_path):
    dtm = write_dtm(tmp_path / "plano.tif", plane, size=160.0)
    c = run(dtm, circle(15.0, cx=80.0, cy=80.0), left=20, right=5)   # antihorario: la izquierda es el interior
    assert len(c["crossing_pairs"]) > 0 and (c["crosses"] > 0).any()
    r = json.loads(s.cross_sections(str(dtm), circle(15.0, cx=80.0, cy=80.0), left_m=20, right_m=5)[1])
    assert r["crossing_pairs"] == len(c["crossing_pairs"]) and any("se cruzan" in w for w in r["warnings"])
    ds = ogr.Open(r["gpkg"])
    lyr = ds.GetLayerByName("secciones")
    assert sum(f.GetField("cruza") for f in lyr) == r["crossing_sections"]


# ------------------------------------------------------------------------------------------------ criterio 6

def test_embankment_edge(tmp_path):
    a = math.radians(23)
    u = np.array([math.cos(a), math.sin(a)])
    nr = np.array([u[1], -u[0]])                                   # derecha del eje
    o = np.array([X0 + 30.0, Y0 + 40.0])

    def dist(x, y):
        return (x - o[0]) * nr[0] + (y - o[1]) * nr[1]

    def talud(x, y):
        d = dist(x, y)
        return np.where(d < 6.0, 1000 + 0.1 * d, 1000.6 + 0.5 * (d - 6.0))
    dtm = write_dtm(tmp_path / "talud.tif", talud)
    c = run(dtm, [list(o), list(o + 50 * u)], left=15, right=15)
    xy = sample_xy(c)
    d = dist(xy[..., 0], xy[..., 1])
    err = np.abs(c["z"] - talud(xy[..., 0], xy[..., 1]))
    far = np.abs(d - 6.0) > 1.5 * 0.5
    assert err[far].max() <= 1e-6, err[far].max()
    # El cambio de pendiente, a ≤ 1 celda de su desplazamiento: máximo de la segunda diferencia.
    for i in range(len(c["s"])):
        d2 = np.abs(np.diff(c["z"][i], 2))
        o_ = c["offsets"][1:-1][np.argmax(d2)]
        assert abs(o_ - 6.0) <= 0.5, (i, o_)


# ------------------------------------------------------------------------------------------------ criterio 7

def test_section_zero_equals_profile(tmp_path):
    def rough(x, y):
        return 1000 + 3 * np.sin((x - X0) / 7.0) * np.cos((y - Y0) / 5.0)
    dtm = write_dtm(tmp_path / "rugoso.tif", rough)
    axis, _ = seven_segments()
    c = run(dtm, axis, start=17.3, interval=10.0, left=8, right=6)
    p = c["profile"]
    j0 = int(np.flatnonzero(c["offsets"] == 0.0)[0])
    idx = np.searchsorted(p["s"], c["s"])
    assert np.array_equal(p["s"][idx], c["s"])                       # el perfil incluye las abscisas de las secciones
    assert np.abs(p["z"][idx] - c["z"][:, j0]).max() <= 1e-9
    assert np.array_equal(p["xy"][idx], c["P"])


# ------------------------------------------------------------------------------------------------ criterio 8

def test_no_data_and_axis_leaving_dtm(tmp_path):
    hole = lambda x, y: ~((np.abs(x - (X0 + 60)) < 5) & (np.abs(y - (Y0 + 50)) < 5))  # noqa: E731
    dtm = write_dtm(tmp_path / "hueco.tif", plane, valid=hole)
    # Eje que cruza el hueco y sale del MDT por el este.
    r = json.loads(s.cross_sections(str(dtm), [[X0 + 20, Y0 + 50], [X0 + 150, Y0 + 50]], left_m=10, right_m=10)[1])
    assert r["samples_no_data"] > 0 and r["sections_empty"] > 0 and r["sections_partial"] > 0
    assert any("parciales" in w for w in r["warnings"])
    with open(r["sections_csv"], encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert sum(q["z"] == "" for q in rows) == r["samples_no_data"]


def test_axis_input_errors(tmp_path):
    dtm = write_dtm(tmp_path / "plano.tif", plane)
    two = write_axis_file(tmp_path / "dos.gpkg", [straight_axis(0, 10, 10, 20), straight_axis(90, 30, 10, 20)],
                          names=["eje_norte", "eje_sur"])
    with pytest.raises(ToolError, match=r"2 líneas.*eje_norte.*eje_sur"):
        s.cross_sections(str(dtm), str(two))
    crs = write_axis_file(tmp_path / "crs.gpkg", [straight_axis(0, 10, 10, 20)], epsg=3116)
    with pytest.raises(ToolError, match="Reproyéctalo"):
        s.cross_sections(str(dtm), str(crs))
    dxf = write_axis_file(tmp_path / "eje.dxf", [straight_axis(10, 10, 10, 40)], epsg=None, driver="DXF")
    r = json.loads(s.cross_sections(str(dtm), str(dxf), left_m=5, right_m=5)[1])
    assert any("no declara CRS" in w for w in r["warnings"]) and r["sections"] >= 3
    for kw in ({"interval_m": 0}, {"left_m": -1}, {"left_m": 0, "right_m": 0}, {"step_m": 0},
               {"vertical_exaggeration": 0}, {"label_height_m": -2}):
        with pytest.raises(ToolError):
            s.cross_sections(str(dtm), straight_axis(0, 10, 10, 20), **kw)
    with pytest.raises(ToolError, match="dos vértices"):
        s.cross_sections(str(dtm), [[X0 + 10, Y0 + 10], [X0 + 10, Y0 + 10]])


# ------------------------------------------------------------------------------------------------ criterio 9

def test_dxf_readback(tmp_path):
    dtm = write_dtm(tmp_path / "plano.tif", lambda x, y: plane(x, y) + 2 * np.sin((x - X0) / 9.0))
    axis, _ = seven_segments()
    r = json.loads(s.cross_sections(str(dtm), axis, interval_m=10, left_m=8, right_m=6, vertical_exaggeration=2.0,
                                    start_station_m=1234.567)[1])
    p = parse(Path(r["dxf"]))
    assert p["header"]["$MEASUREMENT"] == "1" and p["header"]["$INSUNITS"] == "6"
    names = {first(rec, 2) for rec in p["tables"]["LAYER"]}
    assert set(sec.DXF_LAYERS_NAMES if hasattr(sec, "DXF_LAYERS_NAMES") else [n for n, _, _ in sec.DXF_LAYERS]) <= names
    assert len(p["handles"]) == len(set(p["handles"]))
    texts = [e for e in p["entities"] if e[0][1] == "TEXT"]
    assert texts and all(-90 < float(first(e, 50)) <= 90 for e in texts)
    assert not [e for e in p["entities"] if e[0][1] == "MTEXT"]
    assert not [first(e, 1) for e in texts if "\\" in first(e, 1)]        # sin códigos de MTEXT literales
    assert any("  base " in first(e, 1) for e in texts if first(e, 8) == "SECCION_TEXTO")
    lab = {first(e, 1) for e in texts if first(e, 8) == "ABSCISA_TEXTO"}
    assert "K1+240" in lab and len(lab) == r["sections"]
    # Polilíneas de sección = CSV (≤ 1 mm, con la exageración y el origen del resumen).
    with open(r["summary_csv"], encoding="utf-8") as f:
        summ = list(csv.DictReader(f))
    with open(r["sections_csv"], encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    polys = [e for e in p["entities"] if e[0][1] == "LWPOLYLINE" and first(e, 8) == "SECCION_PERFIL"]
    assert len(polys) == r["profile_polylines"] == r["sections"]
    for e, sm in zip(polys, summ):
        ox, oy, zb = float(sm["dxf_origen_x"]), float(sm["dxf_origen_y"]), float(sm["dxf_cota_base"])
        mine = [q for q in rows if q["abscisa_m"] == sm["abscisa_m"]]
        want = np.array([[ox + float(q["desplazamiento_m"]), oy + (float(q["z"]) - zb) * 2.0] for q in mine])
        xs = np.array([float(v) for v in all_of(e, 10)])
        ys = np.array([float(v) for v in all_of(e, 20)])
        assert np.abs(np.c_[xs, ys] - want).max() <= 0.001 + 2e-4
    msgs = []
    gdal.PushErrorHandler(lambda cls, no, msg: msgs.append(msg))
    try:
        ds = ogr.Open(r["dxf"])
        n = sum(1 for _ in ds.GetLayer(0))
    finally:
        gdal.PopErrorHandler()
    assert n > 0 and not msgs, msgs


# ------------------------------------------------------------------------------------------------ criterios 10 y 11

def test_result_and_log(tmp_path):
    dtm = write_dtm(tmp_path / "plano.tif", plane)
    axis, L = seven_segments()
    r = json.loads(s.cross_sections(str(dtm), axis, start_station_m=1234.567, output_formats=["csv", "gpkg"])[1])
    for k in ("sections", "axis_length_m", "station_start_m", "station_end_m", "samples_no_data", "crossing_pairs",
              "fraction_measured", "profile_csv", "profile_png", "sections_csv", "summary_csv", "gpkg"):
        assert k in r, k
    assert "dxf" not in r and abs(r["axis_length_m"] - L) <= 1e-3
    out = Path(r["gpkg"]).parent
    log = [json.loads(q) for q in (out / "jobs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert log[-1]["tool"] == "cross_sections" and log[-1]["result"]["sections"] == r["sections"]
    ds = ogr.Open(r["gpkg"])
    assert {ds.GetLayer(i).GetName() for i in range(ds.GetLayerCount())} == {"eje", "secciones", "abscisas"}
    assert ds.GetLayerByName("secciones").GetFeatureCount() == r["sections"]


def test_confidence_per_sample(tmp_path):
    dtm = write_dtm(tmp_path / "plano.tif", plane)
    conf = dtm.with_name(dtm.stem + "_confianza.tif")
    src = gdal.Open(str(dtm))
    d = gdal.GetDriverByName("GTiff").CreateCopy(str(conf), src)
    b = d.GetRasterBand(1)
    a = np.full((src.RasterYSize, src.RasterXSize), 0.25)
    a[:, : src.RasterXSize // 2] = 3.0                                # la mitad oeste, lejos del dato
    b.WriteArray(a)
    d = None
    src = None
    r = json.loads(s.cross_sections(str(dtm), [[X0 + 10, Y0 + 60], [X0 + 110, Y0 + 60]], left_m=5, right_m=5)[1])
    assert r["confidence_raster"] == str(conf)
    assert 0.3 < r["fraction_within_1_cell"] < 0.7
