"""Las optimizaciones de rendimiento no cambian los resultados: E/S lazrs, ruido paralelo, lotes."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pdal
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from topo_mcp import batch, lasio, noise, pdal_engine as eng  # noqa: E402
from topo_mcp import server as s  # noqa: E402
from make_sample import make  # noqa: E402


@pytest.fixture(scope="module")
def cloud(tmp_path_factory):
    return make(tmp_path_factory.mktemp("perf") / "perf.laz", seed=7)


def _pdal_read(p):
    q = pdal.Pipeline(json.dumps([{"type": "readers.las", "filename": str(p)}]))
    q.execute()
    return q.arrays[0]


@pytest.mark.skipif(not lasio.available(), reason="lazrs no disponible")
def test_lazrs_read_write_identical(cloud, tmp_path):
    a_pd, a_lz = _pdal_read(cloud), lasio.read(cloud)
    for n in a_pd.dtype.names:
        assert np.allclose(a_pd[n].astype(float), a_lz[n].astype(float), atol=1e-6), n
    out = tmp_path / "rt.laz"
    eng.write_array(a_pd, out, like=cloud)
    b = _pdal_read(out)
    for n in a_pd.dtype.names:
        assert np.allclose(a_pd[n].astype(float), b[n].astype(float), atol=1e-6), n
    assert eng.describe_crs(eng.srs_of_cloud(out))["epsg"] == 9377


def test_parallel_noise_matches_pdal(cloud):
    a = _pdal_read(cloud)
    q = pdal.Pipeline(json.dumps([{"type": "filters.outlier", "method": "statistical", "mean_k": 8,
                                   "multiplier": 2.5}]), arrays=[a.copy()])
    q.execute()
    b = q.arrays[0]
    o1 = np.lexsort((a["Y"], a["X"], a["Z"])); o2 = np.lexsort((b["Y"], b["X"], b["Z"]))
    ref = (b["Classification"] == 7)[o2]
    c = a.copy()
    info = noise.statistical(c, 8, 2.5)
    ours = np.isin(c["Classification"], (7, 18))[o1]
    assert ours.sum() == ref.sum() and (ours == ref).all()
    assert info["high"] > 0 and info["low"] > 0       # la nube sintética tiene ruido arriba y abajo


def test_noise_high_low_semantics(cloud):
    r = s.clean_noise(str(cloud))
    assert any(k.startswith("18 ") for k in r["classes"]) and any(k.startswith("7 ") for k in r["classes"])
    a = _pdal_read(r["output"])
    # el ruido alto queda por encima del bajo
    assert np.median(a["Z"][a["Classification"] == 18]) > np.median(a["Z"][a["Classification"] == 7])


def test_plan_workers_respects_ram(monkeypatch):
    monkeypatch.setattr(batch, "free_ram_bytes", lambda: 8 * 1024 ** 3)
    p = batch.plan_workers([30_000_000] * 8)            # ~7,8 GB por proceso
    assert p["workers"] == 1 and p["limited_by_ram"]
    monkeypatch.setattr(batch, "free_ram_bytes", lambda: 64 * 1024 ** 3)
    p = batch.plan_workers([1_000_000] * 3)
    assert 1 <= p["workers"] <= 3 and p["threads_per_worker"] >= 1


def test_process_batch_parallel(tmp_path):
    files = [make(tmp_path / f"t{i}.laz", seed=10 + i) for i in range(2)]
    r = s.process_batch([str(f) for f in files], workers=2, resolution=2.0, contour_interval=2.0)
    assert r["ok"] == 2 and not r["failed"], r
    for x in r["results"]:
        assert Path(x["products"]["dtm"]).exists()


def test_memory_guard_before_reading(tmp_path, monkeypatch):
    """La herramienta estima la RAM con la cabecera ANTES de leer y se niega con un mensaje útil
    (cifras y tesela sugerida); allow_large=True la salta."""
    import time
    from topo_mcp.workspace import ToolError
    cloud = make(tmp_path / "grande.laz", seed=21)
    monkeypatch.setattr(batch, "free_ram_bytes", lambda: 1024 ** 3 + 5_000_000)   # ~5 MB útiles
    t = time.perf_counter()
    for call in (lambda: s.classify_ground(str(cloud)), lambda: s.clean_noise(str(cloud)),
                 lambda: s.create_surface(str(cloud), kind="dsm", resolution=1.0)):
        # H37: el consejo es la tesela que process_terrain aplicará (múltiplo de la red canónica), no un lado libre
        with pytest.raises(ToolError, match=r"GB de RAM.*disponibles.*red canónica es de 500 m.*teselas de 500 m.*allow_large"):
            call()
    assert time.perf_counter() - t < 5
    r = s.classify_ground(str(cloud), allow_large=True)      # el usuario asume el riesgo
    assert r["classes"]
    monkeypatch.setattr(batch, "free_ram_bytes", lambda: 64 * 1024 ** 3)
    assert batch.check_memory(1_000_000, 1e4, "x")["fits"]


@pytest.mark.parametrize("use_lasio", [True, False])
def test_classify_ground_keeps_coordinates_exact(tmp_path, monkeypatch, use_lasio):
    """La nube clasificada conserva las coordenadas cuantizadas de la entrada. Antes, el escritor de
    PDAL con offset "auto" desplazaba todas las X -0,5 mm, y un punto en x = 299000,000 salía de la
    rejilla anclada (prueba de Lleida)."""
    import laspy
    cloud = make(tmp_path / "exacta.laz", seed=22)
    if not use_lasio:
        monkeypatch.setattr(lasio, "available", lambda: False)
    out = s.classify_ground(str(cloud))["output"]
    a, b = laspy.read(str(cloud)), laspy.read(out)
    oa, ob = np.lexsort((a.Y, a.X)), np.lexsort((b.Y, b.X))
    for d in ("X", "Y", "Z"):
        xa = np.asarray(a[d], np.int64)[oa] * a.header.scales["XYZ".index(d)] + a.header.offsets["XYZ".index(d)]
        xb = np.asarray(b[d], np.int64)[ob] * b.header.scales["XYZ".index(d)] + b.header.offsets["XYZ".index(d)]
        assert np.allclose(xa, xb, atol=1e-6), (d, float(np.abs(xa - xb).max()))
