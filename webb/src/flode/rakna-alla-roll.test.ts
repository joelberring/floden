/*
 * Körs med `npm test`. Åtgärdsplanen paket 3.5 (W7, W12, W13, L7): "Räkna alla" fortsätter med de
 * ämnen som går och redovisar resten per ämne; serverns råd följer med felet; läsare får avstängda
 * rit- och kör-knappar med förklaring; ett tomt förslag räknas inte; luftskissen säger varför
 * trafikdata saknas. Modulerna läses via `import()` så att varje test faller för sig på koden före.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { ApiFel } from "../apifel.ts";
import type { KorningPost } from "../karta/kartapi.ts";
import type { ProjektVy } from "../types.ts";
import { STANDARD_REGNVAL } from "./regnval.ts";
import { STANDARD_SOLVAL } from "./solval.ts";
import { tillstandFor } from "./tillstand.ts";

type Modul = Record<string, any>;
const apifel = async (): Promise<Modul> => (await import("../apifel.ts")) as Modul;
const api = async (): Promise<Modul> => (await import("../api.ts")) as Modul;
const korning = async (): Promise<Modul> => (await import("./korning.ts")) as Modul;
const hjalp = async (): Promise<Modul> => (await import("./arbetsyta-hjalp.ts")) as Modul;
const html = async (): Promise<Modul> => (await import("./arbetsyta-html.ts")) as Modul;
const luft = async (): Promise<Modul> => (await import("./luftflik.ts")) as Modul;

const T = { timeout: 5_000 };
const kalla = (s: string): string => readFileSync(new URL(s, import.meta.url), "utf8");

const NEKAD_TEXT = "Körningen nekades i förväg: Uppskattad tid 441 s överskrider gränsen 300 s.";
const RAD = "Välj en grövre upplösning (2 m) eller ett mindre område.";

async function medFetch<T>(svara: () => Promise<Response>, f: () => Promise<T>): Promise<T> {
  const forra = globalThis.fetch;
  globalThis.fetch = (() => svara()) as typeof fetch;
  try {
    return await f();
  } finally {
    globalThis.fetch = forra;
  }
}

function solVy(id: string, kid: string): ProjektVy {
  return {
    id, avsnitt: "dagsljus", korning_id: kid, fore_lager: "dagsljus.fore.soltimmar", efter_lager: null,
    skillnad_lager: "dagsljus.fore.soltimmar", efter_namn: "Nuläge", lage_idag: true,
  } as ProjektVy;
}

async function vantaKlar(t: ReturnType<typeof tillstandFor>, vidKorning: (f: () => void) => () => void): Promise<void> {
  if (t.korning?.klar) return;
  await new Promise<void>((resolve, reject) => {
    const timer = setTimeout(() => { av(); reject(new Error("Körningen blev inte klar.")); }, 2_000);
    const av = vidKorning(() => {
      if (t.korning?.klar) { clearTimeout(timer); av(); resolve(); }
    });
  });
}

// ------------------------------------------------------------------ W7: serverns råd

test("W7: lasJson behåller serverns råd (atgarder) från 422", T, async () => {
  const { lasJson } = await api();
  const fel = await medFetch(
    async () => new Response(JSON.stringify({ fel: "Nekad.", status: 422, hinder: ["för stort"], atgarder: [RAD] }), { status: 422 }),
    () => lasJson("/api/kartverktyg/p/lage-idag/plan").then(() => null, (e: unknown) => e),
  );
  assert.ok(fel instanceof ApiFel);
  assert.deepEqual((fel as ApiFel & { atgarder?: string[] }).atgarder, [RAD]);
});

test("W7: felMedRad lägger till rådet när det inte står i texten, och upprepar det inte", T, async () => {
  const { felMedRad } = await apifel();
  assert.equal(typeof felMedRad, "function");
  const Fel = ApiFel as unknown as new (m: string, s: number, v: number | null, a: string[]) => ApiFel;
  assert.equal(felMedRad(new Fel("Nekad.", 422, null, [RAD])), `Nekad. Råd: ${RAD}`);
  assert.equal(felMedRad(new Fel(`Nekad. Rekommenderad åtgärd: ${RAD}`, 422, null, [RAD])), `Nekad. Rekommenderad åtgärd: ${RAD}`);
  assert.equal(felMedRad(new Error("x")), "x");
});

test("W7: ett ensamt ämne som nekas visar serverns råd i felet", T, async () => {
  const { startaLageIdag } = await korning();
  const t = tillstandFor("e35-ett-amne");
  t.regn = { ...STANDARD_REGNVAL };
  const Fel = ApiFel as unknown as new (m: string, s: number, v: number | null, a: string[]) => ApiFel;
  await startaLageIdag(t, ["vatten.skyfall"], {
    intervallMs: 5,
    korLageIdag: async () => { throw new Fel(NEKAD_TEXT, 422, null, [RAD]); },
    korScenario: async () => ({}),
    lageIdagStatus: async () => ({ korningar: [] }),
    scenarioStatus: async () => ({ korningar: [] }),
  });
  assert.equal(t.korning?.klar, true);
  assert.match(String(t.korning?.fel), /nekades i förväg/);
  assert.ok(String(t.korning?.fel).includes(RAD), "rådet ska synas där felet visas");
});

// ------------------------------------------------------------------ W7: Räkna alla fortsätter

test("W7: Räkna alla startar varje ämne för sig; ett nekat ämne stoppar inte de andra", T, async () => {
  const { startaLageIdag, vidKorning } = await korning();
  const t = tillstandFor("e35-rakna-alla");
  t.regn = { ...STANDARD_REGNVAL };
  t.sol = { ...STANDARD_SOLVAL };
  t.lageVyer = [];
  const anrop: string[][] = [];
  const Fel = ApiFel as unknown as new (m: string, s: number, v: number | null, a: string[]) => ApiFel;
  const klarSol: KorningPost = {
    mall: "dagsljus",
    status: { korning_id: "k-sol", status: "klar", framsteg: { klara: 1, totalt: 1 } },
    vyer: [solVy("sol-1", "k-sol")],
  } as unknown as KorningPost;
  await startaLageIdag(
    t,
    ["vatten.skyfall", "dagsljus.sol"],
    {
      intervallMs: 5,
      korLageIdag: async (_p: string, a: string[]) => {
        anrop.push([...a]);
        if (a.some((x) => x.startsWith("vatten"))) throw new Fel(NEKAD_TEXT, 422, null, [RAD]);
        return { lage: "idag", fragor: [{ mall: "dagsljus", korning: { korning_id: "k-sol" } }] };
      },
      korScenario: async () => ({}),
      lageIdagStatus: async () => ({ korningar: [klarSol] }),
      scenarioStatus: async () => ({ korningar: [] }),
    },
    { perAmne: true },
  );
  await vantaKlar(t, vidKorning);
  assert.deepEqual(anrop, [["vatten.skyfall"], ["dagsljus.sol"]], "ett anrop per ämne");
  assert.deepEqual(t.lageVyer.map((v) => v.id), ["sol-1"], "dagsljuset räknades och visas");
  assert.match(String(t.korning?.text), /Delvis klart/);
  const fel = String(t.korning?.fel);
  assert.match(fel, /Skyfall: Körningen nekades i förväg/);
  assert.ok(fel.includes(RAD), "skyfallets råd redovisas");
  assert.match(fel, /Dagsljus blev klar/);
  assert.match(kalla("./arbetsyta.ts"), /perAmne: omfang === "alla"/, "Räkna alla använder vägen per ämne");
});

test("W7: nekas alla ämnen redovisas varje ämne för sig och ingenting följs", T, async () => {
  const { startaLageIdag } = await korning();
  const t = tillstandFor("e35-alla-nekade");
  t.regn = { ...STANDARD_REGNVAL };
  t.sol = { ...STANDARD_SOLVAL };
  let statusAnrop = 0;
  await startaLageIdag(
    t,
    ["vatten.skyfall", "dagsljus.sol"],
    {
      intervallMs: 5,
      korLageIdag: async (_p: string, a: string[]) => {
        if (a[0]!.startsWith("vatten")) throw new ApiFel(NEKAD_TEXT, 422);
        throw new ApiFel("Servern svarar inte.", 0);
      },
      korScenario: async () => ({}),
      lageIdagStatus: async () => { statusAnrop += 1; return { korningar: [] }; },
      scenarioStatus: async () => ({ korningar: [] }),
    },
    { perAmne: true },
  );
  assert.equal(t.korning?.klar, true);
  assert.equal(statusAnrop, 0);
  const fel = String(t.korning?.fel);
  assert.match(fel, /Skyfall: Körningen nekades i förväg/);
  assert.match(fel, /Dagsljus kunde inte startas: Servern svarar inte/);
});

// ------------------------------------------------------------------ W12: läsare

test("W12: arLasare bara för rollen läsare", T, async () => {
  const { arLasare } = await hjalp();
  assert.equal(arLasare("lasare"), true);
  assert.equal(arLasare("utredare"), false);
  assert.equal(arLasare("agare"), false);
  assert.equal(arLasare(null), false);
  assert.equal(arLasare(undefined), false);
});

test("W12: läsare får avstängda rit- och kör-knappar med förklaring och ingen Räkna alla", T, async () => {
  const { korKnapparBlockHtml } = await html();
  const { LASARE_TEXT } = await hjalp();
  const etiketter = { arFlerAmnen: true, nulage: "Beräkna nuläge", raknaOmNulage: "Räkna om nuläget", forslag: "Räkna förslag", allaNulage: "Beräkna alla ämnen", allaForslag: "Beräkna alla ämnen (förslag)" };
  const { knappar, allaKnapp } = korKnapparBlockHtml({
    arEkologiUtanNmd: false, lage: "nulage", harRitatForslag: false, harAktuellt: true, pagar: false,
    korningLage: undefined, kanKoraAktivt: false, kanKoraAlla: false, etiketter, lasare: true,
  });
  assert.equal(typeof LASARE_TEXT, "string");
  assert.match(knappar, /id="ar-rita-forslag" disabled/);
  assert.match(knappar, /id="ar-kor-nulage" disabled/);
  assert.ok(knappar.includes(LASARE_TEXT));
  assert.equal(allaKnapp, "");
  // Arbetsytan läser rollen ur projektlistan och spärrar redigeringsläget.
  const yta = kalla("./arbetsyta.ts");
  assert.match(yta, /hamtaProjektLista\(\)/);
  assert.match(yta, /if \(nytt === "redigera" && lasare\) return;/);
});

// ------------------------------------------------------------------ W13: tomt förslag

test("W13: ett tomt förslag räknas inte och ger texten om inga ändringar", T, async () => {
  const { forslagKorHinder, INGA_ANDRINGAR_TEXT } = await hjalp();
  assert.equal(forslagKorHinder({ dokTom: true, pagar: false }), INGA_ANDRINGAR_TEXT);
  assert.match(String(INGA_ANDRINGAR_TEXT), /inga ändringar/);
  assert.equal(forslagKorHinder({ dokTom: false, pagar: false }), null);
  assert.equal(forslagKorHinder({ dokTom: true, pagar: true }), "");
  // Arbetsytan prövar hindret före sparandet, och ett tomt förslag ger inte det gamla scenariot.
  const yta = kalla("./arbetsyta.ts");
  assert.ok(yta.indexOf("forslagKorHinder(") > 0 && yta.indexOf("forslagKorHinder(") < yta.indexOf("await redigera.sparaNu()"));
  const red = kalla("./arbetsyta-redigera.ts");
  assert.doesNotMatch(red, /return Boolean\(t\.scenario\);/);
});

// ------------------------------------------------------------------ L7: luftskissens skäl

test("L7: luftskissen säger varför trafikdata saknas, med serverns text", T, async () => {
  const { trafikSaknasText, luftSteg2PanelHtml } = await luft();
  const skal = "Projektets geografi saknar trafiklager (lager.trafik); rita väg manuellt eller mappa om geografin med trafikdata.";
  const utan = trafikSaknasText({ features: [], varningar: [skal], sammanfattning: { antal_lankar: 0, antal_med_adt: 0 } });
  assert.ok(String(utan).includes(skal));
  const utanAdt = trafikSaknasText({ features: [{}, {}], varningar: [], sammanfattning: { antal_lankar: 2, antal_med_adt: 0 } });
  assert.match(String(utanAdt), /Ingen av projektets 2 väglänkar har trafikmängd \(ÅDT\)/);
  assert.equal(trafikSaknasText({ features: [{}], varningar: [], sammanfattning: { antal_lankar: 1, antal_med_adt: 1 } }), null);
  const panel = luftSteg2PanelHtml({ emissionsVal: { lage: "egen_tabell" }, antalVaglankar: 0, trafikSaknas: utan });
  assert.ok(panel.includes("saknar trafiklager"));
});
