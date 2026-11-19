"""H60 paso 1: control de calidad de una entrega LiDAR tal como se entrega (uno o varios LAS/LAZ).

Sin umbrales normativos: los valores los da el usuario en `spec`, los de su contrato. Sin `spec`, solo se mide. Lo que no
se puede evaluar nunca cuenta como cumplido.

Definiciones:
- Densidad: primeros retornos (return_number == 1) por m² y celda, sin withheld, sin solape (bit overlap u
  overlap_classes) y sin ruido (noise_classes). Se informan siempre tres lecturas: primeros retornos, suelo (clase 2, sin
  withheld ni solape) y todos los puntos. La spec debe decir cuál exige (density_basis).
- Área: el aoi (celdas con el centro dentro) o, sin aoi, la huella con datos con sus agujeros interiores rellenos; lo que
  conecta con el exterior de la huella no se evalúa.
- Hueco: componente conexa (8 vecinos) de celdas del área sin ningún primer retorno que no sea withheld ni ruido; el
  solape (bit overlap u overlap_classes) cuenta, porque son medidas reales de la otra franja (solo la densidad lo excluye).
  Las void_exclusions (agua, zonas pactadas) salen del área y se declaran.
- Desajuste entre franjas: en cada celda con exactamente dos franjas (PointSourceId), un plano por mínimos cuadrados por
  franja con retornos únicos, sin ruido ni withheld, overlap_classes incluidas y ≥ 4 puntos por franja, evaluado en el
  centro de la celda. d = franja de PointSourceId menor − mayor. Celda lisa: la mayor pendiente de los dos planos <
  swath_max_slope_pct y la mayor desviación típica de sus residuos < swath_max_roughness_m.
- ANPS y regularidad por franja: primeros retornos sin ruido ni withheld, en el 95 % central de la coordenada transversal
  (eje de vuelo: ajuste lineal de x e y contra el tiempo GPS). ANPD = puntos / área ocupada en celdas de 1 m; ANPS =
  1/√ANPD; regularidad = % de celdas de 2 × ANPS con al menos un punto.
- Retornos por pulso: grupos (franja, tiempo GPS). Es un indicador sin veredicto: el filtrado del proveedor y los sensores
  multihaz lo alteran.

Memoria: la nube se lee por bloques y nunca se carga entera. Las mallas dependen del área, con guardia de RAM; lo que hay
que agrupar (momentos de los planos, pulsos, duplicados, primeros retornos por franja) se reparte en disco por grupos y cada
grupo se resuelve por separado.
"""
from __future__ import annotations

import csv
import io
import json
import math
import shutil
import struct
import tempfile
from pathlib import Path
from typing import Any, Callable, Iterator

import laspy
import numpy as np

from .workspace import ToolError, sibling_output

CHUNK = 2_000_000
TILE_BITS = 9                                       # teselas de 512 celdas para los momentos de las franjas
NODATA = -9999.0
CUMPLE, NO_CUMPLE, NO_EVAL = "CUMPLE", "NO CUMPLE", "NO EVALUABLE"
SIN_SPEC = "sin especificación: solo mediciones"
DENSITY_BASES = ("primeros_retornos", "suelo", "todos")
SPEC_KEYS = ("min_density_pts_m2", "density_basis", "min_density_pass_pct", "max_void_area_m2", "max_swath_rmsd_m",
             "max_swath_abs_mean_m", "min_regularity_pct", "required_classes", "allowed_classes", "required_crs",
             "min_las_version", "required_point_formats")
EXTERIOR_NOTE = ("sin aoi, el área es la huella con datos: los huecos exteriores (lo que conecta con el borde de la huella) "
                 "no se pueden evaluar")
PULSE_NOTE = "indicador sin veredicto: el filtrado del proveedor y los sensores multihaz alteran los retornos por pulso"
AXIS_EST = "eje estimado del tiempo GPS; puede sesgarse en teselas recortadas"
AXIS_USER = "indicado por el usuario (flight_azimuth_deg)"
_MOMENTS = ("n", "sx", "sy", "sz", "sxx", "sxy", "syy", "sxz", "syz", "szz")
_REC = np.dtype([("k", "i8")] + [(m, "f8") for m in _MOMENTS])
_PULSE = np.dtype([("t", "f8"), ("s", "u2"), ("r", "u1"), ("n", "u1")])
_DUP = np.dtype([("X", "i4"), ("Y", "i4"), ("Z", "i4"), ("t", "f8")])
_FIRST = np.dtype([("x", "i4"), ("y", "i4")])
SPILL_BYTES_PER_POINT = _PULSE.itemsize + _DUP.itemsize + _FIRST.itemsize + 16


# ------------------------------------------------------------------------------------------------- especificación

def check_spec(spec: Any) -> dict[str, Any] | None:
    """Valida la spec. Una clave desconocida es un error que nombra las válidas: una errata no puede dejar sin evaluar un
    requisito del contrato."""
    if spec is None or spec == {}:
        return None
    if not isinstance(spec, dict):
        raise ToolError("spec debe ser un diccionario con los requisitos del contrato.")
    unknown = sorted(set(spec) - set(SPEC_KEYS))
    if unknown:
        raise ToolError(f"spec: claves desconocidas: {', '.join(unknown)}. Las válidas son: {', '.join(SPEC_KEYS)}.")
    for k in ("min_density_pts_m2", "min_density_pass_pct", "max_void_area_m2", "max_swath_rmsd_m", "max_swath_abs_mean_m",
              "min_regularity_pct"):
        if k in spec and (isinstance(spec[k], bool) or not isinstance(spec[k], (int, float)) or not math.isfinite(spec[k])
                          or spec[k] < 0):
            raise ToolError(f"spec.{k} debe ser un número ≥ 0.")
    if "min_density_pts_m2" in spec and "density_basis" not in spec:
        raise ToolError("spec.min_density_pts_m2 necesita density_basis, porque la misma nube cumple o no según la lectura: "
                        "'primeros_retornos' (primeros retornos sin solape ni ruido), 'suelo' (puntos de clase 2) o 'todos' "
                        "(todos los puntos del archivo). Indica la que dice el contrato.")
    if "density_basis" in spec:
        if "min_density_pts_m2" not in spec:
            raise ToolError("spec.density_basis necesita min_density_pts_m2.")
        if spec["density_basis"] not in DENSITY_BASES:
            raise ToolError(f"spec.density_basis debe ser una de: {', '.join(DENSITY_BASES)}.")
    if "min_density_pass_pct" in spec:
        if "min_density_pts_m2" not in spec:
            raise ToolError("spec.min_density_pass_pct necesita min_density_pts_m2.")
        if spec["min_density_pass_pct"] > 100:
            raise ToolError("spec.min_density_pass_pct es un porcentaje: debe estar entre 0 y 100.")
    if "min_regularity_pct" in spec and spec["min_regularity_pct"] > 100:
        raise ToolError("spec.min_regularity_pct es un porcentaje: debe estar entre 0 y 100.")
    for k in ("required_classes", "allowed_classes", "required_point_formats"):
        if k in spec and (not isinstance(spec[k], (list, tuple)) or
                          not all(isinstance(v, int) and not isinstance(v, bool) for v in spec[k])):
            raise ToolError(f"spec.{k} debe ser una lista de enteros.")
    if "min_las_version" in spec:
        _version(spec["min_las_version"])
    if "required_crs" in spec:
        from pyproj import CRS
        try:
            CRS.from_user_input(spec["required_crs"])
        except Exception as e:  # noqa: BLE001
            raise ToolError(f"spec.required_crs no es un CRS válido: {spec['required_crs']}.") from e
    return dict(spec)


def _version(v: Any) -> tuple[int, int]:
    try:
        a, b = str(v).split(".")
        return int(a), int(b)
    except ValueError:
        raise ToolError(f"Versión LAS no válida: {v!r}; se escribe como «1.4».") from None


# ------------------------------------------------------------------------------------------------- lectura

class _PatchedLaz(io.RawIOBase):
    """El LAZ truncado tal cual, pero con el puntero a la tabla de bloques apuntando a una tabla vacía añadida al final (sin
    copiar el archivo ni modificarlo): con bloques de tamaño fijo, lazrs puede descomprimir en secuencia sin la tabla."""

    def __init__(self, path: Path, off: int):
        self.f = open(path, "rb")
        self.size = path.stat().st_size
        self.off = off
        self.patch = struct.pack("<q", self.size)
        self.tail = struct.pack("<II", 0, 0)
        self.pos = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, pos: int, whence: int = 0) -> int:
        base = {0: 0, 1: self.pos, 2: self.size + len(self.tail)}[whence]
        self.pos = base + pos
        return self.pos

    def readinto(self, b: Any) -> int:
        total = self.size + len(self.tail)
        if self.pos >= total:
            return 0
        n = min(len(b), total - self.pos)
        out = bytearray(n)
        if self.pos < self.size:
            self.f.seek(self.pos)
            data = self.f.read(min(n, self.size - self.pos))
            out[:len(data)] = data
        if self.pos + n > self.size:
            s, t0 = max(0, self.size - self.pos), max(0, self.pos - self.size)
            out[s:n] = self.tail[t0:t0 + n - s]
        for i in range(8):
            q = self.off + i - self.pos
            if 0 <= q < n:
                out[q] = self.patch[i]
        b[:n] = out
        self.pos += n
        return n

    def close(self) -> None:
        self.f.close()
        super().close()


def _salvage(path: Path, skip: int) -> Iterator[Any]:
    """O1: los puntos legibles de un archivo que no se pudo leer entero. LAS: los registros completos; LAZ: descompresión
    secuencial en bloques pequeños hasta el primer fallo. Empieza tras los skip puntos ya leídos."""
    with laspy.open(path) as f:
        h = f.header
    pf, n_hdr, off, size = h.point_format, int(h.point_count), int(h.offset_to_point_data), h.point_format.size
    compressed = bool(getattr(h, "are_points_compressed", path.suffix.lower() == ".laz"))
    if not compressed:
        n = min(n_hdr, (path.stat().st_size - off) // size)
        with open(path, "rb") as fh:
            for a in range(skip, n, CHUNK):
                k = min(CHUNK, n - a)
                fh.seek(off + a * size)
                arr = np.frombuffer(bytearray(fh.read(k * size)), dtype=pf.dtype())
                yield laspy.ScaleAwarePointRecord(arr, pf, h.scales, h.offsets)
        return
    import lazrs
    vlr = next((v for v in h.vlrs if getattr(v, "record_id", None) == 22204), None)
    if vlr is None:
        return
    src = _PatchedLaz(path, off)
    try:
        src.seek(off)
        dec = lazrs.LasZipDecompressor(src, vlr.record_data)
        got, block = 0, 10_000
        while got < n_hdr:
            k = min(block, n_hdr - got)
            out = bytearray(size * k)
            try:
                dec.decompress_many(out)
            except Exception:  # noqa: BLE001 - el primer bloque dañado: ahí termina lo legible
                return
            arr = np.frombuffer(out, dtype=pf.dtype())
            if got + k > skip:
                yield laspy.ScaleAwarePointRecord(arr[max(0, skip - got):], pf, h.scales, h.offsets)
            got += k
    finally:
        src.close()


def _chunks(path: Path, limit: int | None = None) -> Iterator[Any]:
    """Bloques de puntos del archivo; con limit, solo los primeros limit puntos. Si el archivo no se puede leer entero, da
    los puntos legibles (O1) y después relanza el error, para que quien lo llama declare el defecto."""
    done = 0

    def clip(ch: Any) -> Any:
        return ch[:limit - done] if limit is not None and done + len(ch) > limit else ch

    err: Exception | None = None
    try:
        with laspy.open(path) as f:
            for ch in f.chunk_iterator(CHUNK):
                ch = clip(ch)
                if len(ch) == 0:
                    return
                done += len(ch)
                yield ch
                if limit is not None and done >= limit:
                    return
        return
    except Exception as e:  # noqa: BLE001 - se recupera lo legible y se relanza
        err = e
    for ch in _salvage(path, done):
        ch = clip(ch)
        if len(ch) == 0:
            break
        done += len(ch)
        yield ch
        if limit is not None and done >= limit:
            return
    raise err


def _fields(ch: Any) -> dict[str, Any]:
    names = set(ch.point_format.dimension_names)
    n = len(ch)
    return {"x": np.asarray(ch.x, dtype=np.float64), "y": np.asarray(ch.y, dtype=np.float64),
            "z": np.asarray(ch.z, dtype=np.float64), "X": np.asarray(ch.X, dtype=np.int32), "Y": np.asarray(ch.Y, dtype=np.int32),
            "Z": np.asarray(ch.Z, dtype=np.int32), "rn": np.asarray(ch.return_number, dtype=np.uint8),
            "nr": np.asarray(ch.number_of_returns, dtype=np.uint8), "cls": np.asarray(ch.classification, dtype=np.uint8),
            "wh": np.asarray(ch.withheld, dtype=bool), "syn": np.asarray(ch.synthetic, dtype=bool),
            "ov": np.asarray(ch.overlap, dtype=bool) if "overlap" in names else np.zeros(n, bool),
            "psid": np.asarray(ch.point_source_id, dtype=np.int64),
            "t": np.asarray(ch.gps_time, dtype=np.float64) if "gps_time" in names else None}


class _Counts:
    """Cuentas por celda en una malla anclada a múltiplos de la celda, que crece según llegan los puntos."""
    NAMES = ("valid", "raw", "ground", "any", "all")

    def __init__(self, cell: float):
        self.c = cell
        self.i0 = self.j0 = None
        self.nx = self.ny = 0
        self.g: dict[str, np.ndarray] = {}

    def _ensure(self, i0: int, i1: int, j0: int, j1: int) -> None:
        if self.i0 is None:
            self.i0, self.j0, self.nx, self.ny = i0, j0, i1 - i0 + 1, j1 - j0 + 1
            self.g = {n: np.zeros((self.ny, self.nx), np.uint32) for n in self.NAMES}
            return
        if i0 >= self.i0 and j0 >= self.j0 and i1 < self.i0 + self.nx and j1 < self.j0 + self.ny:
            return
        pad_x, pad_y = max(16, self.nx // 2), max(16, self.ny // 2)
        a0 = min(self.i0, i0 - pad_x) if i0 < self.i0 else self.i0
        b0 = min(self.j0, j0 - pad_y) if j0 < self.j0 else self.j0
        a1 = max(self.i0 + self.nx - 1, i1 + pad_x) if i1 >= self.i0 + self.nx else self.i0 + self.nx - 1
        b1 = max(self.j0 + self.ny - 1, j1 + pad_y) if j1 >= self.j0 + self.ny else self.j0 + self.ny - 1
        nx, ny = a1 - a0 + 1, b1 - b0 + 1
        for n in self.NAMES:
            new = np.zeros((ny, nx), np.uint32)
            new[self.j0 - b0:self.j0 - b0 + self.ny, self.i0 - a0:self.i0 - a0 + self.nx] = self.g[n]
            self.g[n] = new
        self.i0, self.j0, self.nx, self.ny = a0, b0, nx, ny

    def add(self, x: np.ndarray, y: np.ndarray, masks: dict[str, np.ndarray]) -> None:
        ix, iy = np.floor(x / self.c).astype(np.int64), np.floor(y / self.c).astype(np.int64)
        i0, i1, j0, j1 = int(ix.min()), int(ix.max()), int(iy.min()), int(iy.max())
        self._ensure(i0, i1, j0, j1)
        w, h = i1 - i0 + 1, j1 - j0 + 1
        idx = (iy - j0) * w + (ix - i0)
        ys, xs = slice(j0 - self.j0, j1 - self.j0 + 1), slice(i0 - self.i0, i1 - self.i0 + 1)
        for n, m in masks.items():
            self.g[n][ys, xs] += np.bincount(idx[m], minlength=w * h).reshape(h, w).astype(np.uint32)

    def final(self, i0: int, j0: int, nx: int, ny: int) -> dict[str, np.ndarray]:
        """Las cuentas en la malla final. Un punto justo en el borde superior de la extensión va a la última celda."""
        out = {}
        for n in self.NAMES:
            s = self.g[n].copy()
            col, row = i0 + nx - self.i0, j0 + ny - self.j0
            if 0 < col < self.nx:
                s[:, col - 1] += s[:, col]
                s[:, col] = 0
            if 0 < row < self.ny:
                s[row - 1, :] += s[row, :]
                s[row, :] = 0
            f = np.zeros((ny, nx), np.uint32)
            a0, a1 = max(i0, self.i0), min(i0 + nx, self.i0 + self.nx)
            b0, b1 = max(j0, self.j0), min(j0 + ny, self.j0 + self.ny)
            if a1 > a0 and b1 > b0:
                f[b0 - j0:b1 - j0, a0 - i0:a1 - i0] = s[b0 - self.j0:b1 - self.j0, a0 - self.i0:a1 - self.i0]
            out[n] = f
        return out


def _grid(x0: float, y0: float, x1: float, y1: float, c: float) -> tuple[int, int, int, int]:
    i0, j0 = math.floor(x0 / c), math.floor(y0 / c)
    return i0, j0, max(1, math.ceil(x1 / c) - i0), max(1, math.ceil(y1 / c) - j0)


def _guard(cells: int, bytes_per_cell: float, what: str, hint: str) -> None:
    """Guardia de memoria de las mallas (la nube nunca se carga entera, pero las mallas crecen con el área)."""
    from .batch import free_ram_bytes
    need = cells * bytes_per_cell
    free = free_ram_bytes()
    if need > 0.6 * free:
        raise ToolError(f"La malla de {what} necesita {need / 1e9:.1f} GB y hay {free / 1e9:.1f} GB libres. {hint}")


def _spill(rec: np.ndarray, group: np.ndarray, prefix: str, folder: Path) -> None:
    """Añade cada registro al archivo temporal de su grupo."""
    order = np.argsort(group, kind="stable")
    rec, group = rec[order], group[order]
    cuts = np.flatnonzero(np.r_[True, group[1:] != group[:-1]])
    for a, b in zip(cuts, np.r_[cuts[1:], len(group)]):
        with open(folder / f"{prefix}{int(group[a])}.bin", "ab") as fh:
            rec[a:b].tofile(fh)


def _gps_text(h: Any) -> str:
    return "GPS estándar ajustado" if int(h.global_encoding.gps_time_type) == 1 else "segundos de la semana GPS"


class _Axis:
    """Eje de vuelo de cada franja: ajuste lineal de x e y contra el tiempo GPS, por momentos acumulados."""

    def __init__(self) -> None:
        self.t0: dict[int, float] = {}
        self.m: dict[int, np.ndarray] = {}
        self.o: tuple[float, float] | None = None

    def add(self, psid: np.ndarray, t: np.ndarray, x: np.ndarray, y: np.ndarray) -> None:
        if len(psid) == 0:
            return
        if self.o is None:
            self.o = (float(x[0]), float(y[0]))
        for v in np.unique(psid):
            q = psid == v
            k = int(v)
            tq = t[q]
            self.t0.setdefault(k, float(tq[0]))
            a, b, c = tq - self.t0[k], x[q] - self.o[0], y[q] - self.o[1]
            s = np.array([len(a), a.sum(), (a * a).sum(), b.sum(), c.sum(), (a * b).sum(), (a * c).sum()], float)
            self.m[k] = self.m.get(k, np.zeros(7)) + s

    def direction(self, k: int) -> tuple[float, float] | None:
        m = self.m.get(k)
        if m is None:
            return None
        n, st, stt, sx, sy, stx, sty = m
        den = n * stt - st * st
        if den <= 0:
            return None
        bx, by = (n * stx - st * sx) / den, (n * sty - st * sy) / den
        h = math.hypot(bx, by)
        return (bx / h, by / h) if h > 0 else None


def _inventory(path: Path, srs: Any, cnt: _Counts, axis: _Axis, ov_cls: np.ndarray, noise: np.ndarray) -> dict[str, Any]:
    """Primera pasada de un archivo: inventario, defectos, cuentas de densidad y eje de vuelo."""
    inv: dict[str, Any] = {"archivo": path.name, "ruta": str(path), "tamano_bytes": path.stat().st_size, "defectos": [],
                           "puntos_leidos": 0, "legible": True, "completo": True}
    d = inv["defectos"]
    try:
        with laspy.open(path) as f:
            h = f.header
            inv.update(version=f"{h.version.major}.{h.version.minor}", formato_punto=int(h.point_format.id),
                       puntos_cabecera=int(h.point_count), escala=[float(v) for v in h.scales],
                       extension_cabecera=[float(v) for v in (*h.mins, *h.maxs)], tiempo_gps=_gps_text(h),
                       bit_gps_ajustado=bool(h.global_encoding.gps_time_type), bit_wkt=bool(h.global_encoding.wkt))
            hdr_returns = [int(v) for v in h.number_of_points_by_return]
            scales, mins, maxs = np.asarray(h.scales, float), np.asarray(h.mins, float), np.asarray(h.maxs, float)
            compressed = bool(getattr(h, "are_points_compressed", path.suffix.lower() == ".laz"))
            if not compressed:
                end = path.stat().st_size
                if getattr(h, "number_of_evlrs", 0) and getattr(h, "start_of_first_evlr", 0):
                    end = int(h.start_of_first_evlr)
                in_file = (end - int(h.offset_to_point_data)) / h.point_format.size
                inv["puntos_en_archivo"] = in_file
                if in_file != int(h.point_count):
                    inv["completo"] = False
                    kind = "archivo truncado: " if in_file < int(h.point_count) else ""
                    d.append(f"{kind}la cabecera declara {int(h.point_count)} puntos y el archivo contiene {math.floor(in_file)} registros")
            try:
                crs = h.parse_crs()                     # de la cabecera: sirve también con un archivo truncado
            except Exception:  # noqa: BLE001 - VLR de CRS que laspy no interpreta: lo intenta PDAL
                crs = None
    except Exception as e:  # noqa: BLE001 - un archivo malo se informa y no detiene la entrega
        inv.update(legible=False, completo=False)
        d.append(f"archivo ilegible: {type(e).__name__}: {e}")
        return inv
    crs = crs if crs is not None else srs(path)
    inv["crs"] = crs.to_string() if crs is not None else None
    inv["_crs"] = crs
    if crs is None:
        d.append("archivo sin CRS")
    if inv["formato_punto"] >= 6 and not inv["bit_wkt"]:
        d.append("formato de punto 6 o superior sin el bit WKT en la codificación global")
    classes: dict[int, int] = {}
    psids: set[int] = set()
    c0 = dict(withheld=0, synthetic=0, overlap=0, rn_gt_nr=0, rn0=0, nr0=0, cls0=0, psid0=0, outside=0)
    max_ret = 0
    rcount = np.zeros(16, np.int64)
    lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
    tol = scales / 2 * (1 + 1e-6)
    try:
        for ch in _chunks(path):
            a = _fields(ch)
            n = len(a["x"])
            inv["puntos_leidos"] += n
            u, c = np.unique(a["cls"], return_counts=True)
            for k, v in zip(u, c):
                classes[int(k)] = classes.get(int(k), 0) + int(v)
            psids.update(int(v) for v in np.unique(a["psid"]))
            c0["withheld"] += int(a["wh"].sum())
            c0["synthetic"] += int(a["syn"].sum())
            c0["overlap"] += int(a["ov"].sum())
            c0["rn_gt_nr"] += int((a["rn"] > a["nr"]).sum())
            c0["rn0"] += int((a["rn"] == 0).sum())
            c0["nr0"] += int((a["nr"] == 0).sum())
            c0["cls0"] += int((a["cls"] == 0).sum())
            c0["psid0"] += int((a["psid"] == 0).sum())
            out = np.zeros(n, bool)
            for i, q in enumerate(("x", "y", "z")):
                lo[i], hi[i] = min(lo[i], float(a[q].min())), max(hi[i], float(a[q].max()))
                out |= (a[q] < mins[i] - tol[i]) | (a[q] > maxs[i] + tol[i])
            c0["outside"] += int(out.sum())
            max_ret = max(max_ret, int(a["nr"].max()), int(a["rn"].max()))
            rcount += np.bincount(np.minimum(a["rn"], 15), minlength=16)
            first = a["rn"] == 1
            ok = ~a["wh"]
            is_noise = np.isin(a["cls"], noise)
            excl = a["ov"] | np.isin(a["cls"], ov_cls)
            cnt.add(a["x"], a["y"], {"raw": first, "valid": first & ok & ~excl & ~is_noise, "all": np.ones(n, bool),
                                     "ground": (a["cls"] == 2) & ok & ~excl, "any": ok})
            if a["t"] is not None:
                q = first & ok & ~is_noise
                axis.add(a["psid"][q], a["t"][q], a["x"][q], a["y"][q])
    except Exception as e:  # noqa: BLE001 - truncado: se usan los puntos legibles y se declara
        inv["completo"] = False
        d.append(f"archivo truncado o dañado: solo se pudieron leer {inv['puntos_leidos']} puntos ({type(e).__name__}: {e})")
    n = inv["puntos_leidos"]
    inv.update(clases={str(k): classes[k] for k in sorted(classes)}, retornos_max=max_ret, point_source_ids=sorted(psids),
               n_point_source_ids=len(psids), puntos_withheld=c0["withheld"], puntos_synthetic=c0["synthetic"],
               puntos_overlap=c0["overlap"], return_number_mayor_que_number_of_returns=c0["rn_gt_nr"],
               return_number_cero=c0["rn0"], number_of_returns_cero=c0["nr0"], puntos_clase_0=c0["cls0"],
               puntos_point_source_id_0=c0["psid0"], puntos_fuera_de_extension=c0["outside"],
               duplicados_xyz=None, duplicados_xyz_tiempo=None, extension_real=[float(v) for v in (*lo, *hi)] if n else None)
    inv["_lo"], inv["_hi"] = lo, hi
    inv["_gps"] = "gps_time" in set(h.point_format.dimension_names)
    if n != int(h.point_count) and inv["completo"]:
        inv["completo"] = False
        d.append(f"la cabecera declara {int(h.point_count)} puntos y se leyeron {n}")
    for key, text in (("outside", "puntos fuera de la extensión de la cabecera"), ("rn_gt_nr", "puntos con return_number mayor que number_of_returns"),
                      ("rn0", "puntos con return_number 0"), ("nr0", "puntos con number_of_returns 0"), ("cls0", "puntos de clase 0"),
                      ("psid0", "puntos con PointSourceId 0")):
        if c0[key]:
            d.append(f"{c0[key]} {text}")
    k = min(len(hdr_returns), 15)
    inv["retornos_cabecera_coinciden"] = bool(n and inv["completo"] and [int(v) for v in rcount[1:k + 1]] == hdr_returns[:k])
    if n and inv["completo"] and not inv["retornos_cabecera_coinciden"]:
        d.append("la cuenta de puntos por retorno de la cabecera no coincide con los puntos")
    return inv


# ------------------------------------------------------------------------------------------------- grupos en disco

def _dup_bucket(rec: np.ndarray, has_time: bool) -> tuple[int, int]:
    """Puntos que repiten la posición (X, Y, Z) y puntos que repiten posición y tiempo, dentro de un grupo."""
    o = np.lexsort((rec["t"], rec["Z"], rec["Y"], rec["X"]))
    r = rec[o]
    same = (r["X"][1:] == r["X"][:-1]) & (r["Y"][1:] == r["Y"][:-1]) & (r["Z"][1:] == r["Z"][:-1])
    return int(same.sum()), int((same & (r["t"][1:] == r["t"][:-1])).sum()) if has_time else 0


def _pulse_bucket(rec: np.ndarray) -> np.ndarray:
    """(pulsos, completos, con retorno repetido, con n distinto, con retornos que faltan) de un grupo."""
    o = np.lexsort((rec["r"], rec["t"], rec["s"]))
    s, t, r, n = rec["s"][o], rec["t"][o], rec["r"][o], rec["n"][o]
    new = (s[1:] != s[:-1]) | (t[1:] != t[:-1])
    st = np.flatnonzero(np.r_[True, new])
    size = np.diff(np.r_[st, len(s)])
    nmin, nmax = np.minimum.reduceat(n, st), np.maximum.reduceat(n, st)
    rsum = np.add.reduceat(r.astype(np.int64), st)
    dup = np.zeros(len(st), bool)
    dup[np.searchsorted(st, np.flatnonzero(~new & (r[1:] == r[:-1])), side="right") - 1] = True
    m = nmax.astype(np.int64)
    comp = (size == m) & (rsum == m * (m + 1) // 2) & (nmin == nmax) & ~dup
    return np.array([len(st), comp.sum(), dup.sum(), (nmin != nmax).sum(), ((size < m) & ~dup).sum()], np.int64)


def _swath_points(fp: Path, block: int = 4_000_000) -> Iterator[np.ndarray]:
    with open(fp, "rb") as f:
        while True:
            a = np.fromfile(f, _FIRST, block)
            if len(a) == 0:
                return
            yield a


def azimuth(ax: tuple[float, float]) -> float:
    """Azimut (grados desde el norte, en sentido horario, 0 a 360) de un vector (este, norte)."""
    return math.degrees(math.atan2(ax[0], ax[1])) % 360.0


def _regularity(fp: Path, axis: tuple[float, float] | None, psid: int, source: str = AXIS_EST) -> dict[str, Any]:
    """ANPD, ANPS y regularidad de una franja, en su marco de vuelo (u a lo largo, v transversal), desde sus primeros
    retornos."""
    out: dict[str, Any] = {"franja": psid, "evaluable": False}
    if axis is None:
        return {**out, "motivo": "sin eje de vuelo: el tiempo GPS no permite ajustarlo"}
    ux, uy = axis
    frame = lambda a: (a["x"] / 1000 * ux + a["y"] / 1000 * uy, -a["x"] / 1000 * uy + a["y"] / 1000 * ux)  # noqa: E731
    n, ul, uh, vl, vh = 0, math.inf, -math.inf, math.inf, -math.inf
    for a in _swath_points(fp):
        u, v = frame(a)
        n += len(a)
        ul, uh, vl, vh = min(ul, float(u.min())), max(uh, float(u.max())), min(vl, float(v.min())), max(vh, float(v.max()))
    if n == 0:
        return {**out, "motivo": "sin primeros retornos válidos"}
    bin_m = 0.05
    nb = max(1, int(math.ceil((vh - vl) / bin_m)) + 1)
    hist = np.zeros(nb, np.int64)
    for a in _swath_points(fp):
        _, v = frame(a)
        hist += np.bincount(np.clip(((v - vl) / bin_m).astype(np.int64), 0, nb - 1), minlength=nb)
    cum = np.cumsum(hist) / n
    va = vl + float(np.interp(0.025, np.r_[0.0, cum], np.arange(nb + 1))) * bin_m
    vb = vl + float(np.interp(0.975, np.r_[0.0, cum], np.arange(nb + 1))) * bin_m
    nu1, nv1 = int(math.ceil(uh - ul)) + 1, int(math.ceil(vb - va)) + 1
    from .batch import free_ram_bytes
    if nu1 * nv1 > 0.4 * free_ram_bytes():
        return {**out, "motivo": "la malla de 1 m de la franja no cabe en memoria"}
    occ = np.zeros((nv1, nu1), bool)
    nq = 0
    for a in _swath_points(fp):
        u, v = frame(a)
        q = (v >= va) & (v <= vb)
        nq += int(q.sum())
        occ[np.clip((v[q] - va).astype(np.int64), 0, nv1 - 1), np.clip((u[q] - ul).astype(np.int64), 0, nu1 - 1)] = True
    area = int(occ.sum())
    if area == 0:
        return {**out, "motivo": "sin puntos en el centro útil de la franja"}
    del occ
    anpd = nq / area
    anps = 1 / math.sqrt(anpd)
    c2 = 2 * anps
    nu2, nv2 = int(math.ceil((uh - ul) / c2)) + 1, int(math.ceil((vb - va) / c2)) + 1
    if nu2 * nv2 > 0.4 * free_ram_bytes():
        return {**out, "motivo": "la malla de regularidad de la franja no cabe en memoria"}
    reg = np.zeros((nu2, nv2), bool)
    for a in _swath_points(fp):
        u, v = frame(a)
        q = (v >= va) & (v <= vb)
        reg[np.clip(((u[q] - ul) / c2).astype(np.int64), 0, nu2 - 1), np.clip(((v[q] - va) / c2).astype(np.int64), 0, nv2 - 1)] = True
    # Dominio: en cada columna transversal, de la primera a la última celda ocupada; una columna vacía entre columnas con
    # datos (un rayado a lo largo de la franja) cuenta entera, con la extensión interpolada de sus vecinas.
    has = np.flatnonzero(reg.any(axis=0))
    cols = np.arange(has[0], has[-1] + 1)
    first = np.rint(np.interp(cols, has, reg[:, has].argmax(axis=0)))
    last = np.rint(np.interp(cols, has, nu2 - 1 - reg[::-1, :][:, has].argmax(axis=0)))
    domain = int((last - first + 1).sum())
    return {"franja": psid, "evaluable": True, "n_puntos_centro": nq, "anpd_pts_m2": anpd, "anps_m": anps, "celda_regularidad_m": c2,
            "regularidad_pct": 100 * int(reg.sum()) / domain, "eje_vuelo": [ux, uy], "azimut_vuelo_deg": azimuth((ux, uy)),
            "eje_origen": source, "ancho_centro_util_m": vb - va, "motivo": ""}


# ------------------------------------------------------------------------------------------------- franjas

def _planes(m: dict[str, np.ndarray], idx: np.ndarray) -> dict[str, np.ndarray]:
    """Plano por mínimos cuadrados de cada registro, desde sus momentos: cota en el centro, pendiente y desviación típica
    de los residuos. Los planos sin rango 3 (puntos alineados) quedan marcados."""
    n = m["n"][idx]
    A = np.empty((len(idx), 3, 3))
    A[:, 0, 0], A[:, 0, 1], A[:, 0, 2] = m["sxx"][idx], m["sxy"][idx], m["sx"][idx]
    A[:, 1, 0], A[:, 1, 1], A[:, 1, 2] = m["sxy"][idx], m["syy"][idx], m["sy"][idx]
    A[:, 2, 0], A[:, 2, 1], A[:, 2, 2] = m["sx"][idx], m["sy"][idx], n
    rhs = np.stack([m["sxz"][idx], m["syz"][idx], m["sz"][idx]], axis=1)
    w, V = np.linalg.eigh(A)
    full = w[:, 0] > 1e-9 * w[:, 2]
    w = np.where(full[:, None], w, 1.0)
    beta = np.einsum("kij,kj->ki", V, np.einsum("kji,kj->ki", V, rhs) / w)
    sse = m["szz"][idx] - np.einsum("ki,ki->k", beta, rhs)
    return {"z": beta[:, 2], "slope": np.hypot(beta[:, 0], beta[:, 1]), "rough": np.sqrt(np.maximum(sse, 0.0) / n), "full": full}


def _swath_tile(recs: np.ndarray, max_slope: float, max_rough: float) -> dict[str, Any]:
    """Una tesela de momentos: celdas con exactamente dos franjas, ≥ 4 puntos por franja, y d de las celdas lisas."""
    u, inv = np.unique(recs["k"], return_inverse=True)
    m = {f: np.bincount(inv, recs[f], len(u)) for f in _MOMENTS}
    cell, psid = u >> 16, u & 0xFFFF
    _, first, count = np.unique(cell, return_index=True, return_counts=True)
    a = first[count == 2]
    a = a[(m["n"][a] >= 4) & (m["n"][a + 1] >= 4)]
    if len(a) == 0:
        return {"two": 0, "cell": np.empty(0, np.int64), "a": np.empty(0, np.int64), "b": np.empty(0, np.int64), "d": np.empty(0)}
    pa, pb = _planes(m, a), _planes(m, a + 1)
    full = pa["full"] & pb["full"]
    smooth = (full & (np.maximum(pa["slope"], pb["slope"]) < max_slope) & (np.maximum(pa["rough"], pb["rough"]) < max_rough))
    return {"two": int(full.sum()), "cell": cell[a][smooth], "a": psid[a][smooth], "b": psid[a + 1][smooth],
            "d": (pa["z"] - pb["z"])[smooth]}


def _swath_stats(d: np.ndarray) -> dict[str, Any]:
    return {"n_celdas": int(len(d)), "media_m": float(d.mean()), "rmsd_m": float(np.sqrt(np.mean(d ** 2))),
            "p95_abs_m": float(np.percentile(np.abs(d), 95))}


def _trend(x: np.ndarray, y: np.ndarray, d: np.ndarray, ax: tuple[float, float] | None) -> dict[str, Any] | None:
    """Tendencia del desajuste: plano d = a + bx·x + by·y, en m por cada 100 m; con eje de vuelo, también su componente
    transversal. None si las celdas están alineadas."""
    if len(d) < 3:
        return None
    M = np.c_[x - x.mean(), y - y.mean(), np.ones(len(d))]
    co, _, rank, _ = np.linalg.lstsq(M, d, rcond=None)
    if rank < 3:
        return None
    out = {"dx_m_por_100m": float(co[0] * 100), "dy_m_por_100m": float(co[1] * 100),
           "magnitud_m_por_100m": float(math.hypot(co[0], co[1]) * 100), "transversal_m_por_100m": None}
    if ax is not None:
        out["transversal_m_por_100m"] = float((-co[0] * ax[1] + co[1] * ax[0]) * 100)
    return out


# ------------------------------------------------------------------------------------------------- área

def load_polygons(value: str, crs: Any, warns: list[str], name: str) -> Any:
    """Polígono en WKT o archivo vectorial, en el CRS de la entrega."""
    from shapely import wkt as swkt
    from shapely.geometry import MultiPolygon, Polygon
    from shapely.ops import unary_union
    p = Path(value).expanduser()
    if len(value) < 260 and p.is_file():
        from osgeo import ogr
        from pyproj import CRS
        ds = ogr.Open(str(p))
        if ds is None or ds.GetLayerCount() == 0:
            raise ToolError(f"{name}: no se pudo leer {p.name}.")
        lyr = ds.GetLayer(0)
        sr = lyr.GetSpatialRef()
        if sr is None:
            warns.append(f"{name} ({p.name}) no declara CRS: se toma el de la entrega.")
        elif crs is not None:
            a, b = CRS.from_wkt(sr.ExportToWkt()), crs
            a, b = (a.sub_crs_list[0] if a.is_compound else a), (b.sub_crs_list[0] if b.is_compound else b)
            if a != b:
                raise ToolError(f"{name} ({p.name}) está en {a.name} y la entrega en {b.name}: reproyéctalo antes.")
        geom = unary_union([swkt.loads(f.GetGeometryRef().ExportToWkt()) for f in lyr if f.GetGeometryRef() is not None])
    else:
        try:
            geom = swkt.loads(value)
        except Exception as e:  # noqa: BLE001
            raise ToolError(f"{name} debe ser un polígono en WKT o un archivo vectorial que exista.") from e
    if not isinstance(geom, (Polygon, MultiPolygon)) or geom.is_empty or geom.area <= 0:
        raise ToolError(f"{name} debe ser un polígono con área.")
    return geom


def _poly_mask(geom: Any, shape: tuple[int, int], i0: int, j0: int, c: float) -> np.ndarray:
    """Celdas con el centro dentro del polígono, con la fila 0 al sur."""
    from rasterio.features import geometry_mask
    from rasterio.transform import from_origin
    ny, nx = shape
    return np.flipud(geometry_mask([geom.__geo_interface__], (ny, nx), from_origin(i0 * c, (j0 + ny) * c, c, c), invert=True))


def _area_mask(any_data: np.ndarray, geom: Any, i0: int, j0: int, c: float) -> np.ndarray:
    """Celdas del área: el aoi o la huella con datos con sus agujeros interiores rellenos."""
    if geom is None:
        from scipy.ndimage import binary_fill_holes
        return binary_fill_holes(any_data)
    return _poly_mask(geom, any_data.shape, i0, j0, c)


# ------------------------------------------------------------------------------------------------- veredicto

def _row(req: str, required: Any, measured: Any, state: str, why: str) -> dict[str, Any]:
    return {"requisito": req, "exigido": required, "medido": measured, "estado": state, "motivo": why}


def evaluate(spec: dict[str, Any] | None, M: dict[str, Any]) -> dict[str, Any]:
    """Cada requisito: CUMPLE, NO CUMPLE o NO EVALUABLE. El valor igual al exigido cumple. Con archivos truncados, lo
    medido sobre puntos que cumpliría no se puede afirmar; lo que falla, falla; lo que sale de la cabecera se evalúa."""
    if spec is None:
        return {"global": SIN_SPEC, "requisitos": []}
    rows: list[dict[str, Any]] = []
    bad_files = M["incompletos"]
    note = f"lectura incompleta de: {', '.join(bad_files)}" if bad_files else ""

    def done(req, required, measured, ok, why):
        """Requisito medido sobre los puntos."""
        if ok and bad_files:
            rows.append(_row(req, required, measured, NO_EVAL, f"{note}: no se puede afirmar que cumple"))
        else:
            rows.append(_row(req, required, measured, CUMPLE if ok else NO_CUMPLE, f"{why}; {note}" if bad_files else why))

    def head(req, required, measured, ok, why):
        """Requisito de cabecera: no depende de haber leído todos los puntos."""
        rows.append(_row(req, required, measured, CUMPLE if ok else NO_CUMPLE, why))

    if "min_density_pts_m2" in spec:
        v, basis = spec["min_density_pts_m2"], spec["density_basis"]
        mean = M["densidad"]["lecturas"][f"{basis}_pts_m2"]
        if "min_density_pass_pct" in spec:
            p, need = M["pct_celdas_cumplen"](basis, v), spec["min_density_pass_pct"]
            done("min_density_pts_m2 + min_density_pass_pct", {"densidad_pts_m2": v, "base": basis, "pct_celdas": need}, p, p >= need,
                 f"porcentaje de celdas con densidad ({basis}) ≥ {v} pts/m²")
        else:
            done("min_density_pts_m2", {"densidad_pts_m2": v, "base": basis}, mean, mean >= v, f"densidad media ({basis})")
    if "max_void_area_m2" in spec:
        v, big = spec["max_void_area_m2"], M["huecos"]["mayor_m2"]
        if big > v:
            done("max_void_area_m2", v, big, False, "el mayor hueco supera el máximo")
        elif not M["con_aoi"]:
            rows.append(_row("max_void_area_m2", v, big, NO_EVAL, EXTERIOR_NOTE + "; indica aoi"))
        else:
            done("max_void_area_m2", v, big, True, "área del mayor hueco")
    fr = M["franjas"]
    for key, field, label in (("max_swath_rmsd_m", "rmsd_m", "RMSD"), ("max_swath_abs_mean_m", "media_m", "|media|")):
        if key in spec:
            if not fr["evaluable"]:
                rows.append(_row(key, spec[key], None, NO_EVAL, fr["motivo"]))
            else:
                val = abs(fr[field])
                done(key, spec[key], val, val <= spec[key], f"{label} del desajuste entre franjas en celdas lisas")
    if "min_regularity_pct" in spec:
        v, regs = spec["min_regularity_pct"], M["regularidad"]
        ok_regs = [r for r in regs if r["evaluable"]]
        worst = min((r["regularidad_pct"] for r in ok_regs), default=None)
        fails = [r["franja"] for r in ok_regs if r["regularidad_pct"] < v]
        missing = [r["franja"] for r in regs if not r["evaluable"]]
        if fails:
            done("min_regularity_pct", v, worst, False, f"franjas por debajo del mínimo: {fails}")
        elif missing or not ok_regs:
            rows.append(_row("min_regularity_pct", v, worst, NO_EVAL, f"franjas sin evaluar: {missing}" if missing else "no hay franjas evaluables"))
        else:
            done("min_regularity_pct", v, worst, True, "la peor regularidad entre las franjas")
    classes = {int(k) for k in M["clases"]}
    if "required_classes" in spec:
        miss = sorted(set(spec["required_classes"]) - classes)
        done("required_classes", sorted(spec["required_classes"]), sorted(classes), not miss,
             f"faltan las clases {miss}" if miss else "todas las clases exigidas están presentes")
    if "allowed_classes" in spec:
        extra = sorted(classes - set(spec["allowed_classes"]))
        done("allowed_classes", sorted(spec["allowed_classes"]), sorted(classes), not extra,
             f"clases no permitidas: {extra}" if extra else "solo hay clases permitidas")
    files = [i for i in M["inventario"] if i["legible"]]
    unreadable = [i["archivo"] for i in M["inventario"] if not i["legible"]]
    if "required_crs" in spec:
        from pyproj import CRS
        want = CRS.from_user_input(spec["required_crs"])

        def same(c):
            return c == want if want.is_compound else (c.sub_crs_list[0] if c.is_compound else c) == want
        bad = [i["archivo"] for i in files if i.get("_crs") is not None and not same(i["_crs"])]
        none = [i["archivo"] for i in files if i.get("_crs") is None]
        if bad or none:
            why = "; ".join(s for s in (f"archivos en otro CRS: {bad}" if bad else "", f"archivos sin CRS: {none}" if none else "") if s)
            head("required_crs", str(spec["required_crs"]), M["crs"], False, why)
        elif unreadable:
            rows.append(_row("required_crs", str(spec["required_crs"]), M["crs"], NO_EVAL, f"archivos ilegibles: {unreadable}"))
        else:
            head("required_crs", str(spec["required_crs"]), M["crs"], True, "todos los archivos declaran el CRS exigido")
    if "min_las_version" in spec:
        need = _version(spec["min_las_version"])
        bad = [f"{i['archivo']} ({i['version']})" for i in files if _version(i["version"]) < need]
        if not bad and unreadable:
            rows.append(_row("min_las_version", str(spec["min_las_version"]), None, NO_EVAL, f"archivos ilegibles: {unreadable}"))
        else:
            head("min_las_version", str(spec["min_las_version"]), sorted({i["version"] for i in files}), not bad,
                 f"versión inferior en: {bad}" if bad else "todos los archivos tienen la versión exigida o superior")
    if "required_point_formats" in spec:
        bad = [f"{i['archivo']} ({i['formato_punto']})" for i in files if i["formato_punto"] not in spec["required_point_formats"]]
        if not bad and unreadable:
            rows.append(_row("required_point_formats", sorted(spec["required_point_formats"]), None, NO_EVAL, f"archivos ilegibles: {unreadable}"))
        else:
            head("required_point_formats", sorted(spec["required_point_formats"]), sorted({i["formato_punto"] for i in files}), not bad,
                 f"formato no exigido en: {bad}" if bad else "todos los archivos tienen un formato exigido")
    states = [r["estado"] for r in rows]
    overall = NO_CUMPLE if NO_CUMPLE in states else (NO_EVAL if NO_EVAL in states else CUMPLE)
    return {"global": overall, "requisitos": rows}


# ------------------------------------------------------------------------------------------------- salidas

def _write_raster(path: Path, arr_north_up: np.ndarray, i0: int, j0: int, c: float, crs: Any) -> None:
    import rasterio
    from rasterio.transform import from_origin
    ny, nx = arr_north_up.shape
    with rasterio.open(path, "w", driver="GTiff", width=nx, height=ny, count=1, dtype="float32", nodata=NODATA,
                       crs=crs.to_wkt() if crs is not None else None, transform=from_origin(i0 * c, (j0 + ny) * c, c, c),
                       compress="deflate", tiled=True, blockxsize=256, blockysize=256, BIGTIFF="IF_SAFER") as ds:
        ds.write(arr_north_up.astype("float32"), 1)


def _write_voids(path: Path, labels: np.ndarray, areas: list[float], cells: list[int], i0: int, j0: int, c: float, crs: Any) -> None:
    """Un multipolígono por hueco (8 vecinos: las partes que se tocan por una esquina son el mismo hueco)."""
    from osgeo import ogr, osr
    from rasterio.features import shapes
    from rasterio.transform import from_origin
    from shapely.geometry import MultiPolygon, shape
    ny = labels.shape[0]
    T = from_origin(i0 * c, (j0 + ny) * c, c, c)
    parts: dict[int, list] = {}
    north = np.flipud(labels).astype("int32")
    for g, v in shapes(north, mask=north > 0, connectivity=4, transform=T):
        parts.setdefault(int(v), []).append(shape(g))
    sr = None
    if crs is not None:
        sr = osr.SpatialReference()
        sr.ImportFromWkt(crs.to_wkt())
        sr.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(str(path))
    lyr = ds.CreateLayer("huecos", sr, ogr.wkbMultiPolygon)
    lyr.CreateField(ogr.FieldDefn("hueco", ogr.OFTInteger))
    lyr.CreateField(ogr.FieldDefn("area_m2", ogr.OFTReal))
    lyr.CreateField(ogr.FieldDefn("celdas", ogr.OFTInteger64))
    lyr.StartTransaction()
    for k in sorted(parts):
        f = ogr.Feature(lyr.GetLayerDefn())
        f.SetField("hueco", k)
        f.SetField("area_m2", float(areas[k - 1]))
        f.SetField("celdas", int(cells[k - 1]))
        f.SetGeometry(ogr.CreateGeometryFromWkt(MultiPolygon(parts[k]).wkt))
        lyr.CreateFeature(f)
    lyr.CommitTransaction()
    ds = None


CSV_COLS = ("archivo", "tamano_bytes", "version", "formato_punto", "crs", "puntos_cabecera", "puntos_leidos",
            "extension_cabecera", "extension_real", "escala", "tiempo_gps", "bit_gps_ajustado", "bit_wkt", "clases", "retornos_max",
            "retornos_cabecera_coinciden", "n_point_source_ids", "point_source_ids", "puntos_withheld", "puntos_synthetic", "puntos_overlap",
            "return_number_mayor_que_number_of_returns", "return_number_cero", "number_of_returns_cero", "puntos_clase_0",
            "puntos_point_source_id_0", "puntos_fuera_de_extension", "duplicados_xyz", "duplicados_xyz_tiempo", "defectos")


def _write_files_csv(path: Path, inv: list[dict[str, Any]]) -> None:
    def cell(v: Any) -> Any:
        if v is None:
            return ""
        if isinstance(v, (list, dict)):
            return "; ".join(v) if v and isinstance(v, list) and isinstance(v[0], str) else json.dumps(v, ensure_ascii=False)
        return v
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(CSV_COLS)
        for i in inv:
            w.writerow([cell(i.get(k)) for k in CSV_COLS])


def _text(res: dict[str, Any]) -> str:
    d, h, f, v, p = res["densidad"], res["huecos"], res["franjas"], res["veredicto"], res["retornos_por_pulso"]
    L = ["CONTROL DE CALIDAD DE LA ENTREGA (qc_delivery)", "",
         f"Archivos: {res['entrega']['archivos']}; puntos leídos: {res['entrega']['puntos']}; CRS: {res['entrega']['crs']}",
         f"Área evaluada: {res['area']['tipo']}, {res['area']['area_m2']} m²", "",
         f"VEREDICTO: {v['global']}"]
    for r in v["requisitos"]:
        L.append(f"  - {r['requisito']}: {r['estado']} (exigido {r['exigido']}, medido {r['medido']}): {r['motivo']}")
    le = d["lecturas"]
    L += ["", f"Densidad, celda de {d['celda_m']} m: primeros retornos {le['primeros_retornos_pts_m2']} (P05 {d['p05_pts_m2']}, "
              f"P50 {d['p50_pts_m2']}, P95 {d['p95_pts_m2']}); suelo {le['suelo_pts_m2']}; todos {le['todos_pts_m2']} pts/m²; "
              f"primeros retornos sin excluir nada {d['bruta_media_pts_m2']}",
          f"Huecos, celda de {h['celda_m']} m: {h['n']}; mayor {h['mayor_m2']} m²; total {h['total_m2']} m²; cobertura {h['cobertura_pct']} % "
          f"({h['cobertura_relativa_a']}); excluidos {h['excluidos']['n']} ({h['excluidos']['area_m2']} m²)"]
    if h.get("nota"):
        L.append(f"  {h['nota']}")
    if f["evaluable"]:
        L.append(f"Franjas, celda de {f['celda_m']} m: {f['n_celdas_lisas']} celdas lisas de {f['n_celdas_dos_franjas']} con dos "
                 f"franjas; media {f['media_m']} m; RMSD {f['rmsd_m']} m; P95 de |d| {f['p95_abs_m']} m")
    else:
        L.append(f"Franjas: no evaluable: {f['motivo']}")
    for r in res["regularidad"]:
        L.append(f"Franja {r['franja']}: ANPS {r['anps_m']} m; regularidad {r['regularidad_pct']} %" if r["evaluable"]
                 else f"Franja {r['franja']}: regularidad no evaluable: {r['motivo']}")
    if p.get("evaluable"):
        L.append(f"Retornos por pulso ({PULSE_NOTE}): {p['pulsos']} pulsos; {p['pct_incompletos']} % incompletos")
    if res["warnings"]:
        L += ["", "Avisos:"] + [f"  - {w}" for w in res["warnings"]]
    return "\n".join(L) + "\n"


# ------------------------------------------------------------------------------------------------- flujo

def _check_unknown_crs_near(inv: list[dict[str, Any]]) -> None:
    """Un archivo sin CRS solo sigue si queda junto a los que lo declaran: lejos, puede estar en otro sistema."""
    known = [i for i in inv if i.get("_crs") is not None and i["puntos_leidos"] > 0]
    if not known:
        return
    lo = np.min([i["_lo"][:2] for i in known], axis=0)
    hi = np.max([i["_hi"][:2] for i in known], axis=0)
    for i in inv:
        if i.get("_crs") is None and i["puntos_leidos"] > 0:
            a, b = i["_lo"][:2], i["_hi"][:2]
            gap = np.maximum(np.maximum(lo - b, a - hi), 0.0)
            if float(np.hypot(*gap)) > float(max(b - a)):
                raise ToolError(f"{i['archivo']} no declara CRS y queda lejos del resto de la entrega: puede estar en otro sistema. "
                                "Asígnale el CRS o quítalo de la entrega.")


def run(files: list[Path], out_json: Path, spec: dict[str, Any] | None, aoi: str | None, void_exclusions: list[str] | None,
        density_cell_m: float, void_cell_m: float | None, swath_cell_m: float, overlap_classes: list[int], noise_classes: list[int],
        swath_max_slope_pct: float, swath_max_roughness_m: float, allow_unknown_crs: bool,
        step: Callable[[str, float], None] = lambda *_: None,
        flight_azimuth_deg: dict[int, float] | None = None) -> tuple[dict[str, Any], list[Path]]:
    from . import pdal_engine as eng
    warns: list[str] = []
    user_az = {int(k): float(v) for k, v in (flight_azimuth_deg or {}).items()}

    def flight(k: int) -> tuple[tuple[float, float] | None, str]:
        """O3: el eje de vuelo de una franja: el indicado por el usuario o el estimado del tiempo GPS."""
        if k in user_az:
            a = math.radians(user_az[k])
            return (math.sin(a), math.cos(a)), AXIS_USER
        return axis.direction(k), AXIS_EST
    ov_cls, noise = np.asarray(overlap_classes, np.uint8), np.asarray(noise_classes, np.uint8)

    # --- primera pasada: inventario, cuentas de densidad y eje de vuelo
    cnt = _Counts(density_cell_m)
    axis = _Axis()
    inv: list[dict[str, Any]] = []
    for n, p in enumerate(files):
        step(f"Inventario: {p.name}", 0.02 + 0.2 * n / len(files))
        inv.append(_inventory(p, eng.srs_of_cloud, cnt, axis, ov_cls, noise))
    readable = [i for i in inv if i["puntos_leidos"] > 0]
    for i in inv:
        for d in i["defectos"]:
            warns.append(f"{i['archivo']}: {d}.")
    if not readable:
        raise ToolError("Ningún archivo de la entrega se pudo leer: " + "; ".join(warns))
    crss = [i["_crs"] for i in inv if i.get("_crs") is not None]
    for i in inv:
        c = i.get("_crs")
        if c is not None and not (c.sub_crs_list[0] if c.is_compound else c).is_projected:
            raise ToolError(f"{i['archivo']} está en coordenadas geográficas ({c.name}): reproyecta la entrega antes de medirla.")
    if any(c != crss[0] for c in crss[1:]):
        raise ToolError("Los archivos de la entrega tienen CRS distintos: "
                        + "; ".join(f"{i['archivo']}: {i['crs']}" for i in inv if i.get("crs")) + ".")
    crs = crss[0] if crss else None
    if crs is None:
        if not allow_unknown_crs:
            raise ToolError("Ningún archivo de la entrega declara CRS. Asígnalo o confirma que las coordenadas ya están en "
                            "metros con allow_unknown_crs=True.")
        warns.append("Ningún archivo declara CRS: se asume que las coordenadas están en metros (allow_unknown_crs).")
    else:
        _check_unknown_crs_near(inv)
    incompletos = [i["archivo"] for i in inv if not i["completo"]]
    lo = np.min([i["_lo"] for i in readable], axis=0)
    hi = np.max([i["_hi"] for i in readable], axis=0)
    geom = load_polygons(aoi, crs, warns, "aoi") if aoi else None
    excl_geom = None
    if void_exclusions:
        from shapely.ops import unary_union
        excl_geom = unary_union([load_polygons(v, crs, warns, "void_exclusions") for v in void_exclusions])
    bx0, by0, bx1, by1 = float(lo[0]), float(lo[1]), float(hi[0]), float(hi[1])
    if geom is not None:
        a0, b0, a1, b1 = geom.bounds
        bx0, by0, bx1, by1 = min(bx0, a0), min(by0, b0), max(bx1, a1), max(by1, b1)

    # --- densidad
    step("Densidad", 0.24)
    c = density_cell_m
    i0, j0, nx, ny = _grid(bx0, by0, bx1, by1, c)
    _guard(nx * ny, 30, "densidad", "Aumenta density_cell_m.")
    F = cnt.final(i0, j0, nx, ny)
    del cnt
    area = _area_mask(F["any"] > 0, geom, i0, j0, c)
    if not area.any():
        raise ToolError("El área evaluada no tiene ninguna celda: revisa el aoi.")
    by_basis = {"primeros_retornos": F["valid"][area] / c ** 2, "suelo": F["ground"][area] / c ** 2, "todos": F["all"][area] / c ** 2}
    dens = by_basis["primeros_retornos"]
    q05, q50, q95 = np.percentile(dens, [5, 50, 95])
    densidad = {"celda_m": c, "celdas": int(area.sum()), "media_pts_m2": float(dens.mean()), "p05_pts_m2": float(q05),
                "p50_pts_m2": float(q50), "p95_pts_m2": float(q95), "min_pts_m2": float(dens.min()), "max_pts_m2": float(dens.max()),
                "bruta_media_pts_m2": float((F["raw"][area] / c ** 2).mean()), "suelo_media_pts_m2": float(by_basis["suelo"].mean()),
                "lecturas": {f"{k}_pts_m2": float(v.mean()) for k, v in by_basis.items()},
                "definicion": "primeros retornos sin withheld, sin solape (bit overlap u overlap_classes) y sin ruido (noise_classes)"}
    den_tif = sibling_output(out_json, "densidad", ".tif")
    _write_raster(den_tif, np.flipud(np.where(area, F["valid"] / c ** 2, NODATA)), i0, j0, c, crs)

    def pct_ok(basis: str, v: float) -> float:
        return float((by_basis[basis] >= v).mean() * 100)

    # --- segunda pasada: huecos, franjas, pulsos, duplicados y primeros retornos por franja
    mean_d = densidad["media_pts_m2"]
    vc = void_cell_m if void_cell_m else max(1.0, math.ceil(2 * (2 / math.sqrt(mean_d))) / 2 if mean_d > 0 else c)
    vi0, vj0, vnx, vny = _grid(bx0, by0, bx1, by1, vc)
    _guard(vnx * vny, 7, "huecos", "Aumenta void_cell_m.")
    v_any, v_valid = np.zeros((vny, vnx), bool), np.zeros((vny, vnx), bool)
    s = swath_cell_m
    si0, sj0, snx, sny = _grid(float(lo[0]), float(lo[1]), float(hi[0]), float(hi[1]), s)
    zref = math.floor(float(lo[2]))
    K = (snx >> TILE_BITS) + 1
    ox, oy = math.floor(float(lo[0])), math.floor(float(lo[1]))
    total = int(sum(i["puntos_leidos"] for i in inv))
    free_disk = shutil.disk_usage(out_json.parent).free
    if total * SPILL_BYTES_PER_POINT > 0.8 * free_disk:
        raise ToolError(f"qc_delivery necesita unos {total * SPILL_BYTES_PER_POINT / 1e9:.1f} GB temporales en {out_json.parent.name} "
                        f"y hay {free_disk / 1e9:.1f} GB libres.")
    B_pulse = int(np.clip(total // 2_000_000, 8, 512))
    has_time = all(i.get("_gps", False) for i in readable)
    tmp = Path(tempfile.mkdtemp(prefix="qc_", dir=out_json.parent))
    try:
        for n, i in enumerate(inv):
            if i["puntos_leidos"] == 0:
                continue
            step(f"Huecos y franjas: {i['archivo']}", 0.25 + 0.3 * n / len(inv))
            B_dup = int(np.clip(i["puntos_leidos"] // 2_000_000, 4, 256))
            file_time = bool(i.get("_gps", False))
            for ch in _chunks(Path(i["ruta"]), i["puntos_leidos"]):
                a = _fields(ch)
                ok = ~a["wh"]
                is_noise = np.isin(a["cls"], noise)
                ix = np.clip(np.floor(a["x"] / vc).astype(np.int64) - vi0, 0, vnx - 1)
                iy = np.clip(np.floor(a["y"] / vc).astype(np.int64) - vj0, 0, vny - 1)
                v_any[iy[ok], ix[ok]] = True
                # O2: el solape cuenta para los huecos (son medidas reales de la otra franja); solo la densidad lo excluye
                m = (a["rn"] == 1) & ok & ~is_noise
                v_valid[iy[m], ix[m]] = True
                # duplicados, dentro de cada archivo
                t = a["t"] if a["t"] is not None else np.zeros(len(a["x"]))
                dup = np.zeros(len(t), _DUP)
                dup["X"], dup["Y"], dup["Z"], dup["t"] = a["X"], a["Y"], a["Z"], t
                h = (a["X"].astype(np.int64) * 73856093) ^ (a["Y"].astype(np.int64) * 19349663) ^ (a["Z"].astype(np.int64) * 83492791)
                _spill(dup, np.abs(h) % B_dup, "d", tmp)
                # pulsos, en toda la entrega
                if has_time:
                    pul = np.zeros(len(t), _PULSE)
                    pul["t"], pul["s"], pul["r"], pul["n"] = t, a["psid"], a["rn"], a["nr"]
                    bits = t.view(np.uint64)
                    _spill(pul, ((bits ^ (bits >> np.uint64(29))) % np.uint64(B_pulse)).astype(np.int64), "p", tmp)
                # primeros retornos por franja, para ANPS y regularidad
                q = (a["rn"] == 1) & ok & ~is_noise
                if q.any():
                    fr = np.zeros(int(q.sum()), _FIRST)
                    fr["x"], fr["y"] = np.rint((a["x"][q] - ox) * 1000), np.rint((a["y"][q] - oy) * 1000)
                    _spill(fr, a["psid"][q], "f", tmp)
                # momentos de los planos por franja
                q = (a["nr"] == 1) & ok & ~is_noise
                if not q.any():
                    continue
                x, y, z, ps = a["x"][q], a["y"][q], a["z"][q] - zref, a["psid"][q]
                sx = np.clip(np.floor(x / s).astype(np.int64) - si0, 0, snx - 1)
                sy = np.clip(np.floor(y / s).astype(np.int64) - sj0, 0, sny - 1)
                dx, dy = x - (si0 + sx + 0.5) * s, y - (sj0 + sy + 0.5) * s
                key = (sy * snx + sx) * 65536 + ps
                u, inv_k = np.unique(key, return_inverse=True)
                rec = np.zeros(len(u), _REC)
                rec["k"] = u
                vals = {"n": None, "sx": dx, "sy": dy, "sz": z, "sxx": dx * dx, "sxy": dx * dy, "syy": dy * dy, "sxz": dx * z,
                        "syz": dy * z, "szz": z * z}
                for f, w in vals.items():
                    rec[f] = np.bincount(inv_k, w, len(u))
                cell = u >> 16
                _spill(rec, (cell // snx >> TILE_BITS) * K + ((cell % snx) >> TILE_BITS), "m", tmp)
            d_xyz = d_xyzt = 0
            for fb in sorted(tmp.glob("d*.bin")):
                a_, b_ = _dup_bucket(np.fromfile(fb, _DUP), file_time)
                d_xyz, d_xyzt = d_xyz + a_, d_xyzt + b_
                fb.unlink()
            i["duplicados_xyz"], i["duplicados_xyz_tiempo"] = d_xyz, d_xyzt if file_time else None
            if d_xyz:
                txt = f"{d_xyz} puntos repiten la posición (X, Y, Z)" + (f", {d_xyzt} de ellos también el tiempo GPS" if file_time else "")
                i["defectos"].append(txt)
                warns.append(f"{i['archivo']}: {txt}.")

        # --- huecos
        step("Huecos", 0.6)
        from scipy.ndimage import label
        struct = np.ones((3, 3), int)
        v_area = _area_mask(v_any, geom, vi0, vj0, vc)
        void = v_area & ~v_valid
        ex_n, ex_area = 0, 0.0
        if excl_geom is not None:
            ex = _poly_mask(excl_geom, v_area.shape, vi0, vj0, vc)
            ex_void = void & ex
            ex_n = int(label(ex_void, structure=struct)[1])
            ex_area = float(ex_void.sum()) * vc ** 2
            void &= ~ex
            v_area &= ~ex
        labels, nv = label(void, structure=struct)
        cells = np.bincount(labels.ravel(), minlength=nv + 1)[1:].astype(np.int64).tolist() if nv else []
        areas = [n * vc ** 2 for n in cells]
        total_area = float(v_area.sum()) * vc ** 2
        huecos = {"celda_m": vc, "celda_por_defecto": void_cell_m is None, "n": int(nv), "mayor_m2": float(max(areas, default=0.0)),
                  "total_m2": float(sum(areas)), "area_evaluada_m2": total_area,
                  "cobertura_pct": float(100 * (1 - sum(cells) / max(int(v_area.sum()), 1))),
                  "cobertura_relativa_a": "aoi" if geom is not None else "huella con datos",
                  "excluidos": {"n": ex_n, "area_m2": ex_area}}
        if geom is None:
            huecos["nota"] = EXTERIOR_NOTE
            warns.append(EXTERIOR_NOTE[0].upper() + EXTERIOR_NOTE[1:] + ".")
        voids_gpkg = sibling_output(out_json, "huecos", ".gpkg")
        _write_voids(voids_gpkg, labels, areas, cells, vi0, vj0, vc, crs)
        del labels, void, v_any, v_valid, v_area

        # --- franjas
        step("Franjas", 0.68)
        import rasterio
        from rasterio.transform import from_origin
        from rasterio.windows import Window
        fr_tif = sibling_output(out_json, "franjas", ".tif")
        two = 0
        pairs: dict[tuple[int, int], list[tuple[np.ndarray, np.ndarray]]] = {}
        with rasterio.open(fr_tif, "w", driver="GTiff", width=snx, height=sny, count=1, dtype="float32", nodata=NODATA,
                           crs=crs.to_wkt() if crs is not None else None, transform=from_origin(si0 * s, (sj0 + sny) * s, s, s),
                           compress="deflate", tiled=True, blockxsize=256, blockysize=256, BIGTIFF="IF_SAFER") as ds:
            for fb in sorted(tmp.glob("m*.bin"), key=lambda q: int(q.stem[1:])):
                t = _swath_tile(np.fromfile(fb, _REC), swath_max_slope_pct / 100, swath_max_roughness_m)
                fb.unlink()
                two += t["two"]
                if len(t["d"]) == 0:
                    continue
                cx, cy = t["cell"] % snx, t["cell"] // snx
                tx, ty = int(cx[0]) >> TILE_BITS, int(cy[0]) >> TILE_BITS
                w, h = min(1 << TILE_BITS, snx - (tx << TILE_BITS)), min(1 << TILE_BITS, sny - (ty << TILE_BITS))
                arr = np.full((h, w), NODATA, "float32")
                arr[cy - (ty << TILE_BITS), cx - (tx << TILE_BITS)] = t["d"]
                ds.write(np.flipud(arr), 1, window=Window(tx << TILE_BITS, sny - (ty << TILE_BITS) - h, w, h))
                X, Y = (si0 + cx + 0.5) * s, (sj0 + cy + 0.5) * s
                code = t["a"] * 65536 + t["b"]
                for cd in np.unique(code):
                    q = code == cd
                    pairs.setdefault((int(cd) >> 16, int(cd) & 0xFFFF), []).append((np.c_[X[q], Y[q]], t["d"][q]))

        # --- retornos por pulso (indicador)
        step("Retornos por pulso", 0.78)
        if has_time:
            tot = np.zeros(5, np.int64)
            for fb in sorted(tmp.glob("p*.bin")):
                tot += _pulse_bucket(np.fromfile(fb, _PULSE))
                fb.unlink()
            pulsos = {"evaluable": True, "pulsos": int(tot[0]), "completos": int(tot[1]), "pct_incompletos": float(100 * (1 - tot[1] / tot[0])),
                      "con_retorno_repetido": int(tot[2]), "con_n_distinto": int(tot[3]), "faltan_retornos": int(tot[4]), "nota": PULSE_NOTE}
        else:
            pulsos = {"evaluable": False, "motivo": "algún formato de punto no tiene tiempo GPS", "nota": PULSE_NOTE}

        # --- ANPS y regularidad por franja
        step("ANPS y regularidad", 0.85)
        regularidad = []
        for fb in sorted(tmp.glob("f*.bin"), key=lambda q: int(q.stem[1:])):
            k = int(fb.stem[1:])
            ax, src = flight(k)
            regularidad.append(_regularity(fb, ax, k, src))
            fb.unlink()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    psids = sorted({v for i in inv for v in i.get("point_source_ids", [])})
    franjas: dict[str, Any] = {"celda_m": s, "point_source_ids": psids, "n_celdas_dos_franjas": two, "n_celdas_lisas": 0,
                               "filtro": {"pendiente_max_pct": swath_max_slope_pct, "rugosidad_max_m": swath_max_roughness_m},
                               "signo": "d = franja de PointSourceId menor − mayor"}
    all_d = [d for v in pairs.values() for _, d in v]
    if all_d:
        d = np.concatenate(all_d)
        st = _swath_stats(d)
        por_par = []
        for (pa, pb), v in sorted(pairs.items()):
            xy, dd = np.concatenate([a for a, _ in v]), np.concatenate([b for _, b in v])
            ua, ub = flight(pa)[0], flight(pb)[0]
            ax = None
            if ua is not None and ub is not None:
                sg = 1.0 if ua[0] * ub[0] + ua[1] * ub[1] >= 0 else -1.0
                mx, my = ua[0] + sg * ub[0], ua[1] + sg * ub[1]
                hn = math.hypot(mx, my)
                ax = (mx / hn, my / hn) if hn > 0 else None
            por_par.append({"franja_menor": pa, "franja_mayor": pb, **_swath_stats(dd), "tendencia": _trend(xy[:, 0], xy[:, 1], dd, ax)})
        franjas.update(evaluable=True, estado="evaluado", n_celdas_lisas=st["n_celdas"], media_m=st["media_m"], rmsd_m=st["rmsd_m"],
                       p95_abs_m=st["p95_abs_m"], por_par=por_par, motivo="")
    else:
        why = ("la entrega tiene una sola franja (un solo PointSourceId)" if len(psids) < 2 else
               "ninguna celda tiene exactamente dos franjas con ≥ 4 retornos únicos cada una" if two == 0 else
               "ninguna celda con dos franjas es lisa con los filtros indicados")
        franjas.update(evaluable=False, estado="no evaluable", motivo=why)
        warns.append(f"Desajuste entre franjas no evaluable: {why}.")

    # --- eje de vuelo: estimado o indicado
    est = [r["franja"] for r in regularidad if r.get("eje_origen") == AXIS_EST]
    if est:
        warns.append(f"Franjas {est}: {AXIS_EST}. Se puede fijar con flight_azimuth_deg.")
    unknown_az = sorted(set(user_az) - set(psids))
    if unknown_az:
        warns.append(f"flight_azimuth_deg nombra franjas que no están en la entrega: {unknown_az}.")

    # --- resultado
    step("Veredicto", 0.95)
    classes: dict[str, int] = {}
    for i in inv:
        for k, v in (i.get("clases") or {}).items():
            classes[k] = classes.get(k, 0) + v
    M = {"incompletos": incompletos, "densidad": densidad, "huecos": huecos, "franjas": franjas, "clases": classes, "inventario": inv,
         "con_aoi": geom is not None, "crs": crs.to_string() if crs is not None else None, "pct_celdas_cumplen": pct_ok,
         "regularidad": regularidad}
    verdict = evaluate(spec, M)
    files_csv = sibling_output(out_json, "archivos", ".csv")
    _write_files_csv(files_csv, inv)
    out_txt = sibling_output(out_json, "", ".txt")
    res: dict[str, Any] = {
        "veredicto": verdict,
        "entrega": {"archivos": len(inv), "archivos_con_defectos": sum(bool(i["defectos"]) for i in inv),
                    "puntos": total, "crs": M["crs"], "clases": {k: classes[k] for k in sorted(classes, key=int)},
                    "point_source_ids": psids, "extension": [float(v) for v in (*lo, *hi)], "lectura_completa": not incompletos},
        "area": {"tipo": "aoi" if geom is not None else "huella con datos", "area_m2": huecos["area_evaluada_m2"]},
        "densidad": densidad, "huecos": huecos, "franjas": franjas, "regularidad": regularidad, "retornos_por_pulso": pulsos,
        "archivos_salida": {"json": str(out_json), "txt": str(out_txt), "archivos_csv": str(files_csv), "densidad_tif": str(den_tif),
                            "huecos_gpkg": str(voids_gpkg), "franjas_tif": str(fr_tif)},
        "warnings": warns,
    }
    full = dict(res)
    full["archivos"] = [{k: v for k, v in i.items() if not k.startswith("_")} for i in inv]
    out_json.write_text(json.dumps(full, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    out_txt.write_text(_text(res), encoding="utf-8")
    return res, [out_json, out_txt, files_csv, den_tif, voids_gpkg, fr_tif]
