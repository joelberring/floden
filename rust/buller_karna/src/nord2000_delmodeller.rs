// Copyright (C) Floden-projektet. Licens: GPL-3.0-or-later.
//! Nord2000 delmodell 1–7, sammansättning och `_Nord2000ForenkladKarna` med `BaslinjeKarna`-reserv.

use crate::akustik::{baslinje_overforing_db, ANTAL_BAND};
use crate::binar_io::{TerrangprofilData, Vader};
use crate::komplex::C64;
use crate::nord2000_kildiff::{
    delkilar, Kil, KilPrep, KilPrepD, TvaKanter, Viktigast, FAKTOR_TJOCK_SKARM, FAKTOR_TVA_KILAR,
};
use crate::nord2000_prim::{
    andel, calc_fzd_cos, fasdifferensfrekvenser_par_hz, inkoherent_reflektion, klippt_fresnelzon,
    koherens_bandmedelvarde, koherens_markrahet_sin, koherens_turbulens, langd, ljudhastighet_m_s,
    markimpedans, mittfrekvenser_hz, normlinje,
    rentonsdampning_db_per_m, sfarisk_reflektion_snabb, sfarisk_spridning_db, stralar_plan_mark,
    transversell_separation_m, FresnelMarkGeom, StralarPlanMark, MINSTA_HOJD_M,
    STORSTA_A0_BANDFORMEL_DB,
};
use crate::nord2000_terrang::{
    ekvivalent_plan_mark, forenkla_terrang_tc101327_in_buf, geometri_over_plan_mark,
    planhetsparameter_rf, terranggeometri_in_buf, tolka_terrang_homogen, valj_skarmkanter,
    vertikalt_avstand_m, Skarmform, TerrangScratch, Terranggeometri, Terrangtolkning,
};
use std::f64::consts::PI;

const PLAN_TOLERANS_M: f64 = 1.0e-6;
const F_LAMBDA_DELMODELL2: f64 = 0.25;
const F_LAMBDA_DELMODELL3: f64 = 1.0 / 16.0;
const RELATIV_TOLERANS_D3: f64 = 1.0e-9;
const F_LAMBDA_ANDEL_SKARM: f64 = 1.0 / 16.0;
const HMAX_ANDEL_AV_AVSTAND: f64 = 0.0005;
const HMAX_STORSTA_M: f64 = 0.2;
const EKVIVALENT_REFLEKTION_MIN: f64 = -0.369;
const F_LAMBDA_KILBEN_M: f64 = 0.17;
const R12_SMAL: f64 = 0.2;
const R12_BRED: f64 = 0.8;
const Q_HARD: f64 = 1.0;
const FAKTOR_HARD_MITTYTA: f64 = 0.5;
const VIKTEXPONENT_WQ: i32 = 3;

const TABELL_R2_KVOT: [f64; 10] = [10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0];
const TABELL_HE_KVOT: [f64; 8] = [5.0, 10.0, 15.0, 20.0, 25.0, 30.0, 35.0, 40.0];

const LWS0_DB: [[f64; 10]; 8] = [
    [-41.6, -33.9, -30.2, -27.9, -26.2, -24.9, -23.9, -23.1, -22.4, -21.8],
    [-49.9, -44.0, -39.5, -36.7, -34.7, -33.1, -31.8, -30.9, -30.1, -29.3],
    [-52.1, -48.9, -45.8, -42.9, -40.7, -39.1, -37.7, -36.6, -35.5, -34.7],
    [-53.8, -51.0, -48.8, -46.8, -45.0, -43.5, -42.1, -40.9, -39.9, -39.1],
    [-55.4, -52.4, -50.4, -48.8, -47.5, -46.2, -45.1, -44.0, -43.1, -42.2],
    [-57.0, -53.8, -51.5, -50.6, -48.9, -47.8, -46.8, -45.9, -45.2, -44.4],
    [-58.6, -55.1, -52.7, -51.1, -49.8, -48.8, -47.9, -47.1, -46.4, -45.7],
    [-59.9, -56.5, -53.9, -52.1, -50.7, -49.6, -48.7, -48.0, -47.3, -46.6],
];

const LTS0_DB: [[f64; 10]; 8] = [
    [-44.0, -39.1, -36.0, -34.0, -32.5, -31.3, -30.4, -29.6, -28.9, -28.3],
    [-47.4, -44.7, -42.4, -40.5, -39.1, -37.9, -36.9, -36.0, -35.3, -34.7],
    [-48.9, -46.7, -45.1, -43.6, -42.4, -41.4, -40.5, -39.7, -39.0, -38.4],
    [-50.2, -48.0, -46.4, -45.2, -44.1, -43.2, -42.4, -41.7, -41.1, -40.5],
    [-51.4, -49.0, -47.4, -46.2, -45.2, -44.3, -43.6, -42.9, -42.3, -41.8],
    [-52.5, -50.0, -48.3, -47.0, -46.0, -45.1, -44.4, -43.7, -43.2, -42.6],
    [-53.6, -51.0, -49.2, -47.8, -46.7, -45.8, -45.0, -44.4, -43.8, -43.3],
    [-54.6, -52.0, -50.0, -48.5, -47.4, -46.4, -45.6, -44.9, -44.3, -43.8],
];

#[inline]
pub fn energisumma_db(niva1_db: f64, niva2_db: f64) -> f64 {
    if niva1_db == f64::NEG_INFINITY && niva2_db == f64::NEG_INFINITY {
        return f64::NEG_INFINITY;
    }
    let storst = niva1_db.max(niva2_db);
    let minst = niva1_db.min(niva2_db);
    storst + 10.0 * (1.0 + (0.1 * std::f64::consts::LN_10 * (minst - storst)).exp()).log10()
}

/// Forberaknad vader- och impedanscache for snabb, allokeringsfri bandberakning.
#[derive(Debug, Clone)]
pub struct VaderCache {
    pub frekvenser: [f64; ANTAL_BAND],
    pub c_m_s: f64,
    pub alpha_luft: [f64; ANTAL_BAND],
    pub delta_sat: [f64; ANTAL_BAND],
    pub delta_asympt: [f64; ANTAL_BAND],
    pub ka_k: [f64; ANTAL_BAND],
    pub f_lambda_skarm: [f64; ANTAL_BAND],
    pub no_turb: bool,
}

impl VaderCache {
    pub fn ny(vader: &Vader) -> Result<Self, String> {
        vader.kontrollera_homogen()?;
        let frekvenser = mittfrekvenser_hz();
        let c_m_s = ljudhastighet_m_s(vader.temperatur_c);
        let mut alpha_luft = [0.0; ANTAL_BAND];
        let mut delta_sat = [0.0; ANTAL_BAND];
        let mut delta_asympt = [0.0; ANTAL_BAND];
        let mut ka_k = [0.0; ANTAL_BAND];
        let mut f_lambda_skarm = [0.0; ANTAL_BAND];
        for b in 0..ANTAL_BAND {
            alpha_luft[b] = rentonsdampning_db_per_m(
                frekvenser[b],
                vader.temperatur_c,
                vader.relativ_fuktighet_procent,
                vader.lufttryck_kpa,
            )?;
            let f = frekvenser[b];
            delta_sat[b] = 6.3214 * c_m_s / f;
            let k = 4.0 * std::f64::consts::PI * f / c_m_s;
            ka_k[b] = k;
            delta_asympt[b] = 6.25 / k;
            f_lambda_skarm[b] = F_LAMBDA_ANDEL_SKARM * c_m_s / f;
        }
        Ok(Self {
            frekvenser,
            c_m_s,
            alpha_luft,
            delta_sat,
            delta_asympt,
            ka_k,
            f_lambda_skarm,
            no_turb: vader.cv2 == 0.0 && vader.ct2 == 0.0,
        })
    }
}

#[derive(Debug, Clone)]
struct ImpedansPost {
    sigma: f64,
    adm: [C64; ANTAL_BAND],
    inkoh: [f64; ANTAL_BAND],
}

/// Cache av `markimpedans`, `1/impedans` och `inkoherent_reflektion` per flodesresistivitet `sigma`.
#[derive(Debug, Clone)]
pub struct ImpedansCache {
    poster: Vec<ImpedansPost>,
}

impl ImpedansCache {
    pub fn ny() -> Self {
        Self {
            poster: Vec::with_capacity(16),
        }
    }

    #[inline]
    fn hamta_index(&mut self, frekvenser_hz: &[f64; ANTAL_BAND], sigma: f64) -> Result<usize, String> {
        if let Some(pos) = self.poster.iter().position(|p| p.sigma == sigma) {
            return Ok(pos);
        }
        let mut adm = [C64::ZERO; ANTAL_BAND];
        let mut inkoh = [0.0; ANTAL_BAND];
        for b in 0..ANTAL_BAND {
            let imp = markimpedans(frekvenser_hz[b], sigma)?;
            adm[b] = 1.0 / imp;
            inkoh[b] = inkoherent_reflektion(imp)?;
        }
        let pos = self.poster.len();
        self.poster.push(ImpedansPost { sigma, adm, inkoh });
        Ok(pos)
    }

    #[inline]
    fn hamta_valfri_index(
        &mut self,
        frekvenser_hz: &[f64; ANTAL_BAND],
        sigma: f64,
    ) -> Result<Option<usize>, String> {
        if sigma.is_infinite() && sigma > 0.0 {
            return Ok(None);
        }
        Ok(Some(self.hamta_index(frekvenser_hz, sigma)?))
    }

    #[inline]
    fn adm_alla(&mut self, frekvenser_hz: &[f64; ANTAL_BAND], sigma: f64) -> Result<&[C64; ANTAL_BAND], String> {
        let idx = self.hamta_index(frekvenser_hz, sigma)?;
        Ok(&self.poster[idx].adm)
    }
}

#[inline]
fn hash_u64s<const N: usize>(k: &[u64; N]) -> u64 {
    let mut h = 0x517cc1b727220a95_u64;
    for &v in k {
        h = (h ^ v).wrapping_mul(0x9e3779b97f4a7c15);
        h ^= h >> 30;
    }
    h
}

struct FastCache<const N: usize, V> {
    slots: Vec<(u32, u32)>,
    gen: u32,
    poster: Vec<([u64; N], V)>,
    arrs: Vec<[C64; ANTAL_BAND]>,
}

impl<const N: usize, V> FastCache<N, V> {
    fn ny(initial_cap: usize) -> Self {
        let n_slots = (initial_cap * 4).next_power_of_two().max(64);
        Self {
            slots: vec![(0, 0); n_slots],
            gen: 1,
            poster: Vec::with_capacity(initial_cap),
            arrs: vec![[C64::ZERO; ANTAL_BAND]; initial_cap],
        }
    }

    #[inline]
    fn clear(&mut self) {
        self.poster.clear();
        self.gen = self.gen.wrapping_add(1);
        if self.gen == 0 {
            self.slots.fill((0, 0));
            self.gen = 1;
        }
    }

    #[inline]
    fn find(&self, key: &[u64; N]) -> Option<usize> {
        let mask = self.slots.len() - 1;
        let mut s = (hash_u64s(key) as usize) & mask;
        loop {
            let (g, idx) = self.slots[s];
            if g != self.gen {
                return None;
            }
            let i = idx as usize;
            if self.poster[i].0 == *key {
                return Some(i);
            }
            s = (s + 1) & mask;
        }
    }

    #[inline]
    fn insert(&mut self, key: [u64; N], val: V) -> usize {
        if (self.poster.len() + 1) * 4 >= self.slots.len() * 3 {
            let new_len = self.slots.len() * 2;
            self.slots.resize(new_len, (0, 0));
            self.slots.fill((0, 0));
            self.gen = 1;
            let mask = new_len - 1;
            for (i, (k, _)) in self.poster.iter().enumerate() {
                let mut s = (hash_u64s(k) as usize) & mask;
                while self.slots[s].0 == self.gen {
                    s = (s + 1) & mask;
                }
                self.slots[s] = (self.gen, i as u32);
            }
        }
        let idx = self.poster.len();
        self.poster.push((key, val));
        if idx >= self.arrs.len() {
            self.arrs.push([C64::ZERO; ANTAL_BAND]);
        }
        let mask = self.slots.len() - 1;
        let mut s = (hash_u64s(&key) as usize) & mask;
        while self.slots[s].0 == self.gen {
            s = (s + 1) & mask;
        }
        self.slots[s] = (self.gen, idx as u32);
        idx
    }
}

struct KilDCacheEntry {
    prep: KilPrepD,
    valid_mask: u32,
}

struct KilPCacheEntry {
    prep: KilPrep,
    valid_mask: u32,
}

struct TvaCacheEntry {
    tau_tot: f64,
    skala: f64,
    i1: usize,
    i2: usize,
    valid_mask: u32,
}

#[derive(Debug, Clone, Copy)]
struct SegmentPrep {
    v: Segmentvariabler,
    fak: f64,
    rahet_m: f64,
    vinkel_1_rad: f64,
    vinkel_2_rad: f64,
    stralar: Option<StralarPlanMark>,
    gangtidsskillnad_s: f64,
    fresnel_geom: FresnelMarkGeom,
    imp_idx: Option<usize>,
    t_sep: f64,
}

struct Nord2000Buf {
    avstand: Vec<f64>,
    segment: Vec<Marksegment>,
    typer: Vec<(f64, f64)>,
    d2_effekter: Vec<[f64; ANTAL_BAND]>,
    d2_resistiviteter: Vec<f64>,
    d2_w_lag: Vec<f64>,
    d2_r_typ: Vec<f64>,
    d2_r_ii: Vec<f64>,
    d2_r_bis_v: Vec<f64>,
    d3_vikt: Vec<[f64; ANTAL_BAND]>,
    d3_effekt: Vec<[f64; ANTAL_BAND]>,
    d3_seg_v: Vec<f64>,
    d3_seg_e: Vec<f64>,
    d3_bis_effekt: Vec<((u64, u64), [f64; ANTAL_BAND])>,
    kil_langder: Vec<f64>,
    kil_skalade: Vec<f64>,
    kil_rader: Vec<(f64, f64)>,
    kil_xk: Vec<f64>,
    kil_zk: Vec<f64>,
    kil_sk: Vec<f64>,
    geom_1: Vec<SegmentPrep>,
    geom_2: Vec<SegmentPrep>,
    geom_3: Vec<SegmentPrep>,
    sidor_1: Vec<Option<Marksida>>,
    sidor_2: Vec<Option<Marksida>>,
    vb_1: Vec<f64>,
    vb_2: Vec<f64>,
    wp_1: Vec<f64>,
    wp_2: Vec<f64>,
    par_1: Vec<(Marksida, f64)>,
    par_2: Vec<(Marksida, f64)>,
    sidor6: [Vec<Option<Yta6>>; 3],
    vb6: [Vec<f64>; 3],
    wp6: [Vec<f64>; 3],
    par6: [Vec<(Yta6, f64)>; 3],
    ph6_r: [Vec<C64>; 3],
    dm6_k1_slot: Vec<(u16, u16)>,
    dm6_k2_slot: Vec<(u16, u16)>,
    dm6_gen: u16,
    kil1_cache: FastCache<4, KilDCacheEntry>,
    kil2_cache: FastCache<4, KilDCacheEntry>,
    kil4_cache: FastCache<4, KilPCacheEntry>,
    #[allow(dead_code)]
    tva_cache7: FastCache<7, TvaCacheEntry>,
    tva_cache4: FastCache<4, TvaCacheEntry>,
}

/// Per-trad arbetsbuffert for Nord2000-berakningar utan per-bana heap-allokeringar.
pub struct Nord2000Scratch {
    pub terrang: TerrangScratch,
    imp: ImpedansCache,
    buf: Nord2000Buf,
}

impl Nord2000Scratch {
    pub fn ny() -> Self {
        Self {
            terrang: TerrangScratch::ny(),
            imp: ImpedansCache::ny(),
            buf: Nord2000Buf {
                avstand: Vec::with_capacity(32),
                segment: Vec::with_capacity(32),
                typer: Vec::with_capacity(8),
                d2_effekter: Vec::with_capacity(8),
                d2_resistiviteter: Vec::with_capacity(8),
                d2_w_lag: Vec::with_capacity(8),
                d2_r_typ: Vec::with_capacity(8),
                d2_r_ii: Vec::with_capacity(8),
                d2_r_bis_v: Vec::with_capacity(8),
                d3_vikt: Vec::with_capacity(32),
                d3_effekt: Vec::with_capacity(32),
                d3_seg_v: Vec::with_capacity(32),
                d3_seg_e: Vec::with_capacity(32),
                d3_bis_effekt: Vec::with_capacity(8),
                kil_langder: Vec::with_capacity(16),
                kil_skalade: Vec::with_capacity(16),
                kil_rader: Vec::with_capacity(8),
                kil_xk: Vec::with_capacity(16),
                kil_zk: Vec::with_capacity(16),
                kil_sk: Vec::with_capacity(16),
                geom_1: Vec::with_capacity(16),
                geom_2: Vec::with_capacity(16),
                geom_3: Vec::with_capacity(16),
                sidor_1: Vec::with_capacity(16),
                sidor_2: Vec::with_capacity(16),
                vb_1: Vec::with_capacity(16),
                vb_2: Vec::with_capacity(16),
                wp_1: Vec::with_capacity(16),
                wp_2: Vec::with_capacity(16),
                par_1: Vec::with_capacity(16),
                par_2: Vec::with_capacity(16),
                sidor6: [Vec::with_capacity(8), Vec::with_capacity(8), Vec::with_capacity(8)],
                vb6: [Vec::with_capacity(8), Vec::with_capacity(8), Vec::with_capacity(8)],
                wp6: [Vec::with_capacity(8), Vec::with_capacity(8), Vec::with_capacity(8)],
                par6: [Vec::with_capacity(8), Vec::with_capacity(8), Vec::with_capacity(8)],
                ph6_r: [Vec::with_capacity(8), Vec::with_capacity(8), Vec::with_capacity(8)],
                dm6_k1_slot: vec![(0, 0); 4096],
                dm6_k2_slot: vec![(0, 0); 4096],
                dm6_gen: 1,
                kil1_cache: FastCache::ny(32),
                kil2_cache: FastCache::ny(32),
                kil4_cache: FastCache::ny(32),
                tva_cache7: FastCache::ny(64),
                tva_cache4: FastCache::ny(32),
            },
        }
    }
}

// ========================================================================= Delmodell 1 & 2

fn delmodell1_plan_mark_db(
    frekvenser_hz: &[f64; ANTAL_BAND],
    avstand_m: f64,
    kallhojd_m: f64,
    mottagarhojd_m: f64,
    sigma: f64,
    rahet_m: f64,
    vader: &Vader,
    c_m_s: f64,
    imp: &mut ImpedansCache,
    band_mask: u32,
) -> Result<[f64; ANTAL_BAND], String> {
    if avstand_m <= 0.0 {
        return Err("Avståndet längs marken ska vara större än 0.".to_string());
    }
    if rahet_m < 0.0 {
        return Err("Markens råhet får inte vara negativ.".to_string());
    }
    let h_s = kallhojd_m.max(MINSTA_HOJD_M);
    let h_r = mottagarhojd_m.max(MINSTA_HOJD_M);
    let stralar = stralar_plan_mark(avstand_m, h_s, h_r, c_m_s)?;
    let kvot = stralar.r1_m / stralar.r2_m;
    let dtau = stralar.gangtidsskillnad_s();
    let sep = transversell_separation_m(h_s, h_r);
    let imp_idx = imp.hamta_index(frekvenser_hz, sigma)?;
    let adm_arr = &imp.poster[imp_idx].adm;
    let r_i_arr = &imp.poster[imp_idx].inkoh;
    let no_turb = vader.cv2 == 0.0 && vader.ct2 == 0.0;
    let mut ut = [0.0; ANTAL_BAND];
    for b in 0..ANTAL_BAND {
        if (band_mask & (1 << b)) == 0 {
            continue;
        }
        let f = frekvenser_hz[b];
        let omega = 2.0 * PI * f;
        let q = sfarisk_reflektion_snabb(omega, stralar.tau2_s, stralar.sin_strykvinkel, adm_arr[b]);
        let kt = if no_turb {
            1.0
        } else {
            koherens_turbulens(
                f,
                vader.cv2,
                vader.ct2,
                vader.temperatur_c,
                c_m_s,
                sep,
                avstand_m,
            )
        };
        let kr = if rahet_m == 0.0 {
            1.0
        } else {
            koherens_markrahet_sin(omega / c_m_s, stralar.sin_strykvinkel, rahet_m)
        };
        let koherens = koherens_bandmedelvarde(f, dtau) * kt * kr;
        let (s, c) = (omega * dtau).sin_cos();
        let fas = C64::new(c, s);
        let koherent = (1.0 + koherens * kvot * fas * q).abs2();
        let r_i = r_i_arr[b];
        let inkoherent = (1.0 - koherens * koherens) * (kvot * r_i).powi(2);
        ut[b] = 10.0 * (koherent + inkoherent).log10();
    }
    Ok(ut)
}

#[derive(Debug, Clone, Copy)]
struct Marksegment {
    d_start_m: f64,
    d_slut_m: f64,
    sigma: f64,
    rahet_m: f64,
}

fn marktyper_in_buf(segment: &[Marksegment], typer: &mut Vec<(f64, f64)>) {
    typer.clear();
    for s in segment {
        let t = (s.sigma, s.rahet_m);
        if !typer.contains(&t) {
            typer.push(t);
        }
    }
}

#[inline]
fn r_bis(r: f64) -> f64 {
    8.78 * r.powi(5) - 21.95 * r.powi(4) + 21.76 * r.powi(3) - 10.69 * r * r + 3.1 * r
}

#[inline]
fn r_h(tan_psi: f64) -> f64 {
    if tan_psi >= 0.04 {
        1.0
    } else if tan_psi > 0.005 {
        (200.0 * tan_psi).log10() / 8.0_f64.log10()
    } else {
        0.0
    }
}

fn delmodell2_blandad_mark_db(
    frekvenser_hz: &[f64; ANTAL_BAND],
    avstand_m: f64,
    kallhojd_m: f64,
    mottagarhojd_m: f64,
    segment: &[Marksegment],
    typer: &[(f64, f64)],
    vader: &Vader,
    c_m_s: f64,
    imp: &mut ImpedansCache,
    buf: &mut Nord2000Buf,
    band_mask: u32,
) -> Result<[f64; ANTAL_BAND], String> {
    if segment.is_empty() {
        return Err("Delmodell 2 kräver minst ett marksegment.".to_string());
    }
    let h_s = kallhojd_m.max(MINSTA_HOJD_M);
    let h_r = mottagarhojd_m.max(MINSTA_HOJD_M);
    buf.d2_effekter.clear();
    let mut minsta_sigma = f64::INFINITY;
    for &(sigma, rahet) in typer {
        buf.d2_effekter.push(delmodell1_plan_mark_db(
            frekvenser_hz,
            avstand_m,
            h_s,
            h_r,
            sigma,
            rahet,
            vader,
            c_m_s,
            imp,
            band_mask,
        )?);
        if sigma < minsta_sigma {
            minsta_sigma = sigma;
        }
    }

    let admittanser = imp.adm_alla(frekvenser_hz, minsta_sigma)?;
    let tan_psi = (h_s + h_r) / avstand_m;
    let h_min = h_s.min(h_r).max(0.01);
    let alfa_l = PI - (1.9483 * h_min.ln() + 18.052) * tan_psi;
    let (mut f_l, f_h) = fasdifferensfrekvenser_par_hz(
        frekvenser_hz,
        avstand_m,
        h_s,
        h_r,
        admittanser,
        c_m_s,
        alfa_l,
        PI,
    )?;
    if f_l > 0.8 * f_h {
        f_l = 0.8 * f_h;
    }

    buf.d2_resistiviteter.clear();
    for t in typer {
        buf.d2_resistiviteter.push(t.0);
    }
    buf.d2_resistiviteter.sort_by(|a, b| a.total_cmp(b));
    buf.d2_resistiviteter.dedup();
    let n_res = buf.d2_resistiviteter.len();

    let n_typer = typer.len();
    let mut seg_typ_stack = [0_usize; 32];
    let mut seg_typ_heap = Vec::new();
    let seg_typ_idx: &mut [usize] = if segment.len() <= 32 {
        &mut seg_typ_stack[..segment.len()]
    } else {
        seg_typ_heap.resize(segment.len(), 0);
        &mut seg_typ_heap
    };
    for (si, s) in segment.iter().enumerate() {
        seg_typ_idx[si] = typer
            .iter()
            .position(|&t| t == (s.sigma, s.rahet_m))
            .expect("typ finns");
    }
    let mut typ_res_stack = [0_usize; 16];
    let mut typ_res_heap = Vec::new();
    let typ_res_idx: &mut [usize] = if n_typer <= 16 {
        &mut typ_res_stack[..n_typer]
    } else {
        typ_res_heap.resize(n_typer, 0);
        &mut typ_res_heap
    };
    for (k, t) in typer.iter().enumerate() {
        typ_res_idx[k] = buf
            .d2_resistiviteter
            .iter()
            .position(|&s| s == t.0)
            .expect("sig");
    }

    let r_h_val = r_h(tan_psi);
    let fresnel_geom = FresnelMarkGeom::ny(avstand_m, h_s, h_r)?;
    static F_LOG10: std::sync::OnceLock<[f64; ANTAL_BAND]> = std::sync::OnceLock::new();
    let f_log10 = F_LOG10.get_or_init(|| {
        let mut arr = [0.0_f64; ANTAL_BAND];
        let freqs = mittfrekvenser_hz();
        for b in 0..ANTAL_BAND {
            arr[b] = freqs[b].log10();
        }
        arr
    });
    let mut ut = [0.0; ANTAL_BAND];
    let f_h_log = f_h.log10();
    let f_l_log = if f_l > 0.0 { f_l.log10() } else { 0.0 };
    let inv_f_hl_span = if f_l > 0.0 && f_h > f_l {
        1.0 / (f_h_log - f_l_log)
    } else {
        0.0
    };

    for b in 0..ANTAL_BAND {
        if (band_mask & (1 << b)) == 0 {
            continue;
        }
        let f = frekvenser_hz[b];
        let f_lambda = F_LAMBDA_DELMODELL2 * c_m_s / f;
        let zon = klippt_fresnelzon(fresnel_geom.fresnelzon(f_lambda)?, avstand_m);
        buf.d2_w_lag.clear();
        buf.d2_w_lag.resize(n_typer, 0.0);
        buf.d2_r_typ.clear();
        buf.d2_r_typ.resize(n_typer, 0.0);
        for (si, s) in segment.iter().enumerate() {
            if s.d_slut_m <= s.d_start_m {
                continue;
            }
            let nr = seg_typ_idx[si];
            buf.d2_w_lag[nr] += andel(s.d_start_m, s.d_slut_m, zon.d1_fz_m, zon.d2_fz_m);
            buf.d2_r_typ[nr] += 0.5
                * (andel(s.d_start_m, s.d_slut_m, zon.d1_fz_m, zon.d_refl_m)
                    + andel(s.d_start_m, s.d_slut_m, zon.d_refl_m, zon.d2_fz_m));
        }
        buf.d2_r_ii.clear();
        buf.d2_r_ii.resize(n_res, 0.0);
        for k in 0..n_typer {
            buf.d2_r_ii[typ_res_idx[k]] += buf.d2_r_typ[k];
        }
        buf.d2_r_bis_v.clear();
        let mut summa_r_bis = 0.0;
        for &r in &buf.d2_r_ii {
            let rb = r_bis(r);
            buf.d2_r_bis_v.push(rb);
            summa_r_bis += rb;
        }

        let andel_f = if f > f_l && f < f_h && f_l > 0.0 {
            (f_h_log - f_log10[b]) * inv_f_hl_span
        } else {
            0.0
        };
        let mut band_sum = 0.0;
        for k in 0..n_typer {
            let sig_idx = typ_res_idx[k];
            let r_ii_val = buf.d2_r_ii[sig_idx];
            let r_prim = if r_ii_val > 0.0 && summa_r_bis > 0.0 {
                buf.d2_r_bis_v[sig_idx] / summa_r_bis * buf.d2_r_typ[k] / r_ii_val
            } else {
                0.0
            };
            let w_hog = (buf.d2_r_typ[k] - r_prim) * r_h_val + r_prim;
            let vikt = if f <= f_l {
                buf.d2_w_lag[k]
            } else if f >= f_h || f_l <= 0.0 {
                w_hog
            } else {
                andel_f * (buf.d2_w_lag[k] - w_hog) + w_hog
            };
            band_sum += vikt * buf.d2_effekter[k][b];
        }
        ut[b] = band_sum;
    }
    Ok(ut)
}

// ========================================================================= Delmodell 3

#[derive(Debug, Clone, Copy)]
struct Segmentvariabler {
    d_m: f64,
    h_s_m: f64,
    h_r_m: f64,
    d1_m: f64,
    d2_m: f64,
}

#[inline]
fn teckensatt_avstand(avstand_kalla_m: f64, avstand_mottagare_m: f64, d_m: f64) -> f64 {
    if avstand_kalla_m < avstand_mottagare_m && avstand_mottagare_m > d_m {
        -avstand_kalla_m
    } else {
        avstand_kalla_m
    }
}

fn segmentvariabler(
    x_s_m: f64,
    z_s_m: f64,
    x_r_m: f64,
    z_r_m: f64,
    x1_m: f64,
    z1_m: f64,
    x2_m: f64,
    z2_m: f64,
) -> Result<Segmentvariabler, String> {
    if !(x2_m > x1_m) {
        return Err("SegmentVariables kräver x2 > x1.".to_string());
    }
    let (xs0, zs0, h_s) = normlinje(x1_m, z1_m, x2_m, z2_m, x_s_m, z_s_m)?;
    let (xr0, zr0, h_r) = normlinje(x1_m, z1_m, x2_m, z2_m, x_r_m, z_r_m)?;
    let d = langd(xs0, zs0, xr0, zr0);
    let d1 = teckensatt_avstand(langd(xs0, zs0, x1_m, z1_m), langd(xr0, zr0, x1_m, z1_m), d);
    let d2 = teckensatt_avstand(langd(xs0, zs0, x2_m, z2_m), langd(xr0, zr0, x2_m, z2_m), d);
    Ok(Segmentvariabler {
        d_m: d,
        h_s_m: h_s,
        h_r_m: h_r,
        d1_m: d1,
        d2_m: d2,
    })
}

fn minsta_konkava_hojd_m(
    motstaende_hojd_m: f64,
    d1_m: f64,
    d_m: f64,
    f_lambda_m: f64,
) -> Result<f64, String> {
    if !(motstaende_hojd_m >= 0.0 && d_m > 0.0 && f_lambda_m > 0.0) {
        return Err("MinConcaveHeight kräver höjd >= 0 samt d, F*λ > 0.".to_string());
    }
    let h_r = motstaende_hojd_m;
    let d2 = d_m - d1_m;
    let rot = (h_r * h_r + d2 * d2).sqrt();
    if rot - h_r <= f_lambda_m {
        return Ok(f64::INFINITY);
    }
    let x1 = (rot - f_lambda_m).powi(2);
    let x2 = h_r * h_r + d_m * d_m - d1_m * d1_m - x1;
    let a = 4.0 * h_r * h_r - 4.0 * x1;
    let b = 4.0 * h_r * x2;
    let c = x2 * x2 - 4.0 * d1_m * d1_m * x1;
    let diskriminant = b * b - 4.0 * a * c;
    let hojd = if diskriminant >= 0.0 {
        (-b - diskriminant.sqrt()) / (2.0 * a)
    } else {
        f64::NAN
    };
    if hojd >= 0.0 {
        let h_a = if d1_m.abs().max(hojd) < 1e100 { (d1_m * d1_m + hojd * hojd).sqrt() } else { d1_m.hypot(hojd) };
        let h_hr = hojd + h_r;
        let h_c = if d_m.abs().max(h_hr.abs()) < 1e100 { (d_m * d_m + h_hr * h_hr).sqrt() } else { d_m.hypot(h_hr) };
        let avvikelse = h_a + rot - h_c - f_lambda_m;
        let skala = f_lambda_m.max(1.0e-6 * (d1_m.abs() + d_m + hojd + h_r));
        if avvikelse.abs() <= 1.0e-6 * skala {
            return Ok(hojd);
        }
    }
    if d1_m < 0.0 || d1_m > d_m {
        return Ok(0.0);
    }
    Err("MinConcaveHeight saknar giltig lösning (ekv. 375).".to_string())
}

#[inline]
fn relativ_hojd(hojd_over_segment_m: f64, minsta_konkava_m: f64) -> f64 {
    if hojd_over_segment_m <= 0.0 {
        0.0
    } else if hojd_over_segment_m >= minsta_konkava_m * (1.0 - RELATIV_TOLERANS_D3) {
        1.0
    } else {
        hojd_over_segment_m / minsta_konkava_m
    }
}

fn kilkryss(
    x1: f64,
    z1: f64,
    x2: f64,
    z2: f64,
    x3: f64,
    z3: f64,
    x4: f64,
    z4: f64,
) -> Result<(f64, f64), String> {
    if !(x1 < x2 && x2 <= x3 && x3 < x4) {
        return Err("WedgeCross kräver x1 < x2 <= x3 < x4.".to_string());
    }
    let d = (x2 - x1) * (z4 - z3) - (x4 - x3) * (z2 - z1);
    if d == 0.0 {
        return Err("WedgeCross: segmenten är parallella och bildar ingen kil.".to_string());
    }
    let s = ((x4 - x1) * (z4 - z3) - (x4 - x3) * (z4 - z1)) / d;
    let t = ((x2 - x1) * (z4 - z1) - (x4 - x1) * (z2 - z1)) / d;
    if s >= 1.0 && t >= 1.0 {
        Ok((x1 + (x2 - x1) * s, z1 + (z2 - z1) * s))
    } else if t < 1.0 {
        Ok((x3, z3))
    } else {
        Ok((x2, z2))
    }
}

fn sekundart_segment(
    geo: &Terranggeometri,
    index: usize,
    mot_kallan: bool,
) -> Result<usize, String> {
    let antal = geo.x_m.len() - 1;
    if mot_kallan {
        let (x, z) = (geo.x_s_m, geo.z_s_m);
        let referens =
            vertikalt_avstand_m(geo.x_m[0], geo.z_m[0], geo.x_m[1], geo.z_m[1], x, z)?;
        for j in (0..index).rev() {
            let hojd =
                vertikalt_avstand_m(geo.x_m[j], geo.z_m[j], geo.x_m[j + 1], geo.z_m[j + 1], x, z)?;
            if hojd >= referens * (1.0 - RELATIV_TOLERANS_D3) {
                return Ok(j);
            }
        }
    } else {
        let (x, z) = (geo.x_r_m, geo.z_r_m);
        let s = antal - 1;
        let referens =
            vertikalt_avstand_m(geo.x_m[s], geo.z_m[s], geo.x_m[s + 1], geo.z_m[s + 1], x, z)?;
        for j in (index + 1)..antal {
            let hojd =
                vertikalt_avstand_m(geo.x_m[j], geo.z_m[j], geo.x_m[j + 1], geo.z_m[j + 1], x, z)?;
            if hojd >= referens * (1.0 - RELATIV_TOLERANS_D3) {
                return Ok(j);
            }
        }
    }
    Err(format!(
        "Segment {index}: inget segment kan bilda den sekundära kilytan."
    ))
}

#[derive(Debug, Clone, Copy)]
struct EkvivalentKil {
    beta_rad: f64,
    theta_s_rad: f64,
    theta_r_rad: f64,
    r_s_m: f64,
    r_r_m: f64,
}

fn ekvivalent_kil(
    geo: &Terranggeometri,
    index: usize,
    sekundar_mot_kallan: bool,
) -> Result<EkvivalentKil, String> {
    let j = sekundart_segment(geo, index, sekundar_mot_kallan)?;
    let (forsta, andra) = if sekundar_mot_kallan {
        (j, index)
    } else {
        (index, j)
    };
    let (x1, z1, x2, z2) = (
        geo.x_m[forsta],
        geo.z_m[forsta],
        geo.x_m[forsta + 1],
        geo.z_m[forsta + 1],
    );
    let (x3, z3, x4, z4) = (
        geo.x_m[andra],
        geo.z_m[andra],
        geo.x_m[andra + 1],
        geo.z_m[andra + 1],
    );
    let (x_t, z_t) = if andra == forsta + 1 {
        (x2, z2)
    } else {
        kilkryss(x1, z1, x2, z2, x3, z3, x4, z4)?
    };
    if !(x1 < x_t && x_t < x4 && geo.x_s_m < x_t && x_t < geo.x_r_m) {
        return Err(format!("Segment {index}: kilens topp ligger utanför ytorna."));
    }
    let halv_pi = PI / 2.0;
    let beta_1 = ((z1 - z_t) / (x_t - x1)).atan() + halv_pi;
    let beta_2 = ((z4 - z_t) / (x4 - x_t)).atan() + halv_pi;
    let theta_1 = ((geo.z_s_m - z_t) / (x_t - geo.x_s_m)).atan() + halv_pi;
    let theta_2 = ((geo.z_r_m - z_t) / (geo.x_r_m - x_t)).atan() + halv_pi;
    Ok(EkvivalentKil {
        beta_rad: 2.0 * PI - beta_1 - beta_2,
        theta_s_rad: 2.0 * PI - theta_1 - beta_2,
        theta_r_rad: theta_2 - beta_2,
        r_s_m: langd(geo.x_s_m, geo.z_s_m, x_t, z_t),
        r_r_m: langd(geo.x_r_m, geo.z_r_m, x_t, z_t),
    })
}

fn konvex_fresnelgeometri(geo: &Terranggeometri, index: usize) -> Result<Segmentvariabler, String> {
    let sista = geo.x_m.len() - 2;
    let x_ps = geo.x_s_m;
    let z_ps =
        geo.z_s_m - vertikalt_avstand_m(geo.x_m[0], geo.z_m[0], geo.x_m[1], geo.z_m[1], geo.x_s_m, geo.z_s_m)?;
    let x_pr = geo.x_r_m;
    let z_pr = geo.z_r_m
        - vertikalt_avstand_m(
            geo.x_m[sista],
            geo.z_m[sista],
            geo.x_m[sista + 1],
            geo.z_m[sista + 1],
            geo.x_r_m,
            geo.z_r_m,
        )?;
    let (x1, z1, x2, z2) = (geo.x_m[index], geo.z_m[index], geo.x_m[index + 1], geo.z_m[index + 1]);
    let (xs0, zs0, h_sb) = normlinje(x_ps, z_ps, x_pr, z_pr, geo.x_s_m, geo.z_s_m)?;
    let (xr0, zr0, h_rb) = normlinje(x_ps, z_ps, x_pr, z_pr, geo.x_r_m, geo.z_r_m)?;
    let (x1p, z1p, h1) = normlinje(x_ps, z_ps, x_pr, z_pr, x1, z1)?;
    let (x2p, z2p, h2) = normlinje(x_ps, z_ps, x_pr, z_pr, x2, z2)?;
    let h_m = h1.max(h2);
    let delta_h = if h_m < 0.0 { h_m.abs() } else { 0.0 };
    Ok(Segmentvariabler {
        d_m: langd(xs0, zs0, xr0, zr0),
        h_s_m: h_sb + delta_h,
        h_r_m: h_rb + delta_h,
        d1_m: langd(xs0, zs0, x1p, z1p),
        d2_m: langd(xs0, zs0, x2p, z2p),
    })
}

fn vag_samman_segment_db(vikter: &[f64], markeffekter_db: &[f64]) -> Result<f64, String> {
    let w_t: f64 = vikter.iter().sum();
    let skala = if w_t > 2.0 { 2.0 / w_t } else { 1.0 };
    let mut dl0 = 0.0;
    let mut summa = 0.0;
    for i in 0..vikter.len() {
        let wp = vikter[i] * skala;
        dl0 += wp * markeffekter_db[i];
        summa += wp;
    }
    if dl0 >= 0.0 {
        return Ok(dl0);
    }
    let r_prim = if dl0 <= -20.0 { 1.0 } else { -dl0 / 20.0 };
    if !(summa > 0.0) {
        return Err("Ekv. (156): viktsumman är 0 fast ΔL₀ < 0.".to_string());
    }
    Ok(dl0 * (1.0 - r_prim + r_prim / summa))
}

struct Delmodell3Ut {
    markeffekt_db: [f64; ANTAL_BAND],
    summa_konkav_vikt: [f64; ANTAL_BAND],
    fel: [Option<String>; ANTAL_BAND],
}

fn delmodell3(
    frekvenser_hz: &[f64; ANTAL_BAND],
    geo: &Terranggeometri,
    vader: &Vader,
    c_m_s: f64,
    imp: &mut ImpedansCache,
    buf: &mut Nord2000Buf,
    band_mask: u32,
) -> Result<Delmodell3Ut, String> {
    let antal_segment = geo.x_m.len() - 1;
    buf.d3_vikt.clear();
    buf.d3_vikt.resize(antal_segment, [0.0; ANTAL_BAND]);
    buf.d3_effekt.clear();
    buf.d3_effekt.resize(antal_segment, [0.0; ANTAL_BAND]);
    let mut konkav_vikt = [0.0; ANTAL_BAND];
    let mut fel: [Option<String>; ANTAL_BAND] = std::array::from_fn(|_| None);
    let (sqrt_f, omega_arr) = forbered_frekvenskonstanter(frekvenser_hz);

    for i in 0..antal_segment {
        let sigma = geo.flodesresistivitet_knsm4[i];
        let rahet = geo.rahet_m[i];
        let v = segmentvariabler(
            geo.x_s_m,
            geo.z_s_m,
            geo.x_r_m,
            geo.z_r_m,
            geo.x_m[i],
            geo.z_m[i],
            geo.x_m[i + 1],
            geo.z_m[i + 1],
        )?;
        if !(v.d_m > 0.0) {
            return Err(format!("Segment {i}: fotpunkter sammanfaller."));
        }
        let conc_fresnel = FresnelMarkGeom::ny(v.d_m, v.h_s_m, v.h_r_m)?;
        let sigma_imp_idx = imp.hamta_valfri_index(frekvenser_hz, sigma)?;
        let mut konkav_effekt: Option<[f64; ANTAL_BAND]> = None;
        buf.d3_bis_effekt.clear();
        let mut kilar_prep: [Option<KilPrep>; 2] = [None, None];
        let mut konvex_geometri: Option<(Segmentvariabler, FresnelMarkGeom)> = None;

        for b in 0..ANTAL_BAND {
            if (band_mask & (1 << b)) == 0 {
                continue;
            }
            let f = frekvenser_hz[b];
            let lam = c_m_s / f;
            let f_lambda = F_LAMBDA_DELMODELL3 * lam;

            let h_s_fz = minsta_konkava_hojd_m(v.h_r_m.max(MINSTA_HOJD_M), v.d1_m, v.d_m, f_lambda)?;
            let h_r_fz = minsta_konkava_hojd_m(
                v.h_s_m.max(MINSTA_HOJD_M),
                v.d_m - v.d2_m,
                v.d_m,
                f_lambda,
            )?;
            let h_s_rel = relativ_hojd(v.h_s_m, geo.h_s_m.min(h_s_fz));
            let h_r_rel = relativ_hojd(v.h_r_m, geo.h_r_m.min(h_r_fz));
            let r = h_s_rel.min(h_r_rel);

            let mut w_konkav = 0.0;
            let mut dl_konkav = 0.0;
            if r > 0.0 {
                let zon_c = klippt_fresnelzon(conc_fresnel.fresnelzon(f_lambda)?, v.d_m);
                w_konkav = andel(v.d1_m, v.d2_m, zon_c.d1_fz_m, zon_c.d2_fz_m);
                if w_konkav > 0.0 {
                    if r < 1.0 {
                        let h_s_bis = v.h_s_m.max(geo.h_s_m.min(h_s_fz));
                        let h_r_bis = v.h_r_m.max(geo.h_r_m.min(h_r_fz));
                        let nyckel = (h_s_bis.to_bits(), h_r_bis.to_bits());
                        if let Some((_, arr)) = buf.d3_bis_effekt.iter().find(|&&(k, _)| k == nyckel) {
                            dl_konkav = arr[b];
                        } else {
                            let arr = delmodell1_plan_mark_db(
                                frekvenser_hz,
                                v.d_m,
                                h_s_bis,
                                h_r_bis,
                                sigma,
                                rahet,
                                vader,
                                c_m_s,
                                imp,
                                band_mask,
                            )?;
                            dl_konkav = arr[b];
                            buf.d3_bis_effekt.push((nyckel, arr));
                        }
                    } else {
                        if konkav_effekt.is_none() {
                            konkav_effekt = Some(delmodell1_plan_mark_db(
                                frekvenser_hz,
                                v.d_m,
                                v.h_s_m,
                                v.h_r_m,
                                sigma,
                                rahet,
                                vader,
                                c_m_s,
                                imp,
                                band_mask,
                            )?);
                        }
                        dl_konkav = konkav_effekt.expect("satt")[b];
                    }
                }
            }

            let mut w_konvex = 0.0;
            let mut dl_konvex = 0.0;
            if r < 1.0 {
                if konvex_geometri.is_none() {
                    let g = konvex_fresnelgeometri(geo, i)?;
                    let fg = FresnelMarkGeom::ny(g.d_m, g.h_s_m, g.h_r_m)?;
                    konvex_geometri = Some((g, fg));
                }
                let (g, fg) = konvex_geometri.expect("satt");
                let zon_x = klippt_fresnelzon(fg.fresnelzon(f_lambda)?, g.d_m);
                let w_x = andel(g.d1_m, g.d2_m, zon_x.d1_fz_m, zon_x.d2_fz_m);
                w_konvex = w_x * h_s_rel.max(h_r_rel);
                if w_konvex > 0.0 {
                    let mot_kallan = h_s_rel < h_r_rel;
                    let slot = if mot_kallan { 1 } else { 0 };
                    let res_konvex: Result<f64, String> = (|| {
                        if kilar_prep[slot].is_none() {
                            let kil = ekvivalent_kil(geo, i, mot_kallan)?;
                            let indata = Kil::rata_stralar(
                                kil.beta_rad,
                                kil.theta_s_rad,
                                kil.theta_r_rad,
                                kil.r_s_m,
                                kil.r_r_m,
                                c_m_s,
                            )?;
                            kilar_prep[slot] = Some(KilPrep::ny(&indata)?);
                        }
                        let prep = kilar_prep[slot].expect("kil");
                        let adm = sigma_imp_idx.map(|idx| imp.poster[idx].adm[b]);
                        let tryck = prep
                            .tryck_band_complex_impedans(sqrt_f[b], omega_arr[b], adm, adm)
                            .abs();
                        if !(tryck > 0.0) {
                            return Err(format!("Segment {i}: kiltrycket är noll."));
                        }
                        Ok(20.0 * (tryck * geo.r_sr_m).log10())
                    })();
                    match res_konvex {
                        Ok(val) => dl_konvex = val,
                        Err(msg) => {
                            if fel[b].is_none() {
                                fel[b] = Some(format!("segment {i}: {msg}"));
                            }
                            dl_konvex = f64::NAN;
                        }
                    }
                }
            }

            let vik = w_konkav * r + w_konvex * (1.0 - r);
            buf.d3_vikt[i][b] = vik;
            buf.d3_effekt[i][b] = if vik > 0.0 {
                (w_konkav * dl_konkav * r + w_konvex * dl_konvex * (1.0 - r)) / vik
            } else {
                0.0
            };
            konkav_vikt[b] += w_konkav * r;
        }
    }

    let mut dl3 = [0.0; ANTAL_BAND];
    buf.d3_seg_v.resize(antal_segment, 0.0);
    buf.d3_seg_e.resize(antal_segment, 0.0);
    for b in 0..ANTAL_BAND {
        if (band_mask & (1 << b)) == 0 {
            continue;
        }
        if fel[b].is_some() {
            dl3[b] = f64::NAN;
        } else {
            for i in 0..antal_segment {
                buf.d3_seg_v[i] = buf.d3_vikt[i][b];
                buf.d3_seg_e[i] = buf.d3_effekt[i][b];
            }
            dl3[b] = vag_samman_segment_db(&buf.d3_seg_v[..antal_segment], &buf.d3_seg_e[..antal_segment])?;
        }
    }
    Ok(Delmodell3Ut {
        markeffekt_db: dl3,
        summa_konkav_vikt: konkav_vikt,
        fel,
    })
}

fn overgang_rflat(
    summa_konkav_vikt: &[f64; ANTAL_BAND],
    frekvenser_hz: &[f64; ANTAL_BAND],
    over_plan: &crate::nord2000_terrang::GeometriOverPlanMark,
    delta_h_m: f64,
    c_m_s: f64,
    band_mask: u32,
) -> [f64; ANTAL_BAND] {
    let mut r_flat = [0.0; ANTAL_BAND];
    for b in 0..ANTAL_BAND {
        if (band_mask & (1 << b)) == 0 {
            continue;
        }
        let r_f = planhetsparameter_rf(frekvenser_hz[b], over_plan, delta_h_m, c_m_s);
        let w_con = summa_konkav_vikt[b];
        r_flat[b] = if w_con <= 1.05 {
            r_f
        } else if w_con < 1.4 {
            (1.4 - w_con) / 0.35 * r_f
        } else {
            0.0
        };
    }
    r_flat
}

// ========================================================================= Delmodell 4–6 gemensamt

#[inline]
fn bildpunkt(x1: f64, z1: f64, x2: f64, z2: f64, x: f64, z: f64) -> Result<(f64, f64), String> {
    let (x0, z0, _) = normlinje(x1, z1, x2, z2, x, z)?;
    Ok((2.0 * x0 - x, 2.0 * z0 - z))
}

#[inline]
fn vinkel_fran_lodlinjen_rad(dz_m: f64, dx_bort_m: f64) -> f64 {
    dz_m.atan2(dx_bort_m) + PI / 2.0
}

#[inline]
fn hojdmodifierare(hojd_m: f64, grans_m: f64) -> f64 {
    if hojd_m <= 0.0 {
        0.0
    } else if hojd_m >= grans_m {
        1.0
    } else {
        hojd_m / grans_m
    }
}

#[inline]
fn storsta_hojd_m(avstand_m: f64) -> f64 {
    (HMAX_ANDEL_AV_AVSTAND * avstand_m).min(HMAX_STORSTA_M)
}

#[inline]
fn medelreflektion_kilben_alla_band(
    frekvenser_hz: &[f64; ANTAL_BAND],
    omega_arr: &[f64; ANTAL_BAND],
    ben: &Kilben,
    c_m_s: f64,
    imp: &mut ImpedansCache,
    band_mask: u32,
) -> Result<[f64; ANTAL_BAND], String> {
    if !(ben.avstand_m > 0.0 && c_m_s > 0.0) {
        return Err("Q_e kräver avstånd och ljudhastighet större än 0.".to_string());
    }
    let tau2_s = ben.avstand_m / c_m_s;
    let sin_psi = ben.sin_strykvinkel;
    let mut summa = [0.0; ANTAL_BAND];
    for &(sig, w) in ben.skiva() {
        if let Some(imp_idx) = imp.hamta_valfri_index(frekvenser_hz, sig)? {
            let adm_arr = &imp.poster[imp_idx].adm;
            for b in 0..ANTAL_BAND {
                if (band_mask & (1 << b)) == 0 {
                    continue;
                }
                let q_c = sfarisk_reflektion_snabb(omega_arr[b], tau2_s, sin_psi, adm_arr[b]);
                let qe = ((1.0 + q_c).abs() - 1.0).max(EKVIVALENT_REFLEKTION_MIN);
                summa[b] += w * qe;
            }
        } else {
            for b in 0..ANTAL_BAND {
                if (band_mask & (1 << b)) != 0 {
                    summa[b] += w;
                }
            }
        }
    }
    Ok(summa)
}

struct Kilben {
    sin_strykvinkel: f64,
    avstand_m: f64,
    inline: [(f64, f64); 8],
    inline_len: usize,
    extra: Vec<(f64, f64)>,
}

impl Kilben {
    #[inline]
    fn skiva(&self) -> &[(f64, f64)] {
        if self.extra.is_empty() {
            &self.inline[..self.inline_len]
        } else {
            &self.extra
        }
    }
}

fn bygg_kilben_med_vecs(
    x_m: &[f64],
    z_m: &[f64],
    sigma_slice: &[f64],
    antal_kilsegment: usize,
    kil_langder: &mut Vec<f64>,
    kil_skalade: &mut Vec<f64>,
    kil_rader: &mut Vec<(f64, f64)>,
) -> Result<Kilben, String> {
    let n = x_m.len();
    if z_m.len() != n || sigma_slice.len() != n - 1 || n < 2 {
        return Err("Kilbenet kräver minst två punkter och en σ per segment.".to_string());
    }
    if !(1 <= antal_kilsegment && antal_kilsegment <= n - 1) {
        return Err("Antalet segment i kilformen är ogiltigt.".to_string());
    }
    kil_langder.clear();
    for i in 0..n - 1 {
        let l = langd(x_m[i], z_m[i], x_m[i + 1], z_m[i + 1]);
        if !(l > 0.0) {
            return Err("Kilbenets segment ska ha längd > 0.".to_string());
        }
        kil_langder.push(l);
    }
    let (x_t, z_t) = (x_m[0], z_m[0]);
    let (x_w, z_w) = (x_m[antal_kilsegment], z_m[antal_kilsegment]);
    let (x_g, z_g) = (x_m[n - 1], z_m[n - 1]);

    let d_w = langd(x_t, z_t, x_w, z_w);
    let l_w: f64 = kil_langder[..antal_kilsegment].iter().sum();
    let r_w = d_w / l_w;
    kil_skalade.clear();
    for &l in &kil_langder[..antal_kilsegment] {
        kil_skalade.push(r_w * l);
    }

    let l_t: f64 = kil_langder[antal_kilsegment..].iter().sum();
    let (h_g, d_t) = if l_t > 0.0 {
        let (x_fot, z_fot, h_g) = normlinje(x_t, z_t, x_w, z_w, x_g, z_g)?;
        let langs = ((x_fot - x_w) * (x_w - x_t) + (z_fot - z_w) * (z_w - z_t)) / d_w;
        let d_t = if h_g > 0.0 {
            if langs <= 0.0 { 0.0 } else { langs }
        } else if h_g == 0.0 && langs.is_sign_negative() {
            0.0
        } else {
            langd(x_w, z_w, x_g, z_g)
        };
        let r_t = d_t / l_t;
        for &l in &kil_langder[antal_kilsegment..] {
            kil_skalade.push(r_t * l);
        }
        (h_g, d_t)
    } else {
        (0.0, 0.0)
    };

    let langs_tot = d_w + d_t;
    let (avstand, cos_psi, sin_psi) = if h_g >= 0.0 {
        let av = (langs_tot * langs_tot + h_g * h_g).sqrt();
        if av > 0.0 {
            (av, langs_tot / av, h_g / av)
        } else {
            (0.0, 1.0, 0.0)
        }
    } else {
        (langs_tot, 1.0, 0.0)
    };
    let d_fz = calc_fzd_cos(0.0, avstand, cos_psi, F_LAMBDA_KILBEN_M);

    kil_rader.clear();
    let mut slut = 0.0;
    for (&sig, &l_prim) in sigma_slice.iter().zip(kil_skalade.iter()) {
        let start = slut;
        slut = start + l_prim;
        if d_fz <= slut && d_fz < langs_tot {
            kil_rader.push((sig, d_fz - start));
            break;
        }
        kil_rader.push((sig, l_prim));
    }
    let l_tot: f64 = kil_rader.iter().map(|r| r.1).sum();
    if !(l_tot > 0.0) {
        return Err("Kilbenets skalade längd blev inte större än 0.".to_string());
    }

    let mut inline = [(0.0, 0.0); 8];
    let mut inline_len = 0usize;
    let mut extra: Vec<(f64, f64)> = Vec::new();
    for &(sig, len) in kil_rader.iter() {
        let w = len / l_tot;
        if extra.is_empty() {
            if let Some(entry) = inline[..inline_len].iter_mut().find(|(s, _)| *s == sig) {
                entry.1 += w;
            } else if inline_len < 8 {
                inline[inline_len] = (sig, w);
                inline_len += 1;
            } else {
                extra.extend_from_slice(&inline[..inline_len]);
                extra.push((sig, w));
            }
        } else if let Some(entry) = extra.iter_mut().find(|(s, _)| *s == sig) {
            entry.1 += w;
        } else {
            extra.push((sig, w));
        }
    }
    Ok(Kilben {
        sin_strykvinkel: sin_psi,
        avstand_m: avstand,
        inline,
        inline_len,
        extra,
    })
}

fn bygg_kilben(
    x_m: &[f64],
    z_m: &[f64],
    sigma_slice: &[f64],
    antal_kilsegment: usize,
    buf: &mut Nord2000Buf,
) -> Result<Kilben, String> {
    bygg_kilben_med_vecs(
        x_m,
        z_m,
        sigma_slice,
        antal_kilsegment,
        &mut buf.kil_langder,
        &mut buf.kil_skalade,
        &mut buf.kil_rader,
    )
}

fn bygg_kilben_omvand(
    x_slice: &[f64],
    z_slice: &[f64],
    sigma_slice: &[f64],
    antal_kilsegment: usize,
    buf: &mut Nord2000Buf,
) -> Result<Kilben, String> {
    buf.kil_xk.clear();
    buf.kil_zk.clear();
    buf.kil_sk.clear();
    for &v in x_slice.iter().rev() {
        buf.kil_xk.push(-v);
    }
    buf.kil_zk.extend(z_slice.iter().rev().copied());
    buf.kil_sk.extend(sigma_slice.iter().rev().copied());
    bygg_kilben_med_vecs(
        &buf.kil_xk,
        &buf.kil_zk,
        &buf.kil_sk,
        antal_kilsegment,
        &mut buf.kil_langder,
        &mut buf.kil_skalade,
        &mut buf.kil_rader,
    )
}

#[derive(Debug, Clone, Copy)]
struct Marksida {
    vikt_bis: f64,
    vag_direkt_m: f64,
    vag_reflekterad_m: f64,
    gangtidsskillnad_s: f64,
    reflektion: C64,
    inkoherent: f64,
    koherens_turbulens: f64,
    koherens_rahet: f64,
    vinkel_bild_rad: f64,
}

#[inline]
fn neutral_sida(vag_direkt_m: f64, vinkel_rad: f64, _gangtid_direkt_s: f64) -> Marksida {
    Marksida {
        vikt_bis: 0.0,
        vag_direkt_m,
        vag_reflekterad_m: vag_direkt_m,
        gangtidsskillnad_s: 0.0,
        reflektion: C64::ZERO,
        inkoherent: 0.0,
        koherens_turbulens: 1.0,
        koherens_rahet: 1.0,
        vinkel_bild_rad: vinkel_rad,
    }
}

#[inline]
fn forbered_segment(
    frekvenser_hz: &[f64; ANTAL_BAND],
    v: Segmentvariabler,
    fak: f64,
    sigma: f64,
    rahet_m: f64,
    vinkel_1_rad: f64,
    vinkel_2_rad: f64,
    c_m_s: f64,
    imp: &mut ImpedansCache,
) -> Result<SegmentPrep, String> {
    let stralar = if v.d_m > 0.0 && v.h_s_m > 0.0 && v.h_r_m > 0.0 {
        Some(stralar_plan_mark(v.d_m, v.h_s_m, v.h_r_m, c_m_s)?)
    } else {
        None
    };
    let gangtidsskillnad_s = stralar.map_or(0.0, |s| s.gangtidsskillnad_s());
    let fresnel_geom = FresnelMarkGeom::ny(v.d_m, v.h_s_m, v.h_r_m)?;
    let imp_idx = imp.hamta_valfri_index(frekvenser_hz, sigma)?;
    let t_sep = transversell_separation_m(v.h_s_m, v.h_r_m);
    Ok(SegmentPrep {
        v,
        fak,
        rahet_m,
        vinkel_1_rad,
        vinkel_2_rad,
        stralar,
        gangtidsskillnad_s,
        fresnel_geom,
        imp_idx,
        t_sep,
    })
}

#[inline]
fn marksida_homogen_prep_band(
    frekvenser_hz: &[f64; ANTAL_BAND],
    omega_arr: &[f64; ANTAL_BAND],
    f_lambda_skarm: f64,
    b: usize,
    seg: &SegmentPrep,
    vader: &Vader,
    no_turb: bool,
    c_m_s: f64,
    imp: &ImpedansCache,
) -> Result<Option<Marksida>, String> {
    if seg.fak <= 0.0 {
        return Ok(None);
    }
    let frekvens_hz = frekvenser_hz[b];
    let omega = omega_arr[b];
    let zon = seg.fresnel_geom.fresnelzon(f_lambda_skarm)?;
    let vikt = seg.fak * andel(seg.v.d1_m, seg.v.d2_m, zon.d1_fz_m, zon.d2_fz_m);
    if vikt <= 0.0 {
        return Ok(None);
    }
    let Some(stralar) = seg.stralar else {
        return Err("Avstånd och höjder över marken ska vara större än 0.".to_string());
    };
    let (reflektion, inkoherent) = if let Some(idx) = seg.imp_idx {
        let post = &imp.poster[idx];
        (
            sfarisk_reflektion_snabb(
                omega,
                stralar.tau2_s,
                stralar.sin_strykvinkel,
                post.adm[b],
            ),
            post.inkoh[b],
        )
    } else {
        (C64::ONE, 1.0)
    };
    let kt = if no_turb {
        1.0
    } else {
        koherens_turbulens(
            frekvens_hz,
            vader.cv2,
            vader.ct2,
            vader.temperatur_c,
            c_m_s,
            seg.t_sep,
            seg.v.d_m,
        )
    };
    let kr = if seg.rahet_m == 0.0 {
        1.0
    } else {
        koherens_markrahet_sin(omega / c_m_s, stralar.sin_strykvinkel, seg.rahet_m)
    };
    Ok(Some(Marksida {
        vikt_bis: vikt,
        vag_direkt_m: stralar.r1_m,
        vag_reflekterad_m: stralar.r2_m,
        gangtidsskillnad_s: seg.gangtidsskillnad_s,
        reflektion,
        inkoherent,
        koherens_turbulens: kt,
        koherens_rahet: kr,
        vinkel_bild_rad: seg.vinkel_1_rad,
    }))
}

fn normera_av1849_in_buf(vikter: &[f64], summa: f64, ut: &mut Vec<f64>) {
    ut.clear();
    if summa > 1.0 {
        ut.extend_from_slice(vikter);
    } else if summa > 0.0 {
        for &w in vikter {
            ut.push(w / summa);
        }
    } else {
        ut.resize(vikter.len(), 0.0);
    }
}

fn normerade_vikter_av1849_in_buf(
    v1: &[f64],
    v2: &[f64],
    wp1: &mut Vec<f64>,
    wp2: &mut Vec<f64>,
) -> (f64, f64) {
    let w1t: f64 = v1.iter().sum();
    let w2t: f64 = v2.iter().sum();
    let w_q1 = if w1t >= 1.0 { 1.0 } else { w1t * w1t };
    let w_q2 = if w2t >= 1.0 { 1.0 } else { w2t * w2t };
    normera_av1849_in_buf(v1, w1t, wp1);
    normera_av1849_in_buf(v2, w2t, wp2);
    (w_q1, w_q2)
}

fn normerade_vikter_tre_av1849_in_buf(
    v: [&[f64]; 3],
    wp: &mut [Vec<f64>; 3],
) -> [f64; 3] {
    let summor = [
        v[0].iter().sum::<f64>(),
        v[1].iter().sum::<f64>(),
        v[2].iter().sum::<f64>(),
    ];
    let wq = |s: f64| if s >= 1.0 { 1.0 } else { s.powi(VIKTEXPONENT_WQ) };
    normera_av1849_in_buf(v[0], summor[0], &mut wp[0]);
    normera_av1849_in_buf(v[1], summor[1], &mut wp[1]);
    normera_av1849_in_buf(v[2], summor[2], &mut wp[2]);
    [wq(summor[0]), wq(summor[1]), wq(summor[2])]
}

#[inline]
fn markfaktor_basmodell_sq(
    p1: C64,
    p2: C64,
    p3: C64,
    p4: C64,
    q1: C64,
    q2: C64,
    w_q1: f64,
    w_q2: f64,
    f2: f64,
    f3: f64,
    f4: f64,
    r1: f64,
    r2: f64,
) -> Result<f64, String> {
    if p1.re == 0.0 && p1.im == 0.0 {
        return Err("Det diffrakterade trycket p₁ är 0.".to_string());
    }
    let inv_p1 = C64::ONE / p1;
    let k2 = p2 * inv_p1 * w_q1;
    let k3 = p3 * inv_p1 * w_q2;
    let k4 = p4 * inv_p1 * (w_q1 * w_q2);
    let koherent = 1.0 + f2 * q1 * k2 + f3 * q2 * k3 + f4 * q1 * q2 * k4;
    let inkoherent = (1.0 - f2 * f2) * (r1 * k2).abs2()
        + (1.0 - f3 * f3) * (r2 * k3).abs2()
        + (1.0 - f4 * f4) * (r1 * r2 * k4).abs2();
    Ok(koherent.abs2() + inkoherent)
}

fn koherenser_tva_sidor(f: f64, s1: &Marksida, s2: &Marksida) -> (f64, f64, f64) {
    let dt_s = s1.gangtidsskillnad_s;
    let dt_r = s2.gangtidsskillnad_s;
    let f2 = koherens_bandmedelvarde(f, dt_s) * s1.koherens_turbulens * s1.koherens_rahet;
    let f3 = koherens_bandmedelvarde(f, dt_r) * s2.koherens_turbulens * s2.koherens_rahet;
    let f4 = koherens_bandmedelvarde(f, dt_s + dt_r)
        * s1.koherens_turbulens
        * s2.koherens_turbulens
        * s1.koherens_rahet
        * s2.koherens_rahet;
    (f2, f3, f4)
}

// ========================================================================= Delmodell 7

#[derive(Debug, Clone, Copy)]
struct Spridningsgeometri {
    r1_m: f64,
    r2_m: f64,
    he_m: f64,
}

fn spridningsgeometri(
    x_s: f64,
    z_s: f64,
    x_r: f64,
    z_r: f64,
    x_t: f64,
    z_t: f64,
) -> Result<Spridningsgeometri, String> {
    if !(x_r > x_s) {
        return Err("Delmodell 7: mottagaren ska ligga efter källan (x_R > x_S).".to_string());
    }
    let (x_fot, z_fot, he) = normlinje(x_s, z_s, x_r, z_r, x_t, z_t)?;
    let r_sr = langd(x_s, z_s, x_r, z_r);
    let lage = ((x_fot - x_s) * (x_r - x_s) + (z_fot - z_s) * (z_r - z_s)) / (r_sr * r_sr);
    if !(0.0 < lage && lage < 1.0) {
        return Err("Delmodell 7: skärmkantens fotpunkt ligger inte mellan källa och mottagare.".to_string());
    }
    let r1 = langd(x_s, z_s, x_fot, z_fot);
    let r2 = langd(x_r, z_r, x_fot, z_fot);
    if !(r1.is_finite() && r2.is_finite() && he.is_finite()) || r1 <= 0.0 || r2 <= 0.0 {
        return Err("Delmodell 7: R₁ > 0 och R₂ > 0 krävs.".to_string());
    }
    Ok(Spridningsgeometri {
        r1_m: r1,
        r2_m: r2,
        he_m: he,
    })
}

fn spridningsgeometri_tva_kanter(
    x_s: f64,
    z_s: f64,
    x_r: f64,
    z_r: f64,
    x_t1: f64,
    z_t1: f64,
    x_t2: f64,
    z_t2: f64,
) -> Result<Spridningsgeometri, String> {
    let kant1 = spridningsgeometri(x_s, z_s, x_r, z_r, x_t1, z_t1)?;
    let kant2 = spridningsgeometri(x_s, z_s, x_r, z_r, x_t2, z_t2)?;
    let r = langd(x_s, z_s, x_r, z_r);
    let r1_prim = kant1.r1_m;
    let r2_prim = kant2.r2_m;
    if r1_prim + r2_prim > r * (1.0 + 1.0e-12) {
        return Err("Delmodell 7: T₁ ska ligga närmare källan än T₂ längs linjen S–R.".to_string());
    }
    if !(kant1.he_m > 0.0 && kant2.he_m > 0.0) {
        return Ok(Spridningsgeometri {
            r1_m: r1_prim,
            r2_m: r2_prim,
            he_m: 0.0,
        });
    }
    let r2 = r / (1.0 + (kant2.he_m / kant1.he_m) * (r1_prim / r2_prim));
    let r1 = r - r2;
    Ok(Spridningsgeometri {
        r1_m: r1,
        r2_m: r2,
        he_m: kant1.he_m * r1 / r1_prim,
    })
}

fn lage_i_tabell(varde: f64, ingangar: &[f64]) -> (usize, f64) {
    if varde <= ingangar[0] {
        return (0, 0.0);
    }
    let last = ingangar.len() - 1;
    if varde >= ingangar[last] {
        return (last - 1, 1.0);
    }
    let mut i = 0;
    while varde >= ingangar[i + 1] {
        i += 1;
    }
    (i, (varde - ingangar[i]) / (ingangar[i + 1] - ingangar[i]))
}

fn normerad_spridningsniva_db(tabell: &[[f64; 10]; 8], r1_m: f64, r2_m: f64, he_m: f64) -> f64 {
    let (kol, ak) = lage_i_tabell(40.0 * r2_m / r1_m, &TABELL_R2_KVOT);
    let (rad, ar) = lage_i_tabell(40.0 * he_m / r1_m, &TABELL_HE_KVOT);
    let ovre = (1.0 - ak) * tabell[rad][kol] + ak * tabell[rad][kol + 1];
    let nedre = (1.0 - ak) * tabell[rad + 1][kol] + ak * tabell[rad + 1][kol + 1];
    (1.0 - ar) * ovre + ar * nedre
}

fn spridd_niva_db(
    tabell: &[[f64; 10]; 8],
    f: f64,
    geo: Spridningsgeometri,
    styrka: f64,
    t_c: f64,
    c_m_s: f64,
    pg: f64,
) -> Result<f64, String> {
    if styrka == 0.0 || geo.he_m <= 0.0 {
        return Ok(f64::NEG_INFINITY);
    }
    if !pg.is_finite() || pg < 0.0 {
        return Err("Delmodell 7: markfaktorn p_G ska vara ändlig och >= 0.".to_string());
    }
    let framat = normerad_spridningsniva_db(tabell, geo.r1_m, geo.r2_m, geo.he_m)
        + 10.0 * (geo.r1_m / 40.0).log10();
    let bakat = normerad_spridningsniva_db(tabell, geo.r2_m, geo.r1_m, geo.he_m)
        + 10.0 * (geo.r2_m / 40.0).log10();
    let l_prim = framat.max(bakat);
    let c_sr = if pg > 1.0 { pg } else { 1.0 };
    let theta = geo.he_m.atan2(geo.r1_m) + geo.he_m.atan2(geo.r2_m);
    let f0 = c_m_s / (2.0 * (0.5 * theta).sin());
    let _ = t_c;
    let lf = 15.0 * crate::nord2000_prim::heaviside(f0 - f) * (f / f0).log10()
        + 15.0 * crate::nord2000_prim::heaviside(0.5 * f0 - f) * (f / (0.5 * f0)).log10();
    Ok(l_prim
        + 10.0 * c_sr.log10()
        + 10.0 / 3.0 * (f / 2000.0).log10()
        + 10.0 * (10.0 * styrka).log10()
        + lf)
}

fn turbulensspridning_band_db(
    frekvenser_hz: &[f64; ANTAL_BAND],
    geo: Spridningsgeometri,
    vader: &Vader,
    c_m_s: f64,
    markfaktor_pg: &[f64; ANTAL_BAND],
    band_mask: u32,
) -> Result<[f64; ANTAL_BAND], String> {
    let mut ut = [f64::NEG_INFINITY; ANTAL_BAND];
    if vader.cv2 == 0.0 && vader.ct2 == 0.0 {
        return Ok(ut);
    }
    for b in 0..ANTAL_BAND {
        if (band_mask & (1 << b)) == 0 {
            continue;
        }
        let f = frekvenser_hz[b];
        let pg = markfaktor_pg[b];
        let lws = spridd_niva_db(&LWS0_DB, f, geo, vader.cv2, vader.temperatur_c, c_m_s, pg)?;
        let lts = spridd_niva_db(&LTS0_DB, f, geo, vader.ct2, vader.temperatur_c, c_m_s, pg)?;
        ut[b] = energisumma_db(lws, lts);
    }
    Ok(ut)
}

// ========================================================================= Delmodell 4

#[inline]
fn forbered_frekvenskonstanter(frekvenser_hz: &[f64; ANTAL_BAND]) -> ([f64; ANTAL_BAND], [f64; ANTAL_BAND]) {
    let mut sqrt_f = [0.0; ANTAL_BAND];
    let mut omega = [0.0; ANTAL_BAND];
    for b in 0..ANTAL_BAND {
        let f = frekvenser_hz[b];
        sqrt_f[b] = f.sqrt();
        omega[b] = 2.0 * PI * f;
    }
    (sqrt_f, omega)
}

#[inline]
fn hamta_kil_p_band(
    cache: &mut FastCache<4, KilPCacheEntry>,
    beta: f64,
    th_s: f64,
    th_r: f64,
    vs: f64,
    vr: f64,
    c_m_s: f64,
    b: usize,
    sqrt_f_b: f64,
    omega_b: f64,
    qs_b: f64,
    qr_b: f64,
) -> Result<C64, String> {
    let key = [th_s.to_bits(), th_r.to_bits(), vs.to_bits(), vr.to_bits()];
    let idx = if let Some(pos) = cache.find(&key) {
        pos
    } else {
        let kil = Kil::rata_stralar(beta, th_s, th_r, vs, vr, c_m_s)?;
        let prep = KilPrep::ny(&kil)?;
        cache.insert(key, KilPCacheEntry { prep, valid_mask: 0 })
    };
    let entry = &mut cache.poster[idx].1;
    let bit = 1_u32 << b;
    if (entry.valid_mask & bit) == 0 {
        let val = entry.prep.tryck_band_real_q(sqrt_f_b, omega_b, qs_b, qr_b);
        cache.arrs[idx][b] = val;
        entry.valid_mask |= bit;
        return Ok(val);
    }
    Ok(cache.arrs[idx][b])
}

#[inline]
fn hamta_kil_d_band_direct(
    cache: &mut FastCache<4, KilDCacheEntry>,
    beta: f64,
    th_s: f64,
    th_r: f64,
    v_k: f64,
    v_m: f64,
    c_m_s: f64,
    b: usize,
    sqrt_f_b: f64,
    omega_b: f64,
    qs_b: f64,
    qr_b: f64,
) -> Result<C64, String> {
    let key = [th_s.to_bits(), th_r.to_bits(), v_k.to_bits(), v_m.to_bits()];
    let idx = if let Some(pos) = cache.find(&key) {
        pos
    } else {
        let kil = Kil::rata_stralar(beta, th_s, th_r, v_k, v_m, c_m_s)?;
        let prep = KilPrepD::ny(&kil)?;
        cache.insert(key, KilDCacheEntry { prep, valid_mask: 0 })
    };
    Ok(kil_d_band(cache, idx, b, sqrt_f_b, omega_b, qs_b, qr_b))
}

#[inline]
fn hamta_slot_kil_d(
    cache: &mut FastCache<4, KilDCacheEntry>,
    kil: &Kil,
) -> Result<usize, String> {
    let key = [
        kil.theta_s_rad.to_bits(),
        kil.theta_r_rad.to_bits(),
        kil.vag_kalla_m.to_bits(),
        kil.vag_mottagare_m.to_bits(),
    ];
    if let Some(pos) = cache.find(&key) {
        return Ok(pos);
    }
    let prep = KilPrepD::ny(kil)?;
    Ok(cache.insert(key, KilDCacheEntry { prep, valid_mask: 0 }))
}

#[inline]
fn kil_d_band(
    cache: &mut FastCache<4, KilDCacheEntry>,
    idx: usize,
    b: usize,
    sqrt_f_b: f64,
    omega_b: f64,
    qs_b: f64,
    qr_b: f64,
) -> C64 {
    let entry = &mut cache.poster[idx].1;
    let bit = 1_u32 << b;
    if (entry.valid_mask & bit) == 0 {
        let val = entry.prep.d_band_real_q(sqrt_f_b, omega_b, qs_b, qr_b);
        cache.arrs[idx][b] = val;
        entry.valid_mask |= bit;
        return val;
    }
    cache.arrs[idx][b]
}

fn delmodell4_och_7(
    frekvenser_hz: &[f64; ANTAL_BAND],
    f_lambda_skarm: &[f64; ANTAL_BAND],
    geo: &Terranggeometri,
    form: Skarmform,
    vader: &Vader,
    c_m_s: f64,
    imp: &mut ImpedansCache,
    buf: &mut Nord2000Buf,
    band_mask: u32,
) -> Result<[f64; ANTAL_BAND], String> {
    let n = geo.x_m.len();
    let t = form.index_kant;
    if !(0 < t && form.index_w1 < t && t < form.index_w2 && form.index_w2 <= n - 1) {
        return Err("Skärmen kräver index W₁ < T < W₂.".to_string());
    }
    let (x_t, z_t) = (geo.x_m[t], geo.z_m[t]);
    if !(geo.x_s_m < x_t && x_t < geo.x_r_m) {
        return Err("Skärmkanten ska ligga mellan källan och mottagaren.".to_string());
    }
    let (x_1, z_1) = (geo.x_m[form.index_w1], geo.z_m[form.index_w1]);
    let (x_2, z_2) = (geo.x_m[form.index_w2], geo.z_m[form.index_w2]);
    let beta1 = vinkel_fran_lodlinjen_rad(z_1 - z_t, x_t - x_1);
    let beta2 = vinkel_fran_lodlinjen_rad(z_2 - z_t, x_2 - x_t);
    let beta = 2.0 * PI - beta1 - beta2;
    let theta1 = vinkel_fran_lodlinjen_rad(geo.z_s_m - z_t, x_t - geo.x_s_m);
    let theta2 = vinkel_fran_lodlinjen_rad(geo.z_r_m - z_t, geo.x_r_m - x_t);
    let theta_s0 = 2.0 * PI - theta1 - beta2;
    let theta_r0 = theta2 - beta2;
    let r_st = langd(geo.x_s_m, geo.z_s_m, x_t, z_t);
    let r_tr = langd(x_t, z_t, geo.x_r_m, geo.z_r_m);
    let kil_ff = Kil::rata_stralar(beta, theta_s0, theta_r0, r_st, r_tr, c_m_s)?;
    let kil_ff_prep = KilPrep::ny(&kil_ff)?;

    let sigma = &geo.flodesresistivitet_knsm4;
    let ben_s = bygg_kilben_omvand(&geo.x_m[..=t], &geo.z_m[..=t], &sigma[..t], t - form.index_w1, buf)?;
    let ben_r = bygg_kilben(
        &geo.x_m[t..],
        &geo.z_m[t..],
        &sigma[t..n - 1],
        form.index_w2 - t,
        buf,
    )?;

    let h_max1 = storsta_hojd_m(x_t - geo.x_s_m);
    let h_max2 = storsta_hojd_m(geo.x_r_m - x_t);
    buf.geom_1.clear();
    for i in 0..form.index_w1 {
        let (xa, za, xb, zb) = (geo.x_m[i], geo.z_m[i], geo.x_m[i + 1], geo.z_m[i + 1]);
        let v = segmentvariabler(geo.x_s_m, geo.z_s_m, x_t, z_t, xa, za, xb, zb)?;
        let fak = hojdmodifierare(v.h_s_m, geo.h_s_m.min(h_max1))
            * hojdmodifierare(v.h_r_m, h_max1);
        if fak <= 0.0 {
            continue;
        }
        let (xbild, zbild) = bildpunkt(xa, za, xb, zb, geo.x_s_m, geo.z_s_m)?;
        let th_b = vinkel_fran_lodlinjen_rad(zbild - z_t, x_t - xbild);
        buf.geom_1.push(forbered_segment(
            frekvenser_hz, v, fak, sigma[i], geo.rahet_m[i], th_b, 0.0, c_m_s, imp,
        )?);
    }
    buf.geom_2.clear();
    for i in form.index_w2..n - 1 {
        let (xa, za, xb, zb) = (geo.x_m[i], geo.z_m[i], geo.x_m[i + 1], geo.z_m[i + 1]);
        let v = segmentvariabler(x_t, z_t, geo.x_r_m, geo.z_r_m, xa, za, xb, zb)?;
        let fak = hojdmodifierare(v.h_r_m, geo.h_r_m.min(h_max2))
            * hojdmodifierare(v.h_s_m, h_max2);
        if fak <= 0.0 {
            continue;
        }
        let (xbild, zbild) = bildpunkt(xa, za, xb, zb, geo.x_r_m, geo.z_r_m)?;
        let th_b = vinkel_fran_lodlinjen_rad(zbild - z_t, xbild - x_t);
        buf.geom_2.push(forbered_segment(
            frekvenser_hz, v, fak, sigma[i], geo.rahet_m[i], th_b, 0.0, c_m_s, imp,
        )?);
    }

    let (sqrt_f, omega_arr) = forbered_frekvenskonstanter(frekvenser_hz);
    let qs_arr = medelreflektion_kilben_alla_band(frekvenser_hz, &omega_arr, &ben_s, c_m_s, imp, band_mask)?;
    let qr_arr = medelreflektion_kilben_alla_band(frekvenser_hz, &omega_arr, &ben_r, c_m_s, imp, band_mask)?;
    buf.kil4_cache.clear();

    let geo7 = spridningsgeometri(geo.x_s_m, geo.z_s_m, geo.x_r_m, geo.z_r_m, x_t, z_t)?;
    let no_turb = vader.cv2 == 0.0 && vader.ct2 == 0.0;
    let mut dead_1 = 0_u64;
    let mut dead_2 = 0_u64;
    let mut dl4 = [0.0; ANTAL_BAND];
    let mut pg_arr = [0.0; ANTAL_BAND];
    for b in 0..ANTAL_BAND {
        if (band_mask & (1 << b)) == 0 {
            continue;
        }
        let f = frekvenser_hz[b];
        let p_ff = kil_ff_prep.tryck_band_real_q(sqrt_f[b], omega_arr[b], qs_arr[b], qr_arr[b]);
        let p_scr = p_ff.abs() * geo.r_sr_m;

        buf.sidor_1.clear();
        buf.vb_1.clear();
        for (si, seg) in buf.geom_1.iter().enumerate() {
            let s = if si < 64 && (dead_1 & (1 << si)) != 0 {
                None
            } else {
                let res = marksida_homogen_prep_band(
                    frekvenser_hz, &omega_arr, f_lambda_skarm[b], b, seg, vader, no_turb, c_m_s, imp,
                )?;
                if res.is_none() && si < 64 {
                    dead_1 |= 1 << si;
                }
                res
            };
            buf.vb_1.push(s.map_or(0.0, |m| m.vikt_bis));
            buf.sidor_1.push(s);
        }
        buf.sidor_2.clear();
        buf.vb_2.clear();
        for (si, seg) in buf.geom_2.iter().enumerate() {
            let s = if si < 64 && (dead_2 & (1 << si)) != 0 {
                None
            } else {
                let res = marksida_homogen_prep_band(
                    frekvenser_hz, &omega_arr, f_lambda_skarm[b], b, seg, vader, no_turb, c_m_s, imp,
                )?;
                if res.is_none() && si < 64 {
                    dead_2 |= 1 << si;
                }
                res
            };
            buf.vb_2.push(s.map_or(0.0, |m| m.vikt_bis));
            buf.sidor_2.push(s);
        }
        let (w_q1, w_q2) = normerade_vikter_av1849_in_buf(&buf.vb_1, &buf.vb_2, &mut buf.wp_1, &mut buf.wp_2);
        buf.par_1.clear();
        for (&s_opt, &w) in buf.sidor_1.iter().zip(buf.wp_1.iter()) {
            if w > 0.0 {
                if let Some(m) = s_opt {
                    buf.par_1.push((m, w));
                }
            }
        }
        buf.par_2.clear();
        for (&s_opt, &w) in buf.sidor_2.iter().zip(buf.wp_2.iter()) {
            if w > 0.0 {
                if let Some(m) = s_opt {
                    buf.par_2.push((m, w));
                }
            }
        }
        if buf.par_1.is_empty() {
            buf.par_1.push((
                neutral_sida(kil_ff.vag_kalla_m, theta1, kil_ff.gangtid_kalla_s),
                1.0,
            ));
        }
        if buf.par_2.is_empty() {
            buf.par_2.push((
                neutral_sida(kil_ff.vag_mottagare_m, theta2, kil_ff.gangtid_mottagare_s),
                1.0,
            ));
        }

        let sf_b = sqrt_f[b];
        let om_b = omega_arr[b];
        let qs_b = qs_arr[b];
        let qr_b = qr_arr[b];
        let single_comb = buf.par_1.len() == 1 && buf.par_2.len() == 1;
        let mut lg_pg_sq = 0.0;
        let mut single_pg_sq = 0.0;
        for &(ref s1, w1) in &buf.par_1 {
            let theta_si = 2.0 * PI - s1.vinkel_bild_rad - beta2;
            let (r1s, r2s) = (s1.vag_direkt_m, s1.vag_reflekterad_m);
            for &(ref s2, w2) in &buf.par_2 {
                let theta_ri = s2.vinkel_bild_rad - beta2;
                let (r1r, r2r) = (s2.vag_direkt_m, s2.vag_reflekterad_m);
                let p1 = hamta_kil_p_band(
                    &mut buf.kil4_cache, beta, theta_s0, theta_r0, r1s, r1r, c_m_s, b, sf_b, om_b, qs_b, qr_b,
                )?;
                let p2 = hamta_kil_p_band(
                    &mut buf.kil4_cache, beta, theta_si, theta_r0, r2s, r1r, c_m_s, b, sf_b, om_b, qs_b, qr_b,
                )?;
                let p3 = hamta_kil_p_band(
                    &mut buf.kil4_cache, beta, theta_s0, theta_ri, r1s, r2r, c_m_s, b, sf_b, om_b, qs_b, qr_b,
                )?;
                let p4 = hamta_kil_p_band(
                    &mut buf.kil4_cache, beta, theta_si, theta_ri, r2s, r2r, c_m_s, b, sf_b, om_b, qs_b, qr_b,
                )?;
                let (f2, f3, f4) = koherenser_tva_sidor(f, s1, s2);
                let p_g_sq = markfaktor_basmodell_sq(
                    p1,
                    p2,
                    p3,
                    p4,
                    s1.reflektion,
                    s2.reflektion,
                    w_q1,
                    w_q2,
                    f2,
                    f3,
                    f4,
                    s1.inkoherent,
                    s2.inkoherent,
                )?;
                if !(p_g_sq > 0.0) {
                    return Err("Markfaktorn |p_G| blev 0 i delmodell 4.".to_string());
                }
                if single_comb && w1 == 1.0 && w2 == 1.0 {
                    single_pg_sq = p_g_sq;
                } else {
                    lg_pg_sq += w1 * w2 * p_g_sq.ln();
                }
            }
        }
        let pg_tot_sq = if single_pg_sq > 0.0 {
            single_pg_sq
        } else {
            lg_pg_sq.exp()
        };
        if !(p_scr > 0.0) {
            return Err("Skärmens tryck |p_SCR| blev 0 i delmodell 4.".to_string());
        }
        if !no_turb {
            pg_arr[b] = pg_tot_sq.sqrt();
        }
        dl4[b] = 10.0 * (p_scr * p_scr * pg_tot_sq).log10();
    }

    if no_turb {
        return Ok(dl4);
    }
    let dl7 = turbulensspridning_band_db(frekvenser_hz, geo7, vader, c_m_s, &pg_arr, band_mask)?;
    let mut tot = [0.0; ANTAL_BAND];
    for b in 0..ANTAL_BAND {
        if (band_mask & (1 << b)) != 0 {
            tot[b] = energisumma_db(dl4[b], dl7[b]);
        }
    }
    Ok(tot)
}

// ========================================================================= Delmodell 5

#[inline]
fn hamta_tva_band<const N: usize>(
    cache: &mut FastCache<N, TvaCacheEntry>,
    key: [u64; N],
    kil1_cache: &mut FastCache<4, KilDCacheEntry>,
    kil2_cache: &mut FastCache<4, KilDCacheEntry>,
    b: usize,
    sqrt_f_b: f64,
    omega_b: f64,
    q1s_b: f64,
    q1r_b: f64,
    q2s_b: f64,
    q2r_b: f64,
    bygg_kanter: impl FnOnce() -> Result<TvaKanter, String>,
    viktigast: Viktigast,
    skala_faktor: f64,
) -> Result<C64, String> {
    let idx = if let Some(pos) = cache.find(&key) {
        pos
    } else {
        let g = bygg_kanter()?;
        let (k1, k2) = delkilar(&g, viktigast);
        let i1 = hamta_slot_kil_d(kil1_cache, &k1)?;
        let i2 = hamta_slot_kil_d(kil2_cache, &k2)?;
        let tau_tot = g.gangtid_s();
        let skala = skala_faktor / g.vag_m();
        cache.insert(
            key,
            TvaCacheEntry {
                tau_tot,
                skala,
                i1,
                i2,
                valid_mask: 0,
            },
        )
    };
    let entry = &mut cache.poster[idx].1;
    let bit = 1_u32 << b;
    if (entry.valid_mask & bit) == 0 {
        let d1_b = kil_d_band(kil1_cache, entry.i1, b, sqrt_f_b, omega_b, q1s_b, q1r_b);
        let d2_b = kil_d_band(kil2_cache, entry.i2, b, sqrt_f_b, omega_b, q2s_b, q2r_b);
        let (s, c) = (omega_b * entry.tau_tot).sin_cos();
        let val = (d1_b * d2_b) * C64::new(c * entry.skala, s * entry.skala);
        cache.arrs[idx][b] = val;
        entry.valid_mask |= bit;
        return Ok(val);
    }
    Ok(cache.arrs[idx][b])
}

fn delmodell5_och_7(
    frekvenser_hz: &[f64; ANTAL_BAND],
    f_lambda_skarm: &[f64; ANTAL_BAND],
    geo: &Terranggeometri,
    form: Skarmform,
    index_sekundar_kant: usize,
    vader: &Vader,
    c_m_s: f64,
    imp: &mut ImpedansCache,
    buf: &mut Nord2000Buf,
    band_mask: u32,
) -> Result<[f64; ANTAL_BAND], String> {
    let primar = form.index_kant;
    let (index_t1, index_t2, viktigast) = if primar < index_sekundar_kant {
        (primar, index_sekundar_kant, Viktigast::Forsta)
    } else {
        (index_sekundar_kant, primar, Viktigast::Andra)
    };
    let n = geo.x_m.len();
    if !(form.index_w1 < index_t1 && index_t1 < index_t2 && index_t2 < form.index_w2 && form.index_w2 <= n - 1) {
        return Err("Delmodell 5 kräver W₁ < T₁ < T₂ < W₂.".to_string());
    }
    let (x_1, z_1) = (geo.x_m[form.index_w1], geo.z_m[form.index_w1]);
    let (x_t1, z_t1) = (geo.x_m[index_t1], geo.z_m[index_t1]);
    let (x_t2, z_t2) = (geo.x_m[index_t2], geo.z_m[index_t2]);
    let (x_2, z_2) = (geo.x_m[form.index_w2], geo.z_m[form.index_w2]);
    if !(geo.x_s_m < x_t1 && x_t2 < geo.x_r_m) {
        return Err("Skärmkanterna ska ligga mellan källan och mottagaren.".to_string());
    }
    let beta11 = vinkel_fran_lodlinjen_rad(z_1 - z_t1, x_t1 - x_1);
    let beta12 = vinkel_fran_lodlinjen_rad(z_t2 - z_t1, x_t2 - x_t1);
    let theta11 = vinkel_fran_lodlinjen_rad(geo.z_s_m - z_t1, x_t1 - geo.x_s_m);
    let theta12 = beta12.max(vinkel_fran_lodlinjen_rad(geo.z_r_m - z_t1, geo.x_r_m - x_t1));
    let beta21 = vinkel_fran_lodlinjen_rad(z_t1 - z_t2, x_t2 - x_t1);
    let beta22 = vinkel_fran_lodlinjen_rad(z_2 - z_t2, x_2 - x_t2);
    let theta21 = beta21.max(vinkel_fran_lodlinjen_rad(geo.z_s_m - z_t2, x_t2 - geo.x_s_m));
    let theta22 = vinkel_fran_lodlinjen_rad(geo.z_r_m - z_t2, geo.x_r_m - x_t2);

    let beta1 = 2.0 * PI - beta11 - beta12;
    let beta2 = 2.0 * PI - beta21 - beta22;
    let theta_1s0 = 2.0 * PI - theta11 - beta12;
    let theta_1r0 = theta12 - beta12;
    let theta_2s0 = 2.0 * PI - theta21 - beta22;
    let theta_2r0 = theta22 - beta22;

    let r_st1 = langd(geo.x_s_m, geo.z_s_m, x_t1, z_t1);
    let r_t1t2 = langd(x_t1, z_t1, x_t2, z_t2);
    let r_t2r = langd(x_t2, z_t2, geo.x_r_m, geo.z_r_m);
    let kanter = TvaKanter::rata_stralar(
        beta1, theta_1s0, theta_1r0, beta2, theta_2s0, theta_2r0, r_st1, r_t1t2, r_t2r, c_m_s,
    )?;

    let sigma = &geo.flodesresistivitet_knsm4;
    let ben_s = bygg_kilben_omvand(
        &geo.x_m[..=index_t1],
        &geo.z_m[..=index_t1],
        &sigma[..index_t1],
        index_t1 - form.index_w1,
        buf,
    )?;
    let ben_m = bygg_kilben(
        &geo.x_m[index_t1..=index_t2],
        &geo.z_m[index_t1..=index_t2],
        &sigma[index_t1..index_t2],
        index_t2 - index_t1,
        buf,
    )?;
    let ben_r = bygg_kilben(
        &geo.x_m[index_t2..],
        &geo.z_m[index_t2..],
        &sigma[index_t2..n - 1],
        form.index_w2 - index_t2,
        buf,
    )?;
    let d12 = langd(x_t1, z_t1, x_t2, z_t2);
    let d_sgrg = langd(geo.x_m[0], geo.z_m[0], geo.x_m[n - 1], geo.z_m[n - 1]);
    let r12 = d12 / d_sgrg;
    let r_qm = if r12 <= R12_SMAL {
        1.0
    } else if r12 >= R12_BRED {
        0.0
    } else {
        1.0 - (r12 - R12_SMAL) / (R12_BRED - R12_SMAL)
    };

    let h_max1 = storsta_hojd_m(x_t1 - geo.x_s_m);
    let h_max2 = storsta_hojd_m(geo.x_r_m - x_t2);
    buf.geom_1.clear();
    for i in 0..form.index_w1 {
        let (xa, za, xb, zb) = (geo.x_m[i], geo.z_m[i], geo.x_m[i + 1], geo.z_m[i + 1]);
        let v = segmentvariabler(geo.x_s_m, geo.z_s_m, x_t1, z_t1, xa, za, xb, zb)?;
        let fak = hojdmodifierare(v.h_s_m, geo.h_s_m.min(h_max1))
            * hojdmodifierare(v.h_r_m, h_max1);
        if fak <= 0.0 {
            continue;
        }
        let (xbild, zbild) = bildpunkt(xa, za, xb, zb, geo.x_s_m, geo.z_s_m)?;
        let th_b = vinkel_fran_lodlinjen_rad(zbild - z_t1, x_t1 - xbild);
        buf.geom_1.push(forbered_segment(
            frekvenser_hz, v, fak, sigma[i], geo.rahet_m[i], th_b, 0.0, c_m_s, imp,
        )?);
    }
    buf.geom_2.clear();
    for i in form.index_w2..n - 1 {
        let (xa, za, xb, zb) = (geo.x_m[i], geo.z_m[i], geo.x_m[i + 1], geo.z_m[i + 1]);
        let v = segmentvariabler(x_t2, z_t2, geo.x_r_m, geo.z_r_m, xa, za, xb, zb)?;
        let fak = hojdmodifierare(v.h_r_m, geo.h_r_m.min(h_max2))
            * hojdmodifierare(v.h_s_m, h_max2);
        if fak <= 0.0 {
            continue;
        }
        let (xbild, zbild) = bildpunkt(xa, za, xb, zb, geo.x_r_m, geo.z_r_m)?;
        let th_b = vinkel_fran_lodlinjen_rad(zbild - z_t2, xbild - x_t2);
        buf.geom_2.push(forbered_segment(
            frekvenser_hz, v, fak, sigma[i], geo.rahet_m[i], th_b, 0.0, c_m_s, imp,
        )?);
    }

    let (sqrt_f, omega_arr) = forbered_frekvenskonstanter(frekvenser_hz);
    let qs_arr = medelreflektion_kilben_alla_band(frekvenser_hz, &omega_arr, &ben_s, c_m_s, imp, band_mask)?;
    let qm0_arr = medelreflektion_kilben_alla_band(frekvenser_hz, &omega_arr, &ben_m, c_m_s, imp, band_mask)?;
    let mut qm_arr = [0.0; ANTAL_BAND];
    for b in 0..ANTAL_BAND {
        if (band_mask & (1 << b)) != 0 {
            qm_arr[b] = (1.0 - r_qm) * qm0_arr[b] + r_qm * Q_HARD;
        }
    }
    let qr_arr = medelreflektion_kilben_alla_band(frekvenser_hz, &omega_arr, &ben_r, c_m_s, imp, band_mask)?;

    let (k0_1, k0_2) = delkilar(&kanter, viktigast);
    let k0_p1 = KilPrepD::ny(&k0_1)?;
    let k0_p2 = KilPrepD::ny(&k0_2)?;
    let inv_k0_r = 1.0 / kanter.vag_m();

    buf.kil1_cache.clear();
    buf.kil2_cache.clear();
    buf.tva_cache4.clear();

    let geo7 = spridningsgeometri_tva_kanter(
        geo.x_s_m, geo.z_s_m, geo.x_r_m, geo.z_r_m, x_t1, z_t1, x_t2, z_t2,
    )?;
    let no_turb = vader.cv2 == 0.0 && vader.ct2 == 0.0;
    let mut dead_1 = 0_u64;
    let mut dead_2 = 0_u64;
    let mut dl5 = [0.0; ANTAL_BAND];
    let mut pg_arr = [0.0; ANTAL_BAND];
    for b in 0..ANTAL_BAND {
        if (band_mask & (1 << b)) == 0 {
            continue;
        }
        let f = frekvenser_hz[b];
        let d1_0 = k0_p1.d_band_real_q(sqrt_f[b], omega_arr[b], qs_arr[b], qm_arr[b]);
        let d2_0 = k0_p2.d_band_real_q(sqrt_f[b], omega_arr[b], qm_arr[b], qr_arr[b]);
        let p_scr = d1_0.abs() * d2_0.abs() * inv_k0_r * FAKTOR_TJOCK_SKARM * geo.r_sr_m;
        if !(p_scr > 0.0) {
            return Err("Skärmens tryck |p_SCR| blev 0 i delmodell 5.".to_string());
        }

        buf.sidor_1.clear();
        buf.vb_1.clear();
        for (si, seg) in buf.geom_1.iter().enumerate() {
            let s = if si < 64 && (dead_1 & (1 << si)) != 0 {
                None
            } else {
                let res = marksida_homogen_prep_band(
                    frekvenser_hz, &omega_arr, f_lambda_skarm[b], b, seg, vader, no_turb, c_m_s, imp,
                )?;
                if res.is_none() && si < 64 {
                    dead_1 |= 1 << si;
                }
                res
            };
            buf.vb_1.push(s.map_or(0.0, |m| m.vikt_bis));
            buf.sidor_1.push(s);
        }
        buf.sidor_2.clear();
        buf.vb_2.clear();
        for (si, seg) in buf.geom_2.iter().enumerate() {
            let s = if si < 64 && (dead_2 & (1 << si)) != 0 {
                None
            } else {
                let res = marksida_homogen_prep_band(
                    frekvenser_hz, &omega_arr, f_lambda_skarm[b], b, seg, vader, no_turb, c_m_s, imp,
                )?;
                if res.is_none() && si < 64 {
                    dead_2 |= 1 << si;
                }
                res
            };
            buf.vb_2.push(s.map_or(0.0, |m| m.vikt_bis));
            buf.sidor_2.push(s);
        }
        let (w_q1, w_q2) = normerade_vikter_av1849_in_buf(&buf.vb_1, &buf.vb_2, &mut buf.wp_1, &mut buf.wp_2);
        buf.par_1.clear();
        for (&s_opt, &w) in buf.sidor_1.iter().zip(buf.wp_1.iter()) {
            if w > 0.0 {
                if let Some(m) = s_opt {
                    buf.par_1.push((m, w));
                }
            }
        }
        buf.par_2.clear();
        for (&s_opt, &w) in buf.sidor_2.iter().zip(buf.wp_2.iter()) {
            if w > 0.0 {
                if let Some(m) = s_opt {
                    buf.par_2.push((m, w));
                }
            }
        }
        if buf.par_1.is_empty() {
            buf.par_1.push((
                neutral_sida(kanter.vag_kalla_m, theta11, kanter.gangtid_kalla_s),
                1.0,
            ));
        }
        if buf.par_2.is_empty() {
            buf.par_2.push((
                neutral_sida(kanter.vag_mottagare_m, theta22, kanter.gangtid_mottagare_s),
                1.0,
            ));
        }

        let sf_b = sqrt_f[b];
        let om_b = omega_arr[b];
        let qs_b = qs_arr[b];
        let qm_b = qm_arr[b];
        let qr_b = qr_arr[b];

        let pg_tot_sq = if buf.par_1.len() == 1 && buf.par_2.len() == 1 {
            let (ref s1, w1) = buf.par_1[0];
            let (ref s2, w2) = buf.par_2[0];
            let theta_1si = 2.0 * PI - s1.vinkel_bild_rad - beta12;
            let (r1s, r2s) = (s1.vag_direkt_m, s1.vag_reflekterad_m);
            let theta_2ri = s2.vinkel_bild_rad - beta22;
            let (r1r, r2r) = (s2.vag_direkt_m, s2.vag_reflekterad_m);
            let (d1_1, d2_1, d1_2, d2_2, d1_3, d2_3, d1_4, d2_4) = match viktigast {
                Viktigast::Forsta => {
                    let d2_1 = if r1r == r_t2r {
                        d2_0
                    } else {
                        hamta_kil_d_band_direct(
                            &mut buf.kil2_cache, beta2, theta_2s0, theta_2r0, r_t1t2, r1r, c_m_s, b, sf_b, om_b, qm_b, qr_b,
                        )?
                    };
                    let d2_3 = hamta_kil_d_band_direct(
                        &mut buf.kil2_cache, beta2, theta_2s0, theta_2ri, r_t1t2, r2r, c_m_s, b, sf_b, om_b, qm_b, qr_b,
                    )?;
                    let vmr1 = r_t1t2 + r1r;
                    let vmr2 = r_t1t2 + r2r;
                    let d1_1 = if r1s == r_st1 && r1r == r_t2r {
                        d1_0
                    } else {
                        hamta_kil_d_band_direct(
                            &mut buf.kil1_cache, beta1, theta_1s0, theta_1r0, r1s, vmr1, c_m_s, b, sf_b, om_b, qs_b, qm_b,
                        )?
                    };
                    let d1_2 = hamta_kil_d_band_direct(
                        &mut buf.kil1_cache, beta1, theta_1si, theta_1r0, r2s, vmr1, c_m_s, b, sf_b, om_b, qs_b, qm_b,
                    )?;
                    let d1_3 = hamta_kil_d_band_direct(
                        &mut buf.kil1_cache, beta1, theta_1s0, theta_1r0, r1s, vmr2, c_m_s, b, sf_b, om_b, qs_b, qm_b,
                    )?;
                    let d1_4 = hamta_kil_d_band_direct(
                        &mut buf.kil1_cache, beta1, theta_1si, theta_1r0, r2s, vmr2, c_m_s, b, sf_b, om_b, qs_b, qm_b,
                    )?;
                    (d1_1, d2_1, d1_2, d2_1, d1_3, d2_3, d1_4, d2_3)
                }
                Viktigast::Andra => {
                    let d1_1 = if r1s == r_st1 {
                        d1_0
                    } else {
                        hamta_kil_d_band_direct(
                            &mut buf.kil1_cache, beta1, theta_1s0, theta_1r0, r1s, r_t1t2, c_m_s, b, sf_b, om_b, qs_b, qm_b,
                        )?
                    };
                    let d1_2 = hamta_kil_d_band_direct(
                        &mut buf.kil1_cache, beta1, theta_1si, theta_1r0, r2s, r_t1t2, c_m_s, b, sf_b, om_b, qs_b, qm_b,
                    )?;
                    let vsm1 = r1s + r_t1t2;
                    let vsm2 = r2s + r_t1t2;
                    let d2_1 = if r1s == r_st1 && r1r == r_t2r {
                        d2_0
                    } else {
                        hamta_kil_d_band_direct(
                            &mut buf.kil2_cache, beta2, theta_2s0, theta_2r0, vsm1, r1r, c_m_s, b, sf_b, om_b, qm_b, qr_b,
                        )?
                    };
                    let d2_2 = hamta_kil_d_band_direct(
                        &mut buf.kil2_cache, beta2, theta_2s0, theta_2r0, vsm2, r1r, c_m_s, b, sf_b, om_b, qm_b, qr_b,
                    )?;
                    let d2_3 = hamta_kil_d_band_direct(
                        &mut buf.kil2_cache, beta2, theta_2s0, theta_2ri, vsm1, r2r, c_m_s, b, sf_b, om_b, qm_b, qr_b,
                    )?;
                    let d2_4 = hamta_kil_d_band_direct(
                        &mut buf.kil2_cache, beta2, theta_2s0, theta_2ri, vsm2, r2r, c_m_s, b, sf_b, om_b, qm_b, qr_b,
                    )?;
                    (d1_1, d2_1, d1_2, d2_2, d1_1, d2_3, d1_2, d2_4)
                }
            };
            let d12_1 = d1_1 * d2_1;
            if d12_1.re == 0.0 && d12_1.im == 0.0 {
                return Err("Det diffrakterade trycket p₁ är 0.".to_string());
            }
            let inv_d12_1 = C64::ONE / d12_1;
            let r_1 = r1s + r_t1t2 + r1r;
            let r_2 = r2s + r_t1t2 + r1r;
            let r_3 = r1s + r_t1t2 + r2r;
            let r_4 = r2s + r_t1t2 + r2r;
            let (s_p1, c_p1) = (om_b * s1.gangtidsskillnad_s).sin_cos();
            let (s_p2, c_p2) = (om_b * s2.gangtidsskillnad_s).sin_cos();
            let ph1 = C64::new(c_p1, s_p1);
            let ph2 = C64::new(c_p2, s_p2);
            let ph12 = ph1 * ph2;
            let u2 = (d1_2 * d2_2) * inv_d12_1 * ph1 * (r_1 / r_2);
            let u3 = (d1_3 * d2_3) * inv_d12_1 * ph2 * (r_1 / r_3);
            let u4 = (d1_4 * d2_4) * inv_d12_1 * ph12 * (r_1 / r_4);
            let (f2, f3, f4) = koherenser_tva_sidor(f, s1, s2);
            let q1 = s1.reflektion;
            let q2 = s2.reflektion;
            let koh = 1.0 + (f2 * w_q1) * q1 * u2 + (f3 * w_q2) * q2 * u3 + (f4 * w_q1 * w_q2) * q1 * q2 * u4;
            let r1w = s1.inkoherent * w_q1;
            let r2w = s2.inkoherent * w_q2;
            let r12w = r1w * r2w;
            let inkoherent = (1.0 - f2 * f2) * (r1w * r1w) * u2.abs2()
                + (1.0 - f3 * f3) * (r2w * r2w) * u3.abs2()
                + (1.0 - f4 * f4) * (r12w * r12w) * u4.abs2();
            let p_g_sq = koh.abs2() + inkoherent;
            if !(p_g_sq > 0.0) {
                return Err("Markfaktorn |p_G| blev 0 i delmodell 5.".to_string());
            }
            if w1 == 1.0 && w2 == 1.0 {
                p_g_sq
            } else {
                (w1 * w2 * p_g_sq.ln()).exp()
            }
        } else {
            let mut tryck = |th_1s: f64, th_2r: f64, vs: f64, vr: f64| -> Result<C64, String> {
                let key = [th_1s.to_bits(), th_2r.to_bits(), vs.to_bits(), vr.to_bits()];
                hamta_tva_band(
                    &mut buf.tva_cache4,
                    key,
                    &mut buf.kil1_cache,
                    &mut buf.kil2_cache,
                    b,
                    sf_b,
                    om_b,
                    qs_b,
                    qm_b,
                    qm_b,
                    qr_b,
                    || {
                        TvaKanter::rata_stralar(
                            beta1, th_1s, theta_1r0, beta2, theta_2s0, th_2r, vs, r_t1t2, vr, c_m_s,
                        )
                    },
                    viktigast,
                    FAKTOR_TJOCK_SKARM,
                )
            };

            let mut lg_pg_sq = 0.0;
            for &(ref s1, w1) in &buf.par_1 {
                let theta_1si = 2.0 * PI - s1.vinkel_bild_rad - beta12;
                let (r1s, r2s) = (s1.vag_direkt_m, s1.vag_reflekterad_m);
                for &(ref s2, w2) in &buf.par_2 {
                    let theta_2ri = s2.vinkel_bild_rad - beta22;
                    let (r1r, r2r) = (s2.vag_direkt_m, s2.vag_reflekterad_m);
                    let p1 = tryck(theta_1s0, theta_2r0, r1s, r1r)?;
                    let p2 = tryck(theta_1si, theta_2r0, r2s, r1r)?;
                    let p3 = tryck(theta_1s0, theta_2ri, r1s, r2r)?;
                    let p4 = tryck(theta_1si, theta_2ri, r2s, r2r)?;
                    let (f2, f3, f4) = koherenser_tva_sidor(f, s1, s2);
                    let p_g_sq = markfaktor_basmodell_sq(
                        p1,
                        p2,
                        p3,
                        p4,
                        s1.reflektion,
                        s2.reflektion,
                        w_q1,
                        w_q2,
                        f2,
                        f3,
                        f4,
                        s1.inkoherent,
                        s2.inkoherent,
                    )?;
                    if !(p_g_sq > 0.0) {
                        return Err("Markfaktorn |p_G| blev 0 i delmodell 5.".to_string());
                    }
                    lg_pg_sq += w1 * w2 * p_g_sq.ln();
                }
            }
            lg_pg_sq.exp()
        };
        if !no_turb {
            pg_arr[b] = pg_tot_sq.sqrt();
        }
        dl5[b] = 10.0 * (p_scr * p_scr * pg_tot_sq).log10();
    }

    if no_turb {
        return Ok(dl5);
    }
    let dl7 = turbulensspridning_band_db(frekvenser_hz, geo7, vader, c_m_s, &pg_arr, band_mask)?;
    let mut tot = [0.0; ANTAL_BAND];
    for b in 0..ANTAL_BAND {
        if (band_mask & (1 << b)) != 0 {
            tot[b] = energisumma_db(dl5[b], dl7[b]);
        }
    }
    Ok(tot)
}

// ========================================================================= Delmodell 6

const STRALAR_2_TILL_8: [(bool, bool, bool); 7] = [
    (true, false, false),
    (false, false, true),
    (true, false, true),
    (false, true, false),
    (true, true, false),
    (false, true, true),
    (true, true, true),
];

#[derive(Debug, Clone, Copy)]
struct Yta6 {
    sida: Marksida,
    vinkel_1_rad: f64,
    vinkel_2_rad: f64,
    neutral: bool,
    seg_id: u8,
}

fn delmodell6_och_7(
    frekvenser_hz: &[f64; ANTAL_BAND],
    f_lambda_skarm: &[f64; ANTAL_BAND],
    geo: &Terranggeometri,
    tolkning: &Terrangtolkning,
    vader: &Vader,
    c_m_s: f64,
    imp: &mut ImpedansCache,
    buf: &mut Nord2000Buf,
    band_mask: u32,
) -> Result<[f64; ANTAL_BAND], String> {
    let (Some(primar_form), Some(sekundar_form)) = (tolkning.primar_form, tolkning.sekundar_form) else {
        return Err("Delmodell 6 kräver en primär och en sekundär skärm.".to_string());
    };
    let (forsta, andra, viktigast) = if primar_form.index_kant < sekundar_form.index_kant {
        (primar_form, sekundar_form, Viktigast::Forsta)
    } else {
        (sekundar_form, primar_form, Viktigast::Andra)
    };
    let n = geo.x_m.len();
    for form in [forsta, andra] {
        if !(form.index_w1 < form.index_kant && form.index_kant < form.index_w2 && form.index_w2 <= n - 1) {
            return Err("En skärmform kräver index W₁ < T < W₂.".to_string());
        }
    }
    if forsta.index_w2 > andra.index_w1 {
        return Err("Delmodell 6 kräver två skilda skärmformer i ordning.".to_string());
    }
    let t1_idx = forsta.index_kant;
    let t2_idx = andra.index_kant;
    let (x_t1, z_t1) = (geo.x_m[t1_idx], geo.z_m[t1_idx]);
    let (x_t2, z_t2) = (geo.x_m[t2_idx], geo.z_m[t2_idx]);
    if !(geo.x_s_m < x_t1 && x_t1 < x_t2 && x_t2 < geo.x_r_m) {
        return Err("Skärmkanterna ska ligga mellan källa och mottagare, T₁ före T₂.".to_string());
    }

    let beta_11 = vinkel_fran_lodlinjen_rad(
        geo.z_m[forsta.index_w1] - z_t1,
        x_t1 - geo.x_m[forsta.index_w1],
    );
    let beta_12 = vinkel_fran_lodlinjen_rad(
        geo.z_m[forsta.index_w2] - z_t1,
        geo.x_m[forsta.index_w2] - x_t1,
    );
    let beta_1 = 2.0 * PI - beta_11 - beta_12;

    let beta_21 = vinkel_fran_lodlinjen_rad(
        geo.z_m[andra.index_w1] - z_t2,
        x_t2 - geo.x_m[andra.index_w1],
    );
    let beta_22 = vinkel_fran_lodlinjen_rad(
        geo.z_m[andra.index_w2] - z_t2,
        geo.x_m[andra.index_w2] - x_t2,
    );
    let beta_2 = 2.0 * PI - beta_21 - beta_22;

    let vinkel_kallsida = |xt: f64, zt: f64, bm: f64, x: f64, z: f64| -> f64 {
        2.0 * PI - vinkel_fran_lodlinjen_rad(z - zt, xt - x) - bm
    };
    let vinkel_mott = |xt: f64, zt: f64, bm: f64, x: f64, z: f64| -> f64 {
        vinkel_fran_lodlinjen_rad(z - zt, x - xt) - bm
    };

    let theta_1s = vinkel_kallsida(x_t1, z_t1, beta_12, geo.x_s_m, geo.z_s_m);
    let theta_2r = vinkel_mott(x_t2, z_t2, beta_22, geo.x_r_m, geo.z_r_m);
    let andra_over = vertikalt_avstand_m(x_t1, z_t1, geo.x_r_m, geo.z_r_m, x_t2, z_t2)? > 0.0;
    let forsta_over = vertikalt_avstand_m(x_t2, z_t2, geo.x_s_m, geo.z_s_m, x_t1, z_t1)? > 0.0;
    let theta_1r = if andra_over {
        vinkel_mott(x_t1, z_t1, beta_12, x_t2, z_t2)
    } else {
        vinkel_mott(x_t1, z_t1, beta_12, geo.x_r_m, geo.z_r_m)
    };
    let theta_2s = if forsta_over {
        vinkel_kallsida(x_t2, z_t2, beta_22, x_t1, z_t1)
    } else {
        vinkel_kallsida(x_t2, z_t2, beta_22, geo.x_s_m, geo.z_s_m)
    };

    let r_st1 = langd(geo.x_s_m, geo.z_s_m, x_t1, z_t1);
    let r_t1t2 = langd(x_t1, z_t1, x_t2, z_t2);
    let r_t2r = langd(x_t2, z_t2, geo.x_r_m, geo.z_r_m);
    let k0 = TvaKanter::rata_stralar(
        beta_1, theta_1s, theta_1r, beta_2, theta_2s, theta_2r, r_st1, r_t1t2, r_t2r, c_m_s,
    )?;

    let sigma = &geo.flodesresistivitet_knsm4;
    let ben1s = bygg_kilben_omvand(
        &geo.x_m[..=t1_idx],
        &geo.z_m[..=t1_idx],
        &sigma[..t1_idx],
        t1_idx - forsta.index_w1,
        buf,
    )?;
    let ben1r = bygg_kilben(
        &geo.x_m[t1_idx..=t2_idx],
        &geo.z_m[t1_idx..=t2_idx],
        &sigma[t1_idx..t2_idx],
        forsta.index_w2 - t1_idx,
        buf,
    )?;
    let ben2s = bygg_kilben_omvand(
        &geo.x_m[t1_idx..=t2_idx],
        &geo.z_m[t1_idx..=t2_idx],
        &sigma[t1_idx..t2_idx],
        t2_idx - andra.index_w1,
        buf,
    )?;
    let ben2r = bygg_kilben(
        &geo.x_m[t2_idx..],
        &geo.z_m[t2_idx..],
        &sigma[t2_idx..n - 1],
        andra.index_w2 - t2_idx,
        buf,
    )?;

    let dh1 = (-vertikalt_avstand_m(
        x_t1,
        z_t1,
        x_t2,
        z_t2,
        geo.x_m[forsta.index_w2],
        geo.z_m[forsta.index_w2],
    )?)
    .max(0.0);
    let dh2 = (-vertikalt_avstand_m(
        x_t1,
        z_t1,
        x_t2,
        z_t2,
        geo.x_m[andra.index_w1],
        geo.z_m[andra.index_w1],
    )?)
    .max(0.0);
    let l_t1t2 = langd(x_t1, 0.0, x_t2, 0.0);
    if !(l_t1t2 > 0.0) {
        return Err("T₁ och T₂ ska ha olika x.".to_string());
    }
    let l_t1w12 = langd(x_t1, 0.0, geo.x_m[forsta.index_w2], dh1);
    let l_w12w21 = langd(geo.x_m[forsta.index_w2], dh1, geo.x_m[andra.index_w1], dh2);
    let l_w21t2 = langd(geo.x_m[andra.index_w1], dh2, x_t2, 0.0);
    let dl_norm = (l_t1w12 + l_w12w21 + l_w21t2 - l_t1t2) / l_t1t2;
    let delta_l0_norm = (1.0 + (5.0_f64.to_radians().tan()).powi(2)).sqrt() - 1.0;
    let r_qmtr = if dl_norm >= delta_l0_norm {
        0.0
    } else {
        1.0 - dl_norm / delta_l0_norm
    };
    let d_sgrg = langd(geo.x_m[0], geo.z_m[0], geo.x_m[n - 1], geo.z_m[n - 1]);
    let r12 = r_t1t2 / d_sgrg;
    let r_qm2edge = if r12 <= R12_SMAL {
        1.0
    } else if r12 >= R12_BRED {
        0.0
    } else {
        1.0 - (r12 - R12_SMAL) / (R12_BRED - R12_SMAL)
    };
    let r_qm = r_qmtr * r_qm2edge;

    let h_max1 = storsta_hojd_m(x_t1 - geo.x_s_m);
    let h_max2 = storsta_hojd_m(x_t2 - x_t1);
    let h_max3 = storsta_hojd_m(geo.x_r_m - x_t2);

    buf.geom_1.clear();
    for i in 0..forsta.index_w1 {
        let (xa, za, xb, zb) = (geo.x_m[i], geo.z_m[i], geo.x_m[i + 1], geo.z_m[i + 1]);
        let v = segmentvariabler(geo.x_s_m, geo.z_s_m, x_t1, z_t1, xa, za, xb, zb)?;
        let fak = hojdmodifierare(v.h_s_m, geo.h_s_m.min(h_max1))
            * hojdmodifierare(v.h_r_m, h_max1);
        if fak <= 0.0 {
            continue;
        }
        let (xbild, zbild) = bildpunkt(xa, za, xb, zb, geo.x_s_m, geo.z_s_m)?;
        let th_si = vinkel_kallsida(x_t1, z_t1, beta_12, xbild, zbild);
        buf.geom_1.push(forbered_segment(
            frekvenser_hz, v, fak, sigma[i], geo.rahet_m[i], th_si, 0.0, c_m_s, imp,
        )?);
    }
    buf.geom_2.clear();
    for i in forsta.index_w2..andra.index_w1 {
        let (xa, za, xb, zb) = (geo.x_m[i], geo.z_m[i], geo.x_m[i + 1], geo.z_m[i + 1]);
        let v = segmentvariabler(x_t1, z_t1, x_t2, z_t2, xa, za, xb, zb)?;
        let fak = hojdmodifierare(v.h_s_m, h_max2) * hojdmodifierare(v.h_r_m, h_max2);
        if fak <= 0.0 {
            continue;
        }
        let (bt2x, bt2z) = bildpunkt(xa, za, xb, zb, x_t2, z_t2)?;
        let (bt1x, bt1z) = bildpunkt(xa, za, xb, zb, x_t1, z_t1)?;
        let th_m1 = vinkel_mott(x_t1, z_t1, beta_12, bt2x, bt2z);
        let th_m2 = vinkel_kallsida(x_t2, z_t2, beta_22, bt1x, bt1z);
        buf.geom_2.push(forbered_segment(
            frekvenser_hz, v, fak, sigma[i], geo.rahet_m[i], th_m1, th_m2, c_m_s, imp,
        )?);
    }
    buf.geom_3.clear();
    for i in andra.index_w2..n - 1 {
        let (xa, za, xb, zb) = (geo.x_m[i], geo.z_m[i], geo.x_m[i + 1], geo.z_m[i + 1]);
        let v = segmentvariabler(x_t2, z_t2, geo.x_r_m, geo.z_r_m, xa, za, xb, zb)?;
        let fak = hojdmodifierare(v.h_s_m, h_max3)
            * hojdmodifierare(v.h_r_m, geo.h_r_m.min(h_max3));
        if fak <= 0.0 {
            continue;
        }
        let (xbild, zbild) = bildpunkt(xa, za, xb, zb, geo.x_r_m, geo.z_r_m)?;
        let th_ri = vinkel_mott(x_t2, z_t2, beta_22, xbild, zbild);
        buf.geom_3.push(forbered_segment(
            frekvenser_hz, v, fak, sigma[i], geo.rahet_m[i], th_ri, 0.0, c_m_s, imp,
        )?);
    }
    let neutrala = [
        Yta6 {
            sida: neutral_sida(k0.vag_kalla_m, 0.0, k0.gangtid_kalla_s),
            vinkel_1_rad: k0.theta_1s_rad,
            vinkel_2_rad: 0.0,
            neutral: true,
            seg_id: 0,
        },
        Yta6 {
            sida: neutral_sida(k0.vag_mitten_m, 0.0, k0.gangtid_mitten_s),
            vinkel_1_rad: k0.theta_1r_rad,
            vinkel_2_rad: k0.theta_2s_rad,
            neutral: true,
            seg_id: 0,
        },
        Yta6 {
            sida: neutral_sida(k0.vag_mottagare_m, 0.0, k0.gangtid_mottagare_s),
            vinkel_1_rad: k0.theta_2r_rad,
            vinkel_2_rad: 0.0,
            neutral: true,
            seg_id: 0,
        },
    ];

    let (sqrt_f, omega_arr) = forbered_frekvenskonstanter(frekvenser_hz);
    let q1s_arr = medelreflektion_kilben_alla_band(frekvenser_hz, &omega_arr, &ben1s, c_m_s, imp, band_mask)?;
    let q1r0_arr = medelreflektion_kilben_alla_band(frekvenser_hz, &omega_arr, &ben1r, c_m_s, imp, band_mask)?;
    let q2s0_arr = medelreflektion_kilben_alla_band(frekvenser_hz, &omega_arr, &ben2s, c_m_s, imp, band_mask)?;
    let q2r_arr = medelreflektion_kilben_alla_band(frekvenser_hz, &omega_arr, &ben2r, c_m_s, imp, band_mask)?;
    let mut q1r_arr = [0.0; ANTAL_BAND];
    let mut q2s_arr = [0.0; ANTAL_BAND];
    for b in 0..ANTAL_BAND {
        if (band_mask & (1 << b)) != 0 {
            q1r_arr[b] = (1.0 - r_qm) * q1r0_arr[b] + FAKTOR_HARD_MITTYTA * r_qm * Q_HARD;
            q2s_arr[b] = (1.0 - r_qm) * q2s0_arr[b] + FAKTOR_HARD_MITTYTA * r_qm * Q_HARD;
        }
    }

    let (k0_1, k0_2) = delkilar(&k0, viktigast);
    let k0_p1 = KilPrepD::ny(&k0_1)?;
    let k0_p2 = KilPrepD::ny(&k0_2)?;
    let inv_k0_r = FAKTOR_TVA_KILAR / k0.vag_m();

    buf.kil1_cache.clear();
    buf.kil2_cache.clear();
    buf.tva_cache7.clear();
    buf.dm6_gen = buf.dm6_gen.wrapping_add(1);
    if buf.dm6_gen == 0 {
        buf.dm6_k1_slot.fill((0, 0));
        buf.dm6_k2_slot.fill((0, 0));
        buf.dm6_gen = 1;
    }
    let gen = buf.dm6_gen;
    let use_dm6_slots = buf.geom_1.len() <= 7 && buf.geom_2.len() <= 7 && buf.geom_3.len() <= 7;

    let geo7 = spridningsgeometri_tva_kanter(
        geo.x_s_m, geo.z_s_m, geo.x_r_m, geo.z_r_m, x_t1, z_t1, x_t2, z_t2,
    )?;
    let no_turb = vader.cv2 == 0.0 && vader.ct2 == 0.0;
    let mut dead_6 = [0_u64; 3];
    let mut dl6 = [0.0; ANTAL_BAND];
    let mut pg_arr = [0.0; ANTAL_BAND];
    for b in 0..ANTAL_BAND {
        if (band_mask & (1 << b)) == 0 {
            continue;
        }
        let f = frekvenser_hz[b];
        let d1_0 = k0_p1.d_band_real_q(sqrt_f[b], omega_arr[b], q1s_arr[b], q1r_arr[b]);
        let d2_0 = k0_p2.d_band_real_q(sqrt_f[b], omega_arr[b], q2s_arr[b], q2r_arr[b]);
        let p_scr = d1_0.abs() * d2_0.abs() * inv_k0_r * geo.r_sr_m;
        if !(p_scr > 0.0) {
            return Err("Skärmarnas tryck |p_SCR| blev 0 i delmodell 6.".to_string());
        }

        for omr in 0..3 {
            buf.sidor6[omr].clear();
            buf.vb6[omr].clear();
            let geom_slice = match omr {
                0 => &buf.geom_1,
                1 => &buf.geom_2,
                _ => &buf.geom_3,
            };
            for (si, seg) in geom_slice.iter().enumerate() {
                let s = if si < 64 && (dead_6[omr] & (1 << si)) != 0 {
                    None
                } else {
                    let res = marksida_homogen_prep_band(
                        frekvenser_hz, &omega_arr, f_lambda_skarm[b], b, seg, vader, no_turb, c_m_s, imp,
                    )?;
                    if res.is_none() && si < 64 {
                        dead_6[omr] |= 1 << si;
                    }
                    res
                };
                buf.vb6[omr].push(s.map_or(0.0, |m| m.vikt_bis));
                buf.sidor6[omr].push(s.map(|m| Yta6 {
                    sida: m,
                    vinkel_1_rad: seg.vinkel_1_rad,
                    vinkel_2_rad: seg.vinkel_2_rad,
                    neutral: false,
                    seg_id: (si + 1) as u8,
                }));
            }
        }
        let wq = normerade_vikter_tre_av1849_in_buf(
            [&buf.vb6[0], &buf.vb6[1], &buf.vb6[2]],
            &mut buf.wp6,
        );
        for omr in 0..3 {
            buf.par6[omr].clear();
            for (&y_opt, &w) in buf.sidor6[omr].iter().zip(buf.wp6[omr].iter()) {
                if w > 0.0 {
                    if let Some(yy) = y_opt {
                        buf.par6[omr].push((yy, w));
                    }
                }
            }
            if buf.par6[omr].is_empty() {
                buf.par6[omr].push((neutrala[omr], 1.0));
            }
        }

        let sf_b = sqrt_f[b];
        let om_b = omega_arr[b];
        let q1s_b = q1s_arr[b];
        let q1r_b = q1r_arr[b];
        let q2s_b = q2s_arr[b];
        let q2r_b = q2r_arr[b];

        // Precompute relative phase factors exp(i * om_b * gangtidsskillnad_s) once per segment
        for omr in 0..3 {
            buf.ph6_r[omr].clear();
            for &(y, _) in &buf.par6[omr] {
                if y.neutral {
                    buf.ph6_r[omr].push(C64::ZERO);
                } else {
                    let (sr, cr) = (om_b * y.sida.gangtidsskillnad_s).sin_cos();
                    buf.ph6_r[omr].push(C64::new(cr, sr));
                }
            }
        }

        let single_comb = buf.par6[0].len() == 1 && buf.par6[1].len() == 1 && buf.par6[2].len() == 1;
        let mut lg_pg = 0.0;
        let mut single_pg = 0.0;
        if single_comb && use_dm6_slots && buf.par6[1][0].0.neutral {
            let (y1, w1) = buf.par6[0][0];
            let (y2, w2) = buf.par6[1][0];
            let (y3, w3) = buf.par6[2][0];
            if y1.neutral && y3.neutral {
                if w1 == 1.0 && w2 == 1.0 && w3 == 1.0 {
                    single_pg = 1.0;
                }
            } else {
                let ph1_r = buf.ph6_r[0][0];
                let ph3_r = buf.ph6_r[2][0];
                let dv1 = y1.sida.vag_direkt_m;
                let rv1 = y1.sida.vag_reflekterad_m;
                let dv2 = y2.sida.vag_direkt_m;
                let dv3 = y3.sida.vag_direkt_m;
                let rv3 = y3.sida.vag_reflekterad_m;
                let id1 = (y1.seg_id as usize) << 1;
                let id3 = (y3.seg_id as usize) << 1;
                let s1_0 = if !y1.neutral && dv1 != r_st1 { id1 } else { 0 };
                let s3_0 = if !y3.neutral && dv3 != r_t2r { id3 } else { 0 };

                let mut slot_k1 = |s1: usize, s3: usize, th1s: f64, th1r: f64, vs: f64, vmr: f64| -> Result<C64, String> {
                    let flat = (s1 << 8) | s3;
                    let (g, pos) = buf.dm6_k1_slot[flat];
                    let idx = if g == gen {
                        pos as usize
                    } else {
                        let key = [th1s.to_bits(), th1r.to_bits(), vs.to_bits(), vmr.to_bits()];
                        let p = if let Some(found) = buf.kil1_cache.find(&key) {
                            found
                        } else {
                            let kil = Kil::rata_stralar(beta_1, th1s, th1r, vs, vmr, c_m_s)?;
                            let prep = KilPrepD::ny(&kil)?;
                            buf.kil1_cache.insert(key, KilDCacheEntry { prep, valid_mask: 0 })
                        };
                        buf.dm6_k1_slot[flat] = (gen, p as u16);
                        p
                    };
                    Ok(buf.kil1_cache.poster[idx].1.prep.d_band_real_q(sf_b, om_b, q1s_b, q1r_b))
                };
                let mut slot_k2 = |s1: usize, s3: usize, th2s: f64, th2r: f64, vsm: f64, vr: f64| -> Result<C64, String> {
                    let flat = (s1 << 8) | s3;
                    let (g, pos) = buf.dm6_k2_slot[flat];
                    let idx = if g == gen {
                        pos as usize
                    } else {
                        let key = [th2s.to_bits(), th2r.to_bits(), vsm.to_bits(), vr.to_bits()];
                        let p = if let Some(found) = buf.kil2_cache.find(&key) {
                            found
                        } else {
                            let kil = Kil::rata_stralar(beta_2, th2s, th2r, vsm, vr, c_m_s)?;
                            let prep = KilPrepD::ny(&kil)?;
                            buf.kil2_cache.insert(key, KilDCacheEntry { prep, valid_mask: 0 })
                        };
                        buf.dm6_k2_slot[flat] = (gen, p as u16);
                        p
                    };
                    Ok(buf.kil2_cache.poster[idx].1.prep.d_band_real_q(sf_b, om_b, q2s_b, q2r_b))
                };

                let (d1_b0, d2_b0, d_10, d_01, d_11) = match viktigast {
                    Viktigast::Forsta => {
                        let d2_n = if s3_0 == 0 {
                            d2_0
                        } else {
                            slot_k2(0, s3_0, k0.theta_2s_rad, k0.theta_2r_rad, dv2, dv3)?
                        };
                        let d1_n = if s1_0 == 0 && s3_0 == 0 {
                            d1_0
                        } else {
                            slot_k1(s1_0, s3_0, k0.theta_1s_rad, k0.theta_1r_rad, dv1, dv2 + dv3)?
                        };
                        let d_10 = if !y1.neutral {
                            let d1 = slot_k1(id1 | 1, s3_0, y1.vinkel_1_rad, k0.theta_1r_rad, rv1, dv2 + dv3)?;
                            d1 * d2_n
                        } else {
                            C64::ZERO
                        };
                        let (d_01, d_11) = if !y3.neutral {
                            let d2_m3 = slot_k2(0, id3 | 1, k0.theta_2s_rad, y3.vinkel_1_rad, dv2, rv3)?;
                            let d1_01 = slot_k1(s1_0, id3 | 1, k0.theta_1s_rad, k0.theta_1r_rad, dv1, dv2 + rv3)?;
                            let d_11 = if !y1.neutral {
                                let d1_11 = slot_k1(id1 | 1, id3 | 1, y1.vinkel_1_rad, k0.theta_1r_rad, rv1, dv2 + rv3)?;
                                d1_11 * d2_m3
                            } else {
                                C64::ZERO
                            };
                            (d1_01 * d2_m3, d_11)
                        } else {
                            (C64::ZERO, C64::ZERO)
                        };
                        (d1_n, d2_n, d_10, d_01, d_11)
                    }
                    Viktigast::Andra => {
                        let d1_n = if s1_0 == 0 {
                            d1_0
                        } else {
                            slot_k1(s1_0, 0, k0.theta_1s_rad, k0.theta_1r_rad, dv1, dv2)?
                        };
                        let d2_n = if s1_0 == 0 && s3_0 == 0 {
                            d2_0
                        } else {
                            slot_k2(s1_0, s3_0, k0.theta_2s_rad, k0.theta_2r_rad, dv1 + dv2, dv3)?
                        };
                        let (d_10, d1_m1) = if !y1.neutral {
                            let d1_m1 = slot_k1(id1 | 1, 0, y1.vinkel_1_rad, k0.theta_1r_rad, rv1, dv2)?;
                            let d2_10 = slot_k2(id1 | 1, s3_0, k0.theta_2s_rad, k0.theta_2r_rad, rv1 + dv2, dv3)?;
                            (d1_m1 * d2_10, d1_m1)
                        } else {
                            (C64::ZERO, C64::ZERO)
                        };
                        let (d_01, d_11) = if !y3.neutral {
                            let d2_01 = slot_k2(s1_0, id3 | 1, k0.theta_2s_rad, y3.vinkel_1_rad, dv1 + dv2, rv3)?;
                            let d_11 = if !y1.neutral {
                                let d2_11 = slot_k2(id1 | 1, id3 | 1, k0.theta_2s_rad, y3.vinkel_1_rad, rv1 + dv2, rv3)?;
                                d1_m1 * d2_11
                            } else {
                                C64::ZERO
                            };
                            (d1_n * d2_01, d_11)
                        } else {
                            (C64::ZERO, C64::ZERO)
                        };
                        (d1_n, d2_n, d_10, d_01, d_11)
                    }
                };
                let r_0 = dv1 + dv2 + dv3;
                let d12_0 = d1_b0 * d2_b0;
                if d12_0.re == 0.0 && d12_0.im == 0.0 {
                    return Err("p₁ är 0 i delmodell 6.".to_string());
                }
                let inv_base = (C64::ONE / d12_0) * r_0;
                let kw1 = wq[0] * y1.sida.reflektion;
                let kw3 = wq[2] * y3.sida.reflektion;
                let iw1 = wq[0] * y1.sida.inkoherent;
                let iw3 = wq[2] * y3.sida.inkoherent;
                let fn1 = y1.sida.koherens_turbulens * y1.sida.koherens_rahet;
                let fn3 = y3.sida.koherens_turbulens * y3.sida.koherens_rahet;
                let dt1 = y1.sida.gangtidsskillnad_s;
                let dt3 = y3.sida.gangtidsskillnad_s;

                let mut koherent = C64::ONE;
                let mut inkoherent_summa = 0.0;
                if !y1.neutral {
                    let r_n = rv1 + dv2 + dv3;
                    let kvot = d_10 * ph1_r * (inv_base * (1.0 / r_n));
                    let f_n = koherens_bandmedelvarde(f, dt1) * fn1;
                    koherent = koherent + f_n * kw1 * kvot;
                    inkoherent_summa += (1.0 - f_n * f_n) * (iw1 * kvot).abs2();
                }
                if !y3.neutral {
                    let r_n = dv1 + dv2 + rv3;
                    let kvot = d_01 * ph3_r * (inv_base * (1.0 / r_n));
                    let f_n = koherens_bandmedelvarde(f, dt3) * fn3;
                    koherent = koherent + f_n * kw3 * kvot;
                    inkoherent_summa += (1.0 - f_n * f_n) * (iw3 * kvot).abs2();
                }
                if !y1.neutral && !y3.neutral {
                    let r_n = rv1 + dv2 + rv3;
                    let kvot = d_11 * (ph1_r * ph3_r) * (inv_base * (1.0 / r_n));
                    let f_n = koherens_bandmedelvarde(f, dt1 + dt3) * (fn1 * fn3);
                    koherent = koherent + f_n * (kw1 * kw3) * kvot;
                    inkoherent_summa += (1.0 - f_n * f_n) * (iw1 * iw3 * kvot).abs2();
                }
                let p_g = (koherent.abs2() + inkoherent_summa).sqrt();
                if !(p_g > 0.0) {
                    return Err("Markfaktorn |p_G| blev 0 i delmodell 6.".to_string());
                }
                if w1 == 1.0 && w2 == 1.0 && w3 == 1.0 {
                    single_pg = p_g;
                } else {
                    lg_pg += w1 * w2 * w3 * p_g.ln();
                }
            }
        } else {
        for (i1, &(y1, w1)) in buf.par6[0].iter().enumerate() {
            let ph1_r = buf.ph6_r[0][i1];
            let dv1 = y1.sida.vag_direkt_m;
            let rv1 = y1.sida.vag_reflekterad_m;
            let id1 = (y1.seg_id as usize) << 1;
            let s1_0 = if !y1.neutral && dv1 != r_st1 { id1 } else { 0 };
            for (i2, &(y2, w2)) in buf.par6[1].iter().enumerate() {
                let ph2_r = buf.ph6_r[1][i2];
                let dv2 = y2.sida.vag_direkt_m;
                let rv2 = y2.sida.vag_reflekterad_m;
                let id2 = (y2.seg_id as usize) << 1;
                let s2_0 = if !y2.neutral && dv2 != r_t1t2 { id2 } else { 0 };
                for (i3, &(y3, w3)) in buf.par6[2].iter().enumerate() {
                    let ph3_r = buf.ph6_r[2][i3];
                    let dv3 = y3.sida.vag_direkt_m;
                    let rv3 = y3.sida.vag_reflekterad_m;
                    let id3 = (y3.seg_id as usize) << 1;
                    let s3_0 = if !y3.neutral && dv3 != r_t2r { id3 } else { 0 };

                    let mut d1_m = [[C64::ZERO; 2]; 4];
                    let mut d2_m = [[C64::ZERO; 2]; 4];
                    match viktigast {
                        Viktigast::Forsta => {
                            let m2_vals: &[bool] = if y2.neutral { &[false] } else { &[false, true] };
                            let m3_vals: &[bool] = if y3.neutral { &[false] } else { &[false, true] };
                            let m1_vals: &[bool] = if y1.neutral { &[false] } else { &[false, true] };
                            for &m2 in m2_vals {
                                let th1r = if m2 { y2.vinkel_1_rad } else { k0.theta_1r_rad };
                                let th2s = if m2 { y2.vinkel_2_rad } else { k0.theta_2s_rad };
                                let vm = if m2 { rv2 } else { dv2 };
                                let s2 = if m2 { id2 | 1 } else { s2_0 };
                                for &m3 in m3_vals {
                                    let th2r = if m3 { y3.vinkel_1_rad } else { k0.theta_2r_rad };
                                    let vr = if m3 { rv3 } else { dv3 };
                                    let s3 = if m3 { id3 | 1 } else { s3_0 };
                                    let d2v = if s2 == 0 && s3 == 0 {
                                        d2_0
                                    } else if use_dm6_slots {
                                        let flat2 = (s2 << 4) | s3;
                                        let (g, pos) = buf.dm6_k2_slot[flat2];
                                        let idx = if g == gen {
                                            pos as usize
                                        } else {
                                            let key = [th2s.to_bits(), th2r.to_bits(), vm.to_bits(), vr.to_bits()];
                                            let p = if let Some(found) = buf.kil2_cache.find(&key) {
                                                found
                                            } else {
                                                let kil = Kil::rata_stralar(beta_2, th2s, th2r, vm, vr, c_m_s)?;
                                                let prep = KilPrepD::ny(&kil)?;
                                                buf.kil2_cache.insert(key, KilDCacheEntry { prep, valid_mask: 0 })
                                            };
                                            buf.dm6_k2_slot[flat2] = (gen, p as u16);
                                            p
                                        };
                                        kil_d_band(&mut buf.kil2_cache, idx, b, sf_b, om_b, q2s_b, q2r_b)
                                    } else {
                                        hamta_kil_d_band_direct(
                                            &mut buf.kil2_cache, beta_2, th2s, th2r, vm, vr, c_m_s, b, sf_b, om_b, q2s_b, q2r_b,
                                        )?
                                    };
                                    d2_m[(m2 as usize) * 2 + (m3 as usize)][0] = d2v;
                                    let vmr = vm + vr;
                                    for &m1 in m1_vals {
                                        let th1s = if m1 { y1.vinkel_1_rad } else { k0.theta_1s_rad };
                                        let vs = if m1 { rv1 } else { dv1 };
                                        let s1 = if m1 { id1 | 1 } else { s1_0 };
                                        let d1v = if s1 == 0 && s2 == 0 && s3 == 0 {
                                            d1_0
                                        } else if use_dm6_slots {
                                            let flat1 = (s1 << 8) | (s2 << 4) | s3;
                                            let (g, pos) = buf.dm6_k1_slot[flat1];
                                            let idx = if g == gen {
                                                pos as usize
                                            } else {
                                                let key = [th1s.to_bits(), th1r.to_bits(), vs.to_bits(), vmr.to_bits()];
                                                let p = if let Some(found) = buf.kil1_cache.find(&key) {
                                                    found
                                                } else {
                                                    let kil = Kil::rata_stralar(beta_1, th1s, th1r, vs, vmr, c_m_s)?;
                                                    let prep = KilPrepD::ny(&kil)?;
                                                    buf.kil1_cache.insert(key, KilDCacheEntry { prep, valid_mask: 0 })
                                                };
                                                buf.dm6_k1_slot[flat1] = (gen, p as u16);
                                                p
                                            };
                                            kil_d_band(&mut buf.kil1_cache, idx, b, sf_b, om_b, q1s_b, q1r_b)
                                        } else {
                                            hamta_kil_d_band_direct(
                                                &mut buf.kil1_cache, beta_1, th1s, th1r, vs, vmr, c_m_s, b, sf_b, om_b, q1s_b, q1r_b,
                                            )?
                                        };
                                        d1_m[(m2 as usize) * 2 + (m3 as usize)][m1 as usize] = d1v;
                                    }
                                }
                            }
                        }
                        Viktigast::Andra => {
                            let m1_vals: &[bool] = if y1.neutral { &[false] } else { &[false, true] };
                            let m2_vals: &[bool] = if y2.neutral { &[false] } else { &[false, true] };
                            let m3_vals: &[bool] = if y3.neutral { &[false] } else { &[false, true] };
                            for &m1 in m1_vals {
                                let th1s = if m1 { y1.vinkel_1_rad } else { k0.theta_1s_rad };
                                let vs = if m1 { rv1 } else { dv1 };
                                let s1 = if m1 { id1 | 1 } else { s1_0 };
                                for &m2 in m2_vals {
                                    let th1r = if m2 { y2.vinkel_1_rad } else { k0.theta_1r_rad };
                                    let th2s = if m2 { y2.vinkel_2_rad } else { k0.theta_2s_rad };
                                    let vm = if m2 { rv2 } else { dv2 };
                                    let s2 = if m2 { id2 | 1 } else { s2_0 };
                                    let d1v = if s1 == 0 && s2 == 0 {
                                        d1_0
                                    } else if use_dm6_slots {
                                        let flat1 = (s1 << 4) | s2;
                                        let (g, pos) = buf.dm6_k1_slot[flat1];
                                        let idx = if g == gen {
                                            pos as usize
                                        } else {
                                            let key = [th1s.to_bits(), th1r.to_bits(), vs.to_bits(), vm.to_bits()];
                                            let p = if let Some(found) = buf.kil1_cache.find(&key) {
                                                found
                                            } else {
                                                let kil = Kil::rata_stralar(beta_1, th1s, th1r, vs, vm, c_m_s)?;
                                                let prep = KilPrepD::ny(&kil)?;
                                                buf.kil1_cache.insert(key, KilDCacheEntry { prep, valid_mask: 0 })
                                            };
                                            buf.dm6_k1_slot[flat1] = (gen, p as u16);
                                            p
                                        };
                                        kil_d_band(&mut buf.kil1_cache, idx, b, sf_b, om_b, q1s_b, q1r_b)
                                    } else {
                                        hamta_kil_d_band_direct(
                                            &mut buf.kil1_cache, beta_1, th1s, th1r, vs, vm, c_m_s, b, sf_b, om_b, q1s_b, q1r_b,
                                        )?
                                    };
                                    d1_m[(m1 as usize) * 2 + (m2 as usize)][0] = d1v;
                                    let vsm = vs + vm;
                                    for &m3 in m3_vals {
                                        let th2r = if m3 { y3.vinkel_1_rad } else { k0.theta_2r_rad };
                                        let vr = if m3 { rv3 } else { dv3 };
                                        let s3 = if m3 { id3 | 1 } else { s3_0 };
                                        let d2v = if s1 == 0 && s2 == 0 && s3 == 0 {
                                            d2_0
                                        } else if use_dm6_slots {
                                            let flat2 = (s1 << 8) | (s2 << 4) | s3;
                                            let (g, pos) = buf.dm6_k2_slot[flat2];
                                            let idx = if g == gen {
                                                pos as usize
                                            } else {
                                                let key = [th2s.to_bits(), th2r.to_bits(), vsm.to_bits(), vr.to_bits()];
                                                let p = if let Some(found) = buf.kil2_cache.find(&key) {
                                                    found
                                                } else {
                                                    let kil = Kil::rata_stralar(beta_2, th2s, th2r, vsm, vr, c_m_s)?;
                                                    let prep = KilPrepD::ny(&kil)?;
                                                    buf.kil2_cache.insert(key, KilDCacheEntry { prep, valid_mask: 0 })
                                                };
                                                buf.dm6_k2_slot[flat2] = (gen, p as u16);
                                                p
                                            };
                                            kil_d_band(&mut buf.kil2_cache, idx, b, sf_b, om_b, q2s_b, q2r_b)
                                        } else {
                                            hamta_kil_d_band_direct(
                                                &mut buf.kil2_cache, beta_2, th2s, th2r, vsm, vr, c_m_s, b, sf_b, om_b, q2s_b, q2r_b,
                                            )?
                                        };
                                        d2_m[(m1 as usize) * 2 + (m2 as usize)][m3 as usize] = d2v;
                                    }
                                }
                            }
                        }
                    }

                    let (d1_b0, d2_b0) = (d1_m[0][0], d2_m[0][0]);
                    let r_0 = dv1 + dv2 + dv3;
                    let d12_0 = d1_b0 * d2_b0;
                    if d12_0.re == 0.0 && d12_0.im == 0.0 {
                        return Err("p₁ är 0 i delmodell 6.".to_string());
                    }
                    let inv_base = (C64::ONE / d12_0) * r_0;

                    let kw1 = wq[0] * y1.sida.reflektion;
                    let kw2 = wq[1] * y2.sida.reflektion;
                    let kw3 = wq[2] * y3.sida.reflektion;
                    let iw1 = wq[0] * y1.sida.inkoherent;
                    let iw2 = wq[1] * y2.sida.inkoherent;
                    let iw3 = wq[2] * y3.sida.inkoherent;
                    let fn1 = y1.sida.koherens_turbulens * y1.sida.koherens_rahet;
                    let fn2 = y2.sida.koherens_turbulens * y2.sida.koherens_rahet;
                    let fn3 = y3.sida.koherens_turbulens * y3.sida.koherens_rahet;
                    let dt1 = y1.sida.gangtidsskillnad_s;
                    let dt2 = y2.sida.gangtidsskillnad_s;
                    let dt3 = y3.sida.gangtidsskillnad_s;

                    const STRALAR_NEUT2: [(bool, bool, bool); 3] = [
                        (true, false, false),
                        (false, false, true),
                        (true, false, true),
                    ];
                    let rays: &[(bool, bool, bool)] = if y2.neutral {
                        &STRALAR_NEUT2
                    } else {
                        &STRALAR_2_TILL_8
                    };

                    let mut koherent = C64::ONE;
                    let mut inkoherent_summa = 0.0;
                    for &(m1, m2, m3) in rays {
                        if (m1 && y1.neutral) || (m3 && y3.neutral) {
                            continue;
                        }
                        let (d1_n, d2_n) = match viktigast {
                            Viktigast::Forsta => (
                                d1_m[(m2 as usize) * 2 + (m3 as usize)][m1 as usize],
                                d2_m[(m2 as usize) * 2 + (m3 as usize)][0],
                            ),
                            Viktigast::Andra => (
                                d1_m[(m1 as usize) * 2 + (m2 as usize)][0],
                                d2_m[(m1 as usize) * 2 + (m2 as usize)][m3 as usize],
                            ),
                        };
                        let r_n = (if m1 { rv1 } else { dv1 })
                            + (if m2 { rv2 } else { dv2 })
                            + (if m3 { rv3 } else { dv3 });
                        let mut ph_rel = C64::ONE;
                        if m1 { ph_rel = ph_rel * ph1_r; }
                        if m2 { ph_rel = ph_rel * ph2_r; }
                        if m3 { ph_rel = ph_rel * ph3_r; }
                        let kvot = (d1_n * d2_n) * ph_rel * (inv_base * (1.0 / r_n));
                        let mut k_prod = C64::ONE;
                        let mut i_prod = 1.0;
                        let mut dtau = 0.0;
                        let mut fn_prod = 1.0;
                        if m1 {
                            k_prod = k_prod * kw1;
                            i_prod *= iw1;
                            dtau += dt1;
                            fn_prod *= fn1;
                        }
                        if m2 {
                            k_prod = k_prod * kw2;
                            i_prod *= iw2;
                            dtau += dt2;
                            fn_prod *= fn2;
                        }
                        if m3 {
                            k_prod = k_prod * kw3;
                            i_prod *= iw3;
                            dtau += dt3;
                            fn_prod *= fn3;
                        }
                        let f_n = koherens_bandmedelvarde(f, dtau) * fn_prod;
                        koherent = koherent + f_n * k_prod * kvot;
                        inkoherent_summa += (1.0 - f_n * f_n) * (i_prod * kvot).abs2();
                    }
                    let p_g = (koherent.abs2() + inkoherent_summa).sqrt();
                    if !(p_g > 0.0) {
                        return Err("Markfaktorn |p_G| blev 0 i delmodell 6.".to_string());
                    }
                    if single_comb && w1 == 1.0 && w2 == 1.0 && w3 == 1.0 {
                        single_pg = p_g;
                    } else {
                        lg_pg += w1 * w2 * w3 * p_g.ln();
                    }
                }
            }
        }
        }
        let pg_tot = if single_pg > 0.0 { single_pg } else { lg_pg.exp() };
        if !no_turb {
            pg_arr[b] = pg_tot;
        }
        dl6[b] = 20.0 * (p_scr * pg_tot).log10();
    }

    if no_turb {
        return Ok(dl6);
    }
    let dl7 = turbulensspridning_band_db(frekvenser_hz, geo7, vader, c_m_s, &pg_arr, band_mask)?;
    let mut tot = [0.0; ANTAL_BAND];
    for b in 0..ANTAL_BAND {
        if (band_mask & (1 << b)) != 0 {
            tot[b] = energisumma_db(dl6[b], dl7[b]);
        }
    }
    Ok(tot)
}

// ========================================================================= Sammansättning + Toppnivå

fn blanda(w: &[f64; ANTAL_BAND], med: Option<&[f64; ANTAL_BAND]>, utan: Option<&[f64; ANTAL_BAND]>, band_mask: u32) -> Result<[f64; ANTAL_BAND], String> {
    let mut ut = [0.0; ANTAL_BAND];
    for b in 0..ANTAL_BAND {
        if (band_mask & (1_u32 << b)) == 0 {
            continue;
        }
        let wi = w[b];
        let mut s = 0.0;
        if wi > 0.0 {
            let m = med.ok_or_else(|| "Sammansättningen: ett led med vikt > 0 saknas.".to_string())?;
            s += wi * m[b];
        }
        if wi < 1.0 {
            let u = utan.ok_or_else(|| "Sammansättningen: ett led med vikt > 0 saknas.".to_string())?;
            s += (1.0 - wi) * u[b];
        }
        ut[b] = s;
    }
    Ok(ut)
}

pub const ALL_BANDS_MASK: u32 = (1_u32 << ANTAL_BAND) - 1;

pub fn nord2000_overforing_db_med_scratch(
    profil: &TerrangprofilData,
    vader: &Vader,
    vader_cache: &VaderCache,
    scratch: &mut Nord2000Scratch,
) -> Result<[f64; ANTAL_BAND], String> {
    nord2000_overforing_db_med_bandmask(profil, vader, vader_cache, scratch, ALL_BANDS_MASK)
}

pub fn nord2000_overforing_db_med_bandmask(
    profil: &TerrangprofilData,
    vader: &Vader,
    vader_cache: &VaderCache,
    scratch: &mut Nord2000Scratch,
    band_mask: u32,
) -> Result<[f64; ANTAL_BAND], String> {
    let band_mask = band_mask & ALL_BANDS_MASK;
    if band_mask == 0 {
        return Ok([f64::NEG_INFINITY; ANTAL_BAND]);
    }
    let frekvenser = vader_cache.frekvenser;
    let c_m_s = vader_cache.c_m_s;

    terranggeometri_in_buf(profil, &mut scratch.terrang.geo)?;
    let geo = &scratch.terrang.geo;
    let kanter = valj_skarmkanter(geo)?;
    let tolkning = tolka_terrang_homogen(geo, &kanter, &frekvenser, c_m_s)?;
    let r_scr1 = &tolkning.r_scr1;
    let r_scr2 = &tolkning.r_scr2;
    let r_scr12 = &tolkning.r_scr12;

    let imp = &mut scratch.imp;
    let buf = &mut scratch.buf;

    // ΔL_noscr
    let mut mask_noscr = 0_u32;
    for b in 0..ANTAL_BAND {
        if (band_mask & (1_u32 << b)) != 0 && r_scr1[b] < 1.0 {
            mask_noscr |= 1_u32 << b;
        }
    }
    let mut noscr_db: Option<[f64; ANTAL_BAND]> = None;
    if mask_noscr != 0 {
        let plan = ekvivalent_plan_mark(&geo.x_m, &geo.z_m);
        let over_plan = geometri_over_plan_mark(geo, &plan)?;
        buf.avstand.clear();
        for i in 0..geo.x_m.len() {
            buf.avstand.push(over_plan.avstand_langs_mark_m(geo.x_m[i], geo.z_m[i])?);
        }
        buf.segment.clear();
        for i in 0..geo.x_m.len() - 1 {
            buf.segment.push(Marksegment {
                d_start_m: buf.avstand[i],
                d_slut_m: buf.avstand[i + 1],
                sigma: geo.flodesresistivitet_knsm4[i],
                rahet_m: geo.rahet_m[i],
            });
        }
        marktyper_in_buf(&buf.segment, &mut buf.typer);
        let plan_db = if buf.typer.len() == 1 {
            let (sigma, rahet) = buf.typer[0];
            delmodell1_plan_mark_db(
                &frekvenser,
                over_plan.d_e_m,
                over_plan.h_se_m,
                over_plan.h_re_m,
                sigma,
                rahet,
                vader,
                c_m_s,
                imp,
                mask_noscr,
            )?
        } else {
            let typer_slice = buf.typer.as_slice();
            let seg_slice = buf.segment.as_slice();
            // Undvik borrow-konflikt: gor en liten stack/lokal kopia enbart for typer (oftast <= 4)
            let mut typer_lokal = [(0.0, 0.0); 16];
            let mut typer_extra = Vec::new();
            let typer_ref: &[(f64, f64)] = if typer_slice.len() <= 16 {
                typer_lokal[..typer_slice.len()].copy_from_slice(typer_slice);
                &typer_lokal[..typer_slice.len()]
            } else {
                typer_extra.extend_from_slice(typer_slice);
                &typer_extra
            };
            let _ = seg_slice;
            // Kalla delmodell2 med segment kopierat bara vid behov; annars gor ett rent anrop
            let mut seg_lokal = [Marksegment {
                d_start_m: 0.0,
                d_slut_m: 0.0,
                sigma: 0.0,
                rahet_m: 0.0,
            }; 32];
            let mut seg_extra = Vec::new();
            let seg_ref: &[Marksegment] = if buf.segment.len() <= 32 {
                seg_lokal[..buf.segment.len()].copy_from_slice(&buf.segment);
                &seg_lokal[..buf.segment.len()]
            } else {
                seg_extra.extend_from_slice(&buf.segment);
                &seg_extra
            };
            delmodell2_blandad_mark_db(
                &frekvenser,
                over_plan.d_e_m,
                over_plan.h_se_m,
                over_plan.h_re_m,
                seg_ref,
                typer_ref,
                vader,
                c_m_s,
                imp,
                buf,
                mask_noscr,
            )?
        };
        let mut avvikelse = 0.0_f64;
        for i in 0..geo.x_m.len() {
            let a = (geo.z_m[i] - plan.alfa_m - plan.beta * geo.x_m[i]).abs();
            if a > avvikelse {
                avvikelse = a;
            }
        }
        if geo.x_m.len() == 2 || avvikelse <= PLAN_TOLERANS_M {
            noscr_db = Some(plan_db);
        } else {
            let res3 = delmodell3(&frekvenser, geo, vader, c_m_s, imp, buf, mask_noscr)?;
            let r_flat = overgang_rflat(
                &res3.summa_konkav_vikt,
                &frekvenser,
                &over_plan,
                plan.delta_h_m,
                c_m_s,
                mask_noscr,
            );
            for b in 0..ANTAL_BAND {
                if let Some(ref msg) = res3.fel[b] {
                    if r_flat[b] < 1.0 && r_scr1[b] < 1.0 {
                        return Err(format!("Delmodell 3: {msg}"));
                    }
                }
            }
            noscr_db = Some(blanda(&r_flat, Some(&plan_db), Some(&res3.markeffekt_db), mask_noscr)?);
        }
    }

    // ΔL_scr
    let mut scr_db: Option<[f64; ANTAL_BAND]> = None;
    let mut mask_4 = 0_u32;
    let mut mask_5 = 0_u32;
    let mut mask_6 = 0_u32;
    for b in 0..ANTAL_BAND {
        let bit = 1_u32 << b;
        if (band_mask & bit) != 0 && r_scr1[b] > 0.0 {
            if r_scr2[b] < 1.0 {
                if r_scr12[b] < 1.0 {
                    mask_4 |= bit;
                }
                if r_scr12[b] > 0.0 {
                    mask_5 |= bit;
                }
            }
            if r_scr2[b] > 0.0 {
                mask_6 |= bit;
            }
        }
    }
    if (mask_4 | mask_5 | mask_6) != 0 {
        let form = tolkning
            .primar_form
            .ok_or_else(|| "Sammansättningen: r_scr1 > 0 utan primär skärm.".to_string())?;
        let dl4_tot = if mask_4 != 0 {
            Some(delmodell4_och_7(
                &frekvenser,
                &vader_cache.f_lambda_skarm,
                geo,
                form,
                vader,
                c_m_s,
                imp,
                buf,
                mask_4,
            )?)
        } else {
            None
        };
        let dl5_tot = if mask_5 != 0 {
            let k12 = tolkning
                .sekundar_kant
                .ok_or_else(|| "Sammansättningen: r_scr12 > 0 utan sekundär kant.".to_string())?;
            Some(delmodell5_och_7(
                &frekvenser,
                &vader_cache.f_lambda_skarm,
                geo,
                form,
                k12.index,
                vader,
                c_m_s,
                imp,
                buf,
                mask_5,
            )?)
        } else {
            None
        };
        let dl6_tot = if mask_6 != 0 {
            Some(delmodell6_och_7(
                &frekvenser,
                &vader_cache.f_lambda_skarm,
                geo,
                &tolkning,
                vader,
                c_m_s,
                imp,
                buf,
                mask_6,
            )?)
        } else {
            None
        };

        let mut scr = [0.0; ANTAL_BAND];
        for b in 0..ANTAL_BAND {
            if (band_mask & (1_u32 << b)) == 0 || !(r_scr1[b] > 0.0) {
                continue;
            }
            let (w2, w12) = (r_scr2[b], r_scr12[b]);
            let mut varde = 0.0;
            if w2 > 0.0 {
                varde += w2 * dl6_tot.expect("dl6")[b];
            }
            if w2 < 1.0 {
                let mut scr1 = 0.0;
                if w12 > 0.0 {
                    scr1 += w12 * dl5_tot.expect("dl5")[b];
                }
                if w12 < 1.0 {
                    scr1 += (1.0 - w12) * dl4_tot.expect("dl4")[b];
                }
                varde += (1.0 - w2) * scr1;
            }
            scr[b] = varde;
        }
        scr_db = Some(scr);
    }

    let terrang_db = blanda(r_scr1, scr_db.as_ref(), noscr_db.as_ref(), band_mask)?;
    let spridning = sfarisk_spridning_db(geo.r_sr_m);
    if geo.r_sr_m < 0.0 {
        return Err("Avståndet kan inte vara negativt.".to_string());
    }
    let mut ut = [f64::NEG_INFINITY; ANTAL_BAND];
    let mut m = band_mask;
    while m != 0 {
        let b = m.trailing_zeros() as usize;
        m &= m - 1;
        let a0 = (vader_cache.alpha_luft[b] * geo.r_sr_m).min(STORSTA_A0_BANDFORMEL_DB);
        let bas = 1.0053255 - 0.00122622 * a0;
        ut[b] = spridning + (-a0 * bas.powf(1.6)) + terrang_db[b];
    }
    Ok(ut)
}

#[allow(dead_code)]
pub fn nord2000_overforing_db(
    profil: &TerrangprofilData,
    vader: &Vader,
) -> Result<[f64; ANTAL_BAND], String> {
    let vader_cache = VaderCache::ny(vader)?;
    let mut scratch = Nord2000Scratch::ny();
    nord2000_overforing_db_med_scratch(profil, vader, &vader_cache, &mut scratch)
}

/// Korrigerad utvärdering för redan TC-förenklad (eller `<= 12` punkters) profil med `BaslinjeKarna`-reserv.
#[allow(dead_code)]
#[inline]
pub fn nord2000_med_reserv_utan_tc(
    profil: &TerrangprofilData,
    vader: &Vader,
    vader_cache: &VaderCache,
    tillat_baslinje_reserv: bool,
    scratch: &mut Nord2000Scratch,
) -> Result<([f64; ANTAL_BAND], bool), String> {
    nord2000_med_reserv_bandmask_utan_tc(
        profil,
        vader,
        vader_cache,
        tillat_baslinje_reserv,
        scratch,
        ALL_BANDS_MASK,
    )
}

#[inline]
pub fn nord2000_med_reserv_bandmask_utan_tc(
    profil: &TerrangprofilData,
    vader: &Vader,
    vader_cache: &VaderCache,
    tillat_baslinje_reserv: bool,
    scratch: &mut Nord2000Scratch,
    band_mask: u32,
) -> Result<([f64; ANTAL_BAND], bool), String> {
    match nord2000_overforing_db_med_bandmask(profil, vader, vader_cache, scratch, band_mask) {
        Ok(h) => Ok((h, false)),
        Err(fel) => {
            if !tillat_baslinje_reserv {
                return Err(fel);
            }
            let h = crate::akustik::baslinje_overforing_db_med_alpha(profil, vader, vader_cache.c_m_s, &vader_cache.frekvenser, &vader_cache.alpha_luft)?;
            Ok((h, true))
        }
    }
}

/// `_Nord2000ForenkladKarna.overforing_db` utan per-bana allokeringar.
pub fn nord2000_forenklad_overforing_db_med_scratch(
    profil: &TerrangprofilData,
    vader: &Vader,
    vader_cache: &VaderCache,
    forenkla_tc_101327: bool,
    tillat_baslinje_reserv: bool,
    scratch: &mut Nord2000Scratch,
) -> Result<([f64; ANTAL_BAND], bool), String> {
    let anvand_tc = forenkla_tc_101327 && profil.x_m.len() > 12;
    let res = if anvand_tc {
        forenkla_terrang_tc101327_in_buf(profil, &mut scratch.terrang)?;
        let tc_prof = std::mem::replace(
            &mut scratch.terrang.tc_prof,
            TerrangprofilData {
                x_m: Vec::new(),
                z_m: Vec::new(),
                flodesresistivitet_knsm4: Vec::new(),
                rahet_m: Vec::new(),
                kalla_hojd_m: 0.0,
                mottagare_hojd_m: 0.0,
            },
        );
        let r = nord2000_overforing_db_med_scratch(&tc_prof, vader, vader_cache, scratch);
        let r_final = match r {
            Ok(h) => Ok((h, false)),
            Err(fel) => {
                if !tillat_baslinje_reserv {
                    Err(fel)
                } else {
                    baslinje_overforing_db(&tc_prof, vader).map(|h| (h, true))
                }
            }
        };
        scratch.terrang.tc_prof = tc_prof;
        r_final
    } else {
        match nord2000_overforing_db_med_scratch(profil, vader, vader_cache, scratch) {
            Ok(h) => Ok((h, false)),
            Err(fel) => {
                if !tillat_baslinje_reserv {
                    return Err(fel);
                }
                let h = baslinje_overforing_db(profil, vader)?;
                Ok((h, true))
            }
        }
    };
    res
}

/// `_Nord2000ForenkladKarna.overforing_db`: TC-101327 om > 12 punkter + valfri `BaslinjeKarna`-reserv.
/// Returnerar `(h_db, anvande_reserv)`.
#[allow(dead_code)]
pub fn nord2000_forenklad_overforing_db(
    profil: &TerrangprofilData,
    vader: &Vader,
    forenkla_tc_101327: bool,
    tillat_baslinje_reserv: bool,
) -> Result<([f64; ANTAL_BAND], bool), String> {
    let vader_cache = VaderCache::ny(vader)?;
    let mut scratch = Nord2000Scratch::ny();
    nord2000_forenklad_overforing_db_med_scratch(
        profil,
        vader,
        &vader_cache,
        forenkla_tc_101327,
        tillat_baslinje_reserv,
        &mut scratch,
    )
}
