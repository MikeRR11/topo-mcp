//! Verificador de un TIN frente a TIN₀ (H58, criterio 4), escrito aparte del simplificador: no usa el quadtree.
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
