/*
 * Snabbskiss av dagsljus/sol i Steg 2 via WebGPU (f32) i webbläsaren (Spår B, K51).
 *
 * Hårda regler:
 *  - Lagret bär alltid id-prefixet `"snabbskiss-"`, `berakningsplats: "klient_webgpu_f32"`
 *    och `verifierad_f64: false`.
 *  - Får ALDRIG importeras eller läsas av Steg 3 (`rapport.ts`, `rapportskapa.ts`,
 *    `rapportfoljning.ts`) eller skickas i rapportens API-anrop.
 *  - Vid fel, tidsgräns eller saknad WebGPU tas lagret bort och en ärlig svensk
 *    reservtext visas utan att något tal gissas eller byts ut tyst.
 */
import type { Utbredning } from "../karta/kartapi-typer.ts";
import type { K37Matris, SnabbskissDagsljusSvar } from "../karta/kartapi.ts";
import type { RasterLager } from "../karta/kartmotor.ts";
import type { K9Andring } from "../karta/plandok.ts";
import type { ArbetsLage } from "../kartforklaring.ts";
import { ApiFel, lasJson, OinloggadFel } from "../api.ts";
import { esc } from "../sidor.ts";
import { formatera } from "../tal.ts";
import {
  normaliseraFonster,
  type DagsljusFonster,
  type DagsljusGpuIndata,
  type DagsljusGpuResultat,
  type DagsljusKorAlternativ,
  type SolPunktGpu,
} from "../gpu/dagsljusLayout.ts";
import { BERAKNINGSPLATS_WEBGPU, type GpuNavigatorLike } from "../gpu/gpuGemensam.ts";

export const SNABBSKISS_PREFIX = "snabbskiss-";
export const SNABBSKISS_BERAKNINGSPLATS = BERAKNINGSPLATS_WEBGPU;
export const SNABBSKISS_VERIFIERAD_F64 = false as const;
export const SNABBSKISS_MARKNING =
  "Snabbskiss, räknad i din webbläsare (WebGPU, f32). Rapporter använder serverns beräkning (f64).";
export const SNABBSKISS_PUNKT_SUFFIX = " (snabbskiss)";
export const SNABBSKISS_TIDSGRANS_MS = 18_000;

/** Flodens sekventiella färgskala (samma stopp som `src/webb/resultatlager.py::_PALETTER["sekventiell"]`). */
export const SNABBSKISS_SEKVENTIELL = [
  "#00204d",
  "#31446b",
  "#666970",
  "#958f78",
  "#cbba69",
  "#ffea46",
] as const;

export type SnabbskissAnalys = "soltimmar_mark" | "svf_mark";
export type SnabbskissLage = "nulage" | "efter";

export interface BefintligByggnadInput {
  id: string;
  ring: readonly (readonly [number, number])[];
  hal?: readonly (readonly (readonly [number, number])[])[];
  hojd_m: number;
}

export interface AvkodadK51Dagsljus {
  svar: SnabbskissDagsljusSvar;
  indata: DagsljusGpuIndata;
  fonster: DagsljusFonster;
  terrang_m: Float32Array | null;
  utbredning: Utbredning;
  nx_fonster: number;
  ny_fonster: number;
}

export interface SnabbskissResultat {
  id: string;
  projekt: string;
  analys: SnabbskissAnalys;
  lage: SnabbskissLage;
  berakningsplats: typeof SNABBSKISS_BERAKNINGSPLATS;
  verifierad_f64: false;
  markning: string;
  utbredning: Utbredning;
  cell_m: number;
  nx_fonster: number;
  ny_fonster: number;
  fonster: DagsljusFonster;
  solRaster: Float32Array;
  svfRaster: Float32Array;
  raster: Float32Array;
  minVarde: number;
  maxVarde: number;
  solMaxSkala: number;
  solBildUrl: string;
  svfBildUrl: string;
  bildUrl: string;
  kortid_ms: number;
  antal_pass: number;
  lokalAndring: boolean;
  datum: readonly string[];
}

export interface SnabbskissTillstand {
  pagar: boolean;
  analys: SnabbskissAnalys;
  lage: SnabbskissLage;
  fel: string | null;
  resultat: SnabbskissResultat | null;
  nulageCache: AvkodadK51Dagsljus | null;
}

export interface SnabbskissGpuMotor {
  maxBuffertByte(): number;
  forlorad(): string | null;
  korSvfOchSoltimmar(indata: DagsljusGpuIndata, alt?: DagsljusKorAlternativ): Promise<DagsljusGpuResultat>;
  avsluta(): void;
}

export function snabbskissReservText(skal: string): string {
  const ren = skal.trim().replace(/\.+$/, "") || "okänt fel";
  return `Snabbskiss går inte i den här webbläsaren: ${ren}. Resultatet räknas på servern som vanligt.`;
}

// ------------------------------------------------------------------ K37/K51-avkodning

function base64TillBytes(b64: string): Uint8Array {
  if (typeof Buffer !== "undefined" && typeof Buffer.from === "function") {
    return new Uint8Array(Buffer.from(b64, "base64"));
  }
  const bin = atob(b64);
  const ut = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) ut[i] = bin.charCodeAt(i);
  return ut;
}

/** Avkodar K37 little-endian `float32`-matris till `Float32Array`. */
export function avkodaK37Float32(matris: K37Matris, forvantadLangd?: number): Float32Array {
  if (matris.dtyp !== "float32") {
    throw new Error(`K37-matrisen har dtyp ${matris.dtyp}, förväntade float32.`);
  }
  const formLangd = matris.form.reduce((a, b) => a * b, 1);
  if (forvantadLangd !== undefined && formLangd !== forvantadLangd) {
    throw new Error(`K37-matrisen har form [${matris.form.join("×")}] (${formLangd}), förväntade ${forvantadLangd}.`);
  }
  const bytes = base64TillBytes(matris.base64);
  if (bytes.byteLength !== formLangd * 4) {
    throw new Error(`K37-matrisen har ${bytes.byteLength} byte, förväntade ${formLangd * 4}.`);
  }
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const ut = new Float32Array(formLangd);
  for (let i = 0; i < formLangd; i += 1) ut[i] = view.getFloat32(i * 4, true);
  return ut;
}

/** Världsutbredning i EPSG:3011 för fönster `[r0, r1, c0, c1]` i en K51-mosaik. */
export function fonsterUtbredning(
  vast_m: number,
  nord_m: number,
  cell_m: number,
  fonster: DagsljusFonster,
): Utbredning {
  const [r0, r1, c0, c1] = fonster;
  return {
    x_min: vast_m + c0 * cell_m,
    x_max: vast_m + c1 * cell_m,
    y_min: nord_m - r1 * cell_m,
    y_max: nord_m - r0 * cell_m,
  };
}

/** Avkodar hela K51-svaret till färdig GPU-indata + fönstergeometri. */
export function avkodaK51Dagsljus(svar: SnabbskissDagsljusSvar): AvkodadK51Dagsljus {
  if (svar.format !== "floden-snabbskiss-dagsljus/v1") {
    throw new Error(`Okänt K51-format: ${svar.format}`);
  }
  const nx = Math.trunc(svar.nx);
  const ny = Math.trunc(svar.ny);
  const fonster = normaliseraFonster(nx, ny, svar.fonster);
  const [r0, r1, c0, c1] = fonster;
  const nyF = r1 - r0;
  const nxF = c1 - c0;

  const z_m = avkodaK37Float32(svar.z_m, nx * ny);
  let terrang_m: Float32Array | null = null;
  if (svar.terrang_m) {
    const radLangd = svar.terrang_m.form.reduce((a, b) => a * b, 1);
    if (radLangd === nyF * nxF) {
      terrang_m = avkodaK37Float32(svar.terrang_m, nyF * nxF);
    } else if (radLangd === nx * ny) {
      const full = avkodaK37Float32(svar.terrang_m, nx * ny);
      terrang_m = beskarTillFonster(full, nx, fonster);
    } else {
      throw new Error(`terrang_m har längd ${radLangd}, förväntade ${nyF * nxF} eller ${nx * ny}.`);
    }
  }
  const hojd = avkodaK37Float32(svar.sol_hojd_rad);
  const azimut = avkodaK37Float32(svar.sol_azimut_rad, hojd.length);
  const solbanor: SolPunktGpu[] = [];
  for (let i = 0; i < hojd.length; i += 1) {
    solbanor.push({ hojd_rad: hojd[i] as number, azimut_rad: azimut[i] as number });
  }
  return {
    svar,
    indata: {
      nx,
      ny,
      cell_m: svar.cell_m,
      rmax_celler: svar.rmax_celler,
      n_riktningar: svar.n_riktningar,
      steg_h: svar.steg_h,
      z_m,
      solbanor,
    },
    fonster,
    terrang_m,
    utbredning: fonsterUtbredning(svar.vast_m, svar.nord_m, svar.cell_m, fonster),
    nx_fonster: nxF,
    ny_fonster: nyF,
  };
}

export function beskarTillFonster(falt: Float32Array, nx: number, fonster: DagsljusFonster): Float32Array {
  const [r0, r1, c0, c1] = fonster;
  const nyF = r1 - r0;
  const nxF = c1 - c0;
  const ut = new Float32Array(nyF * nxF);
  for (let r = 0; r < nyF; r += 1) {
    const srcStart = (r0 + r) * nx + c0;
    ut.set(falt.subarray(srcStart, srcStart + nxF), r * nxF);
  }
  return ut;
}

// ------------------------------------------------------------------ Ritat förslag på z_m

export type LokalMosaikUtfall =
  | { lokaltMojligt: true; z_m: Float32Array }
  | { lokaltMojligt: false; skal: string };

function punktIRing(x: number, y: number, ring: readonly (readonly [number, number])[]): boolean {
  let inne = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const pi = ring[i];
    const pj = ring[j];
    if (!pi || !pj) continue;
    const xi = pi[0];
    const yi = pi[1];
    const xj = pj[0];
    const yj = pj[1];
    const skarer = yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi;
    if (skarer) inne = !inne;
  }
  return inne;
}

function punktIPolygon(
  x: number,
  y: number,
  ring: readonly (readonly [number, number])[],
  hal?: readonly (readonly (readonly [number, number])[])[],
): boolean {
  if (ring.length < 3 || !punktIRing(x, y, ring)) return false;
  if (hal) {
    for (const h of hal) {
      if (h.length >= 3 && punktIRing(x, y, h)) return false;
    }
  }
  return true;
}

function ringBbox(ring: readonly (readonly [number, number])[]): [number, number, number, number] {
  let x0 = Number.POSITIVE_INFINITY;
  let y0 = Number.POSITIVE_INFINITY;
  let x1 = Number.NEGATIVE_INFINITY;
  let y1 = Number.NEGATIVE_INFINITY;
  for (const p of ring) {
    if (p[0] < x0) x0 = p[0];
    if (p[1] < y0) y0 = p[1];
    if (p[0] > x1) x1 = p[0];
    if (p[1] > y1) y1 = p[1];
  }
  return [x0, y0, x1, y1];
}

function bboxOverlappar(a: readonly [number, number, number, number], b: readonly [number, number, number, number]): boolean {
  return a[0] <= b[2] && a[2] >= b[0] && a[1] <= b[3] && a[3] >= b[1];
}

function cellIntervall(
  bbox: readonly [number, number, number, number],
  vast_m: number,
  nord_m: number,
  cell_m: number,
  nx: number,
  ny: number,
): [number, number, number, number] {
  const c0 = Math.max(0, Math.floor((bbox[0] - vast_m) / cell_m));
  const c1 = Math.min(nx, Math.ceil((bbox[2] - vast_m) / cell_m) + 1);
  const r0 = Math.max(0, Math.floor((nord_m - bbox[3]) / cell_m));
  const r1 = Math.min(ny, Math.ceil((nord_m - bbox[1]) / cell_m) + 1);
  return [r0, r1, c0, c1];
}

function median(tal: number[]): number | null {
  if (tal.length === 0) return null;
  tal.sort((a, b) => a - b);
  const m = tal.length >> 1;
  return tal.length % 2 === 1 ? (tal[m] as number) : 0.5 * ((tal[m - 1] as number) + (tal[m] as number));
}

function hamtaMarkUnderPolygon(
  bas: AvkodadK51Dagsljus,
  z: Float32Array,
  ring: readonly (readonly [number, number])[],
  hal?: readonly (readonly (readonly [number, number])[])[],
): number | null {
  const { nx, ny, cell_m } = bas.indata;
  const { vast_m, nord_m } = bas.svar;
  const [fr0, fr1, fc0, fc1] = bas.fonster;
  const nxF = fc1 - fc0;
  const [r0, r1, c0, c1] = cellIntervall(ringBbox(ring), vast_m, nord_m, cell_m, nx, ny);
  const varden: number[] = [];
  for (let r = r0; r < r1; r += 1) {
    const y = nord_m - (r + 0.5) * cell_m;
    for (let c = c0; c < c1; c += 1) {
      const x = vast_m + (c + 0.5) * cell_m;
      if (!punktIPolygon(x, y, ring, hal)) continue;
      let v: number | undefined;
      if (bas.terrang_m && r >= fr0 && r < fr1 && c >= fc0 && c < fc1) {
        v = bas.terrang_m[(r - fr0) * nxF + (c - fc0)];
      } else {
        v = z[r * nx + c];
      }
      if (v !== undefined && Number.isFinite(v)) varden.push(v);
    }
  }
  return median(varden);
}

function appliceraTak(
  z: Float32Array,
  bas: AvkodadK51Dagsljus,
  ring: readonly (readonly [number, number])[],
  hal: readonly (readonly (readonly [number, number])[])[] | undefined,
  tak_rh2000: number,
): void {
  const { nx, ny, cell_m } = bas.indata;
  const { vast_m, nord_m } = bas.svar;
  const [r0, r1, c0, c1] = cellIntervall(ringBbox(ring), vast_m, nord_m, cell_m, nx, ny);
  for (let r = r0; r < r1; r += 1) {
    const y = nord_m - (r + 0.5) * cell_m;
    for (let c = c0; c < c1; c += 1) {
      const x = vast_m + (c + 0.5) * cell_m;
      if (!punktIPolygon(x, y, ring, hal)) continue;
      const idx = r * nx + c;
      const cur = z[idx] as number;
      if (Number.isFinite(cur) && tak_rh2000 > cur) z[idx] = tak_rh2000;
    }
  }
}

/**
 * Applicerar ritade `byggnad_ny` / `byggnad_hojd` / `byggnad_bort` lokalt på `nulage`-mosaiken.
 * Returnerar `{ lokaltMojligt: false, skal }` om `terrang_m` saknas vid rivning/sänkning eller
 * om scenariots ändringar innehåller okända typer/saknade polygoner.
 */
export function tillampaForslagPaMosaik(
  nulage: AvkodadK51Dagsljus,
  andringar: readonly K9Andring[],
  befintligaByggnader: readonly BefintligByggnadInput[] = [],
): LokalMosaikUtfall {
  const nyZ = new Float32Array(nulage.indata.z_m);
  if (andringar.length === 0) return { lokaltMojligt: true, z_m: nyZ };

  const byggMap = new Map<string, BefintligByggnadInput>();
  for (const b of befintligaByggnader) byggMap.set(b.id, b);

  const bortIds = new Set<string>();
  const hojdMap = new Map<string, number>();
  const nya: K9Andring[] = [];

  for (const a of andringar) {
    if (a.typ === "byggnad_ny") {
      nya.push(a);
    } else if (a.typ === "byggnad_bort") {
      const bid = String(a.egenskaper.byggnads_id ?? "");
      if (!bid) return { lokaltMojligt: false, skal: "byggnads_id saknas för borttagen byggnad" };
      bortIds.add(bid);
    } else if (a.typ === "byggnad_hojd") {
      const bid = String(a.egenskaper.byggnads_id ?? "");
      const h = Number(a.egenskaper.hojd_m);
      if (!bid || !Number.isFinite(h)) {
        return { lokaltMojligt: false, skal: "ogiltig byggnad_hojd-ändring" };
      }
      hojdMap.set(bid, h);
    } else {
      return { lokaltMojligt: false, skal: `ändringstyp ${a.typ} kräver serverns beräkning` };
    }
  }

  let behoverAterstallning = bortIds.size > 0 || hojdMap.size > 0;
  for (const [bid] of hojdMap) {
    if (bortIds.has(bid)) continue;
    if (!byggMap.has(bid)) return { lokaltMojligt: false, skal: "befintlig byggnadspolygon saknas lokalt" };
  }
  for (const bid of bortIds) {
    if (!byggMap.has(bid)) return { lokaltMojligt: false, skal: "borttagen byggnadspolygon saknas lokalt" };
  }

  if (behoverAterstallning) {
    if (!nulage.terrang_m) {
      return { lokaltMojligt: false, skal: "terrang_m saknas för ändrad byggnadshöjd eller rivning" };
    }
    const [fr0, fr1, fc0, fc1] = nulage.fonster;
    const { nx, cell_m } = nulage.indata;
    const { vast_m, nord_m } = nulage.svar;
    const nxF = fc1 - fc0;

    // 1. Återställ celler under borttagna/höjdändrade byggnader till terränghöjden.
    const aterstallIds = new Set<string>([...bortIds, ...hojdMap.keys()]);
    const aterstallBboxar: Array<[number, number, number, number]> = [];
    for (const bid of aterstallIds) {
      const b = byggMap.get(bid)!;
      const bb = ringBbox(b.ring);
      aterstallBboxar.push(bb);
      const [r0, r1, c0, c1] = cellIntervall(bb, vast_m, nord_m, cell_m, nx, nulage.indata.ny);
      for (let r = Math.max(fr0, r0); r < Math.min(fr1, r1); r += 1) {
        const y = nord_m - (r + 0.5) * cell_m;
        for (let c = Math.max(fc0, c0); c < Math.min(fc1, c1); c += 1) {
          const x = vast_m + (c + 0.5) * cell_m;
          if (!punktIPolygon(x, y, b.ring, b.hal)) continue;
          const tVal = nulage.terrang_m[(r - fr0) * nxF + (c - fc0)] as number;
          if (Number.isFinite(tVal)) nyZ[r * nx + c] = tVal;
        }
      }
    }

    // 2. Lägg tillbaka kvarvarande befintliga byggnader som överlappar återställda ytor.
    for (const b of befintligaByggnader) {
      if (bortIds.has(b.id)) continue;
      const effHojd = hojdMap.get(b.id) ?? b.hojd_m;
      const bb = ringBbox(b.ring);
      if (!aterstallBboxar.some((a) => bboxOverlappar(a, bb))) continue;
      const mark = hamtaMarkUnderPolygon(nulage, nyZ, b.ring, b.hal);
      if (mark === null) continue;
      appliceraTak(nyZ, nulage, b.ring, b.hal, mark + effHojd);
    }
  }

  // Applicera ändrade höjder (`byggnad_hojd`) på z_m (aldrig för rivna byggnader).
  for (const [bid, nyHojd] of hojdMap) {
    if (bortIds.has(bid)) continue;
    const b = byggMap.get(bid)!;
    const mark = hamtaMarkUnderPolygon(nulage, nyZ, b.ring, b.hal);
    if (mark === null) continue;
    appliceraTak(nyZ, nulage, b.ring, b.hal, mark + nyHojd);
  }

  // Applicera nya ritade byggnader.
  for (const a of nya) {
    const coords = a.geometri?.coordinates;
    const ring = coords?.[0] as readonly [number, number][] | undefined;
    if (!ring || ring.length < 3) continue;
    const hal =
      coords && coords.length > 1
        ? (coords.slice(1) as unknown as readonly (readonly [number, number])[][])
        : undefined;
    const takDirect = Number(a.egenskaper.tak_rh2000);
    let tak = Number.isFinite(takDirect) ? takDirect : Number.NaN;
    if (!Number.isFinite(tak)) {
      const hojd = Number(a.egenskaper.hojd_m ?? 0);
      const mark = hamtaMarkUnderPolygon(nulage, nyZ, ring, hal);
      if (mark === null) continue;
      tak = mark + hojd;
    }
    appliceraTak(nyZ, nulage, ring, hal, tak);
  }

  return { lokaltMojligt: true, z_m: nyZ };
}

// ------------------------------------------------------------------ Färgläggning & PNG

function parsaHex(hex: string): [number, number, number] {
  return [parseInt(hex.slice(1, 3), 16), parseInt(hex.slice(3, 5), 16), parseInt(hex.slice(5, 7), 16)];
}

const SEKVENTIELL_RGB = SNABBSKISS_SEKVENTIELL.map(parsaHex);

/** Linjär RGB-interpolering över Flodens `sekventiell`-palett (`t` i `[0, 1]`). */
export function sekventiellFarg(t: number): [number, number, number] {
  const k = Math.max(0, Math.min(1, t)) * (SEKVENTIELL_RGB.length - 1);
  const i = Math.min(SEKVENTIELL_RGB.length - 2, Math.floor(k));
  const f = k - i;
  const a = SEKVENTIELL_RGB[i]!;
  const b = SEKVENTIELL_RGB[i + 1]!;
  return [
    Math.round(a[0] + f * (b[0] - a[0])),
    Math.round(a[1] + f * (b[1] - a[1])),
    Math.round(a[2] + f * (b[2] - a[2])),
  ];
}

/** Färglägger fönstrade värden till RGBA-pixlar; icke-ändliga celler (NaN/Inf) blir transparenta (`alfa = 0`). */
export function farglaggSnabbskiss(
  varden: Float32Array,
  ny: number,
  nx: number,
  lo: number,
  hi: number,
): { rgba: Uint8ClampedArray; bredd: number; hojd: number } {
  const rgba = new Uint8ClampedArray(nx * ny * 4);
  const spann = hi > lo ? hi - lo : 1;
  for (let i = 0; i < nx * ny; i += 1) {
    const v = varden[i] as number;
    const p = i * 4;
    if (!Number.isFinite(v)) {
      rgba[p + 3] = 0;
      continue;
    }
    const [r, g, b] = sekventiellFarg(hi > lo ? (v - lo) / spann : 0.5);
    rgba[p] = r;
    rgba[p + 1] = g;
    rgba[p + 2] = b;
    rgba[p + 3] = 215;
  }
  return { rgba, bredd: nx, hojd: ny };
}

let crcTabell: Uint32Array | null = null;
function crc32(data: Uint8Array): number {
  if (!crcTabell) {
    crcTabell = new Uint32Array(256);
    for (let n = 0; n < 256; n += 1) {
      let c = n;
      for (let k = 0; k < 8; k += 1) c = (c & 1) !== 0 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
      crcTabell[n] = c >>> 0;
    }
  }
  let c = 0xffffffff;
  for (let i = 0; i < data.length; i += 1) c = (crcTabell[(c ^ data[i]!) & 0xff]!) ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function adler32(data: Uint8Array): number {
  let a = 1;
  let b = 0;
  for (let i = 0; i < data.length; i += 1) {
    a = (a + data[i]!) % 65521;
    b = (b + a) % 65521;
  }
  return ((b << 16) | a) >>> 0;
}

function pngChunk(typ: string, data: Uint8Array): Uint8Array {
  const ut = new Uint8Array(12 + data.length);
  const v = new DataView(ut.buffer);
  v.setUint32(0, data.length, false);
  for (let i = 0; i < 4; i += 1) ut[4 + i] = typ.charCodeAt(i);
  ut.set(data, 8);
  v.setUint32(8 + data.length, crc32(ut.subarray(4, 8 + data.length)), false);
  return ut;
}

function bytesTillBase64(bytes: Uint8Array): string {
  if (typeof Buffer !== "undefined" && typeof Buffer.from === "function") {
    return Buffer.from(bytes).toString("base64");
  }
  let bin = "";
  for (let i = 0; i < bytes.length; i += 0x8000) {
    bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  }
  return btoa(bin);
}

/** Skapar en PNG data-URL av RGBA-pixlar (Canvas i webbläsaren, ren okomprimerad PNG i Node/tester). */
export function rgbaTillPngDataUrl(rgba: Uint8ClampedArray, bredd: number, hojd: number): string {
  if (typeof document !== "undefined") {
    const canvas = document.createElement("canvas");
    canvas.width = bredd;
    canvas.height = hojd;
    const ctx = canvas.getContext("2d");
    if (ctx && typeof ImageData !== "undefined") {
      const img = new ImageData(new Uint8ClampedArray(rgba), bredd, hojd);
      ctx.putImageData(img, 0, 0);
      return canvas.toDataURL("image/png");
    }
  }
  // Ren minimal RGBA-PNG (zlib lagrade block) som fungerar utan DOM i Node.
  const radBytes = 1 + bredd * 4;
  const raw = new Uint8Array(hojd * radBytes);
  for (let r = 0; r < hojd; r += 1) {
    const dst = r * radBytes;
    raw[dst] = 0;
    raw.set(rgba.subarray(r * bredd * 4, (r + 1) * bredd * 4), dst + 1);
  }
  const blockMax = 65535;
  const antalBlock = Math.max(1, Math.ceil(raw.length / blockMax));
  const zlib = new Uint8Array(2 + antalBlock * 5 + raw.length + 4);
  zlib[0] = 0x78;
  zlib[1] = 0x01;
  let pos = 2;
  for (let i = 0; i < antalBlock; i += 1) {
    const start = i * blockMax;
    const len = Math.min(blockMax, raw.length - start);
    const sista = i === antalBlock - 1 ? 1 : 0;
    zlib[pos] = sista;
    zlib[pos + 1] = len & 0xff;
    zlib[pos + 2] = (len >>> 8) & 0xff;
    const nlen = ~len & 0xffff;
    zlib[pos + 3] = nlen & 0xff;
    zlib[pos + 4] = (nlen >>> 8) & 0xff;
    zlib.set(raw.subarray(start, start + len), pos + 5);
    pos += 5 + len;
  }
  new DataView(zlib.buffer).setUint32(pos, adler32(raw), false);

  const ihdr = new Uint8Array(13);
  const iv = new DataView(ihdr.buffer);
  iv.setUint32(0, bredd, false);
  iv.setUint32(4, hojd, false);
  ihdr[8] = 8;
  ihdr[9] = 6;
  const sig = new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10]);
  const c1 = pngChunk("IHDR", ihdr);
  const c2 = pngChunk("IDAT", zlib);
  const c3 = pngChunk("IEND", new Uint8Array(0));
  const png = new Uint8Array(sig.length + c1.length + c2.length + c3.length);
  let off = 0;
  for (const p of [sig, c1, c2, c3]) {
    png.set(p, off);
    off += p.length;
  }
  return `data:image/png;base64,${bytesTillBase64(png)}`;
}

// ------------------------------------------------------------------ Lager, avlasning & teckenförklaring

/** Bygger `RasterLager` för `Kartmotor` med id-prefix `"snabbskiss-"` och tydlig skissmetadata. */
export function snabbskissRasterLager(res: SnabbskissResultat): RasterLager {
  return {
    id: res.id,
    synlig: true,
    opacitet: 0.85,
    kalla: {
      slag: "bild",
      url: res.bildUrl,
      utbredning: res.utbredning,
      skarpa: true,
    },
  };
}

/** Läser värde i snabbskiss-rastret för koordinat `(e, n)` i EPSG:3011. */
export function snabbskissVardeVid(res: SnabbskissResultat, e: number, n: number): number | null {
  const { x_min, x_max, y_min, y_max } = res.utbredning;
  if (e < x_min || e >= x_max || n <= y_min || n > y_max) return null;
  const c = Math.min(res.nx_fonster - 1, Math.max(0, Math.floor((e - x_min) / res.cell_m)));
  const r = Math.min(res.ny_fonster - 1, Math.max(0, Math.floor((y_max - n) / res.cell_m)));
  const v = res.raster[r * res.nx_fonster + c];
  return v !== undefined && Number.isFinite(v) ? v : null;
}

/** Punktavläsning för snabbskiss: slutar alltid med `" (snabbskiss)"`. */
export function snabbskissPunktAvlasning(
  res: SnabbskissResultat,
  e: number,
  n: number,
): { etikett: string; text: string; varde: number | null } | null {
  const v = snabbskissVardeVid(res, e, n);
  if (v === null) return null;
  const etikett = res.analys === "svf_mark" ? "Himmelsandel (SVF)" : "Soltimmar på mark";
  const vardeText = res.analys === "svf_mark" ? formatera(v, 2) : `${formatera(v, 1)} h`;
  return { etikett, text: `${vardeText}${SNABBSKISS_PUNKT_SUFFIX}`, varde: v };
}

/** Teckenförklaring + icke-stängbar skissmärkning för snabbskiss. */
export function snabbskissTeckenHtml(res: SnabbskissResultat): string {
  const rubrik =
    res.analys === "svf_mark"
      ? `Andel himmel som syns (SVF)${SNABBSKISS_PUNKT_SUFFIX}`
      : `Soltimmar på mark (h)${SNABBSKISS_PUNKT_SUFFIX}`;
  const slut = res.analys === "svf_mark" ? "1,0" : `${formatera(res.solMaxSkala, 1)} h`;
  const stopp = SNABBSKISS_SEKVENTIELL.join(", ");
  const lageText = res.lage === "efter" ? "Ritad ändring" : "Läget idag";
  return (
    `<div class="ar-snabbskiss-tecken">` +
    `<div class="ar-tecken-rad"><span class="ar-tecken-etikett">${esc(rubrik)}</span><span class="ar-skiss-badge">Snabbskiss f32</span></div>` +
    `<div class="ar-tecken-skala"><div class="ar-tecken-ramp" style="background:linear-gradient(to right, ${stopp})"></div>` +
    `<div class="ar-tecken-granser"><span>0</span><span>${esc(slut)}</span></div></div>` +
    `<div class="ar-snabbskiss-markning" data-snabbskiss-markning="fast">${esc(res.markning)}</div>` +
    `<div class="ar-tecken-beskrivning">${esc(lageText)} · ${Math.round(res.kortid_ms)} ms</div>` +
    `</div>`
  );
}

/** HTML för Steg 2-panelen (knapp, icke-stängbar banner och ärlig reservväg). */
export function snabbskissSteg2Html(opt: {
  tillstand: SnabbskissTillstand;
  harForslag: boolean;
}): string {
  const { tillstand: st, harForslag } = opt;
  const r = st.resultat;
  const aktivAnalys = st.analys;
  const aktivLage = st.lage;
  const statusRad = st.fel
    ? `<div class="ar-snabbskiss-reserv" role="status">${esc(st.fel)}</div>`
    : r
      ? `<div class="ar-snabbskiss-info">${esc(r.lage === "efter" ? "Förslag" : "Läget idag")} · ${Math.round(r.kortid_ms)} ms (${r.lokalAndring ? "lokalt i webbläsaren" : "WebGPU f32"})</div>`
      : "";
  const banner = r
    ? `<div class="ar-snabbskiss-banner" data-snabbskiss-markning="fast" role="note">${esc(SNABBSKISS_MARKNING)}</div>`
    : "";
  const analysVäljare = `<div class="ar-snabbskiss-flikar" role="group" aria-label="Snabbskissmått">` +
    `<button type="button" class="ar-chip${aktivAnalys === "soltimmar_mark" ? " ar-chip-aktiv" : ""}" data-snabbskiss-analys="soltimmar_mark">Soltimmar</button>` +
    `<button type="button" class="ar-chip${aktivAnalys === "svf_mark" ? " ar-chip-aktiv" : ""}" data-snabbskiss-analys="svf_mark">SVF</button>` +
    `</div>`;
  const lageVäljare = harForslag
    ? `<div class="ar-snabbskiss-flikar" role="group" aria-label="Snabbskissläge">` +
      `<button type="button" class="ar-chip${aktivLage === "nulage" ? " ar-chip-aktiv" : ""}" data-snabbskiss-lage="nulage">Läget idag</button>` +
      `<button type="button" class="ar-chip${aktivLage === "efter" ? " ar-chip-aktiv" : ""}" data-snabbskiss-lage="efter">Förslag</button>` +
      `</div>`
    : "";
  return (
    `<div class="ar-snabbskiss-block">` +
    `<div class="ar-snabbskiss-huvud">` +
    `<button type="button" id="ar-snabbskiss-kor" class="flode-knapp flode-knapp-sekundar" ${st.pagar ? "disabled" : ""}>` +
    `${st.pagar ? "Räknar snabbskiss…" : "Snabbskiss"}` +
    `</button>` +
    analysVäljare +
    `</div>` +
    lageVäljare +
    banner +
    statusRad +
    `</div>`
  );
}

// ------------------------------------------------------------------ Ephemärt per-projekt-tillstånd & körning

const perProjekt = new Map<string, SnabbskissTillstand>();

export function snabbskissTillstandFor(projekt: string): SnabbskissTillstand {
  let st = perProjekt.get(projekt);
  if (!st) {
    st = {
      pagar: false,
      analys: "soltimmar_mark",
      lage: "nulage",
      fel: null,
      resultat: null,
      nulageCache: null,
    };
    perProjekt.set(projekt, st);
  }
  return st;
}

export function rensaSnabbskiss(projekt: string): void {
  const st = perProjekt.get(projekt);
  if (!st) return;
  st.resultat = null;
  st.fel = null;
  st.pagar = false;
  st.nulageCache = null;
}

/** Rensar inaktuell `efter`-snabbskiss (t.ex. vid scenario-byte eller "Nytt förslag") och bevarar `nulageCache`. */
export function rensaEfterSnabbskiss(projekt: string): boolean {
  const st = perProjekt.get(projekt);
  if (!st) return false;
  const varEfter = st.resultat?.lage === "efter" || st.lage === "efter";
  if (st.resultat?.lage === "efter") st.resultat = null;
  if (st.lage === "efter") {
    st.lage = "nulage";
    st.fel = null;
  }
  return varEfter;
}

/**
 * Returnerar aktivt snabbskissresultat enbart i vanligt kartläge (`nulage`, `redigera`, `efter`)
 * för ämnet `"dagsljus"` när snabbskissens läge matchar aktivt arbetsläge (aldrig i `skillnad`/`svep`/`3d`).
 */
export function synligSnabbskissForArbetslage(
  projekt: string,
  amne: string,
  lage: ArbetsLage,
): SnabbskissResultat | null {
  if (amne !== "dagsljus") return null;
  if (lage === "3d" || lage === "skillnad" || lage === "svep") return null;
  const res = snabbskissTillstandFor(projekt).resultat;
  if (!res) return null;
  if (lage === "nulage") return res.lage === "nulage" ? res : null;
  return res.lage === "efter" ? res : null;
}

/** Byter mellan `soltimmar_mark` och `svf_mark` direkt på färdigt WebGPU-resultat utan omräkning. */
export function vaxlaSnabbskissAnalys(projekt: string, analys: SnabbskissAnalys): SnabbskissResultat | null {
  const st = snabbskissTillstandFor(projekt);
  st.analys = analys;
  if (!st.resultat) return null;
  const r = st.resultat;
  const arSvf = analys === "svf_mark";
  const nyRaster = arSvf ? r.svfRaster : r.solRaster;
  const { min, max } = finitOmfang(nyRaster);
  const uppdaterad: SnabbskissResultat = {
    ...r,
    id: `${SNABBSKISS_PREFIX}${analys}-${r.lage}`,
    analys,
    raster: nyRaster,
    minVarde: min,
    maxVarde: max,
    bildUrl: arSvf ? r.svfBildUrl : r.solBildUrl,
  };
  st.resultat = uppdaterad;
  return uppdaterad;
}

function finitOmfang(arr: Float32Array): { min: number; max: number } {
  let min = Number.POSITIVE_INFINITY;
  let max = Number.NEGATIVE_INFINITY;
  for (let i = 0; i < arr.length; i += 1) {
    const v = arr[i] as number;
    if (!Number.isFinite(v)) continue;
    if (v < min) min = v;
    if (v > max) max = v;
  }
  if (!Number.isFinite(min)) return { min: 0, max: 0 };
  return { min, max };
}

export function beskrivSnabbskissFel(fel: unknown): string {
  if (fel instanceof OinloggadFel) return "du är inte inloggad (HTTP 401)";
  if (fel instanceof ApiFel) {
    if (fel.status === 403) return "saknad projektbehörighet (HTTP 403)";
    if (fel.status === 404) return "underlaget hittades inte (HTTP 404)";
    if (fel.status === 422) return fel.message || "underlaget överskrider storleksgränsen (HTTP 422)";
    return fel.message || `serverfel (HTTP ${fel.status})`;
  }
  const msg = fel instanceof Error ? fel.message : String(fel);
  if (/webgpu|adapter|gpu/i.test(msg)) return msg;
  return msg || "okänt beräkningsfel";
}

function snabbskissDagsljusApiUrl(
  projekt: string,
  val: { scenario?: string | null; analys?: string | null } = {},
): string {
  const qs = new URLSearchParams();
  if (val.scenario) qs.set("scenario", val.scenario);
  if (val.analys) qs.set("analys", val.analys);
  const query = qs.toString();
  return `/api/kartverktyg/${encodeURIComponent(projekt)}/snabbskiss/dagsljus${query ? `?${query}` : ""}`;
}

const standardHamtaK51 = (
  projekt: string,
  val?: { scenario?: string | null; analys?: string | null },
): Promise<SnabbskissDagsljusSvar> => lasJson<SnabbskissDagsljusSvar>(snabbskissDagsljusApiUrl(projekt, val));

async function standardSkapaMotor(_nav?: GpuNavigatorLike | null): Promise<SnabbskissGpuMotor | null> {
  const mod = await import("../gpu/webgpuMotor.ts");
  if (!mod.harWebGpu()) return null;
  return mod.WebGpuDagsljusMotor.skapa();
}

function standardHarWebGpu(nav?: GpuNavigatorLike | null): boolean {
  const g = nav ?? (typeof navigator !== "undefined" ? (navigator as unknown as GpuNavigatorLike) : null);
  return Boolean(g && g.gpu && typeof g.gpu.requestAdapter === "function");
}

export interface KorSnabbskissOpts {
  lage?: SnabbskissLage;
  analys?: SnabbskissAnalys;
  scenarioSlug?: string | null;
  andringar?: readonly K9Andring[];
  befintligaByggnader?: readonly BefintligByggnadInput[];
  /** Sant när förslaget innehåller ritade figurer (t.ex. markhöjd/mur) som måste hämtas från servern. */
  harTerrangFigurer?: boolean;
  tidsgransMs?: number;
  navigatorObj?: GpuNavigatorLike | null;
  harWebGpuFn?: (nav?: GpuNavigatorLike | null) => boolean;
  skapaMotorFn?: (nav?: GpuNavigatorLike | null) => Promise<SnabbskissGpuMotor | null>;
  hamtaK51Fn?: (projekt: string, val?: { scenario?: string | null; analys?: string | null }) => Promise<SnabbskissDagsljusSvar>;
  onUppdatering?: () => void;
}

/**
 * Kör snabbskiss (K51 + WebGPU f32) för `projekt`.
 * Vid ritade byggnadsändringar (`lage === "efter"`) appliceras `andringar` lokalt på cachad
 * `nulage`-mosaik när `lokaltMojligt` är sant (ingen extra serverrunda); annars hämtas
 * `?scenario=<slug>`. Vid alla fel tas snabbskisslagret bort och `st.fel` sätts.
 */
export async function korSnabbskiss(projekt: string, opts: KorSnabbskissOpts = {}): Promise<SnabbskissResultat | null> {
  const st = snabbskissTillstandFor(projekt);
  const lage: SnabbskissLage = opts.lage ?? st.lage;
  const analys: SnabbskissAnalys = opts.analys ?? st.analys;
  st.lage = lage;
  st.analys = analys;
  st.pagar = true;
  st.fel = null;
  opts.onUppdatering?.();

  let motor: SnabbskissGpuMotor | null = null;
  try {
    const harGpu = opts.harWebGpuFn ?? standardHarWebGpu;
    if (!harGpu(opts.navigatorObj)) {
      throw new Error("WebGPU stöds inte i webbläsaren");
    }

    const skapa = opts.skapaMotorFn ?? standardSkapaMotor;
    motor = await skapa(opts.navigatorObj);
    if (!motor) {
      throw new Error("ingen WebGPU-adapter är tillgänglig");
    }

    const hamta = opts.hamtaK51Fn ?? standardHamtaK51;
    const andringar = opts.andringar ?? [];
    // K51-hämtningen begär alltid soltimmar-underlaget eftersom GPU-skuggaren räknar både SVF och soltimmar i samma pass.
    const k51Analys = "soltimmar_mark";
    let indata: DagsljusGpuIndata;
    let avkodad: AvkodadK51Dagsljus;
    let lokalAndring = false;

    if (lage === "efter" && (andringar.length > 0 || opts.harTerrangFigurer)) {
      if (opts.harTerrangFigurer) {
        if (opts.scenarioSlug) {
          const k51Scen = await hamta(projekt, { scenario: opts.scenarioSlug, analys: k51Analys });
          avkodad = avkodaK51Dagsljus(k51Scen);
          indata = avkodad.indata;
        } else {
          throw new Error("mark- eller terrängfigurer kräver sparat scenario på servern");
        }
      } else {
        let bas = st.nulageCache;
        if (!bas) {
          const k51Nulage = await hamta(projekt, { scenario: "nulage", analys: k51Analys });
          bas = avkodaK51Dagsljus(k51Nulage);
          st.nulageCache = bas;
        }
        const utfall = tillampaForslagPaMosaik(bas, andringar, opts.befintligaByggnader ?? []);
        if (utfall.lokaltMojligt) {
          avkodad = bas;
          indata = { ...bas.indata, z_m: utfall.z_m };
          lokalAndring = true;
        } else if (opts.scenarioSlug) {
          const k51Scen = await hamta(projekt, { scenario: opts.scenarioSlug, analys: k51Analys });
          avkodad = avkodaK51Dagsljus(k51Scen);
          indata = avkodad.indata;
        } else {
          throw new Error(utfall.skal);
        }
      }
    } else {
      const k51 =
        lage === "nulage" && st.nulageCache
          ? null
          : await hamta(projekt, { scenario: lage === "efter" && opts.scenarioSlug ? opts.scenarioSlug : "nulage", analys: k51Analys });
      if (k51) {
        avkodad = avkodaK51Dagsljus(k51);
        if (lage === "nulage") st.nulageCache = avkodad;
      } else {
        avkodad = st.nulageCache!;
      }
      indata = avkodad.indata;
    }

    const faltBytes = Math.max(4, indata.nx * indata.ny * 4);
    const maxByte = motor.maxBuffertByte();
    if (faltBytes > maxByte) {
      const mbStr = (b: number) => formatera(b / (1024 * 1024), 1);
      throw new Error(`fältet (${mbStr(faltBytes)} MB) ryms inte i GPU-buffertgränsen (${mbStr(maxByte)} MB)`);
    }

    const gpuRes = await motor.korSvfOchSoltimmar(indata, {
      fonster: avkodad.fonster,
      tidsgransMs: opts.tidsgransMs ?? SNABBSKISS_TIDSGRANS_MS,
    });
    const forloradOrsak = motor.forlorad();
    if (forloradOrsak !== null) {
      throw new Error(`grafikkortet förlorades (${forloradOrsak})`);
    }

    const solRaster = beskarTillFonster(gpuRes.soltimmar_h, indata.nx, avkodad.fonster);
    const svfRaster = beskarTillFonster(gpuRes.svf, indata.nx, avkodad.fonster);
    const solOmfang = finitOmfang(solRaster);
    const svfOmfang = finitOmfang(svfRaster);
    const solMaxSkala = Math.max(0.5, solOmfang.max);

    const solPix = farglaggSnabbskiss(solRaster, avkodad.ny_fonster, avkodad.nx_fonster, 0, solMaxSkala);
    const svfPix = farglaggSnabbskiss(svfRaster, avkodad.ny_fonster, avkodad.nx_fonster, 0, 1);
    const solBildUrl = rgbaTillPngDataUrl(solPix.rgba, solPix.bredd, solPix.hojd);
    const svfBildUrl = rgbaTillPngDataUrl(svfPix.rgba, svfPix.bredd, svfPix.hojd);

    const arSvf = analys === "svf_mark";
    const aktivRaster = arSvf ? svfRaster : solRaster;
    const aktivOmfang = arSvf ? svfOmfang : solOmfang;
    const res: SnabbskissResultat = {
      id: `${SNABBSKISS_PREFIX}${analys}-${lage}`,
      projekt,
      analys,
      lage,
      berakningsplats: SNABBSKISS_BERAKNINGSPLATS,
      verifierad_f64: SNABBSKISS_VERIFIERAD_F64,
      markning: avkodad.svar.markning || SNABBSKISS_MARKNING,
      utbredning: avkodad.utbredning,
      cell_m: indata.cell_m,
      nx_fonster: avkodad.nx_fonster,
      ny_fonster: avkodad.ny_fonster,
      fonster: avkodad.fonster,
      solRaster,
      svfRaster,
      raster: aktivRaster,
      minVarde: aktivOmfang.min,
      maxVarde: aktivOmfang.max,
      solMaxSkala,
      solBildUrl,
      svfBildUrl,
      bildUrl: arSvf ? svfBildUrl : solBildUrl,
      kortid_ms: gpuRes.kortid_ms,
      antal_pass: gpuRes.antal_pass,
      lokalAndring,
      datum: avkodad.svar.datum,
    };
    st.resultat = res;
    st.fel = null;
    return res;
  } catch (e) {
    st.resultat = null;
    st.fel = snabbskissReservText(beskrivSnabbskissFel(e));
    return null;
  } finally {
    motor?.avsluta();
    st.pagar = false;
    opts.onUppdatering?.();
  }
}
