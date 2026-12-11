# Snabbskiss i webbläsaren: sol och dagsljus på användarens grafikkort

Plan, 2026-12-04. Bygger på Joels beslut samma dag (`docs/BESLUT.md`): tal som räknas i webbläsaren (WebGPU, f32)
får visas som skiss, tydligt märkta; skillnader mellan datorer godtas för skiss; serverns f64-beräkning gäller i
rapporter. Höjddata från icke-öppna underlag lämnas inte ut till webbläsaren utan särskilt beslut.

Läget i dag: `WebGpuDagsljusMotor` (`webb/src/gpu/webgpuMotor.ts`, skuggaren `dagsljus_horisont.wgsl`) används bara
på den dolda provsidan `#/prov/webgpu`. Där räknade den det syntetiska kvarteret 300 × 300 m på 54 ms mot serverns
4 243 ms (Joels Mac, `docs/benchmark/2026-11-23-mac-webgpu.json`).

Obs om steg: sol- och dagsljuslagren visas i steg 2 (*Karta & analys*). Steg 3 är *Rapport*; där ska snabbskissen
aldrig synas (punkt 5).

## 1. Vad motorn behöver för ett riktigt projekt

| Indata | Vad | Var det finns i dag |
| --- | --- | --- |
| `z_m` (f32, rad 0 = norr) | Ytmodellen (mark + tak) för scenariot, före och efter | Byggs av dagsljuslösaren: `dagsljus.floden_losare._mosaik` → `dagsljus.ruta.bygg_mosaik` (egen ruta + grannar, `omsampling`, vegetation, påverkansradie). Lämnas inte ut av något API |
| `cell_m`, `nx`, `ny`, väst/nord-hörn | Rutnätet | Frågans `cellstorlek_m` (förval 1 m) och mosaiken |
| `rmax_celler` | Påverkansradien `hojd_max_m / tan(h_min_grader)` i celler | `dagsljus.floden_losare._radie_m`. Demon: 30 m / tan 10° ≈ 170 m. Stockholmsförval: 60 m / tan 5° ≈ 686 m |
| `n_riktningar` | Riktningar för SVF | Förval 64 (`STANDARD_K`) |
| solbana (`hojd_rad`, `azimut_rad`, `steg_h`) | Solpositioner för valda datum och tidssteg | `dagsljus.solposition` på servern (`_solpositioner_per_datum`); ska inte portas till TypeScript |
| horisont | Behövs inte: skuggaren räknar horisonten själv | Serverns förberäknade horisont (`horisont.npz`, 180 riktningar × celler × 2 byte) är för stor att skicka |

**API.** Inget befintligt API lämnar ut lösarens ytmodell. `/api/prov/webgpu/fall/<id>` ger bara de fasta
provfallen (superadmin). `/api/3d/<projekt>/terrang/...` och `.../byggnader` ger terräng (uint16) och byggnader med
takhöjd per scenario; ytmodellen skulle kunna rastreras om i klienten ur dem, men det blir en andra tolkning av
geometrin (omsampling vid fasader, K9-ändringar, vatten- och NaN-mask) som skiljer från lösarens. Förslag: ett nytt,
smalt API som returnerar exakt det lösaren räknar på (punkt 6, kräver kontrakt K51).

**Storlek.** 1 874 × 1 874 celler (`bench/verklig_storlek`) = 3 511 876 celler. Motorn skapar sju buffertar: höjd,
två utdata och två läsbuffertar à 14,0 MB, plus solbana och parametrar; totalt ca 70 MB. Varje bindning är 14,0 MB.
`requestDevice()` utan `requiredLimits` ger WebGPU:s förvalda gränser, 128 MiB per lagringsbindning och 256 MiB per
buffert, oavsett vad adaptern klarar (Joels Mac rapporterar 4 GB). Det ryms: gränsen nås först vid ca 33 miljoner
celler. Arbetsgrupperna blir 235 × 235 (gräns 65 535). Två saker i dag: `ryms()` i `prov/webgpuStatus.ts` jämför mot
adapterns gränser, inte enhetens, och motorn kör hela fältet i en enda dispatch (se tiden i punkt 7).
Överföring: 14 MB per scenario som f32 (19 MB i base64); demon (700 × 700 m, 1 m) 2,0 MB.

**Visning som kartlager.** Kartmotorn tar redan en bild med fyra hörn (`RasterKalla` `slag: "bild"`, `url`,
`utbredning` i SWEREF 99 18 00). Resultatfältet färgas i klienten med samma palett som serverns sollager och läggs som
`data:`/`blob:`-URL. Inget nytt i kartmotorn.

**Vad motorn inte gör som servern gör** (skillnader att märka, inte fel att rätta i skissen): servern
interpolerar horisonten mellan 180 riktningar till solens azimut, skuggaren går en stråle i solens exakta azimut;
servern behandlar terrängen bilinjärt de första 24 cellerna (`TERRANG_BILIN_RADIE_CELLER`), skuggaren tar cellvärdet;
servern maskar vatten och saknade celler och flaggar byggnader med gissad höjd (`standardhojd`) och trunkerade
strålar; skuggaren gör inget av det. VSC på fasader finns inte i skuggaren och stannar på servern. Skugga vid ett
klockslag fås med en enda solposition.

## 2. SVF-avvikelsen 0,0126 i provet 2026-11-23

**Orsak (utredd på CPU, inte på grafikkort):** riktningsvektorn räknas med `sin`/`cos` på grafikkortet. I de
diagonala riktningarna (45°, 135°, 225°, 315°; k = 8, 24, 40, 56 av 64) går strålen exakt genom cellhörn. Servern
behandlar det som ett diagonalsteg (`TIE_TOL`). Skiljer `|ex|` och `|ey|` mer än skuggarens relativa tolerans 1e-5,
tar skuggaren i stället ett x-steg och ett y-steg och träffar hörncellen bredvid. Ligger den i en fasad nära cellen
blir horisonten i den riktningen nära 90° i stället för nära 0°, och SVF ändras med upp till 1/64 = 0,0156. Det
stämmer med mönstret: få celler, alla nära fasader, största fel 0,0126.

Mätt med `bench/webgpu_svf/kanslighet.py` (skuggarens stegning i f32 på CPU mot serverns f64-facit, samma provfall,
K = 64), med brus på riktningsvektorn som ett mindre exakt `sin`/`cos`:

| Brus på (ex, ey) | Största fel, utan åtgärd | Celler > 0,01 | Största fel, med diagonalsnäpp | Celler > 0,01 |
| --- | --- | --- | --- | --- |
| 0 (exakt f32) | 3,6e-7 | 0 | 3,6e-7 | 0 |
| 1e-6 | 4,5e-7 | 0 | 4,5e-7 | 0 |
| 1e-5 | 0,016 | 162 | 1,8e-6 | 0 |
| 1e-4 | 0,016 | 218 | 0,007 | 0 |
| 4,9e-4 (WGSL:s gräns 2^-11) | 0,016 | 220 | 0,012 | 2 |

Alltså: f32-avrundningen i sig ger 3,6e-7, inte 0,0126. Antalet riktningar är detsamma (64) på båda sidor, och
kanterna behandlas lika (strålen slutar vid fältets kant). WGSL lovar bara absolut fel 2^-11 för `sin`/`cos` i
[−π, π], och skuggaren anropar dem med vinklar upp till 2π. Att just Macens fel ligger mellan 1e-6 och 1e-5 är en
slutsats ur mönstret, inte mätt på grafikkortet.

**Åtgärd (förslag, etapp 1):** räkna riktningsvektorerna i f64 i klienten och skicka dem som en buffert (som
solbanan), med samma nollning som servern (`_AXEL_NOLL`) och `|ex| = |ey|` exakt i diagonalerna. Då beror SVF inte
längre på grafikkortets `sin`/`cos`, och felet bör bli f32-nivå (ca 1e-6). Billigare alternativ: diagonalsnäpp i
skuggaren (sätt `|ex| = |ey|` när de skiljer < 1e-3), se tabellen. Solens azimuter har inga exakta hörnträffar; där
mättes största fel 9,5e-7 h.

**Skisstolerans om åtgärden dröjer:** behåll 0,01 och regeln i `jamfor.ts` (högst 0,1 % av cellerna över, ingen cell
över 2 × toleransen). Den godkänner redan provet (13 av 90 000 celler, största 0,0126 < 0,02). Höj inte toleransen:
felet är en riktning av 64, inte brus, och syns som enstaka celler vid fasader.

## 3. Behörighet för webbläsaren (beslut 2026-12-11)

Hur dataklassen avgörs i dag:

- **Projekt i kartverktyget** (`webb.projektkalla`): demokvarteret är `paahittat = True, oppen = True`
  (`kartverktyg.py`). Projekt i en geografi läser `oppenhet.toml` i projektmappen (`projekt_oppenhet`): öppet bara med
  `oppen = true` och en känd öppen licens (K38). Stockholms baskarta skrivs som `oppen = false`. Projektinfo till
  klienten bär redan `paahittat`, `oppen` och `licens`.
- **MCP** (`floden_mcp.oppenhet.Oppenhet.bedom`): samma K38-regel per sökväg och per körning (alla indatafiler i
  `run.json`), med `data/demo`, `exempel`, `testsvit` m.fl. öppna utan metadata och allt annat stängt.
- **Dataklass på MCP-svar** (`floden_mcp.dataklass`): `oppet`, `internt`, `skyddat`, `personuppgifter`;
  okända projekt räknas som `internt`.

**Beslut 2026-12-11 (Joel):** Förbudet från 2026-12-04 mot att skicka höjddata till webbläsaren är hävt för inloggade
användare med projektroll (`kraver_projektbehorighet(..., minst="lasare")`), för både öppna och slutna/interna projekt.
Användaren arbetar redan med samma projekts karta i webbläsaren. K38-spärren för MCP och externa AI-tjänster gäller
oförändrat (icke-öppna projekt lämnas aldrig ut via MCP eller till extern AI).

Behörighet för `GET /api/kartverktyg/<projekt>/snabbskiss/dagsljus`:
- Oinloggad användare → `401`.
- Okänt projekt → `404`.
- Inloggad utan roll i projektet → `403`.
- Inloggad med minst roll `"lasare"` → `200` för både öppna (`oppen = true`) och slutna projekt (`dataklass`:
  `"oppet"`, `"internt"` eller `"skyddat"`), med `FLODEN_MAX_DAGSLJUS_CELLER` som storleksspärr (CX23 → HTTP `422`).

## 4. Reservväg

Snabbskissen är ett tillägg; serverns körning är alltid kvar och är förvalet. Snabbskiss körs inte, och användaren
ser en grå rad *"Snabbskiss går inte i den här webbläsaren: <skäl>. Resultatet räknas på servern som vanligt."* när:

- `navigator.gpu` saknas eller `requestAdapter()` ger `null` (`upptackaWebGpu`, texterna finns redan);
- fältet inte ryms i **enhetens** gränser (`device.limits.maxStorageBufferBindingSize` och `maxBufferSize`, inte
  adapterns);
- skuggaren ger valideringsfel eller slut på minne (`medFelkontroll`, med felomfånget `out-of-memory` tillagt);
- enheten förloras (`device.lost`) eller körningen tar längre än en gräns (förslag 20 s);
- servern svarar 403 (stängt underlag) eller 404 (inget underlag för scenariot).

Felet byter aldrig tyst till ett annat tal: serverlagret visas som i dag, och snabbskisslagret tas bort.

## 5. Märkning och spärr mot rapporter

- Lagret får id-prefixet `snabbskiss-`, `berakningsplats: "klient_webgpu_f32"` och `verifierad_f64: false` i sin
  metadata, och teckenförklaringen visar *"Snabbskiss, räknad i din webbläsare. Rapporter använder serverns
  beräkning."* fast, utan att gå att stänga. Lagret ritas med egen ram eller etikett "Snabbskiss", och avläsning av
  ett värde slutar med "(snabbskiss)".
- Snabbskissen sparas aldrig på servern: ingen körning, inget `run.json`, inget i scenariot. Rapporter (R1, R2, Word,
  PDF) och MCP byggs på servern ur körningar och kan därför inte få med den. I klienten läser rapportsteget (steg 3)
  och *Skapa rapport* aldrig snabbskisstillståndet; ett test kontrollerar att `flode/rapport*.ts` inte importerar
  modulen och att inga lager med prefixet går med i något anrop till servern.
- Vill man senare spara eller dela en snabbskiss krävs fälten i K0 (punkt 6); det ingår inte här.

## 6. Ändringar på serversidan och kontrakt

Byggs i etapp 2 utan att röra kärnberäkningar (`src/webb/fragor.py`, `kartverktyg.py`, `subproc_kor.py` eller `asgi.py`):

- Ny modul `src/webb/snabbskiss.py`: bygger lösarens mosaik för ett scenario med lösarens egen kod
  (`bygg_mosaik` + samma rutplanering för flerrutsprojekt, samma parametrar som projektets dagsljusfråga) och solbanan
  med `dagsljus.floden_losare._solpositioner_per_datum`. Skyddas av modulglobal `Semaphore(1)` (en byggning åt gången),
  begränsad LRU-cache (1–2 senaste svaren) och förhandskontroll mot `FLODEN_MAX_DAGSLJUS_CELLER` (HTTP `422`, CX23).
  Inkluderar valfri `terrang_m` beskuren till `fonster` när terränghöjder finns, så att klienten kan hantera rivna eller
  sänkta byggnader direkt i webbläsaren.
- Ny modul `src/webb/api_snabbskiss.py` + väg i `src/webb/api_projekt.py` / `api_http.py`:
  `GET /api/kartverktyg/<projekt>/snabbskiss/dagsljus?scenario=<id>&analys=<id>` med standardauth
  (`401` oinloggad → `404` okänt projekt → `403` utan projektroll → `200` för minst `lasare` i både öppna och slutna
  projekt).
- Tester (`tests/webb/test_snabbskiss_api.py`): bit-identiska `<f4`-matriser mot `dagsljus.floden_losare`,
  `terrang_m`, auth-matrisen, `422` vid cellgräns och K38-invariant för MCP.

**Kontrakt (beslutat 2026-12-11):**

1. **Nytt K51 `floden-snabbskiss-dagsljus/v1`** (se `docs/DATAKONTRAKT.md`): `format`, `projekt`, `scenario`, `analys`,
   `markning`, `berakningsplats` (`"klient_webgpu_f32"`), `verifierad_f64` (`false`), `dataklass`
   (`"oppet" | "internt" | "skyddat"`), `kodversion`, `cell_m`, `nx`, `ny`, `vast_m`, `nord_m` (EPSG:3011),
   `fonster` (`[rad_start, rad_slut, kol_start, kol_slut]`), `rmax_celler`, `n_riktningar`, `steg_h`, `datum`, samt
   matriserna `z_m` (f32), valfri `terrang_m` (f32 över `fonster`), `sol_hojd_rad` och `sol_azimut_rad` i K37-kodning
   (`{dtyp, form, base64}`, little endian, rad 0 = norr). Tillägg: inget befintligt kontrakt ändras.
2. **K0 oförändrat** så länge snabbskissen inte sparas. `berakningsplats` och `verifierad_f64` står i
   `docs/WEBGPU-ARKITEKTUR.md` och i K51.
3. **K37 och K38 oförändrade.**

## 7. Etapper, mått och osäkerhet

| Etapp | Innehåll | Mäts efter |
| --- | --- | --- |
| 0 (klar) | Plan, beslutsrad, orsaken till SVF-avvikelsen | `bench/webgpu_svf/kanslighet.py` (tabellen i punkt 2) |
| 1 (klar) | `webb/src/gpu` och provsidan: riktningar som buffert, tidig avbrytning, rad-block med förskjutning, enhetsgränser | SVF maxfel `< 1e-5` (uppmätt `1.1e-6`), CPU-emulering i CI |
| 2 (pågår) | Servern: `K51` (`src/webb/snabbskiss.py`, `src/webb/api_snabbskiss.py`), auth-matris för både öppna och slutna projekt, CX23-skydd (`422`), `terrang_m` | `tests/webb/test_snabbskiss_api.py` (bit-identisk `<f4`, auth, `422`, K38) |
| 3 (pågår) | Klienten, steg 2 → Sol: automatisk snabbskiss-pipeline, `Snabbskiss`-lager, tydlig märkning + teckenförklaring, reservväg + rapportspärr | Klientens WebGPU-testsvit och visuell körning i steg 2; rapportspärr |
| 4 (pågår) | Ritat förslag (live): klientens K9-patcher applicerar `ritatBygge`/ritade ytor/rivna byggnader (`terrang_m`) på `z_m` i realtid med debounce | Snabbskiss för *Efter* utan extra serveranrop, jämfört mot serverns efter-körning |
| 5 (pågår) | Verklig storlek och geografi-projekt (både öppna och slutna projekt med rollkontroll), minnesgränser i GPU och server | `FLODEN_MAX_DAGSLJUS_CELLER`, prestanda och fel på storskaliga geografi-projekt |

**Osäkert, ärligt:**

- **79 gånger** är mätt en gång, på ett syntetiskt kvarter på 300 × 300 m med `rmax` 120 celler, på ett grafikkort
  (Apple, Chrome 157). Serverns tid i provet (4,2 s) är facit-funktionen i f64 utan serverns optimeringar.
- **Verklig storlek:** för större geografier finns `FLODEN_MAX_DAGSLJUS_CELLER` (HTTP `422`) på servern samt
  WebGPU-buffertkontroll i webbläsaren, så för stora fält faller klienten tillbaka på servern utan krasch.
- **Demon är liten** (700 × 700 m, `rmax` 170 celler): skattningsvis under en sekund per scenario på Joels Mac.
- **Skissen och serverns lager skiljer också av metodskäl** (punkt 1, sista stycket), inte bara av f32.
- **Datorer skiljer** (godtaget för skiss): olika `sin`/`cos`/`atan` per grafikkort.
- **Behörighet (beslut 2026-12-11):** K51 följer samma projektrollkontroll (`lasare`) som kartans geometri och 3D-vy;
  K38 för MCP/extern AI är helt orörd.

## Beslut som fattats av Joel (2026-12-11)

1. K51 (`floden-snabbskiss-dagsljus/v1`) godkänd som nytt kontrakt; etapp 2–5 byggs för demokvarteret och riktiga geografi-projekt.
2. Förbudet mot höjddata i webbläsaren hävs för inloggade användare med projektroll (både öppna och slutna projekt); K38 för MCP/extern AI behålls orörd.
3. Snabbskissen är en tillfällig förhandsvisning i webbläsaren som inte sparas och aldrig används i rapporter (K0 ändras inte).
