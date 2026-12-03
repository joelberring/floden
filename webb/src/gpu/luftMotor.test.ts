import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import {
  LUFT_BERAKNINGSPLATS_WEBGPU,
  LUFT_BINDNINGAR,
  byggLuftPipelines,
  kontrolleraLuftIndata,
  korLuftLbm,
  packaLuftParams,
} from "./luftLayout.ts";
import type { LuftGpuIndata } from "./luftLayout.ts";
import type { GpuBufferLike, GpuDeviceLike } from "./webgpuMotor.ts";

const WGSL = readFileSync(new URL("./shaders/luft_lbm_d3q19.wgsl", import.meta.url), "utf-8").replace(
  /\/\/.*$/gm,
  "",
);

test("packaLuftParams skriver exakt 80 byte i rätt WGSL-ordning", () => {
  const buf = packaLuftParams({
    nx: 16,
    ny: 8,
    nz: 6,
    tau0: 0.55,
    cs_smag2: 0.0256,
    cd_dx: 0.4,
    samla: 1,
    prov_nr: 3,
    inflodesrand: 1,
    utflodesrand: 1,
  });
  assert.equal(buf.byteLength, 80);
  const u32 = new Uint32Array(buf);
  const f32 = new Float32Array(buf);
  assert.deepEqual([...u32.slice(0, 4)], [16, 8, 6, 0]);
  assert.ok(Math.abs((f32[4] ?? 0) - 0.55) < 1e-6);
  assert.ok(Math.abs((f32[5] ?? 0) - 0.0256) < 1e-6);
  assert.ok(Math.abs((f32[6] ?? 0) - 0.4) < 1e-6);
  assert.equal(u32[7], 1);
  assert.equal(u32[8], 3);
  assert.equal(u32[9], 1);
  assert.equal(u32[10], 1);
});

test("luft_lbm_d3q19.wgsl innehåller nödvändiga entry points, konstanter och matchande bindningar", () => {
  for (const ep of ["kollidera", "stromma", "rand_x", "steg_pull_kollidera"]) {
    assert.ok(WGSL.includes(`fn ${ep}(`), `saknar entry point ${ep}`);
  }
  assert.ok(WGSL.includes("SPEGEL_Z"));
  const deklarationer = [...WGSL.matchAll(/@binding\((\d+)\)\s+var(?:<[^>]*>)?\s+(\w+)/g)].map(
    (m) => ({
      binding: Number(m[1]),
      namn: m[2] as string,
    }),
  );
  assert.equal(deklarationer.length, 12);
});

test("kontrolleraLuftIndata avvisar ogiltiga dimensioner och längder", () => {
  const ok: LuftGpuIndata = {
    nx: 4,
    ny: 4,
    nz: 4,
    tau0: 0.55,
    cs_smag2: 0.0256,
    cd_dx: 0.0,
    n_ramp: 2,
    n_medel: 4,
    medel_intervall_steg: 2,
    fast: new Uint32Array(64),
    lad: new Float32Array(64),
    u_in: new Float32Array(4 * 4 * 4),
  };
  kontrolleraLuftIndata(ok);
  assert.throws(() => kontrolleraLuftIndata({ ...ok, nx: 2 }), /min 3/);
  assert.throws(() => kontrolleraLuftIndata({ ...ok, tau0: 0.5 }), /tau0/);
  assert.throws(() => kontrolleraLuftIndata({ ...ok, fast: new Uint32Array(10) }), /fast/);
});

test("korLuftLbm kör med mock-device, märker klient_webgpu_f32 och städar alla buffrar", async () => {
  let skapade = 0;
  let forstorda = 0;
  let dispatches = 0;
  const mockDevice: GpuDeviceLike = {
    createShaderModule: () => ({}),
    createComputePipeline: () => ({ getBindGroupLayout: () => ({}) }),
    createBuffer: ({ size }) => {
      skapade += 1;
      const ab = new ArrayBuffer(size);
      const buf: GpuBufferLike = {
        mapAsync: async () => {},
        getMappedRange: () => ab,
        unmap: () => {},
        destroy: () => {
          forstorda += 1;
        },
      };
      return buf;
    },
    createBindGroup: () => ({}),
    createCommandEncoder: () => ({
      beginComputePass: () => ({
        setPipeline: () => {},
        setBindGroup: () => {},
        dispatchWorkgroups: () => {
          dispatches += 1;
        },
        end: () => {},
      }),
      copyBufferToBuffer: () => {},
      finish: () => ({}),
    }),
    queue: {
      writeBuffer: () => {},
      submit: () => {},
    },
    destroy: () => {},
  };

  const pipelines = byggLuftPipelines(mockDevice, WGSL);
  const res = await korLuftLbm(mockDevice, pipelines, {
    nx: 4,
    ny: 4,
    nz: 4,
    tau0: 0.55,
    cs_smag2: 0.0256,
    cd_dx: 0.0,
    n_ramp: 2,
    n_medel: 4,
    medel_intervall_steg: 2,
    fast: new Uint32Array(64),
    lad: new Float32Array(64),
    u_in: new Float32Array(4 * 4 * 4),
  });
  assert.equal(res.berakningsplats, LUFT_BERAKNINGSPLATS_WEBGPU);
  assert.equal(res.n_prov, 2);
  assert.equal(res.ux_lat.length, 64);
  assert.equal(skapade, forstorda);
  assert.ok(dispatches >= 3 * 6);
  assert.deepEqual(Object.keys(LUFT_BINDNINGAR), ["kollidera", "stromma", "rand_x"]);
});
