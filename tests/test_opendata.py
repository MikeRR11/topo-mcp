"""bench/opendata.py con un fragmento sintético local (COPC), sin descargar nada."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from topo_mcp import env  # noqa: E402

env.configure()
import pdal  # noqa: E402

import opendata as od  # noqa: E402
from make_sample import X0, Y0, make  # noqa: E402
from topo_mcp import lasio  # noqa: E402


def _project(tmp_path: Path) -> str:
    src = make(tmp_path / "src.laz", seed=12)
    copc = tmp_path / "nube.copc.laz"
    pdal.Pipeline(json.dumps([{"type": "readers.las", "filename": str(src)},
                              {"type": "writers.copc", "filename": str(copc), "a_srs": "EPSG:9377+11513"}])).execute()
    a = lasio.read(src); g = a[a["Classification"] == 2] if (a["Classification"] == 2).any() else a
    root = tmp_path / "datos"; (root / "T" / "puntos").mkdir(parents=True)
    rows = ["srcChkptId|X|Y|Z|Lndcover|DEMz|LAZz"]
    rng = np.random.default_rng(0)
    for i, k in enumerate(np.linspace(0, len(g) - 1, 36).astype(int)):
        x, y, z = float(g["X"][k]), float(g["Y"][k]), float(g["Z"][k])
        rows.append(f"P{i}|{x}|{y}|{z}|{'NVA' if i % 3 else 'VVA'}|{z + rng.normal(0, 0.03)}|{z + rng.normal(0, 0.02)}")
    (root / "T" / "puntos" / "va.psv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    od.DATA_ROOT = root
    od.PROJECTS["T"] = {"name": "sintético", "points": ["va.psv"], "points_crs": "EPSG:9377+11513", "z_factor_refs": 1.0,
                        "target_crs": "EPSG:9377+11513", "source_in_srs": "EPSG:9377+11513",
                        "sources": [{"type": "copc", "url": str(copc)}], "resolution": 1.0, "class_cm": 10.0,
                        "rmsev2_cm": "desconocido", "criterios": "AB"}
    return "T"


def test_windows_merge_and_ept_bounds_scaled():
    pts = [{"id": "a", "x": 0.0, "y": 0.0}, {"id": "b", "x": 100.0, "y": 0.0}, {"id": "c", "x": 1000.0, "y": 0.0}]
    w = od.windows(pts)
    assert len(w) == 2 and sorted(w[0]["ids"] + w[1]["ids"]) == ["a", "b", "c"]
    b = od.source_bounds([500000 - 125, 4500000 - 125, 500000 + 125, 4500000 + 125], "EPSG:32613", {"type": "ept"})
    xs = [float(v) for v in b.replace("(", "").replace(")", "").replace("[", "").replace("]", "").split(",")]
    assert xs[1] - xs[0] > 250 * 1.25          # ~40,6° N: 1/cos(lat) ≈ 1,32


def test_control_files_never_checkpoints(tmp_path):
    f = tmp_path / "GCPs_From20220113_P1.txt"; f.write_text("x")
    with pytest.raises(Exception):
        od.read_points(f)


def test_fetch_guard_and_run_on_synthetic_copc(tmp_path):
    key = _project(tmp_path)
    with pytest.raises(SystemExit, match="PARADA"):
        od.fetch(key, max_gb=1e-9)            # la extrapolación supera el límite: para y pregunta
    for f in (od.project_dir(key) / "nube").glob("*"):
        f.unlink()
    log = od.fetch(key)
    assert log["fetched"] and all(w["points"] > 0 for w in log["fetched"] if "points" in w)
    res = od.run(key)
    assert res["NVA"]["usados"]["n"] == 24 and res["VVA"]["usados"]["n"] == 12
    assert res["NVA"]["veredicto"] == "no certificable (RMSEV2 desconocido)" and res["frase_informe"] is None
    assert res["referencias_caja_negra"]["DEMz"]["NVA"]["n"] == 24
    c = res["criterios_protocolo"]
    assert "2_NVA_frente_DEM_oficial" in c and "5_IGAC_471_informativo" in c
    assert all(v.get("heights") for v in res["ventanas"])
    # Exclusión declarada (E, H41): si los ids de la ventana no son los declarados, la corrida PARA
    od.PROJECTS[key]["ventanas_excluidas"] = {log["fetched"][0]["file"]: ["otro"]}
    with pytest.raises(SystemExit, match="PARADA"):
        od.run(key)


def test_one_source_per_window_rule(tmp_path):
    """D (regla declarada el 2026-10-23): de las entradas de un grupo de ids (una por EPT) se usa SOLO la de más
    puntos y se registra; los grupos sin puntos se saltan; con fetch_by_key, estado por subproyecto."""
    src = make(tmp_path / "t.laz", seed=3)
    a = lasio.read(src)
    root = tmp_path / "datos"; d = root / "W"; d.mkdir(parents=True)
    log = [{"k": 0, "ids": ["p1"]}, {"k": 1, "ids": ["p1"]}, {"k": 2, "ids": ["p2"]}, {"k": 3, "ids": ["p3"]}, {"k": 4, "ids": ["p3"]}]
    sizes = {0: 100, 1: 5000, 2: 0, 3: 0, 4: 0}
    for k, n in sizes.items():
        lasio.write_like(a[:n], d / f"win_{k:03d}.laz", src)
    (d / "fetch_log.jsonl").write_text("\n".join(json.dumps(w) for w in log), encoding="utf-8")
    od.DATA_ROOT = root
    od.PROJECTS["TW"] = {"dir": "W", "one_source_per_window": True, "fetch_by_key": True, "points": []}
    try:
        used, rule = od._dt_windows("TW")
        assert [w["k"] for w in used] == [1]                                   # p1: el de 5000; p2 y p3: vacíos
        assert {tuple(r["ids"]): r["k_usado"] for r in rule} == {("p1",): 1, ("p2",): None, ("p3",): None}
        assert od._state("TW", "fetch.json").name == "fetch_TW.json"
        assert [w["k"] for w in od._dt_windows("TW", {"p2", "p3"})[0]] == []
    finally:
        od.PROJECTS.pop("TW", None)


def test_read_points_dbf_same_as_psv(tmp_path):
    """E: el VA de USGS en dBase se lee igual que el va.psv (mismos campos)."""
    from osgeo import ogr
    ogr.UseExceptions()
    rows = [("NVA1", 488972.43, 4703024.53, 303.71, "NVA", 303.91, 303.9336), ("VVA2", 373997.82, 4771955.85, 363.28, "VVA", 363.32, None)]
    psv = tmp_path / "va.psv"
    psv.write_text("srcChkptId|X|Y|Z|Lndcover|DEMz|LAZz\n" + "".join(
        "|".join("" if v is None else str(v) for v in r) + "\n" for r in rows), encoding="utf-8")
    ds = ogr.GetDriverByName("ESRI Shapefile").CreateDataSource(str(tmp_path))
    lyr = ds.CreateLayer("va", geom_type=ogr.wkbNone)
    for name, t in (("srcChkptId", ogr.OFTString), ("X", ogr.OFTReal), ("Y", ogr.OFTReal), ("Z", ogr.OFTReal),
                    ("Lndcover", ogr.OFTString), ("DEMz", ogr.OFTReal), ("LAZz", ogr.OFTReal)):
        fd = ogr.FieldDefn(name, t)
        if t == ogr.OFTReal:
            fd.SetWidth(24); fd.SetPrecision(15)
        lyr.CreateField(fd)
    for r in rows:
        f = ogr.Feature(lyr.GetLayerDefn())
        for i, v in enumerate(r):
            if v is not None:
                f.SetField(i, v)
        lyr.CreateFeature(f)
    ds = None
    assert od.read_points(tmp_path / "va.dbf") == od.read_points(psv)


def test_references_use_the_same_points_as_the_dtm():
    """H (DT, 2026-10-28): un punto sin cota del MDT (hueco enmascarado) no entra en el RMSE del DEM con el que se
    compara ni en la alarma de la VVA; con todos los puntos se informa aparte."""
    def p(i, err, dem):
        return {"id": f"V{i}", "cover": "VVA", "z": 100.0, "error_m": err, "DEMz_m": 100.0 + dem, "LAZz_m": None,
                "excluido": None, "fuera_de_norma": False}
    pts = [p(0, 0.10, 0.10), p(1, -0.10, -0.10), p(2, float("nan"), 0.50)]
    same = od._ref_stats(pts, "DEMz_m", "desconocido")["VVA"]
    allp = od._ref_stats(pts, "DEMz_m", "desconocido", same_points=False)["VVA"]
    assert same["n"] == 2 and same["RMSEV1_cm"] == 10.0
    assert allp["n"] == 3 and allp["RMSEV1_cm"] == 30.0                              # √((10² + 10² + 50²)/3)
    res = {"NVA": {}, "VVA": {"usados": {"n": 2, "RMSEV1_cm": 14.0, "p95_abs_cm": 14.0}},
           "referencias_caja_negra": {"DEMz": {"VVA": same}}}
    assert od.criteria(res, {"criterios": "AB"})["3_VVA"]["alarma_1_5x"] is False    # 14 < 1,5 × 10 (con 3 puntos: no)
    assert od._ref_stats(pts, "LAZz_m", "desconocido") == {}                           # sin la referencia: nada


def test_bench_scripts_compile_without_warnings():
    """Ningún SyntaxWarning (p. ej. barras invertidas en cadenas) en los scripts del banco y del paquete."""
    import warnings
    root = Path(__file__).resolve().parents[1]
    for f in [p for d in ("bench", "topo_mcp", "tests", "scripts") for p in (root / d).glob("*.py")]:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            compile(f.read_text(encoding="utf-8"), str(f), "exec")
