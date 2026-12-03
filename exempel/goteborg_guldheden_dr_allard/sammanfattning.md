# Sammanfattning: Göteborg – Guldheden och Doktor Allards Gata

- **Projekt-ID:** `goteborg-guldheden-dr-allard` (kommun: `goteborg`, EPSG:3011, RH 2000)
- **Karaktär:** Brant kuperad urbergsterräng (25,16 m relief i delrutan 400×400 m, +56,26 till +81,42 m RH 2000; ~37 m på den omgivande 500 m-rutan), gröna ekologiska stråk, uppmätt tung trafikandel (8–10 %) och hastigheter (37–48 km/h) längs Doktor Allards Gata samt Guldhedens fulla surrogat-designrum.
- **Licens:** CC0-1.0 / CC-BY-4.0 (SMHI) (`oppenhet.toml`: `oppen = true`, 0 stängda data)
- **Beräkningsenhet:** Apple M4 (Metal; wgpu / wgpu)
- **Total körtid:** 189.25 s (43 verifierade `run.json`-manifest)

## Viktiga metodbrasklappar (`buller` och `luft`)

> **Buller (`metodstatus = "skiss"`, `NORD2000_KONFORM = False`):** Testsvit grupp N är inte godkänd (33/80), Rust-kärnan antar homogen atmosfär och resultaten får inte användas för formell riktvärdesprövning. **Luft (`metodstatus = "skiss"`, `cedval_validerad = False`):** 3D-modellen saknar CEDVAL-vindtunnelvalidering och fotokemisk NO2-kemi; MKN-intervallet är en känslighetsgräns, inte en statistisk konfidens. Fullständig genomgång finns i [`docs/buller-och-luft-brister.md`](../../docs/buller-och-luft-brister.md).

## Uppmätta körresultat per domän

| Domän | Huvudmått (uppmätt vid körning) | Körtid (s) |
|---|---|---:|
| **Terräng & Geometri** | Höjdspann 56.26–81.42 m RH 2000 (relief 25.16 m), max lutning 88.32° | – |
| **Skyfall & Intervall (M2)** | Statisk max 1.4771 m, 2D max 1.3849 m; M2-intervall 1.4771 → 1.4771 m | 38.597 |
| **Dagsljus & SVF-intervall (M2)** | SVF medel 0.8424, soltimmar 7.502 h, VSC 33.31 %; SVF-intervall 0.8259 → 0.8229 | 8.293 |
| **Mikroklimat (UTCI)** | SMHI p95 (`Göteborg A` 2025): före 29.39 °C → efter 29.37 °C | 1.039 |
| **GYF (`profil="goteborg"`)** | Före 0.343 → efter 0.342 | – |
| **Ekologi (`mindre-hackspett-nacka`)** | ECA före 208431.7 m² → efter 208431.7 m² (9 fläckar; Göteborg 2023:11 (mindre-hackspett-goteborg-2023.toml) + barrskog-nacka/adellov-nacka) | 2.672 |
| **Buller (skiss, ej Nord2000-konform)** | Nord2000-CPU max 70.7 dBA; Baslinje (wgpu) max 70.65 dBA (8.4453 s) | 29.895 |
| **Luft (skiss, ej CEDVAL-validerad)** | `wgpu` (`wgpu_metal_f32`): vindförst. max 0.211, 3D NOx max 20.867 µg/m³, luft_skiss NO2 16.09 µg/m³ | 13.42 |
| **Rutt (framkomlighet)** | 2/12 kanter med risk, max kumulativ sannolikhet 1.0 | 26.988 |
| **Surrogat (`goteborg_guldheden_pilot_v1`)** | 4 LHS-punkter × (`statisk` + `2d`), `dataset.parquet` | 22.42 |
| **Rapport (M3)** | Godkända & exporterade skissrapporter: `buller`, `luft`, `samlad` (.pdf/.docx/.json) + Markdown | 45.441 |

## Exporterade rapporter & `run.json`-manifest

- Bullerrapport: `rapport/buller/buller_skissrapport.pdf`, `rapport/buller/buller_skissrapport.docx`, `rapport/buller/rapport.json`
- Luftrapport: `rapport/luft/luft_skissrapport.pdf`, `rapport/luft/luft_skissrapport.docx`, `rapport/luft/rapport.json`
- Samlad rapport: `rapport/samlad/samlad_skissrapport.pdf`, `rapport/samlad/samlad_skissrapport.docx`, `rapport/samlad/rapport.json`

Samtliga `run.json`-manifest under `resultat/`:
- `resultat/buller/buller/efter/run.json`
- `resultat/buller/buller/fore/run.json`
- `resultat/buller/gpu_baslinje/run.json`
- `resultat/buller/run.json`
- `resultat/dagsljus/horisont/efter/mm_-209500_6412050/run.json`
- `resultat/dagsljus/horisont/fore/mm_-209500_6412050/run.json`
- `resultat/dagsljus/run.json`
- `resultat/dagsljus/skuggmask/efter/mm_-209500_6412050/run.json`
- `resultat/dagsljus/skuggmask/fore/mm_-209500_6412050/run.json`
- `resultat/dagsljus/soltimmar_fasad/efter/mm_-209500_6412050/run.json`
- `resultat/dagsljus/soltimmar_fasad/fore/mm_-209500_6412050/run.json`
- `resultat/dagsljus/soltimmar_mark/efter/mm_-209500_6412050/run.json`
- `resultat/dagsljus/soltimmar_mark/fore/mm_-209500_6412050/run.json`
- `resultat/dagsljus/soltimmar_sammanhangande/efter/mm_-209500_6412050/run.json`
- `resultat/dagsljus/soltimmar_sammanhangande/fore/mm_-209500_6412050/run.json`
- `resultat/dagsljus/svf_intervall/run.json`
- `resultat/dagsljus/svf_mark/efter/mm_-209500_6412050/run.json`
- `resultat/dagsljus/svf_mark/fore/mm_-209500_6412050/run.json`
- `resultat/dagsljus/vsc_fasad/efter/mm_-209500_6412050/run.json`
- `resultat/dagsljus/vsc_fasad/fore/mm_-209500_6412050/run.json`
- `resultat/ekologi/konnektivitet/efter/run.json`
- `resultat/ekologi/konnektivitet/fore/run.json`
- `resultat/ekologi/run.json`
- `resultat/gyf/run.json`
- `resultat/luft/halt/fore/run.json`
- `resultat/luft/mkn/fore/run.json`
- `resultat/luft/run.json`
- `resultat/luft/vindkomfort/fore/run.json`
- `resultat/rapport/markdown/buller_md/run.json`
- `resultat/rapport/markdown/luft_md/run.json`
- `resultat/rutt/run.json`
- `resultat/skyfall/dynamik/efter/run.json`
- `resultat/skyfall/dynamik/fore/run.json`
- `resultat/skyfall/intervall/run.json`
- `resultat/skyfall/lutning/efter/mm_-209500_6412050/run.json`
- `resultat/skyfall/lutning/fore/mm_-209500_6412050/run.json`
- `resultat/skyfall/run.json`
- `resultat/skyfall/skyfall_2d/efter/run.json`
- `resultat/skyfall/skyfall_2d/fore/run.json`
- `resultat/skyfall/statisk/efter/run.json`
- `resultat/skyfall/statisk/fore/run.json`
- `resultat/surrogat/run.json`
- `resultat/utci/run.json`
