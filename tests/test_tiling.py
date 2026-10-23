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

from topo_mcp import batch, lasio, quality, server as s, tiling  # noqa: E402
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
    assert pts * batch.TILE_BYTES_PER_POINT_PEAK + batch.MEMORY_MARGIN_BYTES <= tiling.FILL_FRACTION * 16 * 1024 ** 3 + 1
    assert side >= tiling.MIN_TILE_M


def test_tiled_equals_full(tmp_path):
    """F3d (ii-b): con teselas alineadas a la red canónica de SMRF, el resultado es IDÉNTICO al de la
    nube entera: misma clase en todos los puntos y mismo MDT. La nube cruza una frontera canónica."""
    (tmp_path / "a").mkdir(); (tmp_path / "b").mkdir()
    src0 = make(tmp_path / "t0.laz", seed=4)
    a0 = lasio.read(src0); a0["X"] += 400.0           # 4880400-4880600: cruza la frontera de 500 m
    src = tmp_path / "a" / "t.laz"; lasio.write_like(a0, src, src0)
    src_b = tmp_path / "b" / "t.laz"; src_b.write_bytes(src.read_bytes())
    ra = json.loads(s.process_terrain(str(src), resolution=1.0, contour_interval=2.0)[1])
    rt = json.loads(s.process_terrain(str(src_b), resolution=1.0, contour_interval=2.0, tile_size_m=500,
                                      tile_buffer_m=30)[1])
    assert rt["tiling"]["tiles"] == 2 and rt["tiling"]["buffer_m"] >= 50
    assert not any(p.name.endswith("_teselas_tmp") for p in (tmp_path / "b" / "topo_out").iterdir())
    A, B = laspy.read(ra["products"]["cloud_classified"]), laspy.read(rt["products"]["cloud_classified"])
    oa = np.lexsort((np.asarray(A.Y), np.asarray(A.X), np.asarray(A.gps_time)))
    ob = np.lexsort((np.asarray(B.Y), np.asarray(B.X), np.asarray(B.gps_time)))
    for d in ("X", "Y", "Z"):   # mismos puntos, con los mismos enteros (sin recuantizar, H28)
        assert np.array_equal(np.asarray(getattr(A, d))[oa], np.asarray(getattr(B, d))[ob])
    assert B.header.scales.tolist() == A.header.scales.tolist() and B.header.offsets.tolist() == A.header.offsets.tolist()
    ca, cb = np.asarray(A.classification)[oa], np.asarray(B.classification)[ob]
    # Alcance aceptado (H38, DT 2026-10-22): idéntico salvo a ≤ 1 m del borde EXTERIOR de la nube (casco del TIN de
    # semillas del refinado). La versión anterior exigía igualdad total y pasaba por casualidad con este perfil.
    X, Y = np.asarray(A.x)[oa], np.asarray(A.y)[oa]
    edge = np.minimum.reduce([X - X.min(), X.max() - X, Y - Y.min(), Y.max() - Y])
    d = ca != cb
    assert not (d & (edge > 1.0)).any(), int((d & (edge > 1.0)).sum())
    assert d.sum() <= 1e-4 * len(ca)
    with rasterio.open(ra["products"]["dtm"]) as x, rasterio.open(rt["products"]["dtm"]) as y:
        assert x.transform == y.transform and x.crs == y.crs and y.crs is not None
        za, zb = x.read(1), y.read(1)
    dz = za != zb
    assert not dz[2:-2, 2:-2].any(), int(dz[2:-2, 2:-2].sum())           # interior del MDT: idéntico
    assert np.abs(np.where(dz, za - zb, 0)).max() <= 0.05


def test_tiled_equals_full_photogrammetry_path(tmp_path):
    """F3d por la ruta de fotogrametría (H36): nube sintética sin evidencia de LiDAR (intensidad a 0, un retorno, sin
    GpsTime ni ángulo). Mismo perfil en las dos y misma clase y MDT salvo ≤ 1 m del borde exterior (H38)."""
    (tmp_path / "a").mkdir(); (tmp_path / "b").mkdir()
    src0 = make(tmp_path / "t0.laz", seed=4)
    a0 = lasio.read(src0); a0["X"] += 400.0
    for k in ("Intensity", "GpsTime", "ScanAngleRank"):
        if k in a0.dtype.names:
            a0[k] = 0
    a0["NumberOfReturns"] = 1; a0["ReturnNumber"] = 1
    src = tmp_path / "a" / "t.laz"; lasio.write_like(a0, src, src0)
    src_b = tmp_path / "b" / "t.laz"; src_b.write_bytes(src.read_bytes())
    ra = json.loads(s.process_terrain(str(src), resolution=1.0, contour_interval=2.0)[1])
    rt = json.loads(s.process_terrain(str(src_b), resolution=1.0, contour_interval=2.0, tile_size_m=500)[1])
    assert ra["terrain"]["profile"] == "fotogrametria" == rt["terrain"]["profile"] and rt["tiling"]["tiles"] == 2
    A, B = laspy.read(ra["products"]["cloud_classified"]), laspy.read(rt["products"]["cloud_classified"])
    oa = np.lexsort((np.asarray(A.Y), np.asarray(A.X)))
    ob = np.lexsort((np.asarray(B.Y), np.asarray(B.X)))
    ca, cb = np.asarray(A.classification)[oa], np.asarray(B.classification)[ob]
    X, Y = np.asarray(A.x)[oa], np.asarray(A.y)[oa]
    edge = np.minimum.reduce([X - X.min(), X.max() - X, Y - Y.min(), Y.max() - Y])
    assert not ((ca != cb) & (edge > 1.0)).any()
    with rasterio.open(ra["products"]["dtm"]) as x, rasterio.open(rt["products"]["dtm"]) as y:
        dz = x.read(1) != y.read(1)
    assert not dz[2:-2, 2:-2].any()
