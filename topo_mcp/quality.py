"""Control de calidad del MDT: huecos, confianza de la interpolación, despike y suavizado.

Conceptos:
- Celda medida: contiene al menos un punto de suelo.
- Hueco: grupo conectado de celdas sin suelo dentro de la huella de datos.
  * ocluido_edificacion / ocluido_vegetacion: hay puntos, pero ninguno de suelo (bajo techos o dosel).
  * ocluido_sin_clasificar: hay puntos, pero ninguno de clases 3-6 (falta classify_above_ground);
    se trata como vegetación: no se interpola automáticamente.
  * sin_datos: no hay ningún punto (agua, sombras de escaneo, pérdida de señal).
  * muestreo: celdas vacías solo por la densidad (todas a <= 2 celdas de un punto de suelo y área
    <= fill_max_area). No es una oclusión: se interpola siempre y no se lista como hueco.
- Distancia de interpolación: distancia de cada celda al punto de suelo más cercano. Es la medida
  de confianza del MDT: cuanto mayor, más "inventada" está la cota.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pdal
import rasterio
from osgeo import gdal, ogr, osr
from scipy import ndimage

from .pdal_engine import reader_for
from .workspace import ToolError

gdal.UseExceptions()

CAUSE_LABELS = {
    1: "ocluido_edificacion",
    2: "ocluido_vegetacion",
    3: "sin_datos",
    4: "ocluido_sin_clasificar",
    5: "muestreo",
}
ACTION_LABELS = {0: "medido", 1: "interpolado", 2: "enmascarado"}


# --------------------------------------------------------------------------- rejillas

def _points_xy_class(cloud: Path) -> np.ndarray:
    from .pdal_engine import memory_array
    a = memory_array(cloud)
    if a is None:
        pipe = pdal.Pipeline(json.dumps([reader_for(cloud)]))
        pipe.execute()
        a = pipe.arrays[0]
    keep = (a["Classification"] != 7) & (a["Classification"] != 18)
    return a[keep]


def grid_of_raster(path: Path):
    with rasterio.open(path) as ds:
        return ds.transform, ds.width, ds.height, ds.crs


def grid_from_bounds(minx: float, miny: float, maxx: float, maxy: float, res: float):
    """Rejilla anclada a múltiplos de la resolución (H11): la esquina inferior izquierda es
    floor(min/res)·res y la rejilla cubre hasta max. Una tesela de 260000-261000 a 1 m da
    1000 columnas con la esquina en 260000,0 y centros de celda en 260000,5, 260001,5...
    Todos los rásteres de una misma nube (MDT, MDS, CHM, confianza, huecos) comparten rejilla,
    y nubes distintas con la misma extensión coinciden celda a celda."""
    ox, oy = np.floor(minx / res) * res, np.floor(miny / res) * res
    width = max(1, int(np.ceil((maxx - ox) / res - 1e-9)))
    height = max(1, int(np.ceil((maxy - oy) / res - 1e-9)))
    transform = rasterio.transform.from_origin(ox, oy + height * res, res, res)
    return transform, width, height


def pdal_grid(minx: float, miny: float, maxx: float, maxy: float, res: float) -> dict:
    """Opciones de filters.faceraster / writers.gdal para la rejilla de grid_from_bounds.
    En PDAL, origin_x/origin_y son la esquina inferior izquierda (comprobado con PDAL 2.10)."""
    transform, width, height = grid_from_bounds(minx, miny, maxx, maxy, res)
    return {"origin_x": float(transform.c), "origin_y": float(transform.f - height * res),
            "width": width, "height": height}


def _bin(a: np.ndarray, transform, width: int, height: int, mask: np.ndarray | None = None) -> np.ndarray:
    x, y = a["X"], a["Y"]
    if mask is not None:
        x, y = x[mask], y[mask]
    col = np.floor((x - transform.c) / transform.a).astype(np.int64)
    row = np.floor((y - transform.f) / transform.e).astype(np.int64)
    ok = (col >= 0) & (col < width) & (row >= 0) & (row < height)
    counts = np.zeros((height, width), dtype=np.int32)
    np.add.at(counts, (row[ok], col[ok]), 1)
    return counts


def bin_grids(pts: np.ndarray, transform, width: int, height: int, into: dict | None = None) -> dict:
    """Conteos por celda (suelo, todos, edificación, vegetación) y Z mínima de los últimos retornos
    de puntos SIN ruido. Acumulable: con 'into' suma a rejillas existentes (teselado, F3d)."""
    g = into or {"ground": np.zeros((height, width), np.int32), "all": np.zeros((height, width), np.int32),
                 "building": np.zeros((height, width), np.int32), "veg": np.zeros((height, width), np.int32),
                 "last_min": np.full(height * width, np.inf)}
    cls = pts["Classification"]
    g["ground"] += _bin(pts, transform, width, height, cls == 2)
    g["all"] += _bin(pts, transform, width, height)
    g["building"] += _bin(pts, transform, width, height, cls == 6)
    g["veg"] += _bin(pts, transform, width, height, (cls >= 3) & (cls <= 5))
    # Superficie de mínimos por celda de los últimos retornos sin ruido: sigue la pared de un escarpe
    # aunque su suelo esté mal clasificado (la usa steep_review).
    names = pts.dtype.names
    last = (pts["ReturnNumber"] >= pts["NumberOfReturns"]) if {"ReturnNumber", "NumberOfReturns"} <= set(names)         else np.ones(len(pts), bool)
    col = np.floor((pts["X"][last] - transform.c) / transform.a).astype(np.int64)
    row = np.floor((pts["Y"][last] - transform.f) / transform.e).astype(np.int64)
    ok = (col >= 0) & (col < width) & (row >= 0) & (row < height)
    np.minimum.at(g["last_min"], row[ok] * width + col[ok], pts["Z"][last][ok])
    return g


def analyze(cloud: Path, transform, width: int, height: int,
            fill_max_area: float, max_interp_dist: float,
            void_policy: str = "mask_large", extra_ground: np.ndarray | None = None) -> dict[str, Any]:
    """Calcula medida/hueco/causa/acción por celda en la rejilla indicada. extra_ground (H59): puntos (X, Y) que
    cuentan como suelo medido (los de las líneas de quiebre)."""
    if void_policy not in ("mask_large", "interpolate_all", "mask_all"):
        raise ToolError("void_policy debe ser mask_large, interpolate_all o mask_all.")
    grids = bin_grids(_points_xy_class(cloud), transform, width, height)
    if extra_ground is not None and len(extra_ground):
        add_extra_ground(grids, extra_ground, transform, width, height)
    return analyze_grids(grids, transform, width, height, fill_max_area, max_interp_dist, void_policy)


def add_extra_ground(grids: dict, pts: np.ndarray, transform, width: int, height: int) -> None:
    """H59: los puntos de las líneas de quiebre cuentan como suelo medido (y como dato) en las rejillas."""
    c = _bin(pts, transform, width, height)
    grids["ground"] += c
    grids["all"] += c


def analyze_grids(grids: dict, transform, width: int, height: int, fill_max_area: float, max_interp_dist: float,
                  void_policy: str = "mask_large") -> dict[str, Any]:
    """analyze a partir de las rejillas de bin_grids."""
    if void_policy not in ("mask_large", "interpolate_all", "mask_all"):
        raise ToolError("void_policy debe ser mask_large, interpolate_all o mask_all.")
    res = abs(transform.a)
    ground, allpts, building, veg = grids["ground"], grids["all"], grids["building"], grids["veg"]
    if ground.sum() == 0:
        raise ToolError("La nube no tiene puntos de suelo (clase 2). Ejecuta classify_ground primero.")

    # Huella: zona con datos, cerrando los huecos internos (los huecos son internos por definición).
    # border_value=1 en la erosión: el cierre no debe recortar el perímetro del levantamiento.
    st = np.ones((3, 3))
    has_data = ndimage.binary_erosion(ndimage.binary_dilation(allpts > 0, st, iterations=2),
                                      st, iterations=2, border_value=1)
    footprint = ndimage.binary_fill_holes(has_data)

    measured = ground > 0
    dist = ndimage.distance_transform_edt(~measured) * res  # m al centro de celda con suelo

    gap_mask = footprint & ~measured
    # H20: a una resolución cercana al espaciado del suelo hay celdas vacías por simple muestreo en
    # todo el MDT, y al etiquetarlas 8-conexas se fusionaban con los huecos reales (a 0,5 m y
    # 4 pts/m², un hueco de 225 m² salía de 372 m², con causa equivocada y suelo medido enmascarado).
    # Un hueco real tiene un NÚCLEO de celdas a más de core_d del suelo medido: se etiquetan los
    # núcleos y se les añade su franja (celdas vacías del mismo componente a pocas celdas del
    # núcleo). El resto de celdas vacías son muestreo: se interpolan y no se listan. El hueco real
    # se enmascara ENTERO (núcleo + franja): la franja tiene suelo medido por un solo lado, e
    # interpolarla sería extrapolar (en PNOA 4512, p95 de 1,15 m frente a 0,31 m).
    spacing = float(np.sqrt(footprint.sum() * res * res / max(int(ground.sum()), 1)))
    core_d = max(2 * res, spacing)
    core = gap_mask & (dist > core_d + 1e-9)
    core_labels, n = ndimage.label(core, structure=np.ones((3, 3)))
    labels = core_labels
    if n:
        comp, _ = ndimage.label(gap_mask, structure=np.ones((3, 3)))
        dcore, (ri, ci) = ndimage.distance_transform_edt(~core, return_indices=True)
        # Hasta el borde real del hueco, y solo celdas más cerca del núcleo que del suelo medido:
        # una celda vacía por muestreo pegada al hueco tiene suelo a una celda y no es parte del hueco.
        near = gap_mask & ~core & (dcore * res <= core_d + 1e-9) & (dist >= dcore * res - res / 2 + 1e-9)
        near &= comp == comp[ri, ci]
        labels = core_labels.copy()
        labels[near] = core_labels[ri[near], ci[near]]
    sampling_cells = gap_mask & (labels == 0)
    # Tablas por hueco (índice = etiqueta): todo vectorizado. Recorrer el ráster una vez por hueco
    # era O(huecos × celdas) y tardaba minutos en nubes reales con decenas de miles de huecos.
    cause_k = np.zeros(n + 1, dtype=np.uint8)
    act_k = np.zeros(n + 1, dtype=np.uint8)
    gaps: list[dict[str, Any]] = []
    sampling = 0
    if n:
        idx = np.arange(1, n + 1)
        cells = np.bincount(labels.ravel(), minlength=n + 1)[1:].astype(float)
        with_pts = np.bincount(labels.ravel(), weights=(allpts > 0).ravel(), minlength=n + 1)[1:]
        bld = np.bincount(labels.ravel(), weights=building.ravel(), minlength=n + 1)[1:]
        vg = np.bincount(labels.ravel(), weights=veg.ravel(), minlength=n + 1)[1:]
        maxd = ndimage.maximum(dist, labels, idx)
        area = cells * res * res

        # Edificación solo con puntos de clase 6; sin clases 3-6 no se sabe qué ocluye.
        occluded = with_pts / cells >= 0.5
        c = np.where(occluded, np.where((bld > 0) & (bld >= vg), 1, np.where(vg > 0, 2, 4)), 3)
        if void_policy == "interpolate_all":
            a = np.ones(n, dtype=np.uint8)
        elif void_policy == "mask_all":
            a = np.full(n, 2, dtype=np.uint8)
        else:
            a = np.where((area <= fill_max_area) | (maxd <= max_interp_dist) | (c == 1), 1, 2)
        cause_k[1:], act_k[1:] = c, a

        # Detalle de los huecos reales (los de muestreo no tienen núcleo y no se listan)
        real = np.arange(n)
        if real.size:
            centers = ndimage.center_of_mass(np.ones_like(labels), labels, idx[real])
            for j, (r, cl) in zip(real, centers):
                x = transform.c + (cl + 0.5) * transform.a
                y = transform.f + (r + 0.5) * transform.e
                gaps.append({"id": int(idx[j]), "area_m2": round(float(area[j]), 1),
                             "cause": CAUSE_LABELS[int(c[j])], "max_interp_dist_m": round(float(maxd[j]), 2),
                             "action": ACTION_LABELS[int(a[j])], "center": [round(x, 2), round(y, 2)]})
    cause = cause_k[labels]
    action = act_k[labels]
    cause[sampling_cells], action[sampling_cells] = 5, 1
    action[~footprint] = 2
    sampling = int(ndimage.label(sampling_cells, structure=np.ones((3, 3)))[1]) if sampling_cells.any() else 0
    inside = footprint.sum()
    stats = {
        "cells_in_footprint": int(inside),
        "measured_pct": round(100 * float(measured[footprint].mean()), 2) if inside else 0,
        "interpolated_pct": round(100 * float((action[footprint] == 1).mean()), 2) if inside else 0,
        "masked_pct": round(100 * float((action[footprint] == 2).mean()), 2) if inside else 0,
        "sampling_gaps": sampling,
        "sampling_pct": round(100 * float((cause[footprint] == 5).mean()), 2) if inside else 0,
        "gaps_total": len(gaps),
        "gaps_significant": sum(1 for g in gaps if g["area_m2"] > fill_max_area or g["action"] == "enmascarado"),
        "gaps_small_interpolated": sum(1 for g in gaps if g["area_m2"] <= fill_max_area and g["action"] == "interpolado"),
        "gaps_by_cause": {lbl: sum(1 for g in gaps if g["cause"] == lbl)
                          for k, lbl in CAUSE_LABELS.items() if k != 5},
        "largest_gaps": sorted(gaps, key=lambda g: -g["area_m2"])[:10],
        "mean_ground_pts_per_cell": round(float(ground[measured].mean()), 2),
        "max_interp_dist_m": round(float(dist[footprint].max()), 2) if inside else 0,
        "ground_spacing_m": round(spacing, 3), "gap_core_distance_m": round(core_d, 3),
    }
    lm = grids["last_min"]
    last_min = np.where(np.isfinite(lm), lm, np.nan).reshape(height, width)
    return {"stats": stats, "gaps": gaps, "labels": labels, "cause": cause, "action": action,
            "last_return_min": last_min, "building_count": building,
            "dist": dist, "footprint": footprint, "measured": measured, "ground_count": ground}


# --------------------------------------------------------------------------- escritura

def data_footprint(cloud: Path, transform, width: int, height: int, ground_only: bool = False,
                   extra_ground: np.ndarray | None = None):
    """Huella de los datos (la misma que en analyze: celdas con puntos sin ruido, cierre de 2 celdas
    y huecos internos rellenos) y distancia, en m, de cada celda a la celda más cercana con datos
    (con suelo si ground_only). Para declarar el relleno de MDS, CHM, intensidad y MDT sin control
    de huecos (H22)."""
    res = abs(transform.a)
    pts = _points_xy_class(cloud)
    allpts = _bin(pts, transform, width, height)
    extra = _bin(extra_ground, transform, width, height) if extra_ground is not None and len(extra_ground) else 0
    allpts = allpts + extra
    st = np.ones((3, 3))
    has_data = ndimage.binary_erosion(ndimage.binary_dilation(allpts > 0, st, iterations=2),
                                      st, iterations=2, border_value=1)
    footprint = ndimage.binary_fill_holes(has_data)
    src = (_bin(pts, transform, width, height, pts["Classification"] == 2) + extra) > 0 if ground_only else allpts > 0
    dist = ndimage.distance_transform_edt(~src) * res if src.any() else np.full((height, width), np.inf)
    return footprint, dist


def write_raster(path: Path, arr: np.ndarray, transform, crs, nodata: float | None = -9999.0,
                 dtype: str = "float32") -> Path:
    profile = {"driver": "GTiff", "height": arr.shape[0], "width": arr.shape[1], "count": 1,
               "dtype": dtype, "crs": crs, "transform": transform, "compress": "deflate", "num_threads": "all_cpus",
               "tiled": True}
    if nodata is not None:
        profile["nodata"] = nodata
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(arr.astype(dtype), 1)
    return path


def write_gaps_vector(path: Path, labels: np.ndarray, gaps: list[dict], transform, crs_wkt: str | None) -> Path:
    """Polígonos de huecos con atributos (área, causa, distancia máxima, acción)."""
    h, w = labels.shape
    mem = gdal.GetDriverByName("MEM").Create("", w, h, 1, gdal.GDT_Int32)
    mem.SetGeoTransform(transform.to_gdal())
    if crs_wkt:
        mem.SetProjection(crs_wkt)
    band = mem.GetRasterBand(1)
    # Solo los huecos listados (los de muestreo se omiten: serían miles de polígonos sin interés)
    keep = np.zeros(int(labels.max()) + 1, dtype=bool)
    keep[[g["id"] for g in gaps]] = True
    band.WriteArray(np.where(keep[labels], labels, 0).astype(np.int32))
    band.SetNoDataValue(0)

    srs = osr.SpatialReference()
    if crs_wkt:
        srs.ImportFromWkt(crs_wkt)
    drv = ogr.GetDriverByName("GPKG")
    ds = drv.CreateDataSource(str(path))
    layer = ds.CreateLayer("huecos", srs, ogr.wkbPolygon)
    layer.CreateField(ogr.FieldDefn("gap_id", ogr.OFTInteger))
    gdal.Polygonize(band, band, layer, 0, [])
    info = {g["id"]: g for g in gaps}
    for name, typ in (("area_m2", ogr.OFTReal), ("causa", ogr.OFTString),
                      ("dist_max_m", ogr.OFTReal), ("accion", ogr.OFTString)):
        layer.CreateField(ogr.FieldDefn(name, typ))
    layer.ResetReading()
    feats = list(layer)
    layer.StartTransaction()
    for f in feats:
        g = info.get(f.GetField("gap_id"))
        if g:
            f.SetField("area_m2", g["area_m2"])
            f.SetField("causa", g["cause"])
            f.SetField("dist_max_m", g["max_interp_dist_m"])
            f.SetField("accion", g["action"])
            layer.SetFeature(f)
    layer.CommitTransaction()
    ds = None
    return path


# --------------------------------------------------------------------------- refinamiento

STEEP_REVIEW = {"slope_min": 1.0, "density_ratio": 0.5, "window_m": 5.0, "min_area_m2": 25.0,
                "min_relief_m": 3.0, "building_buffer_m": 2.0}


def steep_review(z: np.ndarray, valid: np.ndarray, ground_count: np.ndarray, footprint: np.ndarray,
                 transform, last_return_min: np.ndarray | None = None, buildings: np.ndarray | None = None,
                 min_relief_m: float = STEEP_REVIEW["min_relief_m"],
                 building_buffer_m: float = STEEP_REVIEW["building_buffer_m"], slope_min: float = STEEP_REVIEW["slope_min"],
                 density_ratio: float = STEEP_REVIEW["density_ratio"], window_m: float = STEEP_REVIEW["window_m"],
                 min_area_m2: float = STEEP_REVIEW["min_area_m2"]) -> dict[str, Any]:
    """Zonas de escarpe que hay que revisar a mano (H15, limitación conocida). En pendientes > 100 %
    ni SMRF ni el refinado separan bien el suelo de la vegetación, y el MDT pierde suelo (tipo I del
    43-74 % en PNOA). Aquí se marcan sin cambiar el MDT. Una zona se marca si cumple todo esto:
    - pendiente > slope_min (m/m), como máx(pendiente del MDT final, pendiente de la superficie de
      mínimos por celda de los últimos retornos sin ruido, con mediana 3×3). Donde se perdió el suelo,
      el MDT es una cuerda del TIN y su pendiente sale atenuada (una pared al 300 % puede verse al
      100 %); la superficie de mínimos sigue la pared aunque el suelo esté mal clasificado;
    - densidad de suelo propia (puntos de suelo por m², media en ventana de window_m) por debajo
      de density_ratio × la mediana de la tesela (mediana sobre las celdas con suelo de la huella);
    - componente conexa de al menos min_area_m2;
    - desnivel del MDT final >= min_relief_m dentro de la zona (dilatada 2 celdas). Bajo un edificio
      sin clasificar, el MDT es suelo interpolado y casi plano, pero el borde del tejado en la
      superficie de mínimos parece un paredón. En un paredón real el MDT sube, aunque sea en cuerda;
    - fuera de la huella de edificios (celdas con clase 6, dilatadas building_buffer_m), si la nube
      los trae clasificados.
    La anchura de la zona no sirve para separar muros de paredones: el umbral de pendiente marca solo
    la cara, que en ambos casos es una banda de 1-2 m.
    Los umbrales (en particular min_relief_m = 3 m) se eligieron mirando 4512, 4515 y la tesela de
    Zaragoza: es un indicador de revisión, no una métrica de exactitud. En PNOA, las zonas cubren el
    48 % (4512) y el 71 % (4515) de las celdas con error > 2 m; el resto de los errores grandes son
    vegetación tomada como suelo o huecos interpolados, que declara *_confianza.tif."""
    res = abs(transform.a)

    def _filled(grid, ok):   # celdas vacías con el valor de la celda con dato más cercana
        if not ok.any():
            return np.zeros_like(grid, dtype=float)
        return np.where(ok, grid, np.nan)[tuple(ndimage.distance_transform_edt(~ok, return_distances=False,
                                                                                  return_indices=True))]

    def _slope(grid):
        gy, gx = np.gradient(grid, res)
        return np.hypot(gx, gy)
    slope = _slope(_filled(z, valid))
    if last_return_min is not None and np.isfinite(last_return_min).any():
        lm = ndimage.median_filter(_filled(last_return_min, np.isfinite(last_return_min)), size=3, mode="nearest")
        slope = np.maximum(slope, _slope(lm))
    win = max(1, int(round(window_m / res)))
    dens = ndimage.uniform_filter(ground_count.astype(float), size=win, mode="nearest") / (res * res)
    med_cells = footprint & (ground_count > 0)
    median = float(np.median(ground_count[med_cells]) / (res * res)) if med_cells.any() else 0.0
    cand = footprint & valid & (slope > slope_min) & (dens < density_ratio * median)
    excluded_bld = 0
    if buildings is not None and buildings.any():
        bmask = ndimage.binary_dilation(buildings > 0, iterations=max(1, int(np.ceil(building_buffer_m / res))))
        excluded_bld = int((cand & bmask).sum())
        cand &= ~bmask
    lab, n = ndimage.label(cand, structure=np.ones((3, 3)))
    zones: list[dict[str, Any]] = []
    keep = np.zeros(n + 1, dtype=bool)
    if n:
        idx = np.arange(1, n + 1)
        area = np.bincount(lab.ravel(), minlength=n + 1)[1:] * res * res
        zv = np.where(valid, z, np.nan)
        dil = ndimage.grey_dilation(lab, size=(5, 5))
        zmax = np.asarray(ndimage.maximum(np.where(valid, zv, -np.inf), dil, idx))
        zmin = np.asarray(ndimage.minimum(np.where(valid, zv, np.inf), dil, idx))
        relief = zmax - zmin
        keep[1:] = (area >= min_area_m2) & (relief >= min_relief_m)
        mean_s = ndimage.mean(slope, lab, idx)
        mean_d = ndimage.mean(dens, lab, idx)
        centers = ndimage.center_of_mass(np.ones_like(lab), lab, idx)
        for k in np.flatnonzero(keep[1:]):
            r, c = centers[k]
            zones.append({"id": int(idx[k]), "area_m2": round(float(area[k]), 1),
                          "pendiente_media": round(float(mean_s[k]), 2), "desnivel_mdt_m": round(float(relief[k]), 1),
                          "densidad_relativa": round(float(mean_d[k] / median), 2) if median else None,
                          "center": [round(transform.c + (c + 0.5) * transform.a, 2),
                                     round(transform.f + (r + 0.5) * transform.e, 2)]})
    mask = keep[lab]
    inside = int(footprint.sum())
    return {"labels": np.where(mask, lab, 0), "zones": zones,
            "stats": {"poligonos": len(zones), "area_m2": round(float(mask.sum() * res * res), 1),
                      "pct_huella": round(100 * float(mask.sum()) / inside, 3) if inside else 0.0,
                      "densidad_suelo_mediana_pts_m2": round(median, 2),
                      "celdas_excluidas_por_edificios": excluded_bld, **STEEP_REVIEW,
                      "alcance": ("indicador de revisión, no métrica de exactitud (umbrales elegidos con PNOA 4512, "
                                  "4515 y Zaragoza). En PNOA cubre el 48 % (4512) y el 71 % (4515) de las celdas con "
                                  "error > 2 m; el resto (vegetación tomada como suelo, huecos interpolados) lo "
                                  "declara *_confianza.tif")}}


H31 = {"perturbation_m": 0.0005, "unstable_dz_m": 0.1, "incircle_k": 4.0, "median_in_ambiguous": False}


def tin_ambiguous_cells(x: np.ndarray, y: np.ndarray, z: np.ndarray, transform, width: int, height: int,
                        delta: float = H31["perturbation_m"], dz_max: float = H31["unstable_dz_m"],
                        k: float = H31["incircle_k"], mesh=None):
    """H31: celdas del MDT TIN cuyo valor puede cambiar más de dz_max si una perturbación de 'delta'
    por punto invierte la diagonal de un cuadrilátero casi cocircular (ambigüedad geométrica de
    Delaunay, típica de paredes: no coplanar). Exhaustiva: recorre todas las aristas interiores del
    Delaunay y marca el cuadrilátero si |incírculo| < k·delta·L³ (L, mayor distancia al vértice de
    referencia). k = 4 se fijó en PNOA 4515 (todas las celdas inestables con 3 perturbaciones de
    prueba quedan marcadas; 0,13 % marcado) y se verificó sin cambios en 4512 (0,09 %) y 300-4610
    (0,04 %). mesh (H39): la malla de filters.delaunay que ya calculó el ráster con ESTOS mismos puntos y en este
    orden; se reutiliza en vez de triangular otra vez (misma malla: resultado idéntico). Devuelve (máscara, estadísticas)."""
    import json as _json
    ox, oy = np.floor(x.min()), np.floor(y.min())
    P = np.c_[x - ox, y - oy]
    # La misma triangulación que usa el ráster (filters.delaunay de PDAL; 7× más rápida que Qhull)
    if mesh is not None:
        m = mesh
    else:
        arr = np.zeros(len(x), dtype=[("X", "f8"), ("Y", "f8"), ("Z", "f8")])
        arr["X"], arr["Y"], arr["Z"] = x, y, z
        pipe = pdal.Pipeline(_json.dumps([{"type": "filters.delaunay"}]), arrays=[arr])
        pipe.execute()
        m = pipe.meshes[0]
        del pipe, arr
    idt = np.int32 if len(x) < 2 ** 31 - 1 else np.int64   # índices de 32 bits: nubes densas de dron (H31)
    S = np.c_[m["A"], m["B"], m["C"]].astype(idt)
    del m
    # Aristas interiores: cada arista (con su vértice opuesto) aparece en dos triángulos
    e_a = np.concatenate([S[:, 1], S[:, 2], S[:, 0]]); e_b = np.concatenate([S[:, 2], S[:, 0], S[:, 1]])
    opp = np.concatenate([S[:, 0], S[:, 1], S[:, 2]])
    del S
    lo, hi = np.minimum(e_a, e_b), np.maximum(e_a, e_b)
    del e_a, e_b
    key = lo.astype(np.int64) * np.int64(len(x)) + hi
    o = np.argsort(key, kind="stable")
    ks = key[o]
    del key
    pair = np.flatnonzero(ks[1:] == ks[:-1])
    del ks
    i1, i2 = o[pair], o[pair + 1]
    del o, pair
    a, b, p, q = lo[i1], hi[i1], opp[i1], opp[i2]
    del lo, hi, opp, i1, i2
    n_edges = int(a.size)
    amb = np.zeros(n_edges, bool)
    for s0 in range(0, n_edges, 10_000_000):          # por bloques: memoria acotada en nubes densas
        sl = slice(s0, s0 + 10_000_000)
        Pp_ = P[p[sl]]
        A, B, Q = P[a[sl]] - Pp_, P[b[sl]] - Pp_, P[q[sl]] - Pp_
        la, lb, lq = (A ** 2).sum(1), (B ** 2).sum(1), (Q ** 2).sum(1)
        D = (A[:, 0] * (B[:, 1] * lq - Q[:, 1] * lb) - A[:, 1] * (B[:, 0] * lq - Q[:, 0] * lb)
             + la * (B[:, 0] * Q[:, 1] - Q[:, 0] * B[:, 1]))
        L = np.sqrt(np.maximum.reduce([la, lb, lq]))
        amb[sl] = np.abs(D) < k * delta * L ** 3
    n_amb = int(amb.sum())
    p, a, b, q = p[amb].astype(np.int64), a[amb].astype(np.int64), b[amb].astype(np.int64), q[amb].astype(np.int64)
    Pa, Pb, Pp, Pq = P[a], P[b], P[p], P[q]
    # Diferencia máxima entre las dos diagonales: en el cruce de ab con pq (convexo: se puede invertir)
    d1, d2, w0 = Pb - Pa, Pq - Pp, Pp - Pa
    den = d1[:, 0] * d2[:, 1] - d1[:, 1] * d2[:, 0]
    okd = np.abs(den) > 1e-12
    dd = np.where(okd, den, 1.0)
    s_ = (w0[:, 0] * d2[:, 1] - w0[:, 1] * d2[:, 0]) / dd
    r_ = (w0[:, 0] * d1[:, 1] - w0[:, 1] * d1[:, 0]) / dd
    big = okd & (s_ > 0) & (s_ < 1) & (r_ > 0) & (r_ < 1) & \
        (np.abs((z[a] + s_ * (z[b] - z[a])) - (z[p] + r_ * (z[q] - z[p]))) > dz_max)
    a, b, p, q = a[big], b[big], p[big], q[big]
    mask = np.zeros((height, width), bool)
    if a.size:
        res = abs(transform.a)
        quad = np.stack([P[p], P[a], P[q], P[b]], 1)                         # (n, 4, 2)
        c0 = np.floor((quad[:, :, 0].min(1) + ox - transform.c) / res).astype(np.int64)
        c1 = np.floor((quad[:, :, 0].max(1) + ox - transform.c) / res).astype(np.int64)
        r0 = np.floor((transform.f - (quad[:, :, 1].max(1) + oy)) / res).astype(np.int64)
        r1 = np.floor((transform.f - (quad[:, :, 1].min(1) + oy)) / res).astype(np.int64)
        nr, nc = r1 - r0 + 1, c1 - c0 + 1
        cnt = nr * nc
        qi = np.repeat(np.arange(a.size), cnt)                         # pares (cuadrilátero, celda de su caja)
        k_ = np.arange(cnt.sum()) - np.repeat(np.cumsum(cnt) - cnt, cnt)
        rr = r0[qi] + k_ // nc[qi]
        cc = c0[qi] + k_ % nc[qi]
        sel = (rr >= 0) & (rr < height) & (cc >= 0) & (cc < width)
        qi, rr, cc = qi[sel], rr[sel], cc[sel]
        pt = np.c_[transform.c + (cc + 0.5) * res - ox, transform.f - (rr + 0.5) * res - oy]
        aa, bb, pp, qq = a[qi], b[qi], p[qi], q[qi]
        z1 = _two_tri_z(pt, P[aa], P[bb], P[pp], P[qq], z[aa], z[bb], z[pp], z[qq], True)
        z2 = _two_tri_z(pt, P[aa], P[bb], P[pp], P[qq], z[aa], z[bb], z[pp], z[qq], False)
        hit = np.isfinite(z1) & np.isfinite(z2) & (np.abs(z1 - z2) > dz_max)
        mask[rr[hit], cc[hit]] = True
    return mask, {"aristas": n_edges, "cuadrilateros_ambiguos": n_amb, "con_diferencia_mayor": int(a.size)}


def _bary_z(pt, v0, v1, v2, z0, z1, z2):
    e1, e2, w = v1 - v0, v2 - v0, pt - v0
    det = e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0]
    ok = np.abs(det) > 1e-14
    d = np.where(ok, det, 1.0)
    l1 = (w[:, 0] * e2[:, 1] - w[:, 1] * e2[:, 0]) / d
    l2 = (e1[:, 0] * w[:, 1] - e1[:, 1] * w[:, 0]) / d
    l0 = 1 - l1 - l2
    inside = ok & (l0 >= -1e-9) & (l1 >= -1e-9) & (l2 >= -1e-9)
    return np.where(inside, l0 * z0 + l1 * z1 + l2 * z2, np.nan)


def _two_tri_z(pt, A, B, Pp, Pq, za, zb, zp, zq, diag_ab):
    """Z en pt con la diagonal ab (triángulos abp, abq) o con la diagonal pq (pqa, pqb)."""
    if diag_ab:
        z1 = _bary_z(pt, A, B, Pp, za, zb, zp); z2 = _bary_z(pt, A, B, Pq, za, zb, zq)
    else:
        z1 = _bary_z(pt, Pp, Pq, A, zp, zq, za); z2 = _bary_z(pt, Pp, Pq, B, zp, zq, zb)
    return np.where(np.isfinite(z1), z1, z2)


def cell_median(x: np.ndarray, y: np.ndarray, z: np.ndarray, transform, width: int, height: int):
    """Mediana de Z por celda (NaN sin puntos) y número de puntos por celda."""
    col = np.floor((x - transform.c) / transform.a).astype(np.int64)
    row = np.floor((y - transform.f) / transform.e).astype(np.int64)
    ok = (col >= 0) & (col < width) & (row >= 0) & (row < height)
    key = row[ok] * width + col[ok]
    zz = z[ok]
    o = np.lexsort((zz, key))
    key, zz = key[o], zz[o]
    out = np.full(height * width, np.nan)
    cnt = np.zeros(height * width, np.int64)
    if key.size:
        start = np.flatnonzero(np.r_[True, key[1:] != key[:-1]])
        n = np.diff(np.r_[start, key.size])
        lo = zz[start + (n - 1) // 2]
        hi = zz[start + n // 2]
        out[key[start]] = 0.5 * (lo + hi)
        cnt[key[start]] = n
    return out.reshape(height, width), cnt.reshape(height, width)


def unstable_zones(mask: np.ndarray, transform, first_id: int) -> tuple[np.ndarray, list[dict]]:
    """Componentes de celdas con TIN inestable (H31), con ids a partir de first_id."""
    res = abs(transform.a)
    lab, n = ndimage.label(mask, structure=np.ones((3, 3)))
    zones = []
    if n:
        idx = np.arange(1, n + 1)
        area = np.bincount(lab.ravel(), minlength=n + 1)[1:] * res * res
        centers = ndimage.center_of_mass(np.ones_like(lab), lab, idx)
        for k in range(n):
            r, c = centers[k]
            zones.append({"id": int(first_id + k + 1), "area_m2": round(float(area[k]), 1), "pendiente_media": None,
                          "densidad_relativa": None, "tipo": "tin_inestable",
                          "aviso": "TIN inestable (diagonal ambigua de Delaunay): el MDT puede cambiar > 0,1 m; revisar",
                          "center": [round(transform.c + (c + 0.5) * transform.a, 2),
                                     round(transform.f + (r + 0.5) * transform.e, 2)]})
    return np.where(lab > 0, lab + first_id, 0), zones


# H55 (W7): umbrales declarados antes de medir, de la escala del producto (no se calibran). 1 m es el umbral de revisión
# de todas las tablas de validación; 100 m² es un bloque de 10 × 10 m, la escala de la referencia de S-H.
W7_THRESHOLD_M = 1.0
W7_MIN_AREA_M2 = 100.0


def input_ground_zones(z_own: np.ndarray, z_in: np.ndarray, nodata: float, transform,
                       threshold: float = W7_THRESHOLD_M, min_area: float = W7_MIN_AREA_M2):
    """W7 (H55): zonas donde el MDT propio y el TIN del suelo de la ENTRADA (misma malla) difieren más de threshold m.
    D = propio − entrada, solo en celdas con cota en los dos. Componentes conexas (4-vecindad, como los huecos) de área ≥
    min_area. Devuelve (etiquetas 1..n, zonas, estadísticas). Solo describe: no cambia nada."""
    valid = (z_own != nodata) & (z_in != nodata) & np.isfinite(z_own) & np.isfinite(z_in)
    d = np.where(valid, z_own.astype(np.float64) - z_in.astype(np.float64), 0.0)
    lab, n = ndimage.label(valid & (np.abs(d) > threshold))
    cell = abs(transform.a * transform.e)
    labels = np.zeros(lab.shape, np.int32)
    zones = []
    if n:
        cnt = np.bincount(lab.ravel(), minlength=n + 1)
        keep = np.nonzero(cnt[1:] * cell >= min_area)[0] + 1
        objs = ndimage.find_objects(lab)
        for k, old in enumerate(keep, start=1):
            sl = objs[old - 1]
            m = lab[sl] == old
            dz = d[sl][m]
            labels[sl][m] = k
            zones.append({"id": k, "area_m2": round(float(m.sum() * cell), 1), "cells": int(m.sum()),
                          "signo": "propio_mas_alto" if float(np.median(dz)) > 0 else "propio_mas_bajo",
                          "dz_mediana_m": round(float(np.median(dz)), 2), "dz_max_abs_m": round(float(np.abs(dz).max()), 2)})
    stats = {"compared_area_m2": round(float(valid.sum() * cell), 1),
             "cells_over_threshold": int((valid & (np.abs(d) > threshold)).sum())}
    return labels, zones, stats


def write_input_ground_layer(path: Path, labels: np.ndarray, zones: list[dict], transform, crs_wkt: str | None) -> Path:
    """Capa «discrepancia_suelo_entrada» (W7, H55) en el GPKG de huecos (se crea si no existe)."""
    h, w = labels.shape
    mem = gdal.GetDriverByName("MEM").Create("", w, h, 1, gdal.GDT_Int32)
    mem.SetGeoTransform(transform.to_gdal())
    if crs_wkt:
        mem.SetProjection(crs_wkt)
    band = mem.GetRasterBand(1)
    band.WriteArray(labels.astype(np.int32))
    band.SetNoDataValue(0)
    srs = osr.SpatialReference()
    if crs_wkt:
        srs.ImportFromWkt(crs_wkt)
    drv = ogr.GetDriverByName("GPKG")
    ds = drv.Open(str(path), 1) if Path(path).exists() else drv.CreateDataSource(str(path))
    layer = ds.CreateLayer("discrepancia_suelo_entrada", srs, ogr.wkbPolygon)
    layer.CreateField(ogr.FieldDefn("zona_id", ogr.OFTInteger))
    gdal.Polygonize(band, band, layer, 0, [])
    for name, typ in (("area_m2", ogr.OFTReal), ("signo", ogr.OFTString), ("dz_mediana_m", ogr.OFTReal),
                      ("dz_max_abs_m", ogr.OFTReal), ("aviso", ogr.OFTString)):
        layer.CreateField(ogr.FieldDefn(name, typ))
    info = {zz["id"]: zz for zz in zones}
    layer.ResetReading()
    layer.StartTransaction()
    for f in list(layer):
        zz = info.get(f.GetField("zona_id"))
        if zz:
            f.SetField("area_m2", zz["area_m2"])
            f.SetField("signo", zz["signo"])
            f.SetField("dz_mediana_m", zz["dz_mediana_m"])
            f.SetField("dz_max_abs_m", zz["dz_max_abs_m"])
            f.SetField("aviso", "W7: el suelo propio contradice al de la entrada en más de 1 m; revisar (no dice cuál "
                                "tiene razón)")
            layer.SetFeature(f)
    layer.CommitTransaction()
    ds = None
    return path


def write_steep_review(path: Path, labels: np.ndarray, zones: list[dict], transform, crs_wkt: str | None) -> Path:
    """Capa «escarpe_revision» en el GPKG de huecos (se crea si no existe)."""
    h, w = labels.shape
    mem = gdal.GetDriverByName("MEM").Create("", w, h, 1, gdal.GDT_Int32)
    mem.SetGeoTransform(transform.to_gdal())
    if crs_wkt:
        mem.SetProjection(crs_wkt)
    band = mem.GetRasterBand(1)
    band.WriteArray(labels.astype(np.int32))
    band.SetNoDataValue(0)
    srs = osr.SpatialReference()
    if crs_wkt:
        srs.ImportFromWkt(crs_wkt)
    drv = ogr.GetDriverByName("GPKG")
    ds = drv.Open(str(path), 1) if Path(path).exists() else drv.CreateDataSource(str(path))
    layer = ds.CreateLayer("escarpe_revision", srs, ogr.wkbPolygon)
    layer.CreateField(ogr.FieldDefn("zona_id", ogr.OFTInteger))
    gdal.Polygonize(band, band, layer, 0, [])
    for name, typ in (("area_m2", ogr.OFTReal), ("pendiente_media", ogr.OFTReal),
                      ("densidad_relativa", ogr.OFTReal), ("tipo", ogr.OFTString), ("aviso", ogr.OFTString)):
        layer.CreateField(ogr.FieldDefn(name, typ))
    info = {zz["id"]: zz for zz in zones}
    layer.ResetReading()
    # Una sola transacción: al abrir el GPKG en modo actualización, cada SetFeature confirmaba por
    # separado (0,1 s por polígono: 167 s con 1677 polígonos en una tesela urbana).
    layer.StartTransaction()
    for f in list(layer):
        zz = info.get(f.GetField("zona_id"))
        if zz:
            f.SetField("area_m2", zz["area_m2"])
            if zz.get("pendiente_media") is not None:
                f.SetField("pendiente_media", zz["pendiente_media"])
            if zz.get("densidad_relativa") is not None:
                f.SetField("densidad_relativa", zz["densidad_relativa"])
            f.SetField("tipo", zz.get("tipo", "escarpe"))
            f.SetField("aviso", zz.get("aviso", "escarpe con poco suelo: revisar a mano (CloudCompare o líneas de quiebre)"))
            layer.SetFeature(f)
    layer.CommitTransaction()
    ds = None
    return path


def write_mask_layer(path: Path, mask: np.ndarray, transform, crs_wkt: str | None, layer_name: str,
                     tipo: str, aviso: str) -> Path:
    """Capa de polígonos de una máscara de celdas (H41: tesela fallida; H42: ruido bajo a revisar) en el GPKG
    de huecos (se crea si no existe)."""
    h, w = mask.shape
    mem = gdal.GetDriverByName("MEM").Create("", w, h, 1, gdal.GDT_Int32)
    mem.SetGeoTransform(transform.to_gdal())
    if crs_wkt:
        mem.SetProjection(crs_wkt)
    band = mem.GetRasterBand(1)
    band.WriteArray(mask.astype(np.int32))
    band.SetNoDataValue(0)
    srs = osr.SpatialReference()
    if crs_wkt:
        srs.ImportFromWkt(crs_wkt)
    drv = ogr.GetDriverByName("GPKG")
    ds = drv.Open(str(path), 1) if Path(path).exists() else drv.CreateDataSource(str(path))
    layer = ds.CreateLayer(layer_name, srs, ogr.wkbPolygon)
    layer.CreateField(ogr.FieldDefn("valor", ogr.OFTInteger))
    gdal.Polygonize(band, band, layer, 0, [])
    for name in ("tipo", "aviso"):
        layer.CreateField(ogr.FieldDefn(name, ogr.OFTString))
    layer.StartTransaction()
    for f in list(layer):
        f.SetField("tipo", tipo)
        f.SetField("aviso", aviso)
        layer.SetFeature(f)
    layer.CommitTransaction()
    ds = None
    return path


def _nan_filter(arr: np.ndarray, valid: np.ndarray, kind: str, size: float) -> np.ndarray:
    if kind == "gaussian":
        num = ndimage.gaussian_filter(np.where(valid, arr, 0.0), size, mode="nearest")
        den = ndimage.gaussian_filter(valid.astype(float), size, mode="nearest")
        with np.errstate(invalid="ignore", divide="ignore"):
            return np.where(den > 0, num / den, arr)
    if kind == "median":
        k = max(3, int(size) | 1)
        # Rellena sin-dato con el vecino válido más cercano y usa el filtro en C (rápido en MDT grandes).
        idx = ndimage.distance_transform_edt(~valid, return_distances=False, return_indices=True)
        filled = arr[tuple(idx)]
        return ndimage.median_filter(filled, size=k, mode="nearest")
    raise ToolError("Filtro desconocido.")


DESPIKE_MAX_CELLS = 4


def _isolated(z: np.ndarray, valid: np.ndarray, cand: np.ndarray, thr: float, sign: int):
    """Picos (sign=+1) o pozos (-1) AISLADOS entre las celdas candidatas (H21). Una componente
    conexa de candidatos se corrige solo si:
    - es pequeña (<= DESPIKE_MAX_CELLS celdas);
    - su anillo de vecinas válidas es un plano: residuo RMS <= thr/2;
    - TODA la componente queda más de thr por encima (pico) o por debajo (pozo) de ese plano.
    Así se conservan talwegs, cunetas y crestas (componentes lineales largas) y las esquinas de
    plataformas o taludes (su anillo mezcla dos alturas y no es un plano), y la prueba es correcta
    en ladera (el plano sigue la pendiente). Devuelve la máscara a corregir y cuántas componentes
    se conservaron como relieve."""
    lab, n = ndimage.label(cand & valid, structure=np.ones((3, 3)))
    if not n:
        return np.zeros_like(cand, dtype=bool), 0
    size = np.bincount(lab.ravel(), minlength=n + 1)
    ring_lab = ndimage.grey_dilation(lab, size=(3, 3))
    ring = (lab == 0) & (ring_lab > 0) & valid
    rl = ring_lab[ring]
    rr, cc = np.nonzero(ring)
    zr = z[ring]
    cnt = np.bincount(rl, minlength=n + 1).astype(float)
    safe = np.maximum(cnt, 1)
    r0, c0 = np.bincount(rl, rr, n + 1) / safe, np.bincount(rl, cc, n + 1) / safe   # centrado por anillo
    x, y = cc - c0[rl], rr - r0[rl]
    S = lambda w: np.bincount(rl, w, n + 1)  # noqa: E731
    A = np.stack([np.stack([S(x * x), S(x * y), S(x)], -1), np.stack([S(x * y), S(y * y), S(y)], -1),
                  np.stack([S(x), S(y), cnt], -1)], -2)
    rhs = np.stack([S(x * zr), S(y * zr), S(zr)], -1)
    good = cnt >= 5
    good &= np.abs(np.linalg.det(np.where(good[:, None, None], A, np.eye(3)))) > 1e-9
    coef = np.zeros((n + 1, 3))
    coef[good] = np.linalg.solve(A[good], rhs[good][..., None])[..., 0]
    res_ring = zr - (coef[rl, 0] * x + coef[rl, 1] * y + coef[rl, 2])
    rms = np.sqrt(np.bincount(rl, res_ring ** 2, n + 1) / safe)
    ir, ic = np.nonzero(lab)
    il = lab[ir, ic]
    dz = z[ir, ic] - (coef[il, 0] * (ic - c0[il]) + coef[il, 1] * (ir - r0[il]) + coef[il, 2])
    if sign > 0:
        stand = ndimage.minimum(dz, il, np.arange(n + 1)) if il.size else np.zeros(n + 1)
        stand = np.asarray(stand) > thr
    else:
        stand = ndimage.maximum(dz, il, np.arange(n + 1)) if il.size else np.zeros(n + 1)
        stand = np.asarray(stand) < -thr
    ok = good & (size <= DESPIKE_MAX_CELLS) & (rms <= thr / 2) & stand
    ok[0] = False
    return ok[lab], int(n - ok[1:].sum())


def refine(dtm: Path, out: Path, despike_threshold: float, despike_window: int,
           smooth: str, sigma: float, max_change: float | None) -> dict[str, Any]:
    with rasterio.open(dtm) as ds:
        z = ds.read(1).astype("float64")
        nodata = ds.nodata
        transform, crs = ds.transform, ds.crs
    valid = np.isfinite(z) if nodata is None else (z != nodata) & np.isfinite(z)
    if not valid.any():
        raise ToolError("El MDT no tiene celdas válidas.")
    orig = z.copy()
    report: dict[str, Any] = {}

    if despike_threshold and despike_threshold > 0:
        win = max(3, int(despike_window) | 1)
        med = _nan_filter(z, valid, "median", win)
        resid = z - med
        spikes, kept_hi = _isolated(z, valid, resid > despike_threshold, despike_threshold, +1)
        pits, kept_lo = _isolated(z, valid, resid < -despike_threshold, despike_threshold, -1)
        rejected = kept_hi + kept_lo
        fixed = spikes | pits
        big = fixed & (np.abs(med - z) > 1.0)
        rr, cc = np.nonzero(big)
        order = np.argsort(-np.abs((med - z)[rr, cc]))[:100]
        big_list = [{"x": round(float(transform.c + (c + 0.5) * transform.a), 2),
                     "y": round(float(transform.f + (r + 0.5) * transform.e), 2),
                     "dz_m": round(float(med[r, c] - z[r, c]), 3)} for r, c in zip(rr[order], cc[order])]
        z = np.where(fixed, med, z)
        report["despike"] = {"window_px": win, "threshold_m": despike_threshold,
                             "max_component_cells": DESPIKE_MAX_CELLS,
                             "spikes_removed": int(spikes.sum()), "pits_removed": int(pits.sum()),
                             "candidates_kept_as_relief": rejected,
                             "corrections_gt_1m": int(big.sum()),
                             "corrections_gt_1m_list": big_list}

    if smooth != "none":
        sm = _nan_filter(z, valid, smooth, sigma)
        if max_change is not None and max_change > 0:
            sm = z + np.clip(sm - z, -max_change, max_change)
        z = np.where(valid, sm, z)
        report["smooth"] = {"method": smooth, "size": sigma, "max_change_m": max_change}

    diff = np.where(valid, z - orig, 0.0)
    out_arr = np.where(valid, z, nodata if nodata is not None else np.nan)
    write_raster(out, out_arr, transform, crs, nodata=nodata)
    changed = valid & (np.abs(diff) > 1e-4)
    report.update({
        "file": str(out),
        "cells_changed": int(changed.sum()),
        "cells_changed_pct": round(100 * float(changed[valid].mean()), 2),
        "rms_change_m": round(float(np.sqrt(np.mean(diff[valid] ** 2))), 4),
        "max_raise_m": round(float(diff.max()), 3),
        "max_lower_m": round(float(diff.min()), 3),
    })
    return {"report": report, "diff": np.where(valid, diff, np.nan), "transform": transform, "crs": crs}
