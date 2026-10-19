"""Prueba de extremo a extremo de las herramientas sobre datos sintéticos.
Ejecutar:  python -m pytest tests -q   (desde la carpeta topo-mcp)"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from topo_mcp import server as s  # noqa: E402
from topo_mcp.workspace import ToolError, output_dir  # noqa: E402
from make_sample import X0, Y0, make  # noqa: E402


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    d = tmp_path_factory.mktemp("topo")
    return {"base": make(d / "terreno.laz", seed=1),
            "after": make(d / "terreno_acopio.laz", seed=2, mound=6.0)}


def test_inspect(data):
    info = s.inspect_cloud(str(data["base"]), full_stats=True)
    assert info["points"] > 150_000
    assert info["crs"]["epsg"] == 9377 and info["crs"]["projected"]
    assert "1 No clasificado" in info["classes"]


def test_full_workflow(data):
    noise = s.clean_noise(str(data["base"]))
    assert any(k.startswith("7 ") for k in noise["classes"])

    ground = s.classify_ground(noise["output"])
    g = ground["classes"].get("2 Suelo", 0)
    assert g > 100_000, ground["classes"]

    dtm = s.create_surface(ground["output"], kind="dtm", resolution=1.0)
    st = dtm["summary"]
    assert 1490 < st["z_min"] < st["z_max"] < 1540, st

    raw = s.make_contours(dtm["output"], interval=2.0, smooth_sigma_px=0, min_closed_length=0)
    cont = s.make_contours(dtm["output"], interval=2.0)
    assert cont["contours"] > 5 and cont["index_contours"] > 0
    # La generalización elimina los bucles de rugosidad del MDT
    assert cont["contours"] < raw["contours"] / 2, (raw["contours"], cont["contours"])
    dxf = s.make_contours(dtm["output"], interval=2.0, output_format="dxf")
    assert Path(dxf["file"]).exists()

    prof = s.extract_profile(dtm["output"], [[X0 + 5, Y0 + 5], [X0 + 195, Y0 + 195]], step=2.0)
    meta = json.loads(prof[1])
    assert meta["samples"] > 100 and meta["no_data_samples"] < 5

    above = s.classify_above_ground(ground["output"])
    assert any(k.startswith("5 ") for k in above["classes"]), above["classes"]
    assert len(above["buildings"]) == 1, above["buildings"]   # solo el techo, no las copas
    b = above["buildings"][0]
    assert abs(b["center"][0] - (X0 + 160)) < 3 and abs(b["center"][1] - (Y0 + 47.5)) < 3
    assert 5 < b["height_m"] < 7

    dsm = s.create_surface(ground["output"], kind="dsm", resolution=1.0, method="max")
    assert dsm["summary"]["z_max"] > st["z_max"]

    img = s.view(above["output"], color_by="classification")
    assert Path(img[1].split(" en ")[-1]).exists()


def test_volumes_and_difference(data):
    def dtm_of(p):
        g = s.classify_ground(str(p), method="csf", threshold=0.3)
        return s.create_surface(g["output"], kind="dtm", resolution=1.0)["output"]

    old, new = dtm_of(data["base"]), dtm_of(data["after"])
    poly = (f"POLYGON(({X0+25} {Y0+125},{X0+75} {Y0+125},{X0+75} {Y0+175},"
            f"{X0+25} {Y0+175},{X0+25} {Y0+125}))")
    vol = s.compute_volume(new, base_surface=old, polygon_wkt=poly)
    # Cono de radio 20 y altura 6: V = π r² h / 3 ≈ 2513 m³
    assert 1800 < vol["cut_m3"] - vol["fill_m3"] < 3200, vol

    diff = json.loads(s.compare_surfaces(new, old, threshold=0.2)[1])
    assert diff["max_rise"] > 4


def test_buffer_refine_counts_main_tile_only(data, tmp_path):
    """H2a: con teselas vecinas, los conteos del refinado describen la tesela entregada."""
    from topo_mcp import lasio
    from topo_mcp import pdal_engine as eng
    arr = eng.read_cloud(Path(data["base"]))
    west, east = tmp_path / "oeste.laz", tmp_path / "este.laz"
    lasio.write_like(arr[arr["X"] < X0 + 100], west, Path(data["base"]))
    lasio.write_like(arr[arr["X"] >= X0 + 100], east, Path(data["base"]))
    r = s.classify_ground(str(west), neighbors=[str(east)], buffer_m=50)
    assert r["buffer"]["buffer_points_used"] > 0
    ref = r["refine"]
    assert ref["ground_after"] == r["classes"]["2 Suelo"], (ref, r["classes"])
    assert ref["ground_after"] < ref["including_buffer"]["ground_after"]
    assert ref["ground_before"] - ref["ground_after"] == ref["removed_above_envelope"] + ref["removed_as_pits"]


def test_guards(data):
    with pytest.raises(ToolError):
        s.thin(str(data["base"]), cell=0)
    with pytest.raises(ToolError):
        s.run_pipeline([{"type": "readers.las", "filename": str(data["base"])},
                        {"type": "filters.python", "script": "x.py"}])
    with pytest.raises(ToolError):
        s.inspect_cloud("no_existe.laz")
    with pytest.raises(ToolError):
        s.classify_ground(str(data["base"]), slope=-1)
    # Un CRS geográfico debe bloquear operaciones métricas
    geo = s.reproject(str(data["base"]), target_crs="EPSG:4326")
    with pytest.raises(ToolError):
        s.classify_ground(geo["output"])


def test_run_pipeline_guards(data):
    base = str(data["base"])
    for st in ({"type": "filters.shell", "command": "echo x"}, {"type": "readers.numpy", "filename": base},
               {"type": "filters.overlay", "datasource": "PG:dbname=x", "column": "c", "dimension": "Classification"}):
        stages = [st] if st["type"].startswith("readers.") else [{"type": "readers.las", "filename": base}, st]
        with pytest.raises(ToolError):
            s.run_pipeline(stages)
    with pytest.raises(ToolError, match="filename"):          # lector sin archivo: ToolError, no KeyError
        s.run_pipeline([{"type": "readers.faux", "count": 10, "mode": "constant"}])
    # Escritor con ruta relativa: va a topo_out de la primera entrada, no al directorio actual
    res = s.run_pipeline([{"type": "readers.las", "filename": base}, {"type": "filters.head", "count": 100},
                          {"type": "writers.las", "filename": "muestra_rel.las"}])
    out = Path(res["outputs"][0])
    assert out.exists() and out.parent == output_dir(data["base"]) and res["points_processed"] == 100
    with pytest.raises(ToolError):                            # no se escapa de topo_out
        s.run_pipeline([{"type": "readers.las", "filename": base}, {"type": "writers.las", "filename": "../fuera.las"}])


def test_process_terrain_in_memory_equals_steps(tmp_path):
    """F3b: process_terrain en memoria da la misma nube y el mismo MDT que el flujo paso a paso,
    y no deja arrays registrados al terminar."""
    import laspy
    import numpy as np
    import rasterio
    from topo_mcp import pdal_engine as eng
    src = make(tmp_path / "f3b.laz", seed=3)
    r = json.loads(s.process_terrain(str(src), resolution=1.0, contour_interval=2.0)[1])
    assert r["noise"]["in_memory"] and eng.memory_array(src) is None
    assert eng.memory_array(r["products"]["cloud_classified"]) is None
    noise = s.clean_noise(str(src))
    ground = s.classify_ground(noise["output"], profile=r["terrain"]["profile"])
    dtm = s.create_surface(ground["output"], kind="dtm", resolution=1.0)
    a, b = laspy.read(r["products"]["cloud_classified"]), laspy.read(ground["output"])
    for d in ("X", "Y", "Z", "classification"):
        assert np.array_equal(np.asarray(getattr(a, d)), np.asarray(getattr(b, d))), d
    with rasterio.open(r["products"]["dtm"]) as x, rasterio.open(dtm["output"]) as y:
        assert x.transform == y.transform and x.crs == y.crs and x.crs is not None
        assert np.array_equal(x.read(1), y.read(1))
    assert r["ground_classes"] == ground["classes"]
