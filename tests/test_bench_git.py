"""bench/run_bench.py git_state: si git falla, la corrida falla (no se guarda un resultado sin commit conocido)."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("run_bench", ROOT / "bench" / "run_bench.py")
rb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rb)


def test_git_state_ok():
    st = rb.git_state()
    assert len(st["hash"]) == 40 and int(st["hash"], 16) >= 0 and isinstance(st["dirty"], bool)


@pytest.mark.parametrize("fallo", ["codigo", "sin_git", "basura"])
def test_git_state_fails_loudly(monkeypatch, fallo):
    real = subprocess.run

    def fake(cmd, *a, **k):
        if fallo == "sin_git":
            raise FileNotFoundError("git")
        if fallo == "codigo":                     # git devuelve error (p. ej. fuera de un repositorio)
            return real(["git", "rev-parse", "--no-such-option"], *a, **k)
        return subprocess.CompletedProcess(cmd, 0, stdout="no es un hash\n", stderr="")
    monkeypatch.setattr(subprocess, "run", fake)
    with pytest.raises(RuntimeError, match="git"):
        rb.git_state()
