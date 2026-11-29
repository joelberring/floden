/* Körs med `npm test`. Regnväljare: snabbval, beräkningstyp, regntyp, validering, JSON-kontrakt och etiketter. */
import assert from "node:assert/strict";
import { test } from "node:test";
import {
  arDirektMm,
  effektivRegntyp,
  FORLUST_PROFILER,
  forlustValFranServer,
  lasForlustVal,
  lasRegnVal,
  medRegnForval,
  regnEtikett,
  regnSignatur,
  regnSignaturFranKorningar,
  regnValFranServer,
  regnValHtml,
  STANDARD_FORLUSTVAL,
  STANDARD_REGNVAL,
  tillForlustParam,
  tillRegnParam,
  tolkaRegnTal,
  valdRegnText,
  valideraForlustVal,
  valideraRegnVal,
} from "./regnval.ts";
import { flodesBreddKlass, vektorTillKarta } from "./analyslager.ts";
import { aktuellForlust, bedomInstallningsStatus, tillstandFor } from "./tillstand.ts";

test("snabbval ger exakta parametrar enligt backend-kontraktet", () => {
  assert.equal(tillRegnParam(STANDARD_REGNVAL), null);
  assert.deepEqual(tillRegnParam({ ...STANDARD_REGNVAL, berakningstyp: "dynamisk" }), {
    berakningstyp: "dynamisk",
    regntyp: "cds",
  });
  assert.deepEqual(tillRegnParam(medRegnForval(STANDARD_REGNVAL, "10ar")), {
    aterkomsttid_ar: 10,
    varaktighet_min: 60,
    klimatfaktor: 1.25,
    berakningstyp: "statisk",
    regntyp: "cds",
  });
  assert.deepEqual(tillRegnParam(medRegnForval(STANDARD_REGNVAL, "100ar")), {
    aterkomsttid_ar: 100,
    varaktighet_min: 60,
    klimatfaktor: 1.25,
    berakningstyp: "statisk",
    regntyp: "cds",
  });
  assert.deepEqual(tillRegnParam(medRegnForval(STANDARD_REGNVAL, "extrem")), {
    regn_mm: 100,
    berakningstyp: "statisk",
    regntyp: "block",
  });
});

test("eget regn stöder både IDF och direkt mm samt strikt validering", () => {
  const idfOk = { ...STANDARD_REGNVAL, forval: "eget" as const, egetLage: "idf" as const, aterkomsttid_ar: 50, varaktighet_min: 30, klimatfaktor: 1.2 };
  assert.equal(valideraRegnVal(idfOk), null);
  assert.deepEqual(tillRegnParam(idfOk), {
    aterkomsttid_ar: 50,
    varaktighet_min: 30,
    klimatfaktor: 1.2,
    berakningstyp: "statisk",
    regntyp: "cds",
  });

  const mmOk = { ...STANDARD_REGNVAL, forval: "eget" as const, egetLage: "mm" as const, regn_mm: 85, berakningstyp: "dynamisk" as const, regntyp: "cds" as const };
  assert.equal(valideraRegnVal(mmOk), null);
  assert.equal(arDirektMm(mmOk), true);
  assert.equal(effektivRegntyp(mmOk), "block");
  assert.deepEqual(tillRegnParam(mmOk), { regn_mm: 85, berakningstyp: "dynamisk", regntyp: "block" });

  assert.ok(valideraRegnVal({ ...mmOk, regn_mm: 0 }));
  assert.ok(valideraRegnVal({ ...mmOk, regn_mm: 600 }));
  assert.ok(valideraRegnVal({ ...idfOk, aterkomsttid_ar: 0 }));
  assert.ok(valideraRegnVal({ ...idfOk, varaktighet_min: 2 }));
  assert.ok(valideraRegnVal({ ...idfOk, klimatfaktor: 4.0 }));
});

test("regnEtikett formaterar serverns regndata som en ren 1-radig svensk etikett", () => {
  assert.equal(
    regnEtikett({ aterkomsttid_ar: 100, varaktighet_min: 60, klimatfaktor: 1.25, regn_mm: 68 }),
    "100-årsregn · 60 min · kf 1,25 = 68 mm",
  );
  assert.equal(regnEtikett({ regn_mm: 100 }), "Regn 100 mm");
  assert.equal(regnEtikett({ regn_mm: 73.133, varaktighet_min: 360 }), "Regn 73,1 mm · 360 min");
  assert.equal(regnEtikett(null), null);
});

test("dahlstrom-2010 och Göteborgs standardregn rundturar exakt till samma regnSignatur", () => {
  const regn10Val = medRegnForval(STANDARD_REGNVAL, "10ar");
  const server10 = {
    aterkomsttid_ar: 10,
    varaktighet_min: 60,
    klimatfaktor: 1.25,
    regn_mm: 32.134,
    berakningstyp: "statisk" as const,
    regntyp: "cds" as const,
    kalla: "dahlstrom-2010",
    ar_standard: false,
    skyfall_metod: "graf" as const,
  };
  assert.equal(
    regnSignaturFranKorningar([{ mall: "vatten", status: { status: "klar" }, vyer: [], regn: server10 }]),
    regnSignatur(regn10Val, null, "graf"),
  );
  assert.equal(
    regnEtikett(server10),
    "10-årsregn · 60 min · kf 1,25 = 32,1 mm",
  );

  const serverStdGbg = {
    aterkomsttid_ar: null,
    varaktighet_min: 360,
    klimatfaktor: null,
    regn_mm: 73.133,
    berakningstyp: "statisk" as const,
    regntyp: "block" as const,
    kalla: null,
    ar_standard: true,
    skyfall_metod: "graf" as const,
  };
  assert.equal(
    regnSignaturFranKorningar([{ mall: "vatten", status: { status: "klar" }, vyer: [], regn: serverStdGbg }]),
    regnSignatur(STANDARD_REGNVAL, null, "graf"),
  );

  const serverExtrem = {
    aterkomsttid_ar: null,
    varaktighet_min: null,
    klimatfaktor: null,
    regn_mm: 100,
    berakningstyp: "statisk" as const,
    regntyp: "block" as const,
    kalla: null,
    ar_standard: false,
    skyfall_metod: "graf" as const,
  };
  const extremVal = regnValFranServer(serverExtrem);
  assert.ok(extremVal);
  assert.equal(regnSignatur(extremVal, null, "graf"), regnSignatur(medRegnForval(STANDARD_REGNVAL, "extrem"), null, "graf"));
});

test("valdRegnText visar projektets förval, dynamisk typ och avtappning", () => {
  const forval = { aterkomsttid_ar: 100, varaktighet_min: 60, klimatfaktor: 1.25, regn_mm: 68, kalla: "Dahlström" };
  assert.equal(valdRegnText(STANDARD_REGNVAL, forval, null), "Standard (100-årsregn · 60 min · kf 1,25 = 68 mm)");
  assert.equal(valdRegnText(STANDARD_REGNVAL, null, 20), "Standard (projektets förval) · avtappning 20,0 mm/h");
  assert.equal(
    valdRegnText({ ...STANDARD_REGNVAL, berakningstyp: "dynamisk", regntyp: "cds" }, null, null),
    "Standard (projektets förval) · dynamisk (CDS)",
  );
});

test("tolkaRegnTal, regnSignatur, lasRegnVal och regnValHtml fungerar deterministiskt", () => {
  assert.equal(tolkaRegnTal("1,25"), 1.25);
  assert.equal(tolkaRegnTal(""), null);
  assert.ok(Number.isNaN(tolkaRegnTal("abc")));

  const a = regnSignatur(medRegnForval(STANDARD_REGNVAL, "10ar"), null);
  const b = regnSignatur(medRegnForval(STANDARD_REGNVAL, "100ar"), null);
  const c = regnSignatur({ ...STANDARD_REGNVAL, berakningstyp: "dynamisk", regntyp: "cds" }, null);
  const d = regnSignatur({ ...STANDARD_REGNVAL, berakningstyp: "dynamisk", regntyp: "block" }, null);
  assert.notEqual(a, b);
  assert.notEqual(c, d);

  assert.deepEqual(lasRegnVal(null), STANDARD_REGNVAL);
  const laddad = lasRegnVal({ forval: "extrem", egetLage: "mm", regn_mm: 120, berakningstyp: "dynamisk", regntyp: "block" });
  assert.equal(laddad.forval, "extrem");
  assert.equal(laddad.berakningstyp, "dynamisk");
  assert.equal(laddad.regntyp, "block");

  const html = regnValHtml({ ...STANDARD_REGNVAL, forval: "eget", egetLage: "idf", berakningstyp: "dynamisk" }, null, 15, null, false);
  assert.match(html, /data-regn-forval="100ar"/);
  assert.match(html, /data-regn-berakningstyp="dynamisk"/);
  assert.match(html, /data-regn-regntyp="cds"/);
  assert.match(html, /ar-regn-ar/);
  assert.match(html, /15/);

  const extremDynHtml = regnValHtml({ ...STANDARD_REGNVAL, forval: "extrem", berakningstyp: "dynamisk" }, null, null, null, false);
  assert.match(extremDynHtml, /data-regn-regntyp="cds"[^>]*disabled/);
  assert.match(extremDynHtml, /CDS-regn kräver återkomsttid/);
});

test("Etapp 1B: källangivna förlustförval, saklig graf-upplysning och flödesvägarnas bredd_klass", () => {
  assert.deepEqual(
    FORLUST_PROFILER.map((p) => p.id),
    ["konservativ", "p110_schablon", "smhi_lik", "eget"],
  );
  const p110 = { ...STANDARD_FORLUSTVAL, profil: "p110_schablon" as const };
  const smhi = { ...STANDARD_FORLUSTVAL, profil: "smhi_lik" as const };
  const eget2d = {
    ...STANDARD_FORLUSTVAL,
    profil: "eget" as const,
    infiltrationAktiv: true,
    jordart: "sand" as const,
    initial_mm: 5,
  };

  assert.deepEqual(tillForlustParam(STANDARD_FORLUSTVAL, null, "2d"), {
    avtappning_mm_h: null,
    forlust_profil: null,
    infiltration: null,
  });
  assert.deepEqual(tillForlustParam(p110, 99, "2d"), {
    avtappning_mm_h: null,
    forlust_profil: "p110_schablon",
    infiltration: null,
  });
  assert.deepEqual(tillForlustParam(smhi, null, "graf"), {
    avtappning_mm_h: null,
    forlust_profil: "smhi_lik",
    infiltration: null,
  });
  assert.deepEqual(tillForlustParam(eget2d, 12, "2d"), {
    avtappning_mm_h: 12,
    forlust_profil: "eget",
    infiltration: { jordart: "sand", initial_mm: 5, hog_markfukt: false, tjale: false },
  });
  assert.equal(valideraForlustVal(eget2d, "2d"), null);
  assert.ok(valideraForlustVal({ ...eget2d, initial_mm: -1 }, "2d"));
  assert.ok(valideraForlustVal({ ...eget2d, initial_mm: 150 }, "2d"));

  // Signaturer för konservativ är 100 % oförändrade, medan P110 / SMHI-lik rundturar via serverns KorningPost
  assert.equal(
    regnSignatur(STANDARD_REGNVAL, null, "2d"),
    regnSignatur(STANDARD_REGNVAL, null, "2d", STANDARD_FORLUSTVAL),
  );
  const sigP110 = regnSignatur(STANDARD_REGNVAL, null, "2d", p110);
  assert.notEqual(sigP110, regnSignatur(STANDARD_REGNVAL, null, "2d"));
  assert.equal(
    regnSignaturFranKorningar([
      {
        mall: "vatten",
        status: { status: "klar" },
        vyer: [],
        skyfall_metod: "2d",
        avtappning_mm_h: 20,
        forlust_profil: "p110_schablon",
        infiltration: { jordart: "moran", initial_mm: 2, hog_markfukt: false, tjale: false },
        regn: {
          aterkomsttid_ar: 100,
          varaktighet_min: 60,
          klimatfaktor: 1.25,
          regn_mm: 68,
          berakningstyp: "dynamisk",
          regntyp: "block",
          kalla: "stockholm",
          ar_standard: true,
          skyfall_metod: "2d",
        },
      },
    ]),
    sigP110,
  );
  assert.equal(forlustValFranServer({ forlust_profil: "smhi_lik" }).profil, "smhi_lik");
  assert.equal(lasForlustVal({ profil: "p110_schablon" }).profil, "p110_schablon");
  assert.deepEqual(lasForlustVal(null), STANDARD_FORLUSTVAL);

  // Graf-upplysning + förlustförval i HTML
  const htmlGraf = regnValHtml(STANDARD_REGNVAL, null, null, null, false, "graf", p110);
  assert.match(
    htmlGraf,
    /Statisk sänkgraf visar stående vatten i sänkor och tunna rinnlinjer — välj 2D för strömmande bredd, hastighet och fara\./,
  );
  assert.match(htmlGraf, /data-forlust-profil="p110_schablon"[^>]*aria-pressed="true"/);
  assert.match(htmlGraf, /Svenskt Vatten P110/);
  assert.match(valdRegnText(STANDARD_REGNVAL, null, null, "2d", p110), /P110 schablon/);

  const htmlEget2d = regnValHtml(STANDARD_REGNVAL, null, 12, null, false, "2d", eget2d);
  assert.match(htmlEget2d, /data-forlust-kryss="infiltrationAktiv"[^>]*checked/);
  assert.match(htmlEget2d, /data-forlust-falt="jordart"/);

  // Flödesvägarnas deterministiska bredd_klass (1, 2, 3)
  assert.equal(flodesBreddKlass(undefined, 800), 1);
  assert.equal(flodesBreddKlass(undefined, 2500), 2);
  assert.equal(flodesBreddKlass(undefined, 10000), 2);
  assert.equal(flodesBreddKlass(undefined, 10001), 3);
  const karta = vektorTillKarta({
    slag: "flodesvagar",
    scenario: "fore",
    korning_id: "k-1",
    meta: { antal_totalt: 2, visade: 2 },
    features: [
      {
        geometry: { type: "LineString", coordinates: [[150000, 6580000], [150010, 6580000]] },
        properties: { tillrinning_m2: 12000, bredd_klass: 3, ordning: 3, langd_m: 10, lutning: 0.01 },
      },
      {
        geometry: { type: "LineString", coordinates: [[150010, 6580000], [150020, 6580000]] },
        properties: { tillrinning_m2: 900, bredd_klass: 1, ordning: 1, langd_m: 10, lutning: 0.02 },
      },
    ],
  });
  assert.equal(karta.fc.features[0]?.properties?.bredd_klass, 3);
  assert.equal(karta.fc.features[1]?.properties?.bredd_klass, 1);
});

test("konservativ förlustprofil läcker aldrig kvarvarande avtappning och #ar-regn-avt visas endast i Eget", () => {
  const konservativ = { ...STANDARD_FORLUSTVAL, profil: "konservativ" as const };
  const p110 = { ...STANDARD_FORLUSTVAL, profil: "p110_schablon" as const };
  const smhi = { ...STANDARD_FORLUSTVAL, profil: "smhi_lik" as const };
  const eget = { ...STANDARD_FORLUSTVAL, profil: "eget" as const };

  // 1. Explicit konservativ nollställer alltid avtappning (0 mm/h) i API-parametrar, signatur och sammanfattning
  assert.deepEqual(tillForlustParam(konservativ, 20, "2d"), {
    avtappning_mm_h: null,
    forlust_profil: null,
    infiltration: null,
  });
  assert.deepEqual(tillForlustParam(konservativ, 20, "graf"), {
    avtappning_mm_h: null,
    forlust_profil: null,
    infiltration: null,
  });
  assert.equal(
    regnSignatur(STANDARD_REGNVAL, 20, "2d", konservativ),
    regnSignatur(STANDARD_REGNVAL, null, "2d", konservativ),
  );
  assert.equal(
    regnSignatur(STANDARD_REGNVAL, 20, "graf", konservativ),
    regnSignatur(STANDARD_REGNVAL, null, "graf"),
  );
  assert.doesNotMatch(valdRegnText(STANDARD_REGNVAL, null, 20, "2d", konservativ), /20,0 mm\/h/);
  assert.match(valdRegnText(STANDARD_REGNVAL, null, 20, "2d", eget), /avtappning 20,0 mm\/h/);

  // 2. #ar-regn-avt (och dess feltext) renderas ALDRIG utanför förlustprofil "eget", inte ens med eget regn
  const egetRegn = { ...STANDARD_REGNVAL, forval: "eget" as const, egetLage: "idf" as const };
  for (const prof of [konservativ, p110, smhi]) {
    const html = regnValHtml(egetRegn, null, 20, null, true, "graf", prof);
    assert.doesNotMatch(html, /id="ar-regn-avt"/);
    assert.doesNotMatch(html, /Avtappningen måste vara minst 0 mm\/h/);
  }
  const htmlEget = regnValHtml(egetRegn, null, 20, null, true, "graf", eget);
  assert.match(htmlEget, /id="ar-regn-avt"/);
  assert.match(htmlEget, /Avtappningen måste vara minst 0 mm\/h/);

  // 3. Bakåtkompatibilitet med server och äldre sessionStorage utan `forlust`-fält
  assert.equal(forlustValFranServer({ avtappning_mm_h: 15 }).profil, "eget");
  assert.equal(forlustValFranServer({ avtappning_mm_h: 0 }).profil, "konservativ");

  const tLegacy = tillstandFor("proj-legacy-test");
  tLegacy.avtappning = 15;
  assert.equal(aktuellForlust(tLegacy).profil, "eget");

  const tKonservativ = tillstandFor("proj-konservativ-test");
  tKonservativ.avtappning = 20;
  tKonservativ.forlust = konservativ;
  assert.equal(aktuellForlust(tKonservativ).profil, "konservativ");
  tKonservativ.lageVyer = [
    {
      id: "vy-v",
      avsnitt: "vatten",
      rubrik: "Skyfall",
      mattnamn: "Vattendjup",
      korning_id: "k-1",
      fore_lager: "l1",
      efter_lager: null,
      skillnad_lager: "l1",
      efter_namn: "Läget idag",
      andring: "",
      lage_idag: true,
    },
  ];
  tKonservativ.lageRegnSignatur = regnSignatur(STANDARD_REGNVAL, null, "graf");
  assert.equal(bedomInstallningsStatus(tKonservativ, "vatten").regnUtdaterat, false);
});
