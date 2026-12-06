# Förhandsgranskningens kalibrering (åtgärdsplan etapp 4.1–4.2; fynd K5, T2, L6, G7)

Förhandsgranskningen (`karna.korplan.forhandsgranska`, HTTP 422 vid nekande) skattar tid och toppminne för
varje jobb före körningen. Före etapp 4 byggde skattningen på okalibrerade konstanter (celler × s/cell) och
nekade jobb som ryms: sol 1 054 s / 2 596 MB skattat mot 509 s / 1 673 MB uppmätt, VSC 500 s mot 11 s
(`bench/verklig_storlek`). Här mäts lösarna i flera storlekar, och skattningen bygger nu på mätningarna.
Alla konstanter står på ett ställe: `KALIBRERING`, `TIDSFAKTOR_SERVER`, `SAKERHETSMARGINAL_TID`, `VARNINGSBAND` och `OSAKERHET_OMATT` i
`src/karna/korplan.py`.

```
PYTHONPATH=src python bench/forhandsgranskning/matning.py                 # alla fall, 500/1000/1874 m (ca 1 h på 2 kärnor;
                                                                          # SVF och förberäknad horisont bara upp till 1 000 m)
PYTHONPATH=src python bench/forhandsgranskning/matning.py --sidor 1874 --fall sol_10_14
PYTHONPATH=src python bench/forhandsgranskning/matning_luft.py            # luftens LBM, grova rutnät (ca 2 min)
PYTHONPATH=src python bench/forhandsgranskning/matning_demovarld.py       # sol på demovärlden 1 000 m
PYTHONPATH=src python bench/forhandsgranskning/analys.py                  # träffbilden: skattat/uppmätt
```

Data genereras i `/tmp` och tas bort efteråt. Sänkgrafens Rust-kärna behövs för skyfall
(`FLODEN_SANKGRAF_KARNA` eller `cargo build --release --locked --manifest-path rust/sankgraf_karna/Cargo.toml`).

## Hur det mäts

- Området är `bench/verklig_storlek` (påhittat: terräng med relief, gator, hus 6–42 m, skog) med sidan
  500, 1 000 och 1 874 m (0,25, 1,0 och 3,5 M celler i 1 m), en K1-ruta, Stockholms förval för frågorna.
- Varje fall körs i en egen process genom serverns väg `webb.subproc_kor.kor_fraga_i_barnprocess` med
  RAM-gränsen 2 200 MB och tidsgränsen höjd till 3 000 s, kallt (tom cache, ingen förberäknad horisont).
  `sol_varm` har förberäknad horisont bredvid K1-rutan (samma funktion som geografibygget).
- Tid = barnprocessens **CPU-tid**. Maskinen (2 kärnor, Intel Xeon 2,1 GHz, Python 3.13, numpy 2.1.3)
  delades med andra agenter (belastning 2–8), så väggtiden var upp till 4 gånger CPU-tiden. Minne = det
  största av kärnans `ru_maxrss` och serverns RSS-vakt (MB = 2^20 byte).
- 3,5 M-solen är inte mätt igen: den står redan i `bench/verklig_storlek/matning.json` (`sol@3000s`,
  508,9 s CPU, 1 673 MB). Skyfall statiskt och dynamiskt upp till 23,8 M celler står i `bench/tillrinning`.
- En mätning per fall. Mätt 2026-12-05 på commit `9e34abb` (konstanterna anpassade efteråt).

## Skattningens form

Skattningen är modellen nedan gånger marginaler: tid × `TIDSFAKTOR_SERVER` (1,0, servern omätt) ×
`SAKERHETSMARGINAL_TID` (1,25) × lösarens `marginal_tid`; minne × lösarens `marginal_ram`.

| Lösare | Modell: tid | Modell: minne (utöver barnprocessens 260 MB) | marginal tid / minne |
|---|---|---|---|
| sol, SVF, horisont (kallt) | 2 s + 2,5·10⁻⁹ s × cellsteg | 50 MB/M mosaikceller + 25 MB/M K1-celler + 4 byte × riktningar × målceller | 1,15 / 1,05 |
| sammanhängande sol, skuggmask | som ovan (samma horisontpass) | som ovan, men 0,4 byte × solläge × målcell i stället för kuben | 1,15 / 1,05 |
| d:o med förberäknad horisont | 2 s + 1,5·10⁻⁸ s × riktningar × målceller | 5 byte × **alla** riktningar × målceller + mosaiken | 1,1 / 1,0 |
| VSC (fasad) | 1,5 s + 3,3·10⁻⁶ s × mosaikceller | 65 MB/M mosaikceller | 1,6 / 1,15 |
| skyfall statisk / dynamik | 1 s + 4,6 / 7,0·10⁻⁶ s × celler (räknade som lösaren: pixeljusterad beskärning till fokus) | 180 / 145 MB/M celler | 1,1 och 1,05 / 1,0 |
| ekologi | 1,5 s + 1,6·10⁻³ s × fläckpar + 1 s/M K1-celler | 65 MB/M K1-celler | 1,1 / 1,0 |
| luft (LBM) | 2 s + 8,5·10⁻⁸ s × 3D-celler × tidssteg × riktningar | 200 byte × 3D-celler | omätt |
| solfasad, 2D, buller, övrigt | gamla konstanter (solfasad: VSC:s form) | gamla konstanter | omätt |

- **Cellsteg** = summan över solens riktningar av (målcell, strålsteg) där strålen ligger inom mosaiken, alltså
  de operationer horisontpasset gör (`dagsljus.horisont.horisont_riktning_ruta`, utan dess tidiga avbrott).
  Räknas ur mosaikens geometri (`dagsljus.ruta._planera_mosaik`, samma som lösaren) och lösarens eget
  riktningsurval (`SoltimmarAckumulator.aktiva_riktningar`: 91 av 180 för Stockholms två datum). Har en ruta
  byggnader med standardhöjd körs passet två gånger (×2).
- **Marginalerna per lösare** är satta så att skattningen inte ligger under något uppmätt fall, också
  granskarens omkörning på en annan maskin och demovärlden (tabellen nedan). Sol behöver 1,15 (granskarens
  sol i 2 m: modellen 0,90 av uppmätt), VSC 1,6 (demovärlden: modellen 0,66; VSC beror på antalet
  fasadpunkter, som formen inte räknar).
- **`SAKERHETSMARGINAL_TID` = 1,25** gäller tills servern är mätt: samma kod och fall tog 24 % längre CPU-tid
  på granskarens maskin (sol 500 m: 19,9 mot 16,1 s), och servern har 2 delade vCPU.
- **Celltaken** är kända: sänkgrafen (`FLODEN_MAX_SANKGRAF_CELLER`, 4,5 M) och dagsljusmosaiken
  (`FLODEN_MAX_DAGSLJUS_CELLER`, 4,5 M). Över taket nekas jobbet (lösaren stoppar ändå).
- **Neka eller varna** (tid och minne bedöms var för sig):
  - kalibrerad: över gränsen nekas; mellan 0,8 × gränsen och gränsen varnas ("körningen kan komma att
    avbrytas av tidsgränsen/minnesvakten"); under det godkänns utan varning;
  - omätt (lösaren, eller bara dess tid eller minne, inte mätt): nekas över 3 × gränsen, varnas över gränsen / 3;
  - utanför det uppmätta området bedöms skattningen som kalibrerad men redovisas i `skattning_osaker`;
  - summan över flera jobb ger bara en varning (varje jobb ryms; klara jobb sparas och en ny körning
    fortsätter); barnprocessens fasta start räknas en gång per körning;
  - under 10 s tidsgräns (konstgjorda gränser i tester av vakten) bedöms bara jobbets egen tid.
- Varningarna följer med i startsvaret (`forhandsgranskning_varningar`, additivt) och visas i webben under
  körningen.

## Träffbild (skattat / uppmätt; tid mot CPU-tid)

`traffbild.json` (`analys.py`, konstanterna i koden, mätmaskinens fall) och fallen nedan från andra
källor. Min–max av kvoten skattat/uppmätt per lösare över **alla** mätta fall:

| Lösare | Tid | Minne | Fall |
|---|---|---|---|
| sol, SVF, sol 2 m, sol 10–14, sammanhängande (tid) | 1,28–2,06 | 1,09–1,19 | 500–1 874 m; mätmaskinen, granskaren, demovärlden, `bench/verklig_storlek` |
| d:o, 3 × 3 rutor à 500 m (granskaren) | 2,84 | ca 1,37 | tidigt avbrott i horisontpasset räknas inte: överskattar, ger bara varning på summan |
| förberäknad horisont | 1,50–2,04 | 1,07–1,11 | 500 och 1 000 m |
| sammanhängande sol, skuggmask (minne) | 1,66–1,68 (skuggmask) | 1,09–1,19 | 500 och 1 000 m |
| VSC | 1,34–3,88 | 1,03–1,48 | 500–1 874 m; demovärlden |
| skyfall statisk | 1,39–2,08 | 1,01–1,15 | 0,25–23,8 M celler (`bench/tillrinning`), granskaren |
| skyfall dynamik | 1,34–1,67 | 1,02–1,13 | 3,5–23,8 M celler |
| ekologi | 1,58–2,02 | 1,08–1,12 | 5–150 fläckar |
| solfasad | 0,70 (under) | – | omätt; demovärlden, granskaren |
| luft | – | – | omätt (bara grova rutnät, `matning_luft.json`) |

Inget kalibrerat fall ligger under 1. Testerna `test_horisontpass_inte_under_nagot_uppmatt_fall` och
`test_kalibrerade_losare_inte_under_nagot_uppmatt_fall` låser detta (och fångar halverade konstanter).

Mätmaskinens fall (`traffbild.json`):

| Sida | Fall | Tid skattat / uppmätt | Minne skattat / uppmätt (MB) |
|---:|---|---:|---:|
| 500 | skyfall | 3,0 / 1,5 s | 305 / 265 |
| 500 | VSC | 4,7 / 1,2 s | 318 / 245 |
| 500 | ekologi | 2,4 / 1,2 s | 276 / 246 |
| 500 | sol | 27,4 / 16,1 s | 384 / 327 |
| 500 | sol, 2 m | 5,9 / 3,7 s | 306 / 263 |
| 500 | SVF | 51,4 / 32,6 s | 473 / 408 |
| 500 | sol, förberäknad horisont | 3,7 / 1,8 s | 493 / 445 |
| 500 | skuggmask | 4,8 / 2,9 s | 293 / 247 |
| 500 | sammanhängande sol | 27,4 / 19,3 s | 322 / 277 |
| 1 000 | skyfall | 7,7 / 3,7 s | 440 / 397 |
| 1 000 | VSC | 9,6 / 2,7 s | 374 / 318 |
| 1 000 | ekologi | 4,1 / 2,6 s | 325 / 292 |
| 1 000 | sol | 177 / 90 s | 716 / 635 |
| 1 000 | sol, 2 m | 24,6 / 15,6 s | 404 / 338 |
| 1 000 | SVF | 348 / 181 s (nekas) | 1 073 / 963 |
| 1 000 | sol, förberäknad horisont | 6,5 / 4,3 s | 1 193 / 1 119 |
| 1 000 | skuggmask | 16,8 / 10,0 s | 353 / 299 |
| 1 000 | sammanhängande sol | 177 / 101 s | 467 / 430 |
| 1 874 | skyfall | 23,6 / 12,1 s | 892 / 851 |
| 1 874 | VSC | 26,2 / 8,9 s | 562 / 379 |
| 1 874 | ekologi | 31,5 / 15,6 s | 488 / 450 |
| 1 874 | sol, 2 m | 100 / 54 s | 731 / 630 |
| 1 874 | sol 10–14 | 315 / 157 s (nekas) | 1 070 / 945 |
| 1 874 | sol (`bench/verklig_storlek`) | 783 / 509 s (nekas) | 1 830 / 1 673 |

Andra källor: granskarens omkörning (annan maskin) sol 500 m 19,9 s, sol 2 m 4,6 s, skyfall 1,9 s, sol
1 500 m 253,5 s och 1 149 MB, 3 × 3 rutor sol 173,7 s; demovärlden 500 m sol 20,4 s, sammanhängande 21,2 s,
VSC 3,5 s och 309 MB, solfasad 6,7 s; demovärlden 1 000 m sol 86,1 s (`matning_demovarld.json`).

**Sol (Stockholms förval, en ruta, gränsen 300 s och 1 928 MB):** godkänns utan varning upp till ca
1 120 m sida (1,25 M celler, skattat 240 s), varnas ca 1 130–1 240 m, nekas från ca 1 250 m (1,55 M celler).
Granskarens 1 500 m (253,5 s CPU) nekas alltså: marginalens pris tills servern är mätt. 1 700 m (ca 390 s)
hade dött på tidsgränsen och nekas. Serverns vanliga rutor (500 m med grannar) skattas 36–58 s per jobb.

Luft (`matning_luft.json`, en riktning, 500 m, numpy): dx 16, 12 och 8 m gav 1,0·10⁸, 2,3·10⁸ och
9,8·10⁸ cellsteg på 8,6, 16,4 och 65,8 s CPU (6,7–8,3·10⁻⁸ s per cellsteg). Rutnät och tidssteg stämmer
exakt med lösarens. 1 km² med förvalen (dx 4 m, 4 riktningar) skattas till ca 10⁵ s och nekas (L6).

## Vad mätningarna visar

1. **Solens tid styrs av cellstegen**, inte av cellantalet: 2,2–2,4·10⁻⁹ s CPU per cellsteg i alla fall
   (0,06–3,5 M målceller, 1 och 2 m, sol och SVF; 1 000 m-solen 1,8·10⁻⁹). Små rutor har kortare strålar
   inom mosaiken, därför växer tiden snabbare än cellantalet.
2. **Ett datum i stället för två hjälper inte** med Stockholms förval: vår- och höstdagjämningen ger samma
   91 riktningar (500 m: 16,8 mot 16,1 s; 1 000 m: 91,0 mot 90,2 s). Rådet om datum är därför borttaget.
   Ett kortare tidsfönster ger färre riktningar och hjälper.
3. **Förberäknad horisont gör solen 9–21 gånger snabbare men kräver mer minne**: lösaren läser in kuben för
   alla 180 riktningar (inte bara solens 91) och kontrollerar den med `isfinite` (en byte till per värde).
   500 m: 445 MB mot 327 MB kallt; 1 000 m: 1 119 MB mot 635 MB. För en ruta på 3,5 M målceller blir det
   ca 3,5 GB, alltså över 2 200 MB (räknat, inte mätt; förberäkningen av en så stor kub ryms inte i
   mätmaskinens minne). Den gamla minnesmodellen (4 byte × alla riktningar) stämde alltså för varm körning,
   men var för hög för kall. För serverns verkliga rutor (500 m, 0,25 M målceller) blir det ca 0,7 GB.
4. **515 s här mot ca 135 s per jobb i genomlysningens röktest** (T2) är inte förklarat av data:
   - samma värld spelar ingen roll: sol på demovärlden 1 000 m (`matning_demovarld.json`) tog 86 s
     CPU mot 90 s på mätfallet med samma geometri;
   - datumen spelar ingen roll (punkt 2);
   - en förberäknad horisont hade gett ca 12 s och ca 3,5 GB (punkt 3), inte 135 s och 1,7 GB.
   Kvar är maskinens hastighet per kärna (genomlysningens maskin är okänd; skillnaden är 3,8 gånger). Det
   avgörs av servermätningen nedan.
5. VSC, skyfall och ekologi är linjära i cellantalet; ekologin dessutom i antalet fläckpar.

## Råden (etapp 4.2)

Varje råd som förhandsgranskningen kan ge (`_atgard_for_losare` och de samlade råden i
`forhandsgranska`), var inställningen ändras och hur rådet är prövat. Borttaget: "kör via
bakgrundsarbetare" (arbetaren är inte driftsatt, K9), "minska fokusområdet" (fokus är projektets
avgränsning och går inte att ändra; ersatt med ett nytt projekt) och "minska azimutriktningar"
(lösaren varnar själv under 128 riktningar för skuggstudier).

| Lösare (orsak) | Rådet | Var det ändras | Prövat |
|---|---|---|---|
| sol (tid eller minne) | kortare tidsfönster; förhandsgranskningen prövar 8–16, 9–15, 10–14 och 11–13 och nämner det första som ryms med samma marginal, med skattning | webben: solinställningarnas start- och sluttimme; frågan: `start_timme`, `slut_timme` | 1 874 m: 10–14 uppmätt 157 s CPU (390 s vägg under last); med marginalen skattas det 315 s och föreslås inte längre, i stället 11–13 (153 s) |
| dagsljus (tid, minne, celltak) | `cellstorlek_m` 2 (eller 4) gånger grövre i en egen fråga (K20, MCP:s `fraga_skapa`), bara när förhandsgranskningen själv skattar att det ryms; annars står det att jobbet inte går att räkna med prövade inställningar | frågan | sol 1 874 m: 509 → 54 s, 1 673 → 630 MB |
| sol | ett datum i stället för två hjälper inte vid dagjämningarna (står i rådet) | – | 500 och 1 000 m: samma tid och 91 riktningar |
| vatten.dynamik (tid) | statisk beräkning | webben: beräkningstyp statisk | `bench/tillrinning`: 15 mot 23 s vid 3,5 M (statisk kräver mer minne, därför bara vid tid) |
| vatten.2d | skyfallsmetod graf, eller `subgrid_faktor=2` i frågan (webben väljer den själv för större områden) | webben: skyfallsmetod; frågan | inte mätt här (2D är okalibrerad, därför varning i stället för nekande nära gränsen) |
| vatten.statisk/dynamik (minne, celltak), ekologi, buller, övrigt | nytt projekt med mindre avgränsning | webben eller MCP:s `projekt_skapa` | skattningen är linjär i cellantalet (träffbilden) |
| ekologi | `cellstorlek_m` i frågan (systemet väljer den själv när den inte anges) | frågan | inte ändrat här (fläckgränsen ägs av paket 3.2) |
| luft | färre `riktningar`, mindre `genomstromningar` eller större `dx_m` | frågan | tiden ∝ riktningar × genomströmningar × dx⁻⁴ (`matning_luft.json`) |
| flera jobb (summan) | kör analyserna var för sig, eller ett projekt med mindre avgränsning (färre rutor) | webben: en analys i taget; MCP: `analyser` till `kor` | – |
| höjdluckor (NaN) | oförändrat: mappa om rutorna eller flytta projektet till en godkänd geografiversion | administratör; `POST /api/projekt/<id>/flytta` | – |

Testerna i `tests/karna/test_e4_forhandsgranskning.py` kontrollerar att inga råd nämner
bakgrundsarbetare eller fokusområde, att parametrar som nämns godtas av lösaren, att solens
tidsfönster i rådet faktiskt ryms när det väljs, att grövre celler bara föreslås när de ryms, och att
rådet beror på orsaken.

## Provkörningar på servern (för samordnaren)

Konstanterna är mätta på CPU-tid på en annan maskin. Tidsgränsen på servern gäller väggtiden. Kör på
servern (CX23, 2 delade vCPU, Python 3.12), när den är lugn, i en egen container från samma avbildning som
driften (efter att den här ändringen är sammanslagen och avbildningen byggd), begränsad som ett jobb (en kärna, 3 GB), med resultatet i en monterad katalog:

```
mkdir -p /root/fg && chmod 777 /root/fg
docker run --rm --cpus 1 --memory 3g -v /root/fg:/ut -w /app -e PYTHONPATH=/app/src \
  --entrypoint python ghcr.io/joelberring/floden:main \
  bench/forhandsgranskning/matning.py --sidor 500 1000 --fall skyfall vsc ekologi sol sol_2m svf sol_varm \
  --data-rot /tmp/fg --ut /ut/matning-server.json
docker run --rm --cpus 1 --memory 3g -v /root/fg:/ut -w /app -e PYTHONPATH=/app/src \
  --entrypoint python ghcr.io/joelberring/floden:main \
  bench/forhandsgranskning/matning.py --sidor 1874 --fall skyfall vsc ekologi sol_2m sol_10_14 sol \
  --data-rot /tmp/fg --ut /ut/matning-server.json
docker run --rm --cpus 1 --memory 3g -v /root/fg:/ut -w /app -e PYTHONPATH=/app/src \
  --entrypoint python ghcr.io/joelberring/floden:main \
  bench/forhandsgranskning/matning_luft.py --ut /ut/matning_luft-server.json
```

Tid: ca 1 h för första, 25 min för andra och 3 min för tredje kommandot (mer om servern är långsammare).
Disk: högst ca 1 GB i `/tmp` i containern under körningen (1 000 m-horisonten 0,5 GB). Kopiera sedan
`/root/fg/*.json` till `bench/forhandsgranskning/` och kör lokalt:

```
PYTHONPATH=src python bench/forhandsgranskning/analys.py --matning bench/forhandsgranskning/matning-server.json \
  --ut bench/forhandsgranskning/traffbild-server.json --tid vagg
```

Sätt sedan i `src/karna/korplan.py`:
1. `TIDSFAKTOR_SERVER` = största kvoten (serverns väggtid / CPU-tiden här) för sol, SVF, sol 2 m och
   skyfall i 1 000 och 1 874 m, avrundad uppåt till en decimal (väggtid, eftersom tidsgränsen gäller den).
2. `SAKERHETSMARGINAL_TID` från 1,25 till 1,1 (spridningen mellan körningar på samma maskin).
3. Kontrollera `kvot_tid` och `kvot_ram` i `traffbild-server.json`: inget fall under 1. Ligger ett minne
   under 1, höj lösarens `marginal_ram` eller `ram_mb_per_mcell` i `KALIBRERING`.
4. Lägg serverns fall i tabellerna i `tests/karna/test_e4_forhandsgranskning.py` (källa "servern") och kör dem.
Luften förblir omätt tills den är mätt i projektstorlek.
