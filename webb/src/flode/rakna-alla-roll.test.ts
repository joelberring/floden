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
const buller = async (): Promise<Modul> => (await import("./bullerflik.ts")) as Modul;
const ekoSkriv = async (): Promise<Modul> => (await import("./ekologi_skrivbord.ts")) as Modul;
const roll = async (): Promise<Modul> => (await import("./roll.ts")) as Modul;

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

const VALD_LANK = {
  lank_id: "l1", gatunamn: "Gatan", koordinater: [[0, 0], [10, 0]], adt_fordon_dygn: 5000, prognos_adt_fordon_dygn: null,
  hastighet_km_h: 50, andel_tung_pct: 5, adt_kalla: "NVDB", kallmarke: "matt", osaker: false,
};
const ETIKETTER = { arFlerAmnen: true, nulage: "Beräkna nuläge", raknaOmNulage: "Räkna om nuläget", forslag: "Räkna förslag", allaNulage: "Beräkna alla ämnen", allaForslag: "Beräkna alla ämnen (förslag)" };
const KNAPP_BAS = { arEkologiUtanNmd: false, lage: "nulage", harRitatForslag: false, harAktuellt: true, pagar: false, korningLage: undefined, etiketter: ETIKETTER };

test("W12: läsare får avstängda rit- och kör-knappar med förklaring och ingen Räkna alla", T, async () => {
  const { korKnapparForRoll } = await html();
  const { LASARE_TEXT } = await roll();
  const ut = korKnapparForRoll({ ...KNAPP_BAS, roll: "lasare", kanStartaAktivt: true, kanStartaAlla: true });
  assert.equal(ut.kanKoraAktivt, false, "läsaren kan inte starta en körning");
  assert.match(ut.knappar, /id="ar-rita-forslag" disabled/);
  assert.match(ut.knappar, /id="ar-kor-nulage" disabled/);
  assert.ok(ut.knappar.includes(LASARE_TEXT), "förklaringen står vid knapparna");
  assert.equal(ut.allaKnapp, "");
});

test("W12: utredare och okänd roll får aktiva knappar och Räkna alla som förut", T, async () => {
  const { korKnapparForRoll } = await html();
  const { LASARE_TEXT } = await roll();
  for (const r of ["utredare", "agare", null]) {
    const ut = korKnapparForRoll({ ...KNAPP_BAS, roll: r, kanStartaAktivt: true, kanStartaAlla: true });
    assert.equal(ut.kanKoraAktivt, true, `roll ${r}`);
    assert.doesNotMatch(ut.knappar, /id="ar-kor-nulage" disabled/);
    assert.ok(!ut.knappar.includes(LASARE_TEXT));
    assert.match(ut.allaKnapp, /id="ar-kor-alla"(?! disabled)/);
  }
  const pagar = korKnapparForRoll({ ...KNAPP_BAS, pagar: true, roll: "utredare", kanStartaAktivt: true, kanStartaAlla: true });
  assert.equal(pagar.kanKoraAktivt, false);
});

test("W12: rollen läses ur projektlistan; läsare får inte gå till Redigera", T, async () => {
  const { hamtaProjektRoll, lageTillatetForRoll } = await hjalp();
  const lista = async () => ({ projekt: [{ id: "a", roll: "lasare" }, { id: "b", roll: "utredare" }, { id: "c" }] });
  assert.equal(await hamtaProjektRoll("a", lista), "lasare");
  assert.equal(await hamtaProjektRoll("b", lista), "utredare");
  assert.equal(await hamtaProjektRoll("c", lista), null);
  assert.equal(await hamtaProjektRoll("x", lista), null);
  assert.equal(await hamtaProjektRoll("a", async () => { throw new Error("nere"); }), null);
  assert.equal(lageTillatetForRoll("redigera", "lasare"), false);
  assert.equal(lageTillatetForRoll("nulage", "lasare"), true);
  assert.equal(lageTillatetForRoll("redigera", "utredare"), true);
  assert.equal(lageTillatetForRoll("redigera", null), true);
});

test("W12: luftskiss, buller och fältlagerimport är avstängda för läsare med samma förklaring", T, async () => {
  const { LASARE_TEXT } = await roll();
  const { luftSteg2PanelHtml } = await luft();
  const vaderLuft = { har_vader_luft: true, vindros: { station_id: null, station_namn: null, sektorer: [] } };
  const emissionsVal = { lage: "schablon", schablonBekraftad: true };
  const luftUtr = luftSteg2PanelHtml({ vaderLuft, emissionsVal, antalVaglankar: 1 });
  assert.match(luftUtr, /id="ar-luft-skiss-kor">/, "utredaren får en aktiv knapp");
  const luftLas = luftSteg2PanelHtml({ vaderLuft, emissionsVal, antalVaglankar: 1, lasare: true });
  assert.match(luftLas, /id="ar-luft-skiss-kor" disabled/);
  assert.ok(luftLas.includes(LASARE_TEXT));

  const { bullerPanelHtml, STANDARD_BULLER_PARAM } = await buller();
  const bas = { param: { ...STANDARD_BULLER_PARAM }, laddar: false, fel: null, svar: null, scenario: null, visaLager: false, trafikLankar: [], valdaTrafikLankar: [VALD_LANK] };
  const bUtr = bullerPanelHtml(bas);
  assert.match(bUtr, /id="ar-bl-kor">/);
  assert.match(bUtr, /id="ar-bl-spara-trafik">/);
  const bLas = bullerPanelHtml({ ...bas, lasare: true });
  assert.match(bLas, /id="ar-bl-kor" disabled/);
  assert.match(bLas, /id="ar-bl-spara-trafik" disabled/);
  assert.ok(bLas.includes(LASARE_TEXT));

  const { ekologiSkrivbordPanelHtml } = await ekoSkriv();
  const eUtr = ekologiSkrivbordPanelHtml({ sammanfattning: null });
  assert.match(eUtr, /data-ekologi-faltlager-fil \/>/);
  const eLas = ekologiSkrivbordPanelHtml({ sammanfattning: null, lasare: true });
  assert.match(eLas, /data-ekologi-faltlager-fil disabled/);
  assert.ok(eLas.includes(LASARE_TEXT));
});

// ------------------------------------------------------------------ W13: tomt förslag

test("W13: ett tomt förslag räknas inte och ger texten om inga ändringar", T, async () => {
  const { stoppaTomtForslag, INGA_ANDRINGAR_TEXT } = await korning();
  assert.equal(typeof stoppaTomtForslag, "function");
  const t = tillstandFor("e35-tomt");
  t.scenario = { slug: "gammalt", namn: "Gammalt" };
  t.korning = null;
  assert.equal(stoppaTomtForslag(t), true, "tomt förslag stoppas");
  assert.equal((t.korning as { fel?: string | null } | null)?.fel, INGA_ANDRINGAR_TEXT);
  assert.match(String(INGA_ANDRINGAR_TEXT), /inga ändringar/);

  const t2 = tillstandFor("e35-ej-tomt");
  t2.korning = null;
  t2.dok.sattBort("hus-1", true);
  assert.equal(stoppaTomtForslag(t2), false, "ett förslag med ändringar räknas");
  assert.equal(t2.korning, null);

  // Arbetsytan prövar detta före sparandet, och ett tomt förslag ger inte det gamla scenariot.
  const yta = kalla("./arbetsyta.ts");
  assert.ok(yta.indexOf("stoppaTomtForslag(t)") > 0 && yta.indexOf("stoppaTomtForslag(t)") < yta.indexOf("await redigera.sparaNu()"));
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

// ------------------------------------------------------------------ W7: rådet i förslagsvägen

test("W7: förslagets körning visar serverns råd, både för ett ämne och för Räkna alla", T, async () => {
  const { startaKorning } = await korning();
  const Fel = ApiFel as unknown as new (m: string, s: number, v: number | null, a: string[]) => ApiFel;
  const api = {
    intervallMs: 5,
    korLageIdag: async () => ({}),
    korScenario: async () => { throw new Fel(NEKAD_TEXT, 422, null, [RAD]); },
    lageIdagStatus: async () => ({ korningar: [] }),
    scenarioStatus: async () => ({ korningar: [] }),
  };
  const t = tillstandFor("e35-forslag-ett");
  t.regn = { ...STANDARD_REGNVAL };
  t.scenario = { slug: "f", namn: "F" };
  await startaKorning(t, ["vatten.skyfall"], api);
  assert.ok(String(t.korning?.fel).includes(RAD), "ett ämne");

  const t2 = tillstandFor("e35-forslag-alla");
  t2.regn = { ...STANDARD_REGNVAL };
  t2.sol = { ...STANDARD_SOLVAL };
  t2.scenario = { slug: "f", namn: "F" };
  await startaKorning(t2, ["vatten.skyfall", "dagsljus.sol"], api, { perAmne: true });
  const fel = String(t2.korning?.fel);
  assert.match(fel, /Skyfall: Körningen nekades/);
  assert.match(fel, /Dagsljus: Körningen nekades/);
  assert.ok(fel.includes(RAD), "Räkna alla");
});

// ------------------------------------------------------------------ W7: nekade ämnen efter Avbryt

test("W7: ämnen som inte startade nämns också när väntan avbryts", T, async () => {
  const { startaLageIdag, avbrytVantan } = await korning();
  const t = tillstandFor("e35-avbryt");
  t.regn = { ...STANDARD_REGNVAL };
  t.sol = { ...STANDARD_SOLVAL };
  await startaLageIdag(
    t,
    ["vatten.skyfall", "dagsljus.sol"],
    {
      intervallMs: 60_000,
      korLageIdag: async (_p: string, a: string[]) => {
        if (a[0]!.startsWith("vatten")) throw new ApiFel(NEKAD_TEXT, 422);
        return { lage: "idag", fragor: [{ mall: "dagsljus", korning: { korning_id: "k-sol-a" } }] };
      },
      korScenario: async () => ({}),
      lageIdagStatus: async () => ({ korningar: [{ mall: "dagsljus", status: { korning_id: "k-sol-a", status: "kor" }, vyer: [] }] }),
      scenarioStatus: async () => ({ korningar: [] }),
    },
    { perAmne: true },
  );
  assert.equal(t.korning?.klar, false);
  avbrytVantan(t);
  const fel = String(t.korning?.fel);
  assert.match(fel, /Startades inte: Skyfall: Körningen nekades i förväg/);
});

test("W12: bullerpanelen hämtar rollen och stänger av Beräkna för läsare", T, async () => {
  const { kopplaBullerPanel } = await buller();
  const { LASARE_TEXT } = await roll();
  const falsk = (): { hidden: boolean; innerHTML: string; querySelector: () => null; querySelectorAll: () => never[]; addEventListener: () => void } => ({
    hidden: false, innerHTML: "", querySelector: () => null, querySelectorAll: () => [], addEventListener: () => undefined,
  });
  const opts = (lasare: boolean) => ({
    projekt: "p", hamtaScenario: () => null, hamtaLage: () => "nulage", hamtaUtbredning: () => null,
    onBullerlagerAndrat: () => undefined, signal: new AbortController().signal, hamtaLasare: () => lasare,
  });
  const las = falsk();
  kopplaBullerPanel(las, opts(true));
  assert.match(las.innerHTML, /id="ar-bl-kor" disabled/);
  assert.ok(las.innerHTML.includes(LASARE_TEXT));
  const utr = falsk();
  kopplaBullerPanel(utr, opts(false));
  assert.match(utr.innerHTML, /id="ar-bl-kor">/);
});
