"""E/S LAS/LAZ en paralelo (laspy + lazrs) con el mismo formato de array que PDAL.

PDAL descomprime y comprime LAZ en un solo hilo (14,6 M puntos: 9,2 s de lectura y 24,8 s de
escritura). lazrs reparte los bloques de LAZ entre todos los núcleos. Este módulo produce un array
estructurado con los nombres de dimensión de PDAL (X, Y, Z, Classification, GpsTime...), para que
el resto del código no distinga el origen, y escribe conservando cabecera, CRS y formato de punto
de un archivo de referencia. Si algo no encaja, quien lo llama usa PDAL.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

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


def _fields(point_format) -> list[tuple[str, Any]]:
    names = set(point_format.dimension_names)
    fields: list[tuple[str, Any]] = [("X", np.float64), ("Y", np.float64), ("Z", np.float64)]
    fields += [(pd_name, dt) for pd_name, lp_name, dt in _MAP if lp_name in names]
    if "scan_angle" in names or "scan_angle_rank" in names:
        fields.append(("ScanAngleRank", np.float32))
    return fields


def _fill(out: np.ndarray, las) -> None:
    """Copia un LasData o ScaleAwarePointRecord en 'out' (array estructurado con nombres de PDAL); solo las
    dimensiones que tiene 'out'."""
    names = set(las.point_format.dimension_names)
    have = set(out.dtype.names)
    out["X"], out["Y"], out["Z"] = las.x, las.y, las.z
    for pd_name, lp_name, _ in _MAP:
        if lp_name in names and pd_name in have:
            out[pd_name] = las[lp_name]
    if "ScanAngleRank" in have:
        if "scan_angle" in names:
            out["ScanAngleRank"] = np.asarray(las["scan_angle"]) * _SCAN_ANGLE_SCALE
        elif "scan_angle_rank" in names:
            out["ScanAngleRank"] = las["scan_angle_rank"]


# H37 (palanca 2): dimensiones que usan las etapas de una tesela de F3d (ruido, SMRF/ELM, refinado, rejillas de
# huecos y TIN con su hash de GpsTime). Las demás (intensidad, RGB, ángulo...) no se cargan: el núcleo se escribe
# releyendo la tesela por bloques con la clase calculada (copy_with_classes), con todos sus campos intactos.
TILE_DIMS = ("X", "Y", "Z", "GpsTime", "Classification", "ReturnNumber", "NumberOfReturns")


def _to_array(las) -> np.ndarray:
    """LasData o ScaleAwarePointRecord -> array estructurado con nombres de PDAL."""
    out = np.empty(len(las.x), dtype=_fields(las.point_format))
    _fill(out, las)
    return out


CHUNK = 5_000_000


def read(path: Path, dims: tuple[str, ...] | None = None) -> np.ndarray:
    """Nube completa por bloques sobre un array ya reservado (H37): el pico es el array (57 B/punto en el
    formato 7) más un bloque, no la nube de laspy y sus coordenadas escaladas además del array (138 B/punto).
    Mismos valores que leyendo de una vez. dims: solo esas dimensiones (nombres de PDAL), p. ej. las que
    usa el teselado (TILE_DIMS); las demás no se cargan."""
    with laspy.open(str(path), laz_backend=_BACKEND) as f:
        n = int(f.header.point_count)
        fields = _fields(f.header.point_format)
        if dims is not None:
            fields = [fd for fd in fields if fd[0] in dims]
        out = np.empty(n, dtype=fields)
        a = 0
        for ch in f.chunk_iterator(CHUNK):
            _fill(out[a:a + len(ch)], ch)
            a += len(ch)
    if a != n:
        raise ValueError(f"{path.name}: la cabecera dice {n} puntos y se leyeron {a}.")
    return out


def sample(path: Path, step: int) -> np.ndarray:
    """Uno de cada 'step' puntos (empezando por el primero, como filters.decimation), leyendo por
    bloques: la memoria es la de la muestra, no la de la nube."""
    parts, start = [], 0
    with laspy.open(str(path), laz_backend=_BACKEND) as f:
        for ch in f.chunk_iterator(CHUNK):
            first = (-start) % step
            if first < len(ch):
                parts.append(_to_array(ch[first::step]))
            start += len(ch)
    return np.concatenate(parts) if parts else np.empty(0)


def class_counts(path: Path) -> dict[str, int]:
    """Conteo por clase leyendo solo la clasificación, por bloques (nubes grandes)."""
    from .pdal_engine import ASPRS_CLASSES
    tot: dict[int, int] = {}
    with laspy.open(str(path), laz_backend=_BACKEND) as f:
        for ch in f.chunk_iterator(CHUNK):
            u, c = np.unique(np.asarray(ch.classification), return_counts=True)
            for k, v in zip(u, c):
                tot[int(k)] = tot.get(int(k), 0) + int(v)
    return {f"{k} {ASPRS_CLASSES.get(k, 'Usuario')}": v for k, v in sorted(tot.items())}


def _header_like(h) -> laspy.LasHeader:
    new = laspy.LasHeader(point_format=h.point_format, version=h.version)
    new.scales, new.offsets, new.vlrs = h.scales, h.offsets, h.vlrs
    try:
        new.global_encoding = h.global_encoding
    except Exception:  # noqa: BLE001
        pass
    return new


def split(path: Path, boxes: list[tuple[float, float, float, float]], outs: list[Path]) -> list[int]:
    """Reparte la nube en varias (una por caja [minx, miny, maxx, maxy], cerradas; un punto puede ir
    a varias si las cajas se solapan) en una sola pasada por bloques, con la misma cabecera, escala
    y desplazamiento que el origen: los enteros almacenados no cambian (H28)."""
    counts = [0] * len(boxes)
    with laspy.open(str(path), laz_backend=_BACKEND) as f:
        hdr = f.header
        writers = [laspy.open(str(o), mode="w", header=_header_like(hdr), do_compress=o.suffix.lower() == ".laz",
                              laz_backend=_BACKEND) for o in outs]
        try:
            for ch in f.chunk_iterator(CHUNK):
                x, y = np.asarray(ch.x), np.asarray(ch.y)
                for i, (x0, y0, x1, y1) in enumerate(boxes):
                    m = (x >= x0) & (x <= x1) & (y >= y0) & (y <= y1)
                    if m.any():
                        writers[i].write_points(ch[m]); counts[i] += int(m.sum())
        finally:
            for w in writers:
                w.close()
    return counts


def _record(arr: np.ndarray, header) -> laspy.ScaleAwarePointRecord:
    rec = laspy.ScaleAwarePointRecord.zeros(len(arr), header=header)
    names = set(header.point_format.dimension_names)
    rec.x, rec.y, rec.z = arr["X"], arr["Y"], arr["Z"]
    have = set(arr.dtype.names)
    for pd_name, lp_name, _ in _MAP:
        if lp_name in names and pd_name in have:
            rec[lp_name] = arr[pd_name]
    if "ScanAngleRank" in have:
        if "scan_angle" in names:
            rec["scan_angle"] = np.round(arr["ScanAngleRank"] / _SCAN_ANGLE_SCALE).astype(np.int16)
        elif "scan_angle_rank" in names:
            rec["scan_angle_rank"] = np.round(arr["ScanAngleRank"]).astype(np.int8)
    return rec


def write_like(arr: np.ndarray, out: Path, like: Path) -> int:
    """Escribe 'arr' con la cabecera (formato, escala, desplazamiento, VLR/CRS) de 'like'."""
    with laspy.open(str(like)) as f:
        h = f.header
    new = laspy.LasData(_header_like(h))
    new.points = _record(arr, new.header)
    new.update_header()
    compress = out.suffix.lower() == ".laz"
    new.write(str(out), do_compress=compress, laz_backend=_BACKEND if compress else None)
    return len(arr)


class Appender:
    """Escritura incremental de arrays en un LAS/LAZ con la cabecera de 'like' (teselado, F3d)."""

    def __init__(self, out: Path, like: Path):
        with laspy.open(str(like)) as f:
            self._header = _header_like(f.header)
        self._w = laspy.open(str(out), mode="w", header=self._header, do_compress=out.suffix.lower() == ".laz",
                             laz_backend=_BACKEND)
        self.count = 0

    def write(self, arr: np.ndarray) -> None:
        if len(arr):
            self._w.write_points(_record(arr, self._w.header))
            self.count += len(arr)

    def copy_with_classes(self, src: Path, classes: np.ndarray, keep) -> int:
        """Añade los puntos de 'src' (mismo formato y cabecera que el destino) con la clase 'classes' (en el orden
        del archivo) y solo los que cumplan keep(x, y) -> máscara. Por bloques: los registros se copian tal
        cual (mismos enteros y campos) salvo la clase. Devuelve los puntos escritos."""
        a = written = 0
        with laspy.open(str(src), laz_backend=_BACKEND) as f:
            for ch in f.chunk_iterator(CHUNK):
                ch.classification[:] = classes[a:a + len(ch)]
                m = keep(np.asarray(ch.x), np.asarray(ch.y))
                a += len(ch)
                if m.any():
                    self._w.write_points(ch[m]); written += int(m.sum())
        if a != len(classes):
            raise ValueError(f"{src.name}: {a} puntos en el archivo y {len(classes)} clases.")
        self.count += written
        return written

    def close(self) -> None:
        self._w.close()
