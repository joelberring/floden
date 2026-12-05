# Förhandsgranskningens kalibrering (åtgärdsplan etapp 4.1–4.2; fynd K5, T2, L6, G7)

Förhandsgranskningen (`karna.korplan.forhandsgranska`, HTTP 422 vid nekande) skattar tid och toppminne för
varje jobb före körningen. Före etapp 4 byggde skattningen på okalibrerade konstanter (celler × s/cell) och
nekade jobb som ryms: sol 1 054 s / 2 596 MB skattat mot 509 s / 1 673 MB uppmätt, VSC 500 s mot 11 s
(`bench/verklig_storlek`). Här mäts lösarna i flera storlekar, och skattningen bygger nu på mätningarna.
Alla konstanter står på ett ställe: `KALIBRERING`, `TIDSFAKTOR_SERVER` och `OSAKERHET_*` i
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

| Lösare | Tid | Minne (utöver barnprocessens 260 MB) |
|---|---|---|
| sol, SVF, horisont (kallt) | 2 s + 2,5·10⁻⁹ s × cellsteg | 50 MB/M mosaikceller + 25 MB/M K1-celler + 4 byte × riktningar × målceller |
| d:o med förberäknad horisont | 2 s + 1,5·10⁻⁸ s × riktningar × målceller | som ovan, men 5 byte × **alla** riktningar × målceller |
| VSC (fasad) | 1,5 s + 3,3·10⁻⁶ s × mosaikceller | 65 MB/M mosaikceller |
| skyfall statisk / dynamik | 1 s + 4,6 / 7,0·10⁻⁶ s × celler | 180 / 145 MB/M celler |
| ekologi | 1,5 s + 1,6·10⁻³ s × fläckpar + 1 s/M K1-celler | 65 MB/M K1-celler |
| luft (LBM) | 2 s + 8,5·10⁻⁸ s × 3D-celler × tidssteg × riktningar | 200 byte × 3D-celler |
| 2D, buller, övrigt | gamla konstanter (inte mätta) | gamla konstanter |

- **Cellsteg** = summan över solens riktningar av (målcell, strålsteg) där strålen ligger inom mosaiken, alltså
  exakt de operationer horisontpasset gör (`dagsljus.horisont.horisont_riktning_ruta`, utan dess tidiga
  avbrott). Förhandsgranskningen räknar dem ur mosaikens geometri (`dagsljus.ruta._planera_mosaik`) och
  strålens cellföljd. Solens riktningar räknas som lösaren gör (`SoltimmarAckumulator.aktiva_riktningar`):
  91 av 180 för Stockholms två datum. Har en ruta byggnader med standardhöjd körs passet två gånger (×2).
- **Celltaken** är nu kända: sänkgrafen (`FLODEN_MAX_SANKGRAF_CELLER`, 4,5 M) och dagsljusmosaiken
  (`FLODEN_MAX_DAGSLJUS_CELLER`, 4,5 M). Över taket nekas jobbet säkert (lösaren stoppar ändå).
- **Neka eller varna:** verklig tid antas ligga i [skattning / 1,5, skattning] och verkligt minne i
  [skattning / 1,15, skattning] när lösaren är mätt och jobbet ligger inom det uppmätta området. Nekas gör
  förhandsgranskningen bara när även den nedre gränsen är över (jobbet ryms säkert inte); ligger bara
  skattningen över blir det en varning. För osäkra skattningar (lösaren inte mätt, eller utanför det uppmätta
  området) är faktorn 3. Varje jobb redovisar orsaken i det nya fältet `skattning_osaker` (tomt = kalibrerad).

## Träffbild (skattat / uppmätt; tid mot CPU-tid)

`traffbild.json` (skapad av `analys.py` med konstanterna i koden). Alla kvoter ≥ 1 ("hellre lite över").

| Sida | Fall | Tid skattat / uppmätt | Kvot | Minne skattat / uppmätt (MB) | Kvot |
|---:|---|---:|---:|---:|---:|
| 500 | skyfall | 2,1 / 1,5 s | 1,43 | 305 / 265 | 1,15 |
| 500 | VSC | 2,3 / 1,2 s | 1,94 | 276 / 245 | 1,13 |
| 500 | ekologi (5 fläckar) | 1,8 / 1,2 s | 1,47 | 276 / 246 | 1,12 |
| 500 | sol | 19,0 / 16,1 s | 1,18 | 366 / 327 | 1,12 |
| 500 | sol, 2 m-celler | 4,1 / 3,7 s | 1,12 | 291 / 263 | 1,11 |
| 500 | SVF | 35,8 / 32,6 s | 1,10 | 450 / 408 | 1,10 |
| 500 | sol, förberäknad horisont | 2,7 / 1,8 s | 1,49 | 493 / 445 | 1,11 |
| 1 000 | skyfall | 5,6 / 3,7 s | 1,51 | 440 / 397 | 1,11 |
| 1 000 | VSC | 4,8 / 2,7 s | 1,78 | 325 / 318 | 1,02 |
| 1 000 | ekologi (25 fläckar) | 3,0 / 2,6 s | 1,15 | 325 / 292 | 1,11 |
| 1 000 | sol | 123 / 90 s | 1,37 | 682 / 635 | 1,07 |
| 1 000 | sol, 2 m-celler | 17,1 / 15,6 s | 1,10 | 384 / 338 | 1,14 |
| 1 000 | SVF | 242 / 181 s | 1,33 | 1 022 / 963 | 1,06 |
| 1 000 | sol, förberäknad horisont | 4,7 / 4,3 s | 1,09 | 1 193 / 1 119 | 1,07 |
| 1 874 | skyfall | 17,2 / 12,1 s | 1,42 | 892 / 851 | 1,05 |
| 1 874 | VSC | 13,1 / 8,9 s | 1,47 | 488 / 379 | 1,29 |
| 1 874 | ekologi (150 fläckar) | 22,9 / 15,6 s | 1,47 | 488 / 450 | 1,08 |
| 1 874 | sol, 2 m-celler | 69,8 / 54,2 s | 1,29 | 697 / 630 | 1,11 |
| 1 874 | sol (`bench/verklig_storlek`) | 545 / 509 s | 1,07 | 1 743 / 1 673 | 1,04 |
| 1 874 | sol 10–14 (rådet prövat) | 219 / 157 s | 1,39 | 1 019 / 945 | 1,08 |

Rådet för 1 874 m-solen (nekad: 545 s) är tidsfönstret 10–14, skattat till 219 s; uppmätt 157 s CPU
(väggtiden var 390 s på den belastade maskinen, belastning ca 7 på 2 kärnor, se servermätningen nedan).

Skyfall i `bench/tillrinning` (CPU-tid, 3,5–23,8 M celler, med formeln ovan): statisk tid 1,01–1,16 och
minne 1,01–1,08; dynamik tid 1,02–1,27 och minne 1,02–1,13.

Före etapp 4 var kvoterna för samma fall: sol 1 000 m 300 / 90 s (3,3) och 992 / 635 MB; VSC 1 874 m
500 / 8,9 s (56); skyfall 1 874 m 88 / 12 s (7,3) och 560 / 851 MB (0,66, alltså för lågt); ekologi
1 874 m 32 / 16 s och 44 / 450 MB (0,10).

Luft (`matning_luft.json`, en riktning, 500 m, numpy): dx 16, 12 och 8 m gav 1,0·10⁸, 2,3·10⁸ och
9,8·10⁸ cellsteg på 8,6, 16,4 och 65,8 s CPU, alltså 6,7–8,3·10⁻⁸ s per cellsteg. Förhandsgranskningens
rutnät och tidssteg stämmer exakt med lösarens för dessa fall (47 × 40 × 6 och 9 228 steg vid dx 16).
Ett område på 1 km² med förvalen (dx 4 m, 4 riktningar) blir ca 10⁵ s: nekas (L6). Skattningen räknas
alltid som osäker (bara grova rutnät och en riktning är mätta).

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
| sol (tid eller minne) | kortare tidsfönster; förhandsgranskningen prövar 8–16, 9–15, 10–14 och 11–13 och nämner det första som ryms, med skattning | webben: solinställningarnas start- och sluttimme; frågan: `start_timme`, `slut_timme` | 1 874 m: 10–14 skattat 219 s, uppmätt 157 s CPU (nekat utan: 509 s) |
| sol (inget fönster ryms), SVF, VSC, horisont | `cellstorlek_m = 2` i en egen fråga (K20, MCP:s `fraga_skapa`); webben kan inte ändra cellstorleken | frågan | sol 1 874 m: 509 → 54 s, 1 673 → 630 MB |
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
tidsfönster i rådet faktiskt ryms när det väljs, och att rådet beror på orsaken.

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

Sätt sedan `TIDSFAKTOR_SERVER` i `src/karna/korplan.py` till det största värdet av (serverns väggtid /
CPU-tiden här) för sol, SVF och skyfall i 1 000 och 1 874 m (avrundat uppåt till en decimal), så att
`kvot_tid` i `traffbild-server.json` blir minst 1. Ligger minneskvoterna under 1, höj respektive
`ram_mb_per_mcell` i `KALIBRERING`. Visa `skattning_osaker` för luften tills den är mätt på servern.
