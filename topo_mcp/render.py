"""Vistas rápidas en PNG para que el usuario y el modelo puedan verificar resultados."""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pdal  # noqa: E402
import rasterio  # noqa: E402
from matplotlib.colors import BoundaryNorm, ListedColormap, LightSource  # noqa: E402

from .pdal_engine import ASPRS_CLASSES, reader_for  # noqa: E402

CLASS_COLORS = {
    0: "#9e9e9e", 1: "#bdbdbd", 2: "#a0522d", 3: "#9ccc65", 4: "#43a047", 5: "#1b5e20",
    6: "#e53935", 7: "#ff00ff", 9: "#1e88e5", 10: "#6d4c41", 11: "#424242", 13: "#ffb300",
    14: "#ffd600", 15: "#fb8c00", 17: "#8d6e63", 18: "#d500f9",
}


def _load_points(path: Path, max_points: int) -> np.ndarray:
    stages = [reader_for(path)]
    pipe = pdal.Pipeline(json.dumps(stages))
    n = pipe.execute()
    arr = pipe.arrays[0]
    if n > max_points:
        idx = np.random.default_rng(0).choice(n, max_points, replace=False)
        arr = arr[np.sort(idx)]
    return arr


def render_cloud(path: Path, out: Path, color_by: str = "elevation", view: str = "top",
                 max_points: int = 1_500_000, dpi: int = 130) -> Path:
    pts = _load_points(path, max_points)
    x, y, z = pts["X"], pts["Y"], pts["Z"]
    fig, ax = plt.subplots(figsize=(10, 8))

    if view == "top":
        order = np.argsort(z)  # los puntos altos quedan encima
        h, v = x[order], y[order]
        xlabel, ylabel = "Este (X)", "Norte (Y)"
    elif view in ("front", "side"):
        order = np.argsort(y if view == "front" else x)[::-1]
        h = (x if view == "front" else y)[order]
        v = z[order]
        xlabel, ylabel = ("X" if view == "front" else "Y"), "Z"
    else:
        raise ValueError("view debe ser top, front o side")
    sel = pts[order]
    size = max(0.05, min(2.0, 4e5 / max(len(sel), 1)))

    if color_by == "classification" and "Classification" in sel.dtype.names:
        cls = sel["Classification"].astype(int)
        present = sorted(set(cls.tolist()))
        colors = [CLASS_COLORS.get(c, "#00bcd4") for c in present]
        lut = {c: i for i, c in enumerate(present)}
        cmap = ListedColormap(colors)
        norm = BoundaryNorm(np.arange(len(present) + 1) - 0.5, len(present))
        ax.scatter(h, v, c=[lut[c] for c in cls], s=size, cmap=cmap, norm=norm, linewidths=0)
        handles = [plt.Line2D([], [], marker="o", ls="", color=CLASS_COLORS.get(c, "#00bcd4"),
                              label=f"{c} {ASPRS_CLASSES.get(c, 'Usuario')}") for c in present]
        ax.legend(handles=handles, loc="upper right", fontsize=8, framealpha=0.85)
    elif color_by == "intensity" and "Intensity" in sel.dtype.names:
        it = sel["Intensity"].astype(float)
        lo, hi = np.percentile(it, [2, 98])
        sc = ax.scatter(h, v, c=np.clip(it, lo, hi), s=size, cmap="gray", linewidths=0)
        fig.colorbar(sc, ax=ax, label="Intensidad", shrink=0.8)
    elif color_by == "rgb" and "Red" in sel.dtype.names:
        rgb = np.stack([sel["Red"], sel["Green"], sel["Blue"]], axis=1).astype(float)
        rgb /= 65535.0 if rgb.max() > 255 else 255.0
        ax.scatter(h, v, c=rgb, s=size, linewidths=0)
    else:
        sc = ax.scatter(h, v, c=sel["Z"], s=size, cmap="terrain", linewidths=0)
        fig.colorbar(sc, ax=ax, label="Elevación (Z)", shrink=0.8)

    if view == "top":
        ax.set_aspect("equal")
    ax.set_xlabel(xlabel)
    ax.set_ylabel(ylabel)
    ax.ticklabel_format(useOffset=False, style="plain")
    ax.set_title(f"{path.name} · {view} · {color_by} · {len(sel):,} pts mostrados")
    fig.tight_layout()
    fig.savefig(out, dpi=dpi)
    plt.close(fig)
    return out


def render_raster(path: Path, out: Path, hillshade: bool = True, cmap: str = "terrain",
                  overlay_vector: Path | None = None, dpi: int = 130, diverging: bool = False) -> Path:
    with rasterio.open(path) as ds:
        arr = ds.read(1, masked=True).astype(float)
        b = ds.bounds
        dx, dy = ds.res
    extent = (b.left, b.right, b.bottom, b.top)
    fig, ax = plt.subplots(figsize=(10, 8))
    if diverging:
        lim = float(np.nanpercentile(np.abs(arr.compressed()), 98)) if arr.count() else 1.0
        im = ax.imshow(arr, extent=extent, cmap="RdBu_r", vmin=-lim, vmax=lim)
        fig.colorbar(im, ax=ax, label="Cambio (m)", shrink=0.8)
    else:
        im = ax.imshow(arr, extent=extent, cmap=cmap)
        fig.colorbar(im, ax=ax, label="Elevación", shrink=0.8)
        if hillshade and arr.count():
            from scipy import ndimage
            # Rellena sin-dato con el vecino válido más cercano: evita falsos relieves en bordes y huecos.
            idx = ndimage.distance_transform_edt(np.ma.getmaskarray(arr), return_distances=False,
                                                 return_indices=True)
            filled = arr.data[tuple(idx)]
            hs = LightSource(azdeg=315, altdeg=45).hillshade(filled, vert_exag=1, dx=dx, dy=dy)
            ax.imshow(np.ma.masked_where(arr.mask, hs), extent=extent, cmap="gray", alpha=0.35)
    if overlay_vector is not None:
        _overlay_lines(ax, overlay_vector)
    ax.set_aspect("equal")
    ax.ticklabel_format(useOffset=False, style="plain")
    ax.set_title(path.name)
    fig.tight_layout()
    fig.savefig(out, dpi=dpi)
    plt.close(fig)
    return out


def _overlay_lines(ax, vector: Path) -> None:
    from osgeo import ogr
    ds = ogr.Open(str(vector))
    if ds is None:
        return
    layer = ds.GetLayer(0)
    for feat in layer:
        geom = feat.GetGeometryRef()
        if geom is None:
            continue
        geoms = [geom.GetGeometryRef(i) for i in range(geom.GetGeometryCount())] \
            if geom.GetGeometryCount() > 0 and geom.GetGeometryName().startswith("MULTI") else [geom]
        tipo = feat.GetField("TIPO") if layer.GetLayerDefn().GetFieldIndex("TIPO") >= 0 else None
        lw, col = (0.9, "#3e2723") if tipo == "maestra" else (0.4, "#5d4037")
        for g in geoms:
            pts = np.array(g.GetPoints())
            if len(pts):
                ax.plot(pts[:, 0], pts[:, 1], color=col, lw=lw)


GAP_CATEGORIES = [
    ("Medido (suelo en la celda)", "#e0e0e0"),
    ("Interpolado bajo edificación", "#fb8c00"),
    ("Interpolado bajo vegetación", "#7cb342"),
    ("Interpolado sin datos", "#fdd835"),
    ("Interpolado bajo puntos sin clasificar", "#26a69a"),
    ("Sin dato (vacío enmascarado)", "#e53935"),
    ("Fuera de la huella", "#ffffff"),
    ("Interpolado por muestreo (densidad)", "#c9ced6"),
]


def render_gap_map(an: dict, transform, out: Path, title: str, dpi: int = 130) -> Path:
    cat = np.zeros(an["action"].shape, dtype=np.uint8)
    interp = an["action"] == 1
    cat[interp & (an["cause"] == 1)] = 1
    cat[interp & (an["cause"] == 2)] = 2
    cat[interp & (an["cause"] == 3)] = 3
    cat[interp & (an["cause"] == 4)] = 4
    cat[interp & (an["cause"] == 5)] = 7
    cat[(an["action"] == 2) & an["footprint"]] = 5
    cat[~an["footprint"]] = 6
    h, w = cat.shape
    extent = (transform.c, transform.c + w * transform.a, transform.f + h * transform.e, transform.f)
    cmap = ListedColormap([c for _, c in GAP_CATEGORIES])
    norm = BoundaryNorm(np.arange(len(GAP_CATEGORIES) + 1) - 0.5, len(GAP_CATEGORIES))
    fig, ax = plt.subplots(figsize=(10, 8))
    ax.imshow(cat, extent=extent, cmap=cmap, norm=norm, interpolation="nearest")
    present = sorted(set(np.unique(cat).tolist()))
    handles = [plt.Line2D([], [], marker="s", ls="", ms=10, color=GAP_CATEGORIES[i][1],
                          markeredgecolor="#757575", label=GAP_CATEGORIES[i][0]) for i in present]
    ax.legend(handles=handles, loc="upper right", fontsize=8, framealpha=0.9)
    ax.set_aspect("equal")
    ax.ticklabel_format(useOffset=False, style="plain")
    ax.set_title(title)
    fig.tight_layout()
    fig.savefig(out, dpi=dpi)
    plt.close(fig)
    return out


def render_profile(rows: list[tuple], out: Path, title: str, dpi: int = 130) -> Path:
    d = np.array([r[0] for r in rows], dtype=float)
    z = np.array([np.nan if r[3] is None else r[3] for r in rows], dtype=float)
    fig, ax = plt.subplots(figsize=(11, 4))
    ax.plot(d, z, color="#5d4037", lw=1.3)
    ax.fill_between(d, z, np.nanmin(z) if np.isfinite(z).any() else 0, color="#d7ccc8", alpha=0.6)
    ax.set_xlabel("Distancia (m)")
    ax.set_ylabel("Elevación (m)")
    ax.grid(alpha=0.3)
    ax.set_title(title)
    fig.tight_layout()
    fig.savefig(out, dpi=dpi)
    plt.close(fig)
    return out
