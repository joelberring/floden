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

## 6. P1b: förenklad tillrinning utanför projektrutan (pågår)

Mätningen pågår (gren `p1b-randinflode`). Skripten är `bench/tillrinning/forenklat_*.py`; resultaten
skrivs till `bench/tillrinning/forenklat.json`. Avsnittet skrivs färdigt när mätningen är klar.
