/*
 * Körs med `npm test`. Vind räknad i webbläsaren (KL3/v1): jobbformat, uniformer, GPU-loopens
 * anrop mot en låtsasenhet och flödet för en plan. Att kärnan räknar rätt prövas på servern
 * (`tests/luft/test_klientfalt.py`, samma WGSL-fil) och i `tools/prov_luft_webgpu.mjs`.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  FLAGGA_FORSTA,
  FLAGGA_KOEF,
  FLAGGA_SKRIV_U,
  LUFT_FALTFORMAT,
  LUFT_JOBBPROTOKOLL,
  UNIFORM_STEG_BYTE,
  korLuftJobb,
  luftMinne,
  luftVindText,
  packaLuftFalt,
  packaSats,
  packaStegParams,
  raknaVindfalt,
  tolkaLuftJobb,
} from "./luftKlient.ts";
import type { LuftBuffert, LuftEnhet, LuftJobb, LuftPlan } from "./luftKlient.ts";

const WGSL = readFileSync(new URL("./shaders/luft_lbm_d3q19.wgsl", import.meta.url), "utf-8");
const NYCKEL = "ab".repeat(32);
const SHA = "cd".repeat(32);

function jobbBytes(andra: Record<string, unknown> = {}, medKoef = false): ArrayBuffer {
  const [nx, ny, nz] = [4, 3, 2];
  const n = nx * ny * nz;
  const tab = new Uint32Array(n * 4).fill(0x3fffffff);
  tab[3] = 0x80000000; // cell 0 är fast
  const uIn = new Float32Array(ny * nz * 4);
  for (let i = 0; i < ny * nz; i += 1) uIn[4 * i] = 0.02;
  const sektioner = [{ namn: "tab", typ: "u32", antal: tab.length }];
  const delar: ArrayBufferView[] = [tab];
  if (medKoef) {
    sektioner.push({ namn: "cell_koef", typ: "f32", antal: n * 4 });
    delar.push(new Float32Array(n * 4).fill(0.5));
  }
  sektioner.push({ namn: "u_in", typ: "f32", antal: uIn.length });
  delar.push(uIn);
  const huvud = {
    protokoll: LUFT_JOBBPROTOKOLL, nyckel: NYCKEL, shader_sha256: SHA, nx, ny, nz,
    tau0: 0.5001, cs_smag2: 0.0256, cd_dx: 0.8, n_ramp: 5, n_medel: 7, medel_intervall_steg: 2,
    kontroll_intervall_steg: 4, inflodesrand: 1, utflodesrand: 1, bruk_vagg_koef: medKoef,
    start_profil: true, mach_max: 0.3, n_prov: 4, sektioner, ...andra,
  };
  let h = new TextEncoder().encode(JSON.stringify(huvud));
  const fyll = (4 - (h.length % 4)) % 4;
  if (fyll) h = new Uint8Array([...h, ...new Array<number>(fyll).fill(0x20)]);
  const ut = new Uint8Array(8 + h.length + delar.reduce((s, d) => s + d.byteLength, 0));
  ut.set(new TextEncoder().encode("FLKJ"), 0);
  new DataView(ut.buffer).setUint32(4, h.length, true);
  ut.set(h, 8);
  let pos = 8 + h.length;
  for (const d of delar) {
    ut.set(new Uint8Array(d.buffer, d.byteOffset, d.byteLength), pos);
    pos += d.byteLength;
  }
  return ut.buffer;
}

interface Logg {
  dispatch: Array<{ pipeline: string; grupp: unknown; offset: number }>;
  submit: number;
  forstord: number;
  skapade: number;
  lager: Array<Array<{ binding: number; typ: string; dyn: boolean }>>;
  params: Uint8Array[];
}

/** Låtsasenhet: bokför anropen; `uUt` avgör vad kontrollen läser (standard nollor). */
function lasEnhet(uUt?: (n: number) => Float32Array): { enhet: LuftEnhet; logg: Logg } {
  const logg: Logg = { dispatch: [], submit: 0, forstord: 0, skapade: 0, lager: [], params: [] };
  let lasning = 0;
  const buffert = (size: number): LuftBuffert & { size: number; data: Uint8Array | null } => ({
    size,
    data: null,
    mapAsync: async () => undefined,
    getMappedRange() {
      lasning += 1;
      const f = uUt && this.data === null ? uUt(size / 4) : new Float32Array(size / 4);
      return f.buffer.slice(0) as ArrayBuffer;
    },
    unmap: () => undefined,
    destroy: () => {
      logg.forstord += 1;
    },
  });
  const enhet: LuftEnhet = {
    createShaderModule: () => ({}),
    createBindGroupLayout: (d) => {
      logg.lager.push(d.entries.map((e) => ({ binding: e.binding, typ: e.buffer.type, dyn: Boolean(e.buffer.hasDynamicOffset) })));
      return { lager: logg.lager.length - 1 };
    },
    createPipelineLayout: (d) => d,
    createComputePipeline: (d) => ({ namn: d.compute.entryPoint }),
    createBuffer: (d) => {
      logg.skapade += 1;
      return buffert(d.size);
    },
    createBindGroup: (d) => ({ kalla: d.entries.find((e) => e.binding === 3)?.resource.buffer ?? null }),
    createCommandEncoder: () => {
      let pipeline = "";
      let grupp: unknown = null;
      let offset = 0;
      return {
        beginComputePass: () => ({
          setPipeline: (p) => {
            pipeline = (p as { namn: string }).namn;
          },
          setBindGroup: (_i, bg, dyn) => {
            grupp = bg;
            offset = dyn?.[0] ?? -1;
          },
          dispatchWorkgroups: () => {
            logg.dispatch.push({ pipeline, grupp, offset });
          },
          end: () => undefined,
        }),
        copyBufferToBuffer: () => undefined,
        finish: () => ({}),
      };
    },
    queue: {
      writeBuffer: (_b, _o, data) => {
        if (data instanceof Uint8Array && data.byteLength % UNIFORM_STEG_BYTE === 0) logg.params.push(data.slice());
      },
      submit: () => {
        logg.submit += 1;
      },
      onSubmittedWorkDone: async () => undefined,
    },
    destroy: () => undefined,
  };
  void lasning;
  return { enhet, logg };
}

test("tolkaLuftJobb läser serverns ram och avvisar det som inte stämmer", () => {
  const jobb = tolkaLuftJobb(jobbBytes());
  assert.equal(jobb.nyckel, NYCKEL);
  assert.deepEqual([jobb.nx, jobb.ny, jobb.nz, jobb.n_ramp, jobb.n_medel, jobb.n_prov], [4, 3, 2, 5, 7, 4]);
  assert.equal(jobb.tab.length, 24 * 4);
  assert.equal(jobb.tab[3], 0x80000000);
  assert.equal(jobb.cell_koef, null);
  assert.ok(Math.abs((jobb.u_in[0] ?? 0) - 0.02) < 1e-7);
  assert.equal(tolkaLuftJobb(jobbBytes({}, true)).cell_koef?.length, 24 * 4);

  assert.throws(() => tolkaLuftJobb(jobbBytes({ protokoll: "annat" })), /okänt protokoll/);
  assert.throws(() => tolkaLuftJobb(jobbBytes({ start_profil: false })), /starttillstånd/);
  assert.throws(() => tolkaLuftJobb(jobbBytes({ tau0: 0.5 })), /tau0/);
  assert.throws(() => tolkaLuftJobb(jobbBytes({ nx: 5 })), /fel storlek/);
  assert.throws(() => tolkaLuftJobb(jobbBytes().slice(0, -8)), /avkortat/);
  assert.throws(() => tolkaLuftJobb(new Uint8Array([1, 2, 3, 4, 0, 0, 0, 0]).buffer), /okänt format/);
});

test("uniformerna följer WGSL-strukturen och satsen flaggar första och sista steget", () => {
  const jobb = tolkaLuftJobb(jobbBytes({}, true));
  const buf = packaStegParams(jobb, 1, 3, FLAGGA_SKRIV_U);
  const u32 = new Uint32Array(buf);
  const f32 = new Float32Array(buf);
  assert.equal(buf.byteLength, 80);
  assert.deepEqual([...u32.slice(0, 4)], [4, 3, 2, 0]);
  assert.ok(Math.abs((f32[4] ?? 0) - 0.5001) < 1e-6 && Math.abs((f32[6] ?? 0) - 0.8) < 1e-6);
  assert.deepEqual([u32[7], u32[8], u32[9], u32[10], u32[11], u32[12], u32[13]], [1, 3, 1, 1, 0, 1, 0]);
  assert.equal(u32[17], FLAGGA_SKRIV_U | FLAGGA_KOEF);
  // Fältens ordning i WGSL: flaggor ligger på plats 17 (efter g_x, g_y, g_z).
  const falt = [...(/struct LbmParams \{([^}]*)\}/.exec(WGSL)?.[1] ?? "").matchAll(/(\w+)\s*:/g)].map((m) => m[1]);
  assert.equal(falt[17], "flaggor");
  assert.equal(falt[13], "u_in_offset");
  assert.equal(falt.length, 20);

  // Steg 0–3: första steget flaggas, sista skriver u_ut, inga prov under upprampningen (5 steg).
  const s0 = packaSats(jobb, 0, 4, 0);
  const ord = (d: Uint8Array, i: number, plats: number): number =>
    new Uint32Array(d.buffer, i * UNIFORM_STEG_BYTE, 20)[plats] ?? -1;
  assert.equal(s0.data.byteLength, 4 * UNIFORM_STEG_BYTE);
  assert.deepEqual([0, 1, 2, 3].map((i) => ord(s0.data, i, 17) & 3), [FLAGGA_FORSTA, 0, 0, FLAGGA_SKRIV_U]);
  assert.equal(s0.prov, 0);
  // Steg 4–7: prov tas i steg 5 och 7 (vartannat från n_ramp = 5) med löpande provnummer.
  const s1 = packaSats(jobb, 4, 4, 0);
  assert.deepEqual([0, 1, 2, 3].map((i) => ord(s1.data, i, 7)), [0, 1, 0, 1]);
  assert.deepEqual([1, 3].map((i) => ord(s1.data, i, 8)), [1, 2]);
  assert.equal(s1.prov, 2);
});

test("WGSL-kärnan har de bindningar drivaren binder", () => {
  const dekl = new Map(
    [...WGSL.matchAll(/@binding\((\d+)\)\s+var<(\w+)(?:,\s*(\w+))?>\s+(\w+)/g)].map((m) => [
      Number(m[1]),
      m[2] === "uniform" ? "uniform" : m[3] === "read" ? "read-only-storage" : "storage",
    ]),
  );
  const { enhet, logg } = lasEnhet();
  return korLuftJobb(enhet, WGSL, tolkaLuftJobb(jobbBytes())).then(() => {
    const [steg, init] = logg.lager;
    assert.deepEqual(steg?.map((e) => e.binding), [0, 3, 4, 5, 6, 11, 12, 13, 14]);
    assert.deepEqual(init?.map((e) => e.binding), [0, 4, 11, 12]);
    for (const e of [...(steg ?? []), ...(init ?? [])]) {
      assert.equal(dekl.get(e.binding), e.typ, `bindning ${e.binding}`);
      assert.equal(e.dyn, e.binding === 0);
    }
    // Högst åtta lagringsbuffertar per steg: WebGPU:s förvalda gräns.
    assert.equal(steg?.filter((e) => e.typ !== "uniform").length, 8);
    for (const ep of ["steg", "initiera"]) assert.ok(WGSL.includes(`fn ${ep}(`));
  });
});

test("korLuftJobb kör alla steg i satser, växlar fält och städar", async () => {
  const jobb = tolkaLuftJobb(jobbBytes());
  const { enhet, logg } = lasEnhet();
  const framsteg: number[] = [];
  let klocka = 0;
  const falt = await korLuftJobb(enhet, WGSL, jobb, {
    framsteg: (f) => framsteg.push(f.steg),
    nu: () => (klocka += 100),
  });
  const steg = logg.dispatch.filter((d) => d.pipeline === "steg");
  assert.equal(logg.dispatch.filter((d) => d.pipeline === "initiera").length, 1);
  assert.equal(steg.length, 12);
  assert.deepEqual(framsteg, [4, 8, 12]);
  // Uniform-offset löper inom satsen och källfältet växlar varje steg.
  assert.deepEqual(steg.slice(0, 5).map((d) => d.offset), [0, 256, 512, 768, 0]);
  for (let i = 1; i < steg.length; i += 1) assert.notEqual(steg[i]?.grupp, steg[i - 1]?.grupp);
  assert.equal(falt.n_prov, 4);
  assert.equal(falt.medel.length, 24 * 4);
  assert.equal(falt.var_summa.length, 24);
  assert.ok(falt.mlups > 0 && falt.tid_s > 0);
  assert.equal(logg.forstord, logg.skapade);
});

test("korLuftJobb stoppar vid divergens, för högt Machtal och avbrott, och städar ändå", async () => {
  const jobb = tolkaLuftJobb(jobbBytes());
  const nan = lasEnhet((n) => new Float32Array(n).fill(Number.NaN));
  await assert.rejects(korLuftJobb(nan.enhet, WGSL, jobb, { kontrollMs: 0 }), /divergerat/);
  assert.equal(nan.logg.forstord, nan.logg.skapade);
  const snabb = lasEnhet((n) => new Float32Array(n).fill(0.2));
  await assert.rejects(korLuftJobb(snabb.enhet, WGSL, jobb, { kontrollMs: 0 }), /instabil/);
  const avbr = lasEnhet();
  await assert.rejects(korLuftJobb(avbr.enhet, WGSL, jobb, { avbruten: () => true }), /Avbruten/);
  assert.equal(avbr.logg.dispatch.filter((d) => d.pipeline === "steg").length, 0);
  const felEnhet = lasEnhet();
  let pop = 0;
  felEnhet.enhet.pushErrorScope = () => undefined;
  felEnhet.enhet.popErrorScope = async () => ((pop += 1) === 2 ? { message: "trasig shader" } : null);
  await assert.rejects(korLuftJobb(felEnhet.enhet, WGSL, jobb), /WebGPU-valideringsfel: trasig shader/);
});

test("packaLuftFalt skriver ramen servern läser", () => {
  const n = 24;
  const falt = {
    medel: new Float32Array(n * 4).fill(1), var_summa: new Float32Array(n).fill(2),
    uh_var_summa: new Float32Array(n).fill(3), n_prov: 4, max_mach: 0.05, tau_min: 0.5001, tid_s: 1.5, mlups: 10,
  };
  const ut = packaLuftFalt({ nyckel: NYCKEL, shader_sha256: SHA }, falt, { vendor: "test" });
  assert.equal(new TextDecoder().decode(ut.subarray(0, 4)), "FLKF");
  const hl = new DataView(ut.buffer).getUint32(4, true);
  assert.equal(hl % 4, 0);
  const huvud = JSON.parse(new TextDecoder().decode(ut.subarray(8, 8 + hl))) as Record<string, unknown>;
  assert.equal(huvud.format, LUFT_FALTFORMAT);
  assert.deepEqual([huvud.nyckel, huvud.shader_sha256, huvud.n_prov], [NYCKEL, SHA, 4]);
  assert.equal(ut.length, 8 + hl + n * 24);
  const data = new Float32Array(ut.buffer.slice(8 + hl));
  assert.deepEqual([data[0], data[n * 4], data[n * 5]], [1, 2, 3]);
});

test("raknaVindfalt räknar bara det som återstår och kräver samma kärna som servern", async () => {
  const jobbPost = { nyckel: NYCKEL, riktning_grad: 90, nx: 4, ny: 3, nz: 2, celler: 24, steg: 12, klar: false };
  const plan: LuftPlan = {
    shader_sha256: SHA,
    jobb: [{ ...jobbPost, nyckel: "0".repeat(64), klar: true }, jobbPost],
    antal: 2,
    aterstar: 1,
  };
  const hamtade: string[] = [];
  const uppladdat: Array<{ nyckel: string; byte: number }> = [];
  const texter: string[] = [];
  let enheter = 0;
  let forstorda = 0;
  const beroenden = {
    shaderKod: WGSL,
    shaderSha256: SHA,
    skapaEnhet: async (storst: number) => {
      enheter += 1;
      assert.equal(storst, luftMinne(jobbPost).storst);
      const { enhet } = lasEnhet();
      enhet.destroy = () => {
        forstorda += 1;
      };
      return { enhet, gpu: { vendor: "test" } };
    },
    hamtaJobb: async (nyckel: string) => {
      hamtade.push(nyckel);
      return jobbBytes();
    },
    laddaUpp: async (nyckel: string, data: Uint8Array) => {
      uppladdat.push({ nyckel, byte: data.length });
    },
  };
  const utfall = await raknaVindfalt(beroenden, plan, { framsteg: (f) => texter.push(luftVindText(f)) });
  assert.deepEqual(hamtade, [NYCKEL]);
  assert.equal(uppladdat.length, 1);
  assert.equal(utfall.raknade, 1);
  assert.equal(utfall.celluppdateringar, 24 * 12);
  assert.deepEqual([enheter, forstorda], [1, 1]);
  assert.match(texter[0] ?? "", /hämtar vindriktning 1 av 1 \(90°\)/);
  assert.ok(texter.some((t) => /100 %/.test(t)));
  assert.match(texter.at(-1) ?? "", /sparar/);

  // Allt klart: ingen enhet skapas.
  const klar = await raknaVindfalt(beroenden, { ...plan, jobb: [{ ...jobbPost, klar: true }], aterstar: 0 });
  assert.deepEqual([klar.raknade, enheter], [0, 1]);
  // Annan version av kärnan: stopp innan något räknas.
  await assert.rejects(raknaVindfalt({ ...beroenden, shaderSha256: "ee".repeat(32) }, plan), /Ladda om sidan/);
  // Jobbet som kom stämmer inte med planen.
  await assert.rejects(
    raknaVindfalt(beroenden, { ...plan, jobb: [{ ...jobbPost, nyckel: "11".repeat(32) }] }),
    /stämmer inte med planen/,
  );
  assert.equal(forstorda, 2);
});

test("luftMinne räknar de stora buffertarna", () => {
  const m = luftMinne({ nx: 100, ny: 100, nz: 100 });
  assert.equal(m.storst, 19 * 1e6 * 4);
  assert.equal(m.totalt, 2 * 19 * 1e6 * 4 + 6 * 1e6 * 16);
  const _typ: LuftJobb | null = null;
  assert.equal(_typ, null);
});
