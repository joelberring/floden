# Datakontrakt

Formaten mellan modulerna. Varje kontrakt har en version. En ändring som bryter mot äldre data höjer versionen
och skrivs in i `BESLUT.md`.

Gemensamt för alla:
- Koordinatsystem SWEREF 99 18 00 (EPSG:3011), höjder RH 2000.
- Raster som Cloud Optimized GeoTIFF (COG). Vektor som GeoPackage. Tabeller som Parquet eller CSV.
- Kontrollsumma = sha256 av filens innehåll.

## K0 – Körmanifest `run.json` (v1)

Skrivs av varje körning, oavsett modul.

```json
{
  "kontrakt": "K0/v1",
  "modul": "dynamik",
  "kodversion": "git-sha",
  "start": "2026-11-20T17:00:00+01:00",
  "indata": [{"roll": "sankgraf", "fil": "…", "sha256": "…"}],
  "parametrar": {"…": "…"},
  "utdata": [{"roll": "max_djup", "fil": "…", "sha256": "…"}],
  "matvarden": {"volymfel_rel": 0.0004, "kortid_s": 2.1},
  "varningar": ["12 celler utan markpunkter inom 3 m"]
}
```

## K1 – Markmodell-ruta (v2)

En ruta är 500 × 500 m med 25 m överlapp. Namn: `mm_<E>_<N>` (sydvästra hörnet i meter, utan överlapp).

| Fil | Typ | Innehåll |
| --- | --- | --- |
| `mark.tif` | COG float32, 0,25 m | Markhöjd inklusive byggnader som hinder (byggnadsceller får byggnadens takhöjd eller en fast hinderhöjd) |
| `osakerhet.tif` | COG float32, 0,25 m | Uppskattad standardavvikelse i höjd (m) |
| `markslag.tif` | COG uint8, 0,25 m | Kod enligt tabellen nedan |
| `brytlinjer.gpkg` | lager `brytlinjer` | Linjer med `typ` (kantsten, mur, stödmur, staket, bankkant) och `hojd_m` |
| `oppningar.gpkg` | lager `oppningar` | Trummor, portar och passager: geometri, `typ`, `bredd_m`, `botten_rh2000`, `kalla` |
| `recept.json` | JSON | Källor med sha256, inställningar, kodversion. Receptets egen sha256 är rutans identitet |

Markslagskoder: 1 hårdgjort, 2 tak, 3 grönt tak, 4 gräs, 5 skog, 6 berg i dagen, 7 grus, 8 vatten, 9 byggnad, 0 okänt.

### K1 v2 – gemensam geometri (tillägg)

v2 lägger till filer; v1-filerna är oförändrade, så en v1-ruta läses fortfarande (`karna.geometri` ger tydligt
fel i stället för gissning om en v1-ruta har byggnadsceller, se nedan). En ruta är v2 om `byggnader.gpkg` finns
(då ska `terrang.tif` finnas). `recept.json` har `kontrakt = "K1/v2"` och `installningar.k1_version = 2`.

| Fil | Typ | Innehåll |
| --- | --- | --- |
| `terrang.tif` | COG float32, 0,25 m, samma utsträckning som `mark.tif` | Marken **utan** byggnader och öppningar, men med brytlinjer (kantstenar): `z_med_bryt` i markmodellens bygge |
| `byggnader.gpkg` | lager `byggnader`, Polygon (yttre ring moturs, hål medurs) | Byggnadsregister, se kolumner nedan |
| `vegetation.tif` | COG float32, **1 m** (heltalsmultipel av markrutnätet, samma utsträckning), valfri | Vegetationshöjd över mark (m); 0 = ingen vegetation; ≥ 0,5 m |

`byggnader.gpkg`-kolumner: `byggnad_id` (text, unik, `b_` + 16 hex), `takhojd_rh2000`, `markhojd_rh2000`,
`hojd_m` (= tak − mark, kontrolleras), `takform` (valfri), `andamal` (valfri), `vaningar` (valfri heltal), `kalla`
(text), `osakerhet_hojd_m` (valfri, 1 sigma), `hojdkalla` (`kalla_tak`, `laser_klass6`, `kalla_hojd`,
`kalla_vaningar`, `standard`, `andring`). **Valfri kolumn (tillägg 2026-11-22, ingen versionshöjning):**
`takfall_azimut_grader` (REAL, grader medurs från norr mot den lägre sidan) för pulpettak; läses av takvattnet
(`sankgraf.takvatten.las_takpolygoner`) om den finns, skrivs inte av markmodellen. `takform` tolkas av takvattnet:
`platt`/`flat`, `pulpet`/`skillion`, `sadel`/`sadeltak`/`gabled`/`brutet`/`mansard`/`gambrel`; annat = okänd
(brutet tak) och flaggas.

- **`byggnad_id`** är deterministiskt: sha256 av `kalla` + källans eget id om källan har ett, annars av den
  normaliserade geometrin (1 cm, kanonisk startpunkt och orientering). Hela polygonen (inte den utklippta) skrivs i
  varje ruta den berör, så en byggnad som korsar rutgränsen har samma id i alla rutor. Attribut som härleds ur
  rutans egen terräng (`markhojd_rh2000`) kan skilja sig lite mellan rutor; id och polygon gör det inte.
- **Höjdsättning** (`markmodell.byggnadsregister.hojdsatt_byggnader`): källans absoluta tak > laser klass 6
  (percentil 90 av punkterna i polygonen, minst 5; `osakerhet_hojd_m` = standardavvikelsen, minst 0,15 m) > källans
  `hojd_m` > våningar × 3 m > standard 10 m (osäkerhet 5 m, flaggas i `run.json` varningar). Källans
  `Byggnad.hinderhojd_m` = 10 (standardvärdet) räknas som "okänd".
- **Invariant:** `mark.tif = öppningar(byggnader(terrang.tif))`: i varje polygon `max(terräng, takhojd_rh2000)`
  (platt tak), därefter öppningarna ur `oppningar.gpkg`; `markslag.tif` har 9 i byggnadscellerna utom där en
  öppning gjort dem till 1. Kärnan bygger om `mark.tif` med samma funktioner efter varje K9-ändring.
  **Ändring mot v1:** ett hinder utan känt tak fick förut `+ hinderhojd_m` per cell (följde terrängens lutning); nu är
  taket platt på `markhojd (median) + hojd`. På plan mark är resultatet identiskt.
- **Vegetation, härledning:** laserpunkter klass 3–5 (ASPRS låg/medel/hög vegetation), högsta punkt per 1 m-cell
  minus terrängens cellmedel; under 0,5 m och i byggnadsceller blir 0. Skogsstyrelsens Skogliga grunddata
  (trädhöjd) kan vara källa i stället: läs en lokal fil (hämtad via `data_inlasning.LokalDataCache`) och ge den som
  `vegetation_hojd_m` till `bygg_markmodell_ruta`. Koden laddar inget själv. `vegetation.gpkg` (täthet) är **reserverad**
  men inte byggd i v2.
- **Markslag ur flera källor (additivt tillägg, ingen versionshöjning):** `markslag_kalla.tif` (uint8, 0,25 m, samma
  utsträckning som `markslag.tif`, nodata 255) är **valfri** och skrivs bara när `markslagsytor` (DWG), `belagd_yta_mask`
  eller `ortofoto_markslag` getts till `bygg_markmodell_ruta`; saknas filen gäller bara det tidigare beteendet
  (`markslag.tif` oförändrad, ingen ny nyckel i receptet). Prioritetsordning (förslag, se Öppna beslut i `BESLUT.md`):
  baskartans ytor (byggnad, vatten, hårdgjort, tak, grönt tak, berg, grus, gräs, skog i den ordningen när de överlappar;
  därefter byggnader och öppningar som bränts in) > belagd yta ur laserintensitet (ger markslag 1) > ortofototolkning
  (`OKANT` = ingen uppgift) > standardklass (1 hårdgjort). Källfilens värde: bit 0–1 = avgörande källa (0 standard,
  1 ortofoto, 2 belagd yta ur laser, 3 baskarta); bit 2 (4) = en lägre källa, eller en annan baskartayta, sa något annat
  (högre prioritet vann, cellen flaggas); bit 3 (8) = avgörande källa är ortofoto med konfidens under 0,35; bit 4 (16) = avgörande baskartayta ligger på ett lager med
  status Odefinierad (Stockholms lagergrammatik, se `DATA.md`). Receptet får
  `installningar.markslag_prioritet`, `markslag_standard`, `markslag_svag_konfidens`, `markslag_baskarta_prioritet`
  (+ `markslag_belagd_installningar`) och källorna `markslagsytor` (sha256), `belagd_yta`, `ortofoto_markslag` samt
  `lagerprofil` (sha256 av profilfilen; skrivs när en profil getts, så en ändrad profil ger ny recept-sha256). `run.json`
  får `markslag_celler_<källa>`, `markslag_motsagelser`, `markslag_svaga`, `markslag_osakra_kallor`. Läsare som inte känner filen kan ignorera den.
- **Källor i `recept.json`:** `byggnadskandidater` (sha256 av kandidaternas kanoniska JSON), `byggnadskalla` (sha256 av
  källfilen, satt av CLI:t `--byggnader`), `laser_klasser`, `vegetation_hojd`; byggnadsregistret, terrängen och
  vegetationen finns som utdata (sha256) i `run.json`.
- **Läs-API:** `karna.geometri` – `las_byggnader(ruta)`, `las_terrang`, `las_ytmodell(ruta, vegetation=False)`,
  `las_vegetation`, `las_mark`, `las_markklasser` (se nedan). `las_ytmodell` (DSM) = `max(terräng, tak i polygonerna,
  terräng + vegetationshöjd)` och har **inga** öppningar (en port genom ett hus är ingen öppning i dagsljus/buller).
- **Markklass per domän:** `data/markklasser.toml` har per markslagskod `namn` och tabellerna `[vatten]`, `[luft]`,
  `[buller]`, `[dagsljus]`. Vatten har `initial_faktor` och `ksat_faktor` (samma som `mark_forluster`, ett test håller
  dem lika). **Buller** har `impedansklass` och `rahetsklass` (klassbokstäver; Nord2000-tabellerna står under
  `[buller.impedansklass]` och `[buller.rahetsklass]` på toppnivå) och de härledda kolumnerna
  `flodesresistivitet_kNsm4` och `rahet_m`. **Luft** har `z0_m` (råhetslängd, Davenport–Wieringa) och `lad_m2_m3`
  (bladytetäthet där vegetation står). Dagsljus har inga kolumner än. Buller och luft är märkta
  **preliminära** (`[buller]`/`[luft]` `preliminar = true`; bullers version `markklass/v1`): klassvalen per markslag är
  egna val, inte ur källa. Kod 0 (okänt) har med flit inga värden för buller och luft (flaggas, gissas inte).
  Kolumntillägget höjer inte `version` (bakåtkompatibelt). `Markklasstabell.raster(markslag,
  doman, kolumn)` ger ett rasterlager; saknad kolumn för en förekommande kod ger fel. Filens sha256 hör hemma i recept.

## K2 – Sänkgraf (v2)

**Versioner.** K2/v2 (2026-11-22) lägger till *slutsänkor*. En graf **utan** slutsänkor skrivs som
K2/v1, byte för byte som förut (samma filer, samma 12 kolumner, `kontrakt = "K2/v1"`). En graf **med** minst en
slutsänka skrivs som K2/v2. Läsaren (`sankgraf.k2_las.las_sankgraf_k2`) tar båda. Ändringen är brytande för
läsare som förutsätter att varje rotnod har ett ändligt `overfall_rh2000` (i v2 kan det vara null), därför
versionshöjningen (se `BESLUT.md` 2026-11-22).

`sankgraf.parquet`, en rad per nod:

| Kolumn | Typ | Betydelse |
| --- | --- | --- |
| `nod_id` | int64 | Unik inom grafen |
| `forald_id` | int64 / null | Noden som bildas när denna slås ihop med sin syster |
| `barn_id` | list<int64> | Tomt för lövsänkor |
| `overfall_rh2000` | float64 / null | Nivån där noden svämmar över. **v2:** null för en slutsänka |
| `overfall_x`, `overfall_y` | float64 | Överfallspunkten; för en slutsänka hindrets cell (se nedan) |
| `ut_till_id` | int64 / null | Noden vattnet rinner till vid överfall (null = ut ur området; alltid null för en slutsänka) |
| `volymkurva` | list<struct<z, v_m3>> | Volym som funktion av nivå, monotont ökande; för en slutsänka upp till `hinder_rh2000` |
| `ytkurva` | list<struct<z, a_m2>> | Vattenytans area som funktion av nivå |
| `avrinningsyta_m2` | float64 | Yta som rinner direkt till noden |
| `persistens_m` | float64 | Skillnad mellan överfallsnivå (för en slutsänka: hindret) och botten |
| `osakerhet_m` | float64 | Osäkerhet i överfallsnivån (för en slutsänka: i hindrets cell) |
| `typ` | string | **Bara v2.** `"sanka"` eller `"slutsanka"` |
| `hinder_rh2000` | float64 / null | **Bara v2.** Slutsänkans hinder; null för övriga noder |

`sankgraf.json` har samma fält per nod (plus `botten_rh2000` och `cell_antal`) och i v2 även `antal_slutsankor`.

**Slutsänka** (`typ = "slutsanka"`). Ett fyrgrannsammanhängande område av aktiva celler som inte når rutans kant,
eftersom det helt omges av ogenomträngliga celler (byggnader, markslag 9): typiskt ett slutet kvarter med gård.
Rutans **kant** är där vatten lämnar modellen (HAV); byggnader är hinder, inte utlopp.

- Hela området blir ett träd med en rot: slutsänkan. Den är alltid en rotnod med `forald_id = null`,
  `ut_till_id = null` och `overfall_rh2000 = null`. Inre sänkor i gården är vanliga noder under den.
- **Hinder:** `hinder_rh2000` är den lägsta cellen i ringen av ogenomträngliga celler som gränsar (fyrgrannar)
  till området, med höjden ur `mark.tif` (byggnadens takhöjd). Ligger den under rotens inre sadel används sadeln
  (trädet förblir monotont). Vägen vidare över taket prövas inte; på platta tak (K1 v2) är det samma nivå.
  `overfall_x/y` och `overfall_celler` i `sankgraf_topologi.json` pekar på hindrets cell. **Verkliga trösklar,
  portar och brunnar finns inte i markmodellen**: resultatet ska alltid flaggas (se nedan).
- **Fyllning:** vatten som når slutsänkan stannar där och fyller den efter volymkurvan. Når nivån hindret räknas
  överskottet som utflöde ut ur modellen och flaggas (`over_hinder_m3`); modellen beskriver inte vad som händer
  sedan. I Python (`SankNod`) bär en slutsänka `overfall_rh2000 = hinder_rh2000`, så att statisk fyllning,
  dynamik och 2D-hybrid räknar så utan särfall.
- **Avtappning** (fas 3, mm/h per cell, samma storhet som 2D-lösarens `tvad.kalltermer.Avtappning`) är enda vägen
  ut under hindret: i den händelsestyrda dynamiken (`avtappning_mm_h`) tappas varje nod med summan över sina
  celler. Utan avtappning stannar vattnet.
- Ett instängt område vars ring har en cell **utan höjd** (NaN) blir ingen slutsänka: hindret är okänt och
  `InstangtOmradeFel` kastas.
- Persistensfiltret tar aldrig bort en slutsänka (vattnet har ingen mottagare).

**Regn på tak (takvatten, 2026-11-22).** Regn på byggnadsceller avrinner till marken längs fasaderna i alla
vattnets lösare (graf, dynamik, 2D, hybrid), som standard (`takvatten = true`); reglerna står i `docs/VATTEN.md`
(okänd takform = brutet tak, hälften till varje långsida; ring = hälften till gården). Fördelningen byggs vid
körningen ur rastret och `byggnader.gpkg` och skrivs **inte** i K2 (K2-filerna är oförändrade). `in_m3` = regn på
mark + takvatten till mark och ut över rutkanten; volymbalansen (`volymbalans` i mätvärdena) räknar regnet på hela
rutan. Med `takvatten = false` räknas regn på tak inte (som före 2026-11-22) och redovisas som `tak_ej_raknat_m3`.

**Flaggor i resultat.** När ett resultat innehåller slutsänkor skriver lösarna (K6 `skriv_statiskt_resultat_k6`,
K21 `vatten.statisk_fyllning`, `vatten.blaytor`) `slutsanka.tif` (float32, 1,0 i slutsänkornas celler, NaN annars),
mätvärdena `antal_slutsankor`, `slutsanka_area_m2`, `slutsanka_lagrat_m3`, `slutsanka_max_djup_m`,
`slutsanka_over_hinder_m3` och `slutsankor` (per slutsänka), och varningen *"Slutet område: vattnet har ingen väg ut
i modellen; i verkligheten avgör brunnar, portar och trösklar."* (`sankgraf.typer.SLUTSANKA_VARNING`). Utan
slutsänkor skrivs inget av detta och resultaten är oförändrade; därför höjdes inte lösarnas versioner (resultat
som gick att räkna förut är byte-identiska; det som är nytt gav förut fel och cachades aldrig).

`flodesvagar.gpkg`, lager `flodesvagar`: linjer från varje cellgrupp till sin nod, med `gangtid_s` vid referensdjup.
`cell_till_nod.tif`: COG int64 med nod-id per cell.

Tilläggsfiler (bakåtkompatibla, 2026-11-21) som `skriv_sankgraf_k2` skriver så att grafen kan läsas
tillbaka exakt med `sankgraf.k2_las.las_sankgraf_k2`: `sankgraf_topologi.json` (`ut_lov_id`,
`overfall_celler`; samma `kontrakt` som `sankgraf.json`), `mark_bearbetad.tif` (markhöjd med brytlinjer och
öppningar inbrända, float32) och `markslag.tif`. Läsare som bara behöver kontraktets filer kan bortse från dem.
Negativa värden i `cell_till_nod.tif` är markörer, inte nod-id.

## K3 – Projektlapp (v1)

`lapp.json` + `lapp.gpkg`.

```json
{
  "kontrakt": "K3/v1",
  "lapp_id": "rosteriet-alt-a",
  "bas_recept": ["sha256 av berörda rutors recept"],
  "operationer": [
    {"typ": "hojdyta", "lager": "hojdytor"},
    {"typ": "byggnad", "lager": "byggnader", "entre_rh2000": "kolumn"},
    {"typ": "gata", "lager": "gator", "sektion": "standard-12m"},
    {"typ": "magasin", "lager": "magasin", "volym_m3": "kolumn"},
    {"typ": "markslag", "lager": "markslag"}
  ]
}
```

Gatusektioner definieras i `config.toml` under `[sektioner]` (kantsten, tvärfall, bredder, brunnsavstånd).

**`hojdytor` (tillägg R4, 2026-11-24, additivt; K3 förblir v1).** En höjdyta (`HojdYta`) har som förut `yta_id`, `polygon`, `hojd_rh2000`, `landxml`,
`koordinat_ordning`, `osakerhet_m`, `markslag`. Nya valfria fält (skrivs i `lapp.json` bara när de används, så äldre lappar får oförändrad hash):

| Fält | Betydelse |
| --- | --- |
| `lutning` | Lutande yta i stället för `hojd_rh2000`; exakt en form: `{"punkter": [[E,N,z],...]}` (minst 3, plan i minsta kvadrat), `{"a": [E,N,z], "b": [E,N,z]}` (plan som stiger/faller från a till b, inget tvärfall), `{"punkt": [E,N,z], "fall": 0.02, "riktning_grader": 190}` (fall = m/m nedåt i riktningen, azimut medurs från norr, förval 0) eller `{"hojdlinje_a": [[E,N,z],...], "hojdlinje_b": [[E,N,z],...]}` (två höjdlinjer; z interpoleras efter avståndet till linjerna) |
| `delta_m` | Nivån är basens höjd plus `delta_m` (±) i stället för `hojd_rh2000` |
| `slant_forhallande` | Slänt utanför polygonen, förhållande 1:n (n > 0): bredd W = abs(Δ) · n där Δ = ytans nivå − basens nivå vid närmaste kantpunkt |
| `slant_bredd_m` | Slänt med fast bredd W (alternativ till `slant_forhallande`, inte båda) |
| `slant_markslag` | Markslag på slänten (förval 4, gräs); kräver slänt |

Exakt ett av `hojd_rh2000`, `lutning`, `delta_m` (eller `landxml`, som inte kan kombineras med de nya fälten). **En yta utan `lutning`, `delta_m` och slänt tillämpas exakt som förut**
(hård kant, celler vars centrum ligger i polygonen; samma raster byte för byte). Med något av de nya fälten används exakt kantavstånd (`lapp.markniva`): utan slänt får kantceller höjden
`f · z_ny + (1 − f) · z_bas` med f = exakt täckt andel av cellen (ingen halvcellstrappa); med slänt är höjden inne i polygonen ytans och utanför `z_bas + Δ(p) · (1 − d / W(p))` för
avståndet d < W(p) från närmaste kantpunkt p (rak slänt med lutningen 1/n). Slänten hoppar över byggnadsceller och celler utan höjd, och ger cellerna `osakerhet_m` och markslag 4.

**`terrang` (tillägg 2026-12-16, additivt; K3 förblir v1).** En höjdyta kan i stället för `hojd_rh2000`, `lutning` och `delta_m` ha `terrang`: ett inbäddat höjdraster
`floden-hojdraster/v1` (`lapp.hojdraster`) med `format`, `transform` `[dx, 0, x_min, 0, -dy, y_max]` (EPSG:3011), `bredd`, `hojd`, `noll_m`, `skala_m` (0,001: millimeter),
`typ` (`u2` = uint16 med 65535 som saknas när spannet är under 65,5 m, annars `u4` = uint32 med 4294967295) och `data` (heltalen radvis, little-endian, zlib, base64), högst
4 miljoner celler, och `skarv_m` (0–200, förval 0). Ytans nivå är rastret samplat bilinjärt i cellens mitt (saknas det: basens höjd). Skarven ligger **innanför** polygonen:
höjden är `z_bas + g · (z_terräng − z_bas)` med g = min(1, d / `skarv_m`) för avståndet d från cellens mitt till närmaste kantpunkt (utan skarv g = f, exakt täckt andel
som ovan), så att ytan möter befintlig mark utan trappsteg eller dike. Befintliga byggnadsceller ändras inte. `terrang` kan inte kombineras med `landxml` eller slänt.

## K4 – Regn (v1)

- **Punktregn:** CSV med `tid_s, intensitet_mm_h`, samma över hela området.
- **Rumsligt regn:** COG-serie `regn_<tid_s>.tif` (mm/h) eller NetCDF med dimensionerna tid, y, x.

## K5 – Scenario (v1)

```json
{
  "kontrakt": "K5/v1",
  "regn": "fil eller id",
  "forluster": {"modell": "green-ampt", "initial_mm": 2.0},
  "grundvatten": "normal | hog | fil",
  "tjale": false,
  "brunnar_igensatta_andel": 0.0,
  "ledningar_fulla_fran_start": false,
  "slumpfro": 42
}
```

## K6 – Resultat (v1)

| Fil | Innehåll |
| --- | --- |
| `max_djup.tif` | Maxdjup (m) |
| `max_hastighet.tif` | Maxhastighet (m/s), tom för graf-nivån |
| `fara.tif` | Max av djup × hastighet (m²/s) |
| `tid_till_0_1m.tif`, `tid_till_0_2m.tif` | Sekunder från regnstart, tom där djupet aldrig nås |
| `noder.parquet` | Per nod: `nod_id, t_s, niva_rh2000, volym_m3` (tidsserie) |
| `entreer.csv` | Per entré: `entre_id, max_djup_m, tid_till_gransdjup_s` |
| `osakerhet/` | Samma filer som percentil 10, 50 och 90 när scenarierna körts som ensemble |
| `run.json` | Manifest (K0) med nivå: `graf`, `hybrid` eller `full2d` |

## K7 – Ruttparametrar (v1)

```json
{
  "kontrakt": "K7/v1",
  "fordon": {
    "personbil": {"gransdjup_m": null, "hastighet_per_djup": [[0.0, 1.0], [0.1, 0.5]]},
    "ambulans": {"gransdjup_m": null, "hastighet_per_djup": []},
    "tung_raddningsbil": {"gransdjup_m": null, "hastighet_per_djup": []}
  },
  "entre_gransdjup_m": null,
  "gangavstand_max_m": null,
  "gangvag_djup_max_m": null,
  "gangvag_fara_max_m2_s": null,
  "insatstidsmal_min": {"sjukhus": null, "vardboende": null, "skola": null, "forskola": null}
}
```

`null` betyder att värdet inte är bestämt. Rutt-modulen ska vägra köra skarpt med `null`-värden och tydligt
säga vilka som saknas. Testkörningar använder `config.toml` → `[rutt_test]` med markerade testvärden.
`hastighet_per_djup` är par av (djup_m, andel av normal hastighet).

## K8 – Ruttresultat (v1)

| Fil | Innehåll |
| --- | --- |
| `insatstider.parquet` | `adress_id, station_id, t_s, insatstid_s, torr_insatstid_s` |
| `entreer_nabarhet.parquet` | `entre_id, t_s, status (nabar / langre_gangvag / ej_nabar), gangvag_m` |
| `kritiska_avsnitt.gpkg` | Gatuavsnitt med `vinst` = antal adresser som blir nåbara om avsnittet hålls öppet |
| `run.json` | Manifest |

**Tillägg i webb-API:t (2026-11-23, additivt, K8 förblir v1).** `POST /api/rutt` (testområden och
testvärden, `tillat_testvarden: true`) tar det valfria heltalsfältet `antal_insatser` (0–50, förval 0; annat ger 400).
Är det 0 eller utelämnat är svaret oförändrat. Är det > 0 väljs `k = antal_insatser` vägavsnitt som ska hållas
öppna (CELF, `rutt.kritiska.valj_kritisk_insats_k`, för regnet med längst återkomsttid i körningen; en station i
nätets första nod och en adress i varje övrig nod) och svaret får fältet `rekommenderade_insatser`, en lista i vald ordning:
`kant_id` (text), `marginalvinst`, `kumulativ_vinst` och `vinst_ensam`, alla tre i antal adresser som blir nåbara
(dimensionslösa tal). Fältet saknas när `antal_insatser` är 0 eller när körningen inte har något regn. Äldre klienter ser ingen
skillnad.

## K9 – Planscenario (v1)

Bas + diff, gemensamt för alla moduler (vatten, luft, buller, dagsljus). Kod: `karna.scenario`.

```json
{
  "kontrakt": "K9/v1",
  "scenario_id": "rosteriet-alt-b",
  "nyckel": "sha256 av innehållet (bas_recept, forald, andringar sorterade på andring_id)",
  "bas_recept": ["sha256 av berörda rutors recept (K1)"],
  "forald": "nyckeln till scenariot som detta ärver, eller null",
  "beskrivning": "fri text, ingår inte i nyckeln",
  "andringar": [
    {"typ": "byggnad_ny", "andring_id": "hus1", "geometri": {"type": "Polygon", "coordinates": []},
     "egenskaper": {"hojd_m": 18.0}}
  ]
}
```

Ändringstyper: `byggnad_ny`, `byggnad_bort` (`byggnads_id`), `byggnad_hojd` (`byggnads_id`, `hojd_m`),
`markhojd` (polygon + exakt en av `niva_rh2000`, `lutning`, `delta_m` eller `landxml`, och valfritt `slant`, se nedan), `markslag` (`kod` enligt K1), `gata`, `magasin` (`volym_m3`), `vegetation` (`hojd_m`), `brytlinje_ny`, `brytlinje_bort` och `oppning_ny` (R3, nedan).

Tillämpning på K1 v2 (`karna.geometri.tillampa`): `byggnads_id` är `byggnad_id` i `byggnader.gpkg` (ett id som
finns i ingen ruta i basen ger fel; ett id som bara finns i vissa rutor hoppas över i de andra). `byggnad_ny` kräver
`hojd_m` (över mark) eller `tak_rh2000`, inte entré; id = `andring_id`; valfria `takform`, `andamal`, `vaningar`. Ritverktyget (R6) erbjuder `platt`, `sadel`, `pulpet` och `mansard` (visas i 3D; `hojd_m` är höjden till nocken; sadel och mansard har nocken längs längdaxeln, pulpet faller mot söder; inga nya fält).
`byggnad_hojd` tar exakt en av `hojd_m` (ny höjd över mark), `tak_rh2000` eller `delta_m` (±). `byggnad_bort` tar
valfritt `markslag` (K1-kod för marken efter rivningen; annars närmaste granncellens). `vegetation` sätter
vegetationshöjden över mark (0 tar bort) i polygonen. Alla tre ändringstyperna ger fel på en v1-ruta.
Geometri som GeoJSON i EPSG:3011. En ändring med samma `andring_id` som i föräldern ersätter den.
En fil vars `nyckel` inte stämmer med innehållet avvisas. K3 (projektlapp) är vattnets tillämpning
av ett scenario.

**`brytlinje_ny`, `brytlinje_bort`, `oppning_ny` (tillägg R3, 2026-11-24, additivt; K9 förblir v1).** `geometri` är en GeoJSON `LineString` i EPSG:3011 (minst två olika punkter, längd minst 0,1 m, inom eller i beröring med projektets område).
- `brytlinje_ny`: `egenskaper.typ` (`kantsten`, `mur`, `stodmur`, `staket`, `bankkant`) och `hojd_m` (> 0, m över marken). Blir en K1-brytlinje; sänkgrafen räknar den som kantbarriär (`max(z_u, z_v) + hojd_m`), så en mur leder om vattnet.
- `brytlinje_bort`: en väljarlinje; `egenskaper.tolerans_m` (förval 0,5, högst 5) och valfri `typ`. Den del av basens brytlinjer som ligger inom toleransen från linjen klipps bort (delarna utanför behålls).
- `oppning_ny`: `typ` (`trumma`, `port`, `passage`), `bredd_m` (> 0) och `botten_rh2000` (krävs). Marken sänks till botten längs linjen (aldrig högre än förut) och **brytlinjer inom öppningens bredd klipps bort**, så att en mur släpper igenom vattnet. Ordning i tillämpningen: `brytlinje_bort`, nya brytlinjer, sedan öppningar.
Översättningen K9 -> K3 görs i `karna.k9_till_k1.k9_till_lapp`; `ProjektLapp` (K3) får de additiva fälten `brytlinjer_nya`, `brytlinjer_bort`, `oppningar_nya`, som utelämnas ur `lapp.json` när de är tomma (äldre lappars kontrollsumma är oförändrad). `tillampa_lapp` skriver in dem i `bas_brytlinjer`/`kantstens_brytlinjer`/`oppningar` (öppningens `kalla` är `plan`), utökar `andrad_mask` med cellerna längs ändrade linjer (lokal omräkning) och materialiseringen skriver nya `brytlinjer.gpkg` och `oppningar.gpkg`. Testat i `tests/karna/test_brytlinje_oppning.py`: en sluten mur (2 m) runt en sänka på 100 m² ger 10,0 m³ lagrat mot cirka 22 m³ utan mur, och med en öppning i muren släpps vattnet igenom.

**`markhojd` (tillägg R4, 2026-11-24, additivt; K9 förblir v1).** `egenskaper` får, utöver `niva_rh2000`, `landxml`, `markslag` och `osakerhet_m`:
`lutning` (formerna i K3 ovan), `delta_m` (höj/sänk relativt befintlig mark) och `slant`: `{"forhallande": 3.0}` (1:3) eller `{"bredd_m": 4.0}`, valfritt `"markslag": 4`.
Exakt en av `niva_rh2000`, `lutning`, `delta_m` (annars `ScenarioFel`); `landxml` kan inte kombineras med `lutning`, `delta_m` eller `slant`. Översättningen till K3 är
`karna.k9_till_k1.markhojd_till_hojdyta` (`slant.forhallande` → `slant_forhallande`, `slant.bredd_m` → `slant_bredd_m`, `slant.markslag` → `slant_markslag`). Ett `markhojd` utan de nya
nycklarna ger samma K3-lapp, samma nyckel och samma raster som förut. `delta_m` på `markhojd` gav tidigare fel; det tillämpas nu på K1-rutor (K1 v1 och v2).

**`markhojd.terrang` (tillägg 2026-12-16, additivt; K9 förblir v1).** `egenskaper.terrang` är ett `floden-hojdraster/v1` med `skarv_m` (se K3 `terrang` ovan) och räknas
som höjdkälla: exakt en av `niva_rh2000`, `lutning`, `delta_m` och `terrang`. Det går till K3 `HojdYta.terrang` oförändrat. K50-rollen `mark` tar egenskapen `terrang`
(kontrolleras vid sparning). Webbens 3D-import gör den ur en importerad terräng (`POST /api/projekt/<id>/cad/3d/<uppladdning>/terrang`, svar
`floden-import3d-terrang/v1`: ytan som GeoJSON-feature, cellstorlek, skarv, Z-justering och höjdskillnaden mot projektets `terrang.tif` strax innanför kanten:
median, 5- och 95-percentil, före och efter justeringen). Skarvkontrollens åtgärd (`floden-skarvatgard/v1`) prövar för en sådan yta bredare skarv (10, 20, 40 m,
`slag` `skarv`) i stället för slänt.

## K10 – Utredningsfråga (v1)

En fråga i TOML (eller motsvarande JSON). Kod: `karna.fraga`, `karna.korning`.

```toml
fraga = "dagsljus-grannar"
scenario = "rosteriet-alt-b"
jamfor_med = "rosteriet-alt-a"   # valfritt: båda körs, modulen redovisar B minus A
utdata = ["karta", "tabell"]       # karta, tabell, tabell_per_fastighet, rapportavsnitt, raster

[[analys]]
typ = "vsc_fasad"                  # registrerad av en modul med registrera_analystyp
urval = "befintliga_bostader"
```

Frågans nyckel = sha256 av innehållet med scenariernas nycklar i stället för namnen (frågans namn
ingår inte). Okända nycklar och analystyper som ingen modul registrerat ger fel. Varje analyssteg
körs som en nod i beräkningsgrafen: nyckel = sha256 av lösarens namn och version, parametrar och
indatanycklar; resultatet sparas i `cache/<nyckel>/` med `run.json` (K0).

---

## Gemensam kärna (T20)

Kontrakten nedan bryter inte mot K0–K10. K20 är filformatet för körbara frågor (`floden fraga`)
och bygger på K9-scenarier; K10 är det programmatiska gränssnittet med nodbyggare. Båda finns kvar.

## K11 – Fasadpunkter (v2)

Mätpunkter längs byggnaders fasader, genererade ur byggnadsregistret av
`karna.geometri.fasadpunkter(rutor, steg_m, vaningshojd_m, hojd_over_golv_m=1.5, markprov_m=0.5)`; inte en del av K1. Returnerar
`Fasadpunkter` (numpy-kolumner) som kan skrivas som GeoParquet (`skriv_geoparquet`, EPSG:3011, geometri = punkt).

| Kolumn | Typ | Betydelse |
| --- | --- | --- |
| `fasadpunkt_id` | text | `<byggnad_id>:<ring>-<kant>-<delsegment>:<våning>`, stabilt |
| `byggnad_id` | text | Id i `byggnader.gpkg` |
| `vaning` | int32 | 1 = nedersta |
| `e_m`, `n_m` | float64 | Läge på fasadlinjen (EPSG:3011) |
| `z_rh2000` | float64 | `mark_rh2000 + hojd_over_mark_m` |
| `hojd_over_mark_m` | float64 | `(vaning − 1) · vaningshojd_m + hojd_over_golv_m` över den lokala marken; punkter vid eller över taket utelämnas |
| `mark_rh2000` | float64 | Lokal mark: `terrang.tif` i cellen `markprov_m` utanför fasaden längs normalen (v2) |
| `mark_kalla` | text | `terrang`, eller `byggnad` när terrängen saknas där (utanför rutorna, NaN) och byggnadens `markhojd_rh2000` används (v2) |
| `normal_azimut_grader` | float64 | Utåtriktad normal, kompassvinkel (0 = norr, 90 = öster) |
| `normal_e`, `normal_n` | float64 | Samma normal som enhetsvektor |
| `delbredd_m` | float64 | Fasadlängd punkten representerar (kantens längd / antal punkter på kanten) |

Regler: per kant `ceil(L / steg_m)` punkter mitt i lika långa delsegment (totalt ≈ omkrets / steg; summan av
`delbredd_m` per kant = kantens längd). Yttre ring moturs, hål medurs, normalen till höger om färdriktningen = ut ur
byggnaden (in mot innergården för hål). Fasader som sitter mot en annan byggnad (punkten 5 cm utåt ligger i en annan
polygon) får inga punkter. Våningarna räknas från den lokala marken vid varje fasadpunkt, inte från byggnadens markhöjd:
antal våningar = `vaningar` + de hela våningar som den lokala marken ligger under byggnadens `markhojd_rh2000` om `vaningar`
är angivet, annars `max(1, ⌊(takhojd_rh2000 − mark_rh2000) / vaningshojd_m⌋)`. I en slänt får nedförssidan fler våningar
och uppförssidan färre; når marken taket får fasaden inga punkter. v1 räknade alla fasader från `markhojd_rh2000`
(brytande ändring av `z_rh2000`, därför v2; se `docs/BESLUT.md` 2026-12-16). En byggnad ger
punkter en gång även om den finns i flera rutor. Sorterat på `byggnad_id`. Domänerna utgår från samma punkter.

## K20 – Utredningsfråga (v1)

TOML eller JSON. Relativa sökvägar tolkas relativt frågefilen. Okända fält ger fel.

```toml
kontrakt = "K20/v1"
fraga_id = "ornsberg2-grannar"          # a–z, 0–9, '-', '_'
beskrivning = "…"

[scenarier.<id>]
bas = "…"                               # K1-ruta (mark.tif) eller katalog med K1-rutor mm_E_N/
k9 = ["alt_a.json", "alt_b.json"]       # K9-planscenario, förfäder först (valfritt)
lappar = ["…/lapp.json"]                # K3, tillämpas i ordning efter K9 (valfritt)

[[analyser]]
id = "…"
losare = "<doman>.<namn>"               # K21
scenarier = ["…"]                       # valfritt; utelämnat = alla
parametrar = { … }                      # valideras av lösaren
indata = { <roll> = "fil" }             # roller enligt lösarens indataroller
fokus = [x_min, y_min, x_max, y_max]    # valfritt, EPSG:3011: bara rutor vars mittpunkt ligger inom
                                        # rutan körs (övriga rutor är kontext för grannar)
beror_pa = ["<analys-id>"]              # valfritt; cykler ger fel

[[jamforelser]]                         # valfritt
analys = "…"
utdata = "<roll>"                       # GeoTIFF i K1-rutnätet
fore = "<scenario>"
efter = "<scenario>"
troskel = 0.0                           # för ytmåtten
```

Utdata från `floden fraga kor` i `resultat/<fraga_id>/` (eller `--ut`):

| Fil | Innehåll |
| --- | --- |
| `<analys>/<scenario>[/<ruta_id>]/` | Lösarens filer + K0 `run.json` |
| `jamforelser/<analys>_<roll>_<efter>_minus_<fore>/` | `diff.tif` (globalt) eller `<ruta_id>.tif` |
| `sammanstallning.json` | Scenarier med rutors hash, alla jobb med nyckel, `fran_cache`, körtid, mätvärden, varningar, jämförelsemått |
| `run.json` | K0-manifest för hela frågan |

**Vattnets antaganden i K20 (2026-11-22, inga formatändringar).** `vatten.statisk_fyllning` (version 2) och
`vatten.dynamik` (version 1) tar `takvatten` (bool, standard true), `takvatten_andel_ledning` (0–1, standard 0),
`avtappning_mm_h` (≥ 0, standard 0 = ledningsnätet antas fullt) och `avtappning_omraden` (lista
`{geometri, mm_h}`, EPSG:3011), samt valfri indataroll `avtappning_omraden` (GeoJSON/GeoPackage med
`avtappning_mm_h`). Statisk fyllning med avtappning kräver `varaktighet_min` (eller IDF-regn). `vatten.dynamik` tar
regnet som `regn_tid_s` + `regn_mm_h` eller som IDF-parametrarna, och `slut_tid_s`. Mätvärdena får
`takvatten_*`, `avtappning_mm_h`, `avtappning_kalla`, `avtappning_antagande`, `avtappat_m3` och `volymbalans`;
webben visar `takvatten_antagande` och `avtappning_antagande` under Antaganden.

## K21 – Lösare (v1)

Python-gränssnitt `karna.losare.Losare`. Se `docs/ANSLUTA_LOSARE.md`.

| Del | Krav |
| --- | --- |
| `namn` | `<doman>.<namn>`, domän ∈ {vatten, luft, buller, dagsljus, ekologi, geometri, ovrigt} (`ekologi` tillagd 2026-11-23 för `ekologi.konnektivitet`, K45; ett värde till i listan, bakåtkompatibelt, K21 förblir v1) |
| `version` | Sträng. Höjs när resultatet kan ändras för samma indata. Ingår i nyckeln |
| `indataroller`, `valfria_indataroller` | Roller frågan måste ange resp. får ange (tillägg 2026-11-21, bakåtkompatibelt: lösare utan `valfria_indataroller` beter sig som förut; K21 förblir v1) |
| `validera_parametrar(p)` | Returnerar fullständiga parametrar med standardvärden; okända ger `LosarFel` |
| `paverkansradie_m(p)` | `None` = globalt jobb; tal ≥ 0 = rutvisa jobb, nyckeln beror bara på rutor närmare än radien |
| `kor(kontext)` | Skriver i `kontext.utmapp`, returnerar `LosarUtdata(filer, matvarden, varningar)`. Får parametrarna i kanonisk form (samma som hashades). Rutvisa jobb ser bara rutorna i nyckeln |
| Registrering | `src/<paket>/floden_losare.py` med `LOSARE: list[Losare]`, upptäcks automatiskt |

**Jobbnyckel** = sha256 av kanonisk JSON (sorterade nycklar, flyttal med `repr`, heltalsvärda
flyttal som heltal, NaN förbjudet) över: lösarens namn och version, validerade parametrar,
sha256 för extra indata, radie, ruta, `[ruta_id, rutans innehållshash]` för berörda rutor och
nycklarna för de jobb man beror på.

**K9 på K1-rutor:** kedjan plattas ut (`karna.scenario.platta_ut`) och översätts till en K3-lapp
(`karna.k9_till_k1`; `vatten.scenario_lapp` är ett tunt lager ovanpå samma funktion). Alla `bas_recept` i K9 måste finnas
bland basrutornas `recept.json`, annars fel. På K1 v2-rutor tillämpas `byggnad_ny`,
`byggnad_bort`, `byggnad_hojd` och `vegetation` av `karna.geometri` (se K9); på v1-rutor ger de tre senare
fel. Nyckeln beror på de utplattade
ändringarna, inte på hur kedjan är uppdelad.

**Lappnyckel** (scenario med lapp, per ruta) = sha256 över basrutans hash, `lapp.json`,
sha256 för varje LandXML-fil lappen pekar på (relativ sökväg tolkas relativt lappfilen) och de
gatusektioner ur `config.toml` som lappen använder.

**Rutans innehållshash** = sha256 av kanonisk lista `[relativ sökväg, filens sha256]` för alla
filer i rutans katalog. En lapp som inte ändrar en ruta lämnar dess hash orörd.

**Additiva K21-utdata för flernivå-buller (`buller.skiss`, `buller.hybrid`, tillagt 2026-12-11):**
Utöver K21-basutdata (`ekvivalent_ljudniva_dba.tif`, `fasad_buller.geojson`, `buller_sammanfattning.json`)
lämnar `buller.skiss` och `buller.hybrid` följande strikt additiva, valfria fält (`K21` förblir `v1`, `nord2000_konform = false`, `metodstatus = "skiss"`):
- **Valfria raster:** `ljudniva_min_dba.tif` (roll `ljudniva_min`, `float32` COG, EPSG:3011, `nodata = NaN`), `ljudniva_max_dba.tif` (roll `ljudniva_max`, `float32` COG, EPSG:3011, `nodata = NaN`) samt `flagga_mask.tif` (roll `flagga_mask`, `uint8` COG, `nodata = 255`, bitmask: bit 0 `NARA_RIKTVARDE`, bit 1 `SKUGGZONSKANT`, bit 2 `SLUTEN_GARD`, bit 3 `LANG_MJUK_MARK`, bit 4 `OSAKER_MARKSLAG`; listad i `karna.jamfor.ICKE_RASTER_UTDATA` så K20 `[[jamforelser]]` hoppar över den).
- **Additiva fält på varje feature i `fasad_buller.geojson`:** `ljudniva_min_dba` (`float | null`), `ljudniva_max_dba` (`float | null`), `flaggor` (`int`, bitmask), `topp_kallor` (lista av högst 3 objekt `{vag_id, andel_pct, niva_dba}`), `berakningsmetod` (`"skiss" | "nord2000_oktav" | "nord2000_full"`).
- **Additiva fält i `buller_sammanfattning.json`:** `metod` (`"skiss" | "hybrid"`), `vaxel_avklippt` (`bool`), `antal_overblivna` (`int`), `antal_flaggade_fasadpunkter` (`int`), `antal_nord2000_omraknade` (`int`), `fasad_kalla` (`"k11" | "fallback" | "ingen"`), med alla befintliga standardnycklar bevarade.

## K22 – Resultatcache (v1)

Katalog (standard `data/cache/karna/`, inte i git):

```
jobb/<nn>/<nyckel>/      nyckel.json, utdata/, utdata.json, run.json, .klar
scenarier/<nn>/<nyckel>/ ruta/ (K1-ruta med lapp tillämpad) eller bara .klar om lappen inte ändrade rutan
```

`<nn>` är nyckelns två första hextecken. En post räknas som klar bara om `.klar` finns.
Poster skrivs i en temporär katalog och flyttas på plats atomärt. Cachen kan raderas när som
helst; den byggs upp igen från recepten.

## K30 – Beställning (v1)

Valfri beställning som styr vilka katalogfrågor ett skissunderlag tar med och hur ingressen
skrivs (R2, `src/rapport/bestallning.py`). Lagras i `<rapportmapp>/bestallningar/b-<12 hex>.json`
och som kopia i K33 (`bestallning`). Innehåller ingen personuppgift (syftet kontrolleras mot
e-postadress och personnummer).

```json
{
  "kontrakt": "K30/v1",
  "bestallning_id": "b-0a1b2c3d4e5f",
  "syfte": "Skissa hur ett höjt hus påverkar sol på marken och dagsljus vid fasad",
  "skede": "skiss",                       // skiss | planunderlag (planunderlag kan inte köras förrän R3)
  "mottagare_roll": "planhandlaggare",    // planhandlaggare | byggaktor | granskare
  "amnen": ["dagsljus", "sol"],           // skyfall | dagsljus | sol | luft | buller (en rapport per beställning)
  "projekt": "demokvarteret",
  "skapad": "2026-11-23T09:00:00+00:00",
  "fragor": [],                           // uttryckliga frågor (id); går före urvalet
  "villkor": [],                          // filtrerar på frågans villkor
  "bara_med_underlag": true,              // bara frågor Floden kan besvara helt eller delvis
  "scenario": {"fore": "bas", "efter": ["hojd", "nytt_hus"]},   // eller null
  "urval": ["DL-02", "DL-10", "…"],       // frågorna som beställningen ger
  "utelamnade": 15,                       // frågor i ämnena som inte kom med
  "katalog": {"granskningsdatum": "2026-11-21"}
}
```

Urval: uttryckliga `fragor` annars ämnenas frågor, filtrerade på `villkor`, mottagarrollens
frågetyper och `bara_med_underlag`. Tomt urval ger fel.

## K32 – Påstående och belägg (v1)

Ett påstående i en rapport (R1, `src/rapport/pastaende.py`). Lagras i K33 (`pastaenden`). Tal i
`text` står bara som platshållare `{{matt:<adress>[|avrundning=…][|enhet=…][|tecken=ja][|format=exp]}}`;
siffror utanför platshållare är fel (utom beteckningar som `SK-06`, `RH 2000`, `EPSG:3011`). Se
`docs/RAPPORTER.md`.

```json
{
  "kontrakt": "K32/v1",
  "pastaende_id": "p-006",
  "fraga_id": "SK-06",
  "status": "visat",                       // visat | avvikelse | villkorat | underlag_saknas | ej_tillampligt
  "text": "… djupare än tröskeln på {{matt:jamforelse.skyfall_max_djup_efter_minus_fore.yta_okning_m2}} mark …",
  "fordjupning": "ja",                     // nej | ja | kan_inte_avgoras (trafikljus grön | gul | röd)
  "mottagare": "hela_omradet",             // valfri: rapportens mottagare eller hela_omradet
  "forutsattning": null, "ansvarig_funktion": null,   // krävs för villkorat
  "motivering": null,                      // krävs för ej_tillampligt
  "saknat_underlag": [],                   // krävs för underlag_saknas
  "forfattare": "ai",                      // ai | manniska | referensflode
  "modell": "…", "tid": "2026-11-22T08:00:00+00:00",
  "bedomningsgrund": null, "granskning": null,        // nivå 2 (R3), null i nivå 1
  "belagg": [{
    "adress": "jamforelse.skyfall_max_djup_efter_minus_fore.yta_okning_m2",
    "korning_id": "demo-vatten",
    "fil": "jamforelser/skyfall_max_djup_efter_minus_fore/diff.tif", "fil_sha256": "…",
    "manifest": "run.json", "manifest_sha256": "…",          // K0-manifestet som belägget vilar på
    "analys": "skyfall", "losare": "vatten.statisk_fyllning", "scenarier": ["fore", "efter"],
    "mottagare": "hela beräkningsområdet",
    "namnare": "mark i hela beräkningsområdet; byggnadernas tak undantagna",
    "matt": "max_djup:yta_okning_m2", "storhet": "skillnad i vattendjup över markytan",
    "enhet": "m²", "tidsdefinition": "läget vid regnets slut (statisk fyllning, inget förlopp)",
    "statistik": "yta på mark där värdet ökat mer än tröskeln 0,01 m",
    "varde": 3258.0,                       // före avrundning
    "upplosning": 1.0,                     // minsta meningsfulla steg (ytmått: cellens yta)
    "jamforbarhet": "<sha256 av analysens parametrar utan jobbnyckel>",
    "regn": "Stockholmsregn 2024, återkomsttid 100 år, …",
    "bedomningsgrund": null                // nivå 2
  }]
}
```

Adresser: `jamforelse.<namn>.<mått>`, `matvarde.<analys>.<scenario>[.<ruta>].<namn>`,
`omrade.<mottagare>.<lager_id>.<statistik>` (mottagaren `hela_omradet` är hela beräkningsområdet;
statistiken `yta_m2` är ytan med värde), samt för dagsljus (R2) `fasad.vsc.<scenario>.<mått>`,
`fasad.vsc.<parameter>` och `fasadjamforelse.vsc.<före>.<efter>.<mått>` och jämförelsemåttet
`yta_minskning_over_<X>h_m2`. Belägg skapas bara av Floden
(`rapport.belaggskalla.FlodenBelaggKalla`) ur samma källa som MCP och webben
(`FlodenTjanst.jamfor` = `FragaTjanst.marksiffror`, `resultat_sammanfattning`, `resultat_varde`).

## K33 – Rapport (v1)

`<rapportmapp>/<rapport_id>/rapport.json` (standard `data/lokal/rapporter/`, utanför git), med
`kartor/<kart_id>.png`, `export/<rapport_id>.docx|.pdf` (och `export/<rapport_id>_bilaga.docx|.pdf` när den tekniska bilagan är ett eget dokument; exportposten har då `bilaga_fil` och `bilaga_sha256`) och `resurser/` (lokal logotyp och lokala
typsnitt, namngivna efter sha256). `rapport_id` = `r-` + 12 hex.

| Fält | Innehåll |
| --- | --- |
| `kontrakt` | `"K33/v1"` |
| `rapport_id`, `niva` (1), `amne` (`skyfall` eller `dagsljus`), `projekt`, `titel`, `skapad` | |
| `fragor` | Frågornas id ur katalogen; `katalog` har filen, källäget och frågornas text |
| `bestallning` | Valfritt (tillagt 2026-11-23, ingen versionsökning: äldre rapporter utan fältet läses som förut). K30, eller null |
| `korningar` | Per körning: `underlag` (tillagt 2026-11-24, additivt: `{slag: forslag|egen|demo|okand, scenario: {slug, namn}|null}`; handlingsrutan säger vad rapporten bygger på), `korning_id`, `fraga_id`, `beskrivning`, `kodversion`, `manifest`, `manifest_sha256`, `start`, `analyser` (analys, lösare, scenarier), `jamforelser`, `antaganden`, `scenarier` |
| `mottagare` | `[{namn, polygon [[e, n], …] EPSG:3011, beskrivning}]` |
| `pastaenden` | K32 |
| `kartor` | `{kart_id, korning_id, jamforelse, analys, lager_id, typ (bas/scenario/skillnad), scenario, fil, png_sha256, bildtext, meta {norr, skalstock_m, enhet, skala, cellstorlek_m, kartutsnitt, utsnitt, metodstatus, roll, rubrik (valfri: kartans rubrik i klarspråk)}}`; `bildtext` är Flodens neutrala bildtext; dokumentet visar den i rapportens språkprofil |
| `metoder` | Per lösare: `losare`, `visningsnamn`, `version`, `status` (skiss/rapport), `underlag`, `anmarkning` |
| `metodnotis` | `{ai_stod, modeller, ansvarig_utredare}` (ansvarig valfri i nivå 1, krävs i nivå 2) |
| `dataklass` | Projektets klass enligt policyn; bara `oppet` exporteras i nivå 1 |
| `handelser` | `{tid, handelse, av, modell, detalj}`: skapad, påstående tillagt/borttaget, kontroll, export |
| `kontroll` | Senaste kontrollen: `{godkand, tid, punkter: [{id, rubrik, godkand, granskat, fel}]}` |
| `exporter` | `{format (word/pdf), fil, sha256, tid, typsnitt (valfri: [{roll, familj, sha256}] för inbäddade lokala typsnitt)}` |
| `skede`, `revision`, `bedomningsgrunder`, `granskning`, `signering` | Nivå 2 (R3), förberedda |
| `resonemang` | Valfritt (tillagt 2026-11-29, ingen versionsökning: fältet saknas i rapporter utan AI-skriven löptext). `{version: 1, kapitel: {sammanfattning\|resultat\|analys\|diskussion: [{text, stoder: [pastaende_id]}]}, pastaenden_sha256, leverantor, skribent, granskare, prompt_sha256, tid, tokens: {in, ut}, granskning: [{kapitel, forsok, godkand, anmarkningar}], avvisade: {kapitel: orsak}}`. `text` har platshållare (`{{matt:<adress>}}`), aldrig ifyllda tal. Gäller bara när `pastaenden_sha256` stämmer med rapportens påståenden. Se `docs/RAPPORTER.md` och `src/rapport/resonemang.py` |
| `installningar` | Valfritt (tillagt 2026-11-22, ingen versionsökning: äldre rapporter utan fältet läses med förvalen). `{sprakprofil ("sbk" \| "neutral"), numrerade_rubriker, numrerade_figurer, avsandare, diarienummer, handlaggare, accentfarg (hex utan #), logotyp, typsnitt_brodtext, typsnitt_rubriker, separat_bilaga, disposition ("utredning" \| "protokoll"; tillagt 2026-11-29, förval "utredning")}`; filerna som `{sha256, filtyp, familj}` eller null, aldrig sökvägar. Kopian ligger i `resurser/<sha256><filtyp>` i rapportmappen. Se `docs/RAPPORTER.md` |

MCP-körloggens rader får fältet `rapport_id` (lista) när ett anrop rör en rapport
(tillägg i `floden-korlogg/v1`, äldre rader saknar fältet).

## K34 – Bifurkationspunkter `floden-bifurkationer/v1` (v1)

Registrerat 2026-11-23 i efterhand: formatet fanns redan i koden (`sankgraf.bifurkation`) utan kontrakt.
Ingen ändring av formatet, så versionen är v1. Topologiskt känsliga överfallspunkter i sänkgrafen:
punkter där vattnets utlopp kan byta väg inom höjdosäkerheten (Q2, `docs/MATEMATIK.md`).

**Skrivs av** `sankgraf.bifurkation.skriv_bifurkationer_json` (fil `bifurkationer.json`; anropas av
`tools/exportera_q2_underlag.py`). Samma punkter skrivs som GeoPackage av `skriv_bifurkationer_gpkg`
(`bifurkationer.gpkg`, lager `bifurkationer`, punktgeometri på överfallet, EPSG från argumentet, förval
3011; attributen som nedan utom koordinaterna, och den alternativa sadelns läge ingår inte). **Läses av** inget i Floden idag (testerna
`tests/sankgraf/test_bifurkation.py` läser tillbaka filen); avsedd för skissrapport, webb och forskningspartens analys.
Punkterna finns också inbäddade i svaret från `POST /api/analys/bifurkationer` (K36).

| Fält | Typ | Enhet | Innehåll |
| --- | --- | --- | --- |
| `format` | text | | `"floden-bifurkationer/v1"` |
| `k_sigma` | tal | (antal σ) | Instabil om säkerhetsmarginalen ≤ `k_sigma` (förval 2,0) |
| `referensregn_mm` | tal | mm | Regndjup som `paverkad_volym_m3` räknas med (förval 100) |
| `antal_instabila`, `antal_totalt` | heltal | st | Antal punkter med `instabil = true` respektive alla punkter i listan |
| `punkter` | lista | | Sorterad: störst `paverkad_volym_m3` först, sedan minst `sakerhetsmarginal`, sedan `nod_id` |

Punkt (`punkter[]`):

| Fält | Typ | Enhet | Innehåll |
| --- | --- | --- | --- |
| `nod_id` | heltal | | Sänkgrafens nod vars utlopp är känsligt |
| `primar_ut_till_id`, `alternativ_ut_till_id` | heltal eller null | | Nuvarande utloppsmål och konkurrerande mål (null = havet/rutans rand, eller okänt) |
| `overfall_hojd_m`, `alternativ_hojd_m` | tal | m RH 2000 | Höjd på primär respektive lägsta alternativa sadel |
| `marginal_m` | tal | m | `max(0, alternativ − överfall)` |
| `osakerhet_komb_m` | tal | m | `√(σ_överfall² + σ_alternativ²)`, 1 σ i höjd |
| `sakerhetsmarginal` | tal eller null | (antal σ) | `marginal_m / osakerhet_komb_m`; null när σ = 0 och marginalen > 0 (oändlig) |
| `instabil` | bool | | `sakerhetsmarginal ≤ k_sigma` |
| `overfall_x`, `overfall_y`, `alternativ_x`, `alternativ_y` | tal | m, EPSG:3011 | Sadlarnas lägen (grafens koordinatsystem; filen har inget eget `epsg`-fält) |
| `paverkad_avrinningsyta_m2` | tal | m² | Uppströms avrinningsyta som når noden |
| `paverkad_volym_m3` | tal | m³ | `paverkad_avrinningsyta_m2 × referensregn_mm / 1000` |

## K35 – Bifiltreringsunderlag `floden-bifiltrering/v1` (v1)

Registrerat 2026-11-23 i efterhand (ingen formatändring). Rent, GIS-fritt dataset av sänkgrafen för
bigraderade k[x, y]-experiment (2-parameterpersistens, Q2).

**Skrivs av** `sankgraf.bifurkation.exportera_bifiltrering_json` (fil `bifiltrering_q2.json`; anropas av
`tools/exportera_q2_underlag.py`). **Läses av** inget i Floden (testerna läser tillbaka filen); avsedd för
Forskningspartens externa experiment i Python eller Macaulay2.

| Fält | Typ | Enhet | Innehåll |
| --- | --- | --- | --- |
| `format` | text | | `"floden-bifiltrering/v1"` |
| `epsg` | heltal | | Grafens koordinatsystem (3011) |
| `hav_nod_id` | heltal | | Nod-id som betyder havet/rutans rand i `till_nod` (−1) |
| `antal_noder`, `antal_sadelkanter` | heltal | st | Längden på listorna nedan |
| `noder` | lista | | En post per sänkgrafsnod, sorterad på `nod_id` |
| `sadelkanter` | lista | | Lägsta sadel mellan varje par av grannlövregioner (4-grannar) och mellan en lövregion och havet |

Nod (`noder[]`): `nod_id` (heltal), `ar_lov`, `ar_slutsanka` (bool), `forald_id`, `ut_till_id` (heltal
eller null), `barn_id` (lista av heltal), `botten_hojd_m` (m RH 2000), `overfall_hojd_m` (m RH 2000, null för
slutsänka), `persistens_m` (m), `osakerhet_m` (m, 1 σ i höjd), `avrinningsyta_m2` (m²), `max_volym_m3` (m³).

Sadelkant (`sadelkanter[]`): `fran_nod`, `till_nod` (heltal; −1 = havet), `sadel_hojd_m` (m RH 2000),
`sadel_osakerhet_m` (m, 1 σ), `x`, `y` (m, EPSG i `epsg`).

## K36 – Bifurkationsanalys i webb-API `floden-bifurkation-felindikator/v1` (v1)

Registrerat 2026-11-23 i efterhand (ingen formatändring). Ett JSON-svar, ingen fil: svaret på
`POST /api/analys/bifurkationer` med kroppen `{omrade_id, k_sigma (förval 2,0), referensregn_mm (förval 100)}`.

**Skrivs av** `FlodenWebbTjanst.kor_bifurkation_analys` i `src/webb/api.py`, som kör
`detektera_bifurkationer` och `tvad.felindikator.berakna_2d_felindikator` på områdets basgraf.
**Läses av** webbklienten (`webb/src/karta/kartapi.ts`, `BifurkationAnalysSvar`, resultatpanelen i `webb/src/flode/resultat.ts` och `osakerhet.ts`).

| Fält | Typ | Enhet | Innehåll |
| --- | --- | --- | --- |
| `format` | text | | `"floden-bifurkation-felindikator/v1"` |
| `omrade_id` | text | | Området som analyserades |
| `k_sigma`, `referensregn_mm` | tal | (antal σ), mm | Som i K34 |
| `antal_instabila` | heltal | st | Antal punkter i `punkter` (bara instabila) |
| `punkter` | lista | | Punkter enligt K34, bara de med `instabil = true`; koordinater i EPSG:3011 (m) |
| `felindikator` | objekt | | A posteriori-bedömning av var 2D-lösaren behövs, se nedan |

`felindikator`: `andel_2d_yta` (andel 0–1, ingen procent), `antal_2d_celler`, `antal_aktiva_celler`
(celler utan byggnad), `antal_noder_2d`, `antal_noder_totalt` (heltal, st). Masken över rekommenderade
2D-celler (`rekommenderad_2d_mask`) ingår inte i svaret.

## K37 – Benchmark `floden-benchmark/v1` och provfall `floden-prov-webgpu/v1` (v1)

Nästa lediga nummer efter K36 (kontrollerat mot `main` 2026-11-23). Två JSON-format som hör ihop:
benchmarkdokumentet som både servern och webbläsaren skriver, och API-svaret med provfallets indata och facit.

### Benchmarkdokumentet `floden-benchmark/v1`

**Skrivs av** `floden benchmark --ut fil.json` (`src/benchmark/`, källa `"server"`) och av provsidan
`#/prov/webgpu` (`webb/src/prov/benchmarkFormat.ts`, källa `"webblasare"`). **Läses av** `floden benchmark --jamfor`
och människor. Reglerna kontrolleras av `benchmark.format.kontrollera` (Python) och `kontrolleraDokument` (TypeScript);
filen `tests/benchmark/exempel_webblasare.json` kontrolleras av båda.

| Fält | Typ | Innehåll |
| --- | --- | --- |
| `format` | text | `"floden-benchmark/v1"` |
| `kalla` | text | `"server"` eller `"webblasare"` |
| `skapad_utc` | text | ÅÅÅÅ-MM-DDTHH:MM:SSZ |
| `kodversion` | text | git-revision (K0). För webbläsaren: serverns revision vid hämtningen av provfallet |
| `maskin` | objekt | Server: `cpu`, `karnor`, `karnor_tillgangliga`, `minne_totalt_mb`, `os`, `python`, `numpy`, `rust_karna` (`tillganglig`, `sokvag`, `anvands_i_svit`). Webbläsare: `gpu` (`tillganglig`, `adapter`, `begransningar`) och `webblasare` (`user_agent`, `sprak`, `enhetsminne_gb`); övriga fält `null`. Fält utan värde är `null`, aldrig utelämnade |
| `installning` | objekt | `uppvarmning`, `upprepningar`, `tidsmatt`, `minnesmatt` (text om hur det mättes) |
| `anmarkning` | text | Fri text. Webbläsardokument anger alltid att klientens f32-tal bara är skissläge |
| `delar` | objekt | Nycklar `skyfall`, `dagsljus`, `luft`, `buller`; varje värde `{status, skal, fall}` |

`delar.<namn>.status`: `"kord"`, `"hoppas_over"` eller `"kraver_lokal_kallmapp"`. Är den inte `"kord"` ska `skal`
vara en text. `fall` är en lista; varje fall har `id`, `namn`, `status` (`"ok"`, `"fel"`, `"hoppas_over"`) och, när
status inte är `"ok"`, ett `skal`. Ett fall med status `"ok"` har:

| Fält | Enhet | Innehåll |
| --- | --- | --- |
| `tid_s` | s | `{median, min, max, n, alla}`: tidtagna körningar efter uppvärmning. Medianen jämförs |
| `minne` | MB | Server: `rss_start_mb`, `rss_topp_mb`, `rss_okning_mb` (processens högsta RSS, `VmHWM`, egen process per fall) och `tracemalloc_topp_mb` (separat körning). Webbläsare: `gpu_buffrar_mb` (summan av skapade buffertar, beräknad). Får vara `{}` |
| `avvikelse` | | `null` om fallet saknar facit. Annars `{varde, enhet, grans, godkand, beskrivning, matt}`: `varde` är fallets eget mått mot facit (största fel), `grans` är gränsen testsviten använder (eller `null`), `godkand = varde <= grans`, `matt` är extra tal (t.ex. `medelfel`, `andel_over_tolerans`) |
| `extra` | | Fri ordbok med uppgifter om fallet (storlekar, delresultat). Jämförs inte |

Inga värden får vara `NaN` eller oändliga (de går inte att skriva som JSON). Ett oändligt GPU-fel skrivs som
`avvikelse.varde = 1.797e308` med `godkand = false` och `matt.antal_ickeandliga > 0`.

**Jämförelse** (`--jamfor gammal.json`): fall matchas på `delar.<del>` och `id`; måtten `tid_s.median`,
`minne.rss_topp_mb`, `minne.tracemalloc_topp_mb` och `avvikelse.varde` jämförs, och ett mått som ökat med mer än
tröskeln (förval 25 %, `--troskel-procent`) flaggas som försämring (slutkod 1). Dokument från olika maskiner eller
källor jämförs men märks som osäkra.

### Provfall `floden-prov-webgpu/v1` (webb-API)

`GET /api/prov/webgpu/fall` ger katalogen och `GET /api/prov/webgpu/fall/<id>` ger indata och facit, som JSON.
Bara superadmin när inloggning är på (403 annars); öppet lokalt när inloggning är av. Skrivs av `webb/prov.py`
med `benchmark.provfall`; läses av `webb/src/prov/webgpuProv.ts`. Fält (matriser):
`{"dtyp": "float32" | "uint8", "form": [rader, kolumner], "base64": "…"}`, little endian, rad 0 = norr.

| Fält | Innehåll |
| --- | --- |
| `format`, `id`, `typ` (`"dagsljus"` eller `"vatten_2d"`), `namn`, `beskrivning`, `kodversion` | |
| `markning` | Skisslägestexten |
| `indata` | Dagsljus: `nx`, `ny`, `cell_m`, `rmax_celler`, `n_riktningar`, `steg_h`, matriserna `z_m`, `sol_hojd_rad`, `sol_azimut_rad`. Vatten: `nx`, `ny`, `dx`, `dy`, `dt`, `theta`, `min_djup`, matriserna `z_bed`, `manning`, `aktiv` och `steg` (`[{antal, regn_m}]`) |
| `facit` | `beraknad_med` (text), `kortid_s`, `falt` (namn → matris + `enhet`), `tolerans` (förslag per fält, absolut fel i fältets enhet), vatten också `massbalans_rel` |

Facit är serverns f64-beräkning: dagsljus med `dagsljus.horisont`, vatten med referensschemat
`benchmark.provfall.vatten_schema` (samma schema som `vatten_2d.wgsl`, inte hela lösaren `tvad.lokal_troghet`).
Klientens tal är f32 och får bara användas i skissläge.

## K38 – Öppenhetsmetadata `floden-oppenhet/v1` (v1)

Tillägg (inget K0–K37 ändras). En fil `oppenhet.toml` i en datamapp säger om innehållet är öppet. MCP-lagret
(`floden_mcp.oppenhet`) lämnar aldrig ut innehåll härlett ur data som inte är öppna; regeln står i `docs/MCP.md`
("Data som inte är öppna").

```toml
kontrakt = "floden-oppenhet/v1"      # valfritt
oppen = true                         # true | false; allt annat än true räknas som false
licens = "CC0-1.0"                   # SPDX-id; krävs när oppen = true
kalla = "Lantmäteriet, Laserdata Nedladdning skog"   # fri text
```

- Närmaste `oppenhet.toml` i mappen eller en överordnad mapp (högst 12 nivåer) gäller. Filen som inte går att tolka stänger mappen.
- Öppet kräver `oppen = true` **och** en känd öppen licens: `CC0-1.0`, `CC-BY-4.0`, `CC-BY-SA-4.0`, `ODbL-1.0`, `ODC-By-1.0`,
  `PDDL-1.0`. Annars stängt. `oppen = false` stänger alltid, även inom demon.
- Ledningsdata (en sökvägsdel som börjar på `ledning`, `data/ledningar`, `[lokal_data] ledningar_mapp`), `data/intern`, `data/konto`
  och `config.local.toml` är aldrig öppna, vad en metadatafil än säger.
- Utan metadata är bara demon och material som följer med repot öppet (`data/demo`, `testsvit`, `exempel`, `docs`, `data/regn`,
  `data/mcp`, `data/lagerprofiler`) samt MCP:s och kartverktygets egna arbetsmappar. Allt annat (inklusive `data/lokal`) är stängt.
- I `config.local.toml` kan lager anges utan fil: `[oppenhet.lager.<namn>]` med `sokvag`, `oppen` och `licens` (samma regler).

## K39 – OAuth för MCP: token- och metadataformat `floden-oauth/v1` (v1)

Tillägg (inget K0–K38 ändras). Beskriver vad Claude-appen och andra MCP-klienter ser; regler i `docs/KONTO.md` avsnitt 13.

- Token: `fl_oac_` (auktoriseringskod, 60 s, engångs), `fl_oat_` (access, 3600 s) och `fl_ort_` (refresh, 30 dagar, roteras), alla +
  32 slumpbyte som base64url (43 tecken). Bara sha256 sparas. `fl_mcp_` (personlig token) är oförändrad.
- Metadata: `/.well-known/oauth-protected-resource[/mcp]` (RFC 9728) och `/.well-known/oauth-authorization-server` (RFC 8414); `scope`
  är `mcp` (`offline_access` accepteras och ignoreras). Registrering: `POST /oauth/register` (RFC 7591), svar med `client_id`.
- Token-svaret: `{"access_token", "token_type": "Bearer", "expires_in": 3600, "refresh_token", "scope": "mcp"}`; fel som
  `{"error", "error_description"}` (RFC 6749).
- Körloggens fält `token` är för en OAuth-token grant-id (32 hextecken), för en personlig token token-id.

## K40 – Vattenintervall `floden-vatten-intervall/v1` (v1)

Nästa lediga nummer efter K39 (K38 och K39 kom med MCP-grenen, PR #58). Registrerat 2026-11-23 i efterhand
(PR #57, ingen formatändring). Ett JSON-svar, ingen fil: monoton intervallanalys av maxdjup per sänknod när
klimatfaktor, initial förlust och avtappning varierar inom intervall, med grenunion över bifurkationspunkter (K34).

**Anrop:** `POST /api/analys/intervall`. **Skrivs av** `FlodenApiApp.kor_intervall_analys` (`src/webb/api.py`)
som kör `dynamik.intervall.kor_monoton_intervallanalys`. **Läses av** inget i webbklienten än.

Begäran (JSON-objekt):

| Fält | Typ | Enhet | Förval | Innehåll |
| --- | --- | --- | --- | --- |
| `omrade_id` | text | | krävs | Testsvitens område eller projekt (demokvarteret) |
| `klimatfaktor_intervall` | `[lo, hi]` | (faktor) | `[1,0, 1,25]` | 0 ≤ lo ≤ hi, ändliga tal |
| `initial_forlust_mm_intervall` | `[lo, hi]` | mm | `[0, 2]` | som ovan |
| `avtappning_mm_h_intervall` | `[lo, hi]` | mm/h | `[0, 0]` | som ovan |
| `k_sigma` | tal ≥ 0 | (antal σ) | 2,0 | Bifurkationsgräns, som K34 |
| `referensregn_mm` | tal > 0 | mm | 100 | Som K34; används också som regn (1 h) för projekt, som saknar eget regn |

Svar (200):

| Fält | Typ | Enhet | Innehåll |
| --- | --- | --- | --- |
| `format` | text | | `"floden-vatten-intervall/v1"` |
| `omrade_id` | text | | Som i begäran |
| `klimatfaktor_intervall`, `initial_forlust_mm_intervall`, `avtappning_mm_h_intervall` | `[lo, hi]` | faktor, mm, mm/h | Intervallen som användes |
| `antal_korningar` | heltal | st | Antal lösarkörningar (extremfall och grenar) |
| `antal_bifurkationsgrenar` | heltal | st | Antal grenar som bifurkationer gav upphov till |
| `max_volymfel_rel` | tal | (relativt) | Största relativa volymfel över körningarna |
| `kortid_s` | tal | s | Analysens körtid |
| `sammanfattning` | objekt | | `antal_noder`, `antal_monoton_garanterad`, `antal_bifurkationspaverkade` (heltal, st; `antal_noder` räknar alla noder, inte bara de i `noder`), `storsta_min_djup_m`, `storsta_max_djup_m` (m) |
| `noder` | lista | | De högst 50 noder med störst `max_maxdjup_m`, störst först |

Nod (`noder[]`): `nod_id` (heltal), `min_maxdjup_m`, `max_maxdjup_m` (m, innesluter nodens största djup),
`monoton_garanterad` (bool), `bifurkationspaverkad` (bool), `paverkande_bifurkationer` (lista av heltal, nod-id
för bifurkationerna i K34).

**Fel:** 400 för tom eller ogiltig JSON, saknat `omrade_id`, intervall som inte är två ändliga tal med
0 ≤ lo ≤ hi, tal som inte är ≥ 0 (`referensregn_mm` ska vara > 0) och `DynamikFel` från lösaren; 404 okänt område;
401 inte inloggad (bara när inloggning är på). Felsvaret är `{"fel": text, "status": heltal}`.
**Behörighet:** inloggning av: öppet lokalt. Inloggning på: inloggat konto (CSRF som för alla POST); är `omrade_id`
ett projekt (demokvarteret) krävs minst rollen `lasare` i projektet (403 annars). Testsvitens områden kräver bara
inloggning.

## K41 – SVF-intervall `floden-dagsljus-svf-intervall/v1` (v1)

Registrerat 2026-11-23 i efterhand (PR #57, ingen formatändring). Ett JSON-svar: monotont garanterat intervall för
himmelsandel (sky view factor, SVF) per markcell när byggnadshöjden är osäker ±σ, i sammandrag, plus största
horisontvinkel på områdets mittrad.

**Anrop:** `POST /api/analys/svf-intervall`. **Skrivs av** `kor_svf_intervall_analys` (`src/webb/api.py`) som kör
`dagsljus.intervall.kor_monoton_svf_intervall` och `horisont_1d_konvext_holje`. Byggnadsceller är celler med
markslag 2 (tak); byggnadshöjden är takhöjden över medianen av markcellerna (10 m om den blir 0).

Begäran:

| Fält | Typ | Enhet | Förval | Innehåll |
| --- | --- | --- | --- | --- |
| `omrade_id` | text | | krävs | Som K40 |
| `osakerhet_byggnad_m` | tal ≥ 0 | m | 1,0 | Byggnadshöjdens osäkerhet, 1 σ |
| `antal_riktningar` | heltal 4–180 | st | 16 | Azimutriktningar i SVF-beräkningen |
| `svf_troskel` | tal 0–1 eller utelämnad | (andel) | ingen | Tröskel för `antal_osakra_celler` |

Svar (200):

| Fält | Typ | Enhet | Innehåll |
| --- | --- | --- | --- |
| `format` | text | | `"floden-dagsljus-svf-intervall/v1"` |
| `omrade_id` | text | | Som i begäran |
| `osakerhet_byggnad_m` | tal | m | Som i begäran |
| `antal_riktningar` | heltal | st | Som i begäran |
| `svf_min_medel`, `svf_max_medel` | tal | andel 0–1 | Medelvärde över markceller (utan byggnadsceller) av undre respektive övre SVF-gräns |
| `bredd_max` | tal | andel 0–1 | Största intervallbredd `svf_max − svf_min` över cellerna |
| `antal_osakra_celler` | heltal | st | Markceller med `svf_min` < `svf_troskel` ≤ `svf_max` (0 om ingen tröskel anges) |
| `mittlinje_max_horisont_rad` | tal | rad | Största horisontvinkel mot öst på områdets mittrad |

Rasterna `svf_min` och `svf_max` ingår inte i svaret.

**Fel:** 400 för ogiltig JSON, saknat `omrade_id`, `antal_riktningar` utanför 4–180 eller inte heltal,
`svf_troskel` utanför [0, 1], negativa eller ej ändliga tal och `HorisontFel`; 404 okänt område; 401 när inloggning
är på och kontot saknas. **Behörighet:** som K40 (projekt i `omrade_id` kräver minst `lasare`).

## K42 – Bullerskärmsval `floden-buller-optimering/v1` (v1)

Registrerat 2026-11-23 i efterhand (PR #57, ingen formatändring). Ett JSON-svar: val av `k` bullerskärmar som
minskar överskridandet mest (CELF på en submodulär målfunktion), och valfritt en kontroll av vilka mottagare som
kan växla mellan direkt sikt och refraktiv skuggzon inom ett väderintervall. Indata är färdiga dB-tal från
beräkningen; inget terräng- eller områdesunderlag läses.

**Anrop:** `POST /api/analys/buller-skarmar`. **Skrivs av** `kor_buller_optimering_analys` (`src/webb/api.py`) som
kör `buller.optimering.valj_bullerskarmar_k` och `detektera_akustiska_bifurkationer`.

Begäran:

| Fält | Typ | Enhet | Förval | Innehåll |
| --- | --- | --- | --- | --- |
| `bas_niva_db` | lista av tal, 1–5000 | dB | krävs | Ljudnivå per mottagare utan skärm |
| `skarm_reduktion_db` | objekt, högst 200 | dB | krävs | Skärm-id (text) → lista av dämpning per mottagare, samma längd som `bas_niva_db`; negativa värden räknas som 0 |
| `k` | heltal 1–50 | st | 5 | Antal skärmar att välja |
| `riktvarde_db` | tal ≥ 0 | dB | 55,0 | Riktvärde mottagarna jämförs med |
| `mal` | text | | `"overskridande_db"` | `"overskridande_db"` (minskning av överskridandet, vinst i dB) eller `"antal_godkanda"` (antal mottagare som blir godkända, vinst i st) |
| `avstand_m` | lista av tal, 1–5000 | m | utelämnad | Källa–mottagare-avstånd (> 0). Anges den körs skuggzonsdetektorn |
| `h_kalla_m`, `h_mottagare_m` | tal ≥ 0 | m | 0,5 och 4,0 | Käll- och mottagarhöjd (bara med `avstand_m`) |
| `dc_dz_intervall` | `[min, max]` | 1/s | `[−0,05, 0,05]` | Vertikal ljudhastighetsgradient (bara med `avstand_m`) |

Svar (200):

| Fält | Typ | Enhet | Innehåll |
| --- | --- | --- | --- |
| `format` | text | | `"floden-buller-optimering/v1"` |
| `riktvarde_db` | tal | dB | Som i begäran |
| `mal` | text | | Som i begäran |
| `valda_skarmar` | lista | | Skärmarna i vald ordning (tom om inget har nytta) |
| `akustiska_bifurkationer` | lista | | Finns bara när `avstand_m` angavs; en post per mottagare, i samma ordning |

`valda_skarmar[]`: `skarm_id` (text), `marginal_vinst` (vinsten i just detta steg), `kumulativ_vinst`,
`vinst_ensam` (vinsten om skärmen vore ensam), alla tre i målets enhet (dB eller st enligt `mal`), och
`nya_godkanda` (heltal, st mottagare som i steget går från över till under riktvärdet).

`akustiska_bifurkationer[]`: `mottagare_idx` (heltal, index i `avstand_m`), `avstand_m` (m),
`kritisk_dc_dz_per_s` (1/s, gradienten där skuggzonen når avståndet), `skuggzon_bifurkation` (bool, gränsen ligger
inom `dc_dz_intervall`), `monoton_garanterad` (bool, = inte `skuggzon_bifurkation`).

**Fel:** 400 för ogiltig JSON, fel längd eller typ i listorna, NaN/oändligt, `k` utanför 1–50, okänt `mal`,
`BullerOptimeringFel`; 401 när inloggning är på och kontot saknas. Inget 404: det finns inget område.
**Behörighet:** inloggning av: öppet lokalt. Inloggning på: inloggat konto; ingen projektroll krävs eftersom
begäran bara innehåller tal och inga projektdata.

## K43 – Luft-MKN-intervall `floden-luft-mkn-intervall/v1` (v1)

Registrerat 2026-11-23 i efterhand (PR #57, ingen formatändring). Ett JSON-svar: monotont garanterad inneslutning av
MKN-statistik för PM10 när emission och deposition är osäkra. Två extremserier (lägsta emission med högsta
deposition, och tvärtom) ger undre och övre gräns. Indata är en färdig timserie; inget områdesunderlag läses.

**Anrop:** `POST /api/analys/luft-mkn`. **Skrivs av** `kor_luft_mkn_analys` (`src/webb/api.py`) som kör
`luft.kanslighet.kor_monoton_mkn_intervall`.

Begäran:

| Fält | Typ | Enhet | Förval | Innehåll |
| --- | --- | --- | --- | --- |
| `timvis_lokal_ug_m3` | lista av tal ≥ 0, 24–8784 | µg/m³ | krävs | Lokalt haltbidrag per timme |
| `bakgrund_ug_m3` | tal ≥ 0 | µg/m³ | 0 | Regional bakgrund, läggs till |
| `emissionsfaktor_intervall` | `[lo, hi]` | (faktor) | `[0,8, 1,25]` | 0 ≤ lo ≤ hi |
| `depositionsfaktor_intervall` | `[lo, hi]` | (faktor) | `[0,8, 1,25]` | 0 < lo ≤ hi |
| `grans_dygn_ug_m3` | tal ≥ 0 | µg/m³ | 50 | Dygnsgräns |
| `max_dygn_ar` | heltal ≥ 0 | dygn | 35 | Högsta tillåtna antal dygn över gränsen |

Svar (200):

| Fält | Typ | Enhet | Innehåll |
| --- | --- | --- | --- |
| `format` | text | | `"floden-luft-mkn-intervall/v1"` |
| `min_dygn_over_grans`, `max_dygn_over_grans` | heltal | dygn | Antal hela dygn (24 timmar; överskjutande timmar räknas inte) med dygnsmedel över gränsen |
| `min_arsmedel_ug_m3`, `max_arsmedel_ug_m3` | tal | µg/m³ | Medelvärde över hela serien |
| `min_percentil_90_4_ug_m3`, `max_percentil_90_4_ug_m3` | tal | µg/m³ | 90,4-percentilen av dygnsmedlen |
| `klarar_mkn_garanterat` | bool | | `max_dygn_over_grans ≤ max_dygn_ar` |
| `bryter_mkn_garanterat` | bool | | `min_dygn_over_grans > max_dygn_ar` |
| `osaker_mkn_grans` | bool | | Varken klarar eller bryter garanterat |
| `emissionsfaktor_intervall`, `depositionsfaktor_intervall` | `[lo, hi]` | faktor | Intervallen som användes |

Svaret säger inte om gränsvärdet i miljöbalkens mening klaras för en plats; percentilen och dygnsantalet är
underlag, och 90,4-percentilen jämförs inte med något värde här.

**Fel:** 400 för ogiltig JSON, `timvis_lokal_ug_m3` med färre än 24 eller fler än 8784 värden, icke-tal eller
NaN/oändligt, intervall som bryter ovan, `max_dygn_ar` som inte är ett heltal ≥ 0, `LuftFel`; 401 när inloggning
är på och kontot saknas. **Behörighet:** som K42 (inloggat konto, ingen projektroll).

## K44 – Artprofil `floden-artprofil/v1` (v1)

Registrerat 2026-11-23 (ekologiläget, BESLUT 2026-11-23). En JSON-fil som beskriver en artgrupps eller en generell
spridningsprofil för `ekologi.konnektivitet` (K45). **Skiss:** profilernas parametrar saknar exakta källhänvisningar
(källa, tabell, sida); de är till för att jämföra planalternativ, inte värden ur en granskad källa. En profil är en
artgrupp eller en generell profil, aldrig fynd av enskilda arter eller lokaler: skyddsklassade artfynd får inte
förekomma i Floden. De fyra standardprofilerna (`ek_insekter`, `barrskogsfagel`, `groddjur`, `pollinerare`) ligger i
`src/ekologi/artprofiler.py`; en egen profil anges som valfri indataroll `artprofil` till lösaren (och ska ha ett id
som inte är en standardprofils). Läses av `ekologi.artprofil_format.artprofil_fran_dict` (strikt: okända och saknade fält
ger fel) och skrivs av `artprofil_till_dict`.

| Fält | Typ | Enhet | Innehåll |
| --- | --- | --- | --- |
| `format` | text | | `"floden-artprofil/v1"` |
| `profil_id` | text | | `a–z`, `0–9`, `_`, börjar med bokstav, högst 40 tecken |
| `namn`, `beskrivning`, `kalla` | text | | Icke tomma. `kalla` är fritext och är inte en exakt källhänvisning |
| `habitat_markslag` | lista av heltal | | Ekologikärnans markslagskoder som är habitat (icke tom) |
| `min_area_m2` | tal > 0 | m² | Minsta (effektiva) area för en habitatfläck |
| `spridningsavstand_m` | tal > 0 | m | Spridningsavstånd (p = 0,5 vid detta kostnadsavstånd) |
| `motstand_per_markslag` | objekt | | Kod (text) → motstånd ≥ 1, eller `null` = total barriär (oändligt motstånd) |
| `standard_motstand` | tal ≥ 1 | | Motstånd för markslag som saknas i tabellen (bl.a. okänt markslag) |
| `min_kronhojd_m` | tal ≥ 0 | m | Habitat kräver minst denna kronhöjd (0 = inget krav; kräver vegetation.tif) |
| `motstand_osakerhet_faktor` | `[lo, hi]` | (faktor) | 0 < lo ≤ hi; skalar motståndet i de två extremkörningarna |
| `metodstatus` | text | | Alltid `"skiss"` |

Ekologikärnans markslagskoder: 0 öppen mark/grus, 1 hårdgjord, 2 byggnad, 3 vatten, 4 skog/träd/buskage, 5 våtmark, 6
äng/grönyta. K1:s koder översätts till dessa i `data/ekologi/markslag.toml` (konfiguration, egna val, skiss).

## K45 – Ekologisk konnektivitet `floden-ekologi-konnektivitet/v1` (v1)

Registrerat 2026-11-23 (ekologiläget). Lösaren `ekologi.konnektivitet` (K21, version 1, domän `ekologi`, **global**,
metodstatus `skiss`) räknar kretsteoretisk och grafbaserad konnektivitet (McRae m.fl. 2008; Saura och Pascual-Hortal
2007; Saura och Rubio 2010) för en artprofil (K44) på K1 v2-rutor efter K9. Rutorna läggs som en mosaik på `cellstorlek_m`
(största vegetationshöjd och vanligaste markslag per cell), K1:s markslag översätts enligt `data/ekologi/markslag.toml`
(sha256 ingår i parametrarna och i `ekologi.json`) och celler med vegetation.tif ≥ 0,5 m får trädskikt.

Parametrar: `natverk` (habitatnätverkets id, K47; **förval i demon**) eller `artprofil` (standardprofilens id eller indataroll `artprofil`, föråldrad; exakt en av dem), `cellstorlek_m` (förval 4; för nätverk NMD-lagrets cellstorlek), `anvand_vmi`, `anvand_trad` (tillagd 2026-11-24, additivt: använd nätverkets valfria trädlager, se K47), `biotop_klasskoder`,
`max_flackar` (förval 40), `max_celler` (förval 250000), `motstand_faktor_intervall` (förval profilens) och
`spridning_faktor_intervall` (förval `[0,8, 1,25]`); de två sista gäller bara `artprofil` och nekas för `natverk`, som har källbaserat intervall (K46). Valfria indataroller (tillagda 2026-11-23, additivt, K45 förblir v1): `nmd` (NMD-lager, uint8, EPSG:3011), `kand_vatmark` (0/1-mask ur VMI, äldre) och `biotopraster` (lokal klassraster för kommunspecifika nätverk) samt **`geografi`** (tillagd 2026-11-23, additivt, K45 förblir v1): sökvägen till en geografis manifest (K46, `<geo-rot>/<id>/<version>/manifest.json`); lösaren läser då NMD ur `lager.nmd` (och VMI ur `lager.vmi` med `anvand_vmi`), verifierar lagrens sha256, klipper ut scenariots rutor plus kontextbuffert (nätverkets längsta tröskel, 2-5 km, begränsad till lagret) och lägger K9-hus ovanpå som NMD 51. Valfri indataroll **`tradpunkter`** (tillagd 2026-11-24, additivt, kräver `anvand_trad = true`): inventerade träd som GeoPackage, Shapefile, GeoJSON eller `tradpunkter.csv`; med `geografi` läses i stället `lager.tradpunkter` (K46). `geografi` kan inte kombineras med `nmd` (biotopnätverk läser bara `biotopraster`). Manifestets sha256 ingår i cachenyckeln; proveniens (geografi, manifestets och lagrens sha256, utsnitt, buffert) står i `natverk.klassraster.markunderlag` i `ekologi.json` (nästlat, ingen sökväg). För många fläckar eller celler ger `LosarFel` med text, inte ett
avkortat resultat.

Utdataroller (alla lämnas alltid):

| Roll | Fil | Innehåll |
| --- | --- | --- |
| `stromtathet` | `stromtathet.tif` | float32, värden i [0, 1], EPSG:3011, `cellstorlek_m` stora celler, NaN = nodata. Normaliserad strömtäthet J_u summerad över fläckparen med vikt a_i·a_j·p*_ij (flaskhalsar: högt värde = mycket av förflyttningen passerar cellen). NaN överallt om det finns färre än två habitatfläckar |
| `kansighet` | `kansighet.tif` | float32, ≤ 0, samma rutnät. Viktat medel (samma vikter) av dR_eff/dG per cell: hur mycket det effektiva motståndet ändras om cellens konduktans ökar. NaN överallt om färre än två fläckar |
| `ekologi` | `ekologi.json` | Se tabellen nedan |

Skillnaden före/efter tas med `[[jamforelser]]` på `stromtathet`. Fälten i `ekologi.json`:

| Fält | Typ | Enhet | Innehåll |
| --- | --- | --- | --- |
| `format` | text | | `"floden-ekologi-konnektivitet/v1"` |
| `metodstatus` | text | | `"skiss"` |
| `artprofil_id` | text | | Profilens id (K44); för ett nätverk nätverkets id |
| `artprofil` | objekt | | Hela profilen i K44-format, så att resultatet går att återskapa (för ett nätverk huvudscenariots profil; oändligt motstånd skrivs `null`) |
| `parameterkallor` | text | | Artprofil: att parametrarna saknar exakta källhänvisningar. Nätverk: att parametrarna är källbelagda (kommunala modellval) och den biologiska säkerheten låg |
| `cellstorlek_m` | tal | m | Rutnätets cellstorlek |
| `analys_area_m2` | tal | m² | Rutnätets area |
| `antal_flackar` | heltal | st | Habitatfläckar (area ≥ `min_area_m2`) |
| `total_habitat_area_m2` | tal | m² | Summa effektiv habitatarea |
| `ECA_m2` | tal | m² | Equivalent Connected Area, sqrt(Σ a_i a_j p*_ij) |
| `PC` | tal | (andel) | Probability of Connectivity: Σ a_i a_j p*_ij delat med rutnätets area i kvadrat |
| `ECA_intervall_m2` | `[min, max]` | m² | Artprofil: från två extremkörningar (motstånd × hi, spridningsavstånd × lo) och (motstånd × lo, spridningsavstånd × hi). Nätverk: lägsta och högsta ECA mellan nätverkets scenarier (`intervall_typ`); med ett scenario är intervallet en punkt |
| `PC_intervall` | `[min, max]` | (andel) | Samma två körningar |
| `intervall_faktorer` | objekt | | `motstand` och `spridning`: `[lo, hi]` som användes |
| `dPC` | lista | | En post per habitatfläck, störst `dPC_procent` först |
| `markslagsmappning` | objekt | | `sha256` och `version` för `data/ekologi/markslag.toml` |
| `varningar` | lista av text | | T.ex. okänt markslag, saknad vegetation, färre än två fläckar |
| `intervall_typ` | text | | `"faktorer"` (artprofil: två extremkörningar) eller `"kallbaserat"` (nätverk: lägsta och högsta värde mellan nätverkets scenarier). Tillägg 2026-11-23 |
| `resultat_etikett` | text | | `"Potentiell livsmiljö, okänd kvalitet"` för NMD-nätverk (ålder, naturvärde och trädinventering saknas), annars tom. Tillägg 2026-11-23 |
| `natverk` | objekt eller `null` | | Nätverket (K47) som kördes: `habitat_huvud`, `habitatvarianter` (jämförelseurval vid huvudscenariots tröskel: `id`, `klasser`, `ECA_m2`, `PC`, `antal_flackar`), `antagna_motstand` (motstånd med typ antagande, redovisas separat), `valfria_lager` (varje post har `status` `byggt` eller `inte byggt`, `roll` och, för det som använts, `anvands: true`), `tradlager` (tillägg 2026-11-24, finns bara när `anvand_trad` använts: `id`, `status` `använt`, `ursprung` (`roll`, `fil_sha256` eller `lager_sha256`), `antal_i_filen`, `antal_i_utsnittet`, `antal_efter_urval`, `bortfiltrerade_tradslag`, `bortfiltrerade_matt`, `saknar_matt_och_sorterades_bort`, `antal_utan_nod`, `antal_celler_nod`, `antal_celler_andrade`, `buffert_m`, `klass`, `undantar_min_area`, `urval`, `kalla` (`buffert`, `nod`, `urval`, med typ och säkerhet), `sparade_uppgifter`, `antaganden`), `natverk_id`, `namn`, `signalarter`, `kalla` (`nyckel`, `referens`, `sida`), `kalla_rad`, `scenario` (huvudscenariot), `scenarier` (`id`, `troskel_m`, `d50_m`, `d50_antagen`, `ECA_m2`, `PC`), `d50_m`, `troskel_m`, `habitat_klasser`, `min_area_m2`, `oandliga_klasser`, `antaganden` (till exempel "p saknas i källan; d50 = tröskel/2"), `saknas`, `biologisk_sakerhet`. `null` för artprofil. Tillägg 2026-11-23 |

`dPC[]`: `flack_id` (heltal), `area_m2`, `effektiv_area_m2` (m²), `centroid_e_m`, `centroid_n_m` (m, EPSG:3011),
`dPC_procent` (hur många procent av PC som försvinner om fläcken tas bort) och dess tre komponenter `dPC_intra_procent`
(fläckens egen area), `dPC_flux_procent` (flöde till och från fläcken) och `dPC_connector_procent` (fläcken som
länk mellan andra). Intervallet är monotont garanterat men säger inget om osäkerheten i profilens parametrar eller i
kartunderlaget. Att ett nytt hus ger ΔECA ≤ 0 gäller exakt på ett givet rutnät; rastreringen av K1 till `cellstorlek_m`
kan i enstaka fall bryta det (API:t varnar då).

### Webb-API `floden-ekologi/v1`

**Anrop:** `POST /api/analys/ekologi`. **Skrivs av** `FlodenApiApp.kor_ekologi_analys` (`src/webb/api.py`) som låter
kärnan köra `ekologi.konnektivitet` före och efter (ett sparat scenario eller projektets förslag) och läser filerna.
Körningen är synkron och återanvänds ur cachen vid samma anrop.

Begäran:

| Fält | Typ | Enhet | Förval | Innehåll |
| --- | --- | --- | --- | --- |
| `omrade_id` | text | | krävs | Projektet (demokvarteret) |
| `natverk` | text | | projektmallens | Habitatnätverkets id (K47), bara NMD-nätverk som går att köra på servern; kan inte kombineras med `artprofil` |
| `artprofil` | text | | – | En standardprofil (K44), föråldrad; svaret varnar |
| `scenario` | text | | projektets förslag | Id på ett sparat scenario (ritat förslag) |
| `max_flackar` | heltal 2–200 | st | 40 | Fler habitatfläckar än så ger 400 |
| `cellstorlek_m` | tal 0,25–100 | m | 4 | Rutnätets cellstorlek; ett för stort antal celler (`max_celler`) ger 400 |
| `antal_flaskhalsar` | heltal 1–20 | st | 5 | Antal flaskhalsar per läge i svaret |
| `flaskhals_avstand_m` | tal ≥ `cellstorlek_m` | m | 20 | Minsta avstånd mellan två redovisade flaskhalsar |

Svar (200):

| Fält | Typ | Enhet | Innehåll |
| --- | --- | --- | --- |
| `format` | text | | `"floden-ekologi/v1"` |
| `omrade_id`, `scenario` | text | | Som i begäran (`scenario` är `null` för projektets förslag) |
| `metodstatus` | text | | `"skiss"` |
| `artprofil_id`, `parameterkallor` | text | | Som i K45 |
| `natverk` | objekt eller `null` | | Som `natverk` i K45 (från läget efter) |
| `intervall_typ` | text | | Som i K45 |
| `kalla_rad` | text eller `null` | | En rad med signalart och källa, till resultatpanelen |
| `resultat_etikett` | text eller `null` | | Som i K45 |
| `antaganden` | lista av text | | Nätverkets antaganden, till exempel "p saknas i källan; d50 = tröskel/2 (500 effektiva m)." |
| `korning_id` | text | | Körningen som beläggen hör till |
| `cellstorlek_m`, `max_flackar` | tal | m, st | Som användes |
| `fore`, `efter` | objekt | | `ECA_m2`, `ECA_intervall_m2`, `PC`, `PC_intervall`, `antal_flackar`, `total_habitat_area_m2` (som K45) |
| `delta_eca_m2` | tal | m² | `efter.ECA_m2 − fore.ECA_m2` |
| `delta_eca_procent` | tal eller `null` | % | `null` om ECA före är 0 |
| `delta_pc` | tal | (andel) | `efter.PC − fore.PC` |
| `lager` | objekt | | `stromtathet_fore`, `stromtathet_efter`, `stromtathet_skillnad`: `lager_id`, `png`, `utbredning` (lagerreferenser i körningen, flaskhalskartan) |
| `storsta_flaskhalsar` | objekt | | `fore` och `efter`: listor av `e_m`, `n_m` (m, EPSG:3011), `stromtathet` (J, 0–1), störst först, plus `minsta_avstand_m` |
| `dPC_efter` | lista | | `dPC[]` ur K45 för läget efter, högst `max_flackar` poster |
| `varningar` | lista av text | | Lösarens varningar och en varning om ΔECA är positiv |

**Fel:** 400 för tom eller ogiltig JSON, saknat `omrade_id`, okänd `artprofil`, tal utanför intervallen och fel från
lösaren (för många fläckar eller celler, `LosarFel`); 404 okänt projekt eller sparat scenario; 401 inte inloggad (när
inloggning är på). **Behörighet:** som K40 (projektet i `omrade_id` kräver minst `lasare` när inloggning är på).

`GET /api/ekologi/natverk` (tillägg 2026-11-23, `floden-ekologi-natverk/v1`) listar habitatnätverken (K47): `natverk[]` med `natverk_id`, `namn`, `visningsnamn` (till exempel "Barrskogssamband (Nacka/NMD)"), `underlag`, `omfattning`, `korbar`, `korbar_orsak`, `kvalitetskalla`, `signalarter`, `kalla_rad`, `scenarier`, `huvudscenario`, `lokalt`, samt `kommuner[]` med förval per kommun. Ingen behörighet utöver den vanliga läsbehörigheten.

## K46 – Geografi `floden-geografi/v1` (v1)

Registrerat 2026-11-23 (Joels beslut "geografi först", `docs/ARKITEKTUR-DRIFT.md` 0b). K44 och K45 är ekologins
(`docs/BESLUT.md` 2026-11-23) och används inte här. En geografi är ett kartlagt område som projekt byggs i: en **giltig
kärna** (hela området där alla villkor nedan gäller) och en **buffert** runt den. Projekten delar geografins lager och
låser dess version.

**Skrivs av** `floden geografi mappa <geografi-id>` (`src/geografi/mappa.py`, `src/geografi/modell.py`). **Läses av**
`floden projekt skapa --geografi <id>@<version>` (`src/kommuner/projekt.py`) och `floden geografi visa <id>@<version>`.
Geografin definieras i kommunfilen (`[geografier.<id>]` i `data/kommuner/<kommun>.toml`, `docs/KOM-IGANG.md`).

**Mappar** under geo-roten (förval `data/lokal/geo`):

```text
<geo-rot>/<id>/<version>/manifest.json   manifestet (detta kontrakt), ingen tid, inga nycklar, inga sökvägar
<geo-rot>/<id>/<version>/oppenhet.toml   K38, följer lagrens öppenhet
<geo-rot>/_lager/<sha256>/               ett lager, adresserat med trädhashen över sina filer (delas mellan versioner)
```

Trädhashen är sha256 över sorterade rader `<sha256 av filen>  <relativ sökväg>` (en per fil, åtskilda av radbrytning); dolda filer, `oppenhet.toml` och körloggar (`run.json`, K0: starttid och körtid) ingår
inte. Två versioner med samma innehåll i ett lager pekar på samma mapp (lagras en gång).

Manifest (JSON, nycklarna sorterade, UTF-8):

| Fält | Typ | Enhet | Innehåll |
| --- | --- | --- | --- |
| `kontrakt` | text | | `"floden-geografi/v1"` |
| `id`, `version`, `namn`, `kommun` | text | | Id (`[a-z][a-z0-9-]*`), version (`v1`, `v2` ...), visningsnamn, kommunens id |
| `koordinater` | objekt | | `publicering_epsg` (kommunens), `intern_epsg` (3011), `skalfel_langd_procent`, `skalfel_yta_procent` (mätt i kärnans mitt) |
| `karna_3011` | `[x0, y0, x1, y1]` | m, EPSG:3011 | Den giltiga kärnan |
| `gransen_3011` | `[x0, y0, x1, y1]` | m, EPSG:3011 | Yttre gräns (kärnan plus vald buffert): data finns överallt inom den |
| `buffert` | objekt | m | `dagsljus_paverkansradie_m` (= `hojd_max_m / tan(h_min_grader)`), `skyfall_tillrinning_krav_m` (avstånd från kärnan till tillrinningsområdets yttersta cell), `vald_m`, `max_m`, `tillrinning_nar_kanten` (bool: sant betyder att bufferten är för liten) |
| `parametrar` | objekt | | `hojd_max_m`, `h_min_grader`, `upplosning_m`, `ruta_storlek_m` (500), `byggnadskalla` |
| `lager.k1_rutnat` | objekt | | `sha256` (trädhash), `rutor` (`mm_<E>_<N>`), `filer` (`fil`, `sha256`): K1 v2-rutor med DTM (`mark.tif`), DSM/takhöjd, byggnader och markklass |
| `lager.radata` | objekt | | `sha256`, `lantmateriet_manifest_sha256`, `filer`: Lantmäteriets filer och kommunens byggnader (så att ett projekt kan beskära en egen ruta) |
| `lager.nmd` | objekt | | Valfritt. `sha256`, `buffert_m` (2000-5000, ur längsta spridningströskel), `cell_m` (10), `filer`: `nmd.tif` (uint8, EPSG:3011) och `nmd.json`. Skrivs av `floden geografi mappa --nmd <tif>`; mappas en gång per geografi och delas av projekten |
| `lager.vmi` | objekt | | Valfritt. Som `lager.nmd` men `vmi.tif` (0/1-mask, känd våtmark) på NMD-rutnätet; märkt `alder: "äldre"` (inventerad 1981-2005). Skrivs med `--vmi <fil>` |
| `lager.tradpunkter` | objekt | | Valfritt (tillägg 2026-11-24, additivt). `sha256`, `buffert_m`, `antal_punkter`, `antal_i_filen`, `sparade_falt` och `filer`: `tradpunkter.csv` (kolumnerna `e_m`, `n_m`, `tradslag`, `stamomkrets_cm`, `diameter_cm`; EPSG:3011; inget annat sparas) och `tradpunkter.json`. Skrivs med `floden geografi mappa ... --trad <fil> [--trad-natverk <id>]`; stängt för MCP (`oppenhet.toml`) tills `--villkor-kontrollerade`; `kallor.tradpunkter` har källa, licens ("se källan") och vilket nätverks fältnamn som användes |
| `lager.trafik` | objekt | | Valfritt (tillägg 2026-11-27, additivt, `floden-geografi/v1` förblir v1). `sha256`, `antal_lankar`, `antal_med_adt`, `antal_utan_adt`, `kalla`, `licens` och `filer`: `trafik_vagnat.geojson` (EPSG:3011, `LineString`, egenskaper bl.a. `lank_id`, `gatunamn`, `vagnummer`, `hastighet_km_h`, `adt_fordon_dygn`, `prognos_adt_fordon_dygn`, `andel_tung_pct`, `matar`, `adt_kalla`, `kallmarke`, `osaker` — saknat ÅDT sparas alltid som `null`, hittas aldrig på) och `trafik_meta.json`. Skrivs med `--trafik-fil`, `--hamta-trafikverket` eller `--trafik-fran-baskarta` |
| `lager.vader_luft` | objekt | | Valfritt (tillägg 2026-11-27, additivt, `floden-geografi/v1` förblir v1). `sha256`, `station_id`, `station_namn`, `ar`, `har_bakgrund_luft`, `har_vader_timserie` och `filer`: `vindros.json` (16 sektorer ur SMHI MetObs), `utci_sommar.json` (sommarpercentiler p95/p99 + STRÅNG), `bakgrund_luft.json` (Datavärdskap luftkvalitet eller lokal CSV; saknad halt är `null`), valfri `vader_timserie.csv` (NORTRIP) och `vader_luft_meta.json`. Skrivs med `--hamta-vader-luft` och ev. `--luft-bakgrund-fil` |
| `lager.skyddad_natur` | objekt | | Valfritt (tillägg 2026-11-27, additivt, `floden-geografi/v1` förblir v1). `sha256`, `buffert_m` och `filer`: `skyddade_omraden.geojson` (Naturvårdsverket WFS `ps-nvr` + `ps-n2k`, EPSG:3011), `skogliga_varden.geojson` (Skogsstyrelsen ArcGIS REST, EPSG:3011) och `skyddad_natur_meta.json`. Skrivs med `--hamta-skyddad-natur` (kombineras med `--vmi-lan` eller kommunens `[filpaket.vmi]` för att samtidigt bygga `lager.vmi`) |
| `lager.artfynd_publika` | objekt | | Valfritt (tillägg 2026-11-27, additivt, `floden-geografi/v1` förblir v1). `sha256`, `antal_publika_fynd`, `antal_unika_arter`, `antal_skyddsklassade_filtrerade`, `osl_begransning: true` och `filer`: `publika_fynd.geojson` (EPSG:3011, enbart publika fynd), `artlista.json` (aggregerad artlista, 0 PII) och `artfynd_meta.json`. Hård OSL 20 kap. 1 §-spärr: skyddsklassade arter filtreras alltid bort i hämtaren (0 koordinater, 0 artnamn, 0 observations-id sparas). Skrivs med `--hamta-artfynd` |
| `forberakningar` | objekt | | `terrang_karna` (höjdspann, lägsta punkt), `tillrinning` (`cell_m`, `celler`, `yta_m2`, `krav_buffert_m`, `nar_kanten`), `sankgraf` (text: inte förberäknad; byggs och cachas av kärnan, K22, vid första körningen) |
| `kallor` | objekt | | Licens och anmärkning per källa (`lantmateriet`, `byggnader`) |
| `motivering_karna` | text | | Varför kärnan valdes |
| `oppen_for_mcp` | bool | | Sant bara om mappningen gjordes med `--villkor-kontrollerade` |
| `varningar` | lista av text | | T.ex. tillrinning som når kanten vid största bufferten |

**Buffertregler.** Dagsljus: påverkansradien `hojd_max_m / tan(h_min_grader)` (60 m och 5 grader ger 686 m).
Skyfall: hela tillrinningsområdet uppströms kärnan, ur höjdmodellen (D8 med fyllning av sänkor, nedsamplad till
`tillrinning_cell_m`). Bufferten är den större; når tillrinningsområdet kanten av det hämtade området vidgas området
(högst `max_buffert_m`), och räcker inte det står det som varning. Kärnan är giltig när alla projekt i den får full
tillrinning och skuggor utifrån; ett projekt som sticker utanför kärnan får en varning, inget fel.

**Öppenhet (K38).** Lagret `radata` är alltid stängt för MCP. Det härledda (`k1_rutnat`, tilläggslagren `trafik`, `vader_luft`, `skyddad_natur`, `artfynd_publika` och versionens `oppenhet.toml`) är stängt tills mappningen gjorts med `--villkor-kontrollerade`; en ny version behövs för att ändra det. API-nycklar, personuppgifter och skyddsklassade artfynd får aldrig skrivas i manifestet eller lagren.

**Version och projekt.** En version ändras aldrig; ny mappning ger ny version (`--version v2`). Ett projekt
(`projekt.json`, `floden-projekt/v1`) bär `geografi` (`id@version`) och `geografi_manifest_sha256` och låser därmed
versionen. `las_manifest` kontrollerar att varje fil i lagren har sin sha256 och stoppar om något ändrats.

**Fel:** geografi eller version som saknas, lager vars sha256 inte stämmer och manifest med fel kontrakt ger `GeografiFel`
(CLI: slutkod 4 med en rad som säger vad som ska göras).

## K47 – Habitatnätverk `floden-habitatnatverk/v1` (v1)

Registrerat 2026-11-23. En TOML-fil per nätverk och källa i `data/ekologi/natverk/<natverk_id>.toml`, strikt läst av
`ekologi.natverk.las_natverk` (okända källnycklar, värden utan `kalla`, `sida`, `typ` eller `sakerhet`, motstånd under 1 och
oändligt motstånd utan `motivering` ger `EkologiFel`). Källnycklarna ligger i `data/ekologi/kallor.toml` och är samma som i
källsammanställningen `docs/ekologi/habitatnatverk-svensk-stadsmiljo.md`. Förval per kommun: avsnittet `[ekologi]` i kommunfilen `data/kommuner/<kommun>.toml` (se nedan; den tidigare `data/ekologi/kommuner.toml` är borttagen).
Nätverk ersätter artprofiler (K44, som består) som val i webben och API:t. Ett nätverk är ett aggregerat samband med
signalarter, inte fynd av arter; skyddsklassade artfynd får inte förekomma.

| Fält | Innehåll |
| --- | --- |
| `format`, `natverk_id`, `namn`, `underlag`, `beskrivning` | Id = filnamnet utan `.toml` (`a–z`, `0–9`, `-`) |
| `omfattning` | `nmd` (klasserna är NMD-koder, körs på servern med öppen data) eller `biotop` (stadens biotopklasser, inte öppen data, körs bara lokalt; klasserna kan inte översättas rakt av till NMD) |
| `korbar`, `korbar_orsak` | `false` när motståndstabell saknas (Södertälje, Göteborg) |
| `signalarter`, `biologisk_sakerhet`, `biologisk_sakerhet_text`, `huvudscenario` | Signalarter (svenska namn); biologisk säkerhet (förval `låg`) |
| `[kalla]` | `nyckel` och `sida` för nätverket som helhet |
| `[habitat]` | `klasser` (NMD-koder eller biotopnamn): habitatkandidater |
| `[[habitatvariant]]` | Valfritt jämförelseurval (`id`, `namn`, `klasser`, `kalla`, `sida`, `typ`, `sakerhet`); körs vid huvudscenariots tröskel och redovisas bredvid kandidaterna |
| `[[valfritt_lager]]` | Valfritt indatalager (`id`, `namn`, `text`, `status` = `byggt` eller `inte byggt`, belägg). `status = "byggt"` kräver `roll = "tradpunkter"` och fyra avsnitt (tillägg 2026-11-24, additivt; se nedan). Exempel: inventerade gamla ädellövträd som punkter i `adellov-nacka.toml` |
| `[min_area]` | `varde_ha`, eller `saknas = true` (med `antagande_m2` om ett antagande används) |
| `[[scenario]]` | `id`, `namn`, `troskel_m` (effektiva meter), `d50_m` om källan anger det |
| `[d50_antagande]` | `regel = "troskel/2"`, `kvot`, `text` ("p saknas i källan; d50 = tröskel/2"), `typ = "antagande"` |
| `[standard_motstand]` | För klasser som saknas i tabellen (märkt antagande) |
| `[[motstand]]` | `klasser`, `varde` (≥ 1, ändligt) eller `oandligt = true` med `motivering`; inget förval är oändligt |
| `[[saknas]]`, `[[kompletterande]]` | Det som saknas i källan; värden som visas men inte används |

**Trädlager (`[[valfritt_lager]]` med `status = "byggt"`, tillägg 2026-11-24, additivt, K47 förblir v1).** Strikta underavsnitt:
`[valfritt_lager.falt]` (`tradslag` och valfritt `stamomkrets`, `diameter`: listor med kandidater till fältnamn, skiftlägesokänsliga;
`stamomkrets_enhet`, `diameter_enhet` = `mm`, `cm` eller `m`), `[valfritt_lager.filter]` (`tradslag`, valfria `min_stamomkrets_cm`,
`min_diameter_cm`, med belägg), `[valfritt_lager.buffert]` (`varde_m` > 0, med belägg) och `[valfritt_lager.nod]` (`klass`: en av
nätverkets habitatklasser, `undantar_min_area`, `ej_pa_klasser`: NMD-klasser som aldrig blir nod, med belägg). Okända nycklar och
värden utan belägg ger `EkologiFel`. Endast NMD-nätverk kan ha ett byggt trädlager. Dataminimering: bara punkt, trädslag och
stamomkrets/diameter läses och sparas. Lösaren och geografin beskrivs i `docs/EKOLOGI.md` (avsnittet "Valfritt trädlager").

**Kommunförval (`[ekologi]` i `data/kommuner/<kommun>.toml`, kontrakt `floden-kommun/v1`, tillägg 2026-11-24, additivt).** Valfritt avsnitt,
strikt validerat i `src/kommuner/konfig.py`: `forval_server` (NMD-nätverk som körs på servern), `forval_lokalt` (kommunspecifika
biotopnätverk som bara körs lokalt), `[ekologi.kvalitetskallor]` (servernätverk till lokal kvalitetskälla; nyckeln ska finnas i
`forval_server`), `anmarkning`. Minst ett nätverk krävs; ett id får inte stå i både `forval_server` och `forval_lokalt`. Att id:n
finns, att servernätverk är körbara NMD-nätverk och att lokala nätverk är kommunspecifika kontrolleras av `ekologi.kommunforval()`
mot nätverksfilerna. Kommunens namn i förvalet är kommunfilens `namn`. Saknas avsnittet har kommunen inget förval (inget fel).

Varje värde har `kalla`, `sida` (sida eller tabell enligt sammanställningen), `typ` (`uppmätt`, `litteratur`, `modell`,
`expertbedömning` eller `antagande`; antagande = värdet saknas i källan och är ett uttryckligt Flodenval) och `sakerhet` (`hög`,
`måttlig`, `låg`, som sammanställningen anger den för värdet). Spridningsfunktionen är p(d) = 2^(−d/d50) i kostnadsavstånd;
saknas d50 används `[d50_antagande]` och antagandet märks i `ekologi.json` och i rapporttexten. Tröskeln är ingen hård
avklippning. Markunderlag för NMD-nätverk: indataroll `nmd` (uint8-GeoTIFF i EPSG:3011, `data_inlasning.nmd`); ritade hus
(K9) läggs ovanpå som NMD 51. Äldre känd våtmark (VMI, inventerad 1981–2005): indataroll `kand_vatmark`
(`data_inlasning.vmi`), märkt som äldre. Metodstatus: `skiss`, parametrar källbelagda (kommunala modellval), biologisk
säkerhet låg. K45 förblir v1; ändringarna i K45 (fälten `intervall_typ` och `natverk`, parametern `natverk`, indataroller) är
additiva och bakåtkompatibla.

## K48 – Skapa projekt och rapport i webben (API) `floden-webb-skapa/v1` (v1)

Registrerat 2026-11-23. Additivt: inga befintliga format ändras (K30, K33, K46 och `floden-projekt/v1` är oförändrade). Beskriver
HTTP-formen för det som tidigare bara gick med `floden projekt skapa` och MCP: **nytt projekt** (steg 1) och **skapa rapport** (steg 5).
Koden: `src/webb/projektskapa.py`, `src/webb/rapportjobb.py`, `src/rapport/webbflode.py`; MCP-verktyget `projekt_skapa`. Alla skrivande anrop
kräver inloggning, CSRF (`X-Floden-CSRF`) och samma ursprung (`docs/KONTO.md` avsnitt 8).

**`GET /api/geografier`** (inloggad). `{geografier: [...], far_skapa_projekt, organisationer: [{id, namn}]}`. Per geografi (ur K46-manifestet,
utan att lagren kontrollsummeras): `ref` (`id@version`), `id`, `version`, `namn`, `kommun`, `epsg` (3011), `karna_3011` och `gransen_3011`
(`[x0, y0, x1, y1]`, m), `karna_polygon_3011` och `gransen_polygon_3011` (GeoJSON `Polygon`), `buffert_m`, `varningar`, `manifest_sha256`,
`far_skapa_projekt`. `organisationer` är de kontot får skapa i (alla för superadmin; organisationsadmin och ägare i sina).

**`POST /api/projekt`**. Kropp: `geografi` (`id@version`), `namn` (1–120 tecken, inga styrtecken, ingen e-postadress eller personnummer),
`avgransning` (GeoJSON-`Polygon` eller `[xmin, ymin, xmax, ymax]`, EPSG:3011), `organisation_synlig` (förval falskt),
`organisation` (id; krävs bara om kontot får skapa i flera). Okända fält ger 400. En polygon är projektets riktiga avgränsning (additivt, 2026-11-24): den sparas i `projekt.json` som
`avgransning_polygon_3011` (GeoJSON `Polygon`, EPSG:3011, yttre ring utan hål) bredvid `avgransning_3011` (rektangeln runt den: beräkningsrutnätet och
bufferten utgår från den). Vad som räknas till projektet i resultat, nyckeltal och rapporter är det inne i polygonen: celler vars mittpunkt är inne
(`FragaTjanst.marksiffror`/`markyta_over`, MCP `jamfor`, rapportens mått) och byggnader vars fotavtrycks inre punkt är inne (`i_projektet` och
`antal_i_projektet` i resultatets `byggnader`; `projekt_avgransning` i resultatet). En polygon som är sin egen rektangel och en ren rektangel ger inget
`avgransning_polygon_3011`; projekt utan fältet (äldre) beter sig som förut. Giltig polygon krävs: självkorsning, hål och färre än 3 hörn ger 400 med svensk text;
minst 100 m² räknas på polygonens yta; yttre gräns och andelen utanför kärnan räknas på polygonen. Svaret har dessutom `avgransning_slag`
(`polygon`|`rektangel`), `avgransning_polygon_3011` och `info` (hur polygonen räknas). Minst 100 m². Behörighet: superadmin, eller organisationsadmin eller
ägare i organisationen (`Register.organisationer_for_skapa`); skaparen blir `utredare` och `skapad_av`, projektet är privat om inte
`organisation_synlig`. Ett namn som redan finns i organisationen, eller som ger samma projektmapp, ger **409** (inget befintligt projekt
återanvänds, så att ingen kan ge sig själv en roll i ett privat projekt). Svar **201**: `kontrakt` (`K48/v1`), `projekt_id` (registrets id;
det som alla `/api/projekt/<id>/...` använder), `namn`, `organisation`, `organisation_synlig`, `geografi`, `avgransning_3011`, `roll`
(`utredare`), `varningar` (till exempel att delar ligger utanför giltig kärna). **400**: indata, och avgränsning utanför geografins yttre
gräns. **403**: saknar behörighet, eller inloggning av. **404**: geografin finns inte. Utan inloggning finns inga roller; lokalt gäller
`floden projekt skapa`.

**`GET /api/projekt/<id>/rapporter`** (läsare). Det befintliga svaret (`rapporter`) får det additiva fältet `amnen`: per ämne (`skyfall`,
`dagsljus`, `ekologi`) `id`, `namn`, `kan_skapas`, `forklaring` (varför inte: saknad rapportmall eller beräkning), `mall`, `forval_korning`
(senaste klara körning i projektet med ämnets analys och en jämförelse före/efter) och `korningar`.

**`POST /api/projekt/<id>/rapporter`** (utredare). Kropp: `amne` (`skyfall` förval, `dagsljus`, `ekologi`), `korning_id` (valfri; annars
`forval_korning`; körningen ska höra till projektet), `bestallning` (valfri, K30-fält: `syfte`, `skede` (bara `skiss`), `mottagare_roll`,
`amnen`, `villkor`, `fragor`, `bara_med_underlag`, `scenario`). Beställningen skapas direkt (K30), resten körs som **jobb**; svar **202**
med jobbet. Ämnet utan rapportmall (`ekologi` tills R2-mallen finns) ger **409** med förklaringen; `planunderlag` ger 409; en körning som
saknas, hör till ett annat projekt eller inte duger för ämnet ger 404.

**U2, additivt (2026-11-24): rapporten speglar användarens förslag och val.** `POST .../rapporter` tar två fält till: `fragor`
(lista med fråge-id ur huvudkatalogen, högst 200; blir beställningens `fragor`; anges de också i `bestallning.fragor` ska de vara
lika, annars 400; okänt id eller fråga som inte hör till ämnet ger 400 med svensk text) och `scenario` (ett sparat förslags slug). Körningen
väljs så: `korning_id` om angivet (ska höra till projektet och duga för ämnet, annars 404; med `scenario` ska den höra till
förslaget, annars 400), annars den senaste klara körningen för `scenario` (förslaget finns inte: 404; har ingen körning: 409
"Kör beräkningarna i steg 3 först"), annars förvalet: användarens senaste förslagskörning, sedan egen körning i projektet, och
demokörningen sist. Rollkravet (utredare i projektet) är oförändrat. `GET .../rapporter` har per ämne `forval_slag` och per körning
`slag` (`forslag`|`egen`|`demo`|`okand`) och `scenario` (`{slug, namn}` eller null), sorterade i förvalsordning. Jobbet och svaret
har `underlag`: `{slag, scenario, fragor (urvalet), demo}`. Rapportens K33 har `korningar[].underlag` (se K33). Koden:
`src/rapport/korningsval.py`, `FlodenApiApp.korningsunderlag`, `KartverktygTjanst.scenarier_per_korning`. Mottagare och nämnare i
rapportens belägg säger "inom projektets avgränsning (polygon)" i stället för "hela beräkningsområdet" för projekt med
`avgransning_polygon_3011`. MCP `rapport_skapa` får valfria `korningar` och `forslag` och svaret `underlag` (samma urval).

**AI-skriven löptext, additivt (2026-11-29).** `POST /api/projekt/<id>/rapporter` tar valfritt `ai_resonemang` (bool; annat ger 400).
Med `true` krävs att den inloggade har en sparad nyckel för Anthropic och att funktionen är påslagen, annars **409** med förklaring.
`GET .../rapporter` har `ai`: `{tillganglig, leverantor, skribent, granskare, forklaring}` för den som frågar. Jobbet har `ai`
(null utan valet): `{begard, status ("vantar"|"skrivet"|"mall"), kapitel, orsak, avvisade, skribent, granskare, tokens}` och
`steg_totalt` 5 i stället för 4 (steget `resonemang` före kontrollen). Misslyckas AI-steget blir `status` `mall` med `orsak`, och
rapporten skapas med de fasta formuleringarna. Nyckel, konto och modellens text står aldrig i jobbet eller svaret.
`GET .../rapporter/<id>` har `ai_resonemang` (`{skribent, granskare, kapitel}` eller null).

**U5a, additivt (2026-11-24): läget idag utan förslag.** Tre anrop i kartverktygets API, bara för projekt som kartverktyget har mallar för (i dag
demokvarteret; andra projekt ger 404 som övriga kartverktygsanrop). `POST /api/kartverktyg/<projekt>/lage-idag/plan` och
`POST .../lage-idag/kor` (utredare; kor ger **202**) tar `analyser` (`<mall>.<analys>`, minst en; annars 400) och `avtappning_mm_h` (som för förslag).
Planen ger `{lage: "idag", fragor: [{mall, ref, fraga_id, analyser, plan, paverkansradie_m, uppskattad_tid_s, tid_text}], uppskattad_tid_s}`
(`uppskattad_tid_s` null om en lösare saknar tidigare körtid, 0 när allt finns i cachen). `GET .../lage-idag/status` (läsare) ger
`{lage: "idag", korningar: [{mall, status, vyer, varningar}]}`. Frågan är en K20 per mall (`lage-idag-<projekt>-<mall>`, i kartverktygets
lokala frågemapp) med **ett** scenario `fore` (projektets befintliga bas, ingen `k9`), analyser med `scenarier = ["fore"]` och inga `[[jamforelser]]`;
K20 ändras inte (jämförelser och fler scenarier var redan valfria). Körningen startas med samma kö, cache och regler som övriga körningar
(en i taget; en pågående körning av samma fråga i samma projekt återanvänds), får `projekt_id` (projektets egen: syns i `GET /api/korningar` och i steg 4) och
pekas ut av `<kartverktygsmapp>/<projekt>/lage-idag.json` (`{lage, korningar: {<mall>: {korning_id, ref, fraga_id, analyser}}}`, senaste per mall). Vyerna har
`lage_idag: true`, `efter_lager: null` och `skillnad_lager` lika med `fore_lager` (`ProjektVy.lage_idag` är additivt). `korningsunderlag` ger `slag: "lage_idag"`
(vid sidan av `forslag`, `egen`, `demo`, `okand`); i förvalsordningen (`rapport.korningsval`) räknas den som `egen` men saknar jämförelse och väljs därför
aldrig av sig själv; `POST .../rapporter` med dess `korning_id` ger **409** ("rita ett förslag och kör steg 3"), och rapportens underlagstext säger "läget idag"
om en sådan körning ändå ingår via MCP. MCP: `kor(lage_idag=true)` och `korplan(lage_idag=true)` (exakt ett av `scenario`, `fraga`, `lage_idag`), rollen utredare som för `kor`.

**U5a, additivt (2026-12-04, Joels beslut): senast klara nuläget behålls.** `lage-idag.json` får `senast_klara`
(`{<mall>: {korning_id, ref, fraga_id, analyser}}`, samma form som posterna i `korningar`, för `vatten` även `skyfall_metod` och
`forlust_profil`): den senaste körningen per mall som var `klar` när en ny körning för mallen startades. `korningar` pekar som förut ut den
senaste körningen. `GET .../lage-idag/status` kan ha två poster för samma `mall` så länge den senaste körningen inte är `klar`: först den
senaste körningen (med sin status `ko`, `kor` eller `fel`), direkt efter den den senast klara. När den nya är klar finns bara den. En klient
som vill ha en post per mall väljer den med status `klar` för vyer.

**`GET /api/projekt/<id>/rapporter/jobb/<jobb_id>`** (läsare). Jobb (`<rapportmapp>/jobb/j-<12 hex>.json`): `kontrakt`, `jobb_id`, `projekt`,
`amne`, `korning_id`, `bestallning_id`, `status` (`ko`, `kor`, `klar`, `fel`), `steg` (`skapar`, `paastaenden`, `kontrollerar`,
`exporterar`), `steg_nr`, `steg_totalt` (4), `text`, `rapport_id` (när rapporten är skapad), `kontroll` (`godkand`, `antal_fel`,
`exporterad`), `lankar` (`pdf`, `word`: `GET .../rapporter/<rapport_id>/fil/pdf|word`, bara när exporten gjorts), `fel`, `status_url`. `klar`
med `kontroll.godkand` falskt betyder att rapporten är skapad men kontrollen underkände den: ingen export. Ett jobb som var igång när
servern stoppades blir `fel`. Ett jobb körs i taget. Påståendena skrivs av referensflödet (`forfattare` `referensflode`, ingen AI) ur
körningens egna scenarier; talen är platshållare som Floden fyller (K32).

**Kartverktyget för projekt i en geografi, additivt (2026-11-24).** `/api/kartverktyg/<projekt>/...` (steg 2 och 3; samma adresser, kroppar och
scenariofiler `floden-kartverktyg/v1` som för demokvarteret) tar även `<projekt>` = `projekt_id` ur K48, alltså registrets id (inloggning av: också
projektets mappnamn). Roller som övriga projekt: läsare för GET, utredare för POST; okänt projekt 404. Mallarna är projektets egna frågor
(`fragor/skyfall.toml` och `dagsljus.toml`, `floden-projekt/v1`); rutorna klipps till de K1-rutor som skär avgränsningen (polygonen om projektet har
en). `GET /api/kartverktyg/<projekt>` får additiva fält: `slag` (`demo`|`geografi`), `namn`, `geografi`, `avgransning_3011`,
`avgransning_polygon_3011` (GeoJSON eller null), `oppen` och `licens` (projektets `oppenhet.toml`, K38), `varningar`; `paahittat` är falskt;
`byggnader[].i_projektet` (sant om fotavtrycket skär avgränsningen). `ortofoto` är `{finns: false}` för projekt i en geografi. `validera` varnar för
ett nytt hus helt utanför avgränsningen. Ritade frågor skrivs i projektets `fragor/` som `rita-<projektmapp>-<förslag>-<mall>`; körningen bär
registrets id. Dataklass: webben lämnar ut projektet till konton med roll; MCP lämnar inte ut ett projekt med `oppen = false` (`nekad_oppenhet`) och
klassar ett öppet projekt `oppet` (annars `internt`) om `[mcp.projektklasser]` inte säger något annat. Ekologi i kartverktyget gäller än bara
demokvarteret. Inga befintliga fält ändras; demokvarteret svarar som förut (utom de additiva fälten).

**Projektinställningar (additivt, 2026-11-25; kontoserverns schemaversion 8, `docs/KONTO.md` avsnitt 11).** Projektrollen `agare` tillkommer (värdet i `roll` på `/konto/admin/projekt/<id>` (`roller`), inbjudningar och `/api/projekt`; `POST /api/projekt` svarar fortfarande `utredare` för skaparen). `GET /api/projekt` och MCP `projekt_lista` har fältet `arkiverad` och döljer arkiverade projekt; `GET /api/projekt?arkiverade=1` ger bara de arkiverade. Nya anrop: `GET|PUT|POST|DELETE /konto/projekt/<id>/{installningar,arkiv,inbjudningar,medlemmar}`, `PUT /api/projekt/<id>/namn` (`{"namn"}`) och `POST /api/projekt/<id>/radera` (`{"bekrafta_namn"}`; svar `{status: "raderat", projekt_id, borttaget: {projektmapp, korningar, rapporter, bestallningar, roller, inbjudningar}}`). Rättigheter: bara ägare och superadmin arkiverar och raderar; bara ägare, organisationsadmin och ägare i organisationen och superadmin ändrar namn och medlemmar. Inga befintliga fält ändras.

## K49 – Skarvkontroll `floden-skarvkontroll/v1` (v1)

Tillagt 2026-11-24 (R3 i `docs/design/RITVERKTYG.md`, additivt; ändrar inget äldre kontrakt). Kod: `sankgraf.skarvkontroll`.

**Kartverktygets kontroll.** `POST /api/kartverktyg/<projekt>/validera` tar nu även K9 `markhojd` (polygon som GeoJSON Polygon, `egenskaper.niva_rh2000`
i m RH 2000; utanför projektet eller utan nivå ger `fel`). Svaret får det additiva fältet `skarvar`: `null` när förslaget saknar ny mark, annars
```json
{"kontrakt": "floden-skarvkontroll/v1", "band_m": 10.0, "min_djup_m": 0.05, "min_okning_m": 0.03,
 "antal": 1, "tillkommande_volym_m3": 25.1, "ovriga_nya_antal": 0, "ovriga_tillkommande_volym_m3": 0.0,
 "fynd": [{"nr": 1, "typ": "ny | djupare", "x_m": 0.0, "y_m": 0.0, "botten_rh2000": 0.0, "overfall_rh2000": 0.0,
           "overfall_x_m": 0.0, "overfall_y_m": 0.0, "storsta_djup_m": 0.0, "djup_fore_m": 0.0, "yta_m2": 0.0,
           "volym_m3": 0.0, "tillkommande_volym_m3": 0.0, "avstand_till_kant_m": 0.0, "atgard": "text"}]}
```
Koordinater i EPSG:3011, höjder RH 2000, enheter m, m², m³. Högst tre fynd skrivs även som text i `varningar` (resten finns bara i `skarvar.fynd`); kontroll som inte kan köras
(för stort fönster) ger en rad i `varningar`, inte fel. Övriga fält i svaret är oförändrade.

**Regel.** Fyllnadsdjupet i en cell är lövsänkans överfall minus markhöjden (K2, `sankgraf.hierarki.bygg_sankgraf`), före och efter. En sänka är *ny* om största djup före är under `min_djup_m` och efter minst så stort,
*djupare* om djupet ökat med minst `min_okning_m`; den redovisas om en cell med ökat djup ligger inom `band_m` från lappens kant (båda sidor). Samma indata ger samma lista (sorterad på tillkommande volym).

**R4 (byggt):** K9 `markhojd` har `lutning`, `delta_m` och `slant`; K3 `HojdYta` har `lutning`, `delta_m`, `slant_forhallande`, `slant_bredd_m`, `slant_markslag` (se K3 och K9). Lappens yta i kontrollen är polygonerna plus de celler vars höjd ändrats, så att släntens zon räknas som lapp (band och `avstand_till_kant_m` mäts från släntens yttre kant). Själva svaret `floden-skarvkontroll/v1` är oförändrat. K50 `floden-ritlager/v1` (ritlager) är byggt (R2, nedan).

**R5 (byggt, additivt):** (1) Varje fynd i `skarvar.fynd` har valfria `omrade` (GeoJSON `Polygon`/`MultiPolygon` i EPSG:3011, sänkans yttre kant; för sänkor över 20 000 celler det konvexa höljet) så att klienten kan rita sänkan som yta; äldre läsare ignorerar fältet. (2) `validera` räknar nu även `brytlinje_ny`, `brytlinje_bort` och `oppning_ny` i lappen, så ett utlopp syns i kontrollen. (3) Nytt anrop `POST /api/kartverktyg/<projekt>/skarvatgard` (roll utredare, samma kropp som `validera`) svarar `floden-skarvatgard/v1`:
`{"kontrakt", "fore": <skarvar>, "atgard": null | {"slag": "slant"|"utlopp"|"kombination", "text", "steg": [...], "mal_id", "andra": [K9-ändringar som ersätter], "nya": [K9-ändringar som läggs till], "efter": <skarvar>, "loser_allt": bool}, "skal": text|null, "skarvar": <skarvar för förslaget>}`.
Förslaget är deterministiskt: slänt 1:3, 1:5, 1:10 på den största ytan som angränsar till fyndet, därefter ett utlopp (passage, `oppning_ny`, 1 m bred, sänkt till sänkans botten, genom överfallet, 2 m förbi kanten), upp till tre rundor; varje kandidat verifieras genom att kontrollen körs om (`efter`). Klienten tillämpar åtgärden först efter bekräftelse. Ingen ändring av K9.

## K50 – Ritlager `floden-ritlager/v1` (v1)

Tillagt 2026-11-24 (R2 i `docs/design/RITVERKTYG.md`, beslut i `docs/BESLUT.md` 2026-11-24; additivt, ändrar inget äldre kontrakt: K9 behåller sina ändringstyper). Kod: `karna.ritlager`, mallar i `data/ritlager/<namn>.toml` (förval `standard.toml`).

Ett **ritlager** är en samling objekt av samma geometrityp och **roll i beräkningen**. Rollen, inte ett symbolnummer, avgör vilken K9-/K1-ändring ett objekt blir när förslaget kontrolleras, sparas och körs.

```json
{
  "kontrakt": "floden-ritlager/v1",
  "lager": [
    {"lager_id": "hus", "namn": "Hus", "geometri": "polygon", "roll": "byggnad",
     "stil": {"fyllning": "#d98c5f", "linje": "#8a4b24", "linjebredd_px": 2, "monster": null},
     "synlig": true, "last": false, "tonad": false, "opacitet": 1.0,
     "kalla": "ritat", "dataklass": "oppen",
     "egenskaper_mall": {"hojd_m": "tal"}, "egenskaper_forval": {}}
  ],
  "objekt": [
    {"objekt_id": "nytt_hus", "lager_id": "hus",
     "geometri": {"type": "Polygon", "coordinates": []}, "egenskaper": {"hojd_m": 18.0}}
  ]
}
```

- **Lager.** `lager_id` (a-z, 0-9, `-`, `_`, högst 60 tecken, unikt), `namn` (1-60 tecken), `roll` (`byggnad`, `mark`, `hardgjort`, `vegetation`, `vatten`, `brytlinje`, `oppning`), `geometri` (`polygon`, `linje`, `punkt`; rollen begränsar: byggnad, mark, hårdgjort, vegetation och vatten är polygon, brytlinje och öppning är linje; `punkt` är reserverad), `stil` (bara visning: `fyllning` och `linje` som `#rrggbb`, `linjebredd_px` 0-20, `monster`), `synlig`, `last`, `tonad`, `opacitet` (0-1), `kalla` (`ritat`, `fil:<namn>`, `k1:<ruta>`, `baskarta:<profil>`, `lokal:<namn>`, `ledning...`), `dataklass`, `egenskaper_mall` (egenskap -> `tal`, `kod` eller `text`; vägledning för panelen) och `egenskaper_forval` (värden som gäller objekt som inte anger egenskapen; tillägg mot designen, t.ex. markslag 4 i Grönyta). Stil, synlighet, låsning och tonad ingår **inte** i K9-nyckeln.
- **Objekt.** Geometri som GeoJSON i EPSG:3011 av lagrets typ (ringar normaliseras: moturs, 1 cm). Egenskaper utanför rollens tillåtna (nedan) ger fel. `objekt_id` (bokstäver, siffror, `-`, `_`) blir `andring_id`.
- **Roll -> K9/K1** (`karna.ritlager.oversatt`, testad per roll):

| Roll | Egenskaper | Blir |
| --- | --- | --- |
| `byggnad` | `hojd_m` eller `tak_rh2000`; `takform`, `andamal`, `vaningar` | K9 `byggnad_ny` |
| `mark` | exakt en av `niva_rh2000`, `lutning` (fyra former, K9 `markhojd`), `delta_m` eller `terrang` (`floden-hojdraster/v1` med `skarv_m`); valfria `slant` (`forhallande` eller `bredd_m`, ev. `markslag`), `osakerhet_m`, `markslag` | K9 `markhojd` (-> K3 `HojdYta`) |
| `hardgjort` | `niva_rh2000`, `osakerhet_m` (valfria) | K9 `markslag` kod 1; med nivå `markhojd` med `markslag` 1 |
| `vegetation` | `hojd_m` (>= 0) och/eller `markslag` (4 gräs, 5 skog) | K9 `vegetation` och/eller `markslag`; andra ändringen får id `<objekt_id>~markslag` |
| `vatten` | `volym_m3`, `botten_rh2000`, `markslag` | K9 `markslag` kod 8; med `volym_m3` `magasin` |
| `brytlinje` | `typ` (kantsten, mur, stodmur, staket, bankkant), `hojd_m` (> 0); eller `bort: true` med valfri `tolerans_m` och `typ` | K9 `brytlinje_ny`, med `bort` `brytlinje_bort` (R3) |
| `oppning` | `typ` (trumma, port, passage), `bredd_m`, `botten_rh2000` (krävs) | K9 `oppning_ny` (R3) |

  Brytlinjer och öppningar har K9-ändringstyper sedan R3 och räknas i skyfallsberäkningen (ingen "tillämpas inte"-varning längre). Vid dubbla `andring_id` (fri ändring och ritat objekt) ges fel, inget skrivs över.
- **Dataklass** (`oppen`, `intern`, `skyddad`; `personuppgifter` nekas, AGENTS.md). Effektiv klass (`effektiv_dataklass`): en stängd källa (`baskarta:`, `ledning`, `lokal:`) är minst `intern` (ledningar `skyddad`) vad lagret än deklarerar; en `fil:`-källa utan deklarerad klass är `intern`; ett lager `ritat` i ett stängt projekt är minst `intern`. Ett stängt lager **lämnas inte ut via MCP**: `for_mcp` ger bara id, namn, roll och klass, utan objekt. Ett förslag med objekt i ett stängt lager skriver sin K9-fil till `<kartverktygsmapp>/<projekt>/k9_stangda/` med en `oppenhet.toml` (K38) med `oppen = false`, så att körningen av det inte heller lämnas ut. MCP:s klasser `oppet`, `internt`, `skyddat` motsvarar dem (`till_mcp_klass`).
- **Förval.** Ett dokument utan `lager`, och ett förslag utan ritlager, får lagren i `data/ritlager/standard.toml`: Hus (byggnad), Mark (ny nivå) (mark), Gata och hårdgjort (hardgjort), Grönyta (vegetation, markslag 4), Vatten (vatten), Mur och kant (brytlinje), Passage och trumma (oppning).

**API (additivt).** `GET /api/kartverktyg/<projekt>` får `ritlager: {kontrakt, lager, roller}` (förvalda lager och vad varje roll blir). `POST .../validera` och `POST .../scenarier[/<slug>]` tar `ritlager` (objekten översätts och läggs till `andringar`, som är de fria ändringarna) och svarar med `andringar` (hela K9) och `ritlager` (normaliserat). Förslagsfilen (`floden-kartverktyg/v1`, oförändrad version) får fältet `ritlager`; `andringar` i filen är hela K9, så äldre läsare och körvägen fungerar som förut. `GET .../scenarier/<slug>` ger `ritlager` (förvalda lager om filen saknar det) och `fria_andringar` (K9 som inte kommer ur objekt). Samma objekt ger samma K9 och samma nyckel som en handskriven ändring. MCP `projekt_info` får `ritlager` (stängda lager utan innehåll) och `roller`.

**R3 (byggt, 2026-11-24, additivt).** Klienten ritar linjer och ytor i alla roller (se `docs/design/RITVERKTYG.md`). `GET /api/kartverktyg/<projekt>/info` (projektinfo) får `brytlinjer` (basens brytlinjer som `{typ, hojd_m, koordinater}`, högst 20 000) och `brytlinjer_trunkerade`; klienten fäster mot dem och visar dem. K50-objekt av rollerna mark, hårdgjort, vegetation, vatten (`Polygon`) och brytlinje, öppning (`LineString`) sparas som förut; z på enskilda punkter sparas inte i geometrin: en lutande yta anges i egenskapen `lutning` (K9 `markhojd`), som klienten kan bygga ur hörnens höjder (`lutning.punkter`).

*(K51 är reserverad för Spår B – `floden-snabbskiss-dagsljus/v1`.)*

## K51 – Snabbskiss dagsljus `floden-snabbskiss-dagsljus/v1` (v1)

Levererar färdigberäknat höjdmosaikunderlag (DSM/terreng) och solbanepositioner för klientens interaktiva WebGPU-snabbskiss av marksoltimmar/dagsljus (Spår B), bit-identiskt i `<f4` med serverns `dagsljus.floden_losare`.

**Endpoint:** `GET /api/kartverktyg/<projekt>/snabbskiss/dagsljus?scenario=<id>&analys=<id>`
- `scenario`: valfri frågeparameter, t.ex. `"nulage"` / `"fore"` (standard) eller id på sparat scenario / bas. Okänt scenario ger `404`.
- `analys`: valfri frågeparameter (standard `"sol"` / `"soltimmar_mark"`). Okänd analys eller icke-dagsljusanalys ger `404`.

**Behörighet:** Kräver inloggad användare (`401`) och projektroll minst `"lasare"` (`kraver_projektbehorighet(..., minst="lasare")`, annars `403`; okänt projekt ger `404`). Gäller både öppna och slutna projekt (se beslut 2026-12-11). K38 för MCP/extern AI påverkas inte.

**Storleksspärr (CX23):** Mosaiker som överstiger `FLODEN_MAX_DAGSLJUS_CELLER` avvisas med HTTP `422`.

**Svar (`200 OK`, JSON):**
```json
{
  "format": "floden-snabbskiss-dagsljus/v1",
  "projekt": "demokvarteret",
  "scenario": "nulage",
  "analys": "sol",
  "markning": "Snabbskiss, räknad i din webbläsare (WebGPU, f32). Rapporter använder serverns beräkning (f64).",
  "berakningsplats": "klient_webgpu_f32",
  "verifierad_f64": false,
  "dataklass": "oppet",
  "kodversion": "2026.12.11+...",
  "cell_m": 1.0,
  "nx": 400,
  "ny": 400,
  "vast_m": 151150.0,
  "nord_m": 6580550.0,
  "fonster": [50, 350, 50, 350],
  "rmax_celler": 50.0,
  "n_riktningar": 32,
  "steg_h": 0.5,
  "datum": ["2026-06-21"],
  "z_m": { "dtyp": "float32", "form": [400, 400], "base64": "..." },
  "terrang_m": { "dtyp": "float32", "form": [300, 300], "base64": "..." },
  "sol_hojd_rad": { "dtyp": "float32", "form": [48], "base64": "..." },
  "sol_azimut_rad": { "dtyp": "float32", "form": [48], "base64": "..." }
}
```
- `koordinater` och utbredning: SWEREF 99 18 00 (`EPSG:3011`), höjder i RH 2000. `vast_m` och `nord_m` är nordvästligaste hörnet för `z_m[0, 0]` (rad 0 = norr).
- `fonster`: `[rad_start, rad_slut, kol_start, kol_slut]` – halvöppet indexfönster i `z_m` som motsvarar projektets fokusområde.
- `z_m`, `terrang_m` (valfri: markhöjd utan byggnader beskuren till `fonster` `[rad_slut - rad_start, kol_slut - kol_start]`, utelämnas/null om den saknas eller överskrider storleksgräns), `sol_hojd_rad`, `sol_azimut_rad`: K37-kodade little-endian `float32`-matriser (`{"dtyp": "float32", "form": [...], "base64": "..."}`).
- `dataklass`: `"oppet" | "internt" | "skyddat"`.
- `berakningsplats`: alltid `"klient_webgpu_f32"`, `verifierad_f64`: alltid `false`.

**Kontraktsregler:**
1. K51 ändrar inte K0, K37, K38, K50 eller K52 och lägger inga data till AI/MCP-svar.
2. `z_m`, `nx`, `ny`, `fonster`, `rmax_celler`, `sol_hojd_rad` och `sol_azimut_rad` ska matcha serverns `dagsljus.floden_losare` bit-identiskt i `<f4`.

## K52 – Förberäkning uppströms `floden-uppstroms-forberakning/v1` (v1)

Tillagt 2026-12-11 (Spår P, ersätter `floden-uppstroms-forberakning/prototyp-3`; K46-manifestet kan peka ut mappen via additiva `forberakningar.uppstroms`). Kod: `sankgraf.uppstroms`.

En förberäknad K52-katalog innehåller hela geografins tillrinningsunderlag så att enskilda projektkörningar bara behöver räkna om sin `projektruta` och skarva den mot geografins yttre flödesvägar:

| Fil | Typ | Innehåll |
| --- | --- | --- |
| `meta.json` | JSON | Metadata, parametrar och SHA-256-kontrollsummor: `kontrakt = "floden-uppstroms-forberakning/v1"`, `format`, `x_min`, `y_max`, `px`, `form`, `epsg`, `regn_m`, `takvatten`, `takvatten_andel_ledning`, `avtappning_mm_h`, `forluster`, `noder`, `lov`, `rotsankor`, `overforingar`, `kvar_i_sankor_m3`, `har_recipient`, `brytlinjer`, `k1_kontrollsummor`, `sha256_ct`, `sha256_z`, `sha256_mark_z`, `sha256_aktiv`, `sha256_vol`, `sha256_noder`, `sha256_markslag`, valfria `sha256_recipient`, `sha256_brytlinjer`, `sha256_tak_per_cell` |
| `ct.npy` | `int32 [H, B]` | Lövcell → sänknod-id (EPSG:3011, `HAV_NOD_ID = -1` för öppna recipienter/yttre utlopp, `BYGGNAD_NOD_ID = -2` för byggnadsceller) |
| `z.npy` | `float32 [H, B]` | Geografins markhöjd inklusive brytlinjer/byggnader i RH 2000 |
| `aktiv.npy` | `bool [H, B]` | Aktiva markceller |
| `vol.npy` | `float32 [H, B]` | `cellvolym` (m³ vatten per cell i geografin vid referensregnet `regn_m`) |
| `noder.npz` | NumPy `.npz` | Nodernas egenskaper: `forald`, `ut_lov`, `overfall`, `niva`, `ar_lov`, `barn`, `lov_in`, `rot`, `mott_rot`, `overforingar`, `overfall_cell`, `ut_till_rec` |
| `recipient.npy` *(valfri)* | `bool [H, B]` | Öppna recipienter (`recipient.tif` i geografin) där `ct == HAV_NOD_ID` |
| `brytlinjer.json` *(valfri)* | JSON | Geografins brytlinjer (lista av `BrytlinjePost`-objekt i EPSG:3011) så kantbarriärer bevaras även utanför `projektrutan` |
| `tak_per_cell.npy` *(valfri)* | `float32 [H, B]` | Geografins takvattenfördelning per markcell (m³ vid `regn_m`), så takvatten från byggnader som sträcker sig över den 1-cellsbreda gränsringen runt `projektrutan` inte dubbelräknas |

**Ogiltigförklaringsregel (strikt SHA-256- och gränsringkontroll, körs alltid i `skarva` / `skarva_med_utokning`):**
En K52-förberäkning är giltig för en körning bara om samtliga fyra villkor uppfylls (annars höjs `UppstromsFel`):
1. **Regn och rutnät:** `regn_m` matchar exakt (`<= 1e-6 m` skillnad), cellstorleken (`px`) matchar exakt och `projektruta` ligger inom geografins rutnät (med 1-cellsbred ring).
2. **Konservativ takvattenregel:** `takvatten=True` i projektet kräver `meta["takvatten"] is True` (och att `meta["takvatten_andel_ledning"]` stämmer mot frågans `takvatten_andel_ledning`). Om projektet har `takvatten=False` accepteras även en förberäkning med `takvatten=True`.
3. **K1-rutor (`k1_kontrollsummor`):** Alla K1-rutor i `k1_kontrollsummor` måste finnas i projektets underlag. Rutor som *inte* överlappar `projektrutan` måste ha identisk SHA-256 för `mark.tif` samt alla närvarande av `markslag.tif`, `brytlinjer.gpkg`, `oppningar.gpkg` och `recipient.tif`. (Bakåtkompatibel form med enbart sträng-hash för `mark.tif` kontrolleras på samma sätt mot `mark.tif`.)
4. **Överlappande K1-rutor (1-cellsring):** För rutor som överlappar `projektrutan` får projektet ändra mark, markslag, byggnader, brytlinjer, öppningar och recipienter *inne i* `projektrutan`, men den 1-cellsbreda gränsringen direkt utanför `projektrutan` kontrolleras cell för cell mot `aktiv.npy`, `z.npy` (`eff_z[ring & aktiv]` mot `z[ring & aF]`) samt `recipient.npy` (`rec_bbox[ring & aktiv]` mot `recipient[ring & aF]`, annars fel).

**K21-resultatcache:** När en K21-körning använder `uppstroms_forberakning` ingår `sha256` av K52-katalogens `meta.json` i jobbets cache-nyckel (`nyckel_objekt`), så regenerering på samma sökväg alltid ogiltigförklarar `ResultatCache`.
