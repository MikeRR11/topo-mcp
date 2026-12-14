"""H58: superficie TIN en LandXML 1.2 con el núcleo Rust (topo_core), contra referencias en NumPy.

- TIN₀ frente a una construcción NumPy de la malla (nodos, ids, caras, orientación, nodos aislados omitidos).
- Cabecera (CRS horizontal y datum vertical, también compuesto; desc con el error) y orden P = N E Z.
- Simplificada (inserción voraz restringida): cota |TIN − TIN₀| ≤ tol en los nodos y en 10 × 10 muestras por
  cuadro, misma cobertura y mismo borde que TIN₀, ninguna cara sobre una celda sin dato, conformidad, RMS y media
  coherentes, medido con un verificador NumPy que no sabe nada del núcleo; los verificadores Rust dan lo mismo.
- Casos de dominio: hueco de 1 celda, pasillo de 1 celda, isla, bordes en escalera.
- Determinismo, herramienta MCP, process_terrain, guardia de RAM y error claro sin la DLL.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import mmap
import os
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest
from osgeo import gdal, osr

from topo_mcp import core, landxml
from topo_mcp.workspace import ToolError

NS = "{http://www.landxml.org/schema/LandXML-1.2}"
X0, Y0, CELL = 4880000.0, 2070000.0, 0.5

# Versión 0.5.0: la DLL no se versiona. Sin ella, las pruebas que la necesitan se saltan con el motivo; las dos que no la
# necesitan (la guardia de RAM, que actúa antes de cargarla, y el error claro sin ella) corren siempre.
DLL_SKIP = "falta la DLL de Rust: ver docs/instalacion.md"
NO_DLL_NEEDED = {"test_memory_guard", "test_missing_library_is_a_clear_error"}


@pytest.fixture(autouse=True)
def _dll_or_skip(request):
    if request.node.originalname not in NO_DLL_NEEDED and not core.lib_path().exists():
        pytest.skip(DLL_SKIP)
GT = (X0, CELL, 0.0, Y0, 0.0, -CELL)


# ------------------------------------------------------------------------------------------------ utilidades

def write_tif(path: Path, z: np.ndarray, valid: np.ndarray, cell: float = CELL, srs: str = "EPSG:9377") -> Path:
    rows, cols = z.shape
    ds = gdal.GetDriverByName("GTiff").Create(str(path), cols, rows, 1, gdal.GDT_Float32)
    ds.SetGeoTransform((X0, cell, 0.0, Y0, 0.0, -cell))
    s = osr.SpatialReference()
    s.SetFromUserInput(srs)
    ds.SetSpatialRef(s)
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
    """Lector en flujo de lo que escribe topo-mcp: P = (id, N, E, Z) y F = (id1, id2, id3)."""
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


def edges_once(faces: np.ndarray) -> set[tuple[int, int]]:
    """Aristas usadas por una sola cara (el borde), como pares ordenados de nodos."""
    e = np.sort(np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]), axis=1)
    u, cnt = np.unique(e, axis=0, return_counts=True)
    return {(int(a), int(b)) for a, b in u[cnt == 1]}


def signed_area_en(e: np.ndarray, n: np.ndarray, f: np.ndarray) -> np.ndarray:
    e1, e2, e3 = e[f[:, 0]], e[f[:, 1]], e[f[:, 2]]
    n1, n2, n3 = n[f[:, 0]], n[f[:, 1]], n[f[:, 2]]
    return 0.5 * ((e2 - e1) * (n3 - n1) - (n2 - n1) * (e3 - e1))


def np_check(z, valid, pr, pc, pz, faces, sub: int = 10) -> dict:
    """Referencia NumPy del verificador (mismo muestreo que rust/topo_core/src/check.rs), más la cota del TIN en cada
    nodo de TIN₀ (para el RMS y la media) y las celdas sin dato que caen dentro de alguna cara."""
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
    zt_node = np.full((rows, cols), np.nan)
    on_nodata = 0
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
            on_nodata += int((ins & ~valid[R, C]).sum())
            ins &= in0n[R, C]
            if ins.any():
                e_n = max(e_n, float(np.abs(zi - z[R, C])[ins].max()))
                zt_node[R[ins], C[ins]] = zi[ins]
        ms = slice(max(0, math.ceil(rlo * sub - 0.5 - eps)), min(hq * sub - 1, math.floor(rhi * sub - 0.5 + eps)) + 1)
        ns = slice(max(0, math.ceil(clo * sub - 0.5 - eps)), min(wq * sub - 1, math.floor(chi * sub - 0.5 + eps)) + 1)
        ins, zi = bary(rs[ms, ns], cs[ms, ns])
        good = ins & in0s[ms, ns]
        out += int((ins & ~in0s[ms, ns]).sum())
        if good.any():
            e_s = max(e_s, float(np.abs(zi - z0[ms, ns])[good].max()))
            cov_s[ms, ns] |= good
    d = (zt_node - z)[in0n]
    return {"max_err_nodes": e_n, "max_err_samples": e_s, "nodes_tin0": int(in0n.sum()),
            "nodes_uncovered": int(np.isnan(d).sum()), "samples_tin0": int(in0s.sum()),
            "samples_uncovered": int((in0s & ~cov_s).sum()), "samples_outside_tin0": out, "area_cells": area,
            "area_tin0_cells": len(tri0) / 2, "degenerate_faces": deg, "cw_faces": int(cw), "faces": len(faces),
            "nodata_inside_faces": on_nodata, "rms": float(np.sqrt(np.nanmean(d ** 2))),
            "mean": float(np.nanmean(d))}


def tjunctions(pr: np.ndarray, pc: np.ndarray, faces: np.ndarray) -> tuple[int, int]:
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
    z[25:38, 30:50] = 101.25                                  # llano
    valid = np.ones((rows, cols), bool)
    valid[(r - 12) ** 2 + (c - 15) ** 2 <= 16] = False       # hueco circular
    valid[0:6, 40:46] = False                                 # muesca en el borde norte
    valid[30, 8] = False                                      # celda sin dato suelta
    valid[2:5, 2:5] = False
    valid[3, 3] = True                                        # celda válida aislada (nodo sin caras)
    return z, valid


def domain_case(name: str) -> tuple[np.ndarray, np.ndarray]:
    """Casos del criterio 7, sobre colinas con ruido."""
    rows, cols = 33, 37
    rng = np.random.default_rng(len(name))
    r, c = np.mgrid[0:rows, 0:cols].astype(float)
    z = 50 + 0.8 * np.sin(c / 3.0) + 0.6 * np.cos(r / 4.0) + 0.01 * rng.standard_normal((rows, cols))
    v = np.ones((rows, cols), bool)
    if name == "hueco_1":                     # una sola celda sin dato
        v[16, 18] = False
    elif name == "pasillo_sin_dato":          # franja de 1 celda sin dato que casi parte el dominio
        v[3:, 18] = False
    elif name == "pasillo_con_dato":          # dos bloques unidos por un pasillo de 1 cuadro (2 nodos de ancho)
        v[:, 12:25] = False
        v[15:17, 12:25] = True
    elif name == "isla":                      # isla con dato dentro de un hueco anular
        v[6:27, 7:30] = False
        v[12:21, 13:24] = True
    elif name == "escalera":                  # borde en escalera en las dos orientaciones
        v[r + c > 50] = False
        v[r - c > 12] = False
    return z, v


@pytest.fixture(scope="module")
def syn(tmp_path_factory):
    d = tmp_path_factory.mktemp("h58")
    z, valid = synthetic()
    tif = write_tif(d / "sint.tif", z, valid)
    return {"dir": d, "tif": tif, "z": read_tif(tif), "valid": valid}


def check_simplified(z, valid, out: Path, r: dict, tol: float) -> dict:
    """Todas las comprobaciones de una superficie simplificada; devuelve el verificador NumPy."""
    d = read_landxml(out)
    pr, pc = to_index(d, GT)
    ri, ci = np.rint(pr).astype(int), np.rint(pc).astype(int)
    assert np.abs(pr - ri).max() < 1e-9 and np.abs(pc - ci).max() < 1e-9
    assert valid[ri, ci].all()                                       # ningún nodo en una celda sin dato
    assert (d["ids"] == np.arange(1, len(ri) + 1)).all()
    f = d["faces"] - 1
    assert len(np.unique(f)) == len(ri)                              # ningún nodo sin caras
    chk = np_check(z, valid, pr, pc, d["z"], f)
    assert chk["max_err_nodes"] <= tol and chk["max_err_samples"] <= tol
    assert chk["nodes_uncovered"] == 0 and chk["samples_uncovered"] == 0 and chk["samples_outside_tin0"] == 0
    assert chk["nodata_inside_faces"] == 0                           # ninguna cara sobre una celda sin dato
    assert abs(chk["area_cells"] - chk["area_tin0_cells"]) <= 1e-6 * chk["area_tin0_cells"]
    assert chk["cw_faces"] == 0 and chk["degenerate_faces"] == 0
    assert tjunctions(pr, pc, f) == (0, 0)
    node = ri * valid.shape[1] + ci
    assert edges_once(node[f]) == edges_once(ref_tin0(valid))      # el borde es el de TIN₀
    # El resultado informa bien el error (el archivo redondea las cotas a mm).
    assert r["max_error_m"] <= landxml.internal_tol(tol)
    assert chk["max_err_nodes"] <= r["max_error_m"] + 0.001
    assert r["rms_m"] == pytest.approx(chk["rms"], abs=0.0006)
    assert r["mean_signed_m"] == pytest.approx(chk["mean"], abs=0.0006)
    # Los verificadores Rust: el de muestreo da lo mismo que NumPy y el exacto queda en la tolerancia.
    rc = core.tin_check(z, valid, pr, pc, d["z"], f, sub=10)
    for key in ("max_err_nodes", "max_err_samples", "nodes_tin0", "nodes_uncovered", "samples_tin0",
                "samples_uncovered", "samples_outside_tin0", "area_cells", "area_tin0_cells", "cw_faces"):
        assert rc[key] == pytest.approx(chk[key], abs=1e-9), key
    ex = core.tin_check_exact(z, valid, pr, pc, d["z"], f)
    assert ex["max_err"] <= tol and ex["non_ccw_faces"] == 0
    assert ex["area_tin0_covered_cells"] == pytest.approx(ex["area_tin0_cells"], rel=1e-9)
    assert ex["area_cells"] == pytest.approx(ex["area_tin0_cells"], rel=1e-9)
    return chk


# ------------------------------------------------------------------------------------------------ pruebas

def test_tin0_matches_numpy(syn):
    out = syn["dir"] / "tin0.xml"
    r = landxml.export(syn["tif"], out, tol=0.0, surface_name="prueba")
    d = read_landxml(out)
    z, valid = syn["z"], syn["valid"]
    rows, cols = valid.shape
    ref = ref_tin0(valid)
    used = np.unique(ref)                                   # nodos que usa alguna cara, en orden de filas
    assert r["isolated_nodes_omitted"] == int(valid.sum()) - len(used) == 1
    assert r["nodes"] == len(used) == len(d["ids"])
    assert (d["ids"] == np.arange(1, len(used) + 1)).all()
    pr, pc = to_index(d, GT)
    assert np.abs(pr - used // cols).max() < 1e-9 and np.abs(pc - used % cols).max() < 1e-9
    assert np.abs(d["z"] - z.ravel()[used]).max() <= 0.0005 + 1e-9
    node_of_id = np.concatenate([[-1], used])
    assert r["faces"] == len(ref) == len(d["faces"])
    assert (node_of_id[d["faces"]] == ref).all()            # las mismas caras, en el mismo orden
    assert (signed_area_en(d["e"], d["n"], d["faces"] - 1) > 0).all()
    assert r["diagonal"] == "NO-SE" and r["max_error_m"] == 0.0
    assert not (used == 3 * cols + 3).any()                  # la celda aislada no se escribe


def test_header_landxml_1_2(syn):
    out = syn["dir"] / "cab.xml"
    r = landxml.export(syn["tif"], out, tol=0.05, surface_name="Sup <1>")
    root = ET.parse(out).getroot()
    assert root.tag == f"{NS}LandXML" and root.get("version") == "1.2"
    stamp = dt.datetime.fromtimestamp(os.stat(syn["tif"]).st_mtime, dt.timezone.utc)
    assert (root.get("date"), root.get("time")) == (f"{stamp:%Y-%m-%d}", f"{stamp:%H:%M:%S}")
    m = root.find(f"{NS}Units/{NS}Metric")
    assert (m.get("linearUnit"), m.get("areaUnit"), m.get("volumeUnit")) == ("meter", "squareMeter", "cubicMeter")
    cs = root.find(f"{NS}CoordinateSystem")
    assert cs.get("epsgCode") == "9377" and cs.get("verticalDatum") == "no declarado"
    app = root.find(f"{NS}Application")
    from topo_mcp import __version__
    assert app.get("name") == "topo-mcp" and app.get("version") == __version__
    s = root.find(f"{NS}Surfaces/{NS}Surface")
    assert s.get("name") == "Sup <1>"
    desc = s.get("desc")
    assert "0.050 m" in desc and f"{r['max_error_m']:.4f}" in desc and f"{r['rms_m']:.4f}" in desc
    assert f"{r['mean_signed_m']:+.5f}" in desc
    df = s.find(f"{NS}Definition")
    assert df.get("surfType") == "TIN"
    assert len(df.find(f"{NS}Pnts")) == r["nodes"] and len(df.find(f"{NS}Faces")) == r["faces"]


def test_compound_crs_writes_horizontal_epsg(tmp_path):
    z = 30 + np.mgrid[0:6, 0:7][1].astype(float)
    tif = write_tif(tmp_path / "comp.tif", z, np.ones_like(z, bool), srs="EPSG:9377+5941")
    out = tmp_path / "comp.xml"
    r = landxml.export(tif, out, tol=0.0)
    cs = ET.parse(out).getroot().find(f"{NS}CoordinateSystem")
    assert cs.get("epsgCode") == "9377" == r["epsg"]
    assert cs.get("verticalDatum") == r["vertical_datum"] != "no declarado"


def test_order_is_north_east_z(tmp_path):
    # Rampa en X (este) y constante en Y: leído como N E Z reproduce el MDT; con el orden cambiado, no.
    rows, cols = 9, 14
    c = np.mgrid[0:rows, 0:cols][1].astype(float)
    z = 50 + 0.4 * c
    tif = write_tif(tmp_path / "rampa.tif", z, np.ones_like(z, bool))
    for tol in (0.0, 0.05):
        out = tmp_path / f"rampa_{tol}.xml"
        landxml.export(tif, out, tol=tol)
        d = read_landxml(out)
        zc = lambda e: 50 + 0.4 * ((e - X0) / CELL - 0.5)  # noqa: E731
        assert np.abs(zc(d["e"]) - d["z"]).max() <= 0.0005 + 1e-9
        assert np.abs(zc(d["n"]) - d["z"]).max() > 1.0
        assert (d["n"] < Y0).all() and (d["e"] > X0).all()


@pytest.mark.parametrize("tol", [0.02, 0.05, 0.10])
def test_simplified_within_tolerance(syn, tol):
    out = syn["dir"] / f"tol_{tol}.xml"
    r = landxml.export(syn["tif"], out, tol=tol)
    check_simplified(syn["z"], syn["valid"], out, r, tol)
    assert r["faces"] < r["tin0_faces"] / 2                  # simplifica
    assert r["isolated_nodes_omitted"] == 1 and r["final_over_tol"] == 0 and r["locate_fail"] == 0


@pytest.mark.parametrize("case", ["hueco_1", "pasillo_sin_dato", "pasillo_con_dato", "isla", "escalera"])
def test_domain_cases(tmp_path, case):
    z, valid = domain_case(case)
    tif = write_tif(tmp_path / f"{case}.tif", z, valid)
    out = tmp_path / f"{case}.xml"
    r = landxml.export(tif, out, tol=0.05)
    check_simplified(read_tif(tif), valid, out, r, 0.05)
    assert r["faces"] < r["tin0_faces"]


def test_tolerance_is_binding(syn):
    errs = {}
    for tol in (0.02, 0.10):
        out = syn["dir"] / f"b_{tol}.xml"
        landxml.export(syn["tif"], out, tol=tol)
        d = read_landxml(out)
        pr, pc = to_index(d, GT)
        errs[tol] = core.tin_check_exact(syn["z"], syn["valid"], pr, pc, d["z"], d["faces"] - 1)["max_err"]
    assert 0.5 * 0.10 < errs[0.10] <= 0.10
    assert errs[0.02] <= 0.02 < errs[0.10]


def test_deterministic(syn):
    a, b = syn["dir"] / "det_a.xml", syn["dir"] / "det_b.xml"
    for out in (a, b):
        landxml.export(syn["tif"], out, tol=0.05, surface_name="det")
    assert a.read_bytes() == b.read_bytes()


def test_plane_keeps_only_the_boundary(tmp_path):
    rows = cols = 65
    r, c = np.mgrid[0:rows, 0:cols].astype(float)
    z = 200 + 0.03 * c - 0.02 * r
    tif = write_tif(tmp_path / "plano.tif", z, np.ones_like(z, bool))
    s = landxml.export(tif, tmp_path / "plano.xml", tol=0.01)
    # Un plano no necesita nodos interiores: quedan los del borde y la triangulación de un polígono convexo.
    assert s["insertions"] == 0 and s["nodes"] == s["boundary_nodes"] == 4 * 64
    assert s["faces"] == s["nodes"] - 2


def test_export_surface_tool(syn, tmp_path):
    from topo_mcp import server as srv
    tif = write_tif(tmp_path / "mdt.tif", syn["z"], syn["valid"])
    r = srv.export_surface(str(tif))
    out = Path(r["file"])
    assert out.name == "mdt_superficie.xml" and out.parent.name == "topo_out" and out.exists()
    assert r["tin_tolerance_m"] == 0.05 and r["file_bytes"] == out.stat().st_size
    log = [json.loads(x) for x in (out.parent / "jobs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert log[-1]["tool"] == "export_surface" and log[-1]["outputs"] == [str(out)]
    with pytest.raises(ToolError):
        srv.export_surface(str(tif), tin_tolerance_m=-0.1)


def test_process_terrain_surface(tmp_path):
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from make_sample import make
    from topo_mcp import server as srv
    src = make(tmp_path / "pt.laz", seed=4)
    r = json.loads(srv.process_terrain(str(src), resolution=1.0, contour_interval=2.0, surface_format="landxml")[1])
    surf = Path(r["products"]["surface"])
    assert surf.exists() and surf.name.endswith("_superficie.xml")
    assert r["surface"]["tin_tolerance_m"] == 0.05 and r["surface"]["max_error_m"] <= 0.05
    d = read_landxml(surf)
    assert len(d["faces"]) == r["surface"]["faces"]
    src2 = make(tmp_path / "pt2.laz", seed=4)
    r2 = json.loads(srv.process_terrain(str(src2), resolution=1.0, contour_interval=2.0)[1])
    assert "surface" not in r2["products"] and "surface" not in r2
    assert not list(Path(r2["folder"]).glob("pt2*_superficie*.xml"))
    with pytest.raises(ToolError):
        srv.process_terrain(str(src2), surface_format="landxml", surface_tolerance_m=-1)


def test_memory_guard(syn, monkeypatch, tmp_path):
    from topo_mcp import batch
    monkeypatch.setattr(batch, "free_ram_bytes", lambda: 10)
    with pytest.raises(ToolError, match="RAM"):
        landxml.export(syn["tif"], tmp_path / "g.xml", tol=0.05)
    assert not (tmp_path / "g.xml").exists()


def test_missing_library_is_a_clear_error(syn, monkeypatch, tmp_path):
    from topo_mcp import server as srv
    monkeypatch.setattr(core, "_LIB", None)
    monkeypatch.setattr(core, "lib_path", lambda: tmp_path / "no_hay.dll")
    with pytest.raises(ToolError, match="build_core.py"):
        srv.export_surface(str(syn["tif"]))
    # Nada más deja de funcionar: las curvas siguen saliendo sin el núcleo.
    r = srv.make_contours(str(syn["tif"]), interval=1.0)
    assert Path(r["file"]).exists()


def test_bad_arguments(tmp_path):
    z = np.zeros((4, 5))
    v = np.ones((4, 5), np.uint8)
    with pytest.raises(ValueError):
        core.Tin(z, v[:3], 0.0)
    with pytest.raises(RuntimeError, match="argumentos"):
        core.Tin(z, v, -0.1)
    zn = z.copy()
    zn[1, 1] = np.nan
    with pytest.raises(RuntimeError, match="argumentos"):
        core.Tin(zn, v, 0.0)
    with pytest.raises(RuntimeError, match="argumentos"):
        core.Tin(z[:1], v[:1], 0.0)
    with core.Tin(z, v, 0.0) as t:
        with pytest.raises(RuntimeError, match="argumentos"):
            t.write(tmp_path / "x.xml", 0, 0, -1, 1, 3, b"", b"")
    with pytest.raises(RuntimeError, match="argumentos"):
        core.tin_check(z, v, np.zeros(3), np.zeros(3), np.zeros(3), np.array([[0, 1, 3]]))
    with pytest.raises(ToolError):
        landxml.export(write_tif(tmp_path / "t.tif", z, v.astype(bool)), tmp_path / "t.xml", tol=-1)
    nod = np.zeros((4, 5), bool)
    nod[0, 0] = True
    with pytest.raises(ToolError, match="triángulos"):
        landxml.export(write_tif(tmp_path / "u.tif", z, nod), tmp_path / "u.xml", tol=0.05)
