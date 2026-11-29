# Externt tekniskt granskningspaket: Skyfall och dagsljus i Floden (Etapp 4)

- **Författare:** AI-agent (`e4-validering`), kodversion `3e668e2` (2026-11-29)
- **Granskare:** Ej granskat ännu — ska granskas av oberoende modell av annan leverantör (utan tillgång till författarens körlogg/arbetsmapp) samt extern hydrolog / dagsljusexpert ("person X")
- **Stickprov (människa):** Ej utfört ännu (Joel)

> **Metodstatus (oförändrad):** Samtliga beräkningsmetoder i `data/mcp/metodstatus.toml` har status **`skiss`**. Detta paket är ett sakligt besluts- och granskningsunderlag. Ingen metod flyttas till `rapport` utan extern fackgranskning ("person X") och Joels uttryckliga beslut. I enlighet med tvåhandsprincipen (`docs/VALIDERING.md`, `A12`) används inga procentbetyg.

---

## 1. Syfte och avgränsning

Detta paket samlar deterministiska, reproducerbara mätresultat och kända begränsningar för Flodens två kärndomäner på enbart öppna data (0 personuppgifter, 0 stängd kommunal baskarta):

1. **Skyfall (`vatten.statisk_fyllning`, `vatten.dynamik`, `vatten.2d`):**
   - `vatten.2d` löser 2D gruntvattenekvationer med lokal tröghet enligt Bates m.fl. (2010), takavrinning (`takvatten`), valfria cellvisa sänktermer (`tvad.kalltermer`: initial ytmagasinering, implicit Green–Ampt-infiltration och ledningsavtappning), valfri 1D-rännstenskoppling och massbevarande uppströms randinflöde `Q(t)`.
   - Cellcentrumhastigheter beräknas sedan PR `#213` (2026-11-29) **kantkonsistent** ($u_x = q_x / h_{\text{flow},x}$, $u_y = q_y / h_{\text{flow},y}$, `H_VEL_MIN_M = 2 mm`) i både Python och Rust (bitidentiskt) och skyddas av deterministisk rimlighetskontroll (`src/vatten/rimlighet.py`, tak `15,0 m/s`, artefaktflaggor för schakt `< -1,0 m RH 2000` och extremdjup `> 2,0 m` utanför vattenytor).
2. **Dagsljus (`dagsljus.svf_mark`, `dagsljus.vsc_fasad`, `dagsljus.soltimmar_mark`):**
   - Räknar **direkt himmelsljus och direkt sol** (0 interreflektioner) över ett 2,5D-prismafält (DSM från K1 v2 `terrang.tif` + platta tak på `takhojd_rh2000` ur `byggnader.gpkg`).
   - VSC följer BRE:s definition under CIE mulen himmel med sluten inre integral $I(h)$ och mittpunktskvadratur över fasadens halvplan; solposition följer NOAA/Meeus (uppmätt avvikelse ≤ 0,016° mot NREL SPA). Reflekterat ljus och invändig dagsljusfaktor (DF) ingår inte.

All intern beräkning sker i SWEREF 99 18 00 (`EPSG:3011`, höjd RH 2000). För Göteborg (publiceringszon `EPSG:3007`) medför detta ett känt projektionsskalfel på ca `+0,16 %` i längd och `+0,32 %` i yta.

---

## 2. Analytiska och standardiserade facittest (`floden testsvit`, 2026-11-29 @ `3e668e2`)

Samtliga körningar nedan är nymätta på `3e668e2`:

- **Syntetiska fall & EA-benchmark (`floden testsvit`):** **`18/18` passerade** (`volymfel_rel = 0,0000 %`):
  - `A0–A13` + `A5b`: `15/15` godkända (`A5b` 0°/20°/45° rotationsinvarians ≤ `3,7 %`, `A10–A12` sluten gård graf/dynamik/2D `≤ 1,3e-6 m`).
  - `EA1` (sänka över tröskel): maxdjup `0,405 m`, `MAE = 0,0053 m`, `IoU = 0,980`.
  - `EA2` (4×4 sänknät, hybrid vs full 2D): maxdjup `0,577 m`, `MAE = 0,0239 m`, maxdiff `0,1172 m`, `IoU = 0,850`.
  - `EA8A` (urbant regn, hybrid+subgrid f=2 vs full 2D): maxdjup `0,557 m`, `MAE = 0,0199 m`, `IoU = 0,930`, `v_max = 1,96 m/s`, `fara_max = 0,191 m²/s`.
- **Analytisk 2D-våg, Hunter m.fl. 2005 (`floden testsvit --grupp D`):** `GODKÄND`:
  - `D1` (friktionsdominerad, `Fr ≈ 0,1`): `RMSE` faller monotont vid rutnätsförfining `dx = 20 / 10 / 5 m`:
    - vid `t = 1 800 s`: `0,0199 → 0,0125 → 0,0071 m` (`volymfel ≤ 3,5e-16`),
    - vid `t = 3 600 s`: `0,0177 → 0,0105 → 0,0053 m` (`volymfel ≤ 1,2e-15`).
  - `D2` (Bates 2010, `Fr ≈ 0,4`, upplysning utanför tröghetsfri approximation): `RMSE = 0,0590 m`.
- **Dagsljus analytiskt (`floden testsvit --grupp E`):** **`7/7` passerade**:
  - `E1` fri plan (VSC 39,62 %, SVF 1): `2,49e-6` (`≤ 3e-6`),
  - `E2` oändlig vägg: `3,33e-16 rad`,
  - `E3` gaturum SVF mot Oke: `9,21e-15`,
  - `E4` gaturum VSC mot kvadratur: `2,32e-6`,
  - `E5` skuggstudie mot oberoende strålgång (`K = 512`): medelfel `0,0119 h` (`≤ 0,03 h`),
  - `E6`/`E7` monotonicitet och påverkansradie: `0,0 h`.

---

## 3. Verifiering av 2D-hastighetsfixen (PR `#213`) — före och efter

Tidigare (T09b 2026-11-27) gav `q_mag / max(h_före, h_efter)` ned till `0,1 mm` ofysikaliska hastighetsspikar (`75–2 089 m/s`) vid branta kanter och schakt, vilket samtidigt kollapsade CFL-tidssteget `dt`.

- **Kontrollerat schaktkantsfall (`2 m` brant kant, `dt_gap = 0,0006–0,002 s`, PR `#213`):** `416,67 m/s` → **`5,04 m/s`** (Python ↔ Rust bitidentiskt `< 1e-6`, `volymfel_rel < 1e-12`).
- **Skarpa Göteborgskörningar på exakt samma `2×2` K1-kärnor (`1000×1000 m`, `1 m` fin / `10 m` subgrid, 100-års CDS 60 min, `kf = 1,25`, `konservativ`):**

| Område (geografi) | Maxhastighet före (2026-11-27) | Maxhastighet efter (2026-11-29) | Spikar `> 15 m/s` efter | Tidssteg (före → efter) | Körtid (före → efter) | Rel. volymfel efter |
|---|---:|---:|---:|---:|---:|---:|
| Haga (`goteborg-test@v1`) | `267,16 m/s` | **`3,022 m/s`** | **`0`** | `31 552 → 6 481` | `129,7 s → 15,8 s` | `4,21e-15` |
| Lindholmen (`goteborg-lindholmen@v1`) | `74,60 m/s` | **`2,304 m/s`** | **`0`** | `16 990 → 4 277` | `53,8 s → 11,2 s` | `8,62e-15` |
| Guldheden (`goteborg-guldheden@v2`) | `2 089,22 m/s` | **`3,902 m/s`** | **`0`** | `49 206 → 7 226` | `229,1 s → 29,3 s` | `5,33e-17` |

---

## 4. Lika-mot-lika Skyfall i Göteborg (`A1`) mot förhandsbestämda gränser (`A13`)

Joels förhandsbestämda godkännandegränser (`A13`, fastställda 2026-11-29 före körning, `docs/VALIDERING.md`):
- `volymfel_rel < 0,1 %`, `0` hastighetsspikar (`≤ 15,0 m/s`)
- Mot **Kretslopp & vatten MIKE 21-kontrollpunkter**: medianavvikelse `≤ 0,05 m` och `≥ 80 %` inom angivet intervall `± 0,05 m`
- Mot **SMHI 2026 10 m LISFLOOD-FP** (`smhi_lik`): `IoU ≥ 0,55` och `recall ≥ 0,80` vid `≥ 0,20 m`

### 4.1 Samtliga skarpa 2D-körningar (`1000×1000 m`, `subgrid_faktor = 10`, K37 JSON)

| Område | Profil | Regn | Max djup (m) | Max v (m/s) | Spikar `>15` | Max fara (m²/s) | In (m³) | Avtappat (m³) | Initial (m³)\* | Infiltrerat (m³)\*\* | Rel. volymfel | Artefaktflaggor | K37 JSON |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| Haga | `konservativ` | 60 m, kf 1,25 (`68,19 mm`) | 10,561 | 3,022 | 0 | 0,484 | 68 190,9 | 0,0 | 0,0 | 0,0 | `4,21e-15` | 26 | `e4_skyfall_haga_konservativ.json` |
| Haga | `mike21_matchad` | 60 m, kf 1,25 (`68,19 mm`) | 10,540 | 3,027 | 0 | 0,453 | 68 190,9 | 3 324,2 | 9,2 | 0,0 | `3,52e-15` | 26 | `e4_skyfall_haga_mike21_matchad.json` |
| Haga | `smhi_lik` | 360 m, kf 1,2 (`101,44 mm`) | 15,693 | 3,009 | 0 | 0,634 | 101 441,3 | 0,0 | 163,1 | 0,0 | `6,81e-15` | 30 | `e4_skyfall_haga_smhi_lik.json` |
| Lindholmen | `konservativ` | 60 m, kf 1,25 (`68,19 mm`) | 3,359 | 2,304 | 0 | 0,117 | 68 190,9 | 0,0 | 0,0 | 0,0 | `8,62e-15` | 3 | `e4_skyfall_lindholmen_konservativ.json` |
| Lindholmen | `mike21_matchad` | 60 m, kf 1,25 (`68,19 mm`) | 3,356 | 2,263 | 0 | 0,114 | 68 190,9 | 2 397,0 | 10,9 | 0,0 | `2,27e-16` | 3 | `e4_skyfall_lindholmen_mike21_matchad.json` |
| Lindholmen | `smhi_lik` | 360 m, kf 1,2 (`101,44 mm`) | 3,370 | 2,357 | 0 | 0,117 | 101 441,3 | 0,0 | 190,9 | 0,0 | `6,74e-16` | 4 | `e4_skyfall_lindholmen_smhi_lik.json` |
| Guldheden | `konservativ` | 60 m, kf 1,25 (`68,19 mm`) | 12,455 | 3,902 | 0 | 0,824 | 68 190,9 | 0,0 | 0,0 | 0,0 | `5,33e-17` | 10 | `e4_skyfall_guldheden_konservativ.json` |
| Guldheden | `mike21_matchad` | 60 m, kf 1,25 (`68,19 mm`) | 12,434 | 3,893 | 0 | 0,821 | 68 190,9 | 1 559,5 | 9,8 | 0,0 | `2,61e-15` | 9 | `e4_skyfall_guldheden_mike21_matchad.json` |
| Guldheden | `smhi_lik` | 360 m, kf 1,2 (`101,44 mm`) | 18,510 | 3,898 | 0 | 0,813 | 101 441,3 | 0,0 | 175,3 | 0,0 | `1,26e-14` | 10 | `e4_skyfall_guldheden_smhi_lik.json` |

> **\* & \*\* Viktiga mätfynd (se avsnitt 6):** (1) `Infiltrerat = 0,0 m³` i alla körningar beror på att Göteborgs befintliga K1 `markslag.tif` endast innehåller klasserna `{1=hårdgjort, 8=vatten, 9=byggnad}` (inga NMD-grönytor `4/5/7` inbrända ännu). (2) De låga `Initial`- och `Avtappat`-volymerna (`9–191 m³` resp. `1 560–3 324 m³`) avslöjade en verklig subgrid-begränsning i `src/tvad/kalltermer.py` (verifierad separat i avsnitt 6.1).

### 4.2 Tredelad redovisning mot externa referenser

#### (a) Kretslopp & vatten MIKE 21-kontrollpunkter (`data/referens/goteborg_checkpoints.json`, profil `mike21_matchad`)

**Utfall mot A13:** **EJ UPPFYLLT i exakt cellavläsning** (`1/6 = 16,7 %` inom `± 0,05 m`, samlad medianavvikelse `0,15 m` över de 6 djuppunkterna i Lindholmen och Guldheden; krav: `≥ 80 %` och median `≤ 0,05 m`). Haga har inga MIKE 21-djuppunkter i filen (endast två terräng-/nivånoteringar).

| Kontrollpunkt | Område | K1 `markslag` i punkt | Ref MIKE 21 / Scalgo (m) | Floden cell (m) | `±15 m` max (m) | `±30 m` max (m) | Inom `±0,05 m` (cell) | Dokumenterad orsak |
|---|---|---:|---|---:|---:|---:|---|---|
| `lindholmen_utvecklingsgatan` | Lindholmen | `8` (vatten) | `0,20–0,30` | `0,000` | `0,147` | `0,212` | nej | Låglänt varvsmark överklassad till `markslag=8` i `goteborg-lindholmen@v1`; `±30 m` når `0,212 m` (inom ref). |
| `lindholmen_planomrade_max` | Lindholmen | `1` (mark) | `0,30–0,40` | `0,040` | `0,136` | `0,333` | nej | Utredningen anger *planområdets maximum*, ej enskild 1 m-pixel; `±30 m` når `0,333 m` (mitt i `0,30–0,40 m`). |
| `lindholmen_amfiteater_lagpunkt` | Lindholmen | `8` (vatten) | `0,10–0,15` (`0,12`) | `0,000` | `0,000` | `0,000` | nej | Hela amfiteaterområdet utplanat till `markslag=8` i `goteborg-lindholmen@v1`. |
| `guldheden_dr_allards_gata` | Guldheden | `1` (mark) | `0,10–0,20` | `0,000` | `0,053` | `0,053` | nej | Nominell punkt ligger på lutande vägsektion; lokala sänkor ligger längre nedströms. |
| `guldheden_guldhedsgatan` | Guldheden | `1` (mark) | `0,00–0,05` (`0,00`) | `0,000` | `0,578` | `1,256` | **ja (exakt)** | Kraftig marklutning ger `0,000 m` i gatupunkten. |
| `guldheden_guldhedsgatan_innergard` | Guldheden | `9` (byggnad) | `> 0,20` | `0,000` | `0,578` | `0,824` | nej | Nominell koordinat hamnar på takcell (`markslag=9`); innergården inom `±15 m` visar `0,578 m` (`> 0,20 m`). |

*Terrängnoteringar i Haga (`mike21_matchad`):* `haga_vastlanken_schakt` (`markslag=1`, `-7,06 m RH 2000`) fångar `5,176 m` vatten och flaggas korrekt av `rimlighet.py` som schaktartefakt; `haga_rosenlundskanalen` har `0,000 m` på strandkanten.

#### (b) SMHI 2026 10 m LISFLOOD-FP

**Utfall mot A13:** **EJ PRÖVAT (`tillganglig = false`)**. Inget lokalt nedladdat SMHI 2026 10 m GeoTIFF-raster finns i repot eller i lokal datamapp. När ett SMHI-raster laddas ned lokalt körs lika-mot-lika-jämförelsen (helst vid `subgrid_faktor = 1` efter åtgärd av fynd 6.1) med:

```bash
PYTHONPATH=src:. python tools/jamfor_smhi_skyfall.py \
  --geografi-rot data/lokal/geo --geografi goteborg-guldheden --geografi-version v2 \
  --rutor mm_-210000_6412000 mm_-209500_6412000 mm_-210000_6412500 mm_-209500_6412500 \
  --profil smhi_lik --omrade guldheden --subgrid-faktor 1 \
  --ref-raster /sökväg/smhi_2026_10m_guldheden.tif --ref-kalla smhi_2026 --skala-m 10.0 \
  --ref-punkter data/referens/goteborg_checkpoints.json \
  --ut-json utdata/smhi_lika_mot_lika_guldheden.json
```

#### (c) Äldre LstO-lågpunktskartering

Äldre Länsstyrelsen Västra Götaland-lågpunktskartering (`lsto_ytavrinning_lagpunkter_EXT`) är en **statisk 2 m NNH-lågpunktsanalys utan 3D-byggnader, takavrinning eller hydrodynamik**. Den redovisas enbart som kompletterande upplysning när den anges (`--ref-kalla lsto_lagpunkter`, `ar_fullvardigt_hydrodynamiskt_facit = false`) och ingår **inte** i A13-godkännandet.

---

## 5. Dagsljus mot öppen Radiance `rtrace` (`A5`)

K37-fil: `e4_dagsljus_haga_radiance.json` (körd med `tools/validera_radiance.py` på Haga `goteborg-test@v1`, egen ruta `mm_-210000_6413500` + 3 grannrutor).

- **Status mot Radiance (`rtrace`):** **`"jamford_mot_radiance": false`** — varken lokal `oconv`/`rtrace` i `PATH` eller körande Docker-daemon finns i arbetsmiljön. **A13-kraven för dagsljus mot Radiance är därför ännu ej prövade (`komplett_a13_uppfylld = null`).**
- **Verifierad `.rad`-export (100 % deterministisk, `validera_rad_fil = True`):**
  - `564` riktiga Haga-byggnader och terräng exporterade till `scen.rad` (`132 601` giltiga Radiance-polygoner: `125 000` mark, `7 037` vägg, `564` tak; `SHA-256 = 9a09ee980c45...`).
  - Ren lokal koordinatförskjutning (`origin_e = -210 500,0 m`, `origin_n = 6 413 500,0 m`, `origin_z = 0,0 m`) ger `float32`-säker geometri (`[-165,7, 1084,4] × [-22,2, 1026,5] m`).
  - CIE standard mulen himmel genererad som `sky_vsc.rad` + `cie_overcast.cal` ($E_{h,0} = 7\pi/9$) samt alternativ `sky_vsc_gensky.rad` (`!gensky 3 21 12 -c -B 1`).
- **Flodens verkliga mätvärden på exporterade sensorpunkter i Haga:**
  - **VSC (`300` giltiga K11-fasadpunkter `≥ 200`, av `600` kandidater; `39` inuti hinder bortfiltrerade):** min `0,26 %`, median `29,96 %`, medel `27,13 %`, max `39,63 %`.
  - **Direktsol (`250` markpunkter, lat `57,6985°`, lon `11,9621°`, `K = 180`, steg `10 min`):**
    - `2026-03-20`: min `0,00 h`, median `6,42 h`, medel `6,35 h`, max `11,67 h` (`72` solsteg över horisont).
    - `2026-06-21`: min `0,33 h`, median `13,00 h`, medel `11,93 h`, max `17,17 h` (`107` solsteg över horisont).

### Reproducerbar skarp Radiance-körning (på maskin med Radiance eller Docker)

```bash
PYTHONPATH=src:. python tools/validera_radiance.py \
  --geografi-rot data/lokal/geo --geografi goteborg-test --geografi-version v1 \
  --egen-ruta mm_-210000_6413500 \
  --grannrutor mm_-210000_6414000 mm_-210500_6413500 mm_-210500_6414000 \
  --omrade haga --mark-steg-m 4.0 --ut-katalog /tmp/radiance_haga \
  --ut-json utdata/e4_dagsljus_haga_radiance_skarp.json
```

Verktyget kör automatiskt `oconv` + `rtrace` (lokalt eller via `ladybugtools/radiance:latest`) och utvärderar mot Joels låsta A13-gränser (`VSC MAE ≤ 1,5`, `p95 ≤ 3,5`, `|bias| ≤ 1,0` procentenheter; `soltimmar MAE ≤ 0,25 h`, `p95 ≤ 0,50 h`). Alternativt kan externt körd `rtrace`-utdata matas tillbaka via `--extern-rtrace-json`.

---

## 6. Kända begränsningar och uppmätta fynd som måste lösas före statusbyte (`skiss → rapport`)

1. **Subgrid-sänktermer i `src/tvad/kalltermer.py` (uppmätt numeriskt fynd i Etapp 4):**
   På ett kontrollerat `40×40 m` sluttande plan (`dx = 1 m`, `68,19 mm` regn, `markslag = 1`) mättes:
   - `18 mm` initialförlust: `subgrid_faktor = 1` gav **`28,80 m³`** (exakt `0,018 × 1 600`), medan `subgrid_faktor = 10` gav **`0,29 m³`** (`1 %` av förväntat).
   - `20 mm/h` avtappning: `subgrid_faktor = 1` gav **`32,00 m³`** (exakt `0,020 × 1 600`), medan `subgrid_faktor = 10` gav **`0,68 m³`** (`2,1 %` av förväntat).
   Orsak: `SanktermTillstand.tillampa` skalar sänkvolymen med momentan våt delarea `vat_area` per grov cell och låser `initial_fylld_m` som djup per grov cell i stället för volym. Förlustmatchade jämförelser mot SMHI/MIKE 21 bör därför inte förlita sig på `subgrid_faktor > 1` förrän `kalltermer.py` rättats (varning tillagd i `tools/jamfor_smhi_skyfall.py`).
2. **Saknade grönyteklasser i Göteborgs K1 `markslag.tif`:**
   Samtliga lokala Göteborgs-K1-rutor innehåller enbart koderna `{1, 8, 9}`. NMD-grönytor (`4=gräs`, `5=skog`, `7=grus`) är ännu inte inbrända i `markslag.tif`, vilket ger `0,0 m³` Green–Ampt-infiltration även i gröna stadsdelar som Guldheden.
3. **Vattenmaskning (`vattenytor.py`) och kontrollpunktsgeometri i Göteborg:**
   På Lindholmen klassas låglänt varvsmark (inkl. två MIKE 21-kontrollpunkter) som `markslag = 8` (vattenyta), vilket nollställer vattendjupet där. I Guldheden ligger en kontrollpunktskoordinat i `goteborg_checkpoints.json` på en byggnad (`markslag = 9`). För rättvis MIKE 21-jämförelse krävs både justerad vattenmask på Lindholmen och verifierade punkt-/områdespolygoner för utredningarnas kontrollvärden.
4. **Rådataartefakter i 2022 års höjdmodell:**
   Västlänkens byggschakt (`-7,06 m RH 2000`) i Haga samt enstaka djupa hål/brunnar (upp till `10,56–15,69 m` djup i Haga och `12,45–18,51 m` i Guldheden) flaggas deterministiskt av `rimlighet.py`, men kvarstår i rå DTM.
5. **Modellbegränsningar:**
   - **Skyfall:** Inget kopplat 1D-ledningsnät (endast schablonavtappning `mm/h`); 2×2-körningarna ovan är körda med öppna ränder utan yttre tillrinning `Q(t)` in över 2×2-gränsen.
   - **Dagsljus:** 2,5D-prismor (platta tak, inga taksprång/balkonger/lutande tak), enbart direkt himmelsljus och direkt sol (inga mark-/fasadreflektioner, ingen invändig DF).
6. **Ej slutförda externa jämförelser:**
   Skarp `rtrace`-körning på Haga och skarp rasterjämförelse mot nedladdat SMHI 2026 10 m LISFLOOD-FP-raster återstår innan `A13` kan bedömas fullständigt.

---

## 7. Konkreta frågor till extern granskare ("person X")

1. **Hydrologi / Skyfall:** Är `vatten.2d`:s fysik (lokal tröghet, kantkonsistent hastighet, `H_VEL_MIN_M = 2 mm`, takavrinning och rimlighetstak `15 m/s`) tillräcklig för tidiga skedens skyfallsbedömning när (a) subgrid-sänktermer i `kalltermer.py`, (b) NMD-inbränning i `markslag.tif` och (c) Lindholmens vattenmask är åtgärdade — eller saknas ytterligare fysikkrav för `rapport`-status?
2. **Referensmetodik:** Är Joels förhandsbestämda A13-gränser (`≤ 0,05 m` median / `≥ 80 %` inom `± 0,05 m` mot MIKE 21, `IoU ≥ 0,55` / `recall ≥ 0,80` vid `≥ 0,20 m` mot SMHI 10 m) fackmässigt rimliga, och hur bör områdesmax i detaljplaneutredningar (t.ex. *"inom planområdet"*) matchas mot 1 m-raster utan godtycke?
3. **Dagsljus:** Är A13-gränserna mot Radiance `rtrace` (`VSC MAE ≤ 1,5`, `p95 ≤ 3,5`, `|bias| ≤ 1,0` procentenheter; `soltimmar MAE ≤ 0,25 h`, `p95 ≤ 0,50 h`) rimliga givet skillnaden mellan 2,5D raster-DSM (1 m) och kontinuerlig 3D-vektorgeometri i `.rad`?

---

## 8. Filer i detta granskningspaket

- `README.md` (denna sammanställning)
- `e4_skyfall_haga_{konservativ,mike21_matchad,smhi_lik}.json` (3 K37-dokument)
- `e4_skyfall_lindholmen_{konservativ,mike21_matchad,smhi_lik}.json` (3 K37-dokument)
- `e4_skyfall_guldheden_{konservativ,mike21_matchad,smhi_lik}.json` (3 K37-dokument)
- `e4_dagsljus_haga_radiance.json` (K37-dokument för `.rad`-export + Floden VSC/direktsol, `"jamford_mot_radiance": false`)
