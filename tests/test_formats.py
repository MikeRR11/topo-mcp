"""H12: lectores por extensión (Leica PTS/PTX, BPF) y error explícito para RCP/RCS de ReCap."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from topo_mcp import pdal_engine as eng  # noqa: E402
from topo_mcp import server as s  # noqa: E402
from topo_mcp.workspace import ToolError  # noqa: E402


def test_leica_pts_is_read(tmp_path):
    """Un .pts de Leica (1.ª línea con el conteo, sin cabecera de nombres) se lee con readers.pts;
    con readers.text fallaba («Invalid character '4' in dimension name»)."""
    pts = tmp_path / "leica.pts"
    pts.write_text("4\n1000.0 2000.0 100.5 -1200 10 20 30\n1001.0 2000.0 100.7 -1100 11 21 31\n"
                   "1000.0 2001.0 100.6 -900 12 22 32\n1001.0 2001.0 100.9 -800 13 23 33\n", encoding="ascii")
    assert eng.reader_for(pts)["type"] == "readers.pts"
    info = s.inspect_cloud(str(pts))
    assert info["points"] == 4


@pytest.mark.parametrize("ext, reader", [(".ptx", "readers.ptx"), (".bpf", "readers.bpf"), (".xyz", "readers.text"),
                                         (".csv", "readers.text"), (".e57", "readers.e57")])
def test_reader_by_extension(tmp_path, ext, reader):
    assert eng.reader_for(tmp_path / f"nube{ext}")["type"] == reader


@pytest.mark.parametrize("ext", [".rcp", ".rcs"])
def test_recap_explicit_error(tmp_path, ext):
    with pytest.raises(ToolError, match="Autodesk ReCap.*E57.*LAS/LAZ"):
        eng.reader_for(tmp_path / f"proyecto{ext}")
