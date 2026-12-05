# Uppströms och nedströms om projektrutan: metod P1c

Status: **förslag och prototyp** (paket P1c i spår P, fynd G2). Ingenting här är påslaget i Floden.
Mätningen står i `bench/tillrinning/README.md`, avsnitt 7. Mätfallet är påhittat.

## Problemet i korthet

Projektens skyfall räknas i dag i en rektangel: avgränsningen plus 100 m. Kanten är ett fritt utlopp.
P1 och P1b visade på ett påhittat fall i verklig storlek att det ger för lite vatten nära
uppströmskanten (volymen −11,5 %, 79 % av vattnet saknas i de 100 m närmast kanten). Felet har två
orsaker. Vatten från marken uppströms kommer inte in. Och sänkor som skärs av kanten töms ut över
den, fast de i verkligheten ligger kvar och fylls. Nedströms gör den fria kanten att dämning (till
exempel bakom en vall) inte syns.

## Metoden i fem meningar

1. Hela geografin räknas en gång i full upplösning som sänkgraf: varje sänka med sin volymkurva,
   sitt överfall (tröskel), sin mottagare och sitt avrinningsområde, och hur mycket vatten som
   rinner över varje tröskel vid kommunens dimensionerande regn (kaskaden).
2. Ett projekts beräkningsruta skärs hydrologiskt: avgränsningen plus 100 m, utvidgad så att den
   aldrig skär genom en sänka. En sänka som korsar kanten tas med hel upp till sin tröskel, och en
   sänka nedströms som tar emot vatten från rutan och sedan släpper det tillbaka in tas också med.
3. Rutan räknas som i dag (samma sänkgraf och samma statiska fyllning), men allt vatten som enligt
   den förberäknade kaskaden kommer utifrån läggs in i den sänka det rinner till: regnet på den del
   av sänkans avrinningsområde som ligger utanför rutan, och överfallet från sänkor utanför.
4. Ett ritat förslag ändrar bara rutan: kaskaden utanför räknas inte om, eftersom vatten inte rinner
   uppför och rutan aldrig skär genom en sänka.
5. För dynamiken kopplas samma sänkor utanför in som noder utan celler (volymkurva, tröskel,
   avrinningsyta) i rutans sänkgraf, så att de fylls och släpper vatten med rätt fördröjning.

## Varför den bör hålla

Statisk fyllning är fyll-och-spill på sänkornas träd. Ett träd för hela geografin delar sig i
oberoende delar längs gränser som inte går genom någon sänka (ingen cell under en tröskel i ett
grannträd). Inom en sådan gräns beror vattnet i rutan på omvärlden bara genom två tal per sänka:
hur mycket regn som faller på dess avrinningsområde utanför rutan och hur mycket som rinner över
trösklar utifrån in i den. Båda går att räkna en gång. Uppströms är det exakt för statisk fyllning,
eftersom vatten från rutan aldrig rinner uppströms igen. Nedströms är det exakt så länge vattnet
som lämnar rutan inte kan komma tillbaka; därför tas mottagande sänkor som släpper tillbaka med.

## Vad som förberäknas per geografi (en gång per geografi och regn)

- Sänkgrafen över hela geografin i full upplösning: cell → lövsänka (heltal per cell), och per nod
  förälder, tröskelhöjd, största volym, mottagande löv och bottencell.
- Vatten per cell (regn plus takvatten, m³) och kaskaden per rotsänka: in, kvar och ut (m³).
- Nulägets nivå per sänka (för att flagga när en kant läggs på en lägre tröskel än vattnet når).
- För dynamiken: volymkurva och avrinningsyta per nod (finns redan i sänkgrafen).

Prototypen sparar detta som en `npz` och en nodtabell (`bench/tillrinning/data/p1c/`). Kostnaden står
i README avsnitt 7.

## Vad som räknas per projekt

1. Den hydrologiska rutan ur den förberäknade grafen (ingen ny sänkgraf behövs för det).
2. Sänkgrafen för rutan som i dag, med cellerna utanför den hydrologiska kanten som utlopp.
3. Inflödet per sänka i rutan ur kaskaden (en uppslagning).
4. Statisk fyllning med inflödet lagt i sänkornas bottencell (befintlig kod: regnet får vara ett raster).
5. Dynamiken: rutans graf plus de yttre noderna som berör rutan.

## Ett ritat förslag

Huset, marken eller öppningen ritas in i rutan och rutans sänkgraf byggs om, som i dag. Den yttre
kaskaden används oförändrad. Bildar förslaget en ny damm som når rutans kant och kan rinna ut åt
ett håll där vattnet inte rann förut, flaggas det (det är då inte längre säkert att den yttre delen
är oberoende).

## Nedströms

Den fria kanten ersätts av två regler: en sänka som korsar kanten tas med hel (så dämning bakom en
vall nära rutan kommer med), och en sänka utanför som tar emot vatten från rutan och släpper det
tillbaka in tas med. Det kräver inget nytt randvillkor i lösaren. Nivårandvillkor (2D:s
`recipient_vattenniva_rh2000_m`) behövs inte för statisk fyllning; för 2D se svagheterna.

## Kända svagheter

- **Ledningsnät saknas.** Precis som i dag: avtappning utanför rutan räknas inte (mer vatten in,
  åt det säkra hållet). Vatten i ledningar som korsar kanten finns inte i modellen alls.
- **Flack terräng.** Sänkgrafen skickar vattnet åt ett håll, över den lägsta tröskeln. Ligger två
  trösklar nästan lika högt kan en liten ändring av höjdmodellen byta håll. Metoden ärver det från
  sänkgrafen; förberäkningen måste därför göras på samma höjdmodell och upplösning som projektet.
- **Stora sänkor.** En sänka som korsar kanten kan vara mycket stor (en hel dalgång). Utvidgningen
  har ett tak; slår det till läggs kanten på en lägre tröskel inne i sänkan och det flaggas om
  nulägets vatten står över den.
- **Regnet är en del av förberäkningen.** Kaskaden gäller ett regn. Ett annat regn (återkomsttid,
  klimatfaktor) kräver en ny kaskad (sekunder, grafen återanvänds).
- **Dynamik och 2D.** Sänkgrafens dynamik har ingen gångtid; metoden ger rätt magasinering och
  fördröjning men ingen strömning. 2D-lösaren omfattas inte av prototypen.
- **Förberäkningens storlek.** En geografi på flera km² i 1 m ryms inte i ett jobb på basservern
  (4 GB). Den behöver arbetaren eller en uppdelning i delar (inte byggd).

## Beslut som behövs

Fylls i efter mätningen, se avsnittet längst ned (uppdateras i PR:en).
