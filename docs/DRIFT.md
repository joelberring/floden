# Drift på server

Upplägget (Joel 2026-11-22, `BESLUT.md`): en liten basserver hos Hetzner (`floden.berring.se`), beräkningsarbetare som
startas vid behov, en egen bucket i O-Tids Object Storage, fasta månadsbudgetar och **demo först**. Hela planen med
motiv, kostnader och GPU står i projektdokumentet *Floden på server – upplägg* (`design/server-och-drift.md` i
Claude-projektet) och sammanfattas i `PLAN.md`, avsnitt "Drift – server (S)".

Mönstret är lyft från O-Tid (github.com/joelberring/otid, MIT): `Dockerfile`, `docker-compose.prod.yml`,
`deploy/Caddyfile`, avbildningar i ghcr.io efter grön CI (O-Tid ADR-0195).

## Avbildningen (S1)

| Del | Vad |
| --- | --- |
| `Dockerfile` | Fyra steg: webbklienten (Node 24, `npm run build`), Rust-verktygen (`lasclip`, `tvad_karna`, `sankgraf_karna`, `buller_karna`), LibreDWG `dwgread` 0.13.3 (statiskt länkad, GPL v3, `FLODEN_DWGREAD`), samt körning (Python 3.12, `pip install -e ".[konto,mcp,rapport,rhino,s3,server]"` inkl. `boto3` för S3, `uvicorn` för ASGI och `rhino3dm` för 3D-importen). Kör som användare `floden` (uid 1000). |
| `deploy/start.sh` | Vägrar starta om inloggningen är av (utom med `FLODEN_TILLAT_UTAN_INLOGGNING=1`), bygger demovärlden första gången om `data/demo/varld/demo.json` saknas (`FLODEN_DEMO=1`), startar `floden webb` på port 8765 i containern i serverläget `FLODEN_SERVER` (`asgi` som förval: uvicorn med `src/webb/asgi.py`, 25 MB kroppstak även vid chunked överföring, semafor på tunga beräknings-/rapport-/projekt-POST och kötak `max_ko` som svarar 503 med `Retry-After`, låsfri `/api/halsa` samt ren avstängning via `lifespan.shutdown`; `trad` är standardbibliotekets trådserver som reserv med stöd för `GET`/`POST`/`PUT`/`DELETE`). |
| `docker-compose.prod.yml` | `floden` (ingen port utåt, konfigurerbart minnestak `FLODEN_MEM_LIMIT`, förval `3g`, fail-fast celltak `FLODEN_MAX_SANKGRAF_CELLER`, miljövariabler för OAuth, nyckelhemlighet samt valfri S3-objektlagring och lokal LRU-cache: `FLODEN_S3_TYP`, `FLODEN_S3_ENDPOINT`, `FLODEN_S3_BUCKET`, `FLODEN_S3_REGION`, `FLODEN_S3_ACCESS_KEY`, `FLODEN_S3_SECRET_KEY`, `FLODEN_S3_PREFIX`, `FLODEN_LOKAL_CACHE_MAPP`, `FLODEN_LOKAL_CACHE_MAX_GB`) och `caddy` (`caddy:2.11.7`, HTTPS, HSTS, `noindex`, 25 MB-gräns). |
| `.github/workflows/avbildning.yml` | Bygger och röktestar avbildningen på grenar; efter grön CI på `main` läggs den upp som `ghcr.io/joelberring/floden:<sha>`, `:<kort sha>` och `:main`. |

`FORWARDED_ALLOW_IPS` (satt till `*` i `docker-compose.prod.yml`, kan åsidosättas i `.env`): Uvicorn litar annars bara på `X-Forwarded-For` från 127.0.0.1, men Caddy kommer från Docker-nätet, så utan den ser Floden Caddys adress i stället för klientens. `*` är säkert eftersom Floden inte har någon port utåt; ta inte med den om containern någonsin exponeras direkt.

Avbildningen är bara `linux/amd64`, så basservern ska vara en x86-typ (CX23/CX33), inte CAX (ARM).

## Logga in på servern

Basservern nås med SSH som `root` (Joel 2026-12-13):

```bash
ssh root@floden.berring.se
```

- Namnet pekar på serverns adress via DNS-posten ovan (avsnittet "Sätta upp servern"). Fungerar inte namnet, använd
  serverns IP-adress direkt (`ssh root@<IP>`). Adressen står i Hetzners Cloud Console (https://console.hetzner.com, under
  servern) och skrivs medvetet inte här, eftersom repot är publikt.
- Inloggningen sker med SSH-nyckeln på Joels dator (`~/.ssh`). Lösenord och nycklar läggs aldrig i repot. Kommer du inte in:
  öppna konsolen för servern i Hetzners Cloud Console, där rotlösenordet också kan återställas.
- Floden ligger i `/srv/floden`; driftkommandona i det här dokumentet körs därifrån
  (`docker compose -f /srv/floden/docker-compose.prod.yml …`).

## Sätta upp servern

```bash
# På servern (Docker installerat), i en mapp, t.ex. /srv/floden
curl -fsSLO https://raw.githubusercontent.com/joelberring/floden/main/docker-compose.prod.yml
mkdir -p deploy && curl -fsSL -o deploy/Caddyfile https://raw.githubusercontent.com/joelberring/floden/main/deploy/Caddyfile
curl -fsSL -o .env https://raw.githubusercontent.com/joelberring/floden/main/deploy/prod.env.example
curl -fsSL -o config.local.toml https://raw.githubusercontent.com/joelberring/floden/main/deploy/config.local.toml.example
# Fyll i .env (domän, Googles klient-id och hemlighet, FLODEN_NYCKELHEMLIGHET) och kontrollera config.local.toml.
mkdir -p data/konto data/cache data/demo data/lokal && sudo chown -R 1000:1000 data
docker compose -f docker-compose.prod.yml pull
docker compose -f docker-compose.prod.yml up -d
docker compose -f docker-compose.prod.yml logs -f floden
```

- **Paketet måste vara publikt** på ghcr.io (GitHub → Packages → floden → Package settings → Change visibility), annars
  kan servern inte hämta avbildningen utan inloggning.
- `config.local.toml` måste finnas **som fil** innan `up` (annars skapar Docker en katalog med det namnet).
- DNS: en A-post (och AAAA) för `floden.berring.se` till serverns adress innan Caddy startar, så att certifikatet går att hämta.
- Google: redirect-URI `https://floden.berring.se/konto/callback/google` (`docs/KONTO.md` avsnitt 2).
- Första administratören: `docker compose -f docker-compose.prod.yml exec floden python -m konto.admin …` (`docs/KONTO.md` avsnitt 7). Därefter sköts inbjudningar, roller och spärr av konton i webben (sidan **Administration**, bara för superadmin och organisationsadmin; `docs/KONTO.md` avsnitt 10).
- Bjuda in en kollega med stora rättigheter (men inte superadmin): se "Organisation och kollega" nedan.
- Nyckelhemligheten `FLODEN_NYCKELHEMLIGHET` (nästa avsnitt) ska vara satt i `.env` innan användarna lägger in egna nycklar.

## Nyckelhemligheten (`FLODEN_NYCKELHEMLIGHET`)

Varje inloggad användare kan lägga in egna API-nycklar på sidan **Nycklar** (Lantmäteriets STAC/nedladdning samt
AI-leverantörerna Gemini, OpenAI och Anthropic/Claude med primärväljare; nyckeln för Anthropic används när användaren låter en språkmodell skriva en rapports löptext, se `docs/RAPPORTER.md`, och servern anropar då `api.anthropic.com`. Stäng av med `FLODEN_AI_RESONEMANG=0` i `.env`; övriga inställningar är `FLODEN_AI_SKRIBENT`, `FLODEN_AI_GRANSKARE`, `FLODEN_AI_MAX_TOKEN_PER_RAPPORT` och `FLODEN_AI_MAX_TOKEN_PER_DAG`). Nycklarna lagras **krypterade**
(Fernet ur `cryptography`) i kontodatabasen, en rad per konto och typ. Krypteringsnyckeln, *nyckelhemligheten*, läses
ur miljövariabeln `FLODEN_NYCKELHEMLIGHET` och ligger aldrig i databasen, i git eller i `config.local.toml`.

Skapa hemligheten en gång, på valfri dator med Python och `cryptography` (finns i Floden-avbildningen):

```bash
python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())"
```

(Går också i containern: `docker compose -f docker-compose.prod.yml exec floden python -c "…"`.) Lägg raden i `.env` bredvid `docker-compose.prod.yml` (`docker-compose.prod.yml` skickar in den i containern) och starta om:

```bash
echo 'FLODEN_NYCKELHEMLIGHET=<det som skrevs ut>' >> .env
docker compose -f docker-compose.prod.yml up -d
```

- **Saknas hemligheten** (eller är den ogiltig) är funktionen avstängd: sidan Nycklar säger att den inte är påslagen
  på servern, ingen nyckel kan sparas och ingenting sparas någonsin okrypterat. Servern startar ändå. En användare kan
  ta bort en redan sparad nyckel även då.
- **Spara hemligheten på ett andra ställe** (lösenordshanterare). Förloras den går de sparade nycklarna inte att läsa
  och användarna får lägga in dem igen; resten av Floden påverkas inte. Hemligheten ingår inte i någon backup av `data/`.
- **Byta hemlighet:** sätt den nya först och den gamla efter ett komma, `FLODEN_NYCKELHEMLIGHET=<ny>,<gammal>`. Den
  första krypterar, alla kan läsa. En nyckel krypteras om med den nya första gången användaren sparar den på nytt;
  ta bort den gamla när alla har gjort det (eller när ni accepterar att de som inte gjort det lägger in nyckeln igen).
- **Vad som skyddas:** en nyckel visas aldrig igen efter att den sparats (bara "sparad <datum>, slutar på …abcd"),
  och hamnar aldrig i loggar, felmeddelanden, körlogg, `run.json` eller MCP. Med inloggning på använder Lantmäteri-
  hämtningen (`floden data lantmateriet --konto <konto-id>`) användarens egen nyckel och aldrig servernyckeln i miljön.

## MCP på servern (`/mcp`)

`floden webb --server asgi` (förvalet i avbildningen) monterar MCP:s Streamable HTTP på `https://floden.berring.se/mcp`, i samma
process som webben (`src/floden_mcp/montera.py`): samma konton, samma körningar, ett enda `data/`. Inloggning krävs på varje anrop,
antingen en personlig MCP-token (`Authorization: Bearer fl_mcp_...`) eller en session; kopplingen från Claude-appen (OAuth) beskrivs i
`docs/KONTO.md` och `docs/KOM-IGANG.md`. `/mcp` är **av** när inloggningen är av och värden inte är loopback (servern skriver då varför
vid start); `--ingen-mcp` stänger den uttryckligen. Skyddet mot DNS rebinding släpper bara in `Host: floden.berring.se`
(`[konto] offentlig_url` i `config.local.toml` måste därför vara `https://floden.berring.se`).

Caddy (`deploy/Caddyfile`) skickar `/mcp` utan komprimering och utan buffring (`flush_interval -1`), så att SSE-strömmarna når klienten
direkt; resten av sajten är som förut. Caddyfilen är kontrollerad med `caddy validate` (Caddy 2.10).

**Content-Security-Policy och OpenStreetMap-bakgrunden.** `deploy/Caddyfile` tillåter `https://tile.openstreetmap.org` för `img-src` och `connect-src` (MapLibre hämtar plattorna med `fetch`), och `blob:` och `data:` för `connect-src` (kartbilder som webben själv hämtat från servern och arbetsbänkens tomma bild; de blockerades förut av `default-src 'self'`). Ingen annan extern adress är tillåten. Klientfilerna och Caddy ger `Referrer-Policy: strict-origin-when-cross-origin` (förut `same-origin` från appen): OpenStreetMaps plattservrar kräver en Referer, och bara sidans ursprung skickas, aldrig sökvägen. Ändringen gäller först när Caddyfilen hämtats på servern och Caddy laddats om (se ovan).

**Det här gör Joel på servern** (`/srv/floden` är inte en git-klon, så filerna hämtas med `curl`; först när ändringen är mergad till `main`
och avbildningen byggts efter grön CI):

```bash
cd /srv/floden
curl -fsSLO https://raw.githubusercontent.com/joelberring/floden/main/docker-compose.prod.yml
curl -fsSL -o deploy/Caddyfile https://raw.githubusercontent.com/joelberring/floden/main/deploy/Caddyfile
docker compose -f docker-compose.prod.yml pull
docker compose -f docker-compose.prod.yml up -d
docker compose -f docker-compose.prod.yml exec caddy caddy reload --config /etc/caddy/Caddyfile   # Caddyfilen är en bind-montering: ladda om den
```

Inget nytt i `.env` eller `config.local.toml` behövs. Kontrollera att `config.local.toml` har `offentlig_url = "https://floden.berring.se"`.
OAuth för Claude-appen kräver ingen ytterligare inställning (endpoints under `/oauth/` och `/.well-known/` når Floden genom Caddys
standardflöde); Anthropics servrar måste kunna nå sajten (inga IP-spärrar framför Caddy). Prova sedan: logga in på https://floden.berring.se, skapa en token under *Nycklar > MCP-token* och kör kommandot som visas
(`docs/KOM-IGANG.md`). Kontodatabasen migreras av sig själv vid start (schemaversion 4: tabellen `mcp_token` och OAuth-tabellerna, se
`docs/KONTO.md` avsnitt 12 och 13); ta en kopia av `data/konto/konto.sqlite` före uppdateringen om du vill kunna backa.

Körloggen för MCP-anrop ligger i `data/lokal/mcp/korlogg.jsonl` (volymen `./data/lokal`) och har konto-id och token-id, aldrig token.
Spärren för data som inte är öppna (`docs/MCP.md`) är alltid på; data under `data/lokal` räknas som stängda för MCP.

## Markunderlag för ekologi: NMD och VMI

Habitatnätverken (`docs/EKOLOGI.md`, K47) behöver NMD (Nationella marktäckedata, Naturvårdsverket, 10 m raster, öppna data, CC0,
SWEREF 99 TM) och, valfritt, Våtmarksinventeringen (VMI, inventerad 1981-2005, äldre). Containern som koden byggdes i når bara
GitHub och paketregister, så inläsarna är testade mot syntetiska raster och vektorer och **inte körda mot riktiga filer**. Exakta
filnamn och adresser är därför inte kontrollerade: hämta dem från Naturvårdsverkets sidor.

- NMD: https://www.naturvardsverket.se/verktyg-och-tjanster/kartor-och-karttjanster/nationella-marktackedata/ladda-ner-nationella-marktackedata/
  (filer under https://geodata.naturvardsverket.se/nedladdning/marktacke/ , NMD2018 eller NMD2023, basskiktet som GeoTIFF).
- VMI: https://geodata.naturvardsverket.se/nedladdning/VMI/ (en mapp per län, GIS-skikt i `5_GIS_skikt`).

Kommandon på servern, ett per rad (kärnan är områdets avgränsning i EPSG:3011; bufferten väljs efter nätverkets tröskel, 2-5 km):

```bash
mkdir -p data/lokal/ekologi/nmd data/lokal/ekologi/prov1
curl -fL -o data/lokal/ekologi/nmd/nmd.zip "<NMD-URL från nedladdningssidan>"
unzip -o data/lokal/ekologi/nmd/nmd.zip -d data/lokal/ekologi/nmd
docker compose -f docker-compose.prod.yml exec floden python -m data_inlasning.nmd klipp --nmd data/lokal/ekologi/nmd/<NMD-fil>.tif --kaerna <E0> <N0> <E1> <N1> --natverk barrskog-nacka --ut data/lokal/ekologi/prov1
curl -fL -o data/lokal/ekologi/vmi.zip "<VMI-URL för länet>"
docker compose -f docker-compose.prod.yml exec floden python -m data_inlasning.vmi klipp --vmi data/lokal/ekologi/<VMI-fil>.gpkg --kaerna <E0> <N0> <E1> <N1> --buffert-m 3000 --ut data/lokal/ekologi/prov1
```

Kommandona skriver `nmd.tif` och `nmd.json` (källa, kontrollsumma, utbredning) respektive `kand_vatmark.tif` och
`kand_vatmark.json` (märkt som äldre). Lagren är projektlager: ange dem som indata i projektets ekologifråga, som i
`exempel/fragor/demo_ekologi.toml`:

```toml
indata = { nmd = "data/lokal/ekologi/prov1/nmd.tif" }
```

Ritade hus (K9) läggs ovanpå som NMD 51 av lösaren.

**Som lager i geografin (K46).** Hellre än projektlager mappas NMD och VMI en gång per geografi, med kontextbuffert (2-5 km ur
längsta tröskel) runt kärnan, och ingår i manifestet som `lager.nmd` och `lager.vmi` (innehållsadresserade, sha256-verifierade):

```bash
docker compose -f docker-compose.prod.yml exec floden floden geografi mappa <geografi-id> --konto <superadmin> --nmd data/lokal/ekologi/nmd/<NMD-fil>.tif --vmi data/lokal/ekologi/<VMI-fil>.gpkg --nmd-troskel-m 3000
```

Båda är valfria; `--nmd-troskel-m` (förval 3000, begränsas till 2-5 km) är den längsta spridningströskel som geografin ska
prövas mot. **Ekologilösaren läser lagren ur geografin** (indataroll `geografi`, tillagd 2026-11-23): ange manifestet i frågefilen,

**Inventerade träd (valfritt lager för ädellövsambandet).** Lägg trädfilen (GeoPackage, Shapefile eller GeoJSON; bara punkt, trädslag
och stamomkrets/diameter läses) under `data/lokal/ekologi/` och lägg till `--trad data/lokal/ekologi/<tradfil>.gpkg` i kommandot ovan
(valfritt `--trad-natverk`; förval `adellov-nacka`, vars `[valfritt_lager.falt]` anger fältnamnen). Lagret `lager.tradpunkter` är
stängt för MCP tills `--villkor-kontrollerade` anges. Lösaren använder det med `anvand_trad = true` (`docs/EKOLOGI.md`). Inte
provat mot en riktig trädinventering.

```toml
[[analyser]]
id = "konnektivitet"
losare = "ekologi.konnektivitet"
parametrar = { natverk = "barrskog-nacka", max_celler = 600000, max_flackar = 120 }
indata = { geografi = "data/lokal/geo/<geografi-id>/v1/manifest.json" }
```

Lösaren verifierar lagrens sha256, klipper ut projektets rutor plus kontextbuffert (nätverkets längsta tröskel, 2-5 km, aldrig
utanför lagret) och lägger K9-hus ovanpå som NMD 51. Är geografins lager mappat med kortare buffert än behovet varnar lösaren.
Kärna plus 3 km buffert blir många celler: höj `max_celler` och `max_flackar` efter området (felen säger vad som behövs).
Indatarollen `nmd` finns kvar som alternativ och kan inte kombineras med `geografi`. Inget av det här är prövat mot riktiga
NMD- eller VMI-filer. Stockholms nätverk 2022 körs bara lokalt mot stadens biotopdatabas (inte öppen) och ska aldrig laddas upp.

## Organisation och kollega (organisationsroller)

Roller i en organisation: `medlem` < `ledare` < `organisationsadmin` < `agare`. Organisationsadmin och ägare är utredare, ledare är läsare, i de av organisationens projekt som är **delade med organisationen** (inte i privata projekt, inte i andras). Nya projekt är privata. Superadmin ger fortfarande ingen projektdata. Detaljer: `docs/KONTO.md` avsnitt 5 och 11.

Joel (superadmin) skapar organisationen "Floden" med sig själv som ägare och bjuder in Samuel som organisationsadmin. Ett kommando per rad, läs svaret mellan varje. `<epost>` är Joels egen inloggningsadress på första raden och Samuels Google-adress på sista; `<konto-id>` och `<org-id>` skrivs av raderna före.

```bash
docker compose -f docker-compose.prod.yml exec floden python -m konto.admin konto-id <epost>
docker compose -f docker-compose.prod.yml exec floden python -m konto.admin kontostatus <konto-id>
docker compose -f docker-compose.prod.yml exec floden python -m konto.admin skapa-organisation "Floden" --agare <konto-id>
docker compose -f docker-compose.prod.yml exec floden python -m konto.admin bjud-in-organisation <org-id> <epost> organisationsadmin
```

- Rad 1 skriver Joels konto-id (inget konto: logga in en gång med Google). Rad 2 ska skriva `superadmin=ja ...`; annars `... ge-superadmin <konto-id>` först.
- Rad 3 skriver organisationens id. Rad 4 skriver inbjudans id. Ingen e-post skickas: säg till Samuel att logga in på https://floden.berring.se med just den adressen. Därefter kan Joel eller Samuel hantera fler personer på sidan **Administration** (Samuel kan bara bjuda in medlem och ledare; ägare och organisationsadmin utses av Joel).
- Samuel ser ett projekt först när det är delat: projektets utredare eller skaparen (Joel, om han skapade det) kryssar i "Synligt för organisationen Floden" på sidan **Administration**. Före dess kan han bara administrera projektets medlemmar.
- Projekt som ska höra till organisationen skapas med `floden projekt skapa ... --konto <konto-id> --organisation <org-id>` (se nedan). Redan skapade projekt i en annan organisation ändras inte.
- Databasen migreras av sig själv till schemaversion 5 vid nästa start (befintliga roller gäller som förut). Ta en kopia av `data/konto/konto.sqlite` före uppdateringen.

## Nytt projekt och rapport i webben (K48)

Inget nytt kommando och ingen ny inställning: webbens "Nytt projekt" och "Skapa rapport" använder samma mappar som kommandona. Servern måste ha en mappad geografi (`floden geografi mappa ...`, se nedan) för att listan i "Nytt projekt" ska ha något att visa; geografierna läses ur `data/lokal/geo/` (förval, `floden geografi mappa`; projekten ligger i `data/lokal/projekt/`, kontoregistret i `data/konto/konto.sqlite`). Ett projekt som skapas i webben får sin mapp i `data/lokal/projekt/<namn-som-slug>/` (samma som `floden projekt skapa`) och en rad i kontoregistret med skaparen som utredare. Den som får skapa är superadmin, organisationsadmin och ägare (`docs/KONTO.md`). En ritad polygon sparas i `projekt.json` (`avgransning_polygon_3011`, additivt); projekt utan fältet beter sig som förut. Ingen migrering behövs.

Rapportjobb sparas atomiskt som `<rapportmapp>/jobb/j-<12 hex>.json` bredvid rapporterna (en liten fil per jobb, utan personuppgifter) och körs ett i taget i serverprocessen med trådlåst statusläsning (`RapportJobbTjanst.stang()` stänger exekutorn rent vid avstängning). Startas servern om medan ett jobb pågår blir jobbet `fel` ("avbröts när servern stoppades"); starta det igen i webben. Steg 3 i webben stöder nu skyfall, dagsljus/sol, ekologi (EK-01–EK-15), luft (LU-01–LU-15 med extern CSV + explicit bakgrundshalt → `luft.mkn`) samt rapporter på enbart *läget idag* (utan 409). Ingen backup behövs för jobbfilerna, men de ligger med rapporterna i den vanliga lagringen.

Steg 2 i webben (Karta & analys: nuläge, rita förslag, spara, planera, köra, sektion och analyser) gäller även projekt i en geografi: `/api/kartverktyg/<projekt-id>/...` och `/api/analys/*` läser projektets
`fragor/skyfall.toml` (med IDF), `dagsljus.toml` (inkl. `dagsljus.svf_mark` och höstdagjämning), `ekologi.toml`, `luft.toml` och geografins lager (som projektet är låst till via manifestets sha256; ändras geografin svarar steg 2
409 tills projektet skapas på nytt). Ingen ny inställning. Ritade förslag och K9 ligger under `kartverktygsmapp` (`<mapp>/<projekt-id>/scenarier` och
`k9`), de ritade frågorna i projektets `fragor/`. MCP lämnar inte ut ett projekt med `oppen = false` i `oppenhet.toml` (Stockholm), se `docs/MCP.md`.

## Göteborg: geografin `goteborg-test` och ett provprojekt (etapp 3, S5)

Geografi först (`docs/ARKITEKTUR-DRIFT.md` 0b): området mappas en gång som en **geografi** (kärna Haga 500 x 500 m + buffert,
kontrakt K46), sedan skapas projekt i den. Kommunen är konfigurerad i `data/kommuner/goteborg.toml`, inget är kodat.
Allt körs i containern, ett kommando per rad (kör dem ett i taget och läs svaret mellan varje).

**Källor (öppna filpaket, ingen nyckel krävs för Göteborgs egna data)**

Göteborgs WFS är avstängd ("Service WFS is disabled"), så kommunfilen använder stadens öppna filpaket (CC0, EPSG:3007, RH 2000):

- Byggnader: baskartan, lagret TAK (takkonturer): `https://opengeodata.goteborg.se/downloads/baskarta/baskarta_dwg_v2.zip` (DWG, 3D, uppdateras dagligen).
- Höjd: höjdmodell 2022 (GeoTIFF, Float32, 0,5 m, plattor om 1 x 1 km i paket om 10 x 10 km, bara mark). Paketens adresser är **inte verifierade**: se steg 1.
- Paketen hämtas en gång till `data/lokal/geo/_filcache/<sha256>/` och klipps till geografins område. `geo/<id>/v1` sparar den klippta höjden (`radata/hojd/hojdmodell_klippt.tif`), takkonturerna (`radata/kommun/byggnader.gpkg`) och paketens sha256 (`radata/filpaket/kallor.json`).
- **Byggnadshöjd:** baskartans lager har inget höjdattribut. Höjden är takkonturens z (RH 2000, medel av hörnen) minus markhöjden ur höjdmodellen. Konturer utan z (2D) får standardhöjd och en varning; höjdmodellen är en markmodell och ger ingen takhöjd. Utan en kontur för ett hus finns inget hus.
- **Vattenytor (kanaler, sjöar) och NaN-diagnos:** höjdmodellen har bottnen i kanalerna (Rosenlundskanalen ned till -7 m), vilket skyfallet fyller som en grop. `[filpaket.baskarta.vatten]` läser baskartans strandlinjer över samtliga angivna baskartepaket (`hydrografi_l`, `typ` Strandlinje, z = vattenytans nivå). `vattenytor_for_rutor` sätter 4-sammanhängande kandidatceller (även skarvfritt över rutgränser och överlapp) till vattenytans gemensamma globala RH 2000-mediannivå med markslag vatten (8); sänkor på land som inte når en strandlinje rörs inte. Höjdmodellens luckor klassificeras vektoriserat så att inget fylls blint över vatten eller utanför plattgräns, och rutor över tröskeln 20 % NaN flaggas i manifestet. K1-markmodellen har plan vattenyta (2D-lösaren `vatten.2d` stöder valfritt utlopps-/nivårandvillkor via `vattenniva_rh2000_m`). Mappningen varnar "N m² vattenyta ur strandlinjer, nivå X-Y m RH 2000" och `forberakningar.vattenytor` i manifestet har siffrorna; strandlinjerna ligger i `radata/kommun/strandlinjer.gpkg` och används även när projektets skyfallsruta byggs. **Ändrade vattenregler kräver en ny geografiversion** (`--version v2`) och nya projekt i den; befintliga projekt behåller sin markmodell.
- DWG kräver LibreDWG:s `dwgread` (`FLODEN_DWGREAD`; byggs in i avbildningen, LibreDWG 0.13.3, GPL v3). Finns en GeoPackage- eller Shapefile-variant i paketet läses den i stället (inget dwgread behövs); en dwgread-JSON i ZIP-filen läses också.
- Lantmäteriets laser är bara **reserv** för höjden (`[hojd] reserv_lantmateriet`): om höjdmodellen inte går att hämta och kontot har en nyckel. Då varnar manifestet. Göteborgs förval för byggnader är oförändrat (baskartans tak); Lantmäteriets Byggnad Nedladdning, vektor (avgiftsfri) kan väljas med `--byggnader-kalla lantmateriet` och kräver då en Lantmäteri-nyckel även om höjden kommer ur kommunens fil.
- Använder du Lantmäteri-nyckeln: på sidan Nycklar är *Geotorgets användarnamn och lösenord (privatperson)* förvalt (`basic`); *API-portalens nyckel och hemlighet* är `oauth2`. Sidan visar tabellen över produkter att beställa på Geotorget (`data/lantmateriet/produkter.toml`) och att en beställning kan ta dagar innan den är aktiv (alla produkter och avgifter: `docs/GEOTORGET.md`). Svarar Lantmäteriet 401/403 nämner felet vilken produkt det gäller. Produkten för höjd är STAC Höjd, Laserdata Nedladdning, skog (gratis). Ortofoto Nedladdning är gratis och får användas, men är avstängd som förval för Göteborg (`produkter = ["laser"]`).

**Före första körningen**

- Kontot som blir utredare i projektet ska vara medlem i en organisation (steg 2 och 3 nedan om det saknas). Superadmin-kontot behöver ingen Lantmäteri-nyckel för Göteborg, men en nyckel (Sätt att logga in: Geotorgets användarnamn och lösenord) ger reserven.

```bash
docker compose -f docker-compose.prod.yml exec floden python -m konto.admin konto-id <superadmin-epost>
docker compose -f docker-compose.prod.yml exec floden python -m konto.admin skapa-organisation "Göteborgs Stad"
docker compose -f docker-compose.prod.yml exec floden python -m konto.admin gor-organisationsadmin <konto-id> <organisations-id>
```

(Första raden skriver konto-id. Andra raden skriver organisations-id; hoppa över de två sista om kontot redan är medlem.)

**1. Höjdmodellens paket** (adresserna är inte verifierade; kommunfilen försöker läsa `.zip`-länkar på `https://opengeodata.goteborg.se/files/hojdmodell/2022/hojdmodell_2022.html`, en gissning)

Hämta adresserna på `http://www.goteborg.se/psidata` (Höjdmodell 2022). Ange sedan paketen som täcker Haga (E 147400-147900, N 6397500-6398000 i EPSG:3007) i nästa steg med `--hojdmodell-url`, eller lägg dem i `[filpaket.hojdmodell] urlar` i `data/kommuner/goteborg.toml`. Har du hämtat en ZIP för hand: `--hojdmodell-fil <sökväg>`. WFS-lagerlistan (`floden projekt kommun-lager goteborg`) fungerar bara om WFS-tjänsten är på; den är valfri.

**2. Mappa geografin** (bara superadmin; hämtar höjdmodell och baskarta, tar minuter vid första körningen)

```bash
docker compose -f docker-compose.prod.yml exec floden floden geografi mappa goteborg-test --konto <superadmin-konto-id> --hojdmodell-url <adress-till-ett-paket>
```

Utskriften visar vilka paket som hämtades (storlek, sha256), buffert (dagsljus 686 m vid 60 m och 5 grader, och tillrinningens krav), terrängens höjdspann och lägsta
punkt i kärnan, och skalfelet. Kan köras om: en version som finns lämnas orörd (`--version v2` för en ny mappning), och paketen hämtas inte om.
Resultatet ligger i `data/lokal/geo/goteborg-test/v1/manifest.json` och `data/lokal/geo/_lager/<sha256>/`.

```bash
docker compose -f docker-compose.prod.yml exec floden floden geografi visa goteborg-test@v1
```

Visar manifestet och kontrollerar sha256 för varje fil.

**3. Skapa ett projekt i geografin** (avgränsning i meter, EPSG:3011: `xmin,ymin,xmax,ymax`; här 300 x 300 m i mitten av Haga)

```bash
docker compose -f docker-compose.prod.yml exec floden floden projekt skapa --geografi goteborg-test@v1 --avgransning=-209984,6413653,-209684,6413953 --namn "Haga prov" --konto <konto-id>
```

Projektet får id `haga-prov` i `data/lokal/projekt/haga-prov/`, låst till `goteborg-test@v1`, och kontot blir utredare. En
avgränsning som sticker utanför kärnan ger en varning, inte ett fel; utanför geografins yttre gräns (ingen data) är ett fel.

**4. Lägg till ett hus som scenario och se diffen mot nuläget** (centrum i EPSG:3011, höjd över mark i meter)

```bash
docker compose -f docker-compose.prod.yml exec floden floden projekt scenario-hus haga-prov --namn "Nytt hus" --centrum=-209834,6413830 --bredd 20 --djup 12 --hojd 24 --status forslag
```

`--status planerat` märker scenariot som planerat läge (förberett i datamodellen, räknas inte som bas än).

**5. Kör skyfall och dagsljus för nuläget och scenariot**

```bash
docker compose -f docker-compose.prod.yml exec floden floden projekt kor haga-prov
```

Körningarna syns i webben under projektet (frågorna `skyfall` och `dagsljus`), för kontot som utredare.

**Felmeddelanden** skrivs som en rad utan stackspår. Slutkod 3: Lantmäteri-nyckel saknas eller nekas (lägg in den på sidan
Nycklar). Slutkod 4: inte superadmin, konto eller organisation saknas, fel i kommunfilen eller geografin saknas. Slutkod 2:
en källa svarar inte (Lantmäteriet eller Göteborgs WFS), eller svarar med något annat än väntat (fel koordinater, tomt svar,
avkortad lista). `--felsok` skriver stackspår vid oväntade fel.

**Öppenhet.** Lantmäteriets och Göteborgs villkor för AI-visning är inte kontrollerade av Floden: rådata är alltid stängd för
MCP, och det härledda (markmodell, resultat) är stängt tills geografin mappats om med `--villkor-kontrollerade` (en ny version,
`--version v2`). Licenserna står i `oppenhet.toml` bredvid datat. Inga nycklar eller personuppgifter skrivs i utskrift eller
loggar; kommunens adressfält och liknande sparas inte.

**Oprövat.** Hela kedjan är provad bara mot en falsk Lantmäteriserver och syntetiska svar (utvecklingsmiljön når bara GitHub).
Formatet på Göteborgs WFS (lagernamn, attribut, GeoJSON och axelordning) är antaget, och Lantmäteriets verkliga filer har inte
körts genom bygget. Första körningen på servern är därför också provet.

## Stockholm: geografin `stockholm-test` (byggnader ur Stockholms 3D-baskarta, inte öppna data)

Joels beslut 2026-11-24 (`docs/BESLUT.md`): delar av Stockholms 3D-baskarta (DWG) får användas i projekt och ligga på Flodens server, men
baskartan är **inte öppna data**. Därför ligger filen **bara** i serverns lokala datamapp, aldrig i git, loggar, `STATUS.md` eller PR-texter,
och allt som härleds direkt ur den är **stängt** för MCP och extern AI. Kommunfilen är `data/kommuner/stockholm.toml` (EPSG:3011, höjd ur
Lantmäteriets laser, byggnader `kalla = "lokal_fil"`). Geografin `stockholm-test` är ett **provområde** (500 x 500 m kring Mariatorget,
Södermalm), inget planområde.

**Lägg filen på servern** (på värden; `./data/lokal` i `docker-compose.prod.yml` är `/app/data/lokal` i containern). Använd `scp` eller liknande
från din dator, och checka aldrig in den:

```bash
sudo mkdir -p /srv/floden/data/lokal/stockholm && sudo chown 1000:1000 /srv/floden/data/lokal/stockholm
scp <baskartefilen> <server>:/srv/floden/data/lokal/stockholm/baskarta.zip
```

Filen kan vara en ZIP (med DWG eller dwgread-JSON), en DWG eller en dwgread-JSON, och flera filer (kartblad) kan anges. DWG kräver `dwgread`
(finns i avbildningen, `FLODEN_DWGREAD`). Namnet ovan är ett exempel: ge filen vilket namn du vill, det skrivs aldrig i utskrift eller manifest.

**Före första körningen:** superadmin-kontot ska ha en Lantmäteri-nyckel på sidan Nycklar (STAC Höjd, Laserdata Nedladdning, skog, gratis; Sätt att logga in =
Geotorgets användarnamn och lösenord, se Göteborg ovan). Stockholm har ingen reserv: utan nyckel går mappningen inte.

**Mappa geografin** (bara superadmin; tar några minuter):

```bash
docker compose -f docker-compose.prod.yml exec floden floden geografi mappa stockholm-test --konto <superadmin-konto-id> --baskarta-fil /app/data/lokal/stockholm/baskarta.zip
```

`--baskarta-fil` kan anges flera gånger. Utskriften nämner bara antal byggnader och att höjden är okontrollerad, aldrig filnamn eller lagernamn.
Kontrollera sedan, och visa inte utskriften utanför servern:

```bash
docker compose -f docker-compose.prod.yml exec floden floden geografi visa stockholm-test@v1
docker compose -f docker-compose.prod.yml exec floden floden projekt skapa --geografi stockholm-test@v1 --avgransning=153550,6577900,153750,6578100 --namn "Stockholm prov" --konto <konto-id>
```

**Stängt, alltid.** Geografins version, lagren `radata` och `k1_rutnat` och projekten i den får `oppenhet.toml` med `oppen = false` och licens `intern`;
`--villkor-kontrollerade` öppnar dem **inte** (kommandot säger det). Manifestet har `kallor.byggnader.stangd = true` och `oppen_for_mcp = false`.
MCP-spärren (`floden_mcp.oppenhet`, `docs/MCP.md`) nekar därmed sökvägarna (testat) och körningar vars indata ligger under dem (regeln i K38). Resultat och rapporter ur ett Stockholmsprojekt
är alltså inte `oppet` och går inte att hämta via MCP eller skicka till en AI-tjänst.

**Vad som är okontrollerat** (står också som varning i manifestet):

- Byggnadshöjd (`[byggnader.lokal] hojd_fran`): förval `takkontur_z` = z (taknivå) på byggnadens linje, medel av hörnen, minus markhöjden ur lasern. Det är
  **okontrollerat** att z är RH 2000 (annars `z_tillagg_m`), att z är takets och inte fotens höjd, och att byggnadens linje har z för alla hus. Hus utan giltig z
  skattas ur Lantmäteriets laser (oklassade punkter) eller får standardhöjd, med en varning som anger antalet. `hojd_fran = "laser"` hoppar över baskartans z.
- Lagertolkningen är profilen `data/lagerprofiler/stockholm_baskarta.toml`, som är "att bekräfta mot full lagerlista": byggnadens yta ger huset, byggnadens linje ger höjden.
  Hittas inga byggnader säger felet det utan att nämna lagernamn; bryt då mot profilen eller ange `lager_monster` i `[byggnader.lokal]` (serverns egen kopia av kommunfilen).
- Filens koordinatsystem antas vara EPSG:3011 (`[byggnader.lokal] epsg`). Terrängen i provområdet är inte kontrollerad; manifestet har höjdspann och lägsta punkt.
- Filen läses helt in i minnet som objekt innan den klipps: en mycket stor DWG kan ta minuter och mycket minne. Ange i så fall bara det kartblad som täcker området.

## Planera nya geografier (S7, `floden geografi planera`)

Inför större geografier (t.ex. S7 Hägersten-Älvsjö med Skärholmen) delar `floden geografi planera` (`src/geografi/planera.py`, `src/kommuner/cli.py`) upp en avgränsning (`.geojson`, `.json`, `.gpkg` eller bbox `xmin,ymin,xmax,ymax`) i standardiserade 500 × 500 m-rutor (+ 25 m överlapp) i SWEREF 99 18 00 (EPSG:3011) och redovisar kärnrutor, buffertrutor samt källbelagda resursuppskattningar.

```bash
# Exempel: planera en stadsdel i Stockholm (läser enbart avgränsningen och data/kommuner/stockholm.toml)
docker compose -f docker-compose.prod.yml exec floden \
  floden geografi planera stockholm --avgransning <avgransning.geojson> --upplosning-m 0.5 --arbetare 1

# Maskinläsbar JSON (inkl. fältet "uppskattning": true och källhänvisningar per antagande)
docker compose -f docker-compose.prod.yml exec floden \
  floden geografi planera goteborg --avgransning=-210200,6413500,-209400,6414300 --avgransning-epsg 3011 --json
```

- **Uppskattningar, inte servermätning:** alla tid-, RAM- och diskvärden är uttryckligt märkta `uppskattning = True` och skalas från repots dokumenterade baslinjer (`STATUS.md` #114/#120/#123, `docs/benchmark/2026-11-23-container.json` och `docs/ARKITEKTUR-DRIFT.md:263-288`). De ersätts av den skarpa mätningen i **S6**.
- **Valfria flaggor:** `--avgransning-epsg` (t.ex. `3011`, `3006`, `4326`), `--upplosning-m` (standard ur kommunfilen, annars `0.5`), `--buffert-m` (standard: dagsljusets påverkansradie och kommunens kontext), `--rutstorlek-m` (`500.0`), `--overlapp-m` (`25.0`), `--arbetare` (`1`), `--kommunfil`, `--json`.
- **Dataskydd (K38):** verktyget läser **aldrig** stängda baskartor eller lokala geodata utan enbart avgränsningen och kommunfilen. Kommunens dataklass redovisas alltid med tydlig K38-notis: för `stockholm` (`stangd`) är moln-batch, öppen S3 och extern AI inte tillåtna; för `goteborg` (`oppen`) tillåts öppen S3-lagring och batch.

## Uppdatera

```bash
docker compose -f docker-compose.prod.yml pull && docker compose -f docker-compose.prod.yml up -d
```

`FLODEN_TAG` i `.env` låser en version (en commit-sha).

### Kontrollerad automatisk uppdatering (systemd pull-timer)

I stället för manuell `pull` + `up -d` efter varje sammanslagning till `main` kan servern köra en kontrollerad systemd-timer som var tredje minut kontrollerar om en ny grön avbildning finns på `ghcr.io/joelberring/floden:${FLODEN_TAG:-main}`:

- **Skript:** `deploy/floden-auto-uppdatera.sh` (exklusivt `flock -n`-lås, noll hårdkodade hemligheter, stöder `--torrkor`).
- **Systemd-enheter:** `deploy/floden-auto-uppdatera.service` (`Type=oneshot`, `WorkingDirectory=/srv/floden`, `EnvironmentFile=-/srv/floden/.env`) och `deploy/floden-auto-uppdatera.timer` (`OnBootSec=2min`, `OnUnitActiveSec=3min`, `RandomizedDelaySec=15s`, `Persistent=false`).

**Installation på servern (`/srv/floden`):**

```bash
cd /srv/floden
mkdir -p deploy
curl -fsSL -o deploy/floden-auto-uppdatera.sh https://raw.githubusercontent.com/joelberring/floden/main/deploy/floden-auto-uppdatera.sh
curl -fsSL -o deploy/floden-auto-uppdatera.service https://raw.githubusercontent.com/joelberring/floden/main/deploy/floden-auto-uppdatera.service
curl -fsSL -o deploy/floden-auto-uppdatera.timer https://raw.githubusercontent.com/joelberring/floden/main/deploy/floden-auto-uppdatera.timer
chmod +x deploy/floden-auto-uppdatera.sh

# Provkör säkert utan backup eller omstart
/srv/floden/deploy/floden-auto-uppdatera.sh --torrkor

# Installera och aktivera timern
sudo cp /srv/floden/deploy/floden-auto-uppdatera.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now floden-auto-uppdatera.timer
systemctl list-timers 'floden-*'
```

**Så fungerar uppgradering och automatisk återställning (rollback):**

1. **Väntar in körningar före omstart (K2, åtgärdsplan 1.5):** vid ny avbildning läser skriptet kön ur `/api/halsa` (`ko.pagaende`, `ko.koade`) inifrån containern och startar inte om förrän båda är `0`. Det väntar högst `FLODEN_VANTA_KORNINGAR_MAX_S` sekunder (förval `900`, `0` = vänta inte) och läser kön var `FLODEN_VANTA_KORNINGAR_INTERVALL_S` sekund (förval `10`). Under väntan loggas `Väntar på körningar före omstart: N pågående, M köade …` en gång i minuten. Är kön inte tom när tiden är slut loggas `VARNING: Ger upp väntan …` och uppdateringen görs ändå, så att en ständigt upptagen server inte skjuter upp uppdateringar för alltid; de körningar som då avbryts blir `fel` ("avbröts när servern stoppades"). Svarar inte `/api/halsa` loggas `Kunde inte läsa kön …` och uppdateringen fortsätter. Kön visar synkrona analysanrop (ekologi, GYF, UTCI, buller, `intervall`, `svf-intervall`) sedan åtgärdsplan 2.1, men inte rapportjobb; de kan fortfarande avbrytas. Servicen har `TimeoutStartSec=1500` så att systemd inte stoppar skriptet under väntan. En körande avbildning äldre än den här ändringen som saknar fältet `ko` i hälsosvaret ger 0 pågående och 0 köade, och då väntar timern inte.
2. **Lås och ingen onödig omstart:** skriptet tar ett icke-blockerande lås med `flock -n` (`FLODEN_LASFIL`, förval `/tmp/floden-auto-uppdatera.lock`) så överlappande körningar avslutar rent med slutkod `0`. Körande containers avbildnings-ID och digest jämförs mot `ghcr.io/joelberring/floden:${FLODEN_TAG:-main}` efter `docker compose pull -q floden`; är avbildningen oförändrad sker ingen omstart.
3. **Obligatorisk backup före uppgradering:** vid ny avbildning körs först en online-säker SQLite-backup (`docker compose -f docker-compose.prod.yml exec -T floden floden konto backup --ut data/lokal/backup/konto --behall-antal 48 --behall-dagar 14`, samt `--s3 --s3-prefix backup/konto` när `FLODEN_S3_TYP=s3` är satt i `.env`). Om backupen misslyckas, eller inte blir klar inom `FLODEN_BACKUP_TIMEOUT_S` sekunder (förval `300`), avbryts driftsättningen helt — `floden` startas aldrig om utan färsk backup.
4. **Återställningsankare och isolerad omstart:** föregående körande avbildnings-ID taggas lokalt som `floden-rollback:senaste`, varefter enbart tjänsten `floden` startas om (`docker compose -f docker-compose.prod.yml up -d --no-deps floden`; Caddy förblir orörd).
5. **Hälsokontroll inifrån containern och automatisk rollback:** eftersom `floden` inte exponerar port 8765 på värden pollas `http://127.0.0.1:8765/api/halsa` (`FLODEN_HALSA_URL`) inifrån containern i upp till `FLODEN_HALSA_TIMEOUT_S` sekunder (förval `30`). Om svaret inte ger `"status": "ok"` inom tidsgränsen återtaggar skriptet automatiskt `floden-rollback:senaste` tillbaka till målavbildningen, startar om `floden` på föregående version, verifierar återställd hälsa, loggar tydligt fel till `stderr`/`journalctl` och avslutar med slutkod skild från `0`.
6. **Automatisk rensning av otaggade Docker-avbildningar (A16):** först *efter* att steg 5 verifierat en frisk ny avbildning kör skriptet `docker image prune -f` (utan `-a`). Det rensar enbart otaggade dangling-avbildningar (ca `1,2 GB` per tidigare driftsättning) och rör aldrig `floden-rollback:senaste` eller aktiv container. Ett eventuellt prune-fel loggas bara som varning och rullar aldrig tillbaka en redan frisk driftsättning.

Konfigurerbara miljövariabler i `.env`: `FLODEN_COMPOSE_FIL`, `FLODEN_IMAGE`, `FLODEN_TAG`, `FLODEN_HALSA_URL`, `FLODEN_HALSA_TIMEOUT_S`, `FLODEN_LASFIL`, `FLODEN_S3_TYP`, `FLODEN_VANTA_KORNINGAR_MAX_S`, `FLODEN_VANTA_KORNINGAR_INTERVALL_S` och `FLODEN_BACKUP_TIMEOUT_S`. Loggar läses med:

```bash
journalctl -u floden-auto-uppdatera.service -n 50 --no-pager
```

**Installera ändringen från åtgärdsplan 1.5 (väntan på körningar) på en server som redan har timern.** Skriptet och servicen måste bytas tillsammans: det nya skriptet kan vänta i 15 minuter och den gamla servicen stoppar det efter 5. Timern är oförändrad. Kör på servern, ett kommando per rad:

```bash
cd /srv/floden
curl -fsSL -o deploy/floden-auto-uppdatera.sh https://raw.githubusercontent.com/joelberring/floden/main/deploy/floden-auto-uppdatera.sh
curl -fsSL -o deploy/floden-auto-uppdatera.service https://raw.githubusercontent.com/joelberring/floden/main/deploy/floden-auto-uppdatera.service
chmod +x deploy/floden-auto-uppdatera.sh
sudo cp /srv/floden/deploy/floden-auto-uppdatera.service /etc/systemd/system/
sudo systemctl daemon-reload
/srv/floden/deploy/floden-auto-uppdatera.sh --torrkor
systemctl show floden-auto-uppdatera.service -p TimeoutStartUSec
```

Torrkörningen ska skriva `[torrkörning] Skulle först vänta tills inga körningar pågår …` om en ny avbildning finns (annars `Ingen ny avbildning`), och sista raden ska visa `TimeoutStartUSec=25min`. Barnprocessens föräldervakt och de nya feltexterna följer med avbildningen och kräver inget kommando.

**Stäng av automatisk uppdatering med ett kommando:**

```bash
sudo systemctl disable --now floden-auto-uppdatera.timer
```

Vill du behålla timern aktiv men frysa en viss version sätter du `FLODEN_TAG=<commit-sha>` i `/srv/floden/.env`.

### Växla MCP-utvecklingsläge (`FLODEN_MCP_UTVECKLINGSLAGE`) och begränsade agent-token (`omfang`, A14)

Superadmin-utvecklingsläget på `/mcp` (`utv_*`-verktyg, se `docs/MCP.md`) är **avstängt som förval** (`FLODEN_MCP_UTVECKLINGSLAGE=0`) och skyddas av ett **trippellås**:

1. Miljövariabeln `FLODEN_MCP_UTVECKLINGSLAGE=1` är satt på servern.
2. Inloggat konto är superadmin (`Register.ar_superadmin(konto_id)`).
3. Anropets MCP-token har uttryckligen **`omfang = "superadmin"`**.

Varje personlig MCP-token bär ett omfång (`lasare` | `utredare` | `superadmin`, kontodatabas schemaversion 9):

- **`lasare`:** får endast köra läsande MCP-verktyg; alla skrivverktyg (`SKRIVVERKTYG`, `projekt_skapa`) och alla `utv_*`-verktyg nekas med `403` även om kontot har högre roll.
- **`utredare` (säkert förval för alla nyutfärdade tokens):** får köra normala projekt- och rapportverktyg enligt kontots projektroller, men får alltid hård `403` på samtliga `utv_*`-verktyg (inkl. `utv_projekt_radera`, `utv_lagring_stada`, `utv_disk_stada`, `utv_projekt_roll_satt`), även om token ägs av ett superadmin-konto. Samma `utredare`-begränsning gäller OAuth-anslutningar (t.ex. Claude-appen).
- **`superadmin`:** kan endast skapas av superadmin-konton och krävs för `utv_*` när utvecklingsläget är på. Befintliga tokens skapade före schemaversion 9 migreras idempotent till `superadmin` endast för konton med `superadmin = 1` (övriga kontons äldre tokens får `utredare`) så pågående driftsinloggning inte bryts vid uppgradering och roteras manuellt till en begränsad agent-token (`--omfang utredare`).

```bash
# Skapa begränsad agent-token (förval --omfang utredare; token visas en gång)
docker compose -f docker-compose.prod.yml exec floden \
  floden konto mcp-token skapa --konto <konto-id> --namn "Agent" --omfang utredare

# Skapa läs-token (nekar skrivverktyg och utv_*)
docker compose -f docker-compose.prod.yml exec floden \
  floden konto mcp-token skapa --konto <konto-id> --namn "Granskare" --omfang lasare

# Lista aktiva tokens med omfång (0 hemligheter, 0 PII)
docker compose -f docker-compose.prod.yml exec floden floden konto mcp-token lista

# Återkalla en token direkt
docker compose -f docker-compose.prod.yml exec floden \
  floden konto mcp-token aterkalla --konto <konto-id> <token-id>
```

För att slå på eller av utvecklingsläget på servern, ändra raden i `/srv/floden/.env` och starta om enbart `floden`:

```bash
# Slå på utvecklingsläget (kräver trippellås: flagga=1 + superadmin-konto + token omfang=superadmin):
#   FLODEN_MCP_UTVECKLINGSLAGE=1   i /srv/floden/.env
docker compose -f docker-compose.prod.yml up -d --no-deps floden

# Slå av utvecklingsläget igen (rekommenderad standard för normal drift):
#   FLODEN_MCP_UTVECKLINGSLAGE=0   i /srv/floden/.env (eller ta bort raden)
docker compose -f docker-compose.prod.yml up -d --no-deps floden
```

Aktivt läge syns i `GET /api/halsa` (`"mcp_utvecklingslage": true/false`). Hemligheter, API-nycklar, personuppgifter och stängda data (K38) är alltid spärrade även när läget är på.

## Prova lokalt

```bash
docker compose -f docker-compose.prod.yml build
FLODEN_DOMAIN=localhost FLODEN_TILLAT_UTAN_INLOGGNING=1 docker compose -f docker-compose.prod.yml up
# https://localhost (Caddys lokala certifikat)
```

## Röktest (`tools/roktest.py`, CI-jobbet `roktest`)

Startar servern som `deploy/start.sh` (demovärlden vid behov, sedan `floden webb --ingen-bygg --server asgi
--host 0.0.0.0 --konfig config.toml`) med förvalen ur `docker-compose.prod.yml` (tjänsten `floden`; enda
tillägget är `FLODEN_TILLAT_UTAN_INLOGGNING=1`) och kör demokvarteret via HTTP: läget idag, ritat förslag med
alla solinställningar, rapporter med Word och PDF, och två samtidiga ekologianrop. Varje steg skrivs som
GODKÄNT, UNDERKÄNT eller FÖRVÄNTAT FEL (kända fynd i `FORVANTADE_FEL`, t.ex. T1, T6 och T6b, var och en med sin exakta felbild; faller ett känt
fel på annat sätt blir steget UNDERKÄNT), med tid och
toppminne (servern med barnprocesser). Felkod 1 bara vid oväntat fel; ett känt fel som börjar gå igenom ger
en varning så att listan krymps. Behållarens `mem_limit` (3g) tillämpas inte utanför Docker.

```bash
PYTHONPATH=src python tools/roktest.py --json roktest.json           # egen server, alla steg
python tools/roktest.py --bas-url https://floden.berring.se \
  --huvud "Cookie: <sessionskaka>"                                    # efter deploy: bara läsande steg
```

Mot `--bas-url` körs skrivande steg (beräkningar, förslag, rapporter) bara med `--tillat-korningar`; med
inloggning på krävs då också CSRF-huvudet (`docs/KONTO.md`).

## Lagring, cachestädning och backup (S4)

Koden och systemd-enheterna för S4 finns på `main`, medan skarp driftsättning av Hetzner Object Storage-bucket och timers på `floden.berring.se` görs av Joel. Bara `data/konto/konto.sqlite` går inte att räkna om (beslut 2026-11-22).

### Hetzner Object Storage (S3, region `nbg1`) och lokal LRU-cache

Objektlagringen för `floden.berring.se` ligger hos **Hetzner Object Storage i region `nbg1`** (Nürnberg, endpoint `https://nbg1.your-objectstorage.com`, bucket `floden` — tidigare driftanteckningar som angav `hel1` är inaktuella). Den konfigureras i `config.local.toml` (`[lagring]` och `[lagring.lokal_cache]`, se `deploy/config.local.toml.example` och `docs/ARKITEKTUR-DRIFT.md` avsnitt 4b) samt med miljövariabler i `.env` som `docker-compose.prod.yml` skickar in i containern:

- `FLODEN_S3_TYP` (`s3` eller `lokal`), `FLODEN_S3_ENDPOINT` (`https://nbg1.your-objectstorage.com`), `FLODEN_S3_BUCKET`, `FLODEN_S3_REGION` (`nbg1`), `FLODEN_S3_ACCESS_KEY`, `FLODEN_S3_SECRET_KEY`, `FLODEN_S3_PREFIX`
- `FLODEN_LOKAL_CACHE_MAPP` (t.ex. `data/cache/s3_lru`), `FLODEN_LOKAL_CACHE_MAX_GB` (t.ex. `10.0`)

Använd webbserverns läs-/projektnyckel i `.env` (aldrig batch-skrivnyckeln) och separera alltid öppen grunddata (`floden-oppen-eu`) från icke-öppen stadsdata. Tre-lagers rensning:

1. **Lager 1:** tillfälliga rådatakataloger i batchkörning rensas direkt i `finally` (`floden forberakna` med `--lagring s3`, `--max-arbetare`).
2. **Lager 2:** S3-livscykelregler (`tmp/radata/` 2 d, `tmp/skiss/` 14 d, ofullständiga multiparts 1 d) installeras med `docker compose -f docker-compose.prod.yml exec floden floden lagring installera-livscykel`.
3. **Lager 3:** lokal LRU-cache städas dagligen kl. 03:00 av `deploy/floden-cache-stada.service` (`WorkingDirectory=/srv/floden`, kör `docker compose -f docker-compose.prod.yml exec -T floden floden lagring stada --alla`) och `deploy/floden-cache-stada.timer` (provkör med `--torrkor`).

### Online SQLite-backup och driftskontroll av kontodatabasen (`floden konto`)

Kontodatabasen (`data/konto/konto.sqlite`, WAL-läge) säkerhetskopieras och verifieras med kommandogruppen `floden konto` (`src/konto/backup.py`, `src/konto/cli.py`):

```bash
# Skapa online-säker kopia, kör integrity_check + foreign_key_check, skriv SHA-256-manifest och rotera
docker compose -f docker-compose.prod.yml exec floden \
  floden konto backup --ut data/lokal/backup/konto --behall-antal 48 --behall-dagar 14 [--s3 --s3-prefix backup/konto] [--json]

# Verifiera en enskild backupfil mot SHA-256-manifest och SQLite-integritet
docker compose -f docker-compose.prod.yml exec floden \
  floden konto verifiera data/lokal/backup/konto/konto-<tidpunkt>.sqlite [--json]

# Automatiskt återläsningsprov från S3 (A15): laddar ned senaste backup till tempkatalog
# (raderas alltid i finally), verifierar SHA-256, PRAGMA integrity_check, foreign_key_check
# samt läsbarhet för tabellerna `konto` och `projekt` (0 PII; slutkod 0 = OK, 2 = fel)
docker compose -f docker-compose.prod.yml exec floden \
  floden konto verifiera-backup --s3 [--s3-prefix backup/konto] [--json]

# Motsvarande återläsningsprov mot lokal backupmapp (utan S3)
docker compose -f docker-compose.prod.yml exec floden \
  floden konto verifiera-backup --mapp data/lokal/backup/konto [--json]

# Kontrollera driftsstatus (konto-DB WAL/integrity, FLODEN_NYCKELHEMLIGHET, S3-konfig; slutkod 0 = OK, 1 = fel)
docker compose -f docker-compose.prod.yml exec floden floden konto halsa [--json]
```

- **Online-säker och deterministisk:** använder `sqlite3.Connection.backup()` (sparad med `DELETE`-journal), verifierar `PRAGMA integrity_check` och `PRAGMA foreign_key_check`, skriver atomiskt ett SHA-256-manifest (`floden-konto-backup/v1`), sätter filrättigheter `0o600`/`0o700` och roterar äldre kopior parvis (`.sqlite` + `.manifest.json`). Med `--s3` laddas backup + manifest upp och verifieras mot konfigurerad objektlagring.
- **0 PII och 0 hemligheter:** manifest och hälsosvar innehåller aldrig e-postadresser, namn, tokens, sessionshashar eller nyckelhemligheter — enbart anonyma tabellradantal, filstorlekar, SHA-256 och statusflaggor. `FLODEN_NYCKELHEMLIGHET` ingår aldrig i backupen utan sparas separat i lösenordshanterare.
- **Timvis systemd-timer:** `deploy/floden-konto-backup.service` (`WorkingDirectory=/srv/floden`, `User=floden`, `UMask=0077`, `EnvironmentFile=-/srv/floden/.env`) och `deploy/floden-konto-backup.timer` (`OnCalendar=hourly`, `RandomizedDelaySec=5m`, `Persistent=true`). Lägg till `--s3` på `ExecStart`-raden när Hetzner Object Storage är aktiverat.

Aktivera båda timers på servern (efter att filerna hämtats till `/srv/floden/deploy/`):

```bash
sudo cp /srv/floden/deploy/floden-cache-stada.{service,timer} /srv/floden/deploy/floden-konto-backup.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now floden-cache-stada.timer floden-konto-backup.timer
systemctl list-timers 'floden-*'
```

## Minneshantering och RAM-plan (CX23 → S5k)

Basservern (Hetzner CX23, 4 GB RAM, varav `FLODEN_MEM_LIMIT=3g` för Floden-containern) kör webbserver, MCP, dagsljus och mindre skyfallskörningar i samma process. En hel mappad kommungeografi med 500 × 500 m-rutor och 686 m dagsljusbuffert (t.ex. `goteborg-test@v4` med 0,5 m höjdmodell) omfattar omkring 20–25 K1-rutor (~20–25 miljoner celler), vilket överskrider 3 GB RAM och utlöser cgroup OOM-kill om hela geografin laddas in i Python-sänkgrafen samtidigt.

Minnesskyddet och uppskalningsplanen bygger på fyra lager:

### Lager 1 — Ruturval med `fokus` (ladda bara berörda rutor)

- **Nya projekt (`src/kommuner/projekt.py`):** `skapa_projekt` sätter `vatten_ruta_3011` till projektets avgränsning med tillrinningsmarginal (`kommun.lantmateriet.kontext_m`, klippt till geografins yttre gräns) och `skriv_fragor` skriver motsvarande `fokus = [...]` i `fragor/skyfall.toml`.
- **Globala lösare i kärnan (`src/karna/korplan.py`):** när `radie is None` (t.ex. `vatten.statisk_fyllning`, `vatten.dynamik`, `vatten.2d`) och `analys.fokus` är angivet filtreras `scen.rutor` till de K1-rutor som har positivt ytöverlapp med `analys.fokus` (`ruta.x_max > x0 and ruta.x_min < x1 and ruta.y_max > y0 and ruta.y_min < y1`), så att projekt vid en rutgräns alltid får med angränsande ruta. Endast när `analys.fokus` saknas används samtliga rutor i scenariot; ett `fokus` som inte träffar någon ruta ger `LosarFel`.
- **Befintliga projekt på servern (`src/webb/kartverktyg.py`):** när en äldre `skyfall.toml` saknar `fokus` läser kartverktyget automatiskt skyfallsfokus ur `projekt.json` (`vatten_ruta_3011` eller `avgransning_3011` med tillrinningsmarginal om `vatten_ruta_3011` tidigare sparats som hela geografin). En typisk projektkörning i `goteborg-test` krymper därmed från 20–25 rutor (~25 M celler) till 1–4 rutor (~1–4 M celler).

### Lager 2 — Fail-fast celltak, cache-cellbudget och separat ämneskörning

- **Konfigurerbart celltak (`FLODEN_MAX_SANKGRAF_CELLER` i `src/karna/inbyggda.py`):** standard är `4 500 000` celler (motsvarar en 2×2-mosaik av 500 m-rutor vid 0,5 m upplösning — säkert under 3 GB RAM på CX23). Tomt eller `0` ger standardvärdet; ogiltigt värde avvisas med `LosarFel` (inga tysta fel). Innan `bygg_sankgraf()` körs (redan mot GeoTIFF-huvudena) kontrolleras cellantalet och en för stor mosaik stoppas med ett tydligt svenskt `LosarFel` i stället för cgroup OOM-kill.
- **Minnesbudget i sänkgrafcachen (`_SANKGRAF_CACHE`):** total cellbudget i RAM är begränsad till `1 500 000` celler (`_SANKGRAF_CACHE_MAX_CELLER`). Enskilda grafer över budgeten cachas inte, äldre poster rensas LRU-vis när summan överstiger taket, och `gc.collect()` körs efter stora flerrutsbyggen (`>= 500 000` celler) när temporära arrayer frigjorts.
- **Separat ämneskörning i webben:** Dagsljus och Skyfall körs oberoende i arbetsflödet så att en dagsljusanalys aldrig startar en tung skyfallskörning i onödan, och ett skyfallsfel (t.ex. över celltaket) slänger inte bort lyckade dagsljusresultat.

### Lager 3 — Konfigurerbart containertak (`FLODEN_MEM_LIMIT`) och kärnoptimering

`docker-compose.prod.yml` läser både containertaket och celltaket ur `.env` så att en serveruppgradering hos Hetzner bara kräver två rader i `.env` + `docker compose -f docker-compose.prod.yml up -d`:

| Hetzner-typ | Total RAM | `FLODEN_MEM_LIMIT` | `FLODEN_MAX_SANKGRAF_CELLER` | Rutor vid 0,5 m (500 m/ruta) |
| --- | --- | --- | --- | --- |
| CX23 (förval) | 4 GB | `3g` | `4500000` (förval) | upp till 2 × 2 (4 rutor) |
| CX33 | 8 GB | `6g` | `9500000` | upp till 3 × 3 (9 rutor) |
| CX43 | 16 GB | `12g` | `17000000` | upp till 4 × 4 (16 rutor) |

```bash
# Exempel i /srv/floden/.env efter uppgradering till CX33 (8 GB):
FLODEN_MEM_LIMIT=6g
FLODEN_MAX_SANKGRAF_CELLER=9500000
```

Nästa steg i beräkningskärnan för att sänka minnesbehovet per cell och isolera fel:
- **Rust-sänkgraf:** flytta sänkgrafbygget från Python-objekt/dictar till en kompakt Rust-kärna (samma mönster som `tvad_karna`) för väsentligt lägre RAM-avtryck och snabbare flerrutsbyggen.
- **Barnprocessisolering:** köra tunga lösarjobb i en avgränsad barnprocess (med eget RLIMIT/minnestak) så att ett enskilt avvikande jobb aldrig kan avsluta webbserverprocessen eller bryta pågående klientanslutningar.

### Lager 4 — S3-förberäkning (`S4`) och elastisk pull-arbetare (`S5k`)

För större kommungeografier, flerrutiga 2D-skyfall och hög samtidig belastning flyttas tunga körningar helt från basservern:
- **Förberäkning till S3 (`S4`):** `floden forberakna` bygger och lagrar kommunvisa baslager i Hetzner Object Storage (se avsnittet *Lagring, cachestädning och backup (S4)* ovan) så att webbservern hämtar färdiga rutor via lokal LRU-cache.
- **Elastisk pull-arbetare (`S5k`):** tunga jobb läggs i jobbkö och hämtas av tillfälliga Hetzner-arbetare (större CPU-/RAM-maskiner eller GPU) styrda av kostnadsbok och månadstak, medan basservern förblir liten och snabb för webb, konton, MCP och lättare projektkörningar.

## Driftmatris: profiler (A, B, C), arbetare och automatisk diskstädning

Samma Docker-avbildning (`ghcr.io/joelberring/floden`) kör både ensam basserver idag (utan GPU, utan S3, utan externa kötjänster) och utbyggd produktion imorgon (större VPS, S3-objektlagring och on-demand GPU-/CPU-arbetare).

### Översikt av driftsprofiler

| Egenskap | Profil A — Ensam CX23 (förval idag) | Profil B — CX33 (5–10 samtidiga användare) | Profil C — Tillval imorgon (utan omskrivning) |
| --- | --- | --- | --- |
| Server / hårdvara | 1 × Hetzner CX23 (4 GB RAM, 2 vCPU, 40 GB SSD) | 1 × Hetzner CX33 (8 GB RAM, 4 vCPU, 80 GB SSD) | Basserver (CX23/CX33) + on-demand CPU-/GPU-nod |
| Extra tjänster | **0 extra tjänster** (ingen GPU, ingen S3, ingen extern kö) | **0 extra tjänster** (samma Compose-stack) | Hetzner Object Storage (S3) och/eller lokal `data/forberaknat/` + `floden drift arbetare` |
| `FLODEN_MEM_LIMIT` | `3g` | `6g` | `3g`–`6g` på webb; friare på arbetarnod |
| `FLODEN_EXEKUTOR` | `process` | `process` | `process` (barnprocesser på webb) eller opt-in `jobbko` (producent till SQLite pull-kö `S5k`) |
| `FLODEN_JOBB_MAX_RAM_MB` | tom: härleds (ca `1 900` vid `888` MB huvudprocess) | tom: härleds | Basserver tom (härleds); arbetarnod efter maskin |
| `FLODEN_JOBB_MAX_TID_S` | `300` | `300` | Basserver `300`; långa jobb på arbetarnod med lease-heartbeat |
| `FLODEN_MAX_SAMTIDIGA_BERAKNINGAR` | `2` (budgeten räcker till `1` tungt jobb) | `4` (budgeten räcker till `2`) | `2`–`4` på webb + valfritt antal arbetarnoder |
| `FLODEN_LOKAL_DISK_MAX_GB` | `12` | `28` | Lokal cache `12`–`28` GB + S3 för förberäknat |
| `FLODEN_AUTO_STADA_DISK` | `1` (var 24:e timme i containern) | `1` (var 24:e timme i containern) | `1` på webb + S3-livscykelregler |
| `FLODEN_MAX_SANKGRAF_CELLER` | `4500000` | `9500000` | Lokalt tak på webb; större rutor på arbetarnod |
| `FLODEN_MAX_DAGSLJUS_CELLER` | `4500000` | `9500000` | Lokalt tak på webb; förberäknat i `data/forberaknat/` / S3 |
| `FLODEN_MAX_EKOLOGI_CELLER` | `1000000` | `2000000` | Lokalt tak på webb; tunga körningar på arbetarnod |
| `FLODEN_MAX_PNG_PIXLAR` | `2048` | `2048` | `2048` |

### Minnesbudget (åtgärdsplan 2.2)

Containerns minne delas av huvudprocessen och de tunga jobben (barnprocesserna och analyserna som
räknas i anropet). Servern räknar därför med en budget:

`budget = containerns gräns (cgroup) − huvudprocessens RSS − 256 MB marginal`

- **Antal tunga jobb åt gången** är `FLODEN_MAX_SAMTIDIGA_BERAKNINGAR`, men aldrig fler än budgeten
  räcker till (budgeten delat med gränsen per jobb, eller med 2 200 MB när gränsen härleds), och
  minst ett. Det bestäms när servern startar. Kön, alla synkrona analysanrop (ekologi, GYF, UTCI,
  buller, `intervall`, `svf-intervall`, även via MCP) och rapportens luftsteg delar på platserna:
  en kö (åtgärdsplan 2.1; Joels beslut 2026-12-05, "GYF kan få vänta"). Väntar någon på platsen lånar en körning ut den mellan
  två jobb: barnprocessen (en per körning) vilar med sitt minne kvar, och vilominnet dras av budgeten medan
  platsen är utlånad (lånas bara ut om det ryms). Väntan räknas inte som körtid. En lång körning kan därför
  pågå längre än `FLODEN_JOBB_MAX_TID_S` i väggtid; uppdateringstimern väntar ändå högst 900 s.
- **Väntan:** ett anrop väntar högst jobbets tidsgräns + 20 s (320 s) på en plats, annars 503 med
  `Retry-After: 10`. Högst två anrop väntar samtidigt; fler får 503 med
  `Retry-After: 30` direkt, så att väntande anrop aldrig tar trådarna som `/api/halsa` behöver.
- **Gränsen per jobb** är `FLODEN_JOBB_MAX_RAM_MB` om den är satt. Är den tom (förval i
  `docker-compose.prod.yml`) räknas den om före varje jobb som budgeten just då delat med antalet
  platser. På CX23 (`3g`, huvudprocessen `888` MB) blir det ett jobb åt gången med ca `1 928` MB.
- **Varning:** går uttryckliga värden inte ihop (t.ex. `FLODEN_MAX_SAMTIDIGA_BERAKNINGAR=2` och
  `FLODEN_JOBB_MAX_RAM_MB=2200` i `3g`, eller `2200` MB för ett jobb när huvudprocessen har vuxit)
  loggas `Minnesbudget: …` när servern startar och visas i `/api/halsa` under
  `minnesbudget.varningar`. Värdena används ändå (gränsen per jobb), men antalet platser sänks.
- Utan känd containergräns (t.ex. lokalt utan `mem_limit`) gäller värdena som förut:
  `FLODEN_MAX_SAMTIDIGA_BERAKNINGAR` platser och `2200` MB per jobb.
- Förhandsgranskningen räknar med att en barnprocess har ca `260` MB redan vid start (uppmätt 205 MB lokalt med Python 3.13, 282 MB i CI med 3.12)
  (`_BAS_RAM_MB` i `src/karna/korplan.py`, tidigare `24` MB).

**Joel på servern:** står `FLODEN_JOBB_MAX_RAM_MB=2200` i `/srv/floden/.env` (Profil A tidigare),
ta bort raden och starta om (`docker compose -f docker-compose.prod.yml up -d`). Kontrollera sedan
`minnesbudget` i `/api/halsa`: `platser` ska vara `1` och `varningar` tom.

### R1 Operativa prestanda- och webbpaketmål (Profil A, CX23)

Utöver de hårda gränserna i tabellen ovan (`3g` container, ett tungt jobb åt gången med gränsen ur minnesbudgeten, se "Minnesbudget" nedan) gäller följande operativa R1-mål för normalt kvarter (`≤ 500×500 m` / `≤ 2×2` rutor) på CX23 (`2 vCPU`, `4 GB RAM`, `35,97 GB` ledig disk, se fullständig baslinje i `docs/VALIDERING.md`):

- **Container- och jobbminne:** webbservern i vila `< 400 MiB` RSS; topp under last `< 2 560 MiB`; skyfall `< 1 200 MiB`; dagsljus (`K=180` förberäknad) `< 900 MiB`; högupplöst buller (`rust/buller_karna`, `≥ 2 000` punkter) `< 800 MiB`.
- **Körtider och latens:** `/api/halsa` och UI `GET` `p95 < 100 ms`; `statisk_fyllning` (1 ruta) `< 2 s`; `tvad` (`subgrid ≥ 2`, Rust) `< 20 s`; UTCI (`K=180`) `< 5 s`; buller (`≥ 2 000` fasadpunkter, `reflexordning=1`) `< 10 s`.
- **Webbklient (`webb/dist`):** total byggstorlek `≤ 3,5 MB`; initial `index*.js ≤ 1,7 MB` rå (`≤ 500 KB` gzip); lazy-laddad `vy3d*.js ≤ 650 KB` rå (`≤ 180 KB` gzip); `CSS ≤ 220 KB` rå.
- **Diskutrymme:** minst `15 GB` ledig disk efter ombyggnad av `goteborg-centrum@v6` och avbildningsrensning.

### Profil A — Ensam CX23 (4 GB RAM / `mem_limit: 3g`, 2 vCPU, 40 GB SSD)

Rekommenderade inställningar i `/srv/floden/.env` för stabil drift utan GPU och utan S3 (alla förval ligger redan i `docker-compose.prod.yml`):

```bash
# Profil A: Hetzner CX23 (4 GB RAM, 2 vCPU, 40 GB SSD, 0 extra tjänster)
FLODEN_MEM_LIMIT=3g
FLODEN_SERVER=asgi
FLODEN_EXEKUTOR=process
# FLODEN_JOBB_MAX_RAM_MB sätts inte: gränsen per jobb härleds ur minnesbudgeten (åtgärdsplan 2.2).
# Det tidigare värdet FLODEN_JOBB_MAX_RAM_MB=2200 rymdes inte bredvid huvudprocessen i 3g.
FLODEN_JOBB_MAX_TID_S=300
FLODEN_MAX_SAMTIDIGA_BERAKNINGAR=2
FLODEN_MIN_LEDIG_DISK_MB=500

# Lokal diskstädning inuti containern (fungerar direkt utan systemd-timer eller S3)
FLODEN_LOKAL_DISK_MAX_GB=12
FLODEN_AUTO_STADA_DISK=1
FLODEN_AUTO_STADA_INTERVALL_TIMMAR=24
# FLODEN_AUTO_STADA_VID_START=0

# Fail-fast cell- och bildtak för 3 GB containertak
FLODEN_MAX_SANKGRAF_CELLER=4500000
FLODEN_MAX_DAGSLJUS_CELLER=4500000
FLODEN_MAX_EKOLOGI_CELLER=1000000
FLODEN_MAX_PNG_PIXLAR=2048

# Lås numeriska trådpooler till 1 tråd per barnprocess på 2 vCPU
OPENBLAS_NUM_THREADS=1
OMP_NUM_THREADS=1
MKL_NUM_THREADS=1
NUMEXPR_NUM_THREADS=1
```

### Profil B — CX33 (8 GB RAM / `mem_limit: 6g`, 4 vCPU, 80 GB SSD)

För 5–10 samtidiga användare, större projektmosaiker (upp till 3 × 3 rutor vid 0,5 m) och större lokal cache — byt serverstorlek hos Hetzner och uppdatera dessa rader i `/srv/floden/.env` följt av `docker compose -f docker-compose.prod.yml up -d`:

```bash
# Profil B: Hetzner CX33 (8 GB RAM, 4 vCPU, 80 GB SSD)
FLODEN_MEM_LIMIT=6g
FLODEN_EXEKUTOR=process
# FLODEN_JOBB_MAX_RAM_MB sätts inte: härleds ur minnesbudgeten (6g ger två jobb om ca 2 500 MB).
FLODEN_JOBB_MAX_TID_S=300
FLODEN_MAX_SAMTIDIGA_BERAKNINGAR=4
FLODEN_MIN_LEDIG_DISK_MB=1000
FLODEN_LOKAL_DISK_MAX_GB=28
FLODEN_AUTO_STADA_DISK=1
FLODEN_AUTO_STADA_INTERVALL_TIMMAR=24
FLODEN_MAX_SANKGRAF_CELLER=9500000
FLODEN_MAX_DAGSLJUS_CELLER=9500000
FLODEN_MAX_EKOLOGI_CELLER=2000000
FLODEN_MAX_PNG_PIXLAR=2048
```

### Profil C — Tillval imorgon utan omskrivning (S3, lokal `data/forberaknat/` & on-demand GPU/CPU-arbetare)

När behovet växer läggs lagring och beräkningsnoder på stegvis utan kodändring:

1. **Lokal förberäknad mapp (`data/forberaknat/`):** förberäknade kommunrutor kan läggas direkt på basserverns disk under `data/forberaknat/` (eller synkas ner dit) för omedelbar visning utan S3.
2. **Hetzner Object Storage (S3):** fyll i `FLODEN_S3_TYP=s3` samt `FLODEN_S3_ENDPOINT`, `FLODEN_S3_BUCKET`, `FLODEN_S3_REGION`, `FLODEN_S3_ACCESS_KEY`, `FLODEN_S3_SECRET_KEY` i `.env` (se *Lagring, cachestädning och backup (S4)* ovan).
3. **Enhetlig arbetare (`floden drift arbetare`) och `floden-arbetare` i Compose (A11):** samma avbildning startas antingen som lättviktig bakgrundsarbetare direkt i `docker-compose.prod.yml` (`floden-arbetare`, opt-in via profilen `arbetare`) eller som tillfällig Colab/GPU-nod mot samma S3-kö (`src/drift/jobbko.py`, S5k):

   - **CX23-minnesbudget (4 GB RAM) när `floden-arbetare` aktiveras på basservern:** sänk webbens tak till `FLODEN_MEM_LIMIT=2g` (och `FLODEN_JOBB_MAX_RAM_MB=1400`) i `.env` så att totalen ligger tryggt inom 4 GB: **`floden 2g + floden-arbetare 1,5g (1536m) + caddy 192m <= 4 GB`**. Utan `--profile arbetare` (eller `COMPOSE_PROFILES=arbetare`) startas inte arbetaren, så befintlig drift med `FLODEN_MEM_LIMIT=3g` OOM:ar aldrig vid vanlig `docker compose up`.
   - **Opt-in producentkoppling från webben (`FLODEN_EXEKUTOR=jobbko`, K5):** med standardläget `FLODEN_EXEKUTOR=process` kör webbservern K20-utredningar i isolerade lokala barnprocesser och lägger **inte** jobb i `JobbKo` (då används `floden drift arbetare` enbart för jobb som läggs i kön via CLI/batch). Vill du att webbens K20-körningar ska skickas vidare till `floden-arbetare` sätter du opt-in **`FLODEN_EXEKUTOR=jobbko`** och delar **`FLODEN_JOBBKO_ROT=/app/data/lokal/drift`** mellan `floden` och `floden-arbetare` (samma volym för `data/lokal`, `data/cache` och `korningar`). Webbservern lägger då K20-frågan i `JobbKo` och speglar live-status tillbaka till `/api/korningar/<id>` när arbetaren hämtar och slutför jobbet.
   - **Konfigurerbara miljövariabler för arbetaren:** `FLODEN_ARBETARE_LAGRING` (förval `s3`, eller `lokal`), `FLODEN_ARBETARE_ENHET` (förval `auto`), `FLODEN_ARBETARE_MEM_LIMIT` (förval `1536m`), `FLODEN_ARBETARE_CPUS` (förval `1.0`).

```bash
# Aktivera lättviktig bakgrundsarbetare på CX23 (med FLODEN_MEM_LIMIT=2g i .env)
docker compose -f docker-compose.prod.yml --profile arbetare up -d

# Fristående lokal CPU-arbetare (ingen S3, ingen GPU; väljer automatiskt CUDA om det finns)
docker compose -f docker-compose.prod.yml run --rm floden \
  floden drift arbetare --lagring lokal --enhet auto --ko-rot /app/data/lokal/drift

# On-demand GPU-nod mot Hetzner Object Storage (fail-fast om CUDA/CuPy saknas!)
docker run --rm --gpus all --env-file .env \
  -v /srv/floden/data/lokal/drift:/app/data/lokal/drift \
  ghcr.io/joelberring/floden:main \
  floden drift arbetare --lagring s3 --enhet cuda --lease-s 300 --intervall-s 2.0

# Engångs-/cron-körning (behandlar högst 1 jobb och avslutar rent; avslutar direkt om kön är tom)
docker compose -f docker-compose.prod.yml exec floden \
  floden drift arbetare --lagring lokal --enhet auto --en-gang --json
```

Viktiga garantier i `floden drift arbetare`:
- `--enhet auto` detekterar CUDA/CuPy säkert och faller tillbaka till `cpu` med tydlig loggrad om GPU saknas.
- `--enhet cuda` gör **fail-fast** med svenskt felmeddelande och slutkod `2` om CUDA/CuPy saknas (aldrig tyst fallback till CPU).
- Långa jobb hålls vid liv av en automatisk lease-heartbeat-tråd (förnyar vid halva `--lease-s`, avslutas alltid rent i `finally`).
- Vid `SIGTERM`/`SIGINT` slutar arbetaren hämta nya jobb och släpper pågående lease rent så jobbet återköas omedelbart i stället för att fastna i pågående läge.
- Giftiga jobb (undantag i köraren) markeras misslyckade med PII- och nyckelfri feltext medan arbetaren fortsätter med nästa jobb.

### In-container diskstädning och manuell körning (`floden drift stada-disk`)

När `FLODEN_AUTO_STADA_DISK=1` (förval i `docker-compose.prod.yml`) startar `floden webb` en lätt bakgrundstråd (`AutoDiskStadare`) som anropar `gemensamt.lokal_diskstadare.stada_lokal_disk` var `FLODEN_AUTO_STADA_INTERVALL_TIMMAR` timme (förval `24`). Aktiva körningar, demovärlden, projektens refererade körningar och varje körning som en rapport eller ett rapportjobb pekar på (`data/lokal/rapporter/`, eller `[webb] rapportmapp`; oläsbar rapportfil eller rapportmapp skyddar alla körningar) skyddas alltid atomiskt, och tillfälliga I/O-fel under städning påverkar aldrig webbservern. Ställ `FLODEN_AUTO_STADA_VID_START=1` för att även köra ett första svep kort efter uppstart. `floden lagring stada --alla --torrkor` listar exakt vilka poster som skulle raderas och vilka körningar rapporterna skyddar (`--json`: fälten `planerade` och `skyddade_av_rapport`).

Manuell körning och provkörning i containern:

```bash
# Provkör utan att radera något (JSON-sammanfattning inkl. diskstatus)
docker compose -f docker-compose.prod.yml exec floden \
  floden drift stada-disk --torrkor --json

# Städa skarpt med uttryckligt tak och maxålder
docker compose -f docker-compose.prod.yml exec floden \
  floden drift stada-disk --max-gb 12 --max-alder-dagar 14
```

## Felsökning (`/api/halsa`, `507` låg disk och `503` kö full)

Kontrollera först hälsoändpunkten (låsfri — svarar `200 OK` även medan tunga beräkningar pågår):

```bash
docker compose -f docker-compose.prod.yml exec floden \
  python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8765/api/halsa').read().decode())"
```

### Fält i `/api/halsa`

| Fält | Betydelse | Vad du vill se (Profil A CX23) |
| --- | --- | --- |
| `minne_rss_mb` | Webbprocessens verkliga fysiska RAM (MiB) via `/proc/self/status` (`VmRSS`). | Vanligtvis `150`–`500` MiB; ska inte växa obegränsat mellan körningar. |
| `minne_grans_mb` | Containerns cgroup-minnestak i MiB (från `/sys/fs/cgroup/memory.max` eller cgroup v1; `null` utanför container). | `3072.0` vid `FLODEN_MEM_LIMIT=3g` (`6144.0` på CX33). |
| `disk_ledig_gb` | Ledigt diskutrymme i GB på filsystemet för `data/cache`. | Tydligt över `8,0` GB (`FLODEN_DISK_VARNING_GB`, under `8,0` GB sätts `disk_varning: true` och `utv_drift_halsa` larmar i `varningar`; under `0,5` GB stoppar diskvakten nya körningar med HTTP `507`). |
| `disk_varning` | Boolesk låg-disk-flagga (`disk_ledig_gb < FLODEN_DISK_VARNING_GB`, PII-fri, inga sökvägar). | `false` vid normal drift (`true` indikerar att cache eller gamla Docker-lager behöver rensas). |
| `exekutor` | Aktivt körläge för tunga K20-utredningar (`process`, `trad` eller opt-in `jobbko`). | `process` i produktion (isolerade barnprocesser skyddar webbservern från OOM; `jobbko` skickar K20-jobb till `floden-arbetare`). |
| `ko` | Ögonblicksbild `{koade, pagaende, max_ko}` för webbens körkö. Sedan åtgärdsplan 2.1 ingår synkrona analysanrop: `pagaende` när de räknar, `koade` medan de väntar på en plats. | `koade < max_ko` (`max_ko` standard `16`). |
| `minnesbudget` | Åtgärdsplan 2.2: `grans_mb`, `huvudprocess_mb`, `marginal_mb`, `budget_mb` (gränsen minus huvudprocessen och marginalen), `platser` (tunga jobb åt gången), `platser_begarda` (`FLODEN_MAX_SAMTIDIGA_BERAKNINGAR`), `jobb_max_ram_mb`, `jobb_max_ram_kalla` (`harledd`, `miljo` eller `satt`) och `varningar`. `null` innan frågetjänsten finns. | `platser: 1`, `jobb_max_ram_kalla: "harledd"` och tom `varningar` på CX23. |

### Diskfördelning och låg-disk-varning (`< 8,0 GB`, A16)

I `utv_drift_halsa` redovisas nu en PII- och K38-fri **`disk_fordelning_mb`** (`lokal_mb`, `cache_mb`, `konto_mb`, `demo_mb` och heltalet `geografi_versioner`) samt automatisk varning i `varningar` så snart `disk_ledig_gb < FLODEN_DISK_VARNING_GB` (standard `8,0 GB`, konfigurerbar i `.env` / `docker-compose.prod.yml`). Växer diskutrymmet snabbt på CX23 (40 GB SSD), kontrollera först `disk_fordelning_mb` (`lokal_mb` växer bl.a. av `_filcache` och gamla geografiversioner), rensa lokal cache med `floden drift stada-disk` och gamla Docker-lager på värden med `docker image prune -f`.

### Vanliga driftfel och åtgärder

- **HTTP `507 Insufficient Storage` (låg ledig disk):**
  - *Orsak:* pre-flight diskvakten i `FragaTjanst` upptäckte mindre ledig disk på cachevolymen än `FLODEN_MIN_LEDIG_DISK_MB` (standard `500` MB) och stoppar nya körningar innan filsystemet fylls helt.
  - *Åtgärd:*
    1. Läs `disk_ledig_gb` i `/api/halsa` och kör `df -h /srv/floden/data`.
    2. Provkör och rensa lokal cache direkt:
       ```bash
       docker compose -f docker-compose.prod.yml exec floden floden drift stada-disk --torrkor --json
       docker compose -f docker-compose.prod.yml exec floden floden drift stada-disk
       ```
    3. Kontrollera att `FLODEN_AUTO_STADA_DISK=1` och att `FLODEN_LOKAL_DISK_MAX_GB` (t.ex. `12` på 40 GB CX23) är rimlig jämfört med `data/lokal/` och Docker-avbildningar (`docker image prune -f`).
- **HTTP `503 Service Unavailable` (kö full / överlast, med `Retry-After`-huvud):**
  - *Orsak:* antingen är samtliga samtidiga beräkningsplatser upptagna i ASGI-semaforen (`FLODEN_MAX_SAMTIDIGA_BERAKNINGAR`, förval `2` på CX23) eller så har körkön nått `FLODEN_MAX_KO` (förval `16`), eller så håller servern på att stängas ner. Sedan åtgärdsplan 2.1 delar kön och alla synkrona analysanrop (ekologi, GYF, UTCI, buller, `intervall`, `svf-intervall`) på samma platser för tunga beräkningar (`FLODEN_MAX_SAMTIDIGA_BERAKNINGAR`). Ett synkront anrop väntar i tur och ordning högst `FLODEN_JOBB_MAX_TID_S` + 20 s på en plats och får annars 503 med `Retry-After: 10`; väntar redan två anrop får det 503 med `Retry-After: 30` direkt. Två likadana anrop (samma körnings-id) räknas inte samtidigt: det andra väntar och får det förstas resultat.
  - *Åtgärd:*
    1. Läs `ko` i `/api/halsa` (`pagaende`, `koade`, `max_ko`) och vänta enligt `Retry-After` (klienten kan försöka igen).
    2. Kontrollera `docker compose -f docker-compose.prod.yml logs --tail=100 floden` efter hängande jobb eller upprepade tidsgränsavbrott (`FLODEN_JOBB_MAX_TID_S=300`).
    3. Vid återkommande hög samtidighet: uppgradera till **Profil B (CX33)** och höj `FLODEN_MAX_SAMTIDIGA_BERAKNINGAR=4`, eller avlasta tunga körningar till `floden drift arbetare` (**Profil C**).
- **Körning avbruten av RAM- eller tidsgräns (men `/api/halsa` svarar `200 OK`):**
  - *Orsak:* med `FLODEN_EXEKUTOR=process` stoppas en enskild barnprocess som passerar `FLODEN_JOBB_MAX_RAM_MB` (`2200` MB) eller `FLODEN_JOBB_MAX_TID_S` (`300` s) utan att webbservern eller andra användare påverkas.
  - *Åtgärd:* minska projektavgränsningen eller öka `cellstorlek_m`, eller uppgradera till Profil B/C för större områden.

## Kostnadskontroll

Basservern kostar lika mycket oavsett antal användare. Allt som kostar per timme (arbetare, GPU) går genom kostnadsbok
och månadstak (S5k) och startas till en början bara av superadmin (demoläget, S6d).

## Arbetare vid behov (S5k): start och radering hos Hetzner, med månadstak

**Läge 2026-12-04:** koden finns (`src/drift/arbetarserver.py`, `floden drift arbetarserver`) och är testad mot en
falsk leverantör, men den är **inte inkopplad** i webbserverns kö och **har inte körts skarpt**. Allt är avstängt som
förval (`FLODEN_ARBETARE_AKTIV=0`, ingen token, timern inte aktiverad). Beslut: `docs/BESLUT.md` 2026-11-22 och
2026-12-04.

### Vad det gör

Ett *styrvarv* (`floden drift arbetarserver kor-en-gang`) läser Hetzners serverlista, registret och kön i
`data/lokal/drift/jobbko.sqlite`. Floden räknar bara servrar som bär **alla tre etiketterna** med Flodens värden:
`floden-roll=arbetare`, `floden-instans=prod` och `floden-klass=liten`. Kontrollen görs i Floden också efter
listanropet, så en server utan någon av etiketterna bokförs och raderas aldrig. Varvet:

1. bokför varje påbörjad timme för varje sådan server i kostnadsboken (tabellen `serverkostnad`, mikro-euro,
   bruttopris inklusive moms ur `GET /pricing`, servertyp plus primär IPv4);
2. larmar en gång per månad och nivå vid 50, 80 och 100 % av taket (loggrad på nivå WARNING och en händelse som
   `status` visar);
3. raderar en server som är föräldralös (märkt men utan levande rad i registret), har nått högsta livslängd
   (förval 3 h), **inte har hämtat ett enda jobb inom 15 min trots att arbetarjobb väntar**
   (`FLODEN_ARBETARE_FORSTA_JOBB_MIN`; då sätts även en spärr, se nedan), har gått tomgång (förval 10 min utan pågående eller väntande jobb), eller när taket är nått
   eller funktionen avstängd och inget jobb pågår. En misslyckad radering försöks igen varje varv och syns som
   händelse `radering_misslyckad` i `status`. Hetzner raderar asynkront: en server som Floden just raderat kan
   synas i listan en stund till; den raderas inte igen och ger inget larm under 10 min (den hindrar dock en ny
   start så länge den syns), och svaret 404 på en radering räknas som redan raderad;
4. startar en server när ett arbetarjobb väntar: ett jobb i kön med typ `2d`, `lbm` eller `batch`,
   `"klass": "liten"` i nyttolasten och **bara öppna data** (`"dataklass": "oppet"`; saknad eller annan
   dataklass, eller `stangd_baskarta`, spärrar). Ingen start görs så länge **någon** märkt server finns kvar i
   listan, inte heller en som håller på att raderas; högst en arbetare åt gången och högst 3 starter per timme.
   Start nekas också om priset inte går att läsa, om månadens bokförda kostnad för **alla arbetare tillsammans**
   plus körningens värsta fall (högsta livslängd plus en timme) överskrider taket, om taket är nått, om spärren är
   satt, eller (förval) om körningen inte är godkänd.

**Spärren efter en arbetare som inte hämtar jobb:** har en server levt 15 min utan att hämta något jobb **medan
arbetarjobb fortfarande väntar** raderas den, en händelse `sparr` loggas och inga nya starter görs på 24 h
(`FLODEN_ARBETARE_SPARR_TIMMAR`); `status` visar när spärren släpper. Har jobben i stället tagits av någon annan
(t.ex. en lokal arbetare) sätts ingen spärr: servern raderas som vid tomgång. Fallet där en lokal arbetare har ett
eget långt jobb medan fler jobb väntar och molnservern ändå inte hämtat något på 15 min ger spärr: något är fel
(trasig kö, eller en start som tar längre än 15 min). Tar uppstarten (nedladdning av avbildningen) mer än 15 min
ska `FLODEN_ARBETARE_FORSTA_JOBB_MIN` höjas. Spärren kan hävas direkt:

```bash
docker compose -f docker-compose.prod.yml --profile arbetarserver run --rm floden-arbetarserver \
  floden drift arbetarserver aterstall-sparr
```

Tillståndet härleds varje varv ur Hetzners lista, registret och kön, så en omstart av basservern tappar inget.
Arbetaren startas med `FLODEN_MOLNARBETARE=1` och leasar då bara jobb med öppna data (värdet tolkas robust:
`1`, `ja`, `true`, `on` är på; `0`, `nej`, `false`, `off` eller tomt är av; allt annat ger fel och arbetaren
startar inte). Den spärren ligger i dag i arbetarprocessen; **när kön över HTTPS byggs måste spärren ligga på
basservern, per arbetartoken**, så att en arbetare aldrig ens kan be om ett jobb med stängda data. S3-nyckeln
och Hetzner-tokenen finns aldrig i arbetarens cloud-init.

### Vad det kostar som mest, och läckan som finns kvar

Taket är **10 euro per kalendermånad för alla arbetare tillsammans** (`FLODEN_ARBETARE_BUDGET_EUR_PER_MANAD`,
Joels beslut 2026-12-04), räknat som Hetzners bruttotimpris per påbörjad timme. Basservern ingår inte. Taket
**hålls bara så länge basserverns styrvarv körs**: start tillåts bara om värsta fallet ryms, och varven raderar
servern i tid.

Kvarvarande läcka: är basservern nere eller timern stoppad raderas ingen arbetare. Arbetaren stänger då av sig
själv (`shutdown -h` i cloud-init efter högsta livslängd plus 15 min, utan token), men **Hetzner debiterar en
server tills den raderas, även när den är avstängd** (Hetzners fakturerings-FAQ). Avstängningen stoppar alltså
arbetet, inte kostnaden. Hetzner tar aldrig mer än serverns månadspris per månad, så en bortglömd server kostar
högst sitt månadspris (för CX43 cirka 16,49 euro utan moms enligt Hetzners prissida 2026-12-04), utöver
10-eurotaket. Raderas en server för hand i konsolen mitt i en timme kan den sista påbörjade timmen saknas i
boken. Daglig avstämning mot Hetzners faktura finns inte än.

**Yttre skydd (rekommenderas):** ställ in Hetzners eget kostnadslarm i Hetzner Console: välj *Usage* i
menyraden ovanför projektlistan (direkt: `https://console.hetzner.com/usage`) och klicka på siffran för projektet
`floden` för att sätta en gräns i euro. Hetzner mejlar när gränsen passeras. Det är ett larm, inte en spärr: inget
stoppas automatiskt.

### Slå på (Joel)

1. Hetzner Console → projektet **`floden`** (inte O-Tids projekt) → *Security* → *API tokens* → *Generate API token*.
   Beskrivning `floden-arbetare`, behörighet **Read & Write** (Hetzners token har bara *Read* eller *Read & Write*;
   *Read* räcker inte för att skapa och radera servrar). Tokenen gäller bara det projektet, så arbetaren kan aldrig
   röra O-Tids servrar.
2. Lägg en SSH-nyckel i projektet (*Security* → *SSH keys*) och ange dess namn i `FLODEN_ARBETARE_SSH_NYCKEL`.
   **Utan SSH-nyckel mejlar Hetzner ett rotlösenord vid varje start.**
3. Ställ in kostnadslarmet ovan.
4. Lägg in i `/srv/floden/.env` på basservern (tokenen klistras in efter likhetstecknet; aldrig i git, STATUS eller
   chatt):

   ```bash
   FLODEN_HETZNER_TOKEN=
   FLODEN_ARBETARE_AKTIV=1
   FLODEN_ARBETARE_BUDGET_EUR_PER_MANAD=10
   FLODEN_ARBETARE_KRAV_GODKANNANDE=1
   FLODEN_ARBETARE_SERVERTYP=cx43
   FLODEN_ARBETARE_PLATS=nbg1
   FLODEN_ARBETARE_SSH_NYCKEL=floden-arbetare
   ```

   Övriga variabler med förval: `FLODEN_ARBETARE_TOMGANG_MIN=10`, `FLODEN_ARBETARE_MAX_TIMMAR=3`,
   `FLODEN_ARBETARE_FORSTA_JOBB_MIN=15`, `FLODEN_ARBETARE_SPARR_TIMMAR=24`, `FLODEN_ARBETARE_MAX_STARTER_PER_TIMME=3`,
   `FLODEN_ARBETARE_JOBBTYPER=2d,lbm,batch`, `FLODEN_ARBETARE_KLASS=liten`, `FLODEN_ARBETARE_IPV4=1`,
   `FLODEN_ARBETARE_INSTANS=prod`. Bara containern `floden-arbetarserver` (profilen `arbetarserver` i
   `docker-compose.prod.yml`) får tokenen; webbservern ser den inte.
5. Prova utan anrop, sedan med läsande anrop (priset och serverlistan):

   ```bash
   cd /srv/floden
   docker compose -f docker-compose.prod.yml --profile arbetarserver run --rm floden-arbetarserver \
     floden drift arbetarserver status
   docker compose -f docker-compose.prod.yml --profile arbetarserver run --rm floden-arbetarserver \
     floden drift arbetarserver planera --torrkor
   docker compose -f docker-compose.prod.yml --profile arbetarserver run --rm floden-arbetarserver \
     floden drift arbetarserver planera
   ```

6. Ett skarpt varv; `--godkann` godkänner körningens värsta fall för just den starten (krävs så länge
   `FLODEN_ARBETARE_KRAV_GODKANNANDE=1`; godkännandet kan också göras i Python med
   `drift.arbetarserver.godkann_korning`):

   ```bash
   docker compose -f docker-compose.prod.yml --profile arbetarserver run --rm floden-arbetarserver \
     floden drift arbetarserver kor-en-gang --godkann
   ```

7. Automatiska varv (förslag, inte aktiverat): `deploy/floden-arbetarserver.service` och `.timer` (var annan minut).
   Timern startar inga servrar utan godkännande så länge `FLODEN_ARBETARE_KRAV_GODKANNANDE=1`, men den raderar
   tomgående och föräldralösa servrar och bokför kostnaden.

   ```bash
   sudo cp deploy/floden-arbetarserver.service deploy/floden-arbetarserver.timer /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now floden-arbetarserver.timer
   ```

**Obs:** så länge kön över HTTPS saknas (se nedan) kan en startad arbetare inte hämta jobb från basservern. Den
raderas då efter 15 min av spärren ovan (kostnad en påbörjad timme) och inga fler starter görs på 24 h, alltså
högst en påbörjad timme per dygn (cirka 1 euro per månad med CX43). Slå därför inte på `FLODEN_ARBETARE_AKTIV=1` skarpt förrän det steget är klart.

**Rollback:** jobbköns databas har schema v2 efter första körningen med den här koden. En äldre kodversion vägrar
öppna en databas som är nyare än den själv ("Jobbköns databas (v2) är nyare än koden (v1)"), så vid återgång till
en version före S5k måste `data/lokal/drift/jobbko.sqlite` flyttas undan (kön och kostnadsboken börjar då om).

### Stänga av

```bash
# 1. Inga nya starter; befintlig server raderas när inget jobb pågår (sätt raden i /srv/floden/.env):
#    FLODEN_ARBETARE_AKTIV=0
cd /srv/floden
docker compose -f docker-compose.prod.yml --profile arbetarserver run --rm floden-arbetarserver
# 2. Stoppa timern om den är på:
sudo systemctl disable --now floden-arbetarserver.timer
```

Nödstopp: radera servrar med etiketten `floden-roll=arbetare` i Hetzner Console och ta bort API-tokenen
`floden-arbetare` där (då kan Floden inte starta något alls).

### HTTPS-kö och kortlivade presignerade URL:er (`POST /api/arbetare/*`)

Fristående molnarbetare hämtar och rapporterar jobb över HTTPS mot basservern (`floden drift arbetare --lagring https --server-url https://<domän>`):

- **Separat arbetartoken (`FLODEN_ARBETARE_API_TOKEN`):** aldrig användarens sessionskaka, aldrig MCP-token och aldrig `FLODEN_HETZNER_TOKEN`. `arbetarserver` skapar vid serverstart en tids- och arbetarbunden HMAC-token (`v1.<arbetare_id>.<exp_utc>.<hmac>`) som gäller `max_livslangd_s + avstangning_marginal_s` och bara läggs i arbetarens `/etc/floden-arbetare.env` (`0600`). Om `FLODEN_ARBETARE_API_TOKEN` saknas nekas samtliga `/api/arbetare/*`-anrop fail-closed (HTTP `401`).
- **Hård server-side öppenhetsspärr:** `POST /api/arbetare/lease` kontrollerar på basservern både `dataklass_sparr_orsak` (`dataklass == "oppet"`) och rekursiv `Oppenhet.bedom` över samtliga indatasökvägar, K20-frågan (`bas`, `k9`, `lappar`, `landxml`, `analyser[].indata`, `uppstroms_forberakning`) och K46-`manifest.json` (`lager.*`, `kallor`). Saknad/oläsbar fil eller saknad `oppenhet.toml` spärrar jobbet.
- **S3-nycklar stannar på basservern:** basservern utfärdar kortlivade presignerade GET-URL:er (`900 s`) för indatabunt (`.tar.gz`) och PUT-URL:er (`3600 s`) för resultatbunt. Vid `POST /api/arbetare/jobb/<id>/slutfor` kontrolleras storlek (`FLODEN_ARBETARE_MAX_RESULTAT_MB`, förval `2048` MB) och exakt `resultat_sha256` innan bunten packas upp säkert (path traversal, symlänkar, hårda länkar och specialfiler avvisas) och skrivs atomärt till körningens resultatkatalog och `ResultatCache`.
- **Minimal arbetaravbildning (`Dockerfile` target `arbetare`):** `docker build --target arbetare .` bygger arbetaravbildningen utan Node/webbklient (`pip install -e ".[s3]"`, Rust-binärerna och `dwgread`, `ENTRYPOINT ["floden", "drift", "arbetare"]`).
- **Daglig avstämning mot Hetzner:** `floden drift arbetarserver avstam` (samt `deploy/floden-arbetarserver-avstam.service` och `.timer`) stämmer av i två steg: (1) existerande märkta servrar från `GET /servers` och pris från `GET /pricing` mot levande registerrader, och (2) historiska/raderade registerrader mot `serverkostnad`, och bokför/larmar vid saknade kostnadsenheter eller pris-/tidsdiffar.

