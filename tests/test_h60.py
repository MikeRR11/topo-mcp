"""H60 paso 1: qc_delivery, control de calidad de una entrega LiDAR. Soluciones cerradas de densidad, huecos, franjas, ANPS y
retornos por pulso; inventario con archivos alterados; veredicto rama por rama frente a la spec."""

from __future__ import annotations

import json
import math
import struct
import sys
from pathlib import Path

import laspy
import numpy as np
import pytest
import rasterio
from pyproj import CRS

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from topo_mcp import qc, server as s  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402

X0, Y0 = 4880000.0, 2070000.0
SQUARE = f"POLYGON(({X0} {Y0},{X0 + 100} {Y0},{X0 + 100} {Y0 + 100},{X0} {Y0 + 100},{X0} {Y0}))"


def write_las(path: Path, x, y, z=None, rn=None, nr=None, cls=None, psid=None, t=None, overlap=None, withheld=None,
              crs="EPSG:9377", version="1.4", fmt=6) -> Path:
    n = len(x)
    h = laspy.LasHeader(version=version, point_format=fmt)
    h.scales = np.array([0.001, 0.001, 0.001])
    h.offsets = np.array([float(np.floor(np.min(x))), float(np.floor(np.min(y))), 0.0])
    if crs:
        h.add_crs(CRS.from_user_input(crs))
    las = laspy.LasData(h)
    las.x, las.y = np.asarray(x, float), np.asarray(y, float)
    las.z = np.full(n, 100.0) if z is None else np.asarray(z, float)
    las.return_number = np.ones(n, np.uint8) if rn is None else np.asarray(rn, np.uint8)
    las.number_of_returns = np.ones(n, np.uint8) if nr is None else np.asarray(nr, np.uint8)
    las.classification = np.full(n, 2, np.uint8) if cls is None else np.asarray(cls, np.uint8)
    las.point_source_id = np.ones(n, np.uint16) if psid is None else np.asarray(psid, np.uint16)
    if fmt in (1, 3, 6, 7, 8):
        las.gps_time = np.arange(n, dtype=float) if t is None else np.asarray(t, float)
    if overlap is not None:
        las.overlap = np.asarray(overlap, np.uint8)
    if withheld is not None:
        las.withheld = np.asarray(withheld, np.uint8)
    path.parent.mkdir(parents=True, exist_ok=True)
    las.write(str(path))
    return path


def grid(w=100.0, h=100.0, sp=0.5, keep=None):
    xs = X0 + sp / 2 + sp * np.arange(int(w / sp))
    ys = Y0 + sp / 2 + sp * np.arange(int(h / sp))
    xx, yy = np.meshgrid(xs, ys)
    x, y = xx.ravel(), yy.ravel()
    if keep is not None:
        m = keep(x - X0, y - Y0)
        x, y = x[m], y[m]
    return x, y


def out_file(r: dict, key: str) -> Path:
    return Path(r["archivos_salida"][key])


def full(r: dict) -> dict:
    return json.loads(out_file(r, "json").read_text(encoding="utf-8"))


# ------------------------------------------------------------------------------------------------ criterio 3 y E1

def test_density_closed_form(tmp_path):
    x, y = grid()
    n = len(x)
    k = 500
    ex = X0 + 3.1 + 0.17 * np.arange(k) % 90
    ey = Y0 + 7.3 + 0.11 * np.arange(k) % 85
    xs = np.r_[x, x, ex, ex, ex, ex]
    ys = np.r_[y, y, ey, ey, ey, ey]
    rn = np.r_[np.ones(n), np.full(n, 2), np.ones(4 * k)]
    nr = np.r_[np.full(n, 2), np.full(n, 2), np.ones(4 * k)]
    cls = np.r_[np.full(2 * n, 1), np.full(k, 7), np.full(k, 12), np.full(k, 1), np.full(k, 1)]
    ov = np.r_[np.zeros(2 * n), np.zeros(2 * k), np.ones(k), np.zeros(k)]
    wh = np.r_[np.zeros(2 * n), np.zeros(3 * k), np.ones(k)]
    f = write_las(tmp_path / "d.las", xs, ys, rn=rn, nr=nr, cls=cls, overlap=ov, withheld=wh)
    r = s.qc_delivery(str(f))
    d = r["densidad"]
    assert d["min_pts_m2"] == 4.0 and d["max_pts_m2"] == 4.0 and d["media_pts_m2"] == 4.0
    assert d["p05_pts_m2"] == 4.0 and d["p95_pts_m2"] == 4.0 and d["celdas"] == 100
    assert d["bruta_media_pts_m2"] == pytest.approx((n + 4 * k) / 1e4, abs=1e-12)        # todos los primeros retornos
    assert d["lecturas"]["todos_pts_m2"] == pytest.approx(len(xs) / 1e4, abs=1e-12)
    assert d["lecturas"]["primeros_retornos_pts_m2"] == 4.0 and d["lecturas"]["suelo_pts_m2"] == 0.0
    assert r["veredicto"] == {"global": "sin especificación: solo mediciones", "requisitos": []}


def test_density_basis_is_mandatory_and_changes_the_verdict(tmp_path):
    x, y = grid()
    cls = np.where(np.arange(len(x)) % 2 == 0, 2, 1)                                     # la mitad es suelo: 2 pts/m²
    f = write_las(tmp_path / "b.las", x, y, cls=cls)
    with pytest.raises(ToolError, match="density_basis"):
        s.qc_delivery(str(f), spec={"min_density_pts_m2": 3.0})
    a = s.qc_delivery(str(f), spec={"min_density_pts_m2": 3.0, "density_basis": "primeros_retornos"})
    b = s.qc_delivery(str(f), spec={"min_density_pts_m2": 3.0, "density_basis": "suelo"})
    assert a["veredicto"]["global"] == "CUMPLE" and b["veredicto"]["global"] == "NO CUMPLE"


# ------------------------------------------------------------------------------------------------ criterio 4 y E5

def hole(a, b, size=20.0):
    return lambda u, v: ~((u >= a) & (u < a + size) & (v >= b) & (v < b + size))


def test_void_closed_form(tmp_path):
    x, y = grid(keep=hole(40, 40))
    f = write_las(tmp_path / "h.las", x, y)
    r = s.qc_delivery(str(f), aoi=SQUARE, void_cell_m=1.0)
    h = r["huecos"]
    assert h["n"] == 1 and h["mayor_m2"] == 400.0 and h["cobertura_pct"] == pytest.approx(96.0, abs=1e-12)
    assert h["cobertura_relativa_a"] == "aoi" and "nota" not in h


def test_voids_touching_at_a_corner_are_one(tmp_path):
    k1, k2 = hole(20, 20), hole(40, 40)
    x, y = grid(keep=lambda u, v: k1(u, v) & k2(u, v))
    r = s.qc_delivery(str(write_las(tmp_path / "c.las", x, y)), aoi=SQUARE, void_cell_m=1.0)
    assert r["huecos"]["n"] == 1 and r["huecos"]["mayor_m2"] == 800.0


def test_aoi_larger_than_data_counts_the_outer_strip(tmp_path):
    x, y = grid()
    aoi = f"POLYGON(({X0} {Y0},{X0 + 120} {Y0},{X0 + 120} {Y0 + 100},{X0} {Y0 + 100},{X0} {Y0}))"
    r = s.qc_delivery(str(write_las(tmp_path / "a.las", x, y)), aoi=aoi, void_cell_m=1.0)
    assert r["huecos"]["n"] == 1 and r["huecos"]["mayor_m2"] == 2000.0
    assert r["huecos"]["cobertura_pct"] == pytest.approx(100 * 10000 / 12000, abs=1e-9)


def test_without_aoi_only_interior_voids_are_evaluated(tmp_path):
    x, y = grid(keep=lambda u, v: hole(40, 40)(u, v) & hole(0, 0, 10)(u, v))              # uno interior y uno en la esquina
    f = write_las(tmp_path / "n.las", x, y)
    r = s.qc_delivery(str(f), void_cell_m=1.0)
    assert r["huecos"]["n"] == 1 and r["huecos"]["mayor_m2"] == 400.0
    assert "no se pueden evaluar" in r["huecos"]["nota"] and r["huecos"]["cobertura_relativa_a"] == "huella con datos"
    assert any("no se pueden evaluar" in w for w in r["warnings"])
    # sin aoi, max_void_area_m2 nunca cumple: falla si un hueco interior lo supera y, si no, no es evaluable
    a = s.qc_delivery(str(f), void_cell_m=1.0, spec={"max_void_area_m2": 399.0})
    b = s.qc_delivery(str(f), void_cell_m=1.0, spec={"max_void_area_m2": 400.0})
    assert a["veredicto"]["requisitos"][0]["estado"] == "NO CUMPLE" and b["veredicto"]["requisitos"][0]["estado"] == "NO EVALUABLE"
    assert b["veredicto"]["global"] == "NO EVALUABLE"


def test_void_exclusions(tmp_path):
    x, y = grid(keep=hole(40, 40))
    f = write_las(tmp_path / "e.las", x, y)
    excl = f"POLYGON(({X0 + 40} {Y0 + 40},{X0 + 60} {Y0 + 40},{X0 + 60} {Y0 + 60},{X0 + 40} {Y0 + 60},{X0 + 40} {Y0 + 40}))"
    r = s.qc_delivery(str(f), aoi=SQUARE, void_cell_m=1.0, void_exclusions=excl)
    h = r["huecos"]
    assert h["n"] == 0 and h["mayor_m2"] == 0.0 and h["cobertura_pct"] == 100.0
    assert h["excluidos"] == {"n": 1, "area_m2": 400.0}


# ------------------------------------------------------------------------------------------------ criterio 5

def swath_cloud(shift=0.0, tilt=0.0, psids=(1, 2), rough=None, multi=None, seed=1, size=60.0):
    g = np.random.default_rng(seed)
    X, Y, Z, P, NR, T = [], [], [], [], [], []
    for ps in psids:
        n = int(size * size * 6)
        x, y = X0 + g.random(n) * size, Y0 + g.random(n) * size
        z = 100 + 0.02 * (x - X0)
        if ps == max(psids):
            z = z + shift + tilt * (x - X0) / 100
        if rough is not None:
            m = rough(x - X0, y - Y0)
            z = z + m * g.uniform(-0.5, 0.5, n) * 1.7
        nr = np.ones(n)
        if multi is not None:
            nr = np.where(multi(x - X0, y - Y0), 2, 1)
        X.append(x), Y.append(y), Z.append(z), P.append(np.full(n, ps)), NR.append(nr), T.append((y - Y0) / 70 + 1000 * ps)
    return tuple(np.concatenate(v) for v in (X, Y, Z, P, NR, T))


def test_swath_shift_closed_form(tmp_path):
    x, y, z, p, nr, t = swath_cloud(shift=0.05)
    r = s.qc_delivery(str(write_las(tmp_path / "s.las", x, y, z, psid=p, nr=nr, t=t)))
    f = r["franjas"]
    assert f["evaluable"] and f["n_celdas_lisas"] == 900
    assert f["media_m"] == pytest.approx(-0.050, abs=1e-3) and f["rmsd_m"] == pytest.approx(0.050, abs=1e-3)   # menor − mayor


def test_swath_tilt_is_recovered(tmp_path):
    x, y, z, p, nr, t = swath_cloud(tilt=0.01, size=200.0)
    r = s.qc_delivery(str(write_las(tmp_path / "t.las", x, y, z, psid=p, nr=nr, t=t)), swath_cell_m=4.0)
    tr = r["franjas"]["por_par"][0]["tendencia"]
    assert tr["magnitud_m_por_100m"] == pytest.approx(0.01, rel=0.05)
    assert tr["dx_m_por_100m"] == pytest.approx(-0.01, rel=0.05)                        # d = menor − mayor
    assert abs(tr["transversal_m_por_100m"]) == pytest.approx(0.01, rel=0.05)           # eje de vuelo hacia el norte


def test_rough_and_multi_return_cells_are_excluded(tmp_path):
    x, y, z, p, nr, t = swath_cloud(shift=0.05, rough=lambda u, v: u < 20, multi=lambda u, v: u >= 40)
    r = s.qc_delivery(str(write_las(tmp_path / "v.las", x, y, z, psid=p, nr=nr, t=t)))
    f = r["franjas"]
    assert f["n_celdas_lisas"] == 300                                                    # solo la banda central de 20 × 60 m
    assert f["media_m"] == pytest.approx(-0.050, abs=1e-3) and f["rmsd_m"] == pytest.approx(0.050, abs=1e-3)
    assert f["n_celdas_dos_franjas"] == 600                                              # con varios retornos ni se ajustan
    with rasterio.open(out_file(r, "franjas_tif")) as d:
        a = d.read(1, masked=True)
        assert d.crs.to_epsg() == 9377 and a.count() == 300 and a.mean() == pytest.approx(-0.05, abs=1e-3)


def test_single_swath_is_not_evaluable(tmp_path):
    x, y, z, p, nr, t = swath_cloud(psids=(7,))
    f = write_las(tmp_path / "u.las", x, y, z, psid=p, t=t)
    r = s.qc_delivery(str(f), spec={"max_swath_rmsd_m": 1.0})
    assert not r["franjas"]["evaluable"] and "una sola franja" in r["franjas"]["motivo"]
    row = r["veredicto"]["requisitos"][0]
    assert row["estado"] == "NO EVALUABLE" and r["veredicto"]["global"] == "NO EVALUABLE"


# ------------------------------------------------------------------------------------------------ criterio 8: equivalencia

def test_four_adjacent_files_equal_one(tmp_path):
    x, y, z, p, nr, t = swath_cloud(shift=0.03, size=80.0)
    one = s.qc_delivery(str(write_las(tmp_path / "uno" / "t.las", x, y, z, psid=p, t=t)), void_cell_m=1.0)
    d = tmp_path / "cuatro"
    for i in (0, 1):
        for j in (0, 1):
            m = ((x - X0 >= 40) == bool(i)) & ((y - Y0 >= 40) == bool(j))
            write_las(d / f"q{i}{j}.las", x[m], y[m], z[m], psid=p[m], t=t[m])
    four = s.qc_delivery(str(d), void_cell_m=1.0)
    for k in ("media_pts_m2", "p05_pts_m2", "p50_pts_m2", "p95_pts_m2", "bruta_media_pts_m2"):
        assert four["densidad"][k] == pytest.approx(one["densidad"][k], abs=1e-9)
    assert four["franjas"]["n_celdas_lisas"] == one["franjas"]["n_celdas_lisas"]
    for k in ("media_m", "rmsd_m", "p95_abs_m"):
        assert four["franjas"][k] == pytest.approx(one["franjas"][k], abs=1e-9)
    assert four["huecos"]["n"] == one["huecos"]["n"] and four["entrega"]["archivos"] == 4
    assert four["retornos_por_pulso"]["pulsos"] == one["retornos_por_pulso"]["pulsos"]   # un pulso no se parte entre archivos


# ------------------------------------------------------------------------------------------------ criterio 2 y E2

def patch(path: Path, offset: int, fmt: str, value) -> None:
    b = bytearray(path.read_bytes())
    struct.pack_into(fmt, b, offset, value)
    path.write_bytes(bytes(b))


def test_inventory_and_validity_counts(tmp_path):
    x, y = grid(20, 20, 1.0)
    n = len(x)
    rn, nr = np.ones(n), np.ones(n)
    rn[0], nr[0] = 2, 1                                                                  # return_number > number_of_returns
    rn[1] = 0
    nr[2] = 0
    cls = np.full(n, 2)
    cls[3] = 0
    psid = np.ones(n)
    psid[4] = 0
    # dos que repiten posición y tiempo; uno que repite solo la posición
    xs, ys = np.r_[x, x[10], x[11]], np.r_[y, y[10], y[11]]
    t = np.arange(n + 2, dtype=float)
    t[n] = t[10]
    f = write_las(tmp_path / "v.las", xs, ys, rn=np.r_[rn, 1, 1], nr=np.r_[nr, 1, 1], cls=np.r_[cls, 2, 2], psid=np.r_[psid, 1, 1], t=t)
    r = s.qc_delivery(str(f))
    a = full(r)["archivos"][0]
    assert (a["version"], a["formato_punto"], a["puntos_cabecera"], a["puntos_leidos"]) == ("1.4", 6, n + 2, n + 2)
    # return_number > number_of_returns: el punto 0 (2 > 1) y el punto 2 (1 > 0)
    assert a["return_number_mayor_que_number_of_returns"] == 2 and a["return_number_cero"] == 1 and a["number_of_returns_cero"] == 1
    assert a["puntos_clase_0"] == 1 and a["puntos_point_source_id_0"] == 1
    assert a["duplicados_xyz"] == 2 and a["duplicados_xyz_tiempo"] == 1
    assert a["bit_wkt"] is True and a["crs"] == "EPSG:9377"
    assert any("2 puntos repiten la posición" in w for w in r["warnings"])
    assert out_file(r, "archivos_csv").read_text(encoding="utf-8").splitlines()[0].startswith("archivo,tamano_bytes,version")


def test_header_defects_do_not_stop_the_delivery(tmp_path):
    x, y = grid(20, 20, 1.0)
    bad = write_las(tmp_path / "e" / "a.las", x, y)
    patch(bad, 179, "<d", float(x.max() - 5))                                            # max X de la cabecera, menor que los datos
    r = s.qc_delivery(str(bad))
    a = full(r)["archivos"][0]
    assert a["puntos_fuera_de_extension"] > 0 and any("fuera de la extensión" in d for d in a["defectos"])
    more = write_las(tmp_path / "f" / "b.las", x, y)
    patch(more, 247, "<Q", len(x) - 3)                                                   # la cabecera declara menos puntos que el archivo
    r = s.qc_delivery(str(more))
    assert any("la cabecera declara" in w for w in r["warnings"]) and not r["entrega"]["lectura_completa"]


def test_unreadable_and_truncated_files(tmp_path):
    x, y = grid(40, 40, 0.5)
    d = tmp_path / "ent"
    write_las(d / "bueno.las", x, y)
    (d / "basura.las").write_bytes(b"esto no es un LAS" * 100)
    r = s.qc_delivery(str(d), spec={"min_density_pts_m2": 1.0, "density_basis": "primeros_retornos"})
    assert any("basura.las" in w and "ilegible" in w for w in r["warnings"]) and r["entrega"]["archivos"] == 2
    row = r["veredicto"]["requisitos"][0]
    assert row["estado"] == "NO EVALUABLE" and "basura.las" in row["motivo"]
    t = write_las(tmp_path / "t" / "corto.las", x, y)
    t.write_bytes(t.read_bytes()[:-3000])
    r = s.qc_delivery(str(t), spec={"min_density_pts_m2": 1e6, "density_basis": "primeros_retornos", "min_las_version": "1.4"})
    assert not r["entrega"]["lectura_completa"] and 0 < r["entrega"]["puntos"] <= len(x)
    states = {q["requisito"]: q for q in r["veredicto"]["requisitos"]}
    assert states["min_density_pts_m2"]["estado"] == "NO CUMPLE" and "corto.las" in states["min_density_pts_m2"]["motivo"]
    assert states["min_las_version"]["estado"] == "CUMPLE"                               # la cabecera sí se pudo leer


def test_crs_rules(tmp_path):
    x, y = grid(20, 20, 1.0)
    d = tmp_path / "dist"
    write_las(d / "a.las", x, y)
    write_las(d / "b.las", x + 20, y, crs="EPSG:3116")
    with pytest.raises(ToolError, match="CRS distintos"):
        s.qc_delivery(str(d))
    geo = write_las(tmp_path / "g" / "g.las", -74 + (x - X0) * 1e-5, 4 + (y - Y0) * 1e-5, crs="EPSG:4686")
    with pytest.raises(ToolError, match="geográficas"):
        s.qc_delivery(str(geo))
    none = write_las(tmp_path / "n" / "n.las", x, y, crs=None)
    with pytest.raises(ToolError, match="declara CRS"):
        s.qc_delivery(str(none))
    r = s.qc_delivery(str(none), allow_unknown_crs=True)
    with rasterio.open(out_file(r, "densidad_tif")) as ds:
        assert ds.crs is None
    # uno sin CRS junto a otro con CRS: sigue con el defecto; required_crs no cumple
    m = tmp_path / "mix"
    write_las(m / "a.las", x, y)
    write_las(m / "b.las", x + 20, y, crs=None)
    r = s.qc_delivery(str(m), spec={"required_crs": "EPSG:9377"})
    assert any("b.las" in w and "sin CRS" in w for w in r["warnings"])
    assert r["veredicto"]["requisitos"][0]["estado"] == "NO CUMPLE"
    # lejos de los demás: puede estar en otro sistema
    f = tmp_path / "far"
    write_las(f / "a.las", x, y)
    write_las(f / "b.las", x + 5000, y, crs=None)
    with pytest.raises(ToolError, match="queda lejos"):
        s.qc_delivery(str(f))


def test_legacy_point_format(tmp_path):
    x, y = grid(20, 20, 1.0)
    f = write_las(tmp_path / "l.las", x, y, version="1.2", fmt=1, crs=None)
    r = s.qc_delivery(str(f), allow_unknown_crs=True)
    assert r["densidad"]["media_pts_m2"] == 1.0 and full(r)["archivos"][0]["puntos_overlap"] == 0


# ------------------------------------------------------------------------------------------------ E3 y E4

def test_pulses_closed_form_and_never_a_verdict(tmp_path):
    x = X0 + np.arange(12) * 3.0
    y = np.full(12, Y0 + 5.0)
    #                completo 2/2       falta el 2/2   repetido    n distinto     completo 1/1
    t = np.array([1, 1, 2, 3, 3, 4, 4, 5, 6, 6, 7, 8], float)
    rn = np.array([1, 2, 1, 1, 1, 1, 2, 1, 1, 2, 1, 1])
    nr = np.array([2, 2, 2, 2, 2, 2, 3, 1, 2, 2, 1, 1])
    f = write_las(tmp_path / "p.las", x, y, rn=rn, nr=nr, t=t)
    r = s.qc_delivery(str(f), spec={"min_las_version": "1.4"})
    p = r["retornos_por_pulso"]
    assert (p["pulsos"], p["con_retorno_repetido"], p["con_n_distinto"], p["faltan_retornos"]) == (8, 1, 1, 2)
    assert p["completos"] == 5 and p["pct_incompletos"] == pytest.approx(37.5) and "sin veredicto" in p["nota"]
    assert r["veredicto"]["global"] == "CUMPLE"                                          # los incompletos no cambian el veredicto


def test_anps_and_regularity_closed_form(tmp_path):
    x, y = grid(200, 200, 0.5)
    t = (y - Y0) / 70
    r = s.qc_delivery(str(write_las(tmp_path / "a.las", x, y, t=t)))
    q = r["regularidad"][0]
    assert q["evaluable"] and q["anps_m"] == pytest.approx(0.5, abs=0.005) and q["regularidad_pct"] == pytest.approx(100.0)
    assert abs(q["eje_vuelo"][1]) == pytest.approx(1.0, abs=1e-6)


def test_regularity_uses_first_returns_only(tmp_path):
    x, y = grid(200, 200, 0.5)
    t = (y - Y0) / 70
    gap = (x - X0 >= 90) & (x - X0 < 110)                                               # la banda solo tiene segundos retornos
    rn = np.where(gap, 2, 1)
    r = s.qc_delivery(str(write_las(tmp_path / "b.las", x, y, rn=rn, nr=np.full(len(x), 2), t=t)), spec={"min_regularity_pct": 95.0})
    q = r["regularidad"][0]
    # centro útil: el 95 % central de 180 m con puntos (de 4,5 a 195,5 m); la banda de 20 m vacía cuenta como no ocupada
    assert q["regularidad_pct"] == pytest.approx(100 * (191 - 20) / 191, abs=1.0)
    row = r["veredicto"]["requisitos"][0]
    assert row["requisito"] == "min_regularity_pct" and row["estado"] == "NO CUMPLE"


# ------------------------------------------------------------------------------------------------ criterio 7

def fake(**kw) -> dict:
    """Medidas para probar el veredicto rama por rama."""
    M = {"incompletos": [], "densidad": {"lecturas": {"primeros_retornos_pts_m2": 5.0, "suelo_pts_m2": 2.0, "todos_pts_m2": 9.0}},
         "huecos": {"mayor_m2": 100.0}, "franjas": {"evaluable": True, "rmsd_m": 0.02, "media_m": -0.01, "motivo": ""},
         "clases": {"1": 10, "2": 20}, "con_aoi": True, "crs": "EPSG:9377", "pct_celdas_cumplen": lambda basis, v: 90.0,
         "regularidad": [{"franja": 1, "evaluable": True, "regularidad_pct": 95.0}],
         "inventario": [{"archivo": "a.las", "legible": True, "version": "1.4", "formato_punto": 6, "_crs": CRS.from_epsg(9377)}]}
    M.update(kw)
    return M


B = {"density_basis": "primeros_retornos"}


@pytest.mark.parametrize("spec,estado", [
    ({"min_density_pts_m2": 5.0, **B}, "CUMPLE"), ({"min_density_pts_m2": 5.0000001, **B}, "NO CUMPLE"),
    ({"min_density_pts_m2": 2.0, "density_basis": "suelo"}, "CUMPLE"), ({"min_density_pts_m2": 2.1, "density_basis": "suelo"}, "NO CUMPLE"),
    ({"min_density_pts_m2": 4.0, "min_density_pass_pct": 90.0, **B}, "CUMPLE"), ({"min_density_pts_m2": 4.0, "min_density_pass_pct": 90.1, **B}, "NO CUMPLE"),
    ({"max_void_area_m2": 100.0}, "CUMPLE"), ({"max_void_area_m2": 99.9}, "NO CUMPLE"),
    ({"max_swath_rmsd_m": 0.02}, "CUMPLE"), ({"max_swath_rmsd_m": 0.0199}, "NO CUMPLE"),
    ({"max_swath_abs_mean_m": 0.01}, "CUMPLE"), ({"max_swath_abs_mean_m": 0.0099}, "NO CUMPLE"),
    ({"min_regularity_pct": 95.0}, "CUMPLE"), ({"min_regularity_pct": 95.1}, "NO CUMPLE"),
    ({"required_classes": [1, 2]}, "CUMPLE"), ({"required_classes": [1, 6]}, "NO CUMPLE"),
    ({"allowed_classes": [1, 2, 7]}, "CUMPLE"), ({"allowed_classes": [1]}, "NO CUMPLE"),
    ({"required_crs": "EPSG:9377"}, "CUMPLE"), ({"required_crs": "EPSG:3116"}, "NO CUMPLE"),
    ({"min_las_version": "1.4"}, "CUMPLE"), ({"min_las_version": "1.5"}, "NO CUMPLE"),
    ({"required_point_formats": [6, 8]}, "CUMPLE"), ({"required_point_formats": [8]}, "NO CUMPLE"),
])
def test_verdict_each_branch(spec, estado):
    v = qc.evaluate(qc.check_spec(spec), fake())
    assert [r["estado"] for r in v["requisitos"]] == [estado] and v["global"] == estado
    assert all(k in v["requisitos"][0] for k in ("requisito", "exigido", "medido", "estado", "motivo"))


def test_global_verdict_logic():
    spec = qc.check_spec({"max_void_area_m2": 200.0, "max_swath_rmsd_m": 1.0})
    no_fr = {"evaluable": False, "motivo": "una sola franja"}
    assert qc.evaluate(spec, fake())["global"] == "CUMPLE"
    assert qc.evaluate(spec, fake(franjas=no_fr))["global"] == "NO EVALUABLE"                # nunca cuenta como cumplido
    bad = qc.check_spec({"max_void_area_m2": 1.0, "max_swath_rmsd_m": 1.0})
    assert qc.evaluate(bad, fake(franjas=no_fr))["global"] == "NO CUMPLE"
    assert qc.evaluate(None, fake()) == {"global": "sin especificación: solo mediciones", "requisitos": []}


def test_regularity_not_evaluable_is_not_compliance():
    spec = qc.check_spec({"min_regularity_pct": 90.0})
    regs = [{"franja": 1, "evaluable": True, "regularidad_pct": 95.0}, {"franja": 2, "evaluable": False, "motivo": "sin eje"}]
    assert qc.evaluate(spec, fake(regularidad=regs))["global"] == "NO EVALUABLE"


@pytest.mark.parametrize("spec,msg", [
    ({"min_densidad": 3}, "claves desconocidas: min_densidad"), ({"min_density_pts_m2": 3}, "density_basis"),
    ({"min_density_pts_m2": 3, "density_basis": "terreno"}, "density_basis debe ser"), ({"density_basis": "suelo"}, "necesita min_density_pts_m2"),
    ({"min_density_pass_pct": 90}, "necesita min_density_pts_m2"), ({"max_void_area_m2": -1}, "≥ 0"), ({"min_las_version": "uno"}, "Versión LAS"),
])
def test_invalid_spec(spec, msg):
    with pytest.raises(ToolError, match=msg):
        qc.check_spec(spec)


# ------------------------------------------------------------------------------------------------ criterio 9 y salidas

def test_outputs_and_report(tmp_path):
    x, y, z, p, nr, t = swath_cloud(shift=0.02)
    f = write_las(tmp_path / "e.las", x, y, z, psid=p, t=t)
    before = f.read_bytes()
    r = s.qc_delivery(str(f), aoi=f"POLYGON(({X0} {Y0},{X0 + 60} {Y0},{X0 + 60} {Y0 + 60},{X0} {Y0 + 60},{X0} {Y0}))",
                      spec={"max_swath_rmsd_m": 0.01, "min_density_pts_m2": 1.0, "density_basis": "todos"})
    assert f.read_bytes() == before                                                      # la entrega no se modifica
    for k, suf in (("json", "_qc.json"), ("txt", "_qc.txt"), ("archivos_csv", "_qc_archivos.csv"), ("densidad_tif", "_qc_densidad.tif"),
                   ("huecos_gpkg", "_qc_huecos.gpkg"), ("franjas_tif", "_qc_franjas.tif")):
        assert out_file(r, k).exists() and out_file(r, k).name.endswith(suf)
    assert not list((tmp_path / "topo_out").glob("qc_*"))                                # sin temporales
    for k in ("densidad_tif", "franjas_tif"):
        with rasterio.open(out_file(r, k)) as d:
            assert d.crs.to_epsg() == 9377
    assert "NO CUMPLE" in out_file(r, "txt").read_text(encoding="utf-8")
    rep = s.make_report(str(tmp_path))
    h = Path(rep["html"]).read_text(encoding="utf-8")
    assert "qc_delivery" in h and "max_swath_rmsd_m" in h and "NO CUMPLE" in h
    log = [json.loads(q) for q in (tmp_path / "topo_out" / "jobs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert log[0]["tool"] == "qc_delivery" and len(log[0]["outputs_meta"]) == 6


# ------------------------------------------------------------------------------------------------ O1, O2 y O3 de la DT

def test_las_cut_mid_record_reads_the_complete_records(tmp_path):
    x, y = grid(40, 40, 0.5)
    f = write_las(tmp_path / "m" / "a.las", x, y)
    with laspy.open(f) as r_:
        off, size = r_.header.offset_to_point_data, r_.header.point_format.size
    keep = 3000
    f.write_bytes(f.read_bytes()[:off + keep * size + size // 2])                       # corte a mitad de un registro
    r = s.qc_delivery(str(f))                                                            # un solo archivo: sin ToolError
    assert r["entrega"]["puntos"] == keep and not r["entrega"]["lectura_completa"]
    assert any("truncado" in w and f"{keep} registros" in w for w in r["warnings"])


def test_truncated_laz_reads_the_complete_chunks(tmp_path):
    g = np.random.default_rng(2)
    n = 120_000
    x, y = X0 + g.random(n) * 100, Y0 + g.random(n) * 100
    f = write_las(tmp_path / "z" / "a.laz", x, y)
    f.write_bytes(f.read_bytes()[: f.stat().st_size // 2])
    r = s.qc_delivery(str(f))
    got = r["entrega"]["puntos"]
    assert 0 < got < n and got % 10_000 == 0 and not r["entrega"]["lectura_completa"]  # los bloques completos
    assert any("truncado o dañado" in w and f"leer {got} puntos" in w for w in r["warnings"])


@pytest.mark.parametrize("how", ["clase12", "bit"])
def test_overlap_points_cover_a_void(tmp_path, how):
    """O2: un hueco de la franja A cubierto solo por el solape de la franja B no es hueco; la densidad sí lo excluye."""
    x, y = grid(keep=hole(40, 40))
    hx, hy = grid(keep=lambda u, v: ~hole(40, 40)(u, v))
    n = len(hx)
    cls = np.full(n, 12 if how == "clase12" else 1)
    ov = np.zeros(n) if how == "clase12" else np.ones(n)
    f = write_las(tmp_path / "o.las", np.r_[x, hx], np.r_[y, hy], cls=np.r_[np.full(len(x), 1), cls],
                  psid=np.r_[np.ones(len(x)), np.full(n, 2)], overlap=np.r_[np.zeros(len(x)), ov])
    r = s.qc_delivery(str(f), aoi=SQUARE, void_cell_m=1.0)
    assert r["huecos"]["n"] == 0 and r["huecos"]["cobertura_pct"] == 100.0
    assert r["densidad"]["min_pts_m2"] == 0.0                                            # la densidad no cuenta el solape


def oblique(az_deg: float, n=120_000, length=300.0, width=60.0, seed=3):
    g = np.random.default_rng(seed)
    a = math.radians(az_deg)
    ux, uy = math.sin(a), math.cos(a)
    u, v = g.random(n) * length, (g.random(n) - 0.5) * width
    x, y = X0 + 200 + u * ux - v * uy, Y0 + 200 + u * uy + v * ux
    return x, y, u / 50.0


def test_flight_azimuth_is_reported_and_can_be_fixed(tmp_path):
    x, y, t = oblique(30.0)
    f = write_las(tmp_path / "ob.las", x, y, t=t)
    r = s.qc_delivery(str(f))
    q = r["regularidad"][0]
    assert q["azimut_vuelo_deg"] == pytest.approx(30.0, abs=0.5) and q["eje_origen"].startswith("eje estimado del tiempo GPS")
    assert any("eje estimado del tiempo GPS; puede sesgarse en teselas recortadas" in w for w in r["warnings"])
    assert q["ancho_centro_util_m"] == pytest.approx(57.0, abs=1.0)                     # 95 % central de 60 m
    r2 = s.qc_delivery(str(f), flight_azimuth_deg={"1": 0.0})                           # otro marco: el norte
    q2 = r2["regularidad"][0]
    assert q2["azimut_vuelo_deg"] == pytest.approx(0.0, abs=1e-9) and q2["eje_origen"] == "indicado por el usuario (flight_azimuth_deg)"
    assert q2["ancho_centro_util_m"] > q["ancho_centro_util_m"] + 50                    # la franja oblicua, vista desde el norte, es ancha
    assert not any("eje estimado" in w for w in r2["warnings"])
    with pytest.raises(ToolError, match="flight_azimuth_deg"):
        s.qc_delivery(str(f), flight_azimuth_deg={"uno": 0.0})

