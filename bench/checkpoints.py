"""Exactitud vertical de un MDT contra puntos de chequeo GNSS (ASPRS 2.ª ed., 2023), desde la línea de órdenes.

    python bench/checkpoints.py MDT.tif puntos.csv --points-crs EPSG:9377+11513 --class-cm 10 --rmsev2-cm 2
                                [--dtm-crs EPSG:9377+11513] [--confidence MDT_confianza.tif]
                                [--exclude ID=motivo ...]

Usa la misma herramienta que el servidor (topo_mcp.server.check_accuracy) y escribe JSON, CSV por punto e
informe de texto junto al MDT (topo_out). Ver topo_mcp/accuracy.py para las secciones de la norma.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("TOPO_MCP_UI_AUTOOPEN", "0")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from topo_mcp import server as s  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dtm"); ap.add_argument("checkpoints")
    ap.add_argument("--points-crs", required=True)
    ap.add_argument("--class-cm", type=float, required=True)
    ap.add_argument("--rmsev2-cm", type=float)
    ap.add_argument("--dtm-crs")
    ap.add_argument("--confidence", default="auto")
    ap.add_argument("--exclude", nargs="*", default=[], help="ID=motivo")
    a = ap.parse_args()
    excl = {}
    for e in a.exclude:
        k, _, v = e.partition("=")
        excl[k] = v
    r = s.check_accuracy(a.dtm, a.checkpoints, a.points_crs, a.class_cm, a.rmsev2_cm, a.confidence, a.dtm_crs, excl or None)
    print(json.dumps({k: r[k] for k in ("NVA", "VVA", "avisos", "frase_informe", "archivos")}, indent=1, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
