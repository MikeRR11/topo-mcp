"""Servidor MCP para procesamiento topográfico de nubes de puntos con PDAL.

Ejecutar:  python -m topo_mcp.server
"""

from __future__ import annotations

from . import env

env.configure()

import contextvars  # noqa: E402
import functools  # noqa: E402
import inspect  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
import os  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any, Literal  # noqa: E402

import rasterio  # noqa: E402
from mcp.server.mcpserver import Image, MCPServer  # noqa: E402

from . import __version__  # noqa: E402
from . import pdal_engine as eng  # noqa: E402
import numpy as np  # noqa: E402

from . import batch, features, ground, noise, profiles, progress, quality, render, terrain, vertical, viewers  # noqa: E402
from . import tiling as _tiling  # noqa: E402
from .workspace import (RASTER_EXTS, ToolError, new_output, output_dir,  # noqa: E402
                        read_jobs, resolve_input, log_job, sibling_output)

INSTRUCTIONS = """\
Herramientas de topografía sobre nubes de puntos (PDAL + GDAL).

Flujo recomendado:
1. inspect_cloud: revisa SIEMPRE el CRS, la extensión, la densidad y las clases antes de procesar.
2. Si falta el CRS o está en geográficas, pregunta al usuario cuál es (no lo supongas) y usa reproject.
3. clean_noise -> classify_ground -> (classify_above_ground) -> analyze_gaps -> create_surface (dtm)
   -> refine_dtm (si hay picos/rugosidad) -> make_contours / extract_profile / compute_volume.
4. Usa view para verificar visualmente cada resultado importante antes de darlo por bueno.
5. process_terrain encadena el flujo básico en una sola llamada.

Calidad del MDT:
- analyze_gaps antes del MDT: explica al usuario qué % del área tiene suelo medido, dónde se
  interpolará y por qué. Si hay vacíos grandes, pregunta si se enmascaran o se interpolan.
- create_surface aplica control de huecos por defecto y entrega *_confianza.tif y *_huecos.gpkg.
- refine_dtm: usa despike para picos/pozos; el suavizado siempre con max_change acorde a la
  tolerancia vertical del levantamiento (pregúntala si no la conoces).
- Las zonas señaladas en *_huecos.gpkg son las que conviene revisar a mano en CloudCompare.

Reglas:
- Los archivos originales nunca se modifican; todo se escribe en <carpeta>/topo_out con registro en jobs.jsonl.
- Las unidades de resolución, intervalos y distancias son las del CRS (normalmente metros).
- Si una petición no se puede resolver con las herramientas, dilo en lugar de improvisar.
- run_pipeline es para casos fuera del catálogo; usa list_pdal_stages para ver las etapas disponibles.
"""

mcp = MCPServer("topo-mcp", instructions=INSTRUCTIONS, version=__version__)

_INPUT_PARAMS = ("path", "paths", "raster", "dtm", "surface", "surface_new", "surface_old", "base_surface")


def tool(*, dashboard: bool = True, **mcp_kwargs: Any):
    """Registra una herramienta MCP y la sigue como trabajo en el panel (topo_mcp.progress).
    dashboard=False para consultas rápidas que no deben abrir el panel. Las herramientas que
    llaman a otras (process_terrain) generan trabajos hijos automáticamente."""
    def deco(fn):
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any):
            try:
                bound = sig.bind(*args, **kwargs)
                bound.apply_defaults()
                params = dict(bound.arguments)
            except TypeError:
                params = dict(kwargs)
            inputs: list[str] = []
            for k in _INPUT_PARAMS:
                v = params.get(k)
                if isinstance(v, str):
                    inputs.append(v)
                elif isinstance(v, list):
                    inputs += [x for x in v if isinstance(x, str)]
            with progress.job(fn.__name__, params=params, inputs=inputs, dashboard=dashboard) as j:
                out = fn(*args, **kwargs)
                if isinstance(out, dict):
                    j.result({k: v for k, v in out.items() if k != "summary"})
                return out

        mcp.tool(**mcp_kwargs)(wrapper)
        return wrapper
    return deco


# --------------------------------------------------------------------------- utilidades

def _execute(tool: str, params: dict, inputs: list[Path], stages: list[dict],
             out: Path, started: float, log: bool = True) -> dict[str, Any]:
    """Ejecuta el pipeline y registra el trabajo. log=False si la herramienta añade pasos
    posteriores y registra ella misma la entrada completa al final."""
    j = progress.current()
    j.pipeline(stages)
    j.step("Ejecutando pipeline PDAL", 0.1, until=0.85)
    res = eng.run(stages, allowed_out=output_dir(inputs[0]))
    j.step("Resumiendo el producto", 0.85)
    summary = eng.summarize_output(out) if out.suffix.lower() not in RASTER_EXTS else terrain.raster_stats(out)
    result = {"output": str(out), "points_processed": res["points"], "summary": summary}
    if res["warnings"]:
        result["warnings"] = res["warnings"]
        for w in res["warnings"]:
            j.warning(w)
    j.output(out)
    if log:
        log_job(tool, params, inputs, [out], pipeline=stages, result=result, started=started)
    return result


def _reader(path: Path, override_crs: str | None = None) -> dict:
    r = eng.reader_for(path)
    if override_crs:
        r["override_srs"] = override_crs
    return r


def _guard_memory(p: Path, allow_large: bool) -> dict[str, Any]:
    """Comprueba con la cabecera (sin leer los puntos) que la nube cabe en la RAM disponible."""
    qi = eng.quickinfo(p)
    b = qi.get("bounds") or {}
    area = (b.get("maxx", 0) - b.get("minx", 0)) * (b.get("maxy", 0) - b.get("miny", 0)) if b else None
    return batch.check_memory(int(qi.get("num_points") or 0), area, p.name, allow_large)


def _out_cloud(src: Path, suffix: str, fmt: str = "laz") -> Path:
    ext = ".copc.laz" if fmt == "copc" else "." + fmt
    return new_output(src, suffix, ext)


def _check_positive(**values: float) -> None:
    for k, v in values.items():
        if v is None or v <= 0:
            raise ToolError(f"'{k}' debe ser mayor que 0 (recibido {v}).")


# --------------------------------------------------------------------------- inspección

@tool(dashboard=False)
def inspect_cloud(path: str, full_stats: bool = False) -> dict[str, Any]:
    """Metadatos de una nube de puntos: número de puntos, extensión, CRS, densidad,
    dimensiones disponibles y (con full_stats=True, lee todo el archivo) conteo por clase ASPRS.
    heights: tipo de altura (elipsoidal, normal_COLGVD2023, geoide_global, otra_gravedad o
    no_declarado) con su evidencia y un aviso. Con DJI Terra y sin vertical declarada añade
    tipo_probable=elipsoidal (Geoid=Default ⇒ elipsoidal, heurístico); si la cabecera declara la
    vertical, manda la cabecera. Con normal_COLGVD2023, heights.modelo_alturas da los metadatos de
    QGeoidCOL2023 (Res. IGAC 0515/2026; CC BY 4.0; sigma_zeta = null: no publicada). Solo informa: nunca
    asigna ni convierte el tipo de altura; si falta, pregúntalo al usuario."""
    p = resolve_input(path)
    qi = eng.quickinfo(p)
    b = qi.get("bounds", {})
    n = qi.get("num_points", 0)
    area = (b.get("maxx", 0) - b.get("minx", 0)) * (b.get("maxy", 0) - b.get("miny", 0)) if b else 0
    crs = eng.srs_of_cloud(p)
    info: dict[str, Any] = {
        "file": str(p),
        "size_mb": round(p.stat().st_size / 1e6, 2),
        "points": n,
        "bounds": {k: round(v, 3) for k, v in b.items()} if b else None,
        "bbox_area": round(area, 2),
        "approx_density_pts_per_unit2": round(n / area, 2) if area else None,
        "approx_spacing": round((area / n) ** 0.5, 3) if area and n else None,
        "dimensions": [d.strip() for d in qi.get("dimensions", "").split(",")] if isinstance(qi.get("dimensions"), str) else qi.get("dimensions"),
        "crs": eng.describe_crs(crs),
    }
    info["heights"] = vertical.describe_heights(crs, b or None, eng.header_software(p))
    if not info["crs"]["defined"]:
        info["crs_warning"] = "Sin CRS: pregunta al usuario el sistema de coordenadas antes de medir."
    elif not info["crs"]["projected"]:
        info["crs_warning"] = "CRS geográfico: reproyecta a un sistema proyectado antes de medir."
    if full_stats:
        info["classes"] = eng.class_counts(p)
    return info


@tool(dashboard=False)
def inspect_raster(path: str) -> dict[str, Any]:
    """Estadísticas de un ráster (MDT/MDS): tamaño, resolución, CRS, rango de cotas y celdas sin dato."""
    return terrain.raster_stats(resolve_input(path))


# --------------------------------------------------------------------------- preparación

@tool()
def reproject(path: str, target_crs: str | None = None, assign_crs: str | None = None,
              output_format: Literal["laz", "las", "copc"] = "laz") -> dict[str, Any]:
    """Asigna y/o transforma el sistema de coordenadas.
    - assign_crs: declara el CRS real de un archivo que no lo tiene o lo tiene mal (no mueve los puntos).
    - target_crs: transforma las coordenadas a otro CRS. Ejemplos: 'EPSG:9377' (MAGNA-SIRGAS Origen
      Nacional), 'EPSG:32618' (WGS84 UTM 18N).
    Alturas: 'EPSG:9377+11513' = Origen Nacional + alturas normales COLGVD2023 (cuasigeoide oficial
    QGeoidCOL2023, Res. IGAC 0515/2026); requiere la rejilla co_igac_QGeoidCOL2023.tif (ver docs/instalacion.md). Usa un
    compuesto solo si conoces el tipo de altura real de la nube. Si cambia el tipo de altura
    (elipsoidal <-> normal/ortométrica) y falta la rejilla, falla en vez de dejar Z igual; si la nube
    no declara su tipo de altura (CRS 2D), declara primero assign_crs con un CRS 3D (p. ej.
    EPSG:4979/20045 para alturas elipsoidales) o compuesto. Con cambio de tipo de altura, antes de
    escribir exige que la caja de la nube (en geográficas) quede dentro del área de uso de la operación
    de PROJ: fuera de ella PROJ deja Z sin cambiar y sin error (con QGeoidCOL2023, «Colombia - mainland
    onshore», lon −79,1 a −66,87 y lat −4,23 a 12,52: San Andrés queda fuera). Tras transformar comprueba que Z cambió.
    Si el origen o el destino está en COLGVD2023, vertical.modelo_alturas da los metadatos del modelo
    (norma, licencia CC BY 4.0 y atribución, consistencia con GNSS/nivelación, sigma_zeta = null: no publicada).
    Plazo de la Res. IGAC 0515/2026: un año contado desde su publicación; vencido, la información oficial de
    alturas físicas usa solo QGeoidCOL2023 (mientras tanto, GEOCOL 2004 sigue siendo válido)."""
    params = dict(locals())
    if not target_crs and not assign_crs:
        raise ToolError("Indica target_crs, assign_crs o ambos.")
    started = time.time()
    p = resolve_input(path)
    vinfo = None
    colgvd = False
    if target_crs:
        src_crs = assign_crs or eng.srs_of_cloud(p)
        vinfo = vertical.check_transform(src_crs, target_crs, eng.quickinfo(p).get("bounds"))   # H62: área de uso
        colgvd = vertical.in_colgvd2023(src_crs) or vertical.in_colgvd2023(target_crs)   # H62: en las dos direcciones
    stages: list[dict] = [_reader(p, assign_crs)]
    if target_crs:
        stages.append({"type": "filters.reprojection", "out_srs": target_crs})
    tag = (target_crs or assign_crs).replace(":", "").replace("+", "_")
    out = _out_cloud(p, f"crs_{tag}", output_format)
    extra = None
    if target_crs:
        # La escala/offset del original no sirven tras cambiar de sistema.
        from pyproj import CRS
        tgt = CRS.from_user_input(target_crs)
        horiz = tgt.sub_crs_list[0] if tgt.is_compound else tgt
        xy_scale = 0.001 if horiz.is_projected else 1e-7
        extra = {"scale_x": xy_scale, "scale_y": xy_scale, "scale_z": 0.001,
                 "offset_x": "auto", "offset_y": "auto", "offset_z": "auto"}
    stages.append(eng.writer_for(out, extra))
    if not (vinfo and vinfo["vertical_change"]):
        if not colgvd:
            return _execute("reproject", params, [p], stages, out, started)
        result = _execute("reproject", params, [p], stages, out, started, log=False)
        result["vertical"] = {**vinfo, "modelo_alturas": vertical.modelo_alturas()}   # H62: solo metadatos
        log_job("reproject", params, [p], [out], pipeline=stages, result=result, started=started)
        return result
    result = _execute("reproject", params, [p], stages, out, started, log=False)
    # Comprobación posterior: con cambio de tipo de altura, Z tiene que haber cambiado (H17).
    import numpy as np
    n = 1000
    z_in, z_out = (eng.run([{**_reader(f), "count": n}], keep_arrays=True)["pipeline"].arrays[0]["Z"]
                   for f in (p, out))
    dz = z_out[:n] - z_in[:n]
    vinfo["dz_m"] = {"mean": round(float(dz.mean()), 4), "min": round(float(dz.min()), 4),
                     "max": round(float(dz.max()), 4), "points_checked": int(dz.size)}
    if np.all(np.abs(dz) < 1e-4):
        out.unlink(missing_ok=True)
        raise ToolError(f"La transformación vertical {vinfo['source_heights']} -> {vinfo['target_heights']} "
                        "dejó Z sin cambiar (PROJ usó una operación aproximada). Se borró la salida.")
    from pyproj import CRS as _CRS
    tv = next((c for c in _CRS.from_user_input(target_crs).sub_crs_list if c.is_vertical), None) \
        if _CRS.from_user_input(target_crs).is_compound else None
    if tv is not None and tv.to_epsg() in vertical.COLGVD2023_CODES:
        vinfo["aviso"] = vertical.H34_WARNING   # H34: alturas obtenidas con QGeoidCOL2023
        result.setdefault("warnings", []).append(vertical.H34_WARNING)
        exp = vertical.h34_expected(float(np.mean(z_out[:n])))   # indicativo: NUNCA se aplica a los datos
        if exp:
            exp["altura_media_m_origen"] = f"media de {int(dz.size)} puntos de la salida"
            vinfo["diferencia_esperada_frente_a_nivelacion_IGAC"] = exp
    if colgvd:
        vinfo["modelo_alturas"] = vertical.modelo_alturas()   # H62: solo metadatos; no entra en ningún cálculo
    result["vertical"] = vinfo
    log_job("reproject", params, [p], [out], pipeline=stages, result=result, started=started)
    return result


@tool()
def clean_noise(path: str, method: Literal["statistical", "radius"] = "statistical",
                mean_k: int = 8, multiplier: float = 2.5, radius: float = 1.0, min_k: int = 2,
                low_points: bool = True, remove: bool = False,
                output_format: Literal["laz", "las"] = "laz",
                allow_large: bool = False) -> dict[str, Any]:
    """Detecta ruido y lo marca: clase 18 (ruido alto) y 7 (ruido bajo).
    - statistical: distancia media a mean_k vecinos > media + multiplier·σ (mismo criterio que
      PDAL, calculado en paralelo con todos los núcleos). Los atípicos por encima de sus vecinos
      van a 18 (aves, nubes, reflejos) y los de abajo a 7 (multitrayectoria).
    - radius: menos de min_k vecinos dentro de 'radius' (PDAL, todo a 7).
    - low_points: además aplica ELM para puntos aislados por debajo del terreno (7).
    - remove=True elimina el ruido en vez de solo marcarlo."""
    params = dict(locals())
    started = time.time()
    p = resolve_input(path)
    _guard_memory(p, allow_large)
    if method == "statistical":
        j = progress.current()
        j.step("Leyendo la nube", 0.02)
        arr = eng.read_cloud(p)
        arr, info, stages = _noise_statistical(arr, mean_k, multiplier, low_points, remove,
                                               max_width_m=_gross_low_width(eng.canonical_tile_m(eng.header_density(p))))
        info.pop("_gross_low_xy", None)
        out = _out_cloud(p, "limpia" if remove else "ruido", output_format)
        j.step("Escribiendo la nube", 0.75)
        n = eng.write_array(arr, out, like=p)
        j.output(out)
        u, c = np.unique(arr["Classification"], return_counts=True)
        result = {"output": str(out), "points_processed": n, "summary": eng.summarize_output(out),
                  "statistical": info,
                  "classes": {f"{int(k)} {eng.ASPRS_CLASSES.get(int(k), 'Usuario')}": int(v) for k, v in zip(u, c)}}
        log_job("clean_noise", params, [p], [out], pipeline=[{"type": "topo_mcp.noise.statistical", **info}] + stages,
                result={k: v for k, v in result.items() if k != "summary"}, started=started)
        return result
    stages: list[dict] = [_reader(p)]
    if method == "statistical":
        stages.append({"type": "filters.outlier", "method": "statistical",
                       "mean_k": int(mean_k), "multiplier": float(multiplier)})
    else:
        _check_positive(radius=radius)
        stages.append({"type": "filters.outlier", "method": "radius",
                       "radius": float(radius), "min_k": int(min_k)})
    if low_points:
        stages.append({"type": "filters.elm"})
    if remove:
        stages.append({"type": "filters.expression", "expression": "Classification != 7"})
    out = _out_cloud(p, "limpia" if remove else "ruido", output_format)
    stages.append(eng.writer_for(out))
    result = _execute("clean_noise", params, [p], stages, out, started)
    if not remove:
        result["classes"] = eng.class_counts(out)
    return result


def _gross_low_width(tile_m: float | None) -> float:
    """H42-c: ancho máximo decidible de un componente = buffer mínimo de la red canónica − anillo. Es el mismo con y
    sin teselado (el buffer de F3d nunca es menor), así que la decisión no depende del teselado (H38)."""
    return noise.max_width_for(eng.canonical_buffer(0.0, tile_m))


def _noise_statistical(arr, mean_k: int, multiplier: float, low_points: bool, remove: bool,
                       threshold: float | None = None, origin: tuple[float, float] | None = None, mean_d=None,
                       max_width_m: float | None = None):
    """Ruido estadístico (+ ELM + H42) sobre un array en memoria: (array, info, etapas PDAL). max_width_m: ancho
    máximo de un componente de H42 decidible (_gross_low_width)."""
    j = progress.current()
    j.step("Ruido estadístico (paralelo)", 0.25)
    info = noise.statistical(arr, int(mean_k), float(multiplier), threshold=threshold, origin=origin, mean_d=mean_d)
    stages = [{"type": "filters.elm", "cell": 10.0}] if low_points else []
    if low_points:
        j.step("Puntos bajos (ELM)", 0.55)
        arr = eng.run_anchored(stages[0], arr, 10.0, inplace=True)   # H33: rejilla de ELM anclada (H37: in situ)
        # H42: ruido bajo grosero (decenas de metros) que la estadística y ELM no ven si está agrupado
        j.step("Ruido bajo grosero (H42)", 0.65)
        gl = noise.gross_low(arr, max_width_m=max_width_m)
        info["_gross_low_xy"] = gl.pop("_xy", None)    # W3: posiciones de lo marcado (quien llama lo retira)
        info["gross_low"] = gl
        stages.append({"type": "topo_mcp.noise.gross_low", **noise.GROSS_LOW, "max_width_m": gl["max_width_m"]})
    if remove:
        stages.append({"type": "filters.expression", "expression": "Classification != 7 && Classification != 18"})
        arr = eng.run_on_array(stages[-1:], arr)
    return arr, info, stages


@tool()
def thin(path: str, cell: float, method: Literal["voxel_nearest", "voxel_centroid", "poisson"] = "voxel_nearest",
         output_format: Literal["laz", "las", "copc"] = "laz") -> dict[str, Any]:
    """Submuestrea la nube.
    - voxel_nearest: conserva el punto real más cercano al centro de cada vóxel de tamaño 'cell' (recomendado).
    - voxel_centroid: idem al centroide.
    - poisson: distancia mínima 'cell' entre puntos."""
    params = dict(locals())
    _check_positive(cell=cell)
    started = time.time()
    p = resolve_input(path)
    stage = {"voxel_nearest": {"type": "filters.voxelcenternearestneighbor", "cell": cell},
             "voxel_centroid": {"type": "filters.voxelcentroidnearestneighbor", "cell": cell},
             "poisson": {"type": "filters.sample", "radius": cell}}[method]
    out = _out_cloud(p, f"thin_{cell:g}", output_format)
    stages = [_reader(p), stage, eng.writer_for(out)]
    return _execute("thin", params, [p], stages, out, started)


@tool()
def clip(path: str, bounds: list[float] | None = None, polygon_wkt: str | None = None,
         z_min: float | None = None, z_max: float | None = None, outside: bool = False,
         output_format: Literal["laz", "las", "copc"] = "laz") -> dict[str, Any]:
    """Recorta la nube por rectángulo [minx, miny, maxx, maxy] o por polígono WKT (en el CRS de la nube),
    y opcionalmente por rango de cotas. outside=True conserva lo de fuera del polígono."""
    params = dict(locals())
    if not bounds and not polygon_wkt and z_min is None and z_max is None:
        raise ToolError("Indica bounds, polygon_wkt o un rango de Z.")
    started = time.time()
    p = resolve_input(path)
    stages: list[dict] = [_reader(p)]
    if bounds:
        if len(bounds) != 4 or bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
            raise ToolError("bounds debe ser [minx, miny, maxx, maxy] con min < max.")
        stages.append({"type": "filters.crop", "outside": outside,
                       "bounds": f"([{bounds[0]},{bounds[2]}],[{bounds[1]},{bounds[3]}])"})
    if polygon_wkt:
        stages.append({"type": "filters.crop", "polygon": polygon_wkt, "outside": outside})
    if z_min is not None or z_max is not None:
        lo = "" if z_min is None else z_min
        hi = "" if z_max is None else z_max
        stages.append({"type": "filters.range", "limits": f"Z[{lo}:{hi}]"})
    out = _out_cloud(p, "recorte", output_format)
    stages.append(eng.writer_for(out))
    return _execute("clip", params, [p], stages, out, started)


@tool()
def merge_clouds(paths: list[str], output_name: str = "union",
                 output_format: Literal["laz", "las", "copc"] = "laz") -> dict[str, Any]:
    """Une varias nubes en un solo archivo. Todas deben estar en el mismo CRS."""
    params = dict(locals())
    if len(paths) < 2:
        raise ToolError("Se necesitan al menos dos archivos.")
    started = time.time()
    ps = [resolve_input(x) for x in paths]
    crss = {eng.describe_crs(eng.srs_of_cloud(x)).get("name") for x in ps}
    if len(crss) > 1:
        raise ToolError(f"Las nubes tienen CRS distintos: {crss}. Reproyecta antes de unir.")
    ext = ".copc.laz" if output_format == "copc" else "." + output_format
    out = new_output(ps[0], "", ext, name=output_name)
    stages = [eng.reader_for(x) for x in ps] + [{"type": "filters.merge"}, eng.writer_for(out)]
    return _execute("merge_clouds", params, ps, stages, out, started)


@tool()
def convert_format(path: str, output_format: Literal["laz", "las", "copc", "csv", "ply"]) -> dict[str, Any]:
    """Convierte entre formatos. COPC (LAZ optimizado en la nube) es ideal para QGIS y visores web."""
    params = dict(locals())
    started = time.time()
    p = resolve_input(path)
    out = _out_cloud(p, "conv", output_format)
    stages = [_reader(p), eng.writer_for(out)]
    return _execute("convert_format", params, [p], stages, out, started)


# --------------------------------------------------------------------------- clasificación

# H55: dentro de process_terrain, W7 se calcula con el MDT final y classify_ground no lo repite
_W7_IN_FLOW: contextvars.ContextVar[bool] = contextvars.ContextVar("w7_in_flow", default=False)


def _w7_tin(gpts, T, w: int, h: int, resolution: float, tmp: Path):
    """TIN de unos puntos (ya con tin_points) en la malla (T, w, h) del MDT, con la misma cadena que el MDT propio
    (delaunay + faceraster en la rejilla anclada). Sin dato: -9999. Archivo temporal en tmp, que se borra."""
    import pdal
    if len(gpts) < 3:
        return np.full((h, w), -9999.0, np.float32)
    tif = tmp / f"_w7_{time.time_ns()}.tif"
    face = {"type": "filters.faceraster", "resolution": resolution, "origin_x": T.c, "origin_y": T.f + h * T.e,
            "width": w, "height": h}
    try:
        pdal.Pipeline(json.dumps([{"type": "filters.delaunay"}, face,
                                  {"type": "writers.raster", "filename": str(tif), "data_type": "float32",
                                   "nodata": -9999}]), arrays=[gpts]).execute()
        with rasterio.open(tif) as ds:
            return ds.read(1)
    finally:
        tif.unlink(missing_ok=True)


def _w7_inactive(reason: str) -> dict:
    return {"active": False, "reason": reason}


def _w7_reason(use_existing: bool, ground_pct: float) -> str | None:
    """Por qué no hay W7 (None si debe calcularse): solo se compara al RECLASIFICAR una entrada con suelo."""
    if use_existing:
        return "se usa el suelo de la entrada (no se reclasifica): no hay dos suelos que comparar"
    if ground_pct < 5:
        return f"la entrada trae {ground_pct:.1f} % de clase 2 (< 5 %): no hay suelo de la entrada con que comparar"
    return None


def _w7_check(z_own, z_in, T, nodata: float, crs_wkt, gpkg: Path) -> tuple[dict, str | None]:
    """W7 (H55): zonas de discrepancia con el suelo de la entrada, capa en gpkg y aviso. Solo salida."""
    labels, zones, st = quality.input_ground_zones(z_own, z_in, nodata, T)
    area = float(sum(z_["area_m2"] for z_ in zones))
    info = {"active": True, "threshold_m": quality.W7_THRESHOLD_M, "min_area_m2": quality.W7_MIN_AREA_M2, **st,
            "zones": len(zones), "area_m2": round(area, 1),
            "area_pct": round(100 * area / st["compared_area_m2"], 3) if st["compared_area_m2"] else 0.0,
            "dz_max_abs_m": max((z_["dz_max_abs_m"] for z_ in zones), default=None),
            "higher_zones": sum(z_["signo"] == "propio_mas_alto" for z_ in zones)}
    if not zones:
        return info, None
    quality.write_input_ground_layer(gpkg, labels, zones, T, crs_wkt)
    info["layer"] = f"{gpkg.name}:discrepancia_suelo_entrada"
    warn = (f"W7 (H55): {len(zones)} zonas ({area:,.0f} m², {info['area_pct']} % del área comparada) donde el suelo "
            f"propio difiere más de {quality.W7_THRESHOLD_M:g} m del suelo que traía la entrada (|D| máx. "
            f"{info['dz_max_abs_m']} m; {info['higher_zones']} con el propio más alto). Revísalas: capa "
            f"discrepancia_suelo_entrada de {gpkg.name}. Dice dónde se contradicen, no cuál tiene razón "
            "(sin puntos de chequeo no es exactitud).").replace(",", " ")
    return info, warn


@tool()
def classify_ground(path: str,
                    profile: Literal["auto", "llano", "ondulado", "montana", "alta_montana", "selva_densa",
                                     "urbano", "fotogrametria", "manual"] = "auto",
                    method: Literal["smrf", "csf", "pmf"] | None = None,
                    cell: float | None = None, slope: float | None = None, window: float | None = None,
                    threshold: float | None = None, scalar: float | None = None,
                    csf_resolution: float | None = None, csf_rigidness: int | None = None,
                    reset_classes: bool = True, last_returns_only: bool = True,
                    refine_ground: bool = True, refine_cell: float | None = None,
                    refine_threshold: float | None = None, pit_threshold: float | None = None,
                    refine_algorithm: Literal["envelope", "axelsson"] | None = None,
                    neighbors: list[str] | Literal["auto", "none"] = "none", buffer_m: float = 50.0,
                    allow_unknown_crs: bool = False,
                    output_format: Literal["laz", "las"] = "laz",
                    allow_large: bool = False,
                    canonical_tile_m: float | Literal["auto"] = "auto") -> dict[str, Any]:
    """Clasifica puntos de suelo (clase 2). Ignora los puntos marcados como ruido (7 y 18).
    - profile: 'auto' (por defecto) mide la nube (pendiente, dosel, retornos) y elige el perfil de
      terreno y sus parámetros; también se puede fijar un perfil o 'manual' (valores base).
      Cualquier parámetro indicado explícitamente manda sobre el perfil; los demás (None) salen de él.
      Usa suggest_profile para ver el análisis antes de procesar.
    - neighbors / buffer_m (EXPERIMENTAL, desactivado por defecto): con 'auto' se buscan en la
      misma carpeta teselas vecinas que toquen la tesela ampliada buffer_m metros; sus puntos se
      usan como contexto para clasificar el borde y luego se descartan. También admite una lista
      explícita de archivos. En cuadrantes recortados de PNOA, con 50 m de buffer el borde iguala
      al procesamiento completo (0,8 % de discrepancia); falta probarlo con teselas reales
      adyacentes.
    - refine_ground (por defecto): tras el filtro, compara cada punto de suelo con la envolvente
      inferior (mínimos por celda de refine_cell m). Los que quedan más de refine_threshold m por
      encima (matorral, hierba densa) pasan a clase 1; los pozos más de pit_threshold m por debajo
      del entorno pasan a ruido (7). En PNOA 4515 (montaña con bosque) quita vegetación baja (tipo
      II de 8,7 % a 2,3 %) pero rechaza suelo en laderas (tipo I de 2,8 % a 9,5 %; el 70 % con
      pendiente > 150 %): revisa los escarpes (diagnostico_H1_4515.md). Usa refine_threshold mayor
      (0,25-0,3) si el suelo real es muy rugoso (pedregales, cultivos en surco).
      En llano con taludes (perfil llano, refine_threshold 0,10), refine_threshold=0,15 recupera
      la mitad del suelo perdido en los taludes (tipo I con pendiente 15-100 %: -7 a -9 pp en PNOA
      Huesca/Zaragoza) a cambio de más vegetación aceptada y peores celdas interpoladas (> 1 m:
      1,46 -> 1,67 %). No es el valor por defecto (bench/results/20261019_llano_barrido.json).
    - refine_algorithm (EXPERIMENTAL, no recomendado para entregables): None/'envelope' = el
      refinamiento descrito arriba (por defecto). 'axelsson' = grupos de puntos bajos, prueba de
      pozos con plano local (respeta vaguadas), densificación progresiva del TIN y salvaguarda de
      pendiente. En PNOA (montaña con bosque) baja el p95 del MDT (0,32 -> 0,27 m y 0,37 -> 0,26 m)
      pero triplica el suelo falso a más de 1 m sobre el terreno (vegetación), y es ~7 veces más
      lento. Ver ground.py y bench/README.md.
    - last_returns_only (por defecto): solo el último retorno de cada pulso puede ser suelo.
      Es una salvaguarda: en datos PNOA no cambió el resultado (los filtros ya elegían últimos
      retornos), y no resuelve el matorral denso, que suele dar retornos únicos. No afecta a nubes
      de un solo retorno (fotogrametría).
    - smrf (recomendado general): cell, slope (pendiente, m/m), window (m), threshold (m), scalar.
      Terreno montañoso: slope 0.3-0.5; urbano con edificios grandes: window 30-40 (window es un radio: cubre
      edificios aislados, en terreno llano, de hasta ~2 × window de ancho).
    - csf (Cloth Simulation): csf_resolution (m), csf_rigidness 1=montaña, 2=ondulado, 3=llano; threshold.
    - pmf: usa los mismos argumentos que SMRF: cell (cell_size), slope, window (max_window_size)
      y threshold (max_distance). Con los valores por defecto de esta herramienta (0.15, 18, 0.5)
      PMF es mucho más estricto que con los propios de PDAL (slope 1.0, max_window_size 33,
      max_distance 2.5): ajústalos explícitamente y compara con SMRF.
    Reproducibilidad (H33): las rejillas de SMRF, PMF, ELM y del refinado se anclan a una red fija
    (floor(min/celda)·celda), así que el resultado no depende de dónde empiece el recorte de la nube
    salvo un residuo propio de SMRF de PDAL (desempates internos según el tamaño de la imagen; ver
    bench/README.md). CSF no se ancla (invierte la nube y simula una tela): no es invariante al recorte.
    - canonical_tile_m (H37): lado de la red canónica de SMRF/PMF. 'auto' lo elige con la densidad de
      cabecera (500 m hasta 100 pts/m², 250 hasta 300, 125 hasta 750 y 62,5 m por encima). Recortes o
      teselas de un mismo proyecto cerca de un umbral pueden caer en redes distintas y clasificar distinto:
      para entregas por partes, fíjalo (500, 250, 125 o 62.5) en todas. La red usada se informa siempre.
    Aviso W7 (H55): si la entrada trae >= 5 % de clase 2, se compara el MDT
    de nuestro suelo con el del suelo de la ENTRADA (TIN, malla de 1 m): las zonas con |diferencia| > 1 m y
    >= 100 m² salen en <salida>_discrepancia_suelo.gpkg y en input_ground_check. Dice dónde se contradicen,
    no cuál tiene razón. No actúa con neighbors. Solo salida: las clases no cambian."""
    params = dict(locals())
    started = time.time()
    p = resolve_input(path)
    eng.check_canonical_tile(canonical_tile_m)
    _guard_memory(p, allow_large)
    eng.require_metric_crs(p, allow_unknown_crs)
    j = progress.current()
    j.step("Analizando el terreno" if profile == "auto" else "Preparando parámetros", 0.01)
    gp, profile_info = profiles.resolve(profile, p, {
        "method": method, "cell": cell, "slope": slope, "window": window, "threshold": threshold, "scalar": scalar,
        "csf_resolution": csf_resolution, "csf_rigidness": csf_rigidness, "refine_cell": refine_cell,
        "refine_threshold": refine_threshold, "pit_threshold": pit_threshold})
    method, cell, slope, window, threshold, scalar = (gp["method"], gp["cell"], gp["slope"], gp["window"],
                                                      gp["threshold"], gp["scalar"])
    csf_resolution, csf_rigidness = gp["csf_resolution"], gp["csf_rigidness"]
    refine_cell, refine_threshold, pit_threshold = gp["refine_cell"], gp["refine_threshold"], gp["pit_threshold"]
    params["resolved"] = gp
    if profile_info:
        params["profile_detected"] = profile_info["profile"]
    not_noise = "Classification != 7 && Classification != 18"
    nb_files, main_b = _find_neighbors(p, neighbors, buffer_m)
    if nb_files:
        stages = [{**_reader(p), "tag": "principal"}]
        tags = ["principal"]
        bx = (f"([{main_b['minx'] - buffer_m},{main_b['maxx'] + buffer_m}],"
              f"[{main_b['miny'] - buffer_m},{main_b['maxy'] + buffer_m}])")
        for i, nb in enumerate(nb_files):
            t = f"vecina{i}"
            stages += [{**eng.reader_for(nb), "tag": f"{t}_r"},
                       {"type": "filters.crop", "bounds": bx, "inputs": [f"{t}_r"], "tag": f"{t}_c"},
                       {"type": "filters.ferry", "dimensions": "=>TopoBuffer", "inputs": [f"{t}_c"], "tag": f"{t}_f"},
                       {"type": "filters.assign", "value": "TopoBuffer = 1", "inputs": [f"{t}_f"], "tag": t}]
            tags.append(t)
        stages.append({"type": "filters.merge", "inputs": tags})
    else:
        stages = [_reader(p)]
    if reset_classes:
        stages.append({"type": "filters.assign", "value": f"Classification = 1 WHERE {not_noise}"})
    candidates = not_noise
    if last_returns_only:
        # NumberOfReturns <= 1 cubre retornos únicos y nubes sin información de retornos (0).
        candidates += " && (NumberOfReturns <= 1 || ReturnNumber == NumberOfReturns)"
    not_noise = candidates
    if method == "smrf":
        _check_positive(cell=cell, window=window, threshold=threshold, slope=slope)
        stages.append({"type": "filters.smrf", "cell": cell, "slope": slope, "window": window,
                       "threshold": threshold, "scalar": scalar, "where": not_noise})
    elif method == "csf":
        _check_positive(csf_resolution=csf_resolution, threshold=threshold)
        stages.append({"type": "filters.csf", "resolution": csf_resolution, "rigidness": int(csf_rigidness),
                       "threshold": threshold, "where": not_noise})
    else:
        _check_positive(cell=cell, window=window, threshold=threshold, slope=slope)
        stages.append({"type": "filters.pmf", "cell_size": cell, "slope": slope,
                       "max_window_size": window, "max_distance": threshold, "where": not_noise})
    if refine_ground:
        _check_positive(refine_cell=refine_cell, refine_threshold=refine_threshold, pit_threshold=pit_threshold)
    j.pipeline(stages)
    j.step(f"Filtro de suelo {method.upper()}", 0.05, until=0.7)
    gstage = stages[-1]
    if nb_files:
        arr, meta = eng.read_arrays(stages[:-1])
    else:
        # Una sola pasada por PDAL (el filtro): lectura con lazrs en paralelo (o de memoria, F3b) y
        # reinicio de clases en numpy, idéntico a filters.assign «Classification = 1 WHERE no ruido».
        import numpy as np
        arr = eng.take_memory_array(p)   # sin copia si el flujo la cedió (H37)
        if arr is None:
            arr = eng.read_cloud(p)
        meta = eng.reader_metadata(p)
    w7_in = None
    if not _W7_IN_FLOW.get() and nb_files:
        w7_in = _w7_inactive("con vecinas (experimental) las clases de entrada se reinician al leer: no hay suelo de "
                             "la entrada con que comparar")
    elif not _W7_IN_FLOW.get() and len(arr):
        # W7 (H55) en classify_ground suelto: el suelo de la ENTRADA, antes de reiniciar las clases
        g_in = arr["Classification"] == 2
        w7_pct = 100 * float(g_in.mean())
        w7_in = ground.tin_points(arr[g_in]) if w7_pct >= 5 else _w7_inactive(_w7_reason(False, w7_pct))
    if not nb_files and reset_classes:
        c = arr["Classification"]
        arr["Classification"] = np.where((c != 7) & (c != 18), 1, c).astype(c.dtype)
    fallback = None
    if method == "csf":
        # H41(a): CSF sobre una copia mínima con los retornos saneados. Si aun así falla, SMRF con los
        # parámetros de «montana» (el SMRF más cercano) y aviso explícito: un fallo de CSF no tumba el flujo.
        try:
            arr = eng.run_sanitized(gstage, arr, inplace=True)
        except ToolError as e:
            fb = {k: profiles.PROFILES["montana"][k] for k in ("cell", "slope", "window", "threshold", "scalar")}
            fallback = {"de": "csf", "a": "smrf/montana", "motivo": str(e)}
            method = "smrf"
            cell, slope, window, threshold, scalar = (fb["cell"], fb["slope"], fb["window"], fb["threshold"],
                                                      fb["scalar"])
            gp.update(method="smrf", **fb, fallback=fallback)
            gstage = {"type": "filters.smrf", "cell": cell, "slope": slope, "window": window,
                      "threshold": threshold, "scalar": scalar, "where": not_noise}
            stages[-1] = gstage
            j.warning(f"CSF falló ({e}); el suelo se clasificó con SMRF y los parámetros de «montana» (H41).")
    out = _out_cloud(p, f"suelo_{method}", output_format)
    if method in ("smrf", "pmf"):
        # H33: rejilla de SMRF/PMF anclada a la red de su celda (centinelas; ver eng.run_anchored)
        c = arr["Classification"]
        cand = (c != 7) & (c != 18)
        if last_returns_only and {"NumberOfReturns", "ReturnNumber"} <= set(arr.dtype.names):
            cand &= (arr["NumberOfReturns"] <= 1) | (arr["ReturnNumber"] == arr["NumberOfReturns"])
        # (ii-b) teselas canónicas; H37: su lado sale de la densidad de cabecera de la nube de entrada (o lo fija
        # el flujo que llama, F3d), nunca de la RAM. 'arr' ya es propio (copia o cedido): se escribe in situ.
        canon = eng.canonical_choice(canonical_tile_m, path=p)
        canon_m = canon["tile_m"]
        gp["canonical_tile_m"] = canon_m
        if canon.get("warning"):
            j.warning(canon["warning"])
        arr = eng.run_canonical(gstage, arr, float(cell), float(window), cand, tile_m=canon_m, inplace=True)
    else:
        canon = {"tile_m": None, "source": f"no aplica ({method} no usa la red canónica)"}
    refine_info = None
    before = arr["Classification"].copy() if (refine_ground and nb_files) else None
    if refine_ground:
        j.step("Refinamiento contra la envolvente inferior", 0.7)
        refine_info = ground.refine(arr, refine_cell, refine_threshold, pit_threshold,
                                    algorithm=refine_algorithm or "envelope")
    buffer_info = None
    if nb_files:
        keep = arr["TopoBuffer"] == 0
        buffer_info = {"neighbors": [str(f) for f in nb_files], "buffer_m": buffer_m,
                       "buffer_points_used": int((~keep).sum())}
        if refine_info is not None:
            # Los conteos del refinado deben describir la tesela entregada, no el buffer (H2a).
            b, a = before[keep], arr["Classification"][keep]
            keys = ("ground_before", "ground_after", "removed_above_envelope", "removed_as_pits")
            refine_info["including_buffer"] = {k: refine_info[k] for k in keys}
            refine_info.update({"ground_before": int((b == 2).sum()), "ground_after": int((a == 2).sum()),
                                "removed_above_envelope": int(((b == 2) & (a == 1)).sum()),
                                "removed_as_pits": int(((b == 2) & (a == 7)).sum())})
        arr = arr[keep]
        meta = eng.reader_metadata(p)  # con varios lectores PDAL mezcla los metadatos
    if eng.memory_outputs_only():
        # Dentro de F3d (H37): la nube de la tesela se usa de memoria y no se escribe (antes se escribía y se
        # borraba enseguida: tiempo y un pico de memoria sin uso).
        n = len(arr)
        summary = {"points": n, "en_memoria": True}
    else:
        j.step("Escribiendo la nube", 0.85)
        n = eng.write_array(arr, out, meta, like=p)
        summary = None
    eng.keep_in_memory(out, arr)  # solo dentro de un flujo (process_terrain, F3b)
    j.output(out)
    result = {"output": str(out), "points_processed": n, "summary": summary or eng.summarize_output(out),
              "refine": refine_info, "buffer": buffer_info, "classes": eng.class_counts_array(arr["Classification"]),
              "parameters": gp, "canonical": canon}
    if canon.get("warning"):
        result["warnings"] = [canon["warning"]]
    if fallback:
        result["fallback"] = fallback
        result.setdefault("warnings", []).append(
            f"CSF falló ({fallback['motivo']}); el suelo se clasificó con SMRF y los parámetros de «montana» (H41).")
    if profile_info:
        result["profile"] = {k: profile_info[k] for k in ("profile", "description", "reasons")}
    if isinstance(w7_in, dict):
        result["input_ground_check"] = w7_in
    elif w7_in is not None:
        # Sin MDT en este paso: TIN del suelo propio y del de la entrada a 1 m, en la rejilla anclada (H11)
        T7, w7w, w7h = quality.grid_from_bounds(float(arr["X"].min()), float(arr["Y"].min()), float(arr["X"].max()),
                                                float(arr["Y"].max()), 1.0)
        z_own = _w7_tin(ground.tin_points(arr[arr["Classification"] == 2]), T7, w7w, w7h, 1.0, output_dir(p))
        z_in = _w7_tin(w7_in, T7, w7w, w7h, 1.0, output_dir(p))
        crs7 = eng.srs_of_cloud(p)
        info7, warn7 = _w7_check(z_own, z_in, T7, -9999.0, crs7.to_wkt() if crs7 else None,
                                 sibling_output(out, "discrepancia_suelo", ".gpkg"))
        info7["resolution_m"] = 1.0
        result["input_ground_check"] = info7
        if warn7:
            result.setdefault("warnings", []).append(warn7)
    log_job("classify_ground", params, [p], [out], pipeline=stages,
            result={k: v for k, v in result.items() if k != "summary"}, started=started)
    return result


def _find_neighbors(p: Path, neighbors: Any, buffer_m: float) -> tuple[list[Path], dict]:
    """Teselas vecinas (mismo CRS) cuya extensión toca la tesela ampliada buffer_m metros."""
    main_b = eng.quickinfo(p).get("bounds", {})
    if neighbors in (None, "none") or buffer_m <= 0 or not main_b:
        return [], main_b
    if neighbors == "auto":
        cands = [f for f in p.parent.iterdir()
                 if f.is_file() and f != p and (f.suffix.lower() in (".las", ".laz") or f.name.lower().endswith(".copc.laz"))]
    else:
        cands = [resolve_input(f) for f in neighbors]
    crs = eng.describe_crs(eng.srs_of_cloud(p)).get("name")
    found = []
    for f in cands:
        try:
            b = eng.quickinfo(f).get("bounds", {})
        except Exception:
            continue
        touches = (b and b["minx"] <= main_b["maxx"] + buffer_m and b["maxx"] >= main_b["minx"] - buffer_m
                   and b["miny"] <= main_b["maxy"] + buffer_m and b["maxy"] >= main_b["miny"] - buffer_m)
        overlaps_main = b and b["minx"] < main_b["maxx"] and b["maxx"] > main_b["minx"] \
            and b["miny"] < main_b["maxy"] and b["maxy"] > main_b["miny"]
        if touches and not overlaps_main and eng.describe_crs(eng.srs_of_cloud(f)).get("name") == crs:
            found.append(f)
    return found, main_b


@tool()
def classify_above_ground(path: str, low_veg_max: float = 0.5, medium_veg_max: float = 2.0,
                          detect_buildings: bool = True, building_min_height: float = 2.5,
                          building_min_area: float = 20.0, building_min_planar: float = 0.5,
                          output_format: Literal["laz", "las"] = "laz",
                          allow_large: bool = False) -> dict[str, Any]:
    """Clasifica lo que no es suelo según la altura sobre el terreno (requiere suelo clase 2):
    vegetación baja (3), media (4), alta (5) y, opcionalmente, edificaciones (6).
    Solo reclasifica los puntos sin clasificar (0, 1) o de pasadas anteriores (3-6); conserva el
    suelo, el ruido y cualquier otra clase (agua 9, puentes 17...).
    Los puntos más de 0,3 m por debajo del suelo quedan como no clasificados (1) y se informan en
    below_ground_points para revisarlos (posible ruido bajo o suelo mal clasificado).
    Edificaciones: se agrupan los puntos elevados en objetos y se marcan los que tienen al menos
    building_min_planar de puntos planos y horizontales y una huella >= building_min_area m².
    Es una clasificación geométrica orientativa: revisa el resultado con view(color_by='classification')."""
    params = dict(locals())
    import numpy as np

    started = time.time()
    p = resolve_input(path)
    _guard_memory(p, allow_large)
    counts = eng.class_counts(p)
    if not any(k.startswith("2 ") for k in counts):
        raise ToolError("La nube no tiene puntos de suelo (clase 2). Ejecuta classify_ground primero.")
    free = "(Classification <= 1 || (Classification >= 3 && Classification <= 6))"
    tall = f"{free} && HeightAboveGround > {building_min_height}"
    stages: list[dict] = [_reader(p), {"type": "filters.hag_nn"}]
    if detect_buildings:
        stages += [
            {"type": "filters.cluster", "tolerance": 1.0, "min_points": 30, "where": tall},
        ]
    arr, meta = eng.read_arrays(stages)

    cls = arr["Classification"]
    hag = arr["HeightAboveGround"]
    free_m = (cls <= 1) | ((cls >= 3) & (cls <= 6))
    below = free_m & (hag < -0.3)
    cls[below] = 1
    above = free_m & ~below
    cls[above & (hag <= low_veg_max)] = 3
    cls[above & (hag > low_veg_max) & (hag <= medium_veg_max)] = 4
    cls[above & (hag > medium_veg_max)] = 5

    buildings = []
    if detect_buildings:
        cid = arr["ClusterID"]
        # Rasgos de covarianza y normal en un solo cálculo multihilo (H29), solo en los puntos altos,
        # equivalente a filters.covariancefeatures + filters.normal (knn 20) con where=tall
        tall_m = free_m & (hag > building_min_height)
        planar = np.zeros(len(arr), dtype=bool)
        if tall_m.any():
            pl, nz = features.planarity_normalz(arr["X"][tall_m], arr["Y"][tall_m], arr["Z"][tall_m], k=20)
            planar[tall_m] = (pl > 0.7) & (nz > 0.8)
        # Agrupado por orden (H29): una sola pasada en vez de una máscara de toda la nube por objeto
        sel = np.flatnonzero((cid > 0) & free_m)
        sel = sel[np.argsort(cid[sel], kind="stable")]
        if len(sel):
            _, start, count = np.unique(cid[sel], return_index=True, return_counts=True)
            xs, ys = arr["X"][sel], arr["Y"][sel]
            area = ((np.maximum.reduceat(xs, start) - np.minimum.reduceat(xs, start))
                    * (np.maximum.reduceat(ys, start) - np.minimum.reduceat(ys, start)))
            frac = np.add.reduceat(planar[sel].astype(np.int64), start) / count
            for i in np.flatnonzero((frac >= building_min_planar) & (area >= building_min_area)):
                seg = sel[start[i]:start[i] + count[i]]
                cls[seg] = 6
                buildings.append({"points": int(count[i]), "bbox_area_m2": round(float(area[i]), 1),
                                  "planar_fraction": round(float(frac[i]), 2),
                                  "center": [round(float(arr["X"][seg].mean()), 2), round(float(arr["Y"][seg].mean()), 2)],
                                  "height_m": round(float(np.median(hag[seg])), 2)})
    arr["Classification"] = cls

    out = _out_cloud(p, "clasificada", output_format)
    n = eng.write_array(arr, out, meta, like=p)
    result = {"output": str(out), "points_processed": n, "summary": eng.summarize_output(out),
              "classes": eng.class_counts(out), "buildings": buildings,
              "below_ground_points": int(below.sum())}
    log_job("classify_above_ground", params, [p], [out], pipeline=stages,
            result={k: v for k, v in result.items() if k != "summary"}, started=started)
    return result


# --------------------------------------------------------------------------- superficies

@tool()
def create_surface(path: str, kind: Literal["dtm", "dsm", "chm", "intensity"] = "dtm",
                   resolution: float = 0.5, method: Literal["tin", "idw", "mean", "min", "max"] = "tin",
                   fill_gaps: bool = True, max_fill_px: int = 20,
                   gap_control: bool = True,
                   void_policy: Literal["mask_large", "interpolate_all", "mask_all"] = "mask_large",
                   fill_max_area_m2: float = 100.0, max_interp_dist_m: float = 5.0,
                   tin_max_edge_m: float | None = None,
                   breaklines: str | None = None, breakline_spacing_m: float | None = None,
                   breakline_clearance_m: float | None = None, allow_breakline_offset: bool = False,
                   allow_unknown_crs: bool = False,
                   allow_large: bool = False) -> dict[str, Any]:
    """Genera un ráster GeoTIFF.
    - dtm (MDT): solo puntos de suelo (clase 2). method 'tin' (triangulación, recomendado) o 'idw'/'mean'/'min'.
    - dsm (MDS): todos los puntos salvo ruido, normalmente method='max'.
    - chm: altura de vegetación/objetos sobre el suelo (requiere clase 2).
    - intensity: imagen de intensidad.
    fill_gaps rellena huecos internos: max_fill_px es la DISTANCIA DE BÚSQUEDA del relleno (en celdas),
    no el tamaño máximo del hueco. Fuera de la huella de los datos nunca se rellena (MDS, CHM,
    intensidad y MDT con gap_control=False): se entrega *_confianza.tif con la distancia de cada
    celda al dato (al suelo en MDT y CHM) y footprint_control con las celdas enmascaradas y rellenas.

    Control de huecos del MDT (gap_control=True):
    - Clasifica cada hueco sin suelo: ocluido_edificacion, ocluido_vegetacion, sin_datos u
      ocluido_sin_clasificar (sin clases 3-6: ejecuta antes classify_above_ground).
    - void_policy 'mask_large' (por defecto): interpola huecos pequeños (<= fill_max_area_m2 o
      con distancia al suelo <= max_interp_dist_m) y bajo edificaciones (convención de MDT de
      suelo desnudo); deja sin dato los vacíos grandes sin datos, bajo vegetación densa o sin clasificar.
      'interpolate_all' lo interpola todo; 'mask_all' deja sin dato cualquier hueco.
    - Fuera de la huella de datos siempre queda sin dato (el TIN no extrapola bordes cóncavos).
    - tin_max_edge_m: no triangula a través de huecos mayores que esto (m).
    - Todo hueco con acción 'interpolado' recibe cota aunque supere max_fill_px (se rellena con
      la distancia necesaria); el resultado lo informa en gap_control.filled_interpolated_cells.
    Productos extra: *_confianza.tif (banda 1: distancia en m al punto de suelo más cercano; banda 2,
    MDT TIN: 1 = celda inestable, H31) y *_huecos.gpkg (polígonos con área, causa, distancia máxima y
    acción tomada; capa escarpe_revision con las zonas de escarpe y las de TIN inestable).
    TIN inestable (H31): celdas cuyo valor cambia > 0,1 m si una perturbación de 0,5 mm invierte la
    diagonal de un cuadrilátero casi cocircular (paredes). Se detectan de forma exhaustiva sobre la
    misma triangulación y se marcan para revisión; el MDT no se modifica.
    Líneas de quiebre (H59, solo MDT TIN): breaklines es un archivo de líneas 3D medidas en campo (bordes de vía,
    cunetas, crestas, pies de talud), en DXF, GPKG, SHP o GeoJSON, en el CRS del MDT (sin CRS declarado se asume
    el del MDT y se avisa). Cada línea se densifica cada breakline_spacing_m (por defecto 0,5 × resolución), se
    quitan los puntos de suelo a menos de breakline_clearance_m (por defecto el paso) y los puntos de la línea
    entran en la triangulación: cada tramo queda como arista del TIN y el MDT reproduce el pliegue. Los cruces
    deben tener la misma cota (|ΔZ| <= 1 cm); dos líneas a menos del paso en planta se densifican más fino; una cara
    vertical (< 1 cm en planta con > 1 cm de desnivel), dos tramos de un vértice a menos de 5° y los tramos cortos
    plegados en ángulo agudo son errores con su ubicación (así toda entrada aceptada deja cada tramo como arista del
    TIN, comprobado en exacto). Salvaguarda del datum: si la mediana de
    |línea - TIN de la nube| en los vértices supera 0,25 m se detiene (allow_breakline_offset=True para seguir);
    los vértices a más de 0,30 m van a la capa quiebres_discrepancia de *_huecos.gpkg. Las líneas cuentan como
    dato medido en la banda 1 de *_confianza.tif. El resultado informa todo en breaklines."""
    params = dict(locals())
    _check_positive(resolution=resolution)
    started = time.time()
    p = resolve_input(path)
    _guard_memory(p, allow_large)
    eng.require_metric_crs(p, allow_unknown_crs)
    qi = eng.quickinfo(p)
    b = qi.get("bounds", {})
    if not b:
        raise ToolError("No se pudo leer la extensión de la nube.")
    # Rejilla anclada a múltiplos de la resolución, la misma para todos los productos (H11).
    grid = quality.pdal_grid(b["minx"], b["miny"], b["maxx"], b["maxy"], resolution)
    cells = grid["width"] * grid["height"]
    if cells > 400e6:
        raise ToolError(f"Saldrían ~{cells / 1e6:.0f} millones de celdas; aumenta la resolución.")
    bl = None
    if breaklines is not None:
        if not (kind == "dtm" and method == "tin"):
            raise ToolError("Las líneas de quiebre solo se usan con kind='dtm' y method='tin'.")
        bl = _breaklines_prepare(breaklines, breakline_spacing_m, breakline_clearance_m, resolution, p, grid)

    stages: list[dict] = [_reader(p)]
    if kind in ("dtm", "chm"):
        counts = eng.class_counts(p)
        if not any(k.startswith("2 ") for k in counts):
            raise ToolError("No hay puntos de suelo (clase 2). Ejecuta classify_ground primero.")
    if kind == "dtm":
        stages.append({"type": "filters.expression", "expression": "Classification == 2"})
    else:
        stages.append({"type": "filters.expression", "expression": "Classification != 7 && Classification != 18"})

    out = new_output(p, f"{kind}_{resolution:g}m", ".tif")
    gdal_opts = "COMPRESS=DEFLATE,TILED=YES,PREDICTOR=3,NUM_THREADS=ALL_CPUS"
    if kind == "dtm" and method == "tin":
        face = {"type": "filters.faceraster", "resolution": resolution, **grid}
        if tin_max_edge_m:
            _check_positive(tin_max_edge_m=tin_max_edge_m)
            face["max_triangle_edge_length"] = tin_max_edge_m
        stages += [{"type": "filters.delaunay"}, face,
                   {"type": "writers.raster", "filename": str(out), "gdaldriver": "GTiff",
                    "gdalopts": gdal_opts, "data_type": "float32", "nodata": -9999}]
    else:
        dim = "Z"
        if kind == "chm":
            stages.append({"type": "filters.hag_nn"})
            dim = "HeightAboveGround"
        elif kind == "intensity":
            dim = "Intensity"
        out_type = method if method != "tin" else ("min" if kind == "dtm" else "max")
        stages.append({"type": "writers.gdal", "filename": str(out), "resolution": resolution,
                       "dimension": dim, "output_type": out_type, "gdaldriver": "GTiff",
                       "gdalopts": gdal_opts, "data_type": "float32", "nodata": -9999,
                       "window_size": 3, **grid})
    unstable = None
    if kind == "dtm" and method == "tin":
        # TIN desde los puntos de suelo con la perturbación determinista de 1 µm (ii-b): triangulación
        # única. Mismos puntos para el ráster y para la detección de H31.
        j = progress.current()
        j.pipeline(stages)
        j.step("TIN del suelo", 0.1, until=0.85)
        mem = eng.memory_array(p)
        allp = mem if mem is not None else eng.read_cloud(p)
        tp = ground.tin_points(allp[allp["Classification"] == 2])
        if bl is not None:
            tp = _breaklines_apply(bl, tp, allow_breakline_offset, out)
        eng.run(stages[2:], allowed_out=output_dir(p), arrays=tp, srs_from=p)
        result = {"output": str(out), "points_processed": int(len(tp)), "summary": terrain.raster_stats(out)}
        j.output(out)
        unstable, result["tin_stability"] = _tin_h31(p, out, face, resolution, tp)
    else:
        result = _execute("create_surface", params, [p], stages, out, started, log=False)
    outputs = [out]
    declare = not (kind == "dtm" and gap_control)
    if declare:
        with rasterio.open(out) as ds:
            valid0 = ds.read_masks(1) > 0
    if fill_gaps:
        result["filled_cells"] = terrain.fill_nodata(out, max_fill_px)
    if declare:
        # H22: el relleno (búsqueda de hasta max_fill_px celdas) extrapolaba fuera de la huella sin
        # declararlo. Fuera de la huella siempre queda sin dato, y se entrega la distancia al dato.
        import numpy as np
        transform, w, h, crs = quality.grid_of_raster(out)
        foot, dist = quality.data_footprint(p, transform, w, h, ground_only=kind in ("dtm", "chm"),
                                            extra_ground=_bl_xy(bl))
        with rasterio.open(out, "r+") as ds:
            z = ds.read(1); nod = ds.nodata if ds.nodata is not None else -9999.0
            outside = ~foot & (z != nod)
            z[~foot] = nod
            ds.write(z, 1)
            valid1 = z != nod
        conf = sibling_output(out, "confianza", ".tif")
        quality.write_raster(conf, np.where(foot, dist, -9999.0), transform, crs)
        outputs.append(conf)
        result["footprint_control"] = {"masked_outside_footprint_cells": int(outside.sum()),
                                       "filled_inside_footprint_cells": int((valid1 & ~valid0).sum()),
                                       "confidence_raster": str(conf)}
        if fill_gaps:
            result["filled_cells"] = int((valid1 & ~valid0).sum())
    if kind == "dtm" and gap_control:
        gc = _apply_gap_control(p, out, void_policy, fill_max_area_m2, max_interp_dist_m, unstable=unstable,
                                extra_ground=_bl_xy(bl))
        result["gap_control"] = gc
        outputs += [Path(f) for f in (gc["confidence_raster"], gc["gaps_vector"]) if f]
    if bl is not None:
        gpkg = Path(result.get("gap_control", {}).get("gaps_vector") or sibling_output(out, "huecos", ".gpkg"))
        _breaklines_finish(bl, result, gpkg, out, outputs)
    result["summary"] = terrain.raster_stats(out)
    log_job("create_surface", params, [p] + ([bl["file"]] if bl else []), outputs, pipeline=stages, result=result,
            started=started)
    return result


def _bl_xy(bl: dict | None):
    """Puntos de las líneas de quiebre (X, Y) para las rejillas de huella y distancia (H59, criterio 8)."""
    if bl is None:
        return None
    from . import breaklines as blm
    return blm.line_points(bl["prep"])


def _breaklines_prepare(path: str, spacing: float | None, clearance: float | None, resolution: float, cloud: Path,
                        grid: dict) -> dict:
    """H59: lee, valida, densifica y recorta las líneas de quiebre a la rejilla del MDT (antes de leer la nube)."""
    from . import breaklines as blm
    s_, c_ = blm.check_params(spacing, clearance, resolution)
    f = resolve_input(path)
    ext = (grid["origin_x"], grid["origin_y"], grid["origin_x"] + grid["width"] * resolution,
           grid["origin_y"] + grid["height"] * resolution)
    lines = blm.load(f, eng.srs_of_cloud(cloud), extent=ext, margin=blm.clip_margin(s_, c_))
    prep = blm.prepare(lines, ext, s_, c_)
    if len(prep.segs) == 0:
        raise ToolError(f"Ninguna línea de quiebre de {f.name} cae dentro del MDT.")
    return {"file": f, "lines": lines, "prep": prep, "spacing": s_, "clearance": c_}


def _breaklines_apply(bl: dict, tp, allow_offset: bool, out: Path):
    """H59: salvaguarda del datum, pasillo y puntos de la línea en la triangulación. Devuelve los puntos del TIN."""
    import numpy as np
    from scipy.spatial import cKDTree
    from . import breaklines as blm
    xy = np.c_[tp["X"], tp["Y"]]
    tree = cKDTree(xy)
    res = blm.residuals(bl["prep"], tp, tree)
    bl["residuals"] = res
    bl["datum"] = blm.datum_check(res, allow_offset)          # se detiene aquí si el datum no casa
    cor = blm.corridor(xy, bl["prep"], bl["clearance"], tree)
    blm.gabriel_error(cor["gabriel_violations"], cor.get("gabriel_violation_xy", []))   # (e): error, no aviso
    bl["corridor"] = {k: v for k, v in cor.items() if k != "keep"}
    tin = np.concatenate([tp[cor["keep"]], blm.line_points(bl["prep"])])
    if os.environ.get("TOPO_MCP_BREAKLINE_DIAG"):
        # Modo diagnóstico (criterio 3): los puntos que entran al Delaunay y los tramos de la línea.
        diag = sibling_output(out, "quiebres_tin", ".npz")
        np.savez(diag, tin=np.c_[tin["X"], tin["Y"], tin["Z"]], line=bl["prep"].pts, segs=bl["prep"].segs,
                 n_ground=int(cor["keep"].sum()))
        bl["diagnostic"] = str(diag)
    return tin


def _breaklines_finish(bl: dict, result: dict, gpkg: Path, out: Path, outputs: list) -> None:
    from . import breaklines as blm
    crs = quality.grid_of_raster(out)[3]
    n_disc = blm.write_discrepancy(gpkg, bl["prep"], bl["residuals"], bl["lines"].labels, crs.to_wkt() if crs else None)
    if n_disc and gpkg not in outputs:
        outputs.append(gpkg)
        result.setdefault("gap_control", {})["gaps_vector"] = str(gpkg)
    warns = list(bl["lines"].warnings) + ([bl["datum"]["warning"]] if bl["datum"].get("warning") else [])
    result["breaklines"] = {"file": str(bl["file"]), **bl["prep"].info,
                            "ground_points_removed": bl["corridor"]["removed"],
                            "gabriel_violations": bl["corridor"]["gabriel_violations"],
                            "gabriel_violation_xy": bl["corridor"].get("gabriel_violation_xy", []),
                            "datum": bl["datum"], "discrepancy_layer": "quiebres_discrepancia" if n_disc else None,
                            "discrepancy_vertices": n_disc, "warnings": warns,
                            **({"diagnostic": bl["diagnostic"]} if bl.get("diagnostic") else {})}
    if warns:
        result.setdefault("warnings", []).extend(warns)


def _tin_h31(cloud: Path, dtm: Path, face: dict, resolution: float, gpts=None):
    """H31 (ver _tin_h31_arrays) sobre el MDT recién escrito: corrige el ráster y devuelve
    (máscara de inestables, estadísticas). gpts: los mismos puntos (perturbados) del TIN."""
    if gpts is None:
        mem = eng.memory_array(cloud)
        allp = mem if mem is not None else eng.read_cloud(cloud)
        gpts = ground.tin_points(allp[allp["Classification"] == 2])
    with rasterio.open(dtm) as ds:
        z0 = ds.read(1); T = ds.transform; nod = ds.nodata if ds.nodata is not None else -9999.0
    z_new, unstable, stats = _tin_h31_arrays(gpts, z0, T, face, resolution, nod)
    with rasterio.open(dtm, "r+") as ds:
        ds.write(z_new, 1)
    return unstable, {**stats, **quality.H31}


def _tin_h31_arrays(gpts, z0, T, face: dict, resolution: float, nod: float = -9999.0, mesh=None):
    """H31 sobre un MDT TIN (z0 en la rejilla T) y sus puntos de suelo: marca las celdas cuyo valor
    depende de la diagonal elegida en un cuadrilátero casi cocircular (quality.tin_ambiguous_cells,
    exhaustivo y determinista). Con H31["median_in_ambiguous"] (desactivado), en las ambiguas con
    suelo propio el valor pasa a ser la mediana de sus puntos. Devuelve (z, inestables, estadísticas)."""
    import numpy as np
    h, w = z0.shape
    z0 = z0.astype(np.float32)
    valid0 = z0 != nod
    amb, info = quality.tin_ambiguous_cells(gpts["X"], gpts["Y"], gpts["Z"], T, w, h, mesh=mesh)
    amb &= valid0
    stabilized = np.zeros_like(amb)
    if quality.H31["median_in_ambiguous"]:
        med, cnt = quality.cell_median(gpts["X"], gpts["Y"], gpts["Z"], T, w, h)
        stabilized = amb & (cnt > 0)
        z0 = np.where(stabilized, med, z0).astype(np.float32)
    unstable = amb & ~stabilized
    stats = {**info, "unstable_cells": int(unstable.sum()), "stabilized_cells_median": int(stabilized.sum()),
             "unstable_pct": round(100 * float(unstable.sum()) / max(int(valid0.sum()), 1), 4)}
    return z0, unstable, stats


def _apply_gap_control(cloud: Path, dtm: Path, void_policy: str, fill_max_area: float,
                       max_interp_dist: float, grids: dict | None = None,
                       unstable: Any = None, review_layers: list[dict] | None = None,
                       extra_ground: Any = None) -> dict[str, Any]:
    """review_layers: [{"mask", "layer", "tipo", "aviso", "nodata"}] (H41: tesela fallida, NoData en su núcleo;
    H42: ruido bajo a revisar). Con nodata=True las celdas quedan sin cota (nunca se interpolan) y sin confianza."""
    import numpy as np
    from scipy import ndimage

    transform, w, h, crs = quality.grid_of_raster(dtm)
    an = (quality.analyze_grids(grids, transform, w, h, fill_max_area, max_interp_dist, void_policy) if grids is not None
          else quality.analyze(cloud, transform, w, h, fill_max_area, max_interp_dist, void_policy,
                               extra_ground=extra_ground))
    mask = an["action"] == 2
    interp = an["action"] == 1
    labels = an["labels"]
    with rasterio.open(dtm, "r+") as ds:
        z = ds.read(1)
        nod = ds.nodata if ds.nodata is not None else -9999.0
        z[mask] = nod
        # Huecos 'interpolado' que siguen sin dato (TIN limitado por tin_max_edge_m, método no TIN
        # o hueco mayor que max_fill_px): se rellenan hueco a hueco, en una ventana alrededor de
        # cada uno y con la distancia de búsqueda que exige su celda más lejana al suelo.
        pending = interp & (z == nod)
        filled = 0
        if (pending & (labels > 0)).any():
            ks = np.unique(labels[pending & (labels > 0)])
            maxd = dict(zip(ks.tolist(), np.atleast_1d(ndimage.maximum(an["dist"], labels, ks)).tolist()))
            boxes = ndimage.find_objects(labels)
            for k in ks:
                d = int(np.ceil(1.5 * maxd[int(k)] / abs(transform.a))) + 2
                rs, cs = boxes[k - 1]
                win = (slice(max(rs.start - d, 0), min(rs.stop + d, h)),
                       slice(max(cs.start - d, 0), min(cs.stop + d, w)))
                sub = z[win]
                if not (sub != nod).any():
                    continue
                zf = terrain.fill_array(sub, nod, d)
                ok = pending[win] & (labels[win] == k) & (zf != nod)
                sub[ok] = zf[ok]
                filled += int(ok.sum())
        # Celdas de muestreo (sin etiqueta de hueco, H20): todas están a <= core_d del suelo medido,
        # así que basta un relleno de corto alcance. Va después de los huecos, que pueden ser sus
        # únicas vecinas con cota.
        samp = interp & (z == nod) & (labels == 0)
        if samp.any():
            d = int(np.ceil(1.5 * an["stats"]["gap_core_distance_m"] / abs(transform.a))) + 2
            zf = terrain.fill_array(z, nod, d)
            ok = samp & (zf != nod)
            z[ok] = zf[ok]
            filled += int(ok.sum())
        z[mask] = nod
        review_layers = [r for r in (review_layers or []) if r["mask"].any()]
        forced = np.zeros_like(mask)
        for r in review_layers:
            if r.get("nodata"):
                forced |= r["mask"]
        z[forced] = nod
        ds.write(z, 1)
    conf = sibling_output(dtm, "confianza", ".tif")
    dist = np.where(an["footprint"] & ~forced, an["dist"], -9999.0)
    quality.write_raster(conf, dist, transform, crs)
    if unstable is not None:
        # Banda 2 (H31): 1 = TIN inestable (diagonal ambigua), 0 = estable
        with rasterio.open(conf) as src_c:
            prof = src_c.profile
            b1 = src_c.read(1)
        prof.update(count=2)
        with rasterio.open(conf, "w", **prof) as dst:
            dst.write(b1, 1)
            dst.write(np.where(an["footprint"], unstable.astype(np.float32), -9999.0).astype(prof["dtype"]), 2)
            dst.set_band_description(1, "distancia al suelo medido (m)")
            dst.set_band_description(2, "TIN inestable (1) / estable (0), H31")
    # Escarpes con poco suelo (H15, limitación conocida): no se corrigen, se declaran para revisión.
    sr = quality.steep_review(z, z != nod, an["ground_count"], an["footprint"], transform, an["last_return_min"],
                               an["building_count"])
    if unstable is not None and unstable.any():
        ul, uz = quality.unstable_zones(unstable & (z != nod), transform, int(sr["labels"].max()))
        sr["labels"] = np.where(ul > 0, ul, sr["labels"])
        sr["zones"] = sr["zones"] + uz
        sr["stats"]["tin_inestable_poligonos"] = len(uz)
    gaps_path = sibling_output(dtm, "huecos", ".gpkg") if (an["gaps"] or sr["zones"] or review_layers) else None
    if gaps_path and an["gaps"]:
        quality.write_gaps_vector(gaps_path, an["labels"], an["gaps"], transform,
                                  crs.to_wkt() if crs else None)
    if gaps_path and sr["zones"]:
        quality.write_steep_review(gaps_path, sr["labels"], sr["zones"], transform, crs.to_wkt() if crs else None)
    for r in review_layers:
        quality.write_mask_layer(gaps_path, r["mask"], transform, crs.to_wkt() if crs else None, r["layer"],
                                 r["tipo"], r["aviso"])
    j = progress.current()
    j.outputs([p for p in (conf, gaps_path) if p])
    stats = an["stats"]
    stats.update({"policy": void_policy, "fill_max_area_m2": fill_max_area,
                  "max_interp_dist_m": max_interp_dist, "confidence_raster": str(conf),
                  "gaps_vector": str(gaps_path) if gaps_path else None,
                  "masked_cells": int(mask.sum()), "filled_interpolated_cells": filled,
                  "interpolated_cells_left_empty": int((interp & (z == nod)).sum())})
    for r in review_layers:
        stats.setdefault("review_layers", {})[r["layer"]] = {"cells": int(r["mask"].sum()), "nodata": bool(r.get("nodata"))}
    stats["escarpe_revision"] = {**sr["stats"], "zonas_mayores": sorted(sr["zones"], key=lambda q: -q["area_m2"])[:10]}
    if sr["zones"]:
        stats["warnings"] = stats.get("warnings", []) + [
            f"{sr['stats']['pct_huella']} % del área ({sr['stats']['area_m2']} m², {len(sr['zones'])} zonas) es escarpe "
            "(> 100 %) con poco suelo: el MDT puede perder suelo ahí. Revísalo a mano en CloudCompare o con líneas "
            "de quiebre (capa escarpe_revision del GPKG de huecos)."]
    return stats


W1_NOISE_PCT = 10.0   # H42 (DT): aviso de ruido masivo si 7 + 18 superan el 10 % de los puntos


def _low_noise_review(dtm: Path, mask: Any, info: dict, gc: dict, marked_xy: Any = None,
                      marked_info: dict | None = None, two: Any = None, deep: Any = None) -> list[str]:
    """H42, tras el MDT. W2: suelo muy por debajo del anillo en componentes indecisos o no resueltos (capa
    ruido_bajo_revision). W3: TODO lo que gross_low marcó como ruido se declara (nº, %, caja y capa ruido_bajo_marcado),
    para que ningún borrado de terreno real quede en silencio. Con W2 o W3, banda «revisión H42» al final de _confianza
    (1 = W2, 2 = W3, 3 = ambos); sin ellos, _confianza no cambia. Dos superficies (puente, cueva, viaducto sobre una
    depresión real con paredes): no se marca nada; aviso y capa dos_superficies. Devuelve los avisos."""
    import numpy as np
    from scipy import ndimage
    gc["low_noise_review"] = {**info, "cells": int(mask.sum())}
    transform0, w0, h0, crs0 = quality.grid_of_raster(dtm)
    warns0: list[str] = []
    if two is not None and two.any():
        gaps0 = Path(gc["gaps_vector"]) if gc.get("gaps_vector") else sibling_output(dtm, "huecos", ".gpkg")
        quality.write_mask_layer(gaps0, two, transform0, crs0.to_wkt() if crs0 else None, "dos_superficies",
                                 "dos_superficies", "dos superficies en la misma celda sobre una depresión con paredes "
                                 "(puente, cueva, viaducto): no se marcó nada; revisa el MDT ahí (H42)")
        gc["gaps_vector"] = str(gaps0)
        warns0.append(f"Dos superficies separadas decenas de metros en {int(two.sum())} celdas del MDT, sobre una "
                      "depresión con paredes (puente, cueva o viaducto): no se marcó nada como ruido. Revisa el MDT ahí "
                      "(capa dos_superficies del GPKG de huecos, H42).")
    if deep is not None and deep.any():
        # Depresiones reales de más de 20 m (solo salida: no cambia clases ni MDT). Un componente juzgado «real» puede
        # ser ruido volumétrico que llena la banda intermedia (H43); nunca queda en silencio.
        from scipy import ndimage as _nd
        dd = info.get("deep_depressions") or []
        n_dep = int(_nd.label(deep, np.ones((3, 3), bool))[1])
        gaps0 = Path(gc["gaps_vector"]) if gc.get("gaps_vector") else sibling_output(dtm, "huecos", ".gpkg")
        quality.write_mask_layer(gaps0, deep, transform0, crs0.to_wkt() if crs0 else None, "depresiones_profundas",
                                 "depresion_profunda", "depresión de más de 20 m con paredes, juzgada real (H42-c): no se "
                                 "marcó nada; si no esperabas una depresión ahí, puede ser ruido volumétrico (H43)")
        gc["gaps_vector"] = str(gaps0)
        depths = [d["depth_m"] for d in dd]
        walls = [d["walls_frac"] for d in dd if d.get("walls_frac") is not None]
        warns0.append(f"{n_dep} depresiones de más de 20 m juzgadas reales"
                      + (f" (profundidad {min(depths):g}-{max(depths):g} m" if depths else "")
                      + (f"; paredes en el {100 * min(walls):.0f}-{100 * max(walls):.0f} % del perímetro)" if walls else
                         (")" if depths else ""))
                      + ": no se marcó nada. Revísalas si no esperabas una depresión ahí: puede ser ruido volumétrico "
                      "(capa depresiones_profundas del GPKG de huecos, H42-c/H43).")
    if (two is None or not two.any()) and not mask.any() and not (marked_xy is not None and len(marked_xy)):
        return warns0
    transform, w, h, crs = transform0, w0, h0, crs0
    marked = np.zeros((h, w), bool)
    if marked_xy is not None and len(marked_xy):
        col = np.floor((marked_xy[:, 0] - transform.c) / transform.a).astype(np.int64)
        row = np.floor((marked_xy[:, 1] - transform.f) / transform.e).astype(np.int64)
        ok = (col >= 0) & (col < w) & (row >= 0) & (row < h)
        marked[row[ok], col[ok]] = True
        # zonas: celdas a ≤ 2,5 m de un punto marcado (los puntos sueltos forman polígonos legibles)
        marked = ndimage.binary_dilation(marked, iterations=max(1, int(np.ceil(2.5 / abs(transform.a)))))
    warns: list[str] = warns0
    if not mask.any() and not marked.any():
        return warns
    gaps = Path(gc["gaps_vector"]) if gc.get("gaps_vector") else sibling_output(dtm, "huecos", ".gpkg")
    wkt = crs.to_wkt() if crs else None
    if mask.any():
        quality.write_mask_layer(gaps, mask, transform, wkt, "ruido_bajo_revision", "ruido_bajo_revision",
                                 "posible ruido bajo tomado como suelo (H42): revisar a mano")
        warns.append(f"Posible ruido bajo tomado como suelo en {int(mask.sum())} celdas del MDT "
                     f"({info['ground_points_below_ring']} puntos de suelo a más de 20 m bajo el terreno que los rodea, "
                     "en zonas que H42 no pudo decidir): el MDT puede estar decenas de metros por debajo del terreno "
                     "ahí. Revísalo (capa ruido_bajo_revision del GPKG de huecos, banda «revisión H42» de _confianza).")
    if marked.any():
        mi = marked_info or {}
        quality.write_mask_layer(gaps, marked, transform, wkt, "ruido_bajo_marcado", "ruido_bajo_marcado",
                                 "puntos marcados como ruido bajo grosero (H42): comprueba que no sea terreno real")
        warns.append(f"H42 marcó {mi.get('marked')} puntos ({mi.get('pct')} % de los que no eran ruido) como ruido bajo "
                     f"grosero, decenas de metros bajo la referencia local, en la caja {mi.get('bbox')}. Si ahí hay "
                     "una quebrada o un pozo reales sin puntos en sus paredes, se habrían borrado: revísalo (capa "
                     "ruido_bajo_marcado del GPKG de huecos, banda 3 de _confianza).")
        gc["gross_low_marked"] = {k: v for k, v in mi.items()}
    gc["gaps_vector"] = str(gaps)
    conf = Path(gc["confidence_raster"])
    with rasterio.open(conf) as src_c:
        prof, bands = src_c.profile, [src_c.read(i + 1) for i in range(src_c.count)]
        desc = list(src_c.descriptions)
    prof.update(count=len(bands) + 1)
    with rasterio.open(conf, "w", **prof) as dst:
        for i, b_ in enumerate(bands):
            dst.write(b_, i + 1)
            if desc[i]:
                dst.set_band_description(i + 1, desc[i])
        dst.write((mask.astype(np.uint8) + 2 * marked.astype(np.uint8)).astype(prof["dtype"]), len(bands) + 1)
        dst.set_band_description(len(bands) + 1, "revisión H42: 1 = posible ruido bajo como suelo (W2), "
                                                 "2 = ruido bajo marcado (W3), 3 = ambos")
    progress.current().outputs([gaps])
    return warns


def _massive_noise_warning(classes: dict | None) -> str | None:
    """W1 (H42): ruido marcado (7 + 18) por encima de W1_NOISE_PCT."""
    if not classes:
        return None
    tot = sum(classes.values()) or 1
    n = sum(v for k, v in classes.items() if str(k).split(" ")[0] in ("7", "18"))
    if 100 * n / tot <= W1_NOISE_PCT:
        return None
    return (f"Ruido masivo: {100 * n / tot:.1f} % de los puntos marcados como ruido (7 y 18). El perfil se eligió tras "
            "limpiarlo, pero revisa el MDT y la vista: el ruido que no se pudo marcar puede hundir o levantar el "
            "terreno (H42).")


W4_GROUND_MIN_FRACTION = 0.01   # H42 (DT): suelo < 1 % de los puntos que no son ruido ...
W4_GROUND_MIN_DENSITY = 0.05    # ... o < 0,05 pts/m²: clasificación de suelo inverosímil


def _implausible_ground_warning(classes: dict | None, area_m2: float | None) -> str | None:
    """W4 (H42): ningún MDT hecho con un puñado de puntos de suelo sale sin aviso (en E, CSF con 9-43 puntos)."""
    if not classes:
        return None
    first = {str(k).split(" ")[0]: v for k, v in classes.items()}
    g = first.get("2", 0)
    nn = sum(v for k, v in first.items() if k not in ("7", "18"))
    dens = g / area_m2 if area_m2 else None
    if nn and (g < W4_GROUND_MIN_FRACTION * nn or (dens is not None and dens < W4_GROUND_MIN_DENSITY)):
        return (f"Clasificación de suelo inverosímil: {g} puntos de suelo ({100 * g / nn:.2f} % de los que no son ruido"
                + (f"; {dens:.3f} pts/m²" if dens is not None else "") + "). El MDT sale de muy pocos puntos y puede "
                "no representar el terreno: revisa el ruido, el perfil y la vista (H42).")
    return None


@tool(structured_output=False)
def analyze_gaps(path: str, resolution: float = 1.0,
                 void_policy: Literal["mask_large", "interpolate_all", "mask_all"] = "mask_large",
                 fill_max_area_m2: float = 100.0, max_interp_dist_m: float = 5.0,
                 allow_unknown_crs: bool = False,
                 allow_large: bool = False) -> list[Any]:
    """Diagnóstico de huecos ANTES de generar el MDT (requiere suelo clasificado).
    Muestra qué porcentaje del área tiene suelo medido, dónde habrá que interpolar y por qué
    (edificación, vegetación densa o ausencia de datos), y qué se enmascararía con la política dada.
    Sirve para decidir resolución, parámetros de suelo o zonas a revisar en CloudCompare.
    Ejecuta antes classify_above_ground: sin clases 3-6 las oclusiones salen como
    ocluido_sin_clasificar y, con mask_large, no se interpolan."""
    params = dict(locals())
    _check_positive(resolution=resolution)
    started = time.time()
    p = resolve_input(path)
    _guard_memory(p, allow_large)
    eng.require_metric_crs(p, allow_unknown_crs)
    b = eng.quickinfo(p)["bounds"]
    transform, w, h = quality.grid_from_bounds(b["minx"], b["miny"], b["maxx"], b["maxy"], resolution)
    an = quality.analyze(p, transform, w, h, fill_max_area_m2, max_interp_dist_m, void_policy)
    png = new_output(p, f"huecos_{resolution:g}m", ".png")
    render.render_gap_map(an, transform, png, f"Huecos de suelo · {p.name} · celda {resolution:g} m")
    stats = an["stats"]
    stats.update({"resolution": resolution, "policy": void_policy, "map": str(png)})
    log_job("analyze_gaps", params, [p], [png], result=stats, started=started)
    return [Image(path=png), json.dumps(stats, ensure_ascii=False)]


@tool(structured_output=False)
def refine_dtm(dtm: str, despike_threshold: float = 0.0, despike_window: int = 3,
               smooth: Literal["none", "gaussian", "median"] = "none", sigma: float = 1.0,
               max_change: float | None = 0.10, allow_unknown_crs: bool = False) -> list[Any]:
    """Refina un MDT existente y genera uno nuevo (el original no cambia):
    - Despike (desactivado por defecto; actívalo con despike_threshold > 0, p. ej. 0,3 m): corrige
      con la mediana local los picos y pozos AISLADOS, es decir, grupos de hasta 4 celdas que sobresalen
      más de despike_threshold sobre todas sus vecinas: arbustos tomados como suelo, pozos por
      multitrayectoria. Conserva talwegs, cunetas, crestas y esquinas de plataformas, que son relieve
      real. Revisa el mapa de cambios. Las correcciones de más de 1 m se listan con su posición
      (despike.corrections_gt_1m_list): revísalas antes de entregar; pueden ser sumideros o pozos reales.
    - Suavizado: gaussian (sigma en celdas) o median (ventana = sigma) para reducir rugosidad.
    - max_change (m): tope de cambio vertical por celda del suavizado, para no salirse de la
      tolerancia del levantamiento. None = sin tope.
    Devuelve mapa de cambios y estadísticas (celdas modificadas, RMS y cambio máximo)."""
    params = dict(locals())
    if despike_threshold < 0 or sigma <= 0:
        raise ToolError("despike_threshold >= 0 y sigma > 0.")
    started = time.time()
    d = resolve_input(dtm)
    terrain.require_projected_raster(d, allow_unknown_crs)
    out = new_output(d, "refinado", ".tif")
    res = quality.refine(d, out, despike_threshold, despike_window, smooth, sigma, max_change)
    diff_tif = sibling_output(out, "cambios", ".tif")
    import numpy as np
    quality.write_raster(diff_tif, np.nan_to_num(res["diff"], nan=-9999.0), res["transform"], res["crs"])
    png = render.render_raster(diff_tif, sibling_output(out, "cambios", ".png"), hillshade=False,
                               diverging=True)
    report = res["report"]
    report.update({"changes_raster": str(diff_tif), "changes_map": str(png),
                   "summary": terrain.raster_stats(out)})
    log_job("refine_dtm", params, [d], [out, diff_tif, png], result=report, started=started)
    return [Image(path=png), json.dumps(report, ensure_ascii=False)]


@tool()
def make_contours(raster: str, interval: float = 1.0, base: float = 0.0, index_every: int = 5,
                  smooth_sigma_px: float = 1.0, min_closed_length: float | None = None,
                  max_change: float | None = None, simplify_tolerance_m: float = 0.0,
                  output_format: Literal["gpkg", "dxf", "shp", "geojson"] = "gpkg",
                  dxf_style: Literal["simple", "civil3d"] = "simple", label_height_m: float = 2.0,
                  label_spacing_m: float = 250.0, label_decimal_sep: Literal[",", "."] = ",",
                  allow_unknown_crs: bool = False) -> dict[str, Any]:
    """Curvas de nivel 3D desde un MDT. index_every marca cada N curvas como maestras
    (en DXF van en las capas CURVA_MAESTRA / CURVA_INTERMEDIA).
    dxf_style (H49-2, solo con output_format='dxf'): 'simple' es el DXF de siempre. 'civil3d' lo deja listo para
    Civil 3D (verificado con el lector CAD de ArcGIS Pro 3.2; sin probar todavía en Civil 3D): capas CURVA_MAESTRA
    (color 30, 0,35 mm), CURVA_INTERMEDIA (31, 0,18 mm) y COTA_CURVA (30, 0,18 mm), con
    las entidades «por capa» (convención editable en CAD, no una norma); curvas LWPOLYLINE con su cota (código 38)
    y los bucles marcados como cerrados; rótulos TEXT de la cota sobre las maestras, centrados en la curva, uno cada
    ~label_spacing_m (por defecto 250 m) y ninguno en las maestras más cortas que 3 × el rótulo. Cada rótulo se
    coloca, dentro de ± label_spacing_m / 4 de su posición nominal, donde la curva es más recta a lo largo del texto,
    y se gira con la cuerda que cubre el texto, sin quedar nunca al revés. Altura label_height_m (2,0 m = 2 mm a
    1:1000; escala en docs/parametros.md), con los decimales de la equidistancia y el separador label_decimal_sep;
    cabecera en metros y métrica ($INSUNITS = 6, $MEASUREMENT = 1). El resultado informa labels,
    labels_not_straight (rótulos donde la curva se aparta del texto más de 0,25 × altura) y closed_contours.
    Generalización cartográfica (el MDT en disco no se modifica):
    - smooth_sigma_px: suavizado gaussiano en celdas antes de trazar (0 = curvas sin suavizar).
    - min_closed_length: descarta bucles cerrados más cortos que esto (m). Por defecto 10 × tamaño
      de celda; 0 conserva todos (útil si interesan micro-relieves reales como montículos).
    - max_change (m): tope de lo que el suavizado puede apartar una celda del MDT entregado (por
      defecto 0,5 × interval), para que las curvas no contradigan el MDT. El resultado informa
      smooth_max_dev_m y el % de celdas recortadas por el tope.
    - simplify_tolerance_m (H49): quita vértices con Douglas-Peucker (0 = sin simplificar). Se conservan
      vértices de la curva original, con su cota exacta, y ninguno se aparta más de la tolerancia en planta;
      los bucles siguen cerrados. Tope vertical por tramo: ningún tramo se aparta del MDT entregado más que
      max(0,5 × interval, lo que ya se apartaba la curva sin simplificar), medido cada 0,1 × celda; el que se
      pasa conserva más vértices originales. Una curva que tocaría a otra o a sí misma se deja sin simplificar.
      Con 0,5 × celda (0,5 m en un MDT de 1 m, curvas de 1 m, tesela PNOA de 1 km²): −91 % de vértices y
      −88/−90 % de archivo GPKG/DXF; |MDT − cota| a lo largo de las curvas: p95 de 0,16 a 0,24 m, máximo igual
      (0,65 m). El resultado informa vertices_before / vertices_after, file_bytes, unsimplified_by_contact,
      segments_split_by_dtm y dtm_misfit_before / dtm_misfit_after (p95, máximo y % > media equidistancia)."""
    params = dict(locals())
    started = time.time()
    r = resolve_input(raster)
    terrain.require_projected_raster(r, allow_unknown_crs)
    if min_closed_length is None:
        with rasterio.open(r) as ds:
            min_closed_length = 10 * abs(ds.res[0])
    out = new_output(r, f"curvas_{interval:g}m", "." + output_format)
    if max_change is None:
        max_change = 0.5 * interval
    result = terrain.contours(r, out, interval, base, index_every, smooth_sigma_px, min_closed_length, max_change,
                              simplify_tolerance_m, dxf_style, label_height_m, label_spacing_m, label_decimal_sep)
    result["min_closed_length"] = min_closed_length
    params["min_closed_length"] = min_closed_length
    log_job("make_contours", params, [r], [out], result=result, started=started)
    return result


@tool()
def export_surface(raster: str, output_format: Literal["landxml"] = "landxml", tin_tolerance_m: float = 0.05,
                   surface_name: str | None = None, allow_unknown_crs: bool = False,
                   allow_large: bool = False) -> dict[str, Any]:
    """Superficie TIN del MDT en LandXML 1.2 (H58), para Civil 3D, 12d, TBC, Carlson o InfraWorks. Escribe
    <mdt>_superficie.xml. Verificado con ArcGIS Pro 3.2 (LandXMLToTin; cotas a <= la tolerancia; ArcGIS no
    toma el CRS del archivo); sin probar todavía en Civil 3D.
    - Nodos en el centro de las celdas con dato, P = norte este cota (Y X Z), cotas a mm; CoordinateSystem con el
      EPSG del CRS horizontal (también si es compuesto) y el datum vertical.
    - tin_tolerance_m = 0: TIN0, la malla completa del MDT (un nodo por celda con dato que use alguna cara, diagonal
      NO-SE, unas 2 caras por celda: ~450 MB por km² a 0,5 m).
    - tin_tolerance_m > 0 (por defecto 0,05 m): simplificada por inserción voraz, con |TIN - TIN0| <= tolerancia en
      todo punto (exacto: nodos y cruces de aristas), el mismo contorno y los mismos huecos que el MDT (ninguna cara
      sobre celdas sin dato; área igual). Con 0,05 m en una tesela de 1 km² a 0,5 m: 2,7 M de caras (0,34 × TIN0),
      ~147 MB, ~12 s; RMS de la simplificación 1,6 cm. Ver docs/parametros.md para elegir la tolerancia.
    - Los nodos con dato que no usa ninguna cara (aislados) no se escriben; el resultado los cuenta.
    El resultado y el desc de la superficie informan el error máximo, el RMS y la media con signo (TIN - MDT, en
    los nodos). Necesita el núcleo compilado (python scripts/build_core.py)."""
    params = dict(locals())
    started = time.time()
    r = resolve_input(raster)
    terrain.require_projected_raster(r, allow_unknown_crs)
    if output_format != "landxml":
        raise ToolError("output_format admite solo 'landxml'.")
    if not tin_tolerance_m >= 0:
        raise ToolError("tin_tolerance_m debe ser >= 0 (m).")
    from . import landxml
    out = new_output(r, "superficie", ".xml")
    result = landxml.export(r, out, tin_tolerance_m, surface_name, allow_large=allow_large)
    log_job("export_surface", params, [r], [out], result=result, started=started)
    return result


@tool(structured_output=False)
def extract_profile(raster: str, line: list[list[float]] | str, step: float = 1.0,
                    allow_unknown_crs: bool = False) -> list[Any]:
    """Perfil longitudinal sobre un MDT. 'line' es una lista de vértices [[x1,y1],[x2,y2],...]
    o un LINESTRING en WKT. Devuelve CSV, gráfico PNG y resumen."""
    params = dict(locals())
    started = time.time()
    r = resolve_input(raster)
    terrain.require_projected_raster(r, allow_unknown_crs)
    csv_out = new_output(r, "perfil", ".csv")
    res = terrain.profile(r, line, step, csv_out)
    png = render.render_profile(res.pop("rows"), sibling_output(csv_out, "", ".png"),
                                f"Perfil sobre {r.name} · L={res['length']} m")
    res["plot"] = str(png)
    log_job("extract_profile", params, [r], [csv_out, png], result=res, started=started)
    return [Image(path=png), json.dumps(res, ensure_ascii=False)]


@tool(structured_output=False)
def cross_sections(raster: str, axis: list[list[float]] | str, interval_m: float = 20.0, left_m: float = 20.0,
                   right_m: float = 20.0, step_m: float | None = None, start_station_m: float = 0.0,
                   at_vertices: bool = True, vertex_min_deflection_deg: float = 5.0, reverse: bool = False,
                   output_formats: list[Literal["csv", "gpkg", "dxf"]] | None = None, label_height_m: float = 2.0,
                   label_decimal_sep: Literal[",", "."] = ",", vertical_exaggeration: float = 1.0,
                   allow_unknown_crs: bool = False,
                   grade_line: list[list[float]] | str | None = None, template: dict[str, float] | None = None,
                   allow_partial: bool = False, sigma_z_m: float | None = None, accuracy_json: str | None = None,
                   accuracy_cover: Literal["NVA", "VVA"] = "NVA",
                   correlation_length_m: float | None = None) -> list[Any]:
    """Eje con abscisado (K0+000), perfil longitudinal y secciones transversales sobre un MDT (H52).
    - axis: archivo con UNA línea (DXF, GPKG, SHP o GeoJSON; si hay varias, error que las nombra), WKT LINESTRING o
      lista de vértices [[x, y], ...]. La Z del eje se ignora. En el CRS del MDT (un archivo sin CRS se asume y se avisa).
    - Abscisa = start_station_m + distancia a lo largo del eje en el sentido digitalizado (reverse=True lo invierte).
    - Secciones en las abscisas múltiplos de interval_m (K0+020, K0+040…, aunque el inicio no sea redondo), en el inicio,
      en el fin y, con at_vertices, en los vértices del eje que giran al menos vertex_min_deflection_deg (5°; con 0, en
      todos): los puntos singulares (PI), no los vértices densos de una curva exportada como polilínea.
      Perpendiculares a la tangente; en un vértice, a la bisectriz de los dos tramos. Convención (la de Civil 3D):
      desplazamiento NEGATIVO a la izquierda y positivo a la derecha, mirando en el sentido del abscisado.
    - Muestras de -left_m a +right_m cada step_m (por defecto 0,5 × celda), con el mismo bilineal que extract_profile;
      fuera del dato, sin cota. Confianza por muestra: la distancia al dato de *_confianza.tif, si existe.
    - interval_m, left_m y right_m por defecto (20 m) son valores de la herramienta, no de una norma: ponlos según el
      proyecto. vertical_exaggeration solo afecta al dibujo de las secciones en el DXF.
    Salidas: perfil longitudinal (CSV y PNG, con las abscisas de las secciones); con output_formats (por defecto los
    tres): CSV de muestras y resumen por sección; GPKG con capas eje, secciones y abscisas; DXF con la planta (EJE,
    SECCION_PLANTA, ABSCISA_TEXTO) y las secciones en una cuadrícula de hojas (SECCION_PERFIL, con su abscisa, la marca
    del eje y su origen), cabecera métrica. El resultado avisa de las secciones que se cruzan dentro de su ancho.
    Rasante, áreas y volúmenes (H52 paso 2; sin grade_line no cambia nada):
    - grade_line: PIV [[abscisa_m, cota], …] o [[abscisa_m, cota, Lv_m], …], o CSV (abscisa_m, cota, lv_m opcional).
      Pendiente recta entre PIV; con Lv > 0, curva vertical parabólica simétrica (PCV = PIV − Lv/2, PTV = PIV + Lv/2).
      Debe cubrir el eje; sin Lv en el primer ni en el último PIV; curvas sin solaparse. Solo con grade_line, la rasante
      va en el perfil y en las secciones.
    - template: sección típica simétrica, con las cuatro claves obligatorias y sin valores por defecto: half_width_m
      (semiancho de la corona), crossfall_pct (bombeo hacia abajo desde el eje), cut_slope_h y fill_slope_h (taludes en
      H:V, horizontal por 1 de vertical). La rasante es la cota del eje de la corona. El talud de cada lado lo decide el
      terreno en el borde de la corona (por encima o igual: corte); el chaflán es la PRIMERA intersección hacia afuera.
    - Áreas de corte y relleno exactas entre chaflanes (terreno lineal entre muestras) y volumen por áreas extremas,
      (A_i + A_{i+1})/2·Δs, con acumulados y sin factores. Una sección con el chaflán fuera del ancho o con un hueco sin
      dato es un error, salvo allow_partial (se excluye y sus tramos quedan sin volumen).
    - Incertidumbre (con template; reglas de H51): sigma_z_m (cota conservadora) o accuracy_json del MDT
      (accuracy_cover, correlation_length_m). Áreas linealizadas; la rasante y la sección típica son exactas.
    Salidas nuevas: *_areas.csv, *_volumenes.csv, rasante en el perfil, capa chaflanes del GPKG y SECCION_DISENO con el
    rótulo de áreas en el DXF.
    K y pendientes de la rasante (H52 paso 3; se informan, no se comparan con el Manual del INVÍAS, pendiente para H64):
    - Pendientes g en %, positivas en subida en el sentido del abscisado. Por PIV interior, en grade_line.piv: A = g₂ − g₁
      (a_pct; A < 0 convexa o cresta, A > 0 cóncava o columpio), tipo (también «quiebre sin curva vertical» con Lv = 0 y
      «sin cambio de pendiente» con A = 0), K = Lv/|A| en m por % (0 en un quiebre, null con A = 0), externa
      E = |A|·Lv/800, cotas del PCV y del PTV, y punto alto o bajo (solo si está dentro de la curva; si no, null).
    - grade_line.tangentes: tramos de pendiente constante, de PTV a PCV, con longitud, pendiente y cotas.
    - *_rasante.csv (siempre con grade_line): tangentes y PIV en orden de abscisa, toda la rasante dada, con en_eje.
    - Perfil: columna pendiente_rasante_pct (derivada analítica; en un PIV sin curva, la del tramo que empieza ahí). PNG:
      A, K y Lv sobre cada curva, la pendiente de cada tangente y el punto alto o bajo.
    - Avisos, no errores: un quiebre sin curva vertical y una curva con A = 0."""
    params = dict(locals())
    started = time.time()
    from . import sections as sec
    from . import design as dsg
    from . import uncertainty as unc_mod
    r = resolve_input(raster)
    terrain.require_projected_raster(r, allow_unknown_crs)
    fmts = ["csv", "gpkg", "dxf"] if output_formats is None else list(output_formats)
    for name, v in (("interval_m", interval_m), ("label_height_m", label_height_m),
                    ("vertical_exaggeration", vertical_exaggeration)):
        if not (v > 0 and math.isfinite(v)):
            raise ToolError(f"{name} debe ser > 0.")
    if not (left_m >= 0 and right_m >= 0 and left_m + right_m > 0):
        raise ToolError("left_m y right_m deben ser >= 0, y al menos uno > 0.")
    if step_m is not None and not step_m > 0:
        raise ToolError("step_m debe ser > 0.")
    if not (0 <= vertex_min_deflection_deg <= 180):
        raise ToolError("vertex_min_deflection_deg debe estar entre 0 y 180 (grados).")
    if set(fmts) - {"csv", "gpkg", "dxf"}:
        raise ToolError("output_formats admite csv, gpkg y dxf.")
    if template is not None and grade_line is None:
        raise ToolError("template necesita grade_line: la sección típica se cuelga de la rasante (cota del eje de la corona).")
    sigma_given = sigma_z_m is not None or accuracy_json is not None
    if sigma_given and template is None:
        raise ToolError("sigma_z_m o accuracy_json necesitan template: la incertidumbre es la de las áreas y los volúmenes.")
    tpl = dsg.check_template(template) if template is not None else None
    unc_warns: list[str] = []
    src = unc_mod.source("superficie", sigma_z_m, resolve_input(accuracy_json) if accuracy_json else None,
                         accuracy_cover, r, unc_warns)
    L = unc_mod.check_length(correlation_length_m, [src] if src is not None else [])
    axis_in =str(resolve_input(axis)) if isinstance(axis, str) and Path(axis).suffix and Path(axis).exists() else axis
    with rasterio.open(r) as ds:
        dtm_crs = ds.crs.to_wkt() if ds.crs else None
    v, warns = sec.load_axis(axis_in, dtm_crs)
    c = sec.compute(r, v, interval_m, left_m, right_m, step_m, start_station_m, at_vertices, reverse,
                    label_decimal_sep, vertex_min_deflection_deg)
    dz = None
    if grade_line is not None:
        gl = str(resolve_input(grade_line)) if isinstance(grade_line, str) else grade_line
        grade = dsg.load_grade(gl, c["axis"].st0, c["axis"].st0 + c["axis"].length)
        dz = dsg.apply(c, grade, tpl, allow_partial)
    outputs: list[Path] = []
    prof_csv = new_output(r, "perfil_eje", ".csv")
    sec.write_profile(c, prof_csv, dz)
    png = sec.render_profile(c, sibling_output(prof_csv, "", ".png"),
                             f"Perfil del eje sobre {r.name} · L = {c['axis'].length:.2f} m", label_decimal_sep, dz)
    outputs += [prof_csv, png]
    sheet = sec.sheet_layout(c, vertical_exaggeration, label_height_m, dz)
    files: dict[str, str] = {"profile_csv": str(prof_csv), "profile_png": str(png)}
    design_res: dict[str, Any] = {}
    if dz is not None:
        design_res = _design_result(c, dz, r, src, L, unc_warns, files, outputs)
    if "csv" in fmts:
        sc = new_output(r, "secciones", ".csv")
        summ = sibling_output(sc, "resumen", ".csv")
        sec.write_csv(c, sc, summ, sheet, dz)
        outputs += [sc, summ]
        files.update(sections_csv=str(sc), summary_csv=str(summ))
    if "gpkg" in fmts:
        gp = new_output(r, "secciones", ".gpkg")
        sec.write_gpkg(c, gp, interval_m, dz)
        outputs.append(gp)
        files["gpkg"] = str(gp)
    dxf_info = {}
    if "dxf" in fmts:
        dx = new_output(r, "secciones", ".dxf")
        dxf_info = sec.write_dxf(c, dx, sheet, vertical_exaggeration, label_height_m, dz)
        outputs.append(dx)
        files["dxf"] = str(dx)
    stats = sec._section_stats(c)
    z = c["z"]
    nd_total = int((~np.isfinite(z)).sum())
    ax = c["axis"]
    if c["crossing_pairs"]:
        warns.append(f"{len(c['crossing_pairs'])} pares de secciones se cruzan dentro de su ancho "
                     f"({int((c['crosses'] > 0).sum())} secciones; campo cruza del GPKG): el eje gira más de lo que permite "
                     "el ancho. Reduce left_m o right_m en la curva, o aumenta interval_m.")
    empty = sum(st["no_data"] == st["samples"] for st in stats)
    partial = sum(0 < st["no_data"] < st["samples"] for st in stats)
    if empty or partial:
        warns.append(f"{partial} secciones parciales y {empty} vacías: el eje o sus secciones salen del MDT o cruzan "
                     "zonas sin dato.")
    fw = [st["frac_within_1_cell"] for st in stats if st["frac_within_1_cell"] is not None]
    result = {
        **files, "sections": len(c["s"]), "axis_length_m": round(ax.length, 4),
        "station_start_m": round(ax.st0, 4), "station_end_m": round(ax.st0 + ax.length, 4),
        "station_start": c["labels"][0], "station_end": c["labels"][-1],
        "interval_m": interval_m, "left_m": left_m, "right_m": right_m, "step_m": c["step"],
        "samples": int(z.size), "samples_no_data": nd_total, "sections_empty": int(empty), "sections_partial": int(partial),
        "fraction_measured": round(float(np.isfinite(z).mean()), 4),
        "fraction_within_1_cell": round(float(np.mean(fw)), 4) if fw else None,
        "crossing_pairs": len(c["crossing_pairs"]), "crossing_sections": int((c["crosses"] > 0).sum()),
        "profile_samples": int(len(c["profile"]["s"])), "confidence_raster": c["conf_file"],
        "side_convention": "desplazamiento negativo a la izquierda, positivo a la derecha (sentido del abscisado)",
        "reverse": reverse, "vertex_min_deflection_deg": vertex_min_deflection_deg,
        "vertex_sections": int(sum("vertice" in k for k in c["kind"])), "vertical_exaggeration": vertical_exaggeration, **({"dxf": files["dxf"], **dxf_info} if dxf_info else {}),
        "warnings": warns,
    }
    if dz is not None:
        warns.extend(design_res.pop("_warnings", []))
        result.update(design_res)
    ins = [r] + ([Path(axis_in)] if isinstance(axis_in, str) and Path(axis_in).exists() else [])
    ins += [resolve_input(x) for x in (grade_line if isinstance(grade_line, str) else None, accuracy_json) if x]
    log_job("cross_sections", params, ins, outputs, result=result, started=started)
    return [Image(path=png), json.dumps(result, ensure_ascii=False)]


def _design_result(c: dict, dz: dict, r: Path, src, L, unc_warns: list[str], files: dict, outputs: list) -> dict:
    """H52 paso 2: CSV de áreas y de volúmenes, totales, secciones excluidas e incertidumbre. H52 paso 3: tangentes,
    CSV de la rasante y avisos."""
    from . import design as dsg
    from . import sections as sec
    g = dz["grade"]
    res: dict[str, Any] = {"grade_line": {"piv": g.summary(),
                                          "convencion": "rasante = cota del eje de la corona; curvas verticales "
                                                        "parabólicas simétricas"}}
    # H52 paso 3: tangentes, CSV de la rasante y avisos (se informan K, pendientes y longitudes; no se comparan con norma).
    def lab(st: float) -> str:
        return sec.station_text(st, c["interval"], c["n_dec"], c["sep"])
    st_a, st_b = c["axis"].st0, c["axis"].st0 + c["axis"].length
    res["grade_line"]["tangentes"] = g.tangents()
    res["grade_line"]["convencion_k"] = (
        "pendientes g en %, positivas en subida en el sentido del abscisado; A = g2 − g1 (A < 0 convexa o cresta, A > 0 "
        "cóncava o columpio); K = Lv/|A| en m por %; externa E = |A|·Lv/800 (m); punto alto o bajo en "
        "t = −g1·Lv/(g2 − g1) desde el PCV, solo con Lv > 0, A ≠ 0 y 0 ≤ t ≤ Lv; tangentes de PTV a PCV")
    res["grade_line"]["norma"] = ("la herramienta informa K, pendientes y longitudes; no las compara con el Manual del "
                                  "INVÍAS (pendiente, H64)")
    gc = new_output(r, "rasante", ".csv")
    dsg.write_grade_csv(g, gc, lab, st_a, st_b)
    outputs.append(gc)
    res["grade_csv"] = str(gc)
    warns: list[str] = dsg.grade_warnings(g, lab, c["sep"])
    if dz["template"] is None:
        res["grade_line"]["nota"] = "sin template: solo la rasante, sin áreas ni volúmenes"
        if warns:
            res["_warnings"] = warns
        return res
    secs = dz["sections"]
    unc_block: Any = "sin incertidumbre: no se dio sigma_z ni accuracy_json"
    seg_u = None
    if src is not None:
        wr = dsg.weight_rasters(c, dz, r)
        unc_block, seg_u = dsg.uncertainty(c, dz, wr, [src], L, unc_warns)
    ac = new_output(r, "secciones_areas", ".csv")
    dsg.write_areas(c, dz, ac)
    vc = new_output(r, "secciones_volumenes", ".csv")
    dsg.write_volumes(c, dz, vc, seg_u)
    outputs += [ac, vc]
    files.update(areas_csv=str(ac), volumes_csv=str(vc))
    excl = [{"abscisa": c["labels"][i], "abscisa_m": round(float(c["station"][i]), 4), "motivo": secs[i]["why"]}
            for i in dz["incomplete"]]
    no_vol = [f"{c['labels'][i]} – {c['labels'][i + 1]}" for i in range(len(dz["seg_ok"])) if not dz["seg_ok"][i]]
    if excl:
        warns.append(f"{len(excl)} secciones incompletas excluidas (allow_partial) y {len(no_vol)} tramos sin volumen: "
                     "el volumen total no los incluye.")
    vc_tot, vf_tot = float(dz["v_cut"].sum()), float(dz["v_fill"].sum())
    res.update({
        "areas_csv": str(ac), "volumes_csv": str(vc), "template": dz["template"],
        "volumes": {"cut_m3": round(vc_tot, 6), "fill_m3": round(vf_tot, 6), "net_m3": round(vc_tot - vf_tot, 6),
                    "metodo": "áreas extremas, (A_i + A_{i+1})/2·Δs; sin factores de esponjamiento ni compactación"},
        "sections_complete": len(secs) - len(excl), "sections_incomplete": len(excl),
        "sections_excluded": excl, "segments_without_volume": no_vol, "incertidumbre": unc_block,
        "_warnings": warns,
    })
    return res


@tool()
def check_accuracy(dtm: str, checkpoints_csv: str, points_crs: str, accuracy_class_cm: float,
                   rmsev2_cm: float | Literal["desconocido"] | None = None, confidence: str | None = "auto",
                   dtm_crs: str | None = None,
                   exclude_ids: dict[str, str] | None = None) -> dict[str, Any]:
    """Exactitud vertical ABSOLUTA de un MDT contra puntos de chequeo GNSS independientes, según ASPRS
    Positional Accuracy Standards, 2.ª ed. (2023). Es exactitud, no concordancia.
    - checkpoints_csv: columnas id, X/E, Y/N, Z, cobertura (NVA = terreno abierto, VVA = vegetación),
      sigma_z opcional y fuera_de_norma opcional (el topógrafo marca los puntos que no cumplen la §7.12). points_crs: CRS de los puntos con su VERTICAL declarado (compuesto, p. ej.
      «EPSG:9377+11513» para MAGNA-SIRGAS 2018 / Origen Nacional + COLGVD2023). Si el MDT no declara su
      vertical, indícalo en dtm_crs. Nunca se supone el tipo de altura; sin la rejilla del geoide se detiene (H17).
    - accuracy_class_cm: clase objetivo X (RMSEV en cm). rmsev2_cm (OBLIGATORIO): error vertical del
      levantamiento de los puntos (informe del topógrafo); RMSEV = √(RMSEV1² + RMSEV2²) (§7.11.4). Solo si
      no consta, decláralo explícitamente como "desconocido": se informa RMSEV1, la NVA queda «no
      certificable» y no se emite la frase de cumplimiento (nunca se supone un valor).
    - Cota del MDT por interpolación bilineal; por punto: celda medida / interpolada / tin_inestable
      (con *_confianza.tif; «auto» lo busca junto al MDT) y pendiente local (plano en 5 m). La estadística
      PRINCIPAL usa todos los puntos salvo los que marca el topógrafo (la §7.12 es diseño del levantamiento);
      una pendiente > 10 % según el MDT evaluado solo da un AVISO y una estadística secundaria informativa
      (excluir por ella sería optimista: un artefacto del MDT crea pendiente justo donde está el error).
    - NVA: aprobado o rechazado frente a X; VVA: «tal como resulta» (§7.4). Sesgo si |error medio| ≥ 25 % de X;
      errores groseros si |e| > 3·X (§7.2): se LISTAN y nunca se eliminan solos. Para excluir alguno,
      exclude_ids = {"id": "motivo"} (motivo obligatorio; queda en el informe). Con menos de 30 puntos en NVA
      o VVA se usa la frase especial de la §7.15.1 (§7.13).
    Entrega JSON, CSV por punto e informe de texto con la frase de la §7.15.1.
    - Marco vertical, siempre declarado: el resultado lleva marco_vertical (MDT, puntos, marco de la comparación, que es
      el del MDT, y la operación de PROJ o null) y el informe, la línea «Marco vertical: …»; con puntos transformados, una
      línea con la operación. Si el MDT o los puntos están en COLGVD2023, además modelo_alturas (metadatos de
      QGeoidCOL2023; no entra en RMSEV) y la línea de atribución CC BY 4.0.
    - Con un cambio de tipo de altura, cada punto debe caer dentro del área de uso de la operación de PROJ (fuera, PROJ
      deja Z sin convertir y saldría como error grosero falso): si alguno queda fuera, se detiene y lista sus id para
      quitarlos del CSV; no se excluyen solos."""
    params = dict(locals())
    started = time.time()
    from . import accuracy
    d = resolve_input(dtm)
    c = resolve_input(checkpoints_csv)
    conf = None
    if confidence == "auto":
        cand = d.with_name(d.stem + "_confianza.tif")
        conf = cand if cand.exists() else None
    elif confidence:
        conf = resolve_input(confidence)
    if rmsev2_cm is None:
        accuracy.evaluate([], accuracy_class_cm, None)   # ToolError con la explicación
    with rasterio.open(d) as ds:
        raster_crs = ds.crs
    dst = dtm_crs or (raster_crs.to_wkt() if raster_crs else None)
    if dst is None:
        raise ToolError("El MDT no tiene CRS. Declara dtm_crs (con su vertical).")
    pts = accuracy.read_checkpoints(c)
    tinfo = accuracy.transform_points(pts, points_crs, dst)
    accuracy.sample_dtm(pts, d, conf)
    res = accuracy.evaluate(pts, accuracy_class_cm, rmsev2_cm, exclude_ids)
    res.update({"mdt": str(d), "confianza": str(conf) if conf else None, "puntos": str(c), "transformacion": tinfo})
    if vertical.in_colgvd2023(points_crs) or vertical.in_colgvd2023(dst):
        res["modelo_alturas"] = vertical.modelo_alturas()   # H62: solo metadatos; la estadística ya está hecha
    mdt_frame = vertical.vertical_frame(dst)   # H62 paso 2: el marco vertical, siempre declarado
    res["marco_vertical"] = {"mdt": mdt_frame, "puntos": vertical.vertical_frame(points_crs), "comparacion": dict(mdt_frame),
                             "puntos_crs": tinfo["src"],
                             "operacion": vertical.operation_description(points_crs, dst) if tinfo.get("transformed") else None}
    base = new_output(d, "exactitud", ".json").with_suffix("")
    files = accuracy.write_outputs(pts, res, base)
    res["archivos"] = files
    log_job("check_accuracy", params, [d, c], [Path(f) for f in files.values()], result=res, started=started)
    return res


@tool()
def compute_volume(surface: str, base_elevation: float | None = None, base_surface: str | None = None,
                   polygon_wkt: str | None = None, allow_partial: bool = False,
                   fill_nodata: bool = False, allow_unknown_crs: bool = False,
                   sigma_z_m: float | None = None, sigma_z_base_m: float | None = None,
                   accuracy_json: str | None = None, accuracy_json_base: str | None = None,
                   accuracy_cover: Literal["NVA", "VVA"] = "NVA",
                   correlation_length_m: float | None = None,
                   base_perimeter: Literal["tin", "plano"] | None = None,
                   perimeter_step_m: float | None = None) -> dict[str, Any]:
    """Volúmenes de corte y relleno de una superficie (MDT/MDS) respecto a una cota fija
    o a otra superficie (p. ej. terreno original), opcionalmente dentro de un polígono WKT.
    Útil para acopios, explanaciones y movimientos de tierra.
    Acopio sin levantamiento previo (H68): base_perimeter='tin' o 'plano' toma la base del pie del acopio, polygon_wkt
    (un POLYGON sin agujeros; exige polygon_wkt y excluye base_elevation y base_surface). El perímetro se densifica cada
    perimeter_step_m (por defecto, la celda), conservando sus vértices; la cota de cada muestra es la bilineal de
    check_accuracy, y una muestra sin dato es un error. 'tin': triangulación restringida del perímetro (sigue la forma del
    polígono, también cóncavo); 'plano': plano por mínimos cuadrados de las muestras. Celdas del borde con el centro fuera:
    con 'plano', el plano; con 'tin', la cota del perímetro en su punto más cercano. El resultado (base_perimetro) da las
    muestras, la cota mínima, media y máxima, la pendiente y el azimut del plano, el RMS del perímetro respecto a su plano y
    la caída media hacia fuera (δ = 2 celdas; 0 en un plano). LA BASE ES UNA HIPÓTESIS, NO UNA MEDIDA: dibuja el pie con
    margen fuera del material (un perímetro justo en el pie ya pierde ~2,6 %). Avisos (umbrales de la DT): caída media
    > 0,25 m/m (perímetro por el flanco) y relleno > 1 % del corte. Incertidumbre: el sesgo común se cancela; parte aleatoria
    de la superficie más u_base = A·σ_r, en cuadratura (sigma_z_m se trata como aleatoria; sigma_z_base_m y
    accuracy_json_base no se admiten). Salidas: *_base_perimetro.tif y *_perimetro.gpkg (muestras 3D).
    Cobertura: las celdas sin dato (huecos enmascarados del MDT, base que no cubre, polígono fuera
    del ráster) no tienen volumen. Si dejan sin datos más del 1 % del área de cálculo (el polígono
    o, sin él, la huella de datos de la superficie con sus huecos interiores), falla en vez de subestimar el volumen: usa un polígono dentro del
    área con datos, fill_nodata=True (interpola antes los huecos y lo declara) o allow_partial=True
    (volumen parcial, declarado). El resultado informa coverage (área, sin dato, cobertura_pct).
    Con polígono (H50), cada celda del borde cuenta por la fracción de su área dentro del polígono, en el volumen
    y en la cobertura; coverage informa aoi_area_m2 (área exacta del polígono) y aoi_area_ponderada_m2 (la suma
    de las fracciones de las celdas del ráster; menor si el polígono sale del ráster).
    Incertidumbre (H51; sin σ no cambia nada y incertidumbre = «sin incertidumbre»):
    - sigma_z_m: σ vertical total de la superficie (p. ej. su RMSEV). Cota conservadora, todo correlacionado: u = A·σz.
    - accuracy_json: el JSON de check_accuracy (bloque accuracy_cover, NVA por defecto): u_b = √(ME² + SD²/n) sistemática
      y σ_r = SD aleatoria. correlation_length_m (L, solo con JSON) aplica a la parte aleatoria una correlación esférica de
      alcance L; sin L, se toma totalmente correlacionada. Se informan también las cotas L = 0 y L = ∞.
    - Con base_surface, da también la σ de la base (sigma_z_base_m o accuracy_json_base; 0 si es de diseño). Con
      base_elevation la base es exacta. Una sola fuente por superficie.
    - Entrega u (k = 1) y U95 = 1,96·u del corte, el relleno y el neto, y la zona ambigua (|d| < 1,96·σ_celda); con
      base_perimeter no hay zona ambigua (la base no tiene σ propia por celda: su error es común a toda la base)."""
    params = dict(locals())
    if base_perimeter is None and perimeter_step_m is None:
        # H68: sin base del perímetro, el registro queda igual que antes (sin las dos claves nuevas)
        params.pop("base_perimeter")
        params.pop("perimeter_step_m")
    started = time.time()
    s = resolve_input(surface)
    terrain.require_projected_raster(s, allow_unknown_crs)
    if base_perimeter is not None or perimeter_step_m is not None:
        return _volume_perimeter(params, started, s, polygon_wkt, base_elevation, base_surface, base_perimeter,
                                 perimeter_step_m, allow_partial, fill_nodata, sigma_z_m, sigma_z_base_m, accuracy_json,
                                 accuracy_json_base, accuracy_cover, correlation_length_m)
    b = resolve_input(base_surface) if base_surface else None
    if b:
        terrain.require_same_crs(s, b, allow_unknown_crs)
    unc = _volume_sources(s, b, sigma_z_m, sigma_z_base_m, accuracy_json, accuracy_json_base, accuracy_cover,
                          correlation_length_m)
    result = terrain.volume(s, base_elevation, b, polygon_wkt, allow_partial, fill_nodata, unc=unc)
    ins = [s] + ([b] if b else []) + [resolve_input(j) for j in (accuracy_json, accuracy_json_base) if j]
    log_job("compute_volume", params, ins, [], result=result, started=started)
    return result


def _volume_perimeter(params, started, s: Path, polygon_wkt, base_elevation, base_surface, base_perimeter, step,
                      allow_partial, fill_nodata, sigma_z_m, sigma_z_base_m, accuracy_json, accuracy_json_base,
                      accuracy_cover, correlation_length_m) -> dict[str, Any]:
    """H68: compute_volume con la base tomada del perímetro del acopio."""
    from . import stockpile
    if base_perimeter is None:
        raise ToolError("perimeter_step_m solo se usa con base_perimeter ('tin' o 'plano').")
    if not polygon_wkt:
        raise ToolError("base_perimeter necesita polygon_wkt: el pie del acopio, del que se toma la base.")
    if base_elevation is not None or base_surface is not None:
        raise ToolError("base_perimeter ya define la base: quita base_elevation y base_surface (una sola referencia).")
    if sigma_z_base_m is not None or accuracy_json_base is not None:
        raise ToolError("Con base_perimeter la base sale de la misma superficie: su σ es la de la superficie. Quita "
                        "sigma_z_base_m y accuracy_json_base.")
    if step is not None and not (isinstance(step, (int, float)) and math.isfinite(step) and step > 0):
        raise ToolError("perimeter_step_m debe ser > 0.")
    unc = _volume_sources(s, None, sigma_z_m, None, accuracy_json, None, accuracy_cover, correlation_length_m)
    built = stockpile.build(s, polygon_wkt, base_perimeter, step)
    result = terrain.volume(s, None, None, polygon_wkt, allow_partial, fill_nodata, unc=unc, perimeter=built)
    tif = new_output(s, "base_perimetro", ".tif")
    gpkg = new_output(s, "perimetro", ".gpkg")
    with rasterio.open(s) as ds:
        crs_wkt = ds.crs.to_wkt() if ds.crs else None
    stockpile.write_products(built, tif, gpkg, crs_wkt)
    result["base_raster"], result["perimeter_vector"] = str(tif), str(gpkg)
    ins = [s] + ([resolve_input(accuracy_json)] if accuracy_json else [])
    log_job("compute_volume", params, ins, [tif, gpkg], result=result, started=started)
    return result


def _volume_sources(s: Path, b: Path | None, sigma_z_m, sigma_z_base_m, accuracy_json, accuracy_json_base,
                    accuracy_cover, correlation_length_m) -> dict[str, Any] | None:
    """H51: las σ de compute_volume, validadas; None si no se dio ninguna."""
    from . import uncertainty as u
    warns: list[str] = []
    top = u.source("superficie", sigma_z_m, resolve_input(accuracy_json) if accuracy_json else None, accuracy_cover,
                   s, warns)
    base_given = sigma_z_base_m is not None or accuracy_json_base is not None
    if b is None and base_given:
        raise ToolError("Con base_elevation la base es una cota fija y exacta: quita sigma_z_base_m y accuracy_json_base.")
    base = (u.source("base", sigma_z_base_m, resolve_input(accuracy_json_base) if accuracy_json_base else None,
                     accuracy_cover, b, warns, "sigma_z_base_m", "accuracy_json_base") if b is not None else None)
    if b is not None:
        u.require_pair(top, base, "superficie", "base", "sigma_z_m o accuracy_json", "sigma_z_base_m o accuracy_json_base")
    sources = [x for x in (top, base) if x is not None]
    if not sources:
        if correlation_length_m is not None:
            u.check_length(correlation_length_m, sources)
        return None
    return {"sources": sources, "L": u.check_length(correlation_length_m, sources), "warnings": warns}


@tool(structured_output=False)
def compare_surfaces(surface_new: str, surface_old: str, threshold: float | Literal["lod95", "lod95_estable"] = 0.0,
                     allow_unknown_crs: bool = False,
                     sigma_z_new_m: float | None = None, sigma_z_old_m: float | None = None,
                     accuracy_json_new: str | None = None, accuracy_json_old: str | None = None,
                     accuracy_cover: Literal["NVA", "VVA"] = "NVA",
                     correlation_length_m: float | None = None,
                     registration_json: str | None = None) -> list[Any]:
    """Diferencia entre dos superficies (nueva - antigua): mapa de cambios GeoTIFF, estadísticas,
    volúmenes ganados/perdidos e imagen. threshold es el nivel de detección: la DoD se entrega completa,
    las celdas con |cambio| >= threshold se marcan en *_significativo.tif y solo ellas cuentan en los
    volúmenes; las estadísticas (cambio medio, RMSE, subida/bajada máximas) usan todas las celdas comunes.
    Incertidumbre (H51; sin σ no cambia nada): σ de cada superficie con sigma_z_*_m (cota conservadora) o con el JSON de
    check_accuracy (accuracy_json_*, bloque accuracy_cover; correlation_length_m como en compute_volume); hay que dar las
    dos. LoD95 = 1,96·√(σ²_nueva + σ²_antigua) por celda. threshold="lod95" lo usa como umbral; con un umbral numérico
    se respeta y se informa lod95_m al lado. Entrega u y U95 = 1,96·u de la ganancia, la pérdida y el neto, sobre las
    celdas significativas (sin el sesgo que introduce el propio umbral).
    Tras register_surfaces (H69): registration_json es el *_registro.json; surface_new tiene que ser su *_alineada.tif y
    surface_old la antigua del registro (se comprueba por sha256; si no, error). threshold="lod95_estable" usa entonces
    su lod95_estable_m (P95 de |r| en las zonas estables), y el resultado incluye el registro."""
    params = dict(locals())
    if registration_json is None:
        params.pop("registration_json")             # H69: sin registro, el registro de jobs.jsonl queda como antes
    started = time.time()
    a, b = resolve_input(surface_new), resolve_input(surface_old)
    terrain.require_same_crs(a, b, allow_unknown_crs)
    reg = None
    if registration_json is not None:
        from . import registration
        reg = registration.check_registration(resolve_input(registration_json), a, b)
        if threshold == "lod95_estable":
            threshold = reg["lod95_estable_m"]
            reg["umbral"] = "lod95_estable"
    elif threshold == "lod95_estable":
        raise ToolError("threshold=\"lod95_estable\" necesita registration_json (el *_registro.json de register_surfaces).")
    from . import uncertainty as u
    warns: list[str] = []
    jn = resolve_input(accuracy_json_new) if accuracy_json_new else None
    jo = resolve_input(accuracy_json_old) if accuracy_json_old else None
    sn = u.source("superficie nueva", sigma_z_new_m, jn, accuracy_cover, a, warns, "sigma_z_new_m", "accuracy_json_new")
    so = u.source("superficie antigua", sigma_z_old_m, jo, accuracy_cover, b, warns, "sigma_z_old_m", "accuracy_json_old")
    u.require_pair(sn, so, "superficie nueva", "superficie antigua", "sigma_z_new_m o accuracy_json_new",
                   "sigma_z_old_m o accuracy_json_old")
    srcs = [x for x in (sn, so) if x is not None]
    L = u.check_length(correlation_length_m, srcs)
    if threshold == "lod95" and not srcs:
        raise ToolError("threshold=\"lod95\" necesita la σ de las dos superficies: sigma_z_new_m/accuracy_json_new y "
                        "sigma_z_old_m/accuracy_json_old.")
    unc = {"new": sn, "old": so, "L": L, "warnings": warns} if srcs else None
    out = new_output(a, "diferencia", ".tif")
    res = terrain.difference(a, b, out, threshold, unc=unc)
    png = render.render_raster(out, sibling_output(out, "", ".png"), hillshade=False, diverging=True)
    res["plot"] = str(png)
    if reg is not None:
        res["registro"] = reg
    outs = [out, png] + ([Path(res["significance_raster"])] if res.get("significance_raster") else [])
    ins = [a, b] + [j for j in (jn, jo) if j] + ([resolve_input(registration_json)] if registration_json else [])
    log_job("compare_surfaces", params, ins, outs, result=res, started=started)
    return [Image(path=png), json.dumps(res, ensure_ascii=False)]


@tool()
def terrain_derivatives(dtm: str, products: list[str] | None = None, slope_units: Literal["pct", "deg"] = "pct",
                        slope_classes: list[float] | None = None, polygon_wkt: str | None = None,
                        analysis_cell_m: float | None = None, sigma_z_m: float | None = None,
                        accuracy_json: str | None = None, hillshade_azimuth: float = 315.0,
                        hillshade_altitude: float = 45.0, allow_unknown_crs: bool = False) -> dict[str, Any]:
    """Derivadas del MDT (H61 paso 1): pendiente, orientación y sombreado, clases de pendiente con su área y el suelo de ruido.
    - products: lista de "pendiente", "orientacion" y "sombreado" (por defecto, las tres).
    - Algoritmo: gdal.DEMProcessing con Horn, sin computeEdges: el borde y las celdas con algún vecino sin dato quedan sin
      dato. El resultado es el de gdaldem al bit. slope_units: "pct" o "deg".
    - Orientación (convención de gdaldem): azimut de la máxima pendiente DESCENDENTE, desde el norte, horario, en [0, 360);
      un plano que sube hacia el este da 270°. Con pendiente por debajo del umbral de llano (el P95 del suelo de ruido si hay
      σ; 0 si no), orientación indefinida (sin dato).
    - Suelo de ruido (sigma_z_m o la σ aleatoria del JSON de check_accuracy): con ruido iid σ, un terreno llano parece
      inclinado: σ_g = 0,433·σ/res, media σ_g·√(π/2), P95 2,448·σ_g (con 3 cm a 0,5 m, un llano sale al 3,3 % de media y P95
      6,4 %). Aviso si un corte de slope_classes queda por debajo del P95. Sin σ, «suelo de ruido desconocido».
    - analysis_cell_m (múltiplo entero de la resolución): el MDT se agrega antes por la media de bloques k×k (un bloque
      incompleto queda sin dato), en una rejilla alineada con la original; baja el suelo de ruido (σ/k, res·k). El área de
      cada clase depende de la resolución: se declara siempre.
    - slope_classes: cortes crecientes > 0 en las unidades pedidas, SIN clases normativas por defecto (las da el usuario
      según su norma o su estudio). Intervalos [0, c₁), [c₁, c₂), …, [cₙ, ∞). Ráster uint8 (0 = sin dato), tabla de área y %
      por clase dentro de polygon_wkt (fracciones de H50) o de la huella con dato, área sin dato aparte, y polígonos en GPKG.
    - Sombreado: gdaldem hillshade (hillshade_azimuth 315°, hillshade_altitude 45°): producto visual, sin valor métrico.
    Salidas en topo_out: *_pendiente.tif, *_orientacion.tif, *_sombreado.tif y, con clases, *_clases_pendiente.tif, .gpkg y .csv."""
    params = dict(locals())
    started = time.time()
    from scipy import ndimage
    from . import derivatives as dv
    from . import uncertainty as unc_mod
    p = resolve_input(dtm)
    terrain.require_projected_raster(p, allow_unknown_crs)
    prods = list(dv.PRODUCTS) if products is None else list(products)
    bad = [x for x in prods if x not in dv.PRODUCTS]
    if bad or not prods:
        raise ToolError(f"products debe ser una lista con {dv.PRODUCTS}; no se reconoce {bad}." if bad else
                        "products no puede estar vacía.")
    if slope_units not in dv.UNITS:
        raise ToolError(f"slope_units debe ser uno de {dv.UNITS}.")
    cuts = dv.check_classes(slope_classes, slope_units)
    if polygon_wkt and cuts is None:
        raise ToolError("polygon_wkt solo se usa para la tabla de clases: indica también slope_classes.")
    for name, v in (("hillshade_azimuth", hillshade_azimuth), ("hillshade_altitude", hillshade_altitude)):
        if not math.isfinite(v):
            raise ToolError(f"{name} debe ser un número finito.")
    if not 0 <= hillshade_altitude <= 90:
        raise ToolError("hillshade_altitude debe estar entre 0 y 90°.")
    warns: list[str] = []
    src = unc_mod.source("superficie", sigma_z_m, resolve_input(accuracy_json) if accuracy_json else None, "NVA", p, warns)
    sigma = None if src is None else (src.sigma_z if src.kind == "sigma_z" else src.sigma_r)
    with rasterio.open(p) as ds:
        res0 = abs(ds.transform.a)
        if abs(abs(ds.transform.e) - res0) > 1e-9 * res0:
            raise ToolError("El MDT debe tener celdas cuadradas.")
    k = 1
    if analysis_cell_m is not None:
        q = analysis_cell_m / res0
        if not (math.isfinite(q) and q >= 1 and abs(q - round(q)) <= 1e-9 * q):
            raise ToolError(f"analysis_cell_m ({analysis_cell_m:g}) debe ser un múltiplo entero de la resolución ({res0:g} m).")
        k = int(round(q))
    tmp: list[Path] = []
    base = p
    if k > 1:
        base = new_output(p, f"_agregado_{k}", ".tif")
        tmp.append(base)
        dv.aggregate(p, k, base)
    res = res0 * k
    noise = dv.noise_floor(None if sigma is None else sigma / k, res, slope_units)
    if noise is not None:
        noise["sigma_fuente"] = src.info.get("fuente")
        noise["sigma_original_m"] = sigma
        noise["agregacion_k"] = k
    outs: list[Path] = []
    result: dict[str, Any] = {"algoritmo": "gdal.DEMProcessing, Horn, sin computeEdges (borde y vecinos sin dato: sin dato)",
                              "resolucion_original_m": res0, "resolucion_analisis_m": res, "agregacion_k": k,
                              "unidades_pendiente": slope_units, "suelo_ruido": noise or dv.NO_NOISE}
    try:
        need_slope = "pendiente" in prods or cuts is not None or ("orientacion" in prods and noise is not None)
        slope_p = None
        if need_slope:
            slope_p = new_output(p, "pendiente", ".tif")
            dv.dem(base, slope_p, "slope", slope_units)
            if "pendiente" in prods:
                outs.append(slope_p)
            else:
                tmp.append(slope_p)
        if "orientacion" in prods:
            asp = new_output(p, "orientacion", ".tif")
            dv.dem(base, asp, "aspect")
            flat = noise["p95_llano"] if noise is not None else 0.0
            if noise is not None:
                a, _, nod = dv.read(asp)
                s, _, snod = dv.read(slope_p)
                with rasterio.open(asp, "r+") as d:
                    d.write(np.where((s < flat) & (s != snod), nod, a).astype(a.dtype), 1)
            result["orientacion"] = {"convencion": dv.ASPECT_CONV, "umbral_llano": flat,
                                     "indefinida": "pendiente por debajo del umbral de llano: sin dato"}
            outs.append(asp)
        if "sombreado" in prods:
            hs = new_output(p, "sombreado", ".tif")
            dv.dem(base, hs, "hillshade", azimuth=hillshade_azimuth, altitude=hillshade_altitude)
            result["sombreado"] = {"azimut_deg": hillshade_azimuth, "altura_deg": hillshade_altitude,
                                   "rotulo": dv.HILLSHADE_LABEL}
            outs.append(hs)
        z, T, znod = dv.read(base)
        zvalid = np.isfinite(z) if znod is None else (z != znod) & np.isfinite(z)
        if slope_p is not None:
            s, T, snod = dv.read(slope_p)
            sv = (s != snod) & np.isfinite(s)
            if sv.any():
                vals = s[sv].astype("float64")
                result["pendiente"] = {"media": float(vals.mean()), "mediana": float(np.median(vals)),
                                       "p90": float(np.percentile(vals, 90)), "celdas": int(sv.sum()),
                                       "celdas_sin_dato_en_la_huella": int((zvalid & ~sv).sum())}
            if cuts is not None:
                cls = dv.classify(s.astype("float64"), sv, cuts)
                foot = ndimage.binary_fill_holes(zvalid)
                with rasterio.open(slope_p) as dsw:
                    table = dv.class_table(cls, cuts, T, dsw, polygon_wkt, foot, slope_units)
                    if polygon_wkt:
                        from .terrain import _polygon_weights
                        cls = np.where(_polygon_weights(dsw, polygon_wkt) > 0, cls, 0).astype("uint8")
                ctif = new_output(p, "clases_pendiente", ".tif")
                dv.write_classes(ctif, cls, slope_p)
                gpkg = sibling_output(ctif, "", ".gpkg")
                table["poligonos"] = dv.polygonize(ctif, gpkg, cuts, slope_units)
                csvp = sibling_output(ctif, "", ".csv")
                dv.write_csv(csvp, table)
                table["resolucion_analisis_m"] = res
                result["clases"] = table
                outs += [ctif, gpkg, csvp]
                if noise is not None:
                    low = [c for c in cuts if c < noise["p95_llano"]]
                    if low:
                        warns.append(f"Las clases por debajo de {max(low):g} {slope_units} no se distinguen del ruido a esta "
                                     f"resolución (P95 del suelo de ruido {noise['p95_llano']:.2f} {slope_units} con σ = "
                                     f"{sigma:g} m y {res:g} m): usa analysis_cell_m.")
        if noise is None:
            warns.append(dv.NO_NOISE[0].upper() + dv.NO_NOISE[1:] + ": no se sabe qué pendientes bajas son ruido.")
        result["avisos"] = warns
        result["archivos_salida"] = [str(o) for o in outs]
    finally:
        for t in tmp:
            t.unlink(missing_ok=True)
    log_job("terrain_derivatives", params, [p] + ([resolve_input(accuracy_json)] if accuracy_json else []), outs,
            result=result, started=started)
    return result


@tool()
def spot_heights(dtm: str, spacing_m: float | None = None, polygon_wkt: str | None = None,
                 confidence_raster: str | None = None, max_ground_dist_m: float = 2.0,
                 extreme_radius_m: float | None = None, extreme_min_relief_m: float | None = None,
                 sigma_z_m: float | None = None, decimals: int = 2, label_height_m: float = 2.0,
                 label_decimal_sep: Literal[",", "."] = ",", allow_unknown_crs: bool = False) -> dict[str, Any]:
    """Cotas puntuales del MDT en rejilla y en los puntos característicos (cumbres y fondos), para el plano y Civil 3D (H61
    paso 2). Ninguna cota se rotula donde el MDT es una interpolación lejos del suelo medido.
    - Hace falta spacing_m (rejilla), o la pareja extreme_radius_m y extreme_min_relief_m (extremos), o las dos cosas.
    - Rejilla: puntos (i·s, j·s), múltiplos exactos de spacing_m en el CRS, dentro de polygon_wkt (estrictamente) o, sin él,
      en las celdas con dato. La cota es la bilineal de check_accuracy.
    - Confianza: confidence_raster, o el *_confianza.tif hermano del MDT (create_surface) si existe. d = banda 1 (distancia
      al suelo medido) en la celda del punto. Con d > max_ground_dist_m (2 m por defecto: en PNOA quita el 0,22 % de una
      rejilla de 10 m, solo sobre vacíos claros) el punto se excluye, se cuenta y va a la capa «excluidas». Sin confianza
      no se excluye nada, con aviso.
    - Extremos (SIN valores por defecto: el número depende por completo de la escala, que da el usuario): una celda es
      cumbre si es el máximo ESTRICTO en el disco de radio R = extreme_radius_m, el disco está entero dentro del dato y la
      celda supera en al menos Δh = extreme_min_relief_m la media del anillo de radio R (una celda de ancho). El fondo, al
      revés. Una meseta de techo plano no da cumbre. Se filtran por la confianza igual que la rejilla. Con sigma_z_m y
      Δh < 10·σ, aviso: Δh no separa los extremos del ruido.
    - Rótulos con decimals decimales y label_decimal_sep.
    Salidas en topo_out: *_cotas.gpkg (capas «cotas», PointZ con z, tipo, d_suelo_m y etiqueta, y «excluidas»),
    *_cotas.csv en PNEZD para Civil 3D (número, NORTE, ESTE, cota con 3 decimales, descripción; sin cabecera) y
    *_cotas.dxf métrico (POINT con Z y TEXT con la cota en las capas COTA_REJILLA, COTA_CUMBRE y COTA_FONDO)."""
    params = dict(locals())
    started = time.time()
    import shapely
    from . import dxf_civil3d, spot
    p = resolve_input(dtm)
    terrain.require_projected_raster(p, allow_unknown_crs)
    ext = (extreme_radius_m, extreme_min_relief_m)
    if (ext[0] is None) != (ext[1] is None):
        raise ToolError("Los extremos necesitan los dos parámetros: extreme_radius_m (R) y extreme_min_relief_m (Δh). No "
                        "tienen valor por defecto: el número de extremos depende por completo de la escala.")
    if spacing_m is None and ext[0] is None:
        raise ToolError("Indica spacing_m (rejilla de cotas), o extreme_radius_m y extreme_min_relief_m (cumbres y fondos).")
    for name, v in (("spacing_m", spacing_m), ("extreme_radius_m", ext[0]), ("extreme_min_relief_m", ext[1]),
                    ("max_ground_dist_m", max_ground_dist_m), ("label_height_m", label_height_m)):
        if v is not None and not (isinstance(v, (int, float)) and math.isfinite(v) and v > 0):
            raise ToolError(f"{name} debe ser un número > 0.")
    if isinstance(decimals, bool) or not isinstance(decimals, int) or not 0 <= decimals <= 6:
        raise ToolError("decimals debe ser un entero entre 0 y 6.")
    if sigma_z_m is not None and not (math.isfinite(sigma_z_m) and sigma_z_m >= 0):
        raise ToolError("sigma_z_m debe ser ≥ 0.")
    geom = None
    if polygon_wkt:
        from shapely import wkt as swkt
        try:
            geom = swkt.loads(polygon_wkt)
        except Exception as e:  # noqa: BLE001
            raise ToolError(f"polygon_wkt no es un WKT válido: {e}") from e
        if geom.geom_type not in ("Polygon", "MultiPolygon") or not geom.is_valid or geom.area <= 0:
            raise ToolError("polygon_wkt debe ser un POLYGON o MULTIPOLYGON válido y con área.")
    z, T, crs = spot.read_dtm(p)
    res = abs(T.a)
    warns: list[str] = []
    conf = resolve_input(confidence_raster) if confidence_raster else p.with_name(p.stem + "_confianza.tif")
    if confidence_raster is None and not conf.exists():
        conf = None
        warns.append(spot.NO_CONF[0].upper() + spot.NO_CONF[1:] + ".")
    kept: list[dict] = []
    excluded: list[dict] = []
    counts = {"rejilla": 0, "cumbre": 0, "fondo": 0}
    excl_counts: dict[str, int] = {}

    def classify(tipo: str, x: np.ndarray, y: np.ndarray, zz: np.ndarray, extra: list[dict] | None = None) -> None:
        d = spot.cell_value(conf, x, y) if conf is not None else np.full(x.shape, np.nan)
        for i in range(x.size):
            lab = dxf_civil3d.label_text(float(zz[i]), decimals, label_decimal_sep) if math.isfinite(zz[i]) else ""
            row = {"x": float(x[i]), "y": float(y[i]), "z": float(zz[i]), "tipo": tipo, "etiqueta": lab,
                   "d": float(d[i]) if conf is not None else None, **(extra[i] if extra else {})}
            motive = None
            if not math.isfinite(zz[i]):
                motive = "sin cota (MDT sin dato)"
            elif conf is not None and not math.isfinite(d[i]):
                motive = "sin dato de confianza en el punto"
            elif conf is not None and d[i] > max_ground_dist_m:
                motive = f"d_suelo > {max_ground_dist_m:g} m"
            if motive:
                row["motivo"] = motive
                excluded.append(row)
                excl_counts[f"{tipo}: {motive}"] = excl_counts.get(f"{tipo}: {motive}", 0) + 1
            else:
                kept.append(row)
                counts[tipo] += 1

    result: dict[str, Any] = {"resolucion_mdt_m": res, "confianza": str(conf) if conf is not None else None,
                              "max_ground_dist_m": max_ground_dist_m}
    if spacing_m is not None:
        gx, gy = spot.grid_points(z, T, float(spacing_m), geom)
        gz = terrain._bilinear(np.where(np.isfinite(z), z, -9999.0), T, np.c_[gx, gy], -9999.0) if gx.size else gx
        classify("rejilla", gx, gy, gz)
        result["rejilla"] = {"paso_m": spacing_m, "anclaje": "múltiplos exactos de spacing_m en el CRS",
                             "area": "polígono (estricto)" if geom is not None else "celdas con dato", "puntos": int(gx.size)}
    if ext[0] is not None:
        R, dh = float(ext[0]), float(ext[1])
        info: dict[str, Any] = {"radio_m": R, "relieve_minimo_m": dh, "anillo": spot.RING, "mesetas": spot.PLATEAU,
                                "disco": "entero dentro del dato"}
        for kind in ("cumbre", "fondo"):
            found = spot.extremes(z, T, R, dh, kind)
            if geom is not None:
                found = [f for f in found if shapely.contains_xy(geom, T.c + (f[1] + 0.5) * T.a, T.f + (f[0] + 0.5) * T.e)]
            ex = np.array([T.c + (c + 0.5) * T.a for _, c, _, _ in found])
            ey = np.array([T.f + (r + 0.5) * T.e for r, _, _, _ in found])
            classify(kind, ex, ey, np.array([v for _, _, v, _ in found]),
                     [{"dh_m": rel} for _, _, _, rel in found])
            info[f"{kind}s_detectados"] = len(found)
        if sigma_z_m is not None and dh < spot.NOISE_K * sigma_z_m:
            warns.append(f"Δh no separa los extremos del ruido: extreme_min_relief_m = {dh:g} m < {spot.NOISE_K:g}·σ = "
                         f"{spot.NOISE_K * sigma_z_m:g} m (umbral de la DT; con σ = 3 cm y Δh = 0,1 m salen decenas de "
                         "cumbres y fondos falsos en un llano).")
        result["extremos"] = info
    result.update({"cotas": counts, "excluidas": len(excluded), "excluidas_por_motivo": excl_counts})
    ds_d = [r["d"] for r in kept + excluded if r["d"] is not None and math.isfinite(r["d"])]
    if ds_d:
        result["d_suelo_m"] = {"p50": float(np.median(ds_d)), "p99": float(np.percentile(ds_d, 99)), "max": float(max(ds_d))}
    gpkg = new_output(p, "cotas", ".gpkg")
    csvp = sibling_output(gpkg, "", ".csv")
    dxf = sibling_output(gpkg, "", ".dxf")
    crs_wkt = crs.to_wkt() if crs else None
    spot.write_gpkg(gpkg, crs_wkt, kept, excluded)
    spot.write_pnezd(csvp, kept)
    fixed = spot.write_dxf(dxf, crs_wkt, kept, label_height_m)
    result.update({"csv_formato": "PNEZD (número, norte, este, cota, descripción), sin cabecera",
                   "dxf": {"capas": [n for n, _, _ in spot.DXF_LAYERS], "rotulos": fixed["labels"],
                           "altura_rotulo_m": label_height_m, "decimales": decimals, "separador": label_decimal_sep},
                   "avisos": warns, "archivos_salida": [str(gpkg), str(csvp), str(dxf)]})
    ins = [p] + ([conf] if conf is not None else [])
    log_job("spot_heights", params, ins, [gpkg, csvp, dxf], result=result, started=started)
    return result


@tool()
def hydrology(dtm: str, stream_threshold_m2: float | None = None, pour_points: str | None = None,
              snap_distance_m: float | None = None, polygon_wkt: str | None = None, allow_large: bool = False,
              allow_unknown_crs: bool = False) -> dict[str, Any]:
    """Hidrología del MDT (H61 paso 3): relleno de depresiones, dirección de flujo D8, acumulación, cauces con orden de
    Strahler y cuencas, para drenaje superficial (diseño vial, obras de arte, urbanismo, riesgo).
    - Relleno por inundación con prioridad: las salidas son el borde del ráster y las celdas que lindan con sin dato. En
      orden de cota creciente, cada vecino sin visitar toma max(su cota, cota actual + ε·distancia), ε = 1e-5 m/m: las
      zonas llanas y las rellenas drenan hacia la salida y ninguna celda queda sin dirección.
    - D8 sobre la superficie rellena: el vecino de máxima pendiente (distancia √2·res en diagonal). Códigos de ESRI:
      1 = E, 2 = SE, 4 = S, 8 = SO, 16 = O, 32 = NO, 64 = N, 128 = NE; 0 = salida; 255 = sin dato.
    - Acumulación: área aportante en m², incluida la propia celda. Se comprueba la conservación: lo que sale por las
      salidas es el área con dato.
    - Depresiones rellenadas (*_depresiones.gpkg): un polígono por depresión conexa en 8, con área, profundidad máxima,
      volumen y cota de derrame (sin el ε). Casi todas son microdepresiones de ruido (su número crece al afinar la celda);
      las grandes, sobre todo en vías, hay que revisarlas: un terraplén sin alcantarilla en el MDT represa el flujo. Aviso
      con las mayores de 100 m².
    - stream_threshold_m2 (sin valor por defecto: depende del uso y de la escala): cauces = celdas con acumulación ≥ el
      umbral, en m². Tramos entre confluencias siguiendo D8 (*_cauces.gpkg), con orden de Strahler (sube en 1 solo cuando
      confluyen dos de igual orden), longitud y área aportante al final del tramo. Los tramos de longitud 0 (una sola
      celda: una cabecera o una confluencia en una celda de salida) no se escriben ni se cuentan.
    - pour_points: puntos de desagüe (POINT o MULTIPOINT en WKT, o archivo GPKG, SHP o GeoJSON en el CRS del MDT). Cada
      punto se ajusta a la celda de mayor acumulación con el centro a ≤ snap_distance_m (0 por defecto: sin ajuste, la
      celda que contiene el punto). La cuenca es el conjunto de celdas que drenan a él (*_cuencas.gpkg, con su área y el
      punto ajustado); las de puntos anidados se solapan.
    - polygon_wkt: se analizan solo las celdas con el centro dentro; el contorno del polígono actúa como salida.
    - No hace: apertura de terraplenes (breaching), alcantarillas ni puentes, D∞ ni flujo múltiple, ni escorrentía.
    - Memoria: ~150 B por celda del MDT (pico medido en PNOA 4512: 116 B a 0,5 m y 135 B a 1 m) más el margen común; si
      no cabe en la memoria disponible, error antes de leer, con la cifra (allow_large=True salta la comprobación).
    Salidas en topo_out: *_relleno.tif (float32; el ε queda por debajo de la precisión de float32, la dirección se calcula
    en float64), *_d8.tif (uint8), *_acumulacion.tif (float32, m²), *_depresiones.gpkg y, si se piden, *_cauces.gpkg y
    *_cuencas.gpkg."""
    params = dict(locals())
    started = time.time()
    from . import hydro
    from .qc import load_polygons
    p = resolve_input(dtm)
    terrain.require_projected_raster(p, allow_unknown_crs)
    if stream_threshold_m2 is not None and not (isinstance(stream_threshold_m2, (int, float)) and
                                                 math.isfinite(stream_threshold_m2) and stream_threshold_m2 > 0):
        raise ToolError("stream_threshold_m2 debe ser un área > 0 en m².")
    if snap_distance_m is not None:
        if not pour_points:
            raise ToolError("snap_distance_m solo se usa con pour_points.")
        if not (isinstance(snap_distance_m, (int, float)) and math.isfinite(snap_distance_m) and snap_distance_m >= 0):
            raise ToolError("snap_distance_m debe ser ≥ 0 (m).")
    snap_m = float(snap_distance_m or 0.0)
    hydro.check_memory(p, allow_large)
    with rasterio.open(p) as ds:
        T, crs = ds.transform, ds.crs
        res = abs(T.a)
        if abs(abs(T.e) - res) > 1e-9 * res or T.b or T.d:
            raise ToolError("El MDT debe tener celdas cuadradas y sin giro.")
        z = ds.read(1).astype("float64")
        if ds.nodata is not None:
            z[z == ds.nodata] = np.nan
        profile = ds.profile
    warns: list[str] = []
    crs_wkt = crs.to_wkt() if crs else None
    result: dict[str, Any] = {}
    if polygon_wkt:
        from rasterio.features import geometry_mask
        geom = load_polygons(polygon_wkt, crs, warns, "polygon_wkt")
        inside = geometry_mask([geom.__geo_interface__], z.shape, T, invert=True)
        z[~inside] = np.nan
        result["poligono"] = "celdas con el centro dentro; el contorno del polígono actúa como salida"
    valid = np.isfinite(z)
    if not valid.any():
        raise ToolError("El MDT no tiene celdas con dato" + (" dentro del polígono." if polygon_wkt else "."))
    pts = hydro.load_points(pour_points, crs, warns) if pour_points else None
    cell = res * res
    F, L, seeds = hydro.flood(z, res)
    code = hydro.d8(F, res)
    rcv = hydro.receivers(code)
    acc = hydro.accumulation(F, rcv)
    out_cells = (code.ravel() == 0)
    n_valid = int(valid.sum())
    out_sum = int(acc.ravel()[out_cells].sum())
    lab, deps = hydro.depressions(z, L, cell)
    big = [d for d in deps if d["area_m2"] > hydro.BIG_DEPRESSION_M2]
    filled = np.isfinite(z) & (L > z)
    result.update({
        "algoritmo": {"relleno": "inundación con prioridad desde el borde y lo que linda con sin dato (salidas); cada "
                                 "vecino toma max(su cota, cota actual + ε·distancia)",
                      "epsilon_m_por_m": hydro.EPS,
                      "d8": "vecino de máxima pendiente (z − z_vecino)/distancia, √2·res en diagonal, sobre el relleno",
                      "codigos": hydro.CODES_TEXT, "empate": "gana el primero en el orden E, SE, S, SO, O, NO, N, NE",
                      "acumulacion": "área aportante en m², incluida la propia celda"},
        "resolucion_m": res, "celdas_con_dato": n_valid, "area_con_dato_m2": n_valid * cell,
        "salidas": int(out_cells.sum()),
        "conservacion": {"area_en_salidas_m2": out_sum * cell, "area_con_dato_m2": n_valid * cell,
                         "error_relativo": abs(out_sum - n_valid) / n_valid},
        "acumulacion_max_m2": float(acc.max()) * cell,
        "relleno": {"celdas": int(filled.sum()), "area_m2": float(filled.sum()) * cell,
                    "area_pct": 100.0 * float(filled.sum()) / n_valid},
        "depresiones": {"n": len(deps), "mayores_100m2": len(big),
                        "prof_max_m": max((d["prof_max_m"] for d in deps), default=0.0),
                        "volumen_m3": float(sum(d["volumen_m3"] for d in deps)),
                        "mayor_area_m2": max((d["area_m2"] for d in deps), default=0.0),
                        "nota": hydro.DEPRESSION_NOTE},
        "no_hace": hydro.NOT_DONE,
    })
    if big:
        warns.append(f"{len(big)} depresiones mayores de {hydro.BIG_DEPRESSION_M2:g} m² (*_depresiones.gpkg): revisa si "
                     "son alcantarillas o puentes que el MDT no ve; un terraplén sin alcantarilla represa el flujo.")
    outs: list[Path] = []
    prof = {k: v for k, v in profile.items() if k in ("crs", "transform", "width", "height")}
    prof.update(driver="GTiff", count=1, compress="deflate")
    fill_p = new_output(p, "relleno", ".tif")
    with rasterio.open(fill_p, "w", **prof, dtype="float32", nodata=-9999.0) as d:
        d.write(np.where(valid, F, -9999.0).astype("float32"), 1)
    d8_p = new_output(p, "d8", ".tif")
    with rasterio.open(d8_p, "w", **prof, dtype="uint8", nodata=hydro.D8_NODATA) as d:
        d.write(code, 1)
    acc_p = new_output(p, "acumulacion", ".tif")
    with rasterio.open(acc_p, "w", **prof, dtype="float32", nodata=hydro.ACC_NODATA) as d:
        d.write(np.where(valid, acc * cell, hydro.ACC_NODATA).astype("float32"), 1)
    dep_p = new_output(p, "depresiones", ".gpkg")
    hydro.write_depressions(dep_p, lab, deps, T, crs_wkt)
    outs += [fill_p, d8_p, acc_p, dep_p]
    if stream_threshold_m2 is not None:
        stream, order = hydro.strahler(acc, rcv, F, stream_threshold_m2 / cell * (1 - 1e-12))
        segs = hydro.segments(stream, order, rcv, acc, T, cell)
        st_p = new_output(p, "cauces", ".gpkg")
        hydro.write_streams(st_p, segs, crs_wkt)
        by: dict[int, dict[str, float]] = {}
        for s_ in segs:
            b = by.setdefault(s_["orden"], {"tramos": 0, "longitud_m": 0.0})
            b["tramos"] += 1
            b["longitud_m"] += s_["longitud_m"]
        result["cauces"] = {"umbral_m2": stream_threshold_m2, "umbral_celdas": stream_threshold_m2 / cell,
                            "celdas": int(stream.sum()), "tramos": len(segs),
                            "orden_max": max((s_["orden"] for s_ in segs), default=0),
                            "longitud_total_m": float(sum(s_["longitud_m"] for s_ in segs)),
                            "por_orden": {str(k): by[k] for k in sorted(by)}, "orden": hydro.STRAHLER_TEXT,
                            "tramo": hydro.SEGMENT_TEXT}
        outs.append(st_p)
    if pts is not None:
        sn = hydro.snap(pts, acc, T, snap_m)
        h, w = z.shape
        masks = hydro.basins(rcv, [s_["fila"] * w + s_["col"] for s_ in sn])
        bas = []
        for i, (s_, m) in enumerate(zip(sn, masks), start=1):
            xa, ya = T.c + (s_["col"] + 0.5) * T.a, T.f + (s_["fila"] + 0.5) * T.e
            bas.append({"id": i, "x_punto": s_["x"], "y_punto": s_["y"], "x_ajustado": xa, "y_ajustado": ya,
                        "distancia_ajuste_m": math.hypot(xa - s_["x"], ya - s_["y"]), "area_m2": float(m.sum()) * cell,
                        "mask": m})
        cu_p = new_output(p, "cuencas", ".gpkg")
        hydro.write_basins(cu_p, bas, z.shape, T, crs_wkt)
        result["cuencas"] = {"snap_distance_m": snap_m, "ajuste": hydro.SNAP_TEXT if snap_m > 0 else hydro.NO_SNAP_TEXT,
                             "puntos": [{k: v for k, v in b.items() if k != "mask"} for b in bas]}
        outs.append(cu_p)
    result["avisos"] = warns
    result["archivos_salida"] = [str(o) for o in outs]
    ins = [p] + ([Path(pour_points)] if pour_points and len(pour_points) < 260 and Path(pour_points).is_file() else [])
    log_job("hydrology", params, ins, outs, result=result, started=started)
    return result


@tool()
def register_surfaces(surface_new: str, surface_old: str, stable_zones: str | None = None,
                      model: Literal["traslacion", "vertical"] = "traslacion", max_iter: int = 300,
                      allow_unknown_crs: bool = False,
                      sigma_z_new_m: float | None = None, sigma_z_old_m: float | None = None,
                      accuracy_json_new: str | None = None, accuracy_json_old: str | None = None,
                      accuracy_cover: Literal["NVA", "VVA"] = "NVA",
                      allow_large: bool = False) -> dict[str, Any]:
    """Registro entre épocas sobre zonas estables (H69): alinea la superficie nueva con la antigua antes de compararlas.
    Dos levantamientos de la misma zona nunca coinciden del todo (otro vuelo, otra georreferenciación, otra época del
    marco); sin registro, compare_surfaces atribuye ese desajuste al cambio del terreno.
    - stable_zones (obligatorio): polígonos en WKT o archivo (GPKG, SHP, GeoJSON), en el CRS de las superficies, de lo que
      NO cambió: vías, roca, losas, bases de edificios. Con variedad de pendientes y alejados del cambio. Sin ellos, o si no
      cubren celdas con dato en las dos superficies, error: sin zonas estables no se alinea. Mismo CRS; las rejillas pueden
      ser distintas (la nueva se muestrea por coordenadas).
    - Modelo: la nueva se desplaza t = (Δx, Δy) y se baja Δz; en las celdas estables se minimiza
      r(x) = nueva(x + t) − Δz − antigua(x), con la bilineal y pesos de Huber (k = 1,5, escala MAD).
      model='traslacion' (Δx, Δy, Δz; Gauss-Newton con el gradiente de la antigua por diferencias centrales; converge con
      |δ| < 1e-4 m o error al llegar a max_iter, 300 por defecto: con ruido y celdas finas converge lento) o 'vertical'
      (solo Δz = mediana de r; si hubo desplazamiento horizontal en terreno inclinado, Δz queda sesgado y se avisa). Si no
      converge, no subas max_iter: suele indicar que las zonas no fijan el horizontal o que dentro hay cambios.
    - Observabilidad: λ_min de la covarianza del gradiente de la antigua, suavizada con una gaussiana de
      σ_s = máx(0,5 m, 1 celda) (en metros: con celdas finas, el ruido no cuenta como relieve), en las zonas estables. En
      una zona casi plana el desplazamiento horizontal se confunde con Δz y el residuo no lo delata: con 'traslacion' y
      λ_min < 3e-4 (umbral de la DT), error; nunca se pasa a 'vertical' en silencio.
    - Estabilidad (opcional): con la σ de las dos superficies, como en compare_surfaces (sigma_z_new_m/sigma_z_old_m o el
      JSON de check_accuracy, accuracy_json_new/accuracy_json_old, bloque accuracy_cover, con su σ aleatoria), aviso si
      σ_MAD del residuo > 2·√(σ²_nueva + σ²_antigua) (umbral de la DT): las zonas estables no parecen estables, o las σ
      son optimistas, y el registro puede estar sesgado. Un cambio extendido en todas las zonas estables solo se ve así.
      Sin σ, «sin comprobación de estabilidad». Con las dos σ declaradas a 0 (superficies exactas), σ_esperado = 0 y
      cualquier σ_MAD > 0 da el aviso.
    - Memoria: antes de leer, ~350 B por celda de la antigua + 8 B por celda de la nueva, contra la memoria disponible; si
      no cabe, error (agrega el MDT a 0,5 m o recórtalo). allow_large=True salta la comprobación.
    - Resultado: Δ, iteraciones, λ_min, área estable y el residuo en lo estable (mediana, σ_MAD, RMS, P95 de |r|, fracción
      con |r| > 3·σ_MAD y > 6·σ_MAD; aviso de zonas que cambiaron si la de 6·σ_MAD supera el 3 %, umbral de la DT) y
      lod95_estable_m = P95 de |r| (cuantil empírico), el nivel de detección medido para compare_surfaces
      (threshold="lod95_estable" con registration_json); también lod95_normal_m = 1,96·σ_MAD, que solo coincide con el
      P95 si el residuo es gaussiano (en terreno real las colas son pesadas). Probado en dos pares reales de dron sin
      zonas duras; falta validación con zonas duras y control en las dos fechas.
    Salidas en topo_out: *_alineada.tif (nueva(x + t) − Δz en la rejilla de la antigua; sin dato donde falte un vecino de la
    bilineal), *_residuo_estable.tif (r en las celdas estables) y *_registro.json (para compare_surfaces)."""
    params = dict(locals())
    started = time.time()
    from . import registration
    from . import uncertainty as u
    a, b = resolve_input(surface_new), resolve_input(surface_old)
    terrain.require_same_crs(a, b, allow_unknown_crs)
    warns: list[str] = []
    jn = resolve_input(accuracy_json_new) if accuracy_json_new else None
    jo = resolve_input(accuracy_json_old) if accuracy_json_old else None
    sn = u.source("superficie nueva", sigma_z_new_m, jn, accuracy_cover, a, warns, "sigma_z_new_m", "accuracy_json_new")
    so = u.source("superficie antigua", sigma_z_old_m, jo, accuracy_cover, b, warns, "sigma_z_old_m", "accuracy_json_old")
    u.require_pair(sn, so, "superficie nueva", "superficie antigua", "sigma_z_new_m o accuracy_json_new",
                   "sigma_z_old_m o accuracy_json_old")
    sigmas = None
    if sn is not None:
        val = lambda s: s.sigma_z if s.kind == "sigma_z" else s.sigma_r      # noqa: E731  JSON: la σ aleatoria
        sigmas = {"nueva": val(sn), "antigua": val(so), "fuentes": {"nueva": sn.info, "antigua": so.info},
                  "avisos": warns}
    outs = {"alineada": new_output(a, "alineada", ".tif"), "residuo": new_output(a, "residuo_estable", ".tif"),
            "json": new_output(a, "registro", ".json")}
    try:
        res = registration.run(a, b, stable_zones, model, max_iter, outs, sigmas, allow_large)
    except ToolError:
        for p in outs.values():
            p.unlink(missing_ok=True)
        raise
    res["archivos_salida"] = {k: str(v) for k, v in outs.items()}
    log_job("register_surfaces", params, [a, b] + [j for j in (jn, jo) if j],
            [outs["alineada"], outs["residuo"], outs["json"]], result=res, started=started)
    return res


# --------------------------------------------------------------------------- visualización

@tool(dashboard=False, structured_output=False)
def view(path: str, color_by: Literal["elevation", "classification", "intensity", "rgb"] = "elevation",
         orientation: Literal["top", "front", "side"] = "top", contours_overlay: str | None = None,
         max_points: int = 1_500_000) -> list[Any]:
    """Genera una vista PNG de una nube (planta, frontal o lateral) o de un ráster con sombreado.
    Úsala para verificar los resultados. contours_overlay dibuja curvas sobre un ráster."""
    params = dict(locals())
    started = time.time()
    p = resolve_input(path)
    out = new_output(p, f"vista_{orientation}_{color_by}", ".png")
    if p.suffix.lower() in RASTER_EXTS:
        overlay = resolve_input(contours_overlay) if contours_overlay else None
        render.render_raster(p, out, overlay_vector=overlay)
    else:
        render.render_cloud(p, out, color_by=color_by, view=orientation, max_points=max_points)
    log_job("view", params, [p], [out], started=started)
    return [Image(path=out), f"Imagen guardada en {out}"]


@tool(dashboard=False)
def open_in_viewer(paths: list[str], app: Literal["qgis", "cloudcompare"] = "qgis") -> dict[str, Any]:
    """Abre archivos en QGIS (rásters, curvas, COPC) o CloudCompare (nubes) en el equipo del usuario."""
    files = [resolve_input(x) for x in paths]
    exe = viewers.open_files(app, files)
    return {"opened": [str(f) for f in files], "app": exe}


# --------------------------------------------------------------------------- flujo completo

@tool()
def process_batch(paths: list[str] | str, workers: int | None = None,
                  resolution: float | None = None, contour_interval: float | None = None,
                  profile: Literal["auto", "llano", "ondulado", "montana", "alta_montana", "selva_densa",
                                   "urbano", "fotogrametria", "manual"] = "auto",
                  ground: Literal["auto", "reclassify", "existing"] = "auto",
                  contour_format: Literal["gpkg", "dxf", "shp"] = "gpkg",
                  breaklines: str | None = None, breakline_spacing_m: float | None = None,
                  breakline_clearance_m: float | None = None, allow_breakline_offset: bool = False,
                  allow_unknown_crs: bool = False,
                  canonical_tile_m: float | Literal["auto"] = "auto") -> dict[str, Any]:
    """Ejecuta process_terrain sobre varias nubes EN PARALELO (un proceso por archivo).
    'paths' es una lista de archivos o una carpeta (se toman sus .las/.laz). El número de procesos
    se ajusta a los núcleos y a la RAM libre (workers lo limita); los hilos de las etapas ya
    paralelas se reparten entre procesos. Un archivo con error no detiene el lote.
    canonical_tile_m (H37): con 'auto' se elige UNA red canónica para todo el lote (densidad de cabecera
    conjunta: puntos totales / suma de las áreas de los rectángulos), no una por archivo, para que teselas
    del mismo proyecto no caigan en redes distintas. Se informa en 'canonical'."""
    started = time.time()
    params = dict(locals())
    if isinstance(paths, str):
        d = resolve_input_dir(paths) if Path(paths).is_dir() else None
        files = sorted(f for f in d.iterdir() if f.suffix.lower() in (".las", ".laz")) if d else [resolve_input(paths)]
    else:
        files = [resolve_input(x) for x in paths]
    if not files:
        raise ToolError("No hay archivos .las/.laz para procesar.")
    for f in files:
        eng.require_metric_crs(f, allow_unknown_crs)
    infos = [eng.quickinfo(f) for f in files]
    pts = [int(q.get("num_points", 0)) for q in infos]
    areas = [((q.get("bounds") or {}).get("maxx", 0) - (q.get("bounds") or {}).get("minx", 0))
             * ((q.get("bounds") or {}).get("maxy", 0) - (q.get("bounds") or {}).get("miny", 0)) for q in infos]
    canon = eng.canonical_choice(canonical_tile_m, density=sum(pts) / sum(areas) if sum(areas) > 0 else None)
    if canon["source"] == "densidad de cabecera":
        canon["source"] = "densidad de cabecera conjunta del lote"
    j = progress.current()
    if canon.get("warning"):
        j.warning(canon["warning"])
    j.step(f"Procesando {len(files)} archivos en paralelo", 0.02, until=0.98)
    kwargs = {k: v for k, v in dict(resolution=resolution, contour_interval=contour_interval, profile=profile,
                                    ground=ground, contour_format=contour_format,
                                    allow_unknown_crs=allow_unknown_crs,
                                    canonical_tile_m=canon["tile_m"]).items() if v is not None}
    if breaklines is not None:   # H59: el mismo archivo de líneas para todo el lote; cada nube recorta lo suyo
        kwargs.update(breaklines=str(resolve_input(breaklines)), breakline_spacing_m=breakline_spacing_m,
                      breakline_clearance_m=breakline_clearance_m, allow_breakline_offset=allow_breakline_offset)
    res = batch.run(files, pts, kwargs, workers,
                    on_done=lambda i, n, r: j.step(f"{i}/{n} terminados ({Path(r['path']).name})", 0.02 + 0.96 * i / n),
                    parent_job=None if j is progress.NULL_JOB else j.id)    # H53: parent_id en los procesos hijos
    for r in res["results"]:
        for v in (r.get("products") or {}).values():
            j.output(v)
    res["canonical"] = canon
    if canon.get("warning"):
        res["warnings"] = [canon["warning"]]
    log_job("process_batch", params, files, [Path(v) for r in res["results"] for v in (r.get("products") or {}).values()],
            result={k: v for k, v in res.items() if k != "results"}, started=started)
    return res


def resolve_input_dir(path: str) -> Path:
    d = Path(path).expanduser()
    if not d.is_dir():
        raise ToolError(f"No es una carpeta: {d}")
    return d.resolve()


@tool(dashboard=False)
def suggest_profile(path: str) -> dict[str, Any]:
    """Analiza la nube (muestra rápida) y recomienda perfil de terreno, parámetros de suelo,
    resolución del MDT e intervalo de curvas, con las razones. Úsalo para explicar al usuario
    qué se va a hacer antes de procesar. Perfiles: llano, ondulado, montana, alta_montana,
    selva_densa, urbano, fotogrametria. Solo montana está calibrado (PNOA); los demás son valores
    de partida no validados. "urbano" solo se elige si la nube ya trae más de un 3 % de clase 6
    (H13): sobre una nube en bruto no se detecta."""
    return profiles.suggest(resolve_input(path))


@tool(structured_output=False)
def process_terrain(path: str, resolution: float | None = None, contour_interval: float | None = None,
                    profile: Literal["auto", "llano", "ondulado", "montana", "alta_montana", "selva_densa",
                                     "urbano", "fotogrametria", "manual"] = "auto",
                    ground: Literal["auto", "reclassify", "existing"] = "auto",
                    remove_noise: bool = True, ground_method: Literal["smrf", "csf"] | None = None,
                    slope: float | None = None, window: float | None = None,
                    contour_format: Literal["gpkg", "dxf", "shp"] = "gpkg",
                    contour_smooth_px: float = 1.0, min_closed_length: float | None = None,
                    simplify_tolerance_m: float = 0.0,
                    dxf_style: Literal["simple", "civil3d"] = "simple", label_height_m: float = 2.0,
                    label_spacing_m: float = 250.0, label_decimal_sep: Literal[",", "."] = ",",
                    surface_format: Literal["none", "landxml"] = "none", surface_tolerance_m: float = 0.05,
                    breaklines: str | None = None, breakline_spacing_m: float | None = None,
                    breakline_clearance_m: float | None = None, allow_breakline_offset: bool = False,
                    tiling: Literal["auto", "none"] = "auto", tile_size_m: float | None = None,
                    tile_buffer_m: float | None = None,
                    allow_unknown_crs: bool = False,
                    allow_large: bool = False,
                    canonical_tile_m: float | Literal["auto"] = "auto") -> list[Any]:
    """Flujo topográfico completo en una llamada, con parámetros automáticos por perfil (puntos de
    partida, no validados salvo montana: revisa el resultado):
    análisis del terreno -> ruido -> suelo -> MDT (TIN, control de huecos) -> curvas -> vista.
    - profile 'auto': detecta el tipo de terreno y elige los parámetros de suelo.
    - resolution / contour_interval: si no se indican, se usan los recomendados para la densidad
      de suelo y el desnivel de la nube (y se informan).
    - ground 'auto': si la nube ya trae suelo clasificado (>= 5 % de clase 2, p. ej. datos
      oficiales PNOA/IGAC) se usa tal cual; si no, se clasifica. 'reclassify' fuerza la
      clasificación propia; 'existing' exige la existente.
    - Aviso W7 (H55): al reclasificar una entrada con >= 5 % de clase 2, se compara el MDT con el del suelo
      de la entrada en la misma malla: las zonas con |diferencia| > 1 m y >= 100 m² van a la capa
      discrepancia_suelo_entrada de *_huecos.gpkg y al aviso W7 (input_ground_check dice por qué no actúa,
      si no actúa). Dice dónde se contradicen los dos suelos, no cuál tiene razón. Solo salida.
    contour_smooth_px, min_closed_length y simplify_tolerance_m controlan la generalización de curvas (ver
    make_contours). dxf_style='civil3d' (con contour_format='dxf'), label_height_m, label_spacing_m y
    label_decimal_sep: DXF listo para Civil 3D, con capas, cierre y rótulos (H49-2; ver make_contours).
    Verificado con el lector CAD de ArcGIS Pro 3.2; sin probar todavía en Civil 3D.
    surface_format='landxml' (H58) añade la superficie TIN del MDT en LandXML 1.2, simplificada con
    surface_tolerance_m (0,05 m; 0 = malla completa); ver export_surface. Por defecto 'none': no se escribe.
    breaklines, breakline_spacing_m, breakline_clearance_m y allow_breakline_offset (H59): líneas de quiebre 3D
    impuestas en el MDT, también por teselas (ver create_surface). Se validan antes de procesar la nube.
    No ejecuta classify_above_ground: con mask_large, las oclusiones grandes sin clasificar quedan
    sin dato. Para interpolar bajo edificios, usa el flujo paso a paso.
    La nube se lee una sola vez y pasa en memoria por ruido, suelo y MDT: solo se escribe la nube
    clasificada (<nombre>_suelo_<método>.laz; la de ruido no queda en disco). El resultado es
    idéntico al flujo paso a paso, y el ruido se informa en noise.
    Teselado (F3d): con tiling='auto', si la nube no cabe en la RAM disponible se procesa por
    teselas automáticamente (el plan se decide al principio, con margen), con un buffer de contexto que luego
    se descarta: el de las teselas canónicas de SMRF (máx(50 m, 2·window); con la red fina de ≤ 125 m,
    máx(20 m, 2·window), H39) o tile_buffer_m si es mayor; tile_size_m fuerza el teselado con ese
    lado. Se entregan los mismos productos que sin teselar (una nube y un MDT continuos), y el
    plan se informa en tiling. tiling='none' exige que quepa entera.
    canonical_tile_m (H37): red canónica de SMRF ('auto' = por la densidad de cabecera; ver classify_ground).
    Se elige una vez para todo el flujo y todas sus teselas, se informa en 'canonical' y queda en jobs.jsonl
    y en las etiquetas del MDT (TOPO_MCP_CANONICAL_TILE_M). Para entregas por partes de un mismo proyecto,
    fíjala igual en todas.
    Devuelve la imagen del MDT con curvas y la lista de productos."""
    params = dict(locals())
    started = time.time()
    p = resolve_input(path)
    eng.require_metric_crs(p, allow_unknown_crs)
    steps: dict[str, Any] = {}
    cloud = str(p)
    j = progress.current()
    qi = eng.quickinfo(p)
    b = qi.get("bounds") or {}
    area = (b.get("maxx", 0) - b.get("minx", 0)) * (b.get("maxy", 0) - b.get("miny", 0)) if b else None
    npts = int(qi.get("num_points") or 0)
    if tile_size_m is not None:
        _check_positive(tile_size_m=tile_size_m)
    if tile_buffer_m is not None and tile_buffer_m < 0:
        raise ToolError("tile_buffer_m no puede ser negativo.")
    if simplify_tolerance_m < 0:
        raise ToolError("simplify_tolerance_m no puede ser negativo.")
    if surface_format != "none" and not surface_tolerance_m >= 0:
        raise ToolError("surface_tolerance_m debe ser >= 0 (m).")
    if breaklines is not None:                  # H59: la geometría y el CRS de las líneas, antes de leer la nube
        from . import breaklines as _blm
        # Recorte con el margen de la mayor resolución razonable (2 m) si aún no se conoce: solo puede revisar algo más.
        s0, c0 = _blm.check_params(breakline_spacing_m, breakline_clearance_m, resolution or 2.0)
        _blm.load(resolve_input(breaklines), eng.srs_of_cloud(p), extent=(b["minx"], b["miny"], b["maxx"], b["maxy"]),
                  margin=_blm.clip_margin(s0, c0) + (resolution or 2.0))
    if surface_format != "none":                # el núcleo se comprueba antes de procesar la nube
        from . import core
        core.lib()
    if dxf_style == "civil3d":                  # antes de procesar la nube, no al final
        terrain.check_dxf_style(Path("curvas." + contour_format), dxf_style, label_height_m, label_spacing_m,
                                 label_decimal_sep)
    mem = batch.check_memory(npts, area, p.name, allow_large=True)
    canon = eng.canonical_choice(canonical_tile_m, density=(npts / area) if area else None)
    if canon.get("warning"):
        j.warning(canon["warning"])
    params["canonical"] = canon
    tiled = tile_size_m is not None or (tiling == "auto" and not mem["fits"] and not allow_large)
    if tiled:
        if p.suffix.lower() not in (".las", ".laz") or p.name.lower().endswith(".copc.laz") or not b:
            raise ToolError("El teselado automático necesita una nube LAS/LAZ con extensión en la cabecera. "
                            "Conviértela con convert_format o recórtala con clip.")
        with eng.canonical_lattice(canon["tile_m"]), _w7_flow():
            return _process_terrain_tiled(p, params, started, steps, j, resolution, contour_interval, profile, ground,
                                          remove_noise, ground_method, slope, window, contour_format, contour_smooth_px,
                                          min_closed_length, tile_size_m, tile_buffer_m, b, npts, area,
                                          allow_unknown_crs, allow_large)
    _guard_memory(p, allow_large)
    # F3b: la nube se lee una vez y pasa en memoria por ruido -> suelo -> MDT; solo se escribe la
    # nube clasificada (la de ruido ya no es un producto intermedio en disco).
    with eng.memory_scope(), eng.canonical_lattice(canon["tile_m"]), _w7_flow():
        return _process_terrain_flow(p, params, started, steps, cloud, j, resolution, contour_interval, profile,
                                     ground, remove_noise, ground_method, slope, window, contour_format,
                                     contour_smooth_px, min_closed_length, allow_unknown_crs, allow_large)


def _bl_kwargs(params: dict) -> dict[str, Any]:
    """Parámetros de H59 que process_terrain pasa a create_surface; sin líneas, ninguno (la llamada no cambia)."""
    if params.get("breaklines") is None:
        return {}
    return {k: params[k] for k in ("breaklines", "breakline_spacing_m", "breakline_clearance_m",
                                   "allow_breakline_offset")}


def _dxf_kwargs(params: dict) -> dict[str, Any]:
    """Parámetros de H49-2 que process_terrain pasa a make_contours; con 'simple', ninguno (la llamada no cambia)."""
    if params.get("dxf_style", "simple") == "simple":
        return {}
    return {k: params[k] for k in ("dxf_style", "label_height_m", "label_spacing_m", "label_decimal_sep")}


class _w7_flow:
    """Marca de contexto de process_terrain para W7 (H55)."""

    def __enter__(self):
        self._tok = _W7_IN_FLOW.set(True)

    def __exit__(self, *exc):
        _W7_IN_FLOW.reset(self._tok)
        return False


def _process_terrain_flow(p, params, started, steps, cloud, j, resolution, contour_interval, profile, ground,
                          remove_noise, ground_method, slope, window, contour_format, contour_smooth_px,
                          min_closed_length, allow_unknown_crs, allow_large) -> list[Any]:
    j.step("Leyendo la nube", 0.0)
    arr = eng.read_cloud(p)
    eng.keep_in_memory(p, arr)
    counts = eng.class_counts(p)
    total = sum(counts.values()) or 1
    ground_pct = 100 * sum(v for k, v in counts.items() if k.startswith("2 ")) / total
    use_existing = ground == "existing" or (ground == "auto" and ground_pct >= 5)
    if ground == "existing" and ground_pct == 0:
        raise ToolError("ground='existing' pero la nube no tiene puntos de suelo (clase 2).")
    w7_reason = _w7_reason(use_existing, ground_pct)
    # W7 (H55): el suelo de la ENTRADA se copia antes de que la limpieza de ruido toque las clases
    from . import ground as _ground_mod   # el parámetro «ground» tapa al módulo
    w7_in = _ground_mod.tin_points(arr[arr["Classification"] == 2]) if w7_reason is None else None
    cleaned = gl_xy = None
    if not use_existing and remove_noise:
        j.step("Limpieza de ruido", 0.02, until=0.18)
        # Mismo criterio y valores por defecto que clean_noise (statistical + ELM), en memoria
        t0 = time.time()
        gl_width = _gross_low_width(eng.current_canonical_tile() or eng.canonical_tile_m(eng.header_density(p)))
        arr, info, nstages = _noise_statistical(arr, 8, 2.5, True, False, max_width_m=gl_width)
        gl_xy = info.pop("_gross_low_xy", None)
        # classify_ground lee de memoria la nube con el ruido marcado; se la cede (H37: sin copia)
        eng.keep_in_memory(p, arr, consumable=True)
        steps["noise"] = {"in_memory": True, "statistical": info, "pipeline": nstages,
                          "classes": eng.class_counts_array(arr["Classification"]),
                          "seconds": round(time.time() - t0, 1)}
        cleaned = arr
    # H41(b): el perfil se elige DESPUÉS de marcar el ruido (b1: con el array ya limpio; b2: sin limpieza en el flujo,
    # analyze limpia su muestra). En E, el ruido sin clasificar elegía alta_montana / selva_densa en terreno llano.
    j.step("Analizando el terreno", 0.18)
    suggestion = profiles.suggest(p, arr=cleaned)
    del cleaned
    if profile != "auto":
        suggestion["profile"] = profile
    resolution = resolution or suggestion["recommended_dtm_resolution_m"]
    contour_interval = contour_interval or suggestion["recommended_contour_interval_m"]
    if use_existing:
        steps["ground"] = {"output": cloud, "classes": counts, "note": f"suelo existente ({ground_pct:.1f} %)"}
    else:
        j.step("Clasificación de suelo", 0.2, until=0.45)
        steps["ground"] = classify_ground(cloud, profile=suggestion["profile"], allow_large=allow_large, method=ground_method,
                                          slope=slope, window=window, allow_unknown_crs=allow_unknown_crs)
        cloud = steps["ground"]["output"]
    j.step("MDT con control de huecos", 0.45, until=0.85)
    steps["dtm"] = create_surface(cloud, kind="dtm", resolution=resolution, method="tin", allow_large=allow_large,
                                  allow_unknown_crs=allow_unknown_crs, **_bl_kwargs(params))
    dtm = steps["dtm"]["output"]
    gc = steps["dtm"].get("gap_control") or {}
    if gc.get("confidence_raster"):
        # W2 (H42): posible ruido bajo tomado como suelo, con la nube clasificada y el MDT final
        from . import lasio
        arr_c = eng.memory_array(Path(cloud))
        if arr_c is None:
            arr_c = lasio.read(Path(cloud), dims=("X", "Y", "Z", "Classification"))
        with rasterio.open(dtm) as ds:
            z_d, T_d, nod_d = ds.read(1), ds.transform, ds.nodata if ds.nodata is not None else -9999.0
        m_low, m_two, i_low = noise.low_review(arr_c, z_d, T_d, nod_d, max_width_m=_gross_low_width(
            eng.current_canonical_tile() or eng.canonical_tile_m(eng.header_density(p))))
        del arr_c, z_d
        m_deep = i_low.pop("_deep_mask")
        steps.setdefault("warnings", []).extend(_low_noise_review(
            Path(dtm), m_low, i_low, gc, gl_xy, (steps.get("noise") or {}).get("statistical", {}).get("gross_low"),
            two=m_two, deep=m_deep))
    if w7_in is None:
        steps["input_ground"] = _w7_inactive(w7_reason)
    else:
        j.step("W7: suelo de la entrada", 0.85)
        with rasterio.open(dtm) as ds:
            z_own, T7, nod7 = ds.read(1), ds.transform, ds.nodata if ds.nodata is not None else -9999.0
            crs7 = ds.crs.to_wkt() if ds.crs else None
        z_in = _w7_tin(w7_in, T7, z_own.shape[1], z_own.shape[0], resolution, output_dir(p))
        del w7_in
        gpkg7 = Path(gc["gaps_vector"]) if gc.get("gaps_vector") else sibling_output(Path(dtm), "huecos", ".gpkg")
        steps["input_ground"], warn7 = _w7_check(z_own, z_in, T7, nod7, crs7, gpkg7)
        if warn7:
            steps.setdefault("warnings", []).append(warn7)
    return _finish_terrain(p, params, started, steps, j, suggestion, use_existing, cloud, dtm, resolution,
                           contour_interval, contour_format, contour_smooth_px, min_closed_length)


def _finish_terrain(p, params, started, steps, j, suggestion, use_existing, cloud, dtm, resolution, contour_interval,
                    contour_format, contour_smooth_px, min_closed_length, extra: dict | None = None) -> list[Any]:
    canon = dict(params.get("canonical") or {})
    if use_existing:
        canon = {"tile_m": None, "source": "no aplica (suelo existente)"}
    elif (steps["ground"].get("parameters") or {}).get("method") not in (None, "smrf", "pmf"):
        canon = {"tile_m": None, "source": "no aplica (CSF no usa la red canónica)"}
    with rasterio.open(dtm, "r+") as ds:      # trazabilidad en el propio MDT (H37)
        ds.update_tags(TOPO_MCP_CANONICAL_TILE_M=str(canon.get("tile_m")), TOPO_MCP_CANONICAL_SOURCE=canon.get("source", ""))
    j.step("Curvas de nivel", 0.85, until=0.95)
    steps["contours"] = make_contours(dtm, interval=contour_interval, output_format=contour_format,
                                      smooth_sigma_px=contour_smooth_px,
                                      min_closed_length=min_closed_length,
                                      simplify_tolerance_m=params.get("simplify_tolerance_m", 0.0),
                                      **_dxf_kwargs(params))
    surface = params.get("surface_format", "none") == "landxml"
    if surface:
        j.step("Superficie LandXML", 0.93)
        steps["surface"] = export_surface(dtm, tin_tolerance_m=params.get("surface_tolerance_m", 0.05))
    overlay = steps["contours"]["file"] if contour_format != "dxf" else None
    j.step("Vista de control", 0.95)
    img = view(dtm, contours_overlay=overlay)[0]
    j.outputs([cloud, dtm, steps["contours"]["file"]] + ([steps["surface"]["file"]] if surface else []))
    summary = {
        "products": {
            "cloud_classified": cloud,
            "dtm": dtm,
            "contours": steps["contours"]["file"],
            **({"surface": steps["surface"]["file"]} if surface else {}),
        },
        "terrain": {k: suggestion[k] for k in ("profile", "description", "reasons", "metrics")},
        "ground_source": "existente" if use_existing else "clasificado por topo-mcp",
        "ground_parameters": steps["ground"].get("parameters"),
        "resolution_m": resolution, "contour_interval_m": contour_interval,
        "ground_classes": steps["ground"].get("classes"),
        "dtm_stats": steps["dtm"]["summary"],
        **({"breaklines": steps["dtm"]["breaklines"]} if steps["dtm"].get("breaklines") else {}),
        "gap_control": {k: v for k, v in steps["dtm"].get("gap_control", {}).items() if k != "largest_gaps"},
        "contours": {k: v for k, v in steps["contours"].items() if k != "file"},
        **({"surface": {k: v for k, v in steps["surface"].items() if k != "file"}} if surface else {}),
        "folder": str(output_dir(p)),
        "canonical": canon,
        "input_ground_check": steps.get("input_ground"),
        **(extra or {}),
    }
    if canon.get("warning"):
        summary.setdefault("warnings", []).append(canon["warning"])
    w1 = None if use_existing else _massive_noise_warning(steps["ground"].get("classes"))
    bq = eng.quickinfo(p).get("bounds") or {}
    area = (bq.get("maxx", 0) - bq.get("minx", 0)) * (bq.get("maxy", 0) - bq.get("miny", 0)) if bq else None
    w4 = _implausible_ground_warning(steps["ground"].get("classes"), area)
    for w_ in ((steps["dtm"].get("breaklines") or {}).get("warnings") or []):                    # H59
        summary.setdefault("warnings", []).append(w_)
    for w_ in ((suggestion.get("warnings") or []) + (steps["ground"].get("warnings") or [])   # H41
               + [x_ for x_ in (w1, w4) if x_] + (steps.get("warnings") or [])):              # H42: W1-W4
        if w_ not in summary.get("warnings", []):
            summary.setdefault("warnings", []).append(w_)
    if "noise" in steps:
        summary["noise"] = {k: v for k, v in steps["noise"].items() if k != "pipeline"}
    log_job("process_terrain", params, [p], [Path(cloud), Path(dtm), Path(steps["contours"]["file"])]
            + ([Path(steps["surface"]["file"])] if surface else []), result=summary, started=started)
    return [img, json.dumps(summary, ensure_ascii=False, default=str)]


def _process_terrain_tiled(p, params, started, steps, j, resolution, contour_interval, profile, ground, remove_noise,
                           ground_method, slope, window, contour_format, contour_smooth_px, min_closed_length,
                           tile_size_m, buffer_m, b, npts, area, allow_unknown_crs, allow_large) -> list[Any]:
    """process_terrain por teselas (F3d): plan al principio, una pasada para repartir, cada tesela
    en memoria (ruido -> suelo -> su ventana del MDT) y control de huecos global con las rejillas
    acumuladas de los núcleos. Los productos son los mismos que sin teselar."""
    import shutil

    import numpy as np
    import pdal
    from rasterio.windows import Window

    from . import ground as _ground_mod   # el parámetro «ground» tapa al módulo
    from . import lasio
    j.step("Analizando el terreno (muestra por bloques)", 0.0)
    suggestion = profiles.suggest(p)
    if profile != "auto":
        suggestion["profile"] = profile
    resolution = resolution or suggestion["recommended_dtm_resolution_m"]
    contour_interval = contour_interval or suggestion["recommended_contour_interval_m"]
    _check_positive(resolution=resolution)
    counts = lasio.class_counts(p)
    total = sum(counts.values()) or 1
    ground_pct = 100 * sum(v for k, v in counts.items() if k.startswith("2 ")) / total
    use_existing = ground == "existing" or (ground == "auto" and ground_pct >= 5)
    if ground == "existing" and ground_pct == 0:
        raise ToolError("ground='existing' pero la nube no tiene puntos de suelo (clase 2).")
    w7_reason = _w7_reason(use_existing, ground_pct)
    transform, w, h = quality.grid_from_bounds(b["minx"], b["miny"], b["maxx"], b["maxy"], resolution)
    if w * h > 400e6:
        raise ToolError(f"Saldrían ~{w * h / 1e6:.0f} millones de celdas; aumenta la resolución.")
    bl = None
    if params.get("breaklines") is not None:   # H59: las mismas líneas densificadas para todas las teselas
        from . import breaklines as _blm
        bl = _breaklines_prepare(params["breaklines"], params.get("breakline_spacing_m"),
                                 params.get("breakline_clearance_m"), resolution, p,
                                 {"origin_x": transform.c, "origin_y": transform.f - h * resolution, "width": w,
                                  "height": h})
        bl_lp = _blm.line_points(bl["prep"])
        bl_uv = np.zeros(len(bl["prep"].user_vertices), dtype=[("X", "f8"), ("Y", "f8")])
        bl_uv["X"], bl_uv["Y"] = bl["prep"].user_vertices[:, 0], bl["prep"].user_vertices[:, 1]
        _bp, _bs = bl["prep"].pts, bl["prep"].segs
        bl_mid = np.zeros(len(_bs), dtype=[("X", "f8"), ("Y", "f8")])
        bl_mid["X"] = 0.5 * (_bp[_bs[:, 0], 0] + _bp[_bs[:, 1], 0])
        bl_mid["Y"] = 0.5 * (_bp[_bs[:, 0], 1] + _bp[_bs[:, 1], 1])
        bl_res = np.full(len(bl_uv), np.nan)
        bl_cor = {"removed": 0, "gabriel_violations": 0, "gabriel_violation_xy": []}
    # (ii-b): las teselas de F3d agrupan teselas canónicas de SMRF y su buffer las cubre enteras
    gp_c, _ = profiles.resolve(suggestion["profile"], p, {"window": window})
    window_c = float(gp_c["window"])
    # H37: red canónica según la densidad de CABECERA de la nube de entrada (umbrales fijos, antes de leer);
    # todas las teselas usan la misma, aunque la cabecera de cada tesela temporal dé otra densidad.
    canon_m = eng.current_canonical_tile() or eng.canonical_tile_m(npts / area if area else None)
    # El buffer de F3d cubre el de las teselas canónicas (H39, palanca 5: con la red de ≤ 125 m es 2·window, ≥ 20 m);
    # tile_buffer_m explícito solo puede ampliarlo.
    canon_b = eng.canonical_buffer(window_c, canon_m)
    buffer_m = canon_b if buffer_m is None else max(float(buffer_m), canon_b)
    side_req = float(tile_size_m) if tile_size_m else _tiling.tile_side(npts, area, buffer_m)
    side = _tiling.lattice_side(side_req, canon_m)
    fit = _tiling.check_tile_memory(npts, area, side, buffer_m)
    if not fit["fits"] and not allow_large:
        raise ToolError(
            f"{p.name}: ni la tesela mínima cabe en memoria. Con la red canónica de {canon_m:g} m (densidad de "
            f"cabecera ~{npts / area:.0f} pts/m²) cada tesela de {side:g} m con {buffer_m:g} m de buffer tendría "
            f"~{fit['points'] / 1e6:.0f} M de puntos y necesitaría ~{fit['estimated_gb']} GB; hay "
            f"{fit['available_gb']} GB disponibles. No se ha escrito nada. Libera memoria o recorta la nube (clip); "
            "allow_large=True lo intenta igualmente.")
    tiles = _tiling.plan(b, resolution, side, buffer_m, transform, w, h, lattice_m=canon_m)
    method = ground_method or suggestion["ground_params"].get("method", "smrf")
    out_cloud = _out_cloud(p, "suelo_existente" if use_existing else f"suelo_{method}", "laz")
    tdir = output_dir(p) / f"{out_cloud.stem}_teselas_tmp"
    tdir.mkdir(parents=True, exist_ok=False)
    crs = eng.srs_of_cloud(p)
    dtm = new_output(out_cloud, f"dtm_{resolution:g}m", ".tif")
    # Escritura atómica: la nube y el MDT se escriben en temporales y se renombran solo si terminan todas las
    # teselas. Si algo falla, se borran: nunca queda un producto parcial con nombre de producto final.
    cloud_part = tdir / f"{out_cloud.stem}.parcial.laz"
    dtm_part = tdir / f"{dtm.stem}.parcial.tif"
    try:
        j.step(f"Repartiendo en {len(tiles)} teselas (una pasada)", 0.03)
        files = [tdir / f"t_{t.i}_{t.j}.laz" for t in tiles]
        npt = lasio.split(p, [t.buffered for t in tiles], files)
        steps["tiling"] = {**_tiling.describe(tiles, side, buffer_m, [c for c in npt if c]),
                           "canonical_tile_m": canon_m, "requested_side_m": side_req,
                           "header_density_pts_m2": round(npts / area, 1) if area else None}
        prof = {"driver": "GTiff", "width": w, "height": h, "count": 1, "dtype": "float32", "nodata": -9999.0,
                "crs": rasterio.crs.CRS.from_wkt(crs.to_wkt()) if crs else None, "transform": transform,
                "tiled": True, "compress": "deflate", "predictor": 3, "num_threads": "all_cpus"}
        with rasterio.open(dtm_part, "w", **prof) as ds:
            ds.write(np.full((h, w), -9999.0, np.float32), 1)
        noise_thr = noise_origin = None
        if remove_noise and not use_existing:
            # Pasada 1 (F3d): el umbral del ruido estadístico (media + 2,5σ de la distancia media a 8
            # vecinas) y el origen de su rejilla de 5 m son GLOBALES en la nube completa. Se acumulan
            # con los núcleos de cada tesela (las vecinas salen de la tesela con buffer).
            j.step("Ruido: umbral global (pasada 1)", 0.04)
            n_, s1, s2, mx, my = 0, 0.0, 0.0, np.inf, np.inf
            for t, f, n in zip(tiles, files, npt):
                if n == 0:
                    continue
                arr = lasio.read(f, dims=("X", "Y", "Z", "Classification"))   # H37: solo lo que usa
                idx, md = noise.mean_knn_distance(arr, 8)
                # H39: la pasada 2 reutiliza estas distancias (misma tesela, mismos puntos y orden): idéntico al bit
                np.save(tdir / f"{f.stem}_knn.npy", md)
                core_c = _tiling.core_mask(arr[idx], t, tiles)
                md = md[core_c]
                n_ += md.size; s1 += float(md.sum()); s2 += float((md.astype(np.float64) ** 2).sum())
                if core_c.any():
                    mx = min(mx, float(arr["X"][idx][core_c].min())); my = min(my, float(arr["Y"][idx][core_c].min()))
                del arr
            mean = s1 / max(n_, 1)
            noise_thr = mean + 2.5 * float(np.sqrt(max(s2 / max(n_, 1) - mean * mean, 0.0)))
            noise_origin = (mx, my)
            steps["noise"] = {"in_memory": True, "tiled": True, "threshold_m": round(noise_thr, 4)}
        app = lasio.Appender(cloud_part, like=p)
        grids, cls_total, refine_tiles, params_used = None, {}, [], None
        unstable_g = np.zeros((h, w), bool)
        z_in_g = np.full((h, w), -9999.0, np.float32) if w7_reason is None else None   # W7: TIN del suelo de entrada
        from affine import Affine
        failed_g = np.zeros((h, w), bool)
        lowrev_g = np.zeros((h, w), bool)          # W2 (H42)
        two_g = np.zeros((h, w), bool)             # dos superficies (H42-c)
        deep_g = np.zeros((h, w), bool)            # depresiones reales > 20 m (solo salida)
        deep_l: set = set()
        gl_xy_tiles: list = []                      # W3 (H42): lo marcado por gross_low en cada núcleo
        gl_n_tiles = 0
        lowrev_info: dict[str, int] = {}
        failed_tiles: list[dict] = []
        tile_warnings: list[str] = []
        try:
            for k, (t, f, n) in enumerate(zip(tiles, files, npt)):
                if n == 0:
                    f.unlink(missing_ok=True)
                    continue
                j.step(f"Tesela {k + 1}/{len(tiles)}", 0.05 + 0.75 * k / len(tiles),
                       until=0.05 + 0.75 * (k + 1) / len(tiles))
                # H37: comprobación con los puntos REALES de la tesela y la memoria disponible AHORA (física y
                # comprometida): la densidad no es uniforme y otras aplicaciones pueden haber crecido. Si no cabe,
                # error limpio (sin productos parciales) en vez de que el proceso muera por falta de memoria.
                fit_k = batch.check_memory(int(n), None, f.name, allow_large=True,
                                           bytes_per_point=batch.TILE_BYTES_PER_POINT_PEAK)
                if not fit_k["fits"] and not allow_large:
                    raise ToolError(
                        f"{p.name}: la tesela {k + 1}/{len(tiles)} ({f.stem}, {n:,} puntos con su buffer) necesita "
                        f"~{fit_k['estimated_gb']} GB y ahora hay {fit_k['available_gb']} GB disponibles (memoria física "
                        "y comprometida). No se ha escrito ningún producto. Libera memoria (cierra otras aplicaciones) y "
                        "repite; allow_large=True lo intenta igualmente.")
                arr = lasio.read(f, dims=lasio.TILE_DIMS)   # H37 (palanca 2): solo las dimensiones que se usan
                # W7 (H55): el suelo de la ENTRADA de la tesela (con su buffer), antes de tocar las clases
                g_in = _ground_mod.tin_points(arr[arr["Classification"] == 2]) if z_in_g is not None else None
                try:
                    with eng.memory_scope(), eng.canonical_lattice(canon_m):
                        if not use_existing:
                            if remove_noise:
                                kf = tdir / f"{f.stem}_knn.npy"
                                md_k = np.load(kf) if kf.exists() else None
                                arr, ninfo, _ = _noise_statistical(arr, 8, 2.5, True, False, threshold=noise_thr,
                                                                   origin=noise_origin, mean_d=md_k,
                                                                   max_width_m=_gross_low_width(canon_m))
                                xy_k = ninfo.pop("_gross_low_xy", None)
                                if xy_k is not None:          # W3: solo lo marcado en el núcleo de la tesela
                                    xy_k = xy_k[_tiling.core_mask({"X": xy_k[:, 0], "Y": xy_k[:, 1]}, t, tiles)]
                                    gl_xy_tiles.append(xy_k)
                                    gl_n_tiles += len(xy_k)
                                del md_k
                                kf.unlink(missing_ok=True)
                            eng.keep_in_memory(f, arr, consumable=True)   # H37: classify_ground sin copia
                            # allow_large=True: la memoria de la tesela ya se comprobó en el plan (check_tile_memory) y
                            # su array ya está cargado; la guardia de la cabecera lo contaría dos veces (H37).
                            with eng.memory_only_outputs():   # la nube de la tesela no se escribe: se usa de memoria
                                g = classify_ground(str(f), profile=suggestion["profile"], method=ground_method,
                                                    slope=slope, window=window, allow_unknown_crs=allow_unknown_crs,
                                                    allow_large=True)
                            arr = eng.memory_array(g["output"])
                            Path(g["output"]).unlink(missing_ok=True)
                            params_used = g.get("parameters")
                            refine_tiles.append({"tile": [t.i, t.j], **{q: (g.get("refine") or {}).get(q) for q in
                                                                           ("ground_before", "ground_after")}})
                            tile_warnings += [w_ for w_ in g.get("warnings") or [] if w_ not in tile_warnings]
                except Exception as e:  # noqa: BLE001 - H41(a): una tesela mala no tumba el resto
                    if isinstance(e, MemoryError):
                        raise
                    # La tesela queda sin suelo y su núcleo en NoData (no se interpola a través de ella); sus puntos
                    # se entregan con la clase de entrada sin suelo (el ruido marcado en la nube se conserva).
                    failed_tiles.append({"tile": [t.i, t.j], "error": str(e)})
                    failed_g[t.row0:t.row0 + t.nrows, t.col0:t.col0 + t.ncols] = True
                    j.warning(f"Tesela {t.i},{t.j}: sin suelo por un fallo ({e}); su núcleo queda sin cota (H41).")
                    arr = lasio.read(f, dims=lasio.TILE_DIMS)
                    c_ = arr["Classification"]
                    arr["Classification"] = np.where((c_ == 7) | (c_ == 18), c_, 1).astype(c_.dtype)
                    kf = tdir / f"{f.stem}_knn.npy"
                    kf.unlink(missing_ok=True)
                # H37 (palanca 2): el núcleo se escribe releyendo la tesela por bloques con la clase calculada (todos
                # los campos del original intactos); en memoria solo están las dimensiones mínimas.
                app.copy_with_classes(f, arr["Classification"],
                                      lambda x, y: _tiling.core_mask({"X": x, "Y": y}, t, tiles))
                core_m = _tiling.core_mask(arr, t, tiles)
                cc = arr["Classification"][core_m]
                for c_, v in zip(*np.unique(cc, return_counts=True)):
                    cls_total[int(c_)] = cls_total.get(int(c_), 0) + int(v)
                grids = quality.bin_grids(arr[core_m & (arr["Classification"] != 7) & (arr["Classification"] != 18)],
                                          transform, w, h, into=grids)
                gpts = _ground_mod.tin_points(arr[arr["Classification"] == 2])
                if bl is not None and len(gpts):
                    # H59: residuos de los vértices del núcleo, pasillo y puntos de la línea de la tesela con buffer
                    from scipy.spatial import cKDTree as _KD
                    gxy = np.c_[gpts["X"], gpts["Y"]]
                    gtree = _KD(gxy)
                    vm = _tiling.core_mask(bl_uv, t, tiles)
                    rk = _blm.residuals(bl["prep"], gpts, gtree, mask=vm)
                    bl_res[vm] = rk[vm]
                    cor_k = _blm.corridor(gxy, bl["prep"], bl["clearance"], gtree,
                                          seg_mask=_tiling.core_mask(bl_mid, t, tiles))
                    bl_cor["removed"] += int((~cor_k["keep"] & _tiling.core_mask(gpts, t, tiles)).sum())
                    bl_cor["gabriel_violations"] += cor_k["gabriel_violations"]
                    bl_cor["gabriel_violation_xy"] += cor_k.get("gabriel_violation_xy", [])
                    bx0, by0, bx1, by1 = t.buffered
                    lin = (bl_lp["X"] >= bx0) & (bl_lp["X"] <= bx1) & (bl_lp["Y"] >= by0) & (bl_lp["Y"] <= by1)
                    gpts = np.concatenate([gpts[cor_k["keep"]], bl_lp[lin]])
                    del gxy, gtree, cor_k
                # W2 (H42): lo que necesita los puntos se calcula aquí, con la tesela y su buffer, antes de liberarla
                low_prep = noise.low_review_prepare(arr[["X", "Y", "Z", "Classification"]],
                                                    max_width_m=_gross_low_width(canon_m))
                # H37: el TIN y H31 solo necesitan los puntos de suelo; la tesela y su núcleo se liberan antes
                # (con nubes DJI, el pico de la tesela estaba en H31 con todo esto aún en memoria).
                del arr, core_m, cc
                if len(gpts) >= 3:
                    tif = tdir / f"t_{t.i}_{t.j}_dtm.tif"
                    face = {"type": "filters.faceraster", "resolution": resolution, "origin_x": t.core[0],
                            "origin_y": t.core[1], "width": t.ncols, "height": t.nrows}
                    tin_pipe = pdal.Pipeline(json.dumps([{"type": "filters.delaunay"}, face,
                                                         {"type": "writers.raster", "filename": str(tif),
                                                          "data_type": "float32", "nodata": -9999}]), arrays=[gpts])
                    tin_pipe.execute()
                    with rasterio.open(tif) as src_t:
                        z = src_t.read(1); tT = src_t.transform
                    # H31 por tesela con la MISMA malla del ráster (H39: sin segunda triangulación)
                    z, unst, _ = _tin_h31_arrays(gpts, z, tT, face, resolution, mesh=tin_pipe.meshes[0])
                    del tin_pipe
                    unstable_g[t.row0:t.row0 + t.nrows, t.col0:t.col0 + t.ncols] = unst
                    m_low, m_two, i_low = noise.low_review_apply(low_prep, z, tT, -9999.0)
                    lowrev_g[t.row0:t.row0 + t.nrows, t.col0:t.col0 + t.ncols] |= m_low
                    two_g[t.row0:t.row0 + t.nrows, t.col0:t.col0 + t.ncols] |= m_two
                    deep_g[t.row0:t.row0 + t.nrows, t.col0:t.col0 + t.ncols] |= i_low.pop("_deep_mask")
                    for d_ in i_low.pop("deep_depressions"):
                        deep_l.add((d_["depth_m"], d_["walls_frac"]))
                    for q_, v_ in i_low.items():
                        lowrev_info[q_] = lowrev_info.get(q_, 0) + v_
                    with rasterio.open(dtm_part, "r+") as ds:
                        ds.write(z, 1, window=Window(t.col0, t.row0, t.ncols, t.nrows))
                    tif.unlink(missing_ok=True)
                    del z, unst
                if g_in is not None:
                    # W7: el mismo TIN y la misma ventana del núcleo que el MDT propio de la tesela
                    z_in_g[t.row0:t.row0 + t.nrows, t.col0:t.col0 + t.ncols] = _w7_tin(
                        g_in, Affine(resolution, 0.0, t.core[0], 0.0, -resolution, t.core[1] + t.nrows * resolution),
                        t.ncols, t.nrows, resolution, tdir)
                del gpts, g_in   # nada de esta tesela sigue vivo mientras se lee la siguiente
                f.unlink(missing_ok=True)
        finally:
            app.close()
        if grids is None or grids["ground"].sum() == 0:
            raise ToolError("No quedó suelo (clase 2) en ninguna tesela."
                            + (f" Fallaron {len(failed_tiles)} teselas: {failed_tiles[0]['error']}" if failed_tiles else ""))
        if bl is not None:   # H59: con todos los vértices evaluados; se detiene antes de entregar nada
            _blm.gabriel_error(bl_cor["gabriel_violations"], bl_cor["gabriel_violation_xy"])   # (e)
            bl["residuals"] = bl_res
            bl["datum"] = _blm.datum_check(bl_res, bool(params.get("allow_breakline_offset")))
            bl["corridor"] = {**bl_cor, "gabriel_violation_xy": bl_cor["gabriel_violation_xy"][:10]}
            quality.add_extra_ground(grids, bl_lp, transform, w, h)
        # Todas las teselas terminaron: ahora sí, a sus nombres finales
        cloud_part.replace(out_cloud)
        dtm_part.replace(dtm)
    finally:
        shutil.rmtree(tdir, ignore_errors=True)   # si falló, se lleva también la nube y el MDT parciales
    labels = {f"{c} {eng.ASPRS_CLASSES.get(c, 'Usuario')}": v for c, v in sorted(cls_total.items())}
    steps["ground"] = {"output": str(out_cloud), "classes": labels, "parameters": params_used,
                       "refine_tiles": refine_tiles}
    j.step("MDT: relleno y control de huecos (global)", 0.82, until=0.85)
    filled = terrain.fill_nodata(dtm, 20)
    review = [{"mask": failed_g, "layer": "tesela_fallida", "tipo": "tesela_fallida", "nodata": True,
               "aviso": "tesela sin suelo por un fallo de la clasificación: sin cota, no interpolada (H41)"}]
    gc = _apply_gap_control(out_cloud, dtm, "mask_large", 100.0, 5.0, grids=grids, unstable=unstable_g,
                            review_layers=review)
    if failed_tiles:
        steps["tiling"]["failed_tiles"] = failed_tiles
        tile_warnings.append(f"{len(failed_tiles)} de {len(tiles)} teselas fallaron y quedan sin cota en su núcleo "
                             "(capa tesela_fallida del GPKG de huecos, H41): "
                             + "; ".join(f"{q['tile']}: {q['error']}" for q in failed_tiles))
    steps["ground"]["warnings"] = tile_warnings
    xy_all = np.concatenate(gl_xy_tiles) if gl_xy_tiles else None
    nn_total = sum(v for c_, v in cls_total.items() if c_ not in (7, 18)) + gl_n_tiles
    marked_info = None
    if xy_all is not None and len(xy_all):
        marked_info = {"marked": int(len(xy_all)), "pct": round(100 * len(xy_all) / max(nn_total, 1), 4),
                       "bbox": [round(float(v), 2) for v in (*xy_all.min(axis=0), *xy_all.max(axis=0))]}
    review_info = {**(lowrev_info or {"ground_points_below_ring": 0, "two_surfaces_cells": 0}),
                   "deep_depressions": [{"depth_m": a_, "walls_frac": b_} for a_, b_ in sorted(deep_l)]}
    steps.setdefault("warnings", []).extend(_low_noise_review(
        dtm, lowrev_g & ~failed_g, review_info, gc, xy_all, marked_info, two=two_g & ~failed_g,
        deep=deep_g & ~failed_g))
    if z_in_g is None:
        steps["input_ground"] = _w7_inactive(w7_reason)
    else:
        with rasterio.open(dtm) as ds:
            z_own = ds.read(1)
        gpkg7 = Path(gc["gaps_vector"]) if gc.get("gaps_vector") else sibling_output(Path(dtm), "huecos", ".gpkg")
        steps["input_ground"], warn7 = _w7_check(z_own, z_in_g, transform, -9999.0, crs.to_wkt() if crs else None, gpkg7)
        del z_own, z_in_g
        if warn7:
            steps.setdefault("warnings", []).append(warn7)
    steps["dtm"] = {"output": str(dtm), "filled_cells": filled, "gap_control": gc, "summary": terrain.raster_stats(dtm)}
    outs = [dtm, Path(gc["confidence_raster"])] + ([Path(gc["gaps_vector"])] if gc.get("gaps_vector") else [])
    if bl is not None:
        _breaklines_finish(bl, steps["dtm"], Path(gc.get("gaps_vector") or sibling_output(Path(dtm), "huecos", ".gpkg")),
                           Path(dtm), outs)
    log_job("create_surface", {"path": str(out_cloud), "kind": "dtm", "resolution": resolution, "method": "tin",
                               "tiled": True}, [out_cloud], outs, result=steps["dtm"], started=started)
    return _finish_terrain(p, params, started, steps, j, suggestion, use_existing, str(out_cloud), str(dtm),
                           resolution, contour_interval, contour_format, contour_smooth_px, min_closed_length,
                           extra={"tiling": steps["tiling"]})


# --------------------------------------------------------------------------- avanzado

@tool(dashboard=False)
def list_pdal_stages(contains: str = "") -> list[dict[str, str]]:
    """Lista las etapas PDAL disponibles (filtra por texto, p. ej. 'filters.' o 'hag')."""
    return eng.list_stages(contains)


@tool()
def run_pipeline(stages: list[dict[str, Any]]) -> dict[str, Any]:
    """Ejecuta un pipeline PDAL personalizado (lista de etapas JSON) para casos fuera del catálogo.
    Se valida antes de ejecutar: etapas existentes, sin código arbitrario, entradas existentes y
    salidas nuevas dentro de topo_out de la primera entrada. Las rutas relativas de los escritores
    se resuelven dentro de esa carpeta topo_out."""
    import copy

    params = {"stages": copy.deepcopy(stages)}
    started = time.time()
    readers = [s for s in stages if isinstance(s, dict) and str(s.get("type", "")).startswith("readers.")]
    if not readers:
        raise ToolError("El pipeline no tiene lector (readers.*).")
    for s in readers:
        if not s.get("filename"):
            raise ToolError(f"El lector {s['type']} necesita 'filename' (archivo de entrada existente).")
        s["filename"] = str(resolve_input(str(s["filename"])))
    first = Path(readers[0]["filename"])
    out_dir = output_dir(first)
    for s in stages:
        if isinstance(s, dict) and str(s.get("type", "")).startswith("writers.") and s.get("filename"):
            fn = Path(str(s["filename"])).expanduser()
            s["filename"] = str(fn if fn.is_absolute() else out_dir / fn)
    res = eng.run(stages, allowed_out=out_dir)
    outs = [Path(s["filename"]) for s in stages if str(s.get("type", "")).startswith("writers.")]
    result = {"points_processed": res["points"], "outputs": [str(o) for o in outs],
              "warnings": res["warnings"]}
    log_job("run_pipeline", params, [first], outs, pipeline=stages, result=result, started=started)
    return result


@tool(dashboard=False)
def job_history(folder: str, last: int = 20) -> list[dict[str, Any]]:
    """Últimas operaciones registradas en <folder>/topo_out/jobs.jsonl (trazabilidad del trabajo). Una línea dañada (p. ej.
    truncada por un corte a mitad de escritura) se omite y se avisa con su número de línea en un último elemento
    {"warnings": [...]}; sin líneas dañadas, la lista es solo de entradas."""
    d = Path(folder)
    d = d if d.name == "topo_out" else d / "topo_out"
    warns: list[str] = []
    out = read_jobs(d, last, warns)
    return out + [{"warnings": warns}] if warns else out


@tool()
def qc_delivery(paths: list[str] | str, spec: dict[str, Any] | None = None, aoi: str | None = None,
                void_exclusions: list[str] | str | None = None, density_cell_m: float = 10.0,
                void_cell_m: float | None = None, swath_cell_m: float = 2.0, overlap_classes: list[int] | None = None,
                noise_classes: list[int] | None = None, swath_max_slope_pct: float = 10.0, swath_max_roughness_m: float = 0.05,
                allow_unknown_crs: bool = False, flight_azimuth_deg: dict[str, float] | None = None) -> dict[str, Any]:
    """Control de calidad de una entrega LiDAR tal como se entrega (H60): ¿la nube cumple lo que dice el contrato?
    - paths: un archivo, una lista o una carpeta de LAS/LAZ; se tratan como una sola entrega. Los archivos no se modifican
      y se leen por bloques (una entrega mayor que la RAM no se carga entera).
    - Inventario por archivo: versión, formato, CRS, puntos, extensión, escalas, tiempo GPS, clases, retornos, franjas
      (PointSourceId), withheld, synthetic, overlap y validez (retornos incoherentes o en 0, clase 0, PointSourceId 0, puntos
      fuera de la extensión, puntos por retorno de la cabecera, duplicados de posición y de posición y tiempo). Los defectos
      se informan sin detener la entrega. CRS distintos o geográficos son un error; si ningún archivo declara CRS también,
      salvo allow_unknown_crs; un archivo sin CRS lejos de los demás, también.
    - Densidad: primeros retornos por m² y celda (density_cell_m), sin withheld, sin solape (bit overlap u overlap_classes,
      por defecto [12]) y sin ruido (noise_classes, por defecto [7, 18]). Se informan siempre tres lecturas: primeros
      retornos, suelo (clase 2) y todos los puntos.
    - aoi: polígono del contrato (WKT o archivo). Sin él, el área es la huella con datos y los huecos exteriores no se
      pueden evaluar.
    - Huecos: componentes conexas (8 vecinos) de celdas del área sin primeros retornos (sin withheld ni ruido; el solape sí
      cuenta, porque son medidas de la otra franja). void_cell_m por defecto:
      max(1 m, 2/√densidad media), redondeado hacia arriba a múltiplos de 0,5 m. void_exclusions: polígonos (WKT o archivos:
      agua, zonas pactadas) que no cuentan como hueco; se declaran su número y su área.
    - Desajuste entre franjas: en celdas (swath_cell_m) con exactamente dos franjas, un plano por franja con retornos únicos
      y ≥ 4 puntos, solo en celdas lisas (swath_max_slope_pct, swath_max_roughness_m). d = franja de PointSourceId
      menor − mayor. Con una sola franja, «no evaluable».
    - ANPS y regularidad por franja: primeros retornos en el 95 % central de la franja; ANPS = 1/√ANPD (celdas de 1 m);
      regularidad = % de celdas de 2 × ANPS con al menos un punto. El eje de vuelo se estima del tiempo GPS (puede
      sesgarse en teselas recortadas); flight_azimuth_deg = {PointSourceId: grados desde el norte} lo fija y se declara.
    - Retornos por pulso: indicador sin veredicto, porque el filtrado del proveedor y los sensores multihaz lo alteran.
    - spec: requisitos del contrato, todos opcionales: min_density_pts_m2 con density_basis OBLIGATORIA ('primeros_retornos',
      'suelo' o 'todos'), min_density_pass_pct (porcentaje de celdas que deben cumplir; sin él se evalúa la media),
      max_void_area_m2, max_swath_rmsd_m, max_swath_abs_mean_m, min_regularity_pct, required_classes, allowed_classes,
      required_crs, min_las_version, required_point_formats. Una clave desconocida es un error.
      NO HAY UMBRALES NORMATIVOS POR DEFECTO: sin spec, solo se mide («sin especificación: solo mediciones»).
    - Veredicto: cada requisito da CUMPLE, NO CUMPLE o NO EVALUABLE, con el valor medido, el exigido y el motivo; el valor igual
      al exigido cumple. Global: NO CUMPLE si alguno falla; NO EVALUABLE si ninguno falla y alguno no se pudo evaluar; CUMPLE
      solo si todos cumplen.
    Salidas en topo_out: *_qc.json, *_qc.txt, *_qc_archivos.csv, *_qc_densidad.tif, *_qc_huecos.gpkg y *_qc_franjas.tif."""
    params = dict(locals())
    started = time.time()
    from . import qc
    chk = qc.check_spec(spec)
    for name, v in (("density_cell_m", density_cell_m), ("swath_cell_m", swath_cell_m), ("swath_max_slope_pct", swath_max_slope_pct),
                    ("swath_max_roughness_m", swath_max_roughness_m)):
        if not (v > 0 and math.isfinite(v)):
            raise ToolError(f"{name} debe ser > 0.")
    if void_cell_m is not None and not (void_cell_m > 0 and math.isfinite(void_cell_m)):
        raise ToolError("void_cell_m debe ser > 0.")
    if isinstance(paths, str) and Path(paths).is_dir():
        d = resolve_input_dir(paths)
        files = sorted(f for f in d.iterdir() if f.is_file() and f.suffix.lower() in (".las", ".laz"))
        base = d.name
    else:
        files = [resolve_input(x) for x in ([paths] if isinstance(paths, str) else paths)]
        base = None
    if not files:
        raise ToolError("No hay archivos .las/.laz en la entrega.")
    if base is None and len(files) > 1:
        base = files[0].parent.name
    out_json = new_output(files[0], "qc", ".json", name=f"{base}_qc" if base else None)
    j = progress.current()
    excl = [void_exclusions] if isinstance(void_exclusions, str) else list(void_exclusions or [])
    az: dict[int, float] = {}
    for k, v in (flight_azimuth_deg or {}).items():
        try:
            az[int(k)] = float(v)
        except (TypeError, ValueError):
            raise ToolError("flight_azimuth_deg debe ser {PointSourceId: grados desde el norte}.") from None
        if not math.isfinite(az[int(k)]):
            raise ToolError("flight_azimuth_deg: los grados deben ser números finitos.")
    res, outs = qc.run(files, out_json, chk, aoi, excl, density_cell_m, void_cell_m, swath_cell_m,
                       [12] if overlap_classes is None else list(overlap_classes),
                       [7, 18] if noise_classes is None else list(noise_classes), swath_max_slope_pct, swath_max_roughness_m,
                       allow_unknown_crs, step=lambda label, pct: j.step(label, pct), flight_azimuth_deg=az)
    for o in outs:
        j.output(o)
    log_job("qc_delivery", params, files, outs, result=res, started=started)
    return res


@tool()
def cross_validate_dtm(paths: list[str] | str, aoi: str | None = None, resolution: float = 0.5,
                       block_sizes_m: list[float] | None = None, holdout_fraction: float = 0.10, repeats: int = 3,
                       seed: int = 0, tin_max_edge_m: float | None = None, method: str = "tin",
                       breaklines: str | None = None, allow_unknown_crs: bool = False) -> dict[str, Any]:
    """Validación cruzada del MDT por bloques (H60 paso 2): cuánto se equivoca el MDT según la distancia al suelo medido.
    *_confianza.tif da la distancia de cada celda al suelo; esto mide el error que cabe esperar a esa distancia, con los
    datos de la propia entrega. Error de predicción del MDT frente a puntos de suelo retenidos: incluye el ruido de los
    propios puntos; NO es exactitud absoluta (eso es check_accuracy con puntos de control): un sesgo común a todos los
    puntos (datum, desplazamiento del vuelo) no se ve.
    - paths: un archivo, una lista o una carpeta de LAS/LAZ adyacentes (como qc_delivery); aoi: polígono WKT o archivo.
      Se usan los puntos de clase 2 que no son withheld (dentro del aoi), leídos por bloques.
    - Misma cadena que create_surface(kind='dtm', method='tin', fill_gaps=False, gap_control=False): tin_points,
      filters.delaunay y filters.faceraster en la rejilla anclada de resolution, con la huella de los datos; sin retener
      nada, ese MDT es idéntico al bit. La predicción es la bilineal de check_accuracy. No se aplican el control de huecos
      ni las líneas de quiebre. tin_max_edge_m como en create_surface. Solo method='tin'; otro método o breaklines: error.
    - Retención: siempre al azar (referencia, «optimista: casi no mide lejos de los datos») y por bloques cuadrados de
      lado B (block_sizes_m, por defecto [5, 10, 20, 40]; múltiplos de resolution) anclados a múltiplos de B. Cada punto
      (al azar) o cada bloque se retiene con probabilidad holdout_fraction (0 < f ≤ 0,5), con todos sus puntos de suelo;
      repeats repeticiones; con la misma seed el resultado es idéntico.
    - e = MDT − punto (positivo: el MDT queda arriba). d = distancia horizontal del punto retenido al punto de suelo
      conservado más cercano. Un punto sin predicción (fuera de la triangulación, en un triángulo excluido por
      tin_max_edge_m o en una celda sin dato) se cuenta aparte: retenidos = con predicción + sin predicción.
    - Por configuración: retenidos, con y sin predicción, bloques retenidos, RMSE, sesgo, mediana y P95 de |e|, P50 y
      máximo de d, y mínimo y máximo de RMSE y sesgo entre repeticiones. Tabla por distancia, intervalos fijos
      [0, 0,5, 1, 2, 3, 5, 7,5, 10, 15, 20, 30, ∞) m: n y RMSE solo con n ≥ 30 (con menos, «insuficiente»).
    - Área del MDT por distancia: fracción del área (aoi o huella) en cada intervalo, con todos los puntos de suelo; la
      misma magnitud que la banda 1 de *_confianza.tif, de centro de celda a centro de celda con suelo: toma valores
      discretos (0, res, res·√2, 2·res…) y un valor justo en un límite cae en el intervalo superior (a 0,5 m, las vecinas
      de una celda con suelo caen en [0,5, 1)). La d de la tabla de error es de punto a punto y continua; las dos pueden
      diferir hasta res·√2/2. El error a una distancia depende del tamaño del vacío (un modelo
      universal de error por distancia no existe): se lee por tamaño de bloque, junto a esa fracción de área.
    - Sin veredicto ni umbral. Salidas en topo_out: *_xval.json, *_xval_tabla.csv (configuración × intervalo) y
      *_xval_rmse.png (RMSE frente a distancia; una curva por B y la de azar punteada)."""
    params = dict(locals())
    started = time.time()
    from . import xval
    if method != "tin":
        raise ToolError(f"cross_validate_dtm solo valida el MDT TIN (method='tin'); '{method}' no está en este paso.")
    if breaklines is not None:
        raise ToolError("cross_validate_dtm no usa líneas de quiebre en este paso: valida el MDT TIN de los puntos de suelo.")
    if not (isinstance(resolution, (int, float)) and math.isfinite(resolution) and resolution > 0):
        raise ToolError("resolution debe ser > 0.")
    if not (isinstance(holdout_fraction, (int, float)) and 0 < holdout_fraction <= 0.5):
        raise ToolError("holdout_fraction debe cumplir 0 < f ≤ 0,5.")
    if isinstance(repeats, bool) or not isinstance(repeats, int) or repeats < 1:
        raise ToolError("repeats debe ser un entero ≥ 1.")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ToolError("seed debe ser un entero.")
    if tin_max_edge_m is not None:
        _check_positive(tin_max_edge_m=tin_max_edge_m)
    sizes = [5.0, 10.0, 20.0, 40.0] if block_sizes_m is None else list(block_sizes_m)
    for b in sizes:
        if isinstance(b, bool) or not isinstance(b, (int, float)) or not (math.isfinite(b) and b > 0):
            raise ToolError("block_sizes_m: cada tamaño debe ser un número > 0.")
        k = b / resolution
        if k < 1 - 1e-9 or abs(k - round(k)) > 1e-9 * max(1.0, k):
            raise ToolError(f"block_sizes_m: {b:g} m no es múltiplo de la resolución ({resolution:g} m); los bloques deben "
                            "caer en la rejilla anclada del MDT.")
    if len(set(float(b) for b in sizes)) != len(sizes):
        raise ToolError("block_sizes_m tiene tamaños repetidos.")
    sizes = [float(b) for b in sizes]
    if isinstance(paths, str) and Path(paths).is_dir():
        d = resolve_input_dir(paths)
        files = sorted(f for f in d.iterdir() if f.is_file() and f.suffix.lower() in (".las", ".laz"))
        base = d.name
    else:
        files = [resolve_input(x) for x in ([paths] if isinstance(paths, str) else paths)]
        base = None
    if not files:
        raise ToolError("No hay archivos .las/.laz en la entrega.")
    if base is None and len(files) > 1:
        base = files[0].parent.name
    out_json = new_output(files[0], "xval", ".json", name=f"{base}_xval" if base else None)
    j = progress.current()
    res, outs = xval.run(files, out_json, aoi, float(resolution), sizes, float(holdout_fraction), repeats, seed,
                         tin_max_edge_m, allow_unknown_crs, step=lambda label, pct: j.step(label, pct))
    for o in outs:
        j.output(o)
    log_job("cross_validate_dtm", params, files, outs, result=res, started=started)
    return res


@tool()
def make_report(folder: str, products: list[str] | None = None, title: str | None = None, project: str | None = None,
                client: str | None = None, author: str | None = None, decimal_sep: Literal[",", "."] = ",",
                include_paths: bool = False, exclude_job_ids: list[str] | None = None) -> dict[str, Any]:
    """Informe técnico de entrega (H53) desde <folder>/topo_out/jobs.jsonl: un HTML autocontenido, imprimible en A4
    (el PDF, con «Imprimir → Guardar como PDF» del navegador), y un manifiesto CSV con la huella de cada producto.
    - products: los archivos que se entregan (rutas relativas a folder o absolutas). Por defecto, las salidas que ningún
      trabajo posterior usa como entrada. Por cada uno, el linaje hacia atrás hasta los datos originales. El productor
      de un archivo es el PRIMER trabajo que lo lista como salida; las compuestas que lo vuelven a listar salen como
      «resumen de» su hija.
    - Nada se recalcula: toda cifra sale del registro, con todos sus decimales (solo cambian decimal_sep y la agrupación
      de miles). De los archivos solo se lee la cabecera (CRS) y el sha256, y la cabecera solo si la huella coincide.
    - Secciones: 1 identificación; 2 datos originales; 3 sistema de referencia (horizontal y vertical de cada producto;
      «marco vertical no declarado» si falta; atribución de QGeoidCOL2023 si se usó COLGVD2023); 4 cadena de
      procesamiento (parámetros, resultados y TODOS los avisos; varias ejecuciones sobre las mismas entradas salen
      todas, «ejecución i de N»); 5 productos con su estado de integridad («coincide», «modificado después de
      registrarse», «no encontrado», o «sha256 no registrado» en registros antiguos); 6 exactitud (frase literal de
      check_accuracy, o «sin control de exactitud absoluta»); 7 volúmenes con su base e incertidumbre; 8 limitaciones y
      avisos.
    - include_paths=False (por defecto): ninguna ruta absoluta; los archivos, relativos a la carpeta del proyecto.
    - exclude_job_ids: evaluaciones (compute_volume, check_accuracy, compare_surfaces, cross_sections) que el usuario
      deja fuera a propósito; se declaran en «Limitaciones».
    Salidas en topo_out: <carpeta>_informe.html y <carpeta>_manifiesto.csv. El informe se registra en jobs.jsonl."""
    params = dict(locals())
    started = time.time()
    import re
    import uuid
    from datetime import datetime
    from . import report as rp
    from .workspace import _unique, workdir_root
    d = Path(folder).expanduser()
    d = (d if d.is_absolute() else workdir_root() / d).resolve()
    if not d.is_dir():
        raise ToolError(f"make_report: no existe la carpeta {d}.")
    j = progress.current()
    own = uuid.uuid4().hex if j is progress.NULL_JOB else j.id
    b = rp.build(d, products, title, project, client, author, decimal_sep, include_paths, exclude_job_ids, own,
                 datetime.now())
    base = re.sub(r"[^\w\-]+", "_", b["root"].name).strip("_") or "proyecto"
    html_p = _unique(b["out_dir"], f"{base}_informe", ".html")
    html_p.write_text(b["html"], encoding="utf-8", newline="\n")
    man = _unique(b["out_dir"], f"{base}_manifiesto", ".csv")
    rp.write_manifest(b["manifest"], man)
    result = {"html": str(html_p), "manifest": str(man), "products": len(b["products"]), "states": b["states"],
              "chain_jobs": b["chain"], "job_id": own, "warnings": b["warnings"]}
    log_job("make_report", params, [b["log"]], [html_p, man], result=result, started=started)
    return result


@tool(dashboard=False)
def open_dashboard() -> dict[str, Any]:
    """Abre el panel de seguimiento en el navegador (estados de procesamiento, historial,
    productos y mapa). Se abre solo al iniciar un procesamiento; esta herramienta lo fuerza."""
    url = progress.ensure_dashboard(block=True, force_open=True)
    if not url:
        raise ToolError("No se pudo iniciar el panel; revisa ui.log en la carpeta de estado de topo-mcp.")
    return {"url": url}


def main() -> None:
    mcp.run("stdio")


if __name__ == "__main__":
    main()
