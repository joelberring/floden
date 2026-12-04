/*
 * Körs med `npm test`. Åtgärdsplanen paket 2.3 (W5, W8): ett ekologianrop åt gången, 503 med
 * `Retry-After` ger nya försök med "väntar på ledig plats", tidsgräns och Avbryt för de synkrona
 * analysanropen (ekologi, GYF, UTCI, luftskiss). Modulerna läses via `import()` så att varje test
 * faller för sig på koden före ändringen.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { ApiFel } from "../apifel.ts";

type Modul = Record<string, any>;
const vantanModul = async (): Promise<Modul> => (await import("./analysvantan.ts")) as Modul;
const apiModul = async (): Promise<Modul> => (await import("../api.ts")) as Modul;

function svar(status: number, kropp: unknown, huvuden: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(kropp), { status, headers: { "Content-Type": "application/json", ...huvuden } });
}

/** Byter `fetch` mot en falsk under testet; svaren ges av `svara` i tur och ordning. */
async function medFetch<T>(svara: (url: string, init?: RequestInit) => Promise<Response>, f: () => Promise<T>): Promise<T> {
  const forra = globalThis.fetch;
  globalThis.fetch = ((url: string, init?: RequestInit) => svara(String(url), init)) as typeof fetch;
  try {
    return await f();
  } finally {
    globalThis.fetch = forra;
  }
}

/** Varje test har en tidsgräns, så att en mutation som får ett anrop att hänga faller i stället för att hänga. */
const T = { timeout: 5_000 };

const kalla = (s: string): string => readFileSync(new URL(s, import.meta.url), "utf8");

// ------------------------------------------------------------------ W8: Retry-After når klienten

test("W8: lasJson bär serverns Retry-After i ApiFel vid 503", T, async () => {
  const { lasJson } = await apiModul();
  const fel = await medFetch(
    async () => svar(503, { fel: "Servern kör redan maximalt antal samtidiga beräkningar." }, { "Retry-After": "5" }),
    () => lasJson("/api/analys/gyf?omrade_id=x").then(() => null, (e: unknown) => e),
  );
  assert.ok(fel instanceof ApiFel);
  assert.equal(fel.status, 503);
  assert.equal((fel as ApiFel & { vantaMs?: number | null }).vantaMs, 5000);
});

// ------------------------------------------------------------------ W8: försök igen vid 503

test("W8: 503 ger nytt försök med 'väntar på ledig plats', väntan minst Retry-After, sedan svar", T, async () => {
  const { korAnalys } = await vantanModul();
  let n = 0;
  const texter: string[] = [];
  const sovMs: number[] = [];
  const ut = await korAnalys(
    async () => {
      n += 1;
      if (n <= 2) throw new ApiFel("upptagen", 503, 5000);
      return { ok: true };
    },
    { vidVantan: (t: string) => texter.push(t), sov: async (ms: number) => { sovMs.push(ms); }, basMs: 10, nu: () => 0 },
  );
  assert.deepEqual(ut, { ok: true });
  assert.equal(n, 3);
  assert.equal(texter.length, 2);
  assert.match(texter[0] ?? "", /Väntar på ledig plats \(försök 1 av 6\)/);
  assert.ok(sovMs.every((ms) => ms >= 5000), `väntan kortare än Retry-After: ${sovMs.join(", ")}`);
});

test("W8: utan Retry-After växer väntetiden som i vantan.ts", T, async () => {
  const { korAnalys } = await vantanModul();
  const sovMs: number[] = [];
  let n = 0;
  await korAnalys(
    async () => { n += 1; if (n <= 3) throw new ApiFel("upptagen", 503); return 1; },
    { sov: async (ms: number) => { sovMs.push(ms); }, basMs: 100, nu: () => 0 },
  );
  assert.deepEqual(sovMs, [100, 200, 400]);
});

test("W8: efter gränsen ges upp med ett tydligt fel", T, async () => {
  const { korAnalys } = await vantanModul();
  let n = 0;
  const fel = await korAnalys(
    async () => { n += 1; throw new ApiFel("upptagen", 503, 0); },
    { sov: async () => {}, basMs: 1, maxForsok: 3, nu: () => 0 },
  ).then(() => null, (e: unknown) => e);
  assert.equal(n, 3);
  assert.ok(fel instanceof ApiFel);
  assert.match((fel as Error).message, /upptagen med andra beräkningar vid 3 försök i rad/);
});

test("W8: andra fel än 503 (även 502) försöks inte igen", T, async () => {
  const { korAnalys } = await vantanModul();
  for (const status of [400, 404, 422, 500, 502, 504]) {
    let n = 0;
    const fel = await korAnalys(async () => { n += 1; throw new ApiFel("fel", status); }, { sov: async () => {} }).then(
      () => null,
      (e: unknown) => e,
    );
    assert.equal(n, 1, `status ${status}`);
    assert.equal((fel as ApiFel).status, status);
  }
});

// ------------------------------------------------------------------ Tidsgräns och Avbryt

test("tidsgräns: ett anrop som inte svarar avbryts med besked", T, async () => {
  const { korAnalys } = await vantanModul();
  let fickSignal: AbortSignal | null = null;
  const fel = await korAnalys(
    (signal: AbortSignal) => {
      fickSignal = signal;
      return new Promise((_, reject) => signal.addEventListener("abort", () => reject(new ApiFel("avbrutet", 0))));
    },
    { tidsgransMs: 20 },
  ).then(() => null, (e: unknown) => e);
  assert.ok(fickSignal && (fickSignal as AbortSignal).aborted, "fetch-signalen avbröts inte");
  assert.match((fel as Error).message, /inget svar på 0 s|inget svar på/);
});

test("Avbryt: under anropet och under väntan på ledig plats", T, async () => {
  const { korAnalys, AnalysAvbruten } = await vantanModul();
  const c1 = new AbortController();
  const p1 = korAnalys(
    (signal: AbortSignal) => new Promise((_, reject) => signal.addEventListener("abort", () => reject(new ApiFel("avbrutet", 0)))),
    { signal: c1.signal },
  );
  c1.abort();
  assert.ok((await p1.then(() => null, (e: unknown) => e)) instanceof AnalysAvbruten);

  const c2 = new AbortController();
  let n = 0;
  const p2 = korAnalys(async () => { n += 1; throw new ApiFel("upptagen", 503, 60_000); }, {
    signal: c2.signal,
    vidVantan: () => setTimeout(() => c2.abort(), 5),
  });
  const fel2 = await p2.then(() => null, (e: unknown) => e);
  assert.ok(fel2 instanceof AnalysAvbruten, "Avbryt under väntan på ledig plats väntade ut Retry-After");
  assert.equal(n, 1);
});

// ------------------------------------------------------------------ W5: ett ekologianrop åt gången

test("W5: två ekologianrop med samma parametrar medan det första pågår ger ett enda serveranrop", T, async () => {
  const { hamtaEkologiAnalys } = await apiModul();
  let n = 0;
  const slapp: Array<() => void> = [];
  const [a, b] = await medFetch(
    async () => {
      n += 1;
      await new Promise<void>((r) => { slapp.push(r); });
      return svar(200, { ok: n });
    },
    async () => {
      const pa = hamtaEkologiAnalys({ omrade_id: "w5-p", natverk: "groda" });
      const pb = hamtaEkologiAnalys({ omrade_id: "w5-p", natverk: "groda" });
      await new Promise((r) => setTimeout(r, 5));
      for (const r of slapp) r();
      return Promise.all([pa, pb]);
    },
  );
  assert.equal(n, 1, "klienten startade två ekologianrop för samma projekt och parametrar");
  assert.deepEqual(a, b);
});

test("W5: nya parametrar avbryter det pågående ekologianropet (ett åt gången)", T, async () => {
  const { hamtaEkologiAnalys } = await apiModul();
  const signaler: AbortSignal[] = [];
  await medFetch(
    async (_url, init) => {
      const s = init?.signal as AbortSignal;
      signaler.push(s);
      if (signaler.length === 1) {
        return new Promise<Response>((_, reject) => s.addEventListener("abort", () => reject(new DOMException("avbrutet", "AbortError"))));
      }
      return svar(200, { ok: true });
    },
    async () => {
      const forsta = hamtaEkologiAnalys({ omrade_id: "w5-q" }).catch(() => "avbrutet");
      await new Promise((r) => setTimeout(r, 1));
      await hamtaEkologiAnalys({ omrade_id: "w5-q", scenario: "mitt-forslag" });
      const utfall = await Promise.race([forsta, new Promise((r) => setTimeout(() => r("hänger"), 200))]);
      assert.equal(utfall, "avbrutet", "det förra ekologianropet avbröts inte");
    },
  );
  assert.equal(signaler.length, 2);
  assert.ok(signaler[0]?.aborted, "det förra ekologianropet avbröts inte");
});

test("W5: efter ett avslutat anrop startar samma parametrar ett nytt anrop (ingen cache av svaret)", T, async () => {
  const { hamtaEkologiAnalys } = await apiModul();
  let n = 0;
  await medFetch(
    async () => { n += 1; return svar(200, { n }); },
    async () => {
      await hamtaEkologiAnalys({ omrade_id: "w5-r" });
      await hamtaEkologiAnalys({ omrade_id: "w5-r" });
    },
  );
  assert.equal(n, 2);
});

// ------------------------------------------------------------------ Kopplingen i de fyra panelerna

test("panelerna visar 'väntar på ledig plats' och Avbryt medan analysen pågår", T, async () => {
  const vantText = "Servern är upptagen med andra beräkningar. Väntar på ledig plats (försök 1 av 6) …";
  const gyf = (await import("./gyf-utci.ts")) as Modul;
  const luft = (await import("./luftflik.ts")) as Modul;
  const html = (await import("./arbetsyta-html.ts")) as Modul;
  const gyfHtml: string = gyf.gyfPanelHtml({ profil: "stockholm", laddar: true, fel: null, svar: null, scenario: null, vantText });
  const vsHtml: string = gyf.varmestressPanelHtml({
    param: gyf.STANDARD_VARMESTRESS_PARAM, laddar: true, fel: null, svar: null, scenario: null, aktivtLagerRoll: null, vantText: null,
  });
  const luftHtml: string = luft.luftSkissResultatHtml(null, true, null, vantText);
  const ekoHtml: string = html.ekologiUtanVyHtml({
    info: null, harUnderlag: true, natverkLista: [], valtNatverk: null, ekologi: null, ekologiFel: null,
    ekologiLaddar: true, ekologiVantText: vantText, underlag: {}, ekoLagerHtml: "", dpcHtml: "",
  });
  for (const [namn, h, id] of [["GYF", gyfHtml, "ar-gyf-avbryt"], ["UTCI", vsHtml, "ar-vs-avbryt"], ["luftskiss", luftHtml, "ar-luft-skiss-avbryt"], ["ekologi", ekoHtml, "ar-eko-avbryt"]] as const) {
    assert.match(h, new RegExp(`id="${id}"[^>]*>Avbryt<`), `${namn}: ingen Avbryt-knapp`);
    assert.match(h, /fortsätter på servern/, `${namn}: Avbryt säger inte att servern räknar vidare`);
  }
  for (const [namn, h] of [["GYF", gyfHtml], ["luftskiss", luftHtml], ["ekologi", ekoHtml]] as const) {
    assert.match(h, /Väntar på ledig plats/, `${namn}: väntan på ledig plats syns inte`);
  }
  assert.match(vsHtml, /Beräknar SVF, skugga, T<sub>mrt<\/sub> och UTCI/);
  assert.match(luft.luftSkissResultatHtml(null, true), /Beräknar skissutsläpp/);
});

test("de fyra analysanropen går genom korAnalys, och Avbryt-knapparna är kopplade", T, () => {
  assert.match(kalla("../api.ts"), /korAnalys\(/, "ekologi: hamtaEkologiAnalys går inte genom korAnalys");
  const gyf = kalla("./gyf-utci.ts");
  assert.equal((gyf.match(/korAnalys\(/g) ?? []).length, 2, "GYF och UTCI går inte båda genom korAnalys");
  assert.match(gyf, /m\.id === "ar-gyf-avbryt"/);
  assert.match(gyf, /m\.id === "ar-vs-avbryt"/);
  assert.match(kalla("./arbetsyta-karta.ts"), /korAnalys\(/, "luftskiss går inte genom korAnalys");
  const yta = kalla("./arbetsyta.ts");
  assert.match(yta, /#ar-eko-avbryt/);
  assert.match(yta, /m\.id === "ar-eko-avbryt"\) \{\s*avbrytEkologiAnalys\(\)/);
  assert.match(yta, /m\.id === "ar-luft-skiss-avbryt"\) \{\s*karta\.avbrytLuftSkiss\(\)/);
});
