/* Projektrollen i webben (W12): ren logik utan beroenden, så att alla paneler kan använda den. */

/** Förklaringen vid avstängda knappar för läsare. Servern kräver utredare för att spara och räkna. */
export const LASARE_TEXT = "Du har läsrätt i projektet. Att rita och räkna kräver rollen utredare.";

/**
 * Sant när servern har lämnat ut rollen läsare för projektet (`roll` i `GET /api/projekt`). Okänd
 * roll (inloggning av, eller projektet saknas i listan) ger falskt: servern avgör då som förut.
 */
export function arLasare(roll: string | null | undefined): boolean {
  return roll === "lasare";
}

/** Attribut för en knapp som läsare inte får använda: avstängd med förklaringen som titel. */
export function lasarSparr(lasare: boolean | undefined): string {
  return lasare ? ` disabled title="${LASARE_TEXT}"` : "";
}

/** Raden med förklaringen under en avstängd knapp, eller tom. */
export function lasarRad(lasare: boolean | undefined): string {
  return lasare ? `<p class="flode-liten flode-dampad ar-lasare-rad">${LASARE_TEXT}</p>` : "";
}
