# Arkitektur och systemdesign

**Senast uppdaterad:** 2026-11-29 (gäller `main` @ `057ac76`, efter PR `#213–#221` + Våg 4-härdning)

## 1. En sanningskälla (`A17`)

**Git-repots `docs/` är enda sanningskälla** för arkitektur, kontrakt (`docs/DATAKONTRAKT.md`), beslut (`docs/BESLUT.md`), validering (`docs/VALIDERING.md`), drift (`docs/DRIFT.md`) och öppna människobeslut (`docs/VANTAR-PA-JOEL.md`).

- **Google Drive** används enbart som arkiv för lokala källor och färdiga skarpa rapporter — inte som parallell `PLAN.md`/`STATUS.md`.
- **Claude-projektet** ska enbart bära den korta kanoniska pekaren i [`docs/CLAUDE-PROJEKT-PEKARE.md`](CLAUDE-PROJEKT-PEKARE.md) i stället för egna kopior av systemdesign eller metodstatus.
- **Metodstatus:** Samtliga **16 av 16 metoder** i [`data/mcp/metodstatus.toml`](../data/mcp/metodstatus.toml) har status **`skiss`** (`0` metoder har `rapport`-status). Bullerkärnan har `nord2000_konform = False` och formella bullerrapporter är spärrade. Klassning till `rapport` sker enbart genom Joels beslut efter extern fackgranskning (`B3`, `docs/VANTAR-PA-JOEL.md`).

---

## 2. Idé och ärlig arkitekturgräns (`A22`, fynd `F20`)

Tidigare systemdesignskisser beskrev samtliga miljöämnen som transportproblem över en och samma geometri. Verkligheten i det som är byggt — och det som ska styra all fortsatt planering — är snävare och tydligare:

### Vad som faktiskt delas mellan alla ämnen

Det **gemensamma lagret** i Floden består av fyra delar:

1. **Geografi och K1 v2-rutor (`K46`, `K1/v2`):** Versionerade, innehållsadresserade geografier (`<id>@vN` efter godkänd kvalitetsgrind `A6`, utkast i `<id>@utkast` enligt `A7`), med `500 × 500 m` rutor i SWEREF 99 18 00 (`EPSG:3011`) och höjder i RH 2000 (`terrang.tif`, `mark.tif`, `markslag.tif`, `osakerhet.tif`, `byggnader.gpkg`, valfri `vegetation.tif`, samt förberäknad K2-sänkgraf och komprimerade horisontprofiler enligt `A20`).
2. **Scenarier och ritlager (`K9`, `K50`):** Projektet är låst till en geografiversion + `geografi_manifest_sha256` och kan flyttas aktivt till ny version med deterministisk nuläges-diff (`A8`, `floden projekt flytta`), medan ritade förslag i K50 (`byggnad`, `mark`, `hardgjord`, `vegetation`, `vatten`, `brytlinje`, `oppning`) bevaras.
3. **Fråge-, kör- och cachelager (`K0`, `K20–K22`):** Deterministiska TOML-frågor (projektbundna grundfrågor utan dubbletter, `F21`), förhandsnekande körplan (`A9`), atomiska delresultat per jobb vid tidsgräns (`A10`) och innehållsadresserad cache med `run.json`-manifest.
4. **Rapport-, kontroll- och MCP-lager (`K30–K33`, `K38`):** Språkmodellen äger aldrig ett tal. Varje tal är en belagd platshållare som fylls av Floden och kontrolleras deterministiskt före export till PDF och Word (rapportmall v2 / C5 med separat Teknisk bilaga), bakom K38-öppenhetskontroll, hashkedjad körlogg och begränsade MCP-tokens (`omfang: lasare | utredare | superadmin`, `A14`).

### Vilka ämnen som klarar sig på enbart K1-rutor — och vilka som är egna datakedjor

| Ämne | Klarar sig på enbart K1-rutor? | Egna källor och indata utöver K1 v2 | Egen validering (status) |
| --- | --- | --- | --- |
| **Skyfall** (`vatten.*`) | **Ja** *(regn och valfria förlustparametrar anges som frågeparametrar; 1D-ledningsnät ej kopplat)* | Regnserie/IDF (`K4`), ev. förlust-/avtappningsparametrar (`K5`) | Testsvit `18/18`, Hunter `D1`, lika-mot-lika MIKE 21 / SMHI 10 m (`A1`) — fortsatt **`skiss`** |
| **Dagsljus & sol** (`dagsljus.*`) | **Ja** | Solposition (NOAA/Meeus), datum och brukstidsfönster | Grupp E `7/7`, Radiance `rtrace` (`A5`, `.rad`-export verifierad, skarp `rtrace` återstår) — fortsatt **`skiss`** |
| **Buller** (`buller.nord2000`) | **Nej** — egen datakedja | Vägnät + trafikmängder (ÅDT, tung andel, hastighet via Trafikverket NVDB / kommunal trafikfil i `lager.trafik`, aldrig påhittat ÅDT), markimpedans (`data/markklasser.toml`), väderklasser för årsmedel (`VTT-R-02530-06`) | Officiella RL 18-18 (grupp N: `57/80` godkända, `15` utreds, `4` underkända, `4` ej körbara), **`nord2000_konform = False`**, rapport spärrad — **`skiss`** |
| **Luft** (`luft.halt`, `luft.vindkomfort`, `luft.mkn`) | **Nej** — egen datakedja | Vägnät/emissioner, väder/vindros (SMHI MetObs/STRÅNG), urban bakgrundshalt (SMHI/Göteborg i `lager.vader_luft` eller explicit extern CSV + `bakgrund_ug_m3`) | Analytiska `L1–L8`, CEDVAL A1-1-ramverk (`jamford_mot_vindtunnel_data = False`), mätstationer (`L-h`) återstår — **`skiss`** |
| **Ekologi & GYF** (`ekologi.*`, `gyf`) | **Nej** — egen datakedja | Marktäcke i 10 m-rutor (NMD), våtmarksdata (VMI), skyddad natur/N2000 (Naturvårdsverket), nyckelbiotoper/sumpskog (Skogsstyrelsen), publika artfynd med OSL-spärr (SLU Artdatabanken SOS), trädlager, artprofiler (`K44`), kommunala GYF-vikter (`data/gyf/profiler.toml`) | Analytiska `G1–G7`, handräkning GYF; saknar fältvalidering och Circuitscape/Conefor-jämförelse (`J1`) — **`skiss`** |
| **Termiskt mikroklimat** (`mikroklimat`) | **Nej** — kräver väderdata utöver K1 SVF/skugga | Temperatur, relativ luftfuktighet, vindhastighet, direkt/diffus solstrålning (SMHI MetObs/STRÅNG) | UTCI mot `UTCI_a002.f90` (`6,82e-13 °C`), $T_{\text{mrt}}$ svartkropp; saknar SOLWEIG/UMEP- och fältvalidering — **`skiss`** |

**Konsekvens för planering:** Ett nytt miljöämne är inte "en ny lösare ovanpå rutorna", utan en **egen fullständig datakedja** med egna källor, egen felhantering, egna öppna/stängda dataklasser och egen extern validering. Skyfall och dagsljus prioriteras först mot oberoende fackgranskning (`B1`, `B3`).

---

## 3. Faktisk teknikstack och bortvalda vägval

### Det som faktiskt är byggt och i drift

| Lager | Faktisk implementation i repot |
| --- | --- |
| **Dataflöden, kärna, API, MCP, rapporter** | **Python 3.11–3.13** (`numpy`, `rasterio`, `pyproj`, `shapely`, `geopandas`, `scipy`, `pillow`, `reportlab`, `python-docx`, `uvicorn`, `mcp`). |
| **Heta beräkningskärnor i Rust** | Två egna Rust-kärnor byggda i CI och `Dockerfile`: **`rust/sankgraf_karna`** (zero-dependency sänkgraf, `16,3–18,3 B/cell`) och **`rust/tvad_karna`** (2D lokal tröghet med kantkonsistent hastighet, 1D-rännstenskoppling och massbevarande uppströms randinflöde `Q(t)`). |
| **Webbklient** | **TypeScript + Vite + MapLibre GL + Three.js** (`webb/`), C5-profil med lokalt inbäddade typsnitt (`@fontsource`, inga externa typsnittsanrop). |
| **Format och kontrollsummor** | **GeoTIFF / ZSTD-COG**, GeoPackage (`.gpkg`), Parquet/`.flsg`/`.npz`, JSON/TOML och **SHA-256** (`K0`, `K1 v2`, `K2`, `K46`, `K50`). Koordinatsystem internt: **SWEREF 99 18 00 (`EPSG:3011`)**, höjder i **RH 2000**. |
| **Lagring och drift** | Ensam CPU-VPS hos Hetzner (**CX23**, 4 GB RAM, `floden.berring.se`) bakom Caddy, med barnprocessisolering (`FLODEN_EXEKUTOR=process`), RSS-/tidsvakt, in-container `AutoDiskStadare`, SQLite kontodatabas med timvis backup + återläsningsprov (`floden konto verifiera-backup --s3`), samt **Hetzner Object Storage S3 i region `nbg1`** (`https://nbg1.your-objectstorage.com`) för förberäknade rutor, backup och valfri bakgrundsarbetare (`floden-arbetare`, `--profile arbetare`). |
| **GPU (valfritt, inget krav)** | Systemet kör fullt ut på **CPU utan GPU**. Valfri CuPy/CUDA-acceleration (`floden forberakna`, `floden drift arbetare --enhet cuda`) och experimentellt WebGPU-prov i webbläsaren finns som frivilliga tillägg men är inget driftskrav. |
| **Licens** | `GPL-3.0-or-later AND MIT`: kärnan är **GPL v3** (SFINCS-härledd 2D-hydraulik med källhänvisning), medan `src/luft/` är **MIT** utan GPL-importer (kontrolleras av `tests/gemensamt/test_paketgranser.py`). |

### Bortvalda förslag ur tidiga systemdesignskisser (`docs/BESLUT.md` 2026-11-21)

Följande tekniker förekommer i äldre, inaktuella skisser utanför repot men **används inte** i Floden:

- **JAX** — bortvalt (Python/NumPy + Rust-kärnor används i stället).
- **Zarr** — bortvalt (ZSTD-komprimerade COG-GeoTIFF, `.flsg`, `.npz` och GeoPackage används i stället).
- **BLAKE3** — bortvalt (SHA-256 används konsekvent i alla kontrakt och manifest).
- **GPU-krav för drift** — bortvalt (basservern och kärnan är CPU-först med Rust-kärnor och lokal/S3-förberäkning).

---

## 4. Data- och beräkningsflöde

```
Öppna (eller lokalt avgränsade) källor: laser/DTM, byggnader, vattenytor + ev. domänspecifika källor
        │
        ▼
Geografi (K46): mappa till utkast → kvalitetsgrind (A6: 0 NaN + röktest) → förberäkna K2-sänkgraf & horisont (A20)
        │  floden geografi publicera <id> (A7: skapar oföränderlig vN, arkiverar föregående)
        ▼
Projekt (låst till geografi@vN + manifest_sha256; aktiv flytt med diff via floden projekt flytta, A8)
        │  ◄── Ritlager / Planscenario (K50 / K9)
        ▼
Fråge- och körlager (K20–K22): förhandsgranskning (A9) → atomiska delresultat (A10) → lokal/S3-cache
        ├──► Skyfall: sänkgraf (Rust/Python) · händelsestyrd dynamik · 2D lokal tröghet + Q(t) + rimlighetsvakter (Rust/Python)
        ├──► Dagsljus & sol: förberäknad horisont · SVF · VSC · soltimmar · skuggmask
        └──► Övriga skisskedjor (egna datakällor): buller.nord2000 (spärrad rapport) · luft · ekologi/GYF · mikroklimat
                │
                ▼
Resultat (K6/K11/K40–K45 + run.json) ──► Webb (Steg 2, inkl. tröskelläge ≥ 20 cm) & Rapport (mall v2, beläggskontroll, PDF/Word) & MCP
```

All koppling mellan lager sker via filkontrakten i [`docs/DATAKONTRAKT.md`](DATAKONTRAKT.md). Paketgränserna (`src/luft/` MIT, baslagret `gemensamt`, ingen korsimport mellan domäner, CLI `floden` som toppnod) verifieras automatiskt i `tests/gemensamt/test_paketgranser.py`.

---

## 5. Moduler i `src/` och `rust/`

| Modul / paket | Roll | Centrala kontrakt | Språk |
| --- | --- | --- | --- |
| `src/geografi/`, `src/kommuner/`, `src/lantmateriet/`, `src/data_inlasning/` | Mappning av geografier, kvalitetsgrind (`A6`), utkast/publicering (`A7`), planering, förberäknad K2/horisont (`A20`), kommun- & API-inläsare | `K1 v2`, `K46`, `K38` | Python |
| `src/markmodell/`, `src/lapp/` | Markmodellrutor, brytlinjer/öppningar, lappar och CAD/BIM-import/export (GPKG/DXF/LandXML/IFC/OBJ/GLB) | `K1 v2`, `K3`, `K9`, `K50` | Python |
| `src/sankgraf/`, `rust/sankgraf_karna/` | Sänkhierarki, slutsänkor, persistens, takvatten och bifurkationer | `K2/v1–v2` | Python + Rust |
| `src/dynamik/`, `src/mark_forluster/`, `src/tvad/`, `rust/tvad_karna/`, `src/vatten/` | Statisk fyllning, händelsestyrd dynamik, 2D lokal tröghet (kantkonsistent hastighet, 1D-rännsten, uppströms `Q(t)`), förluster och rimlighetsvakter (`A2`) | `K4`, `K5`, `K6`, `K40` | Python + Rust |
| `src/dagsljus/`, `src/mikroklimat/` | Horisontprofiler, SVF, VSC, soltimmar, skuggmask samt termiskt mikroklimat (UTCI/$T_{\text{mrt}}$, `skiss`) | `K11`, `K41` | Python |
| `src/buller/`, `src/luft/`, `src/ekologi/` | Domänspecifika skisskedjor med egna indata: Nord2000 (`nord2000_konform = False`), LBM-LES/MKN (`MIT`), konnektivitet & GYF | `KB1–KB4`, `K43–K45`, `K47` | Python |
| `src/karna/`, `src/drift/`, `src/gemensamt/` | Beräkningsgraf, körplan med förhandsnekande (`A9`) & delresultat (`A10`), resultatcache, S3/lokal lagring, bakgrundsarbetare & diskstädning | `K0`, `K20–K22`, `K37` | Python |
| `src/rapport/`, `src/floden_mcp/`, `src/konto/` | Rapportmall v2 (PDF/Word + Teknisk bilaga), beläggskontroll, konton/RBAC/backup (`A15`) och MCP med begränsade tokens (`A14`) | `K30–K33`, `K38` | Python |
| `src/webb/`, `webb/`, `src/floden/` | Acykliskt uppdelat HTTP/ASGI-API (`api.py`, `api_analys.py`, `api_gemensamt.py`, `api_simulering.py`, `api_projekt.py`, `api_http.py`, alla `< 2 000` rader, `#221`), projektflytt (`A8`), tröskelanalys (`≥ 20 cm`), 3-stegs webbklient i C5 (`arbetsyta*.ts`, alla `< 2 000` rader) och CLI (`floden`, `#220`) | API + K50 | Python + TypeScript |

---

## 6. Repo-struktur och viktiga dokument

```
floden/
  AGENTS.md                  Regler för AI-agenter (inkl. tvåhandsprincip A12)
  PLAN.md                    Aktuell färdplan och lägesbild
  STATUS.md                  Kronologisk mät- och ändringslogg
  docs/
    ARKITEKTUR.md            Denna systemdesign (enda sanningskälla, A17/A22)
    BESLUT.md                Fattade och öppna arkitekturbeslut (ändras bara av Joel)
    CLAUDE-PROJEKT-PEKARE.md Kort kanonisk pekare att klistra in i Claude-projektet
    DATAKONTRAKT.md          Samtliga fil- och API-kontrakt (K0–K50)
    DRIFT.md                 Serverdrift på floden.berring.se (CX23, S3 nbg1, backup, A14)
    GRENSTADNING.md          Klassad fjärrgreninventering för godkännande (A18)
    VALIDERING.md            Testsvit, förhandsgränser A13 och tvåhandsprincip A12
    VANTAR-PA-JOEL.md        Samlat beslutsunderlag för veckovist beslutspass (A19)
    validering/granskningspaket-skyfall-dagsljus/   Externt granskningspaket ("person X")
  src/                       Python-paket per modul
  rust/                      Rust-kärnor (sankgraf_karna, tvad_karna)
  webb/                      TypeScript-webbklient (Vite + MapLibre + Three.js)
  tests/ & testsvit/         Enhets-, E2E- och fysikfacittester
  data/                      Öppna konfigurationer (kommuner, regn, metodstatus, GYF)
```
