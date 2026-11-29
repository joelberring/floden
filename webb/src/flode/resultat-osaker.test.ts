import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import type { AvlasningSvar, LagerPost } from "../fragor-typer.ts";
import { OSAKER_DATA_KLASS2_FARG, type AvlasningVardeMedOsaker } from "./analyslager.ts";
import {
  osakerLagerSynligtIArbetslage,
  renderaAvlasningElement,
  resultatAvlasningHtml,
  resultatOsakerLager,
  resultatOsakerRasterLager,
  resultatOsakerTeckenBlockHtml,
} from "./arbetsyta-hjalp.ts";

const DIR = path.dirname(fileURLToPath(import.meta.url));

function gorLager(delar: Partial<LagerPost> & Pick<LagerPost, "id" | "analys" | "roll">): LagerPost {
  return {
    namn: delar.id,
    scenario: "fore",
    doman: "vatten",
    etikett: "Vattendjup",
    enhet: "m",
    typ: "bas",
    primar: true,
    farg: "vattendjup",
    png: `/api/korningar/k1/lager/${delar.id}.png`,
    png_med_tak: null,
    tak_maskat: false,
    tak_celler: 0,
    tak_yta_m2: 0,
    utbredning: { x_min: 150000, y_min: 6576000, x_max: 150100, y_max: 6576100 },
    synlig_utbredning: null,
    pixelstorlek_m: 1,
    bredd_px: 100,
    hojd_px: 100,
    nedsampling: 1,
    geotiff: [],
    skala: { min: 0, max: 1 },
    teckenforklaring: { typ: "klasser", klasser: [{ fran: 0.02, farg: "#cfe8ff", etikett: "0,02 m" }] },
    ...delar,
  };
}

test("Steg 2 pekaravläsning: klass 2 visar ren röd osäkerhetstext utan '0 cm' eller 'torr mark'", () => {
  const vy = {
    fore_lager: "sky.fore.max_djup",
    efter_lager: "sky.efter.max_djup",
    skillnad_lager: "sky.skillnad.max_djup",
    lage_idag: false,
  };

  // Fall 1: skyfall NaN (varde === null, osaker_klass === 2)
  const elNull = { hidden: true, innerHTML: "" };
  const vNull: AvlasningVardeMedOsaker = {
    lager_id: "sky.fore.max_djup",
    namn: "Nuläge",
    etikett: "Vattendjup",
    scenario: "fore",
    typ: "bas",
    varde: null,
    enhet: "m",
    tak: false,
    inom: true,
    osaker_klass: 2,
    osaker_text: "Saknar höjddata (osäker cell)",
  };
  const avlNull: AvlasningSvar = {
    analys: "sky",
    roll: "max_djup",
    e: 150010,
    n: 6576010,
    varden: [vNull],
  };
  renderaAvlasningElement(elNull, {
    senasteAvl: avlNull,
    vy,
    lage: "nulage",
    amne: "vatten",
    visaTak: false,
    treDText: null,
    hojdText: null,
  });
  assert.equal(elNull.hidden, false);
  assert.match(elNull.innerHTML, /Saknar höjddata \(osäker cell\)/);
  assert.match(elNull.innerHTML, new RegExp(OSAKER_DATA_KLASS2_FARG));
  assert.doesNotMatch(elNull.innerHTML, /0 cm/);
  assert.doesNotMatch(elNull.innerHTML, /0,00 m/);
  assert.doesNotMatch(elNull.innerHTML, /torr mark/);
  assert.doesNotMatch(elNull.innerHTML, /inget värde/);

  // Fall 2: även äldre skyfallsraster med varde === 0.0 + osaker_klass === 2 får ALDRIG visa "0 cm (0,00 m)"
  const elNoll = { hidden: true, innerHTML: "" };
  const vNoll: AvlasningVardeMedOsaker = { ...vNull, varde: 0.0 };
  renderaAvlasningElement(elNoll, {
    senasteAvl: { ...avlNull, varden: [vNoll] },
    vy,
    lage: "nulage",
    amne: "vatten",
    visaTak: false,
    treDText: null,
    hojdText: null,
  });
  assert.match(elNoll.innerHTML, /Saknar höjddata \(osäker cell\)/);
  assert.doesNotMatch(elNoll.innerHTML, /0 cm/);
  assert.doesNotMatch(elNoll.innerHTML, /0,00 m/);

  // Fall 3: klass 1 visar beräknat värde + tydlig anmärkning om närliggande höjdlucka
  const elK1 = { hidden: true, innerHTML: "" };
  const vK1: AvlasningVardeMedOsaker = {
    ...vNull,
    varde: 0.25,
    osaker_klass: 1,
    osaker_text: "Påverkad av närliggande höjdlucka",
  };
  renderaAvlasningElement(elK1, {
    senasteAvl: { ...avlNull, varden: [vK1] },
    vy,
    lage: "nulage",
    amne: "vatten",
    visaTak: false,
    treDText: null,
    hojdText: null,
  });
  assert.match(elK1.innerHTML, /25 cm/);
  assert.match(elK1.innerHTML, /Påverkad av närliggande höjdlucka/);

  // Fall 4: giltig torr cell (osaker_klass === 0, varde === null) visar fortsatt "torr mark (0 cm)"
  const elTorr = { hidden: true, innerHTML: "" };
  const vTorr: AvlasningVardeMedOsaker = { ...vNull, varde: null, osaker_klass: 0, osaker_text: undefined };
  renderaAvlasningElement(elTorr, {
    senasteAvl: { ...avlNull, varden: [vTorr] },
    vy,
    lage: "nulage",
    amne: "vatten",
    visaTak: false,
    treDText: null,
    hojdText: null,
  });
  assert.match(elTorr.innerHTML, /torr mark \(0 cm\)/);
  assert.doesNotMatch(elTorr.innerHTML, /Saknar höjddata/);
});

test("Steg 2 redigera-läge: rött osaker_data-raster förblir synligt när underlag är påslaget", () => {
  assert.equal(osakerLagerSynligtIArbetslage("redigera", true), true);
  assert.equal(osakerLagerSynligtIArbetslage("redigera", false), false);
  assert.equal(osakerLagerSynligtIArbetslage("nulage", false), true);
  assert.equal(osakerLagerSynligtIArbetslage("efter", false), true);
  assert.equal(osakerLagerSynligtIArbetslage("skillnad", false), true);
  assert.equal(osakerLagerSynligtIArbetslage("svep", false), true);
  assert.equal(osakerLagerSynligtIArbetslage("3d", true), false);
});

test("Steg 4 resultat: hittar osaker_data-raster, bygger överlägg, kryssruta/teckenförklaring och pekaravläsning", () => {
  const fore = gorLager({ id: "sky.fore.max_djup", analys: "sky", roll: "max_djup", scenario: "fore" });
  const skill = gorLager({
    id: "sky.skillnad.max_djup",
    analys: "sky",
    roll: "max_djup",
    scenario: "efter",
    typ: "skillnad",
    fore: "fore",
    efter: "efter",
  });
  const osak = gorLager({
    id: "sky.fore.osaker_data",
    analys: "sky",
    roll: "osaker_data",
    scenario: "fore",
    farg: "osaker_data",
    etikett: "Osäker data (saknar höjd)",
    enhet: "klass",
  });
  const lager = [fore, skill, osak];

  // Hittas i fore, skillnad och svep men INTE i 3d
  assert.equal(resultatOsakerLager(lager, fore, "fore")?.id, "sky.fore.osaker_data");
  assert.equal(resultatOsakerLager(lager, skill, "skillnad")?.id, "sky.fore.osaker_data");
  assert.equal(resultatOsakerLager(lager, fore, "svep")?.id, "sky.fore.osaker_data");
  assert.equal(resultatOsakerLager(lager, fore, "3d"), null);

  // Rasterlager byggs när påslaget, tomt när avstängt
  const pa = resultatOsakerRasterLager("res:osaker_data_overlagg", osak, true);
  assert.equal(pa.length, 1);
  assert.equal(pa[0]?.kalla.slag, "bild");
  assert.equal(resultatOsakerRasterLager("res:osaker_data_overlagg", osak, false).length, 0);

  // Teckenförklaring & växlingskryssruta (#rs-osaker-data)
  const blockPa = resultatOsakerTeckenBlockHtml(osak, true);
  assert.match(blockPa, /id="rs-osaker-data" checked/);
  assert.match(blockPa, /Osäker data \(rött raster\)/);
  assert.match(blockPa, /Saknar höjddata/);

  const blockAv = resultatOsakerTeckenBlockHtml(osak, false);
  assert.match(blockAv, /id="rs-osaker-data"/);
  assert.doesNotMatch(blockAv, /checked/);
  assert.doesNotMatch(blockAv, /Saknar höjddata \(inget beräknat värde\)/);
  assert.equal(resultatOsakerTeckenBlockHtml(null, true), "");

  // Pekaravläsning i Steg 4 på klass-2- och klass-1-celler
  const vy = {
    fore_lager: "sky.fore.max_djup",
    efter_lager: "sky.efter.max_djup",
    skillnad_lager: "sky.skillnad.max_djup",
    lage_idag: false,
    efter_namn: "Förslag",
  };
  const varden: AvlasningVardeMedOsaker[] = [
    {
      lager_id: "sky.fore.max_djup",
      namn: "Före",
      etikett: "Vattendjup",
      scenario: "fore",
      typ: "bas",
      varde: null,
      enhet: "m",
      tak: false,
      inom: true,
      osaker_klass: 2,
      osaker_text: "Saknar höjddata (osäker cell)",
    },
    {
      lager_id: "sky.efter.max_djup",
      namn: "Efter",
      etikett: "Vattendjup",
      scenario: "efter",
      typ: "scenario",
      varde: 0.12,
      enhet: "m",
      tak: false,
      inom: true,
      osaker_klass: 1,
      osaker_text: "Påverkad av närliggande höjdlucka",
    },
    {
      lager_id: "sky.skillnad.max_djup",
      namn: "Skillnad",
      etikett: "Vattendjup",
      scenario: "efter",
      typ: "skillnad",
      varde: null,
      enhet: "m",
      tak: false,
      inom: true,
      osaker_klass: 2,
      osaker_text: "Saknar höjddata (osäker cell)",
    },
  ];
  const svar: AvlasningSvar = {
    analys: "sky",
    roll: "max_djup",
    e: 150010,
    n: 6576010,
    varden,
  };
  const avlHtml = resultatAvlasningHtml({ svar, vy, lage: "skillnad", visaTak: false });
  assert.match(avlHtml, /Saknar höjddata \(osäker cell\)/);
  assert.match(avlHtml, /Påverkad av närliggande höjdlucka/);
  assert.doesNotMatch(avlHtml, /inget värde/);
  assert.doesNotMatch(avlHtml, /0 cm/);
  assert.equal(resultatAvlasningHtml({ svar, vy, lage: "3d", visaTak: false }), "");
});

test("Kontrakt: arbetsyta-karta.ts och resultat.ts kopplar rött osaker_data-raster och ren pekaravläsning", () => {
  const kartaKod = fs.readFileSync(path.join(DIR, "arbetsyta-karta.ts"), "utf-8");
  assert.match(kartaKod, /osakerLagerSynligtIArbetslage\(/);
  assert.doesNotMatch(kartaKod, /replaceAll\("<strong>torr mark \(0 cm\)<\/strong>"/);

  const resKod = fs.readFileSync(path.join(DIR, "resultat.ts"), "utf-8");
  assert.match(resKod, /let visaOsakerData = true/);
  assert.match(resKod, /resultatOsakerLager\(/);
  assert.match(resKod, /resultatOsakerRasterLager\(/);
  assert.match(resKod, /resultatOsakerTeckenBlockHtml\(/);
  assert.match(resKod, /resultatAvlasningHtml\(/);
  assert.match(resKod, /id === "rs-osaker-data"/);
  assert.match(resKod, /_efter/);
});
