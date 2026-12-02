// Copyright (C) Floden-projektet. Licens: GPL-3.0-or-later.
//! Akustiska primitiv och reservkärnan `BaslinjeKarna` (Kurze–Anderson + Chien–Soroka).

use crate::binar_io::{TerrangprofilData, Vader};
use crate::komplex::C64;
use std::f64::consts::PI;

pub const ANTAL_BAND: usize = 27;
const WEIDEMAN_L: f64 = 5.3182958969449885;
const WEIDEMAN_KOEFF: [f64; 40] = [
    -1.7782104277376346e-15,
    1.2442163732423919e-15,
    1.1330330646562234e-14,
    -5.394808429316202e-15,
    -7.079477977871379e-14,
    1.3636041457690459e-14,
    4.5307339276301687e-13,
    1.2009598791424322e-13,
    -2.9076379707248684e-12,
    -2.7274182912151447e-12,
    1.7714363309551116e-11,
    3.4727332121065047e-11,
    -9.055129979174126e-11,
    -3.563234152181849e-10,
    2.1085999613035256e-10,
    3.0177804921649453e-09,
    3.2497465163316973e-09,
    -1.8315616800990142e-08,
    -6.351773489399193e-08,
    1.4198642359075642e-08,
    5.912136952911095e-07,
    1.4835661133546716e-06,
    -1.0660138983310546e-06,
    -1.8007447144659883e-05,
    -5.591309264231487e-05,
    -3.939363145478733e-05,
    0.0004398070159869397,
    0.002705405633073835,
    0.01004818624278346,
    0.029202916471241864,
    0.07182361779074323,
    0.15504263802479484,
    0.2998943799615005,
    0.5266528988277086,
    0.8472174576593815,
    1.256381567576513,
    1.7253830848179779,
    2.201513794878312,
    2.6160541527618606,
    2.8996245093897053,
];

#[inline]
fn faddeeva_ovre(z: C64) -> C64 {
    if z.re * z.re + z.im * z.im >= 100.0 {
        let mut t = z - C64::real(3.0) / z;
        t = z - C64::real(2.5) / t;
        t = z - C64::real(2.0) / t;
        t = z - C64::real(1.5) / t;
        t = z - C64::real(1.0) / t;
        t = z - C64::real(0.5) / t;
        const INV_ROT_PI: f64 = 0.5641895835477563;
        return C64::new(0.0, INV_ROT_PI) / t;
    }
    let inv_rot_pi = 1.0 / PI.sqrt();
    let iz = C64::I * z;
    let namnare = C64::real(WEIDEMAN_L) - iz;
    let kvot = (C64::real(WEIDEMAN_L) + iz) / namnare;
    let kvot2 = kvot * kvot;
    let mut p_even = C64::real(WEIDEMAN_KOEFF[0]);
    let mut p_odd = C64::real(WEIDEMAN_KOEFF[1]);
    let mut idx = 2;
    while idx < 40 {
        p_even = p_even * kvot2 + WEIDEMAN_KOEFF[idx];
        p_odd = p_odd * kvot2 + WEIDEMAN_KOEFF[idx + 1];
        idx += 2;
    }
    let p = p_even * kvot + p_odd;
    2.0 * p / (namnare * namnare) + inv_rot_pi / namnare
}

/// Faddeevafunktionen `w(z) = exp(-z^2) * erfc(-i*z)` enligt 40-terms Weideman (1994).
#[inline]
pub fn faddeeva_40(z: C64) -> C64 {
    if z.im >= 0.0 {
        faddeeva_ovre(z)
    } else {
        let w = faddeeva_ovre(-z);
        if z.re * z.re - z.im * z.im > 42.0 {
            -w
        } else {
            2.0 * (-(z * z)).exp() - w
        }
    }
}

/// IEC 61260-1 exakta tersbandsmittfrekvenser `1000 * 10^(x/10)`, x = -16..10.
pub fn exakta_mittfrekvenser_hz() -> [f64; ANTAL_BAND] {
    static TAB: std::sync::OnceLock<[f64; ANTAL_BAND]> = std::sync::OnceLock::new();
    *TAB.get_or_init(|| {
        let mut ut = [0.0; ANTAL_BAND];
        for (b, v) in ut.iter_mut().enumerate() {
            let x = (b as i32) - 16;
            *v = 1000.0 * 10.0_f64.powf((x as f64) / 10.0);
        }
        ut
    })
}

pub fn delfrekvenser_hz_7() -> [[f64; 7]; ANTAL_BAND] {
    static TAB: std::sync::OnceLock<[[f64; 7]; ANTAL_BAND]> = std::sync::OnceLock::new();
    *TAB.get_or_init(|| {
        let mitt = exakta_mittfrekvenser_hz();
        let mut ut = [[0.0; 7]; ANTAL_BAND];
        for b in 0..ANTAL_BAND {
            for j in 0..7 {
                let exp = ((j as f64 + 0.5) / 7.0 - 0.5) / 10.0;
                ut[b][j] = mitt[b] * 10.0_f64.powf(exp);
            }
        }
        ut
    })
}

fn baslinje_ljudhastighet_m_s(temperatur_c: f64) -> Result<f64, String> {
    let t_k = temperatur_c + 273.15;
    if !t_k.is_finite() || t_k <= 0.0 {
        return Err("Temperaturen ligger under absoluta nollpunkten.".to_string());
    }
    Ok(343.2 * (t_k / 293.15).sqrt())
}

fn baslinje_luftabsorption_db_per_m(
    frekvens_hz: f64,
    temperatur_c: f64,
    relativ_fuktighet_procent: f64,
    lufttryck_kpa: f64,
) -> Result<f64, String> {
    let t_k = temperatur_c + 273.15;
    if !t_k.is_finite() || t_k <= 0.0 {
        return Err("Temperaturen ska vara ändlig och över absoluta nollpunkten.".to_string());
    }
    if !lufttryck_kpa.is_finite() || lufttryck_kpa <= 0.0 {
        return Err("Lufttrycket ska vara större än 0 kPa.".to_string());
    }
    if !(0.0..=100.0).contains(&relativ_fuktighet_procent) {
        return Err("Relativ fuktighet ska ligga i 0–100 %.".to_string());
    }
    if frekvens_hz < 0.0 {
        return Err("Frekvensen får inte vara negativ.".to_string());
    }
    let tryck_rel = lufttryck_kpa / 101.325;
    let temp_rel = t_k / 293.15;
    let exp_sat = -6.8346 * (273.16 / t_k).powf(1.261) + 4.6151;
    let h = relativ_fuktighet_procent * 10.0_f64.powf(exp_sat) / tryck_rel;
    let f_ro = tryck_rel * (24.0 + 4.04e4 * h * (0.02 + h) / (0.391 + h));
    let f_rn = tryck_rel
        * temp_rel.powf(-0.5)
        * (9.0 + 280.0 * h * (-4.170 * (temp_rel.powf(-1.0 / 3.0) - 1.0)).exp());
    let f2 = frekvens_hz * frekvens_hz;
    let klassisk = 1.84e-11 / tryck_rel * temp_rel.sqrt();
    let syre = 0.01275 * (-2239.1 / t_k).exp() / (f_ro + f2 / f_ro);
    let kvave = 0.1068 * (-3352.0 / t_k).exp() / (f_rn + f2 / f_rn);
    Ok(8.686 * f2 * (klassisk + temp_rel.powf(-2.5) * (syre + kvave)))
}

fn delany_bazley_admittans(frekvens_hz: f64, sigma: f64) -> Result<C64, String> {
    if frekvens_hz <= 0.0 {
        return Err("Frekvensen ska vara större än 0 Hz.".to_string());
    }
    if sigma.is_nan() || sigma <= 0.0 {
        return Err("Flödesresistiviteten ska vara större än 0 (inf = hård).".to_string());
    }
    let kvot = frekvens_hz / sigma;
    if kvot == 0.0 {
        return Ok(C64::ZERO);
    }
    let z = C64::new(1.0 + 9.08 * kvot.powf(-0.75), 11.9 * kvot.powf(-0.73));
    Ok(1.0 / z)
}

fn baslinje_sfarisk_reflektion(k: f64, r2: f64, cos_theta: f64, beta: C64) -> C64 {
    let namnare = cos_theta + beta;
    let rp = if namnare.re == 0.0 && namnare.im == 0.0 {
        C64::ONE
    } else {
        (cos_theta - beta) / namnare
    };
    let w = C64::new(0.5, 0.5) * (k * r2).sqrt() * (cos_theta + beta);
    let f_w = 1.0 + C64::I * PI.sqrt() * w * faddeeva_40(w);
    rp + (1.0 - rp) * f_w
}

fn minsta_kvadrat_linje(x: &[f64], z: &[f64]) -> (f64, f64) {
    let langd = x[x.len() - 1] - x[0];
    let mut m_z = 0.0;
    let mut m_xz = 0.0;
    for i in 0..x.len() - 1 {
        let dx = x[i + 1] - x[i];
        let z0 = z[i];
        let z1 = z[i + 1];
        m_z += dx * (z0 + z1) / 2.0;
        m_xz += dx * (x[i] * (2.0 * z0 + z1) + x[i + 1] * (z0 + 2.0 * z1)) / 6.0;
    }
    let x_medel = x[0] + langd / 2.0;
    let z_medel = m_z / langd;
    let varians_x = langd * langd / 12.0;
    let kovarians = m_xz / langd - x_medel * z_medel;
    let b = kovarians / varians_x;
    let a = z_medel - b * x_medel;
    (a, b)
}

fn gangvagsskillnad_dominerande_kant(
    x: &[f64],
    z: &[f64],
    z_s: f64,
    z_r: f64,
    r1_m: f64,
) -> Option<f64> {
    let n = x.len();
    if n < 3 {
        return None;
    }
    let x_r = x[n - 1];
    let mut max_delta: Option<f64> = None;
    for i in 1..n - 1 {
        let xi = x[i];
        let zi = z[i];
        let sikt = z_s + (z_r - z_s) * xi / x_r;
        if zi > sikt {
            let delta = xi.hypot(zi - z_s) + (x_r - xi).hypot(z_r - zi) - r1_m;
            max_delta = Some(match max_delta {
                None => delta,
                Some(prev) => prev.max(delta),
            });
        }
    }
    max_delta.map(|d| d.max(0.0))
}

/// Exakt motsvarighet till `buller.akustik.BaslinjeKarna(antal_delfrekvenser=7).overforing_db`.
pub fn baslinje_overforing_db(
    profil: &TerrangprofilData,
    vader: &Vader,
) -> Result<[f64; ANTAL_BAND], String> {
    let c_m_s = baslinje_ljudhastighet_m_s(vader.temperatur_c)?;
    let mitt_hz = exakta_mittfrekvenser_hz();
    let mut alpha = [0.0; ANTAL_BAND];
    for b in 0..ANTAL_BAND {
        alpha[b] = baslinje_luftabsorption_db_per_m(
            mitt_hz[b],
            vader.temperatur_c,
            vader.relativ_fuktighet_procent,
            vader.lufttryck_kpa,
        )?;
    }
    baslinje_overforing_db_med_alpha(profil, vader, c_m_s, &mitt_hz, &alpha)
}

pub fn baslinje_overforing_db_med_alpha(
    profil: &TerrangprofilData,
    _vader: &Vader,
    c_m_s: f64,
    mitt_hz: &[f64; ANTAL_BAND],
    alpha_luft: &[f64; ANTAL_BAND],
) -> Result<[f64; ANTAL_BAND], String> {
    for &s in &profil.flodesresistivitet_knsm4 {
        if s.is_nan() || s <= 0.0 {
            return Err("Flödesresistiviteten ska vara större än 0 i alla segment.".to_string());
        }
    }

    let x = &profil.x_m;
    let z = &profil.z_m;
    let n = x.len();
    let z_s = z[0] + profil.kalla_hojd_m;
    let x_r = x[n - 1];
    let z_r = z[n - 1] + profil.mottagare_hojd_m;
    let r1_m = x_r.hypot(z_r - z_s);
    let spridning_db = -10.0 * (4.0 * PI * r1_m * r1_m).log10();

    let mut ut = [0.0; ANTAL_BAND];
    if let Some(delta_m) = gangvagsskillnad_dominerande_kant(x, z, z_s, z_r, r1_m) {
        for b in 0..ANTAL_BAND {
            let alfa = alpha_luft[b];
            let fresneltal = 2.0 * delta_m * mitt_hz[b] / c_m_s;
            let x_ka = (2.0 * PI * fresneltal).sqrt();
            let kvot = if x_ka < 1.0e-8 {
                1.0
            } else {
                x_ka / x_ka.tanh()
            };
            let skarm_db = (5.0 + 20.0 * kvot.log10()).min(24.0);
            let luft_db = alfa * (r1_m + delta_m);
            ut[b] = spridning_db - skarm_db - luft_db;
        }
        return Ok(ut);
    }

    // Oskärmad markeffekt
    let (a, b_lin) = minsta_kvadrat_linje(x, z);
    let cos_fi = 1.0 / (1.0 + b_lin * b_lin).sqrt();
    let mut h_s = (z_s - a) * cos_fi;
    let mut h_r = (z_r - (a + b_lin * x_r)) * cos_fi;
    let t_s = b_lin * (z_s - a) * cos_fi;
    let t_r = (x_r + b_lin * (z_r - a)) * cos_fi;
    if h_s < 0.0 || h_r < 0.0 {
        h_s = h_s.max(0.0);
        h_r = h_r.max(0.0);
    }
    let d_m = t_r - t_s;
    let r1 = d_m.hypot(h_s - h_r);
    let r2 = d_m.hypot(h_s + h_r);
    if r2 <= 0.0 {
        return Err("Källa och mottagare sammanfaller på det ekvivalenta planet.".to_string());
    }
    let cos_theta = (h_s + h_r) / r2;
    let andel = if h_s + h_r > 0.0 {
        h_s / (h_s + h_r)
    } else {
        0.5
    };
    let x_spegel = (t_s + andel * d_m) * cos_fi;
    // searchsorted(x, x_spegel, side="right") - 1, clipped to [0, n - 2]
    let pos = x.partition_point(|&xi| xi <= x_spegel);
    let seg = if pos == 0 { 0 } else { (pos - 1).min(n - 2) };
    let sigma = profil.flodesresistivitet_knsm4[seg];

    let del_hz = delfrekvenser_hz_7();
    for b in 0..ANTAL_BAND {
        let alfa = alpha_luft[b];
        let mut summa_faktor = 0.0;
        for j in 0..7 {
            let f = del_hz[b][j];
            let k = 2.0 * PI * f / c_m_s;
            let beta = delany_bazley_admittans(f, sigma)?;
            let q = baslinje_sfarisk_reflektion(k, r2, cos_theta, beta);
            let falt = 1.0 + q * (r1 / r2) * (C64::I * k * (r2 - r1)).exp();
            let faktor = falt.abs2().min(4.0);
            summa_faktor += faktor;
        }
        let medel = (summa_faktor / 7.0).max(1.0e-12);
        let mark_db = 10.0 * medel.log10();
        let luft_db = alfa * r1_m;
        ut[b] = spridning_db + mark_db - luft_db;
    }
    Ok(ut)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn faddeeva_ref(z: C64) -> C64 {
        let eval_ovre = |w: C64| -> C64 {
            let inv_rot_pi = 1.0 / PI.sqrt();
            let iz = C64::I * w;
            let namnare = C64::real(WEIDEMAN_L) - iz;
            let kvot = (C64::real(WEIDEMAN_L) + iz) / namnare;
            let mut p = C64::real(WEIDEMAN_KOEFF[0]);
            for &k in &WEIDEMAN_KOEFF[1..] {
                p = p * kvot + k;
            }
            2.0 * p / (namnare * namnare) + inv_rot_pi / namnare
        };
        if z.im >= 0.0 {
            eval_ovre(z)
        } else {
            2.0 * (-(z * z)).exp() - eval_ovre(-z)
        }
    }

    #[test]
    fn faddeeva_40_snabb_matchar_referens() {
        let punkter = [
            C64::new(0.1, 0.2),
            C64::new(-2.5, 1.3),
            C64::new(5.0, 0.0),
            C64::new(10.0, 0.0),
            C64::new(10.0, 0.05),
            C64::new(-8.0, 6.0),
            C64::new(12.0, 12.0),
            C64::new(8.0, -1.0),
            C64::new(3.0, -4.0),
            C64::new(0.0, 15.0),
        ];
        for &z in &punkter {
            let ref_v = faddeeva_ref(z);
            let fast_v = faddeeva_40(z);
            assert!(
                (ref_v - fast_v).abs() < 1.0e-12,
                "faddeeva mismatch vid {z:?}: ref={ref_v:?} fast={fast_v:?}"
            );
        }
    }
}
