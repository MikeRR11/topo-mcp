"""Refinamiento del suelo (ground.refine) sobre terrenos sintéticos: vaguadas, crestas, grupos bajos."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from topo_mcp import env  # noqa: E402

env.configure()  # DLL de GDAL/PROJ/SciPy en Windows sin activar el entorno conda

from topo_mcp import ground  # noqa: E402
from make_sample import X0, Y0, ground_array  # noqa: E402

SIZE = 80.0


def _near_axis(a, width):
    return np.abs(a["Y"] - (Y0 + SIZE / 2)) < width


def test_envelope_is_default_and_unchanged():
    a = ground_array("flat", seed=1)
    b = a.copy()
    r1 = ground.refine(a, 2.0, 0.15, 1.0)
    r2 = ground.refine(b, 2.0, 0.15, 1.0, algorithm="envelope")
    assert r1["algorithm"] == "envelope" and r1 == r2
    assert np.array_equal(a["Classification"], b["Classification"])
    with pytest.raises(ValueError):
        ground.refine(a.copy(), algorithm="nope")


def test_v_valley_thalweg_kept_as_ground():
    a = ground_array("valley", seed=2, slope=1.0)
    info = ground.refine(a, 2.0, 0.15, 1.0, algorithm="axelsson")
    assert info["applied"] and info["algorithm"] == "axelsson"
    th = _near_axis(a, 1.0)
    assert (a["Classification"][th] == 2).mean() > 0.95, info
    assert (a["Classification"] == 7).mean() < 0.001, info
    assert info["pit_seeds"] == 0


def test_v_valley_median_test_would_drop_thalweg_seeds():
    """Referencia del problema que corrige el plano local: con flancos de 150 % la mediana 5×5
    queda muy por encima del fondo y el algoritmo histórico marca semillas del thalweg como pozo."""
    a = ground_array("valley", seed=3, slope=1.5)
    info = ground.refine(a, 2.0, 0.15, 1.0)
    assert info["pit_seeds"] > 0
    b = ground_array("valley", seed=3, slope=1.5)
    assert ground.refine(b, 2.0, 0.15, 1.0, algorithm="axelsson")["pit_seeds"] == 0


def test_crest_kept_as_ground():
    """Cresta con flancos de 150 %: la cuerda del TIN de semillas pasa ~1,5 m bajo la cima. La
    salvaguarda de facetas vecinas la conserva donde la pendiente estimada supera steep_slope; en
    la cima la pendiente estimada (media de |gradiente| 3×3) es ~0,8, así que hace falta
    steep_slope < 0,8 (con el valor por defecto, 1,0, la cima de esta cresta NO se protege)."""
    a = ground_array("crest", seed=4, slope=1.5)
    b = a.copy()
    old = ground.refine(b, 2.0, 0.15, 1.0)
    info = ground.refine(a, 2.0, 0.15, 1.0, algorithm="axelsson", steep_slope=0.5)
    crest = _near_axis(a, 0.75)
    kept_new = (a["Classification"][crest] == 2).mean()
    kept_old = (b["Classification"][crest] == 2).mean()
    assert kept_new > 0.9, (kept_new, kept_old, info)
    assert kept_new > kept_old
    assert old["removed_above_envelope"] > info["removed_above_envelope"]


def test_gentle_crest_kept_with_vertex_planes():
    """En crestas suaves (< steep_slope) la cima se conserva activando los planos tangentes."""
    a = ground_array("crest", seed=8, slope=0.8)
    ground.refine(a, 2.0, 0.15, 1.0, algorithm="axelsson", vertex_planes=True, steep_slope=0.0)
    assert (a["Classification"][_near_axis(a, 0.75)] == 2).mean() > 0.9


def test_debug_returns_tin_vertices():
    a = ground_array("flat", seed=9)
    info = ground.refine(a, 2.0, 0.15, 1.0, algorithm="axelsson", debug=True)
    v = info["_tin_vertices"]
    assert v.size == info["seeds"] + info["densified_vertices"]
    assert (a["Classification"][v] == 2).all()


def test_low_point_group_to_class_7_and_shrubs_removed():
    a = ground_array("flat", seed=5)
    rng = np.random.default_rng(6)
    # grupo de 4 puntos 0,7 m por debajo (menos que pit_threshold: solo lo detecta R4)
    cx, cy = X0 + 30.0, Y0 + 30.0
    gx, gy = cx + rng.uniform(-0.4, 0.4, 4), cy + rng.uniform(-0.4, 0.4, 4)
    gz = 1000 + 0.05 * (gx - X0) + 0.02 * (gy - Y0) - 0.7
    # matorral: 30 puntos 0,4-0,6 m sobre el suelo
    sx, sy = X0 + 50 + rng.uniform(0, 3, 30), Y0 + 50 + rng.uniform(0, 3, 30)
    sz = 1000 + 0.05 * (sx - X0) + 0.02 * (sy - Y0) + rng.uniform(0.4, 0.6, 30)
    extra = np.zeros(34, dtype=a.dtype)
    extra["X"], extra["Y"], extra["Z"], extra["Classification"] = (np.r_[gx, sx], np.r_[gy, sy],
                                                                   np.r_[gz, sz], 2)
    a = np.concatenate([a, extra])
    info = ground.refine(a, 2.0, 0.15, 1.0, algorithm="axelsson")
    c = a["Classification"]
    assert (c[-34:-30] == 7).all(), info
    assert info["low_groups"] >= 4
    assert (c[-30:] == 1).mean() > 0.9, info
    assert (c[:-34] == 2).mean() > 0.98, info


def test_low_point_groups_ignore_slopes():
    a = ground_array("valley", seed=7, slope=1.5)
    m = ground.low_point_groups(a["X"] - X0, a["Y"] - Y0, a["Z"])
    assert m.sum() == 0


def test_steep_valley_thalweg_not_pits_h14():
    """H14: en un valle con flancos del 300 %, el suelo del talweg queda bajo la cuerda de su faceta;
    no debe pasar a 7 (antes, 120 puntos). Un pozo aislado real en el flanco sí se detecta."""
    a = ground_array("valley", seed=1, slope=3.0)
    ground.refine(a, algorithm="axelsson")
    assert (a["Classification"] == 7).sum() == 0, int((a["Classification"] == 7).sum())
    b = ground_array("valley", seed=2, slope=3.0)
    i = int(np.argmin(np.hypot(b["X"] - (X0 + 40), b["Y"] - (Y0 + 52))))   # flanco, 12 m del talweg
    b["Z"][i] -= 4.0
    ground.refine(b, algorithm="axelsson")
    assert b["Classification"][i] == 7
    assert (b["Classification"] == 7).sum() <= 3, int((b["Classification"] == 7).sum())


def test_envelope_steep_keep_e0():
    """E0: con steep_keep, en pendiente > umbral el envelope no degrada el suelo del filtro; sin la
    opción el resultado es el histórico (en un valle al 300 % el talweg pasa a 7)."""
    a = ground_array("valley", seed=1, slope=3.0)
    b = a.copy()
    ground.refine(a)                                   # histórico
    info = ground.refine(b, envelope_steep_keep=1.0)
    lost_a = int((a["Classification"] != 2).sum())
    assert lost_a > 0 and int((b["Classification"] != 2).sum()) == 0, (lost_a, info)
    assert info["kept_steep_high"] + info["kept_steep_low"] == lost_a
    # En llano no cambia nada: un arbusto sigue saliendo como 1
    f = ground_array("flat", seed=3)
    i = int(np.argmin(np.hypot(f["X"] - (X0 + 40), f["Y"] - (Y0 + 40))))
    f["Z"][i] += 0.6
    g = f.copy()
    ground.refine(f); ground.refine(g, envelope_steep_keep=1.0)
    assert f["Classification"][i] == 1 and np.array_equal(f["Classification"], g["Classification"])


def test_envelope_seed_rank_h30():
    """H30: con ruido bajo sin marcar (5 cm bajo el suelo en una de cada ~4 celdas), la semilla mínima
    hunde la envolvente y recorta suelo bueno; con seed_rank=1 no. seed_rank=0 es el histórico."""
    a = ground_array("flat", seed=7)
    rng = np.random.default_rng(7)
    low = rng.uniform(size=len(a)) < 0.03
    a["Z"][low] -= 0.12
    b = a.copy()
    ground.refine(a, threshold=0.10)
    ground.ENVELOPE_DEFAULTS["seed_rank"] = 1
    try:
        info = ground.refine(b, threshold=0.10)
    finally:
        ground.ENVELOPE_DEFAULTS["seed_rank"] = 0
    lost_a = int(((a["Classification"] != 2) & ~low).sum())
    lost_b = int(((b["Classification"] != 2) & ~low).sum())
    assert info["seed_rank"] == 1 and lost_b < 0.6 * lost_a, (lost_a, lost_b)   # 239 -> 131 con esta semilla


def test_envelope_below_surface_seeds_ebelow():
    """E-below: con puntos bajos AISLADOS (0,2 %, su escenario de diseño), la limpieza «Below surface» de
    las semillas evita parte del hundimiento; en una ladera limpia del 60 % no quita semillas. Con una
    capa baja generalizada (>= 0,5 % de puntos bajos: muchas semillas hundidas a la vez) no detecta nada,
    porque ninguna semilla destaca frente a sus vecinas: medido, 239 -> 237 puntos perdidos."""
    a = ground_array("flat", seed=7)
    rng = np.random.default_rng(7)
    low = rng.uniform(size=len(a)) < 0.002
    a["Z"][low] -= 0.12
    b = a.copy()
    ground.refine(a, threshold=0.10)
    ground.ENVELOPE_DEFAULTS["below_surface"] = True
    try:
        info = ground.refine(b, threshold=0.10)
        c = ground_array("valley", seed=8, slope=0.6)
        info_slope = ground.refine(c)
    finally:
        ground.ENVELOPE_DEFAULTS["below_surface"] = False
    lost_a = int(((a["Classification"] != 2) & ~low).sum())
    lost_b = int(((b["Classification"] != 2) & ~low).sum())
    assert info["below_surface_seeds_removed"] > 0 and lost_b < 0.8 * lost_a, (lost_a, lost_b, info)   # 188 -> 126
    assert info_slope["below_surface_seeds_removed"] < 0.01 * info_slope["seeds"], info_slope


def test_envelope_seed_cap_dense_edens():
    """E-dens (H32): en una nube densa (300 pts/m², ruido 3,5 cm) el mínimo por celda de 2 m se hunde y
    el refinado de 0,10 m recorta suelo bueno; con seed_cap = 10 se pierde mucho menos. Determinista:
    dos corridas dan el mismo resultado."""
    a = ground_array("flat", seed=9, size=30.0, density=300.0)
    rng = np.random.default_rng(9)
    a["Z"] += rng.normal(0, 0.035, len(a))
    b, c = a.copy(), a.copy()
    ground.refine(a, threshold=0.10)
    ground.ENVELOPE_DEFAULTS["seed_cap"] = 10
    try:
        info = ground.refine(b, threshold=0.10)
        ground.refine(c, threshold=0.10)
    finally:
        ground.ENVELOPE_DEFAULTS["seed_cap"] = None
    lost_a, lost_b = int((a["Classification"] != 2).sum()), int((b["Classification"] != 2).sum())
    assert info["seed_cap_cells"] > 0 and lost_b < 0.5 * lost_a, (lost_a, lost_b)
    assert np.array_equal(b["Classification"], c["Classification"])
