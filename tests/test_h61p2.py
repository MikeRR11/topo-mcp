"""H61 paso 2: spot_heights. Soluciones cerradas 6(a)–(f): rejilla en un plano y un polígono girado, exclusión por la
confianza, colina gaussiana, llano con ruido, lectura de vuelta del DXF y del CSV PNEZD, y sin confianza; mesetas,
relieve frente al anillo, rótulos, errores, productos e informe."""

from __future__ import annotations

import csv
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# topo_mcp antes que osgeo: topo_mcp.env define GDAL_DATA (la plantilla header.dxf del DXF) antes de que GDAL arranque
from topo_mcp import server as s  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402

import numpy as np  # noqa: E402
import pytest  # noqa: E402
import rasterio  # noqa: E402
from osgeo import ogr  # noqa: E402
from rasterio.transform import from_origin  # noqa: E402
from shapely import affinity  # noqa: E402
from shapely.geometry import Point, box  # noqa: E402

X0, Y0 = 500000.0, 4500000.0           # coordenadas genéricas en ETRS89 / UTM 30N
RES = 0.5
N = 400                                 # 200 × 200 m


def centers(n=N):
    xs = X0 + (np.arange(n) + 0.5) * RES
    ys = Y0 + n * RES - (np.arange(n) + 0.5) * RES
    return np.meshgrid(xs, ys)


def write_tif(path: Path, z: np.ndarray, nodata=-9999.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(path, "w", driver="GTiff", height=z.shape[0], width=z.shape[1], count=1, dtype="float64",
                       crs="EPSG:25830", transform=from_origin(X0, Y0 + z.shape[0] * RES, RES, RES), nodata=nodata) as d:
        d.write(np.where(np.isfinite(z), z, nodata), 1)
    return path


def layer_rows(gpkg: str, name: str) -> list[dict]:
    ds = ogr.Open(gpkg)
    lyr = ds.GetLayerByName(name)
    out = []
    for f in lyr:
        g = f.GetGeometryRef()
        out.append({"x": g.GetX(), "y": g.GetY(), "gz": g.GetZ(), **{k: f.GetField(k) for k in f.keys()}})
    ds = None
    return out


def outs(r):
    o = r["archivos_salida"]
    return next(p for p in o if p.endswith(".gpkg")), next(p for p in o if p.endswith(".csv")), next(p for p in o if p.endswith(".dxf"))


def hill(x, y, cx=X0 + 100.2, cy=Y0 + 99.9, h=20.0, sig=15.0):
    return 100 + h * np.exp(-((x - cx) ** 2 + (y - cy) ** 2) / (2 * sig ** 2))


# ------------------------------------------------------------------------------------------------ 6(a)

def test_6a_plane_in_rotated_polygon(tmp_path):
    x, y = centers()
    a, b, c = 120.0, 0.031, -0.017
    f = write_tif(tmp_path / "pl.tif", a + b * (x - X0) + c * (y - Y0))
    poly = affinity.rotate(box(X0 + 40, Y0 + 50, X0 + 160, Y0 + 130), 27.0, origin="centroid")
    sp = 2.5
    r = s.spot_heights(str(f), spacing_m=sp, polygon_wkt=poly.wkt)
    rows = layer_rows(outs(r)[0], "cotas")
    # referencia independiente: múltiplos de s estrictamente dentro del polígono
    x0, y0, x1, y1 = poly.bounds
    exp = {(i * sp, j * sp) for i in range(math.ceil(x0 / sp), math.floor(x1 / sp) + 1)
           for j in range(math.ceil(y0 / sp), math.floor(y1 / sp) + 1) if poly.contains(Point(i * sp, j * sp))}
    got = {(q["x"], q["y"]) for q in rows}
    assert got == exp and len(rows) == len(exp) == r["cotas"]["rejilla"]
    assert all(q["x"] / sp == round(q["x"] / sp) and q["y"] / sp == round(q["y"] / sp) for q in rows)
    zt = np.array([a + b * (q["x"] - X0) + c * (q["y"] - Y0) for q in rows])
    assert np.max(np.abs(np.array([q["z"] for q in rows]) - zt)) <= 1e-6
    assert all(q["tipo"] == "rejilla" for q in rows)


# ------------------------------------------------------------------------------------------------ 6(b)

def test_6b_confidence_excludes_exactly(tmp_path):
    x, y = centers()
    f = write_tif(tmp_path / "m.tif", 100 + 0.01 * (x - X0))
    d = 0.05 * (x - X0)                                         # 0 a 10 m de distancia al suelo, hacia el este
    d[(y - Y0) > 150] = -9999.0                                 # franja norte sin dato de confianza
    conf = write_tif(tmp_path / "otra" / "conf.tif", d)
    r = s.spot_heights(str(f), spacing_m=5.0, confidence_raster=str(conf))
    gp = outs(r)[0]
    kept, excl = layer_rows(gp, "cotas"), layer_rows(gp, "excluidas")
    pts = [(i * 5.0, j * 5.0) for i in range(math.ceil(X0 / 5), math.floor((X0 + 200) / 5) + 1)
           for j in range(math.ceil(Y0 / 5), math.floor((Y0 + 200) / 5) + 1)]
    pts = [(px, py) for px, py in pts if X0 <= px < X0 + 200 and Y0 < py <= Y0 + 200]

    def dcell(px, py):
        c, rr = int((px - X0) // RES), int((Y0 + 200 - py) // RES)
        return float(d[rr, c])
    exp_ex = {(px, py) for px, py in pts if dcell(px, py) == -9999.0 or dcell(px, py) > 2.0}
    assert {(q["x"], q["y"]) for q in excl} == exp_ex
    assert {(q["x"], q["y"]) for q in kept} == set(pts) - exp_ex
    assert all(q["d_suelo_m"] <= 2.0 for q in kept)
    assert r["excluidas"] == len(exp_ex)
    assert {q["motivo"] for q in excl} == {"d_suelo > 2 m", "sin dato de confianza en el punto"}


def test_sibling_confidence_is_used(tmp_path):
    x, y = centers()
    f = write_tif(tmp_path / "dtm_0.5m.tif", 100 + 0.01 * (x - X0))
    write_tif(tmp_path / "dtm_0.5m_confianza.tif", np.where((x - X0) > 100, 5.0, 0.0))
    r = s.spot_heights(str(f), spacing_m=10.0)
    assert r["confianza"].endswith("dtm_0.5m_confianza.tif")
    assert r["excluidas"] > 0 and not any("confianza.tif" in w for w in r["avisos"])


# ------------------------------------------------------------------------------------------------ 6(c) y mesetas

def test_6c_gaussian_hill_one_summit(tmp_path):
    x, y = centers()
    f = write_tif(tmp_path / "h.tif", hill(x, y))
    r = s.spot_heights(str(f), extreme_radius_m=10.0, extreme_min_relief_m=1.0)
    rows = layer_rows(outs(r)[0], "cotas")
    tops = [q for q in rows if q["tipo"] == "cumbre"]
    assert len(tops) == 1 and not [q for q in rows if q["tipo"] == "fondo"]
    assert math.hypot(tops[0]["x"] - (X0 + 100.2), tops[0]["y"] - (Y0 + 99.9)) < RES
    # el relieve es frente a la MEDIA DEL ANILLO de radio R (una celda de ancho), calculada aquí aparte
    z = hill(x, y)
    dd = np.hypot(x - tops[0]["x"], y - tops[0]["y"])
    ring = (dd <= 10.0 + 1e-9) & (dd > 10.0 - RES + 1e-9)
    assert tops[0]["relieve_m"] == pytest.approx(tops[0]["z"] - z[ring].mean(), abs=1e-9)
    inv = write_tif(tmp_path / "inv" / "h.tif", 200 - hill(x, y))
    r2 = s.spot_heights(str(inv), extreme_radius_m=10.0, extreme_min_relief_m=1.0)
    rows2 = layer_rows(outs(r2)[0], "cotas")
    assert [q["tipo"] for q in rows2] == ["fondo"]


def test_plateau_gives_no_summit(tmp_path):
    x, y = centers()
    f = write_tif(tmp_path / "m.tif", np.minimum(hill(x, y), 115.0))       # techo plano
    r = s.spot_heights(str(f), extreme_radius_m=10.0, extreme_min_relief_m=1.0)
    assert r["cotas"]["cumbre"] == 0 and "meseta" in r["extremos"]["mesetas"]


def test_relief_threshold_is_against_the_ring_mean(tmp_path):
    """Una colina (h = 3 m, σ = 6 m) sobre un plano del 5 %: el pico supera la media del anillo de 10 m en ~2,25 m y el
    mínimo del disco en ~2,75 m. Con Δh = 2,5 m no es cumbre; con Δh = 2,0 m sí."""
    x, y = centers()
    z = hill(x, y, h=3.0, sig=6.0) + 0.05 * (x - X0)
    f = write_tif(tmp_path / "t.tif", z)
    r = s.spot_heights(str(f), extreme_radius_m=10.0, extreme_min_relief_m=2.5)
    assert r["cotas"]["cumbre"] == 0
    r2 = s.spot_heights(str(f), extreme_radius_m=10.0, extreme_min_relief_m=2.0)
    assert r2["cotas"]["cumbre"] == 1


# ------------------------------------------------------------------------------------------------ 6(d)

def test_6d_flat_noise(tmp_path):
    rng = np.random.default_rng(3)
    f = write_tif(tmp_path / "n.tif", 100 + rng.normal(0, 0.03, (N, N)))
    r = s.spot_heights(str(f), extreme_radius_m=5.0, extreme_min_relief_m=0.5, sigma_z_m=0.03)
    assert r["cotas"]["cumbre"] == 0 and r["cotas"]["fondo"] == 0
    assert not any("no separa" in w for w in r["avisos"])
    r2 = s.spot_heights(str(f), extreme_radius_m=5.0, extreme_min_relief_m=0.1, sigma_z_m=0.03)
    assert any(w.startswith("Δh no separa los extremos del ruido") for w in r2["avisos"])
    assert r2["cotas"]["cumbre"] > 10 and r2["cotas"]["fondo"] > 10


# ------------------------------------------------------------------------------------------------ 6(e)

def test_6e_dxf_and_pnezd_read_back(tmp_path):
    x, y = centers()
    f = write_tif(tmp_path / "h.tif", hill(x, y))
    r = s.spot_heights(str(f), spacing_m=20.0, extreme_radius_m=10.0, extreme_min_relief_m=1.0, decimals=3,
                       label_decimal_sep=".")
    gp, cs, dx = outs(r)
    rows = layer_rows(gp, "cotas")
    ds = ogr.Open(dx)
    lyr = ds.GetLayer(0)
    pts, texts = [], []
    for ft in lyr:
        g = ft.GetGeometryRef()
        if ft.GetField("Text"):
            texts.append((ft.GetField("Layer"), ft.GetField("Text")))
        else:
            pts.append((ft.GetField("Layer"), g.GetX(), g.GetY(), g.GetZ()))
    ds = None
    assert len(pts) == len(rows) == len(texts)
    layer = {"rejilla": "COTA_REJILLA", "cumbre": "COTA_CUMBRE", "fondo": "COTA_FONDO"}
    for (ly, px, py, pz), q in zip(pts, rows):
        assert ly == layer[q["tipo"]] and abs(px - q["x"]) <= 1e-6 and abs(py - q["y"]) <= 1e-6
        assert abs(pz - q["z"]) <= 1e-6
    assert sorted(t for _, t in texts) == sorted(q["etiqueta"] for q in rows)
    assert all(len(q["etiqueta"].split(".")[1]) == 3 for q in rows)
    # PNEZD: número, NORTE, ESTE, cota con 3 decimales, descripción
    lines = list(csv.reader(open(cs, encoding="utf-8")))
    top = next(q for q in rows if q["tipo"] == "cumbre")
    k = rows.index(top)
    assert lines[k] == [str(k + 1), f"{top['y']:.3f}", f"{top['x']:.3f}", f"{top['z']:.3f}", "cumbre"]
    g0 = rows[0]
    assert float(lines[0][1]) == pytest.approx(g0["y"], abs=1e-3) and float(lines[0][2]) == pytest.approx(g0["x"], abs=1e-3)
    assert float(lines[0][1]) > 4e6 > float(lines[0][2])                     # norte (4 500 000) antes que este (500 000)


def test_decimals_and_separator(tmp_path):
    x, y = centers()
    f = write_tif(tmp_path / "p.tif", 100.123456 + 0.0 * x)
    r0 = s.spot_heights(str(f), spacing_m=50.0, decimals=0)
    r2 = s.spot_heights(str(f), spacing_m=50.0)
    e0 = {q["etiqueta"] for q in layer_rows(outs(r0)[0], "cotas")}
    e2 = {q["etiqueta"] for q in layer_rows(outs(r2)[0], "cotas")}
    assert e0 == {"100"} and e2 == {"100,12"}


# ------------------------------------------------------------------------------------------------ 6(f) y errores

def test_6f_without_confidence(tmp_path):
    x, y = centers()
    f = write_tif(tmp_path / "m.tif", 100 + 0.01 * (x - X0))
    r = s.spot_heights(str(f), spacing_m=10.0)
    assert r["confianza"] is None and r["excluidas"] == 0
    assert any("no se sabe qué cotas están interpoladas" in w for w in r["avisos"])
    assert all(q["d_suelo_m"] is None for q in layer_rows(outs(r)[0], "cotas"))


def test_errors(tmp_path):
    x, y = centers()
    f = write_tif(tmp_path / "m.tif", 100 + 0.01 * (x - X0))
    with pytest.raises(ToolError, match="Indica spacing_m"):
        s.spot_heights(str(f))
    with pytest.raises(ToolError, match="necesitan los dos parámetros"):
        s.spot_heights(str(f), extreme_radius_m=10.0)
    with pytest.raises(ToolError, match="necesitan los dos parámetros"):
        s.spot_heights(str(f), spacing_m=10.0, extreme_min_relief_m=1.0)
    with pytest.raises(ToolError, match="decimals"):
        s.spot_heights(str(f), spacing_m=10.0, decimals=9)
    with pytest.raises(ToolError, match="spacing_m"):
        s.spot_heights(str(f), spacing_m=0)
    with pytest.raises(ToolError, match="al menos la resolución"):
        s.spot_heights(str(f), extreme_radius_m=0.2, extreme_min_relief_m=1.0)


# ------------------------------------------------------------------------------------------------ productos e informe

def test_products_registry_and_report(tmp_path):
    x, y = centers()
    f = write_tif(tmp_path / "h.tif", hill(x, y))
    r = s.spot_heights(str(f), spacing_m=25.0, extreme_radius_m=10.0, extreme_min_relief_m=1.0)
    names = {Path(p).name for p in r["archivos_salida"]}
    assert names == {"h_cotas.gpkg", "h_cotas.csv", "h_cotas.dxf"}
    ds = ogr.Open(outs(r)[0])
    assert {ds.GetLayer(i).GetName() for i in range(ds.GetLayerCount())} == {"cotas", "excluidas"}
    assert ogr.GT_HasZ(ds.GetLayerByName("cotas").GetGeomType())
    ds = None
    jobs = [json.loads(q) for q in (tmp_path / "topo_out" / "jobs.jsonl").read_text(encoding="utf-8").splitlines()]
    j = [q for q in jobs if q["tool"] == "spot_heights"][-1]
    assert {m["name"] for m in j["outputs_meta"]} == names
    rep = s.make_report(str(tmp_path), products=[outs(r)[0]])
    html = Path(rep["html"]).read_text(encoding="utf-8")
    assert "spot_heights" in html and "excluidas" in html
