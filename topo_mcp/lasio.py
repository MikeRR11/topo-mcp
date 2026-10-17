"""E/S LAS/LAZ en paralelo (laspy + lazrs) con el mismo formato de array que PDAL.

PDAL descomprime y comprime LAZ en un solo hilo (14,6 M puntos: 9,2 s de lectura y 24,8 s de
escritura). lazrs reparte los bloques de LAZ entre todos los núcleos. Este módulo produce un array
estructurado con los nombres de dimensión de PDAL (X, Y, Z, Classification, GpsTime...), para que
el resto del código no distinga el origen, y escribe conservando cabecera, CRS y formato de punto
de un archivo de referencia. Si algo no encaja, quien lo llama usa PDAL.
"""

from __future__ import annotations

from pathlib import Path

import laspy
import numpy as np

_BACKEND = laspy.LazBackend.LazrsParallel if laspy.LazBackend.LazrsParallel.is_available() else None

# nombre PDAL -> nombre laspy
_MAP = [
    ("Intensity", "intensity", np.uint16), ("ReturnNumber", "return_number", np.uint8),
    ("NumberOfReturns", "number_of_returns", np.uint8), ("ScanDirectionFlag", "scan_direction_flag", np.uint8),
    ("EdgeOfFlightLine", "edge_of_flight_line", np.uint8), ("Classification", "classification", np.uint8),
    ("Synthetic", "synthetic", np.uint8), ("KeyPoint", "key_point", np.uint8), ("Withheld", "withheld", np.uint8),
    ("Overlap", "overlap", np.uint8), ("UserData", "user_data", np.uint8),
    ("PointSourceId", "point_source_id", np.uint16), ("GpsTime", "gps_time", np.float64),
    ("ScanChannel", "scanner_channel", np.uint8), ("Red", "red", np.uint16), ("Green", "green", np.uint16),
    ("Blue", "blue", np.uint16), ("Infrared", "nir", np.uint16),
]
_SCAN_ANGLE_SCALE = 0.006   # LAS 1.4, formatos 6-10: grados = valor × 0,006


def available() -> bool:
    return _BACKEND is not None


def read(path: Path) -> np.ndarray:
    las = laspy.read(str(path), laz_backend=_BACKEND)
    names = set(las.point_format.dimension_names)
    fields = [("X", np.float64), ("Y", np.float64), ("Z", np.float64)]
    cols = [np.asarray(las.x), np.asarray(las.y), np.asarray(las.z)]
    for pd_name, lp_name, dt in _MAP:
        if lp_name in names:
            fields.append((pd_name, dt)); cols.append(np.asarray(las[lp_name]))
    if "scan_angle" in names:
        fields.append(("ScanAngleRank", np.float32)); cols.append(np.asarray(las["scan_angle"]) * _SCAN_ANGLE_SCALE)
    elif "scan_angle_rank" in names:
        fields.append(("ScanAngleRank", np.float32)); cols.append(np.asarray(las["scan_angle_rank"]))
    out = np.empty(len(las.x), dtype=fields)
    for (n, _), c in zip(fields, cols):
        out[n] = c
    return out


def write_like(arr: np.ndarray, out: Path, like: Path) -> int:
    """Escribe 'arr' con la cabecera (formato, escala, desplazamiento, VLR/CRS) de 'like'."""
    with laspy.open(str(like)) as f:
        h = f.header
    new = laspy.LasData(laspy.LasHeader(point_format=h.point_format, version=h.version))
    new.header.scales = h.scales
    new.header.offsets = h.offsets
    new.header.vlrs = h.vlrs
    try:
        new.header.global_encoding = h.global_encoding
    except Exception:  # noqa: BLE001
        pass
    names = set(new.point_format.dimension_names)
    new.points = laspy.ScaleAwarePointRecord.zeros(len(arr), header=new.header)
    new.x, new.y, new.z = arr["X"], arr["Y"], arr["Z"]
    have = set(arr.dtype.names)
    for pd_name, lp_name, _ in _MAP:
        if lp_name in names and pd_name in have:
            new[lp_name] = arr[pd_name]
    if "ScanAngleRank" in have:
        if "scan_angle" in names:
            new["scan_angle"] = np.round(arr["ScanAngleRank"] / _SCAN_ANGLE_SCALE).astype(np.int16)
        elif "scan_angle_rank" in names:
            new["scan_angle_rank"] = np.round(arr["ScanAngleRank"]).astype(np.int8)
    new.update_header()
    compress = out.suffix.lower() == ".laz"
    new.write(str(out), do_compress=compress, laz_backend=_BACKEND if compress else None)
    return len(arr)
