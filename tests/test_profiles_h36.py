"""H36: fotogrametría solo si no hay ninguna evidencia de LiDAR (retornos múltiples, GpsTime, ángulo de escaneo o
intensidad propia). El LiDAR de terreno abierto, casi sin segundos retornos, ya no se toma por fotogrametría."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from topo_mcp import env  # noqa: E402

env.configure()
import laspy  # noqa: E402
from pyproj import CRS  # noqa: E402

from topo_mcp import profiles  # noqa: E402


def _cloud(path: Path, *, returns: bool, gps: bool, scan: bool, intensity: str, rgb: bool, seed: int = 0) -> Path:
    """Terreno ondulado suave de 100 × 100 m (formato 7). intensity: 'cero' | 'propia' | 'luminancia'."""
    rng = np.random.default_rng(seed)
    n = 200_000
    hdr = laspy.LasHeader(point_format=7, version="1.4")
    hdr.scales = np.array([0.001] * 3); hdr.offsets = np.array([4_880_000.0, 2_070_000.0, 0.0])
    hdr.add_crs(CRS.from_epsg(9377))
    las = laspy.LasData(hdr)
    x = 4_880_000 + rng.uniform(0, 100, n); y = 2_070_000 + rng.uniform(0, 100, n)
    las.x, las.y = x, y
    las.z = 1500 + 2 * np.sin((x - x.min()) / 20) + rng.normal(0, 0.02, n)
    nr = np.ones(n, np.uint8)
    if returns:
        nr[rng.uniform(size=n) < 0.01] = 2
    las.number_of_returns = nr; las.return_number = np.ones(n, np.uint8)
    las.gps_time = (3.8e8 + np.sort(rng.uniform(0, 30, n))) if gps else np.zeros(n)
    las.scan_angle = rng.integers(-3000, 3000, n).astype(np.int16) if scan else np.zeros(n, np.int16)
    r, g, b = (rng.integers(0, 65535, n).astype(np.uint16) for _ in range(3))
    if rgb:
        las.red, las.green, las.blue = r, g, b
    if intensity == "propia":
        las.intensity = rng.integers(100, 4000, n).astype(np.uint16)
    elif intensity == "luminancia":
        las.intensity = (0.299 * r + 0.587 * g + 0.114 * b).astype(np.uint16)
    las.write(str(path))
    return path


def test_photogrammetry_without_lidar_evidence(tmp_path):
    """Fotogrametría con RGB e intensidad = luminancia (algunos programas la rellenan así): sigue siendo
    fotogrametría. Y sin RGB ni nada: también."""
    for name, kw in (("sfm_rgb.laz", dict(intensity="luminancia", rgb=True)), ("sfm_nada.laz", dict(intensity="cero", rgb=False))):
        m = profiles.analyze(_cloud(tmp_path / name, returns=False, gps=False, scan=False, **kw))
        assert not m["lidar"] and not any(m["lidar_evidence"].values()), (name, m["lidar_evidence"])
        assert profiles.choose(m)[0] == "fotogrametria"


def test_open_terrain_lidar_is_not_photogrammetry(tmp_path):
    """LiDAR de un solo retorno en terreno abierto (0 % de multirretorno): cualquier otra evidencia basta."""
    for name, kw in (("gps.laz", dict(gps=True, scan=False, intensity="cero")),
                     ("scan.laz", dict(gps=False, scan=True, intensity="cero")),
                     ("intens.laz", dict(gps=False, scan=False, intensity="propia"))):
        m = profiles.analyze(_cloud(tmp_path / name, returns=False, rgb=True, **kw))
        assert m["lidar"] and m["multi_return_pct"] == 0.0, (name, m["lidar_evidence"])
        assert profiles.choose(m)[0] != "fotogrametria"
    m = profiles.analyze(_cloud(tmp_path / "ret.laz", returns=True, gps=False, scan=False, intensity="cero", rgb=False))
    assert m["lidar_evidence"]["varios_retornos"] and profiles.choose(m)[0] != "fotogrametria"
