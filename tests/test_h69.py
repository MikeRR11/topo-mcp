"""H69: registro entre épocas sobre zonas estables (register_surfaces) y compare_surfaces con registration_json. Soluciones
cerradas 7(a)–(g) sobre z = 100 + 0,03·x + 5·sin(x/20)·cos(y/15) (200 × 200 m, 0,5 m), verdad (0,70, −0,40, 0,15)."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import Point, box

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from topo_mcp import registration as reg, server as s  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402

X0, Y0 = 500000.0, 4500000.0           # coordenadas genéricas en ETRS89 / UTM 30N
RES, SIZE = 0.5, 200.0
T = (0.70, -0.40, 0.15)
CX, CY = X0 + 100.0, Y0 + 100.0


def centers():
    n = int(SIZE / RES)
    xs = X0 + (np.arange(n) + 0.5) * RES
    ys = Y0 + SIZE - (np.arange(n) + 0.5) * RES
    return np.meshgrid(xs, ys)


def relief(x, y):
    u, v = x - X0, y - Y0
    return 100 + 0.03 * u + 5 * np.sin(u / 20) * np.cos(v / 15)


def plane3(x, y):
    return 100 + 0.03 * (x - X0)


def flat(x, y):
    return np.full_like(x, 100.0)


def cone(x, y, R=25.0, h=3.0):
    r = np.hypot(x - CX, y - CY)
    return np.where(r < R, h * (1 - r / R), 0.0)


def write_tif(path: Path, z: np.ndarray) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(path, "w", driver="GTiff", height=z.shape[0], width=z.shape[1], count=1, dtype="float64",
                       crs="EPSG:25830", transform=from_origin(X0, Y0 + SIZE, RES, RES), nodata=-9999.0) as d:
        d.write(np.where(np.isfinite(z), z, -9999.0), 1)
    return path


def epochs(tmp: Path, fn=relief, t=T, noise=0.0, seed=0, change=None, pile=True, dist="normal"):
    """antigua(x) = fn(x); nueva(x) = fn(x − t) + Δz (+ acopio en la nueva) (+ ruido iid en cada época)."""
    x, y = centers()
    rng = np.random.default_rng(seed)
    draw = (lambda: rng.normal(0, noise, x.shape)) if dist == "normal" else (lambda: rng.laplace(0, noise, x.shape))
    old = fn(x, y) + (draw() if noise else 0.0)
    new = fn(x - t[0], y - t[1]) + t[2] + (cone(x, y) if pile else 0.0) + (draw() if noise else 0.0)
    if change is not None:
        new = new + change
    return write_tif(tmp / "nueva.tif", new), write_tif(tmp / "antigua.tif", old)


STABLE = box(X0 + 5, Y0 + 5, X0 + SIZE - 5, Y0 + SIZE - 5).difference(Point(CX, CY).buffer(30)).wkt


def dh(r):
    d = r["desplazamiento"]
    return math.hypot(d["dx_m"] - T[0], d["dy_m"] - T[1]), d["dz_m"] - T[2]


# ------------------------------------------------------------------------------------------------ 7(a)

def test_7a_without_noise(tmp_path):
    n, o = epochs(tmp_path)
    r = s.register_surfaces(str(n), str(o), STABLE)
    h, z = dh(r)
    assert h <= 5e-4 and abs(z) <= 5e-4, (h, z)
    assert r["modelo"] == "traslacion" and r["iteraciones"] >= 2
    assert r["observabilidad"]["lambda_min"] >= 3e-4 and r["observabilidad"]["umbral"] == 3e-4
    assert not any("cambió" in w for w in r["avisos"])


# ------------------------------------------------------------------------------------------------ 7(b)

def test_7b_flat_plane_is_not_observable(tmp_path):
    n, o = epochs(tmp_path, fn=plane3)
    with pytest.raises(ToolError, match=r"λ_min = .* < 0.0003.*model=\"vertical\"") as e:
        s.register_surfaces(str(n), str(o), STABLE)
    assert "hecho 2" in str(e.value)
    r = s.register_surfaces(str(n), str(o), STABLE, model="vertical")
    assert r["desplazamiento"]["dz_m"] == pytest.approx(T[2] - 0.03 * T[0], abs=1e-3)       # Δz − ∇·t
    assert r["desplazamiento"]["dx_m"] == 0.0 and r["desplazamiento"]["dy_m"] == 0.0
    assert any("Modelo vertical" in w and "sesgado" in w for w in r["avisos"])


# ------------------------------------------------------------------------------------------------ 7(c)

def test_7c_changed_stable_cells(tmp_path):
    x, y = centers()
    rng = np.random.default_rng(3)
    inside = np.asarray(__import__("shapely").contains_xy(__import__("shapely").from_wkt(STABLE), x, y))
    change = np.where(inside & (rng.random(x.shape) < 0.05), 3.0, 0.0)
    n, o = epochs(tmp_path, change=change)
    r = s.register_surfaces(str(n), str(o), STABLE)
    h, z = dh(r)
    assert h <= 5e-3 and abs(z) <= 5e-3, (h, z)
    st = r["residuo_estable"]
    # Enmienda 1: aviso de E2 (|r| > 6·σ_MAD en más del 3 %); el LoD (P95) queda inflado, y el aviso lo dice
    assert st["fraccion_mayor_6sigma"] > 0.03 and any("cambió o no es estable" in w for w in r["avisos"])
    assert r["lod95_estable_m"] == st["p95_abs_m"] and st["lod95_normal_m"] == pytest.approx(1.96 * st["sigma_mad_m"])
    assert st["sigma_mad_m"] < 0.005 and st["rms_m"] > 0.3                     # robusto: el MAD no ve los +3 m


# ------------------------------------------------------------------------------------------------ 7(d)

def test_7d_vertical_on_horizontal_ground(tmp_path):
    n, o = epochs(tmp_path, fn=flat)
    r = s.register_surfaces(str(n), str(o), STABLE, model="vertical")
    assert r["desplazamiento"]["dz_m"] == pytest.approx(T[2], abs=5e-4)


def test_7d_vertical_uses_the_median(tmp_path):
    x, y = centers()
    rng = np.random.default_rng(4)
    change = np.where(rng.random(x.shape) < 0.05, 3.0, 0.0)
    n, o = epochs(tmp_path, fn=flat, change=change)
    r = s.register_surfaces(str(n), str(o), STABLE, model="vertical")
    assert r["desplazamiento"]["dz_m"] == pytest.approx(T[2], abs=5e-4)          # la media daría ~0,30


# ------------------------------------------------------------------------------------------------ 7(e)

def test_7e_lod_with_the_bilinear_factor(tmp_path):
    sigma = 0.01
    n, o = epochs(tmp_path, noise=sigma, seed=11)
    r = s.register_surfaces(str(n), str(o), STABLE)
    d = r["desplazamiento"]
    fx = (d["dx_m"] / RES) % 1.0
    fy = (-d["dy_m"] / RES) % 1.0
    w = ((1 - fx) ** 2 + fx ** 2) * ((1 - fy) ** 2 + fy ** 2)
    ref = 1.96 * sigma * math.sqrt(1 + w)
    assert abs(r["lod95_estable_m"] - ref) <= 0.05 * ref, (r["lod95_estable_m"], ref)
    assert r["lod95_estable_m"] < 0.9 * 1.96 * math.sqrt(2) * sigma                # menor que la fórmula ingenua
    h, z = dh(r)
    assert h <= 2e-3 and abs(z) <= 2e-3


# ------------------------------------------------------------------------------------------------ 7(f) y criterio 6

def test_7f_pile_volume_after_registration(tmp_path):
    n, o = epochs(tmp_path)
    r = s.register_surfaces(str(n), str(o), STABLE)
    al = r["archivos_salida"]["alineada"]
    out = s.compare_surfaces(al, str(o), threshold="lod95_estable", registration_json=r["archivos_salida"]["json"])
    res = json.loads(out[1])
    V = math.pi * 25 ** 2 * 3 / 3
    assert abs(res["gain_m3"] - V) <= 5e-3 * V, (res["gain_m3"], V)
    assert res["threshold"] == pytest.approx(r["lod95_estable_m"]) and res["registro"]["umbral"] == "lod95_estable"
    assert res["registro"]["desplazamiento"] == r["desplazamiento"]
    # sin registro, el desajuste se lee como cambio
    raw = json.loads(s.compare_surfaces(str(n), str(o))[1])
    assert raw["loss_m3"] > 100 and abs(raw["gain_m3"] - V) > 0.05 * V


def test_6_registration_json_checks(tmp_path):
    n, o = epochs(tmp_path)
    r = s.register_surfaces(str(n), str(o), STABLE)
    j, al = r["archivos_salida"]["json"], r["archivos_salida"]["alineada"]
    with pytest.raises(ToolError, match="no es la alineada de ese registro"):
        s.compare_surfaces(str(n), str(o), registration_json=j)
    other = write_tif(tmp_path / "otra" / "antigua.tif", relief(*centers()) + 0.001)
    with pytest.raises(ToolError, match="no es la antigua de ese registro"):
        s.compare_surfaces(al, str(other), registration_json=j)
    with pytest.raises(ToolError, match="necesita registration_json"):
        s.compare_surfaces(al, str(o), threshold="lod95_estable")
    # con las σ de H51, lod95_m se informa al lado
    res = json.loads(s.compare_surfaces(al, str(o), threshold="lod95_estable", registration_json=j,
                                        sigma_z_new_m=0.02, sigma_z_old_m=0.02)[1])
    assert res["incertidumbre"]["lod95_m"] == pytest.approx(1.96 * math.sqrt(2) * 0.02, rel=1e-9)
    assert res["incertidumbre"]["umbral"] == "numerico" and res["registro"]["lod95_estable_m"] == r["lod95_estable_m"]


def test_6_without_registration_json_registry_unchanged(tmp_path):
    n, o = epochs(tmp_path)
    s.compare_surfaces(str(n), str(o), threshold=0.1)
    j = [json.loads(q) for q in (tmp_path / "topo_out" / "jobs.jsonl").read_text(encoding="utf-8").splitlines()][-1]
    assert "registration_json" not in j["params"] and "registro" not in j["result"]


# ------------------------------------------------------------------------------------------------ 7(g) y criterio 1

def test_7g_errors(tmp_path):
    n, o = epochs(tmp_path)
    with pytest.raises(ToolError, match="Sin zonas estables no se alinea"):
        s.register_surfaces(str(n), str(o))
    far = box(X0 + 1000, Y0 + 1000, X0 + 1100, Y0 + 1100).wkt
    with pytest.raises(ToolError, match="Sin zonas estables no se alinea"):
        s.register_surfaces(str(n), str(o), far)
    n2, o2 = epochs(tmp_path / "lejos", t=(4.3, -3.1, 0.15))
    with pytest.raises(ToolError, match="no converge en max_iter = 1"):
        s.register_surfaces(str(n2), str(o2), STABLE, max_iter=1)
    with pytest.raises(ToolError, match="model"):
        s.register_surfaces(str(n), str(o), STABLE, model="rigido")
    with pytest.raises(ToolError, match="max_iter"):
        s.register_surfaces(str(n), str(o), STABLE, max_iter=0)


def test_1_different_grids(tmp_path):
    """La nueva en otra rejilla (desplazada un cuarto de celda): se muestrea por coordenadas."""
    x, y = centers()
    old = write_tif(tmp_path / "antigua.tif", relief(x, y))
    xs, ys = x + 0.125, y - 0.125
    new = relief(xs - T[0], ys - T[1]) + T[2]
    p = tmp_path / "nueva.tif"
    with rasterio.open(p, "w", driver="GTiff", height=new.shape[0], width=new.shape[1], count=1, dtype="float64",
                       crs="EPSG:25830", transform=from_origin(X0 + 0.125, Y0 + SIZE - 0.125, RES, RES), nodata=-9999.0) as d:
        d.write(new, 1)
    r = s.register_surfaces(str(p), str(old), STABLE)
    h, z = dh(r)
    assert h <= 5e-4 and abs(z) <= 5e-4


# ------------------------------------------------------------------------------------------------ criterios 4 y 5

def test_5_products_and_report(tmp_path):
    n, o = epochs(tmp_path)
    r = s.register_surfaces(str(n), str(o), STABLE)
    out = r["archivos_salida"]
    with rasterio.open(out["alineada"]) as a, rasterio.open(o) as b:
        al, old = a.read(1), b.read(1)
        assert a.transform == b.transform and a.shape == b.shape
    valid = al != -9999
    assert valid.sum() > 0.95 * al.size and (~valid).sum() > 0                # sin dato donde falta un vecino
    x, y = centers()
    far = np.hypot(x - CX, y - CY) > 30
    assert np.max(np.abs(al[valid & far] - old[valid & far])) < 0.01           # alineada ≈ antigua fuera del acopio
    with rasterio.open(out["residuo"]) as rr:
        res = rr.read(1)
    assert (res != -9999).sum() == r["zonas_estables"]["celdas_con_dato_en_las_dos"]
    st = r["residuo_estable"]
    for k in ("mediana_m", "sigma_mad_m", "rms_m", "p95_abs_m", "fraccion_mayor_3sigma", "lod95_estable_m"):
        assert k in st
    assert r["zonas_estables"]["area_m2"] == pytest.approx(r["zonas_estables"]["celdas"] * RES * RES)
    assert "probado en dos pares reales de dron sin zonas duras" in r["validacion"]   # H69 paso 2, criterio 5
    jobs = [json.loads(q) for q in (tmp_path / "topo_out" / "jobs.jsonl").read_text(encoding="utf-8").splitlines()]
    j = [q for q in jobs if q["tool"] == "register_surfaces"][-1]
    assert {m["name"] for m in j["outputs_meta"]} == {Path(out[k]).name for k in ("alineada", "residuo", "json")}
    rj = json.loads(Path(out["json"]).read_text(encoding="utf-8"))
    assert rj["superficies"]["alineada"]["sha256"] == next(m["sha256"] for m in j["outputs_meta"]
                                                          if m["name"] == Path(out["alineada"]).name)
    rep = s.make_report(str(tmp_path), products=[out["alineada"]])
    html = Path(rep["html"]).read_text(encoding="utf-8")
    assert "register_surfaces" in html and "lod95_estable_m" in html


def test_bilinear_strict():
    a = np.arange(16, dtype=float).reshape(4, 4)
    Tg = from_origin(0, 4, 1, 1)
    v = reg.bilinear_strict(a, Tg, np.array([1.0, 1.5, 0.2, 3.9]), np.array([3.0, 2.5, 3.0, 0.1]))
    assert v[0] == pytest.approx(a[0, 0] * 0.25 + a[0, 1] * 0.25 + a[1, 0] * 0.25 + a[1, 1] * 0.25)
    assert v[1] == pytest.approx(a[1, 1]) and np.isnan(v[2]) and np.isnan(v[3])
    b = a.copy(); b[1, 1] = np.nan
    assert np.isnan(reg.bilinear_strict(b, Tg, np.array([1.2]), np.array([2.8]))[0])


# ------------------------------------------------------------------------------------------------ 7(h), Enmienda 1

def test_7h_heavy_tails_lod_is_the_p95(tmp_path):
    """Ruido de Laplace (b = 1 cm) en cada época, sin cambio: el LoD es el P95 de |r| (no 1,96·σ_MAD), el 5 % de lo estable
    queda por encima y no hay aviso de zonas que cambiaron."""
    from scipy.ndimage import map_coordinates
    import shapely
    n, o = epochs(tmp_path, noise=0.01, seed=21, dist="laplace")
    r = s.register_surfaces(str(n), str(o), STABLE)
    d = r["desplazamiento"]
    with rasterio.open(n) as a, rasterio.open(o) as b:
        new, old = a.read(1), b.read(1)
    x, y = centers()
    stable = np.asarray(shapely.contains_xy(shapely.from_wkt(STABLE), x, y))
    # residuo independiente: bilineal de scipy (map_coordinates de orden 1) sobre la nueva en x + t
    col = (x + d["dx_m"] - X0) / RES - 0.5
    row = (Y0 + SIZE - (y + d["dy_m"])) / RES - 0.5
    zn = map_coordinates(new, [row[stable], col[stable]], order=1, mode="constant", cval=np.nan)
    res = zn - d["dz_m"] - old[stable]
    res = res[np.isfinite(res)]
    p95 = float(np.percentile(np.abs(res), 95))
    st = r["residuo_estable"]
    assert abs(r["lod95_estable_m"] - p95) <= 0.03 * p95, (r["lod95_estable_m"], p95)
    above = float(np.mean(np.abs(res) > r["lod95_estable_m"]))
    assert 0.045 <= above <= 0.055, above
    assert st["razon_p95_normal"] > 1.05                                         # colas pesadas: P95 > 1,96·σ_MAD
    assert float(np.mean(np.abs(res) > st["lod95_normal_m"])) > 0.06             # 1,96·σ_MAD no es un nivel del 95 %
    assert not any("cambió o no es estable" in w for w in r["avisos"])
    assert st["fraccion_mayor_6sigma"] <= 0.03
