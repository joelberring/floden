# Mätfall: tillrinning uppströms (paket P1, fynd G2)

Underlag för Joels beslut om hur långt uppströms skyfallet ska räknas. Det här är **bara en mätning**:
inga lösare, kontrakt eller beslut är ändrade. Mätskriptet skriver frågor med större `fokus`
(beräkningsruta) och kör dem på serverns väg.

```
PYTHONPATH=src python bench/tillrinning/generera.py    # ca 2 min, skriver bench/tillrinning/data/ (inte i git, ca 120 MB)
PYTHONPATH=src python bench/tillrinning/matning.py     # alla 14 fall, ca 25 min; skriver matning.json
PYTHONPATH=src python bench/tillrinning/matning.py --fall statisk_upp500 dynamik_upp500
PYTHONPATH=src python bench/tillrinning/matning.py --bara-jamfor
```

Bygg `rust/sankgraf_karna` först, som för `bench/verklig_storlek`.

## 1. Var bufferten tas fram och var den faller bort

Rader avser `main` @ `2c9b1e1`.

**Där bufferten tas fram (mappningen av en geografi).**

- `src/geografi/mappa.py` rad 573: startbufferten är dagsljusets påverkansradie
  (`hojd_max_m / tan(h_min_grader)`).
- `src/geografi/mappa.py` rad 252–287, `_tillrinning_for_kärna`: räknar tillrinningsområdet uppströms
  kärnan med `geografi.tillrinning.tillrinning_uppstroms`. Funktionen fyller sänkor och följer
  brantaste lutningen (priority-flood + D8) på en nedsamplad höjdmodell (`tillrinning_cell_m`, 2 m i
  kommunfilerna). Resultatet är avståndet från kärnans kant till tillrinningsområdets yttersta cell,
  per sida. Bara det största värdet sparas (`krav_buffert_m`).
- `src/geografi/mappa.py` rad 946–961: om tillrinningsområdet når kanten av det hämtade området vidgas
  bufferten (minst 100 m eller 50 % per varv, högst `max_buffert_m`) och allt hämtas om. Räcker inte
  heller största bufferten blir det en varning.
- Storlek: `max_buffert_m = 1500.0` i `data/kommuner/stockholm.toml` (rad 43) och för alla fyra
  geografier i `data/kommuner/goteborg.toml` (rad 84–102).
- Det som sparas i manifestet: `buffert.skyfall_tillrinning_krav_m`, `buffert.vald_m`,
  `buffert.tillrinning_nar_kanten` (rad 1602–1609) och `forberakningar.tillrinning` (rad 1639).
  Geografins K1-rutor täcker alltså kärnan plus den valda bufferten.

**Där den faller bort (projektet och skyfallskedjan).**

1. När ett projekt skapas: `src/kommuner/projekt.py` rad 584 sätter
   `vatten_ruta = _vatten_ruta(avgransning, gransen, kommun.lantmateriet.kontext_m)`, alltså
   avgränsningen plus `kontext_m` (100 m i både `stockholm.toml` rad 55 och `goteborg.toml`), klippt
   till geografin. Den sparas som `vatten_ruta_3011` (rad 634). `krav_buffert_m` läses inte. Om den
   förberäknade tillrinningen når geografins kant blir det bara en varning i projektet (rad 601–605).
2. När skyfallsfrågan skrivs: `_fokus_for_skyfall` (rad 308–349) gör `vatten_ruta_3011` till
   frågans `fokus` (rad 840).
3. I körplanen: `karna.korplan.planera` tar bara med K1-rutor som överlappar `fokus`
   (`_overlappar_fokus`, `src/karna/korplan.py` rad 287–290 och 316–325).
4. I lösaren: `_bygg_sankgraf_for_rutor` (`src/karna/inbyggda.py` rad 1541–1548) beskär mosaiken till
   `fokus` med `_beskar_mosaik_till_fokus` (rad 1268–1313). Beskärningens kant blir sänkgrafens rand,
   alltså ett fritt utlopp. Det gäller både `vatten.statisk_fyllning` och `vatten.dynamik` (båda
   anropar `_bygg_sankgraf_for_rutor`). Därefter stoppar `kontrollera_sankgraf_celler` (rad 1046 och
   1553) allt över celltaket `FLODEN_MAX_SANKGRAF_CELLER`, som är 4 500 000 celler som förval
   (compose-filen lämnar variabeln tom).

Vatten från marken mellan `avgränsning + 100 m` och `avgränsning + krav_buffert_m` kommer alltså
aldrig in i beräkningen, fast höjddatan finns i geografin. Ett beslut om "hur långt uppströms" ändrar
i praktiken steg 1 (eller 2): hur stor `vatten_ruta_3011`/`fokus` blir. Det påverkar också celltaket i
steg 4.

## 2. Mätfallet (`generera.py`)

- **Projektområdet** är samma påhittade område som i `bench/verklig_storlek`: 1 874 × 1 874 m, 1 m-celler
  (3 511 876 celler), samma frö, gator, 356 hus, skog och 60 sänkor. Fallet `0` räknar precis den rutan.
  Den motsvarar **dagens beräkningsruta**, alltså avgränsningen plus 100 m i ett verkligt projekt.
  "Kärnan" (området minus 100 m runt om) motsvarar ungefär avgränsningen.
- **Omgivningen**: 1 500 m påhittad terräng runt om (i hela 500 m-rutor blir det 1 500–1 626 m), byggd
  som K1-mosaik med 10 × 10 rutor om 500 m utan överlapp (25 miljoner celler). Grundlutningen fortsätter
  utåt: marken stiger 4 promille mot norr och 2 promille mot väster. Norr och väster är uppströms. På den
  ytan ligger mjukt brus (2 m, våglängd ca 250 m) och 120 sänkor (0,3–2 m), båda inmjukade över de första
  200 m så att området är oförändrat. Omgivningen är gräs utan hus och träd.
- **Geografins egen tillrinningsfunktion** på 10 m-celler säger för det här fallet: `krav_buffert_m`
  1 626 m (norr 1 626, väster 1 500, öster 156, söder 30) och `nar_kanten` sant. Det betyder att
  tillrinningsområdet når kanten av den påhittade världen, precis som när mappningen stannar vid
  1 500 m. Ytan utanför området som rinner till det är 0,37 km² inom 100 m, 1,79 km² inom 500 m och
  5,23 km² inom 1 500 m. Området självt är 3,51 km².
- **Varianter** (frågans `fokus`): `0`; `upp100`, `upp500`, `upp1500` (bara mot norr och väster, alltså
  uppströms); `runt100`, `runt500`, `runt1500` (åt alla håll, som "avgränsning + `krav_buffert_m`" i G2:s
  åtgärdsförslag). Lösarna är `vatten.statisk_fyllning` och `vatten.dynamik` med Stockholms förval
  (Stockholmsregn 2024, 100 år, 360 min, klimatfaktor 1,4, 84,4 mm, takvatten).

## 3. Hur det mäts (`matning.py`)

- Varje fall körs kallt (ny mellanprocess, tom cache) genom `webb.subproc_kor.kor_fraga_i_barnprocess`
  med serverns gränser: 2 200 MB, 300 s och celltaket 4 500 000. Slår en gräns till körs fallet om
  "utan gräns": 3 600 s, celltak 200 000 000 och RSS-tak 5 000 MB. RSS-taket är där för att
  mätmaskinen har 8 GB och delas med andra.
- Toppminnet är kärnans `ru_maxrss` (MB = 2^20 byte). Tiden är väggklockan för barnprocessen.
  CPU-tiden (user + sys) sparas också. Om väggtiden är mer än 1,4 gånger CPU-tiden upprepas fallet en
  gång. Tabellen visar då den andra mätningen. Båda står i `matning.json`.
- Resultatet (`max_djup.tif`) skärs ut till projektområdet och jämförs med fallet `0` för samma lösare.
  Volymen är summan av djupen gånger 1 m². Som kontrollpunkter används de 60 påhittade sänkornas mitt,
  och för varje punkt läses största djup inom ±15 m.

## 4. Resultat 2026-12-04

**Mätt på:** molnsandlåda med 2 kärnor (Intel Xeon 2,1 GHz), 8 024 MB RAM, ingen swap, Python 3.13.18,
numpy 2.1.3, commit `2c9b1e1`. **Inte på servern** (CX23, Python 3.12). Maskinen **delades med andra
agenter** som körde tester (belastningen var 2,5–5,8 på 2 kärnor). Väggtiderna är därför osäkra. CPU-tiden
är stabilare. **Fallet är syntetiskt**: hur mycket resultatet ändras beror helt på den påhittade
omgivningen, särskilt på hur mycket vatten dess sänkor håller kvar.

Statisk fyllning och dynamik gav **samma maxdjup cell för cell** i alla sju varianter, och samma
`ut_m3` till nio siffror. Regnet är ett blockregn utan avtappning, och dynamikens maxdjup blir då
slutfyllningen. Därför finns bara en tabell för resultatändringen.

### Kostnad

"Ryms på basservern" betyder att celltaket (4,5 M celler), RAM-gränsen (2 200 MB) och tidsgränsen
(300 s) alla klaras, mätt på den här maskinen. Tid och minne för fall som stoppades av celltaket kommer
från körningen utan gräns.

| Variant | Celler | Statisk: tid (CPU) | Statisk: toppminne | Dynamik: tid (CPU) | Dynamik: toppminne | Ryms på basservern? |
|---|---:|---:|---:|---:|---:|---|
| `0` (i dag) | 3 511 876 | 15,2 s (14,8) | 827 MB | 23,4 s (22,5) | 724 MB | ja |
| `upp100` | 3 896 676 | 17,8 s (17,3) | 901 MB | 28,1 s (22,3) | 763 MB | ja |
| `runt100` | 4 301 476 | 19,2 s (18,6) | 965 MB | 37,8 s (27,2) | 813 MB | ja (96 % av celltaket) |
| `upp500` | 5 635 876 | 24,5 s (23,8) | 1 231 MB | 48,1 s (37,7) | 1 057 MB | **nej: celltaket** (stopp efter 2–3 s) |
| `runt500` | 8 259 876 | 42,2 s (34,6) | 1 665 MB | 75,8 s (57,9) | 1 347 MB | **nej: celltaket** |
| `upp1500` | 11 383 876 | 56,7 s (52,9) | 2 297 MB | 150,5 s (76,9) | 1 879 MB | **nej: celltaket**; statisk även över 2 200 MB |
| `runt1500` | 23 755 876 | 117,5 s (103,5) | 4 263 MB | 205,0 s (155,5) | 3 288 MB | **nej: celltaket och RAM** (båda över 2 200 MB och över containerns 3 GB) |

- Tidsgränsen 300 s nåddes inte i något fall på den här maskinen. Dynamik `runt1500` tog 205–272 s
  vägg (155 s CPU) på den belastade maskinen, alltså nära gränsen.
- Både tid och minne växer ungefär linjärt med antalet celler. Statisk fyllning tar ca 4,4 s CPU och
  ca 170 MB per miljon celler över en bas på ca 230 MB. (Det är en avläsning ur tabellen, inte en
  anpassad modell.)
- Förhandsgranskningen (`karna.korplan.forhandsgranska`, samma anrop som i `bench/verklig_storlek`)
  godkände statisk `upp500`, `runt500` och `upp1500` samt dynamik `upp500`, som sedan stoppades av celltaket.
  Förhandsgranskningen räknar inte med celltaket. Den skattade tiden 4–6 gånger för högt (till exempel
  statisk `0`: 88 s skattat, 15 s uppmätt). Se `skattning` per fall i `matning.json`.

### Vad det ger (ändring mot `0` inne i projektområdet, statisk = dynamik)

| Variant | Maxdjup i området | Volym i området | Volym i kärnan | Våt yta > 0,1 m | Celler > 10 cm djupare | Största ökning i en cell |
|---|---:|---:|---:|---:|---:|---:|
| `0` (i dag) | 2,502 m | 221 340 m³ | 210 310 m³ | 323 972 m² | – | – |
| `upp100` | +0,132 m | +4,4 % | +2,4 % | +12 272 m² | 47 103 | 0,557 m |
| `runt100` | +0,132 m | +5,7 % | +3,4 % | +15 111 m² | 59 324 | 0,557 m |
| `upp500` | +0,250 m | +13,0 % | +5,0 % | +52 665 m² | 87 963 | 0,995 m |
| `runt500` | +0,250 m | +14,3 % | +6,0 % | +55 504 m² | 100 184 | 0,995 m |
| `upp1500` | +0,250 m | +13,0 % | +5,0 % | +52 860 m² | 88 158 | 0,995 m |
| `runt1500` | +0,250 m | +14,3 % | +6,0 % | +55 699 m² | 100 379 | 0,995 m |

Ingen cell i området blev grundare i någon variant. Kontrollpunkter (sänkornas mitt, största djup inom
±15 m):

| Punkt | Läge | `0` | `upp100`/`runt100` | `upp500` och större |
|---|---|---:|---:|---:|
| sänka 32 | 77 m från norra, 43 m från västra kanten | 1,120 m | 1,678 m | 1,678 m |
| sänka 56 | 176 m från norra, 26 m från västra kanten | 0,799 m | 1,163 m | 1,225 m |
| sänka 28 (djupaste i området) | 593 m från norra, 202 m från västra kanten | 2,502 m | 2,634 m | 2,752 m |
| sänka 47 | 96 m från södra kanten (nedströms) | 1,058 m | 1,058 (upp) / 1,154 (runt) m | 1,058 (upp) / 1,154 (runt) m |

Av de 60 sänkorna ändrades 3 (upp) och 4 (runt) med mer än 1 cm. Resten av ökningen ligger i
vattenvägar och ytor nära den norra och västra kanten. Volymen i de 200 m närmast norra kanten ökade
med 6 600–9 900 m³ och i de 200 m närmast västra kanten med 3 900–18 000 m³.

## 5. Underlag för beslutet "hur långt uppströms"

Det här bär mätningen, för **det här påhittade fallet**:

- **0 m (dagens beteende, avgränsning + 100 m).** Billigast och ryms. Med 500 m tillrinning blir volymen i
  området 13–14 % större och maxdjupet 0,25 m större än i dag. Lokalt nära uppströmskanten är det upp
  till 0,56–1,0 m lägre. Felet syns inte för användaren, bara som varning om geografins tillrinning når
  dess kant.
- **+100 m.** Kostar 11–22 % fler celler, några sekunder och 40–140 MB mer. Ryms under alla gränser för
  ett område av den här storleken: `runt100` ligger på 96 % av celltaket. Ger ungefär en tredjedel av
  den ändring som 500 m ger (volym +4,4–5,7 % mot +13–14 %, maxdjup +0,13 mot +0,25 m).
- **+500 m.** Ger här i stort sett hela effekten. `upp500` och `upp1500` skiljer sig med 44 m³ i
  området (0,02 %) och har samma maxdjup. Men 500 m kräver 5,6–8,3 M celler och **stoppas av celltaket
  4,5 M** för ett område av den här storleken. Med höjt celltak ryms tid och RAM: 1,0–1,7 GB, under 80 s
  här.
- **+1 500 m (hela bufferten).** Ger här inget mätbart utöver 500 m, eftersom omgivningens sänkor håller
  kvar vattnet längre bort. Det kostar 11–24 M celler, 1,9–4,3 GB och upp till ca 3,5 min. Runt om ryms
  det inte på basservern alls (över både jobbgränsen 2 200 MB och containerns 3 GB). Bara uppströms
  (`upp1500`) ryms dynamiken i RAM (1 879 MB) men inte den statiska fyllningen (2 297 MB).
- **Bara uppströms eller runt om.** Bara uppströms sparar 9 % (100 m), 32 % (500 m) och 52 % (1 500 m)
  av cellerna jämfört med runt om. Det ger 1,3 procentenheter mindre volym, eftersom runt om också fångar lite vatten från
  öster och söder (geografins funktion: 156 m respektive 30 m). Det kräver att bufferten väljs per sida.
  Mappningen räknar ut värdet per sida men sparar bara det största (`krav_buffert_m`).

Det här bär mätningen **inte**:

- Att 500 m räcker i verkliga projekt. Att effekten planar ut mellan 500 och 1 500 m beror på hur mycket
  den påhittade omgivningen magasinerar (120 sänkor, 2 m brus, gräs). I en brant och hårdgjord
  sluttning, som Masthugget eller Guldheden, kan tillrinning från längre bort nå fram. Effekten kan
  också vara mindre i flackare terräng.
- Tider och minne på servern. Mätningen är gjord på en annan och delad maskin, och varje fall är bara
  mätt en eller två gånger.
- Att statisk fyllning och dynamik alltid ger samma maxdjup. Här gör de det, med blockregn och utan
  avtappning.
- Projekt av annan storlek. Kostnaden skalar med `(sida + buffert)²`: ett litet projekt (500 m) med
  +500 m runt om blir 1 500 × 1 500 m = 2,25 M celler och ryms under celltaket.

Möjliga mellanvägar som mätningen inte prövar: buffert efter `krav_buffert_m` per sida (bara
uppströms), större celler i bufferten, eller tillrinningen som randinflöde (G2:s alternativ).

## 6. P1b: kan tillrinningen utanför projektrutan förenklas? (2026-12-05)

Fråga från Joel: för att räkna rätt behövs hela avrinningsområdet uppströms och helst det som händer
nedströms. Går det att förenkla en bit utanför projektområdet utan att tappa för mycket, eller
förberäkna för hela geografin så att projekten slipper räkna allt?

Det här är **bara en mätning**. Inga lösare, kontrakt eller beslut är ändrade. Skripten anropar
befintliga lösare och funktioner direkt (`bench/tillrinning/forenklat_*.py`), resultaten står i
`bench/tillrinning/forenklat.json`.

### Kort svar (för det här påhittade fallet)

- **Felet i dag sitter nära uppströmskanten.** Utan omgivning (dagens beteende) saknas 79 % av vattnet
  i de 100 m närmast norra/västra kanten och 24 % i 100–300 m. Längre in än 700 m är det inget fel alls.
- **Inget av de förenklade sätten blev lika bra som att räkna 500 m omgivning på riktigt** (P1: exakt
  samma djup som 1 500 m). De förenklade sätten antingen ändrar nästan ingenting eller ger för mycket
  vatten nära kanten.
- **`tid_area_manning` ger för mycket vatten** när det finns sänkor uppströms: den skickar in 3–7 gånger
  mer vatten än metoderna som räknar med magasin (3,2 gånger den statiska magasinsvarianten, 6,6 gånger `grov_2d` i 8 m), eftersom den inte räknar med att sänkorna uppströms håller kvar
  vatten. I 2D blev volymen i området 21 % för stor.
- **`grov_2d` ger rätt mängd vatten in** (volymen i området +1,5 %), men inte rätt djup nära kanten:
  andelen kontrollpunkter inom ±0,10 m blev nästan densamma som i dag (93 % mot 92 %). Felet byter
  tecken på några ställen (största underskattning −0,75 m, största överskattning +0,84 m).
- **Förberäkning fungerar tekniskt**: inflödet räknat en gång och sparat gav samma resultat (inom 3 mm)
  som om det räknats om efter att ett hus lagts in i projektrutan. Men det förberäknade inflödet blir
  aldrig bättre än metoden det kommer från (punkten ovan).
- **Nedströms**: en fri kant kan ge för lite vatten när något dämmer nedströms. Med en påhittad vall
  40 m söder om rutan blev en sänka 96 m från södra kanten 0,59 m för grund i dag. 2D-lösaren har ett
  randvillkor för fast vattennivå som tog bort just det felet när nivån var känd, men bara en nivå per
  körning. Statisk fyllning har inget sådant randvillkor.

### Vad som är mätt

**Fallet** är P1:s påhittade fall (samma indata, kontrollerat: dagens körning här gav exakt samma djup
som P1:s, största skillnad 0,000 m). Projektrutan är 1 874 × 1 874 m i 1 m-celler; omgivningen lutar in
mot rutan från norr och väster och har 120 sänkor och 2 m mjuka ojämnheter. Regn: Stockholms förval
(Stockholmsregn 2024, 100 år, 6 h, klimatfaktor 1,4, 84,4 mm), takvatten på, ingen avtappning.

**Två spår**, eftersom randinflöde i dag bara finns i 2D-lösaren:

1. **Statisk fyllning i 1 m** (det projektens skyfall använder; P1 visade att dynamiken ger samma maxdjup
   här). Facit B = P1:s `upp1500` (1 500 m omgivning uppströms). Randinflödet kan inte ges till statisk
   fyllning, så dess **volym** lades som extra regn i ingångscellen (det går med befintlig kod: regnet kan
   vara ett raster). Projektrutans kant är fritt utlopp i sänkgrafen, så volymen lades en cell in och
   prövades med och utan stängd kant (kanten höjd 100 m: bara i ingångscellerna, som 2D-lösaren gör,
   eller längs hela norra och västra sidan).
2. **2D-lösaren i en nedskalad värld med 8 m-celler.** 2D i 1 m går inte att mäta här: för projektrutan
   (3,5 M celler, Rust-kärnan) hann de första 1 800 s av regnets 21 600 s inte bli klara på 10 min.
   Grovt uppskattat (inte mätt) tar hela regnet 11–18 h på den här maskinen. Därför räknas alla
   2D-varianter på samma 8 m-rutnät (medelhöjd per 8 × 8 celler, inget takvatten, inga brytlinjer).
   Facit B8 = samma 2D-lösare med 1 472 m omgivning uppströms. Det jämför randvillkoren, inte hur
   bra 2D är i 1 m.

**Kontrollpunkter**: 116 punkter: de 60 sänkorna i området (flera nära uppströmskanten), ett rutnät 6 × 6
över hela rutan och 10 + 10 punkter 20 m från norra och västra kanten. I varje punkt jämförs största
djupet inom ±15 m (8 m-världen: ±16 m). Djupklasser: under 0,1 / 0,1–0,3 / 0,3–0,5 / över 0,5 m.
Medianfelet över alla punkter är 0,000 m för alla varianter (de flesta punkterna påverkas inte alls),
därför visar tabellen medianfelet bland punkterna med minst 1 cm fel (med tecken: minus = för lite vatten).

**Maskin**: molnsandlåda med 2 kärnor (Intel Xeon 2,1 GHz), 8 GB RAM, Python 3.13, commit `59cba77`.
**Delad med andra agenter** som körde tester: belastningen var 1,5–4,9 på 2 kärnor. Varje variant kördes
kallt i en egen barnprocess med serverns gränser vaktade (300 s, 2 200 MB RSS, samplat var 0,1 s) och
utan gräns om den stoppades (`forenklat_matning.py`). Samma 2D-körning tog 78 s vid låg last och 128 s
vid hög; B8 tog 258 s en gång och 429 s en annan. Tiderna är alltså osäkra, särskilt i 2D. Celltaket för
sänkgrafen (4,5 M celler) gäller kärnans väg; de statiska varianterna här har 3,5 M celler i projektkörningen.

### Resultat: statisk fyllning, 1 m (facit B = `upp1500`)

| Variant | Tid | Toppminne | Ryms på basservern | Inom ±0,10 m | Rätt djupklass | Medianfel (punkter ≥ 1 cm) | Största underskattning | Volymfel i området |
|---|---:|---:|---|---:|---:|---:|---:|---:|
| A: i dag, bara rutan, fri kant | 16 s | 725 MB | ja | 93,1 % | 96,6 % | −0,49 m (8 st) | −0,89 m | −11,5 % |
| B: facit, 1 500 m uppströms (P1) | 57 s | 2 297 MB | nej (celltak och RAM) | 100 % | 100 % | – | – | 0 |
| P1 `upp100` (100 m uppströms) | 18 s | 901 MB | ja | 96,6 % | 97,4 % | −0,38 m (5 st) | −0,89 m | −7,6 % |
| P1 `upp500` (500 m uppströms) | 25 s | 1 231 MB | nej (celltak) | 100 % | 100 % | – | 0 | 0,0 % |
| C: `tid_area_manning`-volym, fri kant | 16 s + förberäkning | 769 MB | ja | 93,1 % | 96,6 % | −0,48 m (8 st) | −0,89 m | −11,4 % |
| C: samma, stängda ingångsceller | 15 s + förberäkning | 791 MB | ja | 87,1 % | 91,4 % | +0,69 m (16 st) | −0,89 m | +44,0 % |
| C: samma, stängd norra och västra sida | 17 s + förberäkning | 798 MB | ja | 86,2 % | 92,2 % | +0,39 m (19 st) | 0,00 m | +53,4 % |
| E: förberäknad med magasin, stängda ingångar | 17 s + förberäkning | 812 MB | ja | 90,5 % | 94,0 % | +0,36 m (11 st) | −0,89 m | +13,7 % |
| E: förberäknad med magasin, stängd sida | 15 s + förberäkning | 824 MB | ja | 90,5 % | 94,8 % | +0,24 m (13 st) | −0,01 m | +18,8 % |
| A med stängda ingångar, inget inflöde | 18 s | 785 MB | ja | 94,0 % | 96,6 % | +0,16 m (7 st) | −0,89 m | −0,9 % |
| A med stängd sida, inget inflöde | 16 s | 791 MB | ja | 94,0 % | 97,4 % | +0,17 m (8 st) | −0,23 m | +3,9 % |

Förberäkningarna (görs en gång, `forenklat_inflode.py`, `forenklat_magasin.py`):

| Förberäkning | Tid | Toppminne | Ryms på basservern |
|---|---:|---:|---|
| `tid_area_manning` för 11,4 M celler omgivning (1 m) | 48 s | 2 159 MB | knappt (98 % av 2 200 MB) |
| Magasin ur facit B: B själv (57 s, 2 297 MB) + fördelning på ingångar | 57 + 13 s | 2 297 MB | nej (B ryms inte) |
| Magasin ur egen statisk fyllning på 4 m + fördelning | 15 s | 1 662 MB | ja |

E med magasin räknat på 4 m gav nästan samma resultat som med facit B (13,7 % och 19,0 % volymfel mot 13,7 % och 18,8 %, samma andelar i punkterna).

### Resultat: 2D-lösaren, nedskalad till 8 m (facit B8 = 1 472 m uppströms)

| Variant | Tid | Toppminne | Ryms på basservern | Inom ±0,10 m | Rätt djupklass | Medianfel (punkter ≥ 1 cm) | Största underskattning | Volymfel i området |
|---|---:|---:|---|---:|---:|---:|---:|---:|
| A8: bara rutan, öppna ränder | 128 s (78 s vid låg last) | 198 MB | ja | 92,2 % | 94,0 % | −0,32 m (12 st) | −0,95 m | −9,0 % |
| B8: facit | 258–429 s | 449 MB | nej (tidsgränsen slog till under last) | 100 % | 100 % | – | – | 0 |
| C8: randinflöde `tid_area_manning` | 174 s | 458 MB | ja | 88,8 % | 91,4 % | +0,17 m (18 st) | −0,75 m | +20,8 % |
| D8: randinflöde `grov_2d`, faktor 8 (yttre 64 m) | 172 s (yttre 10 s) | 451 MB | ja | 93,1 % | 95,7 % | +0,01 m (14 st) | −0,75 m | +1,5 % |
| D8: `grov_2d`, faktor 4 (yttre 32 m) | 204 s (yttre 45–48 s) | 410 MB | ja | 93,1 % | 95,7 % | −0,01 m (14 st) | −0,75 m | +1,5 % |
| D8: `grov_2d`, faktor 2 (yttre 16 m) | 471 s (yttre 348 s) | 397 MB | nej (tid) | 93,1 % | 94,8 % | −0,02 m (14 st) | −0,75 m | +1,5 % |
| E8: förberäknat `grov_2d` (faktor 4) läst från fil | 136 s (läsning 0,1 s) | 225 MB | ja | 93,1 % | 95,7 % | −0,01 m (14 st) | −0,75 m | +1,5 % |

D8 faktor 2 mättes inte med vakten (bara en direkt körning). Den yttre `grov_2d`-körningen går alltid i
Python (inte Rust), eftersom den behöver se flödet varje tidssteg. Grovt uppskattat (inte mätt) skulle
faktor 4 i den riktiga 1 m-världen (0,71 M grova celler) ta flera timmar.

### Var felen sitter

Dagens beteende (statiskt, volym i band efter avstånd från närmaste uppströmskant): 0–100 m: −18 348 av
23 276 m³ (−79 %); 100–300 m: −9 710 av 40 086 m³ (−24 %); 300–700 m: −791 m³ (−1 %); längre in: 0.
2D (8 m) ser likadant ut: −54 % och −18 % i de två första banden. De förenklade varianterna flyttar felet
men tar inte bort det: med `grov_2d` blir 0–100 m-bandet +21 % och 100–300 m −4 %. De största felen i
punkter ligger inom 300 m från norra eller västra kanten (sänka 32, 56 och kantpunkterna).

Varför förenklingarna inte räcker här: mycket av skillnaden mellan i dag och facit beror inte på
vatten som rinner in, utan på att sänkor som skärs av rutans kant töms ut över kanten i dag. Ett
inflöde i en punkt fyller inte dem. Stänger man kanten fylls de, men då också till en högre nivå än i
verkligheten där terrängen fortsätter.

### Förberäkning och ett ändrat hus

Ett påhittat hus (40 × 25 m) lades i den svacka 120 m från norra kanten där tillrinningen höjer vattnet mest.

- `tid_area_manning`: inflödet räknat med huset är **identiskt** med inflödet utan (alla 85 punkter, alla
  tidssteg). Den yttre delen behöver inte räknas om.
- `grov_2d` (8 m): inflödet ändras lite när huset finns (−1,3 % volym, största skillnad 0,09 m³/s i en
  punkt), eftersom den yttre körningen också räknar över rutan. Projektkörningen med huset och det
  **sparade** inflödet (utan hus) skiljer sig högst **3 mm** från körningen med omräknat inflöde; ingen cell
  mer än 1 cm. Huset självt ändrar 339 celler mer än 1 cm i facit. Båda förenklingarna ger 1,54 m vid
  huset mot facits 1,86 m.
- Kostnad per projektkörning med förberäkning: samma som i dag plus läsning av filen (0,1 s, 5,5 MB JSON
  för 85 punkter i 1 m). Engångskostnaden: se tabellerna.

### Volymkontroll av randinflödet

- `tid_area_manning` (1 m, 1 500 m uppströms): ytan som rinner till rutan är 4,41 km² (ingångar med minst
  500 m²). Regnet på den är 372 420 m³. Inflödad volym fram till regnets slut: 125 457 m³ (33,7 %).
  Inga förluster är inställda (ingen avtappning eller infiltration i förvalet), så hela skillnaden är
  vatten som enligt gångtiden når rutan efter regnets slut och därför klipps bort. Uppströms magasin
  räknas inte alls. 88 567 m³ kommer in från norr och 36 890 m³ från väster.
- I 2D går inflödet ihop exakt: `rand_in_m3` = planerad volym (C8: 145 670,8 m³; D8 faktor 4: 22 202,8 m³),
  volymfel ≤ 2·10⁻¹⁴.
- `grov_2d` (8 m): 22 203 m³ kommer in på 6 h, alltså 5,7 % av regnet på den uppströms ytan (4,64 km²).
  Resten ligger kvar i sänkorna uppströms eller rinner ut åt andra håll.
- Magasin ur statisk fyllning: regn på ytan 396 888 m³, kvar i sänkorna 398 066 m³; fördelat per ingång
  och avrundat uppåt till 0 där mer ligger kvar än det regnat (402 av 1 796 ingångar) blir inflödet
  39 240 m³. Att mer ligger kvar än det regnat visar att flödesfältet (D8) och sänkgrafen inte delar upp
  ytan exakt lika; fördelningen per ingång är därför ungefärlig.

Alla tre säger samma sak: i det här fallet håller omgivningens sänkor kvar det mesta av regnet, och
`tid_area_manning` (som inte räknar med det) skickar in för mycket.

### Nedströms (F)

En påhittad vall, 2 m hög och 10 m bred, 30–40 m söder om rutan över hela bredden (`forenklat_nedstroms.py`).

| Variant | Inom ±0,10 m | Största underskattning | Volymfel i området |
|---|---:|---:|---:|
| Statisk, i dag (fri kant) mot facit med 500 m nedströms och vall | 98,3 % | −0,59 m (sänka 47, 96 m från södra kanten) | −4,4 % |
| Statisk, 500 m nedströms utan vall | 99,1 % | −0,49 m | −3,2 % |
| 2D 8 m, i dag (öppna ränder) mot facit med 512 m nedströms och vall | 98,3 % | −0,23 m | −2,6 % |
| 2D 8 m, fast nivå som randvillkor på den dämda sträckan | 99,1 % | −0,23 m (en annan punkt) | −1,4 % |

Det finns ett befintligt sätt att ge nivå nedströms: 2D-lösarens `recipient_mask` med
`recipient_vattenniva_rh2000_m`. Det prövades med nivån hämtad ur facit (21,41 m på den längsta dämda
sträckan av södra kanten): sänka 47 fick 1,683 m mot facits 1,648 m (i dag 1,417 m). Begränsningar:
bara **en** nivå per körning (här fanns två dämda sträckor med 11,7 och 21,4 m, bara den ena kunde ges),
nivån gäller hela regnet från start (konservativt), och med recipient går 2D-lösaren i Python, inte Rust
(248 s här). Statisk fyllning har bara `recipient_mask` som utlopp utan nivå: där saknas randvillkoret.

### Vad mätningen inte bär

- **Fallet är påhittat.** Hur mycket vatten som når rutan beror helt på hur mycket omgivningens påhittade
  sänkor och ojämnheter håller kvar. I en brant hårdgjord sluttning utan sänkor blir `tid_area_manning`
  troligen mycket bättre (det är just magasinet den saknar) och felet i dag större. Det är inte prövat.
- **2D är mätt på 8 m, inte 1 m.** Slutsatserna om randvillkoren i 2D gäller den nedskalade världen.
- **Två planerade tilläggsfall är inte gjorda**: en vall eller viadukt uppströms som stänger inne vatten,
  och flack terräng där vattnet kan gå åt två håll. Huvudfallets 120 sänkor uppströms prövar ändå samma
  svaghet som det första (magasin uppströms).
- Tider och minne är mätta en gång per variant på en delad maskin, inte på servern.
- `vatten.dynamik` (sänkgrafens dynamik) är inte körd med inflöde; P1 visade att den ger samma maxdjup som
  statisk fyllning i det här fallet.

### Vad som skulle behöva byggas för att koppla in en förenkling i projektens skyfall

Randinflöde finns i dag **bara i 2D-lösaren** (`vatten.2d`, parametern `uppstroms_inflode`). Projektens
skyfall använder statisk fyllning och sänkgrafens dynamik, som beskär allt vid `fokus` (fri kant).

1. **Inflöde i sänkgrafen**: en källterm per cell (volym eller hydrograf) i `statisk_fyllning` och
   `vatten.dynamik`, plus stängd kant där vattnet kommer in. Mätningen här visar att det inte räcker med
   volymen: utan stängd kant rinner den ut igen, med stängd kant blir det för mycket vatten nära kanten.
2. **Om 2D ska användas i projekten**: 2D i 1 m ryms inte för en ruta av den här storleken (uppskattat
   11–18 h; webbens 2D-gräns är 250 000 celler). Den yttre `grov_2d`-körningen går bara i Python.
3. **Kärnans egen väg till randinflödet** (`_extrahera_uppstroms_for_k21`) bygger den yttre mosaiken av
   rutor som inte tillhör projektet och skriver sedan in projektfönstret. Delar av projektets egna rutor
   utanför `fokus` blir då tomma (NaN). I det här fallet är det ett 126 m brett band längs norra sidan (mellan
   rutan och omgivningen uppströms, så inget vatten från norr kan passera) och längs östra sidan. Det är läst i
   koden, inte kört; mätningen här byggde den yttre mosaiken själv. Det behöver rättas innan vägen används.
4. `grov_2d` faller tyst tillbaka till faktor 1 om projektfönstret inte ligger på hela grova celler
   (`extrahera_uppstroms_inflode`); här valdes fönstret så att det inte hände.
5. En sparad förberäkning per geografi (inflöde per projekt eller magasin per geografi) är ett nytt
   lagrat format, alltså ett kontraktsbeslut (`docs/DATAKONTRAKT.md`).

### Beslut för Joel

1. **Riktning**: fortsätta med större omgivning på riktigt (P1: 500 m uppströms gav facit, men kräver
   högre celltak eller bara uppströms sidor, 1,2 GB och 25 s här) eller utveckla förenklat randinflöde
   (punkterna ovan). Den här mätningen ger inget stöd för att randinflöde i dag är bättre än +100–500 m
   riktig omgivning för det här fallet.
2. **Om randinflöde utvecklas**: bara en metod som räknar med magasin uppströms (`grov_2d` eller en
   förberäknad statisk fyllning) gav rimlig volym här. `tid_area_manning` gav 3–7 gånger mer inflöde än de metoderna.
   Ska den användas där det finns sänkor uppströms?
3. **Förberäkning per geografi**: tekniskt möjlig (ett ändrat hus krävde ingen omräkning), men ett nytt
   lagrat format. Värt att bygga först när en metod som ger rätt djup nära kanten finns.
4. **Nedströms**: ska projekt ha en liten omgivning även nedströms, eller ska en nivå kunna anges?
   Den fria kanten gav här upp till 0,59 m för lite vatten med ett dämmande hinder 40 m nedströms.

### Köra om

```
PYTHONPATH=src python bench/tillrinning/generera.py            # som P1, data/ (inte i git)
PYTHONPATH=src python bench/tillrinning/matning.py             # P1 (facit B och A)
PYTHONPATH=src python bench/tillrinning/forenklat_inflode.py --yttre upp1500 [--hus]
PYTHONPATH=src python bench/tillrinning/forenklat_magasin.py --kalla B   # och --kalla grov4
PYTHONPATH=src python bench/tillrinning/forenklat_statisk.py --variant E_mag_ing   # osv
PYTHONPATH=src python bench/tillrinning/forenklat_2d.py --variant D8f4 --cell-m 8  # A8 B8 C8 D8f8 D8f2 E8, *_hus
PYTHONPATH=src python bench/tillrinning/forenklat_nedstroms.py --variant Sned_vall # Sned F8ned F8ned_vall F8niva
PYTHONPATH=src python bench/tillrinning/forenklat_matning.py --steg statisk         # tid och minne, kallt
PYTHONPATH=src python bench/tillrinning/forenklat_jamfor.py                         # jämförelsen mot facit
```

Rust-kärnorna (`rust/tvad_karna`, `rust/sankgraf_karna`) ska vara byggda.

## 7. P1c: förberäknad sänkgraf som yttre noder (version 2, 2026-12-05)

Metoden står i `docs/UPPSTROMS-METOD.md`. Koden: `src/sankgraf/uppstroms.py` (avstängd som förval,
nås bara med parametrarna `uppstroms_forberakning` och `uppstroms_projektruta` i
`vatten.statisk_fyllning` och `vatten.dynamik`), prototyp och mätning i `bench/tillrinning/uppstroms_*.py`,
resultat i `bench/tillrinning/uppstroms.json`. Version 1 (hydrologiskt vidgad ruta med vägg och
netto) underkändes av en oberoende granskare: när ett förslag höjde en damm utanför rutan mer än
marginalen 0,3 m blev det 0,24–0,32 m för lite vatten utan varning. Version 2 ersätter den.

**Allt nedan är visat på påhittade fall, och facit är Flodens egen statiska fyllning (eller dynamik)
av hela geografin på en gång**: det mäter att metoden ger samma svar som att räkna allt, inte att
svaret stämmer med verkligheten. Inget ledningsnät, ingen avtappning, Stockholms förvalsregn (84,4 mm).

### Fallen

- `huvud`: P1:s värld, geografi = projektrutan + 1 500 m uppströms (facit = P1:s `upp1500`).
- `huvud` + hus: P1b:s påhittade hus i rutan; facit räknat om med huset, metoden med nulägets förberäkning.
- `vall_upp`: 3 m hög vall 60–70 m norr om rutan utan trumma (stänger inne vatten uppströms).
- `flack`: terrängen norr om rutan flack (grundlutningen bort, ojämnheterna en tiondel).
- `vall_ned`: P1b:s vall 30–40 m söder om rutan; geografi = rutan + 500 m nedströms (facit = P1b:s `Sned_vall`).
- `vall_ned` + mur (granskarens typ "vattnet ut på annat ställe"): 3 m hög mur 5–8 m innanför södra
  kanten, x 600–1 200 m.
- `vall_ned` + fyllning (granskarens typ "nivån i yttre sänka ändras"): marken +1 m i ett 60 m brett
  band längs södra kanten; vattnet som stod där trycks ut och höjer dammen bakom vallen.

### Resultat: kontrollpunkter (116, P1b:s mått) och alla celler i projektrutan

Medianfelet över alla punkter är 0,000 m i alla rader. "Fel ≥ 1 cm" = medianfel med tecken bland
punkterna med minst 1 cm fel (antal). Cellfel = metoden minus facit i varje cell i projektrutan.

| Fall | Variant | Punkter inom ±0,10 m | Rätt klass | > 1 klass för låg | Fel ≥ 1 cm | Volymfel | Cellfel min / max | Celler < −0,05 m | Celler inom ±0,10 m |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| huvud | i dag | 93,1 % | 96,6 % | 3 | −0,491 m (8) | −11,5 % | −0,9954 / +0,0000 m | 94701 | 97,49 % |
| huvud | 500 m riktig omgivning | 100,0 % | 100,0 % | 0 | +0,000 m (0) | −0,0 % | −0,2992 / +0,0000 m | 262 | 99,99 % |
| huvud | metoden | 100,0 % | 100,0 % | 0 | +0,000 m (0) | −0,0 % | −0,0000 / +0,0000 m | 0 | 100,00 % |
| huvud + hus | i dag, med hus | 93,1 % | 96,6 % | 3 | −0,491 m (8) | −11,9 % | −0,9954 / +0,0000 m | 94798 | 97,49 % |
| huvud + hus | metoden, med hus (förberäkningen ej omräknad) | 100,0 % | 100,0 % | 0 | +0,000 m (0) | −0,0 % | −0,0000 / +0,0000 m | 0 | 100,00 % |
| vall_upp | i dag | 92,2 % | 95,7 % | 4 | −0,557 m (9) | −11,5 % | −0,9842 / +0,0000 m | 100595 | 97,35 % |
| vall_upp | 500 m riktig omgivning | 100,0 % | 100,0 % | 0 | +0,000 m (0) | +0,0 % | +0,0000 / +0,0000 m | 0 | 100,00 % |
| vall_upp | metoden | 100,0 % | 100,0 % | 0 | +0,000 m (0) | −0,0 % | −0,0000 / +0,0000 m | 0 | 100,00 % |
| flack | i dag | 90,5 % | 94,0 % | 5 | −0,557 m (11) | −17,7 % | −1,8539 / +0,0000 m | 120962 | 96,75 % |
| flack | 500 m riktig omgivning | 96,6 % | 97,4 % | 1 | −0,339 m (5) | −4,4 % | −0,8684 / +0,0000 m | 43500 | 99,20 % |
| flack | metoden | 100,0 % | 100,0 % | 0 | +0,000 m (0) | −0,0 % | −0,0000 / +0,0000 m | 0 | 100,00 % |
| huvud, dynamik | i dag | 93,1 % | 96,6 % | 3 | −0,491 m (8) | −11,5 % | −0,9954 / +0,0000 m | 94701 | 97,49 % |
| huvud, dynamik | 500 m riktig omgivning | 100,0 % | 100,0 % | 0 | +0,000 m (0) | −0,0 % | −0,2992 / +0,0000 m | 262 | 99,99 % |
| huvud, dynamik | metoden | 100,0 % | 100,0 % | 0 | +0,000 m (0) | −0,0 % | −0,0000 / +0,0000 m | 0 | 100,00 % |
| vall_ned | i dag | 98,3 % | 100,0 % | 0 | −0,357 m (2) | −4,4 % | −1,2113 / +0,0000 m | 29912 | 99,18 % |
| vall_ned | metoden | 100,0 % | 100,0 % | 0 | +0,000 m (0) | −0,0 % | −0,0000 / +0,0000 m | 0 | 100,00 % |
| vall_ned + mur | i dag, med mur | 98,3 % | 100,0 % | 0 | −0,358 m (2) | −4,2 % | −1,2113 / +0,0000 m | 28954 | 99,20 % |
| vall_ned + mur | metoden, med mur | 100,0 % | 100,0 % | 0 | +0,000 m (0) | −0,0 % | −0,0000 / +0,0000 m | 0 | 100,00 % |
| vall_ned + fyllning | i dag, med fyllning | 98,3 % | 100,0 % | 0 | −0,012 m (2) | −0,2 % | −0,2113 / +0,1024 m | 12649 | 99,31 % |
| vall_ned + fyllning | metoden, med fyllning | 100,0 % | 100,0 % | 0 | +0,000 m (0) | −0,0 % | −0,0000 / +0,0000 m | 0 | 100,00 % |

I benchfallen är metodens största avvikelse i någon cell 0,00000002 m. Det gäller benchfallen, inte
allmänt (se granskarens fall och svepet nedan). **Riktning** (rätt tecken på ändringen
där facit ändras mer än 0,05 m): huset i dag 58,9 %, metoden 100 %; muren i dag 80,4 %, metoden 100 %;
fyllningen i dag 75,3 %, metoden 100 %.

**Små fält i testerna** (`tests/sankgraf/test_uppstroms.py`): granskarens ränna där förslaget breddar
rännan så att dammen söder om rutan stiger (facit 0,93–0,99 m): metoden 0,000 m fel i alla celler;
en mur tvärs en dal där vattnet når en skål uppströms som inte var inkopplad: utan inkoppling bara för
mycket vatten (stängd kant) och en varning med volym, med inkoppling 0,000 m.

### Granskarens fall och slumpsvep (efter omgranskningen)

| Fall | Före rättelserna | Nu |
|---|---|---|
| (f) Sänkt kant nedanför en damm, regn 70/100/120 mm | −0,114 / −0,065 / 0 m, ingen varning | 0,0000 m |
| 4d Terrängen ändrad långt från rutan | −0,322 m, ingen varning | fel: annan markmodell |
| Slumpsvep 40 fält (`uppstroms_svep_granskare.txt`) | −0,016..+0,42 m | −0,0047..+0,054 m |

37 av 40 fält ger 0,000 m (±0,001). Överskattningar utan varning: frö 33 +0,054 m (orsaken inte
utredd), frö 38 +0,028 m, frö 27 +0,016 m. Orsaken till (f): ytor som i nuläget rinner ut ur geografin
genom rutan var inte med; ett förslag som sänker kanten fångar det vattnet. Frö 36 (+0,42 m): små
noder vid kanten stängdes mot sänkor som i själva verket är utlopp.

**Rust och Python** (`uppstroms_rust_python.py`, fält 1 000 × 1 000 m, ruta 300 × 300 m): alla fyra
kombinationer av förberäkning och skarvning ger byte för byte samma djup, och 0,000 m mot facit.

**Stor yttre sjö** (`uppstroms_sjo.py`, geografi 1 200 × 1 200 m, halva rutan under sjöns vatten,
1,07 M celler i yttre noder): projektkörningen 403 MB och 1,9 s i egen process, 0,000 m mot facit.

### Resultat: dynamik (`vatten.dynamik`, huvudfallet)

Maxdjup: se raden "huvud, dynamik" ovan. Tid till 0,1 m i kontrollpunkterna mot facit:

| Variant | Våta i båda | Våta bara i facit | Medianfel | Senast / tidigast | Inom 5 min |
|---|---:|---:|---:|---:|---:|
| i dag | 57 | 4 | 0,0 min | 34,2 / -0,2 min | 98 % |
| 500 m riktig omgivning | 61 | 0 | 0,0 min | 0,9 / -0,2 min | 100 % |
| metoden | 61 | 0 | 0,0 min | 0,0 / 0,0 min | 100 % |

### Kostnad (barnprocess med serverns vakt: 300 s, 2 200 MB RSS)

Molnsandlåda, 2 kärnor, 8 GB, delad med andra agenter (last 0,4–2,1); Rust-kärnan för sänkgrafen byggd.

| Steg | Tid och toppminne | Ryms på basservern i dag? |
|---|---|---|
| Per geografi: förberedning `huvud` (11,4 M celler) | 39,5 s (CPU 40,7 s), 2190 MB (andra körningar 40–43 s, 2 190–2 370 MB) | **Nej, inte säkert**: på eller över 2 200 MB. Kräver arbetaren eller uppdelning. |
| Per projekt: metoden, statisk | 10,0 s (CPU 10,3 s), 1623 MB | ja (3,52 M celler, under celltaket 4,5 M); minnet växer med geografins storlek |
| Per projekt: metoden, med hus | 10,0 s (CPU 10,3 s), 1623 MB | ja |
| Per projekt: metoden, dynamik | 14,3 s (CPU 14,6 s), 1626 MB | ja |
| I dag, statisk / dynamik | 12,2 s (CPU 12,4 s), 708 MB / 14,8 s (CPU 15,3 s), 720 MB | ja |

Kärnans väg (`uppstroms_karna.py`, K20-fråga med parametrarna, `kor_fraga_i_barnprocess`, celltak
4,5 M): statisk 11,1 s och dynamik 17,5 s, maxdjupet byte för byte lika med prototypens.

**Skalning** (`uppstroms_skalning.py`, påhittat brus, många små sänkor):

| Fält | Noder | Förberedning efter sänkgrafen | Projektruta | Skarvning + fyllning | Cellfel |
|---|---:|---:|---|---:|---:|
| 600 × 600 | 53872 | 0,3 s | 200 × 200 | 0,4 s | 0,0000 m |
| 1 500 × 1 500 | 339186 | 3,7 s | 500 × 500 | 3,3 s | 0,0000 m |

Slingorna över noder och överfall i Python tar inte märkbar tid vid 339 000 noder. Minnet per projekt
växer med geografins storlek (hela geografin läses för att följa flödesvägarna in i rutan).

### Förvalet och testerna

- Utan parametrarna är förvalet oförändrat: `tests/karna/test_uppstroms_p1c.py` jämför maxdjupet med
  kontrollsummor tagna på `main` @ 8cd6aef.
- `tests/sankgraf/test_uppstroms.py`: en test per del av metoden, granskarens fall (f) och ett nedskalat
  slumpsvep (16 fält: inget fält mer än 0,05 m för lågt utan varning); `tests/karna/test_uppstroms_p1c.py`
  har fall 4d. `uppstroms_mutation.py` stryker en del i taget (överfall utifrån, dubbelräkning av sänkor i
  rutan, mottagare som utlopp, dynamikens yta, ramen runt utsnittet, cellerna som rinner ut ur rutan,
  kontrollen av ringen, delningen av yttre områden, inkopplingen vid behov, ytor som rinner ut genom
  rutan, utloppsregeln, K1-kontrollen): alla tolv fäller minst ett test.

### E: bandet utan höjd i `_extrahera_uppstroms_for_k21` (2D-lösarens randinflöde)

Kört på P1:s värld med projektrutan som `fokus` (`uppstroms_e_band.py`): projektets 16 egna K1-rutor
sträcker sig till 2 000 m men `fokus` till 1 874 m. **Alla 488 124 celler** i de egna rutorna utanför
`fokus` saknar höjd i den yttre mosaiken: ett 126 m brett band längs norra och östra sidan. Inte
rättat (ändrar 2D-resultat); testet är markerat som förväntat fel.

### Köra om

```
PYTHONPATH=src python bench/tillrinning/uppstroms_metod.py forbered --geografi huvud     # vall_upp flack vall_ned
PYTHONPATH=src python bench/tillrinning/uppstroms_metod.py projekt --geografi huvud [--forslag hus|mur|fyll] [--dynamik]
PYTHONPATH=src python bench/tillrinning/uppstroms_metod.py jamforelse --geografi huvud --fall hus_facit   # idag hus_idag upp500 dyn_facit dyn_idag dyn_upp500; vall_ned: mur_facit mur_idag fyll_facit fyll_idag
PYTHONPATH=src python bench/tillrinning/uppstroms_jamfor.py
PYTHONPATH=src python bench/tillrinning/uppstroms_matning.py --steg projekt          # forbered idag
PYTHONPATH=src python bench/tillrinning/uppstroms_karna.py --losare statisk          # dynamik
PYTHONPATH=src python bench/tillrinning/uppstroms_skalning.py --n 1500 --ruta 500
PYTHONPATH=src python bench/tillrinning/uppstroms_mutation.py
PYTHONPATH=src python bench/tillrinning/uppstroms_e_band.py
PYTHONPATH=src python bench/tillrinning/uppstroms_rust_python.py
PYTHONPATH=src python bench/tillrinning/uppstroms_sjo.py
```

Förutsätter `generera.py` och P1:s och P1b:s data (`statisk_0`, `statisk_upp500`, `Sned_vall`).
