"""Envoltorio ctypes del núcleo Rust `topo_core` (interfaz C; fuente en rust/topo_core).

La biblioteca no se versiona: la genera `python scripts/build_core.py` en topo_mcp/_lib/. Si falta, solo fallan
las funciones que la usan, con un error que dice cómo compilarla. Cada función del núcleo devuelve un código de
error, que aquí se convierte en excepción.
"""
from __future__ import annotations

import ctypes
import sys
from pathlib import Path

import numpy as np

from .workspace import ToolError

ABI_VERSION = 1
TIN_STATS_LEN = 24
CHECK_LEN = 12
_ERRORS = {1: "puntero nulo", 2: "argumentos fuera de rango", 3: "error de escritura", 4: "ruta no UTF-8"}
_LIB: ctypes.CDLL | None = None

_f64p = ctypes.POINTER(ctypes.c_double)
_u8p = ctypes.POINTER(ctypes.c_uint8)
_u32p = ctypes.POINTER(ctypes.c_uint32)
_u64p = ctypes.POINTER(ctypes.c_uint64)
_charp = ctypes.c_char_p


def lib_path() -> Path:
    name = ("topo_core.dll" if sys.platform == "win32"
            else "libtopo_core.dylib" if sys.platform == "darwin" else "libtopo_core.so")
    return Path(__file__).resolve().parent / "_lib" / name


def lib() -> ctypes.CDLL:
    """La biblioteca cargada (una vez por proceso)."""
    global _LIB
    if _LIB is not None:
        return _LIB
    p = lib_path()
    if not p.exists():
        raise ToolError(f"Falta el núcleo compilado {p.name} en {p.parent}. Compílalo con: "
                        "python scripts/build_core.py (necesita un entorno con Rust; ver docs).")
    lb = ctypes.CDLL(str(p))
    lb.tc_abi_version.restype = ctypes.c_uint32
    if lb.tc_abi_version() != ABI_VERSION:
        raise ToolError(f"{p.name} es de otra versión de la interfaz ({lb.tc_abi_version()}, se espera "
                        f"{ABI_VERSION}). Vuelve a compilarlo con: python scripts/build_core.py")
    lb.tc_tin_landxml.restype = ctypes.c_int32
    lb.tc_tin_landxml.argtypes = [
        _f64p, _u8p, ctypes.c_uint64, ctypes.c_uint64,
        ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_uint32,
        ctypes.c_double,
        _charp, ctypes.c_uint64, _charp, ctypes.c_uint64, _charp, ctypes.c_uint64,
        _u64p, ctypes.c_uint64]
    lb.tc_tin_check.restype = ctypes.c_int32
    lb.tc_tin_check.argtypes = [
        _f64p, _u8p, ctypes.c_uint64, ctypes.c_uint64,
        _f64p, _f64p, _f64p, ctypes.c_uint64, _u32p, ctypes.c_uint64,
        ctypes.c_uint32, _f64p, ctypes.c_uint64]
    _LIB = lb
    return lb


def _raise(code: int, what: str) -> None:
    if code != 0:
        raise RuntimeError(f"topo_core.{what}: {_ERRORS.get(code, f'código {code}')}")


def _grid(z: np.ndarray, valid: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    z = np.ascontiguousarray(z, dtype=np.float64)
    valid = np.ascontiguousarray(valid, dtype=np.uint8)
    if z.ndim != 2 or z.shape != valid.shape:
        raise ValueError("z y valid deben ser matrices 2D de la misma forma")
    return z, valid


def tin_landxml(z: np.ndarray, valid: np.ndarray, x0: float, y0: float, dx: float, dy: float,
                xy_decimals: int, tol: float, path: str | Path, header: bytes, footer: bytes) -> dict:
    """Escribe la superficie TIN en LandXML (ver rust/topo_core/src/tin.rs). `tol` es la cota interna de
    |TIN − TIN₀| (0 = TIN₀). Devuelve nodos, caras, bytes y el detalle del quadtree."""
    z, valid = _grid(z, valid)
    lb = lib()
    pb = str(path).encode("utf-8")
    st = (ctypes.c_uint64 * TIN_STATS_LEN)()
    code = lb.tc_tin_landxml(
        z.ctypes.data_as(_f64p), valid.ctypes.data_as(_u8p), z.shape[0], z.shape[1],
        x0, y0, dx, dy, int(xy_decimals), float(tol),
        pb, len(pb), header, len(header), footer, len(footer), st, TIN_STATS_LEN)
    _raise(code, "tin_landxml")
    s = list(st)
    return {"nodes": s[0], "faces": s[1], "bytes": s[2], "root_level": s[3], "balance_passes": s[4],
            "degenerate_faces": s[5], "leaves_by_level": s[8:24]}


def tin_check(z: np.ndarray, valid: np.ndarray, pr: np.ndarray, pc: np.ndarray, pz: np.ndarray,
              faces: np.ndarray, sub: int = 10) -> dict:
    """Compara un TIN (puntos en coordenadas de índice fila/columna del ráster, caras desde 0) con TIN₀ del
    ráster, en los nodos y en `sub × sub` muestras por cuadro (ver rust/topo_core/src/check.rs)."""
    z, valid = _grid(z, valid)
    pr, pc, pz = (np.ascontiguousarray(a, dtype=np.float64) for a in (pr, pc, pz))
    faces = np.ascontiguousarray(faces, dtype=np.uint32).reshape(-1, 3)
    lb = lib()
    out = (ctypes.c_double * CHECK_LEN)()
    code = lb.tc_tin_check(
        z.ctypes.data_as(_f64p), valid.ctypes.data_as(_u8p), z.shape[0], z.shape[1],
        pr.ctypes.data_as(_f64p), pc.ctypes.data_as(_f64p), pz.ctypes.data_as(_f64p), len(pr),
        faces.ctypes.data_as(_u32p), len(faces), int(sub), out, CHECK_LEN)
    _raise(code, "tin_check")
    o = list(out)
    return {"max_err_nodes": o[0], "max_err_samples": o[1], "nodes_tin0": int(o[2]), "nodes_uncovered": int(o[3]),
            "samples_tin0": int(o[4]), "samples_uncovered": int(o[5]), "samples_outside_tin0": int(o[6]),
            "area_cells": o[7], "area_tin0_cells": o[8], "degenerate_faces": int(o[9]), "cw_faces": int(o[10]),
            "faces": int(o[11])}
