"""H50: volumen y cobertura con polígono, ponderando cada celda del borde por la fracción de su área dentro del polígono
(antes contaba la celda entera según su centro, con el área exacta del polígono como denominador: coberturas del 96 al
104 % y rechazos por «cobertura < 99 %» en rásteres completos). Sin polígono y con polígonos alineados con las celdas, el
resultado es el de antes."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from topo_mcp import env  # noqa: E402

env.configure()

import rasterio  # noqa: E402
import shapely  # noqa: E402
from rasterio.features import geometry_mask  # noqa: E402
from rasterio.transform import from_origin  # noqa: E402
from shapely.geometry import mapping  # noqa: E402

from topo_mcp import terrain  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402


def _raster(path: Path, z: np.ndarray, res: float, x0=1000.0, y0=2000.0) -> Path:
    with rasterio.open(path, "w", driver="GTiff", width=z.shape[1], height=z.shape[0], count=1, dtype="float64",
                       crs="EPSG:9377", transform=from_origin(x0, y0, res, res), nodata=-9999) as ds:
        ds.write(z, 1)
    return path


def _cone(tmp_path, res):
    n = int(200 / res)
    xs = 1000 + (np.arange(n) + 0.5) * res
    ys = 2000 - (np.arange(n) + 0.5) * res
    X, Y = np.meshgrid(xs, ys)
    return _raster(tmp_path / f"acopio_{res}.tif", 100 + np.clip(4 * (1 - np.hypot(X - 1100.3, Y - 1900.7) / 8), 0, None), res)


def _circle(cx, cy, r, n=65):
    return "POLYGON((" + ",".join(f"{cx + r * math.cos(t)} {cy + r * math.sin(t)}"
                                  for t in np.linspace(0, 2 * math.pi, n)) + "))"


def _old_volume(surface, base, polygon_wkt):
    """El algoritmo anterior (celda entera según su centro), para comparar al bit donde no debe cambiar nada."""
    with rasterio.open(surface) as ds:
        top = ds.read(1, masked=True).astype("float64")
        cell = abs(ds.res[0] * ds.res[1])
        outside = geometry_mask([mapping(shapely.from_wkt(polygon_wkt))], out_shape=(ds.height, ds.width),
                                transform=ds.transform)
    diff = np.ma.masked_where(outside, top - base)
    return (float(np.ma.sum(np.ma.clip(diff, 0, None)) * cell), float(-np.ma.sum(np.ma.clip(diff, None, 0)) * cell),
            diff.count() * cell)


@pytest.mark.parametrize("res", [1.0, 0.5])
def test_circles_on_full_raster_are_never_refused(tmp_path, res):
    """El experimento de la DT (círculos de 5–12 m sobre un acopio, ráster completo): ninguno se rechaza y la cobertura
    está entre 99,99 y 100,00 %, nunca por encima. Con el código anterior, a 1 m se rechazaban 33 de 200."""
    p = _cone(tmp_path, res)
    rng = np.random.default_rng(0)
    covs = []
    for _ in range(60):
        wkt = _circle(1100.3 + rng.uniform(-0.5, 0.5), 1900.7 + rng.uniform(-0.5, 0.5), rng.uniform(5, 12))
        v = terrain.volume(p, base_elevation=100.0, polygon_wkt=wkt)          # sin allow_partial: no debe fallar
        c = v["coverage"]
        covs.append(c["cobertura_pct"])
        assert c["aoi_area_ponderada_m2"] == pytest.approx(c["aoi_area_m2"], rel=1e-9)
        assert c["nodata_area_m2"] == pytest.approx(0.0, abs=1e-6)
    assert 99.99 <= min(covs) and max(covs) <= 100.0


def test_prism_cut_by_unaligned_polygon(tmp_path):
    """Prisma de techo plano (2 m sobre la base, huella alineada con las celdas de 1 m) cortado por un cuadrado girado:
    corte = área de (polígono ∩ huella) × 2 m, con error ≤ 0,1 %. Con el código anterior el error es de varios %."""
    z = np.full((60, 60), 100.0)
    z[20:40, 15:45] = 102.0                                   # huella: x 1015–1045, y 1960–1980
    p = _raster(tmp_path / "prisma.tif", z, 1.0)
    footprint = shapely.box(1015, 1960, 1045, 1980)
    poly = shapely.affinity.rotate(shapely.box(1022.3, 1957.6, 1029.6, 1964.9), 27.0, origin="center")
    v = terrain.volume(p, base_elevation=100.0, polygon_wkt=poly.wkt)
    exact = poly.intersection(footprint).area * 2.0
    assert v["cut_m3"] == pytest.approx(exact, rel=1e-3) and v["fill_m3"] == 0.0
    assert v["coverage"]["cobertura_pct"] == pytest.approx(100.0, abs=0.01)


def test_polygon_out_of_raster_declares_the_area_outside(tmp_path):
    """La detección se conserva: un polígono que sale del ráster declara el área de fuera, ahora exacta, y falla salvo
    allow_partial."""
    p = _raster(tmp_path / "plano.tif", np.full((50, 50), 101.0), 1.0)      # x 1000–1050, y 1950–2000
    poly = shapely.affinity.rotate(shapely.box(1037.2, 1960.4, 1061.7, 1979.9), 13.0, origin="center")
    inside = poly.intersection(shapely.box(1000, 1950, 1050, 2000)).area
    with pytest.raises(ToolError, match="polígono fuera"):
        terrain.volume(p, base_elevation=100.0, polygon_wkt=poly.wkt)
    v = terrain.volume(p, base_elevation=100.0, polygon_wkt=poly.wkt, allow_partial=True)
    assert v["coverage"]["nodata_area_m2"] == pytest.approx(poly.area - inside, abs=1e-3)
    assert v["cut_m3"] == pytest.approx(inside * 1.0, abs=1e-3) and v["warnings"]      # cut_m3 va redondeado a 0,001 m³


def test_aligned_polygon_and_no_polygon_unchanged(tmp_path):
    """Con un polígono alineado con las celdas, todas pesan 0 o 1 y el resultado es el de antes, al bit. Sin polígono
    (huella), el camino no cambia."""
    rng = np.random.default_rng(3)
    z = 100 + rng.normal(0, 1, (80, 80))
    z[10:20, 10:20] = -9999.0                                  # un hueco dentro
    p = _raster(tmp_path / "ruido.tif", z, 0.5)
    for x0, y0, x1, y1 in ((1003.0, 1962.5, 1031.5, 1991.0), (1000.0, 1960.0, 1040.0, 2000.0), (1004.5, 1970.0, 1006.0, 1971.5)):
        wkt = shapely.box(x0, y0, x1, y1).wkt
        v = terrain.volume(p, base_elevation=100.0, polygon_wkt=wkt, allow_partial=True)
        cut, fill, area = _old_volume(p, 100.0, wkt)
        assert (v["cut_m3"], v["fill_m3"], v["area_m2"]) == (round(cut, 3), round(fill, 3), round(area, 3))
    full = terrain.volume(p, base_elevation=100.0, allow_partial=True)
    assert full["coverage"]["aoi_tipo"] == "huella" and "aoi_area_ponderada_m2" not in full["coverage"]
