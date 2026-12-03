/*
 * Layout, uniform-packning, validering och GPU-körning för `luft_lbm_d3q19.wgsl`.
 * Skild från `.wgsl?raw`-importen så att Node-tester kan köra både layout och mock-enhet.
 */

import type { GpuBufferLike, GpuDeviceLike } from "./webgpuMotor.ts";

export const LUFT_BERAKNINGSPLATS_WEBGPU = "klient_webgpu_f32" as const;
const USAGE_MAP_READ = 0x0001;
const USAGE_COPY_SRC = 0x0004;
const USAGE_COPY_DST = 0x0008;
const USAGE_UNIFORM = 0x0040;
const USAGE_STORAGE = 0x0080;
const MAP_MODE_READ = 0x0001;

export interface LuftGpuIndata {
  nx: number;
  ny: number;
  nz: number;
  tau0: number;
  cs_smag2: number;
  cd_dx: number;
  n_ramp: number;
  n_medel: number;
  medel_intervall_steg: number;
  inflodesrand?: "jamvikt" | "extrapolation";
  utflodesrand?: "noll_gradient" | "tryck";
  fast: Uint32Array;
  lad: Float32Array;
  u_in: Float32Array;
  f_init?: Float32Array;
}

export interface LuftGpuResultat {
  ux_lat: Float32Array;
  uy_lat: Float32Array;
  uz_lat: Float32Array;
  nu_t_lat: Float32Array;
  k_res_lat: Float32Array;
  u_std_lat: Float32Array;
  n_prov: number;
  kortid_ms: number;
  gpu_buffrar_mb: number;
  berakningsplats: typeof LUFT_BERAKNINGSPLATS_WEBGPU;
}

export type LuftEntry = "kollidera" | "stromma" | "rand_x";

export const LUFT_BINDNINGAR: Record<LuftEntry, readonly number[]> = {
  kollidera: [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
  stromma: [0, 1, 3, 4, 10],
  rand_x: [0, 1, 4, 11],
};

export interface LuftParamsVal {
  nx: number;
  ny: number;
  nz: number;
  x_periodisk?: number;
  tau0: number;
  cs_smag2: number;
  cd_dx: number;
  samla: number;
  prov_nr: number;
  inflodesrand: number;
  utflodesrand: number;
  bruk_refl_tab?: number;
  bruk_vagg_koef?: number;
  u_in_offset?: number;
  g?: readonly [number, number, number];
}

export function packaLuftParams(v: LuftParamsVal): ArrayBuffer {
  const buf = new ArrayBuffer(80);
  const u32 = new Uint32Array(buf);
  const f32 = new Float32Array(buf);
  u32[0] = v.nx >>> 0;
  u32[1] = v.ny >>> 0;
  u32[2] = v.nz >>> 0;
  u32[3] = (v.x_periodisk ?? 0) >>> 0;
  f32[4] = v.tau0;
  f32[5] = v.cs_smag2;
  f32[6] = v.cd_dx;
  u32[7] = v.samla >>> 0;
  u32[8] = v.prov_nr >>> 0;
  u32[9] = v.inflodesrand >>> 0;
  u32[10] = v.utflodesrand >>> 0;
  u32[11] = (v.bruk_refl_tab ?? 0) >>> 0;
  u32[12] = (v.bruk_vagg_koef ?? 0) >>> 0;
  u32[13] = (v.u_in_offset ?? 0) >>> 0;
  const g = v.g ?? [0, 0, 0];
  f32[14] = g[0];
  f32[15] = g[1];
  f32[16] = g[2];
  u32[17] = 0;
  u32[18] = 0;
  u32[19] = 0;
  return buf;
}

export function kontrolleraLuftIndata(ind: LuftGpuIndata): void {
  if (ind.nx < 3 || ind.ny < 1 || ind.nz < 2) {
    throw new Error(`Rutnätet är för litet (${ind.nx}×${ind.ny}×${ind.nz}), min 3×1×2.`);
  }
  const nCell = ind.nx * ind.ny * ind.nz;
  if (ind.fast.length !== nCell) {
    throw new Error(`fast har längd ${ind.fast.length}, förväntade ${nCell}.`);
  }
  if (ind.lad.length !== nCell) {
    throw new Error(`lad har längd ${ind.lad.length}, förväntade ${nCell}.`);
  }
  if (ind.u_in.length !== ind.ny * ind.nz * 4) {
    throw new Error(`u_in har längd ${ind.u_in.length}, förväntade ${ind.ny * ind.nz * 4}.`);
  }
  if (ind.tau0 <= 0.5) {
    throw new Error(`tau0=${ind.tau0} måste vara > 0.5.`);
  }
  if (ind.n_medel <= 0 || ind.medel_intervall_steg <= 0) {
    throw new Error("n_medel och medel_intervall_steg måste vara > 0.");
  }
}

export async function medLuftFelkontroll<T>(
  device: GpuDeviceLike,
  arbete: () => Promise<T>,
): Promise<T> {
  device.pushErrorScope?.("validation");
  let resultat: T | undefined;
  let kastat: unknown = null;
  try {
    resultat = await arbete();
  } catch (e) {
    kastat = e;
  }
  const fel = device.popErrorScope ? await device.popErrorScope() : null;
  if (fel) throw new Error(`WebGPU-valideringsfel: ${fel.message ?? "okänt fel"}`);
  if (kastat !== null) throw kastat;
  return resultat as T;
}

export function byggLuftPipelines(
  device: GpuDeviceLike,
  shaderKod: string,
): Record<LuftEntry, { getBindGroupLayout(index: number): unknown }> {
  const modul = device.createShaderModule({ code: shaderKod });
  const pipe = (entryPoint: LuftEntry): { getBindGroupLayout(index: number): unknown } =>
    device.createComputePipeline({ layout: "auto", compute: { module: modul, entryPoint } });
  return {
    kollidera: pipe("kollidera"),
    stromma: pipe("stromma"),
    rand_x: pipe("rand_x"),
  };
}

export async function korLuftLbm(
  device: GpuDeviceLike,
  pipelines: Record<LuftEntry, { getBindGroupLayout(index: number): unknown }>,
  ind: LuftGpuIndata,
): Promise<LuftGpuResultat> {
  kontrolleraLuftIndata(ind);
  return medLuftFelkontroll(device, async () => {
    const t0 = performance.now();
    const { nx, ny, nz } = ind;
    const nCell = nx * ny * nz;
    const fBytes = 19 * nCell * 4;
    const vec4Bytes = nCell * 16;

    const buffrar: GpuBufferLike[] = [];
    let totalBytes = 0;
    const ny_ = (size: number, usage: number): GpuBufferLike => {
      const b = device.createBuffer({ size, usage });
      buffrar.push(b);
      totalBytes += size;
      return b;
    };

    const paramsBuf = ny_(80, USAGE_UNIFORM | USAGE_COPY_DST);
    const fastBuf = ny_(nCell * 4, USAGE_STORAGE | USAGE_COPY_DST);
    const ladBuf = ny_(nCell * 4, USAGE_STORAGE | USAGE_COPY_DST);
    const faBuf = ny_(fBytes, USAGE_STORAGE | USAGE_COPY_DST);
    const fbBuf = ny_(fBytes, USAGE_STORAGE | USAGE_COPY_DST);
    const uUtBuf = ny_(vec4Bytes, USAGE_STORAGE | USAGE_COPY_DST);
    const accUBuf = ny_(vec4Bytes, USAGE_STORAGE | USAGE_COPY_DST | USAGE_COPY_SRC);
    const accUu0Buf = ny_(vec4Bytes, USAGE_STORAGE | USAGE_COPY_DST | USAGE_COPY_SRC);
    const accUu1Buf = ny_(vec4Bytes, USAGE_STORAGE | USAGE_COPY_DST | USAGE_COPY_SRC);
    const vaggBuf = ny_(16, USAGE_STORAGE | USAGE_COPY_DST);
    const reflBuf = ny_(16, USAGE_STORAGE | USAGE_COPY_DST);
    const uInBuf = ny_(Math.max(16, ind.u_in.byteLength), USAGE_STORAGE | USAGE_COPY_DST);

    const accULas = ny_(vec4Bytes, USAGE_MAP_READ | USAGE_COPY_DST);
    const accUu0Las = ny_(vec4Bytes, USAGE_MAP_READ | USAGE_COPY_DST);
    const accUu1Las = ny_(vec4Bytes, USAGE_MAP_READ | USAGE_COPY_DST);

    const perKollidera: Record<number, GpuBufferLike> = {
      0: paramsBuf, 1: fastBuf, 2: ladBuf, 3: faBuf, 4: fbBuf, 5: uUtBuf,
      6: accUBuf, 7: accUu0Buf, 8: accUu1Buf, 9: vaggBuf,
    };
    const perStromma: Record<number, GpuBufferLike> = {
      0: paramsBuf, 1: fastBuf, 3: fbBuf, 4: faBuf, 10: reflBuf,
    };
    const perRandX: Record<number, GpuBufferLike> = {
      0: paramsBuf, 1: fastBuf, 4: faBuf, 11: uInBuf,
    };

    try {
      device.queue.writeBuffer(fastBuf, 0, ind.fast);
      device.queue.writeBuffer(ladBuf, 0, ind.lad);
      device.queue.writeBuffer(uInBuf, 0, ind.u_in);
      device.queue.writeBuffer(faBuf, 0, ind.f_init ?? new Float32Array(19 * nCell));
      device.queue.writeBuffer(accUBuf, 0, new Float32Array(nCell * 4));
      device.queue.writeBuffer(accUu0Buf, 0, new Float32Array(nCell * 4));
      device.queue.writeBuffer(accUu1Buf, 0, new Float32Array(nCell * 4));

      const bgFor = (entry: LuftEntry, map: Record<number, GpuBufferLike>): unknown =>
        device.createBindGroup({
          layout: pipelines[entry].getBindGroupLayout(0),
          entries: LUFT_BINDNINGAR[entry].map((binding) => ({
            binding,
            resource: { buffer: map[binding] as GpuBufferLike },
          })),
        });
      const bgKoll = bgFor("kollidera", perKollidera);
      const bgStrom = bgFor("stromma", perStromma);
      const bgRand = bgFor("rand_x", perRandX);

      const wgX = Math.ceil(nx / 4);
      const wgY = Math.ceil(ny / 4);
      const wgZ = Math.ceil(nz / 4);
      const wgRy = Math.ceil(ny / 8);
      const wgRz = Math.ceil(nz / 8);

      const inflId = ind.inflodesrand === "jamvikt" ? 0 : 1;
      const utflId = ind.utflodesrand === "noll_gradient" ? 0 : 1;
      const totalSteg = ind.n_ramp + ind.n_medel;
      let nProv = 0;

      const kPass = (samla: number, provNr: number, antal: number): void => {
        device.queue.writeBuffer(
          paramsBuf,
          0,
          new Uint8Array(
            packaLuftParams({
              nx,
              ny,
              nz,
              tau0: ind.tau0,
              cs_smag2: ind.cs_smag2,
              cd_dx: ind.cd_dx,
              samla,
              prov_nr: provNr,
              inflodesrand: inflId,
              utflodesrand: utflId,
            }),
          ),
        );
        const enc = device.createCommandEncoder();
        const pass = enc.beginComputePass();
        for (let k = 0; k < antal; k += 1) {
          pass.setPipeline(pipelines.kollidera);
          pass.setBindGroup(0, bgKoll);
          pass.dispatchWorkgroups(wgX, wgY, wgZ);

          pass.setPipeline(pipelines.stromma);
          pass.setBindGroup(0, bgStrom);
          pass.dispatchWorkgroups(wgX, wgY, wgZ);

          pass.setPipeline(pipelines.rand_x);
          pass.setBindGroup(0, bgRand);
          pass.dispatchWorkgroups(1, wgRy, wgRz);
        }
        pass.end();
        device.queue.submit([enc.finish()]);
      };

      if (ind.n_ramp > 0) {
        kPass(0, 0, ind.n_ramp);
      }
      for (let n = ind.n_ramp; n < totalSteg; n += 1) {
        const samla = (n - ind.n_ramp) % ind.medel_intervall_steg === 0 ? 1 : 0;
        if (samla) nProv += 1;
        kPass(samla, nProv, 1);
      }

      const enc = device.createCommandEncoder();
      enc.copyBufferToBuffer(accUBuf, 0, accULas, 0, vec4Bytes);
      enc.copyBufferToBuffer(accUu0Buf, 0, accUu0Las, 0, vec4Bytes);
      enc.copyBufferToBuffer(accUu1Buf, 0, accUu1Las, 0, vec4Bytes);
      device.queue.submit([enc.finish()]);

      await Promise.all([
        accULas.mapAsync(MAP_MODE_READ),
        accUu0Las.mapAsync(MAP_MODE_READ),
        accUu1Las.mapAsync(MAP_MODE_READ),
      ]);
      const accU = new Float32Array(accULas.getMappedRange().slice(0));
      const accUu0 = new Float32Array(accUu0Las.getMappedRange().slice(0));
      const accUu1 = new Float32Array(accUu1Las.getMappedRange().slice(0));
      accULas.unmap();
      accUu0Las.unmap();
      accUu1Las.unmap();

      const ux_lat = new Float32Array(nCell);
      const uy_lat = new Float32Array(nCell);
      const uz_lat = new Float32Array(nCell);
      const nu_t_lat = new Float32Array(nCell);
      const k_res_lat = new Float32Array(nCell);
      const u_std_lat = new Float32Array(nCell);
      const invProv = nProv > 0 ? 1.0 / nProv : 0.0;
      for (let i = 0; i < nCell; i += 1) {
        const b = 4 * i;
        ux_lat[i] = accU[b] ?? 0;
        uy_lat[i] = accU[b + 1] ?? 0;
        uz_lat[i] = accU[b + 2] ?? 0;
        nu_t_lat[i] = accU[b + 3] ?? 0;
        const vSum = Math.max(0, (accUu0[b] ?? 0) + (accUu0[b + 1] ?? 0) + (accUu0[b + 2] ?? 0));
        k_res_lat[i] = 0.5 * vSum * invProv;
        u_std_lat[i] = Math.sqrt(Math.max(0, accUu1[b + 3] ?? 0) * invProv);
      }

      return {
        ux_lat,
        uy_lat,
        uz_lat,
        nu_t_lat,
        k_res_lat,
        u_std_lat,
        n_prov: nProv,
        kortid_ms: performance.now() - t0,
        gpu_buffrar_mb: totalBytes / (1024 * 1024),
        berakningsplats: LUFT_BERAKNINGSPLATS_WEBGPU,
      };
    } finally {
      for (const b of buffrar) b.destroy();
    }
  });
}
