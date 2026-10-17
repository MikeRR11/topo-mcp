"""Configura las variables de entorno de GDAL/PROJ/PDAL cuando el intérprete
se lanza sin activar el entorno conda (caso típico al arrancar desde un cliente MCP)."""

import os
import sys
from pathlib import Path


def configure() -> None:
    prefix = Path(sys.prefix)
    lib = prefix / "Library" if os.name == "nt" else prefix
    share = lib / "share"

    defaults = {
        "GDAL_DATA": share / "gdal",
        "PROJ_DATA": share / "proj",
        "PROJ_LIB": share / "proj",
    }
    for var, path in defaults.items():
        if var not in os.environ and path.exists():
            os.environ[var] = str(path)

    # GDAL multihilo: compresión DEFLATE, remuestreo y relleno usan todos los núcleos.
    os.environ.setdefault("GDAL_NUM_THREADS", "ALL_CPUS")
    os.environ.setdefault("GDAL_CACHEMAX", "1024")  # MB

    if os.name == "nt":
        bin_dir = lib / "bin"
        if bin_dir.exists():
            os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")
            plugins = bin_dir
            os.environ.setdefault("PDAL_DRIVER_PATH", str(plugins))
