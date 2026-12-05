/* Felklasser för API-anrop (egen fil utan beroenden så att ren logik och tester kan importera dem). */

export class OinloggadFel extends Error {
  constructor() {
    super("Inloggning krävs.");
    this.name = "OinloggadFel";
  }
}

/**
 * Fel från API:t med HTTP-status (0 = ingen kontakt med servern). Meddelandet är serverns svenska text.
 * `vantaMs` är serverns `Retry-After` i ms (vid 503), annars null.
 */
export class ApiFel extends Error {
  readonly status: number;
  readonly vantaMs: number | null;
  /** Serverns råd (`atgarder`, t.ex. i förhandsgranskningens 422), annars tom (W7). */
  readonly atgarder: readonly string[];
  constructor(meddelande: string, status: number, vantaMs: number | null = null, atgarder: readonly string[] = []) {
    super(meddelande);
    this.name = "ApiFel";
    this.status = status;
    this.vantaMs = vantaMs;
    this.atgarder = atgarder;
  }
}

/**
 * Felets text med serverns råd (W7): råden läggs till om de inte redan står i texten. Ingen egen
 * tolkning; bara serverns ord.
 */
export function felMedRad(e: unknown): string {
  const text = e instanceof Error ? e.message : String(e);
  if (!(e instanceof ApiFel)) return text;
  const nya = e.atgarder.map((a) => a.trim()).filter((a) => a && !text.includes(a));
  return nya.length > 0 ? `${text} Råd: ${nya.join(" ")}` : text;
}
