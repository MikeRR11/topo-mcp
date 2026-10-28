"""Validación de EXACTITUD absoluta con datos abiertos (protocolo de la DT, validacion_datos_abiertos.md).

    python bench/opendata.py stage --project A --from <carpeta con los puntos>   # copia los puntos al destino
    python bench/opendata.py fetch --project A [--max-gb 3]                     # ventanas de 250 m (DESCARGA)
    python bench/opendata.py geodcheck --project A                              # ida y vuelta 3857 <-> NAD83(2011)
    python bench/opendata.py localize  --project A                              # ventanas de la DT -> CRS de destino
    python bench/opendata.py run   --project A                                  # reclasificar + MDT + exactitud

Proyectos (sección 1 del protocolo):
- A: USGS 3DEP CO_CameronPeakWildfire_2021_D21 (pies US) -> UTM 13N + NAVD88 (EPSG:6342+5703).
- B: USGS 3DEP WY_GrandTetonNP_D22 -> UTM 12N + NAVD88 (EPSG:6341+5703).
- C: DroneLab UiO Sander Farm, DJI L2 (COPC) -> ETRS89 UTM 32N + NN2000 (EPSG:25832+5941). Informativo (n < 30).

Reglas del protocolo que el código impone:
- fetch mide las 3 primeras ventanas y PARA si la extrapolación supera --max-gb (3 GB) por proyecto.
- Los archivos GCP / Control / SurveyControl NUNCA son puntos de chequeo; tampoco la base (DRTK2-BS).
- run reclasifica desde cero (todo a clase 1, como el arnés) y usa process_terrain con la configuración
  por defecto; check_accuracy con TODOS los puntos (estadística principal). Los puntos son de un solo uso:
  no hay parámetros que ajustar aquí.
- Referencias de caja negra en los mismos puntos (informativas): Z de la nube del proveedor (LAZz) y del
  DEM oficial (DEMz) cuando el archivo las trae.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

os.environ.setdefault("TOPO_MCP_UI_AUTOOPEN", "0")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from topo_mcp import accuracy, server as s  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402

FT_US = 1200.0 / 3937.0
# Carpeta de datos (fuera del repositorio): OBLIGATORIA por la variable de entorno TOPO_MCP_OPENDATA. Sin ruta por
# defecto: los datos de cada usuario están en su máquina, y una ruta fija no sirve fuera de ella.
DATA_ROOT = Path(os.environ["TOPO_MCP_OPENDATA"]) if os.environ.get("TOPO_MCP_OPENDATA") else None
WINDOW_M = 250.0
MAX_GB = 3.0
EXCLUDED_FILE_WORDS = ("gcp", "control", "surveycontrol")
EXCLUDED_POINT_NAMES = ("drtk2-bs",)

PROJECTS: dict[str, dict] = {
    "A": {"name": "CO_CameronPeakWildfire_2021_D21", "points": ["va.psv"], "points_crs": "EPSG:6430+6360",
          "z_factor_refs": FT_US, "target_crs": "EPSG:6342+5703", "source_in_srs": "EPSG:3857+5703",
          "sources": [{"type": "ept", "url": "https://s3-us-west-2.amazonaws.com/usgs-lidar-public/CO_CameronPkFire_1_2021/ept.json"}],
          "resolution": 0.5, "class_cm": 10.0, "rmsev2_cm": "desconocido", "criterios": "AB"},
    "B": {"name": "WY_GrandTetonNP_D22", "points": ["usgs_va.gpkg"], "points_crs": "EPSG:6341+5703",
          "z_factor_refs": 1.0, "target_crs": "EPSG:6341+5703", "source_in_srs": "EPSG:3857+5703",
          "sources": [{"type": "ept", "url": f"https://s3-us-west-2.amazonaws.com/usgs-lidar-public/WY_GrandTetonNP_{k}_D22/ept.json"}
                      for k in (1, 2, 3)],
          "resolution": 0.5, "class_cm": 10.0, "rmsev2_cm": "desconocido", "criterios": "AB"},
    "C": {"name": "Sander Farm DJI L2 2024-12-09", "points": ["Sander-2024-12-09.csv"], "points_crs": "EPSG:25832+5941",
          "z_factor_refs": 1.0, "target_crs": "EPSG:25832+5941", "source_in_srs": "EPSG:25832+5941",
          "sources": [{"type": "copc", "url": "https://ns11042k.web.sigma2.no/Sander_Farm_DataSamples/OUTPUTS/Sander_2024-12-09_L2_Nadir.copc.laz"}],
          "resolution": 0.25, "class_cm": 10.0, "rmsev2_cm": "desconocido", "criterios": "C",
          "cover_declared": False, "independencia": "independencia declarada por DroneLab; para la nube nadir no verificada [NV]", "sigma_sensitivity": True},
    "C2": {"name": "Sander Farm DJI L2 2025-06-25", "dir": "C", "points": ["2025-06_Sander_UTM32N_NN2000_EmlidRS3.csv"],
           "points_crs": "EPSG:25832+5941", "z_factor_refs": 1.0, "target_crs": "EPSG:25832+5941",
           "source_in_srs": "EPSG:25832+5941",
           "sources": [{"type": "copc", "url": "https://ns11042k.web.sigma2.no/Sander_Farm_DataSamples/OUTPUTS/Sander_2025-06-25_L2_Nadir.copc.laz"}],
           "resolution": 0.25, "class_cm": 10.0, "rmsev2_cm": "desconocido", "criterios": "C",
           "cover_declared": False, "independencia": "independencia declarada por DroneLab; para la nube nadir no verificada [NV]", "sigma_sensitivity": True},
    # D (prueba independiente de un solo uso, sección 8 de validacion_datos_abiertos.md): USGS 3DEP Hawái, puntos en dos
    # husos (UTM 4N y 5N). Ventanas de 150 m descargadas por la DT en opendata_val/D (una entrada por EPT y grupo).
    **{f"D{z}": {"name": f"HI_NOAAMauiOahu_2020_B20 (UTM {z}N)", "dir": "D", "fetch_by_key": True,
                 "one_source_per_window": True,
                 "points": [f"USGS_HI_NOAAMauiOahu_2020_B20_{epsg}.gpkg"], "points_crs": f"EPSG:{epsg}+5703",
                 "z_factor_refs": 1.0, "target_crs": f"EPSG:{epsg}+5703", "source_in_srs": "EPSG:3857+5703",
                 "sources": [{"type": "ept", "url": f"https://s3-us-west-2.amazonaws.com/usgs-lidar-public/HI_NOAAMauiOahu_{k}_B20/ept.json"}
                             for k in (1, 2, 3)],
                 "resolution": 0.5, "class_cm": 10.0, "rmsev2_cm": "desconocido", "criterios": "AB", "ventana_m": 150.0}
       for z, epsg in ((4, 6634), (5, 6635))},
    # E (prueba de H40 en llano y prueba independiente de un solo uso, sección 10 de validacion_datos_abiertos.md):
    # USGS 3DEP Iowa. Ventanas de 150 m descargadas por la DT en opendata_val/E (una entrada por EPT y grupo).
    "E": {"name": "IA_NorthCentral_2020_D20", "one_source_per_window": True,
          "points": ["USGS_IA_NorthCentral_2020_D20_VA.dbf"], "points_crs": "EPSG:6344+5703",
          "z_factor_refs": 1.0, "target_crs": "EPSG:6344+5703", "source_in_srs": "EPSG:3857+5703",
          "sources": [{"type": "ept", "url": f"https://usgs-lidar-public.s3.amazonaws.com/IA_NorthCentral_{k}_2020/ept.json"}
                      for k in (1, 2, 3)],
          "resolution": 0.5, "class_cm": 10.0, "rmsev2_cm": "desconocido", "criterios": "AB", "ventana_m": 150.0,
          "ventanas_excluidas": {"ventana_014.laz": ["VVA100"], "ventana_121.laz": ["NVA210"], "ventana_158.laz": ["NVA208"]},
          "exclusion_declarada": (
              "Exclusión declarada antes de abrir E (2026-10-23): las ventanas 014, 121 y 158 (puntos VVA100, NVA210 y "
              "NVA208) se excluyen porque la v0.4.0 aborta en ellas (H41: suggest_profile elige selva_densa por ruido "
              "alto sin clasificar y CSF rechaza retornos inválidos de la nube USGS). Se informan como NO EVALUABLES POR "
              "FALLO DE LA HERRAMIENTA: 3 de 610 puntos (0,5 %), 2 NVA y 1 VVA. No son puntos con error, ni se ocultan. "
              "La ventana 050 se procesa normalmente. Si cualquier otra ventana falla, la corrida PARA y se informa.")},
    # F (validación de H41 y prueba independiente de un solo uso, §11 y bloque «F y G» de validacion_datos_abiertos.md):
    # USGS 3DEP IA_WesternIA_2020_D21, puntos en dos husos (UTM 14N y 15N, un .dbf por huso con su EPSG). Ventanas de 150
    # m descargadas por la DT en opendata_val/F; un EPT por ventana, el de más puntos. Se evalúa como un solo proyecto.
    **{f"F{z}": {"name": f"IA_WesternIA_2020_D21 (UTM {z}N)", "dir": "F", "fetch_by_key": True,
                 "one_source_per_window": True,
                 "points": [f"USGS_IA_WesternIA_2020_D21_{epsg}_VA.dbf"], "points_crs": f"EPSG:{epsg}+5703",
                 "z_factor_refs": 1.0, "target_crs": f"EPSG:{epsg}+5703", "source_in_srs": "EPSG:3857+5703",
                 "sources": [{"type": "ept", "url": f"https://usgs-lidar-public.s3.amazonaws.com/IA_Western_{k}_2020/ept.json"}
                             for k in (1, 2, 3)],
                 "resolution": 0.5, "class_cm": 10.0, "rmsev2_cm": "desconocido", "criterios": "AB", "ventana_m": 150.0}
       for z, epsg in ((14, 6343), (15, 6344))},
}


# --------------------------------------------------------------------------- puntos

def _excluded_file(path: Path) -> bool:
    n = path.name.lower()
    return any(w in n for w in EXCLUDED_FILE_WORDS)


def read_points(path: Path, z_factor_refs: float = 1.0) -> list[dict]:
    """Puntos independientes: USGS va.psv o va.dbf (srcChkptId|X|Y|Z|Lndcover|[DEMz]|[LAZz]) o CSV de Emlid
    (Name, Easting, Northing, Elevation, Elevation RMS). Nunca un archivo GCP / Control."""
    if _excluded_file(path):
        raise ToolError(f"{path.name}: los archivos GCP / Control / SurveyControl no son puntos de chequeo independientes.")
    pts = []
    if path.suffix.lower() == ".gpkg":   # USGS VA (tabla VA): DEM y nube del proveedor en los mismos puntos
        import sqlite3
        con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        q = ("select unique_identifier, point_type, source_easting, source_northing, source_elevation, "
             "lpc_z_val, dem_z_val, source_horizontal_unit, source_vertical_unit from VA")
        for uid, ptype, x, y, z, lpc, dem, hu, vu in con.execute(q):
            if (hu or "meter").lower().startswith("f") or (vu or "meter").lower().startswith("f"):
                raise ToolError(f"{path.name}: unidades en pies; declara un points_crs en pies para este archivo.")
            pts.append({"id": str(uid), "x": float(x), "y": float(y), "z": float(z),
                        "cover": "NVA" if str(ptype).upper().startswith("NVA") else "VVA",
                        "LAZz_m": float(lpc) * z_factor_refs if lpc is not None else None,
                        "DEMz_m": float(dem) * z_factor_refs if dem is not None else None, "fuera_de_norma": False})
        con.close()
        return pts
    if path.suffix.lower() in (".psv", ".dbf"):
        if path.suffix.lower() == ".dbf":   # USGS VA en dBase (E): los mismos campos que va.psv
            from osgeo import ogr
            ogr.UseExceptions()
            ds = ogr.Open(str(path))
            rows = [{k: "" if v is None else str(v) for k, v in f.items().items()} for f in ds.GetLayer()]
            ds = None
        else:
            rows = list(csv.DictReader(open(path, encoding="utf-8"), delimiter="|"))
        for r in rows:
            cover = r["Lndcover"].strip().upper()
            pts.append({"id": r["srcChkptId"].strip(), "x": float(r["X"]), "y": float(r["Y"]), "z": float(r["Z"]),
                        "cover": "NVA" if cover.startswith("NVA") else "VVA",
                        "LAZz_m": float(r["LAZz"]) * z_factor_refs if r.get("LAZz") else None,
                        "DEMz_m": float(r["DEMz"]) * z_factor_refs if r.get("DEMz") else None,
                        "fuera_de_norma": False})   # USGS no marca puntos fuera de norma en el archivo
    else:
        rows = list(csv.DictReader(open(path, encoding="utf-8-sig")))
        for r in rows:
            if r["Name"].strip().lower() in EXCLUDED_POINT_NAMES:
                continue
            pts.append({"id": r["Name"].strip(), "x": float(r["Easting"]), "y": float(r["Northing"]),
                        "z": float(r["Elevation"]), "cover": "NVA",
                        "sigma_z": float(r["Elevation RMS"]) if r.get("Elevation RMS") else None,
                        "LAZz_m": None, "DEMz_m": None, "fuera_de_norma": False})
    return pts


def _to_crs(pts: list[dict], src: str, dst: str) -> list[dict]:
    from pyproj import Transformer
    t = Transformer.from_crs(src, dst, always_xy=True)
    out = []
    for p in pts:
        x, y, z = t.transform(p["x"], p["y"], p["z"])
        out.append({**p, "x": float(x), "y": float(y), "z": float(z)})
    return out


# --------------------------------------------------------------------------- ventanas

def windows(pts_target: list[dict], half: float = WINDOW_M / 2) -> list[dict]:
    """Ventanas de 250 × 250 m centradas en cada punto (CRS de destino); las solapadas se unen."""
    boxes = [[p["x"] - half, p["y"] - half, p["x"] + half, p["y"] + half, [p["id"]]] for p in pts_target]
    merged = True
    while merged:
        merged = False
        out = []
        for b in boxes:
            for o in out:
                if b[0] <= o[2] and b[2] >= o[0] and b[1] <= o[3] and b[3] >= o[1]:
                    o[0], o[1], o[2], o[3] = min(o[0], b[0]), min(o[1], b[1]), max(o[2], b[2]), max(o[3], b[3])
                    o[4] += b[4]; merged = True
                    break
            else:
                out.append(b)
        boxes = out
    return [{"bounds": b[:4], "ids": b[4]} for b in boxes]


def source_bounds(box: list[float], target_crs: str, source: dict) -> str:
    """bounds para el lector. EPT de USGS en EPSG:3857: la ventana se lleva a 3857 y se ensancha por
    1/cos(lat) (factor de escala de Mercator), para que cubra al menos los 250 m reales."""
    if source["type"] != "ept":
        return f"([{box[0]},{box[2]}],[{box[1]},{box[3]}])"
    from pyproj import Transformer
    t = Transformer.from_crs(target_crs, "EPSG:3857", always_xy=True)
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    X, Y = t.transform(cx, cy)
    lat = Transformer.from_crs("EPSG:3857", "EPSG:4326", always_xy=True).transform(X, Y)[1]
    k = 1.0 / math.cos(math.radians(lat))
    hx, hy = (box[2] - box[0]) / 2 * k, (box[3] - box[1]) / 2 * k
    return f"([{X - hx},{X + hx}],[{Y - hy},{Y + hy}])"


def _fetch_window(proj: dict, win: dict, out: Path) -> dict:
    import pdal
    readers = []
    for i, src in enumerate(proj["sources"]):
        st = {"type": f"readers.{src['type']}", "filename": src["url"], "bounds": source_bounds(win["bounds"], proj["target_crs"], src),
              "tag": f"r{i}"}
        if proj.get("source_in_srs"):
            st["override_srs"] = proj["source_in_srs"]
        readers.append(st)
    stages = readers[:]
    if len(readers) > 1:
        stages.append({"type": "filters.merge", "inputs": [r["tag"] for r in readers]})
    if proj.get("source_in_srs") or proj["target_crs"]:
        stages.append({"type": "filters.reprojection", "out_srs": proj["target_crs"]})
    b = win["bounds"]
    stages.append({"type": "filters.crop", "bounds": f"([{b[0]},{b[2]}],[{b[1]},{b[3]}])"})
    stages.append({"type": "writers.las", "filename": str(out), "compression": "laszip", "a_srs": proj["target_crs"],
                   "scale_x": 0.001, "scale_y": 0.001, "scale_z": 0.001, "offset_x": "auto", "offset_y": "auto", "offset_z": "auto",
                   "forward": "all", "extra_dims": "all"})
    t0 = time.time()
    n = pdal.Pipeline(json.dumps(stages)).execute()
    return {"file": out.name, "points": int(n), "bytes": out.stat().st_size if out.exists() else 0,
            "seconds": round(time.time() - t0, 1), "ids": win["ids"], "bounds": [round(v, 2) for v in b]}


def project_dir(key: str) -> Path:
    if DATA_ROOT is None:
        raise SystemExit("Define TOPO_MCP_OPENDATA con la carpeta de datos abiertos (p. ej. "
                         "set TOPO_MCP_OPENDATA=D:/datos/opendata_val): bench/opendata.py no tiene ruta por defecto.")
    return DATA_ROOT / PROJECTS[key].get("dir", key)


def stage_points(key: str, src_dir: Path) -> None:
    proj = PROJECTS[key]
    dst = project_dir(key) / "puntos"; dst.mkdir(parents=True, exist_ok=True)
    for name in proj["points"]:
        if _excluded_file(Path(name)):
            raise SystemExit(f"{name}: archivo de control, no se copia como puntos de chequeo.")
        shutil.copy(src_dir / name, dst / name)
        print("copiado", dst / name)


def fetch(key: str, max_gb: float = MAX_GB) -> dict:
    """Descarga las ventanas. Mide las 3 primeras, extrapola y PARA si el proyecto pasa de max_gb."""
    proj, pdir = PROJECTS[key], project_dir(key)
    pts = [p for f in proj["points"] for p in read_points(pdir / "puntos" / f, proj["z_factor_refs"])]
    wins = windows(_to_crs(pts, proj["points_crs"], proj["target_crs"]))
    out_dir = pdir / "nube"; out_dir.mkdir(parents=True, exist_ok=True)
    log = {"project": key, "windows": len(wins), "points": len(pts), "fetched": [], "date": datetime.now().isoformat(timespec="seconds")}
    for i, w in enumerate(wins):
        f = out_dir / f"ventana_{i:03d}.laz"
        if f.exists():
            log["fetched"].append({"file": f.name, "bytes": f.stat().st_size, "ids": w["ids"], "cached": True})
            continue
        r = _fetch_window(proj, w, f)
        log["fetched"].append(r)
        print(f"{key} ventana {i + 1}/{len(wins)}: {r['points']} pts, {r['bytes'] / 1e6:.1f} MB, {r['seconds']} s", flush=True)
        if i == 2 or (i == len(wins) - 1 and i < 2):
            done = log["fetched"]
            est = sum(d["bytes"] for d in done) / len(done) * len(wins) / 1e9
            log["estimacion_gb"] = round(est, 2)
            print(f"{key}: estimación con {len(done)} ventanas = {est:.2f} GB para {len(wins)} ventanas", flush=True)
            if est > max_gb:
                (pdir / "fetch.json").write_text(json.dumps(log, indent=1, ensure_ascii=False), encoding="utf-8")
                raise SystemExit(f"{key}: la extrapolación ({est:.2f} GB) pasa de {max_gb} GB. PARADA: hay que preguntar.")
    (pdir / "fetch.json").write_text(json.dumps(log, indent=1, ensure_ascii=False), encoding="utf-8")
    return log


# --------------------------------------------------------------------------- ventanas descargadas por la DT

GEOD_MEDIAN_MAX_M = 0.02      # criterio de la DT para la ida y vuelta 3857 <-> NAD83(2011)


def _dt_log(pdir: Path) -> list[dict]:
    return [json.loads(l) for l in (pdir / "fetch_log.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]


def _state(key: str, name: str) -> Path:
    """Archivo de estado del proyecto (fetch.json, geodcheck.json). Con 'fetch_by_key' (subproyectos que comparten
    carpeta, como D4 y D5), uno por subproyecto: fetch_D4.json, geodcheck_D4.json."""
    p = Path(name)
    return project_dir(key) / (f"{p.stem}_{key}{p.suffix}" if PROJECTS[key].get("fetch_by_key") else name)


def _dt_windows(key: str, ids: set[str] | None = None) -> tuple[list[dict], list[dict]]:
    """Ventanas descargadas por la DT para este proyecto: (las que se usan, registro de la regla). Con
    'one_source_per_window' (D, regla declarada el 2026-10-23 antes de abrir los puntos): de las entradas de un mismo
    grupo de ids (una por EPT), se usa SOLO la de más puntos, y se registra cuál; los grupos sin puntos se saltan.
    ids: solo los grupos con algún punto del subproyecto."""
    import laspy
    proj, pdir = PROJECTS[key], project_dir(key)
    log = _dt_log(pdir)
    if ids is not None:
        log = [w for w in log if any(i in ids for i in w["ids"])]
    if not proj.get("one_source_per_window"):
        return log, []
    # Nombre del EPT de cada entrada, si la DT dejó la lista de la descarga (fetch_ventanas.json: índice = k)
    vf = pdir / "fetch_ventanas.json"
    ept = {k: e.get("ept") for k, e in enumerate(json.loads(vf.read_text(encoding="utf-8")))} if vf.exists() else {}
    groups: dict[tuple, list] = {}
    for w in log:
        with laspy.open(str(pdir / f"win_{w['k']:03d}.laz")) as f:
            groups.setdefault(tuple(w["ids"]), []).append((int(f.header.point_count), w))
    used, rule = [], []
    for g, cands in groups.items():
        n, best = max(cands, key=lambda c: (c[0], -c[1]["k"]))
        rule.append({"ids": list(g), "k_usado": best["k"] if n else None, "ept_usado": ept.get(best["k"]) if n else None,
                     "puntos": n, "entradas": [{"k": c[1]["k"], "ept": ept.get(c[1]["k"]), "puntos": c[0]} for c in cands]})
        if n:
            used.append(best)
    return used, rule


def geodcheck(key: str) -> dict:
    """Ida y vuelta 3857 <-> NAD83(2011) ANTES de evaluar (DT). USGS pasó la nube a 3857 con alguna
    transformación NAD83(2011) -> WGS84 (quizá nula); hay que volver con la MISMA o aparece un desplazamiento
    de ~1 m que en ladera es error vertical. Prueba: TIN de la clase 2 ORIGINAL del contratista interpolado
    en los puntos NVA (llevados a 3857 con la transformación por defecto de PROJ) frente a la Z de la nube
    que publica USGS (LAZz). Criterio: mediana |Δ| <= 2 cm y sin tendencia con la pendiente."""
    import laspy
    from pyproj import Transformer
    from scipy.interpolate import LinearNDInterpolator
    from scipy.spatial import Delaunay
    proj, pdir = PROJECTS[key], project_dir(key)
    pts = {p["id"]: p for f in proj["points"] for p in read_points(pdir / "puntos" / f, proj["z_factor_refs"])}
    src2d = proj["source_in_srs"].split("+")[0]
    pts_h = proj["points_crs"].split("+")[0]
    fwd = Transformer.from_crs(pts_h, src2d, always_xy=True)
    inv = Transformer.from_crs(proj["source_in_srs"], proj["target_crs"], always_xy=True)
    rows = []
    for w in _dt_windows(key, set(pts))[0]:
        las = laspy.read(str(pdir / f"win_{w['k']:03d}.laz"))
        g = np.asarray(las.classification) == 2
        X, Y, Z = np.asarray(las.x)[g], np.asarray(las.y)[g], np.asarray(las.z)[g]
        if g.sum() < 3:
            continue
        mx, my = X.mean(), Y.mean()
        f = LinearNDInterpolator(Delaunay(np.c_[X - mx, Y - my]), Z)
        for pid in w["ids"]:
            p = pts.get(pid)
            if p is None or p["cover"] != "NVA" or p["LAZz_m"] is None:
                continue
            x, y = fwd.transform(p["x"], p["y"])
            k = 1.0 / math.cos(math.radians(Transformer.from_crs(src2d, "EPSG:4326", always_xy=True).transform(x, y)[1]))
            z0 = float(f(x - mx, y - my))
            sx = (float(f(x + k - mx, y - my)) - float(f(x - k - mx, y - my))) / 2
            sy = (float(f(x - mx, y + k - my)) - float(f(x - mx, y - k - my))) / 2
            rows.append({"id": pid, "dz_m": z0 - p["LAZz_m"], "pendiente_pct": 100 * math.hypot(sx, sy)})
    d = np.array([r["dz_m"] for r in rows if np.isfinite(r["dz_m"])])
    sl = np.array([r["pendiente_pct"] for r in rows if np.isfinite(r["dz_m"])])
    corr = float(np.corrcoef(np.abs(d), sl)[0, 1]) if d.size > 2 else None
    out = {"project": key, "n": int(d.size), "mediana_abs_cm": round(100 * float(np.median(np.abs(d))), 2),
           "sesgo_cm": round(100 * float(d.mean()), 2), "p95_abs_cm": round(100 * float(np.percentile(np.abs(d), 95)), 2),
           "correlacion_abs_dz_pendiente": round(corr, 3) if corr is not None else None,
           "pipeline_ida_puntos_a_fuente": {"descripcion": fwd.description, "definicion": fwd.definition},
           "pipeline_vuelta_fuente_a_destino": {"descripcion": inv.description, "definicion": inv.definition},
           "puntos": rows}
    out["ok"] = bool(d.size and out["mediana_abs_cm"] <= 100 * GEOD_MEDIAN_MAX_M and (corr is None or abs(corr) < 0.3))
    _state(key, "geodcheck.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k_: v for k_, v in out.items() if k_ != "puntos"}, indent=1, ensure_ascii=False))
    return out


def localize(key: str) -> dict:
    """Ventanas de la DT (win_###.laz en el CRS de la fuente) -> CRS de destino, con la MISMA familia de
    transformación validada en geodcheck (XY por pyproj; Z sin cambios: mismo datum vertical)."""
    import laspy
    from pyproj import CRS, Transformer
    proj, pdir = PROJECTS[key], project_dir(key)
    if proj.get("source_in_srs") and proj["source_in_srs"] != proj["target_crs"]:
        gcf = _state(key, "geodcheck.json")
        gc = json.loads(gcf.read_text(encoding="utf-8")) if gcf.exists() else {}
        if not gc.get("ok"):
            raise SystemExit(f"{key}: la comprobación geodésica no ha pasado (geodcheck). PARADA: informar a la DT.")
    src, dst = CRS.from_user_input(proj["source_in_srs"] or proj["target_crs"]), CRS.from_user_input(proj["target_crs"])
    t = Transformer.from_crs(src, dst, always_xy=True)
    out_dir = pdir / "nube"; out_dir.mkdir(exist_ok=True)
    fetched = []
    ids = {p["id"] for f in proj["points"] for p in read_points(pdir / "puntos" / f, proj["z_factor_refs"])}         if proj.get("fetch_by_key") else None
    wins, rule = _dt_windows(key, ids)
    for w in wins:
        f_in, f_out = pdir / f"win_{w['k']:03d}.laz", out_dir / f"ventana_{w['k']:03d}.laz"
        if not f_out.exists():
            las = laspy.read(str(f_in))
            x, y, z = t.transform(np.asarray(las.x), np.asarray(las.y), np.asarray(las.z))
            hdr = laspy.LasHeader(point_format=las.header.point_format, version=las.header.version)
            hdr.scales = np.array([0.001, 0.001, 0.001]); hdr.offsets = np.array([np.floor(x.min()), np.floor(y.min()), 0.0])
            hdr.add_crs(dst)
            new = laspy.LasData(hdr)
            new.points = laspy.ScaleAwarePointRecord.zeros(len(x), header=hdr)
            for dim in las.point_format.dimension_names:
                if dim not in ("X", "Y", "Z"):
                    new[dim] = las[dim]
            new.x, new.y, new.z = x, y, z
            new.write(str(f_out))
        fetched.append({"file": f_out.name, "ids": w["ids"]})
    log = {"project": key, "fetched": fetched, "transform": {"descripcion": t.description, "definicion": t.definition}}
    if rule:
        log["regla_un_ept_por_ventana"] = {"descripcion": "por grupo de ids, solo la entrada (EPT) con más puntos; "
                                                          "grupos sin puntos, fuera (DT, 2026-10-23)",
                                           "grupos": len(rule), "usados": len(fetched),
                                           "grupos_con_datos_en_dos_EPT": sum(1 for r in rule if sum(e["puntos"] > 0 for e in r["entradas"]) > 1),
                                           "detalle": rule}
    _state(key, "fetch.json").write_text(json.dumps(log, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"{key}: {len(fetched)} ventanas en {proj['target_crs']} | {t.description}")
    return log


# --------------------------------------------------------------------------- evaluación

def _rgb_context(pts: list[dict], cloud: Path, radius: float = 0.5) -> None:
    """Contexto de cobertura cuando no está declarada (C): índice ExG = 2G − R − B normalizado de los puntos de
    la nube a menos de 'radius' m en planta de cada punto de chequeo. Solo informativo."""
    import laspy
    from scipy.spatial import cKDTree

    from topo_mcp import lasio
    # Por bloques (H37: la nube de C tiene 10⁸ puntos): solo se guardan los puntos a menos de 'radius' de algún
    # punto de chequeo.
    tree = cKDTree(np.array([[p["x"], p["y"]] for p in pts]))
    sums = [[] for _ in pts]
    with laspy.open(str(cloud), laz_backend=lasio._BACKEND) as f:
        if not {"red", "green", "blue"} <= set(f.header.point_format.dimension_names):
            return
        for ch in f.chunk_iterator(lasio.CHUNK):
            d, k = tree.query(np.c_[np.asarray(ch.x), np.asarray(ch.y)], k=1, distance_upper_bound=radius)
            m = np.isfinite(d)
            if not m.any():
                continue
            r, g, b = (np.asarray(ch[c])[m].astype(float) for c in ("red", "green", "blue"))
            tot = r + g + b
            with np.errstate(invalid="ignore", divide="ignore"):
                v = np.where(tot > 0, (2 * g - r - b) / tot, np.nan)
            for i, x in zip(k[m], v):
                sums[i].append(x)
    for p, v in zip(pts, sums):
        if v:
            with np.errstate(invalid="ignore"):
                exg = np.nanmean(v)
            p["ExG"] = round(float(exg), 3) if np.isfinite(exg) else None


def _reset_classes(src: Path) -> Path:
    """Copia con la clase 1 en todos los puntos (reclasificación desde cero, como el arnés). Por bloques
    (H37: 10⁸ puntos en C) y con la cabecera, la escala y el desplazamiento del origen: los enteros
    almacenados no cambian. Se escribe a un temporal y se renombra al terminar."""
    import laspy

    from topo_mcp import lasio
    out = src.with_name(src.stem + "_clase1.laz")
    if not out.exists():
        tmp = out.with_name(out.stem + ".parcial.laz")
        with laspy.open(str(src), laz_backend=lasio._BACKEND) as r,                 laspy.open(str(tmp), mode="w", header=lasio._header_like(r.header), do_compress=True,
                           laz_backend=lasio._BACKEND) as w:
            for ch in r.chunk_iterator(lasio.CHUNK):
                ch.classification[:] = 1
                w.write_points(ch)
        tmp.replace(out)
    return out


def _used(p: dict) -> bool:
    """Punto que entra en la estadística del MDT (los «usados» de accuracy.evaluate)."""
    return bool(np.isfinite(p.get("error_m", np.nan)) and not p.get("excluido") and not p.get("fuera_de_norma"))


def _ref_stats(pts: list[dict], key: str, rmsev2, same_points: bool = True) -> dict:
    """Estadística de una Z de referencia (LAZz o DEMz) frente a los puntos, con las mismas reglas. same_points (por
    defecto): solo los puntos que se usan para el MDT, para comparar sobre el MISMO conjunto (en H, TG010 sin cota
    nuestra daba un DEM de 12,02 cm con 40 puntos frente a 10,99 con los 39 evaluados). Con False, todos los que traen
    la referencia (se informa aparte)."""
    sub = [dict(p, error_m=p[key] - p["z"], excluido=None, fuera_de_norma=False, aviso_pendiente=False, cell="ref")
           for p in pts if p.get(key) is not None and (not same_points or _used(p))]
    if not sub:
        return {}
    return {c: accuracy._stats(np.array([p["error_m"] for p in sub if p["cover"] == c]),
                               None if isinstance(rmsev2, str) else (rmsev2 or 0) / 100.0) for c in ("NVA", "VVA")}


def run(key: str) -> dict:
    proj, pdir = PROJECTS[key], project_dir(key)
    pts = [p for f in proj["points"] for p in read_points(pdir / "puntos" / f, proj["z_factor_refs"])]
    fetched = json.loads(_state(key, "fetch.json").read_text(encoding="utf-8"))["fetched"]
    tinfo = accuracy.transform_points(pts, proj["points_crs"], proj["target_crs"])
    by_id = {p["id"]: p for p in pts}
    sampled, windows_out, no_eval = [], [], []
    excl = proj.get("ventanas_excluidas", {})
    for w in fetched:
        if not any(i in by_id for i in w["ids"]):
            continue                      # ventana de otro subproyecto (p. ej. la otra fecha de C)
        if w["file"] in excl:             # exclusión declarada antes de abrir el proyecto (E, H41): se informa
            if sorted(excl[w["file"]]) != sorted(w["ids"]):
                raise SystemExit(f"{key}: {w['file']} tiene {w['ids']}, no los ids declarados {excl[w['file']]}. PARADA.")
            no_eval += [{"id": i, "cover": by_id[i]["cover"], "ventana": w["file"]} for i in w["ids"]]
            continue
        laz = pdir / "nube" / w["file"]
        raw = _reset_classes(laz)
        info = s.inspect_cloud(str(raw))
        prof = s.suggest_profile(str(raw))
        r = json.loads(s.process_terrain(str(raw), resolution=proj["resolution"])[1])
        dtm = Path(r["products"]["dtm"])
        conf = dtm.with_name(dtm.stem + "_confianza.tif")
        wp = [by_id[i] for i in w["ids"] if i in by_id]
        accuracy.sample_dtm(wp, dtm, conf if conf.exists() else None)
        if proj.get("cover_declared") is False:
            _rgb_context(wp, Path(r["products"]["cloud_classified"]))
        sampled += wp
        windows_out.append({"file": w["file"], "perfil": prof.get("profile"), "motivo": prof.get("reasons"),
                            "heights": info.get("heights"), "dtm": str(dtm), "puntos": w["ids"]})
    res = accuracy.evaluate(sampled, proj["class_cm"], proj["rmsev2_cm"])
    res.update({"proyecto": proj["name"], "transformacion": tinfo, "ventanas": windows_out,
                "referencias_caja_negra": {"LAZz": _ref_stats(sampled, "LAZz_m", proj["rmsev2_cm"]),
                                           "DEMz": _ref_stats(sampled, "DEMz_m", proj["rmsev2_cm"])},
                "referencias_caja_negra_todos_los_puntos": {
                    "rotulo": "informativa: la referencia en todos los puntos que la traen, también los que no tienen "
                              "cota del MDT; los criterios usan solo los puntos evaluados",
                    "LAZz": _ref_stats(sampled, "LAZz_m", proj["rmsev2_cm"], same_points=False),
                    "DEMz": _ref_stats(sampled, "DEMz_m", proj["rmsev2_cm"], same_points=False)}})
    if excl:
        if len({p["ventana"] for p in no_eval}) != len(excl):
            raise SystemExit(f"{key}: no aparecieron todas las ventanas excluidas declaradas. PARADA.")
        res["no_evaluables"] = {"resumen": f"{len(no_eval)}/{len(pts)} puntos no evaluables (H41)",
                                "n": len(no_eval), "de": len(pts),
                                "NVA": sum(p["cover"] == "NVA" for p in no_eval), "VVA": sum(p["cover"] == "VVA" for p in no_eval),
                                "motivo": proj["exclusion_declarada"], "puntos": no_eval}
    if proj.get("cover_declared") is False:
        res["cobertura"] = "NVA (cobertura no declarada): se evalúan como NVA; el índice ExG del RGB es solo contexto"
    if proj.get("independencia"):
        res["independencia_puntos"] = proj["independencia"]
    if proj.get("sigma_sensitivity"):
        sz = np.array([p["sigma_z"] for p in sampled if p.get("sigma_z") is not None and np.isfinite(p.get("error_m", np.nan))])
        u = res.get("NVA", {}).get("usados", {})
        if sz.size and u.get("RMSEV1_cm") is not None:
            rms_sz = float(np.sqrt(np.mean(sz ** 2))) * 100
            res["sensibilidad_RMSEV2"] = {
                "rotulo": "solo sensibilidad, σZ interna del receptor (no es el error informado por el topógrafo, §7.11.2)",
                "RMS_sigmaZ_cm": round(rms_sz, 2),
                "RMSEV_cm_con_esa_sigma": round(math.hypot(u["RMSEV1_cm"], rms_sz), 2)}
    res["criterios_protocolo"] = criteria(res, proj)
    base = pdir / f"exactitud_{key}_{datetime.now():%Y%m%d_%H%M%S}"
    res["archivos"] = accuracy.write_outputs(sampled, res, base)
    print(json.dumps(res["criterios_protocolo"], indent=1, ensure_ascii=False, default=str))
    if res.get("no_evaluables"):
        print(res["no_evaluables"]["resumen"])
    return res


def criteria(res: dict, proj: dict) -> dict:
    """Sección 4 del protocolo (declarada antes de ver resultados). No se tocan."""
    nva, vva = res.get("NVA", {}).get("usados", {}), res.get("VVA", {}).get("usados", {})
    dem = res["referencias_caja_negra"]["DEMz"]
    out: dict = {}
    if proj["criterios"] == "AB":
        rmsev = nva.get("RMSEV_cm") if nva.get("RMSEV_cm") is not None else nva.get("RMSEV1_cm")
        out["1_NVA_RMSEV_le_10cm_y_sesgo"] = {"RMSEV_o_RMSEV1_cm": rmsev, "error_medio_cm": nva.get("error_medio_cm"),
                                              "ok": bool(nva.get("n")) and rmsev <= 10 and abs(nva["error_medio_cm"]) < 2.5,
                                              "nota": "con RMSEV2 desconocido se usa RMSEV1 y el resultado NO es certificable"}
        dem_nva = (dem.get("NVA") or {}).get("RMSEV1_cm")
        out["2_NVA_frente_DEM_oficial"] = {"nuestro_RMSEV1_cm": nva.get("RMSEV1_cm"), "DEM_RMSE_cm": dem_nva,
                                           "ok": (dem_nva is not None and nva.get("n") and nva["RMSEV1_cm"] <= dem_nva + 2) if dem_nva is not None else None}
        dem_vva = (dem.get("VVA") or {}).get("RMSEV1_cm")
        out["3_VVA"] = {"nuestro_RMSEV1_cm": vva.get("RMSEV1_cm"), "nuestro_p95_cm": vva.get("p95_abs_cm"), "DEM_RMSE_cm": dem_vva,
                        "alarma_1_5x": (vva.get("RMSEV1_cm") > 1.5 * dem_vva) if (dem_vva and vva.get("n")) else None}
    out["4_errores_groseros_mas_de_30cm"] = [g for c in ("NVA", "VVA") for g in res.get(c, {}).get("groseros", [])]
    rz = nva.get("RMSEV1_cm")
    out["5_IGAC_471_informativo"] = {"RMSEz_cm": rz, "MDT1_0_3m": (rz <= 30) if rz is not None else None,
                                     "MDT2_0_6m": (rz <= 60) if rz is not None else None}
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["stage", "fetch", "geodcheck", "localize", "run"])
    ap.add_argument("--project", required=True, choices=sorted(k for k in PROJECTS if k != "T"))
    ap.add_argument("--from", dest="src", type=Path)
    ap.add_argument("--max-gb", type=float, default=MAX_GB)
    a = ap.parse_args()
    if a.step == "stage":
        stage_points(a.project, a.src)
    elif a.step == "fetch":
        fetch(a.project, a.max_gb)
    elif a.step == "geodcheck":
        geodcheck(a.project)
    elif a.step == "localize":
        localize(a.project)
    else:
        run(a.project)


if __name__ == "__main__":
    main()
