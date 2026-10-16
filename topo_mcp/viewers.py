"""Abre productos en QGIS o CloudCompare instalados localmente."""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
from pathlib import Path

from .workspace import ToolError

_CANDIDATES = {
    "qgis": [
        r"C:\Program Files\QGIS*\bin\qgis-ltr-bin.exe",
        r"C:\Program Files\QGIS*\bin\qgis-bin.exe",
        r"C:\OSGeo4W\bin\qgis-ltr-bin.exe",
        r"C:\OSGeo4W\bin\qgis-bin.exe",
        "/Applications/QGIS*.app/Contents/MacOS/QGIS",
        "/usr/bin/qgis",
    ],
    "cloudcompare": [
        r"C:\Program Files\CloudCompare\CloudCompare.exe",
        r"C:\Program Files*\CloudCompare*\CloudCompare.exe",
        "/Applications/CloudCompare.app/Contents/MacOS/CloudCompare",
        "/usr/bin/cloudcompare", "/snap/bin/cloudcompare.CloudCompare",
    ],
}
_ENV = {"qgis": "TOPO_MCP_QGIS", "cloudcompare": "TOPO_MCP_CLOUDCOMPARE"}


def find_app(app: str) -> str | None:
    env = os.environ.get(_ENV[app])
    if env and Path(env).exists():
        return env
    for pattern in _CANDIDATES[app]:
        hits = sorted(glob.glob(pattern), reverse=True)  # versión más reciente primero
        if hits:
            return hits[0]
    return shutil.which("qgis" if app == "qgis" else "CloudCompare")


def open_files(app: str, files: list[Path]) -> str:
    app = app.lower()
    if app not in _CANDIDATES:
        raise ToolError("app debe ser 'qgis' o 'cloudcompare'.")
    exe = find_app(app)
    if not exe:
        raise ToolError(
            f"No encontré {app}. Instálalo o define la variable {_ENV[app]} con la ruta del ejecutable.")
    args = [exe] + [str(f) for f in files]
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(args, creationflags=flags, close_fds=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return exe
