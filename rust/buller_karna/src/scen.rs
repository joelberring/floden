//! Terrang-, markklass-, byggnads- och reflexgeometri for SCEN_KLUSTER (Mode 2).
//!
//! Speglar `src/buller/scen/bullerscen.py`, `src/buller/scen/profil.py` och
//! `src/buller/banor/reflex.py` med rumsligt rutnatsindex for snabb exekvering.

use std::sync::atomic::{AtomicBool, Ordering};

use crate::binar_io::{Mode2Indata, TerrangprofilData};

const EPS: f64 = 1e-9;
const MIN_SKARMBREDD_M: f64 = 1e-6;
const MIN_BENLANGD_M: f64 = 1e-3;

#[derive(Clone, Copy, Debug)]
pub struct ByggnadAabb {
    pub min_e: f64,
    pub max_e: f64,
    pub min_n: f64,
    pub max_n: f64,
    pub tak_rh2000_m: f64,
    pub ar_rektangel: bool,
}

#[derive(Clone, Debug)]
pub struct ByggnadData {
    pub tak_rh2000_m: f64,
    pub poly_e: Vec<f64>,
    pub poly_n: Vec<f64>,
    pub min_e: f64,
    pub max_e: f64,
    pub min_n: f64,
    pub max_n: f64,
    pub vagg_start: usize,
    pub vagg_slut: usize,
    pub ar_rektangel: bool,
}

#[derive(Clone, Debug)]
pub struct VaggSegment {
    pub e0: f64,
    pub n0: f64,
    pub e1: f64,
    pub n1: f64,
    pub dir_e: f64,
    pub dir_n: f64,
    pub langd_m: f64,
    pub normal_e: f64,
    pub normal_n: f64,
    pub tak_rh2000_m: f64,
    pub reflektionsforlust_db: f64,
    pub har_grannbyggnad: bool,
}

#[derive(Clone, Debug)]
pub struct ReflexKandidat {
    pub vagg_idx: usize,
    pub spegel_e: f64,
    pub spegel_n: f64,
    pub reflektionsforlust_db: f64,
    pub tak_rh2000_m: f64,
    pub v_e0: f64,
    pub v_n0: f64,
    pub v_e1: f64,
    pub v_n1: f64,
    pub normal_e: f64,
    pub normal_n: f64,
    pub ax: f64,
    pub ay: f64,
    pub bx: f64,
    pub by: f64,
    pub har_grannbyggnad: bool,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Tagg {
    Terrang,
    VaggfotIn,
    Tak,
    VaggfotUt,
}

#[derive(Clone, Copy)]
struct Punkt {
    x: f64,
    z: f64,
    e: f64,
    n: f64,
    tagg: Tagg,
}

#[derive(Clone, Copy)]
pub(crate) struct SkarmIntervall {
    pub xa: f64,
    pub xb: f64,
    pub tak_z: f64,
    pub leg_idx: usize,
    pub fog_v: bool,
    pub fog_h: bool,
    pub d: f64,
}

#[derive(Clone, Copy)]
pub(crate) struct Ben {
    pub e0: f64,
    pub n0: f64,
    pub de: f64,
    pub dn: f64,
    pub langd: f64,
    pub offset_x: f64,
}

/// Ateranvandbara arbetsbuffertar per trad for allokeringsfri profilextraktion.
pub struct ScenScratch {
    stempel: Vec<u32>,
    gen: u32,
    kand: Vec<usize>,
    ts: Vec<f64>,
    pub(crate) skarm_intervall: Vec<SkarmIntervall>,
    punkter: Vec<Punkt>,
    #[allow(dead_code)]
    pub prof_buf: TerrangprofilData,
}

impl ScenScratch {
    pub fn ny(antal_byggnader: usize) -> Self {
        Self {
            stempel: vec![0u32; antal_byggnader],
            gen: 0,
            kand: Vec::with_capacity(16),
            ts: Vec::with_capacity(8),
            skarm_intervall: Vec::with_capacity(8),
            punkter: Vec::with_capacity(128),
            prof_buf: TerrangprofilData {
                x_m: Vec::with_capacity(64),
                z_m: Vec::with_capacity(64),
                flodesresistivitet_knsm4: Vec::with_capacity(64),
                rahet_m: Vec::with_capacity(64),
                kalla_hojd_m: 0.0,
                mottagare_hojd_m: 0.0,
            },
        }
    }

    #[inline]
    fn nasta_gen(&mut self) -> u32 {
        self.gen = self.gen.wrapping_add(1);
        if self.gen == 0 {
            self.stempel.fill(0);
            self.gen = 1;
        }
        self.gen
    }
}

pub struct ScenIndex {
    pub e_min_m: f64,
    pub n_max_m: f64,
    pub cell_m: f64,
    pub n_rad: usize,
    pub n_kol: usize,
    pub terrang_rh2000_m: Vec<f64>,
    pub markslag: Vec<u8>,
    pub sigma_lut: [f64; 256],
    pub rahet_lut: [f64; 256],
    pub byggnad_sigma: f64,
    pub byggnad_rahet: f64,
    pub okand_sigma: f64,
    pub okand_rahet: f64,
    pub has_okand_klass: bool,
    pub steg_m: f64,
    pub skarm_dx_m: f64,
    pub fasadmarginal_m: f64,
    pub egen_fasad_reflex: bool,
    pub terrang_ar_konstant: Option<f64>,
    pub terrang_ar_globalt_plan: bool,
    pub terrang_max_m: f64,
    pub has_okand_in_grid: bool,
    pub uniform_mark_params: Option<(f64, f64)>,
    pub byggnader: Vec<ByggnadData>,
    pub bygg_aabb: Vec<ByggnadAabb>,
    pub vaggar: Vec<VaggSegment>,
    // Rumsligt rutnat over alla byggnader (CSR)
    bgrid_e_min: f64,
    bgrid_n_min: f64,
    bgrid_cell_m: f64,
    bgrid_nx: usize,
    bgrid_ny: usize,
    bgrid_offsets: Vec<u32>,
    bgrid_data: Vec<u32>,
}

impl ScenIndex {
    pub fn ny(indata: &Mode2Indata) -> Result<Self, String> {
        if indata.n_rad < 2 || indata.n_kol < 2 {
            return Err("SCEN_KLUSTER: terrangrutnat ska vara minst 2x2".to_string());
        }
        if !indata.cell_m.is_finite() || indata.cell_m <= 0.0 {
            return Err("SCEN_KLUSTER: cell_m maste vara > 0".to_string());
        }
        if !indata.steg_m.is_finite() || indata.steg_m <= 0.0 {
            return Err("SCEN_KLUSTER: steg_m maste vara > 0".to_string());
        }

        let mut byggnader = Vec::with_capacity(indata.byggnader.len());
        let mut bygg_aabb = Vec::with_capacity(indata.byggnader.len());
        let mut vaggar = Vec::new();
        let mut g_min_e = f64::INFINITY;
        let mut g_max_e = f64::NEG_INFINITY;
        let mut g_min_n = f64::INFINITY;
        let mut g_max_n = f64::NEG_INFINITY;

        for (b_idx, b) in indata.byggnader.iter().enumerate() {
            let n = b.poly_e.len();
            if n < 3 || b.poly_n.len() != n {
                return Err(format!("Byggnad {b_idx} har farre an 3 horn"));
            }
            let effektiv_n = if n > 3
                && (b.poly_e[0] - b.poly_e[n - 1]).abs() < 1e-9
                && (b.poly_n[0] - b.poly_n[n - 1]).abs() < 1e-9
            {
                n - 1
            } else {
                n
            };
            let poly_e = b.poly_e[..effektiv_n].to_vec();
            let poly_n = b.poly_n[..effektiv_n].to_vec();

            let mut min_e = f64::INFINITY;
            let mut max_e = f64::NEG_INFINITY;
            let mut min_n = f64::INFINITY;
            let mut max_n = f64::NEG_INFINITY;
            let mut dubbel_area = 0.0;

            for i in 0..effektiv_n {
                let j = (i + 1) % effektiv_n;
                min_e = min_e.min(poly_e[i]);
                max_e = max_e.max(poly_e[i]);
                min_n = min_n.min(poly_n[i]);
                max_n = max_n.max(poly_n[i]);
                dubbel_area += poly_e[i] * poly_n[j] - poly_e[j] * poly_n[i];
            }

            let area_rect = (max_e - min_e) * (max_n - min_n);
            let ar_rektangel = effektiv_n == 4
                && max_e > min_e
                && max_n > min_n
                && (dubbel_area.abs() - 2.0 * area_rect).abs() <= 1e-9 * area_rect.max(1.0)
                && poly_e.iter().zip(poly_n.iter()).all(|(&pe, &pn)| {
                    (pe == min_e || pe == max_e) && (pn == min_n || pn == max_n)
                });

            g_min_e = g_min_e.min(min_e);
            g_max_e = g_max_e.max(max_e);
            g_min_n = g_min_n.min(min_n);
            g_max_n = g_max_n.max(max_n);

            // Om dubbel_area > 0 (CCW) pekar (dn, -de) utat; om < 0 (CW) pekar (-dn, de) utat.
            let tecken = if dubbel_area >= 0.0 { 1.0 } else { -1.0 };
            let vagg_start = vaggar.len();

            for i in 0..effektiv_n {
                let j = (i + 1) % effektiv_n;
                let de = poly_e[j] - poly_e[i];
                let dn = poly_n[j] - poly_n[i];
                let langd = fast_hypot(de, dn);
                if langd <= 1e-9 {
                    continue;
                }
                let dir_e = de / langd;
                let dir_n = dn / langd;
                let ne = tecken * dir_n;
                let nn = -tecken * dir_e;
                vaggar.push(VaggSegment {
                    e0: poly_e[i],
                    n0: poly_n[i],
                    e1: poly_e[j],
                    n1: poly_n[j],
                    dir_e,
                    dir_n,
                    langd_m: langd,
                    normal_e: ne,
                    normal_n: nn,
                    tak_rh2000_m: b.tak_rh2000_m,
                    reflektionsforlust_db: b.reflektionsforlust_db,
                    har_grannbyggnad: true,
                });
            }
            let vagg_slut = vaggar.len();

            bygg_aabb.push(ByggnadAabb {
                min_e,
                max_e,
                min_n,
                max_n,
                tak_rh2000_m: b.tak_rh2000_m,
                ar_rektangel,
            });
            byggnader.push(ByggnadData {
                tak_rh2000_m: b.tak_rh2000_m,
                poly_e,
                poly_n,
                min_e,
                max_e,
                min_n,
                max_n,
                vagg_start,
                vagg_slut,
                ar_rektangel,
            });
        }

        let (
            bgrid_e_min,
            bgrid_n_min,
            bgrid_cell_m,
            bgrid_nx,
            bgrid_ny,
            bgrid_offsets,
            bgrid_data,
        ) = if byggnader.is_empty() {
            (0.0, 0.0, 100.0, 0, 0, Vec::new(), Vec::new())
        } else {
            let span_e = (g_max_e - g_min_e).max(1.0);
            let span_n = (g_max_n - g_min_n).max(1.0);
            let target_cell = ((span_e.max(span_n)) / 64.0).clamp(15.0, 100.0);
            let nx = ((span_e / target_cell).ceil() as usize).clamp(1, 128);
            let ny = ((span_n / target_cell).ceil() as usize).clamp(1, 128);
            let cell_sz = (span_e / nx as f64).max(span_n / ny as f64).max(1.0);
            let mut cells = vec![Vec::new(); nx * ny];
            for (b_idx, b) in byggnader.iter().enumerate() {
                let x0 = (((b.min_e - g_min_e) / cell_sz).floor() as isize)
                    .clamp(0, nx as isize - 1) as usize;
                let x1 = (((b.max_e - g_min_e) / cell_sz).floor() as isize)
                    .clamp(0, nx as isize - 1) as usize;
                let y0 = (((b.min_n - g_min_n) / cell_sz).floor() as isize)
                    .clamp(0, ny as isize - 1) as usize;
                let y1 = (((b.max_n - g_min_n) / cell_sz).floor() as isize)
                    .clamp(0, ny as isize - 1) as usize;
                for cy in y0..=y1 {
                    for cx in x0..=x1 {
                        cells[cy * nx + cx].push(b_idx as u32);
                    }
                }
            }
            let total_entries: usize = cells.iter().map(|c| c.len()).sum();
            let mut offsets = Vec::with_capacity(nx * ny + 1);
            let mut data = Vec::with_capacity(total_entries);
            offsets.push(0u32);
            for c in &cells {
                data.extend_from_slice(c);
                offsets.push(data.len() as u32);
            }
            (g_min_e, g_min_n, cell_sz, nx, ny, offsets, data)
        };

        // Precompute har_grannbyggnad per wall
        if !byggnader.is_empty() && indata.fasadmarginal_m > 0.0 && bgrid_nx > 0 && bgrid_ny > 0 {
            let marg = indata.fasadmarginal_m;
            for (b_idx, b) in byggnader.iter().enumerate() {
                for v_idx in b.vagg_start..b.vagg_slut {
                    let v = &vaggar[v_idx];
                    let se0 = v.e0 + marg * v.normal_e;
                    let sn0 = v.n0 + marg * v.normal_n;
                    let se1 = v.e1 + marg * v.normal_e;
                    let sn1 = v.n1 + marg * v.normal_n;
                    let min_se = se0.min(se1) - 1e-6;
                    let max_se = se0.max(se1) + 1e-6;
                    let min_sn = sn0.min(sn1) - 1e-6;
                    let max_sn = sn0.max(sn1) + 1e-6;
                    let mut hit = !b.ar_rektangel;
                    if !hit {
                        let g_max_e = bgrid_e_min + bgrid_nx as f64 * bgrid_cell_m;
                        let g_max_n = bgrid_n_min + bgrid_ny as f64 * bgrid_cell_m;
                        if !(max_se < bgrid_e_min
                            || min_se > g_max_e
                            || max_sn < bgrid_n_min
                            || min_sn > g_max_n)
                        {
                            let x0 = (((min_se - bgrid_e_min) / bgrid_cell_m).floor() as isize)
                                .clamp(0, bgrid_nx as isize - 1)
                                as usize;
                            let x1 = (((max_se - bgrid_e_min) / bgrid_cell_m).floor() as isize)
                                .clamp(0, bgrid_nx as isize - 1)
                                as usize;
                            let y0 = (((min_sn - bgrid_n_min) / bgrid_cell_m).floor() as isize)
                                .clamp(0, bgrid_ny as isize - 1)
                                as usize;
                            let y1 = (((max_sn - bgrid_n_min) / bgrid_cell_m).floor() as isize)
                                .clamp(0, bgrid_ny as isize - 1)
                                as usize;
                            'wloop: for cy in y0..=y1 {
                                for cx in x0..=x1 {
                                    let cell = cy * bgrid_nx + cx;
                                    let s0 = bgrid_offsets[cell] as usize;
                                    let s1 = bgrid_offsets[cell + 1] as usize;
                                    for &b2_u in &bgrid_data[s0..s1] {
                                        let b2_idx = b2_u as usize;
                                        if b2_idx == b_idx {
                                            continue;
                                        }
                                        let b2 = &byggnader[b2_idx];
                                        if segment_skarer_aabb(
                                            se0, sn0, se1, sn1, b2.min_e, b2.max_e, b2.min_n,
                                            b2.max_n,
                                        ) {
                                            hit = true;
                                            break 'wloop;
                                        }
                                    }
                                }
                            }
                        }
                    }
                    vaggar[v_idx].har_grannbyggnad = hit;
                }
            }
        }

        // Precompute terrain flatness & global planarity
        let z00 = indata.terrang_rh2000_m[0];
        let mut terrang_ar_konstant_ok = true;
        let mut terrang_max_m = f64::NEG_INFINITY;
        for &z in &indata.terrang_rh2000_m {
            if z != z00 {
                terrang_ar_konstant_ok = false;
            }
            if z > terrang_max_m {
                terrang_max_m = z;
            }
        }
        let terrang_ar_konstant = if terrang_ar_konstant_ok { Some(z00) } else { None };
        let terrang_ar_plan = if terrang_ar_konstant.is_some() {
            true
        } else {
            let z01 = indata.terrang_rh2000_m[indata.n_kol - 1];
            let z10 = indata.terrang_rh2000_m[(indata.n_rad - 1) * indata.n_kol];
            let dz_dc = (z01 - z00) / (indata.n_kol - 1) as f64;
            let dz_dr = (z10 - z00) / (indata.n_rad - 1) as f64;
            let mut ok = true;
            'ploop: for r in 0..indata.n_rad {
                let base = z00 + dz_dr * r as f64;
                let row_off = r * indata.n_kol;
                for c in 0..indata.n_kol {
                    let pred = base + dz_dc * c as f64;
                    if (indata.terrang_rh2000_m[row_off + c] - pred).abs() > 1e-7 {
                        ok = false;
                        break 'ploop;
                    }
                }
            }
            ok
        };
        let terrang_ar_globalt_plan = if terrang_ar_konstant.is_some() {
            true
        } else if terrang_ar_plan {
            let e_lo = indata.e_min_m + 0.5 * indata.cell_m;
            let e_hi = indata.e_min_m + (indata.n_kol as f64 - 0.5) * indata.cell_m;
            let n_lo = indata.n_max_m - (indata.n_rad as f64 - 0.5) * indata.cell_m;
            let n_hi = indata.n_max_m - 0.5 * indata.cell_m;
            let k_ok = indata
                .k_e
                .iter()
                .zip(indata.k_n.iter())
                .all(|(&e, &n)| e >= e_lo && e <= e_hi && n >= n_lo && n <= n_hi);
            let m_ok = indata
                .m_e
                .iter()
                .zip(indata.m_n.iter())
                .all(|(&e, &n)| e >= e_lo && e <= e_hi && n >= n_lo && n <= n_hi);
            let b_ok = byggnader
                .iter()
                .all(|b| b.min_e >= e_lo && b.max_e <= e_hi && b.min_n >= n_lo && b.max_n <= n_hi);
            k_ok && m_ok && b_ok
        } else {
            false
        };

        // Precompute uniform markslag & okand check
        let mut first_pair: Option<(f64, f64)> = None;
        let mut uniform_mark = true;
        let mut has_okand_in_grid = false;
        for &kod in &indata.markslag {
            let s = indata.sigma_lut[kod as usize];
            let r = indata.rahet_lut[kod as usize];
            if s.is_nan() || r.is_nan() {
                has_okand_in_grid = true;
                uniform_mark = false;
            } else if uniform_mark {
                match first_pair {
                    None => first_pair = Some((s, r)),
                    Some((s0, r0)) if s != s0 || r != r0 => uniform_mark = false,
                    _ => {}
                }
            }
        }
        let uniform_mark_params = if uniform_mark && !has_okand_in_grid {
            first_pair
        } else {
            None
        };

        Ok(Self {
            e_min_m: indata.e_min_m,
            n_max_m: indata.n_max_m,
            cell_m: indata.cell_m,
            n_rad: indata.n_rad,
            n_kol: indata.n_kol,
            terrang_rh2000_m: indata.terrang_rh2000_m.clone(),
            markslag: indata.markslag.clone(),
            sigma_lut: indata.sigma_lut,
            rahet_lut: indata.rahet_lut,
            byggnad_sigma: indata.byggnad_sigma,
            byggnad_rahet: indata.byggnad_rahet,
            okand_sigma: indata.okand_sigma,
            okand_rahet: indata.okand_rahet,
            has_okand_klass: indata.has_okand_klass,
            steg_m: indata.steg_m,
            skarm_dx_m: indata.skarm_dx_m,
            fasadmarginal_m: indata.fasadmarginal_m,
            egen_fasad_reflex: indata.egen_fasad_reflex,
            terrang_ar_konstant,
            terrang_ar_globalt_plan,
            terrang_max_m,
            has_okand_in_grid,
            uniform_mark_params,
            byggnader,
            bygg_aabb,
            vaggar,
            bgrid_e_min,
            bgrid_n_min,
            bgrid_cell_m,
            bgrid_nx,
            bgrid_ny,
            bgrid_offsets,
            bgrid_data,
        })
    }

    /// Bilinjar interpolering av markhojd RH 2000 vid (e, n).
    /// Speglar `Bullerscen.markhojd_m` (`src/buller/scen/bullerscen.py:238-248`) exakt.
    #[inline]
    pub fn markhojd_m(&self, e: f64, n: f64) -> f64 {
        if let Some(z_const) = self.terrang_ar_konstant {
            return z_const;
        }
        let fx = ((e - self.e_min_m) / self.cell_m - 0.5).clamp(0.0, (self.n_kol - 1) as f64);
        let fy = ((self.n_max_m - n) / self.cell_m - 0.5).clamp(0.0, (self.n_rad - 1) as f64);
        let c0 = (fx.floor() as usize).min(self.n_kol - 2);
        let r0 = (fy.floor() as usize).min(self.n_rad - 2);
        let c1 = c0 + 1;
        let r1 = r0 + 1;
        let tx = fx - c0 as f64;
        let ty = fy - r0 as f64;

        let z00 = self.terrang_rh2000_m[r0 * self.n_kol + c0];
        let z01 = self.terrang_rh2000_m[r0 * self.n_kol + c1];
        let z10 = self.terrang_rh2000_m[r1 * self.n_kol + c0];
        let z11 = self.terrang_rh2000_m[r1 * self.n_kol + c1];

        let ovre = z00 * (1.0 - tx) + z01 * tx;
        let nedre = z10 * (1.0 - tx) + z11 * tx;
        ovre * (1.0 - ty) + nedre * ty
    }

    /// Speglar `Bullerscen.markslag_i` (`src/buller/scen/bullerscen.py:255-263`) med `.floor()`.
    #[inline]
    pub fn markparametrar_vid(
        &self,
        e: f64,
        n: f64,
        okant_hit: &AtomicBool,
    ) -> Result<(f64, f64), String> {
        if let Some(sr) = self.uniform_mark_params {
            return Ok(sr);
        }
        let c = (((e - self.e_min_m) / self.cell_m).floor())
            .clamp(0.0, (self.n_kol - 1) as f64) as usize;
        let r = (((self.n_max_m - n) / self.cell_m).floor())
            .clamp(0.0, (self.n_rad - 1) as f64) as usize;
        let kod = self.markslag[r * self.n_kol + c] as usize;
        let sigma = self.sigma_lut[kod];
        let rahet = self.rahet_lut[kod];
        if self.has_okand_in_grid && (sigma.is_nan() || rahet.is_nan()) {
            if self.has_okand_klass {
                okant_hit.store(true, Ordering::Relaxed);
                Ok((self.okand_sigma, self.okand_rahet))
            } else {
                Err(format!(
                    "Okand markklasskod {kod} i markrutnatet vid ({e:.1}, {n:.1}) och okand_klass saknas"
                ))
            }
        } else {
            Ok((sigma, rahet))
        }
    }

    #[inline]
    fn bgrid_cell(&self, cx: usize, cy: usize) -> &[u32] {
        let cell = cy * self.bgrid_nx + cx;
        let s0 = self.bgrid_offsets[cell] as usize;
        let s1 = self.bgrid_offsets[cell + 1] as usize;
        &self.bgrid_data[s0..s1]
    }

    fn byggnad_kandidater_for_aabb(
        &self,
        min_e: f64,
        max_e: f64,
        min_n: f64,
        max_n: f64,
        ut: &mut Vec<usize>,
        stempel: &mut [u32],
        gen: u32,
    ) {
        ut.clear();
        if self.bgrid_nx == 0 || self.bgrid_ny == 0 {
            return;
        }
        let g_max_e = self.bgrid_e_min + self.bgrid_nx as f64 * self.bgrid_cell_m;
        let g_max_n = self.bgrid_n_min + self.bgrid_ny as f64 * self.bgrid_cell_m;
        if max_e < self.bgrid_e_min
            || min_e > g_max_e
            || max_n < self.bgrid_n_min
            || min_n > g_max_n
        {
            return;
        }
        let x0 = (((min_e - self.bgrid_e_min) / self.bgrid_cell_m).floor() as isize)
            .clamp(0, self.bgrid_nx as isize - 1) as usize;
        let x1 = (((max_e - self.bgrid_e_min) / self.bgrid_cell_m).floor() as isize)
            .clamp(0, self.bgrid_nx as isize - 1) as usize;
        let y0 = (((min_n - self.bgrid_n_min) / self.bgrid_cell_m).floor() as isize)
            .clamp(0, self.bgrid_ny as isize - 1) as usize;
        let y1 = (((max_n - self.bgrid_n_min) / self.bgrid_cell_m).floor() as isize)
            .clamp(0, self.bgrid_ny as isize - 1) as usize;

        for cy in y0..=y1 {
            for cx in x0..=x1 {
                for &b_idx_u in self.bgrid_cell(cx, cy) {
                    let b_idx = b_idx_u as usize;
                    if stempel[b_idx] != gen {
                        stempel[b_idx] = gen;
                        let b = &self.byggnader[b_idx];
                        if !(b.max_e < min_e || b.min_e > max_e || b.max_n < min_n || b.min_n > max_n)
                        {
                            ut.push(b_idx);
                        }
                    }
                }
            }
        }
        ut.sort_unstable();
    }

    fn skarm_langs_segment_in_buf(
        &self,
        e0: f64,
        n0: f64,
        de: f64,
        dn: f64,
        d_leg: f64,
        offset_x: f64,
        leg_idx: usize,
        skarm_ut: &mut Vec<SkarmIntervall>,
        kand_poly: &mut Vec<usize>,
        stempel: &mut [u32],
        gen: u32,
    ) {
        kand_poly.clear();
        if self.bgrid_nx == 0 || self.bgrid_ny == 0 {
            return;
        }
        let e1 = e0 + de;
        let n1 = n0 + dn;
        let g_max_e = self.bgrid_e_min + self.bgrid_nx as f64 * self.bgrid_cell_m;
        let g_max_n = self.bgrid_n_min + self.bgrid_ny as f64 * self.bgrid_cell_m;
        let seg_min_e = e0.min(e1);
        let seg_max_e = e0.max(e1);
        let seg_min_n = n0.min(n1);
        let seg_max_n = n0.max(n1);
        if seg_max_e < self.bgrid_e_min - EPS
            || seg_min_e > g_max_e + EPS
            || seg_max_n < self.bgrid_n_min - EPS
            || seg_min_n > g_max_n + EPS
        {
            return;
        }
        let (mut t_a, mut t_b) = (0.0_f64, 1.0_f64);
        if de.abs() < 1e-18 {
            if e0 < self.bgrid_e_min - EPS || e0 > g_max_e + EPS {
                return;
            }
        } else {
            let inv = 1.0 / de;
            let mut t1 = (self.bgrid_e_min - EPS - e0) * inv;
            let mut t2 = (g_max_e + EPS - e0) * inv;
            if t1 > t2 {
                std::mem::swap(&mut t1, &mut t2);
            }
            t_a = t_a.max(t1);
            t_b = t_b.min(t2);
            if t_a > t_b {
                return;
            }
        }
        if dn.abs() < 1e-18 {
            if n0 < self.bgrid_n_min - EPS || n0 > g_max_n + EPS {
                return;
            }
        } else {
            let inv = 1.0 / dn;
            let mut t1 = (self.bgrid_n_min - EPS - n0) * inv;
            let mut t2 = (g_max_n + EPS - n0) * inv;
            if t1 > t2 {
                std::mem::swap(&mut t1, &mut t2);
            }
            t_a = t_a.max(t1);
            t_b = t_b.min(t2);
            if t_a > t_b {
                return;
            }
        }

        let ce0 = e0 + t_a * de;
        let ce1 = e0 + t_b * de;
        let cn0 = n0 + t_a * dn;
        let cn1 = n0 + t_b * dn;
        let inv_cell = 1.0 / self.bgrid_cell_m;
        let nx_max = self.bgrid_nx as isize - 1;
        let ny_max = self.bgrid_ny as isize - 1;
        let cx_min = (((ce0.min(ce1) - EPS - self.bgrid_e_min) * inv_cell).floor() as isize)
            .clamp(0, nx_max) as usize;
        let cx_max = (((ce0.max(ce1) + EPS - self.bgrid_e_min) * inv_cell).floor() as isize)
            .clamp(0, nx_max) as usize;
        let cy_min = (((cn0.min(cn1) - EPS - self.bgrid_n_min) * inv_cell).floor() as isize)
            .clamp(0, ny_max) as usize;
        let cy_max = (((cn0.max(cn1) + EPS - self.bgrid_n_min) * inv_cell).floor() as isize)
            .clamp(0, ny_max) as usize;

        let de_small = de.abs() < 1e-14;
        let dn_small = dn.abs() < 1e-14;
        let inv_de = if de_small { 0.0 } else { 1.0 / de };
        let inv_dn = if dn_small { 0.0 } else { 1.0 / dn };

        let mut hantera_byggnad = |b_idx: usize| {
            let a = &self.bygg_aabb[b_idx];
            if a.max_e < seg_min_e - EPS
                || a.min_e > seg_max_e + EPS
                || a.max_n < seg_min_n - EPS
                || a.min_n > seg_max_n + EPS
            {
                return;
            }
            if a.ar_rektangel {
                let mut t_min = 0.0_f64;
                let mut t_max = 1.0_f64;
                if de_small {
                    if e0 < a.min_e - 1e-10 || e0 > a.max_e + 1e-10 {
                        return;
                    }
                } else {
                    let mut t1 = (a.min_e - e0) * inv_de;
                    let mut t2 = (a.max_e - e0) * inv_de;
                    if t1 > t2 {
                        std::mem::swap(&mut t1, &mut t2);
                    }
                    t_min = t_min.max(t1);
                    t_max = t_max.min(t2);
                    if t_min > t_max {
                        return;
                    }
                }
                if dn_small {
                    if n0 < a.min_n - 1e-10 || n0 > a.max_n + 1e-10 {
                        return;
                    }
                } else {
                    let mut t1 = (a.min_n - n0) * inv_dn;
                    let mut t2 = (a.max_n - n0) * inv_dn;
                    if t1 > t2 {
                        std::mem::swap(&mut t1, &mut t2);
                    }
                    t_min = t_min.max(t1);
                    t_max = t_max.min(t2);
                    if t_min > t_max {
                        return;
                    }
                }
                let xa_lok = (t_min * d_leg).clamp(0.0, d_leg);
                let xb_lok = (t_max * d_leg).clamp(0.0, d_leg);
                if xb_lok - xa_lok >= MIN_SKARMBREDD_M {
                    skarm_ut.push(SkarmIntervall {
                        xa: offset_x + xa_lok,
                        xb: offset_x + xb_lok,
                        tak_z: a.tak_rh2000_m,
                        leg_idx,
                        fog_v: false,
                        fog_h: false,
                        d: 0.0,
                    });
                }
            } else {
                kand_poly.push(b_idx);
            }
        };

        if cx_max - cx_min <= 1 && cy_max - cy_min <= 1 {
            for cy in cy_min..=cy_max {
                for cx in cx_min..=cx_max {
                    for &b_idx_u in self.bgrid_cell(cx, cy) {
                        let b_idx = b_idx_u as usize;
                        if stempel[b_idx] != gen {
                            stempel[b_idx] = gen;
                            hantera_byggnad(b_idx);
                        }
                    }
                }
            }
            return;
        }

        if (cx_max - cx_min) >= (cy_max - cy_min) {
            for cx in cx_min..=cx_max {
                let (mut s0, mut s1) = (t_a, t_b);
                if de.abs() >= 1e-18 {
                    let xe0 = self.bgrid_e_min + cx as f64 * self.bgrid_cell_m - EPS;
                    let xe1 = self.bgrid_e_min + (cx + 1) as f64 * self.bgrid_cell_m + EPS;
                    let inv = 1.0 / de;
                    let mut u0 = (xe0 - e0) * inv;
                    let mut u1 = (xe1 - e0) * inv;
                    if u0 > u1 {
                        std::mem::swap(&mut u0, &mut u1);
                    }
                    s0 = s0.max(u0);
                    s1 = s1.min(u1);
                    if s0 > s1 {
                        continue;
                    }
                }
                let na = n0 + s0 * dn;
                let nb = n0 + s1 * dn;
                let y_lo = (((na.min(nb) - EPS - self.bgrid_n_min) * inv_cell).floor() as isize)
                    .clamp(cy_min as isize, cy_max as isize) as usize;
                let y_hi = (((na.max(nb) + EPS - self.bgrid_n_min) * inv_cell).floor() as isize)
                    .clamp(cy_min as isize, cy_max as isize) as usize;
                for cy in y_lo..=y_hi {
                    for &b_idx_u in self.bgrid_cell(cx, cy) {
                        let b_idx = b_idx_u as usize;
                        if stempel[b_idx] != gen {
                            stempel[b_idx] = gen;
                            hantera_byggnad(b_idx);
                        }
                    }
                }
            }
        } else {
            for cy in cy_min..=cy_max {
                let (mut s0, mut s1) = (t_a, t_b);
                if dn.abs() >= 1e-18 {
                    let yn0 = self.bgrid_n_min + cy as f64 * self.bgrid_cell_m - EPS;
                    let yn1 = self.bgrid_n_min + (cy + 1) as f64 * self.bgrid_cell_m + EPS;
                    let inv = 1.0 / dn;
                    let mut u0 = (yn0 - n0) * inv;
                    let mut u1 = (yn1 - n0) * inv;
                    if u0 > u1 {
                        std::mem::swap(&mut u0, &mut u1);
                    }
                    s0 = s0.max(u0);
                    s1 = s1.min(u1);
                    if s0 > s1 {
                        continue;
                    }
                }
                let ea = e0 + s0 * de;
                let eb = e0 + s1 * de;
                let x_lo = (((ea.min(eb) - EPS - self.bgrid_e_min) * inv_cell).floor() as isize)
                    .clamp(cx_min as isize, cx_max as isize) as usize;
                let x_hi = (((ea.max(eb) + EPS - self.bgrid_e_min) * inv_cell).floor() as isize)
                    .clamp(cx_min as isize, cx_max as isize) as usize;
                for cx in x_lo..=x_hi {
                    for &b_idx_u in self.bgrid_cell(cx, cy) {
                        let b_idx = b_idx_u as usize;
                        if stempel[b_idx] != gen {
                            stempel[b_idx] = gen;
                            hantera_byggnad(b_idx);
                        }
                    }
                }
            }
        }
    }

    /// Kontrollera om en punkt ligger strikt inuti nagon byggnad (speglar `Bullerscen.i_byggnad`).
    #[inline]
    pub fn punkt_i_nagon_byggnad_strikt(&self, px: f64, py: f64) -> bool {
        if self.bgrid_nx == 0 || self.bgrid_ny == 0 {
            return false;
        }
        let g_max_e = self.bgrid_e_min + self.bgrid_nx as f64 * self.bgrid_cell_m;
        let g_max_n = self.bgrid_n_min + self.bgrid_ny as f64 * self.bgrid_cell_m;
        if px < self.bgrid_e_min || px > g_max_e || py < self.bgrid_n_min || py > g_max_n {
            return false;
        }
        let cx = (((px - self.bgrid_e_min) / self.bgrid_cell_m).floor() as isize)
            .clamp(0, self.bgrid_nx as isize - 1) as usize;
        let cy = (((py - self.bgrid_n_min) / self.bgrid_cell_m).floor() as isize)
            .clamp(0, self.bgrid_ny as isize - 1) as usize;
        for &b_idx_u in self.bgrid_cell(cx, cy) {
            let b = &self.byggnader[b_idx_u as usize];
            if px > b.min_e
                && px < b.max_e
                && py > b.min_n
                && py < b.max_n
                && (b.ar_rektangel || punkt_i_polygon_strikt(px, py, &b.poly_e, &b.poly_n))
            {
                return true;
            }
        }
        false
    }

    /// Samla och validera 2D-byggnadsintervall langs polylinje (1 eller 2 ben) i `scratch.skarm_intervall`.
    pub(crate) fn samla_skarm_intervall_in_buf(
        &self,
        benen: &[Ben],
        scratch: &mut ScenScratch,
    ) -> Result<(), String> {
        scratch.skarm_intervall.clear();

        for (leg_idx, ben) in benen.iter().enumerate() {
            let e0 = ben.e0;
            let n0 = ben.n0;
            let de = ben.de;
            let dn = ben.dn;
            let e1 = e0 + de;
            let n1 = n0 + dn;
            let d_leg = ben.langd;

            let gen = scratch.nasta_gen();
            self.skarm_langs_segment_in_buf(
                e0,
                n0,
                de,
                dn,
                d_leg,
                ben.offset_x,
                leg_idx,
                &mut scratch.skarm_intervall,
                &mut scratch.kand,
                &mut scratch.stempel,
                gen,
            );

            for &b_idx in &scratch.kand {
                let b = &self.byggnader[b_idx];
                if !segment_skarer_aabb(e0, n0, e1, n1, b.min_e, b.max_e, b.min_n, b.max_n) {
                    continue;
                }
                scratch.ts.clear();
                let n_v = b.poly_e.len();
                for i in 0..n_v {
                    let j = (i + 1) % n_v;
                    if let Some((t, _)) = segment_segment_skarning(
                        e0,
                        n0,
                        e1,
                        n1,
                        b.poly_e[i],
                        b.poly_n[i],
                        b.poly_e[j],
                        b.poly_n[j],
                    ) {
                        scratch.ts.push(t);
                    }
                }
                let e0_i_aabb = e0 >= b.min_e - EPS
                    && e0 <= b.max_e + EPS
                    && n0 >= b.min_n - EPS
                    && n0 <= b.max_n + EPS;
                if e0_i_aabb && punkt_i_polygon_eller_rand(e0, n0, &b.poly_e, &b.poly_n) {
                    scratch.ts.push(0.0);
                }
                let e1_i_aabb = e1 >= b.min_e - EPS
                    && e1 <= b.max_e + EPS
                    && n1 >= b.min_n - EPS
                    && n1 <= b.max_n + EPS;
                if e1_i_aabb && punkt_i_polygon_eller_rand(e1, n1, &b.poly_e, &b.poly_n) {
                    scratch.ts.push(1.0);
                }
                if scratch.ts.len() < 2 {
                    continue;
                }
                scratch.ts.sort_unstable_by(|a, b| a.total_cmp(b));
                let mut n_u = 0usize;
                for idx in 0..scratch.ts.len() {
                    let t = scratch.ts[idx];
                    if n_u == 0 || (t - scratch.ts[n_u - 1]).abs() > 1e-9 {
                        scratch.ts[n_u] = t;
                        n_u += 1;
                    }
                }
                if n_u < 2 {
                    continue;
                }
                for par in scratch.ts[..n_u].windows(2) {
                    let ta = par[0];
                    let tb = par[1];
                    if tb - ta <= 1e-9 {
                        continue;
                    }
                    let tm = 0.5 * (ta + tb);
                    let em = e0 + tm * de;
                    let nm = n0 + tm * dn;
                    if punkt_i_polygon_eller_rand(em, nm, &b.poly_e, &b.poly_n) {
                        let xa_lok = (ta * d_leg).clamp(0.0, d_leg);
                        let xb_lok = (tb * d_leg).clamp(0.0, d_leg);
                        if xb_lok - xa_lok < MIN_SKARMBREDD_M {
                            continue;
                        }
                        scratch.skarm_intervall.push(SkarmIntervall {
                            xa: ben.offset_x + xa_lok,
                            xb: ben.offset_x + xb_lok,
                            tak_z: b.tak_rh2000_m,
                            leg_idx,
                            fog_v: false,
                            fog_h: false,
                            d: 0.0,
                        });
                    }
                }
            }
        }

        let total_langd: f64 = benen.iter().map(|b| b.langd).sum();

        // Sortera intervall, kontrollera kalla/mottagare i byggnad och foga ihop narliggande byggnader (glapp < 3 * skarm_dx_m)
        if scratch.skarm_intervall.len() > 1 {
            scratch
                .skarm_intervall
                .sort_unstable_by(|a, b| a.xa.total_cmp(&b.xa).then_with(|| a.xb.total_cmp(&b.xb)));
        }
        for iv in &scratch.skarm_intervall {
            if iv.xa < MIN_SKARMBREDD_M {
                return Err("Kallan i snittet ligger inne i en byggnad.".to_string());
            }
            if iv.xb > total_langd - MIN_SKARMBREDD_M {
                return Err("Mottagaren i snittet ligger inne i en byggnad.".to_string());
            }
        }
        let n_int = scratch.skarm_intervall.len();
        if n_int > 1 {
            for i in 1..n_int {
                let prev_xb = scratch.skarm_intervall[i - 1].xb;
                let glapp = scratch.skarm_intervall[i].xa - prev_xb;
                if glapp < -3.0 * self.skarm_dx_m {
                    return Err(
                        "Snitt gar genom byggnader som overlappar varandra; ratta byggnadsdata."
                            .to_string(),
                    );
                }
                if glapp < 3.0 * self.skarm_dx_m {
                    scratch.skarm_intervall[i].fog_v = true;
                    scratch.skarm_intervall[i].xa = prev_xb;
                    scratch.skarm_intervall[i - 1].fog_h = true;
                    if scratch.skarm_intervall[i].xb - scratch.skarm_intervall[i].xa
                        < MIN_SKARMBREDD_M
                    {
                        return Err(
                            "Ett byggnadsintervall forsvann vid hopfogning; ratta byggnadsdata."
                                .to_string(),
                        );
                    }
                }
            }
        }
        for iv in &mut scratch.skarm_intervall {
            iv.d = self.skarm_dx_m.min((iv.xb - iv.xa) / 3.0);
        }
        Ok(())
    }

    /// Bygg terrangprofil i `ut_prof` utifran redan samlade `scratch.skarm_intervall`.
    pub(crate) fn bygg_profil_fran_intervall_in_buf(
        &self,
        benen: &[Ben],
        h0_rel_m: f64,
        h1_rel_m: f64,
        forenkla_tc: bool,
        okant_hit: &AtomicBool,
        scratch: &mut ScenScratch,
        ut_prof: &mut TerrangprofilData,
    ) -> Result<(), String> {
        let n_int = scratch.skarm_intervall.len();

        // Exakt snabbvag for helt plan, uniform mark utan byggnader nar TC-101327 skulle forenkla till 2 punkter.
        if forenkla_tc && n_int == 0 {
            if let (Some(z_const), Some((sig, rah))) =
                (self.terrang_ar_konstant, self.uniform_mark_params)
            {
                let n_ben = benen.len();
                let mut total_pts = 1usize;
                for ben in benen {
                    total_pts += (ben.langd / self.steg_m).ceil().max(1.0) as usize;
                }
                if total_pts > 12 && n_ben >= 1 {
                    let total_langd: f64 = benen.iter().map(|b| b.langd).sum();
                    ut_prof.x_m.clear();
                    ut_prof.z_m.clear();
                    ut_prof.flodesresistivitet_knsm4.clear();
                    ut_prof.rahet_m.clear();
                    ut_prof.x_m.push(0.0);
                    ut_prof.x_m.push(total_langd);
                    ut_prof.z_m.push(z_const);
                    ut_prof.z_m.push(z_const);
                    ut_prof.flodesresistivitet_knsm4.push(sig);
                    ut_prof.rahet_m.push(rah);
                    ut_prof.kalla_hojd_m = h0_rel_m;
                    ut_prof.mottagare_hojd_m = h1_rel_m;
                    return Ok(());
                }
            }
        }

        // Skapa jamnt fordelade markprov langs alla ben och gallra de som ligger strikt i (xa - dx, xb + dx)
        scratch.punkter.clear();
        let mut iv_idx = 0usize;
        let n_ben = benen.len();
        for (leg_idx, ben) in benen.iter().enumerate() {
            let n_steg = (ben.langd / self.steg_m).ceil().max(1.0) as usize;
            let j_start = if leg_idx == 0 { 0 } else { 1 };
            for j in j_start..=n_steg {
                let f = j as f64 / n_steg as f64;
                let sx = if j == n_steg {
                    ben.offset_x + ben.langd
                } else {
                    ben.offset_x + f * ben.langd
                };
                let ande = (leg_idx == 0 && j == 0) || (leg_idx + 1 == n_ben && j == n_steg);
                while iv_idx < n_int && sx >= scratch.skarm_intervall[iv_idx].xb + self.skarm_dx_m
                {
                    iv_idx += 1;
                }
                let gallrad = !ande
                    && iv_idx < n_int
                    && sx > scratch.skarm_intervall[iv_idx].xa - self.skarm_dx_m;
                if !gallrad {
                    let se = ben.e0 + f * ben.de;
                    let sn = ben.n0 + f * ben.dn;
                    let z = self.markhojd_m(se, sn);
                    scratch.punkter.push(Punkt {
                        x: sx,
                        z,
                        e: se,
                        n: sn,
                        tagg: Tagg::Terrang,
                    });
                }
            }
        }

        // Lagg till byggnadskanter enligt profil.py:289-295
        for iv in &scratch.skarm_intervall {
            let ben = &benen[iv.leg_idx];
            if !iv.fog_v {
                let fa = (iv.xa - ben.offset_x) / ben.langd;
                let ea = ben.e0 + fa * ben.de;
                let na = ben.n0 + fa * ben.dn;
                let za = self.markhojd_m(ea, na);
                scratch.punkter.push(Punkt {
                    x: iv.xa,
                    z: za,
                    e: ea,
                    n: na,
                    tagg: Tagg::VaggfotIn,
                });
                let fad = (iv.xa + iv.d - ben.offset_x) / ben.langd;
                scratch.punkter.push(Punkt {
                    x: iv.xa + iv.d,
                    z: iv.tak_z,
                    e: ben.e0 + fad * ben.de,
                    n: ben.n0 + fad * ben.dn,
                    tagg: Tagg::Tak,
                });
            } else {
                let fa = (iv.xa - ben.offset_x) / ben.langd;
                scratch.punkter.push(Punkt {
                    x: iv.xa,
                    z: iv.tak_z,
                    e: ben.e0 + fa * ben.de,
                    n: ben.n0 + fa * ben.dn,
                    tagg: Tagg::Tak,
                });
            }
            let fbd = (iv.xb - iv.d - ben.offset_x) / ben.langd;
            scratch.punkter.push(Punkt {
                x: iv.xb - iv.d,
                z: iv.tak_z,
                e: ben.e0 + fbd * ben.de,
                n: ben.n0 + fbd * ben.dn,
                tagg: Tagg::Tak,
            });
            if !iv.fog_h {
                let fb = (iv.xb - ben.offset_x) / ben.langd;
                let eb = ben.e0 + fb * ben.de;
                let nb = ben.n0 + fb * ben.dn;
                let zb = self.markhojd_m(eb, nb);
                scratch.punkter.push(Punkt {
                    x: iv.xb,
                    z: zb,
                    e: eb,
                    n: nb,
                    tagg: Tagg::VaggfotUt,
                });
            }
        }

        scratch.punkter.sort_by(|a, b| a.x.total_cmp(&b.x));

        let n_pts = scratch.punkter.len();
        if n_pts < 2 {
            return Err("Profilen fick farre an 2 punkter".to_string());
        }

        ut_prof.x_m.clear();
        ut_prof.z_m.clear();
        ut_prof.flodesresistivitet_knsm4.clear();
        ut_prof.rahet_m.clear();

        let mut prev_x = -1.0_f64;
        for (idx, p) in scratch.punkter.iter().enumerate() {
            if idx > 0 && !(p.x > prev_x) {
                return Err(
                    "Snitt gav en profil dar x inte ar strikt vaxande (urartad byggnadsgeometri)."
                        .to_string(),
                );
            }
            prev_x = p.x;
            ut_prof.x_m.push(p.x);
            ut_prof.z_m.push(p.z);
        }

        let n_seg = n_pts - 1;
        for i in 0..n_seg {
            let tagg = scratch.punkter[i].tagg;
            if tagg == Tagg::VaggfotIn || tagg == Tagg::Tak {
                ut_prof.flodesresistivitet_knsm4.push(self.byggnad_sigma);
                ut_prof.rahet_m.push(self.byggnad_rahet);
            } else {
                let me = 0.5 * (scratch.punkter[i].e + scratch.punkter[i + 1].e);
                let mn = 0.5 * (scratch.punkter[i].n + scratch.punkter[i + 1].n);
                let (s, r) = self.markparametrar_vid(me, mn, okant_hit)?;
                ut_prof.flodesresistivitet_knsm4.push(s);
                ut_prof.rahet_m.push(r);
            }
        }
        ut_prof.kalla_hojd_m = h0_rel_m;
        ut_prof.mottagare_hojd_m = h1_rel_m;
        Ok(())
    }

    /// Sampla polylinje-terrangprofil (1 eller 2 ben) i `ut_prof` utan heap-allokeringar.
    /// Speglar `src/buller/scen/profil.py::profiler_langs_polylinjer` exakt.
    fn bygg_polylinje_profil_in_buf(
        &self,
        benen: &[Ben],
        h0_rel_m: f64,
        h1_rel_m: f64,
        okant_hit: &AtomicBool,
        scratch: &mut ScenScratch,
        ut_prof: &mut TerrangprofilData,
    ) -> Result<(), String> {
        self.samla_skarm_intervall_in_buf(benen, scratch)?;
        self.bygg_profil_fran_intervall_in_buf(
            benen, h0_rel_m, h1_rel_m, false, okant_hit, scratch, ut_prof,
        )
    }

    /// Sampla rak terrangprofil mellan (e0, n0) och (e1, n1) i befintlig buffert (zero-alloc).
    pub fn bygg_rak_profil_in_buf(
        &self,
        e0: f64,
        n0: f64,
        h0_rel_m: f64,
        e1: f64,
        n1: f64,
        h1_rel_m: f64,
        okant_hit: &AtomicBool,
        scratch: &mut ScenScratch,
        ut_prof: &mut TerrangprofilData,
    ) -> Result<(), String> {
        let de = e1 - e0;
        let dn = n1 - n0;
        let langd = fast_hypot(de, dn);
        if langd < MIN_BENLANGD_M {
            return Err("Kalla och mottagare ar narmare an minsta benlangd (0.001 m)".to_string());
        }
        let ben = [Ben {
            e0,
            n0,
            de,
            dn,
            langd,
            offset_x: 0.0,
        }];
        self.bygg_polylinje_profil_in_buf(&ben, h0_rel_m, h1_rel_m, okant_hit, scratch, ut_prof)
    }

    /// Sampla rak terrangprofil (allokerande bekvamlighetsmetod for tester).
    #[allow(dead_code)]
    pub fn bygg_rak_profil(
        &self,
        e0: f64,
        n0: f64,
        h0_rel_m: f64,
        e1: f64,
        n1: f64,
        h1_rel_m: f64,
        okant_hit: &AtomicBool,
    ) -> Result<TerrangprofilData, String> {
        let mut scratch = ScenScratch::ny(self.byggnader.len());
        let mut prof = TerrangprofilData {
            x_m: Vec::new(),
            z_m: Vec::new(),
            flodesresistivitet_knsm4: Vec::new(),
            rahet_m: Vec::new(),
            kalla_hojd_m: h0_rel_m,
            mottagare_hojd_m: h1_rel_m,
        };
        self.bygg_rak_profil_in_buf(
            e0,
            n0,
            h0_rel_m,
            e1,
            n1,
            h1_rel_m,
            okant_hit,
            &mut scratch,
            &mut prof,
        )?;
        Ok(prof)
    }

    /// Kontrollera 2D-villkor 2, 3 och 5 for reflex i `refl` utan hojdvillkor 4.
    /// Returnerar `(pe, pn, d1, d2)` vid traff.
    #[inline]
    pub fn kalla_traffar_reflex_2d(
        &self,
        ke: f64,
        kn: f64,
        me: f64,
        mn: f64,
        refl: &ReflexKandidat,
        maxradie_m: f64,
    ) -> Option<(f64, f64, f64, f64)> {
        let de = refl.spegel_e - ke;
        let dn = refl.spegel_n - kn;
        if de * de + dn * dn > maxradie_m * maxradie_m {
            return None;
        }
        let avst_k = (ke - refl.v_e0) * refl.normal_e + (kn - refl.v_n0) * refl.normal_n;
        if avst_k <= 1e-6 {
            return None;
        }
        let c_a = refl.ax * dn - refl.ay * de;
        let c_b = de * refl.by - dn * refl.bx;
        let denom = c_a + c_b;
        if denom.abs() < 1e-12 {
            return None;
        }
        let tol = 1e-8 * denom.abs();
        if denom > 0.0 {
            if c_a < -tol || c_b < -tol {
                return None;
            }
        } else if c_a > tol || c_b > tol {
            return None;
        }
        let u = c_a / denom;
        if !(-1e-9..=1.0 + 1e-9).contains(&u) {
            return None;
        }
        let qpx = refl.v_e0 - ke;
        let qpy = refl.v_n0 - kn;
        let t = (qpx * (refl.v_n1 - refl.v_n0) - qpy * (refl.v_e1 - refl.v_e0)) / denom;
        if !(-1e-9..=1.0 + 1e-9).contains(&t) {
            return None;
        }
        let t_p = t.clamp(0.0, 1.0);
        let pe = ke + t_p * de;
        let pn = kn + t_p * dn;

        if refl.har_grannbyggnad {
            let test_e = pe + self.fasadmarginal_m * refl.normal_e;
            let test_n = pn + self.fasadmarginal_m * refl.normal_n;
            if self.punkt_i_nagon_byggnad_strikt(test_e, test_n) {
                return None;
            }
        }

        let d1 = fast_hypot(pe - ke, pn - kn);
        let d2 = fast_hypot(me - pe, mn - pn);
        Some((pe, pn, d1, d2))
    }

    /// Kontrollera om en kalla (ke, kn) uppfyller villkor 2-5 i `reflex.py` och returnera reflexpunkten P.
    #[allow(dead_code)]
    #[inline]
    pub fn kalla_traffar_reflex_punkt(
        &self,
        ke: f64,
        kn: f64,
        zk_abs: f64,
        me: f64,
        mn: f64,
        zm_abs: f64,
        refl: &ReflexKandidat,
        maxradie_m: f64,
    ) -> Option<(f64, f64)> {
        let (pe, pn, d1, d2) = self.kalla_traffar_reflex_2d(ke, kn, me, mn, refl, maxradie_m)?;
        let z_refl_abs = zk_abs + (zm_abs - zk_abs) * (d1 / (d1 + d2));
        if !(refl.tak_rh2000_m > z_refl_abs) {
            return None;
        }
        Some((pe, pn))
    }

    /// Sampla uppvikt (unfolded) 1:a ordningens reflexprofil K -> P -> M i `scratch.prof_buf`.
    #[allow(dead_code)]
    pub fn bygg_reflex_profil_med_punkt_in_buf(
        &self,
        ke: f64,
        kn: f64,
        kh_rel: f64,
        pe: f64,
        pn: f64,
        me: f64,
        mn: f64,
        mh_rel: f64,
        okant_hit: &AtomicBool,
        scratch: &mut ScenScratch,
    ) -> Result<(), String> {
        let de1 = pe - ke;
        let dn1 = pn - kn;
        let d1 = fast_hypot(de1, dn1);
        let de2 = me - pe;
        let dn2 = mn - pn;
        let d2 = fast_hypot(de2, dn2);
        if d1 < MIN_BENLANGD_M || d2 < MIN_BENLANGD_M {
            return Err("Reflexben ar kortare an minsta langd".to_string());
        }
        let benen = [
            Ben {
                e0: ke,
                n0: kn,
                de: de1,
                dn: dn1,
                langd: d1,
                offset_x: 0.0,
            },
            Ben {
                e0: pe,
                n0: pn,
                de: de2,
                dn: dn2,
                langd: d2,
                offset_x: d1,
            },
        ];
        let mut prof = std::mem::replace(
            &mut scratch.prof_buf,
            TerrangprofilData {
                x_m: Vec::new(),
                z_m: Vec::new(),
                flodesresistivitet_knsm4: Vec::new(),
                rahet_m: Vec::new(),
                kalla_hojd_m: 0.0,
                mottagare_hojd_m: 0.0,
            },
        );
        let res = self.bygg_polylinje_profil_in_buf(
            &benen,
            kh_rel,
            mh_rel,
            okant_hit,
            scratch,
            &mut prof,
        );
        scratch.prof_buf = prof;
        res
    }

    /// Forberakna vaggkandidater for en mottagare inom maxradie_m (villkor 1-3 + valfri kallrot-AABB).
    pub fn reflex_kandidater_for_mottagare_med_rot(
        &self,
        m_e: f64,
        m_n: f64,
        m_byggnad_idx: Option<usize>,
        maxradie_m: f64,
        k_rot: Option<(f64, f64, f64, f64, f64)>, // (min_e, max_e, min_n, max_n, min_z_abs)
        col_min_zm_abs: Option<f64>,
        scratch: &mut ScenScratch,
        out: &mut Vec<ReflexKandidat>,
    ) {
        out.clear();
        if self.vaggar.is_empty() {
            return;
        }
        let gen = scratch.nasta_gen();
        self.byggnad_kandidater_for_aabb(
            m_e - maxradie_m,
            m_e + maxradie_m,
            m_n - maxradie_m,
            m_n + maxradie_m,
            &mut scratch.kand,
            &mut scratch.stempel,
            gen,
        );
        for &b_idx in &scratch.kand {
            // Villkor 1: egen fasad
            if !self.egen_fasad_reflex && m_byggnad_idx == Some(b_idx) {
                continue;
            }
            let b = &self.byggnader[b_idx];
            if let (Some((_, _, _, _, k_min_z)), Some(zm_min)) = (k_rot, col_min_zm_abs) {
                if !(b.tak_rh2000_m > k_min_z.min(zm_min)) {
                    continue;
                }
            }
            for v_idx in b.vagg_start..b.vagg_slut {
                let v = &self.vaggar[v_idx];
                // Villkor 2: mottagaren pa vaggens framsida
                let avst_r = (m_e - v.e0) * v.normal_e + (m_n - v.n0) * v.normal_n;
                if avst_r <= 1e-6 || avst_r > maxradie_m {
                    continue;
                }
                // Villkor 3: minsta avstand till vaggsegment <= maxradie_m
                let t_proj = (((m_e - v.e0) * v.dir_e + (m_n - v.n0) * v.dir_n) / v.langd_m)
                    .clamp(0.0, 1.0);
                let cx = v.e0 + t_proj * (v.e1 - v.e0);
                let cy = v.n0 + t_proj * (v.n1 - v.n0);
                let dxm = m_e - cx;
                let dym = m_n - cy;
                if dxm * dxm + dym * dym > maxradie_m * maxradie_m {
                    continue;
                }
                let spegel_e = m_e - 2.0 * avst_r * v.normal_e;
                let spegel_n = m_n - 2.0 * avst_r * v.normal_n;
                if let Some((k_min_e, k_max_e, k_min_n, k_max_n, _)) = k_rot {
                    if punkt_aabb_avstand_m(spegel_e, spegel_n, k_min_e, k_max_e, k_min_n, k_max_n)
                        > maxradie_m
                    {
                        continue;
                    }
                    let max_avst_k = ((if v.normal_e >= 0.0 { k_max_e } else { k_min_e }) - v.e0)
                        * v.normal_e
                        + ((if v.normal_n >= 0.0 { k_max_n } else { k_min_n }) - v.n0)
                            * v.normal_n;
                    if max_avst_k <= 1e-6 {
                        continue;
                    }
                    if !stralkil_traffar_aabb(
                        spegel_e, spegel_n, v.e0, v.n0, v.e1, v.n1, k_min_e, k_max_e, k_min_n,
                        k_max_n,
                    ) {
                        continue;
                    }
                }
                out.push(ReflexKandidat {
                    vagg_idx: v_idx,
                    spegel_e,
                    spegel_n,
                    reflektionsforlust_db: v.reflektionsforlust_db,
                    tak_rh2000_m: v.tak_rh2000_m,
                    v_e0: v.e0,
                    v_n0: v.n0,
                    v_e1: v.e1,
                    v_n1: v.n1,
                    normal_e: v.normal_e,
                    normal_n: v.normal_n,
                    ax: v.e0 - spegel_e,
                    ay: v.n0 - spegel_n,
                    bx: v.e1 - spegel_e,
                    by: v.n1 - spegel_n,
                    har_grannbyggnad: v.har_grannbyggnad,
                });
            }
        }
    }

    /// Forberakna vaggkandidater for en mottagare inom maxradie_m (villkor 1-3 i reflex.py).
    #[allow(dead_code)]
    pub fn reflex_kandidater_for_mottagare(
        &self,
        m_e: f64,
        m_n: f64,
        m_byggnad_idx: Option<usize>,
        maxradie_m: f64,
        scratch: &mut ScenScratch,
        out: &mut Vec<ReflexKandidat>,
    ) {
        self.reflex_kandidater_for_mottagare_med_rot(
            m_e,
            m_n,
            m_byggnad_idx,
            maxradie_m,
            None,
            None,
            scratch,
            out,
        );
    }

    /// Konservativ ovre grans for antal reflexkandidater som kan na nagon kalla i en AABB.
    #[allow(dead_code)]
    pub fn max_reflexer_i_aabb(
        &self,
        kandidater: &[ReflexKandidat],
        min_e: f64,
        max_e: f64,
        min_n: f64,
        max_n: f64,
        maxradie_m: f64,
    ) -> usize {
        let mut antal = 0usize;
        for r in kandidater {
            if punkt_aabb_avstand_m(r.spegel_e, r.spegel_n, min_e, max_e, min_n, max_n) > maxradie_m
            {
                continue;
            }
            let v = &self.vaggar[r.vagg_idx];
            let max_avst_k = ((if v.normal_e >= 0.0 { max_e } else { min_e }) - v.e0) * v.normal_e
                + ((if v.normal_n >= 0.0 { max_n } else { min_n }) - v.n0) * v.normal_n;
            if max_avst_k <= 1e-6 {
                continue;
            }
            if stralkil_traffar_aabb(
                r.spegel_e,
                r.spegel_n,
                v.e0,
                v.n0,
                v.e1,
                v.n1,
                min_e,
                max_e,
                min_n,
                max_n,
            ) {
                antal += 1;
            }
        }
        antal
    }
}

#[inline]
fn fast_hypot(a: f64, b: f64) -> f64 {
    if a.abs().max(b.abs()) < 1e100 {
        (a * a + b * b).sqrt()
    } else {
        a.hypot(b)
    }
}

#[inline]
pub fn punkt_aabb_avstand_m(
    px: f64,
    py: f64,
    min_x: f64,
    max_x: f64,
    min_y: f64,
    max_y: f64,
) -> f64 {
    let dx = if px < min_x {
        min_x - px
    } else if px > max_x {
        px - max_x
    } else {
        0.0
    };
    let dy = if py < min_y {
        min_y - py
    } else if py > max_y {
        py - max_y
    } else {
        0.0
    };
    fast_hypot(dx, dy)
}

#[inline]
fn segment_skarer_aabb(
    e0: f64,
    n0: f64,
    e1: f64,
    n1: f64,
    min_e: f64,
    max_e: f64,
    min_n: f64,
    max_n: f64,
) -> bool {
    let min_e = min_e - EPS;
    let max_e = max_e + EPS;
    let min_n = min_n - EPS;
    let max_n = max_n + EPS;
    let de = e1 - e0;
    let dn = n1 - n0;
    let (mut t_min, mut t_max) = (0.0_f64, 1.0_f64);
    if de.abs() < 1e-18 {
        if e0 < min_e || e0 > max_e {
            return false;
        }
    } else {
        let inv = 1.0 / de;
        let mut t1 = (min_e - e0) * inv;
        let mut t2 = (max_e - e0) * inv;
        if t1 > t2 {
            std::mem::swap(&mut t1, &mut t2);
        }
        t_min = t_min.max(t1);
        t_max = t_max.min(t2);
        if t_min > t_max {
            return false;
        }
    }
    if dn.abs() < 1e-18 {
        if n0 < min_n || n0 > max_n {
            return false;
        }
    } else {
        let inv = 1.0 / dn;
        let mut t1 = (min_n - n0) * inv;
        let mut t2 = (max_n - n0) * inv;
        if t1 > t2 {
            std::mem::swap(&mut t1, &mut t2);
        }
        t_min = t_min.max(t1);
        t_max = t_max.min(t2);
        if t_min > t_max {
            return false;
        }
    }
    true
}

#[inline]
fn segment_segment_skarning(
    ax: f64,
    ay: f64,
    bx: f64,
    by: f64,
    cx: f64,
    cy: f64,
    dx: f64,
    dy: f64,
) -> Option<(f64, f64)> {
    let r_x = bx - ax;
    let r_y = by - ay;
    let s_x = dx - cx;
    let s_y = dy - cy;
    let denom = r_x * s_y - r_y * s_x;
    if denom.abs() < 1e-12 {
        return None;
    }
    let qpx = cx - ax;
    let qpy = cy - ay;
    let t = (qpx * s_y - qpy * s_x) / denom;
    let u = (qpx * r_y - qpy * r_x) / denom;
    if (-1e-9..=1.0 + 1e-9).contains(&t) && (-1e-9..=1.0 + 1e-9).contains(&u) {
        Some((t.clamp(0.0, 1.0), u.clamp(0.0, 1.0)))
    } else {
        None
    }
}

/// Punkt-i-polygon inklusive rand (speglar sluten `shapely.intersection` / `covers`).
#[inline]
pub fn punkt_i_polygon_eller_rand(px: f64, py: f64, poly_e: &[f64], poly_n: &[f64]) -> bool {
    let n = poly_e.len();
    let mut inuti = false;
    let mut j = n - 1;
    for i in 0..n {
        let ei = poly_e[i];
        let ni = poly_n[i];
        let ej = poly_e[j];
        let nj = poly_n[j];
        // Kontrollera om punkten ligger pa kantsegmentet (ej, nj) -> (ei, ni)
        let de = ei - ej;
        let dn = ni - nj;
        let d2 = de * de + dn * dn;
        if d2 > 0.0 {
            let t = (((px - ej) * de + (py - nj) * dn) / d2).clamp(0.0, 1.0);
            let cx = ej + t * de;
            let cy = nj + t * dn;
            if (px - cx).powi(2) + (py - cy).powi(2) <= 1e-20 {
                return true;
            }
        }
        if ((ni > py) != (nj > py))
            && (px < (ej - ei) * (py - ni) / ((nj - ni) + 1e-30) + ei)
        {
            inuti = !inuti;
        }
        j = i;
    }
    inuti
}

/// Strikt punkt-i-polygon (speglar `shapely.within`, exkluderar punkter pa randen).
#[inline]
pub fn punkt_i_polygon_strikt(px: f64, py: f64, poly_e: &[f64], poly_n: &[f64]) -> bool {
    let n = poly_e.len();
    let mut inuti = false;
    let mut j = n - 1;
    for i in 0..n {
        let ei = poly_e[i];
        let ni = poly_n[i];
        let ej = poly_e[j];
        let nj = poly_n[j];
        // Kontrollera om punkten ligger pa kantsegmentet (ej, nj) -> (ei, ni)
        let de = ei - ej;
        let dn = ni - nj;
        let d2 = de * de + dn * dn;
        if d2 > 0.0 {
            let t = (((px - ej) * de + (py - nj) * dn) / d2).clamp(0.0, 1.0);
            let cx = ej + t * de;
            let cy = nj + t * dn;
            if (px - cx).powi(2) + (py - cy).powi(2) <= 1e-20 {
                return false;
            }
        }
        if ((ni > py) != (nj > py))
            && (px < (ej - ei) * (py - ni) / ((nj - ni) + 1e-30) + ei)
        {
            inuti = !inuti;
        }
        j = i;
    }
    inuti
}

#[inline]
pub(crate) fn stralkil_traffar_aabb(
    rx: f64,
    ry: f64,
    v0x: f64,
    v0y: f64,
    v1x: f64,
    v1y: f64,
    min_x: f64,
    max_x: f64,
    min_y: f64,
    max_y: f64,
) -> bool {
    let a_x = v0x - rx;
    let a_y = v0y - ry;
    let b_x = v1x - rx;
    let b_y = v1y - ry;
    let orient = a_x * b_y - a_y * b_x;
    if orient.abs() < 1e-12 {
        return false;
    }
    let sgn = if orient > 0.0 { 1.0 } else { -1.0 };
    let horns = [
        (min_x - rx, min_y - ry),
        (max_x - rx, min_y - ry),
        (min_x - rx, max_y - ry),
        (max_x - rx, max_y - ry),
    ];
    let mut ok_a = false;
    let mut ok_b = false;
    let mut alla_pa_samma_sida = false;
    for &(qx, qy) in &horns {
        let ca = sgn * (a_x * qy - a_y * qx);
        let cb = sgn * (qx * b_y - qy * b_x);
        if ca >= -1e-6 {
            ok_a = true;
        }
        if cb >= -1e-6 {
            ok_b = true;
        }
        if ca >= -1e-6 && cb >= -1e-6 {
            alla_pa_samma_sida = true;
            break;
        }
    }
    if alla_pa_samma_sida {
        return true;
    }
    ok_a && ok_b
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::akustik::ANTAL_BAND;
    use crate::binar_io::{ByggnadData as BinarByggnadData, Mode2Indata, Vader};

    fn test_scen_index(byggnader: Vec<BinarByggnadData>) -> ScenIndex {
        let mut sigma_lut = [f64::NAN; 256];
        let mut rahet_lut = [f64::NAN; 256];
        sigma_lut[2] = 200.0;
        rahet_lut[2] = 0.05;
        let indata = Mode2Indata {
            egen_fasad_reflex: false,
            has_okand_klass: true,
            forenkla_tc_101327: true,
            tillat_baslinje_reserv: true,
            vader: Vader {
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
            },
            a_vagning_db: [0.0; ANTAL_BAND],
            maxradie_m: 500.0,
            steg_m: 5.0,
            skarm_dx_m: 0.01,
            fasadmarginal_m: 0.05,
            felgrans_db: 0.0,
            ovre_grans_marginal_db: 15.0,
            reflexordning: 1,
            kontrollmottagare_antal: 0,
            lovstorlek: 4,
            e_min_m: 0.0,
            n_max_m: 1200.0,
            cell_m: 5.0,
            n_rad: 40,
            n_kol: 40,
            byggnad_sigma: 20000.0,
            byggnad_rahet: 0.0,
            okand_sigma: 200.0,
            okand_rahet: 0.05,
            sigma_lut,
            rahet_lut,
            terrang_rh2000_m: vec![10.0; 40 * 40],
            markslag: vec![2; 40 * 40],
            byggnader,
            k_e: vec![],
            k_n: vec![],
            k_h: vec![],
            lw_db: vec![],
            m_e: vec![],
            m_n: vec![],
            m_h: vec![],
            m_byggnad_idx: vec![],
        };
        ScenIndex::ny(&indata).expect("scen ok")
    }

    #[test]
    fn test_punkt_i_polygon_eller_rand_symmetrisk() {
        let pe = [60.0, 80.0, 80.0, 60.0];
        let pn = [1060.0, 1060.0, 1075.0, 1075.0];
        // Alla fyra kanter + mitt + horn ska ge true
        assert!(punkt_i_polygon_eller_rand(70.0, 1060.0, &pe, &pn)); // bottom
        assert!(punkt_i_polygon_eller_rand(70.0, 1075.0, &pe, &pn)); // top
        assert!(punkt_i_polygon_eller_rand(60.0, 1067.5, &pe, &pn)); // left
        assert!(punkt_i_polygon_eller_rand(80.0, 1067.5, &pe, &pn)); // right
        assert!(punkt_i_polygon_eller_rand(80.0, 1075.0, &pe, &pn)); // horn
        assert!(punkt_i_polygon_eller_rand(70.0, 1067.5, &pe, &pn)); // inuti
        assert!(!punkt_i_polygon_eller_rand(70.0, 1075.0 + 1e-6, &pe, &pn));

        // Roterad byggnad
        let re = [100.0, 110.0, 102.0, 92.0];
        let rn = [1060.0, 1066.0, 1080.0, 1074.0];
        assert!(punkt_i_polygon_eller_rand(105.0, 1063.0, &re, &rn));
        assert!(punkt_i_polygon_eller_rand(97.0, 1077.0, &re, &rn));
        assert!(!punkt_i_polygon_eller_rand(105.0, 1062.9, &re, &rn));
    }

    #[test]
    fn test_kollinear_vaggkant_skapar_skarm_pa_alla_kanter() {
        let b = BinarByggnadData {
            tak_rh2000_m: 18.0,
            reflektionsforlust_db: 1.0,
            poly_e: vec![60.0, 80.0, 80.0, 60.0],
            poly_n: vec![1060.0, 1060.0, 1075.0, 1075.0],
        };
        let scen = test_scen_index(vec![b]);
        let okant = AtomicBool::new(false);
        let mut scratch = ScenScratch::ny(1);
        let mut prof_bot = TerrangprofilData {
            x_m: vec![],
            z_m: vec![],
            flodesresistivitet_knsm4: vec![],
            rahet_m: vec![],
            kalla_hojd_m: 0.0,
            mottagare_hojd_m: 0.0,
        };
        let mut prof_top = prof_bot.clone();
        scen.bygg_rak_profil_in_buf(40.0, 1060.0, 0.5, 100.0, 1060.0, 2.0, &okant, &mut scratch, &mut prof_bot)
            .expect("bottom ok");
        scen.bygg_rak_profil_in_buf(40.0, 1075.0, 0.5, 100.0, 1075.0, 2.0, &okant, &mut scratch, &mut prof_top)
            .expect("top ok");
        assert_eq!(prof_bot.x_m, prof_top.x_m);
        assert_eq!(prof_bot.z_m, prof_top.z_m);
    }

    #[test]
    fn test_min_benlangd_avvisas_rak_och_reflex() {
        let scen = test_scen_index(vec![]);
        let okant = AtomicBool::new(false);
        let mut scratch = ScenScratch::ny(0);
        let mut prof = TerrangprofilData {
            x_m: vec![],
            z_m: vec![],
            flodesresistivitet_knsm4: vec![],
            rahet_m: vec![],
            kalla_hojd_m: 0.0,
            mottagare_hojd_m: 0.0,
        };
        assert!(scen
            .bygg_rak_profil_in_buf(50.0, 1075.0, 0.5, 50.0 + 5e-4, 1075.0, 2.0, &okant, &mut scratch, &mut prof)
            .is_err());
        assert!(scen
            .bygg_rak_profil_in_buf(50.0, 1075.0, 0.5, 50.0 + 1.5e-3, 1075.0, 2.0, &okant, &mut scratch, &mut prof)
            .is_ok());
        assert!(scen
            .bygg_reflex_profil_med_punkt_in_buf(50.0, 1075.0, 0.5, 50.0 + 5e-4, 1075.0, 60.0, 1075.0, 2.0, &okant, &mut scratch)
            .is_err());
        assert!(scen
            .bygg_reflex_profil_med_punkt_in_buf(50.0, 1075.0, 0.5, 60.0, 1075.0, 60.0 + 5e-4, 1075.0, 2.0, &okant, &mut scratch)
            .is_err());
    }

    #[test]
    fn test_mode2_avvisar_submillimeter_reflexben() {
        let gor_indata = |ke: f64, kn: f64, me: f64, mn: f64| -> Mode2Indata {
            let mut sigma_lut = [f64::NAN; 256];
            let mut rahet_lut = [f64::NAN; 256];
            sigma_lut[2] = 200.0;
            rahet_lut[2] = 0.05;
            Mode2Indata {
                egen_fasad_reflex: false,
                has_okand_klass: true,
                forenkla_tc_101327: true,
                tillat_baslinje_reserv: true,
                vader: Vader {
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
                },
                a_vagning_db: [0.0; ANTAL_BAND],
                maxradie_m: 500.0,
                steg_m: 5.0,
                skarm_dx_m: 0.01,
                fasadmarginal_m: 0.05,
                felgrans_db: 0.0,
                ovre_grans_marginal_db: 15.0,
                reflexordning: 1,
                kontrollmottagare_antal: 0,
                lovstorlek: 4,
                e_min_m: 0.0,
                n_max_m: 1200.0,
                cell_m: 5.0,
                n_rad: 40,
                n_kol: 40,
                byggnad_sigma: 20000.0,
                byggnad_rahet: 0.0,
                okand_sigma: 200.0,
                okand_rahet: 0.05,
                sigma_lut,
                rahet_lut,
                terrang_rh2000_m: vec![10.0; 40 * 40],
                markslag: vec![2; 40 * 40],
                byggnader: vec![BinarByggnadData {
                    tak_rh2000_m: 18.0,
                    reflektionsforlust_db: 1.0,
                    poly_e: vec![20.0, 30.0, 30.0, 20.0],
                    poly_n: vec![1030.0, 1030.0, 1040.0, 1040.0],
                }],
                k_e: vec![ke],
                k_n: vec![kn],
                k_h: vec![0.5],
                lw_db: vec![90.0; ANTAL_BAND],
                m_e: vec![me],
                m_n: vec![mn],
                m_h: vec![2.0],
                m_byggnad_idx: vec![-1],
            }
        };

        // d1 = 5e-4 m (kalla nara spegelvagg) och d2 = 5e-4 m (mottagare nara spegelvagg)
        assert!(crate::klustring::kor_mode2(&gor_indata(25.0, 1030.0 - 5e-4, 25.0, 1020.0)).is_err());
        assert!(crate::klustring::kor_mode2(&gor_indata(25.0, 1020.0, 25.0, 1030.0 - 5e-4)).is_err());
        assert!(crate::klustring::kor_mode2(&gor_indata(25.0, 1020.0, 25.0, 1030.0 - 2e-6)).is_err());
        // Precis over 1 mm ska passera
        let ok_res = crate::klustring::kor_mode2(&gor_indata(25.0, 1030.0 - 1.001e-3, 25.0, 1020.0))
            .expect("1.001 mm reflexben ska godkannas");
        assert_eq!(ok_res.antal_beraknade_par, 2);
    }
}
