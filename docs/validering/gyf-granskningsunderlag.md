# Granskningsunderlag: Kommunala GYF-profiler (`data/gyf/profiler.toml`)

- **Författare:** AI-agent (`mellanskikt`, bas `0366b5c`, 2026-12-03)
- **Granskare:** Ej granskat ännu — ska granskas av oberoende modell av annan leverantör (utan tillgång till författarens körlogg/arbetsmapp)
- **Stickprov (människa):** Ej utfört ännu (Joel — 10-minuters genomgång nedan)

> **Metodstatus (oförändrad):** Samtliga profiler i `data/gyf/profiler.toml` (och metoden `ekologi.gyf` i `data/mcp/metodstatus.toml`) har status **`skiss`**. Filens kontrollsumma (SHA-256) vid denna granskning är:
> `9a86d16cf31481ff1c397538956307d95ff41c43d31be5788758d642d13925d5`
> Inga procentbetyg används (`docs/VALIDERING.md`, `A12`).

---

## 1. Syfte och snabb översikt (10-minutersbeslut för Joel)

Detta underlag listar **varje riktmärke, delfaktorvikt, tilläggsfaktor och K1-mappning** i `data/gyf/profiler.toml` (`format = "floden-gyf-profiler/v1"`, `version = "1.0.0"`) tillsammans med kodkontroller i `src/ekologi/gyf.py`. Varje siffra är märkt med exakt källstatus ur filens `typ`-fält:

- **`kalla`** — värde direkt hämtat ur kommunal GYF-tabell/vägledning.
- **`schablon`** — förenkling/sammanvägning av kommunal modell för raster- och K50-indata (t.ex. jorddjupsintervall eller m²-omräkning av träd).
- **`skissval`** — eget värde i Floden där entydig rad saknas i kommunens grundtabell.

### Fördelning av källstatus över alla 45 vikter (`10` delfaktorer + `5` tilläggsfaktorer × `3` kommuner)

| Profil | Version | Riktmärke | Delfaktorer: `kalla` / `schablon` / `skissval` | Tilläggsfaktorer: `kalla` / `schablon` / `skissval` | Totalt `kalla` av 15 |
| --- | --- | ---: | :---: | :---: | :---: |
| `stockholm` | `2026.1-skiss` | `0.60` | `3` / `6` / `1` | `0` / `5` / `0` | `3` |
| `goteborg` | `2026.1-skiss` | `0.60` | `1` / `8` / `1` | `0` / `5` / `0` | `1` |
| `malmo` | `2026.1-skiss` | `0.60` | `7` / `2` / `1` | `0` / `5` / `0` | `7` |
| **Summa** | — | — | **`11` / `16` / `3`** | **`0` / `15` / `0`** | **`11` av `45`** |

---

## 2. Sex punkter som kräver Joels ställningstagande före godkännande

1. **Göteborgs riktmärke (`0.60`) stämmer inte med Göteborgs viktskala (VIKTIGAST):**
   - I Göteborgs modell värderas yttyper som medelvärde över sex miljöutmaningar (`vegetation_mark = 0.55`, `skog_naturmark = 0.85`).
   - Enligt `anmarkning` i `profiler.toml` använder Göteborgs Stad stadstypsberoende riktmärken (`0.25` mycket tät stad, `0.35` relativt tät, `0.45` gles bebyggelse, `0.55` park).
   - **Uppmätt effekt:** En tomt med 100 % öppen gräsyta (`K1 = 4`) får **`GYF = 0.55`** i `goteborg`-profilen och **underkänns** mot nuvarande `riktmarke = 0.60` (`uppfyller_mal = False`, `saknas_till_mal_m2 = 5.0 m²` per `100 m²`).
   - **Beslut för Joel:** Behåll enhetligt `0.60` med skarp varning, eller byt förval i `goteborg` till t.ex. `0.35` (relativt tät stad) / `0.45` (gles bebyggelse)?
2. **Stockholms gröna tak (`gront_tak = 0.40`) antar tjockt substrat (`300–600 mm`):**
   - K1 v2 skiljer inte på substratdjup (`K1 = 3` = grönt tak). I Stockholms officiella Excel-mall ger tunna sedumtak (`50–120 mm`, vanligast i nyproduktion) **`0.10`**, medeltjocka (`120–300 mm`) **`0.30`** och djupa (`300–600 mm`) **`0.40`**.
   - Nuvarande schablon `0.40` överskattar alltså tunna sedumtak med en faktor 4.
   - **Beslut för Joel:** Ska förvalet för okänt substratdjup i `stockholm` sänkas konservativt (t.ex. `0.10` eller `0.30`), eller ska `gront_tak` delas upp i K50 (`gront_tak_tunt` / `gront_tak_djupt`)?
3. **Växtbädd på bjälklag (`vaxtbadd_bjalklag`):**
   - Stockholm (`0.80`, antar `600–800 mm`), Göteborg (`0.50`, schablon), Malmö (`0.70`, direkt ur 2014 års tabell för `200–800 mm`; `≥ 800 mm` ger `0.90`).
   - **Beslut för Joel:** Godta dessa mellanschabloner för K50-överlagringen, eller kräva angivet jorddjup vid skarpa ärenden?
4. **Samtliga 15 tilläggsfaktorer är `schablon` utan kommunspecifika tak/räkneenheter:**
   - **Stockholm:** officiell mall viktar träd per **stamomkretsklass och styck** (ej per m² krontäckning) och tillämpar **balanskrav** mellan ekosystemtjänster (ofta `60 %`).
   - **Malmö:** officiell 2014-tabell ger stora träd fasta schablonareor (t.ex. `25 m²` ekoeffektiv yta för fullvuxet träd `> 18 m`) och sätter ett **areatak** på avvattning till grönska (högst lika med markgrönskans yta).
   - **Göteborg:** officiell modell tillåter lokal viktning mot enskilda miljöutmaningar och trafiknivå.
   - **Beslut för Joel:** Är enhetlig m²-modellering acceptabel så länge status är `skiss` och begränsningen redovisas i rapporten?
5. **`berg_i_dagen` (`K1 = 6`) är ett eget `skissval` i alla tre profiler (`0.20` / `0.15` / `0.20`):**
   - Saknar entydig rad i kommunernas grundtabeller; bör bekräftas eller sättas till `0.00` om konservativ tolkning önskas.
6. **Stäm av mot senaste publicerade kommunala Excel-mallar (TODO):**
   - Nuvarande värden bygger på handböcker/översikter (`tillstand.stockholm`, `goteborg.se`, `malmo.se` 2014, `gronytefaktor.se`, `boverket.se`), inte rad-för-rad-import av kommunernas senaste `.xlsx`-mallar.

---

## 3. Riktmärken och profilmetadata

| Profil-id | Kommun | Riktmärke | Källstatus för riktmärke | Källhänvisning i `profiler.toml` | Öppna avvikelser mot kommunal mall |
| --- | --- | ---: | --- | --- | --- |
| `stockholm` | Stockholm | `0.60` | **Källbelagt för normalfall** (`50–70 %` bebyggd kvartersmark) | Stockholms stad (Exploateringskontoret & SBK), GYF-handbok / Norra Djurgårdsstaden; `tillstand.stockholm` | Saknar jorddjupsklasser, träd per stamomkrets och `60 %`-balanskrav. |
| `goteborg` | Göteborg | `0.60` | **Schablon / avviker från källa** (officiell modell: `0.25 / 0.35 / 0.45 / 0.55` per stadstyp) | Göteborgs Stad (SBK / PoNF), GYF i Göteborg; `goteborg.se`, `boverket.se` | `0.60` ligger över högsta officiella riktmärket (`0.55` park); saknar lokal utmaningsviktning. |
| `malmo` | Malmö | `0.60` | **Källbelagt för klassiskt riktmärke** (Bo01 / Västra Hamnen, rev. 2014) | Malmö stad (SBK), GYF för kvartersmark (2014); `malmo.se` | Saknar fasta m² per träd och areatak för avvattning till grönska. |

Samtliga profiler har identisk K50-överlagringsprioritet (`overlagring_prioritet`, högst först):
`regnbadd > vattenyta > vaxtbadd_bjalklag > gront_tak > genomslapplig > skog_naturmark > vegetation_mark > berg_i_dagen > hardgjord > byggnad_tak`.

K1-kod `0` (`okänt`) är **avsiktligt omappad** i alla tre profiler och flaggas alltid i `flaggad_area_m2`, `okanda_koder` och `varningar` med bidrag `0.0`.

---

## 4. Fullständig tabell: Delfaktorer (grundyta, 10 per profil)

| Delfaktor-id | K1-kod(er) | Stockholm (vikt & typ) | Göteborg (vikt & typ) | Malmö (vikt & typ) | Källnotering / TODO |
| --- | :---: | :---: | :---: | :---: | --- |
| `skog_naturmark` | `5` | `1.00` (`schablon`) | `0.85` (`schablon`) | `1.00` (`kalla`) | **Sthlm:** konservativ utan fältinventering (högkvalitativ naturmark kan ge `> 1.0`). **Gbg:** oviktat 6-utmaningsmedel. **Malmö:** markgrönska på naturlig jord = `1.0`. |
| `vegetation_mark` | `4` | `1.00` (`kalla`) | `0.55` (`schablon`) | `1.00` (`kalla`) | **Sthlm & Malmö:** `1.0` direkt ur källa. **Gbg:** avrundad från `~0.54` (oviktat medel över 6 utmaningar). |
| `vaxtbadd_bjalklag` | `[]` (K50) | `0.80` (`schablon`) | `0.50` (`schablon`) | `0.70` (`kalla`) | **Sthlm:** schablon för `600–800 mm`. **Gbg:** schablon. **Malmö:** exakt för `200–800 mm` (`≥ 800 mm` = `0.90`). Kräver K50-överlagring (ej i K1). |
| `gront_tak` | `3` / K50 | `0.40` (`schablon`) | `0.35` (`schablon`) | `0.60` (`kalla`) | **Sthlm:** avser `300–600 mm` (OBS: `50–120 mm` = `0.10`, `120–300 mm` = `0.30`). **Gbg:** schablon. **Malmö:** exakt för `80–200 mm` (`40–80 mm` = `0.40`). |
| `vattenyta` | `8` / K50 | `1.00` (`schablon`) | `0.65` (`schablon`) | `1.00` (`schablon`) | Avser permanent biologiskt tillgänglig vattenyta; K1-kod `8` skiljer ej anlagd damm från övrigt vatten. |
| `regnbadd` | `[]` (K50) | `1.00` (`schablon`) | `0.75` (`schablon`) | `1.00` (`schablon`) | Vegetationsklädd regnbädd/svackdike på mark; kräver K50-överlagring (ej i K1). |
| `genomslapplig` | `7` / K50 | `0.40` (`schablon`) | `0.25` (`schablon`) | `0.40` (`kalla`) | **Malmö:** `0.40` för grus/singel/gräsarmering (`0.20` för fogad plattbeläggning). **Sthlm & Gbg:** schablon. |
| `berg_i_dagen` | `6` | `0.20` (`skissval`) | `0.15` (`skissval`) | `0.20` (`skissval`) | **TODO:** Eget skissval i Floden för K1-kod `6` (saknar entydig rad i grundtabellerna). |
| `hardgjord` | `1` | `0.00` (`kalla`) | `0.00` (`schablon`) | `0.00` (`kalla`) | **Gbg:** officiell modell har `0.00–0.04` beroende på beläggning; här avrundat till `0.00`. |
| `byggnad_tak` | `2, 9` | `0.00` (`kalla`) | `0.00` (`kalla`) | `0.00` (`kalla`) | Entydigt `0.0` i samtliga tre kommuner. |

---

## 5. Fullständig tabell: Tilläggsfaktorer (5 per profil, samtliga `typ = "schablon"`)

Alla tilläggsfaktorer beräknas i `src/ekologi/gyf.py` som $T_j \cdot g_j$ i `m²` och adderas ovanpå grundytans ekoeffektiva yta utan övre tak på summan `GYF`.

| Tillägg-id | Enhet i kod | Stockholm | Göteborg | Malmö | Avvikelse mot kommunal originalmodell / TODO |
| --- | --- | ---: | ---: | ---: | --- |
| `trad_krontackning` | m² krontäckning | `0.40` | `0.50` | `0.50` | **Sthlm:** original räknar per stamomkretsklass. **Malmö:** original ger fasta `25 m²` för stort träd (`0.50 × 50 m²` krona motsvarar `25 m²`). |
| `befintligt_trad` | m² krontäckning | `0.60` | `0.65` | `0.70` | Bevarade stora träd viktas högre än nyplanterade i alla tre profiler; saknar stamomkretsgräns i v1. |
| `buskskikt` | m² yta | `0.20` | `0.25` | `0.20` | Schablon per m² flerskiktad buskvegetation. |
| `smabiotop_regnbadd` | m² yta | `0.20` | `0.20` | `0.25` | **Malmö:** original har areatak mot markgrönska vid avvattning till grönska (ej infört i v1). |
| `klattervaxter_fasad` | m² fasadyta | `0.30` | `0.25` | `0.30` | Schablon per m² täckt fasadyta / spaljé. |

---

## 6. Kod- och schemagranskning av `src/ekologi/gyf.py`

Följande egenskaper och schemaluckor noterades vid genomgång av `src/ekologi/gyf.py` (verifierade med nya tester i `tests/ekologi/test_gyf_profiler_schema.py`):

### Styrkor som redan uppfylls i kod
- **Exakt areabevarande:** $\sum_i A_i + A_{\text{flaggad}} = A_{\text{tomt}}$ inom flyttalsprecision (`1e-12`).
- **Inga tysta fel:** K1-kod `0`, okända heltal (även negativa flyttalskoder), `NaN`, `±inf` och icke-heltal inom `tomt_mask` flaggas alltid med bidrag `0.0` och uttryckliga varningar.
- **Deterministisk konfliktlösning:** Överlappande K50-överlagringar löses via `overlagring_prioritet` oberoende av `dict`-ordning, och överlagringar utanför `tomt_mask` påverkar varken resultat eller varningar.
- **Reproducerbarhet:** Filens `profilfil_sha256` ingår i både `GyfProfil`, `GyfResultat` och JSON-export (`gyf_till_dict`, `gyf_profil_till_dict`).

### Schemaluckor / framtida förbättringar (ej blockerande för `skiss`, men bör noteras)
1. **`typ`-fältet valideras bara som icke-tom sträng i `_tolka_delfaktor`:** Kodens loader tillåter godtycklig text i `typ` (ej begränsad till `{"kalla", "schablon", "skissval"}`). Nu verifierat via schematest i `tests/ekologi/test_gyf_profiler_schema.py`.
2. **Ingen övre gräns på `tillagg`-area eller `GYF`:** `GyfTillagg.area_m2` kan överstiga `tomt_area_m2` och ge `GYF > 1.0` utan varning (matematiskt tillåtet i t.ex. gröna gårdar med flerskiktsträd och fasadgrönska, men saknar Malmös areatak).
3. **Ingen varning om dubbletter av `tillagg_id`:** Om anroparen skickar två poster med samma `tillagg_id` (t.ex. två trädgrupper) summeras båda korrekt i `tillagg_eko_effektiv_area_m2` och listas som separata rader i `GyfResultat.tillagg`.
4. **Profilens `status` kan inte tyst höjas utan spårning:** Alla tre profiler i `data/gyf/profiler.toml` är låsta på `status = "skiss"`; byte kräver Joels godkännande av punkterna i avsnitt 2.

---

## 7. Signeringsruta för Joel

- [ ] **Stockholm (`stockholm`):** Vikter och riktmärke (`0.60`) godkända / justeras enligt: `________________`
- [ ] **Göteborg (`goteborg`):** Beslut om riktmärke (`0.60` vs `0.35`/`0.45`) och 6-utmaningsvikter: `________________`
- [ ] **Malmö (`malmo`):** Vikter och riktmärke (`0.60`) godkända / justeras enligt: `________________`
- [ ] **Gemensamt (`berg_i_dagen`, `gront_tak` substratdjup, `tillaggsfaktorer`):** `________________`
- [ ] **Datum och signatur:** `________________`
