/*
 * Väntan på ett synkront analysanrop (ekologi, GYF, UTCI, luftskiss): åtgärdsplanen paket 2.3 (W5, W8).
 * Ren logik utan DOM, testad i `analysvantan.test.ts`. Reglerna för försök och väntetid är desamma som
 * för väntan på en körning (`vantan.ts`, paket 1.4); här tillämpas de på ett anrop som servern nekar
 * med 503 (alla beräkningsplatser upptagna, `Retry-After`).
 *
 * - 503 betyder att servern inte har börjat räkna. Klienten väntar och försöker igen: väntetiden är den
 *   växande väntetiden ur `efterFel`, men aldrig kortare än serverns `Retry-After`. Under tiden visas
 *   "väntar på ledig plats", inte ett fel. Efter `maxForsok` försök ges upp med ett tydligt fel. Ber servern
 *   om längre väntan än `TAK_RETRY_AFTER_MS` ges upp direkt med besked.
 * - Andra fel (även 502/504, där servern kan ha börjat räkna) försöks inte igen här; de visas direkt.
 * - En gemensam tidsgräns för hela väntan, alla försök och pauser (samma gräns som för en körning som står
 *   still), och Avbryt via `AbortSignal`.
 *   Avbryt slutar bara vänta i klienten; servern kan räkna klart ändå.
 * - `ettAnropAtGangen`: ett pågående anrop med samma nyckel återanvänds i stället för att ett nytt startas;
 *   ett anrop med en annan nyckel avbryter det förra (W5, ekologi).
 */
import { ApiFel } from "../apifel.ts";
import { esc } from "../sidor.ts";
import { formatera } from "../tal.ts";
import { efterFel, felText, nyVakt, STANDARD_MAX_FEL_I_RAD, STANDARD_STILLA_GRANS_MS, type Vakt } from "./vantan.ts";

/** Första väntetiden efter ett 503 (dubblas, högst `TAK_VANTETID_MS` i `vantan.ts`). */
export const ANALYS_BAS_MS = 2_000;
/** Tidsgräns för hela väntan på ett analysanrop (alla försök och pauser): samma som för en körning som står still (7 min). */
export const ANALYS_TIDSGRANS_MS = STANDARD_STILLA_GRANS_MS;
/** Längsta `Retry-After` som klienten väntar ut; ber servern om mer ges upp direkt. */
export const TAK_RETRY_AFTER_MS = 60_000;

export class AnalysAvbruten extends Error {
  constructor() {
    super("Du slutade vänta på analysen. Den kan räknas klart på servern ändå; kör analysen igen för att hämta den.");
    this.name = "AnalysAvbruten";
  }
}

export function arUpptagen(e: unknown): boolean {
  return e instanceof ApiFel && e.status === 503;
}

export function vantarPaPlatsText(forsok: number, av: number): string {
  return `Servern är upptagen med andra beräkningar. Väntar på ledig plats (försök ${formatera(forsok, 0)} av ${formatera(av, 0)}) …`;
}

export function upptagenGeUppText(av: number, e: unknown): string {
  return `Servern var upptagen med andra beräkningar vid ${formatera(av, 0)} försök i rad (${felText(e)}). Försök igen om en stund.`;
}

export function forLangVantanText(vantaMs: number): string {
  return `Servern är upptagen och ber om längre väntan än ${formatera(Math.round(TAK_RETRY_AFTER_MS / 1000), 0)} s (${formatera(Math.ceil(vantaMs / 1000), 0)} s). Försök igen senare.`;
}

/** Noten vid Avbryt medan klienten väntar på ledig plats: servern har inte börjat räkna. */
export const AVBRYT_LEDIG_PLATS_NOT = "Avbryt slutar vänta på ledig plats; servern har inte börjat räkna.";
/** Noten vid Avbryt medan ett synkront analysanrop pågår. */
export const AVBRYT_ANALYS_NOT = "Avbryt slutar bara vänta här; analysen kan fortsätta på servern.";

export function tidsgransText(gransMs: number): string {
  const min = gransMs / 60_000;
  const tid = min >= 1 ? `${formatera(Math.round(min), 0)} min` : `${formatera(Math.round(gransMs / 1000), 0)} s`;
  return `Analysen gav inget svar på ${tid} och avbröts i klienten. Den kan ha fastnat på servern; försök igen senare.`;
}

export interface AnalysVantanOpts {
  /** Avbryt från användaren. */
  signal?: AbortSignal;
  /** Anropas med texten "väntar på ledig plats …" före varje nytt försök. */
  vidVantan?: (text: string) => void;
  maxForsok?: number;
  basMs?: number;
  tidsgransMs?: number;
  /** För tester: väntan och klocka. */
  sov?: (ms: number, signal: AbortSignal) => Promise<void>;
  nu?: () => number;
}

function sovMedAvbrott(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal.aborted) return resolve();
    const tid = setTimeout(() => { signal.removeEventListener("abort", klar); resolve(); }, ms);
    const klar = (): void => { clearTimeout(tid); resolve(); };
    signal.addEventListener("abort", klar, { once: true });
  });
}

/**
 * Kör `anrop` med 503-väntan, tidsgräns och Avbryt. `anrop` får en `AbortSignal` som avbryts vid Avbryt
 * eller tidsgräns och ska skickas vidare till `fetch`.
 */
export async function korAnalys<T>(anrop: (signal: AbortSignal) => Promise<T>, opts: AnalysVantanOpts = {}): Promise<T> {
  const nu = opts.nu ?? Date.now;
  const sov = opts.sov ?? sovMedAvbrott;
  const max = Math.max(1, opts.maxForsok ?? STANDARD_MAX_FEL_I_RAD);
  const basMs = opts.basMs ?? ANALYS_BAS_MS;
  const gransMs = opts.tidsgransMs ?? ANALYS_TIDSGRANS_MS;
  const yttre = opts.signal;
  let vakt: Vakt = nyVakt(nu());
  const slutMs = nu() + gransMs;
  for (;;) {
    if (yttre?.aborted) throw new AnalysAvbruten();
    const ctrl = new AbortController();
    let tidenUte = false;
    const tid = setTimeout(() => { tidenUte = true; ctrl.abort(); }, Math.max(0, slutMs - nu()));
    const avbryt = (): void => ctrl.abort();
    yttre?.addEventListener("abort", avbryt, { once: true });
    try {
      return await anrop(ctrl.signal);
    } catch (e) {
      if (yttre?.aborted) throw new AnalysAvbruten();
      if (tidenUte) throw new ApiFel(tidsgransText(gransMs), 408);
      if (!arUpptagen(e)) throw e;
      const ut = efterFel(vakt, e, nu(), { basMs, maxFelIRad: max });
      vakt = ut.vakt;
      if (ut.beslut.slag === "ge_upp") throw new ApiFel(upptagenGeUppText(max, e), 503);
      const retryMs = (e as ApiFel).vantaMs ?? 0;
      if (retryMs > TAK_RETRY_AFTER_MS) throw new ApiFel(forLangVantanText(retryMs), 503, retryMs);
      const vantaMs = Math.max(vakt.nastaForsokMs - nu(), retryMs, 0);
      if (nu() + vantaMs >= slutMs) throw new ApiFel(tidsgransText(gransMs), 408);
      opts.vidVantan?.(vantarPaPlatsText(ut.beslut.forsok, ut.beslut.av));
      const sovCtrl = new AbortController();
      const avbrytSov = (): void => sovCtrl.abort();
      yttre?.addEventListener("abort", avbrytSov, { once: true });
      try {
        await sov(vantaMs, sovCtrl.signal);
      } finally {
        yttre?.removeEventListener("abort", avbrytSov);
      }
    } finally {
      clearTimeout(tid);
      yttre?.removeEventListener("abort", avbryt);
    }
  }
}

export interface EttAnropAtGangen<T> {
  /** Samma nyckel som ett pågående anrop: samma löfte. Annan nyckel: det förra avbryts och ett nytt startas. */
  hamta(nyckel: string, skapa: (signal: AbortSignal) => Promise<T>): Promise<T>;
  /** Avbryter det pågående anropet (knappen Avbryt). */
  avbryt(): void;
  pagar(): boolean;
}

export function ettAnropAtGangen<T>(): EttAnropAtGangen<T> {
  let pag: { nyckel: string; lofte: Promise<T>; ctrl: AbortController } | null = null;
  return {
    hamta(nyckel, skapa) {
      if (pag && pag.nyckel === nyckel && !pag.ctrl.signal.aborted) return pag.lofte;
      pag?.ctrl.abort();
      const ctrl = new AbortController();
      const lofte = skapa(ctrl.signal);
      const post = { nyckel, lofte, ctrl };
      pag = post;
      const slapp = (): void => { if (pag === post) pag = null; };
      lofte.then(slapp, slapp);
      return lofte;
    },
    avbryt() {
      pag?.ctrl.abort();
      pag = null;
    },
    pagar: () => pag !== null,
  };
}

/**
 * `laddarHtml` är färdig HTML (skrivs av klienten), `vantText` kommer från `korAnalys` och escapas.
 * Raden medan ett analysanrop pågår: vad som händer ("Beräknar …" eller "väntar på ledig plats …"),
 * knappen Avbryt och en synlig not om vad Avbryt gör (samma mönster som paket 1.4): under väntan på ledig plats
 * har servern inte börjat räkna, under ett pågående anrop kan analysen fortsätta på servern.
 */
export function analysVantarHtml(laddarHtml: string, vantText: string | null | undefined, avbrytId: string, statusId = ""): string {
  const idAttr = statusId ? ` id="${esc(statusId)}"` : "";
  const not = vantText ? AVBRYT_LEDIG_PLATS_NOT : AVBRYT_ANALYS_NOT;
  return `<p class="flode-liten flode-dampad"${idAttr} role="status">${vantText ? esc(vantText) : laddarHtml}</p>`
    + `<p class="flode-liten flode-dampad"><button type="button" class="flode-knapp diskret liten" id="${esc(avbrytId)}">Avbryt</button> ${esc(not)}</p>`;
}
