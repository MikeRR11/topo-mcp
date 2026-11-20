"""H60 paso 2: cross_validate_dtm, validación cruzada del MDT por bloques. Soluciones cerradas 9(a)–(d), misma cadena que
create_surface (criterio 3), recuento de los puntos sin predicción, bloques del JSON frente a la máscara usada (E1),
estabilidad entre repeticiones (E2), borde de la bilineal (E3), withheld (E4), validaciones y productos."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import laspy
import numpy as np
import pytest
import rasterio
from pyproj import CRS
from scipy.spatial import cKDTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from topo_mcp import accuracy, server as s, xval  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402

X0, Y0 = 500000.0, 4500000.0           # coordenadas genéricas en ETRS89 / UTM 30N
CRS_ = "EPSG:25830"


def write_las(path: Path, x, y, z, cls=None, withheld=None, t=None) -> Path:
    n = len(x)
    h = laspy.LasHeader(version="1.4", point_format=6)
    h.scales = np.array([0.001, 0.001, 0.001])
    h.offsets = np.array([X0, Y0, 0.0])                 # fijo: el mismo punto da el mismo entero en cualquier archivo
    h.add_crs(CRS.from_user_input(CRS_))
    las = laspy.LasData(h)
    las.x, las.y, las.z = np.asarray(x, float), np.asarray(y, float), np.asarray(z, float)
    las.return_number = np.ones(n, np.uint8)
    las.number_of_returns = np.ones(n, np.uint8)
    las.classification = np.full(n, 2, np.uint8) if cls is None else np.asarray(cls, np.uint8)
    las.point_source_id = np.ones(n, np.uint16)
    las.gps_time = np.arange(n, dtype=float) if t is None else np.asarray(t, float)
    if withheld is not None:
        las.withheld = np.asarray(withheld, np.uint8)
    path.parent.mkdir(parents=True, exist_ok=True)
    las.write(str(path))
    return path


def random_plane(n_side: float, dens: float, sigma: float, seed: int = 7, slope=(0.02, -0.01)):
    rng = np.random.default_rng(seed)
    n = int(dens * n_side * n_side)
    u, v = rng.random(n) * n_side, rng.random(n) * n_side
    z = 100 + slope[0] * u + slope[1] * v + (rng.normal(0, sigma, n) if sigma else 0.0)
    return X0 + u, Y0 + v, z


def full(r: dict) -> dict:
    return json.loads(Path(r["archivos_salida"]["json"]).read_text(encoding="utf-8"))


def conf(r: dict, name: str) -> dict:
    return next(c for c in r["configuraciones"] if c["configuracion"] == name)


def ref_bilinear(z: np.ndarray, T, x: float, y: float) -> float:
    """check_accuracy sobre la rejilla con NaN donde no hay dato (como la lee check_accuracy)."""
    g = np.where(z == xval.NODATA, np.nan, z).astype(np.float64)
    return accuracy._bilinear(g, T, x, y)


# ------------------------------------------------------------------------------------------------ 9(a): plano con ruido

def test_9a_plane_noise_random_holdout(tmp_path):
    sigma = 0.03
    x, y, z = random_plane(110.0, 2.0, sigma)
    f = write_las(tmp_path / "a.las", x, y, z)
    r = s.cross_validate_dtm(str(f), resolution=0.1, block_sizes_m=[])
    c = conf(r, "azar")
    assert c["con_prediccion"] >= 7000
    ratio = c["rmse_m"] / (sigma * math.sqrt(1.5))
    assert 0.97 <= ratio <= 1.03, ratio


# ------------------------------------------------------------------------------------------------ 9(b): cilindro

def test_9b_cylinder_band_closed_form(tmp_path):
    k, a, b, res = 1e-3, 30.0, 70.5, 0.5
    us, vs = np.arange(0, 100.01, 0.5), np.arange(0, 50.01, 0.5)
    uu, vv = np.meshgrid(us, vs)
    u, v = uu.ravel(), vv.ravel()
    f = write_las(tmp_path / "c.las", X0 + u, Y0 + v, k * u ** 2)
    d = xval.prepare([f], None, res, False)
    uu_ = d.arr["X"] - X0
    held = (uu_ > a + 1e-6) & (uu_ < b - 1e-6)
    pred, dist = xval.predict(d, held, tmp_path)
    uh, vh = uu_[held], d.arr["Y"][held] - Y0
    e = pred - d.arr["Z"][held]
    # la rejilla anclada de create_surface deja fuera la fila del mínimo de Y (v = 0): sin predicción, contada aparte
    assert np.isnan(pred[vh == 0]).all() and np.isfinite(pred[vh > 0]).all()
    # fuera de una celda de los bordes de la banda y del borde del ráster (allí, la celda más cercana: E3)
    inner = (uh >= a + res) & (uh <= b - res) & (vh >= res) & (vh <= 50 - res)
    expected = k * (uh - a) * (b - uh)
    assert np.isfinite(pred[inner]).all()
    assert np.max(np.abs(e[inner] - expected[inner])) <= 0.002
    assert e[inner].mean() > 0 and e[np.isfinite(e)].mean() > 0                  # el MDT queda por encima del suelo
    assert np.max(e[inner]) == pytest.approx(k * (b - a) ** 2 / 4, abs=0.002)
    # d al suelo CONSERVADO más cercano: el punto de la banda más alejado de sus bordes (u = 50 o 50,5) está a 20 m
    assert dist.max() == pytest.approx(20.0, abs=1e-6)
    assert np.allclose(dist, np.minimum(uh - a, b - uh), atol=1e-6)
    assert dist.min() == pytest.approx(0.5, abs=0.01)


# ------------------------------------------------------------------------------------------------ 9(c) con E3: plano exacto

def _neighbours_ok(z: np.ndarray, T, x: float, y: float) -> bool:
    c, r = (x - T.c) / T.a - 0.5, (y - T.f) / T.e - 0.5
    c0, r0 = int(np.floor(c)), int(np.floor(r))
    h, w = z.shape
    if not (0 <= c0 < w - 1 and 0 <= r0 < h - 1):
        return False
    return bool((z[r0:r0 + 2, c0:c0 + 2] != xval.NODATA).all())


def test_9c_plane_without_noise_every_configuration(tmp_path):
    sx, sy = 0.02, -0.01
    x, y, z = random_plane(100.0, 2.0, 0.0, slope=(sx, sy))
    f = write_las(tmp_path / "p.las", x, y, z)
    res = 0.5
    d = xval.prepare([f], None, res, False)
    ph = xval.ground._point_hash(d.arr, np.arange(len(d.arr)))
    tol_edge = math.hypot(sx, sy) * res * math.sqrt(2) / 2 + 0.001
    n_full = n_edge = 0
    for block in (None, 5.0, 10.0, 20.0, 40.0):
        for rep in range(3):
            held, _ = xval.hold_mask(block, d.arr["X"], d.arr["Y"], ph, 0.1, 0, rep)
            pred, _ = xval.predict(d, held, tmp_path)
            zg = xval.mdt(d, ~held, tmp_path)
            e = pred - d.arr["Z"][held]
            xs, ys = d.arr["X"][held], d.arr["Y"][held]
            for i in np.flatnonzero(np.isfinite(pred)):
                if _neighbours_ok(zg, d.T, xs[i], ys[i]):
                    assert abs(e[i]) <= 0.001, (block, rep, e[i])
                    n_full += 1
                else:
                    assert abs(e[i]) <= tol_edge, (block, rep, e[i])
                    n_edge += 1
    assert n_full > 1000 and n_edge > 0                  # las dos ramas se ejercitan


def test_e3_border_is_treated_like_check_accuracy(tmp_path):
    """Cada predicción (bilineal completa, celda más cercana en el borde o sin dato) es la de check_accuracy."""
    x, y, z = random_plane(60.0, 2.0, 0.03, seed=3)
    f = write_las(tmp_path / "b.las", x, y, z)
    d = xval.prepare([f], None, 0.5, False)
    ph = xval.ground._point_hash(d.arr, np.arange(len(d.arr)))
    held, _ = xval.hold_mask(10.0, d.arr["X"], d.arr["Y"], ph, 0.3, 0, 0)
    pred, _ = xval.predict(d, held, tmp_path)
    zg = xval.mdt(d, ~held, tmp_path)
    xs, ys = d.arr["X"][held], d.arr["Y"][held]
    ref = np.array([ref_bilinear(zg, d.T, a, b) for a, b in zip(xs, ys)])
    same_nan = np.isnan(pred) == np.isnan(ref)
    assert same_nan.all()
    ok = ~np.isnan(pred)
    assert np.max(np.abs(pred[ok] - ref[ok])) <= 1e-9
    edge = np.array([not _neighbours_ok(zg, d.T, a, b) for a, b in zip(xs, ys)])
    assert (edge & ok).sum() > 0                          # hay puntos con el recurso de la celda más cercana


# ------------------------------------------------------------------------------------------------ 9(d): área por distancia

def test_9d_area_by_distance_square_void(tmp_path):
    res = 1.0
    cu, cv = np.meshgrid(np.arange(100) + 0.5, np.arange(100) + 0.5)
    cu, cv = cu.ravel(), cv.ravel()
    void = (cu > 40) & (cu < 60) & (cv > 30) & (cv < 50)                     # 20 × 20 celdas sin suelo
    cls = np.where(void, 1, 2)                                               # sobre el vacío, vegetación
    # cuatro puntos por celda, a ±0,25 m del centro: el borde del TIN no pasa por ningún centro de celda
    px = np.r_[cu - 0.25, cu + 0.25, cu - 0.25, cu + 0.25]
    py = np.r_[cv - 0.25, cv + 0.25, cv + 0.25, cv - 0.25]
    pc = np.r_[cls, cls, cls, cls]
    f = write_las(tmp_path / "v.las", X0 + px, Y0 + py, np.full(px.size, 100.0), cls=pc)
    aoi = f"POLYGON(({X0 + 5} {Y0 + 5},{X0 + 95} {Y0 + 5},{X0 + 95} {Y0 + 95},{X0 + 5} {Y0 + 95},{X0 + 5} {Y0 + 5}))"
    r = s.cross_validate_dtm(str(f), aoi=aoi, resolution=res, block_sizes_m=[10.0], repeats=1)
    rows = r["area_por_distancia"]
    # referencia independiente: distancia de cada centro de celda al centro de celda con suelo más cercano
    inside = (cu > 5) & (cu < 95) & (cv > 5) & (cv < 95)
    gnd = ~void & inside                                                      # el aoi también recorta el suelo
    dist, _ = cKDTree(np.c_[cu[gnd], cv[gnd]]).query(np.c_[cu[inside], cv[inside]])
    edges = xval.EDGES
    expect = [int(((dist >= lo) & (dist < hi)).sum()) for lo, hi in zip(edges[:-1], edges[1:])]
    assert [row["celdas"] for row in rows] == expect
    assert r["entrega"]["celdas"] == 8100 and r["entrega"]["area"] == "aoi"
    assert sum(row["fraccion"] for row in rows) == pytest.approx(1.0, abs=1e-12)
    assert rows[0]["fraccion"] == pytest.approx(7700 / 8100, abs=1e-12)        # celdas con suelo
    assert expect[5] > 0 and expect[6] > 0                                   # el centro del vacío está a 5–10 m


# ------------------------------------------------------------------------------------------------ criterio 3

def test_3_without_holdout_raster_is_create_surface_bit_for_bit(tmp_path):
    x, y, z = random_plane(80.0, 3.0, 0.05, seed=11)
    keep = ~(((x - X0) > 50) & ((y - Y0) > 50))                              # huella en L: el TIN cubre la esquina
    veg_x, veg_y, veg_z = random_plane(80.0, 0.5, 0.0, seed=12)
    vk = ~(((veg_x - X0) > 50) & ((veg_y - Y0) > 50))
    xs, ys, zs = np.r_[x[keep], veg_x[vk]], np.r_[y[keep], veg_y[vk]], np.r_[z[keep], veg_z[vk] + 5]
    cls = np.r_[np.full(keep.sum(), 2), np.full(vk.sum(), 1)]
    f = write_las(tmp_path / "s.las", xs, ys, zs, cls=cls)
    cs = s.create_surface(str(f), kind="dtm", method="tin", fill_gaps=False, gap_control=False)
    with rasterio.open(cs["output"]) as ds:
        ref, Tr = ds.read(1), ds.transform
    d = xval.prepare([f], None, 0.5, False)
    mine = xval.mdt(d, None, tmp_path)
    assert d.T == Tr and mine.shape == ref.shape
    assert np.array_equal(mine.view(np.uint32), ref.view(np.uint32))
    assert (ref == -9999).sum() > 0                                          # la huella enmascara la esquina


def test_3_with_holdout_prediction_is_bilinear_of_create_surface_with_kept(tmp_path):
    x, y, z = random_plane(80.0, 3.0, 0.05, seed=21)
    # vegetación en todas las celdas y en las esquinas: los dos archivos tienen la misma huella y la misma rejilla
    gu, gv = np.meshgrid(np.arange(160) * 0.5 + 0.1, np.arange(160) * 0.5 + 0.1)
    veg_x = np.r_[X0 + gu.ravel(), X0, X0 + 80, X0, X0 + 80]
    veg_y = np.r_[Y0 + gv.ravel(), Y0, Y0, Y0 + 80, Y0 + 80]
    veg_z = np.full(len(veg_x), 100.0)
    t = np.arange(len(x), dtype=float)
    f = write_las(tmp_path / "all.las", np.r_[x, veg_x], np.r_[y, veg_y], np.r_[z, veg_z + 5],
                  cls=np.r_[np.full(len(x), 2), np.full(len(veg_x), 1)], t=np.r_[t, 1e6 + np.arange(len(veg_x))])
    d = xval.prepare([f], None, 0.5, False)
    ph = xval.ground._point_hash(d.arr, np.arange(len(d.arr)))
    held, _ = xval.hold_mask(10.0, d.arr["X"], d.arr["Y"], ph, 0.2, 0, 0)
    pred, _ = xval.predict(d, held, tmp_path)
    # El mismo producto, construido por create_surface con solo los conservados (y la vegetación: misma huella)
    g = d.arr
    k = ~held
    sub = tmp_path / "kept"
    fk = write_las(sub / "kept.las", np.r_[g["X"][k], veg_x], np.r_[g["Y"][k], veg_y], np.r_[g["Z"][k], veg_z + 5],
                   cls=np.r_[np.full(k.sum(), 2), np.full(len(veg_x), 1)],
                   t=np.r_[g["GpsTime"][k], 1e6 + np.arange(len(veg_x))])
    cs = s.create_surface(str(fk), kind="dtm", method="tin", fill_gaps=False, gap_control=False)
    with rasterio.open(cs["output"]) as ds:
        zk, Tk = ds.read(1), ds.transform
    assert Tk == d.T and zk.shape == (d.h, d.w)
    ref = np.array([ref_bilinear(zk, Tk, a, b) for a, b in zip(g["X"][held], g["Y"][held])])
    ok = np.isfinite(ref)
    assert (np.isfinite(pred) == ok).all()
    assert np.max(np.abs(pred[ok] - ref[ok])) <= 1e-6


# ------------------------------------------------------------------------------------------------ criterios 2, 4, 5 y E1–E2

@pytest.fixture(scope="module")
def small(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("small")
    x, y, z = random_plane(120.0, 2.0, 0.03, seed=5)
    z = z + 0.5 * np.sin((x - X0) / 7.0) * np.cos((y - Y0) / 9.0)            # relieve: el error crece con el vacío
    f = write_las(tmp / "m.las", x, y, z)
    return f, s.cross_validate_dtm(str(f), block_sizes_m=[5, 10, 20], holdout_fraction=0.2)


def test_2_same_seed_same_json_other_seed_changes(small, tmp_path):
    f, r = small
    a = Path(r["archivos_salida"]["json"]).read_bytes()
    r2 = s.cross_validate_dtm(str(f), block_sizes_m=[5, 10, 20], holdout_fraction=0.2)
    assert Path(r2["archivos_salida"]["json"]).read_bytes() == a
    r3 = s.cross_validate_dtm(str(f), block_sizes_m=[5, 10, 20], holdout_fraction=0.2, seed=1)
    assert Path(r3["archivos_salida"]["json"]).read_bytes() != a
    assert conf(r3, "bloques_10m")["retenidos"] != conf(r, "bloques_10m")["retenidos"]


def test_e1_listed_blocks_are_the_mask_used(small, tmp_path):
    f, r = small
    J = full(r)
    d = xval.prepare([f], None, 0.5, False)
    for c in J["configuraciones"]:
        if c["bloque_m"] is None:
            assert all("bloques" not in rep for rep in c["repeticiones"])
            continue
        tot = 0
        for rep in c["repeticiones"]:
            m = xval.mask_from_blocks(c["bloque_m"], d.arr["X"], d.arr["Y"], rep["bloques"])
            assert int(m.sum()) == rep["retenidos"] and len(rep["bloques"]) == rep["bloques_retenidos"]
            pred, _ = xval.predict(d, m, tmp_path)
            ok = np.isfinite(pred)
            e = pred[ok] - d.arr["Z"][m][ok]
            assert int(ok.sum()) == rep["con_prediccion"] and int((~ok).sum()) == rep["sin_prediccion"]
            assert float(np.sqrt(np.mean(e ** 2))) == pytest.approx(rep["rmse_m"], rel=1e-12)
            tot += rep["bloques_retenidos"]
        assert tot == c["bloques_retenidos"]
    # sin la lista en la respuesta ni en jobs.jsonl
    assert all("bloques" not in rep for c in r["configuraciones"] for rep in c["repeticiones"])


def test_blocks_hold_all_or_nothing_and_distance_grows(small):
    f, r = small
    d = xval.prepare([f], None, 0.5, False)
    ph = xval.ground._point_hash(d.arr, np.arange(len(d.arr)))
    held, blocks = xval.hold_mask(10.0, d.arr["X"], d.arr["Y"], ph, 0.2, 0, 0)
    bi, bj = xval.block_index(10.0, d.arr["X"], d.arr["Y"])
    key = bi * 100003 + bj
    for kk in np.unique(key):
        h = held[key == kk]
        assert h.all() or not h.any()
    p50 = [conf(r, n)["d_p50_m"] for n in ("azar", "bloques_5m", "bloques_10m", "bloques_20m")]
    assert p50 == sorted(p50) and p50[0] < 0.7 and p50[3] > 2.0


def test_4_sign_and_counts(small):
    f, r = small
    for c in r["configuraciones"]:
        assert c["retenidos"] == c["con_prediccion"] + c["sin_prediccion"]
        assert c["retenidos"] == sum(rep["retenidos"] for rep in c["repeticiones"])
        for row in c["por_distancia"]:
            assert row["n"] >= 0 and row["sin_prediccion"] >= 0
        assert sum(row["n"] for row in c["por_distancia"]) == c["con_prediccion"]
        assert sum(row["sin_prediccion"] for row in c["por_distancia"]) == c["sin_prediccion"]
    assert r["declaracion"]["signo"].startswith("e = MDT − punto")


def test_4_sign_through_the_tool_on_a_convex_surface(tmp_path):
    """z = k·(u² + v²) es convexa: el TIN de los conservados queda por encima del suelo retenido (e > 0)."""
    rng = np.random.default_rng(17)
    u, v = rng.random(16000) * 80, rng.random(16000) * 80
    f = write_las(tmp_path / "cv.las", X0 + u, Y0 + v, 100 + 2e-3 * ((u - 40) ** 2 + (v - 40) ** 2))
    r = s.cross_validate_dtm(str(f), block_sizes_m=[10, 20], holdout_fraction=0.2)
    for name in ("bloques_10m", "bloques_20m"):
        c = conf(r, name)
        assert c["sesgo_m"] > 0 and c["sesgo_min_m"] > 0, name
        assert c["sesgo_m"] == pytest.approx(c["rmse_m"], rel=0.5)          # casi todo el error es sesgo


def test_4_points_without_prediction_are_counted(tmp_path):
    x, y, z = random_plane(60.0, 2.0, 0.03, seed=9)
    f = write_las(tmp_path / "e.las", x, y, z)
    r = s.cross_validate_dtm(str(f), block_sizes_m=[10], holdout_fraction=0.3, tin_max_edge_m=3.0)
    c = conf(r, "bloques_10m")
    assert c["sin_prediccion"] > 0
    assert c["retenidos"] == c["con_prediccion"] + c["sin_prediccion"]
    J = full(r)
    d = xval.prepare([f], None, 0.5, False)
    jc = next(q for q in J["configuraciones"] if q["configuracion"] == "bloques_10m")
    assert c["retenidos"] == sum(int(xval.mask_from_blocks(10.0, d.arr["X"], d.arr["Y"], rep["bloques"]).sum())
                                 for rep in jc["repeticiones"])


def test_5_table_insufficient_below_30_and_fields(small):
    f, r = small
    seen_small = False
    for c in r["configuraciones"]:
        for k in ("rmse_m", "sesgo_m", "mediana_abs_m", "p95_abs_m", "d_p50_m", "d_max_m", "rmse_min_m", "rmse_max_m",
                  "rmse_cv", "sesgo_min_m", "sesgo_max_m"):
            assert isinstance(c[k], float), (c["configuracion"], k)
        assert c["rmse_min_m"] <= c["rmse_max_m"]
        assert [row["desde_m"] for row in c["por_distancia"]] == list(xval.EDGES[:-1])
        assert c["por_distancia"][-1]["hasta_m"] is None
        for row in c["por_distancia"]:
            if row["n"] < 30:
                assert row["rmse_m"] == "insuficiente" and row["sesgo_m"] == "insuficiente"
                seen_small |= row["n"] > 0
            else:
                assert isinstance(row["rmse_m"], float)
    assert seen_small


def test_e2_unstable_warning_with_few_blocks(tmp_path):
    x, y, z = random_plane(160.0, 0.5, 0.03, seed=13)
    z = z + 0.8 * np.sin((x - X0) / 11.0)
    f = write_las(tmp_path / "u.las", x, y, z)
    r = s.cross_validate_dtm(str(f), block_sizes_m=[20], holdout_fraction=0.25, resolution=1.0)
    c = conf(r, "bloques_20m")
    nb = [rep["bloques_retenidos"] for rep in c["repeticiones"]]
    assert max(nb) < 30
    assert c["estabilidad"]["inestable"] is True and "menos de 30 bloques" in c["estabilidad"]["motivo"]
    assert any(a.startswith("bloques_20m: estimación inestable") and "repeats" in a for a in r["avisos"])
    assert r["declaracion"]["estabilidad"]["min_bloques_por_repeticion"] == 30
    assert r["declaracion"]["estabilidad"]["max_razon_rmse"] == 1.5


def test_e2_ratio_rule(small):
    f, r = small
    for c in r["configuraciones"]:
        ratio = c["rmse_max_m"] / c["rmse_min_m"]
        assert c["rmse_max_min"] == pytest.approx(ratio, rel=1e-12)
        if ratio > 1.5:
            assert c["estabilidad"]["inestable"] and "máx./mín." in c["estabilidad"]["motivo"]
        rm = [rep["rmse_m"] for rep in c["repeticiones"]]
        assert c["rmse_cv"] == pytest.approx(np.std(rm, ddof=1) / np.mean(rm), rel=1e-12)


# ------------------------------------------------------------------------------------------------ criterios 1, 7, 8 y E4

def test_7_labels_and_declaration(small):
    f, r = small
    assert r["rotulo"] == ("error de predicción del MDT frente a puntos de suelo retenidos: incluye el ruido de los "
                           "propios puntos; no es exactitud absoluta")
    assert conf(r, "azar")["rotulo"] == "optimista: casi no mide lejos de los datos"
    dc = r["declaracion"]
    assert dc["resolucion_m"] == 0.5 and dc["tamanos_bloque_m"] == [5.0, 10.0, 20.0]
    assert dc["fraccion_retenida"] == 0.2 and dc["semilla"] == 0 and dc["repeticiones"] == 3
    assert "no se aplican el control de huecos ni las líneas de quiebre" == dc["no_aplicado"]
    assert dc["veredicto"] == "sin veredicto ni umbral" and "veredicto" not in r


def test_1_defaults(tmp_path):
    x, y, z = random_plane(50.0, 2.0, 0.03, seed=2)
    f = write_las(tmp_path / "d.las", x, y, z)
    r = s.cross_validate_dtm(str(f))
    assert r["declaracion"]["tamanos_bloque_m"] == [5.0, 10.0, 20.0, 40.0]
    assert [c["configuracion"] for c in r["configuraciones"]] == ["azar", "bloques_5m", "bloques_10m", "bloques_20m",
                                                                  "bloques_40m"]
    dc = r["declaracion"]
    assert (dc["resolucion_m"], dc["fraccion_retenida"], dc["repeticiones"], dc["semilla"], dc["tin_max_edge_m"]) == \
        (0.5, 0.1, 3, 0, None)


def test_8_only_tin_and_no_breaklines(small):
    f, _ = small
    with pytest.raises(ToolError, match="solo valida el MDT TIN"):
        s.cross_validate_dtm(str(f), method="idw")
    with pytest.raises(ToolError, match="líneas de quiebre"):
        s.cross_validate_dtm(str(f), breaklines="lineas.dxf")


@pytest.mark.parametrize("kw, msg", [({"holdout_fraction": 0.0}, "holdout_fraction"),
                                     ({"holdout_fraction": 0.6}, "holdout_fraction"),
                                     ({"repeats": 0}, "repeats"), ({"seed": 1.5}, "seed"),
                                     ({"block_sizes_m": [0.75]}, "múltiplo"), ({"block_sizes_m": [5, 5]}, "repetidos"),
                                     ({"resolution": 0}, "resolution"), ({"tin_max_edge_m": -1}, "tin_max_edge_m"),
                                     ({"aoi": f"POLYGON(({X0 + 500} {Y0},{X0 + 600} {Y0},{X0 + 600} {Y0 + 100},"
                                              f"{X0 + 500} {Y0})))"}, "aoi")])
def test_validation(small, kw, msg):
    f, _ = small
    with pytest.raises(ToolError, match=msg):
        s.cross_validate_dtm(str(f), **kw)


def test_e4_withheld_ground_excluded_and_warned(tmp_path):
    x, y, z = random_plane(50.0, 2.0, 0.03, seed=4)
    wh = (np.arange(len(x)) % 10 == 0).astype(np.uint8)
    f = write_las(tmp_path / "w.las", x, y, z, withheld=wh)
    r = s.cross_validate_dtm(str(f), block_sizes_m=[10])
    assert r["entrega"]["puntos_suelo"] == int((wh == 0).sum())
    assert r["entrega"]["suelo_withheld_excluido"] == int(wh.sum())
    assert any("withheld" in a and "create_surface" in a for a in r["avisos"])


def test_aoi_restricts_ground_and_area(tmp_path):
    x, y, z = random_plane(80.0, 2.0, 0.03, seed=6)
    f = write_las(tmp_path / "o.las", x, y, z)
    aoi = f"POLYGON(({X0 + 10} {Y0 + 10},{X0 + 50} {Y0 + 10},{X0 + 50} {Y0 + 50},{X0 + 10} {Y0 + 50},{X0 + 10} {Y0 + 10}))"
    r = s.cross_validate_dtm(str(f), aoi=aoi, block_sizes_m=[10])
    inside = ((x - X0) > 10) & ((x - X0) < 50) & ((y - Y0) > 10) & ((y - Y0) < 50)
    assert abs(r["entrega"]["puntos_suelo"] - int(inside.sum())) <= 2
    assert r["entrega"]["area"] == "aoi" and r["entrega"]["area_m2"] == pytest.approx(1600.0, rel=0.01)


def test_adjacent_files_equal_single_file(tmp_path):
    x, y, z = random_plane(60.0, 2.0, 0.03, seed=8)
    t = np.arange(len(x), dtype=float)
    one = write_las(tmp_path / "uno" / "all.las", x, y, z, t=t)
    w = (x - X0) < 30
    write_las(tmp_path / "dos" / "w.las", x[w], y[w], z[w], t=t[w])
    write_las(tmp_path / "dos" / "e.las", x[~w], y[~w], z[~w], t=t[~w])
    a = s.cross_validate_dtm(str(one), block_sizes_m=[10])
    b = s.cross_validate_dtm(str(tmp_path / "dos"), block_sizes_m=[10])
    for ca, cb in zip(a["configuraciones"], b["configuraciones"]):
        assert ca["retenidos"] == cb["retenidos"] and ca["sin_prediccion"] == cb["sin_prediccion"]
        assert ca["rmse_m"] == pytest.approx(cb["rmse_m"], rel=1e-9, abs=1e-12)
    assert b["entrega"]["archivos"] == ["e.las", "w.las"]


# ------------------------------------------------------------------------------------------------ criterio 11

def test_11_products_registry_and_report(small):
    f, r = small
    out = r["archivos_salida"]
    for k in ("json", "csv", "png"):
        assert Path(out[k]).is_file() and Path(out[k]).stat().st_size > 0
    rows = Path(out["csv"]).read_text(encoding="utf-8").splitlines()
    assert rows[0].split(",") == ["configuracion", "bloque_m", "desde_m", "hasta_m", "n", "sin_prediccion", "rmse_m",
                                  "sesgo_m", "fraccion_area"]
    assert len(rows) == 1 + 4 * (len(xval.EDGES) - 1)
    assert "insuficiente" in Path(out["csv"]).read_text(encoding="utf-8")
    jobs = [json.loads(line) for line in (f.parent / "topo_out" / "jobs.jsonl").read_text(encoding="utf-8").splitlines()]
    j = next(q for q in jobs if q["tool"] == "cross_validate_dtm")
    assert {Path(m["name"]).name for m in j["outputs_meta"]} >= {Path(out[k]).name for k in ("json", "csv", "png")}
    assert all("sha256" in m for m in j["outputs_meta"])
    rep = s.make_report(str(f.parent), products=[out["json"]])
    html = Path(rep["html"]).read_text(encoding="utf-8")
    assert "cross_validate_dtm" in html and "no es exactitud absoluta" in html and "bloques_10m" in html
