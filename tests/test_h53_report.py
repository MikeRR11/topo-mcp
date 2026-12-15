"""H53 parte B: make_report. Informe HTML autocontenido y manifiesto desde jobs.jsonl: linaje con el primer productor,
nada recalculado, cifras fieles, avisos completos, privacidad, integridad, determinismo y registro antiguo."""

from __future__ import annotations

import csv
import hashlib
import html as _html
import json
import os
import re
import shutil
import sys
from pathlib import Path

import numpy as np
import pytest
import rasterio

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from topo_mcp import report as rp, server as s  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402
from make_sample import make  # noqa: E402

GROSS_ID = "PG"


def jobs(out: Path) -> list[dict]:
    return [json.loads(l) for l in (out / "jobs.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]


def sha(p) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def _checkpoints(dtm: str, path: Path) -> Path:
    g = np.random.default_rng(3)
    with rasterio.open(dtm) as d:
        z, T = d.read(1), d.transform
    rows = []
    for i in range(35):
        r_, c_ = int(g.integers(5, z.shape[0] - 5)), int(g.integers(5, z.shape[1] - 5))
        x, y = T @ (c_ + 0.5, r_ + 0.5)
        rows.append((f"P{i}", x, y, float(z[r_, c_]) + g.normal(0, 0.03)))
    x, y = T @ (100.5, 100.5)
    rows.append((GROSS_ID, x, y, float(z[100, 100]) + 0.6))                 # un error grosero (> 3 × 10 cm)
    path.write_text("id,X,Y,Z,cobertura\n" + "".join(f"{a},{b:.3f},{c:.3f},{d:.3f},NVA\n" for a, b, c, d in rows),
                    encoding="utf-8")
    return path


@pytest.fixture(scope="module")
def deliv(tmp_path_factory):
    """Cadena de entrega: process_terrain, dos compute_volume (dos bases), make_contours y check_accuracy."""
    d = tmp_path_factory.mktemp("h53b")
    laz = make(d / "terreno.laz", seed=1)
    pt = json.loads(s.process_terrain(str(laz), resolution=1.0, contour_interval=1.0)[1])
    dtm = pt["products"]["dtm"]
    s.compute_volume(dtm, base_elevation=1505.0)
    s.compute_volume(dtm, base_elevation=1500.0)
    s.make_contours(dtm, interval=0.5)
    s.check_accuracy(dtm, str(_checkpoints(dtm, d / "chequeo.csv")), "EPSG:9377+11513", 10, rmsev2_cm=2,
                     dtm_crs="EPSG:9377+11513")
    return d


def clone(src: Path, dst: Path) -> Path:
    """Copia de la carpeta del proyecto con las rutas del registro reescritas a la copia."""
    shutil.copytree(src, dst)
    log = dst / "topo_out" / "jobs.jsonl"
    t = log.read_text(encoding="utf-8")
    for a in sorted({str(src), os.path.realpath(src)}, key=len, reverse=True):
        t = t.replace(json.dumps(a)[1:-1], json.dumps(str(dst))[1:-1])
    log.write_text(t, encoding="utf-8")
    return dst


def report(folder: Path, **kw) -> tuple[dict, str]:
    r = s.make_report(str(folder), **kw)
    return r, Path(r["html"]).read_text(encoding="utf-8")


def text(h: str) -> str:
    """Texto visible: las <span> en línea (números y elementos largos) sin espacio; el resto de etiquetas, un espacio."""
    return _html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"</?span[^>]*>", "", h)))


def entries(folder: Path) -> list[dict]:
    return jobs(folder / "topo_out")


def edit_log(folder: Path, fn) -> None:
    log = folder / "topo_out" / "jobs.jsonl"
    J = [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines() if l.strip()]
    for j in J:
        fn(j)
    log.write_text("".join(json.dumps(j, ensure_ascii=False) + "\n" for j in J), encoding="utf-8")


def numbers_in_registry(J: list[dict]) -> set[float]:
    out: set[float] = set()

    def walk(o):
        if isinstance(o, bool):
            return
        if isinstance(o, (int, float)):
            out.add(float(o))
        elif isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    for j in J:
        walk(j)
    return out


def own_warnings(o) -> list[str]:
    """Las cadenas de toda lista `warnings` o `avisos`, a cualquier profundidad (recorrido independiente del informe)."""
    out = []
    if isinstance(o, dict):
        for k, v in o.items():
            if k in ("warnings", "avisos") and isinstance(v, list):
                out += [w for w in v if isinstance(w, str)]
            else:
                out += own_warnings(v)
    elif isinstance(o, list):
        for v in o:
            out += own_warnings(v)
    return out


def html_numbers(h: str, sep: str = ",") -> list[float]:
    vals = []
    for m in re.findall(r'<span class="num">([^<]*)</span>', h):
        t = _html.unescape(m).replace(rp.THIN, "")
        vals.append(float(t.replace(",", ".") if sep == "," else t))
    return vals


# ------------------------------------------------------------------------------------------------ B1, B4

def test_sections_and_lineage(deliv, tmp_path):
    f = clone(deliv, tmp_path / "p")
    _, h = report(f, title="Entrega de prueba", project="P-1", client="Cliente", author="Autor")
    heads = re.findall(r"<h2>([^<]+)</h2>", h)
    assert heads == ["1. Identificación", "2. Datos originales", "3. Sistema de referencia",
                     "4. Cadena de procesamiento", "5. Productos entregables", "6. Exactitud",
                     "7. Volúmenes e incertidumbre", "8. Limitaciones y avisos"]
    t = text(h)
    J = entries(f)
    pt = next(j for j in J if j["tool"] == "process_terrain")
    cs = next(j for j in J if j["tool"] == "create_surface")
    assert f"resumen de classify_ground ({J[0]['job_id']})" in t                 # la compuesta, nunca productora
    assert "ejecución 1 de 2" in t and "ejecución 2 de 2" in t                    # los dos compute_volume
    assert "cota 1505.0" in t and "cota 1500.0" in t
    assert "sin incertidumbre: no se dio sigma_z ni accuracy_json" in t
    acc = next(j for j in J if j["tool"] == "check_accuracy")
    fr = acc["result"]["frase_informe"]                                         # null: hay un grosero (PENDIENTE)
    assert (fr in t if fr else "no emitió frase de cumplimiento (null en el registro)" in t)
    assert acc["result"]["NVA"]["veredicto"] in t
    assert acc["result"]["modelo_alturas"]["atribucion"] in t                     # copiada del registro (H62)
    assert "terreno.laz" in t and "chequeo.csv" in t                              # datos originales
    sec3 = t.split("3. Sistema de referencia")[1].split("4. Cadena de procesamiento")[0]
    decl = (f"declarado en check_accuracy (job_id {acc['job_id']}): COLGVD2023 height (EPSG:11513); alturas normales, "
            "cuasigeoide QGeoidCOL2023")
    assert decl in sec3 and "marco vertical no declarado" not in sec3            # O2: el GeoTIFF no lleva vertical
    # el MDT como producto: productor create_surface (el primero), actualizado por process_terrain (enmienda 1, 2)
    dtm = pt["result"]["products"]["dtm"]
    _, h2 = report(f, products=[str(Path(dtm).relative_to(f))])
    prod = text(h2).split("5. Productos entregables")[1].split("6. Exactitud")[0]
    assert f"create_surface ({cs['job_id']})" in prod and "coincide" in prod
    assert (f"actualizado por process_terrain (job_id {pt['job_id']}) después de create_surface: cambio registrado, "
            "no externo") in prod


def test_no_accuracy_sentence(deliv, tmp_path):
    f = clone(deliv, tmp_path / "p")
    edit_log(f, lambda j: j.update(tool="otra_cosa") if j["tool"] == "check_accuracy" else None)
    _, h = report(f)
    assert "Sin control de exactitud absoluta: no se ejecutó check_accuracy sobre este MDT" in text(h)


def test_unknown_tool_generic_table(deliv, tmp_path):
    f = clone(deliv, tmp_path / "p")
    dtm = next(j for j in entries(f) if j["tool"] == "process_terrain")["result"]["products"]["dtm"]
    extra = {"timestamp": "2026-11-12T00:00:00", "tool": "herramienta_nueva", "params": {"raster": dtm}, "inputs": [dtm],
             "outputs": [], "pipeline": None, "result": {"valor_a": 12.3456789, "anidado": {"b": 7}}, "seconds": 1.5}
    with open(f / "topo_out" / "jobs.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(extra) + "\n")
    _, h = report(f)
    t = text(h)
    assert "herramienta_nueva" in t and "valor_a" in t and "12,3456789" in t and "anidado.b" in t


# ------------------------------------------------------------------------------------------------ B2, B3

def test_nothing_recalculated(deliv, tmp_path):
    f = clone(deliv, tmp_path / "p")
    edit_log(f, lambda j: j["result"].update(cut_m3=12345.678) if j["tool"] == "compute_volume" else None)
    _, h = report(f)
    sec7 = h.split('id="volumenes"')[1].split("</section>")[0]
    assert f"12{rp.THIN}345,678" in sec7                                           # el valor manipulado, en la sección 7
    assert sec7.count(f"12{rp.THIN}345,678") == 2                                  # en los dos compute_volume


def test_numbers_faithful(deliv, tmp_path):
    f = clone(deliv, tmp_path / "p")
    _, h = report(f)
    reg = numbers_in_registry(entries(f))
    vals = html_numbers(h)
    assert len(vals) > 200 and all(v in reg for v in vals), [v for v in vals if v not in reg][:5]
    assert rp.fmt_number(166432.299, ",") == f"166{rp.THIN}432,299"
    assert rp.fmt_number(0.1 + 0.2, ".") == "0.30000000000000004"
    assert rp.fmt_number(2026, ",") == "2026" and rp.fmt_number(-12345, ",") == f"-12{rp.THIN}345"
    _, h = report(f, decimal_sep=".")
    assert all(v in reg for v in html_numbers(h, "."))


def test_header_only_if_hash_matches(deliv, tmp_path):
    f = clone(deliv, tmp_path / "p")
    conf = next(Path(o) for j in entries(f) for o in j["outputs"] if o.endswith("_confianza.tif"))
    with rasterio.open(conf, "r+") as d:                                            # cambio externo después de registrar
        a = d.read(1)
        a[0, 0] += 1
        d.write(a, 1)
    _, h = report(f)
    sec3 = h.split('id="referencia"')[1].split("</section>")[0]
    row = next(r for r in sec3.split("<tr>") if conf.name in r)
    assert "no verificable" in row and "MAGNA" not in row


# ------------------------------------------------------------------------------------------------ B5, B7

def test_all_warnings_literal_and_gross_errors(deliv, tmp_path):
    f = clone(deliv, tmp_path / "p")
    tricky = ("revisar K0+500, talud 1:2 y 3/4 de la sección (H:V), 5 m/% y 1,5 m; archivo "
              + str(f / "topo_out" / "algo con espacio.tif"))
    edit_log(f, lambda j: j["result"].setdefault("warnings", []).append(tricky) if j["tool"] == "make_contours" else None)
    _, h = report(f)
    t = text(h)
    J = entries(f)
    san = rp.sanitizer_for(f)                                                   # el mismo saneado
    n = 0
    for j in J:
        if j["tool"] != "make_report":
            for w in own_warnings(j["result"]):                                 # recorrido propio, no el del informe
                assert san(w) in t, w
                n += 1
    assert n >= 3
    assert ("revisar K0+500, talud 1:2 y 3/4 de la sección (H:V), 5 m/% y 1,5 m; archivo topo_out/algo con espacio.tif"
            in t)
    acc = next(j for j in J if j["tool"] == "check_accuracy")
    gross = acc["result"]["NVA"]["groseros"]
    assert gross and any(g.get("id") == GROSS_ID for g in gross)
    assert GROSS_ID in t.split("Errores groseros")[1]


def test_privacy(deliv, tmp_path):
    f = clone(deliv, tmp_path / "p")
    edit_log(f, lambda j: j["result"].setdefault("warnings", []).append(
        "ver " + json.dumps(str(f / "topo_out" / "x.tif")) + " y \\\\servidor\\proyectos\\entrega\\y.tif")
        if j["tool"] == "make_contours" else None)
    _, h = report(f)
    assert not re.search(r"[A-Za-z]:\\", h) and "Users\\" not in h and str(f) not in h
    assert "servidor" not in h and "y.tif" in h and '"topo_out/x.tif"' in _html.unescape(h)
    home = os.path.expanduser("~")
    assert home not in h and "\\" + Path(home).name + "\\" not in h
    _, h2 = report(f, include_paths=True)
    assert str(f) in _html.unescape(h2)


def test_sanitizer_units(tmp_path):
    root = tmp_path / "proyecto"
    (root / "topo_out").mkdir(parents=True)
    known = [str(root / "topo_out" / "a.tif"), "C:\\otra carpeta\\datos\\b.laz"]
    san = rp.Sanitizer(root, known)
    for keep in ("K0+500", "1:2", "3/4", "H:V", "m/%", "1,5 m", "http://ejemplo.org/x", "EPSG:9377+11513"):
        assert san(keep) == keep
    assert san(str(root / "topo_out" / "a.tif")) == "topo_out/a.tif"
    assert san(str(root / "topo_out" / "a.tif").replace("\\", "/")) == "topo_out/a.tif"
    assert san(json.dumps(str(root / "topo_out" / "a.tif"))) == '"topo_out/a.tif"'
    assert san("C:\\otra carpeta\\datos\\b.laz") == "b.laz"
    assert san("en \\\\srv\\share\\dir\\c.tif hay") == "en c.tif hay"
    assert san("D:\\x\\y\\z.tif.") == "z.tif."
    short = rp._short(str(root))
    if short and short != str(root):                                              # nombre corto 8.3
        assert san(short + "\\topo_out\\a.tif") == "topo_out/a.tif"


# ------------------------------------------------------------------------------------------------ B6, B8

def test_self_contained_and_printable(deliv, tmp_path):
    f = clone(deliv, tmp_path / "p")
    _, h = report(f)
    assert not re.search(r"""(src|href)\s*=\s*["']?https?://""", h) and "<script" not in h and "@import" not in h
    assert "@media print" in h and "size: A4" in h and "page-break-before: always" in h
    assert 'src="data:image/png;base64,' in h
    png = next(Path(o) for j in entries(f) for o in j["outputs"] if o.endswith(".png"))
    png.write_bytes(png.read_bytes() + b"\0")                                       # ya no coincide: no se incrusta
    _, h = report(f)
    assert 'src="data:image/png;base64,' not in h


def test_integrity_states(deliv, tmp_path):
    f = clone(deliv, tmp_path / "p")
    J = entries(f)
    gp = Path(next(j for j in J if j["tool"] == "make_contours" and j["params"]["interval"] == 0.5)["outputs"][0])
    csv_ = next(Path(o) for j in J if j["tool"] == "check_accuracy" for o in j["outputs"] if o.endswith(".csv"))
    gp.unlink()
    csv_.write_text(csv_.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    r, _ = report(f)
    with open(r["manifest"], encoding="utf-8") as fh:
        man = list(csv.DictReader(fh))
    st = {m["producto"]: m["estado"] for m in man}
    assert st[f"topo_out/{gp.name}"] == "no encontrado"
    assert st[f"topo_out/{csv_.name}"] == "modificado después de registrarse"
    assert all(v == "coincide" for k, v in st.items() if k not in (f"topo_out/{gp.name}", f"topo_out/{csv_.name}"))
    assert all(m["sha256_actual"] == sha(f / m["producto"]) for m in man if m["estado"] == "coincide")


# ------------------------------------------------------------------------------------------------ B9, B10

def test_outputs_and_own_entry(deliv, tmp_path):
    f = clone(deliv, tmp_path / "p")
    r, _ = report(f)
    assert Path(r["html"]).name == "p_informe.html" and Path(r["manifest"]).name == "p_manifiesto.csv"
    with open(r["manifest"], encoding="utf-8") as fh:
        assert next(csv.reader(fh)) == ["producto", "tipo", "tamano_bytes", "sha256_registrado", "sha256_actual",
                                        "estado", "job_id_productor"]
    last = entries(f)[-1]
    assert last["tool"] == "make_report" and last["job_id"] == r["job_id"]
    assert [m["sha256"] for m in last["outputs_meta"]] == [sha(r["html"]), sha(r["manifest"])]


def test_deterministic(deliv, tmp_path):
    f = clone(deliv, tmp_path / "p")
    r1, h1 = report(f)
    r2, h2 = report(f)
    assert r1["html"] != r2["html"]

    def strip(h, r):
        h = h.replace(r["job_id"], "<ID>")
        return re.sub(r"Fecha de generación</td><td class=\"v\">[^<]*<", "<FECHA><", h)
    assert strip(h1, r1) == strip(h2, r2)


# ------------------------------------------------------------------------------------------------ B11, A3, selección

def test_old_registry(tmp_path):
    src = (Path(__file__).parent / "data" / "h53_jobs_main.jsonl").read_text(encoding="utf-8")
    (tmp_path / "topo_out").mkdir()
    # El registro de muestra se escribió en Windows: sus rutas usan «\». Se reescriben con el separador del sistema que
    # corre la prueba para que el registro sea el que ese sistema habría escrito (en Linux, «\» es parte del nombre).
    src = re.sub(r'"<RAIZ>([^"]*)"',
                 lambda m: json.dumps(str(tmp_path) + m.group(1).replace("\\\\", os.sep), ensure_ascii=False), src)
    assert "<RAIZ>" not in src
    (tmp_path / "topo_out" / "jobs.jsonl").write_text(src, encoding="utf-8")
    r, h = report(tmp_path)
    t = text(h)
    assert r["states"] == {"no encontrado": r["products"]}
    assert "no registrado" in t and "no registrada" in t and "trabajos sin versión registrada" in t
    assert "resumen de classify_ground (job_id no registrado; línea 1)" in t                     # linaje por rutas, sin job_id
    (tmp_path / "topo_out" / "terreno_suelo_smrf_dtm_1m_confianza.tif").write_bytes(b"x")
    _, h = report(tmp_path)
    assert "sha256 no registrado: integridad no verificable" in text(h)


def test_truncated_line_in_report(deliv, tmp_path):
    f = clone(deliv, tmp_path / "p")
    log = f / "topo_out" / "jobs.jsonl"
    t = log.read_text(encoding="utf-8")
    log.write_text(t + t.splitlines()[0][:70], encoding="utf-8")
    _, h = report(f)
    n = len(t.splitlines()) + 1
    assert f"jobs.jsonl, línea {n}: no es una entrada JSON válida" in text(h)


def test_exclude_job_ids(deliv, tmp_path):
    f = clone(deliv, tmp_path / "p")
    J = entries(f)
    v1 = [j for j in J if j["tool"] == "compute_volume"][0]
    _, h = report(f, exclude_job_ids=[v1["job_id"]])
    t = text(h)
    assert "cota 1505.0" not in t and "cota 1500.0" in t and "compute_volume  (ejecución" not in t
    assert f"1 ejecuciones excluidas por selección del usuario (exclude_job_ids): compute_volume ({v1['job_id']})" in t
    with pytest.raises(ToolError, match="no productores"):
        s.make_report(str(f), exclude_job_ids=[J[0]["job_id"]])
    with pytest.raises(ToolError, match="no hay ninguna evaluación"):
        s.make_report(str(f), exclude_job_ids=["0" * 32])


def test_batch_report(tmp_path):
    a = make(tmp_path / "t1.laz", seed=1)
    b = make(tmp_path / "t2.laz", seed=2)
    s.process_batch([str(a), str(b)], workers=2, resolution=1.0, contour_interval=1.0)
    J = jobs(tmp_path / "topo_out")
    dtms = [j["result"]["products"]["dtm"] for j in J if j["tool"] == "process_terrain"]
    _, h = report(tmp_path, products=dtms)
    t = text(h)
    cs = {j["outputs"][0]: j for j in J if j["tool"] == "create_surface"}
    prod = t.split("5. Productos entregables")[1].split("6. Exactitud")[0]
    for d in dtms:
        assert f"create_surface ({cs[d]['job_id']})" in prod
    assert "process_batch" in t and "resumen de" in t
    assert "t1.laz" in t and "t2.laz" in t



# ------------------------------------------------------------------------------------------------ O1, O2, O3

def test_copied_folder_resolves_in_current(deliv, tmp_path):
    """O1: el informe sobre una copia lee los archivos de la copia, nunca los de la original."""
    f = tmp_path / "copia"
    shutil.copytree(deliv, f)                                                      # sin reescribir el registro
    J = entries(f)
    gp = Path(next(j for j in J if j["tool"] == "make_contours" and j["params"]["interval"] == 0.5)["outputs"][0])
    mine = f / "topo_out" / gp.name
    mine.write_bytes(mine.read_bytes() + b"\0")                                    # alterado EN LA COPIA
    r, h = report(f)
    with open(r["manifest"], encoding="utf-8") as fh:
        st = {m["producto"]: m["estado"] for m in csv.DictReader(fh)}
    assert st[f"topo_out/{gp.name}"] == "modificado después de registrarse"
    assert all(v == "coincide" for k, v in st.items() if k != f"topo_out/{gp.name}")
    assert gp.exists() and sha(gp) != sha(mine)                                    # la original sigue intacta
    t = text(h)
    assert "El registro se escribió en otra ubicación; los productos se resolvieron en la carpeta actual." in t
    assert not re.search(r"[A-Za-z]:\\", h) and str(deliv) not in h and "topo_out/terreno.laz" not in t


def test_moved_folder_original_absent(deliv, tmp_path):
    src = clone(deliv, tmp_path / "original")                                      # registro con la raíz «original»
    f = tmp_path / "movida"
    shutil.copytree(src, f)
    shutil.rmtree(src)
    r, h = report(f)
    assert set(r["states"]) == {"coincide"}
    assert 'src="data:image/png;base64,' in h                                      # la figura, leída de la carpeta actual
    _, h2 = report(f, products=["topo_out/terreno_suelo_smrf_dtm_1m.tif"])         # products relativos a la carpeta actual
    assert "coincide" in text(h2).split("5. Productos entregables")[1]


def test_vertical_declarations(deliv, tmp_path):
    """O2: «no declarado» solo sin ninguna declaración; dos declaraciones distintas, las dos con un aviso."""
    f = clone(deliv, tmp_path / "p")
    acc = next(j for j in entries(f) if j["tool"] == "check_accuracy")
    other = json.loads(json.dumps(acc))
    other["job_id"] = "f" * 32
    other["result"]["marco_vertical"]["mdt"] = {"nombre": "EGM2008 height", "epsg": 3855, "tipo": "geoide_global"}
    with open(f / "topo_out" / "jobs.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(other, ensure_ascii=False) + "\n")
    _, h = report(f)
    t = text(h)
    sec3 = t.split("3. Sistema de referencia")[1].split("4. Cadena de procesamiento")[0]
    assert "COLGVD2023 height (EPSG:11513)" in sec3 and "EGM2008 height (EPSG:3855)" in sec3
    assert "declaraciones de marco vertical contradictorias en el registro" in t.split("8. Limitaciones")[1]
    g = clone(deliv, tmp_path / "q")
    edit_log(g, lambda j: j.update(tool="otra_cosa") if j["tool"] == "check_accuracy" else None)
    _, h = report(g)
    sec3 = text(h).split("3. Sistema de referencia")[1].split("4. Cadena de procesamiento")[0]
    assert "marco vertical no declarado" in sec3 and "declarado en" not in sec3


def test_print_breaks_only_long_tokens(deliv, tmp_path):
    """O3: solo se parten los elementos largos sin espacios; las palabras normales, no."""
    f = clone(deliv, tmp_path / "p")
    _, h = report(f)
    css = h.split("<style>")[1].split("</style>")[0]
    rules = [r for r in css.split("}") if "break-all" in r or "anywhere" in r]
    assert rules and all(r.strip().split("{")[0].strip().endswith(".brk") for r in rules)
    assert "break-word" not in css
    sha_reg = next(j for j in entries(f) if j["tool"] == "view")["outputs_meta"][0]["sha256"]
    assert f'<span class="brk">{sha_reg}</span>' in h
    assert not re.search(r'<span class="brk">[^<]*\b(coincide|GeoPackage|vertical|declarado)\b', h)

