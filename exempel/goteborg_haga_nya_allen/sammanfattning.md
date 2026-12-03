# Sammanfattning: Göteborg – Haga och Nya Allén

- **Projekt-ID:** `goteborg-haga-nya-allen` (kommun: `goteborg`, EPSG:3011, RH 2000)
- **Karaktär:** Sluten kvartersstad, Rosenlundskanalen (markslag=8), Västlänkens schakt (-7,06 m RH 2000), parkstråk och tung stadstrafik på Nya Allén, Sprängkullsgatan och Vasagatan.
- **Licens:** CC0-1.0 / CC-BY-4.0 (SMHI) (`oppenhet.toml`: `oppen = true`, 0 stängda data)
- **Beräkningsenhet:** Apple M4 (Metal; wgpu / wgpu)
- **Total körtid:** 229.066 s (43 verifierade `run.json`-manifest)

## Viktiga metodbrasklappar (`buller` och `luft`)

> **Buller (`metodstatus = "skiss"`, `NORD2000_KONFORM = False`):** Testsvit grupp N är inte godkänd (33/80), Rust-kärnan antar homogen atmosfär och resultaten får inte användas för formell riktvärdesprövning. **Luft (`metodstatus = "skiss"`, `cedval_validerad = False`):** 3D-modellen saknar CEDVAL-vindtunnelvalidering och fotokemisk NO2-kemi; MKN-intervallet är en känslighetsgräns, inte en statistisk konfidens. Fullständig genomgång finns i [`docs/buller-och-luft-brister.md`](../../docs/buller-och-luft-brister.md).

## Uppmätta körresultat per domän

| Domän | Huvudmått (uppmätt vid körning) | Körtid (s) |
|---|---|---:|
| **Terräng & Geometri** | Höjdspann -7.06–19.71 m RH 2000 (relief 26.77 m), max lutning 87.22° | – |
| **Skyfall & Intervall (M2)** | Statisk max 6.5736 m, 2D max 3.0174 m; M2-intervall 8.8654 → 8.8654 m | 53.251 |
| **Dagsljus & SVF-intervall (M2)** | SVF medel 0.8709, soltimmar 8.347 h, VSC 29.3 %; SVF-intervall 0.8475 → 0.8439 | 9.901 |
| **Mikroklimat (UTCI)** | SMHI p95 (`Göteborg A` 2025): före 29.22 °C → efter 29.21 °C | 1.154 |
| **GYF (`profil="goteborg"`)** | Före 0.237 → efter 0.235 | – |
| **Ekologi (`barrskog-nacka`)** | ECA före 19785.2 m² → efter 19785.2 m² (6 fläckar; NMD 10 m + stadsgrönska kring Nya Allén och Hagakyrkan) | 1.641 |
| **Buller (skiss, ej Nord2000-konform)** | Nord2000-CPU max 76.93 dBA; Baslinje (wgpu) max 76.8 dBA (18.4328 s) | 44.056 |
| **Luft (skiss, ej CEDVAL-validerad)** | `wgpu` (`wgpu_metal_f32`): vindförst. max 0.201, 3D NOx max 58.325 µg/m³, luft_skiss NO2 35.15 µg/m³ | 13.805 |
| **Rutt (framkomlighet)** | 1/12 kanter med risk, max kumulativ sannolikhet 1.0 | 29.439 |
| **Surrogat (`goteborg_haga_nya_allen_v1`)** | 4 LHS-punkter × (`statisk` + `2d`), `dataset.parquet` | 30.982 |
| **Rapport (M3)** | Godkända & exporterade skissrapporter: `buller`, `luft`, `samlad` (.pdf/.docx/.json) + Markdown | 44.35 |

## Exporterade rapporter & `run.json`-manifest

- Bullerrapport: `rapport/buller/buller_skissrapport.pdf`, `rapport/buller/buller_skissrapport.docx`, `rapport/buller/rapport.json`
- Luftrapport: `rapport/luft/luft_skissrapport.pdf`, `rapport/luft/luft_skissrapport.docx`, `rapport/luft/rapport.json`
- Samlad rapport: `rapport/samlad/samlad_skissrapport.pdf`, `rapport/samlad/samlad_skissrapport.docx`, `rapport/samlad/rapport.json`

Samtliga `run.json`-manifest under `resultat/`:
- `resultat/buller/buller/efter/run.json`
- `resultat/buller/buller/fore/run.json`
- `resultat/buller/gpu_baslinje/run.json`
- `resultat/buller/run.json`
- `resultat/dagsljus/horisont/efter/mm_-209980_6413560/run.json`
- `resultat/dagsljus/horisont/fore/mm_-209980_6413560/run.json`
- `resultat/dagsljus/run.json`
- `resultat/dagsljus/skuggmask/efter/mm_-209980_6413560/run.json`
- `resultat/dagsljus/skuggmask/fore/mm_-209980_6413560/run.json`
- `resultat/dagsljus/soltimmar_fasad/efter/mm_-209980_6413560/run.json`
- `resultat/dagsljus/soltimmar_fasad/fore/mm_-209980_6413560/run.json`
- `resultat/dagsljus/soltimmar_mark/efter/mm_-209980_6413560/run.json`
- `resultat/dagsljus/soltimmar_mark/fore/mm_-209980_6413560/run.json`
- `resultat/dagsljus/soltimmar_sammanhangande/efter/mm_-209980_6413560/run.json`
- `resultat/dagsljus/soltimmar_sammanhangande/fore/mm_-209980_6413560/run.json`
- `resultat/dagsljus/svf_intervall/run.json`
- `resultat/dagsljus/svf_mark/efter/mm_-209980_6413560/run.json`
- `resultat/dagsljus/svf_mark/fore/mm_-209980_6413560/run.json`
- `resultat/dagsljus/vsc_fasad/efter/mm_-209980_6413560/run.json`
- `resultat/dagsljus/vsc_fasad/fore/mm_-209980_6413560/run.json`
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
- `resultat/skyfall/lutning/efter/mm_-209980_6413560/run.json`
- `resultat/skyfall/lutning/fore/mm_-209980_6413560/run.json`
- `resultat/skyfall/run.json`
- `resultat/skyfall/skyfall_2d/efter/run.json`
- `resultat/skyfall/skyfall_2d/fore/run.json`
- `resultat/skyfall/statisk/efter/run.json`
- `resultat/skyfall/statisk/fore/run.json`
- `resultat/surrogat/run.json`
- `resultat/utci/run.json`
