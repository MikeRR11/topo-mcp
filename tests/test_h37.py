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
    t, b = 62.5, eng.canonical_buffer(18.0, 62.5)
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
    assert np.abs(np.where(dz, za - zb, 0)).max() <= 0.05   # borde exterior (H38): cota de cordura, no de calidad


def test_f3d_failure_leaves_no_partial_products(tmp_path, monkeypatch):
    """Si F3d aborta, no queda ninguna nube ni MDT con nombre de producto final (ni temporales). Desde H41(a3) un
    fallo de la CLASIFICACIÓN de una tesela ya no aborta (test_h41); abortan los demás fallos de una tesela (aquí, en
    el MDT de la segunda) y que fallen todas las teselas."""
    src = make(tmp_path / "t.laz", seed=8)
    a = lasio.read(src); a["X"] += 400.0                                   # cruza la frontera de 500 m: 2 teselas
    f = tmp_path / "x.laz"; lasio.write_like(a, f, src)

    def no_partials():
        left = sorted(p.name for p in (tmp_path / "topo_out").iterdir()) if (tmp_path / "topo_out").exists() else []
        assert not [n for n in left if n.endswith((".laz", ".tif")) or n.endswith("_teselas_tmp")], left
    real, calls = s._tin_h31_arrays, []

    def flaky(*args, **kw):
        calls.append(1)
        if len(calls) == 2:
            raise ToolError("fallo simulado en la segunda tesela")
        return real(*args, **kw)
    monkeypatch.setattr(s, "_tin_h31_arrays", flaky)
    with pytest.raises(ToolError, match="simulado"):
        s.process_terrain(str(f), resolution=1.0, contour_interval=2.0, tile_size_m=500)
    no_partials()
    monkeypatch.setattr(s, "_tin_h31_arrays", real)

    def always(*args, **kw):
        raise ToolError("fallo simulado en todas")
    monkeypatch.setattr(s, "classify_ground", always)
    with pytest.raises(ToolError, match="No quedó suelo.*simulado"):
        s.process_terrain(str(f), resolution=1.0, contour_interval=2.0, tile_size_m=500)
    no_partials()


def test_canonical_choice_explicit_flow_header_and_near_threshold_warning():
    """(2a, 2c) Explícita > fijada por el flujo > cabecera; aviso a ±15 % de un umbral (100, 300, 750)."""
    assert eng.canonical_choice(125.0)["source"] == "explicita"
    with pytest.raises(ToolError):
        eng.canonical_choice(100.0)                                        # solo los niveles de CANONICAL
    with eng.canonical_lattice(250.0):
        c = eng.canonical_choice("auto", density=1450.0)
        assert c["tile_m"] == 250.0 and c["source"] == "fijada por el flujo"
    for d, t, warn in ((50, 500, False), (86, 500, True), (114, 250, True), (200, 250, False),
                       (260, 250, True), (700, 125, True), (860, 62.5, True), (870, 62.5, False), (1450, 62.5, False)):
        c = eng.canonical_choice("auto", density=d)
        assert c["tile_m"] == t and ("warning" in c) == warn, (d, c)
    assert "sensible al recorte" in eng.canonical_choice("auto", density=95)["warning"]


def test_canonical_recorded_in_result_jobs_and_dtm_tags(tmp_path):
    """(2b) La red usada se informa siempre: resultado, jobs.jsonl y etiquetas del MDT; parámetro explícito."""
    src = make(tmp_path / "t.laz", seed=9)
    g = s.classify_ground(str(src), canonical_tile_m=62.5)
    assert g["canonical"] == {"tile_m": 62.5, "source": "explicita"} and g["parameters"]["canonical_tile_m"] == 62.5
    with pytest.raises(ToolError):
        s.classify_ground(str(src), canonical_tile_m=300)
    r = json.loads(s.process_terrain(str(src), resolution=1.0, contour_interval=2.0)[1])
    assert r["canonical"]["tile_m"] == 500 and r["canonical"]["source"] == "densidad de cabecera"
    assert r["ground_parameters"]["canonical_tile_m"] == 500
    with rasterio.open(r["products"]["dtm"]) as ds:
        tags = ds.tags()
    assert tags["TOPO_MCP_CANONICAL_TILE_M"] == "500.0" and tags["TOPO_MCP_CANONICAL_SOURCE"] == "densidad de cabecera"
    jobs = [json.loads(x) for x in (tmp_path / "topo_out" / "jobs.jsonl").read_text(encoding="utf-8").splitlines()]
    pt = [x for x in jobs if x.get("tool") == "process_terrain"][-1]
    assert pt["result"]["canonical"]["tile_m"] == 500
    cg = [x for x in jobs if x.get("tool") == "classify_ground"][-1]
    assert cg["result"]["canonical"]["source"] == "fijada por el flujo"


def test_batch_uses_one_lattice_for_all_files(tmp_path):
    """(2a) process_batch con 'auto' elige UNA red para todo el lote (densidad conjunta)."""
    d = tmp_path / "lote"; d.mkdir()
    make(d / "a.laz", seed=10); make(d / "b.laz", seed=11)
    r = s.process_batch(str(d), workers=1, resolution=1.0, contour_interval=2.0)
    assert r["ok"] == 2 and r["canonical"]["source"] == "densidad de cabecera conjunta del lote"
    for x in r["results"]:
        with rasterio.open(x["products"]["dtm"]) as ds:
            assert ds.tags()["TOPO_MCP_CANONICAL_TILE_M"] == str(float(r["canonical"]["tile_m"]))
            assert ds.tags()["TOPO_MCP_CANONICAL_SOURCE"] == "explicita"
