/*
 * Körs med `npm test`. Deterministiska tester för `buller-tabell.ts` och `bullerflik.ts`:
 * - 9-stegs färgblindsäker dB(A)-skala (`#DCEBE6`..`#511428`),
 * - 2D-höjdförval (`2 / 5 / 8 / 11 / 14 m`) + `fokus_2m` (`raster_cell_m: 2`),
 * - `tolkaFasadBullerTabell` (både backend `tyst_sida.per_byggnad_vaning` och klient-fallback),
 * - Våningsfiltrering, deterministisk sortering, svensk decimalformatering & `null`-hantering,
 * - `bullerLagerTeckenHtml` för `"klasser"`, `"kontinuerlig"` och `"divergerande"`,
 * - Bevarad `BULLER_SKISS_BANNER` och full återexport från `bullerflik.ts`.
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  BULLER_FARG_KLASSER,
  BULLER_HOJD_FORVAL,
  BULLER_SKISS_BANNER,
  STANDARD_BULLER_PARAM,
  bullerFargForDba,
  bullerLagerTeckenHtml,
  bullerNioStegTeckenHtml,
  bullerPanelHtml,
  bullerVaningarFranRader,
  byggBullerBegaran,
  byggBullerBegaranMedTrafik,
  fasadBullerTabellHtml,
  filtreraOchSorteraFasadBuller,
  kopplaBullerPanel,
  tolkaFasadBullerTabell,
  type BullerAnalysSvar,
  type BullerLagerRef,
  type TrafikValdLank,
} from "./bullerflik.ts";
import * as bullerTabell from "./buller-tabell.ts";

test("BULLER_HOJD_FORVAL och fokus_2m i byggBullerBegaran / byggBullerBegaranMedTrafik", () => {
  assert.deepEqual(BULLER_HOJD_FORVAL, [2, 5, 8, 11, 14]);
  assert.equal(STANDARD_BULLER_PARAM.fokus_2m, false);

  const basParam = {
    ...STANDARD_BULLER_PARAM,
    adt_fordon_dygn: 5000,
    vag_start_e: 150000,
    vag_start_n: 6580000,
    vag_slut_e: 150100,
    vag_slut_n: 6580000,
  };

  // Standard (fokus_2m: false) utelämnar raster_cell_m så bakåtkompatibiliteten är 100 %
  const begStd = byggBullerBegaran("demo", basParam);
  assert.equal("raster_cell_m" in begStd, false);

  // fokus_2m: true sätter raster_cell_m: 2
  const begFokus = byggBullerBegaran("demo", { ...basParam, fokus_2m: true, mottagarhojd_m: 8 });
  assert.equal(begFokus.mottagarhojd_m, 8);
  assert.equal(begFokus.raster_cell_m, 2);

  const lank: TrafikValdLank = {
    lank_id: "gata_1",
    gatunamn: "Vasagatan",
    koordinater: [
      [150010, 6580020],
      [150120, 6580020],
    ],
    adt_fordon_dygn: 7000,
    prognos_adt_fordon_dygn: null,
    hastighet_km_h: 40,
    andel_tung_pct: 6,
    adt_kalla: "NVDB",
    kallmarke: "NVDB",
    osaker: false,
  };
  const begTrafikAv = byggBullerBegaranMedTrafik("demo", basParam, [lank]);
  assert.equal("raster_cell_m" in begTrafikAv, false);

  const begTrafikPa = byggBullerBegaranMedTrafik("demo", { ...basParam, fokus_2m: true }, [lank]);
  assert.equal(begTrafikPa.raster_cell_m, 2);
});

test("9-stegs färgblindsäker bullerskala och bullerFargForDba täcker alla trösklar", () => {
  assert.equal(BULLER_FARG_KLASSER.length, 9);
  assert.deepEqual(
    BULLER_FARG_KLASSER.map((k) => k.farg),
    ["#DCEBE6", "#B7D5C9", "#E6DCA8", "#E8C374", "#DE9B4E", "#CF6D3F", "#B4462B", "#852720", "#511428"],
  );

  assert.equal(bullerFargForDba(null), null);
  assert.equal(bullerFargForDba(undefined), null);
  assert.equal(bullerFargForDba(Number.NaN), null);
  assert.equal(bullerFargForDba(44.9), "#DCEBE6");
  assert.equal(bullerFargForDba(45.0), "#B7D5C9");
  assert.equal(bullerFargForDba(50.0), "#E6DCA8");
  assert.equal(bullerFargForDba(55.0), "#E8C374");
  assert.equal(bullerFargForDba(57.5), "#DE9B4E");
  assert.equal(bullerFargForDba(60.0), "#CF6D3F");
  assert.equal(bullerFargForDba(62.5), "#B4462B");
  assert.equal(bullerFargForDba(65.0), "#852720");
  assert.equal(bullerFargForDba(70.0), "#511428");
  assert.equal(bullerFargForDba(82.3), "#511428");

  const legend = bullerNioStegTeckenHtml();
  assert.match(legend, /SKISS/);
  assert.match(legend, /#DCEBE6/);
  assert.match(legend, /#511428/);
});

test("bullerLagerTeckenHtml hanterar klasser med färgrutor och takmaskning", () => {
  const klassLager: BullerLagerRef = {
    id: "bl_klasser",
    roll: "ekvivalent_ljudniva_dba",
    typ: "bas",
    etikett: "Ekvivalent ljudnivå",
    enhet: "dB(A)",
    farg: "buller_dba",
    skala: { min: 40, max: 75 },
    teckenforklaring: {
      typ: "klasser",
      klasser: BULLER_FARG_KLASSER.map((k) => ({ fran: k.min ?? 0, farg: k.farg, etikett: k.etikett })),
    },
    utbredning: { x_min: 0, y_min: 0, x_max: 10, y_max: 10 },
    pixelstorlek_m: 5,
    bredd_px: 2,
    hojd_px: 2,
    tak_maskat: true,
    png: "/test.png",
  };
  const html = bullerLagerTeckenHtml(klassLager);
  assert.match(html, /class="flode-klasser"/);
  assert.match(html, /#DCEBE6/);
  assert.match(html, /#511428/);
  assert.match(html, /tak, inte mark/);
});

test("tolkaFasadBullerTabell använder backendens tyst_sida när den finns och faller tillbaka på features när den saknas", () => {
  const features = [
    {
      properties: { byggnad_id: "H10", vaning: 1, laeq_24h_dba: 63.4, lafmax_dba: null },
    },
    {
      properties: { byggnad_id: "H10", vaning: 1, laeq_24h_dba: 52.1, lafmax_dba: null },
    },
    {
      properties: { byggnad_id: "H2", vaning: 2, laeq_24h_dba: 66.0, lafmax_dba: 81.2 },
    },
    {
      properties: { byggnad_id: "H2", vaning: 2, laeq_24h_dba: 58.3, lafmax_dba: 72.5 },
    },
  ];

  // Fallback utan tyst_sida och med null L_AFmax
  const fallback = tolkaFasadBullerTabell({}, features);
  assert.equal(fallback.length, 2);
  const h10 = fallback.find((r) => r.byggnad_id === "H10")!;
  assert.equal(h10.vaning, 1);
  assert.equal(h10.laeq_min_dba, 52.1);
  assert.equal(h10.laeq_max_dba, 63.4);
  assert.equal(h10.lafmax_max_dba, null);
  assert.equal(h10.har_tyst_sida, true);
  assert.equal(h10.klarar_2015_216, true);

  const h2 = fallback.find((r) => r.byggnad_id === "H2")!;
  assert.equal(h2.lafmax_max_dba, 81.2);
  assert.equal(h2.har_tyst_sida, false);
  assert.equal(h2.klarar_2015_216, false);

  // Backend auktoritativ när tyst_sida.per_byggnad_vaning finns
  const backend = tolkaFasadBullerTabell(
    {
      tyst_sida: {
        antal_byggnad_vaningar: 1,
        antal_med_tyst_sida: 0,
        antal_klarar_2015_216: 0,
        per_byggnad_vaning: [
          {
            byggnad_id: "B99",
            vaning: 3,
            antal_punkter: 8,
            laeq_min_dba: 54.0,
            laeq_max_dba: 64.2,
            lafmax_min_dba: 71.5, // över 70 -> backend säger ingen tyst sida
            lafmax_max_dba: 79.8,
            har_tyst_sida: false,
            klarar_2015_216: false,
          },
        ],
        per_byggnad: [],
      },
    },
    features,
  );
  assert.equal(backend.length, 1);
  assert.equal(backend[0]?.byggnad_id, "B99");
  assert.equal(backend[0]?.har_tyst_sida, false);
  assert.equal(backend[0]?.klarar_2015_216, false);
});

test("filtreraOchSorteraFasadBuller och fasadBullerTabellHtml sorterar, filtrerar våning och behåller svensk formatering", () => {
  const rader = [
    {
      byggnad_id: "B2",
      vaning: 1,
      antal_punkter: 4,
      laeq_min_dba: 48.0,
      laeq_max_dba: 61.5,
      lafmax_min_dba: 62.0,
      lafmax_max_dba: 75.0,
      har_tyst_sida: true,
      klarar_2015_216: true,
    },
    {
      byggnad_id: "B10",
      vaning: 2,
      antal_punkter: 4,
      laeq_min_dba: 57.0,
      laeq_max_dba: 64.8,
      lafmax_min_dba: null,
      lafmax_max_dba: null,
      har_tyst_sida: false,
      klarar_2015_216: false,
    },
    {
      byggnad_id: "B1",
      vaning: 2,
      antal_punkter: 4,
      laeq_min_dba: 51.2,
      laeq_max_dba: 64.8,
      lafmax_min_dba: 66.0,
      lafmax_max_dba: 80.4,
      har_tyst_sida: true,
      klarar_2015_216: true,
    },
  ];

  const vaningar = bullerVaningarFranRader(rader);
  assert.deepEqual(vaningar, [1, 2]);

  // Standard: laeq_max desc, lafmax_max desc (null sist), byggnad asc numeric, vaning asc
  const alla = filtreraOchSorteraFasadBuller(rader, "alla");
  assert.deepEqual(
    alla.map((r) => r.byggnad_id),
    ["B1", "B10", "B2"],
  );

  // Filter Plan 1
  const plan1 = filtreraOchSorteraFasadBuller(rader, 1);
  assert.deepEqual(
    plan1.map((r) => `${r.byggnad_id}:${r.vaning}`),
    ["B2:1"],
  );

  // Sortering på byggnad stigande numeriskt (B1, B2, B10)
  const byggSort = filtreraOchSorteraFasadBuller(rader, "alla", { kolumn: "byggnad", stigande: true });
  assert.deepEqual(
    byggSort.map((r) => r.byggnad_id),
    ["B1", "B2", "B10"],
  );

  const tabellHtml = fasadBullerTabellHtml({
    rader: alla,
    allaVaningar: vaningar,
    valdVaning: "alla",
    sortering: { kolumn: "laeq_max", stigande: false },
    antalTotalt: rader.length,
  });
  assert.match(tabellHtml, /data-bl-vaning="alla"[^>]*aria-pressed="true"/);
  assert.match(tabellHtml, /data-bl-vaning="2"/);
  assert.match(tabellHtml, /64,8/);
  assert.match(tabellHtml, /80,4 dB\(A\)/);
  assert.match(tabellHtml, /Tyst sida \(klarar\)/);
  assert.match(tabellHtml, /Överskrider 2015:216/);
});

test("bullerPanelHtml visar höjdförval, fokus_2m, SKISS-banner och fasadtabell per våning", () => {
  const svar: BullerAnalysSvar = {
    format: "floden-buller-webb/v1",
    omrade_id: "demokvarteret",
    scenario: null,
    nord2000_konform: false,
    metodstatus: "skiss",
    rapport_sparrad: true,
    sammanfattning: {
      nord2000_konform: false,
      metodstatus: "skiss",
      rapport_sparrad: true,
      laeq_max_dba: 64.1,
      laeq_medel_dba: 54.0,
      andel_over_55_dba_pct: 40,
      andel_over_60_dba_pct: 12,
      antal_fasadpunkter: 2,
      fasad_laeq_max_dba: 63.2,
      fasad_laeq_medel_dba: 55.4,
      fasad_lafmax_max_dba: 78.6,
      tyst_sida: {
        antal_byggnad_vaningar: 1,
        antal_med_tyst_sida: 1,
        antal_klarar_2015_216: 1,
        per_byggnad_vaning: [
          {
            byggnad_id: "Hus-1",
            vaning: 2,
            antal_punkter: 2,
            laeq_min_dba: 49.5,
            laeq_max_dba: 63.2,
            lafmax_min_dba: 64.0,
            lafmax_max_dba: 78.6,
            har_tyst_sida: true,
            klarar_2015_216: true,
          },
        ],
        per_byggnad: [],
      },
      mottagarhojd_m: 5,
      raster_cell_m: 2,
      varningar: [],
    },
    fore: {
      nord2000_konform: false,
      metodstatus: "skiss",
      rapport_sparrad: true,
      laeq_max_dba: 64.1,
      laeq_medel_dba: 54.0,
      andel_over_55_dba_pct: 40,
      andel_over_60_dba_pct: 12,
      antal_fasadpunkter: 2,
      fasad_laeq_max_dba: 63.2,
      fasad_laeq_medel_dba: 55.4,
      mottagarhojd_m: 5,
      raster_cell_m: 2,
      varningar: [],
    },
    efter: null,
    jamforelse: null,
    fasad_buller: { type: "FeatureCollection", features: [] },
    lager: {},
    varningar: [],
  };

  const html = bullerPanelHtml({
    param: { ...STANDARD_BULLER_PARAM, mottagarhojd_m: 5, fokus_2m: true },
    laddar: false,
    fel: null,
    svar,
    scenario: null,
    visaLager: false,
  });

  assert.ok(html.includes(BULLER_SKISS_BANNER));
  assert.match(html, /data-bl-hojd="5"[^>]*aria-pressed="true"/);
  assert.match(html, /id="ar-bl-fokus-2m"[^>]*checked/);
  assert.match(html, /78,6 dB\(A\)/);
  assert.match(html, /1 \/ 1/);
  assert.match(html, /id="ar-bl-fasad-sektion"/);
  assert.match(html, /Hus-1/);
  assert.match(html, /Plan 2/);
  assert.equal(typeof bullerTabell.tolkaFasadBullerTabell, "function");
});

test("tolkaFasadBullerTabell kräver att samma punkt klarar både L_Aeq <= 55 och L_AFmax <= 70 (SPLIT-regression)", () => {
  const splitFeatures = [
    {
      geometry: { type: "Point", coordinates: [150010, 6580010] },
      properties: { byggnad_id: "SPLIT", vaning: 1, laeq_24h_dba: 54.0, lafmax_dba: 76.0 },
    },
    {
      geometry: { type: "Point", coordinates: [150020, 6580010] },
      properties: { byggnad_id: "SPLIT", vaning: 1, laeq_24h_dba: 63.0, lafmax_dba: 68.0 },
    },
  ];
  const rader = tolkaFasadBullerTabell(null, splitFeatures);
  assert.equal(rader.length, 1);
  assert.equal(rader[0]?.byggnad_id, "SPLIT");
  assert.equal(rader[0]?.laeq_min_dba, 54.0);
  assert.equal(rader[0]?.laeq_max_dba, 63.0);
  assert.equal(rader[0]?.lafmax_min_dba, 68.0);
  assert.equal(rader[0]?.lafmax_max_dba, 76.0);
  // Ingen enskild punkt uppfyller både L_Aeq <= 55 och L_AFmax <= 70 -> får inte ge falsk tyst sida
  assert.equal(rader[0]?.har_tyst_sida, false);
  assert.equal(rader[0]?.klarar_2015_216, false);

  // När samma punkt klarar båda trösklarna blir tyst sida sann
  const godkand = tolkaFasadBullerTabell(null, [
    {
      geometry: { type: "Point", coordinates: [150010, 6580010] },
      properties: { byggnad_id: "OK", vaning: 1, laeq_24h_dba: 54.0, lafmax_dba: 69.5 },
    },
    {
      geometry: { type: "Point", coordinates: [150020, 6580010] },
      properties: { byggnad_id: "OK", vaning: 1, laeq_24h_dba: 63.0, lafmax_dba: 78.0 },
    },
  ]);
  assert.equal(godkand[0]?.har_tyst_sida, true);
  assert.equal(godkand[0]?.klarar_2015_216, true);
});

test("tolkaFasadBullerTabell avvisar felaktig GeoJSON-geometri och ogiltiga våningsnummer", () => {
  const ogiltigaFeatures = [
    {
      geometry: { type: "Polygon", coordinates: [[[150000, 6580000]]] },
      properties: { byggnad_id: "BAD_POLY", vaning: 1, laeq_24h_dba: 50 },
    },
    {
      geometry: { type: "Point", coordinates: [] },
      properties: { byggnad_id: "BAD_EMPTY", vaning: 1, laeq_24h_dba: 50 },
    },
    {
      geometry: { type: "Point", coordinates: [Number.NaN, 6580000] },
      properties: { byggnad_id: "BAD_NAN", vaning: 1, laeq_24h_dba: 50 },
    },
    {
      geometry: { type: "Point", coordinates: [150000, Number.POSITIVE_INFINITY] },
      properties: { byggnad_id: "BAD_INF", vaning: 1, laeq_24h_dba: 50 },
    },
    {
      geometry: { type: "Point", coordinates: [150000, 6580000] },
      properties: { byggnad_id: "BAD_V0", vaning: 0, laeq_24h_dba: 50 },
    },
    {
      geometry: { type: "Point", coordinates: [150000, 6580000] },
      properties: { byggnad_id: "BAD_VNEG", vaning: -1, laeq_24h_dba: 50 },
    },
    {
      geometry: { type: "Point", coordinates: [150000, 6580000] },
      properties: { byggnad_id: "BAD_VSTR", vaning: "2", laeq_24h_dba: 50 },
    },
    {
      geometry: { type: "Point", coordinates: [150000, 6580000] },
      properties: { byggnad_id: "", vaning: 1, laeq_24h_dba: 50 },
    },
    {
      geometry: { type: "Point", coordinates: [150010, 6580010] },
      properties: { byggnad_id: "VALID", vaning: 2, laeq_24h_dba: 58.5, lafmax_dba: 72.0 },
    },
  ];
  const rader = tolkaFasadBullerTabell(null, ogiltigaFeatures);
  assert.deepEqual(
    rader.map((r) => `${r.byggnad_id}:${r.vaning}`),
    ["VALID:2"],
  );

  // Även backendens tyst_sida.per_byggnad_vaning ska avvisa vaning <= 0 / icke-heltal / tom byggnad_id
  const backendRader = tolkaFasadBullerTabell(
    {
      tyst_sida: {
        antal_byggnad_vaningar: 3,
        antal_med_tyst_sida: 1,
        antal_klarar_2015_216: 1,
        per_byggnad_vaning: [
          {
            byggnad_id: "BAD_0",
            vaning: 0,
            antal_punkter: 2,
            laeq_min_dba: 50,
            laeq_max_dba: 55,
            lafmax_min_dba: 60,
            lafmax_max_dba: 65,
            har_tyst_sida: true,
            klarar_2015_216: true,
          },
          {
            byggnad_id: "",
            vaning: 1,
            antal_punkter: 2,
            laeq_min_dba: 50,
            laeq_max_dba: 55,
            lafmax_min_dba: 60,
            lafmax_max_dba: 65,
            har_tyst_sida: true,
            klarar_2015_216: true,
          },
          {
            byggnad_id: "OK_1",
            vaning: 1,
            antal_punkter: 2,
            laeq_min_dba: 50,
            laeq_max_dba: 58,
            lafmax_min_dba: 62,
            lafmax_max_dba: 68,
            har_tyst_sida: true,
            klarar_2015_216: true,
          },
        ],
        per_byggnad: [],
      },
    },
    [],
  );
  assert.deepEqual(
    backendRader.map((r) => `${r.byggnad_id}:${r.vaning}`),
    ["OK_1:1"],
  );
});

test("kopplaBullerPanel uppdaterar höjdförval på plats vid #ar-bl-hojd change och bevarar osparade fält vid sortering/filtrering", async () => {
  type MockEl = {
    id: string;
    dataset: Record<string, string>;
    attrs: Record<string, string>;
    value: string;
    checked: boolean;
    open: boolean;
    getAttribute(k: string): string | null;
    setAttribute(k: string, v: string): void;
    closest<T = MockEl>(sel: string): T | null;
  };

  const toCamel = (s: string): string => s.replace(/-([a-z])/g, (_, c: string) => c.toUpperCase());

  const skapaMockBehallare = () => {
    let htmlStr = "";
    let noder: MockEl[] = [];
    const lyssnare = new Map<string, Array<(e: unknown) => void>>();

    const parsaHtml = (html: string): MockEl[] => {
      const ut: MockEl[] = [];
      const tagRe = /<(input|button|details)\b([^>]*)>/gi;
      let m: RegExpExecArray | null;
      while ((m = tagRe.exec(html)) !== null) {
        const attrsStr = m[2] ?? "";
        const attrs: Record<string, string> = {};
        const dataset: Record<string, string> = {};
        const attrRe = /([a-zA-Z0-9_-]+)(?:="([^"]*)")?/g;
        let am: RegExpExecArray | null;
        while ((am = attrRe.exec(attrsStr)) !== null) {
          const k = am[1] ?? "";
          const v = am[2] ?? "";
          attrs[k] = v;
          if (k.startsWith("data-")) {
            dataset[toCamel(k.slice(5))] = v;
          }
        }
        const el: MockEl = {
          id: attrs.id ?? "",
          dataset,
          attrs,
          value: attrs.value ?? "",
          checked: "checked" in attrs,
          open: "open" in attrs,
          getAttribute: (k: string) => (k in attrs ? attrs[k]! : null),
          setAttribute: (k: string, v: string) => {
            attrs[k] = v;
          },
          closest: <T = MockEl>(sel: string): T | null => {
            const parts = sel.split(",").map((s) => s.trim());
            for (const p of parts) {
              if (p.startsWith("#") && el.id === p.slice(1)) return el as unknown as T;
              if (p.startsWith(".") && (attrs.class ?? "").split(/\s+/).includes(p.slice(1))) {
                return el as unknown as T;
              }
              const dm = /^\[data-([a-z0-9-]+)\]$/.exec(p);
              if (dm && toCamel(dm[1]!) in dataset) return el as unknown as T;
            }
            return null;
          },
        };
        ut.push(el);
      }
      return ut;
    };

    const matchar = (el: MockEl, sel: string): boolean => {
      if (sel.startsWith("#")) return el.id === sel.slice(1);
      if (sel.startsWith(".")) return (el.attrs.class ?? "").split(/\s+/).includes(sel.slice(1));
      const dm = /^\[data-([a-z0-9-]+)(?:="([^"]*)")?\]$/.exec(sel);
      if (dm) {
        const key = toCamel(dm[1]!);
        if (!(key in el.dataset)) return false;
        return dm[2] === undefined || el.dataset[key] === dm[2];
      }
      return false;
    };

    const behallare = {
      hidden: false,
      get innerHTML(): string {
        return htmlStr;
      },
      set innerHTML(v: string) {
        htmlStr = v;
        noder = parsaHtml(v);
      },
      querySelector<T = MockEl>(sel: string): T | null {
        return (noder.find((el) => matchar(el, sel)) ?? null) as unknown as T | null;
      },
      querySelectorAll<T = MockEl>(sel: string): T[] {
        return noder.filter((el) => matchar(el, sel)) as unknown as T[];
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
    return behallare;
  };

  const dom = skapaMockBehallare();
  const ac = new AbortController();
  const kontroller = kopplaBullerPanel(dom as unknown as HTMLElement, {
    projekt: "demo",
    hamtaScenario: () => null,
    hamtaLage: () => "nulage",
    hamtaUtbredning: () => ({ x_min: 150000, y_min: 6580000, x_max: 150200, y_max: 6580200 }),
    onBullerlagerAndrat: () => {},
    signal: ac.signal,
  });

  // 1. #ar-bl-hojd change får INTE ersätta DOM-noder (annars tappas klick på #ar-bl-kor)
  const korKnappFore = dom.querySelector("#ar-bl-kor")!;
  const hojdInput = dom.querySelector("#ar-bl-hojd")!;
  hojdInput.value = "8";
  dom.dispatch("change", hojdInput);

  assert.equal(dom.querySelector("#ar-bl-kor"), korKnappFore);
  assert.equal(dom.querySelector('[data-bl-hojd="8"]')?.getAttribute("aria-pressed"), "true");
  assert.equal(dom.querySelector('[data-bl-hojd="2"]')?.getAttribute("aria-pressed"), "false");

  // 2. Kör analys med mockad fetch så fasadtabellens [data-bl-sort] / [data-bl-vaning] renderas
  dom.querySelector("#ar-bl-adt")!.value = "6000";
  dom.querySelector("#ar-bl-e1")!.value = "150010";
  dom.querySelector("#ar-bl-n1")!.value = "6580010";
  dom.querySelector("#ar-bl-e2")!.value = "150110";
  dom.querySelector("#ar-bl-n2")!.value = "6580010";

  const mockSvar: BullerAnalysSvar = {
    format: "floden-buller-webb/v1",
    omrade_id: "demo",
    scenario: null,
    nord2000_konform: false,
    metodstatus: "skiss",
    rapport_sparrad: true,
    sammanfattning: {
      nord2000_konform: false,
      metodstatus: "skiss",
      rapport_sparrad: true,
      laeq_max_dba: 64.0,
      laeq_medel_dba: 55.0,
      andel_over_55_dba_pct: 35,
      andel_over_60_dba_pct: 10,
      antal_fasadpunkter: 2,
      fasad_laeq_max_dba: 63.0,
      fasad_laeq_medel_dba: 56.0,
      tyst_sida: {
        antal_byggnad_vaningar: 2,
        antal_med_tyst_sida: 1,
        antal_klarar_2015_216: 1,
        per_byggnad_vaning: [
          {
            byggnad_id: "H1",
            vaning: 1,
            antal_punkter: 2,
            laeq_min_dba: 51.0,
            laeq_max_dba: 61.0,
            lafmax_min_dba: 65.0,
            lafmax_max_dba: 74.0,
            har_tyst_sida: false,
            klarar_2015_216: false,
          },
          {
            byggnad_id: "H2",
            vaning: 2,
            antal_punkter: 2,
            laeq_min_dba: 48.0,
            laeq_max_dba: 58.0,
            lafmax_min_dba: 60.0,
            lafmax_max_dba: 69.0,
            har_tyst_sida: true,
            klarar_2015_216: true,
          },
        ],
        per_byggnad: [],
      },
      mottagarhojd_m: 8,
      raster_cell_m: 5,
      varningar: [],
    },
    fore: {
      nord2000_konform: false,
      metodstatus: "skiss",
      rapport_sparrad: true,
      laeq_max_dba: 64.0,
      laeq_medel_dba: 55.0,
      andel_over_55_dba_pct: 35,
      andel_over_60_dba_pct: 10,
      antal_fasadpunkter: 2,
      fasad_laeq_max_dba: 63.0,
      fasad_laeq_medel_dba: 56.0,
      mottagarhojd_m: 8,
      raster_cell_m: 5,
      varningar: [],
    },
    efter: null,
    jamforelse: null,
    fasad_buller: { type: "FeatureCollection", features: [] },
    lager: {},
    varningar: [],
  };

  const origFetch = globalThis.fetch;
  const hadDocument = "document" in globalThis;
  const origDocument = (globalThis as { document?: unknown }).document;
  if (!hadDocument) {
    (globalThis as { document?: { cookie: string } }).document = { cookie: "" };
  }
  globalThis.fetch = (async () =>
    ({
      ok: true,
      status: 200,
      json: async () => mockSvar,
      text: async () => JSON.stringify(mockSvar),
    }) as unknown as Response) as typeof fetch;
  try {
    dom.dispatch("click", dom.querySelector("#ar-bl-kor")!);
    for (let i = 0; i < 20 && kontroller.status().laddar; i += 1) {
      await new Promise((r) => setTimeout(r, 5));
    }
  } finally {
    globalThis.fetch = origFetch;
    if (!hadDocument) {
      delete (globalThis as { document?: unknown }).document;
    } else {
      (globalThis as { document?: unknown }).document = origDocument;
    }
  }

  assert.equal(kontroller.status().harSvar, true);

  // 3. Ändra #ar-bl-adt osparat -> klicka [data-bl-sort] och [data-bl-vaning] -> osparat värde behålls!
  dom.querySelector("#ar-bl-adt")!.value = "9500";
  dom.dispatch("click", dom.querySelector('[data-bl-sort="byggnad"]')!);
  assert.equal(dom.querySelector("#ar-bl-adt")?.value, "9\u202F500");

  dom.querySelector("#ar-bl-adt")!.value = "9750";
  dom.dispatch("click", dom.querySelector('[data-bl-vaning="2"]')!);
  assert.equal(dom.querySelector("#ar-bl-adt")?.value, "9\u202F750");
  assert.equal(dom.querySelector('[data-bl-vaning="2"]')?.getAttribute("aria-pressed"), "true");
});
