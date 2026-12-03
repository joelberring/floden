# Göteborg – Guldheden och Doktor Allards Gata (öppet helhetsexempel)

Detta är ett helt öppet, självförsörjande och deterministiskt exempelprojekt för Floden över **Guldheden / Doktor Allards Gata / Doktor Fries Torg** i Göteborg (`EPSG:3011`, höjdsystem `RH 2000`).

Samtliga indata under `indata/` är klippta från öppna källor (`CC0-1.0` / `CC-BY-4.0`) så att exemplet körs utan lokal datakatalog och utan stängda underlag.

## Områdets karaktär och öppna indata

- **Utbredning (EPSG:3011):**
  - Hela K1-rutan (`mm_-209500_6412050`): `[-209500, 6412050, -209100, 6412450]` (`400 × 400 m`, 1 m cellstorlek)
  - Kärna (`karna_3011`): `[-209490, 6412060, -209110, 6412440]` (`380 × 380 m`)
- **Terräng och markanvändning:** Brant kuperad urbergsterräng (`25,16 m` relief i delrutan, `+56,26` till `+81,42 m RH 2000`; `~37 m` på den omgivande 500 m-rutan) med **138 byggnadspolygoner** samt **78 239** inbrända **NMD 10 m**-celler längs Guldhedens gröna stråk.
- **Ekologisk referens:** Kopplar till öppet NMD-underlag med Göteborgs-nätverkets referenskälla (`data/ekologi/natverk/mindre-hackspett-goteborg-2023.toml`, Göteborgs Stad 2023:11) samt Flodens inbyggda nätverk `mindre-hackspett-nacka`.
- **Trafik (`indata/trafiksegment.json`):** Uppmätta ÅMVD, tung andel och hastigheter från Göteborgs Stads öppna trafikmängdskatalog (`data/referens/goteborg_trafikmangder_amvd.csv`) på **Doktor Allards Gata** (`4 900` fordon/dygn, `10 %` tung trafik, `37 km/h`; norra delen `2 500` fordon/dygn, `8 %` tung trafik, `48 km/h`) och **Doktor Fries Torg-stråket** (`2 100` fordon/dygn).
- **Väder och bakgrundsluft (`indata/vader_luft/`):** Öppna SMHI-data för station **71420 Göteborg A** (2025, `8 760` timmar `vader_vind.csv`, `utci_sommar.json` sommar-p95 samt `bakgrund_luft.json`).
- **Ritat förslag och surrogat-designrum:** Nytt bostadshus (`12 m`, entré `69,90 m RH 2000`) vid Doktor Fries Torg-stråket, `2,5 m` mur längs Doktor Allards Gata (`E = -209440`) samt fullt LHS-surrogat-designrum från `tools/kor_surrogat_pilot.py` (`bygg_guldheden_designrum`).

## Köra exemplet lokalt

```bash
# Med automatiskt val av GPU (wgpu / Metal på Apple Silicon) eller CPU-reserv:
PYTHONPATH=src .venv/bin/python exempel/goteborg_guldheden_dr_allard/kor.py

# Isolerad körning till valfri målmapp (utan att ändra incheckade resultat):
PYTHONPATH=src .venv/bin/python exempel/goteborg_guldheden_dr_allard/kor.py --utdata-rot ./ut_guldheden --enhet cpu
```

## Täckta Floden-domäner i `kor.py`

1. **Skyfall & Geometri + M2 `intervall`:** `vatten.statisk_fyllning` (`dahlstrom-2010`, 100 år), `vatten.dynamik`, `vatten.2d`, `geometri.lutning` samt osäkerhetsintervall före/efter ritat förslag (`POST /api/analys/intervall`).
2. **Dagsljus & Sol + M2 `svf-intervall`:** Alla 7 K21-lösare och SVF-osäkerhetsintervall.
3. **Mikroklimat (UTCI):** Sommar-värmestress (`forval="platsens_smhi_p95"`) före och efter förslag.
4. **Ekologi & GYF:** `ekologi.konnektivitet` (`mindre-hackspett-nacka` på klippt NMD 10 m) samt Göteborgs grönytefaktor (`profil="goteborg"`).
5. **Buller (skiss):** `buller.nord2000` (Rust/CPU) och `buller.baslinje` (`wgpu` Metal på Apple M4 med CPU-reserv) samt webb-API:et `/api/analys/buller`.
6. **Luft (skiss):** D3Q19 LBM `luft.vindkomfort` + `luft.halt` (`wgpu` / `numpy`), `luft.mkn` och `POST /api/analys/luft_skiss`.
7. **Rutt:** Kumulativ framkomlighetsrisk längs vägnätet via `POST /api/rutt`.
8. **Surrogat:** `bygg_guldheden_designrum` + `LatinHypercubeUrval(slumpfro=42)` utvärderad med både `FlodenMotor("statisk")` och `FlodenMotor("2d")` → `resultat/surrogat/dataset.parquet`.
9. **Rapport (M3):** Kontrollerade och exporterade skissrapporter (`.pdf`, `.docx`, `rapport.json`, Markdown) för `buller`, `luft` och `samlad`.

## Viktiga metodbrasklappar (`buller` och `luft`)

- **Buller (`metodstatus = "skiss"`, `NORD2000_KONFORM = False`):** Testsvit grupp N är inte godkänd (33/80), beräkningen antar homogen atmosfär och får inte användas för formell riktvärdesprövning.
- **Luft (`metodstatus = "skiss"`, `cedval_validerad = False`):** Saknar CEDVAL-vindtunnelvalidering och fotokemisk NO2-kemi i 3D-lösaren; MKN-intervallet är en känslighetsgräns, inte en statistisk konfidens.
- Fullständig genomgång finns i [`docs/buller-och-luft-brister.md`](../../docs/buller-och-luft-brister.md).

Se även [`sammanfattning.md`](sammanfattning.md) och [`../GOTEBORG_SAMMANFATTNING.md`](../GOTEBORG_SAMMANFATTNING.md) för uppmätta körvärden.
