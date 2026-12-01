"""H61 paso 1: terrain_derivatives. Soluciones cerradas 9(a)–(f): planos, cono, suelo de ruido, clases en un polígono girado,
identidad al bit con gdal.DEMProcessing y agregación; convenciones, productos, errores e informe."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest
import rasterio
from osgeo import gdal, ogr
from rasterio.transform import from_origin
from shapely import affinity
from shapely.geometry import box

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from topo_mcp import derivatives as dv, server as s  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402

X0, Y0 = 500000.0, 4500000.0           # coordenadas genéricas en ETRS89 / UTM 30N
RES = 0.5
N = 200


def centers(n=N, res=RES):
    xs = X0 + (np.arange(n) + 0.5) * res
    ys = Y0 + n * res - (np.arange(n) + 0.5) * res
    return np.meshgrid(xs, ys)


def write_tif(path: Path, z: np.ndarray, res=RES, dtype="float64") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(path, "w", driver="GTiff", height=z.shape[0], width=z.shape[1], count=1, dtype=dtype,
                       crs="EPSG:25830", transform=from_origin(X0, Y0 + z.shape[0] * res, res, res), nodata=-9999.0) as d:
        d.write(np.where(np.isfinite(z), z, -9999.0).astype(dtype), 1)
    return path


def plane(slope, az_down):
    """Plano de pendiente slope (m/m) que BAJA hacia az_down (grados desde el norte, horario), con cota 0 en el centro.
    gdal.DEMProcessing calcula en float32: con cotas de ~130 m el redondeo (1,5e-5 m) da ~0,002 % de pendiente (hecho 1 de la
    DT); centrado en 0 (|z| ≤ 21 m), el redondeo baja a ~2e-6 m y la prueba mide el algoritmo, no el float32."""
    x, y = centers()
    t = math.radians(az_down)
    xc, yc = X0 + N * RES / 2, Y0 + N * RES / 2
    return -slope * ((x - xc) * math.sin(t) + (y - yc) * math.cos(t))


def out(r, key):
    return next(Path(p) for p in r["archivos_salida"] if p.endswith(f"_{key}.tif"))


def band(p):
    with rasterio.open(p) as d:
        return d.read(1).astype("float64"), d.nodata


def interior(a, m=2):
    return a[m:-m, m:-m]


def angdiff(a, b):
    return np.abs((a - b + 180) % 360 - 180)


# ------------------------------------------------------------------------------------------------ 9(a)

@pytest.mark.parametrize("sl", [0.02, 0.15, 0.60])
@pytest.mark.parametrize("az", [0, 45, 200, 270])
def test_9a_planes(tmp_path, sl, az):
    f = write_tif(tmp_path / "p.tif", plane(sl, az))
    r = s.terrain_derivatives(str(f), products=["pendiente", "orientacion"])
    sp, _ = band(out(r, "pendiente"))
    ap, _ = band(out(r, "orientacion"))
    assert np.max(np.abs(interior(sp) - 100 * sl)) <= 1e-3
    assert np.max(angdiff(interior(ap), az)) <= 1e-3


def test_aspect_convention_rising_east_is_270(tmp_path):
    x, y = centers()
    f = write_tif(tmp_path / "e.tif", 100 + 0.1 * (x - X0))
    r = s.terrain_derivatives(str(f), products=["orientacion"])
    a, _ = band(out(r, "orientacion"))
    assert np.allclose(interior(a), 270.0, atol=1e-6)
    f2 = write_tif(tmp_path / "n.tif", 100 + 0.1 * (y - Y0))
    a2, _ = band(out(s.terrain_derivatives(str(f2), products=["orientacion"]), "orientacion"))
    assert np.allclose(interior(a2), 180.0, atol=1e-6)
    assert "descendente" in r["orientacion"]["convencion"]


# ------------------------------------------------------------------------------------------------ 9(b)

def test_9b_cone(tmp_path):
    R, h = 40.0, 20.0
    x, y = centers()
    cx, cy = X0 + 50, Y0 + 50
    rr = np.hypot(x - cx, y - cy)
    f = write_tif(tmp_path / "c.tif", 100 + np.where(rr < R, h * (1 - rr / R), 0.0))
    r = s.terrain_derivatives(str(f), products=["pendiente", "orientacion"])
    sp, _ = band(out(r, "pendiente"))
    ap, _ = band(out(r, "orientacion"))
    m = (rr > 2 * RES * math.sqrt(2) + 2 * RES) & (rr < R - 2 * RES * math.sqrt(2) - 2 * RES)
    assert np.max(np.abs(sp[m] - 100 * h / R)) <= 0.5
    radial = np.degrees(np.arctan2(x - cx, y - cy)) % 360          # hacia fuera: la bajada
    assert np.max(angdiff(ap[m], radial[m])) <= 0.5


# ------------------------------------------------------------------------------------------------ 9(c)

def test_9c_noise_floor_on_flat_ground(tmp_path):
    sigma = 0.03
    rng = np.random.default_rng(1)
    z = 100 + rng.normal(0, sigma, (400, 400))
    f = write_tif(tmp_path / "ll.tif", z)
    r = s.terrain_derivatives(str(f), products=["pendiente", "orientacion"], slope_classes=[3, 12], sigma_z_m=sigma)
    sp, nod = band(out(r, "pendiente"))
    v = sp[sp != nod]
    assert v.size >= 1e5
    sg = 0.433 * sigma / RES
    assert abs(v.mean() - 100 * sg * math.sqrt(math.pi / 2)) <= 0.02 * 100 * sg * math.sqrt(math.pi / 2)
    assert abs(np.percentile(v, 95) - 100 * 2.448 * sg) <= 0.03 * 100 * 2.448 * sg
    nf = r["suelo_ruido"]
    assert nf["sigma_g_m_m"] == pytest.approx(math.sqrt(12) / 8 * sigma / RES)
    assert nf["media_llano"] == pytest.approx(100 * nf["sigma_g_m_m"] * math.sqrt(math.pi / 2))
    assert nf["p95_llano"] == pytest.approx(100 * nf["sigma_g_m_m"] * math.sqrt(-2 * math.log(0.05)))
    assert any(w.startswith("Las clases por debajo de 3 pct no se distinguen del ruido") for w in r["avisos"])
    # orientación indefinida por debajo del umbral de llano (el P95)
    a, anod = band(out(r, "orientacion"))
    assert r["orientacion"]["umbral_llano"] == pytest.approx(nf["p95_llano"])
    assert np.all(a[(sp < nf["p95_llano"]) & (sp != nod)] == anod)
    assert (a != anod).mean() == pytest.approx(0.05, abs=0.01)


def test_no_sigma_unknown_noise_floor(tmp_path):
    f = write_tif(tmp_path / "p.tif", plane(0.1, 30))
    r = s.terrain_derivatives(str(f))
    assert r["suelo_ruido"].startswith("suelo de ruido desconocido")
    assert any("Suelo de ruido desconocido" in w for w in r["avisos"])
    assert r["orientacion"]["umbral_llano"] == 0.0


# ------------------------------------------------------------------------------------------------ 9(d)

def test_9d_classes_in_a_rotated_polygon(tmp_path):
    x, y = centers()
    xm = X0 + 50.0                                              # quiebre en un borde de celda
    z = np.where(x < xm, 100 + 0.05 * (x - X0), 100 + 0.05 * 50 + 0.20 * (x - xm))
    f = write_tif(tmp_path / "dos.tif", z)
    poly = affinity.rotate(box(xm - 30, Y0 + 20, xm + 30, Y0 + 80), 23.0, origin=(xm, Y0 + 50))
    r = s.terrain_derivatives(str(f), products=["pendiente"], slope_classes=[10.0], polygon_wkt=poly.wkt)
    t = r["clases"]
    left = poly.intersection(box(X0, Y0, xm, Y0 + 100)).area
    right = poly.area - left
    rows = (poly.bounds[3] - poly.bounds[1]) / RES
    tol = rows * RES * RES
    c1, c2 = t["clases"]
    assert (c1["desde"], c1["hasta"], c2["desde"], c2["hasta"]) == (0.0, 10.0, 10.0, None)
    assert abs(c1["area_m2"] - left) <= tol and abs(c2["area_m2"] - right) <= tol
    assert t["area_total_m2"] == pytest.approx(poly.area, rel=1e-9) and t["area"] == "poligono"
    assert c1["area_m2"] + c2["area_m2"] + t["sin_dato_m2"] == pytest.approx(poly.area, rel=1e-9)
    # GPKG y CSV
    gp = next(p for p in r["archivos_salida"] if p.endswith(".gpkg"))
    ds = ogr.Open(gp)
    lyr = ds.GetLayer(0)
    vals = {(f.GetField("clase"), f.GetField("intervalo")) for f in lyr}
    assert vals == {(1, "[0, 10)"), (2, "[10, ∞)")}
    ds = None
    csvp = next(p for p in r["archivos_salida"] if p.endswith(".csv"))
    assert Path(csvp).read_text(encoding="utf-8").splitlines()[0] == "clase,desde,hasta,unidades,area_m2,pct"


def test_classes_half_open_intervals():
    v = np.array([0.0, 2.999, 3.0, 11.9, 12.0, 400.0])
    c = dv.classify(v, np.ones(v.size, bool), [3.0, 12.0])
    assert c.tolist() == [1, 1, 2, 2, 3, 3]
    assert dv.classify(v, np.zeros(v.size, bool), [3.0]).tolist() == [0] * 6


def test_classes_footprint_and_nodata(tmp_path):
    z = plane(0.15, 120)
    z[90:100, 90:100] = np.nan                                  # hueco interior: sin dato dentro de la huella
    f = write_tif(tmp_path / "h.tif", z)
    r = s.terrain_derivatives(str(f), products=["pendiente"], slope_classes=[10, 20])
    t = r["clases"]
    assert t["area"] == "huella con dato" and t["area_total_m2"] == pytest.approx(N * N * RES * RES)
    assert t["clases"][1]["area_m2"] > 0 and t["sin_dato_m2"] == pytest.approx((4 * (N - 1) + 12 * 12 - 0) * RES * RES)


# ------------------------------------------------------------------------------------------------ 9(e)

@pytest.mark.parametrize("units", ["pct", "deg"])
def test_9e_bit_identical_to_gdal(tmp_path, units):
    x, y = centers()
    rng = np.random.default_rng(5)
    z = 100 + 5 * np.sin((x - X0) / 13) * np.cos((y - Y0) / 9) + rng.normal(0, 0.02, x.shape)
    z[50:53, 70:74] = np.nan
    f = write_tif(tmp_path / "e.tif", z, dtype="float32")
    r = s.terrain_derivatives(str(f), slope_units=units, hillshade_azimuth=300, hillshade_altitude=35)
    ref = {}
    for mode, kw in (("slope", {"slopeFormat": "percent" if units == "pct" else "degree"}), ("aspect", {}),
                     ("hillshade", {"azimuth": 300, "altitude": 35})):
        p = tmp_path / f"ref_{mode}.tif"
        gdal.DEMProcessing(str(p), str(f), mode, alg="Horn", computeEdges=False, **kw)
        ref[mode] = rasterio.open(p).read(1)
    for key, mode in (("pendiente", "slope"), ("orientacion", "aspect"), ("sombreado", "hillshade")):
        with rasterio.open(out(r, key)) as d:
            got = d.read(1)
        assert got.dtype == ref[mode].dtype and np.array_equal(got.view(np.uint8), ref[mode].view(np.uint8)), key
    # sin computeEdges: el borde queda sin dato (796 de 40 000)
    sp, nod = band(out(r, "pendiente"))
    assert int((sp[[0, -1], :] == nod).sum() + (sp[1:-1, [0, -1]] == nod).sum()) == 796
    assert "visual" in r["sombreado"]["rotulo"]


# ------------------------------------------------------------------------------------------------ 9(f)

def test_9f_analysis_cell(tmp_path):
    sigma = 0.03
    rng = np.random.default_rng(2)
    z = 100 + rng.normal(0, sigma, (600, 600))
    f = write_tif(tmp_path / "ag.tif", z)
    r = s.terrain_derivatives(str(f), products=["pendiente"], analysis_cell_m=2 * RES, sigma_z_m=sigma)
    assert r["resolucion_analisis_m"] == 2 * RES and r["agregacion_k"] == 2
    sp, nod = band(out(r, "pendiente"))
    assert sp.shape == (300, 300)
    v = sp[sp != nod] / 100
    sg_measured = v.mean() / math.sqrt(math.pi / 2)
    sg = 0.433 * (sigma / 2) / (2 * RES)
    assert abs(sg_measured - sg) <= 0.03 * sg, (sg_measured, sg)
    assert r["suelo_ruido"]["sigma_g_m_m"] == pytest.approx(math.sqrt(12) / 8 * (sigma / 2) / (2 * RES))
    with rasterio.open(out(r, "pendiente")) as d, rasterio.open(f) as o:
        assert d.transform.c == o.transform.c and d.transform.f == o.transform.f and d.transform.a == 2 * RES


def test_aggregate_incomplete_blocks(tmp_path):
    z = np.arange(5 * 5, dtype=float).reshape(5, 5)
    z[0, 0] = np.nan
    f = write_tif(tmp_path / "a5.tif", z)
    dst = tmp_path / "ag.tif"
    dv.aggregate(f, 2, dst)
    a, nod = band(dst)
    assert a.shape == (3, 3)
    assert a[0, 0] == nod and a[0, 1] == pytest.approx(np.mean([2, 3, 7, 8]))
    assert (a[2, :] == nod).all() and (a[:, 2] == nod).all()               # bloques incompletos fuera del ráster


# ------------------------------------------------------------------------------------------------ criterios 1, 7 y 8

def test_errors(tmp_path):
    f = write_tif(tmp_path / "p.tif", plane(0.1, 0))
    for kw, msg in (({"products": ["curvatura"]}, "products"), ({"slope_classes": [5, 3]}, "creciente"),
                    ({"slope_classes": [0, 3]}, "> 0"), ({"analysis_cell_m": 0.75}, "múltiplo entero"),
                    ({"polygon_wkt": box(X0, Y0, X0 + 10, Y0 + 10).wkt}, "slope_classes"),
                    ({"slope_units": "rad"}, "slope_units"), ({"slope_classes": [95], "slope_units": "deg"}, "< 90")):
        with pytest.raises(ToolError, match=msg):
            s.terrain_derivatives(str(f), **kw)


def test_products_registry_and_report(tmp_path):
    f = write_tif(tmp_path / "p.tif", plane(0.15, 60))
    r = s.terrain_derivatives(str(f), slope_classes=[10, 20], sigma_z_m=0.02)
    names = {Path(p).name for p in r["archivos_salida"]}
    assert {"p_pendiente.tif", "p_orientacion.tif", "p_sombreado.tif", "p_clases_pendiente.tif",
            "p_clases_pendiente.gpkg", "p_clases_pendiente.csv"} == names
    with rasterio.open(tmp_path / "topo_out" / "p_clases_pendiente.tif") as d:
        assert d.dtypes[0] == "uint8" and d.nodata == 0
    with rasterio.open(tmp_path / "topo_out" / "p_pendiente.tif") as d:
        assert d.dtypes[0] == "float32"
    jobs = [json.loads(q) for q in (tmp_path / "topo_out" / "jobs.jsonl").read_text(encoding="utf-8").splitlines()]
    j = [q for q in jobs if q["tool"] == "terrain_derivatives"][-1]
    assert {m["name"] for m in j["outputs_meta"]} == names
    assert not list((tmp_path / "topo_out").glob("*agregado*"))
    rep = s.make_report(str(tmp_path), products=[str(tmp_path / "topo_out" / "p_pendiente.tif")])
    html = Path(rep["html"]).read_text(encoding="utf-8")
    assert "terrain_derivatives" in html and "resolucion_analisis_m" in html


def test_accuracy_json_sigma(tmp_path):
    f = write_tif(tmp_path / "p.tif", plane(0.15, 60))
    acc = tmp_path / "acc.json"
    acc.write_text(json.dumps({"mdt": str(f), "NVA": {"usados": {"n": 20, "error_medio_cm": 5.0, "desv_tipica_cm": 4.0},
                                                      "veredicto": "APROBADO"}}), encoding="utf-8")
    r = s.terrain_derivatives(str(f), products=["pendiente"], accuracy_json=str(acc))
    assert r["suelo_ruido"]["sigma_m"] == pytest.approx(0.04) and r["suelo_ruido"]["sigma_fuente"] == "accuracy_json"
