/*
 * Uppföljningen av ett rapportjobb (W15, åtgärdsplanen paket 1.4): samma regler som väntan på en
 * beräkning (`vantan.ts`). Ren logik med inskjuten klient och klocka, så att den kan köras i test;
 * `rapport.ts` anropar `steg` från sin tidtagare och ritar det som kommer tillbaka.
 */
import type { RapportJobb } from "../types.ts";
import { formatera } from "../tal.ts";
import { efterFel, efterSvar, harStannat, nyVakt, type Vakt } from "./vantan.ts";

/** Hur länge jobbets status får stå helt still innan uppföljningen ger upp. */
export const RAPPORT_STILLA_GRANS_MS = 10 * 60_000;

export interface RapportSteg {
  /** Jobbet att visa; null när uppföljningen gav upp. */
  jobb: RapportJobb | null;
  /** Besked eller fel att visa, eller null. */
  fel: string | null;
  /** Sant när tidtagaren ska stoppas (jobbet är klart eller fel, eller uppföljningen gav upp). */
  slut: boolean;
}

function pagar(j: RapportJobb): boolean {
  return j.status === "ko" || j.status === "kor";
}

export function skapaRapportFoljare(
  hamta: (statusUrl: string) => Promise<RapportJobb>,
  regler: { basMs?: number; maxFelIRad?: number; stillaGransMs?: number; nu?: () => number } = {},
): { borja: () => void; steg: (jobb: RapportJobb) => Promise<RapportSteg | null> } {
  const nu = regler.nu ?? Date.now;
  const basMs = regler.basMs ?? 1500;
  const gransMs = regler.stillaGransMs ?? RAPPORT_STILLA_GRANS_MS;
  let vakt: Vakt = nyVakt(nu());
  let upptagen = false;
  return {
    borja: () => {
      vakt = nyVakt(nu());
    },
    /** Ett varv: null betyder att inget anrop gjordes (ett anrop pågår eller väntetiden efter fel). */
    steg: async (jobb) => {
      if (upptagen || nu() < vakt.nastaForsokMs) return null;
      upptagen = true;
      let nytt: RapportJobb;
      try {
        nytt = await hamta(jobb.status_url);
      } catch (e) {
        const { vakt: ny, beslut } = efterFel(vakt, e, nu(), { basMs, maxFelIRad: regler.maxFelIRad });
        vakt = ny;
        if (beslut.slag === "forsok_igen") return { jobb, fel: beslut.text, slut: false };
        return {
          jobb: null,
          fel: `${beslut.text.replace("Beräkningen", "Rapporten")} Ladda om sidan om en stund för att se om den blev klar.`,
          slut: true,
        };
      } finally {
        upptagen = false;
      }
      vakt = efterSvar(vakt, `${nytt.status}|${nytt.steg_nr}|${nytt.steg ?? ""}|${nytt.text}`, nu());
      if (pagar(nytt) && harStannat(vakt, nu(), gransMs)) {
        return {
          jobb: null,
          fel: `Rapporten har inte kommit vidare på ${formatera(gransMs / 60_000, 0)} min och kan ha fastnat på servern. Ladda om sidan senare för att se om den blev klar, eller skapa den igen.`,
          slut: true,
        };
      }
      return { jobb: nytt, fel: null, slut: !pagar(nytt) };
    },
  };
}
