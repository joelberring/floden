/*
 * Ren TypeScript-modul (utan Three.js, MapLibre, Vite eller DOM-globaler) för:
 * - Trafiktabell och klickbara väglänkar (delad mellan Buller och Luft),
 * - 9-stegs färgblindsäker bullerskala (dB(A) kring gränsvärdena 55 / 60 / 65 dB(A)),
 * - Våningsvis fasad- och tyst-sida-sammanställning per `(byggnad_id, vaning)` enligt SFS 2015:216.
 *
 * Alla symboler för trafiktabellen återexporteras från `./bullerflik.ts` för full bakåtkompatibilitet.
 */
import { lasarSparr } from "./roll.ts";
import type { Utbredning } from "../fragor-typer.ts";
import { esc } from "../sidor.ts";
import { formatera, formateraHogst } from "../tal.ts";

export type TrafikKallmarke = "NVDB" | "Kommun" | "Egen" | null;
export type TrafikScenarioLage = "nulage" | "prognos";

/** En klickbar väglänk ur geografins `lager.trafik` (med ev. projektjusteringar, EPSG:3011). */
export interface TrafikLank {
  lank_id: string;
  koordinater: Array<[number, number]>;
  gatunamn: string | null;
  vagnummer?: string | null;
  vaghallare?: string | null;
  hastighet_km_h: number | null;
  korfalt?: number | null;
  adt_fordon_dygn: number | null;
  prognos_adt_fordon_dygn: number | null;
  andel_tung_pct: number | null;
  matar?: number | null;
  adt_kalla: string | null;
  kallmarke: TrafikKallmarke;
  osaker: boolean;
  har_adt: boolean;
  egen_justering?: boolean;
}

/** En vald och redigerbar väglänk i Steg 2-trafiktabellen (delas mellan Buller och Luft). */
export interface TrafikValdLank {
  lank_id: string;
  gatunamn: string | null;
  koordinater: Array<[number, number]>;
  adt_fordon_dygn: number | null;
  prognos_adt_fordon_dygn: number | null;
  hastighet_km_h: number | null;
  andel_tung_pct: number | null;
  matar?: number | null;
  adt_kalla: string | null;
  kallmarke: TrafikKallmarke;
  osaker: boolean;
}

export interface TrafikJusteringPost {
  lank_id: string;
  adt_fordon_dygn: number | null;
  prognos_adt_fordon_dygn: number | null;
  hastighet_km_h: number | null;
  andel_tung_pct: number | null;
  kalla: string;
}

export interface BullerVagSegment {
  id: string;
  koordinater: Array<[number, number]>;
  adt_fordon_dygn: number;
  hastighet_km_h: number;
  andel_tung_pct: number;
}

export interface TrafikTabellOpts {
  tillgangliga: readonly TrafikLank[];
  valda: readonly TrafikValdLank[];
  trafikLage: TrafikScenarioLage;
  laddar?: boolean;
  sparar?: boolean;
  fel?: string | null;
  /** Rollen läsare (W12): Spara trafikuppgifter är avstängd. */
  lasare?: boolean;
}

/** URL för projektets klickbara väglänkar (`GET` / `POST /api/projekt/<id>/trafik`). */
export function projektTrafikUrl(projekt: string): string {
  return `/api/projekt/${encodeURIComponent(projekt)}/trafik`;
}

const arTal = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);
const fmtInput = (v: number | null, maxDec = 1): string => (arTal(v) ? formateraHogst(v, maxDec) : "");

function tolkaKallmarke(v: unknown): TrafikKallmarke {
  if (v === "NVDB" || v === "Kommun" || v === "Egen") return v;
  return null;
}

function valfrittTal(v: unknown): number | null {
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

function valfriText(v: unknown): string | null {
  if (typeof v !== "string") return null;
  const s = v.trim();
  return s ? s : null;
}

/** Tolkar GeoJSON FeatureCollection från `GET /api/projekt/<id>/trafik` (EPSG:3011) utan att hitta på ÅDT. */
export function tolkaProjektTrafikGeoJson(geojson: unknown): TrafikLank[] {
  if (!geojson || typeof geojson !== "object") return [];
  const features = (geojson as { features?: unknown }).features;
  if (!Array.isArray(features)) return [];

  const ut: TrafikLank[] = [];
  for (let i = 0; i < features.length; i += 1) {
    const feat = features[i];
    if (!feat || typeof feat !== "object") continue;
    const geom = (feat as { geometry?: unknown }).geometry;
    if (!geom || typeof geom !== "object" || (geom as { type?: unknown }).type !== "LineString") {
      continue;
    }
    const rawCoords = (geom as { coordinates?: unknown }).coordinates;
    if (!Array.isArray(rawCoords) || rawCoords.length < 2) continue;
    const koordinater: Array<[number, number]> = [];
    let ok = true;
    for (const pt of rawCoords) {
      if (!Array.isArray(pt) || pt.length < 2 || !arTal(pt[0]) || !arTal(pt[1])) {
        ok = false;
        break;
      }
      koordinater.push([pt[0], pt[1]]);
    }
    if (!ok || koordinater.length < 2) continue;

    const propsRaw = (feat as { properties?: unknown }).properties;
    const props: Record<string, unknown> =
      propsRaw && typeof propsRaw === "object" ? (propsRaw as Record<string, unknown>) : {};
    const lid = valfriText(props.lank_id) ?? valfriText((feat as { id?: unknown }).id) ?? `lank_${i + 1}`;
    const adt = valfrittTal(props.adt_fordon_dygn);
    const prognos = valfrittTal(props.prognos_adt_fordon_dygn);
    const harNagonAdt = adt !== null || prognos !== null;
    const tung = harNagonAdt ? valfrittTal(props.andel_tung_pct) : null;
    const adtKalla = harNagonAdt ? valfriText(props.adt_kalla) : null;
    const kallmarke = harNagonAdt ? tolkaKallmarke(props.kallmarke) : null;

    ut.push({
      lank_id: lid,
      koordinater,
      gatunamn: valfriText(props.gatunamn),
      vagnummer: valfriText(props.vagnummer),
      vaghallare: valfriText(props.vaghallare),
      hastighet_km_h: valfrittTal(props.hastighet_km_h),
      korfalt: valfrittTal(props.korfalt),
      adt_fordon_dygn: adt,
      prognos_adt_fordon_dygn: prognos,
      andel_tung_pct: tung,
      matar: valfrittTal(props.matar),
      adt_kalla: adtKalla,
      kallmarke,
      osaker: Boolean(props.osaker),
      har_adt: adt !== null,
      egen_justering: Boolean(props.egen_justering),
    });
  }
  return ut;
}

/** Visningstext för källmärke (`NVDB 2025`, `Kommun`, `Egen` eller `ÅDT saknas`). */
export function trafikKallmarkeEtikett(
  lank: Pick<TrafikLank, "kallmarke" | "adt_kalla" | "matar" | "adt_fordon_dygn">,
): string {
  if (lank.kallmarke === "Egen") return "Egen";
  if (lank.kallmarke === "NVDB") {
    return arTal(lank.matar) ? `NVDB ${Math.round(lank.matar)}` : "NVDB";
  }
  if (lank.kallmarke === "Kommun") {
    return arTal(lank.matar) ? `Kommun ${Math.round(lank.matar)}` : "Kommun";
  }
  if (!arTal(lank.adt_fordon_dygn)) return "ÅDT saknas";
  return lank.adt_kalla ?? "Okänd källa";
}

/** Returnerar aktivt ÅDT-värde för Nuläge eller Prognos (faller tillbaka på nuläge i prognosläge). */
export function effektivAdtForLank(
  lank: Pick<TrafikValdLank, "adt_fordon_dygn" | "prognos_adt_fordon_dygn">,
  lage: TrafikScenarioLage,
): number | null {
  if (lage === "prognos") {
    if (arTal(lank.prognos_adt_fordon_dygn)) return lank.prognos_adt_fordon_dygn;
    return arTal(lank.adt_fordon_dygn) ? lank.adt_fordon_dygn : null;
  }
  return arTal(lank.adt_fordon_dygn) ? lank.adt_fordon_dygn : null;
}

/** Klick på en väglänk lägger till den i trafiktabellen (eller tar bort den om den redan är vald). */
export function valjEllerAvmarkeraTrafikLank(
  valda: readonly TrafikValdLank[],
  lank: TrafikLank,
): TrafikValdLank[] {
  if (valda.some((v) => v.lank_id === lank.lank_id)) {
    return valda.filter((v) => v.lank_id !== lank.lank_id);
  }
  const ny: TrafikValdLank = {
    lank_id: lank.lank_id,
    gatunamn: lank.gatunamn,
    koordinater: lank.koordinater.map(([e, n]) => [e, n]),
    adt_fordon_dygn: lank.adt_fordon_dygn,
    prognos_adt_fordon_dygn: lank.prognos_adt_fordon_dygn,
    hastighet_km_h: lank.hastighet_km_h,
    andel_tung_pct: lank.andel_tung_pct,
    matar: lank.matar,
    adt_kalla: lank.adt_kalla,
    kallmarke: lank.kallmarke,
    osaker: lank.osaker,
  };
  return [...valda, ny];
}

/** Uppdaterar användarredigerade trafikvärden på en vald väglänk och märker källan som `Egen`. */
export function uppdateraValdTrafikLank(
  valda: readonly TrafikValdLank[],
  lankId: string,
  andring: Partial<
    Pick<
      TrafikValdLank,
      "adt_fordon_dygn" | "prognos_adt_fordon_dygn" | "hastighet_km_h" | "andel_tung_pct"
    >
  >,
): TrafikValdLank[] {
  return valda.map((v) => {
    if (v.lank_id !== lankId) return v;
    const nyAdt = "adt_fordon_dygn" in andring ? (andring.adt_fordon_dygn ?? null) : v.adt_fordon_dygn;
    const nyPrognos =
      "prognos_adt_fordon_dygn" in andring
        ? (andring.prognos_adt_fordon_dygn ?? null)
        : v.prognos_adt_fordon_dygn;
    const nyHast = "hastighet_km_h" in andring ? (andring.hastighet_km_h ?? null) : v.hastighet_km_h;
    const nyTung = "andel_tung_pct" in andring ? (andring.andel_tung_pct ?? null) : v.andel_tung_pct;
    const harNagonAdt = arTal(nyAdt) || arTal(nyPrognos);
    return {
      ...v,
      adt_fordon_dygn: nyAdt,
      prognos_adt_fordon_dygn: nyPrognos,
      hastighet_km_h: nyHast,
      andel_tung_pct: nyTung,
      kallmarke: harNagonAdt ? "Egen" : null,
      adt_kalla: harNagonAdt ? "Egen uppgift" : null,
      osaker: false,
    };
  });
}

/** Validerar alla valda väglänkar för aktivt trafikläge (Nuläge eller Prognos). */
export function valideraValdaTrafikLankar(
  valda: readonly TrafikValdLank[],
  lage: TrafikScenarioLage = "nulage",
): string | null {
  if (valda.length === 0) {
    return "Välj minst en väglänk på kartan eller rita en väg manuellt.";
  }
  for (const lank of valda) {
    const etikett = lank.gatunamn ?? lank.lank_id;
    const adt = effektivAdtForLank(lank, lage);
    if (!arTal(adt) || adt < 0) {
      return `ÅDT saknas för "${etikett}" — ange trafikflöde (fordon/dygn >= 0).`;
    }
    if (!arTal(lank.hastighet_km_h) || lank.hastighet_km_h <= 0) {
      return `Hastighet måste vara > 0 km/h för "${etikett}".`;
    }
    if (!arTal(lank.andel_tung_pct) || lank.andel_tung_pct < 0 || lank.andel_tung_pct > 100) {
      return `Ange andel tung trafik (0–100 %) för "${etikett}".`;
    }
    if (lank.koordinater.length < 2) {
      return `Väglänk "${etikett}" saknar giltig linjegeometri.`;
    }
  }
  return null;
}

/** Konverterar valda väglänkar till `vagsegment` för `POST /api/analys/buller`. */
export function byggBullerVagSegmentFranValda(
  valda: readonly TrafikValdLank[],
  lage: TrafikScenarioLage = "nulage",
): BullerVagSegment[] {
  return valda.map((lank) => ({
    id: lank.lank_id,
    koordinater: lank.koordinater.map(([e, n]) => [e, n]),
    adt_fordon_dygn: effektivAdtForLank(lank, lage) as number,
    hastighet_km_h: lank.hastighet_km_h as number,
    andel_tung_pct: lank.andel_tung_pct as number,
  }));
}

/** Bygger JSON-kropp för `POST /api/projekt/<id>/trafik` från användarens valda trafiktabell. */
export function byggTrafikJusteringarPayload(valda: readonly TrafikValdLank[]): {
  ersatt: false;
  justeringar: TrafikJusteringPost[];
} {
  return {
    ersatt: false,
    justeringar: valda.map((lank) => ({
      lank_id: lank.lank_id,
      adt_fordon_dygn: lank.adt_fordon_dygn,
      prognos_adt_fordon_dygn: lank.prognos_adt_fordon_dygn,
      hastighet_km_h: lank.hastighet_km_h,
      andel_tung_pct: lank.andel_tung_pct,
      kalla: "Egen uppgift",
    })),
  };
}

/** Renderar klickbara väglänkar, Nuläge/Prognos-växlare och redigerbar trafiktabell (Buller + Luft). */
export function trafikTabellHtml(opts: TrafikTabellOpts): string {
  const { tillgangliga, valda, trafikLage } = opts;
  const valdaIdn = new Set(valda.map((v) => v.lank_id));
  const medAdt = tillgangliga.filter((l) => l.har_adt).length;
  const utanAdt = tillgangliga.length - medAdt;

  const statusHtml = opts.laddar
    ? `<p class="flode-liten flode-dampad" role="status">Läser väglänkar ur projektets trafiklager …</p>`
    : opts.fel
      ? `<p class="flode-liten flode-fel" role="alert">${esc(opts.fel)}</p>`
      : tillgangliga.length > 0
        ? `<p class="flode-liten flode-dampad">Klicka på en gata i kartan eller listan: <strong>${esc(formatera(medAdt, 0))}</strong> med ÅDT (fast linje), <strong>${esc(formatera(utanAdt, 0))}</strong> saknar ÅDT (streckad linje).</p>`
        : `<p class="flode-liten flode-dampad">Projektets geografi saknar trafiklager — rita väg på kartan nedan.</p>`;

  const snabblistaHtml =
    tillgangliga.length > 0
      ? `<div class="ar-bl-trafik-lista" role="group" aria-label="Väglänkar i projektområdet">
          ${tillgangliga
            .map((lk) => {
              const vald = valdaIdn.has(lk.lank_id);
              const namn = lk.gatunamn ?? lk.lank_id;
              const marke = trafikKallmarkeEtikett(lk);
              const metaTxt = arTal(lk.adt_fordon_dygn)
                ? `${formatera(lk.adt_fordon_dygn, 0)} ÅDT · ${marke}`
                : "ÅDT saknas";
              const stilKlass = lk.har_adt ? "har-adt" : "saknar-adt";
              return `<button type="button" class="flode-knapp liten ar-bl-lank-knapp ${stilKlass}${vald ? " svart" : ""}" data-bl-valj-lank="${esc(lk.lank_id)}" aria-pressed="${vald}">
                <span>${esc(namn)}</span>
                <span class="ar-bl-lank-meta">${esc(metaTxt)}</span>
              </button>`;
            })
            .join("")}
        </div>`
      : "";

  const tabellHtml =
    valda.length > 0
      ? `<div class="ar-bl-trafik-tabell-ram">
          <div class="ar-bl-trafik-tabell-scroll">
          <table class="ar-bl-trafik-tabell" aria-label="Valda väglänkar för buller och luft">
            <thead>
              <tr>
                <th>Gata / länk</th>
                <th>Nuläge ÅDT</th>
                <th>Prognos-ÅDT</th>
                <th>Hast. (km/h)</th>
                <th>Tung (%)</th>
                <th>Källa</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              ${valda
                .map((lk) => {
                  const namn = lk.gatunamn ?? lk.lank_id;
                  const marke = trafikKallmarkeEtikett(lk);
                  const badgeKlass = lk.kallmarke ? `ar-kallmarke-${lk.kallmarke.toLowerCase()}` : "ar-kallmarke-saknas";
                  const osakerHtml = lk.osaker
                    ? ` <span class="ar-bl-osaker-badge" title="Tvetydig matchning i trafikfil — kontrollera värdet">Osäker</span>`
                    : "";
                  return `<tr data-bl-vald-rad="${esc(lk.lank_id)}">
                    <td><strong>${esc(namn)}</strong>${osakerHtml}</td>
                    <td><input type="text" inputmode="decimal" aria-label="Nuläge ÅDT för ${esc(namn)}" data-bl-lank-id="${esc(lk.lank_id)}" data-bl-lank-falt="adt_fordon_dygn" value="${esc(fmtInput(lk.adt_fordon_dygn, 0))}" placeholder="ÅDT saknas – ange värde" /></td>
                    <td><input type="text" inputmode="decimal" aria-label="Prognos-ÅDT för ${esc(namn)}" data-bl-lank-id="${esc(lk.lank_id)}" data-bl-lank-falt="prognos_adt_fordon_dygn" value="${esc(fmtInput(lk.prognos_adt_fordon_dygn, 0))}" placeholder="valfritt" /></td>
                    <td><input type="text" inputmode="decimal" aria-label="Hastighet km/h för ${esc(namn)}" data-bl-lank-id="${esc(lk.lank_id)}" data-bl-lank-falt="hastighet_km_h" value="${esc(fmtInput(lk.hastighet_km_h, 0))}" placeholder="km/h" /></td>
                    <td><input type="text" inputmode="decimal" aria-label="Tung andel procent för ${esc(namn)}" data-bl-lank-id="${esc(lk.lank_id)}" data-bl-lank-falt="andel_tung_pct" value="${esc(fmtInput(lk.andel_tung_pct, 1))}" placeholder="%" /></td>
                    <td><span class="ar-bl-kallmarke ${badgeKlass}" data-bl-kallmarke="${esc(lk.kallmarke ?? "saknas")}">${esc(marke)}</span></td>
                    <td><button type="button" class="flode-knapp liten" data-bl-ta-bort-lank="${esc(lk.lank_id)}" aria-label="Ta bort ${esc(namn)}">×</button></td>
                  </tr>`;
                })
                .join("")}
            </tbody>
          </table>
          </div>
          <div class="ar-bl-trafik-atgarder">
            <button type="button" class="flode-knapp liten" id="ar-bl-spara-trafik"${opts.lasare ? lasarSparr(true) : opts.sparar ? " disabled" : ""}>${opts.sparar ? "Sparar …" : "Spara trafikuppgifter"}</button>
          </div>
        </div>`
      : "";

  return `
    <div class="ar-bl-trafik-sektion" id="ar-bl-trafik-sektion">
      <div class="ar-bl-trafik-huvud">
        <span class="ar-sektion-rubrik">Väglänkar i projektet</span>
        <div class="flode-segment liten" role="group" aria-label="Trafikläge nuläge eller prognos">
          <button type="button" data-bl-trafik-lage="nulage" aria-pressed="${trafikLage === "nulage"}">Nuläge</button>
          <button type="button" data-bl-trafik-lage="prognos" aria-pressed="${trafikLage === "prognos"}">Prognos</button>
        </div>
      </div>
      ${statusHtml}
      ${snabblistaHtml}
      ${tabellHtml}
    </div>`;
}

// =========================================================================
// 9-stegs färgblindsäker dB(A)-skala, höjdförval & våningsvis fasadtabell
// =========================================================================

/** Snabbval för mottagarhöjd i 2D-markraster (våning 1..5). */
export const BULLER_HOJD_FORVAL: readonly number[] = [2, 5, 8, 11, 14];

export interface BullerFargKlass {
  min: number | null;
  max: number | null;
  farg: string;
  etikett: string;
}

/** 9-stegs färgblindsäker dB(A)-skala som matchar `FIGURSTILAR["buller_dba"]`. */
export const BULLER_FARG_KLASSER: readonly BullerFargKlass[] = [
  { min: null, max: 45, farg: "#DCEBE6", etikett: "< 45 dB(A)" },
  { min: 45, max: 50, farg: "#B7D5C9", etikett: "45–50 dB(A)" },
  { min: 50, max: 55, farg: "#E6DCA8", etikett: "50–55 dB(A)" },
  { min: 55, max: 57.5, farg: "#E8C374", etikett: "55–57,5 dB(A)" },
  { min: 57.5, max: 60, farg: "#DE9B4E", etikett: "57,5–60 dB(A)" },
  { min: 60, max: 62.5, farg: "#CF6D3F", etikett: "60–62,5 dB(A)" },
  { min: 62.5, max: 65, farg: "#B4462B", etikett: "62,5–65 dB(A)" },
  { min: 65, max: 70, farg: "#852720", etikett: "65–70 dB(A)" },
  { min: 70, max: null, farg: "#511428", etikett: "≥ 70 dB(A)" },
];

/** Slår upp färg (hex) i 9-stegsskalan för ett dB(A)-värde, eller `null` om värde saknas. */
export function bullerFargForDba(dba: number | null | undefined): string | null {
  if (!arTal(dba)) return null;
  for (const k of BULLER_FARG_KLASSER) {
    if ((k.min === null || dba >= k.min) && (k.max === null || dba < k.max)) {
      return k.farg;
    }
  }
  return BULLER_FARG_KLASSER[BULLER_FARG_KLASSER.length - 1]?.farg ?? null;
}

/** Renderar 9-stegs färgblindsäker bullerlegend med tydlig SKISS-markering. */
export function bullerNioStegTeckenHtml(rubrik = "Ljudnivåskala dB(A) · SKISS"): string {
  return `<div class="ar-inline-legend" aria-label="9-stegs teckenförklaring för buller">
    <span class="flode-kort-rubrik">${esc(rubrik)}</span>
    <div class="flode-klasser" style="display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:4px 8px;font-size:11px;">
      ${BULLER_FARG_KLASSER.map((k) => `<span><i style="background:${esc(k.farg)}"></i>${esc(k.etikett)}</span>`).join("")}
    </div>
    <span class="flode-liten flode-dampad">Gränsvärden (SFS 2015:216): 60 dB(A) vid fasad, 55 dB(A) vid tyst sida.</span>
  </div>`;
}

export type BullerMetod = "skiss" | "hybrid" | "nord2000";

export const BULLER_FLAGGA_NARA_RIKTVARDE = 1 << 0;
export const BULLER_FLAGGA_SKUGGZONSKANT = 1 << 1;
export const BULLER_FLAGGA_SLUTEN_GARD = 1 << 2;
export const BULLER_FLAGGA_LANG_MJUK_MARK = 1 << 3;
export const BULLER_FLAGGA_OSAKER_MARKSLAG = 1 << 4;

export interface BullerToppKalla {
  vag_id: string;
  andel_pct: number;
  niva_dba?: number | null;
}

export interface FasadBullerEgenskaper {
  fasadpunkt_id?: string;
  byggnad_id?: string;
  vaning?: number;
  hojd_over_mark_m?: number;
  z_rh2000_m?: number;
  fasadnormal_deg?: number;
  laeq_24h_dba?: number | null;
  lafmax_dba?: number | null;
  felgrans_db?: number | null;
  over_55_dba?: boolean;
  over_60_dba?: boolean;
  har_tyst_sida_vaning?: boolean | null;
  ljudniva_min_dba?: number | null;
  ljudniva_max_dba?: number | null;
  flaggor?: number | null;
  topp_kallor?: readonly BullerToppKalla[] | null;
  berakningsmetod?: string | null;
}

export interface FasadBullerPunktPost {
  fasadpunkt_id: string;
  byggnad_id: string;
  vaning: number;
  e_m: number;
  n_m: number;
  hojd_over_mark_m: number | null;
  laeq_24h_dba: number | null;
  lafmax_dba: number | null;
  ljudniva_min_dba: number | null;
  ljudniva_max_dba: number | null;
  flaggor: number;
  flagga_skal: string[];
  topp_kallor: BullerToppKalla[];
  berakningsmetod: string | null;
}

export interface FasadBullerSammanfattningRad {
  byggnad_id: string;
  vaning: number;
  antal_punkter: number;
  laeq_min_dba: number | null;
  laeq_max_dba: number | null;
  lafmax_min_dba: number | null;
  lafmax_max_dba: number | null;
  har_tyst_sida: boolean;
  klarar_2015_216: boolean;
  intervall_min_dba?: number | null;
  intervall_max_dba?: number | null;
  flaggor?: number;
  antal_flaggade?: number;
  topp_kallor?: readonly BullerToppKalla[];
}

/** Översätter bitmask för riskflaggor (`buller.vaxel`) till läsbara svenska skäl. */
export function bullerFlaggaSkal(flaggor: number | null | undefined): string[] {
  if (!arTal(flaggor) || flaggor <= 0) return [];
  const bitar = Math.trunc(flaggor);
  const skal: string[] = [];
  if (bitar & BULLER_FLAGGA_NARA_RIKTVARDE) skal.push("Nära riktvärde (55/60 dB)");
  if (bitar & BULLER_FLAGGA_SKUGGZONSKANT) skal.push("Skuggzonskant (±1 m)");
  if (bitar & BULLER_FLAGGA_SLUTEN_GARD) skal.push("Sluten gård / stark skärmning");
  if (bitar & BULLER_FLAGGA_LANG_MJUK_MARK) skal.push("Långt avstånd över mjuk mark");
  if (bitar & BULLER_FLAGGA_OSAKER_MARKSLAG) skal.push("Osäkert markslag (kod 0)");
  return skal;
}

function tolkaToppKallor(raw: unknown): BullerToppKalla[] {
  if (!Array.isArray(raw)) return [];
  const ut: BullerToppKalla[] = [];
  for (const post of raw) {
    if (!post || typeof post !== "object") continue;
    const obj = post as Record<string, unknown>;
    const vagId = valfriText(obj.vag_id);
    const andel = valfrittTal(obj.andel_pct);
    if (!vagId || andel === null) continue;
    ut.push({
      vag_id: vagId,
      andel_pct: andel,
      niva_dba: valfrittTal(obj.niva_dba),
    });
    if (ut.length >= 3) break;
  }
  return ut;
}

/** Tolkar enskilda fasadpunkter ur `fasad_buller.features` med intervall, flaggor och topp-3 källor. */
export function tolkaFasadBullerPunkter(
  fasadFeatures:
    | ReadonlyArray<{
        geometry?: { type?: unknown; coordinates?: unknown } | null;
        properties?: Record<string, unknown>;
      } | null | undefined>
    | null
    | undefined,
): FasadBullerPunktPost[] {
  if (!Array.isArray(fasadFeatures) || fasadFeatures.length === 0) return [];
  const ut: FasadBullerPunktPost[] = [];
  for (let i = 0; i < fasadFeatures.length; i += 1) {
    const feat = fasadFeatures[i];
    if (!feat || typeof feat !== "object") continue;
    const geom = feat.geometry;
    if (!geom || typeof geom !== "object" || geom.type !== "Point") continue;
    const coords = geom.coordinates;
    if (!Array.isArray(coords) || coords.length < 2 || !arTal(coords[0]) || !arTal(coords[1])) continue;
    const props = feat.properties;
    if (!props || typeof props !== "object") continue;
    const byggnadId = valfriText(props.byggnad_id) ?? "";
    const vaningRaw = valfrittTal(props.vaning);
    const vaning = vaningRaw !== null && Number.isInteger(vaningRaw) && vaningRaw >= 0 ? vaningRaw : 0;
    const flaggorRaw = valfrittTal(props.flaggor);
    const flaggor = flaggorRaw !== null && flaggorRaw >= 0 ? Math.trunc(flaggorRaw) : 0;
    ut.push({
      fasadpunkt_id: valfriText(props.fasadpunkt_id) ?? `fp_${i + 1}`,
      byggnad_id: byggnadId,
      vaning,
      e_m: coords[0],
      n_m: coords[1],
      hojd_over_mark_m: valfrittTal(props.hojd_over_mark_m),
      laeq_24h_dba: valfrittTal(props.laeq_24h_dba),
      lafmax_dba: valfrittTal(props.lafmax_dba),
      ljudniva_min_dba: valfrittTal(props.ljudniva_min_dba),
      ljudniva_max_dba: valfrittTal(props.ljudniva_max_dba),
      flaggor,
      flagga_skal: bullerFlaggaSkal(flaggor),
      topp_kallor: tolkaToppKallor(props.topp_kallor),
      berakningsmetod: valfriText(props.berakningsmetod),
    });
  }
  return ut;
}

export interface TystSidaByggnadPost {
  byggnad_id: string;
  antal_vaningar: number;
  vaningar_med_tyst_sida: number;
  klarar_alla_vaningar: boolean;
  laeq_min_dba: number | null;
  laeq_max_dba: number | null;
  lafmax_max_dba: number | null;
}

export interface BullerTystSidaSammanfattning {
  antal_byggnad_vaningar: number;
  antal_med_tyst_sida: number;
  antal_klarar_2015_216: number;
  per_byggnad_vaning: FasadBullerSammanfattningRad[];
  per_byggnad: TystSidaByggnadPost[];
}

export type BullerTabellSorteringKolumn = "laeq_max" | "lafmax_max" | "laeq_min" | "byggnad" | "vaning";

export interface BullerTabellSortering {
  kolumn: BullerTabellSorteringKolumn;
  stigande: boolean;
}

export const STANDARD_BULLER_TABELL_SORTERING: Readonly<BullerTabellSortering> = {
  kolumn: "laeq_max",
  stigande: false,
};

/**
 * Sammanställer per-`(byggnad_id, vaning)` rader från `sammanfattning.tyst_sida.per_byggnad_vaning`
 * när det finns från backend, eller faller tillbaka på deterministisk gruppering av
 * `fasad_buller.features` (med säker hantering av `lafmax_dba: null`).
 */
export function tolkaFasadBullerTabell(
  sam: { tyst_sida?: BullerTystSidaSammanfattning | null } | null | undefined,
  fasadFeatures:
    | ReadonlyArray<{
        geometry?: { type?: unknown; coordinates?: unknown } | null;
        properties?: Record<string, unknown>;
      } | null | undefined>
    | null
    | undefined,
): FasadBullerSammanfattningRad[] {
  const punkter = tolkaFasadBullerPunkter(fasadFeatures);
  interface ExtraAgg {
    intervallMin: number | null;
    intervallMax: number | null;
    flaggor: number;
    antalFlaggade: number;
    domNiva: number;
    toppKallor: BullerToppKalla[];
  }
  const extraPerVaning = new Map<string, ExtraAgg>();
  for (const pt of punkter) {
    if (!pt.byggnad_id || pt.vaning < 1) continue;
    const nyckel = `${pt.byggnad_id}\0${pt.vaning}`;
    let agg = extraPerVaning.get(nyckel);
    if (!agg) {
      agg = {
        intervallMin: null,
        intervallMax: null,
        flaggor: 0,
        antalFlaggade: 0,
        domNiva: Number.NEGATIVE_INFINITY,
        toppKallor: [],
      };
      extraPerVaning.set(nyckel, agg);
    }
    if (pt.ljudniva_min_dba !== null) {
      agg.intervallMin =
        agg.intervallMin === null ? pt.ljudniva_min_dba : Math.min(agg.intervallMin, pt.ljudniva_min_dba);
    }
    if (pt.ljudniva_max_dba !== null) {
      agg.intervallMax =
        agg.intervallMax === null ? pt.ljudniva_max_dba : Math.max(agg.intervallMax, pt.ljudniva_max_dba);
    }
    agg.flaggor |= pt.flaggor;
    if (pt.flaggor > 0) agg.antalFlaggade += 1;
    const niva = pt.laeq_24h_dba ?? pt.ljudniva_max_dba ?? Number.NEGATIVE_INFINITY;
    if (pt.topp_kallor.length > 0 && (agg.toppKallor.length === 0 || niva > agg.domNiva)) {
      agg.domNiva = niva;
      agg.toppKallor = pt.topp_kallor;
    }
  }

  const franBackend = sam?.tyst_sida?.per_byggnad_vaning;
  if (Array.isArray(franBackend) && franBackend.length > 0) {
    return franBackend
      .filter(
        (r) =>
          typeof r.byggnad_id === "string" &&
          r.byggnad_id.trim().length > 0 &&
          arTal(r.vaning) &&
          Number.isInteger(r.vaning) &&
          r.vaning >= 1,
      )
      .map((r) => {
        const extra = extraPerVaning.get(`${r.byggnad_id}\0${r.vaning}`);
        return {
          byggnad_id: r.byggnad_id,
          vaning: r.vaning,
          antal_punkter: arTal(r.antal_punkter) ? Math.max(0, Math.round(r.antal_punkter)) : 0,
          laeq_min_dba: valfrittTal(r.laeq_min_dba),
          laeq_max_dba: valfrittTal(r.laeq_max_dba),
          lafmax_min_dba: valfrittTal(r.lafmax_min_dba),
          lafmax_max_dba: valfrittTal(r.lafmax_max_dba),
          har_tyst_sida: Boolean(r.har_tyst_sida),
          klarar_2015_216: Boolean(r.klarar_2015_216),
          ...(extra && (extra.intervallMin !== null || extra.intervallMax !== null)
            ? { intervall_min_dba: extra.intervallMin, intervall_max_dba: extra.intervallMax }
            : {}),
          ...(extra && extra.flaggor > 0
            ? { flaggor: extra.flaggor, antal_flaggade: extra.antalFlaggade }
            : {}),
          ...(extra && extra.toppKallor.length > 0 ? { topp_kallor: extra.toppKallor } : {}),
        };
      });
  }

  if (!Array.isArray(fasadFeatures) || fasadFeatures.length === 0) return [];

  interface Ackumulator {
    byggnad_id: string;
    vaning: number;
    antal_punkter: number;
    laeqMin: number | null;
    laeqMax: number | null;
    lafmaxMin: number | null;
    lafmaxMax: number | null;
    harTystPunkt: boolean;
  }

  const grupper = new Map<string, Ackumulator>();
  for (const feat of fasadFeatures) {
    if (!feat || typeof feat !== "object") continue;
    const geom = feat.geometry;
    if (geom !== undefined && geom !== null) {
      if (typeof geom !== "object" || geom.type !== "Point") continue;
      const coords = geom.coordinates;
      if (!Array.isArray(coords) || coords.length < 2 || !arTal(coords[0]) || !arTal(coords[1])) continue;
    }
    const props = feat.properties;
    if (!props || typeof props !== "object") continue;
    const byggnadId = valfriText(props.byggnad_id);
    const vaningRaw = valfrittTal(props.vaning);
    if (!byggnadId || vaningRaw === null || !Number.isInteger(vaningRaw) || vaningRaw < 1) continue;
    const vaning = vaningRaw;
    const nyckel = `${byggnadId}\0${vaning}`;

    let ack = grupper.get(nyckel);
    if (!ack) {
      ack = {
        byggnad_id: byggnadId,
        vaning,
        antal_punkter: 0,
        laeqMin: null,
        laeqMax: null,
        lafmaxMin: null,
        lafmaxMax: null,
        harTystPunkt: false,
      };
      grupper.set(nyckel, ack);
    }

    ack.antal_punkter += 1;
    const laeq = valfrittTal(props.laeq_24h_dba);
    if (laeq !== null) {
      ack.laeqMin = ack.laeqMin === null ? laeq : Math.min(ack.laeqMin, laeq);
      ack.laeqMax = ack.laeqMax === null ? laeq : Math.max(ack.laeqMax, laeq);
    }
    const lafmax = valfrittTal(props.lafmax_dba);
    if (lafmax !== null) {
      ack.lafmaxMin = ack.lafmaxMin === null ? lafmax : Math.min(ack.lafmaxMin, lafmax);
      ack.lafmaxMax = ack.lafmaxMax === null ? lafmax : Math.max(ack.lafmaxMax, lafmax);
    }
    const punktTyst =
      typeof props.har_tyst_sida_vaning === "boolean"
        ? laeq !== null
          ? props.har_tyst_sida_vaning && laeq <= 55 && (lafmax === null || lafmax <= 70)
          : props.har_tyst_sida_vaning
        : laeq !== null && laeq <= 55 && (lafmax === null || lafmax <= 70);
    ack.harTystPunkt = ack.harTystPunkt || punktTyst;
  }

  const ut: FasadBullerSammanfattningRad[] = [];
  for (const [nyckel, ack] of grupper.entries()) {
    const harTyst = ack.harTystPunkt;
    const klarar = (ack.laeqMax !== null && ack.laeqMax <= 60) || harTyst;
    const extra = extraPerVaning.get(nyckel);
    ut.push({
      byggnad_id: ack.byggnad_id,
      vaning: ack.vaning,
      antal_punkter: ack.antal_punkter,
      laeq_min_dba: ack.laeqMin,
      laeq_max_dba: ack.laeqMax,
      lafmax_min_dba: ack.lafmaxMin,
      lafmax_max_dba: ack.lafmaxMax,
      har_tyst_sida: harTyst,
      klarar_2015_216: klarar,
      ...(extra && (extra.intervallMin !== null || extra.intervallMax !== null)
        ? { intervall_min_dba: extra.intervallMin, intervall_max_dba: extra.intervallMax }
        : {}),
      ...(extra && extra.flaggor > 0
        ? { flaggor: extra.flaggor, antal_flaggade: extra.antalFlaggade }
        : {}),
      ...(extra && extra.toppKallor.length > 0 ? { topp_kallor: extra.toppKallor } : {}),
    });
  }
  return ut;
}

/** Returnerar sorterade unika våningsnummer (stigande). */
export function bullerVaningarFranRader(rader: readonly FasadBullerSammanfattningRad[]): number[] {
  return [...new Set(rader.map((r) => r.vaning))].sort((a, b) => a - b);
}

function jamforTalMedNullSist(a: number | null, b: number | null, stigande: boolean): number {
  if (a === null && b === null) return 0;
  if (a === null) return 1;
  if (b === null) return -1;
  return stigande ? a - b : b - a;
}

/** Filtrerar efter våning (`"alla"` eller `1..N`) och sorterar deterministiskt. */
export function filtreraOchSorteraFasadBuller(
  rader: readonly FasadBullerSammanfattningRad[],
  valdVaning: number | "alla" = "alla",
  sortering: BullerTabellSortering = STANDARD_BULLER_TABELL_SORTERING,
): FasadBullerSammanfattningRad[] {
  const filtrerade =
    valdVaning === "alla" ? [...rader] : rader.filter((r) => r.vaning === valdVaning);

  filtrerade.sort((a, b) => {
    let cmp = 0;
    switch (sortering.kolumn) {
      case "laeq_max":
        cmp = jamforTalMedNullSist(a.laeq_max_dba, b.laeq_max_dba, sortering.stigande);
        break;
      case "lafmax_max":
        cmp = jamforTalMedNullSist(a.lafmax_max_dba, b.lafmax_max_dba, sortering.stigande);
        break;
      case "laeq_min":
        cmp = jamforTalMedNullSist(a.laeq_min_dba, b.laeq_min_dba, sortering.stigande);
        break;
      case "byggnad":
        cmp = a.byggnad_id.localeCompare(b.byggnad_id, "sv", { numeric: true });
        if (!sortering.stigande) cmp = -cmp;
        break;
      case "vaning":
        cmp = sortering.stigande ? a.vaning - b.vaning : b.vaning - a.vaning;
        break;
    }
    if (cmp !== 0) return cmp;
    const t1 = jamforTalMedNullSist(a.laeq_max_dba, b.laeq_max_dba, false);
    if (t1 !== 0) return t1;
    const t2 = jamforTalMedNullSist(a.lafmax_max_dba, b.lafmax_max_dba, false);
    if (t2 !== 0) return t2;
    const t3 = a.byggnad_id.localeCompare(b.byggnad_id, "sv", { numeric: true });
    if (t3 !== 0) return t3;
    return a.vaning - b.vaning;
  });

  return filtrerade;
}

export interface FasadBullerTabellOpts {
  rader: readonly FasadBullerSammanfattningRad[];
  allaVaningar: readonly number[];
  valdVaning: number | "alla";
  sortering: BullerTabellSortering;
  antalTotalt?: number;
  valdRad?: string | null;
}

function formateraToppKallorKort(toppKallor: readonly BullerToppKalla[] | undefined): string {
  if (!toppKallor || toppKallor.length === 0) return "–";
  return toppKallor
    .slice(0, 3)
    .map((k) => `${k.vag_id} (${formatera(k.andel_pct, 0)}%)`)
    .join(", ");
}

/** Renderar detaljvy för vald fasadpunkt med `[L_min, L_max]`, flaggskäl och topp-3 vägkällor. */
export function fasadPunktDetaljHtml(punkt: FasadBullerPunktPost): string {
  const intervallTxt =
    punkt.ljudniva_min_dba !== null && punkt.ljudniva_max_dba !== null
      ? `[${formatera(punkt.ljudniva_min_dba, 1)}, ${formatera(punkt.ljudniva_max_dba, 1)}] dB(A)`
      : punkt.laeq_24h_dba !== null
        ? `${formatera(punkt.laeq_24h_dba, 1)} dB(A)`
        : "–";
  const skalTxt = punkt.flagga_skal.length > 0 ? punkt.flagga_skal.join(" · ") : "Inga riskflaggor";
  const kallorHtml =
    punkt.topp_kallor.length > 0
      ? punkt.topp_kallor
          .slice(0, 3)
          .map(
            (k) =>
              `<span class="ar-kallmarke" style="font-size:11px;">${esc(k.vag_id)} · ${esc(formatera(k.andel_pct, 0))}%</span>`,
          )
          .join(" ")
      : `<span class="flode-dampad">Inga vägkällor redovisade</span>`;
  const metodEtikett = punkt.berakningsmetod ? ` · ${punkt.berakningsmetod}` : "";

  return `<div class="ar-bl-fasad-detalj-kort" data-bl-detalj-punkt="${esc(punkt.fasadpunkt_id)}" style="border:1px solid #d7cfc2;border-radius:6px;padding:7px 9px;background:#faf7f1;font-size:12px;display:flex;flex-direction:column;gap:4px;">
    <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;">
      <strong>${esc(punkt.byggnad_id || punkt.fasadpunkt_id)} · Plan ${punkt.vaning}${esc(metodEtikett)}</strong>
      <span>Intervall: <strong>${esc(intervallTxt)}</strong></span>
    </div>
    <div><span class="flode-dampad">Flaggor:</span> ${esc(skalTxt)}</div>
    <div style="display:flex;flex-wrap:wrap;gap:4px;align-items:center;"><span class="flode-dampad">Topp-3 vägar:</span> ${kallorHtml}</div>
  </div>`;
}

/** Renderar detaljvy för vald byggnad/våningsrad med `[L_min, L_max]`, flaggskäl och topp-3 källor. */
export function fasadRadDetaljHtml(rad: FasadBullerSammanfattningRad): string {
  const intervallTxt =
    rad.intervall_min_dba !== null &&
    rad.intervall_min_dba !== undefined &&
    rad.intervall_max_dba !== null &&
    rad.intervall_max_dba !== undefined
      ? `[${formatera(rad.intervall_min_dba, 1)}, ${formatera(rad.intervall_max_dba, 1)}] dB(A)`
      : rad.laeq_min_dba !== null && rad.laeq_max_dba !== null
        ? `[${formatera(rad.laeq_min_dba, 1)}, ${formatera(rad.laeq_max_dba, 1)}] dB(A)`
        : "–";
  const skal = bullerFlaggaSkal(rad.flaggor);
  const skalTxt = skal.length > 0 ? skal.join(" · ") : "Inga riskflaggor";
  const kallor = rad.topp_kallor ?? [];
  const kallorHtml =
    kallor.length > 0
      ? kallor
          .slice(0, 3)
          .map(
            (k) =>
              `<span class="ar-kallmarke" style="font-size:11px;">${esc(k.vag_id)} · ${esc(formatera(k.andel_pct, 0))}%</span>`,
          )
          .join(" ")
      : `<span class="flode-dampad">Inga vägkällor redovisade</span>`;

  return `<div class="ar-bl-fasad-detalj-kort" data-bl-detalj-rad="${esc(rad.byggnad_id)}:${rad.vaning}" style="border:1px solid #d7cfc2;border-radius:6px;padding:7px 9px;background:#faf7f1;font-size:12px;display:flex;flex-direction:column;gap:4px;">
    <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;">
      <strong>${esc(rad.byggnad_id)} · Plan ${rad.vaning}</strong>
      <span>Intervall: <strong>${esc(intervallTxt)}</strong></span>
    </div>
    <div><span class="flode-dampad">Flaggor (${esc(formatera(rad.antal_flaggade ?? 0, 0))} punkter):</span> ${esc(skalTxt)}</div>
    <div style="display:flex;flex-wrap:wrap;gap:4px;align-items:center;"><span class="flode-dampad">Topp-3 vägar:</span> ${kallorHtml}</div>
  </div>`;
}

/** Renderar våningsfilter och sorterbar byggnads-/våningstabell med tyst sida enligt SFS 2015:216. */
export function fasadBullerTabellHtml(opts: FasadBullerTabellOpts): string {
  const { rader, allaVaningar, valdVaning, sortering, valdRad = null } = opts;
  const total = opts.antalTotalt ?? rader.length;
  if (total === 0) return "";

  const harSkissDetaljer = rader.some(
    (r) =>
      (r.intervall_min_dba !== null && r.intervall_min_dba !== undefined) ||
      (r.flaggor ?? 0) > 0 ||
      (r.topp_kallor?.length ?? 0) > 0,
  );

  const pil = (kol: BullerTabellSorteringKolumn): string =>
    sortering.kolumn === kol ? (sortering.stigande ? " ↑" : " ↓") : "";

  const thKnapp = (kol: BullerTabellSorteringKolumn, etikett: string): string => {
    const aktiv = sortering.kolumn === kol;
    return `<button type="button" data-bl-sort="${esc(kol)}" aria-pressed="${aktiv}" style="border:0;background:transparent;padding:0;font:inherit;font-weight:700;color:inherit;cursor:pointer;text-align:left;white-space:nowrap;">${esc(etikett)}${esc(pil(kol))}</button>`;
  };

  const vaningKnappar = [
    `<button type="button" data-bl-vaning="alla" aria-pressed="${valdVaning === "alla"}">Alla våningar</button>`,
    ...allaVaningar.map(
      (v) => `<button type="button" data-bl-vaning="${v}" aria-pressed="${valdVaning === v}">Plan ${v}</button>`,
    ),
  ].join("");

  const raderHtml = rader
    .map((r) => {
      const farg = bullerFargForDba(r.laeq_max_dba);
      const prick = farg
        ? `<i aria-hidden="true" style="display:inline-block;width:10px;height:10px;margin-right:4px;vertical-align:-1px;border:1px solid rgba(0,0,0,.25);background:${esc(farg)}"></i>`
        : "";
      const laeqMinTxt = r.laeq_min_dba !== null ? formatera(r.laeq_min_dba, 1) : "–";
      const laeqMaxTxt = r.laeq_max_dba !== null ? formatera(r.laeq_max_dba, 1) : "–";
      const laeqCell =
        r.laeq_min_dba !== null || r.laeq_max_dba !== null
          ? `${prick}<span>${esc(laeqMinTxt)} / <strong>${esc(laeqMaxTxt)}</strong> dB(A)</span>`
          : "–";
      const lafmaxCell = r.lafmax_max_dba !== null ? `${esc(formatera(r.lafmax_max_dba, 1))} dB(A)` : "–";
      const statusText = r.har_tyst_sida
        ? "Tyst sida (klarar)"
        : r.klarar_2015_216
          ? "Klarar ≤ 60 dB(A)"
          : "Överskrider 2015:216";
      const statusStil = r.klarar_2015_216
        ? "border-color:#2f6b4f;color:#1f4b36;"
        : "border-color:#852720;color:#852720;";
      const radNyckel = `${r.byggnad_id}:${r.vaning}`;
      const radStil = valdRad === radNyckel ? ` style="background:#f5efe4;"` : "";
      const intervallCell =
        r.intervall_min_dba !== null &&
        r.intervall_min_dba !== undefined &&
        r.intervall_max_dba !== null &&
        r.intervall_max_dba !== undefined
          ? `[${formatera(r.intervall_min_dba, 1)}, ${formatera(r.intervall_max_dba, 1)}] dB(A)`
          : "–";
      const skal = bullerFlaggaSkal(r.flaggor);
      const flaggCell =
        skal.length > 0
          ? `<span title="${esc(skal.join(", "))}">${esc(skal[0] ?? "")}${skal.length > 1 ? ` (+${skal.length - 1})` : ""}</span>`
          : "–";
      const kallCell = formateraToppKallorKort(r.topp_kallor);
      const skissKolumner = harSkissDetaljer
        ? `<td>${esc(intervallCell)}</td><td>${flaggCell}</td><td>${esc(kallCell)}</td>`
        : "";

      return `<tr data-bl-fasad-rad="${esc(radNyckel)}"${radStil}>
        <td><strong>${esc(r.byggnad_id)}</strong></td>
        <td>Plan ${r.vaning}</td>
        <td>${laeqCell}</td>
        <td>${lafmaxCell}</td>
        <td><span class="ar-kallmarke" style="${statusStil}">${esc(statusText)}</span></td>
        ${skissKolumner}
      </tr>`;
    })
    .join("");

  const antalKol = harSkissDetaljer ? 8 : 5;
  const skissRubriker = harSkissDetaljer
    ? `<th>Intervall [L_min, L_max]</th><th>Flaggor</th><th>Topp-3 vägar</th>`
    : "";

  return `
    <div class="ar-bl-fasad-sektion" id="ar-bl-fasad-sektion" style="display:flex;flex-direction:column;gap:6px;margin-top:6px;">
      <div class="ar-bl-trafik-huvud">
        <span class="ar-sektion-rubrik">Fasadnivå &amp; tyst sida per våning (${esc(formatera(rader.length, 0))} av ${esc(formatera(total, 0))})</span>
      </div>
      <div class="flode-segment liten" role="group" aria-label="Filtrera fasadtabell på våning" style="display:flex;flex-wrap:wrap;gap:3px;">
        ${vaningKnappar}
      </div>
      <div class="ar-bl-trafik-tabell-ram">
        <div class="ar-bl-trafik-tabell-scroll">
          <table class="ar-bl-trafik-tabell ar-bl-fasad-tabell" aria-label="Buller per byggnad och våning">
            <thead>
              <tr>
                <th>${thKnapp("byggnad", "Byggnad")}</th>
                <th>${thKnapp("vaning", "Plan")}</th>
                <th>${thKnapp("laeq_max", "L_Aeq min/max")}</th>
                <th>${thKnapp("lafmax_max", "L_AFmax max")}</th>
                <th>Tyst sida / 2015:216</th>
                ${skissRubriker}
              </tr>
            </thead>
            <tbody>
              ${raderHtml || `<tr><td colspan="${antalKol}" class="flode-dampad">Inga fasadpunkter på vald våning.</td></tr>`}
            </tbody>
          </table>
        </div>
      </div>
    </div>`;
}

// Behåll typimporten Utbredning synlig för återexport om någon modul utökar tabellen senare.
export type { Utbredning as BullerUtbredningRef };
