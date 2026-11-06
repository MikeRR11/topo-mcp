//! topo_core: núcleos de cálculo de topo-mcp con interfaz C (`extern "C"`), cargados desde Python con ctypes.
//!
//! Reglas (DIRECCION_TECNICA, «Rust sin administrador»): sin crates externos (compila con `--offline`),
//! `panic = "abort"`, y cada función valida sus punteros y argumentos y devuelve un código de error en vez de
//! abortar con datos malos. Cada núcleo tiene una referencia sencilla en NumPy dentro de las pruebas.
//!
//! H58 paso 0: superficie TIN en LandXML 1.2 (TIN₀ y simplificado con tolerancia vertical) y su verificador.

mod check;
mod tin;

use std::slice;

/// Sin error.
pub const TC_OK: i32 = 0;
/// Un puntero obligatorio es nulo.
pub const TC_E_NULL: i32 = 1;
/// Argumentos fuera de rango (dimensiones, tolerancia, geometría, índices, cotas no finitas).
pub const TC_E_ARGS: i32 = 2;
/// No se pudo escribir el archivo.
pub const TC_E_IO: i32 = 3;
/// La ruta no es UTF-8.
pub const TC_E_UTF8: i32 = 4;

/// Versión de la interfaz C; el envoltorio Python la comprueba al cargar la biblioteca.
#[no_mangle]
pub extern "C" fn tc_abi_version() -> u32 {
    1
}

/// Número de valores que escribe `tc_tin_landxml` en `stats`.
pub const TIN_STATS_LEN: usize = 24;

unsafe fn grid<'a>(z: *const f64, valid: *const u8, rows: u64, cols: u64) -> Result<tin::Grid<'a>, i32> {
    if z.is_null() || valid.is_null() {
        return Err(TC_E_NULL);
    }
    let n = rows.checked_mul(cols).ok_or(TC_E_ARGS)?;
    // Los índices de nodo van en u32 (caras y ids).
    if rows == 0 || cols == 0 || n >= u32::MAX as u64 {
        return Err(TC_E_ARGS);
    }
    let n = n as usize;
    let g = tin::Grid {
        z: slice::from_raw_parts(z, n),
        valid: slice::from_raw_parts(valid, n),
        rows: rows as usize,
        cols: cols as usize,
    };
    // Una celda válida debe tener cota finita.
    for i in 0..n {
        if g.valid[i] != 0 && !g.z[i].is_finite() {
            return Err(TC_E_ARGS);
        }
    }
    Ok(g)
}

/// Construye la superficie TIN de un MDT y la escribe en LandXML 1.2, en flujo (el XML no se arma en memoria).
///
/// * `z`, `valid`: `rows × cols` en orden de filas (fila 0 = norte); `valid[i] != 0` marca las celdas con dato.
/// * `x0`, `y0`: esquina superior izquierda del ráster; `dx`, `dy` > 0: tamaño de celda. El nodo de la celda
///   (r, c) está en su centro: E = x0 + (c + 0,5)·dx, N = y0 − (r + 0,5)·dy.
/// * `xy_decimals` (0–6): decimales de E y N; la cota va siempre con 3 (mm).
/// * `tol`: 0 = TIN₀ (malla completa: un nodo por celda válida, diagonal constante NO-SE); > 0 = simplificado
///   con |TIN − TIN₀| ≤ `tol` en todo punto (el llamador descuenta antes el margen del redondeo a mm).
/// * `header` y `footer`: el XML que va antes de `<Pnts>` y después de `</Faces>`.
/// * `stats` (≥ `TIN_STATS_LEN`): nodos, caras, bytes, nivel raíz, pasadas de equilibrado, caras degeneradas
///   y, desde el índice 8, hojas por nivel 0–15.
#[no_mangle]
pub unsafe extern "C" fn tc_tin_landxml(
    z: *const f64,
    valid: *const u8,
    rows: u64,
    cols: u64,
    x0: f64,
    y0: f64,
    dx: f64,
    dy: f64,
    xy_decimals: u32,
    tol: f64,
    path: *const u8,
    path_len: u64,
    header: *const u8,
    header_len: u64,
    footer: *const u8,
    footer_len: u64,
    stats: *mut u64,
    stats_len: u64,
) -> i32 {
    if path.is_null() || header.is_null() || footer.is_null() || stats.is_null() {
        return TC_E_NULL;
    }
    if (stats_len as usize) < TIN_STATS_LEN {
        return TC_E_ARGS;
    }
    let g = match grid(z, valid, rows, cols) {
        Ok(g) => g,
        Err(e) => return e,
    };
    let fin = x0.is_finite() && y0.is_finite() && dx.is_finite() && dy.is_finite() && tol.is_finite();
    if !fin || dx <= 0.0 || dy <= 0.0 || tol < 0.0 || xy_decimals > 6 {
        return TC_E_ARGS;
    }
    let p = slice::from_raw_parts(path, path_len as usize);
    let p = match std::str::from_utf8(p) {
        Ok(s) => s,
        Err(_) => return TC_E_UTF8,
    };
    let geo = tin::Geo { x0, y0, dx, dy, dec: xy_decimals };
    let h = slice::from_raw_parts(header, header_len as usize);
    let f = slice::from_raw_parts(footer, footer_len as usize);
    match tin::build_and_write(&g, &geo, tol, p, h, f) {
        Ok(s) => {
            let out = slice::from_raw_parts_mut(stats, TIN_STATS_LEN);
            out.fill(0);
            out[0] = s.nodes;
            out[1] = s.faces;
            out[2] = s.bytes;
            out[3] = s.root_level;
            out[4] = s.passes;
            out[5] = s.degenerate;
            out[8..24].copy_from_slice(&s.leaves);
            TC_OK
        }
        Err(_) => TC_E_IO,
    }
}

/// Número de valores que escribe `tc_tin_check` en `out`.
pub const CHECK_LEN: usize = 12;

/// Verificador independiente del simplificador: compara un TIN cualquiera (puntos en coordenadas de índice
/// (fila, columna) del ráster y caras con índices desde 0) con TIN₀ del mismo ráster, en los nodos de TIN₀ y en un
/// muestreo de `sub × sub` puntos por cuadro. Ver `check.rs` para el significado de cada valor de `out`.
#[no_mangle]
pub unsafe extern "C" fn tc_tin_check(
    z: *const f64,
    valid: *const u8,
    rows: u64,
    cols: u64,
    pr: *const f64,
    pc: *const f64,
    pz: *const f64,
    n_pts: u64,
    faces: *const u32,
    n_faces: u64,
    sub: u32,
    out: *mut f64,
    out_len: u64,
) -> i32 {
    if pr.is_null() || pc.is_null() || pz.is_null() || faces.is_null() || out.is_null() {
        return TC_E_NULL;
    }
    if (out_len as usize) < CHECK_LEN || sub == 0 || sub > 100 {
        return TC_E_ARGS;
    }
    let g = match grid(z, valid, rows, cols) {
        Ok(g) => g,
        Err(e) => return e,
    };
    let np = n_pts as usize;
    let pr = slice::from_raw_parts(pr, np);
    let pc = slice::from_raw_parts(pc, np);
    let pz = slice::from_raw_parts(pz, np);
    let nf = match (n_faces as usize).checked_mul(3) {
        Some(v) => v,
        None => return TC_E_ARGS,
    };
    let faces = slice::from_raw_parts(faces, nf);
    if faces.iter().any(|&v| v as usize >= np) {
        return TC_E_ARGS;
    }
    if (0..np).any(|i| !(pr[i].is_finite() && pc[i].is_finite() && pz[i].is_finite())) {
        return TC_E_ARGS;
    }
    let r = check::check(&g, pr, pc, pz, faces, sub as usize);
    slice::from_raw_parts_mut(out, CHECK_LEN).copy_from_slice(&r);
    TC_OK
}
