"""H51: incertidumbre de los volúmenes y nivel de detección (LoD95) de la DoD.

Modelo (declarado, no de norma). El error de cota de una superficie en la celda i es eᵢ = b + εᵢ:
- b es sistemático, común a toda la superficie, con incertidumbre típica u_b;
- εᵢ es aleatorio, con desviación σ_r y correlación esférica de alcance L entre centros de celda:
  ρ(d) = 1 − 1,5·(d/L) + 0,5·(d/L)³ si d < L, y 0 si no (con L = 0, ρ = 1 solo en d = 0).

Para V = a·Σ wᵢ·dᵢ (a = área de la celda, w = pesos de H50), la ley de propagación de la GUM da
u_V² = (A_w·u_b)² + a²·σ_r²·Σᵢ Σⱼ wᵢ wⱼ ρ(dᵢⱼ), con A_w = a·Σ wᵢ. Con dos superficies (levantamientos independientes)
se suman las varianzas. La suma doble se calcula como Σ wᵢ·(ρ ∗ w)ᵢ con fftconvolve; el núcleo se trunca a la extensión
del ráster (exacto: ningún par de celdas está más lejos).

Fuentes de σ:
- sigma_z_m (σz total, p. ej. el RMSEV): no se sabe qué parte es sistemática; se usa la cota conservadora, todo
  correlacionado: u_V = A_w·σz (el máximo posible, porque ρ ≤ 1).
- accuracy_json (el JSON de check_accuracy): bloque accuracy_cover, «usados»: u_b = √(ME² + SD²/n) y σ_r = SD. El volumen
  no se corrige por el sesgo. Sin L, la parte aleatoria también se toma totalmente correlacionada (conservador); con L,
  el modelo esférico. Siempre se informan las cotas L = 0 y L = ∞.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from .workspace import ToolError

K95 = 1.96                      # U95 = 1,96·u (distribución normal)
AMBIGUOUS_WARN_FRACTION = 0.10  # aviso si la zona ambigua supera el 10 % del área de corte o de relleno (valor de la herramienta)
COVERS = ("NVA", "VVA")
NO_UNCERTAINTY = "sin incertidumbre: no se dio sigma_z ni accuracy_json"
MODEL = ("u_V² = (A_w·u_b)² + a²·σ_r²·Σᵢ Σⱼ wᵢ wⱼ ρ(dᵢⱼ) por superficie, con A_w = a·Σ wᵢ y w los pesos de H50; "
         "las varianzas de las dos superficies se suman (levantamientos independientes); ρ esférica de alcance L. "
         "Con sigma_z_m, cota conservadora: todo correlacionado (u = A_w·σz). El volumen no se corrige por el sesgo.")
EXPANSION = "u con k = 1; U95 = 1,96·u (distribución normal)"


def _num(x: float) -> float:
    """12 cifras significativas: el resultado conserva la exactitud relativa (≤ 1e-11) que piden las pruebas."""
    return float(f"{float(x):.12g}")


@dataclass
class Source:
    """σ de una superficie. kind: "sigma_z" (cota conservadora), "json" (u_b y σ_r) o "exacta" (cota fija)."""
    label: str
    kind: str
    sigma_z: float = 0.0
    u_b: float = 0.0
    sigma_r: float = 0.0
    info: dict[str, Any] = field(default_factory=dict)

    @property
    def var_cell(self) -> float:
        """σ² de la cota de una celda: σz², o u_b² + σ_r²."""
        return self.sigma_z ** 2 if self.kind == "sigma_z" else self.u_b ** 2 + self.sigma_r ** 2


def _check_sigma(name: str, v: float) -> float:
    v = float(v)
    if not math.isfinite(v) or v < 0:
        raise ToolError(f"{name} debe ser un número finito ≥ 0 en metros (es {v}).")
    return v


def source(label: str, sigma_z: float | None, acc_json: Path | None, cover: str, raster: Path | None,
           warnings: list[str], sigma_name: str = "sigma_z_m", json_name: str = "accuracy_json") -> Source | None:
    """La σ de una superficie desde sigma_z o desde el JSON de check_accuracy; None si no se dio ninguna."""
    if sigma_z is not None and acc_json is not None:
        raise ToolError(f"Para la {label} se dio {sigma_name} y {json_name} a la vez: indica solo una fuente de σ "
                        "(sigma_z_m es la cota conservadora; el JSON separa la parte sistemática de la aleatoria).")
    if sigma_z is not None:
        s = _check_sigma(sigma_name, sigma_z)
        info = {"fuente": sigma_name, "sigma_z_m": s,
                "tratamiento": "cota conservadora: todo correlacionado (no se sabe qué parte es sistemática)"}
        if s == 0:
            info["nota"] = "σ = 0 declarada: superficie exacta (p. ej. de diseño)"
        return Source(label, "sigma_z", sigma_z=s, info=info)
    if acc_json is None:
        return None
    if cover not in COVERS:
        raise ToolError(f"accuracy_cover debe ser uno de {COVERS} (es {cover!r}).")
    try:
        data = json.loads(Path(acc_json).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ToolError(f"No se pudo leer {json_name} ({acc_json}) como JSON de check_accuracy: {e}") from e
    block = data.get(cover) if isinstance(data, dict) else None
    used = block.get("usados") if isinstance(block, dict) else None
    if not isinstance(used, dict):
        raise ToolError(f"{json_name} ({acc_json}) no tiene el bloque {cover} con sus «usados»: ¿es el JSON de "
                        "check_accuracy? Elige otro accuracy_cover o repite check_accuracy.")
    n = int(used.get("n") or 0)
    if n < 2:
        raise ToolError(f"El bloque {cover} de {json_name} tiene n = {n} puntos usados: con menos de 2 no hay "
                        "desviación típica y no se puede estimar σ.")
    try:
        me, sd = float(used["error_medio_cm"]) / 100.0, float(used["desv_tipica_cm"]) / 100.0
    except (KeyError, TypeError, ValueError) as e:
        raise ToolError(f"El bloque {cover} de {json_name} no tiene error_medio_cm y desv_tipica_cm válidos.") from e
    if not (math.isfinite(me) and math.isfinite(sd)) or sd < 0:
        raise ToolError(f"El bloque {cover} de {json_name} tiene un error medio o una desviación típica no válidos.")
    u_b = math.sqrt(me ** 2 + sd ** 2 / n)
    verdict = block.get("veredicto")
    info = {"fuente": json_name, "archivo": str(acc_json), "bloque": cover, "n": n, "error_medio_m": _num(me),
            "desv_tipica_m": _num(sd), "u_b_m": _num(u_b), "sigma_r_m": _num(sd), "veredicto": verdict}
    mdt = data.get("mdt")
    if raster is not None:
        if not mdt:
            warnings.append(f"{json_name}: el JSON no dice de qué MDT es; se supone que es el de la {label}.")
        elif Path(str(mdt)).resolve() != Path(raster).resolve():
            warnings.append(f"{json_name} es de otro MDT ({mdt}), no de la {label} ({raster}): su σ puede no "
                            "representarla.")
    if verdict == "RECHAZADO":
        warnings.append(f"{json_name}: el veredicto del bloque {cover} es RECHAZADO; la incertidumbre se calcula con "
                        "su σ, pero el MDT no cumple la clase pedida.")
    return Source(label, "json", u_b=u_b, sigma_r=sd, info=info)


def require_pair(a: Source | None, b: Source | None, a_label: str, b_label: str, a_names: str, b_names: str) -> None:
    """Con dos superficies medidas, la σ de una sin la de la otra subestimaría u."""
    if (a is None) != (b is None):
        have, miss, miss_names = (a_label, b_label, b_names) if a is not None else (b_label, a_label, a_names)
        raise ToolError(f"Se dio σ para la {have} y no para la {miss}: indica también {miss_names} (0 si es una "
                        "superficie de diseño exacta). Sin ella, la incertidumbre se subestimaría.")


def check_length(L: float | None, sources: list[Source]) -> float | None:
    if L is None:
        return None
    L = float(L)
    if math.isnan(L) or L < 0:
        raise ToolError(f"correlation_length_m debe ser ≥ 0 en metros (es {L}).")
    if not any(s.kind == "json" for s in sources):
        raise ToolError("correlation_length_m solo se aplica a la parte aleatoria de un accuracy_json. Con solo "
                        "sigma_z_m se desconoce qué parte es sistemática, y la incertidumbre es la cota conservadora "
                        "(todo correlacionado): quita correlation_length_m o usa el JSON de check_accuracy.")
    return L


def spherical_sum(w: np.ndarray, dx: float, dy: float, L: float) -> float:
    """Σᵢ Σⱼ wᵢ wⱼ ρ(dᵢⱼ) con ρ esférica de alcance L, por convolución FFT (exacta: el núcleo cubre todos los pares)."""
    w = np.asarray(w, dtype="float64")
    nz = np.nonzero(w)
    if nz[0].size == 0:
        return 0.0
    if L == 0:
        return float(np.sum(w * w))
    if math.isinf(L):
        return float(np.sum(w)) ** 2
    w = w[nz[0].min():nz[0].max() + 1, nz[1].min():nz[1].max() + 1]
    h, wd = w.shape
    ky, kx = min(h - 1, int(L / dy)), min(wd - 1, int(L / dx))
    yy = np.arange(-ky, ky + 1) * dy
    xx = np.arange(-kx, kx + 1) * dx
    t = np.hypot(yy[:, None], xx[None, :]) / L
    kern = np.where(t < 1, 1 - 1.5 * t + 0.5 * t ** 3, 0.0)
    if kern.size == 1:
        return float(np.sum(w * w))
    from scipy.signal import fftconvolve
    return float(np.sum(w * fftconvolve(w, kern, mode="same")))


def volume_u(w: np.ndarray, cell: float, dx: float, dy: float, sources: list[Source], L: float | None) -> dict[str, Any]:
    """u y U95 de V = a·Σ w·d, con sus componentes y, si hay JSON, las cotas L = 0 y L = ∞."""
    sw = float(np.sum(w))
    A_w = cell * sw
    js = [s for s in sources if s.kind == "json"]
    q0 = float(np.sum(np.asarray(w, dtype="float64") ** 2)) if js else 0.0
    qinf = sw ** 2
    qL = spherical_sum(w, dx, dy, L) if (js and L is not None) else qinf
    var_sys = sum((A_w * s.u_b) ** 2 for s in js)
    var_nd = sum((A_w * s.sigma_z) ** 2 for s in sources if s.kind == "sigma_z")

    def rand(q):
        return sum(cell ** 2 * s.sigma_r ** 2 * q for s in js)

    u = math.sqrt(var_sys + rand(qL) + var_nd)
    out = {"u_m3": _num(u), "U95_m3": _num(K95 * u), "area_ponderada_m2": _num(A_w),
           "u_sistematico_m3": _num(math.sqrt(var_sys)), "u_aleatorio_m3": _num(math.sqrt(rand(qL))),
           "u_conservador_sigma_z_m3": _num(math.sqrt(var_nd))}
    if js and L is not None:
        out["suma_doble_wwrho"] = _num(qL)
    if js:
        u0, ui = math.sqrt(var_sys + rand(q0) + var_nd), math.sqrt(var_sys + rand(qinf) + var_nd)
        out["cotas"] = {"L0": {"u_m3": _num(u0), "U95_m3": _num(K95 * u0)},
                        "Linf": {"u_m3": _num(ui), "U95_m3": _num(K95 * ui)}}
    return out


def header(sources: list[Source], L: float | None) -> dict[str, Any]:
    js = any(s.kind == "json" for s in sources)
    if js:
        corr = (f"parte aleatoria con correlación esférica de alcance L = {L:g} m" if L is not None else
                "sin correlation_length_m: la parte aleatoria se toma totalmente correlacionada (cota conservadora)")
    else:
        corr = "solo sigma_z_m: cota conservadora, todo correlacionado"
    return {"modelo": MODEL, "expansion": EXPANSION, "correlacion": corr,
            "correlation_length_m": L, "fuentes": {s.label: s.info for s in sources}}


def lod95(a: Source, b: Source) -> float:
    """Nivel de detección al 95 % de una diferencia por celda: 1,96·√(σ₁² + σ₂²)."""
    return K95 * math.sqrt(a.var_cell + b.var_cell)
