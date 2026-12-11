import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { ApiFel, OinloggadFel, startaRapportJobb } from "../api.ts";
import { dagsljusReferens, type DagsljusGpuIndata, type DagsljusGpuResultat } from "../gpu/dagsljusLayout.ts";
import type { SnabbskissDagsljusSvar } from "../karta/kartapi.ts";
import type { K9Andring } from "../karta/plandok.ts";
import { renderaAvlasningElement } from "./arbetsyta-hjalp.ts";
import { TOMT_LUFT_FORM, byggRapportValForSkapa, skapaPanelHtml } from "./rapportskapa.ts";
import { tillstandFor } from "./tillstand.ts";
import {
  SNABBSKISS_BERAKNINGSPLATS,
  SNABBSKISS_MARKNING,
  SNABBSKISS_PREFIX,
  SNABBSKISS_PUNKT_SUFFIX,
  SNABBSKISS_VERIFIERAD_F64,
  avkodaK37Float32,
  avkodaK51Dagsljus,
  farglaggSnabbskiss,
  fonsterUtbredning,
  korSnabbskiss,
  rensaEfterSnabbskiss,
  rensaSnabbskiss,
  rgbaTillPngDataUrl,
  snabbskissPunktAvlasning,
  snabbskissRasterLager,
  snabbskissReservText,
  snabbskissSteg2Html,
  snabbskissTeckenHtml,
  snabbskissTillstandFor,
  synligSnabbskissForArbetslage,
  tillampaForslagPaMosaik,
  vaxlaSnabbskissAnalys,
  type BefintligByggnadInput,
  type SnabbskissGpuMotor,
} from "./snabbskiss.ts";

function kodaK37(arr: Float32Array, form: number[]): { dtyp: "float32"; form: number[]; base64: string } {
  const bytes = new Uint8Array(arr.length * 4);
  const view = new DataView(bytes.buffer);
  for (let i = 0; i < arr.length; i += 1) view.setFloat32(i * 4, arr[i] as number, true);
  return {
    dtyp: "float32",
    form,
    base64: Buffer.from(bytes).toString("base64"),
  };
}

function skapaDemoK51(medTerrang = true): {
  svar: SnabbskissDagsljusSvar;
  befintlig: BefintligByggnadInput;
} {
  const nx = 30;
  const ny = 30;
  const cell_m = 2;
  const fonster = [5, 25, 5, 25] as const;
  const terrangFull = new Float32Array(nx * ny);
  terrangFull.fill(10.0);
  const z = new Float32Array(terrangFull);

  // Befintligt hus (10 m högt -> takhöjd 20 m) på x: [20, 32], y: [80, 92] (vast=0, nord=100 -> col 10..16, row 4..10).
  // Ligger innanför fönstret r=[5..25), c=[5..25) (row 5..10, col 10..16).
  for (let r = 5; r < 10; r += 1) {
    for (let c = 10; c < 16; c += 1) {
      z[r * nx + c] = 20.0;
    }
  }
  // En NaN-cell i fönstret för att verifiera transparens & NaN-skydd.
  z[20 * nx + 20] = Number.NaN;

  const [r0, r1, c0, c1] = fonster;
  const terrangF = new Float32Array((r1 - r0) * (c1 - c0));
  for (let r = r0; r < r1; r += 1) {
    for (let c = c0; c < c1; c += 1) {
      terrangF[(r - r0) * (c1 - c0) + (c - c0)] = terrangFull[r * nx + c] as number;
    }
  }

  const grad = Math.PI / 180;
  const solPos = [
    [15, 110],
    [28, 150],
    [38, 180],
    [32, 215],
    [18, 250],
  ] as const;
  const solHojd = Float32Array.from(solPos.map(([h]) => h * grad));
  const solAz = Float32Array.from(solPos.map(([, a]) => a * grad));

  const svar: SnabbskissDagsljusSvar = {
    format: "floden-snabbskiss-dagsljus/v1",
    projekt: "demo",
    scenario: "nulage",
    analys: "soltimmar_mark",
    markning: SNABBSKISS_MARKNING,
    berakningsplats: SNABBSKISS_BERAKNINGSPLATS,
    verifierad_f64: SNABBSKISS_VERIFIERAD_F64,
    dataklass: "oppet",
    kodversion: "test",
    cell_m,
    nx,
    ny,
    vast_m: 1000,
    nord_m: 2000,
    fonster,
    rmax_celler: 12,
    n_riktningar: 16,
    steg_h: 1.0,
    datum: ["2025-06-21"],
    z_m: kodaK37(z, [ny, nx]),
    terrang_m: medTerrang ? kodaK37(terrangF, [r1 - r0, c1 - c0]) : null,
    sol_hojd_rad: kodaK37(solHojd, [solPos.length]),
    sol_azimut_rad: kodaK37(solAz, [solPos.length]),
  };

  const befintlig: BefintligByggnadInput = {
    id: "hus-1",
    hojd_m: 10.0,
    ring: [
      [1020, 1990],
      [1032, 1990],
      [1032, 1980],
      [1020, 1980],
    ],
  };

  return { svar, befintlig };
}

function skapaReferensGpuMotor(maxBuffert = 64 * 1024 * 1024, opts: { forloradEfter?: string | null; kastaFel?: Error } = {}): SnabbskissGpuMotor & {
  korningar: number;
  senasteFonster: readonly [number, number, number, number] | null;
  avslutad: boolean;
} {
  let forloradOrsak: string | null = null;
  const motor = {
    korningar: 0,
    senasteFonster: null as readonly [number, number, number, number] | null,
    avslutad: false,
    maxBuffertByte: () => maxBuffert,
    forlorad: () => forloradOrsak,
    korSvfOchSoltimmar: async (indata: DagsljusGpuIndata, alt?: { fonster?: readonly [number, number, number, number] }): Promise<DagsljusGpuResultat> => {
      motor.korningar += 1;
      if (opts.kastaFel) throw opts.kastaFel;
      if (opts.forloradEfter) {
        forloradOrsak = opts.forloradEfter;
      }
      const [r0, r1, c0, c1] = alt?.fonster ?? [0, indata.ny, 0, indata.nx];
      motor.senasteFonster = [r0, r1, c0, c1];
      const celler: number[] = [];
      for (let r = r0; r < r1; r += 1) {
        for (let c = c0; c < c1; c += 1) celler.push(r * indata.nx + c);
      }
      const ref = dagsljusReferens(indata, celler);
      const svf = new Float32Array(indata.nx * indata.ny);
      const soltimmar_h = new Float32Array(indata.nx * indata.ny);
      for (let k = 0; k < celler.length; k += 1) {
        const idx = celler[k]!;
        svf[idx] = ref.svf[k]!;
        soltimmar_h[idx] = ref.soltimmar_h[k]!;
      }
      return {
        svf,
        soltimmar_h,
        kortid_ms: 12.5,
        antal_pass: 1,
        gpu_buffrar_mb: 0.5,
        berakningsplats: "klient_webgpu_f32",
        fonster: [r0, r1, c0, c1],
      };
    },
    avsluta: () => {
      motor.avslutad = true;
    },
  };
  return motor;
}

test("K51-avkodning dekodar little-endian base64 float32 och exakt fönsterutbredning", () => {
  const { svar } = skapaDemoK51(true);
  const avk = avkodaK51Dagsljus(svar);
  assert.equal(avk.indata.nx, 30);
  assert.equal(avk.indata.ny, 30);
  assert.equal(avk.nx_fonster, 20);
  assert.equal(avk.ny_fonster, 20);
  assert.ok(avk.terrang_m && avk.terrang_m.length === 400);
  assert.equal(avk.indata.z_m[6 * 30 + 12], 20);
  assert.ok(Number.isNaN(avk.indata.z_m[20 * 30 + 20]!));
  assert.deepEqual(fonsterUtbredning(1000, 2000, 2, [5, 25, 5, 25]), {
    x_min: 1010,
    x_max: 1050,
    y_min: 1950,
    y_max: 1990,
  });

  assert.throws(() => avkodaK37Float32({ dtyp: "float64", form: [1], base64: "" }), /float32/);
});

test("snabbskiss kör WebGPU över fonster, gör NaN transparent, märker lager + punktavläsning och byter analys lokalt", async () => {
  const projekt = "test-demo-1";
  rensaSnabbskiss(projekt);
  const { svar } = skapaDemoK51(true);
  const motor = skapaReferensGpuMotor();
  let k51Anrop = 0;

  const res = await korSnabbskiss(projekt, {
    lage: "nulage",
    harWebGpuFn: () => true,
    skapaMotorFn: async () => motor,
    hamtaK51Fn: async () => {
      k51Anrop += 1;
      return svar;
    },
  });

  assert.ok(res);
  assert.equal(k51Anrop, 1);
  assert.equal(motor.korningar, 1);
  assert.deepEqual(motor.senasteFonster, [5, 25, 5, 25]);
  assert.ok(motor.avslutad);
  assert.ok(res.id.startsWith(SNABBSKISS_PREFIX));
  assert.equal(res.berakningsplats, SNABBSKISS_BERAKNINGSPLATS);
  assert.equal(res.verifierad_f64, false);

  const lager = snabbskissRasterLager(res);
  assert.ok(lager.id.startsWith("snabbskiss-"));
  assert.ok(lager.kalla.slag === "bild" && lager.kalla.url.startsWith("data:image/png;base64,"));

  // PNG börjar med giltig PNG-signatur och NaN-cellen (r=20->15, c=20->15) är transparent (alfa=0).
  const pngBytes = Buffer.from(res.bildUrl.replace("data:image/png;base64,", ""), "base64");
  assert.deepEqual([...pngBytes.subarray(0, 8)], [137, 80, 78, 71, 13, 10, 26, 10]);

  const pix = farglaggSnabbskiss(res.solRaster, res.ny_fonster, res.nx_fonster, 0, res.solMaxSkala);
  const nanLocalIdx = (20 - 5) * res.nx_fonster + (20 - 5);
  assert.equal(pix.rgba[nanLocalIdx * 4 + 3], 0);
  const finitLocalIdx = (15 - 5) * res.nx_fonster + (15 - 5);
  assert.ok((pix.rgba[finitLocalIdx * 4 + 3] ?? 0) > 0);
  assert.ok(rgbaTillPngDataUrl(pix.rgba, pix.bredd, pix.hojd).startsWith("data:image/png;base64,"));

  // NaN-punkten ger null i punktavläsningen; ändlig punkt slutar alltid med " (snabbskiss)".
  assert.equal(snabbskissPunktAvlasning(res, 1041, 1959), null);
  const avl = snabbskissPunktAvlasning(res, 1031, 1969);
  assert.ok(avl && avl.text.endsWith(SNABBSKISS_PUNKT_SUFFIX));

  // HTML-avläsningen i arbetsyta-hjalp visar " (snabbskiss)" för Steg 2.
  const domMock = { hidden: true, innerHTML: "" };
  renderaAvlasningElement(domMock, {
    senasteAvl: null,
    vy: null,
    lage: "nulage",
    amne: "dagsljus",
    visaTak: false,
    treDText: null,
    hojdText: null,
    snabbskissAvl: avl,
  });
  assert.equal(domMock.hidden, false);
  assert.match(domMock.innerHTML, /\(snabbskiss\)/);

  // Teckenförklaring och Steg 2-banner visar exakt icke-stängbar märkning.
  const tecken = snabbskissTeckenHtml(res);
  assert.ok(tecken.includes(SNABBSKISS_MARKNING));
  assert.match(tecken, /data-snabbskiss-markning="fast"/);

  const panel = snabbskissSteg2Html({ tillstand: snabbskissTillstandFor(projekt), harForslag: true });
  assert.match(panel, /id="ar-snabbskiss-kor"/);
  assert.ok(panel.includes(SNABBSKISS_MARKNING));

  // Växla mellan Soltimmar och SVF utan att anropa server eller GPU igen.
  const svfRes = vaxlaSnabbskissAnalys(projekt, "svf_mark");
  assert.ok(svfRes && svfRes.analys === "svf_mark" && svfRes.id.startsWith("snabbskiss-"));
  assert.equal(k51Anrop, 1);
  assert.equal(motor.korningar, 1);
  const svfAvl = snabbskissPunktAvlasning(svfRes, 1031, 1969);
  assert.ok(svfAvl && svfAvl.text.endsWith(SNABBSKISS_PUNKT_SUFFIX));
  rensaSnabbskiss(projekt);
});

test("ritat förslag (byggnad_ny, byggnad_hojd, byggnad_bort) räknas lokalt utan serverrunda och faller tillbaka utan terrang_m", async () => {
  const projekt = "test-demo-forslag";
  rensaSnabbskiss(projekt);
  const { svar, befintlig } = skapaDemoK51(true);
  let k51Anrop = 0;

  // 1. Nuläge cachas.
  const resNulage = await korSnabbskiss(projekt, {
    lage: "nulage",
    harWebGpuFn: () => true,
    skapaMotorFn: async () => skapaReferensGpuMotor(),
    hamtaK51Fn: async () => {
      k51Anrop += 1;
      return svar;
    },
  });
  assert.ok(resNulage);
  assert.equal(k51Anrop, 1);

  // 2. Nytt hus söder om (r=16, c=15) ger ny skugga norrut utan nytt K51-anrop!
  const nyByggnad: K9Andring = {
    typ: "byggnad_ny",
    andring_id: "ny-1",
    geometri: {
      type: "Polygon",
      coordinates: [[[1026, 1968], [1034, 1968], [1034, 1960], [1026, 1960], [1026, 1968]]],
    },
    egenskaper: { hojd_m: 20 },
  };
  const resEfterNy = await korSnabbskiss(projekt, {
    lage: "efter",
    andringar: [nyByggnad],
    befintligaByggnader: [befintlig],
    harWebGpuFn: () => true,
    skapaMotorFn: async () => skapaReferensGpuMotor(),
    hamtaK51Fn: async () => {
      k51Anrop += 1;
      return svar;
    },
  });
  assert.ok(resEfterNy);
  assert.equal(resEfterNy.lokalAndring, true);
  assert.equal(k51Anrop, 1, "byggnad_ny ska inte kräva någon ny serverrunda");
  const solFöre = snabbskissPunktAvlasning(resNulage, 1030, 1973)!.varde!;
  const solEfter = snabbskissPunktAvlasning(resEfterNy, 1030, 1973)!.varde!;
  assert.ok(solEfter < solFöre, `nytt hus söder om punkten bör minska soltimmar (${solEfter} < ${solFöre})`);

  // 3. Rivning (`byggnad_bort`) återställer terrang_m lokalt utan serverrunda.
  const rivHus: K9Andring = {
    typ: "byggnad_bort",
    andring_id: "bort_hus-1",
    geometri: null,
    egenskaper: { byggnads_id: "hus-1" },
  };
  const resEfterRiv = await korSnabbskiss(projekt, {
    lage: "efter",
    andringar: [rivHus],
    befintligaByggnader: [befintlig],
    harWebGpuFn: () => true,
    skapaMotorFn: async () => skapaReferensGpuMotor(),
    hamtaK51Fn: async () => {
      k51Anrop += 1;
      return svar;
    },
  });
  assert.ok(resEfterRiv);
  assert.equal(resEfterRiv.lokalAndring, true);
  assert.equal(k51Anrop, 1, "byggnad_bort med terrang_m ska inte kräva ny serverrunda");
  const solUnderRivetFöre = snabbskissPunktAvlasning(resNulage, 1026, 1985)!.varde!;
  const solUnderRivetEfter = snabbskissPunktAvlasning(resEfterRiv, 1026, 1985)!.varde!;
  assert.ok(solUnderRivetEfter <= solUnderRivetFöre);

  // 4. Saknas terrang_m vid rivning/sänkning -> hämtar scenario från servern i stället.
  const { svar: utanTerrang } = skapaDemoK51(false);
  const avkUtan = avkodaK51Dagsljus(utanTerrang);
  const utfall = tillampaForslagPaMosaik(avkUtan, [rivHus], [befintlig]);
  assert.equal(utfall.lokaltMojligt, false);

  rensaSnabbskiss("test-fallback-scen");
  const kalladeScenarier: Array<string | null | undefined> = [];
  const resScenFallback = await korSnabbskiss("test-fallback-scen", {
    lage: "efter",
    scenarioSlug: "mitt-forslag",
    andringar: [rivHus],
    befintligaByggnader: [befintlig],
    harWebGpuFn: () => true,
    skapaMotorFn: async () => skapaReferensGpuMotor(),
    hamtaK51Fn: async (_p, val) => {
      kalladeScenarier.push(val?.scenario);
      return utanTerrang;
    },
  });
  assert.ok(resScenFallback);
  assert.deepEqual(kalladeScenarier, ["nulage", "mitt-forslag"]);
  rensaSnabbskiss(projekt);
  rensaSnabbskiss("test-fallback-scen");
});

test("reservväg vid saknad WebGPU, buffertgräns, device.lost, GPU-fel och serverfel rensar lager och ger ärlig svensk text", async () => {
  const { svar } = skapaDemoK51(true);
  const projekt = "test-reserv";

  const fallbacks: Array<{ namn: string; opts: Parameters<typeof korSnabbskiss>[1]; forvanta: RegExp }> = [
    {
      namn: "saknad navigator.gpu",
      opts: { harWebGpuFn: () => false },
      forvanta: /WebGPU stöds inte/,
    },
    {
      namn: "requestAdapter() ger null",
      opts: { harWebGpuFn: () => true, skapaMotorFn: async () => null },
      forvanta: /ingen WebGPU-adapter/,
    },
    {
      namn: "bufferten överskrider maxBuffertByte",
      opts: {
        harWebGpuFn: () => true,
        skapaMotorFn: async () => skapaReferensGpuMotor(100),
        hamtaK51Fn: async () => svar,
      },
      forvanta: /ryms inte i GPU-buffertgränsen/,
    },
    {
      namn: "device.lost under körning",
      opts: {
        harWebGpuFn: () => true,
        skapaMotorFn: async () => skapaReferensGpuMotor(64 * 1024 * 1024, { forloradEfter: "drivrutinen startades om" }),
        hamtaK51Fn: async () => svar,
      },
      forvanta: /grafikkortet förlorades/,
    },
    {
      namn: "shader-/minnesfel",
      opts: {
        harWebGpuFn: () => true,
        skapaMotorFn: async () => skapaReferensGpuMotor(64 * 1024 * 1024, { kastaFel: new Error("Grafikkortets minne räckte inte") }),
        hamtaK51Fn: async () => svar,
      },
      forvanta: /minne räckte inte/,
    },
    {
      namn: "server 401",
      opts: {
        lage: "efter",
        scenarioSlug: "forslag-1",
        harWebGpuFn: () => true,
        skapaMotorFn: async () => skapaReferensGpuMotor(),
        hamtaK51Fn: async () => {
          throw new OinloggadFel();
        },
      },
      forvanta: /401/,
    },
    {
      namn: "server 403",
      opts: {
        lage: "efter",
        scenarioSlug: "forslag-1",
        harWebGpuFn: () => true,
        skapaMotorFn: async () => skapaReferensGpuMotor(),
        hamtaK51Fn: async () => {
          throw new ApiFel("Behörighet saknas", 403);
        },
      },
      forvanta: /403/,
    },
    {
      namn: "server 422",
      opts: {
        lage: "efter",
        scenarioSlug: "forslag-1",
        harWebGpuFn: () => true,
        skapaMotorFn: async () => skapaReferensGpuMotor(),
        hamtaK51Fn: async () => {
          throw new ApiFel("Mosaiken överskrider maxgräns", 422);
        },
      },
      forvanta: /maxgräns/,
    },
  ];

  for (const f of fallbacks) {
    rensaSnabbskiss(projekt);
    // Fyll först med ett lyckat resultat för att verifiera att lagret tas bort vid fel!
    const fore = await korSnabbskiss(projekt, {
      harWebGpuFn: () => true,
      skapaMotorFn: async () => skapaReferensGpuMotor(),
      hamtaK51Fn: async () => svar,
    });
    assert.ok(fore);
    assert.ok(snabbskissTillstandFor(projekt).resultat);

    const efter = await korSnabbskiss(projekt, f.opts);
    assert.equal(efter, null, `${f.namn} ska ge null`);
    const st = snabbskissTillstandFor(projekt);
    assert.equal(st.resultat, null, `${f.namn} måste ta bort snabbskisslagret`);
    assert.ok(st.fel?.startsWith("Snabbskiss går inte i den här webbläsaren: "), st.fel ?? "");
    assert.ok(st.fel?.endsWith("Resultatet räknas på servern som vanligt."), st.fel ?? "");
    assert.match(st.fel ?? "", f.forvanta);
    assert.equal(st.fel, snabbskissReservText(st.fel!.slice("Snabbskiss går inte i den här webbläsaren: ".length, -". Resultatet räknas på servern som vanligt.".length)));

    const panel = snabbskissSteg2Html({ tillstand: st, harForslag: false });
    assert.ok(panel.includes("ar-snabbskiss-reserv"));
    assert.ok(!panel.includes("ar-snabbskiss-banner"), "ingen aktiv banner när lagret tagits bort");
  }
  rensaSnabbskiss(projekt);
});

test("HÅRD ISOLERING: Steg 3 Rapport (rapport*.ts och tillstand.ts) importerar eller läser aldrig snabbskiss och läcker inget i rapportanrop", async () => {
  // 1. Statisk kontroll av all kod i Steg 3 + delat tillstånd.
  const filer = [
    new URL("./rapport.ts", import.meta.url),
    new URL("./rapportskapa.ts", import.meta.url),
    new URL("./rapportfoljning.ts", import.meta.url),
    new URL("./tillstand.ts", import.meta.url),
  ];
  for (const url of filer) {
    const src = readFileSync(url, "utf-8");
    assert.doesNotMatch(src, /snabbskiss/i, `${url.pathname} får aldrig referera till snabbskiss`);
    assert.doesNotMatch(src, /klient_webgpu_f32/, `${url.pathname} får aldrig referera till WebGPU-beräkningsplats`);
    assert.doesNotMatch(src, /verifierad_f64/, `${url.pathname} får aldrig referera till snabbskiss-flagga`);
  }

  // 2. Runtime-kontroll: snabbskiss-körning påverkar varken tillstandFor(projekt), rapportpanelen eller rapport-API-kroppen.
  const projekt = "test-rapport-isolering";
  rensaSnabbskiss(projekt);
  const t = tillstandFor(projekt);
  const { svar } = skapaDemoK51(true);
  const res = await korSnabbskiss(projekt, {
    harWebGpuFn: () => true,
    skapaMotorFn: async () => skapaReferensGpuMotor(),
    hamtaK51Fn: async () => svar,
  });
  assert.ok(res);

  // FlodeTillstand får inte innehålla några snabbskissfält.
  assert.doesNotMatch(JSON.stringify(Object.keys(t)), /snabbskiss/i);

  const amneObj = {
    id: "dagsljus",
    namn: "Dagsljus",
    mall: true,
    kan_skapas: true,
    forklaring: null,
    forval_korning: null,
    korningar: [],
  };
  const valRes = byggRapportValForSkapa(
    amneObj,
    {
      val: { scenario: "demo", fragor: ["DA-01"] },
      slag: "demo",
      korningText: "Körning demo",
      varning: null,
      saknasKorning: false,
      fragor: [{ id: "DA-01", text: "Soltimmar" }],
      fragorText: "1 fråga",
    },
    TOMT_LUFT_FORM,
    null,
    ["dagsljus"],
  );
  assert.equal(valRes.ok, true);
  if (!valRes.ok) throw new Error((valRes as { ok: false; fel: string }).fel);
  assert.doesNotMatch(JSON.stringify(valRes.val), /snabbskiss|klient_webgpu_f32|verifierad_f64/i);

  const html = skapaPanelHtml({
    amnen: [amneObj],
    valt: "dagsljus",
    best: t.bestallning,
    jobb: null,
    fel: null,
    projekt,
  });
  assert.doesNotMatch(html, /snabbskiss/i);

  // Kontrollera även nätverkskroppen i startaRapportJobb.
  const origFetch = globalThis.fetch;
  const origDoc = (globalThis as { document?: unknown }).document;
  let skickadBody = "";
  let skickadUrl = "";
  (globalThis as { document?: unknown }).document = { cookie: "" };
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    skickadUrl = String(input);
    skickadBody = String(init?.body ?? "");
    return new Response(
      JSON.stringify({ jobb_id: "r1", status: "ko", amne: "dagsljus", skapat: "2026-12-11T00:00:00Z" }),
      { status: 202, headers: { "Content-Type": "application/json" } },
    );
  }) as typeof fetch;
  try {
    await startaRapportJobb(projekt, "dagsljus", t.bestallning, valRes.val);
    assert.match(skickadUrl, /\/api\/projekt\/test-rapport-isolering\/rapporter/);
    assert.doesNotMatch(skickadBody, /snabbskiss|klient_webgpu_f32|verifierad_f64/i);
  } finally {
    globalThis.fetch = origFetch;
    if (origDoc === undefined) delete (globalThis as { document?: unknown }).document;
    else (globalThis as { document?: unknown }).document = origDoc;
    rensaSnabbskiss(projekt);
  }
});

test("F2 regression: SVF-chip före Snabbskiss hämtar alltid soltimmar-underlag så växling till Soltimmar inte ger 0,0 h", async () => {
  const projekt = "test-svf-forst";
  rensaSnabbskiss(projekt);
  const { svar } = skapaDemoK51(true);
  const motor = skapaReferensGpuMotor();
  const anropadeAnalyser: Array<string | null | undefined> = [];

  // Användaren väljer SVF-chipet innan Snabbskiss klickas.
  vaxlaSnabbskissAnalys(projekt, "svf_mark");
  const svfRes = await korSnabbskiss(projekt, {
    harWebGpuFn: () => true,
    skapaMotorFn: async () => motor,
    hamtaK51Fn: async (_p, val) => {
      anropadeAnalyser.push(val?.analys);
      return svar;
    },
  });

  assert.ok(svfRes);
  assert.equal(svfRes.analys, "svf_mark");
  assert.deepEqual(anropadeAnalyser, ["soltimmar_mark"], "K51 måste alltid hämta soltimmar_mark även när SVF valts först");

  // Växling tillbaka till Soltimmar behåller giltig solkarta (> 0 h).
  const solRes = vaxlaSnabbskissAnalys(projekt, "soltimmar_mark");
  assert.ok(solRes && solRes.maxVarde > 0, `förväntade giltiga soltimmar, fick max=${solRes?.maxVarde}`);
  const avl = snabbskissPunktAvlasning(solRes, 1031, 1969);
  assert.ok(avl && avl.varde !== null && avl.varde > 0);
  rensaSnabbskiss(projekt);
});

test("F1 regression: byggnad_hojd utan terrang_m nekar lokal patchning och byggnad_bort + byggnad_hojd på samma id återuppstår inte", () => {
  const { svar: medTerrang, befintlig } = skapaDemoK51(true);
  const { svar: utanTerrang } = skapaDemoK51(false);
  const avkMed = avkodaK51Dagsljus(medTerrang);
  const avkUtan = avkodaK51Dagsljus(utanTerrang);

  // 1. Höjning av befintlig byggnad utan terrang_m -> lokaltMojligt: false (server-fallback).
  const hojning: K9Andring = {
    typ: "byggnad_hojd",
    andring_id: "hojd_hus-1",
    geometri: null,
    egenskaper: { byggnads_id: "hus-1", hojd_m: 18 },
  };
  const utfallUtan = tillampaForslagPaMosaik(avkUtan, [hojning], [befintlig]);
  assert.equal(utfallUtan.lokaltMojligt, false);

  // Med terrang_m återställs marken först och höjningen appliceras till mark + 18 m (= 28 m).
  const utfallMed = tillampaForslagPaMosaik(avkMed, [hojning], [befintlig]);
  assert.equal(utfallMed.lokaltMojligt, true);
  if (utfallMed.lokaltMojligt) {
    assert.equal(utfallMed.z_m[6 * 30 + 12], 28);
  }

  // 2. byggnad_bort + byggnad_hojd på samma byggnads_id -> riven byggnad återuppstår aldrig.
  const riv: K9Andring = {
    typ: "byggnad_bort",
    andring_id: "bort_hus-1",
    geometri: null,
    egenskaper: { byggnads_id: "hus-1" },
  };
  const komboUtfall = tillampaForslagPaMosaik(avkMed, [hojning, riv], [befintlig]);
  assert.equal(komboUtfall.lokaltMojligt, true);
  if (komboUtfall.lokaltMojligt) {
    assert.equal(komboUtfall.z_m[6 * 30 + 12], 10, "riven byggnad måste förbli på terränghöjden 10 m");
  }
});

test("arbetslägen, scenarioskifte och terrängfigurer: skillnad/svep/3d döljer skiss, oppnaScenario/#ar-nytt rensar, markhojd går mot servern", async () => {
  const projekt = "test-arbetslage-och-figurer";
  rensaSnabbskiss(projekt);
  const { svar } = skapaDemoK51(true);

  // 1. Arbetslägen: synligSnabbskissForArbetslage visar nulage bara i nulage, efter bara i efter/redigera, och aldrig i skillnad/svep/3d.
  await korSnabbskiss(projekt, {
    lage: "nulage",
    harWebGpuFn: () => true,
    skapaMotorFn: async () => skapaReferensGpuMotor(),
    hamtaK51Fn: async () => svar,
  });
  assert.ok(synligSnabbskissForArbetslage(projekt, "dagsljus", "nulage"));
  assert.equal(synligSnabbskissForArbetslage(projekt, "dagsljus", "efter"), null);
  assert.equal(synligSnabbskissForArbetslage(projekt, "dagsljus", "redigera"), null);
  assert.equal(synligSnabbskissForArbetslage(projekt, "dagsljus", "skillnad"), null);
  assert.equal(synligSnabbskissForArbetslage(projekt, "dagsljus", "svep"), null);
  assert.equal(synligSnabbskissForArbetslage(projekt, "dagsljus", "3d"), null);
  assert.equal(synligSnabbskissForArbetslage(projekt, "vatten", "nulage"), null);

  // 2. Terrängfigurer (`harTerrangFigurer: true` eller markhojd i t.dok.figurer) -> hämtar sparat scenario från servern.
  const kalladeScenarier: Array<string | null | undefined> = [];
  const efterRes = await korSnabbskiss(projekt, {
    lage: "efter",
    scenarioSlug: "terrang-scen",
    harTerrangFigurer: true,
    harWebGpuFn: () => true,
    skapaMotorFn: async () => skapaReferensGpuMotor(),
    hamtaK51Fn: async (_p, val) => {
      kalladeScenarier.push(val?.scenario);
      return svar;
    },
  });
  assert.ok(efterRes);
  assert.equal(efterRes.lokalAndring, false);
  assert.deepEqual(kalladeScenarier, ["terrang-scen"]);

  // Synlig bara i efter och redigera, aldrig i nulage/skillnad/svep/3d.
  assert.equal(synligSnabbskissForArbetslage(projekt, "dagsljus", "nulage"), null);
  assert.ok(synligSnabbskissForArbetslage(projekt, "dagsljus", "efter"));
  assert.ok(synligSnabbskissForArbetslage(projekt, "dagsljus", "redigera"));
  assert.equal(synligSnabbskissForArbetslage(projekt, "dagsljus", "skillnad"), null);
  assert.equal(synligSnabbskissForArbetslage(projekt, "dagsljus", "svep"), null);
  assert.equal(synligSnabbskissForArbetslage(projekt, "dagsljus", "3d"), null);

  // 3. rensaEfterSnabbskiss rensar gammal efter-skiss och bevarar nulageCache; arbetsyta-redigera anropar den i oppnaScenario och #ar-nytt.
  assert.equal(rensaEfterSnabbskiss(projekt), true);
  assert.equal(snabbskissTillstandFor(projekt).resultat, null);
  assert.ok(snabbskissTillstandFor(projekt).nulageCache, "nulageCache ska bevaras vid scenariobyte");

  const redigeraSrc = readFileSync(new URL("./arbetsyta-redigera.ts", import.meta.url), "utf-8");
  assert.match(redigeraSrc, /oppnaScenario[\s\S]*?rensaEfterSnabbskiss\(projekt\)/);
  assert.match(redigeraSrc, /k\.id === "ar-nytt"[\s\S]*?rensaEfterSnabbskiss\(projekt\)/);
  rensaSnabbskiss(projekt);
});
