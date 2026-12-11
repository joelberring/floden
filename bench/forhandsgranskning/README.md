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
PYTHONPATH=src python bench/forhandsgranskning/matning.py --sidor 500 1000 1874 --fall dynamik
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

Skattningen är modellen nedan gånger marginaler: tid × `TIDSFAKTOR_SERVER` (1,0) ×
`SAKERHETSMARGINAL_TID` (1,1) × lösarens `marginal_tid`; minne × lösarens `marginal_ram`.

| Lösare | Modell: tid | Modell: minne (utöver barnprocessens 260 MB) | marginal tid / minne |
|---|---|---|---|
| sol, SVF, horisont (kallt) | 2 s + 0,1 s/M × (målcell × riktningar × pass) + 2,2·10⁻⁹ s × cellsteg | 50 MB/M mosaikceller + 25 MB/M K1-celler + 4 byte × riktningar × målceller | 1,15 / 1,05 |
| sammanhängande sol, skuggmask | som ovan (samma horisontpass) | som ovan, men 0,4 byte × solläge × målcell i stället för kuben | 1,15 / 1,05 |
| d:o med förberäknad horisont | 2 s + 1,5·10⁻⁸ s × riktningar × målceller | 5 byte × **alla** riktningar × målceller + mosaiken | 1,1 / 1,0 |
| VSC (fasad) | 1,5 s + 3,3·10⁻⁶ s × mosaikceller | 65 MB/M mosaikceller | 1,6 / 1,15 |
| skyfall statisk / dynamik | 1 s + 4,6 / 7,0·10⁻⁶ s × celler (räknade som lösaren: pixeljusterad beskärning till fokus) | 180 / 145 MB/M celler | 1,2 och 1,05 / 1,0 och 1,06 |
| ekologi | 1,5 s + 1,6·10⁻³ s × fläckpar + 1 s/M K1-celler | 65 MB/M K1-celler | 1,1 / 1,02 |
| luft (LBM) | 2 s + 2,9·10⁻⁷ s × 3D-celler × tidssteg × riktningar | 200 byte × 3D-celler | omätt |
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
   skyfall i 1 000 och 1 874 m, avrundad uppåt till en decimal (väggtid, eftersom tidsgränsen gäller den). (Utfallet avvek från den här
   regeln: se "Resultat 2026-12-08" nedan.)
2. `SAKERHETSMARGINAL_TID` från 1,25 till 1,1 (spridningen mellan körningar på samma maskin).
3. Kontrollera `kvot_tid` och `kvot_ram` i `traffbild-server.json`: inget fall under 1. Ligger ett minne
   under 1, höj lösarens `marginal_ram` eller `ram_mb_per_mcell` i `KALIBRERING`.
4. Lägg serverns fall i tabellerna i `tests/karna/test_e4_forhandsgranskning.py` (källa "servern") och kör dem.
Luften förblir omätt tills den är mätt i projektstorlek.

### Resultat 2026-12-08 (åtgärdsplanen etapp 4, "serverns faktor")

Mätt på servern 2026-12-08, avbildning 4c4778e, `--cpus 1 --memory 3g` (`matning-server.json`,
`matning_luft-server.json`; träffbild: `traffbild-server.json`, `--tid vagg`).

**Avvikelse från regeln ovan (punkt 1).** `TIDSFAKTOR_SERVER` är **1,0**, inte "största kvoten" (ca 1,9).
Kvoten väggtid på servern / CPU-tid på mätmaskinen per lösare: sol 1,16 (500 m), 0,95 (1 000 m); sol 2 m 1,49 (500 m), 0,95 (1 000 m), 1,02 (1 874 m); SVF 1,04 (500 m), 0,93 (1 000 m); sol 10–14 0,89 (1 874 m); VSC (vsc_fasad) 2,42 / 1,59 / 1,15 (500 / 1 000 / 1 874 m); förberäknad horisont (sol_varm) 2,00 (500 m) och 1,77 (1 000 m); skyfall statisk 2,40 / 1,84 / 1,61; ekologi 2,33 / 1,92 / 1,14; sol 1 874 m saknar mätmaskinvärde (ingen kvot). Fall under 10 s har högre kvot
eftersom barnprocessens fasta start är 2,4–2,8 s på servern (väggtiden minus jobbens egna `kortid_s`;
modellens `tid_bas_s` är 1–2 s). Motivering för 1,0: full skattning (med marginaler) ligger på eller över serverns väggtid för alla fall på 10 s eller mer; kvoterna över 1 gäller antingen små fall (fast start, 2,4–2,8 s) eller lösare vars egen `marginal_tid` redan täcker dem. En global 1,9 hade nästan dubblat de långa dagsljusjobbens
skattning och nekat jobb som ryms. Skyfalls högre kvot tas i stället av lösarens egen `marginal_tid`.

Mätkörningen använde gränserna 2 200 MB och 3 000 s (så att varje fall mättes klart); driften har
cirka 1 928 MB per jobb och 300 s per körning. Varningstexterna i `traffbild-server.json` jämför därför
mot 2 200 MB (sol 1 874 m, 1 830 MB, varnas bara där), medan tabellen nedan om utfall mot gränserna
använder driftens.

Ändringar i `src/karna/korplan.py`:
- `TIDSFAKTOR_SERVER` = 1,0 (nu mätt; kvoterna står i docstringen).
- `SAKERHETSMARGINAL_TID` 1,25 → 1,1 (spridningen mellan körningar på samma maskin).
- `KALIBRERING["vatten.statisk_fyllning"].marginal_tid` 1,1 → 1,2. Med 1,1 (och säkerhetsmarginal 1,1)
  skattas skyfall 1 000 m till 6,78 s mot 6,8 s uppmätt och 1 874 m till 20,8 s mot 19,5 s: 1,1 ligger
  alltså knappt under vid 1 000 m, och 1,2 (7,39 och 22,6 s) är minsta värde med en decimal som ligger
  på eller över båda. `vatten.dynamik` är orörd (inte mätt på servern).
- `KALIBRERING["ekologi.konnektivitet"].marginal_ram` 1,0 → 1,02: ekologi 1 874 m (150 fläckar) skattades
  488,3 MB mot 496,6 MB uppmätt; nu 498,0 MB (kvot 1,003). Övriga lösare har kvot_ram 1,01–1,41.

Skattat tid (s) och minne (MB) mot uppmätt på servern, före (marginal 1,25, skyfall 1,1, ekologi-RAM 1,0)
och efter. I parentes skattat / uppmätt. Kolumnen sista är utfallet mot serverns gränser (300 s,
1 928 MB per jobb) med de nya konstanterna.

| Sida m | Fall | Vägg s | Tid före | Tid efter | RAM MB | RAM före | RAM efter | Mot gränserna |
|---|---|---|---|---|---|---|---|---|
| 500 | skyfall | 3.6 | 3.0 (0.82) | 2.8 (0.79) | 285 | 305 (1.07) | 305 (1.07) | ryms |
| 500 | vsc | 2.9 | 4.7 (1.60) | 4.1 (1.41) | 263 | 318 (1.21) | 318 (1.21) | ryms |
| 500 | ekologi | 2.8 | 2.4 (0.87) | 2.1 (0.76) | 265 | 276 (1.04) | 282 (1.06) | ryms |
| 500 | sol | 18.6 | 27.4 (1.47) | 24.1 (1.30) | 353 | 384 (1.09) | 384 (1.09) | ryms |
| 500 | sol_2m | 5.5 | 5.9 (1.08) | 5.2 (0.95) | 274 | 306 (1.12) | 306 (1.12) | ryms |
| 500 | svf | 34.0 | 51.4 (1.51) | 45.3 (1.33) | 432 | 473 (1.09) | 473 (1.09) | ryms |
| 500 | sol_varm | 3.6 | 3.7 (1.02) | 3.2 (0.90) | 470 | 493 (1.05) | 493 (1.05) | ryms |
| 1000 | skyfall | 6.8 | 7.7 (1.13) | 7.4 (1.09) | 415 | 440 (1.06) | 440 (1.06) | ryms |
| 1000 | vsc | 4.3 | 9.6 (2.23) | 8.4 (1.96) | 336 | 374 (1.11) | 374 (1.11) | ryms |
| 1000 | ekologi | 5.0 | 4.1 (0.82) | 3.6 (0.72) | 317 | 325 (1.02) | 332 (1.04) | ryms |
| 1000 | sol | 85.8 | 177.1 (2.06) | 155.8 (1.82) | 671 | 716 (1.07) | 716 (1.07) | ryms |
| 1000 | sol_2m | 14.8 | 24.6 (1.66) | 21.7 (1.46) | 355 | 404 (1.14) | 404 (1.14) | ryms |
| 1000 | svf | 169.3 | 348.0 (2.06) | 306.2 (1.81) | 990 | 1073 (1.08) | 1073 (1.08) | nekas |
| 1000 | sol_varm | 7.6 | 6.5 (0.85) | 5.7 (0.75) | 1139 | 1193 (1.05) | 1193 (1.05) | ryms |
| 1874 | skyfall | 19.5 | 23.6 (1.21) | 22.6 (1.16) | 884 | 892 (1.01) | 892 (1.01) | ryms |
| 1874 | vsc | 10.2 | 26.2 (2.57) | 23.0 (2.26) | 397 | 562 (1.41) | 562 (1.41) | ryms |
| 1874 | ekologi | 17.8 | 31.5 (1.77) | 27.7 (1.56) | 497 | 488 (0.98) | 498 (1.00) | ryms |
| 1874 | sol | 348.7 | 782.9 (2.25) | 689.0 (1.98) | 1732 | 1830 (1.06) | 1830 (1.06) | nekas |
| 1874 | sol_2m | 55.4 | 100.4 (1.81) | 88.3 (1.59) | 618 | 731 (1.18) | 731 (1.18) | ryms |
| 1874 | sol_10_14 | 140.0 | 314.8 (2.25) | 277.0 (1.98) | 1005 | 1070 (1.06) | 1070 (1.06) | varnas |

Kraven efter ändringen: för alla serverfall med väggtid ≥ 10 s (MIN_BEDOMBAR_TIDSGRANS_S) är skattad tid
≥ uppmätt väggtid (lägsta kvot 1,16, skyfall 1 874 m), och skattat minne ≥ uppmätt för alla 20 fall
(lägsta 1,00, ekologi 1 874 m). Fall under 10 s har kvot 0,72–0,95 för skyfall 500 m, ekologi, sol_varm och
sol 2 m 500 m. Skälet är barnprocessens fasta start: den räknas en gång per körning
(`forhandsgranska`: summan av jobbens tider minus alla `tid_bas_s` plus den största) och bedöms inte under
tidsgränsen 10 s (`MIN_BEDOMBAR_TIDSGRANS_S`; `test_fasta_starttiden_raknas_en_gang_per_korning`). På
servern är starten 2,4–2,8 s mot modellens 1–2 s, så korta jobb underskattas med ca 1 s. Det nekar inget
och ryms av `VARNINGSBAND`; ändras inte här.

Mot serverns verkliga gränser (före 2026-12-11 års 2-termsmodell för dagsljus):
- **SVF 1 000 m nekades tidigare** (skattat 306 s mot gränsen 300 s) fast jobbet tog 169 s på servern.
  Kvarstående överskattning berodde på 1-termsformen (`2,5·10⁻⁹ s × cellsteg`).

### Uppdatering 2026-12-11 (Fas 1 / Etapp 4-svansen)

1. **2-termsmodell för dagsljus (`dagsljus.horisontpass`):**
   - `tid_bas_s = 2,0`, `tid_s_per_mcell = 0,1` (målcell × riktning × pass), `tid_per_enhet_s = 2,2·10⁻⁹` (cellsteg).
   - **SVF 1 000 m** skattas nu till **292,6 s < 300,0 s** (godkänns med varning mot `300 s`; servern mätte `169,3 s`, mätmaskinen `181,4 s` CPU med `ra = 231,3 s >= 181,4 s`).
   - **1 874 m sol** skattas till **647,0 s** (`ra = 511,5 s >= 508,9 s` CPU i `bench/verklig_storlek`, `kvot = 1,86` mot serverns `348,7 s`); **sol 10–14** skattas till `260,5 s` (`kvot = 1,86` mot serverns `140,0 s`); **sol 2 m 1 874 m** skattas till `88,1 s` (`kvot = 1,59` mot `55,4 s`).
2. **`vatten.dynamik` mätt på CX23-servern och lokalt (`500 / 1 000 / 1 874 m`, Stockholms 100-årsregn):**
   - Servern (`--cpus 1 --memory 3g`, `matning-server.json`):
     - `500 m`: `4,0 s` vägg (`3,5 s` CPU), `283,9 MB` RSS → skattat `3,2 s` (`0,79`), `314,0 MB` (`1,11`).
     - `1 000 m`: `8,0 s` vägg (`7,6 s` CPU), `405,3 MB` RSS → skattat `9,2 s` (`1,16`), `429,3 MB` (`1,06`).
     - `1 874 m`: `23,3 s` vägg (`21,7 s` CPU), `743,1 MB` RSS → skattat `29,5 s` (`1,27`), `815,4 MB` (`1,10`).
   - Lokalt (`matning.json`, macOS): `500 / 1 000 / 1 874 m` gav `1,4 / 3,1 / 10,3 s` CPU och `241,2 / 392,6 / 812,0 MB`.
   - `KALIBRERING["vatten.dynamik"].marginal_ram` höjd `1,0 → 1,06`: annars låg `1 000 m` på servern (`405,0` mot `405,3 MB`, `kvot_ram = 1,00`) och `1 874 m` lokalt (`769,2` mot `812,0 MB`, `kvot_ram = 0,95`) under uppmätt toppminne. Nu har samtliga serverfall (23 st) `kvot_ram >= 1,00` och samtliga serverfall `>= 10 s` `kvot_tid >= 1,16`.
3. **Kalibrering av `KALIBRERING["luft"]` mot `matning_luft-server.json` (`dx = 16 / 12 / 8 m`, 500 m, 1 riktning, numpy):**
   - `tid_bas_s = 2,0`, `tid_per_enhet_s = 2,9·10⁻⁷`, `matt_max_celler = 57 879` (antal celler vid `dx = 8 m`); **`kalibrerad = False`** behålls eftersom luft fortfarande är omätt i full projektstorlek.
   - Modellens tid (`× 1,1`): `dx = 16 m` `34,6 s` (server `33,5 s`), `dx = 12 m` `73,2 s` (server `48,65 s`), `dx = 8 m` `315,4 s` (server `132,38 s`, under `3 × 300 = 900 s`). `1 km²` med förval (`dx = 4 m`, 4 riktningar) nekas fortsatt hårt (`>> 900 s`).
