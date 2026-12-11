import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { flodeHuvudHtml, hjalpAdress, kontoMenyHtml } from "../flode/huvud.ts";
import { settKontoLage } from "../konto.ts";
import { SIDTITLAR, tolkaHash } from "../rutter.ts";
import { HJALP } from "./data.generated.ts";
import { avsnittForSteg, avsnittHtml, hjalpHtml, matchar, txt } from "./sida.ts";
import type { HjalpData } from "./typer.ts";

const text = (html: string): string => html.replace(/<[^>]+>/g, " ").replace(/&[a-z#0-9]+;/g, " ").replace(/\s+/g, " ");

const PROV: HjalpData = {
  uppdaterad: "2026-11-29",
  kodbas: "https://github.com/joelberring/floden/blob/main/docs/HJALP.md",
  metodAntal: { alla: 16, skiss: 16, rapport: 0 },
  steg: { projekt: "Projekt", karta: "Karta & analys", rapport: "Rapport", installningar: "Inställningar", mcp: "AI och MCP" },
  amnen: { skyfall: "Skyfall", dagsljus: "Dagsljus och sol" },
  delar: [
    {
      id: "anvanda",
      rubrik: "Så använder du Floden",
      uppdaterad: "2026-11-29",
      ingress: "Ingress.",
      avsnitt: [
        {
          id: "kom-igang",
          rubrik: "Kom igång",
          steg: ["projekt"],
          amne: [],
          text: ["Öppna `#/` <och> välj."],
          punkter: ["En punkt"],
          tips: ["Ett tips"],
          fragor: [{ f: "Varför?", s: "Därför." }],
          kallor: [{ text: "README.md", href: "https://github.com/joelberring/floden/blob/main/README.md" }],
        },
        {
          id: "lasa-resultat",
          rubrik: "Läsa resultat",
          steg: ["karta"],
          amne: ["skyfall"],
          text: ["Tröskelläget visar djup över 20 cm."],
          punkter: [],
          tips: [],
          fragor: [],
          kallor: [{ text: "saknas.ts", href: null }],
        },
      ],
    },
    {
      id: "begransningar",
      rubrik: "Begränsningar just nu",
      uppdaterad: "2026-11-29",
      ingress: "Ärligt.",
      avsnitt: [
        {
          id: "begr-skyfall",
          rubrik: "Skyfall",
          steg: ["karta"],
          amne: ["skyfall"],
          text: ["Inget ledningsnät."],
          punkter: [],
          tips: [],
          fragor: [],
          kallor: [{ text: "docs/VATTEN.md", href: "x" }],
        },
      ],
    },
  ],
};

test("#/hjalp är Hjälp: rutt, titel, avsnitt i adressen, meny och router", () => {
  assert.equal(tolkaHash("#/hjalp").sida, "hjalp");
  assert.equal(tolkaHash("#/hjalp/kom-igang").id, "kom-igang");
  assert.equal(tolkaHash("#/hjalp?steg=karta").parametrar.get("steg"), "karta");
  assert.equal(SIDTITLAR.hjalp, "Hjälp – Floden");
  settKontoLage({ lage: "av" });
  assert.match(kontoMenyHtml("hjalp"), /href="#\/hjalp" aria-current="page">Hjälp</);
  const k = readFileSync(new URL("../router.ts", import.meta.url), "utf8");
  assert.match(k, /hjalpHtml\(undefined, (?:rutt|aktuell)\.parametrar\.get\("steg"\)\)/);
  assert.match(k, /kopplaHjalp\(vySida, (?:rutt|aktuell)\.id\)/);
});

test("Hjälp i huvudet leder till hjälpen för steget man står i", () => {
  settKontoLage({ lage: "av" });
  assert.equal(hjalpAdress("p1", "karta"), "#/hjalp?steg=karta");
  assert.equal(hjalpAdress("p1", "resultat"), "#/hjalp?steg=karta"); // äldre delsteg hör till Karta & analys
  assert.equal(hjalpAdress("p1", "rapport"), "#/hjalp?steg=rapport");
  assert.equal(hjalpAdress("p1", null), "#/hjalp?steg=installningar");
  assert.equal(hjalpAdress(null, null), "#/hjalp?steg=projekt"); // projektlistan
  assert.equal(hjalpAdress(null, null, "om"), "#/hjalp");
  const h = flodeHuvudHtml("p1", "karta");
  assert.match(h, /class="flode-hjalp-lank" href="#\/hjalp\?steg=karta"/);
  // Länken står före kontoknappen.
  assert.ok(h.indexOf("flode-hjalp-lank") < h.indexOf("flode-konto"));
  assert.match(flodeHuvudHtml(null, null, "hjalp"), /flode-hjalp-lank" href="#\/hjalp" aria-current="page"/);
});

test("sidan har innehållsförteckning, sök, delar, avsnitt, tips, frågor och källor", () => {
  const html = hjalpHtml(PROV);
  const t = text(html);
  for (const r of ["Hjälp", "Innehåll", "Sök i hjälpen", "Så använder du Floden", "Begränsningar just nu", "Kom igång", "Tips", "Varför?"]) {
    assert.ok(t.includes(r), r);
  }
  assert.match(html, /id="hjalp-kom-igang"/);
  assert.match(html, /href="#\/hjalp\/kom-igang"/);
  assert.match(html, /<details class="hjalp-fraga"><summary>Varför\?<\/summary>/);
  // Metodstatus står bara över begränsningarna, ur metodregistret.
  assert.equal((html.match(/Metodstatus:/g) ?? []).length, 1);
  assert.match(t, /16 av 16 metoder är skisser och 0 är klassade som rapportmetod/);
  // Källa utan länk visas som kod, inte som trasig länk.
  assert.match(html, /<code>saknas\.ts<\/code>/);
  assert.doesNotMatch(html, /href="null"/);
});

test("texten är HTML-säker och `kod` blir <code>", () => {
  assert.equal(txt("Öppna `#/` <och>"), "Öppna <code>#/</code> &lt;och&gt;");
  const a = avsnittHtml(PROV.delar[0]!.avsnitt[0]!, PROV);
  assert.doesNotMatch(a, /<och>/);
});

test("avsnitten för ett steg samlas först när man kommer från flödet", () => {
  assert.deepEqual(
    avsnittForSteg(PROV, "karta").map((p) => p.avsnitt.id),
    ["lasa-resultat", "begr-skyfall"],
  );
  const html = hjalpHtml(PROV, "karta");
  assert.match(html, /För steget Karta &amp; analys/);
  assert.ok(html.indexOf("hjalp-forsteg") < html.indexOf('id="hjalp-del-anvanda"'));
  assert.doesNotMatch(hjalpHtml(PROV, "okant"), /hjalp-forsteg"/);
  assert.doesNotMatch(hjalpHtml(PROV), /hjalp-forsteg"/);
});

test("sökningen matchar alla ord, skiftlägesokänsligt", () => {
  const a = PROV.delar[0]!.avsnitt[1]!;
  assert.ok(matchar(a, "tröskel"));
  assert.ok(matchar(a, "TRÖSKELLÄGET 20"));
  assert.ok(!matchar(a, "tröskel token"));
  assert.ok(matchar(a, "  "));
});

test("den genererade hjälpen har tre delar med avsnitt för varje steg i flödet", () => {
  assert.deepEqual(
    HJALP.delar.map((d) => d.id),
    ["anvanda", "teknik", "begransningar"],
  );
  for (const steg of ["projekt", "karta", "rapport", "installningar", "mcp"]) {
    assert.ok(avsnittForSteg(HJALP, steg).length > 0, `inget avsnitt för steget ${steg}`);
  }
  const ids = HJALP.delar.flatMap((d) => d.avsnitt.map((a) => a.id));
  assert.equal(new Set(ids).size, ids.length, "avsnitts-id ska vara unika");
  for (const d of HJALP.delar) for (const a of d.avsnitt) assert.ok(a.kallor.length > 0, `${a.id} saknar källa`);
  assert.equal(HJALP.metodAntal.alla, HJALP.metodAntal.skiss + HJALP.metodAntal.rapport);
});
