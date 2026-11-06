"""H49-2: DXF de curvas listo para Civil 3D (dxf_style="civil3d").
Se lee el DXF con un analizador propio de pares código/valor (independiente del de dxf_civil3d) y se compara con el
GPKG de la misma corrida: capas con color y grosor, curvas LWPOLYLINE con su cota y la bandera de cerrada, rótulos TEXT
sobre las maestras (texto, posición, centrado, rotación, espaciado y altura), cabecera métrica, lectura de vuelta con
OGR sin errores ni avisos y validez (handles únicos, $HANDSEED, capas existentes). Con "simple", el DXF no cambia."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from topo_mcp import env  # noqa: E402

env.configure()                                           # antes de GDAL: GDAL_DATA (cabecera del DXF)

import rasterio  # noqa: E402
from osgeo import gdal, ogr  # noqa: E402
from rasterio.transform import from_origin  # noqa: E402

from topo_mcp import dxf_civil3d, server as s, terrain  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402

LAYERS = {"CURVA_MAESTRA": (30, 35), "CURVA_INTERMEDIA": (31, 18), "COTA_CURVA": (30, 18)}
X0, Y0 = 4880000.0, 2070000.0


# --------------------------------------------------------------------------- analizador DXF propio

def parse(path: Path) -> dict:
    lines = path.read_bytes().decode("latin-1").splitlines()
    assert len(lines) % 2 == 0
    pairs = [(int(lines[i].strip()), lines[i + 1]) for i in range(0, len(lines), 2)]
    header, tables, entities, handles = {}, {}, [], []
    sec = table = None
    i = 0
    while i < len(pairs):
        c, v = pairs[i]
        v = v.strip()
        if c in (5, 105):
            handles.append(int(v, 16))
        if c == 0 and v == "SECTION":
            sec = pairs[i + 1][1].strip()
            i += 2
            continue
        if c == 0 and v == "ENDSEC":
            sec = None
        if sec == "HEADER" and c == 9:
            header[v] = pairs[i + 1][1].strip()
            i += 2
            continue
        if sec == "TABLES":
            if c == 0 and v == "TABLE":
                table = pairs[i + 1][1].strip()
                tables[table] = []
                i += 2
                continue
            if c == 0 and v == "ENDTAB":
                table = None
            elif table and c == 0:
                tables[table].append([(c, v)])
            elif table and tables[table]:
                tables[table][-1].append((c, v))
        if sec == "ENTITIES":
            if c == 0 and v != "ENDSEC":
                entities.append([(c, v)])
            elif entities and c != 0:
                entities[-1].append((c, v))
        i += 1
    return {"header": header, "tables": tables, "entities": entities, "handles": handles}


def first(ent, code):
    return next(v for c, v in ent if c == code)


def all_of(ent, code):
    return [v for c, v in ent if c == code]


def lw_points(ent) -> np.ndarray:
    return np.column_stack([np.array(all_of(ent, 10), float), np.array(all_of(ent, 20), float)])


# --------------------------------------------------------------------------- sintético

def _dem(tmp_path: Path) -> Path:
    """Colina con ladera: bucles cerrados alrededor de la cima (también pequeños, sin rótulo) y curvas abiertas que
    cortan el borde, con maestras de varios cientos de metros (varios rótulos)."""
    n = 400
    yy, xx = np.mgrid[0:n, 0:n].astype(float)
    z = 100 + 30 * np.exp(-((xx - 200) ** 2 + (yy - 210) ** 2) / (2 * 70.0 ** 2)) + 0.03 * xx + 0.4 * np.sin(xx / 13)
    # montículo de σ = 4 m cuya cima queda 0,15 m sobre la maestra de 105 m: bucle maestro de ~7 m, sin rótulo
    z += (105.15 - z[30, 30]) * np.exp(-((xx - 30) ** 2 + (yy - 30) ** 2) / (2 * 4.0 ** 2))
    path = tmp_path / "colina.tif"
    with rasterio.open(path, "w", driver="GTiff", width=n, height=n, count=1, dtype="float32", crs="EPSG:9377",
                       transform=from_origin(X0, Y0 + n, 1.0, 1.0)) as ds:
        ds.write(z[::-1].astype("float32"), 1)
    return path


def _run(tmp_path, dem, fmt, tag, **kw):
    out = tmp_path / f"curvas_{tag}.{fmt}"
    kw = {"smooth_sigma_px": 0.0, "min_closed_length": 0.0, **kw}
    return terrain.contours(dem, out, 1.0, **kw), out


def _gpkg(path):
    ds = ogr.Open(str(path))
    return [(np.array(f.GetGeometryRef().GetPoints(), float), f.GetField("ELEV"), f.GetField("TIPO"))
            for f in ds.GetLayer(0)]


@pytest.fixture(scope="module")
def civil(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("h49_2")
    dem = _dem(tmp)
    r, out = _run(tmp, dem, "dxf", "c3d", dxf_style="civil3d")
    _, gp = _run(tmp, dem, "gpkg", "ref")
    return {"tmp": tmp, "dem": dem, "r": r, "dxf": out, "p": parse(out), "gpkg": _gpkg(gp)}


# --------------------------------------------------------------------------- criterios

def test_layers_table_and_entities_by_layer(civil):
    """Criterio 2: tabla LAYER con las tres capas (62 y 370); cada entidad en su capa, sin color ni grosor propios."""
    recs = {first(r, 2): r for r in civil["p"]["tables"]["LAYER"] if r[0][1] == "LAYER"}
    for name, (color, lw) in LAYERS.items():
        assert int(first(recs[name], 62)) == color and int(first(recs[name], 370)) == lw
    ents = civil["p"]["entities"]
    for e in ents:
        assert not all_of(e, 62) and not all_of(e, 370)
        kind, layer = e[0][1], first(e, 8)
        assert (kind, layer) in {("LWPOLYLINE", "CURVA_MAESTRA"), ("LWPOLYLINE", "CURVA_INTERMEDIA"),
                                 ("TEXT", "COTA_CURVA")}
    tipos = [t for _, _, t in civil["gpkg"]]
    lw_layers = [first(e, 8) for e in ents if e[0][1] == "LWPOLYLINE"]
    assert lw_layers == ["CURVA_MAESTRA" if t == "maestra" else "CURVA_INTERMEDIA" for t in tipos]


def test_polylines_elevation_vertices_and_closed_flag(civil):
    """Criterio 3: LWPOLYLINE con 38 = ELEV del GPKG, vértices iguales a ≤ 1 mm, mismo número de curvas y 70 bit 1 en
    los bucles cerrados (sin el vértice repetido; 90 = n.º de vértices)."""
    lws = [e for e in civil["p"]["entities"] if e[0][1] == "LWPOLYLINE"]
    ref = civil["gpkg"]
    assert len(lws) == len(ref) == civil["r"]["contours"]
    n_closed = 0
    for e, (pts, elev, _) in zip(lws, ref):
        assert abs(float(first(e, 38)) - elev) <= 1e-9
        closed = len(pts) > 3 and np.array_equal(pts[0, :2], pts[-1, :2])
        flag = int(first(e, 70))
        assert bool(flag & 1) == closed
        xy = lw_points(e)
        exp = pts[:-1, :2] if closed else pts[:, :2]
        assert int(first(e, 90)) == len(xy) == len(exp)
        assert np.abs(xy - exp).max() <= 1e-3
        n_closed += closed
    assert n_closed > 0 and n_closed < len(lws) and civil["r"]["closed_contours"] == n_closed


def _project(pts: np.ndarray, p: np.ndarray) -> tuple[float, float]:
    """(distancia del punto a la curva, longitud a lo largo de la curva del punto más cercano), con bucles."""
    best = (math.inf, 0.0)
    s0 = 0.0
    for a, b in zip(pts[:-1, :2], pts[1:, :2]):
        v = b - a
        L = math.hypot(*v)
        t = 0.0 if L == 0 else min(1.0, max(0.0, float((p - a) @ v) / (L * L)))
        d = math.hypot(*(a + t * v - p))
        if d < best[0]:
            best = (d, s0 + t * L)
        s0 += L
    return best


def _at(pts: np.ndarray, s: float) -> np.ndarray:
    s0 = 0.0
    for a, b in zip(pts[:-1, :2], pts[1:, :2]):
        L = math.hypot(*(b - a))
        if s <= s0 + L and L > 0:
            return a + (s - s0) / L * (b - a)
        s0 += L
    return pts[-1, :2].copy()


def _dev(pts: np.ndarray, s: float, half: float) -> tuple[float, float]:
    """(desviación máxima de la curva respecto de su cuerda entre s ± half, ángulo de la cuerda normalizado)."""
    a, b = _at(pts, s - half), _at(pts, s + half)
    v = b - a
    vv = float(v @ v)
    cum = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(pts[:, :2], axis=0).T))])
    d = 0.0
    for q, c in zip(pts[:, :2], cum):
        if s - half < c < s + half:
            t = min(1.0, max(0.0, float((q - a) @ v) / vv))
            d = max(d, math.hypot(*(a + t * v - q)))
    return d, dxf_civil3d.normalize_angle(math.degrees(math.atan2(v[1], v[0])))


def test_labels(civil):
    """Criterio 4 (con 4c' de la DT): TEXT en COTA_CURVA solo sobre maestras; texto = cota con los decimales de la
    equidistancia; sobre la curva (≤ 1 mm), centrado (72 = 1, 73 = 2, 11 = 10); n.º por curva = máx(1, redondeo(L /
    250)) si L > 3 × Lt, y ninguno si no; altura = label_height_m. 4c': cada rótulo en [Lt/2, L − Lt/2] y a ≤ 0,25 ×
    spacing de su posición nominal; rotación = la de la cuerda entre s ± Lt/2 (≤ 1°) en (-90, 90]; su desviación es la
    mínima de la ventana en pasos de 0,5 m (comprobado con una implementación independiente); labels_not_straight =
    n.º de rótulos con desviación > 0,25 × altura."""
    ents = civil["p"]["entities"]
    texts = [e for e in ents if e[0][1] == "TEXT"]
    assert texts and civil["r"]["labels"] == len(texts)
    groups, cur = [], None                                # cada TEXT va después de su maestra
    for e in ents:
        if e[0][1] == "LWPOLYLINE":
            cur = [e, []]
            groups.append(cur)
        else:
            cur[1].append(e)
    n_short = n_bent = 0
    for (lw, labs), (pts, elev, tipo) in zip(groups, civil["gpkg"]):
        length = float(np.hypot(*np.diff(pts[:, :2], axis=0).T).sum())
        txt = f"{elev:.0f}"
        lt = len(txt) * 0.6 * 2.0
        if tipo != "maestra":
            assert not labs
            continue
        if length <= 3 * lt:
            assert not labs
            n_short += 1
            continue
        n = max(1, round(length / 250.0))
        assert len(labs) == n
        got = []
        for t in labs:
            assert first(t, 1) == txt and float(first(t, 40)) == 2.0
            assert first(t, 72).strip() == "1" and first(t, 73).strip() == "2"
            p = np.array([float(first(t, 10)), float(first(t, 20))])
            assert np.array_equal(p, [float(first(t, 11)), float(first(t, 21))])
            assert float(first(t, 30)) == float(first(t, 31)) == elev
            dist, s_lab = _project(pts, p)
            assert dist <= 1e-3
            got.append((s_lab, float(first(t, 50))))
        for k, (s_lab, ang) in enumerate(sorted(got)):
            s_nom = (k + 0.5) * length / n
            assert lt / 2 - 1e-6 <= s_lab <= length - lt / 2 + 1e-6
            assert abs(s_lab - s_nom) <= 0.25 * 250.0 + 1e-6
            d, chord = _dev(pts, s_lab, lt / 2)
            assert -90 < ang <= 90 and abs((ang - chord + 90) % 180 - 90) <= 1.0
            lo, hi = max(lt / 2, s_nom - 62.5), min(length - lt / 2, s_nom + 62.5)
            grid = np.linspace(lo, hi, int(math.ceil((hi - lo) / 0.5)) + 1)
            assert d <= min(_dev(pts, g, lt / 2)[0] for g in grid) + 1e-4
            n_bent += d > 0.25 * 2.0
    assert n_short > 0                                    # el sintético tiene maestras cortas, sin rótulo
    assert civil["r"]["labels_not_straight"] == n_bent


def test_label_goes_where_the_curve_is_straight():
    """4c': maestra en zigzag fino (1 m de paso, ±1 m) seguida de un tramo recto. La posición nominal cae en el zigzag;
    el rótulo se mueve, dentro de ± spacing/4, al tramo recto: desviación 0 y rotación 0°. Con la tangente del segmento
    en la posición nominal, el rótulo quedaría a ±45° sobre el zigzag."""
    zig = np.array([[x, 1.0 if x % 2 else -1.0] for x in range(0, 101)], float)       # 100 tramos de √5 m
    xy = np.vstack([zig, [[250.0, -1.0]]])                                             # y 150 m rectos
    length = float(np.hypot(*np.diff(xy, axis=0).T).sum())
    (x, y, ang, dev), = dxf_civil3d.label_positions(xy, 250.0, 4.8)
    assert 100 * math.sqrt(5) + 2.4 - 62.5 <= length / 2 < 100 * math.sqrt(5)        # nominal en el zigzag
    assert dev <= 1e-9 and ang == pytest.approx(0.0, abs=1e-9)
    assert y == pytest.approx(-1.0) and 100.0 + 2.4 - 1e-6 <= x <= 250.0 - 2.4
    assert abs(_project(xy, np.array([x, y]))[1] - length / 2) <= 62.5 + 1e-6


def test_header_metric(civil):
    """Criterio 5: $INSUNITS = 6 (metros) y $MEASUREMENT = 1 (métrico)."""
    h = civil["p"]["header"]
    assert h["$INSUNITS"] == "6" and h["$MEASUREMENT"] == "1"


def test_valid_dxf_handles_layers_and_ogr_readback(civil):
    """Condición 5 de la DT y criterio 6: handles únicos, $HANDSEED > máximo, capas usadas existen en la tabla; OGR
    vuelve a leer sin errores ni avisos, con tantas curvas + rótulos como entidades, y los rótulos como LABEL."""
    p = civil["p"]
    hs = p["handles"]
    assert len(hs) == len(set(hs))
    assert int(p["header"]["$HANDSEED"], 16) > max(hs)
    names = {first(r, 2) for r in p["tables"]["LAYER"] if r[0][1] == "LAYER"}
    assert {first(e, 8) for e in p["entities"]} <= names
    msgs = []
    gdal.PushErrorHandler(lambda cls, num, msg: msgs.append((cls, msg)))
    try:
        ds = ogr.Open(str(civil["dxf"]))
        feats = list(ds.GetLayer(0))
    finally:
        gdal.PopErrorHandler()
    assert msgs == []
    n_lw = sum(e[0][1] == "LWPOLYLINE" for e in p["entities"])
    labels = [f for f in feats if (f.GetStyleString() or "").startswith("LABEL")]
    assert len(feats) == len(p["entities"]) and len(feats) - len(labels) == n_lw
    assert len(labels) == civil["r"]["labels"]
    assert all(f.GetGeometryRef().GetGeometryName() == "POINT" for f in labels)


def test_rewrite_only_touches_entities(civil, monkeypatch, tmp_path):
    """Condición 1: el repaso deja byte a byte igual todo lo que no es la sección ENTITIES del archivo de OGR."""
    seen = {}
    orig = dxf_civil3d.rewrite_entities

    def spy(path):
        seen["before"] = Path(path).read_bytes()
        return orig(path)

    monkeypatch.setattr(dxf_civil3d, "rewrite_entities", spy)
    _, out = _run(tmp_path, civil["dem"], "dxf", "spy", dxf_style="civil3d")
    after = out.read_bytes()

    def split(b):
        i = b.index(b"ENTITIES\n")
        j = b.index(b"\n  0\nENDSEC\n", i)
        return b[:i], b[j:]

    assert split(seen["before"]) == split(after) and seen["before"] != after


def test_simple_is_unchanged(civil, tmp_path):
    """Criterio 1 (dentro de la suite): con 'simple' (explícito o por defecto) el DXF es el de siempre: igual byte a byte
    entre las dos llamadas, sin rótulos, sin capas nuevas en la tabla y con $MEASUREMENT de la plantilla de GDAL.
    La identidad frente a af2bab8 se mide aparte, con PNOA, el recorte DJI y este sintético."""
    _, a = _run(tmp_path, civil["dem"], "dxf", "def")
    _, b = _run(tmp_path, civil["dem"], "dxf", "simple", dxf_style="simple")
    assert a.read_bytes() == b.read_bytes()
    p = parse(a)
    assert not any(e[0][1] in ("TEXT", "MTEXT") for e in p["entities"])
    names = {first(r, 2) for r in p["tables"]["LAYER"] if r[0][1] == "LAYER"}
    assert "COTA_CURVA" not in names and p["header"]["$MEASUREMENT"] == "0"
    assert all(int(first(e, 70)) & 1 == 0 for e in p["entities"])


def test_civil3d_with_simplification(civil, tmp_path):
    """Con simplify_tolerance_m los bucles siguen cerrados (bandera) y los rótulos caen sobre la curva simplificada."""
    r, out = _run(tmp_path, civil["dem"], "dxf", "simp", dxf_style="civil3d", simplify_tolerance_m=0.5)
    p = parse(out)
    lws = [e for e in p["entities"] if e[0][1] == "LWPOLYLINE"]
    assert r["closed_contours"] == civil["r"]["closed_contours"] and len(lws) == civil["r"]["contours"]
    assert r["vertices_after"] < r["vertices_before"] and r["labels"] > 0


# --------------------------------------------------------------------------- unidades y errores

def test_helpers():
    assert [dxf_civil3d.normalize_angle(a) for a in (0, 90, -90, 100, 180, 270, -135)] == [0, 90, 90, -80, 0, 90, 45]
    assert [dxf_civil3d.decimals(x) for x in (1, 0.5, 0.25, 2, 0.1)] == [0, 1, 2, 0, 1]
    assert dxf_civil3d.decimals(1, 0.5) == 1
    assert dxf_civil3d.label_text(2345.0, 0, ",") == "2345"
    assert dxf_civil3d.label_text(12.5, 2, ",") == "12,50" and dxf_civil3d.label_text(12.5, 1, ".") == "12.5"
    assert dxf_civil3d.label_text(-0.0001, 1, ",") == "0,0"
    xy = np.array([[0, 0], [1000, 0]], float)
    assert [p[0] for p in dxf_civil3d.label_positions(xy, 250, 10)] == [125, 375, 625, 875]   # recta: la nominal
    assert dxf_civil3d.label_positions(np.array([[0, 0], [5, 0]], float), 250, 10) == []
    assert dxf_civil3d.label_positions(np.array([[0, 0], [30, 0]], float), 250, 10) == []     # L ≤ 3 × Lt
    (x, y, a, d), = dxf_civil3d.label_positions(np.array([[0, 0], [-60, -60]], float), 250, 10)
    assert a == pytest.approx(45.0) and (x, y) == pytest.approx((-30, -30)) and d == pytest.approx(0.0)


def test_label_decimals_and_separator(civil, tmp_path):
    """Equidistancia 0,5: rótulos con un decimal y el separador pedido."""
    out = tmp_path / "medio.dxf"
    r = terrain.contours(civil["dem"], out, 0.5, smooth_sigma_px=0.0, min_closed_length=0.0, dxf_style="civil3d",
                         label_decimal_sep=".", label_spacing_m=100.0, label_height_m=1.5)
    texts = [e for e in parse(out)["entities"] if e[0][1] == "TEXT"]
    assert texts and r["label_decimals"] == 1
    assert all(first(t, 1).count(".") == 1 and len(first(t, 1).split(".")[1]) == 1 for t in texts)
    assert all(float(first(t, 40)) == 1.5 for t in texts)


def test_errors(civil, tmp_path):
    with pytest.raises(ToolError, match="solo se aplica a la salida DXF"):
        terrain.contours(civil["dem"], tmp_path / "x.gpkg", 1.0, dxf_style="civil3d")
    with pytest.raises(ToolError, match="label_decimal_sep"):
        terrain.contours(civil["dem"], tmp_path / "x.dxf", 1.0, dxf_style="civil3d", label_decimal_sep=";")
    with pytest.raises(ToolError, match="positivos"):
        terrain.contours(civil["dem"], tmp_path / "x.dxf", 1.0, dxf_style="civil3d", label_height_m=0)
    with pytest.raises(ToolError, match="dxf_style"):
        terrain.contours(civil["dem"], tmp_path / "x.dxf", 1.0, dxf_style="otro")


def test_make_contours_tool(civil):
    """La herramienta MCP pasa los parámetros nuevos y, sin ellos, no informa nada de H49-2."""
    r = s.make_contours(str(civil["dem"]), interval=1.0, output_format="dxf", dxf_style="civil3d",
                        smooth_sigma_px=0, min_closed_length=0)
    assert r["dxf_style"] == "civil3d" and r["labels"] == civil["r"]["labels"]
    plain = s.make_contours(str(civil["dem"]), interval=1.0, output_format="dxf", smooth_sigma_px=0,
                            min_closed_length=0)
    assert "dxf_style" not in plain and "labels" not in plain
    with pytest.raises(ToolError):
        s.make_contours(str(civil["dem"]), interval=1.0, dxf_style="civil3d")      # gpkg por defecto
    json.dumps(r)
