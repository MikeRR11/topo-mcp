"""H52 paso 2: rasante, sección típica, chaflanes, áreas de corte y relleno, volumen por áreas extremas e incertidumbre.
Casos cerrados de los criterios de la DT; sin grade_line no cambia nada."""

from __future__ import annotations

import csv
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from topo_mcp import env  # noqa: E402

env.configure()
import numpy as np  # noqa: E402
import pytest  # noqa: E402
from osgeo import gdal, ogr  # noqa: E402

from topo_mcp import design as dsg  # noqa: E402
from topo_mcp import sections as sec  # noqa: E402
from topo_mcp import server as s  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_h49_2 import all_of, first, parse  # noqa: E402
from test_h52 import X0, Y0, write_dtm  # noqa: E402

XA = X0 + 60.0                                             # eje hacia el norte: la derecha es +x (este)
AXIS = [[XA, Y0 + 10.0], [XA, Y0 + 110.0]]                 # 100 m, abscisas 0 a 100
TOL = 1e-9


def flat(v):
    return lambda x, y: np.full_like(x, v)


def tpl(b=5.0, cf=0.0, mc=1.0, mf=1.5):
    return {"half_width_m": b, "crossfall_pct": cf, "cut_slope_h": mc, "fill_slope_h": mf}


def run(dtm: Path, grade, template=None, axis=AXIS, **kw) -> dict:
    return json.loads(s.cross_sections(str(dtm), axis, grade_line=grade, template=template, **kw)[1])


def rows(path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def num(r, k) -> float:
    return float(r[k])


# ------------------------------------------------------------------------------------------------ criterio 2

def test_cut_and_fill_on_flat_ground(tmp_path):
    dtm = write_dtm(tmp_path / "llano.tif", flat(100.0))
    r = run(dtm, [[0, 98], [100, 98]], tpl(cf=2.0, mc=1.0))
    for a in rows(r["areas_csv"]):
        assert abs(num(a, "area_corte_m2") - 24.91) <= TOL and num(a, "area_relleno_m2") == 0.0
        assert abs(num(a, "chaflan_izq_desplazamiento_m") + 7.1) <= TOL
        assert abs(num(a, "chaflan_der_desplazamiento_m") - 7.1) <= TOL
        assert abs(num(a, "ancho_corte_m") - 14.2) <= TOL and num(a, "ancho_relleno_m") == 0.0
        assert a["talud_izq"] == a["talud_der"] == "corte" and a["completa"] == "si"
        assert abs(num(a, "chaflan_der_cota_m") - 100.0) <= TOL
    r = run(dtm, [[0, 103], [100, 103]], tpl(cf=0.0, mf=1.5))
    for a in rows(r["areas_csv"]):
        assert abs(num(a, "area_relleno_m2") - 43.5) <= TOL and num(a, "area_corte_m2") == 0.0
        assert abs(num(a, "chaflan_izq_desplazamiento_m") + 9.5) <= TOL
        assert abs(num(a, "chaflan_der_desplazamiento_m") - 9.5) <= TOL
        assert abs(num(a, "ancho_relleno_m") - 19.0) <= TOL


# ------------------------------------------------------------------------------------------------ criterio 3

def test_mixed_section(tmp_path):
    dtm = write_dtm(tmp_path / "ladera.tif", lambda x, y: 100.0 + 0.2 * (x - XA))
    r = run(dtm, [[0, 100], [100, 100]], tpl(cf=0.0, mc=1.0, mf=1.5))
    for a in rows(r["areas_csv"]):
        assert abs(num(a, "area_corte_m2") - 3.125) <= TOL
        assert abs(num(a, "area_relleno_m2") - 25 / 7) <= TOL
        assert abs(num(a, "chaflan_der_desplazamiento_m") - 6.25) <= TOL
        assert abs(num(a, "chaflan_izq_desplazamiento_m") + 50 / 7) <= TOL
        assert abs(num(a, "ancho_corte_m") - 6.25) <= TOL and abs(num(a, "ancho_relleno_m") - 50 / 7) <= TOL
        assert a["talud_izq"] == "relleno" and a["talud_der"] == "corte"


def test_chamfer_is_first_intersection(tmp_path):
    """Un cerro triangular de 12 a 20 m del eje (cima de 112 en 16 m) vuelve a cortar el talud dos veces (14,45 y
    16,775 m): el chaflán es el primer corte (7,1 m), no el último."""
    dtm = write_dtm(tmp_path / "cerro.tif",
                    lambda x, y: 100.0 + 3.0 * np.clip(4.0 - np.abs(np.abs(x - XA) - 16.0), 0, None))
    r = run(dtm, [[0, 98], [100, 98]], tpl(cf=2.0, mc=1.0))
    for a in rows(r["areas_csv"]):
        assert abs(num(a, "chaflan_der_desplazamiento_m") - 7.1) <= TOL
        assert abs(num(a, "chaflan_izq_desplazamiento_m") + 7.1) <= TOL
        assert abs(num(a, "area_corte_m2") - 24.91) <= TOL


# ------------------------------------------------------------------------------------------------ criterios 4 y 6

def test_end_area_volume_and_conservative_u(tmp_path):
    dtm = write_dtm(tmp_path / "llano.tif", flat(100.0))
    r = run(dtm, [[0, 99], [100, 97]], tpl(cf=0.0, mc=1.0), interval_m=20, sigma_z_m=0.10)
    h = 1 + 0.02 * np.arange(0, 101, 20)
    areas = [num(a, "area_corte_m2") for a in rows(r["areas_csv"])]
    assert np.allclose(areas, h * (10 + h), atol=TOL, rtol=0)
    vol = rows(r["volumes_csv"])
    assert len(vol) == 5 and abs(num(vol[-1], "acum_corte_m3") - 2436.0) <= 2436.0 * TOL
    assert abs(r["volumes"]["cut_m3"] - 2436.0) <= 2436.0 * TOL and r["volumes"]["fill_m3"] == 0.0
    assert abs(r["volumes"]["net_m3"] - 2436.0) <= 2436.0 * TOL
    u = r["incertidumbre"]
    assert abs(u["corte"]["u_m3"] - 140.0) <= 140.0 * TOL           # 0,10 × Σ Δs̄·(10 + 2h) = 0,10 × 1400
    assert abs(u["corte"]["area_ponderada_m2"] - 1400.0) <= 1400.0 * TOL
    assert abs(u["corte"]["U95_m3"] - 1.96 * 140.0) <= 140.0 * TOL and u["relleno"]["u_m3"] == 0.0
    assert all(q["u_corte_m3"] for q in vol)


# ------------------------------------------------------------------------------------------------ criterio 5

def test_grade_line_vertical_curve(tmp_path):
    g = dsg.load_grade([[0, 85], [500, 100, 120], [1000, 90]], 0.0, 1000.0)
    assert abs(g(440.0)[0] - 98.2) <= TOL and abs(g(560.0)[0] - 98.8) <= TOL
    assert abs(g(500.0)[0] - 99.25) <= TOL and abs(g(500.0)[0] - (100 + (-0.02 - 0.03) * 120 / 8)) <= TOL
    for st in (0.0, 100.0, 439.9, 470.0, 523.4, 559.99, 800.0, 1000.0):
        if 440 <= st <= 560:
            t = st - 440
            want = 98.2 + 0.03 * t + (-0.05) / 240 * t * t
        else:
            want = 85 + 0.03 * st if st < 500 else 100 - 0.02 * (st - 500)
        assert abs(g(st)[0] - want) <= TOL, st
    # las secciones y el perfil usan la misma rasante en la misma abscisa
    dtm = write_dtm(tmp_path / "llano.tif", flat(100.0))
    c = sec.compute(dtm, np.array(AXIS), 20.0, 20.0, 20.0, None, 0.0, True, False, ",")
    d = dsg.apply(c, dsg.load_grade([[0, 97], [50, 99, 30], [100, 98]], 0.0, 100.0), None, False)
    ps = c["profile"]["station"]
    for i, st in enumerate(c["station"]):
        k = int(np.flatnonzero(ps == st)[0])
        assert abs(d["zr"][i] - d["zr_profile"][k]) <= 1e-12


# ------------------------------------------------------------------------------------------------ criterio 7 (propia)

def _w_case(tmp_path):
    dtm = write_dtm(tmp_path / "ondulado.tif", lambda x, y: 100.0 + 0.15 * (x - XA) + 0.6 * np.sin((y - Y0) / 13.0))
    axis = [[XA, Y0 + 10.0], [XA, Y0 + 55.0], [XA + 20.0, Y0 + 100.0]]
    return dtm, axis


def test_uncertainty_json_matches_formula_on_W(tmp_path):
    dtm, axis = _w_case(tmp_path)
    me, sd, n = 0.02, 0.05, 30
    j = tmp_path / "exactitud.json"
    j.write_text(json.dumps({"mdt": str(dtm), "NVA": {"usados": {"n": n, "error_medio_cm": me * 100,
                                                                 "desv_tipica_cm": sd * 100}, "veredicto": "APROBADO"}}),
                 encoding="utf-8")
    grade = [[0, 99.5], [104.0, 101.0]]
    t = tpl(cf=2.0, mc=1.0, mf=1.5)
    c = sec.compute(dtm, np.array(axis), 20.0, 20.0, 20.0, None, 0.0, True, False, ",")
    d = dsg.apply(c, dsg.load_grade(grade, 0.0, c["axis"].length), t, False)
    W = dsg.weight_rasters(c, d, dtm)["W"]
    ub = math.sqrt(me ** 2 + sd ** 2 / n)
    for L in (0.0, 2.0, 15.0):
        r = run(dtm, grade, t, axis=axis, accuracy_json=str(j), correlation_length_m=L)["incertidumbre"]
        for name, Wx in (("corte", W["cut"]), ("relleno", W["fill"]), ("neto", W["cut"] + W["fill"])):
            rr, cc = np.nonzero(Wx)
            w = Wx[rr, cc]
            dd = np.hypot((rr[:, None] - rr[None, :]) * 0.5, (cc[:, None] - cc[None, :]) * 0.5)
            rho = (dd == 0).astype(float) if L == 0 else np.where(dd < L, 1 - 1.5 * dd / L + 0.5 * (dd / L) ** 3, 0.0)
            u = math.sqrt((w.sum() * ub) ** 2 + sd ** 2 * float(w @ rho @ w))
            assert abs(r[name]["u_m3"] - u) <= 1e-9 * u, (L, name)
            uinf = w.sum() * math.sqrt(ub ** 2 + sd ** 2)
            assert abs(r[name]["cotas"]["Linf"]["u_m3"] - uinf) <= 1e-9 * uinf
    assert r["fuentes"]["diseno"]["tratamiento"].startswith("de diseño")


# ------------------------------------------------------------------------------------------------ criterio 8

def test_linearization_shift_1mm(tmp_path):
    f = lambda x, y: 100.0 + 0.15 * (x - XA) + 0.6 * np.sin((y - Y0) / 13.0)  # noqa: E731
    _, axis = _w_case(tmp_path)
    grade, t = [[0, 99.5], [104.0, 101.0]], tpl(cf=2.0, mc=1.0, mf=1.5)
    a = run(write_dtm(tmp_path / "a.tif", f), grade, t, axis=axis, sigma_z_m=0.1)
    b = run(write_dtm(tmp_path / "b.tif", lambda x, y: f(x, y) + 0.001), grade, t, axis=axis, sigma_z_m=0.1)
    wc, wf = a["incertidumbre"]["corte"]["area_ponderada_m2"], a["incertidumbre"]["relleno"]["area_ponderada_m2"]
    assert wc > 100 and wf > 100                                    # hay corte y relleno
    dvc = (b["volumes"]["cut_m3"] - a["volumes"]["cut_m3"]) / 0.001
    dvf = (b["volumes"]["fill_m3"] - a["volumes"]["fill_m3"]) / 0.001
    assert abs(dvc / wc - 1) <= 1e-3 and abs(dvf / -wf - 1) <= 1e-3


# ------------------------------------------------------------------------------------------------ criterio 9

def test_incomplete_sections(tmp_path):
    dtm = write_dtm(tmp_path / "llano.tif", flat(100.0))
    grade, t = [[0, 99], [100, 97]], tpl(cf=0.0, mc=1.0)        # chaflán a 5 + h, h = 1 + 0,02·s
    with pytest.raises(ToolError, match=r"2 secciones incompletas: K0\+080 .*K0\+100 .*Amplía left_m o right_m"):
        run(dtm, grade, t, right_m=7.5)
    r = run(dtm, grade, t, right_m=7.5, allow_partial=True)
    assert r["sections_complete"] == 4 and r["sections_incomplete"] == 2
    assert [e["abscisa"] for e in r["sections_excluded"]] == ["K0+080", "K0+100"]
    assert "fuera del ancho" in r["sections_excluded"][0]["motivo"]
    assert r["segments_without_volume"] == ["K0+060 – K0+080", "K0+080 – K0+100"]
    h = 1 + 0.02 * np.arange(0, 61, 20)
    A = h * (10 + h)
    assert abs(r["volumes"]["cut_m3"] - 20 * (A[:-1] + A[1:]).sum() / 2) <= 1e-6
    assert any("excluidas" in w for w in r["warnings"])
    # hueco sin dato entre los chaflanes en la sección K0+040
    hole = write_dtm(tmp_path / "hueco.tif", flat(100.0),
                     valid=lambda x, y: ~((np.abs(x - XA - 3) < 1.0) & (np.abs(y - Y0 - 50) < 1.0)))
    with pytest.raises(ToolError, match=r"K0\+040 \(derecha: hueco|K0\+040 \(hueco"):
        run(hole, [[0, 98], [100, 98]], tpl(cf=2.0))


def test_input_errors(tmp_path):
    dtm = write_dtm(tmp_path / "llano.tif", flat(100.0))
    t = tpl()
    cases = [
        (dict(grade=[[10, 98], [100, 98]]), "no cubre el eje"),
        (dict(grade=[[0, 98], [100, 98], [100, 99]]), "crecientes"),
        (dict(grade=[[0, 98, 10], [100, 98]]), "primer y el último PIV"),
        (dict(grade=[[0, 98], [100, 98, 10]]), "primer y el último PIV"),
        (dict(grade=[[0, 98], [40, 99, 40], [60, 98, 40], [100, 98]]), "se solapan"),
        (dict(grade=[[0, 98]]), "al menos dos PIV"),
        (dict(grade=[[0, 98], [100, 98]], template={k: v for k, v in t.items() if k != "fill_slope_h"}), "faltan fill_slope_h"),
        (dict(grade=[[0, 98], [100, 98]], template={**t, "cut_slope_h": 0}), "cut_slope_h debe ser > 0"),
        (dict(grade=[[0, 98], [100, 98]], template={**t, "half_width_m": -1}), "half_width_m debe ser > 0"),
        (dict(grade=[[0, 98], [100, 98]], template={**t, "crossfall_pct": -2}), "crossfall_pct debe ser ≥ 0"),
        (dict(grade=[[0, 98], [100, 98]], template={**t, "talud": 1}), "sobran talud"),
        (dict(grade=None, template=t), "template necesita grade_line"),
        (dict(grade=[[0, 98], [100, 98]], sigma_z_m=0.1), "necesitan template"),
        (dict(grade=[[0, 98], [100, 98]], template=t, sigma_z_m=0.1, correlation_length_m=5.0), "se desconoce qué parte"),
        (dict(grade=[[0, 98], [100, 98]], template=t, sigma_z_m=-0.1), "≥ 0"),
    ]
    for kw, msg in cases:
        g = kw.pop("grade")
        with pytest.raises(ToolError, match=msg):
            run(dtm, g, kw.pop("template", None), **kw)
    j = tmp_path / "e.json"
    j.write_text(json.dumps({"mdt": str(dtm), "NVA": {"usados": {"n": 10, "error_medio_cm": 1, "desv_tipica_cm": 5}}}),
                 encoding="utf-8")
    with pytest.raises(ToolError, match="a la vez"):
        run(dtm, [[0, 98], [100, 98]], t, sigma_z_m=0.1, accuracy_json=str(j))
    with pytest.raises(ToolError, match="≥ 0"):
        run(dtm, [[0, 98], [100, 98]], t, accuracy_json=str(j), correlation_length_m=-1.0)
    # CSV de rasante
    gcsv = tmp_path / "rasante.csv"
    gcsv.write_text("abscisa_m,cota,lv_m\n0,98,\n50,99,20\n100,98,\n", encoding="utf-8")
    r = run(dtm, str(gcsv), t)
    assert r["grade_line"]["piv"][1]["lv_m"] == 20.0 and abs(r["grade_line"]["piv"][1]["cota_en_piv"] - (99 - 0.04 * 20 / 8)) <= TOL
    bad = tmp_path / "mal.csv"
    bad.write_text("s,z\n0,98\n100,98\n", encoding="utf-8")
    with pytest.raises(ToolError, match="abscisa_m y cota"):
        run(dtm, str(bad), t)


# ------------------------------------------------------------------------------------------------ criterios 1, 10 y 12

def test_no_grade_nothing_new_and_grade_only(tmp_path):
    dtm = write_dtm(tmp_path / "llano.tif", flat(100.0))
    r = json.loads(s.cross_sections(str(dtm), AXIS)[1])
    for k in ("grade_line", "areas_csv", "volumes_csv", "volumes", "incertidumbre", "design_polylines"):
        assert k not in r
    p = parse(Path(r["dxf"]))
    assert "SECCION_DISENO" not in {first(rec, 2) for rec in p["tables"]["LAYER"]}
    assert "cota_rasante_m" not in rows(r["profile_csv"])[0]
    g = run(dtm, [[0, 98], [100, 99]])
    assert "areas_csv" not in g and "sin template" in g["grade_line"]["nota"]
    pr = rows(g["profile_csv"])
    assert abs(num(pr[-1], "cota_rasante_m") - 99.0) <= 1e-4 and abs(num(pr[0], "terreno_menos_rasante_m") - 2.0) <= 1e-4
    assert "cota_rasante_m" in rows(g["summary_csv"])[0]
    p = parse(Path(g["dxf"]))
    assert len([e for e in p["entities"] if e[0][1] in ("LWPOLYLINE", "LINE") and first(e, 8) == "SECCION_DISENO"]) == g["sections"]


def test_dxf_design_readback(tmp_path):
    dtm = write_dtm(tmp_path / "ladera.tif", lambda x, y: 100.0 + 0.2 * (x - XA))
    t = tpl(b=5.0, cf=2.0, mc=1.0, mf=1.5)
    r = run(dtm, [[0, 100], [100, 101]], t, vertical_exaggeration=2.0, label_decimal_sep=",")
    p = parse(Path(r["dxf"]))
    assert "SECCION_DISENO" in {first(rec, 2) for rec in p["tables"]["LAYER"]}
    assert len(p["handles"]) == len(set(p["handles"]))
    texts = [e for e in p["entities"] if e[0][1] == "TEXT"]
    assert not [first(e, 1) for e in texts if "\\" in first(e, 1)]
    summ, areas = rows(r["summary_csv"]), rows(r["areas_csv"])
    labels = [first(e, 1) for e in texts if first(e, 8) == "SECCION_TEXTO" and first(e, 1).startswith("C = ")]
    want = [f"C = {num(a, 'area_corte_m2'):.2f} m2  R = {num(a, 'area_relleno_m2'):.2f} m2".replace(".", ",") for a in areas]
    assert labels == want and "," in labels[0]
    polys = [e for e in p["entities"] if e[0][1] == "LWPOLYLINE" and first(e, 8) == "SECCION_DISENO"]
    assert len(polys) == r["design_polylines"] == r["sections"]
    for e, sm, a in zip(polys, summ, areas):
        ox, oy, zb = float(sm["dxf_origen_x"]), float(sm["dxf_origen_y"]), float(sm["dxf_cota_base"])
        zr = num(a, "cota_rasante_m")
        xl, xr = num(a, "chaflan_izq_desplazamiento_m"), num(a, "chaflan_der_desplazamiento_m")
        xs = np.array([xl, -5.0, 0.0, 5.0, xr])
        zs = np.array([num(a, "chaflan_izq_cota_m"), zr - 0.1, zr, zr - 0.1, num(a, "chaflan_der_cota_m")])
        got = np.c_[np.array(all_of(e, 10), float), np.array(all_of(e, 20), float)]
        assert np.abs(got - np.c_[ox + xs, oy + (zs - zb) * 2.0]).max() <= 0.001
    msgs = []
    gdal.PushErrorHandler(lambda cls, no, msg: msgs.append(msg))
    try:
        dds = ogr.Open(r["dxf"])
        n = sum(1 for _ in dds.GetLayer(0))
    finally:
        gdal.PopErrorHandler()
    assert n > 0 and not msgs, msgs
    ds = ogr.Open(r["gpkg"])
    lc = ds.GetLayerByName("chaflanes")
    feats = sorted(((f.GetField("lado"), f.GetGeometryRef().GetPoints()) for f in lc), key=lambda q: q[0])
    assert [f[0] for f in feats] == ["derecha", "izquierda"]
    xr0 = num(areas[0], "chaflan_der_desplazamiento_m")
    assert abs(feats[0][1][0][0] - (XA + xr0)) <= 1e-6 and abs(feats[0][1][0][1] - (Y0 + 10.0)) <= 1e-6


def test_result_and_log(tmp_path):
    dtm = write_dtm(tmp_path / "llano.tif", flat(100.0))
    r = run(dtm, [[0, 99], [100, 97]], tpl(cf=0.0), sigma_z_m=0.1)
    for k in ("volumes", "sections_complete", "sections_incomplete", "sections_excluded", "segments_without_volume",
              "incertidumbre", "areas_csv", "volumes_csv", "grade_line", "template"):
        assert k in r, k
    assert r["sections_complete"] == r["sections"] == 6 and r["sections_incomplete"] == 0
    assert "sin factores" in r["volumes"]["metodo"]
    out = Path(r["areas_csv"]).parent
    log = [json.loads(q) for q in (out / "jobs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert log[-1]["tool"] == "cross_sections" and log[-1]["result"]["volumes"] == r["volumes"]
    assert log[-1]["result"]["incertidumbre"]["corte"]["u_m3"] == r["incertidumbre"]["corte"]["u_m3"]
    r = run(dtm, [[0, 99], [100, 97]], tpl(cf=0.0))
    assert r["incertidumbre"].startswith("sin incertidumbre")
