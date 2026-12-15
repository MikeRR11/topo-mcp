"""H53: informe técnico de entrega desde jobs.jsonl.
Parte A (registro): campos aditivos (job_id, parent_id, version, inputs_meta, outputs_meta), escritura segura entre
procesos y lectura tolerante a líneas dañadas."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from topo_mcp import __version__, server as s, workspace  # noqa: E402
from make_sample import make  # noqa: E402

OLD_KEYS = ["timestamp", "tool", "params", "inputs", "outputs", "pipeline", "result", "seconds"]
NEW_KEYS = ["job_id", "parent_id", "version", "commit", "inputs_meta", "outputs_meta"]   # «commit»: versión 0.5.0


def jobs(folder: Path) -> list[dict]:
    return [json.loads(l) for l in (folder / "jobs.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]


def sha(p) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


@pytest.fixture(scope="module")
def chain(tmp_path_factory):
    """process_terrain y después make_contours sobre la nube sintética de las pruebas."""
    d = tmp_path_factory.mktemp("h53a")
    laz = make(d / "terreno.laz", seed=1)
    pt = json.loads(s.process_terrain(str(laz), resolution=1.0, contour_interval=1.0)[1])
    mc = s.make_contours(pt["products"]["dtm"], interval=0.5)
    return {"dir": d, "out": d / "topo_out", "laz": laz, "pt": pt, "mc": mc}


# ------------------------------------------------------------------------------------------------ A1

def test_new_fields_are_additive(chain):
    J = jobs(chain["out"])
    assert [j["tool"] for j in J] == ["classify_ground", "create_surface", "make_contours", "view", "process_terrain",
                                      "make_contours"]
    for j in J:
        assert list(j) == OLD_KEYS + NEW_KEYS                       # las claves actuales, intactas y en su orden
        assert re.fullmatch(r"[0-9a-f]{32}", j["job_id"]) and j["version"] == __version__
        assert [m["name"] for m in j["outputs_meta"]] == [Path(o).name for o in j["outputs"]]
        assert [m["name"] for m in j["inputs_meta"]] == [Path(i).name for i in j["inputs"]]
        for i, m in zip(j["inputs"], j["inputs_meta"]):
            assert m["size_bytes"] == Path(i).stat().st_size and isinstance(m["mtime_ns"], int)
            assert "sha256" not in m                                 # sin huella de las entradas (A1)
    assert len({j["job_id"] for j in J}) == len(J)
    last = J[-1]                                                     # make_contours después: su salida no cambió
    assert all(m["sha256"] == sha(o) and m["size_bytes"] == Path(o).stat().st_size
               for o, m in zip(last["outputs"], last["outputs_meta"]))


def test_parent_ids_and_start_time_ids(chain):
    J = jobs(chain["out"])
    pt = next(j for j in J if j["tool"] == "process_terrain")
    kids = J[:4]
    assert all(k["parent_id"] == pt["job_id"] for k in kids)         # escritos ANTES que el padre: id creado al empezar
    assert pt["parent_id"] is None and J[-1]["parent_id"] is None
    # el MDT: create_surface lo registra y process_terrain lo etiqueta después (H37); la última huella es la vigente
    dtm = chain["pt"]["products"]["dtm"]
    cs = J[1]["outputs_meta"][J[1]["outputs"].index(dtm)]["sha256"]
    ptm = pt["outputs_meta"][pt["outputs"].index(dtm)]["sha256"]
    assert ptm == sha(dtm) and cs != ptm


def test_entry_outside_any_tool_has_its_own_id(tmp_path, monkeypatch):
    monkeypatch.setenv("TOPO_MCP_WORKDIR", str(tmp_path))
    workspace.log_job("prueba", {}, [], [], result={"a": 1})
    workspace.log_job("prueba", {}, [], [], result={"a": 2})
    J = jobs(tmp_path / "topo_out")
    assert J[0]["job_id"] != J[1]["job_id"] and J[0]["parent_id"] is None
    assert J[0]["outputs_meta"] == [] and J[0]["inputs_meta"] == []


def test_line_endings_as_before(tmp_path, monkeypatch):
    monkeypatch.setenv("TOPO_MCP_WORKDIR", str(tmp_path))
    workspace.log_job("prueba", {"x": "á"}, [], [])
    raw = (tmp_path / "topo_out" / "jobs.jsonl").read_bytes()
    assert raw.endswith(os.linesep.encode()) and raw.count(b"\n") == 1


def test_batch_children_carry_parent(tmp_path):
    a = make(tmp_path / "t1.laz", seed=1)
    b = make(tmp_path / "t2.laz", seed=2)
    r = s.process_batch([str(a), str(b)], workers=2, resolution=1.0, contour_interval=1.0)
    assert r["ok"] == 2
    J = jobs(tmp_path / "topo_out")
    pb = [j for j in J if j["tool"] == "process_batch"]
    assert len(pb) == 1 and pb[0]["parent_id"] is None
    pts = [j for j in J if j["tool"] == "process_terrain"]
    assert len(pts) == 2 and all(p["parent_id"] == pb[0]["job_id"] for p in pts)
    ids = {p["job_id"] for p in pts}
    kids = [j for j in J if j["tool"] not in ("process_terrain", "process_batch")]
    assert kids and all(k["parent_id"] in ids for k in kids)        # aunque las entradas queden intercaladas


# ------------------------------------------------------------------------------------------------ A2

def _stress(args):
    code, folder, k, n, size = args
    sys.path.insert(0, code)
    os.environ["TOPO_MCP_WORKDIR"] = folder
    from topo_mcp.workspace import log_job
    for i in range(n):
        log_job("prueba", {"k": k, "i": i}, [], [], result={"relleno": "x" * (size + 37 * k)})
    return k


def test_concurrent_writes_never_mix(tmp_path):
    code = str(Path(__file__).resolve().parents[1])
    n, procs = 100, 6
    with ProcessPoolExecutor(procs) as ex:
        list(ex.map(_stress, [(code, str(tmp_path), k, n, 20000) for k in range(procs)]))
    lines = (tmp_path / "topo_out" / "jobs.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == n * procs
    got = sorted((e["params"]["k"], e["params"]["i"]) for e in map(json.loads, lines))
    assert got == sorted((k, i) for k in range(procs) for i in range(n))


# ------------------------------------------------------------------------------------------------ A3

def test_truncated_line_is_skipped_and_reported(chain, tmp_path):
    out = tmp_path / "topo_out"
    out.mkdir()
    txt = (chain["out"] / "jobs.jsonl").read_text(encoding="utf-8")
    n = len(txt.splitlines())
    (out / "jobs.jsonl").write_text(txt + txt.splitlines()[0][:80], encoding="utf-8")
    h = s.job_history(str(tmp_path), last=100)
    assert len(h) == n + 1 and h[-1] == {"warnings": [f"jobs.jsonl, línea {n + 1}: no es una entrada JSON válida "
                                                     "(¿escritura interrumpida?); se omite."]}
    entries, warns = workspace.parse_jobs(out / "jobs.jsonl")
    assert [k for k, _ in entries] == list(range(1, n + 1)) and len(warns) == 1
    # una línea dañada en medio, y un registro sano: sin avisos, como antes
    lines = txt.splitlines()
    (out / "jobs.jsonl").write_text("\n".join(lines[:2] + ['{"tool": "a", "par'] + lines[2:]) + "\n", encoding="utf-8")
    h = s.job_history(str(tmp_path), last=100)
    assert len(h) == n + 1 and "línea 3:" in h[-1]["warnings"][0]
    assert s.job_history(str(chain["dir"]), last=100) == jobs(chain["out"])
