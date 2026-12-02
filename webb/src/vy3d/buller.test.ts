/*
 * Körs med `npm test`. Deterministiska tester för `vy3d/buller.ts` (utan Three.js):
 * - 9-stegs färgblindsäker bullerpalett (`<45` .. `>=70 dB(A)` + `null`/`NaN` -> grå `[154,154,154]`),
 * - EPSG:3011 + RH 2000-tolkning av `fasad_buller.geojson` + fallback på `markHojd`,
 * - `tyst_sida` per `(byggnad_id, vaning)` och säker `null`-hantering,
 * - Våningsfiltrering (`Alla våningar` vs `Plan N`) och `L_Aeq` / `L_AFmax`-växling med 1:1 `urval`,
 * - Svensk hovringstext via `formateraBullerHover`.
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import { LagerLista } from "../karta/lager.ts";
import {
  BULLER_PALETT,
  BULLER_TECKENFORKLARING,
  byggBuller3dUnderlag,
  byggBullerPunktBuffert,
  formateraBullerHover,
  synkaBuller3dLagerLage,
} from "./buller.ts";
import { fargFor, hexTillRgb, punktFarger } from "./farger.ts";

const ORIGO = { e: 150000, n: 6580000, z: 10 };

const EXEMPEL_FASAD_GEOJSON = {
  type: "FeatureCollection",
  features: [
    {
      type: "Feature",
      geometry: { type: "Point", coordinates: [150020, 6580030] },
      properties: {
        fasadpunkt_id: "fp_1",
        byggnad_id: "B1",
        vaning: 1,
        hojd_over_mark_m: 2.0,
        z_rh2000_m: 14.5,
        fasadnormal_deg: 90,
        laeq_24h_dba: 42.3,
        lafmax_dba: 61.8,
      },
    },
    {
      type: "Feature",
      geometry: { type: "Point", coordinates: [150040, 6580050] },
      properties: {
        fasadpunkt_id: "fp_2",
        byggnad_id: "B1",
        vaning: 2,
        hojd_over_mark_m: 5.0,
        z_rh2000_m: null, // ska falla tillbaka på fallbackMarkHojd + hojd_over_mark_m
        fasadnormal_deg: 180,
        laeq_24h_dba: 63.2,
        lafmax_dba: 78.4,
      },
    },
    {
      type: "Feature",
      geometry: { type: "Point", coordinates: [150060, 6580070] },
      properties: {
        fasadpunkt_id: "fp_3",
        byggnad_id: "B2",
        vaning: 2,
        hojd_over_mark_m: 5.0,
        z_rh2000_m: 18.0,
        fasadnormal_deg: 270,
        laeq_24h_dba: 71.0,
        lafmax_dba: null,
      },
    },
  ],
};

test("BULLER_PALETT och BULLER_TECKENFORKLARING ger exakta 9-stegsfärger och grått för saknat värde", () => {
  assert.equal(BULLER_PALETT.length, 9);
  assert.deepEqual(
    BULLER_PALETT.map((k) => k.farg),
    ["#DCEBE6", "#B7D5C9", "#E6DCA8", "#E8C374", "#DE9B4E", "#CF6D3F", "#B4462B", "#852720", "#511428"],
  );

  // Värden < 45 dBA får alltid #DCEBE6 (aldrig genomskinligt/oklassat)
  assert.deepEqual(fargFor(BULLER_TECKENFORKLARING, 38.0), [...hexTillRgb("#DCEBE6"), 255]);
  assert.deepEqual(fargFor(BULLER_TECKENFORKLARING, 45.0), [...hexTillRgb("#B7D5C9"), 255]);
  assert.deepEqual(fargFor(BULLER_TECKENFORKLARING, 57.5), [...hexTillRgb("#DE9B4E"), 255]);
  assert.deepEqual(fargFor(BULLER_TECKENFORKLARING, 70.0), [...hexTillRgb("#511428"), 255]);

  const pf = punktFarger(BULLER_TECKENFORKLARING, [42.0, Number.NaN, 72.5]);
  assert.deepEqual(
    [pf[0], pf[1], pf[2]].map((x) => Math.round((x as number) * 255)),
    hexTillRgb("#DCEBE6"),
  );
  // NaN / null -> saknat-data-grå [154, 154, 154]
  assert.deepEqual(
    [pf[3], pf[4], pf[5]].map((x) => Math.round((x as number) * 255)),
    [154, 154, 154],
  );
  assert.deepEqual(
    [pf[6], pf[7], pf[8]].map((x) => Math.round((x as number) * 255)),
    hexTillRgb("#511428"),
  );
});

test("byggBuller3dUnderlag och byggBullerPunktBuffert hanterar EPSG:3011, RH2000-fallback, våningsfilter och L_AFmax", () => {
  assert.equal(byggBuller3dUnderlag(null), null);
  assert.equal(byggBuller3dUnderlag({ features: [] }), null);

  const underlag = byggBuller3dUnderlag(
    EXEMPEL_FASAD_GEOJSON,
    {
      per_byggnad_vaning: [
        { byggnad_id: "B1", vaning: 2, laeq_min_dba: 49.1, klarar_2015_216: true },
      ],
    },
    "nyckel_1",
  )!;

  assert.ok(underlag);
  assert.equal(underlag.nyckel, "nyckel_1");
  assert.equal(underlag.punkter.length, 3);
  assert.deepEqual(underlag.vaningar, [1, 2]);
  assert.equal(underlag.harLafmax, true);

  // Alla våningar, L_Aeq
  const alla = byggBullerPunktBuffert(underlag, ORIGO, {
    matt: "laeq",
    vaning: null,
    fallbackMarkHojd: () => 12.0,
  });
  assert.equal(alla.urval.length, 3);
  assert.equal(alla.positions.length, 9);
  assert.equal(alla.colors.length, 9);
  // Punkt 1: e=150020 -> x=20, z_rh2000_m=14.5 -> y=4.5, n=6580030 -> z=-30
  assert.deepEqual([alla.positions[0], alla.positions[1], alla.positions[2]], [20, 4.5, -30]);
  // Punkt 2: z_rh2000_m=null -> fallbackMarkHojd(12) + 5 = 17 -> y = 7
  assert.deepEqual([alla.positions[3], alla.positions[4], alla.positions[5]], [40, 7, -50]);

  // Filtrerat Plan 2 + L_AFmax (punkt fp_2 har 78.4 -> #511428, fp_3 har null -> grå [154,154,154])
  const plan2 = byggBullerPunktBuffert(underlag, ORIGO, {
    matt: "lafmax",
    vaning: 2,
  });
  assert.equal(plan2.urval.length, 2);
  assert.equal(plan2.urval[0]?.fasadpunkt_id, "fp_2");
  assert.equal(plan2.urval[1]?.fasadpunkt_id, "fp_3");
  assert.deepEqual(
    [plan2.colors[0], plan2.colors[1], plan2.colors[2]].map((x) => Math.round((x as number) * 255)),
    hexTillRgb("#511428"),
  );
  assert.deepEqual(
    [plan2.colors[3], plan2.colors[4], plan2.colors[5]].map((x) => Math.round((x as number) * 255)),
    [154, 154, 154],
  );
});

test("formateraBullerHover visar svensk decimalform och hanterar null-värden med —", () => {
  const underlag = byggBuller3dUnderlag(EXEMPEL_FASAD_GEOJSON, {
    per_byggnad_vaning: [
      { byggnad_id: "B1", vaning: 2, laeq_min_dba: 49.1, klarar_2015_216: true },
    ],
  })!;

  assert.equal(
    formateraBullerHover(underlag.punkter[1]!),
    "Byggnad B1 · Plan 2 · 63,2 dBA ekv / 78,4 dBA max · Tyst sida: 49,1 dBA",
  );
  assert.equal(
    formateraBullerHover(underlag.punkter[2]!),
    "Byggnad B2 · Plan 2 · 71,0 dBA ekv / — dBA max · Tyst sida: —",
  );
});

test("byggBuller3dUnderlag avvisar tom byggnad_id och ogiltiga våningsnummer (0, -1, sträng)", () => {
  const underlag = byggBuller3dUnderlag({
    features: [
      {
        geometry: { type: "Point", coordinates: [150010, 6580010] },
        properties: { byggnad_id: "", vaning: 1, laeq_24h_dba: 55.0 },
      },
      {
        geometry: { type: "Point", coordinates: [150010, 6580010] },
        properties: { byggnad_id: "B1", vaning: 0, laeq_24h_dba: 55.0 },
      },
      {
        geometry: { type: "Point", coordinates: [150010, 6580010] },
        properties: { byggnad_id: "B1", vaning: -1, laeq_24h_dba: 55.0 },
      },
      {
        geometry: { type: "Point", coordinates: [150010, 6580010] },
        properties: { byggnad_id: "B1", vaning: "2", laeq_24h_dba: 55.0 },
      },
      {
        geometry: { type: "Point", coordinates: [150010, 6580010] },
        properties: { byggnad_id: "B1", vaning: 1.5, laeq_24h_dba: 55.0 },
      },
      {
        geometry: { type: "Point", coordinates: [150020, 6580020] },
        properties: { byggnad_id: "B1", vaning: 2, laeq_24h_dba: 58.2 },
      },
    ],
  });
  assert.ok(underlag);
  assert.equal(underlag.punkter.length, 1);
  assert.equal(underlag.punkter[0]?.byggnad_id, "B1");
  assert.equal(underlag.punkter[0]?.vaning, 2);

  assert.equal(
    byggBuller3dUnderlag({
      features: [
        {
          geometry: { type: "Point", coordinates: [150010, 6580010] },
          properties: { byggnad_id: "", vaning: 1, laeq_24h_dba: 55.0 },
        },
      ],
    }),
    null,
  );
});

test("synkaBuller3dLagerLage hanterar Dagsljus -> Buller -> Dagsljus -> Buller och återinträde symmetriskt", () => {
  const lager = new LagerLista("test-buller-3d", null);
  lager.registrera({
    id: "3d:fasad",
    grupp: "resultat",
    namn: "Dagsljus på fasaderna (VSC)",
    synlig: true,
    opacitet: 1,
    visning: "3d",
  });
  lager.registrera({
    id: "3d:buller",
    grupp: "resultat",
    namn: "Buller på fasaderna",
    synlig: false,
    opacitet: 1,
    visning: "3d",
  });

  // 1. Dagsljus: även om harBullerPunkter är sant förblir 3d:buller dolt och 3d:fasad synligt
  let bullerAktiv = synkaBuller3dLagerLage(lager, {
    amne: "dagsljus",
    harBullerPunkter: true,
    harFasad: true,
    bullerVarAktiv: false,
  });
  assert.equal(bullerAktiv, false);
  assert.equal(lager.hamta("3d:buller")?.synlig, false);
  assert.equal(lager.hamta("3d:fasad")?.synlig, true);

  // 2. Växla till Buller med punkter: 3d:buller tänds och 3d:fasad släcks
  bullerAktiv = synkaBuller3dLagerLage(lager, {
    amne: "buller",
    harBullerPunkter: true,
    harFasad: true,
    bullerVarAktiv: bullerAktiv,
  });
  assert.equal(bullerAktiv, true);
  assert.equal(lager.hamta("3d:buller")?.synlig, true);
  assert.equal(lager.hamta("3d:fasad")?.synlig, false);

  // 3. Växla tillbaka till Dagsljus: 3d:buller släcks och 3d:fasad återställs
  bullerAktiv = synkaBuller3dLagerLage(lager, {
    amne: "dagsljus",
    harBullerPunkter: true,
    harFasad: true,
    bullerVarAktiv: bullerAktiv,
  });
  assert.equal(bullerAktiv, false);
  assert.equal(lager.hamta("3d:buller")?.synlig, false);
  assert.equal(lager.hamta("3d:fasad")?.synlig, true);

  // 4. Växla till Buller igen: 3d:buller tänds och 3d:fasad släcks
  bullerAktiv = synkaBuller3dLagerLage(lager, {
    amne: "buller",
    harBullerPunkter: true,
    harFasad: true,
    bullerVarAktiv: bullerAktiv,
  });
  assert.equal(bullerAktiv, true);
  assert.equal(lager.hamta("3d:buller")?.synlig, true);
  assert.equal(lager.hamta("3d:fasad")?.synlig, false);

  // 5. Scenario B: stäng 3D (färskt bullerVarAktiv=false), byt till Dagsljus och öppna 3D igen
  // Även om 3d:buller redan satts till synlig=false av registrera3dLager ska 3d:fasad återställas!
  lager.sattSynlig("3d:buller", false);
  const efterAterintrade = synkaBuller3dLagerLage(lager, {
    amne: "dagsljus",
    harBullerPunkter: false,
    harFasad: true,
    bullerVarAktiv: false,
  });
  assert.equal(efterAterintrade, false);
  assert.equal(lager.hamta("3d:buller")?.synlig, false);
  assert.equal(lager.hamta("3d:fasad")?.synlig, true);
});
