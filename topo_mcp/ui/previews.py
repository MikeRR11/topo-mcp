"""Metadatos, miniaturas e imágenes georreferenciadas de los productos para el panel.

- ``overlay``: PNG sin ejes que cubre exactamente la extensión del ráster (para ``ImageStatic``
  de OpenLayers), con la misma idea de color que ``render.render_raster``: rampa ``terrain`` más
  sombreado ``LightSource(315°, 45°)``.
- ``preview``: la vista con ejes de ``render.py`` (la misma que entrega la herramienta ``view``).
- ``thumbnail``: miniatura de cualquier producto (ráster, nube, vector o PNG).

Todo se guarda en caché bajo ``<estado>/cache`` con clave ruta + tamaño + mtime + variante, así
que un producto que cambia en disco se vuelve a generar y uno que no cambia se sirve al instante.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import threading
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from .. import progress as pr

#: pyplot no es seguro entre hilos: las vistas de render.py se generan de una en una
MPL_LOCK = threading.Lock()

#: colores de huecos por causa, iguales a ``render.GAP_CATEGORIES``
GAP_COLORS = {
    "ocluido_edificacion": "#fb8c00",
    "ocluido_vegetacion": "#7cb342",
    "sin_datos": "#fdd835",
    "ocluido_sin_clasificar": "#90a4ae",
}
MASKED_COLOR = "#e53935"

#: estilo de mapa por defecto según el tipo de producto
DEFAULT_STYLE = {"dtm": "hillshade", "dsm": "hillshade", "confidence": "confidence", "diff": "diff",
                 "chm": "chm", "intensity": "gray", "raster": "hillshade"}
STYLES = ("hillshade", "elevation", "confidence", "diff", "chm", "gray")


def _ogr():
    """Módulo OGR con el modo de errores clásico declarado (devuelve None en lugar de lanzar),
    igual que lo usa ``render.py``; además evita el FutureWarning de GDAL 4."""
    from osgeo import ogr

    if not getattr(_ogr, "_done", False):
        ogr.DontUseExceptions()
        _ogr._done = True  # type: ignore[attr-defined]
    return ogr


# --------------------------------------------------------------------------- caché

class Cache:
    """Archivos derivados en disco, con un candado por clave para no generar dos veces."""

    def __init__(self, directory: Path):
        self.dir = directory
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def _lock(self, key: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())

    def get(self, source: Path, variant: str, suffix: str, make: Callable[[Path], Any]) -> Path:
        """Ruta del derivado; lo genera con ``make(tmp)`` si no existe. Si ``make`` devuelve un
        dict, se guarda al lado como .json (ver ``info``)."""
        st = source.stat()
        raw = f"{pr.norm_path(source)}|{st.st_size}|{st.st_mtime_ns}|{variant}"
        key = hashlib.sha1(raw.encode("utf-8")).hexdigest()
        out = self.dir / key[:2] / f"{key}{suffix}"
        if out.exists():
            return out
        with self._lock(key):
            if out.exists():
                return out
            out.parent.mkdir(parents=True, exist_ok=True)
            tag = f".{os.getpid()}.{threading.get_ident()}.tmp"
            tmp = out.with_name(out.stem + tag + suffix)
            try:
                extra = make(tmp)
                if isinstance(extra, dict):  # la ficha se escribe antes: si existe la imagen, existe la ficha
                    side = out.with_suffix(".json")
                    side_tmp = side.with_name(side.stem + tag + ".json")
                    side_tmp.write_text(json.dumps(extra), encoding="utf-8")
                    os.replace(side_tmp, side)
                os.replace(tmp, out)
            finally:
                tmp.unlink(missing_ok=True)
        return out

    @staticmethod
    def info(path: Path) -> dict[str, Any]:
        side = path.with_suffix(".json")
        return json.loads(side.read_text(encoding="utf-8")) if side.exists() else {}


# --------------------------------------------------------------------------- CRS

def crs_info(crs_input: Any) -> dict[str, Any] | None:
    """Descripción del CRS para el mapa: código, cadena proj4 (de la parte horizontal) y WKT."""
    if crs_input is None or crs_input == "":
        return None
    from pyproj import CRS

    try:
        crs = CRS.from_user_input(crs_input.to_wkt() if hasattr(crs_input, "to_wkt") else crs_input)
    except Exception:  # noqa: BLE001 - CRS ilegible: el mapa trabajará en coordenadas locales
        return None
    horiz = crs.sub_crs_list[0] if crs.is_compound and crs.sub_crs_list else crs
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        proj4 = horiz.to_proj4()
    epsg = horiz.to_epsg(min_confidence=70)
    code = f"EPSG:{epsg}" if epsg else "TOPO:" + hashlib.sha1((proj4 or horiz.to_wkt()).encode()).hexdigest()[:8]
    unit = None
    try:
        unit = horiz.axis_info[0].unit_name if horiz.axis_info else None
    except Exception:  # noqa: BLE001
        pass
    return {"code": code, "epsg": epsg, "name": crs.name, "proj4": proj4, "projected": horiz.is_projected,
            "units": unit, "full_epsg": crs.to_epsg(min_confidence=70), "wkt": crs.to_wkt()}


# --------------------------------------------------------------------------- lectura de rásters

def _read_decimated(path: Path, max_px: int) -> tuple[np.ma.MaskedArray, Any, float, float, Any]:
    import rasterio
    from rasterio.enums import Resampling

    with rasterio.open(path) as ds:
        scale = max(ds.width, ds.height) / float(max_px)
        if scale > 1:
            shape = (max(1, int(round(ds.height / scale))), max(1, int(round(ds.width / scale))))
            arr = ds.read(1, out_shape=shape, masked=True, resampling=Resampling.average)
        else:
            arr = ds.read(1, masked=True)
        b = ds.bounds
        crs = ds.crs
    arr = np.ma.masked_invalid(arr.astype("float64"))
    h, w = arr.shape
    return arr, b, (b.right - b.left) / w, (b.top - b.bottom) / h, crs


def _stops(cmap_name: str, n: int = 9) -> list[str]:
    import matplotlib
    from matplotlib.colors import to_hex

    cmap = matplotlib.colormaps[cmap_name]
    return [to_hex(cmap(i / (n - 1))) for i in range(n)]


def _style_params(style: str, arr: np.ma.MaskedArray) -> tuple[str, float, float, str]:
    """(colormap, mínimo, máximo, unidad) del estilo."""
    vals = arr.compressed()
    if not vals.size:
        return "terrain", 0.0, 1.0, "m"
    if style == "diff":
        lim = float(np.percentile(np.abs(vals), 98)) or 1.0
        return "RdBu_r", -lim, lim, "m"
    if style == "confidence":
        hi = float(np.percentile(vals, 99))
        return "RdYlGn_r", 0.0, max(hi, 1.0), "m"
    lo, hi = (float(v) for v in np.percentile(vals, [1, 99]))
    if hi <= lo:
        hi = lo + 1.0
    if style == "chm":
        return "viridis", max(lo, 0.0), hi, "m"
    if style == "gray":
        return "gray", lo, hi, ""
    return "terrain", lo, hi, "m"


def render_overlay(path: Path, style: str, max_px: int, out: Path) -> dict[str, Any]:
    """Escribe el PNG RGBA del ráster (sin ejes) y devuelve su leyenda y extensión."""
    import matplotlib
    from PIL import Image

    arr, b, dx, dy, _ = _read_decimated(path, max_px)
    cmap_name, vmin, vmax, unit = _style_params(style, arr)
    mask = np.ma.getmaskarray(arr)
    norm = np.clip((arr.filled(vmin) - vmin) / (vmax - vmin), 0, 1)
    rgb = matplotlib.colormaps[cmap_name](norm)[..., :3]
    if style == "hillshade" and (~mask).any():
        from matplotlib.colors import LightSource
        from scipy import ndimage

        idx = ndimage.distance_transform_edt(mask, return_distances=False, return_indices=True)
        filled = arr.data[tuple(idx)]
        hs = LightSource(azdeg=315, altdeg=45).hillshade(filled, vert_exag=1, dx=dx, dy=dy)
        rgb = rgb * 0.6 + hs[..., None] * 0.4
    rgba = np.dstack([rgb, (~mask).astype(float)])
    Image.fromarray((rgba * 255).round().astype(np.uint8), "RGBA").save(out, optimize=True)
    return legend_for(style, vmin, vmax, unit, cmap_name) | {
        "extent": [b.left, b.bottom, b.right, b.top], "size": [arr.shape[1], arr.shape[0]]}


def legend_for(style: str, vmin: float, vmax: float, unit: str, cmap_name: str) -> dict[str, Any]:
    labels = {"hillshade": "Elevación", "elevation": "Elevación", "confidence": "Distancia al suelo medido",
              "diff": "Cambio vertical", "chm": "Altura sobre el suelo", "gray": "Valor"}
    return {"style": style, "label": labels.get(style, "Valor"), "min": vmin, "max": vmax, "unit": unit,
            "stops": _stops(cmap_name)}


def overlay(cache: Cache, path: Path, style: str, max_px: int = 2048) -> tuple[Path, dict[str, Any]]:
    """PNG georreferenciado en caché y su ficha (extensión, leyenda)."""
    max_px = int(min(max(max_px, 64), 4096))
    png = cache.get(path, f"overlay:{style}:{max_px}", ".png",
                    lambda tmp: render_overlay(path, style, max_px, tmp))
    return png, Cache.info(png)


# --------------------------------------------------------------------------- metadatos

def raster_meta(path: Path) -> dict[str, Any]:
    import rasterio

    with rasterio.open(path) as ds:
        meta: dict[str, Any] = {
            "type": "raster", "width": ds.width, "height": ds.height,
            "resolution": [abs(ds.res[0]), abs(ds.res[1])], "extent": list(ds.bounds),
            "nodata": ds.nodata, "dtype": ds.dtypes[0], "crs": crs_info(ds.crs),
        }
    arr = _read_decimated(path, 1024)[0]
    vals = arr.compressed()
    if vals.size:
        meta["stats"] = {"min": float(vals.min()), "max": float(vals.max()), "mean": float(vals.mean()),
                         "p2": float(np.percentile(vals, 2)), "p98": float(np.percentile(vals, 98)),
                         "valid_pct": round(100.0 * vals.size / arr.size, 2)}
    return meta


def vector_meta(path: Path) -> dict[str, Any]:
    ogr = _ogr()
    ds = ogr.Open(str(path))
    if ds is None:
        raise ValueError(f"OGR no puede abrir {path.name}")
    layers = []
    extent = None
    crs = None
    for i in range(ds.GetLayerCount()):
        lyr = ds.GetLayer(i)
        defn = lyr.GetLayerDefn()
        try:
            minx, maxx, miny, maxy = lyr.GetExtent()
            ext = [minx, miny, maxx, maxy]
            extent = ext if extent is None else [min(extent[0], minx), min(extent[1], miny),
                                                  max(extent[2], maxx), max(extent[3], maxy)]
        except Exception:  # noqa: BLE001 - capa vacía
            ext = None
        srs = lyr.GetSpatialRef()
        if crs is None and srs is not None:
            crs = crs_info(srs.ExportToWkt())
        layers.append({"name": lyr.GetName(), "features": lyr.GetFeatureCount(),
                       "geometry": ogr.GeometryTypeToName(lyr.GetGeomType()), "extent": ext,
                       "fields": [defn.GetFieldDefn(k).GetName() for k in range(defn.GetFieldCount())]})
    return {"type": "vector", "layers": layers, "extent": extent, "crs": crs}


def cloud_meta(path: Path) -> dict[str, Any]:
    name = path.name.lower()
    if not name.endswith((".las", ".laz")):
        return {"type": "cloud"}
    import laspy

    with laspy.open(path) as r:
        h = r.header
        crs = None
        try:
            parsed = h.parse_crs()
            crs = crs_info(parsed) if parsed is not None else None
        except Exception:  # noqa: BLE001
            pass
        return {"type": "cloud", "points": int(h.point_count),
                "extent": [float(h.mins[0]), float(h.mins[1]), float(h.maxs[0]), float(h.maxs[1])],
                "z_range": [float(h.mins[2]), float(h.maxs[2])], "point_format": int(h.point_format.id),
                "version": str(h.version), "crs": crs}


def product_meta(path: Path, kind: str) -> dict[str, Any]:
    if kind in DEFAULT_STYLE or path.suffix.lower() in pr.RASTER_EXTS:
        meta = raster_meta(path)
        meta["default_style"] = DEFAULT_STYLE.get(kind, "hillshade")
        return meta
    if kind in ("gaps", "contours", "vector"):
        return vector_meta(path)
    if kind == "cloud":
        return cloud_meta(path)
    if kind == "png":
        from PIL import Image

        with Image.open(path) as im:
            return {"type": "image", "width": im.width, "height": im.height}
    return {"type": kind}


# --------------------------------------------------------------------------- GeoJSON y muestreo

def vector_geojson(path: Path, max_features: int = 50_000, simplify: float | None = None) -> dict[str, Any]:
    """GeoJSON en el CRS nativo del archivo (el mapa trabaja en ese CRS, sin reproyectar)."""
    ogr = _ogr()
    ds = ogr.Open(str(path))
    if ds is None:
        raise ValueError(f"OGR no puede abrir {path.name}")
    lyr = ds.GetLayer(0)
    defn = lyr.GetLayerDefn()
    names = [defn.GetFieldDefn(k).GetName() for k in range(defn.GetFieldCount())]
    feats = []
    truncated = False
    for i, f in enumerate(lyr):
        if i >= max_features:
            truncated = True
            break
        g = f.GetGeometryRef()
        if g is None:
            continue
        if simplify:
            g = g.SimplifyPreserveTopology(float(simplify))
        props = {}
        for n in names:
            v = f.GetField(n)
            props[n] = None if isinstance(v, float) and not math.isfinite(v) else v
        feats.append({"type": "Feature", "id": f.GetFID(), "properties": props,
                      "geometry": json.loads(g.ExportToJson(options=["COORDINATE_PRECISION=3"]))})
    return {"type": "FeatureCollection", "features": feats, "truncated": truncated,
            "layer": lyr.GetName(), "total": lyr.GetFeatureCount()}


def sample_value(path: Path, x: float, y: float) -> float | None:
    """Valor del ráster en (x, y) del CRS del ráster, o None fuera o sin dato."""
    import rasterio
    from rasterio.windows import Window

    with rasterio.open(path) as ds:
        row, col = ds.index(x, y)
        if not (0 <= row < ds.height and 0 <= col < ds.width):
            return None
        v = ds.read(1, window=Window(col, row, 1, 1), masked=True)
    if np.ma.getmaskarray(v).all():
        return None
    val = float(v[0, 0])
    return val if math.isfinite(val) else None


# --------------------------------------------------------------------------- miniaturas

def _to_png(rgba: np.ndarray, out: Path) -> None:
    from PIL import Image

    Image.fromarray(rgba, "RGBA").save(out, optimize=True)


def _cloud_thumb(path: Path, out: Path, size: int) -> None:
    """Vista en planta rápida (máximo Z por celda, rampa terrain) leyendo con laspy."""
    import laspy
    import matplotlib

    xs, ys, zs = [], [], []
    with laspy.open(path) as r:
        n = max(int(r.header.point_count), 1)
        step = max(1, n // 600_000)
        mins, maxs = r.header.mins, r.header.maxs
        for pts in r.chunk_iterator(1_000_000):
            xs.append(np.asarray(pts.x)[::step])
            ys.append(np.asarray(pts.y)[::step])
            zs.append(np.asarray(pts.z)[::step])
    x, y, z = (np.concatenate(a) if a else np.zeros(0) for a in (xs, ys, zs))
    w_m, h_m = max(maxs[0] - mins[0], 1e-6), max(maxs[1] - mins[1], 1e-6)
    if w_m >= h_m:
        w, h = size, max(1, int(round(size * h_m / w_m)))
    else:
        w, h = max(1, int(round(size * w_m / h_m))), size
    grid = np.full((h, w), np.nan)
    if x.size:
        c = np.clip(((x - mins[0]) / w_m * (w - 1)).astype(int), 0, w - 1)
        r_ = np.clip(((maxs[1] - y) / h_m * (h - 1)).astype(int), 0, h - 1)
        order = np.argsort(z)  # los puntos altos quedan encima
        grid[r_[order], c[order]] = z[order]
    valid = np.isfinite(grid)
    lo, hi = (np.percentile(grid[valid], [1, 99]) if valid.any() else (0.0, 1.0))
    norm = np.clip((np.nan_to_num(grid, nan=lo) - lo) / max(hi - lo, 1e-6), 0, 1)
    rgb = matplotlib.colormaps["terrain"](norm)[..., :3]
    rgba = np.dstack([rgb, valid.astype(float)])
    _to_png((rgba * 255).round().astype(np.uint8), out)


def _vector_thumb(path: Path, kind: str, out: Path, size: int) -> None:
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    ogr = _ogr()
    ds = ogr.Open(str(path))
    if ds is None:
        raise ValueError(f"OGR no puede abrir {path.name}")
    lyr = ds.GetLayer(0)
    fig = Figure(figsize=(size / 100, size / 100), dpi=100)
    FigureCanvasAgg(fig)
    ax = fig.add_axes((0, 0, 1, 1))
    ax.set_axis_off()
    fields = {lyr.GetLayerDefn().GetFieldDefn(k).GetName() for k in range(lyr.GetLayerDefn().GetFieldCount())}
    for i, f in enumerate(lyr):
        if i > 20_000:
            break
        g = f.GetGeometryRef()
        if g is None:
            continue
        parts = [g.GetGeometryRef(k) for k in range(g.GetGeometryCount())] \
            if g.GetGeometryName().startswith("MULTI") else [g]
        for part in parts:
            name = part.GetGeometryName()
            if name.startswith("POLYGON"):
                ring = part.GetGeometryRef(0)
                pts = np.array(ring.GetPoints() or [])
                if len(pts):
                    cause = f.GetField("causa") if "causa" in fields else None
                    masked = "accion" in fields and f.GetField("accion") == "enmascarado"
                    ax.fill(pts[:, 0], pts[:, 1], color=GAP_COLORS.get(cause, "#90a4ae"), alpha=0.85,
                            ec=MASKED_COLOR if masked else "#3e2723", lw=1.2 if masked else 0.3)
            else:
                pts = np.array(part.GetPoints() or [])
                if len(pts):
                    tipo = f.GetField("TIPO") if "TIPO" in fields else None
                    ax.plot(pts[:, 0], pts[:, 1], color="#c8a27a" if tipo == "maestra" else "#8d6e63",
                            lw=1.1 if tipo == "maestra" else 0.45)
    ax.set_aspect("equal")
    ax.autoscale_view()
    fig.savefig(out, transparent=True)


def _png_thumb(path: Path, out: Path, size: int) -> None:
    from PIL import Image

    with Image.open(path) as im:
        im = im.convert("RGBA")
        im.thumbnail((size, size))
        im.save(out, optimize=True)


def thumbnail(cache: Cache, path: Path, kind: str, size: int = 360) -> Path:
    size = int(min(max(size, 64), 1024))

    def make(tmp: Path) -> None:
        if kind in DEFAULT_STYLE or path.suffix.lower() in pr.RASTER_EXTS:
            render_overlay(path, DEFAULT_STYLE.get(kind, "hillshade"), size, tmp)  # sin ficha
        elif kind == "cloud" and path.name.lower().endswith((".las", ".laz")):
            _cloud_thumb(path, tmp, size)
        elif kind == "cloud":
            full = tmp.with_name(tmp.stem + ".full.png")
            try:
                render_preview(path, kind, full, {"max_points": 200_000, "dpi": 60})
                _png_thumb(full, tmp, size)
            finally:
                full.unlink(missing_ok=True)
        elif kind in ("gaps", "contours", "vector"):
            _vector_thumb(path, kind, tmp, size)
        elif kind == "png":
            _png_thumb(path, tmp, size)
        else:
            raise ValueError("sin miniatura para este tipo")

    return cache.get(path, f"thumb:{size}", ".png", make)


# --------------------------------------------------------------------------- vistas de render.py

def render_preview(path: Path, kind: str, out: Path, opts: dict[str, Any]) -> Path:
    """Vista con ejes generada con las funciones de ``topo_mcp.render`` (igual que ``view``)."""
    from .. import render

    with MPL_LOCK:
        if kind == "cloud":
            return render.render_cloud(path, out, color_by=opts.get("color_by", "elevation"),
                                       view=opts.get("view", "top"),
                                       max_points=int(opts.get("max_points", 1_000_000)),
                                       dpi=int(opts.get("dpi", 110)))
        overlay_vec = opts.get("overlay")
        return render.render_raster(path, out, hillshade=kind not in ("diff", "confidence"),
                                    cmap="RdYlGn_r" if kind == "confidence" else "terrain",
                                    overlay_vector=Path(overlay_vec) if overlay_vec else None,
                                    diverging=kind == "diff", dpi=int(opts.get("dpi", 110)))


def preview(cache: Cache, path: Path, kind: str, opts: dict[str, Any]) -> Path:
    variant = "preview:" + json.dumps(opts, sort_keys=True, default=str)
    overlay_vec = opts.get("overlay")
    if overlay_vec:  # la caché depende también de la versión del vector superpuesto
        st = Path(overlay_vec).stat()
        variant += f"|{st.st_size}|{st.st_mtime_ns}"
    return cache.get(path, variant, ".png", lambda tmp: render_preview(path, kind, tmp, opts))
