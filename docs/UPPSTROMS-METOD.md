# Uppströms och nedströms om projektrutan: metod P1c

Status: **förslag med prototyp, avstängd som förval** (paket P1c i spår P, fynd G2). Mätningen står i
`bench/tillrinning/README.md`, avsnitt 7. Version 2 (2026-12-05), efter en oberoende granskning som
underkände version 1 (se "Vad som ändrades efter granskningen").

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
3. De yttre delarna delas efter var vattnet rinner in i rutan, och gränserna mellan delarna, rutan och
   omgivningen räknas ur förberäkningens höjder; sedan byggs trädet med samma regel som sänkgrafen
   (lägsta tröskel först), så att en damm utanför kan stiga med vattnet från rutan och dämma tillbaka in.
4. Vattnet utifrån läggs på de yttre noderna: regnet på deras celler och överfallen från sänkor längre
   bort, som inte påverkas av rutan; mottagare nedströms är utlopp, eftersom deras tröskel aldrig ligger
   över den vattnet kom in över.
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
| Huvudfallet (1 500 m uppströms) | 97,5 % / ned till −1,00 m | 100 % / −0,0001..0,0000 m |
| Med nytt hus (förberäkningen inte omräknad) | 97,5 % / ned till −1,00 m | 100 % / −0,0001..0,0000 m |
| Vall uppströms | 97,4 % / ned till −0,98 m | 100 % / −0,0001..0,0000 m |
| Flack terräng | 96,8 % / ned till −1,85 m | 100 % / −0,0001..0,0000 m |
| Vall nedströms | 99,2 % / ned till −1,21 m | 100 % / 0,0000 m |
| Vall nedströms, mur i rutan (vattnet ut på annat ställe) | 99,2 % / ned till −1,21 m | 100 % / 0,0000 m |
| Vall nedströms, fyllning i rutan (dammen utanför stiger) | 99,3 % / −0,21..+0,10 m | 100 % / 0,0000 m |
| Granskarens ränna (förslag höjer dammen utanför till 0,93–0,99 m) | – | 0,0000 m (test) |
| Mur tvärs dalen, vattnet når en sänka som inte var inkopplad | – | med inkoppling 0,0000 m; utan: bara för mycket vatten, och varning (test) |

Metodens största avvikelse i någon cell är 0,11 mm (för lite), troligen avrundning. Dynamiken
(sänkgrafens, huvudfallet): samma maxdjup som facit i alla celler (största avvikelse 0,1 mm) och samma
tid till 0,1 m i alla 61 våta kontrollpunkter. Riktning vid förslagen: rätt tecken på ändringen i 100 %
av cellerna där facit ändras mer än 0,05 m (i dag 59–80 %).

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

**Ogiltigförklaring.** Förberäkningen gäller en markmodell och ett regn. Den görs om när geografins
K1-rutor ändras (ny laser, ny baskarta, ändrade öppningar eller brytlinjer); kontrollsummorna per
K1-ruta i `meta.json` gör det möjligt att se det. Vid varje projektkörning jämförs ringen av celler
runt projektrutan med förberäkningen (höjd och aktiv mark, exakt); skiljer de sig blir det fel, inte
ett tyst resultat (granskarens fall med terrängen förskjuten 3 rader stoppas). Ändringar längre bort än
ringen upptäcks inte vid körningen; därför behövs regeln ovan (eller en kontroll av K1-rutornas
kontrollsummor vid körningen, inte byggd).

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

Kostnad i huvudfallet (barnprocess med serverns vakt): 10 s (dynamik 16 s), 1,48–1,49 GB, 3,52 M celler
i rutnätet (under celltaket 4,5 M). I dag: 12 s (dynamik 15 s), 0,71–0,72 GB. Minnet går till att läsa
förberäkningens celler för de yttre sänkorna; det växer med deras utbredning, inte med rutan.

## Vad som ändrades efter granskningen

- **Fel håll rättat.** Version 1 stängde kanten i dammar på nulägets nivå plus 0,3 m; ett förslag som
  höjde en damm utanför rutan mer än så gav 0,24–0,32 m för lite vatten utan varning. Version 2 har
  ingen sådan marginal: dammarna utanför är noder som stiger med vattnet (granskarens fält: 0,000 m).
- Ingen vidgning av rutan, inget tak och ingen nettoräkning: de behövs inte när de yttre sänkorna är
  noder. Celltaket klaras därför i huvudfallet (3,52 M celler mot 4,73 M förut).
- Stängd kant bara där vattnet når en sänka som inte är inkopplad; mätvärdet `uppstroms.stangd_kant`
  visar volym, tröskel och plats, och över 1 m³ blir det en varning. Den sänkan kopplas sedan in.
- Förberäkningen bär kontrollsummor och antaganden; avvikelser ger fel (se ovan).
- Felet mäts på alla celler, inte bara kontrollpunkterna.
- Tester för varje del; ett mutationsprov (`bench/tillrinning/uppstroms_mutation.py`) stryker en del
  i taget och visar att varje strykning fäller minst ett test.

## Kända svagheter

- **Bara påhittade fall, och facit är Flodens egen modell.** Inget är prövat på verklig terräng.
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
4. **Regel för ogiltigförklaring** av förberäkningen när K1-rutorna ändras (förslag ovan), och om
   kontrollsummorna per K1-ruta ska kontrolleras vid varje körning.
5. **Var förberedningen körs:** arbetaren, eller uppdelning per delområde (ej byggd).
6. **Projektets fråga:** `kommuner.projekt._fokus_for_skyfall` skulle sätta parametrarna och `fokus`
   till projektrutan plus en cell. Inte ändrat.
7. **E:** rätta bandet utan höjd i `_extrahera_uppstroms_for_k21` (ändrar 2D-resultat med randinflöde;
   facit för 2D behöver tas om).

### Återstår innan metoden slås på

- **Prov på verklig terräng**: en öppen geografi (till exempel en av Göteborgs exempelgeografier) med
  facit från dynamisk 2D, jämfört cell för cell, och med Flodens egen fyllning av hela geografin.
  Det går inte att göra i den här miljön: geografin finns bara på servern.
- Förberedning på arbetaren och mätning av minne och tid för en hel geografi.
- Takvatten vid rutans kant, öppna recipienter och brytlinjer utanför rutan.
