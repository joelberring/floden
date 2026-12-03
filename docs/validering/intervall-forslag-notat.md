# Teknisk bedömning: Monoton intervallanalys på ritade förslag (`efter`)

- **Författare:** AI-agent (`mellanskikt`, bas `0366b5c`, 2026-12-03)
- **Granskare:** Ej granskat ännu — ska granskas av oberoende modell av annan leverantör (utan tillgång till författarens körlogg/arbetsmapp)
- **Stickprov (människa):** Ej utfört ännu (Joel)

> **Avgränsning:** Detta är en ren teknisk analys inför en kommande PR. Inga ändringar har gjorts i `src/webb/`, `src/dynamik/`, `src/dagsljus/` eller `docs/DATAKONTRAKT.md` i detta spår.

---

## 1. Slutsats i korthet

Beräkningskärnorna i `src/dynamik/intervall.py` och `src/dagsljus/intervall.py` **stöder redan ritade förslag (`efter`) utan ändring i matematiken**. Begränsningen till *nuläge (`före`)* sitter enbart i webb-API-lagret (`src/webb/api_analys.py`) och webbklientens anrop (`webb/src/karta/kartapi.ts`), som idag inte tar emot `scenario` / K9-förslag.

Att lägga till stöd för ritade förslag kräver uppskattningsvis en mindre, bakåtkompatibel PR i `src/webb/` + `webb/src/karta/kartapi.ts` samt enhetstester, under förutsättning att **fyra fysik- och kontraktsdetaljer** hanteras korrekt (avsnitt 4).

---

## 2. Nuläge i koden (uppmätt vid kodgranskning)

| Komponent | Fil & funktion | Vad som stöder `efter` idag | Vad som saknas för `efter` |
| --- | --- | --- | --- |
| Vattenintervall (kärna) | `src/dynamik/intervall.py` (`kor_monoton_intervallanalys`) | Tar godtycklig `SankGraf`, `bifurkationer` och `entreer`. Helt oberoende av om grafen är nuläge eller förslag. | Inget i kärnan. |
| SVF-intervall (kärna) | `src/dagsljus/intervall.py` (`kor_monoton_svf_intervall`) | Tar godtyckliga 2D-fält `(mark_z_m, byggnad_hojd_m)` och stöder redan **cellvis 2D-osäkerhet** (`osakerhet_byggnad_m: float \| NDArray[np.float64]`). | Inget i kärnan. |
| Webb-API vatten | `src/webb/api_analys.py:155–241` (`kor_intervall_analys`, `POST /api/analys/intervall`) | Läser `omrade_id`, klimat-/förlust-/avtappningsintervall, kör bifurkation + monoton grenunion. | Läser alltid `omrade.bas_graf` och `omrade.osakerhet_z`. Ignorerar `scenario` / K9 / K3-lapp och skickar inte `entreer`. |
| Webb-API dagsljus | `src/webb/api_analys.py:244–325` (`kor_svf_intervall_analys`, `POST /api/analys/svf-intervall`) | Läser `omrade_id`, `osakerhet_byggnad_m`, `antal_riktningar`, `svf_troskel`. | Anropar alltid `_extrakt_svf_terrang_och_byggnader(omrade)` på oförändrad K1-bas (`terrang.tif`, `byggnader.gpkg`). Ignorerar `scenario` / K9. |
| Webbklient | `webb/src/karta/kartapi.ts:429–441` (`hamtaVattenIntervall`, `hamtaSvfIntervall`) | Anropar båda endpoints med `omrade_id`. | Skickar inte `scenario` (till skillnad från `beraknaGyfAnalys` på rad 451). |

---

## 3. Föreslagen teknisk lösning (återanvänd befintliga byggstenar)

### 3.1 Gemensamt bakåtkompatibelt API-tillägg (K40 & K41)
Lägg till valfria, additiva fält i förfrågan för både `POST /api/analys/intervall` och `POST /api/analys/svf-intervall`:
- `scenario?: string | null` — slug för sparat Kartverktyg-scenario (samma konvention som `POST /api/analys/gyf`, `POST /api/analys/varmestress` och `POST /api/analys/ekologi`).
- (Valfritt) `ritlager` / `andringar` för ospecat inline-utkast i minnet (utan diskskrivning, säkert även i skrivskyddat läge).
- När `scenario` utelämnas eller är `null` körs exakt dagens `nuläge`-väg (100 % bakåtkompatibelt). Svaret märks med `"scenario": scenario` och `"lage": "efter" | "fore"`.

### 3.2 Vattenintervall på `efter` (`POST /api/analys/intervall`)
1. Ladda K9-ändringar för `scenario` (som i `src/webb/gyf_utci.py`: `_ladda_scenario_andringar`) eller K3-lapp (`_bygg_projektlapp_fran_payload`).
2. Dela K9-ändringar med `karna.k9_till_k1.dela_andringar` och materialisera `efter`-mark, `efter_osak_z`, `efter_markslag`, `efter_brytlinjer` och `efter_graf` i minnet via `lapp.tillampa.tillampa_lapp` + `lapp.lokal_omrakning.uppdatera_sankgraf_lokalt` (eller `bygg_sankgraf` + `med_takvatten_graf` vid geometriändringar som `byggnad_bort`, samma väg som `lapp.fore_efter.kor_fore_efter` och `src/webb/api_simulering.py:213–235`).
3. Kör `detektera_bifurkationer(efter_graf, osakerhet_m=efter_osak_z, ...)` på **`efter_graf`** (inte `bas_graf`).
4. Skicka även nyritade byggnaders `registrerade_entreer` som `entreer` till `kor_monoton_intervallanalys` så att svaret direkt anger `overstiger_grans_garanterat` och `kan_overstiga_grans` för förslagets entréer.

### 3.3 SVF-intervall på `efter` (`POST /api/analys/svf-intervall`)
1. Lyft ut den befintliga in-memory-scenariotillämpningen (`_ladda_scenario_andringar` + `_tillampa_scenario_i_minnet` i `src/webb/gyf_utci.py`, som redan hanterar `byggnad_bort`, `byggnad_hojd`, `byggnad_ny` och `markhojd` utan diskskrivning) till en delad hjälpfunktion i t.ex. `src/webb/api_gemensamt.py` så att GYF, UTCI och SVF-intervall använder identisk geometri.
2. Bränn in den uppdaterade byggnadslistan på `terrang_efter_m` via `_brann_in_byggnader_pa_geo` för att bilda `(mark_ren_efter_m, bygg_hojd_efter_m, bygg_mask_efter)`.
3. Stöd valfritt separat fält `osakerhet_ny_byggnad_m` (standard = `osakerhet_byggnad_m`): eftersom `kor_monoton_svf_intervall` redan tar en 2D-matris `osakerhet_byggnad_m`, kan befintliga hus få t.ex. `±1,0 m` laserosäkerhet medan nya ritade byggnader får projektspecifik höjdosäkerhet (t.ex. `0,0 m` vid låst nockhöjd eller `±0,5 m`).

---

## 4. Fyra kritiska fysik- och kontraktsfällor att undvika

1. **Bifurkationer måste räknas om på `efter_graf`:**
   Ritade hus, kantstenar, avskärande diken, magasin eller nya öppningar ändrar sadelhöjder och utloppsvägar. Att återanvända `bas_graf`:s bifurkationspunkter på `efter_graf` kan både missa nya instabila sadlar och peka på icke-existerande `nod_id`.
2. **Jämför aldrig `före` och `efter` på råa `nod_id`:**
   Sänkgrafens `nod_id` numreras om när topologin ändras av ett förslag. Om API:t erbjuder ett `fore_efter`-läge måste jämförelser göras i **fasta koordinater** (`EntrePunkt` / `registrerade_entreer`) eller projicerade cellvis via `graf.cell_till_nod`, aldrig via `nod_id`-matchning.
3. **Skillnaden $\Delta = \text{efter} - \text{före}$ är INTE garanterat monoton i parametrarna:**
   - För både vatten och SVF ger två extremkörningar garanterad inneslutning för `före` ($[a_{\min}, a_{\max}]$) och för `efter` ($[b_{\min}, b_{\max}]$) **var för sig**.
   - Däremot kan skillnaden $h_{\text{efter}}(\theta) - h_{\text{före}}(\theta)$ (och $\text{SVF}_{\text{efter}}(z) - \text{SVF}_{\text{före}}(z)$) variera icke-monotont när parametervektorn rör sig gemensamt i båda lägena.
   - **Regel:** Redovisa därför alltid `fore`-intervall och `efter`-intervall sida vid sida (samt nominellt delta). Om ett konservativt gränsintervall för skillnaden visas ska det märkas tydligt som yttre Minkowski-gräns $[b_{\min} - a_{\max},\; b_{\max} - a_{\min}]$ — aldrig som snävt monotont delta.
4. **Gemensam öppen markmask vid SVF `före/efter`:**
   Nya byggnader täcker tidigare öppen mark och rivna byggnader frilägger ny mark. Sammanfattande medelvärden för `före` mot `efter` måste redovisa ändrad markarea (`antal_nya_byggceller`, `antal_rivna_byggceller`) och beräkna eventuell cellvis jämförelse enbart på gemensamt öppen, ändlig mark `(~bygg_mask_fore) & (~bygg_mask_efter) & (~nan_mask)`.

---

## 5. Resurs- och testkrav inför implementation

- **CX23-budget (`docs/VALIDERING.md`, R1):** En extra lokal sänkgrafsuppdatering + 2 extremkörningar (plus högst `STANDARD_MAX_BIFURKATIONSGRENAR = 5` grenar) och 2 SVF-körningar (`K = 16`) ryms väl inom `FLODEN_JOBB_MAX_RAM_MB = 2200` och tar normalt `< 2 s` på ett normalt kvarter (`≤ 500×500 m`). Körtid och minne ska ändå mätas innan status rapporteras.
- **Krav på tester i kommande PR:**
  1. `scenario = None` ger bitidentiskt samma svar som idag på både `/api/analys/intervall` och `/api/analys/svf-intervall`.
  2. Nytt ritat hus (`byggnad_ny`) i K9 sänker `svf_max_medel` och ändrar vattenintervall/entréstatus på `efter_graf`.
  3. Rivet hus (`byggnad_bort`) i K9 höjer `svf_min_medel` på frilagd/angränsande mark.
  4. K9-ändring som skapar en ny låg tröskel ger uppdaterade bifurkationsflaggor (`monoton_garanterad = False`) på påverkade noder i `efter_graf`.
  5. Okänt `scenario` ger tydligt `404`/`400`-fel (inga tysta fallbacks till `nuläge`).
