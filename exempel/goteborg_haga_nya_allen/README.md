# Göteborg – Haga och Nya Allén (öppet helhetsexempel)

Detta är ett helt öppet, självförsörjande och deterministiskt exempelprojekt för Floden över centrala **Haga / Nya Allén / Rosenlundskanalen** i Göteborg (`EPSG:3011`, höjdsystem `RH 2000`).

Samtliga indata under `indata/` är klippta från öppna källor (`CC0-1.0` / `CC-BY-4.0`) så att exemplet körs utan lokal datakatalog och utan stängda underlag.

## Områdets karaktär och öppna indata

- **Utbredning (EPSG:3011):**
  - Hela K1-rutan (`mm_-209980_6413560`): `[-209980, 6413560, -209540, 6414000]` (`440 × 440 m`, 1 m cellstorlek)
  - Kärna (`karna_3011`): `[-209960, 6413580, -209560, 6413980]` (`400 × 400 m`)
- **Terräng och markanvändning:** Sluten stenstad kring Haga och Hagakyrkan med **138 byggnadspolygoner**, öppen vattenyta längs **Rosenlundskanalen** (`markslag = 8`), Västlänkens öppna schakt ned till **`-7,06 m RH 2000`** (total relief `26,77 m` upp till `+19,71 m`), samt inbränd **NMD 10 m** park-/trädgrönska (57 200 celler).
- **Trafik (`indata/trafiksegment.json`):** Uppmätta ÅMVD-sträckor från Göteborgs Stads öppna trafikmängdskatalog (`data/referens/goteborg_trafikmangder_amvd.csv`) på **Nya Allén** (`7 700` och `10 000` fordon/dygn, `9 %` tung trafik, `44 km/h`), **Sprängkullsgatan** (`11 700` fordon/dygn, `9 %` tung trafik, `44 km/h`) och **Vasagatan** (`6 900` fordon/dygn, `12 %` tung trafik, `20 km/h`).
- **Väder och bakgrundsluft (`indata/vader_luft/`):** Öppna SMHI-data för station **71420 Göteborg A** (2025, `8 760` timmar `vader_vind.csv`, `utci_sommar.json` sommar-p95 samt `bakgrund_luft.json` med `NO2 = 9,959 µg/m³`).
- **Ritat förslag i exemplet:** Nytt flerbostadshus (`15 m`, entré `9,10 m RH 2000`) i gårds-/parkstråket vid Hagakyrkan samt `3 m` bullermur söder om Nya Allén.

## Köra exemplet lokalt

```bash
# Med automatiskt val av GPU (wgpu / Metal på Apple Silicon) eller CPU-reserv:
PYTHONPATH=src .venv/bin/python exempel/goteborg_haga_nya_allen/kor.py

# Isolerad körning till valfri målmapp (utan att ändra incheckade resultat):
PYTHONPATH=src .venv/bin/python exempel/goteborg_haga_nya_allen/kor.py --utdata-rot ./ut_haga --enhet cpu
```

## Täckta Floden-domäner i `kor.py`

1. **Skyfall & Geometri + M2 `intervall`:** `vatten.statisk_fyllning` (`dahlstrom-2010`, 100 år), `vatten.dynamik`, `vatten.2d`, `geometri.lutning` samt osäkerhetsintervall före/efter ritat förslag (`POST /api/analys/intervall`).
2. **Dagsljus & Sol + M2 `svf-intervall`:** Alla 7 K21-lösare (`horisont`, `svf_mark`, `soltimmar_mark`, `soltimmar_sammanhangande`, `soltimmar_fasad`, `vsc_fasad`, `skuggmask_vid_klockslag`) och osäkerhetsintervall för SVF.
3. **Mikroklimat (UTCI):** Sommar-värmestress (`forval="platsens_smhi_p95"`) före och efter förslag.
4. **Ekologi & GYF:** `ekologi.konnektivitet` (`barrskog-nacka` på klippt NMD 10 m) samt Göteborgs grönytefaktor (`profil="goteborg"`).
5. **Buller (skiss):** `buller.nord2000` (Rust/CPU) och `buller.baslinje` (`wgpu` Metal på Apple M4 med CPU-reserv) samt webb-API:et `/api/analys/buller`.
6. **Luft (skiss):** D3Q19 LBM `luft.vindkomfort` + `luft.halt` (`wgpu` / `numpy`), `luft.mkn` (med öppet SMHI-bakgrundsunderlag) och `POST /api/analys/luft_skiss`.
7. **Rutt:** Kumulativ framkomlighetsrisk längs vägnätet via `POST /api/rutt`.
8. **Surrogat:** `ParametriseradMall` (`goteborg_haga_nya_allen_v1`) + `LatinHypercubeUrval(slumpfro=42)` utvärderad med både `FlodenMotor("statisk")` och `FlodenMotor("2d")` → `resultat/surrogat/dataset.parquet`.
9. **Rapport (M3):** Kontrollerade och exporterade skissrapporter (`.pdf`, `.docx`, `rapport.json`, Markdown) för `buller`, `luft` och `samlad`.

## Viktiga metodbrasklappar (`buller` och `luft`)

- **Buller (`metodstatus = "skiss"`, `NORD2000_KONFORM = False`):** Testsvit grupp N är inte godkänd (33/80), beräkningen antar homogen atmosfär och får inte användas för formell riktvärdesprövning.
- **Luft (`metodstatus = "skiss"`, `cedval_validerad = False`):** Saknar CEDVAL-vindtunnelvalidering och fotokemisk NO2-kemi i 3D-lösaren; MKN-intervallet är en känslighetsgräns, inte en statistisk konfidens.
- Fullständig genomgång finns i [`docs/buller-och-luft-brister.md`](../../docs/buller-och-luft-brister.md).

Se även [`sammanfattning.md`](sammanfattning.md) och [`../GOTEBORG_SAMMANFATTNING.md`](../GOTEBORG_SAMMANFATTNING.md) för uppmätta körvärden.
