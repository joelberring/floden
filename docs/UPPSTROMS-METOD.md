# Uppströms och nedströms om projektrutan: metod P1c

Status: **förslag med prototyp, avstängd som förval** (paket P1c i spår P, fynd G2). Mätningen står i
`bench/tillrinning/README.md`, avsnitt 7. **Allt är visat på påhittade fall**, inte på någon verklig
geografi.

## Problemet i korthet

Projektens skyfall räknas i dag i en rektangel: avgränsningen plus 100 m. Kanten är ett fritt utlopp.
P1 och P1b visade på ett påhittat fall i verklig storlek att det ger för lite vatten nära
uppströmskanten (volymen −11,5 %, 79 % av vattnet saknas i de 100 m närmast kanten). Felet har två
orsaker: vatten från marken uppströms kommer inte in, och sänkor som skärs av kanten töms ut över den
fast de i verkligheten fylls. Nedströms gör den fria kanten att dämning (till exempel bakom en vall)
inte syns.

## Metoden i fem meningar

1. Hela geografin räknas en gång i full upplösning med den vanliga sänkgrafen och statiska
   fyllningen, och för varje sänka sparas tröskel, största volym, nulägets vattennivå och alla
   överfall mellan sänkor (hur många m³ som rinner från vilken sänka till vilken).
2. Ett projekts beräkningsruta skärs hydrologiskt: avgränsningen plus 100 m, utvidgad med varje damm
   som korsar kanten (nulägets vatten plus 0,3 m marginal) och med sänkor nedströms som släpper
   tillbaka vatten in, inom ett tak (300 eller 150 m); cellerna utanför blir utlopp.
3. Rutan räknas som i dag, men vattnet som enligt förberäkningen kommer utifrån läggs i den sänka
   det rinner till: regnet på sänkans avrinningsområde utanför rutan och överfallen från sänkor
   utanför.
4. Är en damm större än taket stängs kanten där, och den avskurna delen räknas netto (inflödet dit
   minus det som ligger kvar där på nulägets nivå); felet blir då hellre för mycket vatten än för lite.
5. Ett ritat förslag ändrar bara rutan, så förberäkningen räknas inte om; i dynamiken läggs
   vattnet utifrån in som extra avrinningsyta på samma sänka.

## Varför den håller (för statisk fyllning)

Statisk fyllning är fyll-och-spill på sänkornas träd. Skär man geografin längs en gräns som inte går
genom någon damm beror vattnet i rutan på omvärlden bara genom två tal per sänka: regnet på dess
avrinningsområde utanför rutan och överfallen in i den. Båda kan läsas ur en enda fyllning av hela
geografin. Vatten rinner inte uppför, så ett förslag i rutan ändrar inte överfallen uppströms.
Kontroll i förberedningen: överfallen ger exakt fyllningens magasin (alla fyra geografier, avvikelse
0,0 m³).

Två saker visade sig nödvändiga i mätningen och är med i metoden:

- **Överfall på alla nivåer**, inte bara mellan rotsänkor. Inne i en stor sänka rinner vatten över
  mellan syskon; i den flacka terrängen fyllde ett syskon utanför rutan ett syskon inne i den. Med
  bara rötternas kaskad blev 97,4 % av punkterna rätt och felet negativt; med alla överfall 100 %.
- **Dammar större än taket.** Utan stängd kant och nettoinflöde tömdes den avskurna dammen över kanten
  (volym −2,2 %, en punkt −0,31 m). Med dem: +0,1 % och högst +0,016 m.

## Resultat i korthet (påhittade fall, 116 kontrollpunkter, statisk fyllning)

| Fall | I dag: inom ±0,10 m / volym | 500 m riktig omgivning | Metoden tak 300 m | Metoden tak 150 m |
|---|---|---|---|---|
| Huvudfallet | 93,1 % / −11,5 % | 100 % / 0,0 % | 100 % / +0,1 %, högst +0,016 m | 100 % / +0,3 %, högst +0,035 m |
| Med nytt hus (förberäkning ej omräknad) | 93,1 % / −11,9 % | – | 100 % / +0,1 %, högst +0,016 m | 100 % / +0,3 %, högst +0,035 m |
| Vall uppströms | 92,2 % / −11,5 % | 100 % / 0,0 % | 100 % / 0,0 %, högst +0,017 m | 100 % / +0,1 %, högst +0,017 m |
| Flack terräng | 90,5 % / −17,7 % | 96,6 % / −4,4 % | 100 % / 0,0 %, högst +0,010 m | 100 % / +0,3 %, högst +0,035 m (en punkt i fel klass) |
| Vall nedströms | 98,3 % / −4,4 % | – | 100 % / 0,0 %, 0,000 m | samma |

Metodens fel är i alla fall positiva (mer vatten än facit) utom en punkt med −0,002 m (flack, tak
150 m). Ingen punkt är mer än en djupklass för låg. Medianfelet är 0,000 m. Riktningen vid huset: rätt
tecken i 100 % av cellerna där facit ändras mer än 0,05 m (i dag 58,9 %). Dynamiken: samma maxdjup
som statisk fyllning här, och tid till 0,1 m inom 5 min i alla 61 våta punkter (i dag var 4 punkter
torra som är våta i facit och en kom 34 min för sent).

## Vad som förberäknas per geografi (en gång per geografi och regn)

Format i prototypen (`sankgraf.uppstroms.forbered`, `floden-uppstroms-forberakning/prototyp-1`, inte
ett kontrakt), en mapp per geografi:

| Fil | Innehåll | Form |
|---|---|---|
| `ct.npy` | cell → lövsänka (−1 utlopp, −2 byggnad) | int32, geografins rutnät |
| `z.npy` | markhöjd efter öppningar (RH 2000) | float32, rutnätet |
| `vol.npy` | vatten per cell vid regnet (regn + takvatten, m³) | float32, rutnätet |
| `noder.npz` | per nod: förälder, barn, tröskel, största volym, nulägets nivå, inflöde per löv, bottencell, rot, mottagande rot; alla överfall (från, till, m³) | små arrayer |
| `meta.json` | format, rutnätets origo och cellstorlek, regnet (m), antal noder | JSON |

Storlek: 12 byte per cell plus nodtabellen (påhittade `huvud`, 11,4 M celler: 137 MB). Kostnad:
42–62 s och 2,19–2,34 GB för 11,4 M celler. **Det ryms inte säkert i ett jobb på basservern**
(gräns 2 200 MB per jobb, och celltaket 4,5 M gäller sänkgrafen). Den behöver arbetaren, eller en
uppdelning av geografin i delar som räknas i nedströmsordning med samma metod (inte byggd). En hel
kommungeografi i 1 m (tiotals miljoner celler) har inte prövats.

## Vad som räknas per projekt

1. Den hydrologiska rutan ur förberäkningen (under 1 s).
2. K1-rutorna för rutans omslutande rektangel; cellerna utanför den hydrologiska rutan blir utlopp.
3. Sänkgrafen och den statiska fyllningen som i dag, med inflödet utifrån lagt i bottencellerna.

Kostnad i huvudfallet: tak 150 m 21–25 s, 1,0–1,1 GB, 4,10 M celler (ryms); tak 300 m 27–32 s,
1,1 GB, men 4,73 M celler, alltså **över celltaket 4,5 M**. I dag: 12,5 s, 0,72 GB.

## Ett ritat förslag

Rutans sänkgraf byggs om med förslaget, som i dag; förberäkningen används oförändrad. Med P1b:s hus
gav metoden samma noggrannhet som utan hus (högst +0,016 m mot facit räknat om med huset). Om ett
förslag gör att en damm i rutan når kanten under vattenytan (läcker ut där den inte gjorde det i
nuläget) räknar lösaren cellerna och varnar (`uppstroms.lacker_vid_kanten_celler`); det hände inte
i något mätfall.

## Nedströms

En damm som korsar kanten tas med hel, så dämningen bakom en vall nära rutan kommer med; en sänka
utanför som tar emot vatten från rutan och släpper det tillbaka in tas också med. Inget nytt
randvillkor behövs i statisk fyllning. Med P1b:s vall 30–40 m nedströms: i dag −0,59 m i en sänka,
metoden 0,000 m.

## Kända svagheter

- **Bara påhittade fall.** Världen har få och stora sänkor (200–320 noder på 11 km²), gräs utan hus
  utanför rutan, blockregn och ingen avtappning. Hur metoden beter sig med verkliga höjdmodeller
  (många små sänkor, broar, kulvertar) är inte prövat.
- **Ledningsnät saknas**, som i dag. Avtappning utanför rutan räknas inte (mer vatten in).
- **Flack terräng.** Sänkgrafen skickar vattnet över den lägsta tröskeln. Förberäkningen måste göras
  på samma höjdmodell och upplösning som projektet; en annan upplösning kan byta håll (inte prövat).
- **Dammar större än taket** räknas med den avskurna delens magasin på nulägets nivå. Höjer ett förslag
  nivån där blir det för mycket vatten; sänker det nivån, för lite (inte prövat).
- **Regnet är en del av förberäkningen.** Ett annat regn kräver en ny förberäkning (överfallen
  räknas om på sekunder om grafen sparas; det gör prototypen inte).
- **Dynamik:** överfall utifrån kommer in direkt med regnet (för tidigt, åt det säkra hållet). Med
  avtappning kan det ge för högt maxdjup; inte prövat.
- **2D-lösaren** omfattas inte.
- **Celltaket** räknar hela rektangeln, också utloppscellerna utanför den hydrologiska rutan.

## E: bandet utan höjd i 2D-lösarens randinflöde

`karna.inbyggda._extrahera_uppstroms_for_k21` bygger den yttre mosaiken av K1-rutor som inte tillhör
projektet och skriver in projektfönstret (`fokus`). Delarna av projektets egna rutor utanför `fokus`
blir celler utan höjd. Kört på P1:s värld: 488 124 celler, ett 126 m brett band längs norra och
östra sidan; inget vatten från norr kan passera. Felet rättas inte här (det ändrar resultat i
2D-vägen). `tests/karna/test_uppstroms_p1c.py::test_e_yttre_mosaiken_har_hojd_i_egna_rutor_utanfor_fokus`
visar det och är markerat som förväntat fel.

## Beslut som behövs

1. **Ska metoden utvecklas vidare mot verkliga geografier?** Nästa steg vore en verklig sluttning
   (t.ex. Göteborgs exempelprojekt) med facit räknat på arbetaren. Mätningen bär inte mer än att
   metoden gav facit på de fem påhittade fallen.
2. **Nya parametrar i `vatten.statisk_fyllning` och `vatten.dynamik`** (finns i koden, avstängda;
   additiva: utan dem är resultatet byte för byte som på `main`):
   - `uppstroms_forberakning`: text, sökväg till förberäkningens mapp. Förval: saknas (= dagens beteende).
     Borde bli en indataroll med kontrollsumma i manifestet i stället för en sökväg (ändrar K20/K0).
   - `uppstroms_projektruta`: `[x0, y0, x1, y1]` i EPSG:3011 (avgränsningen + 100 m). Krävs med den förra.
   - `uppstroms_tak_m`: tal ≥ 0, förval 300. Med 300 m stoppas huvudfallet av celltaket; 150 m ryms.
   - `uppstroms_marginal_m`: tal ≥ 0, förval 0,3.
   - Kräver `persistens_faktor` utan värde och att frågans `fokus` omfattar projektrutan plus taket.
   - Nya mätvärden i resultatet när vägen används: `uppstroms` (inflöde per slag i m³, kapade dammar,
     celler i rutan, läckande kantceller). Additivt.
3. **Nytt lagrat format per geografi** (tabellen ovan): ett nytt kontrakt i `docs/DATAKONTRAKT.md`
   eller en del av geografins förberäkningar (`forberakningar` i manifestet). Inte additivt till
   något befintligt kontrakt; det är ett nytt.
4. **Var förberedningen körs:** arbetaren, eller en uppdelning per delområde (ej byggd). Den ryms inte
   säkert i basserverns jobbgräns för 11 M celler.
5. **Celltaket:** ska det räkna celler i den hydrologiska rutan (aktiva) i stället för hela
   rektangeln? Då skulle även tak 300 m rymmas (3,79 M celler i rutan; inte prövat i kärnan). Annars förval tak 150 m.
6. **Projektets fråga:** `kommuner.projekt._vatten_ruta` / `_fokus_for_skyfall` skulle sätta `fokus`
   till projektrutan plus taket och parametrarna ovan. Inte ändrat.
7. **E:** rätta bandet utan höjd i `_extrahera_uppstroms_for_k21` (ändrar 2D-resultat med
   randinflöde; facit för 2D behöver tas om).
