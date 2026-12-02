// Copyright (C) Floden-projektet. Licens: GPL-3.0-or-later.
//! Nord2000 kildiffraktion (`pwedge`, `Dwedge`, `p2wedge`, `p2edge`).

use crate::komplex::C64;
use crate::nord2000_prim::{heaviside, sfarisk_reflektion, sfarisk_reflektion_snabb};
use std::f64::consts::PI;

const EPSILON_RAD: f64 = 1.0e-8;
const VINKELTOLERANS_RAD: f64 = 1.0e-12;
pub const FAKTOR_TVA_KILAR: f64 = 1.0;
pub const FAKTOR_TJOCK_SKARM: f64 = 0.5;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Viktigast {
    Forsta,
    Andra,
}

#[derive(Debug, Clone, Copy)]
pub struct Kil {
    pub beta_rad: f64,
    pub theta_s_rad: f64,
    pub theta_r_rad: f64,
    pub gangtid_s: f64,
    pub gangtid_kalla_s: f64,
    pub gangtid_mottagare_s: f64,
    pub vag_m: f64,
    pub vag_kalla_m: f64,
    pub vag_mottagare_m: f64,
}

impl Kil {
    pub fn rata_stralar(
        beta_rad: f64,
        theta_s_rad: f64,
        theta_r_rad: f64,
        vag_kalla_m: f64,
        vag_mottagare_m: f64,
        c_m_s: f64,
    ) -> Result<Self, String> {
        let vag_m = vag_kalla_m + vag_mottagare_m;
        if !(beta_rad.is_finite()
            && theta_s_rad.is_finite()
            && theta_r_rad.is_finite()
            && vag_kalla_m > 0.0
            && vag_mottagare_m > 0.0
            && c_m_s > 0.0)
        {
            return Err("Ogiltig kilgeometri (icke-ändliga eller <= 0 sträckor).".to_string());
        }
        Ok(Self {
            beta_rad,
            theta_s_rad,
            theta_r_rad,
            gangtid_s: vag_m / c_m_s,
            gangtid_kalla_s: vag_kalla_m / c_m_s,
            gangtid_mottagare_s: vag_mottagare_m / c_m_s,
            vag_m,
            vag_kalla_m,
            vag_mottagare_m,
        })
    }
}

#[derive(Debug, Clone, Copy)]
pub struct TvaKanter {
    pub beta_1_rad: f64,
    pub theta_1s_rad: f64,
    pub theta_1r_rad: f64,
    pub beta_2_rad: f64,
    pub theta_2s_rad: f64,
    pub theta_2r_rad: f64,
    pub gangtid_kalla_s: f64,
    pub gangtid_mitten_s: f64,
    pub gangtid_mottagare_s: f64,
    pub vag_kalla_m: f64,
    pub vag_mitten_m: f64,
    pub vag_mottagare_m: f64,
}

impl TvaKanter {
    pub fn rata_stralar(
        beta_1_rad: f64,
        theta_1s_rad: f64,
        theta_1r_rad: f64,
        beta_2_rad: f64,
        theta_2s_rad: f64,
        theta_2r_rad: f64,
        vag_kalla_m: f64,
        vag_mitten_m: f64,
        vag_mottagare_m: f64,
        c_m_s: f64,
    ) -> Result<Self, String> {
        if !(beta_1_rad.is_finite()
            && theta_1s_rad.is_finite()
            && theta_1r_rad.is_finite()
            && beta_2_rad.is_finite()
            && theta_2s_rad.is_finite()
            && theta_2r_rad.is_finite()
            && vag_kalla_m > 0.0
            && vag_mitten_m > 0.0
            && vag_mottagare_m > 0.0
            && c_m_s > 0.0)
        {
            return Err("Ogiltiga värden i TvaKanter.".to_string());
        }
        Ok(Self {
            beta_1_rad,
            theta_1s_rad,
            theta_1r_rad,
            beta_2_rad,
            theta_2s_rad,
            theta_2r_rad,
            gangtid_kalla_s: vag_kalla_m / c_m_s,
            gangtid_mitten_s: vag_mitten_m / c_m_s,
            gangtid_mottagare_s: vag_mottagare_m / c_m_s,
            vag_kalla_m,
            vag_mitten_m,
            vag_mottagare_m,
        })
    }

    #[inline]
    pub fn gangtid_s(&self) -> f64 {
        self.gangtid_kalla_s + self.gangtid_mitten_s + self.gangtid_mottagare_s
    }

    #[inline]
    pub fn vag_m(&self) -> f64 {
        self.vag_kalla_m + self.vag_mitten_m + self.vag_mottagare_m
    }
}

#[inline]
fn tecken(x: f64) -> f64 {
    if x > 0.0 {
        1.0
    } else if x < 0.0 {
        -1.0
    } else {
        0.0
    }
}

#[inline]
fn fresnel_fg(x: f64) -> (f64, f64) {
    if x >= 5.0 {
        let inv_pi_x = 1.0 / (PI * x);
        return (inv_pi_x, inv_pi_x / (PI * x * x));
    }
    let x2 = x * x;
    let x4 = x2 * x2;
    let x8 = x4 * x4;
    // Even-odd Estrin evaluation of degree-12 approximations (identical coefficients to Horner)
    let fe0 = 0.49997531354311 + (-0.80731059547652) * x2;
    let fe1 = (-0.89550049255859) + (-0.15130803310630) * x2;
    let fe2 = (-0.00447236493671) + 0.00002262763737 * x2;
    let f_even = (fe0 + fe1 * x4) + (fe2 + 0.00000019048125 * x4) * x8;

    let fo0 = 0.00185249867385 + 1.15348730691625 * x2;
    let fo1 = 0.44933436012454 + 0.03357197760359 * x2;
    let fo2 = 0.00023357512010 + (-0.00000418231569) * x2;
    let f_odd = (fo0 + fo1 * x4) + fo2 * x8;
    let f = f_even + x * f_odd;

    let ge0 = 0.50002414586702 + 0.80070190014386 * x2;
    let ge1 = (-0.50298686904881) + (-0.33675804584105) * x2;
    let ge2 = (-0.03513592318103) + (-0.00073624261723) * x2;
    let g_even = (ge0 + ge1 * x4) + (ge2 + (-0.00000151974284) * x4) * x8;

    let go0 = (-1.00151717179967) + (-0.06004025873978) * x2;
    let go1 = 0.55984929401694 + 0.13198388204736 * x2;
    let go2 = 0.00631958394266 + 0.00005018358067 * x2;
    let g_odd = (go0 + go1 * x4) + go2 * x8;
    let g = g_even + x * g_odd;
    (f, g)
}

pub fn modifierade_vinklar(
    theta_s_rad: f64,
    theta_r_rad: f64,
    beta_rad: f64,
) -> Result<(f64, f64, f64), String> {
    let tva_pi = 2.0 * PI;
    let mut theta_s = theta_s_rad;
    let mut theta_r = theta_r_rad;
    let mut beta = beta_rad;
    if beta > tva_pi + VINKELTOLERANS_RAD {
        return Err(format!("Kilvinkeln β = {beta} rad är större än 2π."));
    }
    beta = beta.min(tva_pi);
    if beta < PI - VINKELTOLERANS_RAD {
        return Err(format!("Kilvinkeln β = {beta} rad är mindre än π."));
    }
    beta = beta.max(PI);
    if theta_r < 0.0 {
        if theta_r > beta - tva_pi {
            theta_s -= theta_r;
            beta -= theta_r;
        } else {
            theta_s = tva_pi - (beta - theta_s);
            beta = tva_pi;
        }
        theta_r = 0.0;
    }
    if theta_s >= tva_pi {
        theta_s = tva_pi;
        beta = tva_pi;
    } else if theta_s > beta {
        beta = theta_s;
    }
    if theta_r > theta_s {
        return Err(format!("θ_R = {theta_r} rad är större än θ_S = {theta_s} rad."));
    }
    Ok((theta_s, theta_r, beta))
}

#[inline]
fn justera_eps(v: f64) -> f64 {
    if (v - PI).abs() < EPSILON_RAD {
        v - EPSILON_RAD
    } else {
        v
    }
}

#[inline]
fn theta_n(theta_s: f64, theta_r: f64, beta: f64) -> (f64, f64, f64, f64) {
    (
        justera_eps(theta_s - theta_r),
        justera_eps(theta_s + theta_r),
        justera_eps(2.0 * beta - (theta_s + theta_r)),
        justera_eps(2.0 * beta - (theta_s - theta_r)),
    )
}

#[inline]
fn vinkelfunktion_a(theta_n_rad: f64, beta_rad: f64) -> f64 {
    let nu = PI / beta_rad;
    nu / 2.0 * (-beta_rad - PI + theta_n_rad) + PI * heaviside(PI - theta_n_rad)
}

#[inline]
fn a_ganger_e(a: f64, nu: f64, omega: f64, kil: &Kil) -> C64 {
    let pi_div_2 = 0.5 * PI;
    let tau_s = kil.gangtid_kalla_s;
    let tau_r = kil.gangtid_mottagare_s;
    let tau = kil.gangtid_s;
    let (sin_a, cos_a) = a.sin_cos();
    let tidsfaktor = 2.0 * tau_s * tau_r / (tau * tau) + 0.5;
    let rot_nu = (nu * nu + tidsfaktor * cos_a * cos_a).sqrt();
    let b = (4.0 * omega * tau_s * tau_r / (PI * tau)).sqrt() * cos_a / rot_nu;
    let (f, g) = fresnel_fg(b.abs());
    let skala = pi_div_2 * (sin_a * nu / rot_nu) * tecken(b);
    C64::new(skala * (f + g), skala * (f - g))
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RefTyp {
    Ingen,
    Theta2R,
    Theta3S,
}

#[cfg(target_arch = "aarch64")]
#[inline]
unsafe fn fresnel_fg_x2(x: [f64; 2]) -> ([f64; 2], [f64; 2]) {
    use std::arch::aarch64::*;
    let vx = vld1q_f64(x.as_ptr());
    let x2 = vmulq_f64(vx, vx);
    let x4 = vmulq_f64(x2, x2);
    let x8 = vmulq_f64(x4, x4);

    let fe0 = vfmaq_f64(vdupq_n_f64(0.49997531354311), vdupq_n_f64(-0.80731059547652), x2);
    let fe1 = vfmaq_f64(vdupq_n_f64(-0.89550049255859), vdupq_n_f64(-0.15130803310630), x2);
    let fe2 = vfmaq_f64(vdupq_n_f64(-0.00447236493671), vdupq_n_f64(0.00002262763737), x2);
    let fe23 = vfmaq_f64(fe2, vdupq_n_f64(0.00000019048125), x4);
    let f_even = vfmaq_f64(vfmaq_f64(fe0, fe1, x4), fe23, x8);

    let fo0 = vfmaq_f64(vdupq_n_f64(0.00185249867385), vdupq_n_f64(1.15348730691625), x2);
    let fo1 = vfmaq_f64(vdupq_n_f64(0.44933436012454), vdupq_n_f64(0.03357197760359), x2);
    let fo2 = vfmaq_f64(vdupq_n_f64(0.00023357512010), vdupq_n_f64(-0.00000418231569), x2);
    let f_odd = vfmaq_f64(vfmaq_f64(fo0, fo1, x4), fo2, x8);
    let vf = vfmaq_f64(f_even, vx, f_odd);

    let ge0 = vfmaq_f64(vdupq_n_f64(0.50002414586702), vdupq_n_f64(0.80070190014386), x2);
    let ge1 = vfmaq_f64(vdupq_n_f64(-0.50298686904881), vdupq_n_f64(-0.33675804584105), x2);
    let ge2 = vfmaq_f64(vdupq_n_f64(-0.03513592318103), vdupq_n_f64(-0.00073624261723), x2);
    let ge23 = vfmaq_f64(ge2, vdupq_n_f64(-0.00000151974284), x4);
    let g_even = vfmaq_f64(vfmaq_f64(ge0, ge1, x4), ge23, x8);

    let go0 = vfmaq_f64(vdupq_n_f64(-1.00151717179967), vdupq_n_f64(-0.06004025873978), x2);
    let go1 = vfmaq_f64(vdupq_n_f64(0.55984929401694), vdupq_n_f64(0.13198388204736), x2);
    let go2 = vfmaq_f64(vdupq_n_f64(0.00631958394266), vdupq_n_f64(0.00005018358067), x2);
    let g_odd = vfmaq_f64(vfmaq_f64(go0, go1, x4), go2, x8);
    let vg = vfmaq_f64(g_even, vx, g_odd);

    let mut f_out = [0.0_f64; 2];
    let mut g_out = [0.0_f64; 2];
    vst1q_f64(f_out.as_mut_ptr(), vf);
    vst1q_f64(g_out.as_mut_ptr(), vg);
    (f_out, g_out)
}

#[cfg_attr(target_arch = "aarch64", allow(dead_code))]
#[inline(always)]
fn fresnel_fg_lanes_poly<const N: usize>(x: [f64; N]) -> ([f64; N], [f64; N]) {
    let mut f_out = [0.0_f64; N];
    let mut g_out = [0.0_f64; N];
    for i in 0..N {
        let xi = x[i];
        let x2 = xi * xi;
        let x4 = x2 * x2;
        let x8 = x4 * x4;
        let fe0 = 0.49997531354311 + (-0.80731059547652) * x2;
        let fe1 = (-0.89550049255859) + (-0.15130803310630) * x2;
        let fe2 = (-0.00447236493671) + 0.00002262763737 * x2;
        let f_even = (fe0 + fe1 * x4) + (fe2 + 0.00000019048125 * x4) * x8;

        let fo0 = 0.00185249867385 + 1.15348730691625 * x2;
        let fo1 = 0.44933436012454 + 0.03357197760359 * x2;
        let fo2 = 0.00023357512010 + (-0.00000418231569) * x2;
        let f_odd = (fo0 + fo1 * x4) + fo2 * x8;
        f_out[i] = f_even + xi * f_odd;

        let ge0 = 0.50002414586702 + 0.80070190014386 * x2;
        let ge1 = (-0.50298686904881) + (-0.33675804584105) * x2;
        let ge2 = (-0.03513592318103) + (-0.00073624261723) * x2;
        let g_even = (ge0 + ge1 * x4) + (ge2 + (-0.00000151974284) * x4) * x8;

        let go0 = (-1.00151717179967) + (-0.06004025873978) * x2;
        let go1 = 0.55984929401694 + 0.13198388204736 * x2;
        let go2 = 0.00631958394266 + 0.00005018358067 * x2;
        let g_odd = (go0 + go1 * x4) + go2 * x8;
        g_out[i] = g_even + xi * g_odd;
    }
    (f_out, g_out)
}

#[cfg_attr(target_arch = "aarch64", allow(dead_code))]
#[inline(always)]
fn d_diff_real_q_lanes_safe_x2(xs: [f64; 4], ws: [f64; 4]) -> C64 {
    const INV_PI: f64 = 1.0 / PI;
    let (mut re, mut im) = (0.0, 0.0);
    let (mut px, mut pw, mut n_poly) = ([0.0_f64; 4], [0.0_f64; 4], 0_usize);
    for i in 0..4 {
        let wi = ws[i];
        if wi != 0.0 {
            let xi = xs[i];
            if xi >= 5.0 {
                let inv_pi_x = INV_PI / xi;
                let g = inv_pi_x * INV_PI / (xi * xi);
                re += wi * (inv_pi_x + g);
                im += wi * (inv_pi_x - g);
            } else {
                px[n_poly] = xi;
                pw[n_poly] = wi;
                n_poly += 1;
            }
        }
    }
    if n_poly == 1 {
        let (f, g) = fresnel_fg(px[0]);
        re += pw[0] * (f + g);
        im += pw[0] * (f - g);
    } else if n_poly >= 2 {
        let (f01, g01) = fresnel_fg_lanes_poly::<2>([px[0], px[1]]);
        re += pw[0] * (f01[0] + g01[0]) + pw[1] * (f01[1] + g01[1]);
        im += pw[0] * (f01[0] - g01[0]) + pw[1] * (f01[1] - g01[1]);
        if n_poly == 3 {
            let (f, g) = fresnel_fg(px[2]);
            re += pw[2] * (f + g);
            im += pw[2] * (f - g);
        } else if n_poly == 4 {
            let (f23, g23) = fresnel_fg_lanes_poly::<2>([px[2], px[3]]);
            re += pw[2] * (f23[0] + g23[0]) + pw[3] * (f23[1] + g23[1]);
            im += pw[2] * (f23[0] - g23[0]) + pw[3] * (f23[1] - g23[1]);
        }
    }
    C64::new(re, im)
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2,fma")]
unsafe fn d_diff_real_q_lanes_avx2(xs: [f64; 4], ws: [f64; 4]) -> C64 {
    const INV_PI: f64 = 1.0 / PI;
    let (mut re, mut im) = (0.0, 0.0);
    let (mut px, mut pw, mut n_poly) = ([0.0_f64; 4], [0.0_f64; 4], 0_usize);
    for i in 0..4 {
        let wi = ws[i];
        if wi != 0.0 {
            let xi = xs[i];
            if xi >= 5.0 {
                let inv_pi_x = INV_PI / xi;
                let g = inv_pi_x * INV_PI / (xi * xi);
                re += wi * (inv_pi_x + g);
                im += wi * (inv_pi_x - g);
            } else {
                px[n_poly] = xi;
                pw[n_poly] = wi;
                n_poly += 1;
            }
        }
    }
    if n_poly == 4 {
        let (f, g) = fresnel_fg_lanes_poly::<4>(px);
        for i in 0..4 {
            re += pw[i] * (f[i] + g[i]);
            im += pw[i] * (f[i] - g[i]);
        }
    } else if n_poly == 3 {
        let (f, g) = fresnel_fg_lanes_poly::<4>([px[0], px[1], px[2], 0.0]);
        for i in 0..3 {
            re += pw[i] * (f[i] + g[i]);
            im += pw[i] * (f[i] - g[i]);
        }
    } else if n_poly == 2 {
        let (f, g) = fresnel_fg_lanes_poly::<2>([px[0], px[1]]);
        re += pw[0] * (f[0] + g[0]) + pw[1] * (f[1] + g[1]);
        im += pw[0] * (f[0] - g[0]) + pw[1] * (f[1] - g[1]);
    } else if n_poly == 1 {
        let (f, g) = fresnel_fg(px[0]);
        re += pw[0] * (f + g);
        im += pw[0] * (f - g);
    }
    C64::new(re, im)
}

fn d_diff_real_q_lanes(
    abs_b_skala: &[f64; 4],
    d_skala: &[f64; 4],
    sqrt_f: f64,
    q_s: f64,
    q_r: f64,
) -> C64 {
    let w0 = d_skala[0];
    let w1 = q_r * d_skala[1];
    let w2 = q_s * d_skala[2];
    let w3 = (q_s * q_r) * d_skala[3];
    let xs = [
        abs_b_skala[0] * sqrt_f,
        abs_b_skala[1] * sqrt_f,
        abs_b_skala[2] * sqrt_f,
        abs_b_skala[3] * sqrt_f,
    ];
    const INV_PI: f64 = 1.0 / PI;
    if xs[0] >= 5.0 && xs[1] >= 5.0 && xs[2] >= 5.0 && xs[3] >= 5.0 {
        let i0 = 1.0 / xs[0];
        let i1 = 1.0 / xs[1];
        let i2 = 1.0 / xs[2];
        let i3 = 1.0 / xs[3];
        let f0 = INV_PI * i0;
        let f1 = INV_PI * i1;
        let f2 = INV_PI * i2;
        let f3 = INV_PI * i3;
        let g0 = f0 * INV_PI * (i0 * i0);
        let g1 = f1 * INV_PI * (i1 * i1);
        let g2 = f2 * INV_PI * (i2 * i2);
        let g3 = f3 * INV_PI * (i3 * i3);
        let re = w0 * (f0 + g0) + w1 * (f1 + g1) + w2 * (f2 + g2) + w3 * (f3 + g3);
        let im = w0 * (f0 - g0) + w1 * (f1 - g1) + w2 * (f2 - g2) + w3 * (f3 - g3);
        return C64::new(re, im);
    }
    #[cfg(target_arch = "aarch64")]
    {
        let ws = [w0, w1, w2, w3];
        let mut re = 0.0;
        let mut im = 0.0;
        let mut px = [0.0_f64; 4];
        let mut pw = [0.0_f64; 4];
        let mut n_poly = 0_usize;
        for i in 0..4 {
            let wi = ws[i];
            if wi != 0.0 {
                let xi = xs[i];
                if xi >= 5.0 {
                    let inv_pi_x = INV_PI / xi;
                    let g = inv_pi_x * INV_PI / (xi * xi);
                    re += wi * (inv_pi_x + g);
                    im += wi * (inv_pi_x - g);
                } else {
                    px[n_poly] = xi;
                    pw[n_poly] = wi;
                    n_poly += 1;
                }
            }
        }
        if n_poly == 1 {
            let (f, g) = fresnel_fg(px[0]);
            re += pw[0] * (f + g);
            im += pw[0] * (f - g);
        } else if n_poly >= 2 {
            // SAFETY: aarch64 NEON is always available on Apple Silicon / aarch64 targets
            unsafe {
                let (f01, g01) = fresnel_fg_x2([px[0], px[1]]);
                re += pw[0] * (f01[0] + g01[0]) + pw[1] * (f01[1] + g01[1]);
                im += pw[0] * (f01[0] - g01[0]) + pw[1] * (f01[1] - g01[1]);
                if n_poly == 3 {
                    let (f, g) = fresnel_fg(px[2]);
                    re += pw[2] * (f + g);
                    im += pw[2] * (f - g);
                } else if n_poly == 4 {
                    let (f23, g23) = fresnel_fg_x2([px[2], px[3]]);
                    re += pw[2] * (f23[0] + g23[0]) + pw[3] * (f23[1] + g23[1]);
                    im += pw[2] * (f23[0] - g23[0]) + pw[3] * (f23[1] - g23[1]);
                }
            }
        }
        return C64::new(re, im);
    }
    #[cfg(target_arch = "x86_64")]
    {
        if std::arch::is_x86_feature_detected!("avx2") && std::arch::is_x86_feature_detected!("fma") {
            return unsafe { d_diff_real_q_lanes_avx2(xs, [w0, w1, w2, w3]) };
        }
        return d_diff_real_q_lanes_safe_x2(xs, [w0, w1, w2, w3]);
    }
    #[cfg(not(any(target_arch = "aarch64", target_arch = "x86_64")))]
    {
        d_diff_real_q_lanes_safe_x2(xs, [w0, w1, w2, w3])
    }
}

#[derive(Debug, Clone, Copy)]
pub struct KilPrepD {
    pub abs_b_skala: [f64; 4],
    pub d_skala: [f64; 4],
    pub har_direkt: bool,
    pub dir_amp_d: f64,
    pub dir_dtau: f64,
    pub ref_typ: RefTyp,
    pub ref_amp_d: f64,
    pub ref_dtau: f64,
}

impl KilPrepD {
    #[inline]
    pub fn ny(kil: &Kil) -> Result<Self, String> {
        let (theta_s, theta_r, beta) =
            modifierade_vinklar(kil.theta_s_rad, kil.theta_r_rad, kil.beta_rad)?;
        let (theta_1, theta_2, theta_3, theta_4) = theta_n(theta_s, theta_r, beta);
        let ojusterad_2 = theta_s + theta_r;
        let ojusterad_3 = 2.0 * beta - ojusterad_2;
        if (ojusterad_2 - PI).abs() < EPSILON_RAD && (ojusterad_3 - PI).abs() < EPSILON_RAD {
            return Err("Kilvinkeln är π och θ_S + θ_R = π: reflexgränserna sammanfaller.".to_string());
        }

        let nu = PI / beta;
        let tau_s = kil.gangtid_kalla_s;
        let tau_r = kil.gangtid_mottagare_s;
        let tau = kil.gangtid_s;
        let tidsfaktor = 2.0 * tau_s * tau_r / (tau * tau) + 0.5;
        let b_rot = (8.0 * tau_s * tau_r / tau).sqrt();

        let th_arr = [theta_1, theta_2, theta_3, theta_4];
        let mut abs_b_skala = [0.0; 4];
        let mut d_skala = [0.0; 4];
        for i in 0..4 {
            let a = vinkelfunktion_a(th_arr[i], beta);
            let (sin_a, cos_a) = a.sin_cos();
            let rot_nu = (nu * nu + tidsfaktor * cos_a * cos_a).sqrt();
            let bs = b_rot * cos_a / rot_nu;
            abs_b_skala[i] = bs.abs();
            d_skala[i] = -0.5 * (sin_a * nu / rot_nu) * tecken(bs);
        }

        let r_s = kil.vag_kalla_m;
        let r_r = kil.vag_mottagare_m;
        let inv_c = tau_s / r_s;
        let mut har_direkt = false;
        let mut dir_amp_d = 0.0;
        let mut dir_dtau = 0.0;
        if theta_1 < PI {
            let dir_r1 = cosinussats(r_s, r_r, theta_1);
            if dir_r1 <= 0.0 {
                return Err("Källa och mottagare sammanfaller (R₁ = 0 i ekv. 88).".to_string());
            }
            har_direkt = true;
            dir_amp_d = kil.vag_m / dir_r1;
            dir_dtau = dir_r1 * inv_c - tau;
        }

        let mut ref_typ = RefTyp::Ingen;
        let mut ref_amp_d = 0.0;
        let mut ref_dtau = 0.0;
        if theta_2 < PI {
            let ref_r = cosinussats(r_s, r_r, theta_2);
            if ref_r <= 0.0 {
                return Err("Källan sammanfaller med spegelmottagaren (R₂ = 0 i ekv. 89).".to_string());
            }
            ref_typ = RefTyp::Theta2R;
            ref_amp_d = kil.vag_m / ref_r;
            ref_dtau = ref_r * inv_c - tau;
        } else if theta_3 < PI {
            let ref_r = cosinussats(r_s, r_r, theta_3);
            if ref_r <= 0.0 {
                return Err("Spegelkällan sammanfaller med mottagaren (R₃ = 0 i ekv. 90).".to_string());
            }
            ref_typ = RefTyp::Theta3S;
            ref_amp_d = kil.vag_m / ref_r;
            ref_dtau = ref_r * inv_c - tau;
        }

        Ok(Self {
            abs_b_skala,
            d_skala,
            har_direkt,
            dir_amp_d,
            dir_dtau,
            ref_typ,
            ref_amp_d,
            ref_dtau,
        })
    }

    #[allow(dead_code)]
    #[inline]
    pub fn d_band_real_q(&self, sqrt_f: f64, omega: f64, q_s: f64, q_r: f64) -> C64 {
        let mut d = d_diff_real_q_lanes(&self.abs_b_skala, &self.d_skala, sqrt_f, q_s, q_r);
        if self.har_direkt {
            let (s, c) = (omega * self.dir_dtau).sin_cos();
            d = C64::new(d.re + self.dir_amp_d * c, d.im + self.dir_amp_d * s);
        }
        match self.ref_typ {
            RefTyp::Ingen => {}
            RefTyp::Theta2R => {
                let amp = self.ref_amp_d * q_r;
                let (s, c) = (omega * self.ref_dtau).sin_cos();
                d = C64::new(d.re + amp * c, d.im + amp * s);
            }
            RefTyp::Theta3S => {
                let amp = self.ref_amp_d * q_s;
                let (s, c) = (omega * self.ref_dtau).sin_cos();
                d = C64::new(d.re + amp * c, d.im + amp * s);
            }
        }
        d
    }
}

#[derive(Debug, Clone, Copy)]
pub struct KilPrep {
    pub gangtid_s: f64,
    pub vag_m: f64,
    pub abs_b_skala: [f64; 4],
    pub d_skala: [f64; 4],
    pub har_direkt: bool,
    pub dir_r1: f64,
    pub dir_tau1: f64,
    #[allow(dead_code)]
    pub dir_amp_d: f64,
    #[allow(dead_code)]
    pub dir_dtau: f64,
    pub ref_typ: RefTyp,
    pub ref_r: f64,
    pub ref_tau: f64,
    #[allow(dead_code)]
    pub ref_amp_d: f64,
    #[allow(dead_code)]
    pub ref_dtau: f64,
    pub summatid_s: f64,
    pub sin_psi_s: f64,
    pub sin_psi_r: f64,
    pub ref_sin_psi: f64,
}

impl KilPrep {
    pub fn ny(kil: &Kil) -> Result<Self, String> {
        let (theta_s, theta_r, beta) =
            modifierade_vinklar(kil.theta_s_rad, kil.theta_r_rad, kil.beta_rad)?;
        let (theta_1, theta_2, theta_3, theta_4) = theta_n(theta_s, theta_r, beta);
        let ojusterad_2 = theta_s + theta_r;
        let ojusterad_3 = 2.0 * beta - ojusterad_2;
        if (ojusterad_2 - PI).abs() < EPSILON_RAD && (ojusterad_3 - PI).abs() < EPSILON_RAD {
            return Err("Kilvinkeln är π och θ_S + θ_R = π: reflexgränserna sammanfaller.".to_string());
        }

        let nu = PI / beta;
        let tau_s = kil.gangtid_kalla_s;
        let tau_r = kil.gangtid_mottagare_s;
        let tau = kil.gangtid_s;
        let tidsfaktor = 2.0 * tau_s * tau_r / (tau * tau) + 0.5;
        let b_rot = (8.0 * tau_s * tau_r / tau).sqrt();

        let th_arr = [theta_1, theta_2, theta_3, theta_4];
        let mut abs_b_skala = [0.0; 4];
        let mut d_skala = [0.0; 4];
        for i in 0..4 {
            let a = vinkelfunktion_a(th_arr[i], beta);
            let (sin_a, cos_a) = a.sin_cos();
            let rot_nu = (nu * nu + tidsfaktor * cos_a * cos_a).sqrt();
            let bs = b_rot * cos_a / rot_nu;
            abs_b_skala[i] = bs.abs();
            d_skala[i] = -0.5 * (sin_a * nu / rot_nu) * tecken(bs);
        }

        let r_s = kil.vag_kalla_m;
        let r_r = kil.vag_mottagare_m;
        let inv_c = tau_s / r_s;
        let mut har_direkt = false;
        let mut dir_r1 = 1.0;
        let mut dir_tau1 = 0.0;
        let mut dir_amp_d = 0.0;
        let mut dir_dtau = 0.0;
        if theta_1 < PI {
            dir_r1 = cosinussats(r_s, r_r, theta_1);
            if dir_r1 <= 0.0 {
                return Err("Källa och mottagare sammanfaller (R₁ = 0 i ekv. 88).".to_string());
            }
            dir_tau1 = dir_r1 * inv_c;
            har_direkt = true;
            dir_amp_d = kil.vag_m / dir_r1;
            dir_dtau = dir_tau1 - tau;
        }

        let mut ref_typ = RefTyp::Ingen;
        let mut ref_r = 1.0;
        let mut ref_tau = 0.0;
        let mut ref_amp_d = 0.0;
        let mut ref_dtau = 0.0;
        let mut ref_sin_psi = 0.0;
        if theta_2 < PI {
            ref_r = cosinussats(r_s, r_r, theta_2);
            if ref_r <= 0.0 {
                return Err("Källan sammanfaller med spegelmottagaren (R₂ = 0 i ekv. 89).".to_string());
            }
            ref_tau = ref_r * inv_c;
            ref_typ = RefTyp::Theta2R;
            ref_amp_d = kil.vag_m / ref_r;
            ref_dtau = ref_tau - tau;
            let sinus = (r_s * theta_s.sin() + r_r * theta_r.sin()) / ref_r;
            ref_sin_psi = sinus.clamp(0.0, 1.0);
        } else if theta_3 < PI {
            ref_r = cosinussats(r_s, r_r, theta_3);
            if ref_r <= 0.0 {
                return Err("Spegelkällan sammanfaller med mottagaren (R₃ = 0 i ekv. 90).".to_string());
            }
            ref_tau = ref_r * inv_c;
            ref_typ = RefTyp::Theta3S;
            ref_amp_d = kil.vag_m / ref_r;
            ref_dtau = ref_tau - tau;
            let sinus = (r_s * (beta - theta_s).sin() + r_r * (beta - theta_r).sin()) / ref_r;
            ref_sin_psi = sinus.clamp(0.0, 1.0);
        }

        Ok(Self {
            gangtid_s: tau,
            vag_m: kil.vag_m,
            abs_b_skala,
            d_skala,
            har_direkt,
            dir_r1,
            dir_tau1,
            dir_amp_d,
            dir_dtau,
            ref_typ,
            ref_r,
            ref_tau,
            ref_amp_d,
            ref_dtau,
            summatid_s: tau_s + tau_r,
            sin_psi_s: (beta - theta_s).min(PI / 2.0).sin(),
            sin_psi_r: theta_r.min(PI / 2.0).sin(),
            ref_sin_psi,
        })
    }

    #[inline]
    fn d_diff_real_q(&self, sqrt_f: f64, q_s: f64, q_r: f64) -> C64 {
        d_diff_real_q_lanes(&self.abs_b_skala, &self.d_skala, sqrt_f, q_s, q_r)
    }

    #[allow(dead_code)]
    #[inline]
    pub fn d_band_real_q(&self, sqrt_f: f64, omega: f64, q_s: f64, q_r: f64) -> C64 {
        let mut d = self.d_diff_real_q(sqrt_f, q_s, q_r);
        if self.har_direkt {
            let (s, c) = (omega * self.dir_dtau).sin_cos();
            d = C64::new(d.re + self.dir_amp_d * c, d.im + self.dir_amp_d * s);
        }
        match self.ref_typ {
            RefTyp::Ingen => {}
            RefTyp::Theta2R => {
                let amp = self.ref_amp_d * q_r;
                let (s, c) = (omega * self.ref_dtau).sin_cos();
                d = C64::new(d.re + amp * c, d.im + amp * s);
            }
            RefTyp::Theta3S => {
                let amp = self.ref_amp_d * q_s;
                let (s, c) = (omega * self.ref_dtau).sin_cos();
                d = C64::new(d.re + amp * c, d.im + amp * s);
            }
        }
        d
    }

    #[inline]
    pub fn tryck_band_real_q(&self, sqrt_f: f64, omega: f64, q_s: f64, q_r: f64) -> C64 {
        let diff_d = self.d_diff_real_q(sqrt_f, q_s, q_r);
        let (st, ct) = (omega * self.gangtid_s).sin_cos();
        let inv_r = 1.0 / self.vag_m;
        let mut p = diff_d * C64::new(ct * inv_r, st * inv_r);
        if self.har_direkt {
            let (s, c) = (omega * self.dir_tau1).sin_cos();
            let inv_r1 = 1.0 / self.dir_r1;
            p = C64::new(p.re + c * inv_r1, p.im + s * inv_r1);
        }
        match self.ref_typ {
            RefTyp::Ingen => {}
            RefTyp::Theta2R => {
                let (s, c) = (omega * self.ref_tau).sin_cos();
                let amp = q_r / self.ref_r;
                p = C64::new(p.re + amp * c, p.im + amp * s);
            }
            RefTyp::Theta3S => {
                let (s, c) = (omega * self.ref_tau).sin_cos();
                let amp = q_s / self.ref_r;
                p = C64::new(p.re + amp * c, p.im + amp * s);
            }
        }
        p
    }

    /// Exakt motsvarighet till `kiltryck_impedans(f, kil, z_s, z_r)` med forberedd `KilPrep`.
    #[inline]
    pub fn tryck_band_complex_impedans(
        &self,
        sqrt_f: f64,
        omega: f64,
        adm_s: Option<C64>,
        adm_r: Option<C64>,
    ) -> C64 {
        let q_s = match adm_s {
            Some(adm) => sfarisk_reflektion_snabb(omega, self.summatid_s, self.sin_psi_s, adm),
            None => C64::ONE,
        };
        let q_r = match adm_r {
            Some(adm) => sfarisk_reflektion_snabb(omega, self.summatid_s, self.sin_psi_r, adm),
            None => C64::ONE,
        };
        let w = [
            C64::real(self.d_skala[0]),
            q_r * self.d_skala[1],
            q_s * self.d_skala[2],
            (q_s * q_r) * self.d_skala[3],
        ];
        let mut diff_d = C64::ZERO;
        for i in 0..4 {
            let wi = w[i];
            if wi.re != 0.0 || wi.im != 0.0 {
                let (f, g) = fresnel_fg(self.abs_b_skala[i] * sqrt_f);
                diff_d = diff_d + wi * C64::new(f + g, f - g);
            }
        }
        let (st, ct) = (omega * self.gangtid_s).sin_cos();
        let inv_r = 1.0 / self.vag_m;
        let mut p = diff_d * C64::new(ct * inv_r, st * inv_r);
        if self.har_direkt {
            let (s, c) = (omega * self.dir_tau1).sin_cos();
            let inv_r1 = 1.0 / self.dir_r1;
            p = C64::new(p.re + c * inv_r1, p.im + s * inv_r1);
        }
        match self.ref_typ {
            RefTyp::Ingen => {}
            RefTyp::Theta2R => {
                let q_ref = match adm_r {
                    Some(adm) => sfarisk_reflektion_snabb(omega, self.ref_tau, self.ref_sin_psi, adm),
                    None => C64::ONE,
                };
                let (s, c) = (omega * self.ref_tau).sin_cos();
                let exp_term = C64::new(c / self.ref_r, s / self.ref_r);
                p = p + q_ref * exp_term;
            }
            RefTyp::Theta3S => {
                let q_ref = match adm_s {
                    Some(adm) => sfarisk_reflektion_snabb(omega, self.ref_tau, self.ref_sin_psi, adm),
                    None => C64::ONE,
                };
                let (s, c) = (omega * self.ref_tau).sin_cos();
                let exp_term = C64::new(c / self.ref_r, s / self.ref_r);
                p = p + q_ref * exp_term;
            }
        }
        p
    }
}

#[inline]
fn cosinussats(a: f64, b: f64, vinkel_rad: f64) -> f64 {
    (a * a + b * b - 2.0 * a * b * vinkel_rad.cos())
        .max(0.0)
        .sqrt()
}

fn ytreflektion(frekvens_hz: f64, gangtid_s: f64, strykvinkel_rad: f64, impedans: C64) -> Result<C64, String> {
    if impedans.is_infinite() {
        return Ok(C64::ONE);
    }
    if impedans.is_nan() || (impedans.re == 0.0 && impedans.im == 0.0) {
        return Err("Kilytans impedans ska vara ett tal skilt från 0 (eller oändlig).".to_string());
    }
    Ok(sfarisk_reflektion(frekvens_hz, gangtid_s, strykvinkel_rad, impedans))
}

enum KilReflex<'a> {
    Impedans { z_s: C64, z_r: C64 },
    Koefficient { q_s: C64, q_r: C64, _marker: std::marker::PhantomData<&'a ()> },
}

fn kiltryck_kärna(
    frekvens_hz: f64,
    kil: &Kil,
    q_s: C64,
    q_r: C64,
    reflex: KilReflex<'_>,
) -> Result<C64, String> {
    if !(frekvens_hz > 0.0 && frekvens_hz.is_finite()) {
        return Err("Frekvensen ska vara ändlig och större än 0 Hz.".to_string());
    }
    let (theta_s, theta_r, beta) =
        modifierade_vinklar(kil.theta_s_rad, kil.theta_r_rad, kil.beta_rad)?;
    let (theta_1, theta_2, theta_3, theta_4) = theta_n(theta_s, theta_r, beta);
    let nu = PI / beta;
    let omega = 2.0 * PI * frekvens_hz;
    let r_s = kil.vag_kalla_m;
    let r_r = kil.vag_mottagare_m;
    let tau_s = kil.gangtid_kalla_s;
    let tau_r = kil.gangtid_mottagare_s;

    let ojusterad_2 = theta_s + theta_r;
    let ojusterad_3 = 2.0 * beta - ojusterad_2;
    if (ojusterad_2 - PI).abs() < EPSILON_RAD && (ojusterad_3 - PI).abs() < EPSILON_RAD {
        return Err("Kilvinkeln är π och θ_S + θ_R = π: reflexgränserna sammanfaller.".to_string());
    }

    let termer = [
        (C64::ONE, theta_1),
        (q_r, theta_2),
        (q_s, theta_3),
        (q_s * q_r, theta_4),
    ];
    let mut summa = C64::ZERO;
    for &(q_n, th_n) in &termer {
        summa = summa + q_n * a_ganger_e(vinkelfunktion_a(th_n, beta), nu, omega, kil);
    }
    let diffrakterat = -summa / PI * (C64::I * omega * kil.gangtid_s).exp() / kil.vag_m;

    let mut direkt = C64::ZERO;
    let mut reflekterat = C64::ZERO;
    if theta_1 < PI {
        let r_1 = cosinussats(r_s, r_r, theta_1);
        let tau_1 = cosinussats(tau_s, tau_r, theta_1);
        if r_1 <= 0.0 {
            return Err("Källa och mottagare sammanfaller (R₁ = 0 i ekv. 88).".to_string());
        }
        direkt = (C64::I * omega * tau_1).exp() / r_1;
    }
    if theta_2 < PI {
        let r_2 = cosinussats(r_s, r_r, theta_2);
        let tau_2 = cosinussats(tau_s, tau_r, theta_2);
        if r_2 <= 0.0 {
            return Err("Källan sammanfaller med spegelmottagaren (R₂ = 0 i ekv. 89).".to_string());
        }
        let sinus = (r_s * theta_s.sin() + r_r * theta_r.sin()) / r_2;
        let psi = sinus.clamp(0.0, 1.0).asin();
        let q_ref = match reflex {
            KilReflex::Impedans { z_r, .. } => ytreflektion(frekvens_hz, tau_2, psi, z_r)?,
            KilReflex::Koefficient { q_r, .. } => q_r,
        };
        reflekterat = q_ref * (C64::I * omega * tau_2).exp() / r_2;
    } else if theta_3 < PI {
        let r_3 = cosinussats(r_s, r_r, theta_3);
        let tau_3 = cosinussats(tau_s, tau_r, theta_3);
        if r_3 <= 0.0 {
            return Err("Spegelkällan sammanfaller med mottagaren (R₃ = 0 i ekv. 90).".to_string());
        }
        let sinus = (r_s * (beta - theta_s).sin() + r_r * (beta - theta_r).sin()) / r_3;
        let psi = sinus.clamp(0.0, 1.0).asin();
        let q_ref = match reflex {
            KilReflex::Impedans { z_s, .. } => ytreflektion(frekvens_hz, tau_3, psi, z_s)?,
            KilReflex::Koefficient { q_s, .. } => q_s,
        };
        reflekterat = q_ref * (C64::I * omega * tau_3).exp() / r_3;
    }
    Ok(diffrakterat + direkt + reflekterat)
}

#[allow(dead_code)]
pub fn kiltryck_impedans(
    frekvens_hz: f64,
    kil: &Kil,
    z_kalla: C64,
    z_mottagare: C64,
) -> Result<C64, String> {
    let (theta_s, theta_r, beta) =
        modifierade_vinklar(kil.theta_s_rad, kil.theta_r_rad, kil.beta_rad)?;
    let summatid = kil.gangtid_kalla_s + kil.gangtid_mottagare_s;
    let q_s = ytreflektion(
        frekvens_hz,
        summatid,
        (beta - theta_s).min(PI / 2.0),
        z_kalla,
    )?;
    let q_r = ytreflektion(frekvens_hz, summatid, theta_r.min(PI / 2.0), z_mottagare)?;
    kiltryck_kärna(
        frekvens_hz,
        kil,
        q_s,
        q_r,
        KilReflex::Impedans {
            z_s: z_kalla,
            z_r: z_mottagare,
        },
    )
}

pub fn kiltryck_reflektionskoefficienter(
    frekvens_hz: f64,
    kil: &Kil,
    q_kalla: C64,
    q_mottagare: C64,
) -> Result<C64, String> {
    if !q_kalla.is_finite() || !q_mottagare.is_finite() {
        return Err("Reflektionskoefficienterna för kilytorna ska vara ändliga tal.".to_string());
    }
    kiltryck_kärna(
        frekvens_hz,
        kil,
        q_kalla,
        q_mottagare,
        KilReflex::Koefficient {
            q_s: q_kalla,
            q_r: q_mottagare,
            _marker: std::marker::PhantomData,
        },
    )
}

#[inline]
fn diffraktionskoefficient(frekvens_hz: f64, kil: &Kil, tryck: C64) -> C64 {
    let omega = 2.0 * PI * frekvens_hz;
    kil.vag_m * tryck * (-C64::I * omega * kil.gangtid_s).exp()
}

#[inline]
pub fn delkilar(g: &TvaKanter, viktigast: Viktigast) -> (Kil, Kil) {
    match viktigast {
        Viktigast::Forsta => (
            Kil {
                beta_rad: g.beta_1_rad,
                theta_s_rad: g.theta_1s_rad,
                theta_r_rad: g.theta_1r_rad,
                gangtid_s: g.gangtid_s(),
                gangtid_kalla_s: g.gangtid_kalla_s,
                gangtid_mottagare_s: g.gangtid_mitten_s + g.gangtid_mottagare_s,
                vag_m: g.vag_m(),
                vag_kalla_m: g.vag_kalla_m,
                vag_mottagare_m: g.vag_mitten_m + g.vag_mottagare_m,
            },
            Kil {
                beta_rad: g.beta_2_rad,
                theta_s_rad: g.theta_2s_rad,
                theta_r_rad: g.theta_2r_rad,
                gangtid_s: g.gangtid_mitten_s + g.gangtid_mottagare_s,
                gangtid_kalla_s: g.gangtid_mitten_s,
                gangtid_mottagare_s: g.gangtid_mottagare_s,
                vag_m: g.vag_mitten_m + g.vag_mottagare_m,
                vag_kalla_m: g.vag_mitten_m,
                vag_mottagare_m: g.vag_mottagare_m,
            },
        ),
        Viktigast::Andra => (
            Kil {
                beta_rad: g.beta_1_rad,
                theta_s_rad: g.theta_1s_rad,
                theta_r_rad: g.theta_1r_rad,
                gangtid_s: g.gangtid_kalla_s + g.gangtid_mitten_s,
                gangtid_kalla_s: g.gangtid_kalla_s,
                gangtid_mottagare_s: g.gangtid_mitten_s,
                vag_m: g.vag_kalla_m + g.vag_mitten_m,
                vag_kalla_m: g.vag_kalla_m,
                vag_mottagare_m: g.vag_mitten_m,
            },
            Kil {
                beta_rad: g.beta_2_rad,
                theta_s_rad: g.theta_2s_rad,
                theta_r_rad: g.theta_2r_rad,
                gangtid_s: g.gangtid_s(),
                gangtid_kalla_s: g.gangtid_kalla_s + g.gangtid_mitten_s,
                gangtid_mottagare_s: g.gangtid_mottagare_s,
                vag_m: g.vag_m(),
                vag_kalla_m: g.vag_kalla_m + g.vag_mitten_m,
                vag_mottagare_m: g.vag_mottagare_m,
            },
        ),
    }
}

#[allow(dead_code)]
pub fn tjock_skarm_tryck_reflektionskoefficienter(
    frekvens_hz: f64,
    geometri: &TvaKanter,
    q_1_kalla: C64,
    q_mitten: C64,
    q_2_mottagare: C64,
    viktigast: Viktigast,
) -> Result<C64, String> {
    let (k1, k2) = delkilar(geometri, viktigast);
    let p1 = kiltryck_reflektionskoefficienter(frekvens_hz, &k1, q_1_kalla, q_mitten)?;
    let p2 = kiltryck_reflektionskoefficienter(frekvens_hz, &k2, q_mitten, q_2_mottagare)?;
    let d1 = diffraktionskoefficient(frekvens_hz, &k1, p1);
    let d2 = diffraktionskoefficient(frekvens_hz, &k2, p2);
    let omega = 2.0 * PI * frekvens_hz;
    Ok(FAKTOR_TJOCK_SKARM * d1 * d2 * (C64::I * omega * geometri.gangtid_s()).exp() / geometri.vag_m())
}

#[allow(dead_code)]
pub fn tva_kilar_tryck_reflektionskoefficienter(
    frekvens_hz: f64,
    geometri: &TvaKanter,
    q_1_kalla: C64,
    q_1_mottagare: C64,
    q_2_kalla: C64,
    q_2_mottagare: C64,
    viktigast: Viktigast,
) -> Result<C64, String> {
    let (k1, k2) = delkilar(geometri, viktigast);
    let p1 = kiltryck_reflektionskoefficienter(frekvens_hz, &k1, q_1_kalla, q_1_mottagare)?;
    let p2 = kiltryck_reflektionskoefficienter(frekvens_hz, &k2, q_2_kalla, q_2_mottagare)?;
    let d1 = diffraktionskoefficient(frekvens_hz, &k1, p1);
    let d2 = diffraktionskoefficient(frekvens_hz, &k2, p2);
    let omega = 2.0 * PI * frekvens_hz;
    Ok(FAKTOR_TVA_KILAR * d1 * d2 * (C64::I * omega * geometri.gangtid_s()).exp() / geometri.vag_m())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn kilprep_matchar_kiltryck_och_diffraktionskoefficient() {
        let c_m_s = 343.2;
        let kilar = [
            // Djup skuggzon (inga direkta/reflekterade stralar)
            Kil::rata_stralar(1.5 * PI, 1.35 * PI, 0.25 * PI, 80.0, 120.0, c_m_s).unwrap(),
            // Direkt och markreflekterad strale aktiva (theta_1 < pi, theta_2 < pi)
            Kil::rata_stralar(1.7 * PI, 0.9 * PI, 0.12 * PI, 45.0, 65.0, c_m_s).unwrap(),
            // Spegelkalla aktiv (theta_3 < pi)
            Kil::rata_stralar(1.4 * PI, 1.38 * PI, 1.35 * PI, 30.0, 50.0, c_m_s).unwrap(),
            // Gransfall theta_r < 0
            Kil::rata_stralar(1.5 * PI, 1.1 * PI, -0.05, 55.0, 75.0, c_m_s).unwrap(),
        ];
        let frekvenser = [25.0, 125.0, 1000.0, 4000.0, 10000.0];
        let (qs, qr) = (0.72, -0.45);
        for k in &kilar {
            let prep = KilPrep::ny(k).unwrap();
            for &f in &frekvenser {
                let omega = 2.0 * PI * f;
                let sqrt_f = f.sqrt();
                let p_ref =
                    kiltryck_reflektionskoefficienter(f, k, C64::real(qs), C64::real(qr)).unwrap();
                let d_ref = diffraktionskoefficient(f, k, p_ref);
                let d_prep = prep.d_band_real_q(sqrt_f, omega, qs, qr);
                let p_prep = prep.tryck_band_real_q(sqrt_f, omega, qs, qr);
                assert!(
                    (d_ref - d_prep).abs() < 1.0e-10,
                    "d mismatch: ref={d_ref:?}, prep={d_prep:?}"
                );
                assert!(
                    (p_ref - p_prep).abs() < 1.0e-10,
                    "p mismatch: ref={p_ref:?}, prep={p_prep:?}"
                );
            }
        }
    }

    #[test]
    fn kilprep_matchar_kiltryck_impedans() {
        let c_m_s = 343.2;
        let kilar = [
            Kil::rata_stralar(1.5 * PI, 1.35 * PI, 0.25 * PI, 80.0, 120.0, c_m_s).unwrap(),
            Kil::rata_stralar(1.7 * PI, 0.9 * PI, 0.12 * PI, 45.0, 65.0, c_m_s).unwrap(),
            Kil::rata_stralar(1.4 * PI, 1.38 * PI, 1.35 * PI, 30.0, 50.0, c_m_s).unwrap(),
            Kil::rata_stralar(1.5 * PI, 1.1 * PI, -0.05, 55.0, 75.0, c_m_s).unwrap(),
        ];
        let frekvenser = [25.0, 125.0, 1000.0, 4000.0, 10000.0];
        let z = C64::new(8.5, 9.2);
        let adm = 1.0 / z;
        for k in &kilar {
            let prep = KilPrep::ny(k).unwrap();
            for &f in &frekvenser {
                let omega = 2.0 * PI * f;
                let sqrt_f = f.sqrt();
                let p_ref = kiltryck_impedans(f, k, z, z).unwrap();
                let p_prep = prep.tryck_band_complex_impedans(sqrt_f, omega, Some(adm), Some(adm));
                assert!(
                    (p_ref - p_prep).abs() < 1.0e-12,
                    "impedans mismatch: ref={p_ref:?}, prep={p_prep:?}"
                );
                let p_inf = kiltryck_impedans(f, k, C64::real(f64::INFINITY), C64::real(f64::INFINITY)).unwrap();
                let p_inf_prep = prep.tryck_band_complex_impedans(sqrt_f, omega, None, None);
                assert!(
                    (p_inf - p_inf_prep).abs() < 1.0e-12,
                    "inf mismatch: ref={p_inf:?}, prep={p_inf_prep:?}"
                );
            }
        }
    }

    #[test]
    fn kilprep_band_real_q_matchar_kiltryck() {
        let c_m_s = 340.0;
        let kil = Kil::rata_stralar(1.6 * PI, 1.2 * PI, 0.2 * PI, 45.0, 75.0, c_m_s).unwrap();
        let prep = KilPrep::ny(&kil).unwrap();
        for f in [25.0, 100.0, 500.0, 2500.0, 10000.0] {
            let omega = 2.0 * PI * f;
            let sqrt_f = f.sqrt();
            for &(qs, qr) in &[(0.0, 0.0), (0.85, 0.0), (0.0, 0.65), (0.9, 0.75)] {
                let p_ref =
                    kiltryck_reflektionskoefficienter(f, &kil, C64::real(qs), C64::real(qr))
                        .unwrap();
                let p_prep = prep.tryck_band_real_q(sqrt_f, omega, qs, qr);
                assert!(
                    (p_ref - p_prep).abs() < 1.0e-11,
                    "real_q tryck mismatch at f={f}: ref={p_ref:?} prep={p_prep:?}"
                );
                let d_ref = diffraktionskoefficient(f, &kil, p_ref);
                let d_prep = prep.d_band_real_q(sqrt_f, omega, qs, qr);
                assert!(
                    (d_ref - d_prep).abs() < 1.0e-9,
                    "real_q diff mismatch at f={f}: ref={d_ref:?} prep={d_prep:?}"
                );
            }
        }
        let prep_d = KilPrepD::ny(&kil).unwrap();
        for f in [25.0, 250.0, 2500.0, 10000.0] {
            let omega = 2.0 * PI * f;
            let sqrt_f = f.sqrt();
            for &(qs, qr) in &[(0.0, 0.0), (0.85, 0.0), (0.0, 0.65), (0.9, 0.75)] {
                let d_full = prep.d_band_real_q(sqrt_f, omega, qs, qr);
                let d_slim = prep_d.d_band_real_q(sqrt_f, omega, qs, qr);
                assert!(
                    (d_full - d_slim).abs() < 1.0e-12,
                    "KilPrepD mismatch at f={f}: full={d_full:?} slim={d_slim:?}"
                );
            }
        }
    }

    #[test]
    fn portable_simd_fresnel_matchar_scalar() {
        let xs = [0.05, 0.72, 1.85, 4.91];
        let (f4, g4) = fresnel_fg_lanes_poly::<4>(xs);
        let (f2, g2) = fresnel_fg_lanes_poly::<2>([xs[0], xs[1]]);
        for i in 0..4 {
            let (fs, gs) = fresnel_fg(xs[i]);
            assert!((f4[i] - fs).abs() < 1.0e-14, "f4[{i}] mismatch");
            assert!((g4[i] - gs).abs() < 1.0e-14, "g4[{i}] mismatch");
        }
        for i in 0..2 {
            let (fs, gs) = fresnel_fg(xs[i]);
            assert!((f2[i] - fs).abs() < 1.0e-14, "f2[{i}] mismatch");
            assert!((g2[i] - gs).abs() < 1.0e-14, "g2[{i}] mismatch");
        }

        // Test mixed x >= 5.0, x < 5.0, and wi == 0.0 across n_poly = 0..=4
        let test_cases = [
            ([0.1, 1.2, 2.5, 4.8], [1.0, 0.85, 0.6, -0.4]),
            ([0.2, 5.5, 1.9, 6.2], [1.0, 0.0, 0.75, 0.5]),
            ([5.1, 0.3, 1.1, 2.2], [1.0, 0.5, 0.0, 0.9]),
            ([0.4, 5.0, 8.0, 12.0], [0.9, 0.7, 0.0, 0.3]),
            ([6.0, 7.5, 9.0, 15.0], [1.0, 0.8, 0.6, 0.4]),
        ];
        for (tx, tw) in test_cases {
            let got = d_diff_real_q_lanes_safe_x2(tx, tw);
            let mut ref_re = 0.0;
            let mut ref_im = 0.0;
            for i in 0..4 {
                if tw[i] != 0.0 {
                    let (f, g) = fresnel_fg(tx[i]);
                    ref_re += tw[i] * (f + g);
                    ref_im += tw[i] * (f - g);
                }
            }
            let diff = (got - C64::new(ref_re, ref_im)).abs();
            assert!(diff < 1.0e-14, "safe_x2 diff={diff} for {tx:?}, {tw:?}");
        }
    }
}
