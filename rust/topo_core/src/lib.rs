//! topo_core: núcleos de cálculo de topo-mcp con interfaz C (`extern "C"`), cargados desde Python con ctypes.
//!
//! Reglas (DIRECCION_TECNICA, «Rust sin administrador»): sin crates externos (compila con `--offline`),
//! `panic = "abort"`, y cada función valida sus punteros y argumentos y devuelve un código de error en vez de
//! abortar con datos malos. Cada núcleo tiene una referencia sencilla en NumPy dentro de las pruebas.
//!
//! H58: superficie TIN en LandXML 1.2 (TIN₀ y simplificada por inserción voraz) y sus verificadores.

mod check;
mod greedy;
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
/// Falló una autocomprobación interna (área o nodos del dominio): es un error del núcleo.
pub const TC_E_INTERNAL: i32 = 5;

/// Versión de la interfaz C; el envoltorio Python la comprueba al cargar la biblioteca.
#[no_mangle]
pub extern "C" fn tc_abi_version() -> u32 {
    2
}

/// Número de valores que escribe `tc_tin_build` en `stats`.
pub const BUILD_STATS_LEN: usize = 18;

unsafe fn grid<'a>(z: *const f64, valid: *const u8, rows: u64, cols: u64) -> Result<tin::Grid<'a>, i32> {
    if z.is_null() || valid.is_null() {
        return Err(TC_E_NULL);
    }
    let n = rows.checked_mul(cols).ok_or(TC_E_ARGS)?;
    // Los índices de nodo van en u32 (caras e ids).
    if rows < 2 || cols < 2 || n >= u32::MAX as u64 {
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

/// Construye la superficie TIN de un MDT (`rows × cols`, fila 0 = norte; `valid[i] != 0` = celda con dato).
/// `tol` = 0: TIN₀; > 0: simplificada con |TIN − TIN₀| ≤ `tol` en todo punto (el llamador descuenta antes el margen
/// del redondeo a mm). Devuelve un manejador para `tc_tin_write` (que se libera con `tc_tin_free`), o nulo con
/// `*code` ≠ 0. `stats` (`BUILD_STATS_LEN`): nodos, caras, nodos del dominio, nodos aislados omitidos, nodos del
/// borde, inserciones, volteos, triángulos sobre tol, reescaneos, fallos de localización, error máximo, RMS, media
/// con signo (TIN − TIN₀, en los nodos del dominio), 2 × área en celdas, caras de TIN₀, máximo del montículo y dos
/// reservados.
#[no_mangle]
pub unsafe extern "C" fn tc_tin_build(
    z: *const f64,
    valid: *const u8,
    rows: u64,
    cols: u64,
    tol: f64,
    stats: *mut f64,
    stats_len: u64,
    code: *mut i32,
) -> *mut tin::Built {
    if code.is_null() {
        return std::ptr::null_mut();
    }
    *code = TC_OK;
    if stats.is_null() {
        *code = TC_E_NULL;
        return std::ptr::null_mut();
    }
    if (stats_len as usize) < BUILD_STATS_LEN || !tol.is_finite() || tol < 0.0 {
        *code = TC_E_ARGS;
        return std::ptr::null_mut();
    }
    let g = match grid(z, valid, rows, cols) {
        Ok(g) => g,
        Err(e) => {
            *code = e;
            return std::ptr::null_mut();
        }
    };
    match tin::build(&g, tol) {
        Ok(b) => {
            let s = &b.stats;
            let v = [
                s.nodes as f64,
                s.faces as f64,
                s.domain_nodes as f64,
                s.isolated_nodes_omitted as f64,
                s.boundary_nodes as f64,
                s.insertions as f64,
                s.flips as f64,
                s.final_over_tol as f64,
                s.stale_rescans as f64,
                s.locate_fail as f64,
                s.max_err,
                s.rms,
                s.mean,
                s.area2 as f64,
                s.tin0_faces as f64,
                s.max_heap as f64,
                0.0,
                0.0,
            ];
            slice::from_raw_parts_mut(stats, BUILD_STATS_LEN).copy_from_slice(&v);
            Box::into_raw(Box::new(b))
        }
        Err(_) => {
            *code = TC_E_INTERNAL;
            std::ptr::null_mut()
        }
    }
}

/// Escribe en LandXML 1.2 la superficie de `tc_tin_build`, con el mismo MDT. E = x0 + (c + 0,5)·dx,
/// N = y0 − (r + 0,5)·dy; `xy_decimals` (0–6) para E y N, 3 para la cota. `header` va antes de `<Pnts>` y `footer`
/// después de `</Faces>`. `*bytes` recibe el tamaño escrito.
#[no_mangle]
pub unsafe extern "C" fn tc_tin_write(
    h: *const tin::Built,
    z: *const f64,
    valid: *const u8,
    rows: u64,
    cols: u64,
    x0: f64,
    y0: f64,
    dx: f64,
    dy: f64,
    xy_decimals: u32,
    path: *const u8,
    path_len: u64,
    header: *const u8,
    header_len: u64,
    footer: *const u8,
    footer_len: u64,
    bytes: *mut u64,
) -> i32 {
    if h.is_null() || path.is_null() || header.is_null() || footer.is_null() || bytes.is_null() {
        return TC_E_NULL;
    }
    let b = &*h;
    let g = match grid(z, valid, rows, cols) {
        Ok(g) => g,
        Err(e) => return e,
    };
    let fin = x0.is_finite() && y0.is_finite() && dx.is_finite() && dy.is_finite();
    if !fin || dx <= 0.0 || dy <= 0.0 || xy_decimals > 6 || g.rows * g.cols != b.n {
        return TC_E_ARGS;
    }
    let p = match std::str::from_utf8(slice::from_raw_parts(path, path_len as usize)) {
        Ok(s) => s,
        Err(_) => return TC_E_UTF8,
    };
    let geo = tin::Geo { x0, y0, dx, dy, dec: xy_decimals };
    let hd = slice::from_raw_parts(header, header_len as usize);
    let ft = slice::from_raw_parts(footer, footer_len as usize);
    match tin::write_landxml(p, hd, ft, &g, &geo, b) {
        Ok(n) => {
            *bytes = n;
            TC_OK
        }
        Err(_) => TC_E_IO,
    }
}

/// Libera un manejador de `tc_tin_build` (nulo: no hace nada).
#[no_mangle]
pub unsafe extern "C" fn tc_tin_free(h: *mut tin::Built) {
    if !h.is_null() {
        drop(Box::from_raw(h));
    }
}

unsafe fn tin_input<'a>(
    pr: *const f64,
    pc: *const f64,
    pz: *const f64,
    n_pts: u64,
    faces: *const u32,
    n_faces: u64,
) -> Result<(&'a [f64], &'a [f64], &'a [f64], &'a [u32]), i32> {
    if pr.is_null() || pc.is_null() || pz.is_null() || faces.is_null() {
        return Err(TC_E_NULL);
    }
    let np = n_pts as usize;
    let (pr, pc, pz) = (slice::from_raw_parts(pr, np), slice::from_raw_parts(pc, np), slice::from_raw_parts(pz, np));
    let nf = (n_faces as usize).checked_mul(3).ok_or(TC_E_ARGS)?;
    let faces = slice::from_raw_parts(faces, nf);
    if faces.iter().any(|&v| v as usize >= np) {
        return Err(TC_E_ARGS);
    }
    if (0..np).any(|i| !(pr[i].is_finite() && pc[i].is_finite() && pz[i].is_finite())) {
        return Err(TC_E_ARGS);
    }
    Ok((pr, pc, pz, faces))
}

/// Número de valores que escribe `tc_tin_check` en `out`.
pub const CHECK_LEN: usize = 12;

/// Verificador por muestreo: compara un TIN cualquiera (puntos en coordenadas de índice (fila, columna) del ráster
/// y caras con índices desde 0) con TIN₀ del mismo ráster, en los nodos de TIN₀ y en `sub × sub` puntos por cuadro.
/// Ver `check.rs` para el significado de cada valor de `out`.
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
    if out.is_null() {
        return TC_E_NULL;
    }
    if (out_len as usize) < CHECK_LEN || sub == 0 || sub > 100 {
        return TC_E_ARGS;
    }
    let g = match grid(z, valid, rows, cols) {
        Ok(g) => g,
        Err(e) => return e,
    };
    let (pr, pc, pz, faces) = match tin_input(pr, pc, pz, n_pts, faces, n_faces) {
        Ok(x) => x,
        Err(e) => return e,
    };
    let r = check::check(&g, pr, pc, pz, faces, sub as usize);
    slice::from_raw_parts_mut(out, CHECK_LEN).copy_from_slice(&r);
    TC_OK
}

/// Número de valores que escribe `tc_tin_check_exact` en `out`.
pub const EXACT_LEN: usize = 8;

/// Verificador exacto: recorta cada triángulo de TIN₀ con cada cara del TIN y evalúa la diferencia de planos en
/// los vértices del polígono (ver `check.rs`).
#[no_mangle]
pub unsafe extern "C" fn tc_tin_check_exact(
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
    out: *mut f64,
    out_len: u64,
) -> i32 {
    if out.is_null() {
        return TC_E_NULL;
    }
    if (out_len as usize) < EXACT_LEN {
        return TC_E_ARGS;
    }
    let g = match grid(z, valid, rows, cols) {
        Ok(g) => g,
        Err(e) => return e,
    };
    let (pr, pc, pz, faces) = match tin_input(pr, pc, pz, n_pts, faces, n_faces) {
        Ok(x) => x,
        Err(e) => return e,
    };
    let r = check::check_exact(&g, pr, pc, pz, faces);
    slice::from_raw_parts_mut(out, EXACT_LEN).copy_from_slice(&r);
    TC_OK
}
