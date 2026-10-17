"""Tipo de altura de un CRS y control de las transformaciones verticales (H17).

PROJ, si le falta la rejilla del geoide, aplica sin avisar una operación aproximada («ballpark»)
que deja Z igual: una nube elipsoidal acabaría etiquetada como alturas normales u ortométricas.
En Colombia la ondulación de QGeoidCOL2023 pasa de 20 m. Aquí nunca se continúa con esa
aproximación y nunca se supone el tipo de altura de una nube que no lo declara.
"""

from __future__ import annotations

from typing import Any

from pyproj import CRS
from pyproj.transformer import TransformerGroup

from .workspace import ToolError

UNKNOWN, ELLIPSOIDAL = "desconocido", "elipsoidal"


def vertical_kind(crs: Any) -> str:
    """'vertical:<EPSG o nombre>' para un CRS compuesto o vertical; 'elipsoidal' para un CRS
    geográfico o proyectado 3D (p. ej. EPSG:4979, 20045: típico de DJI); 'desconocido' para un
    CRS 2D o sin CRS."""
    if crs is None:
        return UNKNOWN
    crs = CRS.from_user_input(crs)
    # En pyproj, is_vertical también es True para un compuesto: primero se mira el compuesto.
    if crs.is_compound:
        vert = next((c for c in crs.sub_crs_list if c.is_vertical), None)
    else:
        vert = crs if crs.is_vertical else None
    if vert is not None:
        return f"vertical:{vert.to_epsg() or vert.name}"
    if len(crs.axis_info) == 3:
        return ELLIPSOIDAL
    return UNKNOWN


def check_transform(src: Any, dst: Any) -> dict[str, Any]:
    """Valida una transformación antes de ejecutarla. Devuelve {'vertical_change': bool, ...}.
    ToolError si el origen no declara su tipo de altura y el destino sí, o si hay cambio vertical
    y PROJ no tiene la mejor operación disponible (falta una rejilla)."""
    sk, dk = vertical_kind(src), vertical_kind(dst)
    info = {"source_heights": sk, "target_heights": dk, "vertical_change": False}
    if dk != UNKNOWN and sk == UNKNOWN:
        raise ToolError(
            f"El destino declara un tipo de altura ({dk}) pero la nube no declara el suyo. Declara "
            "primero el tipo de altura de la nube con reproject(assign_crs=...) usando un CRS 3D "
            "(p. ej. EPSG:4979 o EPSG:20045 si son elipsoidales) o un compuesto; nunca se supone.")
    if UNKNOWN in (sk, dk) or sk == dk:
        return info
    info["vertical_change"] = True
    group = TransformerGroup(CRS.from_user_input(src), CRS.from_user_input(dst), always_xy=True)
    if not group.best_available:
        missing = sorted({(g.short_name, g.url) for op in group.unavailable_operations
                          for g in op.grids if not g.available})
        names = ", ".join(f"{n} ({u})" for n, u in missing) or "una rejilla de PROJ"
        raise ToolError(
            f"La transformación vertical {sk} -> {dk} necesita {names}, que no está instalada. "
            "Sin ella PROJ dejaría Z sin cambiar. Instálala (projsync --file <rejilla>, o descárgala "
            "a la carpeta share/proj del entorno; ver docs/instalacion.md) y repite.")
    info["operation"] = group.transformers[0].description
    return info
