"""H49-2: DXF de curvas listo para Civil 3D (dxf_style="civil3d").

Verificado con el lector CAD de ArcGIS Pro 3.2 (capas, cotas, rótulos y TIN desde curvas); sin probar todavía
en Civil 3D.

Escritor híbrido (decisión B de la DT): el driver DXF de OGR escribe el archivo entero, con una plantilla de
cabecera armada en tiempo de ejecución desde el header.dxf del GDAL instalado (capas con color y grosor,
$MEASUREMENT = 1). OGR no escribe la bandera de cerrada de LWPOLYLINE ni rótulos TEXT (los da como MTEXT), así
que después se repasa SOLO la sección ENTITIES del archivo recién escrito, leyendo y escribiendo pares
código/valor: el resto de los bytes queda intacto.

Convención de capas (de la DT, tonos sepia; editable en CAD, no es una norma):
  CURVA_MAESTRA (ACI 30, 0,35 mm), CURVA_INTERMEDIA (ACI 31, 0,18 mm), COTA_CURVA (ACI 30, 0,18 mm).
"""

from __future__ import annotations

import math
import uuid
from pathlib import Path

import numpy as np
from osgeo import gdal

from .workspace import ToolError

LAYERS = (("CURVA_MAESTRA", 30, 35), ("CURVA_INTERMEDIA", 31, 18), ("COTA_CURVA", 30, 18))
TEXT_LAYER = "COTA_CURVA"
TEXT_FONT = "Arial"
# Longitud estimada de un rótulo: n.º de caracteres × CHAR_WIDTH × altura (ancho medio de las cifras en Arial,
# ~0,56 em, redondeado hacia arriba). Una maestra más corta que 3 × esa longitud no lleva rótulo (criterio 4d), y un
# rótulo que se aparta de su curva más de STRAIGHT_FRACTION × altura se cuenta como no recto (labels_not_straight).
CHAR_WIDTH = 0.6
STRAIGHT_FRACTION = 0.25
CLOSE_TOL = 1e-9                     # |Δ| entre el primer y el último vértice para tratar la curva como cerrada

_MTEXT_CODES = {5, 330, 100, 8, 50, 40, 71, 1, 7, 10, 20, 30}


# --------------------------------------------------------------------------- pares código/valor

def _lines(data: bytes) -> list[bytes]:
    return data.splitlines(keepends=True)


def _eol(line: bytes) -> bytes:
    return line[len(line.rstrip(b"\r\n")):] or b"\n"


def _val(line: bytes) -> str:
    return line.rstrip(b"\r\n").decode("latin-1")


def _code(line: bytes) -> int:
    return int(line.strip())


def _pair_lines(code: int, value: str, eol: bytes) -> list[bytes]:
    return [f"{code:>3}".encode("latin-1") + eol, value.encode("latin-1") + eol]


def _find_pair(lines: list[bytes], start: int, code: int, value: str) -> int:
    """Índice de la línea de código del primer par (code, value) desde start (en pasos de pares)."""
    for i in range(start, len(lines) - 1, 2):
        if _code(lines[i]) == code and _val(lines[i + 1]).strip() == value:
            return i
    return -1


# --------------------------------------------------------------------------- plantilla de cabecera

def header_template(layers: tuple = LAYERS) -> str:
    """Copia del header.dxf del GDAL instalado con $MEASUREMENT = 1 y las capas `layers` (nombre, color ACI, grosor en
    centésimas de mm; por defecto las tres de LAYERS) en la tabla LAYER,
    en /vsimem (OGR la tiene abierta hasta cerrar el DXF; así no queda ningún temporal en disco). Devuelve su ruta;
    quien la usa la borra con gdal.Unlink. No se guarda una copia fija en el repo: se desfasaría con otro GDAL."""
    src = gdal.FindFile("gdal", "header.dxf")
    if not src:
        raise ToolError("dxf_style='civil3d' necesita la plantilla header.dxf de GDAL y no la encuentro "
                        "(GDAL_DATA no está definido o no la contiene).")
    lines = _lines(Path(src).read_bytes())
    if len(lines) % 2:
        raise ToolError(f"La plantilla {src} no tiene un número par de líneas (pares código/valor).")
    eol = _eol(lines[0])

    i = _find_pair(lines, 0, 9, "$MEASUREMENT")
    if i < 0 or _code(lines[i + 2]) != 70:
        raise ToolError(f"La plantilla {src} no trae $MEASUREMENT con su código 70.")
    lines[i + 3] = "     1".encode("latin-1") + _eol(lines[i + 3])

    handles = {int(_val(lines[k + 1]).strip(), 16) for k in range(0, len(lines) - 1, 2)
               if _code(lines[k]) in (5, 105)}
    t = _find_pair(lines, 0, 2, "LAYER")
    if t < 0 or _code(lines[t - 2]) != 0 or _val(lines[t - 1]).strip() != "TABLE":
        raise ToolError(f"La plantilla {src} no tiene tabla LAYER.")
    end = _find_pair(lines, t, 0, "ENDTAB")
    table_handle = None
    count_line = None
    names = set()
    k = t + 2
    while k < end:                                   # cabecera de la tabla hasta el primer registro
        c = _code(lines[k])
        if c == 0:
            break
        if c == 5:
            table_handle = _val(lines[k + 1]).strip()
        if c == 70:
            count_line = k + 1
        k += 2
    n_records = 0
    for k in range(t + 2, end, 2):
        if _code(lines[k]) == 0 and _val(lines[k + 1]).strip() == "LAYER":
            n_records += 1
        if _code(lines[k]) == 2:
            names.add(_val(lines[k + 1]).strip())
    clash = names & {n for n, _, _ in layers}
    if clash or table_handle is None or count_line is None:
        raise ToolError(f"La tabla LAYER de la plantilla {src} no es la esperada (capas repetidas: {sorted(clash)}).")
    new: list[bytes] = []
    h = max(handles) + 1
    for name, color, lw in layers:
        while h in handles:
            h += 1
        handles.add(h)
        for code, value in ((0, "LAYER"), (5, f"{h:X}"), (330, table_handle), (100, "AcDbSymbolTableRecord"),
                            (100, "AcDbLayerTableRecord"), (2, name), (70, "     0"), (62, f"{color:>6}"),
                            (6, "Continuous"), (370, f"{lw:>6}"), (390, "F")):
            new += _pair_lines(code, value, eol)
    lines[count_line] = f"{n_records + len(layers):>6}".encode("latin-1") + _eol(lines[count_line])
    lines = lines[:end] + new + lines[end:]
    dest = f"/vsimem/topo_mcp_cabecera_{uuid.uuid4().hex}.dxf"
    gdal.FileFromMemBuffer(dest, b"".join(lines))
    return dest


# --------------------------------------------------------------------------- rótulos

def decimals(*values: float) -> int:
    """Decimales necesarios para escribir exactamente la equidistancia (y la base): 1 → 0, 0,5 → 1, 0,25 → 2."""
    d = 0
    for v in values:
        s = f"{abs(v):.10f}".rstrip("0")
        d = max(d, len(s.split(".")[1]) if "." in s else 0)
    return d


def label_text(elev: float, n_dec: int, sep: str) -> str:
    txt = f"{round(elev, n_dec) + 0.0:.{n_dec}f}"
    if txt.lstrip("-").strip("0.") == "":            # sin «-0»
        txt = txt.lstrip("-")
    return txt.replace(".", sep)


def normalize_angle(a: float) -> float:
    """Ángulo en grados llevado a (-90, 90]: el rótulo nunca se lee al revés."""
    return 90.0 - ((90.0 - a) % 180.0)


def text_length(text: str, height: float) -> float:
    """Longitud estimada del rótulo: n.º de caracteres × CHAR_WIDTH × altura."""
    return len(text) * CHAR_WIDTH * height


def _chord_deviation(xy: np.ndarray, cum: np.ndarray, s: np.ndarray, half: float) -> tuple[np.ndarray, ...]:
    """Para cada posición s (longitud a lo largo de la curva): los extremos de la cuerda entre los puntos de la curva a
    s ± half y la desviación máxima de la curva respecto de esa cuerda (distancia de los vértices interiores al
    segmento; la curva es poligonal, así que el máximo está en un vértice)."""
    a_s, b_s = s - half, s + half
    ax, ay = np.interp(a_s, cum, xy[:, 0]), np.interp(a_s, cum, xy[:, 1])
    bx, by = np.interp(b_s, cum, xy[:, 0]), np.interp(b_s, cum, xy[:, 1])
    lo = np.searchsorted(cum, a_s, side="right")
    hi = np.searchsorted(cum, b_s, side="left")
    k = int((hi - lo).max(initial=0))
    if k <= 0:
        return ax, ay, bx, by, np.zeros(len(s))
    idx = lo[:, None] + np.arange(k)
    inside = idx < hi[:, None]
    idx = np.minimum(idx, len(xy) - 1)
    px, py = xy[idx, 0], xy[idx, 1]
    vx, vy = (bx - ax)[:, None], (by - ay)[:, None]
    vv = vx * vx + vy * vy
    t = np.clip(((px - ax[:, None]) * vx + (py - ay[:, None]) * vy) / np.where(vv > 0, vv, 1.0), 0.0, 1.0)
    d = np.hypot(px - ax[:, None] - t * vx, py - ay[:, None] - t * vy)
    return ax, ay, bx, by, np.where(inside, d, 0.0).max(axis=1)


SEARCH_FRACTION = 0.25               # cada rótulo se busca en ± 0,25 × label_spacing_m de su posición nominal
SEARCH_STEP = 0.5                    # paso máximo de la búsqueda (m)


def label_positions(xy: np.ndarray, spacing: float, text_len: float) -> list[tuple[float, float, float, float]]:
    """(x, y, rotación en grados, desviación en m) de los rótulos de una curva (criterio 4c' de la DT).
    - Ninguno si la curva mide L ≤ 3 × text_len. Si no, n = máx(1, redondeo(L / spacing)) rótulos, con posiciones
      nominales s = (i + 0,5) · L / n.
    - Cada rótulo se coloca en la posición de [s − 0,25 · spacing, s + 0,25 · spacing] ∩ [text_len / 2,
      L − text_len / 2], en pasos de ≤ 0,5 m, donde la curva se aparta menos de la cuerda entre sus puntos a
      ± text_len / 2 (desviación máxima); a igual desviación (al µm), la más cercana a la nominal. Así el texto, que
      es recto, va donde la curva es más recta y nunca se sale de ella por los extremos.
    - El punto de inserción está sobre la curva; la rotación es la de esa cuerda, normalizada a (-90, 90].
    - En las curvas cerradas la ventana no da la vuelta por el punto de inicio: se tratan como abiertas."""
    xy = np.asarray(xy, dtype=float)[:, :2]
    sl = np.hypot(*np.diff(xy, axis=0).T)
    length = float(sl.sum())
    if length <= 3 * text_len or length <= 0:
        return []
    cum = np.concatenate([[0.0], np.cumsum(sl)])
    half = 0.5 * text_len
    n = max(1, int(round(length / spacing)))
    out = []
    for si in (np.arange(n) + 0.5) * length / n:
        lo = max(half, si - SEARCH_FRACTION * spacing)
        hi = min(length - half, si + SEARCH_FRACTION * spacing)
        if lo > hi:
            cand = np.array([min(max(si, half), length - half)])
        else:
            cand = np.linspace(lo, hi, int(math.ceil((hi - lo) / SEARCH_STEP)) + 1)
        ax, ay, bx, by, dev = _chord_deviation(xy, cum, cand, half)
        k = int(np.lexsort((np.abs(cand - si), np.round(dev, 6)))[0])
        x, y = float(np.interp(cand[k], cum, xy[:, 0])), float(np.interp(cand[k], cum, xy[:, 1]))
        ang = normalize_angle(math.degrees(math.atan2(by[k] - ay[k], bx[k] - ax[k])))
        out.append((x, y, ang, float(dev[k])))
    return out


def label_style(text: str, angle: float, height: float) -> str:
    return f'LABEL(f:"{TEXT_FONT}",t:"{text}",a:{angle!r},s:{height!r}g,p:5)'


# --------------------------------------------------------------------------- repaso de ENTITIES

def _entities(lines: list[bytes]) -> tuple[int, int]:
    """[inicio, fin) de las entidades de la sección ENTITIES (líneas), en pasos de pares."""
    i = 0
    while i < len(lines) - 3:
        if (_code(lines[i]) == 0 and _val(lines[i + 1]).strip() == "SECTION"
                and _code(lines[i + 2]) == 2 and _val(lines[i + 3]).strip() == "ENTITIES"):
            start = i + 4
            end = _find_pair(lines, start, 0, "ENDSEC")
            if end < 0:
                break
            return start, end
        i += 2
    raise ToolError("El DXF escrito por OGR no tiene sección ENTITIES completa.")


def _close_lwpolyline(raw: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]] | None:
    """Pares crudos (línea de código, línea de valor) de una LWPOLYLINE. Si el último vértice coincide con el primero
    (igual a como lo escribió OGR, o |Δ| ≤ CLOSE_TOL), devuelve los pares sin él, con 90 = n − 1 y 70 con el bit 1;
    los demás pares, con sus bytes y en su orden. None si no es cerrada."""
    codes = [_code(c) for c, _ in raw]
    xs = [k for k, c in enumerate(codes) if c == 10]
    if len(xs) < 4:
        return None
    first, last = xs[0], xs[-1]
    if codes[first + 1] != 20 or codes[last + 1] != 20 or last + 2 != len(raw):
        raise ToolError("LWPOLYLINE de OGR con una estructura de vértices inesperada; no se repasa.")
    (x0, y0), (x1, y1) = ((_val(raw[j][1]).strip(), _val(raw[j + 1][1]).strip()) for j in (first, last))
    if (x0, y0) != (x1, y1) and not (abs(float(x0) - float(x1)) <= CLOSE_TOL
                                     and abs(float(y0) - float(y1)) <= CLOSE_TOL):
        return None
    out = []
    for (cl, vl), c in zip(raw[:last], codes[:last]):
        if c == 90:
            if int(_val(vl)) != len(xs):
                raise ToolError("LWPOLYLINE de OGR con el código 90 distinto del número de vértices.")
            vl = str(len(xs) - 1).encode("latin-1") + _eol(vl)
        elif c == 70:
            vl = str(int(_val(vl)) | 1).encode("latin-1") + _eol(vl)
        out.append((cl, vl))
    return out


def mtext_plain(s: str) -> str:
    """Texto plano de un valor MTEXT de una línea: OGR escribe los espacios como «\\~», y TEXT no interpreta los
    códigos de formato. «\\~» → espacio, «\\\\» → «\\», «\\{» → «{», «\\}» → «}». Un salto «\\P», cualquier otro
    código o una llave sin escapar (grupo de formato) no tienen equivalente en un TEXT de una línea: error claro."""
    out, i = [], 0
    while i < len(s):
        ch = s[i]
        if ch == "\\":
            nxt = s[i + 1] if i + 1 < len(s) else ""
            if nxt in _MTEXT_ESCAPES:
                out.append(_MTEXT_ESCAPES[nxt])
                i += 2
                continue
            what = "un salto de línea (\\P)" if nxt in "Pp" and nxt else f"el código de formato «\\{nxt}»"
            raise ToolError(f"El rótulo «{s}» lleva {what}, que un TEXT de una línea no admite.")
        if ch in "{}":
            raise ToolError(f"El rótulo «{s}» lleva una llave de formato de MTEXT, que un TEXT no admite.")
        out.append(ch)
        i += 1
    return "".join(out)


_MTEXT_ESCAPES = {"~": " ", "\\": "\\", "{": "{", "}": "}"}


def _mtext_to_text(pairs: list[tuple[int, str]]) -> list[tuple[int, str]]:
    codes = [c for c, _ in pairs[1:]]
    single = [c for c in codes if c != 100]
    if set(codes) - _MTEXT_CODES or len(single) != len(set(single)):
        raise ToolError(f"MTEXT de OGR con códigos inesperados ({sorted(set(codes))}); no se repasa.")
    d = {c: v for c, v in pairs[1:] if c != 100}
    if d.get(71, "").strip() != "5":
        raise ToolError(f"MTEXT de OGR con anclaje {d.get(71)} (se esperaba 5, centro-medio).")
    out = [(0, "TEXT"), (5, d[5])]
    if 330 in d:
        out.append((330, d[330]))
    out += [(100, "AcDbEntity"), (8, d[8]), (100, "AcDbText"), (10, d[10]), (20, d[20]), (30, d[30]),
            (40, d[40]), (1, mtext_plain(d[1])), (50, d[50]), (7, d[7]), (72, "1"), (11, d[10]), (21, d[20]), (31, d[30]),
            (100, "AcDbText"), (73, "2")]
    return out


def rewrite_entities(path: Path, text_layers: tuple[str, ...] = (TEXT_LAYER,)) -> dict[str, int]:
    """Repasa la sección ENTITIES del DXF de OGR: LWPOLYLINE cerradas con 70 bit 1 y sin el vértice repetido;
    MTEXT de las capas text_layers (por defecto COTA_CURVA) → TEXT (72 = 1, 73 = 2, 11/21/31 = punto). El resto del
    archivo, byte a byte igual.
    El ángulo 50 de OGR ya está en grados (sondas a 30°, 120°, −45° y 179,5°), y TEXT lo usa en grados."""
    lines = _lines(path.read_bytes())
    start, end = _entities(lines)
    eol = _eol(lines[start])
    new: list[bytes] = []
    n_closed = n_text = 0
    i = start
    while i < end:
        j = i + 2
        while j < end and _code(lines[j]) != 0:
            j += 2
        raw = [(lines[k], lines[k + 1]) for k in range(i, j, 2)]
        kind = _val(raw[0][1]).strip()
        if kind == "LWPOLYLINE" and (closed := _close_lwpolyline(raw)) is not None:
            new += [b for pair in closed for b in pair]
            n_closed += 1
        elif kind == "MTEXT" and any(_code(c) == 8 and _val(v).strip() in text_layers for c, v in raw):
            for c, v in _mtext_to_text([(_code(c), _val(v)) for c, v in raw]):
                new += _pair_lines(c, v, eol)
            n_text += 1
        else:
            new += lines[i:j]
        i = j
    path.write_bytes(b"".join(lines[:start] + new + lines[end:]))
    return {"closed_contours": n_closed, "labels": n_text}
