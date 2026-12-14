"""Publicación del avance de las herramientas en un almacén compartido (SQLite en modo WAL).

Cada proceso MCP (Claude Desktop, Claude Code...) escribe aquí sus trabajos y eventos, y el panel
``topo-mcp-ui`` los lee para mostrarlos en vivo. ``jobs.jsonl`` sigue siendo el registro de
trazabilidad por proyecto: esta base es solo índice y estado en vivo, y se reconstruye desde ellos.

Uso dentro de una herramienta::

    with job("classify_ground", params={...}, inputs=[path]) as j:
        j.step("Leyendo metadatos", 0.05)
        j.step("SMRF sobre 12,4 M puntos", 0.15, expected_s=40, until=0.90)  # avance estimado (≈)
        ...
        j.output(out)
        j.metric("ground_pct", 61.2)

Reglas:
- Nunca interrumpe una herramienta: si la base falla se registra en el log (stderr) y se sigue.
- Si la herramienta lanza una excepción, el trabajo queda en 'error' con su mensaje y la
  excepción se relanza sin cambios.
- Los trabajos anidados (``process_terrain`` llama a ``clean_noise``, ``classify_ground``...)
  quedan como hijos del trabajo en curso mediante una ``ContextVar``.
- Al iniciar un trabajo de primer nivel se llama a ``ensure_dashboard()``, que arranca el panel
  en segundo plano y abre el navegador una sola vez (desactivable con TOPO_MCP_UI_AUTOOPEN=0).

Ubicación del almacén: ``%LOCALAPPDATA%\\topo-mcp\\estado.db`` en Windows,
``~/.local/share/topo-mcp/estado.db`` en macOS/Linux, o la ruta de ``TOPO_MCP_STATE_DB``.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

log = logging.getLogger("topo_mcp.progress")

BUSY_TIMEOUT_S = 5.0
ACTIVE_STATUSES = ("queued", "running")
FINAL_STATUSES = ("done", "error", "interrupted")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id            TEXT PRIMARY KEY,
    parent_id     TEXT,
    pid           INTEGER,
    client        TEXT,
    project_dir   TEXT,
    tool          TEXT NOT NULL,
    status        TEXT NOT NULL,      -- queued | running | done | error | interrupted
    step          TEXT,
    step_index    INTEGER DEFAULT 0,
    pct           REAL,               -- avance 0..1 declarado
    step_started  REAL,
    step_until    REAL,               -- avance esperado al terminar el paso (para el "≈")
    eta_s         REAL,               -- duración esperada del paso actual, en segundos
    started       REAL,
    ended         REAL,
    updated       REAL,
    params        TEXT,
    inputs        TEXT,
    pipeline      TEXT,
    result        TEXT,
    metrics       TEXT,
    error         TEXT,
    error_type    TEXT,
    source        TEXT DEFAULT 'live',  -- live | import
    import_key    TEXT UNIQUE
);
CREATE INDEX IF NOT EXISTS ix_jobs_project ON jobs(project_dir, started);
CREATE INDEX IF NOT EXISTS ix_jobs_status  ON jobs(status);
CREATE INDEX IF NOT EXISTS ix_jobs_parent  ON jobs(parent_id);
CREATE INDEX IF NOT EXISTS ix_jobs_updated ON jobs(updated);

CREATE TABLE IF NOT EXISTS events (
    seq     INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id  TEXT,
    ts      REAL NOT NULL,
    kind    TEXT NOT NULL,   -- job.created | job.step | job.metric | job.warning | product.added
                             -- | job.done | job.error | job.interrupted | job.imported
    step    TEXT,
    pct     REAL,
    msg     TEXT,
    data    TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_job ON events(job_id, seq);

CREATE TABLE IF NOT EXISTS products (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      TEXT,
    project_dir TEXT,
    path        TEXT NOT NULL,
    kind        TEXT,
    size        INTEGER,
    mtime       REAL,
    created     REAL,
    UNIQUE(job_id, path)
);
CREATE INDEX IF NOT EXISTS ix_products_project ON products(project_dir, kind);
CREATE INDEX IF NOT EXISTS ix_products_path    ON products(path);

CREATE TABLE IF NOT EXISTS projects (
    dir           TEXT PRIMARY KEY,
    name          TEXT,
    first_seen    REAL,
    last_seen     REAL,
    jsonl_offset  INTEGER DEFAULT 0,
    jsonl_size    INTEGER DEFAULT 0
);
"""


# --------------------------------------------------------------------------- rutas

def state_dir() -> Path:
    """Carpeta del estado compartido (base, ui.json, caché de vistas y log del panel)."""
    env = os.environ.get("TOPO_MCP_STATE_DB")
    if env:
        return Path(env).expanduser().resolve().parent
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "topo-mcp"
    return Path.home() / ".local" / "share" / "topo-mcp"


def db_path() -> Path:
    env = os.environ.get("TOPO_MCP_STATE_DB")
    return Path(env).expanduser().resolve() if env else state_dir() / "estado.db"


def ui_lock_path() -> Path:
    """Archivo con {pid, port, token, version} del panel en ejecución (junto a la base)."""
    return db_path().with_name("ui.json")


def norm_path(p: str | os.PathLike[str]) -> str:
    """Ruta absoluta normalizada. ``realpath`` devuelve en Windows las mayúsculas reales de la
    parte existente, así que la misma carpeta escrita de dos formas se registra igual."""
    try:
        s = os.path.realpath(os.fspath(p))
    except (OSError, ValueError):
        s = os.path.normpath(os.path.abspath(os.fspath(p)))
    if os.name == "nt" and len(s) > 1 and s[1] == ":":
        s = s[0].upper() + s[1:]
    return s


def project_of(path: str | os.PathLike[str]) -> str:
    """Carpeta topo_out que corresponde a un insumo o producto, sin crearla.

    Reproduce la regla de ``workspace.output_dir``: TOPO_MCP_WORKDIR/topo_out si está definida;
    si no, la carpeta del archivo cuando ya es topo_out, o <carpeta>/topo_out.
    """
    env = os.environ.get("TOPO_MCP_WORKDIR")
    if env:
        return norm_path(Path(env).expanduser() / "topo_out")
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = Path.cwd() / p
    parent = p.parent
    return norm_path(parent if parent.name.lower() == "topo_out" else parent / "topo_out")


# --------------------------------------------------------------------------- tipos de producto

CLOUD_EXTS = (".copc.laz", ".laz", ".las", ".e57", ".ply", ".pcd", ".xyz", ".bpf", ".pts", ".ptx")
RASTER_EXTS = (".tif", ".tiff", ".vrt", ".img", ".asc")
VECTOR_EXTS = (".gpkg", ".shp", ".geojson", ".json", ".dxf", ".kml")

KIND_LABELS = {
    "cloud": "Nube de puntos", "dtm": "MDT", "dsm": "MDS", "chm": "Altura de objetos",
    "intensity": "Intensidad", "confidence": "Confianza", "diff": "Cambios", "raster": "Ráster",
    "gaps": "Huecos", "contours": "Curvas de nivel", "vector": "Vector", "png": "Imagen",
    "profile": "Perfil", "csv": "Tabla", "other": "Otro",
}


def product_kind(path: str | os.PathLike[str]) -> str:
    """Tipo de producto deducido de los sufijos que genera ``workspace.new_output``."""
    name = Path(path).name.lower()
    if name.endswith(CLOUD_EXTS):
        return "cloud"
    stem = name.rsplit(".", 1)[0]
    if name.endswith(RASTER_EXTS):
        if "_confianza" in stem:
            return "confidence"
        if "_cambios" in stem or "_diferencia" in stem:
            return "diff"
        for k in ("dsm", "chm", "intensity", "dtm"):
            if f"_{k}_" in stem or stem.endswith(f"_{k}") or stem.startswith(f"{k}_"):
                return k
        if "_refinado" in stem:
            return "dtm"
        return "raster"
    if name.endswith(VECTOR_EXTS):
        if "_huecos" in stem:
            return "gaps"
        if "_curvas_" in stem or stem.startswith("curvas_"):
            return "contours"
        return "vector"
    if name.endswith(".png"):
        return "png"
    if name.endswith(".csv"):
        return "profile" if "_perfil" in stem else "csv"
    if name.endswith(".txt"):
        return "cloud" if "_xyz" in stem else "other"
    return "other"


# --------------------------------------------------------------------------- almacén

def _dumps(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, default=str)


def _is_busy(exc: sqlite3.OperationalError) -> bool:
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


class Store:
    """Acceso al almacén SQLite. Cada operación abre una conexión corta (seguro entre hilos y
    procesos); las escrituras usan ``BEGIN IMMEDIATE`` para no bloquearse al subir de nivel."""

    def __init__(self, path: str | os.PathLike[str] | None = None):
        self.path = Path(path) if path else db_path()
        self._ready = False
        self._init_lock = threading.Lock()

    # -- conexión
    def _init(self) -> None:
        with self._init_lock:
            if self._ready:
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # Con la base recién creada (aún en modo DELETE), si otro proceso tiene una escritura
            # en curso, el paso a WAL y el esquema fallan AL INSTANTE con «database is locked»:
            # SQLite no llama al busy_timeout en ese caso. Ocurre cuando dos procesos arrancan a la
            # vez (servidor y panel, o dos clientes MCP). Se reintenta hasta BUSY_TIMEOUT_S.
            deadline = time.monotonic() + BUSY_TIMEOUT_S
            delay = 0.01
            while True:
                con = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_S, isolation_level=None)
                try:
                    con.execute(f"PRAGMA busy_timeout={int(BUSY_TIMEOUT_S * 1000)}")
                    if con.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                        con.execute("PRAGMA journal_mode=WAL")
                    con.executescript(_SCHEMA)
                    break
                except sqlite3.OperationalError as exc:
                    if not _is_busy(exc) or time.monotonic() >= deadline:
                        raise
                finally:
                    con.close()
                time.sleep(delay)
                delay = min(delay * 2, 0.25)
            self._ready = True

    def connect(self) -> sqlite3.Connection:
        if not self._ready:
            self._init()
        con = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_S, isolation_level=None,
                              check_same_thread=False)
        con.row_factory = sqlite3.Row
        con.execute(f"PRAGMA busy_timeout={int(BUSY_TIMEOUT_S * 1000)}")
        con.execute("PRAGMA synchronous=NORMAL")
        return con

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        con = self.connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            yield con
            con.execute("COMMIT")
        except BaseException:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            con.close()

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        con = self.connect()
        try:
            yield con
        finally:
            con.close()

    # -- operaciones comunes
    @staticmethod
    def emit(con: sqlite3.Connection, job_id: str | None, kind: str, step: str | None = None,
             pct: float | None = None, msg: str | None = None, data: Any = None,
             ts: float | None = None) -> int:
        cur = con.execute(
            "INSERT INTO events(job_id, ts, kind, step, pct, msg, data) VALUES (?,?,?,?,?,?,?)",
            (job_id, ts or time.time(), kind, step, pct, msg, _dumps(data)))
        return int(cur.lastrowid)

    @staticmethod
    def touch_project(con: sqlite3.Connection, directory: str | None, ts: float | None = None) -> None:
        if not directory:
            return
        ts = ts or time.time()
        name = Path(directory).parent.name if Path(directory).name.lower() == "topo_out" else Path(directory).name
        con.execute(
            "INSERT INTO projects(dir, name, first_seen, last_seen) VALUES (?,?,?,?) "
            "ON CONFLICT(dir) DO UPDATE SET last_seen = MAX(COALESCE(last_seen, 0), excluded.last_seen)",
            (directory, name or directory, ts, ts))

    @staticmethod
    def add_product(con: sqlite3.Connection, job_id: str | None, path: str, kind: str | None = None,
                    project_dir: str | None = None, ts: float | None = None) -> int | None:
        p = norm_path(path)
        try:
            st = os.stat(p)
            size, mtime = st.st_size, st.st_mtime
        except OSError:
            size = mtime = None
        con.execute(
            "INSERT INTO products(job_id, project_dir, path, kind, size, mtime, created) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(job_id, path) DO UPDATE SET "
            "size = excluded.size, mtime = excluded.mtime, kind = COALESCE(excluded.kind, kind)",
            (job_id, project_dir or project_of(p), p, kind or product_kind(p), size, mtime,
             ts or time.time()))
        row = con.execute("SELECT id FROM products WHERE job_id IS ? AND path = ?", (job_id, p)).fetchone()
        return int(row[0]) if row else None


_store: Store | None = None
_store_lock = threading.Lock()


def get_store() -> Store:
    """Almacén del proceso; se recrea si cambia TOPO_MCP_STATE_DB (útil en pruebas)."""
    global _store
    path = db_path()
    with _store_lock:
        if _store is None or _store.path != path:
            _store = Store(path)
        return _store


_warned: set[str] = set()


def _warn(what: str, exc: BaseException) -> None:
    """Registra un fallo del almacén sin interrumpir la herramienta (una vez por tipo)."""
    key = f"{what}:{type(exc).__name__}"
    if key in _warned:
        log.debug("progress: %s falló: %s", what, exc)
        return
    _warned.add(key)
    log.warning("progress: no se pudo %s (%s: %s); la herramienta continúa.", what, type(exc).__name__, exc)


# --------------------------------------------------------------------------- trabajos

_current: ContextVar[Job | None] = ContextVar("topo_mcp_progress_job", default=None)


def _client_name() -> str | None:
    return os.environ.get("TOPO_MCP_CLIENT") or None


class Job:
    """Trabajo en curso. Todos los métodos son tolerantes a fallos del almacén."""

    #: intervalo mínimo entre escrituras de avance dentro de un mismo paso
    THROTTLE_S = 0.25

    def __init__(self, tool: str, params: dict[str, Any] | None = None,
                 inputs: Iterable[str | os.PathLike[str]] | None = None,
                 parent: Job | None = None, store: Store | None = None):
        self.id = uuid.uuid4().hex
        self.tool = tool
        self.params = dict(params or {})
        self.inputs = [norm_path(p) for p in (inputs or []) if p]
        self.parent = parent
        self.store = store or get_store()
        self.project_dir: str | None = project_of(self.inputs[0]) if self.inputs else (
            parent.project_dir if parent else None)
        self.started = time.time()
        self.step_label: str | None = None
        self.step_index = 0
        self.pct: float | None = None
        self._outputs: list[str] = []
        self._metrics: dict[str, Any] = {}
        self._last_write = 0.0

    @property
    def products(self) -> list[str]:
        """Rutas registradas con ``output()``."""
        return list(self._outputs)

    # -- utilidades internas
    def _safe(self, what: str, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        try:
            with self.store.write() as con:
                return fn(con)
        except Exception as exc:  # noqa: BLE001 - el almacén nunca debe tumbar una herramienta
            _warn(what, exc)
            return None

    def _start(self) -> None:
        def run(con: sqlite3.Connection) -> None:
            con.execute(
                "INSERT INTO jobs(id, parent_id, pid, client, project_dir, tool, status, pct, started, "
                "updated, params, inputs, step_index, source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0,'live')",
                (self.id, self.parent.id if self.parent else None, os.getpid(), _client_name(),
                 self.project_dir, self.tool, "running", 0.0, self.started, self.started,
                 _dumps(self.params), _dumps(self.inputs)))
            Store.touch_project(con, self.project_dir, self.started)
            Store.emit(con, self.id, "job.created", pct=0.0, ts=self.started,
                       data={"tool": self.tool, "parent_id": self.parent.id if self.parent else None})
        self._safe("registrar el trabajo", run)

    # -- API pública
    def step(self, label: str, pct: float | None = None, expected_s: float | None = None,
             until: float | None = None) -> None:
        """Marca el inicio de un paso.

        pct: avance global (0 a 1) al empezar el paso. expected_s: duración esperada del paso;
        con ``until`` (avance al terminarlo) el panel interpola la barra y la marca con "≈".
        """
        now = time.time()
        pct = None if pct is None else min(max(float(pct), 0.0), 1.0)
        until = None if until is None else min(max(float(until), 0.0), 1.0)
        same = label == self.step_label
        if not same:
            self.step_index += 1
        self.step_label = label
        if pct is not None:
            self.pct = pct
        if same and expected_s is None and now - self._last_write < self.THROTTLE_S:
            return  # avance fino dentro del mismo paso: se agrupa para no saturar la base
        self._last_write = now

        def run(con: sqlite3.Connection) -> None:
            con.execute(
                "UPDATE jobs SET step = ?, step_index = ?, pct = COALESCE(?, pct), step_started = "
                "CASE WHEN ? THEN step_started ELSE ? END, step_until = ?, eta_s = ?, updated = ? "
                "WHERE id = ?",
                (label, self.step_index, pct, same, now, until, expected_s, now, self.id))
            Store.emit(con, self.id, "job.step", step=label, pct=self.pct, ts=now,
                       data={"index": self.step_index, "expected_s": expected_s, "until": until}
                       if (expected_s is not None or until is not None) else {"index": self.step_index})
        self._safe("registrar el paso", run)

    def progress(self, pct: float) -> None:
        """Actualiza solo el porcentaje del paso actual (agrupado cada 0,25 s)."""
        self.step(self.step_label or self.tool, pct)

    def substeps(self, lo: float, hi: float) -> Callable[[str, float], None]:
        """Retrollamada ``on_step(label, fraccion)`` que mapea 0..1 al tramo [lo, hi] del trabajo.
        Pensada para ``quality.analyze(..., on_step=j.substeps(0.6, 0.9))``."""
        def on_step(label: str, frac: float | None = None) -> None:
            f = 0.0 if frac is None else min(max(float(frac), 0.0), 1.0)
            self.step(label, lo + (hi - lo) * f)
        return on_step

    def output(self, path: str | os.PathLike[str], kind: str | None = None) -> str:
        """Registra un producto del trabajo. Devuelve la ruta tal como se recibió."""
        p = norm_path(path)
        if p not in self._outputs:
            self._outputs.append(p)
        if self.project_dir is None:
            self.project_dir = project_of(p)

        def run(con: sqlite3.Connection) -> None:
            pid = Store.add_product(con, self.id, p, kind, self.project_dir)
            con.execute("UPDATE jobs SET project_dir = COALESCE(project_dir, ?), updated = ? WHERE id = ?",
                        (self.project_dir, time.time(), self.id))
            Store.touch_project(con, self.project_dir)
            Store.emit(con, self.id, "product.added", msg=Path(p).name,
                       data={"product_id": pid, "path": p, "kind": kind or product_kind(p)})
        self._safe("registrar el producto", run)
        return os.fspath(path)

    def outputs(self, paths: Iterable[str | os.PathLike[str]]) -> None:
        for p in paths:
            self.output(p)

    def metric(self, key: str, value: Any) -> None:
        """Guarda una métrica visible en el panel (p. ej. measured_pct, rms_change_m)."""
        self._metrics[key] = value
        snapshot = dict(self._metrics)

        def run(con: sqlite3.Connection) -> None:
            con.execute("UPDATE jobs SET metrics = ?, updated = ? WHERE id = ?",
                        (_dumps(snapshot), time.time(), self.id))
            Store.emit(con, self.id, "job.metric", msg=key, data={"key": key, "value": value})
        self._safe("registrar la métrica", run)

    def metrics(self, values: dict[str, Any] | None = None, **kw: Any) -> None:
        for k, v in {**(values or {}), **kw}.items():
            self.metric(k, v)

    def result(self, value: Any) -> None:
        """Resultado completo de la herramienta (el mismo dict que va a jobs.jsonl)."""
        self._safe("guardar el resultado", lambda con: con.execute(
            "UPDATE jobs SET result = ?, updated = ? WHERE id = ?", (_dumps(value), time.time(), self.id)))

    def pipeline(self, stages: Any) -> None:
        """Pipeline PDAL usado (se muestra formateado en el detalle)."""
        self._safe("guardar el pipeline", lambda con: con.execute(
            "UPDATE jobs SET pipeline = ?, updated = ? WHERE id = ?", (_dumps(stages), time.time(), self.id)))

    def warning(self, message: str) -> None:
        self._safe("registrar la advertencia",
                   lambda con: Store.emit(con, self.id, "job.warning", step=self.step_label, msg=str(message)))

    # -- cierre
    def _finish(self, status: str, error: BaseException | None = None) -> None:
        now = time.time()
        msg = None
        etype = None
        if error is not None:
            msg = str(error) or type(error).__name__
            etype = type(error).__name__

        def run(con: sqlite3.Connection) -> None:
            con.execute(
                "UPDATE jobs SET status = ?, ended = ?, updated = ?, pct = CASE WHEN ? = 'done' THEN 1.0 "
                "ELSE pct END, error = ?, error_type = ?, step_until = NULL, eta_s = NULL WHERE id = ?",
                (status, now, now, status, msg, etype, self.id))
            Store.emit(con, self.id, f"job.{status}", step=self.step_label,
                       pct=1.0 if status == "done" else self.pct, msg=msg, ts=now,
                       data={"seconds": round(now - self.started, 2), "error_type": etype})
        self._safe("cerrar el trabajo", run)


class _NullJob(Job):
    """Trabajo inerte que se devuelve cuando no hay ninguno activo: no escribe nada."""

    def __init__(self) -> None:
        super().__init__("", store=Store(os.devnull))  # el almacén es perezoso: nunca se abre

    def _safe(self, what: str, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        return None


NULL_JOB = _NullJob()


def current() -> Job:
    """Trabajo activo en este contexto, o uno inerte si no hay ninguno (nunca ``None``)."""
    return _current.get() or NULL_JOB


@contextmanager
def job(tool: str, params: dict[str, Any] | None = None,
        inputs: Iterable[str | os.PathLike[str]] | None = None, *, dashboard: bool = True) -> Iterator[Job]:
    """Crea un trabajo 'running', lo hace hijo del trabajo activo y lo cierra al salir.

    Al salir sin error queda 'done'; con una excepción queda 'error' (o 'interrupted' si fue
    una interrupción del proceso) con el mensaje, y la excepción se relanza.
    ``dashboard=False`` registra el trabajo sin abrir el panel (para consultas rápidas como
    inspect_cloud o job_history).
    """
    parent = _current.get()
    if parent is None and dashboard:
        try:
            ensure_dashboard()
        except Exception as exc:  # noqa: BLE001
            _warn("abrir el panel", exc)
    try:
        j = Job(tool, params, inputs, parent=parent)
    except Exception as exc:  # noqa: BLE001 - p. ej. una ruta inválida en inputs
        _warn("crear el trabajo", exc)
        j = Job(tool, params, None, parent=parent)
    j._start()
    token = _current.set(j)
    try:
        yield j
    except Exception as exc:
        j._finish("error", exc)
        raise
    except BaseException as exc:  # KeyboardInterrupt, SystemExit, cancelación
        j._finish("interrupted", exc)
        raise
    else:
        j._finish("done")
    finally:
        _current.reset(token)


# --------------------------------------------------------------------------- procesos

def pid_alive(pid: int | None) -> bool:
    """True si el proceso existe (en Windows sin depender de psutil)."""
    if not pid or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # acceso denegado: existe pero es de otro usuario
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


# --------------------------------------------------------------------------- panel

_dash_lock = threading.Lock()
_dash_opened_for: str | None = None   # instancia del panel para la que este proceso ya abrió pestaña
_dash_checked = 0.0


def read_ui_lock() -> dict[str, Any] | None:
    try:
        return json.loads(ui_lock_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _probe(info: dict[str, Any], timeout: float = 1.0) -> dict[str, Any] | None:
    """Consulta /api/health del panel descrito en ui.json; None si no responde como debe."""
    import urllib.request

    port = info.get("port")
    if not port:
        return None
    req = urllib.request.Request(f"http://127.0.0.1:{int(port)}/api/health",
                                 headers={"X-Topo-Token": str(info.get("token", ""))})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # nunca por proxy
    try:
        with opener.open(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            health = json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError):
        return None
    if health.get("instance") != info.get("instance"):
        return None
    return health


def running_dashboard() -> tuple[dict[str, Any], dict[str, Any]] | None:
    """(info de ui.json, health) del panel en ejecución, o None."""
    info = read_ui_lock()
    if not info or not pid_alive(info.get("pid")):
        return None
    health = _probe(info)
    return (info, health) if health else None


def dashboard_url(info: dict[str, Any], path: str = "/") -> str:
    return f"http://127.0.0.1:{int(info['port'])}{path}?token={info['token']}"


def _launch_dashboard() -> None:
    """Lanza ``python -m topo_mcp.ui --no-browser`` desacoplado de este proceso."""
    exe = Path(sys.executable)
    if os.name == "nt":
        pyw = exe.with_name("pythonw.exe")
        if pyw.exists():
            exe = pyw
    env = os.environ.copy()
    env["TOPO_MCP_STATE_DB"] = str(db_path())
    pkg_parent = str(Path(__file__).resolve().parents[1])
    env["PYTHONPATH"] = pkg_parent + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    sdir = state_dir()
    sdir.mkdir(parents=True, exist_ok=True)
    logf = open(sdir / "ui.log", "ab")  # noqa: SIM115 - lo hereda el proceso hijo
    kwargs: dict[str, Any] = dict(stdin=subprocess.DEVNULL, stdout=logf, stderr=logf, env=env,
                                  cwd=str(sdir), close_fds=True)
    try:
        if os.name == "nt":
            base = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
            try:  # que el panel sobreviva al cerrar Claude (si el Job de Windows lo permite)
                subprocess.Popen([str(exe), "-m", "topo_mcp.ui", "--no-browser"],
                                 creationflags=base | subprocess.CREATE_BREAKAWAY_FROM_JOB, **kwargs)
            except OSError:
                subprocess.Popen([str(exe), "-m", "topo_mcp.ui", "--no-browser"], creationflags=base, **kwargs)
        else:
            subprocess.Popen([str(exe), "-m", "topo_mcp.ui", "--no-browser"], start_new_session=True, **kwargs)
    finally:
        logf.close()


def _start_or_find(timeout: float = 20.0) -> tuple[dict[str, Any], dict[str, Any]] | None:
    found = running_dashboard()
    if found:
        return found
    starting = db_path().with_name("ui.starting")
    owner = False
    try:
        starting.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(starting, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        owner = True
    except FileExistsError:
        try:  # otro proceso MCP lo está lanzando; si el aviso es viejo, se toma el relevo
            if time.time() - starting.stat().st_mtime > timeout:
                starting.unlink(missing_ok=True)
                return _start_or_find(timeout)
        except OSError:
            pass
    try:
        if owner:
            _launch_dashboard()
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(0.25)
            found = running_dashboard()
            if found:
                return found
        log.warning("progress: el panel no respondió en %.0f s; revisa %s", timeout, state_dir() / "ui.log")
        return None
    finally:
        if owner:
            starting.unlink(missing_ok=True)


def _open_browser(url: str) -> None:
    import webbrowser
    webbrowser.open(url, new=2)


def _ensure_dashboard_sync(force_open: bool) -> str | None:
    global _dash_opened_for, _dash_checked
    with _dash_lock:
        found = _start_or_find()
        _dash_checked = time.time()
        if not found:
            return None
        info, health = found
        url = dashboard_url(info)
        instance = str(info.get("instance"))
        if force_open or (_dash_opened_for != instance and not health.get("clients")):
            _open_browser(url)
        # Ya hay una pestaña conectada (de este u otro cliente) o se acaba de abrir: no repetir.
        _dash_opened_for = instance
        return url


def ensure_dashboard(block: bool = False, force_open: bool = False) -> str | None:
    """Arranca el panel si no está en ejecución y abre el navegador una vez por instancia.

    - Sin efecto si TOPO_MCP_UI_AUTOOPEN=0 (salvo ``force_open``, para una herramienta explícita).
    - Por defecto trabaja en un hilo en segundo plano y devuelve None de inmediato, para no
      retrasar la herramienta. Con ``block=True`` espera y devuelve la URL (o None si falló).
    - No abre una pestaña nueva si este proceso ya abrió una para la misma instancia del panel,
      ni si el panel ya tiene navegadores conectados.
    """
    if not force_open and os.environ.get("TOPO_MCP_UI_AUTOOPEN", "1").strip() == "0":
        return None
    if block:
        try:
            return _ensure_dashboard_sync(force_open)
        except Exception as exc:  # noqa: BLE001
            _warn("abrir el panel", exc)
            return None
    if not force_open and _dash_opened_for and time.time() - _dash_checked < 30:
        return None  # comprobado hace poco: evita sondear el panel en cada subtrabajo

    def worker() -> None:
        try:
            _ensure_dashboard_sync(force_open)
        except Exception as exc:  # noqa: BLE001
            _warn("abrir el panel", exc)

    threading.Thread(target=worker, name="topo-mcp-ui-start", daemon=True).start()
    return None
