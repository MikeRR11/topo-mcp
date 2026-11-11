"""Exactitud vertical absoluta de un MDT contra puntos de chequeo (ASPRS, 2.ª ed., v1.0.0, 2023).

Referencias verificadas en el texto oficial («ASPRS Positional Accuracy Standards for Digital Geospatial
Data», Edition 2, Version 1.0.0, febrero de 2023):
- §7.2: el error medio debería ser < 25 % del RMSE objetivo (si no, investigar e informarlo); un error
  > 3 × el RMSE objetivo es un error grosero (blunder): se investiga, se explica y se corrige; no se
  descarta sin investigar, y su eliminación se informa en los metadatos.
- §7.4: NVA (terreno abierto) con aprobación o rechazo; VVA (vegetación) «tal como resulta».
- §7.11.4: exactitud vertical del producto a partir de sus dos componentes:
  RMSEV = √(RMSEV1² + RMSEV2²), con RMSEV1 el ajuste a los puntos y RMSEV2 el error del levantamiento.
- §7.12: puntos de chequeo al menos dos veces más exactos que el producto; los verticales, en terreno
  abierto con pendiente ≤ 10 % (5,71°), lejos de cambios bruscos de cota. Es un requisito de DISEÑO
  del levantamiento: lo decide el topógrafo (columna fuera_de_norma del CSV), no el MDT evaluado. La
  pendiente medida en NUESTRO MDT solo da un aviso y una estadística secundaria informativa: excluir
  por ella sería optimista, porque un artefacto del MDT crea pendiente justo donde está el error.
- §7.13: NVA y VVA, cada una con al menos 30 puntos; con menos, la frase especial de la §7.15.1.
- §7.15.1: frases de informe (se reproducen LITERALMENTE, en inglés, con su notación RMSEZ).

Es la única herramienta del proyecto que mide EXACTITUD (frente a puntos GNSS independientes); el
arnés bench/ mide concordancia con otra clasificación.
"""

from __future__ import annotations

import csv
import math
from pathlib import Path
from typing import Any

import numpy as np

from .workspace import ToolError

SLOPE_MAX_PCT = 10.0          # §7.12
SLOPE_RADIUS_M = 5.0          # pendiente del aviso: plano ajustado a las celdas del MDT en este radio
BIAS_FRACTION = 0.25          # §7.2
BLUNDER_FACTOR = 3.0          # §7.2
MIN_POINTS = 30               # §7.13
CHECKPOINT_ACCURACY_RATIO = 2.0   # §7.12: al menos dos veces más exactos que el producto

STATEMENT_NVA_VVA = (
    "This data set was tested to meet ASPRS Positional Accuracy Standards for Digital Geospatial Data, "
    "2nd Edition (2023) for a {x} (cm) RMSEZ Vertical Accuracy Class. NVA accuracy was found to be "
    "RMSEZ = {nva} (cm). VVA accuracy was found to be RMSEZ = {vva} (cm).")
STATEMENT_FEW = (
    "This data set was tested as required by ASPRS Positional Accuracy Standards for Digital Geospatial "
    "Data, 2nd Edition (2023). Although the standard calls for a minimum of thirty (30) checkpoints, this "
    "test was performed using ONLY {n} checkpoints. This data set was produced to meet a {x}(cm) RMSEZ "
    "horizontal positional accuracy class. The tested horizontal positional accuracy was found to be "
    "RMSEZ = {v}(cm) using the reduced number of checkpoints.")
STATEMENT_NOTE = ("Plantillas literales de la §7.15.1 (ASPRS 2.ª ed., v1.0.0): el original usa la notación "
                  "RMSEZ en las frases y RMSEV en la §7.11.4, y la plantilla vertical para menos de 30 puntos "
                  "dice «horizontal» [sic]; se reproduce tal cual.")

_ALIASES = {
    "id": ("id", "punto", "nombre", "name", "pt", "point"),
    "x": ("x", "e", "este", "easting", "east"),
    "y": ("y", "n", "norte", "northing", "north"),
    "z": ("z", "h", "cota", "elev", "elevacion", "elevation", "altura"),
    "sigma_z": ("sigma_z", "sz", "sigma", "std_z"),
    "cover": ("cobertura", "cover", "coverage", "tipo", "landcover", "clase"),
    "out_of_norm": ("fuera_de_norma", "fuera_norma", "out_of_norm", "no_norma"),
}
_TRUE = {"1", "si", "sí", "s", "true", "verdadero", "x", "yes", "y"}


def read_checkpoints(path: Path) -> list[dict[str, Any]]:
    """CSV de puntos de chequeo. Columnas (nombres alternativos aceptados): id, X/E, Y/N, Z,
    sigma_z (opcional), cobertura (NVA o VVA) y fuera_de_norma (opcional: el topógrafo marca los puntos
que no cumplen la §7.12; salen de la estadística principal y quedan en el informe)."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        sample = f.read(4096); f.seek(0)
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t") if sample else csv.excel
        rows = list(csv.DictReader(f, dialect=dialect))
    if not rows:
        raise ToolError(f"{path.name}: no hay puntos.")
    cols = {c.strip().lower(): c for c in rows[0].keys()}
    pick = {}
    for key, names in _ALIASES.items():
        hit = next((cols[n] for n in names if n in cols), None)
        if hit is None and key not in ("sigma_z", "out_of_norm"):
            raise ToolError(f"{path.name}: falta la columna «{key}» (acepta: {', '.join(names)}).")
        pick[key] = hit
    pts = []
    for i, r in enumerate(rows, 1):
        cover = str(r[pick["cover"]]).strip().upper()
        if cover not in ("NVA", "VVA"):
            raise ToolError(f"{path.name}, fila {i}: cobertura «{cover}»; debe ser NVA (terreno abierto) o VVA (vegetación).")
        try:
            pts.append({"id": str(r[pick["id"]]).strip(), "x": float(r[pick["x"]]), "y": float(r[pick["y"]]),
                        "z": float(r[pick["z"]]), "cover": cover,
                        "sigma_z": float(r[pick["sigma_z"]]) if pick["sigma_z"] and str(r[pick["sigma_z"]]).strip() else None,
                        "fuera_de_norma": bool(pick["out_of_norm"]) and str(r[pick["out_of_norm"]]).strip().lower() in _TRUE})
        except ValueError as e:
            raise ToolError(f"{path.name}, fila {i}: valor no numérico ({e}).") from e
    ids = [p["id"] for p in pts]
    if len(set(ids)) != len(ids):
        raise ToolError(f"{path.name}: hay identificadores repetidos.")
    return pts


def transform_points(pts: list[dict], src_crs: Any, dst_crs: Any) -> dict[str, Any]:
    """Lleva los puntos al CRS del MDT. Ambos deben ser 3D (compuesto o vertical declarado): nunca se
    supone el tipo de altura. Sin la rejilla necesaria (operación «ballpark», H17), ToolError."""
    from pyproj import CRS, Transformer

    from . import vertical
    src, dst = CRS.from_user_input(src_crs), CRS.from_user_input(dst_crs)
    for name, c in (("puntos de chequeo", src), ("MDT", dst)):
        if vertical.vertical_kind(c) == vertical.UNKNOWN:
            raise ToolError(
                f"El CRS de los {name} ({c.name}) no declara el tipo de altura. Declara un CRS compuesto "
                "horizontal + vertical (p. ej. EPSG:9377+11513 para MAGNA-SIRGAS 2018 / Origen Nacional + "
                "COLGVD2023) o un CRS 3D si las alturas son elipsoidales. Nunca se supone.")
    info = {"src": src.name, "dst": dst.name, "transformed": False}
    if src == dst:
        return info
    chk = vertical.check_transform(src, dst, points=[(p["id"], p["x"], p["y"]) for p in pts])   # H62 paso 2
    t = Transformer.from_crs(src, dst, always_xy=True)
    xs, ys, zs = t.transform([p["x"] for p in pts], [p["y"] for p in pts], [p["z"] for p in pts])
    for p, x, y, z in zip(pts, xs, ys, zs):
        p["x_src"], p["y_src"], p["z_src"] = p["x"], p["y"], p["z"]
        p["x"], p["y"], p["z"] = float(x), float(y), float(z)
    info.update(transformed=True, pipeline=t.definition, description=t.description, **chk)
    return info


def _bilinear(grid: np.ndarray, T, x: float, y: float) -> float:
    c = (x - T.c) / T.a - 0.5
    r = (y - T.f) / T.e - 0.5
    h, w = grid.shape
    c0, r0 = int(np.floor(c)), int(np.floor(r))
    if not (0 <= c0 < w - 1 and 0 <= r0 < h - 1):
        cc, rr = int(np.floor((x - T.c) / T.a)), int(np.floor((y - T.f) / T.e))
        return float(grid[rr, cc]) if 0 <= rr < h and 0 <= cc < w else float("nan")
    fc, fr = c - c0, r - r0
    v = grid[r0:r0 + 2, c0:c0 + 2]
    if not np.isfinite(v).all():   # celda más cercana si algún vecino no tiene dato
        cc, rr = int(np.floor((x - T.c) / T.a)), int(np.floor((y - T.f) / T.e))
        return float(grid[rr, cc])
    return float(v[0, 0] * (1 - fc) * (1 - fr) + v[0, 1] * fc * (1 - fr) + v[1, 0] * (1 - fc) * fr + v[1, 1] * fc * fr)


def _plane_slope_pct(z: np.ndarray, T, x: float, y: float, radius: float) -> float:
    """Pendiente (%) del plano ajustado por mínimos cuadrados a las celdas con dato en un radio."""
    res = abs(T.a)
    k = int(np.ceil(radius / res))
    cc, rr = int(np.floor((x - T.c) / T.a)), int(np.floor((y - T.f) / T.e))
    h, w = z.shape
    r0, r1, c0, c1 = max(rr - k, 0), min(rr + k + 1, h), max(cc - k, 0), min(cc + k + 1, w)
    if r0 >= r1 or c0 >= c1:
        return float("nan")
    rows, cols = np.mgrid[r0:r1, c0:c1]
    dx = T.c + (cols + 0.5) * T.a - x
    dy = T.f + (rows + 0.5) * T.e - y
    win = z[r0:r1, c0:c1]
    m = np.isfinite(win) & (dx ** 2 + dy ** 2 <= radius ** 2)
    if m.sum() < 3:
        return float("nan")
    A = np.c_[np.ones(m.sum()), dx[m], dy[m]]
    coef, *_ = np.linalg.lstsq(A, win[m], rcond=None)
    return float(np.hypot(coef[1], coef[2]) * 100.0)


def sample_dtm(pts: list[dict], dtm: Path, confidence: Path | None) -> None:
    """Cota del MDT (bilineal, H16), pendiente local (%), y estado de la celda: medida, interpolada,
    tin_inestable o sin dato (desconocido sin *_confianza.tif)."""
    import rasterio
    with rasterio.open(dtm) as ds:
        z = ds.read(1).astype(float); T = ds.transform; nod = ds.nodata
    z[(z == nod) | ~np.isfinite(z)] = np.nan
    dist = unst = None
    if confidence is not None:
        with rasterio.open(confidence) as ds:
            if ds.transform != T or ds.shape != z.shape:
                raise ToolError("El ráster de confianza no tiene la misma rejilla que el MDT.")
            dist = ds.read(1).astype(float)
            unst = ds.read(2) if ds.count >= 2 else None
    h, w = z.shape
    for p in pts:
        p["z_dtm"] = _bilinear(z, T, p["x"], p["y"])
        p["slope_pct"] = _plane_slope_pct(z, T, p["x"], p["y"], SLOPE_RADIUS_M)
        cc, rr = int(np.floor((p["x"] - T.c) / T.a)), int(np.floor((p["y"] - T.f) / T.e))
        inside = 0 <= rr < h and 0 <= cc < w
        if not inside or not np.isfinite(p["z_dtm"]):
            p["cell"] = "sin_dato"
        elif dist is None:
            p["cell"] = "desconocido"
        elif unst is not None and unst[rr, cc] == 1:
            p["cell"] = "tin_inestable"
        else:
            p["cell"] = "medida" if dist[rr, cc] == 0 else "interpolada"
        p["error_m"] = p["z_dtm"] - p["z"] if np.isfinite(p["z_dtm"]) else float("nan")   # producto − chequeo
        p["aviso_pendiente"] = bool(np.isfinite(p["slope_pct"]) and p["slope_pct"] > SLOPE_MAX_PCT)


UNKNOWN_RMSEV2 = "desconocido"


def _stats(e: np.ndarray, rmsev2_m: float | None) -> dict[str, Any]:
    """rmsev2_m None = RMSEV2 declarado desconocido: solo RMSEV1 (RMSEV no se calcula)."""
    if e.size == 0:
        return {"n": 0}
    rmse1 = float(np.sqrt(np.mean(e ** 2)))
    med = float(np.median(e))
    sd = float(np.std(e, ddof=1)) if e.size > 1 else 0.0
    m3 = float(np.mean((e - e.mean()) ** 3)); m2 = float(np.mean((e - e.mean()) ** 2))
    m4 = float(np.mean((e - e.mean()) ** 4))
    return {"n": int(e.size), "error_medio_cm": round(100 * float(e.mean()), 2), "desv_tipica_cm": round(100 * sd, 2),
            "mediana_cm": round(100 * med, 2), "RMSEV1_cm": round(100 * rmse1, 2),
            "RMSEV_cm": round(100 * math.sqrt(rmse1 ** 2 + rmsev2_m ** 2), 2) if rmsev2_m is not None else None,
            "nmad_cm": round(100 * 1.4826 * float(np.median(np.abs(e - med))), 2),
            "p95_abs_cm": round(100 * float(np.percentile(np.abs(e), 95)), 2),
            "asimetria": round(m3 / m2 ** 1.5, 3) if m2 > 0 else None,
            "curtosis_exceso": round(m4 / m2 ** 2 - 3, 3) if m2 > 0 else None}


def evaluate(pts: list[dict], class_cm: float, rmsev2_cm: float | str | None,
             exclude: dict[str, str] | None = None) -> dict[str, Any]:
    """Estadística ASPRS. exclude: {id: motivo}; el motivo es obligatorio y queda en el informe.
    rmsev2_cm: obligatorio. Solo si se declara explícitamente "desconocido" se informa RMSEV1, la NVA queda
    «no certificable» y no se emite la frase de cumplimiento (nunca se supone un valor)."""
    if rmsev2_cm is None:
        raise ToolError("Falta rmsev2_cm: el RMSE vertical del levantamiento de los puntos de chequeo (§7.11.4). "
                        "Lo da el informe del topógrafo (p. ej. 2 cm en RTK); sin él no se puede calcular RMSEV. "
                        f"Si de verdad no consta, decláralo explícitamente con rmsev2_cm=\"{UNKNOWN_RMSEV2}\": se "
                        "informará solo RMSEV1 y el resultado no será certificable.")
    unknown_v2 = isinstance(rmsev2_cm, str)
    if unknown_v2 and rmsev2_cm.strip().lower() != UNKNOWN_RMSEV2:
        raise ToolError(f"rmsev2_cm debe ser un número en cm o \"{UNKNOWN_RMSEV2}\" (declarado explícitamente).")
    if class_cm is None or class_cm <= 0:
        raise ToolError("Indica la clase de exactitud vertical objetivo en cm (p. ej. 10).")
    exclude = exclude or {}
    for k, v in exclude.items():
        if not str(v).strip():
            raise ToolError(f"Exclusión del punto {k}: el motivo es obligatorio (§7.2: no se descarta sin investigar).")
    unknown = sorted(set(exclude) - {p["id"] for p in pts})
    if unknown:
        raise ToolError(f"exclude_ids con puntos que no están en el CSV: {unknown}")
    X, V2 = class_cm / 100.0, (None if unknown_v2 else float(rmsev2_cm) / 100.0)
    for p in pts:
        p["excluido"] = exclude.get(p["id"])
        p["grosero"] = bool(np.isfinite(p["error_m"]) and abs(p["error_m"]) > BLUNDER_FACTOR * X)
    warnings = []
    if unknown_v2:
        warnings.append("RMSEV2 declarado DESCONOCIDO: solo se informa RMSEV1 (ajuste del MDT a los puntos); sin el "
                        "error del levantamiento no hay RMSEV (§7.11.4) y el resultado no es certificable.")
    elif V2 > X / CHECKPOINT_ACCURACY_RATIO:
        warnings.append(f"§7.12: los puntos de chequeo deben ser al menos dos veces más exactos que el producto "
                        f"(RMSEV2 = {rmsev2_cm} cm > {class_cm / CHECKPOINT_ACCURACY_RATIO:g} cm).")
    out: dict[str, Any] = {"clase_cm": class_cm, "RMSEV2_cm": UNKNOWN_RMSEV2 if unknown_v2 else rmsev2_cm, "avisos": warnings}
    for cover in ("NVA", "VVA"):
        sel = [p for p in pts if p["cover"] == cover]
        # Principal: todos los puntos del levantamiento, salvo los que el topógrafo marca (§7.12) o excluye
        ok = [p for p in sel if np.isfinite(p["error_m"]) and not p["excluido"] and not p["fuera_de_norma"]]
        e = np.array([p["error_m"] for p in ok])
        st = _stats(e, V2)
        blunders = [{"id": p["id"], "error_cm": round(100 * p["error_m"], 2)} for p in ok if p["grosero"]]
        steep = [p for p in ok if p["aviso_pendiente"]]
        flat = [p for p in ok if not p["aviso_pendiente"]]
        block = {"puntos_en_csv": len(sel), "usados": st, "groseros": blunders,
                 "fuera_de_norma_topografo": [p["id"] for p in sel if p["fuera_de_norma"]],
                 "aviso_pendiente_mdt": [{"id": p["id"], "pendiente_pct": round(p["slope_pct"], 1),
                                          "error_cm": round(100 * p["error_m"], 2)} for p in steep],
                 "secundaria_informativa": {
                     "rotulo": ("informativa, excluye puntos con pendiente > 10 % según el MDT evaluado "
                                f"(plano en {SLOPE_RADIUS_M:g} m); NO decide el veredicto"),
                     **_stats(np.array([p["error_m"] for p in flat]), V2)},
                 "sin_dato": [p["id"] for p in sel if not np.isfinite(p["error_m"])],
                 "excluidos": [{"id": p["id"], "motivo": p["excluido"]} for p in sel if p["excluido"]],
                 "por_celda": {c: _stats(np.array([p["error_m"] for p in ok if p["cell"] == c]), V2)
                               for c in ("medida", "interpolada", "tin_inestable", "desconocido")
                               if any(p["cell"] == c for p in ok)}}
        if st.get("n"):
            if abs(st["error_medio_cm"]) >= BIAS_FRACTION * class_cm:
                warnings.append(f"§7.2 ({cover}): error medio {st['error_medio_cm']} cm ≥ 25 % de la clase "
                                f"({BIAS_FRACTION * class_cm:g} cm): sesgo que hay que investigar e informar.")
            if st["n"] < MIN_POINTS:
                warnings.append(f"§7.13 ({cover}): {st['n']} puntos < 30: se usa la frase especial de la §7.15.1.")
        if steep:
            warnings.append(f"§7.12 ({cover}): {len(steep)} puntos con pendiente > 10 % según el MDT evaluado "
                            f"(plano en {SLOPE_RADIUS_M:g} m). Siguen en la estadística principal: la §7.12 la decide el "
                            "topógrafo (columna fuera_de_norma).")
            me_s = float(np.mean(np.abs([p["error_m"] for p in steep])))
            me_f = float(np.mean(np.abs([p["error_m"] for p in flat]))) if flat else float("nan")
            if np.isfinite(me_f) and me_s > me_f:
                warnings.append(f"({cover}) los puntos con aviso de pendiente tienen |e| medio {100 * me_s:.1f} cm frente a "
                                f"{100 * me_f:.1f} cm del resto: la pendiente puede ser un ERROR DEL MDT (pico, escalón de "
                                "clasificación), no del terreno. Revísalos antes de descartarlos.")
        if blunders:
            warnings.append(f"§7.2 ({cover}): {len(blunders)} errores groseros (> {BLUNDER_FACTOR:g} × {class_cm} cm). "
                            "Se LISTAN, no se eliminan: hay que investigarlos; para excluirlos, exclude_ids con motivo.")
        if cover == "NVA" and st.get("n"):
            if unknown_v2:
                block["veredicto"] = "no certificable (RMSEV2 desconocido)"
            elif blunders:
                block["veredicto"] = "PENDIENTE: hay errores groseros sin investigar (§7.2)"
            else:
                block["veredicto"] = "APROBADO" if st["RMSEV_cm"] <= class_cm else "RECHAZADO"
        elif cover == "VVA" and st.get("n"):
            block["veredicto"] = "tal como resulta (§7.4: la VVA no se aprueba ni se rechaza)"
        out[cover] = block
    out["frase_informe"] = statement(out)
    out["nota_frases"] = STATEMENT_NOTE
    return out


def statement(res: dict) -> str | None:
    """Frase de la §7.15.1 con los valores (solo si la NVA está APROBADA)."""
    nva, vva = res.get("NVA", {}), res.get("VVA", {})
    n = nva.get("usados", {}).get("n", 0)
    if not n or nva.get("veredicto") != "APROBADO":
        return None
    x = f"{res['clase_cm']:g}"
    v_nva = f"{nva['usados']['RMSEV_cm']:.1f}"
    v_vva = f"{vva['usados']['RMSEV_cm']:.1f}" if vva.get("usados", {}).get("n") else "__"
    n_vva = vva.get("usados", {}).get("n", 0)
    if n >= MIN_POINTS and (n_vva >= MIN_POINTS or n_vva == 0):
        return STATEMENT_NVA_VVA.format(x=x, nva=v_nva, vva=v_vva)
    return STATEMENT_FEW.format(n=n, x=x, v=v_nva)


def write_outputs(pts: list[dict], res: dict, base: Path) -> dict[str, str]:
    import json
    csv_p, json_p, txt_p = base.with_suffix(".csv"), base.with_suffix(".json"), base.with_suffix(".txt")
    keys = ["id", "cover", "x", "y", "z", "z_dtm", "error_m", "slope_pct", "aviso_pendiente", "cell", "fuera_de_norma", "grosero",
            "excluido", "sigma_z", "x_src", "y_src", "z_src", "LAZz_m", "DEMz_m", "ExG"]
    with open(csv_p, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
        w.writeheader()
        for p in pts:
            w.writerow({k: (round(v, 4) if isinstance(v, float) else v) for k, v in p.items()})
    json_p.write_text(json.dumps(res, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    lines = ["INFORME DE EXACTITUD VERTICAL (ASPRS Positional Accuracy Standards, 2.ª ed., v1.0.0, 2023)", ""]
    if res.get("marco_vertical"):   # H62 paso 2: marco siempre declarado; H62: atribución con COLGVD2023
        from .vertical import frame_report_lines
        lines[1:1] = frame_report_lines(res["marco_vertical"], bool(res.get("modelo_alturas")))
    for cover in ("NVA", "VVA"):
        b = res.get(cover, {}); u = b.get("usados", {})
        if not u.get("n"):
            lines.append(f"{cover}: sin puntos usables ({b.get('puntos_en_csv', 0)} en el CSV)."); continue
        lines.append(f"{cover}: n = {u['n']}, RMSEV1 = {u['RMSEV1_cm']} cm, RMSEV = {u['RMSEV_cm'] if u['RMSEV_cm'] is not None else 'no calculable'} cm "
                     f"(RMSEV2 = {res['RMSEV2_cm']} cm), error medio = {u['error_medio_cm']} cm, "
                     f"desv. típica = {u['desv_tipica_cm']} cm -> {b.get('veredicto')}")
    lines += ["", "Avisos:"] + [f"- {a}" for a in res["avisos"]] if res["avisos"] else ["", "Avisos: ninguno."]
    lines += ["", "Frase de informe (§7.15.1):", res["frase_informe"] or
              "(no aplica: la NVA no está aprobada; no se puede declarar que cumple)", "", res["nota_frases"]]
    txt_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"csv": str(csv_p), "json": str(json_p), "informe": str(txt_p)}
