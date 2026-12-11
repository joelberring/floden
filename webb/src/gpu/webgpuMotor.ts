/*
 * WebGPU-beräkningsmotor i webbläsaren (Pass 4, se `docs/WEBGPU-ARKITEKTUR.md`).
 *
 * Kör Flodens WGSL compute shaders lokalt på användarens GPU i f32 för interaktivt
 * skissläge (0 kr moln-GPU). Om `navigator.gpu` saknas returnerar `skapa()` null så att
 * klienten automatiskt faller tillbaka på servern. Formella rapporter räknas alltid i f64
 * på servern och märks aldrig som `klient_webgpu_f32`.
 *
 * Dagsljusmotorns rena delar (riktningar, pass, referens på processorn) ligger i
 * `dagsljusLayout.ts`; gränssnitt, flaggor och felkontroll i `gpuGemensam.ts`.
 */

import dagsljusShaderKod from "./shaders/dagsljus_horisont.wgsl?raw";
import { medFelkontroll } from "./gpuGemensam";
import type { GpuDeviceLike, GpuNavigatorLike } from "./gpuGemensam";
import { enhetensMaxBuffert, korDagsljusPaEnhet, normaliseraFonster, packaDagsljusParams } from "./dagsljusLayout";
import type {
  DagsljusFonster,
  DagsljusGpuIndata,
  DagsljusGpuResultat,
  DagsljusKorAlternativ,
  EnhetsTillstand,
  SolPunktGpu,
} from "./dagsljusLayout";

export {
  BERAKNINGSPLATS_WEBGPU,
  MAP_MODE_READ,
  USAGE_COPY_DST,
  USAGE_COPY_SRC,
  USAGE_MAP_READ,
  USAGE_STORAGE,
  USAGE_UNIFORM,
  medFelkontroll,
} from "./gpuGemensam";
export type { GpuBufferLike, GpuDeviceLike, GpuNavigatorLike } from "./gpuGemensam";
export { normaliseraFonster, packaDagsljusParams };
export type { DagsljusFonster, DagsljusGpuIndata, DagsljusGpuResultat, DagsljusKorAlternativ, SolPunktGpu };

/** True om webbläsaren exponerar WebGPU (`navigator.gpu`). */
export function harWebGpu(): boolean {
  if (typeof navigator === "undefined") return false;
  return Boolean((navigator as unknown as GpuNavigatorLike).gpu);
}

/** Ärlig statusrad för användaren om lokal WebGPU (f32 skiss) vs server (f64). */
export function webGpuSkissStatus(): { tillganglig: boolean; beskrivning: string } {
  if (harWebGpu()) {
    return {
      tillganglig: true,
      beskrivning: "WebGPU tillgänglig lokalt (f32 skissläge) · formella resultat räknas i f64 på servern.",
    };
  }
  return {
    tillganglig: false,
    beskrivning: "WebGPU saknas i webbläsaren · alla beräkningar körs deterministiskt i f64 på servern.",
  };
}

/** WebGPU-motor för interaktiv dagsljusberäkning (SVF + soltimmar) i f32. */
export class WebGpuDagsljusMotor {
  private readonly device: GpuDeviceLike;
  private readonly pipeline: { getBindGroupLayout(index: number): unknown };
  private readonly tillstand: EnhetsTillstand = { forlorad: null };

  private constructor(
    device: GpuDeviceLike,
    pipeline: { getBindGroupLayout(index: number): unknown },
  ) {
    this.device = device;
    this.pipeline = pipeline;
    void device.lost?.then((info) => {
      this.tillstand.forlorad = info?.message || info?.reason || "okänd orsak";
    });
  }

  /** Initierar WebGPU-enhet och kompilerar `dagsljus_horisont.wgsl`; null om WebGPU saknas. */
  static async skapa(shaderKod: string = dagsljusShaderKod): Promise<WebGpuDagsljusMotor | null> {
    if (!harWebGpu()) return null;
    const gpu = (navigator as unknown as GpuNavigatorLike).gpu;
    if (!gpu) return null;
    const adapter = await gpu.requestAdapter();
    if (!adapter) return null;
    const device = await adapter.requestDevice();
    const pipeline = await medFelkontroll(device, async () => {
      const modul = device.createShaderModule({ code: shaderKod });
      return device.createComputePipeline({
        layout: "auto",
        compute: { module: modul, entryPoint: "berakna_svf_och_soltimmar" },
      });
    });
    return new WebGpuDagsljusMotor(device, pipeline);
  }

  /** Största buffert (byte) som enheten tar emot: det som avgör om ett fält ryms. */
  maxBuffertByte(): number {
    return enhetensMaxBuffert(this.device);
  }

  /** Enhetens gränser (de som gäller för körningen, inte adapterns), för visning. */
  granser(): Record<string, number> {
    const ut: Record<string, number> = {};
    for (const namn of ["maxStorageBufferBindingSize", "maxBufferSize", "maxComputeWorkgroupsPerDimension"]) {
      const v = this.device.limits?.[namn];
      if (typeof v === "number") ut[namn] = v;
    }
    return ut;
  }

  /** Förlorad enhet (text), eller null. */
  forlorad(): string | null {
    return this.tillstand.forlorad;
  }

  /**
   * Kör SVF + direkta soltimmar på GPU i pass och returnerar f32-fält utan kvarlämnat VRAM.
   * Alla buffertar frigörs i `finally {}` i `korDagsljusPaEnhet` (`.destroy()`).
   */
  async korSvfOchSoltimmar(
    indata: DagsljusGpuIndata,
    alt: DagsljusKorAlternativ = {},
  ): Promise<DagsljusGpuResultat> {
    return korDagsljusPaEnhet(this.device, this.pipeline, indata, this.tillstand, alt);
  }

  /** Frigör WebGPU-enheten vid avmontering. */
  avsluta(): void {
    this.device.destroy();
  }
}
