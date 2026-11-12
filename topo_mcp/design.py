"""H52 paso 2: rasante, sección típica, chaflanes, áreas de corte y relleno por sección y volumen por áreas extremas.

Convenciones (de la herramienta, no de una norma; la sección típica la da entera el usuario):
- Rasante = cota del eje de la corona, por abscisa. Entre PIV, pendiente recta; en un PIV con Lv > 0, curva vertical
  parabólica simétrica del PCV = PIV − Lv/2 al PTV = PIV + Lv/2: y(s) = z_PCV + g₁·(s − s_PCV) + (g₂ − g₁)/(2·Lv)·(s − s_PCV)².
- Corona de −b a +b con cota z_r − (bombeo/100)·|x| (bombeo hacia abajo, desde el eje hacia los bordes).
- Talud de cada lado elegido por el terreno EN EL BORDE de la corona: d = terreno − borde ≥ 0 es corte (sube Δx/m_c);
  si no, relleno (baja Δx/m_f). Taludes en H:V: Δz = Δx/m.
- Chaflán: la PRIMERA intersección del talud con el terreno hacia afuera del borde.
- Áreas: integral exacta de (terreno − diseño) entre los chaflanes, con el terreno lineal entre muestras, separada en
  su parte positiva (corte) y negativa (relleno), cortando en los cruces.
- Volumen entre secciones consecutivas: (A_i + A_{i+1})/2·Δs (áreas extremas), sin factores.
- Incertidumbre (H51): las áreas son lineales en las cotas de las muestras (chaflanes y cruces fijos: ahí el integrando
  vale 0). Peso de la muestra k en la sección i: ∫ φ_k sobre el corte (o el relleno), por Δs̄_i (la mitad de los tramos
  con volumen que tocan la sección); repartido en las celdas de su bilineal, da el ráster W de pesos.
- H52 paso 3 (se informan, no se comparan con ninguna norma; eso es H64): pendientes g en %, positivas en subida en el
  sentido del abscisado; A = g₂ − g₁ (A < 0 convexa o cresta, A > 0 cóncava o columpio); K = Lv/|A| en m por %;
  externa E = |A|·Lv/800 (m); punto alto o bajo en t = −g₁·Lv/(g₂ − g₁) desde el PCV, solo si hay parábola (Lv > 0 y
  A ≠ 0) y 0 ≤ t ≤ Lv. Tangentes de PTV a PCV. Pendiente del perfil = derivada analítica; en un PIV sin curva, la del
  tramo que empieza ahí.
"""
from __future__ import annotations

import csv
import math
from pathlib import Path
from typing import Any

import numpy as np

from .workspace import ToolError

TEMPLATE_KEYS = ("half_width_m", "crossfall_pct", "cut_slope_h", "fill_slope_h")
COVER_TOL_M = 1e-6
A_ZERO_PCT = 1e-9                     # |g₂ − g₁| por debajo (en %): sin cambio de pendiente (ruido de coma flotante)


# ------------------------------------------------------------------------------------------------- rasante

class GradeLine:
    """Rasante por PIV (abscisa, cota, Lv) con curvas verticales parabólicas simétricas."""

    def __init__(self, piv: np.ndarray):
        self.s, self.z, self.lv = piv[:, 0], piv[:, 1], piv[:, 2]
        self.g = np.diff(self.z) / np.diff(self.s)                    # pendiente de cada tangente

    def __call__(self, st) -> np.ndarray:
        st = np.atleast_1d(np.asarray(st, dtype=np.float64))
        k = np.clip(np.searchsorted(self.s, st, side="right") - 1, 0, len(self.g) - 1)
        y = self.z[k] + self.g[k] * (st - self.s[k])                  # tangentes
        for i in range(1, len(self.s) - 1):
            L = self.lv[i]
            if L <= 0:
                continue
            g1, g2 = self.g[i - 1], self.g[i]
            s0 = self.s[i] - L / 2
            m = (st >= s0) & (st <= self.s[i] + L / 2)
            if m.any():
                z0 = self.z[i] - g1 * L / 2
                t = st[m] - s0
                y[m] = z0 + g1 * t + (g2 - g1) / (2 * L) * t * t
        return y

    def slope(self, st) -> np.ndarray:
        """Pendiente de la rasante (fracción), derivada analítica: g en las tangentes y g₁ + (g₂ − g₁)·t/Lv en la curva.
        En un PIV sin curva, la del tramo que empieza ahí (side="right", como __call__)."""
        st = np.atleast_1d(np.asarray(st, dtype=np.float64))
        k = np.clip(np.searchsorted(self.s, st, side="right") - 1, 0, len(self.g) - 1)
        d = self.g[k].copy()
        for i in range(1, len(self.s) - 1):
            L = self.lv[i]
            if L <= 0:
                continue
            g1, g2 = self.g[i - 1], self.g[i]
            s0 = self.s[i] - L / 2
            m = (st >= s0) & (st <= self.s[i] + L / 2)
            if m.any():
                d[m] = g1 + (g2 - g1) * (st[m] - s0) / L
        return d

    def summary(self) -> list[dict[str, Any]]:
        out = []
        for i in range(len(self.s)):
            d: dict[str, Any] = {"abscisa_m": float(self.s[i]), "cota": float(self.z[i]), "lv_m": float(self.lv[i])}
            if 0 < i < len(self.s) - 1:
                d.update(g1_pct=float(100 * self.g[i - 1]), g2_pct=float(100 * self.g[i]))
                if self.lv[i] > 0:
                    d.update(pcv_m=float(self.s[i] - self.lv[i] / 2), ptv_m=float(self.s[i] + self.lv[i] / 2),
                             cota_en_piv=float(self(self.s[i])[0]))
                d.update(self.curve(i))                                # H52 paso 3
            out.append(d)
        return out

    def curve(self, i: int) -> dict[str, Any]:
        """H52 paso 3: A, tipo, K, externa, PCV/PTV y punto alto o bajo del PIV interior i (convenciones del módulo)."""
        g1, g2, L = float(self.g[i - 1]), float(self.g[i]), float(self.lv[i])
        a = 100 * (g2 - g1)
        zero = abs(a) < A_ZERO_PCT
        if zero:
            a, tipo, k = 0.0, "sin cambio de pendiente", None
        elif L <= 0:
            tipo, k = "quiebre sin curva vertical", 0.0
        else:
            tipo, k = ("convexa (cresta)" if a < 0 else "cóncava (columpio)"), L / abs(a)
        z_pcv = float(self.z[i]) - g1 * L / 2
        vertex = None
        if L > 0 and not zero:
            t = -g1 * L / (g2 - g1)
            if 0 <= t <= L:
                vertex = {"abscisa_m": float(self.s[i]) - L / 2 + t,
                          "cota": z_pcv + g1 * t + (g2 - g1) / (2 * L) * t * t}
        return {"a_pct": a, "tipo": tipo, "k_m_por_pct": k, "externa_m": abs(a) * L / 800,
                "cota_pcv": z_pcv, "cota_ptv": float(self.z[i]) + g2 * L / 2, "punto_alto_bajo": vertex}

    def tangents(self) -> list[dict[str, float]]:
        """H52 paso 3: tramos de pendiente constante, de PTV (o PIV sin curva, o inicio) a PCV (o PIV sin curva, o fin)."""
        out = []
        for k in range(len(self.g)):
            a, b = self.s[k] + self.lv[k] / 2, self.s[k + 1] - self.lv[k + 1] / 2
            out.append({"abscisa_inicio_m": float(a), "abscisa_fin_m": float(b), "longitud_m": float(b - a),
                        "pendiente_pct": float(100 * self.g[k]),
                        "cota_inicio": float(self.z[k] + self.g[k] * self.lv[k] / 2),
                        "cota_fin": float(self.z[k + 1] - self.g[k] * self.lv[k + 1] / 2)})
        return out


def load_grade(grade_line: Any, st_a: float, st_b: float) -> GradeLine:
    """PIV como lista [[abscisa, cota], …] o [[abscisa, cota, Lv], …], o CSV con abscisa_m, cota y lv_m (opcional)."""
    rows: list[list[float]] = []
    if isinstance(grade_line, str):
        p = Path(grade_line)
        if not p.exists():
            raise ToolError(f"grade_line: no existe el archivo {p}.")
        with open(p, newline="", encoding="utf-8-sig") as f:
            rd = csv.DictReader(f)
            cols = {(c or "").strip().lower(): c for c in (rd.fieldnames or [])}
            if "abscisa_m" not in cols or "cota" not in cols:
                raise ToolError(f"grade_line ({p.name}) debe tener las columnas abscisa_m y cota (y lv_m, opcional); "
                                f"tiene {rd.fieldnames}.")
            for n, r in enumerate(rd, start=2):
                try:
                    lv = r.get(cols["lv_m"], "") if "lv_m" in cols else ""
                    rows.append([float(r[cols["abscisa_m"]]), float(r[cols["cota"]]), float(lv) if str(lv).strip() else 0.0])
                except (TypeError, ValueError):
                    raise ToolError(f"grade_line ({p.name}), fila {n}: abscisa_m, cota y lv_m deben ser números.") from None
    elif isinstance(grade_line, (list, tuple)):
        for n, r in enumerate(grade_line):
            if not isinstance(r, (list, tuple)) or len(r) not in (2, 3):
                raise ToolError(f"grade_line, PIV {n + 1}: debe ser [abscisa, cota] o [abscisa, cota, Lv].")
            rows.append([float(r[0]), float(r[1]), float(r[2]) if len(r) == 3 else 0.0])
    else:
        raise ToolError("grade_line debe ser una lista de PIV [[abscisa, cota(, Lv)], …] o un CSV.")
    piv = np.array(rows, dtype=np.float64).reshape(-1, 3)
    if len(piv) < 2:
        raise ToolError("grade_line necesita al menos dos PIV.")
    if not np.isfinite(piv).all():
        raise ToolError("grade_line tiene valores no finitos.")
    if (np.diff(piv[:, 0]) <= 0).any():
        k = int(np.flatnonzero(np.diff(piv[:, 0]) <= 0)[0])
        raise ToolError(f"grade_line: las abscisas de los PIV deben ser crecientes (PIV {k + 1} en {piv[k, 0]:g} y "
                        f"PIV {k + 2} en {piv[k + 1, 0]:g}).")
    if (piv[:, 2] < 0).any():
        raise ToolError("grade_line: Lv debe ser ≥ 0.")
    if piv[0, 2] > 0 or piv[-1, 2] > 0:
        raise ToolError("grade_line: el primer y el último PIV no pueden tener curva vertical (Lv > 0): una curva necesita "
                        "una tangente a cada lado.")
    for i in range(len(piv) - 1):
        ptv, pcv = piv[i, 0] + piv[i, 2] / 2, piv[i + 1, 0] - piv[i + 1, 2] / 2
        if ptv > pcv + 1e-9:
            raise ToolError(f"grade_line: las curvas verticales se solapan entre el PIV en {piv[i, 0]:g} (PTV {ptv:g}) y el "
                            f"PIV en {piv[i + 1, 0]:g} (PCV {pcv:g}). Reduce Lv.")
    if piv[0, 0] > st_a + COVER_TOL_M or piv[-1, 0] < st_b - COVER_TOL_M:
        raise ToolError(f"grade_line va de {piv[0, 0]:g} a {piv[-1, 0]:g} y no cubre el eje (abscisas {st_a:g} a {st_b:g}).")
    return GradeLine(piv)


def fmt_pct(v: float, sep: str, signed: bool = True) -> str:
    """Porcentaje a 2 decimales con el separador elegido y signo menos tipográfico (−5,00; +3,00; 0,00)."""
    if round(v, 2) == 0:
        return "0" + sep + "00"
    txt = f"{v:+.2f}" if signed else f"{abs(v):.2f}"
    return txt.replace("-", "−").replace(".", sep)


def grade_warnings(grade: GradeLine, label, sep: str) -> list[str]:
    """H52 paso 3, criterio 7: avisos (no errores) de un quiebre sin curva y de una curva sin cambio de pendiente.
    Ninguno compara K, pendientes o longitudes con valores normativos (H64). label(abscisa) da el texto K0+000."""
    out = []
    for i in range(1, len(grade.s) - 1):
        cv = grade.curve(i)
        lab = label(float(grade.s[i]))
        if cv["tipo"] == "quiebre sin curva vertical":
            out.append(f"PIV en {lab}: cambio de pendiente de {fmt_pct(cv['a_pct'], sep)} % sin curva vertical (Lv = 0).")
        elif cv["tipo"] == "sin cambio de pendiente" and grade.lv[i] > 0:
            out.append(f"PIV en {lab}: Lv = {f'{grade.lv[i]:g}'.replace('.', sep)} m sin cambio de pendiente (A = 0); "
                       "la curva no hace nada.")
    return out


GRADE_CSV_COLS = ["elemento", "abscisa_inicio_m", "abscisa_inicio", "abscisa_fin_m", "abscisa_fin", "longitud_m",
                  "pendiente_entrada_pct", "pendiente_salida_pct", "cota_inicio", "cota_fin", "abscisa_piv_m",
                  "abscisa_piv", "cota_piv", "a_pct", "tipo", "k_m_por_pct", "externa_m",
                  "abscisa_punto_alto_bajo_m", "abscisa_punto_alto_bajo", "cota_punto_alto_bajo", "en_eje"]


def _in_axis(a: float, b: float, st_a: float, st_b: float) -> str:
    """«sí», «parcial» o «no»: si el elemento [a, b] cae dentro del eje [st_a, st_b] (un elemento de longitud 0, por
    su abscisa)."""
    tol = COVER_TOL_M
    if b - a <= tol:
        return "sí" if st_a - tol <= a <= st_b + tol else "no"
    if min(b, st_b) - max(a, st_a) <= tol:
        return "no"
    return "sí" if a >= st_a - tol and b <= st_b + tol else "parcial"


def grade_elements(grade: GradeLine) -> list[dict[str, Any]]:
    """Tangentes y PIV interiores en orden de abscisa (una fila del CSV de rasante cada uno)."""
    tans = grade.tangents()
    rows: list[dict[str, Any]] = []
    for k, t in enumerate(tans):
        g = t["pendiente_pct"]
        rows.append({"elemento": "tangente", "a": t["abscisa_inicio_m"], "b": t["abscisa_fin_m"], "L": t["longitud_m"],
                     "g_in": g, "g_out": g, "z_a": t["cota_inicio"], "z_b": t["cota_fin"]})
        if k + 1 < len(tans):
            i = k + 1
            cv, L = grade.curve(i), float(grade.lv[i])
            rows.append({"elemento": "curva" if L > 0 else "piv sin curva", "a": float(grade.s[i]) - L / 2,
                         "b": float(grade.s[i]) + L / 2, "L": L, "g_in": 100 * float(grade.g[i - 1]),
                         "g_out": 100 * float(grade.g[i]), "z_a": cv["cota_pcv"], "z_b": cv["cota_ptv"],
                         "piv": (float(grade.s[i]), float(grade.z[i])), "cv": cv})
    return rows


def write_grade_csv(grade: GradeLine, out: Path, label, st_a: float, st_b: float) -> None:
    """H52 paso 3, criterio 4: la rasante como elemento de diseño, toda la dada (aunque exceda el eje)."""
    def f(x, nd=4):
        return "" if x is None else f"{x:.{nd}f}"
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(GRADE_CSV_COLS)
        for e in grade_elements(grade):
            cv = e.get("cv")
            vx = cv["punto_alto_bajo"] if cv else None
            w.writerow([e["elemento"], f(e["a"]), label(e["a"]), f(e["b"]), label(e["b"]), f(e["L"]),
                        f(e["g_in"], 6), f(e["g_out"], 6), f(e["z_a"]), f(e["z_b"]),
                        f(e["piv"][0]) if cv else "", label(e["piv"][0]) if cv else "", f(e["piv"][1]) if cv else "",
                        f(cv["a_pct"], 6) if cv else "", cv["tipo"] if cv else "",
                        f(cv["k_m_por_pct"], 6) if cv else "", f(cv["externa_m"], 6) if cv else "",
                        f(vx["abscisa_m"]) if vx else "", label(vx["abscisa_m"]) if vx else "",
                        f(vx["cota"]) if vx else "", _in_axis(e["a"], e["b"], st_a, st_b)])


def check_template(t: Any) -> dict[str, float]:
    if not isinstance(t, dict):
        raise ToolError(f"template debe ser un objeto con las claves {', '.join(TEMPLATE_KEYS)}.")
    miss = [k for k in TEMPLATE_KEYS if k not in t]
    extra = sorted(set(t) - set(TEMPLATE_KEYS))
    if miss or extra:
        raise ToolError(f"template necesita exactamente {', '.join(TEMPLATE_KEYS)} (sin valores por defecto: la sección "
                        f"típica la da el usuario)" + (f"; faltan {', '.join(miss)}" if miss else "")
                        + (f"; sobran {', '.join(extra)}" if extra else "") + ".")
    out = {}
    for k in TEMPLATE_KEYS:
        try:
            v = float(t[k])
        except (TypeError, ValueError):
            raise ToolError(f"template.{k} debe ser un número.") from None
        if not math.isfinite(v) or (v < 0 if k == "crossfall_pct" else v <= 0):
            raise ToolError(f"template.{k} debe ser {'≥ 0' if k == 'crossfall_pct' else '> 0'} (es {v:g}). Los taludes "
                            "van en H:V (horizontal por 1 de vertical).")
        out[k] = v
    return out


# ------------------------------------------------------------------------------------------------- una sección

def _interp(o: np.ndarray, z: np.ndarray, x: float) -> float:
    """Terreno lineal entre muestras en x; NaN fuera de las muestras o si un extremo del tramo no tiene cota."""
    if x < o[0] - 1e-12 or x > o[-1] + 1e-12:
        return math.nan
    j = int(np.clip(np.searchsorted(o, x, side="right") - 1, 0, len(o) - 2))
    if abs(x - o[j]) <= 1e-12:
        return float(z[j])
    if abs(x - o[j + 1]) <= 1e-12:
        return float(z[j + 1])
    f = (x - o[j]) / (o[j + 1] - o[j])
    return float(z[j] * (1 - f) + z[j + 1] * f)


def _side(o: np.ndarray, z: np.ndarray, b: float, z_edge: float, m_cut: float, m_fill: float):
    """Lado derecho (x ≥ 0): talud, chaflán y motivo si la sección queda incompleta."""
    tb = _interp(o, z, b)
    if not math.isfinite(tb):
        why = "el borde de la corona cae fuera del ancho de la sección" if b > o[-1] + 1e-12 else "hueco sin dato en el borde de la corona"
        return None, None, why
    cut = tb - z_edge >= 0
    m = m_cut if cut else m_fill
    sgn = 1.0 if cut else -1.0

    def F(x, tx):
        return tx - (z_edge + sgn * (x - b) / m)

    fp, p = tb - z_edge, b
    if cut and fp <= 0 or (not cut and fp >= 0):
        return cut, b, None
    for q in o[o > b + 1e-12]:
        tq = _interp(o, z, float(q))
        if not math.isfinite(tq):
            return cut, None, "hueco sin dato entre el borde de la corona y el chaflán"
        fq = F(float(q), tq)
        if (cut and fq <= 0) or (not cut and fq >= 0):
            return cut, p + fp / (fp - fq) * (float(q) - p), None
        fp, p = fq, float(q)
    return cut, None, "el chaflán cae fuera del ancho de la sección"


def design_z(x, zr: float, tpl: dict[str, float], cut_l: bool, cut_r: bool) -> np.ndarray:
    """Cota de la sección de diseño en los desplazamientos x."""
    x = np.asarray(x, dtype=np.float64)
    b, cf = tpl["half_width_m"], tpl["crossfall_pct"] / 100.0
    ax = np.abs(x)
    z = zr - cf * np.minimum(ax, b)
    out = ax > b
    cut = np.where(x >= 0, cut_r, cut_l)
    slope = np.where(cut, 1.0 / tpl["cut_slope_h"], -1.0 / tpl["fill_slope_h"])
    return np.where(out, z + slope * (ax - b), z)


def section(o: np.ndarray, z: np.ndarray, zr: float, tpl: dict[str, float]) -> dict[str, Any]:
    """Sección de diseño, chaflanes, áreas y pesos de las muestras en una sección (offsets o, cotas z)."""
    b, cf = tpl["half_width_m"], tpl["crossfall_pct"] / 100.0
    z_edge = zr - cf * b
    cut_r, xr, why_r = _side(o, z, b, z_edge, tpl["cut_slope_h"], tpl["fill_slope_h"])
    cut_l, xl_m, why_l = _side(-o[::-1], z[::-1], b, z_edge, tpl["cut_slope_h"], tpl["fill_slope_h"])
    res: dict[str, Any] = {"zr": zr, "cut_l": cut_l, "cut_r": cut_r, "xl": None if xl_m is None else -xl_m, "xr": xr,
                           "complete": False, "why": None}
    why = ([f"izquierda: {why_l}"] if why_l else []) + ([f"derecha: {why_r}"] if why_r else [])
    if why:
        res["why"] = "; ".join(why)
        return res
    xl = res["xl"]
    inside = (o > xl + 1e-12) & (o < xr - 1e-12)
    if not np.isfinite(z[inside]).all():
        res["why"] = "hueco sin dato entre los chaflanes"
        return res
    pts = np.unique(np.r_[xl, xr, o[inside], [x for x in (-b, 0.0, b) if xl < x < xr]])
    tz = np.array([_interp(o, z, float(x)) for x in pts])
    if not np.isfinite(tz).all():
        res["why"] = "hueco sin dato entre los chaflanes"
        return res
    F = tz - design_z(pts, zr, tpl, cut_l, cut_r)
    F[0] = F[-1] = 0.0                                              # en el chaflán, terreno = diseño
    a_cut = a_fill = w_cut = w_fill = 0.0
    wk_cut = np.zeros(len(o))
    wk_fill = np.zeros(len(o))

    def add_weights(p, q, wk):
        """∫ φ_k sobre [p, q] (dentro de un tramo entre muestras): la regla del trapecio es exacta para φ lineal."""
        j = int(np.clip(np.searchsorted(o, 0.5 * (p + q), side="right") - 1, 0, len(o) - 2))
        h = o[j + 1] - o[j]
        fp, fq = (o[j + 1] - p) / h, (o[j + 1] - q) / h              # φ_j en p y q
        wk[j] += (fp + fq) / 2 * (q - p)
        wk[j + 1] += ((1 - fp) + (1 - fq)) / 2 * (q - p)

    for k in range(len(pts) - 1):
        p, q, fp, fq = pts[k], pts[k + 1], F[k], F[k + 1]
        pieces = [(p, q, fp, fq)]
        if fp * fq < 0:
            r = p + fp / (fp - fq) * (q - p)
            pieces = [(p, r, fp, 0.0), (r, q, 0.0, fq)]
        for a, c, fa, fc in pieces:
            area = (fa + fc) / 2 * (c - a)
            if area > 0:
                a_cut += area
                w_cut += c - a
                add_weights(a, c, wk_cut)
            elif area < 0:
                a_fill -= area
                w_fill += c - a
                add_weights(a, c, wk_fill)
    res.update(complete=True, a_cut=a_cut, a_fill=a_fill, w_cut=w_cut, w_fill=w_fill, wk_cut=wk_cut, wk_fill=wk_fill,
               zl=float(design_z(xl, zr, tpl, cut_l, cut_r)), zrr=float(design_z(xr, zr, tpl, cut_l, cut_r)))
    return res


def design_polyline(r: dict[str, Any], tpl: dict[str, float]) -> tuple[np.ndarray, np.ndarray]:
    """Vértices (x, z) de la sección de diseño cerrada entre chaflanes."""
    b = tpl["half_width_m"]
    x = np.unique(np.r_[r["xl"], [v for v in (-b, 0.0, b) if r["xl"] < v < r["xr"]], r["xr"]])
    return x, design_z(x, r["zr"], tpl, r["cut_l"], r["cut_r"])


# ------------------------------------------------------------------------------------------------- todas las secciones

def apply(c: dict[str, Any], grade: GradeLine, tpl: dict[str, float] | None, allow_partial: bool) -> dict[str, Any]:
    """Rasante en el perfil y en las secciones; con tpl, sección de diseño, áreas y volúmenes por áreas extremas."""
    zr = grade(c["station"])
    out: dict[str, Any] = {"grade": grade, "zr": zr, "zr_profile": grade(c["profile"]["station"]), "template": tpl}
    if tpl is None:
        return out
    secs = [section(c["offsets"], c["z"][i], float(zr[i]), tpl) for i in range(len(c["s"]))]
    bad = [i for i, r in enumerate(secs) if not r["complete"]]
    if bad and not allow_partial:
        lst = "; ".join(f"{c['labels'][i]} ({secs[i]['why']})" for i in bad[:15]) + (" …" if len(bad) > 15 else "")
        raise ToolError(f"{len(bad)} secciones incompletas: {lst}. Amplía left_m o right_m (o cubre el hueco del MDT), "
                        "o usa allow_partial=True para excluirlas (sus tramos quedan sin volumen y se informan).")
    s = c["s"]
    seg_ok = np.array([secs[i]["complete"] and secs[i + 1]["complete"] for i in range(len(s) - 1)], dtype=bool)
    ds = np.diff(s)
    dsbar = np.zeros(len(s))
    for i in range(len(s) - 1):
        if seg_ok[i]:
            dsbar[i] += ds[i] / 2
            dsbar[i + 1] += ds[i] / 2
    A_c = np.array([r["a_cut"] if r["complete"] else np.nan for r in secs])
    A_f = np.array([r["a_fill"] if r["complete"] else np.nan for r in secs])
    v_c = np.where(seg_ok, (np.nan_to_num(A_c[:-1]) + np.nan_to_num(A_c[1:])) / 2 * ds, 0.0)
    v_f = np.where(seg_ok, (np.nan_to_num(A_f[:-1]) + np.nan_to_num(A_f[1:])) / 2 * ds, 0.0)
    out.update(sections=secs, incomplete=bad, seg_ok=seg_ok, ds=ds, dsbar=dsbar, v_cut=v_c, v_fill=v_f,
               cum_cut=np.cumsum(v_c), cum_fill=np.cumsum(v_f))
    return out


def weight_rasters(c: dict[str, Any], d: dict[str, Any], raster: Path) -> dict[str, Any]:
    """Pesos de cada celda del MDT en el volumen de corte y de relleno: ∂V/∂z_celda (m²). Por sección, en disperso
    (filas, columnas, peso por unidad de Δs̄) para los tramos; en total, como ráster."""
    import rasterio
    with rasterio.open(raster) as ds:
        band = ds.read(1).astype("float64")
        T, nodata = ds.transform, ds.nodata
        dx, dy = abs(ds.res[0]), abs(ds.res[1])
    if nodata is not None:
        band[band == nodata] = np.nan
    h, w = band.shape
    inv = ~T
    per = {}
    W = {"cut": np.zeros((h, w)), "fill": np.zeros((h, w))}
    for i, r in enumerate(d["sections"]):
        if not r["complete"]:
            continue
        o = c["offsets"]
        xy = c["P"][i][None, :] + o[:, None] * c["normal"][i][None, :]
        cc = inv.a * xy[:, 0] + inv.b * xy[:, 1] + inv.c
        rr = inv.d * xy[:, 0] + inv.e * xy[:, 1] + inv.f
        cn, rn = np.floor(cc).astype(int), np.floor(rr).astype(int)
        c0, r0 = np.floor(cc - 0.5).astype(int), np.floor(rr - 0.5).astype(int)
        fc, fr = (cc - 0.5) - c0, (rr - 0.5) - r0
        rows, cols, wc, wf = [], [], [], []
        for k in np.flatnonzero((r["wk_cut"] != 0) | (r["wk_fill"] != 0)):
            bil = (0 <= c0[k] < w - 1) and (0 <= r0[k] < h - 1)
            if bil:
                q = band[r0[k]:r0[k] + 2, c0[k]:c0[k] + 2]
                bil = bool(np.isfinite(q).all())
            if bil:            # el mismo criterio que terrain._bilinear: bilineal si las 4 celdas tienen dato
                for di, dj, f in ((0, 0, (1 - fc[k]) * (1 - fr[k])), (0, 1, fc[k] * (1 - fr[k])),
                                  (1, 0, (1 - fc[k]) * fr[k]), (1, 1, fc[k] * fr[k])):
                    rows.append(r0[k] + di); cols.append(c0[k] + dj)
                    wc.append(r["wk_cut"][k] * f); wf.append(r["wk_fill"][k] * f)
            else:              # celda más cercana (contenedora)
                rows.append(rn[k]); cols.append(cn[k]); wc.append(r["wk_cut"][k]); wf.append(r["wk_fill"][k])
        rows, cols = np.array(rows, dtype=int), np.array(cols, dtype=int)
        wc, wf = np.array(wc), np.array(wf)
        per[i] = (rows, cols, wc, wf)
        np.add.at(W["cut"], (rows, cols), d["dsbar"][i] * wc)
        np.add.at(W["fill"], (rows, cols), d["dsbar"][i] * wf)
    return {"per": per, "W": W, "dx": dx, "dy": dy, "cell": dx * dy, "shape": (h, w)}


def uncertainty(c: dict[str, Any], d: dict[str, Any], wr: dict[str, Any], sources: list, L: float | None,
                warnings: list[str]) -> tuple[dict[str, Any], list]:
    """u y U95 del corte, el relleno y el neto totales (fórmula de H51 sobre el ráster W), y u por tramo."""
    from . import uncertainty as um
    cell, dx, dy = wr["cell"], wr["dx"], wr["dy"]
    res = um.header(sources, L)
    res["fuentes"]["diseno"] = {"fuente": "rasante y sección típica", "tratamiento": "de diseño: exactas (σ = 0)"}
    Wc, Wf = wr["W"]["cut"], wr["W"]["fill"]
    for name, Wx in (("corte", Wc), ("relleno", Wf), ("neto", Wc + Wf)):
        res[name] = um.volume_u(Wx / cell, cell, dx, dy, sources, L)
    seg_u = []
    for i in range(len(d["seg_ok"])):
        if not d["seg_ok"][i]:
            seg_u.append(None)
            continue
        half = d["ds"][i] / 2
        parts = [wr["per"][i], wr["per"][i + 1]]
        rows = np.r_[parts[0][0], parts[1][0]]
        cols = np.r_[parts[0][1], parts[1][1]]
        if rows.size == 0:
            seg_u.append({"cut": 0.0, "fill": 0.0})
            continue
        r0, c0 = rows.min(), cols.min()
        g = {}
        for key, idx in (("cut", 2), ("fill", 3)):
            a = np.zeros((rows.max() - r0 + 1, cols.max() - c0 + 1))
            np.add.at(a, (rows - r0, cols - c0), half * np.r_[parts[0][idx], parts[1][idx]])
            g[key] = um.volume_u(a / cell, cell, dx, dy, sources, L)["u_m3"]
        seg_u.append(g)
    res["por_tramo"] = "en el CSV de volúmenes (u_corte_m3, u_relleno_m3): los tramos están correlacionados y no se suman"
    res["linealizacion"] = ("las áreas son lineales en las cotas del terreno con los chaflanes y los cruces fijos; la "
                            "rasante y la sección típica son exactas")
    res["avisos"] = warnings
    return res, seg_u


# ------------------------------------------------------------------------------------------------- salidas

def _f(x, nd=10):
    """Las áreas, los chaflanes y las cotas van con 10 decimales: los casos cerrados se comprueban a ≤ 1e-9."""
    return "" if x is None or not np.isfinite(x) else f"{x:.{nd}f}"


def write_areas(c: dict, d: dict, out: Path) -> None:
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["abscisa_m", "abscisa", "cota_rasante_m", "cota_terreno_eje_m", "terreno_menos_rasante_m",
                    "area_corte_m2", "area_relleno_m2", "chaflan_izq_desplazamiento_m", "chaflan_izq_cota_m",
                    "chaflan_der_desplazamiento_m", "chaflan_der_cota_m", "talud_izq", "talud_der", "ancho_corte_m",
                    "ancho_relleno_m", "completa", "motivo"])
        j0 = int(np.flatnonzero(np.abs(c["offsets"]) < 1e-12)[0])
        for i, r in enumerate(d["sections"]):
            zt = c["z"][i, j0]
            ok = r["complete"]
            w.writerow([f"{c['station'][i]:.4f}", c["labels"][i], _f(d["zr"][i]), _f(zt), _f(zt - d["zr"][i]),
                        _f(r["a_cut"]) if ok else "", _f(r["a_fill"]) if ok else "",
                        _f(r["xl"]) if ok else "", _f(r["zl"]) if ok else "",
                        _f(r["xr"]) if ok else "", _f(r["zrr"]) if ok else "",
                        "" if r["cut_l"] is None else ("corte" if r["cut_l"] else "relleno"),
                        "" if r["cut_r"] is None else ("corte" if r["cut_r"] else "relleno"),
                        _f(r["w_cut"]) if ok else "", _f(r["w_fill"]) if ok else "", "si" if ok else "no",
                        r["why"] or ""])


def write_volumes(c: dict, d: dict, out: Path, seg_u: list | None) -> None:
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["abscisa_inicial_m", "abscisa_final_m", "abscisa_inicial", "abscisa_final", "ds_m", "v_corte_m3",
                    "v_relleno_m3", "acum_corte_m3", "acum_relleno_m3", "acum_neto_m3", "con_volumen"]
                   + (["u_corte_m3", "u_relleno_m3"] if seg_u is not None else []))
        for i in range(len(d["ds"])):
            row = [f"{c['station'][i]:.4f}", f"{c['station'][i + 1]:.4f}", c["labels"][i], c["labels"][i + 1],
                   f"{d['ds'][i]:.6f}", f"{d['v_cut'][i]:.6f}", f"{d['v_fill'][i]:.6f}", f"{d['cum_cut'][i]:.6f}",
                   f"{d['cum_fill'][i]:.6f}", f"{d['cum_cut'][i] - d['cum_fill'][i]:.6f}",
                   "si" if d["seg_ok"][i] else "no"]
            if seg_u is not None:
                g = seg_u[i]
                row += ["", ""] if g is None else [f"{g['cut']:.6f}", f"{g['fill']:.6f}"]
            w.writerow(row)
