//! Verificadores de un TIN frente a TIN₀ (H58), escritos aparte del simplificador: no usan nada de `greedy.rs`.
//!
//! **`check`, por muestreo.**
//!
//! Recorre cada cara del TIN a comprobar, localiza por coordenadas baricéntricas los nodos de TIN₀ y las muestras
//! que caen dentro y compara su cota interpolada con la de TIN₀ en ese punto. Las muestras son `sub × sub` por
//! cuadro de TIN₀, en (i + (a + 0,5)/sub, j + (b + 0,5)/sub); la muestra (a, b) del cuadro (i, j) es de TIN₀ si
//! lo es su triángulo: (a, d, e) cuando a > b y (a, e, b) cuando a < b. Sobre la diagonal (a = b) los dos dan la
//! misma cota, y la muestra es de TIN₀ si lo es cualquiera de los dos.
//!
//! Salida (`CHECK_LEN` valores):
//!  0 error máximo en los nodos de TIN₀ cubiertos por el TIN
//!  1 error máximo en las muestras de TIN₀ cubiertas por el TIN
//!  2 nodos de TIN₀ (vértices de algún triángulo de TIN₀)          3 de ellos, sin cubrir por el TIN
//!  4 muestras de TIN₀                                              5 de ellas, sin cubrir por el TIN
//!  6 muestras del TIN fuera de TIN₀ (sobra cobertura)
//!  7 área del TIN y 8 área de TIN₀, en celdas (× dx·dy para m²)
//!  9 caras degeneradas (área 0)                                   10 caras horarias en (E, N)
//! 11 caras
//!
//! **`check_exact`, exacto.** Recorta cada triángulo de TIN₀ con cada cara del TIN (Sutherland–Hodgman) y evalúa
//! la diferencia de los dos planos en los vértices de cada polígono, donde está su máximo. Salida (`EXACT_LEN`):
//!  0 error máximo   1 área del TIN   2 área de TIN₀   3 área de TIN₀ cubierta por el TIN (en celdas)
//!  4 caras no antihorarias   5 caras   6 piezas recortadas   7 pares revisados

use crate::tin::Grid;

const EPS: f64 = 1e-9;

#[inline]
fn tin0_at(g: &Grid, sub: usize, m: usize, n: usize) -> Option<f64> {
    let (i, a) = (m / sub, m % sub);
    let (j, b) = (n / sub, n % sub);
    let v = (a as f64 + 0.5) / sub as f64;
    let u = (b as f64 + 0.5) / sub as f64;
    let [t1, t2] = g.tri0(i, j);
    let (za, zb, zd, ze) = (g.z[t1[0]], g.z[t2[2]], g.z[t1[1]], g.z[t1[2]]);
    let (o1, o2) = (g.tri_ok(&t1), g.tri_ok(&t2));
    if a >= b && o1 {
        Some(za + (zd - za) * (v - u) + (ze - za) * u)
    } else if a <= b && o2 {
        Some(za + (zb - za) * (u - v) + (ze - za) * v)
    } else {
        None
    }
}

pub fn check(g: &Grid, pr: &[f64], pc: &[f64], pz: &[f64], faces: &[u32], sub: usize) -> [f64; 12] {
    let mut out = [0f64; 12];
    out[11] = (faces.len() / 3) as f64;
    if g.rows < 2 || g.cols < 2 {
        return out;
    }
    let (hq, wq) = (g.rows - 1, g.cols - 1);
    let n = g.rows * g.cols;
    let mut in0 = vec![0u8; n];
    let mut ntri0 = 0u64;
    for i in 0..hq {
        for j in 0..wq {
            for t in g.tri0(i, j).iter() {
                if g.tri_ok(t) {
                    ntri0 += 1;
                    for &v in t {
                        in0[v] = 1;
                    }
                }
            }
        }
    }
    let (nsr, nsc) = (hq * sub, wq * sub);
    let mut cov = vec![0u64; (nsr * nsc).div_ceil(64)];
    let mut ncov = vec![0u8; n];
    let fs = sub as f64;
    let (mut e_nodes, mut e_samp, mut area) = (0f64, 0f64, 0f64);
    let (mut s_out, mut n_deg, mut n_cw) = (0u64, 0u64, 0u64);
    for f in faces.chunks_exact(3) {
        let (i1, i2, i3) = (f[0] as usize, f[1] as usize, f[2] as usize);
        let (r1, c1, z1) = (pr[i1], pc[i1], pz[i1]);
        let (r2, c2, z2) = (pr[i2], pc[i2], pz[i2]);
        let (r3, c3, z3) = (pr[i3], pc[i3], pz[i3]);
        let det = (r2 - r1) * (c3 - c1) - (r3 - r1) * (c2 - c1);
        // En (E, N) = (c, −r) el área con signo es det.
        if det == 0.0 {
            n_deg += 1;
            continue;
        }
        if det < 0.0 {
            n_cw += 1;
        }
        area += det.abs() / 2.0;
        let bary = |r: f64, c: f64| -> Option<f64> {
            let l2 = ((r - r1) * (c3 - c1) - (r3 - r1) * (c - c1)) / det;
            let l3 = ((r2 - r1) * (c - c1) - (r - r1) * (c2 - c1)) / det;
            let l1 = 1.0 - l2 - l3;
            if l1 >= -EPS && l2 >= -EPS && l3 >= -EPS {
                Some(l1 * z1 + l2 * z2 + l3 * z3)
            } else {
                None
            }
        };
        let (rmin, rmax) = (r1.min(r2).min(r3), r1.max(r2).max(r3));
        let (cmin, cmax) = (c1.min(c2).min(c3), c1.max(c2).max(c3));
        // Nodos.
        let ra = (rmin - EPS).ceil().max(0.0) as usize;
        let rb = ((rmax + EPS).floor() as i64).min(g.rows as i64 - 1);
        let ca = (cmin - EPS).ceil().max(0.0) as usize;
        let cb = ((cmax + EPS).floor() as i64).min(g.cols as i64 - 1);
        if rb >= 0 && cb >= 0 {
            for r in ra..=rb as usize {
                for c in ca..=cb as usize {
                    let k = g.idx(r, c);
                    if in0[k] == 0 {
                        continue;
                    }
                    if let Some(zi) = bary(r as f64, c as f64) {
                        e_nodes = e_nodes.max((zi - g.z[k]).abs());
                        ncov[k] = 1;
                    }
                }
            }
        }
        // Muestras.
        let ma = (rmin * fs - 0.5 - EPS).ceil().max(0.0) as usize;
        let mb = ((rmax * fs - 0.5 + EPS).floor() as i64).min(nsr as i64 - 1);
        let na = (cmin * fs - 0.5 - EPS).ceil().max(0.0) as usize;
        let nb = ((cmax * fs - 0.5 + EPS).floor() as i64).min(nsc as i64 - 1);
        if mb < 0 || nb < 0 {
            continue;
        }
        for m in ma..=mb as usize {
            let rs = (m as f64 + 0.5) / fs;
            for nn in na..=nb as usize {
                let cs = (nn as f64 + 0.5) / fs;
                if let Some(zi) = bary(rs, cs) {
                    match tin0_at(g, sub, m, nn) {
                        Some(z0) => {
                            e_samp = e_samp.max((zi - z0).abs());
                            let q = m * nsc + nn;
                            cov[q >> 6] |= 1u64 << (q & 63);
                        }
                        None => s_out += 1,
                    }
                }
            }
        }
    }
    let (mut ns0, mut ns_unc) = (0u64, 0u64);
    for m in 0..nsr {
        for nn in 0..nsc {
            if tin0_at(g, sub, m, nn).is_some() {
                ns0 += 1;
                let q = m * nsc + nn;
                if cov[q >> 6] & (1u64 << (q & 63)) == 0 {
                    ns_unc += 1;
                }
            }
        }
    }
    let n0 = in0.iter().filter(|&&v| v != 0).count();
    let n_unc = (0..n).filter(|&k| in0[k] != 0 && ncov[k] == 0).count();
    out[0] = e_nodes;
    out[1] = e_samp;
    out[2] = n0 as f64;
    out[3] = n_unc as f64;
    out[4] = ns0 as f64;
    out[5] = ns_unc as f64;
    out[6] = s_out as f64;
    out[7] = area;
    out[8] = ntri0 as f64 / 2.0;
    out[9] = n_deg as f64;
    out[10] = n_cw as f64;
    out
}

fn clip(poly: &[(f64, f64)], a: (f64, f64), b: (f64, f64)) -> Vec<(f64, f64)> {
    // Semiplano izquierdo de a→b (borde incluido).
    let side = |p: (f64, f64)| (b.0 - a.0) * (p.1 - a.1) - (b.1 - a.1) * (p.0 - a.0);
    let mut out = Vec::with_capacity(poly.len() + 2);
    for i in 0..poly.len() {
        let (p, q) = (poly[i], poly[(i + 1) % poly.len()]);
        let (sp, sq) = (side(p), side(q));
        if sp >= 0.0 {
            out.push(p);
        }
        if (sp >= 0.0) != (sq >= 0.0) {
            let t = sp / (sp - sq);
            out.push((p.0 + t * (q.0 - p.0), p.1 + t * (q.1 - p.1)));
        }
    }
    out
}

fn area(poly: &[(f64, f64)]) -> f64 {
    let mut s = 0.0;
    for i in 0..poly.len() {
        let (p, q) = (poly[i], poly[(i + 1) % poly.len()]);
        s += p.0 * q.1 - q.0 * p.1;
    }
    s / 2.0
}

pub fn check_exact(g: &Grid, pr: &[f64], pc: &[f64], pz: &[f64], faces: &[u32]) -> [f64; 8] {
    let (h, w) = (g.rows, g.cols);
    let ok = |r: usize, c: usize| g.valid[r * w + c] != 0;
    let zz = |r: usize, c: usize| g.z[r * w + c];
    let mut a0 = 0.0;
    for i in 0..h - 1 {
        for j in 0..w - 1 {
            for t in g.tri0(i, j).iter() {
                if g.tri_ok(t) {
                    a0 += 0.5;
                }
            }
        }
    }
    let (mut emax, mut at, mut acov) = (0f64, 0f64, 0f64);
    let (mut ncw, mut pieces, mut pairs) = (0u64, 0u64, 0u64);
    for f in faces.chunks_exact(3) {
        // (x, y) = (columna, −fila): antihorario en (E, N).
        let v: Vec<(f64, f64, f64)> = f.iter().map(|&k| (pc[k as usize], -pr[k as usize], pz[k as usize])).collect();
        let tri = [(v[0].0, v[0].1), (v[1].0, v[1].1), (v[2].0, v[2].1)];
        let det = area(&tri) * 2.0;
        if det <= 0.0 {
            ncw += 1;
            continue;
        }
        at += det / 2.0;
        let (bx, by, cx, cy) = (v[1].0 - v[0].0, v[1].1 - v[0].1, v[2].0 - v[0].0, v[2].1 - v[0].1);
        let gx = ((v[1].2 - v[0].2) * cy - (v[2].2 - v[0].2) * by) / det;
        let gy = (bx * (v[2].2 - v[0].2) - cx * (v[1].2 - v[0].2)) / det;
        let plane = |x: f64, y: f64| v[0].2 + gx * (x - v[0].0) + gy * (y - v[0].1);
        let rmin = -(tri.iter().map(|p| p.1).fold(f64::NEG_INFINITY, f64::max));
        let rmax = -(tri.iter().map(|p| p.1).fold(f64::INFINITY, f64::min));
        let cmin = tri.iter().map(|p| p.0).fold(f64::INFINITY, f64::min);
        let cmax = tri.iter().map(|p| p.0).fold(f64::NEG_INFINITY, f64::max);
        let i0 = rmin.floor().max(0.0) as usize;
        let i1 = ((rmax.ceil() as i64).min(h as i64 - 1)).max(0) as usize;
        let j0 = cmin.floor().max(0.0) as usize;
        let j1 = ((cmax.ceil() as i64).min(w as i64 - 1)).max(0) as usize;
        for i in i0..i1 {
            for j in j0..j1 {
                // Triángulos de TIN₀ del cuadro: (a, d, e) y (a, e, b).
                let a = (j as f64, -(i as f64), (i, j));
                let b = ((j + 1) as f64, -(i as f64), (i, j + 1));
                let d = (j as f64, -((i + 1) as f64), (i + 1, j));
                let e = ((j + 1) as f64, -((i + 1) as f64), (i + 1, j + 1));
                for t0 in [[a, d, e], [a, e, b]] {
                    if !t0.iter().all(|p| ok(p.2 .0, p.2 .1)) {
                        continue;
                    }
                    pairs += 1;
                    let mut poly: Vec<(f64, f64)> = t0.iter().map(|p| (p.0, p.1)).collect();
                    for k in 0..3 {
                        poly = clip(&poly, tri[k], tri[(k + 1) % 3]);
                        if poly.len() < 3 {
                            break;
                        }
                    }
                    if poly.len() < 3 {
                        continue;
                    }
                    let ar = area(&poly);
                    if ar <= 1e-12 {
                        continue;
                    }
                    pieces += 1;
                    acov += ar;
                    let (z1, z2, z3) = (zz(t0[0].2 .0, t0[0].2 .1), zz(t0[1].2 .0, t0[1].2 .1), zz(t0[2].2 .0, t0[2].2 .1));
                    let (ux, uy) = (t0[1].0 - t0[0].0, t0[1].1 - t0[0].1);
                    let (wx, wy) = (t0[2].0 - t0[0].0, t0[2].1 - t0[0].1);
                    let d0 = ux * wy - uy * wx;
                    let hx = ((z2 - z1) * wy - (z3 - z1) * uy) / d0;
                    let hy = (ux * (z3 - z1) - wx * (z2 - z1)) / d0;
                    for &(x, y) in &poly {
                        let zt = z1 + hx * (x - t0[0].0) + hy * (y - t0[0].1);
                        emax = emax.max((plane(x, y) - zt).abs());
                    }
                }
            }
        }
    }
    [emax, at, a0, acov, ncw as f64, (faces.len() / 3) as f64, pieces as f64, pairs as f64]
}
