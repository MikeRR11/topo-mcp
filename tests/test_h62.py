"""H62: alturas según la Res. IGAC 0515 de 2026 (QGeoidCOL2023).

- Bloque único vertical.MODELO_ALTURAS: σζ no publicada (None), 0,04 m solo como metadato EPSG de la
  operación 11896, consistencia GNSS/nivelación 21,27 / 15,76 cm informativa, CC BY 4.0 y plazo contado
  desde la publicación (sin fecha de fin).
- Se emite en inspect_cloud -> heights, reproject -> vertical (en las dos direcciones) y check_accuracy
  cuando hay COLGVD2023 en juego, y en ningún otro caso (EGM2008, elipsoidal, solo horizontal).
- Informe de exactitud: dos líneas más con COLGVD2023; el resto, igual; la estadística no cambia.
- Ningún texto del paquete ni de docs/ da una fecha de fin de la transición ni habla de «ondulación» u
  «ortométrica» al hablar de QGeoidCOL2023.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from topo_mcp import env  # noqa: E402

env.configure()
from pyproj import CRS  # noqa: E402
from pyproj.transformer import TransformerGroup  # noqa: E402

import test_accuracy as TA  # noqa: E402
import test_vertical as TV  # noqa: E402
from topo_mcp import server as s  # noqa: E402
from topo_mcp import vertical  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
CITY = [(-74.08, 4.60, 2600.0), (-76.53, 3.45, 2600.0)]
ROTULO = "metadato EPSG de la operación 11896; no es la exactitud absoluta del modelo"


def _strings(o):
    if isinstance(o, dict):
        for v in o.values():
            yield from _strings(v)
    elif isinstance(o, str):
        yield o


def _jobs(out: str) -> list[dict]:
    return [json.loads(q) for q in (Path(out).parent / "jobs.jsonl").read_text(encoding="utf-8").splitlines()]


def test_block_contents():
    m = vertical.modelo_alturas()
    assert m == vertical.MODELO_ALTURAS and m is not vertical.MODELO_ALTURAS
    m["consistencia_gnss_nivelacion_cm"]["sin_correccion"] = 0.0   # una copia: la constante no cambia
    assert vertical.MODELO_ALTURAS["consistencia_gnss_nivelacion_cm"]["sin_correccion"] == 21.27
    m = vertical.MODELO_ALTURAS
    assert m["modelo"] == "QGeoidCOL2023" and m["tipo"] == "cuasigeoide (anomalía de altura ζ); alturas normales"
    assert m["norma"] == "Resolución IGAC 0515 de 2026" and m["nombre_epsg"] == "COLGVD2023 (EPSG:11513; compuesto 11895)"
    assert m["licencia"] == "CC BY 4.0" and "IGAC" in m["atribucion"] and "CC BY 4.0" in m["atribucion"]
    assert m["sigma_zeta"] is None and m["sigma_zeta_nota"] == "no publicada por el IGAC (revisado 2026-11-11)"
    assert m["exactitud_epsg_m"] == 0.04 and m["exactitud_epsg_rotulo"] == ROTULO
    c = m["consistencia_gnss_nivelacion_cm"]
    assert (c["sin_correccion"], c["con_superficie_7_parametros"], c["n_puntos"]) == (21.27, 15.76, 3025)
    assert c["fuente"] == "Res. 0515, considerandos; anexo técnico, tabla 2"
    t = m["transicion"]
    assert "desde esa publicación" in t and "Diario Oficial" in t and "solo con QGeoidCOL2023" in t
    assert "GEOCOL 2004 sigue siendo válido" in t
    # Ninguna fecha de fin: el único año que aparece en el bloque es el de la resolución
    years = {y for v in _strings(m) for y in re.findall(r"\b(20\d\d)\b", v.replace("GEOCOL 2004", "GEOCOL"))}
    assert years == {"2026"}, years
    # «exactitud del modelo» solo aparece negada
    for v in _strings(m):
        for hit in re.finditer(r"exactitud (absoluta )?del modelo", v):
            assert "no es la" in v[max(0, hit.start() - 12):hit.start()], v


def test_epsg_accuracy_is_the_11896_metadata():
    """El 0,04 m es el campo accuracy de EPSG para «MAGNA-SIRGAS 2018 to COLGVD2023 height (1)»."""
    g = TransformerGroup(CRS("EPSG:20045"), CRS("EPSG:9377+11513"), always_xy=True)
    ops = list(g.transformers) + list(g.unavailable_operations)
    acc = [op.accuracy for op in ops if op.description.startswith("MAGNA-SIRGAS 2018 to COLGVD2023 height (1)")]
    assert acc and acc[0] == vertical.MODELO_ALTURAS["exactitud_epsg_m"]


def test_inspect_cloud_block(tmp_path):
    h = s.inspect_cloud(str(TV._cloud(tmp_path / "n.las", "EPSG:9377+11513", [(4880000.0, 2075000.0, 2576.6)])))["heights"]
    assert h["tipo"] == "normal_COLGVD2023" and h["modelo_alturas"] == vertical.MODELO_ALTURAS
    assert h["aviso"] == vertical.H34_WARNING
    assert vertical.describe_heights("EPSG:11895")["modelo_alturas"] == vertical.MODELO_ALTURAS
    for srs, pts in (("EPSG:4979", CITY), ("EPSG:9377+3855", [(4880000.0, 2075000.0, 2576.6)]),
                     ("EPSG:9377+5773", [(4880000.0, 2075000.0, 2576.6)]), ("EPSG:9377", [(4880000.0, 2075000.0, 2600.0)])):
        h = s.inspect_cloud(str(TV._cloud(tmp_path / f"{srs.replace(':', '').replace('+', '_')}.las", srs, pts)))["heights"]
        assert "modelo_alturas" not in h, srs


@pytest.mark.skipif(TV._grid_path() is None, reason=f"needs_grid: falta {TV.GRID} (ver docs/instalacion.md)")
def test_reproject_both_directions(tmp_path):
    src = TV._cloud(tmp_path / "elip.las", "EPSG:4979", CITY)
    fwd = s.reproject(str(src), target_crs="EPSG:9377+11513")               # elipsoidal -> COLGVD2023
    assert fwd["vertical"]["vertical_change"] and fwd["vertical"]["modelo_alturas"] == vertical.MODELO_ALTURAS
    assert fwd["vertical"]["aviso"] == vertical.H34_WARNING
    back = s.reproject(fwd["output"], target_crs="EPSG:4979")               # COLGVD2023 -> elipsoidal
    assert back["vertical"]["vertical_change"] and back["vertical"]["modelo_alturas"] == vertical.MODELO_ALTURAS
    assert "aviso" not in back["vertical"]                                   # H34_WARNING, como antes: solo hacia COLGVD2023
    log = _jobs(back["output"])
    assert [j["result"]["vertical"]["modelo_alturas"]["sigma_zeta"] for j in log if j["tool"] == "reproject"] == [None, None]


def test_reproject_without_vertical_change(tmp_path):
    """COLGVD2023 en los dos lados, solo cambia el horizontal: bloque; con EGM2008, nada nuevo."""
    p = TV._cloud(tmp_path / "n.las", "EPSG:9377+11513", [(4880000.0, 2075000.0, 2576.6)])
    r = s.reproject(str(p), target_crs="EPSG:4686+11513")
    assert not r["vertical"]["vertical_change"] and r["vertical"]["modelo_alturas"] == vertical.MODELO_ALTURAS
    assert _jobs(r["output"])[-1]["result"]["vertical"]["modelo_alturas"] == vertical.MODELO_ALTURAS
    g = TV._cloud(tmp_path / "g.las", "EPSG:9377+3855", [(4880000.0, 2075000.0, 2576.6)])
    r = s.reproject(str(g), target_crs="EPSG:4686+3855")
    assert "vertical" not in r and "modelo_alturas" not in json.dumps(_jobs(r["output"])[-1])


def _accuracy(tmp_path, crs):
    d = TA._dtm(tmp_path / f"mdt_{crs.replace(':', '').replace('+', '_')}.tif")
    c = TA._csv(tmp_path / "p.csv", TA._points(60, 0.05))
    r = s.check_accuracy(str(d), str(c), crs, accuracy_class_cm=10, rmsev2_cm=2, dtm_crs=crs)
    return r, Path(r["archivos"]["informe"]).read_text(encoding="utf-8").splitlines()


def test_check_accuracy_block_and_report(tmp_path):
    r, txt = _accuracy(tmp_path, "EPSG:9377+11513")
    assert r["modelo_alturas"] == vertical.MODELO_ALTURAS
    assert json.loads(Path(r["archivos"]["json"]).read_text(encoding="utf-8"))["modelo_alturas"]["sigma_zeta"] is None
    assert txt[1] == "Marco vertical: alturas normales, cuasigeoide QGeoidCOL2023, Res. IGAC 0515/2026."
    assert txt[2].startswith("Atribución: ") and "CC BY 4.0" in txt[2] and "IGAC" in txt[2]
    g, gtxt = _accuracy(tmp_path, "EPSG:9377+5773")                         # EGM96: sin bloque ni líneas
    assert "modelo_alturas" not in g and not any("QGeoidCOL2023" in q or "CC BY" in q for q in gtxt)
    assert gtxt[1].startswith("Marco vertical: ") and "EGM96" in gtxt[1]     # H62 paso 2: marco siempre declarado
    assert txt[:1] + txt[3:] == gtxt[:1] + gtxt[2:]                          # el resto del informe, igual
    assert r["NVA"] == g["NVA"] and r["VVA"] == g["VVA"]                     # la estadística no cambia
    # Solo el MDT en COLGVD2023 (los puntos, elipsoidales en EPSG:4979): también lleva el bloque
    if TV._grid_path() is not None:
        from pyproj import Transformer
        t = Transformer.from_crs("EPSG:9377+11513", "EPSG:4979", always_xy=True)
        pts = []
        for i in range(5):
            lon, lat, h = t.transform(TA.X0 + 100.0 + 20 * i, TA.Y0 + 150.0, 2600.0)
            pts.append({"id": f"E{i}", "este": round(lon, 9), "norte": round(lat, 9), "cota": round(h, 4), "cobertura": "NVA"})
        e = s.check_accuracy(str(TA._dtm(tmp_path / "mdt_e.tif")), str(TA._csv(tmp_path / "e.csv", pts)), "EPSG:4979", 10, 2,
                             dtm_crs="EPSG:9377+11513")
        assert e["transformacion"]["vertical_change"] and e["modelo_alturas"] == vertical.MODELO_ALTURAS


def _texts():
    files = sorted((REPO / "topo_mcp").rglob("*.py")) + sorted((REPO / "docs").rglob("*.md")) + [REPO / "README.md"]
    return [(f, f.read_text(encoding="utf-8")) for f in files]


def test_no_fixed_end_date_for_the_transition():
    for f, t in _texts() + [(REPO / "CHANGELOG.md", (REPO / "CHANGELOG.md").read_text(encoding="utf-8"))]:
        for m in re.finditer("2027", t):
            near = t[max(0, m.start() - 400):m.end() + 400]
            assert not re.search(r"0515|GEOCOL|QGeoidCOL|transici", near), (f.name, near)


def test_quasigeoid_language():
    """Al hablar de QGeoidCOL2023: «anomalía de altura» y «altura normal», no «ondulación» ni «ortométrica»."""
    for f, t in _texts():
        for line in t.splitlines():
            if "QGeoidCOL2023" in line:
                assert not re.search(r"ondulaci|ortom[eé]tric", line, re.I), (f.name, line[:200])


def _cloud_xyz(path: Path, srs: str, pts, scale: float) -> str:
    import numpy as np
    import pdal
    a = np.zeros(len(pts), dtype=[("X", "f8"), ("Y", "f8"), ("Z", "f8"), ("Classification", "u1")])
    a["X"], a["Y"], a["Z"] = np.array(pts).T
    a["Classification"] = 2
    pdal.Pipeline(json.dumps([{"type": "writers.las", "filename": str(path), "a_srs": srs, "minor_version": 4,
                               "dataformat_id": 6, "scale_x": scale, "scale_y": scale, "scale_z": 0.001,
                               "offset_x": "auto", "offset_y": "auto", "offset_z": "auto"}]), arrays=[a]).execute()
    return str(path)


def _outputs(folder: Path) -> set[str]:
    return {str(f) for f in folder.rglob("*.la[sz]")}


@pytest.mark.skipif(TV._grid_path() is None, reason=f"needs_grid: falta {TV.GRID} (ver docs/instalacion.md)")
def test_reproject_refuses_cloud_outside_area_of_use(tmp_path):
    """Criterio 11: fuera del área de uso de la operación 11896 (lon −79,1 a −66,87; lat −4,23 a 12,52), pero dentro de
    la rejilla, PROJ deja Z sin cambiar y sin error. Una nube con la mitad de los puntos fuera se rechaza ANTES de
    escribir, en las dos direcciones; la comprobación posterior («todos iguales») no la detectaba."""
    inside, outside = (-74.08, 4.60), (-79.20, 2.00)
    pts = [(*inside, 2600.0 + i) for i in range(10)] + [(*outside, 2600.0 + i) for i in range(10)]
    src = TV._cloud(tmp_path / "mixta.las", "EPSG:4979", pts)
    before = _outputs(tmp_path)
    with pytest.raises(s.ToolError) as e:
        s.reproject(src, target_crs="EPSG:9377+11513")
    msg = str(e.value)
    for frag in ("área de uso", "MAGNA-SIRGAS 2018 to COLGVD2023 height (1)", "Colombia - mainland onshore",
                 "longitud -79.1 a -66.87", "latitud -4.23 a 12.52", "longitud -79.2000 a -74.0800", "No se escribió"):
        assert frag in msg, (frag, msg)
    assert _outputs(tmp_path) == before
    # Al revés: COLGVD2023 -> elipsoidal, con la nube en Origen Nacional
    from pyproj import Transformer
    t = Transformer.from_crs("EPSG:4979", "EPSG:9377+11513", always_xy=True)
    xyz = [t.transform(*q) for q in pts]
    back = _cloud_xyz(tmp_path / "mixta_on.las", "EPSG:9377+11513", xyz, 0.001)
    before = _outputs(tmp_path)
    with pytest.raises(s.ToolError, match="área de uso"):
        s.reproject(back, target_crs="EPSG:4979")
    assert _outputs(tmp_path) == before
    # Del todo dentro: se convierte (las pruebas de identidad comparan con main)
    ok = s.reproject(TV._cloud(tmp_path / "dentro.las", "EPSG:4979", pts[:10]), target_crs="EPSG:9377+11513")
    assert ok["vertical"]["vertical_change"]


def test_area_of_use_unavailable_is_not_checked():
    """Decisión propia: si la operación no da área de uso (o no hay caja), no se puede comprobar y sigue H17."""
    class Op:
        area_of_use = None
        description = "sin área"
    vertical.check_area_of_use(Op(), "EPSG:4979", {"minx": -80, "miny": 0, "maxx": -70, "maxy": 5}, "a", "b")
    vertical.check_area_of_use(Op(), "EPSG:4979", None, "a", "b")
