/*
 * Hämtning av resultatet för en vald vy i arbetsytan (ren logik, testad i `vantan-granskning.test.ts`).
 * Ett misslyckat anrop ger felet, så att panelen visar det med Försök igen i stället för
 * "Inga beräknade resultat" (W9, åtgärdsplanen paket 1.4).
 */

export interface VyResultat<R, M> {
  r: R | undefined;
  mark: M | null;
  /** Felet från resultatanropet, eller null. */
  fel: string | null;
}

export async function laddaVyResultat<R, M>(
  ny: { korning_id: string } | null,
  d: {
    cache: Map<string, R>;
    hamtaResultat: (korningId: string) => Promise<R>;
    /** Marksiffrorna, eller null när ämnet inte har några. Ett fel här ger bara `mark: null`. */
    hamtaMark: () => Promise<M | null> | null;
  },
): Promise<VyResultat<R, M>> {
  if (!ny) return { r: undefined, mark: null, fel: null };
  try {
    const r = d.cache.get(ny.korning_id) ?? (await d.hamtaResultat(ny.korning_id));
    d.cache.set(ny.korning_id, r);
    const markLofte = d.hamtaMark();
    const mark = markLofte ? await markLofte.catch(() => null) : null;
    return { r, mark, fel: null };
  } catch (e) {
    return { r: undefined, mark: null, fel: e instanceof Error ? e.message : String(e) };
  }
}
