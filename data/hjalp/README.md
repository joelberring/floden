# Hjälpen i Floden (`#/hjalp` och `docs/HJALP.md`)

Källan till hjälpsidan i appen (`#/hjalp`), till `docs/HJALP.md` och till MCP-verktyget `hjalp`.
Tre delar, en fil per del, i den här ordningen:

| Fil | Del | Vad den svarar på |
| --- | --- | --- |
| `anvanda.toml` | Så använder du Floden | Kom igång, stegen Projekt, Karta & analys och Rapport, Inställningar, tips och vanliga frågor |
| `teknik.toml` | Så fungerar Floden | Geografi, rutor, kärnan, frågor och körningar, lösarna per ämne, rapportkedjan, MCP och servern |
| `begransningar.toml` | Begränsningar just nu | Vad som inte går, inte är prövat eller inte får användas till något, per ämne och för plattformen |

Generera efter varje ändring:

```bash
python tools/generera_hjalp.py                 # skriv docs/HJALP.md och webb/src/hjalp/data.generated.ts
python tools/generera_hjalp.py --kontrollera   # felkod 1 om något glidit isär eller inte håller
```

`tests/gemensamt/test_hjalp.py` kör samma kontroll.

## Format

```toml
[del]
id = "anvanda"                 # anvanda | teknik | begransningar
rubrik = "Så använder du Floden"
uppdaterad = "2026-11-29"      # datum då innehållet stämdes av mot repot
ingress = "En eller två meningar om vad delen tar upp."

[[avsnitt]]
id = "kom-igang"               # unik över alla tre filer: gemener, siffror och bindestreck
rubrik = "Kom igång"
steg = ["projekt"]             # valfritt: projekt | karta | rapport | installningar | mcp
amne = ["skyfall"]             # valfritt: skyfall | dagsljus | ekologi | luft | buller | mikroklimat
text = [                       # stycken; `kod` mellan bakåtcitattecken blir <code>
  "Första stycket.",
]
punkter = ["Valfri punktlista."]
tips = ["Valfria tips, visas som en egen ruta."]
fragor = [                     # valfritt: vanliga frågor
  { f = "Varför …?", s = "Därför att …" },
]
kallor = ["docs/VATTEN.md", "webb/src/flode/troskelval.ts"]   # sökvägar i repot som innehållet bygger på
```

## Regler för innehållet

- **Stämmer mot koden i dag.** Knappar, flikar och rubriker skrivs som de står i webben (`webb/src/`).
  Skriv inte om funktioner som är planerade som om de fanns. Varje avsnitt har minst en källa i `kallor`,
  och kontrollen säger till om en sökväg inte finns.
- **Tal sparsamt.** Hjälpen äger inga beräknade tal. Gränser som är inställningar (tidsgräns, celltak,
  tröskel) får stå om källan står i `kallor`. Testresultat och körtider står i `docs/OM-FLODEN.md` och
  `STATUS.md`; hänvisa dit i stället för att skriva av dem.
- **Ordlistan i `docs/UX-GENOMGANG.md`** gäller: skyfall, förslag, läget idag, beräkning, fråga, beställning, skiss.
- **Svenska, sakligt, korta stycken.** Rapportton från stadsbyggnadskontoret, inga utropstecken,
  ingen marknadsföring. Skriv "du".
- **Inga personuppgifter** (namn, e-post) och inga nycklar.
- **Begränsningar sägs rakt ut.** Alla metoder är skisser tills en människa klassar dem i
  `data/mcp/metodstatus.toml`; det ska framgå där det spelar roll.
