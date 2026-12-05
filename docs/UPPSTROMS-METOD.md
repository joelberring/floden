# Uppströms och nedströms om projektrutan: metod P1c

Status: **förslag med prototyp, avstängd som förval** (paket P1c i spår P, fynd G2). Mätningen står i
`bench/tillrinning/README.md`, avsnitt 7. Version 2 (2026-12-05), efter en oberoende granskning som
underkände version 1, med rättelser efter omgranskningen (se "Vad som ändrades efter granskningen").

**Allt är visat på påhittade fall.** Facit är Flodens egen statiska fyllning (och dynamik) av hela
geografin på en gång. Jämförelsen visar alltså att metoden ger *samma svar som att räkna allt*
(konsistens), inte att svaret stämmer med verkligheten. Noggrannheten mot verkligheten är lika god
eller dålig som Flodens sänkgraf i stort.

## Problemet i korthet

Projektens skyfall räknas i dag i en rektangel: avgränsningen plus 100 m, med fritt utlopp vid kanten.
P1 och P1b visade på ett påhittat fall att det ger för lite vatten nära uppströmskanten (volymen
−11,5 %, upp till 1,0 m för lite i enskilda celler). Vatten utifrån kommer inte in, och sänkor som skärs
av kanten töms över den. Nedströms syns inte dämning (till exempel bakom en vall).

## Metoden i fem meningar

1. Hela geografin räknas en gång i full upplösning med den vanliga sänkgrafen och statiska fyllningen,
   och det sparas vilken sänka varje cell rinner till, cellernas höjd och vatten, sänkornas träd och
   alla överfall mellan sänkor vid kommunens dimensionerande regn.
2. Ett projekt räknar sin ruta (avgränsningen plus 100 m) i full upplösning som i dag, men kanten är
   inte längre ett fritt utlopp: varje yttre sänka som rutan gränsar till kopplas in som noder utan
   celler i rutans sänkgraf, med volymkurva ur förberäkningens celler.
3. De yttre delarna delas efter var vattnet rinner in i rutan (också ytor som i nuläget rinner ut ur
   geografin genom rutan), och gränserna mellan delarna, rutan och omgivningen räknas ur
   förberäkningens höjder; sedan byggs trädet med samma regel som sänkgrafen (lägsta tröskel först),
   så att en damm utanför kan stiga med vattnet från rutan och dämma tillbaka in.
4. Vattnet utifrån läggs på de yttre noderna: regnet på deras celler och överfallen från sänkor längre
   bort, som inte påverkas av rutan; en sänka som inte är inkopplad räknas som utlopp om den tar emot
   från en inkopplad sänka, eller om dess tröskel ligger högst på kantens höjd och dess överfall inte
   leder tillbaka (den kan då inte dämma tillbaka).
5. Når vattnet en yttre sänka som inte var inkopplad stängs kanten där (vattnet stannar, mer vatten än
   facit), det blir en varning med plats och volym, och sänkan kopplas in och allt räknas om (högst tre
   varv); ett ritat förslag kräver aldrig att förberäkningen görs om.

## Varför den håller (för statisk fyllning och sänkgrafens dynamik)

Sänkgrafen är ett träd av sänkor som slås ihop vid sina trösklar i stigande ordning (Kruskal på
gränserna mellan avrinningsområden). Rutans celler kan ändras av ett förslag; allt utanför är
oförändrat. Den skarvade grafen har samma gränser som hela geografins, utom inne i rutan där
förslaget gäller: gränserna inne i rutan räknas ur rutans celler, gränserna utanför ur förberäkningens
höjder. Trädet blir därför det som hela geografin skulle ge med förslaget, och fyll-och-spill på det
är samma räkning. Det enda som tas ur nuläget är överfallen från sänkor som inte gränsar till rutan
och inte har celler i den; de får sitt vatten uppifrån och kan inte påverkas av rutan, så länge rutans
vatten inte når dem (då slår punkt 5 till).

Kontroll i förberedningen: överfallen ger exakt fyllningens magasin (alla mätfall, 0,0 m³ skillnad).

## Resultat (påhittade fall, statisk fyllning, alla celler i projektrutan)

| Fall | I dag: andel celler inom ±0,10 m / cellfel | Metoden: andel inom ±0,10 m / cellfel min..max |
|---|---|---|
| Huvudfallet (1 500 m uppströms) | 97,5 % / ned till −1,00 m | 100 % / 0,0000 m |
| Med nytt hus (förberäkningen inte omräknad) | 97,5 % / ned till −1,00 m | 100 % / 0,0000 m |
| Vall uppströms | 97,4 % / ned till −0,98 m | 100 % / 0,0000 m |
| Flack terräng | 96,8 % / ned till −1,85 m | 100 % / 0,0000 m |
| Vall nedströms | 99,2 % / ned till −1,21 m | 100 % / 0,0000 m |
| Vall nedströms, mur i rutan (vattnet ut på annat ställe) | 99,2 % / ned till −1,21 m | 100 % / 0,0000 m |
| Vall nedströms, fyllning i rutan (dammen utanför stiger) | 99,3 % / −0,21..+0,10 m | 100 % / 0,0000 m |
| Granskarens ränna (förslag höjer dammen utanför till 0,93–0,99 m) | – | 0,0000 m (test) |
| Mur tvärs dalen, vattnet når en sänka som inte var inkopplad | – | med inkoppling 0,0000 m; utan: bara för mycket vatten, och varning (test) |

I de här benchfallen är metodens största avvikelse i någon cell 0,00000002 m (avrundning). Det gäller
benchfallen, inte allmänt: se granskarens fall och slumpsvepet nedan. Dynamiken
(sänkgrafens, huvudfallet): samma maxdjup som facit i alla celler (största avvikelse 0,00000002 m) och samma
tid till 0,1 m i alla 61 våta kontrollpunkter. Riktning vid förslagen: rätt tecken på ändringen i 100 %
av cellerna där facit ändras mer än 0,05 m (i dag 59–80 %).

## Granskarens fall och slumpsvep (små påhittade fält, 400 × 400 m, ruta 100 × 100 m)

| Fall | Före rättelserna | Nu |
|---|---|---|
| Ränna, förslag höjer dammen utanför (0,93–0,99 m), version 1 | −0,24..−0,32 m, ingen varning | 0,0000 m |
| (f) Sänkt kant nedanför en damm, regn 70/100/120 mm | −0,114 / −0,065 / 0 m, ingen varning | 0,0000 m (alla regn och sänkningar) |
| 4d Terrängen ändrad långt från rutan (utanför ringen) | −0,322 m, ingen varning | fel: förberäkningen gäller en annan markmodell |
| Förskjuten terräng (3 rader) | – | fel (ringen) |
| Slumpsvep, 40 fält (`bench/tillrinning/uppstroms_svep_granskare.txt`) | −0,016..+0,42 m | −0,0047..+0,054 m; inget fält mer än 0,05 m för lågt |

I svepet ger 37 av 40 fält 0,000 m (±0,001). Tre fält, alla med förslaget "sänk rutans norra och södra
kant", ger mer vatten än facit: frö 33 +0,054 m (brant terräng, ingen stängd kant, orsaken inte utredd),
frö 38 +0,028 m och frö 27 +0,016 m (−0,005 m i en cell). Frö 36 (+0,42 m) berodde på små noder vid
kanten som stängdes mot sänkor som i själva verket är utlopp; det är rättat (regeln i punkt 4).

## Vad som förberäknas per geografi (en gång per geografi och regn)

Format i prototypen (`sankgraf.uppstroms.forbered`, `floden-uppstroms-forberakning/prototyp-3`, inte
ett kontrakt), en mapp per geografi:

| Fil | Innehåll | Form |
|---|---|---|
| `ct.npy` | cell → lövsänka (−1 utlopp, −2 byggnad) | int32, geografins rutnät |
| `z.npy` | markhöjd efter öppningar (RH 2000) | float32 |
| `aktiv.npy` | aktiv mark (inte byggnad, höjd finns) | bool |
| `vol.npy` | vatten per cell vid regnet (regn + takvatten), m³ | float32 |
| `noder.npz` | per nod: förälder, barn, tröskel, nulägets nivå, mottagande löv, rot, tröskelcell; alla överfall (från, till, m³) | små arrayer |
| `meta.json` | format, rutnät, regn, takvatten ja/nej, avtappning (0), förluster (inga), sha256 av höjd, aktiv mark och markslag, sha256 per K1-ruta (mark.tif) | JSON |

Storlek: 13 byte per cell plus nodtabellen. Kostnad (huvudfallet, 11,4 M celler): 40–43 s och
2,19–2,37 GB, alltså **i eller över basserverns gräns per jobb (2 200 MB)**: förberedningen behöver
arbetaren eller en uppdelning (inte byggd). Själva förberedningen efter sänkgrafen tar sekunder
(339 000 noder: 3,7 s).

**Ogiltigförklaring.** Förberäkningen gäller en markmodell och ett regn. Vid varje projektkörning
kontrolleras två saker, och avvikelse ger fel, inte ett tyst resultat:

1. **K1-rutorna** (`kontrollera_k1_rutor`, i kärnan före sänkgrafen): varje K1-ruta som förberäkningen
   byggdes av (sha256 av `mark.tif` i `meta.json`) måste finnas i projektets underlag (rotmapparna för
   frågans K1-rutor) med samma kontrollsumma. Undantag: rutor som överlappar projektrutan, där förslaget
   får ändra marken. Saknade eller ändrade rutor ger fel (granskarens fall 4d). Kostnad: en sha256 per
   ruta (huvudfallet 33 rutor).
2. **Ringen** runt projektrutan jämförs cell för cell (höjd och aktiv mark) med förberäkningen. Det
   täcker de rutor som överlappar projektrutan, men bara i ringen: en ändring i en sådan ruta utanför
   rutan och ringen upptäcks inte (känd lucka).

Förberäkningen görs om när geografins K1-rutor ändras (ny laser, ny baskarta, ändrade öppningar eller
brytlinjer) eller när regnet ändras.

**Antaganden som kontrolleras vid körning** (`Forberakning.kontrollera`):

- Fel: annat regn; annan cellstorlek; förberäkning utan takvatten när projektet räknar med takvatten
  (takvattnet utanför rutan saknas annars); förberäkning med avtappning eller förluster (stöds inte);
  brytlinjer utanför rutan (stöds inte i förberedningen).
- Godtas med notering, eftersom det bevisligen ger mer vatten: projektet utan takvatten men
  förberäkningen med; avtappning i projektet (ingen avtappning utanför rutan räknas).

## Vad som räknas per projekt

1. K1-rutorna för projektrutan plus en cell runt om (frågans `fokus`).
2. Rutans egna avrinningsområden och gränser (som i dag), de yttre delarna och deras gränser ur
   förberäkningen, trädet, volymkurvorna och vattnet utifrån.
3. Statisk fyllning eller sänkgrafens dynamik som i dag, med vattnet utifrån på de yttre noderna
   (`statisk_fyllning(..., extra_lov_m3=...)`, nytt valfritt argument; dynamiken via nodernas
   avrinningsyta).

Kostnad i huvudfallet (barnprocess med serverns vakt): 10 s (dynamik 14 s), 1,62 GB, 3,52 M celler
i rutnätet (under celltaket 4,5 M). I dag: 12 s (dynamik 15 s), 0,71–0,72 GB. **Minnet växer med hela
geografins storlek** (ca 140 byte per cell i geografin för att följa flödesvägarna in i rutan; 11,4 M
celler ger ca 1,6 GB), inte med rutan och inte nämnvärt med de yttre sänkornas storlek: med rutan i
kanten av en stor yttre sjö (1,07 M celler i yttre noder, halva rutan under vatten, geografi 1,44 M
celler) tog projektkörningen 403 MB och 1,9 s i egen process, utan fel. För en geografi på tiotals
miljoner celler räcker det inte på basservern; flödesvägarna in i rutan bör då förberäknas (inte byggt).

Rust- och Python-kärnan ger byte för byte samma djup i den nya vägen (fält 1 000 × 1 000 m, ruta
300 × 300 m, 11 985 noder i den skarvade grafen, alla fyra kombinationer av förberäkning och skarvning).

## Vad som ändrades efter granskningen

Efter omgranskningen (godkänd som avstängd, men två fall gav för lite vatten utan varning):

- **Sänkt kant (fall f):** orsaken var inte volymkurvan, utan att ytor som i nuläget rinner ut ur
  geografin *genom* rutan inte var med. Ett förslag som sänker kanten fångar det vattnet. Sådana ytor
  är nu yttre delar (0,000 m i alla granskarens varianter; test som faller före).
- **Terräng långt bort (4d):** kontroll av K1-rutornas kontrollsummor vid körning (fel; test).
- **Slumpsvepet:** utloppsregeln (punkt 4) rättar frö 36; varningsgränsen för stängd kant sänkt från
  1 m³ till 0,1 m³; ett nedskalat svep (16 fält) är nu ett test (inget fält mer än 0,05 m för lågt
  utan varning). Mutationsprovet har 12 strykningar; alla fäller minst ett test.

Efter den första granskningen:

- **Fel håll rättat.** Version 1 stängde kanten i dammar på nulägets nivå plus 0,3 m; ett förslag som
  höjde en damm utanför rutan mer än så gav 0,24–0,32 m för lite vatten utan varning. Version 2 har
  ingen sådan marginal: dammarna utanför är noder som stiger med vattnet (granskarens fält: 0,000 m).
- Ingen vidgning av rutan, inget tak och ingen nettoräkning: de behövs inte när de yttre sänkorna är
  noder. Celltaket klaras därför i huvudfallet (3,52 M celler mot 4,73 M förut).
- Stängd kant bara där vattnet når en sänka som inte är inkopplad; mätvärdet `uppstroms.stangd_kant`
  visar volym, tröskel och plats, och över 0,1 m³ (efter omgranskningen; förut 1 m³) blir det en varning. Den sänkan kopplas sedan in.
- Förberäkningen bär kontrollsummor och antaganden; avvikelser ger fel (se ovan).
- Felet mäts på alla celler, inte bara kontrollpunkterna.
- Tester för varje del; ett mutationsprov (`bench/tillrinning/uppstroms_mutation.py`) stryker en del
  i taget och visar att varje strykning fäller minst ett test.

## Kända svagheter

- **Bara påhittade fall, och facit är Flodens egen modell.** Inget är prövat på verklig terräng.
- **För mycket vatten i vissa fall, orsak inte utredd**: i slumpsvepet upp till +0,054 m (frö 33,
  brant terräng, förslaget sänker rutans norra och södra kant), utan varning. Åt det säkra hållet, men
  oförklarat.
- **Minnet per projekt** växer med geografins storlek (se ovan).
- **Ändringar i K1-rutor som överlappar projektrutan** upptäcks bara i ringen runt rutan.
- **Ledningsnät saknas**, som i dag. Avtappning utanför rutan räknas inte (mer vatten in).
- **Flack terräng.** Sänkgrafen skickar vattnet över den lägsta tröskeln. Förberäkningen måste göras på
  samma höjdmodell och upplösning som projektet; kontrollen av ringen fångar bara ändringar nära rutan.
- **Delningen av yttre områden** följer brantaste lutningen (fyra grannar, strikt lägre). På plana
  ytor som rinner in i rutan kan den skilja sig från sänkgrafens plattlogik; det har inte gett fel i
  mätfallen men är inte bevisat.
- **Överfall från sänkor långt bort** tas ur nuläget. Om vattnet från rutan når en sådan sänka hanteras
  det genom stängd kant och inkoppling (punkt 5); fler än tre varv ger kvarstående stängd kant och
  varning.
- **Dynamiken**: överfall från sänkor långt bort kommer in med regnet (utan fördröjning, mer vatten
  tidigt). Gav ingen skillnad i mätfallet; med avtappning är det inte prövat.
- **Takvatten vid rutans kant**: tak vars vatten hamnar i ringen räknas både i förberäkningen och i
  rutan (lite för mycket vatten). Inte mätt separat.
- **Öppna recipienter** (`recipient.tif`) och brytlinjer utanför rutan stöds inte ännu (fel, inte tyst).
- **2D-lösaren** omfattas inte.
- **Förberedningens minne**: 2,2–2,4 GB för 11 M celler; för en hel kommungeografi krävs arbetaren
  eller uppdelning. Per projekt 1,5 GB här; det växer med de yttre sänkornas utbredning.

## E: bandet utan höjd i 2D-lösarens randinflöde

`karna.inbyggda._extrahera_uppstroms_for_k21` bygger den yttre mosaiken av K1-rutor som inte tillhör
projektet och skriver in projektfönstret (`fokus`). Delarna av projektets egna rutor utanför `fokus`
blir celler utan höjd. Kört på P1:s värld: 488 124 celler, ett 126 m brett band längs norra och
östra sidan; inget vatten från norr kan passera. Felet rättas inte här (det ändrar resultat i
2D-vägen). `tests/karna/test_uppstroms_p1c.py::test_e_yttre_mosaiken_har_hojd_i_egna_rutor_utanfor_fokus`
visar det och är markerat som förväntat fel.

## Beslut som behövs

1. **Nya parametrar i `vatten.statisk_fyllning` och `vatten.dynamik`** (finns i koden, avstängda;
   additiva: utan dem är resultatet byte för byte som på `main`):
   - `uppstroms_forberakning`: text, sökväg till förberäkningens mapp. Förval: saknas (= dagens
     beteende). Bör bli en indataroll med kontrollsumma i manifestet i stället för en sökväg.
   - `uppstroms_projektruta`: `[x0, y0, x1, y1]` i EPSG:3011 (avgränsningen + 100 m). Krävs med den förra.
   - Kräver `persistens_faktor` utan värde och att frågans `fokus` omfattar projektrutan plus en cell.
   - Nytt mätvärde `uppstroms` i resultatet (inkopplade sänkor, vatten utifrån, stängd kant med volym,
     noteringar) och nya varningar. Additivt.
2. **Nytt valfritt argument `extra_lov_m3` i `sankgraf.fyllning.statisk_fyllning`** (förval None,
   oförändrat). Additivt.
3. **Nytt lagrat format per geografi** (tabellen ovan): ett nytt kontrakt i `docs/DATAKONTRAKT.md` eller
   en del av geografins förberäkningar. Inte additivt till något befintligt kontrakt; ett nytt.
4. **Regel för ogiltigförklaring** (byggd, avstängd med resten): vid körning måste varje K1-ruta i
   förberäkningen finnas i projektets underlag med samma sha256 för `mark.tif`, utom rutor som
   överlappar projektrutan, som kontrolleras i ringen runt rutan; annars fel. Förberäkningen görs om när
   geografins K1-rutor eller regnet ändras. Beslut: om regeln räcker, och om även `markslag.tif`,
   byggnader, öppningar och brytlinjer ska ha kontrollsummor per ruta.
5. **Var förberedningen körs:** arbetaren, eller uppdelning per delområde (ej byggd).
6. **Projektets fråga:** `kommuner.projekt._fokus_for_skyfall` skulle sätta parametrarna och `fokus`
   till projektrutan plus en cell. Inte ändrat.
7. **E:** rätta bandet utan höjd i `_extrahera_uppstroms_for_k21` (ändrar 2D-resultat med randinflöde;
   facit för 2D behöver tas om).

### Återstår innan metoden slås på

Slutgranskningens lista (2026-12-05):

- **Storlek:** projektkörningen läser hela geografin (uppmätt ca 600 MB bas + ca 90 byte per cell;
  1,62 GB vid 11,4 M celler). En spärr före inläsningen ger nu tydligt fel över 12 M celler
  (`FLODEN_MAX_UPPSTROMS_GEOGRAFI_CELLER`): "geografin är för stor för den här servern; flödesvägarna
  in i rutan behöver förberäknas, eller jobbet köras på arbetaren". Förberäknade flödesvägar är inte byggda.
- **Prov på verklig terräng**: en öppen geografi (till exempel en av Göteborgs exempelgeografier) med
  facit från dynamisk 2D, jämfört cell för cell. Går bara på servern.
- **Förberedningen på arbetaren**, med mätning av tid och minne för en hel kommungeografi.
- **Öppna recipienter, brytlinjer utanför rutan och takvatten vid rutans kant.**
- **Utloppsregeln** (sänka som inte är inkopplad räknas som utlopp) prövad på ett fall där facit har
  vatten i rutan; granskarens konstruerade fall hade facit 0 i rutan och skilde inte.
- **Överskattningar:** i granskarnas slumpsvep (totalt 80 fält) förekom upp till +1,1 m för mycket
  vatten *med* varning (frö 77) och upp till +0,05 m *utan* varning (frö 33, +0,054 m). Inget fält gav
  mer än 0,05 m för lite.
- **K1-kontrollen ligger i kärnan**, inte i modulen: anropas `sankgraf.uppstroms` direkt (som i
  benchskripten) kontrolleras bara ringen; granskarens fall 4d gav då −0,29 m.
