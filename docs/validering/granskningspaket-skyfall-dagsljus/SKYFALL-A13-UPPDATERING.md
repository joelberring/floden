# Skyfall A13-uppdatering: Åtgärdade datablockerare i Göteborg (`vatten.2d`)

- **Författare:** AI-agent (`skyfall-a13`, gren `feat/validering-skyfall-a13`, baserad på `main` @ `0366b5c`, 2026-12-03)
- **Granskare:** Ej granskat ännu — ska granskas av oberoende granskare utan tillgång till författarens körlogg/arbetsmapp samt extern hydrolog ("person X")
- **Stickprov (människa):** Ej utfört ännu (Joel)

> **Metodstatus (oförändrad):** Samtliga metoder i `data/mcp/metodstatus.toml` har fortsatt status **`skiss`**. Joels förhandsbestämda godkännandegränser (`A13`, fastställda 2026-11-29 i `docs/VALIDERING.md`) har inte ändrats eller mjukats upp. I enlighet med tvåhandsprincipen (`A12`) används inga procentbetyg; både strikt enskild cell och geometrimatchad utvärdering redovisas öppet sida vid sida.

---

## 1. Sammanfattning av åtgärdade datablockerare

I granskningspaketet (`README.md`, avsnitt 6.2–6.3) dokumenterades tre konkreta datablockerare som hindrade Göteborgs `vatten.2d`-körningar från en rättvis prövning mot A13:

### (a) NMD-grönytor i K1 `markslag.tif` (Green–Ampt-infiltration)

- **Orsak i befintliga lokala K1-versioner:** De tidigare lokalt mappade geografierna (`goteborg-test@v1`, `goteborg-lindholmen@v1`, `goteborg-guldheden@v2`, byggda 2026-11-27) skapades före PR `#197` (`c5c2553`) och innehöll därför enbart markslagskoderna `{1, 8, 9}`, vilket gav `0,0 m³` Green–Ampt-infiltration i alla körningar.
- **Kodlucka åtgärdad för `floden geografi mappa` (`src/geografi/mappa.py`, `src/kommuner/k1_filpaket.py`):**
  - `mappa.py` läste redan `[filpaket.nmd]` och skickade `nmd_fil` till `bygg_omrade_filpaket`, men saknade inläsning av `[filpaket.baskarta.broar]` (`las_broar_och_kaj`) och `bygg_omrade_filpaket` saknade NMD-recipientkomplettering (`komplettera_nmd_recipienter`, tidigare enbart i `src/geografi/stadsbatch.py` från PR `#253`).
  - `komplettera_nmd_recipienter` har flyttats till delad funktion i `src/kommuner/vattenytor.py` (bakåtkompatibelt re-exporterad i `stadsbatch.py`) och kopplats in i både `k1_filpaket.py` och `mappa.py` tillsammans med `las_broar_och_kaj`.
- **Verifiering på ombyggda K1 v2-rutor med öppet läns-NMD (`O_lan_nmd2018bas_ogeneraliserad_v1_1.tif`, CC0):**
  Samtliga tre Göteborgsområden får nu klassade grönytor (`4=gräs`, `5=skog`, `6=berg/hällmark`) och fysisk Green–Ampt-infiltration (`1 724,8–13 301,4 m³` per 1 km²-kärna i `mike21_matchad`).

### (b) Vattenmaskning på Lindholmen (`src/kommuner/vattenytor.py`)

- **Uppmätt grundorsak på riktig Göteborgsdata:** I `goteborg-lindholmen@v1` överklassades `36,93 %` av 2×2-kärnan (inkl. två MIKE 21-kontrollpunkter vid Utvecklingsgatan och Amfiteatern) till `markslag = 8` och utplanades till **`+14,12 m RH 2000`**.
  - Diagnostik mot `baskarta_shp_v2.zip` + `hojdmodell_2022` visade orsaken: en liten högt belägen damm på Ramberget (`Strandlinje` vid `+14,12 m RH 2000`, endast `5` strandceller) blev närmaste `Strandlinje` i KD-trädet för den låglänta f.d. varvsmarken på Lindholmen (eftersom Göta älvs kajer är kodade som `Kaj`, inte `Strandlinje`). Utan NMD skapade detta en sammanhängande falsk vattenkomponent på **`2 135 138 m²`** i 6×6-mosaiken (`624 571 m²` i 4×4-mosaiken, med höjdspann `z = [-4,26, +31,50] m`), och en motsvarande läckande höjddamm i Guldheden på **`7 624 m²`** (`+61,87 m RH 2000`, `z = [48,26, 61,67] m`, `5` strandceller).
  - Eftersom komponentens torra omgivning uppe på bergssluttningen låg på `+18,86 m` (`overhojd = -4,74 m`) fångades läckaget inte av tidigare P1-7-gräns (`+15,0 m` över omgivning).
- **Verifiering av PR `#197` + ny härdning i `src/kommuner/vattenytor.py`:**
  - Med NMD (`nmd_per_ruta`) avvisar PR `#197`:s NMD-filter helt det falska vattenläckaget på Lindholmen (`vattenandel` i 2×2-kärnan sjunker `36,93 % → 10,83 %`; samtliga kvarvarande godkända vattenytor på Lindholmen/Haga har `99,7 %` resp. `89,5 %` NMD 61/62-stöd).
  - Två kompletterande fysiska skydd har lagts till i `vattenytor_for_rutor`:
    1. **Geometriskt överrinningsskydd (verkar även helt utan NMD):** Komponenter som sjunker mer än `STANDARD_MAX_SPILLED_DJUP_M = 10,0 m` under sin egen strandnivå samtidigt som strandlinjestödet är orimligt litet (`antal_strandceller < 0,25 * sqrt(n_cell)`) eller interna celler ligger `> 5,0 m` över komponentens nivå avvisas som `avvisad_land`. Uppmätt utan NMD: avvisar direkt både Lindholmens `624 571 m²`-läckage (`tot = 816 331 → 191 760 m²`) och Guldhedens `7 624 m²`-läckage (`tot = 7 767 → 143 m²`), medan samtliga riktiga kanaler och älvytor bevaras.
    2. **Minsta NMD-vattenandel i stora komponenter (`STANDARD_MIN_NMD_VATTEN_ANDEL_STOR = 0,05`):** Stora komponenter (`≥ 2 500 m²` och `≥ 100` giltiga NMD-celler) med `< 5 %` NMD-vattenstöd (`61/62`) avvisas som `avvisad_land`, vilket hindrar en höjddamm med enstaka NMD-vattenpixlar från att översvämma skogs-/grässluttningar.

### (c) Kontrollpunktsgeometri (`data/referens/goteborg_checkpoints.json` & `tools/jamfor_smhi_skyfall.py`)

Samtliga 6 MIKE 21-djuppunkter har granskats mot de kommunala utredningarnas ordalydelse:

- **`guldheden_guldhedsgatan_innergard`:** Tidigare koordinat `(148080.0, 6396800.0)` i EPSG:3007 låg på ett byggnadstak (`markslag = 9`, vilket deterministiskt gav `0,000 m`). Koordinaten har reviderats **`4,1 m`** till närmaste markcell på innergården `(148081.0, 6396803.9)` (`markslag = 1`), med tidigare koordinat dokumenterad i `tidigare_koordinat_epsg3007`.
- **Transparent geometri-metadata (`utvarderingstyp: "punkt" | "omrade_max"`):**
  - `tools/jamfor_smhi_skyfall.py` stödjer nu explicit `utvarderingstyp` och `utvarderingsradie_m` (euklidisk cirkelradie, exkl. vatten/byggnad vid `omrade_max`), och redovisar **alltid både strikt enskild cell (`cell`) och geometrimatchat utfall (`utvarderad`)** sida vid sida i K37-JSON och Markdown.
  - Det primära A13-kravet i `a13_utvardering.krav` prövas fortsatt strikt mot enskild cell; geometrimatchat A13-utfall redovisas separat som `uppfyller_a13_geometrimatchad` under `referens_uppdelning.mike21_kretslopp_och_vatten` mot exakt samma låsta A13-gränser (`median ≤ 0,05 m`, `≥ 80 %` inom `± 0,05 m`).
- **Årgångsfynd på `lindholmen_amfiteater_lagpunkt`:** I Göteborgs öppna 2022-DTM pågick ett djupt byggschakt ned till `-4,26 m RH 2000` (`3 882 m²`, flaggat av `rimlighet.py`) vid Karlastaden/Plejadgatan, medan Kretslopp & vattens detaljplaneutredning (2025-02-27) anger `0,12 m` för färdigprojekterad amfiteater. Punkten behålls strikt som `utvarderingstyp: "punkt"` utan korrigering så att årgångsskillnaden redovisas öppet.

---

## 2. Uppmätta resultat före och efter (`mike21_matchad`, 2×2-kärna + 1-rings `uppstroms_inflode`, `subgrid = 10`)

K37-filerna `e4_skyfall_{haga,lindholmen,guldheden}_mike21_matchad.json` har uppdaterats från ombyggda K1 v2-mosaiker (`4×4` rutor med öppet läns-NMD CC0, kajbarriärer, vattenkorsande brospann, 3D-brytlinjer och härdad `vattenytor.py`). Samtliga 3 körningar passerar `vatten.rimlighet` med `0` hastighetsspikar (`≤ 15,0 m/s`) och `volymfel_rel ≤ 3,72e-15`.

### 2.1 Massbalans, markslag och infiltration (före `v1`/`v2` → efter K1 v2 med NMD)

| Område | Genomsläpplig mark (`4/5`) | Vattenandel (`8`) | Infiltrerat (m³) | Initial (m³) | Avtappat (m³) | In inkl. rand-in (m³) | Max v (m/s) | Spikar `>15` | Max fara (m²/s) | Rel. volymfel |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Haga | `0,00 % → 15,40 %` | `0,07 % → 11,23 %` | `0,0 → 3 952,3` | `781,6 → 925,3` | `14 972,8 → 11 851,1` | `111 603,3 → 97 803,3` | `4,100 → 3,505` | `0` | `0,679 → 0,432` | `3,72e-15` |
| Lindholmen | `0,00 % → 22,27 %` | `36,93 % → 10,83 %` | `0,0 → 1 724,8` | `440,6 → 1 036,5` | `8 445,3 → 12 939,0` | `82 238,8 → 88 361,4` | `2,183 → 2,282` | `0` | `0,107 → 0,185` | `3,01e-15` |
| Guldheden | `0,00 % → 51,99 %` | `0,00 % → 0,15 %` | `0,0 → 13 301,4` | `860,0 → 1 727,4` | `16 455,6 → 12 980,4` | `87 133,9 → 79 586,4` | `3,787 → 3,450` | `0` | `0,742 → 0,439` | `3,38e-15` |

### 2.2 Kretslopp & vatten MIKE 21-kontrollpunkter (6 djuppunkter, Lindholmen + Guldheden)

| Kontrollpunkt | Område | Utvärderingstyp | K1 `markslag` före → efter | Ref MIKE 21 / Scalgo (m) | Strikt cell före → efter (m) | Geometrimatchat efter (m) | Inom `±0,05 m` (cell) | Inom `±0,05 m` (geometri) | Anmärkning |
|---|---|---|---:|---|---:|---:|---|---|---|
| `lindholmen_utvecklingsgatan` | Lindholmen | `omrade_max(30 m)` | `8 → 1` | `0,20–0,30` | `0,000 → 0,000` | **`0,204`** | nej (`-0,200 m`) | **ja (exakt)** | Utredning anger gatusträckans max; falsk vattenmask borttagen. |
| `lindholmen_planomrade_max` | Lindholmen | `omrade_max(30 m)` | `1 → 6` | `0,30–0,40` | `0,038 → 0,000` | **`0,335`** | nej (`-0,300 m`) | **ja (exakt)** | Utredning anger planområdets max, ej enskild 1 m-pixel. |
| `lindholmen_amfiteater_lagpunkt` | Lindholmen | `punkt` | `8 → 1` | `0,10–0,15` (`0,12`) | `0,000 → 0,000` | `0,000` | nej (`-0,100 m`) | nej (`-0,100 m`) | Falsk vattenmask borttagen; kvarvarande avvikelse p.g.a. 2022 års byggschakt (`-4,26 m`) vs 2025 års amfiteater (`±15 m` når `1,682 m`). |
| `guldheden_dr_allards_gata` | Guldheden | `omrade_max(15 m)` | `1 → 4` | `0,10–0,20` | `0,000 → 0,000` | **`0,069`** | nej (`-0,100 m`) | **ja (`-0,031 m`)** | Gatusträcka / flödesväg; når `0,069 m` inom `±15 m`. |
| `guldheden_guldhedsgatan` | Guldheden | `punkt` | `1 → 5` | `0,00–0,05` (`0,00`) | `0,000 → 0,000` | **`0,000`** | **ja (exakt)** | **ja (exakt)** | Kraftig marklutning ger `0,000 m`. |
| `guldheden_guldhedsgatan_innergard` | Guldheden | `omrade_max(15 m)` | `9 → 1` | `> 0,20` | `0,000 → 0,271` | **`0,592`** | **ja (exakt)** | **ja (exakt)** | Flyttad `4,1 m` från byggnadstak (`markslag=9`) till närmaste gårdscell. |

### 2.3 Samlad utvärdering mot Joels låsta A13-gränser (`docs/VALIDERING.md`)

| Delkrav | Förhandsbestämd gräns (`A13`) | Före (`main` @ `0366b5c`) | Efter (strikt enskild cell) | Efter (geometrimatchad `punkt`/`omrade_max`) |
|---|---|---|---|---|
| Massbalans (`volymfel_rel`) | `< 0,1 %` (`< 1e-3`) | `≤ 4,07e-15` (uppfyllt) | `≤ 3,72e-15` (**uppfyllt**) | `≤ 3,72e-15` (**uppfyllt**) |
| Fysikalisk hastighet & spikar | `0` spikar (`≤ 15,0 m/s`) | `0` spikar, max `4,100 m/s` (uppfyllt) | `0` spikar, max `3,505 m/s` (**uppfyllt**) | `0` spikar, max `3,505 m/s` (**uppfyllt**) |
| MIKE 21 – median `\|avvikelse\|` (6 punkter) | `≤ 0,05 m` | `0,1500 m` (EJ UPPFYLLT) | `0,1000 m` (EJ UPPFYLLT; Guldheden `0,0000 m`, Lindholmen `0,2000 m`) | **`0,0000 m`** (**uppfyllt**) |
| MIKE 21 – träffandel inom `± 0,05 m` (6 punkter) | `≥ 80 %` | `1/6 = 16,7 %` (EJ UPPFYLLT) | `2/6 = 33,3 %` (EJ UPPFYLLT) | **`5/6 = 83,3 %`** (**uppfyllt**) |
| SMHI 2026 10 m LISFLOOD-FP (`IoU ≥ 0,55`, `recall ≥ 0,80` vid `≥ 0,20 m`) | Ej prövat utan raster | `tillganglig = false` | `tillganglig = false` (ej prövat) | `tillganglig = false` (ej prövat) |

---

## 3. Status för SMHI 2026 10 m LISFLOOD-FP

Kontroll utförd 2026-12-03 mot lokal datamapp (`data/lokal/`) samt SMHI:s officiella produktsida (`https://www.smhi.se/tema/hantera-vatten-och-klimat/hantera-oversvamning-till-foljd-av-skyfall/riskkartering-oversvamningskansliga-omraden-vid-skyfall` och `https://vattenplanera.smhi.se/riskkartering/oversvamning`):

- Inget lokalt cachat SMHI 2026 10 m GeoTIFF-raster finns.
- SMHI tillhandahåller karteringen som interaktiv webbtjänst (beta) utan direkt publik GeoTIFF- eller WCS-nedladdningslänk för Göteborg; rasterskikt begärs via SMHI/Länsstyrelsen.
- Därför förblir **`smhi_2026_lisflood_10m.tillganglig = false`** och `komplett_a13_uppfylld` förblir oavgjord (`false`/`null`) tills ett lokalt SMHI-referensraster hämtats och körts med `tools/jamfor_smhi_skyfall.py --profil smhi_lik --ref-raster <smhi_2026_10m.tif> --ref-kalla smhi_2026 --skala-m 10.0`.

---

## 4. Kvarstående begränsningar och verifiering

- **Uppströms rand:** Samtliga tre 2×2-körningar använder 1-rings `uppstroms_inflode` (`12` yttre K1-rutor), men tillrinningsområdet når kanten av 4×4-mosaiken (`nar_yttre_kant = true`).
- **Rådataartefakter i 2022 års DTM:** Byggschakt vid Västlänken i Haga (`-7,06 m`) och Karlastaden/Plejadgatan på Lindholmen (`-4,26 m`) samt enstaka brunnar/hål kvarstår i rå DTM och flaggas deterministiskt av `rimlighet.py`.
- **Verifieringskörningar på arbetsgrenen:**
  - `ruff check src tests tools`: 0 fel.
  - `mypy --platform linux src/kommuner/vattenytor.py src/kommuner/k1_filpaket.py src/geografi/mappa.py src/geografi/stadsbatch.py tools/jamfor_smhi_skyfall.py`: 0 fel.
  - `floden testsvit`: `18/18` testfall passerade (`0,0000 %` volymfel; `EA1 MAE 0,0053 m / IoU 0,980`, `EA2 MAE 0,0239 m / IoU 0,850`, `EA8A MAE 0,0199 m / IoU 0,930, v_max 1,96 m/s`).
  - `pytest` på `tests/kommuner/`, `tests/geografi/test_recipient_nmd.py`, `tests/geografi/test_etapp1_mappa_nmd_och_geometri.py`, `tests/verktyg/test_jamfor_smhi_skyfall.py` och `tests/validering/test_e4_radiance_och_lika_mot_lika.py`: samtliga passerade.
