# Sammanställning: Öppna Göteborgsexempel (`goteborg_haga_nya_allen` och `goteborg_guldheden_dr_allard`)

Två fullt reproducerbara, helt öppna (`CC0-1.0` / `CC-BY-4.0`) exempelprojekt i **Göteborg** (`EPSG:3011`, `RH 2000`) som övar samtliga av Flodens domäner på verkliga öppna stadsdata utan stängda underlag:

1. [`goteborg_haga_nya_allen`](goteborg_haga_nya_allen/README.md) — **Haga / Nya Allén / Rosenlundskanalen**: sluten kvartersstad, kanalvattenyta (`markslag = 8`), Västlänkens schakt (`-7,06 m RH 2000`), park-/trädgrönska och tung trafik på Nya Allén (`7 700`–`10 000` ÅMVD).
2. [`goteborg_guldheden_dr_allard`](goteborg_guldheden_dr_allard/README.md) — **Guldheden / Doktor Allards Gata / Doktor Fries Torg**: kuperad urbergsterräng (`+56,26` till `+81,42 m RH 2000`, `25,16 m` relief i delrutan), gröna ekologiska stråk (`mindre-hackspett-goteborg-2023.toml` + `mindre-hackspett-nacka`), uppmätt tung trafik (`8–10 %`, `37–48 km/h`) och fullt LHS-surrogat-designrum (`bygg_guldheden_designrum`).

## Snabb jämförelse (uppmätt vid körning på Apple M4 / Metal `wgpu` + Rust/CPU)

| Egenskap / Domän | Haga / Nya Allén | Guldheden / Dr Allard |
|---|---|---|
| **K1-ruta (EPSG:3011)** | `mm_-209980_6413560` (`440 × 440 m`) | `mm_-209500_6412050` (`400 × 400 m`) |
| **Kärna (`karna_3011`)** | `[-209960, 6413580, -209560, 6413980]` | `[-209490, 6412060, -209110, 6412440]` |
| **Terrängspann (RH 2000)** | `-7,06` till `+19,71 m` (relief `26,77 m`) | `+56,26` till `+81,42 m` (relief `25,16 m`) |
| **Max lutning** | `87,22°` | `88,32°` |
| **Skyfall statisk max** | `6,5736 m` | `1,4771 m` |
| **Skyfall 2D max** | `3,0174 m` | `1,3849 m` |
| **M2 `intervall` (före → efter)** | `8,8654 m → 8,8654 m` (`53,251 s` hela steg 1) | `1,4771 m → 1,4771 m` (`38,597 s` hela steg 1) |
| **Dagsljus SVF medel** | `0,8709` | `0,8424` |
| **Soltimmar mark medel** | `8,347 h` | `7,502 h` |
| **VSC fasad medel** | `29,3 %` | `33,31 %` |
| **M2 `svf-intervall` (före → efter)** | `0,8475 → 0,8439` (`9,901 s` hela steg 2) | `0,8259 → 0,8229` (`8,293 s` hela steg 2) |
| **UTCI SMHI p95 (före → efter)** | `29,22 °C → 29,21 °C` (`1,154 s`) | `29,39 °C → 29,37 °C` (`1,039 s`) |
| **GYF (`profil="goteborg"`, före → efter)** | `0,237 → 0,235` | `0,343 → 0,342` |
| **Ekologi (`eca_fore_m2`, fläckar)** | `19 785,2 m²` (`6` fläckar, `barrskog-nacka`) | `208 431,7 m²` (`9` fläckar, `mindre-hackspett-nacka`) |
| **Buller Nord2000-CPU max LAeq (skiss)** | `76,93 dBA` | `70,7 dBA` |
| **Buller Baslinje `wgpu` max LAeq** | `76,8 dBA` (`18,4328 s` på Apple M4 Metal) | `70,65 dBA` (`8,4453 s` på Apple M4 Metal) |
| **Luft 3D LBM (`wgpu_metal_f32`)** | Vindförst. `0,201`, NOx max `58,325 µg/m³` | Vindförst. `0,211`, NOx max `20,867 µg/m³` |
| **Luft MKN dygn > 50 µg/m³ & `luft_skiss`** | `[151, 306]` dygn, NO2 `35,15 µg/m³` | `[1, 77]` dygn, NO2 `16,09 µg/m³` |
| **Rutt (kanter med risk)** | `1 / 12` kanter (`29,439 s`) | `2 / 12` kanter (`26,988 s`) |
| **Surrogat (`4` LHS × `statisk` + `2d`)** | `goteborg_haga_nya_allen_v1` (`30,982 s`) | `goteborg_guldheden_pilot_v1` (`22,42 s`; `troskel_slag` → `Osäkert: simulera i 2D`) |
| **Rapporter (M3, godkända)** | `buller`, `luft`, `samlad` + Markdown (`44,35 s`) | `buller`, `luft`, `samlad` + Markdown (`45,441 s`) |
| **Verifierade `run.json` / Total körtid** | **43** manifest / **`229,066 s`** | **43** manifest / **`189,25 s`** |

## Viktiga brasklappar och ansvarsgränser

Båda exempelprojekten kör Flodens faktiska deterministiska lösare och M3-rapportpipeline, inklusive uttryckliga osäkerhets- och metodbrasklappar för `buller` och `luft`:

- **Buller (`metodstatus = "skiss"`, `NORD2000_KONFORM = False`):** Testsvit grupp N är inte godkänd (33/80), beräkningen antar homogen atmosfär och får inte användas för formell riktvärdesprövning.
- **Luft (`metodstatus = "skiss"`, `cedval_validerad = False`):** 3D-lösaren saknar CEDVAL-vindtunnelvalidering och fotokemisk NO2-kemi; MKN-intervallet är en känslighetsgräns och inte ett statistiskt konfidensintervall.
- Detaljerad analys av kända brister och rekommenderade åtgärder finns i [`docs/buller-och-luft-brister.md`](../docs/buller-och-luft-brister.md).

## Reproducerbar körning och tester

```bash
# Kör respektive projekt från början till slut (auto-detekterar Apple Silicon Metal / CPU-reserv):
PYTHONPATH=src .venv/bin/python exempel/goteborg_haga_nya_allen/kor.py
PYTHONPATH=src .venv/bin/python exempel/goteborg_guldheden_dr_allard/kor.py

# Kör projektens E2E-svit (inklusive isolerad CPU-omkörning till tmp_path):
PYTHONPATH=src .venv/bin/python -m pytest -q tests/e2e/test_goteborg_exempel.py
```

## Leverans- och manifestöversikt

- Delad körmotor: [`exempel/goteborg_gemensamt.py`](goteborg_gemensamt.py)
- Indatabyggare (endast för återskapande av klippt CC0-indata): [`tools/klipp_goteborg_exempel_indata.py`](../tools/klipp_goteborg_exempel_indata.py)
- Haga: [`exempel/goteborg_haga_nya_allen/sammanfattning.json`](goteborg_haga_nya_allen/sammanfattning.json) · [`sammanfattning.md`](goteborg_haga_nya_allen/sammanfattning.md)
- Guldheden: [`exempel/goteborg_guldheden_dr_allard/sammanfattning.json`](goteborg_guldheden_dr_allard/sammanfattning.json) · [`sammanfattning.md`](goteborg_guldheden_dr_allard/sammanfattning.md)
