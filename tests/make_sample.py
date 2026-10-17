"""Genera una nube sintética de prueba (EPSG:9377, MAGNA-SIRGAS Origen Nacional):
terreno ondulado + árboles + una edificación + ruido. Sin clasificar (clase 1)."""

from __future__ import annotations

import sys
from pathlib import Path

import laspy
import numpy as np
from pyproj import CRS

X0, Y0 = 4_880_000.0, 2_070_000.0
SIZE = 200.0


def ground_z(x, y):
    u, v = (x - X0) / SIZE, (y - Y0) / SIZE
    return 1500 + 12 * u + 6 * v + 4 * np.sin(u * 6) * np.cos(v * 4) + 8 * np.exp(-((u - .7) ** 2 + (v - .3) ** 2) / .02)


LAKE = (X0 + 30, Y0 + 40, 15.0)            # centro x, y, radio: sin retornos (agua)
FOREST = (X0 + 120, Y0 + 150, 25.0, 25.0)   # x0, y0, ancho, alto: dosel denso, sin suelo
ROOF = (X0 + 150, Y0 + 40, 20.0, 15.0)      # techo de la edificación


def make(path: Path, seed: int = 1, spacing: float = 0.5, mound: float = 0.0, gaps: bool = False) -> Path:
    rng = np.random.default_rng(seed)
    n_g = int((SIZE / spacing) ** 2)
    gx = X0 + rng.uniform(0, SIZE, n_g)
    gy = Y0 + rng.uniform(0, SIZE, n_g)
    if gaps:
        lake = np.hypot(gx - LAKE[0], gy - LAKE[1]) < LAKE[2]
        forest = (gx > FOREST[0]) & (gx < FOREST[0] + FOREST[2]) & (gy > FOREST[1]) & (gy < FOREST[1] + FOREST[3])
        roof = (gx > ROOF[0]) & (gx < ROOF[0] + ROOF[2]) & (gy > ROOF[1]) & (gy < ROOF[1] + ROOF[3])
        keep = ~(lake | forest | roof)
        gx, gy = gx[keep], gy[keep]
    gz = ground_z(gx, gy) + rng.normal(0, 0.03, len(gx))
    if mound:  # acopio cónico para probar volúmenes / diferencias
        r = np.hypot(gx - (X0 + 50), gy - (Y0 + 150))
        gz += np.clip(mound * (1 - r / 20), 0, None)

    xs, ys, zs = [gx], [gy], [gz]
    # Árboles: copas esféricas
    for _ in range(60):
        cx, cy = X0 + rng.uniform(10, 120), Y0 + rng.uniform(10, 190)
        h, rad = rng.uniform(4, 12), rng.uniform(1.5, 3.5)
        if gaps and np.hypot(cx - LAKE[0], cy - LAKE[1]) < LAKE[2] + rad:
            continue
        m = 150
        th, ph = rng.uniform(0, 2 * np.pi, m), rng.uniform(0, np.pi / 2, m)
        xs.append(cx + rad * np.cos(th) * np.sin(ph))
        ys.append(cy + rad * np.sin(th) * np.sin(ph))
        zs.append(ground_z(cx, cy) + h - rad + rad * np.cos(ph))
    if gaps:  # dosel continuo del bosque denso (solo primeros retornos, sin suelo)
        m = 6000
        fx = FOREST[0] + rng.uniform(0, FOREST[2], m)
        fy = FOREST[1] + rng.uniform(0, FOREST[3], m)
        xs.append(fx); ys.append(fy); zs.append(ground_z(fx, fy) + rng.uniform(10, 16, m))
    # Arbustos bajos
    bx, by = X0 + rng.uniform(0, SIZE, 3000), Y0 + rng.uniform(0, SIZE, 3000)
    if gaps:
        ok = np.hypot(bx - LAKE[0], by - LAKE[1]) >= LAKE[2]
        bx, by = bx[ok], by[ok]
    xs.append(bx); ys.append(by); zs.append(ground_z(bx, by) + rng.uniform(0.15, 0.45, len(bx)))
    # Edificación: techo plano 20x15 m, 6 m de altura
    rx, ry = X0 + rng.uniform(150, 170, 4000), Y0 + rng.uniform(40, 55, 4000)
    xs.append(rx); ys.append(ry); zs.append(np.full(4000, ground_z(X0 + 160, Y0 + 47) + 6.0))
    # Ruido: puntos altos y bajos aislados
    nx, ny = X0 + rng.uniform(0, SIZE, 150), Y0 + rng.uniform(0, SIZE, 150)
    if gaps:
        ok = np.hypot(nx - LAKE[0], ny - LAKE[1]) >= LAKE[2]
        nx, ny = nx[ok], ny[ok]
    xs.append(nx); ys.append(ny); zs.append(ground_z(nx, ny) + rng.choice([-1, 1], len(nx)) * rng.uniform(15, 40, len(nx)))

    x, y, z = (np.concatenate(a) for a in (xs, ys, zs))
    header = laspy.LasHeader(point_format=6, version="1.4")
    header.offsets = [X0, Y0, 0]
    header.scales = [0.001, 0.001, 0.001]
    header.add_crs(CRS.from_epsg(9377))
    las = laspy.LasData(header)
    las.x, las.y, las.z = x, y, z
    las.classification = np.ones(len(x), dtype=np.uint8)
    las.intensity = rng.integers(200, 4000, len(x)).astype(np.uint16)
    las.return_number = np.ones(len(x), dtype=np.uint8)
    las.number_of_returns = np.ones(len(x), dtype=np.uint8)
    path.parent.mkdir(parents=True, exist_ok=True)
    las.write(path)
    return path


def ground_array(kind: str, seed: int = 0, size: float = 80.0, density: float = 4.0,
                 slope: float = 1.0) -> np.ndarray:
    """Array estructurado (X, Y, Z, Classification=2) de un terreno sintético para probar el
    refinamiento de suelo sin PDAL. kind:
    - "valley": valle en V a lo largo de X (thalweg en y = size/2), flancos con ``slope`` m/m.
    - "crest": cresta (V invertida) a lo largo de X.
    - "flat": plano casi horizontal."""
    rng = np.random.default_rng(seed)
    n = int(size * size * density)
    x = X0 + rng.uniform(0, size, n)
    y = Y0 + rng.uniform(0, size, n)
    u = np.abs(y - (Y0 + size / 2))
    base = 1000 + 0.05 * (x - X0)
    if kind == "valley":
        z = base + slope * u
    elif kind == "crest":
        z = base - slope * u
    elif kind == "flat":
        z = base + 0.02 * (y - Y0)
    else:
        raise ValueError(kind)
    z = z + rng.normal(0, 0.02, n)
    a = np.zeros(n, dtype=[("X", "f8"), ("Y", "f8"), ("Z", "f8"), ("Classification", "u1")])
    a["X"], a["Y"], a["Z"], a["Classification"] = x, y, z, 2
    return a


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("sample_data/terreno.laz")
    print(make(out, gaps="--gaps" in sys.argv))
