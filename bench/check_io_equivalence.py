"""Comprueba que la E/S paralela (lazrs) da los mismos datos que PDAL y mide tiempos.

    python bench/check_io_equivalence.py <nube.laz>
"""

import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from topo_mcp import env  # noqa: E402

env.configure()
import numpy as np  # noqa: E402
import pdal  # noqa: E402

from topo_mcp import lasio, pdal_engine as eng  # noqa: E402

src = Path(sys.argv[1])
tmp = Path(tempfile.mkdtemp())


def pdal_read(p):
    q = pdal.Pipeline(json.dumps([{"type": "readers.las", "filename": str(p)}])); q.execute(); return q.arrays[0]


t = time.time(); a_pd = pdal_read(src); t_pd = time.time() - t
t = time.time(); a_lz = lasio.read(src); t_lz = time.time() - t
diff = {n: int((~np.isclose(a_pd[n].astype(float), a_lz[n].astype(float), atol=1e-6)).sum())
        for n in a_pd.dtype.names if n in a_lz.dtype.names}
missing = [n for n in a_pd.dtype.names if n not in a_lz.dtype.names]
t = time.time(); eng.write_array(a_pd, tmp / "pdal.laz", eng.reader_metadata(src)); w_pd = time.time() - t
t = time.time(); eng.write_array(a_pd, tmp / "lazrs.laz", like=src); w_lz = time.time() - t
b_pd, b_lz = pdal_read(tmp / "pdal.laz"), pdal_read(tmp / "lazrs.laz")
wdiff = {n: int((~np.isclose(b_pd[n].astype(float), b_lz[n].astype(float), atol=1e-6)).sum()) for n in b_pd.dtype.names}
crs = [eng.describe_crs(eng.srs_of_cloud(f)).get("epsg") for f in (src, tmp / "lazrs.laz")]
print(json.dumps({"points": len(a_pd), "read_pdal_s": round(t_pd, 1), "read_lazrs_s": round(t_lz, 1),
                  "read_diff_by_dim": {k: v for k, v in diff.items() if v}, "dims_missing_in_lazrs": missing,
                  "write_pdal_s": round(w_pd, 1), "write_lazrs_s": round(w_lz, 1),
                  "write_diff_by_dim": {k: v for k, v in wdiff.items() if v}, "crs_epsg_src_vs_out": crs,
                  "size_mb": {"pdal": round((tmp / "pdal.laz").stat().st_size / 1e6, 1),
                              "lazrs": round((tmp / "lazrs.laz").stat().st_size / 1e6, 1)}}, indent=1))
