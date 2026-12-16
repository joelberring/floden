<!-- GENERERAD av tools/generera_hjalp.py ur data/hjalp/*.toml. Redigera inte för hand. -->

# Hjälp – Floden

Hur du använder Floden, hur det fungerar tekniskt och vad som inte går än. Samma innehåll finns i appen under *Hjälp* (`#/hjalp`) och via MCP-verktyget `hjalp`. Källan är `data/hjalp/`; senast avstämd 2026-12-11.

Metodstatus: 18 av 18 metoder i registret är skisser och 0 är klassade som rapportmetod. Klassningen sätts bara av en människa i `data/mcp/metodstatus.toml`.

## Innehåll

- **Så använder du Floden**
  - [Kom igång](#kom-igang)
  - [Projektlistan och nytt projekt](#projektlistan-och-nytt-projekt)
  - [Projektets inställningar](#projektinstallningar)
  - [Karta & analys: kartan och ritverktygen](#kartan-och-ritverktygen)
  - [Karta & analys: att räkna](#berakna-och-fragor)
  - [Karta & analys: läsa resultatet](#lasa-resultat)
  - [Tips: skyfall](#tips-skyfall)
  - [Tips: dagsljus och sol](#tips-dagsljus)
  - [Tips: ekologi och grönytefaktor](#tips-ekologi)
  - [Tips: vind och luft](#tips-luft)
  - [Tips: buller och mikroklimat](#tips-buller-mikroklimat)
  - [Rapport](#rapport-steget)
  - [Nycklar](#nycklar-sidan)
  - [Styra Floden med AI (MCP)](#styra-med-ai)
  - [Vanliga frågor](#vanliga-fragor)
- **Så fungerar Floden**
  - [Grundprincipen: Floden räknar, AI:n äger aldrig ett tal](#teknik-grundprincip)
  - [Geografi: kommun, mappning, kärna och buffert](#teknik-geografi)
  - [Rutor, kontrakt och reproducerbarhet](#teknik-rutor-kontrakt)
  - [Projekt, förslag och scenarier](#teknik-forslag-scenarier)
  - [Frågor, körplan och körning](#teknik-fragor-korning)
  - [Skyfall: sänkgraf, dynamik och 2D](#teknik-skyfall)
  - [Dagsljus och sol](#teknik-dagsljus)
  - [Ekologi och grönytefaktor](#teknik-ekologi)
  - [Luft och termiskt mikroklimat](#teknik-luft-mikroklimat)
  - [Buller: Nord2000 och skisslösaren](#teknik-buller)
  - [Rapportkedjan: belägg, kontroll och export](#teknik-rapportkedjan)
  - [MCP-servern](#teknik-mcp)
  - [Servern och driften](#teknik-server-drift)
  - [Licenser och öppenhet](#teknik-licenser)
  - [Validering: skiss eller rapport](#teknik-validering)
- **Begränsningar just nu**
  - [Det viktigaste först: allt är skiss](#begr-viktigast)
  - [Validering och granskning](#begr-granskning)
  - [Skyfall](#begr-skyfall)
  - [Dagsljus och sol](#begr-dagsljus)
  - [Ekologi och grönytefaktor](#begr-ekologi)
  - [Luft och mikroklimat](#begr-luft)
  - [Buller](#begr-buller)
  - [Data och geografier](#begr-data)
  - [Beräkningar och server](#begr-server)
  - [Rapporter](#begr-rapporter)
  - [AI och MCP](#begr-ai-mcp)
  - [Webb och enheter](#begr-webb)
  - [Vad som är på gång](#begr-pa-gang)

## Så använder du Floden

*Avstämd 2026-12-11.* Hur du loggar in, skapar och öppnar ett projekt, ritar ett förslag, räknar och läser resultatet, och tar fram en rapport. Knapparnas namn står som i webben.

<a id="kom-igang"></a>

### Kom igång

*Gäller: Projekt.*

Floden räknar vad ett planförslag gör med skyfall, dagsljus och sol, ekologi och luft på gatunivå. Du ritar förslaget på kartan, Floden räknar läget idag och läget med förslaget, och du jämför. Alla tal kommer ur beräkningarna; ingenting uppskattas för hand eller av en språkmodell.

På servern loggar du in med ”Logga in med Google”. Floden är bara för inbjudna: saknar du konto eller projekt, be din organisations administratör om en inbjudan. Kör du Floden på din egen dator (`floden demo` och `floden webb`, sedan `http://localhost:8765`) finns ingen inloggning och resultaten ligger på din disk.

Projektet Demokvarteret är påhittat: fyra kvarter, gator och en sänka som är byggda för att visa hur Floden fungerar. Inga verkliga data och inga verkliga byggnader. Använd det för att lära dig verktygen, inte för att dra slutsatser.

- 1 Projekt: välj eller skapa ett projekt.
- 2 Karta & analys: rita förslaget, räkna och läs resultatet på kartan.
- 3 Rapport: välj ämne och frågor och skapa ett skissunderlag i Word och PDF.
- Inställningar (bredvid stegen) är projektets namn, delning och medlemmar.

**Tips**

- ”Hjälp” i sidhuvudet, bredvid kontoknappen, öppnar den här hjälpen med avsnitten för steget du står i överst.
- Stegraden överst går att klicka i. Ordmärket ”Floden” tar dig alltid tillbaka till projektlistan.
- Kontomenyn (knappen längst till höger) har Nycklar, Frågekatalog, Hjälp, Om Floden och Matematik och forskning, för administratörer Administration och för medlemmar i en organisation Förvaltning.

Källor: `webb/src/flode/adress.ts`, `webb/src/flode/huvud.ts`, `webb/src/sidor.ts`, `docs/KOM-IGANG.md`

<a id="projektlistan-och-nytt-projekt"></a>

### Projektlistan och nytt projekt

*Gäller: Projekt.*

Projektlistan visar de projekt där du har en roll. Varje rad säger om projektet är påhittat eller verkligt, vad som är beräknat, organisationen, din roll och om projektet är delat med organisationen. Första klicket på en rad visar projektet på kartan bredvid (”Visa på kartan”), andra klicket öppnar det (”Öppna projektet →”). Kartkortet har också knapparna ”Öppna projektet” och ”Projektinställningar”. Arkiverade projekt når du med länken ”Visa arkiverade”.

Ett nytt projekt skapar du med ”Nytt projekt”. Det kräver att du är superadmin, organisationsadmin eller ägare i en organisation; annars säger sidan vem du ska fråga. Lokalt utan inloggning skapas projekt i stället med `floden projekt skapa`.

- Välj ”Geografi”. Grönt på kartan är geografins giltiga kärna, streckat dess yttre gräns. ”OpenStreetMap-bakgrund” kan slås av och på.
- Under ”Rita avgränsningen”: välj ”Rektangel” (klicka två motstående hörn) eller ”Polygon” (klicka varje hörn och dubbelklicka eller tryck ”Klar”). ”Rensa” börjar om.
- En polygon avgör vad som räknas till projektet; beräkningsrutan är rektangeln runt den. Sidan visar avgränsningens yta och om den ligger inom kärnan.
- Ange ”Namn”, och ”Organisation” om du hör till flera.
- ”Synligt för organisationen” delar projektet: organisationens administratörer och ägare får utredarrätt, ledare läsrätt. Utan krysset ser bara de som har en roll i projektet det.
- Tryck ”Skapa”. Är knappen grå står skälet bredvid. När projektet är skapat är du utredare i det, och ”Öppna projektet (steg 2)” tar dig till kartan.

**Tips**

- Rollerna i ett projekt: läsare får läsa, utredare får även rita och räkna, ägare ändrar dessutom inställningarna.
- Varningar från geografin (till exempel byggnader som utelämnats) står samlade i en hopfälld lista. Läs dem innan du räknar.
- Långt från SWEREF 99 18 00:s mittmeridian ser rutorna vridna ut på kartan. Det är väntat och påverkar inte beräkningen.

Källor: `webb/src/flode/projektlista.ts`, `webb/src/flode/projektlogik.ts`, `webb/src/flode/nyttprojekt.ts`, `webb/src/flode/felhandling.ts`, `webb/src/flode/projektinstallningar-logik.ts`

<a id="projektinstallningar"></a>

### Projektets inställningar

*Gäller: Inställningar.*

”Inställningar” i sidhuvudet, eller ”Projektinställningar” i projektlistan, öppnar sidan Projektinställningar. Överst står organisationen och din roll. Har du inte rätt att ändra något kan du ändå se inställningarna.

Demokvarteret har inga inställningar: det har inga medlemmar och kan inte arkiveras eller raderas.

- Namn och synlighet: byt namn med ”Byt namn” och dela projektet med kryssrutan ”Synligt för organisationen”. Delningen ändras av projektets utredare, ägare och den som skapade det.
- Medlemmar: ändra roll eller ”Ta bort”. Bjud in med e-postadress och roll och ”Bjud in”; inbjudan tas emot när personen loggar in med den adressen. Öppna inbjudningar kan återkallas. Medlemmar ändras av projektets ägare och organisationens administratörer.
- Nya tilläggsdata tillgängliga: syns bara när geografin har fått nya lager med samma höjdmodell och byggnader. ”Aktivera nya tilläggsdata utan omräkning” behåller beräkningar och ritade förslag.
- Arkivera och radera: ”Arkivera projektet” döljer projektet i listan, ”Återställ projektet” tar tillbaka det. ”Radera projektet” kräver att du skriver projektets namn och tar bort förslag, beräkningar, rapporter, beställningar och roller. Det går inte att ångra. Bara ägaren och superadmin arkiverar och raderar.

Källor: `webb/src/flode/projektinstallningar.ts`, `webb/src/flode/projektinstallningar-logik.ts`, `webb/src/flode/huvud.ts`

<a id="kartan-och-ritverktygen"></a>

### Karta & analys: kartan och ritverktygen

*Gäller: Karta & analys.*

Steg 2 är en enda kartsida. Raden med kartlägen överst bestämmer vad du gör: ”Nuläge” visar läget idag, ”Redigera förslag” öppnar ritverktygen, och ”Efter”, ”Skillnad”, ”Svep” och ”3D” visar resultatet. Efter, Skillnad och Svep är gråa tills ett förslag är beräknat.

Till vänster på kartan ligger ämnesflikarna: Skyfall, Sol & Dagsljus, Mikroklimat, Ekologi & GYF, Vind & Luft och Buller. Varje flik har en status (Klar, Kör eller Skiss). Under det valda ämnet finns ”Kartlager” (OpenStreetMap, Höjdkurvor, Byggnader och, när de finns, Flödesvägar och Sänkor) och ”Opacitet” för analyslagret. Grundkartan väljs i en egen rad (Ren, OSM, Orto, Terräng, Höjdkurvor; bara det som finns för projektet).

Kartverktygen uppe till höger: ”Mät bredd” mäter avstånd i meter, ”Sektion” ritar en profil genom mark, hus och vatten, ”Läs av kartcentrum” (Alt+I) läser värde och markhöjd mitt i kartan, och ”Anpassa” zoomar till projektet. Panelen till höger kan döljas med pilknappen.

I ”Redigera förslag” ritar du direkt ovanpå läget idag. ”Visa nulägets vatten under” låter dig se vattnet medan du ritar.

- ”Flytta / markera” (Q): markera och dra hus, ytor och hörn.
- ”Nytt hus” (W): klicka hörnen, dubbelklicka eller tryck Enter för att avsluta. Ange ”Höjd (m)” och ”Tak” (Brutet tak, Platt tak, Sadeltak, Pulpettak, Mansardtak) i panelen.
- Markera ett befintligt hus för att ändra höjd eller välja ”Riv byggnad”.
- ”Höj / sänk mark”: rita en yta och välj en snabbändring eller ange höjden under ”Egenskaper”.
- ”Mur / vall” (E) och ”Öppning / dike”: linjer som stoppar eller släpper igenom vatten.
- ”Fri yta”: välj Hårdgjort, Vegetation eller Vatten och rita ytan.
- ”Ta bort” (Delete) tar bort det markerade. ”Ångra” (Z eller Ctrl/Cmd+Z) och ”Gör om” (Skift+Z). Medan du ritar finns ”Klar” och ”Backa”.
- Under ”Fler ▾”: Lägg till hörn, Ta bort hörn, Klipp, Slå ihop, Vänd, Förenkla, ”Fäst” (påslaget från början; fäster mot hörn och kanter), Följ kant, ”Rät vinkel”, Avbryt och ”Läs in GeoJSON”.
- ”Exakta mått (CAD)” lägger till punkter med ”Längd + bäring” eller med koordinater ”E, N (SWEREF)” och ”Lägg till punkt”.
- ”3D-vy” visar en liten 3D-förhandsvisning medan du ritar.

**Tips**

- Förslaget sparas av sig självt när det är giltigt. Ge det ett namn i ”Förslagets namn” och tryck ”Spara” när du vill vara säker; raden under knappen säger om det är sparat.
- ”Sparade förslag” öppnar, byter namn på och tar bort förslag. ”Nytt tomt förslag” börjar om.
- Takformen påverkar 3D-vyn. Takvattnet räknas för sadeltak, pulpettak och mansardtak som för brutet tak.
- ”Tangenter” i panelen visar och byter kortkommandona; ”Återställ förval” tar tillbaka dem.
- ”Lager och underlag” har projektets lager och ”Lägg till underlag från en tjänst” för en egen WMS-tjänst. ”CAD / BIM / 3D (import & export)” läser in GeoPackage, DXF, IFC och LandXML till ritlagren och exporterar förslaget. Under ”3D-modell” läser du in en detaljerad modell från Rhino (.3dm), glTF (.glb, .gltf), OBJ eller en zip: välj roll för varje lager (Byggnad, Terräng, Träd eller Ignorera), ange var modellen ligger (från filen, origo E, N, Z eller kontrollpunkter) och tryck ”Importera till ritlagret”. Husen hamnar i förslaget; träden kan hämtas som fil. Terrängen läggs in under ”Terrängen i förslaget”: tryck ”Jämför med befintlig mark” och se hur mycket terrängen skiljer sig från marken längs kanten (är det mer än 10 cm föreslås en Z-justering), välj skarvens bredd och tryck ”Lägg in terrängen i förslaget”. Kör sedan skarvkontrollen; ”Jämna ut skarven” prövar en bredare skarv eller ett utlopp.
- Markhöjden under pekaren står i meter i RH 2000. ”Ordlista och begrepp” längst ned i panelen förklarar förkortningarna.

Källor: `webb/src/flode/arbetsyta.ts`, `webb/src/flode/arbetsyta-html.ts`, `webb/src/flode/arbetsyta-hjalp.ts`, `webb/src/flode/arbetsyta-redigera.ts`, `webb/src/flode/panelhtml.ts`, `webb/src/flode/grundkartval.ts`, `webb/src/flode/cadbim.ts`, `webb/src/flode/tillstand.ts`, `webb/src/kartforklaring.ts`, `webb/src/karta/tangenter.ts`, `webb/src/flode/markhojd.ts`

<a id="berakna-och-fragor"></a>

### Karta & analys: att räkna

*Gäller: Karta & analys.*

Beräkningarna startas i panelen till höger, för det ämne du har valt. Utan förslag heter knappen ”Beräkna nuläge” (läget idag); med ett ritat förslag ”Beräkna förslag”. Har projektet flera ämnen står ämnet i knappen, till exempel ”Beräkna skyfall (förslag)”, och ”Beräkna alla ämnen” räknar alla på en gång. Floden räknar på servern; du kan byta steg medan det pågår.

För skyfall väljer du regn och metod ovanför knappen. Ändrar du regnet efter en beräkning säger panelen att det visade resultatet gäller ett annat regn, och du räknar om. För Sol & Dagsljus väljer du på samma sätt under ”Solstudie”.

Innan något räknas gör servern en plan: vilka rutor som berörs, ungefär hur många celler, och om något redan finns i cachen. Samma indata och samma version ger samma resultat, så det som redan är räknat räknas inte igen. För skyfall visar panelen omfattningen som en rad med rutor och celler, och en förvarning när området närmar sig serverns gräns. Förhandsgranskningen är kalibrerad mot serverns mätningar och varnar när skattningen är osäker eller närmar sig gränsen.

En beräkning kan nekas i förväg. Det händer när planen överskrider serverns gränser för celler, arbetsminne eller tid (till exempel en 1 km² luftkörning där luft ännu bara är mätt på grova rutnät), när ett ekologinätverk har fler habitatfläckar än gränsen, eller när indata har för stora luckor i höjdmodellen. Beskedet börjar med ”Körningen nekades i förväg” och ger råd som går att följa, som ett snävare tidsfönster för sol eller en mindre avgränsning. När den valfria beräkningsarbetaren är aktiverad på servern kan tunga öppna jobb i stället köas till arbetaren med ett besked i panelen; stängda projekt och läget med avstängd arbetare (förval) nekas som förut.

Under Sol & Dagsljus finns också knappen ”Snabbskiss” (med ”Soltimmar” eller ”SVF”, och ”Läget idag” eller ”Förslag” när ett förslag finns). Snabbskissen räknar direkt i din webbläsare med grafikkortet (WebGPU, f32) på några sekunder utan att vänta på servern. Den kräver att du är inloggad med en roll i projektet, visar alltid en fast skissbanderoll som inte går att stänga och når aldrig Steg 3 (Rapport); rapporter bygger alltid på serverns f64-beräkning.

- Regn: Standard (projektets förval), 10-årsregn, 100-årsregn, Extremregn eller Eget (”Återkomsttid (IDF)” med återkomsttid, varaktighet och klimatfaktor, eller ”Direkt (mm)”).
- Metod: ”Graf (snabb)” eller ”2D lokal tröghet (fördjupad)”. I grafen väljer du ”Maxdjup (statisk)” eller ”Flöde i tid (dynamisk)”; den dynamiska och 2D ger också regntyp, ”CDS-regn (topp)” eller ”Blockregn (jämnt)”.
- ”Ledningsavdrag & infiltration”: Konservativ (förval, fullt ledningsnät), P110 schablon, SMHI-lik eller Eget. Källan till varje förval står under knapparna.
- Solstudie: ”Soltimmar” eller ”Ögonblicksskugga”, datum (Vårdagjämning 21/3, Midsommar 21/6 eller Eget), ”Hela dagen” eller 09–17, ”Sammanhängande soltimmar” och ”Fasadpunkter (VSC)”.
- ”Snabbskiss” (under Sol & Dagsljus): snabb förhandsvisning på ditt grafikkort (WebGPU, f32) i Steg 2. Saknas WebGPU visas ett ärligt reservbesked i stället för resultat.

**Tips**

- 2D lokal tröghet och den dynamiska beräkningen tar längre tid än grafen. Börja med grafen för att se var vattnet samlas, och fördjupa där det spelar roll.
- Använd ”Snabbskiss” för att snabbt prova hur ett ritat hus skuggar innan du startar en full serverberäkning inför rapport.
- Frågekatalogen (kontomenyn) visar alla utredningsfrågor per ämne. Frågorna väljs i steg 3, se Rapport.
- Hur lösarna, arbetarkön och cachen fungerar står i delen Så fungerar Floden.

Källor: `webb/src/flode/arbetsyta.ts`, `webb/src/flode/arbetsyta-html.ts`, `webb/src/flode/arbetsyta-hjalp.ts`, `webb/src/flode/regnval.ts`, `webb/src/flode/solval.ts`, `webb/src/flode/berakningsomfang.ts`, `webb/src/flode/korning.ts`, `src/karna/korplan.py`, `src/webb/felforklaring.py`, `docs/SNABBSKISS-PLAN.md`, `docs/DRIFT.md`, `docs/BESLUT.md`, `src/webb/snabbskiss.py`, `src/webb/api_snabbskiss.py`, `webb/src/flode/snabbskiss.ts`

<a id="lasa-resultat"></a>

### Karta & analys: läsa resultatet

*Gäller: Karta & analys.*

”Nuläge” visar läget idag, ”Efter” läget med förslaget och ”Skillnad” efter minus före: blått är minskning och rött ökning. ”Svep” lägger en gräns du drar över kartan, med nuläget till vänster och efter till höger. ”3D” visar samma resultat i tre dimensioner; ”Rakt uppifrån”, ”Snett”, ”Norr uppåt” och ”Hela kvarteret” ställer kameran.

Håll pekaren över kartan för värdena i den punkten: Nuläge, Efter och Skillnad, och markhöjden. Byggnader är tak, inte mark, och visas som ”tak, inte mark”. Torr mark i skyfall visas som ”torr mark (0 cm)”. ”Läs av kartcentrum” (Alt+I) ger samma avläsning med tangentbordet, och piltangenterna flyttar kartan.

Har du både ett eget förslag och projektets färdiga beräkningar väljer du källa i panelen: ”Ditt förslag”, ”Nuläge (eget)” eller ”Projektets exempel”. Talen i panelen och rutan ”Så läser du kartan” hör till den källa och det läge du har valt.

- ”Visa osäkerhet” (Skyfall och Sol & Dagsljus) lägger intervall under talen, visar ”Känsliga överfall på kartan” och listan ”Var bör vi mäta”. Osäkerheten gäller projektets markmodell i läget idag, inte det du har ritat.
- Celler med osäkra indata visas i rött när ”Visa osäker data (rött raster)” är på, och avläsningen säger det.
- Skyfall har en djupgräns under ”Visa vattendjup”: Alla (≥ 2 cm), ≥ 10, ≥ 20, ≥ 30 eller ≥ 50 cm, eller ”Egen gräns (cm)” mellan 2 och 300 cm. Ytorna och talen under gränsen räknas av servern. ”Djupklasser” behåller färgskalan, ”Varningsmask” markerar allt över gränsen i en färg, och ”Ta med som riskkarta i rapporten” lägger kartan i rapporten.
- Efter en dynamisk skyfallsberäkning finns fliken ”Tid” längst ned: ”▶ Spela”, tidsreglaget, hastighet, ”Topp” och ”Maxdjup”, med en hydrograf för regn, volym och djup.
- ”Sektion” visar profilen längs en linje du ritar, med översvämmad bredd, och kan laddas ner som SVG eller CSV.

**Tips**

- Ett tal som visas som ”–” är inte beräknat eller inte meningsfullt i läget. Floden visar inte tal som den inte har räknat.
- Läget idag heter ”Nuläge” på kartan. Utan ritat förslag finns ingen jämförelse, och Efter, Skillnad och Svep är gråa.
- Alla metoder är skisser, och det gäller också talen, även i de paneler som inte är märkta SKISS.

Källor: `webb/src/flode/arbetsyta.ts`, `webb/src/flode/arbetsyta-hjalp.ts`, `webb/src/flode/arbetsyta-karta.ts`, `webb/src/flode/panelhtml.ts`, `webb/src/flode/troskelval.ts`, `webb/src/flode/tidsspelare.ts`, `webb/src/flode/sektion.ts`, `webb/src/kartforklaring.ts`, `webb/src/kartsida3d.ts`, `webb/src/flode/resultat.ts`, `webb/src/teckenforklaring.ts`, `docs/WEBB3D.md`

<a id="tips-skyfall"></a>

### Tips: skyfall

*Gäller: Karta & analys, Skyfall.*

Börja med läget idag och grafen. Slå på ”Flödesvägar” och ”Sänkor” under Kartlager för att se var vattnet rinner och var det blir stående. Rita sedan förslaget och räkna det med samma regn, så att skillnaden bara beror på förslaget.

- Den statiska beräkningen fyller lågpunkter upp till bräddpunkten; överskottet rinner vidare. En full lågpunkt blir inte djupare vid större regn. Välj ”Flöde i tid (dynamisk)” eller ”2D lokal tröghet (fördjupad)” när du behöver rinnande vatten.
- Ett hus som stänger in en gård gör gården till en sänka där vattnet blir stående i beräkningen.
- Avtappning till ledningsnätet anges i mm/h under förvalet Eget. Konservativ antar fullt ledningsnät.
- Använd ”Sektion” och ”Mät bredd” för att granska ett rinnstråk tvärs över gatan.

Källor: `webb/src/flode/regnval.ts`, `webb/src/flode/arbetsyta.ts`, `src/webb/felforklaring.py`, `docs/VATTEN.md`

<a id="tips-dagsljus"></a>

### Tips: dagsljus och sol

*Gäller: Karta & analys, Dagsljus och sol.*

Soltimmar visar hur länge solen når marken under valt datum. ”Ögonblicksskugga” visar skuggan vid ett klockslag (i UTC). ”Fasadpunkter (VSC)” räknar hur mycket av himlens ljus som når fasaderna och visas som punkter, i 3D även på husen.

- Jämför samma datum och samma brukstid före och efter.
- Tak räknas inte som mark: ett nytt hus ger aldrig mer sol genom sitt eget tak.
- Vill du se himmelsandel (SVF) eller kontrollagren väljer du dem bland lagerknapparna under ämnet.

Källor: `webb/src/flode/solval.ts`, `webb/src/flode/panelhtml.ts`, `docs/DAGSLJUS.md`, `docs/MCP.md`

<a id="tips-ekologi"></a>

### Tips: ekologi och grönytefaktor

*Gäller: Karta & analys, Ekologi.*

Under Ekologi & GYF väljer du ”Habitatnätverk” och växlar mellan ”Strömtäthet (flaskhalsar)” och ”Känslighet (åtgärdspotential)”. Tabellen ”Viktigaste habitatfläckar (dPC)” visar vilka fläckar som betyder mest för spridningen.

Saknar geografin underlag ur Nationella marktäckedata (NMD) går konnektiviteten inte att räkna, men ”Grönytefaktor (GYF)” med ”Beräkna GYF” och ”Skrivbordskontroll (skydd & naturvärden)” går att använda ändå. Skrivbordskontrollens checklista inför fältinventering kan exporteras som Markdown eller CSV.

Källor: `webb/src/flode/arbetsyta-html.ts`, `webb/src/flode/arbetsyta-hjalp.ts`, `webb/src/flode/gyf-utci.ts`, `webb/src/flode/ekologi_skrivbord.ts`, `docs/EKOLOGI.md`

<a id="tips-luft"></a>

### Tips: vind och luft

*Gäller: Karta & analys, Rapport, Luft.*

Vind & Luft kräver underlag som Floden aldrig hittar på: väderunderlag (vindros ur SMHI:s statistik) för vindkomfort och trafik- och emissionsunderlag samt bakgrundshalt för luftkvalitet. Finns vindrosen kan du välja ”Emissionskälla (vägtrafik)” och trycka ”Kör luftskiss”.

En rapport om miljökvalitetsnormer kan skapas i steg 3 med en egen timserie i CSV och en bakgrundshalt som du anger själv.

Har projektet en luftmall finns valet ”Räkna vinden på den här datorn (WebGPU)” längst ned i panelen Vind & Luft. Med det påslaget räknas vindfälten på din dators grafikkort i stället för på servern när du trycker Beräkna nuläge eller Beräkna förslag: först visas ”Räknar vinden på den här datorn” med vindriktning, procent och hastighet, sedan fortsätter beräkningen på servern som vanligt. Låt fliken vara öppen och synlig under tiden. Valet gäller hela projektet och kräver rollen utredare och en webbläsare med WebGPU (aktuell Chrome, Edge eller Safari).

Vindfält som redan är räknade sparas på servern och räknas inte om: samma geometri och samma inställningar ger samma fält, också för andra i projektet. Avbryts beräkningen fortsätter nästa försök med de vindriktningar som saknas.

Källor: `webb/src/flode/luftflik.ts`, `webb/src/flode/rapportskapa.ts`, `webb/src/gpu/luftKlient.ts`, `docs/LUFT.md`

<a id="tips-buller-mikroklimat"></a>

### Tips: buller och mikroklimat

*Gäller: Karta & analys, Buller, Mikroklimat.*

Buller räknas som en skiss för vägtrafik. Tryck ”Rita väg på kartan” och klicka två punkter, eller ”Fyll väg längs projektkant”, ange trafikflöde (ÅDT) för nuläge och eventuellt prognos, och tryck ”Beräkna bullerskiss”. Floden antar aldrig trafikdata. Vid klick eller i fasadtabellen ser du intervall `[L_min, L_max]`, flaggskäl och topp-3 vägsegment; med ”Kontrollera flaggade fasader med Nord2000” körs `buller.hybrid` på de flaggade fasadpunkterna. Skissen följer inte Nord2000, och en formell bullerrapport går inte att skapa.

Mikroklimat räknar värmestress (UTCI) och medelstrålningstemperatur (T_mrt). Välj ett väderförval för platsen och växla mellan ”UTCI °C” och ”T_mrt °C”. Rita skuggande hus eller vegetation i ”Redigera förslag” för att se skillnaden.

Källor: `webb/src/flode/bullerflik.ts`, `webb/src/flode/gyf-utci.ts`, `webb/src/flode/arbetsyta-hjalp.ts`

<a id="rapport-steget"></a>

### Rapport

*Gäller: Rapport.*

I steg 3 skapar du ett skissunderlag för ett enskilt ämne (Skyfall, Dagsljus och sol, Ekologi eller Luft) eller en samlad rapport över de körbara ämnen du väljer under ”Ämnen i samlad rapport”. Ett ämne som saknar rapportmall eller beräkning är grått, och förklaringen står under. ”Buller (spärrat)” går inte att välja i webbens rapportflik.

Rutan ”Rapporten bygger på” säger vilken beräkning rapporten använder. Har du ritat och räknat ett förslag är det ditt förslag. Annars faller den tillbaka på en annan beräkning i projektet, till sist demokörningen, och säger det med en varning. Saknas beräkning helt hänvisar rutan till steg 2. Snabbskissen i Steg 2 (WebGPU, f32) kan aldrig användas i rapporter; rapporter om dagsljus bygger alltid på serverns f64-beräkning. Vindfält i Vind & Luft kan vara räknade i webbläsaren, och det står då i rapportens underlag.

Under ”Frågeurval & beställning” väljer du vilka frågor ur frågekatalogen som ska ingå. Väljer du inga tar rapporten alla frågor för ämnet. Länken ”hela frågevyn” öppnar en större lista med uppskattad tid för beräkningarna.

- Beställning: skede (”Skiss”; med ”Planunderlag (inte än)” går rapporten inte att skapa än), mottagare och syfte. De styr rapportens ingress.
- För skyfall: ”Ta med riskkarta för vattendjup ≥ … cm i rapporten” använder djupgränsen från kartan.
- ”Låt en språkmodell skriva löptexten” finns när du har sparat en Anthropic-nyckel. Rapportens påståenden skickas då till Anthropic med din nyckel; projektnamn, diarienummer och handläggare skickas inte, och alla tal fylls i av Floden. Läs texten innan du använder rapporten.
- Tryck ”Skapa rapport”. Jobbet skapar rapporten och kartorna, skriver påståenden med belägg, kontrollerar och exporterar. Förloppet visas under knappen.
- Rutan Kontroll visar varje kontrollpunkt. Export kräver en godkänd kontroll; hittar kontrollen fel exporteras ingen fil.
- Efter godkänd kontroll laddar du ner ”PDF” och ”Word”, och när den finns ”Teknisk bilaga (PDF)” och ”Teknisk bilaga (Word)”.

**Tips**

- Markerade tal i förhandsvisningen hämtas ur Floden och kan inte skrivas för hand.
- Har projektet flera rapporter väljer du bland dem i listan ”Rapport” i innehållsförteckningen.
- Rapportkedjan och kontrollerna beskrivs i Så fungerar Floden.

Källor: `webb/src/flode/rapport.ts`, `webb/src/flode/rapportskapa.ts`, `webb/src/flode/fragor.ts`, `src/webb/rapportjobb.py`, `src/rapport/webbflode.py`, `docs/RAPPORTER.md`, `docs/SNABBSKISS-PLAN.md`

<a id="nycklar-sidan"></a>

### Nycklar

*Gäller: Inställningar, AI och MCP.*

Sidan Nycklar nås från kontomenyn när du är inloggad. Nycklarna sparas krypterade på servern och visas aldrig igen när de är sparade, bara datum och de sista tecknen. Varken webbens API eller MCP kan läsa dem. Kör du Floden lokalt utan inloggning ligger nycklarna i stället i `config.local.toml` eller i miljön.

- Lantmäteriet: välj sätt att logga in (Geotorgets användarnamn och lösenord, eller API-portalens nyckel och hemlighet) och tryck ”Spara nyckeln”. Tabellen ”Produkter att beställa på Geotorget” visar vilka produkter som behövs; varje produkt beställs för sig, och en beställning kan ta dagar innan den är aktiv.
- Trafikverket och SLU Artdatabanken: nycklar som används när en geografi mappas.
- AI-nycklar: Anthropic (Claude), Google Gemini och OpenAI. Anthropic-nyckeln används när en språkmodell skriver rapportens löptext, och anropen går på din nyckel.
- MCP-token och Anslutna appar, se Styra Floden med AI.

Källor: `webb/src/kontosidor-html.ts`, `src/konto/nycklar.py`, `docs/KONTO.md`

<a id="styra-med-ai"></a>

### Styra Floden med AI (MCP)

*Gäller: AI och MCP.*

Floden har en MCP-server som en AI-klient kan använda för att utforska ett projekt, rita ett förslag, räkna och läsa resultatet, och skapa en rapport. AI:n arbetar genom samma kärna som webben och ser bara de projekt där du har en roll. Att rita, räkna och skapa rapporter kräver rollen utredare.

Principen är att AI:n aldrig äger ett tal. Varje tal kommer ur en beräkning och har belägg (beräkningens id, fil, cell eller mottagare, mått och enhet). Varje anrop skrivs i en körlogg, och svaren märks med en dataklass; som förval lämnas bara öppna data ut. Ett projekt vars underlag inte är öppna data kan räknas i webben men lämnas inte ut via MCP.

- Claude Code med token: öppna Nycklar, avsnittet MCP-token, ge tokenen ett namn (till exempel datorns) och tryck ”Skapa token”. Tokenen visas en enda gång; sidan visar kommandot färdigt ifyllt, med ”Kopiera”. Det har formen `claude mcp add --transport http floden <adress>/mcp --header "Authorization: Bearer <token>"`.
- Samma ruta har konfiguration för Antigravity, Codex och HTTP / API.
- Claude-appen: koppla med en personlig MCP-token som begärandehuvud (`Authorization: Bearer <token>`), på samma sätt som Claude Code. Inloggningen med godkännande (OAuth) är parkerad och fungerar inte än, se Begränsningar just nu.
- Ta bort tillgång: ”Återkalla” en token, eller ”Ta bort tillgång” under Anslutna appar. Skapa en token per dator så att du kan återkalla dem var för sig.

**Tips**

- AI:n når aldrig nycklarna: det finns inget MCP-verktyg för nyckelhantering. Inbjudningar och spärr av konton sköts bara i webben.
- Be AI:n redovisa beläggen för varje tal, och kontrollera att resultaten är märkta skiss.
- MCP-verktyget `hjalp` ger AI:n samma text som den här sidan. Be den läsa `hjalp(del='begransningar')` innan den redovisar resultat.
- Vad som inte är prövat med de riktiga klienterna står i Begränsningar just nu.

Källor: `docs/MCP.md`, `docs/KOM-IGANG.md`, `webb/src/kontosidor-html.ts`

<a id="vanliga-fragor"></a>

### Vanliga frågor

*Gäller: Karta & analys, Rapport.*

**Varför tar beräkningen tid?** Floden räknar på servern, och tiden beror på avgränsningens storlek, ämnet och metoden. 2D lokal tröghet och den dynamiska skyfallsberäkningen tar längre tid än grafen. Det som redan är räknat med samma indata hämtas ur cachen och räknas inte igen. Om ett tungt öppet jobb skickas till den valfria beräkningsarbetaren kan uppstarten ta några minuter extra, och panelen visar då det. Du kan byta steg medan beräkningen pågår.

**Varför nekades beräkningen?** Servern gör en kalibrerad plan före varje beräkning och nekar den om den skulle överskrida gränserna för celler, arbetsminne eller tid (eller om lösaren, som luft i projektstorlek, inte är kalibrerad i den storleken), eller om indata har för stora luckor. Beskedet ger konkreta råd, som ett snävare tidsfönster för sol eller en mindre avgränsning. När beräkningsarbetaren är aktiverad och inom månadstaket köas tunga öppna jobb till arbetaren i stället för att nekas. Stoppas en beräkning under arbetet förklarar panelen varför.

**Vad är skillnaden mellan Snabbskiss och Beräkna nuläge eller förslag?** ”Snabbskiss” under Sol & Dagsljus räknar direkt på ditt grafikkort (WebGPU, f32) på några sekunder som ett skissverktyg i Steg 2, märks med en fast banderoll och når aldrig Steg 3. ”Beräkna nuläge” och ”Beräkna förslag” körs på servern med full f64-precision och ligger till grund för rapporter.

**Får en rapport bygga på vind som räknats i webbläsaren?** Ja, under utvecklingsskedet (beslut 2026-12-16). Det gäller bara vindfälten i Vind & Luft, när projektet är inställt på ”Räkna vinden på den här datorn (WebGPU)”. Körningen och rapportens underlag anger då att vinden är räknad i webbläsaren med enkel precision, och vilket grafikkort som användes. Servern kontrollerar fälten men räknar inte om dem, och tal kan skilja något mellan datorer. Snabbskissen under Sol & Dagsljus når fortfarande aldrig en rapport.

**Varför är resultatet märkt skiss?** Alla metoder i Floden är skisser tills en människa har prövat dem och klassat dem för rapport. Resultatet ger riktning i tidigt skede men ersätter inte en fördjupad utredning. Se Begränsningar just nu.

**Varför saknas ett tal?** Floden visar bara tal som den har räknat. Ett streck betyder att talet inte är beräknat, inte kan räknas med underlaget eller inte gäller i läget, till exempel skillnad utan förslag. I en byggnad står ”tak, inte mark”, eftersom tak inte räknas som mark.

**Vad är läget idag?** Projektet utan ditt förslag, som det ser ut i underlaget. På kartan heter det ”Nuläge”. Det räknas med ”Beräkna nuläge” och är det som förslaget jämförs med.

**Varför är Efter, Skillnad och Svep gråa?** De kräver ett beräknat förslag. Rita förslaget i ”Redigera förslag” och tryck ”Beräkna förslag”.

**Var ser jag vilka data som användes?** I ett projekt i en geografi säger en rad i panelen under ”Redigera förslag” geografin, avgränsningen och om underlaget är öppna data. Panelen anger regnet och beräkningens id. Rapporten redovisar underlag och metod, och den tekniska bilagan har mer. Varje beräkning har ett manifest med alla indata; se Så fungerar Floden.

**Varför bygger rapporten inte på mitt förslag?** Rapporten använder senaste beräkningen av förslaget du har öppet. Är förslaget inte beräknat faller den tillbaka på en annan beräkning och säger det i rutan ”Rapporten bygger på”. Räkna förslaget i steg 2 och gå tillbaka till Rapport.

**Kan jag lita på demokvarteret?** Demokvarteret är påhittat och finns för att visa hur verktygen fungerar. Inga slutsatser om verkliga platser kan dras av det.

Källor: `webb/src/flode/arbetsyta.ts`, `webb/src/flode/arbetsyta-hjalp.ts`, `webb/src/flode/rapportskapa.ts`, `webb/src/flode/projektkalla.ts`, `src/karna/korplan.py`, `src/webb/felforklaring.py`, `data/mcp/metodstatus.toml`, `docs/SNABBSKISS-PLAN.md`, `docs/BESLUT.md`, `webb/src/flode/snabbskiss.ts`

## Så fungerar Floden

*Avstämd 2026-12-11.* Vad som händer bakom knapparna: hur geografin byggs, hur ett ritat förslag blir en beräkning, hur lösarna räknar och hur varje tal i en rapport kan spåras tillbaka till en körning. Delen riktar sig till dig som vill kunna lita på resultaten, eller ifrågasätta dem.

<a id="teknik-grundprincip"></a>

### Grundprincipen: Floden räknar, AI:n äger aldrig ett tal

Alla djup, flöden, soltimmar och andra värden kommer ur deterministiska beräkningar i Floden. En språkmodell får ställa frågor, välja körningar och skriva text, men den får aldrig hitta på, uppskatta eller avrunda ett tal som visas för dig. Samma regel gäller i webben, i rapporterna och via MCP.

Varje tal har ett belägg: körningens id, resultatfilen och dess kontrollsumma (sha256), körmanifestet, platsen (en cell, en mottagare eller ett område), måttet och enheten. Med belägget kan vem som helst hämta samma värde igen och se att det inte ändrats.

Skillnader och statistik gäller mark. Byggnadernas tak undantas med en takmask, så ett nytt hus kan aldrig ge "mer sol" eller "mindre vatten" genom sitt eget tak.

- Körlogg: varje MCP-anrop skrivs som en rad i en hashkedjad logg, så att det syns om något ändrats i efterhand.
- Dataklasser: varje svar och projekt har en klass, `oppet`, `internt`, `skyddat` eller `personuppgifter`. En AI-klient får som förval bara `oppet`.
- Metodstatus: alla metoder är klassade som skiss tills en människa beslutar något annat i `data/mcp/metodstatus.toml`. Se avsnittet om validering och delen "Begränsningar just nu".

Källor: `AGENTS.md`, `docs/MCP.md`, `docs/RAPPORTER.md`, `src/floden_mcp/dataklass.py`, `data/mcp/metodstatus.toml`

<a id="teknik-geografi"></a>

### Geografi: kommun, mappning, kärna och buffert

*Gäller: Projekt.*

Ett projekt byggs alltid i en geografi, ett kartlagt område som delas av flera projekt. Geografin beskrivs i en kommunfil, `data/kommuner/<kommun>.toml`, med källor, licenser, kommunens koordinatsystem, testområden och beräkningsparametrar. En ny kommun läggs till med en ny fil, utan kodändring.

Mappningen (`floden geografi mappa <id>`, kräver superadmin) hämtar höjddata och byggnader, konverterar allt till SWEREF 99 18 00 vid inläsningen och bygger rutor för beräkningen. Använder kommunen ett annat koordinatsystem räknas skalfelet ut och skrivs i geografins manifest.

Geografin har en giltig kärna och en buffert runt den. Bufferten är den större av två krav: dagsljusets påverkansradie (högsta byggnadshöjd delad med tangens för 5 grader) och skyfallets tillrinningsområde uppströms kärnan. Räcker inte den största tillåtna bufferten för tillrinningen står det som en varning i manifestet.

En mappning blir först ett utkast (`<id>@utkast`). Den publiceras som en oföränderlig version (`<id>@v1`, `@v2` …) bara om kvalitetsgrinden godkänner den; föregående version arkiveras. Ett projekt låses till en version och dess manifest och kan flyttas till en ny version med `floden projekt flytta`, som visar skillnaden i läget idag.

- Kvalitetsgrinden stoppar publicering om minst hälften av en kärnruta saknar höjd (NaN eller saknade värden) eller om en ruta i kärnan eller dagsljusbufferten saknar höjd helt. Mindre hål ger en varning och visas som osäker data. Grinden kör också ett röktest av läget idag för skyfall, himmelsexponering och sol.
- Förberäkningar vid publicering: sänkgrafen, komprimerade horisontprofiler per ruta samt valfri förberäkning för uppströms tillrinning enligt kontrakt K52 (`floden-uppstroms-forberakning/v1`, opt-in via `uppstroms_forberakning` och automatiskt använd i `kommuner.projekt._fokus_for_skyfall` när geografin har giltig förberäkning). För geografier över 12 000 000 celler kan K52-förberäkningen köras på den valfria beräkningsarbetaren.
- Valfria tilläggslager: marktäcke (NMD), våtmarker (VMI), trafik, väder och luft, skyddad natur och publika artfynd. Skyddsklassade artfynd filtreras alltid bort vid hämtningen.
- Rådata är alltid stängda för MCP. Det härledda är stängt tills villkoren för källorna kontrollerats, och geografier byggda på Stockholms 3D-baskarta är alltid stängda.

Källor: `docs/DATAKONTRAKT.md`, `docs/UPPSTROMS-METOD.md`, `src/geografi/mappa.py`, `src/geografi/kvalitetsgrind.py`, `src/kommuner/projekt.py`, `src/sankgraf/uppstroms.py`, `data/kommuner/stockholm.toml`, `data/kommuner/goteborg.toml`, `docs/KOM-IGANG.md`

<a id="teknik-rutor-kontrakt"></a>

### Rutor, kontrakt och reproducerbarhet

All intern beräkning sker i SWEREF 99 18 00 (`EPSG:3011`) med höjder i RH 2000. Området delas i rutor om 500 × 500 m med 25 m överlapp, namngivna efter sydvästra hörnet (`mm_<E>_<N>`). Formaten mellan modulerna är kontrakt med versionsnummer i `docs/DATAKONTRAKT.md`.

En ruta (kontrakt K1 v2) innehåller bland annat `mark.tif` (marken med byggnaderna inbrända som hinder), `terrang.tif` (marken utan byggnader), `markslag.tif` (hårdgjort, gräs, skog, vatten, byggnad med flera), `osakerhet.tif` (uppskattad höjdosäkerhet), `byggnader.gpkg` (byggnadsregister med höjd och höjdkälla), `brytlinjer.gpkg` (kantstenar, murar), `oppningar.gpkg` (portar, trummor) och `recept.json`.

Cellstorleken styrs av kommunfilen (`upplosning_m`). För Stockholm och Göteborg är den 1 m, eftersom Lantmäteriets laser med 1–2 punkter per m² inte bär en finare modell. Byggnader utan känd höjd får en standardhöjd som flaggas i manifestet och i resultaten.

Raster lagras som Cloud Optimized GeoTIFF (COG), vektorer som GeoPackage, och varje fil har en kontrollsumma (sha256). Geografins lager är innehållsadresserade: en mapp heter efter kontrollsumman av sitt innehåll, så två versioner med samma innehåll delar samma filer.

- Körmanifest: varje körning skriver `run.json` (kontrakt K0) med kodversion, all indata med sha256, parametrar, utdata med sha256, mätvärden och varningar. Samma manifest ska ge samma resultat.
- Recept och cache: härledd data (markmodell, sänkgraf, resultat) sparas som recept plus cache. Cachen kan raderas när som helst och byggs upp igen; rådata ändras aldrig.
- Jobbnyckel: sha256 över lösarens namn och version, parametrarna, indatans kontrollsummor och de berörda rutornas innehåll. Samma nyckel betyder samma resultat, och ett jobb vars nyckel redan finns räknas inte om.
- Tekniker som förekommer i äldre skisser, som JAX, Zarr och BLAKE3, används inte. GPU är inget krav: allt kan köras på CPU, och servern har ingen GPU. Valfria GPU-vägar (CuPy) finns för horisont, 2D och luft.

Källor: `docs/DATAKONTRAKT.md`, `docs/ARKITEKTUR.md`, `docs/BESLUT.md`, `src/karna/korplan.py`, `src/karna/resultatcache.py`, `data/kommuner/stockholm.toml`, `src/gemensamt/gpu.py`

<a id="teknik-forslag-scenarier"></a>

### Projekt, förslag och scenarier

*Gäller: Karta & analys.*

När du väljer Rita förslag i Karta & analys hamnar varje objekt i ett ritlager med en roll: byggnad, mark, hårdgjort, vegetation, vatten, brytlinje eller öppning. Det är rollen, inte utseendet, som avgör vad objektet blir i beräkningen. Stil, synlighet och låsning påverkar aldrig resultatet.

Servern översätter ritlagren till ett planscenario (kontrakt K9): basen plus en lista ändringar, med en nyckel som är kontrollsumman av innehållet. Samma översättning används av webben, MCP och en handskriven fil, så samma förslag ger alltid samma nyckel.

Scenariot tillämpas på rutorna. Ett nytt hus bränns in i `mark.tif` med platt tak på angiven höjd, markslaget ändras där du ritat hårdgjort eller vegetation, en brytlinje (till exempel en mur) blir en kant som vattnet inte passerar och en öppning sänker marken och klipper brytlinjer så att vattnet kommer igenom. Byggnader kan också importeras från CAD/BIM (GeoPackage, DXF, IFC, LandXML). En detaljerad 3D-modell (Rhino `.3dm`, glTF `.glb`/`.gltf`, OBJ eller en zip) översätts till fotavtryck med platt tak, ett terrängraster och träd, i webben under ”CAD / BIM / 3D” eller med verktyget `tools/importera_3d.py`; du väljer själv vad varje lager är och var modellen ligger. Fönster, balkonger och lutande tak följer inte med i beräkningen. Terrängen kan läggas i förslaget som en markyta med inbäddat höjdraster (millimeter); innanför ytans kant går höjden jämnt över från befintlig mark till terrängen på skarvens bredd (förval 10 m), så att ingen kant fångar vatten. Före det jämförs terrängen med befintlig mark längs kanten, så att ett fel i modellens Z syns. Träden används inte i beräkningen än.

För dagsljus och sol räknas bara rutor inom påverkansradien om: en volym med höjden H kan bara skugga inom H delat med tangens för den lägsta solhöjd som räknas, plus en celldiagonal. Rutor längre bort får samma nyckel som förut och hämtas ur cachen. För skyfall finns ingen sådan radie, eftersom vatten kan rinna långt; lösaren räknar hela området, men sänkgrafen uppdateras lokalt kring de ändrade cellerna när det går.

**Varför räknas inte allt om när jag flyttar ett hus lite?** Jobb vars indata inte ändrats har samma nyckel som förut och hämtas ur cachen. Det gäller till exempel solrutor utanför påverkansradien.

**Kan ett ritat lager med stängda data lämnas ut till en AI?** Nej. Ett lager från en stängd källa gör förslaget och dess körningar stängda, och de lämnas inte ut via MCP.

Källor: `src/karna/ritlager.py`, `src/karna/k9_till_k1.py`, `src/karna/paverkan.py`, `src/karna/inbyggda.py`, `docs/KARNA.md`, `webb/src/flode/arbetsyta-html.ts`

<a id="teknik-fragor-korning"></a>

### Frågor, körplan och körning

*Gäller: Karta & analys.*

En beräkning beskrivs som en fråga (kontrakt K20): vilka scenarier som ska räknas, vilka lösare med vilka parametrar och vilka jämförelser före och efter. Varje projekt har grundfrågor; knapparna Beräkna nuläge och Beräkna förslag kör dem. Lösarna (kontrakt K21) registreras i kärnan, och listan med version och metodstatus finns i MCP-verktyget `metoder_lista`.

Kärnan gör frågan till en körplan. Varje analys och scenario blir ett eller flera jobb: ett jobb för hela området om lösaren är global (skyfall), annars ett jobb per ruta. Före start görs en kalibrerad förhandsgranskning (`KALIBRERING` i `src/karna/korplan.py`) som skattar celler, minne och tid per jobb: bland annat med 2-termsmodell för dagsljusets horisontpass (så `SVF` 1 000 m ryms under 300 s), kalibrerad `vatten.dynamik` och uppmätt grovrutnätskonstant för `luft` (`kalibrerad = False`, vilket fortfarande nekar 1 km² med tydliga råd). Kalibrerade lösare varnas mellan 0,8 × och 1,0 × gränsen och nekas däröver; omätta bedöms med gråzonen `OSAKERHET_OMATT = 3,0`. Via MCP visar `korplan` vad som skulle räknas och vad som redan finns i cachen.

Tunga beräkningar körs i en separat barnprocess med vakt på minne och tid, så att webbservern fortsätter svara även om ett jobb tar slut på minne. Varje jobb skrivs till cachen först när det är helt klart. Når körningen tidsgränsen ligger de klara jobben kvar, och nästa körning fortsätter där den slutade.

- Tidsgräns per beräkning: 300 s på servern (`FLODEN_JOBB_MAX_TID_S`).
- Minnesgräns per beräkning (`FLODEN_JOBB_MAX_RAM_MB`): när variabeln lämnas tom (förval i `docker-compose.prod.yml`) härleds taket automatiskt ur containerns minnesgräns (`FLODEN_MEM_LIMIT`) minus huvudprocessen och marginal.
- Samtidiga tunga beräkningar: förval 2 i `docker-compose.prod.yml` (`FLODEN_MAX_SAMTIDIGA_BERAKNINGAR`, högst så många som minnesbudgeten rymmer; kodens förval utan inställning är 4). Fler får vänta i en kort kö.
- Celltak för sänkgraf och dagsljus (`FLODEN_MAX_SANKGRAF_CELLER`, `FLODEN_MAX_DAGSLJUS_CELLER`, standard 4 500 000 celler) ger ett tydligt besked innan servern tar slut på minne.
- Beräkningsarbetare över HTTPS (Spår C): avstängd som förval (`FLODEN_ARBETARE_AKTIV=0`, serverbeteendet helt oförändrat med HTTP 422 vid resursgräns). När `FLODEN_ARBETARE_AKTIV=1` köas tunga öppna jobb som enbart nekas på grund av basserverns RAM-, tid- eller cellgräns (efter fail-closed-kontroll av S3, öppenhet via `Oppenhet.bedom` och månadstaket `FLODEN_ARBETARE_BUDGET_EUR_PER_MANAD`, förval 10 euro/månad) till en arbetare med kortlivade presignerade S3-URL:er. Stängda projekt skickas aldrig till arbetaren.

Källor: `src/karna/korplan.py`, `src/webb/subproc_kor.py`, `src/webb/asgi.py`, `src/webb/fragor.py`, `src/webb/kartverktyg.py`, `src/webb/api_arbetare.py`, `src/drift/arbetare.py`, `src/drift/arbetarserver.py`, `docker-compose.prod.yml`, `docs/DRIFT.md`, `docs/BESLUT.md`, `webb/src/flode/arbetsyta-hjalp.ts`

<a id="teknik-skyfall"></a>

### Skyfall: sänkgraf, dynamik och 2D

*Gäller: Skyfall.*

En sänkgraf beskriver terrängens lågpunkter (sänkor) och de punkter där de rinner över till nästa sänka, ordnade som ett träd. Små sänkor som är grundare än ungefär två gånger höjdosäkerheten filtreras bort, så att brus i höjdmodellen inte blir vattensamlingar. Sänkgrafen är grunden för de två snabba metoderna.

Under Graf (snabb) finns Maxdjup (statisk), som fyller sänkorna med regnvolymen och låter överskottet rinna vidare (inget förlopp i tid), och Flöde i tid (dynamisk), som följer regnet händelse för händelse: lösaren hoppar mellan tidpunkter då en sänka blir full eller två slås ihop, i stället för att stega fram i små tidssteg. Den ger också ankomsttider. Den förutsätter att en full sänka bräddar direkt.

2D lokal tröghet (fördjupad) räknar vattnets rörelse på rutnätet (lokal tröghetsformulering efter Bates m.fl. och de Almeida m.fl.) och ger djup, hastighet och fara (djup gånger hastighet), med valfri koppling till rännstenar. En kärna i Rust används automatiskt när den finns. Metoden tar längre tid och är den som behövs vid breda, grunda flöden och höga hastigheter.

Regnet väljs som återkomsttid ur en IDF-källa (som förval Dahlström 2010 enligt Svenskt Vatten P110; för Stockholm finns också Stockholmsregn 2024, Tabell 7, med klimatfaktor 1,4 som förval för den källan), som CDS-regn med topp, som blockregn eller som en regnmängd i mm. Varje körning redovisar en volymbalans: regn = lagrat + utflöde + infiltration + avtappning.

- Takvatten: regn på tak förs till marken längs fasaderna. Okänd takform räknas som brutet tak eller sadeltak, med hälften till var långsida. Stuprörens lägen är okända, så vattnet sprids jämnt längs takfoten.
- Avtappning till ledningsnät anges i mm/h och är 0 som förval, alltså ledningsnätet antas fullt. Värdet och källan visas alltid under Antaganden. I 2D kan markinfiltration per markslag läggas till.
- Slutsänkor: en gård som helt omges av byggnader blir en slutsänka där vattnet stannar. Den flaggas alltid, eftersom portar och brunnar inte finns i markmodellen.
- Rimlighetsvakter: ett hastighetstak på 15 m/s och kontroll av ogiltiga värden stoppar ett orimligt resultat med plats och värde. Djup över 2 m utanför vattenytor och mark under −1 m (till exempel byggschakt) flaggas som möjliga artefakter.
- Tillrinning uppströms (Spår P, kontrakt K52 `floden-uppstroms-forberakning/v1`): med `uppstroms_forberakning` (opt-in eller aktiverad i `kommuner.projekt._fokus_for_skyfall` när geografin har giltig förberäkning) kopplas yttre avrinningsområden, öppna recipienter (`recipient.tif`), yttre brytlinjer och dämning in som noder utan celler i projektrutans sänkgraf, med deduplicerat takvatten i kantringen, K1-kontrollsummekontroll i `sankgraf.uppstroms` och K52 `meta.json`-hash i K21-cachen.
- Visa osäkerhet: intervallet [min; max] kommer ur två extremkörningar för läget idag. Lagret Känsliga överfall visar platser där höjdosäkerheten kan få vattnet att välja ett annat utlopp (en bifurkation); det är en tumregel, ingen garanti.

Källor: `docs/VATTEN.md`, `docs/MATEMATIK.md`, `docs/UPPSTROMS-METOD.md`, `src/vatten/rimlighet.py`, `src/sankgraf/takvatten.py`, `src/sankgraf/bifurkation.py`, `src/sankgraf/uppstroms.py`, `src/kommuner/projekt.py`, `src/dynamik/intervall.py`, `webb/src/flode/regnval.ts`, `docs/DATA.md`, `src/gemensamt/regn.py`

<a id="teknik-dagsljus"></a>

### Dagsljus och sol

*Gäller: Dagsljus och sol.*

Dagsljus och sol räknas på en ytmodell där terrängen och byggnaderna med platta tak på takhöjden bildar ett höjdfält. Rutorna måste vara av den nyare typen med byggnadsregister (K1 v2); äldre rutor med fast hinderhöjd vägras.

En horisontprofil anger, för varje punkt och ett antal riktningar runt om, hur högt upp hindren når (horisontvinkeln). Soltimmar räknas genom att jämföra solens höjd, ur solpositionen för datum och klockslag, med horisonten i solens riktning: solen syns när den står högre än horisonten. Förvalet är 180 riktningar.

- Soltimmar på mark och fasad, längsta sammanhängande soltid och skuggmask vid valda klockslag.
- SVF (sky view factor, himmelsexponering): hur stor del av himlen en horisontell yta ser, från 0 (ingen himmel) till 1 (fri himmel).
- VSC (vertical sky component): hur stor andel av ljuset från en mulen himmel (CIE) som når en punkt på fasaden, mätt på det sätt som BRE anger och redovisat i procent.
- Påverkansradien är högsta byggnadshöjd delad med tangens för lägsta solhöjd som räknas, som förval 60 m och 5 grader. Låg vintersol under den gränsen ingår inte; välj en lägre gräns om det spelar roll.
- Förenklingar: platta tak, lodräta väggar utan utsprång, vegetation av som förval, ingen reflektion och ingen dagsljusfaktor i rum.
- Snabbskiss i webbläsaren (Spår B, kontrakt K51 `floden-snabbskiss-dagsljus/v1`): i Steg 2 finns knappen ”Snabbskiss” som hämtar lösarens exakta höjdmosaik och solbana för inloggade användare med projektroll (`lasare` eller högre) och räknar soltimmar eller SVF på ditt grafikkort (WebGPU, `f32`). Snabbskissen bär en fast skissbanderoll och når aldrig rapporter; K38-spärren för MCP och extern AI är oförändrad.
- Ett valideringsverktyg (`tools/validera_radiance.py`) skriver geometrin som en Radiance-scen (`.rad`) för jämförelse mot `rtrace`.

Källor: `docs/DAGSLJUS.md`, `docs/SNABBSKISS-PLAN.md`, `src/dagsljus/floden_losare.py`, `src/karna/paverkan.py`, `src/webb/snabbskiss.py`, `src/webb/api_snabbskiss.py`, `webb/src/flode/snabbskiss.ts`, `tools/validera_radiance.py`, `docs/VALIDERING.md`, `docs/BESLUT.md`

<a id="teknik-ekologi"></a>

### Ekologi och grönytefaktor

*Gäller: Ekologi.*

Ekologiläget visar hur ett förslag ändrar möjligheten för ett habitatnätverk att hänga ihop, till exempel barrskogs- eller ädellövsamband med signalarter. Nätverken i `data/ekologi/natverk/` har källa och sida för varje parameter, och det som saknas i källan är märkt som antagande.

Marken läses ur Naturvårdsverkets marktäckedata (NMD, 10 m-celler) i kärnan och en buffert på några kilometer. Byggnader, även ritade hus, läggs ovanpå. Varje markklass får ett motstånd mot spridning; motståndet är ändligt, så ingen klass är en total barriär som förval. Saknar geografin NMD-underlag går konnektiviteten inte att beräkna.

Konnektiviteten räknas med kretsteori: landskapet behandlas som ett elektriskt nät där motståndet är hur svårt det är att passera. Strömtätheten visar var spridningen trängs ihop, alltså flaskhalsar. Måtten PC och ECA sammanfattar hur mycket habitat som är nåbart; skillnaden ECA efter minus före visar förslagets påverkan. Intervallet är lägsta och högsta värde mellan källornas scenarier.

Grönytefaktorn (GYF) räknas ur rutornas markslag, ritade ytor som grönt tak eller växtbädd och kommunala viktprofiler i `data/gyf/profiler.toml`. Alla profiler är märkta skiss.

Källor: `docs/EKOLOGI.md`, `docs/GYF.md`, `docs/MATEMATIK.md`, `src/ekologi/gyf.py`, `data/gyf/profiler.toml`

<a id="teknik-luft-mikroklimat"></a>

### Luft och termiskt mikroklimat

*Gäller: Luft, Mikroklimat.*

Vinden räknas i 3D med en lattice Boltzmann-modell med stora virvlar (LBM-LES, D3Q19), en gång per vindriktning. Spridningen av utsläpp räknas som ett linjärt problem på det sparade medelfältet, och årsstatistiken fås genom att vikta resultaten med väderdata (vindros ur SMHI). Lösarna är `luft.vindkomfort`, `luft.halt` och `luft.mkn`, där den sista ger ett intervall för PM10 mot miljökvalitetsnormen ur en given timserie och en uttryckligt angiven bakgrundshalt.

I Karta & analys startas luften med Kör luftskiss. En full vindberäkning tar lång tid på CPU, och vind och halt är inte jämförda mot vindtunnel eller mätstationer.

Vinden kan räknas i webbläsaren (kontrakt KL3 `floden-luft-klientfalt/v1`): servern bygger 3D-rutnätet och ett jobb per vindriktning, webbläsaren kör samma beräkningskärna (WGSL, ett pass per tidssteg) på grafikkortet med WebGPU och laddar upp medelfälten, och servern kontrollerar dem och gör resten (statistik, spridning, kartor). Jobbet lämnas bara till inloggade användare med roll i projektet; K38-spärren för MCP och extern AI är oförändrad. Mätvärdena anger `berakningsplats = klient_webgpu_f32`.

Värmestress redovisas som medelstrålningstemperatur, Tmrt (hur varmt strålningen från sol, himmel och omgivande ytor gör det för en människa), och UTCI (en upplevd temperatur ur lufttemperatur, fukt, vind och strålning). Himmelsexponering och skugga tas ur dagsljusmotorn och vädret ur SMHI-värden för platsen, som förval en värmebölja (percentil 95 eller 99). Modellen saknar riktad himmel och värmetröghet i mark och fasader.

Källor: `docs/LUFT.md`, `docs/MIKROKLIMAT.md`, `data/mcp/metodstatus.toml`, `src/webb/gyf_utci.py`, `webb/src/flode/luftflik.ts`, `webb/src/flode/gyf-utci.ts`

<a id="teknik-buller"></a>

### Buller: Nord2000 och skisslösaren

*Gäller: Buller.*

Bullret räknas med Flodens egen implementation av Nord2000: ljudets väg från källa till mottagare med hänsyn till mark, terräng, skärmar och väderberoende böjning av ljudet, summerat över väderklasser. Vägtrafikens utsläpp följer Nord2000 Road. Lösaren `buller.nord2000` körs på samma rutor och scenarier som övriga ämnen. I webbflödet och MCP används dessutom `buller.skiss` (snabb 3-bands 2.5D-skiss med monotont osäkerhetsintervall och källfördelning) och `buller.hybrid` (skissraster + punktvis Nord2000-omräkning på flaggade fasadpunkter ur `buller.vaxel`).

Trafikuppgifterna (årsdygnstrafik, hastighet, andel tung trafik) anges alltid uttryckligen, från geografins trafiklager, Trafikverkets vägdata eller egna värden. Floden hittar aldrig på trafik.

Implementationen är inte konform med Nord2000 (`nord2000_konform = False`). Därför körs buller bara i skissläge med en varning som inte kan döljas. I webbens rapportflik är `Buller (spärrat)` fortsatt spärrat, medan skissrapporter i kärn- och API-lagret (enligt beslut 2026-12-04) alltid kräver tvingande brasklapp och inte ersätter en formell utredning. Testfallen får inte användas för att välja mellan olika läsningar av metodtexten; avvikelserna redovisas i stället. Se delen "Begränsningar just nu".

Källor: `docs/buller/KONTRAKT.md`, `docs/MATEMATIK.md`, `src/buller/losare_k21.py`, `src/buller/losare_skiss.py`, `src/webb/buller_skiss_hjalp.py`, `webb/src/flode/bullerflik.ts`, `webb/src/flode/rapportskapa.ts`, `docs/RAPPORTER.md`, `docs/BESLUT.md`

<a id="teknik-rapportkedjan"></a>

### Rapportkedjan: belägg, kontroll och export

*Gäller: Rapport.*

En rapport börjar valfritt med en beställning (kontrakt K30): syfte, skede, mottagarens roll och ämnen. Beställningen väljer vilka frågor ur frågekatalogen som tas med och hur ingressen skrivs. I webben kan du skapa skissunderlag per ämne eller en samlad rapport (`samlad`) över valda körbara ämnen; ett publicerbart planunderlag (nivå 2) är inte byggt. Rapporter bygger på serverns beräkningar, aldrig på webbläsarens WebGPU-snabbskiss. Ett undantag finns under utvecklingsskedet: vindfälten i Vind & Luft får räknas i webbläsaren (KL3) och anges då i rapportens underlag.

Rapporten är en lista påståenden (kontrakt K32) som var och en besvarar en fråga och är bunden till belägg ur körningarna. Tal skrivs bara som platshållare, `{{matt:<adress>}}`, som Floden fyller i med svensk sifferform. En siffra utanför en platshållare vägras. Varje fråga får en status och ett trafikljus som anger om den behöver fördjupas.

Före export körs en kontroll: varje belägg hämtas på nytt och ska ge samma värde och samma kontrollsummor, kartorna ritas om ur körningen, före och efter ska ha samma antaganden och texten får inte bedöma krav i ett skissunderlag. Ett enda fel stoppar exporten. Rapporten exporteras som Word och PDF, med en separat Teknisk bilaga med belägg, körlogg, manifest, kontroll och påståendenas lydelse.

Om du kryssar i Låt en språkmodell skriva löptexten skriver en modell hos Anthropic den löpande texten, med din egen nyckel. Bara underlag i klassen `oppet` skickas, aldrig projektnamn, diarienummer, handläggare eller syfte. Modellen får inte skriva siffror, varje stycke ska peka ut sina påståenden och en annan modell granskar. Texten sparas i rapporten, så exporten anropar aldrig modellen. Utan valet gör Floden inga anrop till en språkmodell.

Källor: `docs/RAPPORTER.md`, `src/rapport/pastaende.py`, `src/rapport/kontroll.py`, `src/rapport/resonemang.py`, `src/rapport/aiklient.py`, `src/rapport/samlad.py`, `webb/src/flode/rapportskapa.ts`, `webb/src/flode/rapport.ts`

<a id="teknik-mcp"></a>

### MCP-servern

*Gäller: AI och MCP.*

Med MCP (`floden mcp`) kan en AI-klient styra Floden: läsa projektet, rita ett hus som scenario, se körplanen, köra, läsa resultat och bygga en rapport. Det är samma kärna som webben använder; MCP-lagret räknar ingenting själv. På servern nås MCP under `/mcp` med en personlig MCP-token (Nycklar > MCP-token). Inloggning från Claude-appen (OAuth) finns i koden men fungerar inte än; se delen "Begränsningar just nu".

Behörigheten prövas i två led. Projektrollen avgör vad du får göra i ett projekt: skrivande verktyg (till exempel `scenario_skapa`, `kor`, `rapport_skapa`, `rapport_exportera`) kräver rollen utredare, övriga minst läsare. Tokenens omfång (`lasare`, `utredare` eller `superadmin`, förval `utredare`) begränsar dessutom vad en token kan användas till.

- Spärr för data som inte är öppna (K38): före varje anrop och efter svaret kontrolleras att alla körningar bygger på öppna källor. Annars lämnas inget ut. Beslutet 2026-12-11 om att inloggade användare med projektroll får hämta K51-höjddata till webbläsarens snabbskiss ändrar inte K38-spärren för MCP eller extern AI.
- Inget verktyg läser eller skriver API-nycklar, och konton administreras inte via MCP. Bara utvecklingsläget (nedan) kan sätta roller i öppna projekt.
- Körlogg: varje anrop loggas med klient, deklarerad modell och roll, verktyg, kontrollsummor för indata och svar och utfall, men aldrig argumentvärdena. Raderna är hashkedjade och `korlogg_hamta` verifierar kedjan.
- Du väljer själv modell i din klient; den deklareras med `session_deklarera` och står i körloggen.
- `hjalp` lämnar ut den här hjälpen till AI-klienten, läst ur `data/hjalp/` vid varje anrop. Utan argument ger verktyget en innehållsförteckning; med `del`, `avsnitt`, `steg`, `amne` eller `sok` ger det texten. Verktyget kräver ingen projektroll.
- Ett utvecklingsläge för drift (`utv_*`-verktyg) är avstängt som förval och kräver superadmin.

Källor: `docs/MCP.md`, `src/floden_mcp/server.py`, `src/floden_mcp/korlogg.py`, `src/konto/mcptoken.py`, `docs/DRIFT.md`, `src/floden_mcp/utveckling.py`, `PLAN.md`

<a id="teknik-server-drift"></a>

### Servern och driften

Floden körs på en liten virtuell server hos Hetzner. Programmet levereras som en Docker-avbildning som byggs automatiskt när testerna gått igenom, och servern hämtar nya versioner med en kontrollerad timer. En webbserver (Caddy) står framför och sköter HTTPS; själva appen har ingen port utåt. Webbklienten, API:t, kontona och MCP körs i samma process, och beräkningarna i separata barnprocesser.

Resultat och cache ligger på serverns disk och städas automatiskt. Objektlagring (S3) hos Hetzner kan användas för förberäknade rutor och säkerhetskopior. Kontodatabasen är det enda som inte går att räkna om; den kopieras varje timme med integritetskontroll och kontrollsumma, och äldre kopior roteras.

Servern startar inte utan inloggning. Inloggning sker i dag med Google; Microsoft Entra ID och annan OIDC-inloggning är förberedd men inte aktiverad. Nya konton kommer in via inbjudan, och roller i projekt ges uttryckligen, med undantag för det påhittade demokvarteret. Dina egna API-nycklar (till exempel Lantmäteriet och Anthropic) lagras krypterade och visas aldrig igen.

Data som inte är öppna, som Stockholms 3D-baskarta, ligger i serverns lokala datamapp och aldrig i git, loggar eller MCP-svar. Ledningsdata används inte på servern och skickas aldrig till en extern AI-tjänst.

Källor: `docs/DRIFT.md`, `docs/ARKITEKTUR-DRIFT.md`, `docs/KONTO.md`, `docker-compose.prod.yml`, `deploy/start.sh`, `deploy/floden-konto-backup.service`, `docs/BESLUT.md`

<a id="teknik-licenser"></a>

### Licenser och öppenhet

Källkoden är öppen. Kärnan är licensierad under GPL v3, och repot som helhet under `GPL-3.0-or-later AND MIT`. Luftdelen (`src/luft/`) är MIT och får inte importera GPL-kod; ett test kontrollerar paketgränserna.

2D-lösaren bygger på samma formulering som Deltares SFINCS (GPL v3), med källhänvisning, och SFINCS kan användas som extern referens när programmet finns installerat. Delar av konto- och driftkoden är lyfta från ett annat öppet projekt under MIT med källhänvisning.

Testfallens facit för buller ligger inte i det publika repot, eftersom rapporterna är upphovsrättsligt skyddade; de importeras lokalt.

Källor: `LICENSE`, `src/luft/LICENSE`, `pyproject.toml`, `src/tvad/sfincs_io.py`, `tests/gemensamt/test_paketgranser.py`, `docs/BESLUT.md`

<a id="teknik-validering"></a>

### Validering: skiss eller rapport

Varje ändring som kan påverka resultat körs mot testsviten (`floden testsvit`). Den har syntetiska fall med känt svar för skyfall, standardiserade jämförelsefall och analytiska facit för 2D, egna grupper för dagsljus, ekologi och luft samt bullrets referensfall. I `docs/BESLUT.md` gäller från 2026-12-04 målen och gränserna "förfina, inte bredda" (ersätter `A13`): snabbskiss inom 10 s och standardfråga på servern högst 2 min per ämne; skyfall minst 80 % av kontrollpunkterna inom ±0,10 m, minst 80 % i rätt djupklass utan att ligga mer än en klass för lågt, rätt ändringstecken vid skillnad över 0,05 m och icke-negativt medianfel; dagsljus VSC medelfel högst 1,0 procentenheter (max 3) och direktsol medelfel högst 0,25 h. Gränserna bestäms i förväg av projektets ägare och får inte ändras för att ett test ska gå igenom.

Granskning följer en tvåhandsprincip: koden och valideringsunderlaget granskas av en modell från en annan leverantör, utan tillgång till författarens arbetslogg, och kompletteras med stickprov av en människa. Procentbetyg som "godkänd 100 %" används inte; i stället redovisas uppmätta värden mot förhandsbestämda gränser.

Skiss betyder att metoden duger för att utforska och jämföra alternativ. Rapport betyder att en människa efter fackgranskning beslutat att metoden får ligga till grund för en formell rapport. I dag är alla metoder skiss. Mätresultaten står i `docs/VALIDERING.md`, `docs/OM-FLODEN.md` och `STATUS.md`; delen "Begränsningar just nu" sammanfattar vad det innebär.

Källor: `docs/VALIDERING.md`, `docs/BESLUT.md`, `AGENTS.md`, `data/mcp/metodstatus.toml`, `docs/OM-FLODEN.md`, `STATUS.md`, `testsvit`

## Begränsningar just nu

*Avstämd 2026-12-11.* Vad Floden inte kan, inte är prövat mot eller inte får användas till i dag, och vad du behöver tänka på för att inte dra fel slutsatser. Metodstatusen ovanför räknas ur metodregistret; resten är avstämt mot repot det datum som står här.

<a id="begr-viktigast"></a>

### Det viktigaste först: allt är skiss

Floden är i dag ett verktyg för skisser. En metod är skiss tills projektets ägare, efter granskning, klassar den som rapportmetod i metodregistret. En skissmetod duger för att utforska och jämföra alternativ, inte för att pröva ett förslag mot krav.

Använd därför resultaten i tidiga skeden: för att se var ett förslag kan påverka skyfall, sol och dagsljus eller grönstruktur, och var det behövs en fördjupad utredning. Låt inte ett resultat ur Floden ensamt bära ett ställningstagande i en planhandling, och redovisa det inte som en bedömning mot riktvärden eller krav.

Att en beräkning ger exakt samma svar varje gång betyder att den är reproducerbar, inte att den är rätt. Samma sak gäller en liten volymbalans i skyfallet: den visar att vattnet räknas ihop, inte att djupet på en viss plats stämmer. Hur väl metoderna stämmer prövas mot facit och externa referenser; läget står i `docs/VALIDERING.md` och `STATUS.md`.

- Behåll märkningen skiss när du visar en karta eller ett tal. Kartorna i rapporter och via MCP är märkta som skiss.
- Skriv vilket projekt, vilket förslag eller läget idag, och vilket datum resultatet kommer från.
- Skriv att metoden inte är fackgranskad och att resultatet är ett skissunderlag.
- Demokvarteret är påhittat. Tal därifrån säger ingenting om en verklig plats.

**Kan jag använda resultatet i en samrådshandling?** Inte som underlag för ett ställningstagande. Du kan använda det internt för att jämföra alternativ och avgöra vad som behöver utredas vidare. Ska något redovisas i en handling behövs en utredning med granskad metod; Flodens skissunderlag bedömer inte mot krav och har ingen granskning eller signering.

**Får jag visa en bild från Floden utanför projektgruppen?** Bara med tydlig märkning som skiss och med uppgift om projekt, beräkning och datum. Ange källan för underlaget, till exempel ©Lantmäteriet, och kontrollera villkoren för de data som ingår.

**Om resultatet går att upprepa, är det då rätt?** Nej. Reproducerbarhet visar att samma indata ger samma utdata. Om metoden och indata beskriver verkligheten rätt avgörs av validering och granskning, som ännu inte är klar för någon metod.

Källor: `data/mcp/metodstatus.toml`, `docs/RAPPORTER.md`, `docs/MCP.md`, `AGENTS.md`, `docs/VALIDERING.md`, `docs/BESLUT.md`, `docs/DATA.md`

<a id="begr-granskning"></a>

### Validering och granskning

Metoderna är prövade mot syntetiska fall med känt svar, standardiserade testfall och analytiska lösningar. Det visar att beräkningarna gör det de ska i kontrollerade fall, men inte att de stämmer i en verklig stadsmiljö med verkliga data.

Jämförelser mot externa referenser i verkliga områden pågår. De gällande målen och gränserna för tidiga skeden fastställdes 2026-12-04 i `docs/BESLUT.md` (ersätter de tidigare `A13`-gränserna). Göteborgsprovet för uppströms tillrinning uppfyller 2026-12-04-gränserna mot 2D-facit, och jämförelsen av dagsljus mot öppen Radiance (`tools/validera_radiance.py`) är körd på ett öppet Göteborgskvarter; jämförelsen mot SMHI:s 10 m-skyfallskartering kräver lokalt referensraster. Länsstyrelsens äldre lågpunktskartering är en statisk analys utan byggnader och räknas inte som facit.

Ingen oberoende extern fackgranskning av människa är gjord. Reglerna kräver en oberoende granskare och stickprov av en människa innan någon metod kan flyttas från skiss till rapport i `data/mcp/metodstatus.toml`.

Floden använder inga sammanfattande betyg i procent. Uppmätta värden mot gränserna står i `docs/VALIDERING.md`, `STATUS.md` och granskningspaketet.

Källor: `docs/VALIDERING.md`, `docs/BESLUT.md`, `docs/validering/granskningspaket-skyfall-dagsljus/README.md`, `docs/VANTAR-PA-JOEL.md`, `tools/validera_radiance.py`, `AGENTS.md`

<a id="begr-skyfall"></a>

### Skyfall

*Gäller: Skyfall.*

Skyfallet räknas på markytan. Ledningsnätet finns inte som modell: det finns ingen kopplad beräkning av ledningar och brunnar. Avtappning till ledningsnätet anges i stället som en schablon i mm/h, och förvalet är 0 mm/h, det vill säga att ledningsnätet antas vara fullt. Väljer du avtappning, infiltration eller ett förlustförval står värdet och källan under antagandena, och vid detaljplanering ska även en konservativ beräkning redovisas.

- Infiltration och initialförlust beror på markslaget. I de Göteborgsgeografier som jämförelserna bygger på saknas grönytor i markslaget, så infiltrationen blir noll även i gröna områden. Mappningen kan nu föra in marktäckedata (NMD), men det gäller först geografiversioner som mappas om.
- Celler som är klassade som vattenyta får inget vattendjup. Låglänt mark som felaktigt klassats som vatten visar därför ingen översvämning; ett sådant fel är känt på Lindholmen i Göteborg.
- Höjdmodellen kan innehålla byggschakt, brunnar och hål. Floden flaggar mark under −1 m (RH 2000) och vattendjup över 2 m utanför vattenytor som möjliga fel i underlaget, men ändrar inte höjderna. Kontrollera djupa punkter mot verkligheten innan du tolkar dem.
- Takvatten fördelas jämnt längs takfoten, eftersom stuprörens lägen är okända. Saknas takformen räknas taket som sadeltak med vattnet till långsidorna. Gröna tak och fördröjning på taket ingår inte.
- Vatten från områden uppströms geografin kommer in när geografin har en giltig K52-förberäkning (`uppstroms_forberakning`, inklusive öppna recipienter och yttre brytlinjer); utanför kartlagd geografi eller utan K52-förberäkning antas fritt utlopp vid kanten och det flaggas.
- Det snabba grafspåret förutsätter att en sänka svämmar över direkt och har plan vattenyta. Felindikatorn visar var en 2D-beräkning behövs.
- Kartor och rapport visar vattendjup över mark, inte vattenytans nivå i RH 2000.
- Förluster på grövre rutnät räknades för lågt före rättelsen 2026-11-29. Räkna om äldre beräkningar med förluster innan du jämför dem med nya.
- Gränserna i skarvkontrollen för ny mark är förslag och inte fastställda.

Källor: `docs/VATTEN.md`, `docs/UPPSTROMS-METOD.md`, `src/sankgraf/uppstroms.py`, `src/vatten/rimlighet.py`, `src/rapport/referensflode.py`, `docs/validering/granskningspaket-skyfall-dagsljus/README.md`, `src/geografi/mappa.py`, `data/om/floden.toml`, `docs/RAPPORTER.md`, `docs/VANTAR-PA-JOEL.md`

<a id="begr-dagsljus"></a>

### Dagsljus och sol

*Gäller: Dagsljus och sol.*

Dagsljus och sol räknas som direkt himmelsljus och direkt sol över en höjdmodell där byggnaderna är lodräta prismor med platta tak. Reflekterat ljus från mark och fasader ingår inte, och dagsljusfaktor i rum finns inte. VSC räknas bara under mulen himmel enligt CIE.

Jämförelsen mot Radiance (`tools/validera_radiance.py`) är körd på ett öppet Göteborgskvarter med skarpa `A13`-siffror som referens, men metoden är fortsatt `skiss` utan extern mänsklig fackgranskning.

- Taksprång, burspråk, balkonger och indragna fasader finns inte i modellen. Fasadpunkter under utkragningar får för höga värden.
- Sluttande tak räknas som platta på takhöjden. Skuggan från sadeltak överskattas.
- Där byggnadshöjden tas ur Lantmäteriets laser, som saknar byggnadsklass, uppskattas den ur oklassade punkter inne i husets polygon. Träd över ett tak kan ge för höga hus.
- Byggnader utan känd höjd får standardhöjden 10 m. De flaggas, och så gör de resultat som de påverkar.
- Vegetation ingår inte som förval. Med vegetation påslagen räknas trädkronor som ogenomskinliga.
- Saknas grannrutor runt projektet blir horisonten för låg nära kanten, och ljuset överskattas där. Floden varnar för det.
- Utblick och årsstatistik finns inte. Demons förberäknade dagsljusberäkning gäller ett datum.
- Snabbskissen i Steg 2 (WebGPU, `f32`) använder enkel precision och förenklad strålgång utan bilinjär terrängbehandling, vattenmask eller VSC på fasader; skillnader mellan grafikkort accepteras som skiss, lagret bär en fast banderoll och rapporter använder alltid serverns `f64`-beräkning.

Källor: `docs/DAGSLJUS.md`, `docs/SNABBSKISS-PLAN.md`, `docs/BESLUT.md`, `docs/DATA.md`, `docs/validering/granskningspaket-skyfall-dagsljus/README.md`, `docs/RAPPORTER.md`, `src/webb/snabbskiss.py`, `src/webb/api_snabbskiss.py`, `webb/src/flode/snabbskiss.ts`

<a id="begr-ekologi"></a>

### Ekologi och grönytefaktor

*Gäller: Ekologi.*

Ekologin visar hur ett habitatnätverk reagerar på ett förslag, inte vad en art gör. Parametrarna har källor i kommunala modellval, men den biologiska säkerheten är låg, och resultatet är inte jämfört med fältdata eller med kommunernas egna beräkningar.

- Livsmiljö ur NMD är potentiell livsmiljö av okänd kvalitet. NMD har 10 m upplösning, så hus och smala hinder kan försvinna eller bli för breda.
- Inläsningen av NMD och våtmarksinventeringen (VMI) är provad mot syntetiska data; körning mot riktiga filer är inte redovisad.
- Skrivbordskontrollen visar bara publika artfynd. Skyddsklassade arter filtreras bort och ska alltid kontrolleras med behörig ekolog eller länsstyrelsen.
- Grönytefaktorns vikter i kommunprofilerna är skiss och inte avstämda mot kommunernas aktuella mallar eller granskade av projektets ägare.
- Jorddjup, balanskrav mellan ekosystemtjänster och krontäckning ur punktmoln ingår inte i grönytefaktorn. Träd anges som tillägg för hand.
- Ekologi utvecklas inte vidare just nu: skyfall och dagsljus prioriteras.

Källor: `docs/EKOLOGI.md`, `docs/GYF.md`, `data/gyf/profiler.toml`, `docs/VANTAR-PA-JOEL.md`, `PLAN.md`

<a id="begr-luft"></a>

### Luft och mikroklimat

*Gäller: Luft, Mikroklimat.*

Luftdelen räknar vind och spridning i 3D. En beräkning tar lång tid på CPU (körtiderna står i `STATUS.md`), och servern har ingen GPU. Luft är enbart uppmätt på grova rutnät (500 m, `dx = 16/12/8 m`) och är fortsatt okalibrerad (`kalibrerad = False`) i full projektstorlek; därför nekas en 1 km²-körning i förhandsgranskningen med tydliga råd.

- Vindmodellen är inte jämförd mot vindtunneldata eller mätstationer. De testfall som finns är analytiska.
- Med ”Räkna vinden på den här datorn (WebGPU)” räknas vindfälten på användarens grafikkort i enkel precision (`f32`). Servern kontrollerar storlek, stabilitet och kontrollsumma men räknar inte om fälten, och resultat kan skilja något mellan grafikkort. Det är godtaget för resultat och rapporter under utvecklingsskedet (beslut 2026-12-16) och anges i körningen och i rapportens underlag. Pålagd inflödesturbulens stöds inte i webbläsaren.
- Kontrollen mot miljökvalitetsnormen för PM10 räknar inte fram halterna själv. Den behöver en timserie från ett annat verktyg och en bakgrundshalt som du anger, och intervallet är en känslighet för två faktorer, inte ett konfidensintervall.
- Spridningsberäkningen ger årsmedel, inte timvärden. Termisk skiktning ingår inte.
- En ändring i förslaget räknar om hela scenariot; luft har ingen lokal omräkning.
- Värmestress (UTCI och medelstrålningstemperatur) är inte jämförd med SOLWEIG eller UMEP. Modellen utgår från klar himmel om inget annat anges och saknar ytornas värmetröghet.
- Platser med mycket svag vind ligger utanför UTCI-formelns giltighet och markeras som osäkra.

Källor: `docs/LUFT.md`, `data/mcp/metodstatus.toml`, `src/karna/korplan.py`, `bench/forhandsgranskning/README.md`, `docs/MIKROKLIMAT.md`, `docs/BESLUT.md`, `webb/src/kartsida3d.ts`, `PLAN.md`

<a id="begr-buller"></a>

### Buller

*Gäller: Buller.*

Bullerberäkningarna (`buller.nord2000`, `buller.skiss`, `buller.hybrid`) bygger på Nord2000-familjen men är inte konforma med metoden (`nord2000_konform = False`). Alla officiella testfall är inte godkända och årsmedelvärden saknas; läget står i `STATUS.md` och `docs/buller/logg/`.

I webbens rapportflik är `Buller (spärrat)` fortsatt spärrat. Skissrapporter för buller med tvingande brasklapp är öppnade i kärn- och API-lagret (`RAPPORT_SPARRAD = False` enligt beslut 2026-12-04), men de är inte granskade och ersätter aldrig en formell bullerutredning.

Fliken Buller i Karta & analys visar resultat märkta som skiss, ej för beslut. Använd dem inte för att bedöma riktvärden för trafikbuller.

- Ljudvägar som kärnan inte täcker räknas med en enklare modell och flaggas i varningarna.
- Testfallens facit ligger i en lokal mapp och finns inte i det publika repot.

Källor: `docs/buller/KONTRAKT.md`, `src/buller/losare_k21.py`, `src/rapport/r2_domaner.py`, `docs/RAPPORTER.md`, `docs/BESLUT.md`, `webb/src/flode/bullerflik.ts`, `webb/src/flode/rapportskapa.ts`, `data/om/floden.toml`, `PLAN.md`

<a id="begr-data"></a>

### Data och geografier

*Gäller: Projekt.*

De geografier som är konfigurerade med öppna data ligger i Göteborg: provområden kring Haga, Lindholmen och Guldheden och ett större område över centrala Göteborg. Därtill finns det påhittade demokvarteret. Vilka geografier du kan välja ser du under Nytt projekt.

Stockholm är parkerat. Det finns bara ett provområde, byggt på stadens 3D-baskarta, som inte är öppna data; det är stängt för AI och MCP. Mer Stockholmsdata läggs inte på servern innan frågan om bisyssla och informationssäkerhet är utredd. Hägersten-Älvsjö med Skärholmen och hela Stockholm är inte mappade.

- Lantmäteriets öppna laser har 1–2 punkter per m² och ingen byggnadsklass. Den räcker för 1 m celler men ser inte kantstenar. Stadens tätare laser är inte öppen och ingår inte.
- För att hämta Lantmäteriets data behöver du ett eget konto och beställda produkter på Geotorget. En beställning kan ta dagar innan den är aktiv.
- Celler utan höjd gissas inte. De markeras som osäker data och visas som ett rött raster (kryssrutan Visa osäker data); statistiken räknas utan dem och rapporten anger täckningsgraden.
- En beräkning nekas i förväg om minst hälften av en kärnruta saknar höjd.
- Ett projekt hör till en bestämd version av geografin. Nya tilläggsdata kan aktiveras i Projektinställningar utan omräkning; tidigare skyfalls- och dagsljusresultat och ritade förslag ändras inte av det.
- Göteborg publicerar i ett annat koordinatsystem än det Floden räknar i. Det ger ett litet känt skalfel i längd och yta, som står i geografins manifest.

Källor: `data/kommuner/goteborg.toml`, `data/kommuner/stockholm.toml`, `docs/VANTAR-PA-JOEL.md`, `docs/BESLUT.md`, `docs/DATA.md`, `docs/DRIFT.md`, `src/karna/korplan.py`, `src/geografi/kvalitetsgrind.py`, `src/rapport/belaggskalla.py`, `webb/src/flode/arbetsyta-hjalp.ts`, `webb/src/flode/projektinstallningar-logik.ts`, `PLAN.md`

<a id="begr-server"></a>

### Beräkningar och server

*Gäller: Karta & analys.*

Floden körs på en enda liten server utan GPU. Tunga beräkningar körs i egna processer med gränser för minne och tid, och servern tar bara emot ett fåtal beräkningar åt gången. Gränserna är inställningar som den som driver servern kan ändra. Förvalen är:

- Högst 2 beräkningar samtidigt i `docker-compose.prod.yml` (så länge containerns minnesbudget räcker; kodens förval utan miljöinställning är 4) och därefter en kö på 16.
- Tidsgräns 300 sekunder (`FLODEN_JOBB_MAX_TID_S`) och automatiskt härledd minnesgräns per barnprocess när `FLODEN_JOBB_MAX_RAM_MB` lämnas tom (annars angivet tak, kodens fristående standard 2 200 MB). Ett jobb som går över gränsen avbryts; jobb som hunnit bli klara sparas.
- Celltak 4 500 000 celler för skyfall och dagsljus (`FLODEN_MAX_SANKGRAF_CELLER`, `FLODEN_MAX_DAGSLJUS_CELLER`) och 1 000 000 för ekologi.
- Körplanen är kalibrerad mot serverns mätningar (`KALIBRERING`) och nekar en beräkning som överskrider gränsen (eller varnar i bandet 0,8–1,0 × gränsen för kalibrerade lösare och ger råd). Minska då avgränsningen, snäva in soltiden eller öka cellstorleken.
- Under 0,5 GB ledigt diskutrymme stoppas nya beräkningar. Diskutrymmet på servern är begränsat och bevakas.
- Beräkningsarbetare över HTTPS (Spår C): avstängd som förval (`FLODEN_ARBETARE_AKTIV=0`), då nekas jobb som inte ryms på basservern med HTTP 422. När `FLODEN_ARBETARE_AKTIV=1` köas tunga öppna jobb (och K52-förberäkningar över 12 000 000 celler) till arbetaren via presignerade S3-URL:er inom månadstaket `FLODEN_ARBETARE_BUDGET_EUR_PER_MANAD` (förval 10 euro/månad); stängda projekt skickas aldrig till arbetaren.
- Säkerhetskopieringen av kontodatabasen är byggd men behöver verifieras löpande i drift (`floden konto verifiera-backup --s3`). Spara de exporterade rapporter du behöver.

Källor: `docs/DRIFT.md`, `docs/BESLUT.md`, `src/karna/korplan.py`, `PLAN.md`, `docs/VANTAR-PA-JOEL.md`, `docker-compose.prod.yml`, `src/webb/asgi.py`, `src/webb/fragor.py`, `src/webb/api_arbetare.py`, `src/drift/arbetarserver.py`, `src/karna/inbyggda.py`, `src/dagsljus/floden_losare.py`, `src/ekologi/krets.py`

<a id="begr-rapporter"></a>

### Rapporter

*Gäller: Rapport.*

Floden skapar skissunderlag för skyfall, dagsljus och sol, ekologi och luft, som PDF och Word med en teknisk bilaga. Ett skissunderlag sållar och visar var något behöver fördjupas; det bedömer inte mot krav. En formell rapport med bedömning mot krav, granskning och signering finns inte.

Kontrollen inför export stoppar tal som saknar belägg och vissa formuleringar, men den avgör inte om en slutsats är rimlig. Det gör du.

- Buller är spärrat i webbens rapportflik (`Buller (spärrat)`). Skissrapporter för buller via kärn-/API-lagret (`RAPPORT_SPARRAD = False`, `nord2000_konform = False`) bär alltid en tvingande brasklapp.
- En samlad rapport (`samlad`) kan väljas över körbara ämnen (Skyfall, Dagsljus och sol, Ekologi och Luft), men varje del redovisas fortfarande som skissunderlag.
- Webbläsarens WebGPU-snabbskiss (Steg 2, `f32`) når aldrig Steg 3: rapporter om dagsljus använder alltid serverns `f64`-beräkning. Vindfälten i Vind & Luft kan vara räknade i webbläsaren (`f32`) under utvecklingsskedet.
- Kravtexterna i kapitlet Krav och utgångspunkter och frågekatalogens koppling till beräkningarna är inte granskade av projektets ägare.
- Låter du en språkmodell skriva löptexten skriver modellen inga tal, och en annan modell granskar texten, men ingen människa har läst den före export. Läs hela texten och jämför med påståendena i den tekniska bilagan innan rapporten används.
- Dagsljusfaktor i rum, utblick och årsstatistik redovisas som underlag som saknas.
- Rapporter skapade före den grafiska profilen 2026-11-28 underkänns i kontrollen och behöver skapas på nytt.

**Kan jag skicka en rapport till en extern part?** Den är ett skissunderlag utan granskning och signering. Skickar du den, säg att den är en skiss och att metoderna inte är fackgranskade.

Källor: `docs/RAPPORTER.md`, `docs/SNABBSKISS-PLAN.md`, `src/rapport/r2_domaner.py`, `src/rapport/samlad.py`, `src/rapport/resonemang.py`, `webb/src/flode/rapportskapa.ts`, `webb/src/flode/snabbskiss.ts`, `src/webb/snabbskiss.py`, `docs/VANTAR-PA-JOEL.md`, `STATUS.md`

<a id="begr-ai-mcp"></a>

### AI och MCP

*Gäller: AI och MCP.*

En AI-assistent kan styra Floden genom MCP. Floden räknar och äger varje tal; assistenten väljer beräkningar och skriver text. Det hindrar inte att assistenten drar en slutsats som går längre än underlaget, tappar ett förbehåll eller blandar ihop förslag. Kontrollera talen mot beläggen och läs texten själv.

- Kopplingen från Claude-appen med inloggning (OAuth) fungerar inte än: flödet stannar efter godkännandet och arbetet är parkerat. Anslut i stället med en personlig MCP-token från sidan Nycklar.
- En token som skapas på sidan Nycklar får omfånget utredare och kan alltså köra och skriva i dina projekt. Ett snävare omfång (läsare) går inte att välja på sidan Nycklar; det sätts från serverns kommandorad. Återkalla en token som inte används.
- Bara data i dataklassen öppet lämnas ut (K38). Projekt som bygger på data som inte är öppna nekas helt via MCP, även efter beslutet 2026-12-11 om att inloggade användare med projektroll får hämta K51-höjddata till webbläsarens snabbskiss.
- Löptext skriven av en språkmodell går inte att beställa via MCP, och bara Anthropic stöds för den.

Källor: `docs/MCP.md`, `docs/KONTO.md`, `docs/BESLUT.md`, `src/konto/mcptoken.py`, `src/konto/kontoapi.py`, `PLAN.md`, `docs/RAPPORTER.md`, `STATUS.md`

<a id="begr-webb"></a>

### Webb och enheter

*Gäller: Karta & analys.*

Webben är provad automatiskt i Chromium, i bred och smal skärm, men inte på en riktig telefon eller surfplatta. Ritverktygen har stöd för pekskärm, men det är provat med emulerad beröring.

- På smala skärmar ligger ritverktygens rad över kartans knapprad i redigeringsläget.
- Tröskelläget och förlustförvalen i skyfall är provade med automatiska tester men ännu inte genomgångna av projektets ägare i webbläsaren på servern.

Källor: `PLAN.md`, `STATUS.md`

<a id="begr-pa-gang"></a>

### Vad som är på gång

Planen står i `PLAN.md` under Lägesbild. I korthet, utan datum:

- Extern oberoende granskning (`A12`) av skyfall och dagsljus mot 2026-12-04-gränserna och lokalt SMHI 10 m-referensraster.
- Rättning av markslag och vattenmask i Göteborgs geografier före nästa version.
- Därefter beslut om någon metod kan klassas som rapportmetod, och en formell rapport.
- Live-aktivering av beräkningsarbetaren hos Hetzner (`FLODEN_ARBETARE_AKTIV=1`) när serverdriften och tokenrotation är på plats.
- Senare: ledningsnät och radarnederbörd, GPU för luft, Hägersten-Älvsjö med Skärholmen när Stockholmsfrågan är utredd, och inloggning från Claude-appen.

Källor: `PLAN.md`, `docs/VANTAR-PA-JOEL.md`, `docs/BESLUT.md`
