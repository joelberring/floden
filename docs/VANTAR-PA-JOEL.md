# Väntar på Joel (`A19`)

**Senast uppdaterad:** 2026-12-11 (avstämd mot `main` efter Fas 0–4 inkl. Spår B PR `#286` och Paket 0.6 A13-uppdatering)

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
- [x] **A13-gränserna uppdaterade till 2026-12-04-beslutet (`docs/BESLUT.md`, Paket 0.6):**
  - `tools/jamfor_smhi_skyfall.py`, `tools/validera_radiance.py`, `docs/VALIDERING.md` och `tests/validering/test_e4_radiance_och_lika_mot_lika.py` prövar nu 2026-12-04-gränserna (skyfall: `≥ 80 %` inom `± 0,10 m`, `≥ 80 %` samma djupklass, `0` punkter `> 1` klass för låga, rätt tecken före/efter `> 0,05 m`, medianfel `≥ 0,0`; dagsljus: VSC `MAE ≤ 1,0` och största fel `≤ 3,0` procentenheter, sol `MAE ≤ 0,25 h`).
  - Det frysta historiska granskningspaketet från 2026-11-29 / 2026-12-03 (`docs/validering/granskningspaket-skyfall-dagsljus/e4_dagsljus_haga_radiance.json`, `max_abs_fel = 6,447`) har lämnats orört och prövas mot sitt historiska snapshot.
- [ ] **Slutför och uppdatera de två externa jämförelserna (`A1`, `A5`):**
  - **Radiance (`rtrace`) på Haga:** fryst körning från 2026-12-03 (`e4_dagsljus_haga_radiance.json`) uppfyllde dåvarande 2026-11-29-gränser, men hade `max_abs_fel = 6,45 > 3,0` procentenheter (snedställda fasadhörn i 1 m DSM). Ny `rtrace`-körning/avstämning mot 2026-12-04-gränsen (`max ≤ 3,0`) återstår.
  - **SMHI 2026 10 m LISFLOOD-FP:** ladda ned lokalt SMHI-referensraster och kör `tools/jamfor_smhi_skyfall.py --profil smhi_lik` — i nuläget ej prövat (`tillganglig = false`).
- [ ] **Återstående två Etapp 4-fynd före eventuell flytt `skiss → rapport`:**
  1. *(Åtgärdad i Våg 4 PR A / K4)* Subgrid-sänktermer i `src/tvad/kalltermer.py` är nu skalkonsistenta (`volymfel_rel ≤ 2,8e-15` för `subgrid_faktor = 1, 4, 10`).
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

- [ ] **`A14` – Rotera agenternas MCP-token till `omfang="utredare"` (klientbyte & återkallning):**
  - Skapa en ny begränsad agent-token på servern (om inte redan skapad vid Fas 5-härdningen):
    ```bash
    docker compose -f /srv/floden/docker-compose.prod.yml exec floden \
      floden konto mcp-token skapa --konto <konto-id> --namn "Agent" --omfang utredare
    ```
  - Uppdatera lokal klientkonfiguration hos anslutna agenter med den nya tokenen och återkalla den gamla superadmin-tokenen (`floden konto mcp-token aterkalla ...`) så att agenter får hård `403` på alla `utv_*`-verktyg.
- [ ] **`A14` – Stäng av utvecklingsläget (`FLODEN_MCP_UTVECKLINGSLAGE=0`) på `floden.berring.se` före stängd data:**
  - Sätt `FLODEN_MCP_UTVECKLINGSLAGE=0` i `/srv/floden/.env`, återskapa `floden`-containern (`docker compose -f /srv/floden/docker-compose.prod.yml up -d --force-recreate floden`) och verifiera `"mcp_utvecklingslage": false` i `GET https://floden.berring.se/api/halsa`.
- [ ] **Stäng av automatisk driftsättning (`floden-auto-uppdatera.timer`) om manuell uppdatering önskas:**
  - Kontrollera status och stäng av vid behov:
    ```bash
    sudo systemctl disable --now floden-auto-uppdatera.timer
    ```
- [ ] **`A15` – Kontrollera timvis kontobackup och kör skarpt återläsningsprov mot S3 (`nbg1`):**
  - Verifiera att `floden-konto-backup.timer` och `floden-cache-stada.timer` är aktiva (`systemctl list-timers floden-*`).
  - Kör skarpt återläsningsprov mot S3 (ej kört här):
    ```bash
    docker compose -f /srv/floden/docker-compose.prod.yml exec floden \
      floden konto verifiera-backup --s3
    ```
- [x] **`S5k` / `A11` – Beräkningsarbetare vid behov (Spår C del 1 PR `#262` & Spår C del 2 PR `#283`) sammanslagen på `main`:**
  - Pull-API över HTTPS (`/api/arbetare/*`), hård fail-closed dataklass-spärr (`dataklass == "oppet"` via `Oppenhet.bedom`), kortlivade presignerade S3-URL:er, `10 €/mån`-budgettak, `Dockerfile` `arbetare`-target och daglig Hetzner-avstämning (`avstam_mot_hetzner`) finns nu på `main` med `FLODEN_ARBETARE_AKTIV=0` som förval.
- [ ] **`A16` & `A11` – CX23-diskläge (`4,53 GB` ledigt vid inventering `057ac76`, 2026-11-29) och eventuell aktivering av arbetaren:**
  - **Historiskt live-fynd på `floden.berring.se` (`057ac76`, 2026-11-29):** `disk_ledig_gb` sjönk från `6,90 GB` (`116ccf7`) → `5,71 GB` (`1cb9393`) → **`4,53 GB`** (`057ac76`), under `8,0 GB`-varningsgränsen i `A16`, orsakat av orenade gamla Docker-avbildningar vid auto-deploy i `deploy/floden-auto-uppdatera.sh` (`docker image prune -f` efter frisk deploy infördes i Våg 4) samt **`6,31 GB` fördelat på 17 geografiversioner** på servern.
  - Kontrollera aktuellt `disk_ledig_gb` och `disk_fordelning_mb` via `utv_drift_halsa`, rensa vid behov otaggade Docker-avbildningar (`docker image prune -f`) och gallra arkiverade geografiversioner som inte längre binds av aktiva projekt.
  - Avgör när `FLODEN_ARBETARE_AKTIV=1` ska slås på på CX23 samt verifiera skarpa `>12 M`-cellers uppströmsförberäkningar mot live-arbetare hos Hetzner.

---

## 4. Grenstädning och en sanningskälla (`A18`, `A17`)

- [x] **`A18`-skydd i drift:** Inga fjärrgrenar har raderats (`gh pr merge` körs genomgående utan `--delete-branch`).
- [ ] **`A18` – Godkänn grenstädningslistan före radering:**
  - Granska tabellerna i [`docs/GRENSTADNING.md`](GRENSTADNING.md) (`144` fjärrgrenar vid inventeringen 2026-11-29, samt tillkomna PR-grenar därefter).
  - Ge uttryckligt klartecken för vilka grenar som får tas bort på `origin` innan någon radering sker.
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
- [x] **Spår P – Uppströms tillrinning & Etapp 5 (PR `#270` + `#285`):** Sammanslagen på `main` (`737ab25`) med kontrakt K52, rättad bugg `E`, stöd för öppna recipienter/yttre brytlinjer/takvatten/K1-integritetskontroll, >12M-arbetarväg och godkänt Göteborgsprov (`96,98 %` inom `±0,10 m`, `godkand_2026_12_04: true`).
- [x] **Spår B – Snabbskiss i webbläsaren (PR `#286`, `feat/spar-b-snabbskiss`):** K51 (`floden-snabbskiss-dagsljus/v1`) och WebGPU-snabbskiss (`< 10 s`, Steg 3-isolerad) enligt Joels beslut 2026-12-11 är sammanslagen på `main`.
- [x] **PR #211 (`rapport/ai-resonemang`):** Joel beslutade 2026-11-29 att slå ihop den. AI-skriven löptext är valfri per rapport och kräver egen nyckel för Anthropic.
- [ ] **Öppna PR:er som väntar på CI/merge eller granskning:**
  - **PR `#284` (`feat/buller-skiss-vaxel`, Buller Spår A):** 3-bands 2.5D-skiss + riskväxel inom Nord2000-familjen (`nord2000_konform = False` orörd) — öppen för CI/merge.
- [ ] **Första riktiga körningen av AI-skriven löptext:**
  - Koppla en organisation i Claude Console till planen, skapa en API-nyckel och spara den under Konto (leverantör Anthropic).
  - Skapa en skyfallsrapport på demokvarteret med "Låt en språkmodell skriva löptexten" och läs texten. Anropet är inte kört mot Anthropics riktiga API förut; promptarna är ett första utkast (`docs/RAPPORTER.md`).
  - Stängs av på servern med `FLODEN_AI_RESONEMANG=0`.
- [ ] **Övriga parkerade val (inga åtgärder före klartecken):**
  - Dagsljus fas 5 (dagsljusfaktor i typrum + reflekterat ljus), eventuellt nytt K-kontrakt för UTCI/$T_{\text{mrt}}$, OAuth mot Claude-appen (parkerat 2026-11-23), och tidpunkt för skarp mappning av Hägersten-Älvsjö (`S7`) / hela Stockholm (`S8`) efter `B2`.

---

## 6. Snabbskiss i webbläsaren (`docs/SNABBSKISS-PLAN.md`)

- [x] **Kontrakt K51 `floden-snabbskiss-dagsljus/v1`:** Infört som additivt kontrakt i `docs/DATAKONTRAKT.md` och implementerat i Spår B (`src/webb/snabbskiss.py`, `src/webb/api_snabbskiss.py`, `webb/src/flode/snabbskiss.ts`, PR `#286`).
- [x] **Höjddata i webbläsaren för inloggade användare med projektroll (beslut 2026-12-11):** Joel beslutade 2026-12-11 att ta bort förbudet mot höjddata i webbläsaren för inloggade användare med projektroll (`lasare`/`utredare`/`agare`), medan K38-spärren för MCP och extern AI (`floden_mcp.oppenhet.Oppenhet`) är helt orörd (`docs/BESLUT.md`, `docs/SNABBSKISS-PLAN.md`).
- [x] **Förhandsvisning utan K0-lagring:** Snabbskissen är en ren förhandsvisning i Steg 2 (`berakningsplats: "klient_webgpu_f32"`, `verifierad_f64: false`) som aldrig sparas på servern och aldrig når Steg 3 *Rapport* (K0 oförändrat).
