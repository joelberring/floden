/*
 * WebGPU-motor för `luft_lbm_d3q19.wgsl` (3D D3Q19 reguljariserad BGK + Smagorinsky LES, f32).
 */

import luftShaderKod from "./shaders/luft_lbm_d3q19.wgsl?raw";
import { harWebGpu, medFelkontroll } from "./webgpuMotor";
import type { GpuDeviceLike, GpuNavigatorLike } from "./webgpuMotor";
import {
  LUFT_BINDNINGAR,
  byggLuftPipelines,
  kontrolleraLuftIndata,
  korLuftLbm,
  packaLuftParams,
} from "./luftLayout";
import type { LuftEntry, LuftGpuIndata, LuftGpuResultat } from "./luftLayout";

export { LUFT_BINDNINGAR, kontrolleraLuftIndata, packaLuftParams };
export type { LuftEntry, LuftGpuIndata, LuftGpuResultat };

export class WebGpuLuftMotor {
  private readonly device: GpuDeviceLike;
  private readonly pipelines: Record<LuftEntry, { getBindGroupLayout(index: number): unknown }>;

  private constructor(
    device: GpuDeviceLike,
    pipelines: Record<LuftEntry, { getBindGroupLayout(index: number): unknown }>,
  ) {
    this.device = device;
    this.pipelines = pipelines;
  }

  static async skapa(shaderKod: string = luftShaderKod): Promise<WebGpuLuftMotor | null> {
    if (!harWebGpu()) return null;
    const gpu = (navigator as unknown as GpuNavigatorLike).gpu;
    if (!gpu) return null;
    const adapter = await gpu.requestAdapter();
    if (!adapter) return null;
    const device = await adapter.requestDevice();
    const pipelines = await medFelkontroll(device, async () =>
      byggLuftPipelines(device, shaderKod),
    );
    return new WebGpuLuftMotor(device, pipelines);
  }

  async kor(ind: LuftGpuIndata): Promise<LuftGpuResultat> {
    return korLuftLbm(this.device, this.pipelines, ind);
  }

  avsluta(): void {
    this.device.destroy();
  }
}
