//! Fristaende Rust-CLI-karna for Nord2000 och snabb SCEN_KLUSTER-berakning (Spår 4A).
//!
//! Licens: GPL-3.0-or-later

mod akustik;
mod binar_io;
mod klustring;
mod komplex;
mod nord2000_delmodeller;
mod nord2000_kildiff;
mod nord2000_prim;
mod nord2000_terrang;
mod scen;

use std::env;
use std::path::Path;
use std::process;
use std::sync::atomic::{AtomicU64, Ordering};

use rayon::prelude::*;

use crate::akustik::ANTAL_BAND;
use crate::binar_io::{
    las_indata, skriv_mode1_utdata, skriv_mode2_utdata, FlbkIndata, Mode1Indata,
};
use crate::klustring::kor_mode2;
use crate::nord2000_delmodeller::{
    nord2000_forenklad_overforing_db_med_scratch, Nord2000Scratch, VaderCache,
};

fn skriv_hjalp() {
    println!(
        "Anvandning: {} [--version | -V] [--help | -h] <indata.flbk> <utdata.flbk> [trad_antal]",
        env!("CARGO_PKG_NAME")
    );
}

fn kor_mode1(indata: &Mode1Indata) -> Result<(Vec<f64>, u64), String> {
    let mut vader_caches = Vec::with_capacity(indata.vaderklasser.len());
    for v in &indata.vaderklasser {
        vader_caches.push(VaderCache::ny(v)?);
    }
    for p in &indata.profiler {
        p.validera()?;
    }

    let n_prof = indata.profiler.len();
    let n_vader = indata.vaderklasser.len();
    let total_par = n_prof
        .checked_mul(n_vader)
        .ok_or_else(|| "Antal (profil, vader)-par spiller over".to_string())?;

    let reserv = AtomicU64::new(0);
    let rader: Vec<Result<[f64; ANTAL_BAND], String>> = (0..total_par)
        .into_par_iter()
        .map_init(Nord2000Scratch::ny, |scratch, idx| {
            let pi = idx / n_vader;
            let vi = idx % n_vader;
            let prof = &indata.profiler[pi];
            let vader = &indata.vaderklasser[vi];
            let (h_db, anvande_reserv) = nord2000_forenklad_overforing_db_med_scratch(
                prof,
                vader,
                &vader_caches[vi],
                indata.forenkla_tc_101327,
                indata.tillat_baslinje_reserv,
                scratch,
            )?;
            if anvande_reserv {
                reserv.fetch_add(1, Ordering::Relaxed);
            }
            Ok(h_db)
        })
        .collect();

    let mut h_db = Vec::with_capacity(total_par * ANTAL_BAND);
    for rad in rader {
        let band = rad?;
        h_db.extend_from_slice(&band);
    }

    Ok((h_db, reserv.load(Ordering::Relaxed)))
}

fn kor_cli() -> Result<(), String> {
    let args: Vec<String> = env::args().skip(1).collect();
    if args.len() == 1 {
        match args[0].as_str() {
            "--version" | "-V" => {
                println!("{} {}", env!("CARGO_PKG_NAME"), env!("CARGO_PKG_VERSION"));
                return Ok(());
            }
            "--help" | "-h" => {
                skriv_hjalp();
                return Ok(());
            }
            _ => {}
        }
    }

    if args.len() < 2 || args.len() > 3 {
        skriv_hjalp();
        return Err(format!(
            "Forvantade 2 eller 3 argument (<indata.flbk> <utdata.flbk> [trad_antal]), fick {}",
            args.len()
        ));
    }

    if let Some(trad_str) = args.get(2) {
        let antal: usize = trad_str
            .parse()
            .map_err(|_| format!("Ogiltigt trad_antal: '{trad_str}'"))?;
        if antal == 0 {
            return Err("trad_antal maste vara >= 1".to_string());
        }
        rayon::ThreadPoolBuilder::new()
            .num_threads(antal)
            .build_global()
            .map_err(|e| format!("Kunde inte initiera rayon-tradpool: {e}"))?;
    }

    let in_path = Path::new(&args[0]);
    let ut_path = Path::new(&args[1]);

    let indata = las_indata(in_path)?;
    match indata {
        FlbkIndata::Mode1(m1) => {
            let (h_db, antal_reservbanor) = kor_mode1(&m1)?;
            skriv_mode1_utdata(
                ut_path,
                m1.profiler.len(),
                m1.vaderklasser.len(),
                antal_reservbanor,
                &h_db,
            )
        }
        FlbkIndata::Mode2(m2) => {
            let ut = kor_mode2(&m2)?;
            skriv_mode2_utdata(
                ut_path,
                m2.m_e.len(),
                ut.okant_markslag_traff,
                ut.antal_banor_uppskattad,
                ut.antal_beraknade_par,
                ut.antal_reservbanor,
                &ut.niva_a_db,
                &ut.felgrans_db,
            )
        }
    }
}

fn main() {
    if let Err(fel) = kor_cli() {
        eprintln!("buller_karna fel: {fel}");
        process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::binar_io::{
        crc32_uppdatera, ByggnadData, Mode2Indata, TerrangprofilData, Vader, FORMAT_VERSION,
        MAGIC, MODE_P2P_BATCH, MODE_SCEN_KLUSTER,
    };
    use std::fs;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn test_filvag(namn: &str) -> std::path::PathBuf {
        let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("target/test_tmp");
        let _ = fs::create_dir_all(&dir);
        let ns = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("klocka")
            .as_nanos();
        dir.join(format!("buller_karna_test_{namn}_{ns}.flbk"))
    }

    fn homogent_vader() -> Vader {
        Vader {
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
        }
    }

    #[test]
    fn test_crc32_ieee_vektor() {
        assert_eq!(crc32_uppdatera(0, b"123456789"), 0xCBF4_3926);

        fn crc32_naive(seed: u32, data: &[u8]) -> u32 {
            let mut c = !seed;
            for &b in data {
                c ^= b as u32;
                for _ in 0..8 {
                    c = if c & 1 != 0 { (c >> 1) ^ 0xEDB8_8320 } else { c >> 1 };
                }
            }
            !c
        }

        let mut buf = vec![0u8; 1041];
        for (i, b) in buf.iter_mut().enumerate() {
            *b = ((i * 73 + 19) & 0xFF) as u8;
        }
        for offset in 0..16 {
            for len in [0, 1, 7, 8, 9, 15, 16, 63, 64, 65, 255, 1025] {
                let slice = &buf[offset..offset + len];
                assert_eq!(crc32_uppdatera(0, slice), crc32_naive(0, slice));
                assert_eq!(
                    crc32_uppdatera(0x1234_5678, slice),
                    crc32_naive(0x1234_5678, slice)
                );
            }
        }
    }

    #[test]
    fn test_avvisar_korrupt_crc_och_trunkering() {
        let p = test_filvag("korrupt");
        let mut buf = Vec::new();
        buf.extend_from_slice(&MAGIC);
        buf.extend_from_slice(&FORMAT_VERSION.to_le_bytes());
        buf.push(MODE_P2P_BATCH);
        buf.push(0);
        buf.extend_from_slice(&[0, 0]);
        buf.extend_from_slice(&0u32.to_le_bytes());
        buf.extend_from_slice(&0u32.to_le_bytes());
        let crc = crc32_uppdatera(0, &buf);
        buf.extend_from_slice(&(crc ^ 1).to_le_bytes());
        fs::write(&p, &buf).expect("skriv");
        let err = las_indata(&p).expect_err("ska avvisa fel CRC");
        assert!(err.contains("CRC-32"));

        fs::write(&p, &buf[..8]).expect("skriv kort");
        assert!(las_indata(&p).is_err());
        let _ = fs::remove_file(&p);
    }

    #[test]
    fn test_avvisar_refraktivt_vader() {
        let mut v = homogent_vader();
        v.vind_m_s = 2.0;
        let m1 = Mode1Indata {
            forenkla_tc_101327: true,
            tillat_baslinje_reserv: true,
            vaderklasser: vec![v],
            profiler: vec![TerrangprofilData {
                x_m: vec![0.0, 100.0],
                z_m: vec![10.0, 10.0],
                flodesresistivitet_knsm4: vec![200.0],
                rahet_m: vec![0.05],
                kalla_hojd_m: 1.5,
                mottagare_hojd_m: 2.0,
            }],
        };
        let fel = kor_mode1(&m1).expect_err("ska avvisa refraktion");
        assert!(fel.contains("homogen"));
    }

    #[test]
    fn test_mode1_olika_terrangtyper_och_crc_roundtrip() {
        let mut x13 = Vec::new();
        let mut z13 = Vec::new();
        let mut s12 = Vec::new();
        let mut r12 = Vec::new();
        for i in 0..=12 {
            x13.push(i as f64 * 10.0);
            z13.push(10.0 + (i as f64 * 0.2).sin() * 0.5);
            if i < 12 {
                s12.push(if i < 6 { 200.0 } else { 20000.0 });
                r12.push(0.05);
            }
        }
        let m1 = Mode1Indata {
            forenkla_tc_101327: true,
            tillat_baslinje_reserv: true,
            vaderklasser: vec![homogent_vader()],
            profiler: vec![
                TerrangprofilData {
                    x_m: vec![0.0, 100.0],
                    z_m: vec![0.0, 0.0],
                    flodesresistivitet_knsm4: vec![200.0],
                    rahet_m: vec![0.05],
                    kalla_hojd_m: 1.0,
                    mottagare_hojd_m: 2.0,
                },
                TerrangprofilData {
                    x_m: vec![0.0, 49.99, 50.0, 50.01, 100.0],
                    z_m: vec![0.0, 0.0, 4.0, 0.0, 0.0],
                    flodesresistivitet_knsm4: vec![200.0, 20000.0, 20000.0, 200.0],
                    rahet_m: vec![0.05, 0.0, 0.0, 0.05],
                    kalla_hojd_m: 1.0,
                    mottagare_hojd_m: 1.5,
                },
                TerrangprofilData {
                    x_m: x13,
                    z_m: z13,
                    flodesresistivitet_knsm4: s12,
                    rahet_m: r12,
                    kalla_hojd_m: 1.5,
                    mottagare_hojd_m: 2.0,
                },
            ],
        };
        let (h_db, reserv) = kor_mode1(&m1).expect("mode1 ok");
        assert_eq!(h_db.len(), 3 * ANTAL_BAND);
        assert_eq!(reserv, 0);
        assert!(h_db.iter().all(|v| v.is_finite()));

        let p = test_filvag("mode1_ut");
        skriv_mode1_utdata(&p, 3, 1, reserv, &h_db).expect("skriv ut");
        let bytes = fs::read(&p).expect("las ut");
        assert_eq!(&bytes[..8], &MAGIC);
        assert_eq!(bytes[12], MODE_P2P_BATCH);
        let body_len = bytes.len() - 4;
        let expected_crc = crc32_uppdatera(0, &bytes[..body_len]);
        let got_crc = u32::from_le_bytes(bytes[body_len..].try_into().unwrap());
        assert_eq!(expected_crc, got_crc);
        let _ = fs::remove_file(&p);
    }

    #[test]
    fn test_mode2_scen_med_byggnad_och_reflex_roundtrip() {
        let mut sigma_lut = [f64::NAN; 256];
        let mut rahet_lut = [f64::NAN; 256];
        sigma_lut[1] = 200.0;
        rahet_lut[1] = 0.05;
        let a_vagning_db = [
            -44.7, -39.4, -34.6, -30.2, -26.2, -22.5, -19.1, -16.1, -13.4, -10.9, -8.6, -6.6,
            -4.8, -3.2, -1.9, -0.8, 0.0, 0.6, 1.0, 1.2, 1.3, 1.2, 1.0, 0.5, -0.1, -1.1, -2.5,
        ];
        let lw_k = [95.0; ANTAL_BAND];
        let m2 = Mode2Indata {
            egen_fasad_reflex: false,
            has_okand_klass: true,
            forenkla_tc_101327: true,
            tillat_baslinje_reserv: true,
            vader: homogent_vader(),
            a_vagning_db,
            maxradie_m: 1000.0,
            steg_m: 5.0,
            skarm_dx_m: 0.01,
            fasadmarginal_m: 0.05,
            felgrans_db: 0.0,
            ovre_grans_marginal_db: 15.0,
            reflexordning: 1,
            kontrollmottagare_antal: 2,
            lovstorlek: 4,
            e_min_m: 0.0,
            n_max_m: 200.0,
            cell_m: 10.0,
            n_rad: 21,
            n_kol: 21,
            byggnad_sigma: 20000.0,
            byggnad_rahet: 0.0,
            okand_sigma: 200.0,
            okand_rahet: 0.05,
            sigma_lut,
            rahet_lut,
            terrang_rh2000_m: vec![10.0; 21 * 21],
            markslag: vec![1; 21 * 21],
            byggnader: vec![ByggnadData {
                tak_rh2000_m: 20.0,
                reflektionsforlust_db: 1.0,
                poly_e: vec![80.0, 120.0, 120.0, 80.0],
                poly_n: vec![120.0, 120.0, 150.0, 150.0],
            }],
            k_e: vec![50.0, 150.0],
            k_n: vec![60.0, 60.0],
            k_h: vec![0.5, 0.5],
            lw_db: [lw_k, lw_k].concat(),
            m_e: vec![100.0, 100.0],
            m_n: vec![119.95, 80.0],
            m_h: vec![2.0, 2.0],
            m_byggnad_idx: vec![0, -1],
        };

        let ut = kor_mode2(&m2).expect("mode2 ok");
        assert_eq!(ut.niva_a_db.len(), 2);
        assert!(ut.niva_a_db.iter().all(|v| v.is_finite() && *v > 20.0));
        assert!(ut.antal_beraknade_par >= 4);

        let p = test_filvag("mode2_ut");
        skriv_mode2_utdata(
            &p,
            m2.m_e.len(),
            ut.okant_markslag_traff,
            ut.antal_banor_uppskattad,
            ut.antal_beraknade_par,
            ut.antal_reservbanor,
            &ut.niva_a_db,
            &ut.felgrans_db,
        )
        .expect("skriv ut");
        let bytes = fs::read(&p).expect("las ut");
        assert_eq!(&bytes[..8], &MAGIC);
        assert_eq!(bytes[12], MODE_SCEN_KLUSTER);
        let body_len = bytes.len() - 4;
        let expected_crc = crc32_uppdatera(0, &bytes[..body_len]);
        let got_crc = u32::from_le_bytes(bytes[body_len..].try_into().unwrap());
        assert_eq!(expected_crc, got_crc);
        let _ = fs::remove_file(&p);
    }
}
