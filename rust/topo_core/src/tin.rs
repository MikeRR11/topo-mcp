//! H58: superficie TIN de un MDT en LandXML 1.2.
//!
//! **TIN₀** (tol = 0): un nodo por celda válida, en su centro, y en cada cuadro de 2 × 2 nodos
//! a = (i, j), b = (i, j+1), d = (i+1, j), e = (i+1, j+1) los triángulos (a, d, e) y (a, e, b) con diagonal
//! constante a–e (NO-SE), cada uno solo si sus 3 vértices son válidos. Ambos van antihorarios en (E, N).
//!
//! **Simplificado** (tol > 0): quadtree restringido (2:1) sobre los cuadros. Un bloque de 2^l × 2^l cuadros
//! (l ≥ 1) se acepta como hoja si todos sus nodos son válidos y los 12 triángulos que puede llegar a usar su
//! abanico (centro con esquinas y, según los vecinos, puntos medios de los lados) pasan la prueba de tolerancia.
//! Los cuadros que no entran en ningún bloque aceptado (huecos, borde, terreno que no cabe en la tolerancia)
//! quedan con los triángulos exactos de TIN₀, así que el área cubierta es la de TIN₀.
//!
//! **Prueba de tolerancia de un triángulo T** (rigurosa): todo nodo de todo cuadro de TIN₀ que corta T está a
//! ≤ tol del plano de T. Como TIN₀ − plano(T) es lineal en cada triángulo de TIN₀, su máximo en ese triángulo
//! está en sus vértices; luego |TIN − TIN₀| ≤ tol en todo punto de T, no solo en los nodos.
//!
//! **Conformidad**: con el equilibrio 2:1, cada lado de una hoja tiene a lo sumo un vértice ajeno, su punto
//! medio, y el abanico lo incluye cuando una cara vecina lo usa. No quedan vértices en mitad de una arista.

use std::fs::File;
use std::io::{self, BufWriter, Write};

/// Nivel máximo de un bloque: 2^10 = 1024 cuadros de lado.
const KMAX: u32 = 10;
/// Marca de «cuadro vacío» (de nivel 0 y sin triángulos) al comparar niveles de vecinos.
const IGNORE: u8 = u8::MAX;

pub struct Grid<'a> {
    pub z: &'a [f64],
    pub valid: &'a [u8],
    pub rows: usize,
    pub cols: usize,
}

impl<'a> Grid<'a> {
    #[inline]
    pub fn idx(&self, r: usize, c: usize) -> usize {
        r * self.cols + c
    }
    #[inline]
    pub fn zz(&self, r: usize, c: usize) -> f64 {
        self.z[r * self.cols + c]
    }
    #[inline]
    pub fn ok(&self, r: usize, c: usize) -> bool {
        self.valid[r * self.cols + c] != 0
    }
    /// Los dos triángulos de TIN₀ del cuadro (i, j): (a, d, e) y (a, e, b). Requiere i < rows−1, j < cols−1.
    #[inline]
    pub fn tri0(&self, i: usize, j: usize) -> [[usize; 3]; 2] {
        let a = self.idx(i, j);
        let b = a + 1;
        let d = a + self.cols;
        let e = d + 1;
        [[a, d, e], [a, e, b]]
    }
    #[inline]
    pub fn tri_ok(&self, t: &[usize; 3]) -> bool {
        self.valid[t[0]] != 0 && self.valid[t[1]] != 0 && self.valid[t[2]] != 0
    }
}

pub struct Geo {
    pub x0: f64,
    pub y0: f64,
    pub dx: f64,
    pub dy: f64,
    pub dec: u32,
}

pub struct TinStats {
    pub nodes: u64,
    pub faces: u64,
    pub bytes: u64,
    pub root_level: u64,
    pub passes: u64,
    pub degenerate: u64,
    pub leaves: [u64; 16],
}

// ---------------------------------------------------------------------------------------------------------
// Escritura

fn push_u64(buf: &mut Vec<u8>, mut x: u64) {
    let mut tmp = [0u8; 20];
    let mut n = 0;
    loop {
        tmp[n] = b'0' + (x % 10) as u8;
        n += 1;
        x /= 10;
        if x == 0 {
            break;
        }
    }
    for k in (0..n).rev() {
        buf.push(tmp[k]);
    }
}

/// Escribe `q / 10^dec` en decimal fijo, con `dec` decimales (q ya es el valor escalado y redondeado).
fn push_fixed(buf: &mut Vec<u8>, q: i64, dec: u32) {
    let mut q = q;
    if q < 0 {
        buf.push(b'-');
        q = -q;
    }
    let p = 10i64.pow(dec);
    push_u64(buf, (q / p) as u64);
    if dec > 0 {
        buf.push(b'.');
        let mut f = (q % p) as u64;
        let mut tmp = [b'0'; 8];
        for k in (0..dec as usize).rev() {
            tmp[k] = b'0' + (f % 10) as u8;
            f /= 10;
        }
        buf.extend_from_slice(&tmp[..dec as usize]);
    }
}

struct Out {
    w: BufWriter<File>,
    line: Vec<u8>,
    bytes: u64,
}

impl Out {
    fn put(&mut self, b: &[u8]) -> io::Result<()> {
        self.bytes += b.len() as u64;
        self.w.write_all(b)
    }
    fn flush_line(&mut self) -> io::Result<()> {
        self.bytes += self.line.len() as u64;
        self.w.write_all(&self.line)?;
        self.line.clear();
        Ok(())
    }
}

enum Faces<'a> {
    Tin0,
    List(&'a [[u32; 3]]),
}

/// Escribe el archivo: cabecera, `<Pnts>` (P = N E Z), `<Faces>` y pie. `ids[n]` es el id (desde 1) del nodo n,
/// o 0 si no se escribe; los ids crecen en orden de filas, que es el orden de escritura.
fn write_landxml(
    path: &str,
    header: &[u8],
    footer: &[u8],
    g: &Grid,
    geo: &Geo,
    ids: &[u32],
    faces: Faces,
) -> io::Result<(u64, u64)> {
    let f = File::create(path)?;
    let mut o = Out { w: BufWriter::with_capacity(1 << 20, f), line: Vec::with_capacity(128), bytes: 0 };
    o.put(header)?;
    o.put(b"<Pnts>\n")?;
    let s = 10f64.powi(geo.dec as i32);
    let ex0 = geo.x0 * s;
    let ny0 = geo.y0 * s;
    let edx = geo.dx * s;
    let ndy = geo.dy * s;
    for r in 0..g.rows {
        let nq = (ny0 - (r as f64 + 0.5) * ndy).round() as i64;
        for c in 0..g.cols {
            let k = g.idx(r, c);
            let id = ids[k];
            if id == 0 {
                continue;
            }
            let eq = (ex0 + (c as f64 + 0.5) * edx).round() as i64;
            let zq = (g.z[k] * 1000.0).round() as i64;
            o.line.extend_from_slice(b"<P id=\"");
            push_u64(&mut o.line, id as u64);
            o.line.extend_from_slice(b"\">");
            push_fixed(&mut o.line, nq, geo.dec);
            o.line.push(b' ');
            push_fixed(&mut o.line, eq, geo.dec);
            o.line.push(b' ');
            push_fixed(&mut o.line, zq, 3);
            o.line.extend_from_slice(b"</P>\n");
            o.flush_line()?;
        }
    }
    o.put(b"</Pnts>\n<Faces>\n")?;
    let mut nf = 0u64;
    let mut face = |o: &mut Out, a: usize, b: usize, c: usize| -> io::Result<()> {
        o.line.extend_from_slice(b"<F>");
        push_u64(&mut o.line, ids[a] as u64);
        o.line.push(b' ');
        push_u64(&mut o.line, ids[b] as u64);
        o.line.push(b' ');
        push_u64(&mut o.line, ids[c] as u64);
        o.line.extend_from_slice(b"</F>\n");
        nf += 1;
        o.flush_line()
    };
    match faces {
        Faces::Tin0 => {
            if g.rows >= 2 && g.cols >= 2 {
                for i in 0..g.rows - 1 {
                    for j in 0..g.cols - 1 {
                        for t in g.tri0(i, j).iter() {
                            if g.tri_ok(t) {
                                face(&mut o, t[0], t[1], t[2])?;
                            }
                        }
                    }
                }
            }
        }
        Faces::List(list) => {
            for t in list {
                face(&mut o, t[0] as usize, t[1] as usize, t[2] as usize)?;
            }
        }
    }
    o.put(b"</Faces>\n")?;
    o.put(footer)?;
    o.w.flush()?;
    Ok((o.bytes, nf))
}

pub fn build_and_write(
    g: &Grid,
    geo: &Geo,
    tol: f64,
    path: &str,
    header: &[u8],
    footer: &[u8],
) -> io::Result<TinStats> {
    let n = g.rows * g.cols;
    let mut ids = vec![0u32; n];
    let mut st = TinStats { nodes: 0, faces: 0, bytes: 0, root_level: 0, passes: 0, degenerate: 0, leaves: [0; 16] };
    if tol == 0.0 {
        let mut k = 0u32;
        for i in 0..n {
            if g.valid[i] != 0 {
                k += 1;
                ids[i] = k;
            }
        }
        let (bytes, nf) = write_landxml(path, header, footer, g, geo, &ids, Faces::Tin0)?;
        st.nodes = k as u64;
        st.faces = nf;
        st.bytes = bytes;
        return Ok(st);
    }
    let mut s = Simp::new(g, tol);
    s.build();
    let (faces, degenerate) = s.emit();
    for t in &faces {
        for &v in t {
            ids[v as usize] = 1;
        }
    }
    let mut k = 0u32;
    for i in 0..n {
        if ids[i] != 0 {
            k += 1;
            ids[i] = k;
        }
    }
    let (bytes, nf) = write_landxml(path, header, footer, g, geo, &ids, Faces::List(&faces))?;
    st.nodes = k as u64;
    st.faces = nf;
    st.bytes = bytes;
    st.root_level = s.kr as u64;
    st.passes = s.passes;
    st.degenerate = degenerate;
    st.leaves = s.leaf_counts();
    Ok(st)
}

// ---------------------------------------------------------------------------------------------------------
// Simplificador

type P = (i64, i64); // (fila, columna) de nodo

struct Simp<'a> {
    g: &'a Grid<'a>,
    tol: f64,
    hq: usize,
    wq: usize,
    kr: u32,
    hp: usize,
    wp: usize,
    okb: Vec<Vec<u8>>, // okb[l][br * (wp >> l) + bc]: bloque aceptable (l ≥ 1)
    ne0: Vec<u8>,      // cuadro (hp × wp) dentro del ráster con algún triángulo de TIN₀
    lev: Vec<u8>,      // nivel de la hoja que cubre cada cuadro
    passes: u64,
}

impl<'a> Simp<'a> {
    fn new(g: &'a Grid<'a>, tol: f64) -> Self {
        let hq = g.rows.saturating_sub(1);
        let wq = g.cols.saturating_sub(1);
        let m = hq.max(wq).max(1);
        let mut kr = 0u32;
        while (1usize << kr) < m && kr < KMAX {
            kr += 1;
        }
        let s = 1usize << kr;
        let (hp, wp) = if hq == 0 || wq == 0 { (0, 0) } else { (hq.div_ceil(s) * s, wq.div_ceil(s) * s) };
        Simp { g, tol, hq, wq, kr, hp, wp, okb: Vec::new(), ne0: Vec::new(), lev: Vec::new(), passes: 0 }
    }

    fn build(&mut self) {
        let (hp, wp) = (self.hp, self.wp);
        if hp == 0 {
            return;
        }
        let g = self.g;
        // Nivel 0: cuadro con sus 4 nodos válidos (vb) y con algún triángulo (ne0).
        let mut vb = vec![0u8; hp * wp];
        self.ne0 = vec![0u8; hp * wp];
        for i in 0..self.hq {
            for j in 0..self.wq {
                let [t1, t2] = g.tri0(i, j);
                let (o1, o2) = (g.tri_ok(&t1), g.tri_ok(&t2));
                self.ne0[i * wp + j] = (o1 || o2) as u8;
                vb[i * wp + j] = (o1 && o2 && g.ok(i, j + 1) && g.ok(i + 1, j)) as u8;
            }
        }
        self.okb = vec![Vec::new()];
        for l in 1..=self.kr {
            let (nbr, nbc) = (hp >> l, wp >> l);
            let pc = wp >> (l - 1);
            let mut v = vec![0u8; nbr * nbc];
            let mut ok = vec![0u8; nbr * nbc];
            for br in 0..nbr {
                for bc in 0..nbc {
                    let (i, j) = (2 * br, 2 * bc);
                    let all = vb[i * pc + j] & vb[i * pc + j + 1] & vb[(i + 1) * pc + j] & vb[(i + 1) * pc + j + 1];
                    v[br * nbc + bc] = all;
                    if all != 0 && self.test_block(l, br, bc) {
                        ok[br * nbc + bc] = 1;
                    }
                }
            }
            self.okb.push(ok);
            vb = v;
        }
        // Hojas iniciales, de arriba abajo.
        self.lev = vec![0u8; hp * wp];
        let k = self.kr;
        for br in 0..(hp >> k) {
            for bc in 0..(wp >> k) {
                self.descend(k, br, bc);
            }
        }
        // Equilibrio 2:1: se parte toda hoja con un vecino no vacío más de un nivel más fino.
        loop {
            self.passes += 1;
            let mut changed = false;
            for i in 0..hp {
                for j in 0..wp {
                    let l = self.lev[i * wp + j] as u32;
                    if l < 2 {
                        continue;
                    }
                    let s = 1usize << l;
                    if i % s != 0 || j % s != 0 {
                        continue;
                    }
                    if self.needs_split(l, i, j) {
                        for (dr, dc) in [(0, 0), (0, 1), (1, 0), (1, 1)] {
                            self.descend(l - 1, 2 * (i / s) + dr, 2 * (j / s) + dc);
                        }
                        changed = true;
                    }
                }
            }
            if !changed {
                break;
            }
        }
    }

    fn descend(&mut self, l: u32, br: usize, bc: usize) {
        let mut st = vec![(l, br, bc)];
        while let Some((l, br, bc)) = st.pop() {
            if l == 0 || self.okb[l as usize][br * (self.wp >> l) + bc] != 0 {
                let s = 1usize << l;
                for i in br * s..br * s + s {
                    self.lev[i * self.wp + bc * s..i * self.wp + bc * s + s].fill(l as u8);
                }
            } else {
                for (dr, dc) in [(0, 0), (0, 1), (1, 0), (1, 1)] {
                    st.push((l - 1, 2 * br + dr, 2 * bc + dc));
                }
            }
        }
    }

    /// Nivel efectivo del cuadro (i, j) para comparar con vecinos: IGNORE si es de nivel 0 y no tiene caras.
    #[inline]
    fn eff(&self, i: usize, j: usize) -> u8 {
        let q = i * self.wp + j;
        let l = self.lev[q];
        if l == 0 && self.ne0[q] == 0 {
            IGNORE
        } else {
            l
        }
    }

    /// Mínimo nivel efectivo de los cuadros vecinos a lo largo de un lado de la hoja (l, r0, c0).
    /// lado: 0 = norte, 1 = este, 2 = sur, 3 = oeste.
    fn side_min(&self, l: u32, r0: usize, c0: usize, side: u8) -> u8 {
        let s = 1usize << l;
        let mut m = IGNORE;
        match side {
            0 if r0 > 0 => (c0..c0 + s).for_each(|j| m = m.min(self.eff(r0 - 1, j))),
            2 if r0 + s < self.hp => (c0..c0 + s).for_each(|j| m = m.min(self.eff(r0 + s, j))),
            3 if c0 > 0 => (r0..r0 + s).for_each(|i| m = m.min(self.eff(i, c0 - 1))),
            1 if c0 + s < self.wp => (r0..r0 + s).for_each(|i| m = m.min(self.eff(i, c0 + s))),
            _ => {}
        }
        m
    }

    fn needs_split(&self, l: u32, r0: usize, c0: usize) -> bool {
        (0..4).any(|side| {
            let m = self.side_min(l, r0, c0, side);
            m != IGNORE && (m as u32) + 1 < l
        })
    }

    /// ¿Usa una cara de un cuadro de nivel 0 el nodo `m`? (Para hojas de nivel 1, cuyos vecinos más finos son
    /// cuadros de TIN₀ que pueden tener solo un triángulo.)
    fn uses0(&self, qi: i64, qj: i64, m: P) -> bool {
        if qi < 0 || qj < 0 || qi as usize >= self.hq || qj as usize >= self.wq {
            return false;
        }
        let (qi, qj) = (qi as usize, qj as usize);
        if self.lev[qi * self.wp + qj] != 0 {
            return false;
        }
        let mi = self.g.idx(m.0 as usize, m.1 as usize);
        self.g.tri0(qi, qj).iter().any(|t| self.g.tri_ok(t) && t.contains(&mi))
    }

    /// ¿Lleva la hoja (l, r0, c0) el punto medio de ese lado? Sí, cuando una cara vecina lo usa.
    fn need_mid(&self, l: u32, r0: usize, c0: usize, side: u8) -> bool {
        if l >= 2 {
            let m = self.side_min(l, r0, c0, side);
            return m != IGNORE && (m as u32) < l;
        }
        let (r0, c0) = (r0 as i64, c0 as i64);
        match side {
            0 => self.uses0(r0 - 1, c0, (r0, c0 + 1)) || self.uses0(r0 - 1, c0 + 1, (r0, c0 + 1)),
            2 => self.uses0(r0 + 2, c0, (r0 + 2, c0 + 1)) || self.uses0(r0 + 2, c0 + 1, (r0 + 2, c0 + 1)),
            3 => self.uses0(r0, c0 - 1, (r0 + 1, c0)) || self.uses0(r0 + 1, c0 - 1, (r0 + 1, c0)),
            _ => self.uses0(r0, c0 + 2, (r0 + 1, c0 + 2)) || self.uses0(r0 + 1, c0 + 2, (r0 + 1, c0 + 2)),
        }
    }

    fn test_block(&self, l: u32, br: usize, bc: usize) -> bool {
        let s = 1i64 << l;
        let h = s / 2;
        let (r0, c0) = ((br as i64) * s, (bc as i64) * s);
        let cc = (r0 + h, c0 + h);
        let (nw, ne, se, sw) = ((r0, c0), (r0, c0 + s), (r0 + s, c0 + s), (r0 + s, c0));
        let (n, e, so, w) = ((r0, c0 + h), (r0 + h, c0 + s), (r0 + s, c0 + h), (r0 + h, c0));
        let tris: [[P; 3]; 12] = [
            [cc, nw, ne],
            [cc, nw, n],
            [cc, n, ne],
            [cc, ne, se],
            [cc, ne, e],
            [cc, e, se],
            [cc, se, sw],
            [cc, se, so],
            [cc, so, sw],
            [cc, sw, nw],
            [cc, sw, w],
            [cc, w, nw],
        ];
        tris.iter().all(|t| self.test_tri(t))
    }

    /// Todos los nodos de los cuadros que cortan el triángulo, a ≤ tol de su plano.
    fn test_tri(&self, t: &[P; 3]) -> bool {
        let g = self.g;
        let z = |p: P| g.zz(p.0 as usize, p.1 as usize);
        let (r1, c1, z1) = (t[0].0 as f64, t[0].1 as f64, z(t[0]));
        let (dr2, dc2, dz2) = (t[1].0 as f64 - r1, t[1].1 as f64 - c1, z(t[1]) - z1);
        let (dr3, dc3, dz3) = (t[2].0 as f64 - r1, t[2].1 as f64 - c1, z(t[2]) - z1);
        let det = dr2 * dc3 - dr3 * dc2;
        if det == 0.0 {
            return false;
        }
        let bb = (dz2 * dc3 - dz3 * dc2) / det;
        let cb = (dr2 * dz3 - dr3 * dz2) / det;
        let rmin = t.iter().map(|p| p.0).min().unwrap_or(0);
        let rmax = t.iter().map(|p| p.0).max().unwrap_or(0);
        let edges = [(t[0], t[1]), (t[1], t[2]), (t[2], t[0])];
        let cmax_grid = (g.cols - 1) as i64;
        for i in rmin..rmax {
            let (mut lo, mut hi) = (f64::INFINITY, f64::NEG_INFINITY);
            for &(p, q) in &edges {
                if p.0 == q.0 {
                    if p.0 == i || p.0 == i + 1 {
                        lo = lo.min(p.1.min(q.1) as f64);
                        hi = hi.max(p.1.max(q.1) as f64);
                    }
                } else {
                    for rr in [i, i + 1] {
                        if rr >= p.0.min(q.0) && rr <= p.0.max(q.0) {
                            let c = p.1 as f64 + (rr - p.0) as f64 * (q.1 - p.1) as f64 / (q.0 - p.0) as f64;
                            lo = lo.min(c);
                            hi = hi.max(c);
                        }
                    }
                }
            }
            if !(lo <= hi) {
                continue;
            }
            let lo = (lo.floor() as i64).max(0);
            let hi = (hi.ceil() as i64).min(cmax_grid);
            for rr in [i, i + 1] {
                let rf = rr as f64 - r1;
                for c in lo..=hi {
                    let (ru, cu) = (rr as usize, c as usize);
                    if !g.ok(ru, cu) {
                        return false;
                    }
                    let pl = z1 + bb * rf + cb * (c as f64 - c1);
                    if (g.zz(ru, cu) - pl).abs() > self.tol {
                        return false;
                    }
                }
            }
        }
        true
    }

    fn leaf_counts(&self) -> [u64; 16] {
        let mut out = [0u64; 16];
        for i in 0..self.hp {
            for j in 0..self.wp {
                let l = self.lev[i * self.wp + j] as usize;
                let s = 1usize << l;
                if i % s == 0 && j % s == 0 && (l > 0 || (i < self.hq && j < self.wq && self.ne0[i * self.wp + j] != 0)) {
                    out[l.min(15)] += 1;
                }
            }
        }
        out
    }

    /// Caras finales (índices de nodo), antihorarias en (E, N); devuelve también cuántas salieron degeneradas.
    fn emit(&self) -> (Vec<[u32; 3]>, u64) {
        let g = self.g;
        let mut out: Vec<[u32; 3]> = Vec::new();
        let mut deg = 0u64;
        let id = |p: P| g.idx(p.0 as usize, p.1 as usize) as u32;
        let mut push = |out: &mut Vec<[u32; 3]>, a: P, b: P, c: P| {
            // Orientación en (E, N) = (columna, −fila).
            let cross = -(b.1 - a.1) * (c.0 - a.0) + (b.0 - a.0) * (c.1 - a.1);
            if cross > 0 {
                out.push([id(a), id(b), id(c)]);
            } else if cross < 0 {
                out.push([id(a), id(c), id(b)]);
            } else {
                deg += 1;
            }
        };
        for i in 0..self.hp {
            for j in 0..self.wp {
                let l = self.lev[i * self.wp + j] as u32;
                let s = 1usize << l;
                if i % s != 0 || j % s != 0 {
                    continue;
                }
                if l == 0 {
                    if i < self.hq && j < self.wq {
                        for t in g.tri0(i, j).iter() {
                            if g.tri_ok(t) {
                                out.push([t[0] as u32, t[1] as u32, t[2] as u32]);
                            }
                        }
                    }
                    continue;
                }
                let (r0, c0, si, h) = (i as i64, j as i64, s as i64, (s / 2) as i64);
                let cc = (r0 + h, c0 + h);
                let mut ring: Vec<P> = Vec::with_capacity(8);
                ring.push((r0, c0));
                if self.need_mid(l, i, j, 0) {
                    ring.push((r0, c0 + h));
                }
                ring.push((r0, c0 + si));
                if self.need_mid(l, i, j, 1) {
                    ring.push((r0 + h, c0 + si));
                }
                ring.push((r0 + si, c0 + si));
                if self.need_mid(l, i, j, 2) {
                    ring.push((r0 + si, c0 + h));
                }
                ring.push((r0 + si, c0));
                if self.need_mid(l, i, j, 3) {
                    ring.push((r0 + h, c0));
                }
                for k in 0..ring.len() {
                    push(&mut out, cc, ring[k], ring[(k + 1) % ring.len()]);
                }
            }
        }
        (out, deg)
    }
}
