"""H29: rasgos de covarianza y normal con cKDTree, equivalentes a PDAL.

filters.covariancefeatures (Dimensionality, sqrtnormalized) + filters.normal (always_up), knn 20 y
where sobre un subconjunto: Planarity y NormalZ deben coincidir con tolerancia 1e-6.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from topo_mcp import env  # noqa: E402

env.configure()
import pdal  # noqa: E402

from topo_mcp import features  # noqa: E402


def test_planarity_normalz_equals_pdal():
    rng = np.random.default_rng(7)
    n = 6000
    a = np.zeros(n, dtype=[("X", "f8"), ("Y", "f8"), ("Z", "f8"), ("Classification", "u1")])
    # Tejado inclinado + copa de árbol + suelo (fuera del where), en coordenadas UTM grandes y cuantizadas a 1 cm
    a["X"] = 675000 + rng.uniform(0, 40, n)
    a["Y"] = 4614000 + rng.uniform(0, 40, n)
    roof, tree = a["X"] < 675020, a["X"] >= 675020
    a["Z"][roof] = 250 + 0.3 * (a["Y"][roof] - 4614000) + rng.normal(0, 0.02, roof.sum())
    a["Z"][tree] = 255 + rng.normal(0, 2.0, tree.sum())
    a["Classification"] = np.where(rng.uniform(size=n) < 0.2, 2, 1)
    for d in ("X", "Y", "Z"):
        a[d] = np.round(a[d], 2)
    where = "Classification == 1"
    p = pdal.Pipeline(json.dumps([
        {"type": "filters.covariancefeatures", "knn": 20, "feature_set": "Dimensionality", "where": where},
        {"type": "filters.normal", "knn": 20, "where": where}]), arrays=[a])
    p.execute()
    r = p.arrays[0]
    m = r["Classification"] == 1
    pl, nz = features.planarity_normalz(r["X"][m], r["Y"][m], r["Z"][m], k=20)
    assert np.abs(pl - r["Planarity"][m]).max() < 1e-6
    assert np.abs(nz - r["NormalZ"][m]).max() < 1e-6
    # Casos límite
    pl, nz = features.planarity_normalz(np.zeros(2), np.zeros(2), np.zeros(2))
    assert np.isnan(pl).all() and np.isnan(nz).all()
