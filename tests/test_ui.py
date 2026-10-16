"""Pruebas de la API del panel (topo_mcp.ui) con Starlette TestClient sobre un almacén temporal."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TOKEN = "token-de-prueba"
BASE = "http://127.0.0.1:8765"
H = {"X-Topo-Token": TOKEN}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("TOPO_MCP_STATE_DB", str(tmp_path / "estado" / "estado.db"))
    monkeypatch.setenv("TOPO_MCP_UI_AUTOOPEN", "0")
    monkeypatch.delenv("TOPO_MCP_WORKDIR", raising=False)
    return tmp_path


@pytest.fixture()
def client(env):
    from starlette.testclient import TestClient

    from topo_mcp.ui.app import create_app

    app = create_app(token=TOKEN, instance="inst-1", background=False)
    with TestClient(app, base_url=BASE) as c:
        yield c


def _project(root: Path) -> dict[str, Path]:
    """Proyecto sintético: MDT, confianza, huecos (GPKG) y un jobs.jsonl como el de log_job."""
    import rasterio
    from osgeo import ogr, osr
    from rasterio.transform import from_origin

    ogr.DontUseExceptions()  # mismo modo que render.py y el panel
    osr.DontUseExceptions()
    out = root / "obra" / "topo_out"
    out.mkdir(parents=True)
    src = root / "obra" / "nube.laz"
    src.write_bytes(b"LASF")
    tr = from_origin(4880000, 2070040, 1.0, 1.0)
    yy, xx = np.mgrid[0:40, 0:50]
    z = (1500 + 0.2 * xx + 0.1 * yy).astype("float32")
    z[5:8, 5:9] = -9999
    prof = {"driver": "GTiff", "height": 40, "width": 50, "count": 1, "dtype": "float32", "crs": "EPSG:9377",
            "transform": tr, "nodata": -9999}
    dtm = out / "nube_suelo_smrf_dtm_1m.tif"
    with rasterio.open(dtm, "w", **prof) as ds:
        ds.write(z, 1)
    conf = out / "nube_suelo_smrf_dtm_1m_confianza.tif"
    with rasterio.open(conf, "w", **prof) as ds:
        ds.write(np.abs(z - 1505).astype("float32") / 5, 1)
    gaps = out / "nube_suelo_smrf_dtm_1m_huecos.gpkg"
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(9377)
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(str(gaps))
    lyr = ds.CreateLayer("huecos", srs, ogr.wkbPolygon)
    for name, typ in (("gap_id", ogr.OFTInteger), ("area_m2", ogr.OFTReal), ("causa", ogr.OFTString),
                      ("dist_max_m", ogr.OFTReal), ("accion", ogr.OFTString)):
        lyr.CreateField(ogr.FieldDefn(name, typ))
    f = ogr.Feature(lyr.GetLayerDefn())
    f.SetGeometry(ogr.CreateGeometryFromWkt(
        "POLYGON((4880005 2070032,4880009 2070032,4880009 2070035,4880005 2070035,4880005 2070032))"))
    for k, v in {"gap_id": 1, "area_m2": 12.0, "causa": "sin_datos", "dist_max_m": 2.5, "accion": "enmascarado"}.items():
        f.SetField(k, v)
    lyr.CreateFeature(f)
    ds = None
    lines = [
        {"timestamp": "2026-10-16T12:34:50", "tool": "classify_ground", "params": {"path": str(src), "method": "smrf"},
         "inputs": [str(src)], "outputs": [str(out / "nube_suelo_smrf.laz")],
         "pipeline": [{"type": "readers.las", "filename": str(src)}, {"type": "filters.smrf"}],
         "result": {"points_processed": 175065, "classes": {"2 Suelo": 90000, "1 No clasificado": 85065}},
         "seconds": 0.4},
        {"timestamp": "2026-10-16T12:34:55", "tool": "create_surface", "params": {"path": str(src), "kind": "dtm"},
         "inputs": [str(out / "nube_suelo_smrf.laz")], "outputs": [str(dtm)], "pipeline": None,
         "result": {"output": str(dtm), "points_processed": 90000, "summary": {"z_min": 1500.0, "z_max": 1514.0}},
         "seconds": 4.1},
    ]
    (out / "jobs.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    return {"dir": out, "src": src, "dtm": dtm, "conf": conf, "gaps": gaps}


# --------------------------------------------------------------------------- seguridad

def test_requires_token(client):
    assert client.get("/api/health").status_code == 401
    assert client.get("/api/health", headers={"X-Topo-Token": "otro"}).status_code == 401
    r = client.get("/api/health", headers=H)
    assert r.status_code == 200 and r.json()["instance"] == "inst-1"


def test_host_and_origin_checks(client):
    assert client.get("/api/health", headers={**H, "Host": "evil.example"}).status_code == 403
    assert client.get("/api/health", headers={**H, "Origin": "http://evil.example"}).status_code == 403
    assert client.get("/api/health", headers={**H, "Origin": "http://127.0.0.1:9999"}).status_code == 403
    assert client.get("/api/health", headers={**H, "Origin": BASE}).status_code == 200
    r = client.post("/api/import", headers=H, content="path=x")
    assert r.status_code == 415  # los POST solo aceptan JSON


def test_index_token_becomes_cookie(client):
    assert client.get("/", follow_redirects=False).status_code == 401
    assert client.get("/?token=malo", follow_redirects=False).status_code == 401
    r = client.get(f"/?token={TOKEN}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "samesite=strict" in cookie.lower()
    page = client.get("/")  # el cliente guardó la cookie
    assert page.status_code == 200 and "topo-mcp" in page.text and "{{VERSION}}" not in page.text
    assert client.get("/api/projects").status_code == 200  # la cookie basta para la API
    assert client.get("/static/app.js").status_code == 200


# --------------------------------------------------------------------------- importación e historial

def test_import_history_and_detail(client, env):
    p = _project(env)
    r = client.post("/api/import", headers=H, json={"path": str(p["dir"].parent)})
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 2
    again = client.post("/api/import", headers=H, json={"path": str(p["dir"]), "full": True}).json()
    assert again["imported"] == 0 and again["skipped"] == 2  # idempotente

    projects = client.get("/api/projects", headers=H).json()["projects"]
    assert projects[0]["name"] == "obra" and projects[0]["jobs"] == 2

    jobs = client.get("/api/jobs", headers=H, params={"project": projects[0]["dir"]}).json()["jobs"]
    assert [j["tool"] for j in jobs] == ["create_surface", "classify_ground"]
    assert all(j["source"] == "import" and j["status"] == "done" for j in jobs)

    surf = client.get(f"/api/jobs/{jobs[0]['id']}", headers=H).json()
    names = sorted(x["name"] for x in surf["products"])
    # los hermanos *_confianza.tif y *_huecos.gpkg del MDT también quedan indexados
    assert names == sorted([p["dtm"].name, p["conf"].name, p["gaps"].name])
    ground = client.get(f"/api/jobs/{jobs[1]['id']}", headers=H).json()
    labels = {h["label"]: h["value"] for h in ground["highlights"]}
    assert labels["Puntos procesados"] == 175065
    assert labels["Suelo (clase 2)"] == pytest.approx(51.41, abs=0.01)
    assert ground["pipeline"][1]["type"] == "filters.smrf"
    assert client.get("/api/jobs/no-existe", headers=H).status_code == 404


def test_import_merges_with_live_job(client, env):
    from topo_mcp import progress as pr
    from topo_mcp.ui import importer

    p = _project(env)
    (p["dir"] / "jobs.jsonl").unlink()
    with pr.job("make_contours", {"interval": 1.0}, [p["dtm"]]) as j:
        j.step("Trazando curvas", 0.3)
        line = {"timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"), "tool": "make_contours",
                "params": {"interval": 1.0}, "inputs": [str(p["dtm"])], "outputs": [],
                "pipeline": None, "result": {"contours": 12, "index_contours": 3}, "seconds": 0.1}
        (p["dir"] / "jobs.jsonl").write_text(json.dumps(line) + "\n", encoding="utf-8")
    stats = importer.import_jsonl(pr.get_store(), p["dir"])
    assert stats["matched"] == 1 and stats["imported"] == 0
    jobs = client.get("/api/jobs", headers=H).json()["jobs"]
    assert len(jobs) == 1 and jobs[0]["source"] == "live"
    detail = client.get(f"/api/jobs/{jobs[0]['id']}", headers=H).json()
    assert detail["result"]["contours"] == 12  # completado con lo que escribió log_job


def test_incremental_import_skips_partial_line(env):
    from topo_mcp import progress as pr
    from topo_mcp.ui import importer

    p = _project(env)
    jsonl = p["dir"] / "jobs.jsonl"
    store = pr.get_store()
    assert importer.import_jsonl(store, jsonl)["imported"] == 2
    with open(jsonl, "a", encoding="utf-8") as f:
        f.write('{"timestamp": "2026-10-16T13:00:00", "tool": "view"')  # línea a medio escribir
    assert importer.import_jsonl(store, jsonl)["imported"] == 0
    with open(jsonl, "a", encoding="utf-8") as f:
        f.write(', "inputs": [], "outputs": []}\n')
    assert importer.scan_known(store)[0]["imported"] == 1


# --------------------------------------------------------------------------- trabajos en vivo y eventos

def test_active_jobs_with_steps_and_children(client, env):
    from topo_mcp import progress as pr

    src = env / "lev" / "lev.laz"
    with pr.job("process_terrain", {}, [src]) as parent:
        parent.step("Ruido", 0.0, until=0.2)
        with pr.job("clean_noise", {}, [src]) as c:
            c.step("Ejecutando pipeline PDAL", 0.1, expected_s=20, until=0.9)
            active = client.get("/api/jobs/active", headers=H).json()["jobs"]
            assert len(active) == 1
            card = active[0]
            assert card["tool"] == "process_terrain" and card["status"] == "running"
            assert card["steps"][0]["label"] == "Ruido" and card["steps"][0]["status"] == "running"
            kid = card["children"][0]
            assert kid["tool"] == "clean_noise" and kid["eta_s"] == 20 and kid["step_until"] == 0.9
            assert client.get("/api/health", headers=H).json()["active_jobs"] == 2
        parent.step("Suelo", 0.2)
        with pytest.raises(RuntimeError):
            with pr.job("classify_ground", {}, [src]):
                raise RuntimeError("PDAL: filters.smrf falló")
    card = client.get("/api/jobs/active", headers=H).json()["jobs"][0]
    assert card["status"] == "done"
    assert [s["status"] for s in card["steps"]] == ["done", "done"]
    assert [k["status"] for k in card["children"]] == ["done", "error"]
    err = client.get("/api/jobs", headers=H, params={"parent": "all", "status": "error"}).json()["jobs"]
    assert err[0]["error"] == "PDAL: filters.smrf falló"


def test_sse_stream_and_resume(client):
    from topo_mcp import progress as pr

    with pr.job("thin", {}, []) as j:
        j.step("Vóxeles", 0.5)
    body = client.get("/api/stream", headers=H, params={"after": 0, "once": 1}).text
    ids = [int(line[3:].strip()) for line in body.splitlines() if line.startswith("id:")]
    datas = [json.loads(line[5:]) for line in body.splitlines() if line.startswith("data:")]
    assert ids == [1, 2, 3]
    assert [d["kind"] for d in datas[1:]] == ["job.created", "job.step", "job.done"]
    assert datas[2]["tool"] == "thin"
    resumed = client.get("/api/stream", headers={**H, "Last-Event-ID": "2"}, params={"once": 1}).text
    assert [int(line[3:]) for line in resumed.splitlines() if line.startswith("id:")] == [3]
    poll = client.get("/api/events", headers=H, params={"after": 1}).json()
    assert [e["seq"] for e in poll["events"]] == [2, 3] and poll["seq"] == 3


def test_sweep_marks_dead_process_jobs(env):
    import subprocess

    from topo_mcp import progress as pr
    from topo_mcp.ui.app import sweep_interrupted

    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    with pr.get_store().write() as con:
        con.execute("INSERT INTO jobs(id, pid, tool, status, started, updated, source) "
                    "VALUES ('j1', ?, 'thin', 'running', ?, ?, 'live')", (dead.pid, time.time(), time.time()))
    assert sweep_interrupted(pr.get_store()) == 1
    with pr.get_store().read() as con:
        row = con.execute("SELECT status, error FROM jobs WHERE id = 'j1'").fetchone()
    assert row["status"] == "interrupted" and "proceso" in row["error"]


# --------------------------------------------------------------------------- productos

def _imported(client, env):
    p = _project(env)
    client.post("/api/import", headers=H, json={"path": str(p["dir"])})
    prods = {x["kind"]: x for x in client.get("/api/products", headers=H).json()["products"]}
    return p, prods


def test_products_meta_overlay_value_geojson(client, env):
    p, prods = _imported(client, env)
    assert {"dtm", "confidence", "gaps", "cloud"} <= set(prods)
    assert prods["cloud"]["exists"] is False  # el .laz del jsonl no está en disco
    dtm = prods["dtm"]
    meta = client.get(f"/api/products/{dtm['id']}/meta", headers=H).json()["meta"]
    assert meta["crs"]["code"] == "EPSG:9377" and "+proj=tmerc" in meta["crs"]["proj4"]
    assert meta["extent"] == pytest.approx([4880000, 2070000, 4880050, 2070040])

    info = client.get(f"/api/products/{dtm['id']}/overlay.json", headers=H).json()
    assert info["extent"] == pytest.approx(meta["extent"]) and len(info["stops"]) == 9
    png = client.get(f"/api/products/{dtm['id']}/overlay.png", headers=H)
    assert png.status_code == 200 and png.content[:4] == b"\x89PNG"
    assert client.get(f"/api/products/{dtm['id']}/overlay.png?style=raro", headers=H).status_code == 400

    v = client.get(f"/api/products/{dtm['id']}/value", headers=H, params={"x": 4880010.5, "y": 2070020.5}).json()
    assert v["value"] == pytest.approx(1500 + 0.2 * 10 + 0.1 * 19, abs=1e-3)
    hole = client.get(f"/api/products/{dtm['id']}/value", headers=H, params={"x": 4880006.5, "y": 2070033.5}).json()
    assert hole["value"] is None
    outside = client.get(f"/api/products/{dtm['id']}/value", headers=H, params={"x": 0, "y": 0}).json()
    assert outside["value"] is None

    gj = client.get(f"/api/products/{prods['gaps']['id']}/geojson", headers=H).json()
    assert gj["type"] == "FeatureCollection" and len(gj["features"]) == 1
    feat = gj["features"][0]
    assert feat["properties"]["causa"] == "sin_datos" and feat["geometry"]["type"] == "Polygon"
    assert feat["geometry"]["coordinates"][0][0] == pytest.approx([4880005, 2070032])  # CRS nativo


def test_thumbnails_and_previews(client, env):
    _, prods = _imported(client, env)
    for kind in ("dtm", "confidence", "gaps"):
        r = client.get(f"/api/products/{prods[kind]['id']}/thumb.png", headers=H)
        assert r.status_code == 200 and r.content[:4] == b"\x89PNG", (kind, r.text[:200])
    first = client.get(f"/api/products/{prods['dtm']['id']}/thumb.png", headers=H).content
    assert client.get(f"/api/products/{prods['dtm']['id']}/thumb.png", headers=H).content == first  # caché
    prev = client.get(f"/api/products/{prods['dtm']['id']}/preview.png", headers=H)
    assert prev.status_code == 200 and prev.content[:4] == b"\x89PNG"
    assert client.get(f"/api/products/{prods['cloud']['id']}/thumb.png", headers=H).status_code == 410


def test_file_download_by_id_with_range(client, env):
    p, prods = _imported(client, env)
    pid = prods["dtm"]["id"]
    full = client.get(f"/api/products/{pid}/file?download=1", headers=H)
    assert full.status_code == 200 and full.content == p["dtm"].read_bytes()
    assert "attachment" in full.headers["content-disposition"]
    part = client.get(f"/api/products/{pid}/file", headers={**H, "Range": "bytes=0-3"})
    assert part.status_code == 206 and part.content == p["dtm"].read_bytes()[:4]
    assert client.get("/api/products/99999/file", headers=H).status_code == 404
    assert client.get("/api/products/abc/file", headers=H).status_code == 404  # nunca por ruta


def test_actions_open(client, env, monkeypatch):
    from topo_mcp import viewers
    from topo_mcp.ui import app as ui_app
    from topo_mcp.workspace import ToolError

    _, prods = _imported(client, env)
    revealed: list[Path] = []
    monkeypatch.setattr(ui_app, "reveal_in_folder", revealed.append)
    r = client.post("/api/actions/open", headers=H, json={"ids": [prods["dtm"]["id"]], "app": "folder"})
    assert r.status_code == 200 and revealed and revealed[0].name.endswith("_dtm_1m.tif")

    def no_qgis(app, files):
        raise ToolError("No encontré qgis.")

    monkeypatch.setattr(viewers, "open_files", no_qgis)
    r = client.post("/api/actions/open", headers=H, json={"ids": [prods["dtm"]["id"]], "app": "qgis"})
    assert r.status_code == 400 and "qgis" in r.json()["error"]
    opened = {}
    monkeypatch.setattr(viewers, "open_files", lambda app, files: opened.update(app=app, files=files) or "qgis.exe")
    r = client.post("/api/actions/open", headers=H, json={"ids": [prods["dtm"]["id"], prods["gaps"]["id"]], "app": "qgis"})
    assert r.status_code == 200 and len(opened["files"]) == 2
    assert client.post("/api/actions/open", headers=H, json={"ids": [], "app": "qgis"}).status_code == 400
    assert client.post("/api/actions/open", headers=H, json={"ids": [prods["dtm"]["id"]], "app": "notepad"}).status_code == 400


def test_gallery_lists_each_file_once(client, env):
    from topo_mcp import progress as pr

    p, _ = _imported(client, env)
    with pr.job("view", {}, [p["dtm"]]) as j:
        j.output(p["dtm"])  # el mismo archivo registrado por otro trabajo
    names = [x["name"] for x in client.get("/api/products", headers=H, params={"kind": "dtm"}).json()["products"]]
    assert names.count(p["dtm"].name) == 1
