"""Perfiles de terreno: análisis rápido de la nube y parámetros recomendados por tipo de terreno.

El objetivo es que el usuario no tenga que conocer SMRF/CSF ni sus umbrales: la herramienta mide
la nube y elige. Solo `montana` está calibrado: con PNOA 4512 (Pirineo, montaña con bosque) y
comprobado en la tesela de prueba 4515, con concordancia frente al CNIG de kappa 0,87, p95 interior
0,37 m y máximo 30 m en escarpes (bench/README.md). Es concordancia con otra clasificación, no
exactitud con puntos de control. Los demás perfiles NO están validados: parten de la literatura y
de los criterios habituales del software comercial (más pendiente y ventana menor en montaña,
ventana grande en ciudad, refinamiento más tolerante en fotogrametría por su ruido). Son puntos de
partida, no valores probados en cada geografía: revisa siempre el resultado.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pdal
from scipy import ndimage

from .pdal_engine import reader_for

# Parámetros de suelo por perfil. method + parámetros del filtro + refinamiento.
PROFILES: dict[str, dict[str, Any]] = {
    "llano": {
        "descripcion": "Llanura o terreno casi plano; pensado para sabana, valles amplios y cultivos (NO VALIDADO: valores de partida).",
        "method": "smrf", "cell": 1.0, "slope": 0.10, "window": 25.0, "threshold": 0.30, "scalar": 1.25,
        "refine_cell": 2.0, "refine_threshold": 0.10, "pit_threshold": 0.8},
    "ondulado": {
        "descripcion": "Colinas suaves y lomeríos (NO VALIDADO: valores de partida).",
        "method": "smrf", "cell": 1.0, "slope": 0.20, "window": 18.0, "threshold": 0.30, "scalar": 1.25,
        "refine_cell": 2.0, "refine_threshold": 0.15, "pit_threshold": 1.0},
    "montana": {
        "descripcion": "Montaña con laderas fuertes. Calibrado en 2 teselas PNOA 2021 del Pirineo (concordancia con el CNIG); no validado con puntos de control.",
        "method": "smrf", "cell": 1.0, "slope": 0.35, "window": 16.0, "threshold": 0.25, "scalar": 1.25,
        "refine_cell": 2.0, "refine_threshold": 0.15, "pit_threshold": 1.0},
    "alta_montana": {
        "descripcion": "Alta montaña y cañones con pendientes > 60 %; pensado para cordillera y escarpes (NO VALIDADO: valores de la literatura).",
        "method": "csf", "csf_resolution": 0.5, "csf_rigidness": 1, "threshold": 0.30,
        "refine_cell": 2.0, "refine_threshold": 0.20, "pit_threshold": 1.5},
    "selva_densa": {
        "descripcion": "Bosque húmedo o selva con dosel cerrado y poco suelo visible; pensado para selva tropical (NO VALIDADO: valores de la literatura).",
        "method": "csf", "csf_resolution": 1.0, "csf_rigidness": 2, "threshold": 0.35,
        "refine_cell": 3.0, "refine_threshold": 0.25, "pit_threshold": 1.5},
    "urbano": {
        "descripcion": "Zona urbana con edificaciones grandes (NO VALIDADO: valores de la literatura). Se elige automáticamente solo si la nube ya trae > 3 % de clase 6 (H13).",
        "method": "smrf", "cell": 1.0, "slope": 0.15, "window": 35.0, "threshold": 0.30, "scalar": 1.25,
        "refine_cell": 2.0, "refine_threshold": 0.15, "pit_threshold": 1.0},
    "fotogrametria": {
        "descripcion": "Nube fotogramétrica (dron/SfM): un solo retorno, más ruido, sin suelo bajo vegetación (NO VALIDADO: valores de la literatura).",
        "method": "smrf", "cell": 0.5, "slope": 0.25, "window": 15.0, "threshold": 0.35, "scalar": 1.25,
        "refine_cell": 1.0, "refine_threshold": 0.25, "pit_threshold": 0.8},
}

GROUND_KEYS = ("method", "cell", "slope", "window", "threshold", "scalar", "csf_resolution", "csf_rigidness",
               "refine_cell", "refine_threshold", "pit_threshold")


def _sample(path: Path, target: int = 1_500_000) -> np.ndarray:
    from .pdal_engine import memory_array
    mem = memory_array(path)
    if mem is not None:  # igual que filters.decimation: uno de cada 'step', empezando por el primero
        return mem[::max(1, int(len(mem) // target))], int(len(mem))
    head = pdal.Pipeline(json.dumps([reader_for(path)])).quickinfo
    n = next(iter(head.values())).get("num_points", target)
    step = max(1, int(n // target))
    from . import lasio
    if lasio.available() and path.suffix.lower() in (".las", ".laz") and not path.name.lower().endswith(".copc.laz"):
        try:  # por bloques: no carga la nube entera (nubes grandes, F3d)
            return lasio.sample(path, step), int(n)
        except Exception:  # noqa: BLE001 - formato raro: PDAL
            pass
    st = [reader_for(path)]
    if step > 1:
        st.append({"type": "filters.decimation", "step": step})
    p = pdal.Pipeline(json.dumps(st))
    p.execute()
    return p.arrays[0], int(n)


# H36: ¿LiDAR o fotogrametría? Antes, «menos de un 2 % de pulsos con varios retornos ⇒ fotogrametría» confundía el
# LiDAR de terreno abierto, sin vegetación que dé segundos retornos (USGS: 19 de 128 ventanas de Grand Teton y 1 de
# 57 de Cameron Peak). Ahora es fotogrametría solo si NO hay ninguna evidencia de LiDAR. Umbrales fijos:
LIDAR_EVIDENCE = {
    "multi_return_min_frac": 0.001,   # ≥ 0,1 % de puntos con NumberOfReturns > 1 (o ReturnNumber > 1)
    "gps_time_min_range_s": 0.01,     # GpsTime con variación (la fotogrametría lo deja en 0 o constante)
    "scan_angle_min_frac": 0.01,      # ≥ 1 % de puntos con ángulo de escaneo distinto de 0
    "intensity_rgb_max_corr": 0.95,   # intensidad no constante y que no sea la luminancia del RGB (|r| < 0,95)
}


def lidar_evidence(a: np.ndarray) -> dict[str, Any]:
    """Señales de que la nube es LiDAR (H36). Cada una es suficiente; sin ninguna, se trata como fotogramétrica
    (con o sin RGB)."""
    names = set(a.dtype.names)
    t = LIDAR_EVIDENCE
    ev: dict[str, Any] = {}
    nret = a["NumberOfReturns"] if "NumberOfReturns" in names else None
    rn = a["ReturnNumber"] if "ReturnNumber" in names else None
    if nret is not None or rn is not None:
        m = np.zeros(len(a), bool)
        if nret is not None:
            m |= nret > 1
        if rn is not None:
            m |= rn > 1
        ev["varios_retornos"] = bool(m.mean() >= t["multi_return_min_frac"])
    if "GpsTime" in names and len(a):
        g = a["GpsTime"].astype(np.float64)
        ev["gps_time"] = bool(np.isfinite(g).any() and float(np.nanmax(g) - np.nanmin(g)) > t["gps_time_min_range_s"])
    if "ScanAngleRank" in names and len(a):
        ev["angulo_escaneo"] = bool((a["ScanAngleRank"] != 0).mean() >= t["scan_angle_min_frac"])
    if "Intensity" in names and len(a):
        it = a["Intensity"].astype(np.float64)
        varies = bool(it.std() > 0)
        if varies and {"Red", "Green", "Blue"} <= names and int(a["Red"].max()) > 0:
            lum = 0.299 * a["Red"].astype(np.float64) + 0.587 * a["Green"] + 0.114 * a["Blue"]
            r = float(np.corrcoef(it, lum)[0, 1]) if lum.std() > 0 else 0.0
            varies = bool(np.isfinite(r) and abs(r) < t["intensity_rgb_max_corr"])
        ev["intensidad"] = varies
    return ev


def _sample_array(arr: np.ndarray, target: int = 1_500_000) -> tuple[np.ndarray, int]:
    """La misma muestra que _sample toma de un array en memoria: uno de cada 'step', empezando por el primero."""
    return arr[::max(1, int(len(arr) // target))], int(len(arr))


def _clean_sample(a: np.ndarray) -> np.ndarray:
    """H41(b2): sin un array ya limpio, se marca el ruido de la propia MUESTRA con los mismos filtros que el flujo
    (estadístico k = 8, 2,5σ y ELM de 10 m) antes de medir. Solo excluye puntos de las métricas: no cambia ninguna
    clase de la nube. En E, el ruido sin clasificar elegía alta_montana o selva_densa en terreno llano."""
    from . import noise
    from . import pdal_engine as eng
    a = a.copy()                      # la muestra puede ser una vista del array del flujo
    noise.statistical(a, 8, 2.5)
    a = eng.run_anchored({"type": "filters.elm", "cell": 10.0}, a, 10.0, inplace=True)
    noise.gross_low(a)                # H42
    return a


def analyze(path: Path, arr: np.ndarray | None = None) -> dict[str, Any]:
    """Métricas del terreno a partir de una muestra (rápido incluso en nubes grandes). H41(b): se miden DESPUÉS de
    marcar el ruido. arr: el array del flujo con el ruido ya marcado (b1, misma muestra que _sample); sin él, se
    limpia la muestra (b2)."""
    if arr is not None:
        a, n_total = _sample_array(arr)
    else:
        a, n_total = _sample(path)
        a = _clean_sample(a)
    cls = a["Classification"]
    keep = (cls != 7) & (cls != 18)
    a = a[keep]
    x, y, z = a["X"], a["Y"], a["Z"]
    area = float((x.max() - x.min()) * (y.max() - y.min())) or 1.0
    names = a.dtype.names
    nret = a["NumberOfReturns"] if "NumberOfReturns" in names else np.ones(len(a))
    multi = float((nret > 1).mean())
    has_rgb = "Red" in names and int(a["Red"].max()) > 0
    evidence = lidar_evidence(a)

    # Superficie inferior en celdas de 5 m: pendiente y altura de la vegetación sobre ella
    cell = 5.0
    # Rejillas de 5 y 2 m atadas al mínimo de la MUESTRA (no ancladas, H33): solo alimentan métricas
    # agregadas para elegir el perfil (pendiente, suelo visible), no la clasificación de ningún punto.
    ix = ((x - x.min()) // cell).astype(np.int64); iy = ((y - y.min()) // cell).astype(np.int64)
    w, h = int(ix.max()) + 1, int(iy.max()) + 1
    zmin = np.full((h, w), np.inf); np.minimum.at(zmin, (iy, ix), z)
    zmax = np.full((h, w), -np.inf); np.maximum.at(zmax, (iy, ix), z)
    valid = np.isfinite(zmin)
    idx = ndimage.distance_transform_edt(~valid, return_distances=False, return_indices=True)
    zf = ndimage.median_filter(zmin[tuple(idx)], size=3)
    gy, gx = np.gradient(zf, cell)
    slope = np.hypot(gx, gy)[valid] * 100
    above = z - zf[iy, ix]
    relief = float(np.percentile(zf[valid], 99) - np.percentile(zf[valid], 1))

    # Suelo visible: puntos a <= 0,3 m del mínimo de su celda de 2 m (aprox. de la densidad de suelo
    # que verá el filtro). Es lo que decide si hay "selva densa", no la presencia de árboles.
    c2 = 2.0
    jx = ((x - x.min()) // c2).astype(np.int64); jy = ((y - y.min()) // c2).astype(np.int64)
    key = jy * (int(jx.max()) + 1) + jx
    m2 = np.full(int(key.max()) + 1, np.inf); np.minimum.at(m2, key, z)
    near = z - m2[key] <= 0.3
    scale = n_total / max(len(a), 1)                       # la muestra está diezmada
    occupied = np.unique(key).size
    ground_density = float(near.sum() * scale / area)
    cells_with_ground = occupied / (((x.max() - x.min()) // c2 + 1) * ((y.max() - y.min()) // c2 + 1))

    has_buildings = bool((cls == 6).mean() > 0.03)
    return {
        "points": n_total,
        "density_pts_m2": round(n_total / area, 2),
        "visible_ground_pts_m2": round(ground_density, 2),
        "ground_cells_2m_pct": round(100 * float(cells_with_ground), 1),
        "multi_return_pct": round(100 * multi, 1),
        "lidar": any(evidence.values()),
        "lidar_evidence": evidence,
        "rgb": has_rgb,
        "slope_p50_pct": round(float(np.percentile(slope, 50)), 1),
        "slope_p90_pct": round(float(np.percentile(slope, 90)), 1),
        "points_above_2m_pct": round(100 * float((above > 2).mean()), 1),
        "relief_m": round(relief, 1),
        "z_range": [round(float(np.percentile(zf[valid], 1)), 1), round(float(np.percentile(zf[valid], 99)), 1)],
        "existing_buildings": has_buildings,
        "extent_min_m": round(float(min(x.max() - x.min(), y.max() - y.min())), 1),
        "noise_pct": round(100 * float(1 - keep.mean()), 2),
    }


def choose(m: dict[str, Any]) -> tuple[str, list[str]]:
    """Perfil recomendado y razones legibles."""
    why: list[str] = []
    if not m["lidar"]:
        why.append("sin evidencia de LiDAR (retornos múltiples, GpsTime, ángulo de escaneo ni intensidad propia): "
                   + ("nube fotogramétrica con RGB" if m.get("rgb") else "nube fotogramétrica o de un solo retorno"))
        return "fotogrametria", why
    if m["existing_buildings"]:
        why.append("la nube ya trae edificaciones clasificadas (> 3 %)")
        return "urbano", why
    s50, gd, veg = m["slope_p50_pct"], m["visible_ground_pts_m2"], m["points_above_2m_pct"]
    if gd < 0.5 and veg > 50:
        why.append(f"solo ~{gd} pts/m² de suelo visible bajo un dosel que reúne el {veg} % de los puntos")
        if s50 > 60:
            why.append(f"pendiente mediana {s50} %: se prioriza el dosel; revisa crestas y escarpes")
        return "selva_densa", why
    if s50 > 60:
        why.append(f"pendiente mediana {s50} %: alta montaña")
        return "alta_montana", why
    if s50 > 25:
        why.append(f"pendiente mediana {s50} %")
        return "montana", why
    if s50 > 8:
        why.append(f"pendiente mediana {s50} %")
        return "ondulado", why
    why.append(f"pendiente mediana {s50} %")
    return "llano", why


def recommend_resolution(ground_spacing: float) -> float:
    """Celda del MDT ~2 veces el espaciado de los puntos de suelo (con 10 % de tolerancia),
    redondeada a valores cartográficos usuales."""
    target = 1.8 * ground_spacing
    for r in (0.25, 0.5, 1.0, 2.0, 5.0, 10.0):
        if r >= target:
            return r
    return 10.0


def recommend_interval(relief_m: float) -> float:
    """Intervalo de curvas para ~25-60 curvas en el área, con valores cartográficos usuales."""
    for iv in (0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 25.0, 50.0):
        if relief_m / iv <= 60:
            return iv
    return 50.0


PLAUSIBLE_RELIEF_FACTOR = 0.25   # H41(b3): relieve mínimo esperable = 0,25 · pendiente mediana · lado menor


def plausibility_warning(name: str, m: dict[str, Any]) -> str | None:
    """H41(b3): aviso (no cambia la elección) si un perfil de pendiente extrema llega con poco relieve medido."""
    if name not in ("alta_montana", "selva_densa"):
        return None
    need = PLAUSIBLE_RELIEF_FACTOR * m["slope_p50_pct"] / 100 * m.get("extent_min_m", 0.0)
    if m["relief_m"] >= need:
        return None
    return (f"Perfil «{name}» con pendiente mediana {m['slope_p50_pct']} % pero solo {m['relief_m']} m de relieve en "
            f"{m.get('extent_min_m')} m (se esperarían ≥ {need:.0f} m): posible ruido sin limpiar (H41). Revisa la nube "
            "o fija el perfil.")


def suggest(path: Path, arr: np.ndarray | None = None) -> dict[str, Any]:
    m = analyze(path, arr)
    name, why = choose(m)
    prof = PROFILES[name]
    spacing = 1 / math.sqrt(max(m["visible_ground_pts_m2"], 0.02))
    out = {
        "profile": name,
        "description": prof["descripcion"],
        "reasons": why,
        "metrics": m,
        "ground_params": {k: prof[k] for k in GROUND_KEYS if k in prof},
        "expected_ground_spacing_m": round(spacing, 2),
        "recommended_dtm_resolution_m": recommend_resolution(spacing),
        "recommended_contour_interval_m": recommend_interval(m["relief_m"]),
    }
    w = plausibility_warning(name, m)
    if w:
        out["warnings"] = [w]
    return out


def resolve(profile: str, path: Path, explicit: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Parámetros finales de suelo: los explícitos (no None) mandan sobre el perfil."""
    info = None
    if profile == "auto":
        info = suggest(path)
        base = dict(info["ground_params"])
    elif profile in PROFILES:
        base = {k: PROFILES[profile][k] for k in GROUND_KEYS if k in PROFILES[profile]}
    else:
        base = {}
    defaults = {"method": "smrf", "cell": 1.0, "slope": 0.15, "window": 18.0, "threshold": 0.5, "scalar": 1.25,
                "csf_resolution": 1.0, "csf_rigidness": 3, "refine_cell": 2.0, "refine_threshold": 0.15,
                "pit_threshold": 1.0}
    out = {**defaults, **base, **{k: v for k, v in explicit.items() if v is not None}}
    return out, info
