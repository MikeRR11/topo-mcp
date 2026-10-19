"""Compara punto a punto las nubes clasificadas de dos resultados del arnés.

    python bench/compare_runs.py results/A.json results/B.json
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from topo_mcp import env  # noqa: E402

env.configure()
import numpy as np  # noqa: E402
import pdal  # noqa: E402
from benchpaths import resolve  # noqa: E402


def classes(p):
    q = pdal.Pipeline(json.dumps([{"type": "readers.las", "filename": p}])); q.execute(); a = q.arrays[0]
    o = np.lexsort((a["Y"], a["X"], a["GpsTime"]))
    return a["Classification"][o]


A, B = (json.loads(Path(f).read_text(encoding="utf-8")) for f in sys.argv[1:3])
for ta in A["tiles"]:
    tb = next((t for t in B["tiles"] if t["tile"] == ta["tile"]), None)
    if tb is None:  # tesela que solo está en A
        continue
    ca, cb = classes(str(resolve(ta["outputs"]["cloud"]))), classes(str(resolve(tb["outputs"]["cloud"])))
    noise_a, noise_b = np.isin(ca, (7, 18)), np.isin(cb, (7, 18))
    print(json.dumps({"tile": ta["tile"], "points": len(ca), "same_count": len(ca) == len(cb),
                      "ground_diff": int(((ca == 2) != (cb == 2)).sum()),
                      "noise_union_diff": int((noise_a != noise_b).sum()),
                      "class_diff_any": int((ca != cb).sum()),
                      "classes_A": {int(k): int(v) for k, v in zip(*np.unique(ca, return_counts=True))},
                      "classes_B": {int(k): int(v) for k, v in zip(*np.unique(cb, return_counts=True))}}))
