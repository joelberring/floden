/*
 * Tröskelläge (Etapp 1C) samt händelsehantering för regn-, förlust- och solinställningar i arbetsytan.
 * Inga direkta webbläsar-/WebGL-beroenden: fullt importbar direkt i Node 24.
 */
import { lasJson } from "../api.ts";
import type { ResultatSvar } from "../fragor-typer.ts";
import { fordrojd } from "../karta/fordrojning.ts";
import type { ArbetsLage } from "../kartforklaring.ts";
import type { ProjektVy } from "../types.ts";
import { lagerPost, type ResultatAmne } from "./arbetsyta-hjalp.ts";
import {
  medRegnForval,
  tolkaRegnTal,
  valideraForlustVal,
  valideraRegnVal,
  type Berakningstyp,
  type EgetRegnLage,
  type ForlustProfilId,
  type JordartId,
  type RegnForvalId,
  type RegnTyp,
} from "./regnval.ts";
import {
  formateraKlockslagUtc,
  STANDARD_KLOCKSLAG_UTC,
  valideraSolVal,
  type SolBrukstid,
  type SolDatumForval,
  type SolLage,
} from "./solval.ts";
import { aktuellForlust, lasAvtappning, sparaTillstand, type FlodeTillstand } from "./tillstand.ts";
import {
  arTroskelAktiv,
  tolkaTroskelCm,
  troskelAnalysUrl,
  troskelMinDjupM,
  troskelPanelHtml,
  valideraTroskelVal,
  type TroskelAnalysSvar,
} from "./troskelval.ts";

export interface TroskelKontext {
  projekt: string;
  t: FlodeTillstand;
  el: <T extends HTMLElement>(id: string) => T;
  arAvslutad: () => boolean;
  hamtaAmne: () => ResultatAmne;
  hamtaLage: () => ArbetsLage;
  hamtaVy: () => ProjektVy | null;
  hamtaResultat: () => ResultatSvar | undefined;
  harEfter: () => boolean;
  synkaKarta: () => void;
}

export interface TroskelKontroller {
  aktivtMal(): { korningId: string; scenario: "fore" | "efter"; scenarioEtikett: string } | null;
  cacheNyckel(korningId: string, scenario: "fore" | "efter"): string;
  matcharAktiv(svar: TroskelAnalysSvar | null, scenario: "fore" | "efter"): boolean;
  hamtaSvar(): TroskelAnalysSvar | null;
  hamtaFel(): string | null;
  hamtaBildUrl(visaTak: boolean, tidStegUrl: string | undefined): string | undefined;
  hamtaEfterBildUrl(delat: boolean, visaTak: boolean, tidStegUrl: string | undefined): string | undefined;
  ritaPanel(): void;
  ladda(): Promise<void>;
  sattCm(cm: number): void;
  sattMaskLage(maskLage: "klasser" | "varningsmask"): void;
  sattTaMedIRapport(pa: boolean): void;
  hanteraEgetInput(varde: string): void;
  hanteraEgetChange(varde: string): void;
  avsluta(): void;
}

export function skapaTroskelKontroller(ctx: TroskelKontext): TroskelKontroller {
  const { projekt, t, el } = ctx;
  let egetText = String(t.troskel.minDjupCm);
  let fel: string | null = valideraTroskelVal(t.troskel);
  let svar: TroskelAnalysSvar | null = null;
  let efterSvar: TroskelAnalysSvar | null = null;
  let laddar = false;
  let apiFel: string | null = null;
  let senasteNyckel: string | null = null;
  let ctrl: AbortController | null = null;
  let seq = 0;
  const cache = new Map<string, TroskelAnalysSvar>();

  const aktivtMal = (): { korningId: string; scenario: "fore" | "efter"; scenarioEtikett: string } | null => {
    const amne = ctx.hamtaAmne();
    const vy = ctx.hamtaVy();
    const r = ctx.hamtaResultat();
    const lage = ctx.hamtaLage();
    if (amne !== "vatten" || !vy || !r || lage === "3d" || lage === "redigera" || lage === "skillnad") {
      return null;
    }
    const scenario: "fore" | "efter" = lage === "efter" && ctx.harEfter() ? "efter" : "fore";
    const lp = lagerPost(r, scenario === "efter" ? vy.efter_lager : vy.fore_lager);
    if (!lp || lp.roll !== "max_djup" || lp.typ === "skillnad") return null;
    return {
      korningId: vy.korning_id,
      scenario,
      scenarioEtikett: scenario === "efter" ? "Efter" : "Nuläge",
    };
  };

  const cacheNyckel = (korningId: string, scenario: "fore" | "efter"): string =>
    `${projekt}|${korningId}|${scenario}|${troskelMinDjupM(t.troskel)}|${t.troskel.maskLage}`;

  const matcharAktiv = (s: TroskelAnalysSvar | null, scenario: "fore" | "efter"): boolean => {
    const vy = ctx.hamtaVy();
    if (!s || !vy) return false;
    return (
      s.korning_id === vy.korning_id &&
      s.scenario === scenario &&
      Math.abs(s.min_djup_m - troskelMinDjupM(t.troskel)) < 1e-6 &&
      s.mask_lage === t.troskel.maskLage
    );
  };

  const ritaPanel = (): void => {
    const plats = el("ar-troskel-plats");
    const mal = aktivtMal();
    if (!mal) {
      plats.hidden = true;
      plats.innerHTML = "";
      return;
    }
    const aktivtFokus = document.activeElement instanceof HTMLInputElement && document.activeElement.id === "ar-troskel-eget";
    const selStart = aktivtFokus ? (document.activeElement as HTMLInputElement).selectionStart : null;
    const selEnd = aktivtFokus ? (document.activeElement as HTMLInputElement).selectionEnd : null;
    plats.hidden = false;
    plats.innerHTML = troskelPanelHtml({
      val: t.troskel,
      egetText,
      fel,
      svar: matcharAktiv(svar, mal.scenario) ? svar : null,
      laddar,
      apiFel,
      scenarioEtikett: mal.scenarioEtikett,
    });
    if (aktivtFokus) {
      const inp = plats.querySelector<HTMLInputElement>("#ar-troskel-eget");
      if (inp) {
        inp.focus();
        if (selStart !== null && selEnd !== null) inp.setSelectionRange(selStart, selEnd);
      }
    }
  };

  const ladda = async (): Promise<void> => {
    const mal = aktivtMal();
    if (!mal || fel !== null) {
      ctrl?.abort();
      ctrl = null;
      senasteNyckel = null;
      svar = null;
      efterSvar = null;
      laddar = false;
      apiFel = null;
      ritaPanel();
      return;
    }
    const nyckel = cacheNyckel(mal.korningId, mal.scenario);
    const skaHamtaEfter = ctx.hamtaLage() === "svep" && ctx.harEfter() && arTroskelAktiv(t.troskel);
    const efterNyckel = skaHamtaEfter ? cacheNyckel(mal.korningId, "efter") : null;
    const cachad = cache.get(nyckel) ?? null;
    const cachadEfter = efterNyckel ? (cache.get(efterNyckel) ?? null) : null;
    if (cachad && (!skaHamtaEfter || cachadEfter)) {
      senasteNyckel = nyckel;
      svar = cachad;
      efterSvar = cachadEfter;
      laddar = false;
      apiFel = null;
      ritaPanel();
      return;
    }
    if (senasteNyckel === nyckel && laddar && (!skaHamtaEfter || cachadEfter)) {
      return;
    }
    ctrl?.abort();
    const nyCtrl = new AbortController();
    ctrl = nyCtrl;
    senasteNyckel = nyckel;
    laddar = true;
    apiFel = null;
    const nr = ++seq;
    ritaPanel();
    const minDjupM = troskelMinDjupM(t.troskel);
    try {
      const [huvudSvar, extraEfter] = await Promise.all([
        cachad
          ? Promise.resolve(cachad)
          : lasJson<TroskelAnalysSvar>(
              troskelAnalysUrl({
                projekt,
                korningId: mal.korningId,
                scenario: mal.scenario,
                minDjupM,
                maskLage: t.troskel.maskLage,
              }),
              { signal: nyCtrl.signal },
            ),
        skaHamtaEfter && efterNyckel
          ? cachadEfter
            ? Promise.resolve(cachadEfter)
            : lasJson<TroskelAnalysSvar>(
                troskelAnalysUrl({
                  projekt,
                  korningId: mal.korningId,
                  scenario: "efter",
                  minDjupM,
                  maskLage: t.troskel.maskLage,
                }),
                { signal: nyCtrl.signal },
              ).catch(() => null)
          : Promise.resolve(null),
      ]);
      if (ctx.arAvslutad() || nr !== seq || nyCtrl.signal.aborted) return;
      cache.set(nyckel, huvudSvar);
      if (efterNyckel && extraEfter) cache.set(efterNyckel, extraEfter);
      svar = huvudSvar;
      efterSvar = extraEfter;
      laddar = false;
      apiFel = null;
      ritaPanel();
      ctx.synkaKarta();
    } catch (e) {
      if (ctx.arAvslutad() || nr !== seq || nyCtrl.signal.aborted) return;
      laddar = false;
      svar = null;
      efterSvar = null;
      apiFel = e instanceof Error ? e.message : String(e);
      ritaPanel();
    }
  };

  const planeraEget = fordrojd(() => {
    const res = tolkaTroskelCm(egetText);
    fel = res.fel;
    if (res.cm !== null && res.cm !== t.troskel.minDjupCm) {
      t.troskel = { ...t.troskel, minDjupCm: res.cm };
      sparaTillstand(t);
      ctx.synkaKarta();
    } else {
      ritaPanel();
    }
  }, 260);

  return {
    aktivtMal,
    cacheNyckel,
    matcharAktiv,
    hamtaSvar: () => svar,
    hamtaFel: () => fel,
    hamtaBildUrl: (visaTak, tidStegUrl) => {
      const malNu = aktivtMal();
      const cacheSvar =
        malNu && arTroskelAktiv(t.troskel) && !visaTak && !tidStegUrl && fel === null
          ? (cache.get(cacheNyckel(malNu.korningId, malNu.scenario)) ?? null)
          : null;
      return cacheSvar?.bild_url;
    },
    hamtaEfterBildUrl: (delat, visaTak, tidStegUrl) => {
      const malNu = aktivtMal();
      return delat && malNu && arTroskelAktiv(t.troskel) && !visaTak && !tidStegUrl && fel === null
        ? (cache.get(cacheNyckel(malNu.korningId, "efter"))?.bild_url ??
          (matcharAktiv(efterSvar, "efter") ? efterSvar?.bild_url : undefined))
        : undefined;
    },
    ritaPanel,
    ladda,
    sattCm: (cm) => {
      if (!Number.isFinite(cm)) return;
      t.troskel = { ...t.troskel, minDjupCm: Math.round(cm) };
      egetText = String(t.troskel.minDjupCm);
      fel = valideraTroskelVal(t.troskel);
      sparaTillstand(t);
      ctx.synkaKarta();
    },
    sattMaskLage: (maskLage) => {
      t.troskel = { ...t.troskel, maskLage };
      sparaTillstand(t);
      ctx.synkaKarta();
    },
    sattTaMedIRapport: (pa) => {
      t.troskel = { ...t.troskel, taMedIRapport: pa };
      sparaTillstand(t);
      ritaPanel();
    },
    hanteraEgetInput: (varde) => {
      egetText = varde;
      planeraEget();
    },
    hanteraEgetChange: (varde) => {
      egetText = varde;
      const res = tolkaTroskelCm(varde);
      fel = res.fel;
      if (res.cm !== null) {
        t.troskel = { ...t.troskel, minDjupCm: res.cm };
        egetText = String(res.cm);
        sparaTillstand(t);
        ctx.synkaKarta();
      } else {
        ritaPanel();
      }
    },
    avsluta: () => {
      ctrl?.abort();
    },
  };
}

export interface RegnSolHandelseKontext {
  t: FlodeTillstand;
  rot: HTMLElement;
  troskel: TroskelKontroller;
  sattRegnFel: (v: string | null) => void;
  sattForlustFel: (v: string | null) => void;
  sattAvtappningFel: (v: boolean) => void;
  sattSolFel: (v: string | null) => void;
  ritaRegnOchKor: () => void;
  ritaAnalysPanel: () => void;
}

/** Hanterar klick på regn-, förlust-, tröskel- och solkontroller. Returnerar sant om händelsen hanterades. */
export function hanteraRegnForlustSolKlick(m: HTMLElement, ctx: RegnSolHandelseKontext): boolean {
  const { t } = ctx;
  if (m.dataset.forlustProfil) {
    const profil = m.dataset.forlustProfil as ForlustProfilId;
    t.forlust = { ...aktuellForlust(t), profil };
    if (profil !== "eget") ctx.sattAvtappningFel(false);
    ctx.sattForlustFel(valideraForlustVal(t.forlust, t.skyfallMetod));
    sparaTillstand(t);
    ctx.ritaRegnOchKor();
    return true;
  }
  if (m.dataset.troskelCm) {
    ctx.troskel.sattCm(Number(m.dataset.troskelCm));
    return true;
  }
  if (m.dataset.troskelLage) {
    ctx.troskel.sattMaskLage(m.dataset.troskelLage === "varningsmask" ? "varningsmask" : "klasser");
    return true;
  }
  if (m.dataset.regnBerakningstyp) {
    t.regn = { ...t.regn, berakningstyp: m.dataset.regnBerakningstyp as Berakningstyp };
    ctx.sattRegnFel(valideraRegnVal(t.regn));
    sparaTillstand(t);
    ctx.ritaRegnOchKor();
    return true;
  }
  if (m.dataset.regnRegntyp) {
    t.regn = { ...t.regn, regntyp: m.dataset.regnRegntyp as RegnTyp };
    ctx.sattRegnFel(valideraRegnVal(t.regn));
    sparaTillstand(t);
    ctx.ritaRegnOchKor();
    return true;
  }
  if (m.dataset.solLage) {
    const nyttLage = m.dataset.solLage as SolLage;
    t.sol = {
      ...t.sol,
      klockslag_utc: nyttLage === "skuggmask" ? (t.sol.klockslag_utc ?? STANDARD_KLOCKSLAG_UTC) : null,
    };
    ctx.sattSolFel(valideraSolVal(t.sol));
    sparaTillstand(t);
    ctx.ritaAnalysPanel();
    ctx.ritaRegnOchKor();
    return true;
  }
  if (m.dataset.solDatum) {
    t.sol = { ...t.sol, datumForval: m.dataset.solDatum as SolDatumForval };
    ctx.sattSolFel(valideraSolVal(t.sol));
    sparaTillstand(t);
    ctx.ritaAnalysPanel();
    ctx.ritaRegnOchKor();
    return true;
  }
  if (m.dataset.solBrukstid) {
    t.sol = { ...t.sol, brukstid: m.dataset.solBrukstid as SolBrukstid };
    ctx.sattSolFel(valideraSolVal(t.sol));
    sparaTillstand(t);
    ctx.ritaAnalysPanel();
    ctx.ritaRegnOchKor();
    return true;
  }
  if (m.dataset.regnForval) {
    t.regn = medRegnForval(t.regn, m.dataset.regnForval as RegnForvalId);
    ctx.sattRegnFel(valideraRegnVal(t.regn));
    sparaTillstand(t);
    ctx.ritaRegnOchKor();
    return true;
  }
  if (m.dataset.regnEget) {
    t.regn = { ...t.regn, forval: "eget", egetLage: m.dataset.regnEget as EgetRegnLage };
    ctx.sattRegnFel(valideraRegnVal(t.regn));
    sparaTillstand(t);
    ctx.ritaRegnOchKor();
    return true;
  }
  return false;
}

/** Hanterar input på sol-klockslag och eget tröskeldjup. Returnerar sant om händelsen hanterades. */
export function hanteraRegnForlustSolInput(s: HTMLInputElement, ctx: RegnSolHandelseKontext): boolean {
  if (s.dataset.solKlockslag !== undefined) {
    const ut = ctx.rot.querySelector<HTMLElement>("[data-sol-klockslag-ut]");
    const v = Number(s.value);
    if (ut && Number.isFinite(v)) ut.textContent = formateraKlockslagUtc(v);
    return true;
  }
  if (s.dataset.troskelEget !== undefined) {
    ctx.troskel.hanteraEgetInput(s.value);
    return true;
  }
  return false;
}

/** Hanterar change på regn-, förlust-, tröskel- och solfält. Returnerar sant om händelsen hanterades. */
export function hanteraRegnForlustSolChange(
  m: HTMLInputElement | HTMLSelectElement,
  ctx: RegnSolHandelseKontext,
): boolean {
  const { t } = ctx;
  if (m.dataset.solKlockslag !== undefined) {
    const v = Number(m.value);
    t.sol = { ...t.sol, klockslag_utc: Number.isFinite(v) ? v : STANDARD_KLOCKSLAG_UTC };
    const fel = valideraSolVal(t.sol);
    ctx.sattSolFel(fel);
    if (!fel) sparaTillstand(t);
    ctx.ritaAnalysPanel();
    ctx.ritaRegnOchKor();
    return true;
  }
  if (m.dataset.solKryss) {
    const k = m.dataset.solKryss;
    const checked = (m as HTMLInputElement).checked;
    if (k === "sammanhangande") t.sol = { ...t.sol, sammanhangande: checked };
    else if (k === "inkludera_vsc") t.sol = { ...t.sol, inkludera_vsc: checked };
    ctx.sattSolFel(valideraSolVal(t.sol));
    sparaTillstand(t);
    ctx.ritaAnalysPanel();
    ctx.ritaRegnOchKor();
    return true;
  }
  if (m.dataset.solFalt === "egetDatumIso") {
    t.sol = { ...t.sol, datumForval: "eget", egetDatumIso: m.value.trim() };
    const fel = valideraSolVal(t.sol);
    ctx.sattSolFel(fel);
    if (!fel) sparaTillstand(t);
    ctx.ritaAnalysPanel();
    ctx.ritaRegnOchKor();
    return true;
  }
  if (m.dataset.forlustKryss) {
    const k = m.dataset.forlustKryss;
    const checked = (m as HTMLInputElement).checked;
    const nuF = aktuellForlust(t);
    if (k === "infiltrationAktiv") t.forlust = { ...nuF, infiltrationAktiv: checked };
    else if (k === "hog_markfukt") t.forlust = { ...nuF, hog_markfukt: checked };
    else if (k === "tjale") t.forlust = { ...nuF, tjale: checked };
    ctx.sattForlustFel(valideraForlustVal(aktuellForlust(t), t.skyfallMetod));
    sparaTillstand(t);
    ctx.ritaRegnOchKor();
    return true;
  }
  if (m.dataset.forlustFalt) {
    const k = m.dataset.forlustFalt;
    const nuF = aktuellForlust(t);
    if (k === "jordart") {
      t.forlust = { ...nuF, jordart: m.value as JordartId };
    } else if (k === "initial_mm") {
      t.forlust = { ...nuF, initial_mm: tolkaRegnTal(m.value) };
    }
    const fel = valideraForlustVal(aktuellForlust(t), t.skyfallMetod);
    ctx.sattForlustFel(fel);
    if (!fel) sparaTillstand(t);
    ctx.ritaRegnOchKor();
    return true;
  }
  if (m.dataset.troskelRapport !== undefined) {
    ctx.troskel.sattTaMedIRapport((m as HTMLInputElement).checked);
    return true;
  }
  if (m.dataset.troskelEget !== undefined) {
    ctx.troskel.hanteraEgetChange(m.value);
    return true;
  }
  if (m.dataset.regnFalt) {
    const k = m.dataset.regnFalt;
    if (k === "avtappning") {
      const res = lasAvtappning(m.value);
      ctx.sattAvtappningFel(!res.ok);
      if (res.ok) {
        t.avtappning = res.varde;
        t.forlust = { ...aktuellForlust(t), profil: "eget" };
        sparaTillstand(t);
      }
    } else {
      const v = tolkaRegnTal(m.value);
      if (k === "regn_mm") t.regn = { ...t.regn, regn_mm: v };
      else if (k === "aterkomsttid_ar") t.regn = { ...t.regn, aterkomsttid_ar: v };
      else if (k === "varaktighet_min") t.regn = { ...t.regn, varaktighet_min: v };
      else if (k === "klimatfaktor") t.regn = { ...t.regn, klimatfaktor: v };
      const fel = valideraRegnVal(t.regn);
      ctx.sattRegnFel(fel);
      if (!fel) sparaTillstand(t);
    }
    ctx.ritaRegnOchKor();
    return true;
  }
  return false;
}
