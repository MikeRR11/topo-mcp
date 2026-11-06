//! H58 paso 1: simplificación voraz (tipo Garland–Heckbert) restringida al dominio de TIN₀.
//!
//! **Triangulación.** Delaunay incremental sobre los nodos del MDT, en coordenadas enteras (x, y) = (columna, −fila)
//! y con predicados exactos en i128. Los empates de cocircularidad se deciden con el levantamiento perturbado
//! w = |p|² + ε·(x + y)², que en cada cuadro prefiere la diagonal NO-SE de TIN₀. Con todos los nodos insertados la
//! malla es TIN₀, así que el proceso siempre termina.
//!
//! **Dominio** (contorno y huecos de TIN₀). Primero se insertan todos los nodos del borde de TIN₀ (los que usan de
//! 1 a 5 de sus 6 triángulos de TIN₀). Toda arista del borde de TIN₀ es unitaria: las horizontales y verticales
//! son de Gabriel y las diagonales son NO-SE, la que prefiere el desempate; así que están en toda triangulación de
//! Delaunay que contenga sus extremos, y cada triángulo queda entero dentro o entero fuera del dominio. Se clasifica
//! por su centroide (aritmética entera). Solo se refinan los de dentro, y nunca se voltea una arista entre uno de
//! dentro y uno de fuera. Autocomprobación al final: el área de dentro es la de TIN₀ (en enteros).
//!
//! **Error de un triángulo T** (exacto): el máximo de |plano(T) − TIN₀| en los nodos de TIN₀ dentro de T (borde
//! incluido) y en los cruces de sus aristas con las aristas de TIN₀ (horizontales, verticales y diagonales
//! x + y = k): son los vértices del arreglo de T con TIN₀, donde está el máximo de una diferencia lineal a trozos.
//! Se inserta primero el punto del triángulo de mayor error (cola de prioridad) hasta que ninguno pasa de tol.
//! Candidato: el nodo de mayor error o, si el máximo está en un cruce, un extremo de la arista de TIN₀ cruzada (o el
//! tercer vértice de uno de sus dos triángulos, si los extremos ya están).

use std::collections::BinaryHeap;

use crate::tin::{BuildError, Grid, Stats};

const NONE: u32 = u32::MAX;

#[inline]
fn orient(a: (i64, i64), b: (i64, i64), c: (i64, i64)) -> i64 {
    (b.0 - a.0) * (c.1 - a.1) - (b.1 - a.1) * (c.0 - a.0)
}

/// Determinante del levantamiento (a, b, c antihorarios; > 0: d por debajo del plano, es decir, dentro).
#[inline]
fn lifted(a: (i64, i64), b: (i64, i64), c: (i64, i64), d: (i64, i64), lift: fn((i64, i64)) -> i128) -> i128 {
    let (adx, ady) = ((a.0 - d.0) as i128, (a.1 - d.1) as i128);
    let (bdx, bdy) = ((b.0 - d.0) as i128, (b.1 - d.1) as i128);
    let (cdx, cdy) = ((c.0 - d.0) as i128, (c.1 - d.1) as i128);
    let (la, lb, lc) = (lift(a) - lift(d), lift(b) - lift(d), lift(c) - lift(d));
    la * (bdx * cdy - bdy * cdx) + lb * (cdx * ady - cdy * adx) + lc * (adx * bdy - ady * bdx)
}

fn sq((x, y): (i64, i64)) -> i128 {
    (x as i128) * (x as i128) + (y as i128) * (y as i128)
}

fn pert((x, y): (i64, i64)) -> i128 {
    let s = (x + y) as i128;
    s * s
}

#[inline]
fn floor_div(a: i64, b: i64) -> i64 {
    let q = a / b;
    if (a % b != 0) && ((a < 0) != (b < 0)) {
        q - 1
    } else {
        q
    }
}

#[derive(Clone, Copy)]
struct Tri {
    v: [u32; 3],
    n: [u32; 3],
}

impl Tri {
    fn rot(&mut self, k: usize) {
        self.v.rotate_left(k);
        self.n.rotate_left(k);
    }
}

pub struct Simplified {
    pub faces: Vec<[u32; 3]>,
    pub stats: Stats,
}

struct Mesh<'a> {
    g: &'a Grid<'a>,
    tol: f64,
    t: Vec<Tri>,
    inside: Vec<u8>,
    err: Vec<f64>,
    cand: Vec<u32>,
    ver: Vec<u32>,
    ins: Vec<u8>,
    heap: BinaryHeap<(u64, u32, u32)>,
    touched: Vec<u32>,
    stamp: Vec<u32>,
    cur: u32,
    scanning: bool,
    last: u32,
    st: Stats,
}

impl<'a> Mesh<'a> {
    fn new(g: &'a Grid<'a>, tol: f64) -> Self {
        let (w, h) = (g.cols as u32, g.rows as u32);
        let (nw, ne, sw) = (0u32, w - 1, (h - 1) * w);
        let se = sw + w - 1;
        let mut m = Mesh {
            g,
            tol,
            t: Vec::new(),
            inside: Vec::new(),
            err: Vec::new(),
            cand: Vec::new(),
            ver: Vec::new(),
            ins: vec![0; g.rows * g.cols],
            heap: BinaryHeap::new(),
            touched: Vec::new(),
            stamp: Vec::new(),
            cur: 0,
            scanning: false,
            last: 0,
            st: Stats::default(),
        };
        for k in [nw, ne, sw, se] {
            m.ins[k as usize] = 1;
        }
        // (NO, SO, SE) y (NO, SE, NE): diagonal NO-SE, antihorarios en (x, y).
        m.alloc(Tri { v: [nw, sw, se], n: [NONE, 1, NONE] }, 0);
        m.alloc(Tri { v: [nw, se, ne], n: [NONE, NONE, 0] }, 0);
        m
    }

    #[inline]
    fn p(&self, k: u32) -> (i64, i64) {
        let k = k as usize;
        ((k % self.g.cols) as i64, -((k / self.g.cols) as i64))
    }

    #[inline]
    fn node(&self, x: i64, y: i64) -> usize {
        (-y) as usize * self.g.cols + x as usize
    }

    #[inline]
    fn in_grid(&self, x: i64, y: i64) -> bool {
        x >= 0 && (x as usize) < self.g.cols && y <= 0 && ((-y) as usize) < self.g.rows
    }

    fn alloc(&mut self, tr: Tri, inside: u8) -> u32 {
        self.t.push(tr);
        self.inside.push(inside);
        self.err.push(0.0);
        self.cand.push(NONE);
        self.ver.push(0);
        self.stamp.push(0);
        (self.t.len() - 1) as u32
    }

    fn touch(&mut self, t: u32) {
        if self.stamp[t as usize] != self.cur {
            self.stamp[t as usize] = self.cur;
            self.touched.push(t);
        }
    }

    fn repl(&mut self, t: u32, old: u32, new: u32) {
        if t == NONE {
            return;
        }
        let tr = &mut self.t[t as usize];
        for k in 0..3 {
            if tr.n[k] == old {
                tr.n[k] = new;
                return;
            }
        }
    }

    /// Paseo hasta el triángulo que contiene p: (triángulo, None) si está dentro, (triángulo, Some(k)) si está
    /// sobre la arista opuesta al vértice k.
    fn locate(&self, start: u32, p: (i64, i64)) -> Option<(u32, Option<usize>)> {
        let mut cur = start;
        let mut off = 0usize;
        let cap = 4 * self.t.len() as u64 + 1000;
        for _ in 0..cap {
            let tr = &self.t[cur as usize];
            let mut moved = false;
            let mut zero = None;
            let mut zeros = 0;
            for kk in 0..3 {
                let k = (kk + off) % 3;
                let o = orient(self.p(tr.v[(k + 1) % 3]), self.p(tr.v[(k + 2) % 3]), p);
                if o < 0 {
                    if tr.n[k] == NONE {
                        return None;
                    }
                    cur = tr.n[k];
                    moved = true;
                    break;
                } else if o == 0 {
                    zeros += 1;
                    zero = Some(k);
                }
            }
            off = (off + 1) % 3;
            if !moved {
                return match zeros {
                    0 => Some((cur, None)),
                    1 => Some((cur, zero)),
                    _ => None,
                };
            }
        }
        None
    }

    /// Inserta el nodo p. En la fase de refinado, solo dentro del dominio.
    fn insert(&mut self, p: u32, start: u32) -> bool {
        let pp = self.p(p);
        let (t, edge) = match self.locate(start, pp) {
            Some(x) => x,
            None => return false,
        };
        if self.scanning {
            if self.inside[t as usize] == 0 {
                return false;
            }
            if let Some(k) = edge {
                let u = self.t[t as usize].n[k];
                if u == NONE || self.inside[u as usize] == 0 {
                    return false; // sobre el borde del dominio: no ocurre (aristas unitarias)
                }
            }
        }
        self.ins[p as usize] = 1;
        self.cur = self.cur.wrapping_add(1);
        self.touched.clear();
        let mut stack: Vec<u32> = Vec::new();
        match edge {
            None => {
                let tr = self.t[t as usize];
                let s = self.inside[t as usize];
                let [a, b, c] = tr.v;
                let [na, nb, nc] = tr.n;
                let t1 = self.alloc(Tri { v: [p, c, a], n: [nb, NONE, t] }, s);
                let t2 = self.alloc(Tri { v: [p, a, b], n: [nc, t, t1] }, s);
                self.t[t1 as usize].n[1] = t2;
                self.t[t as usize] = Tri { v: [p, b, c], n: [na, t1, t2] };
                self.repl(nb, t, t1);
                self.repl(nc, t, t2);
                for x in [t, t1, t2] {
                    stack.push(x);
                    self.touch(x);
                }
            }
            Some(k) => {
                self.t[t as usize].rot(k);
                let tr = self.t[t as usize];
                let s = self.inside[t as usize];
                let [a, b, c] = tr.v;
                let [u, nb, nc] = tr.n;
                let t2 = self.alloc(Tri { v: [a, p, c], n: [NONE, nb, t] }, s);
                self.t[t as usize] = Tri { v: [a, b, p], n: [NONE, t2, nc] };
                self.repl(nb, t, t2);
                stack.push(t);
                stack.push(t2);
                self.touch(t);
                self.touch(t2);
                if u != NONE {
                    let ut = self.t[u as usize];
                    let su = self.inside[u as usize];
                    let m = (0..3).find(|&m| ut.v[m] != b && ut.v[m] != c).unwrap_or(0);
                    self.t[u as usize].rot(m);
                    let ut = self.t[u as usize];
                    let d = ut.v[0];
                    let [_, ub, uc] = ut.n;
                    let u2 = self.alloc(Tri { v: [d, p, b], n: [t, ub, u] }, su);
                    self.t[u as usize] = Tri { v: [d, c, p], n: [t2, u2, uc] };
                    self.repl(ub, u, u2);
                    self.t[t as usize].n[0] = u2;
                    self.t[t2 as usize].n[0] = u;
                    stack.push(u);
                    stack.push(u2);
                    self.touch(u);
                    self.touch(u2);
                }
            }
        }
        // Legalización de Lawson.
        while let Some(t) = stack.pop() {
            let tr = self.t[t as usize];
            let k = match (0..3).find(|&k| tr.v[k] == p) {
                Some(k) => k,
                None => continue,
            };
            self.t[t as usize].rot(k);
            let tr = self.t[t as usize];
            let (b, c) = (tr.v[1], tr.v[2]);
            let u = tr.n[0];
            if u == NONE || (self.scanning && self.inside[u as usize] != self.inside[t as usize]) {
                continue;
            }
            let ut = self.t[u as usize];
            let m = match (0..3).find(|&m| ut.v[m] != b && ut.v[m] != c) {
                Some(m) => m,
                None => continue,
            };
            self.t[u as usize].rot(m);
            let ut = self.t[u as usize];
            let d = ut.v[0];
            let (pp, pb, pc, pd) = (self.p(p), self.p(b), self.p(c), self.p(d));
            let det = lifted(pp, pb, pc, pd, sq);
            let flip = det > 0 || (det == 0 && lifted(pp, pb, pc, pd, pert) > 0);
            if !flip {
                continue;
            }
            let (nb, ncc) = (tr.n[1], tr.n[2]);
            let (ub, uc) = (ut.n[1], ut.n[2]);
            self.t[t as usize] = Tri { v: [p, b, d], n: [ub, u, ncc] };
            self.t[u as usize] = Tri { v: [p, d, c], n: [uc, nb, t] };
            self.repl(ub, u, t);
            self.repl(nb, t, u);
            self.st.flips += 1;
            stack.push(t);
            stack.push(u);
            self.touch(t);
            self.touch(u);
        }
        if let Some(&x) = self.touched.last() {
            self.last = x;
        }
        if self.scanning {
            let touched = std::mem::take(&mut self.touched);
            for &x in &touched {
                self.rescan(x);
            }
            self.touched = touched;
        }
        true
    }

    /// ¿Está el triángulo de TIN₀ `which` (0: (a, d, e), 1: (a, e, b)) del cuadro (i, j) entero con dato?
    fn tri0_valid(&self, i: i64, j: i64, which: u8) -> bool {
        let g = self.g;
        if i < 0 || j < 0 || i as usize + 1 >= g.rows || j as usize + 1 >= g.cols {
            return false;
        }
        let [t1, t2] = g.tri0(i as usize, j as usize);
        g.tri_ok(if which == 0 { &t1 } else { &t2 })
    }

    /// Dentro del dominio de TIN₀, por el centroide del triángulo (exacto: se trabaja con 3 × coordenadas).
    fn classify(&self, t: u32, deg: &[u8]) -> u8 {
        let tr = self.t[t as usize];
        let (a, b, c) = (self.p(tr.v[0]), self.p(tr.v[1]), self.p(tr.v[2]));
        let c3 = a.0 + b.0 + c.0; // 3 × columna
        let r3 = -(a.1 + b.1 + c.1); // 3 × fila
        let (i, j) = (floor_div(r3, 3), floor_div(c3, 3));
        let (v3, u3) = (r3 - 3 * i, c3 - 3 * j);
        let inside = if v3 == 0 && u3 == 0 {
            // El centroide es un nodo (interior al triángulo): dentro si es nodo del dominio.
            self.in_grid(j, -i) && deg[self.node(j, -i)] > 0
        } else if v3 == u3 {
            self.tri0_valid(i, j, 0) || self.tri0_valid(i, j, 1)
        } else if v3 == 0 {
            self.tri0_valid(i, j, 1) || self.tri0_valid(i - 1, j, 0)
        } else if u3 == 0 {
            self.tri0_valid(i, j, 0) || self.tri0_valid(i, j - 1, 1)
        } else if v3 > u3 {
            self.tri0_valid(i, j, 0)
        } else {
            self.tri0_valid(i, j, 1)
        };
        inside as u8
    }

    fn rescan(&mut self, t: u32) {
        let i = t as usize;
        self.ver[i] = self.ver[i].wrapping_add(1);
        if self.inside[i] == 0 {
            self.err[i] = 0.0;
            self.cand[i] = NONE;
            return;
        }
        let (e, c) = self.scan(t);
        self.err[i] = e;
        self.cand[i] = c;
        if e > self.tol && c != NONE {
            self.heap.push((e.to_bits(), t, self.ver[i]));
            self.st.max_heap = self.st.max_heap.max(self.heap.len() as u64);
        }
    }

    fn plane(&self, t: u32) -> ([(i64, i64); 3], [f64; 3], f64, f64) {
        let g = self.g;
        let tr = self.t[t as usize];
        let pts = [self.p(tr.v[0]), self.p(tr.v[1]), self.p(tr.v[2])];
        let zs = [g.z[tr.v[0] as usize], g.z[tr.v[1] as usize], g.z[tr.v[2] as usize]];
        let (pa, pb, pc) = (pts[0], pts[1], pts[2]);
        let det = orient(pa, pb, pc) as f64;
        let (bx, by) = ((pb.0 - pa.0) as f64, (pb.1 - pa.1) as f64);
        let (cx, cy) = ((pc.0 - pa.0) as f64, (pc.1 - pa.1) as f64);
        let gx = ((zs[1] - zs[0]) * cy - (zs[2] - zs[0]) * by) / det;
        let gy = (bx * (zs[2] - zs[0]) - cx * (zs[1] - zs[0])) / det;
        (pts, zs, gx, gy)
    }

    /// Recorre los nodos dentro del triángulo (borde incluido) con `f(x, y, nodo)`.
    fn for_nodes(&self, pts: &[(i64, i64); 3], mut f: impl FnMut(i64, i64, usize)) {
        let ymin = pts.iter().map(|p| p.1).min().unwrap_or(0);
        let ymax = pts.iter().map(|p| p.1).max().unwrap_or(0);
        for y in ymin..=ymax {
            let (mut lo, mut hi) = (f64::INFINITY, f64::NEG_INFINITY);
            for k in 0..3 {
                let (p, q) = (pts[k], pts[(k + 1) % 3]);
                if p.1 == q.1 {
                    if p.1 == y {
                        lo = lo.min(p.0.min(q.0) as f64);
                        hi = hi.max(p.0.max(q.0) as f64);
                    }
                } else if y >= p.1.min(q.1) && y <= p.1.max(q.1) {
                    let x = p.0 as f64 + (y - p.1) as f64 * (q.0 - p.0) as f64 / (q.1 - p.1) as f64;
                    lo = lo.min(x);
                    hi = hi.max(x);
                }
            }
            if !(lo <= hi) {
                continue;
            }
            let (xa, xb) = ((lo - 1e-9).ceil() as i64, (hi + 1e-9).floor() as i64);
            for x in xa..=xb {
                f(x, y, self.node(x, y));
            }
        }
    }

    /// (error exacto del triángulo, nodo candidato a insertar).
    fn scan(&self, t: u32) -> (f64, u32) {
        let g = self.g;
        let (pts, zs, gx, gy) = self.plane(t);
        let (pa, pb, pc) = (pts[0], pts[1], pts[2]);
        let plane = |x: i64, y: i64| zs[0] + gx * (x - pa.0) as f64 + gy * (y - pa.1) as f64;
        // best: error máximo del triángulo; (cbest, cand): el candidato insertable de mayor error.
        let mut best = 0.0f64;
        let mut cbest = -1.0f64;
        let mut cand = NONE;
        self.for_nodes(&pts, |x, y, k| {
            if g.valid[k] == 0 || self.ins[k] != 0 {
                return;
            }
            let e = (g.z[k] - plane(x, y)).abs();
            best = best.max(e);
            if e > cbest {
                cbest = e;
                cand = k as u32;
            }
        });
        let inside = |q: (i64, i64)| orient(pa, pb, q) >= 0 && orient(pb, pc, q) >= 0 && orient(pc, pa, q) >= 0;
        for k in 0..3 {
            let (p, q) = (pts[k], pts[(k + 1) % 3]);
            let (zp, zq) = (zs[k], zs[(k + 1) % 3]);
            let (dx, dy) = (q.0 - p.0, q.1 - p.1);
            let mut eval = |num: i64, den: i64, n1: (i64, i64), n2: (i64, i64), s: f64, o1: (i64, i64), o2: (i64, i64)| {
                if !self.in_grid(n1.0, n1.1) || !self.in_grid(n2.0, n2.1) {
                    return;
                }
                let (k1, k2) = (self.node(n1.0, n1.1), self.node(n2.0, n2.1));
                if g.valid[k1] == 0 || g.valid[k2] == 0 {
                    return;
                }
                let tt = num as f64 / den as f64;
                let z0 = g.z[k1] * (1.0 - s) + g.z[k2] * s;
                let e = (zp + tt * (zq - zp) - z0).abs();
                best = best.max(e);
                if e <= cbest {
                    return;
                }
                // Extremos de la arista de TIN₀ cruzada y, si ya están, los terceros vértices de sus dos
                // triángulos (solo si ese triángulo de TIN₀ tiene dato); primero los que caen dentro de T.
                let mut pick: [(i64, i64, usize); 4] = [(0, 0, usize::MAX); 4];
                for (slot, nn) in [n1, n2, o1, o2].into_iter().enumerate() {
                    if self.in_grid(nn.0, nn.1) {
                        let kk = self.node(nn.0, nn.1);
                        if g.valid[kk] != 0 {
                            pick[slot] = (nn.0, nn.1, kk);
                        }
                    }
                }
                let mut c = NONE;
                for pass in 0..2 {
                    for &(x, y, kk) in &pick {
                        if kk != usize::MAX && self.ins[kk] == 0 && (pass == 1 || inside((x, y))) {
                            c = kk as u32;
                            break;
                        }
                    }
                    if c != NONE {
                        break;
                    }
                }
                if c != NONE {
                    cbest = e;
                    cand = c;
                }
            };
            // Verticales x = k: arista de TIN₀ (k, y0)–(k, y0+1); terceros vértices (k+1, y0) y (k−1, y0+1).
            if dx != 0 {
                let (a, b) = (p.0.min(q.0), p.0.max(q.0));
                for kx in a + 1..b {
                    let num = kx - p.0;
                    let ynum = num * dy;
                    let fl = floor_div(ynum, dx);
                    if fl * dx == ynum {
                        continue;
                    }
                    let y0 = p.1 + fl;
                    let s = (ynum - fl * dx) as f64 / dx as f64;
                    eval(num, dx, (kx, y0), (kx, y0 + 1), s, (kx + 1, y0), (kx - 1, y0 + 1));
                }
            }
            // Horizontales y = k: arista (x0, k)–(x0+1, k); terceros vértices (x0+1, k−1) y (x0, k+1).
            if dy != 0 {
                let (a, b) = (p.1.min(q.1), p.1.max(q.1));
                for ky in a + 1..b {
                    let num = ky - p.1;
                    let xnum = num * dx;
                    let fl = floor_div(xnum, dy);
                    if fl * dy == xnum {
                        continue;
                    }
                    let x0 = p.0 + fl;
                    let s = (xnum - fl * dy) as f64 / dy as f64;
                    eval(num, dy, (x0, ky), (x0 + 1, ky), s, (x0 + 1, ky - 1), (x0, ky + 1));
                }
            }
            // Diagonales de TIN₀, x + y = k: arista (x0, k−x0)–(x0+1, k−x0−1); terceros vértices d y b del cuadro.
            let (fp, fq) = (p.0 + p.1, q.0 + q.1);
            let df = fq - fp;
            if df != 0 {
                let (a, b) = (fp.min(fq), fp.max(fq));
                for kf in a + 1..b {
                    let num = kf - fp;
                    let xnum = num * dx;
                    let fl = floor_div(xnum, df);
                    if fl * df == xnum {
                        continue;
                    }
                    let x0 = p.0 + fl;
                    let s = (xnum - fl * df) as f64 / df as f64;
                    eval(num, df, (x0, kf - x0), (x0 + 1, kf - x0 - 1), s, (x0, kf - x0 - 1), (x0 + 1, kf - x0));
                }
            }
        }
        (best, cand)
    }

    fn run(&mut self) {
        while let Some((eb, t, v)) = self.heap.pop() {
            if self.ver[t as usize] != v {
                continue;
            }
            if f64::from_bits(eb) <= self.tol {
                continue;
            }
            let c = self.cand[t as usize];
            if c == NONE || self.ins[c as usize] != 0 {
                self.st.stale_rescans += 1;
                self.rescan(t);
                continue;
            }
            if self.insert(c, t) {
                self.st.insertions += 1;
            } else {
                self.st.locate_fail += 1;
            }
        }
    }
}

pub fn simplify(g: &Grid, deg: &[u8], tol: f64) -> Result<Simplified, BuildError> {
    let mut m = Mesh::new(g, tol);
    // Fase 1: nodos del borde de TIN₀ (contorno y huecos), sin refinar.
    let mut nb = 0u64;
    for k in 0..g.rows * g.cols {
        if deg[k] > 0 && deg[k] < 6 {
            nb += 1;
            if m.ins[k] == 0 {
                let start = m.last;
                if !m.insert(k as u32, start) {
                    return Err(BuildError::Internal);
                }
            }
        }
    }
    m.st.boundary_nodes = nb;
    // Clasificación y primer escaneo.
    for t in 0..m.t.len() as u32 {
        m.inside[t as usize] = m.classify(t, deg);
    }
    m.scanning = true;
    for t in 0..m.t.len() as u32 {
        m.rescan(t);
    }
    // Fase 2: refinado voraz.
    m.run();
    // Resultado y autocomprobaciones.
    let mut faces = Vec::new();
    let mut area2 = 0u64;
    let mut over = 0u64;
    let mut maxe = 0f64;
    for t in 0..m.t.len() {
        if m.inside[t] == 0 {
            continue;
        }
        let tr = m.t[t];
        let o = orient(m.p(tr.v[0]), m.p(tr.v[1]), m.p(tr.v[2]));
        if o <= 0 {
            return Err(BuildError::Internal);
        }
        area2 += o as u64;
        if m.err[t] > tol {
            over += 1;
        }
        maxe = maxe.max(m.err[t]);
        faces.push(tr.v);
    }
    // RMS y media con signo (TIN − TIN₀) en los nodos del dominio, cada uno una vez.
    let mut seen = vec![0u8; g.rows * g.cols];
    let (mut s1, mut s2, mut cnt) = (0f64, 0f64, 0u64);
    for t in 0..m.t.len() {
        if m.inside[t] == 0 {
            continue;
        }
        let (pts, zs, gx, gy) = m.plane(t as u32);
        m.for_nodes(&pts, |x, y, k| {
            if seen[k] != 0 || deg[k] == 0 {
                return;
            }
            seen[k] = 1;
            let d = zs[0] + gx * (x - pts[0].0) as f64 + gy * (y - pts[0].1) as f64 - g.z[k];
            s1 += d;
            s2 += d * d;
            cnt += 1;
        });
    }
    let domain = deg.iter().filter(|&&d| d > 0).count() as u64;
    if cnt != domain {
        return Err(BuildError::Internal);
    }
    let mut st = m.st.clone();
    st.area2 = area2;
    st.final_over_tol = over;
    st.max_err = maxe;
    st.rms = if cnt > 0 { (s2 / cnt as f64).sqrt() } else { 0.0 };
    st.mean = if cnt > 0 { s1 / cnt as f64 } else { 0.0 };
    Ok(Simplified { faces, stats: st })
}
