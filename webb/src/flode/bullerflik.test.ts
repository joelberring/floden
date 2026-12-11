/*
 * Körs med `npm test`. Deterministiska tester för Buller Spår B UI (`bullerflik.ts`,
 * `buller-tabell.ts` och `kartapi.ts`):
 * - `metod: "skiss"` och `"hybrid"` i `byggBullerBegaran*` och `beraknaBullerSkiss`,
 * - Knapp "Kontrollera flaggade fasader med Nord2000" (`#ar-bl-hybrid`),
 * - `[L_min, L_max]`, flaggskäl, topp-3 vägar (`vag_id` + `%`) i fasadtabell & detaljvy,
 * - Klickbar fasadpunkt / koordinatslagning och bevarad `BULLER_SKISS_BANNER`.
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  BULLER_FLAGGA_LANG_MJUK_MARK,
  BULLER_FLAGGA_NARA_RIKTVARDE,
  BULLER_FLAGGA_OSAKER_MARKSLAG,
  BULLER_FLAGGA_SKUGGZONSKANT,
  BULLER_FLAGGA_SLUTEN_GARD,
  BULLER_SKISS_BANNER,
  STANDARD_BULLER_PARAM,
  bullerFlaggaSkal,
  bullerPanelHtml,
  byggBullerBegaran,
  byggBullerBegaranMedTrafik,
  fasadBullerTabellHtml,
  fasadPunktDetaljHtml,
  fasadRadDetaljHtml,
  kopplaBullerPanel,
  tolkaFasadBullerPunkter,
  tolkaFasadBullerTabell,
  type BullerAnalysSvar,
  type BullerPanelTillstand,
  type TrafikValdLank,
} from "./bullerflik.ts";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import type { BullerMetod, beraknaBullerSkiss } from "../karta/kartapi.ts";

test("BULLER_SKISS_BANNER är oförändrad och hybrid-knappen finns i panelen", () => {
  assert.equal(BULLER_SKISS_BANNER, "SKISS — ej Nord2000-konform (formell bullerrapport spärrad)");
  const tillstand: BullerPanelTillstand = {
    param: { ...STANDARD_BULLER_PARAM },
    laddar: false,
    fel: null,
    svar: null,
    scenario: null,
    visaLager: true,
  };
  const html = bullerPanelHtml(tillstand);
  assert.ok(html.includes(BULLER_SKISS_BANNER));
  assert.ok(html.includes('id="ar-bl-kor"'));
  assert.ok(html.includes('id="ar-bl-hybrid"'));
  assert.ok(html.includes("Kontrollera flaggade fasader med Nord2000"));
});

test("byggBullerBegaran och byggBullerBegaranMedTrafik vidarebefordrar metod", () => {
  const p = {
    ...STANDARD_BULLER_PARAM,
    adt_fordon_dygn: 5000,
    vag_start_e: 151000,
    vag_start_n: 6580000,
    vag_slut_e: 151100,
    vag_slut_n: 6580000,
  };
  const skiss = byggBullerBegaran("demo", p, null, "skiss");
  assert.equal(skiss.metod, "skiss");

  const lank: TrafikValdLank = {
    lank_id: "gata_1",
    gatunamn: "Huvudgatan",
    koordinater: [
      [151000, 6580000],
      [151100, 6580000],
    ],
    adt_fordon_dygn: 6000,
    prognos_adt_fordon_dygn: null,
    hastighet_km_h: 50,
    andel_tung_pct: 8,
    adt_kalla: "NVDB",
    kallmarke: "NVDB",
    osaker: false,
  };
  const hybrid = byggBullerBegaranMedTrafik("demo", p, [lank], {
    scenario: "forslag_1",
    trafikLage: "nulage",
    metod: "hybrid",
  });
  assert.equal(hybrid.metod, "hybrid");
  assert.equal(hybrid.scenario, "forslag_1");
});

test("beraknaBullerSkiss i kartapi accepterar metod och valfri vagsegment (typkontroll + kontrakt)", () => {
  type BegaranTyp = Parameters<typeof beraknaBullerSkiss>[0];
  const begaran: BegaranTyp = { omrade_id: "demo", metod: "hybrid" as BullerMetod };
  assert.equal(begaran.metod, "hybrid");

  const kartaApiPath = path.resolve(
    path.dirname(fileURLToPath(import.meta.url)),
    "..",
    "karta",
    "kartapi.ts",
  );
  const kalla = fs.readFileSync(kartaApiPath, "utf-8");
  assert.ok(kalla.includes("export const beraknaBullerSkiss"));
  assert.ok(kalla.includes("metod?: BullerMetod"));
  assert.ok(kalla.includes("vagsegment?: BullerVagSegment[]"));
});

test("bullerFlaggaSkal, tolkaFasadBullerPunkter och detaljvy visar intervall, flaggor och topp-3 källor", () => {
  const skal = bullerFlaggaSkal(
    BULLER_FLAGGA_NARA_RIKTVARDE |
      BULLER_FLAGGA_SKUGGZONSKANT |
      BULLER_FLAGGA_SLUTEN_GARD |
      BULLER_FLAGGA_LANG_MJUK_MARK |
      BULLER_FLAGGA_OSAKER_MARKSLAG,
  );
  assert.equal(skal.length, 5);

  const features = [
    {
      type: "Feature" as const,
      geometry: { type: "Point" as const, coordinates: [151120, 6580150] as [number, number] },
      properties: {
        fasadpunkt_id: "B1_P2_N",
        byggnad_id: "B1",
        vaning: 2,
        laeq_24h_dba: 57.4,
        lafmax_dba: null,
        ljudniva_min_dba: 54.2,
        ljudniva_max_dba: 60.6,
        flaggor: BULLER_FLAGGA_NARA_RIKTVARDE | BULLER_FLAGGA_SKUGGZONSKANT,
        topp_kallor: [
          { vag_id: "E4", andel_pct: 68 },
          { vag_id: "Sveavagen", andel_pct: 22 },
          { vag_id: "Lokalgata", andel_pct: 10 },
          { vag_id: "Bortvald", andel_pct: 0 },
        ],
        berakningsmetod: "skiss",
      },
    },
  ];
  const punkter = tolkaFasadBullerPunkter(features);
  assert.equal(punkter.length, 1);
  const punkt = punkter[0]!;
  assert.equal(punkt.fasadpunkt_id, "B1_P2_N");
  assert.equal(punkt.topp_kallor.length, 3);

  const punktHtml = fasadPunktDetaljHtml(punkt);
  assert.ok(punktHtml.includes("54,2"));
  assert.ok(punktHtml.includes("60,6"));
  assert.ok(punktHtml.includes("Nära riktvärde"));
  assert.ok(punktHtml.includes("Skuggzonskant"));
  assert.ok(punktHtml.includes("E4 · 68%"));
  assert.ok(!punktHtml.includes("Bortvald"));

  const rader = tolkaFasadBullerTabell({ tyst_sida: null }, features);
  assert.equal(rader.length, 1);
  const rad = rader[0]!;
  assert.equal(rad.intervall_min_dba, 54.2);
  assert.equal(rad.intervall_max_dba, 60.6);
  assert.equal(rad.antal_flaggade, 1);
  const radHtml = fasadRadDetaljHtml(rad);
  assert.ok(radHtml.includes("E4 · 68%"));

  const tabHtml = fasadBullerTabellHtml({
    rader,
    allaVaningar: [2],
    valdVaning: "alla",
    sortering: { kolumn: "laeq_max", stigande: false },
    valdRad: "B1:2",
  });
  assert.ok(tabHtml.includes("Intervall [L_min, L_max]"));
  assert.ok(tabHtml.includes("E4 (68%)"));
});

test("kopplaBullerPanel kör skiss och hybrid samt uppdaterar detaljvy vid klick", async () => {
  interface MockEl {
    tag: string;
    id: string;
    value: string;
    checked: boolean;
    dataset: Record<string, string>;
    attrs: Record<string, string>;
    closest(sel: string): MockEl | null;
    getAttribute(k: string): string | null;
    setAttribute(k: string, v: string): void;
  }

  const skapaBehallare = () => {
    let htmlStr = "";
    let noder: MockEl[] = [];
    const lyssnare = new Map<string, Array<(e: unknown) => void>>();

    const parsaAttr = (attrStr: string): Record<string, string> => {
      const ut: Record<string, string> = {};
      const re = /([a-zA-Z0-9_-]+)(?:="([^"]*)")?/g;
      let m: RegExpExecArray | null;
      while ((m = re.exec(attrStr))) {
        const nyckel = m[1];
        if (nyckel) ut[nyckel] = m[2] ?? "";
      }
      return ut;
    };

    const parsaHtml = (html: string): MockEl[] => {
      const ut: MockEl[] = [];
      const re = /<([a-zA-Z0-9]+)\b([^>]*)>/g;
      let m: RegExpExecArray | null;
      while ((m = re.exec(html))) {
        const tag = (m[1] ?? "").toLowerCase();
        if (!tag || tag.startsWith("/")) continue;
        const attrs = parsaAttr(m[2] ?? "");
        const dataset: Record<string, string> = {};
        for (const [k, v] of Object.entries(attrs)) {
          if (k.startsWith("data-")) {
            const camel = k.slice(5).replace(/-([a-z])/g, (_, c: string) => c.toUpperCase());
            dataset[camel] = v;
          }
        }
        const el: MockEl = {
          tag,
          id: attrs.id ?? "",
          value: attrs.value ?? "",
          checked: "checked" in attrs,
          dataset,
          attrs,
          closest(sel: string): MockEl | null {
            for (const del of sel.split(",")) {
              const s = del.trim();
              if (s.startsWith("#") && el.id === s.slice(1)) return el;
              const attrM = /^\[([^=\]]+)\]$/.exec(s);
              if (attrM && attrM[1] && attrM[1] in el.attrs) return el;
            }
            return null;
          },
          getAttribute: (k: string) => (k in el.attrs ? (el.attrs[k] ?? null) : null),
          setAttribute: (k: string, v: string) => {
            el.attrs[k] = v;
          },
        };
        ut.push(el);
      }
      return ut;
    };

    const matchar = (el: MockEl, sel: string): boolean => {
      if (sel.startsWith("#")) return el.id === sel.slice(1);
      const attrM = /^\[([^=\]]+)(?:="([^"]*)")?\]$/.exec(sel);
      if (attrM && attrM[1]) {
        const k = attrM[1];
        if (!(k in el.attrs)) return false;
        return attrM[2] === undefined || el.attrs[k] === attrM[2];
      }
      return false;
    };

    return {
      get innerHTML() {
        return htmlStr;
      },
      set innerHTML(v: string) {
        htmlStr = v;
        noder = parsaHtml(v);
      },
      querySelector<T = MockEl>(sel: string): T | null {
        return (noder.find((el) => matchar(el, sel)) ?? null) as unknown as T | null;
      },
      addEventListener(typ: string, fn: (e: unknown) => void): void {
        const arr = lyssnare.get(typ) ?? [];
        arr.push(fn);
        lyssnare.set(typ, arr);
      },
      dispatch(typ: string, target: MockEl): void {
        for (const fn of lyssnare.get(typ) ?? []) {
          fn({ target });
        }
      },
    };
  };

  const dom = skapaBehallare();
  const ac = new AbortController();
  const kontroller = kopplaBullerPanel(dom as unknown as HTMLElement, {
    projekt: "demo",
    hamtaScenario: () => null,
    hamtaLage: () => "nulage",
    hamtaUtbredning: () => ({ x_min: 151000, y_min: 6580000, x_max: 151200, y_max: 6580200 }),
    onBullerlagerAndrat: () => {},
    signal: ac.signal,
  });

  dom.querySelector("#ar-bl-adt")!.value = "5000";
  dom.querySelector("#ar-bl-e1")!.value = "151010";
  dom.querySelector("#ar-bl-n1")!.value = "6580010";
  dom.querySelector("#ar-bl-e2")!.value = "151110";
  dom.querySelector("#ar-bl-n2")!.value = "6580010";

  const metodAnrop: string[] = [];
  const skapaMockSvar = (metod: "skiss" | "hybrid"): BullerAnalysSvar => ({
    format: "floden-buller-webb/v1",
    omrade_id: "demo",
    scenario: null,
    metod,
    nord2000_konform: false,
    metodstatus: "skiss",
    rapport_sparrad: false,
    sammanfattning: {
      metod,
      nord2000_konform: false,
      metodstatus: "skiss",
      rapport_sparrad: false,
      laeq_max_dba: 62.0,
      laeq_medel_dba: 52.0,
      andel_over_55_dba_pct: 30,
      andel_over_60_dba_pct: 8,
      antal_fasadpunkter: 2,
      fasad_laeq_max_dba: 59.0,
      fasad_laeq_medel_dba: 55.0,
      fasad_lafmax_max_dba: null,
      vaxel_avklippt: metod === "hybrid",
      antal_overblivna: metod === "hybrid" ? 4 : 0,
      mottagarhojd_m: 2,
      raster_cell_m: 5,
      varningar: [],
    },
    fore: {
      metod,
      nord2000_konform: false,
      metodstatus: "skiss",
      rapport_sparrad: false,
      laeq_max_dba: 62.0,
      laeq_medel_dba: 52.0,
      andel_over_55_dba_pct: 30,
      andel_over_60_dba_pct: 8,
      antal_fasadpunkter: 2,
      fasad_laeq_max_dba: 59.0,
      fasad_laeq_medel_dba: 55.0,
      fasad_lafmax_max_dba: null,
      mottagarhojd_m: 2,
      raster_cell_m: 5,
      varningar: [],
    },
    efter: null,
    jamforelse: null,
    fasad_buller: {
      type: "FeatureCollection",
      features: [
        {
          type: "Feature",
          geometry: { type: "Point", coordinates: [151050, 6580040] },
          properties: {
            fasadpunkt_id: "FP_1",
            byggnad_id: "HusA",
            vaning: 1,
            laeq_24h_dba: 55.5,
            ljudniva_min_dba: 53.0,
            ljudniva_max_dba: 58.0,
            flaggor: BULLER_FLAGGA_NARA_RIKTVARDE,
            topp_kallor: [{ vag_id: "vag_1", andel_pct: 90 }],
            berakningsmetod: metod,
          },
        },
        {
          type: "Feature",
          geometry: { type: "Point", coordinates: [151080, 6580040] },
          properties: {
            fasadpunkt_id: "FP_2",
            byggnad_id: "HusB",
            vaning: 1,
            laeq_24h_dba: 59.0,
            ljudniva_min_dba: 56.5,
            ljudniva_max_dba: 61.5,
            flaggor: BULLER_FLAGGA_SLUTEN_GARD,
            topp_kallor: [{ vag_id: "vag_2", andel_pct: 75 }],
            berakningsmetod: metod,
          },
        },
      ],
    },
    lager: {},
    varningar: [],
  });

  const origFetch = globalThis.fetch;
  const hadDoc = "document" in globalThis;
  const origDoc = (globalThis as { document?: unknown }).document;
  if (!hadDoc) (globalThis as { document?: { cookie: string } }).document = { cookie: "" };
  globalThis.fetch = (async (_url: unknown, init?: RequestInit) => {
    const parsed = JSON.parse(String(init?.body ?? "{}")) as { metod?: string };
    const metod = (parsed.metod === "hybrid" ? "hybrid" : "skiss") as "skiss" | "hybrid";
    metodAnrop.push(metod);
    const svar = skapaMockSvar(metod);
    return {
      ok: true,
      status: 200,
      json: async () => svar,
      text: async () => JSON.stringify(svar),
    } as unknown as Response;
  }) as typeof fetch;

  try {
    dom.dispatch("click", dom.querySelector("#ar-bl-kor")!);
    for (let i = 0; i < 20 && kontroller.status().laddar; i += 1) {
      await new Promise((r) => setTimeout(r, 5));
    }
    assert.deepEqual(metodAnrop, ["skiss"]);
    assert.ok(dom.innerHTML.includes("[53,0, 58,0] dB(A)"));

    dom.dispatch("click", dom.querySelector('[data-bl-fasad-punkt="FP_2"]')!);
    assert.ok(dom.innerHTML.includes("[56,5, 61,5] dB(A)"));
    assert.ok(dom.innerHTML.includes("vag_2 · 75%"));

    dom.dispatch("click", dom.querySelector("#ar-bl-hybrid")!);
    for (let i = 0; i < 20 && kontroller.status().laddar; i += 1) {
      await new Promise((r) => setTimeout(r, 5));
    }
    assert.deepEqual(metodAnrop, ["skiss", "hybrid"]);
    assert.ok(dom.innerHTML.includes("4 punkter beräknas med skissintervall i hybridkörningen"));

    const hittad = kontroller.valjFasadKoordinat?.(151051, 6580041);
    assert.equal(hittad?.fasadpunkt_id, "FP_1");
    assert.ok(dom.innerHTML.includes('data-bl-detalj-punkt="FP_1"'));
  } finally {
    globalThis.fetch = origFetch;
    if (!hadDoc) delete (globalThis as { document?: unknown }).document;
    else (globalThis as { document?: unknown }).document = origDoc;
  }
});
