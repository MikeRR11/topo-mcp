"""Pruebas del almacén de avance (topo_mcp.progress): trabajos, pasos, errores, anidamiento,
varios procesos escribiendo a la vez y apertura del panel."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from topo_mcp import progress as pr  # noqa: E402


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    db = tmp_path / "estado" / "estado.db"
    monkeypatch.setenv("TOPO_MCP_STATE_DB", str(db))
    monkeypatch.setenv("TOPO_MCP_UI_AUTOOPEN", "0")
    monkeypatch.delenv("TOPO_MCP_WORKDIR", raising=False)
    return db


def _rows(sql: str, *args):
    with pr.get_store().read() as con:
        return [dict(r) for r in con.execute(sql, args)]


def test_job_lifecycle(tmp_path):
    src = tmp_path / "obra" / "nube.laz"
    src.parent.mkdir()
    src.write_bytes(b"x")
    out = tmp_path / "obra" / "topo_out" / "nube_suelo_smrf.laz"
    with pr.job("classify_ground", {"method": "smrf"}, [src]) as j:
        assert pr.current() is j
        j.step("Leyendo metadatos", 0.05)
        j.step("SMRF", 0.15, expected_s=30, until=0.9)
        j.output(out)
        j.metric("ground_pct", 61.2)
        j.result({"points_processed": 10})
        j.pipeline([{"type": "readers.las"}, {"type": "filters.smrf"}])
    assert pr.current() is pr.NULL_JOB

    (row,) = _rows("SELECT * FROM jobs")
    assert row["status"] == "done" and row["pct"] == 1.0 and row["ended"] >= row["started"]
    assert row["project_dir"] == pr.norm_path(tmp_path / "obra" / "topo_out")
    assert json.loads(row["params"]) == {"method": "smrf"}
    assert json.loads(row["metrics"]) == {"ground_pct": 61.2}
    assert json.loads(row["pipeline"])[1]["type"] == "filters.smrf"
    assert row["pid"] == os.getpid()

    kinds = [e["kind"] for e in _rows("SELECT kind FROM events ORDER BY seq")]
    assert kinds == ["job.created", "job.step", "job.step", "product.added", "job.metric", "job.done"]
    est = _rows("SELECT data FROM events WHERE step = 'SMRF'")[0]
    assert json.loads(est["data"]) == {"index": 2, "expected_s": 30, "until": 0.9}

    (prod,) = _rows("SELECT * FROM products")
    assert prod["kind"] == "cloud" and prod["path"] == pr.norm_path(out)
    assert _rows("SELECT dir FROM projects")[0]["dir"] == row["project_dir"]


def test_error_is_recorded_and_reraised():
    class ToolError(Exception):
        pass

    with pytest.raises(ToolError, match="Sin CRS"):
        with pr.job("create_surface", {}, []) as j:
            j.step("Validando CRS", 0.02)
            raise ToolError("Sin CRS: pregunta al usuario el sistema de coordenadas.")
    (row,) = _rows("SELECT * FROM jobs")
    assert row["status"] == "error"
    assert row["error"].startswith("Sin CRS") and row["error_type"] == "ToolError"
    assert row["step"] == "Validando CRS"
    last = _rows("SELECT kind, step, msg FROM events ORDER BY seq DESC LIMIT 1")[0]
    assert last == {"kind": "job.error", "step": "Validando CRS", "msg": row["error"]}


def test_interrupt_marks_interrupted():
    with pytest.raises(KeyboardInterrupt):
        with pr.job("thin", {}, []):
            raise KeyboardInterrupt
    assert _rows("SELECT status FROM jobs")[0]["status"] == "interrupted"


def test_nested_jobs_are_children(tmp_path):
    src = tmp_path / "terreno.laz"
    with pr.job("process_terrain", {}, [src]) as parent:
        parent.step("Ruido", 0.0, until=0.2)
        with pr.job("clean_noise", {}, [src]) as a:
            assert pr.current() is a
        assert pr.current() is parent
        parent.step("Suelo", 0.2, until=0.45)
        with pytest.raises(ValueError):
            with pr.job("classify_ground", {}, [src]):
                raise ValueError("falla")
    rows = {r["tool"]: r for r in _rows("SELECT * FROM jobs")}
    pid = rows["process_terrain"]["id"]
    assert rows["process_terrain"]["parent_id"] is None
    assert rows["clean_noise"]["parent_id"] == pid and rows["clean_noise"]["status"] == "done"
    assert rows["classify_ground"]["parent_id"] == pid and rows["classify_ground"]["status"] == "error"
    assert rows["process_terrain"]["status"] == "done"  # el padre capturó el error del hijo


def test_child_inherits_project_without_inputs(tmp_path):
    with pr.job("process_terrain", {}, [tmp_path / "a.laz"]):
        with pr.job("view", {}, []):
            pass
    rows = _rows("SELECT tool, project_dir FROM jobs")
    assert len({r["project_dir"] for r in rows}) == 1


def test_null_job_is_inert():
    j = pr.current()
    j.step("nada", 0.5)
    j.metric("k", 1)
    assert j.output("x.tif") == "x.tif"
    assert not pr.db_path().exists()


def test_store_failure_never_breaks_the_tool(tmp_path, monkeypatch, caplog):
    blocker = tmp_path / "soy_un_archivo"
    blocker.write_text("x")
    monkeypatch.setenv("TOPO_MCP_STATE_DB", str(blocker / "estado.db"))  # la carpeta no se puede crear
    pr._warned.clear()
    with pr.job("thin", {}, []) as j:
        j.step("Paso", 0.5)
        j.output(tmp_path / "x.laz")
        value = 42
    assert value == 42
    with pytest.raises(RuntimeError, match="propia"):
        with pr.job("thin", {}, []):
            raise RuntimeError("excepción propia de la herramienta")
    assert any("progress" in r.getMessage() for r in caplog.records)


def test_progress_throttle_groups_fine_updates():
    with pr.job("create_surface", {}, []) as j:
        j.step("Delaunay", 0.1)
        for k in range(50):
            j.progress(0.1 + k / 100)
    n = len(_rows("SELECT seq FROM events WHERE kind = 'job.step'"))
    assert n < 10


def test_substeps_map_range():
    with pr.job("create_surface", {}, []) as j:
        cb = j.substeps(0.6, 0.9)
        cb("Etiquetando huecos", 0.5)
    pct = _rows("SELECT pct FROM events WHERE step = 'Etiquetando huecos'")[0]["pct"]
    assert pct == pytest.approx(0.75)


@pytest.mark.parametrize("name,kind", [
    ("t_dtm_0.5m.tif", "dtm"), ("t_dtm_1m_confianza.tif", "confidence"), ("t_dtm_1m_huecos.gpkg", "gaps"),
    ("t_dtm_1m_refinado.tif", "dtm"), ("t_dtm_1m_refinado_cambios.tif", "diff"), ("a_diferencia.tif", "diff"),
    ("t_curvas_1m.gpkg", "contours"), ("t_curvas_1m.dxf", "contours"), ("n.copc.laz", "cloud"),
    ("t_dsm_1m.tif", "dsm"), ("v_vista_top_elevation.png", "png"), ("t_perfil.csv", "profile"),
])
def test_product_kind(name, kind):
    assert pr.product_kind(name) == kind


def test_project_of_follows_workspace_rule(tmp_path, monkeypatch):
    assert pr.project_of(tmp_path / "a.laz") == pr.norm_path(tmp_path / "topo_out")
    assert pr.project_of(tmp_path / "topo_out" / "b.laz") == pr.norm_path(tmp_path / "topo_out")
    monkeypatch.setenv("TOPO_MCP_WORKDIR", str(tmp_path / "w"))
    assert pr.project_of("c:/x/y.laz") == pr.norm_path(tmp_path / "w" / "topo_out")


_WRITER = textwrap.dedent("""
    import sys
    sys.path.insert(0, sys.argv[1])
    from topo_mcp import progress as pr
    for i in range(int(sys.argv[2])):
        with pr.job("thin", {"i": i}, []) as j:
            for k in range(5):
                j.step(f"paso {k}", k / 5)
            j.metric("i", i)
    print("ok")
""")


def test_init_waits_for_another_writer(tmp_path):
    """Base recién creada y otra conexión con una escritura en curso: antes, Store._init fallaba
    al instante con «database is locked» (SQLite no aplica busy_timeout al paso a WAL ni al
    esquema en ese caso). Era la causa de test_two_processes_write_concurrently en la CI."""
    import sqlite3
    import threading

    path = tmp_path / "estado.db"
    other = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    other.execute("CREATE TABLE x(a)")
    other.execute("BEGIN IMMEDIATE")
    timer = threading.Timer(0.3, lambda: other.execute("COMMIT"))
    timer.start()
    try:
        store = pr.Store(path)
        store._init()  # sin el reintento: sqlite3.OperationalError: database is locked
    finally:
        timer.join()
        other.close()
    with store.read() as con:
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        tablas = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"jobs", "events", "products", "projects"} <= tablas


def test_two_processes_write_concurrently(tmp_path):
    script = tmp_path / "writer.py"
    script.write_text(_WRITER, encoding="utf-8")
    env = os.environ.copy()
    procs = [subprocess.Popen([sys.executable, str(script), str(ROOT), "40"], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
    outs = [p.communicate(timeout=120) for p in procs]
    for p, (out, err) in zip(procs, outs):
        assert p.returncode == 0, err
        assert out.strip() == "ok"
        assert "progress:" not in err, err  # ninguna escritura se perdió por bloqueo
    rows = _rows("SELECT pid, status, COUNT(*) AS n FROM jobs GROUP BY pid, status")
    assert len(rows) == 2 and all(r["status"] == "done" and r["n"] == 40 for r in rows)
    assert _rows("SELECT COUNT(*) AS n FROM events")[0]["n"] == 2 * 40 * (1 + 5 + 1 + 1)
    with pr.get_store().read() as con:
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


# --------------------------------------------------------------------------- panel

def test_ensure_dashboard_disabled(monkeypatch):
    monkeypatch.setattr(pr, "_launch_dashboard", lambda: pytest.fail("no debía lanzar el panel"))
    assert pr.ensure_dashboard(block=True) is None


def test_ensure_dashboard_opens_browser_once_per_instance(monkeypatch):
    monkeypatch.setenv("TOPO_MCP_UI_AUTOOPEN", "1")
    monkeypatch.setattr(pr, "_dash_opened_for", None)
    opened: list[str] = []
    info = {"pid": os.getpid(), "port": 8765, "token": "t", "instance": "A"}
    health = {"clients": 0}
    monkeypatch.setattr(pr, "running_dashboard", lambda: (info, health))
    monkeypatch.setattr(pr, "_open_browser", opened.append)
    url = pr.ensure_dashboard(block=True)
    assert url == "http://127.0.0.1:8765/?token=t"
    pr.ensure_dashboard(block=True)
    assert opened == [url]  # el segundo trabajo no abre otra pestaña
    info["instance"] = "B"  # el panel se reinició
    pr.ensure_dashboard(block=True)
    assert len(opened) == 2
    info["instance"] = "C"
    health["clients"] = 1  # ya hay un navegador conectado (p. ej. de otro cliente MCP)
    pr.ensure_dashboard(block=True)
    assert len(opened) == 2


def test_ensure_dashboard_launches_when_missing(monkeypatch):
    monkeypatch.setenv("TOPO_MCP_UI_AUTOOPEN", "1")
    monkeypatch.setattr(pr, "_dash_opened_for", None)
    calls = {"launch": 0, "probe": 0}
    info = {"pid": os.getpid(), "port": 8770, "token": "t", "instance": "X"}

    def fake_running():
        calls["probe"] += 1
        return (info, {"clients": 0}) if calls["launch"] else None

    def fake_launch():
        calls["launch"] += 1

    monkeypatch.setattr(pr, "running_dashboard", fake_running)
    monkeypatch.setattr(pr, "_launch_dashboard", fake_launch)
    monkeypatch.setattr(pr, "_open_browser", lambda url: None)
    assert pr.ensure_dashboard(block=True) == "http://127.0.0.1:8770/?token=t"
    assert calls["launch"] == 1
    assert not pr.db_path().with_name("ui.starting").exists()


def test_top_level_job_triggers_dashboard(monkeypatch):
    calls: list[bool] = []
    monkeypatch.setattr(pr, "ensure_dashboard", lambda *a, **k: calls.append(True))
    with pr.job("process_terrain", {}, []):
        with pr.job("clean_noise", {}, []):
            pass
    assert calls == [True]  # solo el trabajo de primer nivel


def test_pid_alive():
    assert pr.pid_alive(os.getpid())
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    assert not pr.pid_alive(p.pid)
    assert not pr.pid_alive(None)


def test_dashboard_flag_skips_ui(monkeypatch):
    calls: list[bool] = []
    monkeypatch.setattr(pr, "ensure_dashboard", lambda *a, **k: calls.append(True))
    with pr.job("inspect_cloud", {}, [], dashboard=False):
        pass
    assert calls == [] and _rows("SELECT status FROM jobs")[0]["status"] == "done"
