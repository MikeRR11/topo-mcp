"""Rutas portables en los resultados del arnés: «<DATA>/...» en lugar de rutas absolutas locales.

<DATA> es la raíz de los datos y de la caché del arnés. Se toma de la variable de entorno
TOPO_MCP_BENCH_DATA, si no de «data_root» en bench/datasets.json y, si falta, de la carpeta que
contiene el repositorio.

    python bench/benchpaths.py            # reescribe los JSON de bench/results con <DATA>
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

BENCH = Path(__file__).resolve().parent
TOKEN = "<DATA>"


def data_root() -> Path:
    env = os.environ.get("TOPO_MCP_BENCH_DATA")
    if env:
        return Path(env)
    ds = BENCH / "datasets.json"
    if ds.exists():
        root = json.loads(ds.read_text(encoding="utf-8")).get("data_root")
        if root:
            return Path(root)
    return BENCH.parents[1]


def portable(p) -> str:
    """Ruta absoluta bajo <DATA> -> «<DATA>/relativa» con barras; si no está bajo <DATA>, sin cambios."""
    s = str(p)
    try:
        rel = Path(s).resolve().relative_to(data_root().resolve())
    except (ValueError, OSError):
        return s
    return f"{TOKEN}/{rel.as_posix()}"


def resolve(s) -> Path:
    """«<DATA>/...» -> ruta local; cualquier otra ruta, tal cual."""
    s = str(s)
    return data_root() / s[len(TOKEN) + 1:] if s.startswith(TOKEN + "/") else Path(s)


def _walk(o):
    if isinstance(o, dict):
        return {k: _walk(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_walk(v) for v in o]
    if isinstance(o, str) and len(o) > 3 and o[1:3] in (":\\", ":/"):
        return portable(o)
    return o


def rewrite_results(folder: Path = BENCH / "results") -> int:
    n = 0
    for f in sorted(folder.glob("*.json")):
        txt = f.read_text(encoding="utf-8")
        new = json.dumps(_walk(json.loads(txt)), indent=1, ensure_ascii=False, default=str)
        if new != txt:
            f.write_text(new, encoding="utf-8")
            n += 1
    return n


if __name__ == "__main__":
    print("raíz de datos:", data_root())
    print("JSON reescritos:", rewrite_results(Path(sys.argv[1]) if len(sys.argv) > 1 else BENCH / "results"))
