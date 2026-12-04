# Väntar på Joel (`A19`)

**Senast uppdaterad:** 2026-12-01 (utgångsläge: `main` @ `057ac76`, efter PR `#213–#221` + Våg 4-härdning)

Den här filen samlar **alla öppna beslut, driftsåtgärder och fackgranskningar som bara en människa (Joel) kan göra**. Tanken är ett kort veckovist beslutspass (`A19`) där poster bockas av och flyttas till `docs/BESLUT.md` eller utförs på servern.

> **Regel för alla AI-agenter (`AGENTS.md`):** Påbörja inte arbete som beror på en öppen punkt i den här listan utan Joels uttryckliga klartecken. Ingen agent får ändra `docs/BESLUT.md`, `data/mcp/metodstatus.toml` (`skiss → rapport`) eller radera fjärrgrenar på eget bevåg.

---

## 1. Styrning, juridik och öppna data (`B2`)

- [ ] **`B2` – Bisyssla och Stockholms stängda 3D-baskarta på privat Hetzner-server (`F16`):**
  - Stäm av bisysslan med chef samt informationssäkerhetsansvarig innan mer Stockholmsdata läggs på privat VPS hos Hetzner (`docs/BESLUT.md`, 2026-11-24).
  - Avgör hur den dolda icke-öppna kommunen/geografin på `floden.berring.se` ska hanteras (kvar med skriftligt klartecken, flytt till lokal miljö eller avveckling från publik VPS).
  - Granska `README.md`-formuleringen (*"Ett internt beräkningsverktyg under utveckling"*) i förhållande till publikt repo med licensen `GPL-3.0-or-later AND MIT`.
  - *(Kodsidan håller under tiden 100 % öppna Göteborgsdata och rör inga stängda Stockholmsgeografier.)*

---

## 2. Oberoende fackgranskning och metodstatus (`B3`, `A12`, `A13`)

- [ ] **`B3` – Utse extern oberoende granskare ("person X") för skyfall och dagsljus (`F14`, `F15`):**
  - Dela det färdiga, öppna granskningspaketet [`docs/validering/granskningspaket-skyfall-dagsljus/README.md`](validering/granskningspaket-skyfall-dagsljus/README.md) (10 K37-JSON-filer, 0 personuppgifter, 0 stängda data) med extern hydrolog/numeriker och dagsljusexpert.
  - Genomför egna mänskliga stickprov enligt tvåhandsprincipen (`A12`, `docs/VALIDERING.md`) och fyll i `Stickprov (människa)` i granskningspaketet.
- [ ] **Slutför de två externa jämförelserna som ännu saknar lokala binärer/data i Etapp 4 (`A1`, `A5`):**
  - **Radiance (`rtrace`) på Haga:** kör `tools/validera_radiance.py` på en maskin med `oconv`/`rtrace` eller körande Docker (`ladybugtools/radiance:latest`) — i nuläget är `"jamford_mot_radiance": false` (`komplett_a13_uppfylld = null`).
  - **SMHI 2026 10 m LISFLOOD-FP:** ladda ned lokalt SMHI-referensraster och kör `tools/jamfor_smhi_skyfall.py --profil smhi_lik` — i nuläget ej prövat (`tillganglig = false`).
- [ ] **Besluta om åtgärd för tre uppmätta Etapp 4-fynd före eventuell flytt `skiss → rapport`:**
  1. Subgrid-sänktermer i `src/tvad/kalltermer.py` (`subgrid_faktor=10` ger `1–2 %` av förväntad initial-/avtappningsvolym mot `subgrid_faktor=1`).
  2. NMD-grönytor (`4/5/7`) i Göteborgs K1 `markslag.tif` (idag enbart `{1, 8, 9}`, vilket ger `0,0 m³` Green–Ampt-infiltration).
  3. Överklassad vattenmask (`markslag=8`) på låglänt varvsmark i `goteborg-lindholmen@v1` samt kontrollpunktsgeometri i `data/referens/goteborg_checkpoints.json`.
- [ ] **Besluta om eventuell första flytt `skiss → rapport` i `data/mcp/metodstatus.toml`:**
  - Samtliga **16 av 16 metoder** i `data/mcp/metodstatus.toml` har idag status `skiss` (0 har `rapport`). Klassning till `rapport` sker bara efter extern granskning + Joels beslut.
- [ ] **Spår 4B / Nord2000 grupp N (`AGENTS.md`-stoppvillkor, M6 2026-12-01):**
  - **`VTT-R-02530-06` saknas (`N18A1–A4`):** Tabellparametrar för väderklasserna `M1–M25` (`u, dt/dz, std_u, std_dt/dz, cv2, ct2, z0, zu`) saknas i lokala datamappar och öppna källor (`kallor/buller/` saknar rapporten); inga konstanter har gissats eller lagts in.
  - **`testsvit/N_nord2000/` & `xlrd` lokalt:** RL 18-18-källorna (`.xls`/`.json`/`.pdf`) finns i `kallor/buller/` (Google Drive / `~/Documents/kämpetorp test/Nord2000/`), men `config.local.toml` och `xlrd` saknas i repots `.venv`, så `testsvit/N_nord2000/` är inte genererad lokalt (`F12-T1` hoppas).
  - **Öppna KCB-tolkningsfrågor (`docs/BESLUT.md` rad 102, `docs/buller/logg/P-S6.md`):** Uppdrag 1 (`4` underkända: `N18R052`, `N18R062`, `N18R102`, `N18R103`) och Uppdrag 2 (`15` `ska utredas`: `N18R031–043`, `N18R083`, `N18R111–114`, `N18R121–124`) visar inga avvikelser mot `AV 1106/07` / `TC-101327` i nuvarande kod; vidare ändring kräver utlåtande från Kunskapscentrum om buller (`NORD2000_KONFORM = False`, `RAPPORT_SPARRAD = True` och `16/16 skiss` orörda).

---

## 3. Säkerhet, drift och backup på `floden.berring.se` (`A14`, `A15`, `A16`, `A11`)

- [ ] **`A14` – Rotera agenternas MCP-token till `omfang="utredare"`:**
  - Skapa en ny begränsad agent-token på servern:
    ```bash
    docker compose -f /srv/floden/docker-compose.prod.yml exec floden \
      floden konto mcp-token skapa --konto <konto-id> --namn "Agent" --omfang utredare
    ```
  - Byt till den nya token hos anslutna agenter och återkalla den gamla superadmin-token (`floden konto mcp-token aterkalla ...`) så att agenter får hård `403` på alla `utv_*`-verktyg.
- [ ] **`A14` – Stäng av utvecklingsläget som normalläge:**
  - Sätt `FLODEN_MCP_UTVECKLINGSLAGE=0` i `/srv/floden/.env` (eller ta bort raden) och starta om tjänsten.
- [ ] **Stäng av automatisk driftsättning (`floden-auto-uppdatera.timer`) om manuell uppdatering önskas:**
  - Kontrollera status och stäng av vid behov:
    ```bash
    sudo systemctl disable --now floden-auto-uppdatera.timer
    ```
- [ ] **`A15` – Kontrollera timvis kontobackup och kör skarpt återläsningsprov mot S3 (`nbg1`):**
  - Verifiera att `floden-konto-backup.timer` och `floden-cache-stada.timer` är aktiva (`systemctl list-timers floden-*`).
  - Kör återläsningsprov mot S3:
    ```bash
    docker compose -f /srv/floden/docker-compose.prod.yml exec floden \
      floden konto verifiera-backup --s3
    ```
- [ ] **`A16` & `A11` – Akut CX23-diskläge (`4,53 GB` ledigt) och opt-in bakgrundsarbetare:**
  - **Live-fynd på `floden.berring.se` (`057ac76`, 2026-11-29):** `disk_ledig_gb` har sjunkit från `6,90 GB` (`116ccf7`) → `5,71 GB` (`1cb9393`) → **`4,53 GB`** (`057ac76`), tydligt under `8,0 GB`-varningsgränsen i `A16`. Orsak: (1) orenade gamla Docker-avbildningar vid auto-deploy i `deploy/floden-auto-uppdatera.sh` (`~1,2 GB` per ny avbildning; `docker image prune -f` efter frisk deploy införs i Våg 4), samt (2) **`6,31 GB` fördelat på 17 geografiversioner** på servern.
  - Kör engångsrensning av otaggade Docker-avbildningar (`docker image prune -f`) på CX23, granska `disk_fordelning_mb` i `utv_drift_halsa` och gallra arkiverade geografiversioner som inte längre binds av aktiva projekt.
  - Avgör om valfri `floden-arbetare` (`docker compose -f docker-compose.prod.yml --profile arbetare up -d`) ska slås på för tunga S3-köjobb.

---

## 4. Grenstädning och en sanningskälla (`A18`, `A17`)

- [ ] **`A18` – Godkänn grenstädningslistan före radering:**
  - Granska tabellerna i [`docs/GRENSTADNING.md`](GRENSTADNING.md) (`144` fjärrgrenar utöver `main`: `85` i `--no-merged`, varav `83` squash-mergade PR:er, `1` äldre integrationsgren och `1` öppen PR `#211`, samt `59` i `--merged`).
  - Ge klartecken vilka grenar som får tas bort på `origin` (inga grenar har raderats).
- [ ] **`A17` – Ersätt Claude-projektets 8 inaktuella dokument och arkivera gamla Drive-kopior:**
  - Klistra in [`docs/CLAUDE-PROJEKT-PEKARE.md`](CLAUDE-PROJEKT-PEKARE.md) i Claude-projektet och ta bort de 8 gamla dokumenten (som fortfarande nämner JAX/Zarr och felaktig rapportstatus).
  - Flytta gamla kopior av `PLAN.md`, `STATUS.md` och git-buntar på Drive till `arkiv/` (lämna kvar skarpa rapporter och en kort pekare mot Git-repot).

---

## 5. Fackgranskning av regler, vikter, beslut och öppna PR:er

- [ ] **Kravtexter i `src/rapport/amnestext.py` (`_KRAV`, rad 597–649):**
  - Granska de fasta kravformuleringarna för skyfall, dagsljus/sol, ekologi och luft som trycks i rapportmall v2:s kapitel *Krav och utgångspunkter* (och motsvarande frågekatalog/mappningar).
- [ ] **GYF-kommunprofilernas vikter i `data/gyf/profiler.toml`:**
  - Granska delfaktorvikter, tilläggsfaktorer och riktmärket (`0,60`) för `stockholm`, `goteborg` och `malmo` (samtliga har idag `status = "skiss"`).
- [ ] **Skarvgränser i ritverktyget:**
  - Granska och fastställ föreslagna gränser för skarvkontrollen vid redigering av ny mark (bandbredd `10 m`, djup `0,05 m`, djupökning `0,03 m`).
- [ ] **E2-regeln och öppna beslut i `docs/BESLUT.md`:**
  - Bekräfta E2-regeln om organisationsroller och delning per projekt (`organisation_synlig`, `docs/BESLUT.md` rad 30 / `PLAN.md`) samt se över listan *Öppna beslut (Joel)* nederst i `docs/BESLUT.md` (bl.a. `prov1.gpkg`, K7-trösklar med räddningstjänsten, prioritetsordning för markslag, preliminära tabeller i `data/markklasser.toml`, samt ev. mejl till Kunskapscentrum om buller och Referenslaboratoriet).
- [x] **PR #211 (`rapport/ai-resonemang`):** Joel beslutade 2026-11-29 att slå ihop den. AI-skriven löptext är valfri per rapport och kräver egen nyckel för Anthropic.
- [ ] **Första riktiga körningen av AI-skriven löptext:**
  - Koppla en organisation i Claude Console till planen, skapa en API-nyckel och spara den under Konto (leverantör Anthropic).
  - Skapa en skyfallsrapport på demokvarteret med "Låt en språkmodell skriva löptexten" och läs texten. Anropet är inte kört mot Anthropics riktiga API förut; promptarna är ett första utkast (`docs/RAPPORTER.md`).
  - Stängs av på servern med `FLODEN_AI_RESONEMANG=0`.
- [ ] **Övriga parkerade val (inga åtgärder före klartecken):**
  - Dagsljus fas 5 (dagsljusfaktor i typrum + reflekterat ljus), eventuellt nytt K-kontrakt för UTCI/$T_{\text{mrt}}$, OAuth mot Claude-appen (parkerat 2026-11-23), och tidpunkt för skarp mappning av Hägersten-Älvsjö (`S7`) / hela Stockholm (`S8`) efter `B2`.

---

## 6. Snabbskiss i webbläsaren (`docs/SNABBSKISS-PLAN.md`)

- [ ] **Kontrakt K51 `floden-snabbskiss-dagsljus/v1`** (planens punkt 6.1): ett API som lämnar ut lösarens ytmodell och solbana för ett scenario i ett öppet projekt. Utan det byggs inte etapp 2–3.
- [ ] **Höjddata i webbläsaren för stängda projekt** (planens punkt 3): 3D-vyn (`/api/3d/...`) och kartans byggnader lämnar redan ut terräng och takhöjder till konton med projektroll. Gäller beslutet 2026-12-04 bara höjdraster för beräkning, eller ska de vägarna också spärras?
- [ ] **Förhandsvisning eller sparad skiss** (planens punkt 6.2): sparas en snabbskiss behövs `berakningsplats` och `verifierad_f64` i K0.
