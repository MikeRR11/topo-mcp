"""Gestión de rutas de salida, protección contra sobrescritura y registro de trabajos.

Reglas:
- Nunca se modifica un archivo de entrada.
- Las salidas van a una carpeta de trabajo (TOPO_MCP_WORKDIR o <carpeta del insumo>/topo_out).
- Si el nombre ya existe se agrega un sufijo _2, _3, ...
- Cada operación queda registrada en jobs.jsonl (parámetros, pipeline, insumos, productos).
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
import uuid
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


PARENT_ENV = "TOPO_MCP_PARENT_JOB"       # H53: job_id del process_batch que lanzó este proceso hijo
_HASH_CACHE: dict[tuple[str, int, int], str] = {}
LOCK_OFFSET = 0x7FFFFFF0                 # H53: byte de bloqueo, fuera de cualquier línea (jobs.jsonl < 2 GB)
LOCK_TIMEOUT_S = 120.0


def file_sha256(p: Path) -> str | None:
    """sha256 de un archivo, o None si no existe o no es un archivo. Caché por (ruta, tamaño, mtime_ns): un producto que
    registran el hijo y la herramienta compuesta se lee una sola vez si no cambió entre medias."""
    try:
        st = p.stat()
    except OSError:
        return None
    if not p.is_file():
        return None
    key = (str(p), st.st_size, st.st_mtime_ns)
    h = _HASH_CACHE.get(key)
    if h is None:
        hh = hashlib.sha256()
        with open(p, "rb") as f:
            for b in iter(lambda: f.read(1 << 20), b""):
                hh.update(b)
        h = _HASH_CACHE[key] = hh.hexdigest()
    return h


def _out_meta(p: Path) -> dict[str, Any]:
    p = Path(p)
    try:
        size = p.stat().st_size if p.is_file() else None
    except OSError:
        size = None
    return {"name": p.name, "size_bytes": size, "sha256": file_sha256(p) if size is not None else None}


def _in_meta(p: Path) -> dict[str, Any]:
    p = Path(p)
    try:
        st = p.stat()
        return {"name": p.name, "size_bytes": st.st_size if p.is_file() else None, "mtime_ns": st.st_mtime_ns}
    except OSError:
        return {"name": p.name, "size_bytes": None, "mtime_ns": None}


def _job_ids(tool: str) -> tuple[str, str | None]:
    """(job_id, parent_id). El job_id es el del trabajo de progress, creado al EMPEZAR la herramienta; su padre, el de la
    herramienta compuesta que la llamó (o el de PARENT_ENV en un proceso hijo de process_batch). Una segunda entrada dentro
    del mismo trabajo, o con otra herramienta (un paso que registra la compuesta por su cuenta), es su hija."""
    from . import progress
    env_parent = os.environ.get(PARENT_ENV) or None
    j = progress.current()
    if j is progress.NULL_JOB:
        return uuid.uuid4().hex, env_parent
    if j.tool == tool and not getattr(j, "_logged", False):
        j._logged = True
        return j.id, (j.parent.id if j.parent else env_parent)
    return uuid.uuid4().hex, j.id


def _lock(fd: int) -> None:
    deadline = time.monotonic() + LOCK_TIMEOUT_S
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, LOCK_OFFSET, os.SEEK_SET)
        wait = 0.002
        while True:
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(wait)
                wait = min(wait * 2, 0.05)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX)


def _unlock(fd: int) -> None:
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)


def append_line(path: Path, line: str) -> None:
    """H53 (A2): añade una línea entera o nada, con un bloqueo exclusivo entre procesos (msvcrt en Windows, flock en
    POSIX) sobre un byte fuera del contenido, y la línea en una sola escritura en modo O_APPEND. Sin el bloqueo, varias
    escrituras en modo «a» (una línea de más de 8 KB son varias) se mezclan entre procesos."""
    data = (line + os.linesep).encode("utf-8")     # os.linesep: el mismo fin de línea que escribía el modo texto
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o666)
    try:
        _lock(fd)
        try:
            n = 0
            while n < len(data):
                n += os.write(fd, data[n:])
        finally:
            _unlock(fd)
    finally:
        os.close(fd)


# --------------------------------------------------------------------------- sello del commit (versión 0.5.0, R2)

_COMMIT: tuple[str | None, str] | None = None


def _git(args: list[str], cwd: Path) -> str:
    out = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=10, check=True,
                         encoding="utf-8", errors="replace")
    return out.stdout.strip()


def _compute_commit() -> tuple[str | None, str]:
    from . import __version__
    root = Path(__file__).resolve().parent.parent
    try:
        try:
            top = Path(_git(["rev-parse", "--show-toplevel"], root)).resolve()
        except subprocess.CalledProcessError:
            return None, "no es un checkout de git (p. ej., una copia con git archive o un paquete instalado)"
        if top != root.resolve():
            return None, f"el paquete no está en la raíz de un checkout de git ({root.name})"
        short = _git(["rev-parse", "--short", "HEAD"], root)
        tags = _git(["tag", "--points-at", "HEAD"], root).split()
        dirty = bool(_git(["status", "--porcelain", "--untracked-files=no", "--", "topo_mcp"], root))
    except FileNotFoundError:
        return None, "git no está instalado"
    except Exception as e:  # noqa: BLE001 - un fallo de git nunca rompe una herramienta: sello nulo y declarado
        return None, f"git no respondió ({type(e).__name__})"
    tag = f"v{__version__}"
    if tag in tags and not dirty:
        return short, f"etiqueta {tag}"
    if tag in tags:
        return f"{short}+dev", f"etiqueta {tag} con cambios sin confirmar en topo_mcp"
    return f"{short}+dev", f"fuera de la etiqueta {tag}"


def code_commit() -> tuple[str | None, str]:
    """(sello, motivo) del código que corre, calculado una vez por proceso: el hash corto si es la etiqueta exacta
    v<versión> sin cambios en topo_mcp, «<hash>+dev» fuera de ella, None sin git (con el motivo). Nunca falla."""
    global _COMMIT
    if _COMMIT is None:
        try:
            _COMMIT = _compute_commit()
        except Exception as e:  # noqa: BLE001
            _COMMIT = (None, f"no se pudo calcular ({type(e).__name__})")
    return _COMMIT


def log_job(tool: str, params: dict[str, Any], inputs: list[Path], outputs: list[Path],
            pipeline: Any = None, result: dict[str, Any] | None = None, started: float | None = None) -> None:
    from . import __version__
    ref = inputs[0] if inputs else (outputs[0] if outputs else None)
    d = output_dir(ref)
    job_id, parent_id = _job_ids(tool)
    entry = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "tool": tool,
        "params": params,
        "inputs": [str(p) for p in inputs],
        "outputs": [str(p) for p in outputs],
        "pipeline": pipeline,
        "result": result,
        "seconds": round(time.time() - started, 2) if started else None,
        # H53 (A1), aditivos
        "job_id": job_id,
        "parent_id": parent_id,
        "version": __version__,
        "commit": code_commit()[0],          # versión 0.5.0 (R2)
        "inputs_meta": [_in_meta(p) for p in inputs],
        "outputs_meta": [_out_meta(p) for p in outputs],
    }
    append_line(d / "jobs.jsonl", json.dumps(entry, ensure_ascii=False, default=str))


def parse_jobs(log: Path) -> tuple[list[tuple[int, dict[str, Any]]], list[str]]:
    """H53 (A3): todas las entradas válidas con su número de línea, y un aviso por cada línea que no es un objeto JSON
    (p. ej. la última, truncada por un corte a mitad de escritura). Nunca falla por una línea dañada."""
    if not log.exists():
        return [], []
    out, warns = [], []
    for n, line in enumerate(log.read_bytes().decode("utf-8", errors="replace").splitlines(), start=1):
        if not line.strip():
            continue
        e = _parse_line(line)
        if e is None:
            warns.append(_bad_line(log, n))
        else:
            out.append((n, e))
    return out, warns


def _parse_line(line: str) -> dict[str, Any] | None:
    try:
        e = json.loads(line)
    except ValueError:
        return None
    return e if isinstance(e, dict) else None


def _bad_line(log: Path, n: int) -> str:
    return f"{log.name}, línea {n}: no es una entrada JSON válida (¿escritura interrumpida?); se omite."


def read_jobs(directory: Path, last: int = 20, warnings: list[str] | None = None) -> list[dict[str, Any]]:
    """Las entradas de las últimas `last` líneas. Las líneas dañadas se omiten y, si se pasa `warnings`, se avisan ahí
    con su número de línea (H53, A3)."""
    log = directory / "jobs.jsonl"
    if not log.exists():
        return []
    lines = log.read_bytes().decode("utf-8", errors="replace").splitlines()
    first = len(lines) - len(lines[-last:])
    out = []
    for n, line in enumerate(lines[-last:], start=first + 1):
        if not line.strip():
            continue
        e = _parse_line(line)
        if e is None:
            if warnings is not None:
                warnings.append(_bad_line(log, n))
        else:
            out.append(e)
    return out
