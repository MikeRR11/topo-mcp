"""Servidor MCP para procesamiento topográfico de nubes de puntos con PDAL.

Ejecutar:  python -m topo_mcp.server
"""

from __future__ import annotations

from . import env

env.configure()

import json  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any, Literal  # noqa: E402

import rasterio  # noqa: E402
from mcp.server.mcpserver import Image, MCPServer  # noqa: E402

from . import pdal_engine as eng  # noqa: E402
from . import quality, render, terrain, viewers  # noqa: E402
from .workspace import (RASTER_EXTS, ToolError, new_output, output_dir,  # noqa: E402
                        read_jobs, resolve_input, log_job)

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

mcp = MCPServer("topo-mcp", instructions=INSTRUCTIONS, version="0.1.0")


# --------------------------------------------------------------------------- utilidades

def _execute(tool: str, params: dict, inputs: list[Path], stages: list[dict],
             out: Path, started: float) -> dict[str, Any]:
    res = eng.run(stages, allowed_out=output_dir(inputs[0]))
    summary = eng.summarize_output(out) if out.suffix.lower() not in RASTER_EXTS else terrain.raster_stats(out)
    result = {"output": str(out), "points_processed": res["points"], "summary": summary}
    if res["warnings"]:
        result["warnings"] = res["warnings"]
    log_job(tool, params, inputs, [out], pipeline=stages, result=result, started=started)
    return result


def _reader(path: Path, override_crs: str | None = None) -> dict:
    r = eng.reader_for(path)
    if override_crs:
        r["override_srs"] = override_crs
    return r


def _out_cloud(src: Path, suffix: str, fmt: str = "laz") -> Path:
    ext = ".copc.laz" if fmt == "copc" else "." + fmt
    return new_output(src, suffix, ext)


def _check_positive(**values: float) -> None:
    for k, v in values.items():
        if v is None or v <= 0:
            raise ToolError(f"'{k}' debe ser mayor que 0 (recibido {v}).")


# --------------------------------------------------------------------------- inspección

@mcp.tool()
def inspect_cloud(path: str, full_stats: bool = False) -> dict[str, Any]:
    """Metadatos de una nube de puntos: número de puntos, extensión, CRS, densidad,
    dimensiones disponibles y (con full_stats=True, lee todo el archivo) conteo por clase ASPRS."""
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
    if not info["crs"]["defined"]:
        info["crs_warning"] = "Sin CRS: pregunta al usuario el sistema de coordenadas antes de medir."
    elif not info["crs"]["projected"]:
        info["crs_warning"] = "CRS geográfico: reproyecta a un sistema proyectado antes de medir."
    if full_stats:
        info["classes"] = eng.class_counts(p)
    return info


@mcp.tool()
def inspect_raster(path: str) -> dict[str, Any]:
    """Estadísticas de un ráster (MDT/MDS): tamaño, resolución, CRS, rango de cotas y celdas sin dato."""
    return terrain.raster_stats(resolve_input(path))


# --------------------------------------------------------------------------- preparación

@mcp.tool()
def reproject(path: str, target_crs: str | None = None, assign_crs: str | None = None,
              output_format: Literal["laz", "las", "copc"] = "laz") -> dict[str, Any]:
    """Asigna y/o transforma el sistema de coordenadas.
    - assign_crs: declara el CRS real de un archivo que no lo tiene o lo tiene mal (no mueve los puntos).
    - target_crs: transforma las coordenadas a otro CRS. Admite compuestos para alturas, p. ej. 'EPSG:9377+5773'.
    Ejemplos: 'EPSG:9377' (MAGNA-SIRGAS Origen Nacional), 'EPSG:32618' (WGS84 UTM 18N)."""
    if not target_crs and not assign_crs:
        raise ToolError("Indica target_crs, assign_crs o ambos.")
    started = time.time()
    p = resolve_input(path)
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
    return _execute("reproject", locals_params(path=path, target_crs=target_crs, assign_crs=assign_crs),
                    [p], stages, out, started)


@mcp.tool()
def clean_noise(path: str, method: Literal["statistical", "radius"] = "statistical",
                mean_k: int = 8, multiplier: float = 2.5, radius: float = 1.0, min_k: int = 2,
                low_points: bool = True, remove: bool = False,
                output_format: Literal["laz", "las", "copc"] = "laz") -> dict[str, Any]:
    """Detecta ruido y lo marca como clase 7 (ruido bajo).
    - statistical: distancia media a mean_k vecinos > media + multiplier·σ.
    - radius: menos de min_k vecinos dentro de 'radius'.
    - low_points: además aplica ELM para puntos aislados por debajo del terreno (multitrayectoria).
    - remove=True elimina el ruido en vez de solo marcarlo."""
    started = time.time()
    p = resolve_input(path)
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
    result = _execute("clean_noise", locals_params(path=path, method=method, mean_k=mean_k,
                      multiplier=multiplier, radius=radius, min_k=min_k, low_points=low_points,
                      remove=remove), [p], stages, out, started)
    if not remove:
        result["classes"] = eng.class_counts(out)
    return result


@mcp.tool()
def thin(path: str, cell: float, method: Literal["voxel_nearest", "voxel_centroid", "poisson"] = "voxel_nearest",
         output_format: Literal["laz", "las", "copc"] = "laz") -> dict[str, Any]:
    """Submuestrea la nube.
    - voxel_nearest: conserva el punto real más cercano al centro de cada vóxel de tamaño 'cell' (recomendado).
    - voxel_centroid: idem al centroide.
    - poisson: distancia mínima 'cell' entre puntos."""
    _check_positive(cell=cell)
    started = time.time()
    p = resolve_input(path)
    stage = {"voxel_nearest": {"type": "filters.voxelcenternearestneighbor", "cell": cell},
             "voxel_centroid": {"type": "filters.voxelcentroidnearestneighbor", "cell": cell},
             "poisson": {"type": "filters.sample", "radius": cell}}[method]
    out = _out_cloud(p, f"thin_{cell:g}", output_format)
    stages = [_reader(p), stage, eng.writer_for(out)]
    return _execute("thin", locals_params(path=path, cell=cell, method=method), [p], stages, out, started)


@mcp.tool()
def clip(path: str, bounds: list[float] | None = None, polygon_wkt: str | None = None,
         z_min: float | None = None, z_max: float | None = None, outside: bool = False,
         output_format: Literal["laz", "las", "copc"] = "laz") -> dict[str, Any]:
    """Recorta la nube por rectángulo [minx, miny, maxx, maxy] o por polígono WKT (en el CRS de la nube),
    y opcionalmente por rango de cotas. outside=True conserva lo de fuera del polígono."""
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
    return _execute("clip", locals_params(path=path, bounds=bounds, polygon_wkt=polygon_wkt,
                    z_min=z_min, z_max=z_max, outside=outside), [p], stages, out, started)


@mcp.tool()
def merge_clouds(paths: list[str], output_name: str = "union",
                 output_format: Literal["laz", "las", "copc"] = "laz") -> dict[str, Any]:
    """Une varias nubes en un solo archivo. Todas deben estar en el mismo CRS."""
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
    return _execute("merge_clouds", {"paths": paths}, ps, stages, out, started)


@mcp.tool()
def convert_format(path: str, output_format: Literal["laz", "las", "copc", "csv", "ply"]) -> dict[str, Any]:
    """Convierte entre formatos. COPC (LAZ optimizado en la nube) es ideal para QGIS y visores web."""
    started = time.time()
    p = resolve_input(path)
    out = _out_cloud(p, "conv", output_format)
    stages = [_reader(p), eng.writer_for(out)]
    return _execute("convert_format", {"path": path, "output_format": output_format}, [p], stages, out, started)


# --------------------------------------------------------------------------- clasificación

@mcp.tool()
def classify_ground(path: str, method: Literal["smrf", "csf", "pmf"] = "smrf",
                    cell: float = 1.0, slope: float = 0.15, window: float = 18.0,
                    threshold: float = 0.5, scalar: float = 1.25,
                    csf_resolution: float = 1.0, csf_rigidness: int = 3,
                    reset_classes: bool = True, allow_unknown_crs: bool = False,
                    output_format: Literal["laz", "las", "copc"] = "laz") -> dict[str, Any]:
    """Clasifica puntos de suelo (clase 2). Ignora los puntos marcados como ruido (7 y 18).
    - smrf (recomendado general): cell, slope (pendiente, m/m), window (m), threshold (m), scalar.
      Terreno montañoso: slope 0.3-0.5; urbano con edificios grandes: window 30-40.
    - csf (Cloth Simulation): csf_resolution (m), csf_rigidness 1=montaña, 2=ondulado, 3=llano; threshold.
    - pmf: cell, slope, window (máx.), threshold (distancia máx.)."""
    started = time.time()
    p = resolve_input(path)
    eng.require_metric_crs(p, allow_unknown_crs)
    not_noise = "Classification != 7 && Classification != 18"
    stages: list[dict] = [_reader(p)]
    if reset_classes:
        stages.append({"type": "filters.assign", "value": f"Classification = 1 WHERE {not_noise}"})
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
    out = _out_cloud(p, f"suelo_{method}", output_format)
    stages.append(eng.writer_for(out))
    result = _execute("classify_ground", locals_params(path=path, method=method, cell=cell, slope=slope,
                      window=window, threshold=threshold, scalar=scalar, csf_resolution=csf_resolution,
                      csf_rigidness=csf_rigidness), [p], stages, out, started)
    result["classes"] = eng.class_counts(out)
    return result


@mcp.tool()
def classify_above_ground(path: str, low_veg_max: float = 0.5, medium_veg_max: float = 2.0,
                          detect_buildings: bool = True, building_min_height: float = 2.5,
                          building_min_area: float = 20.0, building_min_planar: float = 0.5,
                          output_format: Literal["laz", "las"] = "laz") -> dict[str, Any]:
    """Clasifica lo que no es suelo según la altura sobre el terreno (requiere suelo clase 2):
    vegetación baja (3), media (4), alta (5) y, opcionalmente, edificaciones (6).
    Edificaciones: se agrupan los puntos elevados en objetos y se marcan los que tienen al menos
    building_min_planar de puntos planos y horizontales y una huella >= building_min_area m².
    Es una clasificación geométrica orientativa: revisa el resultado con view(color_by='classification')."""
    import numpy as np

    started = time.time()
    p = resolve_input(path)
    counts = eng.class_counts(p)
    if not any(k.startswith("2 ") for k in counts):
        raise ToolError("La nube no tiene puntos de suelo (clase 2). Ejecuta classify_ground primero.")
    free = "Classification != 2 && Classification != 7 && Classification != 18"
    tall = f"{free} && HeightAboveGround > {building_min_height}"
    stages: list[dict] = [_reader(p), {"type": "filters.hag_nn"}]
    if detect_buildings:
        stages += [
            {"type": "filters.covariancefeatures", "knn": 20, "feature_set": "Dimensionality", "where": tall},
            {"type": "filters.normal", "knn": 20, "where": tall},
            {"type": "filters.cluster", "tolerance": 1.0, "min_points": 30, "where": tall},
        ]
    arr, meta = eng.read_arrays(stages)

    cls = arr["Classification"]
    hag = arr["HeightAboveGround"]
    free_m = (cls != 2) & (cls != 7) & (cls != 18)
    cls[free_m & (hag <= low_veg_max)] = 3
    cls[free_m & (hag > low_veg_max) & (hag <= medium_veg_max)] = 4
    cls[free_m & (hag > medium_veg_max)] = 5

    buildings = []
    if detect_buildings:
        cid = arr["ClusterID"]
        planar = (arr["Planarity"] > 0.7) & (np.abs(arr["NormalZ"]) > 0.8)
        for c in np.unique(cid[cid > 0]):
            m = cid == c
            x, y = arr["X"][m], arr["Y"][m]
            area = float((x.max() - x.min()) * (y.max() - y.min()))
            frac = float(planar[m].mean())
            if frac >= building_min_planar and area >= building_min_area:
                cls[m] = 6
                buildings.append({"points": int(m.sum()), "bbox_area_m2": round(area, 1),
                                  "planar_fraction": round(frac, 2),
                                  "center": [round(float(x.mean()), 2), round(float(y.mean()), 2)],
                                  "height_m": round(float(np.median(hag[m])), 2)})
    arr["Classification"] = cls

    out = _out_cloud(p, "clasificada", output_format)
    n = eng.write_array(arr, out, meta)
    result = {"output": str(out), "points_processed": n, "summary": eng.summarize_output(out),
              "classes": eng.class_counts(out), "buildings": buildings}
    log_job("classify_above_ground", locals_params(path=path, low_veg_max=low_veg_max,
            medium_veg_max=medium_veg_max, detect_buildings=detect_buildings,
            building_min_height=building_min_height, building_min_area=building_min_area,
            building_min_planar=building_min_planar), [p], [out], pipeline=stages,
            result={k: v for k, v in result.items() if k != "summary"}, started=started)
    return result


# --------------------------------------------------------------------------- superficies

@mcp.tool()
def create_surface(path: str, kind: Literal["dtm", "dsm", "chm", "intensity"] = "dtm",
                   resolution: float = 0.5, method: Literal["tin", "idw", "mean", "min", "max"] = "tin",
                   fill_gaps: bool = True, max_fill_px: int = 20,
                   gap_control: bool = True,
                   void_policy: Literal["mask_large", "interpolate_all", "mask_all"] = "mask_large",
                   fill_max_area_m2: float = 100.0, max_interp_dist_m: float = 5.0,
                   tin_max_edge_m: float | None = None,
                   allow_unknown_crs: bool = False) -> dict[str, Any]:
    """Genera un ráster GeoTIFF.
    - dtm (MDT): solo puntos de suelo (clase 2). method 'tin' (triangulación, recomendado) o 'idw'/'mean'/'min'.
    - dsm (MDS): todos los puntos salvo ruido, normalmente method='max'.
    - chm: altura de vegetación/objetos sobre el suelo (requiere clase 2).
    - intensity: imagen de intensidad.
    fill_gaps rellena huecos internos de hasta max_fill_px celdas.

    Control de huecos del MDT (gap_control=True):
    - Clasifica cada hueco sin suelo: ocluido_edificacion, ocluido_vegetacion o sin_datos.
    - void_policy 'mask_large' (por defecto): interpola huecos pequeños (<= fill_max_area_m2 o
      con distancia al suelo <= max_interp_dist_m) y bajo edificaciones (convención de MDT de
      suelo desnudo); deja sin dato los vacíos grandes sin datos o bajo vegetación densa.
      'interpolate_all' lo interpola todo; 'mask_all' deja sin dato cualquier hueco.
    - Fuera de la huella de datos siempre queda sin dato (el TIN no extrapola bordes cóncavos).
    - tin_max_edge_m: no triangula a través de huecos mayores que esto (m).
    Productos extra: *_confianza.tif (distancia en m al punto de suelo más cercano) y
    *_huecos.gpkg (polígonos con área, causa, distancia máxima y acción tomada)."""
    _check_positive(resolution=resolution)
    started = time.time()
    p = resolve_input(path)
    eng.require_metric_crs(p, allow_unknown_crs)
    qi = eng.quickinfo(p)
    b = qi.get("bounds", {})
    cells = ((b["maxx"] - b["minx"]) / resolution) * ((b["maxy"] - b["miny"]) / resolution) if b else 0
    if cells > 400e6:
        raise ToolError(f"Saldrían ~{cells / 1e6:.0f} millones de celdas; aumenta la resolución.")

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
    gdal_opts = "COMPRESS=DEFLATE,TILED=YES,PREDICTOR=3"
    if kind == "dtm" and method == "tin":
        face = {"type": "filters.faceraster", "resolution": resolution}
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
                       "window_size": 3})
    result = _execute("create_surface", locals_params(path=path, kind=kind, resolution=resolution,
                      method=method, fill_gaps=fill_gaps), [p], stages, out, started)
    if fill_gaps:
        result["filled_cells"] = terrain.fill_nodata(out, max_fill_px)
    if kind == "dtm" and gap_control:
        result["gap_control"] = _apply_gap_control(p, out, void_policy, fill_max_area_m2, max_interp_dist_m)
    result["summary"] = terrain.raster_stats(out)
    return result


def _apply_gap_control(cloud: Path, dtm: Path, void_policy: str, fill_max_area: float,
                       max_interp_dist: float) -> dict[str, Any]:
    import numpy as np

    transform, w, h, crs = quality.grid_of_raster(dtm)
    an = quality.analyze(cloud, transform, w, h, fill_max_area, max_interp_dist, void_policy)
    with rasterio.open(dtm, "r+") as ds:
        z = ds.read(1)
        nod = ds.nodata if ds.nodata is not None else -9999.0
        mask = an["action"] == 2
        z[mask] = nod
        ds.write(z, 1)
    conf = dtm.with_name(dtm.stem + "_confianza.tif")
    dist = np.where(an["footprint"], an["dist"], -9999.0)
    quality.write_raster(conf, dist, transform, crs)
    gaps_path = dtm.with_name(dtm.stem + "_huecos.gpkg")
    if an["gaps"]:
        quality.write_gaps_vector(gaps_path, an["labels"], an["gaps"], transform,
                                  crs.to_wkt() if crs else None)
    stats = an["stats"]
    stats.update({"policy": void_policy, "fill_max_area_m2": fill_max_area,
                  "max_interp_dist_m": max_interp_dist, "confidence_raster": str(conf),
                  "gaps_vector": str(gaps_path) if an["gaps"] else None,
                  "masked_cells": int(mask.sum())})
    return stats


@mcp.tool(structured_output=False)
def analyze_gaps(path: str, resolution: float = 1.0,
                 void_policy: Literal["mask_large", "interpolate_all", "mask_all"] = "mask_large",
                 fill_max_area_m2: float = 100.0, max_interp_dist_m: float = 5.0) -> list[Any]:
    """Diagnóstico de huecos ANTES de generar el MDT (requiere suelo clasificado).
    Muestra qué porcentaje del área tiene suelo medido, dónde habrá que interpolar y por qué
    (edificación, vegetación densa o ausencia de datos), y qué se enmascararía con la política dada.
    Sirve para decidir resolución, parámetros de suelo o zonas a revisar en CloudCompare."""
    _check_positive(resolution=resolution)
    started = time.time()
    p = resolve_input(path)
    eng.require_metric_crs(p)
    b = eng.quickinfo(p)["bounds"]
    transform, w, h = quality.grid_from_bounds(b["minx"], b["miny"], b["maxx"], b["maxy"], resolution)
    an = quality.analyze(p, transform, w, h, fill_max_area_m2, max_interp_dist_m, void_policy)
    png = new_output(p, f"huecos_{resolution:g}m", ".png")
    render.render_gap_map(an, transform, png, f"Huecos de suelo · {p.name} · celda {resolution:g} m")
    stats = an["stats"]
    stats.update({"resolution": resolution, "policy": void_policy, "map": str(png)})
    log_job("analyze_gaps", {"path": path, "resolution": resolution, "void_policy": void_policy,
            "fill_max_area_m2": fill_max_area_m2, "max_interp_dist_m": max_interp_dist_m},
            [p], [png], result=stats, started=started)
    return [Image(path=png), json.dumps(stats, ensure_ascii=False)]


@mcp.tool(structured_output=False)
def refine_dtm(dtm: str, despike_threshold: float = 0.3, despike_window: int = 3,
               smooth: Literal["none", "gaussian", "median"] = "none", sigma: float = 1.0,
               max_change: float | None = 0.10) -> list[Any]:
    """Refina un MDT existente y genera uno nuevo (el original no cambia):
    - Despike: reemplaza por la mediana local las celdas que se apartan más de despike_threshold (m)
      de su entorno (picos por vegetación baja mal clasificada, pozos por multitrayectoria).
    - Suavizado: gaussian (sigma en celdas) o median (ventana = sigma) para reducir rugosidad.
    - max_change (m): tope de cambio vertical por celda del suavizado, para no salirse de la
      tolerancia del levantamiento. None = sin tope.
    Devuelve mapa de cambios y estadísticas (celdas modificadas, RMS y cambio máximo)."""
    if despike_threshold < 0 or sigma <= 0:
        raise ToolError("despike_threshold >= 0 y sigma > 0.")
    started = time.time()
    d = resolve_input(dtm)
    out = new_output(d, "refinado", ".tif")
    res = quality.refine(d, out, despike_threshold, despike_window, smooth, sigma, max_change)
    diff_tif = out.with_name(out.stem + "_cambios.tif")
    import numpy as np
    quality.write_raster(diff_tif, np.nan_to_num(res["diff"], nan=-9999.0), res["transform"], res["crs"])
    png = render.render_raster(diff_tif, out.with_name(out.stem + "_cambios.png"), hillshade=False,
                               diverging=True)
    report = res["report"]
    report.update({"changes_raster": str(diff_tif), "changes_map": str(png),
                   "summary": terrain.raster_stats(out)})
    log_job("refine_dtm", {"dtm": dtm, "despike_threshold": despike_threshold,
            "despike_window": despike_window, "smooth": smooth, "sigma": sigma,
            "max_change": max_change}, [d], [out, diff_tif, png], result=report, started=started)
    return [Image(path=png), json.dumps(report, ensure_ascii=False)]


@mcp.tool()
def make_contours(raster: str, interval: float = 1.0, base: float = 0.0, index_every: int = 5,
                  smooth_sigma_px: float = 1.0, min_closed_length: float | None = None,
                  output_format: Literal["gpkg", "dxf", "shp", "geojson"] = "gpkg") -> dict[str, Any]:
    """Curvas de nivel 3D desde un MDT. index_every marca cada N curvas como maestras
    (en DXF van en las capas CURVA_MAESTRA / CURVA_INTERMEDIA).
    Generalización cartográfica (el MDT en disco no se modifica):
    - smooth_sigma_px: suavizado gaussiano en celdas antes de trazar (0 = curvas sin suavizar).
    - min_closed_length: descarta bucles cerrados más cortos que esto (m). Por defecto 10 × tamaño
      de celda; 0 conserva todos (útil si interesan micro-relieves reales como montículos)."""
    started = time.time()
    r = resolve_input(raster)
    if min_closed_length is None:
        with rasterio.open(r) as ds:
            min_closed_length = 10 * abs(ds.res[0])
    out = new_output(r, f"curvas_{interval:g}m", "." + output_format)
    result = terrain.contours(r, out, interval, base, index_every, smooth_sigma_px, min_closed_length)
    result["min_closed_length"] = min_closed_length
    log_job("make_contours", {"raster": raster, "interval": interval, "base": base,
            "index_every": index_every, "smooth_sigma_px": smooth_sigma_px,
            "min_closed_length": min_closed_length}, [r], [out], result=result, started=started)
    return result


@mcp.tool(structured_output=False)
def extract_profile(raster: str, line: list[list[float]] | str, step: float = 1.0) -> list[Any]:
    """Perfil longitudinal sobre un MDT. 'line' es una lista de vértices [[x1,y1],[x2,y2],...]
    o un LINESTRING en WKT. Devuelve CSV, gráfico PNG y resumen."""
    started = time.time()
    r = resolve_input(raster)
    csv_out = new_output(r, "perfil", ".csv")
    res = terrain.profile(r, line, step, csv_out)
    png = render.render_profile(res.pop("rows"), csv_out.with_suffix(".png"),
                                f"Perfil sobre {r.name} · L={res['length']} m")
    res["plot"] = str(png)
    log_job("extract_profile", {"raster": raster, "line": line, "step": step}, [r], [csv_out, png],
            result=res, started=started)
    return [Image(path=png), json.dumps(res, ensure_ascii=False)]


@mcp.tool()
def compute_volume(surface: str, base_elevation: float | None = None, base_surface: str | None = None,
                   polygon_wkt: str | None = None) -> dict[str, Any]:
    """Volúmenes de corte y relleno de una superficie (MDT/MDS) respecto a una cota fija
    o a otra superficie (p. ej. terreno original), opcionalmente dentro de un polígono WKT.
    Útil para acopios, explanaciones y movimientos de tierra."""
    started = time.time()
    s = resolve_input(surface)
    terrain.require_projected_raster(s)
    b = resolve_input(base_surface) if base_surface else None
    result = terrain.volume(s, base_elevation, b, polygon_wkt)
    log_job("compute_volume", {"surface": surface, "base_elevation": base_elevation,
            "base_surface": base_surface, "polygon_wkt": polygon_wkt},
            [s] + ([b] if b else []), [], result=result, started=started)
    return result


@mcp.tool(structured_output=False)
def compare_surfaces(surface_new: str, surface_old: str, threshold: float = 0.0) -> list[Any]:
    """Diferencia entre dos superficies (nueva - antigua): mapa de cambios GeoTIFF, estadísticas,
    volúmenes ganados/perdidos e imagen. threshold ignora cambios menores (nivel de detección)."""
    started = time.time()
    a, b = resolve_input(surface_new), resolve_input(surface_old)
    out = new_output(a, "diferencia", ".tif")
    res = terrain.difference(a, b, out, threshold)
    png = render.render_raster(out, out.with_suffix(".png"), hillshade=False, diverging=True)
    res["plot"] = str(png)
    log_job("compare_surfaces", {"surface_new": surface_new, "surface_old": surface_old,
            "threshold": threshold}, [a, b], [out, png], result=res, started=started)
    return [Image(path=png), json.dumps(res, ensure_ascii=False)]


# --------------------------------------------------------------------------- visualización

@mcp.tool(structured_output=False)
def view(path: str, color_by: Literal["elevation", "classification", "intensity", "rgb"] = "elevation",
         orientation: Literal["top", "front", "side"] = "top", contours_overlay: str | None = None,
         max_points: int = 1_500_000) -> list[Any]:
    """Genera una vista PNG de una nube (planta, frontal o lateral) o de un ráster con sombreado.
    Úsala para verificar los resultados. contours_overlay dibuja curvas sobre un ráster."""
    p = resolve_input(path)
    out = new_output(p, f"vista_{orientation}_{color_by}", ".png")
    if p.suffix.lower() in RASTER_EXTS:
        overlay = resolve_input(contours_overlay) if contours_overlay else None
        render.render_raster(p, out, overlay_vector=overlay)
    else:
        render.render_cloud(p, out, color_by=color_by, view=orientation, max_points=max_points)
    return [Image(path=out), f"Imagen guardada en {out}"]


@mcp.tool()
def open_in_viewer(paths: list[str], app: Literal["qgis", "cloudcompare"] = "qgis") -> dict[str, Any]:
    """Abre archivos en QGIS (rásters, curvas, COPC) o CloudCompare (nubes) en el equipo del usuario."""
    files = [resolve_input(x) for x in paths]
    exe = viewers.open_files(app, files)
    return {"opened": [str(f) for f in files], "app": exe}


# --------------------------------------------------------------------------- flujo completo

@mcp.tool(structured_output=False)
def process_terrain(path: str, resolution: float = 0.5, contour_interval: float = 1.0,
                    ground_method: Literal["smrf", "csf"] = "smrf", remove_noise: bool = True,
                    slope: float = 0.15, window: float = 18.0, contour_format: Literal["gpkg", "dxf", "shp"] = "gpkg",
                    contour_smooth_px: float = 1.0, min_closed_length: float | None = None,
                    allow_unknown_crs: bool = False) -> list[Any]:
    """Flujo topográfico completo en una llamada:
    ruido -> clasificación de suelo -> MDT (TIN) -> curvas de nivel -> vista de control.
    contour_smooth_px y min_closed_length controlan la generalización de curvas (ver make_contours).
    Devuelve la imagen del MDT con curvas y la lista de productos."""
    p = resolve_input(path)
    eng.require_metric_crs(p, allow_unknown_crs)
    steps: dict[str, Any] = {}
    cloud = str(p)
    if remove_noise:
        steps["noise"] = clean_noise(cloud, output_format="laz")
        cloud = steps["noise"]["output"]
    steps["ground"] = classify_ground(cloud, method=ground_method, slope=slope, window=window,
                                      allow_unknown_crs=allow_unknown_crs)
    cloud = steps["ground"]["output"]
    steps["dtm"] = create_surface(cloud, kind="dtm", resolution=resolution, method="tin",
                                  allow_unknown_crs=allow_unknown_crs)
    dtm = steps["dtm"]["output"]
    steps["contours"] = make_contours(dtm, interval=contour_interval, output_format=contour_format,
                                      smooth_sigma_px=contour_smooth_px,
                                      min_closed_length=min_closed_length)
    overlay = steps["contours"]["file"] if contour_format != "dxf" else None
    img = view(dtm, contours_overlay=overlay)[0]
    summary = {
        "products": {
            "cloud_classified": cloud,
            "dtm": dtm,
            "contours": steps["contours"]["file"],
        },
        "ground_classes": steps["ground"].get("classes"),
        "dtm_stats": steps["dtm"]["summary"],
        "contours": {k: v for k, v in steps["contours"].items() if k != "file"},
        "folder": str(output_dir(p)),
    }
    return [img, json.dumps(summary, ensure_ascii=False, default=str)]


# --------------------------------------------------------------------------- avanzado

@mcp.tool()
def list_pdal_stages(contains: str = "") -> list[dict[str, str]]:
    """Lista las etapas PDAL disponibles (filtra por texto, p. ej. 'filters.' o 'hag')."""
    return eng.list_stages(contains)


@mcp.tool()
def run_pipeline(stages: list[dict[str, Any]]) -> dict[str, Any]:
    """Ejecuta un pipeline PDAL personalizado (lista de etapas JSON) para casos fuera del catálogo.
    Se valida antes de ejecutar: etapas existentes, sin código arbitrario, entradas existentes y
    salidas nuevas dentro de topo_out de la primera entrada."""
    started = time.time()
    readers = [s for s in stages if isinstance(s, dict) and str(s.get("type", "")).startswith("readers.")]
    if not readers:
        raise ToolError("El pipeline no tiene lector (readers.*).")
    first = resolve_input(readers[0]["filename"])
    for s in readers:
        s["filename"] = str(resolve_input(s["filename"]))
    res = eng.run(stages, allowed_out=output_dir(first))
    outs = [Path(s["filename"]) for s in stages if str(s.get("type", "")).startswith("writers.")]
    result = {"points_processed": res["points"], "outputs": [str(o) for o in outs],
              "warnings": res["warnings"]}
    log_job("run_pipeline", {}, [first], outs, pipeline=stages, result=result, started=started)
    return result


@mcp.tool()
def job_history(folder: str, last: int = 20) -> list[dict[str, Any]]:
    """Últimas operaciones registradas en <folder>/topo_out/jobs.jsonl (trazabilidad del trabajo)."""
    d = Path(folder)
    d = d if d.name == "topo_out" else d / "topo_out"
    return read_jobs(d, last)


def locals_params(**kw: Any) -> dict[str, Any]:
    return {k: v for k, v in kw.items() if v is not None}


def main() -> None:
    mcp.run("stdio")


if __name__ == "__main__":
    main()
