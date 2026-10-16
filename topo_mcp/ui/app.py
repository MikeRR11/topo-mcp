"""Servidor del panel: API JSON, flujo SSE de eventos, archivos y vistas de productos.

Ejecutar:  topo-mcp-ui   (o  python -m topo_mcp.ui)

Seguridad (ver docs/propuesta-interfaz.md, sección 4.6):
- Escucha solo en 127.0.0.1.
- Token aleatorio por instancia: llega en la URL inicial (``/?token=``), pasa a una cookie
  ``HttpOnly; SameSite=Strict`` y se exige en toda ruta ``/api/`` (cookie o cabecera
  ``X-Topo-Token``).
- Se verifica la cabecera ``Host`` (contra *DNS rebinding*) y ``Origin`` cuando viene; los POST
  exigen JSON. No hay CORS.
- Los archivos se piden por id de producto, nunca por ruta.
"""

from __future__ import annotations

from .. import env

env.configure()

import argparse  # noqa: E402
import asyncio  # noqa: E402
import contextlib  # noqa: E402
import json  # noqa: E402
import logging  # noqa: E402
import mimetypes  # noqa: E402
import os  # noqa: E402
import secrets  # noqa: E402
import socket  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import uuid  # noqa: E402
import zlib  # noqa: E402
from collections.abc import AsyncIterator  # noqa: E402
from http.cookies import SimpleCookie  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402
from urllib.parse import parse_qs, urlsplit  # noqa: E402

import anyio  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.datastructures import Headers  # noqa: E402
from starlette.exceptions import HTTPException  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import (FileResponse, HTMLResponse, JSONResponse, RedirectResponse,  # noqa: E402
                                 Response)
from starlette.routing import Mount, Route  # noqa: E402
from starlette.staticfiles import StaticFiles  # noqa: E402
from starlette.types import ASGIApp, Receive, Scope, Send  # noqa: E402

from .. import progress as pr  # noqa: E402
from . import importer, previews  # noqa: E402

log = logging.getLogger("topo_mcp.ui")

STATIC_DIR = Path(__file__).resolve().parent / "static"
COOKIE = "topo_mcp_token"
DEFAULT_PORT = 8765
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}
SWEEP_S = 5.0          # revisión de procesos muertos (trabajos 'interrupted')
IMPORT_SCAN_S = 15.0   # revisión de jobs.jsonl de los proyectos conocidos
POLL_S = 0.3           # sondeo de eventos nuevos para el flujo SSE


def _version() -> str:
    try:
        from importlib.metadata import version
        return version("topo-mcp")
    except Exception:  # noqa: BLE001
        from .. import __version__
        return __version__


VERSION = _version()


# --------------------------------------------------------------------------- serialización

_JSON_FIELDS = ("params", "inputs", "pipeline", "result", "metrics")


def _loads(value: str | None) -> Any:
    if value is None:
        return None
    try:
        return json.loads(value)
    except ValueError:
        return value


def job_dict(row: Any, full: bool = False) -> dict[str, Any]:
    d = dict(row)
    now = time.time()
    for k in _JSON_FIELDS:
        if k in d and (full or k in ("metrics", "inputs")):
            d[k] = _loads(d[k])
        elif k in d:
            d.pop(k)
    started, ended = d.get("started"), d.get("ended")
    d["seconds"] = round((ended or now) - started, 2) if started else None
    d["project_name"] = _project_name(d.get("project_dir"))
    return d


def _project_name(directory: str | None) -> str | None:
    if not directory:
        return None
    p = Path(directory)
    return p.parent.name if p.name.lower() == "topo_out" else p.name


def product_dict(row: Any) -> dict[str, Any]:
    d = dict(row)
    path = Path(d["path"])
    try:
        st = path.stat()
        d.update(exists=True, size=st.st_size, mtime=st.st_mtime)
    except OSError:
        d["exists"] = False
    d["name"] = path.name
    d["kind_label"] = pr.KIND_LABELS.get(d.get("kind") or "other", "Otro")
    d["mappable"] = d.get("kind") in ("dtm", "dsm", "chm", "intensity", "confidence", "diff", "raster",
                                      "gaps", "contours", "vector") and path.suffix.lower() != ".dxf"
    d["thumb"] = d.get("kind") not in ("csv", "profile", "other")
    return d


def compute_steps(events: list[dict[str, Any]], job: dict[str, Any]) -> list[dict[str, Any]]:
    """Pasos del trabajo a partir de sus eventos job.step (consecutivos iguales se agrupan)."""
    steps: list[dict[str, Any]] = []
    for e in events:
        if e["kind"] != "job.step":
            continue
        if steps and steps[-1]["label"] == e["step"]:
            steps[-1]["pct"] = e["pct"]
            continue
        if steps:
            steps[-1]["ended"] = e["ts"]
            steps[-1]["status"] = "done"
        steps.append({"label": e["step"], "started": e["ts"], "ended": None, "pct": e["pct"],
                      "status": "running"})
    if steps:
        last = steps[-1]
        status = job.get("status")
        if status in pr.FINAL_STATUSES:
            last["ended"] = job.get("ended")
            last["status"] = {"done": "done", "error": "error"}.get(status, "interrupted")
    for s in steps:
        s["seconds"] = round((s["ended"] or time.time()) - s["started"], 2)
    return steps


# Métricas destacadas del resultado: (ruta de claves, etiqueta, unidad)
_HIGHLIGHTS: list[tuple[tuple[str, ...], str, str]] = [
    (("points_processed",), "Puntos procesados", "pts"),
    (("measured_pct",), "Suelo medido", "%"),
    (("interpolated_pct",), "Interpolado", "%"),
    (("masked_pct",), "Enmascarado", "%"),
    (("gap_control", "measured_pct"), "Suelo medido", "%"),
    (("gap_control", "interpolated_pct"), "Interpolado", "%"),
    (("gap_control", "masked_pct"), "Enmascarado", "%"),
    (("gaps_total",), "Huecos", ""),
    (("gap_control", "gaps_total"), "Huecos", ""),
    (("gaps_significant",), "Huecos significativos", ""),
    (("gap_control", "gaps_significant"), "Huecos significativos", ""),
    (("max_interp_dist_m",), "Distancia máx. interpolada", "m"),
    (("gap_control", "max_interp_dist_m"), "Distancia máx. interpolada", "m"),
    (("filled_cells",), "Celdas rellenadas", ""),
    (("rms_change_m",), "RMS del cambio", "m"),
    (("max_raise_m",), "Subida máxima", "m"),
    (("max_lower_m",), "Bajada máxima", "m"),
    (("cells_changed_pct",), "Celdas modificadas", "%"),
    (("contours",), "Curvas", ""),
    (("index_contours",), "Maestras", ""),
    (("dropped_small_loops",), "Bucles descartados", ""),
    (("cut_m3",), "Corte", "m³"),
    (("fill_m3",), "Relleno", "m³"),
    (("net_m3",), "Neto", "m³"),
    (("area_m2",), "Área", "m²"),
    (("gain_m3",), "Volumen ganado", "m³"),
    (("loss_m3",), "Volumen perdido", "m³"),
    (("rmse",), "RMSE", "m"),
    (("max_rise",), "Subida máxima", "m"),
    (("max_drop",), "Bajada máxima", "m"),
    (("length",), "Longitud", "m"),
    (("samples",), "Muestras", ""),
    (("summary", "z_min"), "Cota mínima", "m"),
    (("summary", "z_max"), "Cota máxima", "m"),
]


def highlights(job: dict[str, Any]) -> list[dict[str, Any]]:
    """Tarjetas de métricas para la pestaña Resumen."""
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    cards: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(label: str, value: Any, unit: str, key: str) -> None:
        if label in seen or not isinstance(value, (int, float)) or isinstance(value, bool):
            return
        seen.add(label)
        cards.append({"key": key, "label": label, "value": value, "unit": unit})

    classes = result.get("classes")
    if isinstance(classes, dict) and classes:
        total = sum(v for v in classes.values() if isinstance(v, (int, float)))
        ground = sum(v for k, v in classes.items() if str(k).startswith("2 "))
        if total:
            add("Suelo (clase 2)", round(100.0 * ground / total, 2), "%", "ground_pct")
    for path, label, unit in _HIGHLIGHTS:
        v: Any = result
        for k in path:
            v = v.get(k) if isinstance(v, dict) else None
        add(label, v, unit, ".".join(path))
    if isinstance(result.get("buildings"), list):
        add("Edificaciones", len(result["buildings"]), "", "buildings")
    for k, v in (job.get("metrics") or {}).items():
        add(k, v, "", k)
    return cards


# --------------------------------------------------------------------------- estado de la app

class State:
    def __init__(self, store: pr.Store, token: str, instance: str):
        self.store = store
        self.token = token
        self.instance = instance
        self.clients = 0
        self.started = time.time()
        self.last_activity = time.time()
        self.cache = previews.Cache(store.path.parent / "cache")
        self.server: Any = None  # uvicorn.Server, para el apagado por inactividad


def sweep_interrupted(store: pr.Store) -> int:
    """Marca 'interrupted' los trabajos activos cuyo proceso ya no existe (p. ej. se cerró Claude)."""
    with store.read() as con:
        rows = con.execute("SELECT id, pid, step, pct FROM jobs WHERE status IN ('queued', 'running')").fetchall()
    alive: dict[int, bool] = {}
    dead = [r for r in rows if not alive.setdefault(r["pid"] or 0, pr.pid_alive(r["pid"]))]
    if not dead:
        return 0
    now = time.time()
    with store.write() as con:
        for r in dead:
            cur = con.execute("UPDATE jobs SET status = 'interrupted', ended = ?, updated = ?, "
                              "error = COALESCE(error, ?) WHERE id = ? AND status IN ('queued', 'running')",
                              (now, now, "El proceso que ejecutaba el trabajo terminó (¿se cerró Claude?).",
                               r["id"]))
            if cur.rowcount:
                pr.Store.emit(con, r["id"], "job.interrupted", step=r["step"], pct=r["pct"],
                              msg="El proceso que ejecutaba el trabajo terminó.")
    return len(dead)


def _st(request: Request) -> State:
    return request.app.state.topo


def _store(request: Request) -> pr.Store:
    return _st(request).store


async def _run(fn: Any, *args: Any) -> Any:
    return await anyio.to_thread.run_sync(lambda: fn(*args))


def _int(value: str | None, default: int, lo: int = 0, hi: int = 10_000_000) -> int:
    try:
        return min(max(int(value), lo), hi) if value not in (None, "") else default
    except ValueError:
        return default


# --------------------------------------------------------------------------- seguridad

def _host_name(host: str) -> tuple[str, str]:
    host = host.strip().lower()
    if host.startswith("["):
        end = host.find("]")
        return host[: end + 1], host[end + 2:] if end >= 0 and len(host) > end + 1 else ""
    name, _, port = host.partition(":")
    return name, port


def token_ok(headers: Headers, query: str, token: str) -> bool:
    """Token válido en la cabecera X-Topo-Token, en la cookie o en ?token=."""
    cand = headers.get("x-topo-token")
    if not cand:
        cookie: SimpleCookie = SimpleCookie()
        with contextlib.suppress(Exception):
            cookie.load(headers.get("cookie", ""))
        cand = cookie[COOKIE].value if COOKIE in cookie else None
    if not cand:
        cand = (parse_qs(query).get("token") or [None])[0]
    return bool(cand) and secrets.compare_digest(str(cand), token)


class Guard:
    """Middleware ASGI: Host/Origin locales y token en /api/. Compatible con SSE (no envuelve
    la respuesta como haría BaseHTTPMiddleware)."""

    def __init__(self, app: ASGIApp, token: str):
        self.app = app
        self.token = token

    async def _deny(self, scope: Scope, receive: Receive, send: Send, status: int, msg: str) -> None:
        if scope["path"].startswith("/api/"):
            resp: Response = JSONResponse({"error": msg}, status_code=status)
        else:
            resp = HTMLResponse(_message_page(msg), status_code=status)
        await resp(scope, receive, send)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        host, port = _host_name(headers.get("host", ""))
        if host not in ALLOWED_HOSTS:
            await self._deny(scope, receive, send, 403, "Host no permitido.")
            return
        origin = headers.get("origin")
        if origin and origin != "null":
            o = urlsplit(origin)
            if (o.hostname or "") not in {h.strip("[]") for h in ALLOWED_HOSTS} or str(o.port or "") != port:
                await self._deny(scope, receive, send, 403, "Origen no permitido.")
                return
        path: str = scope["path"]
        method = scope["method"]
        if path.startswith("/api/"):
            query = scope.get("query_string", b"").decode("latin-1")
            if not token_ok(headers, query, self.token):
                await self._deny(scope, receive, send, 401, "Falta el token del panel o no es válido.")
                return
            if method not in ("GET", "HEAD") and "application/json" not in headers.get("content-type", ""):
                await self._deny(scope, receive, send, 415, "Se esperaba JSON.")
                return
        await self.app(scope, receive, send)


def _message_page(msg: str) -> str:
    return (
        "<!doctype html><html lang='es'><meta charset='utf-8'><title>topo-mcp</title>"
        "<style>body{font:15px system-ui,sans-serif;background:#14110f;color:#e8e2dc;display:grid;"
        "place-items:center;height:100vh;margin:0}main{max-width:34rem;padding:2rem;border:1px solid #3a322c;"
        "border-radius:14px;background:#1c1815}code{background:#2a241f;padding:.1em .4em;border-radius:4px}"
        "</style><main><h2>Panel de topo-mcp</h2>"
        f"<p>{msg}</p><p>Abre el panel desde el enlace que entrega topo-mcp o ejecuta "
        "<code>topo-mcp-ui</code>, que abre el navegador con el acceso correcto.</p></main></html>")


# --------------------------------------------------------------------------- páginas

def _asset_tag() -> str:
    """Marca de versión de app.js y styles.css para que el navegador no use copias viejas."""
    stamp = "".join(f"{(STATIC_DIR / n).stat().st_mtime_ns}" for n in ("app.js", "styles.css"))
    return f"{zlib.crc32(stamp.encode()):08x}"


async def index(request: Request) -> Response:
    st = _st(request)
    token = request.query_params.get("token")
    if token:
        if not secrets.compare_digest(token, st.token):
            return HTMLResponse(_message_page("El enlace de acceso no es válido o es de una sesión anterior."),
                                status_code=401)
        resp: Response = RedirectResponse("/", status_code=303)  # quita el token de la barra de direcciones
        resp.set_cookie(COOKIE, st.token, httponly=True, samesite="strict", path="/")
        return resp
    if not token_ok(request.headers, "", st.token):
        return HTMLResponse(_message_page("Falta el token de acceso."), status_code=401)
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    html = html.replace("{{VERSION}}", VERSION).replace("{{ASSET}}", _asset_tag())
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


# --------------------------------------------------------------------------- API: estado

async def health(request: Request) -> JSONResponse:
    st = _st(request)

    def q() -> int:
        with st.store.read() as con:
            return con.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]

    return JSONResponse({"ok": True, "version": VERSION, "pid": os.getpid(), "instance": st.instance,
                         "active_jobs": await _run(q), "clients": st.clients, "db": str(st.store.path),
                         "uptime_s": round(time.time() - st.started, 1)})


async def projects(request: Request) -> JSONResponse:
    def q() -> list[dict[str, Any]]:
        with _store(request).read() as con:
            rows = con.execute(
                "SELECT p.dir, p.name, p.first_seen, p.last_seen, "
                "(SELECT COUNT(*) FROM jobs j WHERE j.project_dir = p.dir AND j.parent_id IS NULL) AS jobs, "
                "(SELECT COUNT(*) FROM jobs j WHERE j.project_dir = p.dir AND j.status IN ('queued','running')) "
                "AS active, (SELECT COUNT(*) FROM products r WHERE r.project_dir = p.dir) AS products, "
                "(SELECT MAX(COALESCE(j.ended, j.started)) FROM jobs j WHERE j.project_dir = p.dir) AS last_job "
                "FROM projects p ORDER BY COALESCE(last_job, p.last_seen) DESC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["name"] = _project_name(d["dir"]) or d["name"]
            d["exists"] = os.path.isdir(d["dir"])
            out.append(d)
        return out

    return JSONResponse({"projects": await _run(q)})


def _query_jobs(store: pr.Store, params: dict[str, str]) -> dict[str, Any]:
    where, args = [], []
    parent = params.get("parent", "root")
    if parent == "root":
        where.append("parent_id IS NULL")
    elif parent and parent != "all":
        where.append("parent_id = ?")
        args.append(parent)
    for key, col in (("project", "project_dir"), ("tool", "tool")):
        if params.get(key):
            where.append(f"{col} = ?")
            args.append(params[key])
    if params.get("status"):
        sts = [s for s in params["status"].split(",") if s]
        where.append(f"status IN ({','.join('?' * len(sts))})")
        args += sts
    if params.get("since"):
        try:
            where.append("updated > ?")
            args.append(float(params["since"]))
        except ValueError:
            pass
    if params.get("q"):
        where.append("(tool LIKE ? OR inputs LIKE ? OR error LIKE ?)")
        args += [f"%{params['q']}%"] * 3
    limit = _int(params.get("limit"), 200, 1, 2000)
    sql = ("SELECT j.*, (SELECT COUNT(*) FROM jobs c WHERE c.parent_id = j.id) AS children, "
           "(SELECT COUNT(*) FROM products p WHERE p.job_id = j.id) AS products FROM jobs j")
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY COALESCE(started, ended) DESC LIMIT ?"
    with store.read() as con:
        rows = con.execute(sql, [*args, limit]).fetchall()
        seq = con.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0]
    return {"jobs": [job_dict(r) for r in rows], "seq": seq, "now": time.time()}


async def jobs_list(request: Request) -> JSONResponse:
    return JSONResponse(await _run(_query_jobs, _store(request), dict(request.query_params)))


def _events(con: Any, job_id: str, limit: int = 2000) -> list[dict[str, Any]]:
    rows = con.execute("SELECT seq, job_id, ts, kind, step, pct, msg, data FROM events WHERE job_id = ? "
                       "ORDER BY seq LIMIT ?", (job_id, limit)).fetchall()
    return [dict(r) | {"data": _loads(r["data"])} for r in rows]


def _job_live(con: Any, row: Any) -> dict[str, Any]:
    """Trabajo con sus pasos y sus hijos (con sus pasos), para las tarjetas de 'En curso'."""
    d = job_dict(row)
    d["steps"] = compute_steps(_events(con, d["id"]), d)
    d["warnings"] = [e["msg"] for e in _events(con, d["id"]) if e["kind"] == "job.warning"]
    kids = con.execute("SELECT * FROM jobs WHERE parent_id = ? ORDER BY started", (d["id"],)).fetchall()
    d["children"] = []
    for k in kids:
        kd = job_dict(k)
        kd["steps"] = compute_steps(_events(con, kd["id"]), kd)
        d["children"].append(kd)
    d["products"] = [product_dict(p) for p in con.execute(
        "SELECT * FROM products WHERE job_id = ? OR job_id IN (SELECT id FROM jobs WHERE parent_id = ?) "
        "ORDER BY id", (d["id"], d["id"]))]
    return d


async def jobs_active(request: Request) -> JSONResponse:
    recent = _int(request.query_params.get("recent_s"), 1800, 0, 7 * 86400)

    def q() -> dict[str, Any]:
        cutoff = time.time() - recent
        with _store(request).read() as con:
            rows = con.execute(
                "SELECT * FROM jobs WHERE parent_id IS NULL AND source = 'live' AND "
                "(status IN ('queued','running') OR COALESCE(ended, started) >= ?) "
                "ORDER BY CASE WHEN status IN ('queued','running') THEN 0 ELSE 1 END, started DESC LIMIT 50",
                (cutoff,)).fetchall()
            seq = con.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0]
            return {"jobs": [_job_live(con, r) for r in rows], "seq": seq, "now": time.time()}

    return JSONResponse(await _run(q))


async def job_detail(request: Request) -> JSONResponse:
    job_id = request.path_params["job_id"]

    def q() -> dict[str, Any] | None:
        with _store(request).read() as con:
            row = con.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if not row:
                return None
            d = job_dict(row, full=True)
            events = _events(con, job_id)
            d["events"] = events
            d["steps"] = compute_steps(events, d)
            d["children"] = [job_dict(k) for k in con.execute(
                "SELECT * FROM jobs WHERE parent_id = ? ORDER BY started", (job_id,))]
            d["parent"] = None
            if d.get("parent_id"):
                p = con.execute("SELECT id, tool, status FROM jobs WHERE id = ?", (d["parent_id"],)).fetchone()
                d["parent"] = dict(p) if p else None
            d["products"] = [product_dict(p) for p in con.execute(
                "SELECT * FROM products WHERE job_id = ? ORDER BY id", (job_id,))]
            d["highlights"] = highlights(d)
            return d

    d = await _run(q)
    if d is None:
        raise HTTPException(404, "Trabajo no encontrado.")
    return JSONResponse(d)


async def job_events(request: Request) -> JSONResponse:
    job_id = request.path_params["job_id"]

    def q() -> list[dict[str, Any]]:
        with _store(request).read() as con:
            return _events(con, job_id)

    return JSONResponse({"events": await _run(q)})


def _fetch_events(store: pr.Store, after: int, limit: int = 500) -> list[dict[str, Any]]:
    with store.read() as con:
        rows = con.execute(
            "SELECT e.seq, e.job_id, e.ts, e.kind, e.step, e.pct, e.msg, e.data, j.tool, j.status, "
            "j.parent_id, j.project_dir, j.pct AS job_pct, j.step AS job_step FROM events e "
            "LEFT JOIN jobs j ON j.id = e.job_id WHERE e.seq > ? ORDER BY e.seq LIMIT ?",
            (after, limit)).fetchall()
    return [dict(r) | {"data": _loads(r["data"])} for r in rows]


def _max_seq(store: pr.Store) -> int:
    with store.read() as con:
        return con.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0]


async def events_poll(request: Request) -> JSONResponse:
    """Respaldo de SSE: eventos con seq > after."""
    store = _store(request)
    after = _int(request.query_params.get("after"), 0)
    limit = _int(request.query_params.get("limit"), 500, 1, 5000)
    evs = await _run(_fetch_events, store, after, limit)
    return JSONResponse({"events": evs, "seq": evs[-1]["seq"] if evs else max(after, await _run(_max_seq, store))})


async def stream(request: Request) -> Response:
    """Flujo SSE de eventos (id = events.seq). Retoma con Last-Event-ID o ?after=."""
    from sse_starlette.sse import EventSourceResponse

    st = _st(request)
    raw = request.headers.get("last-event-id") or request.query_params.get("after")
    after = _int(raw, -1, -1)
    if after < 0:
        after = await _run(_max_seq, st.store)
    once = request.query_params.get("once") == "1"

    async def gen() -> AsyncIterator[dict[str, Any]]:
        nonlocal after
        st.clients += 1
        st.last_activity = time.time()
        try:
            yield {"event": "hello", "data": json.dumps({"seq": after, "instance": st.instance})}
            while True:
                evs = await _run(_fetch_events, st.store, after, 500)
                for e in evs:
                    after = e["seq"]
                    yield {"id": str(e["seq"]), "data": json.dumps(e, ensure_ascii=False, default=str)}
                if once:
                    break
                if await request.is_disconnected():
                    break
                await asyncio.sleep(POLL_S)
        finally:
            st.clients -= 1
            st.last_activity = time.time()

    return EventSourceResponse(gen(), ping=15, headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


# --------------------------------------------------------------------------- API: productos

def _product(store: pr.Store, product_id: int) -> dict[str, Any]:
    with store.read() as con:
        row = con.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Producto no encontrado.")
    return product_dict(row)


def _product_path(store: pr.Store, product_id: int) -> tuple[Path, dict[str, Any]]:
    d = _product(store, product_id)
    if not d["exists"]:
        raise HTTPException(410, "El archivo ya no está en disco (¿se movió o se borró?).")
    return Path(d["path"]), d


async def products_list(request: Request) -> JSONResponse:
    params = request.query_params

    def q() -> list[dict[str, Any]]:
        where, args = [], []
        if params.get("project"):
            where.append("p.project_dir = ?")
            args.append(params["project"])
        if params.get("kind"):
            kinds = [k for k in params["kind"].split(",") if k]
            where.append(f"p.kind IN ({','.join('?' * len(kinds))})")
            args += kinds
        if params.get("job"):
            where.append("p.job_id = ?")
            args.append(params["job"])
        # El mismo archivo puede figurar en varios trabajos: se muestra una vez (el registro más nuevo).
        sql = ("SELECT p.*, j.tool, j.started AS job_started FROM products p LEFT JOIN jobs j ON j.id = p.job_id "
               "WHERE p.id IN (SELECT MAX(id) FROM products GROUP BY path)")
        if where:
            sql += " AND " + " AND ".join(where)
        sql += " ORDER BY p.created DESC, p.id DESC LIMIT ?"
        with _store(request).read() as con:
            rows = con.execute(sql, [*args, _int(params.get("limit"), 500, 1, 5000)]).fetchall()
        return [product_dict(r) for r in rows]

    return JSONResponse({"products": await _run(q)})


async def product_info(request: Request) -> JSONResponse:
    return JSONResponse(await _run(_product, _store(request), request.path_params["pid"]))


async def product_meta(request: Request) -> JSONResponse:
    store = _store(request)

    def q() -> dict[str, Any]:
        path, d = _product_path(store, request.path_params["pid"])
        try:
            meta = previews.product_meta(path, d["kind"])
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(422, f"No se pudo leer {path.name}: {exc}") from exc
        return d | {"meta": meta}

    return JSONResponse(await _run(q))


def _image(path: Path) -> FileResponse:
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


async def product_thumb(request: Request) -> Response:
    st = _st(request)

    def q() -> Path:
        path, d = _product_path(st.store, request.path_params["pid"])
        try:
            return previews.thumbnail(st.cache, path, d["kind"], _int(request.query_params.get("size"), 360))
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(422, f"Sin miniatura: {exc}") from exc

    return _image(await _run(q))


async def product_overlay(request: Request) -> Response:
    """PNG georreferenciado para ImageStatic. La extensión y la leyenda van en cabeceras y en
    ``/overlay.json`` (mismos parámetros)."""
    st = _st(request)
    as_json = request.url.path.endswith(".json")

    def q() -> tuple[Path, dict[str, Any]]:
        path, d = _product_path(st.store, request.path_params["pid"])
        style = request.query_params.get("style") or previews.DEFAULT_STYLE.get(d["kind"], "hillshade")
        if style not in previews.STYLES:
            raise HTTPException(400, f"Estilo desconocido: {style}")
        if path.suffix.lower() not in pr.RASTER_EXTS:
            raise HTTPException(400, "Solo los rásters tienen imagen para el mapa.")
        try:
            return previews.overlay(st.cache, path, style, _int(request.query_params.get("max"), 2048))
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(422, f"No se pudo dibujar {path.name}: {exc}") from exc

    png, info = await _run(q)
    if as_json:
        return JSONResponse(info)
    resp = _image(png)
    if info.get("extent"):
        resp.headers["X-Extent"] = ",".join(f"{v:.6f}" for v in info["extent"])
    return resp


async def product_preview(request: Request) -> Response:
    """Vista con ejes de render.py (como la herramienta ``view``)."""
    st = _st(request)
    qp = request.query_params

    def q() -> Path:
        path, d = _product_path(st.store, request.path_params["pid"])
        opts: dict[str, Any] = {}
        if d["kind"] == "cloud":
            color = qp.get("color_by", "elevation")
            view = qp.get("view", "top")
            if color not in ("elevation", "classification", "intensity", "rgb") or view not in ("top", "front", "side"):
                raise HTTPException(400, "color_by o view inválidos.")
            opts = {"color_by": color, "view": view, "max_points": _int(qp.get("max_points"), 1_000_000, 10_000, 5_000_000)}
        elif path.suffix.lower() in pr.RASTER_EXTS:
            if qp.get("contours"):
                cpath, _ = _product_path(st.store, _int(qp.get("contours"), 0))
                opts["overlay"] = str(cpath)
        elif d["kind"] == "png":
            return path
        else:
            raise HTTPException(400, "Este tipo de producto no tiene vista.")
        try:
            return previews.preview(st.cache, path, d["kind"], opts)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(422, f"No se pudo generar la vista: {exc}") from exc

    return _image(await _run(q))


async def product_geojson(request: Request) -> JSONResponse:
    store = _store(request)
    qp = request.query_params

    def q() -> dict[str, Any]:
        path, d = _product_path(store, request.path_params["pid"])
        if path.suffix.lower() not in (".gpkg", ".shp", ".geojson", ".json", ".kml"):
            raise HTTPException(400, "Solo los vectores se entregan como GeoJSON.")
        simplify = None
        if qp.get("simplify"):
            try:
                simplify = float(qp["simplify"])
            except ValueError as exc:
                raise HTTPException(400, "simplify debe ser un número.") from exc
        try:
            return previews.vector_geojson(path, _int(qp.get("max"), 50_000, 1, 500_000), simplify)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(422, f"No se pudo leer {path.name}: {exc}") from exc

    return JSONResponse(await _run(q))


async def product_value(request: Request) -> JSONResponse:
    store = _store(request)

    def q() -> dict[str, Any]:
        path, _ = _product_path(store, request.path_params["pid"])
        try:
            x, y = float(request.query_params["x"]), float(request.query_params["y"])
        except (KeyError, ValueError) as exc:
            raise HTTPException(400, "Faltan x e y numéricos.") from exc
        if path.suffix.lower() not in pr.RASTER_EXTS:
            raise HTTPException(400, "Solo los rásters tienen valor por celda.")
        return {"x": x, "y": y, "value": previews.sample_value(path, x, y)}

    return JSONResponse(await _run(q))


async def product_file(request: Request) -> Response:
    path, d = await _run(_product_path, _store(request), request.path_params["pid"])
    download = request.query_params.get("download") == "1"
    media = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(path, media_type=media, filename=path.name,
                        content_disposition_type="attachment" if download else "inline")


# --------------------------------------------------------------------------- API: acciones

def reveal_in_folder(path: Path) -> None:
    """Abre el explorador de archivos con el archivo seleccionado."""
    if os.name == "nt":
        subprocess.Popen(f'explorer /select,"{path}"', close_fds=True)  # noqa: S602 - ruta registrada
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)], close_fds=True)
    else:
        subprocess.Popen(["xdg-open", str(path.parent)], close_fds=True)


async def action_open(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "JSON inválido."}, status_code=400)
    ids = body.get("ids") or []
    app = str(body.get("app", "")).lower()
    if not isinstance(ids, list) or not ids or app not in ("qgis", "cloudcompare", "folder"):
        return JSONResponse({"error": "Indica ids (lista) y app: qgis, cloudcompare o folder."}, status_code=400)
    store = _store(request)

    def q() -> dict[str, Any]:
        files = [_product_path(store, _int(str(i), 0))[0] for i in ids[:50]]
        if app == "folder":
            reveal_in_folder(files[0])
            return {"ok": True, "app": "folder", "opened": [str(files[0])]}
        from .. import viewers
        from ..workspace import ToolError

        try:
            exe = viewers.open_files(app, files)
        except ToolError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, "app": exe, "opened": [str(f) for f in files]}

    return JSONResponse(await _run(q))


async def action_import(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "JSON inválido."}, status_code=400)
    path = str(body.get("path") or "").strip().strip('"')
    if not path:
        return JSONResponse({"error": "Indica la carpeta del proyecto, su topo_out o el jobs.jsonl."},
                            status_code=400)

    def q() -> dict[str, Any]:
        try:
            return importer.import_jsonl(_store(request), path, full=bool(body.get("full")))
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc

    return JSONResponse(await _run(q))


async def http_error(request: Request, exc: Exception) -> Response:
    status = getattr(exc, "status_code", 500)
    detail = getattr(exc, "detail", None) or "Error interno."
    if request.url.path.startswith("/api/"):
        return JSONResponse({"error": detail}, status_code=status)
    return HTMLResponse(_message_page(str(detail)), status_code=status)


# --------------------------------------------------------------------------- aplicación

async def _background(state: State) -> None:
    """Tareas periódicas: trabajos interrumpidos, importación de jobs.jsonl y apagado por inactividad."""
    idle_s = float(os.environ.get("TOPO_MCP_UI_IDLE_HOURS", "8")) * 3600
    last_scan = 0.0
    while True:
        try:
            await _run(sweep_interrupted, state.store)
            if time.time() - last_scan > IMPORT_SCAN_S:
                last_scan = time.time()
                await _run(importer.scan_known, state.store)
            if state.server is not None and idle_s > 0 and state.clients == 0:
                active = await _run(lambda: _query_jobs(state.store, {"status": "queued,running",
                                                                      "parent": "all", "limit": "1"})["jobs"])
                if active:
                    state.last_activity = time.time()
                elif time.time() - state.last_activity > idle_s:
                    log.info("Panel inactivo durante %.1f h: se apaga.", idle_s / 3600)
                    state.server.should_exit = True
        except Exception as exc:  # noqa: BLE001 - la tarea de fondo no debe morir
            log.warning("Tarea de fondo: %s", exc)
        await asyncio.sleep(SWEEP_S)


def create_app(store: pr.Store | None = None, token: str | None = None, instance: str | None = None,
               background: bool = True) -> Starlette:
    """Construye la aplicación. En pruebas: ``create_app(token='x', background=False)``."""
    state = State(store or pr.get_store(), token or secrets.token_urlsafe(24), instance or uuid.uuid4().hex)

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        task = None
        if background:
            try:
                await _run(importer.scan_known, state.store)
            except Exception as exc:  # noqa: BLE001
                log.warning("Importación inicial: %s", exc)
            task = asyncio.create_task(_background(state))
        try:
            yield
        finally:
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task

    api = [
        Route("/api/health", health),
        Route("/api/projects", projects),
        Route("/api/jobs", jobs_list),
        Route("/api/jobs/active", jobs_active),
        Route("/api/jobs/{job_id}", job_detail),
        Route("/api/jobs/{job_id}/events", job_events),
        Route("/api/events", events_poll),
        Route("/api/stream", stream),
        Route("/api/products", products_list),
        Route("/api/products/{pid:int}", product_info),
        Route("/api/products/{pid:int}/meta", product_meta),
        Route("/api/products/{pid:int}/thumb.png", product_thumb),
        Route("/api/products/{pid:int}/overlay.png", product_overlay),
        Route("/api/products/{pid:int}/overlay.json", product_overlay),
        Route("/api/products/{pid:int}/preview.png", product_preview),
        Route("/api/products/{pid:int}/geojson", product_geojson),
        Route("/api/products/{pid:int}/value", product_value),
        Route("/api/products/{pid:int}/file", product_file),
        Route("/api/actions/open", action_open, methods=["POST"]),
        Route("/api/import", action_import, methods=["POST"]),
    ]
    routes = [Route("/", index), *api, Mount("/static", StaticFiles(directory=STATIC_DIR), name="static")]
    app = Starlette(routes=routes, lifespan=lifespan,
                    exception_handlers={HTTPException: http_error, Exception: http_error})
    app.state.topo = state
    app.add_middleware(Guard, token=state.token)
    return app


# --------------------------------------------------------------------------- ejecución

def _bind(port: int, tries: int = 20) -> socket.socket:
    """Socket en 127.0.0.1 desde ``port`` hacia arriba (si está ocupado, el siguiente)."""
    last: OSError | None = None
    for p in range(port, port + tries):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name == "nt":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            s.bind(("127.0.0.1", p))
            s.listen(64)
            s.set_inheritable(True)
            return s
        except OSError as exc:
            last = exc
            s.close()
    raise OSError(f"No hay puertos libres entre {port} y {port + tries - 1}: {last}")


def _write_lock(info: dict[str, Any]) -> None:
    path = pr.ui_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"ui.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(info, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _clear_lock(instance: str) -> None:
    info = pr.read_ui_lock()
    if info and info.get("instance") == instance:
        with contextlib.suppress(OSError):
            pr.ui_lock_path().unlink()


def _setup_logging() -> None:
    handlers: list[logging.Handler] = []
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler(sys.stderr))
    else:  # pythonw sin consola
        pr.state_dir().mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(pr.state_dir() / "ui.log", encoding="utf-8"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s",
                        handlers=handlers)


def serve(port: int = DEFAULT_PORT, open_browser: bool = True) -> int:
    """Arranca el panel (bloquea hasta que se apaga). Devuelve el código de salida."""
    import uvicorn

    sock = _bind(port)
    real_port = sock.getsockname()[1]
    token = secrets.token_urlsafe(24)
    instance = uuid.uuid4().hex
    app = create_app(token=token, instance=instance)
    config = uvicorn.Config(app, log_level="warning", access_log=False, lifespan="on",
                            timeout_graceful_shutdown=2, log_config=None)
    server = uvicorn.Server(config)
    app.state.topo.server = server
    info = {"pid": os.getpid(), "port": real_port, "token": token, "instance": instance, "version": VERSION,
            "started": time.time(), "db": str(pr.db_path())}
    _write_lock(info)
    url = pr.dashboard_url(info)
    log.info("Panel de topo-mcp en %s (base %s)", url, pr.db_path())
    if open_browser:
        import webbrowser
        threading.Timer(0.8, lambda: webbrowser.open(url, new=2)).start()
    try:
        server.run(sockets=[sock])
    finally:
        _clear_lock(instance)
        sock.close()
    return 0


def main(argv: list[str] | None = None) -> None:
    """Comando ``topo-mcp-ui``."""
    parser = argparse.ArgumentParser(prog="topo-mcp-ui", description="Panel local de seguimiento de topo-mcp.")
    parser.add_argument("--port", type=int, default=int(os.environ.get("TOPO_MCP_UI_PORT", DEFAULT_PORT)),
                        help="puerto inicial (si está ocupado se prueba el siguiente); por defecto 8765")
    parser.add_argument("--no-browser", action="store_true", help="no abrir el navegador")
    parser.add_argument("--import", dest="imports", action="append", default=[], metavar="RUTA",
                        help="importar el jobs.jsonl de un proyecto (carpeta, topo_out o archivo); repetible")
    parser.add_argument("--import-only", action="store_true", help="importar y salir sin arrancar el panel")
    parser.add_argument("--db", help="ruta del almacén (equivale a TOPO_MCP_STATE_DB)")
    args = parser.parse_args(argv)
    if args.db:
        os.environ["TOPO_MCP_STATE_DB"] = str(Path(args.db).expanduser().resolve())
    _setup_logging()
    out = sys.stderr or open(os.devnull, "w")

    store = pr.get_store()
    for path in args.imports:
        try:
            st = importer.import_jsonl(store, path)
            print(f"Importado {st['file']}: {st['imported']} nuevos, {st['matched']} fusionados, "
                  f"{st['skipped']} ya estaban, {st['errors']} con error.", file=out)
        except FileNotFoundError as exc:
            print(str(exc), file=out)
    if args.import_only:
        return

    found = pr.running_dashboard()
    if found:
        info, _ = found
        url = pr.dashboard_url(info)
        print(f"El panel ya está en ejecución: {url}", file=out)
        if not args.no_browser:
            import webbrowser
            webbrowser.open(url, new=2)
        return
    sys.exit(serve(args.port, open_browser=not args.no_browser))


if __name__ == "__main__":
    main()
