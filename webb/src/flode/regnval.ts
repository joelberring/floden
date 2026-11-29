/*
 * Regnväljare för skyfallsberäkningar: rena typer, förval, validering och formatering utan DOM.
 * Klienten räknar aldrig fram regnmängd (mm) ur IDF-parametrar — parametrarna skickas oförändrade
 * till serverns skyfallslösare som står för all fysik och IDF-beräkning (AGENTS.md).
 */
import { esc } from "../sidor.ts";
import { formatera, formateraHogst } from "../tal.ts";
import type {
  ForlustProfilId,
  InfiltrationParam,
  KorningPost,
  KorningRegnInfo,
  RegnForval,
  RegnParam,
  SkyfallMetod,
} from "../karta/kartapi.ts";
import type { RegnPost } from "./nyckeltal.ts";

export type { ForlustProfilId, InfiltrationParam, RegnForval, RegnParam, SkyfallMetod };

export const STANDARD_SKYFALL_METOD: SkyfallMetod = "graf";
export const STANDARD_FORLUST_PROFIL: ForlustProfilId = "konservativ";

export type JordartId = "moran" | "sand" | "silt" | "lera" | "berg" | "fyllning" | "torv";

export const JORDARTER: ReadonlyArray<{ id: JordartId; namn: string }> = [
  { id: "moran", namn: "Morän" },
  { id: "sand", namn: "Sand" },
  { id: "silt", namn: "Silt" },
  { id: "lera", namn: "Lera" },
  { id: "berg", namn: "Berg" },
  { id: "fyllning", namn: "Fyllning" },
  { id: "torv", namn: "Torv" },
];

export interface ForlustProfilMeta {
  id: ForlustProfilId;
  namn: string;
  kalla: string;
}

export const FORLUST_PROFILER: ReadonlyArray<ForlustProfilMeta> = [
  {
    id: "konservativ",
    namn: "Konservativ",
    kalla: "Förval: 0 mm/h ledningsavdrag och ingen markinfiltration (fullt ledningsnät, vattenmättad mark).",
  },
  {
    id: "p110_schablon",
    namn: "P110 schablon",
    kalla:
      "Svenskt Vatten P110 (2016) & Rawls m.fl. (1983): 20 mm/h ledningskapacitet + markinfiltration per K1-markslag (morän, 2 mm initialt i 2D).",
  },
  {
    id: "smhi_lik",
    namn: "SMHI-lik",
    kalla:
      "Jämförelseprofil mot SMHI (2026): 18 mm initialt/ledningsavdrag + markinfiltration per K1-markslag (morän i 2D).",
  },
  {
    id: "eget",
    namn: "Eget",
    kalla: "Egna värden för ledningsavtappning (mm/h) och valfri Green–Ampt-infiltration i 2D.",
  },
];

export interface ForlustVal {
  profil: ForlustProfilId;
  infiltrationAktiv: boolean;
  jordart: JordartId;
  initial_mm: number | null;
  hog_markfukt: boolean;
  tjale: boolean;
}

export const STANDARD_FORLUSTVAL: ForlustVal = {
  profil: "konservativ",
  infiltrationAktiv: false,
  jordart: "moran",
  initial_mm: 2,
  hog_markfukt: false,
  tjale: false,
};

export type RegnForvalId = "standard" | "10ar" | "100ar" | "extrem" | "eget";
export type EgetRegnLage = "idf" | "mm";
export type Berakningstyp = "statisk" | "dynamisk";
export type RegnTyp = "cds" | "block";

export interface RegnVal {
  forval: RegnForvalId;
  egetLage: EgetRegnLage;
  aterkomsttid_ar: number | null;
  varaktighet_min: number | null;
  klimatfaktor: number | null;
  regn_mm: number | null;
  berakningstyp: Berakningstyp;
  regntyp: RegnTyp;
}

export const STANDARD_REGNVAL: RegnVal = {
  forval: "standard",
  egetLage: "idf",
  aterkomsttid_ar: 100,
  varaktighet_min: 60,
  klimatfaktor: 1.25,
  regn_mm: 100,
  berakningstyp: "statisk",
  regntyp: "cds",
};

/** Sant när regnvalet anger total regnmängd i mm direkt (CDS kräver återkomsttid). */
export function arDirektMm(val: RegnVal): boolean {
  return val.forval === "extrem" || (val.forval === "eget" && val.egetLage === "mm");
}

/** Effektiv regntyp för valt regnval: direkt mm använder alltid blockregn. */
export function effektivRegntyp(val: RegnVal): RegnTyp {
  return arDirektMm(val) ? "block" : val.regntyp;
}

export interface RegnSnabbval {
  id: RegnForvalId;
  namn: string;
  beskrivning: string;
  param: RegnParam | null;
}

export const REGN_SNABBVAL: ReadonlyArray<RegnSnabbval> = [
  { id: "standard", namn: "Standard", beskrivning: "Projektets förvalda regn", param: null },
  {
    id: "10ar",
    namn: "10-årsregn",
    beskrivning: "10-årsregn · 60 min · kf 1,25",
    param: { aterkomsttid_ar: 10, varaktighet_min: 60, klimatfaktor: 1.25 },
  },
  {
    id: "100ar",
    namn: "100-årsregn",
    beskrivning: "100-årsregn · 60 min · kf 1,25",
    param: { aterkomsttid_ar: 100, varaktighet_min: 60, klimatfaktor: 1.25 },
  },
  {
    id: "extrem",
    namn: "Extremregn",
    beskrivning: "100 mm total nederbörd",
    param: { regn_mm: 100 },
  },
  { id: "eget", namn: "Eget", beskrivning: "Ange återkomsttid eller mm regn", param: null },
];

/** Skapar ett nytt RegnVal med valt snabbval, med bevarade egna fält. */
export function medRegnForval(aktuellt: RegnVal, forval: RegnForvalId): RegnVal {
  return { ...aktuellt, forval };
}

/** Tolkar ett decimaltal med komma eller punkt (tomt → null, ogiltigt → NaN). */
export function tolkaRegnTal(text: string): number | null {
  const rent = text.trim().replace(/[\s\u00a0\u202f]/g, "").replace(",", ".");
  if (rent === "") return null;
  if (!/^[+-]?(\d+(\.\d*)?|\.\d+)$/.test(rent)) return Number.NaN;
  const n = Number(rent);
  return Number.isFinite(n) ? n : Number.NaN;
}

/**
 * Validerar regnvalet mot serverns strikta gränser:
 * - regn_mm i (0, 500]
 * - aterkomsttid_ar i [1, 10000]
 * - varaktighet_min i [5, 2880]
 * - klimatfaktor i [0.5, 3.0]
 * Returnerar feltext på svenska eller null om allt är giltigt.
 */
export function valideraRegnVal(val: RegnVal): string | null {
  if (val.forval !== "eget") return null;
  if (val.egetLage === "mm") {
    const mm = val.regn_mm;
    if (mm === null || !Number.isFinite(mm) || mm <= 0 || mm > 500) {
      return "Regnmängden måste vara större än 0 och högst 500 mm.";
    }
    return null;
  }
  const ar = val.aterkomsttid_ar;
  const min = val.varaktighet_min;
  const kf = val.klimatfaktor;
  if (ar === null || !Number.isFinite(ar) || ar < 1 || ar > 10000) {
    return "Återkomsttiden måste vara mellan 1 och 10 000 år.";
  }
  if (min === null || !Number.isFinite(min) || min < 5 || min > 2880) {
    return "Varaktigheten måste vara mellan 5 och 2 880 minuter.";
  }
  if (kf === null || !Number.isFinite(kf) || kf < 0.5 || kf > 3.0) {
    return "Klimatfaktorn måste vara mellan 0,5 och 3,0.";
  }
  return null;
}

/** Omvandlar regnvalet till JSON-kroppen `regn` för servern (`null` = projektets standard och statisk, eller projektets standard i 2D). */
export function tillRegnParam(val: RegnVal, skyfallMetod: SkyfallMetod = "graf"): RegnParam | null {
  const rtyp = effektivRegntyp(val);
  if (skyfallMetod === "2d") {
    if (val.forval === "standard") return null;
    const snabb = REGN_SNABBVAL.find((x) => x.id === val.forval);
    if (snabb?.param) {
      return { ...snabb.param, regntyp: rtyp };
    }
    if (val.egetLage === "mm") {
      return val.regn_mm !== null && Number.isFinite(val.regn_mm)
        ? { regn_mm: val.regn_mm, regntyp: "block" }
        : null;
    }
    return {
      aterkomsttid_ar: val.aterkomsttid_ar,
      varaktighet_min: val.varaktighet_min,
      klimatfaktor: val.klimatfaktor,
      regntyp: rtyp,
    };
  }
  const dyn = val.berakningstyp === "dynamisk";
  if (val.forval === "standard") {
    return dyn ? { berakningstyp: "dynamisk", regntyp: rtyp } : null;
  }
  const snabb = REGN_SNABBVAL.find((x) => x.id === val.forval);
  if (snabb?.param) {
    return { ...snabb.param, berakningstyp: val.berakningstyp, regntyp: rtyp };
  }
  if (val.egetLage === "mm") {
    return val.regn_mm !== null && Number.isFinite(val.regn_mm)
      ? { regn_mm: val.regn_mm, berakningstyp: val.berakningstyp, regntyp: "block" }
      : null;
  }
  return {
    aterkomsttid_ar: val.aterkomsttid_ar,
    varaktighet_min: val.varaktighet_min,
    klimatfaktor: val.klimatfaktor,
    berakningstyp: val.berakningstyp,
    regntyp: rtyp,
  };
}

/** Validerar egna förlustparametrar (initial ytmagasinering i [0, 100] mm i 2D). */
export function valideraForlustVal(
  forlust: ForlustVal,
  skyfallMetod: SkyfallMetod = "graf",
): string | null {
  if (forlust.profil !== "eget" || skyfallMetod !== "2d" || !forlust.infiltrationAktiv) {
    return null;
  }
  const init = forlust.initial_mm;
  if (init !== null && (!Number.isFinite(init) || init < 0 || init > 100)) {
    return "Initial ytmagasinering måste ligga mellan 0 och 100 mm.";
  }
  return null;
}

/**
 * Omvandlar vald förlustprofil + avtappning till backendparametrar för `plan`/`kor`.
 * För förvalsprofilerna (`p110_schablon`, `smhi_lik`) slår servern upp de exakta värdena.
 */
export function tillForlustParam(
  forlust: ForlustVal,
  avtappning: number | null,
  skyfallMetod: SkyfallMetod = "graf",
): {
  avtappning_mm_h: number | null;
  forlust_profil: ForlustProfilId | null;
  infiltration: InfiltrationParam | null;
} {
  if (forlust.profil === "konservativ") {
    return { avtappning_mm_h: null, forlust_profil: null, infiltration: null };
  }
  if (forlust.profil === "p110_schablon" || forlust.profil === "smhi_lik") {
    return { avtappning_mm_h: null, forlust_profil: forlust.profil, infiltration: null };
  }
  const inf: InfiltrationParam | null =
    skyfallMetod === "2d" && forlust.infiltrationAktiv
      ? {
          jordart: forlust.jordart,
          initial_mm: forlust.initial_mm ?? 2,
          hog_markfukt: forlust.hog_markfukt,
          tjale: forlust.tjale,
        }
      : null;
  return {
    avtappning_mm_h: avtappning,
    forlust_profil: "eget",
    infiltration: inf,
  };
}

function normaliseraJordart(v: unknown): JordartId {
  return v === "sand" ||
    v === "silt" ||
    v === "lera" ||
    v === "berg" ||
    v === "fyllning" ||
    v === "torv"
    ? v
    : "moran";
}

/** Återskapar ett `ForlustVal` ur serverns klara körning (`KorningPost`). */
export function forlustValFranServer(
  k: Pick<KorningPost, "forlust_profil" | "infiltration" | "avtappning_mm_h">,
): ForlustVal {
  const inf = k.infiltration && typeof k.infiltration === "object" ? k.infiltration : null;
  const harAvt =
    typeof k.avtappning_mm_h === "number" &&
    Number.isFinite(k.avtappning_mm_h) &&
    k.avtappning_mm_h > 0;
  const profil: ForlustProfilId =
    k.forlust_profil === "p110_schablon" ||
    k.forlust_profil === "smhi_lik" ||
    k.forlust_profil === "eget" ||
    k.forlust_profil === "konservativ"
      ? k.forlust_profil
      : harAvt || inf !== null
        ? "eget"
        : "konservativ";
  return {
    profil,
    infiltrationAktiv: Boolean(inf),
    jordart: normaliseraJordart(inf?.jordart),
    initial_mm:
      typeof inf?.initial_mm === "number" && Number.isFinite(inf.initial_mm)
        ? inf.initial_mm
        : STANDARD_FORLUSTVAL.initial_mm,
    hog_markfukt: inf?.hog_markfukt === true,
    tjale: inf?.tjale === true,
  };
}

/** Deterministisk signatur för valt regn, skyfallsmetod, beräkningstyp, regntyp, avtappning och förlustprofil. */
export function regnSignatur(
  val: RegnVal,
  avtappning: number | null,
  skyfallMetod: SkyfallMetod = "graf",
  forlust?: ForlustVal,
): string {
  const harProfil = forlust !== undefined;
  const f = forlust ?? STANDARD_FORLUSTVAL;
  const arForvalProfil = f.profil === "p110_schablon" || f.profil === "smhi_lik";
  const harEgenInf = f.profil === "eget" && skyfallMetod === "2d" && f.infiltrationAktiv;
  // Explicit `konservativ` ger alltid 0 mm/h (`null`) oavsett kvarvarande värde i avtappning;
  // utelämnad `forlust` behåller bakåtkompatibel avtappning för äldre anrop.
  const effAvt =
    arForvalProfil || (harProfil && f.profil === "konservativ") ? null : (avtappning ?? null);
  const forlustExtra = arForvalProfil
    ? { forlustProfil: f.profil }
    : harEgenInf
      ? {
          forlustProfil: "eget",
          infiltration: {
            jordart: f.jordart,
            initial_mm: f.initial_mm ?? 2,
            hog_markfukt: f.hog_markfukt,
            tjale: f.tjale,
          },
        }
      : {};
  if (skyfallMetod === "2d") {
    const regn = tillRegnParam(val, "2d");
    return JSON.stringify({
      skyfallMetod: "2d",
      regn,
      regntyp: regn ? effektivRegntyp(val) : null,
      avtappning: effAvt,
      ...forlustExtra,
    });
  }
  return JSON.stringify({
    skyfallMetod: "graf",
    regn: tillRegnParam(val, "graf"),
    berakningstyp: val.berakningstyp,
    regntyp: effektivRegntyp(val),
    avtappning: effAvt,
    ...forlustExtra,
  });
}

/**
 * Återskapar ett `RegnVal` ur serverns faktiska körningsparametrar (`KorningPost.regn`, B5).
 * Returnerar `null` om inga strukturerade regnparametrar finns på körningen.
 */
export function regnValFranServer(info: KorningRegnInfo | null | undefined): RegnVal | null {
  if (!info || typeof info !== "object") return null;
  const berakningstyp: Berakningstyp = info.berakningstyp === "dynamisk" ? "dynamisk" : "statisk";
  const harAterkomst = typeof info.aterkomsttid_ar === "number" && Number.isFinite(info.aterkomsttid_ar);
  const harMm = typeof info.regn_mm === "number" && Number.isFinite(info.regn_mm);
  if (info.ar_standard) {
    const regntyp: RegnTyp =
      berakningstyp === "dynamisk"
        ? info.regntyp === "block"
          ? "block"
          : "cds"
        : STANDARD_REGNVAL.regntyp;
    return {
      ...STANDARD_REGNVAL,
      forval: "standard",
      berakningstyp,
      regntyp,
    };
  }
  if (harAterkomst) {
    const ar = info.aterkomsttid_ar as number;
    const varMin =
      typeof info.varaktighet_min === "number" && Number.isFinite(info.varaktighet_min)
        ? info.varaktighet_min
        : 60;
    const kf =
      typeof info.klimatfaktor === "number" && Number.isFinite(info.klimatfaktor)
        ? info.klimatfaktor
        : 1.0;
    const regntyp: RegnTyp = info.regntyp === "block" ? "block" : "cds";
    return {
      ...STANDARD_REGNVAL,
      forval: "eget",
      egetLage: "idf",
      aterkomsttid_ar: ar,
      varaktighet_min: varMin,
      klimatfaktor: kf,
      berakningstyp,
      regntyp,
    };
  }
  if (harMm) {
    return {
      ...STANDARD_REGNVAL,
      forval: "eget",
      egetLage: "mm",
      regn_mm: info.regn_mm as number,
      berakningstyp,
      regntyp: "block",
    };
  }
  return null;
}

/**
 * Beräknar exakt regn+avtappningssignatur ur serverns klara körningar (aldrig ur klientens
 * `sessionStorage`), så att ändrat regn före F5 alltid flaggas som utdaterat (B5).
 */
export function regnSignaturFranKorningar(
  korningar: readonly KorningPost[] | undefined,
): string | null {
  if (!Array.isArray(korningar)) return null;
  for (const k of korningar) {
    if (k?.status?.status !== "klar") continue;
    const val = regnValFranServer(k.regn);
    if (!val) continue;
    const avt =
      typeof k.avtappning_mm_h === "number" && Number.isFinite(k.avtappning_mm_h)
        ? k.avtappning_mm_h
        : null;
    const metod: SkyfallMetod = k.skyfall_metod === "2d" || k.regn?.skyfall_metod === "2d" ? "2d" : "graf";
    const forlust = forlustValFranServer(k);
    return regnSignatur(val, avt, metod, forlust);
  }
  return null;
}

/**
 * Enkel, 1-radig etikett över exakt vilket regn kartan visar (ur körningens `antaganden.regn[0]`
 * eller `info.regn_forval`). Inga tal räknas fram i klienten.
 */
export function regnEtikett(r: RegnPost | RegnForval | null | undefined): string | null {
  if (!r) return null;
  const harAr = typeof r.aterkomsttid_ar === "number" && Number.isFinite(r.aterkomsttid_ar);
  const harVar = typeof r.varaktighet_min === "number" && Number.isFinite(r.varaktighet_min);
  const harKf = typeof r.klimatfaktor === "number" && Number.isFinite(r.klimatfaktor);
  const harMm = typeof r.regn_mm === "number" && Number.isFinite(r.regn_mm);
  if (!harAr && !harKf) {
    if (harMm) {
      const bas = `Regn ${formateraHogst(r.regn_mm as number, 1)} mm`;
      return harVar ? `${bas} · ${formateraHogst(r.varaktighet_min as number, 0)} min` : bas;
    }
    if (harVar) return `${formateraHogst(r.varaktighet_min as number, 0)} min`;
    const kalla = ("rapport" in r ? r.rapport : null) || r.kalla;
    return kalla ? String(kalla) : null;
  }
  const delar: string[] = [];
  if (harAr) delar.push(`${formateraHogst(r.aterkomsttid_ar as number, 0)}-årsregn`);
  if (harVar) delar.push(`${formateraHogst(r.varaktighet_min as number, 0)} min`);
  if (harKf) delar.push(`kf ${formateraHogst(r.klimatfaktor as number, 2)}`);
  const grund = delar.join(" · ");
  return harMm ? `${grund} = ${formateraHogst(r.regn_mm as number, 1)} mm` : grund;
}

/** Kort 1-radig sammanfattning av den valda regn- och förlustinställningen (inför körning). */
export function valdRegnText(
  val: RegnVal,
  forval: RegnForval | null | undefined,
  avtappning: number | null,
  skyfallMetod: SkyfallMetod = "graf",
  forlust?: ForlustVal,
): string {
  let bas: string;
  if (val.forval === "standard") {
    const f = regnEtikett(forval);
    bas = f ? `Standard (${f})` : "Standard (projektets förval)";
  } else {
    bas = regnEtikett(tillRegnParam(val, skyfallMetod)) ?? "Eget regn";
  }
  const metodDel =
    skyfallMetod === "2d"
      ? " · 2D lokal tröghet"
      : val.berakningstyp === "dynamisk"
        ? ` · dynamisk (${effektivRegntyp(val) === "cds" ? "CDS" : "block"})`
        : "";
  const harProfil = forlust !== undefined;
  const f = forlust ?? STANDARD_FORLUSTVAL;
  let forlustDel = "";
  if (f.profil === "p110_schablon") {
    forlustDel = " · P110 schablon";
  } else if (f.profil === "smhi_lik") {
    forlustDel = " · SMHI-lik";
  } else if (harProfil && f.profil === "konservativ") {
    forlustDel = "";
  } else {
    const avt = avtappning !== null && avtappning > 0 ? ` · avtappning ${formatera(avtappning, 1)} mm/h` : "";
    const inf =
      f.profil === "eget" && skyfallMetod === "2d" && f.infiltrationAktiv
        ? ` · infiltration (${JORDARTER.find((j) => j.id === f.jordart)?.namn ?? f.jordart})`
        : "";
    forlustDel = `${avt}${inf}`;
  }
  return `${bas}${metodDel}${forlustDel}`;
}

/** Ren HTML för regnväljaren, metodnotis och källangivna förlustförval i sidopanelen. */
export function regnValHtml(
  val: RegnVal,
  forval: RegnForval | null | undefined,
  avtappning: number | null,
  fel: string | null,
  avtappningFel: boolean,
  skyfallMetod: SkyfallMetod = "graf",
  forlust?: ForlustVal,
  forlustFel: string | null = null,
): string {
  const effForlust = forlust ?? STANDARD_FORLUSTVAL;
  const knappar = REGN_SNABBVAL.map(
    (s) =>
      `<button type="button" data-regn-forval="${s.id}" aria-pressed="${val.forval === s.id}" title="${esc(s.beskrivning)}">${esc(s.namn)}</button>`,
  ).join("");
  const numStr = (n: number | null, dec = 2): string => (n === null || !Number.isFinite(n) ? "" : formateraHogst(n, dec));
  const direktMm = arDirektMm(val);
  const rtyp = effektivRegntyp(val);
  const metodDel = `<div class="flode-segment liten ar-regn-typ" role="group" aria-label="Beräkningsmetod för skyfall">
      <button type="button" data-skyfall-metod="graf" aria-pressed="${skyfallMetod === "graf"}">Graf (snabb)</button>
      <button type="button" data-skyfall-metod="2d" aria-pressed="${skyfallMetod === "2d"}">2D lokal tröghet (fördjupad)</button>
    </div>${
      skyfallMetod === "2d"
        ? `<p class="flode-liten flode-dampad ar-regn-notis">2D lokal tröghet tar längre tid än sänkgrafen och inkluderar hastighet, fara (h·v) och 1D-rännsten (skiss).</p>`
        : `<p class="flode-liten flode-dampad ar-regn-notis">Statisk sänkgraf visar stående vatten i sänkor och tunna rinnlinjer — välj 2D för strömmande bredd, hastighet och fara.</p>`
    }`;
  const regntypDel = `<div class="flode-segment liten ar-regn-typ" role="group" aria-label="Regntyp">
            <button type="button" data-regn-regntyp="cds" aria-pressed="${rtyp === "cds"}"${direktMm ? ' disabled title="CDS-regn kräver återkomsttid"' : ""}>CDS-regn (topp)</button>
            <button type="button" data-regn-regntyp="block" aria-pressed="${rtyp === "block"}">Blockregn (jämnt)</button>
          </div>${
            direktMm
              ? `<p class="flode-liten flode-dampad ar-regn-notis">CDS-regn kräver återkomsttid; blockregn används för direkt regnmängd (mm).</p>`
              : ""
          }`;
  const dynamikDel =
    skyfallMetod === "2d"
      ? val.forval !== "standard"
        ? regntypDel
        : ""
      : `<div class="flode-segment liten ar-regn-typ" role="group" aria-label="Beräkningstyp">
      <button type="button" data-regn-berakningstyp="statisk" aria-pressed="${val.berakningstyp === "statisk"}">Maxdjup (statisk)</button>
      <button type="button" data-regn-berakningstyp="dynamisk" aria-pressed="${val.berakningstyp === "dynamisk"}">Flöde i tid (dynamisk)</button>
    </div>${val.berakningstyp === "dynamisk" ? regntypDel : ""}`;
  const avtInputHtml = `<div class="flode-falt"><label for="ar-regn-avt">Avtappning till ledningsnät (mm/h, valfritt)</label>
            <input id="ar-regn-avt" type="text" inputmode="decimal" data-regn-falt="avtappning" value="${avtappning === null ? "" : esc(formateraHogst(avtappning, 1))}" placeholder="0 (ledningsnät fullt)" autocomplete="off" /></div>`;
  const egetDel =
    val.forval === "eget"
      ? `<div class="ar-regn-eget">
          <div class="flode-segment liten" role="group" aria-label="Inmatningssätt">
            <button type="button" data-regn-eget="idf" aria-pressed="${val.egetLage === "idf"}">Återkomsttid (IDF)</button>
            <button type="button" data-regn-eget="mm" aria-pressed="${val.egetLage === "mm"}">Direkt (mm)</button>
          </div>
          ${
            val.egetLage === "mm"
              ? `<div class="flode-falt"><label for="ar-regn-mm">Regnmängd (mm)</label>
                  <input id="ar-regn-mm" type="text" inputmode="decimal" data-regn-falt="regn_mm" value="${esc(numStr(val.regn_mm, 1))}" placeholder="t.ex. 100" autocomplete="off" /></div>`
              : `<div class="ar-regn-grid">
                  <div class="flode-falt"><label for="ar-regn-ar">Återkomsttid (år)</label>
                    <input id="ar-regn-ar" type="text" inputmode="decimal" data-regn-falt="aterkomsttid_ar" value="${esc(numStr(val.aterkomsttid_ar, 0))}" placeholder="100" autocomplete="off" /></div>
                  <div class="flode-falt"><label for="ar-regn-min">Varaktighet (min)</label>
                    <input id="ar-regn-min" type="text" inputmode="decimal" data-regn-falt="varaktighet_min" value="${esc(numStr(val.varaktighet_min, 0))}" placeholder="60" autocomplete="off" /></div>
                  <div class="flode-falt"><label for="ar-regn-kf">Klimatfaktor</label>
                    <input id="ar-regn-kf" type="text" inputmode="decimal" data-regn-falt="klimatfaktor" value="${esc(numStr(val.klimatfaktor, 2))}" placeholder="1,25" autocomplete="off" /></div>
                </div>`
          }
        </div>`
      : "";

  const forlustMeta = FORLUST_PROFILER.find((p) => p.id === effForlust.profil) ?? FORLUST_PROFILER[0]!;
  const forlustKnappar = FORLUST_PROFILER.map(
    (p) =>
      `<button type="button" data-forlust-profil="${p.id}" aria-pressed="${effForlust.profil === p.id}" title="${esc(p.kalla)}">${esc(p.namn)}</button>`,
  ).join("");
  const infDel =
    skyfallMetod === "2d"
      ? `<label class="flode-kryss ar-forlust-inf-kryss">
            <input type="checkbox" data-forlust-kryss="infiltrationAktiv"${effForlust.infiltrationAktiv ? " checked" : ""} />
            <span>Markinfiltration per K1-markslag (Green–Ampt)</span>
          </label>${
            effForlust.infiltrationAktiv
              ? `<div class="ar-forlust-inf-grid">
                  <div class="flode-falt"><label for="ar-forlust-jordart">Jordart</label>
                    <select id="ar-forlust-jordart" data-forlust-falt="jordart">${JORDARTER.map((j) => `<option value="${j.id}"${effForlust.jordart === j.id ? " selected" : ""}>${esc(j.namn)}</option>`).join("")}</select></div>
                  <div class="flode-falt"><label for="ar-forlust-init">Initial förlust (mm)</label>
                    <input id="ar-forlust-init" type="text" inputmode="decimal" data-forlust-falt="initial_mm" value="${esc(numStr(effForlust.initial_mm, 1))}" placeholder="2" autocomplete="off" /></div>
                </div>`
              : ""
          }`
      : `<p class="flode-liten flode-dampad ar-regn-notis">Markinfiltration per K1-markslag tillämpas i 2D lokal tröghet; i sänkgrafen används ledningsavtappning (mm/h).</p>`;
  const forlustEgetDel =
    effForlust.profil === "eget"
      ? `<div class="ar-forlust-eget">${avtInputHtml}${infDel}</div>`
      : "";
  const forlustDel = `<div class="ar-forlust" aria-label="Avrinning och förluster">
      <span class="ar-sektion-rubrik ar-forlust-rubrik">Ledningsavdrag &amp; infiltration</span>
      <div class="flode-chips liten ar-forlust-chips" role="group" aria-label="Förlustförval för skyfall">${forlustKnappar}</div>
      <p class="flode-liten flode-dampad ar-forlust-kalla">${esc(forlustMeta.kalla)}</p>
      ${forlustEgetDel}
    </div>`;

  const felHtml = fel
    ? `<p class="flode-fel flode-liten" role="alert">${esc(fel)}</p>`
    : avtappningFel && effForlust.profil === "eget"
      ? `<p class="flode-fel flode-liten" role="alert">Avtappningen måste vara minst 0 mm/h.</p>`
      : forlustFel
        ? `<p class="flode-fel flode-liten" role="alert">${esc(forlustFel)}</p>`
        : "";
  return `<section class="ar-regn" aria-label="Regn">
    <div class="ar-sektion-rad">
      <span class="ar-sektion-rubrik">Regn</span>
      <span class="ar-regn-sammanfattning flode-liten flode-dampad">${esc(valdRegnText(val, forval, avtappning, skyfallMetod, forlust))}</span>
    </div>
    <div class="flode-chips liten ar-regn-chips" role="group" aria-label="Snabbval för regn">${knappar}</div>
    ${metodDel}
    ${dynamikDel}
    ${egetDel}
    ${forlustDel}
    ${felHtml}
  </section>`;
}

/** Läser sparat RegnVal från okänd JSON (t.ex. sessionStorage) med säkra förval. */
export function lasRegnVal(ra: unknown): RegnVal {
  if (!ra || typeof ra !== "object") return { ...STANDARD_REGNVAL };
  const o = ra as Record<string, unknown>;
  const forval = o.forval === "10ar" || o.forval === "100ar" || o.forval === "extrem" || o.forval === "eget" ? o.forval : "standard";
  const egetLage: EgetRegnLage = o.egetLage === "mm" ? "mm" : "idf";
  const berakningstyp: Berakningstyp = o.berakningstyp === "dynamisk" ? "dynamisk" : "statisk";
  const regntyp: RegnTyp = o.regntyp === "block" ? "block" : "cds";
  const num = (v: unknown, def: number | null): number | null => (typeof v === "number" && Number.isFinite(v) ? v : def);
  return {
    forval,
    egetLage,
    aterkomsttid_ar: num(o.aterkomsttid_ar, STANDARD_REGNVAL.aterkomsttid_ar),
    varaktighet_min: num(o.varaktighet_min, STANDARD_REGNVAL.varaktighet_min),
    klimatfaktor: num(o.klimatfaktor, STANDARD_REGNVAL.klimatfaktor),
    regn_mm: num(o.regn_mm, STANDARD_REGNVAL.regn_mm),
    berakningstyp,
    regntyp,
  };
}

/** Läser sparat ForlustVal från okänd JSON (t.ex. sessionStorage) med säkra förval. */
export function lasForlustVal(ra: unknown): ForlustVal {
  if (!ra || typeof ra !== "object") return { ...STANDARD_FORLUSTVAL };
  const o = ra as Record<string, unknown>;
  const profil: ForlustProfilId =
    o.profil === "p110_schablon" || o.profil === "smhi_lik" || o.profil === "eget"
      ? o.profil
      : "konservativ";
  const initial_mm =
    typeof o.initial_mm === "number" && Number.isFinite(o.initial_mm) && o.initial_mm >= 0 && o.initial_mm <= 100
      ? o.initial_mm
      : STANDARD_FORLUSTVAL.initial_mm;
  return {
    profil,
    infiltrationAktiv: o.infiltrationAktiv === true,
    jordart: normaliseraJordart(o.jordart),
    initial_mm,
    hog_markfukt: o.hog_markfukt === true,
    tjale: o.tjale === true,
  };
}
