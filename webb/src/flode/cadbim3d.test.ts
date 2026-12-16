/*
 * Körs med `npm test`. 3D-avsnittet i CAD/BIM-panelen (`cadbim3d.ts`): förifyllda roller,
 * importkroppen (inga tysta förval för origo) och visningen.
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  byggTerrangKropp,
  foreslagenZJustering,
  modell3dTerrangUrl,
  terrangHtml,
  type TerrangForslagSvar,
  bygg3dImportKropp,
  forvaldaRoller,
  modell3dHtml,
  modell3dLasUrl,
  nyttModell3dTillstand,
  tillampaLas,
  type Import3dSvar,
  type Las3dSvar,
} from "./cadbim3d.ts";

const LAS: Las3dSvar = {
  format: "floden-import3d-las/v1",
  projekt_id: "p1",
  uppladdning_id: "0123456789abcdef",
  filnamn: "Svardsliljan_v5.3dm",
  filtyp: "3dm",
  storlek_byte: 80 * 1024 * 1024,
  enhet: "Meters",
  georeferens: null,
  lager: [
    { namn: "01 Terräng", trianglar: 120000, forslag: "terrang" },
    { namn: "02 Byggnader", trianglar: 5000, forslag: "byggnad" },
    { namn: "25 Fönster", trianglar: 108360, forslag: "ignorera" },
    { namn: "10 Asfalt <b>", trianglar: 1775, forslag: null },
  ],
  ej_mesh: { PolylineCurve: 3155 },
  varningar: [],
  max_byte: 300 * 1024 * 1024,
};

test("förslagen fyller rollerna, lager utan förslag blir Ignorera", () => {
  const r = forvaldaRoller(LAS.lager);
  assert.deepEqual(r, {
    "01 Terräng": "terrang",
    "02 Byggnader": "byggnad",
    "25 Fönster": "ignorera",
    "10 Asfalt <b>": "ignorera",
  });
});

test("modell3dLasUrl kodar projekt och filnamn", () => {
  assert.equal(modell3dLasUrl("p 1", "a b.3dm"), "/api/projekt/p%201/cad/3d/las?filnamn=a%20b.3dm");
});

test("importkroppen kräver origo när filen saknar georeferens", () => {
  const t = nyttModell3dTillstand();
  assert.throws(() => bygg3dImportKropp(t), /Välj en 3D-fil/);
  tillampaLas(t, LAS);
  assert.equal(t.geoLage, "angiven");
  assert.throws(() => bygg3dImportKropp(t), /Ange origo/);
  t.e = "150 500,29";
  t.n = "6575957,42";
  const k = bygg3dImportKropp(t);
  assert.deepEqual(k.georeferens, {
    lage: "angiven",
    ursprung_e_m: 150500.29,
    ursprung_n_m: 6575957.42,
    ursprung_z_m: 0,
  });
  assert.equal(k.upplosning_m, 0.5);
  assert.equal((k.roller as Record<string, string>)["10 Asfalt <b>"], "ignorera");

  t.geoLage = "kontrollpunkter";
  assert.throws(() => bygg3dImportKropp(t), /kontrollpunkter/);
  const kp = { filnamn: "trad.gpkg", innehall_base64: "AAAA" };
  assert.throws(() => bygg3dImportKropp(t, kp), /Ange Z/);
  t.z = "0";
  const k2 = bygg3dImportKropp(t, kp);
  assert.deepEqual(k2.georeferens, { lage: "kontrollpunkter", ursprung_z_m: 0, kontrollpunkter: kp });

  for (const l of LAS.lager) t.roller[l.namn] = "ignorera";
  assert.throws(() => bygg3dImportKropp(t, kp), /Alla lager/);
});

test("filens georeferens väljs när den finns", () => {
  const t = nyttModell3dTillstand();
  tillampaLas(t, { ...LAS, georeferens: { ursprung_e_m: 1, ursprung_n_m: 2, ursprung_z_m: 3, kalla: "fil" } });
  assert.equal(t.geoLage, "fil");
  assert.deepEqual(bygg3dImportKropp(t).georeferens, { lage: "fil" });
});

test("visningen listar lagren med valbara roller och escapar namn", () => {
  const t = nyttModell3dTillstand();
  assert.match(modell3dHtml(t), /Välj 3D-modell/);
  tillampaLas(t, LAS);
  const html = modell3dHtml(t);
  assert.match(html, /Svardsliljan_v5\.3dm/);
  assert.equal((html.match(/data-m3d-lager=/g) ?? []).length, 4);
  assert.match(html, /10 Asfalt &lt;b&gt;/);
  assert.doesNotMatch(html, /<b>/);
  assert.match(html, /PolylineCurve/);
  assert.match(html, /name="ar-m3d-geo" value="fil" disabled/);
  assert.doesNotMatch(html, /Uppaxel/);
  assert.match(modell3dHtml({ ...t, las: { ...LAS, filtyp: "obj" } }), /Uppaxel/);
});

test("resultatet visar origo, kontrollpunkternas avvikelse och nedladdningar", () => {
  const t = nyttModell3dTillstand();
  tillampaLas(t, LAS);
  t.svar = {
    varningar: ["Terrängrastret har 3 celler utan triangel (NaN)."],
    import3d: {
      georeferens: { ursprung_e_m: 150500.29, ursprung_n_m: 6575957.42, ursprung_z_m: 0, kalla: "skattad ur trad.gpkg:Tradtyp" },
      antal: { byggnader: 132, trad: 1695 },
      terrang: { upplosning_m: 1, rader: 797, kolumner: 871, tomma_celler: 3, min_rh2000_m: 15.76, max_rh2000_m: 50.89 },
      forskjutningsskattning: { antal_par: 1580, median_avvikelse_m: 0.15, p95_avvikelse_m: 0.41, max_avvikelse_m: 0.49 },
      nedladdningar: { gpkg: "/api/projekt/p1/cad/3d/0123456789abcdef/modell.gpkg", terrang: "/api/projekt/p1/cad/3d/0123456789abcdef/terrang.tif" },
    },
  } as unknown as Import3dSvar;
  t.inlagt = { antalHus: 132, antalYtor: 0, antalLinjer: 0, antalTrad: 1695 };
  const html = modell3dHtml(t);
  assert.match(html, /1[\s ]?580 par/);
  assert.match(html, /modell\.gpkg/);
  assert.match(html, /terrang\.tif/);
  assert.match(html, /skattad ur trad\.gpkg/);
  assert.match(html, /NaN/);
});

const TERR: TerrangForslagSvar = {
  format: "floden-import3d-terrang/v1",
  feature: {
    type: "Feature",
    geometry: { type: "Polygon", coordinates: [[[0, 0], [10, 0], [10, 10], [0, 0]]] },
    properties: { roll: "mark", terrang: { format: "floden-hojdraster/v1", skarv_m: 10 } },
  },
  cellstorlek_m: 1,
  projektets_cellstorlek_m: 1,
  skarv_m: 10,
  z_justering_m: 0,
  terrang: { cellstorlek_m: 1, celler: 1000, fyllda_celler: 4, area_m2: 1000, kodad_byte: 900 },
  kant_fore_justering: { punkter: 120, median_m: 0.62, p05_m: 0.5, p95_m: 0.8 },
  kant: { punkter: 120, median_m: 0.62, p05_m: 0.5, p95_m: 0.8 },
};

test("terrängen till förslaget: URL, kropp och föreslagen Z-justering", () => {
  assert.equal(modell3dTerrangUrl("p 1", "ab12"), "/api/projekt/p%201/cad/3d/ab12/terrang");
  const t = nyttModell3dTillstand();
  assert.deepEqual(byggTerrangKropp(t), { skarv_m: 10 });
  t.terrSkarv = "5,5";
  t.terrCell = "2";
  t.terrJust = "\u22120,62";
  assert.deepEqual(byggTerrangKropp(t), { skarv_m: 5.5, cellstorlek_m: 2, z_justering_m: -0.62 });
  t.terrSkarv = "tio";
  assert.throws(() => byggTerrangKropp(t), /Skarvens bredd/);
  assert.equal(foreslagenZJustering(TERR), -0.62);
  assert.equal(foreslagenZJustering({ ...TERR, kant: { punkter: 120, median_m: 0.04 } }), null);
  assert.equal(foreslagenZJustering({ ...TERR, kant: { punkter: 0 } }), null);
});

test("terrängavsnittet visar kantens skillnad och varnar för fel Z", () => {
  const t = nyttModell3dTillstand();
  t.terrSvar = TERR;
  const html = terrangHtml(t);
  assert.match(html, /Lägg in terrängen i förslaget/);
  assert.match(html, /0,62 m över befintlig mark/);
  assert.match(html, /data-just="-0.62"/);
  t.terrSvar = { ...TERR, kant: { punkter: 120, median_m: 0.02, p05_m: -0.05, p95_m: 0.06 } };
  assert.doesNotMatch(terrangHtml(t), /ar-m3d-tjustera/);
  t.terrInlagd = true;
  assert.match(terrangHtml(t), /lager <strong>Mark<\/strong>/);
});
