/*
 * 3D-fasadbuller utan Three.js-beroenden:
 * - Tolkar `fasad_buller.geojson` (SWEREF 99 18 00 EPSG:3011 + RH 2000) och valfri `tyst_sida`,
 * - Delar samma 9-stegs färgblindsäkra bullerskala (`#DCEBE6` .. `#511428`) via `vy3d/farger.ts`,
 * - Filtrerar per våning (`Alla våningar` / `Plan 1..N`) och växlar mellan `L_Aeq` och `L_AFmax`
 *   med exakt 1:1-indexering mellan buffert och `urval` för 3D-raycasting,
 * - Formaterar hovringstext med svensk sifferform (`tal.ts`) och säker `null`/`—`-hantering.
 */
import type { Teckenforklaring } from "../fragor-typer.ts";
import { formatera } from "../tal.ts";
import { punktFarger } from "./farger.ts";
import { tillScen, type Origo } from "./koord.ts";

export type BullerMatt = "laeq" | "lafmax";

export interface BullerTystSidaVaning {
  byggnad_id: string;
  vaning: number;
  laeq_min_dba: number | null;
  laeq_max_dba?: number | null;
  lafmax_max_dba?: number | null;
  har_tyst_sida?: boolean;
  klarar_2015_216?: boolean;
}

export interface BullerTystSidaSammanfattning {
  per_byggnad_vaning?: BullerTystSidaVaning[];
}

export interface BullerFasadPunkt {
  fasadpunkt_id: string;
  byggnad_id: string;
  vaning: number;
  e_m: number;
  n_m: number;
  z_rh2000_m: number | null;
  hojd_over_mark_m: number | null;
  fasadnormal_deg: number | null;
  laeq_24h_dba: number | null;
  lafmax_dba: number | null;
  tyst_sida_laeq_min_dba: number | null;
  klarar_2015_216: boolean | null;
}

export interface Buller3dUnderlag {
  nyckel: string;
  punkter: BullerFasadPunkt[];
  vaningar: number[];
  harLafmax: boolean;
}

export interface BullerPalettKlass {
  fran: number;
  farg: string;
  etikett: string;
}

/** 9-stegs färgblindsäker dB(A)-skala (matchar `FIGURSTILAR["buller_dba"]`). */
export const BULLER_PALETT: readonly BullerPalettKlass[] = [
  { fran: Number.NEGATIVE_INFINITY, farg: "#DCEBE6", etikett: "< 45 dB(A)" },
  { fran: 45, farg: "#B7D5C9", etikett: "45–50 dB(A)" },
  { fran: 50, farg: "#E6DCA8", etikett: "50–55 dB(A)" },
  { fran: 55, farg: "#E8C374", etikett: "55–57,5 dB(A)" },
  { fran: 57.5, farg: "#DE9B4E", etikett: "57,5–60 dB(A)" },
  { fran: 60, farg: "#CF6D3F", etikett: "60–62,5 dB(A)" },
  { fran: 62.5, farg: "#B4462B", etikett: "62,5–65 dB(A)" },
  { fran: 65, farg: "#852720", etikett: "65–70 dB(A)" },
  { fran: 70, farg: "#511428", etikett: "≥ 70 dB(A)" },
];

/**
 * Teckenförklaring för `fargFor` / `punktFarger`: `klasser[0].fran = -Infinity` säkerställer
 * att alla ändliga värden `< 45` färgas `#DCEBE6` medan `null`/`NaN` blir `[154, 154, 154]` grått.
 */
export const BULLER_TECKENFORKLARING: Teckenforklaring = {
  typ: "klasser",
  klasser: BULLER_PALETT.map((k) => ({ fran: k.fran, farg: k.farg, etikett: k.etikett })),
};

const arTal = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);
const valfrittTal = (v: unknown): number | null => (arTal(v) ? v : null);
const valfriText = (v: unknown): string | null => {
  if (typeof v !== "string") return null;
  const s = v.trim();
  return s ? s : null;
};

/** Tolkar `fasad_buller.geojson` och valfri `tyst_sida` till ett kompakt 3D-underlag. */
export function byggBuller3dUnderlag(
  fasad:
    | {
        features?: ReadonlyArray<{
          geometry?: { type?: string; coordinates?: ReadonlyArray<unknown> };
          properties?: Record<string, unknown>;
        }>;
      }
    | null
    | undefined,
  tystSida?: BullerTystSidaSammanfattning | null,
  nyckel = "",
): Buller3dUnderlag | null {
  const features = fasad?.features;
  if (!Array.isArray(features) || features.length === 0) return null;

  const tystIndex = new Map<string, BullerTystSidaVaning>();
  for (const post of tystSida?.per_byggnad_vaning ?? []) {
    if (
      !post ||
      typeof post.byggnad_id !== "string" ||
      post.byggnad_id.trim().length === 0 ||
      !arTal(post.vaning) ||
      !Number.isInteger(post.vaning) ||
      post.vaning < 1
    ) {
      continue;
    }
    tystIndex.set(`${post.byggnad_id.trim()}\0${post.vaning}`, post);
  }

  const punkter: BullerFasadPunkt[] = [];
  const vaningSet = new Set<number>();
  let harLafmax = false;

  for (let i = 0; i < features.length; i += 1) {
    const feat = features[i];
    if (!feat || feat.geometry?.type !== "Point") continue;
    const coords = feat.geometry.coordinates;
    if (!Array.isArray(coords) || coords.length < 2 || !arTal(coords[0]) || !arTal(coords[1])) continue;
    const props = feat.properties && typeof feat.properties === "object" ? feat.properties : {};
    const byggnadId = valfriText(props.byggnad_id);
    const vaningRaw = valfrittTal(props.vaning);
    if (!byggnadId || vaningRaw === null || !Number.isInteger(vaningRaw) || vaningRaw < 1) continue;
    const vaning = vaningRaw;
    const laeq = valfrittTal(props.laeq_24h_dba);
    const lafmax = valfrittTal(props.lafmax_dba);
    if (lafmax !== null) harLafmax = true;

    const tyst = tystIndex.get(`${byggnadId}\0${vaning}`);
    vaningSet.add(vaning);

    punkter.push({
      fasadpunkt_id: valfriText(props.fasadpunkt_id) ?? `fp_${i + 1}`,
      byggnad_id: byggnadId,
      vaning,
      e_m: coords[0],
      n_m: coords[1],
      z_rh2000_m: valfrittTal(props.z_rh2000_m),
      hojd_over_mark_m: valfrittTal(props.hojd_over_mark_m),
      fasadnormal_deg: valfrittTal(props.fasadnormal_deg),
      laeq_24h_dba: laeq,
      lafmax_dba: lafmax,
      tyst_sida_laeq_min_dba: tyst ? valfrittTal(tyst.laeq_min_dba) : null,
      klarar_2015_216: tyst && typeof tyst.klarar_2015_216 === "boolean" ? tyst.klarar_2015_216 : null,
    });
  }

  if (punkter.length === 0) return null;

  return {
    nyckel: nyckel || `n=${punkter.length}`,
    punkter,
    vaningar: [...vaningSet].sort((a, b) => a - b),
    harLafmax,
  };
}

/** Bygger 3D-positions- och färgbuffert samt 1:1-matchande punktlista för valt våningsfilter och mått. */
export function byggBullerPunktBuffert(
  underlag: Buller3dUnderlag,
  origo: Origo,
  opts: {
    matt: BullerMatt;
    vaning: number | null;
    fallbackMarkHojd?: (e: number, n: number) => number;
  },
): {
  positions: Float32Array;
  colors: Float32Array;
  urval: BullerFasadPunkt[];
} {
  const urval =
    opts.vaning === null
      ? [...underlag.punkter]
      : underlag.punkter.filter((p) => p.vaning === opts.vaning);

  const positions = new Float32Array(urval.length * 3);
  const varden = new Float32Array(urval.length);

  for (let i = 0; i < urval.length; i += 1) {
    const p = urval[i]!;
    let z = p.z_rh2000_m;
    if (z === null) {
      const mark = opts.fallbackMarkHojd?.(p.e_m, p.n_m);
      const basZ = mark !== undefined && Number.isFinite(mark) ? mark : origo.z;
      z = basZ + (p.hojd_over_mark_m ?? 2.0);
    }
    const sc = tillScen(p.e_m, p.n_m, z, origo);
    positions[i * 3] = sc.x;
    positions[i * 3 + 1] = sc.y;
    positions[i * 3 + 2] = sc.z;

    const val = opts.matt === "lafmax" ? p.lafmax_dba : p.laeq_24h_dba;
    varden[i] = val !== null ? val : Number.NaN;
  }

  const colors = punktFarger(BULLER_TECKENFORKLARING, varden);
  return { positions, colors, urval };
}

/**
 * Formaterar hovringstext för en bullerfasadpunkt i 3D:
 * `Byggnad <id> · Plan N · <laeq> dBA ekv / <lafmax> dBA max · Tyst sida: <laeq_min> dBA`
 * med `—` när `laeq`, `lafmax` eller tyst sida är `null`.
 */
export function formateraBullerHover(p: BullerFasadPunkt): string {
  const idTxt = p.byggnad_id || "—";
  const laeqTxt = p.laeq_24h_dba !== null ? `${formatera(p.laeq_24h_dba, 1)} dBA ekv` : "— dBA ekv";
  const lafmaxTxt = p.lafmax_dba !== null ? `${formatera(p.lafmax_dba, 1)} dBA max` : "— dBA max";
  const tystTxt =
    p.tyst_sida_laeq_min_dba !== null ? `${formatera(p.tyst_sida_laeq_min_dba, 1)} dBA` : "—";
  return `Byggnad ${idTxt} · Plan ${p.vaning} · ${laeqTxt} / ${lafmaxTxt} · Tyst sida: ${tystTxt}`;
}

export interface Buller3dLagerKalla {
  hamta(id: string): { synlig: boolean; ejTillgangligt?: string } | undefined;
  sattSynlig(id: string, synlig: boolean): void;
}

/**
 * Synkroniserar `"3d:buller"` och `"3d:fasad"` i 3D-lagerlistan vid domänväxling i Steg 2.
 * Håller `"3d:buller"` dold utanför `"buller"`-domänen och återställer `"3d:fasad"` när man lämnar
 * `"buller"` (både vid aktiv växling i 3D och vid återinträde i 3D efter byte i 2D).
 */
export function synkaBuller3dLagerLage(
  lager: Buller3dLagerKalla,
  opts: {
    amne: string | undefined;
    harBullerPunkter: boolean;
    harFasad: boolean;
    bullerVarAktiv: boolean;
  },
): boolean {
  const { amne, harBullerPunkter, harFasad, bullerVarAktiv } = opts;
  const bullerAktiv = harBullerPunkter && amne === "buller";
  const bullerLager = lager.hamta("3d:buller");
  const fasadLager = lager.hamta("3d:fasad");

  if (bullerAktiv) {
    if (!bullerVarAktiv) {
      if (bullerLager && !bullerLager.ejTillgangligt && !bullerLager.synlig) {
        lager.sattSynlig("3d:buller", true);
      }
      if (fasadLager?.synlig) {
        lager.sattSynlig("3d:fasad", false);
      }
    }
    return true;
  }

  const utanforBuller = amne !== undefined && amne !== "buller";
  const bullerSynlig = Boolean(bullerLager?.synlig);
  if ((bullerVarAktiv || utanforBuller) && bullerSynlig) {
    lager.sattSynlig("3d:buller", false);
  }
  if (
    harFasad &&
    fasadLager &&
    !fasadLager.ejTillgangligt &&
    !fasadLager.synlig &&
    (bullerVarAktiv || utanforBuller)
  ) {
    lager.sattSynlig("3d:fasad", true);
  }
  return false;
}
