"""Motor PDAL: validación de pipelines, ejecución, metadatos y verificación de CRS."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pdal
from pyproj import CRS

from .workspace import POINT_EXTS, ToolError, output_dir

# Etapas bloqueadas en run_pipeline (se comprueban aunque no estén instaladas: un cambio de
# PDAL_DRIVER_PATH o de versión podría activarlas).
BLOCKED_STAGES = {
    # Ejecutan código arbitrario: Python (pdal-plugins instala filters.python y readers.numpy;
    # readers.numpy importa y llama 'module'/'function'), Julia o comandos del sistema
    # (filters.shell, condicionado a PDAL_ALLOW_SHELL, pero se bloquea igual).
    "filters.python", "filters.programmable", "filters.predicate", "readers.numpy",
    "filters.julia", "filters.shell",
    # Ganchos de la API C++ (callbacks y punteros de memoria): sin uso legítimo desde JSON.
    "filters.streamcallback", "readers.memoryview",
    # Acceden a bases de datos o almacenes externos.
    "readers.pgpointcloud", "writers.pgpointcloud", "readers.tiledb", "writers.tiledb",
    # Leen archivos o URL listados dentro de otro archivo (índice de teselas, catálogo STAC),
    # saltándose la comprobación de entradas.
    "readers.tindex", "readers.stac",
}
# Opciones de filtros que abren otro origen de datos con GDAL/OGR. Deben ser archivos locales
# existentes: así no se aceptan cadenas de conexión ('PG:...') ni rutas remotas ('/vsicurl/...').
FILE_OPTIONS = {"filters.colorization": "raster", "filters.hag_dem": "raster",
                "filters.dem": "raster", "filters.overlay": "datasource"}
ALLOWED_WRITERS = {"writers.las", "writers.copc", "writers.gdal", "writers.raster",
                   "writers.text", "writers.ply"}

ASPRS_CLASSES = {
    0: "Creado, nunca clasificado", 1: "No clasificado", 2: "Suelo", 3: "Vegetación baja",
    4: "Vegetación media", 5: "Vegetación alta", 6: "Edificación", 7: "Ruido bajo",
    8: "Reservado / punto clave", 9: "Agua", 10: "Ferrocarril", 11: "Superficie vial",
    12: "Reservado / solape", 13: "Cable - guarda", 14: "Cable - conductor", 15: "Torre de transmisión",
    16: "Conector de cable", 17: "Tablero de puente", 18: "Ruido alto",
}


def reader_for(path: Path) -> dict[str, Any]:
    name = path.name.lower()
    if name.endswith(".copc.laz"):
        return {"type": "readers.copc", "filename": str(path)}
    ext = path.suffix.lower()
    if ext in (".las", ".laz"):
        return {"type": "readers.las", "filename": str(path)}
    if ext == ".e57":
        return {"type": "readers.e57", "filename": str(path)}
    if ext == ".ply":
        return {"type": "readers.ply", "filename": str(path)}
    if ext == ".pcd":
        return {"type": "readers.pcd", "filename": str(path)}
    if ext == ".pts":   # Leica PTS: 1.ª línea con el conteo, luego x y z intensidad r g b (H12)
        return {"type": "readers.pts", "filename": str(path)}
    if ext == ".ptx":   # Leica PTX: escaneo por estaciones con su transformación
        return {"type": "readers.ptx", "filename": str(path)}
    if ext == ".bpf":
        return {"type": "readers.bpf", "filename": str(path)}
    if ext in (".xyz", ".txt", ".csv"):
        return {"type": "readers.text", "filename": str(path)}
    if ext in (".rcp", ".rcs"):
        raise ToolError("RCP/RCS es un formato propietario de Autodesk ReCap. Exporta desde ReCap Pro a E57 (escaneo terrestre: conserva estaciones e intensidad) o a LAS/LAZ, y abre ese archivo.")
    raise ToolError(f"Formato de nube no soportado: {path.suffix}")


def writer_for(path: Path, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    name = path.name.lower()
    if name.endswith(".copc.laz"):
        w = {"type": "writers.copc", "filename": str(path), "forward": "all"}
    elif path.suffix.lower() in (".las", ".laz"):
        w = {"type": "writers.las", "filename": str(path), "forward": "all",
             "minor_version": 4, "extra_dims": "all"}
        if path.suffix.lower() == ".laz":
            w["compression"] = "true"
    elif path.suffix.lower() in (".csv", ".txt", ".xyz"):
        w = {"type": "writers.text", "filename": str(path), "format": "csv",
             "order": "X,Y,Z,Classification", "keep_unspecified": "false"}
    elif path.suffix.lower() == ".ply":
        w = {"type": "writers.ply", "filename": str(path)}
    else:
        raise ToolError(f"Formato de salida no soportado: {path.suffix}")
    if extra:
        w.update(extra)
    return w


def validate_pipeline(stages: list[dict[str, Any]], allowed_out: Path | None = None) -> list[str]:
    """Valida un pipeline antes de ejecutarlo. Devuelve advertencias; lanza ToolError si es inválido."""
    if not isinstance(stages, list) or not stages:
        raise ToolError("El pipeline debe ser una lista no vacía de etapas.")
    warnings: list[str] = []
    available = set(_available_stages())
    has_reader = has_writer = False
    for i, st in enumerate(stages):
        if not isinstance(st, dict) or "type" not in st:
            raise ToolError(f"Etapa {i}: cada etapa debe ser un objeto con 'type'.")
        t = st["type"]
        if t in BLOCKED_STAGES:
            raise ToolError(f"Etapa {i}: '{t}' está bloqueada por seguridad.")
        if available and t not in available:
            raise ToolError(f"Etapa {i}: '{t}' no existe en esta instalación de PDAL.")
        opt = FILE_OPTIONS.get(t)
        if opt and opt in st and not Path(str(st[opt])).is_file():
            raise ToolError(f"Etapa {i}: '{opt}' de {t} debe ser un archivo local existente: {st[opt]}")
        kind = t.split(".")[0]
        if kind == "readers":
            has_reader = True
            fn = st.get("filename")
            if not fn or not Path(fn).exists():
                raise ToolError(f"Etapa {i}: el archivo de entrada no existe: {fn}")
        elif kind == "writers":
            has_writer = True
            if t not in ALLOWED_WRITERS:
                raise ToolError(f"Etapa {i}: escritor '{t}' no permitido. Usa: {sorted(ALLOWED_WRITERS)}")
            fn = st.get("filename")
            if not fn:
                raise ToolError(f"Etapa {i}: el escritor necesita 'filename'.")
            out = Path(fn).resolve()
            if out.exists():
                raise ToolError(f"Etapa {i}: la salida ya existe y no se sobrescribe: {out}")
            if allowed_out and allowed_out.resolve() not in out.parents:
                raise ToolError(f"Etapa {i}: las salidas deben ir dentro de {allowed_out}")
        elif kind != "filters":
            raise ToolError(f"Etapa {i}: tipo desconocido '{t}'.")
    if not has_reader:
        raise ToolError("El pipeline no tiene lector (readers.*).")
    if not has_writer:
        warnings.append("El pipeline no escribe ningún archivo; solo se calculan resultados en memoria.")
    return warnings


_STAGES_CACHE: list[str] | None = None


def _available_stages() -> list[str]:
    global _STAGES_CACHE
    if _STAGES_CACHE is None:
        try:
            exe = shutil.which("pdal")
            out = subprocess.run([exe, "--drivers", "--showjson"], capture_output=True,
                                 text=True, timeout=60, check=True).stdout
            _STAGES_CACHE = [d["name"] for d in json.loads(out)]
        except Exception:
            _STAGES_CACHE = []
    return _STAGES_CACHE


def list_stages(contains: str = "") -> list[dict[str, str]]:
    exe = shutil.which("pdal")
    out = subprocess.run([exe, "--drivers", "--showjson"], capture_output=True,
                         text=True, timeout=60, check=True).stdout
    return [{"name": d["name"], "description": d.get("description", "")}
            for d in json.loads(out)
            if contains.lower() in d["name"].lower() and d["name"] not in BLOCKED_STAGES]


# --------------------------------------------------------------------------- nubes en memoria (F3b)
# process_terrain encadena ruido -> suelo -> MDT. Dentro de memory_scope(), una nube que un paso
# acaba de calcular se registra con keep_in_memory(ruta, array) y los pasos siguientes la toman de
# memoria en lugar de releer el archivo: pipelines que empiezan por un lector de esa ruta,
# class_counts, la huella y el análisis de huecos, y el muestreo de perfiles. Fuera de un ámbito
# no cambia nada. El registro es por hilo: un trabajo concurrente nunca ve los arrays de otro.
_MEM = threading.local()


def _mem() -> dict[str, Any]:
    if not hasattr(_MEM, "arrays"):
        _MEM.arrays, _MEM.scopes = {}, []
    return _MEM.arrays


def _mem_key(path: Any) -> str:
    return os.path.normcase(str(Path(path).resolve()))


@contextmanager
def memory_scope():
    arrays = _mem()
    _MEM.scopes.append({})
    try:
        yield
    finally:
        for k, prev in _MEM.scopes.pop().items():
            _MEM.__dict__.get("consumable", set()).discard(k)
            if prev is None:
                arrays.pop(k, None)
            else:
                arrays[k] = prev


def keep_in_memory(path: Any, arr, consumable: bool = False) -> bool:
    """Registra el array de la nube 'path' en el ámbito activo (no hace nada sin ámbito).
    consumable=True (H37): el flujo ya no lo necesita tal cual y el paso siguiente puede modificarlo
    en lugar de copiarlo (classify_ground; ver take_memory_array)."""
    arrays = _mem()
    if not _MEM.scopes:
        return False
    k = _mem_key(path)
    _MEM.scopes[-1].setdefault(k, arrays.get(k))
    arrays[k] = arr
    consumable_keys = _MEM.__dict__.setdefault("consumable", set())
    (consumable_keys.add if consumable else consumable_keys.discard)(k)
    return True


def memory_array(path: Any):
    arrays = _mem()
    return arrays.get(_mem_key(path)) if arrays else None


@contextmanager
def memory_only_outputs():
    """Dentro de este ámbito, classify_ground deja su nube en memoria (keep_in_memory) y no la escribe en
    disco (teselas de F3d, H37)."""
    _MEM.__dict__["memory_only"] = _MEM.__dict__.get("memory_only", 0) + 1
    try:
        yield
    finally:
        _MEM.__dict__["memory_only"] -= 1


def memory_outputs_only() -> bool:
    return bool(_MEM.__dict__.get("memory_only", 0)) and bool(getattr(_MEM, "scopes", []))


def take_memory_array(path: Any):
    """Array en memoria para modificarlo: el propio si se registró consumable (sin copia), si no una copia.
    None si no está en memoria."""
    arr = memory_array(path)
    if arr is None:
        return None
    return arr if _mem_key(path) in _MEM.__dict__.get("consumable", set()) else arr.copy()


def _memory_source(stages: list[dict[str, Any]]):
    """(ruta, array) si el pipeline empieza por el único lector y su archivo está en memoria."""
    if not stages or not stages[0].get("type", "").startswith("readers.") or "filename" not in stages[0]:
        return None
    if any(st.get("type", "").startswith("readers.") for st in stages[1:]) or set(stages[0]) - {"type", "filename"}:
        return None  # varios lectores u opciones del lector (override_srs, count...): se lee el archivo
    arr = memory_array(stages[0]["filename"])
    return (Path(stages[0]["filename"]), arr) if arr is not None else None


def _pipeline(stages: list[dict[str, Any]]):
    src = _memory_source(stages)
    if src is None:
        return pdal.Pipeline(json.dumps(stages)), None
    return pdal.Pipeline(json.dumps(stages[1:]), arrays=[src[1]]), src[0]


def _stamp_crs(stages: list[dict[str, Any]], source: Path) -> None:
    """Con un array como entrada PDAL no conoce el CRS: se lo asigna a los rásteres escritos."""
    import rasterio
    crs = srs_of_cloud(source)
    if crs is None:
        return
    for st in stages:
        if st.get("type") in ("writers.raster", "writers.gdal") and Path(st["filename"]).exists():
            with rasterio.open(st["filename"], "r+") as ds:
                if ds.crs is None:
                    ds.crs = rasterio.crs.CRS.from_wkt(crs.to_wkt())


def run(stages: list[dict[str, Any]], allowed_out: Path | None = None,
        keep_arrays: bool = False, arrays=None, srs_from: Path | None = None) -> dict[str, Any]:
    """arrays: array de entrada (el pipeline no lleva lector); srs_from: archivo cuyo CRS se asigna a
    los rásteres escritos (PDAL no lo conoce con arrays)."""
    warnings = validate_pipeline(stages, allowed_out) if arrays is None else []
    if arrays is not None:
        for i, st in enumerate(stages):
            t = st.get("type", "")
            if t in BLOCKED_STAGES or not (t.startswith("filters.") or t in ("writers.raster", "writers.gdal")):
                raise ToolError(f"Etapa {i}: no permitida con arrays ({t}).")
        pipe = pdal.Pipeline(json.dumps(stages), arrays=[arrays])
        try:
            count = pipe.execute()
        except RuntimeError as e:
            raise ToolError(f"PDAL falló: {e}") from e
        if srs_from is not None:
            _stamp_crs(stages, Path(srs_from))
        return {"points": int(count), "warnings": [], "pipeline": pipe, "log": pipe.log.strip() if pipe.log else ""}
    pipe, mem_src = _pipeline(stages)
    try:
        if not keep_arrays and mem_src is None and pipe.streamable:
            count = pipe.execute_streaming(chunk_size=1_000_000)
        else:
            count = pipe.execute()
    except RuntimeError as e:
        raise ToolError(f"PDAL falló: {e}") from e
    if mem_src is not None:
        _stamp_crs(stages, mem_src)
    return {"points": int(count), "warnings": warnings, "pipeline": pipe,
            "log": pipe.log.strip() if pipe.log else ""}


def quickinfo(path: Path) -> dict[str, Any]:
    reader = reader_for(path)
    pipe = pdal.Pipeline(json.dumps([reader]))
    try:
        info = pipe.quickinfo
    except RuntimeError:
        # Algunos lectores (readers.pts, readers.text...) no ofrecen resumen sin leer: se lee entero.
        pipe = pdal.Pipeline(json.dumps([reader]))
        pipe.execute()
        a = pipe.arrays[0]
        b = {f"{k}{m}": float(getattr(a[k.upper()], m)()) for k in ("x", "y", "z") for m in ("min", "max")} if len(a) else {}
        return {"num_points": int(len(a)), "bounds": b, "srs": {}, "dimensions": ", ".join(a.dtype.names)}
    return info.get(reader["type"], next(iter(info.values()), {}))


def header_software(path: Path) -> str | None:
    """software_id de la cabecera LAS/LAZ (None en otros formatos o si no se puede leer)."""
    if path.suffix.lower() not in (".las", ".laz"):
        return None
    try:
        p = pdal.Pipeline(json.dumps([{**reader_for(path), "count": 1}]))
        p.execute()
        return (p.metadata["metadata"].get("readers.las", {}).get("software_id") or "").strip() or None
    except Exception:  # noqa: BLE001
        return None


def srs_of_cloud(path: Path) -> CRS | None:
    try:
        srs = quickinfo(path).get("srs", {})
        wkt = srs.get("compoundwkt") or srs.get("wkt") or srs.get("horizontal")
        return CRS.from_user_input(wkt) if wkt else None
    except Exception:
        return None


def describe_crs(crs: CRS | None) -> dict[str, Any]:
    if crs is None:
        return {"defined": False}
    epsg = crs.to_epsg(min_confidence=70)
    horiz = crs.sub_crs_list[0] if crs.is_compound else crs
    vert = crs.sub_crs_list[1] if crs.is_compound and len(crs.sub_crs_list) > 1 else None
    units = horiz.axis_info[0].unit_name if horiz.axis_info else None
    return {
        "defined": True,
        "name": crs.name,
        "epsg": epsg,
        "projected": horiz.is_projected,
        "horizontal_units": units,
        "vertical": vert.name if vert else None,
    }


def require_metric_crs(path: Path, allow_unknown: bool = False) -> CRS | None:
    """Las operaciones métricas (MDT, volúmenes, curvas) exigen un CRS proyectado.
    Falla en lugar de suponer, salvo que el usuario lo autorice explícitamente."""
    crs = srs_of_cloud(path)
    if crs is None:
        if allow_unknown:
            return None
        raise ToolError(
            f"{path.name} no tiene CRS definido. Asígnalo con reproject(assign_crs=...) "
            "o confirma que las coordenadas ya están en metros con allow_unknown_crs=True.")
    horiz = crs.sub_crs_list[0] if crs.is_compound else crs
    if not horiz.is_projected:
        raise ToolError(
            f"{path.name} está en coordenadas geográficas ({crs.name}). "
            "Reproyecta a un sistema proyectado (p. ej. UTM / Magna-SIRGAS origen nacional) antes de medir.")
    require_metre_units(crs, path.name)
    return crs


def require_metre_units(crs: Any, name: str) -> None:
    """Las unidades lineales (horizontales y, si las hay, verticales) deben ser metros (H19)."""
    crs = CRS.from_user_input(crs)
    for axis in crs.axis_info:
        if axis.unit_name and abs(axis.unit_conversion_factor - 1.0) > 1e-9:
            raise ToolError(
                f"{name} usa '{axis.unit_name}' ({axis.unit_conversion_factor:g} m) en el eje {axis.name}: las "
                "medidas saldrían en esas unidades con etiqueta de metros. Reproyecta a un CRS en metros "
                "(p. ej. EPSG:9377) antes de medir.")


def summarize_output(path: Path) -> dict[str, Any]:
    try:
        qi = quickinfo(path)
        b = qi.get("bounds", {})
        return {"file": str(path), "points": qi.get("num_points"),
                "bounds": {k: round(v, 3) for k, v in b.items()} if b else None}
    except Exception as e:
        return {"file": str(path), "error": str(e)}


def class_counts_array(cls) -> dict[str, int]:
    import numpy as np
    u, c = np.unique(np.asarray(cls), return_counts=True)
    return {f"{int(k)} {ASPRS_CLASSES.get(int(k), 'Usuario')}": int(v) for k, v in zip(u, c)}


def class_counts(path: Path) -> dict[str, int]:
    arr = memory_array(path)
    if arr is not None:
        return class_counts_array(arr["Classification"])
    stages = [reader_for(path), {"type": "filters.stats", "dimensions": "Classification",
                                 "count": "Classification"}]
    pipe = pdal.Pipeline(json.dumps(stages))
    pipe.execute()
    stats = pipe.metadata["metadata"]["filters.stats"]["statistic"]
    stats = stats if isinstance(stats, list) else [stats]
    out: dict[str, int] = {}
    for s in stats:
        if s.get("name") == "Classification":
            for item in s.get("counts", []):
                val, n = item.split("/")
                code = int(float(val))
                out[f"{code} {ASPRS_CLASSES.get(code, 'Usuario')}"] = int(n)
    return out


def read_cloud(path: Path):
    """Lee una nube completa a un array. LAS/LAZ con lazrs en paralelo cuando está disponible
    (≈5× más rápido que PDAL); en cualquier otro caso, PDAL."""
    from . import lasio
    name = path.name.lower()
    if lasio.available() and path.suffix.lower() in (".las", ".laz") and not name.endswith(".copc.laz"):
        try:
            return lasio.read(path)
        except Exception:  # noqa: BLE001 - formato raro: se usa PDAL
            pass
    arr, _ = read_arrays([reader_for(path)])
    return arr


def read_arrays(stages: list[dict[str, Any]]):
    """Ejecuta un pipeline sin escritor y devuelve (array numpy, metadatos)."""
    validate_pipeline(stages)
    pipe, mem_src = _pipeline(stages)
    try:
        pipe.execute()
    except RuntimeError as e:
        raise ToolError(f"PDAL falló: {e}") from e
    # Con un array de entrada no hay metadatos del lector: se leen de la cabecera (un punto)
    meta = reader_metadata(mem_src) if mem_src is not None else pipe.metadata["metadata"]
    return pipe.arrays[0], meta


def run_on_array(stages: list[dict[str, Any]], arr) -> Any:
    """Ejecuta filtros PDAL sobre un array en memoria y devuelve el array resultante."""
    for i, st in enumerate(stages):
        t = st.get("type", "")
        if t in BLOCKED_STAGES or not t.startswith("filters."):
            raise ToolError(f"Etapa {i}: solo se admiten filtros permitidos en memoria ({t}).")
    pipe = pdal.Pipeline(json.dumps(stages), arrays=[arr])
    try:
        pipe.execute()
    except RuntimeError as e:
        raise ToolError(f"PDAL falló: {e}") from e
    return pipe.arrays[0]


def run_anchored(stage: dict[str, Any], arr, cell: float, candidates=None, inplace: bool = False):
    """H33: filters.smrf / filters.pmf / filters.elm anclan su rejilla al mínimo (x, y) de los puntos
    que procesan (con 'where', solo los que lo cumplen): desplazar ese mínimo 0,5 m cambiaba la clase
    de suelo del ~5 % de los puntos. Se añaden dos centinelas que cumplen el filtro en floor(min/cell)·cell,
    cada uno en la MISMA celda que el punto más al oeste / más al sur y con Z muy por encima de la nube:
    fijan el origen en la red de la celda sin cambiar el mínimo de ninguna celda. Nunca pueden ser
    suelo (se comprueba) y se quitan del resultado. candidates: máscara de los puntos que cumplen
    el 'where' del filtro (None = todos). inplace=True escribe la clase en 'arr' y lo devuelve, sin la
    copia completa del array (H37); si no, devuelve una copia."""
    import numpy as np
    ci = np.flatnonzero(candidates) if candidates is not None else np.arange(len(arr))
    if ci.size == 0:
        return run_on_array([stage], arr)
    cls = _anchored_classes(stage, arr, cell, ci)
    res = arr if inplace else arr.copy()
    res["Classification"] = cls
    return res


def _anchored_classes(stage: dict[str, Any], arr, cell: float, ci, rows=None):
    """Núcleo de run_anchored: clase resultante de las filas 'rows' de 'arr' (None = todas), en su orden.
    ci: posiciones, dentro de esas filas, de los candidatos que cumplen el 'where' del filtro. Solo se
    copian las columnas que usa el filtro (H37: sin copias completas del array)."""
    import re

    import numpy as np
    n_rows = len(arr) if rows is None else len(rows)

    def col(n):
        return arr[n] if rows is None else arr[n][rows]

    def pick(n, pos):        # valores ORIGINALES de 'arr' en esas posiciones (antes de la corrección H35)
        return arr[n][pos] if rows is None else arr[n][rows[pos]]
    # Solo viajan a PDAL las dimensiones que usa el filtro (más rápido: 4512, 13,9 -> 10,9 s) y un
    # índice para devolver la clase a su punto: el resultado conserva el orden original.
    names = arr.dtype.names
    used = ["X", "Y", "Z", "Classification"] + [n for n in names if n not in ("X", "Y", "Z", "Classification")
                                                  and re.search(r"\b" + re.escape(n) + r"\b", str(stage.get("where", "")))]
    # TopoIdx en uint32 (H37: 4 B menos por punto en el array, en la tabla de PDAL y en su salida)
    small = np.empty(n_rows + 2, dtype=[(n, arr.dtype[n]) for n in used] + [("TopoIdx", "u4")])
    for n in used:
        small[n][:-2] = col(n)
        small[n][-2:] = pick(n, [ci[0], ci[0]])
    small["TopoIdx"] = np.arange(len(small), dtype="u4")
    # H35: algunas nubes publicadas (USGS 3DEP) traen unos pocos puntos con ReturnNumber o NumberOfReturns = 0
    # entre puntos válidos, y SMRF de PDAL se niega a procesarlas. En la copia que va al filtro se tratan como 1,
    # igual que la máscara de candidatos (NumberOfReturns <= 1); los datos de la nube no se modifican.
    for dim in ("ReturnNumber", "NumberOfReturns"):
        if dim in used:
            zero = small[dim] == 0
            if zero.any() and not zero.all():
                small[dim][zero] = 1
    # H39 (palanca 3): ci viene ordenado y sin repetidos (flatnonzero o arange): si son todas las filas, vistas sin copia
    x, y = (small["X"][:-2], small["Y"][:-2]) if len(ci) == n_rows else (small["X"][ci], small["Y"][ci])
    iw, isth = int(np.argmin(x)), int(np.argmin(y))
    ax, ay = np.floor(x[iw] / cell) * cell, np.floor(y[isth] / cell) * cell
    ztop = float(np.max(small["Z"][:-2])) + 1000.0
    for n in used:                               # mismos retornos y clase que puntos candidatos
        small[n][-2:] = pick(n, [ci[iw], ci[isth]])
    small["X"][-2:] = [ax, x[isth]]
    small["Y"][-2:] = [y[iw], ay]
    small["Z"][-2:] = ztop
    # Clase 1 (no clasificado): cumple el 'where' de ruido de los filtros y no hereda un 2 de la nube de
    # entrada (nubes ya clasificadas, como las de DJI con la clase de los autores)
    small["Classification"][-2:] = 1
    out = run_on_array([stage], small)
    del small
    idx = out["TopoIdx"]                          # u4: indexa sin pasarlo a int64 (H39, palanca 3)
    sent = idx >= n_rows
    if int(sent.sum()) != 2 or len(out) != n_rows + 2:
        raise ToolError("Anclaje de la rejilla: no se recuperaron los centinelas.")
    if (out["Classification"][sent] == 2).any():
        raise ToolError("Anclaje de la rejilla: un centinela quedó como suelo (no debería ocurrir).")
    cls = col("Classification") if rows is not None else arr["Classification"].copy()   # con rows ya es copia
    cls[idx[~sent]] = out["Classification"][~sent]
    return cls


def run_sanitized(stage: dict[str, Any], arr, inplace: bool = False):
    """H41(a): filtro de clase (CSF) sobre una copia mínima: X, Y, Z, Classification, los retornos y las
    dimensiones de su 'where', más un índice para devolver la clase a su punto en el orden original. En la
    copia, ReturnNumber / NumberOfReturns = 0 mezclados con valores válidos se tratan como 1 (igual que H35 en
    SMRF): CSF de PDAL abortaba con esa mezcla (USGS 3DEP, E). Los datos de la nube no se modifican. Sin
    retornos 0, la clase resultante es la misma que con el array completo."""
    import re

    import numpy as np
    names = arr.dtype.names
    used = ["X", "Y", "Z", "Classification"] + [n for n in ("ReturnNumber", "NumberOfReturns") if n in names]
    used += [n for n in names if n not in used and re.search(r"\b" + re.escape(n) + r"\b", str(stage.get("where", "")))]
    small = np.empty(len(arr), dtype=[(n, arr.dtype[n]) for n in used] + [("TopoIdx", "u4")])
    for n in used:
        small[n] = arr[n]
    small["TopoIdx"] = np.arange(len(arr), dtype="u4")
    for dim in ("ReturnNumber", "NumberOfReturns"):
        if dim in used:
            zero = small[dim] == 0
            if zero.any() and not zero.all():
                small[dim][zero] = 1
    out = run_on_array([stage], small)
    del small
    idx = out["TopoIdx"].astype(np.int64)
    if len(out) != len(arr) or np.bincount(idx, minlength=len(arr)).max(initial=0) != 1:
        raise ToolError(f"{stage.get('type')}: no se recuperaron todos los puntos de la copia mínima.")
    cls = np.empty(len(arr), dtype=arr["Classification"].dtype)
    cls[idx] = out["Classification"]
    res = arr if inplace else arr.copy()
    res["Classification"] = cls
    return res


# (ii-b, L-H33) SMRF de PDAL depende del TAMAÑO de su imagen: con la misma nube, recortar el borde cambia
# puntos a cientos de metros. Se fija la imagen: el filtro se ejecuta siempre por teselas de una red ABSOLUTA
# (lado CANONICAL["tile_m"], múltiplos en coordenadas del CRS) con un buffer de contexto, y cada punto toma
# la clase de la tesela cuyo núcleo lo contiene. Una tesela con los mismos puntos en núcleo + buffer da
# siempre el mismo resultado, se procese la nube entera, recortada o por teselas (F3d).
CANONICAL = {"tile_m": 500.0, "buffer_min_m": 50.0, "buffer_window_factor": 2.0,
             # H37: con nubes densas (DJI, ~1000-1500 pts/m²) la tesela canónica de 500 m con su buffer reúne
             # ~10⁸ puntos y no cabe en memoria. El lado se elige ANTES de leer, solo con la densidad de la
             # CABECERA (puntos / área del rectángulo envolvente), con umbrales fijos: nunca depende de la RAM
             # de la máquina ni de los datos leídos. Divisores de 500 m: las fronteras finas incluyen las de
             # 500 m. Umbrales: la tesela con el buffer mínimo de 50 m queda en ≲ 38 M puntos
             # ((500+100)² m² × 100, (250+100)² × 300, (125+100)² × 750); por encima, 62,5 m.
             # Hasta 100 pts/m² (PNOA, USGS 3DEP, LiDAR aéreo habitual) la red sigue siendo la de 500 m.
             "levels": ((100.0, 500.0), (300.0, 250.0), (750.0, 125.0), (float("inf"), 62.5))}

_CANON = threading.local()


def canonical_tile_m(density_pts_m2: float | None) -> float:
    """Lado de la red canónica para una densidad de cabecera (pts/m²). Sin densidad: 500 m."""
    if not density_pts_m2 or density_pts_m2 <= 0:
        return CANONICAL["tile_m"]
    return next(t for d, t in CANONICAL["levels"] if density_pts_m2 <= d)


CANONICAL_NEAR_TOL = 0.15   # aviso si la densidad de cabecera está a menos de ±15 % de un umbral
CANONICAL_NEAR_WARNING = ("la red elegida es sensible al recorte; para entregas por partes fije canonical_tile_m "
                          "(densidad de cabecera {d:.0f} pts/m², umbral {thr:g} pts/m², red {t:g} m)")


def canonical_levels() -> list[float]:
    return [t for _, t in CANONICAL["levels"]]


def check_canonical_tile(value: Any) -> float | None:
    """None para 'auto'/None; si no, el lado validado (uno de los niveles de CANONICAL)."""
    if value in (None, "auto"):
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ToolError(f"canonical_tile_m debe ser 'auto' o uno de {canonical_levels()} (recibido {value!r}).")
    if v not in canonical_levels():
        raise ToolError(f"canonical_tile_m debe ser 'auto' o uno de {canonical_levels()} (recibido {value!r}).")
    return v


def canonical_choice(explicit: Any = None, density: float | None = None, path: Path | None = None) -> dict[str, Any]:
    """Red canónica que se usará y por qué (H37): explícita > fijada por el flujo > densidad de cabecera.
    Incluye el aviso de sensibilidad al recorte si la densidad está cerca de un umbral."""
    v = check_canonical_tile(explicit)
    if v is not None:
        return {"tile_m": v, "source": "explicita"}
    cur = current_canonical_tile()
    if cur is not None:
        return {"tile_m": cur, "source": "fijada por el flujo"}
    if density is None and path is not None:
        density = header_density(path)
    t = canonical_tile_m(density)
    out: dict[str, Any] = {"tile_m": t, "source": "densidad de cabecera",
                           "header_density_pts_m2": round(density, 1) if density else None}
    for thr, _ in CANONICAL["levels"][:-1]:
        if density and abs(density / thr - 1.0) <= CANONICAL_NEAR_TOL:
            out["warning"] = CANONICAL_NEAR_WARNING.format(d=density, thr=thr, t=t)
    return out


def header_density(path: Path) -> float | None:
    """Densidad de cabecera: número de puntos / área del rectángulo envolvente (sin leer los puntos)."""
    qi = quickinfo(Path(path))
    b = qi.get("bounds") or {}
    area = (b.get("maxx", 0) - b.get("minx", 0)) * (b.get("maxy", 0) - b.get("miny", 0)) if b else 0
    n = int(qi.get("num_points") or 0)
    return n / area if area > 0 and n else None


@contextmanager
def canonical_lattice(tile_m: float):
    """Fija el lado de la red canónica dentro de un flujo (process_terrain, F3d): todas las teselas y
    pasos usan el de la nube de entrada, no el de la cabecera de cada tesela temporal."""
    stack = _CANON.__dict__.setdefault("stack", [])
    stack.append(float(tile_m))
    try:
        yield
    finally:
        stack.pop()


def current_canonical_tile() -> float | None:
    stack = getattr(_CANON, "stack", [])
    return stack[-1] if stack else None


# H39 (palanca 5, decisión de la dirección técnica del 2026-10-22): con la red fina (≤ 125 m, nubes densas) el
# buffer mínimo de 50 m dominaba el coste (con 62,5 m, cada tesela procesaba 6,8 veces sus puntos). Ahí el buffer es
# 2·window del perfil con un mínimo de 20 m; con 250 y 500 m sigue siendo máx(50, 2·window). La invariancia al
# recorte con este buffer se comprobó sobre nubes DJI (bench/README.md, H39).
CANONICAL_FINE = {"max_tile_m": 125.0, "buffer_min_m": 20.0}


def canonical_buffer(window: float, tile_m: float | None = None) -> float:
    """Buffer de contexto de las teselas canónicas: máx(50, 2·window); con la red de ≤ 125 m, máx(20, 2·window)."""
    fine = tile_m is not None and float(tile_m) <= CANONICAL_FINE["max_tile_m"]
    lo = CANONICAL_FINE["buffer_min_m"] if fine else CANONICAL["buffer_min_m"]
    return max(lo, CANONICAL["buffer_window_factor"] * float(window))


def canonical_core_index(x, y, tile_m: float | None = None):
    import numpy as np
    t = float(tile_m or CANONICAL["tile_m"])
    return np.floor(x / t).astype(np.int32), np.floor(y / t).astype(np.int32)


# H39 (palanca 1): las teselas canónicas son independientes (cada una lee la clase de ENTRADA de sus vecinas y todas
# se escriben al final) y PDAL suelta el GIL en execute, así que se procesan en hilos, con el mismo resultado al bit.
# Antes de lanzar cada tesela, la guardia de memoria suma lo estimado para las que están en vuelo con la misma
# constante y el mismo margen que F3d (batch.TILE_BYTES_PER_POINT_PEAK, MEMORY_MARGIN_BYTES); si no cabe otra, espera.
# La primera se lanza siempre, como en la v0.4.1: sin RAM para más, k = 1 y nunca hay una negativa nueva.
# TOPO_MCP_CANONICAL_THREADS=1 fija k = 1 (pruebas, máquinas compartidas); TOPO_MCP_THREADS (lotes) también lo acota.
CANONICAL_THREADS_MAX = 4


def canonical_threads() -> int:
    """Hilos para las teselas canónicas (k): 1..CANONICAL_THREADS_MAX, sin pasar de los hilos del proceso."""
    def env_int(name: str, default: int) -> int:
        try:
            return int(os.environ.get(name, default))
        except ValueError:
            return default
    own = env_int("TOPO_MCP_THREADS", -1)
    cap = (os.cpu_count() or 1) if own <= 0 else own
    return max(1, min(env_int("TOPO_MCP_CANONICAL_THREADS", CANONICAL_THREADS_MAX), CANONICAL_THREADS_MAX, cap))


def run_canonical(stage: dict[str, Any], arr, cell: float, window: float, candidates=None,
                  tile_m: float | None = None, inplace: bool = False):
    """Ejecuta el filtro (smrf/pmf) por teselas canónicas de lado tile_m (por defecto 500 m; ver
    CANONICAL), cada una anclada como en run_anchored. Devuelve el array con la clase de cada candidato
    tomada de la tesela de su núcleo; los no candidatos conservan su clase (como con el 'where' del
    filtro). inplace=True escribe en 'arr' (sin copia completa, H37). Con varias teselas, hasta
    canonical_threads() a la vez si la memoria lo permite (H39); el resultado no depende de k."""
    import numpy as np
    ci = np.flatnonzero(candidates) if candidates is not None else np.arange(len(arr))
    out = arr if inplace else arr.copy()
    if ci.size == 0:
        return out
    t = float(tile_m or CANONICAL["tile_m"])
    b = canonical_buffer(window, t)
    x, y = arr["X"][ci], arr["Y"][ci]
    ti, tj = canonical_core_index(x, y, t)
    keys = sorted(set(zip(ti.tolist(), tj.tolist())))

    def inbox_of(i, j):
        return (x >= i * t - b) & (x < (i + 1) * t + b) & (y >= j * t - b) & (y < (j + 1) * t + b)

    def unit(i, j, inbox):
        sub_idx = ci[inbox]
        # Clase de cada punto de la tesela (con su buffer), en el orden de sub_idx: _anchored_classes la
        # devuelve por índice (TopoIdx), sin copiar el array completo.
        cls = _anchored_classes(stage, arr, cell, np.arange(sub_idx.size), rows=sub_idx)
        core = (ti[inbox] == i) & (tj[inbox] == j)
        return sub_idx[core], cls[core]

    k = canonical_threads()
    if k == 1 or len(keys) == 1:
        new = {(i, j): unit(i, j, inbox_of(i, j)) for i, j in keys}
    else:
        new = _run_units_threaded(keys, inbox_of, unit, k)
    # Se escribe al final: cada tesela lee la clase de ENTRADA de sus vecinas (con inplace también).
    for key in keys:
        rows, cls = new[key]
        out["Classification"][rows] = cls
    return out


def _run_units_threaded(keys, inbox_of, unit, k: int) -> dict:
    """Teselas canónicas en hasta k hilos, lanzadas en el orden de 'keys'. Cada lanzamiento pasa la guardia:
    memoria disponible ahora − lo estimado para las teselas en vuelo ≥ lo de esta + margen; si no, espera a que
    termine una. Si falla alguna, no se lanzan más, se esperan las que están en vuelo y se relanza el error de la
    primera en el orden de 'keys' (la misma que en serie)."""
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    import numpy as np

    from . import batch
    new, errors, inflight = {}, {}, {}

    def collect(done):
        for f in done:
            key = inflight.pop(f)[0]
            try:
                new[key] = f.result()
            except BaseException as e:  # noqa: BLE001 - se relanza tras esperar a las demás
                errors[key] = e

    def busy() -> int:
        return sum(est for _, est in inflight.values())

    with ThreadPoolExecutor(max_workers=k) as ex:
        for i, j in keys:
            inbox = inbox_of(i, j)
            est = int(np.count_nonzero(inbox)) * batch.TILE_BYTES_PER_POINT_PEAK
            while inflight and not errors and (len(inflight) >= k or
                                               batch.free_ram_bytes() - busy() < est + batch.MEMORY_MARGIN_BYTES):
                collect(wait(inflight, return_when=FIRST_COMPLETED)[0])
            if errors:
                break
            inflight[ex.submit(unit, i, j, inbox)] = ((i, j), est)
            del inbox
        collect(wait(inflight)[0])
    if errors:
        raise errors[min(errors)]
    return new


def reader_metadata(path: Path) -> dict[str, Any]:
    """Metadatos del lector de un archivo (escala, formato, CRS) leyendo un solo punto."""
    r = {**reader_for(path), "count": 1}
    pipe = pdal.Pipeline(json.dumps([r]))
    pipe.execute()
    return pipe.metadata["metadata"]


def write_array(arr, out: Path, reader_meta: dict[str, Any] | None = None, like: Path | None = None) -> int:
    """Escribe un array con las dimensiones estándar LAS, conservando CRS y formato del original.
    Con 'like' (archivo LAS/LAZ de origen) escribe con lazrs en paralelo y la cabecera del origen;
    si no es posible, usa PDAL con los metadatos del lector."""
    if Path(out).exists():
        raise ToolError(f"La salida ya existe: {out}")
    if like is not None and Path(out).suffix.lower() in (".las", ".laz") \
            and Path(like).suffix.lower() in (".las", ".laz"):
        from . import lasio
        if lasio.available():
            try:
                return lasio.write_like(arr, Path(out), Path(like))
            except Exception:  # noqa: BLE001
                if Path(out).exists():
                    Path(out).unlink()
    if reader_meta is None:
        reader_meta = reader_metadata(Path(like)) if like is not None else {}
    meta = next((v for k, v in reader_meta.items() if k.startswith("readers.")), {})
    meta = meta[0] if isinstance(meta, list) else meta
    w = writer_for(out)
    w.pop("forward", None)
    w.pop("extra_dims", None)
    # Offsets del origen (no "auto"): con otro offset PDAL recuantiza y desplaza las coordenadas
    # medio paso de escala (-0,5 mm en X con escala 0,001), lo que saca de la rejilla anclada a los
    # puntos que están justo en un borde (p. ej. x = 299000,000).
    w.update({k: meta.get(k, "auto") for k in ("offset_x", "offset_y", "offset_z")})
    w.update({"scale_x": meta.get("scale_x", 0.001), "scale_y": meta.get("scale_y", 0.001),
              "scale_z": meta.get("scale_z", 0.001)})
    if "dataformat_id" in meta and w["type"] == "writers.las":
        w["dataformat_id"] = meta["dataformat_id"]
    wkt = meta.get("comp_spatialreference") or meta.get("spatialreference")
    if wkt:
        w["a_srs"] = wkt
    if Path(w["filename"]).exists():
        raise ToolError(f"La salida ya existe: {out}")
    pipe = pdal.Pipeline(json.dumps([w]), arrays=[arr])
    return int(pipe.execute())


def ensure_out_dir(path: Path) -> Path:
    return output_dir(path)
