"""H37: memoria acotada con nubes densas (DJI). Red canónica fina elegida por la densidad de cabecera,
kNN y lectura por bloques idénticos al bit, guardia coherente con el plan y productos de F3d atómicos."""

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
from scipy.spatial import cKDTree  # noqa: E402

from topo_mcp import batch, lasio, noise, pdal_engine as eng, server as s, tiling  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402
from make_sample import make  # noqa: E402


def _sorted(a):
    return a[np.lexsort((a["Y"], a["X"], a["GpsTime"]))]


def test_canonical_levels_from_header_density(tmp_path):
    """Umbrales fijos por densidad (no por RAM); hasta 100 pts/m² la red sigue siendo la de 500 m."""
    assert [eng.canonical_tile_m(d) for d in (None, 0, 5, 100, 100.1, 300, 301, 750, 751, 1450)] == \
        [500, 500, 500, 500, 250, 250, 125, 125, 62.5, 62.5]
    assert all(500 % t == 0 for _, t in eng.CANONICAL["levels"])          # divisores: las fronteras de 500 m siguen
    src = make(tmp_path / "t.laz", seed=3)                                 # ~5 pts/m²
    d = eng.header_density(src)
    assert 2 < d < 20 and eng.canonical_tile_m(d) == 500
    with eng.canonical_lattice(62.5):
        assert eng.current_canonical_tile() == 62.5
    assert eng.current_canonical_tile() is None


def test_lattice_side_rounds_down_and_guard_advice_is_coherent(monkeypatch):
    """El lado de F3d es el mayor múltiplo de la red que no supera el pedido (antes podía subir), y el consejo
    de la guardia es exactamente ese lado."""
    assert tiling.lattice_side(200, 125) == 125 and tiling.lattice_side(260, 125) == 250
    assert tiling.lattice_side(90, 125) == 125 and tiling.lattice_side(500, 62.5) == 500
    avail = 16 * 1024 ** 3
    pts, area = 101_455_248, 70_000.0                                      # C2: ~1450 pts/m²
    monkeypatch.setattr(batch, "free_ram_bytes", lambda: avail)
    with pytest.raises(ToolError) as e:
        batch.check_memory(pts, area, "c2.laz")
    msg = str(e.value)
    side = tiling.lattice_side(tiling.tile_side(pts, area, 50, avail), 62.5)
    assert "red canónica es de 62.5 m" in msg and f"teselas de {side:g} m" in msg and side % 62.5 == 0
    assert "tile_size_m=" not in msg                                       # ya no sugiere un lado que plan() no aplica


def test_knn_blocks_identical():
    rng = np.random.default_rng(1)
    xyz = rng.uniform(0, 50, (60_000, 3))
    tree = cKDTree(xyz, leafsize=32, balanced_tree=False, compact_nodes=False)
    d, _ = tree.query(xyz, k=9)
    old = noise.KNN_BLOCK
    try:
        noise.KNN_BLOCK = 7_777
        assert np.array_equal(noise.mean_knn(tree, xyz, 8, 1), d[:, 1:].mean(axis=1))
    finally:
        noise.KNN_BLOCK = old


def test_chunked_read_identical(tmp_path):
    src = make(tmp_path / "t.laz", seed=4)
    ref = lasio._to_array(laspy.read(str(src)))
    old = lasio.CHUNK
    try:
        lasio.CHUNK = 12_345
        a = lasio.read(src)
    finally:
        lasio.CHUNK = old
    assert a.dtype == ref.dtype and all(np.array_equal(a[n], ref[n]) for n in a.dtype.names)


def test_run_canonical_inplace_matches_copy(tmp_path):
    src = make(tmp_path / "t.laz", seed=5)
    a = lasio.read(src); a["Classification"] = 1
    st = {"type": "filters.smrf", "cell": 1.0, "slope": 0.15, "window": 18.0, "threshold": 0.5, "scalar": 1.25}
    ref = eng.run_canonical(st, a, 1.0, 18.0, None, tile_m=62.5)
    assert (a["Classification"] == 1).all()                               # sin inplace no toca la entrada
    b = a.copy()
    got = eng.run_canonical(st, b, 1.0, 18.0, None, tile_m=62.5, inplace=True)
    assert got is b and np.array_equal(got["Classification"], ref["Classification"])
    assert (ref["Classification"] == 2).any()


def test_fine_lattice_crop_invariance(tmp_path):
    """(c) Con la red fina (62,5 m), recortar 0,5 m al oeste no cambia ningún punto a más de 10 m (radio de
    contexto del refinado) de los núcleos canónicos cuyo buffer toca el recorte."""
    src = make(tmp_path / "t.laz", seed=6)
    a = lasio.read(src)
    cut = a["X"].min() + 0.5
    (tmp_path / "c").mkdir()
    crop = tmp_path / "c" / "t.laz"
    lasio.write_like(a[a["X"] >= cut], crop, src)
    with eng.canonical_lattice(62.5):
        full = _sorted(lasio.read(Path(s.classify_ground(str(src), profile="montana")["output"])))
        sub = _sorted(lasio.read(Path(s.classify_ground(str(crop), profile="montana")["output"])))
    t, b = 62.5, eng.canonical_buffer(18.0)
    keep = full["X"] >= cut
    assert np.array_equal(full["GpsTime"][keep], sub["GpsTime"])
    # teselas cuyo buffer contiene la franja quitada: núcleo i con i·t − b <= cut
    touched_max_x = max((i + 1) * t for i in range(int(np.floor(a["X"].min() / t)), int(np.floor(a["X"].max() / t)) + 1)
                        if i * t - b <= cut)
    far = full["X"][keep] > touched_max_x + 10.0
    assert far.sum() > 0.2 * keep.sum()                                    # la prueba compara una parte real de la nube
    d = full["Classification"][keep] != sub["Classification"]
    assert not (d & far).any(), int((d & far).sum())


def test_fine_lattice_tiled_equals_full(tmp_path):
    """F3d con la red fina: misma clase y mismo MDT que la nube entera, salvo en el borde EXTERIOR de la nube
    (H38, previo a H37 y también con la red de 500 m: el TIN de semillas del refinado depende del casco de los
    puntos de cada tesela; 1-3 puntos a ≤ 0,03 m del borde y ≤ 1 celda del MDT en las semillas probadas)."""
    (tmp_path / "a").mkdir(); (tmp_path / "b").mkdir()
    src0 = make(tmp_path / "t0.laz", seed=7)
    src = tmp_path / "a" / "t.laz"; src.write_bytes(src0.read_bytes())
    src_b = tmp_path / "b" / "t.laz"; src_b.write_bytes(src0.read_bytes())
    with eng.canonical_lattice(62.5):
        ra = json.loads(s.process_terrain(str(src), resolution=1.0, contour_interval=2.0)[1])
        rt = json.loads(s.process_terrain(str(src_b), resolution=1.0, contour_interval=2.0, tile_size_m=125)[1])
    assert rt["tiling"]["canonical_tile_m"] == 62.5 and rt["tiling"]["tile_side_m"] == 125 and rt["tiling"]["tiles"] >= 4
    A, B = laspy.read(ra["products"]["cloud_classified"]), laspy.read(rt["products"]["cloud_classified"])
    oa = np.lexsort((np.asarray(A.Y), np.asarray(A.X), np.asarray(A.gps_time)))
    ob = np.lexsort((np.asarray(B.Y), np.asarray(B.X), np.asarray(B.gps_time)))
    assert np.array_equal(np.asarray(A.X)[oa], np.asarray(B.X)[ob])
    ca, cb = np.asarray(A.classification)[oa], np.asarray(B.classification)[ob]
    X, Y = np.asarray(A.x)[oa], np.asarray(A.y)[oa]
    edge = np.minimum.reduce([X - X.min(), X.max() - X, Y - Y.min(), Y.max() - Y])
    d = ca != cb
    assert not (d & (edge > 1.0)).any(), int((d & (edge > 1.0)).sum())   # interior: idéntico
    assert d.sum() <= 1e-4 * len(ca)
    with rasterio.open(ra["products"]["dtm"]) as x, rasterio.open(rt["products"]["dtm"]) as y:
        za, zb = x.read(1), y.read(1)
    dz = za != zb
    assert not dz[2:-2, 2:-2].any(), int(dz[2:-2, 2:-2].sum())             # interior del MDT: idéntico
    assert np.abs(np.where(dz, za - zb, 0)).max() <= 0.01


def test_f3d_failure_leaves_no_partial_products(tmp_path, monkeypatch):
    """Si una tesela falla, no queda ninguna nube ni MDT con nombre de producto final (ni temporales)."""
    src = make(tmp_path / "t.laz", seed=8)
    a = lasio.read(src); a["X"] += 400.0                                   # cruza la frontera de 500 m: 2 teselas
    f = tmp_path / "x.laz"; lasio.write_like(a, f, src)
    real, calls = s.classify_ground, []

    def flaky(*args, **kw):
        calls.append(1)
        if len(calls) == 2:
            raise ToolError("fallo simulado en la segunda tesela")
        return real(*args, **kw)
    monkeypatch.setattr(s, "classify_ground", flaky)
    with pytest.raises(ToolError, match="simulado"):
        s.process_terrain(str(f), resolution=1.0, contour_interval=2.0, tile_size_m=500)
    left = sorted(p.name for p in (tmp_path / "topo_out").iterdir()) if (tmp_path / "topo_out").exists() else []
    assert not [n for n in left if n.endswith((".laz", ".tif")) or n.endswith("_teselas_tmp")], left
