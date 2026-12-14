"""Procesamiento por lotes en paralelo: un proceso por archivo/tesela.

PDAL ejecuta SMRF, ELM y la triangulación en un solo hilo; la forma de usar todos los núcleos
con varias teselas es procesarlas a la vez en procesos separados. El número de procesos se
limita por la RAM libre (se estima ~260 bytes por punto en el pico de un flujo completo) y los
hilos de las partes ya paralelas (vecinos del filtro de ruido, GDAL) se reparten entre procesos
para que no compitan.
"""

from __future__ import annotations

import ctypes
import multiprocessing
import os
import platform
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

# Pico de memoria (privada) por punto, medido con cfb441e (2026-10-23) en un recorte DJI de 11,6 M puntos, perfil
# ondulado. Margen declarado: +8 % más MEMORY_MARGIN_BYTES. Dos bases distintas:
# - flujo SIN teselar (classify_ground, process_terrain entero...): pico / puntos de la nube = 276 B/punto -> 298;
# - una tesela de F3d: (pico durante la tesela − memoria al empezarla) / puntos de la tesela con su buffer = 217-244
#   B/punto (máx. 244) -> 264. La comprobación de cada tesela mide la memoria disponible en ese momento, que ya
#   descuenta lo que el proceso tiene ocupado.
# (H39: antes 310 para todo, calibrado con 287 B/punto en base «puntos del recorte», que no es la de ninguna de las dos.)
BYTES_PER_POINT_PEAK = 298
TILE_BYTES_PER_POINT_PEAK = 264
MEMORY_MARGIN_BYTES = 1024 ** 3


def check_memory(points: int, area_m2: float | None, name: str, allow_large: bool = False,
                 bytes_per_point: int | None = None) -> dict[str, Any]:
    """Estima la RAM de procesar la nube ANTES de leerla (puntos de la cabecera × B/punto + margen)
    y la compara con la RAM DISPONIBLE. Si no cabe, ToolError con las cifras y una tesela sugerida,
    salvo allow_large=True (el usuario asume el riesgo de quedarse sin memoria)."""
    from .workspace import ToolError
    bpp = bytes_per_point or BYTES_PER_POINT_PEAK
    need = points * bpp + MEMORY_MARGIN_BYTES
    avail = free_ram_bytes()
    info = {"points": points, "estimated_gb": round(need / 1e9, 1), "available_gb": round(avail / 1e9, 1),
            "fits": need <= avail}
    if info["fits"] or allow_large:
        return info
    dens = points / area_m2 if area_m2 else None
    raise ToolError(
        f"{name}: procesarla entera necesitaría ~{info['estimated_gb']} GB de RAM ({points:,} puntos × "
        f"{bpp} B + margen) y hay {info['available_gb']} GB disponibles. No se ha leído nada. "
        + (_tiling_advice(points, area_m2, dens, avail) if dens else
           "Para el MDT, process_terrain procesa este mismo archivo por teselas (tiling='auto'); "
           "también puedes recortarla con clip o reducirla con thin. ")
        + "Si sabes lo que haces, allow_large=True salta esta comprobación.")


def _tiling_advice(points: int, area_m2: float, dens: float, avail: int) -> str:
    """Consejo coherente con lo que process_terrain aplicará de verdad (H37): lado en múltiplos de la red
    canónica de su densidad y el buffer canónico con la ventana por defecto (más si la del perfil lo pide)."""
    from . import pdal_engine as eng
    from . import tiling
    canon = eng.canonical_tile_m(dens)
    buf = eng.canonical_buffer(18.0, canon)   # ventana por defecto de SMRF (18 m); el perfil puede pedir más
    side = tiling.lattice_side(tiling.tile_side(points, area_m2, buf, avail), canon)
    fit = tiling.check_tile_memory(points, area_m2, side, buf, avail)
    head = (f"Con su densidad (~{dens:.0f} pts/m²) la red canónica es de {canon:g} m: process_terrain (tiling='auto') "
            f"la procesa por teselas de {side:g} m (múltiplos de {canon:g} m; tile_size_m se ajusta hacia abajo a "
            f"ese múltiplo) con ≥ {buf:g} m de buffer, ~{fit['points'] / 1e6:.0f} M de puntos y ~{fit['estimated_gb']} GB "
            "por tesela. ")
    if fit["fits"]:
        return head + "También puedes recortarla con clip. "
    return head + ("Ni esa tesela mínima cabe en la RAM disponible: libera memoria, recorta la nube con clip o "
                   "redúcela con thin (esto último cambia los datos). ")


def free_ram_bytes() -> int:
    if platform.system() == "Windows":
        class MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MS(); m.dwLength = ctypes.sizeof(MS)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        # H37: también la memoria COMPROMETIDA disponible (límite de commit − comprometida). Con otras aplicaciones
        # abiertas puede ser menor que la física libre, y al agotarse el proceso muere sin traza (C, 2026-10-22).
        return int(min(m.ullAvailPhys, m.ullAvailPageFile))
    try:
        return int(os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE"))
    except (ValueError, OSError, AttributeError):
        return 8 * 1024 ** 3


def plan_workers(points: list[int], requested: int | None = None) -> dict[str, Any]:
    cpus = os.cpu_count() or 1
    peak = max(points) * BYTES_PER_POINT_PEAK if points else 1
    by_ram = max(1, int(free_ram_bytes() * 0.8 // peak))
    workers = min(requested or cpus, cpus, by_ram, max(len(points), 1))
    return {"workers": workers, "threads_per_worker": max(1, cpus // workers), "cpus": cpus,
            "limited_by_ram": by_ram < min(requested or cpus, cpus, len(points)),
            "est_peak_gb_per_worker": round(peak / 1e9, 1), "free_ram_gb": round(free_ram_bytes() / 1e9, 1)}


def _worker(path: str, kwargs: dict[str, Any], threads: int, single_canonical: bool = False,
            parent_job: str | None = None) -> dict[str, Any]:
    if parent_job:                                     # H53: el process_batch padre, en el registro del hijo
        from .workspace import PARENT_ENV
        os.environ[PARENT_ENV] = parent_job
    os.environ["TOPO_MCP_THREADS"] = str(threads)
    if single_canonical:
        # H39 (C1 de la DT): con varios procesos, cada uno con k = 1 en las teselas canónicas. plan_workers reparte la
        # RAM sin el pico del segundo hilo, la guardia de un proceso no ve lo que reservan los demás y agotar la
        # memoria comprometida mata el proceso sin traza (H37). Con un solo proceso, k = 2 sigue.
        os.environ["TOPO_MCP_CANONICAL_THREADS"] = "1"
    os.environ["GDAL_NUM_THREADS"] = str(threads)
    os.environ["TOPO_MCP_UI_AUTOOPEN"] = "0"           # el panel ya lo abrió el proceso principal
    os.environ.setdefault("TOPO_MCP_CLIENT", "lote")
    t = time.time()
    from . import server
    try:
        res = server.process_terrain(path, **kwargs)
        import json
        summary = json.loads(res[1])
        return {"path": path, "ok": True, "seconds": round(time.time() - t, 1),
                "products": summary.get("products"), "profile": summary.get("terrain", {}).get("profile"),
                "resolution_m": summary.get("resolution_m"), "contour_interval_m": summary.get("contour_interval_m")}
    except Exception as e:  # noqa: BLE001 - un archivo malo no detiene el lote
        return {"path": path, "ok": False, "seconds": round(time.time() - t, 1), "error": str(e)}


def run(paths: list[Path], points: list[int], kwargs: dict[str, Any], workers: int | None,
        on_done=None, parent_job: str | None = None) -> dict[str, Any]:
    plan = plan_workers(points, workers)
    results: list[dict[str, Any]] = []
    t = time.time()
    if plan["workers"] == 1:
        for p in paths:
            results.append(_worker(str(p), kwargs, plan["threads_per_worker"]))
            if on_done:
                on_done(len(results), len(paths), results[-1])
    else:
        # Siempre «spawn», también en Linux y macOS: _worker fija GDAL_NUM_THREADS, TOPO_MCP_THREADS, etc.
        # antes de importar el servidor, lo que solo vale en un proceso nuevo. Con «fork» (el defecto de
        # Linux hasta Python 3.13), el hijo copia el padre con GDAL ya cargado y sus hilos y bloqueos a
        # medias, y el lote puede quedarse colgado: pasaba en la CI de Linux con test_h53.
        with ProcessPoolExecutor(max_workers=plan["workers"],
                                 mp_context=multiprocessing.get_context("spawn")) as ex:
            futs = [ex.submit(_worker, str(p), kwargs, plan["threads_per_worker"], True, parent_job) for p in paths]
            for f in as_completed(futs):
                results.append(f.result())
                if on_done:
                    on_done(len(results), len(paths), results[-1])
    return {"plan": plan, "seconds": round(time.time() - t, 1), "files": len(paths),
            "ok": sum(r["ok"] for r in results), "failed": [r for r in results if not r["ok"]],
            "results": sorted(results, key=lambda r: r["path"])}
