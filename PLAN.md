# Plan

Kort och aktuell. Det här är den enda lägesbilden: vad som är klart, vad som återstår och i vilken ordning.
Historiken (alla tidigare lägesbilder, uppdragslistor och milstolpstabeller) ligger oförändrad i
[`docs/arkiv/PLAN-2026-12-11.md`](docs/arkiv/PLAN-2026-12-11.md). Detaljer per arbetspass står i `STATUS.md`,
beslut i `docs/BESLUT.md` och det som bara Joel kan göra i [`docs/VANTAR-PA-JOEL.md`](docs/VANTAR-PA-JOEL.md).

Status: `redo` · `pågår` · `klar` · `blockerad` · `väntar` (väntar på något utanför projektet, oftast Joel).

**Så hålls filen kort:** ett avslutat arbete får en rad i tabellen *Klart* nedan och en post i `STATUS.md`;
långa beskrivningar hör hemma i `STATUS.md` eller i `docs/`. Ny lägesbild skriver över den gamla; den gamla
flyttas till `docs/arkiv/` om den behöver sparas.

## Lägesbild 2026-12-12 (`main` @ `020a872`)

- **Inga öppna PR:er eller ärenden** på GitHub. `main` är grön i CI.
- **Åtgärdsplanen efter kodgenomlysningen 2026-12-03 är genomförd:** etapp 0–4 och spåren B, C (del 1–2), P och
  flernivå-buller är sammanslagna (#255–#288, sist #282–#288 den 11/12).
- **Alla 18 metoder i `data/mcp/metodstatus.toml` är `skiss`**, ingen är `rapport`. `nord2000_konform = False`.
  Skissrapporter för buller och luft är öppna med tvingande brasklapp (`docs/BESLUT.md` 2026-12-04).
- **Det som håller Floden kvar i skiss är extern granskning, inte kod:** granskare ("person X", `B3`), ny
  Radiance-körning, SMHI 10 m-jämförelse och två datafynd i Göteborgsgeografin (se *Nu* nedan).
- **Frysningen av bredden är hävd** (Joel 2026-12-12, `docs/BESLUT.md`). Målet "förfina, inte bredda" och gränserna
  från 2026-12-04 gäller fortfarande. Parkerade uppdrag nedan tas upp i den ordning Joel väljer.
- **Fjärrgrenarna:** de 205 grenarna i `docs/GRENSTADNING.md` är raderade (Joel 2026-12-13); bara `main` fanns kvar efteråt.
- **Servern** `floden.berring.se` kör `2000afb` (kontrollerat 2026-12-15). Utvecklingsläget är av, backup-provet mot S3
  är godkänt och disken är utökad; kvar för Joel är tokenbytet (`A14`) och valet om auto-uppdateringen.

## Nu: vägen från skiss till rapport (skyfall och dagsljus först)

| # | Uppdrag | Vem | Status |
| --- | --- | --- | --- |
| 1 | `B3` Utse extern granskare och skicka granskningspaketet (`docs/validering/granskningspaket-skyfall-dagsljus/`) | Joel | väntar |
| 2 | Radiance `rtrace` på Haga mot gränserna från 2026-12-04 — del av `J1`/Uppdrag 8. Med närfält mot fotavtrycken och utan K11-punkter under 1 m över marken (2026-12-15): VSC max `0.8627980159296733`, MAE `0.14466898078992163` procentenheter, `komplett_a13_uppfylld = true` (granskningspaketets README 5.5) | agent | **klar** |
| 3 | SMHI 2026 10 m: hämta referensrastret lokalt och kör `tools/jamfor_smhi_skyfall.py --profil smhi_lik` (`T09b`) | Joel hämtar data, agent kör | väntar |
| 4 | Göteborgsgeografin: rättningarna (NMD-grönytor, Lindholmens vattenmask, kontrollpunkter) finns i koden sedan 2026-12-03. Haga och Guldheden är omkörda i alla tre profiler (2026-12-13, `E4-OMKORNING-2026-12-13.md`), Lindholmen i `mike21_matchad`. Lindholmen `konservativ` och `smhi_lik` hoppas över (Joel 2026-12-14) och ligger kvar märkta som ej omkörda. Servern har nya versioner (`goteborg-test@v10`, `goteborg-lindholmen@v4`, `goteborg-guldheden@v6`, 2026-12-15) | agent | **klar** |
| 5 | Mänskliga stickprov (`A12`) och beslut om första `skiss → rapport` (därefter `R3` formell rapport, `R5` export och arkiv) | Joel | väntar på 1–4 |

## Sedan: drift och skarp körning

| Uppdrag | Innehåll | Status |
| --- | --- | --- |
| Driftpunkter på servern | Kvar: `A14` tokenbytet (superadmin-tokens) och val om auto-uppdateringen. Utvecklingsläget av, backup-provet mot S3 godkänt och disken utökad (kontrollerat 2026-12-15, `STATUS.md`) | väntar (Joel) |
| `S5k` arbetare, fas 3 | Provisionering hos Hetzner och skarp `>12 M`-cellers uppströmsförberäkning mot live-arbetare (API, budgettak och avstämning finns på `main`, `FLODEN_ARBETARE_AKTIV=0`) | redo efter Joels klartecken |
| `S6` mätning | Tid, minne och disk per ruta för `goteborg-test` på servern | redo |
| `S7`, `S8` | Hägersten-Älvsjö med Skärholmen, sedan hela Stockholm; väntar på `B2` (bisyssla och stängd baskarta) | väntar |

## Parkerat (rörs inte utan Joels klartecken)

| Uppdrag | Innehåll | Status |
| --- | --- | --- |
| `J1` jämförelseprov | Samma fall i Floden och ett referensverktyg per ämne (förslag; dagsljus mot Radiance ingår i *Nu* punkt 2) | väntar |
| Buller `B4`, `B7`, `B10`–`B13` | Nord2000 grupp N (Uppdrag 1–2 blockerade: `VTT-R-02530-06` saknas, tolkningsfrågor till Kunskapscentrum om buller), snabbkärna, rapport, jämförelse; flernivåskissen (#284, #288) är klar | blockerad |
| Luft `L-b`, `L-c`, `L-h` | GPU-körning (i webbläsaren sedan #306; mätning på riktigt grafikkort och serverns GPU-arbetare återstår), vindtunnelvalidering mot CEDVAL-data, mätstationer | väntar |
| Dagsljus fas 5 | Dagsljusfaktor i typrum och reflekterat ljus | väntar |
| Ekologi, nästa steg | NMD, VMI och trädlager mot riktiga filer; Stockholms biotopdatabas | väntar |
| `S6d`, `S9`, `S10` | Demoläge, GPU-klass, kvoter per konto | väntar |
| `M7` | Ledningsnät i 1D (SWMM) och radarnederbörd | senare |
| OAuth för Claude-appen | Flödet stannar efter godkännandet; personlig MCP-token fungerar (`docs/KOM-IGANG.md`) | parkerat 2026-11-23 |
| Surrogatmodulen | `src/surrogat/` är inte inkopplad; frysningen som höll den utanför är hävd | parkerat |

## Klart

Kort sammandrag; beskrivningar, mätvärden och PR-listor står i arkivet och i `STATUS.md`.

| Etapp | PR:er | Status |
| --- | --- | --- |
| Grund och kärna (M0–M6, M8, M10): markmodell, sänkgraf, dynamik, 2D/hybrid, före/efter, ruttanalys, gemensam kärna K20–K22, dagsljus fas 1–1b | se arkivet | **klar** (syntetiskt; verkligt provområde väntar) |
| Drift: konton, server, inloggning, backup (`D1`, `S1`–`S4`, `E1`, `E2`), MCP på servern (`R0`–`R2`, `R4a`) | se arkivet | **klar** |
| Webben, ritverktyget och UX (`U1`–`U7`, `R1`–`R8`, `S5b`, `S5c`) | se arkivet | **klar** |
| Import av detaljerade 3D-modeller (Rhino `.3dm`, glTF, OBJ, zip) till byggnader, terräng och träd, via `tools/importera_3d.py` (Joel 2026-12-15) och i webben under *CAD / BIM / 3D* med lagerroller och georeferens (Joel 2026-12-16); bearbetad terräng som markyta i förslaget med skarv mot befintlig mark (Joel 2026-12-16) | se `STATUS.md` 2026-12-15 och 2026-12-16 | **klar** |
| Uppdrag 3–7, 9–11, 13–21 (marknadsglapp, P0-buggar, UTCI, GYF, CAD/BIM, serveroptimering) | #124–#186 | **klar** |
| Förbättringsplanen 2026-11-29 (`057ac76`), Etapp 1A–3B och 5 | #213–#219 | **klar** |
| Förbättringsplanen, Etapp 4 (lika-mot-lika, Radiance, granskningspaket) | #217 | kod klar; skarp jämförelse är *Nu* punkt 2–4 |
| **Etapp 6A** (en sanningskälla, tunna CLI) | `#220` | **klar** |
| **Etapp 6B** (stora filer under 2 000 rader) | `#221` | **klar** |
| Åtgärdsplanen 2026-12-03, etapp 0–3 | #255–#261, #263, #268, #271–#278 | **klar** |
| Åtgärdsplanen, etapp 4 (förhandsgranskning kalibrerad, serverns faktor, 2-termsmodell för dagsljus) | #274, #280, #282 | **klar** |
| Spår B (snabbskiss i webbläsaren, K51, WebGPU under 10 s) | #265, #266, #286 | **klar** |
| Spår C del 1–2 (arbetare vid behov, HTTPS-pull, budgettak 10 euro/månad) | #262, #283 | **klar**; fas 3 under *Sedan* |
| Spår P (tillrinning uppströms, K52, etapp 5) | #267, #269, #270, #285 | **klar** |
| Flernivå-buller (`buller.skiss`, `buller.hybrid`, växel, snabbläge) | #284, #288 | **klar** (skiss) |
| Hjälp i Floden (`#/hjalp`, `docs/HJALP.md`, MCP `hjalp`) | #232 | **klar** |
| A13-gränser enligt 2026-12-04-beslutet | #287 | **klar** |
| Vind räknad i webbläsaren (KL3, WebGPU, sammanslagen LBM-kärna; beslut 2026-12-16) | #306 | **klar** (skiss; inte mätt på riktigt grafikkort) |

## Hur en agent väljer arbete

1. Läs `AGENTS.md` (regler och stoppvillkor) och den här filen.
2. Ta en rad med status `redo` ovan. Är det oklart om den rör en öppen punkt i `docs/VANTAR-PA-JOEL.md`: fråga först.
3. Uppdragsbeskrivningar finns i `tasks/` och, för äldre uppdrag, i arkivet.
4. Avsluta med en post i `STATUS.md` och uppdatera raden här.
