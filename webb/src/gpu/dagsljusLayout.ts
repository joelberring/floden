/*
 * Rena delar av dagsljusmotorn (`dagsljus_horisont.wgsl`): typer, uniformpackning, riktningar,
 * uppdelning i pass, körningen mot en enhet och en referens på processorn. Utan WGSL-importen,
 * så att allt går att testa med `node --test`. Se `webgpuMotor.ts` och `docs/SNABBSKISS-PLAN.md`.
 *
 * Riktningar: skuggaren räknar ingen `sin`/`cos`. Riktningsvektorerna (för SVF och för varje
 * solposition) räknas här i f64, som serverns `dagsljus.horisont._komponenter`, och skickas som
 * buffertar. Annars avgör grafikkortets `sin`/`cos` (WGSL lovar bara absolut fel 2^-11) om en
 * diagonal stråle går genom ett cellhörn eller bredvid det, vilket gav SVF-felet 0,0126 i provet
 * 2026-11-23 (`bench/webgpu_svf/kanslighet.py`).
 *
 * Pass: fältet räknas i block av rader, ett inskickat kommando per block, så att en körning i
 * verklig storlek inte blir ett enda långt beräkningspass som webbläsaren eller drivrutinen
 * avbryter. Mellan passen kontrolleras tidsgränsen och om enheten förlorats.
 */
import {
  BERAKNINGSPLATS_WEBGPU,
  MAP_MODE_READ,
  USAGE_COPY_DST,
  USAGE_COPY_SRC,
  USAGE_MAP_READ,
  USAGE_STORAGE,
  USAGE_UNIFORM,
  medFelkontroll,
} from "./gpuGemensam.ts";
import type { GpuBufferLike, GpuDeviceLike } from "./gpuGemensam.ts";

export interface SolPunktGpu {
  hojd_rad: number;
  azimut_rad: number;
}

export interface DagsljusGpuIndata {
  nx: number;
  ny: number;
  cell_m: number;
  rmax_celler: number;
  n_riktningar: number;
  steg_h: number;
  z_m: Float32Array;
  solbanor: readonly SolPunktGpu[];
}

export interface DagsljusGpuResultat {
  svf: Float32Array;
  soltimmar_h: Float32Array;
  kortid_ms: number;
  /** Antal beräkningspass (block av rader) som körningen delades i. */
  antal_pass: number;
  /** Summan av buffertarna som skapades (beräknad, inte uppmätt VRAM). */
  gpu_buffrar_mb: number;
  berakningsplats: typeof BERAKNINGSPLATS_WEBGPU;
  fonster: DagsljusFonster;
}

export type DagsljusFonster = readonly [number, number, number, number];

export interface DagsljusKorAlternativ {
  /** Högsta antal strålsteg per pass (övre gräns, utan tidig avbrytning). */
  maxStegPerPass?: number;
  /** Körningen avbryts mellan två pass när den tagit längre tid än så här. */
  tidsgransMs?: number;
  /** Resultatfönster `[r0, r1, c0, c1]` i mosaiken (resten är horisontomgivning, default `[0, ny, 0, nx]`). */
  fonster?: DagsljusFonster;
}

/** Övre gräns för strålsteg i ett pass (utan tidig avbrytning, som i praktiken tar bort en stor del).
 * Skattning: några tiotal ms på Joels Mac, tiondels sekunder på integrerad grafik. Inte mätt på grafikkort. */
export const STANDARD_MAX_STEG_PER_PASS = 2e9;
export const STANDARD_TIDSGRANS_MS = 180_000;
/** WebGPU:s förvalda gränser, som gäller när enheten begärs utan `requiredLimits`. */
export const FORVALD_MAX_BINDNING_BYTE = 134_217_728;
export const FORVALD_MAX_BUFFERT_BYTE = 268_435_456;
/** Som `_AXEL_NOLL` i `src/dagsljus/horisont.py`. */
export const AXEL_NOLL_F64 = 1e-12;
export const PARAMS_BYTE = 48;
/** Arbetsgruppens storlek, som `@workgroup_size` i skuggaren. Låg höjd: passen är få rader höga. */
export const ARBETSGRUPP_X = 16;
export const ARBETSGRUPP_Y = 4;
export const BINDNINGAR = [0, 1, 2, 3, 4, 5] as const;

/** Riktningsvektor (ex, ey) i (kolumn, rad)-led för azimuten `phi` (0 = norr, medurs), i f64. */
export function riktningsvektor(phi_rad: number): [number, number] {
  let ex = Math.sin(phi_rad);
  let ey = -Math.cos(phi_rad);
  if (Math.abs(ex) < AXEL_NOLL_F64) ex = 0;
  if (Math.abs(ey) < AXEL_NOLL_F64) ey = 0;
  return [ex, ey];
}

/** K jämnt fördelade riktningar (phi_k = 2 pi k / K, som `riktningar_rad`) som f32-par. */
export function riktningsbuffert(antal: number): Float32Array {
  const ut = new Float32Array(Math.max(2, 2 * antal));
  for (let k = 0; k < antal; k += 1) {
    const [ex, ey] = riktningsvektor((2 * Math.PI * k) / antal);
    ut[2 * k] = ex;
    ut[2 * k + 1] = ey;
  }
  return ut;
}

/** tan(solhöjden) för skuggaren; solen i zenit (eller över) ger ett stort tal. */
export function tanHojd(hojd_rad: number): number {
  return hojd_rad >= Math.PI / 2 ? 1e30 : Math.tan(hojd_rad);
}

/** Solbanan som `struct SolPunkt { hojd_rad, ex, ey, tan_hojd }` (16 byte per position). */
export function solbuffert(solbanor: readonly SolPunktGpu[]): Float32Array {
  const ut = new Float32Array(Math.max(4, 4 * solbanor.length));
  solbanor.forEach((sp, i) => {
    const [ex, ey] = riktningsvektor(sp.azimut_rad);
    ut[4 * i] = sp.hojd_rad;
    ut[4 * i + 1] = ex;
    ut[4 * i + 2] = ey;
    ut[4 * i + 3] = tanHojd(sp.hojd_rad);
  });
  return ut;
}

/** Högsta höjden i fältet (för skuggarens tidiga avbrytning). Hoppar över icke-ändliga celler (NaN/Inf). */
export function hogstaHojd(z: Float32Array): number {
  let m = Number.NEGATIVE_INFINITY;
  for (let i = 0; i < z.length; i += 1) {
    const v = z[i] as number;
    if (Number.isFinite(v) && v > m) m = v;
  }
  if (!Number.isFinite(m)) throw new Error("Höjdfältet saknar ändliga värden.");
  return m;
}

/** Validerar och normaliserar resultatfönster `[r0, r1, c0, c1]` (default `[0, ny, 0, nx]`). */
export function normaliseraFonster(
  nx: number,
  ny: number,
  fonster?: DagsljusFonster,
): [number, number, number, number] {
  if (!fonster) return [0, ny, 0, nx];
  const [r0, r1, c0, c1] = fonster;
  if (
    !Number.isInteger(r0) ||
    !Number.isInteger(r1) ||
    !Number.isInteger(c0) ||
    !Number.isInteger(c1) ||
    r0 < 0 ||
    c0 < 0 ||
    r1 > ny ||
    c1 > nx ||
    r0 >= r1 ||
    c0 >= c1
  ) {
    throw new Error(`Ogiltigt fönster [${r0}, ${r1}, ${c0}, ${c1}] för rutnät ${ny}×${nx}.`);
  }
  return [r0, r1, c0, c1];
}

/** Den 48 byte stora uniform-bufferten som matchar `struct Params` i `dagsljus_horisont.wgsl`. */
export function packaDagsljusParams(
  indata: DagsljusGpuIndata,
  z_max: number,
  rad_start = 0,
  rad_antal = indata.ny,
  fonster?: DagsljusFonster,
): ArrayBuffer {
  const [, , c0, c1] = normaliseraFonster(indata.nx, indata.ny, fonster);
  const buf = new ArrayBuffer(PARAMS_BYTE);
  const u32 = new Uint32Array(buf);
  const f32 = new Float32Array(buf);
  u32[0] = indata.nx >>> 0;
  u32[1] = indata.ny >>> 0;
  u32[2] = indata.n_riktningar >>> 0;
  u32[3] = indata.solbanor.length >>> 0;
  f32[4] = indata.cell_m;
  f32[5] = indata.rmax_celler;
  f32[6] = indata.steg_h;
  f32[7] = z_max;
  u32[8] = rad_start >>> 0;
  u32[9] = rad_antal >>> 0;
  u32[10] = c0 >>> 0;
  u32[11] = c1 >>> 0;
  return buf;
}

/** Strålar per cell: alla SVF-riktningar och solpositionerna över horisonten. */
export function stralarPerCell(indata: DagsljusGpuIndata): number {
  return indata.n_riktningar + indata.solbanor.filter((s) => s.hojd_rad > 0).length;
}

/** Block av rader `[rad_start, rad_antal]` inom `fonster` så att inget pass överstiger `maxSteg` strålsteg.
 * Radantalet är en multipel av arbetsgruppens höjd när det går, så att inga trådar står tomma. */
export function planeraPass(
  nx: number,
  ny: number,
  stralar: number,
  rmax_celler: number,
  maxSteg = STANDARD_MAX_STEG_PER_PASS,
  fonster?: DagsljusFonster,
): Array<[number, number]> {
  const [r0, r1, c0, c1] = normaliseraFonster(nx, ny, fonster);
  const kolAntal = c1 - c0;
  const stegPerRad = kolAntal * Math.max(1, stralar) * (2 * rmax_celler + 4);
  let rader = Math.max(1, Math.floor(maxSteg / stegPerRad));
  if (rader >= ARBETSGRUPP_Y) rader -= rader % ARBETSGRUPP_Y;
  const ut: Array<[number, number]> = [];
  for (let r = r0; r < r1; r += rader) ut.push([r, Math.min(rader, r1 - r)]);
  return ut;
}

/** Största buffert som enheten tar: minsta av bindnings- och buffertgränsen (förval om okänt). */
export function enhetensMaxBuffert(device: Pick<GpuDeviceLike, "limits">): number {
  const tal = (n: string, f: number): number => {
    const v = device.limits?.[n];
    return typeof v === "number" && v > 0 ? v : f;
  };
  return Math.min(
    tal("maxStorageBufferBindingSize", FORVALD_MAX_BINDNING_BYTE),
    tal("maxBufferSize", FORVALD_MAX_BUFFERT_BYTE),
  );
}

export function kontrolleraDagsljusIndata(indata: DagsljusGpuIndata): void {
  const n = indata.nx * indata.ny;
  if (!(indata.nx >= 1 && indata.ny >= 1)) throw new Error("Fältet måste ha minst en cell.");
  if (indata.z_m.length !== n) throw new Error(`z_m har längd ${indata.z_m.length}, förväntade ${n}.`);
  if (!(indata.n_riktningar >= 4)) throw new Error("Minst fyra riktningar krävs.");
  if (!(indata.rmax_celler > 0 && indata.cell_m > 0)) throw new Error("rmax_celler och cell_m måste vara > 0.");
}

/** Det motorn håller reda på mellan körningar: om enheten förlorats, och varför. */
export interface EnhetsTillstand {
  forlorad: string | null;
}

/**
 * Kör SVF och soltimmar på enheten i pass. Kastar svenska fel för: fält som inte ryms, förlorad
 * enhet, tidsgräns, valideringsfel och slut på grafikminne. Alla buffertar frigörs alltid.
 */
export async function korDagsljusPaEnhet(
  device: GpuDeviceLike,
  pipeline: { getBindGroupLayout(index: number): unknown },
  indata: DagsljusGpuIndata,
  tillstand: EnhetsTillstand,
  alt: DagsljusKorAlternativ = {},
): Promise<DagsljusGpuResultat> {
  kontrolleraDagsljusIndata(indata);
  if (tillstand.forlorad !== null) throw forloradFel(tillstand);
  const nCeller = indata.nx * indata.ny;
  const faltBytes = Math.max(4, nCeller * 4);
  const maxBuffert = enhetensMaxBuffert(device);
  if (faltBytes > maxBuffert) {
    throw new Error(
      `Fältet (${nCeller} celler, ${mb(faltBytes)} MB per buffert) ryms inte i grafikkortets gräns ` +
        `(${mb(maxBuffert)} MB). Räkna på servern eller minska området.`,
    );
  }
  return medFelkontroll(device, () => korPass(device, pipeline, indata, tillstand, alt, faltBytes), true);
}

function mb(bytes: number): string {
  return (bytes / (1024 * 1024)).toFixed(1).replace(".", ",");
}

function forloradFel(t: EnhetsTillstand): Error {
  return new Error(
    `Grafikkortet förlorades (${t.forlorad ?? "okänd orsak"}). Ladda om sidan; resultatet räknas annars på servern.`,
  );
}

async function korPass(
  device: GpuDeviceLike,
  pipeline: { getBindGroupLayout(index: number): unknown },
  indata: DagsljusGpuIndata,
  tillstand: EnhetsTillstand,
  alt: DagsljusKorAlternativ,
  faltBytes: number,
): Promise<DagsljusGpuResultat> {
  const t0 = performance.now();
  const tidsgrans = alt.tidsgransMs ?? STANDARD_TIDSGRANS_MS;
  const fonster = normaliseraFonster(indata.nx, indata.ny, alt.fonster);
  const kolAntal = fonster[3] - fonster[2];
  const zMax = hogstaHojd(indata.z_m);
  const rikt = riktningsbuffert(indata.n_riktningar);
  const sol = solbuffert(indata.solbanor);
  const pass = planeraPass(
    indata.nx,
    indata.ny,
    stralarPerCell(indata),
    indata.rmax_celler,
    alt.maxStegPerPass ?? STANDARD_MAX_STEG_PER_PASS,
    fonster,
  );
  const skapade: GpuBufferLike[] = [];
  const buffert = (size: number, usage: number): GpuBufferLike => {
    const b = device.createBuffer({ size, usage });
    skapade.push(b);
    return b;
  };
  try {
    const paramsBuf = buffert(PARAMS_BYTE, USAGE_UNIFORM | USAGE_COPY_DST);
    const zBuf = buffert(faltBytes, USAGE_STORAGE | USAGE_COPY_DST);
    const solBuf = buffert(sol.byteLength, USAGE_STORAGE | USAGE_COPY_DST);
    const riktBuf = buffert(rikt.byteLength, USAGE_STORAGE | USAGE_COPY_DST);
    const svfBuf = buffert(faltBytes, USAGE_STORAGE | USAGE_COPY_SRC);
    const solUtBuf = buffert(faltBytes, USAGE_STORAGE | USAGE_COPY_SRC);
    const svfLasBuf = buffert(faltBytes, USAGE_MAP_READ | USAGE_COPY_DST);
    const solLasBuf = buffert(faltBytes, USAGE_MAP_READ | USAGE_COPY_DST);
    device.queue.writeBuffer(zBuf, 0, indata.z_m);
    device.queue.writeBuffer(solBuf, 0, sol);
    device.queue.writeBuffer(riktBuf, 0, rikt);
    const bindGroup = device.createBindGroup({
      layout: pipeline.getBindGroupLayout(0),
      entries: [
        { binding: 0, resource: { buffer: paramsBuf } },
        { binding: 1, resource: { buffer: zBuf } },
        { binding: 2, resource: { buffer: solBuf } },
        { binding: 3, resource: { buffer: svfBuf } },
        { binding: 4, resource: { buffer: solUtBuf } },
        { binding: 5, resource: { buffer: riktBuf } },
      ],
    });
    for (let i = 0; i < pass.length; i += 1) {
      const [start, antal] = pass[i] as [number, number];
      device.queue.writeBuffer(paramsBuf, 0, new Uint8Array(packaDagsljusParams(indata, zMax, start, antal, fonster)));
      const enc = device.createCommandEncoder();
      const p = enc.beginComputePass();
      p.setPipeline(pipeline);
      p.setBindGroup(0, bindGroup);
      p.dispatchWorkgroups(Math.ceil(kolAntal / ARBETSGRUPP_X), Math.ceil(antal / ARBETSGRUPP_Y), 1);
      p.end();
      device.queue.submit([enc.finish()]);
      if (device.queue.onSubmittedWorkDone) {
        try {
          await device.queue.onSubmittedWorkDone();
        } catch (e) {
          // Ett förlorat kort kan ge ett avvisat löfte innan `device.lost` hunnit lösas.
          if (tillstand.forlorad === null) {
            tillstand.forlorad = e instanceof Error && e.message ? e.message : String(e);
          }
        }
      }
      if (tillstand.forlorad !== null) throw forloradFel(tillstand);
      const gatt = performance.now() - t0;
      if (gatt > tidsgrans && i < pass.length - 1) {
        throw new Error(
          `Tidsgränsen ${Math.round(tidsgrans / 1000)} s överskreds efter ${i + 1} av ${pass.length} pass. ` +
            "Resultatet räknas på servern.",
        );
      }
    }
    const enc = device.createCommandEncoder();
    enc.copyBufferToBuffer(svfBuf, 0, svfLasBuf, 0, faltBytes);
    enc.copyBufferToBuffer(solUtBuf, 0, solLasBuf, 0, faltBytes);
    device.queue.submit([enc.finish()]);
    try {
      await Promise.all([svfLasBuf.mapAsync(MAP_MODE_READ), solLasBuf.mapAsync(MAP_MODE_READ)]);
    } catch (e) {
      if (tillstand.forlorad !== null) throw forloradFel(tillstand);
      throw e;
    }
    const svf = new Float32Array(svfLasBuf.getMappedRange().slice(0));
    const soltimmar_h = new Float32Array(solLasBuf.getMappedRange().slice(0));
    svfLasBuf.unmap();
    solLasBuf.unmap();
    const bytes = PARAMS_BYTE + 5 * faltBytes + sol.byteLength + rikt.byteLength;
    return {
      svf,
      soltimmar_h,
      kortid_ms: performance.now() - t0,
      antal_pass: pass.length,
      gpu_buffrar_mb: bytes / (1024 * 1024),
      berakningsplats: BERAKNINGSPLATS_WEBGPU,
      fonster,
    };
  } finally {
    for (const b of skapade) b.destroy();
  }
}

// ------------------------------------------------------------------ referens på processorn

const T_MIN = 1e-5;
const AXEL_NOLL_SKUGGARE = 1e-6;

/**
 * `horisont_lutning` i skuggaren, i f64 och samma stegning: heltalsräknare, korsprodukt med
 * relativ tolerans 1e-5 för hörnträffar och tidig avbrytning när inget hinder längre kan höja
 * horisonten. Ger horisontens lutning tan(h) >= 0 från cell (r0, c0) i riktningen (ex, ey).
 */
export function horisontLutningReferens(
  z: ArrayLike<number>,
  nx: number,
  ny: number,
  cell_m: number,
  rmax: number,
  zMax: number,
  r0: number,
  c0: number,
  exIn: number,
  eyIn: number,
): number {
  const z0 = z[r0 * nx + c0] as number;
  if (!Number.isFinite(z0)) return Number.NaN;
  const ex = Math.abs(exIn) < AXEL_NOLL_SKUGGARE ? 0 : exIn;
  const ey = Math.abs(eyIn) < AXEL_NOLL_SKUGGARE ? 0 : eyIn;
  const aex = Math.abs(ex);
  const aey = Math.abs(ey);
  const sx = ex >= 0 ? 1 : -1;
  const sy = ey >= 0 ? 1 : -1;
  const tdx = ex !== 0 ? 1 / aex : 1e30;
  const tdy = ey !== 0 ? 1 / aey : 1e30;
  let ix = 0;
  let iy = 0;
  let cj = c0;
  let ci = r0;
  let maxLutning = 0;
  const maxSteg = Math.floor(2 * rmax) + 4;
  for (let steg = 0; steg < maxSteg; steg += 1) {
    const fx = ix + 0.5;
    const fy = iy + 0.5;
    const tmx = ex !== 0 ? fx * tdx : 1e30;
    const tmy = ey !== 0 ? fy * tdy : 1e30;
    const t = Math.min(tmx, tmy);
    if (t > rmax) break;
    const nam = Math.max(t, T_MIN) * cell_m;
    if ((zMax - z0) / nam <= maxLutning) break;
    const lhs = ex !== 0 ? fx * aey : 1e30;
    const rhs = ey !== 0 ? fy * aex : 1e30;
    const tie = ex !== 0 && ey !== 0 && Math.abs(lhs - rhs) <= 1e-5 * Math.max(lhs, rhs);
    if (ex !== 0 && (tie || lhs < rhs)) {
      cj += sx;
      ix += 1;
    }
    if (ey !== 0 && (tie || rhs < lhs)) {
      ci += sy;
      iy += 1;
    }
    if (cj < 0 || cj >= nx || ci < 0 || ci >= ny) break;
    const zHinder = z[ci * nx + cj] as number;
    if (!Number.isFinite(zHinder)) continue;
    const dz = zHinder - z0;
    if (dz > 0) maxLutning = Math.max(maxLutning, dz / nam);
  }
  return maxLutning;
}

/**
 * SVF och soltimmar för utvalda celler (platta index) med skuggarens algoritm i f64 på
 * processorn. Används som stickprov där serverns facit saknas (provet i verklig storlek) och i
 * tester. Riktningarna är f64 här; skuggaren får dem avrundade till f32.
 */
export function dagsljusReferens(
  indata: DagsljusGpuIndata,
  celler: readonly number[],
): { svf: Float64Array; soltimmar_h: Float64Array } {
  kontrolleraDagsljusIndata(indata);
  const { nx, ny, cell_m, rmax_celler: rmax, z_m: z } = indata;
  const zMax = hogstaHojd(z);
  const rikt = Array.from({ length: indata.n_riktningar }, (_, k) =>
    riktningsvektor((2 * Math.PI * k) / indata.n_riktningar),
  );
  const sol = indata.solbanor
    .filter((s) => s.hojd_rad > 0)
    .map((s) => [tanHojd(s.hojd_rad), ...riktningsvektor(s.azimut_rad)] as const);
  const svf = new Float64Array(celler.length);
  const timmar = new Float64Array(celler.length);
  celler.forEach((idx, i) => {
    const z0 = z[idx] as number;
    if (!Number.isFinite(z0)) {
      svf[i] = Number.NaN;
      timmar[i] = Number.NaN;
      return;
    }
    const r0 = Math.floor(idx / nx);
    const c0 = idx % nx;
    let s = 0;
    for (const [ex, ey] of rikt) {
      const m = horisontLutningReferens(z, nx, ny, cell_m, rmax, zMax, r0, c0, ex, ey);
      s += 1 / (1 + m * m);
    }
    svf[i] = s / rikt.length;
    let antal = 0;
    for (const [tanH, ex, ey] of sol) {
      if (tanH > horisontLutningReferens(z, nx, ny, cell_m, rmax, zMax, r0, c0, ex, ey)) antal += 1;
    }
    timmar[i] = antal * indata.steg_h;
  });
  return { svf, soltimmar_h: timmar };
}
