"""Comprobación de la instalación y registro de topo-mcp en Claude Code / Claude Desktop.

    topo-mcp-setup check                 # verifica dependencias y arranca el servidor
    topo-mcp-setup code                  # registra en Claude Code (alcance de usuario)
    topo-mcp-setup desktop [--wait]      # registra en Claude Desktop (con la app cerrada)
    topo-mcp-setup all                   # check + code + desktop

El servidor se registra con el intérprete de Python que ejecuta este comando, así que basta
con lanzarlo desde el entorno conda donde se instaló topo-mcp.
"""

from __future__ import annotations

import argparse
import asyncio
import glob
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

SERVER_NAME = "topo"
SYSTEM = platform.system()


def server_spec() -> dict:
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe":  # el servidor necesita stdio
        python = python.with_name("python.exe")
    return {"command": str(python), "args": ["-m", "topo_mcp.server"],
            "env": {"PYTHONIOENCODING": "utf-8"}}


# --------------------------------------------------------------------------- check

def check() -> bool:
    ok = True

    def line(label: str, good: bool, detail: str = "") -> None:
        nonlocal ok
        ok &= good
        print(f"  [{'OK' if good else 'FALLA'}] {label}{(' - ' + detail) if detail else ''}")

    print("Comprobando la instalación de topo-mcp")
    print(f"  Python: {sys.executable} ({platform.python_version()})")
    from . import env
    env.configure()
    for mod, attr in (("pdal", "__version__"), ("osgeo.gdal", "__version__"), ("rasterio", "__version__"),
                      ("pyproj", "__version__"), ("shapely", "__version__"), ("scipy", "__version__"),
                      ("matplotlib", "__version__"), ("mcp", None)):
        try:
            m = __import__(mod, fromlist=["x"])
            line(mod, True, str(getattr(m, attr, "")) if attr else "")
        except Exception as e:  # noqa: BLE001
            line(mod, False, str(e))
    exe = shutil.which("pdal")
    line("pdal (CLI)", bool(exe), exe or "no encontrado en PATH del entorno")
    try:
        n = asyncio.run(_probe_server())
        line("servidor MCP", n > 0, f"{n} herramientas por stdio")
    except Exception as e:  # noqa: BLE001
        line("servidor MCP", False, repr(e))
    from . import viewers
    for app in ("qgis", "cloudcompare"):
        p = viewers.find_app(app)
        print(f"  [{'OK' if p else '--'}] {app} (opcional){' - ' + p if p else ' - no encontrado'}")
    print("Todo listo." if ok else "Hay fallos: revisa docs/instalacion.md.")
    return ok


async def _probe_server() -> int:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    spec = server_spec()
    params = StdioServerParameters(command=spec["command"], args=spec["args"],
                                   env={**os.environ, **spec["env"]}, cwd=str(Path.home()))
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            return len((await s.list_tools()).tools)


# --------------------------------------------------------------------------- Claude Code

def register_code(scope: str, dry_run: bool) -> bool:
    claude = shutil.which("claude")
    spec = server_spec()
    # -e es variádico en la CLI: va después del nombre y justo antes de "--".
    add = ["mcp", "add", "--scope", scope, SERVER_NAME]
    for k, v in spec["env"].items():
        add += ["-e", f"{k}={v}"]
    add += ["--", spec["command"], *spec["args"]]
    if not claude:
        print("No encontré la CLI 'claude'. Ejecuta esto donde esté instalada:")
        print("  claude " + " ".join(f'"{a}"' if " " in a else a for a in add))
        return False
    if dry_run:
        print("[simulación] claude " + " ".join(add))
        return True
    subprocess.run([claude, "mcp", "remove", SERVER_NAME, "--scope", scope],
                   capture_output=True, text=True)
    res = subprocess.run([claude, *add], capture_output=True, text=True)
    print(res.stdout.strip() or res.stderr.strip())
    if res.returncode == 0:
        print(f"Registrado en Claude Code (alcance '{scope}'). Abre una sesión nueva para usarlo.")
    return res.returncode == 0


# --------------------------------------------------------------------------- Claude Desktop

def desktop_config_path() -> Path:
    if SYSTEM == "Windows":
        return Path(os.environ["APPDATA"]) / "Claude" / "claude_desktop_config.json"
    if SYSTEM == "Darwin":
        return Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    return Path.home() / ".config" / "Claude" / "claude_desktop_config.json"


def desktop_running() -> bool:
    if SYSTEM == "Windows":
        base = Path(os.environ.get("LOCALAPPDATA", "")) / "AnthropicClaude"
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-Process claude -ErrorAction SilentlyContinue | "
             f"Where-Object {{ $_.Path -like '{base}*' }}).Count"],
            capture_output=True, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return out.stdout.strip() not in ("", "0")
    out = subprocess.run(["pgrep", "-x", "Claude"], capture_output=True)
    return out.returncode == 0


def relaunch_desktop() -> None:
    if SYSTEM == "Windows":
        base = Path(os.environ.get("LOCALAPPDATA", "")) / "AnthropicClaude"
        exe = base / "claude.exe"
        if not exe.exists():
            hits = sorted(glob.glob(str(base / "app-*" / "claude.exe")), reverse=True)
            exe = Path(hits[0]) if hits else None
        if exe:
            subprocess.Popen([str(exe)], creationflags=subprocess.DETACHED_PROCESS, close_fds=True)
    elif SYSTEM == "Darwin":
        subprocess.Popen(["open", "-a", "Claude"])


def register_desktop(wait: bool, relaunch: bool, dry_run: bool, timeout: int = 6 * 3600) -> bool:
    cfg = desktop_config_path()
    if desktop_running() and not dry_run:
        if not wait:
            print("Claude Desktop está abierto y sobrescribiría el cambio al cerrarse.")
            print("Ciérralo por completo (bandeja del sistema → Quit) y repite, o usa --wait.")
            return False
        print("Esperando a que se cierre Claude Desktop...")
        start = time.time()
        while desktop_running():
            if time.time() - start > timeout:
                print("Tiempo de espera agotado; no se modificó nada.")
                return False
            time.sleep(2)
        time.sleep(3)  # deja terminar la escritura final de la app
    data = json.loads(cfg.read_text(encoding="utf-8")) if cfg.exists() else {}
    data.setdefault("mcpServers", {})[SERVER_NAME] = server_spec()
    if dry_run:
        print(f"[simulación] {cfg}\n" + json.dumps({"mcpServers": {SERVER_NAME: server_spec()}}, indent=2))
        return True
    cfg.parent.mkdir(parents=True, exist_ok=True)
    if cfg.exists():
        backup = cfg.with_name(cfg.name + ".bak-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(cfg, backup)
        print(f"Copia de seguridad: {backup}")
    tmp = cfg.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    json.loads(tmp.read_text(encoding="utf-8"))
    os.replace(tmp, cfg)
    print(f"Registrado en Claude Desktop: {cfg}")
    if relaunch:
        relaunch_desktop()
    return True


# --------------------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="topo-mcp-setup", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="verifica dependencias y que el servidor arranca")
    c = sub.add_parser("code", help="registra en Claude Code")
    c.add_argument("--scope", choices=["user", "local", "project"], default="user")
    d = sub.add_parser("desktop", help="registra en Claude Desktop")
    d.add_argument("--wait", action="store_true", help="esperar a que se cierre la app")
    d.add_argument("--relaunch", action="store_true", help="abrir la app al terminar")
    a = sub.add_parser("all", help="check + code + desktop")
    a.add_argument("--wait", action="store_true")
    a.add_argument("--relaunch", action="store_true")
    for p in (c, d, a):
        p.add_argument("--dry-run", action="store_true", help="muestra qué haría sin cambiar nada")
    args = ap.parse_args(argv)

    if args.cmd == "check":
        sys.exit(0 if check() else 1)
    if args.cmd == "code":
        sys.exit(0 if register_code(args.scope, args.dry_run) else 1)
    if args.cmd == "desktop":
        sys.exit(0 if register_desktop(args.wait, args.relaunch, args.dry_run) else 1)
    ok = check()
    ok &= register_code("user", args.dry_run)
    ok &= register_desktop(args.wait, args.relaunch, args.dry_run)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
