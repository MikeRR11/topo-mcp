"""Control de huecos y refinamiento del MDT sobre datos sintéticos con lago, bosque denso y techo."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest
import rasterio

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from topo_mcp import server as s  # noqa: E402
from make_sample import FOREST, LAKE, ROOF, make  # noqa: E402


@pytest.fixture(scope="module")
def ground(tmp_path_factory):
    cloud = make(tmp_path_factory.mktemp("gaps") / "huecos.laz", seed=3, gaps=True)
    noise = s.clean_noise(str(cloud))
    g = s.classify_ground(noise["output"])
    return s.classify_above_ground(g["output"])["output"]


def _find(gaps, x, y, r):
    return [g for g in gaps if abs(g["center"][0] - x) < r and abs(g["center"][1] - y) < r]


def test_analyze_gaps(ground):
    res = s.analyze_gaps(ground, resolution=1.0)
    st = json.loads(res[1])
    gaps = st["largest_gaps"]
    lake = _find(gaps, LAKE[0], LAKE[1], 6)
    forest = _find(gaps, FOREST[0] + FOREST[2] / 2, FOREST[1] + FOREST[3] / 2, 6)
    roof = _find(gaps, ROOF[0] + ROOF[2] / 2, ROOF[1] + ROOF[3] / 2, 6)
    assert lake and lake[0]["cause"] == "sin_datos" and lake[0]["action"] == "enmascarado", lake
    assert forest and forest[0]["cause"] == "ocluido_vegetacion" and forest[0]["action"] == "enmascarado", forest
    assert roof and roof[0]["cause"] == "ocluido_edificacion" and roof[0]["action"] == "interpolado", roof
    assert 80 < st["measured_pct"] < 99
    assert Path(st["map"]).exists()


def test_dtm_gap_control(ground):
    dtm = s.create_surface(ground, kind="dtm", resolution=1.0)
    gc = dtm["gap_control"]
    assert gc["masked_cells"] > 900          # lago (~700 m²) + bosque (~625 m²)
    assert Path(gc["confidence_raster"]).exists() and Path(gc["gaps_vector"]).exists()
    with rasterio.open(dtm["output"]) as ds:
        z = ds.read(1)
        row, col = ds.index(LAKE[0], LAKE[1])
        assert z[row, col] == ds.nodata       # el lago queda sin dato, no inventado
        row, col = ds.index(ROOF[0] + 10, ROOF[1] + 7)
        assert z[row, col] != ds.nodata       # bajo el techo se interpola
    # Política alternativa: todo interpolado
    full = s.create_surface(ground, kind="dtm", resolution=1.0, void_policy="interpolate_all")
    assert full["gap_control"]["masked_cells"] < gc["masked_cells"]


def test_refine_dtm(ground, tmp_path):
    dtm = s.create_surface(ground, kind="dtm", resolution=1.0, void_policy="interpolate_all")["output"]
    # Inyecta picos y pozos artificiales
    with rasterio.open(dtm, "r+") as ds:
        z = ds.read(1)
        z[50, 50] += 2.0
        z[120, 80] -= 1.5
        ds.write(z, 1)
    rep = json.loads(s.refine_dtm(dtm, despike_threshold=0.3)[1])
    assert rep["despike"]["spikes_removed"] >= 1 and rep["despike"]["pits_removed"] >= 1
    with rasterio.open(rep["file"]) as ds:
        z2 = ds.read(1)
    assert abs(z2[50, 50] - np.median(z2[49:52, 49:52])) < 0.3

    sm = json.loads(s.refine_dtm(dtm, despike_threshold=0, smooth="gaussian", sigma=1.5, max_change=0.05)[1])
    assert sm["max_raise_m"] <= 0.0501 and sm["max_lower_m"] >= -0.0501
