"""H51: incertidumbre de los volúmenes (compute_volume) y nivel de detección LoD95 de la DoD (compare_surfaces).
Casos cerrados de los criterios de la DT; sin σ no cambia nada salvo el campo incertidumbre."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from topo_mcp import env  # noqa: E402

env.configure()

import rasterio  # noqa: E402
from rasterio.transform import from_origin  # noqa: E402

from topo_mcp import server as s  # noqa: E402
from topo_mcp import terrain  # noqa: E402
from topo_mcp import uncertainty as unc  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402

X0, Y0, RES = 1000.0, 2000.0, 0.5
NR, NC = 80, 100                       # 100 × 80 celdas de 0,5 m
A = NR * NC * RES * RES                # 2000 m²


def raster(path: Path, z: np.ndarray, res: float = RES, dtype: str = "float64", nodata=-9999.0) -> Path:
    with rasterio.open(path, "w", driver="GTiff", width=z.shape[1], height=z.shape[0], count=1, dtype=dtype,
                       crs="EPSG:9377", transform=from_origin(X0, Y0, res, res), nodata=nodata) as ds:
        ds.write(z.astype(dtype), 1)
    return path


def acc_json(path: Path, mdt: Path | None, me_cm: float, sd_cm: float, n: int, cover: str = "NVA",
             verdict: str = "APROBADO") -> Path:
    """JSON con la estructura de check_accuracy (bloque, «usados», veredicto y MDT)."""
    data = {"clase_cm": 10, "RMSEV2_cm": 2, "avisos": [],
            cover: {"puntos_en_csv": n, "usados": {"n": n, "error_medio_cm": me_cm, "desv_tipica_cm": sd_cm},
                    "veredicto": verdict}}
    if mdt is not None:
        data["mdt"] = str(mdt)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def rel(a: float, b: float) -> float:
    return abs(a - b) / abs(b)


def flat(v: float, nr: int = NR, nc: int = NC) -> np.ndarray:
    return np.full((nr, nc), v, dtype="float64")


def direct_sum(w: np.ndarray, res: float, L: float) -> float:
    """Σᵢ Σⱼ wᵢ wⱼ ρ(dᵢⱼ) por la definición, par a par."""
    r, c = np.nonzero(w)
    x, y, ww = c * res, r * res, w[r, c]
    d = np.hypot(x[:, None] - x[None, :], y[:, None] - y[None, :])
    if L == 0:
        rho = (d == 0).astype(float)
    else:
        t = d / L
        rho = np.where(t < 1, 1 - 1.5 * t + 0.5 * t ** 3, 0.0)
    return float(ww @ rho @ ww)


# ------------------------------------------------------------------------------------------------ criterio 1 y 11

def test_without_sigma_nothing_changes_and_is_logged(tmp_path):
    top = raster(tmp_path / "sup.tif", flat(102.0))
    r = s.compute_volume(str(top), base_elevation=100.0)
    assert r["incertidumbre"] == unc.NO_UNCERTAINTY == "sin incertidumbre: no se dio sigma_z ni accuracy_json"
    assert r["cut_m3"] == round(2 * A, 3) and r["fill_m3"] == 0.0
    old = raster(tmp_path / "old.tif", flat(100.0))
    d = json.loads(s.compare_surfaces(str(top), str(old), threshold=0.2)[1])
    assert d["incertidumbre"] == unc.NO_UNCERTAINTY and d["threshold"] == 0.2 and "lod95_m" not in d
    # criterio 11: el bloque va en el resultado y en jobs.jsonl
    r2 = s.compute_volume(str(top), base_elevation=100.0, sigma_z_m=0.1)
    log = [json.loads(q) for q in (tmp_path / "topo_out" / "jobs.jsonl").read_text(encoding="utf-8").splitlines()]
    vols = [e for e in log if e["tool"] == "compute_volume"]
    assert vols[0]["result"]["incertidumbre"] == unc.NO_UNCERTAINTY
    assert vols[-1]["result"]["incertidumbre"] == r2["incertidumbre"] and isinstance(r2["incertidumbre"], dict)
    d2 = json.loads(s.compare_surfaces(str(top), str(old), threshold="lod95", sigma_z_new_m=0.05, sigma_z_old_m=0.08)[1])
    log = [json.loads(q) for q in (tmp_path / "topo_out" / "jobs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert log[-1]["tool"] == "compare_surfaces" and log[-1]["result"]["incertidumbre"]["lod95_m"] == d2["incertidumbre"]["lod95_m"]


# ------------------------------------------------------------------------------------------------ criterio 2

def test_systematic_box(tmp_path):
    top = raster(tmp_path / "sup.tif", flat(102.0))
    r = s.compute_volume(str(top), base_elevation=100.0, sigma_z_m=0.10)["incertidumbre"]
    assert rel(r["neto"]["u_m3"], A * 0.10) <= 1e-9
    assert rel(r["neto"]["U95_m3"], 1.96 * A * 0.10) <= 1e-9
    assert rel(r["corte"]["u_m3"], A * 0.10) <= 1e-9 and r["relleno"]["u_m3"] == 0.0
    assert r["fuentes"]["base"]["tratamiento"].startswith("cota fija")
    base = raster(tmp_path / "base.tif", flat(100.0))
    r = s.compute_volume(str(top), base_surface=str(base), sigma_z_m=0.10, sigma_z_base_m=0.05)["incertidumbre"]
    assert rel(r["neto"]["u_m3"], A * math.sqrt(0.10 ** 2 + 0.05 ** 2)) <= 1e-9
    assert rel(r["neto"]["U95_m3"], 1.96 * A * math.sqrt(0.10 ** 2 + 0.05 ** 2)) <= 1e-9
    # una superficie de diseño se declara con σ = 0
    r = s.compute_volume(str(top), base_surface=str(base), sigma_z_m=0.10, sigma_z_base_m=0.0)["incertidumbre"]
    assert rel(r["neto"]["u_m3"], A * 0.10) <= 1e-9 and "diseño" in r["fuentes"]["base"]["nota"]


# ------------------------------------------------------------------------------------------------ criterio 3

def test_accuracy_json_closed_forms(tmp_path):
    top = raster(tmp_path / "sup.tif", flat(102.0))
    me, sd, n = 0.03, 0.08, 25
    j = acc_json(tmp_path / "exactitud.json", top, me * 100, sd * 100, n)
    ub = math.sqrt(me ** 2 + sd ** 2 / n)
    a, N = RES * RES, NR * NC

    def u(**kw):
        return s.compute_volume(str(top), base_elevation=100.0, accuracy_json=str(j), **kw)["incertidumbre"]

    r0 = u(correlation_length_m=0)
    u0 = math.sqrt((A * ub) ** 2 + a ** 2 * sd ** 2 * N)
    assert rel(r0["neto"]["u_m3"], u0) <= 1e-9
    assert rel(r0["neto"]["u_sistematico_m3"], A * ub) <= 1e-9
    assert rel(r0["neto"]["u_aleatorio_m3"], a * sd * math.sqrt(N)) <= 1e-9
    rn = u()
    uinf = A * math.sqrt(ub ** 2 + sd ** 2)
    assert rel(rn["neto"]["u_m3"], uinf) <= 1e-9 and rel(rn["neto"]["U95_m3"], 1.96 * uinf) <= 1e-9
    assert rel(rn["neto"]["cotas"]["L0"]["u_m3"], u0) <= 1e-9 and rel(rn["neto"]["cotas"]["Linf"]["u_m3"], uinf) <= 1e-9
    assert "totalmente correlacionada" in rn["correlacion"]
    info = rn["fuentes"]["superficie"]
    assert info["n"] == n and rel(info["u_b_m"], ub) <= 1e-9 and rel(info["sigma_r_m"], sd) <= 1e-9
    r9 = u(correlation_length_m=1e9)
    assert rel(r9["neto"]["u_m3"], rn["neto"]["u_m3"]) <= 1e-6
    r10 = u(correlation_length_m=10.0)
    assert u0 < r10["neto"]["u_m3"] < uinf
    assert r10["neto"]["cotas"]["L0"]["u_m3"] == r0["neto"]["u_m3"]
    assert "L = 10 m" in r10["correlacion"]


# ------------------------------------------------------------------------------------------------ criterio 4

@pytest.mark.parametrize("L", [0.0, 2.0, 7.3, 50.0])
def test_double_sum_equals_direct_with_polygon_weights(tmp_path, L):
    nr = nc = 40
    top = raster(tmp_path / "sup.tif", flat(103.0, nr, nc))
    poly = "POLYGON((1001.3 1999.2, 1018.7 1997.9, 1019.4 1985.1, 1010.2 1981.3, 1003.9 1988.8, 1001.3 1999.2))"
    j = acc_json(tmp_path / "exactitud.json", top, 2.0, 6.0, 30)
    r = s.compute_volume(str(top), base_elevation=100.0, polygon_wkt=poly, accuracy_json=str(j),
                         correlation_length_m=L)["incertidumbre"]
    with rasterio.open(top) as ds:
        w = terrain._polygon_weights(ds, poly)
    assert ((w > 0) & (w < 1)).sum() > 20                       # hay celdas de borde con fracción
    ref = direct_sum(w, RES, L)
    assert rel(r["neto"]["suma_doble_wwrho"], ref) <= 1e-9
    assert rel(unc.spherical_sum(w, RES, RES, L), ref) <= 1e-9


def test_monte_carlo_L0(tmp_path):
    """V − V_verdadero = a·Σ w (b + εᵢ), b ~ N(0, u_b), ε iid ~ N(0, σ_r): su desviación es la u de la herramienta."""
    nr = nc = 40
    top = raster(tmp_path / "sup.tif", flat(103.0, nr, nc))
    poly = "POLYGON((1001.3 1999.2, 1018.7 1997.9, 1019.4 1985.1, 1010.2 1981.3, 1003.9 1988.8, 1001.3 1999.2))"
    me, sd, n = 0.0, 0.05, 4                                     # parte sistemática y aleatoria comparables
    j = acc_json(tmp_path / "exactitud.json", top, me, sd * 100, n)
    r = s.compute_volume(str(top), base_elevation=100.0, polygon_wkt=poly, accuracy_json=str(j),
                         correlation_length_m=0)["incertidumbre"]
    with rasterio.open(top) as ds:
        w = terrain._polygon_weights(ds, poly)
    ub = math.sqrt(me ** 2 + sd ** 2 / n)
    a = RES * RES
    rng = np.random.default_rng(51)
    reps = 10_000
    wf = w[w > 0]
    errs = a * (rng.normal(0, ub, reps) * wf.sum() + rng.normal(0, sd, (reps, wf.size)) @ wf)
    assert abs(errs.std(ddof=1) / r["neto"]["u_m3"] - 1) <= 0.025


# ------------------------------------------------------------------------------------------------ criterio 5

def test_cut_fill_and_ambiguous(tmp_path):
    z = flat(101.0)
    z[:, NC // 2:] = 99.0                                       # mitad a +1 m, mitad a −1 m
    top = raster(tmp_path / "sup.tif", z)
    r = s.compute_volume(str(top), base_elevation=100.0, sigma_z_m=0.10)["incertidumbre"]
    ac = af = A / 2
    assert rel(r["corte"]["u_m3"], ac * 0.10) <= 1e-9 and rel(r["relleno"]["u_m3"], af * 0.10) <= 1e-9
    assert rel(r["neto"]["u_m3"], A * 0.10) <= 1e-9
    assert r["zona_ambigua"]["area_m2"] == 0.0 and not any("ambigua" in w for w in r["avisos"])
    z = flat(100.05)
    z[:, NC // 2:] = 99.95                                      # ±0,05 m < 1,96·0,10: todo ambiguo
    top = raster(tmp_path / "sup2.tif", z)
    r = s.compute_volume(str(top), base_elevation=100.0, sigma_z_m=0.10)["incertidumbre"]
    za = r["zona_ambigua"]
    assert za["area_m2"] == A and za["pct_del_corte"] == 100.0 and za["pct_del_relleno"] == 100.0
    assert any("Zona ambigua grande" in w for w in r["avisos"])


# ------------------------------------------------------------------------------------------------ criterios 6–8

def plane(nr: int = NR, nc: int = NC) -> np.ndarray:
    r, c = np.mgrid[0:nr, 0:nc]
    return 100.0 + 0.013 * c * RES - 0.007 * r * RES


def test_lod_without_noise(tmp_path):
    s1, s2 = 0.05, 0.08
    lod = 1.96 * math.sqrt(s1 ** 2 + s2 ** 2)
    old = raster(tmp_path / "old.tif", plane())
    for eps, expected in ((1e-4, NR * NC), (-1e-4, 0)):
        new = raster(tmp_path / f"new_{eps}.tif", plane() + lod + eps)
        d = json.loads(s.compare_surfaces(str(new), str(old), threshold="lod95", sigma_z_new_m=s1, sigma_z_old_m=s2)[1])
        assert d["significant_cells"] == expected
        assert rel(d["incertidumbre"]["lod95_m"], lod) <= 1e-9 and d["incertidumbre"]["umbral"] == "lod95"
        assert rel(d["threshold"], lod) <= 1e-12


@pytest.mark.parametrize("dtype", ["float64", "float32"])
def test_lod_with_noise_flags_five_percent(tmp_path, dtype):
    s1, s2, n = 0.05, 0.08, 320
    rng = np.random.default_rng(7)
    base = plane(n, n)
    old = raster(tmp_path / "old.tif", base + rng.normal(0, s2, (n, n)), dtype=dtype)
    new = raster(tmp_path / "new.tif", base + rng.normal(0, s1, (n, n)), dtype=dtype)
    d = json.loads(s.compare_surfaces(str(new), str(old), threshold="lod95", sigma_z_new_m=s1, sigma_z_old_m=s2)[1])
    assert d["common_cells"] == n * n >= 100_000
    assert abs(d["significant_pct"] - 5.0) <= 0.3


def test_gain_loss_uncertainty_box(tmp_path):
    s1, s2 = 0.05, 0.08
    z = plane()
    old = raster(tmp_path / "old.tif", z)
    z2 = z.copy()
    z2[10:30, 20:60] += 1.0                                     # caja elevada 1 m
    new = raster(tmp_path / "new.tif", z2)
    d = json.loads(s.compare_surfaces(str(new), str(old), threshold="lod95", sigma_z_new_m=s1, sigma_z_old_m=s2)[1])
    ab = 20 * 40 * RES * RES
    u = d["incertidumbre"]
    assert rel(u["ganancia"]["u_m3"], ab * math.sqrt(s1 ** 2 + s2 ** 2)) <= 1e-9
    assert rel(u["ganancia"]["U95_m3"], 1.96 * ab * math.sqrt(s1 ** 2 + s2 ** 2)) <= 1e-9
    assert u["perdida"]["u_m3"] == 0.0 and rel(d["gain_m3"], ab) <= 1e-9
    assert any("sesgo que introduce el propio umbral" in w for w in u["avisos"])
    # umbral numérico: se respeta y se informa el LoD95 al lado
    d = json.loads(s.compare_surfaces(str(new), str(old), threshold=0.5, sigma_z_new_m=s1, sigma_z_old_m=s2)[1])
    assert d["threshold"] == 0.5 and d["incertidumbre"]["umbral"] == "numerico"
    assert rel(d["incertidumbre"]["lod95_m"], 1.96 * math.sqrt(s1 ** 2 + s2 ** 2)) <= 1e-9


# ------------------------------------------------------------------------------------------------ criterio 9

def test_input_errors(tmp_path):
    top = raster(tmp_path / "sup.tif", flat(102.0))
    base = raster(tmp_path / "base.tif", flat(100.0))
    j = acc_json(tmp_path / "exactitud.json", top, 1.0, 5.0, 20)
    cases = [
        (dict(base_elevation=100.0, sigma_z_m=0.1, accuracy_json=str(j)), "a la vez"),
        (dict(base_surface=str(base), sigma_z_m=0.1), "no para la base"),
        (dict(base_surface=str(base), sigma_z_base_m=0.1), "no para la superficie"),
        (dict(base_elevation=100.0, sigma_z_m=0.1, correlation_length_m=10.0), "se desconoce qué parte es sistemática"),
        (dict(base_elevation=100.0, correlation_length_m=10.0), "solo se aplica"),
        (dict(base_elevation=100.0, accuracy_json=str(j), accuracy_cover="VVA"), "no tiene el bloque VVA"),
        (dict(base_elevation=100.0, accuracy_json=str(acc_json(tmp_path / "n1.json", top, 1.0, 5.0, 1))), "n = 1"),
        (dict(base_elevation=100.0, accuracy_json=str(j), correlation_length_m=-1.0), "≥ 0"),
        (dict(base_elevation=100.0, sigma_z_m=-0.1), "≥ 0"),
        (dict(base_elevation=100.0, sigma_z_m=0.1, sigma_z_base_m=0.1), "cota fija"),
    ]
    for kw, msg in cases:
        with pytest.raises(ToolError, match=msg):
            s.compute_volume(str(top), **kw)
    with pytest.raises(ToolError, match="lod95"):
        s.compare_surfaces(str(top), str(base), threshold="lod95")
    with pytest.raises(ToolError, match="no para la superficie antigua"):
        s.compare_surfaces(str(top), str(base), sigma_z_new_m=0.1)
    with pytest.raises(ToolError, match="a la vez"):
        s.compare_surfaces(str(top), str(base), sigma_z_new_m=0.1, accuracy_json_new=str(j), sigma_z_old_m=0.1)


def test_warnings(tmp_path):
    top = raster(tmp_path / "sup.tif", flat(102.0))
    other = raster(tmp_path / "otro.tif", flat(50.0))
    w = s.compute_volume(str(top), base_elevation=100.0,
                         accuracy_json=str(acc_json(tmp_path / "a.json", other, 1.0, 5.0, 20)))["incertidumbre"]["avisos"]
    assert any("es de otro MDT" in x for x in w)
    w = s.compute_volume(str(top), base_elevation=100.0,
                         accuracy_json=str(acc_json(tmp_path / "b.json", top, 1.0, 5.0, 20, verdict="RECHAZADO")))
    assert any("RECHAZADO" in x for x in w["incertidumbre"]["avisos"])
    z = flat(102.0)
    z[30:40, 40:50] = -9999.0                                   # hueco interior: 1,25 % sin dato
    holed = raster(tmp_path / "hueco.tif", z)
    r = s.compute_volume(str(holed), base_elevation=100.0, allow_partial=True, sigma_z_m=0.1)
    assert any("PARCIAL" in x and "incertidumbre" in x for x in r["incertidumbre"]["avisos"])
    assert rel(r["incertidumbre"]["neto"]["u_m3"], (A - 100 * RES * RES) * 0.1) <= 1e-9
    r = s.compute_volume(str(holed), base_elevation=100.0, fill_nodata=True, sigma_z_m=0.1)
    assert any("optimista" in x for x in r["incertidumbre"]["avisos"])
