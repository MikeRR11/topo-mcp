"""H52 paso 3: K de las curvas verticales y pendientes de la rasante. Casos analíticos A y D de los criterios de la DT
(cifras cerradas), avisos de quiebre y de curva sin cambio de pendiente, CSV de la rasante, columna de pendiente del
perfil (derivada analítica) y rótulos del PNG. Sin grade_line no cambia nada (lo comprueba la identidad con main)."""

from __future__ import annotations

import csv
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from topo_mcp import env  # noqa: E402

env.configure()
import numpy as np  # noqa: E402
import pytest  # noqa: E402

from topo_mcp import design as dsg  # noqa: E402
from topo_mcp import server as s  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_h52 import X0, Y0, write_dtm  # noqa: E402

TOL = 1e-9
YA = Y0 + 510.0
AXIS = [[X0 + 10.0, YA], [X0 + 1010.0, YA]]               # eje recto de 1000 m hacia el este, abscisas 0 a 1000
CASE_A = [[0, 100], [300, 109, 120], [600, 103, 200], [1000, 111]]
CASE_D = [[0, 100], [500, 115, 200], [1000, 120]]
QUIEBRE = [[0, 100], [500, 110], [1000, 100]]
A_CERO = [[0, 100], [500, 110, 100], [1000, 120]]


@pytest.fixture(scope="module")
def dtm(tmp_path_factory) -> Path:
    """MDT llano a cota 100, celda de 2 m: el perfil se muestrea cada metro (0,5 × celda)."""
    return write_dtm(tmp_path_factory.mktemp("h52c") / "llano.tif", lambda x, y: np.full_like(x, 100.0), size=1020.0,
                     cell=2.0)


def run(dtm: Path, grade, **kw) -> dict:
    kw.setdefault("output_formats", ["csv"])
    return json.loads(s.cross_sections(str(dtm), AXIS, interval_m=100, left_m=10, right_m=10, grade_line=grade,
                                       **kw)[1])


def rows(path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def close(a, b, tol=TOL):
    return abs(a - b) <= tol


# --------------------------------------------------------------- solución cerrada del caso A, escrita aparte

def slope_a(st: float) -> float:
    """Pendiente (%) de la rasante del caso A, a mano: tangentes +3, −2, +2; curvas 240–360 (A = −5) y 500–700 (A = +4)."""
    if st < 240:
        return 3.0
    if st <= 360:
        return 3.0 - 5.0 * (st - 240) / 120
    if st < 500:
        return -2.0
    if st <= 700:
        return -2.0 + 4.0 * (st - 500) / 200
    return 2.0


# ------------------------------------------------------------------------------------------------ criterios 3 y 6

def test_case_a_piv(dtm):
    r = run(dtm, CASE_A)
    piv = r["grade_line"]["piv"]
    p1, p2 = piv[1], piv[2]
    # lo de H52 paso 2, intacto
    assert {k: p1[k] for k in ("abscisa_m", "cota", "lv_m", "g1_pct", "g2_pct", "pcv_m", "ptv_m")} == pytest.approx(
        {"abscisa_m": 300, "cota": 109, "lv_m": 120, "g1_pct": 3, "g2_pct": -2, "pcv_m": 240, "ptv_m": 360}, abs=TOL)
    assert list(piv[0]) == ["abscisa_m", "cota", "lv_m"] and list(piv[3]) == ["abscisa_m", "cota", "lv_m"]
    exp1 = {"a_pct": -5.0, "k_m_por_pct": 24.0, "externa_m": 0.75, "cota_pcv": 107.2, "cota_ptv": 107.8}
    exp2 = {"a_pct": 4.0, "k_m_por_pct": 50.0, "externa_m": 1.0, "cota_pcv": 105.0, "cota_ptv": 105.0}
    for p, exp in ((p1, exp1), (p2, exp2)):
        for k, v in exp.items():
            assert close(p[k], v), (k, p[k], v)
        assert close(p["externa_m"], abs(p["cota"] - p["cota_en_piv"]))       # E = |cota PIV − rasante en el PIV|
    assert p1["tipo"] == "convexa (cresta)" and p2["tipo"] == "cóncava (columpio)"
    assert close(p1["punto_alto_bajo"]["abscisa_m"], 312) and close(p1["punto_alto_bajo"]["cota"], 108.28)
    assert close(p2["punto_alto_bajo"]["abscisa_m"], 600) and close(p2["punto_alto_bajo"]["cota"], 104)


def test_case_a_tangents(dtm):
    t = run(dtm, CASE_A)["grade_line"]["tangentes"]
    exp = [(0, 240, 240, 3, 100, 107.2), (360, 500, 140, -2, 107.8, 105), (700, 1000, 300, 2, 105, 111)]
    assert len(t) == 3
    for d, e in zip(t, exp):
        got = tuple(d[k] for k in ("abscisa_inicio_m", "abscisa_fin_m", "longitud_m", "pendiente_pct", "cota_inicio",
                                   "cota_fin"))
        assert all(close(a, b) for a, b in zip(got, e)), (got, e)


def test_case_d_vertex_outside_curve(dtm):
    p = run(dtm, CASE_D)["grade_line"]["piv"][1]
    assert close(p["a_pct"], -2) and p["tipo"] == "convexa (cresta)"
    assert close(p["k_m_por_pct"], 100) and close(p["externa_m"], 0.5)
    assert p["punto_alto_bajo"] is None                       # t = 300 > Lv = 200: el vértice cae fuera de la curva


def test_quiebre_and_zero_a(dtm):
    q = run(dtm, QUIEBRE)["grade_line"]["piv"][1]
    assert close(q["a_pct"], -4) and q["tipo"] == "quiebre sin curva vertical"
    assert q["k_m_por_pct"] == 0.0 and q["externa_m"] == 0.0 and q["punto_alto_bajo"] is None   # enmienda 1, (1)
    assert close(q["cota_pcv"], 110) and close(q["cota_ptv"], 110)
    z = run(dtm, A_CERO)["grade_line"]["piv"][1]
    assert z["a_pct"] == 0.0 and z["tipo"] == "sin cambio de pendiente"
    assert z["k_m_por_pct"] is None and z["externa_m"] == 0.0 and z["punto_alto_bajo"] is None
    # quiebre con pendientes del mismo signo: tampoco hay punto alto o bajo
    m = run(dtm, [[0, 100], [500, 105], [1000, 120]])["grade_line"]["piv"][1]
    assert m["tipo"] == "quiebre sin curva vertical" and m["punto_alto_bajo"] is None and close(m["a_pct"], 2)


# ------------------------------------------------------------------------------------------------ criterio 5

def test_profile_slope_is_analytic(dtm):
    r = run(dtm, CASE_A)
    pr = rows(r["profile_csv"])
    assert list(pr[0])[-3:] == ["cota_rasante_m", "terreno_menos_rasante_m", "pendiente_rasante_pct"]
    by = {round(float(x["abscisa_m"]), 4): float(x["pendiente_rasante_pct"]) for x in pr}
    assert by[270.0] == 1.75 and by[312.0] == 0.0 and by[600.0] == 0.0
    for x in pr:                                              # todas las muestras, también junto al PCV y al PTV
        st = float(x["abscisa_m"])
        assert abs(float(x["pendiente_rasante_pct"]) - slope_a(st)) <= 5e-7, st
    g = dsg.load_grade(CASE_A, 0, 1000)
    st = np.random.default_rng(52).uniform(0, 1000, 100_000)
    assert np.max(np.abs(100 * g.slope(st) - np.array([slope_a(v) for v in st]))) <= TOL


def test_profile_slope_at_break_is_right_side(dtm):
    pr = rows(run(dtm, QUIEBRE)["profile_csv"])
    by = {round(float(x["abscisa_m"]), 4): float(x["pendiente_rasante_pct"]) for x in pr}
    assert by[499.0] == 2.0 and by[500.0] == -2.0 and by[501.0] == -2.0   # en el PIV, la del tramo que empieza ahí


# ------------------------------------------------------------------------------------------------ criterio 4

def test_grade_csv(dtm):
    r = run(dtm, [[-200, 94], [300, 109, 120], [600, 103, 200], [1300, 117]], label_decimal_sep=".")
    g = rows(r["grade_csv"])
    assert [x["elemento"] for x in g] == ["tangente", "curva", "tangente", "curva", "tangente"]
    assert [x["en_eje"] for x in g] == ["parcial", "sí", "sí", "sí", "parcial"]
    assert g[0]["abscisa_inicio"] == "-K0+200" and g[1]["abscisa_inicio"] == "K0+240.00"
    c1 = g[1]
    assert (c1["abscisa_piv"], c1["tipo"], c1["abscisa_punto_alto_bajo"]) == ("K0+300", "convexa (cresta)", "K0+312.00")
    for k, v in {"longitud_m": 120, "pendiente_entrada_pct": 3, "pendiente_salida_pct": -2, "cota_inicio": 107.2,
                 "cota_fin": 107.8, "abscisa_piv_m": 300, "cota_piv": 109, "a_pct": -5, "k_m_por_pct": 24,
                 "externa_m": 0.75, "abscisa_punto_alto_bajo_m": 312, "cota_punto_alto_bajo": 108.28}.items():
        assert float(c1[k]) == v, k
    assert g[2]["tipo"] == "" and g[2]["k_m_por_pct"] == "" and float(g[2]["longitud_m"]) == 140
    out = rows(run(dtm, CASE_D)["grade_csv"])
    assert out[1]["abscisa_punto_alto_bajo_m"] == "" and out[1]["cota_punto_alto_bajo"] == ""
    assert [x["en_eje"] for x in out] == ["sí"] * 3
    # con un PIV fuera del eje
    far = rows(run(dtm, [[-300, 100], [-100, 100, 50], [400, 105], [1000, 105]])["grade_csv"])
    assert [x["en_eje"] for x in far] == ["no", "no", "parcial", "sí", "sí"]
    assert far[3]["elemento"] == "piv sin curva" and far[3]["tipo"] == "quiebre sin curva vertical"


def test_grade_csv_always_with_grade_line(dtm):
    for kw in ({"output_formats": []}, {"output_formats": ["gpkg"]},
               {"template": {"half_width_m": 3, "crossfall_pct": 0, "cut_slope_h": 1, "fill_slope_h": 1},
                "allow_partial": True, "output_formats": None}):
        r = run(dtm, CASE_A, **kw)
        assert Path(r["grade_csv"]).exists() and re.fullmatch(r"llano_rasante(_\d+)?\.csv", Path(r["grade_csv"]).name)
        assert len(rows(r["grade_csv"])) == 5
    r = json.loads(s.cross_sections(str(dtm), AXIS, interval_m=100, left_m=10, right_m=10, output_formats=["csv"])[1])
    assert "grade_csv" not in r and "grade_line" not in r


# ------------------------------------------------------------------------------------------------ criterio 7

def test_warnings(dtm):
    assert run(dtm, CASE_A)["warnings"] == [] and run(dtm, CASE_D)["warnings"] == []
    assert run(dtm, QUIEBRE)["warnings"] == ["PIV en K0+500: cambio de pendiente de −4,00 % sin curva vertical (Lv = 0)."]
    assert run(dtm, A_CERO)["warnings"] == ["PIV en K0+500: Lv = 100 m sin cambio de pendiente (A = 0); la curva no "
                                            "hace nada."]
    two = run(dtm, [[0, 100], [300, 106], [600, 100], [1000, 108]], label_decimal_sep=".")["warnings"]
    assert two == ["PIV en K0+300: cambio de pendiente de −4.00 % sin curva vertical (Lv = 0).",
                   "PIV en K0+600: cambio de pendiente de +4.00 % sin curva vertical (Lv = 0)."]
    tpl = {"half_width_m": 3, "crossfall_pct": 0, "cut_slope_h": 1, "fill_slope_h": 1}
    w = run(dtm, QUIEBRE, template=tpl, allow_partial=True)["warnings"]
    assert w[0].startswith("PIV en K0+500: cambio de pendiente de −4,00 %")


def test_no_normative_limits(dtm):
    r = run(dtm, [[0, 100], [500, 140, 10], [1000, 100]])          # 8 % y K = 0,625: ningún aviso por valores
    assert r["warnings"] == []
    assert "no las compara con el Manual del INVÍAS" in r["grade_line"]["norma"]


# ------------------------------------------------------------------------------------------------ criterio 8

def _render(dtm, monkeypatch, grade, sep):
    import matplotlib.pyplot as plt
    figs = []
    real = plt.close
    monkeypatch.setattr(plt, "close", lambda f=None: figs.append(f))
    run(dtm, grade, label_decimal_sep=sep)
    monkeypatch.setattr(plt, "close", real)
    fig = figs[-1]
    fig.canvas.draw()
    return fig


def _all_inside_frame(fig):
    """Todos los rótulos dentro del marco de los ejes (sin montarse sobre él)."""
    ax = fig.axes[0]
    r = fig.canvas.get_renderer()
    a = ax.get_window_extent(r)
    return [t.get_text() for t in ax.texts if not (a.x0 < t.get_window_extent(r).x0 and t.get_window_extent(r).x1 < a.x1
                                                   and a.y0 < t.get_window_extent(r).y0 and t.get_window_extent(r).y1 < a.y1)]


@pytest.mark.parametrize("sep", [",", "."])
def test_png_labels(dtm, monkeypatch, sep):
    import matplotlib.pyplot as plt
    fig = _render(dtm, monkeypatch, CASE_A, sep)
    ax = fig.axes[0]
    txt = {t.get_text(): t for t in ax.texts}
    exp = [f"A = −5{sep}00 %  K = 24{sep}0  Lv = 120 m", f"A = +4{sep}00 %  K = 50{sep}0  Lv = 200 m",
           f"+3{sep}00 %", f"−2{sep}00 %", f"+2{sep}00 %"]
    assert sorted(txt) == sorted(exp)
    assert not any(t.startswith("Lv = ") for t in txt)
    marks = {ln.get_label(): ln for ln in ax.lines}
    assert list(marks["punto alto"].get_xdata()) == [312.0] and list(marks["punto bajo"].get_xdata()) == [600.0]
    # sin solaparse: rótulos nuevos entre sí y con los existentes (marcas de abscisa, título, ejes, leyenda, PIV)
    r = fig.canvas.get_renderer()
    new = [t.get_window_extent(r) for t in ax.texts]
    old = ([t.get_window_extent(r) for t in ax.get_xticklabels() + ax.get_yticklabels() if t.get_text()]
           + [ax.title.get_window_extent(r), ax.xaxis.label.get_window_extent(r), ax.yaxis.label.get_window_extent(r),
              ax.get_legend().get_window_extent(r)])
    pts = []
    for ln in ax.lines:
        if ln.get_label() in ("PIV", "punto alto", "punto bajo"):
            for x, y in zip(*ln.get_data()):
                px, py = ax.transData.transform((x, y))
                pts.append((px, py))
    for i, b in enumerate(new):
        assert not any(b.overlaps(o) for o in old), ax.texts[i].get_text()
        assert not any(b.overlaps(o) for j, o in enumerate(new) if j != i), ax.texts[i].get_text()
        assert not any(b.x0 - 3 <= px <= b.x1 + 3 and b.y0 - 3 <= py <= b.y1 + 3 for px, py in pts), ax.texts[i].get_text()
    assert _all_inside_frame(fig) == []
    plt.close(fig)


def test_png_sag_label_below_piv(dtm, monkeypatch):
    """O1 de la DT: en un columpio cuyo punto bajo no coincide con el PIV (aquí, 555 frente a 600), el rótulo va
    debajo del PIV y no se monta sobre la marca ▼ ni sobre la rasante; en las crestas, encima, como antes."""
    import matplotlib.pyplot as plt
    axv = [[X0 + 50.0, YA - 40.0], [X0 + 500.0, YA + 60.0], [X0 + 950.0, YA]]
    grade = [[0, 95], [200, 100, 80], [600, 98, 150], [900, 104, 100], [1400, 101]]
    figs = []
    real = plt.close
    monkeypatch.setattr(plt, "close", lambda f=None: figs.append(f))
    s.cross_sections(str(dtm), axv, interval_m=100, left_m=10, right_m=10, start_station_m=150, grade_line=grade,
                     label_decimal_sep=".", output_formats=["csv"])
    monkeypatch.setattr(plt, "close", real)
    fig = figs[-1]
    fig.canvas.draw()
    ax = fig.axes[0]
    rr = fig.canvas.get_renderer()
    lab = {t.get_text(): t for t in ax.texts}
    sag = lab["A = +2.50 %  K = 60.0  Lv = 150 m"]
    b = sag.get_window_extent(rr)
    g = dsg.load_grade(grade, 150, 1100)
    piv_px = ax.transData.transform((600.0, 98.0))
    assert b.y1 < piv_px[1]                                               # debajo del PIV
    low = next(ln for ln in ax.lines if ln.get_label() == "punto bajo")
    assert list(low.get_xdata()) == pytest.approx([555.0])
    vx, vy = ax.transData.transform((555.0, float(g(555.0)[0])))
    assert not (b.x0 - 4 <= vx <= b.x1 + 4 and b.y0 - 4 <= vy <= b.y1 + 4)  # no tapa la marca ▼
    x0d = ax.transData.inverted().transform((b.x0, 0))[0]
    x1d = ax.transData.inverted().transform((b.x1, 0))[0]
    xs = np.linspace(x0d, x1d, 200)
    py = ax.transData.transform(np.c_[xs, g(xs)])[:, 1]
    assert not ((py >= b.y0 - 1) & (py <= b.y1 + 1)).any()               # ni corta la rasante a lo ancho del rótulo
    crest = lab["A = −3.00 %  K = 26.7  Lv = 80 m"].get_window_extent(rr)
    assert crest.y0 > ax.transData.transform((200.0, 100.0))[1]           # la cresta, encima del PIV
    assert _all_inside_frame(fig) == []                                   # ninguno montado sobre el marco
    others = [t.get_window_extent(rr) for t in ax.texts if t is not sag]
    assert not any(b.overlaps(o) for o in others)
    plt.close(fig)


def test_png_curve_label_without_k(dtm, monkeypatch):
    import matplotlib.pyplot as plt
    fig = _render(dtm, monkeypatch, A_CERO, ",")
    assert "A = 0,00 %  K = –  Lv = 100 m" in [t.get_text() for t in fig.axes[0].texts]
    plt.close(fig)
