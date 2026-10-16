"""Registra topo-mcp en Claude Desktop (claude_desktop_config.json).

Claude Desktop guarda su configuración en memoria y la reescribe al cambiar preferencias
o al cerrarse, así que una edición hecha con la app abierta se pierde. Este script:
  1. espera a que Claude Desktop esté cerrado (con --wait),
  2. hace copia de seguridad y agrega/actualiza mcpServers.topo,
  3. vuelve a abrir Claude Desktop (con --relaunch).

Uso:  pythonw register_desktop.py --wait --relaunch
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CFG = Path(os.environ["APPDATA"]) / "Claude" / "claude_desktop_config.json"
DESKTOP_DIR = Path(os.environ["LOCALAPPDATA"]) / "AnthropicClaude"
LOG = ROOT / "register_desktop.log"


def log(msg: str) -> None:
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")


def desktop_running() -> bool:
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "(Get-Process claude -ErrorAction SilentlyContinue | "
         f"Where-Object {{ $_.Path -like '{DESKTOP_DIR}*' }}).Count"],
        capture_output=True, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return out.stdout.strip() not in ("", "0")


def register() -> None:
    data = json.loads(CFG.read_text(encoding="utf-8")) if CFG.exists() else {}
    if CFG.exists():
        backup = CFG.with_name(CFG.name + ".bak-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(CFG, backup)
        log(f"copia de seguridad: {backup}")
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    data.setdefault("mcpServers", {})["topo"] = {
        "command": str(python),
        "args": ["-m", "topo_mcp.server"],
        "env": {"PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "utf-8"},
    }
    tmp = CFG.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    json.loads(tmp.read_text(encoding="utf-8"))
    os.replace(tmp, CFG)
    log(f"topo registrado en {CFG}")


def relaunch() -> None:
    exes = sorted(glob.glob(str(DESKTOP_DIR / "app-*" / "claude.exe")), reverse=True)
    target = DESKTOP_DIR / "claude.exe"
    exe = str(target) if target.exists() else (exes[0] if exes else None)
    if exe:
        subprocess.Popen([exe], creationflags=subprocess.DETACHED_PROCESS, close_fds=True)
        log(f"Claude Desktop relanzado: {exe}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wait", action="store_true", help="esperar a que se cierre Claude Desktop")
    ap.add_argument("--relaunch", action="store_true", help="abrir Claude Desktop al terminar")
    ap.add_argument("--timeout", type=int, default=6 * 3600)
    args = ap.parse_args()

    if desktop_running():
        if not args.wait:
            sys.exit("Claude Desktop está abierto: ciérralo (icono de la bandeja > Quit) o usa --wait.")
        log("esperando a que se cierre Claude Desktop...")
        start = time.time()
        while desktop_running():
            if time.time() - start > args.timeout:
                log("tiempo de espera agotado; no se modificó nada")
                return
            time.sleep(2)
        time.sleep(3)  # deja terminar la escritura final de la app
    register()
    if args.relaunch:
        relaunch()


if __name__ == "__main__":
    main()
