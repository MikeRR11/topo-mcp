"""F3d: teselado automático de process_terrain."""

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
import rasterio  # noqa: E402

from topo_mcp import batch, quality, server as s, tiling  # noqa: E402
from make_sample import make  # noqa: E402


def test_plan_covers_grid_and_core_is_partition():
    b = {"minx": 1000.3, "miny": 2000.1, "maxx": 1730.9, "maxy": 2412.4}
    T, w, h = quality.grid_from_bounds(b["minx"], b["miny"], b["maxx"], b["maxy"], 0.5)
    tiles = tiling.plan(b, 0.5, 200, 50, T, w, h)
    cover = np.zeros((h, w), int)
    for t in tiles:
        cover[t.row0:t.row0 + t.nrows, t.col0:t.col0 + t.ncols] += 1
    assert (cover == 1).all()                      # cada celda del MDT, en una sola tesela
    rng = np.random.default_rng(0)
    a = np.zeros(50_000, dtype=[("X", "f8"), ("Y", "f8")])
    a["X"] = rng.uniform(b["minx"], b["maxx"], len(a)); a["Y"] = rng.uniform(b["miny"], b["maxy"], len(a))
    a["X"][:4] = [b["minx"], b["maxx"], b["minx"], b["maxx"]]; a["Y"][:4] = [b["miny"], b["miny"], b["maxy"], b["maxy"]]
    owners = sum(tiling.core_mask(a, t, tiles).astype(int) for t in tiles)
    assert (owners == 1).all()                     # cada punto, en el núcleo de una sola tesela


def test_tile_side_respects_memory_budget():
    side = tiling.tile_side(points=200_000_000, area_m2=1e6, buffer_m=50, avail_bytes=16 * 1024 ** 3)
    pts = 200 * (side + 100) ** 2
    assert pts * batch.BYTES_PER_POINT_PEAK + batch.MEMORY_MARGIN_BYTES <= tiling.FILL_FRACTION * 16 * 1024 ** 3 + 1
    assert side >= tiling.MIN_TILE_M


def test_tiled_equals_full(tmp_path):
    (tmp_path / "a").mkdir(); (tmp_path / "b").mkdir()
    src = make(tmp_path / "a" / "t.laz", seed=4)
    src_b = tmp_path / "b" / "t.laz"; src_b.write_bytes(src.read_bytes())
    ra = json.loads(s.process_terrain(str(src), resolution=1.0, contour_interval=2.0)[1])
    rt = json.loads(s.process_terrain(str(src_b), resolution=1.0, contour_interval=2.0, tile_size_m=100,
                                      tile_buffer_m=30)[1])
    assert rt["tiling"]["tiles"] == 4
    assert not any(p.name.endswith("_teselas_tmp") for p in (tmp_path / "b" / "topo_out").iterdir())
    A, B = laspy.read(ra["products"]["cloud_classified"]), laspy.read(rt["products"]["cloud_classified"])
    oa = np.lexsort((np.asarray(A.Y), np.asarray(A.X), np.asarray(A.gps_time)))
    ob = np.lexsort((np.asarray(B.Y), np.asarray(B.X), np.asarray(B.gps_time)))
    for d in ("X", "Y", "Z"):   # mismos puntos, con los mismos enteros (sin recuantizar, H28)
        assert np.array_equal(np.asarray(getattr(A, d))[oa], np.asarray(getattr(B, d))[ob])
    assert B.header.scales.tolist() == A.header.scales.tolist() and B.header.offsets.tolist() == A.header.offsets.tolist()
    disc = (np.asarray(A.classification)[oa] != np.asarray(B.classification)[ob]).mean()
    assert disc < 0.005, disc
    with rasterio.open(ra["products"]["dtm"]) as x, rasterio.open(rt["products"]["dtm"]) as y:
        assert x.transform == y.transform and x.crs == y.crs and y.crs is not None
        za, zb = x.read(1), y.read(1)
    assert ((za == -9999) == (zb == -9999)).mean() > 0.999
    ok = (za != -9999) & (zb != -9999)
    assert (np.abs(za[ok] - zb[ok]) > 0.01).mean() < 0.01
