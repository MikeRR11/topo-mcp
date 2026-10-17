"""Medición limpia de rendimiento: ruido -> suelo -> MDT de cada tesela, con desglose por etapa.

    python bench/perf.py --tiles 4512 4515 --reps 3

Cada repetición corre en un proceso nuevo, con la nube en bruto del arnés (todas las clases a 1)
y la configuración `actual`. Se miden:
  - el tiempo de pared de cada herramienta (clean_noise, classify_ground, create_surface);
  - el tiempo EXCLUSIVO de las funciones internas (lectura, escritura, pipelines PDAL, ruido,
    refinado, control de huecos...), interceptadas sin cambiar el código. Una pipeline PDAL
    mezcla lectura y cómputo (p. ej. lectura + SMRF): su parte de E/S se estima con una lectura
    pura del mismo archivo (`io_probe`);
  - el tiempo de CPU del proceso (usuario + núcleo) / pared = núcleos usados en promedio;
  - la memoria pico del proceso (PeakWorkingSetSize, incluye las reservas nativas de PDAL/GDAL).
Mide con la caché de archivos del sistema ya caliente (los archivos se leen en cada repetición).
No ejecutes nada más mientras mide. Windows solamente (usa la API del sistema).
"""

from __future__ import annotations

import argparse
import ctypes
import functools
import json
import os
import statistics
import subprocess
import sys
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BENCH = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


# --------------------------------------------------------------------------- recursos del proceso

class _PMC(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]


_K32 = ctypes.WinDLL("kernel32", use_last_error=True)
_K32.GetCurrentProcess.restype = wintypes.HANDLE  # pseudo-handle -1: con int de 32 bits sería inválido
_K32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PMC), wintypes.DWORD]
_K32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4


def _proc():
    return _K32.GetCurrentProcess()


def peak_rss_gb() -> float:
    c = _PMC(); c.cb = ctypes.sizeof(c)
    if not _K32.K32GetProcessMemoryInfo(_proc(), ctypes.byref(c), c.cb):
        raise OSError(ctypes.get_last_error(), "GetProcessMemoryInfo")
    return round(c.PeakWorkingSetSize / 2 ** 30, 2)


def cpu_seconds() -> float:
    ft = [wintypes.FILETIME() for _ in range(4)]
    if not _K32.GetProcessTimes(_proc(), *[ctypes.byref(f) for f in ft]):
        raise OSError(ctypes.get_last_error(), "GetProcessTimes")
    to_s = lambda f: ((f.dwHighDateTime << 32) | f.dwLowDateTime) / 1e7  # noqa: E731
    return to_s(ft[2]) + to_s(ft[3])


# --------------------------------------------------------------------------- tiempos exclusivos

_STACK: list[list[float]] = []
TIMES: dict[str, float] = {}


def _timed(name, fn):
    @functools.wraps(fn)
    def w(*a, **k):
        _STACK.append([0.0])
        t = time.perf_counter()
        try:
            return fn(*a, **k)
        finally:
            el = time.perf_counter() - t
            child = _STACK.pop()[0]
            TIMES[name] = TIMES.get(name, 0.0) + el - child
            if _STACK:
                _STACK[-1][0] += el
    return w


def instrument() -> None:
    from topo_mcp import ground, noise, pdal_engine as eng, quality, terrain
    for mod, names in ((eng, ["read_cloud", "read_arrays", "write_array", "run_on_array", "run", "quickinfo",
                              "class_counts", "summarize_output", "reader_metadata"]),
                       (noise, ["statistical"]), (ground, ["refine"]),
                       (quality, ["analyze", "write_gaps_vector", "write_raster"]),
                       (terrain, ["raster_stats", "fill_nodata"])):
        for n in names:
            if hasattr(mod, n):
                setattr(mod, n, _timed(f"{mod.__name__.split('.')[-1]}.{n}", getattr(mod, n)))


# --------------------------------------------------------------------------- una repetición

def one_rep(raw: Path) -> dict:
    from topo_mcp import env
    env.configure()
    import pdal
    instrument()
    from topo_mcp import server as s
    t_all, c_all = time.perf_counter(), cpu_seconds()
    out, created = {}, []
    for name, call in (("clean_noise", lambda p: s.clean_noise(str(p))),
                       ("classify_ground", lambda p: s.classify_ground(str(p), profile="auto")),
                       ("create_surface", lambda p: s.create_surface(str(p), kind="dtm", resolution=1.0))):
        TIMES.clear()
        t, c = time.perf_counter(), cpu_seconds()
        r = call(created[-1] if created else raw)
        wall = time.perf_counter() - t
        out[name] = {"wall_s": round(wall, 2), "cpu_s": round(cpu_seconds() - c, 1),
                     "cores_used": round((cpu_seconds() - c) / wall, 2),
                     "parts_exclusive_s": {k: round(v, 2) for k, v in sorted(TIMES.items(), key=lambda kv: -kv[1])},
                     "other_s": round(wall - sum(TIMES.values()), 2)}
        created.append(Path(r["output"]))
        for k in ("confidence_raster", "gaps_vector"):
            if r.get("gap_control", {}).get(k):
                created.append(Path(r["gap_control"][k]))
    # E/S pura de referencia: lectura con PDAL y con lazrs de la nube en bruto
    t = time.perf_counter()
    p = pdal.Pipeline(json.dumps([{"type": "readers.las", "filename": str(raw)}])); p.execute()
    probe = {"pdal_read_raw_s": round(time.perf_counter() - t, 2), "points": int(len(p.arrays[0]))}
    from topo_mcp import lasio
    t = time.perf_counter(); lasio.read(raw); probe["lazrs_read_raw_s"] = round(time.perf_counter() - t, 2)
    res = {"total_wall_s": round(time.perf_counter() - t_all, 2), "total_cpu_s": round(cpu_seconds() - c_all, 1),
           "peak_rss_gb": peak_rss_gb(), "tools": out, "io_probe": probe}
    for f in created:  # no acumular salidas en la caché
        for g in [f, *f.parent.glob(f.stem + ".*")] if f.suffix else [f]:
            try:
                g.unlink()
            except OSError:
                pass
    return res


# --------------------------------------------------------------------------- orquestación

def _median(reps: list[dict]) -> dict:
    med = {"total_wall_s": statistics.median(r["total_wall_s"] for r in reps),
           "total_cpu_s": statistics.median(r["total_cpu_s"] for r in reps),
           "peak_rss_gb": max(r["peak_rss_gb"] for r in reps), "tools": {}}
    for tool in reps[0]["tools"]:
        rs = [r["tools"][tool] for r in reps]
        parts = sorted({k for r in rs for k in r["parts_exclusive_s"]})
        med["tools"][tool] = {"wall_s": statistics.median(r["wall_s"] for r in rs),
                              "cores_used": statistics.median(r["cores_used"] for r in rs),
                              "parts_exclusive_s": {k: statistics.median(r["parts_exclusive_s"].get(k, 0.0) for r in rs)
                                                    for k in parts},
                              "other_s": statistics.median(r["other_s"] for r in rs)}
    return med


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tiles", nargs="*")
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--_child", type=Path, help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args._child:
        print(json.dumps(one_rep(args._child)), flush=True)
        return
    ds = json.loads((BENCH / "datasets.json").read_text(encoding="utf-8"))
    cache = Path(ds.get("cache_dir", BENCH / "cache"))
    tiles = [t for t in ds["tiles"] if not t.get("holdout") and (not args.tiles or t["name"] in args.tiles)]
    res = {"date": datetime.now().isoformat(timespec="seconds"), "cpu_logical": os.cpu_count(),
           "note": "Caché de archivos del sistema caliente; un proceso nuevo por repetición.", "tiles": {}}
    for t in tiles:
        raw = cache / f"{t['name']}_bruta.laz"
        if not raw.exists():
            raise SystemExit(f"Falta {raw}: ejecuta antes run_bench.py para crear la nube en bruto.")
        reps = []
        for i in range(args.reps):
            p = subprocess.run([sys.executable, __file__, "--_child", str(raw)], capture_output=True, text=True,
                               env={**os.environ, "TOPO_MCP_UI_AUTOOPEN": "0"})
            if p.returncode:
                raise SystemExit(p.stderr[-3000:])
            r = json.loads(p.stdout.strip().splitlines()[-1])
            reps.append(r)
            print(f"{t['name']} rep {i + 1}: {r['total_wall_s']} s  CPU {r['total_cpu_s']} s  RAM pico {r['peak_rss_gb']} GB  "
                  + "  ".join(f"{k} {v['wall_s']} s" for k, v in r["tools"].items()), flush=True)
        res["tiles"][t["name"]] = {"reps": reps, "median": _median(reps)}
    out = BENCH / "results" / f"{datetime.now():%Y%m%d_%H%M%S}_perf.json"
    out.write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")
    print("resultado:", out)


if __name__ == "__main__":
    main()
