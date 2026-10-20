"""H33: rejillas ancladas a una red fija. El resultado no depende del recorte de la nube."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from topo_mcp import env  # noqa: E402

env.configure()
from topo_mcp import ground, lasio, pdal_engine as eng, server as s  # noqa: E402
from make_sample import make  # noqa: E402


def _sorted(a):
    return a[np.lexsort((a["Y"], a["X"], a["GpsTime"]))]


def test_envelope_refine_is_crop_invariant(tmp_path):
    src = make(tmp_path / "t.laz", seed=5)
    g = s.classify_ground(s.clean_noise(str(src))["output"], refine_ground=False)
    a = _sorted(lasio.read(Path(g["output"])))
    def refine(x):
        x = x.copy(); ground.refine(x, 2.0, 0.15, 1.0); return x["Classification"]
    full = refine(a)
    X, Y = a["X"], a["Y"]
    for keep in (X > X.min() + 0.5, Y < Y.max() - 0.5, X < X.max() - 0.7, Y > Y.min() + 1.3):
        sub = a[keep]
        # distancia al borde más cercano de la nube recortada (el casco de las semillas cambia en todo el borde)
        dist = np.minimum.reduce([sub["X"] - sub["X"].min(), sub["X"].max() - sub["X"],
                                  sub["Y"] - sub["Y"].min(), sub["Y"].max() - sub["Y"]])
        d = full[keep] != refine(sub)
        assert not (d & (dist > 16)).any(), int((d & (dist > 16)).sum())


def test_anchored_filter_sentinels_never_ground_nor_written(tmp_path):
    src = make(tmp_path / "t.laz", seed=6)
    a = lasio.read(src)
    a["Classification"] = 1
    st = {"type": "filters.smrf", "cell": 1.0, "slope": 0.15, "window": 18.0, "threshold": 0.5, "scalar": 1.25}
    out = eng.run_anchored(st, a, 1.0)
    assert len(out) == len(a)
    assert np.array_equal(_sorted(out)["GpsTime"], _sorted(a)["GpsTime"])
    assert out["Z"].max() <= a["Z"].max()
    # Mismo resultado con la nube desplazada un múltiplo de la celda (rejilla anclada a la red)
    b = a.copy(); b["X"] += 37.0; b["Y"] -= 12.0
    ob = eng.run_anchored(st, b, 1.0)
    assert np.array_equal(_sorted(out)["Classification"], _sorted(ob)["Classification"])


def test_candidate_mask_matches_pdal_where():
    """La máscara de candidatos en Python debe contar lo mismo que el 'where' de SMRF en PDAL
    (si divergen, el ancla caería fuera de la red sin avisar)."""
    import json

    import pdal
    rng = np.random.default_rng(11)
    n = 5000
    a = np.zeros(n, dtype=[("X", "f8"), ("Y", "f8"), ("Z", "f8"), ("Classification", "u1"),
                           ("ReturnNumber", "u1"), ("NumberOfReturns", "u1")])
    a["X"], a["Y"], a["Z"] = rng.uniform(0, 100, n), rng.uniform(0, 100, n), rng.uniform(0, 10, n)
    a["Classification"] = rng.choice([1, 2, 7, 18, 5], n)
    a["NumberOfReturns"] = rng.choice([0, 1, 2, 3, 4], n)
    a["ReturnNumber"] = np.minimum(rng.integers(0, 5, n), np.maximum(a["NumberOfReturns"], 1))
    where = ("Classification != 7 && Classification != 18 && "
             "(NumberOfReturns <= 1 || ReturnNumber == NumberOfReturns)")
    p = pdal.Pipeline(json.dumps([{"type": "filters.expression", "expression": where}]), arrays=[a])
    p.execute()
    c = a["Classification"]
    cand = (c != 7) & (c != 18) & ((a["NumberOfReturns"] <= 1) | (a["ReturnNumber"] == a["NumberOfReturns"]))
    assert int(cand.sum()) == len(p.arrays[0])
    assert np.isclose(a["X"][cand].min(), p.arrays[0]["X"].min()) and np.isclose(a["Y"][cand].min(), p.arrays[0]["Y"].min())


def test_classify_ground_sentinels_not_written(tmp_path):
    """Centinelas (H33): la nube clasificada tiene los mismos puntos que la de entrada, ninguno por
    encima de la Z máxima de entrada, y el anclaje no deja suelo artificial."""
    src = make(tmp_path / "t.laz", seed=7)
    a = lasio.read(src)
    for prof in ("montana", "fotogrametria"):
        g = s.classify_ground(str(src), profile=prof)
        b = lasio.read(Path(g["output"]))
        assert len(b) == len(a) and b["Z"].max() <= a["Z"].max() + 1e-6
        assert np.array_equal(np.sort(b["GpsTime"]), np.sort(a["GpsTime"]))


def test_edens_auto_activates_only_on_dense_ground():
    """E-dens «auto»: se activa con > 50 pts/m² de suelo de SMRF y no en densidad PNOA."""
    def cloud(density, seed):
        rng = np.random.default_rng(seed)
        n = int(density * 40 * 40)
        a = np.zeros(n, dtype=[("X", "f8"), ("Y", "f8"), ("Z", "f8"), ("Classification", "u1"), ("GpsTime", "f8")])
        a["X"], a["Y"] = rng.uniform(0, 40, n), rng.uniform(0, 40, n)
        a["Z"] = 100 + rng.normal(0, 0.035, n)
        a["Classification"] = 2
        a["GpsTime"] = np.arange(n, dtype=float)
        return a
    saved = dict(ground.ENVELOPE_DEFAULTS)
    try:
        ground.ENVELOPE_DEFAULTS["seed_cap"] = "auto"
        sparse = ground.refine(cloud(15, 1), 2.0, 0.10, 1.0)
        dense = ground.refine(cloud(300, 2), 2.0, 0.10, 1.0)
    finally:
        ground.ENVELOPE_DEFAULTS.clear(); ground.ENVELOPE_DEFAULTS.update(saved)
    assert not sparse["seed_cap_auto"]["activated"] and "seed_cap" not in sparse
    assert dense["seed_cap_auto"]["activated"] and dense["seed_cap"] == 10
    assert ground.ENVELOPE_DEFAULTS["seed_cap"] is None   # desactivado por defecto


def test_canonical_buffer_core_partition_and_determinism(tmp_path):
    """(ii-b): B = máx(50 m, 2·window); cada punto en exactamente un núcleo canónico; determinismo."""
    assert eng.canonical_buffer(16.0) == 50.0 and eng.canonical_buffer(40.0) == 80.0
    rng = np.random.default_rng(2)
    x = rng.uniform(259700, 261300, 20000); y = rng.uniform(4510700, 4512300, 20000)
    x[:4] = [260000.0, 260500.0, 260499.999, 261000.0]
    ti, tj = eng.canonical_core_index(x, y)
    t = eng.CANONICAL["tile_m"]
    owners = sum(((ti == i) & (tj == j)).astype(int) for i in set(ti.tolist()) for j in set(tj.tolist()))
    assert (owners == 1).all()
    assert ((x >= ti * t) & (x < (ti + 1) * t)).all()
    src = make(tmp_path / "t.laz", seed=8)
    a = lasio.read(src); a["X"] += 400.0
    f = tmp_path / "c.laz"; lasio.write_like(a, f, src)
    r1 = lasio.read(Path(s.classify_ground(str(f))["output"]))
    r2 = lasio.read(Path(s.classify_ground(str(f))["output"]))
    assert np.array_equal(_sorted(r1)["Classification"], _sorted(r2)["Classification"])


def test_run_canonical_mixed_cloud_matches_reference():
    """(ii-b): con candidatos y no candidatos (clases 7 y 18, retornos intermedios), cada punto recibe la
    misma clase que en la ejecución de referencia anclada sobre la nube completa (emparejados por
    GpsTime, X, Y). La nube cabe en una tesela canónica con su buffer: misma imagen en ambas."""
    rng = np.random.default_rng(21)
    n = 30000
    a = np.zeros(n, dtype=[("X", "f8"), ("Y", "f8"), ("Z", "f8"), ("Classification", "u1"),
                           ("ReturnNumber", "u1"), ("NumberOfReturns", "u1"), ("GpsTime", "f8")])
    a["X"], a["Y"] = 260100 + rng.uniform(0, 200, n), 4510100 + rng.uniform(0, 200, n)
    a["Z"] = 500 + 0.1 * (a["X"] - 260100) + rng.normal(0, 0.05, n) + np.where(rng.uniform(size=n) < 0.3, rng.uniform(1, 15, n), 0)
    a["Classification"] = rng.choice([1, 1, 1, 7, 18], n)
    a["NumberOfReturns"] = rng.choice([1, 2, 3], n)
    a["ReturnNumber"] = np.minimum(rng.integers(1, 4, n), a["NumberOfReturns"])
    a["GpsTime"] = rng.permutation(n).astype(float)
    where = ("Classification != 7 && Classification != 18 && "
             "(NumberOfReturns <= 1 || ReturnNumber == NumberOfReturns)")
    st = {"type": "filters.smrf", "cell": 1.0, "slope": 0.15, "window": 18.0, "threshold": 0.5, "scalar": 1.25, "where": where}
    c = a["Classification"]
    cand = (c != 7) & (c != 18) & ((a["NumberOfReturns"] <= 1) | (a["ReturnNumber"] == a["NumberOfReturns"]))
    got = eng.run_canonical(st, a, 1.0, 18.0, cand)
    ref = eng.run_anchored(st, a, 1.0, cand)
    assert np.array_equal(_sorted(got)["Classification"], _sorted(ref)["Classification"])
    assert np.array_equal(got["Classification"][~cand], a["Classification"][~cand])   # no candidatos: intactos
    assert (got["Classification"][cand] == 2).any()


def test_anchored_sentinels_with_preclassified_cloud(tmp_path):
    """Nube que ya trae suelo (clase 2, p. ej. DJI con la clase de los autores): los centinelas no heredan
    la clase 2 y ELM/SMRF anclados funcionan."""
    src = make(tmp_path / "t.laz", seed=9)
    a = lasio.read(src)
    a["Classification"] = 2
    out = eng.run_anchored({"type": "filters.elm", "cell": 10.0}, a, 10.0)
    assert len(out) == len(a)
    st = {"type": "filters.smrf", "cell": 1.0, "slope": 0.15, "window": 18.0, "threshold": 0.5, "scalar": 1.25,
          "where": "Classification != 7 && Classification != 18"}
    assert len(eng.run_anchored(st, a, 1.0)) == len(a)


def test_smrf_tolerates_some_zero_return_numbers(tmp_path):
    """H35: unos pocos puntos con ReturnNumber/NumberOfReturns = 0 (USGS 3DEP) no deben tumbar SMRF; los
    datos escritos conservan sus valores."""
    src = make(tmp_path / "t.laz", seed=13)
    a = lasio.read(src)
    a["ReturnNumber"][:5] = 0; a["NumberOfReturns"][5:10] = 0
    f = tmp_path / "ceros.laz"; lasio.write_like(a, f, src)
    g = s.classify_ground(str(f))
    b = lasio.read(Path(g["output"]))
    assert len(b) == len(a) and int((b["ReturnNumber"] == 0).sum()) == 5 and int((b["NumberOfReturns"] == 0).sum()) == 5
