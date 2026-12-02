/*
 * Körs med `npm test`. Regressionstest för `kartsida3d.ts` (Spår 3):
 * - Säkerställer att byte från en 5-våningskörning med valt våningsfilter (`fasadVaning=5`)
 *   till en 2-våningskörning återställer `fasadVaning` till `null` och håller `renderedCount > 0`.
 * - Säkerställer även att `onFasadRedo` rensar ogiltigt `fasadVaning` om våningslistan krymper
 *   inom samma `korning_id`.
 */
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import { build } from "esbuild";
import { LagerLista } from "../karta/lager.ts";

const DIR = dirname(fileURLToPath(import.meta.url));
const SRC_DIR = resolve(DIR, "..");

interface FakeEl {
  tagName: string;
  className: string;
  id: string;
  hidden: boolean;
  textContent: string;
  innerHTML: string;
  clientHeight: number;
  style: Record<string, string>;
  attrs: Record<string, string>;
  children: FakeEl[];
  parent: FakeEl | null;
  listeners: Record<string, Array<(ev: unknown) => void>>;
  appendChild(ch: FakeEl): FakeEl;
  remove(): void;
  setAttribute(k: string, v: string): void;
  addEventListener(typ: string, fn: (ev: unknown) => void): void;
  dispatchEvent(typ: string, ev: unknown): void;
  querySelector(sel: string): FakeEl | null;
}

function skapaEl(tag: string): FakeEl {
  const el: FakeEl = {
    tagName: tag.toUpperCase(),
    className: "",
    id: "",
    hidden: false,
    textContent: "",
    innerHTML: "",
    clientHeight: 600,
    style: {},
    attrs: {},
    children: [],
    parent: null,
    listeners: {},
    appendChild(ch: FakeEl) {
      ch.parent = el;
      el.children.push(ch);
      return ch;
    },
    remove() {
      if (el.parent) {
        el.parent.children = el.parent.children.filter((c) => c !== el);
        el.parent = null;
      }
    },
    setAttribute(k: string, v: string) {
      el.attrs[k] = v;
    },
    addEventListener(typ: string, fn: (ev: unknown) => void) {
      (el.listeners[typ] ??= []).push(fn);
    },
    dispatchEvent(typ: string, ev: unknown) {
      for (const fn of el.listeners[typ] ?? []) fn(ev);
    },
    querySelector(sel: string): FakeEl | null {
      const cls = sel.startsWith(".") ? sel.slice(1) : null;
      for (const ch of el.children) {
        if (cls && ch.className.split(/\s+/).includes(cls)) return ch;
        const found = ch.querySelector(sel);
        if (found) return found;
      }
      return null;
    },
  };
  return el;
}

test("kartsida3d återställer ogiltigt fasadVaning vid körningsbyte och håller renderedCount > 0", async () => {
  const mockIndexKod = `
    import { filtreraFasadPunkter, hamtaVaningar } from "${resolve(DIR, "fasad-filter.ts").replace(/\\/g, "/")}";
    export function skapaVy3d() {
      const state = globalThis.__vy3dTestState;
      const hamtare = {
        async korning(kid) {
          return { doman: {}, fasad: { dagsljus: ["bas"] }, korning_id: kid };
        },
      };
      const info = { utbredning: { x_min: 100, y_min: 100, x_max: 200, y_max: 200 } };
      const skapa = () => {
        const vy = {
          onFel: null,
          onFasadRedo: null,
          onHover: null,
          fasadVaningar() {
            return hamtaVaningar(state.aktuellData().vaning);
          },
          satt(t) {
            state.tillstandHistorik.push(t);
            const d = state.aktuellData();
            const f = filtreraFasadPunkter(d.pos, d.vaning, d.vsc, t.fasadVaning ?? null);
            state.renderedCount = f.varden.length;
          },
          settPlan() {},
          avmontera() {},
          hamtaKamera() { return { mal: { e: 150, n: 150, z: 0 }, avstand: 200, azimut: 0, lutning: 52 }; },
          settKamera() {},
          markHojd() { return 0; },
        };
        state.vy = vy;
        return vy;
      };
      return Promise.resolve({ hamtare, info, skapa });
    }
  `;

  const res = await build({
    entryPoints: [resolve(SRC_DIR, "kartsida3d.ts")],
    bundle: true,
    write: false,
    format: "esm",
    platform: "neutral",
    mainFields: ["module", "main"],
    plugins: [
      {
        name: "mock-vy3d-index",
        setup(b) {
          b.onResolve({ filter: /^\.\/vy3d\/index$/ }, () => ({
            path: "mock-vy3d-index",
            namespace: "mock-vy3d",
          }));
          b.onLoad({ filter: /.*/, namespace: "mock-vy3d" }, () => ({
            contents: mockIndexKod,
            loader: "ts",
            resolveDir: SRC_DIR,
          }));
        },
      },
    ],
  });

  const code = res.outputFiles[0]!.text;
  const dataUrl = `data:text/javascript;base64,${Buffer.from(code, "utf8").toString("base64")}`;

  const mkData = (vaningar: number[]) => {
    const n = vaningar.length;
    const pos = new Float32Array(n * 3);
    const vsc = new Float32Array(n);
    const vaning = new Uint16Array(vaningar);
    for (let i = 0; i < n; i++) {
      pos[i * 3] = i;
      pos[i * 3 + 1] = vaningar[i]! * 3;
      pos[i * 3 + 2] = 0;
      vsc[i] = 25;
    }
    return { pos, vaning, vsc };
  };

  let aktivKorning = "k-5";
  let aktivData = mkData([1, 2, 3, 4, 5]);
  const testState = {
    vy: null as { onFasadRedo?: () => void } | null,
    tillstandHistorik: [] as Array<{ korning: string | null; fasadVaning: number | null }>,
    renderedCount: 0,
    aktuellData: () => aktivData,
  };

  const g = globalThis as unknown as Record<string, unknown>;
  const prevDoc = g.document;
  const prevWin = g.window;
  const prevState = g.__vy3dTestState;
  g.__vy3dTestState = testState;
  g.document = { createElement: (tag: string) => skapaEl(tag) };
  g.window = { setTimeout: () => 0 };

  try {
    const mod = (await import(dataUrl)) as {
      skapa3dVy: (ktx: unknown) => {
        montera: (yta: unknown) => { avmontera(): void; uppdatera(): void };
      };
    };

    const lager = new LagerLista("test", null);
    const ktx = {
      projekt: "test",
      lager,
      info: { id: "test", namn: "Test", beskrivning: "", geografi: "g@v1", kommun: "goteborg", byggnader: [] },
      dok: { ny: new Map(), hojd: new Map(), bort: new Set(), figurer: new Map() },
      vy: () => ({ korning_id: aktivKorning, fore_lager: "l1", efter_lager: null, skillnad_lager: null }),
      resultat: () => ({ korning_id: aktivKorning, lager: [{ id: "l1", scenario: "bas", typ: "bas", roll: "soltimmar" }] }),
      lage: () => "fore",
      svep: () => 0.5,
      arRitatResultat: () => true,
      kartvy: () => ({ e: 150, n: 150, mpp: 1, hojdPx: 600 }),
      settKartvy: () => {},
      avlasning: () => {},
      text: () => {},
      fel: () => {},
    };

    const yta = skapaEl("div");
    const ctrl = mod.skapa3dVy(ktx).montera(yta);
    await new Promise((r) => setTimeout(r, 20));

    // Välj våning 5 i 5-våningskörningen
    const fasadOverlay = yta.querySelector(".vy3d-fasad-kontroller");
    assert.ok(fasadOverlay);
    fasadOverlay.dispatchEvent("change", {
      target: {
        closest: () => ({ value: "5" }),
      },
    });
    await new Promise((r) => setTimeout(r, 20));
    assert.equal(testState.tillstandHistorik.at(-1)?.fasadVaning, 5);
    assert.equal(testState.renderedCount, 1);

    // 1. Byt till en 2-våningskörning (korning_id ändras) -> fasadVaning måste återställas till null
    aktivKorning = "k-2";
    aktivData = mkData([1, 2]);
    ctrl.uppdatera();
    await new Promise((r) => setTimeout(r, 20));
    testState.vy?.onFasadRedo?.();
    assert.equal(testState.tillstandHistorik.at(-1)?.korning, "k-2");
    assert.equal(testState.tillstandHistorik.at(-1)?.fasadVaning, null);
    assert.equal(testState.renderedCount, 2);
    assert.match(fasadOverlay.innerHTML, /<option value="" selected>Alla våningar<\/option>/);

    // 2. Välj våning 2 i k-2 och byt sedan underliggande fasadData till bara [1] utan att byta korning_id:
    //    onFasadRedo måste rensa stale fasadVaning=2 och återrendera med fasadVaning=null (renderedCount=1).
    fasadOverlay.dispatchEvent("change", {
      target: {
        closest: () => ({ value: "2" }),
      },
    });
    await new Promise((r) => setTimeout(r, 20));
    assert.equal(testState.tillstandHistorik.at(-1)?.fasadVaning, 2);
    assert.equal(testState.renderedCount, 1);

    aktivData = mkData([1]);
    testState.vy?.onFasadRedo?.();
    assert.equal(testState.tillstandHistorik.at(-1)?.fasadVaning, null);
    assert.equal(testState.renderedCount, 1);
    assert.match(fasadOverlay.innerHTML, /<option value="" selected>Alla våningar<\/option>/);

    ctrl.avmontera();
  } finally {
    g.document = prevDoc;
    g.window = prevWin;
    g.__vy3dTestState = prevState;
    void createRequire;
  }
});
