// Copyright (C) Floden-projektet. Licens: GPL-3.0-or-later.
//! Nord2000 terrängförenkling (TC-101327), terränggeometri, ekvivalent plan mark och skärmtolkning.

use crate::akustik::ANTAL_BAND;
use crate::binar_io::TerrangprofilData;
use crate::nord2000_prim::{calc_fzd_pi_half, heaviside, langd, normlinje, MINSTA_HOJD_M};

const KONVEX_MARGINAL_M: f64 = 0.0001;
const MAX_ANTAL_SEGMENT_TC_101327: usize = 10;

pub struct TerrangScratch {
    behallna: Vec<usize>,
    alla: Vec<usize>,
    pub tc_prof: TerrangprofilData,
    pub geo: Terranggeometri,
}

impl TerrangScratch {
    pub fn ny() -> Self {
        Self {
            behallna: Vec::with_capacity(16),
            alla: Vec::with_capacity(32),
            tc_prof: TerrangprofilData {
                x_m: Vec::with_capacity(32),
                z_m: Vec::with_capacity(32),
                flodesresistivitet_knsm4: Vec::with_capacity(32),
                rahet_m: Vec::with_capacity(32),
                kalla_hojd_m: 0.0,
                mottagare_hojd_m: 0.0,
            },
            geo: Terranggeometri {
                x_m: Vec::with_capacity(32),
                z_m: Vec::with_capacity(32),
                flodesresistivitet_knsm4: Vec::with_capacity(32),
                rahet_m: Vec::with_capacity(32),
                x_s_m: 0.0,
                z_s_m: 0.0,
                x_r_m: 0.0,
                z_r_m: 0.0,
                h_s_m: 0.0,
                h_r_m: 0.0,
                r_sr_m: 0.0,
                d_bas_tot_m: 0.0,
                d_bas_m: Vec::with_capacity(32),
                h_bas_m: Vec::with_capacity(32),
            },
        }
    }
}

fn storsta_tillatna_avvikelse_m(avstand_m: f64) -> Result<f64, String> {
    if avstand_m <= 0.0 {
        return Err("Avståndet d ska vara större än 0.".to_string());
    }
    if avstand_m <= 50.0 {
        Ok(0.1)
    } else if avstand_m < 500.0 {
        Ok(0.002 * avstand_m)
    } else {
        Ok(1.0)
    }
}

fn storsta_avvikelse(x: &[f64], z: &[f64], forsta: usize, sista: usize) -> Result<(f64, isize), String> {
    if forsta + 1 >= sista {
        return Ok((0.0, -1));
    }
    let (x1, z1, x2, z2) = (x[forsta], z[forsta], x[sista], z[sista]);
    let dx = x2 - x1;
    let dz = z2 - z1;
    let kvadrat = dx * dx + dz * dz;
    if kvadrat <= 0.0 {
        return Err("NormLine kräver två skilda punkter på linjen.".to_string());
    }
    let mut max_kryss = 0.0;
    let mut index = -1isize;
    for i in (forsta + 1)..sista {
        let kryss = (dx * (z[i] - z1) - dz * (x[i] - x1)).abs();
        if kryss > max_kryss {
            max_kryss = kryss;
            index = i as isize;
        }
    }
    Ok((max_kryss / kvadrat.sqrt(), index))
}

/// Förenklar en tät terrängprofil enligt `REGLER_TC_101327` (`max_antal_segment = 10`) utan allokeringar.
pub fn forenkla_terrang_tc101327_in_buf(
    profil: &TerrangprofilData,
    scratch: &mut TerrangScratch,
) -> Result<(), String> {
    let x = &profil.x_m;
    let z = &profil.z_m;
    let n = x.len();
    let avstand = x[n - 1] - x[0];
    let grans = storsta_tillatna_avvikelse_m(avstand)?;

    // Cachea (start, slut, r_max, bast_punkt) per aktivt intervall (max 10 segment).
    let (init_r, init_p) = storsta_avvikelse(x, z, 0, n - 1)?;
    let mut intervall = [(0usize, 0usize, 0.0f64, -1isize); MAX_ANTAL_SEGMENT_TC_101327];
    intervall[0] = (0, n - 1, init_r, init_p);
    let mut n_seg = 1usize;

    while n_seg < MAX_ANTAL_SEGMENT_TC_101327 {
        let mut basta_k: Option<(usize, f64, usize)> = None;
        for (k, &(_, _, r_max, punkt)) in intervall[..n_seg].iter().enumerate() {
            if punkt >= 0 && r_max > grans && basta_k.is_none_or(|(_, br, _)| r_max > br) {
                basta_k = Some((k, r_max, punkt as usize));
            }
        }
        let Some((k, _, punkt)) = basta_k else {
            break;
        };
        let (a, b, _, _) = intervall[k];
        let (r1, p1) = storsta_avvikelse(x, z, a, punkt)?;
        let (r2, p2) = storsta_avvikelse(x, z, punkt, b)?;
        intervall.copy_within(k + 1..n_seg, k + 2);
        intervall[k] = (a, punkt, r1, p1);
        intervall[k + 1] = (punkt, b, r2, p2);
        n_seg += 1;
    }

    scratch.behallna.clear();
    scratch.behallna.push(0);
    for &(_, slut, _, _) in &intervall[..n_seg] {
        scratch.behallna.push(slut);
    }

    scratch.alla.clear();
    scratch.alla.extend_from_slice(&scratch.behallna);
    for i in 1..(n - 1) {
        let prev = (profil.flodesresistivitet_knsm4[i - 1], profil.rahet_m[i - 1]);
        let curr = (profil.flodesresistivitet_knsm4[i], profil.rahet_m[i]);
        if curr != prev {
            scratch.alla.push(i);
        }
    }
    scratch.alla.sort_unstable();
    scratch.alla.dedup();

    let ut = &mut scratch.tc_prof;
    ut.x_m.clear();
    ut.z_m.clear();
    ut.flodesresistivitet_knsm4.clear();
    ut.rahet_m.clear();
    let beh = &scratch.behallna;
    let n_beh = beh.len();
    let mut seg_i = 0usize;
    let mut xa = x[beh[0]];
    let mut za = z[beh[0]];
    let mut xb = x[beh[1]];
    let mut zb = z[beh[1]];
    for &idx in &scratch.alla {
        let xi = x[idx];
        ut.x_m.push(xi);
        while seg_i + 1 < n_beh && idx > beh[seg_i + 1] {
            seg_i += 1;
            xa = xb;
            za = zb;
            if seg_i + 1 < n_beh {
                xb = x[beh[seg_i + 1]];
                zb = z[beh[seg_i + 1]];
            }
        }
        if idx == beh[seg_i] {
            ut.z_m.push(z[idx]);
        } else if seg_i + 1 < n_beh && idx == beh[seg_i + 1] {
            ut.z_m.push(z[idx]);
        } else if xb == xa {
            ut.z_m.push(za);
        } else {
            let t = (xi - xa) / (xb - xa);
            ut.z_m.push(za + t * (zb - za));
        }
    }
    let last_idx = scratch.alla.len() - 1;
    for &idx in &scratch.alla[..last_idx] {
        ut.flodesresistivitet_knsm4
            .push(profil.flodesresistivitet_knsm4[idx]);
        ut.rahet_m.push(profil.rahet_m[idx]);
    }
    ut.kalla_hojd_m = profil.kalla_hojd_m;
    ut.mottagare_hojd_m = profil.mottagare_hojd_m;
    ut.validera()?;
    Ok(())
}

/// Förenklar en tät terrängprofil enligt `REGLER_TC_101327` (`max_antal_segment = 10`).
#[allow(dead_code)]
pub fn forenkla_terrang_tc101327(profil: &TerrangprofilData) -> Result<TerrangprofilData, String> {
    let mut scratch = TerrangScratch::ny();
    forenkla_terrang_tc101327_in_buf(profil, &mut scratch)?;
    Ok(scratch.tc_prof)
}

#[derive(Debug, Clone)]
pub struct Terranggeometri {
    pub x_m: Vec<f64>,
    pub z_m: Vec<f64>,
    pub flodesresistivitet_knsm4: Vec<f64>,
    pub rahet_m: Vec<f64>,
    pub x_s_m: f64,
    pub z_s_m: f64,
    pub x_r_m: f64,
    pub z_r_m: f64,
    pub h_s_m: f64,
    pub h_r_m: f64,
    pub r_sr_m: f64,
    pub d_bas_tot_m: f64,
    pub d_bas_m: Vec<f64>,
    pub h_bas_m: Vec<f64>,
}

pub fn terranggeometri_in_buf(
    profil: &TerrangprofilData,
    geo: &mut Terranggeometri,
) -> Result<(), String> {
    geo.x_m.clear();
    geo.x_m.extend_from_slice(&profil.x_m);
    geo.z_m.clear();
    geo.z_m.extend_from_slice(&profil.z_m);
    let n = geo.x_m.len();
    let (x_ps, z_ps, x_pr, z_pr) = (geo.x_m[0], geo.z_m[0], geo.x_m[n - 1], geo.z_m[n - 1]);
    let x_s = x_ps;
    let z_s = z_ps + profil.kalla_hojd_m.max(MINSTA_HOJD_M);
    let x_r = x_pr;
    let z_r = z_pr + profil.mottagare_hojd_m.max(MINSTA_HOJD_M);
    let (x_sg, z_sg, h_s) = normlinje(geo.x_m[0], geo.z_m[0], geo.x_m[1], geo.z_m[1], x_s, z_s)?;
    let (x_rg, z_rg, h_r) = normlinje(
        geo.x_m[n - 2],
        geo.z_m[n - 2],
        geo.x_m[n - 1],
        geo.z_m[n - 1],
        x_r,
        z_r,
    )?;
    if h_s <= 0.0 || h_r <= 0.0 {
        return Err("Källa eller mottagare ligger inte ovanför sitt närmaste terrängsegment.".to_string());
    }
    if x_sg < geo.x_m[0] {
        geo.x_m[0] = x_sg;
        geo.z_m[0] = z_sg;
    }
    if x_rg > geo.x_m[n - 1] {
        geo.x_m[n - 1] = x_rg;
        geo.z_m[n - 1] = z_rg;
    }
    geo.d_bas_m.clear();
    geo.h_bas_m.clear();
    let dx_bas = x_pr - x_ps;
    let dz_bas = z_pr - z_ps;
    let kvad_bas = dx_bas * dx_bas + dz_bas * dz_bas;
    if kvad_bas <= 0.0 {
        return Err("NormLine kräver två skilda punkter på linjen.".to_string());
    }
    let inv_kvad_bas = 1.0 / kvad_bas;
    let len_bas = kvad_bas.sqrt();
    let inv_len_bas = 1.0 / len_bas;
    for i in 0..n {
        let x01 = geo.x_m[i] - x_ps;
        let y01 = geo.z_m[i] - z_ps;
        let c = (dx_bas * x01 + dz_bas * y01) * inv_kvad_bas;
        let x0 = c * dx_bas + x_ps;
        let z0 = c * dz_bas + z_ps;
        let h = (dx_bas * y01 - dz_bas * x01) * inv_len_bas;
        geo.d_bas_m.push(langd(x_ps, z_ps, x0, z0));
        geo.h_bas_m.push(h);
    }
    geo.flodesresistivitet_knsm4.clear();
    geo.flodesresistivitet_knsm4
        .extend_from_slice(&profil.flodesresistivitet_knsm4);
    geo.rahet_m.clear();
    geo.rahet_m.extend_from_slice(&profil.rahet_m);
    geo.x_s_m = x_s;
    geo.z_s_m = z_s;
    geo.x_r_m = x_r;
    geo.z_r_m = z_r;
    geo.h_s_m = h_s;
    geo.h_r_m = h_r;
    geo.r_sr_m = langd(x_s, z_s, x_r, z_r);
    geo.d_bas_tot_m = langd(x_ps, z_ps, x_pr, z_pr);
    Ok(())
}

#[allow(dead_code)]
pub fn terranggeometri(profil: &TerrangprofilData) -> Result<Terranggeometri, String> {
    let mut geo = TerrangScratch::ny().geo;
    terranggeometri_in_buf(profil, &mut geo)?;
    Ok(geo)
}

#[derive(Debug, Clone, Copy)]
pub struct EkvivalentPlanMark {
    pub alfa_m: f64,
    pub beta: f64,
    pub delta_h_m: f64,
}

pub fn ekvivalent_plan_mark(x_m: &[f64], z_m: &[f64]) -> EkvivalentPlanMark {
    let n = x_m.len();
    let x1 = x_m[0];
    let xn = x_m[n - 1];
    let x_medel = (xn + x1) / 2.0;
    let mut z_medel = 0.0;
    for i in 0..n - 1 {
        let (xi, xi1, zi) = (x_m[i], x_m[i + 1], z_m[i]);
        let gamma = (z_m[i + 1] - zi) / (xi1 - xi);
        z_medel += gamma / 2.0 * (xi1 * xi1 - xi * xi) + (zi - gamma * xi) * (xi1 - xi);
    }
    z_medel /= xn - x1;
    let t2 = (xn.powi(3) - x1.powi(3)) / 3.0
        - x_medel * (xn * xn - x1 * x1)
        + x_medel * x_medel * (xn - x1);
    let mut t1 = 0.0;
    for i in 0..n - 1 {
        let (xi, xi1, zi) = (x_m[i], x_m[i + 1], z_m[i]);
        let gamma = (z_m[i + 1] - zi) / (xi1 - xi);
        t1 += gamma / 3.0 * (xi1.powi(3) - xi.powi(3))
            + (zi - z_medel - gamma * (xi + x_medel)) / 2.0 * (xi1 * xi1 - xi * xi)
            + x_medel * (gamma * xi - zi + z_medel) * (xi1 - xi);
    }
    let beta = t1 / t2;
    let alfa = z_medel - x_medel * beta;

    let mut yta = 0.0;
    for i in 0..n - 1 {
        let (xi, xi1) = (x_m[i], x_m[i + 1]);
        let hi = z_m[i] - alfa - beta * xi;
        let hi1 = z_m[i + 1] - alfa - beta * xi1;
        let a_i = if hi * hi1 >= 0.0 {
            (hi1 + hi) / 2.0 * (xi1 - xi)
        } else {
            let x_x = hi.abs() / (hi1.abs() + hi.abs()) * (xi1 - xi) + xi;
            if hi > 0.0 {
                hi / 2.0 * (x_x - xi)
            } else {
                hi1 / 2.0 * (xi1 - x_x)
            }
        };
        yta += a_i.max(0.0);
    }
    EkvivalentPlanMark {
        alfa_m: alfa,
        beta,
        delta_h_m: yta / (xn - x1),
    }
}

#[derive(Debug, Clone, Copy)]
pub struct GeometriOverPlanMark {
    pub x_sge_m: f64,
    pub z_sge_m: f64,
    pub x_s_fot_m: f64,
    pub z_s_fot_m: f64,
    pub h_se_m: f64,
    pub h_re_m: f64,
    pub d_e_m: f64,
    dx_ge: f64,
    dz_ge: f64,
    inv_kvad_ge: f64,
}

impl GeometriOverPlanMark {
    #[inline]
    pub fn avstand_langs_mark_m(&self, x_m: f64, z_m: f64) -> Result<f64, String> {
        let c = (self.dx_ge * (x_m - self.x_sge_m) + self.dz_ge * (z_m - self.z_sge_m))
            * self.inv_kvad_ge;
        let x0 = c * self.dx_ge + self.x_sge_m;
        let z0 = c * self.dz_ge + self.z_sge_m;
        Ok(langd(self.x_s_fot_m, self.z_s_fot_m, x0, z0))
    }
}

pub fn geometri_over_plan_mark(
    geo: &Terranggeometri,
    plan: &EkvivalentPlanMark,
) -> Result<GeometriOverPlanMark, String> {
    let (x_sge, z_sge) = (geo.x_s_m, plan.alfa_m + plan.beta * geo.x_s_m);
    let (x_rge, z_rge) = (geo.x_r_m, plan.alfa_m + plan.beta * geo.x_r_m);
    let dx_ge = x_rge - x_sge;
    let dz_ge = z_rge - z_sge;
    let kvad_ge = dx_ge * dx_ge + dz_ge * dz_ge;
    if kvad_ge <= 0.0 {
        return Err("NormLine kräver två skilda punkter på linjen.".to_string());
    }
    let (xs0, zs0, h_se) = normlinje(x_sge, z_sge, x_rge, z_rge, geo.x_s_m, geo.z_s_m)?;
    let (xr0, zr0, h_re) = normlinje(x_sge, z_sge, x_rge, z_rge, geo.x_r_m, geo.z_r_m)?;
    Ok(GeometriOverPlanMark {
        x_sge_m: x_sge,
        z_sge_m: z_sge,
        x_s_fot_m: xs0,
        z_s_fot_m: zs0,
        h_se_m: h_se.max(MINSTA_HOJD_M),
        h_re_m: h_re.max(MINSTA_HOJD_M),
        d_e_m: langd(xs0, zs0, xr0, zr0),
        dx_ge,
        dz_ge,
        inv_kvad_ge: 1.0 / kvad_ge,
    })
}

pub fn planhetsparameter_rf(
    frekvens_hz: f64,
    over_plan: &GeometriOverPlanMark,
    delta_h_m: f64,
    c_m_s: f64,
) -> f64 {
    let f = frekvens_hz.min(2000.0);
    let vaglangd = c_m_s / f;
    let summa = over_plan.h_se_m + over_plan.h_re_m;
    let delta_r2 = ((summa + 2.0 * delta_h_m).powi(2) + over_plan.d_e_m.powi(2)).sqrt()
        - (summa * summa + over_plan.d_e_m.powi(2)).sqrt();
    let kvot = delta_r2 / vaglangd;
    if kvot <= 0.01 {
        1.0
    } else if kvot < 0.03 {
        (0.03 - kvot) / 0.02
    } else {
        0.0
    }
}

#[inline]
pub fn vertikalt_avstand_m(x1: f64, z1: f64, x2: f64, z2: f64, x: f64, z: f64) -> Result<f64, String> {
    if x2 == x1 {
        return Err("VertDist kräver att linjens två punkter har olika x.".to_string());
    }
    Ok(z - z1 - (z2 - z1) * (x - x1) / (x2 - x1))
}

pub fn konvex(geo: &Terranggeometri, index: usize) -> Result<bool, String> {
    let n = geo.x_m.len();
    if !(index > 0 && index < n - 1) {
        return Err(format!("Convex är bara definierad för inre terrängpunkter, fick {index}."));
    }
    let dz = vertikalt_avstand_m(
        geo.x_m[index - 1],
        geo.z_m[index - 1],
        geo.x_m[index + 1],
        geo.z_m[index + 1],
        geo.x_m[index],
        geo.z_m[index],
    )?;
    Ok(heaviside(dz - KONVEX_MARGINAL_M) == 1.0)
}

#[derive(Debug, Clone, Copy)]
pub struct Skarmkant {
    pub index: usize,
    pub gangvagsskillnad_m: f64,
    pub hojd_over_baslinje_m: f64,
    pub d_bas_m: f64,
}

#[derive(Debug, Clone, Copy)]
pub struct Skarmform {
    pub index_w1: usize,
    pub index_kant: usize,
    pub index_w2: usize,
}

impl Skarmform {
    #[inline]
    pub fn innehaller(&self, index: usize) -> bool {
        self.index_w1 <= index && index <= self.index_w2
    }
}

pub fn gangvagsskillnad_m(geo: &Terranggeometri, index: usize) -> f64 {
    let (xi, zi) = (geo.x_m[index], geo.z_m[index]);
    let z_sikt =
        (geo.z_r_m - geo.z_s_m) * (xi - geo.x_s_m) / (geo.x_r_m - geo.x_s_m) + geo.z_s_m;
    let omvag = langd(geo.x_s_m, geo.z_s_m, xi, zi) + langd(geo.x_r_m, geo.z_r_m, xi, zi) - geo.r_sr_m;
    if zi - z_sikt >= 0.0 {
        omvag
    } else {
        -omvag
    }
}

fn gangvagsskillnad_mellan_m(
    x_a_m: f64,
    z_a_m: f64,
    x_b_m: f64,
    z_b_m: f64,
    x_m: f64,
    z_m: f64,
) -> Result<f64, String> {
    if x_b_m == x_a_m {
        return Err("Δℓ₀ kräver att siktlinjens ändpunkter har olika x.".to_string());
    }
    let z_sikt = (z_b_m - z_a_m) * (x_m - x_a_m) / (x_b_m - x_a_m) + z_a_m;
    let mut omvag = langd(x_a_m, z_a_m, x_m, z_m) + langd(x_b_m, z_b_m, x_m, z_m);
    omvag -= langd(x_a_m, z_a_m, x_b_m, z_b_m);
    Ok(if z_m - z_sikt >= 0.0 { omvag } else { -omvag })
}

pub fn primar_skarmkant(
    geo: &Terranggeometri,
    konvex_flags: &[bool],
) -> Result<Option<Skarmkant>, String> {
    let mut basta: Option<Skarmkant> = None;
    for i in 1..(geo.x_m.len() - 1) {
        if geo.h_bas_m[i] <= 0.0 || !konvex_flags[i] {
            continue;
        }
        let dl = gangvagsskillnad_m(geo, i);
        if basta.is_none_or(|b| dl > b.gangvagsskillnad_m) {
            basta = Some(Skarmkant {
                index: i,
                gangvagsskillnad_m: dl,
                hojd_over_baslinje_m: geo.h_bas_m[i],
                d_bas_m: geo.d_bas_m[i],
            });
        }
    }
    Ok(basta)
}

pub fn skarmform(
    geo: &Terranggeometri,
    index_kant: usize,
    konvex_flags: &[bool],
) -> Result<Skarmform, String> {
    let n = geo.x_m.len();
    if !(index_kant > 0 && index_kant < n - 1) {
        return Err("En skärmkant ska vara en inre terrängpunkt.".to_string());
    }
    let mut w1 = index_kant - 1;
    while w1 > 0 && konvex_flags[w1] {
        w1 -= 1;
    }
    let mut w2 = index_kant + 1;
    while w2 < n - 1 && konvex_flags[w2] {
        w2 += 1;
    }
    Ok(Skarmform {
        index_w1: w1,
        index_kant,
        index_w2: w2,
    })
}

fn ersattningspunkt_t1(geo: &Terranggeometri, primar: &Skarmkant) -> (f64, f64) {
    let x_t1 = geo.x_m[primar.index];
    if primar.gangvagsskillnad_m >= 0.0 {
        (x_t1, geo.z_m[primar.index])
    } else {
        let z_sikt = (geo.z_r_m - geo.z_s_m) * (x_t1 - geo.x_s_m) / (geo.x_r_m - geo.x_s_m)
            + geo.z_s_m;
        (x_t1, z_sikt)
    }
}

fn gangvagsskillnad_sekundar_m(
    geo: &Terranggeometri,
    primar: &Skarmkant,
    index: usize,
) -> Result<f64, String> {
    if index == primar.index {
        return Err("Sekundär gångvägsskillnad är inte definierad för T₁ själv.".to_string());
    }
    let (x_e, z_e) = ersattningspunkt_t1(geo, primar);
    let (x, z) = (geo.x_m[index], geo.z_m[index]);
    if index < primar.index {
        gangvagsskillnad_mellan_m(geo.x_s_m, geo.z_s_m, x_e, z_e, x, z)
    } else {
        gangvagsskillnad_mellan_m(x_e, z_e, geo.x_r_m, geo.z_r_m, x, z)
    }
}

fn basta_kant_iter(
    geo: &Terranggeometri,
    primar: &Skarmkant,
    kandidater: impl Iterator<Item = usize>,
) -> Result<Option<Skarmkant>, String> {
    let mut basta: Option<Skarmkant> = None;
    for i in kandidater {
        if geo.h_bas_m[i] <= 0.0 {
            continue;
        }
        let dl = gangvagsskillnad_sekundar_m(geo, primar, i)?;
        if basta.is_none_or(|b| dl > b.gangvagsskillnad_m) {
            basta = Some(Skarmkant {
                index: i,
                gangvagsskillnad_m: dl,
                hojd_over_baslinje_m: geo.h_bas_m[i],
                d_bas_m: geo.d_bas_m[i],
            });
        }
    }
    Ok(basta)
}

#[derive(Debug, Clone, Copy)]
pub struct Skarmkanter {
    pub primar: Option<Skarmkant>,
    pub primar_form: Option<Skarmform>,
    pub sekundar: Option<Skarmkant>,
    pub sekundar_form: Option<Skarmform>,
    pub sekundar_kant: Option<Skarmkant>,
}

pub fn valj_skarmkanter(geo: &Terranggeometri) -> Result<Skarmkanter, String> {
    let n = geo.x_m.len();
    let mut stack_konvex = [false; 64];
    let mut heap_konvex = Vec::new();
    let konvex_flags: &mut [bool] = if n <= 64 {
        &mut stack_konvex[..n]
    } else {
        heap_konvex.resize(n, false);
        &mut heap_konvex
    };
    for i in 1..n.saturating_sub(1) {
        konvex_flags[i] = konvex(geo, i)?;
    }

    let Some(primar) = primar_skarmkant(geo, konvex_flags)? else {
        return Ok(Skarmkanter {
            primar: None,
            primar_form: None,
            sekundar: None,
            sekundar_form: None,
            sekundar_kant: None,
        });
    };
    let form = skarmform(geo, primar.index, konvex_flags)?;
    let sekundar = basta_kant_iter(geo, &primar, (1..n - 1).filter(|&i| !form.innehaller(i)))?;
    let sekundar_form = match sekundar {
        None => None,
        Some(s) => Some(skarmform(geo, s.index, konvex_flags)?),
    };
    let sekundar_kant = basta_kant_iter(
        geo,
        &primar,
        ((form.index_w1 + 1)..form.index_w2).filter(|&i| i != primar.index),
    )?;
    Ok(Skarmkanter {
        primar: Some(primar),
        primar_form: Some(form),
        sekundar,
        sekundar_form,
        sekundar_kant,
    })
}

fn overgang_gangvag(dl_prim_m: f64, vaglangd_m: f64) -> f64 {
    let kvot = dl_prim_m / vaglangd_m;
    if kvot >= 0.0 {
        1.0
    } else if kvot > -0.133 {
        1.0 - (7.5 * kvot.abs()).sqrt()
    } else {
        0.0
    }
}

fn overgang_hojd(hojd_m: f64, vaglangd_m: f64) -> f64 {
    let kvot = hojd_m / vaglangd_m;
    if kvot >= 0.3 {
        1.0
    } else if kvot > 0.1 {
        (kvot - 0.1) / 0.2
    } else {
        0.0
    }
}

#[inline]
fn overgang_fresnelzon(hojd_m: f64, d1_m: f64, d2_m: f64, vaglangd_m: f64) -> Result<f64, String> {
    let h_fz = calc_fzd_pi_half(d1_m, d2_m, 0.5 * vaglangd_m);
    if !(h_fz > 0.0) {
        return Err("Fresnelzonens halva bredd blev inte positiv (ekv. 304).".to_string());
    }
    let kvot = hojd_m / h_fz;
    if kvot >= 0.082 {
        Ok(1.0)
    } else if kvot > 0.026 {
        Ok((kvot - 0.026) / 0.056)
    } else {
        Ok(0.0)
    }
}

#[inline]
fn overgang_kantavstand(d12_m: f64, vaglangd_m: f64) -> f64 {
    if d12_m >= vaglangd_m {
        1.0
    } else if d12_m > 0.3 * vaglangd_m {
        (d12_m / vaglangd_m - 0.3) / 0.7
    } else {
        0.0
    }
}

#[inline]
fn tre_kriterier(kant: &Skarmkant, d_bas_tot_m: f64, vaglangd_m: f64) -> Result<f64, String> {
    let d1 = kant.d_bas_m;
    let d2 = d_bas_tot_m - d1;
    let wg = overgang_gangvag(kant.gangvagsskillnad_m, vaglangd_m);
    let wh = overgang_hojd(kant.hojd_over_baslinje_m, vaglangd_m);
    if d1 >= 0.0 && d2 >= 0.0 && d_bas_tot_m > 0.0 && vaglangd_m > 0.0 && (wg == 0.0 || wh == 0.0) {
        return Ok(0.0);
    }
    Ok(wg * wh * overgang_fresnelzon(kant.hojd_over_baslinje_m, d1, d2, vaglangd_m)?)
}

fn sekundarkantgeometri(
    geo: &Terranggeometri,
    primar: &Skarmkant,
    primar_form: &Skarmform,
    kant12: &Skarmkant,
) -> Result<(f64, f64, f64), String> {
    let x_t1 = geo.x_m[primar.index];
    let z_t1 = geo.z_m[primar.index];
    let x_12 = geo.x_m[kant12.index];
    let z_12 = geo.z_m[kant12.index];
    let kallsida = kant12.index < primar.index;
    let w = if kallsida {
        primar_form.index_w1
    } else {
        primar_form.index_w2
    };
    let (x_w, z_w) = (geo.x_m[w], geo.z_m[w]);
    let (x_e, z_e) = if kallsida {
        (geo.x_s_m, geo.z_s_m)
    } else {
        (geo.x_r_m, geo.z_r_m)
    };
    let skala = langd(x_12, z_12, x_e, z_e) / langd(x_12, z_12, x_w, z_w);
    let x0 = x_12 + skala * (x_w - x_12);
    let z0 = z_12 + skala * (z_w - z_12);
    let (x_fot, z_fot, hojd) = if kallsida {
        normlinje(x0, z0, x_t1, z_t1, x_12, z_12)?
    } else {
        normlinje(x_t1, z_t1, x0, z0, x_12, z_12)?
    };
    Ok((
        hojd,
        langd(x0, z0, x_fot, z_fot),
        langd(x_t1, z_t1, x_fot, z_fot),
    ))
}

#[derive(Debug, Clone)]
pub struct Terrangtolkning {
    pub primar_form: Option<Skarmform>,
    pub r_scr1: [f64; ANTAL_BAND],
    pub sekundar_form: Option<Skarmform>,
    pub r_scr2: [f64; ANTAL_BAND],
    pub sekundar_kant: Option<Skarmkant>,
    pub r_scr12: [f64; ANTAL_BAND],
}

pub fn tolka_terrang_homogen(
    geo: &Terranggeometri,
    kanter: &Skarmkanter,
    frekvenser_hz: &[f64; ANTAL_BAND],
    c_m_s: f64,
) -> Result<Terrangtolkning, String> {
    let noll = [0.0; ANTAL_BAND];
    let (Some(primar), Some(form)) = (kanter.primar, kanter.primar_form) else {
        return Ok(Terrangtolkning {
            primar_form: None,
            r_scr1: noll,
            sekundar_form: None,
            r_scr2: noll,
            sekundar_kant: None,
            r_scr12: noll,
        });
    };
    if c_m_s <= 0.0 {
        return Err("Ljudhastighet ska vara större än 0.".to_string());
    }
    let mut r1 = [0.0; ANTAL_BAND];
    for b in 0..ANTAL_BAND {
        let lam = c_m_s / frekvenser_hz[b];
        r1[b] = tre_kriterier(&primar, geo.d_bas_tot_m, lam)?;
    }
    if !r1.iter().any(|&v| v > 0.0) {
        return Ok(Terrangtolkning {
            primar_form: None,
            r_scr1: r1,
            sekundar_form: None,
            r_scr2: noll,
            sekundar_kant: None,
            r_scr12: noll,
        });
    }

    let mut r2 = noll;
    if let Some(sekundar) = kanter.sekundar {
        let d12 = langd(
            geo.x_m[primar.index],
            geo.z_m[primar.index],
            geo.x_m[sekundar.index],
            geo.z_m[sekundar.index],
        );
        for b in 0..ANTAL_BAND {
            let lam = c_m_s / frekvenser_hz[b];
            r2[b] = tre_kriterier(&sekundar, geo.d_bas_tot_m, lam)? * overgang_kantavstand(d12, lam);
        }
    }
    let tva_skarmar = r2.iter().any(|&v| v > 0.0);
    let enbart_tva_skarmar = r2.iter().all(|&v| v == 1.0);

    let mut r12 = noll;
    if let Some(kant12) = kanter.sekundar_kant {
        if !enbart_tva_skarmar {
            let d12 = langd(
                geo.x_m[primar.index],
                geo.z_m[primar.index],
                geo.x_m[kant12.index],
                geo.z_m[kant12.index],
            );
            let (hojd_12, d1_12, d2_12) = sekundarkantgeometri(geo, &primar, &form, &kant12)?;
            let safe_fz12 = d1_12 >= 0.0 && d2_12 >= 0.0 && (d1_12 + d2_12) > 0.0;
            for b in 0..ANTAL_BAND {
                let lam = c_m_s / frekvenser_hz[b];
                let prod = tre_kriterier(&kant12, geo.d_bas_tot_m, lam)?
                    * overgang_kantavstand(d12, lam)
                    * overgang_hojd(hojd_12, lam);
                if safe_fz12 && prod == 0.0 {
                    r12[b] = 0.0;
                } else {
                    r12[b] = prod * overgang_fresnelzon(hojd_12, d1_12, d2_12, lam)?;
                }
            }
        }
    }
    let tva_kanter = r12.iter().any(|&v| v > 0.0);

    Ok(Terrangtolkning {
        primar_form: Some(form),
        r_scr1: r1,
        sekundar_form: if tva_skarmar { kanter.sekundar_form } else { None },
        r_scr2: r2,
        sekundar_kant: if tva_kanter { kanter.sekundar_kant } else { None },
        r_scr12: r12,
    })
}
