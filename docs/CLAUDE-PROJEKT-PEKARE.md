# Floden – kanonisk pekare för Claude-projektet (`A17`)

*Klistra in den här filen i Claude-projektet och ta bort de 8 äldre projektdokumenten (`design/floden-systemdesign.md`, `design/rapporter-och-mcp.md`, `design/server-och-drift.md` m.fl. som innehöll bortvalda JAX/Zarr-förslag och felaktig rapportstatus).*

---

## 1. Enda sanningskälla

**Git-repot `joelberring/floden` (`main`) är enda sanningskälla.** Läs alltid aktuell kod och dokumentation direkt från repot eller via MCP — utgå aldrig från äldre minnesbilder, gamla Drive-kopior eller äldre projektdokument.

| Behov | Kanonisk fil i repot |
| --- | --- |
| Regler för agenter & tvåhandsprincip (`A12`) | `AGENTS.md` |
| Systemdesign och faktisk teknikstack (`A22` / `F20`) | `docs/ARKITEKTUR.md` |
| Fattade beslut (ändras bara av Joel) | `docs/BESLUT.md` |
| Kontrakt (`K0–K50`, `KB1–KB4`) | `docs/DATAKONTRAKT.md` |
| Validering, facit och låsta godkännandegränser (`A13`) | `docs/VALIDERING.md` |
| Externt granskningspaket för skyfall & dagsljus ("person X") | `docs/validering/granskningspaket-skyfall-dagsljus/README.md` |
| Metodstatus (`skiss` vs `rapport`) | `data/mcp/metodstatus.toml` |
| Serverdrift (`floden.berring.se`, CX23, S3 `nbg1`, backup, token `omfang`) | `docs/DRIFT.md` |
| Öppna beslut som bara Joel kan ta (`A19`) | `docs/VANTAR-PA-JOEL.md` |
| Aktuell plan och mätlogg | `PLAN.md` och `STATUS.md` |

Google Drive används enbart som **arkiv** för källor och färdiga skarpa rapporter.

---

## 2. Faktisk nulägesbild (2026-11-29, `main` @ `057ac76`)

- **Metodstatus:** Samtliga **16 av 16 metoder** i `data/mcp/metodstatus.toml` har status **`skiss`** (`0` har `rapport`-status). Ingen metod får klassas som `rapport` utan extern fackgranskning ("person X") och Joels uttryckliga beslut. `nord2000_konform = False` (formella bullerrapporter spärrade).
- **Faktisk teknikstack:** Python (`3.11–3.13`) + två egna Rust-kärnor (`rust/sankgraf_karna`, `rust/tvad_karna`) + TypeScript/Vite/MapLibre/Three.js (`webb/`) + ZSTD-COG/GeoTIFF/GeoPackage/SHA-256 (`K1 v2`, `K46`, `K50`) + Hetzner CX23 (CPU-först, inget GPU-krav) + Hetzner Object Storage S3 i region **`nbg1`**. **JAX, Zarr och BLAKE3 är bortvalda sedan 2026-11-21** (`docs/BESLUT.md`).
- **Ärlig arkitekturgräns (`F20` / `A22`):**
  - Det gemensamma lagret är **K1-rutor (`K46`), K50-scenarier, frågelager (`K20–K22`) och rapportlager (`K30–K33`)**.
  - Bara **skyfall** och **dagsljus** klarar sig på enbart K1-rutorna.
  - **Buller**, **luft** och **ekologi** är egna fullständiga datakedjor med egna källor och indata (vägar/ÅDT, väder/emissioner/urban bakgrund, NMD/VMI/Naturvårdsverket/Skogsstyrelsen/SLU) och egen extern validering.
- **Grundregler som alltid gäller:**
  1. **Fysiken är facit, AI är verktyg.** Hitta aldrig på och uppskatta aldrig ett tal som visas för en användare.
  2. **Tvåhandsprincip (`A12`):** Teknisk granskning görs av en annan modellfamilj utan tillgång till författarens körlogg/arbetsmapp + mänskliga stickprov av Joel. **Procentbetyg typ *"GODKÄND (100 %)"* är förbjudna.**
  3. **Dataskydd (`K38`):** Inga personuppgifter och inga stängda kommunala data (t.ex. Stockholms 3D-baskarta, skyddsklassade ledningsdata) till externa AI-tjänster eller i git.
  4. **Agenter har begränsad MCP-token:** Normalläge för anslutna agenter är `omfang="utredare"` (aldrig `utv_*`-verktyg) och `FLODEN_MCP_UTVECKLINGSLAGE=0`.
  5. **Fråga Joel innan beslut som väntar på människa:** Se `docs/VANTAR-PA-JOEL.md`.
