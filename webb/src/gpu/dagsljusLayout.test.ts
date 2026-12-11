import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import {
  ARBETSGRUPP_X,
  ARBETSGRUPP_Y,
  BINDNINGAR,
  PARAMS_BYTE,
  STANDARD_MAX_STEG_PER_PASS,
  dagsljusReferens,
  enhetensMaxBuffert,
  hogstaHojd,
  horisontLutningReferens,
  korDagsljusPaEnhet,
  normaliseraFonster,
  packaDagsljusParams,
  planeraPass,
  riktningsbuffert,
  solbuffert,
  stralarPerCell,
  tanHojd,
} from "./dagsljusLayout.ts";
import type { DagsljusGpuIndata, EnhetsTillstand } from "./dagsljusLayout.ts";
import type { GpuBufferLike, GpuDeviceLike } from "./gpuGemensam.ts";

const WGSL = readFileSync(new URL("./shaders/dagsljus_horisont.wgsl", import.meta.url), "utf-8").replace(
  /\/\/.*$/gm,
  "",
);

/** Litet fält med hörn i alla väderstreck (där diagonala strålar träffar cellhörn). */
function falt(): DagsljusGpuIndata {
  const nx = 34;
  const ny = 30;
  const z = new Float32Array(nx * ny);
  const satt = (r0: number, r1: number, c0: number, c1: number, h: number): void => {
    for (let r = r0; r < r1; r += 1) for (let c = c0; c < c1; c += 1) z[r * nx + c] = h;
  };
  satt(5, 12, 4, 20, 12);
  satt(18, 26, 22, 30, 20);
  satt(14, 17, 8, 11, 6);
  const grad = Math.PI / 180;
  const sol = [
    [-5, 60], [3, 75], [9, 98], [17, 131], [26, 180], [33, 221], [18, 255], [8, 281], [-2, 300],
  ].map(([h, a]) => ({ hojd_rad: (h as number) * grad, azimut_rad: (a as number) * grad }));
  return { nx, ny, cell_m: 1, rmax_celler: 14, n_riktningar: 16, steg_h: 0.5, z_m: z, solbanor: sol };
}

test("skuggaren binder 0–5, använder alla och anropar ingen trigonometrisk funktion", () => {
  const namn = [...WGSL.matchAll(/@binding\((\d+)\)\s+var(?:<[^>]*>)?\s+(\w+)/g)].map(
    (m) => [Number(m[1]), m[2] as string] as const,
  );
  assert.deepEqual(namn.map(([b]) => b), [...BINDNINGAR]);
  const entry = WGSL.slice(WGSL.indexOf("fn berakna_svf_och_soltimmar("));
  const hjalp = WGSL.slice(WGSL.indexOf("fn horisont_lutning("), WGSL.indexOf("@compute"));
  for (const [, n] of namn) assert.match(entry + hjalp, new RegExp(`\\b${n}\\b`), `${n} används inte`);
  // Riktningarna ska komma från processorn: grafikkortets sin/cos avgjorde annars hörnträffarna.
  assert.doesNotMatch(WGSL, /\b(sin|cos|tan|atan|atan2|asin|acos)\s*\(/);
});

test("Params är 48 byte i skuggarens ordning (4 u32, 4 f32, 4 u32)", () => {
  const struct = /struct Params \{([\s\S]*?)\};/.exec(WGSL);
  assert.ok(struct);
  const typer = [...(struct[1] as string).matchAll(/(\w+):\s*(u32|f32)/g)].map((m) => [m[1], m[2]]);
  assert.deepEqual(
    typer.map(([n]) => n),
    ["nx", "ny", "n_riktningar", "n_solsteg", "cell_m", "rmax_celler", "steg_h", "z_max", "rad_start", "rad_antal", "_pad0", "_pad1"],
  );
  assert.deepEqual(typer.map(([, t]) => t), [...Array(4).fill("u32"), ...Array(4).fill("f32"), ...Array(4).fill("u32")]);
  const ind = falt();
  const buf = packaDagsljusParams(ind, 20, 16, 8);
  assert.equal(buf.byteLength, PARAMS_BYTE);
  const u = new Uint32Array(buf);
  const f = new Float32Array(buf);
  assert.deepEqual([...u.slice(0, 4)], [34, 30, 16, 9]);
  assert.deepEqual([f[4], f[5], f[6], f[7]], [1, 14, 0.5, 20]);
  assert.deepEqual([u[8], u[9]], [16, 8]);
  assert.ok(/struct SolPunkt \{\s*hojd_rad: f32,\s*ex: f32,[^}]*ey: f32,[^}]*tan_hojd: f32,/.test(WGSL));
});

test("riktningarna räknas i f64: diagonalerna har exakt |ex| = |ey| i f32, axlarna exakt 0", () => {
  const r = riktningsbuffert(64);
  for (const k of [8, 24, 40, 56]) assert.equal(Math.abs(r[2 * k] as number), Math.abs(r[2 * k + 1] as number));
  for (const k of [0, 16, 32, 48]) {
    const ex = r[2 * k] as number;
    const ey = r[2 * k + 1] as number;
    assert.ok(ex === 0 || ey === 0, `riktning ${k}: (${ex}, ${ey})`);
  }
  for (let k = 0; k < 64; k += 1) {
    const phi = (2 * Math.PI * k) / 64;
    assert.ok(Math.abs((r[2 * k] as number) - Math.sin(phi)) < 1e-7);
    assert.ok(Math.abs((r[2 * k + 1] as number) + Math.cos(phi)) < 1e-7);
  }
  const s = solbuffert([{ hojd_rad: 0.3, azimut_rad: Math.PI / 2 }]);
  assert.deepEqual([s[0], s[1], s[2]], [Math.fround(0.3), 1, 0]);
  assert.equal(s[3], Math.fround(Math.tan(0.3)));
  assert.equal(tanHojd(Math.PI / 2), 1e30);
});

test("planeraPass täcker varje rad en gång, i multiplar av arbetsgruppens höjd, inom arbetsbudgeten", () => {
  assert.match(WGSL, new RegExp(`@workgroup_size\\(${ARBETSGRUPP_X}, ${ARBETSGRUPP_Y}, 1\\)`));
  for (const [nx, ny, stralar, rmax] of [
    [300, 300, 136, 120],
    [1874, 1874, 154, 686],
    [34, 30, 25, 14],
  ] as const) {
    const pass = planeraPass(nx, ny, stralar, rmax);
    let nasta = 0;
    for (const [start, antal] of pass) {
      assert.equal(start, nasta);
      assert.ok(antal >= 1);
      nasta += antal;
    }
    assert.equal(nasta, ny);
    const rader = (pass[0] as [number, number])[1];
    if (pass.length > 1) {
      assert.ok(rader < ARBETSGRUPP_Y || rader % ARBETSGRUPP_Y === 0);
      assert.ok(rader === 1 || nx * stralar * (2 * rmax + 4) * rader <= STANDARD_MAX_STEG_PER_PASS);
    }
  }
  // Verklig storlek (1 874 × 1 874, Stockholms förval) blir många korta pass, inte ett långt.
  assert.ok(planeraPass(1874, 1874, 154, 686).length > 100);
});

test("referensen: fri plan ger SVF 1 och alla solpositioner över horisonten", () => {
  const ind = { ...falt(), z_m: new Float32Array(34 * 30) };
  const r = dagsljusReferens(ind, [0, 100, 1019]);
  for (const v of r.svf) assert.equal(v, 1);
  const uppe = ind.solbanor.filter((s) => s.hojd_rad > 0).length;
  for (const v of r.soltimmar_h) assert.equal(v, uppe * ind.steg_h);
});

test("referensen: en vägg rakt österut ger lutningen H / (t · cell), och tidig avbrytning ändrar inget", () => {
  const nx = 20;
  const z = new Float32Array(nx * nx);
  for (let r = 0; r < nx; r += 1) z[r * nx + 15] = 10; // vägg i kolumn 15
  // Från (10, 5) österut: väggen nås vid t = 9,5 celler.
  const m = horisontLutningReferens(z, nx, nx, 2, 50, 10, 10, 5, 1, 0);
  assert.ok(Math.abs(m - 10 / (9.5 * 2)) < 1e-12);
  const ind = falt();
  for (let idx = 0; idx < ind.nx * ind.ny; idx += 7) {
    const r0 = Math.floor(idx / ind.nx);
    const c0 = idx % ind.nx;
    for (const k of [0, 2, 5, 9, 13]) {
      const phi = (2 * Math.PI * k) / 16;
      const args = [ind.z_m, ind.nx, ind.ny, 1, 14] as const;
      const med = horisontLutningReferens(...args, 20, r0, c0, Math.sin(phi), -Math.cos(phi));
      const utan = horisontLutningReferens(...args, 1e9, r0, c0, Math.sin(phi), -Math.cos(phi));
      assert.equal(med, utan);
    }
  }
});

// ------------------------------------------------------------------ låtsasenhet som kör skuggaren

interface Buf extends GpuBufferLike {
  data: Uint8Array;
  forstord: boolean;
}

/** En enhet som "kör" skuggaren med referensen, rad för rad enligt passets Params. */
function lasasEnhet(opts: { limits?: Record<string, number>; minnesfel?: boolean } = {}) {
  const skapade: Buf[] = [];
  const params: Array<[number, number]> = [];
  let bunden: Buf[] = [];
  let senasteParams = new Uint8Array(PARAMS_BYTE);
  const scope: string[] = [];
  const device: GpuDeviceLike = {
    limits: opts.limits,
    createShaderModule: () => ({}),
    createComputePipeline: () => ({ getBindGroupLayout: () => ({}) }),
    createBuffer: ({ size }) => {
      const b: Buf = {
        data: new Uint8Array(size),
        forstord: false,
        mapAsync: async () => undefined,
        getMappedRange: () => b.data.buffer as ArrayBuffer,
        unmap: () => undefined,
        destroy: () => {
          b.forstord = true;
        },
      };
      skapade.push(b);
      return b;
    },
    createBindGroup: ({ entries }) => {
      bunden = entries.map((e) => e.resource.buffer as Buf);
      return {};
    },
    createCommandEncoder: () => ({
      beginComputePass: () => ({
        setPipeline: () => undefined,
        setBindGroup: () => undefined,
        dispatchWorkgroups: () => {
          const u = new Uint32Array(senasteParams.buffer.slice(0));
          const f = new Float32Array(senasteParams.buffer.slice(0));
          const [nx, ny, nr, ns] = [u[0], u[1], u[2], u[3]] as number[];
          const [cell, rmax, stegH, zMax] = [f[4], f[5], f[6], f[7]] as number[];
          const [start, antal, c0Raw, c1Raw] = [u[8], u[9], u[10], u[11]] as number[];
          const c0 = c0Raw ?? 0;
          const c1 = (c1Raw ?? 0) === 0 ? (nx as number) : Math.min(c1Raw as number, nx as number);
          params.push([start as number, antal as number]);
          const z = new Float32Array((bunden[1] as Buf).data.buffer);
          const sol = new Float32Array((bunden[2] as Buf).data.buffer);
          const svf = new Float32Array((bunden[3] as Buf).data.buffer);
          const tim = new Float32Array((bunden[4] as Buf).data.buffer);
          const rikt = new Float32Array((bunden[5] as Buf).data.buffer);
          for (let r = start as number; r < Math.min(ny as number, (start as number) + (antal as number)); r += 1) {
            for (let c = c0; c < c1; c += 1) {
              const idx = r * (nx as number) + c;
              const z0 = z[idx] as number;
              if (!Number.isFinite(z0)) {
                svf[idx] = Number.NaN;
                tim[idx] = Number.NaN;
                continue;
              }
              let s = 0;
              for (let k = 0; k < (nr as number); k += 1) {
                const m = horisontLutningReferens(z, nx as number, ny as number, cell as number, rmax as number, zMax as number, r, c, rikt[2 * k] as number, rikt[2 * k + 1] as number);
                s += 1 / (1 + m * m);
              }
              svf[idx] = s / (nr as number);
              let n = 0;
              for (let i = 0; i < (ns as number); i += 1) {
                if ((sol[4 * i] as number) <= 0) continue;
                const m = horisontLutningReferens(z, nx as number, ny as number, cell as number, rmax as number, zMax as number, r, c, sol[4 * i + 1] as number, sol[4 * i + 2] as number);
                if ((sol[4 * i + 3] as number) > m) n += 1;
              }
              tim[idx] = n * (stegH as number);
            }
          }
        },
        end: () => undefined,
      }),
      copyBufferToBuffer: (src, _so, dst, _do, size) => {
        (dst as Buf).data.set((src as Buf).data.subarray(0, size));
      },
      finish: () => ({}),
    }),
    queue: {
      writeBuffer: (b, off, d) => {
        const bytes = new Uint8Array(d.buffer, d.byteOffset, d.byteLength);
        (b as Buf).data.set(bytes, off);
        if ((b as Buf).data.byteLength === PARAMS_BYTE) senasteParams = new Uint8Array((b as Buf).data);
      },
      submit: () => undefined,
      onSubmittedWorkDone: async () => undefined,
    },
    destroy: () => undefined,
    pushErrorScope: (f) => {
      scope.push(f);
    },
    popErrorScope: async () => {
      const f = scope.pop();
      return f === "out-of-memory" && opts.minnesfel ? { message: "slut" } : null;
    },
  };
  return { device, skapade, params, scope };
}

const PIPE = { getBindGroupLayout: () => ({}) };

test("körning i pass mot låtsasenheten ger samma fält som referensen och frigör allt", async () => {
  const ind = falt();
  const { device, skapade, params, scope } = lasasEnhet();
  const t: EnhetsTillstand = { forlorad: null };
  // Liten budget: tvingar fram flera pass, så att radförskjutningen prövas.
  const res = await korDagsljusPaEnhet(device, PIPE, ind, t, { maxStegPerPass: 34 * stralarPerCell(ind) * 32 * 8 });
  assert.ok(res.antal_pass > 1);
  assert.equal(params.length, res.antal_pass);
  assert.deepEqual(params.map(([s]) => s), params.map((_, i) => i * (params[0] as [number, number])[1]));
  assert.equal(res.berakningsplats, "klient_webgpu_f32");
  const alla = Array.from({ length: ind.nx * ind.ny }, (_, i) => i);
  const ref = dagsljusReferens(ind, alla);
  for (const i of alla) {
    assert.ok(Math.abs((res.svf[i] as number) - (ref.svf[i] as number)) < 1e-6, `svf cell ${i}`);
    assert.equal(res.soltimmar_h[i], ref.soltimmar_h[i]);
  }
  assert.ok(Math.min(...res.svf) < 0.9 && Math.min(...res.soltimmar_h) < Math.max(...res.soltimmar_h));
  assert.ok(skapade.length === 8 && skapade.every((b) => b.forstord));
  assert.equal(scope.length, 0);
});

test("fält som inte ryms i enhetens gräns avvisas innan något skapas", async () => {
  const { device, skapade } = lasasEnhet({ limits: { maxStorageBufferBindingSize: 1000, maxBufferSize: 1e9 } });
  await assert.rejects(korDagsljusPaEnhet(device, PIPE, falt(), { forlorad: null }), /ryms inte/);
  assert.equal(skapade.length, 0);
});

test("förlorad enhet, tidsgräns och slut på grafikminne ger svenska fel och frigör buffertarna", async () => {
  const ind = falt();
  const a = lasasEnhet();
  await assert.rejects(korDagsljusPaEnhet(a.device, PIPE, ind, { forlorad: "drivrutinen återställdes" }), /förlorades \(drivrutinen/);

  const b = lasasEnhet();
  const t: EnhetsTillstand = { forlorad: null };
  b.device.queue.onSubmittedWorkDone = async () => {
    t.forlorad = "för lång körning";
  };
  await assert.rejects(korDagsljusPaEnhet(b.device, PIPE, ind, t), /förlorades/);
  assert.ok(b.skapade.every((x) => x.forstord));

  // Avvisat onSubmittedWorkDone innan device.lost lösts: svenskt fel, inte webbläsarens text rakt av.
  const b2 = lasasEnhet();
  b2.device.queue.onSubmittedWorkDone = async () => {
    throw new Error("Device was lost");
  };
  await assert.rejects(korDagsljusPaEnhet(b2.device, PIPE, ind, { forlorad: null }), /Grafikkortet förlorades \(Device was lost\)/);
  assert.ok(b2.skapade.every((x) => x.forstord));

  const c = lasasEnhet();
  await assert.rejects(
    korDagsljusPaEnhet(c.device, PIPE, ind, { forlorad: null }, { maxStegPerPass: 1, tidsgransMs: -1 }),
    /Tidsgränsen .* överskreds efter 1 av \d+ pass/,
  );
  assert.ok(c.skapade.every((x) => x.forstord));

  const d = lasasEnhet({ minnesfel: true });
  await assert.rejects(korDagsljusPaEnhet(d.device, PIPE, ind, { forlorad: null }), /minne räckte inte/);
  assert.ok(d.skapade.every((x) => x.forstord));
});

test("fönsteroptimering (fonster) beräknar exakt fönster och färre arbetsgrupper", async () => {
  const ind = falt();
  const fonster = [8, 20, 6, 24] as const;
  const norm = normaliseraFonster(ind.nx, ind.ny, fonster);
  assert.deepEqual(norm, [...fonster]);

  // Planeringen begränsar rader och kolumner till fönstret.
  const stralar = stralarPerCell(ind);
  const fullPass = planeraPass(ind.nx, ind.ny, stralar, ind.rmax_celler);
  const fonsterPass = planeraPass(ind.nx, ind.ny, stralar, ind.rmax_celler, STANDARD_MAX_STEG_PER_PASS, fonster);
  assert.equal(fonsterPass[0]?.[0], fonster[0]);
  assert.equal(fonsterPass.reduce((s, [, antal]) => s + antal, 0), fonster[1] - fonster[0]);
  const fullWg = fullPass.reduce((s, [, antal]) => s + Math.ceil(ind.nx / ARBETSGRUPP_X) * Math.ceil(antal / ARBETSGRUPP_Y), 0);
  const kolAntal = fonster[3] - fonster[2];
  const fonsterWg = fonsterPass.reduce((s, [, antal]) => s + Math.ceil(kolAntal / ARBETSGRUPP_X) * Math.ceil(antal / ARBETSGRUPP_Y), 0);
  assert.ok(fonsterWg < fullWg, `fönster bör ge färre arbetsgrupper (${fonsterWg} < ${fullWg})`);

  // Skuggarens fönster-skydd i WGSL läser _pad0/_pad1 och hoppar över celler utanför fönstret.
  assert.match(WGSL, /params\._pad0/);
  assert.match(WGSL, /params\._pad1/);
  assert.match(WGSL, /c0|c_sl/);

  const { device } = lasasEnhet();
  const fullRes = await korDagsljusPaEnhet(device, PIPE, ind, { forlorad: null });
  const winRes = await korDagsljusPaEnhet(device, PIPE, ind, { forlorad: null }, { fonster });
  assert.deepEqual(winRes.fonster, [...fonster]);

  for (let r = 0; r < ind.ny; r += 1) {
    for (let c = 0; c < ind.nx; c += 1) {
      const i = r * ind.nx + c;
      const inuti = r >= fonster[0] && r < fonster[1] && c >= fonster[2] && c < fonster[3];
      if (inuti) {
        assert.ok(Math.abs((winRes.svf[i] as number) - (fullRes.svf[i] as number)) < 1e-6);
        assert.equal(winRes.soltimmar_h[i], fullRes.soltimmar_h[i]);
      } else {
        assert.equal(winRes.svf[i], 0);
        assert.equal(winRes.soltimmar_h[i], 0);
      }
    }
  }
});

test("NaN-skydd hoppar över icke-ändliga celler utan att förgifta grannar eller hogstaHojd", async () => {
  const ind = falt();
  const z = new Float32Array(ind.z_m);
  const nanIdx = 15 * ind.nx + 15;
  const infIdx = 15 * ind.nx + 16;
  z[nanIdx] = Number.NaN;
  z[infIdx] = Number.POSITIVE_INFINITY;
  const medNan: DagsljusGpuIndata = { ...ind, z_m: z };

  assert.equal(hogstaHojd(medNan.z_m), 20);
  assert.match(WGSL, /z0 != z0/);
  assert.match(WGSL, /0x7fc00000u/);

  const { device } = lasasEnhet();
  const res = await korDagsljusPaEnhet(device, PIPE, medNan, { forlorad: null });
  assert.ok(Number.isNaN(res.svf[nanIdx] as number));
  assert.ok(Number.isNaN(res.soltimmar_h[nanIdx] as number));
  assert.ok(Number.isNaN(res.svf[infIdx] as number));
  assert.ok(Number.isNaN(res.soltimmar_h[infIdx] as number));

  // Granncell förblir ändlig och rimlig.
  const granne = 15 * ind.nx + 14;
  assert.ok(Number.isFinite(res.svf[granne] as number));
  assert.ok(Number.isFinite(res.soltimmar_h[granne] as number));

  const ref = dagsljusReferens(medNan, [nanIdx, infIdx, granne]);
  assert.ok(Number.isNaN(ref.svf[0] as number));
  assert.ok(Number.isNaN(ref.svf[1] as number));
  assert.ok(Math.abs((ref.svf[2] as number) - (res.svf[granne] as number)) < 1e-6);

  // Buffertgränsen exponeras via enhetensMaxBuffert.
  assert.equal(enhetensMaxBuffert({ limits: { maxStorageBufferBindingSize: 64_000_000, maxBufferSize: 128_000_000 } }), 64_000_000);
});
