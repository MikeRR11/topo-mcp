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

ABI_VERSION = 2
BUILD_STATS_LEN = 18
CHECK_LEN = 12
EXACT_LEN = 8
_ERRORS = {1: "puntero nulo", 2: "argumentos fuera de rango", 3: "error de escritura", 4: "ruta no UTF-8",
           5: "falló una autocomprobación interna del núcleo"}
BUILD_KEYS = ("nodes", "faces", "domain_nodes", "isolated_nodes_omitted", "boundary_nodes", "insertions", "flips",
              "final_over_tol", "stale_rescans", "locate_fail", "max_err_m", "rms_m", "mean_m", "area2_cells",
              "tin0_faces", "max_heap")
_INT_KEYS = set(BUILD_KEYS) - {"max_err_m", "rms_m", "mean_m"}
_LIB: ctypes.CDLL | None = None

_f64p = ctypes.POINTER(ctypes.c_double)
_u8p = ctypes.POINTER(ctypes.c_uint8)
_u32p = ctypes.POINTER(ctypes.c_uint32)
_u64p = ctypes.POINTER(ctypes.c_uint64)
_i32p = ctypes.POINTER(ctypes.c_int32)
_charp = ctypes.c_char_p
_u64 = ctypes.c_uint64
_f64 = ctypes.c_double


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
                        "python scripts/build_core.py (necesita un entorno con Rust; ver docs/herramientas.md, "
                        "export_surface).")
    lb = ctypes.CDLL(str(p))
    lb.tc_abi_version.restype = ctypes.c_uint32
    if lb.tc_abi_version() != ABI_VERSION:
        raise ToolError(f"{p.name} es de otra versión de la interfaz ({lb.tc_abi_version()}, se espera "
                        f"{ABI_VERSION}). Vuelve a compilarlo con: python scripts/build_core.py")
    lb.tc_tin_build.restype = ctypes.c_void_p
    lb.tc_tin_build.argtypes = [_f64p, _u8p, _u64, _u64, _f64, _f64p, _u64, _i32p]
    lb.tc_tin_write.restype = ctypes.c_int32
    lb.tc_tin_write.argtypes = [ctypes.c_void_p, _f64p, _u8p, _u64, _u64, _f64, _f64, _f64, _f64, ctypes.c_uint32,
                                _charp, _u64, _charp, _u64, _charp, _u64, _u64p]
    lb.tc_tin_free.restype = None
    lb.tc_tin_free.argtypes = [ctypes.c_void_p]
    lb.tc_tin_check.restype = ctypes.c_int32
    lb.tc_tin_check.argtypes = [_f64p, _u8p, _u64, _u64, _f64p, _f64p, _f64p, _u64, _u32p, _u64, ctypes.c_uint32,
                                _f64p, _u64]
    lb.tc_tin_check_exact.restype = ctypes.c_int32
    lb.tc_tin_check_exact.argtypes = [_f64p, _u8p, _u64, _u64, _f64p, _f64p, _f64p, _u64, _u32p, _u64, _f64p, _u64]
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


class Tin:
    """Superficie construida por el núcleo, pendiente de escribir. Guarda el MDT con el que se construyó."""

    def __init__(self, z: np.ndarray, valid: np.ndarray, tol: float):
        self.z, self.valid = _grid(z, valid)
        self._h = None
        lb = lib()
        st = (_f64 * BUILD_STATS_LEN)()
        code = ctypes.c_int32(0)
        h = lb.tc_tin_build(self.z.ctypes.data_as(_f64p), self.valid.ctypes.data_as(_u8p), self.z.shape[0],
                            self.z.shape[1], float(tol), st, BUILD_STATS_LEN, ctypes.byref(code))
        _raise(code.value, "tin_build")
        if not h:
            raise RuntimeError("topo_core.tin_build: manejador nulo")
        self._h = h
        self.stats = {k: (int(v) if k in _INT_KEYS else float(v)) for k, v in zip(BUILD_KEYS, list(st))}

    def write(self, path: str | Path, x0: float, y0: float, dx: float, dy: float, xy_decimals: int,
              header: bytes, footer: bytes) -> int:
        if self._h is None:
            raise RuntimeError("superficie ya liberada")
        pb = str(path).encode("utf-8")
        n = _u64(0)
        code = lib().tc_tin_write(self._h, self.z.ctypes.data_as(_f64p), self.valid.ctypes.data_as(_u8p),
                                  self.z.shape[0], self.z.shape[1], x0, y0, dx, dy, int(xy_decimals), pb, len(pb),
                                  header, len(header), footer, len(footer), ctypes.byref(n))
        _raise(code, "tin_write")
        return int(n.value)

    def close(self) -> None:
        if self._h is not None:
            lib().tc_tin_free(self._h)
            self._h = None

    def __enter__(self) -> "Tin":
        return self

    def __exit__(self, *exc) -> bool:
        self.close()
        return False

    def __del__(self):
        if getattr(self, "_h", None) is not None and _LIB is not None:
            _LIB.tc_tin_free(self._h)
            self._h = None


def _tin_args(z, valid, pr, pc, pz, faces):
    z, valid = _grid(z, valid)
    pr, pc, pz = (np.ascontiguousarray(a, dtype=np.float64) for a in (pr, pc, pz))
    faces = np.ascontiguousarray(faces, dtype=np.uint32).reshape(-1, 3)
    return (z, valid, pr, pc, pz, faces,
            (z.ctypes.data_as(_f64p), valid.ctypes.data_as(_u8p), z.shape[0], z.shape[1], pr.ctypes.data_as(_f64p),
             pc.ctypes.data_as(_f64p), pz.ctypes.data_as(_f64p), len(pr), faces.ctypes.data_as(_u32p), len(faces)))


def tin_check(z: np.ndarray, valid: np.ndarray, pr: np.ndarray, pc: np.ndarray, pz: np.ndarray,
              faces: np.ndarray, sub: int = 10) -> dict:
    """Compara un TIN (puntos en coordenadas de índice fila/columna del ráster, caras desde 0) con TIN₀ del
    ráster, en los nodos y en `sub × sub` muestras por cuadro (ver rust/topo_core/src/check.rs)."""
    *keep, args = _tin_args(z, valid, pr, pc, pz, faces)
    out = (_f64 * CHECK_LEN)()
    _raise(lib().tc_tin_check(*args, int(sub), out, CHECK_LEN), "tin_check")
    o = list(out)
    return {"max_err_nodes": o[0], "max_err_samples": o[1], "nodes_tin0": int(o[2]), "nodes_uncovered": int(o[3]),
            "samples_tin0": int(o[4]), "samples_uncovered": int(o[5]), "samples_outside_tin0": int(o[6]),
            "area_cells": o[7], "area_tin0_cells": o[8], "degenerate_faces": int(o[9]), "cw_faces": int(o[10]),
            "faces": int(o[11])}


def tin_check_exact(z: np.ndarray, valid: np.ndarray, pr: np.ndarray, pc: np.ndarray, pz: np.ndarray,
                    faces: np.ndarray) -> dict:
    """Error exacto |TIN − TIN₀| (recorte de cada triángulo de TIN₀ con cada cara) y áreas, en celdas."""
    *keep, args = _tin_args(z, valid, pr, pc, pz, faces)
    out = (_f64 * EXACT_LEN)()
    _raise(lib().tc_tin_check_exact(*args, out, EXACT_LEN), "tin_check_exact")
    o = list(out)
    return {"max_err": o[0], "area_cells": o[1], "area_tin0_cells": o[2], "area_tin0_covered_cells": o[3],
            "non_ccw_faces": int(o[4]), "faces": int(o[5]), "pieces": int(o[6]), "pairs": int(o[7])}
