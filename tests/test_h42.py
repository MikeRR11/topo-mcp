"""H42: ruido bajo grosero (decenas de metros) antes de clasificar el suelo, y avisos W1 (ruido masivo) y W2 (posible
ruido bajo tomado como suelo). Escenarios sintéticos declarados por la DT el 2026-10-23."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from topo_mcp import env  # noqa: E402

env.configure()
import laspy  # noqa: E402
import rasterio  # noqa: E402
from osgeo import ogr  # noqa: E402
from pyproj import CRS  # noqa: E402

from topo_mcp import noise, server as s  # noqa: E402
from make_sample import X0, Y0  # noqa: E402

SIZE = 160.0


def _write(path: Path, x, y, z) -> Path:
    h = laspy.LasHeader(point_format=6, version="1.4")
    h.offsets, h.scales = [X0, Y0, 0], [0.001, 0.001, 0.001]
    h.add_crs(CRS.from_epsg(9377))
    las = laspy.LasData(h)
    las.x, las.y, las.z = x, y, z
    las.classification = np.ones(len(x), np.uint8)
    las.return_number = np.ones(len(x), np.uint8)
    las.number_of_returns = np.ones(len(x), np.uint8)
    las.gps_time = np.arange(len(x)) * 1e-4           # evidencia de LiDAR (H36)
    path.parent.mkdir(parents=True, exist_ok=True)
    las.write(path)
    return path


def _ground(rng, zf=None, density=4.0):
    n = int(SIZE * SIZE * density)
    x, y = X0 + rng.uniform(0, SIZE, n), Y0 + rng.uniform(0, SIZE, n)
    z = (300 + 0.01 * (x - X0)) if zf is None else zf(x, y)
    return x, y, z + rng.normal(0, 0.03, n)


def _clusters(rng, n_pts, radius, n_clusters=3, depth=(50, 200)):
    c = np.c_[X0 + rng.uniform(30, SIZE - 30, n_clusters), Y0 + rng.uniform(30, SIZE - 30, n_clusters)]
    j = rng.integers(0, n_clusters, n_pts)
    th, r = rng.uniform(0, 2 * np.pi, n_pts), radius * np.sqrt(rng.uniform(0, 1, n_pts))
    x, y = c[j, 0] + r * np.cos(th), c[j, 1] + r * np.sin(th)
    return x, y, 300 + 0.01 * (x - X0) - rng.uniform(*depth, n_pts)


def _dispersed(rng, depth=(50, 200)):
    """1-2 puntos por celda de 5 m en el 100 % de las celdas."""
    gx, gy = np.meshgrid(np.arange(X0, X0 + SIZE, 5.0), np.arange(Y0, Y0 + SIZE, 5.0))
    reps = rng.integers(1, 3, gx.size)
    x = np.repeat(gx.ravel(), reps) + rng.uniform(0, 5, reps.sum())
    y = np.repeat(gy.ravel(), reps) + rng.uniform(0, 5, reps.sum())
    return x, y, 300 + 0.01 * (x - X0) - rng.uniform(*depth, reps.sum())


def _terrain(path: Path, **kw):
    return json.loads(s.process_terrain(str(path), resolution=1.0, contour_interval=2.0, **kw)[1])


def _dtm(r):
    with rasterio.open(r["products"]["dtm"]) as ds:
        return ds.read(1), ds.nodata


def _compare(tmp_path, x, y, z, nx, ny, nz):
    """(resultado con ruido, |ΔMDT| máx frente al mismo terreno sin ruido, ruido marcado como 7)."""
    ref = _terrain(_write(tmp_path / "limpio" / "t.laz", x, y, z))
    r = _terrain(_write(tmp_path / "ruido" / "t.laz", np.r_[x, nx], np.r_[y, ny], np.r_[z, nz]))
    (za, nod), (zb, _) = _dtm(ref), _dtm(r)
    ok = (za != nod) & (zb != nod)
    c = np.asarray(laspy.read(r["products"]["cloud_classified"]).classification)[len(x):]
    return r, float(np.abs(za[ok] - zb[ok]).max()), float((c == 7).mean())


def test_t4_clustered_low_noise_is_marked(tmp_path):
    """T4: 1 % de ruido bajo agrupado (grupos de 6 m de radio), 50-200 m bajo el suelo: marcado y |ΔMDT| < 0,5 m."""
    rng = np.random.default_rng(1)
    x, y, z = _ground(rng)
    r, dz, marked = _compare(tmp_path, x, y, z, *_clusters(rng, int(0.01 * len(x)), 6.0))
    assert marked > 0.99 and dz < 0.5, (marked, dz)


def test_t4_dense_ghost_layer_is_marked_and_declared(tmp_path):
    """T4 (mecanismo de E): capa fantasma DENSA y delgada a 100 m bajo un claro sin suelo, r = 8 m, con CSF: H42 la
    marca (la estadística y ELM no), |ΔMDT| < 0,5 m y W3 la declara."""
    rng = np.random.default_rng(1)
    x, y, z = _ground(rng)
    cx, cy, rad = X0 + 80, Y0 + 80, 8.0
    k = np.hypot(x - cx, y - cy) > rad
    x, y, z = x[k], y[k], z[k]
    n = int(np.pi * rad ** 2 * 4)
    th, rr = rng.uniform(0, 2 * np.pi, n), rad * np.sqrt(rng.uniform(0, 1, n))
    nx, ny = cx + rr * np.cos(th), cy + rr * np.sin(th)
    ref = _terrain(_write(tmp_path / "a" / "t.laz", x, y, z), profile="alta_montana")
    r = _terrain(_write(tmp_path / "b" / "t.laz", np.r_[x, nx], np.r_[y, ny], np.r_[z, 200.8 + rng.normal(0, 0.2, n)]),
                 profile="alta_montana")
    (za, nod), (zb, _) = _dtm(ref), _dtm(r)
    ok = (za != nod) & (zb != nod)
    assert np.abs(za[ok] - zb[ok]).max() < 0.5
    assert r["noise"]["statistical"]["gross_low"]["marked"] > 0.95 * n
    assert any("H42 marcó" in w for w in r["warnings"])


def test_w3_declares_deleted_real_ravine(tmp_path):
    """W3: una quebrada real de 5 m alineada con la red y SIN puntos en sus paredes se borra (limitación declarada):
    nunca en silencio. Aviso con nº, % y caja, y la capa ruido_bajo_marcado cubre la quebrada."""
    rng = np.random.default_rng(6)
    x0q = X0 + 80.0
    x, y, z = _ground(rng, zf=lambda x, y: np.where((x >= x0q) & (x < x0q + 5), 260.0, 300.0))
    r = _terrain(_write(tmp_path / "t.laz", x, y, z))
    gl = r["noise"]["statistical"]["gross_low"]
    assert gl["marked"] > 0 and gl["bbox"][0] >= x0q - 0.1 and gl["bbox"][2] <= x0q + 5.1
    assert any("H42 marcó" in w and "quebrada" in w for w in r["warnings"])
    gpkg = ogr.Open(r["gap_control"]["gaps_vector"])   # la capa vive mientras viva su fuente de datos
    lyr = gpkg.GetLayerByName("ruido_bajo_marcado")
    xmin, xmax, _, _ = lyr.GetExtent()
    assert lyr.GetFeatureCount() >= 1 and xmin <= x0q + 1 and xmax >= x0q + 4
    with rasterio.open(r["gap_control"]["confidence_raster"]) as ds:
        assert "H42" in ds.descriptions[-1] and ds.read(ds.count).max() == 2


def test_t4b_dispersed_low_noise_is_marked(tmp_path):
    """T4b: ruido bajo disperso, 1-2 puntos por celda en el 100 % de las celdas, 50-200 m: marcado y |ΔMDT| < 0,5 m."""
    rng = np.random.default_rng(2)
    x, y, z = _ground(rng)
    r, dz, marked = _compare(tmp_path, x, y, z, *_dispersed(rng))
    assert marked > 0.99 and dz < 0.5, (marked, dz)


def test_w2_warns_when_low_noise_is_ground(tmp_path):
    """W2: ruido bajo que llega como suelo (aquí, el suelo del proveedor con una capa de ruido 80 m por debajo en un
    claro sin suelo, ground='existing': la herramienta no lo reclasifica) hunde el MDT; se AVISA, con su capa y la
    banda 3 de _confianza."""
    rng = np.random.default_rng(3)
    x, y, z = _ground(rng)
    cx, cy = X0 + 80, Y0 + 80
    keep = np.hypot(x - cx, y - cy) > 6.0
    x, y, z = x[keep], y[keep], z[keep]
    nx, ny, nz = _clusters(rng, 300, 6.0, n_clusters=1, depth=(80, 80.5))
    nx, ny = nx - nx.mean() + cx, ny - ny.mean() + cy
    f = _write(tmp_path / "t.laz", np.r_[x, nx], np.r_[y, ny], np.r_[z, nz])
    las = laspy.read(f)
    las.classification = np.full(len(las.x), 2, np.uint8)
    las.write(f)
    r = _terrain(f, ground="existing")
    assert any("H42" in w and "ruido bajo" in w for w in r["warnings"])
    gc = r["gap_control"]
    assert gc["low_noise_review"]["cells"] > 0
    assert ogr.Open(gc["gaps_vector"]).GetLayerByName("ruido_bajo_revision").GetFeatureCount() >= 1
    with rasterio.open(gc["confidence_raster"]) as ds:
        assert "H42" in ds.descriptions[-1] and ds.read(ds.count).max() == 1


def _no_h42_effect(tmp_path, x, y, z, monkeypatch, name):
    r = _terrain(_write(tmp_path / name / "t.laz", x, y, z))
    assert r["noise"]["statistical"]["gross_low"]["marked"] == 0
    assert not any("H42" in w for w in r.get("warnings", []))
    monkeypatch.setattr(noise, "gross_low", lambda a, p=None: {"marked": 0})
    r0 = _terrain(_write(tmp_path / (name + "_sin") / "t.laz", x, y, z))
    monkeypatch.undo()
    (za, _), (zb, _) = _dtm(r), _dtm(r0)
    assert np.array_equal(za, zb)                     # MDT idéntico al bit que sin H42
    return r


def test_t7_real_ravine_is_not_marked(tmp_path, monkeypatch):
    """T7: quebrada real de 15 m de ancho y 40 m de fondo, con paredes muestreadas, en llano: 0 puntos marcados y el
    MDT igual al bit que sin H42."""
    rng = np.random.default_rng(4)
    x, y, z = _ground(rng, zf=lambda x, y: np.where(np.abs(x - (X0 + 80)) < 7.5, 260.0, 300.0))
    wy = Y0 + rng.uniform(0, SIZE, 20_000)
    wx = np.where(rng.random(wy.size) < 0.5, X0 + 72.5, X0 + 87.5) + rng.normal(0, 0.05, wy.size)
    _no_h42_effect(tmp_path, np.r_[x, wx], np.r_[y, wy], np.r_[z, rng.uniform(260, 300, wy.size)], monkeypatch, "q")


def test_t8_vertical_step_and_open_pit_are_not_marked(tmp_path, monkeypatch):
    """T8: escalón vertical de 30 m (escarpe o mina a cielo abierto): 0 puntos marcados."""
    rng = np.random.default_rng(5)
    x, y, z = _ground(rng, zf=lambda x, y: np.where(x > X0 + 80, 330.0, 300.0))
    _no_h42_effect(tmp_path, x, y, z, monkeypatch, "escalon")
    x, y, z = _ground(rng, zf=lambda x, y: np.where((np.abs(x - (X0 + 80)) < 30) & (np.abs(y - (Y0 + 80)) < 30),
                                                     270.0, 300.0))
    _no_h42_effect(tmp_path, x, y, z, monkeypatch, "pozo")


def test_w1_massive_noise_warning():
    """W1: aviso si el ruido marcado (7 + 18) supera el 10 %."""
    assert s._massive_noise_warning({"2 Suelo": 80, "7 Ruido bajo": 5, "18 Ruido alto": 15})
    assert s._massive_noise_warning({"2 Suelo": 90, "7 Ruido bajo": 4, "18 Ruido alto": 6}) is None


def test_w4_implausible_ground_warning():
    """W4: suelo < 1 % de los puntos que no son ruido, o < 0,05 pts/m² (en E, CSF con 9-43 puntos de suelo)."""
    assert s._implausible_ground_warning({"1 No clasificado": 560_000, "2 Suelo": 10}, 22_500.0)
    assert s._implausible_ground_warning({"1 No clasificado": 900, "2 Suelo": 100}, 22_500.0)      # 0,004 pts/m²
    assert s._implausible_ground_warning({"1 No clasificado": 60_000, "2 Suelo": 40_000, "18 Ruido alto": 9},
                                         22_500.0) is None


def test_no_h42_products_change_without_warnings(tmp_path):
    """Sin W2 ni W3, _confianza y el GPKG no cambian (2 bandas o menos, sin capas H42)."""
    rng = np.random.default_rng(8)
    r = _terrain(_write(tmp_path / "t.laz", *_ground(rng)))
    with rasterio.open(r["gap_control"]["confidence_raster"]) as ds:
        assert not any("H42" in (d or "") for d in ds.descriptions)
    assert r["noise"]["statistical"]["gross_low"]["marked"] == 0
