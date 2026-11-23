"""H68: volumen de acopios con la base tomada del perímetro (compute_volume, base_perimeter). Soluciones cerradas 8(a)–(g)
sobre un plano inclinado (3 % y −1 %), reglas de la base en el borde, triangulación restringida, errores, productos,
incertidumbre con el sesgo común cancelado e informe."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest
import rasterio
import shapely
from rasterio.transform import from_origin
from shapely import affinity
from shapely.geometry import Point, Polygon

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from topo_mcp import server as s, stockpile  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402

X0, Y0 = 500000.0, 4500000.0           # coordenadas genéricas en ETRS89 / UTM 30N
RES = 0.5
SIZE = 80.0
CX, CY = X0 + 40.0, Y0 + 40.0           # centro de los acopios


def grid():
    n = int(SIZE / RES)
    xs = X0 + (np.arange(n) + 0.5) * RES
    ys = Y0 + SIZE - (np.arange(n) + 0.5) * RES                # fila 0 al norte
    return np.meshgrid(xs, ys)


def plane(x, y):
    return 100.0 + 0.03 * (x - X0) - 0.01 * (y - Y0)


def write_tif(path: Path, z: np.ndarray, nodata=-9999.0, dtype="float32") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(path, "w", driver="GTiff", height=z.shape[0], width=z.shape[1], count=1, dtype=dtype,
                       crs="EPSG:25830", transform=from_origin(X0, Y0 + SIZE, RES, RES), nodata=nodata) as dst:
        dst.write(z.astype(dtype), 1)
    return path


def circle(r, cx=CX, cy=CY, n=256):
    return Point(cx, cy).buffer(r, quad_segs=n // 4).wkt


def cone(x, y, R=10.0, h=7.0):
    r = np.hypot(x - CX, y - CY)
    return np.where(r < R, h * (1 - r / R), 0.0)


def frustum(x, y, R1=10.0, R2=4.0, h=5.0):
    r = np.hypot(x - CX, y - CY)
    return np.where(r <= R2, h, np.where(r < R1, h * (R1 - r) / (R1 - R2), 0.0))


def pyramid(x, y, a=16.0, h=6.0):
    m = np.maximum(np.abs(x - CX), np.abs(y - CY)) / (a / 2)
    return np.where(m < 1, h * (1 - m), 0.0)


def surface(tmp: Path, name: str, shape_fn=None, offset=0.0, dtype="float32") -> Path:
    x, y = grid()
    z = plane(x, y) + (shape_fn(x, y) if shape_fn else 0.0) + offset
    return write_tif(tmp / f"{name}.tif", z, dtype=dtype)


def raster_volume(shape_fn) -> float:
    x, y = grid()
    return float(shape_fn(x, y).sum() * RES * RES)


# ------------------------------------------------------------------------------------------------ 8(a), 8(b), 8(c)

@pytest.mark.parametrize("model", ["tin", "plano"])
def test_8a_cone(tmp_path, model):
    f = surface(tmp_path, "cono", cone)
    r = s.compute_volume(str(f), polygon_wkt=circle(12.0), base_perimeter=model)
    V, Vr, Vt = r["net_m3"], raster_volume(cone), math.pi * 10 ** 2 * 7 / 3
    assert abs(V - Vr) <= 1e-4 * Vr and abs(V - Vt) <= 5e-3 * Vt, (V, Vr, Vt)
    assert r["fill_m3"] <= 0.01 and r["coverage"]["cobertura_pct"] == 100.0           # ruido del float32
    assert r["reference"] == f"base desde el perímetro ({model})"


@pytest.mark.parametrize("model", ["tin", "plano"])
def test_8b_frustum(tmp_path, model):
    f = surface(tmp_path, "tronco", frustum)
    r = s.compute_volume(str(f), polygon_wkt=circle(12.0), base_perimeter=model)
    Vt = math.pi * 5 / 3 * (10 ** 2 + 10 * 4 + 4 ** 2)
    Vr = raster_volume(frustum)
    assert abs(r["net_m3"] - Vr) <= 1e-4 * Vr and abs(r["net_m3"] - Vt) <= 5e-3 * Vt


@pytest.mark.parametrize("model", ["tin", "plano"])
def test_8c_pyramid_rotated_square_half_cell(tmp_path, model):
    f = surface(tmp_path, "piramide", pyramid)
    sq = affinity.rotate(shapely.box(CX - 15, CY - 15, CX + 15, CY + 15), 17.0, origin=(CX, CY))
    sq = affinity.translate(sq, RES / 2, RES / 2)
    r = s.compute_volume(str(f), polygon_wkt=sq.wkt, base_perimeter=model)
    assert abs(r["net_m3"] - 16 ** 2 * 6 / 3) <= 5e-3 * 512
    # criterio 3: todas las celdas con fracción > 0 tienen base y la cobertura es completa
    bp = r["base_perimetro"]["celdas"]
    assert bp["borde_centro_fuera"] > 0 and r["coverage"]["cobertura_pct"] == 100.0
    with rasterio.open(r["base_raster"]) as ds:
        b, T = ds.read(1), ds.transform
        from topo_mcp.terrain import _polygon_weights
        w = _polygon_weights(ds, sq.wkt)
    assert ((b != -9999) == (w > 0)).all()


# ------------------------------------------------------------------------------------------------ 8(d), 8(f): L cóncava

LSHAPE = Polygon([(X0 + 10, Y0 + 10), (X0 + 40, Y0 + 10), (X0 + 40, Y0 + 20), (X0 + 20, Y0 + 20), (X0 + 20, Y0 + 45),
                  (X0 + 10, Y0 + 45)])


@pytest.mark.parametrize("model", ["tin", "plano"])
def test_8d_concave_L_on_the_plane(tmp_path, model):
    f = surface(tmp_path, "plano_L", cone)                 # el cono queda lejos de la L
    r = s.compute_volume(str(f), polygon_wkt=LSHAPE.wkt, base_perimeter=model)
    assert abs(r["net_m3"]) <= 1e-3 and abs(r["cut_m3"]) <= 1e-3 and abs(r["fill_m3"]) <= 1e-3
    assert abs(r["base_perimetro"]["caida_hacia_fuera"]["caida_media_hacia_fuera_m_m"]) <= 1e-6
    assert r["base_perimetro"]["plano"]["rms_perimetro_m"] <= 1e-6


def test_8f_drop_zero_outside_the_foot_and_warning_on_the_flank(tmp_path):
    f = surface(tmp_path, "cono_f", cone)
    ok = s.compute_volume(str(f), polygon_wkt=circle(12.0), base_perimeter="tin")
    assert abs(ok["base_perimetro"]["caida_hacia_fuera"]["caida_media_hacia_fuera_m_m"]) <= 1e-6
    assert not any("flanco" in w for w in ok["warnings"])
    bad = s.compute_volume(str(f), polygon_wkt=circle(9.0), base_perimeter="tin")
    d = bad["base_perimetro"]["caida_hacia_fuera"]
    assert d["caida_media_hacia_fuera_m_m"] > 0.25 and d["fraccion_caida_mayor_m"] > 0.5
    assert any("flanco del acopio" in w and "0,25" not in w for w in bad["warnings"])
    assert any(w.startswith("Caída media hacia fuera") for w in bad["warnings"])
    assert bad["net_m3"] < 0.8 * math.pi * 100 * 7 / 3                       # la base queda alta: volumen bajo


def _comb(arm=1.0, gap=1.0, n=4, length=30.0, x0=X0 + 20, y0=Y0 + 20):
    """Peine de n brazos de ancho arm separados por ranuras gap, unidos por una base de 3 m."""
    w = n * (arm + gap) - gap
    pts = [(0, 0), (w, 0)]
    for k in range(n - 1, -1, -1):
        a = k * (arm + gap)
        pts += [(a + arm, length), (a, length)]
        if k > 0:
            pts += [(a, 3), (a - gap, 3)]
    return Polygon([(x0 + a, y0 + b) for a, b in pts])


def _samples_and_base(r):
    from osgeo import ogr
    vds = ogr.Open(r["perimeter_vector"])
    pts = sorted(((ft.GetField("orden"), ft.GetField("x"), ft.GetField("y"), ft.GetField("z")) for ft in vds.GetLayer(0)))
    xy = np.array([(a, b) for _, a, b, _ in pts])
    z = np.array([c for *_, c in pts])
    with rasterio.open(r["base_raster"]) as rds:
        base, T = rds.read(1), rds.transform
    return xy, z, base, T


def _bary(tri_list, xy, z, px, py):
    """Interpolación baricéntrica independiente en una lista de triángulos con vértices en las muestras."""
    idx = {(float(a), float(b)): i for i, (a, b) in enumerate(xy)}
    out = np.full(px.size, np.nan)
    for t in tri_list:
        c = np.asarray(t.exterior.coords)[:3]
        k = [idx[(float(a), float(b))] for a, b in c]
        (x1, y1), (x2, y2), (x3, y3) = c
        det = (y2 - y3) * (x1 - x3) + (x3 - x2) * (y1 - y3)
        l1 = ((y2 - y3) * (px - x3) + (x3 - x2) * (py - y3)) / det
        l2 = ((y3 - y1) * (px - x3) + (x1 - x3) * (py - y3)) / det
        l3 = 1 - l1 - l2
        m = (l1 >= -1e-12) & (l2 >= -1e-12) & (l3 >= -1e-12) & np.isnan(out)
        out[m] = l1[m] * z[k[0]] + l2[m] * z[k[1]] + l3[m] * z[k[2]]
    return out


@pytest.mark.parametrize("case", ["L", "peine"])
def test_tin_is_the_constrained_triangulation(tmp_path, case):
    """La base TIN dentro del polígono es la de los triángulos restringidos, todos dentro del polígono.
    - L cóncava con el paso por defecto: el perímetro densificado a la celda ya es conforme, y un Delaunay convexo de las
      mismas muestras daría aquí la misma base (comprobado: ningún triángulo convexo cruza la L, ni con paso de 25 m).
    - Peine de brazos de 1 m con perimeter_step_m = 4: hay aristas del contorno que no son de Delaunay; un Delaunay
      convexo pone triángulos a través de las ranuras y la base cambia. Es el caso que distingue los dos (mutante (f))."""
    x, y = grid()
    f = write_tif(tmp_path / f"vaguada_{case}.tif", 100 + 0.02 * (x - X0 - 30) ** 2 + 0.03 * (y - Y0) ** 2)
    poly, step = (LSHAPE, None) if case == "L" else (_comb(), 4.0)
    r = s.compute_volume(str(f), polygon_wkt=poly.wkt, base_perimeter="tin", perimeter_step_m=step)
    xy, z, base, T = _samples_and_base(r)
    rows, cols = np.nonzero(base != -9999)
    cx, cy = T.c + (cols + 0.5) * RES, T.f - (rows + 0.5) * RES
    inside = shapely.contains_xy(poly, cx, cy)
    assert inside.sum() > 50
    tris = list(shapely.constrained_delaunay_triangles(Polygon(xy)).geoms)
    assert all(poly.buffer(1e-6).contains(t) for t in tris)
    ref = _bary(tris, xy, z, cx[inside], cy[inside])
    assert np.isfinite(ref).all()
    assert np.max(np.abs(base[rows[inside], cols[inside]] - ref)) <= 1e-4
    conv = list(shapely.delaunay_triangles(shapely.MultiPoint(xy)).geoms)
    crossing = [t for t in conv if t.intersection(poly).area > 1e-6 and t.difference(poly).area > 1e-6]
    other = _bary(conv, xy, z, cx[inside], cy[inside])
    if case == "L":
        assert not crossing
    else:
        assert crossing and np.nanmax(np.abs(other - ref)) > 0.01


# ------------------------------------------------------------------------------------------------ 8(e) y mutante (b)

def test_8e_common_bias_cancels(tmp_path):
    # en float64: +0,37 m es un sesgo puro (en float32 cada celda redondea distinto, ±4 µm)
    a = surface(tmp_path / "a", "cono", cone, dtype="float64")
    b = surface(tmp_path / "b", "cono", cone, offset=0.37, dtype="float64")
    ra = s.compute_volume(str(a), polygon_wkt=circle(12.0), base_perimeter="tin", sigma_z_m=0.05)
    rb = s.compute_volume(str(b), polygon_wkt=circle(12.0), base_perimeter="tin", sigma_z_m=0.05)
    assert rb["net_m3"] == pytest.approx(ra["net_m3"], rel=1e-9) and rb["cut_m3"] == pytest.approx(ra["cut_m3"], rel=1e-9)
    # la u del neto (pesos de todas las celdas) es la misma; la del corte depende de qué celdas con d ≈ ±1e-14 (sobre el
    # plano) caen del lado del corte, como en H51 con cualquier base
    assert rb["incertidumbre"]["neto"]["u_m3"] == pytest.approx(ra["incertidumbre"]["neto"]["u_m3"], rel=1e-9)
    u = ra["incertidumbre"]
    A = u["neto"]["area_ponderada_m2"]
    assert u["neto"]["u_m3"] == pytest.approx(math.sqrt(2) * A * 0.05, rel=1e-9)      # σ aleatoria: superficie + base
    assert u["neto"]["u_sistematico_m3"] == 0.0 and "se cancela" in u["sesgo_comun"]


def test_8e_common_bias_cancels_float32(tmp_path):
    """El mismo caso en float32: cada celda redondea distinto (±4 µm), así que el desplazamiento no es un sesgo puro.
    1) volumen neto sin redondear: relativo ≤ 1e-6;
    2) salida de compute_volume, que redondea al mm³: |ΔV| ≤ 1e-6·V + 0,001 m³ (la cuota del redondeo de la salida)."""
    from topo_mcp import stockpile as sp
    raw, out = {}, {}
    for tag, off in (("a", 0.0), ("b", 0.37)):
        f = surface(tmp_path / tag, "cono", cone, offset=off)
        b = sp.build(f, circle(12.0), "tin", None)
        with rasterio.open(f) as ds:
            top = ds.read(1).astype("float64")
        w = b["weights"]
        raw[tag] = float(np.nansum(np.where(w > 0, (top - b["ref"].filled(np.nan)) * w, 0.0)) * RES * RES)
        out[tag] = s.compute_volume(str(f), polygon_wkt=circle(12.0), base_perimeter="tin", sigma_z_m=0.05)
    assert abs(raw["b"] - raw["a"]) <= 1e-6 * abs(raw["a"])
    assert out["a"]["net_m3"] == pytest.approx(raw["a"], abs=5e-4)                # la salida es el volumen redondeado
    assert abs(out["b"]["net_m3"] - out["a"]["net_m3"]) <= 1e-6 * abs(out["a"]["net_m3"]) + 0.001
    assert out["b"]["incertidumbre"]["neto"]["u_m3"] == pytest.approx(out["a"]["incertidumbre"]["neto"]["u_m3"], rel=1e-9)


def test_6_json_bias_not_added(tmp_path):
    f = surface(tmp_path, "cono_j", cone)
    acc = tmp_path / "exactitud.json"
    acc.write_text(json.dumps({"mdt": str(f), "NVA": {"usados": {"n": 25, "error_medio_cm": 37.0, "desv_tipica_cm": 4.0},
                                                      "veredicto": "APROBADO"}}), encoding="utf-8")
    r = s.compute_volume(str(f), polygon_wkt=circle(12.0), base_perimeter="plano", accuracy_json=str(acc))
    u = r["incertidumbre"]
    for k in ("corte", "neto"):
        A = u[k]["area_ponderada_m2"]
        assert u[k]["u_base_m3"] == pytest.approx(A * 0.04, rel=1e-9)
        assert u[k]["u_superficie_aleatorio_m3"] == pytest.approx(A * 0.04, rel=1e-9)     # sin L: todo correlacionado
        assert u[k]["u_m3"] == pytest.approx(math.sqrt(2) * A * 0.04, rel=1e-9)
    # con L, la parte aleatoria de la superficie baja y la de la base no
    rL = s.compute_volume(str(f), polygon_wkt=circle(12.0), base_perimeter="plano", accuracy_json=str(acc),
                          correlation_length_m=5.0)
    assert rL["incertidumbre"]["neto"]["u_superficie_aleatorio_m3"] < u["neto"]["u_superficie_aleatorio_m3"]
    assert rL["incertidumbre"]["neto"]["u_base_m3"] == u["neto"]["u_base_m3"]


def test_without_sigma_no_uncertainty(tmp_path):
    f = surface(tmp_path, "cono_s", cone)
    r = s.compute_volume(str(f), polygon_wkt=circle(12.0), base_perimeter="tin")
    assert r["incertidumbre"] == "sin incertidumbre: no se dio sigma_z ni accuracy_json"


# ------------------------------------------------------------------------------------------------ 8(g) y mutante (g)

def test_8g_trough_plane_closed_form_and_fill_warning(tmp_path):
    x, y = grid()
    c, rr = 0.002, 15.0
    f = write_tif(tmp_path / "vaguada.tif", 100 + c * (x - CX) ** 2)
    r = s.compute_volume(str(f), polygon_wkt=circle(rr), base_perimeter="plano")
    V = -c * math.pi * rr ** 4 / 4
    assert abs(r["net_m3"] - V) <= 5e-3 * abs(V), (r["net_m3"], V)
    assert any(w.startswith("Relleno") and "revisa el perímetro" in w for w in r["warnings"])


def test_no_fill_warning_when_fill_is_small(tmp_path):
    f = surface(tmp_path, "cono_g", cone)
    r = s.compute_volume(str(f), polygon_wkt=circle(12.0), base_perimeter="plano")
    assert not any(w.startswith("Relleno") for w in r["warnings"])
    assert r["warnings"][-1].startswith("La base bajo el acopio es una hipótesis, no una medida")


# ------------------------------------------------------------------------------------------------ criterios 1 y 2

def test_1_combinations(tmp_path):
    f = surface(tmp_path, "c1", cone)
    with pytest.raises(ToolError, match="necesita polygon_wkt"):
        s.compute_volume(str(f), base_perimeter="tin")
    with pytest.raises(ToolError, match="quita base_elevation y base_surface"):
        s.compute_volume(str(f), polygon_wkt=circle(12.0), base_perimeter="tin", base_elevation=100.0)
    with pytest.raises(ToolError, match="quita base_elevation y base_surface"):
        s.compute_volume(str(f), polygon_wkt=circle(12.0), base_perimeter="plano", base_surface=str(f))
    with pytest.raises(ToolError, match="sigma_z_base_m y accuracy_json_base"):
        s.compute_volume(str(f), polygon_wkt=circle(12.0), base_perimeter="tin", sigma_z_m=0.05, sigma_z_base_m=0.05)
    with pytest.raises(ToolError, match="solo se usa con base_perimeter"):
        s.compute_volume(str(f), polygon_wkt=circle(12.0), base_elevation=100.0, perimeter_step_m=1.0)
    with pytest.raises(ToolError, match="perimeter_step_m"):
        s.compute_volume(str(f), polygon_wkt=circle(12.0), base_perimeter="tin", perimeter_step_m=0)
    plain = s.compute_volume(str(f), polygon_wkt=circle(12.0), base_elevation=90.0)
    assert "base_perimetro" not in plain


def test_2_only_simple_polygon(tmp_path):
    f = surface(tmp_path, "c2", cone)
    holed = Point(CX, CY).buffer(12).difference(Point(CX, CY).buffer(2))
    with pytest.raises(ToolError, match="sin agujeros"):
        s.compute_volume(str(f), polygon_wkt=holed.wkt, base_perimeter="tin")
    multi = shapely.MultiPolygon([Point(CX - 20, CY).buffer(5), Point(CX + 20, CY).buffer(5)])
    with pytest.raises(ToolError, match="un acopio por llamada"):
        s.compute_volume(str(f), polygon_wkt=multi.wkt, base_perimeter="tin")


def test_2_samples_without_data_are_an_error(tmp_path):
    x, y = grid()
    z = plane(x, y) + cone(x, y)
    z[(np.abs(x - (CX + 12)) < 1.0) & (np.abs(y - CY) < 3.0)] = -9999.0     # hueco que corta el perímetro
    f = write_tif(tmp_path / "hueco.tif", z)
    with pytest.raises(ToolError, match=r"\d+ de \d+ muestras del perímetro caen sin dato") as e:
        s.compute_volume(str(f), polygon_wkt=circle(12.0), base_perimeter="tin")
    assert "No se descartan" in str(e.value)
    with pytest.raises(ToolError, match="muestras del perímetro caen sin dato"):        # fuera del ráster
        s.compute_volume(str(f), polygon_wkt=circle(12.0, cx=X0 + 5), base_perimeter="plano", allow_partial=True)


def test_2_densification_keeps_vertices_and_step(tmp_path):
    f = surface(tmp_path, "c3", pyramid)
    sq = shapely.box(CX - 15.2, CY - 15.2, CX + 15.2, CY + 15.2)
    r = s.compute_volume(str(f), polygon_wkt=sq.wkt, base_perimeter="plano", perimeter_step_m=1.0)
    bp = r["base_perimetro"]
    assert bp["paso_m"] == 1.0 and bp["muestras"] == 4 * 31 and bp["vertices_poligono"] == 4
    r2 = s.compute_volume(str(f), polygon_wkt=sq.wkt, base_perimeter="plano")
    assert r2["base_perimetro"]["paso_m"] == RES and r2["base_perimetro"]["muestras"] == 4 * 61


# ------------------------------------------------------------------------------------------------ criterios 3, 4 y 7

def test_3_tin_edge_cells_take_the_nearest_perimeter_height(tmp_path):
    x, y = grid()
    f = write_tif(tmp_path / "v3.tif", 100 + 0.002 * (x - CX) ** 2 + 0.001 * (y - CY) ** 2)
    poly = affinity.rotate(shapely.box(CX - 13.1, CY - 9.3, CX + 13.1, CY + 9.3), 23.0, origin=(CX, CY))
    r = s.compute_volume(str(f), polygon_wkt=poly.wkt, base_perimeter="tin")
    from osgeo import ogr
    vds = ogr.Open(r["perimeter_vector"])
    lyr = vds.GetLayer(0)
    pts = sorted(((ft.GetField("orden"), ft.GetField("x"), ft.GetField("y"), ft.GetField("z")) for ft in lyr))
    xy = np.array([(a, b) for _, a, b, _ in pts]); z = np.array([c for *_, c in pts])
    ring = shapely.LinearRing(np.r_[xy, xy[:1]])
    s_cum = np.r_[0, np.cumsum(np.hypot(*np.diff(np.r_[xy, xy[:1]], axis=0).T))]
    with rasterio.open(r["base_raster"]) as ds:
        b, T = ds.read(1), ds.transform
    rows, cols = np.nonzero(b != -9999)
    cx, cy = T.c + (cols + 0.5) * RES, T.f - (rows + 0.5) * RES
    out = ~shapely.contains_xy(Polygon(xy), cx, cy)
    assert out.sum() > 50
    exp = np.interp([ring.project(Point(a, c)) for a, c in zip(cx[out], cy[out])], s_cum, np.r_[z, z[:1]])
    assert np.max(np.abs(b[rows[out], cols[out]] - exp)) <= 1e-4
    assert r["base_perimetro"]["celdas"]["borde_centro_fuera"] == int(out.sum())


def test_4_result_fields(tmp_path):
    f = surface(tmp_path, "c4", cone)
    r = s.compute_volume(str(f), polygon_wkt=circle(12.0), base_perimeter="plano")
    bp = r["base_perimetro"]
    assert bp["modelo"] == "plano" and bp["muestras"] > 100 and bp["paso_m"] == RES
    assert bp["cota_min_m"] < bp["cota_media_m"] < bp["cota_max_m"]
    assert bp["plano"]["pendiente_pct"] == pytest.approx(math.hypot(3, 1), abs=1e-4)          # float32
    assert bp["plano"]["azimut_deg"] == pytest.approx(math.degrees(math.atan2(-0.03, 0.01)) % 360, abs=1e-4)
    assert bp["plano"]["rms_perimetro_m"] <= 1e-5
    d = bp["caida_hacia_fuera"]
    assert d["delta_m"] == 2 * RES and d["tramos_sin_dato"] == 0 and d["fraccion_caida_mayor_m"] == 0.0
    assert bp["umbrales"]["caida_aviso_m_m"] == 0.25 and bp["umbrales"]["relleno_aviso_fraccion_del_corte"] == 0.01
    assert "hipótesis" in bp["rotulo"] and "borde" in bp["celdas"]["regla_borde"]


def test_7_products_and_registry_and_report(tmp_path):
    f = surface(tmp_path, "c7", cone)
    r = s.compute_volume(str(f), polygon_wkt=circle(12.0), base_perimeter="plano")
    from osgeo import ogr
    ds = ogr.Open(r["perimeter_vector"])
    lyr = ds.GetLayer(0)
    assert lyr.GetFeatureCount() == r["base_perimetro"]["muestras"]
    assert ogr.GT_HasZ(lyr.GetGeomType())
    names = [lyr.GetLayerDefn().GetFieldDefn(i).GetName() for i in range(lyr.GetLayerDefn().GetFieldCount())]
    assert {"x", "y", "z", "residuo_plano"} <= set(names)
    ft = lyr.GetNextFeature()
    g = ft.GetGeometryRef()
    assert g.GetZ() == pytest.approx(ft.GetField("z")) and abs(ft.GetField("residuo_plano")) <= 1e-6
    ds = None
    rt = s.compute_volume(str(f), polygon_wkt=circle(12.0), base_perimeter="tin")
    vds2 = ogr.Open(rt["perimeter_vector"])
    lyr2 = vds2.GetLayer(0)
    assert "residuo_plano" not in [lyr2.GetLayerDefn().GetFieldDefn(i).GetName()
                                   for i in range(lyr2.GetLayerDefn().GetFieldCount())]
    jobs = [json.loads(q) for q in (f.parent / "topo_out" / "jobs.jsonl").read_text(encoding="utf-8").splitlines()]
    j = [q for q in jobs if q["tool"] == "compute_volume"][-1]
    assert {Path(m["name"]).name for m in j["outputs_meta"]} == {Path(rt["base_raster"]).name,
                                                                Path(rt["perimeter_vector"]).name}
    assert j["params"]["base_perimeter"] == "tin"
    rep = s.make_report(str(f.parent), products=[rt["base_raster"]])
    html = Path(rep["html"]).read_text(encoding="utf-8")
    assert "base desde el perímetro (tin)" in html and "hipótesis, no una medida" in html


def test_registry_without_base_perimeter_unchanged(tmp_path):
    f = surface(tmp_path, "c8", cone)
    s.compute_volume(str(f), polygon_wkt=circle(12.0), base_elevation=90.0)
    j = [json.loads(q) for q in (f.parent / "topo_out" / "jobs.jsonl").read_text(encoding="utf-8").splitlines()][-1]
    assert "base_perimeter" not in j["params"] and "perimeter_step_m" not in j["params"] and j["outputs"] == []
