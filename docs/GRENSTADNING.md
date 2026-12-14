# Grenstädning – inventering av fjärrgrenar (`A18`)

**Inventeringsdatum:** 2026-12-12
**Referens:** `origin/main` @ `020a872` (efter PR #282–#288), fullständig historik hämtad (inte grund klon).
**Status:** Joel godkände listan 2026-12-12 och raderade grenarna 2026-12-13; kontrollerat samma dag att bara `main` fanns kvar på `origin`. Vid inventeringen gällde: **INGA GRENAR HAR RADERATS.** Tabellerna nedan är kvar som förteckning med SHA, så att en gren kan återskapas vid behov.
Förra inventeringen (2026-11-29, `057ac76`, 144 grenar) ligger oförändrad i [`arkiv/GRENSTADNING-2026-11-29.md`](arkiv/GRENSTADNING-2026-11-29.md).

## Sammanfattning

| Kategori | Antal | Klassning | Förslag |
| --- | ---: | --- | --- |
| `origin/main` | 1 | huvudgren | **behåll** |
| Öppna PR:er (`pågående PR`) | 0 | – | – |
| A. Grenens spets finns redan i `main` (`git branch -r --merged origin/main`) | 86 | `ersatt/äldre experiment` | kan raderas: inget arbete går förlorat |
| B. Squash-sammanslagen PR, grenens spets är exakt PR:ens sista commit (`git branch -r --no-merged origin/main`, men PR `MERGED`) | 118 | `ersatt/äldre experiment` | kan raderas: innehållet finns i `main` via squash-commit |
| C. Ingen PR, ersatt av senare commit på `main` | 1 | `ersatt/äldre experiment` | kan raderas efter en blick (se avsnitt C) |
| **Totalt utöver `origin/main`** | **205** | | **förslag: alla 205 raderas, `main` behålls** |

**Så har grenarna klassats** (går att köra om med samma steg):

1. `git merge-base --is-ancestor <gren> origin/main`: spetsen finns i `main` → A.
2. Annars: grenens PR hämtad ur GitHubs API (`pulls?state=all`). Om PR:en är `MERGED` och grenens spets är *exakt*
   PR:ens `head.sha` (inga commits efter sammanslagningen) → B. Squash-merge skapar en ny commit på `main`, därför listar
   `git branch -r --no-merged origin/main` dessa grenar trots att allt är inne.
3. Resten granskas för hand → C.

Inga grenar har commits efter sin PR:s sammanslagning, och ingen gren har en öppen eller stängd-men-osammanslagen PR
som inte redan finns i `main`. `rapport/ai-resonemang` (#211), som var den enda pågående PR:en vid förra
inventeringen, är sammanslagen och ligger nu i kategori A.

**Att tänka på före radering:** en raderad gren kan återskapas från sin SHA (kolumnen *Commit*) så länge GitHub
behåller commiten; PR-sidorna på GitHub ligger kvar. Grenen för den här PR:en (`claude/project-thread-imlmr6`)
tas bort först när PR:en är sammanslagen.

## C. Ersatt utan PR – granska innan radering

| Gren | Senaste datum | Commit | Senaste commit-titel | Bedömning |
| --- | --- | --- | --- | --- |
| `t20-gemensam-karna` | 2026-11-21 | `f3ee083` | T20: gemensam kärna – K20-frågor, lösarregister, rutvis cache och jämförelser | En commit som inte finns ordagrant i `main`. Filerna den lägger till (`src/karna/`, `docs/ANSLUTA_LOSARE.md`, `tasks/T20-karna.md` m.fl.) kom in i `main` med `f98e9e6` *Slå ihop kärnorna: fas 0 + T20-körmotor* och har ändrats många gånger sedan. **Kan raderas.** |

## A. Spetsen finns redan i `main` (86 st)

| Gren | Senaste datum | Commit | PR | Senaste commit-titel | Förslag |
| --- | --- | --- | --- | --- | --- |
| `fix/vmi-cc0-license` | 2026-12-02 | `1416ea7` | #252 (MERGED) | geografi: ange CC0-licens för Naturvårdsverkets VMI i markunderlag.py | kan raderas |
| `fix/recipient-nmd-och-vatten-fokus` | 2026-12-02 | `721b9fa` | #253 (MERGED) | fix(vatten,geografi): NMD-recipienter för breda vattendrag och fokusbeskärning för vattenberäkningar | kan raderas |
| `fix/dynamik-ram-och-2d-rust-vatten` | 2026-12-02 | `72497a4` | #254 (MERGED) | fix(webb): auto subgrid_faktor=3 för 2D-skyfall över 250k råceller så CX23-tidsgränsen hålls | kan raderas |
| `feat/versioned-s3-and-horizon-carryover` | 2026-12-02 | `7dec31c` | #251 (MERGED) | geografi: versionssäkra S3-nycklar och spårbar horisont-carryover vid DEM-diff | kan raderas |
| `feat/m7-spar-1-6-hardening` | 2026-12-02 | `c859ee6` | #250 (MERGED) | test(e2e): skala bullers tidsgräns i E2E med FLODEN_TIDSFAKTOR | kan raderas |
| `fix/m5-karta-kodversion-sparbarhet` | 2026-12-01 | `f2ebac5` | #249 (MERGED) | fix(rapport): pina kartans kodversion och bakåtkompatibel spårbarhetskontroll | kan raderas |
| `docs/m5-status-rollup` | 2026-12-01 | `ef0dff8` | #248 (MERGED) | docs: sammanställ slutstatus för M1-M5 i STATUS.md | kan raderas |
| `fix/m4-dagsljus-korplan-samlad-luft-skiss` | 2026-11-30 | `f4a1360` | #238 (MERGED) | M4: Fixa dagsljus pre-flight och samlad luft_skiss utan luft.mkn | kan raderas |
| `fix/m4-ai-token-budget-och-granskare` | 2026-11-30 | `4159aab` | #246 (MERGED) | fix(rapport): höj tokenbudget för samlad rapport och undvik granskar-motsägelse | kan raderas |
| `fix/m4-ai-skisskontroll-sammanhangande-och-granskare` | 2026-11-30 | `fd81f35` | #247 (MERGED) | fix(rapport): tillåt negerad sammanhängande tid och synka granskarschema | kan raderas |
| `fix/m4-ai-sammanfattning-analys-ekoskrivbord` | 2026-11-30 | `6193233` | #244 (MERGED) | fix(rapport): skicka fraga/status/lage till granskare och skilj planomrade/buffert i ekologibelagg | kan raderas |
| `fix/m4-ai-resonemang-sammanfattning-analys` | 2026-11-30 | `a39e5ac` | #242 (MERGED) | M4: Tydligare översiktsgranskning och snävare stoder i sammanfattning/analys/diskussion | kan raderas |
| `fix/m4-ai-resonemang-pdf-korval` | 2026-11-30 | `70c2be7` | #239 (MERGED) | Fixa falskt utslag i _bullertext på 8+ hex-hashar som slutar på db/dba/dbc | kan raderas |
| `fix/m4-ai-resonemang-belagg-forsok` | 2026-11-30 | `09f3c55` | #241 (MERGED) | M4: Skicka belagg-metadata till granskare, MAX_FORSOK=3 och förbjud lämplig även vid PBL-referens | kan raderas |
| `fix/m4-ai-granskare-kan-inte-avgoras` | 2026-11-30 | `a9a7c4b` | #245 (MERGED) | fix(rapport): klargör kan_inte_avgoras, belagg.tid och översiktsgranskning | kan raderas |
| `fix/m4-ai-granskare-enhet-ekoskrivbord` | 2026-11-30 | `d54bb50` | #243 (MERGED) | M4: Lägg till enhet i granskarprompt och rätta ekoskrivbord-mottagare till plan- och buffertområde | kan raderas |
| `fix/m4-ai-fordjupning-granskarprompt` | 2026-11-30 | `f69ea4f` | #240 (MERGED) | M4: Skicka även kan_inte_avgoras till granskarprompt och förtydliga VSC/schablonvikter | kan raderas |
| `fix/m3-utv-geografi-lista-lager-summary` | 2026-11-30 | `b756bb8` | #236 (MERGED) | Expose read-only open geography layer summaries in utv_geografi_lista | kan raderas |
| `fix/m3-trafikverket-artdatabanken-schemas` | 2026-11-30 | `3772e1c` | #234 (MERGED) | fix(data_inlasning): align Trafikverket Trafik v1.2 & SLU SOS Extended schemas + OSL hardening | kan raderas |
| `fix/m3-sos-dense-tile-split` | 2026-11-30 | `f8854a8` | #235 (MERGED) | fix(artdatabanken): deeper quadtree + date-bisection fallback for dense SOS hotspots | kan raderas |
| `feat/r2-hardening-samlad-ai-rapport` | 2026-11-30 | `b709f64` | #233 (MERGED) | docs(status): record M2 validation results and fix 2 flaky test preconditions | kan raderas |
| `feat/m4-ekologi-mcp-analys` | 2026-11-30 | `1e9eceb` | #237 (MERGED) | M4: Fixa ekologi pre-flight och exponera GYF/UTCI/luft_skiss på MCP | kan raderas |
| `rapport/ai-resonemang` | 2026-11-29 | `a950089` | #211 (MERGED) | docs: VANTAR-PA-JOEL efter beslut om PR #211 | kan raderas |
| `perf/cuda-fused-horisont-rawkernel` | 2026-11-29 | `e416b3d` | #231 (MERGED) | perf(dagsljus): fuserad CUDA RawKernel för alla horisontriktningar i 1 GPU-start | kan raderas |
| `feat/sg2-stadsbatch-fysik-och-synk` | 2026-11-29 | `18b8f56` | #228 (MERGED) | feat(geografi): härda stadsbatch-fysik, S3-tilläggslager, LRU-rutcache och A18 mappa_horisont | kan raderas |
| `feat/sg2-s3-projekt-komplettera-cli` | 2026-11-29 | `9fcbe4e` | #229 (MERGED) | Härda S3-rutkälla, CX23-hämtning, projektflöden och stadsbatch-CLI (Wave 2 PR 2) | kan raderas |
| `feat/sg2-nan-osaker-data-e2e` | 2026-11-29 | `bc76af6` | #230 (MERGED) | Härda NaN & osäker data (osaker_data) 100 % end-to-end utan höjdgissning (SG2 PR 3) | kan raderas |
| `design/redigera-meny` | 2026-11-29 | `33bede7` | #212 (MERGED) | Webb: ritpanel som ämnesblock, lugnare valda knappar, ordmärket på inloggningssidan | kan raderas |
| `design/rapportmall-v2` | 2026-11-29 | `45115ab` | #210 (MERGED) | Rapportmall v2: utredningsdisposition med framsida och teknisk bilaga som eget dokument | kan raderas |
| `feat/goteborg-luft-trafik-och-p2-puts` | 2026-11-28 | `23de162` | #207 (MERGED) | fix(rapport): synka EKOLOGI_KANSLIGHET_ENHET i meta och begränsa keepWithNext till kompakta tabeller | kan raderas |
| `design/c5-rapport` | 2026-11-28 | `c76a048` | #209 (MERGED) | Rapport: smal brödtextspalt (106 mm, 11/16 pt) enligt C5 | kan raderas |
| `design/c5-grafisk-profil` | 2026-11-28 | `505df90` | #208 (MERGED) | Riktlinje och STATUS: rapportexporten enligt C5 (gren design/c5-rapport) | kan raderas |
| `feat/s3-gpu-k1-sync` | 2026-11-27 | `3c124e8` | #195 (MERGED) | feat(s3-gpu): K38-safe S3 K1 sync bridge, Colab S3 source, GPU LRU streaming & MCP ergonomics (PR-5) | kan raderas |
| `feat/rapport-gyf-utci` | 2026-11-27 | `1318f98` | #196 (MERGED) | fix(rapport): validera scenario-slug och spärra sökvägsflykt/symlänkar i gyf_utci_belagg | kan raderas |
| `feat/rapport-goteborg-r2` | 2026-11-27 | `c6a805f` | #191 (MERGED) | fix(rapport): Göteborg R2 rain provenance, vatten.2d, beställning slugs, scale note (PR-2) | kan raderas |
| `feat/mcp-ergonomi-och-enheter` | 2026-11-27 | `316ca03` | #192 (MERGED) | fix(mcp,figurer): BestallningFel, svf_min-enhet, vattenmask, projekt-utsnitt och K38-säker rapport_export_hamt | kan raderas |
| `feat/goteborg-distrikt-och-t09b` | 2026-11-27 | `7bc7589` | #194 (MERGED) | fix(pr4): move T09b test to tests/verktyg to avoid ruff src shadowing + fix vattenytor docstring | kan raderas |
| `feat/etapp3-planerarrapporter` | 2026-11-27 | `44dc283` | #200 (MERGED) | fix(rapport): exakt tröskelsumma, negativ RH 2000-höjd & ren figurfot | kan raderas |
| `feat/etapp2-vanster-skikt-ux` | 2026-11-27 | `cd86e35` | #199 (MERGED) | feat(webb): vänsterställd 6-domäns skikt-UX i Steg 2 (Etapp 2) | kan raderas |
| `feat/etapp1-stadsgeometri-k1` | 2026-11-27 | `095f0a5` | #197 (MERGED) | fix(geometri): rätta NMD-kod 3/41 i markslag och hashad cachekoll i hamta_nmd | kan raderas |
| `feat/etapp1-kantsten-flodesvagar` | 2026-11-27 | `4850a23` | #198 (MERGED) | feat(sankgraf,webb): kantstensmedvetna och kartografiskt mjuka flödesvägar med riktningspilar (Etapp 1B) | kan raderas |
| `feat/dagsljus-mosaik-klipp` | 2026-11-27 | `f29c25d` | #193 (MERGED) | Beskär dagsljusmosaik till påverkansradie (P0-1) och FLODEN_COMMIT-fallback (P1-1) | kan raderas |
| `feat/api1-trafik-buller` | 2026-11-27 | `d025e96` | #202 (MERGED) | feat(trafik,buller): Etapp 1 Trafikverket API, K46 lager.trafik, klickbara väglänkar & Haga bryt_mur-fix | kan raderas |
| `readme-kort` | 2026-11-23 | `e7379ff` | #48 (MERGED) | Kort README; översikten flyttad till docs/KOM-IGANG.md | kan raderas |
| `overfall-projekt` | 2026-11-23 | `542adc8` | #46 (MERGED) | Merge origin/main (granskningsuppföljning) in i overfall-projekt | kan raderas |
| `logg-sub-fix` | 2026-11-23 | `68c1dfb` | #50 (MERGED) | Test: Annas sub utan hexsiffror, så att loggtestet inte faller slumpvis | kan raderas |
| `inloggningssida` | 2026-11-23 | `caba7a3` | #49 (MERGED) | Merge remote-tracking branch 'origin/main' into inloggningssida | kan raderas |
| `granskning-uppfoljning` | 2026-11-23 | `cdb505f` | #47 (MERGED) | EA-tidstest: gräns 7,5 s efter CFL med u_max (55 % fler tidssteg, uppmätt) | kan raderas |
| `drift-asgi` | 2026-11-23 | `71e6854` | #45 (MERGED) | Drift: commit i /api/halsa, rätt text för utloggade på startsidan | kan raderas |
| `webb-begriplig` | 2026-11-22 | `4a18749` | #33 (MERGED) | Merge origin/main (Lantmäteriet-hämtning) och test för områdesfrågorna | kan raderas |
| `vy-3d` | 2026-11-22 | `d40e733` | #37 (MERGED) | Merge remote-tracking branch 'origin/main' into vy-3d | kan raderas |
| `vatten-tydligt-fel` | 2026-11-22 | `1a21fae` | #36 (MERGED) | Vatten: begripligt besked och varning när ett ritat hus stänger in vatten | kan raderas |
| `takvatten` | 2026-11-22 | `3baa610` | #39 (MERGED) | Vatten: takvatten (brutet tak som standard) och avtappning som parameter | kan raderas |
| `slutsanka` | 2026-11-22 | `30bebca` | #38 (MERGED) | Vatten: slutsänkor (slutna kvarter) i sänkgraf, dynamik och lokal omräkning (K2/v2) | kan raderas |
| `rapport-stil` | 2026-11-22 | `2ca8660` | #43 (MERGED) | Merge origin/main (S1 drift) in i rapport-stil | kan raderas |
| `rapport-serif` | 2026-11-22 | `ef76514` | #44 (MERGED) | Rapporter: serif i brödtexten (Gelasio/Georgia, versala siffror), sans i rubriker och tabeller | kan raderas |
| `rapport-r1` | 2026-11-22 | `1d8087e` | #41 (MERGED) | Konto: godta bara kanonisk base64 i sessionskakan (slumpvis CI-fel) | kan raderas |
| `mcp-server` | 2026-11-22 | `5ab5d32` | #40 (MERGED) | MCP: tak är inte mark i jämförelser och punktvärden | kan raderas |
| `kartverktyg` | 2026-11-22 | `735d523` | #35 (MERGED) | Kartan: lagerpanel och rita planförslag (porterat från O-Tid) | kan raderas |
| `drift-d1-docker` | 2026-11-22 | `4561522` | #42 (MERGED) | S1: rapportexporten (Word/PDF) med i avbildningen | kan raderas |
| `webb-produkt` | 2026-11-21 | `b7f13a3` | #26 (MERGED) | Test: FLODEN_TIDSFAKTOR skalar EA-fallens tidsgräns på belastade maskiner (standard 1) | kan raderas |
| `webb-layout` | 2026-11-21 | `34961eb` | #13 (CLOSED) | Slå ihop kärnan (fas0-2) i webb | kan raderas |
| `vatten-blaytor` | 2026-11-21 | `a74e292` | #12 (CLOSED) | Slå ihop kärnan (fas0-2) i vatten | kan raderas |
| `regn-stockholm` | 2026-11-21 | `49881b7` | #27 (MERGED) | Regn: Stockholmsregn 2024 (Tabell 7) som IDF-källa | kan raderas |
| `python-312` | 2026-11-21 | `e047d7c` | #32 (MERGED) | Python 3.11–3.13: spärra 3.14 (låsta beroenden saknar hjul) och visa python3.12 i README | kan raderas |
| `otid-lyft-geodata` | 2026-11-21 | `163b5e1` | #10 (MERGED) | Driftplan: egen server, kopierat kontosystem, SSO och koppling till förvaltning | kan raderas |
| `markslag-dwg` | 2026-11-21 | `60efb66` | #25 (MERGED) | Stockholms lagergrammatik som standardprofil, K9-ordning i vattnet, belagd yta i CLI | kan raderas |
| `luft-3d` | 2026-11-21 | `7552fe7` | #15 (MERGED) | Luft: demobilder omkörda med rättad vindrand | kan raderas |
| `lantmateriet-hamtning` | 2026-11-21 | `86fc2f8` | #34 (MERGED) | Data: hämta laser, ortofoto och byggnader från Lantmäteriet och bygg K1 v2-rutor (T01c) | kan raderas |
| `konto-google` | 2026-11-21 | `90be5b7` | #28 (MERGED) | Konton: Google-inloggning nu, förberett för SSO (Entra/OIDC) | kan raderas |
| `karna-sammanslagen` | 2026-11-21 | `f98e9e6` | #14 (CLOSED) | Slå ihop kärnorna: fas 0 (K9/K10, nodgraf) + T20-körmotor (K20–K22) | kan raderas |
| `k2-lasare` | 2026-11-21 | `f502c05` | #16 (CLOSED) | K2-läsare: sänkgrafen läses tillbaka exakt, vatten slutar använda pickle | kan raderas |
| `integration-2026-11-21` | 2026-11-21 | `9b55098` | – | STATUS: integration – provsammanfogning av #10–#18 | kan raderas |
| `geometri-k1v2` | 2026-11-21 | `d13eb15` | #21 (MERGED) | STATUS: rättar skrivfel | kan raderas |
| `geometri-anslutning` | 2026-11-21 | `b90cb6c` | #29 (MERGED) | Luft och buller på gemensam geometri (K1 v2, K11, markklasser) | kan raderas |
| `fix-k1-deflate` | 2026-11-21 | `92df804` | #23 (MERGED) | K1-raster: läs deflate i las_geotiff och rätta strip-offset vid kort GDAL_NODATA | kan raderas |
| `fas3-rust` | 2026-11-21 | `69d0122` | #18 (CLOSED) | Fas 3, del 1: 2D-lösaren (lokal tröghet) i Rust med rayon | kan raderas |
| `fas3-fysik` | 2026-11-21 | `aa7013b` | #17 (CLOSED) | STATUS: fas 3 | kan raderas |
| `fas0-2` | 2026-11-21 | `8fcea76` | #11 (CLOSED) | STATUS: kärna, vatten och webb | kan raderas |
| `demo-visning` | 2026-11-21 | `f530d2f` | #31 (MERGED) | Demo: luft ej förkörd, PLAN och STATUS, skärmbilder | kan raderas |
| `dagsljus-fas1b` | 2026-11-21 | `81319a0` | #24 (MERGED) | Dagsljus: konservativ påverkansradie (+ en celldiagonal); BESLUT-raden blir öppet beslut | kan raderas |
| `dagsljus-fas1` | 2026-11-21 | `02f2113` | #22 (MERGED) | Dagsljus fas 1: CLI (demo, bench), testsvit grupp E, docs/DAGSLJUS.md, PLAN och STATUS | kan raderas |
| `buller-ps2-pagaende` | 2026-11-21 | `b8bb734` | – | PÅGÅENDE, OTESTAT: P-S2 terräng och skärmar in i kärnan (avbrutet av omstart) | kan raderas |
| `buller-ps2` | 2026-11-21 | `1a4657a` | #30 (MERGED) | Merge origin/main (372445f) into buller-ps2 | kan raderas |
| `buller-nord2000` | 2026-11-21 | `f6c59eb` | #20 (MERGED) | Slå ihop main (9b55098, #10–#18) i buller-nord2000 | kan raderas |
| `beslut-2026-11-21` | 2026-11-21 | `372445f` | #19 (MERGED) | BESLUT: beslut fattade i samlad tråd; PLAN: T01–T10 klara på syntetiska data | kan raderas |

## B. Squash-sammanslagna PR:er (118 st)

| Gren | Senaste datum | Commit | PR | Senaste commit-titel | Förslag |
| --- | --- | --- | --- | --- | --- |
| `s5k-arbetare` | 2026-12-11 | `f3271eb` | #262 (MERGED) | Merge remote-tracking branch 'origin/main' into s5k-arbetare | kan raderas |
| `p1c-uppstroms-metod` | 2026-12-11 | `c0b1b8b` | #270 (MERGED) | Merge remote-tracking branch 'origin/main' into p1c-uppstroms-metod | kan raderas |
| `feat/spar-p-etapp5` | 2026-12-11 | `04ce97b` | #285 (MERGED) | sankgraf(uppstroms): >12M arbetare, exakt takvatten-volym, K52-spärr & Gate 2-fixar | kan raderas |
| `feat/spar-b-snabbskiss` | 2026-12-11 | `7f9498d` | #286 (MERGED) | snabbskiss(webgpu): K51 API, fonster-WGSL < 10 s, Steg 2 UI & Gate 2-fixar (Fas 4) | kan raderas |
| `feat/s5k-https-arbetare` | 2026-12-11 | `f5ae35e` | #283 (MERGED) | test(webb): ersätt botocore.ClientError-import med _MockClientError utan [s3] | kan raderas |
| `feat/hjalp-guide` | 2026-12-11 | `0ed3a4f` | #232 (MERGED) | hjalp: aktualisera efter Fas 1-4 och lazy-ladda #/hjalp i router.ts (Fas 5B) | kan raderas |
| `feat/e4-dagsljus-2term-och-dynamik` | 2026-12-11 | `fff3891` | #282 (MERGED) | Etapp 4: 2-terms dagsljusmodell, luftkalibrering och vatten.dynamik | kan raderas |
| `feat/buller-sparb-inkoppling` | 2026-12-11 | `4c48a2a` | #288 (MERGED) | buller(sparb): regenerera OM-FLODEN, ta bort hakparentes i BullerSkiss och fånga LappFel | kan raderas |
| `feat/buller-skiss-vaxel` | 2026-12-11 | `5e51288` | #284 (MERGED) | Merge remote-tracking branch 'origin/main' into feat/buller-skiss-vaxel | kan raderas |
| `feat/a13-och-stadning` | 2026-12-11 | `75288dd` | #287 (MERGED) | docs(vantar): bevara 057ac76-diskfynd i A16 och markera PR #286 som mergad | kan raderas |
| `plan-etapp-2-4` | 2026-12-08 | `1470681` | #279 (MERGED) | PLAN och STATUS: etapp 2–4 klara | kan raderas |
| `plan-e4-matt` | 2026-12-08 | `e242eaa` | #281 (MERGED) | PLAN: etapp 4, servern mätt (#280) | kan raderas |
| `e4-server-kalibrering` | 2026-12-08 | `b3889ed` | #280 (MERGED) | Etapp 4: varningstexten, radlängd | kan raderas |
| `e4-forhandsgranskning` | 2026-12-06 | `2c9b96b` | #274 (MERGED) | Merge remote-tracking branch 'origin/main' into e4-forhandsgranskning | kan raderas |
| `e3-6-rapportjobb` | 2026-12-06 | `eada6b6` | #277 (MERGED) | Sammanfoga main (STATUS.md som union) | kan raderas |
| `e3-6-ostadigt-test` | 2026-12-06 | `b192a75` | #278 (MERGED) | 3.6: ostadigt test, det andra rapportjobbet får den vanliga stegfristen | kan raderas |
| `e3-4-rapportkontroll` | 2026-12-06 | `3cc114f` | #275 (MERGED) | Merge remote-tracking branch 'origin/main' into e3-4-rapportkontroll | kan raderas |
| `e3-2-ekologi` | 2026-12-06 | `2ccb79a` | #276 (MERGED) | Merge remote-tracking branch 'origin/main' into e3-2-ekologi | kan raderas |
| `wgpu-etapp1` | 2026-12-05 | `6564529` | #266 (MERGED) | Merge remote-tracking branch 'origin/main' into wgpu-etapp1 | kan raderas |
| `p1b-randinflode` | 2026-12-05 | `0e9756b` | #269 (MERGED) | P1b: resultat, README-avsnitt för ägaren och STATUS-post | kan raderas |
| `e3-5-webb` | 2026-12-05 | `fd2600f` | #273 (MERGED) | Paket 3.5 efter granskning: prövad läsarspärr, fler spärrade knappar, tomt förslag och råd i förslagsvägen, ej | kan raderas |
| `e3-3-mcp` | 2026-12-05 | `71df0c3` | #272 (MERGED) | Paket 3.3: STATUS efter granskningen | kan raderas |
| `e3-1-skuggmask` | 2026-12-05 | `012af88` | #271 (MERGED) | Etapp 3.1: STATUS, röktest efter granskningsrättningarna | kan raderas |
| `e2-1-ko` | 2026-12-05 | `9710e4f` | #268 (MERGED) | Merge remote-tracking branch 'origin/main' into e2-1-ko | kan raderas |
| `wgpu-snabbskiss` | 2026-12-04 | `3532359` | #265 (MERGED) | Merge remote-tracking branch 'origin/main' into wgpu-snabbskiss | kan raderas |
| `p1-matning` | 2026-12-04 | `684704a` | #267 (MERGED) | P1 (G2): mät tillrinning uppströms i skyfallet (bench/tillrinning) | kan raderas |
| `e2-3-webb` | 2026-12-04 | `e1cfb3e` | #263 (MERGED) | Merge remote-tracking branch 'origin/main' into e2-3-webb | kan raderas |
| `e1-5-drift` | 2026-12-04 | `18f6034` | #260 (MERGED) | STATUS: post 1.5 uppdaterad efter granskningsrundan | kan raderas |
| `e1-4-webb-vantan` | 2026-12-04 | `195c0d8` | #259 (MERGED) | Paket 1.4: granskningens anmärkningar på väntan (PR #259) | kan raderas |
| `e1-1-livscykel` | 2026-12-04 | `c2a8b43` | #261 (MERGED) | test(geografi): simulerad pågående körning tar ägarlåset (åtgärdsplan 1.1) | kan raderas |
| `e0-6-granser` | 2026-12-04 | `7d1400a` | #264 (MERGED) | Paket 0.6: mål och gränser (ersätter A13) och frysning av bredden | kan raderas |
| `e0-5-bullerbeslut` | 2026-12-04 | `db39914` | #258 (MERGED) | Merge remote-tracking branch 'origin/main' into e0-5-bullerbeslut | kan raderas |
| `e0-4-kontrollsummelas` | 2026-12-04 | `6a61106` | #257 (MERGED) | Merge remote-tracking branch 'origin/main' into e0-4-kontrollsummelas | kan raderas |
| `e0-2-matfall` | 2026-12-04 | `5d74e9e` | #256 (MERGED) | bench: rättningar efter granskning av mätfallet (paket 0.2) | kan raderas |
| `e0-1-roktest` | 2026-12-04 | `f82ff45` | #255 (MERGED) | Merge remote-tracking branch 'origin/main' into e0-1-roktest | kan raderas |
| `status-nattpass` | 2026-11-26 | `af827c5` | #136 (MERGED) | docs: uppdatera STATUS.md för sammanslagna PR #128-#135 på main | kan raderas |
| `sektion-och-sol-api` | 2026-11-26 | `388af22` | #135 (MERGED) | webb: koppla sektions-API (/sektion) och dagsljusparametrar (sol) | kan raderas |
| `nulage-persistens-och-menyer` | 2026-11-26 | `9ffaa9c` | #140 (MERGED) | Återladda sparat nuläge/förslag och gör kartmenyer hopfällbara | kan raderas |
| `matte-ux-och-docs` | 2026-11-26 | `f913e1f` | #139 (MERGED) | Synka OM-FLODEN.md och webb/src/om/data.generated.ts med metodregistret | kan raderas |
| `matte-rust-2d-rutor` | 2026-11-26 | `12351da` | #137 (MERGED) | tvad: anvand_rust=None (auto >= 20000 celler) och konsistent vattenytevillkor | kan raderas |
| `matte-eko-sol-api` | 2026-11-26 | `3576613` | #138 (MERGED) | webb: exponera ekologins kansighet, CELF-endpoints och momentan skuggmask | kan raderas |
| `inkrementell-k21` | 2026-11-26 | `9a5511b` | #141 (MERGED) | kärna: inkrementell sänkgraf och dagsljushorisont i K21 | kan raderas |
| `forberakning-s3-webb` | 2026-11-26 | `c6fa647` | #142 (MERGED) | geografi/webb: S3-läsning med lokal LRU-cache och webb-API för förberäknade rutor | kan raderas |
| `arbetsyta-integration` | 2026-11-26 | `5d123bb` | #134 (MERGED) | webb: full UX-integration i arbetsyta (sektion, tidsspelare, grundkarta, O-Tid, sol/ekologi) | kan raderas |
| `svartvit-nycklar` | 2026-11-25 | `a2b1e02` | #128 (MERGED) | Återställ stramt svartvitt UI-tema och kompakt layout på #/nycklar | kan raderas |
| `sektion-modul` | 2026-11-25 | `6819c1f` | #132 (MERGED) | Lägg till kärnmoduler för SCALGO-liknande sektioner (floden-sektion/v1) | kan raderas |
| `regn-och-djup` | 2026-11-25 | `6b41670` | #130 (MERGED) | webb: reglerbara regnparametrar och 6-stegs vattendjupfärger | kan raderas |
| `projektinstallningar` | 2026-11-25 | `de4d5db` | #119 (MERGED) | Merge remote-tracking branch 'origin/main' into projektinstallningar | kan raderas |
| `plan-lagesbild` | 2026-11-25 | `21e148f` | #117 (MERGED) | Merge remote-tracking branch 'origin/main' into plan-lagesbild | kan raderas |
| `om-floden` | 2026-11-25 | `a7f88da` | #112 (MERGED) | Om Floden: sida i appen och dokument genererade ur data/om/floden.toml, plan och jämförelse | kan raderas |
| `nytt-projekt-karta` | 2026-11-25 | `d0ee424` | #109 (MERGED) | Geografiprojekt: Resultat utan projektets exempel, Välj frågor sparar först, CSP blob/data, prov, dokument | kan raderas |
| `lista-utan-karta` | 2026-11-25 | `50b7279` | #111 (MERGED) | Projektlistan: rita direkt, fyll detaljer efter hand, kartfel stoppar inte listan | kan raderas |
| `kart-grund-moduler` | 2026-11-25 | `f5ba82c` | #131 (MERGED) | webb: tidsspelare, grundkarteväljare, utökad GeoJSON-import, markvolym och ekologi dPC | kan raderas |
| `gpu-batch` | 2026-11-25 | `4007cbc` | #114 (MERGED) | Merge origin/main i gpu-batch (lös STATUS.md) | kan raderas |
| `goteborg-vattenytor` | 2026-11-25 | `ada2822` | #116 (MERGED) | Vattenytor: en plan nivå per vattenyta (median längs stranden) | kan raderas |
| `flodesvagar-trad` | 2026-11-25 | `71ff393` | #113 (MERGED) | Merge remote-tracking branch 'origin/main' into flodesvagar-trad | kan raderas |
| `dynamik-tid-backend` | 2026-11-25 | `71a3109` | #133 (MERGED) | Dynamik v3: tidsserie, kvantiserade tidssteg, regntyp och API | kan raderas |
| `baskarta-3d-kantsten` | 2026-11-25 | `622102d` | #115 (MERGED) | Testsvit: grupp A har nu 15 fall (A5b) | kan raderas |
| `arbetsyta-flode` | 2026-11-25 | `597c6ce` | #129 (MERGED) | webb: sammanhållen arbetsyta (Nuläge först), 3-stegsflöde, regnväljare, skalstock och breddmätning | kan raderas |
| `alla-analyser-visuellt` | 2026-11-25 | `e866d0a` | #110 (MERGED) | Alla analyser som kartlager i steg 4: väljaren Visa, sänkor, flödesvägar och VSC som vektorlager | kan raderas |
| `webb-metodsida-avvikelser` | 2026-11-24 | `3bbb679` | #75 (MERGED) | webb & metodregister: lägg till avsnittet Kända avvikelser och begränsningar på #/matematik | kan raderas |
| `webb-intervall-och-bullerskarmar` | 2026-11-24 | `d911f26` | #79 (MERGED) | webb: visa intervall for vatten, SVF och MKN samt bullerskarmar i resultatpanelen | kan raderas |
| `ux-steg3-nytt` | 2026-11-24 | `89c2d43` | #98 (MERGED) | U4: fel med handling, fast handlingsrad i steg 3 och 5, steg 3 utan förslag, ordlista | kan raderas |
| `ux-genomgang` | 2026-11-24 | `1e7d0b5` | #93 (MERGED) | Roller i klartext, formulärlayout på kontosidorna, rapporttext på projektsidan; PLAN och STATUS (U1) | kan raderas |
| `tak-under-mark` | 2026-11-24 | `aff79e7` | #108 (MERGED) | Byggnader: takhöjd ur källan under eller nära marken ignoreras med varning | kan raderas |
| `stockholm-baskarta` | 2026-11-24 | `f1b6e21` | #83 (MERGED) | Stockholm: byggnader ur en lokal, stängd baskartefil (--baskarta-fil) | kan raderas |
| `skarv-och-3d` | 2026-11-24 | `139a2c0` | #105 (MERGED) | R5 skarv i klienten och R6 3D: takformer, ny mark, slänter och murar | kan raderas |
| `skapa-i-webben` | 2026-11-24 | `471f08e` | #81 (MERGED) | Nytt projekt: arealtexten via tal.ts (decimalkomma-regeln efter sammanslagning med #80) | kan raderas |
| `ritverktyg-prov` | 2026-11-24 | `63e5295` | #107 (MERGED) | Merge remote-tracking branch 'origin/main' into ritverktyg-prov | kan raderas |
| `ritverktyg-design` | 2026-11-24 | `d850c9e` | #101 (MERGED) | Merge remote-tracking branch 'origin/main' into ritverktyg-design | kan raderas |
| `ritlager` | 2026-11-24 | `4ac52b5` | #103 (MERGED) | Merge remote-tracking branch 'origin/main' into ritlager | kan raderas |
| `rapporter-fler` | 2026-11-24 | `2dde8de` | #82 (MERGED) | Webbflödet: ekologins förklaring pekar på MCP (R2-mallen finns där) | kan raderas |
| `rapport-anvandarval` | 2026-11-24 | `c2a5fc1` | #97 (MERGED) | STATUS: mätvärden efter sammanslagning | kan raderas |
| `polygon-avgransning` | 2026-11-24 | `04d246d` | #95 (MERGED) | Avgränsningen som riktig polygon i Nytt projekt (S5b) | kan raderas |
| `nord2000-stadsgata-pos4` | 2026-11-24 | `3f56b9c` | #86 (MERGED) | buller: andra ordningens reflektioner for skarmad parallellgata (N18S4 godkand, 4/4 stadsgata) | kan raderas |
| `nord2000-stadsgata` | 2026-11-24 | `6304625` | #78 (MERGED) | buller: stadsgata (N18S1-N18S4) med 1:a och 2:a ordningens fasadreflektioner | kan raderas |
| `nord2000-skog-och-utredning` | 2026-11-24 | `eb06abb` | #84 (MERGED) | Merge remote-tracking branch 'origin/main' into nord2000-skog-och-utredning | kan raderas |
| `nord2000-kurvig-och-motvind` | 2026-11-24 | `54ad05b` | #90 (MERGED) | Merge remote-tracking branch 'origin/main' into nord2000-kurvig-och-motvind | kan raderas |
| `nord2000-arsmedel-och-kurvig-vag` | 2026-11-24 | `3c11f9b` | #76 (MERGED) | buller: delmodell 11 fasadreflektion, vagkantsprofil och korare for kurvig vag | kan raderas |
| `mark-i-nivaer` | 2026-11-24 | `9f81410` | #102 (MERGED) | R4: mark i nivåer i kärnan (lutande yta, delta_m, exakt kant, slänt) | kan raderas |
| `luft-rapport` | 2026-11-24 | `06f5d85` | #94 (MERGED) | Merge remote-tracking branch 'origin/main' into luft-rapport | kan raderas |
| `linjeverktyg` | 2026-11-24 | `5d80b76` | #104 (MERGED) | R3: linjer och ytor i klienten, K9 brytlinje_ny/brytlinje_bort/oppning_ny räknas i skyfallet | kan raderas |
| `lantmateriet-produkter` | 2026-11-24 | `40f4cfa` | #89 (MERGED) | Merge remote-tracking branch 'origin/main' into lantmateriet-produkter | kan raderas |
| `lage-idag` | 2026-11-24 | `d44019b` | #99 (MERGED) | Dra in origin/main | kan raderas |
| `kartverktyg-geografi` | 2026-11-24 | `a5bfd0c` | #100 (MERGED) | Öppenhetskontrollen: en pågående körning utan färdigt manifest nekas inte (race i vanta) | kan raderas |
| `hojdmodell-kanthal` | 2026-11-24 | `8de1b92` | #106 (MERGED) | Höjdmodell: fyll nodata inom plattorna även vid rutans kant; hus utan markhöjd utelämnas med varning | kan raderas |
| `hojdmodell-fyll-hal` | 2026-11-24 | `4d38903` | #91 (MERGED) | Höjdmodell: fyll inneslutna hål (mark under byggnader saknas i Göteborgs DTM); markhöjd under hus tål NaN | kan raderas |
| `goteborg-baskarta-shp` | 2026-11-24 | `afd1a6d` | #87 (MERGED) | Merge remote-tracking branch 'origin/main' into goteborg-baskarta-shp | kan raderas |
| `ett-skal` | 2026-11-24 | `6e1c99d` | #96 (MERGED) | Merge remote-tracking branch 'origin/main' into ett-skal | kan raderas |
| `en-webb` | 2026-11-24 | `330b725` | #80 (MERGED) | Metodregistret: MKN-intervallet förblir api (som på main) | kan raderas |
| `ekologiguide` | 2026-11-24 | `7bc852d` | #88 (MERGED) | ekologi: en frågekatalog (EK-01 till EK-15), kontroll av borttagen dunge, Geotorget-länkar, AI-markering i REA | kan raderas |
| `ekologi-trad-kommun` | 2026-11-24 | `6b6f1e6` | #92 (MERGED) | STATUS: testresultat för trädlager och kommunförval | kan raderas |
| `dwgread-i-avbildningen` | 2026-11-24 | `53273fd` | #77 (MERGED) | Avbildningen: LibreDWG:s dwgread för kommunala DWG-baskartor (Göteborg) | kan raderas |
| `avbildning-main-tagg` | 2026-11-24 | `3d69b16` | #85 (MERGED) | Merge remote-tracking branch 'origin/main' into avbildning-main-tagg | kan raderas |
| `webb-intervall-ui` | 2026-11-23 | `08b0f7a` | #72 (MERGED) | webb: panel för monotona osäkerhetsintervall (vatten K40 & sol SVF K41) i kartsida | kan raderas |
| `ux-flode` | 2026-11-23 | `6795a3e` | #54 (MERGED) | Merge origin/main (R2) i ux-flode | kan raderas |
| `roller-org` | 2026-11-23 | `f4eae6a` | #70 (MERGED) | Merge origin/main i roller-org; BESLUT: organisationsroller och delning per projekt (Joels beslut) | kan raderas |
| `r2-dagsljus` | 2026-11-23 | `3c4d38b` | #53 (MERGED) | Merge origin/main i r2-dagsljus | kan raderas |
| `plan-oauth-sist` | 2026-11-23 | `e8ee984` | #65 (MERGED) | BESLUT: ekologiläge i Floden (Joels beslut) | kan raderas |
| `oauth-scope` | 2026-11-23 | `142098a` | #62 (MERGED) | OAuth: godta okänt scope från Claude-appen och utfärda mcp | kan raderas |
| `oauth-origin-null` | 2026-11-23 | `be07e35` | #61 (MERGED) | OAuth: godkännandet nekades med 403 (Origin: null) | kan raderas |
| `oauth-logg` | 2026-11-23 | `6e459b2` | #63 (MERGED) | OAuth/MCP: logga varje anrop (sökväg, status, klienttyp) för felsökning av Claude-appens koppling | kan raderas |
| `oauth-formfalt` | 2026-11-23 | `e913cae` | #64 (MERGED) | OAuth: godkännandesidans formulär saknade code_challenge_method och response_type | kan raderas |
| `nord2000-csr-och-snabbhet` | 2026-11-23 | `732b038` | #74 (MERGED) | Nord2000 P-S3: C_SR=max(p_G,1), konvex T1 och 3-8x snabbare kärna (39/80 godkända) | kan raderas |
| `neon-foljd` | 2026-11-23 | `e3d354d` | #59 (MERGED) | Merge origin/main (#58) i neon-foljd; projekt_id vid start av körningar, utredare krävs | kan raderas |
| `mcp-origin` | 2026-11-23 | `633a427` | #60 (MERGED) | MCP: släpp igenom Origin från Claude-appen (claude.ai, claude.com) | kan raderas |
| `mcp-fjarr` | 2026-11-23 | `b519482` | #58 (MERGED) | Merge origin/main i mcp-fjarr | kan raderas |
| `mac-baslinje` | 2026-11-23 | `d4d6528` | #55 (MERGED) | WebGPU-prov: Macens baslinje och godkänt efter andel celler | kan raderas |
| `inarbeta-steg-a` | 2026-11-23 | `dc3f443` | #57 (MERGED) | webb: koppla in buller-CELF/skuggzon och luft-MKN i webb-API (Steg B) | kan raderas |
| `goteborg-prov` | 2026-11-23 | `6c1b3e5` | #67 (MERGED) | Rätta sammanslagning i _projekt_for_analys (ekologi + beräkningsvägar) | kan raderas |
| `goteborg-kallor` | 2026-11-23 | `846e2e1` | #73 (MERGED) | Merge origin/main i goteborg-kallor; radlängd (ruff E501) | kan raderas |
| `forskning-sida` | 2026-11-23 | `dccd36e` | #69 (MERGED) | Matematik och forskning: samlat dokument per domän, metodregister och sida i appen (#/matematik) | kan raderas |
| `fix-webgpu-svf-precision` | 2026-11-23 | `4aba4be` | #71 (MERGED) | webgpu: heltalsräknare + korsprodukt-DDA i dagsljus_horisont.wgsl (eliminerar f32 ULP-drift) | kan raderas |
| `etapp1-drift-webb` | 2026-11-23 | `c8f6a46` | #51 (MERGED) | Etapp 1: nycklar, administration, städning och MCP i webben | kan raderas |
| `ekologi-natverk` | 2026-11-23 | `11ce3a3` | #68 (MERGED) | Merge origin/main i ekologi-natverk (efter Göteborgs filpaket): NMD/VMI-lager och kommunens höjdmodell i samma | kan raderas |
| `ekologi-lage` | 2026-11-23 | `db8fa56` | #66 (MERGED) | Merge remote-tracking branch 'origin/main' into ekologi-lage | kan raderas |
| `beslut-modell` | 2026-11-23 | `abd00ca` | #56 (MERGED) | BESLUT: AI-modell, Opus 5.5 på medel som tak, billigare där det räcker | kan raderas |
| `benchmark-svit` | 2026-11-23 | `8cb396b` | #52 (MERGED) | Merge origin/main in benchmark-svit (krockar med etapp 1 lösta) | kan raderas |
