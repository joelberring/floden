/*
 * Gemensamt för WebGPU-motorerna: minimala gränssnitt, flaggor och felkontroll. Utan WGSL-import,
 * så att motorernas rena delar går att testa med `node --test` mot en låtsasenhet.
 */

export const BERAKNINGSPLATS_WEBGPU = "klient_webgpu_f32" as const;

// Minimala WebGPU-gränssnitt så att `tsc --noEmit` fungerar utan `@webgpu/types`.
export interface GpuBufferLike {
  mapAsync(mode: number): Promise<void>;
  getMappedRange(): ArrayBuffer;
  unmap(): void;
  destroy(): void;
}
export interface GpuDeviceLike {
  createShaderModule(desc: { code: string }): unknown;
  createComputePipeline(desc: {
    layout: "auto";
    compute: { module: unknown; entryPoint: string };
  }): { getBindGroupLayout(index: number): unknown };
  createBuffer(desc: { size: number; usage: number }): GpuBufferLike;
  createBindGroup(desc: {
    layout: unknown;
    entries: Array<{ binding: number; resource: { buffer: GpuBufferLike } }>;
  }): unknown;
  createCommandEncoder(): {
    beginComputePass(): {
      setPipeline(p: unknown): void;
      setBindGroup(index: number, bg: unknown): void;
      dispatchWorkgroups(x: number, y?: number, z?: number): void;
      end(): void;
    };
    copyBufferToBuffer(
      src: GpuBufferLike,
      srcOffset: number,
      dst: GpuBufferLike,
      dstOffset: number,
      size: number,
    ): void;
    finish(): unknown;
  };
  queue: {
    writeBuffer(buffer: GpuBufferLike, offset: number, data: ArrayBufferView): void;
    submit(cmds: unknown[]): void;
    /** Löses när allt inskickat arbete är klart (valfri i typen för äldre låtsasenheter). */
    onSubmittedWorkDone?(): Promise<unknown>;
  };
  destroy(): void;
  /** Enhetens gränser (det som gäller, inte adapterns). Valfri i typen. */
  limits?: Record<string, unknown>;
  /** Löses om enheten förloras (drivrutinen återställd, för lång körning, flikbyte på vissa system). */
  lost?: Promise<{ reason?: string; message?: string }>;
  /** Felomfång (valfria i typen så att äldre implementationer och tester utan dem fungerar). */
  pushErrorScope?(filter: "validation" | "out-of-memory" | "internal"): void;
  popErrorScope?(): Promise<{ message?: string } | null>;
}
export interface GpuNavigatorLike {
  gpu?: {
    requestAdapter(): Promise<{ requestDevice(): Promise<GpuDeviceLike> } | null>;
  };
}

// WebGPU standardflaggor (GPUBufferUsage & GPUMapMode)
export const USAGE_MAP_READ = 0x0001;
export const USAGE_COPY_SRC = 0x0004;
export const USAGE_COPY_DST = 0x0008;
export const USAGE_UNIFORM = 0x0040;
export const USAGE_STORAGE = 0x0080;
export const MAP_MODE_READ = 0x0001;

/**
 * Kör `arbete` i ett valideringsomfång och gör WebGPU:s tysta valideringsfel (felaktig WGSL,
 * fel bindgrupp, felaktig buffertanvändning) till ett riktigt undantag. Utan detta kan ett
 * misslyckat pipeline-bygge ge tomma resultat eller bara ett meddelande i konsolen.
 * Med `minne = true` fångas också slut på grafikminne.
 */
export async function medFelkontroll<T>(
  device: GpuDeviceLike,
  arbete: () => Promise<T>,
  minne = false,
): Promise<T> {
  device.pushErrorScope?.("validation");
  if (minne) device.pushErrorScope?.("out-of-memory");
  let resultat: T | undefined;
  let kastat: unknown = null;
  try {
    resultat = await arbete();
  } catch (e) {
    kastat = e;
  }
  const minnesfel = minne && device.popErrorScope ? await device.popErrorScope() : null;
  const fel = device.popErrorScope ? await device.popErrorScope() : null;
  if (minnesfel) throw new Error(`Grafikkortets minne räckte inte: ${minnesfel.message ?? "okänt fel"}`);
  if (fel) throw new Error(`WebGPU-valideringsfel: ${fel.message ?? "okänt fel"}`);
  if (kastat !== null) throw kastat;
  return resultat as T;
}
