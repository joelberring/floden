/*
 * Körs med `npm test`. Väntan på en beräkning (åtgärdsplanen paket 1.4, fynd W1, W4, W9, W10, W15):
 * tidsgräns och Avbryt, tillfälliga fel i statusanropen, återupptagen väntan efter omladdning och fel
 * som visas som fel i stället för som "inga resultat". Varje test återskapar först felet med ett
 * påhittat API; inget anrop går till en server.
 *
 * Nya exporter läses via `import * as` så att ett test som beror på en saknad funktion faller för sig
 * (med ett tydligt besked) i stället för att hela filen inte går att ladda.
 */
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import { ApiFel } from "../apifel.ts";
import type { KorningPost } from "../karta/kartapi.ts";
import type { ProjektVy } from "../types.ts";
import * as korning from "./korning.ts";
import * as html from "./arbetsyta-html.ts";
import { tillstandFor, type FlodeTillstand } from "./tillstand.ts";

const FLODE_MAPP = path.dirname(fileURLToPath(import.meta.url));
const ARBETSYTA_KALLTEXT = fs.readFileSync(path.join(FLODE_MAPP, "arbetsyta.ts"), "utf-8");
const RAPPORT_KALLTEXT = fs.readFileSync(path.join(FLODE_MAPP, "rapport.ts"), "utf-8");

type Mock = korning.KorningApi & { stillaGransMs?: number; maxFelIRad?: number };

function vy(id: string, avsnitt: ProjektVy["avsnitt"], korningId: string): ProjektVy {
  return {
    id,
    avsnitt,
    rubrik: id,
    korning_id: korningId,
    fore_lager: `${avsnitt}.fore`,
    efter_lager: null,
    skillnad_lager: `${avsnitt}.fore`,
    efter_namn: "Läget idag",
    andring: "",
    mattnamn: avsnitt,
    lage_idag: true,
  };
}

function post(kid: string, status: string, vyer: ProjektVy[] = [], extra: Record<string, unknown> = {}): KorningPost {
  return { mall: "vatten", status: { korning_id: kid, status, ...extra }, vyer };
}

function vantaKlar(t: FlodeTillstand, timeoutMs = 2000): Promise<void> {
  if (t.korning?.klar) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      av();
      reject(new Error(`Väntan tog slut utan att beräkningen blev klar (text: ${t.korning?.text ?? "–"}).`));
    }, timeoutMs);
    const av = korning.vidKorning(() => {
      if (t.korning?.klar) {
        clearTimeout(timer);
        av();
        resolve();
      }
    });
  });
}

/** Som efter en omladdning: ingen väntan i klienten (funktion, så att typkontrollen inte låser typen till null). */
function utanVantan(t: FlodeTillstand): void {
  t.korning = null;
}

const vila = (ms: number): Promise<void> => new Promise((r) => setTimeout(r, ms));

function startSvar(kid: string): unknown {
  return { lage: "idag", fragor: [{ mall: "vatten", korning: { korning_id: kid } }] };
}

// ------------------------------------------------------------------ W4: tillfälliga fel i statusanropen

test("W4: ett 503 i ett statusanrop avslutar inte väntan; resultatet visas när servern svarar igen", async () => {
  const t = tillstandFor("w4-ett-503");
  t.lageVyer = [];
  let n = 0;
  const api: Mock = {
    intervallMs: 2,
    korLageIdag: async () => startSvar("k-w4"),
    korScenario: async () => ({}),
    scenarioStatus: async () => ({ korningar: [] }),
    lageIdagStatus: async () => {
      n += 1;
      if (n === 1) return { korningar: [post("k-w4", "kor")] };
      if (n === 2) throw new ApiFel("Servern kör redan maximalt antal samtidiga beräkningar.", 503);
      return { korningar: [post("k-w4", "klar", [vy("v1", "vatten", "k-w4")])] };
    },
  };
  await korning.startaLageIdag(t, ["vatten.skyfall"], api);
  await vantaKlar(t);
  korning.avbrytVantan?.(t);
  assert.equal(t.korning?.fel, null, `ett enda 503 ska inte bli ett fel för användaren (fick: ${t.korning?.fel})`);
  assert.deepEqual(t.lageVyer.map((v) => v.id), ["v1"]);
  assert.ok(n >= 3);
});

test("W4: svar som inte är JSON (502 från proxyn) blir ApiFel med HTTP-status, så att det kan försökas igen", async () => {
  const api = await import("../api.ts");
  const forra = globalThis.fetch;
  globalThis.fetch = (async () => new Response("<html>502 Bad Gateway</html>", { status: 502 })) as typeof fetch;
  try {
    await assert.rejects(api.lasJson("/api/x"), (e: unknown) => {
      assert.ok(e instanceof ApiFel, `väntade ApiFel, fick ${e instanceof Error ? e.constructor.name : typeof e}`);
      assert.equal((e as ApiFel).status, 502);
      assert.match((e as ApiFel).message, /Ogiltigt JSON-svar/);
      return true;
    });
  } finally {
    globalThis.fetch = forra;
  }
});

test("W4: bara fel i rad ger upp efter det begränsade antalet försök, med besked om att beräkningen kan pågå", async () => {
  const t = tillstandFor("w4-bara-fel");
  let n = 0;
  const api: Mock = {
    intervallMs: 1,
    maxFelIRad: 3,
    korLageIdag: async () => startSvar("k-w4b"),
    korScenario: async () => ({}),
    scenarioStatus: async () => ({ korningar: [] }),
    lageIdagStatus: async () => {
      n += 1;
      throw new ApiFel("Ogiltigt JSON-svar från /api/kartverktyg/p/lage-idag/status (HTTP 502)", 502);
    },
  };
  await korning.startaLageIdag(t, ["vatten.skyfall"], api);
  await vantaKlar(t, 4000);
  assert.equal(n, 3, "exakt maxFelIRad försök");
  assert.equal(korning.arPagaende(t), false, "knapparna ska låsas upp");
  assert.match(t.korning?.fel ?? "", /3 försök/);
  assert.match(t.korning?.fel ?? "", /kan fortfarande pågå/);
  assert.equal(t.korning?.kanFortsatta, true);
});

test("W4: 404 (beräkningen finns inte) är slutgiltigt och ger upp direkt", async () => {
  const t = tillstandFor("w4-404");
  let n = 0;
  const api: Mock = {
    intervallMs: 1,
    korLageIdag: async () => startSvar("k-w4c"),
    korScenario: async () => ({}),
    scenarioStatus: async () => ({ korningar: [] }),
    lageIdagStatus: async () => {
      n += 1;
      throw new ApiFel("Projektet finns inte.", 404);
    },
  };
  await korning.startaLageIdag(t, ["vatten.skyfall"], api);
  await vantaKlar(t);
  assert.equal(n, 1);
  assert.match(t.korning?.fel ?? "", /Projektet finns inte/);
});

// ------------------------------------------------------------------ W1: tidsgräns och Avbryt

test("W1: en beräkning som står still som `kor` utan framsteg ger ett besked efter tidsgränsen och låser upp knapparna", async () => {
  const t = tillstandFor("w1-fastnad");
  const api: Mock = {
    intervallMs: 2,
    stillaGransMs: 60,
    korLageIdag: async () => startSvar("k-w1"),
    korScenario: async () => ({}),
    scenarioStatus: async () => ({ korningar: [] }),
    lageIdagStatus: async () => ({ korningar: [post("k-w1", "kor", [], { framsteg: { klara: 0, totalt: 3 } })] }),
  };
  await korning.startaLageIdag(t, ["vatten.skyfall"], api);
  try {
    await vantaKlar(t, 1500);
  } finally {
    korning.avbrytVantan?.(t);
  }
  assert.equal(korning.arPagaende(t), false);
  assert.match(t.korning?.fel ?? "", /inte kommit vidare/);
  assert.equal(t.korning?.kanFortsatta, true);
});

test("W1: framsteg som ändras räknas som liv; ingen tidsgräns slår till medan delarna blir klara", async () => {
  const t = tillstandFor("w1-framsteg");
  let n = 0;
  const api: Mock = {
    intervallMs: 5,
    stillaGransMs: 40,
    korLageIdag: async () => startSvar("k-w1b"),
    korScenario: async () => ({}),
    scenarioStatus: async () => ({ korningar: [] }),
    lageIdagStatus: async () => {
      n += 1;
      if (n < 30) return { korningar: [post("k-w1b", "kor", [], { framsteg: { klara: n, totalt: 30 } })] };
      return { korningar: [post("k-w1b", "klar", [vy("v-w1b", "vatten", "k-w1b")])] };
    },
  };
  await korning.startaLageIdag(t, ["vatten.skyfall"], api);
  await vantaKlar(t, 3000);
  assert.equal(t.korning?.fel, null);
  assert.deepEqual(t.lageVyer.map((v) => v.id), ["v-w1b"]);
});

test("W1: Avbryt slutar fråga servern, låser upp knapparna och säger att beräkningen kan pågå", async () => {
  assert.equal(typeof korning.avbrytVantan, "function", "korning.ts ska exportera avbrytVantan");
  const t = tillstandFor("w1-avbryt");
  let n = 0;
  const api: Mock = {
    intervallMs: 2,
    korLageIdag: async () => startSvar("k-w1c"),
    korScenario: async () => ({}),
    scenarioStatus: async () => ({ korningar: [] }),
    lageIdagStatus: async () => {
      n += 1;
      return { korningar: [post("k-w1c", "kor")] };
    },
  };
  await korning.startaLageIdag(t, ["vatten.skyfall"], api);
  await vila(10);
  korning.avbrytVantan(t);
  const efter = n;
  await vila(20);
  assert.equal(n, efter, "inga fler statusanrop efter Avbryt");
  assert.equal(korning.arPagaende(t), false);
  assert.match(t.korning?.fel ?? "", /slutade vänta/);
  assert.equal(t.korning?.kanFortsatta, true);
});

test("W1: kör-blocket visar Avbryt under väntan och Fortsätt vänta efter tidsgränsen", () => {
  const f = (html as Record<string, unknown>).korStatusHtml as
    | ((i: { pagar: boolean; text: string; tillagg: string | null; fel: string | null; kanFortsatta: boolean; varning: string | null }) => string)
    | undefined;
  assert.equal(typeof f, "function", "arbetsyta-html.ts ska exportera korStatusHtml");
  const pagar = f!({ pagar: true, text: "Beräknar … (12 s)", tillagg: null, fel: null, kanFortsatta: false, varning: null });
  assert.match(pagar, /id="ar-kor-avbryt"/);
  assert.match(pagar, /role="status"/);
  const fel = f!({ pagar: false, text: "", tillagg: null, fel: "Beräkningen har inte kommit vidare.", kanFortsatta: true, varning: null });
  assert.match(fel, /role="alert"/);
  assert.match(fel, /id="ar-kor-fortsatt"/);
  assert.doesNotMatch(fel, /ar-kor-avbryt/);
  assert.match(ARBETSYTA_KALLTEXT, /#ar-kor-avbryt/, "knappen ska finnas i listan över klickbara element");
});

// ------------------------------------------------------------------ W10: omladdning mitt i en beräkning

test("W10: efter omladdning återupptas väntan på en pågående nulägesberäkning och resultatet visas när den blir klar", async () => {
  assert.equal(typeof korning.aterupptaKorning, "function", "korning.ts ska exportera aterupptaKorning");
  const t = tillstandFor("w10-lage");
  utanVantan(t);
  t.lageVyer = [];
  let n = 0;
  const api: Mock = {
    intervallMs: 2,
    korLageIdag: async () => assert.fail("återupptagen väntan får inte starta en ny beräkning"),
    korScenario: async () => assert.fail("återupptagen väntan får inte starta en ny beräkning"),
    scenarioStatus: async () => ({ korningar: [] }),
    lageIdagStatus: async () => {
      n += 1;
      if (n <= 2) return { korningar: [post("k-w10", "kor", [], { start: new Date(Date.now() - 30_000).toISOString() })] };
      return { korningar: [post("k-w10", "klar", [vy("v-w10", "vatten", "k-w10")])] };
    },
  };
  const aterupptog = await korning.aterupptaKorning(t, api);
  assert.equal(aterupptog, true);
  assert.equal(t.korning?.lage, true);
  assert.ok((t.korning?.startadMs ?? Date.now()) <= Date.now() - 25_000, "tiden räknas från serverns start");
  await vantaKlar(t);
  assert.equal(t.korning?.fel, null);
  assert.deepEqual(t.lageVyer.map((v) => v.id), ["v-w10"]);
});

test("W10: återupptar en pågående förslagsberäkning och gör inget när inget pågår", async () => {
  assert.equal(typeof korning.aterupptaKorning, "function");
  const t = tillstandFor("w10-forslag");
  utanVantan(t);
  t.scenario = { slug: "mitt", namn: "Mitt" };
  const api: Mock = {
    intervallMs: 2,
    korLageIdag: async () => ({}),
    korScenario: async () => ({}),
    lageIdagStatus: async () => ({ korningar: [post("k-gammal", "klar", [vy("g", "vatten", "k-gammal")])] }),
    scenarioStatus: async () => ({ korningar: [post("k-w10f", "ko", [], { ko_plats: 1 })] }),
  };
  assert.equal(await korning.aterupptaKorning(t, api), true);
  assert.equal(t.korning?.lage, false);
  assert.equal(t.korning?.slug, "mitt");
  korning.avbrytVantan(t);

  const tom = tillstandFor("w10-inget");
  utanVantan(tom);
  const tomApi: Mock = { ...api, scenarioStatus: async () => ({ korningar: [] }) };
  assert.equal(await korning.aterupptaKorning(tom, tomApi), false);
  assert.equal(tom.korning, null);
  assert.match(ARBETSYTA_KALLTEXT, /aterupptaKorning\(t\)/, "arbetsytan ska återuppta väntan när den laddas");
});

// ------------------------------------------------------------------ W9: fel visas som fel

test("W9: en klar beräkning utan vyer raderar inte ämnets tidigare vyer", () => {
  const t = tillstandFor("w9-tomma-vyer");
  t.lageVyer = [vy("gammal", "vatten", "k-gammal")];
  korning.tillampaKlaraKorningar(t, [post("k-ny", "klar", [])], true);
  assert.deepEqual(t.lageVyer.map((v) => v.id), ["gammal"]);
});

test("W9: en klar beräkning vars resultat inte gick att läsa visas som fel, inte som Klart", async () => {
  const t = tillstandFor("w9-klar-utan-vyer");
  t.lageVyer = [vy("gammal", "vatten", "k-gammal")];
  const api: Mock = {
    intervallMs: 2,
    korLageIdag: async () => startSvar("k-w9"),
    korScenario: async () => ({}),
    scenarioStatus: async () => ({ korningar: [] }),
    lageIdagStatus: async () => ({ korningar: [post("k-w9", "klar", [])] }),
  };
  await korning.startaLageIdag(t, ["vatten.skyfall"], api);
  await vantaKlar(t);
  assert.ok(t.korning?.fel, "klar utan resultat ska vara ett fel");
  assert.match(t.korning?.fel ?? "", /Skyfall/);
  assert.deepEqual(t.lageVyer.map((v) => v.id), ["gammal"]);
});

test("W9: ett misslyckat resultatanrop visas som fel med Försök igen, inte som 'Inga beräknade resultat'", () => {
  const f = (html as Record<string, unknown>).utanResultatHtml as
    | ((i: { amne: string; amnesnamn: string; pagar: boolean; korningText: string; resultatFel: string | null; nulageKnapp: string; solBlock: string }) => string)
    | undefined;
  assert.equal(typeof f, "function", "arbetsyta-html.ts ska exportera utanResultatHtml");
  const s = f!({ amne: "vatten", amnesnamn: "Skyfall", pagar: false, korningText: "", resultatFel: "Körningen är inte klar (status: fel).", nulageKnapp: "Räkna", solBlock: "" });
  assert.doesNotMatch(s, /Inga beräknade resultat/);
  assert.match(s, /role="alert"/);
  assert.match(s, /inte klar \(status: fel\)/);
  assert.match(s, /id="ar-resultat-igen"/);
  const tom = f!({ amne: "vatten", amnesnamn: "Skyfall", pagar: false, korningText: "", resultatFel: null, nulageKnapp: "Räkna", solBlock: "" });
  assert.match(tom, /Inga beräknade resultat för skyfall ännu/);
  // Arbetsytan sparar felet i stället för att svälja det.
  assert.match(ARBETSYTA_KALLTEXT, /resultatFel = ut\.fel;/, "arbetsytan kopplar felet från laddaVyResultat till panelen");
  assert.doesNotMatch(ARBETSYTA_KALLTEXT, /\} catch \{\s*if \(nr !== seq\) return;\s*r = undefined;\s*\}/);
});

// ------------------------------------------------------------------ W15: rapportjobbets uppföljning

test("W15: rapportjobbets uppföljning tål tillfälliga fel och har en tidsgräns (samma regler som beräkningarna)", async () => {
  const vantan = await import("./vantan.ts").catch(() => null);
  assert.ok(vantan, "flode/vantan.ts ska finnas");
  // Rena regler: tillfälligt fel → försök igen med växande väntetid, upp till taket; därefter ge upp.
  let v = vantan.nyVakt(0);
  const fel503 = new ApiFel("Servern svarar inte.", 503);
  const b1 = vantan.efterFel(v, fel503, 0, { basMs: 1000, maxFelIRad: 3 });
  assert.equal(b1.beslut.slag, "forsok_igen");
  v = b1.vakt;
  const b2 = vantan.efterFel(v, fel503, 1000, { basMs: 1000, maxFelIRad: 3 });
  assert.equal(b2.beslut.slag, "forsok_igen");
  assert.ok(b2.vakt.nastaForsokMs - 1000 > b1.vakt.nastaForsokMs - 0, "väntetiden växer");
  const b3 = vantan.efterFel(b2.vakt, fel503, 5000, { basMs: 1000, maxFelIRad: 3 });
  assert.equal(b3.beslut.slag, "ge_upp");
  assert.equal(vantan.efterFel(vantan.nyVakt(0), new ApiFel("Saknas.", 404), 0, { basMs: 1000, maxFelIRad: 3 }).beslut.slag, "ge_upp");
  // Ett svar nollställer felräkningen; oförändrad status i längre än gränsen = stillastående.
  const ok = vantan.efterSvar(b2.vakt, "kor|1", 2000);
  assert.equal(ok.felIRad, 0);
  assert.equal(vantan.harStannat(vantan.efterSvar(ok, "kor|1", 9000), 9000, 5000), true);
  assert.equal(vantan.harStannat(vantan.efterSvar(ok, "kor|2", 9000), 9000, 5000), false);
  // rapport.ts följer jobbet med samma regler (beteendet prövas i vantan-granskning.test.ts).
  assert.match(RAPPORT_KALLTEXT, /skapaRapportFoljare\(/);
});

test("W1/W4: Fortsätt vänta följer samma beräkning igen och visar resultatet om den blev klar under tiden", async () => {
  const t = tillstandFor("w1-fortsatt");
  t.lageVyer = [];
  let klar = false;
  const api: Mock = {
    intervallMs: 2,
    korLageIdag: async () => startSvar("k-fort"),
    korScenario: async () => ({}),
    scenarioStatus: async () => ({ korningar: [] }),
    lageIdagStatus: async () => ({
      korningar: klar
        ? [post("k-fort", "klar", [vy("v-fort", "vatten", "k-fort")]), post("k-annan", "kor")]
        : [post("k-fort", "kor")],
    }),
  };
  await korning.startaLageIdag(t, ["vatten.skyfall"], api);
  korning.avbrytVantan(t);
  assert.equal(t.korning?.kanFortsatta, true);
  klar = true;
  assert.equal(await korning.fortsattVanta(t, api), true);
  await vantaKlar(t);
  assert.equal(t.korning?.fel, null);
  assert.deepEqual(t.lageVyer.map((v) => v.id), ["v-fort"], "bara den beräkning som väntan gällde");
});
