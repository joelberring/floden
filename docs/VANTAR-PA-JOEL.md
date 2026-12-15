# Väntar på Joel (`A19`)

**Senast uppdaterad:** 2026-12-15 (avsnitt 2 avstämt mot servern)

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

- [x] **Radiance `rtrace` på Haga** (`max ≤ 3,0`): klar 2026-12-15, alla delkrav uppfyllda (granskningspaketets README 5.5).

## 2. Säkerhet, drift och backup på `floden.berring.se` (`A14`, `A11`)

Kontrollerat 2026-12-15 (`STATUS.md`): utvecklingsläget är av (`FLODEN_MCP_UTVECKLINGSLAGE=0`,
`"mcp_utvecklingslage": false`), `floden-konto-backup.timer` går varje timme och återläsningsprovet
`floden konto verifiera-backup --s3` är godkänt (`A15`), och disken är utökad till 75 GB
med `21,5 GB` ledigt (`A16`; förut `4,53 GB`, mätt vid `057ac76` 2026-11-29, med gamla avbildningar från
`deploy/floden-auto-uppdatera.sh` och `6,31 GB` över 17 geografiversioner). Kvar:

- [ ] **`A14` – Rotera agenternas MCP-token till `omfang="utredare"`:** två aktiva tokens har `omfang = superadmin`
  ("Claude-appen" och "Google-Neon"). Skapa en ny och byt den i Claude-appens koppling innan den gamla återkallas,
  annars slutar kopplingen fungera:
  ```bash
  docker compose -f /srv/floden/docker-compose.prod.yml exec floden \
    floden konto mcp-token skapa --konto <konto-id> --namn "Agent" --omfang utredare
  ```
  Återkalla sedan den gamla (`floden konto mcp-token aterkalla ...`).
- [ ] **Automatisk driftsättning:** `floden-auto-uppdatera.timer` är på. Behåll eller stäng av
  (`sudo systemctl disable --now floden-auto-uppdatera.timer` om du vill uppdatera för hand).
- [ ] **Göteborgsgeografierna för MCP:** `goteborg-test@v10`, `goteborg-lindholmen@v4` och `goteborg-guldheden@v6` är
  byggda men stängda för MCP tills villkoren är intygade (`--villkor-kontrollerade`); de äldre versionerna var öppna.
- [ ] **`A11` – Arbetaren:** avgör när `FLODEN_ARBETARE_AKTIV=1` ska slås på och om Spår C fas 3 (provisionering
  hos Hetzner, månadstak 10 euro) ska påbörjas.

## 3. Styrning och juridik (`B2`, `A17`)

- [ ] **`B2` – Bisyssla och Stockholms stängda 3D-baskarta på privat Hetzner-server (`F16`):** stäm av med chef och
  informationssäkerhetsansvarig; avgör hur den dolda icke-öppna geografin på `floden.berring.se` ska hanteras;
  granska `README.md`-formuleringen mot publikt repo med licensen `GPL-3.0-or-later AND MIT`. Blockerar `S7`/`S8`.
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
- `A18`: de 205 fjärrgrenarna i [`docs/GRENSTADNING.md`](GRENSTADNING.md) raderade av Joel 2026-12-13.
- PR #211 (`rapport/ai-resonemang`, AI-skriven löptext): sammanslagen efter Joels beslut 2026-11-29.
- A13-gränserna enligt 2026-12-04-beslutet (#287).
- Spår B snabbskiss (#286) och beslutet 2026-12-11 om höjddata i webbläsaren.
- Spår P uppströms tillrinning och etapp 5 (#270, #285).
- Spår C del 1–2, arbetare vid behov (#262, #283).
- Flernivå-buller Spår A och B (#284, #288): `skiss`, `nord2000_konform = False`.
