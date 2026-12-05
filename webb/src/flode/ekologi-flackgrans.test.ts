/*
 * Körs med `npm test`. Åtgärdsplanen paket 3.2 (W6): när nätverket ger fler habitatfläckar än serverns
 * tidsgräns räcker till visar ekologipanelen lösarens besked som en förklaring och pekar på det som går
 * att göra i panelen (byta habitatnätverk i listan, som räknar om), i stället för "kunde inte hämtas".
 */
import assert from "node:assert/strict";
import { test } from "node:test";

type Modul = Record<string, any>;
const htmlModul = async (): Promise<Modul> => (await import("./arbetsyta-html.ts")) as Modul;

const BESKED =
  "403 habitatfläckar för nätverket barrskog-nacka i området (105625 celler à 20 m). Serverns tidsgräns " +
  "räcker till högst 212 fläckar vid den upplösningen (skattat 431 s av serverns 300 s). Inte heller grövre " +
  "celler upp till 70 m (…) räcker. Välj ett annat habitatnätverk (…) eller ett mindre område.";

function panel(m: Modul, fel: string, natverk: number): string {
  const lista = [
    { natverk_id: "barrskog-nacka", visningsnamn: "Barrskog (Nacka)" },
    { natverk_id: "adellov-nacka", visningsnamn: "Ädellöv (Nacka)" },
  ].slice(0, natverk);
  return m.ekologiUtanVyHtml({
    info: null, harUnderlag: true, natverkLista: lista, valtNatverk: "barrskog-nacka", ekologi: null,
    ekologiFel: fel, ekologiLaddar: false, underlag: {}, ekoLagerHtml: "", dpcHtml: "",
  });
}

test("W6: för många fläckar visas som förklaring med nätverksvalet, inte som 'kunde inte hämtas'", async () => {
  const m = await htmlModul();
  assert.equal(typeof m.ekologiFelHtml, "function", "ekologiFelHtml saknas (före 3.2)");
  const h = panel(m, BESKED, 2);
  assert.match(h, /id="ar-natverk"/, "nätverkslistan ska finnas kvar så att rådet går att följa");
  assert.match(h, /id="ar-eko-for-manga"/);
  assert.match(h, /403 habitatfläckar för nätverket barrskog-nacka/);
  assert.match(h, /Välj ett annat habitatnätverk i listan ovan, så räknas ekologin om/);
  assert.doesNotMatch(h, /kunde inte hämtas/);
  // Bara ett nätverk att välja: rådet i panelen utelämnas (serverns besked står kvar).
  assert.doesNotMatch(panel(m, BESKED, 1), /id="ar-eko-rad"/);
});

test("W6: andra fel visas som förut", async () => {
  const m = await htmlModul();
  const h = panel(m, "Okänt projekt 'x'.", 2);
  assert.match(h, /Ekologikonnektivitet kunde inte hämtas: Okänt projekt/);
  assert.doesNotMatch(h, /id="ar-eko-for-manga"/);
});

test("W6: tidsgränsen för ekologi visas med rådet och nätverksvalet", async () => {
  const m = await htmlModul();
  const h = panel(
    m,
    "Körningen x misslyckades: SubprocTimeoutFel: Beräkningen överskred serverns tidsgräns (300 s) och avbröts. " +
      "Ekologins tid växer med antalet habitatfläckar: välj ett annat habitatnätverk …",
    2,
  );
  assert.match(h, /id="ar-eko-for-manga"/);
  assert.match(h, /Välj ett annat habitatnätverk i listan ovan/);
});
