"""Versión 0.5.0: número de versión único y sello `commit` en jobs.jsonl y en el informe (criterios 1 y 3).
El sello es el hash corto si el código corre en la etiqueta exacta v<versión> sin cambios en topo_mcp, «<hash>+dev» fuera
de ella y None sin git; se calcula una vez por proceso y un fallo de git nunca rompe una herramienta."""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from topo_mcp import __version__, server as s, workspace  # noqa: E402


def test_single_version_number():
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert meta["project"]["version"] == __version__ == "0.5.0"


def fake_git(top: Path, short="abc1234", tags="", status="", fail=None):
    calls = []

    def run(args, cwd):
        calls.append(args)
        if fail is not None:
            raise fail
        return {"rev-parse --show-toplevel": str(top), "rev-parse --short HEAD": short,
                "tag --points-at HEAD": tags}.get(" ".join(args[:3]) if args[0] == "rev-parse" and len(args) > 2 else
                                                  " ".join(args[:2]) if args[0] == "rev-parse" else " ".join(args[:3]),
                                                  status)
    return run, calls


@pytest.fixture
def fresh(monkeypatch):
    monkeypatch.setattr(workspace, "_COMMIT", None)
    yield monkeypatch
    workspace._COMMIT = None


def install(monkeypatch, **kw):
    run, calls = fake_git(ROOT, **kw)
    monkeypatch.setattr(workspace, "_git", run)
    return calls


def test_commit_on_the_exact_tag(fresh):
    install(fresh, tags=f"v{__version__}\notra", status="")
    assert workspace.code_commit() == ("abc1234", f"etiqueta v{__version__}")


def test_commit_outside_the_tag_is_dev(fresh):
    install(fresh, tags="v0.4.1")
    c, why = workspace.code_commit()
    assert c == "abc1234+dev" and "fuera de la etiqueta" in why


def test_commit_on_the_tag_with_changes_is_dev(fresh):
    install(fresh, tags=f"v{__version__}", status=" M topo_mcp/server.py")
    assert workspace.code_commit()[0] == "abc1234+dev"


def test_without_git_is_null(fresh):
    install(fresh, fail=FileNotFoundError("git"))
    assert workspace.code_commit() == (None, "git no está instalado")


def test_git_failing_is_null(fresh):
    install(fresh, fail=subprocess.CalledProcessError(128, ["git"], "", "fatal: not a git repository"))
    c, why = workspace.code_commit()
    assert c is None and why.startswith("no es un checkout de git")
    install(fresh, fail=OSError("acceso denegado"))
    fresh.setattr(workspace, "_COMMIT", None)
    c, why = workspace.code_commit()
    assert c is None and "OSError" in why
    install(fresh, fail=subprocess.TimeoutExpired(["git"], 10))
    fresh.setattr(workspace, "_COMMIT", None)
    assert workspace.code_commit()[0] is None


def test_other_repository_is_null(fresh, tmp_path):
    run, _ = fake_git(tmp_path)
    fresh.setattr(workspace, "_git", run)
    c, why = workspace.code_commit()
    assert c is None and "no está en la raíz" in why


def test_computed_once_per_process(fresh):
    calls = install(fresh, tags="")
    a = workspace.code_commit()
    n = len(calls)
    assert workspace.code_commit() is a and len(calls) == n == 4


def write_tif(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    z = np.arange(100, dtype="float64").reshape(10, 10)
    with rasterio.open(path, "w", driver="GTiff", height=10, width=10, count=1, dtype="float64", crs="EPSG:25830",
                       transform=from_origin(500000, 4500010, 1, 1)) as d:
        d.write(z, 1)
    return path


def test_log_job_and_report_carry_the_commit(fresh, tmp_path):
    install(fresh, tags=f"v{__version__}")
    f = write_tif(tmp_path / "m.tif")
    s.terrain_derivatives(str(f), products=["pendiente"])
    j = json.loads((tmp_path / "topo_out" / "jobs.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert j["version"] == __version__ and j["commit"] == "abc1234"
    keys = list(j)
    assert keys[keys.index("version") + 1] == "commit"
    rep = s.make_report(str(tmp_path))
    html = Path(rep["html"]).read_text(encoding="utf-8")
    assert "Commit del código del informe" in html and "abc1234" in html and "Commits registrados en los trabajos" in html


def test_git_failure_never_breaks_a_tool(fresh, tmp_path):
    install(fresh, fail=RuntimeError("git roto"))
    f = write_tif(tmp_path / "m.tif")
    r = s.terrain_derivatives(str(f), products=["pendiente"])
    assert r["archivos_salida"]
    j = json.loads((tmp_path / "topo_out" / "jobs.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert j["commit"] is None
    html = Path(s.make_report(str(tmp_path))["html"]).read_text(encoding="utf-8")
    assert "no registrado: git no respondió (RuntimeError)" in html


def test_real_checkout_gives_a_stamp():
    """En este repositorio (un checkout de git) el sello existe: hash o hash+dev."""
    workspace._COMMIT = None
    c, why = workspace.code_commit()
    workspace._COMMIT = None
    assert c is not None and len(c.split("+")[0]) >= 7, why
