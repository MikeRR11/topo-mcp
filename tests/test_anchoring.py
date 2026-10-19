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
