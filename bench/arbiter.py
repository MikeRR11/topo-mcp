"""Árbitro LightGBM de suelo (fase de calidad 2, EXPERIMENTAL; solo arnés).

Decide, punto a punto, los casos dudosos alrededor del suelo de SMRF con un clasificador entrenado
con la clasificación del CNIG, con validación cruzada dejando un grupo de teselas adyacentes fuera.

    python bench/arbiter.py prepare            # nubes SMRF y «actual» de las 10 teselas (caché)
    python bench/arbiter.py features           # tabla de candidatos y rasgos por tesela (caché .npz)
    python bench/arbiter.py ceiling            # techo: % del suelo CNIG dentro de la banda
    python bench/arbiter.py cv                 # validación cruzada por pliegues + puntuación

Protocolo declarado por la dirección técnica (2026-10-19):
- candidatos: puntos no marcados como ruido en la banda -0,5...+1,5 m sobre la superficie TIN del
  suelo de SMRF, más los que quita el refinado (suelo de SMRF que «actual» deja fuera);
- rasgos: alturas sobre SMRF y sobre la envolvente (suelo «actual»); residuo a planos de 1, 2 y
  4 m; z - zmin en 1, 3 y 5 m; puntos por debajo, rugosidad, verticalidad y planaridad en un
  radio de 1 m (con tope de vecinas, ver K_CAP); retorno relativo; intensidad normalizada por
  tesela (rango); NDVI. NO se usa PointSourceId;
- pliegues: bench/datasets.json["pliegues_ml"]; se puntúa la tesela principal de cada pliegue;
- etiqueta: 1 si el CNIG la tiene como suelo (2), 0 si es 3-7 o 18; el resto no entrena;
- NO se aplica a DJI.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

os.environ.setdefault("TOPO_MCP_UI_AUTOOPEN", "0")
BENCH = Path(__file__).resolve().parent
ROOT = BENCH.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(BENCH))

import numpy as np  # noqa: E402

import run_bench as rb  # noqa: E402
from benchpaths import portable, resolve  # noqa: E402
from topo_mcp import quality, server as s  # noqa: E402

BAND = (-0.5, 1.5)
GRID = 0.5            # rejilla de mínimos para zmin y planos (m)
ZMIN_R = (1.0, 3.0, 5.0)
PLANE_R = (1.0, 2.0, 4.0)
NB_R = 1.0            # radio de la vecindad 3D (m)
K_CAP = 32            # tope de vecinas dentro del radio (memoria y tiempo); se informa n_vecinas
BELOW_DZ = 0.2        # «por debajo»: z de la vecina < z - 0,2 m
NOISE = (7, 18)
LABEL_POS, LABEL_NEG = (2,), (3, 4, 5, 6, 7, 18)
FEATURES = (["h_smrf", "h_env", "suelo_smrf", "suelo_actual"]
            + [f"res_plano_{r:g}m" for r in PLANE_R] + [f"z_zmin_{r:g}m" for r in ZMIN_R]
            + ["n_vecinas", "n_debajo", "rugosidad", "verticalidad", "planaridad",
               "retorno_rel", "n_retornos", "ultimo", "intensidad_rango", "ndvi"])
LGB_PARAMS = {"objective": "binary", "learning_rate": 0.05, "num_leaves": 63, "min_data_in_leaf": 200,
              "feature_fraction": 0.9, "bagging_fraction": 0.8, "bagging_freq": 1, "lambda_l2": 1.0,
              "seed": 20261019, "deterministic": True, "force_col_wise": True, "verbose": -1, "num_threads": 0}
N_ROUNDS = 400
# τ (declarado por la DT el 2026-10-19, tras la 1.ª corrida vetada): un punto que «actual» NO tenía como suelo
# solo se PROMUEVE a suelo si su altura sobre la envolvente es <= TAU_M (= refine_threshold del perfil, 0,15 m).
# Degradar suelo a no suelo no está limitado.
TAU_M = 0.15
TRAIN_CAP = 1_500_000  # candidatos por tesela para entrenar (submuestra determinista)
CFG_ACTUAL = {"ground": {"profile": "auto"}}
CFG_SMRF = {"ground": {"profile": "auto", "refine_ground": False}}


def _datasets() -> tuple[dict, dict, Path]:
    ds = rb.load_datasets(holdout=True)
    tiles = {t["name"]: t for t in ds["tiles"]}
    for t in tiles.values():
        if t.get("reservada") or t["name"] == "324-4611":
            t["_excluida"] = True
    return ds, tiles, Path(ds.get("cache_dir", BENCH / "cache"))


def _folds(ds: dict) -> dict[str, list[str]]:
    return {k: v for k, v in ds["pliegues_ml"].items() if not k.startswith("_")}


def _manifest_path(cache: Path) -> Path:
    return cache / "arbitro" / "manifest.json"


def _noise_cloud(tile: dict, cache: Path) -> Path:
    """Misma nube en bruto + ruido que run_bench (misma caché)."""
    import hashlib
    impl = (ROOT / "topo_mcp" / "noise.py").read_bytes()
    key = hashlib.sha1(json.dumps({}, sort_keys=True).encode() + impl).hexdigest()[:8]
    noise_path = cache / f"{tile['name']}_bruta_ruido_{key}.laz"
    if not noise_path.exists():
        raw_path = cache / f"{tile['name']}_bruta.laz"
        if not raw_path.exists():
            raw = s.run_pipeline([{"type": "readers.las", "filename": tile["reference_cloud"]},
                                  {"type": "filters.assign", "value": "Classification = 1"},
                                  {"type": "writers.las", "filename": f"{tile['name']}_bruta_tmp.laz",
                                   "forward": "all", "compression": "true"}])
            Path(raw["outputs"][0]).replace(raw_path)
        n = s.clean_noise(str(raw_path))
        Path(n["output"]).replace(noise_path)
    return noise_path


def prepare(names: list[str] | None = None, force: bool = False) -> None:
    ds, tiles, cache = _datasets()
    (cache / "arbitro").mkdir(parents=True, exist_ok=True)
    mp = _manifest_path(cache)
    man = json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else {}
    want = names or [t for f in _folds(ds).values() for t in f]
    for name in want:
        t = tiles[name]
        if t.get("_excluida"):
            raise SystemExit(f"{name}: tesela excluida (reservada o prueba independiente)")
        if not force and name in man and all(resolve(man[name][k]).exists() for k in ("noise", "smrf", "actual")):
            continue
        t0 = time.time()
        noise = _noise_cloud(t, cache)
        out = {"noise": portable(noise)}
        for key, cfg in (("smrf", CFG_SMRF), ("actual", CFG_ACTUAL)):
            g = s.classify_ground(str(noise), **cfg["ground"])
            out[key] = portable(g["output"])
            if key == "actual":
                out["refine"] = g.get("refine")
        man[name] = out
        mp.write_text(json.dumps(man, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
        print(f"{name}: preparada en {time.time() - t0:.0f} s", flush=True)


# --------------------------------------------------------------------------- rasgos

def _read(path: Path, extra: bool = False) -> dict:
    import laspy
    las = laspy.read(str(path))
    d = {"X": np.asarray(las.x), "Y": np.asarray(las.y), "Z": np.asarray(las.z),
         "cls": np.asarray(las.classification).astype(np.uint8), "t": np.asarray(las.gps_time)}
    if extra:
        d.update(rn=np.asarray(las.return_number).astype(np.float32),
                 nr=np.asarray(las.number_of_returns).astype(np.float32),
                 inten=np.asarray(las.intensity).astype(np.float32),
                 red=np.asarray(las.red).astype(np.float32), nir=np.asarray(las.nir).astype(np.float32))
    return d


def _tin_raster(x, y, z, grid: dict, res: float) -> tuple[np.ndarray, object]:
    import tempfile

    import pdal
    import rasterio
    a = np.zeros(len(x), dtype=[("X", "f8"), ("Y", "f8"), ("Z", "f8")])
    a["X"], a["Y"], a["Z"] = x, y, z
    with tempfile.TemporaryDirectory() as td:
        out = str(Path(td) / "tin.tif")
        pdal.Pipeline(json.dumps([{"type": "filters.delaunay"}, {"type": "filters.faceraster", "resolution": res, **grid},
                                  {"type": "writers.raster", "filename": out, "data_type": "float32", "nodata": -9999}]),
                      arrays=[a]).execute()
        with rasterio.open(out) as r:
            return r.read(1, masked=True).filled(np.nan).astype(np.float64), r.transform


def _min_grid(x, y, z, x0, y0, w, h):
    col = np.clip(((x - x0) / GRID).astype(np.int64), 0, w - 1)
    row = np.clip(((y - y0) / GRID).astype(np.int64), 0, h - 1)
    g = np.full(h * w, np.inf)
    np.minimum.at(g, row * w + col, z)
    return g.reshape(h, w), row, col


def _disk(r_cells: int) -> np.ndarray:
    yy, xx = np.mgrid[-r_cells:r_cells + 1, -r_cells:r_cells + 1]
    return (xx ** 2 + yy ** 2) <= r_cells ** 2


def _plane_residual(zmin: np.ndarray, r_m: float, row, col, xs, ys, z, x0, y0) -> np.ndarray:
    """Plano por mínimos cuadrados de los mínimos de celda en una ventana de lado 2r, evaluado en el punto."""
    from scipy import ndimage
    ok = np.isfinite(zmin)
    h, w = zmin.shape
    jj, ii = np.meshgrid(np.arange(w, dtype=np.float64), np.arange(h, dtype=np.float64))
    zz = np.where(ok, zmin, 0.0)
    wgt = ok.astype(np.float64)
    size = int(2 * round(r_m / GRID) + 1)
    f = lambda a: ndimage.uniform_filter(a, size=size, mode="constant")  # noqa: E731
    # Coordenadas relativas a la celda central para evitar cancelaciones numéricas
    S = f(wgt)
    Sx, Sy = f(wgt * jj) - jj * S, f(wgt * ii) - ii * S
    Sxx = f(wgt * jj * jj) - 2 * jj * f(wgt * jj) + jj * jj * S
    Syy = f(wgt * ii * ii) - 2 * ii * f(wgt * ii) + ii * ii * S
    Sxy = f(wgt * jj * ii) - jj * f(wgt * ii) - ii * f(wgt * jj) + jj * ii * S
    Sz = f(zz)
    Sxz = f(zz * jj) - jj * Sz
    Syz = f(zz * ii) - ii * Sz
    A = np.stack([np.stack([S, Sx, Sy], -1), np.stack([Sx, Sxx, Sxy], -1), np.stack([Sy, Sxy, Syy], -1)], -2)
    b = np.stack([Sz, Sxz, Syz], -1)
    det = np.linalg.det(A)
    good = np.abs(det) > 1e-9 * np.maximum(S, 1e-12) ** 3
    sol = np.full(b.shape, np.nan)
    sol[good] = np.linalg.solve(A[good], b[good][..., None])[..., 0]
    a0, bx, by = sol[row, col, 0], sol[row, col, 1], sol[row, col, 2]
    dx = (xs - x0) / GRID - 0.5 - col   # desplazamiento del punto respecto al centro de su celda (en celdas)
    dy = (ys - y0) / GRID - 0.5 - row
    return (z - (a0 + bx * dx + by * dy)).astype(np.float32)


def _neighborhood(P: np.ndarray, Q: np.ndarray, zq: np.ndarray) -> dict[str, np.ndarray]:
    """Rasgos de la vecindad 3D de radio NB_R (tope K_CAP), de los puntos Q dentro de la nube P."""
    from scipy.spatial import cKDTree
    tree = cKDTree(P)
    n = len(Q)
    out = {k: np.full(n, np.nan, dtype=np.float32) for k in ("n_vecinas", "n_debajo", "rugosidad", "verticalidad", "planaridad")}
    for s0 in range(0, n, 300_000):
        q = Q[s0:s0 + 300_000]
        d, idx = tree.query(q, k=K_CAP, distance_upper_bound=NB_R, workers=-1)
        valid = np.isfinite(d)
        idx = np.where(valid, idx, 0)
        nb = P[idx]
        cnt = valid.sum(1)
        out["n_vecinas"][s0:s0 + len(q)] = cnt
        out["n_debajo"][s0:s0 + len(q)] = (valid & (nb[:, :, 2] < (q[:, 2] - BELOW_DZ)[:, None])).sum(1)
        wv = valid[..., None].astype(np.float64)
        mu = (nb * wv).sum(1) / np.maximum(cnt, 1)[:, None]
        c = (nb - mu[:, None, :]) * wv
        cov = np.einsum("mki,mkj->mij", c, c) / np.maximum(cnt - 1, 1)[:, None, None]
        ev, evec = np.linalg.eigh(cov)
        sq = np.sqrt(np.clip(ev, 0, None))
        enough = cnt >= 4
        with np.errstate(invalid="ignore", divide="ignore"):
            pl = (sq[:, 1] - sq[:, 0]) / sq[:, 2]
        sl = slice(s0, s0 + len(q))
        out["rugosidad"][sl] = np.where(enough, sq[:, 0], np.nan)
        out["verticalidad"][sl] = np.where(enough, 1.0 - np.abs(evec[:, 2, 0]), np.nan)
        out["planaridad"][sl] = np.where(enough, pl, np.nan)
    return out


def tile_features(name: str, man: dict, tile: dict) -> dict:
    """Candidatos y rasgos de una tesela (orden de puntos de la nube «actual»)."""
    from scipy import ndimage
    from scipy.stats import rankdata
    t0 = time.time()
    act = _read(resolve(man["actual"]), extra=True)
    smrf = _read(resolve(man["smrf"]))
    if not (np.array_equal(act["t"], smrf["t"]) and np.array_equal(act["X"], smrf["X"])):
        raise RuntimeError(f"{name}: las nubes SMRF y actual no están en el mismo orden")
    ref = _read(Path(tile["reference_cloud"]))
    if np.array_equal(ref["t"], act["t"]) and np.array_equal(ref["X"], act["X"]):
        ref_cls = ref["cls"]
    else:  # mismo emparejamiento que run_bench (GpsTime, X, Y)
        oa = np.lexsort((act["Y"], act["X"], act["t"])); orf = np.lexsort((ref["Y"], ref["X"], ref["t"]))
        if not np.allclose(act["X"][oa], ref["X"][orf], atol=1e-3):
            raise RuntimeError(f"{name}: no se pueden emparejar los puntos con la referencia")
        ref_cls = np.empty_like(act["cls"]); ref_cls[oa] = ref["cls"][orf]
    X, Y, Z = act["X"], act["Y"], act["Z"]
    noise = np.isin(act["cls"], NOISE)
    g_smrf = smrf["cls"] == 2
    g_act = act["cls"] == 2
    grid = quality.pdal_grid(float(X.min()), float(Y.min()), float(X.max()), float(Y.max()), 1.0)
    sm, T = _tin_raster(X[g_smrf], Y[g_smrf], Z[g_smrf], grid, 1.0)
    en, _ = _tin_raster(X[g_act], Y[g_act], Z[g_act], grid, 1.0)
    xy = np.c_[X, Y]
    h_smrf = Z - rb.sample_bilinear(sm, T, xy)
    h_env = Z - rb.sample_bilinear(en, T, xy)
    cand = ~noise & (((h_smrf >= BAND[0]) & (h_smrf <= BAND[1])) | (g_smrf & ~g_act))
    ci = np.flatnonzero(cand)
    # Rejilla de mínimos (todos los puntos no ruido)
    x0, y0 = np.floor(X.min() / GRID) * GRID, np.floor(Y.min() / GRID) * GRID
    w = int(np.ceil((X.max() - x0) / GRID)) + 1; h = int(np.ceil((Y.max() - y0) / GRID)) + 1
    nn = ~noise
    zmin, _, _ = _min_grid(X[nn], Y[nn], Z[nn], x0, y0, w, h)
    xc, yc, zc = X[ci], Y[ci], Z[ci]
    col = np.clip(((xc - x0) / GRID).astype(np.int64), 0, w - 1); row = np.clip(((yc - y0) / GRID).astype(np.int64), 0, h - 1)
    F = {"h_smrf": h_smrf[ci].astype(np.float32), "h_env": h_env[ci].astype(np.float32),
         "suelo_smrf": g_smrf[ci].astype(np.float32), "suelo_actual": g_act[ci].astype(np.float32)}
    zm = np.where(np.isfinite(zmin), zmin, np.nan)
    for r in PLANE_R:
        F[f"res_plano_{r:g}m"] = _plane_residual(zm, r, row, col, xc, yc, zc, x0, y0)
    big = np.where(np.isfinite(zmin), zmin, 1e9)
    for r in ZMIN_R:
        mr = ndimage.minimum_filter(big, footprint=_disk(int(round(r / GRID))), mode="constant", cval=1e9)
        v = mr[row, col]
        F[f"z_zmin_{r:g}m"] = np.where(v < 1e8, zc - v, np.nan).astype(np.float32)
    P = np.c_[X[nn] - X.mean(), Y[nn] - Y.mean(), Z[nn] - Z.mean()]
    Q = np.c_[xc - X.mean(), yc - Y.mean(), zc - Z.mean()]
    F.update(_neighborhood(P, Q, zc))
    nr = np.maximum(act["nr"][ci], 1)
    F["retorno_rel"] = (act["rn"][ci] / nr).astype(np.float32)
    F["n_retornos"] = nr.astype(np.float32)
    F["ultimo"] = (act["rn"][ci] >= nr).astype(np.float32)
    F["intensidad_rango"] = (rankdata(act["inten"], method="average")[ci] / len(X)).astype(np.float32)
    with np.errstate(invalid="ignore", divide="ignore"):
        F["ndvi"] = ((act["nir"][ci] - act["red"][ci]) / (act["nir"][ci] + act["red"][ci])).astype(np.float32)
    lab = np.full(len(ci), -1, np.int8)
    lab[np.isin(ref_cls[ci], LABEL_POS)] = 1
    lab[np.isin(ref_cls[ci], LABEL_NEG)] = 0
    # Techo: suelo CNIG dentro del conjunto de candidatos
    ref_g = ref_cls == 2
    ceiling = 100 * float((ref_g & cand).sum()) / max(int(ref_g.sum()), 1)
    secs = time.time() - t0
    return {"idx": ci, "X": np.stack([F[k] for k in FEATURES], 1), "y": lab, "ceiling_pct": ceiling,
            "n_points": len(X), "n_cand": len(ci), "feature_s": secs}


def features(names: list[str] | None = None, force: bool = False) -> None:
    ds, tiles, cache = _datasets()
    man = json.loads(_manifest_path(cache).read_text(encoding="utf-8"))
    for name in names or list(man):
        out = cache / "arbitro" / f"{name}_rasgos.npz"
        if out.exists() and not force:
            continue
        r = tile_features(name, man[name], tiles[name])
        np.savez(out, idx=r["idx"], X=r["X"], y=r["y"], meta=json.dumps({k: r[k] for k in ("ceiling_pct", "n_points", "n_cand", "feature_s")}),
                 names=np.array(FEATURES))
        print(f"{name}: {r['n_cand']} candidatos de {r['n_points']} ({100 * r['n_cand'] / r['n_points']:.1f} %), "
              f"techo {r['ceiling_pct']:.2f} %, rasgos en {r['feature_s']:.0f} s", flush=True)


def ceiling() -> None:
    _, _, cache = _datasets()
    for f in sorted((cache / "arbitro").glob("*_rasgos.npz")):
        m = json.loads(str(np.load(f)["meta"]))
        print(f"{f.name.replace('_rasgos.npz', '')}: techo {m['ceiling_pct']:.2f} % (umbral 99 %) | candidatos {m['n_cand']}")


# --------------------------------------------------------------------------- validación cruzada

def _train_sample(y: np.ndarray, cap: int) -> np.ndarray:
    ok = np.flatnonzero(y >= 0)
    if len(ok) <= cap:
        return ok
    # Submuestra determinista (sin aleatoriedad global): paso fijo
    return ok[np.linspace(0, len(ok) - 1, cap).astype(np.int64)]


def cv(threshold: float = 0.5, tau: float | None = TAU_M) -> None:
    import laspy
    import lightgbm as lgb
    ds, tiles, cache = _datasets()
    man = json.loads(_manifest_path(cache).read_text(encoding="utf-8"))
    folds = _folds(ds)
    data = {n: np.load(cache / "arbitro" / f"{n}_rasgos.npz") for f in folds.values() for n in f}
    res = {"date": datetime.now().isoformat(timespec="seconds"), "commit": rb.git_state(), "config": "arbitro_lgbm",
           "config_values": {"band": BAND, "features": FEATURES, "lgb": LGB_PARAMS, "rounds": N_ROUNDS,
                             "train_cap": TRAIN_CAP, "threshold": threshold, "tau_m": tau, "k_cap": K_CAP, "nb_r": NB_R,
                             "folds": folds},
           "note": "Árbitro LightGBM, validación cruzada dejando un grupo fuera; se puntúa la tesela principal del pliegue.",
           "tiles": [], "importancias": {}}
    imp = np.zeros(len(FEATURES))
    for main, members in folds.items():
        train = [n for f, ms in folds.items() if f != main for n in ms]
        Xs, ys = [], []
        for n in train:
            sel = _train_sample(data[n]["y"], TRAIN_CAP)
            Xs.append(data[n]["X"][sel]); ys.append(data[n]["y"][sel])
        t0 = time.time()
        booster = lgb.train(LGB_PARAMS, lgb.Dataset(np.concatenate(Xs), np.concatenate(ys), feature_name=list(FEATURES)),
                            num_boost_round=N_ROUNDS)
        train_s = time.time() - t0
        imp += booster.feature_importance("gain") / booster.feature_importance("gain").sum()
        # Inferencia en la tesela principal: rasgos (ya medidos) + predicción
        d = data[main]
        meta = json.loads(str(d["meta"]))
        t0 = time.time()
        p = booster.predict(d["X"], num_threads=0)
        pred_s = time.time() - t0
        las = laspy.read(str(resolve(man[main]["actual"])))
        cls = np.asarray(las.classification).copy()
        idx = d["idx"]
        was_ground = cls[idx] == 2
        to_ground = p >= threshold
        if tau is not None:   # τ: solo se promueve lo que está cerca de la envolvente
            h_env = d["X"][:, FEATURES.index("h_env")]
            to_ground &= was_ground | (h_env <= tau)
        cls[idx] = np.where(to_ground, 2, np.where(was_ground, 1, cls[idx]))
        las.classification = cls
        out = cache / "arbitro" / f"{main}_arbitro.laz"
        las.write(str(out))
        dtm = s.create_surface(str(out), kind="dtm", resolution=1.0)
        ref_dtm = cache / rb.REF_DTM.format(main)
        row = {"tile": main, "holdout": False, "seconds": round(train_s + pred_s, 1),
               "timings": {"train_s": round(train_s, 1), "features_s": round(meta["feature_s"], 1), "predict_s": round(pred_s, 1),
                           "inferencia_total_s": round(meta["feature_s"] + pred_s, 1)},
               "refine": man[main].get("refine"), "ceiling_pct": meta["ceiling_pct"], "train_tiles": train,
               **rb.score(Path(tiles[main]["reference_cloud"]), ref_dtm, out, Path(dtm["output"])),
               "outputs": {"cloud": portable(out), "dtm": portable(dtm["output"]), "ref_dtm": portable(ref_dtm)}}
        _disagreement(main, tiles[main], out, cache)
        res["tiles"].append(row)
        c = row["classification"]
        print(f"{main}: tipo I {c['tipo_I_pct']} tipo II {c['tipo_II_pct']} kappa {c['kappa']} | "
              f"entrenamiento {train_s:.0f} s, inferencia {meta['feature_s'] + pred_s:.0f} s", flush=True)
    res["importancias"] = {k: round(float(v) / len(folds), 4) for k, v in sorted(zip(FEATURES, imp), key=lambda t: -t[1])}
    print("importancias (ganancia media):", res["importancias"])
    out = BENCH / "results" / f"{datetime.now():%Y%m%d_%H%M%S}_arbitro_lgbm.json"
    out.write_text(json.dumps(res, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print("resultado:", out)


def _model_paths(cache: Path) -> tuple[Path, Path]:
    return cache / "arbitro" / "modelo_final.txt", cache / "arbitro" / "modelo_final.json"


def freeze() -> None:
    """Modelo FINAL congelado para la prueba independiente 3 (DT, 2026-10-20): entrenado con las 10 teselas de
    los pliegues (calibración + entrenamiento ya usadas; NUNCA con 324-4611), mismos hiperparámetros y τ."""
    import hashlib

    import lightgbm as lgb
    ds, tiles, cache = _datasets()
    names = [n for f in _folds(ds).values() for n in f]
    assert "324-4611" not in names
    Xs, ys, dens = [], [], {}
    for n in names:
        d = np.load(cache / "arbitro" / f"{n}_rasgos.npz")
        sel = _train_sample(d["y"], TRAIN_CAP)
        Xs.append(d["X"][sel]); ys.append(d["y"][sel])
        qi = s.eng.quickinfo(Path(tiles[n]["reference_cloud"]))
        b = qi["bounds"]
        dens[n] = round(qi["num_points"] / ((b["maxx"] - b["minx"]) * (b["maxy"] - b["miny"])), 2)
    booster = lgb.train(LGB_PARAMS, lgb.Dataset(np.concatenate(Xs), np.concatenate(ys), feature_name=list(FEATURES)),
                        num_boost_round=N_ROUNDS)
    mtxt, mjson = _model_paths(cache)
    booster.save_model(str(mtxt))
    sha = hashlib.sha256(mtxt.read_bytes()).hexdigest()
    meta = {"date": datetime.now().isoformat(timespec="seconds"), "commit": rb.git_state(), "sha256": sha,
            "train_tiles": names, "features": FEATURES, "lgb": LGB_PARAMS, "rounds": N_ROUNDS, "train_cap": TRAIN_CAP,
            "tau_m": TAU_M, "threshold": 0.5, "band": BAND, "densidad_entrenamiento_pts_m2": dens,
            "rango_densidad_pts_m2": [min(dens.values()), max(dens.values())],
            "licencia_datos": ("Obra derivada de PNOA-LiDAR (CNIG/IGN, 3.a cobertura: Cataluña 2021-2022 y Aragón 2023), "
                               "licencia compatible CC-BY 4.0 (Orden FOM/2807/2015), www.scne.es. Pendiente de confirmar "
                               "con consulta@cnig.es la atribución exigida para modelos entrenados."),
            "nota": "Hereda el criterio de etiquetado del CNIG. No aplica a DJI (fuera de dominio)."}
    mjson.write_text(json.dumps(meta, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print(f"modelo congelado: {mtxt} | SHA256 {sha} | densidad de entrenamiento {meta['rango_densidad_pts_m2']} pts/m2")


def _apply_model(booster, d, actual_cloud: Path, out: Path, threshold: float = 0.5, tau: float | None = TAU_M) -> dict:
    import laspy
    t0 = time.time()
    p = booster.predict(d["X"], num_threads=0)
    pred_s = time.time() - t0
    las = laspy.read(str(actual_cloud))
    cls = np.asarray(las.classification).copy()
    idx = d["idx"]
    was_ground = cls[idx] == 2
    to_ground = p >= threshold
    if tau is not None:
        to_ground &= was_ground | (d["X"][:, FEATURES.index("h_env")] <= tau)
    cls[idx] = np.where(to_ground, 2, np.where(was_ground, 1, cls[idx]))
    las.classification = cls
    las.write(str(out))
    return {"predict_s": round(pred_s, 1)}


def _interp_same_cells(tv1: dict, tv2: dict, ref_dtm: Path):
    import rasterio
    from topo_mcp import lasio, quality
    with rasterio.open(resolve(tv1["outputs"]["dtm"])) as A, rasterio.open(resolve(tv2["outputs"]["dtm"])) as B, \
            rasterio.open(ref_dtm) as R:
        za, zb = A.read(1).astype(float), B.read(1).astype(float); T = A.transform
        zr = R.read(1, window=rasterio.windows.from_bounds(*A.bounds, transform=R.transform), boundless=True,
                    fill_value=-9999).astype(float)
    h, w = za.shape
    g = lasio.read(resolve(tv1["outputs"]["cloud"]))
    meas = quality.bin_grids(g[g["Classification"] == 2], T, w, h)["ground"] > 0
    inner = np.zeros_like(meas); inner[25:h - 25, 25:w - 25] = True
    ic = (za != -9999) & (zb != -9999) & (zr != -9999) & inner & ~meas
    p95 = lambda v: round(float(np.percentile(np.abs(v), 95)), 4)  # noqa: E731
    return p95(za[ic] - zr[ic]), p95(zb[ic] - zr[ic]), int(ic.sum())


def _steep_tI(t: dict):
    pp = t["classification"]["por_pendiente"]; num = den = 0.0
    for k in ("pendiente_100_150", "pendiente_150_mas"):
        if k in pp:
            num += pp[k]["tipo_I_pct"] * pp[k]["ref_ground_pts"]; den += pp[k]["ref_ground_pts"]
    return round(num / den, 2) if den else None


def prueba3() -> None:
    """Prueba independiente 3 (324-4611), UNA sola corrida: V1 = actual, V2 = árbitro (modelo congelado, modo
    calidad), V1-ag y V2-ag informativas. Criterios a-f declarados por la DT el 2026-10-20."""
    import hashlib

    import lightgbm as lgb
    from compare_configs import row as crow
    ds = rb.load_datasets(holdout=True)
    tile = next(t for t in ds["tiles"] if t["name"] == "324-4611")
    cache = Path(ds.get("cache_dir", BENCH / "cache"))
    mtxt, mjson = _model_paths(cache)
    meta = json.loads(mjson.read_text(encoding="utf-8"))
    sha = hashlib.sha256(mtxt.read_bytes()).hexdigest()
    if sha != meta["sha256"]:
        raise SystemExit("El modelo no coincide con el SHA256 congelado.")
    configs = json.loads((BENCH / "configs.json").read_text(encoding="utf-8"))
    res = {"date": datetime.now().isoformat(timespec="seconds"), "commit": rb.git_state(), "tile": "324-4611",
           "modelo_sha256": sha, "variantes": {}}
    print("== V1 (actual)", flush=True)
    v1 = rb.run_tile({**tile, "holdout": True}, configs["actual"], cache)
    print("== V1-ag", flush=True)
    v1ag = rb.run_tile({**tile, "holdout": True}, configs["actual_con_above_ground"], cache)
    print("== V2 (árbitro, modo calidad)", flush=True)
    noise = _noise_cloud(tile, cache)
    t0 = time.time()
    smrf = s.classify_ground(str(noise), **CFG_SMRF["ground"])["output"]
    f = tile_features("324-4611", {"actual": v1["outputs"]["cloud"], "smrf": portable(smrf)}, tile)
    booster = lgb.Booster(model_file=str(mtxt))
    out = cache / "arbitro" / "324-4611_arbitro.laz"
    ap = _apply_model(booster, f, resolve(v1["outputs"]["cloud"]), out)
    inf_s = time.time() - t0
    ref_dtm = cache / rb.REF_DTM.format("324-4611")
    src = Path(tile["reference_cloud"])
    dtm = s.create_surface(str(out), kind="dtm", resolution=1.0)["output"]
    v2 = {"tile": "324-4611", "holdout": True,
          "timings": {"inferencia_total_s": round(inf_s, 1), "features_s": round(f["feature_s"], 1), **ap},
          "ceiling_pct": f["ceiling_pct"], **rb.score(src, ref_dtm, out, Path(dtm)),
          "outputs": {"cloud": portable(out), "dtm": portable(dtm), "ref_dtm": portable(ref_dtm)}}
    print("== V2-ag", flush=True)
    ag = s.classify_above_ground(str(out))["output"]
    dtm_ag = s.create_surface(ag, kind="dtm", resolution=1.0)["output"]
    v2ag = {"tile": "324-4611", "holdout": True, **rb.score(src, ref_dtm, Path(ag), Path(dtm_ag)),
            "outputs": {"cloud": portable(ag), "dtm": portable(dtm_ag), "ref_dtm": portable(ref_dtm)}}
    res["variantes"] = {"V1": v1, "V1-ag": v1ag, "V2": v2, "V2-ag": v2ag}
    a, b = crow(v1), crow(v2)
    i1, i2, ncells = _interp_same_cells(v1, v2, ref_dtm)
    c6 = lambda t: t["classification"]["pct_marked_ground_by_ref_class"].get(6, 0.0)  # noqa: E731
    lim = 1.05 * a["veto"] + 20 * 1.0
    crit = {"a_veto": {"V1": a["veto"], "V2": b["veto"], "limite": round(lim, 1), "ok": b["veto"] <= lim},
            "b_kappa": {"V1": a["kappa"], "V2": b["kappa"], "ok": b["kappa"] >= a["kappa"] + 0.03},
            "c_tipos": {"tI": [a["tI"], b["tI"]], "tII": [a["tII"], b["tII"]],
                        "ok": b["tI"] <= a["tI"] - 3 and b["tII"] <= a["tII"] + 0.5},
            "d_tI_pendiente_100_mas": {"V1": _steep_tI(v1), "V2": _steep_tI(v2), "ok": _steep_tI(v2) <= _steep_tI(v1) + 2},
            "e_mdt": {"medidas_p95": [a["med_p95"], b["med_p95"]], "interpoladas_mismas_celdas_p95": [i1, i2],
                      "celdas_interpoladas": ncells, "ok": b["med_p95"] <= a["med_p95"] + 0.005 and i2 <= i1 + 0.01},
            "f_clase6_como_suelo_pct": {"V1": c6(v1), "V2": c6(v2), "ok": c6(v2) <= c6(v1) + 0.2},
            "tiempo_inferencia_s": v2["timings"]["inferencia_total_s"], "techo_pct": f["ceiling_pct"]}
    crit["CUMPLE_TODO"] = all(v["ok"] for v in crit.values() if isinstance(v, dict) and "ok" in v)
    res["criterios"] = crit
    outj = BENCH / "results" / f"{datetime.now():%Y%m%d_%H%M%S}_prueba3_324-4611.json"
    outj.write_text(json.dumps(res, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps(crit, indent=1, ensure_ascii=False, default=str))
    print("resultado:", outj)


def _disagreement(name: str, tile: dict, ours: Path, cache: Path, cell: float = 5.0) -> None:
    """Mapa de desacuerdo con el CNIG (GeoTIFF de 5 m): % de puntos de suelo de uno y no del otro."""
    import rasterio
    from rasterio.transform import from_origin
    rc, rxy = rb._sorted_classes(Path(tile["reference_cloud"]))
    oc, oxy = rb._sorted_classes(ours)
    valid = np.isin(rc, rb.REF_GROUND + rb.REF_NONGROUND)
    x0, y0 = np.floor(oxy[:, 0].min() / cell) * cell, np.ceil(oxy[:, 1].max() / cell) * cell
    w = int(np.ceil((oxy[:, 0].max() - x0) / cell)); h = int(np.ceil((y0 - oxy[:, 1].min()) / cell))
    col = np.clip(((oxy[:, 0] - x0) / cell).astype(int), 0, w - 1); row = np.clip(((y0 - oxy[:, 1]) / cell).astype(int), 0, h - 1)
    bands = []
    for m in ((rc == 2) & (oc != 2) & valid, (rc != 2) & (oc == 2) & valid):
        num = np.bincount(row[m] * w + col[m], minlength=h * w); den = np.bincount(row[valid] * w + col[valid], minlength=h * w)
        bands.append(np.where(den > 0, 100 * num / np.maximum(den, 1), np.nan).reshape(h, w).astype(np.float32))
    crs = s.eng.srs_of_cloud(ours)
    with rasterio.open(cache / "arbitro" / f"{name}_desacuerdo.tif", "w", driver="GTiff", width=w, height=h, count=2,
                       dtype="float32", nodata=np.nan, crs=crs.to_wkt() if crs else None,
                       transform=from_origin(x0, y0, cell, cell)) as dst:
        dst.write(np.stack(bands))
        dst.set_band_description(1, "tipo I: suelo CNIG no marcado (%)")
        dst.set_band_description(2, "tipo II: marcado suelo y no lo es para el CNIG (%)")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["prepare", "features", "ceiling", "cv", "freeze", "prueba3"])
    ap.add_argument("--tiles", nargs="*")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    if a.step == "prepare":
        prepare(a.tiles, a.force)
    elif a.step == "features":
        features(a.tiles, a.force)
    elif a.step == "ceiling":
        ceiling()
    elif a.step == "freeze":
        freeze()
    elif a.step == "prueba3":
        prueba3()
    else:
        cv()


if __name__ == "__main__":
    main()
