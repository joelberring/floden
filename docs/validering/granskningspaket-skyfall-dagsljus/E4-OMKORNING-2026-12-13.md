# Göteborg E4: omkörning av Haga och Guldheden på rutor med NMD-grönytor (2026-12-13)

- **Författare:** AI-agent (gren `claude/goteborg-e4-omkorning`, baserad på `main` @ `64a9077`)
- **Granskare:** Ej granskat ännu
- **Stickprov (människa):** Ej utfört ännu (Joel)

Fyra av de sex inaktuella K37-filerna är omkörda: `konservativ` och `smhi_lik` för Haga och Guldheden.
**Lindholmens två filer är inte omkörda** och bygger fortfarande på de gamla rutorna (se avsnitt 4).
Metodstatus och siffrorna i `README.md` är inte ändrade.

## 1. Underlag

| Område | Rutor | Lager-sha256 (K1) | Manifest-sha256 |
|---|---|---|---|
| Haga | `goteborg-test@v2` | `1eca2f410da45b1f6ddce7f0e34435d253b5711dcab3ab8697ba27f0d660f011` | `a06d86cc7d917c8d021b0c50fe45897f7a56b8623f5d917551d1eb1dffee94e7` |
| Guldheden | K1-lagret från bygget av `goteborg-guldheden@v3` | `224898caec4c7c8a9201ba09413867cd098f979fd9d48ba1fc20393c2242222b` | saknas |

- Rutorna är byggda 2026-12-13 med `main` @ `64a9077` ur nedladdad höjdmodell 2022, baskarta och läns-NMD 2018. De finns bara lokalt, inte i repot.
- Körningarna är gjorda med kodversion `30f963c7a849` (`64a9077` plus ringkontrollen i `tools/kor_om_goteborg_e4.py`).
- **Guldheden `v3` saknar manifest.** Bygget stoppade i sänkgrafen med `InstangtOmradeFel` (112 markceller saknar utloppssadel och omges delvis av celler utan höjd). K1-rutorna var då klara. Kärnans 4 rutor och de 12 ringrutorna finns alla och har 0 % NaN i `mark.tif`. Lagret angavs med `--k1-mapp`.

## 2. Före och efter

Värden ur K37-filerna före (filen i granskningspaketet) och efter omkörningen, oförändrade.

### haga / `konservativ`

Före: `057ac76b33ee-smutsig` 2026-11-29T14:28:39Z · Efter: `30f963c7a849` 2026-12-13T22:52:52Z

| Mått | Före | Efter |
|---|---:|---:|
| Genomsläpplig (%) | 0.000 | 15.400 |
| Vatten (%) | 0.070 | 11.230 |
| Infiltrerat (m³) | 0.000 | 0.000 |
| Initial (m³) | 0.000 | 0.000 |
| Avtappat (m³) | 0.000 | 0.000 |
| In (m³) | 125 839.005 | 108 582.502 |
| Max djup (m) | 10.561 | 10.561 |
| Max v (m/s) | 4.095 | 3.796 |
| Spikar >15 | 0 | 0 |
| Rel. volymfel | 3.064e-15 | 9.582e-15 |
| MIKE 21 inom ±0,05 (cell) | 0 | 0 |
| MIKE 21 inom ±0,05 (geometri) | – | 0 |

### haga / `smhi_lik`

Före: `057ac76b33ee-smutsig` 2026-11-29T14:46:09Z · Efter: `30f963c7a849` 2026-12-13T23:04:33Z

| Mått | Före | Efter |
|---|---:|---:|
| Genomsläpplig (%) | 0.000 | 15.400 |
| Vatten (%) | 0.070 | 11.230 |
| Infiltrerat (m³) | 0.000 | 10 224.804 |
| Initial (m³) | 14 069.016 | 9 495.295 |
| Avtappat (m³) | 0.000 | 0.000 |
| In (m³) | 180 660.381 | 184 920.708 |
| Max djup (m) | 15.693 | 15.693 |
| Max v (m/s) | 3.994 | 3.665 |
| Spikar >15 | 0 | 0 |
| Rel. volymfel | 1.205e-14 | 3.138e-14 |
| MIKE 21 inom ±0,05 (cell) | 0 | 0 |
| MIKE 21 inom ±0,05 (geometri) | – | 0 |

### guldheden / `konservativ`

Före: `057ac76b33ee-smutsig` 2026-11-29T14:29:06Z · Efter: `30f963c7a849` 2026-12-13T23:05:17Z

| Mått | Före | Efter |
|---|---:|---:|
| Genomsläpplig (%) | 0.000 | 51.990 |
| Vatten (%) | 0.000 | 0.150 |
| Infiltrerat (m³) | 0.000 | 0.000 |
| Initial (m³) | 0.000 | 0.000 |
| Avtappat (m³) | 0.000 | 0.000 |
| In (m³) | 93 760.819 | 83 602.607 |
| Max djup (m) | 12.455 | 12.455 |
| Max v (m/s) | 3.924 | 3.686 |
| Spikar >15 | 0 | 0 |
| Rel. volymfel | 1.552e-16 | 4.003e-15 |
| MIKE 21 inom ±0,05 (cell) | 1 | 2 |
| MIKE 21 inom ±0,05 (geometri) | – | 3 |

### guldheden / `smhi_lik`

Före: `057ac76b33ee-smutsig` 2026-11-29T14:46:26Z · Efter: `30f963c7a849` 2026-12-13T23:14:48Z

| Mått | Före | Efter |
|---|---:|---:|
| Genomsläpplig (%) | 0.000 | 51.990 |
| Vatten (%) | 0.000 | 0.150 |
| Infiltrerat (m³) | 0.000 | 33 211.976 |
| Initial (m³) | 15 479.226 | 7 251.934 |
| Avtappat (m³) | 0.000 | 0.000 |
| In (m³) | 156 165.386 | 147 883.756 |
| Max djup (m) | 18.510 | 18.510 |
| Max v (m/s) | 3.905 | 3.554 |
| Spikar >15 | 0 | 0 |
| Rel. volymfel | 7.653e-15 | 2.804e-15 |
| MIKE 21 inom ±0,05 (cell) | 1 | 2 |
| MIKE 21 inom ±0,05 (geometri) | – | 3 |

### Att tänka på vid läsning

- **Skillnaden är inte bara rutornas.** Före-filerna är körda med `057ac76b33ee-smutsig`, så även koden har ändrats. Effekterna är inte separerade här.
- **MIKE 21-träffen som tillkom i Guldheden (cell, 1 till 2) är `guldheden_guldhedsgatan_innergard`.** Punkten låg tidigare på ett byggnadstak och flyttades 4,1 m den 2026-12-03 (`SKYFALL-A13-UPPDATERING.md`, avsnitt 1c). Träffen är därför inte ett mått på att de nya rutorna ger bättre djup.
- "Geometri" saknas i före-filerna eftersom måttet infördes 2026-12-03.
- Haga har inga djuppunkter att jämföra med (0 utvärderade), så 0 träffar är inte ett underkänt resultat.

## 3. Kontrollkörning av rutorna (`mike21_matchad`)

De nya rutorna kontrollkördes mot de befintliga `mike21_matchad`-filerna från 2026-12-03. Kontrollfilerna är inte incheckade.

| Mått (2026-12-03 → nya rutor) | Haga | Lindholmen (`v2`) | Guldheden |
|---|---|---|---|
| Vatten (%) | 11,23 → 11,23 | 10,83 → 10,83 | 0,15 → 0,15 |
| Genomsläpplig (%) | 15,40 → 15,40 | 22,27 → 22,27 | 51,99 → 51,99 |
| Infiltrerat (m³) | 3 952,3 → 3 952,3 | 1 724,8 → 1 724,8 | 13 301,4 → 13 301,3 |
| Max djup (m) | 10,540 → 10,540 | 6,055 → 6,055 | 12,434 → 12,434 |
| Max hastighet (m/s) | 3,505 → 3,503 | 2,282 → 2,284 | 3,450 → 3,446 |
| Randinflöde (m³) | 29 612 → 29 935 (+1,1 %) | 20 171 → 18 433 (−8,6 %) | 11 396 → 11 368 (−0,2 %) |
| Totalt in (m³) | 97 803 → 98 126 (+0,3 %) | 88 361 → 86 623 (−2,0 %) | 79 586 → 79 559 (−0,03 %) |
| MIKE 21-träffar (cell / geometri) | 0 / 0, oförändrat | 0 / 2, oförändrat | 2 / 3, oförändrat |

- **Hagas +1,1 % i randinflöde är inte förklarat.** Antalet inflödespunkter är 64 mot 62. Koden från 2026-12-03 (`2ff1d26`) ger samma randinflöde på de nya rutorna, så skillnaden följer rutorna och inte koden.

## 4. Öppet: Lindholmen

`goteborg-lindholmen@v2` (manifest `ea8eb1ad582bdef8a880840ad1680eaa09a0790a1b2ed48c0cca6d2deabfa597`) används inte. Området slutar 148 m innanför ringrutornas norra kant. I den remsan är 9,7 % av ytan byggnad mot 17,8 % i `v1`, och randinflödet blir 8,6 % lägre än i filen från 2026-12-03. Klippningen är den troliga orsaken, men det är inte bekräftat med en ny körning. Lindholmen behöver rutor som täcker hela ringen innan `konservativ` och `smhi_lik` körs om.

Ringkontrollen i `tools/kor_om_goteborg_e4.py` stoppar om en ringruta saknas. Den upptäcker inte en ringruta som finns men är klippt.
