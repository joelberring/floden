/* Körs med `npm test`. Etapp 1C: tröskelläge (≥ 2–300 cm), varningsmask, servernyckeltal och rapportvidarebefordran. */
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import { byggRapportJobbKropp } from "../api.ts";
import { byggRapportValForSkapa, skapaPanelHtml, TOMT_LUFT_FORM, type UnderlagVal } from "./rapportskapa.ts";
import { FORVAL_BESTALLNING } from "./tillstand.ts";
import {
  arTroskelAktiv,
  lasTroskelVal,
  STANDARD_TROSKELVAL,
  tolkaTroskelCm,
  TROSKEL_SNABBVAL,
  TROSKEL_VARNINGSMASK_FARG,
  troskelAnalysUrl,
  troskelMinDjupM,
  troskelNyckeltalRad,
  troskelPanelHtml,
  troskelRapportVarde,
  valideraTroskelVal,
  type TroskelAnalysSvar,
} from "./troskelval.ts";

const FLODE_MAPP = path.dirname(fileURLToPath(import.meta.url));
const ARBETSYTA_KALLTEXT = fs.readFileSync(path.join(FLODE_MAPP, "arbetsyta.ts"), "utf-8");
const KARTMOTOR_KALLTEXT = fs.readFileSync(path.join(FLODE_MAPP, "..", "karta", "kartmotor.ts"), "utf-8");

const EXEMPEL_SVAR: TroskelAnalysSvar = {
  format: "floden-troskel/v1",
  projekt: "demokvarteret",
  korning_id: "k-skyfall-1",
  scenario: "fore",
  faktiskt_scenario: "fore",
  lager_id: "skyfall.fore.max_djup",
  min_djup_m: 0.2,
  min_djup_mm: 200,
  mask_lage: "varningsmask",
  bild_url: "/api/analys/troskel/bild?projekt=demokvarteret&korning_id=k-skyfall-1&scenario=fore&min_djup_m=0.2&mask_lage=varningsmask",
  utbredning: { x_min: 1000, y_min: 2000, x_max: 1100, y_max: 2100 },
  pixelstorlek_m: 1,
  har_projektpolygon: true,
  projektomrade: {
    yta_m2: 1240,
    andel_markyta_pct: 4.8,
    markyta_totalt_m2: 25833,
    max_djup_m: 0.82,
    antal_byggnader_inom_1m: 3,
    byggnad_ids: ["B1", "B2", "B3"],
  },
  hela_omradet: {
    yta_m2: 3410,
    andel_markyta_pct: 3.4,
    markyta_totalt_m2: 100000,
    max_djup_m: 1.15,
  },
  schakt_artefakt_varning: null,
  teckenforklaring: {
    typ: "klasser",
    klasser: [{ fran: 0.2, farg: TROSKEL_VARNINGSMASK_FARG, etikett: "≥ 0,20 m · varningsmask" }],
  },
};

test("snabbval, cm-validering, aktiv-detektering och URL-bygge är deterministiska", () => {
  assert.deepEqual(
    TROSKEL_SNABBVAL.map((s) => s.cm),
    [2, 10, 20, 30, 50],
  );
  assert.equal(TROSKEL_SNABBVAL[0]?.etikett, "Alla (≥ 2 cm)");
  assert.equal(troskelMinDjupM(STANDARD_TROSKELVAL), 0.02);
  assert.equal(arTroskelAktiv(STANDARD_TROSKELVAL), false);
  assert.equal(arTroskelAktiv({ minDjupCm: 20, maskLage: "klasser" }), true);
  assert.equal(arTroskelAktiv({ minDjupCm: 2, maskLage: "varningsmask" }), true);

  assert.deepEqual(tolkaTroskelCm("20"), { cm: 20, fel: null });
  assert.deepEqual(tolkaTroskelCm("25,4"), { cm: 25, fel: null });
  assert.deepEqual(tolkaTroskelCm("300"), { cm: 300, fel: null });
  assert.ok(tolkaTroskelCm("").fel);
  assert.ok(tolkaTroskelCm("1").fel);
  assert.ok(tolkaTroskelCm("301").fel);
  assert.ok(tolkaTroskelCm("abc").fel);
  assert.equal(valideraTroskelVal({ minDjupCm: 20 }), null);
  assert.ok(valideraTroskelVal({ minDjupCm: 1 }));

  const url = troskelAnalysUrl({
    projekt: "proj a",
    korningId: "k-1",
    scenario: "efter",
    minDjupM: 0.2,
    maskLage: "varningsmask",
  });
  assert.equal(
    url,
    "/api/analys/troskel?projekt=proj+a&korning_id=k-1&scenario=efter&min_djup_m=0.2&mask_lage=varningsmask",
  );
});

test("troskelNyckeltalRad och troskelPanelHtml visar exakta servervärden och schaktvarning", () => {
  const rad = troskelNyckeltalRad(EXEMPEL_SVAR);
  assert.match(rad, /^Projektområdet: 1[\s\u00a0]240 m² \(4,8 %\) · 3 byggnader inom 1 m vid ≥ 20 cm$/);

  const enByggnad = troskelNyckeltalRad({
    ...EXEMPEL_SVAR,
    projektomrade: { ...EXEMPEL_SVAR.projektomrade, antal_byggnader_inom_1m: 1 },
  });
  assert.match(enByggnad, /1 byggnad inom 1 m vid ≥ 20 cm/);

  const html = troskelPanelHtml({
    val: { minDjupCm: 20, maskLage: "varningsmask", taMedIRapport: true },
    egetText: "20",
    fel: null,
    svar: {
      ...EXEMPEL_SVAR,
      schakt_artefakt_varning: "Möjlig schakt- eller höjdartefakt: högsta vattendjup vid −2,10 m RH 2000.",
    },
    laddar: false,
    apiFel: null,
    scenarioEtikett: "Nuläge",
  });
  assert.match(html, /data-troskel-cm="20"[^>]*aria-pressed="true"/);
  assert.match(html, /data-troskel-lage="varningsmask"[^>]*aria-pressed="true"/);
  assert.match(html, /data-troskel-eget="cm"/);
  assert.match(html, /data-troskel-rapport="1"[^>]*checked/);
  assert.match(html, /Ta med som riskkarta i rapporten/);
  assert.match(html, /Möjlig schakt- eller höjdartefakt/);
  assert.match(html, /Hela beräkningsområdet/);

  const laddarHtml = troskelPanelHtml({
    val: { minDjupCm: 30, maskLage: "klasser", taMedIRapport: false },
    egetText: "30",
    fel: null,
    svar: null,
    laddar: true,
    apiFel: null,
  });
  assert.match(laddarHtml, /Beräknar tröskelyta vid ≥ 30 cm/);

  // SessionStorage-återläsning är motståndskraftig mot korrupt JSON
  assert.deepEqual(lasTroskelVal(null), STANDARD_TROSKELVAL);
  assert.deepEqual(lasTroskelVal({ minDjupCm: 20, maskLage: "varningsmask", taMedIRapport: true }), {
    minDjupCm: 20,
    maskLage: "varningsmask",
    taMedIRapport: true,
  });
  assert.deepEqual(lasTroskelVal({ minDjupCm: 999, maskLage: "fel", taMedIRapport: "ja" }), STANDARD_TROSKELVAL);
});

test("skyfall_troskel_m följer med från Steg 2 till Steg 3 och bara för ämnet skyfall", () => {
  const valAv = { minDjupCm: 20, maskLage: "klasser" as const, taMedIRapport: false };
  const valPa = { minDjupCm: 20, maskLage: "varningsmask" as const, taMedIRapport: true };
  assert.equal(troskelRapportVarde(valAv), null);
  assert.equal(troskelRapportVarde(valPa), 0.2);

  const underlag: UnderlagVal = {
    val: { korning_id: "k-1" },
    slag: "lage_idag",
    korningText: "Körning k-1",
    varning: null,
    saknasKorning: false,
    fragor: [],
    fragorText: "Alla frågor",
  };
  const skyfallAmne = {
    id: "skyfall",
    namn: "Skyfall",
    kan_skapas: true,
    forklaring: null,
    mall: true,
    forval_korning: "k-1",
    forval_slag: "lage_idag" as const,
    korningar: [],
  };
  const dagAmne = { ...skyfallAmne, id: "dagsljus", namn: "Dagsljus" };

  const resSk = byggRapportValForSkapa(skyfallAmne, underlag, TOMT_LUFT_FORM, troskelRapportVarde(valPa));
  assert.equal(resSk.ok, true);
  if (resSk.ok) {
    assert.equal(resSk.val.skyfall_troskel_m, 0.2);
    const kropp = byggRapportJobbKropp(
      "skyfall",
      { syfte: FORVAL_BESTALLNING.syfte, skede: "skiss", mottagare_roll: "planhandlaggare" },
      resSk.val,
    );
    assert.equal(kropp.skyfall_troskel_m, 0.2);
  }

  const resDag = byggRapportValForSkapa(dagAmne, underlag, TOMT_LUFT_FORM, troskelRapportVarde(valPa));
  assert.equal(resDag.ok, true);
  if (resDag.ok) {
    assert.equal(resDag.val.skyfall_troskel_m, undefined);
  }

  const panelHtml = skapaPanelHtml({
    projekt: "demo",
    underlag,
    amnen: [skyfallAmne],
    valt: "skyfall",
    best: FORVAL_BESTALLNING,
    jobb: null,
    fel: null,
    skyfallTroskel: valPa,
  });
  assert.match(panelHtml, /id="rp-skyfall-troskel"[^>]*checked/);
  assert.match(panelHtml, /≥ 20 cm/);
});

test("arbetsyta.ts och kartmotor.ts kopplar tröskel, förlustprofil och flödesvägarnas bredd_klass", () => {
  assert.match(ARBETSYTA_KALLTEXT, /\[data-troskel-cm\]/);
  assert.match(ARBETSYTA_KALLTEXT, /\[data-troskel-lage\]/);
  assert.match(ARBETSYTA_KALLTEXT, /\[data-forlust-profil\]/);
  assert.match(KARTMOTOR_KALLTEXT, /\["get", "bredd_klass"\]/);
});
