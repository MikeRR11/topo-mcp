"""H58 paso 0: superficie TIN en LandXML 1.2 con el núcleo Rust (topo_core), contra referencias en NumPy.

- TIN₀ frente a una construcción NumPy de la malla (nodos, ids, caras, orientación).
- Orden P = N E Z con un sintético asimétrico.
- Simplificado: cota |TIN − TIN₀| ≤ tol en los nodos y en 10 × 10 muestras por cuadro, misma cobertura que TIN₀,
  sin aristas compartidas por más de 2 caras y sin vértices en mitad de una arista, medido con un verificador
  NumPy que no sabe nada del quadtree; el verificador Rust da lo mismo.
"""
from __future__ import annotations

import math
import mmap
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest
from osgeo import gdal, osr

from topo_mcp import core, landxml
from topo_mcp.workspace import ToolError

NS = "{http://www.landxml.org/schema/LandXML-1.2}"
X0, Y0, CELL = 4880000.0, 2070000.0, 0.5
needs_lib = pytest.mark.skipif(not core.lib_path().exists(),
                               reason="falta topo_core compilado: python scripts/build_core.py")


# ------------------------------------------------------------------------------------------------ utilidades

def write_tif(path: Path, z: np.ndarray, valid: np.ndarray, cell: float = CELL) -> Path:
    rows, cols = z.shape
    ds = gdal.GetDriverByName("GTiff").Create(str(path), cols, rows, 1, gdal.GDT_Float32)
    ds.SetGeoTransform((X0, cell, 0.0, Y0, 0.0, -cell))
    s = osr.SpatialReference()
    s.ImportFromEPSG(9377)
    ds.SetProjection(s.ExportToWkt())
    b = ds.GetRasterBand(1)
    b.SetNoDataValue(-9999.0)
    b.WriteArray(np.where(valid, z, -9999.0).astype(np.float32))
    ds = None
    return path


def read_tif(path: Path) -> np.ndarray:
    ds = gdal.Open(str(path))
    return ds.GetRasterBand(1).ReadAsArray().astype(np.float64)


def _block(mm, start: int, end: int, tags: tuple[bytes, ...], ncols: int) -> np.ndarray:
    out, pos, step = [], start, 1 << 24
    while pos < end:
        stop = min(end, pos + step)
        if stop < end:
            stop = mm.rfind(b"\n", pos, stop) + 1
        buf = mm[pos:stop]
        for t in tags:
            buf = buf.replace(t, b" ")
        out.append(np.fromstring(buf, dtype=np.float64, sep=" "))
        pos = stop
    a = np.concatenate(out) if out else np.empty(0)
    return a.reshape(-1, ncols)


def read_landxml(path: Path) -> dict:
    """Lector en flujo de lo que escribe el prototipo: P = (id, N, E, Z) y F = (id1, id2, id3)."""
    with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
        p0, p1 = mm.find(b"<Pnts>"), mm.find(b"</Pnts>")
        f0, f1 = mm.find(b"<Faces>"), mm.find(b"</Faces>")
        assert -1 < p0 < p1 < f0 < f1
        head = mm[:p0]
        pts = _block(mm, p0 + 6, p1, (b'<P id="', b'">', b"</P>"), 4)
        faces = _block(mm, f0 + 7, f1, (b"<F>", b"</F>"), 3).astype(np.int64)
        tail = mm[f1:]
    return {"head": head, "ids": pts[:, 0].astype(np.int64), "n": pts[:, 1], "e": pts[:, 2], "z": pts[:, 3],
            "faces": faces, "tail": tail}


def to_index(d: dict, gt: tuple) -> tuple[np.ndarray, np.ndarray]:
    """Coordenadas de índice (fila, columna) de los nodos: E = x0 + (c + 0,5)·dx, N = y0 − (r + 0,5)·dy."""
    c = (d["e"] - gt[0]) / gt[1] - 0.5
    r = (gt[3] - d["n"]) / -gt[5] - 0.5
    return r, c


def ref_tin0(valid: np.ndarray) -> np.ndarray:
    """Caras de TIN₀ en NumPy (índices de nodo), en el orden de escritura: cuadro a cuadro, (a, d, e) y (a, e, b)."""
    rows, cols = valid.shape
    idx = np.arange(rows * cols).reshape(rows, cols)
    a, b, d, e = idx[:-1, :-1], idx[:-1, 1:], idx[1:, :-1], idx[1:, 1:]
    tri = np.stack([np.stack([a, d, e], -1), np.stack([a, e, b], -1)], 2).reshape(-1, 3)
    return tri[valid.ravel()[tri].all(1)]


def signed_area_en(e: np.ndarray, n: np.ndarray, f: np.ndarray) -> np.ndarray:
    e1, e2, e3 = e[f[:, 0]], e[f[:, 1]], e[f[:, 2]]
    n1, n2, n3 = n[f[:, 0]], n[f[:, 1]], n[f[:, 2]]
    return 0.5 * ((e2 - e1) * (n3 - n1) - (n2 - n1) * (e3 - e1))


def np_check(z, valid, pr, pc, pz, faces, sub: int = 10) -> dict:
    """Referencia NumPy del verificador (mismo muestreo que rust/topo_core/src/check.rs)."""
    rows, cols = z.shape
    hq, wq = rows - 1, cols - 1
    m, n = np.meshgrid(np.arange(hq * sub), np.arange(wq * sub), indexing="ij")
    i, a, j, b = m // sub, m % sub, n // sub, n % sub
    v, u = (a + 0.5) / sub, (b + 0.5) / sub
    za, zb, zd, ze = z[i, j], z[i, j + 1], z[i + 1, j], z[i + 1, j + 1]
    va, vb, vd, ve = valid[i, j], valid[i, j + 1], valid[i + 1, j], valid[i + 1, j + 1]
    o1, o2 = va & vd & ve, va & ve & vb
    with np.errstate(invalid="ignore"):
        z0 = np.where((a >= b) & o1, za + (zd - za) * (v - u) + (ze - za) * u, za + (zb - za) * (u - v) + (ze - za) * v)
    in0s = np.where(a > b, o1, np.where(a < b, o2, o1 | o2))   # sobre la diagonal, cualquiera de los dos
    rs, cs = (m + 0.5) / sub, (n + 0.5) / sub
    tri0 = ref_tin0(valid)
    in0n = np.zeros(rows * cols, bool)
    in0n[tri0.ravel()] = True
    in0n = in0n.reshape(rows, cols)
    cov_s = np.zeros_like(in0s)
    cov_n = np.zeros_like(in0n)
    e_n = e_s = 0.0
    out = cw = deg = 0
    area = 0.0
    eps = 1e-9
    for f in faces:
        (r1, r2, r3), (c1, c2, c3), (z1, z2, z3) = pr[f], pc[f], pz[f]
        det = (r2 - r1) * (c3 - c1) - (r3 - r1) * (c2 - c1)
        if det == 0:
            deg += 1
            continue
        cw += det < 0
        area += abs(det) / 2

        def bary(r, c):
            l2 = ((r - r1) * (c3 - c1) - (r3 - r1) * (c - c1)) / det
            l3 = ((r2 - r1) * (c - c1) - (r - r1) * (c2 - c1)) / det
            l1 = 1 - l2 - l3
            return (l1 >= -eps) & (l2 >= -eps) & (l3 >= -eps), l1 * z1 + l2 * z2 + l3 * z3

        rlo, rhi = min(r1, r2, r3), max(r1, r2, r3)
        clo, chi = min(c1, c2, c3), max(c1, c2, c3)
        rr = np.arange(max(0, math.ceil(rlo - eps)), min(rows - 1, math.floor(rhi + eps)) + 1)
        cc = np.arange(max(0, math.ceil(clo - eps)), min(cols - 1, math.floor(chi + eps)) + 1)
        if rr.size and cc.size:
            R, C = np.meshgrid(rr, cc, indexing="ij")
            ins, zi = bary(R.astype(float), C.astype(float))
            ins &= in0n[R, C]
            if ins.any():
                e_n = max(e_n, float(np.abs(zi - z[R, C])[ins].max()))
                cov_n[R[ins], C[ins]] = True
        ms = slice(max(0, math.ceil(rlo * sub - 0.5 - eps)), min(hq * sub - 1, math.floor(rhi * sub - 0.5 + eps)) + 1)
        ns = slice(max(0, math.ceil(clo * sub - 0.5 - eps)), min(wq * sub - 1, math.floor(chi * sub - 0.5 + eps)) + 1)
        ins, zi = bary(rs[ms, ns], cs[ms, ns])
        good = ins & in0s[ms, ns]
        out += int((ins & ~in0s[ms, ns]).sum())
        if good.any():
            e_s = max(e_s, float(np.abs(zi - z0[ms, ns])[good].max()))
            cov_s[ms, ns] |= good
    return {"max_err_nodes": e_n, "max_err_samples": e_s, "nodes_tin0": int(in0n.sum()),
            "nodes_uncovered": int((in0n & ~cov_n).sum()), "samples_tin0": int(in0s.sum()),
            "samples_uncovered": int((in0s & ~cov_s).sum()), "samples_outside_tin0": out, "area_cells": area,
            "area_tin0_cells": len(tri0) / 2, "degenerate_faces": deg, "cw_faces": int(cw), "faces": len(faces)}


def conformity(pr: np.ndarray, pc: np.ndarray, faces: np.ndarray) -> tuple[int, int]:
    """(aristas en más de 2 caras, vértices en mitad de una arista). Vértices en la malla de índices."""
    ri, ci = np.rint(pr).astype(np.int64), np.rint(pc).astype(np.int64)
    e = np.sort(np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]), axis=1)
    _, cnt = np.unique(e, axis=0, return_counts=True)
    over = int((cnt > 2).sum())
    used = {(int(r), int(c)) for r, c in zip(ri, ci)}
    tj = 0
    for p, q in np.unique(e, axis=0):
        dr, dc = ri[q] - ri[p], ci[q] - ci[p]
        g = math.gcd(int(abs(dr)), int(abs(dc)))
        for k in range(1, g):
            tj += (int(ri[p] + k * dr // g), int(ci[p] + k * dc // g)) in used
    return over, tj


def synthetic(rows: int = 41, cols: int = 53, seed: int = 58) -> tuple[np.ndarray, np.ndarray]:
    """Colinas suaves con ruido de 1 cm, una zona llana, un hueco circular, una muesca en el borde, una celda
    sin dato suelta y una celda válida aislada."""
    rng = np.random.default_rng(seed)
    r, c = np.mgrid[0:rows, 0:cols].astype(float)
    x, y = c * CELL, -r * CELL
    z = 100 + 1.5 * np.sin(x / 4.0) + 1.0 * np.cos(y / 3.0) + 0.01 * rng.standard_normal((rows, cols))
    z[25:38, 30:50] = 101.25                                  # llano: se simplifica a bloques grandes
    valid = np.ones((rows, cols), bool)
    valid[(r - 12) ** 2 + (c - 15) ** 2 <= 16] = False       # hueco circular
    valid[0:6, 40:46] = False                                 # muesca en el borde norte
    valid[30, 8] = False                                      # celda sin dato suelta
    valid[2:5, 2:5] = False
    valid[3, 3] = True                                        # celda válida aislada (nodo sin caras)
    return z, valid


@pytest.fixture(scope="module")
def syn(tmp_path_factory):
    d = tmp_path_factory.mktemp("h58")
    z, valid = synthetic()
    tif = write_tif(d / "sint.tif", z, valid)
    zr = read_tif(tif)                                         # cotas tal como quedan en float32
    return {"dir": d, "tif": tif, "z": zr, "valid": valid, "gt": (X0, CELL, 0.0, Y0, 0.0, -CELL)}


# ------------------------------------------------------------------------------------------------ pruebas

@needs_lib
def test_tin0_matches_numpy(syn):
    out = syn["dir"] / "tin0.xml"
    r = landxml.write_surface(syn["tif"], out, tol=0.0, surface_name="prueba")
    d = read_landxml(out)
    z, valid, gt = syn["z"], syn["valid"], syn["gt"]
    rows, cols = valid.shape
    # Nodos: uno por celda válida, en orden de filas, ids 1..n sin huecos, en el centro de la celda.
    k = np.flatnonzero(valid.ravel())
    assert r["nodes"] == len(k) == len(d["ids"])
    assert (d["ids"] == np.arange(1, len(k) + 1)).all()
    pr, pc = to_index(d, gt)
    assert np.abs(pr - k // cols).max() < 1e-9 and np.abs(pc - k % cols).max() < 1e-9
    assert np.abs(d["z"] - z.ravel()[k]).max() <= 0.0005 + 1e-9
    # Caras: las de la referencia NumPy, en el mismo orden.
    ref = ref_tin0(valid)
    node_of_id = np.concatenate([[-1], k])
    assert r["faces"] == len(ref) == len(d["faces"])
    assert (node_of_id[d["faces"]] == ref).all()
    # Antihorarias en (E, N), área > 0; diagonal declarada.
    assert (signed_area_en(d["e"], d["n"], d["faces"] - 1) > 0).all()
    assert r["diagonal"] == "NO-SE"
    # La celda válida aislada tiene nodo y ninguna cara.
    iso = np.searchsorted(k, 3 * cols + 3) + 1
    assert k[iso - 1] == 3 * cols + 3 and not (d["faces"] == iso).any()


@needs_lib
def test_header_landxml_1_2(syn):
    out = syn["dir"] / "cab.xml"
    landxml.write_surface(syn["tif"], out, tol=0.05, surface_name="Sup <1>")
    root = ET.parse(out).getroot()
    assert root.tag == f"{NS}LandXML" and root.get("version") == "1.2"
    m = root.find(f"{NS}Units/{NS}Metric")
    assert (m.get("linearUnit"), m.get("areaUnit"), m.get("volumeUnit")) == ("meter", "squareMeter", "cubicMeter")
    assert root.find(f"{NS}CoordinateSystem").get("epsgCode") == "9377"
    app = root.find(f"{NS}Application")
    from topo_mcp import __version__
    assert app.get("name") == "topo-mcp" and app.get("version") == __version__
    s = root.find(f"{NS}Surfaces/{NS}Surface")
    assert s.get("name") == "Sup <1>"
    df = s.find(f"{NS}Definition")
    assert df.get("surfType") == "TIN"
    assert len(df.find(f"{NS}Pnts")) > 0 and len(df.find(f"{NS}Faces")) > 0


@needs_lib
def test_order_is_north_east_z(tmp_path):
    # Rampa en X (este) y constante en Y: leído como N E Z reproduce el MDT; con el orden cambiado, no.
    rows, cols = 9, 14
    c = np.mgrid[0:rows, 0:cols][1].astype(float)
    z = 50 + 0.4 * c
    tif = write_tif(tmp_path / "rampa.tif", z, np.ones_like(z, bool))
    out = tmp_path / "rampa.xml"
    landxml.write_surface(tif, out)
    d = read_landxml(out)
    zc = lambda e: 50 + 0.4 * ((e - X0) / CELL - 0.5)  # noqa: E731
    assert np.abs(zc(d["e"]) - d["z"]).max() <= 0.0005 + 1e-9
    assert np.abs(zc(d["n"]) - d["z"]).max() > 1.0
    assert (d["n"] < Y0).all() and (d["e"] > X0).all()


@needs_lib
@pytest.mark.parametrize("tol", [0.02, 0.05, 0.10])
def test_simplified_within_tolerance(syn, tol):
    out = syn["dir"] / f"tol_{tol}.xml"
    r = landxml.write_surface(syn["tif"], out, tol=tol)
    d = read_landxml(out)
    z, valid, gt = syn["z"], syn["valid"], syn["gt"]
    pr, pc = to_index(d, gt)
    ri, ci = np.rint(pr).astype(int), np.rint(pc).astype(int)
    assert np.abs(pr - ri).max() < 1e-9 and np.abs(pc - ci).max() < 1e-9
    assert valid[ri, ci].all()                                  # ningún nodo en una celda sin dato
    assert (d["ids"] == np.arange(1, len(ri) + 1)).all()
    f = d["faces"] - 1
    chk = np_check(z, valid, pr, pc, d["z"], f)
    assert chk["max_err_nodes"] <= tol and chk["max_err_samples"] <= tol
    assert chk["nodes_uncovered"] == 0 and chk["samples_uncovered"] == 0 and chk["samples_outside_tin0"] == 0
    assert abs(chk["area_cells"] - chk["area_tin0_cells"]) <= 1e-6 * chk["area_tin0_cells"]
    assert chk["cw_faces"] == 0 and chk["degenerate_faces"] == 0 and r["degenerate_faces"] == 0
    assert conformity(pr, pc, f) == (0, 0)
    assert r["faces"] < len(ref_tin0(valid))                    # simplifica (la reducción fuerte, en el plano)
    # El verificador Rust da lo mismo que la referencia NumPy.
    rc = core.tin_check(z, valid, pr, pc, d["z"], f, sub=10)
    for key, val in chk.items():
        assert rc[key] == pytest.approx(val, abs=1e-9), key


@needs_lib
def test_tolerance_is_binding(syn):
    # Con la tolerancia que sale con tol = 0,10, una cota más estricta no se cumple: el error medido se acerca a
    # la tolerancia (no se simplifica de menos por accidente) y nunca la pasa.
    errs = {}
    for tol in (0.02, 0.10):
        out = syn["dir"] / f"b_{tol}.xml"
        landxml.write_surface(syn["tif"], out, tol=tol)
        d = read_landxml(out)
        pr, pc = to_index(d, syn["gt"])
        errs[tol] = core.tin_check(syn["z"], syn["valid"], pr, pc, d["z"], d["faces"] - 1)["max_err_samples"]
    assert 0.5 * 0.10 < errs[0.10] <= 0.10
    assert errs[0.02] <= 0.02 < errs[0.10]


@needs_lib
def test_plane_collapses_and_hole_kept(tmp_path):
    rows = cols = 65                                           # 64 × 64 cuadros: un solo bloque raíz
    r, c = np.mgrid[0:rows, 0:cols].astype(float)
    z = 200 + 0.03 * c - 0.02 * r
    full = np.ones_like(z, bool)
    tif = write_tif(tmp_path / "plano.tif", z, full)
    s = landxml.write_surface(tif, tmp_path / "plano.xml", tol=0.01)
    assert (s["faces"], s["nodes"]) == (4, 5)                  # abanico del bloque raíz: centro y 4 esquinas
    hole = full.copy()
    hole[30:34, 20:25] = False
    tif2 = write_tif(tmp_path / "plano_hueco.tif", z, hole)
    out = tmp_path / "plano_hueco.xml"
    s2 = landxml.write_surface(tif2, out, tol=0.01)
    d = read_landxml(out)
    zr = read_tif(tif2)
    pr, pc = to_index(d, (X0, CELL, 0.0, Y0, 0.0, -CELL))
    chk = np_check(zr, hole, pr, pc, d["z"], d["faces"] - 1)
    assert chk["samples_uncovered"] == 0 and chk["samples_outside_tin0"] == 0
    assert chk["area_cells"] == pytest.approx(chk["area_tin0_cells"], rel=1e-12)
    assert conformity(pr, pc, d["faces"] - 1) == (0, 0)
    assert 4 < s2["faces"] < len(ref_tin0(hole)) / 10


def test_missing_library_is_a_clear_error(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "_LIB", None)
    monkeypatch.setattr(core, "lib_path", lambda: tmp_path / "no_hay.dll")
    with pytest.raises(ToolError, match="build_core.py"):
        core.lib()


@needs_lib
def test_bad_arguments(tmp_path):
    z = np.zeros((4, 5))
    v = np.ones((4, 5), np.uint8)
    with pytest.raises(ValueError):
        core.tin_landxml(z, v[:3], 0, 0, 1, 1, 3, 0.0, tmp_path / "x.xml", b"", b"")
    with pytest.raises(RuntimeError, match="argumentos"):
        core.tin_landxml(z, v, 0, 0, -1, 1, 3, 0.0, tmp_path / "x.xml", b"", b"")
    with pytest.raises(RuntimeError, match="argumentos"):
        core.tin_landxml(z, v, 0, 0, 1, 1, 3, -0.1, tmp_path / "x.xml", b"", b"")
    zn = z.copy()
    zn[1, 1] = np.nan
    with pytest.raises(RuntimeError, match="argumentos"):
        core.tin_landxml(zn, v, 0, 0, 1, 1, 3, 0.0, tmp_path / "x.xml", b"", b"")
    with pytest.raises(RuntimeError, match="argumentos"):
        core.tin_check(z, v, np.zeros(3), np.zeros(3), np.zeros(3), np.array([[0, 1, 3]]))
    with pytest.raises(ToolError):
        landxml.write_surface(write_tif(tmp_path / "t.tif", z, v.astype(bool)), tmp_path / "t.xml", tol=-1)
