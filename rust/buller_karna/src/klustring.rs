//! Best-first KD-tradklustring och parallell SCEN_KLUSTER-berakning (Mode 2).
//!
//! Speglar `src/buller/operator/kalltrad.py`, `src/buller/operator/klustring.py`
//! och `src/buller/operator/energi.py` med per-band granser, kallgruppering,
//! mottagarkolumner, frikopplad best-first heap och matematiskt bevisad
//! byggnadsskarmsgrans (`r_scr1 == 1`).

use std::cmp::{Ordering as CmpOrdering, Reverse};
use std::collections::{BinaryHeap, HashMap};
use std::f64::consts::{LN_10, PI};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};

use rayon::prelude::*;

use crate::akustik::ANTAL_BAND;
use crate::binar_io::{Mode2Indata, TerrangprofilData};
use crate::nord2000_delmodeller::{
    nord2000_med_reserv_bandmask_utan_tc, Nord2000Scratch, VaderCache, ALL_BANDS_MASK,
};
use crate::nord2000_prim::{MINSTA_HOJD_M, STORSTA_A0_BANDFORMEL_DB};
use crate::nord2000_terrang::forenkla_terrang_tc101327_in_buf;
use crate::scen::{
    punkt_aabb_avstand_m, stralkil_traffar_aabb, Ben, ReflexKandidat, ScenIndex, ScenScratch,
    SkarmIntervall,
};

const SYNKINTERVALL: u64 = 64;

const MIN_BENLANGD_M: f64 = 1e-3;
const PLAN_MARGINAL_TAK_DB: f64 = 6.6;
const SKARM_MARGINAL_DB: f64 = 12.6;
const MIN_SKARM_BASHOJD_M: f64 = 1.5;

#[inline]
fn fast_hypot(a: f64, b: f64) -> f64 {
    if a.abs().max(b.abs()) < 1e100 {
        (a * a + b * b).sqrt()
    } else {
        a.hypot(b)
    }
}

#[inline]
fn db_till_lin(db: f64) -> f64 {
    (0.1 * LN_10 * db).exp()
}

#[derive(Debug, Clone)]
pub struct Mode2Utdata {
    pub niva_a_db: Vec<f64>,
    pub felgrans_db: Vec<f64>,
    pub antal_banor_uppskattad: u64,
    pub antal_beraknade_par: u64,
    pub antal_reservbanor: u64,
    pub okant_markslag_traff: bool,
}

#[derive(Clone, Copy, Debug)]
struct OrderedF64(f64);

impl PartialEq for OrderedF64 {
    fn eq(&self, other: &Self) -> bool {
        self.0.to_bits() == other.0.to_bits()
    }
}

impl Eq for OrderedF64 {}

impl PartialOrd for OrderedF64 {
    fn partial_cmp(&self, other: &Self) -> Option<CmpOrdering> {
        Some(self.cmp(other))
    }
}

impl Ord for OrderedF64 {
    fn cmp(&self, other: &Self) -> CmpOrdering {
        self.0.total_cmp(&other.0)
    }
}

#[derive(Clone, Copy, Debug)]
struct PushMeta {
    ex_id: u32,
    sk_start: u32,
    sk_len: u32,
    allow_partial: bool,
    refl_geom: (f64, f64, f64, f64),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
enum HeapTyp {
    Node(usize),
    GroupDir(usize, u32),
    LeafRefl(usize, usize),
    GroupRefl(usize, usize, u32),
}

#[derive(Clone, Debug)]
struct KallaLin {
    e_scale_base: f64,
    e_rel: [f64; ANTAL_BAND],
}

#[derive(Clone, Debug)]
struct KallGrupp {
    ke: f64,
    kn: f64,
    min_z_abs: f64,
    z_ground: f64,
    min_kh: f64,
    max_kh: f64,
    kall_start: usize,
    kall_slut: usize,
    band_lw_a_db: [f64; ANTAL_BAND],
    total_lw_a_db: f64,
    band_e_rel: [f64; ANTAL_BAND],
    e_scale_base: f64,
}

#[derive(Clone, Debug)]
struct TradNod {
    min_e: f64,
    max_e: f64,
    min_n: f64,
    max_n: f64,
    min_z_abs: f64,
    band_lw_a_db: [f64; ANTAL_BAND],
    total_lw_a_db: f64,
    band_e_rel: [f64; ANTAL_BAND],
    e_scale_base: f64,
    vanster: Option<usize>,
    hoger: Option<usize>,
    grupp_start: usize,
    grupp_slut: usize,
    antal_kallor: u64,
}

impl TradNod {
    #[inline]
    fn ar_lov(&self) -> bool {
        self.vanster.is_none() && self.hoger.is_none()
    }
}

struct MottagarKolumn {
    me: f64,
    mn: f64,
    m_bygg: Option<usize>,
    z_ground: f64,
    min_zm_abs: f64,
    m_start: usize,
    m_slut: usize,
}

const SKARM_UNCOMPUTED: u32 = u32::MAX;
const PROF_NONE: u32 = u32::MAX;
const MAX_REFL_CACHE_CELLS: usize = 65_536;

#[derive(Clone, Copy)]
struct ColExcessPrep {
    state: u8, // 0 = oinitierad, 1 = tidig None, 2 = redo
    any_fog: bool,
    d_bas_tot: f64,
    inv_d_bas_tot: f64,
    inv_l2_bas: f64,
    h_bas_min: [f64; 16],
    d_a: [f64; 16],
    d_b: [f64; 16],
    f_iv: [f64; 16],
}

impl ColExcessPrep {
    const UNCOMPUTED: Self = Self {
        state: 0,
        any_fog: false,
        d_bas_tot: 0.0,
        inv_d_bas_tot: 0.0,
        inv_l2_bas: 0.0,
        h_bas_min: [0.0; 16],
        d_a: [0.0; 16],
        d_b: [0.0; 16],
        f_iv: [0.0; 16],
    };
}

struct ColCache {
    dir_prof_idx: Vec<u32>,
    dir_skarm_span: Vec<(u32, u32)>, // (start, len) in skarm_buf; start == SKARM_UNCOMPUTED if uncomputed
    dir_excess_prep: Vec<ColExcessPrep>,
    refl_use: bool,
    n_kand: usize,
    refl_hit_state: Vec<u8>, // 0 = unknown, 1 = miss, 2 = hit
    refl_hit_geom: Vec<(f64, f64, f64, f64)>,
    refl_prof_idx: Vec<u32>,
    refl_skarm_span: Vec<(u32, u32)>,
    profs: Vec<TerrangprofilData>,
    profs_len: usize,
    skarm_buf: Vec<SkarmIntervall>,
}

impl ColCache {
    fn ny() -> Self {
        Self {
            dir_prof_idx: Vec::new(),
            dir_skarm_span: Vec::new(),
            dir_excess_prep: Vec::new(),
            refl_use: false,
            n_kand: 0,
            refl_hit_state: Vec::new(),
            refl_hit_geom: Vec::new(),
            refl_prof_idx: Vec::new(),
            refl_skarm_span: Vec::new(),
            profs: Vec::new(),
            profs_len: 0,
            skarm_buf: Vec::with_capacity(256),
        }
    }

    fn reset(&mut self, n_grupp: usize, n_kand: usize, multi_floor: bool) {
        self.profs_len = 0;
        self.skarm_buf.clear();
        if !multi_floor {
            self.refl_use = false;
            return;
        }
        self.dir_prof_idx.clear();
        self.dir_prof_idx.resize(n_grupp, PROF_NONE);
        self.dir_skarm_span.clear();
        self.dir_skarm_span.resize(n_grupp, (SKARM_UNCOMPUTED, 0));
        self.dir_excess_prep.clear();
        self.dir_excess_prep.resize(n_grupp, ColExcessPrep::UNCOMPUTED);
        let cells = n_grupp.saturating_mul(n_kand);
        if cells > 0 && cells <= MAX_REFL_CACHE_CELLS {
            self.refl_use = true;
            self.n_kand = n_kand;
            self.refl_hit_state.clear();
            self.refl_hit_state.resize(cells, 0);
            self.refl_hit_geom.resize(cells, (0.0, 0.0, 0.0, 0.0));
            self.refl_prof_idx.clear();
            self.refl_prof_idx.resize(cells, PROF_NONE);
            self.refl_skarm_span.clear();
            self.refl_skarm_span.resize(cells, (SKARM_UNCOMPUTED, 0));
        } else {
            self.refl_use = false;
            self.n_kand = 0;
        }
    }

    #[inline]
    fn alloc_prof(&mut self) -> usize {
        let idx = self.profs_len;
        self.profs_len += 1;
        if idx == self.profs.len() {
            self.profs.push(TerrangprofilData {
                x_m: Vec::with_capacity(16),
                z_m: Vec::with_capacity(16),
                flodesresistivitet_knsm4: Vec::with_capacity(16),
                rahet_m: Vec::with_capacity(16),
                kalla_hojd_m: 0.0,
                mottagare_hojd_m: 0.0,
            });
        }
        idx
    }

    #[inline]
    fn push_skarm(&mut self, items: &[SkarmIntervall]) -> (u32, u32) {
        let start = self.skarm_buf.len() as u32;
        self.skarm_buf.extend_from_slice(items);
        (start, items.len() as u32)
    }
}

struct TradScratch {
    scen: ScenScratch,
    prof: TerrangprofilData,
    n2k: Nord2000Scratch,
    kandidater: Vec<ReflexKandidat>,
    leaf_refl: Vec<usize>,
    heap: BinaryHeap<(OrderedF64, Reverse<HeapTyp>)>,
    col: ColCache,
    excess_buf: Vec<[f64; ANTAL_BAND]>,
    skarm_arena: Vec<SkarmIntervall>,
    push_meta: Vec<PushMeta>,
}

impl TradScratch {
    fn ny(antal_byggnader: usize) -> Self {
        Self {
            scen: ScenScratch::ny(antal_byggnader),
            prof: TerrangprofilData {
                x_m: Vec::with_capacity(64),
                z_m: Vec::with_capacity(64),
                flodesresistivitet_knsm4: Vec::with_capacity(64),
                rahet_m: Vec::with_capacity(64),
                kalla_hojd_m: 0.0,
                mottagare_hojd_m: 0.0,
            },
            n2k: Nord2000Scratch::ny(),
            kandidater: Vec::with_capacity(32),
            leaf_refl: Vec::with_capacity(32),
            heap: BinaryHeap::with_capacity(128),
            col: ColCache::ny(),
            excess_buf: Vec::with_capacity(256),
            skarm_arena: Vec::with_capacity(512),
            push_meta: Vec::with_capacity(256),
        }
    }
}

#[inline]
fn log_sum_exp_db(vals: &[f64]) -> f64 {
    let mut max_v = f64::NEG_INFINITY;
    for &v in vals {
        if v > max_v {
            max_v = v;
        }
    }
    if !max_v.is_finite() {
        return if max_v.is_sign_positive() {
            f64::INFINITY
        } else {
            f64::NEG_INFINITY
        };
    }
    let mut s = 0.0;
    for &v in vals {
        if v.is_finite() {
            s += db_till_lin(v - max_v);
        }
    }
    if s <= 0.0 {
        f64::NEG_INFINITY
    } else {
        max_v + 10.0 * s.log10()
    }
}

/// Energetisk summering av flera dB-termer (log-sum-exp).
#[inline]
fn summa_energi_fran_band_och_vagning(
    lw_slice: &[f64],
    h_db: &[f64; ANTAL_BAND],
    a_vagning_db: &[f64; ANTAL_BAND],
    extra_forlust_db: f64,
    band_mask: u32,
) -> f64 {
    let mut sum = 0.0;
    for b in 0..ANTAL_BAND {
        if (band_mask & (1_u32 << b)) == 0 {
            continue;
        }
        let l = lw_slice[b] + h_db[b] + a_vagning_db[b] - extra_forlust_db;
        if l.is_finite() {
            sum += (0.1 * LN_10 * l).exp();
        }
    }
    sum
}

#[inline]
fn berakna_lin_spektrum(band_lw_a_db: &[f64; ANTAL_BAND]) -> (f64, [f64; ANTAL_BAND]) {
    let mut max_l = f64::NEG_INFINITY;
    for &v in band_lw_a_db {
        if v > max_l {
            max_l = v;
        }
    }
    let mut e_rel = [0.0; ANTAL_BAND];
    if !max_l.is_finite() {
        return (0.0, e_rel);
    }
    for b in 0..ANTAL_BAND {
        let v = band_lw_a_db[b];
        if v.is_finite() {
            e_rel[b] = ((v - max_l) * (0.1 * LN_10)).exp();
        }
    }
    let scale = (0.1 * LN_10 * max_l).exp() / (4.0 * PI);
    let e_scale_base = if scale > 0.0 && scale.is_finite() {
        scale
    } else {
        0.0
    };
    (e_scale_base, e_rel)
}

#[inline]
fn bygg_kallgrupper(
    indata: &Mode2Indata,
    scen: &ScenIndex,
    k_z_ground: &[f64],
    k_z_abs: &[f64],
) -> (Vec<KallGrupp>, Vec<usize>, Vec<KallaLin>) {
    let n_k = indata.k_e.len();
    let mut kalla_lin = Vec::with_capacity(n_k);
    for ki in 0..n_k {
        let lw_slice = &indata.lw_db[ki * ANTAL_BAND..(ki + 1) * ANTAL_BAND];
        let mut lw_a = [f64::NEG_INFINITY; ANTAL_BAND];
        for b in 0..ANTAL_BAND {
            lw_a[b] = lw_slice[b] + indata.a_vagning_db[b];
        }
        let (e_scale_base, e_rel) = berakna_lin_spektrum(&lw_a);
        kalla_lin.push(KallaLin {
            e_scale_base,
            e_rel,
        });
    }

    let mut map: HashMap<(u64, u64), usize> = HashMap::with_capacity(n_k);
    let mut raw_groups: Vec<Vec<usize>> = Vec::with_capacity(n_k);
    for ki in 0..n_k {
        let key = (indata.k_e[ki].to_bits(), indata.k_n[ki].to_bits());
        if let Some(&gi) = map.get(&key) {
            raw_groups[gi].push(ki);
        } else {
            let gi = raw_groups.len();
            map.insert(key, gi);
            raw_groups.push(vec![ki]);
        }
    }
    let _ = scen;

    let mut grupper = Vec::with_capacity(raw_groups.len());
    let mut grupp_kallor = Vec::with_capacity(n_k);
    for ks in raw_groups {
        let k0 = ks[0];
        let start = grupp_kallor.len();
        let mut band_lw_a_db = [f64::NEG_INFINITY; ANTAL_BAND];
        let mut min_z_abs = f64::INFINITY;
        let mut min_kh = f64::INFINITY;
        let mut max_kh = f64::NEG_INFINITY;
        for &ki in &ks {
            grupp_kallor.push(ki);
            min_z_abs = min_z_abs.min(k_z_abs[ki]);
            min_kh = min_kh.min(indata.k_h[ki]);
            max_kh = max_kh.max(indata.k_h[ki]);
        }
        for b in 0..ANTAL_BAND {
            let a = indata.a_vagning_db[b];
            let mut max_l = f64::NEG_INFINITY;
            for &ki in &ks {
                let la = indata.lw_db[ki * ANTAL_BAND + b] + a;
                if la > max_l {
                    max_l = la;
                }
            }
            if max_l.is_finite() {
                let mut s = 0.0;
                for &ki in &ks {
                    let la = indata.lw_db[ki * ANTAL_BAND + b] + a;
                    if la.is_finite() {
                        s += db_till_lin(la - max_l);
                    }
                }
                band_lw_a_db[b] = if s > 0.0 {
                    max_l + 10.0 * s.log10()
                } else {
                    f64::NEG_INFINITY
                };
            }
        }
        let total_lw_a_db = log_sum_exp_db(&band_lw_a_db);
        let (e_scale_base, band_e_rel) = berakna_lin_spektrum(&band_lw_a_db);
        let slut = grupp_kallor.len();
        grupper.push(KallGrupp {
            ke: indata.k_e[k0],
            kn: indata.k_n[k0],
            min_z_abs,
            z_ground: k_z_ground[k0],
            min_kh,
            max_kh,
            kall_start: start,
            kall_slut: slut,
            band_lw_a_db,
            total_lw_a_db,
            band_e_rel,
            e_scale_base,
        });
    }
    (grupper, grupp_kallor, kalla_lin)
}

/// Bygg median-split 2D KD-trad over kallgrupper (deterministisk ordning).
fn bygg_kalltrad(grupper: &[KallGrupp], lovstorlek: usize) -> (Vec<TradNod>, Vec<usize>) {
    let n_g = grupper.len();
    let mut perm: Vec<usize> = (0..n_g).collect();
    let mut noder = Vec::new();
    if n_g == 0 {
        return (noder, perm);
    }

    fn bygg_rek(
        start: usize,
        slut: usize,
        perm: &mut [usize],
        grupper: &[KallGrupp],
        lovstorlek: usize,
        noder: &mut Vec<TradNod>,
    ) -> usize {
        let mut min_e = f64::INFINITY;
        let mut max_e = f64::NEG_INFINITY;
        let mut min_n = f64::INFINITY;
        let mut max_n = f64::NEG_INFINITY;
        let mut min_z_abs = f64::INFINITY;

        for &gi in &perm[start..slut] {
            let g = &grupper[gi];
            min_e = min_e.min(g.ke);
            max_e = max_e.max(g.ke);
            min_n = min_n.min(g.kn);
            max_n = max_n.max(g.kn);
            min_z_abs = min_z_abs.min(g.min_z_abs);
        }

        let mut band_lw_a_db = [f64::NEG_INFINITY; ANTAL_BAND];
        for b in 0..ANTAL_BAND {
            let mut max_l = f64::NEG_INFINITY;
            for &gi in &perm[start..slut] {
                let lb = grupper[gi].band_lw_a_db[b];
                if lb > max_l {
                    max_l = lb;
                }
            }
            if max_l.is_finite() {
                let mut s = 0.0;
                for &gi in &perm[start..slut] {
                    let lb = grupper[gi].band_lw_a_db[b];
                    if lb.is_finite() {
                        s += db_till_lin(lb - max_l);
                    }
                }
                if s > 0.0 {
                    band_lw_a_db[b] = max_l + 10.0 * s.log10();
                }
            }
        }
        let total_lw_a_db = log_sum_exp_db(&band_lw_a_db);
        let (e_scale_base, band_e_rel) = berakna_lin_spektrum(&band_lw_a_db);

        let antal = slut - start;
        if antal <= lovstorlek {
            let mut antal_kallor = 0_u64;
            for &gi in &perm[start..slut] {
                antal_kallor += (grupper[gi].kall_slut - grupper[gi].kall_start) as u64;
            }
            let min_idx = noder.len();
            noder.push(TradNod {
                min_e,
                max_e,
                min_n,
                max_n,
                min_z_abs,
                band_lw_a_db,
                total_lw_a_db,
                band_e_rel,
                e_scale_base,
                vanster: None,
                hoger: None,
                grupp_start: start,
                grupp_slut: slut,
                antal_kallor,
            });
            return min_idx;
        }

        let span_e = max_e - min_e;
        let span_n = max_n - min_n;
        if span_e >= span_n {
            perm[start..slut]
                .sort_by(|&a, &b| grupper[a].ke.total_cmp(&grupper[b].ke).then_with(|| a.cmp(&b)));
        } else {
            perm[start..slut]
                .sort_by(|&a, &b| grupper[a].kn.total_cmp(&grupper[b].kn).then_with(|| a.cmp(&b)));
        }

        let mitt = start + antal / 2;
        let min_idx = noder.len();
        noder.push(TradNod {
            min_e,
            max_e,
            min_n,
            max_n,
            min_z_abs,
            band_lw_a_db,
            total_lw_a_db,
            band_e_rel,
            e_scale_base,
            vanster: None,
            hoger: None,
            grupp_start: start,
            grupp_slut: slut,
            antal_kallor: 0,
        });
        let v_idx = bygg_rek(start, mitt, perm, grupper, lovstorlek, noder);
        let h_idx = bygg_rek(mitt, slut, perm, grupper, lovstorlek, noder);
        noder[min_idx].vanster = Some(v_idx);
        noder[min_idx].hoger = Some(h_idx);
        noder[min_idx].antal_kallor = noder[v_idx].antal_kallor + noder[h_idx].antal_kallor;
        min_idx
    }

    bygg_rek(0, n_g, &mut perm, grupper, lovstorlek.max(1), &mut noder);
    (noder, perm)
}

#[inline]
fn luftabsorption_ub_snabb(alpha_per_m: &[f64; ANTAL_BAND], d_min: f64) -> [f64; ANTAL_BAND] {
    // BANDFORMEL_A - BANDFORMEL_B * a0 in [0.6186618461538462, 1.0053255]; x^1.6 is strictly
    // convex, so tangents at x0 in [0.92, 0.78, 0.68, 0.615] shifted by -1e-11 satisfy
    // pow_lb <= x^1.6 in f64, and -a0 * pow_lb >= -a0 * x^1.6 monotonically up to MAX_A0.
    const A: f64 = 1.0053255;
    const B: f64 = 0.00122622;
    const MAX_A0: f64 = STORSTA_A0_BANDFORMEL_DB;
    let mut ut = [0.0; ANTAL_BAND];
    for b in 0..ANTAL_BAND {
        let a0 = (alpha_per_m[b] * d_min).min(MAX_A0);
        let x = A - B * a0;
        let t1 = 1.5219229955100171 * x - 0.52506343346095585;
        let t2 = 1.3784046968164791 * x - 0.40318337382882019;
        let t3 = 1.2694784422905976 * x - 0.32371700279410243;
        let t4 = 1.1952122952576885 * x - 0.27564583560380446;
        let pow_lb = t1.max(t2).max(t3).max(t4).max(0.0);
        ut[b] = -a0 * pow_lb;
    }
    ut
}

struct LuftLinTabell {
    d_max_tab: f64,
    rader: Vec<[f64; ANTAL_BAND]>,
}

impl LuftLinTabell {
    fn ny(alpha_per_m: &[f64; ANTAL_BAND], maxradie_m: f64) -> Self {
        let d_max_tab = maxradie_m.max(200.0).min(10_000.0);
        let extra = ((d_max_tab - 200.0) * 0.25).ceil() as usize;
        let mut rader = Vec::with_capacity(201 + extra);
        let mut prev_row = [1.0_f64; ANTAL_BAND];
        let mut push_d = |rader: &mut Vec<[f64; ANTAL_BAND]>, d: f64| {
            let db = luftabsorption_ub_snabb(alpha_per_m, d);
            let mut row = [0.0; ANTAL_BAND];
            for b in 0..ANTAL_BAND {
                row[b] = prev_row[b].min((0.1 * LN_10 * db[b]).exp());
            }
            prev_row = row;
            rader.push(row);
        };
        for i in 0..=200 {
            push_d(&mut rader, i as f64);
        }
        for j in 1..=extra {
            push_d(&mut rader, 200.0 + (j as f64) * 4.0);
        }
        let real_d_max = 200.0 + (extra as f64) * 4.0;
        Self {
            d_max_tab: real_d_max,
            rader,
        }
    }

    #[inline]
    fn rad(&self, d_min: f64) -> Option<&[f64; ANTAL_BAND]> {
        if d_min <= 200.0 {
            let idx = (d_min as usize).min(200);
            Some(&self.rader[idx])
        } else if d_min <= self.d_max_tab {
            let idx = 200 + (((d_min - 200.0) * 0.25) as usize);
            Some(&self.rader[idx])
        } else {
            None
        }
    }
}

#[inline]
fn band_ub_energi(
    band_lw_a_db: &[f64; ANTAL_BAND],
    total_lw_a_db: f64,
    e_scale_base: f64,
    band_e_rel: &[f64; ANTAL_BAND],
    d_min: f64,
    marginal_db: f64,
    marginal_lin: f64,
    loss_db: f64,
    loss_lin: f64,
    alpha_luft: &[f64; ANTAL_BAND],
    luft_tab: &LuftLinTabell,
    screen_excess_lin: Option<&[f64; ANTAL_BAND]>,
) -> f64 {
    if !total_lw_a_db.is_finite() {
        return if total_lw_a_db.is_sign_positive() {
            f64::INFINITY
        } else {
            0.0
        };
    }
    if d_min < MIN_BENLANGD_M {
        return f64::INFINITY;
    }
    let d2 = d_min * d_min;
    let r2 = 4.0 * PI * d2;
    if r2 <= 0.0 || !r2.is_finite() {
        return f64::INFINITY;
    }
    if e_scale_base > 0.0 && loss_lin > 0.0 && loss_lin.is_finite() {
        let mut luft_stack = [0.0; ANTAL_BAND];
        let luft_lin: &[f64; ANTAL_BAND] = match luft_tab.rad(d_min) {
            Some(r) => r,
            None => {
                let db = luftabsorption_ub_snabb(alpha_luft, d_min);
                for b in 0..ANTAL_BAND {
                    luft_stack[b] = (0.1 * LN_10 * db[b]).exp();
                }
                &luft_stack
            }
        };
        let sum = if let Some(exc_lin) = screen_excess_lin {
            let mut s = 0.0;
            for b in 0..ANTAL_BAND {
                s += band_e_rel[b] * luft_lin[b] * exc_lin[b];
            }
            s * loss_lin
        } else {
            let mut s = 0.0;
            for b in 0..ANTAL_BAND {
                s += band_e_rel[b] * luft_lin[b];
            }
            s * (marginal_lin * loss_lin)
        };
        let e = (e_scale_base / d2) * sum * (1.0 + 1.0e-12);
        return if e.is_finite() { e } else { f64::INFINITY };
    }

    let spridning_db = -10.0 * r2.log10();
    if !spridning_db.is_finite() {
        return f64::INFINITY;
    }
    let luft = luftabsorption_ub_snabb(alpha_luft, d_min);

    let mut terms = [f64::NEG_INFINITY; ANTAL_BAND];
    let mut max_t = f64::NEG_INFINITY;
    for b in 0..ANTAL_BAND {
        let lw = band_lw_a_db[b];
        if !lw.is_finite() {
            continue;
        }
        let exc = match screen_excess_lin {
            Some(s) => 10.0 * s[b].log10(),
            None => marginal_db,
        };
        let t = lw + luft[b] + exc;
        terms[b] = t;
        if t > max_t {
            max_t = t;
        }
    }
    if !max_t.is_finite() {
        return if max_t.is_sign_positive() {
            f64::INFINITY
        } else {
            0.0
        };
    }
    let mut sum_rel = 0.0;
    for &t in &terms {
        if t.is_finite() {
            sum_rel += ((t - max_t) * (0.1 * LN_10)).exp();
        }
    }
    let scale = (0.1 * LN_10 * (max_t + spridning_db - loss_db)).exp();
    let e = scale * sum_rel;
    if e.is_finite() {
        e
    } else {
        f64::INFINITY
    }
}

#[inline]
fn ovre_grans_nod_energi(
    nod: &TradNod,
    m_e: f64,
    m_n: f64,
    zm_abs: f64,
    _scen: &ScenIndex,
    kandidater: &[ReflexKandidat],
    reflexordning: u32,
    maxradie_m: f64,
    marginal_db: f64,
    marginal_lin: f64,
    marginal_refl_db: f64,
    marginal_refl_lin: f64,
    alpha_luft: &[f64; ANTAL_BAND],
    luft_tab: &LuftLinTabell,
) -> (f64, bool) {
    let min_d = punkt_aabb_avstand_m(m_e, m_n, nod.min_e, nod.max_e, nod.min_n, nod.max_n);
    if !nod.total_lw_a_db.is_finite() {
        return (0.0, min_d <= maxradie_m);
    }
    if min_d < MIN_BENLANGD_M {
        return (f64::INFINITY, true);
    }
    let e_dir = band_ub_energi(
        &nod.band_lw_a_db,
        nod.total_lw_a_db,
        nod.e_scale_base,
        &nod.band_e_rel,
        min_d,
        marginal_db,
        marginal_lin,
        0.0,
        1.0,
        alpha_luft,
        luft_tab,
        None,
    );
    if min_d > maxradie_m {
        return (e_dir, false);
    }
    if !e_dir.is_finite() {
        return (f64::INFINITY, true);
    }

    let mut total_e = e_dir;
    if reflexordning >= 1 && !kandidater.is_empty() {
        let min_z_ref = nod.min_z_abs.min(zm_abs);
        for r in kandidater {
            if !(r.tak_rh2000_m > min_z_ref) {
                continue;
            }
            let d_refl = punkt_aabb_avstand_m(
                r.spegel_e, r.spegel_n, nod.min_e, nod.max_e, nod.min_n, nod.max_n,
            );
            if d_refl > maxradie_m {
                continue;
            }
            let max_avst_k = ((if r.normal_e >= 0.0 {
                nod.max_e
            } else {
                nod.min_e
            }) - r.v_e0)
                * r.normal_e
                + ((if r.normal_n >= 0.0 {
                    nod.max_n
                } else {
                    nod.min_n
                }) - r.v_n0)
                    * r.normal_n;
            if max_avst_k <= 1e-6 {
                continue;
            }
            if !stralkil_traffar_aabb(
                r.spegel_e, r.spegel_n, r.v_e0, r.v_n0, r.v_e1, r.v_n1, nod.min_e, nod.max_e,
                nod.min_n, nod.max_n,
            ) {
                continue;
            }
            let loss_lin = db_till_lin(-r.reflektionsforlust_db);
            let er = band_ub_energi(
                &nod.band_lw_a_db,
                nod.total_lw_a_db,
                nod.e_scale_base,
                &nod.band_e_rel,
                d_refl,
                marginal_refl_db,
                marginal_refl_lin,
                r.reflektionsforlust_db,
                loss_lin,
                alpha_luft,
                luft_tab,
                None,
            );
            if !er.is_finite() {
                return (f64::INFINITY, true);
            }
            total_e += er;
            if !total_e.is_finite() {
                return (f64::INFINITY, true);
            }
        }
    }
    (total_e, true)
}

#[inline]
fn delta_min_max_pa_intervall(
    xa: f64,
    xb: f64,
    tak_z: f64,
    total_d: f64,
    z_s: f64,
    z_r: f64,
    r_sr: f64,
) -> (f64, f64) {
    let dz_s = tak_z - z_s;
    let dz_r = z_r - tak_z;
    let abs_s = dz_s.abs();
    let abs_r = dz_r.abs();
    let denom = abs_s + abs_r;
    let x_star = if denom > 0.0 {
        total_d * abs_s / denom
    } else {
        0.5 * total_d
    };
    let x_opt = x_star.clamp(xa, xb);
    let dl_opt = fast_hypot(x_opt, dz_s) + fast_hypot(total_d - x_opt, dz_r) - r_sr;
    let z_los_a = z_s + (z_r - z_s) * (xa / total_d);
    let z_los_b = z_s + (z_r - z_s) * (xb / total_d);
    let z_los_max = z_los_a.max(z_los_b);
    if tak_z > z_los_max && dl_opt > 0.0 {
        return (dl_opt, dl_opt);
    }
    let dl_a = fast_hypot(xa, dz_s) + fast_hypot(total_d - xa, dz_r) - r_sr;
    let dl_b = fast_hypot(xb, dz_s) + fast_hypot(total_d - xb, dz_r) - r_sr;
    let z_los_min = z_los_a.min(z_los_b);
    let d_min = if tak_z > z_los_max {
        dl_opt.max(0.0)
    } else {
        -dl_a.abs().max(dl_b.abs())
    };
    let d_max = if tak_z >= z_los_min {
        dl_a.max(dl_b).max(0.0)
    } else {
        -dl_opt.max(0.0)
    };
    (d_min, d_max)
}

const INV_KA_SAT_LIN: f64 = 0.003_981_071_705_534_972; // 10^(-24/10)
const INV_KA_SAT_SQ: f64 = INV_KA_SAT_LIN * INV_KA_SAT_LIN;
const TEN_POW_NEG_0_5: f64 = 0.316_227_766_016_837_94; // 10^(-5/10)
const TEN_POW_0_005: f64 = 1.011_579_454_259_898_6; // 10^(0.05/10)
const CURVED_32_5_LIN: f64 = 1778.279_410_038_922_8; // 10^(32.5/10)
const SKARM_MARGINAL_LIN: f64 = 18.197_008_586_099_834; // 10^(12.6/10)

#[inline]
fn ground_delta_min(d: f64, ht: f64, he: f64) -> f64 {
    if !(d > 0.0 && ht > 0.0 && he > 0.0) {
        return 0.0;
    }
    (4.0 * ht * he) / (fast_hypot(d, ht + he) + fast_hypot(d, (ht - he).abs()))
}

#[inline]
fn sinc_avklippt_ub(x: f64) -> f64 {
    if x <= 0.0 { 1.0 } else if x < PI { x.sin() / x } else { 0.0 }
}

/// Berakna matematiskt garanterat bandvist excess-tak (linjar faktor relativt `sfarisk_spridning(total_d) + luft(total_d)`).
fn berakna_skarm_excess_band(
    skarm_intervall: &[SkarmIntervall],
    total_d: f64,
    z_ground_s: f64,
    z_ground_r: f64,
    h_s_min: f64,
    h_s_max: f64,
    h_r: f64,
    _marginal_db: f64,
    marginal_lin: f64,
    tillat_baslinje_reserv: bool,
    terrang_max_curved: Option<f64>,
    vader_cache: &VaderCache,
    mut prep_opt: Option<&mut ColExcessPrep>,
) -> (Option<[f64; ANTAL_BAND]>, bool) {
    let n_int = skarm_intervall.len();
    if n_int == 0 || total_d <= 0.0 {
        return (None, false);
    }
    if let Some(ref p) = prep_opt {
        if p.state == 1 {
            return (None, false);
        }
    }

    #[inline]
    fn f_min_scr1_req(d1: f64, d2: f64, h_bas: f64, c_m_s: f64) -> f64 {
        if !(h_bas > 0.0 && d1 > 0.0 && d2 > 0.0) {
            return f64::INFINITY;
        }
        let f_lam = 0.3 * c_m_s / h_bas;
        let h_max = h_bas / 0.082;
        let h2 = h_max * h_max;
        let delta_req = h2 / (fast_hypot(d1, h_max) + d1) + h2 / (fast_hypot(d2, h_max) + d2);
        let f_fz = if delta_req > 0.0 {
            0.25 * c_m_s / delta_req
        } else {
            f64::INFINITY
        };
        f_lam.max(f_fz)
    }

    let c_m_s = vader_cache.c_m_s;
    let inv_total_d = 1.0 / total_d;
    let z_s_lo = z_ground_s + h_s_min.max(MINSTA_HOJD_M);
    let z_s_hi = z_ground_s + h_s_max.max(MINSTA_HOJD_M);
    let z_r = z_ground_r + h_r.max(MINSTA_HOJD_M);
    let r_sr_lo = fast_hypot(total_d, z_r - z_s_lo);
    let r_sr_hi = fast_hypot(total_d, z_r - z_s_hi);
    let dz_s_span = (z_s_hi - z_s_lo).abs();
    let dz_bas_g = z_ground_r - z_ground_s;

    let use_cached = n_int <= 16 && prep_opt.as_deref().is_some_and(|p| p.state == 2);
    let (d_bas_tot, inv_d_bas_tot, inv_l2_bas) = if use_cached {
        let p = prep_opt.as_deref().expect("checked");
        (p.d_bas_tot, p.inv_d_bas_tot, p.inv_l2_bas)
    } else {
        let d_bas = fast_hypot(total_d, dz_bas_g);
        if !(d_bas > 0.0) {
            if let Some(p) = prep_opt.as_deref_mut() {
                p.state = 1;
            }
            return (None, false);
        }
        (
            d_bas,
            1.0 / d_bas,
            1.0 / (total_d * total_d + dz_bas_g * dz_bas_g),
        )
    };

    let mut stack_info = [(0.0_f64, 0.0_f64, 0.0_f64, 0.0_f64); 16];
    let mut heap_info = Vec::new();
    let info_slice: &mut [(f64, f64, f64, f64)] = if n_int <= 16 {
        &mut stack_info[..n_int]
    } else {
        heap_info.resize(n_int, (0.0, 0.0, 0.0, 0.0));
        &mut heap_info
    };

    let mut max_delta_min = 0.0_f64;
    let mut min_delta_min_pos = f64::INFINITY;
    let mut min_xb_valid = f64::INFINITY;
    let mut max_xa_valid = f64::NEG_INFINITY;
    let mut n_valid = 0_usize;
    let mut h_t_min = f64::INFINITY;
    let mut d_s_max = 0.0_f64;
    let mut d_r_max = 0.0_f64;
    let mut f_req_all_valid = 0.0_f64;

    let s_proj_max = (-dz_bas_g * (z_s_hi - z_ground_s) * inv_d_bas_tot)
        .max(-dz_bas_g * (z_s_lo - z_ground_s) * inv_d_bas_tot);
    let r_proj_min = d_bas_tot - dz_bas_g * (z_r - z_ground_r) * inv_d_bas_tot;
    let mut dl_max_slice = [0.0_f64; 16];

    let mut prep_h_bas = [0.0_f64; 16];
    let mut prep_d_a = [0.0_f64; 16];
    let mut prep_d_b = [0.0_f64; 16];
    let mut prep_f_iv = [0.0_f64; 16];
    let mut proj_or_dl_rejected = false;

    for (idx, iv) in skarm_intervall.iter().enumerate() {
        let (h_bas_min, d_a, d_b, f_iv) = if use_cached {
            let p = prep_opt.as_deref().expect("checked");
            (p.h_bas_min[idx], p.d_a[idx], p.d_b[idx], p.f_iv[idx])
        } else {
            let dz_tak = iv.tak_z - z_ground_s;
            let c_a = (total_d * iv.xa + dz_bas_g * dz_tak) * inv_l2_bas;
            let h_a = (total_d * dz_tak - dz_bas_g * iv.xa) * inv_d_bas_tot;
            let c_b = (total_d * iv.xb + dz_bas_g * dz_tak) * inv_l2_bas;
            let h_b = (total_d * dz_tak - dz_bas_g * iv.xb) * inv_d_bas_tot;
            let h_bas_min = match terrang_max_curved {
                Some(z_ter_max) => h_a.min(h_b).min(iv.tak_z - z_ter_max),
                None => h_a.min(h_b),
            };
            if (n_int >= 3 || terrang_max_curved.is_some()) && !(h_bas_min > MIN_SKARM_BASHOJD_M) {
                if let Some(p) = prep_opt.as_deref_mut() {
                    p.state = 1;
                }
                return (None, false);
            }
            if c_a < 0.0 || c_b < 0.0 || c_a > 1.0 || c_b > 1.0 {
                if let Some(p) = prep_opt.as_deref_mut() {
                    p.state = 1;
                }
                return (None, false);
            }
            let d_a = c_a * d_bas_tot;
            let d_b = c_b * d_bas_tot;
            let d1_lo = d_a.min(d_b);
            let d1_hi = d_a.max(d_b);
            let d1_mid = (0.5 * d_bas_tot).clamp(d1_lo, d1_hi);
            let f_iv = if h_bas_min > MIN_SKARM_BASHOJD_M {
                f_min_scr1_req(d1_mid, d_bas_tot - d1_mid, h_bas_min, c_m_s)
            } else {
                0.0
            };
            if n_int <= 16 {
                prep_h_bas[idx] = h_bas_min;
                prep_d_a[idx] = d_a;
                prep_d_b[idx] = d_b;
                prep_f_iv[idx] = f_iv;
            }
            (h_bas_min, d_a, d_b, f_iv)
        };
        if d_a <= s_proj_max || d_b >= r_proj_min {
            proj_or_dl_rejected = true;
            if use_cached {
                return (None, false);
            }
        }
        let d1_lo = d_a.min(d_b);
        let d1_hi = d_a.max(d_b);
        let d1_mid = (0.5 * d_bas_tot).clamp(d1_lo, d1_hi);

        let (dl_min_lo, dl_max_lo) =
            delta_min_max_pa_intervall(iv.xa, iv.xb, iv.tak_z, total_d, z_s_lo, z_r, r_sr_lo);
        let (dl_min_hi, dl_max_hi) = if dz_s_span == 0.0 {
            (dl_min_lo, dl_max_lo)
        } else {
            delta_min_max_pa_intervall(iv.xa, iv.xb, iv.tak_z, total_d, z_s_hi, z_r, r_sr_hi)
        };
        let sag = if dz_s_span > 0.0 && iv.xa > 0.0 {
            0.125 * dz_s_span * dz_s_span / iv.xa
        } else {
            0.0
        };
        let dl_min = dl_min_lo.min(dl_min_hi) - sag;
        let dl_max = dl_max_lo.max(dl_max_hi);
        if idx < 16 { dl_max_slice[idx] = dl_max; }
        info_slice[idx] = (dl_min, dl_max, h_bas_min, d1_mid);
        if h_bas_min > MIN_SKARM_BASHOJD_M && dl_min > 0.0 {
            n_valid += 1;
            h_t_min = h_t_min.min(h_bas_min);
            d_s_max = d_s_max.max(d1_hi);
            d_r_max = d_r_max.max(d_bas_tot - d1_lo);
            min_xb_valid = min_xb_valid.min(iv.xb);
            max_xa_valid = max_xa_valid.max(iv.xa);
            if dl_min > max_delta_min {
                max_delta_min = dl_min;
            }
            if dl_min < min_delta_min_pos {
                min_delta_min_pos = dl_min;
            }
            if f_iv > f_req_all_valid {
                f_req_all_valid = f_iv;
            }
        } else if n_int >= 3 || terrang_max_curved.is_some() {
            proj_or_dl_rejected = true;
            if use_cached {
                return (None, false);
            }
        }
    }

    let any_fog = if use_cached {
        prep_opt.as_deref().expect("checked").any_fog
    } else {
        let af = skarm_intervall.iter().any(|iv| iv.fog_v || iv.fog_h);
        if n_int <= 16 {
            if let Some(p) = prep_opt.as_deref_mut() {
                p.state = 2;
                p.any_fog = af;
                p.d_bas_tot = d_bas_tot;
                p.inv_d_bas_tot = inv_d_bas_tot;
                p.inv_l2_bas = inv_l2_bas;
                p.h_bas_min[..n_int].copy_from_slice(&prep_h_bas[..n_int]);
                p.d_a[..n_int].copy_from_slice(&prep_d_a[..n_int]);
                p.d_b[..n_int].copy_from_slice(&prep_d_b[..n_int]);
                p.f_iv[..n_int].copy_from_slice(&prep_f_iv[..n_int]);
            }
        }
        af
    };

    if proj_or_dl_rejected || n_valid == 0 {
        return (None, false);
    }

    let mut sr_footpoint_ok = !any_fog;
    if sr_footpoint_ok {
        let mut prev_max_lage = -1.0_f64;
        for (idx, iv) in skarm_intervall.iter().enumerate() {
            let dl_m = if idx < 16 { dl_max_slice[idx] } else { info_slice[idx].1 };
            if !(dl_m > 0.0) {
                continue;
            }
            let tz = iv.tak_z;
            // Exakt min av (tz - zs)*(z_r - zs) over zs in [z_s_lo, z_s_hi]
            let z_mid = 0.5 * (tz + z_r);
            let prod_min = if z_mid >= z_s_lo && z_mid <= z_s_hi {
                (tz - z_mid) * (z_r - z_mid)
            } else {
                ((tz - z_s_lo) * (z_r - z_s_lo)).min((tz - z_s_hi) * (z_r - z_s_hi))
            };
            if iv.xa * total_d + prod_min <= 0.0 || iv.xb * total_d + prod_min <= 0.0 {
                sr_footpoint_ok = false;
                break;
            }
            let mut min_la = 1.0_f64;
            let mut max_lb = 0.0_f64;
            let n_zs = if dz_s_span == 0.0 { 1 } else { 2 };
            for zi in 0..n_zs {
                let zs = if zi == 0 { z_s_lo } else { z_s_hi };
                let inv_r_sr2 = 1.0 / (total_d * total_d + (z_r - zs) * (z_r - zs));
                let prod_sr = (tz - zs) * (z_r - zs);
                let la = (iv.xa * total_d + prod_sr) * inv_r_sr2;
                let lb = (iv.xb * total_d + prod_sr) * inv_r_sr2;
                if !(la > 1e-6 && la < 1.0 - 1e-6 && lb > 1e-6 && lb < 1.0 - 1e-6) {
                    sr_footpoint_ok = false;
                    break;
                }
                min_la = min_la.min(la);
                max_lb = max_lb.max(lb);
            }
            if !sr_footpoint_ok || min_la <= prev_max_lage {
                sr_footpoint_ok = false;
                break;
            }
            prev_max_lage = max_lb;
        }
    }

    let delta_floor = if n_int == 1 {
        max_delta_min
    } else {
        min_delta_min_pos
    };
    if !(delta_floor > 0.0) {
        return (None, false);
    }

    let f_req_floor = f_req_all_valid;
    if !f_req_floor.is_finite() || f_req_floor > vader_cache.frekvenser[ANTAL_BAND - 1] {
        return (None, false);
    }

    let mut excess = [marginal_lin; ANTAL_BAND];
    let mut any_tighter = false;

    let min_xb_gap_done = max_xa_valid - min_xb_valid;
    let mut hull_pairs = [(0.0_f64, 0.0_f64); 8];
    let mut n_hull_pairs = 0_usize;
    let mut hull_d12_min = 0.0_f64;
    let mut hull_f_req = f64::INFINITY;
    let mut rscr2_f_req = f64::INFINITY;
    let mut rscr2_pa = 0_usize;
    let mut rscr2_pb = 0_usize;

    if terrang_max_curved.is_none() && n_valid >= 2 && n_int <= 16 && min_xb_gap_done >= 0.5 && (n_int == 2 || n_valid == n_int) {
        let mut pts = [(0.0_f64, 0.0_f64, -1_isize); 66];
        let mut n_pts = 0usize;
        let slope_g = (z_ground_r - z_ground_s) * inv_total_d;
        pts[n_pts] = (0.0, z_ground_s, -1);
        n_pts += 1;
        for (bi, iv) in skarm_intervall.iter().enumerate() {
            let valid = info_slice[bi].2 > MIN_SKARM_BASHOJD_M && info_slice[bi].0 > 0.0;
            if !valid {
                continue;
            }
            if !iv.fog_v {
                pts[n_pts] = (iv.xa, z_ground_s + slope_g * iv.xa, -1);
                n_pts += 1;
            }
            pts[n_pts] = (iv.xa + iv.d, iv.tak_z, bi as isize);
            n_pts += 1;
            pts[n_pts] = (iv.xb - iv.d, iv.tak_z, bi as isize);
            n_pts += 1;
            if !iv.fog_h {
                pts[n_pts] = (iv.xb, z_ground_s + slope_g * iv.xb, -1);
                n_pts += 1;
            }
        }
        pts[n_pts] = (total_d, z_ground_r, -1);
        n_pts += 1;

        let mut kept_roof = [(0.0_f64, 0.0_f64, 0_usize); 12];
        let mut n_kept = 0usize;
        if n_int == 2 {
            for p in &pts[..n_pts] {
                if p.2 >= 0 {
                    kept_roof[n_kept] = (p.0, p.1, p.2 as usize);
                    n_kept += 1;
                }
            }
        } else {
            let grans = if total_d <= 50.0 {
                0.1
            } else if total_d < 500.0 {
                0.002 * total_d
            } else {
                1.0
            };
            let max_dev = |a: usize, b: usize| -> (f64, isize) {
                if a + 1 >= b {
                    return (0.0, -1);
                }
                let (x1, z1, _) = pts[a];
                let (x2, z2, _) = pts[b];
                let dx = x2 - x1;
                let dz = z2 - z1;
                let sq = dx * dx + dz * dz;
                if !(sq > 0.0) {
                    return (0.0, -1);
                }
                let mut mk = 0.0;
                let mut best_i = -1_isize;
                for i in (a + 1)..b {
                    let kr = (dx * (pts[i].1 - z1) - dz * (pts[i].0 - x1)).abs();
                    if kr > mk {
                        mk = kr;
                        best_i = i as isize;
                    }
                }
                (mk / sq.sqrt(), best_i)
            };
            let mut ivs_tc = [(0usize, 0usize, 0.0f64, -1isize); 10];
            let (r0, p0) = max_dev(0, n_pts - 1);
            ivs_tc[0] = (0, n_pts - 1, r0, p0);
            let mut n_seg = 1usize;
            while n_seg < 10 {
                let mut best_k: Option<(usize, f64, usize)> = None;
                for (k, &(_, _, rm, pt)) in ivs_tc[..n_seg].iter().enumerate() {
                    if pt >= 0 && rm > grans && best_k.is_none_or(|(_, brm, _)| rm > brm) {
                        best_k = Some((k, rm, pt as usize));
                    }
                }
                let Some((k, _, pt)) = best_k else { break };
                let (a, b, _, _) = ivs_tc[k];
                let (r1, p1) = max_dev(a, pt);
                let (r2, p2) = max_dev(pt, b);
                ivs_tc.copy_within(k + 1..n_seg, k + 2);
                ivs_tc[k] = (a, pt, r1, p1);
                ivs_tc[k + 1] = (pt, b, r2, p2);
                n_seg += 1;
            }
            for &(_, slut, _, _) in &ivs_tc[..n_seg] {
                if pts[slut].2 >= 0 && n_kept < 12 {
                    kept_roof[n_kept] = (pts[slut].0, pts[slut].1, pts[slut].2 as usize);
                    n_kept += 1;
                }
            }
        }

        let pick_pair = |zs: f64| -> Option<(usize, usize, f64)> {
            let r_sr = fast_hypot(total_d, z_r - zs);
            let mut prim_idx = None;
            let mut best_dl = f64::NEG_INFINITY;
            for (i, &(px, pz, _)) in kept_roof[..n_kept].iter().enumerate() {
                let zsikt = zs + (z_r - zs) * (px / total_d);
                let mut dl = fast_hypot(px, pz - zs) + fast_hypot(total_d - px, z_r - pz) - r_sr;
                if pz < zsikt {
                    dl = -dl;
                }
                if dl > best_dl {
                    best_dl = dl;
                    prim_idx = Some(i);
                }
            }
            let pi = prim_idx?;
            if !(best_dl > 0.0) {
                return None;
            }
            let (px, pz, pbi) = kept_roof[pi];
            let mut sec_bi = None;
            let mut best_dl2 = f64::NEG_INFINITY;
            for &(cx, cz, cbi) in &kept_roof[..n_kept] {
                if cbi == pbi {
                    continue;
                }
                let dl2 = if cx < px {
                    let zs2 = zs + (pz - zs) * (cx / px);
                    let d2 = fast_hypot(cx, cz - zs) + fast_hypot(px - cx, pz - cz) - fast_hypot(px, pz - zs);
                    if cz < zs2 { -d2 } else { d2 }
                } else {
                    let zs2 = pz + (z_r - pz) * ((cx - px) / (total_d - px));
                    let d2 = fast_hypot(cx - px, cz - pz)
                        + fast_hypot(total_d - cx, z_r - cz)
                        - fast_hypot(total_d - px, z_r - pz);
                    if cz < zs2 { -d2 } else { d2 }
                };
                if dl2 > best_dl2 {
                    best_dl2 = dl2;
                    sec_bi = Some(cbi);
                }
            }
            let sbi = sec_bi?;
            if !(best_dl2 > 0.0) {
                return None;
            }
            // Compute f_req for r_scr2 == 1.0 (overgang_hojd & overgang_fresnelzon on secondary edge)
            let mut sx = 0.0_f64;
            let mut sz = 0.0_f64;
            let mut best_sec_dl = f64::NEG_INFINITY;
            for &(cx, cz, cbi) in &kept_roof[..n_kept] {
                if cbi != sbi { continue; }
                let dl2 = if cx < px {
                    let zs2 = zs + (pz - zs) * (cx / px);
                    let d2 = fast_hypot(cx, cz - zs) + fast_hypot(px - cx, pz - cz) - fast_hypot(px, pz - zs);
                    if cz < zs2 { -d2 } else { d2 }
                } else {
                    let zs2 = pz + (z_r - pz) * ((cx - px) / (total_d - px));
                    let d2 = fast_hypot(cx - px, cz - pz) + fast_hypot(total_d - cx, z_r - cz) - fast_hypot(total_d - px, z_r - pz);
                    if cz < zs2 { -d2 } else { d2 }
                };
                if dl2 > best_sec_dl {
                    best_sec_dl = dl2;
                    sx = cx;
                    sz = cz;
                }
            }
            // Exact sekundarkantgeometri check using ground footpoint of pbi (matches nord2000_terrang.rs:708)
            let p_iv = &skarm_intervall[pbi];
            let (wx, ex) = if sx < px { (p_iv.xa, 0.0) } else { (p_iv.xb, total_d) };
            let wz = z_ground_s + slope_g * wx;
            let ez = if sx < px { zs } else { z_r };
            let l_se = fast_hypot(ex - sx, ez - sz);
            let l_sw = fast_hypot(wx - sx, wz - sz);
            let f_r2 = if l_sw > 0.0 && l_se > 0.0 {
                let skala = l_se / l_sw;
                let x0 = sx + skala * (wx - sx);
                let z0 = sz + skala * (wz - sz);
                let (ax, az, bx, bz) = if sx < px { (x0, z0, px, pz) } else { (px, pz, x0, z0) };
                let abx = bx - ax;
                let abz = bz - az;
                let abl = fast_hypot(abx, abz);
                if abl > 0.0 {
                    let h_2 = (abx * (sz - az) - abz * (sx - ax)) / abl;
                    let d1_2 = ((sx - ax) * abx + (sz - az) * abz) / abl;
                    let d2_2 = abl - d1_2;
                    if h_2 > 0.0 && d1_2 > 0.0 && d2_2 > 0.0 {
                        f_min_scr1_req(d1_2, d2_2, h_2, c_m_s)
                    } else {
                        f64::INFINITY
                    }
                } else {
                    f64::INFINITY
                }
            } else {
                f64::INFINITY
            };
            if pbi < sbi {
                Some((pbi, sbi, f_r2))
            } else {
                Some((sbi, pbi, f_r2))
            }
        };

        let pair_lo = pick_pair(z_s_lo);
        let pair_hi = if dz_s_span == 0.0 {
            pair_lo
        } else {
            pick_pair(z_s_hi)
        };

        if let (Some((ba1, bb1, fr1)), Some((ba2, bb2, fr2))) = (pair_lo, pair_hi) {
            let pairs_to_check = [(ba1, bb1), (ba2, bb2)];
            let n_pcheck = if ba1 == ba2 && bb1 == bb2 { 1 } else { 2 };
            {
                let mut d12_min = f64::INFINITY;
                let mut f_req_h = 0.0_f64;
                let mut gap_hk = f64::INFINITY;
                let dx_bas = total_d;
                let dz_bas = z_ground_r - z_ground_s;
                let inv_l2 = 1.0 / (dx_bas * dx_bas + dz_bas * dz_bas);
                let mut ok_pairs = true;
                for &(pa, pb) in &pairs_to_check[..n_pcheck] {
                    gap_hk = gap_hk.min(skarm_intervall[pb].xa - skarm_intervall[pa].xb);
                    for &(px, pz, bi) in &kept_roof[..n_kept] {
                        if bi != pa && bi != pb {
                            continue;
                        }
                        let c_t = (dx_bas * px + dz_bas * (pz - z_ground_s)) * inv_l2;
                        let d1_b = c_t * d_bas_tot;
                        let h_b = (dx_bas * (pz - z_ground_s) - dz_bas * px) / d_bas_tot;
                        f_req_h = f_req_h.max(f_min_scr1_req(d1_b, d_bas_tot - d1_b, h_b, c_m_s));
                    }
                    let sag_1 = if dz_s_span > 0.0 && skarm_intervall[pa].xa > 0.0 {
                        0.125 * dz_s_span * dz_s_span / skarm_intervall[pa].xa
                    } else {
                        0.0
                    };
                    for &(x0, z0, b0) in &kept_roof[..n_kept] {
                        if b0 != pa { continue; }
                        for &(x1, z1, b1) in &kept_roof[..n_kept] {
                            if b1 != pb || !(x1 > x0) { continue; }
                            let d01 = fast_hypot(x1 - x0, z1 - z0);
                            d12_min = d12_min.min(d01);
                            let d2r = fast_hypot(total_d - x1, z_r - z1) - fast_hypot(total_d - x0, z_r - z0);
                            let p_ds2 = d01 + d2r;
                            let mut p_ds1 = fast_hypot(x0, z0 - z_s_lo) + d01 - fast_hypot(x1, z1 - z_s_lo);
                            if dz_s_span != 0.0 {
                                p_ds1 = p_ds1.min(fast_hypot(x0, z0 - z_s_hi) + d01 - fast_hypot(x1, z1 - z_s_hi));
                            }
                            p_ds1 -= sag_1;
                            if p_ds1 > 0.0 && p_ds2 > 0.0 && n_hull_pairs < 8 {
                                let mut dominerad = false;
                                let mut i = 0;
                                while i < n_hull_pairs {
                                    let (q1, q2) = hull_pairs[i];
                                    if q1 <= p_ds1 && q2 <= p_ds2 { dominerad = true; break; }
                                    if p_ds1 <= q1 && p_ds2 <= q2 {
                                        hull_pairs[i] = hull_pairs[n_hull_pairs - 1];
                                        n_hull_pairs -= 1;
                                    } else { i += 1; }
                                }
                                if !dominerad {
                                    hull_pairs[n_hull_pairs] = (p_ds1, p_ds2);
                                    n_hull_pairs += 1;
                                }
                            } else {
                                ok_pairs = false;
                            }
                        }
                    }
                }
                if ok_pairs && n_hull_pairs > 0 && d12_min.is_finite() && gap_hk >= 0.5 && f_req_h.is_finite() {
                    hull_d12_min = d12_min;
                    hull_f_req = f_req_h;
                    if n_pcheck == 1 && n_int == 2 && n_valid == 2 {
                        rscr2_f_req = f_req_h.max(fr1.max(fr2));
                        rscr2_pa = ba1;
                        rscr2_pb = bb1;
                    }
                } else {
                    n_hull_pairs = 0;
                }
            }
        }
    }

    #[inline]
    fn inv_ka_lut() -> &'static [f64; 513] {
        static LUT: std::sync::OnceLock<[f64; 513]> = std::sync::OnceLock::new();
        LUT.get_or_init(|| {
            let mut arr = [0.0_f64; 513];
            for i in 0..=512 {
                let u = (i as f64) * (6.25 / 512.0);
                let base = if u <= 0.0 {
                    1.0
                } else {
                    let x = u.sqrt();
                    let t = x.tanh() / x;
                    t * t
                };
                arr[i] = (TEN_POW_NEG_0_5 * base).max(INV_KA_SAT_LIN);
            }
            arr
        })
    }

    #[inline]
    fn inv_ka_cap24_lin(delta: f64, b: usize, vc: &VaderCache, lut: &[f64; 513]) -> f64 {
        if delta >= vc.delta_sat[b] {
            INV_KA_SAT_LIN
        } else if delta >= vc.delta_asympt[b] {
            (TEN_POW_NEG_0_5 / (vc.ka_k[b] * delta)).max(INV_KA_SAT_LIN)
        } else {
            let u = vc.ka_k[b] * delta;
            let idx = ((u * (512.0 / 6.25)) as usize).min(511);
            lut[idx]
        }
    }

    let (w_single, h_single) = if n_int == 1 && n_valid == 1 {
        (
            (skarm_intervall[0].xb - skarm_intervall[0].xa).max(0.0),
            info_slice[0].2,
        )
    } else {
        (0.0, 0.0)
    };
    let has_min_pos = min_delta_min_pos.is_finite() && min_delta_min_pos > 0.0;
    let cos_phi = total_d * inv_d_bas_tot;
    let hs_perp = h_s_min.max(MINSTA_HOJD_M) * cos_phi;
    let hr_perp = h_r.max(MINSTA_HOJD_M) * cos_phi;
    let delta_s_min = ground_delta_min(d_s_max, h_t_min, hs_perp);
    let delta_r_min = ground_delta_min(d_r_max, h_t_min, hr_perp);
    let (delta_s_r2, delta_r_r2) = if rscr2_f_req.is_finite() {
        let iv_a = &skarm_intervall[rscr2_pa];
        let iv_b = &skarm_intervall[rscr2_pb];
        let ca = (total_d * iv_a.xb + dz_bas_g * (iv_a.tak_z - z_ground_s)) * inv_l2_bas;
        let cb = (total_d * iv_b.xa + dz_bas_g * (iv_b.tak_z - z_ground_s)) * inv_l2_bas;
        let ds_pa = ca * d_bas_tot;
        let dr_pb = d_bas_tot - cb * d_bas_tot;
        (
            ground_delta_min(ds_pa, info_slice[rscr2_pa].2, hs_perp),
            ground_delta_min(dr_pb, info_slice[rscr2_pb].2, hr_perp),
        )
    } else {
        (delta_s_min, delta_r_min)
    };
    let ka_lut = inv_ka_lut();

    for b in (0..ANTAL_BAND).rev() {
        let f = vader_cache.frekvenser[b];
        if f < f_req_floor {
            break;
        }
        let lam = c_m_s / f;
        if terrang_max_curved.is_some() {
            if !has_min_pos {
                continue;
            }
            let inv_ka_min = inv_ka_cap24_lin(min_delta_min_pos, b, vader_cache, ka_lut);
            let cap_lin = marginal_lin.min(inv_ka_min * CURVED_32_5_LIN);
            if cap_lin < marginal_lin {
                excess[b] = cap_lin;
                any_tighter = true;
            }
            continue;
        }
        let inv_ka_floor = inv_ka_cap24_lin(delta_floor, b, vader_cache, ka_lut);
        let _ = (w_single, h_single);
        let no_turb = vader_cache.no_turb;
        let use_r2_geom = n_valid == n_int && n_hull_pairs > 0 && f >= rscr2_f_req && hull_d12_min >= lam;
        let ds_use = if use_r2_geom { delta_s_r2 } else { delta_s_min };
        let dr_use = if use_r2_geom { delta_r_r2 } else { delta_r_min };
        let fs_coh = sinc_avklippt_ub(0.23 * PI * ds_use / lam);
        let fr_coh = sinc_avklippt_ub(0.23 * PI * dr_use / lam);
        let pg_lin = (2.0 + 2.0 * fs_coh) * (2.0 + 2.0 * fr_coh);
        let single_margin_lin = if no_turb {
            let res_db = if n_valid < n_int {
                4.5
            } else if n_int >= 2 {
                match b {
                    0..=2 => 2.5,
                    3..=18 => 1.5,
                    _ => 0.8,
                }
            } else {
                match b {
                    0..=18 => 1.5,
                    _ => 0.8,
                }
            };
            pg_lin * db_till_lin(res_db)
        } else {
            SKARM_MARGINAL_LIN.max(pg_lin * db_till_lin(4.5))
        };
        let mut cap_lin = marginal_lin.min(inv_ka_floor * single_margin_lin);
        if no_turb && b >= 6 && n_valid == n_int && n_hull_pairs > 0 && f >= hull_f_req && hull_d12_min >= lam {
            let hull_res_db = if n_int == 2 {
                match b {
                    6 => 4.2,
                    7 => 3.6,
                    8 => 3.0,
                    9 => 2.5,
                    10 => 2.0,
                    _ => 1.5,
                }
            } else {
                match b {
                    6..=15 => 8.2,
                    16..=19 => 6.0,
                    _ => 4.5,
                }
            };
            let hull_margin_lin = pg_lin * db_till_lin(hull_res_db);
            if cap_lin > INV_KA_SAT_SQ * hull_margin_lin {
                let mut inv_ka12_max = 0.0_f64;
                for i in 0..n_hull_pairs {
                    let (ds1, ds2) = hull_pairs[i];
                    let s = inv_ka_cap24_lin(ds1, b, vader_cache, ka_lut) * inv_ka_cap24_lin(ds2, b, vader_cache, ka_lut);
                    if s > inv_ka12_max {
                        inv_ka12_max = s;
                    }
                }
                cap_lin = cap_lin.min(inv_ka12_max * hull_margin_lin);
            }
        }
        if tillat_baslinje_reserv && !sr_footpoint_ok && has_min_pos {
            let inv_ka_bas = if delta_floor == min_delta_min_pos {
                inv_ka_floor
            } else {
                inv_ka_cap24_lin(min_delta_min_pos, b, vader_cache, ka_lut)
            };
            cap_lin = cap_lin.max(inv_ka_bas * TEN_POW_0_005);
        }
        if cap_lin < marginal_lin {
            excess[b] = cap_lin;
            any_tighter = true;
        }
    }
    let sr_all_ok = sr_footpoint_ok && n_valid == n_int;
    if any_tighter {
        (Some(excess), sr_all_ok)
    } else {
        (None, sr_all_ok)
    }
}

#[inline]
fn valj_band_mask_for_kalla(
    k_lin: &KallaLin,
    lw_slice: &[f64],
    a_vagning_db: &[f64; ANTAL_BAND],
    d2: f64,
    spridning_db: f64,
    luft_lin_opt: Option<&[f64; ANTAL_BAND]>,
    luft_db_opt: Option<&[f64; ANTAL_BAND]>,
    excess_lin_opt: Option<&[f64; ANTAL_BAND]>,
    marginal_db: f64,
    marginal_lin: f64,
    extra_forlust_db: f64,
    loss_lin: f64,
    max_skip_budget: f64,
    allow_partial_mask: bool,
) -> (u32, f64) {
    if !(max_skip_budget > 0.0) {
        return (ALL_BANDS_MASK, 0.0);
    }
    let mut ub_b = [0.0_f64; ANTAL_BAND];
    let mut ub_sum = 0.0_f64;
    let mut min_ub = f64::INFINITY;
    let mut active_mask = 0_u32;
    let mut ord = [0_usize; ANTAL_BAND];
    let mut n_act = 0_usize;

    if let (Some(luft_lin), true) = (
        luft_lin_opt,
        k_lin.e_scale_base > 0.0 && loss_lin > 0.0 && loss_lin.is_finite() && d2 > 0.0 && d2.is_finite(),
    ) {
        let base = (k_lin.e_scale_base / d2) * loss_lin * (1.0 + 1.0e-12);
        if !base.is_finite() {
            return (ALL_BANDS_MASK, 0.0);
        }
        if let Some(exc_lin) = excess_lin_opt {
            for b in 0..ANTAL_BAND {
                let er = k_lin.e_rel[b];
                if er <= 0.0 {
                    continue;
                }
                let e = base * er * luft_lin[b] * exc_lin[b];
                if !e.is_finite() {
                    return (ALL_BANDS_MASK, 0.0);
                }
                if e > 0.0 {
                    ub_b[b] = e;
                    ub_sum += e;
                    if e < min_ub {
                        min_ub = e;
                    }
                    active_mask |= 1_u32 << b;
                    ord[n_act] = b;
                    n_act += 1;
                }
            }
        } else {
            let base_m = base * marginal_lin;
            if !base_m.is_finite() {
                return (ALL_BANDS_MASK, 0.0);
            }
            for b in 0..ANTAL_BAND {
                let er = k_lin.e_rel[b];
                if er <= 0.0 {
                    continue;
                }
                let e = base_m * er * luft_lin[b];
                if !e.is_finite() {
                    return (ALL_BANDS_MASK, 0.0);
                }
                if e > 0.0 {
                    ub_b[b] = e;
                    ub_sum += e;
                    if e < min_ub {
                        min_ub = e;
                    }
                    active_mask |= 1_u32 << b;
                    ord[n_act] = b;
                    n_act += 1;
                }
            }
        }
    } else {
        if !spridning_db.is_finite() {
            return (ALL_BANDS_MASK, 0.0);
        }
        let luft_db = luft_db_opt.expect("luft_db required in fallback");
        for b in 0..ANTAL_BAND {
            let lw = lw_slice[b];
            if !lw.is_finite() {
                continue;
            }
            let exc = match excess_lin_opt {
                Some(s) => 10.0 * s[b].log10(),
                None => marginal_db,
            };
            let l_ub = lw + a_vagning_db[b] + spridning_db + luft_db[b] + exc - extra_forlust_db;
            let e = (0.1 * LN_10 * l_ub).exp();
            if !e.is_finite() {
                return (ALL_BANDS_MASK, 0.0);
            }
            if e > 0.0 {
                ub_b[b] = e;
                ub_sum += e;
                if e < min_ub {
                    min_ub = e;
                }
                active_mask |= 1_u32 << b;
                ord[n_act] = b;
                n_act += 1;
            }
        }
    }

    if active_mask == 0 || ub_sum == 0.0 {
        return (0, 0.0);
    }
    if ub_sum <= max_skip_budget {
        return (0, ub_sum);
    }
    if !allow_partial_mask {
        return (active_mask, 0.0);
    }
    let cap = (0.035 * ub_sum).min(max_skip_budget);
    if !(cap > 0.0) || min_ub > cap {
        return (active_mask, 0.0);
    }
    for i in 1..n_act {
        let key = ord[i];
        let ke = ub_b[key];
        let mut j = i;
        while j > 0 && ub_b[ord[j - 1]] > ke {
            ord[j] = ord[j - 1];
            j -= 1;
        }
        ord[j] = key;
    }
    let mut skipped_e = 0.0_f64;
    for &b in &ord[..n_act] {
        if skipped_e + ub_b[b] <= cap {
            active_mask &= !(1_u32 << b);
            skipped_e += ub_b[b];
        } else {
            break;
        }
    }
    (active_mask, skipped_e)
}

#[inline]
fn eval_grupp_med_profil(
    indata: &Mode2Indata,
    grupp: &KallGrupp,
    grupp_kallor: &[usize],
    kalla_lin: &[KallaLin],
    mh: f64,
    d_path: f64,
    marginal_db: f64,
    marginal_lin: f64,
    extra_forlust_db: f64,
    loss_lin: f64,
    excess_lin_opt: Option<&[f64; ANTAL_BAND]>,
    allow_partial_mask: bool,
    faktor: f64,
    _heap_andlig: f64,
    prof: &mut TerrangprofilData,
    vader_cache: &VaderCache,
    luft_tab: &LuftLinTabell,
    n2k: &mut Nord2000Scratch,
    reserv_total: &AtomicU64,
    beraknad_energi: &mut f64,
    last_summa: &mut f64,
    par_count: &mut u64,
    uppskattade_banor: &mut u64,
) -> Result<(), String> {
    prof.mottagare_hojd_m = mh;
    let use_mask = faktor > 0.0 && *beraknad_energi > 0.0 && d_path >= MIN_BENLANGD_M;
    let d2 = d_path * d_path;
    let mut luft_lin_stack = [0.0; ANTAL_BAND];
    let mut luft_db_opt: Option<[f64; ANTAL_BAND]> = None;
    let mut spridning_db = 0.0;
    let luft_lin_opt: Option<&[f64; ANTAL_BAND]> = if use_mask {
        if let Some(row) = luft_tab.rad(d_path) {
            Some(row)
        } else {
            let db = luftabsorption_ub_snabb(&vader_cache.alpha_luft, d_path);
            for b in 0..ANTAL_BAND {
                luft_lin_stack[b] = (0.1 * LN_10 * db[b]).exp();
            }
            Some(&luft_lin_stack)
        }
    } else {
        None
    };
    let get_fallback_db = |luft_db_opt: &mut Option<[f64; ANTAL_BAND]>, spr_db: &mut f64| {
        if luft_db_opt.is_none() {
            *spr_db = -10.0 * (4.0 * PI * d2).log10();
            *luft_db_opt = Some(luftabsorption_ub_snabb(&vader_cache.alpha_luft, d_path));
        }
    };
    for &ki in &grupp_kallor[grupp.kall_start..grupp.kall_slut] {
        prof.kalla_hojd_m = indata.k_h[ki];
        let lw_slice = &indata.lw_db[ki * ANTAL_BAND..(ki + 1) * ANTAL_BAND];
        let k_lin = &kalla_lin[ki];
        let (band_mask, skipped_e) = if use_mask && *beraknad_energi > 0.0 {
            let perm_budget = (0.15 * faktor * *beraknad_energi - *last_summa).max(0.0);
            if k_lin.e_scale_base <= 0.0 || loss_lin <= 0.0 || !loss_lin.is_finite() {
                get_fallback_db(&mut luft_db_opt, &mut spridning_db);
            }
            valj_band_mask_for_kalla(
                k_lin,
                lw_slice,
                &indata.a_vagning_db,
                d2,
                spridning_db,
                luft_lin_opt,
                luft_db_opt.as_ref(),
                excess_lin_opt,
                marginal_db,
                marginal_lin,
                extra_forlust_db,
                loss_lin,
                0.08 * perm_budget,
                allow_partial_mask,
            )
        } else {
            (ALL_BANDS_MASK, 0.0)
        };
        if band_mask == 0 {
            *last_summa += skipped_e;
            *par_count += 1;
            *uppskattade_banor += 1;
            continue;
        }
        let eval_mask = if allow_partial_mask { band_mask } else { ALL_BANDS_MASK };
        let (h_db, anvande_reserv) = nord2000_med_reserv_bandmask_utan_tc(
            prof,
            &indata.vader,
            vader_cache,
            indata.tillat_baslinje_reserv,
            n2k,
            eval_mask,
        )?;
        if anvande_reserv {
            reserv_total.fetch_add(1, Ordering::Relaxed);
        }
        let eff_mask = if anvande_reserv || !allow_partial_mask {
            ALL_BANDS_MASK
        } else {
            *last_summa += skipped_e;
            band_mask
        };
        *beraknad_energi += summa_energi_fran_band_och_vagning(
            lw_slice,
            &h_db,
            &indata.a_vagning_db,
            extra_forlust_db,
            eff_mask,
        );
        *par_count += 1;
        *uppskattade_banor += 1;
    }
    Ok(())
}

#[inline]
fn eval_grupp_reflex_med_profil(
    indata: &Mode2Indata,
    grupp: &KallGrupp,
    grupp_kallor: &[usize],
    kalla_lin: &[KallaLin],
    k_z_abs: &[f64],
    mh: f64,
    zm_abs: f64,
    d1: f64,
    d2_len: f64,
    marginal_db: f64,
    marginal_lin: f64,
    excess_lin_opt: Option<&[f64; ANTAL_BAND]>,
    allow_partial_mask: bool,
    faktor: f64,
    _heap_andlig: f64,
    rk: &ReflexKandidat,
    prof: &mut TerrangprofilData,
    vader_cache: &VaderCache,
    luft_tab: &LuftLinTabell,
    n2k: &mut Nord2000Scratch,
    reserv_total: &AtomicU64,
    beraknad_energi: &mut f64,
    last_summa: &mut f64,
    par_count: &mut u64,
    uppskattade_banor: &mut u64,
) -> Result<(), String> {
    let d_refl = d1 + d2_len;
    let frac = d1 / d_refl;
    prof.mottagare_hojd_m = mh;
    let use_mask = faktor > 0.0 && *beraknad_energi > 0.0 && d_refl >= MIN_BENLANGD_M;
    let d_refl_sq = d_refl * d_refl;
    let loss_lin = db_till_lin(-rk.reflektionsforlust_db);
    let mut luft_lin_stack = [0.0; ANTAL_BAND];
    let mut luft_db_opt: Option<[f64; ANTAL_BAND]> = None;
    let mut spridning_db = 0.0;
    let luft_lin_opt: Option<&[f64; ANTAL_BAND]> = if use_mask {
        if let Some(row) = luft_tab.rad(d_refl) {
            Some(row)
        } else {
            let db = luftabsorption_ub_snabb(&vader_cache.alpha_luft, d_refl);
            for b in 0..ANTAL_BAND {
                luft_lin_stack[b] = (0.1 * LN_10 * db[b]).exp();
            }
            Some(&luft_lin_stack)
        }
    } else {
        None
    };
    let get_fallback_db = |luft_db_opt: &mut Option<[f64; ANTAL_BAND]>, spr_db: &mut f64| {
        if luft_db_opt.is_none() {
            *spr_db = -10.0 * (4.0 * PI * d_refl_sq).log10();
            *luft_db_opt = Some(luftabsorption_ub_snabb(&vader_cache.alpha_luft, d_refl));
        }
    };
    for &ki in &grupp_kallor[grupp.kall_start..grupp.kall_slut] {
        let zk_abs = k_z_abs[ki];
        let z_refl_abs = zk_abs + (zm_abs - zk_abs) * frac;
        if !(rk.tak_rh2000_m > z_refl_abs) {
            continue;
        }
        prof.kalla_hojd_m = indata.k_h[ki];
        let lw_slice = &indata.lw_db[ki * ANTAL_BAND..(ki + 1) * ANTAL_BAND];
        let k_lin = &kalla_lin[ki];
        let (band_mask, skipped_e) = if use_mask && *beraknad_energi > 0.0 {
            let perm_budget = (0.15 * faktor * *beraknad_energi - *last_summa).max(0.0);
            if k_lin.e_scale_base <= 0.0 || loss_lin <= 0.0 || !loss_lin.is_finite() {
                get_fallback_db(&mut luft_db_opt, &mut spridning_db);
            }
            valj_band_mask_for_kalla(
                k_lin,
                lw_slice,
                &indata.a_vagning_db,
                d_refl_sq,
                spridning_db,
                luft_lin_opt,
                luft_db_opt.as_ref(),
                excess_lin_opt,
                marginal_db,
                marginal_lin,
                rk.reflektionsforlust_db,
                loss_lin,
                0.08 * perm_budget,
                allow_partial_mask,
            )
        } else {
            (ALL_BANDS_MASK, 0.0)
        };
        if band_mask == 0 {
            *last_summa += skipped_e;
            *par_count += 1;
            *uppskattade_banor += 1;
            continue;
        }
        let eval_mask = if allow_partial_mask { band_mask } else { ALL_BANDS_MASK };
        let (h_db, anvande_reserv) = nord2000_med_reserv_bandmask_utan_tc(
            prof,
            &indata.vader,
            vader_cache,
            indata.tillat_baslinje_reserv,
            n2k,
            eval_mask,
        )?;
        if anvande_reserv {
            reserv_total.fetch_add(1, Ordering::Relaxed);
        }
        let eff_mask = if anvande_reserv || !allow_partial_mask {
            ALL_BANDS_MASK
        } else {
            *last_summa += skipped_e;
            band_mask
        };
        *beraknad_energi += summa_energi_fran_band_och_vagning(
            lw_slice,
            &h_db,
            &indata.a_vagning_db,
            rk.reflektionsforlust_db,
            eff_mask,
        );
        *par_count += 1;
        *uppskattade_banor += 1;
    }
    Ok(())
}

#[inline]
fn forbered_prof_med_tc(
    scen: &ScenIndex,
    benen: &[Ben],
    forenkla_tc: bool,
    okant_hit: &AtomicBool,
    scen_scratch: &mut ScenScratch,
    n2k: &mut Nord2000Scratch,
    ut_prof: &mut TerrangprofilData,
) -> Result<(), String> {
    scen.bygg_profil_fran_intervall_in_buf(
        benen,
        0.0,
        0.0,
        forenkla_tc,
        okant_hit,
        scen_scratch,
        ut_prof,
    )?;
    if forenkla_tc && ut_prof.x_m.len() > 12 {
        forenkla_terrang_tc101327_in_buf(ut_prof, &mut n2k.terrang)?;
        std::mem::swap(ut_prof, &mut n2k.terrang.tc_prof);
    }
    Ok(())
}

pub fn kor_mode2(indata: &Mode2Indata) -> Result<Mode2Utdata, String> {
    let vader_cache = VaderCache::ny(&indata.vader)?;
    let _ = indata.kontrollmottagare_antal;
    let scen = ScenIndex::ny(indata)?;

    let n_k = indata.k_e.len();
    let n_m = indata.m_e.len();

    for (ki, &kh) in indata.k_h.iter().enumerate() {
        if !kh.is_finite() || kh < 0.0 {
            return Err(format!("Kallsegment {ki}: ogiltig hojd {kh}."));
        }
    }
    for (mi, &mh) in indata.m_h.iter().enumerate() {
        if !mh.is_finite() || mh < 0.0 {
            return Err(format!("Mottagare {mi}: ogiltig hojd {mh}."));
        }
    }

    if !scen.byggnader.is_empty() {
        for (ki, (&ke, &kn)) in indata.k_e.iter().zip(indata.k_n.iter()).enumerate() {
            if scen.punkt_i_nagon_byggnad_strikt(ke, kn) {
                return Err(format!(
                    "Kallsegment {ki} (E {ke:.2}, N {kn:.2}) ligger inuti en byggnad."
                ));
            }
        }
        for (mi, (&me, &mn)) in indata.m_e.iter().zip(indata.m_n.iter()).enumerate() {
            if scen.punkt_i_nagon_byggnad_strikt(me, mn) {
                return Err(format!(
                    "Mottagare {mi} (E {me:.2}, N {mn:.2}) ligger inuti en byggnad."
                ));
            }
        }
    }

    let mut k_z_ground = Vec::with_capacity(n_k);
    let mut k_z_abs = Vec::with_capacity(n_k);
    for ki in 0..n_k {
        let zg = scen.markhojd_m(indata.k_e[ki], indata.k_n[ki]);
        k_z_ground.push(zg);
        k_z_abs.push(zg + indata.k_h[ki]);
    }

    let (grupper, grupp_kallor, kalla_lin) = bygg_kallgrupper(indata, &scen, &k_z_ground, &k_z_abs);
    let n_grupp = grupper.len();
    let (noder, perm) = bygg_kalltrad(&grupper, indata.lovstorlek as usize);
    let luft_tab = LuftLinTabell::ny(&vader_cache.alpha_luft, indata.maxradie_m);

    // Gruppera mottagare i vertikala kolumner (me, mn, m_byggnad_idx)
    let mut kol_map: HashMap<(u64, u64, i32), usize> = HashMap::with_capacity(n_m);
    let mut raw_kols: Vec<Vec<usize>> = Vec::with_capacity(n_m);
    for mi in 0..n_m {
        let key = (
            indata.m_e[mi].to_bits(),
            indata.m_n[mi].to_bits(),
            indata.m_byggnad_idx[mi],
        );
        if let Some(&ci) = kol_map.get(&key) {
            raw_kols[ci].push(mi);
        } else {
            let ci = raw_kols.len();
            kol_map.insert(key, ci);
            raw_kols.push(vec![mi]);
        }
    }
    let mut kolumner = Vec::with_capacity(raw_kols.len());
    let mut kol_mottagare = Vec::with_capacity(n_m);
    for ms in raw_kols {
        let m0 = ms[0];
        let me = indata.m_e[m0];
        let mn = indata.m_n[m0];
        let z_ground = scen.markhojd_m(me, mn);
        let mut min_zm_abs = f64::INFINITY;
        let m_start = kol_mottagare.len();
        for &mi in &ms {
            kol_mottagare.push(mi);
            min_zm_abs = min_zm_abs.min(z_ground + indata.m_h[mi]);
        }
        let m_slut = kol_mottagare.len();
        let m_bygg = if indata.m_byggnad_idx[m0] >= 0 {
            Some(indata.m_byggnad_idx[m0] as usize)
        } else {
            None
        };
        kolumner.push(MottagarKolumn {
            me,
            mn,
            m_bygg,
            z_ground,
            min_zm_abs,
            m_start,
            m_slut,
        });
    }

    let plan_dir_ok = scen.terrang_ar_globalt_plan && scen.byggnader.is_empty();
    let plan_refl_ok = scen.terrang_ar_konstant.is_some() && scen.byggnader.is_empty();
    let marginal_dir_db = if plan_dir_ok {
        PLAN_MARGINAL_TAK_DB
    } else if scen.terrang_ar_globalt_plan {
        indata.ovre_grans_marginal_db.max(SKARM_MARGINAL_DB)
    } else {
        indata.ovre_grans_marginal_db.max(45.0)
    };
    let marginal_refl_db = if plan_refl_ok {
        PLAN_MARGINAL_TAK_DB
    } else if scen.terrang_ar_konstant.is_some() {
        indata.ovre_grans_marginal_db.max(SKARM_MARGINAL_DB)
    } else if scen.terrang_ar_globalt_plan {
        indata.ovre_grans_marginal_db.max(13.5)
    } else {
        indata.ovre_grans_marginal_db.max(45.0)
    };
    let marginal_db = marginal_dir_db;
    let marginal_lin = db_till_lin(marginal_db);
    let marginal_refl_lin = db_till_lin(marginal_refl_db);
    let plan_oavskarmad_lin = db_till_lin(PLAN_MARGINAL_TAK_DB);
    let kan_skarm_bound = indata.vader.cv2 == 0.0 && indata.vader.ct2 == 0.0;
    let terrang_max_curved = if scen.terrang_ar_globalt_plan { None } else { Some(scen.terrang_max_m) };
    let kan_skarm_bound_refl =
        (scen.terrang_ar_konstant.is_some() || !scen.terrang_ar_globalt_plan) && indata.vader.cv2 == 0.0 && indata.vader.ct2 == 0.0;
    let k_rot_opt = noder.first().map(|r| {
        (
            r.min_e,
            r.max_e,
            r.min_n,
            r.max_n,
            r.min_z_abs,
        )
    });

    let okant_hit = AtomicBool::new(false);
    let reserv_total = AtomicU64::new(0);
    let n_bygg = scen.byggnader.len();

    let res_per_kolumn: Vec<Result<Vec<(usize, f64, f64, u64, u64)>, String>> = kolumner
        .par_iter()
        .map_init(
            || TradScratch::ny(n_bygg),
            |ts, kol| {
                let n_col_m = kol.m_slut - kol.m_start;
                if n_k == 0 || noder.is_empty() {
                    let mut ut = Vec::with_capacity(n_col_m);
                    for &mi in &kol_mottagare[kol.m_start..kol.m_slut] {
                        ut.push((mi, f64::NEG_INFINITY, 0.0, 0, 0));
                    }
                    return Ok(ut);
                }

                if indata.reflexordning >= 1 {
                    scen.reflex_kandidater_for_mottagare_med_rot(
                        kol.me,
                        kol.mn,
                        kol.m_bygg,
                        indata.maxradie_m,
                        k_rot_opt,
                        Some(kol.min_zm_abs),
                        &mut ts.scen,
                        &mut ts.kandidater,
                    );
                } else {
                    ts.kandidater.clear();
                }

                let multi_floor = n_col_m > 1;
                ts.col.reset(n_grupp, ts.kandidater.len(), multi_floor);
                let mut ut_kol = Vec::with_capacity(n_col_m);

                let felgrans_mal = indata.felgrans_db.max(0.0);
                let faktor = if felgrans_mal > 0.0 {
                    10.0_f64.powf(felgrans_mal / 10.0) - 1.0
                } else {
                    0.0
                };

                for &mi in &kol_mottagare[kol.m_start..kol.m_slut] {
                    let me = kol.me;
                    let mn = kol.mn;
                    let mh = indata.m_h[mi];
                    let zm_abs = kol.z_ground + mh;

                    ts.heap.clear();
                    ts.excess_buf.clear();
                    ts.skarm_arena.clear();
                    ts.push_meta.clear();
                    let mut heap_andlig = 0.0_f64;
                    let mut heap_oandliga = 0_usize;
                    let mut last_summa = 0.0_f64;

                    let (rot_e, rot_inom) = ovre_grans_nod_energi(
                        &noder[0],
                        me,
                        mn,
                        zm_abs,
                        &scen,
                        &ts.kandidater,
                        indata.reflexordning,
                        indata.maxradie_m,
                        marginal_db,
                        marginal_lin,
                        marginal_refl_db,
                        marginal_refl_lin,
                        &vader_cache.alpha_luft,
                        &luft_tab,
                    );
                    if rot_inom {
                        if rot_e.is_infinite() {
                            heap_oandliga += 1;
                        } else {
                            heap_andlig += rot_e;
                        }
                        ts.heap.push((OrderedF64(rot_e), Reverse(HeapTyp::Node(0))));
                    } else {
                        last_summa += rot_e;
                    }

                    let mut beraknad_energi = 0.0_f64;
                    let mut par_count = 0_u64;
                    let mut uppskattade_banor = 0_u64;
                    let mut varv = 0_u64;

                    while let Some((OrderedF64(nod_e), Reverse(item))) = ts.heap.pop() {
                        varv += 1;
                        if heap_oandliga == 0 && (varv % SYNKINTERVALL == 0) {
                            heap_andlig = nod_e
                                + ts.heap
                                    .iter()
                                    .map(|(OrderedF64(e), _)| *e)
                                    .filter(|e| e.is_finite())
                                    .sum::<f64>();
                        }
                        if faktor > 0.0 && heap_oandliga == 0 && beraknad_energi > 0.0 {
                            let troskel = faktor * beraknad_energi;
                            if (heap_andlig + last_summa).max(0.0) <= troskel {
                                let exakt_hog: f64 = nod_e
                                    + ts.heap
                                        .iter()
                                        .map(|(OrderedF64(e), _)| *e)
                                        .sum::<f64>();
                                heap_andlig = exakt_hog;
                                if (exakt_hog + last_summa).max(0.0) <= troskel {
                                    ts.heap.push((OrderedF64(nod_e), Reverse(item)));
                                    for &(_, Reverse(hitem)) in ts.heap.iter() {
                                        uppskattade_banor += match hitem {
                                            HeapTyp::Node(idx) => noder[idx].antal_kallor,
                                            HeapTyp::LeafRefl(idx, _) => noder[idx].antal_kallor,
                                            HeapTyp::GroupDir(gi, _) | HeapTyp::GroupRefl(gi, _, _) => {
                                                (grupper[gi].kall_slut - grupper[gi].kall_start) as u64
                                            }
                                        };
                                    }
                                    break;
                                }
                            }
                        }

                        if nod_e.is_infinite() {
                            heap_oandliga -= 1;
                        } else {
                            heap_andlig = (heap_andlig - nod_e).max(0.0);
                        }

                        match item {
                            HeapTyp::Node(nod_idx) => {
                                let nod = &noder[nod_idx];
                                if nod.ar_lov() {
                                    // 1. Direkta kallgrupper i lovet
                                    for &gi in &perm[nod.grupp_start..nod.grupp_slut] {
                                        let g = &grupper[gi];
                                        let de = me - g.ke;
                                        let dn = mn - g.kn;
                                        let d_dir = fast_hypot(de, dn);
                                        if d_dir > indata.maxradie_m {
                                            continue;
                                        }
                                        if d_dir < MIN_BENLANGD_M {
                                            return Err(
                                                "Kalla och mottagare ar narmare an minsta benlangd (0.001 m)"
                                                    .to_string(),
                                            );
                                        }
                                        let ben = [Ben {
                                            e0: g.ke,
                                            n0: g.kn,
                                            de,
                                            dn,
                                            langd: d_dir,
                                            offset_x: 0.0,
                                        }];
                                        let mut skarm_ready = false;
                                        if multi_floor {
                                            if ts.col.dir_skarm_span[gi].0 == SKARM_UNCOMPUTED {
                                                scen.samla_skarm_intervall_in_buf(&ben, &mut ts.scen)?;
                                                let span = ts.col.push_skarm(&ts.scen.skarm_intervall);
                                                ts.col.dir_skarm_span[gi] = span;
                                                skarm_ready = true;
                                            }
                                        } else {
                                            scen.samla_skarm_intervall_in_buf(&ben, &mut ts.scen)?;
                                            skarm_ready = true;
                                        }

                                        let mut do_eval = faktor == 0.0;
                                        let mut dir_excess_opt = None;
                                        let mut dir_allow_partial = !indata.tillat_baslinje_reserv;
                                        if !do_eval {
                                            let ivs: &[SkarmIntervall] = if multi_floor {
                                                let (st, ln) = ts.col.dir_skarm_span[gi];
                                                &ts.col.skarm_buf[st as usize..(st + ln) as usize]
                                            } else {
                                                &ts.scen.skarm_intervall
                                            };
                                            let (ex_o, sr_ok) = if kan_skarm_bound && !ivs.is_empty() {
                                                let prep_opt = if multi_floor {
                                                    Some(&mut ts.col.dir_excess_prep[gi])
                                                } else {
                                                    None
                                                };
                                                berakna_skarm_excess_band(
                                                    ivs,
                                                    d_dir,
                                                    g.z_ground,
                                                    kol.z_ground,
                                                    g.min_kh,
                                                    g.max_kh,
                                                    mh,
                                                    marginal_db,
                                                    marginal_lin,
                                                    indata.tillat_baslinje_reserv,
                                                    terrang_max_curved,
                                                    &vader_cache,
                                                    prep_opt,
                                                )
                                            } else {
                                                (None, scen.terrang_ar_globalt_plan && ivs.is_empty())
                                            };
                                            dir_excess_opt = ex_o;
                                            if scen.terrang_ar_globalt_plan && sr_ok {
                                                dir_allow_partial = true;
                                            }
                                            let (eff_marg_db, eff_marg_lin) = if scen.terrang_ar_globalt_plan && ivs.is_empty() {
                                                (PLAN_MARGINAL_TAK_DB, plan_oavskarmad_lin)
                                            } else {
                                                (marginal_db, marginal_lin)
                                            };
                                            let ub = band_ub_energi(
                                                &g.band_lw_a_db,
                                                g.total_lw_a_db,
                                                g.e_scale_base,
                                                &g.band_e_rel,
                                                d_dir,
                                                eff_marg_db,
                                                eff_marg_lin,
                                                0.0,
                                                1.0,
                                                &vader_cache.alpha_luft,
                                                &luft_tab,
                                                dir_excess_opt.as_ref(),
                                            );
                                            let top_e = ts
                                                .heap
                                                .peek()
                                                .map_or(0.0, |(OrderedF64(e), _)| *e);
                                            if ub >= top_e || !ub.is_finite() {
                                                do_eval = true;
                                            } else if ub > 0.0 {
                                                heap_andlig += ub;
                                                let ex_id = if let Some(ex) = dir_excess_opt {
                                                    let id = ts.excess_buf.len() as u32;
                                                    ts.excess_buf.push(ex);
                                                    id
                                                } else {
                                                    u32::MAX
                                                };
                                                let (sk_start, sk_len) = if !multi_floor {
                                                    let st = ts.skarm_arena.len() as u32;
                                                    let ln = ts.scen.skarm_intervall.len() as u32;
                                                    ts.skarm_arena.extend_from_slice(&ts.scen.skarm_intervall);
                                                    (st, ln)
                                                } else {
                                                    (u32::MAX, 0)
                                                };
                                                let meta_id = ts.push_meta.len() as u32;
                                                ts.push_meta.push(PushMeta {
                                                    ex_id,
                                                    sk_start,
                                                    sk_len,
                                                    allow_partial: dir_allow_partial,
                                                    refl_geom: (0.0, 0.0, 0.0, 0.0),
                                                });
                                                ts.heap.push((
                                                    OrderedF64(ub),
                                                    Reverse(HeapTyp::GroupDir(gi, meta_id)),
                                                ));
                                            }
                                        }

                                        if do_eval {
                                            if multi_floor {
                                                let p_idx = if ts.col.dir_prof_idx[gi] == PROF_NONE {
                                                    if !skarm_ready {
                                                        let (st, ln) = ts.col.dir_skarm_span[gi];
                                                        ts.scen.skarm_intervall.clear();
                                                        ts.scen.skarm_intervall.extend_from_slice(
                                                            &ts.col.skarm_buf[st as usize..(st + ln) as usize],
                                                        );
                                                    }
                                                    let cidx = ts.col.alloc_prof();
                                                    forbered_prof_med_tc(
                                                        &scen,
                                                        &ben,
                                                        indata.forenkla_tc_101327,
                                                        &okant_hit,
                                                        &mut ts.scen,
                                                        &mut ts.n2k,
                                                        &mut ts.col.profs[cidx],
                                                    )?;
                                                    ts.col.dir_prof_idx[gi] = cidx as u32;
                                                    cidx
                                                } else {
                                                    ts.col.dir_prof_idx[gi] as usize
                                                };
                                                eval_grupp_med_profil(
                                                    indata,
                                                    g,
                                                    &grupp_kallor,
                                                    &kalla_lin,
                                                    mh,
                                                    d_dir,
                                                    marginal_db,
                                                    marginal_lin,
                                                    0.0,
                                                    1.0,
                                                    dir_excess_opt.as_ref(),
                                                    dir_allow_partial,
                                                    faktor,
                                                    heap_andlig,
                                                    &mut ts.col.profs[p_idx],
                                                    &vader_cache,
                                                    &luft_tab,
                                                    &mut ts.n2k,
                                                    &reserv_total,
                                                    &mut beraknad_energi,
                                                    &mut last_summa,
                                                    &mut par_count,
                                                    &mut uppskattade_banor,
                                                )?;
                                            } else {
                                                forbered_prof_med_tc(
                                                    &scen,
                                                    &ben,
                                                    indata.forenkla_tc_101327,
                                                    &okant_hit,
                                                    &mut ts.scen,
                                                    &mut ts.n2k,
                                                    &mut ts.prof,
                                                )?;
                                                eval_grupp_med_profil(
                                                    indata,
                                                    g,
                                                    &grupp_kallor,
                                                    &kalla_lin,
                                                    mh,
                                                    d_dir,
                                                    marginal_db,
                                                    marginal_lin,
                                                    0.0,
                                                    1.0,
                                                    dir_excess_opt.as_ref(),
                                                    dir_allow_partial,
                                                    faktor,
                                                    heap_andlig,
                                                    &mut ts.prof,
                                                    &vader_cache,
                                                    &luft_tab,
                                                    &mut ts.n2k,
                                                    &reserv_total,
                                                    &mut beraknad_energi,
                                                    &mut last_summa,
                                                    &mut par_count,
                                                    &mut uppskattade_banor,
                                                )?;
                                            }
                                        }
                                    }

                                    // 2. Reflexkandidater mot lovet
                                    if indata.reflexordning >= 1 && !ts.kandidater.is_empty() {
                                        let min_z_ref = nod.min_z_abs.min(zm_abs);
                                        ts.leaf_refl.clear();
                                        for (ri, r) in ts.kandidater.iter().enumerate() {
                                            if !(r.tak_rh2000_m > min_z_ref) {
                                                continue;
                                            }
                                            let d_refl = punkt_aabb_avstand_m(
                                                r.spegel_e, r.spegel_n, nod.min_e, nod.max_e,
                                                nod.min_n, nod.max_n,
                                            );
                                            if d_refl > indata.maxradie_m {
                                                continue;
                                            }
                                            let max_avst_k = ((if r.normal_e >= 0.0 {
                                                nod.max_e
                                            } else {
                                                nod.min_e
                                            }) - r.v_e0)
                                                * r.normal_e
                                                + ((if r.normal_n >= 0.0 {
                                                    nod.max_n
                                                } else {
                                                    nod.min_n
                                                }) - r.v_n0)
                                                    * r.normal_n;
                                            if max_avst_k <= 1e-6 {
                                                continue;
                                            }
                                            if !stralkil_traffar_aabb(
                                                r.spegel_e, r.spegel_n, r.v_e0, r.v_n0, r.v_e1,
                                                r.v_n1, nod.min_e, nod.max_e, nod.min_n, nod.max_n,
                                            ) {
                                                continue;
                                            }
                                            if faktor == 0.0 {
                                                ts.leaf_refl.push(ri);
                                            } else {
                                                let loss_lin = db_till_lin(-r.reflektionsforlust_db);
                                                let er = band_ub_energi(
                                                    &nod.band_lw_a_db,
                                                    nod.total_lw_a_db,
                                                    nod.e_scale_base,
                                                    &nod.band_e_rel,
                                                    d_refl,
                                                    marginal_refl_db,
                                                    marginal_refl_lin,
                                                    r.reflektionsforlust_db,
                                                    loss_lin,
                                                    &vader_cache.alpha_luft,
                                                    &luft_tab,
                                                    None,
                                                );
                                                if er > 0.0 {
                                                    if er.is_infinite() {
                                                        heap_oandliga += 1;
                                                    } else {
                                                        heap_andlig += er;
                                                    }
                                                    ts.heap.push((
                                                        OrderedF64(er),
                                                        Reverse(HeapTyp::LeafRefl(nod_idx, ri)),
                                                    ));
                                                }
                                            }
                                        }
                                        if faktor == 0.0 {
                                            for idx_pos in 0..ts.leaf_refl.len() {
                                                let ri = ts.leaf_refl[idx_pos];
                                                let rk = &ts.kandidater[ri];
                                                for &gi in &perm[nod.grupp_start..nod.grupp_slut]
                                                {
                                                    let g = &grupper[gi];
                                                    let hit = if ts.col.refl_use {
                                                        let cell = gi * ts.col.n_kand + ri;
                                                        let st = ts.col.refl_hit_state[cell];
                                                        if st == 0 {
                                                            if let Some(h) = scen
                                                                .kalla_traffar_reflex_2d(
                                                                    g.ke,
                                                                    g.kn,
                                                                    me,
                                                                    mn,
                                                                    rk,
                                                                    indata.maxradie_m,
                                                                )
                                                            {
                                                                ts.col.refl_hit_state[cell] = 2;
                                                                ts.col.refl_hit_geom[cell] = h;
                                                                Some(h)
                                                            } else {
                                                                ts.col.refl_hit_state[cell] = 1;
                                                                None
                                                            }
                                                        } else if st == 2 {
                                                            Some(ts.col.refl_hit_geom[cell])
                                                        } else {
                                                            None
                                                        }
                                                    } else {
                                                        scen.kalla_traffar_reflex_2d(
                                                            g.ke,
                                                            g.kn,
                                                            me,
                                                            mn,
                                                            rk,
                                                            indata.maxradie_m,
                                                        )
                                                    };
                                                    let Some((pe, pn, d1, d2)) = hit else {
                                                        continue;
                                                    };
                                                    let min_z_par = g.min_z_abs.min(zm_abs);
                                                    if !(rk.tak_rh2000_m > min_z_par) {
                                                        continue;
                                                    }
                                                    let mut any_c4 = false;
                                                    let frac = d1 / (d1 + d2);
                                                    for &ki in
                                                        &grupp_kallor[g.kall_start..g.kall_slut]
                                                    {
                                                        let zk_abs = k_z_abs[ki];
                                                        let z_refl_abs =
                                                            zk_abs + (zm_abs - zk_abs) * frac;
                                                        if rk.tak_rh2000_m > z_refl_abs {
                                                            any_c4 = true;
                                                            break;
                                                        }
                                                    }
                                                    if !any_c4 {
                                                        continue;
                                                    }
                                                    if d1 < MIN_BENLANGD_M || d2 < MIN_BENLANGD_M {
                                                        return Err(
                                                            "Reflexben ar kortare an minsta langd"
                                                                .to_string(),
                                                        );
                                                    }
                                                    let benen = [
                                                        Ben {
                                                            e0: g.ke,
                                                            n0: g.kn,
                                                            de: pe - g.ke,
                                                            dn: pn - g.kn,
                                                            langd: d1,
                                                            offset_x: 0.0,
                                                        },
                                                        Ben {
                                                            e0: pe,
                                                            n0: pn,
                                                            de: me - pe,
                                                            dn: mn - pn,
                                                            langd: d2,
                                                            offset_x: d1,
                                                        },
                                                    ];
                                                    if ts.col.refl_use {
                                                        let cell = gi * ts.col.n_kand + ri;
                                                        let p_idx = if ts.col.refl_prof_idx[cell]
                                                            == PROF_NONE
                                                        {
                                                            scen.samla_skarm_intervall_in_buf(
                                                                &benen,
                                                                &mut ts.scen,
                                                            )?;
                                                            let cidx = ts.col.alloc_prof();
                                                            forbered_prof_med_tc(
                                                                &scen,
                                                                &benen,
                                                                indata.forenkla_tc_101327,
                                                                &okant_hit,
                                                                &mut ts.scen,
                                                                &mut ts.n2k,
                                                                &mut ts.col.profs[cidx],
                                                            )?;
                                                            ts.col.refl_prof_idx[cell] =
                                                                cidx as u32;
                                                            cidx
                                                        } else {
                                                            ts.col.refl_prof_idx[cell] as usize
                                                        };
                                                        eval_grupp_reflex_med_profil(
                                                            indata,
                                                            g,
                                                            &grupp_kallor,
                                                            &kalla_lin,
                                                            &k_z_abs,
                                                            mh,
                                                            zm_abs,
                                                            d1,
                                                            d2,
                                                            marginal_refl_db,
                                                            marginal_refl_lin,
                                                            None,
                                                            false,
                                                            faktor,
                                                            heap_andlig,
                                                            rk,
                                                            &mut ts.col.profs[p_idx],
                                                            &vader_cache,
                                                            &luft_tab,
                                                            &mut ts.n2k,
                                                            &reserv_total,
                                                            &mut beraknad_energi,
                                                            &mut last_summa,
                                                            &mut par_count,
                                                            &mut uppskattade_banor,
                                                        )?;
                                                    } else {
                                                        scen.samla_skarm_intervall_in_buf(
                                                            &benen,
                                                            &mut ts.scen,
                                                        )?;
                                                        forbered_prof_med_tc(
                                                            &scen,
                                                            &benen,
                                                            indata.forenkla_tc_101327,
                                                            &okant_hit,
                                                            &mut ts.scen,
                                                            &mut ts.n2k,
                                                            &mut ts.prof,
                                                        )?;
                                                        eval_grupp_reflex_med_profil(
                                                            indata,
                                                            g,
                                                            &grupp_kallor,
                                                            &kalla_lin,
                                                            &k_z_abs,
                                                            mh,
                                                            zm_abs,
                                                            d1,
                                                            d2,
                                                            marginal_refl_db,
                                                            marginal_refl_lin,
                                                            None,
                                                            false,
                                                            faktor,
                                                            heap_andlig,
                                                            rk,
                                                            &mut ts.prof,
                                                            &vader_cache,
                                                            &luft_tab,
                                                            &mut ts.n2k,
                                                            &reserv_total,
                                                            &mut beraknad_energi,
                                                            &mut last_summa,
                                                            &mut par_count,
                                                            &mut uppskattade_banor,
                                                        )?;
                                                    }
                                                }
                                            }
                                        }
                                    }
                                } else {
                                    for &barn_opt in &[nod.vanster, nod.hoger] {
                                        if let Some(b_idx) = barn_opt {
                                            let (be, inom) = ovre_grans_nod_energi(
                                                &noder[b_idx],
                                                me,
                                                mn,
                                                zm_abs,
                                                &scen,
                                                &ts.kandidater,
                                                indata.reflexordning,
                                                indata.maxradie_m,
                                                marginal_db,
                                                marginal_lin,
                                                marginal_refl_db,
                                                marginal_refl_lin,
                                                &vader_cache.alpha_luft,
                                                &luft_tab,
                                            );
                                            if inom {
                                                if be.is_infinite() {
                                                    heap_oandliga += 1;
                                                } else {
                                                    heap_andlig += be;
                                                }
                                                ts.heap.push((
                                                    OrderedF64(be),
                                                    Reverse(HeapTyp::Node(b_idx)),
                                                ));
                                            } else {
                                                last_summa += be;
                                            }
                                        }
                                    }
                                }
                            }

                            HeapTyp::GroupDir(gi, meta_id) => {
                                let g = &grupper[gi];
                                let de = me - g.ke;
                                let dn = mn - g.kn;
                                let d_dir = fast_hypot(de, dn);
                                let ben = [Ben {
                                    e0: g.ke,
                                    n0: g.kn,
                                    de,
                                    dn,
                                    langd: d_dir,
                                    offset_x: 0.0,
                                }];
                                let meta = ts.push_meta[meta_id as usize];
                                let excess_opt = if meta.ex_id != u32::MAX {
                                    Some(ts.excess_buf[meta.ex_id as usize])
                                } else {
                                    None
                                };
                                let dir_allow_partial = meta.allow_partial;
                                if multi_floor {
                                    let p_idx = if ts.col.dir_prof_idx[gi] == PROF_NONE {
                                        let span = ts.col.dir_skarm_span[gi];
                                        if span.0 == SKARM_UNCOMPUTED {
                                            scen.samla_skarm_intervall_in_buf(&ben, &mut ts.scen)?;
                                            let sp = ts.col.push_skarm(&ts.scen.skarm_intervall);
                                            ts.col.dir_skarm_span[gi] = sp;
                                        } else {
                                            ts.scen.skarm_intervall.clear();
                                            ts.scen.skarm_intervall.extend_from_slice(
                                                &ts.col.skarm_buf[span.0 as usize..(span.0 + span.1) as usize],
                                            );
                                        }
                                        let cidx = ts.col.alloc_prof();
                                        forbered_prof_med_tc(
                                            &scen,
                                            &ben,
                                            indata.forenkla_tc_101327,
                                            &okant_hit,
                                            &mut ts.scen,
                                            &mut ts.n2k,
                                            &mut ts.col.profs[cidx],
                                        )?;
                                        ts.col.dir_prof_idx[gi] = cidx as u32;
                                        cidx
                                    } else {
                                        ts.col.dir_prof_idx[gi] as usize
                                    };
                                    eval_grupp_med_profil(
                                        indata,
                                        g,
                                        &grupp_kallor,
                                        &kalla_lin,
                                        mh,
                                        d_dir,
                                        marginal_db,
                                        marginal_lin,
                                        0.0,
                                        1.0,
                                        excess_opt.as_ref(),
                                        dir_allow_partial,
                                        faktor,
                                        heap_andlig,
                                        &mut ts.col.profs[p_idx],
                                        &vader_cache,
                                        &luft_tab,
                                        &mut ts.n2k,
                                        &reserv_total,
                                        &mut beraknad_energi,
                                        &mut last_summa,
                                        &mut par_count,
                                        &mut uppskattade_banor,
                                    )?;
                                } else {
                                    if meta.sk_start != u32::MAX {
                                        ts.scen.skarm_intervall.clear();
                                        ts.scen.skarm_intervall.extend_from_slice(
                                            &ts.skarm_arena[meta.sk_start as usize..(meta.sk_start + meta.sk_len) as usize],
                                        );
                                    } else {
                                        scen.samla_skarm_intervall_in_buf(&ben, &mut ts.scen)?;
                                    }
                                    forbered_prof_med_tc(
                                        &scen,
                                        &ben,
                                        indata.forenkla_tc_101327,
                                        &okant_hit,
                                        &mut ts.scen,
                                        &mut ts.n2k,
                                        &mut ts.prof,
                                    )?;
                                    eval_grupp_med_profil(
                                        indata,
                                        g,
                                        &grupp_kallor,
                                        &kalla_lin,
                                        mh,
                                        d_dir,
                                        marginal_db,
                                        marginal_lin,
                                        0.0,
                                        1.0,
                                        excess_opt.as_ref(),
                                        dir_allow_partial,
                                        faktor,
                                        heap_andlig,
                                        &mut ts.prof,
                                        &vader_cache,
                                        &luft_tab,
                                        &mut ts.n2k,
                                        &reserv_total,
                                        &mut beraknad_energi,
                                        &mut last_summa,
                                        &mut par_count,
                                        &mut uppskattade_banor,
                                    )?;
                                }
                            }

                            HeapTyp::LeafRefl(nod_idx, ri) => {
                                let nod = &noder[nod_idx];
                                let rk = &ts.kandidater[ri];
                                for &gi in &perm[nod.grupp_start..nod.grupp_slut] {
                                    let g = &grupper[gi];
                                    let hit = if ts.col.refl_use {
                                        let cell = gi * ts.col.n_kand + ri;
                                        let st = ts.col.refl_hit_state[cell];
                                        if st == 0 {
                                            if let Some(h) = scen.kalla_traffar_reflex_2d(
                                                g.ke,
                                                g.kn,
                                                me,
                                                mn,
                                                rk,
                                                indata.maxradie_m,
                                            ) {
                                                ts.col.refl_hit_state[cell] = 2;
                                                ts.col.refl_hit_geom[cell] = h;
                                                Some(h)
                                            } else {
                                                ts.col.refl_hit_state[cell] = 1;
                                                None
                                            }
                                        } else if st == 2 {
                                            Some(ts.col.refl_hit_geom[cell])
                                        } else {
                                            None
                                        }
                                    } else {
                                        scen.kalla_traffar_reflex_2d(
                                            g.ke,
                                            g.kn,
                                            me,
                                            mn,
                                            rk,
                                            indata.maxradie_m,
                                        )
                                    };
                                    let Some((pe, pn, d1, d2)) = hit else {
                                        continue;
                                    };
                                    let min_z_par = g.min_z_abs.min(zm_abs);
                                    if !(rk.tak_rh2000_m > min_z_par) {
                                        continue;
                                    }
                                    let mut any_c4 = false;
                                    let frac = d1 / (d1 + d2);
                                    for &ki in &grupp_kallor[g.kall_start..g.kall_slut] {
                                        let zk_abs = k_z_abs[ki];
                                        let z_refl_abs = zk_abs + (zm_abs - zk_abs) * frac;
                                        if rk.tak_rh2000_m > z_refl_abs {
                                            any_c4 = true;
                                            break;
                                        }
                                    }
                                    if !any_c4 {
                                        continue;
                                    }
                                    if d1 < MIN_BENLANGD_M || d2 < MIN_BENLANGD_M {
                                        return Err(
                                            "Reflexben ar kortare an minsta langd".to_string()
                                        );
                                    }
                                    let d_refl = d1 + d2;
                                    let benen = [
                                        Ben {
                                            e0: g.ke,
                                            n0: g.kn,
                                            de: pe - g.ke,
                                            dn: pn - g.kn,
                                            langd: d1,
                                            offset_x: 0.0,
                                        },
                                        Ben {
                                            e0: pe,
                                            n0: pn,
                                            de: me - pe,
                                            dn: mn - pn,
                                            langd: d2,
                                            offset_x: d1,
                                        },
                                    ];
                                    let mut skarm_ready = false;
                                    if ts.col.refl_use {
                                        let cell = gi * ts.col.n_kand + ri;
                                        if ts.col.refl_skarm_span[cell].0 == SKARM_UNCOMPUTED {
                                            scen.samla_skarm_intervall_in_buf(
                                                &benen,
                                                &mut ts.scen,
                                            )?;
                                            let span = ts.col.push_skarm(&ts.scen.skarm_intervall);
                                            ts.col.refl_skarm_span[cell] = span;
                                            skarm_ready = true;
                                        }
                                    } else {
                                        scen.samla_skarm_intervall_in_buf(&benen, &mut ts.scen)?;
                                        skarm_ready = true;
                                    }

                                    let ivs: &[SkarmIntervall] = if ts.col.refl_use {
                                        let cell = gi * ts.col.n_kand + ri;
                                        let (st, ln) = ts.col.refl_skarm_span[cell];
                                        &ts.col.skarm_buf[st as usize..(st + ln) as usize]
                                    } else {
                                        &ts.scen.skarm_intervall
                                    };
                                    let (excess_opt, refl_sr_ok) = if kan_skarm_bound_refl && !ivs.is_empty() {
                                        berakna_skarm_excess_band(
                                            ivs,
                                            d_refl,
                                            g.z_ground,
                                            kol.z_ground,
                                            g.min_kh,
                                            g.max_kh,
                                            mh,
                                            marginal_refl_db,
                                            marginal_refl_lin,
                                            indata.tillat_baslinje_reserv,
                                            terrang_max_curved,
                                            &vader_cache,
                                            None,
                                        )
                                    } else {
                                        (None, scen.terrang_ar_konstant.is_some() && ivs.is_empty())
                                    };
                                    let refl_allow_partial = !indata.tillat_baslinje_reserv
                                        || (scen.terrang_ar_konstant.is_some() && refl_sr_ok);
                                    let loss_lin = db_till_lin(-rk.reflektionsforlust_db);
                                    let ub = band_ub_energi(
                                        &g.band_lw_a_db,
                                        g.total_lw_a_db,
                                        g.e_scale_base,
                                        &g.band_e_rel,
                                        d_refl,
                                        marginal_refl_db,
                                        marginal_refl_lin,
                                        rk.reflektionsforlust_db,
                                        loss_lin,
                                        &vader_cache.alpha_luft,
                                        &luft_tab,
                                        excess_opt.as_ref(),
                                    );

                                    let top_e =
                                        ts.heap.peek().map_or(0.0, |(OrderedF64(e), _)| *e);
                                    if ub >= top_e || !ub.is_finite() {
                                        if ts.col.refl_use {
                                            let cell = gi * ts.col.n_kand + ri;
                                            let p_idx =
                                                if ts.col.refl_prof_idx[cell] == PROF_NONE {
                                                    if !skarm_ready {
                                                        let (st, ln) = ts.col.refl_skarm_span[cell];
                                                        ts.scen.skarm_intervall.clear();
                                                        ts.scen.skarm_intervall.extend_from_slice(
                                                            &ts.col.skarm_buf[st as usize..(st + ln) as usize],
                                                        );
                                                    }
                                                    let cidx = ts.col.alloc_prof();
                                                    forbered_prof_med_tc(
                                                        &scen,
                                                        &benen,
                                                        indata.forenkla_tc_101327,
                                                        &okant_hit,
                                                        &mut ts.scen,
                                                        &mut ts.n2k,
                                                        &mut ts.col.profs[cidx],
                                                    )?;
                                                    ts.col.refl_prof_idx[cell] = cidx as u32;
                                                    cidx
                                                } else {
                                                    ts.col.refl_prof_idx[cell] as usize
                                                };
                                            eval_grupp_reflex_med_profil(
                                                indata,
                                                g,
                                                &grupp_kallor,
                                                &kalla_lin,
                                                &k_z_abs,
                                                mh,
                                                zm_abs,
                                                d1,
                                                d2,
                                                marginal_refl_db,
                                                marginal_refl_lin,
                                                excess_opt.as_ref(),
                                                refl_allow_partial,
                                                faktor,
                                                heap_andlig,
                                                rk,
                                                &mut ts.col.profs[p_idx],
                                                &vader_cache,
                                                &luft_tab,
                                                &mut ts.n2k,
                                                &reserv_total,
                                                &mut beraknad_energi,
                                                &mut last_summa,
                                                &mut par_count,
                                                &mut uppskattade_banor,
                                            )?;
                                        } else {
                                            if !skarm_ready {
                                                scen.samla_skarm_intervall_in_buf(
                                                    &benen,
                                                    &mut ts.scen,
                                                )?;
                                            }
                                            forbered_prof_med_tc(
                                                &scen,
                                                &benen,
                                                indata.forenkla_tc_101327,
                                                &okant_hit,
                                                &mut ts.scen,
                                                &mut ts.n2k,
                                                &mut ts.prof,
                                            )?;
                                            eval_grupp_reflex_med_profil(
                                                indata,
                                                g,
                                                &grupp_kallor,
                                                &kalla_lin,
                                                &k_z_abs,
                                                mh,
                                                zm_abs,
                                                d1,
                                                d2,
                                                marginal_refl_db,
                                                marginal_refl_lin,
                                                excess_opt.as_ref(),
                                                refl_allow_partial,
                                                faktor,
                                                heap_andlig,
                                                rk,
                                                &mut ts.prof,
                                                &vader_cache,
                                                &luft_tab,
                                                &mut ts.n2k,
                                                &reserv_total,
                                                &mut beraknad_energi,
                                                &mut last_summa,
                                                &mut par_count,
                                                &mut uppskattade_banor,
                                            )?;
                                        }
                                    } else if ub > 0.0 {
                                        heap_andlig += ub;
                                        let ex_id = if let Some(ex) = excess_opt {
                                            let id = ts.excess_buf.len() as u32;
                                            ts.excess_buf.push(ex);
                                            id
                                        } else {
                                            u32::MAX
                                        };
                                        let (sk_start, sk_len) = if !ts.col.refl_use {
                                            let st = ts.skarm_arena.len() as u32;
                                            let ln = ts.scen.skarm_intervall.len() as u32;
                                            ts.skarm_arena.extend_from_slice(&ts.scen.skarm_intervall);
                                            (st, ln)
                                        } else {
                                            (u32::MAX, 0)
                                        };
                                        let meta_id = ts.push_meta.len() as u32;
                                        ts.push_meta.push(PushMeta {
                                            ex_id,
                                            sk_start,
                                            sk_len,
                                            allow_partial: refl_allow_partial,
                                            refl_geom: (pe, pn, d1, d2),
                                        });
                                        ts.heap.push((
                                            OrderedF64(ub),
                                            Reverse(HeapTyp::GroupRefl(gi, ri, meta_id)),
                                        ));
                                    }
                                }
                            }

                            HeapTyp::GroupRefl(gi, ri, meta_id) => {
                                let g = &grupper[gi];
                                let rk = &ts.kandidater[ri];
                                let meta = ts.push_meta[meta_id as usize];
                                let (pe, pn, d1, d2) = meta.refl_geom;
                                let benen = [
                                    Ben {
                                        e0: g.ke,
                                        n0: g.kn,
                                        de: pe - g.ke,
                                        dn: pn - g.kn,
                                        langd: d1,
                                        offset_x: 0.0,
                                    },
                                    Ben {
                                        e0: pe,
                                        n0: pn,
                                        de: me - pe,
                                        dn: mn - pn,
                                        langd: d2,
                                        offset_x: d1,
                                    },
                                ];
                                let excess_opt = if meta.ex_id != u32::MAX {
                                    Some(ts.excess_buf[meta.ex_id as usize])
                                } else {
                                    None
                                };
                                let refl_allow_partial = meta.allow_partial;
                                if ts.col.refl_use {
                                    let cell = gi * ts.col.n_kand + ri;
                                    let p_idx = if ts.col.refl_prof_idx[cell] == PROF_NONE {
                                        let span = ts.col.refl_skarm_span[cell];
                                        if span.0 == SKARM_UNCOMPUTED {
                                            scen.samla_skarm_intervall_in_buf(&benen, &mut ts.scen)?;
                                            let sp = ts.col.push_skarm(&ts.scen.skarm_intervall);
                                            ts.col.refl_skarm_span[cell] = sp;
                                        } else {
                                            ts.scen.skarm_intervall.clear();
                                            ts.scen.skarm_intervall.extend_from_slice(
                                                &ts.col.skarm_buf[span.0 as usize..(span.0 + span.1) as usize],
                                            );
                                        }
                                        let cidx = ts.col.alloc_prof();
                                        forbered_prof_med_tc(
                                            &scen,
                                            &benen,
                                            indata.forenkla_tc_101327,
                                            &okant_hit,
                                            &mut ts.scen,
                                            &mut ts.n2k,
                                            &mut ts.col.profs[cidx],
                                        )?;
                                        ts.col.refl_prof_idx[cell] = cidx as u32;
                                        cidx
                                    } else {
                                        ts.col.refl_prof_idx[cell] as usize
                                    };
                                    eval_grupp_reflex_med_profil(
                                        indata,
                                        g,
                                        &grupp_kallor,
                                        &kalla_lin,
                                        &k_z_abs,
                                        mh,
                                        zm_abs,
                                        d1,
                                        d2,
                                        marginal_refl_db,
                                        marginal_refl_lin,
                                        excess_opt.as_ref(),
                                        refl_allow_partial,
                                        faktor,
                                        heap_andlig,
                                        rk,
                                        &mut ts.col.profs[p_idx],
                                        &vader_cache,
                                        &luft_tab,
                                        &mut ts.n2k,
                                        &reserv_total,
                                        &mut beraknad_energi,
                                        &mut last_summa,
                                        &mut par_count,
                                        &mut uppskattade_banor,
                                    )?;
                                } else {
                                    if meta.sk_start != u32::MAX {
                                        ts.scen.skarm_intervall.clear();
                                        ts.scen.skarm_intervall.extend_from_slice(
                                            &ts.skarm_arena[meta.sk_start as usize..(meta.sk_start + meta.sk_len) as usize],
                                        );
                                    } else {
                                        scen.samla_skarm_intervall_in_buf(&benen, &mut ts.scen)?;
                                    }
                                    forbered_prof_med_tc(
                                        &scen,
                                        &benen,
                                        indata.forenkla_tc_101327,
                                        &okant_hit,
                                        &mut ts.scen,
                                        &mut ts.n2k,
                                        &mut ts.prof,
                                    )?;
                                    eval_grupp_reflex_med_profil(
                                        indata,
                                        g,
                                        &grupp_kallor,
                                        &kalla_lin,
                                        &k_z_abs,
                                        mh,
                                        zm_abs,
                                        d1,
                                        d2,
                                        marginal_refl_db,
                                        marginal_refl_lin,
                                        excess_opt.as_ref(),
                                        refl_allow_partial,
                                        faktor,
                                        heap_andlig,
                                        rk,
                                        &mut ts.prof,
                                        &vader_cache,
                                        &luft_tab,
                                        &mut ts.n2k,
                                        &reserv_total,
                                        &mut beraknad_energi,
                                        &mut last_summa,
                                        &mut par_count,
                                        &mut uppskattade_banor,
                                    )?;
                                }
                            }
                        }
                    }

                    let niva = if beraknad_energi > 0.0 {
                        10.0 * beraknad_energi.log10()
                    } else {
                        f64::NEG_INFINITY
                    };
                    let slutlig_felgrans = if felgrans_mal == 0.0 {
                        0.0
                    } else if beraknad_energi > 0.0 {
                        if heap_oandliga > 0 {
                            f64::INFINITY
                        } else {
                            let rest = (heap_andlig + last_summa).max(0.0);
                            10.0 * ((beraknad_energi + rest) / beraknad_energi).log10()
                        }
                    } else {
                        0.0
                    };
                    ut_kol.push((mi, niva, slutlig_felgrans, par_count, uppskattade_banor));
                }

                Ok(ut_kol)
            },
        )
        .collect();

    let mut niva_a_db = vec![0.0; n_m];
    let mut felgrans_db = vec![0.0; n_m];
    let mut antal_beraknade_par = 0_u64;
    let mut antal_banor_uppskattad = 0_u64;

    for r in res_per_kolumn {
        for (mi, niva, fel, par, uppsk) in r? {
            niva_a_db[mi] = niva;
            felgrans_db[mi] = fel;
            antal_beraknade_par += par;
            antal_banor_uppskattad += uppsk;
        }
    }

    Ok(Mode2Utdata {
        niva_a_db,
        felgrans_db,
        antal_banor_uppskattad,
        antal_beraknade_par,
        antal_reservbanor: reserv_total.load(Ordering::Relaxed),
        okant_markslag_traff: okant_hit.load(Ordering::Relaxed),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::binar_io::{Mode2Indata, Vader};
    use crate::nord2000_prim::luftabsorption_fran_alpha_db;

    fn test_scen() -> (ScenIndex, VaderCache) {
        let mut sigma_lut = [f64::NAN; 256];
        let mut rahet_lut = [f64::NAN; 256];
        sigma_lut[1] = 200.0;
        rahet_lut[1] = 0.05;
        let vader = Vader {
            temperatur_c: 15.0,
            relativ_fuktighet_procent: 70.0,
            lufttryck_kpa: 101.325,
            vind_m_s: 0.0,
            zu_m: 10.0,
            z0_m: 0.05,
            dt_dz_k_m: 0.0,
            std_vind_m_s: 0.0,
            std_dt_dz_k_m: 0.0,
            cv2: 0.0,
            ct2: 0.0,
            vikt: 1.0,
        };
        let vader_cache = VaderCache::ny(&vader).expect("vc");
        let indata = Mode2Indata {
            egen_fasad_reflex: false,
            has_okand_klass: true,
            forenkla_tc_101327: true,
            tillat_baslinje_reserv: true,
            vader,
            a_vagning_db: [0.0; ANTAL_BAND],
            maxradie_m: 500.0,
            steg_m: 5.0,
            skarm_dx_m: 0.01,
            fasadmarginal_m: 0.05,
            felgrans_db: 0.5,
            ovre_grans_marginal_db: 15.0,
            reflexordning: 0,
            kontrollmottagare_antal: 0,
            lovstorlek: 4,
            e_min_m: 0.0,
            n_max_m: 100.0,
            cell_m: 10.0,
            n_rad: 10,
            n_kol: 10,
            byggnad_sigma: 20000.0,
            byggnad_rahet: 0.0,
            okand_sigma: 200.0,
            okand_rahet: 0.05,
            sigma_lut,
            rahet_lut,
            terrang_rh2000_m: vec![10.0; 100],
            markslag: vec![1; 100],
            byggnader: vec![],
            k_e: vec![],
            k_n: vec![],
            k_h: vec![],
            lw_db: vec![],
            m_e: vec![],
            m_n: vec![],
            m_h: vec![],
            m_byggnad_idx: vec![],
        };
        (ScenIndex::ny(&indata).expect("scen ok"), vader_cache)
    }

    #[test]
    fn test_ovre_grans_energi_underflow_ger_oandlig_bound() {
        let (scen, vc) = test_scen();
        let band_lw = [76.0; ANTAL_BAND];
        let (e_scale_base, band_e_rel) = berakna_lin_spektrum(&band_lw);
        let luft_tab = LuftLinTabell::ny(&vc.alpha_luft, 500.0);
        let nod = TradNod {
            min_e: 50.0,
            max_e: 50.0,
            min_n: 50.0,
            max_n: 50.0,
            min_z_abs: 10.5,
            band_lw_a_db: band_lw,
            total_lw_a_db: 90.0,
            band_e_rel,
            e_scale_base,
            vanster: None,
            hoger: None,
            grupp_start: 0,
            grupp_slut: 1,
            antal_kallor: 1,
        };
        let marg_lin = db_till_lin(7.5);
        for d in [0.0, 1e-200, 1e-160, 1e-155, 1e-151, 5e-4] {
            let (e, inom) = ovre_grans_nod_energi(
                &nod,
                50.0 + d,
                50.0,
                12.0,
                &scen,
                &[],
                0,
                500.0,
                7.5,
                marg_lin,
                7.5,
                marg_lin,
                &vc.alpha_luft,
                &luft_tab,
            );
            assert!(inom, "d={d} borde vara inom maxradie");
            assert!(
                e.is_infinite() && e.is_sign_positive(),
                "d={d} gav ovantad ovre grans {e}"
            );
        }
    }

    #[test]
    fn test_luftabsorption_ub_snabb_dominerar_exakt() {
        let climates = [(15.0, 70.0), (15.0, 20.0), (25.0, 20.0), (30.0, 15.0)];
        for &(temp_c, rh_pct) in &climates {
            let vader = Vader {
                temperatur_c: temp_c,
                relativ_fuktighet_procent: rh_pct,
                lufttryck_kpa: 101.325,
                vind_m_s: 0.0,
                zu_m: 10.0,
                z0_m: 0.05,
                dt_dz_k_m: 0.0,
                std_vind_m_s: 0.0,
                std_dt_dz_k_m: 0.0,
                cv2: 0.0,
                ct2: 0.0,
                vikt: 1.0,
            };
            let vc = VaderCache::ny(&vader).expect("vc");
            let tab = LuftLinTabell::ny(&vc.alpha_luft, 5000.0);
            let mut prev_lin = [f64::INFINITY; ANTAL_BAND];
            for d_i in 0..=5000 {
                let d = d_i as f64;
                let exakt = if d > 0.0 {
                    luftabsorption_fran_alpha_db(&vc.alpha_luft, d).expect("exakt")
                } else {
                    [0.0; ANTAL_BAND]
                };
                let ub = luftabsorption_ub_snabb(&vc.alpha_luft, d);
                let tab_lin = tab.rad(d).expect("rad inom 5000 m");
                for b in 0..ANTAL_BAND {
                    assert!(
                        ub[b] >= exakt[b],
                        "luft_ub underskred exakt vid ({temp_c}C, {rh_pct}%), d={d}, b={b}: ub={} < exakt={}",
                        ub[b],
                        exakt[b]
                    );
                    let exakt_lin = db_till_lin(exakt[b]);
                    assert!(
                        tab_lin[b] >= exakt_lin,
                        "LuftLinTabell underskred exakt vid ({temp_c}C, {rh_pct}%), d={d}, b={b}: {} < {}",
                        tab_lin[b],
                        exakt_lin
                    );
                    assert!(
                        prev_lin[b] >= tab_lin[b],
                        "LuftLinTabell ej monoton vid ({temp_c}C, {rh_pct}%), d={d}, b={b}: prev={} < cur={}",
                        prev_lin[b],
                        tab_lin[b]
                    );
                    prev_lin[b] = tab_lin[b];
                }
            }
            // Kontrollera aven icke-heltalsavstand (inkl. t2-motexempel 1623.24 m och extremavstand)
            for &d in &[1504.41, 1623.24, 1734.08, 1995.0, 4829.17] {
                let exakt = luftabsorption_fran_alpha_db(&vc.alpha_luft, d).expect("exakt");
                let ub = luftabsorption_ub_snabb(&vc.alpha_luft, d);
                let tab_lin = tab.rad(d).expect("rad inom 5000 m");
                for b in 0..ANTAL_BAND {
                    assert!(
                        ub[b] >= exakt[b],
                        "luft_ub underskred exakt vid ({temp_c}C, {rh_pct}%), d={d}, b={b}: ub={} < exakt={}",
                        ub[b],
                        exakt[b]
                    );
                    let exakt_lin = db_till_lin(exakt[b]);
                    assert!(
                        tab_lin[b] >= exakt_lin,
                        "LuftLinTabell underskred exakt vid ({temp_c}C, {rh_pct}%), d={d}, b={b}: {} < {}",
                        tab_lin[b],
                        exakt_lin
                    );
                }
            }
        }
    }

    #[test]
    fn test_mode2_kallgrupp_flervaning_och_skarm_felgrans_plan_och_sluttande() {
        use crate::binar_io::ByggnadData;
        let mut sigma_lut = [f64::NAN; 256];
        let mut rahet_lut = [f64::NAN; 256];
        sigma_lut[1] = 200.0;
        rahet_lut[1] = 0.05;
        let vader = Vader {
            temperatur_c: 15.0,
            relativ_fuktighet_procent: 70.0,
            lufttryck_kpa: 101.325,
            vind_m_s: 0.0,
            zu_m: 10.0,
            z0_m: 0.05,
            dt_dz_k_m: 0.0,
            std_vind_m_s: 0.0,
            std_dt_dz_k_m: 0.0,
            cv2: 0.0,
            ct2: 0.0,
            vikt: 1.0,
        };
        let b1 = ByggnadData {
            tak_rh2000_m: 25.0,
            reflektionsforlust_db: 1.0,
            poly_e: vec![70.0, 82.0, 82.0, 70.0],
            poly_n: vec![40.0, 40.0, 160.0, 160.0],
        };
        let b2 = ByggnadData {
            tak_rh2000_m: 25.0,
            reflektionsforlust_db: 1.0,
            poly_e: vec![115.0, 128.0, 128.0, 115.0],
            poly_n: vec![40.0, 40.0, 160.0, 160.0],
        };
        // KallGrupp: 2 kolokaliserade kallor per punkt (0.05 m + 0.75 m)
        let mut k_e = Vec::new();
        let mut k_n = Vec::new();
        let mut k_h = Vec::new();
        let mut lw_db = Vec::new();
        for n in [60.0, 80.0, 100.0, 120.0, 140.0] {
            for &h in &[0.05, 0.75] {
                k_e.push(35.0);
                k_n.push(n);
                k_h.push(h);
                let mut row = [88.0; ANTAL_BAND];
                row[16] = 95.0;
                lw_db.extend_from_slice(&row);
            }
        }
        // Flervaningskolumn (5 vaningar) + markmottagare bakom 1 och 2 byggnader
        let mut m_e = Vec::new();
        let mut m_n = Vec::new();
        let mut m_h = Vec::new();
        let mut m_byggnad_idx = Vec::new();
        for mh in [2.0, 5.0, 8.0, 11.0, 14.0] {
            m_e.push(155.0);
            m_n.push(100.0);
            m_h.push(mh);
            m_byggnad_idx.push(-1);
        }
        for &(me, mn, mh) in &[(100.0, 100.0, 2.0), (170.0, 75.0, 2.0), (20.0, 100.0, 2.0)] {
            m_e.push(me);
            m_n.push(mn);
            m_h.push(mh);
            m_byggnad_idx.push(-1);
        }

        for sloped in [false, true] {
            let mut terrang = vec![10.0; 20 * 20];
            if sloped {
                for r in 0..20 {
                    for c in 0..20 {
                        terrang[r * 20 + c] = 10.0 + 0.02 * (c as f64) * 10.0 - 0.01 * (r as f64) * 10.0;
                    }
                }
            }
            let make_indata = |fg: f64| Mode2Indata {
                egen_fasad_reflex: false,
                has_okand_klass: false,
                forenkla_tc_101327: true,
                tillat_baslinje_reserv: true,
                vader: vader.clone(),
                a_vagning_db: [0.0; ANTAL_BAND],
                maxradie_m: 500.0,
                steg_m: 5.0,
                skarm_dx_m: 0.01,
                fasadmarginal_m: 0.05,
                felgrans_db: fg,
                ovre_grans_marginal_db: 15.0,
                reflexordning: 1,
                kontrollmottagare_antal: 0,
                lovstorlek: 2,
                e_min_m: 0.0,
                n_max_m: 200.0,
                cell_m: 10.0,
                n_rad: 20,
                n_kol: 20,
                byggnad_sigma: 20000.0,
                byggnad_rahet: 0.0,
                okand_sigma: 200.0,
                okand_rahet: 0.05,
                sigma_lut,
                rahet_lut,
                terrang_rh2000_m: terrang.clone(),
                markslag: vec![1; 400],
                byggnader: vec![
                    ByggnadData {
                        tak_rh2000_m: b1.tak_rh2000_m,
                        reflektionsforlust_db: b1.reflektionsforlust_db,
                        poly_e: b1.poly_e.clone(),
                        poly_n: b1.poly_n.clone(),
                    },
                    ByggnadData {
                        tak_rh2000_m: b2.tak_rh2000_m,
                        reflektionsforlust_db: b2.reflektionsforlust_db,
                        poly_e: b2.poly_e.clone(),
                        poly_n: b2.poly_n.clone(),
                    },
                ],
                k_e: k_e.clone(),
                k_n: k_n.clone(),
                k_h: k_h.clone(),
                lw_db: lw_db.clone(),
                m_e: m_e.clone(),
                m_n: m_n.clone(),
                m_h: m_h.clone(),
                m_byggnad_idx: m_byggnad_idx.clone(),
            };
            let u0 = kor_mode2(&make_indata(0.0)).expect("u0");
            let u5 = kor_mode2(&make_indata(0.5)).expect("u5");
            for i in 0..u0.niva_a_db.len() {
                let diff = u0.niva_a_db[i] - u5.niva_a_db[i];
                assert!(
                    diff >= -1.0e-6 && diff <= 0.5 + 1.0e-6,
                    "sloped={sloped} mottagare {i}: diff={diff} (u0={}, u5={})",
                    u0.niva_a_db[i],
                    u5.niva_a_db[i]
                );
            }
        }
    }

    #[test]
    fn test_koherent_markreflektion_skarm_excess_bound() {
        use crate::nord2000_prim::{
            koherens_bandmedelvarde, luftabsorption_fran_alpha_db, sfarisk_spridning_db,
        };

        // 1. Analytiska egenskaper hos ground_delta_min & sinc_avklippt_ub
        for &(d, ht, he) in &[
            (50.0, 12.0, 0.01),
            (377.0, 26.75, 0.009),
            (400.0, 19.5, 3.666),
            (200.0, 5.0, 14.0),
        ] {
            let dm = ground_delta_min(d, ht, he);
            let exact = fast_hypot(d, ht + he) - fast_hypot(d, (ht - he).abs());
            assert!((dm - exact).abs() < 1e-12, "dm={dm} exact={exact}");
            assert!(ground_delta_min(d * 1.1, ht, he) <= dm);
            assert!(ground_delta_min(d, ht * 1.1, he) >= dm);
            assert!(ground_delta_min(d, ht, he * 1.1) >= dm);
        }
        for &f in &[25.0, 200.0, 1000.0, 4000.0] {
            let lam = 340.0 / f;
            for &(da, db) in &[(0.01, 0.02), (0.2, 0.5), (1.0, 1.5)] {
                let x_lo = 0.23 * PI * da / lam;
                assert!(
                    sinc_avklippt_ub(x_lo) >= koherens_bandmedelvarde(f, db * 340.0 / 340.0) - 1e-15
                );
            }
        }

        // 2. Extremgeometrier (inkl. koherent 4-strale markreflektion & TC-101327 n_int>=3) med 0 brott
        let fall: Vec<(&str, f64, f64, f64, f64, f64, Vec<(f64, f64, f64)>)> = vec![
            ("double_sigma20k_b15", 20000.0, 343.47, 0.0, 0.0066, 1.8154, vec![(140.198626, 147.927645, 25.426064), (159.194733, 163.764667, 28.883651)]),
            ("Case_3672", 200000.0, 374.98, 0.0, 0.1009, 0.3265, vec![(186.206785, 196.619082, 16.912591), (209.302854, 211.029613, 12.942590)]),
            ("single_w12_b21", 200000.0, 393.28, 0.0, 0.0557, 0.1300, vec![(220.682039, 232.911183, 15.736933)]),
            ("Case_3092", 200000.0, 415.27, 0.0, 0.0312, 0.2850, vec![(214.883761, 222.565195, 18.460194)]),
            ("Case_6002", 200000.0, 404.99, 0.0, 0.1932, 0.3788, vec![(228.327919, 235.803882, 16.728591), (259.120166, 278.282587, 12.341302)]),
            ("single_w12_sigma20k", 20000.0, 381.04, 0.0, 0.2182, 0.0057, vec![(160.066193, 174.152671, 19.774138)]),
            ("Case_987", 200000.0, 406.79, 0.0, 0.3954, 3.6659, vec![(168.262417, 175.634738, 23.086843), (186.395658, 205.976137, 19.503846)]),
            ("Worst_n1", 20000.0, 377.1461130590828, -0.06982700378750453, 0.006220505559625064, 0.009339447281034231, vec![(112.15155761219592, 114.01999097938452, 26.751630568571358)]),
            ("Worst_n2", 200.0, 374.41270720133707, 0.0, 0.17404217099684333, 0.029534937917532308, vec![(68.01465886298188, 104.44499700988564, 19.354456326691256), (109.23867149343992, 144.73912389303888, 20.077126025011275), (145.49994442359775, 178.11653658937, 16.436632460849093)]),
            ("Worst_h2", 20000.0, 142.62202513507768, -0.013357871434225555, 0.048993686977320365, 0.021612119083596233, vec![(15.774963956025633, 39.73342111197353, 11.196920903811515), (65.15504451982532, 80.70259093809206, 11.443503502941693)]),
            ("Worst_h3", 200000.0, 436.8934262778787, -0.0009943458820492702, 0.07844393253461467, 0.020035194805795225, vec![(27.4007859496376, 65.96967719225842, 28.17402393545144), (74.72977779641292, 76.67085949873865, 38.956650070326354), (96.63501919054866, 105.02184580677991, 25.759130298877608), (118.58226081080036, 148.43039142148555, 25.539527864948028)]),
        ];

        for &(no_turb_flag, cv2, ct2) in &[(true, 0.0, 0.0), (false, 0.12, 0.005)] {
            let vader = Vader {
                temperatur_c: 15.0,
                relativ_fuktighet_procent: 70.0,
                lufttryck_kpa: 101.325,
                vind_m_s: 0.0,
                zu_m: 10.0,
                z0_m: 0.05,
                dt_dz_k_m: 0.0,
                std_vind_m_s: 0.0,
                std_dt_dz_k_m: 0.0,
                cv2,
                ct2,
                vikt: 1.0,
            };
            let vc = VaderCache::ny(&vader).expect("vc");
            let mut n2k = Nord2000Scratch::ny();
            for (namn, sig, d, slope, hs, hr, ivs) in &fall {
                let mut skarm_ivs = Vec::with_capacity(ivs.len());
                let mut x_m = vec![0.0];
                let mut z_m = vec![10.0];
                let mut sigs = Vec::new();
                let mut rahs = Vec::new();
                for &(xa, xb, tak_z) in ivs {
                    let dx = (0.01_f64).min((xb - xa) / 3.0);
                    skarm_ivs.push(SkarmIntervall {
                        xa,
                        xb,
                        tak_z,
                        leg_idx: 0,
                        fog_v: false,
                        fog_h: false,
                        d: dx,
                    });
                    x_m.push(xa);
                    z_m.push(10.0 + slope * xa);
                    sigs.push(*sig);
                    rahs.push(0.0);
                    x_m.push(xa + dx);
                    z_m.push(tak_z);
                    sigs.push(20000.0);
                    rahs.push(0.0);
                    x_m.push(xb - dx);
                    z_m.push(tak_z);
                    sigs.push(20000.0);
                    rahs.push(0.0);
                    x_m.push(xb);
                    z_m.push(10.0 + slope * xb);
                    sigs.push(20000.0);
                    rahs.push(0.0);
                }
                x_m.push(*d);
                z_m.push(10.0 + slope * d);
                sigs.push(*sig);
                rahs.push(0.0);
                let mut prof = TerrangprofilData {
                    x_m,
                    z_m,
                    flodesresistivitet_knsm4: sigs,
                    rahet_m: rahs,
                    kalla_hojd_m: *hs,
                    mottagare_hojd_m: *hr,
                };
                if prof.x_m.len() > 12 {
                    crate::nord2000_terrang::forenkla_terrang_tc101327_in_buf(
                        &prof,
                        &mut n2k.terrang,
                    )
                    .expect("tc");
                    prof = n2k.terrang.tc_prof.clone();
                }
                let (h_db, _) = nord2000_med_reserv_bandmask_utan_tc(
                    &prof,
                    &vader,
                    &vc,
                    true,
                    &mut n2k,
                    ALL_BANDS_MASK,
                )
                .expect("n2k");
                let spr = sfarisk_spridning_db(*d);
                let luft_db = luftabsorption_fran_alpha_db(&vc.alpha_luft, *d).expect("luft");
                let (exc_opt, _) = berakna_skarm_excess_band(
                    &skarm_ivs,
                    *d,
                    10.0,
                    10.0 + slope * d,
                    *hs,
                    *hs,
                    *hr,
                    15.0,
                    db_till_lin(15.0),
                    true,
                    None,
                    &vc,
                    None,
                );
                if let Some(exc) = exc_opt {
                    for b in 0..ANTAL_BAND {
                        let ex_db = h_db[b] - spr - luft_db[b];
                        let bound_db = 10.0 * exc[b].log10();
                        assert!(
                            ex_db <= bound_db + 1.0e-9,
                            "{namn} (no_turb={no_turb_flag}) b={b}: ex={ex_db:.6} > bound={bound_db:.6}"
                        );
                    }
                }
            }
        }
    }

}
