/*
 * Kartsynkning, avläsning, teckenförklaring, bottendock (sektion & tidsspelare),
 * trafik-/ekologilager på kartan och luft-skisskörning för Steg 2 · Karta & analys.
 * Inga direkta webbläsar-/WebGL-beroenden: fullt importbar direkt i Node 24.
 */
import { hamtaAvlasning, hamtaMarkhojd, lasJson } from "../api.ts";
import type { AvlasningSvar, LagerPost, ResultatSvar } from "../fragor-typer.ts";
import type { BifurkationsPunktPost, ProjektInfo, Utbredning } from "../karta/kartapi.ts";
import type { Kartmotor, RasterLager, RitVy, TrafikKartaLank, VyByggnad } from "../karta/kartmotor.ts";
import type { LagerLista } from "../karta/lager.ts";
import { OVERFALL_LAGER_ID } from "../karta/overfall.ts";
import type { PlanDok } from "../karta/plandok.ts";
import type { ArbetsLage, Lage } from "../kartforklaring.ts";
import { esc } from "../sidor.ts";
import { formatera } from "../tal.ts";
import type { ProjektVy } from "../types.ts";
import {
  OSAKER_DATA_LAGER_ID,
  hittaOsakerDataLager,
  osakerDataTeckenHtml,
  sankaKortHtml,
  sankaUrl,
  vektorScenario,
  vektorTeckenHtml,
  type SankaSvar,
  type VektorSlag,
  type VektorSvar,
} from "./analyslager.ts";
import {
  formateraKartcentrumEtikett,
  lagerPost,
  osakerLagerSynligtIArbetslage,
  renderaAvlasningElement,
  skapaTangentbordsAvlasning,
  underlagEtikettForAmne,
  type EkologiMedLager,
  type ProjektEkologiSkrivbordApiSvar,
  type ResultatAmne,
} from "./arbetsyta-hjalp.ts";
import { sektionDockInnehallHtml } from "./arbetsyta-html.ts";
import type { TroskelKontroller } from "./arbetsyta-skyfall.ts";
import {
  bullerLagerTeckenHtml,
  effektivAdtForLank,
  trafikKallmarkeEtikett,
  type BullerKontroller,
  type BullerLagerRef,
  type TrafikLank,
} from "./bullerflik.ts";
import {
  ekologiSkrivbordPanelHtml,
  type EkologiSkrivbordLagerId,
} from "./ekologi_skrivbord.ts";
import { varmelagerTeckenHtml, type VarmestressLagerRef } from "./gyf-utci.ts";
import type { BasLager } from "./kartdel.ts";
import { LUFT_AMNE, type EmissionsKallaVal, type LuftSkissAnalysSvar } from "./luftflik.ts";
import { markhojdAvlasning } from "./markhojd.ts";
import { kortMarkhojdText, skalstockHtml, skalstockMatt, type MatVerktyg } from "./matverktyg.ts";
import type { Amne } from "./nyckeltal.ts";
import {
  avlasningVidIndex,
  indexFranSvgX,
  ritaSektionSvg,
  sektionTillCsv,
  type SektionSvar,
  type SektionVerktyg,
} from "./sektion.ts";
import {
  hoppaTillTopp,
  narmasteStegForTid,
  nastaSteg,
  skapaTidsspelareTillstand,
  tidMinFranSvgX,
  tidsspelareHtml,
  tillMaxdjup,
  type TidsserieSvar,
  type TidsspelareTillstand,
} from "./tidsspelare.ts";
import type { ArbetsytaUiLage, FlodeTillstand } from "./tillstand.ts";
import { arTroskelAktiv } from "./troskelval.ts";
import { korAnalys } from "./analysvantan.ts";
import {
  snabbskissPunktAvlasning,
  snabbskissRasterLager,
  snabbskissTeckenHtml,
  synligSnabbskissForArbetslage,
} from "./snabbskiss.ts";

export interface KartaDeps {
  TOM_RITVY: RitVy;
  byggnaderMedForslag: (info: ProjektInfo, dok: PlanDok) => VyByggnad[];
  skapaKartmotor: (el: HTMLElement, vy: ReturnType<Kartmotor["hamtaVy"]>) => Kartmotor;
  teckenHtml: (l: LagerPost, namn: string, osakerhet?: boolean) => string;
  fasadForklaringHtml: (lage: Lage, harSkillnad: boolean) => string;
  hamtaTidsserie: (korningId: string, scenario: string) => Promise<TidsserieSvar>;
}

export interface KartaKontext {
  projekt: string;
  rot: HTMLElement;
  t: FlodeTillstand;
  ac: AbortController;
  uiLage: ArbetsytaUiLage;
  kartLager: LagerLista;
  lager3dLista: LagerLista;
  mat: MatVerktyg;
  sektion: SektionVerktyg;
  osakPa: Set<Amne>;
  vektorPa: Set<VektorSlag>;
  troskel: TroskelKontroller;
  el: <T extends HTMLElement>(id: string) => T;
  lyssna: (m: HTMLElement, typ: string, f: (h: Event) => void) => void;
  arAvslutad: () => boolean;
  hamtaInfo: () => ProjektInfo | null;
  hamtaAmne: () => ResultatAmne;
  hamtaLage: () => ArbetsLage;
  hamtaSvep: () => number;
  hamtaVy: () => ProjektVy | null;
  hamtaResultat: () => ResultatSvar | undefined;
  hamtaEkologi: () => EkologiMedLager | null;
  hamtaEkoLagerVal: () => "stromtathet" | "kansighet";
  hamtaAktivtVarmelager: () => VarmestressLagerRef | null;
  hamtaAktivtBullerlager: () => BullerLagerRef | null;
  hamtaTrafikLankar: () => TrafikLank[];
  hamtaEkologiSkrivbordData: () => ProjektEkologiSkrivbordApiSvar | null;
  hamtaEkologiSkrivbordLagerVal: () => Record<EkologiSkrivbordLagerId, boolean>;
  hamtaEkologiSkrivbordLaddar: () => boolean;
  hamtaEkologiSkrivbordFel: () => string | null;
  /** Sant för rollen läsare (W12). */
  hamtaLasare?: () => boolean;
  hamtaLuftEmissionsVal: () => EmissionsKallaVal;
  hamtaLuftEmissionText: () => string | null;
  hamtaLuftEmissionFormat: () => "csv" | "toml" | null;
  sattLuftSkissState: (patch: {
    svar?: LuftSkissAnalysSvar | null;
    laddar?: boolean;
    fel?: string | null;
    vantText?: string | null;
  }) => void;
  hamtaVisaTak: () => boolean;
  hamtaVisaVattenUnder: () => boolean;
  hamtaVisaFlodeUnder: () => boolean;
  hamtaRasterOpacitet: () => number;
  hamtaOverfall: () => BifurkationsPunktPost[];
  hamtaKartaA: () => Kartmotor | null;
  hamtaKartaB: () => Kartmotor | null;
  sattKartaB: (b: Kartmotor | null) => void;
  hamtaBas: () => BasLager | null;
  hamtaBasLagerListan: () => RasterLager[];
  hamtaVy3d: () => { uppdatera?(): void } | null;
  hamtaVy3dDock: () => { uppdatera?(): void } | null;
  hamtaBullerKontroller: () => BullerKontroller | null;
  /** Varför trafikdata saknas (L7), ur serverns trafiksvar, eller null. */
  hamtaTrafikSaknas?: () => string | null;
  hamtaTreDText: () => string | null;
  sattTreDText: (v: string | null) => void;
  harEfter: () => boolean;
  korningRegnRad: () => string | null;
  kartLageForAnalys: () => Lage;
  tillgangligaVektorer: () => VektorSlag[];
  aktivaVektorer: () => VektorSvar[];
  sattVektorer: () => void;
  laddaVektorer: () => Promise<void>;
  synkaMatOchBullerLinje: () => void;
  ritaVaxel: () => void;
  ritaRegnOchKor: () => void;
  ritaAnalysPanel: () => void;
  ritaSkiktPanel: () => void;
  planeraRitning: () => void;
  deps: KartaDeps;
}

export interface KartaKontroller {
  uppdateraSkalstock(mpp: number): void;
  laddaNerFil(innehall: string, filnamn: string, mime: string): void;
  stoppaTidTimer(): void;
  ritaBottenDock(): void;
  stangSektion(): void;
  sattSektionTillstand(patch: {
    data?: SektionSvar | null;
    laddar?: boolean;
    fel?: string | null;
    aktivIndex?: number | null;
    dockFlik?: "tid" | "sektion";
  }): void;
  hamtaSektionSeq(): number;
  okaSektionSeq(): number;
  hamtaSektionData(): SektionSvar | null;
  laddaTidsserie(): Promise<void>;
  ritaTecken(): void;
  ritaAvlasning(): void;
  planeraAvlasning(e: number | null, n: number | null, kallaLage?: "pekare" | "centrum"): void;
  lasAvKartcentrum(): void;
  stegPil(tangent: "ArrowUp" | "ArrowDown" | "ArrowLeft" | "ArrowRight", finsteg?: boolean): void;
  rensaCentrumAvlasning(): boolean;
  rensaSanka(): void;
  visaSanka(e: number, n: number): void;
  synkaKarta(): void;
  synkaTrafikKarta(): void;
  synkaEkologiSkrivbordKarta(): void;
  ritaEkologiSkrivbord(): void;
  korLuftSkissNu(): Promise<void>;
  /** Knappen Avbryt under luftskissen (paket 2.3): slutar vänta. */
  avbrytLuftSkiss(): void;
  hanteraDockKlick(m: HTMLElement): boolean;
  hanteraTidSliderInput(s: HTMLInputElement): boolean;
  avsluta(): void;
}

export function skapaKartaKontroller(ctx: KartaKontext): KartaKontroller {
  const { projekt, rot, t, ac, uiLage, kartLager, lager3dLista, mat, sektion, osakPa, vektorPa, troskel, el, lyssna, deps } =
    ctx;

  let sektionData: SektionSvar | null = null;
  let sektionLaddar = false;
  let sektionFel: string | null = null;
  let sektionAktivIndex: number | null = null;
  let sektionSeq = 0;
  let tidsserie: TidsserieSvar | null = null;
  const tidsserieCache = new Map<string, TidsserieSvar>();
  const tidsserieBilder = new Map<string, HTMLImageElement>();
  let tidTillstand: TidsspelareTillstand = skapaTidsspelareTillstand();
  let tidTimer: number | null = null;
  let tidSeq = 0;
  let dockFlik: "tid" | "sektion" = "tid";

  let sankaHtml: string | null = null;
  let sankaSeq = 0;
  let avlSeq = 0;
  let avlTimer: number | null = null;
  let hojdText: string | null = null;
  let senasteAvl: AvlasningSvar | null = null;
  let senastePunkt: { e: number; n: number } | null = null;
  let centrumAktiv = false;
  let centrumEtikett: string | null = null;
  let luftSkissSeq = 0;
  let luftSkissAvbryt: AbortController | null = null;

  // ---------- Skalstock & nedladdning ----------
  const uppdateraSkalstock = (mpp: number): void => {
    el("ar-skalstock").innerHTML = skalstockHtml(skalstockMatt(mpp));
  };

  const laddaNerFil = (innehall: string, filnamn: string, mime: string): void => {
    const blob = new Blob([innehall], { type: mime });
    const url = URL.createObjectURL(blob);
    const lank = document.createElement("a");
    lank.href = url;
    lank.download = filnamn;
    document.body.appendChild(lank);
    lank.click();
    lank.remove();
    URL.revokeObjectURL(url);
  };

  // ---------- Bottendock: Sektion & Tidsspelare ----------
  const stoppaTidTimer = (): void => {
    if (tidTimer !== null) window.clearInterval(tidTimer);
    tidTimer = null;
  };

  const ritaBottenDock = (): void => {
    const dock = el("ar-botten-dock");
    const kartaEl = rot.querySelector<HTMLElement>(".ar-karta");
    const harSektion = sektionLaddar || sektionData !== null || sektionFel !== null;
    const harTid =
      ctx.hamtaAmne() === "vatten" && tidsserie !== null && tidsserie.tidssteg.length > 0 && ctx.hamtaLage() !== "3d";
    if (!harSektion && !harTid) {
      dock.hidden = true;
      dock.innerHTML = "";
      kartaEl?.classList.remove("har-botten");
      return;
    }
    if (dockFlik === "sektion" && !harSektion) dockFlik = "tid";
    if (dockFlik === "tid" && !harTid) dockFlik = "sektion";

    const flikarHtml =
      harSektion && harTid
        ? `<div class="ar-dock-flikar" role="tablist" aria-label="Bottenpanel">
            <button type="button" role="tab" data-dock-flik="tid" aria-selected="${dockFlik === "tid"}">Tid</button>
            <button type="button" role="tab" data-dock-flik="sektion" aria-selected="${dockFlik === "sektion"}">Sektion</button>
          </div>`
        : "";

    if (dockFlik === "sektion" && harSektion) {
      const innehall = sektionDockInnehallHtml(sektionData, sektionLaddar, sektionFel, sektionAktivIndex);
      dock.innerHTML = `${flikarHtml}<div class="ar-sektion-panel">${innehall}</div>`;
    } else if (harTid && tidsserie) {
      dock.innerHTML = `${flikarHtml}${tidsspelareHtml(tidsserie, tidTillstand)}`;
    }
    dock.hidden = false;
    kartaEl?.classList.add("har-botten");
  };

  const stangSektion = (): void => {
    sektionSeq += 1;
    sektionData = null;
    sektionLaddar = false;
    sektionFel = null;
    sektionAktivIndex = null;
    sektion.avsluta();
    ctx.hamtaKartaA()?.settSektionLinje(null);
    ctx.hamtaKartaB()?.settSektionLinje(null);
    ctx.hamtaKartaA()?.settSektionMarkor(null);
    ctx.hamtaKartaB()?.settSektionMarkor(null);
    ritaBottenDock();
  };

  const uppdateraTidSpelning = (): void => {
    stoppaTidTimer();
    if (!tidTillstand.spelar || !tidsserie || tidsserie.tidssteg.length === 0) return;
    const ms = tidTillstand.hastighet === 2 ? 350 : 700;
    tidTimer = window.setInterval(() => {
      if (ctx.arAvslutad() || !tidsserie) {
        stoppaTidTimer();
        return;
      }
      tidTillstand = nastaSteg(tidTillstand, tidsserie.tidssteg.length);
      synkaKarta();
      ritaBottenDock();
    }, ms);
  };

  const aktivtTidsserieScenario = (): string | null => {
    const r = ctx.hamtaResultat();
    const vy = ctx.hamtaVy();
    if (
      ctx.hamtaAmne() !== "vatten" ||
      !r ||
      !vy ||
      !Array.isArray(r.tidsserie_scenarier) ||
      r.tidsserie_scenarier.length === 0
    ) {
      return null;
    }
    const foreSc = lagerPost(r, vy.fore_lager)?.scenario ?? null;
    const efterSc = lagerPost(r, vy.efter_lager)?.scenario ?? null;
    const onskad = ctx.hamtaLage() === "efter" ? (efterSc ?? foreSc) : foreSc;
    if (onskad && r.tidsserie_scenarier.includes(onskad)) return onskad;
    return r.tidsserie_scenarier[0] ?? null;
  };

  const laddaTidsserie = async (): Promise<void> => {
    const sc = aktivtTidsserieScenario();
    const vy = ctx.hamtaVy();
    if (!sc || !vy) {
      stoppaTidTimer();
      tidsserie = null;
      tidTillstand = skapaTidsspelareTillstand();
      ritaBottenDock();
      return;
    }
    const nyckel = `${vy.korning_id}|${sc}`;
    const cachad = tidsserieCache.get(nyckel);
    if (cachad) {
      if (tidsserie !== cachad) {
        stoppaTidTimer();
        tidsserie = cachad;
        tidTillstand = skapaTidsspelareTillstand();
      }
      ritaBottenDock();
      return;
    }
    const nr = ++tidSeq;
    try {
      const svar = await deps.hamtaTidsserie(vy.korning_id, sc);
      if (nr !== tidSeq || ctx.arAvslutad()) return;
      tidsserieCache.set(nyckel, svar);
      for (const steg of svar.tidssteg) {
        if (!tidsserieBilder.has(steg.png_url)) {
          const img = new Image();
          img.src = steg.png_url;
          tidsserieBilder.set(steg.png_url, img);
        }
      }
      stoppaTidTimer();
      tidsserie = svar;
      tidTillstand = skapaTidsspelareTillstand();
      if (!sektionData && !sektionLaddar) dockFlik = "tid";
      ritaBottenDock();
    } catch {
      if (nr !== tidSeq || ctx.arAvslutad()) return;
      tidsserie = null;
      ritaBottenDock();
    }
  };

  // ---------- Teckenförklaring ----------
  const ritaTecken = (): void => {
    const tecken = el("ar-tecken");
    const lage = ctx.hamtaLage();
    const amne = ctx.hamtaAmne();
    const r = ctx.hamtaResultat();
    const vy = ctx.hamtaVy();
    const visaTak = ctx.hamtaVisaTak();
    if (lage === "redigera" && !ctx.hamtaVisaVattenUnder()) {
      tecken.hidden = true;
      return;
    }
    const fore = lagerPost(r, vy?.fore_lager ?? null);
    const efter = lagerPost(r, vy?.efter_lager ?? null);
    const skill = lagerPost(r, vy?.skillnad_lager ?? null);
    const kl = ctx.kartLageForAnalys();
    const tl = kl === "fore" || kl === "svep" ? fore : kl === "efter" ? efter : skill;
    const fasad = lager3dLista.hamta("3d:fasad");
    const fasadTand = lage === "3d" && Boolean(fasad?.synlig) && !fasad?.ejTillgangligt;
    const harDjupSkala = Boolean(tl && vy && amne === "vatten" && tl.roll === "max_djup" && tl.typ !== "skillnad");
    const vektorHtml = lage === "3d" ? [] : ctx.aktivaVektorer().map((v) => vektorTeckenHtml(v, harDjupSkala));
    const regnRad = ctx.korningRegnRad();
    const aktivtVarmelager = ctx.hamtaAktivtVarmelager();
    const aktivtBullerlager = ctx.hamtaAktivtBullerlager();
    const snabbskissRes = synligSnabbskissForArbetslage(projekt, amne, lage);
    const harVarmelager = Boolean(amne === "mikroklimat" && aktivtVarmelager && lage !== "3d" && lage !== "redigera");
    const harBullerlager = Boolean(amne === "buller" && aktivtBullerlager && lage !== "3d" && lage !== "redigera");
    const tom = (!tl || !vy) && !fasadTand && !harVarmelager && !harBullerlager && !snabbskissRes && vektorHtml.length === 0;
    tecken.hidden = tom;
    if (tom) return;

    tecken.classList.toggle("ar-tecken-minimerad", uiLage.teckenMinimerad);
    if (uiLage.teckenMinimerad) {
      tecken.innerHTML = `<button type="button" class="ar-tecken-oppna" id="ar-tecken-vaxla" aria-expanded="false" aria-label="Visa teckenförklaring">Teckenförklaring ▸</button>`;
      return;
    }

    let html = "";
    if (snabbskissRes) {
      html += snabbskissTeckenHtml(snabbskissRes);
    } else if (harBullerlager && aktivtBullerlager) {
      html += bullerLagerTeckenHtml(aktivtBullerlager);
    } else if (harVarmelager && aktivtVarmelager) {
      html += varmelagerTeckenHtml(aktivtVarmelager);
    } else {
      if (regnRad && (tl || vektorHtml.length > 0)) {
        html += `<span class="ar-tecken-regn">${esc(regnRad)}</span>`;
      }
      if (tl && vy) {
        const namn =
          lage === "redigera"
            ? amne === "vatten" && tl.roll === "max_djup"
              ? "Nulägets vattendjup (underlag)"
              : `Nulägets ${tl.etikett.toLowerCase()} (underlag)`
            : lage === "skillnad"
              ? `Skillnad i ${tl.etikett.toLowerCase()}`
              : tl.etikett;
        const takKryss =
          lage !== "3d" && lage !== "redigera" && tl.tak_maskat
            ? `<label class="flode-kryss"><input type="checkbox" id="ar-visa-tak" ${visaTak ? "checked" : ""}/> Visa värden även på tak</label>`
            : "";
        const osakFore = (amne === "vatten" || amne === "dagsljus") && osakPa.has(amne);
        const troskelScen: "fore" | "efter" = lage === "efter" && ctx.harEfter() ? "efter" : "fore";
        const troskelSvar = troskel.hamtaSvar();
        const troskelAktiv =
          amne === "vatten" &&
          tl.roll === "max_djup" &&
          tl.typ !== "skillnad" &&
          lage !== "3d" &&
          lage !== "redigera" &&
          !visaTak &&
          arTroskelAktiv(t.troskel) &&
          troskel.matcharAktiv(troskelSvar, troskelScen);
        const tlVis = troskelAktiv && troskelSvar ? { ...tl, teckenforklaring: troskelSvar.teckenforklaring } : tl;
        html += deps.teckenHtml(tlVis, namn, osakFore) + takKryss;
      }
    }
    if (fasadTand) html += deps.fasadForklaringHtml("skillnad", Boolean(skill));
    const osakerTeckenLager = osakerLagerSynligtIArbetslage(lage, ctx.hamtaVisaVattenUnder())
      ? hittaOsakerDataLager(r?.lager, tl)
      : null;
    const osakerTeckenPa =
      Boolean(osakerTeckenLager) && (kartLager.hamta(OSAKER_DATA_LAGER_ID)?.synlig ?? true);
    if (osakerTeckenPa && osakerTeckenLager) {
      html += `<div class="flode-vektortecken ar-osaker-tecken">${osakerDataTeckenHtml(osakerTeckenLager)}</div>`;
    }
    html += vektorHtml.map((x) => `<div class="flode-vektortecken">${x}</div>`).join("");
    tecken.innerHTML = `<div class="ar-tecken-huvud"><span class="ar-tecken-titel">Teckenförklaring</span><button type="button" class="ar-min-knapp" id="ar-tecken-vaxla" aria-expanded="true" aria-label="Minimera teckenförklaring" title="Minimera teckenförklaring">−</button></div><div class="ar-tecken-kropp">${html}</div>`;
  };

  // ---------- Avläsning ----------
  const markhojd = markhojdAvlasning(
    (e, n) => hamtaMarkhojd(projekt, e, n),
    (text) => {
      hojdText = kortMarkhojdText(text);
      ritaAvlasning();
    },
  );

  const ritaAvlasning = (): void => {
    const lage = ctx.hamtaLage();
    const sankaEl = el("ar-sanka");
    if (sankaHtml && lage !== "3d" && lage !== "redigera" && vektorPa.has("sankor")) {
      sankaEl.innerHTML = `<button type="button" class="ar-kort-stang" id="ar-sanka-stang" aria-label="Stäng sänkainformation" title="Stäng">×</button>${sankaHtml}`;
      sankaEl.hidden = false;
    } else {
      sankaEl.hidden = true;
      sankaEl.innerHTML = "";
    }

    el("ar-centrum-sikte").hidden = !centrumAktiv || lage === "3d";
    const avlEl = el("ar-avl");
    const vyNu = ctx.hamtaVy();
    const amneNu = ctx.hamtaAmne();
    const skissRes = synligSnabbskissForArbetslage(projekt, amneNu, lage);
    const snabbskissAvl =
      skissRes && senastePunkt ? snabbskissPunktAvlasning(skissRes, senastePunkt.e, senastePunkt.n) : null;
    renderaAvlasningElement(avlEl, {
      senasteAvl,
      vy: vyNu,
      lage,
      amne: amneNu,
      visaTak: ctx.hamtaVisaTak(),
      treDText: ctx.hamtaTreDText(),
      hojdText,
      punktEtikett: centrumAktiv ? centrumEtikett : null,
      tomText: centrumAktiv ? "Inget beräknat kartvärde i denna punkt" : null,
      snabbskissAvl,
    });
  };

  const planeraAvlasning = (e: number | null, n: number | null, kallaLage: "pekare" | "centrum" = "pekare"): void => {
    senastePunkt = e !== null && n !== null ? { e, n } : null;
    if (kallaLage === "pekare") {
      if (e !== null && n !== null) {
        centrumAktiv = false;
        centrumEtikett = null;
      } else if (centrumAktiv) {
        return;
      }
    } else if (e !== null && n !== null) {
      centrumAktiv = true;
      centrumEtikett = formateraKartcentrumEtikett(e, n);
      ctx.sattTreDText(null);
    }
    markhojd.ror(e, n);
    if (avlTimer !== null) window.clearTimeout(avlTimer);
    avlTimer = null;
    const v = ctx.hamtaVy();
    const r = ctx.hamtaResultat();
    const visaRasterAvl = ctx.hamtaLage() !== "redigera" || ctx.hamtaVisaVattenUnder();
    if (e === null || n === null || !v || !r || !visaRasterAvl) {
      avlSeq += 1;
      senasteAvl = null;
      ritaAvlasning();
      return;
    }
    const hamtaNu = (): void => {
      const nr = ++avlSeq;
      hamtaAvlasning(v.korning_id, v.skillnad_lager, e, n).then(
        (svar) => {
          if (nr === avlSeq && !ctx.arAvslutad()) {
            senasteAvl = svar;
            ritaAvlasning();
          }
        },
        () => {
          if (nr === avlSeq && !ctx.arAvslutad()) {
            senasteAvl = null;
            ritaAvlasning();
          }
        },
      );
    };
    if (kallaLage === "centrum") {
      ritaAvlasning();
      hamtaNu();
    } else {
      avlTimer = window.setTimeout(hamtaNu, 90);
    }
  };

  const tangentbordsAvlasning = skapaTangentbordsAvlasning({
    hamtaVy: () => ctx.hamtaKartaA()?.hamtaVy() ?? null,
    settVy: (nyVy) => {
      ctx.hamtaKartaA()?.settVy(nyVy);
      ctx.hamtaKartaB()?.settVy(nyVy);
      if (ctx.hamtaLage() === "redigera") ctx.planeraRitning();
    },
    meterPerPx: () => ctx.hamtaKartaA()?.meterPerPx() ?? 1,
    lasAv: (e, n) => planeraAvlasning(e, n, "centrum"),
  });

  const lasAvKartcentrum = (): void => {
    tangentbordsAvlasning.lasCentrum();
  };

  const visaSanka = (e: number, n: number): void => {
    const vy = ctx.hamtaVy();
    const lage = ctx.hamtaLage();
    if (mat.aktiv || !vy || lage === "3d" || lage === "redigera" || !vektorPa.has("sankor")) return;
    const nr = ++sankaSeq;
    lasJson<SankaSvar>(
      sankaUrl(vy.korning_id, e, n, vektorScenario(ctx.hamtaResultat()?.lager ?? [], vy, ctx.kartLageForAnalys())),
    ).then(
      (svar) => {
        if (nr !== sankaSeq || ctx.arAvslutad()) return;
        sankaHtml = sankaKortHtml(svar);
        ritaAvlasning();
      },
      () => {
        if (nr !== sankaSeq || ctx.arAvslutad()) return;
        sankaHtml = null;
        ritaAvlasning();
      },
    );
  };

  // ---------- Kartan & synkning ----------
  const rasterAv = (
    id: string,
    lp: LagerPost | null,
    synlig: boolean,
    opacitet = 0.85,
    overrideUrl?: string,
  ): RasterLager[] =>
    lp
      ? [
          {
            id,
            opacitet,
            synlig,
            kalla: {
              slag: "bild",
              url: overrideUrl ?? (ctx.hamtaVisaTak() && lp.png_med_tak ? lp.png_med_tak : lp.png),
              utbredning: lp.utbredning,
              skarpa: true,
            },
          },
        ]
      : [];

  const byggnaderFor = (lp: LagerPost | null): VyByggnad[] => {
    const info = ctx.hamtaInfo();
    const r = ctx.hamtaResultat();
    if (ctx.hamtaLage() === "redigera" && info) return deps.byggnaderMedForslag(info, t.dok);
    if (r?.byggnader && lp) {
      const sid = lp.typ === "skillnad" ? (lp.efter ?? lp.scenario) : lp.scenario;
      const p = r.byggnader.scenarier[sid];
      if (p) return p.map((x) => ({ ring: x.ring, hal: x.hal, status: x.status }));
    }
    return (info?.byggnader ?? []).map((x) => ({ ring: x.ring, hal: x.hal, status: "oforandrad" as const }));
  };

  const overfallStil = (): { synlig: boolean; opacitet: number } => {
    const l = kartLager.hamta(OVERFALL_LAGER_ID);
    return {
      synlig:
        ctx.hamtaAmne() === "vatten" &&
        osakPa.has("vatten") &&
        ctx.hamtaLage() !== "redigera" &&
        Boolean(l?.synlig),
      opacitet: l?.opacitet ?? 1,
    };
  };

  const synkaTrafikKarta = (): void => {
    const a = ctx.hamtaKartaA();
    const lage = ctx.hamtaLage();
    const amne = ctx.hamtaAmne();
    const trafikLankar = ctx.hamtaTrafikLankar();
    if (ctx.arAvslutad() || !a) return;
    if (lage === "redigera" || lage === "3d" || (amne !== "buller" && amne !== LUFT_AMNE) || trafikLankar.length === 0) {
      a.settTrafikLankar([]);
      return;
    }
    const valdaIds = new Set((ctx.hamtaBullerKontroller()?.valdaTrafikLankar() ?? []).map((v) => v.lank_id));
    const kartLankar: TrafikKartaLank[] = trafikLankar.map((l) => {
      const etikett = l.gatunamn ?? l.lank_id;
      const harAdt = l.adt_fordon_dygn !== null || l.prognos_adt_fordon_dygn !== null;
      const adtText =
        l.adt_fordon_dygn !== null
          ? `${formatera(l.adt_fordon_dygn, 0)} f/d (${trafikKallmarkeEtikett(l)})`
          : l.prognos_adt_fordon_dygn !== null
            ? `Prognos ${formatera(l.prognos_adt_fordon_dygn, 0)} f/d`
            : "ÅDT saknas (klicka för att välja/ange)";
      return {
        lank_id: l.lank_id,
        koordinater: l.koordinater,
        har_adt: harAdt,
        vald: valdaIds.has(l.lank_id),
        beskrivning: `${etikett} · ${adtText}`,
      };
    });
    a.settTrafikLankar(kartLankar);
  };

  const synkaEkologiSkrivbordKarta = (): void => {
    const a = ctx.hamtaKartaA();
    const lage = ctx.hamtaLage();
    const data = ctx.hamtaEkologiSkrivbordData();
    if (ctx.arAvslutad() || !a) return;
    if (ctx.hamtaAmne() !== "ekologi" || lage === "redigera" || lage === "3d" || !data) {
      a.settEkologiSkrivbord(null);
      return;
    }
    const lagerVal = ctx.hamtaEkologiSkrivbordLagerVal();
    const features: GeoJSON.Feature[] = [];
    const laggTill = (
      fc: GeoJSON.FeatureCollection | null | undefined,
      farg: string,
      beskriv: (props: Record<string, unknown>) => string,
    ): void => {
      if (!fc || !Array.isArray(fc.features)) return;
      for (const feat of fc.features) {
        if (!feat || !feat.geometry) continue;
        const props = (
          feat.properties && typeof feat.properties === "object" ? feat.properties : {}
        ) as Record<string, unknown>;
        features.push({
          type: "Feature",
          properties: {
            ...props,
            farg,
            beskrivning: beskriv(props),
          },
          geometry: feat.geometry,
        });
      }
    };
    if (lagerVal.skyddade_omraden) {
      laggTill(data.skyddade_omraden, "#047857", (p) => {
        const namn = String(p.namn ?? p.objekt_id ?? "Skyddat område");
        const form = String(p.skyddsform_namn ?? p.skyddsform ?? "");
        return form ? `${namn} (${form})` : namn;
      });
    }
    if (lagerVal.skogliga_varden) {
      laggTill(data.skogliga_varden, "#b45309", (p) => {
        const namn = String(p.namn ?? p.objekt_id ?? "Skogligt naturvärde");
        const kat = String(p.kategori_namn ?? p.kategori ?? "");
        return kat ? `${namn} (${kat})` : namn;
      });
    }
    if (lagerVal.vmi) {
      laggTill(data.vmi, "#0284c7", (p) => String(p.namn ?? "VMI våtmark (1981–2005)"));
    }
    if (lagerVal.publika_fynd) {
      laggTill(data.publika_fynd, "#b91c1c", (p) => {
        const art = String(p.svenskt_namn || p.vetenskapligt_namn || "Publikt artfynd");
        const rl = p.rodlistekategori ? ` · ${String(p.rodlistekategori)}` : "";
        const ar = p.ar ? ` (${String(p.ar)})` : "";
        return `${art}${rl}${ar}`;
      });
    }
    if (lagerVal.faltlager) {
      laggTill(data.faltlager?.geojson, "#6d28d9", (p) => {
        const typ = String(p.objekttyp ?? "Fältobjekt");
        const nvi = p.nvi_klass ? ` · NVI klass ${String(p.nvi_klass)}` : "";
        const extra = p.biotop ? ` · ${String(p.biotop)}` : p.tradslag ? ` · ${String(p.tradslag)}` : "";
        return `${typ}${nvi}${extra}`;
      });
    }
    a.settEkologiSkrivbord(features.length > 0 ? { type: "FeatureCollection", features } : null);
  };

  const ritaEkologiSkrivbord = (): void => {
    const plats = el("ar-ekologi-skrivbord-plats");
    if (ctx.hamtaAmne() !== "ekologi" || ctx.hamtaLage() === "redigera") {
      plats.hidden = true;
      plats.innerHTML = "";
      return;
    }
    const data = ctx.hamtaEkologiSkrivbordData();
    plats.hidden = false;
    plats.innerHTML = ekologiSkrivbordPanelHtml({
      sammanfattning: data?.sammanfattning ?? null,
      faltlager: data?.faltlager ?? null,
      faltchecklista: data?.faltchecklista ?? [],
      lagerVal: ctx.hamtaEkologiSkrivbordLagerVal(),
      laddar: ctx.hamtaEkologiSkrivbordLaddar(),
      felmeddelande: ctx.hamtaEkologiSkrivbordFel(),
      lasare: Boolean(ctx.hamtaLasare?.()),
      projektNamn: ctx.hamtaInfo()?.namn ?? projekt,
    });
  };

  const synkaKarta = (): void => {
    const a = ctx.hamtaKartaA();
    const info = ctx.hamtaInfo();
    const bas = ctx.hamtaBas();
    if (ctx.arAvslutad() || !a || !info || !bas) return;
    const r = ctx.hamtaResultat();
    const vy = ctx.hamtaVy();
    const lage = ctx.hamtaLage();
    const amne = ctx.hamtaAmne();
    const visaTak = ctx.hamtaVisaTak();
    const visaVattenUnder = ctx.hamtaVisaVattenUnder();
    const basLagerListan = ctx.hamtaBasLagerListan();
    const overfall = ctx.hamtaOverfall();
    const fore = lagerPost(r, vy?.fore_lager ?? null);
    const efter = lagerPost(r, vy?.efter_lager ?? null);
    const skill = lagerPost(r, vy?.skillnad_lager ?? null);
    const delat = lage === "svep" && Boolean(fore && efter);

    let visad: LagerPost | null = null;
    let rasterOpacitet = ctx.hamtaRasterOpacitet();
    if (lage === "nulage" || lage === "svep") visad = fore;
    else if (lage === "efter") visad = efter;
    else if (lage === "skillnad") visad = skill;
    else if (lage === "redigera" && visaVattenUnder) {
      visad = fore;
      rasterOpacitet = 0.45;
    }

    const tidStegUrl =
      amne === "vatten" && tidsserie && tidTillstand.aktivtSteg !== null && lage !== "3d" && lage !== "skillnad"
        ? tidsserie.tidssteg[tidTillstand.aktivtSteg]?.png_url
        : undefined;
    const troskelBildUrl = troskel.hamtaBildUrl(visaTak, tidStegUrl);
    const troskelEfterUrl = troskel.hamtaEfterBildUrl(delat, visaTak, tidStegUrl);
    const ekologi = ctx.hamtaEkologi();
    const ekoLagerVal = ctx.hamtaEkoLagerVal();
    let ekoOverrideUrl: string | undefined;
    let ekoOverrideUtbredning: Utbredning | undefined;
    if (amne === "ekologi" && ekologi?.lager && lage !== "3d" && lage !== "redigera") {
      const ref =
        ekoLagerVal === "kansighet"
          ? lage === "nulage" || lage === "svep"
            ? ekologi.lager.kansighet_fore
            : lage === "efter"
              ? ekologi.lager.kansighet_efter ?? ekologi.lager.kansighet_fore
              : ekologi.lager.kansighet_skillnad ?? ekologi.lager.kansighet_fore
          : !visad
            ? lage === "nulage" || lage === "svep"
              ? ekologi.lager.stromtathet_fore
              : lage === "efter"
                ? ekologi.lager.stromtathet_efter ?? ekologi.lager.stromtathet_fore
                : ekologi.lager.stromtathet_skillnad ?? ekologi.lager.stromtathet_fore
            : null;
      if (ref?.lager_id) {
        const hittad = lagerPost(r, ref.lager_id);
        if (hittad) visad = hittad;
      }
      if (ref?.png && (!visad || visad.id !== ref.lager_id)) {
        ekoOverrideUrl = ref.png;
        ekoOverrideUtbredning = ref.utbredning;
      }
    }
    const bullerVisad = amne === "buller" ? ctx.hamtaAktivtBullerlager() : null;
    const varmeVisad = amne === "mikroklimat" ? ctx.hamtaAktivtVarmelager() : null;
    const snabbskissVisad = synligSnabbskissForArbetslage(projekt, amne, lage);
    const ovan: RasterLager[] =
      lage === "3d"
        ? []
        : snabbskissVisad
          ? [snabbskissRasterLager(snabbskissVisad)]
          : bullerVisad && lage !== "redigera"
          ? [
              {
                id: "res:visad",
                opacitet: rasterOpacitet,
                synlig: true,
                kalla: { slag: "bild", url: bullerVisad.png, utbredning: bullerVisad.utbredning, skarpa: true },
              },
            ]
          : varmeVisad && lage !== "redigera"
            ? [
                {
                  id: "res:visad",
                  opacitet: rasterOpacitet,
                  synlig: true,
                  kalla: { slag: "bild", url: varmeVisad.png, utbredning: varmeVisad.utbredning, skarpa: true },
                },
              ]
            : !visad && ekoOverrideUrl && ekoOverrideUtbredning
              ? [
                  {
                    id: "res:visad",
                    opacitet: rasterOpacitet,
                    synlig: true,
                    kalla: { slag: "bild", url: ekoOverrideUrl, utbredning: ekoOverrideUtbredning, skarpa: true },
                  },
                ]
              : rasterAv("res:visad", visad, true, rasterOpacitet, ekoOverrideUrl ?? tidStegUrl ?? troskelBildUrl);

    // Rött osäkerhetsraster (`osaker_data`) läggs automatiskt påslaget ovanpå analyslagret när det finns
    // (inklusive i redigera-läge när underlag är aktiverat).
    const osakerVisad = osakerLagerSynligtIArbetslage(lage, visaVattenUnder)
      ? hittaOsakerDataLager(r?.lager, visad)
      : null;
    const osakBef = kartLager.hamta(OSAKER_DATA_LAGER_ID);
    const harOsakerFore = Boolean(osakBef?.data?.finns);
    const harOsakerNu = Boolean(osakerVisad);
    if (harOsakerNu) {
      if (!osakBef) {
        kartLager.registrera({
          id: OSAKER_DATA_LAGER_ID,
          grupp: "resultat",
          namn: "Osäker data (rött raster)",
          synlig: true,
          opacitet: 1,
          data: { finns: true },
        });
      } else {
        osakBef.data = { ...(osakBef.data ?? {}), finns: true };
      }
    } else if (osakBef) {
      osakBef.data = { ...(osakBef.data ?? {}), finns: false };
    }
    const osakerSynlig = harOsakerNu && (kartLager.hamta(OSAKER_DATA_LAGER_ID)?.synlig ?? true);
    const ovanMedOsaker: RasterLager[] =
      osakerSynlig && osakerVisad
        ? [
            ...ovan,
            {
              id: "res:osaker_data",
              opacitet: 1,
              synlig: true,
              kalla: { slag: "bild", url: osakerVisad.png, utbredning: osakerVisad.utbredning, skarpa: true },
            },
          ]
        : ovan;
    bas.synka = () => ctx.hamtaKartaA()?.settLager([...ctx.hamtaBasLagerListan(), ...ovanMedOsaker]);
    bas.synka();
    if (harOsakerNu !== harOsakerFore) ctx.ritaSkiktPanel();

    const medVarden = lage !== "3d" && lage !== "redigera" && visaTak && Boolean(visad?.png_med_tak);
    const byggStil = bas.byggnadStil();
    const bStil = { synlig: byggStil.synlig, opacitet: medVarden ? byggStil.opacitet * 0.25 : byggStil.opacitet };
    a.settByggnadStil(bStil);
    a.settPlanStil(bas.planStil());
    a.settOverfall(overfall);
    a.settOverfallStil(overfallStil());
    const poly = r?.projekt_avgransning?.polygon_3011 ?? info.avgransning_polygon_3011 ?? null;
    a.settProjektPolygon(poly);
    a.settByggnader(byggnaderFor(lage === "svep" ? fore : visad));

    const notis =
      lage === "skillnad" && !skill && Boolean(fore) && !vy?.lage_idag
        ? "Ingen skillnad för det här lagret: välj Nuläge eller Efter"
        : lage !== "3d" && lage !== "redigera" && !visaTak && visad?.tak_maskat
          ? "Ljusgrå yta: tak, inte mark"
          : null;
    a.settNotis(null);
    const notisEl = el("ar-notis");
    notisEl.hidden = !notis;
    notisEl.textContent = notis ?? "";

    // Visa underlagsreglaget i Redigera förslag när nulägeslager finns (domänkorrekt etikett, U5d)
    const vattenUnderBar = el("ar-vattenunder");
    vattenUnderBar.hidden = lage !== "redigera" || !fore;
    el("ar-vatten-under-text").textContent = underlagEtikettForAmne(amne);
    el("ar-flode-under-rad").hidden = amne !== "vatten" || !ctx.tillgangligaVektorer().includes("flodesvagar");

    el("ar-b").hidden = !delat;
    el("ar-svep-rad").hidden = !delat;
    let b = ctx.hamtaKartaB();
    if (delat) {
      if (!b) {
        b = deps.skapaKartmotor(el("ar-b"), a.hamtaVy());
        b.onVyAndrad = () => {
          const nuB = ctx.hamtaKartaB();
          if (nuB) ctx.hamtaKartaA()?.settVy(nuB.hamtaVy());
        };
        b.onMarkor = planeraAvlasning;
        ctx.sattKartaB(b);
      }
      const osakerEfter = hittaOsakerDataLager(r?.lager, efter);
      const efterOvan = [
        ...rasterAv("res:efter", efter, true, rasterOpacitet, troskelEfterUrl),
        ...(osakerEfter && (kartLager.hamta(OSAKER_DATA_LAGER_ID)?.synlig ?? true)
          ? [
              {
                id: "res:osaker_data_efter",
                opacitet: 1,
                synlig: true,
                kalla: { slag: "bild" as const, url: osakerEfter.png, utbredning: osakerEfter.utbredning, skarpa: true },
              },
            ]
          : []),
      ];
      b.settLager([...basLagerListan, ...efterOvan]);
      b.settByggnadStil(bStil);
      b.settOverfall(overfall);
      b.settOverfallStil(overfallStil());
      b.settProjektPolygon(poly);
      b.settByggnader(byggnaderFor(efter));
      b.settMatLinje(mat.linje());
      el("ar-b").style.clipPath = `inset(0 0 0 ${Math.round(ctx.hamtaSvep() * 1000) / 10}%)`;
    } else if (b) {
      b.avsluta();
      ctx.sattKartaB(null);
      b = null;
    }

    if (lage !== "redigera") {
      a.settRit(deps.TOM_RITVY);
      a.settSkarv(null, false);
    }
    ctx.synkaMatOchBullerLinje();
    const sekLinje =
      sektion.linje()?.punkter.map((p) => [p.x, p.y] as [number, number]) ??
      (sektion.punkter.length >= 2 ? sektion.punkterSomPar() : null);
    a.settSektionLinje(sekLinje);
    b?.settSektionLinje(sekLinje);
    ctx.sattVektorer();
    synkaTrafikKarta();
    synkaEkologiSkrivbordKarta();
    ritaTecken();
    ritaAvlasning();
    ctx.ritaVaxel();
    ctx.ritaRegnOchKor();
    troskel.ritaPanel();
    ritaBottenDock();
    ctx.hamtaVy3d()?.uppdatera?.();
    ctx.hamtaVy3dDock()?.uppdatera?.();
    if (vektorPa.size > 0 || (lage === "redigera" && ctx.hamtaVisaFlodeUnder())) void ctx.laddaVektorer();
    void troskel.ladda();
  };

  const korLuftSkissNu = async (): Promise<void> => {
    const bullerKontroller = ctx.hamtaBullerKontroller();
    const valda = bullerKontroller?.valdaTrafikLankar() ?? [];
    const tLage = bullerKontroller?.trafikLage() ?? "nulage";
    if (valda.length === 0) {
      ctx.sattLuftSkissState({
        fel: ctx.hamtaTrafikSaknas?.() ?? "Välj minst en väglänk på kartan (eller under Buller) innan du kör luftskiss.",
      });
      ctx.ritaAnalysPanel();
      return;
    }
    const vagsegment: Array<Record<string, unknown>> = [];
    for (const lank of valda) {
      const etikett = lank.gatunamn ?? lank.lank_id;
      const adt = effektivAdtForLank(lank, tLage);
      if (adt === null || !Number.isFinite(adt) || adt < 0) {
        ctx.sattLuftSkissState({
          fel: `ÅDT saknas för "${etikett}" — ange ÅDT under Buller eller välj en länk med ÅDT.`,
        });
        ctx.ritaAnalysPanel();
        return;
      }
      if (lank.hastighet_km_h === null || !Number.isFinite(lank.hastighet_km_h) || lank.hastighet_km_h <= 0) {
        ctx.sattLuftSkissState({
          fel: `Skyltad hastighet saknas för "${etikett}" — ange hastighet (km/h).`,
        });
        ctx.ritaAnalysPanel();
        return;
      }
      if (lank.andel_tung_pct === null || !Number.isFinite(lank.andel_tung_pct)) {
        ctx.sattLuftSkissState({
          fel: `Andel tung trafik saknas för "${etikett}" — ange tung andel (%).`,
        });
        ctx.ritaAnalysPanel();
        return;
      }
      vagsegment.push({
        id: lank.lank_id,
        gatunamn: etikett,
        koordinater: lank.koordinater,
        adt_fordon_dygn: adt,
        hastighet_km_h: lank.hastighet_km_h,
        andel_tung_pct: lank.andel_tung_pct,
      });
    }
    const luftEmissionsVal = ctx.hamtaLuftEmissionsVal();
    const luftEmissionText = ctx.hamtaLuftEmissionText();
    const luftEmissionFormat = ctx.hamtaLuftEmissionFormat();
    if (luftEmissionsVal.lage === "egen_tabell" && !luftEmissionText) {
      ctx.sattLuftSkissState({
        fel: "Välj en emissionsfaktortabell (.csv eller .toml) eller växla till publikt skiss-schablonset.",
      });
      ctx.ritaAnalysPanel();
      return;
    }
    if (luftEmissionsVal.lage === "skiss_schablon" && !luftEmissionsVal.schablonBekraftad) {
      ctx.sattLuftSkissState({
        fel: "Bekräfta aktivt val av publikt skiss-schablonset innan du kör luftskiss.",
      });
      ctx.ritaAnalysPanel();
      return;
    }
    const nr = ++luftSkissSeq;
    ctx.sattLuftSkissState({ laddar: true, fel: null, vantText: null });
    ctx.ritaAnalysPanel();
    luftSkissAvbryt?.abort();
    const ctrl = (luftSkissAvbryt = new AbortController());
    try {
      const payload: Record<string, unknown> = {
        omrade_id: projekt,
        vagsegment,
        ...(luftEmissionsVal.lage === "skiss_schablon"
          ? { anvand_skiss_schablon: true }
          : luftEmissionFormat === "toml"
            ? { emissionsfaktorer_toml: luftEmissionText }
            : { emissionsfaktorer_csv: luftEmissionText }),
      };
      // 503 (alla platser upptagna) ger nya försök med "väntar på ledig plats"; tidsgräns och Avbryt (W8).
      const svar = await korAnalys(
        (signal) =>
          lasJson<LuftSkissAnalysSvar>("/api/analys/luft_skiss", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
            signal,
          }),
        {
          signal: ctrl.signal,
          vidVantan: (text) => {
            if (nr !== luftSkissSeq || ctx.arAvslutad()) return;
            ctx.sattLuftSkissState({ vantText: text });
            ctx.ritaAnalysPanel();
          },
        },
      );
      if (nr !== luftSkissSeq || ctx.arAvslutad()) return;
      ctx.sattLuftSkissState({ svar, fel: null });
    } catch (e) {
      if (nr !== luftSkissSeq || ctx.arAvslutad()) return;
      ctx.sattLuftSkissState({ fel: e instanceof Error ? e.message : String(e) });
    } finally {
      if (nr === luftSkissSeq && !ctx.arAvslutad()) {
        ctx.sattLuftSkissState({ laddar: false, vantText: null });
        ctx.ritaAnalysPanel();
        ctx.ritaSkiktPanel();
      }
    }
  };

  // ---------- Hovring i sektions-SVG:n & klick/drag i hydrografen ----------
  const bottenDockEl = el("ar-botten-dock");
  const uppdateraSektionHovring = (clientX: number): void => {
    if (!sektionData) return;
    const svgEl = bottenDockEl.querySelector<SVGSVGElement>("[data-sektion-svg] svg");
    if (!svgEl) return;
    const rect = svgEl.getBoundingClientRect();
    if (rect.width <= 0) return;
    const viewBredd = svgEl.viewBox?.baseVal?.width || 720;
    const svgX = ((clientX - rect.left) / rect.width) * viewBredd;
    const idx = indexFranSvgX(sektionData, svgX, viewBredd);
    if (idx === null || idx === sektionAktivIndex) return;
    sektionAktivIndex = idx;
    const avl = avlasningVidIndex(sektionData, idx);
    if (avl) {
      ctx.hamtaKartaA()?.settSektionMarkor([avl.e, avl.n]);
      ctx.hamtaKartaB()?.settSektionMarkor([avl.e, avl.n]);
      const avlEl = bottenDockEl.querySelector<HTMLElement>("#ar-sektion-avl");
      if (avlEl) {
        avlEl.textContent = `Avstånd ${avl.avstandText} · Mark ${avl.markForeText} · Djup ${avl.djupForeText}${sektionData.har_efter ? ` → ${avl.djupEfterText}` : ""} · Vattenyta ${avl.vattenYtaForeText}`;
      }
    }
    const svgWrap = bottenDockEl.querySelector<HTMLElement>("[data-sektion-svg]");
    if (svgWrap) {
      svgWrap.innerHTML = ritaSektionSvg(sektionData, {
        bredd: 720,
        hojd: 176,
        aktivIndex: sektionAktivIndex,
        visaFore: true,
        visaEfter: sektionData.har_efter,
      });
    }
  };

  let hydroDrar = false;
  const hoppaHydrograf = (clientX: number): void => {
    if (!tidsserie || tidsserie.tidssteg.length === 0) return;
    const svgEl = bottenDockEl.querySelector<SVGSVGElement>("[data-tid-hydrograf] svg");
    if (!svgEl) return;
    const rect = svgEl.getBoundingClientRect();
    if (rect.width <= 0) return;
    const viewBredd = svgEl.viewBox?.baseVal?.width || 320;
    const svgX = ((clientX - rect.left) / rect.width) * viewBredd;
    const tidMin = tidMinFranSvgX(svgX, viewBredd, tidsserie.slut_tid_min);
    const steg = narmasteStegForTid(tidsserie, tidMin);
    if (steg === null) return;
    stoppaTidTimer();
    tidTillstand = { ...tidTillstand, spelar: false, aktivtSteg: steg };
    synkaKarta();
    ritaBottenDock();
  };

  lyssna(bottenDockEl, "mousemove", (h) => {
    const me = h as MouseEvent;
    if (hydroDrar) {
      hoppaHydrograf(me.clientX);
      return;
    }
    if ((me.target as Element).closest("[data-sektion-svg]")) {
      uppdateraSektionHovring(me.clientX);
    }
  });
  lyssna(bottenDockEl, "mouseleave", () => {
    hydroDrar = false;
    if (sektionAktivIndex !== null && sektionData) {
      sektionAktivIndex = null;
      ctx.hamtaKartaA()?.settSektionMarkor(null);
      ctx.hamtaKartaB()?.settSektionMarkor(null);
      ritaBottenDock();
    }
  });
  lyssna(bottenDockEl, "mousedown", (h) => {
    const me = h as MouseEvent;
    if ((me.target as Element).closest("[data-tid-hydrograf]")) {
      hydroDrar = true;
      hoppaHydrograf(me.clientX);
    }
  });
  window.addEventListener(
    "mouseup",
    () => {
      hydroDrar = false;
    },
    { signal: ac.signal },
  );

  const hanteraDockKlick = (m: HTMLElement): boolean => {
    if (m.dataset.dockFlik) {
      dockFlik = m.dataset.dockFlik as "tid" | "sektion";
      ritaBottenDock();
      return true;
    }
    if (m.dataset.sektionHandling) {
      const handling = m.dataset.sektionHandling;
      if (handling === "stang") stangSektion();
      else if (handling === "svg" && sektionData) {
        const svg = ritaSektionSvg(sektionData, {
          bredd: 900,
          hojd: 240,
          visaFore: true,
          visaEfter: sektionData.har_efter,
        });
        laddaNerFil(svg, `sektion-${projekt}.svg`, "image/svg+xml;charset=utf-8");
      } else if (handling === "csv" && sektionData) {
        laddaNerFil(sektionTillCsv(sektionData), `sektion-${projekt}.csv`, "text/csv;charset=utf-8");
      }
      return true;
    }
    if (m.dataset.tidHandling && tidsserie) {
      const handling = m.dataset.tidHandling;
      if (handling === "spela") {
        const skaSpela = !tidTillstand.spelar;
        tidTillstand = {
          ...tidTillstand,
          spelar: skaSpela,
          aktivtSteg: skaSpela && tidTillstand.aktivtSteg === null ? 0 : tidTillstand.aktivtSteg,
        };
        uppdateraTidSpelning();
      } else if (handling === "hastighet") {
        tidTillstand = { ...tidTillstand, hastighet: tidTillstand.hastighet === 1 ? 2 : 1 };
        if (tidTillstand.spelar) uppdateraTidSpelning();
      } else if (handling === "topp") {
        stoppaTidTimer();
        tidTillstand = hoppaTillTopp(tidsserie, tidTillstand);
      } else if (handling === "maxdjup") {
        stoppaTidTimer();
        tidTillstand = tillMaxdjup(tidTillstand);
      }
      synkaKarta();
      ritaBottenDock();
      return true;
    }
    return false;
  };

  const hanteraTidSliderInput = (s: HTMLInputElement): boolean => {
    if (s.dataset.tidSlider !== undefined && tidsserie) {
      stoppaTidTimer();
      const idx = Math.min(tidsserie.tidssteg.length - 1, Math.max(0, Math.round(Number(s.value))));
      tidTillstand = { ...tidTillstand, spelar: false, aktivtSteg: idx };
      synkaKarta();
      ritaBottenDock();
      return true;
    }
    return false;
  };

  return {
    uppdateraSkalstock,
    laddaNerFil,
    stoppaTidTimer,
    ritaBottenDock,
    stangSektion,
    sattSektionTillstand: (patch) => {
      if (patch.data !== undefined) sektionData = patch.data;
      if (patch.laddar !== undefined) sektionLaddar = patch.laddar;
      if (patch.fel !== undefined) sektionFel = patch.fel;
      if (patch.aktivIndex !== undefined) sektionAktivIndex = patch.aktivIndex;
      if (patch.dockFlik !== undefined) dockFlik = patch.dockFlik;
    },
    hamtaSektionSeq: () => sektionSeq,
    okaSektionSeq: () => ++sektionSeq,
    hamtaSektionData: () => sektionData,
    laddaTidsserie,
    ritaTecken,
    ritaAvlasning,
    planeraAvlasning,
    lasAvKartcentrum,
    stegPil: (tangent, finsteg = false) => {
      tangentbordsAvlasning.stegPil(tangent, finsteg);
    },
    rensaCentrumAvlasning: () => {
      if (!centrumAktiv) return false;
      centrumAktiv = false;
      centrumEtikett = null;
      senasteAvl = null;
      hojdText = null;
      ritaAvlasning();
      return true;
    },
    rensaSanka: () => {
      sankaHtml = null;
      ritaAvlasning();
    },
    visaSanka,
    synkaKarta,
    synkaTrafikKarta,
    synkaEkologiSkrivbordKarta,
    ritaEkologiSkrivbord,
    korLuftSkissNu,
    avbrytLuftSkiss: () => luftSkissAvbryt?.abort(),
    hanteraDockKlick,
    hanteraTidSliderInput,
    avsluta: () => {
      luftSkissAvbryt?.abort();
      markhojd.avsluta();
      stoppaTidTimer();
      if (avlTimer !== null) window.clearTimeout(avlTimer);
    },
  };
}
