"""H61 paso 3: hydrology. Soluciones cerradas 5(a)–(f): planos hacia el E y el SE (y uno de rumbo 11° al sur del E, que
separa la pendiente diagonal), valle en V con el eje en el centro de una celda, hoyo cónico en un plano horizontal, red en
Y con un tercer afluente, cuenca con ajuste del punto de desagüe y plano horizontal con conservación exacta; umbral de
cauces en m², productos, informe, errores y guardia de memoria (criterio 10)."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from topo_mcp import server as s  # noqa: E402
from topo_mcp import hydro  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402

import numpy as np  # noqa: E402
import pytest  # noqa: E402
import rasterio  # noqa: E402
from osgeo import ogr  # noqa: E402
from rasterio.transform import from_origin  # noqa: E402

X0, Y0 = 500000.0, 4500000.0           # coordenadas genéricas en ETRS89 / UTM 30N


def write_tif(path: Path, z: np.ndarray, res: float, nodata=-9999.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(path, "w", driver="GTiff", height=z.shape[0], width=z.shape[1], count=1, dtype="float64",
                       crs="EPSG:25830", transform=from_origin(X0, Y0 + z.shape[0] * res, res, res), nodata=nodata) as d:
        d.write(np.where(np.isfinite(z), z, nodata), 1)
    return path


def grid(n: int, res: float, m: int | None = None):
    """Columnas (x local, hacia el este) y filas (y local, hacia el SUR desde el borde norte), centros de celda."""
    rr, cc = np.mgrid[0:(m or n), 0:n]
    return (cc + 0.5) * res, (rr + 0.5) * res


def read(path: str) -> np.ndarray:
    with rasterio.open(path) as d:
        return d.read(1)


def out(r: dict, suffix: str) -> str:
    return next(p for p in r["archivos_salida"] if Path(p).stem.endswith(suffix) or f"_{suffix}" in Path(p).stem)


def rows(gpkg: str, layer: str) -> list[dict]:
    ds = ogr.Open(gpkg)
    lyr = ds.GetLayerByName(layer)
    res = []
    for f in lyr:
        g = f.GetGeometryRef()
        res.append({"wkt": g.ExportToWkt(), "geom_area": g.GetArea() if g.GetGeometryType() != ogr.wkbLineString else 0.0,
                    **{k: f.GetField(k) for k in f.keys()}})
    ds = None
    return res


# ------------------------------------------------------------------------------------------------ 5(a)

def test_5a_plane_east(tmp_path):
    n, res = 60, 0.5
    x, _ = grid(n, res)
    f = write_tif(tmp_path / "este.tif", 100 - 0.02 * x, res)
    r = s.hydrology(str(f))
    code = read(out(r, "d8"))
    assert (code[1:-1, :-1] == 1).all()                              # interior (y el borde oeste): hacia el E
    assert (code[:, -1] == 0).all()                                  # el borde este es la salida
    acc = read(out(r, "acumulacion")).astype("float64")
    assert np.array_equal(acc, np.broadcast_to((np.arange(n) + 1) * res * res, acc.shape))
    assert r["relleno"]["celdas"] == 0 and r["depresiones"]["n"] == 0


def test_5a_plane_southeast(tmp_path):
    n, res = 60, 0.5
    x, ysouth = grid(n, res)
    f = write_tif(tmp_path / "se.tif", 100 - 0.02 * (x + ysouth), res)
    code = read(out(s.hydrology(str(f)), "d8"))
    assert (code[:-1, :-1] == 2).all()


def test_5a_plane_diagonal_distance(tmp_path):
    """Rumbo 11° al sur del este (b/a = 0,2 < √2 − 1): la pendiente hacia el E (a) supera la del SE ((a + b)/√2), así que
    el código es 1; sin dividir por la distancia diagonal saldría 2."""
    n, res = 60, 0.5
    x, ysouth = grid(n, res)
    f = write_tif(tmp_path / "e11.tif", 100 - 0.02 * x - 0.004 * ysouth, res)
    code = read(out(s.hydrology(str(f)), "d8"))
    assert (code[:-1, :-1] == 1).all()


# ------------------------------------------------------------------------------------------------ 5(b) y 5(e)

def valley(tmp_path, n=101, m=120, res=0.5):
    """Valle en V hacia el sur con el eje en el centro de la columna 50."""
    x, ysouth = grid(n, res, m)
    xa = (50 + 0.5) * res
    z = 100 + 0.05 * np.abs(x - xa) + 0.02 * (m * res - ysouth)
    return write_tif(tmp_path / "valle.tif", z, res), n, m, res, xa


def test_5b_valley_single_stream(tmp_path):
    f, n, m, res, xa = valley(tmp_path)
    thr = 60 * res * res                                             # > media fila (50 celdas): solo el eje
    r = s.hydrology(str(f), stream_threshold_m2=thr)
    acc = read(out(r, "acumulacion")).astype("float64")
    assert acc[-1, 50] == pytest.approx(n * m * res * res, rel=1e-6)  # en la salida, el área total
    assert acc.max() == acc[-1, 50]
    segs = rows(out(r, "cauces"), "cauces")
    assert len(segs) == 1 and segs[0]["orden"] == 1
    ds = ogr.Open(out(r, "cauces"))
    feat = ds.GetLayer(0).GetNextFeature()
    g = feat.GetGeometryRef()
    xs = {round(g.GetX(i) - X0, 6) for i in range(g.GetPointCount())}
    assert xs == {round(xa, 6)}                                      # sobre el eje
    feat = ds = None
    assert r["cauces"]["orden_max"] == 1
    assert segs[0]["area_aportante_m2"] == pytest.approx(n * m * res * res)


def test_5b_threshold_in_m2(tmp_path):
    """El umbral es área (m²), no celdas: con celdas de 0,5 m, 15 m² son 60 celdas (más que media fila de ladera, 50) y
    sale un solo cauce sobre el eje; leído como 15 celdas, las laderas también serían cauces."""
    f, n, m, res, xa = valley(tmp_path)
    r = s.hydrology(str(f), stream_threshold_m2=15.0)
    assert r["cauces"]["umbral_celdas"] == pytest.approx(60.0)
    assert r["cauces"]["tramos"] == 1
    r2 = s.hydrology(str(f), stream_threshold_m2=60.0)
    assert r2["cauces"]["umbral_celdas"] == pytest.approx(240.0)
    assert r2["cauces"]["celdas"] < r["cauces"]["celdas"]


def test_5e_basin_and_snap(tmp_path):
    f, n, m, res, xa = valley(tmp_path)
    xo, yo = X0 + xa, Y0 + 0.5 * res                                 # centro de la celda de salida
    r = s.hydrology(str(f), pour_points=f"POINT ({xo!r} {yo!r})")
    b = r["cuencas"]["puntos"][0]
    assert b["area_m2"] == pytest.approx(n * m * res * res)
    assert r["cuencas"]["snap_distance_m"] == 0.0
    # punto a 1,5 m del eje, 20 filas aguas arriba de la salida: con snap 2 m se ajusta al eje, a la celda de mayor
    # acumulación del círculo: la del eje 2 filas más abajo (a √(1,5² + 1²) = 1,80 m; la de 3 filas está a 2,12 m)
    yp = Y0 + 20.5 * res
    r2 = s.hydrology(str(f), pour_points=f"POINT ({xo + 1.5!r} {yp!r})", snap_distance_m=2.0)
    b2 = r2["cuencas"]["puntos"][0]
    assert b2["x_ajustado"] == pytest.approx(xo) and b2["y_ajustado"] == pytest.approx(yp - 1.0)
    assert b2["distancia_ajuste_m"] == pytest.approx(math.hypot(1.5, 1.0))
    assert b2["area_m2"] == pytest.approx(n * (m - 18) * res * res)
    cu = rows(out(r2, "cuencas"), "cuencas")
    assert len(cu) == 1 and cu[0]["geom_area"] == pytest.approx(b2["area_m2"])
    # sin ajuste, el mismo punto cae en la ladera y su cuenca es una franja pequeña
    r3 = s.hydrology(str(f), pour_points=f"POINT ({xo + 1.5!r} {yp!r})")
    assert r3["cuencas"]["puntos"][0]["area_m2"] < 0.05 * b2["area_m2"]


# ------------------------------------------------------------------------------------------------ 5(c)

def test_5c_conical_pit_on_horizontal_plane(tmp_path):
    n, res = 100, 0.5
    x, ysouth = grid(n, res)
    c = (50 + 0.5) * res                                             # centro del hoyo en el centro de una celda
    rr = np.hypot(x - c, ysouth - c)
    pit = np.clip(2.0 * (1 - rr / 10.0), 0, None)
    f = write_tif(tmp_path / "hoyo.tif", 100.0 - pit, res)
    r = s.hydrology(str(f))
    dep = r["depresiones"]
    assert dep["n"] == 1
    v_raster = float(pit.sum() * res * res)
    assert dep["volumen_m3"] == pytest.approx(v_raster, rel=1e-6)
    assert dep["prof_max_m"] == pytest.approx(2.0, abs=1e-12)
    border = 2 * math.pi * 10 * res                                  # ± una celda de borde
    assert abs(dep["mayor_area_m2"] - math.pi * 100) <= border
    g = rows(out(r, "depresiones"), "depresiones")
    assert len(g) == 1
    assert g[0]["volumen_m3"] == pytest.approx(v_raster, rel=1e-6)
    assert g[0]["cota_derrame_m"] == pytest.approx(100.0, abs=1e-12)
    assert g[0]["geom_area"] == pytest.approx(g[0]["area_m2"])
    assert any("mayores de 100 m²" in w for w in r["avisos"])        # π·r² = 314 m² > 100 m²


# ------------------------------------------------------------------------------------------------ 5(d)

def y_network(tmp_path, res=0.5, n=161, m=200, third=True):
    """Red en Y de valles en V con distancia HORIZONTAL al cauce de cada fila (las laderas van en horizontal al cauce y
    no convergen en cuñas): dos ramas en diagonal, columna = fila (L) y columna = 160 − fila (R), que confluyen en
    (columna 80, fila 80); tronco hacia el sur por la columna 80; un tercer afluente en diagonal, columna = 230 − fila,
    desde el borde este (fila 70) hasta el tronco (fila 150). Cota: 100 + 0,05 × distancia horizontal al cauce más
    cercano de la fila + 0,01 × distancia al borde sur."""
    rr, cc = np.mgrid[0:m, 0:n].astype("float64")
    big = np.full(rr.shape, np.inf)
    up = rr <= 80
    dL = np.where(up, np.abs(cc - rr), big)
    dR = np.where(up, np.abs(cc - (160 - rr)), big)
    dT = np.where(up, big, np.abs(cc - 80))
    d = np.minimum(np.minimum(dL, dR), dT)
    if third:
        on = (rr >= 70) & (rr <= 150)
        d = np.where(on, np.minimum(d, np.abs(cc - (230 - rr))), d)
    z = 100 + 0.05 * d * res + 0.01 * (m - 0.5 - rr) * res
    return write_tif(tmp_path / ("y3.tif" if third else "y.tif"), z, res), n, m, res


def seg_orders(r) -> list[tuple[int, list[tuple[float, float]]]]:
    ds = ogr.Open(out(r, "cauces"))
    o = []
    for f in ds.GetLayer(0):
        g = f.GetGeometryRef()
        o.append((f.GetField("orden"), [(g.GetX(i) - X0, Y0 + 0 - g.GetY(i)) for i in range(g.GetPointCount())]))
    ds = None
    return o


def test_5d_strahler_y(tmp_path):
    f, n, m, res = y_network(tmp_path, third=False)
    r = s.hydrology(str(f), stream_threshold_m2=400 * res * res)
    segs = seg_orders(r)
    assert r["cauces"]["orden_max"] == 2
    trunk = [o for o, pts in segs if all(abs(p[0] - 80.5 * res) < 1e-6 for p in pts) and len(pts) > 20]
    assert trunk == [2]
    branches = [o for o, pts in segs if o == 1]
    assert len(branches) == 2


def test_5d_third_tributary_keeps_order(tmp_path):
    f, n, m, res = y_network(tmp_path, third=True)
    r = s.hydrology(str(f), stream_threshold_m2=400 * res * res)
    segs = seg_orders(r)
    assert r["cauces"]["orden_max"] == 2
    trunk = [o for o, pts in segs if all(abs(p[0] - 80.5 * res) < 1e-6 for p in pts)]
    assert len(trunk) == 2 and set(trunk) == {2}                    # el tronco se parte en la confluencia, sigue en 2
    assert sorted(o for o, _ in segs) == [1, 1, 1, 2, 2]


def test_o1_confluence_on_border_counts_written_lines(tmp_path):
    """O1 de la DT: dos valles que confluyen justo en una celda del borde sur (salida). La confluencia es un tramo de una
    sola celda, de longitud 0: no se escribe, y el resultado cuenta solo las líneas del GPKG."""
    n, m, res = 161, 81, 0.5
    rr, cc = np.mgrid[0:m, 0:n].astype("float64")
    d = np.minimum(np.abs(cc - rr), np.abs(cc - (160 - rr)))          # ramas L (columna = fila) y R; confluyen en (80, 80)
    z = 100 + 0.05 * d * res + 0.01 * (m - 0.5 - rr) * res
    f = write_tif(tmp_path / "borde.tif", z, res)
    r = s.hydrology(str(f), stream_threshold_m2=400 * res * res)
    code = read(out(r, "d8"))
    assert code[80, 80] == 0                                          # la confluencia es una salida
    lines = rows(out(r, "cauces"), "cauces")
    assert len(lines) == r["cauces"]["tramos"] == 2
    assert sum(v["tramos"] for v in r["cauces"]["por_orden"].values()) == len(lines)
    assert r["cauces"]["orden_max"] == max(q["orden"] for q in lines) == 1
    assert r["cauces"]["longitud_total_m"] == pytest.approx(sum(q["longitud_m"] for q in lines))
    assert all(q["longitud_m"] > 0 for q in lines)


# ------------------------------------------------------------------------------------------------ 5(f)

def test_5f_horizontal_plane_conservation(tmp_path):
    n, res = 80, 0.5
    f = write_tif(tmp_path / "llano.tif", np.full((n, n), 100.0), res)
    r = s.hydrology(str(f))
    code = read(out(r, "d8"))
    assert (code[1:-1, 1:-1] != 0).all()                             # ninguna celda interior sin dirección
    assert (code[0, :] == 0).all() and (code[:, 0] == 0).all()
    acc = read(out(r, "acumulacion")).astype("float64")
    assert acc[code == 0].sum() == n * n * res * res                 # conservación exacta
    assert r["conservacion"]["error_relativo"] == 0.0
    assert r["depresiones"]["n"] == 0                                # el ε no cuenta como depresión


def test_5f_nodata_neighbours_are_outlets(tmp_path):
    n, res = 60, 0.5
    z = np.full((n, n), 100.0)
    z[20:30, 20:30] = np.nan
    f = write_tif(tmp_path / "hueco.tif", z, res)
    r = s.hydrology(str(f))
    code = read(out(r, "d8"))
    assert (code[20:30, 20:30] == hydro.D8_NODATA).all()
    assert (code[19, 20:30] == 0).all()                              # lo que linda con sin dato es salida
    assert r["conservacion"]["error_relativo"] == 0.0
    assert r["area_con_dato_m2"] == (n * n - 100) * res * res


# ------------------------------------------------------------------------------------------------ productos, informe y errores

def test_products_polygon_and_report(tmp_path):
    f, n, m, res, xa = valley(tmp_path)
    poly = f"POLYGON (({X0 + 5} {Y0 + 5}, {X0 + 45} {Y0 + 5}, {X0 + 45} {Y0 + 55}, {X0 + 5} {Y0 + 55}, {X0 + 5} {Y0 + 5}))"
    r = s.hydrology(str(f), stream_threshold_m2=15.0, pour_points=f"MULTIPOINT (({X0 + xa} {Y0 + 5.25}))",
                    snap_distance_m=1.0, polygon_wkt=poly)
    names = [Path(p).name for p in r["archivos_salida"]]
    for suf in ("relleno.tif", "d8.tif", "acumulacion.tif", "depresiones.gpkg", "cauces.gpkg", "cuencas.gpkg"):
        assert any(x.endswith(suf) for x in names), suf
    with rasterio.open(out(r, "d8")) as d:
        assert d.dtypes[0] == "uint8" and d.nodata == 255
    with rasterio.open(out(r, "relleno")) as d:
        assert d.dtypes[0] == "float32"
    with rasterio.open(out(r, "acumulacion")) as d:
        assert d.dtypes[0] == "float32"
    assert r["area_con_dato_m2"] == pytest.approx(40 * 50)
    assert r["conservacion"]["error_relativo"] <= 1e-9
    assert "contorno" in r["poligono"]
    assert "breaching" in r["no_hace"] and "D∞" in r["no_hace"]
    assert r["algoritmo"]["epsilon_m_por_m"] == 1e-5
    jobs = [json.loads(q) for q in (Path(r["archivos_salida"][0]).parent / "jobs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert jobs[-1]["tool"] == "hydrology"
    rep = s.make_report(str(tmp_path), products=[out(r, "cauces")])
    html = Path(rep["html"]).read_text(encoding="utf-8")
    assert "hydrology" in html and "mayores_100m2" in html


def test_errors(tmp_path):
    f, n, m, res, xa = valley(tmp_path)
    with pytest.raises(ToolError, match="stream_threshold_m2"):
        s.hydrology(str(f), stream_threshold_m2=0)
    with pytest.raises(ToolError, match="solo se usa con pour_points"):
        s.hydrology(str(f), snap_distance_m=2.0)
    with pytest.raises(ToolError, match="≥ 0"):
        s.hydrology(str(f), pour_points=f"POINT ({X0 + 1} {Y0 + 1})", snap_distance_m=-1)
    with pytest.raises(ToolError, match="solo puntos"):
        s.hydrology(str(f), pour_points=f"LINESTRING ({X0 + 1} {Y0 + 1}, {X0 + 2} {Y0 + 2})")
    with pytest.raises(ToolError, match="fuera del MDT"):
        s.hydrology(str(f), pour_points=f"POINT ({X0 - 100} {Y0 - 100})")


# ------------------------------------------------------------------------------------------------ criterio 10: memoria

def test_memory_guard(tmp_path, monkeypatch):
    from topo_mcp import batch
    f, n, m, res, xa = valley(tmp_path)
    need = hydro.BYTES_PER_CELL * n * m + batch.MEMORY_MARGIN_BYTES
    monkeypatch.setattr(batch, "free_ram_bytes", lambda: need - 1)
    called = []
    orig = hydro.flood
    monkeypatch.setattr(hydro, "flood", lambda *a, **k: called.append(1) or orig(*a, **k))
    with pytest.raises(ToolError, match="No se ha leído nada"):
        s.hydrology(str(f))
    assert not called
    r = s.hydrology(str(f), allow_large=True)
    assert called and r["conservacion"]["error_relativo"] == 0.0
    monkeypatch.setattr(batch, "free_ram_bytes", lambda: need)
    s.hydrology(str(f))


def test_memory_estimate_covers_measured_peak():
    """Criterio 10: la estimación cubre, sin el margen, el pico medido en PNOA 4512 (MDT generado en otro proceso)."""
    measured = {"0.5 m": hydro.MEASURED_PEAK_BYTES_PER_CELL["0.5"], "1 m": hydro.MEASURED_PEAK_BYTES_PER_CELL["1"]}
    for k, v in measured.items():
        assert hydro.BYTES_PER_CELL >= v, k
