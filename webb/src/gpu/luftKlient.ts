/*
 * Vind räknad i webbläsaren (KL3/v1): jobbformat, uniform-packning och GPU-loopen för den
 * sammanslagna kärnan `steg` i `luft_lbm_d3q19.wgsl`. Motsvarar `src/luft/wgpu_lbm.py`
 * (`kor_lbm_jobb_wgpu`) och `src/luft/klientfalt.py` (ramarna) på servern.
 *
 * Utan WGSL-import och utan `navigator`, så att allt går att pröva med `node --test` mot en
 * låtsasenhet. Den riktiga enheten skapas i `luftKlientMotor.ts`.
 */

export const LUFT_JOBBPROTOKOLL = "floden-luft-klientjobb/v1";
export const LUFT_FALTFORMAT = "floden-luft-klientfalt/v1";
export const PARAMS_BYTE = 80;
/** WebGPU:s minsta steg mellan dynamiska uniform-offsetar. */
export const UNIFORM_STEG_BYTE = 256;
export const FLAGGA_FORSTA = 1;
export const FLAGGA_SKRIV_U = 2;
export const FLAGGA_KOEF = 4;
export const TAB_FAST = 0x80000000;

const USAGE_MAP_READ = 0x0001;
const USAGE_COPY_SRC = 0x0004;
const USAGE_COPY_DST = 0x0008;
const USAGE_UNIFORM = 0x0040;
const USAGE_STORAGE = 0x0080;
const MAP_MODE_READ = 0x0001;
const STAGE_COMPUTE = 0x4;

// ---------------------------------------------------------------- minimala WebGPU-gränssnitt

export interface LuftBuffert {
  mapAsync(mode: number): Promise<void>;
  getMappedRange(): ArrayBuffer;
  unmap(): void;
  destroy(): void;
}
type Bufferttyp = "uniform" | "read-only-storage" | "storage";
export interface LuftPass {
  setPipeline(p: unknown): void;
  setBindGroup(index: number, bg: unknown, dynamiska?: number[]): void;
  dispatchWorkgroups(x: number, y?: number, z?: number): void;
  end(): void;
}
export interface LuftEnhet {
  createShaderModule(desc: { code: string }): unknown;
  createBindGroupLayout(desc: {
    entries: Array<{
      binding: number;
      visibility: number;
      buffer: { type: Bufferttyp; hasDynamicOffset?: boolean };
    }>;
  }): unknown;
  createPipelineLayout(desc: { bindGroupLayouts: unknown[] }): unknown;
  createComputePipeline(desc: { layout: unknown; compute: { module: unknown; entryPoint: string } }): unknown;
  createBuffer(desc: { size: number; usage: number }): LuftBuffert;
  createBindGroup(desc: {
    layout: unknown;
    entries: Array<{ binding: number; resource: { buffer: LuftBuffert; offset?: number; size?: number } }>;
  }): unknown;
  createCommandEncoder(): {
    beginComputePass(): LuftPass;
    copyBufferToBuffer(src: LuftBuffert, so: number, dst: LuftBuffert, d: number, size: number): void;
    finish(): unknown;
  };
  queue: {
    writeBuffer(buffer: LuftBuffert, offset: number, data: ArrayBufferView): void;
    submit(cmds: unknown[]): void;
    onSubmittedWorkDone?(): Promise<unknown>;
  };
  destroy(): void;
  limits?: Record<string, unknown>;
  lost?: Promise<{ reason?: string; message?: string }>;
  pushErrorScope?(filter: "validation" | "out-of-memory" | "internal"): void;
  popErrorScope?(): Promise<{ message?: string } | null>;
}

// ---------------------------------------------------------------- jobbet

/** Ett jobb (en vindriktning) som servern har förberett. Allt i gitterenheter. */
export interface LuftJobb {
  nyckel: string;
  shader_sha256: string;
  nx: number;
  ny: number;
  nz: number;
  tau0: number;
  cs_smag2: number;
  cd_dx: number;
  n_ramp: number;
  n_medel: number;
  medel_intervall_steg: number;
  kontroll_intervall_steg: number;
  inflodesrand: number;
  utflodesrand: number;
  bruk_vagg_koef: boolean;
  start_profil: boolean;
  mach_max: number;
  n_prov: number;
  tab: Uint32Array;
  cell_koef: Float32Array | null;
  u_in: Float32Array;
}

export interface LuftFalt {
  /** (n_celler · 4): medel av ux, uy, uz och nu_t. */
  medel: Float32Array;
  var_summa: Float32Array;
  uh_var_summa: Float32Array;
  n_prov: number;
  max_mach: number;
  tau_min: number;
  tid_s: number;
  /** Miljoner celluppdateringar per sekund. */
  mlups: number;
}

const heltal = (h: Record<string, unknown>, k: string): number => {
  const v = h[k];
  if (typeof v !== "number" || !Number.isInteger(v) || v < 0) throw new Error(`Jobbet saknar heltalet '${k}'.`);
  return v;
};
const flyttal = (h: Record<string, unknown>, k: string): number => {
  const v = h[k];
  if (typeof v !== "number" || !Number.isFinite(v)) throw new Error(`Jobbet saknar talet '${k}'.`);
  return v;
};

function lasRam(magi: string, data: ArrayBuffer, vad: string): { huvud: Record<string, unknown>; start: number } {
  const b = new Uint8Array(data);
  if (b.length < 8 || String.fromCharCode(b[0] ?? 0, b[1] ?? 0, b[2] ?? 0, b[3] ?? 0) !== magi) {
    throw new Error(`${vad}: okänt format.`);
  }
  const hl = new DataView(data).getUint32(4, true);
  if (8 + hl > b.length) throw new Error(`${vad}: ogiltigt huvud.`);
  const huvud: unknown = JSON.parse(new TextDecoder().decode(b.subarray(8, 8 + hl)));
  if (!huvud || typeof huvud !== "object" || Array.isArray(huvud)) throw new Error(`${vad}: ogiltigt huvud.`);
  return { huvud: huvud as Record<string, unknown>, start: 8 + hl };
}

/** Läser jobbet som servern skrev (`luft.klientfalt.jobb_till_bytes`). */
export function tolkaLuftJobb(data: ArrayBuffer): LuftJobb {
  const { huvud: h, start } = lasRam("FLKJ", data, "Vindjobbet");
  if (h.protokoll !== LUFT_JOBBPROTOKOLL) throw new Error(`Vindjobbet har okänt protokoll '${String(h.protokoll)}'.`);
  const nx = heltal(h, "nx");
  const ny = heltal(h, "ny");
  const nz = heltal(h, "nz");
  const n = nx * ny * nz;
  const falt = new Map<string, Uint32Array | Float32Array>();
  let pos = start;
  if (!Array.isArray(h.sektioner)) throw new Error("Vindjobbet saknar sektioner.");
  for (const s of h.sektioner as Array<Record<string, unknown>>) {
    const antal = heltal(s, "antal");
    const slut = pos + antal * 4;
    if (slut > data.byteLength) throw new Error("Vindjobbet är avkortat.");
    const del = data.slice(pos, slut);
    falt.set(String(s.namn), s.typ === "u32" ? new Uint32Array(del) : new Float32Array(del));
    pos = slut;
  }
  const tab = falt.get("tab");
  const uIn = falt.get("u_in");
  const koef = falt.get("cell_koef") ?? null;
  if (!(tab instanceof Uint32Array) || tab.length !== n * 4) throw new Error("Vindjobbets tabell har fel storlek.");
  if (!(uIn instanceof Float32Array) || uIn.length !== ny * nz * 4) throw new Error("Vindjobbets inflöde har fel storlek.");
  if (koef !== null && (!(koef instanceof Float32Array) || koef.length !== n * 4)) {
    throw new Error("Vindjobbets cellkoefficienter har fel storlek.");
  }
  const jobb: LuftJobb = {
    nyckel: String(h.nyckel),
    shader_sha256: String(h.shader_sha256),
    nx,
    ny,
    nz,
    tau0: flyttal(h, "tau0"),
    cs_smag2: flyttal(h, "cs_smag2"),
    cd_dx: flyttal(h, "cd_dx"),
    n_ramp: heltal(h, "n_ramp"),
    n_medel: heltal(h, "n_medel"),
    medel_intervall_steg: heltal(h, "medel_intervall_steg"),
    kontroll_intervall_steg: heltal(h, "kontroll_intervall_steg"),
    inflodesrand: heltal(h, "inflodesrand"),
    utflodesrand: heltal(h, "utflodesrand"),
    bruk_vagg_koef: h.bruk_vagg_koef === true,
    start_profil: h.start_profil === true,
    mach_max: flyttal(h, "mach_max"),
    n_prov: heltal(h, "n_prov"),
    tab,
    cell_koef: koef,
    u_in: uIn,
  };
  if (nx < 3 || ny < 1 || nz < 2) throw new Error("Vindjobbets rutnät är för litet.");
  if (jobb.tau0 <= 0.5) throw new Error("Vindjobbet har tau0 ≤ 0,5.");
  if (jobb.n_medel <= 0 || jobb.medel_intervall_steg <= 0 || jobb.kontroll_intervall_steg <= 0) {
    throw new Error("Vindjobbet har ogiltiga stegtal.");
  }
  if (!jobb.start_profil) throw new Error("Vindjobbet kräver ett starttillstånd som webbläsaren inte räknar.");
  return jobb;
}

/** `LbmParams` (80 byte) för ett steg, i samma ordning som WGSL-strukturen. */
export function packaStegParams(jobb: LuftJobb, samla: number, provNr: number, flaggor: number): ArrayBuffer {
  const buf = new ArrayBuffer(PARAMS_BYTE);
  const u32 = new Uint32Array(buf);
  const f32 = new Float32Array(buf);
  u32[0] = jobb.nx;
  u32[1] = jobb.ny;
  u32[2] = jobb.nz;
  u32[3] = 0;
  f32[4] = jobb.tau0;
  f32[5] = jobb.cs_smag2;
  f32[6] = jobb.cd_dx;
  u32[7] = samla >>> 0;
  u32[8] = provNr >>> 0;
  u32[9] = jobb.inflodesrand;
  u32[10] = jobb.utflodesrand;
  u32[11] = 0;
  u32[12] = jobb.bruk_vagg_koef ? 1 : 0;
  u32[13] = 0;
  u32[17] = (flaggor | (jobb.cell_koef ? FLAGGA_KOEF : 0)) >>> 0;
  return buf;
}

/**
 * Uniformerna för stegen `steg0 … steg0 + antal − 1` (ett block om 256 byte per steg) och
 * antalet prov efter sista steget. Sista steget i satsen skriver `u_ut` för kontrollen.
 */
export function packaSats(
  jobb: LuftJobb,
  steg0: number,
  antal: number,
  provFore: number,
): { data: Uint8Array; prov: number } {
  const data = new Uint8Array(antal * UNIFORM_STEG_BYTE);
  let prov = provFore;
  for (let i = 0; i < antal; i += 1) {
    const n = steg0 + i;
    const samla = n >= jobb.n_ramp && (n - jobb.n_ramp) % jobb.medel_intervall_steg === 0 ? 1 : 0;
    if (samla) prov += 1;
    const flaggor = (n === 0 ? FLAGGA_FORSTA : 0) | (i === antal - 1 ? FLAGGA_SKRIV_U : 0);
    data.set(new Uint8Array(packaStegParams(jobb, samla, prov, flaggor)), i * UNIFORM_STEG_BYTE);
  }
  return { data, prov };
}

/** Grafikminnet jobbet behöver (byte) och den största enskilda bufferten. */
export function luftMinne(jobb: Pick<LuftJobb, "nx" | "ny" | "nz">): { totalt: number; storst: number } {
  const n = jobb.nx * jobb.ny * jobb.nz;
  const f = 19 * n * 4;
  // två f-fält, tabell, koefficienter, u_ut, två ackumulatorer och en läsbuffert
  return { totalt: 2 * f + 6 * n * 16, storst: f };
}

export interface LuftFramsteg {
  steg: number;
  steg_totalt: number;
  mlups: number;
  max_mach: number;
}

export interface LuftKorVal {
  /** Anropas efter varje sats. */
  framsteg?: (f: LuftFramsteg) => void;
  /** Sant avbryter körningen (kastar `Error("Avbruten.")`). */
  avbruten?: () => boolean;
  /** Minsta tid mellan kontrollerna av Mach och NaN (ms). Sista satsen kontrolleras alltid. */
  kontrollMs?: number;
  nu?: () => number;
}

async function lasBuffert(enhet: LuftEnhet, kalla: LuftBuffert, las: LuftBuffert, byte: number): Promise<Float32Array> {
  const enc = enhet.createCommandEncoder();
  enc.copyBufferToBuffer(kalla, 0, las, 0, byte);
  enhet.queue.submit([enc.finish()]);
  await las.mapAsync(MAP_MODE_READ);
  const ut = new Float32Array(las.getMappedRange().slice(0));
  las.unmap();
  return ut;
}

/**
 * Kör hela jobbet på grafikkortet och returnerar medelvärdena. Kastar vid divergens (NaN eller
 * för högt Machtal), förlorad enhet, valideringsfel eller avbrott. Alla buffertar frigörs.
 */
export async function korLuftJobb(
  enhet: LuftEnhet,
  shaderKod: string,
  jobb: LuftJobb,
  val: LuftKorVal = {},
): Promise<LuftFalt> {
  const nu = val.nu ?? ((): number => performance.now());
  const { nx, ny, nz } = jobb;
  const n = nx * ny * nz;
  const totalt = jobb.n_ramp + jobb.n_medel;
  let forlorad: string | null = null;
  void enhet.lost?.then((info) => {
    forlorad = info?.message || info?.reason || "okänd orsak";
  });
  const buffrar: LuftBuffert[] = [];
  const ny_ = (size: number, usage: number): LuftBuffert => {
    const b = enhet.createBuffer({ size, usage });
    buffrar.push(b);
    return b;
  };
  enhet.pushErrorScope?.("validation");
  enhet.pushErrorScope?.("out-of-memory");
  let kastat: unknown = null;
  let resultat: LuftFalt | null = null;
  try {
    const modul = enhet.createShaderModule({ code: shaderKod });
    const lager = (poster: Array<[number, Bufferttyp, boolean]>): unknown =>
      enhet.createBindGroupLayout({
        entries: poster.map(([binding, type, dyn]) => ({
          binding,
          visibility: STAGE_COMPUTE,
          buffer: { type, hasDynamicOffset: dyn },
        })),
      });
    const bglSteg = lager([
      [0, "uniform", true],
      [3, "read-only-storage", false],
      [4, "storage", false],
      [5, "storage", false],
      [6, "storage", false],
      [11, "read-only-storage", false],
      [12, "read-only-storage", false],
      [13, "read-only-storage", false],
      [14, "storage", false],
    ]);
    const bglInit = lager([
      [0, "uniform", true],
      [4, "storage", false],
      [11, "read-only-storage", false],
      [12, "read-only-storage", false],
    ]);
    const pipe = (bgl: unknown, entryPoint: string): unknown =>
      enhet.createComputePipeline({
        layout: enhet.createPipelineLayout({ bindGroupLayouts: [bgl] }),
        compute: { module: modul, entryPoint },
      });
    const pipeSteg = pipe(bglSteg, "steg");
    const pipeInit = pipe(bglInit, "initiera");

    const sats = Math.max(1, jobb.kontroll_intervall_steg);
    const bufParams = ny_(sats * UNIFORM_STEG_BYTE, USAGE_UNIFORM | USAGE_COPY_DST);
    const bufTab = ny_(n * 16, USAGE_STORAGE | USAGE_COPY_DST);
    const bufKoef = ny_(jobb.cell_koef ? n * 16 : 16, USAGE_STORAGE | USAGE_COPY_DST);
    const bufF = [ny_(19 * n * 4, USAGE_STORAGE), ny_(19 * n * 4, USAGE_STORAGE)] as const;
    const bufUUt = ny_(n * 16, USAGE_STORAGE | USAGE_COPY_SRC);
    const bufAccU = ny_(n * 16, USAGE_STORAGE | USAGE_COPY_SRC);
    const bufAccB = ny_(n * 16, USAGE_STORAGE | USAGE_COPY_SRC);
    const bufUIn = ny_(ny * nz * 16, USAGE_STORAGE | USAGE_COPY_DST);
    const bufLas = ny_(n * 16, USAGE_MAP_READ | USAGE_COPY_DST);
    enhet.queue.writeBuffer(bufTab, 0, jobb.tab);
    if (jobb.cell_koef) enhet.queue.writeBuffer(bufKoef, 0, jobb.cell_koef);
    enhet.queue.writeBuffer(bufUIn, 0, jobb.u_in);

    const p0 = { buffer: bufParams, offset: 0, size: PARAMS_BYTE };
    const bindSteg = (kalla: LuftBuffert, mal: LuftBuffert): unknown =>
      enhet.createBindGroup({
        layout: bglSteg,
        entries: [
          { binding: 0, resource: p0 },
          { binding: 3, resource: { buffer: kalla } },
          { binding: 4, resource: { buffer: mal } },
          { binding: 5, resource: { buffer: bufUUt } },
          { binding: 6, resource: { buffer: bufAccU } },
          { binding: 11, resource: { buffer: bufUIn } },
          { binding: 12, resource: { buffer: bufTab } },
          { binding: 13, resource: { buffer: bufKoef } },
          { binding: 14, resource: { buffer: bufAccB } },
        ],
      });
    const bgSteg = [bindSteg(bufF[0], bufF[1]), bindSteg(bufF[1], bufF[0])] as const;
    const bgInit = enhet.createBindGroup({
      layout: bglInit,
      entries: [
        { binding: 0, resource: p0 },
        { binding: 4, resource: { buffer: bufF[0] } },
        { binding: 11, resource: { buffer: bufUIn } },
        { binding: 12, resource: { buffer: bufTab } },
      ],
    });
    const wg: [number, number, number] = [Math.ceil(nx / 4), Math.ceil(ny / 4), Math.ceil(nz / 4)];

    // Starttillståndet (jämvikt med inflödesprofilen) räknas på grafikkortet.
    enhet.queue.writeBuffer(bufParams, 0, new Uint8Array(packaStegParams(jobb, 0, 0, 0)));
    {
      const enc = enhet.createCommandEncoder();
      const pass = enc.beginComputePass();
      pass.setPipeline(pipeInit);
      pass.setBindGroup(0, bgInit, [0]);
      pass.dispatchWorkgroups(...wg);
      pass.end();
      enhet.queue.submit([enc.finish()]);
    }

    const t0 = nu();
    const kontrollMs = val.kontrollMs ?? 1500;
    let senastKontroll = t0;
    let prov = 0;
    let maxMach = 0;
    let tauMin = Number.POSITIVE_INFINITY;
    let steg = 0;
    while (steg < totalt) {
      if (forlorad !== null) throw new Error(`Grafikkortet tappades under beräkningen (${forlorad}).`);
      if (val.avbruten?.()) throw new Error("Avbruten.");
      const k = Math.min(sats, totalt - steg);
      const packad = packaSats(jobb, steg, k, prov);
      prov = packad.prov;
      enhet.queue.writeBuffer(bufParams, 0, packad.data);
      const enc = enhet.createCommandEncoder();
      const pass = enc.beginComputePass();
      pass.setPipeline(pipeSteg);
      for (let i = 0; i < k; i += 1) {
        pass.setBindGroup(0, bgSteg[(steg + i) % 2], [i * UNIFORM_STEG_BYTE]);
        pass.dispatchWorkgroups(...wg);
      }
      pass.end();
      enhet.queue.submit([enc.finish()]);
      steg += k;
      const sista = steg >= totalt;
      if (sista || nu() - senastKontroll >= kontrollMs) {
        // Kontrollen läser hastigheten efter satsens sista steg (väntar också in grafikkortet).
        const u = await lasBuffert(enhet, bufUUt, bufLas, n * 16);
        let usqMax = 0;
        let nutMin = Number.POSITIVE_INFINITY;
        for (let i = 0; i < n; i += 1) {
          const b = 4 * i;
          const ux = u[b] as number;
          const uy = u[b + 1] as number;
          const uz = u[b + 2] as number;
          const nut = u[b + 3] as number;
          const usq = ux * ux + uy * uy + uz * uz;
          if (!(usq < Number.POSITIVE_INFINITY) || !(nut < Number.POSITIVE_INFINITY)) {
            throw new Error(`Vindberäkningen har divergerat (NaN/Inf efter steg ${steg}).`);
          }
          if (usq > usqMax) usqMax = usq;
          if (nut < nutMin) nutMin = nut;
        }
        const mach = Math.sqrt(usqMax) * Math.sqrt(3);
        maxMach = Math.max(maxMach, mach);
        tauMin = Math.min(tauMin, jobb.tau0 + 3 * nutMin);
        if (mach > jobb.mach_max) {
          throw new Error(`Vindberäkningen är instabil (Machtal ${mach.toFixed(3)} efter steg ${steg}).`);
        }
        senastKontroll = nu();
      } else {
        await enhet.queue.onSubmittedWorkDone?.();
      }
      const tid = Math.max(nu() - t0, 1e-3) / 1000;
      val.framsteg?.({ steg, steg_totalt: totalt, mlups: (n * steg) / tid / 1e6, max_mach: maxMach });
    }
    if (prov !== jobb.n_prov) throw new Error("Antalet prov i medelvärdet stämmer inte med jobbet.");
    const medel = await lasBuffert(enhet, bufAccU, bufLas, n * 16);
    const accB = await lasBuffert(enhet, bufAccB, bufLas, n * 16);
    const tidS = Math.max(nu() - t0, 1e-3) / 1000;
    const varSumma = new Float32Array(n);
    const uhVarSumma = new Float32Array(n);
    for (let i = 0; i < n; i += 1) {
      varSumma[i] = accB[4 * i] as number;
      uhVarSumma[i] = accB[4 * i + 2] as number;
    }
    resultat = {
      medel,
      var_summa: varSumma,
      uh_var_summa: uhVarSumma,
      n_prov: prov,
      max_mach: maxMach,
      tau_min: tauMin,
      tid_s: tidS,
      mlups: (n * totalt) / tidS / 1e6,
    };
  } catch (e) {
    kastat = e;
  } finally {
    for (const b of buffrar) b.destroy();
  }
  const minnesfel = enhet.popErrorScope ? await enhet.popErrorScope() : null;
  const fel = enhet.popErrorScope ? await enhet.popErrorScope() : null;
  if (minnesfel) throw new Error(`Grafikkortets minne räckte inte: ${minnesfel.message ?? "okänt fel"}`);
  if (fel) throw new Error(`WebGPU-valideringsfel: ${fel.message ?? "okänt fel"}`);
  if (kastat !== null) throw kastat;
  if (forlorad !== null) throw new Error(`Grafikkortet tappades under beräkningen (${String(forlorad)}).`);
  return resultat as LuftFalt;
}

/** Uppladdningen till servern (`luft.klientfalt.tolka_falt` läser den): huvud och tre fält. */
export function packaLuftFalt(
  jobb: Pick<LuftJobb, "nyckel" | "shader_sha256">,
  falt: LuftFalt,
  gpu: Record<string, string>,
): Uint8Array {
  const huvud = new TextEncoder().encode(
    JSON.stringify({
      format: LUFT_FALTFORMAT,
      nyckel: jobb.nyckel,
      shader_sha256: jobb.shader_sha256,
      n_prov: falt.n_prov,
      max_mach: falt.max_mach,
      tau_min: falt.tau_min,
      tid_s: falt.tid_s,
      gpu,
    }),
  );
  const hl = huvud.length + ((4 - (huvud.length % 4)) % 4);
  const delar = [falt.medel, falt.var_summa, falt.uh_var_summa];
  const ut = new Uint8Array(8 + hl + delar.reduce((s, d) => s + d.byteLength, 0));
  ut.set([0x46, 0x4c, 0x4b, 0x46], 0); // "FLKF"
  new DataView(ut.buffer).setUint32(4, hl, true);
  ut.fill(0x20, 8, 8 + hl);
  ut.set(huvud, 8);
  let pos = 8 + hl;
  for (const d of delar) {
    ut.set(new Uint8Array(d.buffer, d.byteOffset, d.byteLength), pos);
    pos += d.byteLength;
  }
  return ut;
}

// ---------------------------------------------------------------- hela flödet för en plan

/** Ett jobb i serverns plan (`POST …/luft/webgpu/plan` eller `…/forbered`). */
export interface LuftPlanJobb {
  nyckel: string;
  riktning_grad: number;
  nx: number;
  ny: number;
  nz: number;
  celler: number;
  steg: number;
  klar: boolean;
}

export interface LuftPlan {
  shader_sha256: string;
  jobb: LuftPlanJobb[];
  antal: number;
  aterstar: number;
  vind?: string;
}

export interface LuftVindFramsteg {
  /** 1-baserat nummer bland jobben som räknas nu, och hur många som räknas totalt. */
  jobb: number;
  jobb_totalt: number;
  riktning_grad: number;
  /** "hamtar" | "raknar" | "laddar_upp". */
  skede: "hamtar" | "raknar" | "laddar_upp";
  andel: number;
  mlups: number | null;
}

export interface LuftVindBeroenden {
  shaderKod: string;
  shaderSha256: string;
  /** Skapar en enhet som rymmer `storstaBuffert` byte; svarar också med grafikkortets namn. */
  skapaEnhet: (storstaBuffert: number) => Promise<{ enhet: LuftEnhet; gpu: Record<string, string> }>;
  hamtaJobb: (nyckel: string) => Promise<ArrayBuffer>;
  laddaUpp: (nyckel: string, data: Uint8Array) => Promise<unknown>;
}

export interface LuftVindUtfall {
  raknade: number;
  celluppdateringar: number;
  tid_s: number;
  /** Medel över de räknade jobben (miljoner celluppdateringar per sekund), eller null. */
  mlups: number | null;
  gpu: Record<string, string>;
}

/** Texten som visas medan vinden räknas. */
export function luftVindText(f: LuftVindFramsteg): string {
  const rikt = `vindriktning ${f.jobb} av ${f.jobb_totalt} (${Math.round(f.riktning_grad)}°)`;
  if (f.skede === "hamtar") return `Räknar vinden på den här datorn: hämtar ${rikt} …`;
  if (f.skede === "laddar_upp") return `Räknar vinden på den här datorn: sparar ${rikt} …`;
  const fart = f.mlups !== null ? `, ${Math.round(f.mlups)} miljoner celler/s` : "";
  return `Räknar vinden på den här datorn: ${rikt}, ${Math.round(100 * f.andel)} %${fart}`;
}

/**
 * Räknar planens återstående vindfält ett i taget och laddar upp dem. Kastar med svensk text
 * om webbläsarens beräkningskärna inte är serverns, om grafikkortet inte räcker eller om en
 * körning divergerar. Redan uppladdade fält ligger kvar: nästa försök fortsätter där det slutade.
 */
export async function raknaVindfalt(
  b: LuftVindBeroenden,
  plan: LuftPlan,
  val: { framsteg?: (f: LuftVindFramsteg) => void; avbruten?: () => boolean } = {},
): Promise<LuftVindUtfall> {
  const kvar = plan.jobb.filter((j) => !j.klar);
  const utfall: LuftVindUtfall = { raknade: 0, celluppdateringar: 0, tid_s: 0, mlups: null, gpu: {} };
  if (kvar.length === 0) return utfall;
  if (plan.shader_sha256 !== b.shaderSha256) {
    throw new Error(
      "Webbsidans beräkningskärna är inte samma version som serverns. Ladda om sidan och räkna igen.",
    );
  }
  const storst = Math.max(...kvar.map((j) => luftMinne(j).storst));
  const { enhet, gpu } = await b.skapaEnhet(storst);
  utfall.gpu = gpu;
  try {
    for (const [i, post] of kvar.entries()) {
      const grund = { jobb: i + 1, jobb_totalt: kvar.length, riktning_grad: post.riktning_grad };
      val.framsteg?.({ ...grund, skede: "hamtar", andel: 0, mlups: null });
      const jobb = tolkaLuftJobb(await b.hamtaJobb(post.nyckel));
      if (jobb.nyckel !== post.nyckel || jobb.shader_sha256 !== b.shaderSha256) {
        throw new Error("Vindjobbet från servern stämmer inte med planen. Ladda om sidan och räkna igen.");
      }
      const falt = await korLuftJobb(enhet, b.shaderKod, jobb, {
        avbruten: val.avbruten,
        framsteg: (f) =>
          val.framsteg?.({ ...grund, skede: "raknar", andel: f.steg / f.steg_totalt, mlups: f.mlups }),
      });
      val.framsteg?.({ ...grund, skede: "laddar_upp", andel: 1, mlups: falt.mlups });
      await b.laddaUpp(post.nyckel, packaLuftFalt(jobb, falt, gpu));
      utfall.raknade += 1;
      utfall.celluppdateringar += jobb.nx * jobb.ny * jobb.nz * (jobb.n_ramp + jobb.n_medel);
      utfall.tid_s += falt.tid_s;
    }
  } finally {
    enhet.destroy();
  }
  utfall.mlups = utfall.tid_s > 0 ? utfall.celluppdateringar / utfall.tid_s / 1e6 : null;
  return utfall;
}
