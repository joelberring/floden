// Copyright (C) Floden-projektet. Licens: GPL-3.0-or-later.
//! Nord2000 grundprimitiv för homogen atmosfär (frekvenser, luftabsorption, mark, koherens, Fresnel, fasdiff).

use crate::akustik::{faddeeva_40, ANTAL_BAND};
use crate::komplex::C64;
use std::f64::consts::PI;

pub const MINSTA_HOJD_M: f64 = 0.01;
const SQRT_PI: f64 = 1.7724538509055160273;
const H_STEG: f64 = 0.8;
const PI_DIV_H: f64 = PI / H_STEG;
const H_DIV_PI: f64 = H_STEG / PI;
const POLAVSTAND: f64 = 1.0e-3;
const HOGSTA_FREKVENS_FASDIFF_HZ: f64 = 100_000.0;

const BANDFORMEL_A: f64 = 1.0053255;
const BANDFORMEL_B: f64 = 0.00122622;
const BANDFORMEL_EXP: f64 = 1.6;
pub const STORSTA_A0_BANDFORMEL_DB: f64 = BANDFORMEL_A / ((1.0 + BANDFORMEL_EXP) * BANDFORMEL_B);

#[inline]
pub fn mittfrekvenser_hz() -> [f64; ANTAL_BAND] {
    static TAB: std::sync::OnceLock<[f64; ANTAL_BAND]> = std::sync::OnceLock::new();
    *TAB.get_or_init(|| {
        let mut f = [0.0; ANTAL_BAND];
        for (b, v) in f.iter_mut().enumerate() {
            *v = 10.0_f64.powf(((b + 1) as f64 + 13.0) / 10.0);
        }
        f
    })
}

#[inline]
pub fn ljudhastighet_m_s(temperatur_c: f64) -> f64 {
    20.05 * (temperatur_c + 273.15).sqrt()
}

#[inline]
pub fn exp_modifierad(x: f64) -> f64 {
    if x >= -1.0 {
        x.exp()
    } else if x > -2.0 {
        (2.0 + x) * (-1.0_f64).exp()
    } else {
        0.0
    }
}

#[inline]
pub fn heaviside(x: f64) -> f64 {
    if x >= 0.0 {
        1.0
    } else {
        0.0
    }
}

#[inline]
pub fn langd(x1: f64, y1: f64, x2: f64, y2: f64) -> f64 {
    ((x2 - x1).powi(2) + (y2 - y1).powi(2)).sqrt()
}

#[inline]
pub fn normlinje(
    x1: f64,
    y1: f64,
    x2: f64,
    y2: f64,
    x: f64,
    y: f64,
) -> Result<(f64, f64, f64), String> {
    let x21 = x2 - x1;
    let y21 = y2 - y1;
    let x01 = x - x1;
    let y01 = y - y1;
    let kvadrat = x21 * x21 + y21 * y21;
    if kvadrat <= 0.0 {
        return Err("NormLine kräver två skilda punkter på linjen.".to_string());
    }
    let c = (x21 * x01 + y21 * y01) / kvadrat;
    Ok((
        c * x21 + x1,
        c * y21 + y1,
        (x21 * y01 - y21 * x01) / kvadrat.sqrt(),
    ))
}

#[derive(Debug, Clone, Copy)]
pub struct StralarPlanMark {
    pub r1_m: f64,
    pub r2_m: f64,
    pub tau1_s: f64,
    pub tau2_s: f64,
    pub sin_strykvinkel: f64,
    pub hojdprodukt_m2: f64,
}

impl StralarPlanMark {
    #[inline]
    pub fn gangvagsskillnad_m(&self) -> f64 {
        4.0 * self.hojdprodukt_m2 / (self.r1_m + self.r2_m)
    }

    #[inline]
    pub fn gangtidsskillnad_s(&self) -> f64 {
        self.gangvagsskillnad_m() * self.tau1_s / self.r1_m
    }
}

pub fn stralar_plan_mark(
    avstand_m: f64,
    kallhojd_m: f64,
    mottagarhojd_m: f64,
    c_m_s: f64,
) -> Result<StralarPlanMark, String> {
    if avstand_m <= 0.0 || kallhojd_m <= 0.0 || mottagarhojd_m <= 0.0 {
        return Err("Avstånd och höjder över marken ska vara större än 0.".to_string());
    }
    let diff = kallhojd_m - mottagarhojd_m;
    let sum = kallhojd_m + mottagarhojd_m;
    let d2 = avstand_m * avstand_m;
    let r1 = (d2 + diff * diff).sqrt();
    let r2 = (d2 + sum * sum).sqrt();
    Ok(StralarPlanMark {
        r1_m: r1,
        r2_m: r2,
        tau1_s: r1 / c_m_s,
        tau2_s: r2 / c_m_s,
        sin_strykvinkel: sum / r2,
        hojdprodukt_m2: kallhojd_m * mottagarhojd_m,
    })
}

pub fn rentonsdampning_db_per_m(
    frekvens_hz: f64,
    temperatur_c: f64,
    relativ_fuktighet_procent: f64,
    lufttryck_kpa: f64,
) -> Result<f64, String> {
    if frekvens_hz <= 0.0 {
        return Err("Frekvensen ska vara större än 0 Hz.".to_string());
    }
    if !(0.0..=100.0).contains(&relativ_fuktighet_procent) {
        return Err("Relativ fuktighet ska ligga mellan 0 och 100 %.".to_string());
    }
    if lufttryck_kpa <= 0.0 || temperatur_c <= -273.15 {
        return Err("Lufttryck och absolut temperatur ska vara större än 0.".to_string());
    }
    let t_k = temperatur_c + 273.15;
    let p_rel = lufttryck_kpa / 101.325;
    let t_rel = t_k / 293.15;
    let h = relativ_fuktighet_procent / p_rel
        * 10.0_f64.powf(-6.8346 * (273.16 / t_k).powf(1.261) + 4.6151);
    let f_ro = p_rel * (24.0 + 40400.0 * h * (h + 0.02) / (h + 0.391));
    let f_rn = p_rel
        * t_rel.powf(-0.5)
        * (9.0 + 280.0 * h * (-4.170 * (t_rel.powf(-1.0 / 3.0) - 1.0)).exp());
    let f2 = frekvens_hz * frekvens_hz;
    let klassisk = 1.84e-11 / p_rel * t_rel.sqrt();
    let syre = 0.01275 * (-2239.1 / t_k).exp() / (f_ro + f2 / f_ro);
    let kvave = 0.1068 * (-3352.0 / t_k).exp() / (f_rn + f2 / f_rn);
    Ok(8.686 * f2 * (klassisk + t_rel.powf(-2.5) * (syre + kvave)))
}

#[inline]
#[allow(dead_code)]
pub fn luftabsorption_fran_alpha_db(
    alpha_per_m: &[f64; ANTAL_BAND],
    vagstracka_m: f64,
) -> Result<[f64; ANTAL_BAND], String> {
    if vagstracka_m < 0.0 {
        return Err("Vägsträckan får inte vara negativ.".to_string());
    }
    let mut ut = [0.0; ANTAL_BAND];
    for b in 0..ANTAL_BAND {
        let a0 = (alpha_per_m[b] * vagstracka_m).min(STORSTA_A0_BANDFORMEL_DB);
        ut[b] = -a0 * (BANDFORMEL_A - BANDFORMEL_B * a0).powf(BANDFORMEL_EXP);
    }
    Ok(ut)
}

#[allow(dead_code)]
pub fn luftabsorption_monoton_db(
    frekvenser_hz: &[f64; ANTAL_BAND],
    vagstracka_m: f64,
    temperatur_c: f64,
    relativ_fuktighet_procent: f64,
    lufttryck_kpa: f64,
) -> Result<[f64; ANTAL_BAND], String> {
    if vagstracka_m < 0.0 {
        return Err("Vägsträckan får inte vara negativ.".to_string());
    }
    let mut ut = [0.0; ANTAL_BAND];
    for b in 0..ANTAL_BAND {
        let alpha = rentonsdampning_db_per_m(
            frekvenser_hz[b],
            temperatur_c,
            relativ_fuktighet_procent,
            lufttryck_kpa,
        )?;
        let a0 = (alpha * vagstracka_m).min(STORSTA_A0_BANDFORMEL_DB);
        ut[b] = -a0 * (BANDFORMEL_A - BANDFORMEL_B * a0).powf(BANDFORMEL_EXP);
    }
    Ok(ut)
}

#[inline]
pub fn sfarisk_spridning_db(avstand_m: f64) -> f64 {
    -10.0 * (4.0 * PI * avstand_m * avstand_m).log10()
}

pub fn markimpedans(frekvens_hz: f64, sigma: f64) -> Result<C64, String> {
    if frekvens_hz <= 0.0 {
        return Err("Frekvensen ska vara större än 0 Hz.".to_string());
    }
    if !(sigma > 0.0 && sigma.is_finite()) {
        return Err("Flödesresistiviteten ska vara ändlig och större än 0 kNs/m⁴.".to_string());
    }
    let kvot = frekvens_hz / sigma;
    Ok(C64::new(
        1.0 + 9.08 * kvot.powf(-0.75),
        11.9 * kvot.powf(-0.73),
    ))
}

#[inline]
pub fn planvagsreflektion(impedans: C64, strykvinkel_rad: f64) -> C64 {
    let s = strykvinkel_rad.sin();
    let adm = 1.0 / impedans;
    (s - adm) / (s + adm)
}

fn w_stora_argument(rho_plus: C64) -> C64 {
    let r2 = rho_plus * rho_plus;
    if rho_plus.re > 6.0 || rho_plus.im > 6.0 {
        let z1 = C64::new(r2.re - 0.2752551, r2.im);
        let z2 = C64::new(r2.re - 2.724745, r2.im);
        let (n1, n2) = (z1.abs2(), z2.abs2());
        let sum = z1.conj() * (0.5124242 * n2) + z2.conj() * (0.05176536 * n1);
        C64::I * rho_plus * sum * (1.0 / (n1 * n2))
    } else {
        let z1 = C64::new(r2.re - 0.1901635, r2.im);
        let z2 = C64::new(r2.re - 1.7844927, r2.im);
        let z3 = C64::new(r2.re - 5.5253437, r2.im);
        let (n1, n2, n3) = (z1.abs2(), z2.abs2(), z3.abs2());
        let sum = z1.conj() * (0.4613135 * (n2 * n3))
            + z2.conj() * (0.09999216 * (n1 * n3))
            + z3.conj() * (0.002883894 * (n1 * n2));
        C64::I * rho_plus * sum * (1.0 / (n1 * n2 * n3))
    }
}

fn w_sma_argument(x: f64, y: f64) -> C64 {
    // Förberäknade (n²*H_STEG², exp(-n²*H_STEG²)) för n = 1..=5 med H_STEG = 0.8
    const EXP_TAB: [(f64, f64); 5] = [
        (0.6400000000000001, 0.5272924240430485),
        (2.5600000000000005, 0.07730474044329971),
        (5.760000000000001, 0.0031511115984444384),
        (10.240000000000002, 3.5712849641635144e-05),
        (16.0, 1.1253517471925912e-07),
    ];
    let two_xy = 2.0 * x * y;
    let (b1, a1) = two_xy.sin_cos();
    let two_y_pi_h = 2.0 * y * PI_DIV_H;
    let two_x_pi_h = 2.0 * x * PI_DIV_H;
    let (d1, cos_2x) = two_x_pi_h.sin_cos();
    let c1 = (-two_y_pi_h).exp() - cos_2x;
    let namnare = c1 * c1 + d1 * d1;
    let x2 = x * x;
    let y2 = y * y;
    let forfaktor = 2.0 * (-(x2 + two_y_pi_h - y2)).exp();
    let inv_namnare = forfaktor / namnare;
    let p2 = inv_namnare * (a1 * c1 - b1 * d1);
    let q2 = inv_namnare * (a1 * d1 + b1 * c1);
    let x2py2 = x2 + y2;
    let y2mx2 = y2 - x2;
    let f4x2y2 = 4.0 * x2 * y2;
    let mut gem = [0.0_f64; 4];
    for i in 0..4 {
        let (n2h2, exp_neg) = EXP_TAB[i];
        let d = y2mx2 + n2h2;
        gem[i] = exp_neg / (d * d + f4x2y2);
    }
    let (n2h2_4, exp_neg_4) = EXP_TAB[4];
    let d4 = y2mx2 + n2h2_4;
    let gem4 = exp_neg_4 / (d4 * d4 + f4x2y2);
    let mut summa_h = gem4 * (x2py2 + n2h2_4);
    let mut summa_k = gem4 * (x2py2 - n2h2_4);
    for i in 0..4 {
        let n2h2 = EXP_TAB[i].0;
        summa_h += gem[i] * (x2py2 + n2h2);
        summa_k += gem[i] * (x2py2 - n2h2);
    }
    let inv_x2py2 = 1.0 / x2py2;
    let stor_h = H_DIV_PI * y * (inv_x2py2 + 2.0 * summa_h);
    let stor_k = H_DIV_PI * x * (inv_x2py2 + 2.0 * summa_k);
    C64::new(stor_h + p2, stor_k - q2)
}

pub fn w_funktion(rho: C64) -> C64 {
    let x = rho.re;
    let y = rho.im;
    if x.abs() > 3.9 || y.abs() > 3.0 {
        let rho_plus = C64::new(x.abs(), y.abs());
        let w_plus = w_stora_argument(rho_plus);
        if y >= 0.0 {
            return if x >= 0.0 { w_plus } else { w_plus.conj() };
        }
        let r_conj = rho_plus.conj();
        let nedre = if x * x - y * y > 42.0 {
            -w_plus.conj()
        } else {
            2.0 * (-(r_conj * r_conj)).exp() - w_plus.conj()
        };
        return if x >= 0.0 { nedre } else { nedre.conj() };
    }
    // Python round() använder ties-to-even!
    let narmaste_pol = (x / H_STEG).round_ties_even() * H_STEG;
    let dx = x - narmaste_pol;
    if dx * dx + y * y < POLAVSTAND * POLAVSTAND {
        return faddeeva_40(rho);
    }
    w_sma_argument(x, y)
}

#[inline]
pub fn sfarisk_reflektion_snabb(
    omega: f64,
    gangtid_reflekterad_s: f64,
    sin_strykvinkel: f64,
    admittans: C64,
) -> C64 {
    let k = (omega * gangtid_reflekterad_s).sqrt();
    let s_plus_a = C64::new(sin_strykvinkel + admittans.re, admittans.im);
    let rho = C64::new(0.5, 0.5) * k * s_plus_a;
    C64::ONE + admittans * C64::new(-1.0, 1.0) * (SQRT_PI * k) * w_funktion(rho)
}

pub fn sfarisk_reflektion(
    frekvens_hz: f64,
    gangtid_reflekterad_s: f64,
    strykvinkel_rad: f64,
    impedans: C64,
) -> C64 {
    sfarisk_reflektion_snabb(
        2.0 * PI * frekvens_hz,
        gangtid_reflekterad_s,
        strykvinkel_rad.sin(),
        1.0 / impedans,
    )
}

pub fn inkoherent_reflektion(impedans: C64) -> Result<f64, String> {
    let x = impedans.re;
    let y = impedans.im;
    let m2 = x * x + y * y;
    let alfa = 8.0 * x / m2
        * (1.0 - x / m2 * ((1.0 + x).powi(2) + y * y).ln()
            + (x * x - y * y) / (m2 * y) * (y / (1.0 + x)).atan());
    if alfa > 1.0 + 1.0e-9 || alfa < -1.0e-9 {
        return Err(format!("Absorptionskoefficienten {alfa} ligger utanför [0, 1]."));
    }
    Ok((1.0 - alfa).max(0.0).sqrt())
}

#[inline]
fn sinc_avklippt(x: f64) -> f64 {
    if x <= 0.0 {
        1.0
    } else if x < PI {
        x.sin() / x
    } else {
        0.0
    }
}

#[inline]
pub fn koherens_bandmedelvarde(frekvens_hz: f64, gangtidsskillnad_s: f64) -> f64 {
    sinc_avklippt(0.23 * PI * frekvens_hz * gangtidsskillnad_s)
}

#[inline]
pub fn koherens_turbulens(
    frekvens_hz: f64,
    cv2: f64,
    ct2: f64,
    medeltemperatur_c: f64,
    medelljudhastighet_m_s: f64,
    separation_m: f64,
    avstand_m: f64,
) -> f64 {
    if cv2 == 0.0 && ct2 == 0.0 {
        return 1.0;
    }
    let t_k = medeltemperatur_c + 273.15;
    let x = -5.3888
        * (ct2 / (t_k * t_k) + 22.0 / 3.0 * cv2 / (medelljudhastighet_m_s * medelljudhastighet_m_s))
        * (frekvens_hz / medelljudhastighet_m_s).powi(2)
        * separation_m.powf(5.0 / 3.0)
        * avstand_m;
    exp_modifierad(x)
}

#[inline]
pub fn transversell_separation_m(kallhojd_m: f64, mottagarhojd_m: f64) -> f64 {
    2.0 * kallhojd_m * mottagarhojd_m / (kallhojd_m + mottagarhojd_m)
}

#[inline]
pub fn koherens_markrahet_sin(vagtal_per_m: f64, sin_strykvinkel: f64, rahet_m: f64) -> f64 {
    if rahet_m == 0.0 {
        return 1.0;
    }
    let x = vagtal_per_m * rahet_m * sin_strykvinkel;
    let g = if x <= 0.026686 {
        0.0
    } else if x < 0.115448 {
        0.55988 * (0.115448 - x) - 0.049696
    } else {
        -0.066 + 1.066 * x - 8.543 * x * x + 4.71 * x.powi(3) - 0.83 * x.powi(4)
    };
    exp_modifierad(0.5 * g)
}

#[inline]
pub fn calc_fzd_cos(r_s_m: f64, r_r_m: f64, cos_t: f64, f_lambda_m: f64) -> f64 {
    let r = r_s_m + r_r_m;
    let ell = r + f_lambda_m;
    let r_cos = r * cos_t;
    let a = 4.0 * (ell * ell - r_cos * r_cos);
    let b = 4.0 * r * cos_t * (r_r_m * r_r_m - r_s_m * r_s_m)
        + 4.0 * (r_s_m - r_r_m) * ell * ell * cos_t;
    let c = -(ell.powi(4))
        + 2.0 * (r_s_m * r_s_m + r_r_m * r_r_m) * ell * ell
        - (r_s_m * r_s_m - r_r_m * r_r_m).powi(2);
    (-b + (b * b - 4.0 * a * c).sqrt()) / (2.0 * a)
}

#[allow(dead_code)]
#[inline]
pub fn calc_fzd(r_s_m: f64, r_r_m: f64, theta_rad: f64, f_lambda_m: f64) -> f64 {
    calc_fzd_cos(r_s_m, r_r_m, theta_rad.cos(), f_lambda_m)
}

/// Specialisering av `calc_fzd` for `theta_rad = PI / 2` (`cos(PI/2) = 0`).
#[inline]
pub fn calc_fzd_pi_half(r_s_m: f64, r_r_m: f64, f_lambda_m: f64) -> f64 {
    let r = r_s_m + r_r_m;
    let ell = r + f_lambda_m;
    let ell2 = ell * ell;
    let diff = r_s_m - r_r_m;
    let neg_c = (ell2 - r * r) * (ell2 - diff * diff);
    neg_c.sqrt() / (2.0 * ell)
}

#[derive(Debug, Clone, Copy)]
pub struct Fresnelzon {
    pub d1_fz_m: f64,
    pub d2_fz_m: f64,
    pub d_refl_m: f64,
}

#[derive(Debug, Clone, Copy)]
pub struct FresnelMarkGeom {
    pub avstand_m: f64,
    pub r_m: f64,
    pub d_refl_m: f64,
    pub cos_psi: f64,
    pub sum_r2: f64,
    pub diff_r2: f64,
    pub diff_r: f64,
    pub r_cos_mellan: f64,
}

impl FresnelMarkGeom {
    #[inline]
    pub fn ny(avstand_m: f64, kallhojd_m: f64, mottagarhojd_m: f64) -> Result<Self, String> {
        if avstand_m <= 0.0 {
            return Err("Fresnelzonen kräver avstånd och F·λ större än 0.".to_string());
        }
        let h_s = kallhojd_m.max(MINSTA_HOJD_M);
        let h_r = mottagarhojd_m.max(MINSTA_HOJD_M);
        let h_sum = h_s + h_r;
        let r = (h_sum * h_sum + avstand_m * avstand_m).sqrt();
        let r_s = h_s / h_sum * r;
        let r_r = h_r / h_sum * r;
        let d_refl = avstand_m * h_s / h_sum;
        let r_s2 = r_s * r_s;
        let r_r2 = r_r * r_r;
        let diff_r2 = r_r2 - r_s2;
        Ok(Self {
            avstand_m,
            r_m: r,
            d_refl_m: d_refl,
            cos_psi: avstand_m / r,
            sum_r2: r_s2 + r_r2,
            diff_r2,
            diff_r: r_s - r_r,
            r_cos_mellan: 4.0 * avstand_m * diff_r2,
        })
    }

    #[inline]
    pub fn fresnelzon(&self, f_lambda_m: f64) -> Result<Fresnelzon, String> {
        if f_lambda_m <= 0.0 {
            return Err("Fresnelzonen kräver avstånd och F·λ större än 0.".to_string());
        }
        let ell = self.r_m + f_lambda_m;
        let ell2 = ell * ell;
        let a = 4.0 * (ell2 - self.avstand_m * self.avstand_m);
        let b_psi = self.r_cos_mellan + 4.0 * self.diff_r * ell2 * self.cos_psi;
        let c = -(ell2 * ell2) + 2.0 * self.sum_r2 * ell2 - self.diff_r2 * self.diff_r2;
        let disc = (b_psi * b_psi - 4.0 * a * c).sqrt();
        let inv_2a = 0.5 / a;
        let a1 = (b_psi + disc) * inv_2a;
        let a2 = (-b_psi + disc) * inv_2a;
        Ok(Fresnelzon {
            d1_fz_m: self.d_refl_m - a1,
            d2_fz_m: self.d_refl_m + a2,
            d_refl_m: self.d_refl_m,
        })
    }
}

#[allow(dead_code)]
pub fn fresnelzon_langs_mark(
    avstand_m: f64,
    kallhojd_m: f64,
    mottagarhojd_m: f64,
    f_lambda_m: f64,
) -> Result<Fresnelzon, String> {
    FresnelMarkGeom::ny(avstand_m, kallhojd_m, mottagarhojd_m)?.fresnelzon(f_lambda_m)
}

#[inline]
pub fn andel(d1: f64, d2: f64, zon_start: f64, zon_slut: f64) -> f64 {
    if d1 >= zon_slut || d2 <= zon_start {
        return 0.0;
    }
    if d1 <= zon_start && d2 >= zon_slut {
        return 1.0;
    }
    let zonlangd = zon_slut - zon_start;
    if d1 > zon_start && d2 < zon_slut {
        return (d2 - d1) / zonlangd;
    }
    if d1 <= zon_start {
        return (d2 - zon_start) / zonlangd;
    }
    (zon_slut - d1) / zonlangd
}

#[inline]
pub fn klippt_fresnelzon(zon: Fresnelzon, avstand_m: f64) -> Fresnelzon {
    Fresnelzon {
        d1_fz_m: zon.d1_fz_m.max(0.0),
        d2_fz_m: zon.d2_fz_m.min(avstand_m),
        d_refl_m: zon.d_refl_m,
    }
}

pub fn fasskillnad_rad(
    frekvens_hz: f64,
    avstand_m: f64,
    kallhojd_m: f64,
    mottagarhojd_m: f64,
    impedans: C64,
    c_m_s: f64,
) -> f64 {
    let summa = kallhojd_m + mottagarhojd_m;
    let r2 = (avstand_m * avstand_m + summa * summa).sqrt();
    let delta_r = r2 - (avstand_m * avstand_m + (kallhojd_m - mottagarhojd_m).powi(2)).sqrt();
    let psi = (summa / r2).asin();
    2.0 * PI * frekvens_hz / c_m_s * delta_r + planvagsreflektion(impedans, psi).arg()
}

#[allow(dead_code)]
pub fn fasdifferensfrekvens_hz(
    frekvenser_hz: &[f64],
    avstand_m: f64,
    kallhojd_m: f64,
    mottagarhojd_m: f64,
    impedanser: &[C64],
    c_m_s: f64,
    fasskillnad_sokt_rad: f64,
) -> Result<f64, String> {
    let n = frekvenser_hz.len();
    if n < 2 || impedanser.len() != n {
        return Err("PhaseDiffFreq kräver en impedans per frekvens och minst två frekvenser.".to_string());
    }
    let mut stack_alfa = [0.0; ANTAL_BAND];
    let mut heap_alfa: Vec<f64>;
    let alfa: &mut [f64] = if n <= ANTAL_BAND {
        &mut stack_alfa[..n]
    } else {
        heap_alfa = vec![0.0; n];
        &mut heap_alfa
    };
    for i in 0..n {
        alfa[i] = fasskillnad_rad(
            frekvenser_hz[i],
            avstand_m,
            kallhojd_m,
            mottagarhojd_m,
            impedanser[i],
            c_m_s,
        );
    }
    if fasskillnad_sokt_rad < alfa[0] {
        if alfa[0] <= 0.0 {
            return Err("Δα(25 Hz) ≤ 0: AV 1106/07 ekv. (381) är inte definierad.".to_string());
        }
        return Ok(frekvenser_hz[0].powf(fasskillnad_sokt_rad / alfa[0]));
    }
    for i in 0..n - 1 {
        if alfa[i] <= fasskillnad_sokt_rad && fasskillnad_sokt_rad <= alfa[i + 1] && alfa[i + 1] > alfa[i] {
            let lg1 = frekvenser_hz[i].log10();
            let lg2 = frekvenser_hz[i + 1].log10();
            let andel = (fasskillnad_sokt_rad - alfa[i]) / (alfa[i + 1] - alfa[i]);
            return Ok((std::f64::consts::LN_10 * (andel * (lg2 - lg1) + lg1)).exp());
        }
    }
    let f1 = frekvenser_hz[n - 2];
    let f2 = frekvenser_hz[n - 1];
    if alfa[n - 1] <= alfa[n - 2] {
        return Err("Δα växer inte mellan de två högsta banden; extrapolation omöjlig.".to_string());
    }
    let f = f2 + (fasskillnad_sokt_rad - alfa[n - 1]) * (f2 - f1) / (alfa[n - 1] - alfa[n - 2]);
    Ok(f.min(HOGSTA_FREKVENS_FASDIFF_HZ))
}

#[inline]
pub fn fasdifferensfrekvenser_par_hz(
    frekvenser_hz: &[f64; ANTAL_BAND],
    avstand_m: f64,
    kallhojd_m: f64,
    mottagarhojd_m: f64,
    admittanser: &[C64; ANTAL_BAND],
    c_m_s: f64,
    alfa_l: f64,
    alfa_h: f64,
) -> Result<(f64, f64), String> {
    let summa = kallhojd_m + mottagarhojd_m;
    let diff = kallhojd_m - mottagarhojd_m;
    let d2 = avstand_m * avstand_m;
    let r2 = (d2 + summa * summa).sqrt();
    let delta_r = r2 - (d2 + diff * diff).sqrt();
    let s = summa / r2;
    let s2 = s * s;
    let c_2pi_dr = 2.0 * PI / c_m_s * delta_r;

    let calc_alfa = |i: usize| -> f64 {
        let adm = admittanser[i];
        let arg_rp = if adm.im == 0.0 {
            if s >= adm.re.abs() { 0.0 } else { PI }
        } else {
            (-2.0 * s * adm.im).atan2(s2 - adm.abs2())
        };
        c_2pi_dr * frekvenser_hz[i] + arg_rp
    };

    let mut alfa = [0.0_f64; ANTAL_BAND];
    alfa[0] = calc_alfa(0);

    let mut fl_opt: Option<f64> = if alfa_l < alfa[0] {
        if alfa[0] <= 0.0 {
            return Err("Δα(25 Hz) ≤ 0: AV 1106/07 ekv. (381) är inte definierad.".to_string());
        }
        Some(frekvenser_hz[0].powf(alfa_l / alfa[0]))
    } else {
        None
    };
    let mut fh_opt: Option<f64> = if alfa_h < alfa[0] {
        if alfa[0] <= 0.0 {
            return Err("Δα(25 Hz) ≤ 0: AV 1106/07 ekv. (381) är inte definierad.".to_string());
        }
        Some(frekvenser_hz[0].powf(alfa_h / alfa[0]))
    } else {
        None
    };

    for i in 1..ANTAL_BAND {
        if fl_opt.is_some() && fh_opt.is_some() {
            break;
        }
        let a_cur = calc_alfa(i);
        alfa[i] = a_cur;
        let a_prev = alfa[i - 1];
        if a_cur > a_prev {
            if fl_opt.is_none() && a_prev <= alfa_l && alfa_l <= a_cur {
                let lg1 = ((i - 1) as f64 + 14.0) * 0.1;
                let andel = (alfa_l - a_prev) / (a_cur - a_prev);
                fl_opt = Some((std::f64::consts::LN_10 * (andel * 0.1 + lg1)).exp());
            }
            if fh_opt.is_none() && a_prev <= alfa_h && alfa_h <= a_cur {
                let lg1 = ((i - 1) as f64 + 14.0) * 0.1;
                let andel = (alfa_h - a_prev) / (a_cur - a_prev);
                fh_opt = Some((std::f64::consts::LN_10 * (andel * 0.1 + lg1)).exp());
            }
        }
    }

    let extrap = |target: f64| -> Result<f64, String> {
        let a1 = alfa[ANTAL_BAND - 2];
        let a2 = alfa[ANTAL_BAND - 1];
        if a2 <= a1 {
            return Err("Δα växer inte mellan de två högsta banden; extrapolation omöjlig.".to_string());
        }
        let f1 = frekvenser_hz[ANTAL_BAND - 2];
        let f2 = frekvenser_hz[ANTAL_BAND - 1];
        let f = f2 + (target - a2) * (f2 - f1) / (a2 - a1);
        Ok(f.min(HOGSTA_FREKVENS_FASDIFF_HZ))
    };

    let f_l = match fl_opt {
        Some(v) => v,
        None => extrap(alfa_l)?,
    };
    let f_h = match fh_opt {
        Some(v) => v,
        None => extrap(alfa_h)?,
    };
    Ok((f_l, f_h))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fresnel_snabb_matchar_calc_fzd() {
        let fall = [
            (50.0, 0.5, 2.0, 1.0),
            (120.0, 12.0, 0.8, 0.25),
            (25.0, 0.001, 4.0, 3.0),
            (300.0, 3.0, 3.0, 0.05),
        ];
        for (d, hs, hr, fl) in fall {
            let geom = FresnelMarkGeom::ny(d, hs, hr).unwrap();
            let snabb = geom.fresnelzon(fl).unwrap();
            let h_s = hs.max(MINSTA_HOJD_M);
            let h_r = hr.max(MINSTA_HOJD_M);
            let psi = ((h_s + h_r) / d).atan();
            let r = ((h_s + h_r).powi(2) + d * d).sqrt();
            let r_s = h_s / (h_s + h_r) * r;
            let r_r = h_r / (h_s + h_r) * r;
            let a1 = calc_fzd(r_s, r_r, PI - psi, fl);
            let a2 = calc_fzd(r_s, r_r, psi, fl);
            let d_refl = d * h_s / (h_s + h_r);
            assert!((snabb.d1_fz_m - (d_refl - a1)).abs() < 1.0e-11);
            assert!((snabb.d2_fz_m - (d_refl + a2)).abs() < 1.0e-11);
            assert!((snabb.d_refl_m - d_refl).abs() < 1.0e-12);
        }
    }

    #[test]
    fn sfarisk_snabb_matchar_original() {
        let z = markimpedans(500.0, 200.0).unwrap();
        let st = stralar_plan_mark(85.0, 1.2, 3.8, 343.0).unwrap();
        let psi = (1.2_f64 + 3.8).atan2(85.0);
        let orig = sfarisk_reflektion(500.0, st.tau2_s, psi, z);
        let snabb = sfarisk_reflektion_snabb(2.0 * PI * 500.0, st.tau2_s, st.sin_strykvinkel, 1.0 / z);
        assert!((orig - snabb).abs() < 1.0e-14);
    }

    #[test]
    fn calc_fzd_pi_half_matchar_calc_fzd() {
        for (rs, rr, fl) in [
            (20.0, 80.0, 0.5),
            (55.0, 55.0, 2.0),
            (5.0, 150.0, 0.02),
            (100.0, 12.0, 6.0),
        ] {
            let orig = calc_fzd(rs, rr, PI / 2.0, fl);
            let snabb = calc_fzd_pi_half(rs, rr, fl);
            assert!((orig - snabb).abs() < 1.0e-11, "orig={orig}, snabb={snabb}");
        }
    }

    #[test]
    fn fasdifferensfrekvenser_par_matchar_separata() {
        let f = mittfrekvenser_hz();
        let fall = [
            (85.0, 1.2, 3.8, 200.0),
            (320.0, 0.5, 14.0, 20000.0),
            (18.0, 4.0, 1.5, 50.0),
        ];
        let c = ljudhastighet_m_s(15.0);
        for (d, hs, hr, sigma) in fall {
            let mut imp = [C64::real(0.0); ANTAL_BAND];
            let mut adm = [C64::real(0.0); ANTAL_BAND];
            for b in 0..ANTAL_BAND {
                let z = markimpedans(f[b], sigma).unwrap();
                imp[b] = z;
                adm[b] = 1.0 / z;
            }
            let fl_ref = fasdifferensfrekvens_hz(&f, d, hs, hr, &imp, c, 1.5 * PI).unwrap();
            let fh_ref = fasdifferensfrekvens_hz(&f, d, hs, hr, &imp, c, 2.5 * PI).unwrap();
            let (fl_par, fh_par) =
                fasdifferensfrekvenser_par_hz(&f, d, hs, hr, &adm, c, 1.5 * PI, 2.5 * PI)
                    .unwrap();
            assert!(
                (fl_ref - fl_par).abs() <= 1.0e-12 * fl_ref.abs().max(1.0),
                "fl: {fl_ref} vs {fl_par}"
            );
            assert!(
                (fh_ref - fh_par).abs() <= 1.0e-12 * fh_ref.abs().max(1.0),
                "fh: {fh_ref} vs {fh_par}"
            );
        }
    }
}
