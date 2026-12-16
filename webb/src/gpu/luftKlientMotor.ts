/*
 * Webbläsarens del av vind räknad lokalt (KL3/v1): WebGPU-enheten, serveranropen och gzip.
 * Det rena (jobbformat, GPU-loop, flödet för en plan) ligger i `luftKlient.ts`.
 */

import luftShaderKod from "./shaders/luft_lbm_d3q19.wgsl?raw";
import { ApiFel, lasJson } from "../api.ts";
import { csrfHuvud } from "../konto.ts";
import { luftVindText, raknaVindfalt } from "./luftKlient.ts";
import type { LuftEnhet, LuftPlan, LuftVindFramsteg, LuftVindUtfall } from "./luftKlient.ts";

export type { LuftPlan, LuftVindFramsteg, LuftVindUtfall };
export { luftVindText };

export type LuftVind = "server" | "klient";

export interface LuftVindLage {
  vind: LuftVind;
  berakningsplats: string;
  shader_sha256: string;
  max_celler: number;
}

interface GpuAdapterLik {
  limits?: Record<string, unknown>;
  info?: Record<string, unknown>;
  requestDevice(desc?: { requiredLimits?: Record<string, number> }): Promise<LuftEnhet>;
}
interface GpuLik {
  requestAdapter(val?: { powerPreference?: "high-performance" | "low-power" }): Promise<GpuAdapterLik | null>;
}

const bas = (projekt: string): string => `/api/projekt/${encodeURIComponent(projekt)}/luft/webgpu`;
const post = <T>(url: string, kropp: unknown): Promise<T> =>
  lasJson<T>(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(kropp) });

/** True om webbläsaren har WebGPU. */
export function harLuftWebGpu(): boolean {
  return typeof navigator !== "undefined" && Boolean((navigator as unknown as { gpu?: GpuLik }).gpu);
}

export const hamtaLuftVindLage = (projekt: string): Promise<LuftVindLage> => lasJson<LuftVindLage>(bas(projekt));

export const sattLuftVind = (projekt: string, vind: LuftVind): Promise<LuftVindLage> =>
  post<LuftVindLage>(`${bas(projekt)}/vind`, { vind });

/** Skriver luftfrågan som körningen kommer att göra och svarar med planen för vindfälten. */
export const forberedLuftVind = (projekt: string, slug: string | null, analyser: string[]): Promise<LuftPlan> =>
  post<LuftPlan>(`${bas(projekt)}/forbered`, { analyser, ...(slug !== null ? { slug } : {}) });

async function sha256Hex(text: string): Promise<string> {
  const d = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(d)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function gzip(data: Uint8Array): Promise<{ kropp: Uint8Array; gzip: boolean }> {
  if (typeof CompressionStream === "undefined") return { kropp: data, gzip: false };
  const strom = new Blob([data as unknown as BlobPart]).stream().pipeThrough(new CompressionStream("gzip"));
  return { kropp: new Uint8Array(await new Response(strom).arrayBuffer()), gzip: true };
}

async function felFranSvar(svar: Response): Promise<ApiFel> {
  let text = `API-fel HTTP ${svar.status}`;
  try {
    const d = (await svar.json()) as { fel?: unknown };
    if (typeof d.fel === "string") text = d.fel;
  } catch {
    // behåll statusraden
  }
  return new ApiFel(text, svar.status);
}

async function skapaEnhet(storstaBuffert: number): Promise<{ enhet: LuftEnhet; gpu: Record<string, string> }> {
  const gpu = (navigator as unknown as { gpu?: GpuLik }).gpu;
  if (!gpu) throw new Error("Webbläsaren har inte WebGPU. Använd en aktuell Chrome, Edge eller Safari, eller räkna vinden på servern.");
  const adapter = (await gpu.requestAdapter({ powerPreference: "high-performance" })) ?? (await gpu.requestAdapter());
  if (!adapter) throw new Error("Hittade inget grafikkort för WebGPU på den här datorn.");
  const krav: Record<string, number> = {};
  for (const namn of ["maxStorageBufferBindingSize", "maxBufferSize"]) {
    const tak = adapter.limits?.[namn];
    if (typeof tak === "number" && tak < storstaBuffert) {
      throw new Error(
        `Grafikkortet rymmer inte beräkningen (behöver en buffert på ${Math.ceil(storstaBuffert / 2 ** 20)} MB, ` +
          `gränsen är ${Math.floor(tak / 2 ** 20)} MB). Välj större celler eller räkna vinden på servern.`,
      );
    }
    krav[namn] = storstaBuffert;
  }
  const enhet = await adapter.requestDevice({ requiredLimits: krav });
  const info: Record<string, string> = {};
  for (const k of ["vendor", "architecture", "device", "description"]) {
    const v = adapter.info?.[k];
    if (typeof v === "string" && v) info[k] = v;
  }
  return { enhet, gpu: info };
}

/**
 * Räknar de vindfält som återstår i planen på den här datorns grafikkort och laddar upp dem.
 * Projektets data lämnar inte servern till någon annan än den inloggade användaren.
 */
export async function raknaLuftVind(
  projekt: string,
  plan: LuftPlan,
  val: { framsteg?: (f: LuftVindFramsteg) => void; avbruten?: () => boolean } = {},
): Promise<LuftVindUtfall> {
  const shaderSha256 = await sha256Hex(luftShaderKod);
  return raknaVindfalt(
    {
      shaderKod: luftShaderKod,
      shaderSha256,
      skapaEnhet,
      hamtaJobb: async (nyckel) => {
        const svar = await fetch(`${bas(projekt)}/jobb/${nyckel}`, { credentials: "same-origin" });
        if (!svar.ok) throw await felFranSvar(svar);
        return svar.arrayBuffer();
      },
      laddaUpp: async (nyckel, data) => {
        const { kropp } = await gzip(data);
        const svar = await fetch(`${bas(projekt)}/jobb/${nyckel}`, {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/octet-stream", ...csrfHuvud(document.cookie) },
          body: kropp as unknown as BodyInit,
        });
        if (!svar.ok) throw await felFranSvar(svar);
      },
    },
    plan,
    val,
  );
}

/**
 * Hela förarbetet före `kor` när projektets vind räknas i webbläsaren: förbered frågan, räkna
 * det som saknas och ladda upp. Gör ingenting när vinden räknas på servern eller allt är klart.
 */
export async function forberedOchRaknaLuftVind(
  projekt: string,
  slug: string | null,
  analyser: string[],
  framsteg: (text: string) => void,
): Promise<LuftVindUtfall | null> {
  const plan = await forberedLuftVind(projekt, slug, analyser);
  if (plan.vind !== "klient" || plan.aterstar === 0) return null;
  return raknaLuftVind(projekt, plan, { framsteg: (f) => framsteg(luftVindText(f)) });
}
