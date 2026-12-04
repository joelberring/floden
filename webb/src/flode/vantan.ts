/*
 * Regler för att vänta på något som servern gör (en beräkning eller ett rapportjobb): ren logik utan
 * DOM eller tidtagare, så att den kan testas (`vantan.test.ts`). Åtgärdsplanen paket 1.4 (W1, W4, W15).
 *
 * - Ett tillfälligt fel i statusanropet (`ApiFel` med status 0 = ingen kontakt, eller 408, 429, 502,
 *   503, 504; `lasJson` ger även svar som inte är JSON som `ApiFel` med HTTP-status) avslutar inte väntan: nästa försök görs efter en växande väntetid, och först efter `maxFelIRad`
 *   fel i rad ger klienten upp. Övriga fel (till exempel 404 eller 403) är slutgiltiga.
 * - Står statusen helt still (samma status, samma framsteg, samma köplats) längre än gränsen räknas
 *   väntan som stillastående. Servern avbryter en barnprocess efter 300 s (`FLODEN_JOBB_MAX_TID_S`),
 *   så sju minuter utan någon ändring betyder att något har fastnat.
 */
import { ApiFel, OinloggadFel } from "../apifel.ts";
import { formatera } from "../tal.ts";

/** Fel i rad innan klienten ger upp. Med växande väntetid täcker sex försök knappt en minut (en omstart). */
export const STANDARD_MAX_FEL_I_RAD = 6;
/** Längsta väntetid mellan två försök efter fel. */
export const TAK_VANTETID_MS = 20_000;
/** Hur länge statusen får stå helt still innan väntan räknas som fastnad. */
export const STANDARD_STILLA_GRANS_MS = 7 * 60_000;

const TILLFALLIGA_STATUS = new Set([0, 408, 429, 502, 503, 504]);

/**
 * Sant bara för fel som kan gå över av sig själva: `ApiFel` med status 0 (ingen kontakt; `lasJson` gör
 * om nätfel till det) eller 408, 429, 502, 503, 504 (proxyn, en server som startar om, en full kö).
 * Allt annat, även `TypeError` (ett programmeringsfel i klienten), är slutgiltigt och visas direkt.
 */
export function arTillfalligtFel(e: unknown): boolean {
  if (e instanceof OinloggadFel) return false;
  return e instanceof ApiFel && TILLFALLIGA_STATUS.has(e.status);
}

export interface Vakt {
  felIRad: number;
  /** Tidigaste tidpunkt (ms) för nästa statusanrop; 0 = när som helst. */
  nastaForsokMs: number;
  /** Senaste gången statusen ändrades (ms). */
  senastAndradMs: number;
  signatur: string | null;
}

export function nyVakt(nuMs: number): Vakt {
  return { felIRad: 0, nastaForsokMs: 0, senastAndradMs: nuMs, signatur: null };
}

/** Efter ett lyckat statusanrop: felräkningen nollställs, och en ändrad signatur räknas som liv. */
export function efterSvar(v: Vakt, signatur: string, nuMs: number): Vakt {
  const andrad = signatur !== v.signatur;
  return { felIRad: 0, nastaForsokMs: 0, senastAndradMs: andrad ? nuMs : v.senastAndradMs, signatur };
}

export function harStannat(v: Vakt, nuMs: number, gransMs: number): boolean {
  return nuMs - v.senastAndradMs >= gransMs;
}

export function felText(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

export type FelBeslut =
  | { slag: "forsok_igen"; forsok: number; av: number; text: string }
  | { slag: "ge_upp"; text: string };

/** Efter ett misslyckat statusanrop: försök igen (med väntetid) eller ge upp, och vad användaren ska läsa. */
export function efterFel(
  v: Vakt,
  e: unknown,
  nuMs: number,
  regler: { basMs: number; maxFelIRad?: number },
): { vakt: Vakt; beslut: FelBeslut } {
  const max = Math.max(1, regler.maxFelIRad ?? STANDARD_MAX_FEL_I_RAD);
  const felIRad = v.felIRad + 1;
  if (!arTillfalligtFel(e)) {
    return { vakt: { ...v, felIRad }, beslut: { slag: "ge_upp", text: `Floden kunde inte fråga servern om läget: ${felText(e)}` } };
  }
  if (felIRad >= max) {
    return {
      vakt: { ...v, felIRad },
      beslut: {
        slag: "ge_upp",
        text: `Servern svarade inte på ${formatera(max, 0)} försök i rad (${felText(e)}). Beräkningen kan fortfarande pågå på servern.`,
      },
    };
  }
  const vantaMs = Math.min(TAK_VANTETID_MS, Math.max(1, regler.basMs) * 2 ** (felIRad - 1));
  return {
    vakt: { ...v, felIRad, nastaForsokMs: nuMs + vantaMs },
    beslut: {
      slag: "forsok_igen",
      forsok: felIRad,
      av: max,
      text: `Servern svarar inte just nu. Försöker igen (${formatera(felIRad, 0)} av ${formatera(max, 0)}) …`,
    },
  };
}

/** Besked när statusen stått still längre än gränsen. */
export function stillaText(gransMs: number): string {
  const min = gransMs / 60_000;
  const tid = min >= 1 ? `${formatera(Math.round(min), 0)} min` : `${formatera(Math.round(gransMs / 1000), 0)} s`;
  return `Beräkningen har inte kommit vidare på ${tid} och kan ha fastnat på servern. Räkna igen eller ladda om sidan senare; kvarstår det, kontakta den som driftar Floden.`;
}

/** Synlig text vid Avbryt-knappen: väntan slutar, beräkningen gör det inte. */
export const AVBRYT_NOT = "Avbryt slutar bara vänta här; beräkningen fortsätter på servern.";

export const AVBRUTEN_TEXT =
  "Du slutade vänta på beräkningen. Den kan fortfarande pågå på servern; ladda om sidan senare för att se resultatet.";
