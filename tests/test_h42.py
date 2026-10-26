"""H42-c: ruido bajo grosero (decenas de metros) por COMPONENTES juzgados por su anillo exterior, antes de clasificar el
suelo, y avisos W1 (ruido masivo), W2 (posible ruido bajo tomado como suelo), W3 (lo marcado se declara), W4 (suelo
inverosímil) y «dos superficies». Escenarios sintéticos declarados por la DT el 2026-10-23, de extremo a extremo."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest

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
CX, CY = X0 + 80.0, Y0 + 80.0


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


def _disk(rng, cx, cy, r, n):
    th, rr = rng.uniform(0, 2 * np.pi, n), r * np.sqrt(rng.uniform(0, 1, n))
    return cx + rr * np.cos(th), cy + rr * np.sin(th)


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


def _ghost_layer(rng, rad, void, depth=100.0):
    """T4-capa: capa fantasma DENSA (como el suelo) y delgada (±0,2 m) a 'depth' bajo el suelo o bajo un claro."""
    x, y, z = _ground(rng)
    if void:
        k = np.hypot(x - CX, y - CY) > rad
        x, y, z = x[k], y[k], z[k]
    n = int(np.pi * rad ** 2 * 4)
    nx, ny = _disk(rng, CX, CY, rad, n)
    return (x, y, z), (nx, ny, 300 + 0.01 * (nx - X0) - depth + rng.normal(0, 0.2, n))


def _terrain(path: Path, **kw):
    return json.loads(s.process_terrain(str(path), resolution=1.0, contour_interval=2.0, **kw)[1])


def _dtm(r):
    with rasterio.open(r["products"]["dtm"]) as ds:
        return ds.read(1), ds.nodata


def _warn(r, text):
    return any(text in w for w in r.get("warnings", []))


def _with_noise(tmp_path, base, noisy, **kw):
    """(resultado con ruido, |ΔMDT| máx frente al mismo terreno sin ruido, fracción del ruido marcada como 7)."""
    x, y, z = base
    ref = _terrain(_write(tmp_path / "limpio" / "t.laz", x, y, z), **kw)
    r = _terrain(_write(tmp_path / "ruido" / "t.laz", *(np.r_[a, b] for a, b in zip(base, noisy))), **kw)
    (za, nod), (zb, _) = _dtm(ref), _dtm(r)
    ok = (za != nod) & (zb != nod)
    c = np.asarray(laspy.read(r["products"]["cloud_classified"]).classification)[len(x):]
    return r, float(np.abs(za[ok] - zb[ok]).max()), float((c == 7).mean())


@pytest.mark.parametrize("rad,void", [(4, False), (8, True), (12, False), (15, True)])
def test_t4_dense_ghost_layer_is_marked_and_declared(tmp_path, rad, void):
    """T4-capa (mecanismo de E): capa fantasma densa a 100 m, bajo el suelo o bajo un claro, con CSF: componente
    fantasma (sin paredes), marcada, |ΔMDT| < 0,5 m y declarada por W3."""
    base, noisy = _ghost_layer(np.random.default_rng(rad), rad, void)
    r, dz, marked = _with_noise(tmp_path, base, noisy, profile="alta_montana")
    assert dz < 0.5 and marked > 0.85, (dz, marked)
    assert r["noise"]["statistical"]["gross_low"]["components"]["fantasma"] == 1
    assert _warn(r, "H42 marcó") and not _warn(r, "Posible ruido bajo")


def test_t4_ghost_wider_than_buffer_is_undecided_with_w2(tmp_path):
    """T4-capa r = 30 m: más ancha que el ancho decidible (buffer de F3d − anillo = 40 m): indecisa, sin marcar, y W2
    avisa de que el MDT puede estar hundido (no hay silencio)."""
    base, noisy = _ghost_layer(np.random.default_rng(30), 30.0, False)
    r = _terrain(_write(tmp_path / "t.laz", *(np.r_[a, b] for a, b in zip(base, noisy))), profile="alta_montana")
    gl = r["noise"]["statistical"]["gross_low"]
    assert gl["marked"] == 0 and gl["components"]["indeciso"] >= 1 and gl["max_width_m"] == 40.0
    assert _warn(r, "Posible ruido bajo")


def test_t4_clustered_low_noise_spread_in_z(tmp_path):
    """T4: 1 % de ruido bajo agrupado (r = 6 m) y repartido en Z, 50-200 m: marcado y |ΔMDT| < 0,5 m."""
    rng = np.random.default_rng(1)
    base = _ground(rng)
    r, dz, marked = _with_noise(tmp_path, base, _clusters(rng, int(0.01 * len(base[0])), 6.0))
    assert marked > 0.99 and dz < 0.5, (marked, dz)


def test_t4b_dispersed_low_noise_is_marked(tmp_path):
    """T4b: ruido bajo disperso, 1-2 puntos por celda en el 100 % de las celdas, 50-200 m: marcado y |ΔMDT| < 0,5 m."""
    rng = np.random.default_rng(2)
    base = _ground(rng)
    r, dz, marked = _with_noise(tmp_path, base, _dispersed(rng))
    assert marked > 0.99 and dz < 0.5, (marked, dz)


def _ravine(rng, width, aligned, walls, depth=40.0):
    xa = X0 + 80.0
    inq = (lambda x: (x >= xa) & (x < xa + width)) if aligned else (lambda x: np.abs(x - xa) < width / 2)
    x, y, z = _ground(rng, zf=lambda x, y: np.where(inq(x), 300.0 - depth, 300.0))
    if walls:
        wy = Y0 + rng.uniform(0, SIZE, 20_000)
        e0, e1 = (xa, xa + width) if aligned else (xa - width / 2, xa + width / 2)
        wx = np.where(rng.random(wy.size) < 0.5, e0, e1) + rng.uniform(-0.05, 0.05, wy.size)
        x, y, z = np.r_[x, wx], np.r_[y, wy], np.r_[z, rng.uniform(300 - depth, 300, wy.size)]
    return x, y, z


def _no_h42_effect(tmp_path, x, y, z, monkeypatch, name, allow=()):
    """0 puntos marcados por H42, sin W2 ni W3 (salvo los avisos de 'allow') y el MDT igual al bit que sin H42."""
    r = _terrain(_write(tmp_path / name / "t.laz", x, y, z))
    assert r["noise"]["statistical"]["gross_low"]["marked"] == 0
    for text in ("H42 marcó", "Posible ruido bajo", "Dos superficies"):
        assert text in allow or not _warn(r, text), text
    monkeypatch.setattr(noise, "gross_low", lambda a, p=None, max_width_m=None: {"marked": 0, "max_width_m": 0})
    r0 = _terrain(_write(tmp_path / (name + "_sin") / "t.laz", x, y, z))
    monkeypatch.undo()
    (za, _), (zb, _) = _dtm(r), _dtm(r0)
    assert np.array_equal(za, zb)                     # MDT idéntico al bit que sin H42
    return r


@pytest.mark.parametrize("width,aligned", [(15.0, False), (5.0, True)])
def test_t7_real_ravine_with_walls_is_not_marked(tmp_path, monkeypatch, width, aligned):
    """T7 / T7c: quebrada real de 40 m de fondo (15 m, o 5 m alineada con la red) CON paredes muestreadas: componente
    real, 0 puntos marcados, sin W2/W3 y el MDT igual al bit que sin H42. Sale en la capa depresiones_profundas, con su
    línea en el resultado (solo salida)."""
    r = _no_h42_effect(tmp_path, *_ravine(np.random.default_rng(4), width, aligned, True), monkeypatch, "q")
    assert _warn(r, "depresiones de más de 20 m juzgadas reales")
    deep = r["gap_control"]["low_noise_review"]["deep_depressions"]
    assert deep and all(30 < d["depth_m"] < 45 and d["walls_frac"] >= 0.5 for d in deep)
    assert ogr.Open(r["gap_control"]["gaps_vector"]).GetLayerByName("depresiones_profundas").GetFeatureCount() >= 1


def test_t7c_ravine_without_walls_is_never_deleted_silently(tmp_path):
    """T7c sin paredes: no se borra (cruza toda la nube: toca el borde, indecisa); W2 la señala para revisión."""
    r = _terrain(_write(tmp_path / "t.laz", *_ravine(np.random.default_rng(4), 5.0, True, False)))
    assert r["noise"]["statistical"]["gross_low"]["marked"] == 0
    assert _warn(r, "Posible ruido bajo") and not _warn(r, "H42 marcó")


def test_t8_vertical_step_and_benched_mine_are_not_marked(tmp_path, monkeypatch):
    """T8: escalón vertical de 30 m y mina a cielo abierto con bancos (4 × 10 m): 0 marcados y sin avisos."""
    rng = np.random.default_rng(5)
    _no_h42_effect(tmp_path, *_ground(rng, zf=lambda x, y: np.where(x > X0 + 80, 330.0, 300.0)), monkeypatch, "esc")
    rho = lambda x, y: np.maximum(np.abs(x - CX), np.abs(y - CY))  # noqa: E731
    _no_h42_effect(tmp_path, *_ground(rng, zf=lambda x, y: 300.0 - 10.0 * np.clip(np.floor((35 - rho(x, y)) / 8), 0, 4)),
                   monkeypatch, "mina")


def test_open_pit_without_walls_if_marked_is_declared(tmp_path):
    """Pozo de mina de 30 × 30 × 30 m SIN ningún punto en sus paredes: es indistinguible de una capa fantasma y se
    marca (riesgo residual); W3 lo declara con su capa sobre el pozo y la banda «revisión H42»."""
    rho = lambda x, y: np.maximum(np.abs(x - CX), np.abs(y - CY))  # noqa: E731
    r = _terrain(_write(tmp_path / "t.laz", *_ground(np.random.default_rng(10),
                                                      zf=lambda x, y: np.where(rho(x, y) < 15, 270.0, 300.0))))
    gl = r["noise"]["statistical"]["gross_low"]
    assert gl["marked"] > 0 and _warn(r, "H42 marcó")
    b = gl["bbox"]
    assert CX - 15.1 <= b[0] and b[2] <= CX + 15.1 and CY - 15.1 <= b[1] and b[3] <= CY + 15.1
    gpkg = ogr.Open(r["gap_control"]["gaps_vector"])   # la capa vive mientras viva su fuente de datos
    assert gpkg.GetLayerByName("ruido_bajo_marcado").GetFeatureCount() >= 1
    with rasterio.open(r["gap_control"]["confidence_raster"]) as ds:
        assert "H42" in ds.descriptions[-1] and ds.read(ds.count).max() == 2


def test_t11_bridge_over_ravine_keeps_the_river(tmp_path):
    """T11: puente (tablero a 40 m) sobre una quebrada con paredes: nada marcado, aviso de dos superficies con su capa,
    y el MDT bajo el puente queda en el río."""
    rng = np.random.default_rng(11)
    x, y, z = _ravine(rng, 15.0, False, True)
    bx, by = CX + rng.uniform(-10, 10, 4000), CY + rng.uniform(-4, 4, 4000)
    r = _terrain(_write(tmp_path / "t.laz", np.r_[x, bx], np.r_[y, by], np.r_[z, np.full(4000, 300.5)]))
    assert r["noise"]["statistical"]["gross_low"]["marked"] == 0
    assert _warn(r, "Dos superficies") and not _warn(r, "H42 marcó")
    assert ogr.Open(r["gap_control"]["gaps_vector"]).GetLayerByName("dos_superficies") is not None
    with rasterio.open(r["products"]["dtm"]) as ds:
        row, col = ds.index(CX, CY)
        assert abs(float(ds.read(1)[row, col]) - 260.0) < 0.5


def test_t10_colombian_rainforest_is_untouched(tmp_path):
    """T10: selva (suelo 3 % de los puntos, dosel de 30-45 m, sotobosque escaso, ondulado ~30 %): 0 marcados, sin W2
    ni W3. (Con el p10 por celda de 3003f29 se marcaban 2582 puntos de suelo real.)"""
    rng = np.random.default_rng(12)
    zf = lambda x, y: 300 + 8 * np.sin((x - X0) / 25) * np.cos((y - Y0) / 30)  # noqa: E731
    n = int(SIZE ** 2 * 20)
    parts = []
    for frac, dz in ((0.03, (0.0, 0.0)), (0.92, (30.0, 45.0)), (0.05, (1.0, 25.0))):
        px, py = X0 + rng.uniform(0, SIZE, int(frac * n)), Y0 + rng.uniform(0, SIZE, int(frac * n))
        parts.append((px, py, zf(px, py) + (rng.normal(0, 0.05, px.size) if dz[1] == 0 else rng.uniform(*dz, px.size))))
    x, y, z = (np.concatenate([q[i] for q in parts]) for i in range(3))
    r = _terrain(_write(tmp_path / "t.laz", x, y, z))
    assert r["noise"]["statistical"]["gross_low"]["marked"] == 0
    assert not _warn(r, "Posible ruido bajo") and not _warn(r, "H42 marcó") and not _warn(r, "depresiones de más")


def test_t9_clean_mountain_is_untouched(tmp_path, monkeypatch):
    """T9: montaña limpia (60 % con ondas de 15 m): 0 marcados, sin avisos."""
    r = _no_h42_effect(tmp_path, *_ground(np.random.default_rng(13),
                                          zf=lambda x, y: 300 + 0.6 * (x - X0) + 15 * np.sin((y - Y0) / 12)), monkeypatch, "m")
    assert not _warn(r, "depresiones de más") and not r["gap_control"]["low_noise_review"]["deep_depressions"]


def test_t13_volumetric_noise_under_whole_window_is_not_silent(tmp_path):
    """T13: ruido volumétrico bajo TODA la ventana (30 % de los puntos, 20-200 m): sin anillo de referencia no hay
    componente decidible ni se marca nada; el MDT se hunde, pero W4 (suelo inverosímil) avisa. Nunca en silencio."""
    rng = np.random.default_rng(15)
    x, y, z = _ground(rng)
    k = int(0.43 * len(x))
    nx, ny = X0 + rng.uniform(0, SIZE, k), Y0 + rng.uniform(0, SIZE, k)
    r = _terrain(_write(tmp_path / "t.laz", np.r_[x, nx], np.r_[y, ny],
                        np.r_[z, 300 + 0.01 * (nx - X0) - rng.uniform(20, 200, k)]), profile="alta_montana")
    assert r["noise"]["statistical"]["gross_low"]["marked"] == 0
    assert _warn(r, "inverosímil")


def test_t12_component_at_edge_is_undecided_and_tiling_invariant(tmp_path):
    """T12: un componente que toca el borde exterior es indeciso (su anillo está incompleto): no se marca, salta W2, y
    el resultado es el mismo con y sin teselado (H38)."""
    rng = np.random.default_rng(14)
    x, y, z = _ground(rng)
    x = x + 400.0                                        # cruza la frontera canónica de 500 m: 2 teselas en F3d
    ex, ey, rad = X0 + 404.0, Y0 + 80.0, 8.0             # pegado al borde oeste
    k = np.hypot(x - ex, y - ey) > rad
    x, y, z = x[k], y[k], z[k]
    n = int(np.pi * rad ** 2 * 4)
    nx, ny = _disk(rng, ex, ey, rad, n)
    nx = np.clip(nx, X0 + 400.0, None)
    pts = (np.r_[x, nx], np.r_[y, ny], np.r_[z, 300 + 0.01 * (nx - X0 - 400) - 100 + rng.normal(0, 0.2, n)])
    ra = _terrain(_write(tmp_path / "a" / "t.laz", *pts), profile="alta_montana")
    rt = _terrain(_write(tmp_path / "b" / "t.laz", *pts), profile="alta_montana", tile_size_m=500)
    assert rt["tiling"]["tiles"] == 2
    for r in (ra, rt):
        assert not _warn(r, "H42 marcó") and _warn(r, "Posible ruido bajo")
    assert ra["noise"]["statistical"]["gross_low"]["components"]["indeciso"] >= 1
    (za, _), (zb, _) = _dtm(ra), _dtm(rt)
    assert np.array_equal(za[2:-2, 2:-2], zb[2:-2, 2:-2])


def test_w2_warns_when_provider_ground_has_a_ghost(tmp_path):
    """W2: el suelo del proveedor (ground='existing', no se reclasifica) trae una capa fantasma 80 m por debajo en un
    claro: el MDT se hunde y W2 lo avisa, con su capa y la banda «revisión H42»."""
    rng = np.random.default_rng(3)
    x, y, z = _ground(rng)
    k = np.hypot(x - CX, y - CY) > 6.0
    x, y, z = x[k], y[k], z[k]
    nx, ny = _disk(rng, CX, CY, 6.0, 300)
    f = _write(tmp_path / "t.laz", np.r_[x, nx], np.r_[y, ny], np.r_[z, 220.0 + 0.01 * (nx - X0) + rng.normal(0, .2, 300)])
    las = laspy.read(f)
    las.classification = np.full(len(las.x), 2, np.uint8)
    las.write(f)
    r = _terrain(f, ground="existing")
    assert _warn(r, "Posible ruido bajo")
    gc = r["gap_control"]
    assert gc["low_noise_review"]["cells"] > 0
    assert ogr.Open(gc["gaps_vector"]).GetLayerByName("ruido_bajo_revision").GetFeatureCount() >= 1
    with rasterio.open(gc["confidence_raster"]) as ds:
        assert "H42" in ds.descriptions[-1] and ds.read(ds.count).max() == 1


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
    """Sin W2 ni W3, _confianza no lleva la banda H42."""
    r = _terrain(_write(tmp_path / "t.laz", *_ground(np.random.default_rng(8))))
    with rasterio.open(r["gap_control"]["confidence_raster"]) as ds:
        assert not any("H42" in (d or "") for d in ds.descriptions)
    assert r["noise"]["statistical"]["gross_low"]["marked"] == 0
