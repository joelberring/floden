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

## 3. Spärr: bara öppna underlag

Hur dataklassen avgörs i dag:

- **Projekt i kartverktyget** (`webb.projektkalla`): demokvarteret är `paahittat = True, oppen = True`
  (`kartverktyg.py`). Projekt i en geografi läser `oppenhet.toml` i projektmappen (`projekt_oppenhet`): öppet bara med
  `oppen = true` och en känd öppen licens (K38). Stockholms baskarta skrivs som `oppen = false`. Projektinfo till
  klienten bär redan `paahittat`, `oppen` och `licens`.
- **MCP** (`floden_mcp.oppenhet.Oppenhet.bedom`): samma K38-regel per sökväg och per körning (alla indatafiler i
  `run.json`), med `data/demo`, `exempel`, `testsvit` m.fl. öppna utan metadata och allt annat stängt.
- **Dataklass på MCP-svar** (`floden_mcp.dataklass`): `oppet`, `internt`, `skyddat`, `personuppgifter`;
  okända projekt räknas som `internt`.

Spärren för snabbskiss: **servern** lämnar bara ut ytmodellen om projektet är öppet (`kalla.oppen`) **och** varje
K1-ruta i mosaiken bedöms öppen av `Oppenhet.bedom`; annars 403 med en svensk text. Klienten visar då ingen
snabbskiss och räknar på servern som i dag. Klientens egen kontroll (`oppen` i projektinfo) är bara för att slippa
ett anrop; spärren ligger på servern. Etapp 2–3 gäller bara demokvarteret; Göteborgsexemplen (`exempel/`, öppna) kan
läggas till utan ny kod.

**Att lyfta för Joel:** för konton med projektroll lämnar webben redan ut geometri ur stängda projekt: kartans
projektinfo har byggnader med höjd, och `/api/3d/<projekt>/terrang` och `.../byggnader` har terräng och takhöjder
utan dataklasskontroll. Beslutets mening om höjddata kan läsas som att det inte är tillåtet. Antingen gäller
meningen höjdraster för beräkning i webbläsaren, eller så behöver 3D-vyn och kartans byggnader samma spärr.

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

Behövs (etapp 2), utan att röra `src/webb/fragor.py`, `kartverktyg.py`, `subproc_kor.py` eller `asgi.py`:

- Ny modul `src/webb/snabbskiss.py`: bygger lösarens mosaik för ett scenario med lösarens egen kod
  (`bygg_mosaik`, samma parametrar som projektets dagsljusfråga) och solbanan med `dagsljus.solposition`; kontrollerar
  spärren (punkt 3). Den använder kartverktygets befintliga metoder för att hitta projektets mallar och scenariots
  rutor, som `webb.vy3d` gör, utan att ändra `kartverktyg.py`.
- Ny väg i `src/webb/api_projekt.py`: `GET /api/kartverktyg/<projekt>/snabbskiss/dagsljus?scenario=<id>&analys=<id>`.
- Tester: öppet demoprojekt ger indata som är bitidentiska med lösarens mosaik; stängt projekt ger 403 och inga
  höjder; okänt scenario 404.

**Kontrakt (Joel beslutar; inget är ändrat här):**

1. **Nytt K51 `floden-snabbskiss-dagsljus/v1`** (svaret ovan): `format`, `projekt`, `scenario`, `analys`, `markning`
   (skisstexten), `dataklass` (alltid `"oppet"`), `kodversion`, `cell_m`, `nx`, `ny`, `vast_m`, `nord_m` (EPSG:3011),
   `fonster` (raderna och kolumnerna som är resultat, resten är omgivning), `rmax_celler`, `n_riktningar`, `steg_h`,
   `datum`, och matriserna `z_m` (f32), `sol_hojd_rad`, `sol_azimut_rad` i samma kodning som K37
   (`{dtyp, form, base64}`, little endian, rad 0 = norr). Tillägg: inget befintligt kontrakt ändras.
2. **K0 oförändrat** så länge snabbskissen inte sparas. `berakningsplats` och `verifierad_f64` står i dag bara i
   `docs/WEBGPU-ARKITEKTUR.md`, inte i `docs/DATAKONTRAKT.md`. Ska en snabbskiss någon gång sparas behövs de som
   valfria fält i K0 (tillägg).
3. **K37 oförändrat.** Ett nytt provfall i verklig storlek (punkt 7) är en ny post i katalogen, inte ett nytt format.

## 7. Etapper, mått och osäkerhet

| Etapp | Innehåll | Mäts efter |
| --- | --- | --- |
| 0 (denna PR) | Plan, beslutsrad, orsaken till SVF-avvikelsen | `bench/webgpu_svf/kanslighet.py` (tabellen i punkt 2) |
| 1 | Bara `webb/src/gpu` och provsidan: riktningar som buffert (punkt 2); tidig avbrytning i skuggaren när inget hinder längre kan höja horisonten (servern gör samma, `max_dz · w_k ≤ min`); körning i rad-block med förskjutning så att ingen dispatch blir lång; gränskontroll mot enhetens gränser | Provsidan på Joels Mac: SVF största fel (mål < 1e-5), tid; en CPU-emulering av skuggaren i `tests/benchmark` som CI kör |
| 2 | Servern: K51-vägen för demokvarteret med spärr (punkt 6) | Svarets storlek och tid för demon; 403-testet |
| 3 | Klienten, steg 2 → Sol: knapp *Snabbskiss*, lager, märkning, reservväg (punkt 4–5) | Tid från klick till lager på demon (Mac och en Windowsdator med integrerad grafik); skillnad mot serverns lager för samma scenario: största och medelfel, andel celler över 0,25 h; reservvägen i huvudlös Chrome (saknar WebGPU) |
| 4 | Ritat förslag: snabbskiss för *efter* direkt när ett hus ändras (förslagshusen läggs in i klientens kopia av ytmodellen med samma regel som K9, eller servern ger ytmodellen för sparat scenario) | Tid från ändring till lager; skillnad mot serverns efter-körning |
| 5 | Verklig storlek och öppna geografier (Göteborgsexemplen); nytt provfall ur `bench/verklig_storlek` (påhittat, öppet) | Tid och fel på 1 874 × 1 874 m på minst två datorer |

**Osäkert, ärligt:**

- **79 gånger** är mätt en gång, på ett syntetiskt kvarter på 300 × 300 m med `rmax` 120 celler, på ett grafikkort
  (Apple, Chrome 157). Serverns tid i provet (4,2 s) är facit-funktionen i f64 utan serverns optimeringar.
- **Verklig storlek är inte mätt.** Grov skattning: 39 gånger fler celler och, med Stockholms förval (686 m, 2 datum),
  ca 8 gånger mer arbete per cell, alltså ca 300 gånger provets arbete: tiotals sekunder på Joels Mac utan tidig
  avbrytning, troligen minuter på integrerad grafik. Servern behövde 515 s för samma storlek (läget idag, mätt
  2026-12-04). Utan etapp 1 riskerar en så lång dispatch att webbläsaren eller drivrutinen avbryter (enheten förloras).
- **Demon är liten** (700 × 700 m, `rmax` 170 celler): skattningsvis under en sekund per scenario på Joels Mac.
- **Skissen och serverns lager skiljer också av metodskäl** (punkt 1, sista stycket), inte bara av f32. Skillnaden
  vid skuggkanter kan vara tiondels timmar; det ska mätas i etapp 3, inte antas.
- **Datorer skiljer** (godtaget för skiss): olika `sin`/`cos`/`atan` per grafikkort. Etapp 1 tar bort det för SVF;
  för soltimmar återstår enstaka solpositioner vid kanter.
- **Höjddata i webbläsaren** (punkt 3): spärren gäller den nya vägen; befintliga vägar behöver Joels besked.

## Beslut som behövs från Joel

1. K51 enligt punkt 6.1, och att etapp 2–3 får byggas för demokvarteret (och därefter öppna Göteborgsexempel).
2. Hur beslutets mening om höjddata ska förhålla sig till 3D-vyn och kartans byggnader för stängda projekt (punkt 3).
3. Om snabbskissen bara ska vara en förhandsvisning (förslaget) eller också kunna sparas (då K0-fälten i punkt 6.2).
