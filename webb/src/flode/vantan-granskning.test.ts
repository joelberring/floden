/*
 * Körs med `npm test`. Granskningens anmärkningar på paket 1.4 (PR #259): återupptagen väntan tål
 * statusfel, klar körning utan kartlager är inte ett fel, beteendetester för resultatfel, Avbryt och
 * rapportjobbets uppföljning, TypeError är inte ett nätfel, och Avbryt säger i synlig text att
 * beräkningen fortsätter på servern. Nya exporter läses via `import * as` så att varje test faller för sig.
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import { ApiFel } from "../apifel.ts";
import type { KorningPost } from "../karta/kartapi.ts";
import type { ProjektVy, RapportJobb, RapportAmne } from "../types.ts";
import * as html from "./arbetsyta-html.ts";
import * as korning from "./korning.ts";
import * as korlage from "./korlage.ts";
import * as rapportskapa from "./rapportskapa.ts";
import { FORVAL_BESTALLNING, tillstandFor, type FlodeTillstand } from "./tillstand.ts";
import * as vantan from "./vantan.ts";

type Mock = korning.KorningApi;
type Modul = Record<string, unknown>;

async function valfriModul(sokvag: string): Promise<Modul | null> {
  return (await import(sokvag).catch(() => null)) as Modul | null;
}

function vy(id: string, avsnitt: ProjektVy["avsnitt"], korningId: string, lage = true): ProjektVy {
  return {
    id, avsnitt, rubrik: id, korning_id: korningId, fore_lager: `${avsnitt}.fore`, efter_lager: lage ? null : `${avsnitt}.efter`,
    skillnad_lager: lage ? `${avsnitt}.fore` : `${avsnitt}.skillnad`, efter_namn: lage ? "Läget idag" : "Förslag", andring: "",
    mattnamn: avsnitt, lage_idag: lage,
  };
}

function vantaKlar(t: FlodeTillstand, timeoutMs = 3000): Promise<void> {
  if (t.korning?.klar) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { av(); reject(new Error(`ingen klar väntan (text: ${t.korning?.text ?? "–"})`)); }, timeoutMs);
    const av = korning.vidKorning(() => {
      if (t.korning?.klar) { clearTimeout(timer); av(); resolve(); }
    });
  });
}

function utanVantan(t: FlodeTillstand): void {
  t.korning = null;
}

const vila = (ms: number): Promise<void> => new Promise((r) => setTimeout(r, ms));

// ------------------------------------------------------------------ 1. aterupptaKorning sväljer inte fel

test("granskning 1: ett 503 vid omladdning ger nytt försök, och väntan på den pågående beräkningen återupptas", async () => {
  const t = tillstandFor("g1-503");
  utanVantan(t);
  let n = 0;
  const api: Mock = {
    intervallMs: 1,
    korLageIdag: async () => ({}),
    korScenario: async () => ({}),
    scenarioStatus: async () => ({ korningar: [] }),
    lageIdagStatus: async () => {
      n += 1;
      if (n === 1) throw new ApiFel("Servern startar om.", 503);
      return { korningar: [{ mall: "vatten", status: { korning_id: "k-g1", status: "kor" }, vyer: [] }] };
    },
  };
  const fann = await korning.aterupptaKorning(t, api);
  korning.avbrytVantan(t);
  assert.equal(fann, true, "väntan ska återupptas efter ett tillfälligt fel");
  assert.ok(n >= 2);
});

test("granskning 1: ger klienten upp vid omladdning syns ett besked med Fortsätt vänta, inte tystnad", async () => {
  const t = tillstandFor("g1-ge-upp");
  utanVantan(t);
  const api: Mock = {
    intervallMs: 1,
    maxFelIRad: 3,
    korLageIdag: async () => ({}),
    korScenario: async () => ({}),
    scenarioStatus: async () => ({ korningar: [] }),
    lageIdagStatus: async () => { throw new ApiFel("Servern startar om.", 503); },
  };
  assert.equal(await korning.aterupptaKorning(t, api), false);
  assert.match(t.korning?.fel ?? "", /3 försök/);
  assert.equal(t.korning?.kanFortsatta, true);
  assert.equal(korning.arPagaende(t), false);
});

// ------------------------------------------------------------------ 2. klar körning utan kartlager

/** Som serverns post när resultatet lästes men inget primärt (skillnads)lager fanns: `varningar` är satt. */
function utanKartlager(kid: string, mall: string): KorningPost {
  return { mall, status: { korning_id: kid, status: "klar" }, vyer: [], varningar: [] };
}

const LEGITIMT_TOMMA: { namn: string; mall: string; avsnitt: ProjektVy["avsnitt"]; lage: boolean }[] = [
  { namn: "Dagsljus, ögonblicksskugga i läget idag (bara skuggmask.npy, inget primärt lager)", mall: "dagsljus", avsnitt: "dagsljus", lage: true },
  { namn: "Dagsljus i ett förslag utan primärt skillnadslager", mall: "dagsljus", avsnitt: "dagsljus", lage: false },
  { namn: "Ekologi i ett förslag (egen väg i panelen, ekologiUtanVyHtml)", mall: "ekologi", avsnitt: "ekologi", lage: false },
  { namn: "Ekologi i läget idag utan primärt lager", mall: "ekologi", avsnitt: "ekologi", lage: true },
  { namn: "Luft utan kartlager", mall: "luft", avsnitt: "luft" as ProjektVy["avsnitt"], lage: true },
  { namn: "Skyfall i ett förslag utan primärt skillnadslager", mall: "vatten", avsnitt: "vatten", lage: false },
];

for (const fall of LEGITIMT_TOMMA) {
  test(`granskning 2: ${fall.namn} är inte ett fel och tar inte bort ämnets vyer`, async () => {
    const t = tillstandFor(`g2-${fall.mall}-${fall.lage}`);
    t.scenario = { slug: "s", namn: "S" };
    const gammal = vy("gammal", fall.avsnitt, "k-gammal", fall.lage);
    if (fall.lage) t.lageVyer = [gammal];
    else t.ritVyer = [gammal];
    const kid = `k-g2-${fall.mall}`;
    const start = { fragor: [{ mall: fall.mall, korning: { korning_id: kid } }] };
    const api: Mock = {
      intervallMs: 1,
      korLageIdag: async () => start,
      korScenario: async () => start,
      lageIdagStatus: async () => ({ korningar: [utanKartlager(kid, fall.mall)] }),
      scenarioStatus: async () => ({ korningar: [utanKartlager(kid, fall.mall)] }),
    };
    const analys = fall.mall === "vatten" ? "vatten.skyfall" : `${fall.mall}.x`;
    if (fall.lage) await korning.startaLageIdag(t, [analys], api);
    else await korning.startaKorning(t, [analys], api);
    await vantaKlar(t);
    assert.equal(t.korning?.fel, null, `inget fel (fick: ${t.korning?.fel})`);
    assert.match(t.korning?.besked ?? "", /inget kartlager/);
    assert.deepEqual((fall.lage ? t.lageVyer : t.ritVyer).map((v) => v.id), ["gammal"]);
  });
}

test("granskning 2: resultatet gick inte att läsa (servern svalde felet, inga varningar) visas som fel", async () => {
  const t = tillstandFor("g2-lasfel");
  const api: Mock = {
    intervallMs: 1,
    korLageIdag: async () => ({ fragor: [{ mall: "vatten", korning: { korning_id: "k-lf" } }] }),
    korScenario: async () => ({}),
    scenarioStatus: async () => ({ korningar: [] }),
    lageIdagStatus: async () => ({ korningar: [{ mall: "vatten", status: { korning_id: "k-lf", status: "klar" }, vyer: [] }] }),
  };
  await korning.startaLageIdag(t, ["vatten.skyfall"], api);
  await vantaKlar(t);
  assert.match(t.korning?.fel ?? "", /Skyfall/);
  assert.match(t.korning?.fel ?? "", /gick inte att hämta/);
});

test("granskning 2: ett uttryckligt `fel_vyer` från servern visas som fel med serverns text", async () => {
  const t = tillstandFor("g2-fel-vyer");
  const api: Mock = {
    intervallMs: 1,
    korLageIdag: async () => ({ fragor: [{ mall: "dagsljus", korning: { korning_id: "k-fv" } }] }),
    korScenario: async () => ({}),
    scenarioStatus: async () => ({ korningar: [] }),
    lageIdagStatus: async () => ({
      korningar: [{ mall: "dagsljus", status: { korning_id: "k-fv", status: "klar" }, vyer: [], varningar: [], fel_vyer: "Resultatfilen saknas." } as KorningPost],
    }),
  };
  await korning.startaLageIdag(t, ["dagsljus.sol"], api);
  await vantaKlar(t);
  assert.match(t.korning?.fel ?? "", /Resultatfilen saknas/);
});

test("granskning 2: statusraden visar beskedet om att körningen saknar kartlager (inte som fel)", () => {
  const f = (html as Modul).korStatusHtml as (i: Record<string, unknown>) => string;
  const s = f({ pagar: false, text: "", tillagg: null, fel: null, kanFortsatta: false, varning: null, besked: "Dagsljus blev klar men gav inget kartlager att visa." });
  assert.match(s, /inget kartlager/);
  assert.doesNotMatch(s, /role="alert"/);
});

// ------------------------------------------------------------------ 3. beteendetester

test("granskning 3: ett misslyckat resultatanrop ger felet (för panelen), ett lyckat ger resultatet", async () => {
  const m = await valfriModul("./resultatladdning.ts");
  assert.ok(m, "flode/resultatladdning.ts ska finnas");
  const ladda = m.laddaVyResultat as (ny: { korning_id: string } | null, d: Record<string, unknown>) => Promise<{ r: unknown; mark: unknown; fel: string | null }>;
  const cache = new Map<string, unknown>();
  const fel = await ladda({ korning_id: "k1" }, {
    cache, hamtaResultat: async () => { throw new ApiFel("Körningen är inte klar (status: fel).", 409); }, hamtaMark: () => null,
  });
  assert.equal(fel.r, undefined);
  assert.equal(fel.fel, "Körningen är inte klar (status: fel).");
  assert.equal(cache.size, 0);
  const ok = await ladda({ korning_id: "k1" }, { cache, hamtaResultat: async () => ({ lager: [] }), hamtaMark: async () => ({ m: 1 }) });
  assert.deepEqual(ok, { r: { lager: [] }, mark: { m: 1 }, fel: null });
  assert.ok(cache.has("k1"));
  assert.deepEqual(await ladda(null, { cache, hamtaResultat: async () => assert.fail(), hamtaMark: () => null }), { r: undefined, mark: null, fel: null });
});

test("granskning 3: Avbryt stoppar slingans tidtagare direkt (inte först vid nästa varv)", async () => {
  const t = tillstandFor("g3-avbryt-slinga");
  const aktiva = new Set<unknown>();
  const sattI = globalThis.setInterval;
  const rensaI = globalThis.clearInterval;
  globalThis.setInterval = ((f: () => void, ms?: number) => {
    const id = sattI(f, ms);
    aktiva.add(id);
    return id;
  }) as typeof setInterval;
  globalThis.clearInterval = ((id?: ReturnType<typeof setInterval>) => {
    aktiva.delete(id);
    rensaI(id);
  }) as typeof clearInterval;
  try {
    const api: Mock = {
      intervallMs: 50,
      korLageIdag: async () => ({ fragor: [{ mall: "vatten", korning: { korning_id: "k-s" } }] }),
      korScenario: async () => ({}),
      scenarioStatus: async () => ({ korningar: [] }),
      lageIdagStatus: async () => ({ korningar: [{ mall: "vatten", status: { korning_id: "k-s", status: "kor" }, vyer: [] }] }),
    };
    await korning.startaLageIdag(t, ["vatten.skyfall"], api);
    assert.ok(aktiva.size > 0, "slingan går");
    korning.avbrytVantan(t);
    assert.equal(aktiva.size, 0, "inga tidtagare kvar direkt efter Avbryt");
  } finally {
    globalThis.setInterval = sattI;
    globalThis.clearInterval = rensaI;
    for (const id of aktiva) rensaI(id as ReturnType<typeof setInterval>);
  }
});

const jobb = (over: Partial<RapportJobb>): RapportJobb => ({
  kontrakt: "K48/v1", jobb_id: "j-1", projekt: "p", amne: "skyfall", korning_id: "k1", bestallning_id: "b-1",
  status: "kor", steg: "skapar", steg_nr: 1, steg_totalt: 4, text: "Skapar", rapport_id: null,
  kontroll: null, lankar: null, fel: null, status_url: "/api/projekt/p/rapporter/jobb/j-1", ...over,
});

test("granskning 3: rapportjobbets uppföljning med falsk klient – tillfälligt fel, ge upp, tidsgräns och klart", async () => {
  const m = await valfriModul("./rapportfoljning.ts");
  assert.ok(m, "flode/rapportfoljning.ts ska finnas");
  const skapa = m.skapaRapportFoljare as (hamta: (url: string) => Promise<RapportJobb>, r: Record<string, unknown>) => {
    steg: (j: RapportJobb) => Promise<{ jobb: RapportJobb | null; fel: string | null; slut: boolean } | null>;
  };
  let nu = 0;
  let svar: () => Promise<RapportJobb> = async () => jobb({});
  const f = skapa(() => svar(), { basMs: 10, maxFelIRad: 3, stillaGransMs: 1000, nu: () => nu });

  // Tillfälligt fel: jobbet behålls, ett besked, uppföljningen fortsätter.
  svar = async () => { throw new ApiFel("Bad Gateway", 502); };
  let s = await f.steg(jobb({}));
  assert.equal(s?.slut, false);
  assert.equal(s?.jobb?.jobb_id, "j-1");
  assert.match(s?.fel ?? "", /Försöker igen/);
  assert.equal(await f.steg(jobb({})), null, "före väntetiden: inget anrop");
  // Svar igen: felet borta, framsteg räknas som liv.
  nu = 100;
  svar = async () => jobb({ steg_nr: 2 });
  s = await f.steg(jobb({}));
  assert.deepEqual([s?.slut, s?.fel, s?.jobb?.steg_nr], [false, null, 2]);
  // Tidsgräns: samma steg i mer än gränsen.
  nu = 1200;
  s = await f.steg(jobb({}));
  assert.equal(s?.slut, true);
  assert.equal(s?.jobb, null);
  assert.match(s?.fel ?? "", /inte kommit vidare/);

  // Ge upp efter tre fel i rad.
  const g = skapa(() => Promise.reject(new ApiFel("Servern startar om.", 503)), { basMs: 1, maxFelIRad: 3, stillaGransMs: 1000, nu: () => nu });
  let u: Awaited<ReturnType<typeof g.steg>> = null;
  for (let i = 0; i < 3; i++) { nu += 100; u = await g.steg(jobb({})); }
  assert.equal(u?.slut, true);
  assert.match(u?.fel ?? "", /3 försök/);
  assert.match(u?.fel ?? "", /Rapporten kan fortfarande/);

  // Klart: slut med det klara jobbet.
  const k = skapa(async () => jobb({ status: "klar", rapport_id: "r1" }), { nu: () => nu });
  const kl = await k.steg(jobb({}));
  assert.deepEqual([kl?.slut, kl?.fel, kl?.jobb?.rapport_id], [true, null, "r1"]);
});

// ------------------------------------------------------------------ 4. TypeError är inte ett nätfel

test("granskning 4: TypeError (programmeringsfel) är inte tillfälligt; ApiFel 0 och 408/429/502/503/504 är det", () => {
  assert.equal(vantan.arTillfalligtFel(new TypeError("x is not a function")), false);
  for (const s of [0, 408, 429, 502, 503, 504]) assert.equal(vantan.arTillfalligtFel(new ApiFel("x", s)), true, String(s));
  for (const s of [400, 403, 404, 409, 500]) assert.equal(vantan.arTillfalligtFel(new ApiFel("x", s)), false, String(s));
});

// ------------------------------------------------------------------ 5. Avbryt i synlig text, i rapportväntan och i steg 3

test("granskning 5: Avbryt säger i synlig text att beräkningen fortsätter på servern", () => {
  const f = (html as Modul).korStatusHtml as (i: Record<string, unknown>) => string;
  const s = f({ pagar: true, text: "Beräknar …", tillagg: null, fel: null, kanFortsatta: false, varning: null });
  const utanTitel = s.replace(/title="[^"]*"/g, "");
  assert.match(utanTitel, /fortsätter på servern/);
});

test("granskning 5: steg 3 har Avbryt under väntan", () => {
  const h = korlage.korradHtml({ harForslag: true, antalBerakningar: 2, avtappningFel: false, pagar: true, forloppText: "Beräknar …" }, "p", (x) => x);
  assert.match(h, /id="fr-avbryt"/);
  assert.match(h.replace(/title="[^"]*"/g, ""), /fortsätter på servern/);
});

test("granskning 5: rapportväntan har Avbryt", () => {
  const amne: RapportAmne = { id: "skyfall", namn: "Skyfall", kan_skapas: true, forklaring: null, mall: true, forval_korning: "k1", korningar: [] };
  const h = rapportskapa.skapaPanelHtml({ amnen: [amne], valt: "skyfall", best: FORVAL_BESTALLNING, fel: null, jobb: jobb({}) });
  assert.match(h, /id="rp-avbryt"/);
  assert.match(h.replace(/title="[^"]*"/g, ""), /fortsätter på servern/);
  const klar = rapportskapa.skapaPanelHtml({ amnen: [amne], valt: "skyfall", best: FORVAL_BESTALLNING, fel: null, jobb: jobb({ status: "klar" }) });
  assert.doesNotMatch(klar, /rp-avbryt/);
});

void vila;
