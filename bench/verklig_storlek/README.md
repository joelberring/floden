# Mätfall i verklig storlek (paket 0.2)

Ett påhittat område med samma cellantal som serverns nekade sol- och VSC-jobb (3 511 876 celler) och
med fler än 120 ekologiska habitatfläckar, som i serverns verkliga projekt. Det är ett fast mätfall för
skyfall, sol, VSC och ekologi: samma frö ger samma område och samma frågor. Skattningarna kalibreras mot
det i paket 4.1.

```
PYTHONPATH=src python bench/verklig_storlek/generera.py   # ca 10 s, skriver bench/verklig_storlek/data/ (inte i git)
PYTHONPATH=src python bench/verklig_storlek/matning.py    # skyfall, sol, vsc, ekologi; skriver matning.json
PYTHONPATH=src python bench/verklig_storlek/matning.py --amnen ekologi_max500 svf   # valfria extra
PYTHONPATH=src python bench/verklig_storlek/matning.py --amnen sol --tidsgrans-s 3000   # utan serverns tidsgräns
```

Bygg `rust/sankgraf_karna` först (`cargo build --release --locked --manifest-path rust/sankgraf_karna/Cargo.toml`),
som i avbildningen.

## Området (`generera.py`)

- En K1 v2-ruta, 1 874 × 1 874 m, 1 m-celler (3 511 876 celler), i EPSG:3011. Allt är påhittat.
- Terräng med relief: lutning, sju kullar, mjukt brus och 60 sänkor (0,3–2 m). Marken ligger mellan
  10,3 och 33,9 m (RH 2000).
- 12 × 12 gator (12 m breda) och 121 kvarter som delas i halvor: 71 bebyggda halvor med 356 hus
  (6–42 m höga), 150 barrskogshalvor och 21 ädellövshalvor med träd.
- Ett NMD-likt klassraster (10 m, NMD-koder 42, 51, 53, 111, 116). Nätverket `barrskog-nacka` får
  150 habitatfläckar, räknade med ekologipaketets egen funktion.
- Frågorna har de förval som ett Stockholmsprojekt får idag (`data/kommuner/stockholm.toml` via
  `kommuner.projekt`): sol med 180 riktningar, två datum, 10 min, 1 m-celler, `hojd_max_m` 60 och
  `h_min_grader` 5; VSC med fasadsteg 6 m och våningshöjd 3 m; skyfall som statisk fyllning med
  Stockholmsregn 2024 (100 år, 360 min, klimatfaktor 1,4, 84,4 mm) och takvatten; ekologi med
  `barrskog-nacka`. Varje fråga gäller bara läget idag (scenariot `bas`), ett ämne per körning, som när
  man kör "läget idag" i webben.

## Hur det mäts (`matning.py`)

- Varje ämne körs i en egen mellanprocess, med tom cache, genom serverns väg
  `webb.subproc_kor.kor_fraga_i_barnprocess`. Jobbgränserna läses ur `docker-compose.prod.yml`:
  2 200 MB (`FLODEN_JOBB_MAX_RAM_MB`) och 300 s (`FLODEN_JOBB_MAX_TID_S`). Containerns `mem_limit`
  (3g) gäller inte här.
- Skattat är serverns förhandsgranskning (`karna.korplan.planera` och `forhandsgranska` med samma
  gränser). Körningen görs alltid, även när förhandsgranskningen nekar.
- Toppminne: serverns RSS-vakt (bara vid lyckad körning), egen sampling av samma mått var 0,1 s och
  kärnans `ru_maxrss`. Tabellen visar `ru_maxrss` (MB = 2^20 byte).
- Tid: väggklocka för hela barnprocessen. Barnprocessens CPU-tid sparas också, eftersom maskinen var delad.

## Resultat 2026-12-04

Maskin: 2 kärnor (Intel Xeon 2,1 GHz), 8 024 MB RAM, ingen swap, Python 3.13.18, numpy 2.1.3, commit
`e06659c`. Servern (CX23) kör Python 3.12. **Maskinen delades med två andra agenter**
(belastningen var 1,9–2,8 under mätningen, se `matning.json`). Ämnena kördes ett i taget.

| Ämne | Skattat (förhandsgranskningen) | Uppmätt tid | Uppmätt toppminne | Utfall |
|---|---|---|---|---|
| skyfall (statisk fyllning) | 87,8 s, 559,9 MB, godkänd | 21,1 s (CPU 14,9 s) | 855,5 MB | ok |
| sol (soltimmar, 180 riktningar, 2 datum) | 1 053,6 s, 2 596,2 MB, **nekad** (tid och RAM) | 300,1 s (CPU 248,8 s) | 984,7 MB vid avbrottet | **tidsgränsen 300 s** |
| VSC (fasad) | 499,5 s, 238,4 MB, **nekad** (tid) | 11,5 s (CPU 11,3 s) | 378,2 MB | ok |
| ekologi (konnektivitet, `barrskog-nacka`), före 3.2 | 31,8 s, 44,2 MB, 150 fläckar, **nekad** (fläckgränsen 120) | 2,0 s | 445,7 MB | **fel**: `LosarFel`, 150 habitatfläckar över `max_flackar=120` |
| ekologi, efter åtgärdsplan 3.2 (2026-12-05, commit `37650d0`, se nedan) | 31,8 s, 280,2 MB, 150 fläckar, godkänd | 44,7 s (CPU 16,2 s; belastning 5,5–6,8) | 449,2 MB | ok: 150 fläckar vid 10 m (samma cellstorlek), varning om att gränsen följer området |

Extra körningar (inte förval, för kalibreringen i paket 4.1):

| Körning | Skattat | Uppmätt tid | Uppmätt toppminne | Utfall |
|---|---|---|---|---|
| ekologi med `max_flackar = 500` | 31,8 s, 44,2 MB, godkänd | 19,9 s (CPU 19,5 s) | 452,1 MB | ok |
| sol med tidsgränsen 3 000 s (RAM-gränsen 2 200 MB kvar) | 1 053,6 s, 2 596,2 MB, nekad (RAM) | 514,9 s (CPU 508,9 s) | 1 672,9 MB | ok |

Vad tabellen visar:

- **Sol ryms inte i 300 s** med standardinställningarna, inte ens för bara läget idag och inte ens när
  barnprocessen fick nästan en hel kärna (CPU 508,9 s av 514,9 s). Minnet ryms (1 673 MB mot 2 200 MB).
  Skattningen är 2,0 gånger för hög i tid och 1,6 gånger för hög i minne.
- **VSC nekas fast det tar 11,5 s.** Skattningen är 43 gånger för hög i tid och 1,6 gånger för låg i
  minne (238 mot 378 MB).
- **Skyfall** godkänns och går igenom. Skattningen är 4,2 gånger för hög i tid och 1,5 gånger för låg i minne.
- **Ekologi** stoppas av fläckgränsen 120. Med gränsen höjd tar det 20 s. Tidsskattningen är 1,6 gånger
  för hög, men minnesskattningen är 10 gånger för låg (44 mot 452 MB).
- Minnet för de lätta ämnena (378–452 MB) är till största delen barnprocessens baslinje efter importerna.
  Förhandsgranskningen räknade med 24 MB (`_BAS_RAM_MB`, fynd K3); sedan åtgärdsplan 2.2 260 MB.

Mätningen är kall: varje körning startar en ny barnprocess med tom cache (också tom horisontcache), och
det finns ingen förberäknad `horisont/` bredvid `k1/`. Sol räknar horisonten bara för de riktningar som
solen passerar, 91 av 180 här (två datum, 10 min, utan refraktion, som förvalet; med refraktion blir det
93). En server med förberäknad horisont kan därför gå fortare. Genomlysningens tidigare mätning, cirka
135 s per soljobb på samma cellantal, är inte förklarad. Skillnaden kan bero på ett datum mot två, terrängen,
husen eller maskinen. Den ska mätas om på servern i etapp 4.

Begränsningar: mätt en gång per ämne (ingen median), på en delad maskin och inte på servern. Terrängen och
husen är påhittade. Sol för ett ritat förslag (före och efter i samma körning) och SVF är inte mätta
(`--amnen svf` finns).

## Synkrona analyser: `intervall` och `svf-intervall` (paket 2.1, `matning_analys.py`)

```
PYTHONPATH=src python bench/verklig_storlek/matning_analys.py   # skriver matning_analys.json
```

`POST /api/analys/intervall` och `POST /api/analys/svf-intervall` räknas i servern i huvudprocessen,
inte i en barnprocess. Här körs samma funktioner (utan förslag, förvalda parametrar: klimatfaktor
1–1,25, 16 riktningar) i en barnprocess under serverns vakt med 2 200 MB och 300 s, på samma område
(3 511 876 celler). Mätt 2026-12-04 på samma slags maskin (2 kärnor, Python 3.13, delad med andra
agenter), en gång per analys. Inläsningen av markmodellen ingår i "tid totalt"; i servern görs den
en gång per projekt och ligger sedan kvar i huvudprocessens minne.

| Analys | Inläsning av markmodellen | Själva analysen | Tid totalt | RSS efter importer | RSS efter inläsning | Toppminne (vakten) |
|---|---|---|---|---|---|---|
| `intervall` | 14,5 s | 4,3 s | 20,5 s | 202 MB | 679 MB | 686 MB |
| `svf-intervall` | 12,2 s | 45,7 s | 59,5 s | 203 MB | 667 MB | **2 158 MB** |

- `intervall` är lätt: själva analysen tar 4 s och lägger nästan inget minne utöver markmodellen
  (cirka 480 MB för 3,5 M celler).
- `svf-intervall` är tungt: 46 s och ungefär 1 500 MB utöver markmodellen, nästan hela gränsen
  2 200 MB för ett barnjobb. I servern hamnar det i huvudprocessen, ovanpå dess egna 888 MB. Det är
  skälet till att analyserna i anropet tar en av de tunga platserna (åtgärdsplan 2.1): ingen annan
  tung beräkning får köra samtidigt utöver taket. Barnprocessens RSS- och tidsvakt gäller inte för dem.
- Förslag (`efter`) är inte mätta; de räknar både före och efter och bör ta mer.

### GYF och UTCI (2026-12-05, granskningen av #268)

```
PYTHONPATH=src python bench/verklig_storlek/matning_analys.py --analyser gyf utci gyf_fore_efter utci_k180_fore_efter
```

Samma område och vakt; GYF och UTCI läser K1-rutan själva (inläsningen ingår i tiden). Hela rutan
räknas, som ett projekt utan avgränsning. `_fore_efter`: ett nytt hus 40 × 40 m, 30 m högt, mitt i
rutan (före och efter räknas). UTCI nedsamplar rutan till högst 360 000 celler (faktor 4 här).

| Analys | Tid totalt | Själva analysen | RSS efter importer | Toppminne (vakten) |
|---|---|---|---|---|
| GYF | 2,0 s | 0,7 s | 204 MB | 510 MB |
| GYF före/efter | 2,1 s | 1,1 s | 204 MB | 606 MB |
| UTCI (16 riktningar) | 2,0 s | 0,9 s | 204 MB | 403 MB |
| UTCI 180 riktningar, före/efter | 11,9 s | 11,0 s | 204 MB | 517 MB |

GYF och UTCI tar högst 12 s och högst ca 400 MB utöver processen efter importerna. En mätning per
fall, delad maskin. De delar ändå plats med körningarna och de övriga analyserna (en kö; Joels beslut
2026-12-05, "GYF kan få vänta"): i normalfallet väntar de högst ett jobb (320 s) och räknar sedan
några sekunder, inom webbklientens 7 min.


## Ekologins kostnad mot fläckar och cellstorlek (åtgärdsplan 3.2, `matning_ekologi.py`)

```
PYTHONPATH=src python bench/verklig_storlek/matning_ekologi.py svep --celler 4 5 10 20 30 40
PYTHONPATH=src python bench/verklig_storlek/matning_ekologi.py dpc --flackar 150 300 450
```

`svep`: mätfallets ekologifråga med uttrycklig `cellstorlek_m` och utan fläckgräns, samma väg som
`matning.py` (serverns barnprocess, tom cache). `dpc`: bara dPC-steget med påhittat kostnadsavstånd.
Mätt 2026-12-05 på commit `9e34abb` (lösaren oförändrad för uttryckliga parametrar), samma slags
maskin som ovan men **hårt belastad (4,9–8,7)**: väggklockan är 2–3,5 gånger CPU-tiden, så CPU-tiden
är måttet. `barrskog-nacka` gör tre konnektivitetsberäkningar per jobb (två scenarier och en
habitatvariant).

| Cellstorlek | Celler | Fläckar | Väggklocka | CPU | Toppminne (`ru_maxrss`) |
|---|---|---|---|---|---|
| 4 m | 220 900 | 146 | 270,0 s | 76,9 s | 456,6 MB |
| 5 m | 141 376 | 150 | 122,9 s | 48,8 s | 449,4 MB |
| 10 m | 35 344 | 150 | 50,5 s | 16,6 s | 451,7 MB |
| 20 m | 8 836 | 113 | 29,6 s | 6,7 s | 448,5 MB |
| 30 m | 3 969 | 102 | 19,3 s | 4,6 s | 453,4 MB |
| 40 m | 2 209 | 41 | 7,1 s | 2,0 s | 451,3 MB |

| dPC-steget, fläckar | 150 | 300 | 450 |
|---|---|---|---|
| Tid (en beräkning) | 6,1 s | 65,3 s | 351,9 s |
| Toppminne | 67 MB | 73 MB | 84 MB |

- **Minnet styrs inte av fläckarna eller cellerna** här (448–457 MB, i stort sett processens baslinje;
  kretsdelen räknar i adaptiv upplösning). Tiden är det som begränsar.
- **Tiden** växer linjärt med fläckar × celler (en Dijkstra per fläck över rastret) och med ungefär
  m^3,5–m^4 i dPC-steget (fläckarna utan varandra). Över cirka 300 fläckar dominerar dPC.
- Kostnadsmodellen i `karna/ekologi_losare.py` (`skattad_ekologikostnad`) är anpassad till CPU-tiderna
  ovan med marginal (m^4 över 150 fläckar). Tidsgränsen gäller hela körningen, där före och efter
  räknas efter varandra, så modellen räknar med två jobb. Lösaren väljer cellstorlek så att
  skattningen för körningen är högst halva serverns tidsgräns (150 av 300 s). Gränsen blir cirka 240
  fläckar vid 35 000 celler och 118 vid 250 000 celler, i stället för 120 oavsett område. Mätfallet
  ryms vid 10 m. Budgeten står fast i koden och följer inte med om `FLODEN_JOBB_MAX_TID_S` ändras.

Begränsningar: en mätning per punkt, delad och hårt belastad maskin, inte servern. Fläckantalet och
cellstorleken varierar tillsammans i svepet (grövre celler ger färre fläckar); dPC-mätningen skiljer ut
fläckarnas del med ett påhittat kostnadsavstånd, som ger högre tider än mätfallets (6,1 mot cirka 2,9 s
vid 150 fläckar).
