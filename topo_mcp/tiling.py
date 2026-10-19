"""Teselado automático de nubes que no caben en memoria (F3d).

El plan se decide AL PRINCIPIO, con la cabecera y la RAM disponible, y con margen: cada tesela con
su buffer debe caber en FILL_FRACTION de la RAM disponible (la densidad no es uniforme).

- Rejilla de teselas anclada a la del MDT (múltiplos de la resolución y de 10 m): cada tesela
  escribe exactamente sus celdas del ráster global, sin solapes ni remuestreo.
- Cada punto pertenece al núcleo de UNA tesela (floor((x - x0) / lado)); el buffer (por defecto
  50 m, H2: el borde clasificado con 50 m iguala al procesamiento completo) solo da contexto a
  SMRF, al refinado y al TIN, y luego se descarta.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from . import batch

FILL_FRACTION = 0.6        # fracción de la RAM disponible que puede usar una tesela con buffer
MIN_TILE_M = 100.0
DEFAULT_BUFFER_M = 50.0


@dataclass
class Tile:
    i: int
    j: int
    core: tuple[float, float, float, float]      # minx, miny, maxx, maxy (semiabierto, salvo el borde final)
    buffered: tuple[float, float, float, float]
    col0: int                                    # ventana en el ráster global (columnas / filas desde arriba)
    row0: int
    ncols: int
    nrows: int


def tile_side(points: int, area_m2: float, buffer_m: float, avail_bytes: int | None = None) -> float:
    """Lado (m) de la mayor tesela cuadrada que, con su buffer, cabe en FILL_FRACTION de la RAM."""
    avail = batch.free_ram_bytes() if avail_bytes is None else avail_bytes
    dens = points / max(area_m2, 1.0)
    budget = max(FILL_FRACTION * avail - batch.MEMORY_MARGIN_BYTES, 0)
    side_with_buffer = math.sqrt(budget / (batch.BYTES_PER_POINT_PEAK * dens)) if dens > 0 else 1e9
    return max(MIN_TILE_M, math.floor((side_with_buffer - 2 * buffer_m) / 10.0) * 10.0)


def plan(bounds: dict, resolution: float, side_m: float, buffer_m: float, transform, width: int,
         height: int) -> list[Tile]:
    """Teselas que cubren la rejilla global (transform, width, height) del MDT."""
    res = abs(transform.a)
    step = max(1, int(round(math.ceil(side_m / res))))      # celdas por lado
    x0 = transform.c
    y_bottom = transform.f - height * res
    nx, ny = math.ceil(width / step), math.ceil(height / step)
    tiles = []
    for j in range(ny):
        for i in range(nx):
            c0, r_from_bottom = i * step, j * step
            ncols = min(step, width - c0)
            nrows = min(step, height - r_from_bottom)
            minx, miny = x0 + c0 * res, y_bottom + r_from_bottom * res
            maxx, maxy = minx + ncols * res, miny + nrows * res
            tiles.append(Tile(i, j, (minx, miny, maxx, maxy),
                              (minx - buffer_m, miny - buffer_m, maxx + buffer_m, maxy + buffer_m),
                              c0, height - r_from_bottom - nrows, ncols, nrows))
    return tiles


def core_mask(arr: np.ndarray, tile: Tile, tiles: list[Tile]) -> np.ndarray:
    """Puntos del núcleo de la tesela: intervalos semiabiertos [min, max), cerrados en el último
    borde de la rejilla, para que cada punto caiga en una sola tesela."""
    minx, miny, maxx, maxy = tile.core
    last_i = tile.i == max(t.i for t in tiles)
    last_j = tile.j == max(t.j for t in tiles)
    x, y = arr["X"], arr["Y"]
    mx = (x >= minx) & ((x <= maxx) if last_i else (x < maxx))
    my = (y >= miny) & ((y <= maxy) if last_j else (y < maxy))
    if tile.i == 0:
        mx |= x < minx   # puntos fuera de la rejilla por redondeo: a la primera/última tesela
    if last_i:
        mx |= x > maxx
    if tile.j == 0:
        my |= y < miny
    if last_j:
        my |= y > maxy
    return mx & my


def describe(tiles: list[Tile], side_m: float, buffer_m: float, counts: list[int] | None = None) -> dict[str, Any]:
    out = {"tiles": len(tiles), "tile_side_m": side_m, "buffer_m": buffer_m,
           "grid": [max(t.i for t in tiles) + 1, max(t.j for t in tiles) + 1]}
    if counts:
        out["points_per_tile_with_buffer"] = {"min": int(min(counts)), "max": int(max(counts))}
    return out
