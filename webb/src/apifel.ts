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
  constructor(meddelande: string, status: number, vantaMs: number | null = null) {
    super(meddelande);
    this.name = "ApiFel";
    this.status = status;
    this.vantaMs = vantaMs;
  }
}
