"""Tipo de altura de un CRS y control de las transformaciones verticales (H17).

PROJ, si le falta la rejilla del geoide, aplica sin avisar una operación aproximada («ballpark»)
que deja Z igual: una nube elipsoidal acabaría etiquetada como alturas normales u ortométricas.
En Colombia la anomalía de altura ζ de QGeoidCOL2023 pasa de 20 m. Aquí nunca se continúa con esa
aproximación y nunca se supone el tipo de altura de una nube que no lo declara.
"""

from __future__ import annotations

import copy
from typing import Any

import numpy as np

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


def _to_geographic(src: Any):
    """Transformer del CRS horizontal de src a EPSG:4326 (lon, lat)."""
    from pyproj import Transformer
    c = CRS.from_user_input(src)
    horiz = c.sub_crs_list[0] if c.is_compound else (c.to_2d() if len(c.axis_info) == 3 else c)
    return Transformer.from_crs(horiz, "EPSG:4326", always_xy=True)


def _geographic_box(src: Any, bounds: dict) -> tuple[float, float, float, float]:
    """Caja (oeste, sur, este, norte) en EPSG:4326 de una caja dada en el CRS horizontal de src (densificada)."""
    return _to_geographic(src).transform_bounds(bounds["minx"], bounds["miny"], bounds["maxx"], bounds["maxy"],
                                                densify_pts=21)


MAX_LISTED_IDS = 20


def _points_outside(op: Any, src: Any, points: list[tuple[str, float, float]], sk: str, dk: str) -> None:
    """H62 paso 2: cada punto (id, x, y), en geográficas, contra el área de uso. Si alguno queda fuera, ToolError con
    sus id (todos si son ≤ 20; si no, los 20 primeros y el total). Nunca se excluyen solos."""
    area = op.area_of_use
    lon, lat = _to_geographic(src).transform([p[1] for p in points], [p[2] for p in points])
    out = [p[0] for p, lo, la in zip(points, lon, lat)
           if not (area.west <= lo <= area.east and area.south <= la <= area.north)]
    if not out:
        return
    ids = ", ".join(out[:MAX_LISTED_IDS]) + (f" … (los {MAX_LISTED_IDS} primeros de {len(out)})" if len(out) > MAX_LISTED_IDS else "")
    raise ToolError(
        f"{len(out)} de {len(points)} puntos de chequeo quedan fuera del área de uso de la operación «{op.description}» "
        f"para la transformación vertical {sk} -> {dk}: «{area.name.rstrip('.')}» (longitud {area.west:g} a {area.east:g}, "
        f"latitud {area.south:g} a {area.north:g}). Fuera de ella PROJ deja Z sin convertir y sin error, y esos puntos "
        f"saldrían como errores groseros falsos. Puntos fuera: {ids}. Quítalos del CSV y repite; no se excluyen solos.")


def check_area_of_use(op: Any, src: Any, bounds: dict | None, sk: str, dk: str,
                      points: list[tuple[str, float, float]] | None = None) -> None:
    """H62 (criterio 11): fuera del área de uso de la operación vertical, PROJ deja Z sin cambiar y sin error
    (también con only_best). Con un cambio de tipo de altura, la caja de la nube en geográficas debe estar
    CONTENIDA en el área de uso de la operación que PROJ va a usar; si no, ToolError antes de escribir.
    Con points (id, x, y) en el CRS horizontal de src (H62 paso 2, puntos de chequeo), se comprueba cada punto y
    el error lista los id de fuera. Sin caja ni puntos, o sin área de uso en la operación, no se puede comprobar:
    sigue la comprobación posterior (H17)."""
    area = getattr(op, "area_of_use", None)
    if area is None:
        return
    if points:
        _points_outside(op, src, points, sk, dk)
        return
    if not bounds or not all(k in bounds for k in ("minx", "miny", "maxx", "maxy")):
        return
    w, s, e, n = _geographic_box(src, bounds)
    if area.west <= w and e <= area.east and area.south <= s and n <= area.north:
        return
    raise ToolError(
        f"La transformación vertical {sk} -> {dk} usa la operación «{op.description}», cuya área de uso es "
        f"«{area.name.rstrip('.')}» (longitud {area.west:g} a {area.east:g}, latitud {area.south:g} a {area.north:g}). "
        f"La caja de la nube en geográficas (longitud {w:.4f} a {e:.4f}, latitud {s:.4f} a {n:.4f}) se sale de esa "
        "área: fuera de ella PROJ deja Z sin cambiar y sin avisar, y la nube quedaría convertida solo en parte. "
        "Recorta la nube al área de uso (clip) o usa otra transformación. No se escribió ninguna salida.")


def check_transform(src: Any, dst: Any, bounds: dict | None = None,
                    points: list[tuple[str, float, float]] | None = None) -> dict[str, Any]:
    """Valida una transformación antes de ejecutarla. Devuelve {'vertical_change': bool, ...}.
    ToolError si el origen no declara su tipo de altura y el destino sí, si hay cambio vertical
    y PROJ no tiene la mejor operación disponible (falta una rejilla), o si, con cambio vertical y
    la caja de la nube (bounds, en el CRS horizontal del origen), la nube se sale del área de uso de
    la operación (H62). Con points (id, x, y), cada punto contra el área de uso (H62 paso 2)."""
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
    check_area_of_use(group.transformers[0], src, bounds, sk, dk, points)
    return info


GLOBAL_GEOIDS = {5773: "EGM96", 3855: "EGM2008", 5798: "EGM84"}
COLGVD2023 = 11513
COLGVD2023_CODES = {11513, 11895}   # nombre de EPSG para el marco de QGeoidCOL2023 (la resolución IGAC no lo usa)
# H62: plazo de la Res. IGAC 0515 de 2026, leído en su texto (art. 4, 5 y 7). El año se cuenta desde la publicación en
# el Diario Oficial, cuya fecha no se ha leído: no se escribe ninguna fecha de fin.
COLGVD2023_TRANSITION = (
    "La Res. IGAC 0515 de 2026 (expedida el 5 de mayo de 2026) rige desde el día siguiente a su publicación en el "
    "Diario Oficial. El IGAC publica el modelo dentro de un año contado desde esa publicación; vencido ese año, la "
    "información oficial de alturas físicas se genera, procesa y valida solo con QGeoidCOL2023. Mientras tanto, "
    "GEOCOL 2004 sigue siendo válido.")
# H62: metadatos del modelo de alturas, una sola constante. Se emite (copia) en inspect_cloud -> heights,
# reproject -> vertical y check_accuracy cuando hay COLGVD2023 en juego. SOLO INFORMA: ninguna cifra de este
# bloque entra en un cálculo (ni en U, ni en LoD, ni en RMSEV).
MODELO_ALTURAS: dict[str, Any] = {
    "modelo": "QGeoidCOL2023",
    "tipo": "cuasigeoide (anomalía de altura ζ); alturas normales",
    "norma": "Resolución IGAC 0515 de 2026",
    "nombre_epsg": "COLGVD2023 (EPSG:11513; compuesto 11895)",
    "licencia": "CC BY 4.0",
    "atribucion": "Modelo de alturas QGeoidCOL2023 del Instituto Geográfico Agustín Codazzi (IGAC), "
                  "publicado con licencia CC BY 4.0 (Res. IGAC 0515 de 2026).",
    "consistencia_gnss_nivelacion_cm": {
        "sin_correccion": 21.27, "con_superficie_7_parametros": 15.76, "n_puntos": 3025,
        "fuente": "Res. 0515, considerandos; anexo técnico, tabla 2",
        "nota": "desviación estándar de las diferencias con GNSS/nivelación; informativa: no es la σζ de un punto "
                "y no entra en ningún cálculo",
    },
    "sigma_zeta": None,
    "sigma_zeta_nota": "no publicada por el IGAC (revisado 2026-11-11)",
    "exactitud_epsg_m": 0.04,
    "exactitud_epsg_rotulo": "metadato EPSG de la operación 11896; no es la exactitud absoluta del modelo",
    "transicion": COLGVD2023_TRANSITION,
}
COLGVD2023_REPORT_LINES = ("Marco vertical: alturas normales, cuasigeoide QGeoidCOL2023, Res. IGAC 0515/2026.",
                           "Atribución: " + MODELO_ALTURAS["atribucion"])


def modelo_alturas() -> dict[str, Any]:
    """Copia del bloque MODELO_ALTURAS (H62), para que nadie modifique la constante."""
    return copy.deepcopy(MODELO_ALTURAS)


def operation_description(src: Any, dst: Any) -> str:
    """Descripción de la operación que PROJ elige entre dos CRS (la primera del TransformerGroup, como check_transform).
    El Transformer de from_crs no la da hasta transformar («unavailable until proj_trans is called»)."""
    g = TransformerGroup(CRS.from_user_input(src), CRS.from_user_input(dst), always_xy=True)
    return g.transformers[0].description if g.transformers else "no disponible"


_FRAME_TEXT = {"elipsoidal": "alturas elipsoidales", "geoide_global": "alturas sobre un geoide global",
               "otra_gravedad": "alturas de otro sistema vertical", "no_declarado": "tipo de altura no declarado"}


def vertical_frame(crs: Any) -> dict[str, Any]:
    """H62 paso 2: marco vertical de un CRS: nombre y EPSG del CRS vertical (o del CRS 3D, si es elipsoidal) y su tipo
    con la clasificación de describe_heights."""
    c = CRS.from_user_input(crs)
    v = (next((s for s in c.sub_crs_list if s.is_vertical), None) if c.is_compound else (c if c.is_vertical else None))
    ref = v if v is not None else c
    return {"nombre": ref.name, "epsg": ref.to_epsg(), "tipo": describe_heights(c)["tipo"]}


def frame_report_lines(marco: dict[str, Any], colgvd: bool) -> list[str]:
    """Líneas del informe de exactitud (H62 paso 2): siempre «Marco vertical: …» (con COLGVD2023 en el MDT, la línea
    de H62 tal cual); si los puntos se transformaron, la operación; la atribución, con COLGVD2023 en el MDT o los puntos."""
    m = marco["mdt"]
    if m["tipo"] == "normal_COLGVD2023":
        lines = [COLGVD2023_REPORT_LINES[0]]
    else:
        code = f"EPSG:{m['epsg']}" if m["epsg"] else "sin EPSG"
        txt = f"Marco vertical: {_FRAME_TEXT.get(m['tipo'], m['tipo'])}, {m['nombre']} ({code})"
        if m["tipo"] == "geoide_global":
            txt += "; no es el datum vertical oficial de Colombia"
        lines = [txt + "."]
    if marco.get("operacion"):
        lines.append(f"Puntos de chequeo transformados desde {marco['puntos_crs']} (operación: {marco['operacion']}).")
    if colgvd:
        lines.append(COLGVD2023_REPORT_LINES[1])
    return lines


def in_colgvd2023(crs: Any) -> bool:
    """True si el CRS (compuesto o vertical) tiene la vertical COLGVD2023 (EPSG 11513; el compuesto 11895 la contiene)."""
    if crs is None:
        return False
    kind = vertical_kind(crs)
    return kind.startswith("vertical:") and kind.split(":", 1)[1] in {str(c) for c in COLGVD2023_CODES}


# H34: transición de alturas en Colombia. QGeoidCOL2023 es oficial desde la Res. IGAC 0515 de 2026 (expedida el 5 de
# mayo de 2026); el plazo, contado desde su publicación, está en COLGVD2023_TRANSITION. La nivelación y los MDT
# oficiales del IGAC están en datum Buenaventura (instructivo IGAC IN-CAR-PC03-03). En Chía y Sopó (indicativo, una
# zona) h − ζ2023 queda +0,3 a +0,4 m por encima de la H nivelada en Buenaventura.
H34_WARNING = ("H en el marco de QGeoidCOL2023 (Res. IGAC 0515/2026); puede diferir varios decímetros de las "
               "cotas niveladas IGAC (datum Buenaventura) y de los MDT oficiales; no los mezcle. Diferencia típica "
               "frente a cotas niveladas IGAC: ≈ 0 m en la costa, +0,2 a +0,45 m en zona andina (mediana nacional "
               "+0,21 m; análisis DT 2026-10-22 con 6.116 vértices IGAC; indicativo).")
# H34 a escala nacional (dirección técnica, 2026-10-22): D = (h − ζ_QGeoidCOL2023) − H_nivelada (Buenaventura) en los
# 6.116 vértices de la red de control vertical del IGAC con altura elipsoidal; mediana de D por tramo de altura
# nivelada (m). Se interpola linealmente entre los centros de tramo (constante fuera). SOLO INDICATIVO: no hay
# transformación oficial entre ambos marcos y este valor NUNCA se aplica como corrección.
H34_TABLE = ((100.0, 0.04), (350.0, 0.18), (750.0, 0.22), (1250.0, 0.26), (1750.0, 0.30), (2250.0, 0.32),
             (2750.0, 0.43), (3250.0, 0.43))
H34_EXPECTED_LABEL = "indicativo, no es una transformación"


def h34_expected(h_mean: float | None) -> dict[str, Any] | None:
    """Diferencia ESPERADA (indicativa) de H en QGeoidCOL2023 frente a la cota nivelada IGAC (Buenaventura) a una
    altura media dada, por interpolación de H34_TABLE. Nunca se aplica a los datos."""
    if h_mean is None or not np.isfinite(h_mean):
        return None
    hs, ds = zip(*H34_TABLE)
    return {"diferencia_esperada_m": round(float(np.interp(h_mean, hs, ds)), 2), "altura_media_m": round(float(h_mean), 1),
            "rotulo": H34_EXPECTED_LABEL,
            "fuente": "DT 2026-10-22: mediana de (h − ζ2023) − H nivelada por tramo de altura, 6.116 vértices IGAC"}


def describe_heights(crs: Any, bounds: dict | None = None, software: str | None = None) -> dict[str, Any]:
    """Informe del tipo de altura de una nube (H7 «lite»): solo informa, nunca asigna ni convierte.
    tipo: 'elipsoidal' | 'normal_COLGVD2023' | 'geoide_global' | 'otra_gravedad' | 'no_declarado'.
    Reglas:
    - compuesto con 11513 -> normal_COLGVD2023 (oficial en Colombia);
    - compuesto con 5773 / 3855 / 5798 -> geoide_global (EGM96/2008/84; no oficial en Colombia);
    - otro CRS vertical -> otra_gravedad;
    - geográfico o proyectado 3D (p. ej. 4979, 4997, 20045) -> elipsoidal;
    - solo horizontal o sin CRS -> no_declarado.
    El aviso se da siempre que el tipo sea no_declarado o elipsoidal. Si la extensión cae en el área
    de MAGNA-SIRGAS 2018 (EPSG:20045) se añade lo específico de Colombia, y si el software
    generador contiene «DJI» se refuerza la sospecha de alturas elipsoidales (heurística).
    DJI Terra (software_id «DJI TERRA …»): con Geoid=Default, su opción por defecto, exporta
    alturas elipsoidales. Si la cabecera no declara la vertical, se añade tipo_probable='elipsoidal'
    como evidencia heurística, nunca como tipo. Si declara un CRS vertical o compuesto, manda la
    cabecera: las versiones recientes de Terra pueden incluir u omitir el geoide en el CRS."""
    out: dict[str, Any] = {"tipo": "no_declarado", "vertical_epsg": None, "evidencia": "cabecera", "oficial_colombia": False}
    c = CRS.from_user_input(crs) if crs is not None else None
    kind = vertical_kind(c)
    if kind.startswith("vertical:"):
        v = next((s for s in c.sub_crs_list if s.is_vertical), c) if c.is_compound else c
        code = v.to_epsg()
        out["vertical_epsg"] = code
        out["vertical_nombre"] = v.name
        if code in COLGVD2023_CODES:
            out.update(tipo="normal_COLGVD2023", oficial_colombia=True, aviso=H34_WARNING,
                       marco="QGeoidCOL2023 (Res. IGAC 0515/2026; EPSG lo llama COLGVD2023)",
                       modelo_alturas=modelo_alturas())
            # H34: valor esperado a la altura media de la nube (punto medio del rango Z de la cabecera); indicativo
            if bounds and "minz" in bounds and "maxz" in bounds:
                exp = h34_expected((bounds["minz"] + bounds["maxz"]) / 2)
                if exp:
                    exp["altura_media_m_origen"] = "punto medio del rango de Z de la cabecera"
                    out["diferencia_esperada_frente_a_nivelacion_IGAC"] = exp
        elif code in GLOBAL_GEOIDS:
            out["tipo"] = "geoide_global"
            out["aviso"] = f"Alturas sobre {GLOBAL_GEOIDS[code]} (geoide global): no es el datum vertical oficial de Colombia (COLGVD2023)."
        else:
            out["tipo"] = "otra_gravedad"
    elif kind == ELLIPSOIDAL:
        out["tipo"] = "elipsoidal"
    in_colombia = False
    if bounds and c is not None:
        try:
            from pyproj import Transformer
            horiz = c.sub_crs_list[0] if c.is_compound else c
            t = Transformer.from_crs(horiz, "EPSG:4326", always_xy=True)
            lon, lat = t.transform((bounds["minx"] + bounds["maxx"]) / 2, (bounds["miny"] + bounds["maxy"]) / 2)
            a = CRS.from_epsg(20045).area_of_use
            in_colombia = a.west <= lon <= a.east and a.south <= lat <= a.north
        except Exception:  # noqa: BLE001
            in_colombia = False
    out["en_area_colombia"] = in_colombia
    dji = bool(software) and "dji" in software.lower()
    terra = dji and "dji terra" in software.lower()
    if terra and out["tipo"] not in ("no_declarado", "elipsoidal"):
        out["evidencia"] = "cabecera (CRS vertical declarado; manda sobre la heurística DJI TERRA)"
    if out["tipo"] in ("no_declarado", "elipsoidal"):
        msg = ("La nube no declara el tipo de altura (CRS solo horizontal): no se sabe si Z es elipsoidal u "
               "ortométrica/normal. No se supone: si lo conoces, declara el CRS 3D o compuesto con "
               "reproject(assign_crs=...)." if out["tipo"] == "no_declarado" else
               "Alturas elipsoidales: no son cotas sobre el nivel del mar; difieren de las ortométricas/normales "
               "en la ondulación del geoide.")
        if in_colombia:
            msg += (" En Colombia la diferencia llega a más de 20 m; el datum oficial es COLGVD2023 "
                    "(EPSG:9377+11513, requiere la rejilla co_igac_QGeoidCOL2023.tif).")
        if terra:
            msg += (" Generada con DJI Terra: con Geoid=Default (su opción por defecto) exporta alturas "
                    "elipsoidales (heurístico, no verificado: confírmalo en el informe de calidad o en la "
                    "configuración del proyecto de Terra).")
            out["evidencia"] = "cabecera + heurística DJI TERRA: Geoid=Default ⇒ elipsoidal"
            if out["tipo"] == "no_declarado":
                out["tipo_probable"] = "elipsoidal"
        elif dji:
            msg += " El software generador es DJI, que suele exportar alturas elipsoidales (heurístico, no verificado)."
            out["evidencia"] = "cabecera + heurística (software DJI)"
        out["aviso"] = msg
    if software:
        out["software"] = software
    return out
