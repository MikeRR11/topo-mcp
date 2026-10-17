"""Comprueba que el detector de ruido paralelo marca los mismos puntos que filters.outlier de PDAL.

    python bench/check_noise_equivalence.py <nube.laz>
"""

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from topo_mcp import env  # noqa: E402

env.configure()
import numpy as np  # noqa: E402
import pdal  # noqa: E402

from topo_mcp import noise  # noqa: E402

src = sys.argv[1]
p = pdal.Pipeline(json.dumps([{"type": "readers.las", "filename": src},
                              {"type": "filters.assign", "value": "Classification = 1"}]))
p.execute()
a = p.arrays[0]
t = time.time()
q = pdal.Pipeline(json.dumps([{"type": "filters.outlier", "method": "statistical", "mean_k": 8, "multiplier": 2.5}]),
                  arrays=[a.copy()])
q.execute()
pd_mask = q.arrays[0]["Classification"] == 7
# PDAL puede reordenar: emparejar por (GpsTime, X, Y)
b = q.arrays[0]
o1 = np.lexsort((a["Y"], a["X"], a["GpsTime"])); o2 = np.lexsort((b["Y"], b["X"], b["GpsTime"]))
pd_mask = pd_mask[o2]
t_pdal = time.time() - t
t = time.time()
c = a.copy()
info = noise.statistical(c, 8, 2.5)
ours = np.isin(c["Classification"], (7, 18))[o1]
t_ours = time.time() - t
agree = float((ours == pd_mask).mean())
print(json.dumps({"points": len(a), "pdal_s": round(t_pdal, 1), "ours_s": round(t_ours, 1),
                  "pdal_outliers": int(pd_mask.sum()), "ours_outliers": int(ours.sum()),
                  "both": int((ours & pd_mask).sum()), "only_pdal": int((pd_mask & ~ours).sum()),
                  "only_ours": int((ours & ~pd_mask).sum()), "agreement_pct": round(100 * agree, 4),
                  "high_18": info["high"], "low_7": info["low"]}, indent=1))
