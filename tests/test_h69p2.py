"""H69 paso 2: observabilidad independiente de la celda, convergencia, aviso por σ_MAD y guardia de memoria (criterio 6).
Generador de la DT (dt_h69p2_pre1.py): 50 × 50 m, zonas estables sin 5 m de borde, plano del 3 % y relieve suave de
longitud 5 m y desviación s, ruido iid σ en cada época, verdad (0,73, −0,38, 0,10)."""

from __future__ import annotations

import inspect
import json
import math
import re
import sys
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from scipy import ndimage

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from topo_mcp import batch, registration as reg, server as s  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402

X0, Y0, SIZE = 500000.0, 4500000.0, 50.0       # coordenadas genéricas en ETRS89 / UTM 30N
TR = (0.73, -0.38, 0.10)
ZONE = (f"POLYGON(({X0 + 5} {Y0 + 5},{X0 + SIZE - 5} {Y0 + 5},{X0 + SIZE - 5} {Y0 + SIZE - 5},{X0 + 5} {Y0 + SIZE - 5},"
        f"{X0 + 5} {Y0 + 5}))")


def surfaces(res: float, s_relief: float, sigma: float, seed: int = 11):
    """antigua y nueva en la rejilla (filas hacia el sur); nueva(x) = f(x − t) + Δz; ruido iid σ en cada época."""
    n = int(round(SIZE / res))
    rows, cols = np.mgrid[0:n, 0:n]
    X, Yn = (cols + 0.5) * res, SIZE - (rows + 0.5) * res
    rng = np.random.default_rng(seed)
    if s_relief > 0:
        b = ndimage.gaussian_filter(rng.normal(0, 1, (n, n)), 5 / res)
        b *= s_relief / b.std()
        relief = lambda x, y: ndimage.map_coordinates(b, [(SIZE - y) / res - 0.5, x / res - 0.5], order=3,  # noqa: E731
                                                      mode="nearest")
    else:
        relief = lambda x, y: 0.0 * x  # noqa: E731
    f = lambda x, y: 100 + 0.03 * x - 0.01 * y + relief(x, y)  # noqa: E731
    old = f(X, Yn) + rng.normal(0, sigma, (n, n))
    new = f(X - TR[0], Yn - TR[1]) + TR[2] + rng.normal(0, sigma, (n, n))
    return new, old, rng


def write(tmp: Path, res: float, new: np.ndarray, old: np.ndarray) -> tuple[str, str]:
    tmp.mkdir(parents=True, exist_ok=True)
    out = []
    for name, z in (("nueva", new), ("antigua", old)):
        p = tmp / f"{name}.tif"
        with rasterio.open(p, "w", driver="GTiff", width=z.shape[1], height=z.shape[0], count=1, dtype="float64",
                           crs="EPSG:25830", transform=from_origin(X0, Y0 + SIZE, res, res), nodata=-9999.0) as d:
            d.write(z, 1)
        out.append(str(p))
    return out[0], out[1]


def case(tmp: Path, res: float, s_relief: float, sigma: float, change=None):
    new, old, rng = surfaces(res, s_relief, sigma)
    if change is not None:
        new = new + change(new.shape[0], rng)
    return write(tmp, res, new, old)


def patches(frac: float, dz: float):
    """Cambio extendido: +dz en una fracción de las celdas, en manchas (ruido suavizado y umbral por cuantil)."""
    def f(n, rng):
        m = ndimage.gaussian_filter(rng.normal(0, 1, (n, n)), n / 25)
        return np.where(m > np.quantile(m, 1 - frac), dz, 0.0)
    return f


def spikes(frac: float, dz: float):
    """Valores atípicos locales: +dz en celdas sueltas al azar."""
    def f(n, rng):
        return np.where(rng.random((n, n)) < frac, dz, 0.0)
    return f


def err_h(r) -> float:
    d = r["desplazamiento"]
    return math.hypot(d["dx_m"] - TR[0], d["dy_m"] - TR[1])


def lambda_3370640(a: np.ndarray, T, stable: np.ndarray) -> float:
    """observability() de 3370640 (σ = 1 celda), copiada tal cual: la referencia de la identidad del criterio 6(c)."""
    valid = np.isfinite(a)
    num = ndimage.gaussian_filter(np.where(valid, a, 0.0), 1.0)
    den = ndimage.gaussian_filter(valid.astype("float64"), 1.0)
    sm = np.where(valid, num / np.where(den > 0, den, 1.0), np.nan)
    gx, gy = reg.gradient(sm, T)
    m = stable & np.isfinite(gx) & np.isfinite(gy)
    if m.sum() < 3:
        return 0.0
    C = np.cov(np.c_[gx[m], gy[m]], rowvar=False, bias=True)
    return float(np.linalg.eigvalsh(C)[0])


def stable_mask(n: int, res: float) -> np.ndarray:
    m = np.zeros((n, n), bool)
    c = int(round(5 / res))
    m[c:-c, c:-c] = True
    return m


# ------------------------------------------------------------------------------------------------ 6(a)

@pytest.mark.parametrize("sigma", [0.015, 0.03])
def test_6a_noisy_plane_at_fine_cells_is_refused(tmp_path, sigma):
    n, o = case(tmp_path, 0.1, 0.0, sigma)
    # el defecto de 3370640: con σ_s = 1 celda, el ruido pasaba por relieve y el plano pasaba el control
    _, old, _ = surfaces(0.1, 0.0, sigma)
    T = from_origin(X0, Y0 + SIZE, 0.1, 0.1)
    assert lambda_3370640(old, T, stable_mask(old.shape[0], 0.1)) >= reg.LAMBDA_MIN
    # el error del control de λ, no el de no convergencia (que también habla de zonas que no fijan el horizontal)
    with pytest.raises(ToolError, match="no fijan el desplazamiento horizontal: λ_min = "):
        s.register_surfaces(n, o, ZONE)


# ------------------------------------------------------------------------------------------------ 6(b)

def test_6b_relief_at_fine_cells_converges_with_the_default_max_iter(tmp_path):
    n, o = case(tmp_path, 0.1, 0.20, 0.03)
    r = s.register_surfaces(n, o, ZONE)                       # max_iter por defecto
    assert r["observabilidad"]["lambda_min"] >= reg.LAMBDA_MIN
    assert r["observabilidad"]["suavizado_m"] == 0.5
    assert err_h(r) <= 0.01, err_h(r)
    assert r["iteraciones"] > 30                               # con ruido y celdas finas converge lento (hecho 1)


def test_default_max_iter_is_300():
    sig = inspect.signature(getattr(s.register_surfaces, "fn", s.register_surfaces))
    assert sig.parameters["max_iter"].default == 300


# ------------------------------------------------------------------------------------------------ 6(c)

@pytest.mark.parametrize("res", [0.5, 1.0])
def test_6c_lambda_bit_identical_at_coarse_cells(res):
    _, old, _ = surfaces(res, 0.20, 0.03)
    T = from_origin(X0, Y0 + SIZE, res, res)
    st = stable_mask(old.shape[0], res)
    assert reg.observability(old, T, st) == lambda_3370640(old, T, st)      # al bit
    assert reg.smoothing(T) == (1.0, 1.0)


def test_6c_smoothing_in_meters_at_fine_cells(tmp_path):
    assert reg.smoothing(from_origin(X0, Y0, 0.1, 0.1)) == pytest.approx((5.0, 5.0))
    assert reg.smoothing(from_origin(X0, Y0, 0.25, 0.25)) == pytest.approx((2.0, 2.0))
    _, old, _ = surfaces(0.1, 0.20, 0.03)
    T = from_origin(X0, Y0 + SIZE, 0.1, 0.1)
    st = stable_mask(old.shape[0], 0.1)
    assert reg.observability(old, T, st) != lambda_3370640(old, T, st)
    n, o = case(tmp_path, 1.0, 0.20, 0.0)
    # a 1 m, el relieve de 5 m de longitud no fija el horizontal (λ < 3e-4): «vertical», que también declara el suavizado
    assert s.register_surfaces(n, o, ZONE, model="vertical")["observabilidad"]["suavizado_m"] == 1.0


# ------------------------------------------------------------------------------------------------ 6(d)

def test_6d_gaussian_noise_with_declared_sigma_no_warning(tmp_path):
    n, o = case(tmp_path, 0.5, 0.20, 0.01)
    r = s.register_surfaces(n, o, ZONE, sigma_z_new_m=0.01, sigma_z_old_m=0.01)
    e = r["estabilidad"]
    assert e["sigma_esperado_m"] == pytest.approx(math.sqrt(2) * 0.01)
    assert e["razon"] < 1.0 and e["aviso"] is False
    assert not any("no parecen estables" in w for w in r["avisos"])


@pytest.mark.parametrize("model", ["traslacion", "vertical"])
def test_6d_extended_change_warns(tmp_path, model):
    """+15 cm en el 40 % de las celdas estables, en manchas: el aviso de 6·σ_MAD no lo ve (hecho 3), el de σ_MAD sí."""
    n, o = case(tmp_path, 0.5, 0.20, 0.01, change=patches(0.40, 0.15))
    r = s.register_surfaces(n, o, ZONE, model=model, sigma_z_new_m=0.01, sigma_z_old_m=0.01)
    e = r["estabilidad"]
    assert e["aviso"] is True and e["razon"] > reg.STABILITY_FACTOR
    assert any(reg.WARN_STABILITY in w for w in r["avisos"])
    assert r["residuo_estable"]["fraccion_mayor_6sigma"] <= reg.WARN_FRACTION     # el aviso de H69 no salta


def test_6d_local_outliers_do_not_trigger_the_sigma_mad_warning(tmp_path):
    """2 % de valores atípicos a +1 m: el RMS supera 2·σ_esperado y σ_MAD no (mata el mutante con el RMS)."""
    n, o = case(tmp_path, 0.5, 0.20, 0.01, change=spikes(0.02, 1.0))
    r = s.register_surfaces(n, o, ZONE, sigma_z_new_m=0.01, sigma_z_old_m=0.01)
    e = r["estabilidad"]
    assert r["residuo_estable"]["rms_m"] > reg.STABILITY_FACTOR * e["sigma_esperado_m"]
    assert e["aviso"] is False
    assert not any(reg.WARN_STABILITY in w for w in r["avisos"])


def test_6d_optimistic_sigma_warns_with_the_quadrature_sum(tmp_path):
    """Ruido real de 1 cm, σ declaradas de 0,35 cm: 2·√(σn² + σo²) = 0,99 cm < σ_MAD ≈ 1,15 cm < 2·(σn + σo) = 1,4 cm."""
    n, o = case(tmp_path, 0.5, 0.20, 0.01)
    r = s.register_surfaces(n, o, ZONE, sigma_z_new_m=0.0035, sigma_z_old_m=0.0035)
    e = r["estabilidad"]
    smad = r["residuo_estable"]["sigma_mad_m"]
    assert reg.STABILITY_FACTOR * math.sqrt(2) * 0.0035 < smad < reg.STABILITY_FACTOR * 2 * 0.0035
    assert e["sigma_esperado_m"] == pytest.approx(math.sqrt(2) * 0.0035)
    assert e["aviso"] is True


def test_6d_without_sigma_no_stability_check(tmp_path):
    n, o = case(tmp_path, 0.5, 0.20, 0.01, change=patches(0.40, 0.15))
    r = s.register_surfaces(n, o, ZONE)
    assert r["estabilidad"] == {"comprobacion": reg.NO_STABILITY, "sigma_mad_m": r["residuo_estable"]["sigma_mad_m"]}
    assert not any(reg.WARN_STABILITY in w for w in r["avisos"])


def test_6d_both_sigmas_or_none(tmp_path):
    n, o = case(tmp_path, 0.5, 0.20, 0.01)
    with pytest.raises(ToolError, match="no para la superficie antigua"):
        s.register_surfaces(n, o, ZONE, sigma_z_new_m=0.01)


def test_6d_accuracy_json_uses_the_random_sigma(tmp_path):
    """Con el JSON de check_accuracy se usa σ_r = desv_tipica (el sesgo de 5 cm no cuenta) y el JSON entra en los insumos."""
    n, o = case(tmp_path, 0.5, 0.20, 0.01)
    js = []
    for name, mdt in (("acc_n.json", n), ("acc_o.json", o)):
        p = tmp_path / name
        p.write_text(json.dumps({"mdt": mdt, "NVA": {"veredicto": "APROBADO", "usados": {
            "n": 20, "error_medio_cm": 5.0, "desv_tipica_cm": 1.0}}}), encoding="utf-8")
        js.append(str(p))
    r = s.register_surfaces(n, o, ZONE, accuracy_json_new=js[0], accuracy_json_old=js[1])
    e = r["estabilidad"]
    assert e["sigma_nueva_m"] == pytest.approx(0.01) and e["sigma_antigua_m"] == pytest.approx(0.01)
    assert e["fuentes"]["nueva"]["fuente"] == "accuracy_json_new" and e["aviso"] is False
    jobs = [json.loads(q) for q in (tmp_path / "topo_out" / "jobs.jsonl").read_text(encoding="utf-8").splitlines()]
    j = [q for q in jobs if q["tool"] == "register_surfaces"][-1]
    assert {Path(x).name for x in j["inputs"]} >= {"acc_n.json", "acc_o.json"}


def test_6d_zero_sigma_always_warns(tmp_path):
    n, o = case(tmp_path, 0.5, 0.20, 0.01)
    r = s.register_surfaces(n, o, ZONE, sigma_z_new_m=0.0, sigma_z_old_m=0.0)
    assert r["estabilidad"]["aviso"] is True and r["estabilidad"]["razon"] is None


def test_stability_threshold():
    sig = {"nueva": 0.03, "antigua": 0.04}
    assert reg.stability(0.12, sig)[1] is True                 # σ_esperado = 0,05; umbral 0,10
    assert reg.stability(0.10, sig)[1] is False                # estricto: σ_MAD > 2·σ_esperado
    assert reg.stability(0.13, {"nueva": 0.03, "antigua": 0.04})[0]["sigma_esperado_m"] == pytest.approx(0.05)
    assert reg.stability(0.12, None) == ({"comprobacion": reg.NO_STABILITY, "sigma_mad_m": 0.12}, False)


# ------------------------------------------------------------------------------------------------ 6(e)

def test_6e_memory_guard(tmp_path, monkeypatch):
    n, o = case(tmp_path, 0.5, 0.20, 0.0)
    cells = int(round(SIZE / 0.5)) ** 2
    need = reg.BYTES_PER_CELL_OLD * cells + reg.BYTES_PER_CELL_NEW * cells + batch.MEMORY_MARGIN_BYTES
    read = reg.read

    def no_read(*a, **k):
        raise AssertionError("la guardia tiene que actuar antes de leer")

    monkeypatch.setattr(batch, "free_ram_bytes", lambda: need - 1)
    monkeypatch.setattr(reg, "read", no_read)
    with pytest.raises(ToolError, match="No se ha leído nada") as ei:
        s.register_surfaces(n, o, ZONE)
    assert "0,5 m" in str(ei.value) and "allow_large" in str(ei.value)
    assert not list((tmp_path / "topo_out").glob("*_alineada*.tif")) if (tmp_path / "topo_out").exists() else True
    monkeypatch.setattr(reg, "read", read)
    r = s.register_surfaces(n, o, ZONE, allow_large=True)      # el usuario asume el riesgo
    assert r["iteraciones"] >= 1
    monkeypatch.setattr(batch, "free_ram_bytes", lambda: need)
    assert s.register_surfaces(n, o, ZONE)["iteraciones"] >= 1


# ------------------------------------------------------------------------------------------------ 6(f)

def test_6f_no_convergence_message_does_not_suggest_more_iterations(tmp_path):
    n, o = case(tmp_path, 0.5, 0.20, 0.0)
    with pytest.raises(ToolError, match="no converge en max_iter = 1") as ei:
        s.register_surfaces(n, o, ZONE, max_iter=1)
    msg = str(ei.value)
    assert not re.search(r"(sub|aument|increment|eleva|ampl)\w*\s+(el\s+)?max_iter", msg, re.I), msg
    assert "no fijan el desplazamiento horizontal o que dentro de ellas hay cambios" in msg
    assert "revisa las zonas estables" in msg and 'model="vertical"' in msg
