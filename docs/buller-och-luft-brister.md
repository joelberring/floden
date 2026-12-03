# Kända brister, modellbegränsningar och verifierad GPU-status för `buller` och `luft`

**Status:** Samtliga ordinarie lösare inom `buller` och `luft` har `metodstatus = "skiss"` (`data/mcp/metodstatus.toml`, oförändrad 16/16 `skiss`). Formell rapportexport är tillåten endast som tidigt skiss- och **utredningsunderlag** med framträdande `skiss`- och begränsningsbrasklappar (ingen formell riktvärdes- eller MKN-prövning).

---

## 1. Buller (`src/buller/`, `buller.nord2000`)

### 1.1 Icke-konformitet i Nord2000-testsvit (grupp N)
- `NORD2000_KONFORM = False` är bibehållen i `src/buller/losare_k21.py` och `Nord2000Karna.nord2000_konform = False` i `src/buller/nord2000/karna.py`.
- `METODSTATUS = "skiss"`; `RAPPORT_SPARRAD = False` möjliggör skissrapportexport (fristående `amne = "buller"` samt i `amne = "samlad"`) med tvingande kontroll i `src/rapport/skisskontroll.py` om att rapporterna alltid anger `skiss` och `NORD2000_KONFORM = False`.
- **Testsvit grupp N (`33/80` godkända):**
  - `33` fall är godkända, `16` fall ska utredas (bl.a. `avv.buller.kulle_och_bank`, 8 fall i kulle och upphöjd väg, samt skärm-/dalfall), `4` fall är underkända (bl.a. `avv.buller.medvind_dal`, 3 fall i medvind över dal) och `27` fall är ej körbara (`5` `avv.buller.motvind_terrang` + `22` `avv.buller.ej_korbara_typer`, t.ex. kurvig väg, stadsgata, årsmedel och skog som kräver ej inkopplade delar av `VTT-R-02530-06` / KCB).

### 1.2 Förenklad fysik i produktions-/skisskärnan
- **Homogen atmosfär i ordinarie körning:** `src/buller/losare_k21.py` och Rust-kärnan (`src/buller/rust_brygga.py` / `buller_karna`) beräknar enbart homogen ljudutbredning (ingen krökt ljudbana i `motvind_terrang` eller temperatur-/vindgradienter vid mark/fasad).
- **Begränsad reflexordning (`reflexordning <= 1`):** Både `src/buller/rust_brygga.py` (`reflexordning` 0 eller 1), `src/buller/banor/banfinnare.py` (`HOGSTA_REFLEXORDNING = 1`) och `src/buller/lagen/profiler/skiss.toml` stöder högst en reflexordning (jämfört med `reflexordning = 2` i `src/buller/lagen/profiler/rapport.toml`).
- **`arsmedel` och avsaknad av `Lden`:** Meteorologisk årsmedelviktning enligt `VTT-R-02530-06` (`M1–M25` i `src/buller/nord2000/arsmedel.py`) körs endast i Python-lagret/testsviten och är inte kopplad i Rust-/GPU-snabbvägen. Ordinarie K21-körning ger ekvivalent dygnsnivå `LAeq,24h` och maximalnivå `LAFmax` vid fasad (ingen `Lden`). När `LAeq` körs på GPU (`enhet="wgpu"` eller `"cuda"` med `karna="baslinje"`) fortsätter `berakna_lafmax_mottagare` i `BullerNord2000` att beräknas på CPU.
- **Terräng och skärmar:** Kuperad terräng (`kulle_och_bank`) och vissa skärm-/väglägesfall faller tillbaka på förenklade banor eller avvisas.
- **Trafikindata i Göteborgs öppna dataset:** `0/68029` väglänkar har färdig ÅDT-koppling i det öppna gatunätet; körningar över Göteborg kräver därför explicit angivet trafikflöde eller egen trafikfil.

---

## 2. Luft (`src/luft/`, `src/karna/luft_losare.py`, `/api/analys/luft_skiss`)

### 2.1 Avsaknad av vindtunnelvalidering (CEDVAL)
- `cedval`: `jamford_mot_vindtunnel_data = False` — 3D-LBM-modellen (`D3Q19` i `src/luft/` för `luft.halt` och `luft.vindkomfort`) har enhets-, paritets- och konserveringstester mellan CPU (`numpy`), Apple Silicon GPU (`wgpu`) och CUDA (`cupy`), men **saknar ännu verifierad jämförelse mot CEDVAL vindtunneldata**.

### 2.2 Emissions- och kemimodell
- **Förenklad emissionsschablon:** I stället för fullständig vägslitage-, dubbdäcks- och resuspensionsmodell (t.ex. full NORTRIP med fuktighet, sandning och slitagekoefficienter per däcktyp) används förenklade NORTRIP-/EMEP/EEA-schabloner baserade på ÅDT, tung andel och hastighet.
- **Fotokemisk jämviktskemi:** `luft.halt` använder förenklad fotokemisk jämvikt för omvandling mellan NO, NO₂ och O₃ i stället för dynamisk timvis 3D-kemi kopplad till timvisa meteorologiska serier.

### 2.3 Modellkoppling, normer och räckvidd
- **`luft.kanslighet` ej inkopplad:** Adjungerad källkänslighet (`kanslighet_for_receptor` i `src/luft/kedja.py`) finns i beräkningskärnan men är inte exponerad som lösare i `src/karna/luft_losare.py` (där `LuftVindkomfort`, `LuftHalt` och `LuftMkn` ligger).
- **`paverkansradie_m = None`:** Luftlösarna saknar automatisk rumslig påverkansradie (till skillnad från dagsljus/skyfall).
- **Vindkomfort utan svensk norm:** `luft.vindkomfort` beräknar och klassar gånghöjdsvind enligt holländska **NEN 8100** och brittiska **Lawson LDDC** eftersom Sverige saknar en nationell bindande norm för vindkomfort.
- **Screening vs 3D-LES:**
  - `luft.mkn` räknar **inte** spridning; den lägger en konstant antagen bakgrund på en externt beräknad timserie och skalar med ett tvåfaktorintervall (känslighet, inte statistisk konfidens).
  - `/api/analys/luft_skiss` är en ren gaturumsschablon utan full 3D-CFD.
  - GPU-accelerering av `D3Q19` (`wgpu_metal_f32` / `cuda_f32`) påskyndar 3D-LBM-flöde men ersätter inte vindtunnelvalidering eller platsspecifika mätningar.

---

## 3. Verifierad GPU-körning: Lokalt (Apple Silicon M4) vs Google Colab (`Tesla T4`)

Samtliga körningar nedan använde enbart **öppen/syntetisk testdata** (`dataklass = "oppen"`).

| Modul & Backend | Hårdvara | Rutnät / Problemstorlek | Tid & Genomströmning | Numerisk paritet mot CPU (`f64`) |
|---|---|---|---|---|
| `luft` D3Q19 (`wgpu`, `wgpu_metal_f32`) | Apple M4 (Metal 4, lokal) | `64 × 32 × 24` (`49 152` celler, `loglag` + veg + turb) | **136.08 MLUPS** | `rel_l2 = 1.50075e-6` (`u`), `5.55e-6` (`nu_t`), `6.43e-6` (`u_std`) |
| `buller` `BaslinjeKarna` (`wgpu`, `wgpu_metal_f32`) | Apple M4 (Metal 4, lokal) | `20 000` stråk | **0.0094 s** (**2 124 176** stråk/s) | `max \|dH\| = 0.003402 dB` |
| `luft` D3Q19 (`cupy`, `cuda_f32`) | Google Colab `Tesla T4` (`14 912.7 MB`) | `32 × 24 × 16` paritet / `64 × 32 × 24` (`3 200` steg) | **19.3009 s** (**8.1 MLUPS** i Colab-körning) | `rel_l2 = 1.803e-7`, `max \|du\| = 4.847e-6` |
| `buller` `BaslinjeKarna` (`cupy.RawKernel`, `cuda_f64`) | Google Colab `Tesla T4` (`14 912.7 MB`) | `50 000` stråk | **0.1519 s** (**329 211** stråk/s vs CPU **2 295** stråk/s ≈ **143×**) | `max \|dH\| = 2.655e-10 dB` |

- Colab-sessioner stängda efter körning (`colab sessions` verifierat tomt).
- Rekommenderad användning: lokal `wgpu_metal_f32` (`Apple M4`) för snabba interaktiva skiss- och benchmarkkörningar; `cuda_f64` på Colab `T4`/`L4`/`A100` när dubbelprecision (`f64`) önskas på större syntetiska/öppna stråk- och spridningsunderlag.
