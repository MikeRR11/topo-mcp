//! H58: superficie TIN de un MDT en LandXML 1.2.
//!
//! **TIN₀** (tol = 0): un nodo en el centro de cada celda válida que use alguna cara, y en cada cuadro de 2 × 2
//! nodos a = (i, j), b = (i, j+1), d = (i+1, j), e = (i+1, j+1) los triángulos (a, d, e) y (a, e, b), con diagonal
//! constante a–e (NO-SE), cada uno solo si sus 3 vértices son válidos. Ambos van antihorarios en (E, N). Los nodos
//! válidos que no usa ninguna cara (aislados) no se escriben y se cuentan.
//!
//! **Simplificado** (tol > 0): inserción voraz restringida al dominio de TIN₀ (ver `greedy.rs`).
//!
//! La construcción y la escritura van por separado: la cabecera del archivo lleva el error de la simplificación,
//! que solo se conoce después de construir. La escritura va en flujo (el XML no se arma en memoria).

use std::fs::File;
use std::io::{self, BufWriter, Write};

use crate::greedy;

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
    /// Número de triángulos válidos de TIN₀ que usan cada nodo (0 a 6).
    pub fn degree(&self) -> Vec<u8> {
        let mut deg = vec![0u8; self.rows * self.cols];
        if self.rows < 2 || self.cols < 2 {
            return deg;
        }
        for i in 0..self.rows - 1 {
            for j in 0..self.cols - 1 {
                for t in self.tri0(i, j).iter() {
                    if self.tri_ok(t) {
                        for &v in t {
                            deg[v] += 1;
                        }
                    }
                }
            }
        }
        deg
    }
}

pub struct Geo {
    pub x0: f64,
    pub y0: f64,
    pub dx: f64,
    pub dy: f64,
    pub dec: u32,
}

/// Valores de `tc_tin_build` (ver `lib.rs` para el orden en la interfaz C).
#[derive(Default, Clone)]
pub struct Stats {
    pub nodes: u64,
    pub faces: u64,
    pub domain_nodes: u64,
    pub isolated_nodes_omitted: u64,
    pub boundary_nodes: u64,
    pub insertions: u64,
    pub flips: u64,
    pub final_over_tol: u64,
    pub stale_rescans: u64,
    pub locate_fail: u64,
    pub max_err: f64,
    pub rms: f64,
    pub mean: f64,
    pub area2: u64,
    pub tin0_faces: u64,
    pub max_heap: u64,
}

pub enum Faces {
    Tin0,
    List(Vec<[u32; 3]>),
}

/// Superficie construida, lista para escribir: `ids[n]` es el id (desde 1) del nodo n, o 0 si no se escribe.
pub struct Built {
    pub n: usize,
    pub ids: Vec<u32>,
    pub faces: Faces,
    pub stats: Stats,
}

#[derive(Debug)]
pub enum BuildError {
    /// Una autocomprobación interna no cuadra (área o nodos del dominio).
    Internal,
}

pub fn build(g: &Grid, tol: f64) -> Result<Built, BuildError> {
    let n = g.rows * g.cols;
    let deg = g.degree();
    let tin0_faces: u64 = deg.iter().map(|&d| d as u64).sum::<u64>() / 3;
    let isolated = (0..n).filter(|&k| g.valid[k] != 0 && deg[k] == 0).count() as u64;
    let domain = (0..n).filter(|&k| deg[k] > 0).count() as u64;
    if tol == 0.0 {
        let mut ids = vec![0u32; n];
        let mut k = 0u32;
        for i in 0..n {
            if deg[i] > 0 {
                k += 1;
                ids[i] = k;
            }
        }
        let stats = Stats {
            nodes: k as u64,
            faces: tin0_faces,
            domain_nodes: domain,
            isolated_nodes_omitted: isolated,
            boundary_nodes: (0..n).filter(|&i| deg[i] > 0 && deg[i] < 6).count() as u64,
            area2: tin0_faces,
            tin0_faces,
            ..Default::default()
        };
        return Ok(Built { n, ids, faces: Faces::Tin0, stats });
    }
    let r = greedy::simplify(g, &deg, tol)?;
    let mut ids = vec![0u32; n];
    for t in &r.faces {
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
    let mut stats = r.stats;
    stats.nodes = k as u64;
    stats.faces = r.faces.len() as u64;
    stats.domain_nodes = domain;
    stats.isolated_nodes_omitted = isolated;
    stats.tin0_faces = tin0_faces;
    if stats.area2 != tin0_faces {
        return Err(BuildError::Internal);
    }
    Ok(Built { n, ids, faces: Faces::List(r.faces), stats })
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

/// Escribe el archivo: cabecera, `<Pnts>` (P = N E Z), `<Faces>` y pie. Devuelve los bytes escritos.
pub fn write_landxml(path: &str, header: &[u8], footer: &[u8], g: &Grid, geo: &Geo, b: &Built) -> io::Result<u64> {
    let f = File::create(path)?;
    let mut o = Out { w: BufWriter::with_capacity(1 << 20, f), line: Vec::with_capacity(128), bytes: 0 };
    let ids = &b.ids;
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
    let face = |o: &mut Out, a: usize, bb: usize, c: usize| -> io::Result<()> {
        o.line.extend_from_slice(b"<F>");
        push_u64(&mut o.line, ids[a] as u64);
        o.line.push(b' ');
        push_u64(&mut o.line, ids[bb] as u64);
        o.line.push(b' ');
        push_u64(&mut o.line, ids[c] as u64);
        o.line.extend_from_slice(b"</F>\n");
        o.flush_line()
    };
    match &b.faces {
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
    Ok(o.bytes)
}
