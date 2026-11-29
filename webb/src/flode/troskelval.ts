/*
 * Tröskelläge för översvämmade ytor (Etapp 1C): rena typer, förval, validering, API-URL och HTML
 * utan DOM-beroende. Alla m²-ytor, andelar, maxdjup och antal berörda byggnader kommer uteslutande
 * från serverns deterministiska `/api/analys/troskel` (AGENTS.md regel 1 — klienten räknar aldrig
 * fram eller uppskattar ytor själv).
 */
import type { Teckenforklaring } from "../fragor-typer.ts";
import { esc } from "../sidor.ts";
import { formatera, formateraHogst } from "../tal.ts";

export type TroskelMaskLage = "klasser" | "varningsmask";

export const TROSKEL_MIN_CM = 2;
export const TROSKEL_MAX_CM = 300;
export const TROSKEL_VARNINGSMASK_FARG = "#b4462b";

export interface TroskelSnabbval {
  cm: number;
  etikett: string;
}

export const TROSKEL_SNABBVAL: ReadonlyArray<TroskelSnabbval> = [
  { cm: 2, etikett: "Alla (≥ 2 cm)" },
  { cm: 10, etikett: "≥ 10 cm" },
  { cm: 20, etikett: "≥ 20 cm" },
  { cm: 30, etikett: "≥ 30 cm" },
  { cm: 50, etikett: "≥ 50 cm" },
];

export interface TroskelVal {
  /** Vald tröskel i centimeter (2–300 cm; förval 2 cm = alla synliga celler). */
  minDjupCm: number;
  /** `"klasser"` behåller den blå 6-stegsskalan över tröskeln; `"varningsmask"` markerar i #b4462b. */
  maskLage: TroskelMaskLage;
  /** Skickar `skyfall_troskel_m` till Steg 3 (Rapport) för extra riskkarta. */
  taMedIRapport: boolean;
}

export const STANDARD_TROSKELVAL: TroskelVal = {
  minDjupCm: TROSKEL_MIN_CM,
  maskLage: "klasser",
  taMedIRapport: false,
};

export interface TroskelOmradeSiffror {
  yta_m2: number;
  andel_markyta_pct: number;
  markyta_totalt_m2?: number;
  max_djup_m: number;
  antal_byggnader_inom_1m?: number;
  byggnad_ids?: string[];
}

export interface TroskelAnalysSvar {
  format: string;
  projekt: string | null;
  korning_id: string;
  scenario: string;
  faktiskt_scenario: string;
  lager_id: string;
  min_djup_m: number;
  min_djup_mm: number;
  mask_lage: TroskelMaskLage;
  bild_url: string;
  utbredning: { x_min: number; y_min: number; x_max: number; y_max: number };
  pixelstorlek_m: number;
  har_projektpolygon: boolean;
  projektomrade: TroskelOmradeSiffror;
  hela_omradet: TroskelOmradeSiffror;
  schakt_artefakt_varning: string | null;
  teckenforklaring: Teckenforklaring;
}

/** Konverterar valt tröskeldjup i cm till meter med millimeterprecision. */
export function troskelMinDjupM(val: Pick<TroskelVal, "minDjupCm">): number {
  const cm = Number.isFinite(val.minDjupCm)
    ? Math.min(TROSKEL_MAX_CM, Math.max(TROSKEL_MIN_CM, Math.round(val.minDjupCm)))
    : TROSKEL_MIN_CM;
  return Math.round(cm * 10) / 1000;
}

/** Sant när tröskelläget förändrar kartvisningen jämfört med standard (≥ 2 cm, klasser). */
export function arTroskelAktiv(val: Pick<TroskelVal, "minDjupCm" | "maskLage">): boolean {
  return troskelMinDjupM(val) > 0.02 + 1e-9 || val.maskLage === "varningsmask";
}

/** Validerar ett tröskelval mot gränserna 2–300 cm. Returnerar svensk feltext eller null. */
export function valideraTroskelVal(val: Pick<TroskelVal, "minDjupCm">): string | null {
  if (!Number.isFinite(val.minDjupCm) || val.minDjupCm < TROSKEL_MIN_CM || val.minDjupCm > TROSKEL_MAX_CM) {
    return `Tröskeldjupet måste ligga mellan ${TROSKEL_MIN_CM} och ${TROSKEL_MAX_CM} cm.`;
  }
  return null;
}

/** Tolkar användarens fria centimeterfält (`2–300 cm`, heltal eller decimal som avrundas till cm). */
export function tolkaTroskelCm(text: string): { cm: number | null; fel: string | null } {
  const rent = text.trim().replace(/[\s\u00a0\u202f]/g, "").replace(",", ".");
  if (rent === "") {
    return { cm: null, fel: `Ange ett tröskeldjup mellan ${TROSKEL_MIN_CM} och ${TROSKEL_MAX_CM} cm.` };
  }
  if (!/^[+-]?(\d+(\.\d*)?|\.\d+)$/.test(rent)) {
    return { cm: null, fel: "Ange ett giltigt tal i centimeter (2–300 cm)." };
  }
  const n = Number(rent);
  if (!Number.isFinite(n) || n < TROSKEL_MIN_CM || n > TROSKEL_MAX_CM) {
    return { cm: null, fel: `Tröskeldjupet måste ligga mellan ${TROSKEL_MIN_CM} och ${TROSKEL_MAX_CM} cm.` };
  }
  return { cm: Math.round(n), fel: null };
}

/** Tröskelvärde i meter som skickas vidare till Steg 3 (Rapport), eller null om ej valt. */
export function troskelRapportVarde(val: TroskelVal): number | null {
  if (!val.taMedIRapport) return null;
  if (valideraTroskelVal(val) !== null) return null;
  return troskelMinDjupM(val);
}

/** Bygger exakt URL för `GET /api/analys/troskel`. */
export function troskelAnalysUrl(params: {
  projekt?: string | null;
  korningId: string;
  scenario: "fore" | "efter";
  minDjupM: number;
  maskLage: TroskelMaskLage;
}): string {
  const q = new URLSearchParams();
  if (params.projekt) q.set("projekt", params.projekt);
  q.set("korning_id", params.korningId);
  q.set("scenario", params.scenario);
  q.set("min_djup_m", String(Math.round(params.minDjupM * 1000) / 1000));
  q.set("mask_lage", params.maskLage);
  return `/api/analys/troskel?${q.toString()}`;
}

/**
 * Formaterar live-nyckeltalsraden direkt ur serverns `/api/analys/troskel`-svar:
 * `Projektområdet: X m² (Y %) · Z byggnader inom 1 m vid ≥ 20 cm`
 * Klienten räknar aldrig om ytor eller byggnadsantal.
 */
export function troskelNyckeltalRad(svar: TroskelAnalysSvar): string {
  const p = svar.projektomrade;
  const cm = formateraHogst(svar.min_djup_m * 100, 1);
  const yta = formatera(p.yta_m2, 0);
  const andel = formatera(p.andel_markyta_pct, 1);
  const antal = p.antal_byggnader_inom_1m ?? 0;
  const byggOrd = antal === 1 ? "byggnad" : "byggnader";
  return `Projektområdet: ${yta} m² (${andel} %) · ${formatera(antal, 0)} ${byggOrd} inom 1 m vid ≥ ${cm} cm`;
}

export interface TroskelPanelIn {
  val: TroskelVal;
  egetText: string;
  fel: string | null;
  svar: TroskelAnalysSvar | null;
  laddar: boolean;
  apiFel: string | null;
  scenarioEtikett?: string;
}

/** Ren C5-formgiven HTML för tröskelpanelen i Skyfall-fliken (Steg 2). */
export function troskelPanelHtml(inData: TroskelPanelIn): string {
  const { val, egetText, fel, svar, laddar, apiFel, scenarioEtikett } = inData;
  const knappar = TROSKEL_SNABBVAL.map(
    (s) =>
      `<button type="button" data-troskel-cm="${s.cm}" aria-pressed="${val.minDjupCm === s.cm && fel === null}">${esc(s.etikett)}</button>`,
  ).join("");
  const aktivCm = formateraHogst(troskelMinDjupM(val) * 100, 1);
  let nyckelHtml = "";
  if (laddar) {
    nyckelHtml = `<p class="flode-liten flode-dampad ar-troskel-nyckeltal" role="status" aria-live="polite">Beräknar tröskelyta vid ≥ ${esc(aktivCm)} cm …</p>`;
  } else if (apiFel) {
    nyckelHtml = `<p class="flode-fel flode-liten" role="alert">${esc(apiFel)}</p>`;
  } else if (svar) {
    const helaRad = svar.har_projektpolygon
      ? `<p class="flode-liten flode-dampad ar-troskel-hela">Hela beräkningsområdet: ${esc(formatera(svar.hela_omradet.yta_m2, 0))} m² (${esc(formatera(svar.hela_omradet.andel_markyta_pct, 1))} %) · maxdjup ${esc(formatera(svar.projektomrade.max_djup_m, 2))} m i projektområdet</p>`
      : `<p class="flode-liten flode-dampad ar-troskel-hela">Största djup: ${esc(formatera(svar.projektomrade.max_djup_m, 2))} m</p>`;
    const schaktHtml = svar.schakt_artefakt_varning
      ? `<p class="flode-liten ar-troskel-artefakt" role="status">${esc(svar.schakt_artefakt_varning)}</p>`
      : "";
    nyckelHtml = `<div class="ar-troskel-resultat" role="status" aria-live="polite">
      <p class="ar-troskel-nyckeltal">${esc(troskelNyckeltalRad(svar))}</p>
      ${helaRad}
      ${schaktHtml}
    </div>`;
  }
  const felHtml = fel ? `<p class="flode-fel flode-liten" role="alert">${esc(fel)}</p>` : "";
  const scenDel = scenarioEtikett ? ` <span class="flode-liten flode-dampad">(${esc(scenarioEtikett)})</span>` : "";

  return `<section class="ar-troskel" id="ar-troskel" aria-label="Djupgräns för översvämmade ytor">
    <div class="ar-sektion-rad">
      <span class="ar-sektion-rubrik">Visa vattendjup${scenDel}</span>
      <span class="flode-liten flode-dampad ar-troskel-aktiv">≥ ${esc(aktivCm)} cm</span>
    </div>
    <div class="flode-chips liten ar-troskel-chips" role="group" aria-label="Snabbval för tröskeldjup">${knappar}</div>
    <div class="ar-troskel-rad">
      <label class="ar-troskel-eget-falt" for="ar-troskel-eget">
        <span class="flode-liten flode-dampad">Egen gräns (cm)</span>
        <input id="ar-troskel-eget" type="text" inputmode="numeric" data-troskel-eget="cm" value="${esc(egetText)}" placeholder="20" autocomplete="off" aria-label="Egen djupgräns i centimeter (2 till 300)" />
      </label>
      <div class="flode-segment liten ar-troskel-lage" role="group" aria-label="Visningsläge för djupgräns">
        <button type="button" data-troskel-lage="klasser" aria-pressed="${val.maskLage === "klasser"}">Djupklasser</button>
        <button type="button" data-troskel-lage="varningsmask" aria-pressed="${val.maskLage === "varningsmask"}">Varningsmask</button>
      </div>
    </div>
    ${felHtml}
    ${nyckelHtml}
    <label class="flode-kryss ar-troskel-rapport">
      <input type="checkbox" data-troskel-rapport="1"${val.taMedIRapport ? " checked" : ""} />
      <span>Ta med som riskkarta i rapporten (≥ ${esc(aktivCm)} cm)</span>
    </label>
  </section>`;
}

/** Läser sparat TroskelVal från okänd JSON (t.ex. sessionStorage) med säkra förval. */
export function lasTroskelVal(ra: unknown): TroskelVal {
  if (!ra || typeof ra !== "object") return { ...STANDARD_TROSKELVAL };
  const o = ra as Record<string, unknown>;
  const cm =
    typeof o.minDjupCm === "number" && Number.isFinite(o.minDjupCm) && o.minDjupCm >= TROSKEL_MIN_CM && o.minDjupCm <= TROSKEL_MAX_CM
      ? Math.round(o.minDjupCm)
      : TROSKEL_MIN_CM;
  const maskLage: TroskelMaskLage = o.maskLage === "varningsmask" ? "varningsmask" : "klasser";
  const taMedIRapport = o.taMedIRapport === true;
  return { minDjupCm: cm, maskLage, taMedIRapport };
}
