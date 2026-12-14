"""H39 (palanca 1): teselas canónicas en hilos (tope k = 2). El resultado es idéntico al bit con cualquier k, la guardia de
memoria decide la concurrencia antes de lanzar cada tesela y, sin RAM para más, k = 1 sin ninguna negativa nueva. En
lotes con varios procesos, k = 1 en cada uno (C1)."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from topo_mcp import env  # noqa: E402

env.configure()

from topo_mcp import batch, lasio, pdal_engine as eng, server as s  # noqa: E402
from make_sample import make  # noqa: E402

ST = {"type": "filters.smrf", "cell": 1.0, "slope": 0.15, "window": 18.0, "threshold": 0.5, "scalar": 1.25}


def _cloud(tmp_path, seed=5):
    a = lasio.read(make(tmp_path / "t.laz", seed=seed))
    a["Classification"] = 1
    return a


def _concurrency_probe(monkeypatch, delay=0.15):
    """Envuelve _anchored_classes: cuenta cuántas teselas hay en vuelo a la vez (con una espera para que se solapen)."""
    state = {"now": 0, "max": 0, "calls": 0}
    lock = threading.Lock()
    orig = eng._anchored_classes

    def probe(*a, **k):
        with lock:
            state["now"] += 1; state["calls"] += 1; state["max"] = max(state["max"], state["now"])
        try:
            time.sleep(delay)
            return orig(*a, **k)
        finally:
            with lock:
                state["now"] -= 1
    monkeypatch.setattr(eng, "_anchored_classes", probe)
    return state


def test_canonical_threads_env(monkeypatch):
    monkeypatch.delenv("TOPO_MCP_CANONICAL_THREADS", raising=False)
    monkeypatch.delenv("TOPO_MCP_THREADS", raising=False)
    assert 1 <= eng.canonical_threads() <= eng.CANONICAL_THREADS_MAX == 2     # tope k <= 2 (R2)
    monkeypatch.setenv("TOPO_MCP_CANONICAL_THREADS", "1")
    assert eng.canonical_threads() == 1                        # forma de fijar k = 1
    monkeypatch.setenv("TOPO_MCP_CANONICAL_THREADS", "16")
    assert eng.canonical_threads() == min(2, eng.os.cpu_count() or 1)
    monkeypatch.setattr(eng, "CANONICAL_THREADS_MAX", 4)
    monkeypatch.setenv("TOPO_MCP_THREADS", "3")                # lotes: los hilos del proceso lo acotan
    assert eng.canonical_threads() == min(3, eng.os.cpu_count() or 1)
    monkeypatch.setenv("TOPO_MCP_CANONICAL_THREADS", "x")
    monkeypatch.setenv("TOPO_MCP_THREADS", "x")
    assert 1 <= eng.canonical_threads() <= 4


@pytest.mark.skipif((eng.os.cpu_count() or 1) < 2, reason="hace falta más de un núcleo")
def test_threads_identical_to_serial_and_concurrent(tmp_path, monkeypatch):
    """k = 1 frente a k = 2 y k = 4, 3 veces cada uno: idéntico al bit; con RAM de sobra hay solape real."""
    a = _cloud(tmp_path)
    monkeypatch.setattr(eng, "CANONICAL_THREADS_MAX", 4)        # el mecanismo admite hasta 4 (el producto, 2)
    monkeypatch.setattr(batch, "free_ram_bytes", lambda: 64 * 1024 ** 3)
    monkeypatch.setenv("TOPO_MCP_CANONICAL_THREADS", "1")
    ref = eng.run_canonical(ST, a, 1.0, 18.0, None, tile_m=62.5)["Classification"]
    ti, tj = eng.canonical_core_index(a["X"], a["Y"], 62.5)
    assert len(set(zip(ti.tolist(), tj.tolist()))) >= 4         # varias teselas canónicas de verdad
    assert (ref == 2).any()
    for k in ("2", "4"):
        monkeypatch.setenv("TOPO_MCP_CANONICAL_THREADS", k)
        for _ in range(3):
            got = eng.run_canonical(ST, a.copy(), 1.0, 18.0, None, tile_m=62.5, inplace=True)
            assert np.array_equal(got["Classification"], ref)
    st = _concurrency_probe(monkeypatch)
    monkeypatch.setattr(eng, "CANONICAL_THREADS_MAX", 4)        # el mecanismo admite hasta 4 (el producto, 2)
    monkeypatch.setenv("TOPO_MCP_CANONICAL_THREADS", "4")
    got = eng.run_canonical(ST, a, 1.0, 18.0, None, tile_m=62.5)
    assert np.array_equal(got["Classification"], ref) and st["max"] >= 2


def test_low_ram_means_one_thread_and_no_new_refusal(tmp_path, monkeypatch):
    """Sin RAM para una segunda tesela (≈ 5 MB útiles), k = 1: se procesa igual que la v0.4.1 (sin error nuevo) y
    con el mismo resultado. classify_ground con allow_large, como la v0.4.1 lo procesa en esa situación."""
    src = make(tmp_path / "t.laz", seed=5)
    monkeypatch.setattr(batch, "free_ram_bytes", lambda: 64 * 1024 ** 3)
    monkeypatch.setenv("TOPO_MCP_CANONICAL_THREADS", "1")
    with eng.canonical_lattice(62.5):
        ref = lasio.read(Path(s.classify_ground(str(src), profile="montana")["output"]))
    for f in Path(src).parent.joinpath("topo_out").glob("*"):
        f.unlink()
    monkeypatch.setattr(eng, "CANONICAL_THREADS_MAX", 4)        # el mecanismo admite hasta 4 (el producto, 2)
    monkeypatch.setenv("TOPO_MCP_CANONICAL_THREADS", "4")
    monkeypatch.setattr(batch, "free_ram_bytes", lambda: 1024 ** 3 + 5_000_000)
    st = _concurrency_probe(monkeypatch, delay=0.05)
    with eng.canonical_lattice(62.5):
        got = lasio.read(Path(s.classify_ground(str(src), profile="montana", allow_large=True)["output"]))
    assert st["calls"] >= 4 and st["max"] == 1
    assert np.array_equal(got["Classification"], ref["Classification"])
    assert np.array_equal(got["GpsTime"], ref["GpsTime"])


def test_guard_counts_inflight_estimates(tmp_path, monkeypatch):
    """Con RAM para dos de las teselas mayores (misma constante y margen): cada vez que empieza una tesela, lo
    estimado para todas las que están en vuelo cabe en esa RAM (o va sola), y hay solape real."""
    a = _cloud(tmp_path)
    ti, tj = eng.canonical_core_index(a["X"], a["Y"], 62.5)
    b = eng.canonical_buffer(18.0, 62.5)
    biggest = max(int((((a["X"] >= i * 62.5 - b) & (a["X"] < (i + 1) * 62.5 + b)
                        & (a["Y"] >= j * 62.5 - b) & (a["Y"] < (j + 1) * 62.5 + b))).sum())
                  for i, j in set(zip(ti.tolist(), tj.tolist())))
    bpp, margin = batch.TILE_BYTES_PER_POINT_PEAK, batch.MEMORY_MARGIN_BYTES
    ram = 2 * biggest * bpp + margin
    monkeypatch.setattr(batch, "free_ram_bytes", lambda: ram)
    monkeypatch.setattr(eng, "CANONICAL_THREADS_MAX", 4)        # el mecanismo admite hasta 4 (el producto, 2)
    monkeypatch.setenv("TOPO_MCP_CANONICAL_THREADS", "4")
    inflight, seen, lock = [], [], threading.Lock()
    orig = eng._anchored_classes

    def probe(stage, arr, cell, ci, rows=None):
        with lock:
            inflight.append(len(rows)); seen.append(list(inflight))
        try:
            time.sleep(0.15)
            return orig(stage, arr, cell, ci, rows=rows)
        finally:
            with lock:
                inflight.remove(len(rows))
    monkeypatch.setattr(eng, "_anchored_classes", probe)
    eng.run_canonical(ST, a, 1.0, 18.0, None, tile_m=62.5)
    assert len(seen) >= 4
    assert all(len(v) == 1 or sum(v) * bpp + margin <= ram for v in seen), seen
    assert max(len(v) for v in seen) >= 2


def test_threaded_error_is_first_in_order(tmp_path, monkeypatch):
    """Si fallan teselas, se relanza el error de la primera en el orden de las teselas (el mismo que en serie)."""
    a = _cloud(tmp_path)
    ti, tj = eng.canonical_core_index(a["X"], a["Y"], 62.5)
    keys = sorted(set(zip(ti.tolist(), tj.tolist())))
    assert len(keys) >= 3
    orig = eng._anchored_classes

    def flaky(stage, arr, cell, ci, rows=None):
        ki, kj = eng.canonical_core_index(arr["X"][rows], arr["Y"][rows], 62.5)
        v, c = np.unique(ki.astype(np.int64) * 1_000_000 + kj, return_counts=True)   # la del núcleo (el más poblado)
        key = divmod(int(v[np.argmax(c)]), 1_000_000)
        if key in (keys[1], keys[2]):
            time.sleep(0.2 if key == keys[1] else 0.0)            # la 3.ª falla antes que la 2.ª
            raise RuntimeError(f"tesela {key}")
        return orig(stage, arr, cell, ci, rows=rows)
    monkeypatch.setattr(eng, "_anchored_classes", flaky)
    monkeypatch.setattr(batch, "free_ram_bytes", lambda: 64 * 1024 ** 3)
    monkeypatch.setattr(eng, "CANONICAL_THREADS_MAX", 4)        # el mecanismo admite hasta 4 (el producto, 2)
    monkeypatch.setenv("TOPO_MCP_CANONICAL_THREADS", "4")
    with pytest.raises(RuntimeError, match=f"tesela \\({keys[1][0]}, {keys[1][1]}\\)"):
        eng.run_canonical(ST, a, 1.0, 18.0, None, tile_m=62.5)
    monkeypatch.setenv("TOPO_MCP_CANONICAL_THREADS", "1")       # en serie, el mismo error
    with pytest.raises(RuntimeError, match=f"tesela \\({keys[1][0]}, {keys[1][1]}\\)"):
        eng.run_canonical(ST, a, 1.0, 18.0, None, tile_m=62.5)


@pytest.mark.skipif((eng.os.cpu_count() or 1) < 4, reason="hacen falta 2 procesos con 2 hilos cada uno")
def test_batch_workers_force_one_canonical_thread(monkeypatch):
    """C1: en process_batch con más de 1 proceso, cada hijo hace las teselas canónicas con k = 1; con 1, k = 2. Un
    ejecutor falso recibe lo mismo que se serializaría al hijo y corre el _worker real con el entorno aislado."""
    import json
    import os
    from concurrent.futures import Future

    seen = []

    def fake_terrain(path, **kw):
        seen.append((path, eng.canonical_threads()))
        return None, json.dumps({"products": {}})

    contexts = []

    class FakePool:
        def __init__(self, max_workers, mp_context=None):
            self.max_workers = max_workers
            contexts.append(mp_context)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def submit(self, fn, *args):
            env0 = dict(os.environ)            # proceso nuevo: lo que cambie el hijo no vuelve al padre
            f = Future()
            try:
                f.set_result(fn(*args))
            finally:
                os.environ.clear(); os.environ.update(env0)
            return f

    for name in ("TOPO_MCP_CANONICAL_THREADS", "TOPO_MCP_THREADS", "GDAL_NUM_THREADS", "TOPO_MCP_UI_AUTOOPEN",
                 "TOPO_MCP_CLIENT"):                       # _worker los fija; se restauran al terminar
        monkeypatch.setenv(name, os.environ.get(name, "x"))
    monkeypatch.delenv("TOPO_MCP_CANONICAL_THREADS")
    monkeypatch.setattr(s, "process_terrain", fake_terrain)
    monkeypatch.setattr(batch, "ProcessPoolExecutor", FakePool)
    monkeypatch.setattr(batch, "free_ram_bytes", lambda: 64 * 1024 ** 3)
    r = batch.run([Path("a.laz"), Path("b.laz")], [1_000_000] * 2, {}, 2)
    assert r["plan"]["workers"] == 2 and r["plan"]["threads_per_worker"] >= 2 and r["ok"] == 2
    assert [k for _, k in seen] == [1, 1]
    assert "TOPO_MCP_CANONICAL_THREADS" not in os.environ
    # Los hijos se crean con «spawn» en todas las plataformas (con «fork», el lote se colgaba en Linux).
    assert len(contexts) == 1 and contexts[0].get_start_method() == "spawn"
    seen.clear()
    r = batch.run([Path("a.laz"), Path("b.laz")], [1_000_000] * 2, {}, 1)
    assert r["plan"]["workers"] == 1 and r["ok"] == 2
    assert [k for _, k in seen] == [2, 2]
