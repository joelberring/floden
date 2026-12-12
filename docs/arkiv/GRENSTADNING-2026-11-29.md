# Grenstädning – inventering av fjärrgrenar (`A18` del 1)

**Inventeringsdatum:** 2026-11-29  
**Referens:** `origin/main` @ `057ac76` (efter sammanslagning av PR `#213–#221`; PR-grenarna `#213–#221` städades vid sammanslagning, Våg 4-härdning pågår i egna arbetsgrenar)  
**Status:** **INGA GRENAR HAR RADERATS.** Denna fil är en godkännandeklar inventering för Joel (`docs/VANTAR-PA-JOEL.md`).

## Sammanfattning

| Kategori | Antal | Klassning / åtgärdsförslag |
| --- | ---: | --- |
| `origin/main` | 1 | **behåll** (huvudgren) |
| `git branch -r --no-merged origin/main` — öppen PR (`rapport/ai-resonemang`, `#211`) | 1 | **pågående PR** (**behåll** tills PR `#211` avgörs) |
| `git branch -r --no-merged origin/main` — redan squash-sammanslagna PR:er (`#51–#142`) | 83 | **ersatt/äldre experiment** (redan i `main` via GitHub squash-merge; kan raderas efter godkännande) |
| `git branch -r --no-merged origin/main` — äldre integrationsgren utan PR (`t20-gemensam-karna`) | 1 | **ersatt/äldre experiment** (inbakad i `karna-sammanslagen` → `main` 2026-11-21; kan raderas efter godkännande) |
| `git branch -r --merged origin/main` (utöver `origin/main`) | 59 | **ersatt/äldre experiment** (samtliga commits finns redan på `main`; kan raderas efter godkännande) |
| **Totalt fjärrgrenar utöver `origin/main`** | **144** | **`1` behålls (`pågående PR`), `143` kan raderas efter Joels godkännande** |

> **Varför visar `git branch -r --no-merged origin/main` 85 grenar?**  
> PR `#51–#142` slogs samman med GitHubs *Squash and merge*, vilket skapar en ny commit på `main` utan att länka den gamla grenens spets-SHA som förfader. `git` listar därför grenarna som `--no-merged` trots att respektive PR har status `MERGED` på GitHub. Endast **en** fjärrgren (`rapport/ai-resonemang`, PR `#211`) har genuint osammanslaget arbete som väntar på beslut.

## 1. Icke-sammanslagna fjärrgrenar (`git branch -r --no-merged origin/main`, 85 st)

| Gren | Senaste datum | Commit | PR-status | Senaste commit-titel | Klassning | Förslag |
| --- | --- | --- | --- | --- | --- | --- |
| `origin/rapport/ai-resonemang` | 2026-11-29 | `a950089` | #211 (OPEN) | docs: VANTAR-PA-JOEL efter beslut om PR #211 | `pågående PR` | **behåll** tills PR avgörs |
| `origin/forberakning-s3-webb` | 2026-11-26 | `c6fa647` | #142 (MERGED) | geografi/webb: S3-läsning med lokal LRU-cache och webb-API för förberäknade rutor | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/inkrementell-k21` | 2026-11-26 | `9a5511b` | #141 (MERGED) | kärna: inkrementell sänkgraf och dagsljushorisont i K21 | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/nulage-persistens-och-menyer` | 2026-11-26 | `9ffaa9c` | #140 (MERGED) | Återladda sparat nuläge/förslag och gör kartmenyer hopfällbara | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/matte-ux-och-docs` | 2026-11-26 | `f913e1f` | #139 (MERGED) | Synka OM-FLODEN.md och webb/src/om/data.generated.ts med metodregistret | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/matte-rust-2d-rutor` | 2026-11-26 | `12351da` | #137 (MERGED) | tvad: anvand_rust=None (auto >= 20000 celler) och konsistent vattenytevillkor | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/matte-eko-sol-api` | 2026-11-26 | `3576613` | #138 (MERGED) | webb: exponera ekologins kansighet, CELF-endpoints och momentan skuggmask | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/status-nattpass` | 2026-11-26 | `af827c5` | #136 (MERGED) | docs: uppdatera STATUS.md för sammanslagna PR #128-#135 på main | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/sektion-och-sol-api` | 2026-11-26 | `388af22` | #135 (MERGED) | webb: koppla sektions-API (/sektion) och dagsljusparametrar (sol) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/arbetsyta-integration` | 2026-11-26 | `5d123bb` | #134 (MERGED) | webb: full UX-integration i arbetsyta (sektion, tidsspelare, grundkarta, O-Tid, sol/ekologi) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/dynamik-tid-backend` | 2026-11-25 | `71a3109` | #133 (MERGED) | Dynamik v3: tidsserie, kvantiserade tidssteg, regntyp och API | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/sektion-modul` | 2026-11-25 | `6819c1f` | #132 (MERGED) | Lägg till kärnmoduler för SCALGO-liknande sektioner (floden-sektion/v1) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/kart-grund-moduler` | 2026-11-25 | `f5ba82c` | #131 (MERGED) | webb: tidsspelare, grundkarteväljare, utökad GeoJSON-import, markvolym och ekologi dPC | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/regn-och-djup` | 2026-11-25 | `6b41670` | #130 (MERGED) | webb: reglerbara regnparametrar och 6-stegs vattendjupfärger | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/arbetsyta-flode` | 2026-11-25 | `597c6ce` | #129 (MERGED) | webb: sammanhållen arbetsyta (Nuläge först), 3-stegsflöde, regnväljare, skalstock och breddmätning | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/svartvit-nycklar` | 2026-11-25 | `a2b1e02` | #128 (MERGED) | Återställ stramt svartvitt UI-tema och kompakt layout på #/nycklar | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/projektinstallningar` | 2026-11-25 | `de4d5db` | #119 (MERGED) | Merge remote-tracking branch 'origin/main' into projektinstallningar | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/plan-lagesbild` | 2026-11-25 | `21e148f` | #117 (MERGED) | Merge remote-tracking branch 'origin/main' into plan-lagesbild | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/goteborg-vattenytor` | 2026-11-25 | `ada2822` | #116 (MERGED) | Vattenytor: en plan nivå per vattenyta (median längs stranden) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/baskarta-3d-kantsten` | 2026-11-25 | `622102d` | #115 (MERGED) | Testsvit: grupp A har nu 15 fall (A5b) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/gpu-batch` | 2026-11-25 | `4007cbc` | #114 (MERGED) | Merge origin/main i gpu-batch (lös STATUS.md) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/flodesvagar-trad` | 2026-11-25 | `71ff393` | #113 (MERGED) | Merge remote-tracking branch 'origin/main' into flodesvagar-trad | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/om-floden` | 2026-11-25 | `a7f88da` | #112 (MERGED) | Om Floden: sida i appen och dokument genererade ur data/om/floden.toml, plan och jämförelse | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/lista-utan-karta` | 2026-11-25 | `50b7279` | #111 (MERGED) | Projektlistan: rita direkt, fyll detaljer efter hand, kartfel stoppar inte listan | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/alla-analyser-visuellt` | 2026-11-25 | `e866d0a` | #110 (MERGED) | Alla analyser som kartlager i steg 4: väljaren Visa, sänkor, flödesvägar och VSC som vektorlager | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/nytt-projekt-karta` | 2026-11-25 | `d0ee424` | #109 (MERGED) | Geografiprojekt: Resultat utan projektets exempel, Välj frågor sparar först, CSP blob/data, prov, dokument | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/tak-under-mark` | 2026-11-24 | `aff79e7` | #108 (MERGED) | Byggnader: takhöjd ur källan under eller nära marken ignoreras med varning | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/ritverktyg-prov` | 2026-11-24 | `63e5295` | #107 (MERGED) | Merge remote-tracking branch 'origin/main' into ritverktyg-prov | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/hojdmodell-kanthal` | 2026-11-24 | `8de1b92` | #106 (MERGED) | Höjdmodell: fyll nodata inom plattorna även vid rutans kant; hus utan markhöjd utelämnas med varning | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/skarv-och-3d` | 2026-11-24 | `139a2c0` | #105 (MERGED) | R5 skarv i klienten och R6 3D: takformer, ny mark, slänter och murar | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/linjeverktyg` | 2026-11-24 | `5d80b76` | #104 (MERGED) | R3: linjer och ytor i klienten, K9 brytlinje_ny/brytlinje_bort/oppning_ny räknas i skyfallet | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/ritlager` | 2026-11-24 | `4ac52b5` | #103 (MERGED) | Merge remote-tracking branch 'origin/main' into ritlager | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/mark-i-nivaer` | 2026-11-24 | `9f81410` | #102 (MERGED) | R4: mark i nivåer i kärnan (lutande yta, delta_m, exakt kant, slänt) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/ritverktyg-design` | 2026-11-24 | `d850c9e` | #101 (MERGED) | Merge remote-tracking branch 'origin/main' into ritverktyg-design | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/kartverktyg-geografi` | 2026-11-24 | `a5bfd0c` | #100 (MERGED) | Öppenhetskontrollen: en pågående körning utan färdigt manifest nekas inte (race i vanta) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/lage-idag` | 2026-11-24 | `d44019b` | #99 (MERGED) | Dra in origin/main | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/ux-steg3-nytt` | 2026-11-24 | `89c2d43` | #98 (MERGED) | U4: fel med handling, fast handlingsrad i steg 3 och 5, steg 3 utan förslag, ordlista | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/rapport-anvandarval` | 2026-11-24 | `c2a5fc1` | #97 (MERGED) | STATUS: mätvärden efter sammanslagning | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/ett-skal` | 2026-11-24 | `6e1c99d` | #96 (MERGED) | Merge remote-tracking branch 'origin/main' into ett-skal | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/ekologi-trad-kommun` | 2026-11-24 | `6b6f1e6` | #92 (MERGED) | STATUS: testresultat för trädlager och kommunförval | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/polygon-avgransning` | 2026-11-24 | `04d246d` | #95 (MERGED) | Avgränsningen som riktig polygon i Nytt projekt (S5b) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/luft-rapport` | 2026-11-24 | `06f5d85` | #94 (MERGED) | Merge remote-tracking branch 'origin/main' into luft-rapport | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/ux-genomgang` | 2026-11-24 | `1e7d0b5` | #93 (MERGED) | Roller i klartext, formulärlayout på kontosidorna, rapporttext på projektsidan; PLAN och STATUS (U1) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/nord2000-kurvig-och-motvind` | 2026-11-24 | `54ad05b` | #90 (MERGED) | Merge remote-tracking branch 'origin/main' into nord2000-kurvig-och-motvind | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/lantmateriet-produkter` | 2026-11-24 | `40f4cfa` | #89 (MERGED) | Merge remote-tracking branch 'origin/main' into lantmateriet-produkter | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/hojdmodell-fyll-hal` | 2026-11-24 | `4d38903` | #91 (MERGED) | Höjdmodell: fyll inneslutna hål (mark under byggnader saknas i Göteborgs DTM); markhöjd under hus tål NaN | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/ekologiguide` | 2026-11-24 | `7bc852d` | #88 (MERGED) | ekologi: en frågekatalog (EK-01 till EK-15), kontroll av borttagen dunge, Geotorget-länkar, AI-markering i README | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/goteborg-baskarta-shp` | 2026-11-24 | `afd1a6d` | #87 (MERGED) | Merge remote-tracking branch 'origin/main' into goteborg-baskarta-shp | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/nord2000-skog-och-utredning` | 2026-11-24 | `eb06abb` | #84 (MERGED) | Merge remote-tracking branch 'origin/main' into nord2000-skog-och-utredning | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/nord2000-stadsgata-pos4` | 2026-11-24 | `3f56b9c` | #86 (MERGED) | buller: andra ordningens reflektioner for skarmad parallellgata (N18S4 godkand, 4/4 stadsgata) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/rapporter-fler` | 2026-11-24 | `2dde8de` | #82 (MERGED) | Webbflödet: ekologins förklaring pekar på MCP (R2-mallen finns där) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/avbildning-main-tagg` | 2026-11-24 | `3d69b16` | #85 (MERGED) | Merge remote-tracking branch 'origin/main' into avbildning-main-tagg | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/skapa-i-webben` | 2026-11-24 | `471f08e` | #81 (MERGED) | Nytt projekt: arealtexten via tal.ts (decimalkomma-regeln efter sammanslagning med #80) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/stockholm-baskarta` | 2026-11-24 | `f1b6e21` | #83 (MERGED) | Stockholm: byggnader ur en lokal, stängd baskartefil (--baskarta-fil) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/en-webb` | 2026-11-24 | `330b725` | #80 (MERGED) | Metodregistret: MKN-intervallet förblir api (som på main) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/nord2000-stadsgata` | 2026-11-24 | `6304625` | #78 (MERGED) | buller: stadsgata (N18S1-N18S4) med 1:a och 2:a ordningens fasadreflektioner | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/webb-intervall-och-bullerskarmar` | 2026-11-24 | `d911f26` | #79 (MERGED) | webb: visa intervall for vatten, SVF och MKN samt bullerskarmar i resultatpanelen | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/nord2000-arsmedel-och-kurvig-vag` | 2026-11-24 | `3c11f9b` | #76 (MERGED) | buller: delmodell 11 fasadreflektion, vagkantsprofil och korare for kurvig vag | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/dwgread-i-avbildningen` | 2026-11-24 | `53273fd` | #77 (MERGED) | Avbildningen: LibreDWG:s dwgread för kommunala DWG-baskartor (Göteborg) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/webb-metodsida-avvikelser` | 2026-11-24 | `3bbb679` | #75 (MERGED) | webb & metodregister: lägg till avsnittet Kända avvikelser och begränsningar på #/matematik | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/ekologi-natverk` | 2026-11-23 | `11ce3a3` | #68 (MERGED) | Merge origin/main i ekologi-natverk (efter Göteborgs filpaket): NMD/VMI-lager och kommunens höjdmodell i samma mappning | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/nord2000-csr-och-snabbhet` | 2026-11-23 | `732b038` | #74 (MERGED) | Nord2000 P-S3: C_SR=max(p_G,1), konvex T1 och 3-8x snabbare kärna (39/80 godkända) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/goteborg-kallor` | 2026-11-23 | `846e2e1` | #73 (MERGED) | Merge origin/main i goteborg-kallor; radlängd (ruff E501) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/roller-org` | 2026-11-23 | `f4eae6a` | #70 (MERGED) | Merge origin/main i roller-org; BESLUT: organisationsroller och delning per projekt (Joels beslut) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/webb-intervall-ui` | 2026-11-23 | `08b0f7a` | #72 (MERGED) | webb: panel för monotona osäkerhetsintervall (vatten K40 & sol SVF K41) i kartsida | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/fix-webgpu-svf-precision` | 2026-11-23 | `4aba4be` | #71 (MERGED) | webgpu: heltalsräknare + korsprodukt-DDA i dagsljus_horisont.wgsl (eliminerar f32 ULP-drift) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/forskning-sida` | 2026-11-23 | `dccd36e` | #69 (MERGED) | Matematik och forskning: samlat dokument per domän, metodregister och sida i appen (#/matematik) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/goteborg-prov` | 2026-11-23 | `6c1b3e5` | #67 (MERGED) | Rätta sammanslagning i _projekt_for_analys (ekologi + beräkningsvägar) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/ekologi-lage` | 2026-11-23 | `db8fa56` | #66 (MERGED) | Merge remote-tracking branch 'origin/main' into ekologi-lage | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/plan-oauth-sist` | 2026-11-23 | `e8ee984` | #65 (MERGED) | BESLUT: ekologiläge i Floden (Joels beslut) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/oauth-formfalt` | 2026-11-23 | `e913cae` | #64 (MERGED) | OAuth: godkännandesidans formulär saknade code_challenge_method och response_type | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/oauth-logg` | 2026-11-23 | `6e459b2` | #63 (MERGED) | OAuth/MCP: logga varje anrop (sökväg, status, klienttyp) för felsökning av Claude-appens koppling | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/oauth-scope` | 2026-11-23 | `142098a` | #62 (MERGED) | OAuth: godta okänt scope från Claude-appen och utfärda mcp | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/oauth-origin-null` | 2026-11-23 | `be07e35` | #61 (MERGED) | OAuth: godkännandet nekades med 403 (Origin: null) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/mcp-origin` | 2026-11-23 | `633a427` | #60 (MERGED) | MCP: släpp igenom Origin från Claude-appen (claude.ai, claude.com) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/neon-foljd` | 2026-11-23 | `e3d354d` | #59 (MERGED) | Merge origin/main (#58) i neon-foljd; projekt_id vid start av körningar, utredare krävs | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/mcp-fjarr` | 2026-11-23 | `b519482` | #58 (MERGED) | Merge origin/main i mcp-fjarr | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/inarbeta-steg-a` | 2026-11-23 | `dc3f443` | #57 (MERGED) | webb: koppla in buller-CELF/skuggzon och luft-MKN i webb-API (Steg B) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/beslut-modell` | 2026-11-23 | `abd00ca` | #56 (MERGED) | BESLUT: AI-modell, Opus 5.5 på medel som tak, billigare där det räcker | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/mac-baslinje` | 2026-11-23 | `d4d6528` | #55 (MERGED) | WebGPU-prov: Macens baslinje och godkänt efter andel celler | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/ux-flode` | 2026-11-23 | `6795a3e` | #54 (MERGED) | Merge origin/main (R2) i ux-flode | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/r2-dagsljus` | 2026-11-23 | `3c4d38b` | #53 (MERGED) | Merge origin/main i r2-dagsljus | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/benchmark-svit` | 2026-11-23 | `8cb396b` | #52 (MERGED) | Merge origin/main in benchmark-svit (krockar med etapp 1 lösta) | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/etapp1-drift-webb` | 2026-11-23 | `c8f6a46` | #51 (MERGED) | Etapp 1: nycklar, administration, städning och MCP i webben | `ersatt/äldre experiment` | kan raderas (squash-sammanslagen PR) |
| `origin/t20-gemensam-karna` | 2026-11-21 | `f3ee083` | – | T20: gemensam kärna – K20-frågor, lösarregister, rutvis cache och jämförelser | `ersatt/äldre experiment` | kan raderas (inbakad via `karna-sammanslagen` → `main`) |

## 2. Redan sammanslagna fjärrgrenar (`git branch -r --merged origin/main` exkl. `main`, 59 st)

| Gren | Senaste datum | Commit | PR-status | Senaste commit-titel | Klassning | Förslag |
| --- | --- | --- | --- | --- | --- | --- |
| `origin/design/redigera-meny` | 2026-11-29 | `33bede7` | #212 (MERGED) | Webb: ritpanel som ämnesblock, lugnare valda knappar, ordmärket på inloggningssidan | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/design/rapportmall-v2` | 2026-11-29 | `45115ab` | #210 (MERGED) | Rapportmall v2: utredningsdisposition med framsida och teknisk bilaga som eget dokument | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/design/c5-rapport` | 2026-11-28 | `c76a048` | #209 (MERGED) | Rapport: smal brödtextspalt (106 mm, 11/16 pt) enligt C5 | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/design/c5-grafisk-profil` | 2026-11-28 | `505df90` | #208 (MERGED) | Riktlinje och STATUS: rapportexporten enligt C5 (gren design/c5-rapport) | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/feat/goteborg-luft-trafik-och-p2-puts` | 2026-11-28 | `23de162` | #207 (MERGED) | fix(rapport): synka EKOLOGI_KANSLIGHET_ENHET i meta och begränsa keepWithNext till kompakta tabeller | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/feat/api1-trafik-buller` | 2026-11-27 | `d025e96` | #202 (MERGED) | feat(trafik,buller): Etapp 1 Trafikverket API, K46 lager.trafik, klickbara väglänkar & Haga bryt_mur-fix | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/feat/etapp3-planerarrapporter` | 2026-11-27 | `44dc283` | #200 (MERGED) | fix(rapport): exakt tröskelsumma, negativ RH 2000-höjd & ren figurfot | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/feat/etapp2-vanster-skikt-ux` | 2026-11-27 | `cd86e35` | #199 (MERGED) | feat(webb): vänsterställd 6-domäns skikt-UX i Steg 2 (Etapp 2) | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/feat/etapp1-kantsten-flodesvagar` | 2026-11-27 | `4850a23` | #198 (MERGED) | feat(sankgraf,webb): kantstensmedvetna och kartografiskt mjuka flödesvägar med riktningspilar (Etapp 1B) | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/feat/etapp1-stadsgeometri-k1` | 2026-11-27 | `095f0a5` | #197 (MERGED) | fix(geometri): rätta NMD-kod 3/41 i markslag och hashad cachekoll i hamta_nmd | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/feat/rapport-gyf-utci` | 2026-11-27 | `1318f98` | #196 (MERGED) | fix(rapport): validera scenario-slug och spärra sökvägsflykt/symlänkar i gyf_utci_belagg | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/feat/s3-gpu-k1-sync` | 2026-11-27 | `3c124e8` | #195 (MERGED) | feat(s3-gpu): K38-safe S3 K1 sync bridge, Colab S3 source, GPU LRU streaming & MCP ergonomics (PR-5) | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/feat/goteborg-distrikt-och-t09b` | 2026-11-27 | `7bc7589` | #194 (MERGED) | fix(pr4): move T09b test to tests/verktyg to avoid ruff src shadowing + fix vattenytor docstring | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/feat/dagsljus-mosaik-klipp` | 2026-11-27 | `f29c25d` | #193 (MERGED) | Beskär dagsljusmosaik till påverkansradie (P0-1) och FLODEN_COMMIT-fallback (P1-1) | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/feat/mcp-ergonomi-och-enheter` | 2026-11-27 | `316ca03` | #192 (MERGED) | fix(mcp,figurer): BestallningFel, svf_min-enhet, vattenmask, projekt-utsnitt och K38-säker rapport_export_hamta | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/feat/rapport-goteborg-r2` | 2026-11-27 | `c6a805f` | #191 (MERGED) | fix(rapport): Göteborg R2 rain provenance, vatten.2d, beställning slugs, scale note (PR-2) | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/logg-sub-fix` | 2026-11-23 | `68c1dfb` | #50 (MERGED) | Test: Annas sub utan hexsiffror, så att loggtestet inte faller slumpvis | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/inloggningssida` | 2026-11-23 | `caba7a3` | #49 (MERGED) | Merge remote-tracking branch 'origin/main' into inloggningssida | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/readme-kort` | 2026-11-23 | `e7379ff` | #48 (MERGED) | Kort README; översikten flyttad till docs/KOM-IGANG.md | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/overfall-projekt` | 2026-11-23 | `542adc8` | #46 (MERGED) | Merge origin/main (granskningsuppföljning) in i overfall-projekt | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/granskning-uppfoljning` | 2026-11-23 | `cdb505f` | #47 (MERGED) | EA-tidstest: gräns 7,5 s efter CFL med u_max (55 % fler tidssteg, uppmätt) | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/drift-asgi` | 2026-11-23 | `71e6854` | #45 (MERGED) | Drift: commit i /api/halsa, rätt text för utloggade på startsidan | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/rapport-serif` | 2026-11-22 | `ef76514` | #44 (MERGED) | Rapporter: serif i brödtexten (Gelasio/Georgia, versala siffror), sans i rubriker och tabeller | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/rapport-stil` | 2026-11-22 | `2ca8660` | #43 (MERGED) | Merge origin/main (S1 drift) in i rapport-stil | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/drift-d1-docker` | 2026-11-22 | `4561522` | #42 (MERGED) | S1: rapportexporten (Word/PDF) med i avbildningen | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/rapport-r1` | 2026-11-22 | `1d8087e` | #41 (MERGED) | Konto: godta bara kanonisk base64 i sessionskakan (slumpvis CI-fel) | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/mcp-server` | 2026-11-22 | `5ab5d32` | #40 (MERGED) | MCP: tak är inte mark i jämförelser och punktvärden | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/takvatten` | 2026-11-22 | `3baa610` | #39 (MERGED) | Vatten: takvatten (brutet tak som standard) och avtappning som parameter | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/vy-3d` | 2026-11-22 | `d40e733` | #37 (MERGED) | Merge remote-tracking branch 'origin/main' into vy-3d | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/slutsanka` | 2026-11-22 | `30bebca` | #38 (MERGED) | Vatten: slutsänkor (slutna kvarter) i sänkgraf, dynamik och lokal omräkning (K2/v2) | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/vatten-tydligt-fel` | 2026-11-22 | `1a21fae` | #36 (MERGED) | Vatten: begripligt besked och varning när ett ritat hus stänger in vatten | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/kartverktyg` | 2026-11-22 | `735d523` | #35 (MERGED) | Kartan: lagerpanel och rita planförslag (porterat från O-Tid) | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/webb-begriplig` | 2026-11-22 | `4a18749` | #33 (MERGED) | Merge origin/main (Lantmäteriet-hämtning) och test för områdesfrågorna | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/lantmateriet-hamtning` | 2026-11-21 | `86fc2f8` | #34 (MERGED) | Data: hämta laser, ortofoto och byggnader från Lantmäteriet och bygg K1 v2-rutor (T01c) | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/python-312` | 2026-11-21 | `e047d7c` | #32 (MERGED) | Python 3.11–3.13: spärra 3.14 (låsta beroenden saknar hjul) och visa python3.12 i README | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/demo-visning` | 2026-11-21 | `f530d2f` | #31 (MERGED) | Demo: luft ej förkörd, PLAN och STATUS, skärmbilder | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/buller-ps2` | 2026-11-21 | `1a4657a` | #30 (MERGED) | Merge origin/main (372445f) into buller-ps2 | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/geometri-anslutning` | 2026-11-21 | `b90cb6c` | #29 (MERGED) | Luft och buller på gemensam geometri (K1 v2, K11, markklasser) | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/markslag-dwg` | 2026-11-21 | `60efb66` | #25 (MERGED) | Stockholms lagergrammatik som standardprofil, K9-ordning i vattnet, belagd yta i CLI | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/konto-google` | 2026-11-21 | `90be5b7` | #28 (MERGED) | Konton: Google-inloggning nu, förberett för SSO (Entra/OIDC) | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/webb-produkt` | 2026-11-21 | `b7f13a3` | #26 (MERGED) | Test: FLODEN_TIDSFAKTOR skalar EA-fallens tidsgräns på belastade maskiner (standard 1) | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/regn-stockholm` | 2026-11-21 | `49881b7` | #27 (MERGED) | Regn: Stockholmsregn 2024 (Tabell 7) som IDF-källa | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/beslut-2026-11-21` | 2026-11-21 | `372445f` | #19 (MERGED) | BESLUT: beslut fattade i samlad tråd; PLAN: T01–T10 klara på syntetiska data | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/dagsljus-fas1b` | 2026-11-21 | `81319a0` | #24 (MERGED) | Dagsljus: konservativ påverkansradie (+ en celldiagonal); BESLUT-raden blir öppet beslut | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/buller-nord2000` | 2026-11-21 | `f6c59eb` | #20 (MERGED) | Slå ihop main (9b55098, #10–#18) i buller-nord2000 | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/fix-k1-deflate` | 2026-11-21 | `92df804` | #23 (MERGED) | K1-raster: läs deflate i las_geotiff och rätta strip-offset vid kort GDAL_NODATA | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/dagsljus-fas1` | 2026-11-21 | `02f2113` | #22 (MERGED) | Dagsljus fas 1: CLI (demo, bench), testsvit grupp E, docs/DAGSLJUS.md, PLAN och STATUS | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/geometri-k1v2` | 2026-11-21 | `d13eb15` | #21 (MERGED) | STATUS: rättar skrivfel | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/buller-ps2-pagaende` | 2026-11-21 | `b8bb734` | – | PÅGÅENDE, OTESTAT: P-S2 terräng och skärmar in i kärnan (avbrutet av omstart) | `ersatt/äldre experiment` | kan raderas (äldre gren, förfader till `main`) |
| `origin/integration-2026-11-21` | 2026-11-21 | `9b55098` | – | STATUS: integration – provsammanfogning av #10–#18 | `ersatt/äldre experiment` | kan raderas (äldre gren, förfader till `main`) |
| `origin/luft-3d` | 2026-11-21 | `7552fe7` | #15 (MERGED) | Luft: demobilder omkörda med rättad vindrand | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |
| `origin/fas3-fysik` | 2026-11-21 | `aa7013b` | #17 (CLOSED) | STATUS: fas 3 | `ersatt/äldre experiment` | kan raderas (stängd PR, förfader till `main`) |
| `origin/fas3-rust` | 2026-11-21 | `69d0122` | #18 (CLOSED) | Fas 3, del 1: 2D-lösaren (lokal tröghet) i Rust med rayon | `ersatt/äldre experiment` | kan raderas (stängd PR, förfader till `main`) |
| `origin/k2-lasare` | 2026-11-21 | `f502c05` | #16 (CLOSED) | K2-läsare: sänkgrafen läses tillbaka exakt, vatten slutar använda pickle | `ersatt/äldre experiment` | kan raderas (stängd PR, förfader till `main`) |
| `origin/karna-sammanslagen` | 2026-11-21 | `f98e9e6` | #14 (CLOSED) | Slå ihop kärnorna: fas 0 (K9/K10, nodgraf) + T20-körmotor (K20–K22) | `ersatt/äldre experiment` | kan raderas (stängd PR, förfader till `main`) |
| `origin/fas0-2` | 2026-11-21 | `8fcea76` | #11 (CLOSED) | STATUS: kärna, vatten och webb | `ersatt/äldre experiment` | kan raderas (stängd PR, förfader till `main`) |
| `origin/webb-layout` | 2026-11-21 | `34961eb` | #13 (CLOSED) | Slå ihop kärnan (fas0-2) i webb | `ersatt/äldre experiment` | kan raderas (stängd PR, förfader till `main`) |
| `origin/vatten-blaytor` | 2026-11-21 | `a74e292` | #12 (CLOSED) | Slå ihop kärnan (fas0-2) i vatten | `ersatt/äldre experiment` | kan raderas (stängd PR, förfader till `main`) |
| `origin/otid-lyft-geodata` | 2026-11-21 | `163b5e1` | #10 (MERGED) | Driftplan: egen server, kopierat kontosystem, SSO och koppling till förvaltning | `ersatt/äldre experiment` | kan raderas (redan sammanslagen PR) |

## 3. Så körs raderingen efter Joels godkännande

Ingen radering sker innan Joel har godkänt listan i [`docs/VANTAR-PA-JOEL.md`](VANTAR-PA-JOEL.md). Efter godkännande rekommenderas även att slå på *"Automatically delete head branches"* i GitHub-repots inställningar så att nya sammanslagna grenar städas automatiskt.

Exempel på säker kontroll före radering (visar enbart grenar, raderar inget):

```bash
git fetch origin --prune
git branch -r --merged origin/main | grep -vE 'origin/(HEAD|main)$'
git branch -r --no-merged origin/main | grep -vE 'origin/rapport/ai-resonemang$'
```
