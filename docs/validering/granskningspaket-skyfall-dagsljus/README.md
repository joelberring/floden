# Externt tekniskt granskningspaket: Skyfall och dagsljus i Floden (Etapp 4)

- **Författare:** AI-agent (`e4-validering`, kodversion `3e668e2`, 2026-11-29); skyfallskörningarna i avsnitt 4 och fynd 6.1 uppdaterade av `fix-k1-k2-k4-fysik` (Våg 4 PR A, 2026-11-29); skarp Radiance-validering i avsnitt 5 och fynd 6.6 uppdaterade av `dagsljus-a13` (kodversion `bac8970`, 2026-12-03: kontinuerlig närområdesterräng i `src/dagsljus/horisont.py` + `ruta.py` samt skarp `oconv`/`rtrace`-körning på `3×3` Haga)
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

### 4.1 Samtliga skarpa 2D-körningar (`1000×1000 m`, `subgrid_faktor = 10`, K4-rättade sänktermer + 1-rings `uppstroms_inflode`, K37 JSON)

Samtliga 9 körningar nedan är omkörda efter Våg 4 PR A med rättade subgrid-sänktermer (`K4`, aktiv grovcellsarea i `src/tvad/kalltermer.py`) och 1-rings uppströms randinflöde `Q(t)` (`--uppstroms-inflode`, metod `tid_area_manning`, från de `12` omgivande K1-rutorna). Alla `9/9` körningar passerar rimlighetskontrollen (`0` hastighetsspikar `> 15 m/s`, `volymfel_rel ≤ 1,32e-14`). I samtliga tre områden når tillrinningsområdet kanten av den tillgängliga `4×4`-mosaiken (`nar_yttre_kant = true`), vilket flaggas i K37-dokumenten.

| Område | Profil | Regn | Max djup (m) | Max v (m/s) | Spikar `>15` | Max fara (m²/s) | In (m³) | Varav rand-in (m³) | Avtappat (m³) | Initial (m³) | Infiltrerat (m³)\* | Rel. volymfel | Artefaktflaggor | K37 JSON |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| Haga | `konservativ` | 60 m, kf 1,25 (`68,19 mm`) | 10,561 | 3,796 | 0 | 0,504 | 108 582,5 | 40 391,7 | 0,0 | 0,0 | 0,0 | `9,58e-15` | 35 | `e4_skyfall_haga_konservativ.json` |
| Haga | `mike21_matchad` | 60 m, kf 1,25 (`68,19 mm`) | 10,540 | 3,505 | 0 | 0,432 | 97 803,3 | 29 612,5 | 11 851,1 | 925,3 | 3 952,3 | `3,72e-15` | 35 | `e4_skyfall_haga_mike21_matchad.json` |
| Haga | `smhi_lik` | 360 m, kf 1,2 (`101,44 mm`) | 15,693 | 3,665 | 0 | 0,473 | 184 920,7 | 83 479,4 | 0,0 | 9 495,3 | 10 224,8 | `3,14e-14` | 35 | `e4_skyfall_haga_smhi_lik.json` |
| Lindholmen | `konservativ` | 60 m, kf 1,25 (`68,19 mm`) | 3,359 | 2,302 | 0 | 0,121 | 87 190,2 | 18 999,4 | 0,0 | 0,0 | 0,0 | `1,32e-14` | 3 | `e4_skyfall_lindholmen_konservativ.json` |
| Lindholmen | `mike21_matchad` | 60 m, kf 1,25 (`68,19 mm`) | 3,344 | 2,183 | 0 | 0,107 | 82 238,8 | 14 047,9 | 8 445,3 | 440,6 | 0,0 | `2,52e-15` | 3 | `e4_skyfall_lindholmen_mike21_matchad.json` |
| Lindholmen | `smhi_lik` | 360 m, kf 1,2 (`101,44 mm`) | 3,357 | 2,276 | 0 | 0,298 | 199 008,4 | 97 567,1 | 0,0 | 7 931,1 | 0,0 | `1,65e-15` | 4 | `e4_skyfall_lindholmen_smhi_lik.json` |
| Guldheden | `konservativ` | 60 m, kf 1,25 (`68,19 mm`) | 12,455 | 3,686 | 0 | 0,547 | 83 602,6 | 15 411,8 | 0,0 | 0,0 | 0,0 | `4,00e-15` | 10 | `e4_skyfall_guldheden_konservativ.json` |
| Guldheden | `mike21_matchad` | 60 m, kf 1,25 (`68,19 mm`) | 12,434 | 3,450 | 0 | 0,439 | 79 586,4 | 11 395,5 | 12 980,4 | 1 727,4 | 13 301,4 | `3,38e-15` | 7 | `e4_skyfall_guldheden_mike21_matchad.json` |
| Guldheden | `smhi_lik` | 360 m, kf 1,2 (`101,44 mm`) | 18,510 | 3,554 | 0 | 0,480 | 147 883,8 | 46 442,4 | 0,0 | 7 251,9 | 33 212,0 | `2,80e-15` | 10 | `e4_skyfall_guldheden_smhi_lik.json` |

> **Läget 2026-12-13:** Raderna för Haga och Guldheden i tabellen ovan är omkörda på rutor med NMD-grönytor och rättad vattenmask: `mike21_matchad` 2026-12-03 ([`SKYFALL-A13-UPPDATERING.md`](SKYFALL-A13-UPPDATERING.md)), `konservativ` och `smhi_lik` 2026-12-13 ([`E4-OMKORNING-2026-12-13.md`](E4-OMKORNING-2026-12-13.md), underlag och före/efter). **De tre Lindholmen-raderna** är `mike21_matchad` omkörd, men `konservativ` och `smhi_lik` bygger fortfarande på de gamla rutorna (bara markslag `{1, 8, 9}`, falsk vattenyta `36,93 %`): de nya Lindholmen-rutorna var klippta i norra kanten och gav `8,6 %` lägre randinflöde. Joel beslutade 2026-12-14 att hoppa över dem; de två raderna ska läsas som ej omkörda. Fotnoten nedan gäller nu bara dessa två rader.
>
> **\* Viktigt kvarstående mätfynd (se avsnitt 6.2):** `Infiltrerat = 0,0 m³` i alla körningar beror på att Göteborgs befintliga K1 `markslag.tif` endast innehåller klasserna `{1=hårdgjort, 8=vatten, 9=byggnad}` (inga NMD-grönytor `4/5/7` inbrända ännu). Efter K4-fixen verkar `Initial`- och `Avtappat`-förlusterna däremot korrekt över aktiv grovcellsarea vid `subgrid_faktor = 10` (t.ex. `Initial` i `smhi_lik`: `163 → 14 069 m³` i Haga, `191 → 7 931 m³` på Lindholmen och `175 → 15 479 m³` i Guldheden; `Avtappat` i `mike21_matchad`: `3 324 → 14 973 m³` i Haga, `2 397 → 8 445 m³` på Lindholmen och `1 560 → 16 456 m³` i Guldheden).

### 4.2 Tredelad redovisning mot externa referenser

#### (a) Kretslopp & vatten MIKE 21-kontrollpunkter (`data/referens/goteborg_checkpoints.json`, profil `mike21_matchad`)

**Utfall mot A13:** **EJ UPPFYLLT i exakt cellavläsning** (`1/6 = 16,7 %` inom `± 0,05 m`, samlad medianavvikelse `0,15 m` över de 6 djuppunkterna i Lindholmen och Guldheden; krav: `≥ 80 %` och median `≤ 0,05 m`). Haga har inga MIKE 21-djuppunkter i filen (endast två terräng-/nivånoteringar).

| Kontrollpunkt | Område | K1 `markslag` i punkt | Ref MIKE 21 / Scalgo (m) | Floden cell (m) | `±15 m` max (m) | `±30 m` max (m) | Inom `±0,05 m` (cell) | Dokumenterad orsak |
|---|---|---:|---|---:|---:|---:|---|---|
| `lindholmen_utvecklingsgatan` | Lindholmen | `8` (vatten) | `0,20–0,30` | `0,000` | `0,132` | `0,193` | nej | Låglänt varvsmark överklassad till `markslag=8` i `goteborg-lindholmen@v1`; `±30 m` når `0,193 m`. |
| `lindholmen_planomrade_max` | Lindholmen | `1` (mark) | `0,30–0,40` | `0,038` | `0,133` | `0,329` | nej | Utredningen anger *planområdets maximum*, ej enskild 1 m-pixel; `±30 m` når `0,329 m` (mitt i `0,30–0,40 m`). |
| `lindholmen_amfiteater_lagpunkt` | Lindholmen | `8` (vatten) | `0,10–0,15` (`0,12`) | `0,000` | `0,000` | `0,000` | nej | Hela amfiteaterområdet utplanat till `markslag=8` i `goteborg-lindholmen@v1`. |
| `guldheden_dr_allards_gata` | Guldheden | `1` (mark) | `0,10–0,20` | `0,000` | `0,051` | `0,051` | nej | Nominell punkt ligger på lutande vägsektion; lokala sänkor ligger längre nedströms. |
| `guldheden_guldhedsgatan` | Guldheden | `1` (mark) | `0,00–0,05` (`0,00`) | `0,000` | `0,576` | `1,253` | **ja (exakt)** | Kraftig marklutning ger `0,000 m` i gatupunkten. |
| `guldheden_guldhedsgatan_innergard` | Guldheden | `9` (byggnad) | `> 0,20` | `0,000` | `0,576` | `0,823` | nej | Nominell koordinat hamnar på takcell (`markslag=9`); innergården inom `±15 m` visar `0,576 m` (`> 0,20 m`). |

*Terrängnoteringar i Haga (`mike21_matchad`):* `haga_vastlanken_schakt` (`markslag=1`, `-7,06 m RH 2000`) fångar `5,246 m` vatten och flaggas korrekt av `rimlighet.py` som schaktartefakt; `haga_rosenlundskanalen` har `0,000 m` på strandkanten (`0,872 m` inom `±15 m`).

#### (b) SMHI 2026 10 m LISFLOOD-FP

**Utfall mot A13:** **EJ PRÖVAT (`tillganglig = false`)**. Inget lokalt nedladdat SMHI 2026 10 m GeoTIFF-raster finns i repot eller i lokal datamapp. När ett SMHI-raster laddas ned lokalt körs lika-mot-lika-jämförelsen med (både `subgrid_faktor = 1` och `subgrid_faktor = 10` är nu sänktermskonsistenta efter K4):

```bash
PYTHONPATH=src:. python tools/jamfor_smhi_skyfall.py \
  --geografi-rot data/lokal/geo --geografi goteborg-guldheden --geografi-version v2 \
  --rutor mm_-210000_6412000 mm_-209500_6412000 mm_-210000_6412500 mm_-209500_6412500 \
  --profil smhi_lik --omrade guldheden --subgrid-faktor 10 --uppstroms-inflode \
  --ref-raster /sökväg/smhi_2026_10m_guldheden.tif --ref-kalla smhi_2026 --skala-m 10.0 \
  --ref-punkter data/referens/goteborg_checkpoints.json \
  --ut-json utdata/smhi_lika_mot_lika_guldheden.json
```

#### (c) Äldre LstO-lågpunktskartering

Äldre Länsstyrelsen Västra Götaland-lågpunktskartering (`lsto_ytavrinning_lagpunkter_EXT`) är en **statisk 2 m NNH-lågpunktsanalys utan 3D-byggnader, takavrinning eller hydrodynamik**. Den redovisas enbart som kompletterande upplysning när den anges (`--ref-kalla lsto_lagpunkter`, `ar_fullvardigt_hydrodynamiskt_facit = false`) och ingår **inte** i A13-godkännandet.

---

## 5. Dagsljus mot öppen Radiance `rtrace` (`A5`)

K37-fil: `e4_dagsljus_haga_radiance.json` (skarp körning 2026-12-03 på ren kodversion `bac8970ef9fb` med `tools/validera_radiance.py` och öppen LBNL Radiance `6.1a` / `oconv` + `rtrace` på `3×3` Haga i `goteborg-test@v1`: egen ruta `mm_-210000_6413500` + samtliga `8` omgivande grannrutor).

- **Status mot Radiance (`rtrace`):** **`"jamford_mot_radiance": true`** (`"radiance_kalla": "lokal"`, **`"komplett_a13_uppfylld": true`**). Metodstatus i `data/mcp/metodstatus.toml` förblir **`skiss`** tills extern fackgranskning ("person X") och Joels uttryckliga beslut.
- **Exporterad och verifierad `.rad`-geometri (`validera_rad_fil = True`):**
  - `1 320` riktiga Haga-byggnader och terräng exporterade till `scen.rad` (`1 248 532` giltiga Radiance-polygoner: `1 232 450` mark med `1,0 m` i egen ruta ±24 m och vattentätt `4,0 m`-tensornät i yttre grannrutor, `14 762` vägg, `1 320` tak; `SHA-256 = 014dd3a89b7e...`).
  - Ren lokal koordinatförskjutning (`origin_e = -210 500,0 m`, `origin_n = 6 413 000,0 m`, `origin_z = 0,0 m`) ger `float32`-säker geometri (`[-165,7, 1608,4] × [-104,2, 1549,9] m`).
  - CIE standard mulen himmel (`sky_vsc.rad` + `cie_overcast.cal`, $E_{h,0} = 7\pi/9$) för VSC, homogen himmel (`sky_svf.rad`, $L = 1$, $E_{h,0} = \pi$) för SVF och direkt strållängdskontroll (`rtrace -oL` mot `scen_geom.oct`) för direktsol.

### 5.1 Uppmätta värden mot Joels låsta A13-gränser (`bac8970ef9fb`, `3×3` Haga)

| Delkrav | Omfattning | Förhandsbestämd gräns (`A13`) | Uppmätt mot Radiance `rtrace` | Utfall |
|---|---|---|---:|---|
| `vsc_antal_punkter` | K11-fasadpunkter (`dagsljus.vsc_fasad`) | `≥ 200` punkter | **`300`** | uppfyllt |
| `vsc_mae_procentenheter` | CIE mulen himmel (`-ab 1 -ad 2048 -as 512 -aa 0 -lw 0.0001`) | `≤ 1,5` procentenheter | **`0,3856`** (`RMSE 0,8326`, max `6,4474`) | uppfyllt |
| `vsc_p95_procentenheter` | Samma `300` fasadpunkter | `≤ 3,5` procentenheter | **`1,3377`** | uppfyllt |
| `vsc_abs_bias_procentenheter` | Samma `300` fasadpunkter | `≤ 1,0` procentenhet | **`0,1881`** (signerad bias `-0,1881`) | uppfyllt |
| `sol_2026-03-20_mae_h` | `250` markpunkter (`K = 180`, steg `10 min`, `72` steg upp) | `≤ 0,25 h` | **`0,0960 h`** (`RMSE 0,1687`, max `0,8333 h`, bias `-0,0467 h`) | uppfyllt |
| `sol_2026-03-20_p95_h` | Samma `250` markpunkter, vårdagjämning | `≤ 0,50 h` | **`0,3333 h`** | uppfyllt |
| `sol_2026-06-21_mae_h` | `250` markpunkter (`K = 180`, steg `10 min`, `107` steg upp) | `≤ 0,25 h` | **`0,1133 h`** (`RMSE 0,1909`, max `1,1667 h`, bias `-0,0427 h`) | uppfyllt |
| `sol_2026-06-21_p95_h` | Samma `250` markpunkter, sommarsolstånd | `≤ 0,50 h` | **`0,3333 h`** | uppfyllt |
| `sol_samlat_mae_h` | Samlat `500` punkt-dygn (20 mars + 21 juni) | `≤ 0,25 h` | **`0,1047 h`** (`RMSE 0,1801`, bias `-0,0447 h`) | uppfyllt |
| `sol_samlat_p95_h` | Samlat `500` punkt-dygn | `≤ 0,50 h` | **`0,3333 h`** | uppfyllt |

- **Kompletterande SVF-kontroll (`dagsljus.svf_mark`, `K = 64`, ej del av låst A13-tabell):** På exakt samma `250` markpunkter mot Radiance homogen himmel (`sky_svf.rad`, $L = 1$, $SVF = E_h / \pi$): `MAE = 0,0054`, `RMSE = 0,0100`, `p95 = 0,0138`, `max = 0,0708`, `bias = -0,0040` (Floden min `0,0862`, median `0,8783`, medel `0,7999`, max `0,9886`).
- **Flodens fördelning på samplade Haga-punkter (`3×3`):**
  - VSC (`300` giltiga av `600` kandidater; `39` inuti hinder bortfiltrerade): min `0,26 %`, median `29,64 %`, medel `26,92 %`, max `39,59 %`.
  - Direktsol (`250` markpunkter, lat `57,6985°`, lon `11,9621°`): `2026-03-20` min `0,00 h` / median `6,50 h` / medel `6,35 h` / max `11,33 h`; `2026-06-21` min `0,33 h` / median `13,25 h` / medel `12,05 h` / max `17,17 h`.

### 5.2 Dokumenterad orsaksanalys av avvikelser (före → efter)

Den första skarpa Radiance-körningen på Haga avslöjade två konkreta geometriska felkällor som mättes separat och åtgärdades:

1. **Terrängdecimering i valideringsexporten (`mark_steg_m = 4,0 m` på `2×2` Haga):** En 4 m-triangulering av 1 m `terrang.tif` placerade `19` av `250` markpunkter (`oz = z_p + 0,05 m`) under de interpolerade marktrianglarna på branta slänter/kanter, vilket gav falska `0,00 h` i Radiance (`sol_samlat MAE = 0,8427 h`, `p95 = 6,8500 h`, `2026-06-21 p95 = 10,3083 h`). Åtgärd: `mark_steg_m = 1,0 m` som standard i `tools/validera_radiance.py` (varje 1 m markcellcentrum blir exakt hörnvertex) + O(1)-strömmande `validera_rad_fil` + vattentätt tensornät (`--grann-mark-steg-m 4.0`) för yttre grannrutor.
2. **Terrängtrappsteg i `src/dagsljus/horisont.py` (verkligt modellfel på lutande mark):** Även vid exakt `1,0 m` terrängnät i Radiance gav ren 2,5D-prismageometri på bar mark (`s = t_entry = 0,5 m` till granncellens kant) fördubblad lutningstangens på sluttningar (t.ex. `28,4°` backe blev `47,2°` klippvägg; `sol_samlat MAE = 0,2440 h`, `p95 = 0,8333 h` — ej uppfyllt; `SVF p95 = 0,0418`). Åtgärd: `Hojdfalt` bär nu valfri bar mark `terrang_z_m` från K1 v2 `terrang.tif` (`src/dagsljus/ruta.py`); bar mark interpoleras bilinjärt i närområdet (`TERRANG_BILIN_RADIE_CELLER = 24` celler) medan byggnader/hinder (`z_m - terrang_z_m > 1 mm`) behåller exakt lodrät prismageometri (`t_entry`). På ett analytiskt lutande plan minskade horisontfelet från `9,45° MAE` / `26,90° max` till `< 1e-4 rad`, och på `3×3` Haga föll direktsolsfelet till **`MAE = 0,1047 h` / `p95 = 0,3333 h`** och `SVF p95` till **`0,0138`**.
3. **Kvarstående mindre avvikelser:** Kvarvarande VSC-avvikelse (`MAE = 0,39`, max `6,45` procentenheter vid trånga snedställda fasadhörn) och direktsolsavvikelse (`MAE = 0,10 h`, max `1,17 h`) kommer från `±0,5 m` rastrering av snedställda byggnadspolygoner på `1 m` DSM-rutnät samt `2°` azimutdiskretisering (`K = 180`) och `10 min` tidssteg — i linje med konvergensanalysen i `docs/DAGSLJUS.md` avsnitt 6 och 9.

### Reproducerbar skarp Radiance-körning (lokal Radiance eller Docker)

```bash
PYTHONPATH=src:. python tools/validera_radiance.py \
  --geografi-rot data/lokal/geo --geografi goteborg-test --geografi-version v1 \
  --egen-ruta mm_-210000_6413500 \
  --grannrutor mm_-210500_6413000 mm_-210000_6413000 mm_-209500_6413000 \
               mm_-210500_6413500 mm_-209500_6413500 \
               mm_-210500_6414000 mm_-210000_6414000 mm_-209500_6414000 \
  --omrade haga --mark-steg-m 1.0 --grann-mark-steg-m 4.0 \
  --ut-katalog /tmp/radiance_haga \
  --ut-json utdata/e4_dagsljus_haga_radiance_skarp.json
```

Verktyget kör automatiskt `oconv` + `rtrace` (lokalt via t.ex. officiell LBNL Radiance-release eller via Docker-avbildningen `floden-radiance:lbnl`, byggd med `docker build -t floden-radiance:lbnl tools/radiance`) och utvärderar mot Joels låsta A13-gränser (`VSC MAE ≤ 1,5`, `p95 ≤ 3,5`, `|bias| ≤ 1,0` procentenheter; `soltimmar MAE ≤ 0,25 h`, `p95 ≤ 0,50 h`) samt kompletterande SVF-kontroll mot homogen himmel. Alternativt kan externt körd `rtrace`-utdata matas tillbaka via `--extern-rtrace-json`.

### 5.3 Omkörning 2026-12-15 (`goteborg-test@v2`, `2000afb`)

K37-fil: [`../radiance-haga/e4_dagsljus_haga_radiance_2026-12-15.json`](../radiance-haga/e4_dagsljus_haga_radiance_2026-12-15.json) (utanför paketet, eftersom paketet bara innehåller de frysta filerna för granskaren). Samma `3×3` Haga-rutor i `goteborg-test@v2`, `--mark-steg-m 1.0`, `--grann-mark-steg-m 4.0`. Radiance via Docker-avbildningen `floden-radiance:lbnl` (`tools/radiance/Dockerfile`, LBNL-tagg `rad6R0P3`, commit `84f888ec659b`, `RADIANCE 6.1a`), körd på Joels Mac (arm64). Kodversionen i filen är `2000afb772da-smutsig` eftersom Dockerfilen ännu inte var committad. Gränser enligt 2026-12-04-beslutet (`A13_DAGSLJUS_GRANSER` i `tools/validera_radiance.py`).

| Delkrav | Gräns | Uppmätt | Utfall |
|---|---|---:|---|
| `vsc_antal_punkter` | `≥ 200` | `300` | uppfyllt |
| `vsc_mae_procentenheter` | `≤ 1,0` | `0.39526484456536204` | uppfyllt |
| `vsc_max_fel_procentenheter` | `≤ 3,0` | `6.42292292856186` | **ej uppfyllt** |
| `sol_2026-03-20_mae_h` | `≤ 0,25 h` | `0.09400000000000001` | uppfyllt |
| `sol_2026-06-21_mae_h` | `≤ 0,25 h` | `0.11599999999999999` | uppfyllt |
| `sol_samlat_mae_h` | `≤ 0,25 h` | `0.10499999999999998` | uppfyllt |

`komplett_a13_uppfylld = false`. VSC: `RMSE 0.8553526853068801`, `p95 1.616039877603606`, bias `-0.2082205879505463` procentenheter. Direktsol `p95 0.3333333333333339 h` för båda datumen och samlat (`n = 500`). SVF: `MAE 0.005436895678760848`, `p95 0.013814654032095152`, `max 0.07314888976701278`. Max-felet i VSC är i stort sett detsamma som i den frysta körningen (`6,4474`), så varken den nya geografin eller den nya Radiance-versionen ändrar det; orsaken är sannolikt rastreringen av snedställda fasadhörn (5.2 punkt 3). Att klara `≤ 3,0` kräver en metodändring eller ett beslut om gränsen.

### 5.4 Med närfält mot fotavtrycken (2026-12-15, `3df19cc`)

K37-fil: [`../radiance-haga/e4_dagsljus_haga_radiance_narfalt_2026-12-15.json`](../radiance-haga/e4_dagsljus_haga_radiance_narfalt_2026-12-15.json). Samma körning som 5.3, men VSC räknar byggnader inom `50 m` mot fotavtrycken (`src/dagsljus/narfalt.py`, `--narfalt-radie-m 50`). Radiance-scenen är densamma (`scen_rad_sha256 = 7c8b4f5f25ab…`).

| Delkrav | Gräns | 5.3 (raster) | 5.4 (närfält) | Utfall 5.4 |
|---|---|---:|---:|---|
| `vsc_mae_procentenheter` | `≤ 1,0` | `0.39526484456536204` | `0.1791414926518975` | uppfyllt |
| `vsc_max_fel_procentenheter` | `≤ 3,0` | `6.42292292856186` | `3.0471607379160357` | **ej uppfyllt** |
| `sol_samlat_mae_h` | `≤ 0,25 h` | `0.10499999999999998` | `0.10499999999999998` | uppfyllt |

VSC `p95 0.5600659129836166`, bias `0.002404188366590301` procentenheter. Punkter med absolut fel över 3, 2 och 1 procentenhet: `1`, `1`, `4` (5.3: `6`, `11`, `27`). Den enda punkten över gränsen är `b_7df32ea48ab037fa:0-50-0:1` (Floden `4.2213 %`, Radiance `7.2685 %`). Den ligger `0,58 m` från sin byggnad på `z = 16.4173`, medan marken i cellen ligger på `16.320452`: punkten sitter alltså knappt `0,1 m` över marken i en sluttning, och terrängen uppför backen ger en horisont på `56–61°` i halva halvplanet. Flodens VSC i punkten ändras inte med fler riktningar (`K = 32…512`: `4.2213`–`4.2541 %`) eller större närfältsradie (`50…686 m`), så skillnaden ligger i hur marken närmast punkten modelleras, inte i byggnaderna.

### 5.5 Med närfält och utan punkter nära mark (2026-12-15, `1ab58b7`) — alla delkrav uppfyllda

K37-fil: [`../radiance-haga/e4_dagsljus_haga_radiance_naramark_2026-12-15.json`](../radiance-haga/e4_dagsljus_haga_radiance_naramark_2026-12-15.json). Som 5.4, men K11-fasadpunkter som ligger under `1 m` över marken i sin cell får status `nara_mark` och räknas inte (Joels beslut 2026-12-15; en referenspunkt i marknivå på uppförssidan av ett hus i en slänt är inget fönster). Av `600` kandidater fick `54` status `nara_mark` och `11` `inuti_hinder`; `300` valdes som förut.

| Delkrav | Gräns | Uppmätt | Utfall |
|---|---|---:|---|
| `vsc_antal_punkter` | `≥ 200` | `300` | uppfyllt |
| `vsc_mae_procentenheter` | `≤ 1,0` | `0.14466898078992163` | uppfyllt |
| `vsc_max_fel_procentenheter` | `≤ 3,0` | `0.8627980159296733` | uppfyllt |
| `sol_2026-03-20_mae_h` | `≤ 0,25 h` | `0.09400000000000001` | uppfyllt |
| `sol_2026-06-21_mae_h` | `≤ 0,25 h` | `0.11599999999999999` | uppfyllt |
| `sol_samlat_mae_h` | `≤ 0,25 h` | `0.10499999999999998` | uppfyllt |

`komplett_a13_uppfylld = true`. VSC `p95 0.43683448948196313`, bias `0.026327729851512136` procentenheter; ingen punkt har fel över 1 procentenhet. Metodstatus förblir `skiss` tills extern granskning och Joels beslut. Obs: urvalet av punkter skiljer sig från 5.3 och 5.4 eftersom punkterna nära mark sorteras bort före urvalet.

---

## 6. Kända begränsningar och uppmätta fynd som måste lösas före statusbyte (`skiss → rapport`)

1. **Subgrid-sänktermer i `src/tvad/kalltermer.py` — ÅTGÄRDAD i Våg 4 PR A (K4):**
   På ett kontrollerat `40×40 m` sluttande plan (`dx = 1 m`, `68,19 mm` regn, `markslag = 1`) mättes:
   - `18 mm` initialförlust: före K4 gav `subgrid_faktor = 10` endast `0,29 m³` (`1 %` av `28,80 m³`); efter K4 ger **`subgrid_faktor = 1`, `4` och `10` alla exakt `28,8000 m³`** (`volymfel_rel ≤ 2,8e-15`).
   - `20 mm/h` avtappning: före K4 gav `subgrid_faktor = 10` endast `0,68 m³` (`2,1 %` av `32,00 m³`); efter K4 ger **`subgrid_faktor = 1`, `4` och `10` alla exakt `32,0000 m³`** (`volymfel_rel ≤ 1,2e-15`).
   - Green–Ampt (`gräs` + `morän` + `2 mm` initial): **`subgrid_faktor = 1`, `4` och `10` ger alla identisk `initial = 3,2000 m³` och `infiltrerat = 37,9591 m³`** (`volymfel_rel ≤ 2,7e-15`).
   Orsak & åtgärd: `SanktermTillstand.tillampa` skalar inte längre initialförlust, Green–Ampt eller ledningsavtappning mot momentan våt delarea `vat_area`, utan räknar konsekvent över grovcellens aktiva markyta (`aktiv_area`) begränsat av tillgänglig vattenvolym i cellen. Samtliga 9 Göteborgskörningar i avsnitt 4.1 är omkörda efter fixen.
2. **Saknade grönyteklasser i Göteborgs K1 `markslag.tif` — ÅTGÄRDAD i koden 2026-12-03, sex körningar kvar:**
   De ursprungliga Göteborgs-K1-rutorna innehöll enbart koderna `{1, 8, 9}`, vilket gav `0,0 m³` Green–Ampt-infiltration även i gröna stadsdelar som Guldheden. `floden geografi mappa` bränner nu in läns-NMD (`[filpaket.nmd]`), och `mike21_matchad` är omkörd på ombyggda rutor (`SKYFALL-A13-UPPDATERING.md`). `konservativ` och `smhi_lik` är omkörda för Haga och Guldheden 2026-12-13 (`E4-OMKORNING-2026-12-13.md`); för Lindholmen (två filer) hoppas omkörningen över (Joel 2026-12-14); de står kvar som ej omkörda. Skulle de behövas, kör `PYTHONPATH=src:. python tools/kor_om_goteborg_e4.py --geografi-rot <geo-rot> --geografi haga=<id@ver> lindholmen=<id@ver> guldheden=<id@ver>` (eller `--k1-mapp`) på en maskin som har de ombyggda rutorna. Skriptet stoppar om någon kärnruta saknar grönytor och skriver en före/efter-tabell.
3. **Vattenmaskning (`vattenytor.py`) och kontrollpunktsgeometri i Göteborg — ÅTGÄRDAD i koden 2026-12-03 (se `SKYFALL-A13-UPPDATERING.md`), samma sex körningar kvar som i punkt 2:**
   På Lindholmen klassas låglänt varvsmark (inkl. två MIKE 21-kontrollpunkter) som `markslag = 8` (vattenyta), vilket nollställer vattendjupet där. I Guldheden ligger en kontrollpunktskoordinat i `goteborg_checkpoints.json` på en byggnad (`markslag = 9`). För rättvis MIKE 21-jämförelse krävs både justerad vattenmask på Lindholmen och verifierade punkt-/områdespolygoner för utredningarnas kontrollvärden.
4. **Rådataartefakter i 2022 års höjdmodell:**
   Västlänkens byggschakt (`-7,06 m RH 2000`) i Haga samt enstaka djupa hål/brunnar (upp till `10,56–15,69 m` djup i Haga och `12,45–18,51 m` i Guldheden) flaggas deterministiskt av `rimlighet.py`, men kvarstår i rå DTM.
5. **Modellbegränsningar:**
   - **Skyfall:** Inget kopplat 1D-ledningsnät (endast schablonavtappning `mm/h`); 2×2-körningarna i avsnitt 4.1 inkluderar nu 1-rings uppströms randinflöde `Q(t)` (`tid_area_manning`, 12 yttre K1-rutor), men tillrinningsområdet sträcker sig i alla tre områden förbi `4×4`-mosaikens ytterkant (`nar_yttre_kant = true`).
   - **Dagsljus:** 2,5D-prismor (platta tak, inga taksprång/balkonger/lutande tak), enbart direkt himmelsljus och direkt sol (inga mark-/fasadreflektioner, ingen invändig DF).
6. **Återstående externa jämförelser:**
   - **Dagsljus (slutförd i `bac8970ef9fb`):** Skarp `rtrace`-körning på `3×3` Haga är genomförd (`"jamford_mot_radiance": true`, `"komplett_a13_uppfylld": true`); externt utlåtande från dagsljusexpert ("person X") och Joels stickprov kvarstår före ev. statusbyte `skiss → rapport`.
   - **Skyfall:** Skarp rasterjämförelse mot nedladdat SMHI 2026 10 m LISFLOOD-FP-raster återstår innan `A13` för skyfall kan bedömas fullständigt.

---

## 7. Konkreta frågor till extern granskare ("person X")

1. **Hydrologi / Skyfall:** Är `vatten.2d`:s fysik (lokal tröghet, kantkonsistent hastighet, `H_VEL_MIN_M = 2 mm`, takavrinning, K4-rättade subgrid-sänktermer, `uppstroms_inflode` och rimlighetstak `15 m/s`) tillräcklig för tidiga skedens skyfallsbedömning när (a) NMD-inbränning i `markslag.tif` och (b) Lindholmens vattenmask är åtgärdade — eller saknas ytterligare fysikkrav för `rapport`-status?
2. **Referensmetodik:** Är Joels förhandsbestämda A13-gränser (`≤ 0,05 m` median / `≥ 80 %` inom `± 0,05 m` mot MIKE 21, `IoU ≥ 0,55` / `recall ≥ 0,80` vid `≥ 0,20 m` mot SMHI 10 m) fackmässigt rimliga, och hur bör områdesmax i detaljplaneutredningar (t.ex. *"inom planområdet"*) matchas mot 1 m-raster utan godtycke?
3. **Dagsljus:** Är A13-gränserna mot Radiance `rtrace` (`VSC MAE ≤ 1,5`, `p95 ≤ 3,5`, `|bias| ≤ 1,0` procentenheter; `soltimmar MAE ≤ 0,25 h`, `p95 ≤ 0,50 h`) rimliga givet skillnaden mellan 2,5D raster-DSM (1 m) och kontinuerlig 3D-vektorgeometri i `.rad`?

---

## 8. Filer i detta granskningspaket

- `README.md` (denna sammanställning)
- `e4_skyfall_haga_{konservativ,mike21_matchad,smhi_lik}.json` (3 K37-dokument)
- `e4_skyfall_lindholmen_{konservativ,mike21_matchad,smhi_lik}.json` (3 K37-dokument)
- `e4_skyfall_guldheden_{konservativ,mike21_matchad,smhi_lik}.json` (3 K37-dokument)
- `e4_dagsljus_haga_radiance.json` (K37-dokument för skarp `rtrace`-validering på `3×3` Haga: VSC, direktsol och SVF, `"jamford_mot_radiance": true`, `"komplett_a13_uppfylld": true`)
