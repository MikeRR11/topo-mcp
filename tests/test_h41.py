"""H41(a): CSF robusto a retornos inválidos, paso a SMRF si CSF falla y teselas fallidas en F3d sin tumbar el resto."""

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

from topo_mcp import lasio, pdal_engine as eng, server as s  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402
from make_sample import make  # noqa: E402

CSF = {"type": "filters.csf", "resolution": 1.0, "rigidness": 1, "threshold": 0.3,
       "where": "Classification != 7 && Classification != 18 && (NumberOfReturns <= 1 || ReturnNumber == NumberOfReturns)"}


def _by_xyz(a):
    return a[np.lexsort((a["Z"], a["Y"], a["X"]))]


def _zero_returns(a, frac=0.3, seed=0):
    """Como la pasada 5074 de USGS en E: NumberOfReturns = 0 en una parte, ReturnNumber de 0 a 7."""
    rng = np.random.default_rng(seed)
    m = rng.random(len(a)) < frac
    a["NumberOfReturns"][m] = 0
    a["ReturnNumber"][m] = rng.integers(0, 8, int(m.sum()))
    return a


def test_t2_sanitized_copy_equals_direct_without_zero_returns(tmp_path):
    """T2: sin retornos 0, CSF sobre la copia mínima da la misma clase en cada punto que CSF sobre el array completo."""
    a = eng.read_cloud(make(tmp_path / "t.laz", seed=2))
    direct = _by_xyz(eng.run_on_array([CSF], a.copy()))
    ours = eng.run_sanitized(CSF, a.copy())
    assert len(ours) == len(a) and np.array_equal(ours["X"], a["X"])          # orden original
    assert np.array_equal(_by_xyz(ours)["Classification"], direct["Classification"])
    assert (ours["Classification"] == 2).sum() > 0.3 * len(a)


def test_t1_csf_mixed_zero_returns_does_not_abort(tmp_path):
    """T1: con NumberOfReturns = 0 mezclado, CSF de PDAL aborta; la copia saneada no, y la clase es la misma que con
    esos retornos a 1 (los datos de la nube no se modifican)."""
    a = eng.read_cloud(make(tmp_path / "t.laz", seed=3))
    z = _zero_returns(a.copy())
    with pytest.raises(ToolError, match="NumberOfReturns or ReturnNumber"):
        eng.run_on_array([CSF], z.copy())                                        # el fallo de E (H41)
    one = z.copy()
    for d in ("ReturnNumber", "NumberOfReturns"):
        one[d][one[d] == 0] = 1
    ours = eng.run_sanitized(CSF, z.copy())
    assert np.array_equal(ours["Classification"], eng.run_sanitized(CSF, one)["Classification"])
    assert np.array_equal(ours["NumberOfReturns"], z["NumberOfReturns"])      # sin tocar los datos
    src = make(tmp_path / "f.laz", seed=3)
    f = tmp_path / "zeros.laz"
    lasio.write_like(_zero_returns(lasio.read(src)), f, src)
    g = s.classify_ground(str(f), profile="alta_montana")
    assert g["parameters"]["method"] == "csf" and "fallback" not in g and g["classes"]


def test_csf_failure_falls_back_to_smrf_montana(tmp_path, monkeypatch):
    """H41(a2): si CSF aún falla, SMRF con los parámetros de «montana», aviso y ground_parameters.fallback."""
    src = make(tmp_path / "t.laz", seed=5)

    def boom(*a, **k):
        raise ToolError("PDAL falló: prueba")
    monkeypatch.setattr(eng, "run_sanitized", boom)
    g = s.classify_ground(str(src), profile="selva_densa")
    fb = g["parameters"]["fallback"]
    assert fb["de"] == "csf" and fb["a"] == "smrf/montana" and "prueba" in fb["motivo"]
    assert g["parameters"]["method"] == "smrf" and g["parameters"]["window"] == 16.0
    assert any("H41" in w for w in g["warnings"]) and "suelo_smrf" in g["output"]


def test_t5_failed_tile_does_not_abort_f3d(tmp_path, monkeypatch):
    """T5: en F3d una tesela que falla no tumba el lote: su núcleo queda sin cota (no interpolado), se registra en
    failed_tiles y en warnings, y tiene su capa en el GPKG de huecos; la nube sale completa."""
    src0 = make(tmp_path / "t0.laz", seed=4)
    a0 = lasio.read(src0); a0["X"] += 400.0           # cruza la frontera de 500 m: 2 teselas
    src = tmp_path / "t.laz"; lasio.write_like(a0, src, src0)
    real = s.classify_ground
    calls = []

    def flaky(path, **k):
        calls.append(path)
        if len(calls) == 1:
            raise ToolError("PDAL falló: tesela de prueba")
        return real(path, **k)
    monkeypatch.setattr(s, "classify_ground", flaky)
    r = json.loads(s.process_terrain(str(src), resolution=1.0, contour_interval=2.0, tile_size_m=500)[1])
    ft = r["tiling"]["failed_tiles"]
    assert len(ft) == 1 and "tesela de prueba" in ft[0]["error"]
    assert any("H41" in w and "tesela" in w for w in r["warnings"])
    assert len(laspy.read(r["products"]["cloud_classified"]).x) == len(a0)
    with rasterio.open(r["products"]["dtm"]) as ds:
        z, T, nod = ds.read(1), ds.transform, ds.nodata
    xs = T.c + (np.arange(z.shape[1]) + 0.5) * T.a
    left = xs < 4_880_500.0                           # núcleos de las dos teselas, a cada lado de la frontera
    empty = [bool((z[:, m] == nod).all()) for m in (left, ~left)]
    assert sum(empty) == 1                            # el núcleo de la fallida, sin cota y sin interpolar
    assert (z[:, ~left if empty[0] else left] != nod).mean() > 0.8
    gp = r["gap_control"]["gaps_vector"]
    ds = ogr.Open(gp)
    assert ds.GetLayerByName("tesela_fallida").GetFeatureCount() >= 1
