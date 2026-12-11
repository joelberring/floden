# Validering

Varje ändring som påverkar resultat körs mot testsviten. Mätvärdena skrivs i `STATUS.md`.

## Testsvitens delar

### A. Syntetiska fall med känt svar (T09a)

Små terränger där svaret kan räknas för hand eller analytiskt.

| Fall | Kontrollerar |
| --- | --- |
| A1 Enkel sänka, konstant regn | Fyllnadstid och slutvolym |
| A2 Två sänkor i serie | Överfallsordning och tidpunkter |
| A3 Två sänkor som slås ihop | Sammanslagning och gemensam nivå |
| A4 Lutande plan | Flödesväg och gångtid |
| A5 Gata med kantsten och rännsten | Att vatten stannar i rännstenen tills kantstenen överskrids |
| A5b Snedställd gata med 3D-kantsten | Rotationsinvarians (0°, 20°, 45°) i gångtid, maxdjup och infartsandel (< 5 %) samt volymfel < 0,1 % för 1D-rännstenslänk kopplad till 2D |
| A6 Sänkt kantsten vid infart | Att vatten lämnar gatan just där |
| A7 Vägbank med och utan trumma | Falsk damm utan trumma |
| A8 Port genom byggnad | Att vatten passerar porten |
| A9 Brus i terrängen | Att persistensfiltret tar bort små falska sänkor men inte verkliga |
| A10 Sluten gård | Slutsänka (K2/v2): gård 10 × 10 m helt omgiven av byggnader, plant golv, 50 mm regn (300 mm/h i 10 min). Djup = regnvolym / area = 50 mm i alla 1 600 celler, hinder 16,00 m (lägsta taket). Fallets definition: regn på tak räknas inte (`takvatten = false` i `fall.toml`). Graf och 2D (lokal tröghet) mot facit |
| A11 Sluten gård med avtappning | Som A10 (`takvatten = false`), 120 mm/h i 15 min och avtappning 60 mm/h (fas 3): djup (120 − 60) mm/h · t till 15 mm vid 15 min, sedan −60 mm/h, tomt vid 30 min; avtappat 3,0 m³. Händelsestyrd dynamik mot förloppet, 2D med samma avtappning i topp och slutdjup. Samma förlopp via K20-frågan (`vatten.dynamik`, `avtappning_mm_h` och `avtappning_omraden`) i `tests/karna/test_avtappning_fraga.py` |
| A12 Sluten gård med takvatten | Som A10 med takvatten: kvarteret är ett ringhus, så hälften av takets regn (224 m² · 50 mm / 2 = 5,6 m³) rinner till gården. Djup = (5,0 + 5,6) m³ / 100 m² = 106 mm, i statisk fyllning, händelsestyrd dynamik och 2D (efter 1 800 s) |
| A13 Hus i tråg | Hus 12 × 6 m (okänd takform) med ett slutet tråg vid varje fasad, 50 mm: varje trågs volym = eget regn (avrinningsytan) + takvatten; långsidorna får 1,8 m³ var, gavlarna 0. Graf mot facit, 2D mot grafen |

A10 och A11 kör både sänkgrafen och 2D-lösaren och redovisar skillnaden i kommentaren. Uppmätt 2026-11-22: A10 graf
0 m och 2D 7,5e-10 m från 50 mm (|graf − 2D| = 0 i float32), volymfel 0,0000 %; A11 graf 8,3e-16 m från förloppet,
2D topp 15,00 mm och slutdjup 0,00 mm. På sluttande gårdsgolv (enhetstest `tests/tvad/test_slutsanka_2d.py`) skiljer
graf och 2D högst 0,14 mm (2D:s kvarvarande film), med samma volym.

Takvatten (2026-11-22, `docs/VATTEN.md`), uppmätt: A12 graf 0 m, dynamik 0 m och 2D 1,3e-6 m från 106 mm
(2D-volym 10,6000 m³); A13 graf exakt (2,2563 m³ i långsidornas tråg, 0,2375 m³ i gavlarnas = bara eget regn),
2D 0,037 m³ (1,6 %) mindre i långsidornas och 0,023 m³ (9,9 %) mindre i gavlarnas tråg (2D:s film på sluttningarna
och vatten som rinner ut över rutkanten innan det når tråget). Fall utan byggnader (A1–A7, A9, EA1, EA2) är
byte-identiska med takvatten på. A8 med takvatten: samma djup (0), `in` 6,325 → 7,500 m³ (hela rutans regn).
EA8A med takvatten (EA:s Test 8A lägger regnet på hela området): maxdjup 0,420 → 0,558 m, MAE hybrid mot 2D
0,0238 → 0,0185 m, IoU 0,924 → 0,924, v_max 2,60 → 4,23 m/s (uppmätt 2026-11-22, före vattenkärnans numeriska rättelser).

**Uppdaterat 2026-11-23** efter rättelserna i `docs/BESLUT.md` (hastighet, friktion, subgrid; uppmätt med
`floden testsvit`): EA8A maxdjup 0,557 m, MAE hybrid+subgrid mot 2D **0,0200 m**, IoU **0,930**, v_max **2,26 m/s**,
fara_max 0,191 m²/s. A13: 2D −0,0365 m³ (−1,6 %) i långsidornas tråg och −0,0233 m³ (−9,8 %) i gavlarnas; A12: 2D 1,2e-6 m
från 106 mm. A0–A11 oförändrade.

### B. Jämförelse med andra verktyg (T09b / Etapp 4 `A1` & `A5`)

Provområden i Göteborg (Haga, Lindholmen, Guldheden) körs lika-mot-lika med `tools/jamfor_smhi_skyfall.py`
(`--profil konservativ|smhi_lik|mike21_matchad`) och utvärderas separat mot:

1. **Kretslopp & vatten MIKE 21-utredningar** (`data/referens/goteborg_checkpoints.json`, matchat regn, klimatfaktor
   och avtappning),
2. **SMHI 2026 10 m LISFLOOD-FP** (matchad `smhi_lik`-profil med `18 mm` schablonavdrag på hårdgjord yta +
   Green–Ampt-infiltration på genomsläpplig mark, när lokalt SMHI-referensraster finns tillgängligt), samt
3. **Äldre LstO-lågpunktskartering** (statisk 2 m NNH-lågpunktsanalys utan 3D-byggnader eller hydrodynamik —
   redovisas enbart som kompletterande upplysning och **inte** som fullvärdigt hydrodynamiskt facit).

Dagsljus (`dagsljus.vsc_fasad` och `dagsljus.soltimmar_mark`) jämförs mot öppen Radiance (`oconv`/`rtrace`) via
`tools/validera_radiance.py`. Skillnader förklaras en och en: höjdmodellens årgång och upplösning, markslagsklassning,
förluster eller dynamik. Samlat underlag för extern fackgranskning ("person X") ligger i
`docs/validering/granskningspaket-skyfall-dagsljus/README.md`.

### C. Standardiserade testfall (T09c)

Environment Agencys testfall för 2D-modeller, bland annat fyllning av sänkor och ett urbant fall med regn och
överbelastade ledningar. Etablerade program har redovisat sina resultat.

Uppmätt 2026-11-23 (`floden testsvit`, 3/3 godkända):

| Fall | Maxdjup | MAE | IoU | Övrigt |
| --- | ---: | ---: | ---: | --- |
| EA1 Sänka över tröskel | 0,405 m | 0,0053 m | 0,980 | sänknivå 10,0447 m mot facit 10,0500 m (MAE 0,53 cm, std 0,032 cm) |
| EA2 Sänknät 4×4, hybrid mot full 2D | 0,577 m | 0,0239 m | 0,850 | största skillnad 0,1173 m; 16 av 16 lövsänkor; kaskaden NV 0,58 → 0,50 → SO 0,28 m |
| EA8A Urbant regn, hybrid+subgrid(f=2) mot full 2D | 0,557 m | 0,0200 m | 0,930 | v_max 2,26 m/s, fara_max 0,191 m²/s |

Före vattenkärnans rättelser 2026-11-23 var EA1 std 0,036 cm, EA2 MAE 0,0217 m, IoU 0,864 och största skillnad
0,0986 m, och EA8A MAE 0,0185 m, IoU 0,924 och v_max 4,23 m/s (tabell i `docs/BESLUT.md`).

### E. Dagsljus (`floden testsvit --grupp E`)

Fri plan (VSC 39,6 %, SVF 1), oändlig vägg, gaturum (SVF mot Oke, VSC mot kvadratur) och skuggstudie mot
oberoende strålgång. Facit, härledningar och uppmätta avvikelser står i `docs/DAGSLJUS.md`.

### D. Analytiska 2D-facit, Hunter (`floden testsvit --grupp D`)

Våg över horisontellt plan med Manning-friktion; analytisk lösning av Hunter m.fl. (2005), som Bates m.fl. (2010) använde
för att validera lokal tröghet (härledning i `src/testsvit/hunter.py`). D1 är friktionsdominerat (Fr ≈ 0,1, n = 0,05,
u = 0,2 m/s) och har krav: RMSE < 0,01 m vid finaste rutnätet (dx 5 m) och fallande RMSE för varje förfining. D2 har
Bates-parametrar (Fr ≈ 0,4, n = 0,01, u = 1 m/s), ligger utanför lösningens antaganden (tröghet försummad) och redovisas
bara som upplysning. Uppmätt 2026-11-23, GODKÄND (före = `6ef22ae`, efter = `5b84a43`):

| Fall | dx (m) | t (s) | RMSE före (m) | RMSE efter (m) | Största fel efter (m) | Frontfel (m) | Volymfel efter |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| D1 | 20 | 1 800 | 0,0205 | 0,0199 | 0,0754 | +40 | 5,0e-16 |
| D1 | 10 | 1 800 | 0,0130 | 0,0125 | 0,0621 | +20 | 5,1e-16 |
| D1 | 5 | 1 800 | 0,0074 | 0,0071 | 0,0476 | +10 | 8,6e-16 |
| D1 | 20 | 3 600 | 0,0182 | 0,0177 | 0,0865 | +60 | 5,1e-16 |
| D1 | 10 | 3 600 | 0,0109 | 0,0105 | 0,0684 | +30 | 1,3e-16 |
| D1 | 5 | 3 600 | 0,0056 | 0,0053 | 0,0493 | +10 | 1,3e-15 |
| D2 | 25 | 1 200 | 0,0569 | 0,0593 | 0,1883 | −100 | 8,7e-16 |

D1 blev 2,7 % till 5,4 % bättre i RMSE, D2 blev 4,2 % sämre (upplysningsfall utan krav). Se `docs/BESLUT.md` 2026-11-23.

### F. Hastighet och CFL i 2D-lösaren (`pytest tests/tvad/test_hastighet_facit.py`)

Handräknat facit för hastigheten (v = |q| / max(h_före, h_efter), `docs/BESLUT.md` 2026-11-23), tillagt eftersom
ändringen saknade facittest. **Jämn lutande ränna med konstant regn**: q(x) = i·x och Manning q = h^(5/3)·S^(1/2)/n ger
h(x) = (i·x·n/S^(1/2))^(3/5) och v(x) = h^(2/3)·S^(1/2)/n. Rännan är 200 m × 5 celler, dx 1 m, regn 3 000 s, öppen
nedre kant, tre kombinationer (S, n, regn): (0,01; 0,03; 100 mm/h), (0,02; 0,05; 60), (0,005; 0,02; 150). Toleranser:
3 % relativt för x = 25–150 m, 6 % för x = 10 m, där djupet bara är några millimeter. Uppmätt avvikelse
(modell − facit)/facit, `max_hastighet_m_s` i rännans mittrad:

| Läge x | Efter (`5b84a43`), alla tre fall | Före (`6ef22ae`), de tre fallen |
| --- | --- | --- |
| 10 m | −2,9 % till −4,0 % | +167 %, +2 407 %, −3,1 % |
| 25 m | −1,3 % till −2,1 % | +20 %, +490 %, −1,7 % |
| 50 m | −0,7 % till −1,3 % | −0,6 %, +235 %, −1,1 % |
| 100 m | −0,4 % till −0,9 % | −0,3 %, +55 %, −0,7 % |
| 150 m | −0,3 % till −0,7 % | −0,3 %, +1,0 %, −0,6 % |

Utfall: alla 8 tester godkända på `5b84a43`+tillägget; de två Manning-fallen med S = 0,01 och 0,02 underkänns på
`6ef22ae` (den gamla beräkningen gav hastighetsspikar där vattnet är tunt). Maxdjupet i samma celler ligger inom
samma toleranser (testas). Rust-kärnan ger bitidentiskt samma hastighet och djup som Python i fallet (0 m/s skillnad,
3 954 tidssteg i båda).

**CFL**: Python-lösaren loggar `courant_hast_max` = största u_max · dt / dx över alla tidssteg, med den u_max som
steget valdes med (diagnostik, ändrar ingen beräkning; Rust och SFINCS-import ger 0 = inte mätt). Krav: ≤ Courant-talet
`cfl`. Uppmätt i en ränna med S = 0,05 (v_max 0,42 m/s), n = 0,03, 100 mm/h, dt_max_s 50 s: cfl 0,5 → 0,263 (4 447
steg), cfl 0,3 → 0,158 (7 416 steg), cfl 0,5 med dx 0,5 m → 0,264 (8 902 steg). Kravet gäller alltså med marginal,
och CFL-steget (inte `dt_max_s`) styr tidssteget. Observera att talet använder u_max från föregående steg: det
mäter att tidssteget följer regeln, inte att den nya hastigheten efter steget aldrig överstiger den.

**Uppdaterat 2026-11-29 (PR `#213`, Etapp 1A):** Cellcentrumhastigheten beräknas numera kantkonsistent
($u_x = q_x / h_{\text{flow},x}$, $u_y = q_y / h_{\text{flow},y}$, tröskel `H_VEL_MIN_M = 2 mm`) i både Python och Rust
(bitidentiskt) samt skyddas av deterministisk rimlighetskontroll (`src/vatten/rimlighet.py`, tak `15,0 m/s`). På en brant
2 m schaktkant med kort brytpunktsgap (`dt_gap = 0,0006–0,002 s`) sjönk högsta cellhastighet från `125,00–416,67 m/s` till
**`5,04 m/s`**. `floden testsvit` passerar `18/18` (`EA8A` `v_max` `2,26 → 1,96 m/s`, `MAE` `0,0200 → 0,0199 m`, `IoU 0,930`,
`fara_max 0,191 m²/s`).

### G. Ekologisk konnektivitet (`pytest tests/ekologi`)

Analytiska facit för kretsteorikärnan i `src/ekologi/` (G1 homogen korridor, G2 parallella korridorer, G3 port, G4 PC/ECA/dPC
på tre fläckar, G5 derivatan dR/dG mot differenskvot, G6 inneslutna slumpscenarier) och G7 genom hela kedjan (`tests/ekologi/
test_losare_k21.py`): ett nytt hus ritat som K9 ger ΔECA ≤ 0 i demokvarteret, intervallen innesluter nominellt värde och
`ekologi.json` följer K45. Gruppen körs med pytest och inte med `floden testsvit --grupp G`: facitfallen är kod, inte
indatamappar, och bokstaven används av dessa tester. Allt är skiss (`docs/EKOLOGI.md`).

### H. Verkliga händelser (senare)

Dokumenterade skyfall med felanmälningar, räddningstjänstens insatser och försäkringsskador.

## Mått

| Mått | Beskrivning | Gräns (startvärde, justeras) |
| --- | --- | --- |
| Volymfel | (in − ut − lagrat) / in | < 0,1 % |
| Maxdjupsfel | Medelabsolutfel mot referens i våta celler | A-fall: < 1 cm; mot full 2D: rapporteras |
| Träffad yta | Andel celler där båda säger våt (> 0,1 m) av alla som någon säger våt | Rapporteras |
| Ankomsttid | Fel i tid till 0,1 m vid utvalda punkter | Rapporteras |
| Körtid | Väggklocka per nivå och område | Rapporteras |
| Reproducerbarhet | Samma manifest ger samma sha256 för utdata | Krav |

Gränserna sätts av en människa när den första omgången resultat finns. Agenter får inte ändra gränserna för att
få ett test att gå igenom.

## Gällande godkännandegränser för Etapp 4 (2026-12-04, ersätter `A13` från 2026-11-29)

Dessa godkännandegränser fastställdes av Joel 2026-12-04 (`docs/BESLUT.md`, *"Mål och gränser: förfina, inte bredda"*) och ersätter de tidigare förhandsbestämda `A13`-gränserna från 2026-11-29 i verktyg (`tools/jamfor_smhi_skyfall.py`, `tools/validera_radiance.py`) och tester (`tests/validering/`). Frysta historiska K37-underlag från 2026-11-29 / 2026-12-03 i `docs/validering/granskningspaket-skyfall-dagsljus/` ligger kvar oförändrade som tidsstämplad ögonblicksbild tills nya körningar tas fram. Agenter får inte mjuka upp, flytta eller omtolka gränserna i efterhand. Ingen metod i `data/mcp/metodstatus.toml` flyttas från `skiss` till `rapport` av en agent — det kräver extern fackgranskning ("person X") och Joels uttryckliga beslut.

### Skyfall lika-mot-lika (`vatten.2d` & `vatten.statisk_fyllning`, Göteborg, `A1` / Spår P)

| Delkrav | Referenskälla / villkor | Gällande gräns (`2026-12-04`, ersätter `A13`) |
| --- | --- | --- |
| Massbalans | Alla 2D-körningar (`volymbalans`) | `volymfel_rel < 0,1 %` (`< 0,001`) |
| Fysikalisk hastighet & rimlighet | `vatten.rimlighet.kontrollera_skyfall_rimlighet` | `0` hastighetsspikar (`max_hastighet_m_s ≤ 15,0 m/s`), `0` `NaN`/`Inf`/negativa djup |
| Kontrollpunkter – träffandel | Kommunala kontrollpunkter / 2D-facit | `≥ 80 %` av punkterna inom `± 0,10 m` mot facit |
| Djupklasser | Klasser: `< 0,1 m`; `0,1–0,3 m`; `0,3–0,5 m`; `> 0,5 m` | `≥ 80 %` i samma djupklass som facit och `0` punkter mer än en klass för låg |
| Riktning före/efter förslag | Alla mottagare där facit ändras `> 0,05 m` | Rätt tecken på ändringen före/efter förslag |
| Slagsida (medianfel) | Signerat fel (`floden − facit`) över kontrollpunkter | Medianfelet `≥ 0,0` (inte negativt; hellre för mycket vatten än för lite) |
| Rasteröverlapp (IoU, informativt) | SMHI 2026 10 m LISFLOOD-FP (`smhi_lik`) | `IoU ≥ 0,55` vid `≥ 0,20 m` (med särredovisad upplösnings-/årgångsanalys) |
| Rastertäckning (recall, informativt) | Samma SMHI 2026 10 m LISFLOOD-FP | `recall ≥ 0,80` vid `≥ 0,20 m` |

- **Tredelad särredovisning (obligatorisk):** Resultat mot (a) Kretslopp & vattens MIKE 21-utredningar, (b) SMHI 2026 10 m
  LISFLOOD-FP och (c) äldre LstO-lågpunktskartering ska alltid hållas isär. Äldre LstO-lågpunkter (2 m NNH utan
  3D-byggnader eller hydrodynamik) ska märkas uttryckligen som **ej fullvärdigt hydrodynamiskt facit**.
- Om ett externt referensraster (t.ex. SMHI 2026 10 m GeoTIFF) saknas lokalt markeras den delen öppet som ej prövad
  (`null` / `tillganglig = false`) — aldrig som uppfylld eller ersatt med gissade tal.

### Dagsljus mot öppen Radiance (`rtrace`, `A5`)

| Delkrav | Referenskälla / omfattning | Gällande gräns (`2026-12-04`, ersätter `A13`) |
| --- | --- | --- |
| VSC – omfattning | K11-fasadpunkter på verkligt kvarter | `≥ 200` fasadpunkter |
| VSC – medelabsolutfel | CIE mulen himmel (`gensky -c` / `skyfunc`), samma fasadpunkter | `MAE ≤ 1,0 procentenheter` |
| VSC – största fel | Samma fasadpunkter | `största fel ≤ 3,0 procentenheter` |
| Direktsol – medelabsolutfel | `soltimmar` på mark, 20 mars & 21 juni (samma solpositioner och tidssteg) | `MAE ≤ 0,25 h` |

- Om `oconv`/`rtrace` inte finns lokalt (varken i `PATH` eller via körbar Docker-image) ska körningen ändå verifiera
  `.rad`-export, sensorgenerering och K37-utvärderingskedja deterministiskt, men märkas öppet med
  `"jamford_mot_radiance": false` tills skarp `rtrace`-körning genomförts.

## Tvåhandsprincip för teknisk granskning (`A12`)

För att undvika cirkelbevis där kod, tester och granskningsrapport produceras av samma agent i samma arbetsmapp gäller
följande obligatoriska tvåhandsprincip för all teknisk granskning av kod, valideringspaket och rapporter:

1. **Oberoende granskarmodell utan arbetslogg:** Teknisk granskning ska utföras av en granskare från en **annan
   modellfamilj/leverantör** än författaren, **utan tillgång till författarens körlogg eller arbetsmapp** (granskaren får
   enbart de versionerade artefakterna: kod/diff, K37-JSON, mätdata och text).
2. **Mänskliga stickprov av Joel:** Maskingranskningen ska alltid kompletteras med mänskliga stickprov av Joel (kartor,
   nyckeltal, gränsfall och fackmässig rimlighet).
3. **Obligatoriskt granskningshuvud:** Varje granskningsrapport och valideringsunderlag ska innehålla dessa tre fält i
   inledningen:
   ```markdown
   - **Författare:** <modell/person, kodversion/commit>
   - **Granskare:** <annan modellfamilj eller extern fackgranskare, utan tillgång till författarens logg/arbetsmapp>
   - **Stickprov (människa):** <Joel – kontrollerade punkter och datum, eller "Ej utfört ännu">
   ```
4. **Förbud mot procentbetyg:** Sammanfattande procentbetyg som *"GODKÄND (100 %)"*, *"98 % korrekt"* eller liknande är
   **förbjudna**. Redovisa i stället varje enskilt krav med uppmätt värde mot förhandsbestämd gräns samt uttrycklig lista
   över avvikelser, saknade referensdata och kända begränsningar.

## Grupp L – Luft

Testfall L1–L8 och gränser finns i `docs/LUFT.md` avsnitt 6. De körs som enhetstester i `tests/luft/`
(`pytest tests/luft`). Kända modellbegränsningar och verifieringsstatus för både `buller` och `luft`
dokumenteras samlat i `docs/buller-och-luft-brister.md`.

## Prestanda- och resursbudget för CX23 (R1)

Driftmiljön på `https://floden.berring.se` är Hetzner CX23 (`2 vCPU`, `4 GB RAM`, `35,97 GB` ledig disk,
`FLODEN_MEM_LIMIT=3g`, `FLODEN_JOBB_MAX_RAM_MB=2200`, `FLODEN_MAX_SAMTIDIGA_BERAKNINGAR=2`).
Alla nya funktioner och lösare (Spår 1–6) ska rymmas inom följande uppmätta baslinje och operativa budgettak:

### Uppmätt baslinje (`main` @ `ba17076`)

| Arbetslast / artefakt | Körtid (wall) | Topp-RAM (RSS) / storlek | Anmärkning |
| --- | --- | --- | --- |
| `.venv/bin/floden testsvit` | `37,22 s` | `218,7 MiB` RSS | `18/18` GODKÄND, `0,0000 %` volymfel (macOS `/usr/bin/time -l`) |
| `.venv/bin/floden testsvit --grupp D` | `2,19 s` | `186,0 MiB` RSS | `D1 + D2` GODKÄND (`max volymfel 1,2e-15`) |
| `goteborg-test` 1 ruta (`500×500`, `dx=1,0 m`) | `3,45 s` | `246,8 MiB` RSS | Rust `sankgraf_karna` `0,489 s` (`7 022` noder) + Python `tvad(subgrid=4, 600 s)` `2,070 s` |
| `helkedja-300m` Python-buller (`docs/benchmark/2026-11-23-container.json`) | `7,39 s` | `1 174,0 MB` RSS | `2 vCPU` Xeon-container, enbart `20` mottagare i Python (motiverar `rust/buller_karna`) |
| `webb/dist` totalt (`npm --prefix webb run build`) | — | `2,9 MB` | `assets/` `2,5 MB`, `bild/` `412 KB`, `index.html` `20 KB` |
| `webb/dist/assets/index-*.js` | — | `1,56 MB` rå (`449 KB` gzip) | Inkl. `maplibre-gl` och analyspaneler |
| `webb/dist/assets/vy3d-*.js` (lazy-load) | — | `538 KB` rå (`140 KB` gzip) | Laddas först vid 3D-vy (`kartsida3d.ts`) |
| `webb/dist/assets/index-*.css` | — | `193 KB` rå (`31 KB` gzip) | Stilar inkl. självhostade `@fontsource`-typsnitt |

### Operativa resursgränser för CX23

| Mått | Hårt driftstak (`docker-compose.prod.yml`) | R1 Operativt mål (normalt kvarter `≤ 500×500 m` / `≤ 2×2` rutor) | Verifiering |
| --- | --- | --- | --- |
| Container-RAM (`floden`) | `FLODEN_MEM_LIMIT=3g` (`2g` med `floden-arbetare`) | Vila `< 400 MiB`; topp under last `< 2 560 MiB` (`< 85 %`) | `/api/halsa` (`minne_rss_mb`) |
| Topp-RAM per barnjobb | `FLODEN_JOBB_MAX_RAM_MB=2200` | Skyfall (`≤ 4,5M` celler) `< 1 200 MiB`; Dagsljus (`K=180`) `< 900 MiB`; Buller (`rust/buller_karna`, `≥ 2 000` pkt) `< 800 MiB` | `floden benchmark`, `/usr/bin/time -l` |
| Körtid per jobb | `FLODEN_JOBB_MAX_TID_S=300` | `statisk_fyllning` (1 ruta) `< 2 s`; `tvad` (`subgrid≥2`, Rust) `< 20 s`; UTCI (`K=180`) `< 5 s`; Buller (`≥ 2 000` fasadpkt, `reflex=1`) `< 10 s` | `floden benchmark`, `testsvit` |
| Samtidighet & API-latens | `FLODEN_MAX_SAMTIDIGA_BERAKNINGAR=2`, `MAX_KO=16` | Icke-blockerande `/api/halsa` & UI `GET` (`p95 < 100 ms`), `POST /api/analys/gyf < 1 s` | `asgi.py`, live-anrop |
| Webbklient (`webb/dist`) | — | Totalt `≤ 3,5 MB`; initial `index*.js ≤ 1,7 MB` rå / `≤ 500 KB` gzip; lazy `vy3d*.js ≤ 650 KB` rå / `≤ 180 KB` gzip; CSS `≤ 220 KB` rå | `npm --prefix webb run build` |
| Ledig disk | `FLODEN_MIN_LEDIG_DISK_MB=500`, `DISK_VARNING_GB=8.0` | `≥ 15 GB` ledig disk efter `@v6`-bygge och `docker image prune`; `FLODEN_LOKAL_DISK_MAX_GB ≤ 12` | `utv_drift_halsa` |
