// Copyright (C) Floden-projektet. Licens: GPL-3.0-or-later.
//! `sankgraf_karna <indata.flsg> <utdata.flsg>`
//!
//! Deterministisk Rust-kärna utan externa crates för SankGrafs tunga rastersteg:
//! - 4-granne avrinning, kantbarriärer, platå-BFS och lövsänkeetikettering
//! - Extraktion och sortering av unika gränspar och sadelkanter
//! - 8-granne prioritetsfyllning (Priority-Flood), D8 och tillrinningsackumulering

mod avrinningsnat;
mod binar_io;
mod karna;

use binar_io::{Indata, Lage, UtSkrivare};
use std::path::Path;
use std::process::ExitCode;

fn skriv_granspar(
    skrivare: &mut UtSkrivare,
    gp: &karna::GransparResultat,
) -> Result<(), String> {
    skrivare.skriv_f64_skiva(&gp.par_w)?;
    skrivare.skriv_i32_skiva(&gp.par_c_lo)?;
    skrivare.skriv_i32_skiva(&gp.par_c_hi)?;
    skrivare.skriv_i64_skiva(&gp.par_start)?;
    skrivare.skriv_i64_skiva(&gp.par_slut)?;
    skrivare.skriv_i32_skiva(&gp.f_u)?;
    skrivare.skriv_i32_skiva(&gp.f_v)?;
    skrivare.skriv_i32_skiva(&gp.f_cu)?;
    skrivare.skriv_i32_skiva(&gp.f_cv)?;
    Ok(())
}

fn kor(args: &[String]) -> Result<(), String> {
    if args.len() == 1 {
        match args[0].as_str() {
            "--version" | "-V" => {
                println!("sankgraf_karna {}", env!("CARGO_PKG_VERSION"));
                return Ok(());
            }
            "--help" | "-h" => {
                println!("Användning: sankgraf_karna <indata.flsg> <utdata.flsg>");
                return Ok(());
            }
            _ => {}
        }
    }
    if args.len() != 2 {
        return Err("Användning: sankgraf_karna <indata.flsg> <utdata.flsg>".to_string());
    }

    let in_sokvag = Path::new(&args[0]);
    let ut_sokvag = Path::new(&args[1]);
    let Indata {
        lage,
        hojd,
        bredd,
        z,
        aktiv,
        catch,
        egen,
        barriarer,
        recipient,
    } = binar_io::las_indata(in_sokvag)?;
    let rec_opt = recipient.as_deref();

    let mut skrivare = UtSkrivare::skapa(ut_sokvag)?;

    match lage {
        Lage::Komplett => {
            let avr =
                karna::berakna_avrinningsomraden(hojd, bredd, &z, &aktiv, &barriarer, rec_opt)?;
            let antal_lov = avr.antal_lov;
            let flow_to = avr.flow_to;
            let cell_till_nod = avr.cell_till_nod;

            skrivare.skriv_i32_skiva(&flow_to)?;
            drop(flow_to);
            skrivare.skriv_i32_skiva(&cell_till_nod)?;

            if antal_lov > 0 {
                let gp = karna::bygg_granspar(
                    hojd,
                    bredd,
                    &cell_till_nod,
                    &aktiv,
                    &z,
                    &barriarer,
                )?;
                drop(cell_till_nod);
                drop(aktiv);
                drop(z);
                drop(barriarer);
                drop(recipient);
                skriv_granspar(&mut skrivare, &gp)?;
                skrivare.avsluta(lage, hojd, bredd, antal_lov, gp.par_w.len(), gp.f_u.len())?;
            } else {
                drop(cell_till_nod);
                drop(aktiv);
                drop(z);
                drop(barriarer);
                drop(recipient);
                skrivare.avsluta(lage, hojd, bredd, 0, 0, 0)?;
            }
        }
        Lage::Avrinning => {
            let avr =
                karna::berakna_avrinningsomraden(hojd, bredd, &z, &aktiv, &barriarer, rec_opt)?;
            drop(aktiv);
            drop(z);
            drop(barriarer);
            drop(recipient);
            skrivare.skriv_i32_skiva(&avr.flow_to)?;
            skrivare.skriv_i32_skiva(&avr.cell_till_nod)?;
            skrivare.avsluta(lage, hojd, bredd, avr.antal_lov, 0, 0)?;
        }
        Lage::Granspar => {
            let catch_vec = catch
                .ok_or_else(|| "catch-data saknas för körläge GRANSPAR.".to_string())?;
            let gp = karna::bygg_granspar(hojd, bredd, &catch_vec, &aktiv, &z, &barriarer)?;
            drop(catch_vec);
            drop(aktiv);
            drop(z);
            drop(barriarer);
            drop(recipient);
            skriv_granspar(&mut skrivare, &gp)?;
            skrivare.avsluta(lage, hojd, bredd, 0, gp.par_w.len(), gp.f_u.len())?;
        }
        Lage::Avrinningsnat => {
            let res =
                avrinningsnat::fyll_och_riktning(hojd, bredd, &z, &aktiv, &barriarer, rec_opt)?;
            drop(aktiv);
            drop(z);
            drop(barriarer);
            drop(recipient);
            let ordning_len = res.ordning.len();
            skrivare.skriv_i32_skiva(&res.flow_to)?;
            skrivare.skriv_i32_skiva(&res.ordning)?;
            skrivare.avsluta(lage, hojd, bredd, 0, ordning_len, 0)?;
        }
        Lage::AvrinningsnatTillrinning => {
            let egen_vec = egen
                .ok_or_else(|| "egen_yta saknas för körläge AVRINNINGSNAT_TILLRINNING.".to_string())?;
            let res =
                avrinningsnat::fyll_och_riktning(hojd, bredd, &z, &aktiv, &barriarer, rec_opt)?;
            drop(aktiv);
            drop(z);
            drop(barriarer);
            drop(recipient);
            let tillr = avrinningsnat::berakna_tillrinning(&res.flow_to, &res.ordning, &egen_vec)?;
            drop(egen_vec);
            let ordning_len = res.ordning.len();
            skrivare.skriv_i32_skiva(&res.flow_to)?;
            skrivare.skriv_i32_skiva(&res.ordning)?;
            skrivare.skriv_f64_skiva(&tillr)?;
            skrivare.avsluta(lage, hojd, bredd, 0, ordning_len, 0)?;
        }
    }

    Ok(())
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match kor(&args) {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("sankgraf_karna: {e}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::binar_io::{
        crc32_uppdatera, FORMAT_VERSION, HEADER_IN_BYTES, HEADER_UT_BYTES, MAGIC_IN, MAGIC_UT,
    };
    use std::fs;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_sokvag(namn: &str) -> std::path::PathBuf {
        let ns = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("klocka")
            .as_nanos();
        std::env::temp_dir().join(format!(
            "floden_sankgraf_e2e_{namn}_{}_{ns}.flsg",
            std::process::id()
        ))
    }

    fn skriv_test_indata(
        sokvag: &Path,
        lage: u32,
        hojd: u32,
        bredd: u32,
        z: &[f32],
        aktiv: &[u8],
        catch: &[i32],
    ) {
        let mut payload = Vec::new();
        for &v in z {
            payload.extend_from_slice(&v.to_le_bytes());
        }
        payload.extend_from_slice(aktiv);
        if lage == 2 {
            for &c in catch {
                payload.extend_from_slice(&c.to_le_bytes());
            }
        }
        let crc = crc32_uppdatera(0, &payload);
        let mut buf = Vec::with_capacity(HEADER_IN_BYTES as usize + payload.len());
        buf.extend_from_slice(&MAGIC_IN);
        buf.extend_from_slice(&FORMAT_VERSION.to_le_bytes());
        buf.extend_from_slice(&lage.to_le_bytes());
        buf.extend_from_slice(&0u32.to_le_bytes()); // f32
        buf.extend_from_slice(&hojd.to_le_bytes());
        buf.extend_from_slice(&bredd.to_le_bytes());
        buf.extend_from_slice(&crc.to_le_bytes());
        buf.extend_from_slice(&0u64.to_le_bytes()); // 0 barriärer
        buf.extend_from_slice(&(payload.len() as u64).to_le_bytes());
        buf.extend_from_slice(&payload);
        fs::write(sokvag, &buf).expect("skriv test-indata");
    }

    #[test]
    fn kor_komplett_avrinning_och_granspar_med_crc() {
        // 5x5 skål: kant=12, mitt 3x3=10 -> 1 lövsänka, 1 gränspar (-1, 0) vid 12.0
        let mut z = vec![12.0f32; 25];
        for r in 1..4 {
            for c in 1..4 {
                z[r * 5 + c] = 10.0;
            }
        }
        let aktiv = vec![1u8; 25];

        let in_fil = temp_sokvag("komplett_in");
        let ut_fil = temp_sokvag("komplett_ut");
        skriv_test_indata(&in_fil, 0, 5, 5, &z, &aktiv, &[]);

        kor(&[
            in_fil.to_string_lossy().into_owned(),
            ut_fil.to_string_lossy().into_owned(),
        ])
        .expect("kor komplett");

        let ut_bytes = fs::read(&ut_fil).expect("läs utfil");
        assert!(ut_bytes.len() >= HEADER_UT_BYTES as usize);
        assert_eq!(&ut_bytes[0..8], &MAGIC_UT);
        let antal_lov = u32::from_le_bytes(ut_bytes[24..28].try_into().expect("lov"));
        let hdr_crc = u32::from_le_bytes(ut_bytes[28..32].try_into().expect("crc"));
        let antal_par = u64::from_le_bytes(ut_bytes[32..40].try_into().expect("par"));
        let payload_len = u64::from_le_bytes(ut_bytes[48..56].try_into().expect("len"));
        assert_eq!(antal_lov, 1);
        assert_eq!(antal_par, 1);
        let payload = &ut_bytes[HEADER_UT_BYTES as usize..];
        assert_eq!(payload.len() as u64, payload_len);
        assert_eq!(crc32_uppdatera(0, payload), hdr_crc);

        // Testa även --version och --help
        kor(&["--version".to_string()]).expect("version");
        kor(&["--help".to_string()]).expect("help");

        let _ = fs::remove_file(&in_fil);
        let _ = fs::remove_file(&ut_fil);
    }

    #[test]
    fn kor_avrinningsnat_och_tillrinning_med_crc() {
        let h = 5u32;
        let b = 5u32;
        let mut z = Vec::with_capacity(25);
        for r in 0..h {
            for c in 0..b {
                z.push(0.05 * ((c as f64) - 2.0).abs() + 0.02 * ((h - r) as f64));
            }
        }
        let aktiv = vec![1u8; 25];
        let egen = vec![1.0f64; 25];

        let mut payload = Vec::new();
        for &v in &z {
            payload.extend_from_slice(&v.to_le_bytes());
        }
        payload.extend_from_slice(&aktiv);
        for &e in &egen {
            payload.extend_from_slice(&e.to_le_bytes());
        }
        let crc = crc32_uppdatera(0, &payload);
        let mut buf = Vec::with_capacity(HEADER_IN_BYTES as usize + payload.len());
        buf.extend_from_slice(&MAGIC_IN);
        buf.extend_from_slice(&FORMAT_VERSION.to_le_bytes());
        buf.extend_from_slice(&4u32.to_le_bytes()); // AvrinningsnatTillrinning
        buf.extend_from_slice(&1u32.to_le_bytes()); // f64
        buf.extend_from_slice(&h.to_le_bytes());
        buf.extend_from_slice(&b.to_le_bytes());
        buf.extend_from_slice(&crc.to_le_bytes());
        buf.extend_from_slice(&0u64.to_le_bytes());
        buf.extend_from_slice(&(payload.len() as u64).to_le_bytes());
        buf.extend_from_slice(&payload);

        let in_fil = temp_sokvag("avr_in");
        let ut_fil = temp_sokvag("avr_ut");
        fs::write(&in_fil, &buf).expect("skriv avr_in");

        kor(&[
            in_fil.to_string_lossy().into_owned(),
            ut_fil.to_string_lossy().into_owned(),
        ])
        .expect("kor avrinningsnat");

        let ut_bytes = fs::read(&ut_fil).expect("läs avr_ut");
        assert_eq!(&ut_bytes[0..8], &MAGIC_UT);
        assert_eq!(u32::from_le_bytes(ut_bytes[12..16].try_into().expect("lage")), 4);
        let ordning_len = u64::from_le_bytes(ut_bytes[32..40].try_into().expect("ordn"));
        assert_eq!(ordning_len, 25);
        let hdr_crc = u32::from_le_bytes(ut_bytes[28..32].try_into().expect("crc"));
        let payload_len = u64::from_le_bytes(ut_bytes[48..56].try_into().expect("len"));
        assert_eq!(payload_len, 25 * 4 + 25 * 4 + 25 * 8);
        let ut_payload = &ut_bytes[HEADER_UT_BYTES as usize..];
        assert_eq!(ut_payload.len() as u64, payload_len);
        assert_eq!(crc32_uppdatera(0, ut_payload), hdr_crc);

        let _ = fs::remove_file(&in_fil);
        let _ = fs::remove_file(&ut_fil);
    }

    #[test]
    fn kor_avrinningsnat_med_kantbarriarer_genom_binar_io() {
        // 5x5: rad 2 lutar österut (10.04..10.00), rad 3 lägre gård (9.50). Barriär 10.20 mellan rad 2 och 3.
        let h = 5u32;
        let b = 5u32;
        let mut z = vec![10.1f64; 25];
        for c in 0..5usize {
            z[2 * 5 + c] = 10.04 - 0.01 * (c as f64);
            z[3 * 5 + c] = 9.5;
            z[4 * 5 + c] = 9.4;
        }
        let aktiv = vec![1u8; 25];
        let egen = vec![1.0f64; 25];
        let barriarer: Vec<(i32, i32, f64)> = (0..5i32).map(|c| (10 + c, 15 + c, 10.2)).collect();

        let mut payload = Vec::new();
        for &v in &z {
            payload.extend_from_slice(&v.to_le_bytes());
        }
        payload.extend_from_slice(&aktiv);
        for &e in &egen {
            payload.extend_from_slice(&e.to_le_bytes());
        }
        for &(u, _, _) in &barriarer {
            payload.extend_from_slice(&u.to_le_bytes());
        }
        for &(_, v, _) in &barriarer {
            payload.extend_from_slice(&v.to_le_bytes());
        }
        for &(_, _, w) in &barriarer {
            payload.extend_from_slice(&w.to_le_bytes());
        }

        let crc = crc32_uppdatera(0, &payload);
        let mut buf = Vec::with_capacity(HEADER_IN_BYTES as usize + payload.len());
        buf.extend_from_slice(&MAGIC_IN);
        buf.extend_from_slice(&FORMAT_VERSION.to_le_bytes());
        buf.extend_from_slice(&4u32.to_le_bytes()); // AvrinningsnatTillrinning
        buf.extend_from_slice(&1u32.to_le_bytes()); // f64
        buf.extend_from_slice(&h.to_le_bytes());
        buf.extend_from_slice(&b.to_le_bytes());
        buf.extend_from_slice(&crc.to_le_bytes());
        buf.extend_from_slice(&(barriarer.len() as u64).to_le_bytes());
        buf.extend_from_slice(&(payload.len() as u64).to_le_bytes());
        buf.extend_from_slice(&payload);

        let in_fil = temp_sokvag("avr_bar_in");
        let ut_fil = temp_sokvag("avr_bar_ut");
        fs::write(&in_fil, &buf).expect("skriv avr_bar_in");
        kor(&[
            in_fil.to_string_lossy().into_owned(),
            ut_fil.to_string_lossy().into_owned(),
        ])
        .expect("kor avrinningsnat med barriarer");

        let ut_bytes = fs::read(&ut_fil).expect("läs avr_bar_ut");
        let ut_payload = &ut_bytes[HEADER_UT_BYTES as usize..];
        let flow_cell_12 = i32::from_le_bytes(ut_payload[12 * 4..13 * 4].try_into().expect("f12"));
        // Cell (2, 2) = 12 ska rinna österut till (2, 3) = 13, inte över kantstenen till rad 3.
        assert_eq!(flow_cell_12, 13);

        let _ = fs::remove_file(&in_fil);
        let _ = fs::remove_file(&ut_fil);
    }

    #[test]
    fn flsg_v2_recipient_stannar_vid_strandlinje() {
        // 5x5 skål med vall runt (z=2.0) och öppen recipient i mitten (r=2, c=2, z=0.0).
        // Alla inre grannar ska rinna in i recipienten och få cell_till_nod == -1;
        // recipienten ska ha flow_to == -1 och avrinningsnat ska avsluta vid recipienten.
        let mut z = vec![2.0f32; 25];
        for r in 1..4 {
            for c in 1..4 {
                z[r * 5 + c] = 1.0;
            }
        }
        z[12] = 0.0;
        let aktiv = vec![1u8; 25];
        let mut recipient = vec![0u8; 25];
        recipient[12] = 1;

        let mut payload = Vec::new();
        for &v in &z {
            payload.extend_from_slice(&v.to_le_bytes());
        }
        payload.extend_from_slice(&aktiv);
        payload.extend_from_slice(&recipient);

        let crc = crc32_uppdatera(0, &payload);
        let mut buf = Vec::with_capacity(HEADER_IN_BYTES as usize + payload.len());
        buf.extend_from_slice(&MAGIC_IN);
        buf.extend_from_slice(&crate::binar_io::FORMAT_VERSION_V2.to_le_bytes());
        buf.extend_from_slice(&0u32.to_le_bytes()); // Komplett
        buf.extend_from_slice(&0u32.to_le_bytes()); // f32
        buf.extend_from_slice(&5u32.to_le_bytes());
        buf.extend_from_slice(&5u32.to_le_bytes());
        buf.extend_from_slice(&crc.to_le_bytes());
        buf.extend_from_slice(&0u64.to_le_bytes());
        buf.extend_from_slice(&(payload.len() as u64).to_le_bytes());
        buf.extend_from_slice(&payload);

        let in_fil = temp_sokvag("v2_rec_in");
        let ut_fil = temp_sokvag("v2_rec_ut");
        fs::write(&in_fil, &buf).expect("skriv v2_rec_in");

        kor(&[
            in_fil.to_string_lossy().into_owned(),
            ut_fil.to_string_lossy().into_owned(),
        ])
        .expect("kor v2 komplett");

        let ut_bytes = fs::read(&ut_fil).expect("läs v2_rec_ut");
        let antal_lov = u32::from_le_bytes(ut_bytes[24..28].try_into().expect("lov"));
        assert_eq!(antal_lov, 0);
        let ut_payload = &ut_bytes[HEADER_UT_BYTES as usize..];
        let flow_12 = i32::from_le_bytes(ut_payload[12 * 4..13 * 4].try_into().expect("f12"));
        assert_eq!(flow_12, -1);

        let _ = fs::remove_file(&in_fil);
        let _ = fs::remove_file(&ut_fil);
    }
}
