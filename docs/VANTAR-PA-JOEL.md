# Väntar på Joel (`A19`)

**Senast uppdaterad:** 2026-12-12 (avstämd mot `main` @ `020a872`, inga öppna PR:er)

Här står bara det som är **öppet** och som bara Joel kan göra: beslut, kontakter, driftsåtgärder på servern och
fackgranskning. Avklarade punkter stryks härifrån; beslut skrivs in i `docs/BESLUT.md` av Joel. Den tidigare,
längre versionen med alla avbockade punkter ligger oförändrad i
[`arkiv/VANTAR-PA-JOEL-2026-12-11.md`](arkiv/VANTAR-PA-JOEL-2026-12-11.md).

> **Regel för alla AI-agenter (`AGENTS.md`):** Påbörja inte arbete som beror på en öppen punkt i den här listan utan
> Joels uttryckliga klartecken. Ingen agent får ändra `docs/BESLUT.md`, `data/mcp/metodstatus.toml`
> (`skiss → rapport`) eller radera fjärrgrenar på eget bevåg.

**Ordning för ett beslutspass:** börja med 1 (längst ledtid), sedan 3 och 4 (snabba beslut), sist 2 (kräver
inloggning på servern) och 5.

---

## 1. Extern granskning – det som håller kvar alla metoder i `skiss` (`B3`, `A12`, `A13`)

- [ ] **`B3` – Utse extern oberoende granskare ("person X")** för skyfall (hydrolog/numeriker) och dagsljus, och
  dela det öppna granskningspaketet
  [`docs/validering/granskningspaket-skyfall-dagsljus/README.md`](validering/granskningspaket-skyfall-dagsljus/README.md)
  (10 K37-JSON-filer, inga personuppgifter, inga stängda data). Längst ledtid av allt här.
- [ ] **Mänskliga stickprov (`A12`):** fyll i `Stickprov (människa)` i granskningspaketet (`docs/VALIDERING.md`).
- [ ] **SMHI 2026 10 m:** ladda ned SMHI:s referensraster lokalt så att en agent kan köra
  `tools/jamfor_smhi_skyfall.py --profil smhi_lik` (i dag ej prövat, `tillganglig = false`).
- [ ] **Beslut om första flytt `skiss → rapport`** i `data/mcp/metodstatus.toml`: alla **18 av 18** metoder är
  `skiss`. Flytt sker bara efter extern granskning och Joels beslut.

- [ ] **Göteborgs sex inaktuella skyfallsjämförelser** (`konservativ` och `smhi_lik` för Haga, Lindholmen och Guldheden):
  kör på datorn där de ombyggda Göteborgsrutorna med NMD finns (förmodligen `data/lokal/geo`):
  `PYTHONPATH=src:. python tools/kor_om_goteborg_e4.py --geografi-rot data/lokal/geo --geografi haga=<id@ver> lindholmen=<id@ver> guldheden=<id@ver>`.
  Börja med `--kontrollera`; skriptet stoppar om rutorna är de gamla. Före/efter hamnar i `utdata/e4_omkorning/jamforelse.md`.
  Rättningen i koden är klar sedan 2026-12-03; Göteborgs öppna källor och NMD nås inte från agenternas molnmiljö.
- [ ] **Radiance `rtrace` på Haga** (`max ≤ 3,0`): behöver samma lokala Haga-rutor (`goteborg-test`, 3×3) och Radiance eller
  Docker; kommandot står i granskningspaketets README avsnitt 5.

## 2. Säkerhet, drift och backup på `floden.berring.se` (`A14`, `A15`, `A16`, `A11`)

Ingen av punkterna är bekräftad som utförd. Kontrollera först i `GET https://floden.berring.se/api/halsa`.

- [ ] **`A14` – Rotera agenternas MCP-token till `omfang="utredare"`:**
  ```bash
  docker compose -f /srv/floden/docker-compose.prod.yml exec floden \
    floden konto mcp-token skapa --konto <konto-id> --namn "Agent" --omfang utredare
  ```
  Byt token hos anslutna agenter och återkalla den gamla superadmin-tokenen (`floden konto mcp-token aterkalla ...`).
- [ ] **`A14` – Stäng av utvecklingsläget före stängd data:** sätt `FLODEN_MCP_UTVECKLINGSLAGE=0` i
  `/srv/floden/.env`, kör `docker compose -f /srv/floden/docker-compose.prod.yml up -d --force-recreate floden` och
  kontrollera `"mcp_utvecklingslage": false` i `/api/halsa`.
- [ ] **Automatisk driftsättning:** behåll eller stäng av `floden-auto-uppdatera.timer`
  (`sudo systemctl disable --now floden-auto-uppdatera.timer` om du vill uppdatera för hand).
- [ ] **`A15` – Backup:** kontrollera att `floden-konto-backup.timer` och `floden-cache-stada.timer` är aktiva
  (`systemctl list-timers floden-*`) och kör återläsningsprovet mot S3:
  ```bash
  docker compose -f /srv/floden/docker-compose.prod.yml exec floden \
    floden konto verifiera-backup --s3
  ```
- [ ] **`A16` – Disk på CX23:** senast mätt **`4,53 GB`** ledigt (`057ac76`, 2026-11-29), under varningsgränsen
  `8,0 GB`. Orsaker: gamla Docker-avbildningar från `deploy/floden-auto-uppdatera.sh` (rensas nu med
  `docker image prune -f` efter varje deploy) och **`6,31 GB`** fördelat på 17 geografiversioner. Läs aktuellt
  `disk_ledig_gb` och `disk_fordelning_mb`, gallra arkiverade geografiversioner som inga projekt använder.
- [ ] **`A11` – Arbetaren:** avgör när `FLODEN_ARBETARE_AKTIV=1` ska slås på och om Spår C fas 3 (provisionering
  hos Hetzner, månadstak 10 euro) ska påbörjas.

## 3. Styrning och juridik (`B2`, `A17`, `A18`)

- [ ] **`B2` – Bisyssla och Stockholms stängda 3D-baskarta på privat Hetzner-server (`F16`):** stäm av med chef och
  informationssäkerhetsansvarig; avgör hur den dolda icke-öppna geografin på `floden.berring.se` ska hanteras;
  granska `README.md`-formuleringen mot publikt repo med licensen `GPL-3.0-or-later AND MIT`. Blockerar `S7`/`S8`.
- [ ] **`A18` – Radera grenarna:** Joel godkände 2026-12-12 att de 205 grenarna i
  [`docs/GRENSTADNING.md`](GRENSTADNING.md) tas bort. Raderingen är inte gjord än.
- [ ] **`A17` – Claude-projektets gamla dokument:** klistra in [`docs/CLAUDE-PROJEKT-PEKARE.md`](CLAUDE-PROJEKT-PEKARE.md)
  i Claude-projektet, ta bort de 8 inaktuella dokumenten och flytta gamla kopior på Drive till `arkiv/`.
- [ ] **Extern kontakt:** Kunskapscentrum om buller (tolkningsfrågor för Nord2000) och Referenslaboratoriet
  (publicering av testfallens facit); utkast till mejl finns i den samlade tråden.

## 4. Fackgranskning av regler, vikter och öppna beslut

- [ ] **Kravtexter** i `src/rapport/amnestext.py` (`_KRAV`): skyfall, dagsljus/sol, ekologi och luft i rapportmall
  v2:s kapitel *Krav och utgångspunkter*.
- [ ] **GYF-vikter** i `data/gyf/profiler.toml` för `stockholm`, `goteborg` och `malmo` (riktmärke `0,60`, status `skiss`).
- [ ] **Skarvgränser i ritverktyget:** bandbredd `10 m`, djup `0,05 m`, djupökning `0,03 m`.
- [ ] **E2-regeln** (organisationsroller och delning, `organisation_synlig`) och listan *Öppna beslut (Joel)*
  nederst i `docs/BESLUT.md` (bland annat `prov1.gpkg`, K7-trösklar, prioritetsordning för markslag,
  `data/markklasser.toml`).
- [ ] **Nord2000 grupp N (Uppdrag 1–2, blockerade):** `VTT-R-02530-06` (väderklasserna `M1–M25`) saknas, och 4
  underkända och 15 "ska utredas" kräver tolkning från Kunskapscentrum om buller. `nord2000_konform = False` och
  `skiss` gäller tills dess.

## 5. Övrigt som väntar på Joel

- [ ] **Första riktiga körningen av AI-skriven löptext:** koppla en organisation i Claude Console, spara API-nyckeln
  under Konto (Anthropic), skapa en skyfallsrapport på demokvarteret med "Låt en språkmodell skriva löptexten" och
  läs texten. Avstängs med `FLODEN_AI_RESONEMANG=0`.
- [ ] **Hjälptexterna** (`#/hjalp`, PR #232): A12-stickprov av en människa.
- [ ] **Snabbskissen:** prova WebGPU-snabbskissen i en riktig webbläsare mot servern.
- [ ] **Parkerade val** (inga åtgärder före klartecken): dagsljus fas 5, eventuellt K-kontrakt för UTCI/$T_{\text{mrt}}$,
  OAuth mot Claude-appen, tidpunkt för `S7`/`S8` efter `B2`.

---

## Avklarat sedan förra versionen (detaljer i arkivet)

- Frysningen av bredden hävd (Joel 2026-12-12, `docs/BESLUT.md`).
- PR #211 (`rapport/ai-resonemang`, AI-skriven löptext): sammanslagen efter Joels beslut 2026-11-29.
- A13-gränserna enligt 2026-12-04-beslutet (#287).
- Spår B snabbskiss (#286) och beslutet 2026-12-11 om höjddata i webbläsaren.
- Spår P uppströms tillrinning och etapp 5 (#270, #285).
- Spår C del 1–2, arbetare vid behov (#262, #283).
- Flernivå-buller Spår A och B (#284, #288): `skiss`, `nord2000_konform = False`.
