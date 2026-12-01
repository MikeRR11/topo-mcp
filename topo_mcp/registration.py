"""Registro entre épocas sobre zonas estables (H69).

Dos levantamientos de una misma zona nunca coinciden del todo (otro vuelo, otra georreferenciación, otra época del marco).
Se alinea la época nueva con la antigua usando solo las zonas estables que declara el usuario (vías, roca, losas, bases de
edificios), se mide el error que queda y ese error entra en el umbral de detección de compare_surfaces.

Modelo: la nueva se desplaza t = (Δx, Δy) y se baja Δz; en las celdas estables (centros de la rejilla de la antigua) se
minimiza r(x) = nueva(x + t) − Δz − antigua(x).
- "traslacion": Gauss-Newton. En cada iteración la nueva se remuestrea con la bilineal en x + t y se resuelve
  −∇antigua·δt + δΔz = r por mínimos cuadrados con pesos de Huber (k = 1,5, escala MAD); ∇antigua por diferencias
  centrales. Converge cuando |δ| < 1e-4 m.
- "vertical": t = 0 y Δz = mediana de r.
Observabilidad: λ_min de la covarianza centrada del gradiente de la antigua suavizada con una gaussiana de σ = 1 celda,
sobre las celdas estables. En una zona casi plana el desplazamiento horizontal se confunde con Δz y el residuo no lo
delata; con "traslacion" y λ_min < 3e-4, error (umbral de la DT).
La bilineal es estricta: sin dato si falta cualquiera de los 4 vecinos.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from scipy import ndimage

from .workspace import ToolError

MODELS = ("traslacion", "vertical")
HUBER_K = 1.5
MAD_K = 1.4826                 # σ = 1,4826·MAD para una normal
LAMBDA_MIN = 3e-4              # umbral de observabilidad (DT, hecho 2)
TOL = 1e-4                     # convergencia: |δ| < 1e-4 m
WARN_FRACTION = 0.03           # aviso si más del 3 % de las celdas estables tiene |r| > 6·σ_MAD (Enmienda 1 de la DT)
WARN_SIGMAS = 6.0
NODATA = -9999.0
WARN_UNSTABLE = "parte de las zonas estables cambió o no es estable"
WARN_VERTICAL = ("si hubo desplazamiento horizontal en terreno inclinado, Δz queda sesgado (hecho 1 de la DT: 0,19–0,26 m "
                 "frente a 0,15 m)")
LOD_DEF = ("lod95_estable_m = P95 de |r| en las zonas estables (cuantil empírico, sin suponer ninguna distribución): el 5 % "
           "de lo estable queda por encima, por definición. lod95_normal_m = 1,96·σ_MAD coincide con él solo si el residuo "
           "es gaussiano; en terreno real las colas son pesadas (quiebres del TIN entre épocas) y el P95 es mayor. El P95 se "
           "infla si las zonas estables cambiaron: lo vigila el aviso de |r| > 6·σ_MAD")


def read(path: Path) -> tuple[np.ndarray, Any, Any]:
    with rasterio.open(path) as ds:
        a = ds.read(1).astype("float64")
        if ds.nodata is not None:
            a[a == ds.nodata] = np.nan
        return a, ds.transform, ds.profile.copy()


def bilinear_strict(a: np.ndarray, T, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Bilineal entre centros de celda; NaN si falta cualquiera de los 4 vecinos o el punto cae fuera."""
    inv = ~T
    c = inv.a * x + inv.b * y + inv.c - 0.5
    r = inv.d * x + inv.e * y + inv.f - 0.5
    c0, r0 = np.floor(c).astype(np.int64), np.floor(r).astype(np.int64)
    h, w = a.shape
    ok = (c0 >= 0) & (c0 < w - 1) & (r0 >= 0) & (r0 < h - 1)
    out = np.full(x.shape, np.nan)
    if ok.any():
        fc, fr = (c - c0)[ok], (r - r0)[ok]
        i, j = r0[ok], c0[ok]
        out[ok] = (a[i, j] * (1 - fc) * (1 - fr) + a[i, j + 1] * fc * (1 - fr) + a[i + 1, j] * (1 - fc) * fr
                   + a[i + 1, j + 1] * fc * fr)
    return out


def gradient(a: np.ndarray, T) -> tuple[np.ndarray, np.ndarray]:
    """∇ por diferencias centrales en coordenadas del mapa (x al este, y al norte); NaN en los bordes y junto a huecos."""
    gx = np.full(a.shape, np.nan)
    gy = np.full(a.shape, np.nan)
    gx[:, 1:-1] = (a[:, 2:] - a[:, :-2]) / (2 * T.a)
    gy[1:-1, :] = (a[2:, :] - a[:-2, :]) / (2 * T.e)        # T.e < 0: filas hacia el sur
    return gx, gy


def observability(a: np.ndarray, T, stable: np.ndarray) -> float:
    """λ_min de la covarianza centrada del gradiente de la antigua suavizada con una gaussiana de 1 celda."""
    valid = np.isfinite(a)
    num = ndimage.gaussian_filter(np.where(valid, a, 0.0), 1.0)
    den = ndimage.gaussian_filter(valid.astype("float64"), 1.0)
    sm = np.where(valid, num / np.where(den > 0, den, 1.0), np.nan)
    gx, gy = gradient(sm, T)
    m = stable & np.isfinite(gx) & np.isfinite(gy)
    if m.sum() < 3:
        return 0.0
    G = np.c_[gx[m], gy[m]]
    C = np.cov(G, rowvar=False, bias=True)
    return float(np.linalg.eigvalsh(C)[0])


def huber(r: np.ndarray) -> tuple[np.ndarray, float]:
    med = float(np.median(r))
    s = MAD_K * float(np.median(np.abs(r - med)))
    if s <= 0:
        return np.ones_like(r), s
    u = np.abs(r) / (HUBER_K * s)
    return np.where(u <= 1, 1.0, 1.0 / np.maximum(u, 1e-300)), s


def solve(new: np.ndarray, Tn, old: np.ndarray, To, stable: np.ndarray, model: str,
          max_iter: int) -> dict[str, Any]:
    rows, cols = np.nonzero(stable & np.isfinite(old))
    x = To.c + (cols + 0.5) * To.a + (rows + 0.5) * To.b
    y = To.f + (cols + 0.5) * To.d + (rows + 0.5) * To.e
    zo = old[rows, cols]
    if model == "vertical":
        zn = bilinear_strict(new, Tn, x, y)
        ok = np.isfinite(zn)
        if ok.sum() < 3:
            raise ToolError("Sin zonas estables con dato en las dos superficies no se alinea.")
        dz = float(np.median(zn[ok] - zo[ok]))
        return {"t": (0.0, 0.0), "dz": dz, "iter": 1, "x": x, "y": y, "rows": rows, "cols": cols}
    gx, gy = gradient(old, To)
    g = np.c_[gx[rows, cols], gy[rows, cols]]
    tx = ty = dz = 0.0
    for it in range(1, max_iter + 1):
        zn = bilinear_strict(new, Tn, x + tx, y + ty)
        ok = np.isfinite(zn) & np.isfinite(g).all(axis=1)
        if ok.sum() < 3:
            raise ToolError("Sin zonas estables con dato en las dos superficies no se alinea (tras desplazar la nueva "
                            f"({tx:.3f}, {ty:.3f}) m no queda ninguna celda común).")
        r = zn[ok] - dz - zo[ok]
        w, _ = huber(r)
        A = np.c_[-g[ok, 0], -g[ok, 1], np.ones(ok.sum())]
        Aw = A * w[:, None]
        N = A.T @ Aw
        try:
            d = np.linalg.solve(N, Aw.T @ r)
        except np.linalg.LinAlgError as e:
            raise ToolError("El sistema del registro es singular: las zonas estables no tienen relieve que fije el "
                            "desplazamiento horizontal. Usa model=\"vertical\".") from e
        tx, ty, dz = tx + float(d[0]), ty + float(d[1]), dz + float(d[2])
        if float(np.linalg.norm(d)) < TOL:
            return {"t": (tx, ty), "dz": dz, "iter": it, "x": x, "y": y, "rows": rows, "cols": cols}
    raise ToolError(f"El registro no converge en max_iter = {max_iter} iteraciones (último paso |δ| = "
                    f"{float(np.linalg.norm(d)):.4g} m > {TOL:g} m). Sube max_iter o revisa las zonas estables.")


def residual_stats(r: np.ndarray) -> dict[str, Any]:
    med = float(np.median(r))
    s = MAD_K * float(np.median(np.abs(r - med)))
    a = np.abs(r)
    p95 = float(np.percentile(a, 95))
    normal = 1.96 * s
    return {"mediana_m": med, "sigma_mad_m": s, "rms_m": float(np.sqrt(np.mean(r ** 2))), "p95_abs_m": p95,
            "fraccion_mayor_3sigma": float(np.mean(a > 3 * s)) if s > 0 else 0.0,
            "fraccion_mayor_6sigma": float(np.mean(a > WARN_SIGMAS * s)) if s > 0 else 0.0,
            "lod95_estable_m": p95, "lod95_normal_m": normal,
            "razon_p95_normal": p95 / normal if normal > 0 else None}


def aligned(new: np.ndarray, Tn, shape: tuple[int, int], To, t: tuple[float, float], dz: float) -> np.ndarray:
    """nueva(x + t) − Δz en la rejilla de la antigua; NaN donde falte un vecino de la bilineal."""
    h, w = shape
    rr, cc = np.mgrid[0:h, 0:w]
    x = To.c + (cc + 0.5) * To.a + (rr + 0.5) * To.b
    y = To.f + (cc + 0.5) * To.d + (rr + 0.5) * To.e
    return (bilinear_strict(new, Tn, (x + t[0]).ravel(), (y + t[1]).ravel()) - dz).reshape(h, w)


def write_raster(path: Path, a: np.ndarray, profile: dict[str, Any]) -> None:
    # Teselado: compare_surfaces copia el perfil de su entrada, y un GeoTIFF sin teselas con blockxsize da un aviso de GDAL
    prof = {k: v for k, v in profile.items() if k not in ("blockxsize", "blockysize", "tiled", "interleave")}
    prof.update(dtype="float32", nodata=NODATA, count=1, compress="deflate", tiled=True, blockxsize=256, blockysize=256)
    with rasterio.open(path, "w", **prof) as dst:
        dst.write(np.where(np.isfinite(a), a, NODATA).astype("float32"), 1)


def run(new_p: Path, old_p: Path, stable_zones: str, model: str, max_iter: int, outs: dict[str, Path]) -> dict[str, Any]:
    from .qc import load_polygons
    from rasterio.features import geometry_mask
    if model not in MODELS:
        raise ToolError(f"model debe ser uno de {MODELS} (es {model!r}).")
    if isinstance(max_iter, bool) or not isinstance(max_iter, int) or max_iter < 1:
        raise ToolError("max_iter debe ser un entero ≥ 1.")
    if not stable_zones:
        raise ToolError("Sin zonas estables no se alinea: indica stable_zones (WKT o archivo GPKG, SHP o GeoJSON con "
                        "vías, roca, losas o bases de edificios, en el CRS de las superficies).")
    new, Tn, _ = read(new_p)
    old, To, prof = read(old_p)
    with rasterio.open(old_p) as ds:
        crs = ds.crs
    warns: list[str] = []
    from pyproj import CRS
    geom = load_polygons(stable_zones, CRS.from_user_input(crs) if crs else None, warns, "stable_zones")
    stable = geometry_mask([geom.__geo_interface__], old.shape, To, invert=True) & np.isfinite(old)
    if not stable.any():
        raise ToolError("Sin zonas estables no se alinea: stable_zones no cubre ninguna celda con dato de la antigua.")
    lam = observability(old, To, stable)
    if model == "traslacion" and lam < LAMBDA_MIN:
        raise ToolError(f"Las zonas estables no fijan el desplazamiento horizontal: λ_min = {lam:.3g} < {LAMBDA_MIN:g} "
                        "(umbral de la DT). En una zona casi plana, Δx y Δy se confunden con Δz y el residuo no lo delata "
                        "(hecho 2 de la DT: con λ_min ~1e-5 el error horizontal llega a 31–100 cm con el mismo residuo). "
                        "Añade zonas estables con variedad de pendientes, o usa model=\"vertical\" (solo Δz).")
    sol = solve(new, Tn, old, To, stable, model, max_iter)
    t, dz = sol["t"], sol["dz"]
    zn = bilinear_strict(new, Tn, sol["x"] + t[0], sol["y"] + t[1])
    zo = old[sol["rows"], sol["cols"]]
    ok = np.isfinite(zn)
    r = zn[ok] - dz - zo[ok]
    if r.size < 3:
        raise ToolError("Sin zonas estables con dato en las dos superficies no se alinea.")
    st = residual_stats(r)
    if st["fraccion_mayor_6sigma"] > WARN_FRACTION:
        warns.append(f"{100 * st['fraccion_mayor_6sigma']:.1f} % de las celdas estables tiene |r| > 6·σ_MAD (> "
                     f"{100 * WARN_FRACTION:g} %, umbral de la DT; sin cambio, 0,75–1,31 % en terreno real): "
                     f"{WARN_UNSTABLE}. El LoD (P95) queda inflado.")
    if model == "vertical":
        warns.append(f"Modelo vertical: {WARN_VERTICAL}.")
    res_grid = np.full(old.shape, np.nan)
    rr, cc = sol["rows"][ok], sol["cols"][ok]
    res_grid[rr, cc] = r
    al = aligned(new, Tn, old.shape, To, t, dz)
    write_raster(outs["alineada"], al, prof)
    write_raster(outs["residuo"], res_grid, prof)
    cell = abs(To.a * To.e)
    from .workspace import file_sha256
    result = {
        "modelo": model, "desplazamiento": {"dx_m": t[0], "dy_m": t[1], "dz_m": dz},
        "convencion": "r(x) = nueva(x + t) − Δz − antigua(x); alineada(x) = nueva(x + t) − Δz en la rejilla de la antigua",
        "iteraciones": sol["iter"], "convergencia_m": TOL,
        "observabilidad": {"lambda_min": lam, "umbral": LAMBDA_MIN, "origen": "umbral elegido por la DT (hecho 2)",
                           "definicion": "λ mínimo de la covarianza centrada del gradiente de la antigua suavizada con una "
                                         "gaussiana de σ = 1 celda, en las celdas estables"},
        "robusto": {"huber_k": HUBER_K, "escala": "MAD (σ = 1,4826·MAD)"},
        "zonas_estables": {"celdas": int(stable.sum()), "celdas_con_dato_en_las_dos": int(r.size),
                           "area_m2": float(stable.sum() * cell)},
        "residuo_estable": st, "lod95_estable_m": st["lod95_estable_m"], "lod95_estable_definicion": LOD_DEF,
        "superficies": {"nueva": {"archivo": new_p.name, "sha256": file_sha256(new_p)},
                        "antigua": {"archivo": old_p.name, "sha256": file_sha256(old_p)},
                        "alineada": {"archivo": outs["alineada"].name, "sha256": file_sha256(outs["alineada"])}},
        "validacion": "sin validación con dos épocas reales: solo sintéticos (hecho 4 de la DT)",
        "avisos": warns,
    }
    outs["json"].write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result


def check_registration(reg_json: Path, new_p: Path, old_p: Path) -> dict[str, Any]:
    """compare_surfaces con registration_json: la nueva tiene que ser la alineada del registro y la antigua, la suya."""
    from .workspace import file_sha256
    try:
        reg = json.loads(Path(reg_json).read_text(encoding="utf-8"))
        sup = reg["superficies"]
        lod = float(reg["lod95_estable_m"])
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise ToolError(f"registration_json ({Path(reg_json).name}) no es el JSON de register_surfaces: {e}") from e
    if file_sha256(new_p) != sup["alineada"]["sha256"]:
        raise ToolError(f"surface_new ({new_p.name}) no es la alineada de ese registro ({sup['alineada']['archivo']}, por "
                        "sha256): compara la superficie que produjo register_surfaces.")
    if file_sha256(old_p) != sup["antigua"]["sha256"]:
        raise ToolError(f"surface_old ({old_p.name}) no es la antigua de ese registro ({sup['antigua']['archivo']}, por "
                        "sha256).")
    return {"archivo": Path(reg_json).name, "modelo": reg.get("modelo"), "desplazamiento": reg.get("desplazamiento"),
            "lod95_estable_m": lod, "residuo_estable": reg.get("residuo_estable"),
            "observabilidad": reg.get("observabilidad"), "avisos": reg.get("avisos", [])}
