"""Base de un acopio tomada de su perímetro (H68).

En un acopio casi nunca hay levantamiento del suelo previo: se dibuja el pie y se supone que el suelo bajo el material se
apoya en ese perímetro. Aquí esa base se construye, se declara y se acompaña de indicadores de cuánto fiarse de ella.

- El perímetro (un Polygon sin agujeros) se densifica cada `step` m, conservando sus vértices (shapely.segmentize). La
  cota de cada muestra es la bilineal de check_accuracy (terrain._bilinear) sobre la superficie; una muestra sin dato es
  un error, nunca se descarta.
- "tin": triangulación restringida de las muestras (shapely.constrained_delaunay_triangles): todos los triángulos quedan
  dentro del polígono, también si es cóncavo. "plano": plano por mínimos cuadrados sobre las mismas muestras.
- Base en cada celda con fracción > 0 dentro del polígono (H50): con el centro dentro, el modelo; con el centro fuera
  (celdas del borde), con "plano" el plano, y con "tin" la cota del perímetro en su punto más cercano.
- Indicadores: RMS del perímetro respecto a su plano, pendiente y azimut del plano, y la caída media hacia fuera
  ∮(z(p) − z(p + δ·n))/δ ds / longitud, con δ = 2 celdas y n la normal exterior: 0 en cualquier plano (∮ n ds = 0); se
  dispara cuando el perímetro va por el flanco del acopio.
- Incertidumbre: la base sale de la misma superficie, así que un sesgo común se cancela. Parte aleatoria de la
  superficie como en H51, más la de la base, u_base = A·σ_r (aleatoria en el perímetro y correlacionada en toda la base:
  cota conservadora), combinadas en cuadratura.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
import shapely
from shapely import wkt as shapely_wkt
from shapely.geometry import Polygon
from shapely.geometry.polygon import orient

from . import uncertainty as unc_mod
from .workspace import ToolError

MODELS = ("tin", "plano")
DELTA_CELLS = 2                  # δ de la caída hacia fuera, en celdas
STEEP_DROP = 0.3                 # m/m: tramo «con caída» para la fracción del perímetro
WARN_DROP = 0.25                 # m/m: aviso de perímetro por el flanco (umbral de la DT)
WARN_FILL = 0.01                 # relleno > 1 % del corte (umbral de la DT)
NODATA = -9999.0
LABEL = ("la base bajo el acopio es una hipótesis, no una medida; su error no entra en la incertidumbre y se indica con la "
         "rugosidad del perímetro")
WARN_DROP_TEXT = ("el perímetro parece ir por el flanco del acopio o por un terreno convexo: la base queda alta y el "
                  "volumen bajo; dibuja el pie con margen fuera")
WARN_FILL_TEXT = "hay material por debajo de la base: revisa el perímetro"
EDGE_RULE = {"tin": "celdas del borde con el centro fuera del polígono: la cota del perímetro en su punto más cercano",
             "plano": "celdas del borde con el centro fuera del polígono: el plano"}
THRESHOLDS = {"caida_aviso_m_m": WARN_DROP, "caida_tramo_m_m": STEEP_DROP, "relleno_aviso_fraccion_del_corte": WARN_FILL,
              "origen": "umbrales elegidos por la DT, no normativos"}
MODEL_UNC = ("Base desde el perímetro: un sesgo común de la superficie se cancela (la base sale de la misma superficie) y "
             "la parte sistemática no se suma. u² = u²_aleatoria_superficie (como en H51) + (A_w·σ_r)², la de la base, "
             "aleatoria en el perímetro y correlacionada en toda la base (cota conservadora); sin correlación entre las "
             "dos (conservador). Con sigma_z_m, σ se trata como aleatoria.")


def check_polygon(polygon_wkt: str) -> Polygon:
    try:
        g = shapely_wkt.loads(polygon_wkt)
    except Exception as e:  # noqa: BLE001 - se declara con el motivo
        raise ToolError(f"polygon_wkt no es un WKT válido: {e}") from e
    if g.geom_type != "Polygon":
        raise ToolError(f"base_perimeter necesita un POLYGON (un acopio por llamada); es {g.geom_type}.")
    if len(g.interiors):
        raise ToolError(f"base_perimeter necesita un polígono sin agujeros (tiene {len(g.interiors)}): un acopio por "
                        "llamada, con su pie como contorno exterior.")
    if not g.is_valid or g.area <= 0:
        raise ToolError("El polígono del acopio no es válido (se corta a sí mismo o no tiene área).")
    return orient(g, sign=1.0)                     # exterior antihorario: la normal exterior es (ty, −tx)


def samples(poly: Polygon, step: float) -> np.ndarray:
    """Muestras del perímetro (x, y), sin repetir la primera, cada ≤ step m y con los vértices del polígono."""
    xy = np.asarray(shapely.segmentize(poly, step).exterior.coords)[:-1]
    return xy


def _plane(xy: np.ndarray, z: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Plano z = a + b·(x − x̄) + c·(y − ȳ) por mínimos cuadrados (centrado: bien condicionado en UTM)."""
    c0 = xy.mean(axis=0)
    A = np.c_[np.ones(len(xy)), xy - c0]
    coef, *_ = np.linalg.lstsq(A, z, rcond=None)
    return coef, c0, z - A @ coef


def _plane_eval(coef: np.ndarray, c0: np.ndarray, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    return coef[0] + coef[1] * (x - c0[0]) + coef[2] * (y - c0[1])


def _tin_eval(poly_xy: np.ndarray, z: np.ndarray, tri_geoms, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Interpolación lineal en los triángulos restringidos; NaN fuera de ellos."""
    from matplotlib.tri import LinearTriInterpolator, Triangulation
    index = {(float(a), float(b)): i for i, (a, b) in enumerate(poly_xy)}
    tris = []
    for g in tri_geoms:
        c = np.asarray(g.exterior.coords)[:3]
        try:
            tris.append([index[(float(a), float(b))] for a, b in c])
        except KeyError as e:
            raise ToolError("La triangulación restringida creó un vértice que no es una muestra del perímetro.") from e
    T = Triangulation(poly_xy[:, 0], poly_xy[:, 1], np.asarray(tris, dtype=int))
    out = LinearTriInterpolator(T, z)(x, y)
    return np.ma.filled(out.astype("float64"), np.nan)


def _perimeter_z(ring, s_cum: np.ndarray, z_closed: np.ndarray, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Cota del perímetro (lineal entre muestras) en el punto del perímetro más cercano a cada (x, y)."""
    d = shapely.line_locate_point(ring, shapely.points(x, y))
    return np.interp(d, s_cum, z_closed)


def _drop(poly_xy: np.ndarray, band: np.ndarray, T, nodata, delta: float) -> dict[str, Any]:
    """Caída media hacia fuera por tramos: en el punto medio de cada tramo, (z(p) − z(p + δ·n))/δ, ponderada por su
    longitud. Exacta en un plano: Σ ℓ·n = 0 en un polígono cerrado."""
    from .terrain import _bilinear
    a, b = poly_xy, np.roll(poly_xy, -1, axis=0)
    t = b - a
    ell = np.hypot(t[:, 0], t[:, 1])
    n = np.c_[t[:, 1], -t[:, 0]] / ell[:, None]          # exterior antihorario → normal exterior
    mid = (a + b) / 2
    z0 = _bilinear(band, T, mid, nodata)
    z1 = _bilinear(band, T, mid + delta * n, nodata)
    ok = np.isfinite(z0) & np.isfinite(z1)
    if not ok.any():
        return {"caida_media_hacia_fuera_m_m": None, "fraccion_caida_mayor_m": None, "tramos": int(len(ell)),
                "tramos_sin_dato": int(len(ell)), "delta_m": delta}
    g = (z0[ok] - z1[ok]) / delta
    L = ell[ok]
    return {"caida_media_hacia_fuera_m_m": float(np.sum(g * L) / np.sum(L)),
            "fraccion_caida_mayor_m": float(np.sum(L[g > STEEP_DROP]) / np.sum(L)),
            "tramos": int(len(ell)), "tramos_sin_dato": int((~ok).sum()), "delta_m": delta}


def build(surface: Path, polygon_wkt: str, model: str, step: float | None) -> dict[str, Any]:
    """La base en la rejilla de la superficie (masked fuera de las celdas con fracción > 0) y su descripción."""
    from .terrain import _bilinear, _polygon_weights
    if model not in MODELS:
        raise ToolError(f"base_perimeter debe ser uno de {MODELS} (es {model!r}).")
    poly = check_polygon(polygon_wkt)
    with rasterio.open(surface) as ds:
        band = ds.read(1).astype("float64")
        nodata = ds.nodata if ds.nodata is not None else NODATA
        T = ds.transform
        res = abs(T.a)
        weights = _polygon_weights(ds, polygon_wkt)
        profile = ds.profile.copy()
    if step is None:
        step = res
    if not (math.isfinite(step) and step > 0):
        raise ToolError("perimeter_step_m debe ser > 0.")
    xy = samples(poly, step)
    z = _bilinear(band, T, xy, nodata)
    bad = ~np.isfinite(z)
    if bad.any():
        where = "; ".join(f"({x:.3f}, {y:.3f})" for x, y in xy[bad][:5])
        raise ToolError(f"{int(bad.sum())} de {len(xy)} muestras del perímetro caen sin dato o fuera de la superficie "
                        f"(p. ej. {where}{' …' if bad.sum() > 5 else ''}). No se descartan: dibuja el pie dentro del área "
                        "con datos o rellena antes los huecos.")
    coef, c0, resid = _plane(xy, z)
    rows, cols = np.nonzero(weights > 0)
    cx = T.c + (cols + 0.5) * T.a + (rows + 0.5) * T.b
    cy = T.f + (cols + 0.5) * T.d + (rows + 0.5) * T.e
    inside = shapely.contains_xy(poly, cx, cy)
    base = np.full(band.shape, np.nan)
    ring = shapely.LinearRing(np.r_[xy, xy[:1]])
    seg = np.hypot(*np.diff(np.r_[xy, xy[:1]], axis=0).T)
    s_cum = np.r_[0.0, np.cumsum(seg)]
    z_closed = np.r_[z, z[:1]]
    fallback = 0
    if model == "plano":
        base[rows, cols] = _plane_eval(coef, c0, cx, cy)
    else:
        tri = shapely.constrained_delaunay_triangles(Polygon(xy)).geoms
        zin = _tin_eval(xy, z, tri, cx[inside], cy[inside])
        miss = ~np.isfinite(zin)                         # centro justo en el contorno: el perímetro
        if miss.any():
            fallback = int(miss.sum())
            ii = np.flatnonzero(inside)[miss]
            zin[miss] = _perimeter_z(ring, s_cum, z_closed, cx[ii], cy[ii])
        base[rows[inside], cols[inside]] = zin
        out = ~inside
        base[rows[out], cols[out]] = _perimeter_z(ring, s_cum, z_closed, cx[out], cy[out])
    ref = np.ma.masked_invalid(base)
    slope = float(math.hypot(coef[1], coef[2]))
    az = None if slope == 0 else float(math.degrees(math.atan2(-coef[1], -coef[2])) % 360.0)
    drop = _drop(xy, band, T, nodata, DELTA_CELLS * res)
    info = {"modelo": model, "muestras": int(len(xy)), "paso_m": float(step),
            "vertices_poligono": int(len(poly.exterior.coords) - 1),
            "longitud_perimetro_m": float(poly.exterior.length),
            "cota_min_m": float(z.min()), "cota_media_m": float(z.mean()), "cota_max_m": float(z.max()),
            "plano": {"pendiente_pct": 100.0 * slope, "azimut_deg": az,
                      "azimut_definicion": "dirección de máxima pendiente descendente, en grados desde el norte",
                      "rms_perimetro_m": float(np.sqrt(np.mean(resid ** 2)))},
            "caida_hacia_fuera": drop,
            "celdas": {"centro_dentro": int(inside.sum()), "borde_centro_fuera": int((~inside).sum()),
                       "dentro_por_perimetro": fallback, "regla_borde": EDGE_RULE[model]},
            "umbrales": THRESHOLDS, "rotulo": LABEL}
    return {"ref": ref, "info": info, "xy": xy, "z": z, "resid": resid, "profile": profile, "weights": weights}


def warnings_for(info: dict[str, Any], cut: float, fill: float) -> list[str]:
    w = []
    d = info["caida_hacia_fuera"]["caida_media_hacia_fuera_m_m"]
    if d is not None and d > WARN_DROP:
        w.append(f"Caída media hacia fuera {d:.3f} m/m > {WARN_DROP:g} (umbral de la DT): {WARN_DROP_TEXT}.")
    if d is None:
        w.append("La caída hacia fuera no se pudo medir: ningún tramo tiene dato a δ fuera del perímetro.")
    elif info["caida_hacia_fuera"]["tramos_sin_dato"]:
        w.append(f"La caída hacia fuera se midió en {info['caida_hacia_fuera']['tramos'] - info['caida_hacia_fuera']['tramos_sin_dato']}"
                 f" de {info['caida_hacia_fuera']['tramos']} tramos: los demás no tienen dato a δ fuera del perímetro.")
    if fill > WARN_FILL * cut:
        w.append(f"Relleno {fill:.3f} m³ > {100 * WARN_FILL:g} % del corte ({cut:.3f} m³; umbral de la DT): {WARN_FILL_TEXT}.")
    w.append(LABEL[0].upper() + LABEL[1:] + ".")
    return w


def uncertainty(diff: np.ma.MaskedArray, w, cell: float, dx: float, dy: float, unc: dict[str, Any]) -> dict[str, Any]:
    """u y U95 del corte, el relleno y el neto con la base del perímetro: sin la parte sistemática (se cancela)."""
    src = unc["sources"][0]
    L = unc.get("L")
    valid = ~np.ma.getmaskarray(diff)
    d = diff.filled(0.0)
    wv = np.where(valid, np.broadcast_to(np.asarray(w, dtype="float64"), d.shape), 0.0)
    sig = src.sigma_r if src.kind == "json" else src.sigma_z
    out = {"modelo": MODEL_UNC, "expansion": unc_mod.EXPANSION, "correlation_length_m": L,
           "fuentes": {src.label: src.info},
           "sesgo_comun": "se cancela: la base sale de la misma superficie; la parte sistemática no se suma",
           "sigma_r_m": unc_mod._num(sig),
           "tratamiento_sigma": ("σ_r = desviación típica del JSON de check_accuracy" if src.kind == "json" else
                                 "sigma_z_m tratada como aleatoria (no se separa la parte sistemática)"),
           "correlacion": (f"superficie: correlación esférica de alcance L = {L:g} m" if L is not None else
                           "superficie: parte aleatoria totalmente correlacionada (cota conservadora)")}
    for name, ww in (("corte", np.where(d > 0, wv, 0.0)), ("relleno", np.where(d < 0, wv, 0.0)), ("neto", wv)):
        sw = float(np.sum(ww))
        A = cell * sw
        q = unc_mod.spherical_sum(ww, dx, dy, L) if L is not None else sw ** 2
        u_s = math.sqrt(cell ** 2 * sig ** 2 * q)
        u_b = A * sig
        u = math.hypot(u_s, u_b)
        out[name] = {"u_m3": unc_mod._num(u), "U95_m3": unc_mod._num(unc_mod.K95 * u), "area_ponderada_m2": unc_mod._num(A),
                     "u_superficie_aleatorio_m3": unc_mod._num(u_s), "u_base_m3": unc_mod._num(u_b),
                     "u_sistematico_m3": 0.0}
    out["avisos"] = list(unc.get("warnings", []))
    return out


def write_products(built: dict[str, Any], tif: Path, gpkg: Path, crs_wkt: str | None) -> None:
    prof = {k: v for k, v in built["profile"].items() if k not in ("blockxsize", "blockysize", "tiled", "interleave")}
    prof.update(dtype="float32", nodata=NODATA, count=1, compress="deflate")
    with rasterio.open(tif, "w", **prof) as dst:
        dst.write(built["ref"].filled(NODATA).astype("float32"), 1)
    from osgeo import ogr, osr
    drv = ogr.GetDriverByName("GPKG")
    ds = drv.CreateDataSource(str(gpkg))
    srs = None
    if crs_wkt:
        srs = osr.SpatialReference()
        srs.ImportFromWkt(crs_wkt)
    lyr = ds.CreateLayer("perimetro", srs, ogr.wkbPoint25D)
    model = built["info"]["modelo"]
    for name in ("x", "y", "z") + (("residuo_plano",) if model == "plano" else ()):
        lyr.CreateField(ogr.FieldDefn(name, ogr.OFTReal))
    lyr.CreateField(ogr.FieldDefn("orden", ogr.OFTInteger))
    for i, ((x, y), z) in enumerate(zip(built["xy"], built["z"])):
        f = ogr.Feature(lyr.GetLayerDefn())
        g = ogr.Geometry(ogr.wkbPoint25D)
        g.AddPoint(float(x), float(y), float(z))
        f.SetGeometry(g)
        f.SetField("x", float(x)); f.SetField("y", float(y)); f.SetField("z", float(z)); f.SetField("orden", i)
        if model == "plano":
            f.SetField("residuo_plano", float(built["resid"][i]))
        lyr.CreateFeature(f)
    ds = None
