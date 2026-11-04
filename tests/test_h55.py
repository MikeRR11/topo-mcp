"""H55: aviso W7, discrepancia del suelo propio con el suelo que traía la entrada (solo salida). Al reclasificar una nube
con ≥ 5 % de clase 2, las zonas con |MDT propio − TIN del suelo de entrada| > 1 m y área ≥ 100 m² van a la capa
discrepancia_suelo_entrada del GPKG de huecos y al aviso W7. No cambia clases ni MDT."""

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
import shapely  # noqa: E402
from osgeo import ogr  # noqa: E402
from pyproj import CRS  # noqa: E402

from topo_mcp import lasio, server as s  # noqa: E402
from make_sample import make  # noqa: E402

X0, Y0 = 4_880_000.0, 2_070_000.0


def _write(path: Path, x, y, z, c) -> Path:
    h = laspy.LasHeader(point_format=6, version="1.4")
    h.offsets = [X0, Y0, 0]
    h.scales = [0.001, 0.001, 0.001]
    h.add_crs(CRS.from_epsg(9377))
    las = laspy.LasData(h)
    las.x, las.y, las.z = x, y, z
    las.classification = np.asarray(c, np.uint8)
    las.gps_time = np.arange(len(x), dtype=np.float64) * 1e-5
    las.return_number = np.ones(len(x), np.uint8)
    las.number_of_returns = np.ones(len(x), np.uint8)
    las.intensity = np.full(len(x), 1000, np.uint16)
    path.parent.mkdir(parents=True, exist_ok=True)
    las.write(path)
    return path


def _building(tmp_path: Path, side: float) -> tuple[Path, shapely.Polygon]:
    """Suelo casi plano de 260 × 260 m (3 pts/m², clase 2) y un techo plano de side × side a 10 m (clase 6)."""
    rng = np.random.default_rng(2)
    L, n = 260.0, int(260 * 260 * 3)
    gx, gy = X0 + rng.uniform(0, L, n), Y0 + rng.uniform(0, L, n)
    a0 = L / 2 - side / 2
    foot = shapely.box(X0 + a0, Y0 + a0, X0 + a0 + side, Y0 + a0 + side)
    inb = (gx > X0 + a0) & (gx < X0 + a0 + side) & (gy > Y0 + a0) & (gy < Y0 + a0 + side)
    gx, gy = gx[~inb], gy[~inb]
    m = int(side * side * 3)
    rx, ry = X0 + rng.uniform(a0, a0 + side, m), Y0 + rng.uniform(a0, a0 + side, m)
    p = _write(tmp_path / f"edificio_{side:g}" / "e.laz", np.r_[gx, rx], np.r_[gy, ry],
               np.r_[1500 + 0.02 * (gx - X0), np.full(m, 1500 + 0.02 * L / 2 + 10.0)],
               np.r_[np.full(len(gx), 2), np.full(m, 6)])
    return p, foot


def _canopy(tmp_path: Path) -> tuple[Path, shapely.Polygon]:
    """Ladera del 30 % (3 pts/m² de suelo) con un dosel denso a +6 m (clase 5) en 80 × 80 m y suelo escaso debajo."""
    rng = np.random.default_rng(1)
    L, n = 240.0, int(240 * 240 * 3)
    gx, gy = X0 + rng.uniform(0, L, n), Y0 + rng.uniform(0, L, n)
    zone = shapely.box(X0 + 80, Y0 + 80, X0 + 160, Y0 + 160)
    inz = (gx > X0 + 80) & (gx < X0 + 160) & (gy > Y0 + 80) & (gy < Y0 + 160)
    keep = ~inz | (rng.uniform(0, 1, n) < 0.04 / 3)            # 0,04 pts/m² de suelo bajo el dosel
    gx, gy = gx[keep], gy[keep]
    m = int(80 * 80 * 6)
    vx, vy = X0 + rng.uniform(80, 160, m), Y0 + rng.uniform(80, 160, m)
    p = _write(tmp_path / "dosel" / "d.laz", np.r_[gx, vx], np.r_[gy, vy],
               np.r_[1500 + 0.3 * (gx - X0), 1500 + 0.3 * (vx - X0) + 6 + rng.uniform(-0.3, 0.3, m)],
               np.r_[np.full(len(gx), 2), np.full(len(vx), 5)])
    return p, zone


def _run(path, **kw):
    return json.loads(s.process_terrain(str(path), resolution=1.0, **kw)[1])


def _cover(result, poly) -> float:
    dtm = Path(result["products"]["dtm"])
    ds = ogr.Open(str(dtm.with_name(dtm.stem + "_huecos.gpkg")))
    ly = ds.GetLayerByName("discrepancia_suelo_entrada") if ds else None
    if ly is None:
        return 0.0
    g = shapely.union_all([shapely.from_wkb(bytes(f.GetGeometryRef().ExportToWkb())) for f in ly])
    return g.intersection(poly).area / poly.area


def test_building_wider_than_smrf_window_is_flagged(tmp_path):
    """(a') Techo de 100 × 100 m a 10 m, clase 6 en la entrada, perfil urbano (ventana de SMRF: RADIO 35 m, quita hasta
    ~70 m): el tejado queda como suelo y W7 cubre ≥ 90 % de la huella, con el propio más alto."""
    p, foot = _building(tmp_path, 100.0)
    r = _run(p, ground="reclassify", profile="urbano")
    ig = r["input_ground_check"]
    assert ig["active"] and ig["zones"] >= 1 and ig["higher_zones"] >= 1 and ig["dz_max_abs_m"] > 9
    assert _cover(r, foot) >= 0.9
    assert any(w.startswith("W7") for w in r["warnings"])


def test_building_narrower_than_window_needs_no_flag(tmp_path):
    """(a0) Con 50 × 50 m, SMRF quita el tejado y su huella queda sin cota (no hay error que avisar): 0 zonas."""
    p, foot = _building(tmp_path, 50.0)
    r = _run(p, ground="reclassify", profile="urbano")
    with rasterio.open(r["products"]["dtm"]) as ds:
        zc = next(ds.sample([(foot.centroid.x, foot.centroid.y)]))[0]
    assert zc == -9999.0 and r["input_ground_check"]["zones"] == 0


def test_canopy_on_slope_is_flagged_and_own_input_is_not(tmp_path):
    """(b) Dosel denso en ladera con el suelo escaso de la entrada 6 m por debajo: W7 cubre la zona. (c) Con la entrada
    igual a nuestra propia clasificación (la salida de (b)), 0 zonas."""
    p, zone = _canopy(tmp_path)
    r = _run(p, ground="reclassify")
    ig = r["input_ground_check"]
    assert ig["active"] and ig["zones"] >= 1 and 5 < ig["dz_max_abs_m"] < 7
    assert _cover(r, zone.buffer(-5)) >= 0.9
    r2 = _run(r["products"]["cloud_classified"], ground="reclassify")
    assert r2["input_ground_check"]["active"] and r2["input_ground_check"]["zones"] == 0


def test_activation_and_reasons(tmp_path):
    """(2) Solo al reclasificar una entrada con ≥ 5 % de clase 2; si no, el resultado dice por qué."""
    p, _ = _canopy(tmp_path)
    auto = _run(p)                                             # auto con suelo en la entrada: se usa el existente
    assert not auto["input_ground_check"]["active"] and "no se reclasifica" in auto["input_ground_check"]["reason"]
    raw = make(tmp_path / "sin_suelo" / "t.laz", seed=4)       # todo en clase 1
    r = _run(raw, ground="reclassify")
    assert not r["input_ground_check"]["active"] and "< 5 %" in r["input_ground_check"]["reason"]
    assert not list(Path(p).parent.joinpath("topo_out").glob("*_discrepancia_suelo.gpkg"))   # el flujo no la repite


def test_classify_ground_alone_reports_w7(tmp_path):
    """classify_ground sobre una nube clasificada: W7 con los TIN del suelo propio y del de entrada a 1 m."""
    p, zone = _canopy(tmp_path)
    g = s.classify_ground(str(p))
    ig = g["input_ground_check"]
    assert ig["active"] and ig["zones"] >= 1 and ig["resolution_m"] == 1.0
    assert any(w.startswith("W7") for w in g["warnings"])
    assert list(Path(p).parent.joinpath("topo_out").glob("*_discrepancia_suelo.gpkg"))


def test_w7_is_output_only(tmp_path, monkeypatch):
    """W7 no cambia nada: con W7 desactivado, la nube clasificada y el MDT son idénticos al bit."""
    p, _ = _canopy(tmp_path)
    a = _run(p, ground="reclassify")
    ca = lasio.read(Path(a["products"]["cloud_classified"]))
    with rasterio.open(a["products"]["dtm"]) as ds:
        za = ds.read(1)
    monkeypatch.setattr(s, "_w7_reason", lambda use_existing, pct: "desactivado en la prueba")
    b = _run(p, ground="reclassify")
    assert b["input_ground_check"] == {"active": False, "reason": "desactivado en la prueba"}
    cb = lasio.read(Path(b["products"]["cloud_classified"]))
    with rasterio.open(b["products"]["dtm"]) as ds:
        zb = ds.read(1)
    assert np.array_equal(za, zb)
    assert all(np.array_equal(ca[k], cb[k]) for k in ca.dtype.names)


def test_tiled_path_flags_and_is_output_only(tmp_path, monkeypatch):
    """En teselas (F3d), S_in sale de los puntos de entrada de cada tesela con la ventana de su núcleo: W7 cubre la zona,
    y con W7 desactivado la nube y el MDT teselados son idénticos al bit."""
    p, zone = _canopy(tmp_path)
    a = _run(p, ground="reclassify", tile_size_m=62.5, canonical_tile_m=62.5)
    assert a["tiling"]["tiles"] > 1
    ig = a["input_ground_check"]
    assert ig["active"] and ig["zones"] >= 1 and _cover(a, zone.buffer(-5)) >= 0.9
    ca = lasio.read(Path(a["products"]["cloud_classified"]))
    with rasterio.open(a["products"]["dtm"]) as ds:
        za = ds.read(1)
    monkeypatch.setattr(s, "_w7_reason", lambda use_existing, pct: "desactivado en la prueba")
    b = _run(p, ground="reclassify", tile_size_m=62.5, canonical_tile_m=62.5)
    cb = lasio.read(Path(b["products"]["cloud_classified"]))
    with rasterio.open(b["products"]["dtm"]) as ds:
        zb = ds.read(1)
    assert np.array_equal(za, zb) and all(np.array_equal(ca[k], cb[k]) for k in ca.dtype.names)
