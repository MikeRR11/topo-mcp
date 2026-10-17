"""Gestión de rutas de salida, protección contra sobrescritura y registro de trabajos.

Reglas:
- Nunca se modifica un archivo de entrada.
- Las salidas van a una carpeta de trabajo (TOPO_MCP_WORKDIR o <carpeta del insumo>/topo_out).
- Si el nombre ya existe se agrega un sufijo _2, _3, ...
- Cada operación queda registrada en jobs.jsonl (parámetros, pipeline, insumos, productos).
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any

POINT_EXTS = {".las", ".laz", ".copc.laz", ".e57", ".ply", ".pcd", ".xyz", ".txt", ".csv", ".bpf", ".pts", ".ptx"}
RASTER_EXTS = {".tif", ".tiff", ".vrt", ".img", ".asc"}


try:
    from mcp.server.mcpserver.exceptions import ToolError as _BaseToolError
except ImportError:  # permite usar el núcleo sin el SDK de MCP
    _BaseToolError = Exception


class ToolError(_BaseToolError):
    """Error esperado (parámetro inválido, archivo ausente, CRS incompatible...).
    Se devuelve al modelo como mensaje claro en lugar de una traza."""


def resolve_input(path: str) -> Path:
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = workdir_root() / p
    if not p.exists():
        raise ToolError(f"No existe el archivo: {p}")
    if not p.is_file():
        raise ToolError(f"No es un archivo: {p}")
    return p.resolve()


def workdir_root() -> Path:
    env = os.environ.get("TOPO_MCP_WORKDIR")
    return Path(env).expanduser().resolve() if env else Path.cwd()


def output_dir(source: Path | None = None) -> Path:
    env = os.environ.get("TOPO_MCP_WORKDIR")
    if env:
        d = Path(env).expanduser() / "topo_out"
    elif source is not None:
        # Los productos intermedios ya viven en topo_out: no anidar carpetas.
        d = source.parent if source.parent.name == "topo_out" else source.parent / "topo_out"
    else:
        d = Path.cwd() / "topo_out"
    d.mkdir(parents=True, exist_ok=True)
    return d.resolve()


def stem_of(p: Path) -> str:
    name = p.name
    for ext in (".copc.laz",):
        if name.lower().endswith(ext):
            return name[: -len(ext)]
    return p.stem


def new_output(source: Path | None, suffix: str, ext: str, name: str | None = None) -> Path:
    """Devuelve una ruta de salida que no existe todavía."""
    base = name or (f"{stem_of(source)}_{suffix}" if source else suffix)
    return _unique(output_dir(source), base, ext)


def sibling_output(base: Path, suffix: str, ext: str) -> Path:
    """Producto derivado junto a 'base' (p. ej. dtm_1m.tif -> dtm_1m_confianza.tif), con la misma
    regla de no sobrescritura (_2, _3, ...). suffix='' conserva el nombre y solo cambia la extensión."""
    return _unique(base.parent, f"{stem_of(base)}_{suffix}" if suffix else stem_of(base), ext)


def _unique(d: Path, base: str, ext: str) -> Path:
    ext = ext if ext.startswith(".") else "." + ext
    candidate = d / f"{base}{ext}"
    i = 2
    while candidate.exists():
        candidate = d / f"{base}_{i}{ext}"
        i += 1
    return candidate


def log_job(tool: str, params: dict[str, Any], inputs: list[Path], outputs: list[Path],
            pipeline: Any = None, result: dict[str, Any] | None = None, started: float | None = None) -> None:
    ref = inputs[0] if inputs else (outputs[0] if outputs else None)
    d = output_dir(ref)
    entry = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "tool": tool,
        "params": params,
        "inputs": [str(p) for p in inputs],
        "outputs": [str(p) for p in outputs],
        "pipeline": pipeline,
        "result": result,
        "seconds": round(time.time() - started, 2) if started else None,
    }
    with open(d / "jobs.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")


def read_jobs(directory: Path, last: int = 20) -> list[dict[str, Any]]:
    log = directory / "jobs.jsonl"
    if not log.exists():
        return []
    lines = log.read_text(encoding="utf-8").splitlines()
    return [json.loads(l) for l in lines[-last:] if l.strip()]
