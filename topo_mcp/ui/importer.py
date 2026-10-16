"""Indexa los ``jobs.jsonl`` de cada proyecto en el almacén del panel.

Así el historial también muestra el trabajo hecho antes de existir el panel, o por herramientas
que todavía no publican su avance con ``progress.job()``. La importación es incremental (se
recuerda hasta qué byte se leyó cada archivo) e idempotente (cada línea tiene una clave única).

Cuando una línea corresponde a un trabajo registrado en vivo (misma herramienta, mismo proyecto
y hora compatible), no se duplica: se completa ese trabajo con el pipeline, los parámetros y el
resultado que escribió ``log_job``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import progress as pr

log = logging.getLogger("topo_mcp.ui.importer")

#: extensiones que se reconocen como rutas de producto dentro de ``result``
_PRODUCT_EXTS = (pr.CLOUD_EXTS + pr.RASTER_EXTS + pr.VECTOR_EXTS + (".png", ".csv"))
#: productos hermanos que create_surface escribe junto al MDT (no siempre aparecen en outputs)
_SIBLINGS = ("_confianza.tif", "_huecos.gpkg")
_BATCH = 200


def resolve_jsonl(path: str | os.PathLike[str]) -> Path:
    """Acepta un jobs.jsonl, una carpeta topo_out o la carpeta del proyecto que la contiene."""
    p = Path(path).expanduser()
    if p.is_file():
        return p.resolve()
    for cand in (p / "jobs.jsonl", p / "topo_out" / "jobs.jsonl"):
        if cand.is_file():
            return cand.resolve()
    raise FileNotFoundError(f"No encontré jobs.jsonl en {p}")


def _key(project: str, line: str) -> str:
    return hashlib.sha1(f"{project}\n{line.strip()}".encode("utf-8")).hexdigest()


def _epoch(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts).timestamp()
    except ValueError:
        return None


def _paths_in(value: Any, out: list[str]) -> None:
    """Rutas de archivo (absolutas, con extensión conocida) dentro de un resultado anidado."""
    if isinstance(value, dict):
        for v in value.values():
            _paths_in(v, out)
    elif isinstance(value, list):
        for v in value:
            _paths_in(v, out)
    elif isinstance(value, str) and len(value) < 1024 and value.lower().endswith(_PRODUCT_EXTS):
        if os.path.isabs(value):
            out.append(value)


def entry_products(entry: dict[str, Any], project: str) -> list[str]:
    """Productos de una línea de jobs.jsonl: outputs, rutas del resultado dentro del proyecto
    y los hermanos *_confianza.tif / *_huecos.gpkg de un MDT."""
    inputs = {pr.norm_path(p) for p in entry.get("inputs") or [] if isinstance(p, str)}
    found: list[str] = [p for p in entry.get("outputs") or [] if isinstance(p, str)]
    extra: list[str] = []
    _paths_in(entry.get("result"), extra)
    proj = project.lower()
    found += [p for p in extra if pr.norm_path(p).lower().startswith(proj)]
    for p in list(found):
        if pr.product_kind(p) == "dtm":
            stem = str(Path(p).with_suffix(""))
            found += [stem + s for s in _SIBLINGS if os.path.exists(stem + s)]
    seen: set[str] = set()
    result = []
    for p in found:
        n = pr.norm_path(p)
        if n not in seen and n not in inputs:
            seen.add(n)
            result.append(n)
    return result


def _match_live(con, tool: str, project: str, ts: float, products: list[str]) -> str | None:
    """Trabajo en vivo sin importar al que corresponde esta línea, si lo hay."""
    rows = con.execute(
        "SELECT id, started, ended FROM jobs WHERE source = 'live' AND import_key IS NULL "
        "AND tool = ? AND project_dir = ? AND started <= ? AND (ended IS NULL OR ended >= ?) "
        "ORDER BY started DESC LIMIT 10", (tool, project, ts + 2.0, ts - 2.0)).fetchall()
    if not rows:
        return None
    if len(rows) > 1 and products:
        wanted = set(products)
        for r in rows:
            have = {x[0] for x in con.execute("SELECT path FROM products WHERE job_id = ?", (r["id"],))}
            if have & wanted:
                return r["id"]
    return min(rows, key=lambda r: abs((r["ended"] or ts) - ts))["id"]


def _apply(con, entry: dict[str, Any], key: str, project: str) -> str:
    """Inserta o fusiona una línea. Devuelve 'imported', 'matched' o 'skipped'."""
    if con.execute("SELECT 1 FROM jobs WHERE import_key = ?", (key,)).fetchone():
        return "skipped"
    tool = str(entry.get("tool") or "desconocida")
    ended = _epoch(entry.get("timestamp")) or 0.0
    seconds = entry.get("seconds")
    started = ended - float(seconds) if isinstance(seconds, (int, float)) else ended
    products = entry_products(entry, project)
    dumps = pr._dumps
    live = _match_live(con, tool, project, ended, products)
    if live:
        con.execute(
            "UPDATE jobs SET import_key = ?, pipeline = COALESCE(pipeline, ?), result = COALESCE(result, ?), "
            "params = CASE WHEN params IS NULL OR params = '{}' THEN ? ELSE params END WHERE id = ?",
            (key, dumps(entry.get("pipeline")), dumps(entry.get("result")), dumps(entry.get("params")), live))
        job_id, status = live, "matched"
    else:
        job_id = "imp-" + key[:28]
        con.execute(
            "INSERT INTO jobs(id, project_dir, tool, status, pct, started, ended, updated, params, inputs, "
            "pipeline, result, source, import_key) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'import',?)",
            (job_id, project, tool, "done", 1.0, started, ended, ended, dumps(entry.get("params")),
             dumps([pr.norm_path(p) for p in entry.get("inputs") or [] if isinstance(p, str)]),
             dumps(entry.get("pipeline")), dumps(entry.get("result")), key))
        status = "imported"
    for p in products:
        pr.Store.add_product(con, job_id, p, project_dir=project, ts=ended)
    if status == "imported":
        pr.Store.emit(con, job_id, "job.imported", msg=tool, data={"seconds": seconds})
    return status


def import_jsonl(store: pr.Store, path: str | os.PathLike[str], full: bool = False) -> dict[str, Any]:
    """Importa (de forma incremental) un jobs.jsonl. ``full=True`` relee desde el principio."""
    jsonl = resolve_jsonl(path)
    project = pr.norm_path(jsonl.parent)
    size = jsonl.stat().st_size
    with store.write() as con:
        pr.Store.touch_project(con, project)
        row = con.execute("SELECT jsonl_offset FROM projects WHERE dir = ?", (project,)).fetchone()
    offset = 0 if full or not row else int(row["jsonl_offset"] or 0)
    if offset > size:  # el archivo se reescribió: las claves únicas evitan duplicados
        offset = 0
    stats = {"project": project, "file": str(jsonl), "imported": 0, "matched": 0, "skipped": 0, "errors": 0}
    if offset == size:
        return stats
    with open(jsonl, "rb") as f:
        f.seek(offset)
        chunk = f.read(size - offset)
    end = chunk.rfind(b"\n")
    if end < 0:
        return stats  # línea a medio escribir: se leerá en la próxima pasada
    lines = chunk[: end + 1].decode("utf-8", errors="replace").splitlines()
    new_offset = offset + end + 1
    for i in range(0, len(lines), _BATCH):
        with store.write() as con:
            for line in lines[i:i + _BATCH]:
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                    if not isinstance(entry, dict):
                        raise ValueError("no es un objeto")
                    stats[_apply(con, entry, _key(project, line), project)] += 1
                except (ValueError, TypeError) as exc:
                    stats["errors"] += 1
                    log.debug("línea inválida en %s: %s", jsonl, exc)
    with store.write() as con:
        con.execute("UPDATE projects SET jsonl_offset = ?, jsonl_size = ?, "
                    "last_seen = MAX(COALESCE(last_seen, 0), ?) WHERE dir = ?",
                    (new_offset, size, jsonl.stat().st_mtime, project))
    return stats


def scan_known(store: pr.Store) -> list[dict[str, Any]]:
    """Revisa los jobs.jsonl de todos los proyectos conocidos e importa lo nuevo."""
    with store.read() as con:
        rows = con.execute("SELECT dir, jsonl_offset, jsonl_size FROM projects").fetchall()
    results = []
    for r in rows:
        jsonl = Path(r["dir"]) / "jobs.jsonl"
        try:
            size = jsonl.stat().st_size
        except OSError:
            continue
        if size == (r["jsonl_offset"] or 0):
            continue
        try:
            results.append(import_jsonl(store, jsonl))
        except Exception as exc:  # noqa: BLE001 - un proyecto dañado no detiene al resto
            log.warning("No se pudo importar %s: %s", jsonl, exc)
    return results
