"""Configuración común de las pruebas: el panel no se abre y el estado va a una base temporal."""

import os
import tempfile
from pathlib import Path

os.environ.setdefault("TOPO_MCP_UI_AUTOOPEN", "0")
os.environ.setdefault("TOPO_MCP_STATE_DB", str(Path(tempfile.mkdtemp(prefix="topo_state_")) / "estado.db"))
