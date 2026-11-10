"""Genera docs/herramientas.md a partir de las herramientas registradas en el servidor MCP.

La referencia sale del propio código (nombres, descripciones, parámetros, tipos y valores
por defecto), así que no se desincroniza. Ejecutar tras cambiar herramientas:

    python scripts/gen_tool_docs.py
"""

from __future__ import annotations

import asyncio
import inspect
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from topo_mcp import server  # noqa: E402

GROUPS = [
    ("Inspección", ["inspect_cloud", "inspect_raster"]),
    ("Preparación de la nube", ["reproject", "clean_noise", "thin", "clip", "merge_clouds", "convert_format"]),
    ("Clasificación", ["classify_ground", "classify_above_ground"]),
    ("Superficies y productos", ["create_surface", "make_contours", "export_surface", "extract_profile", "cross_sections"]),
    ("Calidad del MDT", ["analyze_gaps", "refine_dtm"]),
    ("Cálculos", ["compute_volume", "compare_surfaces"]),
    ("Visualización", ["view", "open_in_viewer"]),
    ("Flujo completo", ["process_terrain"]),
    ("Avanzado y trazabilidad", ["run_pipeline", "list_pdal_stages", "job_history"]),
]


def _type_of(schema: dict) -> str:
    if "enum" in schema:
        return " \\| ".join(f"`{v}`" for v in schema["enum"])
    if "const" in schema:
        return f"`{schema['const']}`"
    if "anyOf" in schema:
        parts = [_type_of(s) for s in schema["anyOf"] if s.get("type") != "null"]
        opt = any(s.get("type") == "null" for s in schema["anyOf"])
        return " o ".join(parts) + (" (opcional)" if opt else "")
    t = schema.get("type", "")
    names = {"string": "texto", "number": "número", "integer": "entero", "boolean": "sí/no",
             "array": "lista", "object": "objeto"}
    if t == "array" and "items" in schema:
        return f"lista de {_type_of(schema['items'])}"
    return names.get(t, t or "cualquiera")


def _default(schema: dict, required: bool) -> str:
    if required:
        return "**obligatorio**"
    if "default" in schema:
        d = schema["default"]
        return "—" if d is None else f"`{d}`"
    return "—"


async def main() -> None:
    tools = {t.name: t for t in await server.mcp.list_tools()}
    grouped = {n for _, names in GROUPS for n in names}
    missing = sorted(set(tools) - grouped)
    groups = GROUPS + ([("Otras", missing)] if missing else [])

    lines = [
        "# Referencia de herramientas",
        "",
        "> Archivo generado con `python scripts/gen_tool_docs.py`. No editar a mano.",
        "",
        f"El servidor expone **{len(tools)} herramientas**. No hace falta llamarlas directamente: "
        "se describe la tarea en lenguaje natural y Claude elige la herramienta y sus parámetros. "
        "Esta referencia sirve para saber qué se puede pedir y qué controla cada parámetro.",
        "",
        "Unidades: distancias, resoluciones e intervalos en las unidades del CRS (normalmente metros).",
        "",
        "## Formatos de nube",
        "",
        "| Formato | Extensión | Lector |",
        "|---|---|---|",
        "| LAS / LAZ | `.las`, `.laz` | `readers.las` (lazrs en paralelo cuando se puede) |",
        "| COPC | `.copc.laz` | `readers.copc` |",
        "| E57 (escaneo terrestre) | `.e57` | `readers.e57` |",
        "| Leica PTS | `.pts` | `readers.pts` (1.ª línea con el conteo; x y z intensidad r g b) |",
        "| Leica PTX | `.ptx` | `readers.ptx` |",
        "| BPF | `.bpf` | `readers.bpf` |",
        "| PLY, PCD | `.ply`, `.pcd` | `readers.ply`, `readers.pcd` |",
        "| Texto con cabecera de nombres | `.xyz`, `.txt`, `.csv` | `readers.text` |",
        "",
        "**RCP/RCS (Autodesk ReCap) no se puede leer.** RCP/RCS es un formato propietario de Autodesk ReCap. Exporta desde ReCap Pro a E57 (escaneo terrestre: conserva estaciones e intensidad) o a LAS/LAZ, y abre ese archivo.",
        "",
        "## Índice",
        "",
    ]
    for title, names in groups:
        lines.append(f"- **{title}**: " + ", ".join(f"[`{n}`](#{n})" for n in names if n in tools))
    lines.append("")

    for title, names in groups:
        lines += [f"## {title}", ""]
        for name in names:
            t = tools.get(name)
            if not t:
                continue
            doc = inspect.cleandoc(t.description or "")
            lines += [f"### `{name}`", "", doc, ""]
            props = (t.input_schema or {}).get("properties", {})
            req = set((t.input_schema or {}).get("required", []))
            if props:
                lines += ["| Parámetro | Tipo | Por defecto |", "|---|---|---|"]
                for p, sch in props.items():
                    lines.append(f"| `{p}` | {_type_of(sch)} | {_default(sch, p in req)} |")
                lines.append("")
    out = ROOT / "docs" / "herramientas.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"{out} ({len(tools)} herramientas)")


if __name__ == "__main__":
    asyncio.run(main())
