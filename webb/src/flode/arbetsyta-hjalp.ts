/*
 * Rena hjälpfunktioner, typer, konstanter och renderare för Steg 2 · Karta & analys (arbetsyta).
 * Inga direkta webbläsar-/WebGL-beroenden: fullt importbar direkt i Node 24.
 */
import type { AvlasningSvar, LagerPost, ResultatSvar } from "../fragor-typer.ts";
import type { ProjektInfo, Utbredning } from "../karta/kartapi.ts";
import type { RasterLager } from "../karta/kartmotor.ts";
import { tolkaLangdOchBaring, tolkaSwerefKoordinat } from "../karta/linjeverktyg.ts";
import { OSM_ID } from "../karta/osm.ts";
import type { PlanDok } from "../karta/plandok.ts";
import { nyttLager, type Roll, type RollInfo } from "../karta/ritlager.ts";
import type { Meddelande, Ritverktyg } from "../karta/ritverktyg.ts";
import { lasKartan, type ArbetsLage, type Lage } from "../kartforklaring.ts";
import { esc } from "../sidor.ts";
import { swerefTillWgs84, wgs84TillSweref } from "../sweref.ts";
import { formatera, talFormat } from "../tal.ts";
import type { ProjektVy } from "../types.ts";
import {
  OSAKER_DATA_KLASS2_FARG,
  hittaOsakerDataLager,
  osakerDataAvlasningText,
  osakerDataTeckenHtml,
  type AvlasningVardeMedOsaker,
  type VektorSlag,
} from "./analyslager.ts";
import type {
  EkologiFaltchecklistaRad,
  EkologiFaltlagerOversikt,
  EkologiSkrivbordSammanfattning,
} from "./ekologi_skrivbord.ts";
import type { PlatsensSmhiUtciForval } from "./gyf-utci.ts";
import { LUFT_AMNE, type ProjektVaderLuftData } from "./luftflik.ts";
import { formateraDjupCm } from "./matverktyg.ts";
import { nyckeltal, type Amne, type EkologiSvar, type Marksiffror, type Underlag } from "./nyckeltal.ts";
import { talListaHtml, type CadInmatningsLage } from "./panelhtml.ts";
import { BYGGNADER_ID, HOJDKURVOR_ID } from "./rasterlager.ts";
import { kanStartaKorning } from "./tillstand.ts";

export interface MarkSvar {
  lager_id: string;
  troskel: number;
  siffror: Marksiffror | null;
}

export interface EkologiLagerRef {
  lager_id?: string;
  png?: string;
  utbredning?: Utbredning;
}

export type EkologiMedLager = EkologiSvar & {
  lager?: {
    stromtathet_fore?: EkologiLagerRef | null;
    stromtathet_efter?: EkologiLagerRef | null;
    stromtathet_skillnad?: EkologiLagerRef | null;
    kansighet_fore?: EkologiLagerRef | null;
    kansighet_efter?: EkologiLagerRef | null;
    kansighet_skillnad?: EkologiLagerRef | null;
  };
};

export interface ProjektVaderLuftApiSvar extends ProjektVaderLuftData {
  lager_sha256?: string | null;
  station?: {
    id?: string | null;
    namn?: string | null;
    avstand_km?: number | null;
    ar?: number | null;
  } | null;
  utci_forval?: {
    platsens_smhi_p95?: PlatsensSmhiUtciForval | null;
    platsens_smhi_p99?: PlatsensSmhiUtciForval | null;
  } | null;
}

export interface EkologiFaltlagerApiPost extends EkologiFaltlagerOversikt {
  geojson?: GeoJSON.FeatureCollection | null;
}

export interface ProjektEkologiSkrivbordApiSvar {
  projekt_id: string;
  har_skrivbord: boolean;
  sammanfattning: EkologiSkrivbordSammanfattning;
  skyddade_omraden?: GeoJSON.FeatureCollection | null;
  skogliga_varden?: GeoJSON.FeatureCollection | null;
  publika_fynd?: GeoJSON.FeatureCollection | null;
  vmi?: GeoJSON.FeatureCollection | null;
  faltchecklista?: EkologiFaltchecklistaRad[];
  faltlager?: EkologiFaltlagerApiPost | null;
}

export function bytesTillBase64(bytes: Uint8Array): string {
  const delar: string[] = [];
  const steg = 0x8000;
  for (let i = 0; i < bytes.length; i += steg) {
    delar.push(String.fromCharCode(...bytes.subarray(i, i + steg)));
  }
  return btoa(delar.join(""));
}

export async function sha256HexAvText(text: string): Promise<string | null> {
  try {
    if (typeof crypto === "undefined" || !crypto.subtle) return null;
    const buf = new TextEncoder().encode(text);
    const dig = await crypto.subtle.digest("SHA-256", buf);
    return Array.from(new Uint8Array(dig))
      .map((b) => b.toString(16).padStart(2, "0"))
      .join("");
  } catch {
    return null;
  }
}

export type Kalla = "ritat" | "projekt" | "lage";
export type PlaneringsDoman = Amne | typeof LUFT_AMNE | "mikroklimat" | "buller";
export type ResultatAmne = PlaneringsDoman;
export type HuvudVerktyg = "valj" | "hus" | "mark" | "mur" | "oppning" | "friyta";
export type FriYtaRoll = "hardgjort" | "vegetation" | "vatten";

export const TAL0 = talFormat(0);
export const TAL1 = talFormat(1);
export const TAL2 = talFormat(2);
export const AMNEN_ORDNING: readonly PlaneringsDoman[] = [
  "vatten",
  "dagsljus",
  "mikroklimat",
  "ekologi",
  "luft",
  "buller",
];
export const AMNESNAMN: Record<PlaneringsDoman, string> = {
  vatten: "Skyfall",
  dagsljus: "Sol & Dagsljus",
  mikroklimat: "Mikroklimat",
  ekologi: "Ekologi & GYF",
  luft: "Vind & Luft",
  buller: "Buller",
};
/** Korta flik-namn för smala skärmar (flikarna ligger i en rad). Det fullständiga namnet läses upp. */
export const AMNESNAMN_KORT: Record<PlaneringsDoman, string> = {
  vatten: "Skyfall",
  dagsljus: "Sol",
  mikroklimat: "Klimat",
  ekologi: "Ekologi",
  luft: "Luft",
  buller: "Buller",
};

export const KOR_AMNESNAMN: Record<PlaneringsDoman, string> = {
  vatten: "skyfall",
  dagsljus: "dagsljus",
  mikroklimat: "mikroklimat",
  ekologi: "ekologi",
  luft: "luft",
  buller: "buller",
};
export const EKOLOGI_UTAN_NMD_TEXT =
  "Geografin saknar NMD-underlag för konnektivitet — du kan ändå beräkna Grönytefaktor (GYF) här, eller mappa om geografin med NMD.";
export const RASTER_OPACITET_MIN = 0.2;
export const RASTER_OPACITET_MAX = 1.0;
export const RASTER_OPACITET_FORVAL = 0.85;

/** Klämmer opacitet för aktivt analysraster till [0,20; 1,00]. */
export function klammaRasterOpacitet(v: number): number {
  if (!Number.isFinite(v)) return RASTER_OPACITET_FORVAL;
  return Math.min(RASTER_OPACITET_MAX, Math.max(RASTER_OPACITET_MIN, v));
}

export const MARK_SNABB_M = [-1.0, -0.5, -0.2, 0.2, 0.5, 1.0] as const;

/** Knapp-id för "Visa osäkerhet" (måste matcha `osakerhetHtml` i `panelhtml.ts`, W-B4). */
export const OSAKERHET_KNAPP_ID = "rs-osakerhet";

/** Mappar ett analys-id (`"vatten.skyfall"`, `"dagsljus.sol"`, …) eller mallnamn till arbetsytans ämne. */
export function amneForAnalysId(analysId: string, mall?: string | null): ResultatAmne | null {
  const m = (mall ?? (analysId.includes(".") ? analysId.slice(0, analysId.indexOf(".")) : analysId)).trim().toLowerCase();
  if (m === "vatten" || m === "skyfall") return "vatten";
  if (m === "dagsljus" || m === "sol") return "dagsljus";
  if (m === "ekologi") return "ekologi";
  if (m === "luft") return "luft";
  return null;
}

/** Sant när projektet har NMD-underlag eller körbar ekologimall (inkl. demokvarteret). */
export function harEkologiUnderlag(
  info: Pick<ProjektInfo, "id" | "har_nmd" | "analyser"> | null | undefined,
): boolean {
  if (!info) return false;
  if (info.har_nmd === true) return true;
  if (info.id === "demokvarteret") return true;
  return Array.isArray(info.analyser) && info.analyser.some((a) => amneForAnalysId(a.id, a.mall) === "ekologi");
}

/** Projektets förvalda körbara analyser (alla ämnen), med fallback till samtliga om inget är markerat `forval`. */
export function forvaldaAnalyserForInfo(info: Pick<ProjektInfo, "analyser"> | null | undefined): string[] {
  if (!info || !Array.isArray(info.analyser)) return [];
  const alla = info.analyser.filter((x) => x.forval).map((x) => x.id);
  return alla.length > 0 ? alla : info.analyser.map((x) => x.id);
}

/** Distinkta ämnen som har minst en körbar analys i projektets `info.analyser`. */
export function korbaraAmnenI(info: Pick<ProjektInfo, "analyser"> | null | undefined): ResultatAmne[] {
  if (!info || !Array.isArray(info.analyser)) return [];
  const hittade = new Set<ResultatAmne>();
  for (const a of info.analyser) {
    const am = amneForAnalysId(a.id, a.mall);
    if (am) hittade.add(am);
  }
  return AMNEN_ORDNING.filter((x) => hittade.has(x));
}

/**
 * Väljer körbara K20-analyser enbart för aktivt ämne (`"vatten"` → skyfall, `"dagsljus"` → dagsljus/sol,
 * `"ekologi"` → ekologi, `"luft"` → luft). Faller ALDRIG tyst tillbaka på Skyfall eller andra domäner
 * när domänen saknar egen körbar mall — returnerar då tom lista `[]`.
 */
export function analyserForAktivtAmne(
  info: Pick<ProjektInfo, "analyser"> | null | undefined,
  amne: ResultatAmne,
): string[] {
  if (!info || !Array.isArray(info.analyser) || info.analyser.length === 0) return [];
  const matchande = info.analyser.filter((a) => amneForAnalysId(a.id, a.mall) === amne);
  if (matchande.length === 0) return [];
  const forvalda = matchande.filter((a) => a.forval).map((a) => a.id);
  return forvalda.length > 0 ? forvalda : matchande.map((a) => a.id);
}

export interface DomanStatusIndata {
  aktivDoman: PlaneringsDoman;
  pagarK20: boolean;
  harVyer: ReadonlySet<string>;
  harNmd: boolean;
  ekologiHarSvar: boolean;
  gyfLaddar: boolean;
  gyfHarSvar: boolean;
  vsLaddar: boolean;
  vsHarSvar: boolean;
  bullerLaddar: boolean;
  bullerHarSvar: boolean;
}

export interface DomanStatusUt {
  kod: "klar" | "kor" | "skiss";
  etikett: string;
  prickKlass: "klar" | "kor" | "skiss" | "skiss-klar" | "redo";
  titel: string;
}

/** Ärlig statusprick och synlig textetikett (`Klar` / `Kör` / `Skiss`) för varje planeringsdomän i vänsterpanelen. */
export function domanStatus(doman: PlaneringsDoman, d: DomanStatusIndata): DomanStatusUt {
  if (doman === "vatten") {
    if (d.pagarK20 && d.aktivDoman === "vatten") {
      return { kod: "kor", etikett: "Kör", prickKlass: "kor", titel: "Skyfallsberäkning pågår" };
    }
    if (d.harVyer.has("vatten")) {
      return { kod: "klar", etikett: "Klar", prickKlass: "klar", titel: "Skyfallsresultat beräknat" };
    }
    return { kod: "kor", etikett: "Kör", prickKlass: "redo", titel: "Ej beräknad ännu — välj Skyfall för att köra" };
  }
  if (doman === "dagsljus") {
    if (d.pagarK20 && d.aktivDoman === "dagsljus") {
      return { kod: "kor", etikett: "Kör", prickKlass: "kor", titel: "Dagsljusberäkning pågår" };
    }
    if (d.harVyer.has("dagsljus")) {
      return { kod: "klar", etikett: "Klar", prickKlass: "klar", titel: "Sol- och dagsljusresultat beräknat" };
    }
    return { kod: "kor", etikett: "Kör", prickKlass: "redo", titel: "Ej beräknad ännu — välj Sol & Dagsljus för att köra" };
  }
  if (doman === "mikroklimat") {
    if (d.vsLaddar) {
      return { kod: "kor", etikett: "Kör", prickKlass: "kor", titel: "Beräknar UTCI och T_mrt …" };
    }
    if (d.vsHarSvar) {
      return { kod: "klar", etikett: "Klar", prickKlass: "klar", titel: "Värmestress (UTCI / T_mrt) beräknad · metodstatus: skiss" };
    }
    return { kod: "skiss", etikett: "Skiss", prickKlass: "skiss", titel: "Mikroklimat (UTCI & T_mrt) · metodstatus: skiss" };
  }
  if (doman === "ekologi") {
    if (d.gyfLaddar || (d.pagarK20 && d.aktivDoman === "ekologi")) {
      return { kod: "kor", etikett: "Kör", prickKlass: "kor", titel: "Beräknar ekologi / GYF …" };
    }
    if (d.harVyer.has("ekologi") || d.ekologiHarSvar || d.gyfHarSvar) {
      return { kod: "klar", etikett: "Klar", prickKlass: "klar", titel: "Ekologi / GYF tillgänglig (skiss)" };
    }
    return {
      kod: "skiss",
      etikett: "Skiss",
      prickKlass: "skiss",
      titel: d.harNmd
        ? "Ekologisk konnektivitet (NMD) och Svensk GYF (skiss)"
        : "Saknar NMD-underlag för konnektivitet — Svensk GYF (skiss) tillgänglig",
    };
  }
  if (doman === "luft") {
    if (d.pagarK20 && d.aktivDoman === "luft") {
      return { kod: "kor", etikett: "Kör", prickKlass: "kor", titel: "Luftberäkning pågår" };
    }
    if (d.harVyer.has("luft")) {
      return { kod: "klar", etikett: "Klar", prickKlass: "klar", titel: "Vind- och luftresultat beräknat (skiss)" };
    }
    return {
      kod: "skiss",
      etikett: "Skiss",
      prickKlass: "skiss",
      titel: "Inga luftkörningar ännu — kräver väder- och trafikunderlag",
    };
  }
  // Buller är alltid SKISS (ej Nord2000-konform, formell bullerrapport spärrad).
  if (d.bullerLaddar) {
    return { kod: "kor", etikett: "Kör", prickKlass: "kor", titel: "Beräknar bullerskiss …" };
  }
  return {
    kod: "skiss",
    etikett: "Skiss",
    prickKlass: d.bullerHarSvar ? "skiss-klar" : "skiss",
    titel: "SKISS — ej Nord2000-konform (formell bullerrapport spärrad)",
  };
}

export interface SkiktPanelIndata {
  aktivDoman: PlaneringsDoman;
  statusIndata: DomanStatusIndata;
  hopfalld: boolean;
  basSynlig: {
    osm: boolean;
    hojdkurvor: boolean;
    byggnader: boolean;
  };
  tillgangligaVektorer: readonly VektorSlag[];
  aktivaVektorer: ReadonlySet<VektorSlag>;
  rasterOpacitet: number;
}

/** Renderar domänflikarna (alla 6 alltid synliga, vertical tablist) för `#ar-skikt-panel`. */
export function skiktDomanerHtml(aktivDoman: PlaneringsDoman, statusIndata: DomanStatusIndata): string {
  return AMNEN_ORDNING.map((id) => {
    const aktiv = id === aktivDoman;
    const st = domanStatus(id, statusIndata);
    return `<button type="button" role="tab" class="ar-skikt-doman" data-amne="${id}" aria-selected="${aktiv}" tabindex="${aktiv ? 0 : -1}" title="${esc(st.titel)}">
      <span class="ar-skikt-doman-namn"><span class="ar-skikt-prick ${st.prickKlass}" aria-hidden="true"></span><span class="ar-skikt-doman-lang">${esc(AMNESNAMN[id])}</span><span class="ar-skikt-doman-kort" aria-hidden="true">${esc(AMNESNAMN_KORT[id])}</span></span>
      <span class="ar-skikt-status ${st.prickKlass}">${esc(st.etikett)}</span>
    </button>`;
  }).join("");
}

/** Renderar snabbkryssrutorna för kartlager (OSM, Höjdkurvor, Byggnader + ev. Flödesvägar & Sänkor). */
export function skiktLagerHtml(indata: Pick<SkiktPanelIndata, "basSynlig" | "tillgangligaVektorer" | "aktivaVektorer">): string {
  const rader = [
    `<label class="ar-skikt-kryss"><input type="checkbox" data-skikt-bas="${OSM_ID}"${indata.basSynlig.osm ? " checked" : ""} /><span>OpenStreetMap</span></label>`,
    `<label class="ar-skikt-kryss"><input type="checkbox" data-skikt-bas="${HOJDKURVOR_ID}"${indata.basSynlig.hojdkurvor ? " checked" : ""} /><span>Höjdkurvor</span></label>`,
    `<label class="ar-skikt-kryss"><input type="checkbox" data-skikt-bas="${BYGGNADER_ID}"${indata.basSynlig.byggnader ? " checked" : ""} /><span>Byggnader</span></label>`,
  ];
  if (indata.tillgangligaVektorer.includes("flodesvagar")) {
    rader.push(
      `<label class="ar-skikt-kryss"><input type="checkbox" data-skikt-vektor="flodesvagar"${indata.aktivaVektorer.has("flodesvagar") ? " checked" : ""} /><span>Flödesvägar</span></label>`,
    );
  }
  if (indata.tillgangligaVektorer.includes("sankor")) {
    rader.push(
      `<label class="ar-skikt-kryss"><input type="checkbox" data-skikt-vektor="sankor"${indata.aktivaVektorer.has("sankor") ? " checked" : ""} /><span>Sänkor</span></label>`,
    );
  }
  return `<span class="ar-skikt-rubrik">Kartlager</span><div class="ar-skikt-krysslista">${rader.join("")}</div>`;
}

/** Chevron för skiktpanelens fäll-knapp: pekar inåt när blocket är utfällt, utåt när det är infällt. */
export function skiktVaxlaIkon(hopfalld: boolean): string {
  const d = hopfalld ? "M5 2 L10 7 L5 12" : "M9 2 L4 7 L9 12";
  return `<svg aria-hidden="true" width="14" height="14" viewBox="0 0 14 14"><path d="${d}" fill="none" stroke="currentColor" stroke-width="2"/></svg>`;
}

/** Attribut för skiktpanelens fäll-knapp (`#ar-skikt-vaxla`) i båda lägena. */
export function skiktVaxlaEtikett(hopfalld: boolean, aktivDoman: PlaneringsDoman): string {
  return hopfalld ? `Fäll ut ${AMNESNAMN[aktivDoman]}` : "Fäll in skiktpanelen";
}

/**
 * Renderar komplett HTML för den vänsterställda skiktpanelen (`#ar-skikt-panel`): stående ämnesflikar
 * på vänsterkanten som alltid syns, och ett uppfällt block i det aktiva ämnets färg med kartlager och
 * opacitet. Infälld panel visar bara flikarna (grafisk riktlinje C5).
 */
export function skiktPanelHtml(indata: SkiktPanelIndata): string {
  const opPct = Math.round(klammaRasterOpacitet(indata.rasterOpacitet) * 100);
  const etikett = skiktVaxlaEtikett(indata.hopfalld, indata.aktivDoman);
  return `<div class="ar-skikt-flikar">
      <div role="tablist" aria-label="Planeringsdomäner" aria-orientation="vertical" class="ar-skikt-domaner" id="ar-flikar">${skiktDomanerHtml(indata.aktivDoman, indata.statusIndata)}</div>
      <button type="button" class="ar-skikt-vaxla" id="ar-skikt-vaxla" aria-expanded="${!indata.hopfalld}" aria-controls="ar-skikt-kropp" aria-label="${esc(etikett)}" title="${esc(etikett)}">${skiktVaxlaIkon(indata.hopfalld)}</button>
    </div>
    <div class="ar-skikt-kropp" id="ar-skikt-kropp"${indata.hopfalld ? " hidden" : ""} data-skikt-amne="${indata.aktivDoman}">
      <div class="ar-skikt-huvud" id="ar-skikt-huvud"><span class="ar-skikt-titel" id="ar-skikt-titel">${esc(AMNESNAMN[indata.aktivDoman])}</span></div>
      <div class="ar-skikt-lager" id="ar-skikt-lager">${skiktLagerHtml(indata)}</div>
      <div class="ar-skikt-opacitet-block">
        <label class="ar-skikt-opacitet" for="ar-raster-opacitet">
          <span class="ar-skikt-opacitet-rad"><span>Opacitet</span><output id="ar-raster-opacitet-ut">${opPct}\u202F%</output></span>
          <input type="range" id="ar-raster-opacitet" min="20" max="100" step="5" value="${opPct}" aria-label="Opacitet för aktivt analyslager" />
        </label>
      </div>
    </div>`;
}

/**
 * Ämnesmedveten startspärr: `regnFel` och `avtappningFel` blockerar bara när vatten/skyfall ingår
 * i `analyser`, och `solFel` blockerar bara när dagsljus/sol ingår i `analyser`.
 */
export function kanStartaKorningForAnalyser(
  analyser: readonly string[],
  regnFel: string | null,
  avtappningFel: boolean,
  solFel: string | null,
  forlustFel: string | null = null,
): boolean {
  if (analyser.length === 0) return false;
  const harVatten = analyser.some((id) => amneForAnalysId(id) === "vatten");
  const harSol = analyser.some((id) => amneForAnalysId(id) === "dagsljus");
  return kanStartaKorning(
    analyser,
    harVatten ? regnFel : null,
    harVatten ? avtappningFel : false,
    harSol ? solFel : null,
    harVatten ? forlustFel : null,
  );
}

/** Etiketter för primära körknappar (ämnesspecifika när projektet har > 1 körbart ämne) samt sekundär "alla ämnen"-knapp. */
export function korKnappEtiketterForAmne(
  info: Pick<ProjektInfo, "analyser"> | null | undefined,
  amne: ResultatAmne,
): {
  arFlerAmnen: boolean;
  nulage: string;
  raknaOmNulage: string;
  forslag: string;
  allaNulage: string;
  allaForslag: string;
} {
  const korbara = korbaraAmnenI(info);
  const harEgetAmne = Boolean(info?.analyser?.some((a) => amneForAnalysId(a.id, a.mall) === amne));
  const arFlerAmnen = korbara.length > 1 && harEgetAmne;
  const namn = KOR_AMNESNAMN[amne];
  return {
    arFlerAmnen,
    nulage: arFlerAmnen ? `Beräkna ${namn} (nuläge)` : "Beräkna nuläge",
    raknaOmNulage: arFlerAmnen ? `Räkna om ${namn}` : "Räkna om nuläge",
    forslag: arFlerAmnen ? `Beräkna ${namn} (förslag)` : "Beräkna förslag",
    allaNulage: "Beräkna alla ämnen",
    allaForslag: "Beräkna alla ämnen (förslag)",
  };
}

/**
 * Väljer vilket ämne som ska visas efter avslutad körning (även vid delfel):
 * behåller aktivt ämne om det blev klart eller redan har en vy, annars växlar det
 * till första ämne som blev klart så lyckade delresultat visas direkt på kartan.
 */
export function valjAmneEfterKorning(
  aktuelltAmne: ResultatAmne,
  vyer: readonly Pick<ProjektVy, "avsnitt">[],
  klaraAvsnitt: readonly string[],
): ResultatAmne {
  if (klaraAvsnitt.includes(aktuelltAmne) && vyer.some((v) => v.avsnitt === aktuelltAmne)) {
    return aktuelltAmne;
  }
  if (vyer.some((v) => v.avsnitt === aktuelltAmne)) {
    return aktuelltAmne;
  }
  for (const a of klaraAvsnitt) {
    if ((AMNEN_ORDNING as readonly string[]).includes(a) && vyer.some((v) => v.avsnitt === a)) {
      return a as ResultatAmne;
    }
  }
  return aktuelltAmne;
}

/** Kopplar 3D-vyns hovringsavläsning, objekttext och fel till arbetsytans DOM-uppdateringar (W-B4). */
export function skapa3dAterkoppling(mal: {
  avlasning(e: number | null, n: number | null): void;
  sattText(txt: string | null): void;
  sattFel(txt: string | null): void;
}): {
  avlasning(e: number | null, n: number | null): void;
  text(txt: string | null): void;
  fel(txt: string): void;
} {
  return {
    avlasning: (e, n) => {
      if (e !== null && n !== null) mal.sattText(null);
      mal.avlasning(e, n);
    },
    text: (txt) => {
      mal.sattText(txt && txt.trim() ? txt.trim() : null);
    },
    fel: (txt) => {
      const ren = txt.trim();
      mal.sattFel(ren ? (/^3d/i.test(ren) ? ren : `3D-vy: ${ren}`) : null);
    },
  };
}

/** Uppdaterar `#ar-hjalp` med 3D-fel, verktygshjälp eller mät-/sektionshjälp (W-B4). */
export function renderaHjalpElement(
  h: Pick<HTMLElement, "hidden" | "textContent" | "setAttribute"> & {
    classList: Pick<DOMTokenList, "add" | "remove" | "toggle">;
  },
  indata: {
    treDFel: string | null;
    sektionAktiv: boolean;
    sektionText: string;
    matAktiv: boolean;
    matText: string;
    redigeraAktiv: boolean;
    meddelande: Meddelande | null;
    verktygText: string;
  },
): void {
  if (indata.treDFel) {
    h.hidden = false;
    h.classList.add("fel", "flode-fel");
    h.setAttribute("role", "alert");
    h.textContent = indata.treDFel;
    return;
  }
  h.setAttribute("role", "status");
  if (indata.sektionAktiv) {
    h.hidden = false;
    h.classList.remove("fel", "flode-fel");
    h.textContent = indata.sektionText;
    return;
  }
  if (indata.matAktiv) {
    h.hidden = false;
    h.classList.remove("fel", "flode-fel");
    h.textContent = indata.matText;
    return;
  }
  if (!indata.redigeraAktiv) {
    h.hidden = true;
    h.classList.remove("fel", "flode-fel");
    return;
  }
  const text = indata.meddelande ? indata.meddelande.text : indata.verktygText;
  h.hidden = !text;
  h.textContent = text;
  const arFel = indata.meddelande?.typ === "fel";
  h.classList.toggle("fel", arFel);
  h.classList.toggle("flode-fel", arFel);
  if (arFel) h.setAttribute("role", "alert");
}

/** Domänkorrekt hjälptext i nulägespanelen (aldrig hårdkodat "vattendjup" för sol/ekologi/luft/mikroklimat/buller, W-B8 / U5d). */
export function nulageTipsHtmlForAmne(amne: ResultatAmne): string {
  if (amne === "vatten") {
    return "Håll pekaren över kartan eller tryck <strong>Läs av kartcentrum</strong> (Alt+I) för exakt vattendjup och markhöjd. Använd <strong>Mät bredd</strong> eller <strong>Sektion</strong> för att granska rinnstråk, eller växla till <strong>Redigera förslag</strong> för att rita hus och ändra markhöjd ovanpå vattnet.";
  }
  if (amne === "dagsljus") {
    return "Håll pekaren över kartan eller tryck <strong>Läs av kartcentrum</strong> (Alt+I) för soltimmar, SVF och markhöjd. Växla till <strong>Redigera förslag</strong> för att rita hus och se hur skuggningen förändras.";
  }
  if (amne === "mikroklimat") {
    return "Välj ett väderförval för att beräkna UTCI och T<sub>mrt</sub> på kartan, och växla till <strong>Redigera förslag</strong> för att pröva skuggande hus eller träd.";
  }
  if (amne === "buller") {
    return "Använd <strong>Rita väg på kartan</strong> (2 punkter) och ange ÅDT för att beräkna en bullerskiss. Växla till <strong>Redigera förslag</strong> för att prova bullerskärmar eller byggnader.";
  }
  if (amne === "luft") {
    return "Håll pekaren över kartan eller tryck <strong>Läs av kartcentrum</strong> (Alt+I) för vind- eller haltvärde på gånghöjd och markhöjd. Växla till <strong>Redigera förslag</strong> för att pröva ett nytt förslag.";
  }
  return "Håll pekaren över kartan eller tryck <strong>Läs av kartcentrum</strong> (Alt+I) för spridningsvärde och markhöjd. Välj habitatnätverk ovan eller beräkna Svensk Grönytefaktor (GYF) nedan.";
}

/** Domänkorrekt underlagsetikett i Redigera förslag (aldrig "vatten" för sol/ekologi/luft/mikroklimat/buller, U5d). */
export function underlagEtikettForAmne(amne: ResultatAmne): string {
  if (amne === "vatten") return "Visa nulägets vatten under";
  if (amne === "dagsljus") return "Visa nulägets solkarta under";
  if (amne === "mikroklimat") return "Visa nulägets värmekarta under";
  if (amne === "buller") return "Visa nulägets bullerskarta under";
  if (amne === "luft") return "Visa nulägets luftkarta under";
  return "Visa nulägets ekologikarta under";
}

/** Domänkorrekt gruppetikett för kartlagerknapparna i Steg 2 (U5d). */
export function lagerGruppEtikettForAmne(amne: ResultatAmne): string {
  return `Välj kartlager för ${AMNESNAMN[amne].toLowerCase()}`;
}

/** Domänkorrekt "Så läser du kartan"-text (förhindrar vattendjupstext i Ekologi skillnad, U5d). */
export function lasKartanForAmne(amne: ResultatAmne, vy: ProjektVy, lage: Lage, paahittat = true): string {
  const grund = lasKartan(vy, lage, paahittat);
  if (amne === "ekologi" && lage === "skillnad") {
    return grund.replace(
      "Skillnad visar bara det som ändrats: rött är djupare vatten efter förändringen, blått är grundare.",
      "Skillnad visar bara det som ändrats mellan före och efter i spridningsflödet: rött är ökning och blått är minskning.",
    );
  }
  return grund;
}

/* ---------- U5c: Tangentbordsavläsning av kartvärden (SWEREF 99 18 00) ---------- */

export type PilTangent = "ArrowUp" | "ArrowDown" | "ArrowLeft" | "ArrowRight";

export function arPilTangent(key: string): key is PilTangent {
  return key === "ArrowUp" || key === "ArrowDown" || key === "ArrowLeft" || key === "ArrowRight";
}

/** Kortkommando Alt+I (hanterar både `key === "i"` och macOS `code === "KeyI"`). */
export function arKartcentrumKortkommando(
  h: Pick<KeyboardEvent, "key" | "code" | "altKey" | "ctrlKey" | "metaKey">,
): boolean {
  return h.altKey && !h.ctrlKey && !h.metaKey && (h.key.toLowerCase() === "i" || h.code === "KeyI");
}

/** Räknar om kartcentrum (WGS 84) till SWEREF 99 18 00 (E, N i meter). */
export function beraknaKartcentrumSweref(vy: { lng: number; lat: number }): { e: number; n: number } {
  const [e, n] = wgs84TillSweref(vy.lng, vy.lat);
  return { e, n };
}

/** Flyttar kartcentrum deterministiskt i SWEREF 99 18 00 vid piltangent på fokuserad karta (U5c). */
export function forflyttaKartvyMedPil(
  vy: { lng: number; lat: number; zoom: number },
  tangent: PilTangent,
  meterPerPx: number,
  finsteg = false,
): { lng: number; lat: number; zoom: number; e: number; n: number } {
  const { e, n } = beraknaKartcentrumSweref(vy);
  const mpp = Number.isFinite(meterPerPx) && meterPerPx > 0 ? meterPerPx : 1;
  const stegM = Math.max(finsteg ? 0.5 : 2, mpp * (finsteg ? 12 : 48));
  const nyE = tangent === "ArrowRight" ? e + stegM : tangent === "ArrowLeft" ? e - stegM : e;
  const nyN = tangent === "ArrowUp" ? n + stegM : tangent === "ArrowDown" ? n - stegM : n;
  const [lng, lat] = swerefTillWgs84(nyE, nyN);
  return { lng, lat, zoom: vy.zoom, e: nyE, n: nyN };
}

/** Visningstext för kartcentrum i `#ar-avl` (SWEREF 99 18 00, meter). */
export function formateraKartcentrumEtikett(e: number, n: number): string {
  return `Kartcentrum · E ${formatera(Math.round(e), 0)}, N ${formatera(Math.round(n), 0)}`;
}

/** Kopplar tangentbordsstyrd avläsning (knapp, Alt+I och piltangenter) till samma deterministiska värdeavläsning som mus-hovring (U5c). */
export function skapaTangentbordsAvlasning(mal: {
  hamtaVy(): { lng: number; lat: number; zoom: number } | null;
  settVy(vy: { lng: number; lat: number; zoom: number }): void;
  meterPerPx(): number;
  lasAv(e: number, n: number): void;
}): {
  lasCentrum(): { e: number; n: number } | null;
  stegPil(tangent: PilTangent, finsteg?: boolean): { e: number; n: number } | null;
} {
  return {
    lasCentrum: () => {
      const nu = mal.hamtaVy();
      if (!nu) return null;
      const punkt = beraknaKartcentrumSweref(nu);
      mal.lasAv(punkt.e, punkt.n);
      return punkt;
    },
    stegPil: (tangent, finsteg = false) => {
      const nu = mal.hamtaVy();
      if (!nu) return null;
      const ny = forflyttaKartvyMedPil(nu, tangent, mal.meterPerPx(), finsteg);
      mal.settVy({ lng: ny.lng, lat: ny.lat, zoom: ny.zoom });
      mal.lasAv(ny.e, ny.n);
      return { e: ny.e, n: ny.n };
    },
  };
}

/** Tolkar och tillämpar numerisk CAD-inmatning (längd + bäring eller SWEREF E, N) på aktivt ritverktyg. */
export function tillampaCadInmatning(
  mal: {
    laggTillPunktSweref(e_m: number, n_m: number): boolean;
    laggTillPunktMedMatt(langd_m: number, baring_grader: number): boolean;
  },
  inmatning: {
    lage: CadInmatningsLage;
    langdText: string;
    baringText: string;
    eText: string;
    nText: string;
  },
): { ok: true } | { ok: false; fel: string } {
  if (inmatning.lage === "sweref") {
    const tolkad = tolkaSwerefKoordinat(inmatning.eText, inmatning.nText);
    if (!tolkad.ok) return { ok: false, fel: tolkad.fel };
    const lagt = mal.laggTillPunktSweref(tolkad.varde.x, tolkad.varde.y);
    return lagt ? { ok: true } : { ok: false, fel: "Punkten kunde inte läggas till i aktivt ritverktyg." };
  }
  const tolkad = tolkaLangdOchBaring(inmatning.langdText, inmatning.baringText);
  if (!tolkad.ok) return { ok: false, fel: tolkad.fel };
  const lagt = mal.laggTillPunktMedMatt(tolkad.varde.langd_m, tolkad.varde.baring_grader);
  return lagt
    ? { ok: true }
    : { ok: false, fel: "Sätt en första punkt (klicka i kartan eller ange E, N) innan du anger längd och bäring." };
}

/** Mätvärden i nulägespanelen för Ekologi-fliken (ECA före, PC före och antal habitatfläckar, W-B8). */
export function nulageEkologiTalHtml(u: Underlag): string {
  const ekoTal = nyckeltal("ekologi", u);
  const ecaFore = ekoTal[0];
  const pcFore = ekoTal[3];
  const flackAntal = u.ekologi?.fore?.antal_flackar;
  const poster = [
    ...(ecaFore ? [ecaFore] : []),
    ...(pcFore ? [pcFore] : []),
    {
      etikett: "Habitatfläckar i nuläget",
      varde: typeof flackAntal === "number" && Number.isFinite(flackAntal) ? formatera(flackAntal, 0) : "–",
    },
  ];
  return talListaHtml(poster);
}

/** Rött osäkerhetsraster (`osaker_data`) visas i alla 2D-resultatlägen samt i redigera-läge när underlag visas. */
export function osakerLagerSynligtIArbetslage(lage: ArbetsLage, visaVattenUnder: boolean): boolean {
  return lage !== "3d" && (lage !== "redigera" || visaVattenUnder);
}

/** Matchande `osaker_data`-överlägg för aktivt raster i Steg 4 (null i 3D eller när osäkra celler saknas). */
export function resultatOsakerLager(
  lager: readonly LagerPost[] | undefined,
  visad: LagerPost | null,
  lage: Lage,
): LagerPost | null {
  return lage === "3d" ? null : hittaOsakerDataLager(lager, visad);
}

/** Bygger kartrasterposten för rött `osaker_data`-överlägg i Steg 4. */
export function resultatOsakerRasterLager(
  id: string,
  osakerLager: LagerPost | null,
  synlig: boolean,
): RasterLager[] {
  return osakerLager && synlig
    ? [
        {
          id,
          opacitet: 1,
          synlig: true,
          kalla: { slag: "bild", url: osakerLager.png, utbredning: osakerLager.utbredning, skarpa: true },
        },
      ]
    : [];
}

/** Teckenförklaringsblock + växlingskryssruta för rött `osaker_data`-raster i Steg 4. */
export function resultatOsakerTeckenBlockHtml(osakerLager: LagerPost | null, synlig: boolean): string {
  if (!osakerLager) return "";
  const kryss =
    `<label class="flode-kryss">` +
    `<input type="checkbox" id="rs-osaker-data"${synlig ? " checked" : ""}/> ` +
    `<span style="color:${OSAKER_DATA_KLASS2_FARG};font-weight:600">Visa osäker data (rött raster)</span>` +
    `</label>`;
  return synlig
    ? `<div class="flode-vektortecken rs-osaker-tecken">${kryss}${osakerDataTeckenHtml(osakerLager)}</div>`
    : `<div class="flode-vektortecken rs-osaker-tecken">${kryss}</div>`;
}

/** Bygger pekaravläsnings-HTML i Steg 4 med ren osäkerhetsvarning på NaN/klass-2- och klass-1-celler. */
export function resultatAvlasningHtml(indata: {
  svar: AvlasningSvar | null;
  vy: Pick<ProjektVy, "fore_lager" | "efter_lager" | "skillnad_lager" | "lage_idag" | "efter_namn"> | null;
  lage: Lage;
  visaTak: boolean;
  sankaHtml?: string | null;
  sankaSynlig?: boolean;
  hojdText?: string | null;
}): string {
  const { svar, vy, lage, visaTak, sankaHtml, sankaSynlig, hojdText } = indata;
  const delar: string[] = [];
  if (svar && vy && lage !== "3d" && !svar.varden.every((x) => !x.inom)) {
    const rader: Array<[string, string | null]> = vy.lage_idag
      ? [["Läget idag", vy.fore_lager]]
      : [
          ["Före", vy.fore_lager],
          [`Efter: ${vy.efter_namn.toLowerCase()}`, vy.efter_lager],
          ["Skillnad", vy.skillnad_lager],
        ];
    for (const [namn, id] of rader) {
      const x = svar.varden.find((v) => v.lager_id === id && v.inom) as AvlasningVardeMedOsaker | undefined;
      if (!x) continue;
      const osakKlass =
        typeof x.osaker_klass === "number"
          ? x.osaker_klass
          : svar.roll === "osaker_data" && x.varde !== null
            ? Math.round(x.varde)
            : 0;
      const osakText = osakerDataAvlasningText(osakKlass, x.osaker_text);
      if (osakKlass >= 2 && osakText) {
        delar.push(
          `<span><span class="flode-dampad">${esc(namn)}</span> <strong style="color:${OSAKER_DATA_KLASS2_FARG}">${esc(osakText)}</strong></span>`,
        );
        continue;
      }
      let text: string;
      if (x.tak && !visaTak) text = "tak, inte mark";
      else if (x.varde === null) text = "inget värde";
      else {
        text = `${x.typ === "skillnad" && x.varde > 0 ? "+" : ""}${formatera(x.varde, 2)}${x.enhet ? ` ${x.enhet}` : ""}${x.tak ? " (tak)" : ""}`;
      }
      const klass1Not =
        osakKlass === 1 && osakText
          ? ` <span class="ar-avl-osaker" style="color:${OSAKER_DATA_KLASS2_FARG}">(${esc(osakText)})</span>`
          : "";
      delar.push(`<span><span class="flode-dampad">${esc(namn)}</span> <strong>${esc(text)}</strong>${klass1Not}</span>`);
    }
  }
  if (sankaHtml && lage !== "3d" && sankaSynlig) delar.push(sankaHtml);
  if (hojdText && lage !== "3d") delar.push(`<span class="flode-dampad" id="rs-hojd">${esc(hojdText)}</span>`);
  return delar.join("");
}

/** Uppdaterar avläsningsrutan `#ar-avl` för 2D, 3D och tangentbordsavläsning (markvärden, 3D-objekttext och markhöjd, W-B4 / U5c). */
export function renderaAvlasningElement(
  ruta: Pick<HTMLElement, "hidden" | "innerHTML">,
  indata: {
    senasteAvl: AvlasningSvar | null;
    vy: Pick<ProjektVy, "fore_lager" | "efter_lager" | "skillnad_lager" | "lage_idag"> | null;
    lage: ArbetsLage;
    amne: ResultatAmne;
    visaTak: boolean;
    treDText: string | null;
    hojdText: string | null;
    punktEtikett?: string | null;
    tomText?: string | null;
  },
): void {
  const delar: string[] = [];
  const { senasteAvl, vy, lage, amne, visaTak, treDText, hojdText, punktEtikett, tomText } = indata;
  if (punktEtikett) {
    delar.push(`<span class="ar-avl-punkt">${esc(punktEtikett)}</span>`);
  }
  let antalVarden = 0;
  if (senasteAvl && vy && !senasteAvl.varden.every((x) => !x.inom)) {
    const rader: Array<[string, string | null]> =
      lage === "nulage" || lage === "redigera" || vy.lage_idag
        ? [["Nuläge", vy.fore_lager]]
        : [
            ["Nuläge", vy.fore_lager],
            ["Efter", vy.efter_lager],
            ["Skillnad", vy.skillnad_lager],
          ];
    for (const [namn, id] of rader) {
      const x = senasteAvl.varden.find((v) => v.lager_id === id && v.inom) as
        | AvlasningVardeMedOsaker
        | undefined;
      if (!x) continue;
      const osakKlass =
        typeof x.osaker_klass === "number"
          ? x.osaker_klass
          : senasteAvl.roll === "osaker_data" && x.varde !== null
            ? Math.round(x.varde)
            : 0;
      const osakText = osakerDataAvlasningText(osakKlass, x.osaker_text);
      if (osakKlass >= 2 && osakText) {
        delar.push(
          `<span><span class="flode-dampad">${esc(namn)}</span> <strong style="color:${OSAKER_DATA_KLASS2_FARG}">${esc(osakText)}</strong></span>`,
        );
        antalVarden += 1;
        continue;
      }
      let text: string;
      if (x.tak && !visaTak) text = "tak, inte mark";
      else if (x.varde === null) text = amne === "vatten" ? "torr mark (0 cm)" : "inget värde";
      else if (amne === "vatten" && x.enhet === "m") {
        text = `${formateraDjupCm(x.varde, x.typ === "skillnad")}${x.tak ? " (tak)" : ""}`;
      } else {
        text = `${x.typ === "skillnad" && x.varde > 0 ? "+" : ""}${formatera(x.varde, 2)}${x.enhet ? ` ${x.enhet}` : ""}${x.tak ? " (tak)" : ""}`;
      }
      const klass1Not =
        osakKlass === 1 && osakText
          ? ` <span class="ar-avl-osaker" style="color:${OSAKER_DATA_KLASS2_FARG}">(${esc(osakText)})</span>`
          : "";
      delar.push(`<span><span class="flode-dampad">${esc(namn)}</span> <strong>${esc(text)}</strong>${klass1Not}</span>`);
      antalVarden += 1;
    }
  }
  if (treDText) delar.push(`<span class="ar-avl-3d"><strong>${esc(treDText)}</strong></span>`);
  if (hojdText) delar.push(`<span class="flode-dampad" id="ar-hojd">${esc(hojdText)}</span>`);
  if (punktEtikett && antalVarden === 0 && !treDText && !hojdText && tomText) {
    delar.push(`<span class="flode-dampad">${esc(tomText)}</span>`);
  }
  ruta.hidden = delar.length === 0;
  ruta.innerHTML = delar.join("");
}

export const FIGURFARG: Record<string, string> = {
  mark: "#8b5e3c",
  hardgjort: "#555555",
  vegetation: "#2e7d32",
  vatten: "#1565c0",
  brytlinje: "#111111",
  oppning: "#c2410c",
};

export const TAKHJALP: Record<string, string> = {
  sadel: "Sadeltak: nocken längs husets längdaxel. Takvattnet räknas som för brutet tak.",
  pulpet: "Pulpettak: 3D-vyn lutar taket mot söder; takfallets riktning anges inte i förslaget, så takvattnet räknas som för brutet tak.",
  mansard: "Mansardtak: nocken längs husets längdaxel. Takvattnet räknas som för brutet tak.",
};

export const ROLL_SNABBNAMN: Record<string, string> = {
  max_djup: "Vattendjup",
  fara: "Fara (h·v)",
  hastighet: "Hastighet",
  ankomsttid: "Ankomsttid",
  soltimmar: "Soltimmar",
  skuggmask: "Skugga",
  stromtathet: "Strömtäthet (flaskhalsar)",
  kansighet: "Känslighet (åtgärdspotential)",
};

export const lagerPost = (r: ResultatSvar | undefined, id: string | null): LagerPost | null =>
  id && r ? (r.lager.find((l) => l.id === id) ?? null) : null;

/** Väljer ett befintligt redigerbart ritlager med önskad roll, eller skapar ett nytt direkt. */
export function aktiveraRollLager(dok: PlanDok, roll: Roll, roller: readonly RollInfo[]): void {
  const befintligt = dok.lager.find((l) => l.roll === roll && l.synlig && !l.last);
  if (befintligt) {
    dok.sattAktivtLager(befintligt.lager_id);
    return;
  }
  const dolt = dok.lager.find((l) => l.roll === roll);
  if (dolt) {
    dok.andraLager(dolt.lager_id, (l) => {
      l.synlig = true;
      l.last = false;
    });
    dok.sattAktivtLager(dolt.lager_id);
    return;
  }
  const namn: Record<Roll, string> = {
    byggnad: "Nya hus",
    mark: "Markhöjning / sänkning",
    hardgjort: "Hårdgjord yta",
    vegetation: "Vegetation",
    vatten: "Vatten",
    brytlinje: "Mur / vall",
    oppning: "Öppning / dike",
  };
  const nytt = nyttLager(dok.lager, roll, namn[roll], roller);
  if (roll === "brytlinje") {
    nytt.geometri = "linje";
    nytt.egenskaper_forval = { typ: "mur", hojd_m: 0.5 };
  } else if (roll === "oppning") {
    nytt.geometri = "linje";
    nytt.egenskaper_forval = { typ: "trumma", bredd_m: 1 };
  } else if (roll === "mark") {
    nytt.geometri = "polygon";
  }
  dok.laggTillLager(nytt);
  dok.sattAktivtLager(nytt.lager_id);
}

export function hjalpText(v: Ritverktyg, aktivRoll: Roll | undefined, grovPekare: boolean): string {
  const u = v.linje.utkast.length;
  if (grovPekare) {
    if (v.verktyg === "hus") return v.utkast.length === 0 ? "Tryck husets första hörn." : v.utkast.length < 3 ? "Tryck nästa hörn." : "Tryck första hörnet eller Klar.";
    if (v.verktyg === "yta") return u === 0 ? "Tryck markytans första hörn." : "Tryck hörnen, avsluta med första hörnet eller Klar.";
    if (v.verktyg === "linje") return u === 0 ? "Tryck linjens första punkt." : "Tryck nästa punkt, Klar avslutar.";
    return "Tryck på ett hus, en markyta eller linje för att markera.";
  }
  switch (v.verktyg) {
    case "hus":
      return v.utkast.length === 0 ? "Nytt hus: klicka första hörnet i kartan." : v.utkast.length < 3 ? "Klicka nästa hörn. Backsteg tar bort senaste, Esc avbryter." : "Klicka hörnen, dubbelklicka eller Enter för att avsluta.";
    case "yta":
      return u === 0
        ? aktivRoll === "mark"
          ? "Höj / sänk mark: klicka hörnen på ytan du vill höja eller sänka."
          : "Klicka ytans första hörn i kartan."
        : "Klicka nästa hörn. Klicka första hörnet, dubbelklicka eller Enter för att sluta ytan.";
    case "linje":
      return u === 0
        ? aktivRoll === "oppning"
          ? "Öppning / dike: klicka startpunkten i kartan."
          : "Mur / vall: klicka startpunkten i kartan."
        : "Klicka nästa punkt, dubbelklicka eller Enter för att avsluta.";
    case "valj":
      return "Klicka för att markera. Dra ett hus, en yta eller ett hörn för att flytta.";
    case "klipp":
      return "Klicka på en linje där den ska klippas i två.";
    case "ihop":
      return v.linje.ihopForsta ? "Klicka på nästa linje i samma lager." : "Klicka på den första av två linjer att slå ihop.";
    case "laggtill":
      return "Klicka på en kant i en markerad figur eller ett nytt hus för att lägga till ett hörn.";
    case "tabort":
      return "Klicka på ett hörn i en markerad figur eller ett nytt hus för att ta bort det.";
    default:
      return "Markera en figur och välj verktyg.";
  }
}

/** Projektrollen som bara får läsa (W12). Servern kräver utredare för att spara och räkna. */
export const LASARE_TEXT = "Du har läsrätt i projektet. Att rita och räkna kräver rollen utredare.";

/**
 * Sant när servern har lämnat ut rollen läsare för projektet (`roll` i `GET /api/projekt`). Okänd
 * roll (inloggning av, eller projektet saknas i listan) ger falskt: servern avgör då som förut.
 */
export function arLasare(roll: string | null | undefined): boolean {
  return roll === "lasare";
}

/** Texten när "Räkna före och efter" trycks utan några ändringar i förslaget (W13). */
export const INGA_ANDRINGAR_TEXT = "Förslaget har inga ändringar. Rita en ändring, eller räkna nuläget.";

/**
 * Hinder för att räkna förslaget (W13): ett tomt förslag räknas inte, eftersom servern då skulle räkna
 * det senast sparade. Ger texten att visa, `""` för att tyst avstå (en beräkning pågår), eller null.
 */
export function forslagKorHinder(indata: { dokTom: boolean; pagar: boolean }): string | null {
  if (indata.pagar) return "";
  if (indata.dokTom) return INGA_ANDRINGAR_TEXT;
  return null;
}
