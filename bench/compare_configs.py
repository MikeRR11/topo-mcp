"""Compara resultados del arnés contra una línea base, tesela a tesela.

    python bench/compare_configs.py results/BASE.json results/A.json results/B.json ... [--veto 5] [--veto-abs 20]

Para cada configuración y tesela informa:
- clasificación (kappa, tipo I y II);
- veto: tipo II con h > 1 m (bilineal), en total y por pendiente <= 100 % / > 100 %, frente a la
  base; pasa si total <= (1 + veto/100) x base + veto_abs x área (km²) en TODAS las teselas
  (regla de 2026-10-19: veto_abs = 20 puntos/km²; 0 reproduce la regla anterior);
- MDT interior: total, medidas e interpoladas (p95 y % > 1 m), cobertura y error horizontal p95
  con pendiente > 100 %;
- tiempo de classify_ground.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

LOW = ("pendiente_0_15", "pendiente_15_50", "pendiente_50_100")
HIGH = ("pendiente_100_150", "pendiente_150_mas")


def veto_counts(t: dict) -> tuple[int, int, int]:
    th = t["classification"]["tipo_II_altura"]
    pp = th["por_pendiente"]
    return (th["h_gt_1m"]["puntos"], sum(pp[k]["h_gt_1m"]["puntos"] for k in LOW if k in pp),
            sum(pp[k]["h_gt_1m"]["puntos"] for k in HIGH if k in pp))


def _refine_removed_pct(r: dict) -> float | None:
    if not r.get("ground_before"):
        return None
    return round(100 * (r.get("removed_above_envelope", 0) + r.get("removed_as_pits", 0)) / r["ground_before"], 2)


def row(t: dict) -> dict:
    c, d = t["classification"], t["dtm"]
    v, vl, vh = veto_counts(t)
    g = lambda k, f: (d.get(k) or {}).get(f)  # noqa: E731
    ps = c.get("por_pendiente", {})
    return {"kappa": c["kappa"], "tI": c["tipo_I_pct"], "tII": c["tipo_II_pct"], "veto": v, "veto_le100": vl, "veto_gt100": vh,
            "tI_0_15": (ps.get("pendiente_0_15") or {}).get("tipo_I_pct"),
            "refine_removed_pct": _refine_removed_pct(t.get("refine") or {}),
            "tI_100_150": (ps.get("pendiente_100_150") or {}).get("tipo_I_pct"),
            "tI_150": (ps.get("pendiente_150_mas") or {}).get("tipo_I_pct"),
            "p95": g("interior", "p95_abs_m"), "gt1": g("interior", "pct_gt_1m"),
            "med_p95": g("interior_medidas", "p95_abs_m"), "med_gt1": g("interior_medidas", "pct_gt_1m"),
            "med_n": g("interior_medidas", "cells"),
            "int_p95": g("interior_interpoladas", "p95_abs_m"), "int_gt1": g("interior_interpoladas", "pct_gt_1m"),
            "int_n": g("interior_interpoladas", "cells"),
            "cob": (d.get("cobertura_pct") or {}).get("interior"),
            "eh_p95": (d.get("pendiente_100_mas_error_horizontal") or {}).get("p95_m"),
            "cg_s": t.get("timings", {}).get("classify_ground_s")}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("base", help="JSON de la base; varias unidas con «+» (p. ej. A.json+B.json, por tesela)")
    ap.add_argument("others", type=Path, nargs="+")
    ap.add_argument("--veto", type=float, default=5.0, help="tolerancia del veto en %% sobre la base (5)")
    ap.add_argument("--veto-abs", type=float, default=20.0,
                    help="término absoluto del veto en puntos por km² (20; 0 = regla anterior)")
    ap.add_argument("--area-km2", type=float, default=1.0, help="área de cada tesela en km² (1, teselas PNOA)")
    ap.add_argument("--json", type=Path, help="guarda la tabla en este JSON")
    a = ap.parse_args()
    load = lambda p: json.loads(p.read_text(encoding="utf-8"))  # noqa: E731
    bases = [load(Path(f)) for f in a.base.split("+")]
    base = {**bases[0], "tiles": [t for b in bases for t in b["tiles"]]}
    brow = {t["tile"]: row(t) for t in base["tiles"]}
    base_name = "+".join(Path(f).name for f in a.base.split("+"))
    out = {"base": {"file": base_name, "config": base.get("config"), "commit": base.get("commit"), "tiles": brow},
           "veto_tolerance_pct": a.veto, "veto_abs_per_km2": a.veto_abs, "area_km2": a.area_km2, "configs": []}
    limit = lambda b: (1 + a.veto / 100) * b + a.veto_abs * a.area_km2  # noqa: E731
    print(f"base: {base_name} ({base.get('config')})")
    for t, r in brow.items():
        print(f"  {t}: kappa {r['kappa']}  veto {r['veto']} (<=100 % {r['veto_le100']} / >100 % {r['veto_gt100']})  "
              f"p95 {r['p95']}  >1 m {r['gt1']} %  medidas p95 {r['med_p95']} >1 m {r['med_gt1']} %  "
              f"interp p95 {r['int_p95']} >1 m {r['int_gt1']} %  cob {r['cob']} %")
    for p in a.others:
        res = load(p)
        rows = {t["tile"]: row(t) for t in res["tiles"]}
        passes = all(rows[t]["veto"] <= limit(brow[t]["veto"]) for t in rows if t in brow)
        out["configs"].append({"file": p.name, "config": res.get("config"), "commit": res.get("commit"),
                               "config_values": res.get("config_values"), "veto_pass": passes, "tiles": rows})
        print(f"\n{res.get('config')} ({p.name}) -> veto {'PASA' if passes else 'VETADA'}")
        print("        tipo I con pendiente 100-150 % / > 150 %:  " + "  ".join(
            f"{t} {brow[t]['tI_100_150']} -> {r['tI_100_150']} / {brow[t]['tI_150']} -> {r['tI_150']}"
            for t, r in rows.items() if t in brow))
        for t, r in rows.items():
            b = brow.get(t, {})
            pct = lambda k: f"{100 * (r[k] / b[k] - 1):+.0f} %" if b.get(k) else "n/a"  # noqa: E731
            print(f"  {t}: kappa {r['kappa']}  tI {r['tI']} (0-15 % {b.get('tI_0_15')} -> {r['tI_0_15']})  tII {r['tII']}  "
                  f"refinado quita {b.get('refine_removed_pct')} -> {r['refine_removed_pct']} %  |  "
                  f"veto {r['veto']} / límite {(f"{limit(b['veto']):.0f}" if b else 'n/a')} ({pct('veto')}; "
                  f"<=100 % {r['veto_le100']} {pct('veto_le100')}, >100 % {r['veto_gt100']} {pct('veto_gt100')})")
            print(f"        MDT p95 {r['p95']}  >1 m {r['gt1']} %  |  medidas {r['med_n']} p95 {r['med_p95']} >1 m {r['med_gt1']} %"
                  f"  |  interp {r['int_n']} p95 {r['int_p95']} >1 m {r['int_gt1']} %  |  cob {r['cob']} %  "
                  f"err. horiz. p95 {r['eh_p95']}  |  classify_ground {r['cg_s']} s")
    if a.json:
        a.json.write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
        print("\nresultado:", a.json)


if __name__ == "__main__":
    main()
