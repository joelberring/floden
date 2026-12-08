# Plan

Milstolparna byggs i ordning. Inom en milstolpe kan uppdrag med uppfyllda beroenden köras parallellt av olika agenter.
Status: `redo` · `pågår` · `klar` · `blockerad` · `väntar` (väntar på något utanför projektet).

## Åtgärdsplan efter kodgenomlysningen 2026-12-03

| Etapp | PR:er | Status |
| --- | --- | --- |
| Etapp 0 (utgångsläge, röktest, beslut) | `#255–#258` | **klar** |
| Etapp 1 (körningarnas livscykel, väntan i webben, drift) | `#259–#261` | **klar** |
| Etapp 2 (tunga vägar genom kön, webben: ett ekologianrop åt gången och nya försök vid 503 m.m.) | `#263`, `#268` | **klar** |
| Etapp 3 (resultat som ska stämma: skuggmask, ekologins gräns, MCP, rapportkontroll, webben, rapportjobb) | `#271–#273`, `#275–#278` | **klar** |
| Etapp 4 (förhandsgranskning kalibrerad och varnar) | `#274` | **klar**; serverns faktor ej mätt (Joel kör mätningen) |
| Spår B (snabbskiss i webbläsaren) | `#265`, `#266` | etapp 1 klar; inte inkopplad i arbetsflödet (K51 väntar på Joel) |
| Spår C (arbetare vid behov, tak 10 euro/månad) | `#262` | granskad; Joel slår ihop |
| Spår P (tillrinning uppströms) | `#267`, `#269`, `#270` | P1 och P1b klara; P1c (`#270`, avstängd) väntar på Joel; etapp 5 kräver Joels beslut |

## Lägesbild 2026-12-04 (efter R1–R5 på `main@2e6d52ea`)

Sammanställd 2026-12-04 efter slutförda leveranser R1–R5, kravdriven E2E-svit (`tests/e2e_req`, `155` tester) och Tier 5 adversariell täckningshärdning (`NO_REMAINING_GAPS`, `5 120 passed, 45 skipped, 0 failed` på `main@2e6d52ea`, lokalt på `main` utan push):
- **R1 (Sammanslagning & validering):** Fem grenar (`feat/klimat-utci-fix`, `feat/validering-dagsljus-a13` med Radiance A13 på `3×3` Haga `komplett_a13_uppfylld = true`, `feat/validering-skyfall-a13` med NMD/vattenmaskfix & `5/6` MIKE 21 geometrimatchade, `feat/validering-mellanskikt`, `feat/surrogat-grundmodul`) sammanslagna på `main`, fyra tillfälliga worktrees (`floden-wt-*`) rensade och samtliga fyra Rust-binärer byggda (`sankgraf_karna`, `buller_karna`, `tvad_karna`, `lasclip`).
- **R2 (Förslagsintervall & samspelsfixar):** Fyra samspelsfixar (`batch.py`, `horisont.py`, `mappa_trafik.py`, `test_tier2_m1.py`) samt monotont osäkerhetsintervall på ritade förslag (`efter`) enligt `docs/validering/intervall-forslag-notat.md` (`POST /api/analys/intervall`, `POST /api/analys/svf-intervall`, `intervall_forslag.py`, `kartapi.ts` + Steg 2 UI).
- **R3 (Buller & luft GPU/Colab, skissrapport & brister):** Lokal GPU-väg (`wgpu_metal_f32` på Apple M4) och verifierad Google Colab `Tesla T4`-väg (`scripts/colab_*`, 0 stängda data, sessioner stängda); skissrapportexport öppnad för `buller` (`BU-01–BU-15`) och 3D-`luft` (`luft.halt`, `luft.vindkomfort`, `luft_skiss`) via `RAPPORT_SPARRAD = False` med tvingande `skiss`- och `NORD2000_KONFORM = False`-brasklappar; konkreta modellbrister dokumenterade i `docs/buller-och-luft-brister.md`. **Låsta styrfiler orörda:** `data/mcp/metodstatus.toml` (`16/16 skiss`), `NORD2000_KONFORM = False`, `docs/DATAKONTRAKT.md`, `docs/BESLUT.md`.
- **R4 (Öppna Göteborgsexempel):** Två kompletta, reproducerbara exempelprojekt på 100 % öppna Göteborgsdata (`exempel/goteborg_haga_nya_allen` och `exempel/goteborg_guldheden_dr_allard`, `44 + 44` `run.json`-manifest, `exempel/GOTEBORG_SAMMANFATTNING.md`, 0 Stockholmsdata) som täcker samtliga Floden-domäner.
- **R5 (Produktionspaketering `floden.berring.se`):** `.dockerignore` (exkluderar `rust/*/target`, `tools/*/target`, `testsvit/N_nord2000`, `*.egg-info`), `deploy/*.example`, `Dockerfile` och `.github/workflows/avbildning.yml` verifierade mot `tests/drift/test_paketering.py` (lokal `docker build` ej körd utan Docker daemon).

## Lägesbild 2026-11-29 (efter PR #213–#221, `057ac76` + Våg 4-härdning)

Sammanställd 2026-11-29 ur `STATUS.md`, `git log` på `main` (`057ac76`, inkl. grafisk profil C5 `#208–#209`, rapportmall v2 `#210`, redigeringsmeny `#212`, **Våg 18 / Förbättringsplan Etapp 1–6 `#213–#221`** samt pågående **Våg 4-härdning** av DeepInvestigator-fynden `K1–K7`, `M1–M8` och CX23 Docker-rensning), `docs/ARKITEKTUR.md` (enda sanningskälla `A17`, ärlig arkitekturgräns `A22`/`F20`), `docs/VALIDERING.md` (`A12`/`A13`), `docs/validering/granskningspaket-skyfall-dagsljus/README.md`, `docs/VANTAR-PA-JOEL.md` (`A19`) och `docs/OM-FLODEN.md` (genererad 2026-11-25, lämnad orörd tills separat beslut). **Alla 16 av 16 metoder i metodregistret (`data/mcp/metodstatus.toml`, nu utan tomma `underlag`-fält efter `#214`) samt nytillkomna moduler (UTCI, GYF, `buller.nord2000`, CEDVAL-ramverket) är fortsatt `skiss` (`0` metoder klassade som `rapport`)**, och **`nord2000_konform = False`** (formella bullerrapporter spärrade). Öppna människobeslut samlas i [`docs/VANTAR-PA-JOEL.md`](docs/VANTAR-PA-JOEL.md).

### Förbättringsplan Etapp 1–6 & Våg 4-härdning (status 2026-11-29)

| Etapp | PR:er / spår | Omfattning | Status |
| --- | --- | --- | --- |
| **Etapp 1A–1B** (Skyfall 2D-fysik, rimlighet & `Q(t)`) | `#213` (`0a44e59`) | Kantkonsistent 2D-hastighet i Python & Rust (`416,67 → 5,04 m/s` på 2 m schaktkant; `267→3,02`, `74,6→2,30`, `2 089→3,90 m/s` i Göteborg), `src/vatten/rimlighet.py` (`≤ 15 m/s` + schaktflaggor), massbevarande uppströms `Q(t)` | **klar** |
| **Etapp 1B–1C** (Webb tröskelläge `≥ 20 cm` & förlustförval) | `#215` (`3e668e2`) | `GET /api/analys/troskel` + `/bild`, `webb/src/flode/troskelval.ts` (`Alla`, `≥ 10/20/30/50 cm`, fritt cm-fält, `Djupklasser`/`Varningsmask`), källangivna förlustförval, stråkklassning `bredd_klass`, sann `fara.tif`, `534/534` TS-tester | **klar** |
| **Etapp 2** (Rapportnyckeltal, `A4` & MCP `A21`/`F15`) | `#214` (`ef095e4`) | `omrade.projektomrade` först på sida 1 + schaktflagga (`A3`), tröskelkarta i PDF/Word (`skyfall_troskel_m`), `volymfel_rel` till Tekniska bilagan & spärr mot *"mycket hög precision"* (`A4`), svensk felhantering i MCP `bestallning_skapa` & ren `lage_idag`-rapport (`A21`), 7 tomma `underlag` ifyllda i `metodstatus.toml` (`F15`) | **klar** |
| **Etapp 3A** (Mappningsgrind, utkast/publicera & förberäkning) | `#219` (`8a2890d`) | Kvalitetsgrind (`A6`: `0` `NaN` i kärna + dagsljusbuffert + röktest *"läget idag"*), utkast/publicering/arkivering (`A7`, oförändrad `manifest.json` SHA-256 via `status.json`), förberäknad K2-sänkgraf & komprimerade horisontprofiler + S3-synk (`A20`) | **klar** |
| **Etapp 3B** (Projektflytt, förhandsnekande körplan & delresultat) | `#218` (`0726619`) | Aktiv projektflytt med nuläges-diff & `flyttlogg` (`A8`, `src/webb/projektflytt.py`, `POST /api/projekt/<id>/flytta`), `forhandsgranska` HTTP 422 (`A9`), atomiska delresultat vid tidsgräns (`A10`), deduplicerade projektbundna grundfrågor (`F21`) | **klar** |
| **Etapp 4** (Lika-mot-lika Göteborg, Radiance & granskningspaket) | `#217` (`e97092e`) | Låsta `A13`-gränser & tvåhandsprincip `A12` i `docs/VALIDERING.md`, `tools/jamfor_smhi_skyfall.py`, `tools/validera_radiance.py` & `docs/validering/granskningspaket-skyfall-dagsljus/` (10 K37-JSON). **Ärlig status:** 2D-hastighet verifierad (`0` spikar), men MIKE 21 exakt cellavläsning **ej uppfylld** (`1/6`, median `0,15 m`), SMHI 2026 10 m **ej prövad** (raster saknas) och Radiance `rtrace` **ej prövad** (`jamford_mot_radiance = false`, `.rad`-export verifierad). Tre tekniska fynd dokumenterade för åtgärd före `skiss → rapport`. | **kod/paket klart (`#217`); skarp SMHI/Radiance & fynd 6.1–6.3 återstår (`B3`)** |
| **Etapp 5** (Begränsad agent-token, arbetare, backup & disk) | `#216` (`116ccf7`) | MCP-token `omfang` (`lasare|utredare|superadmin`, trippellås för `utv_*`, `A14`), opt-in `floden-arbetare` i `docker-compose.prod.yml` (`A11`), `nbg1` i `docs/DRIFT.md`, `floden konto verifiera-backup --s3` (`A15`) samt `disk_fordelning_mb` + `< 8,0 GB`-varning (`A16`) | **kod klar (`#216`); driftsåtgärder på servern väntar på Joel (`docs/VANTAR-PA-JOEL.md`)** |
| **Etapp 6A** (En sanningskälla, tunna CLI & ordning) | `#220` (`1cb9393`) | Tunna CLI `floden geografi publicera` & `floden projekt flytta`, `docs/VANTAR-PA-JOEL.md` (`A19`), `docs/GRENSTADNING.md` (`A18` del 1, 0 raderade grenar), uppdaterad `docs/ARKITEKTUR.md` (`A22`/`F20`), `docs/CLAUDE-PROJEKT-PEKARE.md` (`A17`), `A12`/`A19` i `AGENTS.md`, synk av `STATUS.md`/`PLAN.md` | **klar** |
| **Etapp 6B** (Dela stora filer `< 2 000` rader) | `#221` (`057ac76`) | Beteendebevarande acyklisk uppdelning av `src/webb/api.py` (`5 718 → 905` rader, 6 moduler max `1 547`) och `webb/src/flode/arbetsyta.ts` (`5 557 → 1 311` rader, 7 moduler max `1 311`, max i hela `webb/src/` `1 506`), full bakåtkompatibilitet + `tests/webb/test_e6_modulgranser.py` | **klar** |
| **Våg 4** (Härdning av DeepInvestigator-fynd `K1–K7`, `M1–M8` & CX23-disk) | `fix/v4-*` | PR A (`K1` live K21 `fara.tif`/`uppstroms_inflode`, `K2` förberäknad `sankgraf_k2` + S3, `K4` subgrid-sänktermer, `M5` testisolering); PR B (`K6`/`M2` utkastspärr, `K3` `forhandsgranska` + `tidsgrans_s`, `M1` `smhi_lik` graf, `M3` `torrkord`, `M4` `/api/halsa` `disk_varning`, `K5` `DRIFT.md`, `A16` `docker image prune -f`); PR C (`K7` sann nämnare `omrade.projektomrade` & dynamisk SK-05, `M8` legacy `POST /api/rapport` `skyfall_troskel_m`, `M6` dokumentationssynk) | **pågår** |

### Lägesbild per område (2026-11-29)

| Område | Klart | Halvgjort (vad saknas) | Skissat/ej påbörjat | Nästa steg |
| --- | --- | --- | --- | --- |
| **Plattform/drift** | S1–S3 live på `floden.berring.se` (`057ac76`); ASGI-adapter med samtidighetstak (`FLODEN_MAX_SAMTIDIGA_BERAKNINGAR=2`), barnprocessisolering (`FLODEN_EXEKUTOR=process`) med RSS-/tidsvakt, pre-flight diskvakt `507`, lokal diskstädning & `AutoDiskStadare`, förhandsnekande körplan `forhandsgranska` (HTTP 422, `A9`, `#218`), atomiska delresultat vid tidsgräns (`A10`, `#218`), opt-in `floden-arbetare` i `docker-compose.prod.yml` (`A11`, `#216`), Hetzner Object Storage S3 region `nbg1` dokumenterad i `docs/DRIFT.md` (`#216`), automatiskt backup-återläsningsprov `floden konto verifiera-backup --s3` (`A15`, `#216`), PII-fri `disk_fordelning_mb` + `< 8,0 GB`-varning (`A16`, `#216`), samt begränsad MCP agent-token med trippellås (`omfang: lasare\|utredare\|superadmin`, `A14`, `#216`) | **CX23-diskfynd (`4,53 GB` ledigt på `057ac76`):** orenade Docker-avbildningar (`~1,2 GB`/deploy i `floden-auto-uppdatera.sh`, åtgärdas i Våg 4) + `6,31 GB` över `17` geografiversioner; driftsåtgärder på servern (rotera agent-token till `omfang="utredare"`, `FLODEN_MCP_UTVECKLINGSLAGE=0`, `docker image prune -f`, gallra arkiverade geografier, verifiera `floden-konto-backup.timer`, kör `verifiera-backup --s3`, se `docs/VANTAR-PA-JOEL.md`); CUDA-tester hoppade utan GPU | S5k skarp arbetardrift & kostnadsbok; S6d demoläge; S9 GPU-klass; S10 kvoter; S8 Stockholm (efter `B2`) | Slutför Våg 4-härdning och genomför driftspunkterna i `docs/VANTAR-PA-JOEL.md` (avsnitt 3) |
| **Konto och organisationer** | D1 konton, E1 nycklar, E2 organisationsroller & delning, cross-tenant IDOR-skydd, S4 online SQLite-backup (`backup`/`verifiera`/`verifiera-backup --s3`, `#156`, `#216`), samt kontodatabas v9 med `mcp_token.omfang` (`lasare\|utredare\|superadmin`, `#216`) | E2-regeln ska bekräftas av Joel i `docs/BESLUT.md` (`docs/VANTAR-PA-JOEL.md`); Entra/SSO förberett men av | S10 kvot per konto/organisation | Joel bekräftar E2-regeln och roterar agenternas MCP-token (`A14`) |
| **Geografi och data** | K46 geografi med kvalitetsgrind (`A6`: `0` `NaN` i kärna + dagsljusbuffert + röktest *"läget idag"*), utkast/publicering/arkivering (`A7`, oförändrad `manifest.json` SHA-256 via `status.json`), förberäknad K2-sänkgraf & komprimerade horisontprofiler + S3-synk (`A20`, `#219`), aktiv projektflytt med deterministisk nuläges-diff & `flyttlogg` (`A8`, `#218`), deduplicerade projektbundna grundfrågor (`F21`, `#218`), tunna CLI `floden geografi publicera` & `floden projekt flytta` (`#220`), samt `floden geografi planera` (`#157`) & CAD/BIM (`#170`, `#174`) | Göteborgs befintliga K1 `markslag.tif` saknar inbrända NMD-grönytor (`4/5/7`), och `goteborg-lindholmen@v1` överklassar låglänt varvsmark till `markslag=8` (fynd ur Etapp 4); `6,31 GB` över `17` geografiversioner på CX23; `B2` (bisyssla + Stockholms 3D-baskarta på Hetzner) väntar på Joel | S7 Hägersten-Älvsjö och S8 Stockholm (parkerade tills `B2` är utredd); 1D-ledningsnät (SWMM) och radar (`M7`) | Åtgärda NMD-inbränning i `markslag.tif` och vattenmask på Lindholmen före ny `vN`-publicering; gallra gamla versioner på CX23; Joel reder ut `B2` |
| **Webbflödet/UX** | 3-stegs arbetsyta i grafisk profil C5 (`#208`, `#212`), fördjupad 2D + 1D-rännsten (`#168`), GYF/UTCI (`#172`), CAD/BIM & Buller-skissflik (`#174`), Etapp 1B–1C (`#215`): tröskelläge `≥ 20 cm` (`webb/src/flode/troskelval.ts`, `Djupklasser`/`Varningsmask`, live `m²` & antal byggnader, riskkarta till Steg 3), källangivna förlustförval och stråkklassning `bredd_klass`, samt acyklisk uppdelning av `src/webb/api*.py` och `webb/src/flode/arbetsyta*.ts` under `2 000` rader/fil (`#221`); **`534/534` TS-tester**, headless Chrome `1440×900` & `390×844` verifierade (`0` fel) | Ev. avveckling av äldre `#/p/<projekt>/fragor`-dubblett (`U5f`) | Samlad rapport över flera ämnen (parkerad tills skyfall/dagsljus har fackgranskning) | Joel verifierar tröskelläge och förlustförval i webbläsare på `floden.berring.se` |
| **Ritverktyget R1–R7 (+R8)** | R1–R8, redigeringsmeny i C5 (`#212`), CAD-måttinmatning (`#159`) och CAD/BIM-import/export (`#170`, `#174`) | Skarvgränser (band `10 m`, djup `0,05 m`, ökning `0,03 m`) väntar på Joels granskning (`docs/VANTAR-PA-JOEL.md`); ej prövat på riktig telefon | Ritverktyg för luft, buller och vegetation i 3D (`docs/WEBB3D.md`) | Joel granskar skarvgränserna och provar på telefon |
| **Skyfall** | Testsvit **`18/18`** (`0,0000 %` volymfel), Grupp D (Hunter) `GODKÄND`; Rust `sankgraf_karna` (`16,3–18,3 B/cell`, `#185`) och `rust/tvad_karna`; kantkonsistent spikfri 2D-hastighet i Python & Rust (`416,67 → 5,04 m/s`; skarpa Göteborgskörningar `3,02 / 2,30 / 3,90 m/s`, `0` spikar `> 15 m/s`), rimlighetsvakter `src/vatten/rimlighet.py` (`#213`), massbevarande uppströms randinflöde `Q(t)` (`#213`), förberäknad K2-sänkgraf (`#219`), tröskelanalys `≥ 20 cm` i webb & rapport (`#214`, `#215`), samt lika-mot-lika-verktyg `tools/jamfor_smhi_skyfall.py` och granskningspaket (`#217`) | **Etapp 4-fynd före `skiss → rapport`:** (1) `src/tvad/kalltermer.py` skalar subgrid-sänktermer med `vat_area` (`subgrid_faktor=10` ger `1–2 %` av förväntad förlustvolym), (2) MIKE 21 exakt cellavläsning **ej uppfylld** (`1/6`, median `0,15 m`, vattenmask/punktgeometri), (3) SMHI 2026 10 m **ej prövad** (lokalt raster saknas); alla metoder fortsatt **`skiss`** | 1D-ledningsnät (SWMM) & radar (`M7`); fysikbevarande modellreduktion (`Q5`) | Rätta subgrid-sänktermer i `kalltermer.py`, hämta lokalt SMHI 10 m-raster och skicka granskningspaketet till "person X" (`B3`) |
| **Dagsljus/sol & mikroklimat** | Grupp E **`7/7`**, K21 inkrementell horisont, förberäknade komprimerade horisontprofiler per geografi (`A20`, `#219`), deterministisk Radiance `.rad`-export och sensor-/utvärderingskedja (`tools/validera_radiance.py`, `564` Haga-byggnader, `132 601` polygoner, `300` K11-VSC-punkter, `250` solpunkter, `#217`), samt termiskt mikroklimat UTCI/$T_{\text{mrt}}$ (`#167`, `#172`, `skiss`) | **Skarp Radiance `rtrace`-körning återstår** (`"jamford_mot_radiance": false`, `oconv`/`rtrace` och körande Docker saknades i byggmiljön); UTCI/$T_{\text{mrt}}$ saknar SOLWEIG/UMEP-jämförelse; alla metoder fortsatt **`skiss`** | Fas 5 dagsljusfaktor i typrum och reflekterat ljus (parkerad); SOLWEIG/UMEP-jämförelse | Kör `tools/validera_radiance.py` på maskin med `oconv`/`rtrace` eller Docker och dela utfallet med "person X" (`B3`) |
| **Ekologi & GYF** | Egen datakedja (`F20`/`A22`): kretsteoretisk konnektivitet (Jacobi-CG, `#182`), NMD/VMI/NV/SKS/SLU SOS-skrivbordsunderlag (`#204`, `#205`), Svensk GYF (`#165`, `#172`, `#196`), allt **`skiss`** *(nya funktioner frysta under fokus på skyfall/dagsljus `B1`)* | GYF-vikter i `data/gyf/profiler.toml` och EK-mappning ej granskade av Joel; saknar fältvalidering och Circuitscape/Conefor-jämförelse (`J1`) | Stockholms biotopdatabas lokalt; `J1` Circuitscape/Conefor | Fryst under `B1`; Joel granskar `data/gyf/profiler.toml` i beslutspasset (`docs/VANTAR-PA-JOEL.md`) |
| **Luft** | Egen datakedja (`F20`/`A22`): LBM-LES (`src/luft/`, MIT), `luft.mkn`, SMHI MetObs/STRÅNG/bakgrundsluft (`#203`, `#207`) och CEDVAL A1-1-ramverk (`#169`, `jamford_mot_vindtunnel_data = False`), allt **`skiss`** *(nya funktioner frysta under `B1`)* | Lokala EWTL CEDVAL A1-1 CSV-data & GPU (`L-b`/`L-c`) och mätstationsvalidering (`L-h`) återstår; CPU-körtid `> 10 min` | `L-b` GPU-körning, skarp `L-c`, `L-h` | Fryst under `B1`; skarp `L-c`/`L-h` efter att skyfall/dagsljus nått extern granskning |
| **Buller/Nord2000** | Egen datakedja (`F20`/`A22`): referenskärna delmodell 1–10 (`57/80` godkända i grupp N, `15` utreds, `4` underkända, `4` ej körbara), K21-skisslösare `buller.nord2000` (`#171`), trafikdata-API (`#202`, `#207`) och Buller-skissflik (`#174`); **`nord2000_konform = False`**, rapport spärrad *(fryst under `B1`)* | `4` underkända + `15` utreds + årsmedel (`VTT-R-02530-06`); formell bullerrapport spärrad | B7 snabbkärna, B10–B13, ev. CNOSSOS-EU | Fryst under `B1`; mejl till Kunskapscentrum/Referenslaboratoriet väntar tills skyfall/dagsljus har redovisad referensjämförelse |
| **Rapporter R1/R2 & MCP** | Rapportmall v2 i C5 med separat Teknisk bilaga (`#209`, `#210`), `omrade.projektomrade` först + schaktflagga (`A3`), tröskelkarta `skyfall_troskel_m`, `volymfel_rel` i Tekniska bilagan (`A4`), svensk MCP-felhantering + ren `lage_idag`-rapport (`A21`), 7 tomma `underlag` ifyllda i `metodstatus.toml` (`F15`, `#214`), begränsad MCP agent-token (`omfang: lasare\|utredare\|superadmin`, trippellås, `A14`, `#216`), valfri löptext skriven av en språkmodell med användarens egen nyckel för Anthropic, utan egna tal och med granskarmodell (`src/rapport/resonemang.py`, `aiklient.py`, `#211`), samt Våg 4-härdning (`K7` sann nämnare i `webbflode.py`/`referensflode.py` & dynamisk SK-05, `M8` `skyfall_troskel_m` i legacy `POST /api/rapport`) | Kravtexter i `src/rapport/amnestext.py` (`_KRAV`) ej granskade av Joel; AI-skriven löptext (`#211`) är inte körd mot Anthropics riktiga API och promptarna är ett första utkast; OAuth för Claude-appen parkerat; alla `16/16` metoder fortsatt **`skiss`** | R3 formell rapport (kräver extern granskning `B3` och Joels metodklassning `rapport`), samlad flerspårsrapport | Joel granskar `amnestext._KRAV`, provar AI-skriven löptext på demokvarteret med egen nyckel och roterar agent-token (`docs/VANTAR-PA-JOEL.md`) |
| **Validering & granskning** | Facittestsvit **`18/18`**, Grupp D `GODKÄND`, Grupp E **`7/7`**, Grupp G **`7/7`**, UTCI `6,82e-13 °C`, GYF `0,00e+00`, 2D-hastighet verifierad i Göteborg (`0` spikar), låsta `A13`-gränser & tvåhandsprincip `A12` (förbud mot procentbetyg) i `docs/VALIDERING.md` & `AGENTS.md`, samt externt granskningspaket i `docs/validering/granskningspaket-skyfall-dagsljus/` (`#217`) | MIKE 21 exakt cellavläsning **ej uppfylld** (`1/6`, median `0,15 m`), SMHI 2026 10 m **ej prövad**, Radiance `rtrace` **ej prövad** (`jamford_mot_radiance = false`); `Stickprov (människa)` ej utfört ännu | Skarp `rtrace`-körning, SMHI 10 m-raster, CEDVAL-CSV, SOLWEIG/UMEP, Circuitscape/Conefor | Utse extern granskare "person X" (`B3`), genomför skarp `rtrace` + SMHI 10 m och rätta `kalltermer.py` / Göteborgs `markslag.tif` |

## Tidigare milstolpar: P0-buggar B1–B14 och Våg 1–11 (arkivstatus 2026-11-27)

| Spår | PR:er | Omfattning | Status |
| --- | --- | --- | --- |
| P0-buggar B1–B14 (`Uppdrag 9–11`) | `#143–#146` | Kopplad 1D/2D med CFL `+ u_max`/`theta`, dynamikens balansserier, flerrutsbyggnader, `Dockerfile`/`s3`, `svf-intervall`, `intervall` 100 % blockregn, `/api/analys/*` flerrut, ASGI/behörighet, takmask, F5-serversignaturer, `ekologi.toml`, sektionsspärr, Steg 3 *läget idag* + `figurer.py` | **klar** |
| Pass 3 – Våg 1 | `#147–#150` | S3-delfel/timeouts/TTL/LRU/`batch_nyckel`, delad `session`-demomall & stabilare CI, 1D-rännstenskedjor (`kedje_id`) + K21 HAV-sänkning + 2D-volymbalans, MCP K38-spärr (`floden://rapport/{id}`) + IDOR + full projektradering | **klar** |
| Pass 3 – Våg 2 | `#151–#154` | UI osäkerhetsknapp/3D/Steg 3 Luft & Ekologi, NaN-säker luftgeometri + intern `luft.halt → luft.mkn` + `luft.toml`, Steg 3 Ekologi/Luft (`Uppdrag 4`) + TOCTOU + öppenhets-`dataklass` + kartroller, `/api/fragor*` IDOR + `ankomsttid` i `s` + `GET /api/analys/ekologi` + ASGI/kö/atomisk I/O + `docker-compose.prod.yml` | **klar** |
| Pass 3 – Våg 3 | `#155–#158` | UX U5b/U5e/U5g, S4 online SQLite-backup (`floden konto backup\|verifiera\|halsa` + systemd + atomisk `run.json`), `Uppdrag 7` / S7 `floden geografi planera`, K21 inkrementell SVF/sol + K-B10 fasadvarningar + höstdagjämning | **klar** |
| Pass 3 – Våg 4 | `#159–#161` | UX U5c kartcentrum, U5d ordlista, CAD-måttinmatning + `GET /api/analys/ekologi`, K-B9 K1 v2 DSM/NaN batch-dagsljus + D-B8 `--max-arbetare`, K-B6 skarvfria flerpakets-vattenytor + K-B10 `jamfor diff[giltig]` & bifurkation med brytlinjer | **klar** |
| Pass 3 – Våg 5 | `#162–#164` | Pass 4-slutgranskning & 4 K38/Luft-CSV-fixar (`#164`), korsvågs-E2E-testsvit (`tests/e2e/test_v5_helhetsflode.py`, `v5-e2e-kontrakt.test.ts`, `#163`) samt synkning av `PLAN.md`, `docs/DRIFT.md`, `docs/RAPPORTER.md` och `STATUS.md` (`#162`) | **klar** |
| Våg 6 (Marknadsplan del 1) | `#165–#168` | Svensk GYF-kärna (`src/ekologi/gyf.py`, `data/gyf/profiler.toml`, `#165`, U16), Marknadsbenchmark 2025–2026 & `PLAN.md` (`#166`), Termiskt mikroklimat UTCI/$T_{\text{mrt}}$-kärna (`src/mikroklimat/`, `#167`, U15) samt fördjupad 2D + 1D-rännsten (`vatten.2d`) + farolager `h·v` i Steg 2 (`#168`, U14) | **klar** |
| Våg 7 (Marknadsplan del 2) | `#169–#172` | CEDVAL A1-1 vindtunnelvalidering + COST 732 (`src/luft/cedval.py`, `tools/validera_cedval.py`, `#169`, U12c/L-c), CAD/BIM-kärna GPKG/DXF/LandXML 1.2/IFC/OBJ/GLB (`src/lapp/cad_bim.py`, `#170`, U17), K21-skisslösare `buller.nord2000` (`src/buller/losare_k21.py`, `#171`, U13, `nord2000_konform = False`) samt webb-API & Steg 2-paneler för Svensk GYF & Värmestress UTCI/$T_{\text{mrt}}$ (`#172`, U15/U16) | **klar** |
| Våg 8 (Marknadsplan del 3) | `#173–#176` | CAD/BIM import/export & Buller-skissflik (`LAGER_VERSION=12`, `nord2000_konform=False`) i Webb-API/Steg 2 (`#174`, U17/U13), U18-grundmoduler (`src/drift/jobbko.py` S5k/S10, `src/webb/kartproxy_xyz.py` SSRF-säker WMTS/XYZ-proxy, `src/geografi/smhi_vader.py`, `#175`), korsvågs-E2E V6–V7 + 1×2-flerrutsfix i `gyf_utci.py` (`#176`), samt dokumentationssynk (`#173`) | **klar** |
| Våg 9 (Live-drift & RAM-härdning) | `#177–#178` | `fokus`-ruturval i `skyfall.toml` + `_fallback_vatten_fokus`, `FLODEN_MAX_SANKGRAF_CELLER=4_500_000`, `_roller` 500-fix, `_filcache@*`-tystning & 4-lagers RAM-plan (`#178`), oberoende ämneskörning i Steg 2 + `.flode-segment`-fix (`#177`) | **klar** |
| Våg 10 (Serveroptimering S-O1–S-O3a) | `#179–#182` | Barnprocessisolering med RSS-/tidsvakt, ASGI-samtidighetstak, diskvakt `507` & `/api/halsa`-telemetri (`#179`, U19), automatisk lokal diskstädning utan S3 (`#180`, U19), RAM-budgetar/celltak & strömmande dagsljusmosaik (`#181`, U20a), vektoriserad `int32`-`SankGraf` (−32,6 % RAM, 2,80× snabbare) & Jacobi-CG i `ekologi.krets` (−69,7 % RSS) (`#182`, U20a) | **klar** |
| Våg 11 (Serveroptimering S-O3b–S-O5 & stress-E2E) | `#183–#186` | Integrerad stress-/feltillstånds-E2E + `PLAN`/`STATUS`-synk (`#183`), `floden drift arbetare` (GPU/CPU-bro), in-container `AutoDiskStadare` (`FLODEN_AUTO_STADA_DISK=1`) & driftmatris Profil A/B/C i `docs/DRIFT.md` (`#184`, U21), ren Rust-kärna `rust/sankgraf_karna` (`16,3–18,3 B/cell`, 3,1–18,6× snabbare, `18/18` testsvit i `Dockerfile` + CI, `#185`, U20b), lokal förberäkning utan S3 (`data/forberaknat/`), block-max PNG ≤ 2048 px, Steg 2 cellvarning & `fragor.py` icke-dict `run.json`-fix (`#186`, U21) | **klar** |

### Vad som faktiskt återstår (efter PR #186, `8c92ca4`)
- **P0 – Skarp driftsättning på `floden.berring.se` (Joel):** dra hem nya containeravbildningen (`ghcr.io/joelberring/floden:main`) och uppdaterade `docker-compose.prod.yml` (klarar sig helt utan S3/GPU med Profil A CX23: barnprocessisolering, Rust-SankGraf, `AutoDiskStadare`, PNG ≤ 2048 px), verifiera `/api/halsa` samt kör Dagsljus + Skyfall på `goteborg-test@v4` med `RestartCount=0`; valfritt aktivera Hetzner S3 (`floden-oppen-eu`), `floden-konto-backup.timer`, S6-mätning samt föra in E2-regeln i `docs/BESLUT.md`.
- **P1 – Förtroende och Nord2000-konformitet (`Uppdrag 12–13`):** skarp referensvalidering som beslutsunderlag för Joels första `skiss → rapport`-klassning (`R3`) — `L-c`-ramverket är klart (`#169`, CPU-baslinje) men väntar på lokalt nedladdade EWTL CEDVAL-CSV-data & GPU, medan `T09b` (SCALGO/SMHI) och `J1` (Radiance/Circuitscape/Conefor) väntar; slutföra Nord2000 (`Uppdrag 1–2`: 4 underkända + 15 ska utredas + årsmedel ur `VTT-R-02530-06`). *(K21 `buller.nord2000` `#171`, Buller-skissflik `#174` och Webb-2D `#168` är klara på `main`.)*
- **P2 – Fördjupning och granskning (`Uppdrag 15–17`):** SOLWEIG/UMEP-referensjämförelse och ev. nytt K-kontrakt för UTCI/$T_{\text{mrt}}$ (kärna `#167` + webb/Steg 2 `#172` + 1×2-flerrutsfix `#176` klara som `skiss`), R2-rapportpåståenden i Steg 3 och Joels granskning av kommunprofilvikter för Svensk GYF (kärna `#165` + webb/Steg 2 `#172` klara som `skiss`). *(CAD/BIM kärna `#170` + webb-API/Steg 2 `#174` är klara på `main`.)*
- **P3 – Skalbar drift och öppna svenska datakällor (`Uppdrag 18`):** grundmodulerna (`src/drift/jobbko.py` S5k/S10, `src/webb/kartproxy_xyz.py`, `src/geografi/smhi_vader.py`, `#175`) är klara; återstår skarp driftsinkoppling (`S5k`-arbetare, `S9` GPU-nod, `S6d` demoläge, NVDB-trafik) samt senare `M7` (1D SWMM-ledningsnät & radar).

## Marknadsbenchmark och strategiska glapp (2026-11-26)

Fullständig, källbelagd konkurrentmatris (SCALGO Live, Autodesk Forma, ArcGIS Urban, MIKE+/InfoWorks ICM, SMHI SIMAIR/Airviro, SoundPLAN/CadnaA/NoiseModelling, ENVI-met/UMEP(SOLWEIG)/svenska GYF-verktyg, ClimateStudio/Radiance samt Circuitscape/Conefor) finns i [`docs/MARKNADSBENCHMARK.md`](docs/MARKNADSBENCHMARK.md). Benchmarken skiljer strikt mellan (1) **uppmätt i Floden**, (2) **leverantörers/projekts publicerade uppgifter (2025–2026)** och (3) **omätt** — inga sid-vid-sid-mätningar har ännu körts, alla 16 metoder i metodregistret samt nytillkomna moduler är fortsatt `skiss` och `nord2000_konform = False`. `docs/OM-FLODEN.md` och `data/om/floden.toml` lämnas orörda här.

**Åtta rankade glapp mot marknaden (status efter PR `#172`, detaljer i [`docs/MARKNADSBENCHMARK.md`](docs/MARKNADSBENCHMARK.md)):**
1. **Referensvalidering & väg till `R3` (#1 hinder):** `L-c`-ramverket för CEDVAL A1-1 + CPU-baslinje är klart (`#169`, `jamford_mot_vindtunnel_data = False`), men lokala vindtunnel-CSV-data & GPU samt `T09b` (SCALGO/SMHI), `J1` (Radiance, Circuitscape/Conefor) och Nord2000 kvarstår innan någon metod kan lyftas från `skiss` till `rapport` (`Uppdrag 12`).
2. **CAD/BIM-interoperabilitet:** kärnan (`src/lapp/cad_bim.py`, `#170`) stöder nu GPKG, DXF ASCII, LandXML 1.2, IFC STEP-SPF och 3D-mesh (`.obj`/`.glb`) med strikt EPSG:3011/RH 2000-kontroll; återstår webb-API/UI för import in i K50-ritlager och export i Steg 2 (Våg 8, `Uppdrag 17`).
3. **Värmestress (UTCI / $T_{\text{mrt}}$) & svensk Grönytefaktor (GYF):** båda finns nu som `skiss` i både kärna (`#165`, `#167`) och webb-API/Steg 2 (`#172`); återstår SOLWEIG/UMEP-jämförelse & ev. K-kontrakt för UTCI samt R2-rapportpåståenden & Joels viktgranskning för GYF (`Uppdrag 15–16`).
4. **Buller i arbetsytan:** K21-skisslösaren `buller.nord2000` är klar (`#171`, `nord2000_konform = False`, rapport spärrad); återstår Nord2000-konformitet (`Uppdrag 1–2`), Buller-flik i Steg 2 (Våg 8) och ev. CNOSSOS-EU-spår (`Uppdrag 13`).
5. **2D-hydraulik direkt i Steg 2 (`vatten.2d`) & 1D-ledningsnät:** valbart 2D + 1D-rännstensläge med hastighet och fara (`h·v`) i Steg 2 är **klart (`#168`, `Uppdrag 14`)**; full 1D–2D tryckledning kvarstår i senare `M7`.
6. **Skarp drift & nationella dataflöden:** köra `S4 → S5 → S6` på `goteborg-test@v2` och automatisera öppna svenska datakällor som SMHI (meteorologi/strålning) och NVDB (trafikflöden) (`Uppdrag 18`).
7. **Fleranvändarskalning & driftspaket:** pull-arbetare (`S5k`), GPU-nod (`S9`), kvoter (`S10`), demoläge (`S6d`) och lokal WMTS/XYZ-proxy (`Uppdrag 18`).
8. **Medveten avgränsning:** jaga **inte** Forma/Revit inom parametrisk bostadsutformning eller full byggnads-LCA; utbyt i stället 3D-volymer via IFC och håll fokus på utomhusfysik och PBL-utredning.

**Fem strategiska övertag & leapfrog-strategi:** (1) suverän svensk självhostad drift (`GPL v3`/`MIT` + K38 + hashkedjad körlogg), (2) en gemensam redigerbar 3D-modell (`K1 v2` + `K50`) över alla miljödomäner så en ändring visar alla målkonflikter, (3) exakt adjungerad känslighet + submodulär CELF-åtgärdsoptimering, (4) deterministiska, SHA-256-beläggskontrollerade PBL-rapporter (`K0` + `R1–R3`, 90 frågor) + K38-säker MCP, samt (5) leapfrog-kilen 2026–2027 där UTCI + svensk GYF + webb-2D + CAD/BIM-kärna nu finns som `skiss` på `main` och nu ska kopplas samman med R3-validering och skarp drift.

## Prioriterad färdplan (P0–P3) och enhetliga uppdrag (`Uppdrag 1–21`)

| Prioritet | Uppdrag | Titel | Kärna i leveransen | Beroenden | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **P0** *(drift)* | **S4–S6** *(Joel)* | Skarp drift på `floden.berring.se` | Uppdatera container & `docker-compose.prod.yml` (Profil A CX23 fungerar utan S3/GPU), verifiera `/api/halsa` & `goteborg-test@v4`; valfritt aktivera Hetzner S3 (`floden-oppen-eu`) + livscykel + `floden-konto-backup.timer` + S6-mätning; för in E2-regeln i `docs/BESLUT.md` | `#144–#186` | **redo (Joel)** |
| **P0** *(stabilitet)* | **Uppdrag 19** | Processisolering, RSS-/tidsvakt, ASGI-samtidighet, `/api/halsa`-telemetri & lokal diskstädning utan S3 (`S-O1`, `S-O2`) | Kortlivad barnprocessisolering (`FLODEN_EXEKUTOR=process`, `src/webb/subproc_kor.py`) med fysisk RSS-/tidsvakt och 1-tråds BLAS/OpenMP, ASGI `FLODEN_MAX_SAMTIDIGA_BERAKNINGAR=2`, pre-flight diskvakt `507`, PII-fri `/api/halsa`-telemetri (`#179`) samt automatisk lokal diskstädning utan S3 (`src/gemensamt/lokal_diskstadare.py`, `floden lagring stada --alla`, `#180`) | `#177–#178` | **klar (#179, #180)** |
| **P0** *(prestanda/RAM)* | **Uppdrag 20** | Minnes- och CPU-optimering i SankGraf, Ekologi & Dagsljus/webb-cacher (`S-O3`) | Del A (`#181`, `#182`): strömmande dagsljusmosaik (1 `_Tile` i RAM), bytebudgetar i `_HORISONT_CACHE`/webb-PNG/SVF, vektoriserad `int32`-`SankGraf` (−32,6 % RAM, 2,80× snabbare) & Jacobi-CG i `ekologi.krets` (−69,7 % RSS). Del B (`#185`): ren Rust-kärna `rust/sankgraf_karna` (`16,3–18,3 B/cell`, **3,1–18,6× snabbare**, 0 externa crates, `18/18` testsvit, inbyggd i `Dockerfile` + CI) | `Uppdrag 19` | **klar (#181, #182, #185)** |
| **P1** *(drift utan S3)* | **Uppdrag 21** | Lokal förberäkning utan S3, PNG ≤ 2048 px, UI-cellvarning, `floden drift arbetare` & driftmatris A/B/C (`S-O4`, `S-O5`) | Lokal förberäknad rutläsning (`data/forberaknat/`) med path-traversal-skydd, block-max PNG ≤ 2048 px (rå GeoTIFF/pekare full upplösning), O(1) `berakningsomfang` & Steg 2 UI-cellvarning + `fragor.py` icke-dict `run.json`-fix (`#186`), enhetlig pull-arbetare `floden drift arbetare` (`--lagring lokal\|s3`, `--enhet auto\|cpu\|cuda`), in-container `AutoDiskStadare` (`FLODEN_AUTO_STADA_DISK=1`) & driftmatris Profil A/B/C i `docs/DRIFT.md` (`#184`) | `Uppdrag 18`, `Uppdrag 19` | **klar (#184, #186)** |
| **P1** *(förtroende)* | **Uppdrag 12** | Referensvalidering (`T09b` + `J1` + `L-c`) mot R3 | Reproducerbara referensjämförelser: (a) `T09b` skyfall mot SCALGO/SMHI på `goteborg-test@v2` / `prov1.gpkg` (NMD/vattenmask-blockerare rättade i `faf8e76`, `5/6` MIKE 21 geometrimatchade); (b) `J1` öppen del mot Radiance (`= Uppdrag 8`, Radiance A13 på `3×3` Haga `komplett_a13_uppfylld = true` i `11ef74d`) & Circuitscape/Conefor/UTCI-ramverk (`bbdd74e`); (c) `L-c` CEDVAL A1-1 vindtunnelvalidering + COST 732 + `tools/validera_cedval.py` (`#169`, CPU-baslinje) | S5/S6 (`T09b`), Joels `J1`-beslut, lokala SMHI/CEDVAL-CSV & GPU | **pågår (`L-c`-ramverk & Radiance A13 Haga 3×3 klara; väntar på SMHI 10 m, EWTL CEDVAL-CSV, SOLWEIG/Circuitscape & `T09b`/`J1`/Joels `B3`/`R3`-granskning)** |
| **P1** *(kärna → webb)* | **Uppdrag 13** | Buller i mål (Nord2000 → K21 & webbflik) | K21-skisslösare `buller.nord2000` (`#171`), Buller-skissflik i Steg 2 (`#174`, `LAGER_VERSION=12`), GPU-baslinje (`wgpu`/`CUDA`) samt skissrapportexport med tvingande `skiss`-/`NORD2000_KONFORM = False`-brasklappar (`RAPPORT_SPARRAD = False` i R3/`e9bb49b`, `docs/buller-och-luft-brister.md`); `nord2000_konform = False` & `16/16 skiss` oförändrade; Spår 4B (`Uppdrag 1–2`: 4 underkända RL 18-18, 15 ska utredas & årsmedel ur `VTT-R-02530-06`) **blockerad** enl. `AGENTS.md`-stoppvillkor (`VTT-R-02530-06` saknas & öppna KCB-tolkningar) | `Uppdrag 1` & `Uppdrag 2` | **K21/Spår 4A + skissrapport (`RAPPORT_SPARRAD = False`) klara (`nord2000_konform = False` bibehållen); Spår 4B (Uppdrag 1–2) blockerad (stoppvillkor `AGENTS.md`)** |
| **P1** *(kärna → webb)* | **Uppdrag 14** | Fördjupad 2D + 1D-rännsten (`vatten.2d`) i webbflödet | Valbart fördjupningsläge `skyfall_metod = "2d"` i Steg 2 ovanpå befintlig bitidentisk Rust 2D + 1D-rännsten med hastighet, fara (`h·v`), 1D-rännstensflöde, cellgräns `250 000` och B11-spärr i `sektion` | `#137`, `#145`, `#149` | **klar (#168)** |
| **P2** *(leapfrog)* | **Uppdrag 15** | Termiskt mikroklimat & värmestress (UTCI / $T_{\text{mrt}}$) | UTCI (Bröde 2012, 210 koeff.) + 6-riktnings $T_{\text{mrt}}$ i kärna (`src/mikroklimat/`, `#167`) och webb-API/Steg 2 (`GET/POST /api/analys/varmestress`, verklig K1 v2 SVF/skugga, `#172`, 1×2-flerrutsfix `#176`); kvar: SOLWEIG/UMEP-jämförelse & ev. K-kontrakt | Dagsljus, Luft, K1 v2 träd | **klar (skiss, #167, #172 & #176; SOLWEIG/UMEP-jämförelse & ev. K-kontrakt återstår)** |
| **P2** *(leapfrog)* | **Uppdrag 16** | Svensk Grönytefaktor (GYF) & delfaktoranalys | Deterministisk GYF-kalkylator ur K1 v2 markslag + K50 med kommunprofiler (`stockholm`/`goteborg`/`malmo`, `data/gyf/profiler.toml`) i kärna (`src/ekologi/gyf.py`, `#165`) och webb-API/Steg 2 (`GET/POST /api/analys/gyf`, `#172`, 1×2-flerrutsfix `#176`); kvar: R2-rapportpåståenden & Joels viktgranskning | K1 v2, K50, R2 | **klar (skiss, #165, #172 & #176; R2-rapportpåståenden & Joels viktgranskning återstår)** |
| **P2** *(interoperabilitet)* | **Uppdrag 17** | CAD/BIM-interoperabilitet (IFC, DXF, GPKG, LandXML & 3D-export) | Kärnmodul `src/lapp/cad_bim.py` (`#170`) + Webb-API & Steg 2-panel (`#174`): import (`.gpkg`/`.dxf`/`.ifc`/LandXML med CRS-kontroll & 25 MB-tak) och export (`.gpkg`/`.dxf`/`.xml`/`.obj`/binär `.glb` glTF 2.0) direkt i arbetsytan | R1–R8, T04 | **klar (#170, #174)** |
| **P3** *(skalning & data)* | **Uppdrag 18** | Skalbar drift (`S5k`/`S9`/`S10`/`S6d`), WMTS-proxy & öppna svenska datakällor | Grundmoduler (`#175`, `docs/U18-DRIFT-DATA.md`): atomisk SQLite pull-kö + S10-kvoter (`src/drift/jobbko.py`), SSRF-säker WMTS/XYZ-proxy (`src/webb/kartproxy_xyz.py`) och SMHI `metobs`-inläsare (`src/geografi/smhi_vader.py`); kvar: driftsinkoppling (`S5k`-arbetare, `S9` GPU, `S6d` demoläge, NVDB) samt senare `M7` | S4–S6 | **grundmoduler klara (#175); driftsinkoppling & NVDB återstår** |

## Uppdrag 1–21 (samordnad uppdragslista för agenter och Neon)

Listan nedan samlar de tidigare Neon-uppdragen (`Uppdrag 1–8`), de avslutade P0-spåren (`Uppdrag 9–11`, `#143–#146`), de strategiska spåren ur marknadsbenchmarken (`Uppdrag 12–18`, `#165–#176`) samt hela serveroptimeringsplanen `S-O1–S-O5` (`Uppdrag 19–21`, `#179–#186`). **Uppdrag 3–7, 9–11, 14, 17 samt 19–21 är helt slutförda på `main` (`8c92ca4`).**

**Regler som gäller alla uppdrag (`AGENTS.md`):**
- **Inga facitvärden i git.** Nord2000-facit (RL 18-18) ligger lokalt och får inte checkas in, inte heller i loggar eller i testernas förväntade värden; tester jämför mot analytiska fall eller mot en lokal fil som saknas i CI (hoppas då). Inga konstanter anpassas mot facit.
- **Inga stängda data till extern AI.** Stockholms baskarta, trädinventeringar, biotopdatabaser och allt annat som inte är dataklass `oppen` får aldrig laddas upp till Neon eller någon annan extern AI; externa agenter arbetar bara med syntetiska data och öppna data (Lantmäteriets avgiftsfria produkter, Göteborgs öppna data, CC0). Körningar mot stängda data görs lokalt av Joel.
- **`docs/BESLUT.md` ändras bara av Joel.** Agenter föreslår i STATUS-posten under "Öppet". Kontraktsändringar i `docs/DATAKONTRAKT.md` är additiva; nytt K-nummer kräver Joels godkännande.
- Arbeta på egen gren, pusha aldrig till `main`, öppna PR, avsluta med en post i `STATUS.md` (gjort, mätt, öppet, nästa). Kör `ruff`, `mypy` och berörd `pytest` (`export PYTHONPATH=$PWD/src`; `FLODEN_TIDSFAKTOR=4` på långsam maskin). Rör inte `PLAN.md` annat än status för det egna uppdraget. `nord2000_konform` och `data/mcp/metodstatus.toml` ändras aldrig av agenter.

### Uppdrag 1 – Nord2000: de underkända fallen — **blockerad (stoppvillkor `AGENTS.md` / KCB-tolkning)**
- **Mål:** få ned de kvarvarande 4 underkända fallen (dal i medvind `N18R052`, `062`, `102`, dubbeldal i motvind `N18R103`; `N18R122` förbättrades till "ska utredas" och `N18R101`/`N18R104` godkändes i `#122`) genom att kontrollera delmodell 3–6 mot metodtexten (AV 1106/07, AV 1849/00), utan att konstanter anpassas.
- **Stoppvillkor (2026-12-01, Spår 4B / M6):** `delmodell3–6.py` följer `AV 1106/07` ekv. (134)–(156) bokstavligt utan påvisat kodfel (`docs/buller/logg/P-S6.md`), och `testsvit/N_nord2000/` + `xlrd` saknas i lokala arbetskopian. Blockerad i väntan på metodtolkning från Kunskapscentrum om buller (`docs/BESLUT.md` rad 102, `docs/VANTAR-PA-JOEL.md`).
- **Filer:** `src/buller/nord2000/delmodell3.py`, `delmodell5.py`, `delmodell6.py`, `sammansattning.py`, `tests/buller/nord2000/`, `docs/buller/logg/P-S6.md`, `docs/buller/tolkningar.md`.
- **Rör inte:** `src/buller/operator/`, `src/buller/scen/`, kontraktet `KB1/v1`, webb och API, `docs/BESLUT.md`, redan godkända fall (de 57 ska fortsätta vara godkända; `N18K1–K8`/`N18S1–S4` bör regressionstestas med `xlrd`).
- **Klart när:** antalet underkända är 0 i en körning av hela grupp N lokalt, alla redan godkända kvarstår, nya enhetstest per ändrad formel med analytisk kontroll, `pytest tests/buller` grön, avvikelsen mot metodtexten dokumenterad per fall i loggen utan facitvärden. `nord2000_konform` förblir `False` tills hela grupp N är godkänd och granskad av Joel.

### Uppdrag 2 – Nord2000: "ska utredas" och årsmedel — **blockerad (stoppvillkor `AGENTS.md`: `VTT-R-02530-06` saknas & KCB-tolkning)**
- **Mål:** gå igenom de 15 "ska utredas" efter `#122` (inkl. `N18R031–043`, `N18R111–114` mjuk kulle och skog `N18R121–124`) och, om Joel lägger väderklasstabellen ur VTT-R-02530-06 lokalt, årsmedel `N18A1–A4`.
- **Stoppvillkor (2026-12-01, Spår 4B / M6):** Viktvalidering i `src/buller/nord2000/arsmedel.py` är rättad och testad (`F12-T2`), men `VTT-R-02530-06` (`M1–M25`-parametrar för `N18A1–A4`) saknas helt lokalt och i öppna källor, och de 15 `ska utredas`-fallen (`N18R031–043`, `N18R083`, `N18R111–114`, `N18R121–124`) väntar på KCB-utlåtande (`docs/buller/logg/P-S6.md`, `docs/VANTAR-PA-JOEL.md`). Inga konstanter anpassas eller gissas.
- **Filer:** `src/buller/nord2000/delmodell5.py`, `delmodell10.py`, `src/buller/testfall/` (årsmedel), `tests/buller/`, `docs/buller/logg/P-S6b.md`.
- **Rör inte:** samma som uppdrag 1; uppdrag 1 och 2 körs inte samtidigt i samma delmodellsfiler (ta dem i följd eller dela filerna).
- **Klart när:** antalet "ska utredas" är lägre än 15 eller varje kvarvarande fall har en dokumenterad metodtolkning och en fråga till Kunskapscentrum om buller; årsmedelsfallen är körbara (annars skriven stopptext om vad som saknas); inga facitvärden i git; redan godkända kvarstår.

### Uppdrag 3 – Luft-flik i steg 4 — **klar (#124)**
- **Status:** **klar (#124)** (`webb/src/flode/luftflik.ts` med tester, integrerad i nya 3-stegs arbetsytan `#129–#135`). Visar vindkomfort, vindfara, förstärkning, årsmedel och MKN-intervall med skissnotis när luftkörningar finns.

### Uppdrag 4 – Luft i Skapa rapport (rapportmall) — **klar (#151, #153, #164)**
- **Status:** **klar (#151, #153, #164)**. Steg 3 i webben (`POST /api/projekt/<id>/rapporter`) stöder nu både **Ekologi** (EK-01–EK-15) och **Luft** (LU-01–LU-15 med extern eller Floden-genererad `timserie.csv` före/efter + explicit `bakgrund_ug_m3 >= 0` → `luft.mkn`, Word/PDF utan 409; saknad serie eller tvetydig flerreceptor-CSV ger begripligt 400-fel). Intern timseriekedja `luft.halt → luft.mkn` lades till i `#152` och härdades i `#164`.

### Uppdrag 5 – Dynamikens ankomsttid (och hastighet) som raster — **klar (#127, #133, #154)**
- **Status:** **klar (#127, #133, #154)**. `vatten.dynamik` exporterar `tid_till_0_1m.tif` och `tid_till_0_2m.tif` (ZSTD-COG, NaN där vattnet aldrig når djupet) samt tidsserie (`tidsserie.json`) och kvantiserade tidssteg (`tidssteg.npz`); lagerenheten rättad till `s` i `#154`. Hastighet kommer fortsatt ur `vatten.2d`.

### Uppdrag 6 – Höjdmodellens luckor (NaN i `goteborg-test`) — **klar (#127)**
- **Status:** **klar (#127)**. Vektoriserad NaN-klassificering i `src/kommuner/hojdmodell.py`, `k1_filpaket.py` och `src/geografi/mappa.py` (fyller aldrig blint över vatten eller utanför plattgräns, diagnos + manifestvarning över tröskel 20 %). Kvar hos Joel: skarp ommappning av `goteborg-test@v2` på servern.

### Uppdrag 7 – Stockholmsgeografin: planeringsverktyg för S7 — **klar (#157)**
- **Status:** **klar (#157)**. `src/geografi/planera.py` och `floden geografi planera <kommun> --avgransning <fil>` (`src/kommuner/cli.py`): delar avgränsning (GeoJSON/GPKG/bbox) i 500×500 m-rutor i EPSG:3011, beräknar kärn-/buffertrutor samt källbelagda uppskattningar (`uppskattning: True`) för tid, RAM och disk, rekommenderar maskinklass och redovisar K38-dataklassnotis utan att läsa stängda baskartor. Ersätts av mätningen S6.

### Uppdrag 8 – J1, dagsljusdelen mot Radiance — **väntar (görs bara om Joel bekräftar J1; Radiance A13 på 3×3 Haga klar)**
- **Mål:** samma gaturum (syntetiskt kvarter ur `floden demo`) räknat i Floden (SVF, soltimmar, VSC) och i Radiance (öppen programvara, ingen licens), på samma maskin; redovisa körtid (median efter uppvärmning) och avvikelse mot Radiance och mot analytiskt facit, med inställningar och versioner. Ingår som del (b) i `Uppdrag 12`. *(Skarp Radiance A13-validering på `3×3` Haga genomförd i `11ef74d` med `komplett_a13_uppfylld = true`; fullständig `J1`-jämförelse över fler verktyg väntar på Joels bekräftelse.)*
- **Filer:** ny `tools/jamfor_radiance.py`, `docs/benchmark/jamforelse/dagsljus-radiance.md` och `.json` (format efter K37), test som hoppas om Radiance saknas.
- **Rör inte:** `data/om/floden.toml` och `docs/OM-FLODEN.md` (Joel ändrar vad sidan får säga först när mätningen är granskad; ingen faktor mot någon produkt före det), `src/dagsljus/`, andra ämnen i J1 (skyfall, ekologi, buller kräver licens eller Joels beslut).
- **Klart när:** mätningen är reproducerbar med ett kommando, avvikelserna är redovisade per mått utan att något justeras för att passa, `docs/benchmark/jamforelse/README` säger vad som är och inte är jämfört, och Joel har läst resultatet innan det refereras någonstans.

### Uppdrag 9 – P0-buggar B1–B3 i vattenkärnan — **klar (#143–#146; specifik PR #145)**
- **Status:** **klar (#145, del av P0-paketet `#143–#146`)**. Enhetlig enkel körning i `kor_kopplad_1d_2d` med `+ u_max` i CFL, `theta`, `takvatten`, `kalltermer`, `vattenniva_rh2000_m` och `oppna_rander` (B1); exakta balansserier i dynamikens `tidsserie.json` (B2); deduplicerade `byggnader.gpkg`/takpolygoner i flerruts-`SankGraf` och `vatten.2d` (B3).

### Uppdrag 10 – P0-buggar B4–B11, B13–B14 (API, webb, S3 & geografi) — **klar (#143–#146; specifika PR:er #144, #146)**
- **Status:** **klar (#144, #146, del av P0-paketet `#143–#146`)**. Rättad `svf-intervall` (`MARKSLAG_BYGGNAD == 9` + verklig byggnadshöjd, B8) och 100 % blockregn i `intervall` (B9); flerruts-`/api/analys/*`, flerruts-skyfall/IDF och `ekologi.toml` för geografiprojekt (B7, B10); `max_djup`-spärr i `sektion` (B11); takmask/skala för `sammanhangande_soltimmar`/`skuggmask` (B4), sanna serversignaturer i UI (B5, B14), `s3`-extra i `Dockerfile` + `/srv/floden` i systemd (B6) samt renodlad ASGI-semafor + behörighetskontroll (B13).

### Uppdrag 11 – P0-bugg B12 i rapportkedjan (Steg 3 & `figurer.py`) — **klar (#143–#146; specifik PR #143)**
- **Status:** **klar (#143, del av P0-paketet `#143–#146`)**. *Läget idag*-rapporter utan 409 i `korningsval.py` + nulägeskartor i `skissrapport.py:_kartor`; rättade enheter i `src/rapport/figurer.py` (`dagsljus_svf` 0–1, `skyfall_ankomsttid` s, `luft_vindkomfort` NEN 8100-klass A–E) och enhetlig delegering från `floden_mcp/karta.py`.

### Uppdrag 12 – Referensvalidering (`T09b` + `J1` + `L-c`) mot R3 — **pågår (`L-c`-ramverk & Radiance A13 Haga 3×3 klara; väntar på SMHI 10 m, CEDVAL-CSV, SOLWEIG/Circuitscape & `T09b`/`J1`/Joels `B3`-granskning)**
- **Status:** Del **`L-c` (CEDVAL A1-1 vindtunnelvalidering)** är **klar som ramverk & CPU-baslinje (#169)**: `src/luft/cedval.py` (MIT-licensgräns intakt), `tools/validera_cedval.py`, `tests/luft/test_cedval.py` och `docs/luft/cedval.md` med publicerad CEDVAL A1-1-geometri, log-ABL-profil, lokal CSV-läsare med COST 732-mått (`RMSE`, `NMSE`, `FB`, `FAC2`, `hit_rate`) och K37-JSON (`jamford_mot_vindtunnel_data = False`). Genomfört i R1: Radiance A13-validering på `3×3` Haga (`11ef74d`, `komplett_a13_uppfylld = true`), skyfall A13-datablockerare (`faf8e76`, NMD/vattenmask fixade, `5/6` MIKE 21 geometrimatchade) samt granskningsverktyg för GYF/UTCI/ekologi (`bbdd74e`). **Återstår:** ladda ned officiella EWTL CEDVAL A1-1 CSV-mätdata lokalt & köra fin GPU-validering (`H/dx >= 20`, `L-b`), köra lokalt SMHI 10 m-raster (`T09b`), köra SOLWEIG/Circuitscape samt Joels `B3`/`R3`-granskning (`J1`).
- **Rör inte:** `data/mcp/metodstatus.toml`, `data/om/floden.toml`, `docs/OM-FLODEN.md` och `docs/BESLUT.md` (inga konstanter får anpassas mot referensutfall).
- **Klart när:** samtliga delar har reproducerbara körningar mot verkliga referensdata/referensverktyg med K37-resultat i `docs/benchmark/jamforelse/` (respektive `docs/VALIDERING.md`/`docs/LUFT.md`) och har granskats av Joel inför `skiss → rapport`-beslut (`R3`).

### Uppdrag 13 – Buller i mål (Nord2000 → K21 & webbflik) — **K21/Spår 4A + skissrapport (`RAPPORT_SPARRAD = False`) klara (`nord2000_konform = False` bibehållen); Spår 4B (`Uppdrag 1–2`) blockerad (stoppvillkor `AGENTS.md`)**
- **Status:** **K21-skisslösaren `buller.nord2000` (#171), Buller-skissfliken i Webb-API/Steg 2 (#174), GPU-baslinje (`wgpu`/`CUDA`) samt skissrapportexport med tvingande `skiss`- och `NORD2000_KONFORM = False`-brasklappar (R3/`e9bb49b`) är klara**: `src/buller/losare_k21.py` (`NORD2000_KONFORM = False`, `METODSTATUS = "skiss"`, `RAPPORT_SPARRAD = False`), `src/karna/inbyggda.py`, `src/webb/cad_buller_api.py` (`POST /api/analys/buller`, takmaskad PNG `ekvivalent_ljudniva_dba`, `LAGER_VERSION = 12`, B11 `sektion` 400-spärr), `webb/src/flode/bullerflik.ts`, `src/rapport/skisskontroll.py` samt bristdokumentation i `docs/buller-och-luft-brister.md`. **Återstår:** slutföra `Uppdrag 1` (4 underkända RL 18-18-fall) och `Uppdrag 2` (15 "ska utredas" + årsmedel ur lokal `VTT-R-02530-06`) samt utreda CNOSSOS-EU som kompletterande öppet spår.
- **Rör inte:** `nord2000_konform` (sätts bara av Joel efter full granskning av grupp N), inga facitvärden i git.
- **Klart när:** Buller-fliken i Steg 2 fungerar på syntetiska kvarter med tydlig skissmarkering, skissrapporter bär tvingande brasklappar och `Uppdrag 1–2` är genomförda; formell `rapport`-klassning (`R3`) förblir spärrad tills Joel granskat grupp N och beslutat om `nord2000_konform`.

### Uppdrag 14 – Fördjupad 2D + 1D-rännsten (`vatten.2d`) i webbflödet — **klar (#168)**
- **Status:** **klar (#168)**. Bakåtkompatibel `skyfall_metod: "graf" | "2d"` (standard `"graf"`) i webb-API och Steg 2 (`src/webb/{kartverktyg,api,fragor,resultatlager,analysvektor,moduler}.py`, `webb/src/flode/`, `LAGER_VERSION = 10`). Kör Flodens kopplade Rust 2D + 1D-rännstenskärna (`vatten.2d`), exponerar `max_djup`, `hastighet`, härledd `fara` (`h·v`, `atol = 1e-5`, exakt `NaN`-bevarande), `ankomsttid` och `rannsten_flode` (GeoJSON), inför cellgräns `max_2d_celler = 250_000` (HTTP 400) och bevarar B11-spärren i `sektion` (`400` på `fara`/`hastighet`/`ankomsttid`) samt 18/18 i `floden testsvit`.

### Uppdrag 15 – Termiskt mikroklimat & värmestress (UTCI / $T_{\text{mrt}}$) — **klar (skiss, #167 & #172; SOLWEIG/UMEP-jämförelse & ev. K-kontrakt återstår)**
- **Status:** **klar på skissnivå i kärna (#167) och webb-API/Steg 2 (#172)**. Fristående kärna `src/mikroklimat/` (`utci.py`, `tmrt.py`, `fysik.py`, 0 korsdomänimporter, `docs/MIKROKLIMAT.md`) med officiella 210 UTCI-koefficienter (Bröde 2012 / `UTCI_a002.f90`, max avvikelse `6,82e-13 °C` över 481 4D-punkter), Hardy ITS-90, Prata 1996, 6-riktnings $T_{\text{mrt}}$ (svartkroppsfacit `0,00e+00 °C`), 10-gradig UTCI-skala (`-5..+4`) och flaggning av utom-intervall-celler. Exponerad via `GET/POST /api/analys/varmestress` (verklig K1 v2 `dagsljus.horisont`-SVF/skugga, takmaskade `utci_c`/`t_mrt_c`, `LAGER_VERSION = 11`, B11 `sektion` nekar med 400) och panel i Steg 2 (`webb/src/flode/gyf-utci.ts`). **Återstår:** jämförelse mot öppna SOLWEIG/UMEP på samma geometri samt Joels beslut om ev. nytt K-kontrakt i `docs/DATAKONTRAKT.md`.
- **Rör inte:** `docs/BESLUT.md`, `docs/DATAKONTRAKT.md` (utan Joels godkännande) och strikta paketgränser i `src/mikroklimat/`.

### Uppdrag 16 – Svensk Grönytefaktor (GYF) & delfaktoranalys — **klar (skiss, #165 & #172; R2-rapportpåståenden & Joels viktgranskning återstår)**
- **Status:** **klar på skissnivå i kärna (#165) och webb-API/Steg 2 (#172)**. Deterministisk GYF-kalkylator `src/ekologi/gyf.py` med transparenta TOML-kommunprofiler i `data/gyf/profiler.toml` (`stockholm`, `goteborg`, `malmo`, riktmärke `0,60`, `status = "skiss"`, `0,00e+00` avvikelse mot handräknade facitfall, flaggning av okänd K1-kod `0`/`NaN`/`±inf`, `docs/GYF.md`). Exponerad via `GET/POST /api/analys/gyf` (RBAC `lasare`+ på skrivlös GET, före/efter & delfaktortabell) och panel i Steg 2 (`webb/src/flode/gyf-utci.ts`). **Återstår:** beläggskontrollerade R2-rapportpåståenden/tabell i Steg 3 samt Joels granskning av delfaktorvikterna.
- **Rör inte:** `docs/BESLUT.md`, `docs/DATAKONTRAKT.md`, `kansighet` (K45/v1) och `data/mcp/metodstatus.toml`.

### Uppdrag 17 – CAD/BIM-interoperabilitet (IFC, DXF, GPKG, LandXML & 3D-export) — **klar (#170, #174)**
- **Status:** **klar (#170, #174)**. Kärnan `src/lapp/cad_bim.py` (`docs/CAD-BIM.md`, 0 nya tredjepartsberoenden) och webb-API/Steg 2-panelen (`src/webb/cad_buller_api.py`, `webb/src/flode/cadbim.ts`, `#174`) implementerar fem deterministiska spår i SWEREF 99 18 00 (`EPSG:3011`) / RH 2000: GeoPackage import/export (strikt CRS-krav + automatisk reprojektion `EPSG:3006`/`4326` → `3011`), ren Python DXF ASCII (R12–2018), LandXML 1.2 TIN & brytlinje-export (`NaN`-hopp), ren Python IFC STEP-SPF (`MILLI`/`CENTI`/m + nästlad 3D-rotation) samt 3D-mesh `.obj` och binär `.glb` (glTF 2.0 `0x46546C67` v2, `EPSG:3011` i `asset.extras`) med RBAC (`utredare`+ på import, `lasare`+ på export) och 25 MB storleksgräns.
- **Rör inte:** kärnans interna EPSG:3011/RH 2000-krav och K38-dataklassning på importerade ritlager.

### Uppdrag 18 – Skalbar drift (`S5k`/`S9`/`S10`/`S6d`), WMTS-proxy & öppna svenska datakällor — **grundmoduler klara (#175); driftsinkoppling & NVDB återstår**
- **Status:** **grundmoduler klara (#175, `docs/U18-DRIFT-DATA.md`, 0 nya tredjepartsberoenden):** `src/drift/jobbko.py` (atomisk SQLite WAL `0o600` pull-kö med `BEGIN IMMEDIATE`-leasing, heartbeat, retry, fail-closed S10-kvoter, mikro-SEK-kostnadsbok och 0 PII), `src/webb/kartproxy_xyz.py` (SSRF-säker HTTPS/host-allowlist, DNS-pinning som blockerar samtliga 32 testade IPv4/IPv6/redirect-kantfall, storlekstak och SHA-256 TTL-cache) samt `src/geografi/smhi_vader.py` (lokal SMHI `metobs` CSV/JSON-inläsare → 16-sektors vindros & värmeböljepercentiler för UTCI med explicit kvalitetsflaggning). **Återstår:** skarp driftsinkoppling (`S5k`-arbetare, `S9` GPU-nod, `S6d` publikt demoläge), NVDB-trafikinläsare samt senare `M7` (1D SWMM-ledningsnät och radarnederbörd).
- **Rör inte:** K38-spärrar för stängda kommunala data och `deploy/start.sh`:s krav på aktiv inloggning.
- **Klart när:** respektive delmoment (`S5k`, `S6d`, `S9`, `S10`, proxy, SMHI/NVDB) verifierats med isolerade tester och mätningar efter `S6`.

### Uppdrag 19 – Processisolering, RSS-/tidsvakt, ASGI-samtidighet, `/api/halsa`-telemetri & automatisk lokal diskstädning utan S3 (`S-O1`, `S-O2`) — **klar (#179, #180)**
- **Status:** **klar (#179, #180)**. Infört kortlivad barnprocessisolering (`src/webb/subproc_kor.py`, `FLODEN_EXEKUTOR=process`) med aktiv fysisk RSS-vakt (`FLODEN_JOBB_MAX_RAM_MB`, standard 2200 MB; aldrig `RLIMIT_AS`), tidsvakt (`FLODEN_JOBB_MAX_TID_S`, standard 300 s), 1-tråds BLAS/OpenMP (`*_NUM_THREADS=1`), zombie-fri processgruppsnedstängning (`SubprocHanterare.avbryt_alla()` / `FragaTjanst.stang()`), pre-flight diskvakt (`FLODEN_MIN_LEDIG_DISK_MB`, HTTP 507 utan halvskrivna filer), konfigurerbart ASGI-samtidighetstak (`FLODEN_MAX_SAMTIDIGA_BERAKNINGAR=2` → 503 + `Retry-After`) och PII-fri `/api/halsa`-telemetri (`minne_rss_mb`, `minne_grans_mb`, `disk_ledig_gb`, `exekutor`) i `#179`, samt automatisk lokal diskstädning utan S3 (`src/gemensamt/lokal_diskstadare.py`, `floden lagring stada --alla`, `deploy/floden-cache-stada.service`) med atomiskt skydd av aktiva körningar, demo, projekt, konto och symlänksmål i `#180`.
- **Rör inte:** befintliga K0–K50-kontrakt, K38-spärrar och `data/konto/`/`data/lokal/`.

### Uppdrag 20 – Minnes- och CPU-optimering i SankGraf, Ekologi & Dagsljus/webb-cacher (`S-O3`) — **klar (#181, #182, #185)**
- **Status:** **klar (#181, #182, #185)**. **Del A (`#181`, `#182`):** strömmande dagsljusmosaik (högst 1 `_Tile` i RAM åt gången), bytebudgetar och celltak i `_HORISONT_CACHE` (`128 MB`), `VarmestressLagerCache` (`32 MB`), `BullerLagerCache` (`32 MB`) och `_SvfCache` (`#181`), vektoriserad `int32`-`SankGraf` utan Python-`par_kanter`-dict (`1000×1000` `tracemalloc` 121,7 → 82,0 MB, −32,6 %; kärnan 45,3 → 27,0 MB, −40,4 %; 2,80× snabbare) samt Jacobi-förkonditionerad CG och `FLODEN_MAX_EKOLOGI_CELLER` i `ekologi.krets` (`500×500` RSS 547,0 → 165,7 MiB, −69,7 %, `rel_dR = 1,09e-13`, `bal = 1,33e-08`, `#182`). **Del B (`#185`):** ren zero-dependency Rust-kärna `rust/sankgraf_karna` (`Cargo.lock` v4, 0 externa crates, IEEE CRC-32 `.flsg`-I/O, `i32::MAX`-kontroll, `src/sankgraf/rust_brygga.py` med `FLODEN_SANKGRAF_RUST=auto|1|0`, inbyggd i `Dockerfile` + CI `bygg-rust`/`vatten-och-rust`): `1000×1000` bitidentisk paritet med **15,5–17,5 MB isolerad Rust-RSS (`16,3–18,3 B/cell`)**, **3,11×** snabbare på kuperad terräng och **18,63×** snabbare på platårik terräng, samt **18/18** i `FLODEN_SANKGRAF_RUST=1 floden testsvit` (`0,0000 %` volymfel).
- **Rör inte:** fysikinvarianter (`0,0000 %` volymfel i `floden testsvit`), `docs/DATAKONTRAKT.md` och `docs/BESLUT.md`.

### Uppdrag 21 – Lokal förberäkning utan S3, PNG ≤ 2048 px, UI-cellvarning, `floden drift arbetare` & driftmatris A/B/C (`S-O4`, `S-O5`) — **klar (#184, #186)**
- **Status:** **klar (#184, #186)**. **S-O4 (`#186`):** lokal läsning av förberäknade ZSTD-COG-rutor ur `data/forberaknat/` (`FLODEN_FORBERAKNAT_DIR`) utan S3-beroende med strikt path-traversal-/symlänksskydd (`src/geografi/forberaknad_lager.py`), deterministisk block-max/absmax PNG-nedskalning (`FLODEN_MAX_PNG_PIXLAR=2048`, `3000×3000` PNG −23,8 %, RGBA −53,4 %, peak RAM −43,0 %, bevarar 1-px gator medan GeoTIFF & pekar-`.npy` förblir full upplösning), O(1) `berakningsomfang` i `kartverktyg.py` + förvarning i Steg 2 (`webb/src/flode/berakningsomfang.ts`, 503/503 TS-tester), samt `isinstance(..., dict)`-skydd för icke-dict `run.json` i `src/webb/fragor.py`. **S-O5 (`#184`):** enhetlig pull-arbetare `floden drift arbetare` (`src/drift/arbetare_cli.py`, `--lagring lokal|s3`, `--enhet auto|cpu|cuda` med fail-fast på `cuda` utan CuPy, `SIGTERM`/`SIGINT` graceful shutdown + omedelbar lease-release, lease-heartbeat med `finally`-stopp, giftigt-jobb-isolering, 0 PII), in-container `AutoDiskStadare` (`src/drift/auto_stadare.py`, `FLODEN_AUTO_STADA_DISK=1` i `docker-compose.prod.yml`, `stoppa()` `< 0,2 s`), `floden drift stada-disk`, samt komplett driftmatris Profil A (CX23 utan S3/GPU) / B (CX33) / C (S3 + GPU) + `/api/halsa`/`507`/`503`-felsökning i `docs/DRIFT.md`.
- **Rör inte:** K38-spärrar, `docs/BESLUT.md` och befintlig rådataupplösning i GeoTIFF/pekaravläsning.

## M0 – Grund (vecka 1)

| Uppdrag | Beskrivning | Beroenden | Status |
| --- | --- | --- | --- |
| T00 | Repo, mappstruktur, CI, `run.json`-manifest, konfiguration, testsvitens skelett | – | klar |

## M1 – Markmodell för provområdet

Provområde: ca 1 km² i Hägersten-Älvsjö med gator, kantstenar, en vägbank med trumma och lite grönyta.
Exakt avgränsning väljs av Joel och läggs i `data/omraden/prov1.gpkg`.

| Uppdrag | Beskrivning | Beroenden | Status |
| --- | --- | --- | --- |
| T01 | Markmodellen: laser, byggnader, brytlinjer, trummor, osäkerhet per cell | T00 | klar (syntetiskt; verkligt provområde väntar). Markslag ur DWG-ytor, belagd yta och ortofoto med prioritet och `markslag_kalla.tif`: klart syntetiskt (grenen `markslag-dwg`); stadens lagernamn för skraffyrer väntar |
| T01b | Gatuprofiler: parametrisk rekonstruktion av körbana, kantsten och gångbana | T01 (grundraster) | klar (syntetiskt; verkligt provområde väntar) |
| T01c | Hämta öppna data från Lantmäteriet (laser, ortofoto, byggnader) till ett verkligt provområde, lokalt: `floden data lantmateriet`, `floden omrade bygg`, `exempel/fragor/omrade_*.toml` (`docs/DATA.md`) | T01 | klar mot falsk server; körning mot riktiga Lantmäteriet och Joels `prov1.gpkg` väntar |
| T09a | Testsvit del 1: syntetiska terränger med känt svar | T00 | klar |

**Klar när:** markmodellen för provområdet kan visas bredvid Lantmäteriets höjdmodell, och skillnaden i kantstenar
och trummor syns och är dokumenterad.

## M2 – Sänkgraf och statisk nivå

| Uppdrag | Beskrivning | Beroenden | Status |
| --- | --- | --- | --- |
| T02 | Sänkhierarki, volymkurvor, flödesvägar, statisk fyllning | T01 | klar (syntetiskt; verkligt provområde väntar) |
| T09b | Jämförelse med Scalgo och SMHI för provområdet | T02 | väntar |
| T02c | Takvatten (regn på tak avrinner längs fasaderna; okänd takform = brutet tak, ring = hälften till gården) och avtappning som uttrycklig parameter (standard 0 mm/h, per område) i statisk fyllning, dynamik (`vatten.dynamik`), 2D (Python och Rust), hybrid, lokal omräkning/K9 och webb; testfall A12–A13; `docs/VATTEN.md` | T02b, fas 3 | klar (syntetiskt; regeltolkningen granskas av Joel) |
| T02b | Slutsänkor (K2/v2): slutna kvarter som rotnod utan överfall med hinder, i sänkgraf, statisk fyllning, persistens, händelsestyrd dynamik (med avtappning mm/h), lokal omräkning och webb (varning, `slutsanka.tif`); testfall A10–A11 | T02, T03, fas 3 | klar (syntetiskt; avtappning efter ytkurva är en öppen fråga i `docs/MATEMATIK.md`) |

**Klar när:** var vattnet hamnar vid ett givet regn kan jämföras med Scalgo, och skillnaderna är förklarade.

## M3 – Dynamik i grafen

| Uppdrag | Beskrivning | Beroenden | Status |
| --- | --- | --- | --- |
| T03 | Händelsestyrd grafmodell, enhetssvar, scenarier, osäkerhetsintervall | T02 | klar |
| T06 | Infiltration per markslag, grundvattentak, brunnar som sänkor | T01 | klar (syntetiskt; verkligt provområde väntar) |
| R1 | Regnbibliotek: Stockholmsregn 2024 (Tabell 7) som registrerad IDF-källa, klimatfaktor som uttrycklig parameter (standard 1,4), `--idf` i CLI | T03 | klar |

**Klar när:** djup över tid i sänkorna går att räkna för hundratals regn på några sekunder, och resultatet
stämmer med de syntetiska fallen i testsviten.

## M4 – Projektlapp och före/efter (första användbara versionen)

| Uppdrag | Beskrivning | Beroenden | Status |
| --- | --- | --- | --- |
| T04 | Lappar: import (LandXML), parametriska gator, lokal omräkning, före/efter | T02, T03 | klar (syntetiskt; verkligt provområde väntar) |
| T10 | Webbklient: karta, lager, lappar, före/efter-vy; frågesidan kör K20-frågor (plan, körning, resultat) lokalt utan inloggning | T02, T20 | klar (syntetiskt; verkligt provområde väntar; kontoserver ingår inte, se `docs/ARKITEKTUR-DRIFT.md`) |

**Klar när:** Joel kan lägga in ett påhittat projekt i provområdet och se förändringen för grannarna på under en minut.

## M5 – 2D och hybrid

| Uppdrag | Beskrivning | Beroenden | Status |
| --- | --- | --- | --- |
| T05 | SFINCS som 2D-referens, subgrid, koppling till sänkgrafen | T01, T03 | klar (syntetiskt; verkligt provområde väntar) |
| T09c | Environment Agency-testfallen och hybrid mot full 2D | T05 | klar |

## M6 – Ruttanalys och rapporter

| Uppdrag | Beskrivning | Beroenden | Status |
| --- | --- | --- | --- |
| T07 | Ruttanalys: vägnät, fordon, entréer, kritiska avsnitt, vädervarning | T03 (räcker för första versionen) | klar (syntetiskt; verkligt provområde väntar) |
| T08 | Rapporter: mallar, textgenerering med kontroll av tal, export | T04, T07 | klar (syntetiskt; verkligt provområde väntar) |

## M7 – Ledningsnät och realtid (senare)

Ledningsnät kopplat i 1D (SWMM) och radarnederbörd. Kräver data från Stockholm Vatten och Avfall och beslut om
driftmiljö. Planeras när M4 är klar.

## M8 – Gemensam kärna för alla domäner

| Uppdrag | Beskrivning | Beroenden | Status |
| --- | --- | --- | --- |
| Fas 0 | Planscenario K9, utredningsfråga K10, beräkningsgraf med cache, påverkansradie (grenen `fas0-2`) | T00 | klar |
| T20 | Körmotor: K20-frågor i fil, rutvisa lösare K21, K9/K3 på K1-rutor, cache K22, jämförelser, `floden fraga` | Fas 0, T04 | klar |
| G1 | Gemensam geometri: K1 v2 (`byggnader.gpkg`, `terrang.tif`, `vegetation.tif`), `karna.geometri`, K9 `byggnad_*`/`vegetation` på v2, fasadpunkter K11, markklass per domän | T20 | klar (mergad 2026-11-21; platta tak och 10 m-standardhöjd granskas av Joel) |
| Demo 1 | Visningsbar lokalt: `floden demo` (syntetiskt kvarter, dagsljus och vatten förkörda, luft ej förkörd), `floden webb` (klient och API på en port), byggnadslager, takmask, värdeavläsning, regnkälla i resultatet, inloggning kopplad (av som standard), README "Visa Floden på din dator" | G1, T10, R1, D1 | klar (Google-inloggning prövad bara mot falsk leverantör) |
| Kartverktyg | Kartverktyg: lager och planförslag i kartan: en kartmotor (MapLibre, exakt SWEREF-omräkning), lagerpanel (Underlag, Geometri, Planförslag, Resultat), rita och ändra hus, K9 kontrollerat av kärnan, K20 och körning i samma karta, scenarier som lokala filer; ritlogik porterad från O-Tid | Webb-B, T10, G1 | klar (se STATUS; 3D-vy och verkligt ortofoto/WMS ej prövade). Sedan 2026-11-24 bor verktygen i flödet (steg 2 och 4); den gamla kartsidan `#/karta` är borttagen och adressen omdirigeras |
| 3D-vy i Three.js | 3D-vy som egen vy i lagerpanelen (Three.js, laddas vid behov): terräng och byggnader ur K1 v2 via `/api/3d/` (rutvis, nedsamplad, kvantiserade binärbuffertar), ritat förslag live, soltimmar, VSC på fasader och vattenyta ur beräkningarna, före/efter/skillnad/svep, hovring som i kartan | Kartverktyg, G1 | klar (prövad med programvaru-WebGL; luft, buller, vegetation och vattnets tidsreglage ej i 3D, se `docs/WEBB3D.md`) |
| Webb-B | Webben begriplig för planerare: Start/Projekt/Karta/Utredningsfrågor/Om beräkningarna, demokvarteret som tydligt påhittat projekt med siffror ur körningarna, en statuskälla (`/api/moduler`), inget som låtsas fungera (förvaltning och organisationsväljare bara med inloggning och kontodata), tester mot platshållare | Demo 1, T10 | klar (se STATUS) |
| Dagsljus fas 1 | Horisontprofiler, soltimmar, SVF och VSC (BRE) som rutvisa lösare, facittester (grupp E) och `docs/DAGSLJUS.md` | Fas 0, T20 | klar |
| Dagsljus fas 1b | Dagsljus på K1 v2: `karna.geometri.las_ytmodell`, fasadpunkter K11, K9-scenarier före/efter, K ≥ 180 för skuggstudier | G1, Dagsljus fas 1 | klar |
| G2 | Luft och buller på gemensam geometri: markklass per domän (buller, luft) i `data/markklasser.toml`, luft ur K1 v2 (`karna.geometri.mosaik`/`luftgeometri`, lösarna `luft.vindkomfort`/`luft.halt`, K9 med jämförelse), bullerscen och mottagare ur K1 v2 och K11 (`buller.scen.k1v2`) samt K21-skisslösare `buller.nord2000` (`src/buller/losare_k21.py`, #171) | G1, Spår L (L-a, L-d, L-k), M9 (B3) | klar (mergad inkl. K21-skisslösare `buller.nord2000` #171 med `nord2000_konform = False`, rapport spärrad) |
| Dagsljus fas 5 | Dagsljusfaktor (DF) i typrum som riskklassning ovanpå VSC på K11-punkter (fönsterarea, rumsdjup, glasning, inre reflektion); alternativt reflekterat ljus (externt reflekterad komponent) och Radiance-referens för utkragningar | Dagsljus fas 1b | redo (förslag, Joel bekräftar) |

Domänerna ansluter enligt `docs/KARNA.md` (nodgraf) eller `docs/ANSLUTA_LOSARE.md` (rutvisa lösare).

## M10 – Modern matematik och produktionspass (Neon, 2026-11-22 till 2026-11-23)

Tillägg av en annan AI (Neon) ovanpå `6ef22ae`, införda utan uppdrag i planen. Granskade och dokumenterade i
`docs/BESLUT.md` (2026-11-23) och `STATUS.md`. **Fristående** betyder testad men inte inkopplad i något
användarflöde (se modulernas docstrings).

| Del | Beskrivning | Status |
| --- | --- | --- |
| Vattenkärnan | Hastighet v = \|q\| / max(h_före, h_efter), punkt-implicit friktion med u_max i CFL, ny subgrid-konveyans, brytlinjer och öppningar i `losare_2d._kor_2d` (`cbaba1d`, `7132e0e`, `1350379`); facittest för hastighet och CFL tillagda 2026-11-23 | klar, beslutet i `docs/BESLUT.md` |
| Q2 bifurkationer | `sankgraf.bifurkation` (K34, K35), a posteriori-felindikator `tvad.felindikator` och `POST /api/analys/bifurkationer` (K36) med panel i webbklienten; `tools/exportera_q2_underlag.py` | klar, inkopplad i webben (endpunkten) |
| Ekologi (Etapp 2) | K44 (artprofil) och K45 (lösaren `ekologi.konnektivitet`, `stromtathet.tif`, `ekologi.json`, `POST /api/analys/ekologi`), demofrågan `demo_ekologi`, ämnet Ekologi i webbflödet, `docs/EKOLOGI.md`. Allt skiss. | klar (skiss; profilparametrar utan källa) |
| Ekologi, habitatnätverk (K47) | Nätverk med signalarter som konfiguration (`data/ekologi/natverk/*.toml`, källa och sida per värde), p(d) = 2^(−d/d50) med märkt antagande d50 = tröskel/2, källbaserat intervall, ändligt motstånd som förval, NMD-inläsare (`data_inlasning.nmd`), VMI-lager (`data_inlasning.vmi`), nätverksval i webb och API, `docs/EKOLOGI.md` omskriven efter `docs/ekologi/habitatnatverk-svensk-stadsmiljo.md`. Metodstatus `skiss`: parametrar källbelagda (kommunala modellval), biologisk säkerhet låg. NMD och VMI är valfria lager i geografins manifest (K46, `floden geografi mappa --nmd --vmi`). Habitat: kandidater 111–114/121–124 (barrskog) och 116/117/126/127 (ädellöv), snävt urval som jämförelse, resultat kallat "potentiell livsmiljö, okänd kvalitet". **2026-11-24 (grenen `ekologi-trad-kommun`):** valfritt trädlager för ädellövsambandet byggt (`[[valfritt_lager]]` med `status = "byggt"` i `adellov-nacka.toml`: skiva 20 m (Nacka) som NMD 116, undantag från minsta area, urval på trädslag och valfritt stamomfång; indata `tradpunkter` och `anvand_trad`, geografins lager `lager.tradpunkter` via `floden geografi mappa --trad`, stängt tills `--villkor-kontrollerade`; bara punkt, trädslag och stamomfång sparas; `src/ekologi/tradlager.py`), och kommunförvalet flyttat från `data/ekologi/kommuner.toml` (borttagen) till avsnittet `[ekologi]` i `data/kommuner/<kommun>.toml` (strikt i `src/kommuner/konfig.py`). Inget nytt K-nummer (K45, K46, K47 och `floden-kommun/v1` additivt). **Kvar:** köra trädlagret mot en riktig trädinventering (stängd fil, lokalt) | klar (syntetiskt; NMD och VMI inte körda mot riktiga filer, se `docs/DRIFT.md`; grenen `ekologi-natverk`). 2026-11-23: lösaren läser NMD/VMI ur geografins manifest (indata `geografi`, K45 additivt, `rapporter-fler`) |
| Ekologi, nästa steg | Köra NMD- och VMI-inläsarna (och geografivägen) mot riktiga filer på servern; lokal körning av Stockholms nätverk mot stadens biotopdatabas; köra trädlagret (`--trad`, `anvand_trad`) mot en riktig, lokal trädinventering; registrera lagren i `src/geografi` när den finns på main; källhänvisning för artprofilernas parametrar utöver nätverkens | väntar |
| Fristående moduler | CELF i ruttanalysen (`rutt.kritiska`), `luft.kanslighet`, `buller.optimering`, `dagsljus.intervall`, `dynamik.intervall`, `rapport.r2_domaner`, `luft.partiklar`, `dagsljus.uppdatera_horisont_inkrementellt`, `buller.operator.energi.pruna_med_energibudget` | **inaktuell** (2026-11-25): ersatt av raden "Matematikmoduler: inkopplade i API:t, inte i klienten" nedan; flera av modulerna är sedan #57 inkopplade i API:t |
| Matematikmoduler: inkopplade i API, K21 och UX | CELF i ruttanalysen (`rutt.kritiska`, `POST /api/rutt`), `dynamik.intervall`, `dagsljus.intervall`, `luft.kanslighet` (MKN-intervallet), `buller.optimering` (K40–K43, #57); sedan #137–#141 och #158 även CELF i `ekologi.intervall` + känslighetslager, ögonblicksskugga i UX, inkrementell sänkgraf och inkrementell dagsljushorisont (`SvfMark`/`SoltimmarMark`) i K21; **fortfarande fristående:** adjungerad känslighet och CELF i `luft.kanslighet`, `luft.partiklar`, `buller.operator.energi.pruna_med_energibudget` | klar som moduler (uppdaterad 2026-11-26) |
| Matematik och forskning | `docs/MATEMATIK.md` per domän (formel, kod, kontrakt, facittest, status; öppna frågor Q1–Q5) genererat ur `data/matematik/metoder.toml` och `data/mcp/metodstatus.toml` (`tools/generera_matematik.py`, test `tests/gemensamt/test_metodregister.py`); sidan `#/matematik` i appen (kontomenyn, inloggning krävs) | klar (#69) |
| Göteborg | `data_inlasning.goteborg`, lagerprofil `goteborg_baskarta`: testkommun i EPSG:3007; formatet är antaget och aldrig provat mot tjänsten, testerna är syntetiska | klar (syntetiskt) |
| Webb och drift | ASGI-adapter (`webb.asgi`), projektisolerad 3D-terrängcache, 2D/3D-svep, WebGPU-motor för dagsljus med fallback, WGSL-skuggare, säkerhetsfixar inför server | klar |
| Övrigt | alla 13 SWEREF 99-zoner (EPSG:3006–3018), SMHI MetObs-klient, tvåfraktions-PM10 (`luft.partiklar`, fristående) | klar |

## Rekommenderad fördelning på agenter

- **En agent per uppdrag**, aldrig två i samma uppdrag samtidigt.
- Uppdrag som bara rör kontrakt och tester (T00, T09) passar en snabbare, billigare modell.
- Uppdrag med numerik eller geometrisk robusthet (T01b, T02, T03, T05) behöver den starkaste modellen och en
  människa som granskar mätvärdena.
- T03 innehåller frågor till forskningsparten. De samlas i `docs/MATEMATIK.md` i stället för att lösas av agenten.

## Spår L – Luft (3D)

Separat spår, licens MIT (`src/luft/`). Detaljer, matematik och färdplan i `docs/LUFT.md`.

| Uppdrag | Beskrivning | Beroenden | Status |
| --- | --- | --- | --- |
| L-a | LBM-LES 3D, linjär spridning med adjungerad lösning, NO₂-kemi, vindbibliotek, statistik, export, CLI | – | klar |
| L-b | Serverkörning med CuPy, prestanda och minne | L-a, server | pågår (lokal `wgpu` Metal 4 + live Colab `Tesla T4` uppmätta; permanent GPU-servernod `S9` väntar) |
| L-c | Vindtunnelvalidering (CEDVAL A1-1 / Michelstadt): `src/luft/cedval.py`, COST 732-mått, `tools/validera_cedval.py`, `docs/luft/cedval.md` | L-a, data | **klar (#169, CPU-baslinje & ramverk; väntar på lokala vindtunnel-CSV-data & GPU)** |
| L-d | Väggmodell, inflödesturbulens, rättade randvillkor, prestanda | L-a | klar |
| L-f | TVD-advektion och snabbare lösare (`wgpu` + `CUDA`/`CuPy`) | L-a | klar (CPU + `wgpu` Metal 4 + `CUDA`/`CuPy`) |
| L-g | Emissionsmodell vägdamm (NORTRIP-typ) och avgaser | L-a | klar (kalibrering väntar på data) |
| L-k | Vindkomfort och vindfara för höga hus (NEN 8100, Lawson), före/efter | L-a | klar |
| L-h | Validering mot mätstationer | L-c, L-g | väntar |
| L-i | Luft på gemensam geometri (K1 v2, K9, markklass) och K20-lösare | L-a, G1 | klar (geometri och lösare; Luft-flik #124; `luft.toml` + intern timserie `luft.halt → luft.mkn` #152; Steg 3 rapport #151, #153) |

## M9 – Buller enligt Nord2000 (parallellt spår)

Uppdragen och deras status står i `tasks/B00-buller-oversikt.md`; kontrakt i `docs/buller/KONTRAKT.md`.

| Uppdrag | Beskrivning | Beroenden | Status |
| --- | --- | --- | --- |
| B3, B6 | Bullerscen, profiler, källsegment, fasadpunkter, banfinnare | – | klar (första version); scen och mottagare ur K1 v2/K11 klara (G2) |
| B4a | Akustiska grundfunktioner och baslinjekärna (inte Nord2000) | – | klar |
| B8, B9 | Operatorlager, klustring med felgräns, inkrementell omräkning, lägen och manifest | KB1–KB2 | klar (första version) |
| B1, B5 | Testfall grupp N (lokalt, ej i repot) och källmodell väg med direktivitet | källmapp | klar (första version) |
| B4 | Referenskärna Nord2000: delmodell 1–10 inkl. markbegränsad cirkelstråle, spridningskoherens och `overgangshojd="bis"` (P-S6, #122: **57 av 80 godkända** [43/62 rak väg, 10 kurvig väg, 4 stadsgata], 15 ska utredas, 4 underkända `N18R052`/`062`/`102`/`103`, 4 ej körbara årsmedel `N18A1–A4`, se `docs/buller/logg/P-S6.md`); K21-skisslösare `buller.nord2000` klar (#171, `docs/buller/k21.md`, rapport spärrad); årsmedel (`VTT-R-02530-06`) och 4 underkända fall återstår; `nord2000_konform = False` | B1, källmapp | pågår (K21-skiss klar #171) |
| B7, B10–B13 | Snabbkärna, rapport, jämförelse, gradienter, vågfysik | B4 | väntar |

**Klar när:** rapportläget kör med en kärna som passerar testsvit grupp N, och en jämförelse mot en utredning i
etablerad programvara är redovisad.

## R – Rapporter i två steg, styrda via MCP

AI frågar, väljer körningar och skriver; Floden räknar och äger varje tal (belägg per värde). Se `docs/MCP.md`.

| Uppdrag | Beskrivning | Beroenden | Status |
| --- | --- | --- | --- |
| R0 MCP-server | Floden som MCP-server (`src/floden_mcp/`, `floden mcp`, stdio och Streamable HTTP): läs-, plan-, kör- och loggverktyg över samma kärna som webben, belägg på varje tal, dataklasser med enkel policy, körlogg (hashkedjad JSONL), karta som PNG, `docs/MCP.md` | K0, K9, K20–K22, D1 (HTTP) | klar (alla metoder märkta skiss) |
| R1 Påståenden och belägg | Påståendemodell (text + belägg per tal), kontroll att varje tal i en text finns i en körning, skissrapport: K32/K33, frågekatalogen (SK-frågor mappade), deterministisk kontroll inför export, skissunderlag skyfall nivå 1 med Word och PDF, MCP-verktyg, referensflöde, rapportlista i webben (`docs/RAPPORTER.md`) | R0 | klar (bara skyfall, nivå 1; inställningar och språkprofil "sbk" tillagda 2026-11-22) |
| R2 Beställning, frågekatalog, mottagare | Beställning (K30: syfte, skede, mottagare, ämnen, frågor, scenario) styr urval och ingress; frågekatalogen i repot nås via `GET /api/fragekatalog` och MCP `fragekatalog_sok` med markering per fråga; skissunderlag dagsljus och sol, ekologi (EK-01 till EK-15; ECA, PC och strömtäthet med belägg), luft (LU-01 till LU-15; `luft.mkn`-intervall samt 3D-`luft.halt`/`luft.vindkomfort`/`luft_skiss`) och buller (`BU-01` till `BU-15`; `docs/RAPPORTER.md`) | R1 | klar på skissnivå (skyfall, dagsljus/sol, ekologi, luft och buller med obligatoriska `skiss`-/`NORD2000_KONFORM = False`-brasklappar via `RAPPORT_SPARRAD = False` i R3/`e9bb49b`; `16/16 skiss` och `nord2000_konform = False` oförändrade; `docs/buller-och-luft-brister.md`) |
| R3 Formell rapport (steg 2) | Rapport med validerade metoder (`rapport`-status), granskning och signering av människa | R1, R2, validering | väntar |
| R4 Roller, modellval, datapolicy | Roller (utforskare, skribent, granskare), vilken modell får vilken dataklass | R0, D1 | väntar (maskinåtkomst med token över HTTP, projektroller i verktygen och spärren för icke-öppna data: se R4a) |
| R4a MCP på servern | Personliga MCP-token, `/mcp` bakom kontoskyddet på floden.berring.se, projektroller i verktygen, spärr för icke-öppna data (K38); steg 2: OAuth för Claude-appen | R0, D1, S1 | klar (steg 1 och 2; riktig koppling från Claude-appen ej provad) |
| R5 Export och arkiv | Export (PDF/Word) med körloggen som bilaga, arkivering och spårbarhet | R3, R4 | väntar |

## Drift – konton (D)

Se `docs/ARKITEKTUR-DRIFT.md` och `docs/KONTO.md`.

| Uppdrag | Beskrivning | Beroenden | Status |
| --- | --- | --- | --- |
| D1 Konton | Google-inloggning nu, SSO förberett: `src/konto/` (OIDC med PKCE, SQLite-konton, organisation/förvaltning/projekt, sessioner med CSRF, HTTP-adapter, läge `inloggning = "av"`); Entra/generisk OIDC finns men är inte på | BESLUT "Drift" | klar (ansluten i `src/webb/api.py`, se `docs/KONTO.md` avsnitt 8); riktig Google-klient på plats (S3, 2026-11-23) |

## Drift – server (S)

**Etapp 3 (pågår, Joel 2026-11-23): geografi först.** Ordningen är S5 mappa `goteborg-test`, S6 mät den, S7 Hägersten-Älvsjö med
Skärholmen, S8 Stockholm (`docs/ARKITEKTUR-DRIFT.md` 0b). Kön och demoläget (tidigare S5 och S6) är S5k och S6d.

Joels beslut 2026-11-22 (`docs/BESLUT.md`): basserver hos Hetzner, arbetare vid behov, egen bucket i O-Tids Object
Storage, månadsbudgetar och demo först. Se `docs/DRIFT.md`.

| Uppdrag | Beskrivning | Beroenden | Status |
| --- | --- | --- | --- |
| S1 Avbildning | `Dockerfile` (webb, Rust-verktyg, Python), `deploy/start.sh` (vägrar starta utan inloggning), `docker-compose.prod.yml` med Caddy, avbildning i ghcr.io efter grön CI | D1 | klar (live 2026-11-23) |
| S2 Basserver | Eget Hetzner Cloud-projekt `floden`, CX23 i hel1, DNS `floden.berring.se`, Google-klient | S1 | klar (servern live 2026-11-23, https://floden.berring.se) |
| S3 Inloggning i drift | Riktig Google-klient, första administratören, inbjudningar | S2 | klar (Google-inloggning och superadmin på plats 2026-11-23; inbjudningar sköts nu i webben, se E1) |
| S4 Förråd och backup | Bucket `floden` / `floden-oppen-eu` i Hetzner Object Storage, sha256-nycklar, lokal LRU-cache med daglig städning (`deploy/floden-cache-stada.{service,timer}`), presignerade URL:er, online timkopia av `konto.sqlite` (`floden konto backup\|verifiera\|halsa`, `deploy/floden-konto-backup.{service,timer}`) | S2 | **kod och systemd klara (#120, #142, #147, #154, #156)**; skarp driftsättning av bucket och timers på servern väntar (Joel) |
| S5 Geografi `goteborg-test` | Geografin som objekt (K46, `src/geografi/`): `floden geografi mappa goteborg-test --konto <superadmin>` hämtar och bygger kärna (Haga, 500 m) + buffert (dagsljus H/tan 5° och tillrinning uppströms), innehållsadresserade lager och manifest; `floden projekt skapa --geografi goteborg-test@v1 --avgransning ...` med scenario som diff (K9) och körning av skyfall och dagsljus (`docs/DRIFT.md`, `docs/DATAKONTRAKT.md` K46) | S3, E1 | **pågår (etapp 3)**: kod, NaN-diagnos (#127), skarvfria flerpakets-vattenytor (#161) och tester klara; ej körd mot riktiga Lantmäteri-/Göteborgstjänster (ommappning `goteborg-test@v2` väntar) |
| S5b Skapa i webben | Steg 1 "Nytt projekt" (`#/nytt`, `GET /api/geografier`, `POST /api/projekt`, MCP `projekt_skapa`; superadmin, organisationsadmin och ägare; skaparen blir utredare) och Steg 3 "Rapport" (`POST /api/projekt/<id>/rapporter`, asynkront jobb med status, kontroll och export till PDF och Word för skyfall, dagsljus/sol, ekologi, luft och *läget idag*, #143/#151/#153), kontrakt K48, `docs/KONTO.md`, `docs/DRIFT.md` | S5, E1, R2 | **klar (syntetiskt)**: inte körd mot servern, riktig Google-inloggning eller riktiga geografidata; polygon är projektets riktiga avgränsning; Steg 2–3 för geografiprojekt: se S5c |
| S6 Mätning av `goteborg-test` | Tid, minne och disk per ruta och körning på servern; ersätter uppskattningarna i `floden geografi planera` (#157) och `docs/ARKITEKTUR-DRIFT.md` 5 | S5 | väntar |
| S7 Hägersten-Älvsjö med Skärholmen | Geografi nummer två (en stadsdel), batchkörning på stor maskin (klass `batch`, CCX53/CCX63); planeringsverktyg `floden geografi planera` (#157) | S6 | planeringsverktyg **klar (#157)**; skarp mappning väntar på S6 |
| S8 Stockholm | Hela Stockholm som geografi | S7 | väntar |
| S5k Kö, arbetare och kostnadsbok | Jobbkö med pull över HTTPS (O-Tids `geo-server.ts`), klass `liten`; kostnadsbok, månadstak per klass, uppskattning och godkännande per körning, larm 50/80/100 %, daglig avstämning mot leverantören (var S5 före "geografi först", 2026-11-23) | S4 | väntar |
| S6d Demoläge | Färdigräknade exempel, besökare läser och gör lätta skisser, tunga körningar bara för superadmin (var S6) | S5k | väntar |
| S7b Benchmarksvit | `floden benchmark`: fasta fall (skyfall, dagsljus, luft, buller), tid (median), minne (RSS och tracemalloc) och avvikelse mot facit, format `floden-benchmark/v1` (K37), jämförelse `--jamfor`; GPU-prov i webbläsaren `#/prov/webgpu` (superadmin) mot serverns f64-facit (`docs/benchmark/README.md`, `docs/WEBGPU-ARKITEKTUR.md` 5) | D1 | klar för servern (baslinje i delad container, `docs/benchmark/2026-11-23-container.json`); GPU-provet kördes på Joels Mac 2026-11-23 (`docs/benchmark/2026-11-23-mac-webgpu.json`: dagsljus ≈ 79 ×, vatten 2D ≈ 25 ×; SVF-fältet 0,0126 över toleransen 0,01; orsaken utredd 2026-12-04: diagonala riktningar och grafikkortets `sin`/`cos`, se `docs/SNABBSKISS-PLAN.md`). Snabbskiss i webbläsaren: plan klar, bygget väntar på Joels beslut om K51 (`docs/VANTAR-PA-JOEL.md` avsnitt 6) |
| S9 GPU | Klass `gpu` hos Verda (L40S), L-b-mätning, vindbibliotek för ett kvarter med höga hus | S5k, L-b | väntar (Joel: konto och budget) |
| S10 Kvoter | Kvot per konto och organisation (förval 0), inbjudan med kvot; först därefter delning | S5k, S6d | väntar |

## Drift – etapp 1 i webben (E)

Etapp 1 av driftplanen (`design/server-och-drift.md`): det som behövs för att användare ska kunna ta sig in och arbeta på den
körande servern, utan serverkommandon. Backup (S4) ingår inte.

| Uppdrag | Beskrivning | Beroenden | Status |
| --- | --- | --- | --- |
| E2 Organisationsroller | Roller medlem < ledare < organisationsadmin < ägare; ledare läser och organisationsadmin/ägare utreder i organisationens delade projekt (`organisation_synlig`, förval privat; `Register.effektiv_projektroll`, används av webb, API, körningar och MCP); inbjudan till organisationen i webben (Administration) och serverkommandona `skapa-organisation --agare`, `bjud-in-organisation`, `kontostatus`; schemaversion 5-6 | E1 | klar (#70; regeln väntar på att föras in i BESLUT, se STATUS) |
| E1 Nycklar, administration, städning, MCP | **Nyckelsida** (`/konto/nycklar`, `#/nycklar`): egna API-nycklar för Lantmäteriet och Anthropic, krypterade med Fernet i `konto_nyckel`, hemlighet i `FLODEN_NYCKELHEMLIGHET` (avstängd utan den), visas aldrig igen (bara datum och fyra sista tecken), aldrig i loggar eller svar; Lantmäteri-hämtningen använder kontots nyckel när inloggning är på. **Administration** (`/konto/admin`, `#/administration`, superadmin och organisationsadmin): bjud in till projekt (`lasare`/`utredare`), se inbjudningar och medlemmar, ändra och ta bort roll, spärra konto. **Städning:** arbetsbänken ut ur menyn och Om beräkningarna (bara adressen, bara superadmin eller lokalt); startsidan visar kontots projekt (`/api/projekt` per konto, demokvarteret inräknat); länkarna Nycklar och Administration i sidhuvudet. **MCP:** `projekt_lista` per konto; nycklar och administration når inte AI:n (`docs/MCP.md`). Dokumenterat i `docs/DRIFT.md`, `docs/KONTO.md` avsnitt 10-11, `deploy/prod.env.example` och `docker-compose.prod.yml` | S3, D1, R0 | klar (#51; klienten är typkontrollerad och enhetstestad men inte prövad i webbläsare; `FLODEN_NYCKELHEMLIGHET` ska sättas på servern, se STATUS) |
| S5c Kartverktyget för geografiprojekt | Steg 2 (rita, spara, planera, köra; `/api/kartverktyg/<projekt>/...`, `/api/analys/*` och MCP) för projekt i en geografi: projektkälla (`src/webb/projektkalla.py`) med projektets markmodell, byggnader och frågor (`skyfall.toml` med IDF, `dagsljus.toml` inkl. `svf_mark` + höstdagjämning, `ekologi.toml`, `luft.toml`) klippta till projektets rutor och avgränsning (polygon), dataklass ur `oppenhet.toml` (MCP nekar stängda projekt), roller som övriga projekt | S5b | **klar (syntetiskt, #100, #144, #146, #152, #158)**: provat mot påhittad geografi (1- och flerruts), inte mot servern eller riktig Göteborgs-/Stockholmsdata |
| U1 UX-genomgång | Genomgång av alla vyer som en planarkitekt möter dem (`docs/UX-GENOMGANG.md`, bilder i `docs/bilder/ux/`, `tools/ux_skarmbild.py`); små P1/P2-åtgärder gjorda (projektlistan, steg 3–5, roller, formulär) | E1, S5b | klar (genomgång och små åtgärder) |
| U2 Rapport på användarens körning och val | Rapporten ska bygga på det ritade förslagets körning och valda frågor, inte förvald körning (fynd 1 i UX-GENOMGANG) | U1 | klar (#97: `fragor`, `scenario`, `korning_id` i K48, panelen "Rapporten bygger på", MCP `rapport_skapa` utan `korningar`, polygonens text i beläggen) |
| U3 Ett skal | Flödets sidhuvud på alla sidor (stegrad bara i ett projekt); `#/projekt/<id>` omdirigeras till flödet, `#/fragor` är en ren frågekatalog, okända och gamla adresser omdirigeras | U1 | klar |
| U4 Ordlista, felmeddelanden, tillgänglighet | Gemensam ordlista (`docs/UX-GENOMGANG.md`), fel med handling (`flode/felhandling.ts`: Nytt projekt, projektlistan, steg 2–5), fast handlingsrad i steg 3 och steg 5, steg 3 utan förslag (Rita ett förslag / Visa projektets befintliga resultat), Nytt projekt förklarar 401/403, filfält med etikett, pekytor | U1 | klar (#98) |
| U5 Resterande UX | (a) **klar (#99, #143)**: beräkna och skapa rapport på "läget idag" utan förslag; (b) **klar (#155)**: kort i stället för tabeller på smal skärm i Administration; (c) **klar (#159)**: kartvärden med tangentbord (Steg 2 kartcentrum, `Alt+I`, piltangenter, `aria-live`); (d) **klar (#159)**: hopfällbar ordlista och konsekvent terminologi i Steg 2; (e) **klar (#155)**: statusprickarna i rapporten med synlig text (`role="status"`); (f) en beställning i stället för två (sammanhållet 3-stegsflöde #129; ev. avveckling av äldre `#/p/<projekt>/fragor`-dubblett i `webb/src/flode/fragor.ts` kvar); (g) **klar (#155)**: projektraden med roll, organisation och delning samt tomtext för inloggad | U4 | **klar för a–e, g** (#99, #155, #159); f kvar som städning |


## Ritverktyg för marken (R) – design 2026-11-24

Design: `docs/design/RITVERKTYG.md` (Joels önskan 2026-11-24: generellt kartverktyg, 3D-hus, mark i nivåer, kontroll av skarvar). Alla kontraktsändringar är additiva.

| Uppdrag | Beskrivning | Storlek | Beroenden | Status |
| --- | --- | --- | --- | --- |
| R1 Skarvkontroll | `sankgraf.skarvkontroll` (nya/djupare sänkor vid kanten på ny mark, före/efter), `markhojd` i `validera`, fältet `skarvar` (K49), tester med syntetiska markmodeller och demokvarteret | S–M | G1 | klar (#101) |
| R2 Lagermodell | Ritlager med roll (byggnad, mark, hårdgjort, vegetation, vatten, brytlinje, öppning), geometri, stil, synlighet, låsning, källa, dataklass; mallar; K50 | M | R1 | klar (#103): `karna.ritlager` (K50, översättning per roll, dataklass), `data/ritlager/standard.toml`, API additivt, ritlagerpanelen i steg 2; brytlinjer och öppningar räknas först i R3 |
| R3 Linjer och ytor | Rita linje/yta med z, fäst mot linjer, följ kant, klipp, slå ihop, vänd, förenkla, tangentbord, fingerräckvidd; K9 `brytlinje_ny`, `oppning_ny` (porterat ur O-Tid) | L | R2 | klar (#104): `linjeverktyg.ts`, `linje.ts`, `foljkant.ts`, `tangenter.ts`, `egenskaper.ts`; K9 `brytlinje_ny`/`brytlinje_bort`/`oppning_ny` räknas i skyfallet; ej prövat i webbläsare |
| R4 Mark i nivåer | Lutande yta, slänt i dagsljus, exakt kantavstånd utan halvcellstrappa, `delta_m`; `markhojd` `lutning`/`slant`, K3 `HojdYta` additivt | L | R1 | klar (kärnan och API:t, `lapp.markniva`; klientens ritverktyg är R3/R5) |
| R5 Skarv i klienten | Fynden i kartan och i steg 2, "Jämna ut skarven" (slänt eller utlopp) och ny kontroll | M | R1, R3, R4 | klar 2026-11-24 |
| R6 3D | Takformer i `extrudera`, ny mark och slänter, murar som brytlinjer, live | M–L | R3, R4 | klar 2026-11-24 |
| R7 Pekskärm | Håll för att flytta, fingerräckvidd, stora handtag, egna tangentbindningar | S–M | R3 | klar 2026-11-24 (prövad i Chromium med beröringsemulering, `tools/ritverktyg_prov.py`; ej prövad på en riktig telefon) |
| R8 Geografiprojekt i webben | Nytt projekt med OSM-bakgrund och sammanfattade varningar; markmodellen (skuggning, höjdkurvor, markhöjd) och OSM som lager i steg 2 och 4; markhöjd under pekaren; "Spara förslag" med status; prov mot syntetiskt geografiprojekt | S–M | R7 | klar 2026-11-25 (prövat i Chromium mot påhittad geografi; OSM-plattor ersatta av påhittade bilder i provet, riktiga OSM nåddes inte; ej prövat mot Göteborgs riktiga data) |

## Om Floden och jämförelseprov (2026-11-25)

Joels önskan 2026-11-25: programmet ska säga vad det kan nu, vad planen är och hur det står sig mot kommersiella verktyg. Sidan `#/om` ("Om Floden") och `docs/OM-FLODEN.md` genereras ur `data/om/floden.toml` (`tools/generera_om.py`). Jämförelsen skiljer mellan det som är uppmätt i Floden, det som tillverkarna själva har publicerat (med länk) och det som inte är mätt. Det finns ingen jämförande mätning av samma fall i Floden och i ett annat verktyg, och sidan anger därför ingen faktor mot någon produkt.

| Uppdrag | Beskrivning | Beroenden | Status |
| --- | --- | --- | --- |
| U7 Om Floden | Sidan `#/om` byggd ut (vad Floden kan nu per ämne med metodstatus och testat, arbetsflödet, planen, uppmätta tal med källa, offentliga uppgifter om andra verktyg med länk, det som inte är mätt, vad andra har som Floden saknar); `docs/OM-FLODEN.md` och `webb/src/om/data.generated.ts` genereras; test att filerna är i takt, att varje belägg står i sin källa och att körtiderna stämmer mot `docs/benchmark/` | U3 | klar (#112) |
| J1 Jämförelseprov | **Förslag, görs inte utan Joels besked.** Samma fall i Floden och i ett referensverktyg per ämne, på samma maskin: skyfall (Environment Agency Test 8A och Hunter D1 mot ett 2D-referensverktyg som Joel har licens till, till exempel TUFLOW, MIKE 21 eller InfoWorks ICM), dagsljus (SVF, soltimmar och VSC i ett gaturum mot Radiance, som är öppet), ekologi (samma landskap mot Circuitscape och Conefor, som är öppna), buller (grupp N-fallen mot SoundPLAN eller CadnaA). Mäts: körtid (median efter uppvärmning, samma maskin och trådantal), avvikelse mot referensverktyget och mot facit, inställningar och versioner redovisas. Resultat i `docs/benchmark/jamforelse/`; först därefter får `#/om` visa en faktor, och bara för det fall som är mätt. Kräver licens eller konto hos tredje part och är därför ett beslut för Joel (AGENTS.md, stoppvillkor: kostnad och extern part) | S6, T09b, B4 (för buller) | förslag (Joel bekräftar) |

## Sist – OAuth för Claude-appen (parkerat 2026-11-23, Joels beslut)

Claude-appen ansluter i dag med en personlig MCP-token som begärandehuvud (`authorization: Bearer fl_mcp_…`,
autentisering "Ingen inloggning"). OAuth-flödet (PR #58, #60–#64) når hela vägen till godkännandet men slutar
utan kod: loggen 2026-11-23 18:3x visar `GET /oauth/authorize -> 200`, `POST /oauth/authorize -> 302` och
sedan inget `/oauth/token`, och varken "kod utfärdad" eller "godkännande avvisat" loggas. Nästa steg när det
tas upp: logga vart 302:an pekar (felkod eller kod, aldrig koden själv) och prova hela flödet mot en lokal
Claude-liknande klient. Rättat hittills: Origin claude.ai (#60), Origin null (#61), okänt scope (#62),
saknade formulärfält (#64).
