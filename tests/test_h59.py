"""H59 paso 1: líneas de quiebre del usuario impuestas en el MDT TIN (criterios_H59_lineas_quiebre.md).

- Exactitud analítica (2): valle en V oblicuo, cresta Λ, talud con cresta y pie, y tronco de pirámide de 20 caras
  (dos anillos de 20 tramos y 20 aristas laterales); con las líneas, ≤ 1 mm en todas las celdas; sin ellas, ≥ 10 cm.
- La línea es arista del TIN (3): cada tramo densificado está en la malla de filters.delaunay (modo diagnóstico).
- Salvaguarda del datum (5), validación de la entrada (6), confianza (8), resultado y registro (10).
- Por teselas igual que entero (7), con el alcance de F3d (interior idéntico).
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

from topo_mcp import env  # noqa: E402

env.configure()
import laspy  # noqa: E402
import numpy as np
import pytest
import rasterio
from osgeo import ogr, osr
from pyproj import CRS

from topo_mcp import breaklines as blm
from topo_mcp import server as s
from topo_mcp.workspace import ToolError

X0, Y0, W = 4880000.0, 2070000.0, 60.0


# ------------------------------------------------------------------------------------------------ utilidades

def write_ground(path: Path, f) -> Path:
    """Suelo (clase 2) cada 1 m sobre [0, W]², con la Z exacta de f en las coordenadas ya cuantizadas."""
    g = np.arange(0, W + 0.5, 1.0)
    xx, yy = np.meshgrid(X0 + g, Y0 + g)
    x, y = np.round(xx.ravel(), 3), np.round(yy.ravel(), 3)
    z = f(x, y)
    h = laspy.LasHeader(point_format=6, version="1.4")
    h.offsets = [X0, Y0, 0]
    h.scales = [0.001, 0.001, 0.0001]
    h.add_crs(CRS.from_epsg(9377))
    las = laspy.LasData(h)
    las.x, las.y, las.z = x, y, z
    las.classification = np.full(len(x), 2, np.uint8)
    las.return_number = np.ones(len(x), np.uint8)
    las.number_of_returns = np.ones(len(x), np.uint8)
    las.gps_time = np.arange(len(x), dtype=np.float64)
    path.parent.mkdir(parents=True, exist_ok=True)
    las.write(path)
    return path


def write_lines(path: Path, lines: list, epsg: int | None = 9377, driver: str = "GPKG", flat: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    ds = ogr.GetDriverByName(driver).CreateDataSource(str(path))
    sr = None
    if epsg:
        sr = osr.SpatialReference()
        sr.ImportFromEPSG(epsg)
    gt = ogr.wkbLineString if flat else ogr.wkbLineString25D
    lyr = ds.CreateLayer("quiebres", sr, gt)
    for pts in lines:
        f = ogr.Feature(lyr.GetLayerDefn())
        g = ogr.Geometry(gt)
        for p in pts:
            if flat:
                g.AddPoint_2D(float(p[0]), float(p[1]))
            else:
                g.AddPoint(float(p[0]), float(p[1]), float(p[2]))
        f.SetGeometry(g)
        lyr.CreateFeature(f)
    ds = None
    return path


def dtm_error(r: dict, f) -> tuple[float, int, np.ndarray]:
    with rasterio.open(r["output"]) as src:
        a = src.read(1)
        T = src.transform
        nod = src.nodata
    rr, cc = np.mgrid[0:a.shape[0], 0:a.shape[1]]
    cx, cy = T.c + (cc + 0.5) * T.a, T.f + (rr + 0.5) * T.e
    v = a != nod
    e = np.abs(a - f(cx, cy))[v]
    return float(e.max()), int(v.sum()), e


def run_case(tmp_path: Path, f, lines: list, **kw) -> tuple[dict, dict]:
    lf = write_lines(tmp_path / "lineas.gpkg", lines)
    r_sin = s.create_surface(str(write_ground(tmp_path / "sin" / "g.laz", f)), kind="dtm", resolution=0.5)
    r_con = s.create_surface(str(write_ground(tmp_path / "con" / "g.laz", f)), kind="dtm", resolution=0.5,
                             breaklines=str(lf), **kw)
    return r_sin, r_con


def oblique(deg: float, ox: float, oy: float):
    a = math.radians(deg)
    u = np.array([math.cos(a), math.sin(a)])
    n = np.array([-u[1], u[0]])
    o = np.array([X0 + ox, Y0 + oy])

    def dist(x, y):
        return (x - o[0]) * n[0] + (y - o[1]) * n[1]

    def across(off: float, z: float):
        """Segmento de la paralela a distancia off, de borde a borde del cuadrado."""
        c = o + off * n
        ts = []
        for k in range(2):
            for lim in (X0 if k == 0 else Y0, (X0 if k == 0 else Y0) + W):
                if abs(u[k]) > 1e-12:
                    t = (lim - c[k]) / u[k]
                    p = c + t * u
                    if X0 - 1e-9 <= p[0] <= X0 + W + 1e-9 and Y0 - 1e-9 <= p[1] <= Y0 + W + 1e-9:
                        ts.append(t)
        t0, t1 = min(ts), max(ts)
        return [(*(c + t0 * u), z), (*(c + t1 * u), z)]
    return dist, across


# ------------------------------------------------------------------------------------------------ criterio 2

def test_valley_v_oblique(tmp_path):
    dist, across = oblique(30, 10, 0)
    f = lambda x, y: 100 + 0.5 * np.abs(dist(x, y))  # noqa: E731
    r_sin, r_con = run_case(tmp_path, f, [across(0, 100.0)])
    assert dtm_error(r_sin, f)[0] >= 0.10
    e, n, _ = dtm_error(r_con, f)
    assert n == 120 * 120 and e <= 0.001, e
    assert r_con["breaklines"]["gabriel_violations"] == 0


def test_ridge_lambda(tmp_path):
    dist, across = oblique(63, 35, 0)
    f = lambda x, y: 120 - 0.6 * np.abs(dist(x, y))  # noqa: E731
    r_sin, r_con = run_case(tmp_path, f, [across(0, 120.0)])
    assert dtm_error(r_sin, f)[0] >= 0.10
    e, n, _ = dtm_error(r_con, f)
    assert n == 120 * 120 and e <= 0.001, e


def test_embankment_crest_and_toe(tmp_path):
    dist, across = oblique(20, 0, 20)

    def f(x, y):
        d = dist(x, y)
        return np.where(d < 0, 100.0, np.where(d > 8, 106.4, 100 + 0.8 * d))
    r_sin, r_con = run_case(tmp_path, f, [across(0, 100.0), across(8, 106.4)])
    assert dtm_error(r_sin, f)[0] >= 0.10
    e, n, _ = dtm_error(r_con, f)
    assert n == 120 * 120 and e <= 0.001, e
    assert r_con["breaklines"]["lines"] == 2


def frustum():
    """Tronco de pirámide regular de 20 caras (DT, criterio 2 enmendado): base a 0 fuera del 20-gono de radio 25, techo
    a 10 dentro del de radio 10, girado 7°. Todo es a trozos plano: z depende del «radio poligonal»
    ρ = máx_i n_i·(p − c). El lado más estrecho de cada cara lateral (2·R2·sin 9° = 3,13 m) supera 4·s + 2·c = 1,5 m."""
    c = np.array([X0 + 30.0, Y0 + 30.0])
    k = 20
    phi = np.arange(k) * 2 * np.pi / k + math.radians(7)          # girado 7°: ninguna arista alineada con la rejilla
    nrm = np.c_[np.cos(phi + np.pi / k), np.sin(phi + np.pi / k)]      # normales de las caras
    R1, R2, H = 25.0, 10.0, 10.0
    a1, a2 = R1 * math.cos(math.pi / k), R2 * math.cos(math.pi / k)

    def f(x, y):
        rho = np.max(((np.c_[np.ravel(x), np.ravel(y)] - c) @ nrm.T), axis=1).reshape(np.shape(x))
        return np.where(rho >= a1, 0.0, np.where(rho <= a2, H, H * (a1 - rho) / (a1 - a2)))
    ring = lambda R, z: [(*(c + R * np.array([math.cos(t), math.sin(t)])), z) for t in np.r_[phi, phi[:1]]]  # noqa: E731
    radial = [[(*(c + R2 * np.array([math.cos(t), math.sin(t)])), H), (*(c + R1 * np.array([math.cos(t), math.sin(t)])), 0.0)]
              for t in phi]
    return f, [ring(R1, 0.0), ring(R2, H)] + radial


def test_frustum_rings_and_edges(tmp_path):
    f, lines = frustum()
    r_sin, r_con = run_case(tmp_path, f, lines)
    assert dtm_error(r_sin, f)[0] >= 0.10
    e, n, _ = dtm_error(r_con, f)
    assert n == 120 * 120 and e <= 0.001, e
    b = r_con["breaklines"]
    assert b["lines"] == 22 and b["crossings"] == 40 and b["gabriel_violations"] == 0
    assert 2 * 10.0 * math.sin(math.pi / 20) >= 4 * b["spacing_m"] + 2 * b["clearance_m"]


# ------------------------------------------------------------------------------------------------ enmienda (b) y (c)

def _on_plane(pts):
    return [(x, y, _plane(x, y)) for x, y in pts]


def _gabriel_case(tmp_path, lines, f=None):
    f = f or _plane
    lf = write_lines(tmp_path / "l.gpkg", lines)
    r = s.create_surface(str(write_ground(tmp_path / "g" / "g.laz", f)), kind="dtm", resolution=0.5, breaklines=str(lf))
    return r, dtm_error(r, f)


def test_sharp_turn_20deg(tmp_path):
    """Polilínea con un giro agudo: 20° entre los dos tramos en el vértice, con longitudes distintas."""
    a = math.radians(20)
    v = np.array([X0 + 12.0, Y0 + 9.0])
    p1 = v + 37.3 * np.array([1.0, 0.0]) @ np.array([[math.cos(0.3), math.sin(0.3)], [-math.sin(0.3), math.cos(0.3)]])
    d1 = (p1 - v) / np.hypot(*(p1 - v))
    d2 = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]]) @ d1
    p2 = v + 29.11 * d2
    r, (e, n, _) = _gabriel_case(tmp_path, [_on_plane([p1, v, p2])])
    assert r["breaklines"]["gabriel_violations"] == 0, r["breaklines"]["gabriel_violation_xy"]
    assert e <= 0.001


def test_ditch_end_v_15deg(tmp_path):
    """Extremo de una cuneta en «V» de 15°: dos líneas que se tocan en su extremo (vértice compartido)."""
    a = math.radians(15)
    v = np.array([X0 + 8.0, Y0 + 30.0])
    l1 = [v, v + 41.7 * np.array([math.cos(a / 2), math.sin(a / 2)])]
    l2 = [v, v + 46.3 * np.array([math.cos(-a / 2), math.sin(-a / 2)])]
    r, (e, n, _) = _gabriel_case(tmp_path, [_on_plane(l1), _on_plane(l2)])
    b = r["breaklines"]
    assert b["crossings"] == 1 and b["gabriel_violations"] == 0, b["gabriel_violation_xy"]
    assert e <= 0.001


def test_crossing_35deg(tmp_path):
    """Dos líneas que se cruzan a 35°: con ΔZ = 0,5 cm se aceptan (vértice común, Z = media) y se informa; con 3 cm,
    error. La superficie analítica es el plano y la línea B va 5 mm por encima; el vértice común queda a la media
    (+2,5 mm), así que las dos líneas se apartan del plano cerca del cruce: ≤ 1 mm a más de 2 m de las dos."""
    a = math.radians(35)
    c = np.array([X0 + 30.0, Y0 + 28.0])
    A = [c - 25 * np.array([1.0, 0.0]), c + 22 * np.array([1.0, 0.0])]
    d = np.array([math.cos(a), math.sin(a)])
    B = [c - 19.3 * d, c + 24.9 * d]
    la = _on_plane(A)
    lb = [(x, y, z + 0.005) for x, y, z in _on_plane(B)]
    r, (e, n, err) = _gabriel_case(tmp_path, [la, lb])
    b = r["breaklines"]
    assert b["crossings"] == 1 and b["crossings_detail"][0]["dz_m"] == pytest.approx(0.005, abs=1e-6)
    assert b["gabriel_violations"] == 0, b["gabriel_violation_xy"]
    with rasterio.open(r["output"]) as ds:
        T = ds.transform
        a_ = ds.read(1)
    rr, cc = np.mgrid[0:a_.shape[0], 0:a_.shape[1]]
    cx, cy = T.c + (cc + 0.5) * T.a, T.f + (rr + 0.5) * T.e
    db = np.abs((cx - c[0]) * d[1] - (cy - c[1]) * d[0])           # distancia a la recta de B
    da = np.abs(cy - c[1])                                          # y a la de A
    far = ((db > 2) & (da > 2)).ravel()[(a_ != -9999).ravel()]
    assert err[far].max() <= 0.001 and err.max() <= 0.0055
    lb3 = [(x, y, z + 0.03) for x, y, z in _on_plane(B)]
    with pytest.raises(ToolError, match="se cruzan"):
        _gabriel_case(tmp_path / "mal", [la, lb3])


def _mesh_check(verts: list) -> dict:
    """Criterios 3 y 3′ sin pasar por create_surface: líneas en coordenadas reales sobre un suelo perturbado; Gabriel
    exacto y cada tramo como arista de la malla de filters.delaunay."""
    import pdal
    from topo_mcp import ground
    rng = np.random.default_rng(3)
    g = np.arange(-30, 30.01, 0.5)
    gx, gy = np.meshgrid(g, g)
    gx, gy = gx.ravel() + rng.uniform(-0.2, 0.2, gx.size), gy.ravel() + rng.uniform(-0.2, 0.2, gx.size)
    gr = np.zeros(gx.size, dtype=[("X", "f8"), ("Y", "f8"), ("Z", "f8"), ("GpsTime", "f8")])
    gr["X"], gr["Y"], gr["Z"], gr["GpsTime"] = X0 + gx, Y0 + gy, 10.0, np.arange(gx.size)
    tp = ground.tin_points(gr)
    lines = blm.Lines([np.asarray(v, float) for v in verts], [f"l{i}" for i in range(len(verts))])
    blm._split_crossings(lines)
    prep = blm.prepare(lines, (X0 - 30, Y0 - 30, X0 + 30, Y0 + 30), 0.25, 0.25)
    cor = blm.corridor(np.c_[tp["X"], tp["Y"]], prep, 0.25)
    tin = np.concatenate([tp[cor["keep"]], blm.line_points(prep)])
    pipe = pdal.Pipeline(json.dumps([{"type": "filters.delaunay"}]), arrays=[tin])
    pipe.execute()
    m = pipe.meshes[0]
    tri = np.c_[m["A"], m["B"], m["C"]].astype(np.int64)
    e = np.sort(np.concatenate([tri[:, [0, 1]], tri[:, [1, 2]], tri[:, [2, 0]]]), axis=1)
    edges = set(map(tuple, e.tolist()))
    want = np.sort(prep.segs + int(cor["keep"].sum()), axis=1)
    return {"gabriel": cor["gabriel_violations"], "missing": sum(tuple(x) not in edges for x in want.tolist()),
            "segs": len(want), "info": prep.info}


@pytest.mark.parametrize("theta", [5, 8, 12, 20, 35])
@pytest.mark.parametrize("lens", [(23.37, 21.9), (0.8, 25.0), (0.31, 12.2)])
@pytest.mark.parametrize("kind", ["polilinea", "dos_lineas"])
def test_concentric_shells_acute_angles(theta, lens, kind):
    """Enmienda (b′): con capas concéntricas, 0 violaciones de Gabriel y 0 tramos ausentes de la malla, también con un
    tramo corto en un vértice agudo (con (b) solo, fallaba hasta 20°)."""
    v = np.array([X0, Y0, 10.0])
    r0, a = math.radians(17), math.radians(theta)
    p1 = v + [lens[0] * math.cos(r0), lens[0] * math.sin(r0), 0]
    p2 = v + [lens[1] * math.cos(r0 + a), lens[1] * math.sin(r0 + a), 0]
    r = _mesh_check([[p1, v, p2]] if kind == "polilinea" else [[v, p1], [v, p2]])
    assert r["gabriel"] == 0 and r["missing"] == 0, r
    assert r["info"]["min_vertex_angle_deg"] == pytest.approx(theta, abs=1e-6)


def test_star_of_four_lines_12deg():
    v = np.array([X0, Y0, 10.0])
    star = [[v, v + [L * math.cos(math.radians(t_)), L * math.sin(math.radians(t_)), 0]]
            for t_, L in ((10.0, 9.1), (22.0, 0.8), (131.0, 14.7), (250.0, 6.2))]
    r = _mesh_check(star)
    assert r["gabriel"] == 0 and r["missing"] == 0 and r["info"]["crossings"] == 6, r


def _z_shape(t1: float, t2: float, mid: float, L1: float, L3: float, origin) -> list:
    """«Z»: tramo 1 hacia +x, giro dejando t1 entre tramos, tramo central, giro al otro lado dejando t2."""
    h1 = 0.0
    h2 = h1 + math.pi - math.radians(t1)
    h3 = h2 - (math.pi - math.radians(t2))
    p0 = np.asarray(origin, float)
    p1 = p0 + [L1 * math.cos(h1), L1 * math.sin(h1), 0]
    p2 = p1 + [mid * math.cos(h2), mid * math.sin(h2), 0]
    p3 = p2 + [L3 * math.cos(h3), L3 * math.sin(h3), 0]
    return [p0, p1, p2, p3]


def test_fixed_point_on_short_segment_between_acute_vertices():
    """Dos vértices agudos (10° y 12°) unidos por un tramo de 0,8 m: el punto fijo (los dos toman el menor h) deja
    0 violaciones; sin él, 3 (barrido de 375 «Z»: el punto fijo decide entre 0 y > 0 en 21)."""
    r = _mesh_check([_z_shape(10, 12, 0.8, 0.6, 7.0, (X0 - 5, Y0 - 2, 10.0))])
    assert r["gabriel"] == 0 and r["missing"] == 0, r
    assert r["info"]["short_segments_at_step_h"] >= 1


def test_folded_short_segments_are_an_error(plane_laz, tmp_path):
    """(e) Tramos cortos plegados en ángulo agudo (zigzag de 10 m, 0,31 m, 0,8 m, 0,45 m y 10 m a 15°): error con la
    ubicación, sin parámetro para saltarlo."""
    a = math.radians(15)
    pts = [np.array([X0 + 20.0, Y0 + 20.0])]
    head = 0.3
    for i, L in enumerate((10.0, 0.31, 0.8, 0.45, 10.0)):
        pts.append(pts[-1] + [L * math.cos(head), L * math.sin(head)])
        head += (math.pi - a) * (1 if i % 2 == 0 else -1)
    with pytest.raises(ToolError, match=r"plegados en ángulo agudo cerca de \("):
        _cs(plane_laz, write_lines(tmp_path / "zigzag.gpkg", [_on_plane(pts)]))


def test_angle_below_5deg_is_an_error(plane_laz, tmp_path):
    a = math.radians(4)
    v = np.array([X0 + 10.0, Y0 + 10.0])
    L = [v + 30 * np.array([1.0, 0.0]), v, v + 30 * np.array([math.cos(a), math.sin(a)])]
    with pytest.raises(ToolError, match=r"Ángulo de 4\.0°.*Ábrelo o separa"):
        _cs(plane_laz, write_lines(tmp_path / "agudo.gpkg", [_on_plane(L)]))


# ------------------------------------------------------------------------------------------------ criterio 3

def test_segments_are_tin_edges(tmp_path, monkeypatch):
    import pdal
    monkeypatch.setenv("TOPO_MCP_BREAKLINE_DIAG", "1")
    f, lines = frustum()
    _, r = run_case(tmp_path, f, lines)
    d = np.load(r["breaklines"]["diagnostic"])
    tin, segs, ng = d["tin"], d["segs"], int(d["n_ground"])
    arr = np.zeros(len(tin), dtype=[("X", "f8"), ("Y", "f8"), ("Z", "f8")])
    arr["X"], arr["Y"], arr["Z"] = tin.T
    pipe = pdal.Pipeline(json.dumps([{"type": "filters.delaunay"}]), arrays=[arr])
    pipe.execute()
    m = pipe.meshes[0]
    tri = np.c_[m["A"], m["B"], m["C"]].astype(np.int64)
    e = np.sort(np.concatenate([tri[:, [0, 1]], tri[:, [1, 2]], tri[:, [2, 0]]]), axis=1)
    edges = set(map(tuple, e.tolist()))
    want = np.sort(segs + ng, axis=1)
    missing = [tuple(x) for x in want.tolist() if tuple(x) not in edges]
    assert len(want) > 500 and not missing, missing[:5]


# ------------------------------------------------------------------------------------------------ criterio 5

def _plane(x, y):
    return 50 + 0.02 * (x - X0) + 0.01 * (y - Y0)


def _line_on_plane(dz: float = 0.0, bump: tuple[int, float] | None = None):
    pts = [(X0 + 5 + 10 * k, Y0 + 7 + 9 * k, 0.0) for k in range(6)]
    pts = [(x, y, _plane(x, y) + dz) for x, y, _ in pts]
    if bump:
        i, b = bump
        pts[i] = (pts[i][0], pts[i][1], pts[i][2] + b)
    return pts


def test_datum_guard(tmp_path):
    laz = write_ground(tmp_path / "g" / "g.laz", _plane)
    ok = s.create_surface(str(laz), resolution=0.5, breaklines=str(write_lines(tmp_path / "ok.gpkg", [_line_on_plane()])))
    d = ok["breaklines"]["datum"]
    assert d["residual_median_abs_m"] < 0.001 and d["vertices_checked"] == 6 and not ok["breaklines"]["warnings"]
    with pytest.raises(ToolError, match="elipsoidales"):
        s.create_surface(str(laz), resolution=0.5, breaklines=str(write_lines(tmp_path / "e.gpkg", [_line_on_plane(25.0)])))
    with pytest.raises(ToolError, match="Buenaventura"):
        s.create_surface(str(laz), resolution=0.5, breaklines=str(write_lines(tmp_path / "b.gpkg", [_line_on_plane(0.4)])))
    r = s.create_surface(str(laz), resolution=0.5, breaklines=str(tmp_path / "b.gpkg"), allow_breakline_offset=True)
    assert r["breaklines"]["datum"]["allow_breakline_offset"] and "allow_breakline_offset=True" in r["breaklines"]["warnings"][0]
    # Un vértice a +1 m: pasa la salvaguarda (mediana) y sale en la capa quiebres_discrepancia con su residuo.
    r1 = s.create_surface(str(laz), resolution=0.5, breaklines=str(write_lines(tmp_path / "v.gpkg", [_line_on_plane(bump=(2, 1.0))])))
    assert r1["breaklines"]["discrepancy_vertices"] == 1
    ds = ogr.Open(r1["gap_control"]["gaps_vector"])
    lyr = ds.GetLayerByName("quiebres_discrepancia")
    feats = list(lyr)
    assert len(feats) == 1 and feats[0].GetField("residuo_m") == pytest.approx(1.0, abs=0.01)


# ------------------------------------------------------------------------------------------------ criterio 6

@pytest.fixture(scope="module")
def plane_laz(tmp_path_factory):
    return write_ground(tmp_path_factory.mktemp("h59p") / "g.laz", _plane)


def _cs(laz, lines_path, **kw):
    return s.create_surface(str(laz), resolution=0.5, breaklines=str(lines_path), **kw)


def test_input_validation(plane_laz, tmp_path):
    L = _line_on_plane()
    with pytest.raises(ToolError, match="no tiene Z"):
        _cs(plane_laz, write_lines(tmp_path / "flat.gpkg", [L], flat=True))
    with pytest.raises(ToolError, match="Reproyéctalas"):
        _cs(plane_laz, write_lines(tmp_path / "crs.gpkg", [L], epsg=3116))
    with pytest.raises(ToolError, match="menos de 2 vértices"):
        _cs(plane_laz, write_lines(tmp_path / "uno.gpkg", [[L[0], L[0]]]))
    x0, y0 = X0 + 20, Y0 + 20
    loop = [(x0, y0), (x0 + 10, y0), (x0 + 10, y0 + 10), (x0 + 5, y0 - 5)]
    with pytest.raises(ToolError, match="se corta a sí misma"):
        _cs(plane_laz, write_lines(tmp_path / "self.gpkg", [[(x, y, _plane(x, y)) for x, y in loop]]))
    a = [(X0 + 10, Y0 + 30, _plane(X0 + 10, Y0 + 30)), (X0 + 50, Y0 + 30, _plane(X0 + 50, Y0 + 30))]
    b = [(X0 + 30, Y0 + 10, _plane(X0 + 30, Y0 + 10)), (X0 + 30, Y0 + 50, _plane(X0 + 30, Y0 + 50))]
    b_bad = [(p[0], p[1], p[2] + 0.05) for p in b]
    with pytest.raises(ToolError, match="se cruzan"):
        _cs(plane_laz, write_lines(tmp_path / "cruz_mal.gpkg", [a, b_bad]))
    b_ok = [(p[0], p[1], p[2] + 0.005) for p in b]
    r = _cs(plane_laz, write_lines(tmp_path / "cruz_ok.gpkg", [a, b_ok]))
    assert r["breaklines"]["crossings"] == 1 and r["breaklines"]["crossings_detail"][0]["dz_m"] == pytest.approx(0.005, abs=1e-4)
    # Cara vertical: dos líneas a 5 mm en planta con 10 cm de desnivel.
    c = [(p[0], p[1] + 0.005, p[2] + 0.10) for p in a]
    with pytest.raises(ToolError, match="cara vertical"):
        _cs(plane_laz, write_lines(tmp_path / "vert.gpkg", [a, c]))
    with pytest.raises(ToolError, match="breakline_clearance_m"):
        _cs(plane_laz, tmp_path / "cruz_ok.gpkg", breakline_spacing_m=0.4, breakline_clearance_m=0.1)
    with pytest.raises(ToolError, match="kind='dtm'"):
        s.create_surface(str(plane_laz), kind="dsm", resolution=0.5, breaklines=str(tmp_path / "cruz_ok.gpkg"))


def test_dxf_without_crs_is_assumed(plane_laz, tmp_path):
    p = write_lines(tmp_path / "l.dxf", [_line_on_plane()], epsg=None, driver="DXF")
    r = _cs(plane_laz, p)
    assert any("no declara CRS" in w for w in r["breaklines"]["warnings"])
    assert r["breaklines"]["lines"] == 1 and r["breaklines"]["gabriel_violations"] == 0


def test_close_lines_curb_15cm(tmp_path):
    """Bordillo de 15 cm de ancho y 15 cm de alto: dos líneas a 15 cm en planta (< paso de 0,25 m)."""
    dist, across = oblique(15, 0, 25)

    def f(x, y):
        d = dist(x, y)
        return np.where(d < 0, 100.0, np.where(d > 0.15, 100.15, 100 + d))
    r_sin, r = run_case(tmp_path, f, [across(0, 100.0), across(0.15, 100.15)])
    b = r["breaklines"]
    assert b["close_pairs"] >= 1 and b["close_min_distance_m"] == pytest.approx(0.15, abs=1e-6)
    assert b["min_step_m"] <= 0.075 + 1e-9 and b["gabriel_violations"] == 0
    assert dtm_error(r, f)[0] <= 0.001


def test_clipped_outside_dtm(plane_laz, tmp_path):
    L = [(X0 - 20, Y0 + 30, _plane(X0 - 20, Y0 + 30)), (X0 + 30, Y0 + 30, _plane(X0 + 30, Y0 + 30))]
    r = _cs(plane_laz, write_lines(tmp_path / "fuera.gpkg", [L]))
    assert r["breaklines"]["clipped_length_m"] == pytest.approx(20.0, abs=1e-6)
    assert r["breaklines"]["densified_points"] == 121          # solo los de dentro: x = X0 .. X0 + 30 cada 0,25 m
    assert any("se recortan" in w for w in r["breaklines"]["warnings"])
    with pytest.raises(ToolError, match="Ninguna línea"):
        _cs(plane_laz, write_lines(tmp_path / "lejos.gpkg", [[(X0 - 50, Y0, 50.0), (X0 - 40, Y0, 50.0)]]))


def test_huge_line_mostly_outside_is_fast(plane_laz, tmp_path):
    """Robustez (DT): una línea de 10 000 km con ~135 m dentro del MDT se recorta antes de densificar."""
    import time
    inside = [(X0 + 5, Y0 + 5), (X0 + 55, Y0 + 5), (X0 + 55, Y0 + 55), (X0 + 25, Y0 + 55)]
    far = (X0 + 25, Y0 + 55 + 1.0e7)                                  # 10 000 km al norte, sobre el mismo plano
    L = _on_plane(inside + [far])
    t0 = time.perf_counter()
    r = _cs(plane_laz, write_lines(tmp_path / "enorme.gpkg", [L]))
    dt = time.perf_counter() - t0
    b = r["breaklines"]
    assert dt < 5.0, dt
    assert b["length_m"] == pytest.approx(130 + 1.0e7, abs=1e-3)
    assert b["clipped_length_m"] == pytest.approx(1.0e7 - 5.0, abs=1e-3)   # dentro: 130 m + los 5 m hasta el borde
    assert b["densified_points"] < 2000 and b["gabriel_violations"] == 0


def test_point_cap(tmp_path):
    """Tope de 20 M de puntos densificados, con error claro antes de generarlos."""
    import time
    v = np.array([[X0, Y0, 10.0], [X0 + 10000.0, Y0, 10.0]])
    lines = blm.Lines([v], ["larga"])
    t0 = time.perf_counter()
    with pytest.raises(ToolError, match="demasiados|millones de puntos.*Revisa el CRS"):
        blm.prepare(lines, (X0 - 1, Y0 - 1, X0 + 10001, Y0 + 1), 0.0004, 0.0004)
    assert time.perf_counter() - t0 < 5.0


# ------------------------------------------------------------------------------------------------ criterios 8 y 10

def test_confidence_counts_line_as_data_and_log(tmp_path):
    """Un hueco de suelo de 12 m que cruza una línea: en la banda 1, las celdas de la línea están a 0 m del dato."""
    g = np.arange(0, W + 0.5, 1.0)
    xx, yy = np.meshgrid(X0 + g, Y0 + g)
    x, y = xx.ravel(), yy.ravel()
    keep = ~((np.abs(x - (X0 + 30)) < 6) & (np.abs(y - (Y0 + 30)) < 6))
    laz = tmp_path / "hueco" / "g.laz"
    h = laspy.LasHeader(point_format=6, version="1.4")
    h.offsets = [X0, Y0, 0]
    h.scales = [0.001, 0.001, 0.0001]
    h.add_crs(CRS.from_epsg(9377))
    las = laspy.LasData(h)
    las.x, las.y, las.z = x[keep], y[keep], _plane(x[keep], y[keep])
    n = int(keep.sum())
    las.classification = np.full(n, 2, np.uint8)
    las.return_number = np.ones(n, np.uint8)
    las.number_of_returns = np.ones(n, np.uint8)
    las.gps_time = np.arange(n, dtype=np.float64)
    laz.parent.mkdir(parents=True)
    las.write(laz)
    L = [(X0 + 10.1, Y0 + 30.1, _plane(X0 + 10.1, Y0 + 30.1)), (X0 + 50.1, Y0 + 30.1, _plane(X0 + 50.1, Y0 + 30.1))]
    r = _cs(laz, write_lines(tmp_path / "l.gpkg", [L]))
    with rasterio.open(r["gap_control"]["confidence_raster"]) as ds:
        b1, T = ds.read(1), ds.transform
    row = rasterio.transform.rowcol(T, X0 + 30.0, Y0 + 30.1)[0]
    cols = [rasterio.transform.rowcol(T, X0 + xx_, Y0 + 30.1)[1] for xx_ in (27.0, 30.0, 33.0)]
    assert all(b1[row, c] == 0.0 for c in cols), [b1[row, c] for c in cols]
    for k in ("lines", "user_vertices", "densified_points", "ground_points_removed", "clipped_length_m", "datum",
              "warnings", "gabriel_violations"):
        assert k in r["breaklines"]
    log = [json.loads(q) for q in (Path(r["output"]).parent / "jobs.jsonl").read_text(encoding="utf-8").splitlines()]
    last = log[-1]
    assert last["tool"] == "create_surface" and last["params"]["breaklines"].endswith("l.gpkg")
    assert last["result"]["breaklines"]["densified_points"] == r["breaklines"]["densified_points"]
    assert str(tmp_path / "l.gpkg") in last["inputs"]


# ------------------------------------------------------------------------------------------------ criterio 7

def test_tiled_equals_full_with_breaklines(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from make_sample import make
    from topo_mcp import lasio
    src0 = make(tmp_path / "t0.laz", seed=4)
    a0 = lasio.read(src0)
    a0["X"] += 400.0                                 # 4880400-4880600: cruza la frontera de 500 m

    def copy_to(sub):
        d = tmp_path / sub
        d.mkdir()
        f_ = d / "t.laz"
        lasio.write_like(a0, f_, src0)
        return f_
    r0 = json.loads(s.process_terrain(str(copy_to("base")), resolution=1.0, contour_interval=2.0)[1])
    with rasterio.open(r0["products"]["dtm"]) as ds:
        z0, T = ds.read(1), ds.transform
    xs = [X0 + 430, X0 + 470, X0 + 500, X0 + 530, X0 + 575]
    ys = [Y0 + 30, Y0 + 80, Y0 + 100, Y0 + 140, Y0 + 170]
    pts = []
    for x_, y_ in zip(xs, ys):
        r_, c_ = rasterio.transform.rowcol(T, x_, y_)
        pts.append((x_, y_, float(z0[r_, c_]) + 0.1))
    lf = write_lines(tmp_path / "linea.gpkg", [pts])
    ra = json.loads(s.process_terrain(str(copy_to("entero")), resolution=1.0, contour_interval=2.0, breaklines=str(lf))[1])
    rt = json.loads(s.process_terrain(str(copy_to("teselas")), resolution=1.0, contour_interval=2.0, breaklines=str(lf),
                                      tile_size_m=500, tile_buffer_m=30)[1])
    assert rt["tiling"]["tiles"] == 2
    with rasterio.open(ra["products"]["dtm"]) as x, rasterio.open(rt["products"]["dtm"]) as y:
        za, zb = x.read(1), y.read(1)
    dz = za != zb
    assert not dz[2:-2, 2:-2].any(), int(dz[2:-2, 2:-2].sum())        # interior idéntico (alcance de F3d)
    assert (za != z0)[2:-2, 2:-2].sum() > 100                          # y las líneas cambian el MDT
    ba, bt = ra["breaklines"], rt["breaklines"]
    for k in ("densified_points", "ground_points_removed", "gabriel_violations"):
        assert ba[k] == bt[k], k
    assert ba["datum"]["residual_median_abs_m"] == bt["datum"]["residual_median_abs_m"]


def test_batch_passes_breaklines(monkeypatch, plane_laz, tmp_path):
    from topo_mcp import batch
    seen = {}

    def fake_run(files, pts, kwargs, workers, **kw):
        seen.update(kwargs)
        return {"results": [], "ok": 0, "failed": 0}
    monkeypatch.setattr(batch, "run", fake_run)
    lf = write_lines(tmp_path / "b.gpkg", [_line_on_plane()])
    try:
        s.process_batch([str(plane_laz)], breaklines=str(lf), breakline_spacing_m=0.2)
    except Exception:  # noqa: BLE001 - solo interesa lo que recibe batch.run
        pass
    assert seen.get("breaklines") == str(lf.resolve()) and seen.get("breakline_spacing_m") == 0.2


def test_helpers():
    assert blm.check_params(None, None, 0.5) == (0.25, 0.25)
    assert blm.check_params(0.3, 0.15, 1.0) == (0.3, 0.15)
