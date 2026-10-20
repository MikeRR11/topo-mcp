"""check_accuracy: exactitud vertical contra puntos de chequeo (ASPRS 2.ª ed., 2023), con datos sintéticos."""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from topo_mcp import env  # noqa: E402

env.configure()
import rasterio  # noqa: E402
from rasterio.transform import from_origin  # noqa: E402

from topo_mcp import server as s  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402

X0, Y0 = 4880000.0, 2075000.0   # MAGNA-SIRGAS 2018 / Origen Nacional, cerca de Bogotá
CRS3D = "EPSG:9377+11513"


def _dtm(path: Path, ramp: bool = False) -> Path:
    z = np.full((300, 300), 2600.0, np.float32)
    if ramp:   # franja con pendiente del 20 % en x entre 200 y 300 m
        xs = np.arange(300) + 0.5
        z[:, 200:] = 2600.0 + 0.2 * (xs[200:] - 200)
    with rasterio.open(path, "w", driver="GTiff", width=300, height=300, count=1, dtype="float32",
                       crs="EPSG:9377", transform=from_origin(X0, Y0 + 300, 1.0, 1.0), nodata=-9999) as ds:
        ds.write(z, 1)
    return path


def _csv(path: Path, rows: list[dict]) -> Path:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader(); w.writerows(rows)
    return path


def _points(n, sigma, seed=1, cover="NVA", xr=(20, 180)):
    rng = np.random.default_rng(seed)
    x = X0 + rng.uniform(*xr, n); y = Y0 + rng.uniform(20, 280, n)
    return [{"id": f"P{i}", "este": round(xi, 3), "norte": round(yi, 3), "cota": round(2600.0 - ei, 4), "cobertura": cover}
            for i, (xi, yi, ei) in enumerate(zip(x, y, rng.normal(0, sigma, n)))]


def test_recovers_known_rmse_and_combines_rmsev2(tmp_path):
    d = _dtm(tmp_path / "mdt.tif")
    c = _csv(tmp_path / "p.csv", _points(2000, 0.05))
    r = s.check_accuracy(str(d), str(c), CRS3D, accuracy_class_cm=10, rmsev2_cm=2, dtm_crs=CRS3D)
    u = r["NVA"]["usados"]
    assert abs(u["RMSEV1_cm"] - 5.0) / 5.0 < 0.05
    assert abs(u["RMSEV_cm"] - np.hypot(u["RMSEV1_cm"], 2.0)) < 0.02          # §7.11.4
    assert r["NVA"]["veredicto"] == "APROBADO" and r["frase_informe"].startswith("This data set was tested to meet")
    for f in r["archivos"].values():
        assert Path(f).exists()


def test_blunder_listed_not_removed_and_exclusion_needs_reason(tmp_path):
    d = _dtm(tmp_path / "mdt.tif")
    rows = _points(40, 0.03)
    rows[5]["cota"] = 2600.0 - 1.0                 # error de +1 m > 3 × 10 cm
    c = _csv(tmp_path / "p.csv", rows)
    r = s.check_accuracy(str(d), str(c), CRS3D, 10, 2, dtm_crs=CRS3D)
    assert [b["id"] for b in r["NVA"]["groseros"]] == ["P5"]
    assert r["NVA"]["usados"]["n"] == 40                        # no se elimina
    assert r["NVA"]["veredicto"].startswith("PENDIENTE") and r["frase_informe"] is None
    with pytest.raises(ToolError):
        s.check_accuracy(str(d), str(c), CRS3D, 10, 2, dtm_crs=CRS3D, exclude_ids={"P5": " "})
    r2 = s.check_accuracy(str(d), str(c), CRS3D, 10, 2, dtm_crs=CRS3D, exclude_ids={"P5": "jalón mal nivelado (croquis)"})
    assert r2["NVA"]["usados"]["n"] == 39 and r2["NVA"]["excluidos"][0]["motivo"].startswith("jalón")
    assert r2["NVA"]["veredicto"] == "APROBADO"


def test_points_in_other_crs_are_transformed(tmp_path):
    from pyproj import Transformer
    d = _dtm(tmp_path / "mdt.tif")
    rows = _points(300, 0.05, seed=3)
    t = Transformer.from_crs("EPSG:9377", "EPSG:4686", always_xy=True)   # MAGNA-SIRGAS geográficas
    for r_ in rows:
        lon, lat = t.transform(r_["este"], r_["norte"])
        r_["este"], r_["norte"] = lon, lat
    c = _csv(tmp_path / "geo.csv", rows)
    r = s.check_accuracy(str(d), str(c), "EPSG:4686+11513", 10, 2, dtm_crs=CRS3D)
    assert r["transformacion"]["transformed"] and "proj" in r["transformacion"]["pipeline"]
    assert abs(r["NVA"]["usados"]["RMSEV1_cm"] - 5.0) < 0.6


def test_missing_vertical_or_rmsev2_is_an_error(tmp_path):
    d = _dtm(tmp_path / "mdt.tif")
    c = _csv(tmp_path / "p.csv", _points(30, 0.05))
    with pytest.raises(ToolError, match="no declara el tipo de altura"):
        s.check_accuracy(str(d), str(c), "EPSG:9377", 10, 2, dtm_crs=CRS3D)
    with pytest.raises(ToolError, match="no declara el tipo de altura"):
        s.check_accuracy(str(d), str(c), CRS3D, 10, 2)            # el MDT es 2D y no se declara dtm_crs
    with pytest.raises(ToolError, match="rmsev2_cm"):
        s.check_accuracy(str(d), str(c), CRS3D, 10, None, dtm_crs=CRS3D)


def test_steep_points_only_warn_unless_surveyor_marks_them(tmp_path):
    """§7.12 la decide el topógrafo: un punto en pendiente > 10 % según NUESTRO MDT entra en la estadística
    principal con un aviso; sale solo si el CSV lo marca fuera_de_norma."""
    d = _dtm(tmp_path / "mdt.tif", ramp=True)
    rows = _points(12, 0.02, seed=5) + _points(3, 0.02, seed=6, xr=(230, 280))
    for i, r_ in enumerate(rows):
        r_["fuera_de_norma"] = ""
    for i, r_ in enumerate(rows[12:]):
        r_["id"] = f"S{i}"
        r_["cota"] = 2600.0 + 0.2 * (r_["este"] - X0 - 200) - 0.30   # sobre la rampa, con 30 cm de error del MDT
    c = _csv(tmp_path / "p.csv", rows)
    r = s.check_accuracy(str(d), str(c), CRS3D, 10, 2, dtm_crs=CRS3D)
    assert sorted(p["id"] for p in r["NVA"]["aviso_pendiente_mdt"]) == ["S0", "S1", "S2"]
    assert all(abs(p["pendiente_pct"] - 20) < 1 for p in r["NVA"]["aviso_pendiente_mdt"])   # plano en 5 m
    assert r["NVA"]["usados"]["n"] == 15                          # entran en la principal
    assert r["NVA"]["secundaria_informativa"]["n"] == 12 and "NO decide" in r["NVA"]["secundaria_informativa"]["rotulo"]
    assert any("§7.12" in a for a in r["avisos"]) and any("ERROR DEL MDT" in a for a in r["avisos"])
    assert "ONLY 15 checkpoints" in (r["frase_informe"] or "") or r["NVA"]["veredicto"] != "APROBADO"
    # El topógrafo marca los tres: salen de la principal y quedan en el informe
    for r_ in rows[12:]:
        r_["fuera_de_norma"] = "si"
    c2 = _csv(tmp_path / "p2.csv", rows)
    r2 = s.check_accuracy(str(d), str(c2), CRS3D, 10, 2, dtm_crs=CRS3D)
    assert r2["NVA"]["usados"]["n"] == 12 and sorted(r2["NVA"]["fuera_de_norma_topografo"]) == ["S0", "S1", "S2"]
    assert "ONLY 12 checkpoints" in r2["frase_informe"] and any("§7.13" in a for a in r2["avisos"])
    pts = list(csv.DictReader(open(r2["archivos"]["csv"], encoding="utf-8")))
    assert sum(p["fuera_de_norma"] == "True" for p in pts) == 3
    info = json.loads(Path(r2["archivos"]["json"]).read_text(encoding="utf-8"))
    assert info["NVA"]["puntos_en_csv"] == 15


def test_cell_status_from_confidence_raster(tmp_path):
    """Con *_confianza.tif («auto», junto al MDT) cada punto sabe si su celda es medida o interpolada."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from make_sample import make
    from topo_mcp import lasio
    src = make(tmp_path / "t.laz", seed=11)
    g = s.classify_ground(s.clean_noise(str(src))["output"])
    dtm = s.create_surface(g["output"], kind="dtm", resolution=1.0)["output"]
    a = lasio.read(Path(g["output"])); a = a[a["Classification"] == 2]
    rows = [{"id": f"G{i}", "x": float(a["X"][k]), "y": float(a["Y"][k]), "z": float(a["Z"][k]), "cobertura": "NVA"}
            for i, k in enumerate(np.linspace(0, len(a) - 1, 40).astype(int))]
    c = _csv(tmp_path / "g.csv", rows)
    r = s.check_accuracy(dtm, str(c), CRS3D, 10, 2, dtm_crs=CRS3D)
    assert r["confianza"] and r["confianza"].endswith("_confianza.tif")
    cells = {p["cell"] for p in csv.DictReader(open(r["archivos"]["csv"], encoding="utf-8"))}
    assert "medida" in cells and "desconocido" not in cells


def test_rmsev2_unknown_must_be_explicit(tmp_path):
    """RMSEV2 «desconocido» declarado: solo RMSEV1, NVA no certificable, sin frase. Sin declarar: ToolError."""
    d = _dtm(tmp_path / "mdt.tif")
    c = _csv(tmp_path / "p.csv", _points(40, 0.03))
    with pytest.raises(ToolError, match="desconocido"):
        s.check_accuracy(str(d), str(c), CRS3D, 10, None, dtm_crs=CRS3D)
    with pytest.raises(ToolError):
        s.check_accuracy(str(d), str(c), CRS3D, 10, "no sé", dtm_crs=CRS3D)
    r = s.check_accuracy(str(d), str(c), CRS3D, 10, "desconocido", dtm_crs=CRS3D)
    u = r["NVA"]["usados"]
    assert u["RMSEV1_cm"] > 0 and u["RMSEV_cm"] is None
    assert r["NVA"]["veredicto"] == "no certificable (RMSEV2 desconocido)" and r["frase_informe"] is None
    assert r["RMSEV2_cm"] == "desconocido" and any("DESCONOCIDO" in a for a in r["avisos"])
    txt = Path(r["archivos"]["informe"]).read_text(encoding="utf-8")
    assert "no calculable" in txt and "no certificable" in txt
