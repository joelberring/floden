// Copyright (C) Floden-projektet. Licens: GPL-3.0-or-later.
//! Binärt IPC-format `FLBK_V01` (little-endian, overflow-skyddade längder och avslutande IEEE CRC-32).

use crate::akustik::ANTAL_BAND;
use std::fs::File;
use std::io::{BufWriter, Read, Write};
use std::path::Path;

pub const MAGIC: [u8; 8] = *b"FLBK_V01";
pub const FORMAT_VERSION: u32 = 1;
pub const MODE_P2P_BATCH: u8 = 1;
pub const MODE_SCEN_KLUSTER: u8 = 2;

const HEADER_BYTES: usize = 16;

const CRC32_TABELL_8: [[u32; 256]; 8] = {
    let mut tab = [[0u32; 256]; 8];
    let mut i = 0u32;
    while i < 256 {
        let mut c = i;
        let mut k = 0;
        while k < 8 {
            if c & 1 != 0 {
                c = 0xEDB8_8320 ^ (c >> 1);
            } else {
                c >>= 1;
            }
            k += 1;
        }
        tab[0][i as usize] = c;
        i += 1;
    }
    let mut t = 1usize;
    while t < 8 {
        let mut idx = 0usize;
        while idx < 256 {
            let prev = tab[t - 1][idx];
            tab[t][idx] = (prev >> 8) ^ tab[0][(prev & 0xFF) as usize];
            idx += 1;
        }
        t += 1;
    }
    tab
};

/// Beräknar eller uppdaterar IEEE CRC-32 (kompatibel med Pythons `zlib.crc32`) via Slice-by-8.
pub fn crc32_uppdatera(mut crc: u32, data: &[u8]) -> u32 {
    crc = !crc;
    let mut iter = data.chunks_exact(8);
    for chunk in &mut iter {
        let lo = crc ^ u32::from_le_bytes([chunk[0], chunk[1], chunk[2], chunk[3]]);
        let hi = u32::from_le_bytes([chunk[4], chunk[5], chunk[6], chunk[7]]);
        crc = CRC32_TABELL_8[7][(lo & 0xFF) as usize]
            ^ CRC32_TABELL_8[6][((lo >> 8) & 0xFF) as usize]
            ^ CRC32_TABELL_8[5][((lo >> 16) & 0xFF) as usize]
            ^ CRC32_TABELL_8[4][((lo >> 24) & 0xFF) as usize]
            ^ CRC32_TABELL_8[3][(hi & 0xFF) as usize]
            ^ CRC32_TABELL_8[2][((hi >> 8) & 0xFF) as usize]
            ^ CRC32_TABELL_8[1][((hi >> 16) & 0xFF) as usize]
            ^ CRC32_TABELL_8[0][((hi >> 24) & 0xFF) as usize];
    }
    for &b in iter.remainder() {
        let idx = ((crc ^ (b as u32)) & 0xFF) as usize;
        crc = CRC32_TABELL_8[0][idx] ^ (crc >> 8);
    }
    !crc
}

#[derive(Debug, Clone)]
pub struct Vader {
    pub temperatur_c: f64,
    pub relativ_fuktighet_procent: f64,
    pub lufttryck_kpa: f64,
    pub vind_m_s: f64,
    pub zu_m: f64,
    pub z0_m: f64,
    pub dt_dz_k_m: f64,
    pub std_vind_m_s: f64,
    pub std_dt_dz_k_m: f64,
    pub cv2: f64,
    pub ct2: f64,
    pub vikt: f64,
}

impl Vader {
    pub fn kontrollera_homogen(&self) -> Result<(), String> {
        let alla = [
            self.temperatur_c,
            self.relativ_fuktighet_procent,
            self.lufttryck_kpa,
            self.vind_m_s,
            self.zu_m,
            self.z0_m,
            self.dt_dz_k_m,
            self.std_vind_m_s,
            self.std_dt_dz_k_m,
            self.cv2,
            self.ct2,
            self.vikt,
        ];
        if !alla.iter().all(|v| v.is_finite()) {
            return Err("Vader innehåller icke-ändliga värden.".to_string());
        }
        if self.vind_m_s != 0.0 || self.dt_dz_k_m != 0.0 {
            return Err(
                "buller_karna stöder enbart homogen atmosfär (vind_m_s == 0 och dt_dz_k_m == 0)."
                    .to_string(),
            );
        }
        if self.std_vind_m_s != 0.0 || self.std_dt_dz_k_m != 0.0 {
            return Err(
                "buller_karna stöder inte fluktuerande refraktion (std_vind_m_s/std_dt_dz_k_m != 0)."
                    .to_string(),
            );
        }
        if self.z0_m <= 0.0 || self.zu_m <= 0.0 {
            return Err("Vader: z0_m och zu_m ska vara > 0.".to_string());
        }
        if self.cv2 < 0.0 || self.ct2 < 0.0 {
            return Err("Vader: cv2 och ct2 får inte vara negativa.".to_string());
        }
        if !(0.0..=100.0).contains(&self.relativ_fuktighet_procent) {
            return Err("Vader: relativ_fuktighet_procent ska ligga i [0, 100].".to_string());
        }
        if self.lufttryck_kpa <= 0.0 || self.temperatur_c <= -273.15 {
            return Err("Vader: lufttryck_kpa > 0 och temperatur_c > -273.15 krävs.".to_string());
        }
        Ok(())
    }
}

#[derive(Debug, Clone)]
pub struct TerrangprofilData {
    pub x_m: Vec<f64>,
    pub z_m: Vec<f64>,
    pub flodesresistivitet_knsm4: Vec<f64>,
    pub rahet_m: Vec<f64>,
    pub kalla_hojd_m: f64,
    pub mottagare_hojd_m: f64,
}

impl TerrangprofilData {
    pub fn validera(&self) -> Result<(), String> {
        let n = self.x_m.len();
        if n < 2 || self.z_m.len() != n {
            return Err("Terrangprofil kräver minst två punkter och lika långa x_m och z_m.".to_string());
        }
        if self.flodesresistivitet_knsm4.len() != n - 1 || self.rahet_m.len() != n - 1 {
            return Err("Markegenskaper ska anges per segment (n - 1 värden).".to_string());
        }
        if self.x_m[0] != 0.0 {
            return Err("x_m ska börja på 0.".to_string());
        }
        for i in 0..n - 1 {
            if !(self.x_m[i + 1] > self.x_m[i]) {
                return Err("x_m ska vara strikt växande.".to_string());
            }
        }
        if !self.kalla_hojd_m.is_finite()
            || !self.mottagare_hojd_m.is_finite()
            || self.kalla_hojd_m < 0.0
            || self.mottagare_hojd_m < 0.0
        {
            return Err("Höjd över mark får inte vara negativ eller icke-ändlig.".to_string());
        }
        if !self.z_m.iter().all(|v| v.is_finite()) {
            return Err("Terrangprofilen innehåller icke-ändliga höjder.".to_string());
        }
        Ok(())
    }
}

#[derive(Debug)]
pub struct ByggnadData {
    pub tak_rh2000_m: f64,
    pub reflektionsforlust_db: f64,
    pub poly_e: Vec<f64>,
    pub poly_n: Vec<f64>,
}

#[derive(Debug)]
pub struct Mode1Indata {
    pub forenkla_tc_101327: bool,
    pub tillat_baslinje_reserv: bool,
    pub vaderklasser: Vec<Vader>,
    pub profiler: Vec<TerrangprofilData>,
}

#[derive(Debug)]
pub struct Mode2Indata {
    pub egen_fasad_reflex: bool,
    pub has_okand_klass: bool,
    pub forenkla_tc_101327: bool,
    pub tillat_baslinje_reserv: bool,
    pub vader: Vader,
    pub a_vagning_db: [f64; ANTAL_BAND],
    pub maxradie_m: f64,
    pub steg_m: f64,
    pub skarm_dx_m: f64,
    pub fasadmarginal_m: f64,
    pub felgrans_db: f64,
    pub ovre_grans_marginal_db: f64,
    pub reflexordning: u32,
    pub kontrollmottagare_antal: u32,
    pub lovstorlek: u32,
    pub e_min_m: f64,
    pub n_max_m: f64,
    pub cell_m: f64,
    pub n_rad: usize,
    pub n_kol: usize,
    pub byggnad_sigma: f64,
    pub byggnad_rahet: f64,
    pub okand_sigma: f64,
    pub okand_rahet: f64,
    pub sigma_lut: [f64; 256],
    pub rahet_lut: [f64; 256],
    pub terrang_rh2000_m: Vec<f64>,
    pub markslag: Vec<u8>,
    pub byggnader: Vec<ByggnadData>,
    pub k_e: Vec<f64>,
    pub k_n: Vec<f64>,
    pub k_h: Vec<f64>,
    pub lw_db: Vec<f64>,
    pub m_e: Vec<f64>,
    pub m_n: Vec<f64>,
    pub m_h: Vec<f64>,
    pub m_byggnad_idx: Vec<i32>,
}

#[derive(Debug)]
pub enum FlbkIndata {
    Mode1(Mode1Indata),
    Mode2(Mode2Indata),
}

struct Lasare<'a> {
    data: &'a [u8],
    pos: usize,
}

impl<'a> Lasare<'a> {
    fn new(data: &'a [u8]) -> Self {
        Self { data, pos: 0 }
    }

    fn kvar(&self) -> usize {
        self.data.len() - self.pos
    }

    fn ta_bytes(&mut self, n: usize, vad: &str) -> Result<&'a [u8], String> {
        let slut = self
            .pos
            .checked_add(n)
            .ok_or_else(|| format!("Längdöverspill vid läsning av {vad}."))?;
        if slut > self.data.len() {
            return Err(format!(
                "Trunkerad indatafil vid {vad}: behövde {n} byte, {} kvar.",
                self.kvar()
            ));
        }
        let skiva = &self.data[self.pos..slut];
        self.pos = slut;
        Ok(skiva)
    }

    fn las_u8(&mut self, vad: &str) -> Result<u8, String> {
        Ok(self.ta_bytes(1, vad)?[0])
    }

    fn las_u32(&mut self, vad: &str) -> Result<u32, String> {
        let b = self.ta_bytes(4, vad)?;
        Ok(u32::from_le_bytes([b[0], b[1], b[2], b[3]]))
    }

    fn las_f64(&mut self, vad: &str) -> Result<f64, String> {
        let b = self.ta_bytes(8, vad)?;
        Ok(f64::from_le_bytes([
            b[0], b[1], b[2], b[3], b[4], b[5], b[6], b[7],
        ]))
    }

    fn las_f64_vec(&mut self, antal: usize, vad: &str) -> Result<Vec<f64>, String> {
        let n_bytes = antal
            .checked_mul(8)
            .ok_or_else(|| format!("Byte-längd för {vad} svämmade över."))?;
        let b = self.ta_bytes(n_bytes, vad)?;
        if antal == 0 {
            return Ok(Vec::new());
        }
        #[cfg(target_endian = "little")]
        {
            let mut ut = Vec::with_capacity(antal);
            // SAFETY: b has exactly antal * 8 bytes, f64 accepts all bit patterns, little-endian matches FLBK_V01.
            unsafe {
                std::ptr::copy_nonoverlapping(b.as_ptr(), ut.as_mut_ptr() as *mut u8, n_bytes);
                ut.set_len(antal);
            }
            Ok(ut)
        }
        #[cfg(not(target_endian = "little"))]
        {
            let mut ut = Vec::with_capacity(antal);
            for c in b.chunks_exact(8) {
                ut.push(f64::from_le_bytes([
                    c[0], c[1], c[2], c[3], c[4], c[5], c[6], c[7],
                ]));
            }
            Ok(ut)
        }
    }

    fn las_i32_vec(&mut self, antal: usize, vad: &str) -> Result<Vec<i32>, String> {
        let n_bytes = antal
            .checked_mul(4)
            .ok_or_else(|| format!("Byte-längd för {vad} svämmade över."))?;
        let b = self.ta_bytes(n_bytes, vad)?;
        if antal == 0 {
            return Ok(Vec::new());
        }
        #[cfg(target_endian = "little")]
        {
            let mut ut = Vec::with_capacity(antal);
            // SAFETY: b has exactly antal * 4 bytes, i32 accepts all bit patterns, little-endian matches FLBK_V01.
            unsafe {
                std::ptr::copy_nonoverlapping(b.as_ptr(), ut.as_mut_ptr() as *mut u8, n_bytes);
                ut.set_len(antal);
            }
            Ok(ut)
        }
        #[cfg(not(target_endian = "little"))]
        {
            let mut ut = Vec::with_capacity(antal);
            for c in b.chunks_exact(4) {
                ut.push(i32::from_le_bytes([c[0], c[1], c[2], c[3]]));
            }
            Ok(ut)
        }
    }

    fn las_vader(&mut self, vad: &str) -> Result<Vader, String> {
        Ok(Vader {
            temperatur_c: self.las_f64(vad)?,
            relativ_fuktighet_procent: self.las_f64(vad)?,
            lufttryck_kpa: self.las_f64(vad)?,
            vind_m_s: self.las_f64(vad)?,
            zu_m: self.las_f64(vad)?,
            z0_m: self.las_f64(vad)?,
            dt_dz_k_m: self.las_f64(vad)?,
            std_vind_m_s: self.las_f64(vad)?,
            std_dt_dz_k_m: self.las_f64(vad)?,
            cv2: self.las_f64(vad)?,
            ct2: self.las_f64(vad)?,
            vikt: self.las_f64(vad)?,
        })
    }
}

pub fn las_indata(sokvag: &Path) -> Result<FlbkIndata, String> {
    let mut fil = File::open(sokvag)
        .map_err(|e| format!("Kunde inte öppna indatafil {}: {e}", sokvag.display()))?;
    let mut bytes = Vec::new();
    fil.read_to_end(&mut bytes)
        .map_err(|e| format!("Kunde inte läsa indatafil {}: {e}", sokvag.display()))?;

    if bytes.len() < HEADER_BYTES + 4 {
        return Err(format!(
            "Indatafilen {} är trunkerad ({} byte < {} byte).",
            sokvag.display(),
            bytes.len(),
            HEADER_BYTES + 4
        ));
    }

    let body_len = bytes.len() - 4;
    let body = &bytes[..body_len];
    let trailer_crc = u32::from_le_bytes([
        bytes[body_len],
        bytes[body_len + 1],
        bytes[body_len + 2],
        bytes[body_len + 3],
    ]);
    let calc_crc = crc32_uppdatera(0, body);
    if calc_crc != trailer_crc {
        return Err(format!(
            "CRC-32-fel i indatafil: beräknade {calc_crc:#010x}, filen angav {trailer_crc:#010x}."
        ));
    }

    let mut r = Lasare::new(body);
    let magic = r.ta_bytes(8, "magic")?;
    if magic != MAGIC {
        return Err("Ogiltig magisk signatur i indatafil (förväntade FLBK_V01).".to_string());
    }
    let version = r.las_u32("version")?;
    if version != FORMAT_VERSION {
        return Err(format!(
            "Okänd formatversion {version} i indatafil (förväntade {FORMAT_VERSION})."
        ));
    }
    let mode = r.las_u8("mode")?;
    let flags = r.las_u8("flags")?;
    let _res = r.ta_bytes(2, "reserved")?;

    let resultat = match mode {
        MODE_P2P_BATCH => {
            let forenkla_tc_101327 = (flags & 1) != 0;
            let tillat_baslinje_reserv = (flags & 2) != 0;
            let n_prof = r.las_u32("n_prof")? as usize;
            let n_vader = r.las_u32("n_vader")? as usize;
            let mut vaderklasser = Vec::with_capacity(n_vader);
            for i in 0..n_vader {
                let v = r.las_vader("vader")?;
                v.kontrollera_homogen()
                    .map_err(|e| format!("Väderklass {i}: {e}"))?;
                vaderklasser.push(v);
            }
            let mut profiler = Vec::with_capacity(n_prof);
            for i in 0..n_prof {
                let n_pts = r.las_u32("n_pts")? as usize;
                if n_pts < 2 {
                    return Err(format!("Profil {i} har färre än 2 punkter ({n_pts})."));
                }
                let kalla_hojd_m = r.las_f64("kalla_hojd_m")?;
                let mottagare_hojd_m = r.las_f64("mottagare_hojd_m")?;
                let x_m = r.las_f64_vec(n_pts, "x_m")?;
                let z_m = r.las_f64_vec(n_pts, "z_m")?;
                let sigma = r.las_f64_vec(n_pts - 1, "flodesresistivitet_knsm4")?;
                let rahet = r.las_f64_vec(n_pts - 1, "rahet_m")?;
                let p = TerrangprofilData {
                    x_m,
                    z_m,
                    flodesresistivitet_knsm4: sigma,
                    rahet_m: rahet,
                    kalla_hojd_m,
                    mottagare_hojd_m,
                };
                p.validera().map_err(|e| format!("Profil {i}: {e}"))?;
                profiler.push(p);
            }
            FlbkIndata::Mode1(Mode1Indata {
                forenkla_tc_101327,
                tillat_baslinje_reserv,
                vaderklasser,
                profiler,
            })
        }
        MODE_SCEN_KLUSTER => {
            let egen_fasad_reflex = (flags & 1) != 0;
            let has_okand_klass = (flags & 2) != 0;
            let forenkla_tc_101327 = (flags & 4) != 0;
            let tillat_baslinje_reserv = (flags & 8) != 0;
            let vader = r.las_vader("vader")?;
            vader.kontrollera_homogen()?;
            let a_vec = r.las_f64_vec(ANTAL_BAND, "a_vagning_db")?;
            let mut a_vagning_db = [0.0; ANTAL_BAND];
            a_vagning_db.copy_from_slice(&a_vec);

            let maxradie_m = r.las_f64("maxradie_m")?;
            let steg_m = r.las_f64("steg_m")?;
            let skarm_dx_m = r.las_f64("skarm_dx_m")?;
            let fasadmarginal_m = r.las_f64("fasadmarginal_m")?;
            let felgrans_db = r.las_f64("felgrans_db")?;
            let ovre_grans_marginal_db = r.las_f64("ovre_grans_marginal_db")?;
            let reflexordning = r.las_u32("reflexordning")?;
            let kontrollmottagare_antal = r.las_u32("kontrollmottagare_antal")?;
            let lovstorlek = r.las_u32("lovstorlek")?;
            let e_min_m = r.las_f64("e_min_m")?;
            let n_max_m = r.las_f64("n_max_m")?;
            let cell_m = r.las_f64("cell_m")?;
            let n_rad = r.las_u32("n_rad")? as usize;
            let n_kol = r.las_u32("n_kol")? as usize;
            if n_rad < 2 || n_kol < 2 {
                return Err(format!("Terrängrastret ska vara minst 2x2, fick {n_rad}x{n_kol}."));
            }
            let n_cells = n_rad
                .checked_mul(n_kol)
                .ok_or_else(|| "Rasterstorleken svämmade över usize.".to_string())?;
            let byggnad_sigma = r.las_f64("byggnad_sigma")?;
            let byggnad_rahet = r.las_f64("byggnad_rahet")?;
            let okand_sigma = r.las_f64("okand_sigma")?;
            let okand_rahet = r.las_f64("okand_rahet")?;

            let s_lut_v = r.las_f64_vec(256, "sigma_lut")?;
            let r_lut_v = r.las_f64_vec(256, "rahet_lut")?;
            let mut sigma_lut = [0.0; 256];
            let mut rahet_lut = [0.0; 256];
            sigma_lut.copy_from_slice(&s_lut_v);
            rahet_lut.copy_from_slice(&r_lut_v);

            let terrang_rh2000_m = r.las_f64_vec(n_cells, "terrang_rh2000_m")?;
            let markslag = r.ta_bytes(n_cells, "markslag")?.to_vec();

            let n_bygg = r.las_u32("n_bygg")? as usize;
            let mut byggnader = Vec::with_capacity(n_bygg);
            for b_i in 0..n_bygg {
                let tak_rh2000_m = r.las_f64("tak_rh2000_m")?;
                let reflektionsforlust_db = r.las_f64("reflektionsforlust_db")?;
                let n_vert = r.las_u32("n_vert")? as usize;
                if n_vert < 3 {
                    return Err(format!("Byggnad {b_i} har färre än 3 hörn ({n_vert})."));
                }
                let poly_e = r.las_f64_vec(n_vert, "poly_e")?;
                let poly_n = r.las_f64_vec(n_vert, "poly_n")?;
                byggnader.push(ByggnadData {
                    tak_rh2000_m,
                    reflektionsforlust_db,
                    poly_e,
                    poly_n,
                });
            }

            let n_k = r.las_u32("n_k")? as usize;
            let k_e = r.las_f64_vec(n_k, "k_e")?;
            let k_n = r.las_f64_vec(n_k, "k_n")?;
            let k_h = r.las_f64_vec(n_k, "k_h")?;
            let lw_len = n_k
                .checked_mul(ANTAL_BAND)
                .ok_or_else(|| "lw_db längd svämmade över.".to_string())?;
            let lw_db = r.las_f64_vec(lw_len, "lw_db")?;

            let n_m = r.las_u32("n_m")? as usize;
            let m_e = r.las_f64_vec(n_m, "m_e")?;
            let m_n = r.las_f64_vec(n_m, "m_n")?;
            let m_h = r.las_f64_vec(n_m, "m_h")?;
            let m_byggnad_idx = r.las_i32_vec(n_m, "m_byggnad_idx")?;

            FlbkIndata::Mode2(Mode2Indata {
                egen_fasad_reflex,
                has_okand_klass,
                forenkla_tc_101327,
                tillat_baslinje_reserv,
                vader,
                a_vagning_db,
                maxradie_m,
                steg_m,
                skarm_dx_m,
                fasadmarginal_m,
                felgrans_db,
                ovre_grans_marginal_db,
                reflexordning,
                kontrollmottagare_antal,
                lovstorlek,
                e_min_m,
                n_max_m,
                cell_m,
                n_rad,
                n_kol,
                byggnad_sigma,
                byggnad_rahet,
                okand_sigma,
                okand_rahet,
                sigma_lut,
                rahet_lut,
                terrang_rh2000_m,
                markslag,
                byggnader,
                k_e,
                k_n,
                k_h,
                lw_db,
                m_e,
                m_n,
                m_h,
                m_byggnad_idx,
            })
        }
        _ => return Err(format!("Okänt körläge {mode} i FLBK_V01.")),
    };

    if r.kvar() != 0 {
        return Err(format!(
            "Oväntat skräp i slutet av indatafil ({} byte kvar).",
            r.kvar()
        ));
    }
    Ok(resultat)
}

fn skriv_buf_med_crc(sokvag: &Path, body: &[u8]) -> Result<(), String> {
    let fil = File::create(sokvag)
        .map_err(|e| format!("Kunde inte skapa utdatafil {}: {e}", sokvag.display()))?;
    let mut w = BufWriter::new(fil);
    w.write_all(body)
        .map_err(|e| format!("Skrivfel till {}: {e}", sokvag.display()))?;
    let crc = crc32_uppdatera(0, body);
    w.write_all(&crc.to_le_bytes())
        .map_err(|e| format!("Kunde inte skriva CRC-32 till {}: {e}", sokvag.display()))?;
    w.flush()
        .map_err(|e| format!("Kunde inte tömma skrivbuffert för {}: {e}", sokvag.display()))?;
    Ok(())
}

pub fn skriv_mode1_utdata(
    sokvag: &Path,
    n_prof: usize,
    n_vader: usize,
    antal_reservbanor: u64,
    h_db: &[f64],
) -> Result<(), String> {
    let n_prof_u32 = u32::try_from(n_prof).map_err(|_| "n_prof passar inte i u32.")?;
    let n_vader_u32 = u32::try_from(n_vader).map_err(|_| "n_vader passar inte i u32.")?;
    let cap = HEADER_BYTES + 16 + h_db.len() * 8;
    let mut buf = Vec::with_capacity(cap);
    buf.extend_from_slice(&MAGIC);
    buf.extend_from_slice(&FORMAT_VERSION.to_le_bytes());
    buf.push(MODE_P2P_BATCH);
    buf.push(0u8); // status = OK
    buf.extend_from_slice(&[0u8; 2]);
    buf.extend_from_slice(&n_prof_u32.to_le_bytes());
    buf.extend_from_slice(&n_vader_u32.to_le_bytes());
    buf.extend_from_slice(&antal_reservbanor.to_le_bytes());
    #[cfg(target_endian = "little")]
    if !h_db.is_empty() {
        let bytes = unsafe {
            std::slice::from_raw_parts(h_db.as_ptr() as *const u8, h_db.len() * 8)
        };
        buf.extend_from_slice(bytes);
    }
    #[cfg(not(target_endian = "little"))]
    for &v in h_db {
        buf.extend_from_slice(&v.to_le_bytes());
    }
    skriv_buf_med_crc(sokvag, &buf)
}

pub fn skriv_mode2_utdata(
    sokvag: &Path,
    n_m: usize,
    okant_markslag_traff: bool,
    antal_banor_uppskattad: u64,
    antal_beraknade_par: u64,
    antal_reservbanor: u64,
    niva_a_db: &[f64],
    felgrans_db: &[f64],
) -> Result<(), String> {
    let n_m_u32 = u32::try_from(n_m).map_err(|_| "n_m passar inte i u32.")?;
    let cap = HEADER_BYTES + 32 + n_m * 16;
    let mut buf = Vec::with_capacity(cap);
    buf.extend_from_slice(&MAGIC);
    buf.extend_from_slice(&FORMAT_VERSION.to_le_bytes());
    buf.push(MODE_SCEN_KLUSTER);
    buf.push(0u8); // status = OK
    buf.extend_from_slice(&[0u8; 2]);
    buf.extend_from_slice(&n_m_u32.to_le_bytes());
    buf.push(if okant_markslag_traff { 1u8 } else { 0u8 });
    buf.extend_from_slice(&[0u8; 3]);
    buf.extend_from_slice(&antal_banor_uppskattad.to_le_bytes());
    buf.extend_from_slice(&antal_beraknade_par.to_le_bytes());
    buf.extend_from_slice(&antal_reservbanor.to_le_bytes());
    for &v in niva_a_db {
        buf.extend_from_slice(&v.to_le_bytes());
    }
    for &v in felgrans_db {
        buf.extend_from_slice(&v.to_le_bytes());
    }
    skriv_buf_med_crc(sokvag, &buf)
}
