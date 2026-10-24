"""H41(b): el perfil se elige después de marcar el ruido."""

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
from pyproj import CRS  # noqa: E402

from topo_mcp import pdal_engine as eng, profiles, server as s  # noqa: E402
from make_sample import X0, Y0, make  # noqa: E402


def _flat(path: Path, noise_frac: float = 0.0, seed: int = 0, size: float = 150.0, density: float = 4.0) -> Path:
    """Llano con suelo, arbustos y algo de dosel; noise_frac: fracción de ruido alto SIN clasificar, 20-200 m por
    encima del suelo (T3)."""
    rng = np.random.default_rng(seed)
    n = int(size * size * density)
    x, y = X0 + rng.uniform(0, size, n), Y0 + rng.uniform(0, size, n)
    z = 300 + 0.01 * (x - X0) + rng.normal(0, 0.03, n)
    m = int(0.1 * n)                                      # vegetación baja
    vx, vy = X0 + rng.uniform(0, size, m), Y0 + rng.uniform(0, size, m)
    vz = 300 + 0.01 * (vx - X0) + rng.uniform(0.3, 6, m)
    x, y, z = np.r_[x, vx], np.r_[y, vy], np.r_[z, vz]
    k = int(noise_frac / (1 - noise_frac) * len(x)) if noise_frac else 0
    if k:
        nx, ny = X0 + rng.uniform(0, size, k), Y0 + rng.uniform(0, size, k)
        x, y, z = np.r_[x, nx], np.r_[y, ny], np.r_[z, 300 + 0.01 * (nx - X0) + rng.uniform(20, 200, k)]
    h = laspy.LasHeader(point_format=6, version="1.4")
    h.offsets, h.scales = [X0, Y0, 0], [0.001, 0.001, 0.001]
    h.add_crs(CRS.from_epsg(9377))
    las = laspy.LasData(h)
    las.x, las.y, las.z = x, y, z
    las.classification = np.ones(len(x), np.uint8)
    las.return_number = np.ones(len(x), np.uint8)
    las.number_of_returns = np.ones(len(x), np.uint8)
    las.gps_time = np.arange(len(x)) * 1e-4           # evidencia de LiDAR (H36): no es fotogrametría
    path.parent.mkdir(parents=True, exist_ok=True)
    las.write(path)
    return path


def test_t3_massive_high_noise_keeps_profile(tmp_path):
    """T3: con ≥ 50 % de ruido alto sin clasificar (20-200 m), el perfil automático es el mismo que sin ruido."""
    clean = profiles.suggest(_flat(tmp_path / "limpio.laz"))
    noisy = profiles.suggest(_flat(tmp_path / "ruido.laz", noise_frac=0.55))
    assert clean["profile"] == "llano"
    assert noisy["profile"] == clean["profile"], noisy["reasons"]
    assert "warnings" not in noisy


def test_t6_profile_from_clean_array_equals_profile_from_cleaned_sample(tmp_path):
    """T6: el perfil con el array del flujo ya limpio (b1) es el mismo que limpiando la muestra (b2)."""
    src = make(tmp_path / "t.laz", seed=6)
    arr = eng.read_cloud(src)
    s._noise_statistical(arr, 8, 2.5, True, False)
    b1, b2 = profiles.suggest(src, arr=arr), profiles.suggest(src)
    assert b1["profile"] == b2["profile"]
    assert abs(b1["metrics"]["slope_p50_pct"] - b2["metrics"]["slope_p50_pct"]) < 1.0
    assert b1["metrics"]["noise_pct"] > 0 and b2["metrics"]["noise_pct"] > 0


def test_flow_chooses_profile_after_noise(tmp_path):
    """b1: process_terrain informa las métricas medidas tras limpiar (con ruido marcado en la muestra)."""
    src = make(tmp_path / "t.laz", seed=7)
    r = json.loads(s.process_terrain(str(src), resolution=1.0, contour_interval=2.0)[1])
    assert r["terrain"]["metrics"]["noise_pct"] > 0
    assert r["terrain"]["profile"] == profiles.suggest(src)["profile"]


def test_b3_plausibility_warning():
    """b3: aviso si un perfil de pendiente extrema llega con poco relieve; no cambia la elección."""
    m = {"slope_p50_pct": 88.5, "relief_m": 3.0, "extent_min_m": 150.0}
    assert "H41" in profiles.plausibility_warning("alta_montana", m)
    assert profiles.plausibility_warning("alta_montana", {**m, "relief_m": 80.0}) is None
    assert profiles.plausibility_warning("llano", m) is None
