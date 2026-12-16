/*
 * Redigerings- och ritkontroller för Steg 2 · Karta & analys (arbetsyta):
 * ritverktyg, verktygsknappar, numerisk CAD-inmatning, figurpanel, skarvar,
 * GeoJSON-import, sparade förslag och kortkommandon.
 * Inga direkta webbläsar-/WebGL-beroenden: fullt importbar direkt i Node 24.
 */
import { andraFalt, etikettFor, faltFor, hojdlage, lutningFranHornhojder, tolkaTal } from "../karta/egenskaper.ts";
import { infogaPunkter } from "../karta/formedit.ts";
import { btaUppskattning, yta, type Punkt } from "../karta/geom.ts";
import type { Kontroll, ProjektInfo, ScenarioPost } from "../karta/kartapi.ts";
import type { Kartmotor, RitVy, VyByggnad } from "../karta/kartmotor.ts";
import { langd } from "../karta/linje.ts";
import type { PlanDok } from "../karta/plandok.ts";
import type { Meddelande, Ritverktyg, Verktyg } from "../karta/ritverktyg.ts";
import {
  fyndUtbredning,
  skarvFigurer,
  skarvPanelHtml,
  tillampaAtgard,
  utfallText,
  type AtgardSvar,
  type Skarvar,
} from "../karta/skarv.ts";
import {
  bindningAv,
  LAGRINGSNYCKEL,
  lasTangenter,
  medBindning,
  sparaTangenter,
  type Kommando,
} from "../karta/tangenter.ts";
import type { ArbetsLage } from "../kartforklaring.ts";
import { esc } from "../sidor.ts";
import {
  aktiveraRollLager,
  FIGURFARG,
  hjalpText,
  TAL0,
  TAL1,
  TAL2,
  TAKHJALP,
  tillampaCadInmatning,
  type FriYtaRoll,
  type HuvudVerktyg,
} from "./arbetsyta-hjalp.ts";
import { faltHtml, markSnabbHtml, sparadeListaHtml, tangenterTabellHtml } from "./arbetsyta-html.ts";
import type { BullerKontroller } from "./bullerflik.ts";
import type { CadBimKontroller } from "./cadbim.ts";
import { tolkaFil } from "./filimport.ts";
import { beraknaMarkvolym, forslagInfoHtml, markvolymText, sparStatus, type HusUppgift } from "./forslagtext.ts";
import type { MatVerktyg } from "./matverktyg.ts";
import { cadMattHtml, type CadInmatningsLage } from "./panelhtml.ts";
import type { SektionVerktyg } from "./sektion.ts";
import { rensaEfterSnabbskiss } from "./snabbskiss.ts";
import {
  forslagKropp,
  FORVALD_TAKFORM,
  sparaTillstand,
  takformFran,
  type FlodeTillstand,
} from "./tillstand.ts";

export interface RedigeraDeps {
  arGrovPekare: () => boolean;
  TOM_RITVY: RitVy;
  FORVALD_HOJD_M: number;
  byggnaderMedForslag: (info: ProjektInfo, dok: PlanDok) => VyByggnad[];
  skapaRitverktyg: (
    dok: PlanDok,
    byggnader: Array<{ id: string; ring: Punkt[]; hal: Punkt[][]; hojd_m: number }>,
    callbacks: {
      meterPerPx: () => number;
      meddela: (m: Meddelande | null) => void;
      figurSkapad: (id: string) => void;
      husSkapat: () => void;
    },
    referenser: Array<{ id: string; punkter: Punkt[]; sluten: boolean }>,
  ) => Ritverktyg;
  sparaScenario: (
    projekt: string,
    namn: string,
    kropp: ReturnType<typeof forslagKropp>,
    slug?: string,
  ) => Promise<{ slug: string; namn: string }>;
  bytScenarioNamn: (projekt: string, slug: string, namn: string) => Promise<{ slug?: string; namn: string }>;
  kontrolleraAndringar: (projekt: string, kropp: ReturnType<typeof forslagKropp>) => Promise<Kontroll>;
  listaScenarier: (projekt: string) => Promise<{ scenarier: ScenarioPost[] }>;
  hamtaScenario: (
    projekt: string,
    slug: string,
  ) => Promise<{
    slug: string;
    namn: string;
    andringar: Parameters<PlanDok["fran"]>[0];
    fria_andringar?: Parameters<PlanDok["fran"]>[0];
    ritlager?: Parameters<PlanDok["fran"]>[1];
  }>;
  taBortScenario: (projekt: string, slug: string) => Promise<unknown>;
  foreslaSkarvatgard: (projekt: string, kropp: ReturnType<typeof forslagKropp>) => Promise<AtgardSvar>;
}

export interface RedigeraKontext {
  projekt: string;
  rot: HTMLElement;
  t: FlodeTillstand;
  ac: AbortController;
  mat: MatVerktyg;
  sektion: SektionVerktyg;
  el: <T extends HTMLElement>(id: string) => T;
  lyssna: (m: HTMLElement, typ: string, f: (h: Event) => void) => void;
  arAvslutad: () => boolean;
  hamtaLage: () => ArbetsLage;
  hamtaInfo: () => ProjektInfo | null;
  hamtaKartaA: () => Kartmotor | null;
  hamtaBullerKontroller: () => BullerKontroller | null;
  cadBimKontroller: CadBimKontroller;
  visaHjalp: () => void;
  ritaRegnOchKor: () => void;
  planera3d: () => void;
  onEfterSnabbskissRensad?: () => void;
  deps: RedigeraDeps;
}

export interface RedigeraKontroller {
  hamtaVerktyg(): Ritverktyg | null;
  hamtaMeddelande(): Meddelande | null;
  hamtaVerktygHjalpText(): string;
  planeraRitning(): void;
  planeraKontroll(): void;
  sparaNu(): Promise<boolean>;
  ritaSparade(): void;
  lasSparade(): Promise<void>;
  initieraVerktyg(info: ProjektInfo): Promise<void>;
  hanteraKlick(m: HTMLElement): boolean;
  hanteraInput(s: HTMLInputElement): boolean;
  hanteraChange(m: HTMLInputElement | HTMLSelectElement): boolean;
  avsluta(): void;
}

export function skapaRedigeraKontroller(ctx: RedigeraKontext): RedigeraKontroller {
  const { projekt, rot, t, ac, mat, sektion, el, lyssna, deps } = ctx;

  // Numerisk CAD-inmatning i ritläget
  let cadOppen = false;
  let cadLage: CadInmatningsLage = "sweref";
  let cadManuelltLage = false;
  let cadLangdText = "";
  let cadBaringText = "";
  let cadEText = "";
  let cadNText = "";
  let cadFel: string | null = null;
  let cadNyckel = "";

  // Redigeringstillstånd (Ritverktyg, kontroll, sparande)
  let verktyg: Ritverktyg | null = null;
  let huvudVal: HuvudVerktyg = "valj";
  let friYtaRoll: FriYtaRoll = "hardgjort";
  let kontroll: Kontroll | null = null;
  let kontrollFel: string | null = null;
  let meddelande: Meddelande | null = null;
  let sparFel: string | null = null;
  let sparat = "";
  let sparar = false;
  let sparTid: string | null = null;
  let kontrollTimer: number | null = null;
  let ritaBegard = 0;
  let skarvar: Skarvar | null = null;
  let skarvForslag: AtgardSvar | null = null;
  let skarvForslagNr = -1;
  let skarvForeslar = false;
  let skarvFel: string | null = null;
  let skarvMeddelande: string | null = null;
  let skarvTillampad = false;
  let sparKo: Promise<void> = Promise.resolve();
  let scenarier: ScenarioPost[] = [];
  let listFel: string | null = null;
  let figurNyckel = "";
  let faltFel: { nyckel: string; text: string } | null = null;

  const knapp = (sel: string): HTMLButtonElement | null => rot.querySelector<HTMLButtonElement>(sel);
  const klockslag = (d: Date): string =>
    `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  const nyckelNu = (): string =>
    JSON.stringify(forslagKropp(t.dok, t.takform)) + (el<HTMLInputElement>("ar-namn").value.trim() || "Mitt förslag");

  const planeraRitning = (): void => {
    if (ritaBegard || ctx.hamtaLage() !== "redigera") return;
    ritaBegard = window.requestAnimationFrame(() => {
      ritaBegard = 0;
      uppdateraRit();
    });
  };

  const uppdateraVerktygKnappar = (): void => {
    if (!verktyg) return;
    const v = verktyg;
    const aktivRoll = t.dok.lagerAv(t.dok.aktivtLager)?.roll;
    if (v.verktyg === "valj") huvudVal = "valj";
    else if (v.verktyg === "hus") huvudVal = "hus";
    else if (v.verktyg === "yta" && aktivRoll === "mark") huvudVal = "mark";
    else if (
      v.verktyg === "yta" &&
      (aktivRoll === "hardgjort" || aktivRoll === "vegetation" || aktivRoll === "vatten")
    ) {
      huvudVal = "friyta";
      friYtaRoll = aktivRoll;
    } else if (v.verktyg === "linje" && aktivRoll === "brytlinje") huvudVal = "mur";
    else if (v.verktyg === "linje" && aktivRoll === "oppning") huvudVal = "oppning";

    for (const hv of ["valj", "hus", "mark", "mur", "oppning", "friyta"] as const) {
      const pa =
        hv === "valj"
          ? v.verktyg === "valj"
          : hv === "hus"
            ? v.verktyg === "hus"
            : hv === "mark"
              ? v.verktyg === "yta" && huvudVal === "mark"
              : hv === "friyta"
                ? v.verktyg === "yta" && huvudVal === "friyta"
                : hv === "mur"
                  ? v.verktyg === "linje" && huvudVal === "mur"
                  : v.verktyg === "linje" && huvudVal === "oppning";
      knapp(`[data-hv="${hv}"]`)?.setAttribute("aria-pressed", String(pa));
    }
    const friYtaBar = el("ar-friyta-roller");
    friYtaBar.hidden = !(v.verktyg === "yta" && huvudVal === "friyta");
    for (const rKnapp of Array.from(friYtaBar.querySelectorAll<HTMLButtonElement>("[data-friyta-roll]"))) {
      rKnapp.setAttribute("aria-pressed", String(rKnapp.dataset.friytaRoll === friYtaRoll));
    }
    for (const fv of ["laggtill", "tabort", "klipp", "ihop"] as const) {
      for (const bKnapp of Array.from(rot.querySelectorAll<HTMLButtonElement>(`[data-v="${fv}"]`))) {
        bKnapp.setAttribute("aria-pressed", String(v.verktyg === fv));
      }
    }
    knapp('[data-v="fast"]')?.setAttribute("aria-pressed", String(v.fastPa));
    knapp('[data-v="rat"]')?.setAttribute("aria-pressed", String(v.ratVinkel));
    knapp('[data-v="foljkant"]')?.setAttribute("aria-pressed", String(v.foljKant));
    const bort = knapp('[data-v="bort"]');
    if (bort) bort.disabled = !v.val && !v.linje.val;
    for (const k of ["vand", "forenkla"]) {
      for (const bKnapp of Array.from(rot.querySelectorAll<HTMLButtonElement>(`[data-v="${k}"]`))) {
        bKnapp.disabled = !v.linje.val;
      }
    }
    const ritar = v.utkast.length > 0 || v.linje.utkast.length > 0;
    el("ar-rit-kontroller").hidden = !ritar;
    const avb = knapp('[data-v="avbryt"]');
    if (avb) avb.disabled = !ritar;
    const angra = knapp('[data-v="angra"]');
    if (angra) angra.disabled = !t.dok.kanAngra();
    const goraOm = knapp('[data-v="goraom"]');
    if (goraOm) goraOm.disabled = !t.dok.kanGoraOm();
    ctx.visaHjalp();
  };

  const ritaSparStatus = (): void => {
    const st = sparStatus({
      antal: t.dok.tillAndringar().length + t.dok.figurer.size,
      likaSomSparat: nyckelNu() === sparat,
      sparatNamn: t.scenario?.namn ?? null,
      tid: sparTid,
      giltig: kontroll ? kontroll.giltig : null,
      kontrollFel,
      sparFel,
      sparar,
    });
    const rad = el("ar-sparstatus");
    rad.textContent = st.text;
    rad.className = `flode-liten flode-sparstatus ${st.typ === "fel" || st.typ === "ogiltigt" || st.typ === "sparat" ? st.typ : "flode-dampad"}`;
    rad.setAttribute("role", st.typ === "fel" ? "alert" : "status");
    el<HTMLButtonElement>("ar-spara").disabled = sparar;
    ctx.ritaRegnOchKor();
  };

  const infoHtml = (): string => {
    const info = ctx.hamtaInfo();
    if (!verktyg || !info) return "";
    const val = verktyg.val;
    let hus: HusUppgift | null = null;
    if (val?.ny) {
      const ring = verktyg.ringAv(val);
      const h = verktyg.hojdAv(val);
      const k = kontroll?.hus.find((x) => x.andring_id === val.id);
      hus = {
        yta_m2: k?.yta_m2 ?? (ring ? yta(ring) : 0),
        vaningar: k?.vaningar ?? Math.max(1, Math.round((h ?? 0) / info.vaningshojd_m)),
        bta_m2: k?.bta_m2 ?? (h !== null && ring ? btaUppskattning(yta(ring), h, info.vaningshojd_m) : 0),
      };
    }
    const antal = t.dok.tillAndringar().length + t.dok.figurer.size;
    return forslagInfoHtml({
      antal,
      hus,
      kontrollFel,
      fel: kontroll?.fel ?? [],
      varningar: (kontroll?.varningar ?? []).filter(
        (v) => !(kontroll?.skarvar && /sänka vid skarven|sänkor till \(lista/.test(v)),
      ),
      information: kontroll?.information ?? [],
      sparFel,
      sparatSom: t.scenario && antal > 0 && kontroll?.giltig ? t.scenario.namn : null,
    });
  };

  const ritaSkarv = (): void => {
    const skarvRot = el("ar-skarv");
    const html = skarvPanelHtml({
      skarvar,
      vantar: kontroll === null && !t.dok.tom(),
      foreslar: skarvForeslar,
      forslag: skarvForslag,
      fel: skarvFel,
      meddelande: skarvMeddelande,
    });
    if (skarvRot.innerHTML === html) return;
    skarvRot.innerHTML = html;
    skarvRot.hidden = html === "";
  };

  const uppdateraFigurPanel = (): void => {
    const figurRot = el("ar-figur");
    const figurFalt = el("ar-figur-falt");
    const markSnabbPlats = el("ar-mark-snabb-plats");
    if (!verktyg) {
      figurRot.hidden = true;
      return;
    }
    const f = verktyg.linje.figur(verktyg.linje.val);
    if (!f) {
      figurRot.hidden = true;
      el("ar-linje-kontext").hidden = true;
      figurNyckel = "";
      return;
    }
    const lager = t.dok.lagerForFigur(f);
    const roll = lager?.roll ?? "mark";
    const falt = faltFor(roll, f.egenskaper);
    const pk = verktyg.linje.punkterAv(f);
    const vald = verktyg.linje.valdPunkt;
    const z = vald !== null ? pk[vald]?.z : undefined;
    const nyckel = JSON.stringify([f.id, f.egenskaper, faltFel, vald, z, pk.length]);
    figurRot.hidden = false;
    el("ar-linje-kontext").hidden = f.typ !== "linje";
    el("ar-figur-rubrik").textContent =
      roll === "mark" ? "Markhöjning / sänkning" : `${etikettFor(roll, f.egenskaper, f.typ)} (${lager?.namn ?? f.lager})`;

    if (roll === "mark") {
      const nuDelta = typeof f.egenskaper["delta_m"] === "number" ? (f.egenskaper["delta_m"] as number) : null;
      markSnabbPlats.innerHTML = markSnabbHtml(nuDelta);
    } else {
      markSnabbPlats.innerHTML = "";
    }

    const langdText = f.typ === "linje" ? `Längd ${TAL1.format(langd(pk))} m. ` : `Yta ${TAL0.format(yta(pk))} m². `;
    const hornInfo =
      roll === "mark" && vald !== null
        ? `<div class="flode-falt"><label for="ar-f-hornhojd">Höjd på hörn ${TAL0.format(vald + 1)}</label><input type="text" inputmode="decimal" id="ar-f-hornhojd" data-nyckel="hornhojd" value="${z === undefined ? "" : esc(TAL2.format(z))}" /> <span class="flode-dampad">m RH 2000</span></div>`
        : "";
    if (document.activeElement && figurFalt.contains(document.activeElement) && nyckel === figurNyckel) return;
    figurNyckel = nyckel;
    const aktivId =
      document.activeElement instanceof HTMLElement && figurFalt.contains(document.activeElement)
        ? document.activeElement.id
        : "";
    figurFalt.innerHTML =
      falt.map((x) => faltHtml(x, faltFel?.nyckel === x.nyckel ? faltFel.text : undefined)).join("") + hornInfo;
    if (aktivId) figurFalt.querySelector<HTMLElement>(`#${aktivId}`)?.focus();
    el("ar-figur-info").textContent = `${langdText}Servern kontrollerar värdena när förslaget sparas.`;
  };

  const uppdateraCadPanel = (tvinga = false): void => {
    const plats = el("ar-cad-plats");
    const ritarAktivt =
      ctx.hamtaLage() === "redigera" &&
      Boolean(verktyg && (verktyg.verktyg === "hus" || verktyg.verktyg === "linje" || verktyg.verktyg === "yta"));
    if (!ritarAktivt || !verktyg) {
      plats.hidden = true;
      plats.innerHTML = "";
      cadNyckel = "";
      cadFel = null;
      return;
    }
    const utkast = verktyg.verktyg === "hus" ? verktyg.utkast : verktyg.linje.utkast;
    const antalPunkter = utkast.length;
    const senastePunkt = verktyg.sistaUtkastPunkt();
    if (!cadManuelltLage) {
      cadLage = antalPunkter > 0 ? "matt" : "sweref";
    }
    const nyckel = JSON.stringify([
      verktyg.verktyg,
      cadOppen,
      cadLage,
      antalPunkter,
      senastePunkt?.x ?? null,
      senastePunkt?.y ?? null,
      cadFel,
    ]);
    plats.hidden = false;
    if (!tvinga && nyckel === cadNyckel) return;
    const aktivId =
      document.activeElement instanceof HTMLElement && plats.contains(document.activeElement)
        ? document.activeElement.id
        : "";
    cadNyckel = nyckel;
    plats.innerHTML = cadMattHtml({
      synlig: true,
      oppen: cadOppen,
      lage: cadLage,
      antalPunkter,
      senastePunkt,
      langdText: cadLangdText,
      baringText: cadBaringText,
      eText: cadEText,
      nText: cadNText,
      fel: cadFel,
    });
    if (aktivId) plats.querySelector<HTMLElement>(`#${aktivId}`)?.focus();
  };

  const uppdateraRedigeraPanel = (): void => {
    const info = ctx.hamtaInfo();
    if (!verktyg || !info) return;
    uppdateraCadPanel();
    const hojdFalt = el<HTMLInputElement>("ar-hojd");
    const takFalt = el<HTMLSelectElement>("ar-tak");
    const husKort = el("ar-hus-kort");
    const val = verktyg.val;
    const hjalp = el("ar-hojd-hjalp");
    const atgarder = el("ar-hus-atgarder");
    const rivKnapp = el<HTMLButtonElement>("ar-riv-knapp");
    if (!val) {
      husKort.hidden = true;
      atgarder.hidden = true;
      hojdFalt.disabled = true;
      takFalt.disabled = true;
      if (document.activeElement !== hojdFalt) hojdFalt.value = "";
      hjalp.textContent = "";
    } else {
      husKort.hidden = false;
      const h = verktyg.hojdAv(val);
      const riven = t.dok.bort.has(val.id);
      atgarder.hidden = val.ny;
      if (!val.ny) {
        rivKnapp.textContent = riven ? "Ångra rivning" : "Riv byggnad";
        rivKnapp.setAttribute("aria-pressed", String(riven));
      }
      hojdFalt.disabled = riven;
      if (document.activeElement !== hojdFalt) hojdFalt.value = h === null ? "" : String(Math.round(h * 100) / 100);
      takFalt.disabled = !val.ny;
      takFalt.value = (val.ny ? t.takform.get(val.id) : null) ?? FORVALD_TAKFORM;
      const tak = val.ny ? (t.takform.get(val.id) ?? FORVALD_TAKFORM) : FORVALD_TAKFORM;
      hjalp.textContent = val.ny
        ? `Högst ${TAL0.format(info.hojd_max_m)} m.${TAKHJALP[tak] ? ` ${TAKHJALP[tak]}` : ""}`
        : `Befintlig byggnad${riven ? ", riven" : ""}.`;
    }
    el("ar-info").innerHTML = infoHtml();
    const markYtor = Array.from(t.dok.figurer.values())
      .filter((fg) => fg.typ === "yta")
      .map((fg) => ({
        roll: t.dok.lagerForFigur(fg)?.roll,
        punkter: fg.punkter,
        egenskaper: fg.egenskaper,
      }));
    const volText = markvolymText(beraknaMarkvolym(markYtor));
    const volEl = el("ar-markvolym");
    volEl.textContent = volText;
    volEl.hidden = volText === "";
    ritaSparStatus();
    ritaSkarv();
    uppdateraFigurPanel();
  };

  const uppdateraRit = (): void => {
    const a = ctx.hamtaKartaA();
    const info = ctx.hamtaInfo();
    if (!a || !verktyg || !info || ctx.hamtaLage() !== "redigera") return;
    const v = verktyg;
    const dok = t.dok;
    const hus: RitVy["hus"] = [];
    for (const h of dok.ny.values()) {
      if (dok.arSynligt(h)) {
        const drag = v.dragRing;
        hus.push({
          id: h.id,
          ring: drag && drag.id === h.id ? drag.ring : h.ring,
          vald: Boolean(v.val?.ny && v.val.id === h.id),
          slag: "ny",
        });
      }
    }
    if (v.val && !v.val.ny) {
      const bHus = info.byggnader.find((x) => x.id === v.val?.id);
      if (bHus) {
        hus.push({
          id: bHus.id,
          ring: bHus.ring.map(([x, y]) => ({ x, y })),
          vald: true,
          slag: dok.bort.has(bHus.id) ? "bort" : "andrad",
        });
      }
    }
    let horn: Punkt[] = [];
    let mitt: Punkt[] = [];
    if (v.val?.ny && v.verktyg !== "hus") {
      const ring = v.ringAv(v.val);
      if (ring) {
        horn = ring;
        if (v.verktyg === "laggtill" || v.verktyg === "valj") mitt = infogaPunkter(ring).map((m) => m.at);
      }
    }
    const figurer: NonNullable<RitVy["figurer"]> = v.linje.synliga().map((g) => {
      const l = dok.lagerForFigur(g);
      return {
        id: g.id,
        typ: g.typ,
        punkter: v.linje.punkterAv(g),
        vald: v.linje.val === g.id || v.linje.ihopForsta === g.id,
        roll: l?.roll ?? "mark",
        farg: l?.stil.linje ?? l?.stil.fyllning ?? FIGURFARG[l?.roll ?? "mark"] ?? "#111111",
      };
    });
    const valdFigur = v.linje.figur(v.linje.val);
    if (valdFigur && dok.arFigurRedigerbar(valdFigur) && v.verktyg !== "linje" && v.verktyg !== "yta") {
      const pk = v.linje.punkterAv(valdFigur);
      horn = pk;
      if (v.verktyg === "laggtill" || v.verktyg === "valj") {
        const n = valdFigur.typ === "yta" ? pk.length : pk.length - 1;
        mitt = Array.from({ length: n }, (_, i) => {
          const pA = pk[i] as Punkt;
          const pB = pk[(i + 1) % pk.length] as Punkt;
          return { x: (pA.x + pB.x) / 2, y: (pA.y + pB.y) / 2 };
        });
      }
    }
    const ritar = v.verktyg === "hus" || v.verktyg === "linje" || v.verktyg === "yta";
    a.settRit({
      ...deps.TOM_RITVY,
      hus,
      figurer,
      foljForhand: v.linje.foljForhand ?? [],
      brytlinjer: (info.brytlinjer ?? []).map((br) =>
        br.koordinater.map(([x, y]) => ({ x: x as number, y: y as number })),
      ),
      utkast: v.verktyg === "hus" ? v.utkast : v.linje.utkast,
      mark: ritar ? v.mark : null,
      fast: v.fast
        ? {
            at: v.fast.at,
            slag:
              ({ hornpunkt: "hörn", skarning: "skärning", kant: "kant" } as Record<string, string>)[v.fast.typ] ??
              "fäst",
          }
        : null,
      lasLinje: v.lasLinje,
      horn,
      mitt,
      etikett: v.ritText(),
      valdPunkt: v.linje.valdPunkt,
    });
    a.settSkarv(skarvFigurer(skarvar, a.meterPerPx()), kontroll === null && skarvar !== null);
    a.settMarkorstil(mat.aktiv ? "crosshair" : v.verktyg === "valj" ? (v.drar ? "grabbing" : "") : "crosshair");
    a.settByggnader(deps.byggnaderMedForslag(info, dok));
    uppdateraVerktygKnappar();
    uppdateraRedigeraPanel();
  };

  const spara = async (kropp: ReturnType<typeof forslagKropp>): Promise<void> => {
    const namnFalt = el<HTMLInputElement>("ar-namn");
    const namn = (namnFalt.value.trim() || "Mitt förslag").trim();
    const nyckel = JSON.stringify(kropp) + namn;
    if (nyckel === sparat) return;
    sparar = true;
    ritaSparStatus();
    try {
      const gammal = t.scenario;
      let d = await deps.sparaScenario(projekt, gammal ? gammal.namn : namn, kropp, gammal?.slug);
      if (gammal && gammal.namn !== namn) {
        const bytt = await deps.bytScenarioNamn(projekt, gammal.slug, namn);
        d = { slug: bytt.slug ?? d.slug, namn: bytt.namn };
      }
      t.scenario = { slug: d.slug, namn: d.namn };
      t.namn = namnFalt.value.trim();
      sparat = nyckel;
      sparFel = null;
      sparTid = klockslag(new Date());
      sparaTillstand(t);
      ctx.cadBimKontroller.uppdateraKontext();
      void lasSparade();
    } catch (e) {
      sparFel = e instanceof Error ? e.message : String(e);
    }
    sparar = false;
    ritaSparStatus();
  };

  const kontrolleraOchSpara = async (): Promise<void> => {
    const kropp = forslagKropp(t.dok, t.takform);
    if (t.dok.tom()) {
      kontroll = null;
      kontrollFel = null;
      skarvar = null;
      skarvForslag = null;
      planeraRitning();
      ctx.ritaRegnOchKor();
      return;
    }
    try {
      kontroll = await deps.kontrolleraAndringar(projekt, kropp);
      kontrollFel = null;
      skarvar = kontroll.skarvar ?? null;
      if (skarvTillampad) {
        skarvTillampad = false;
        skarvMeddelande = `Åtgärden är tillämpad. Kontrollen efter åtgärden: ${utfallText({ antal: skarvar?.antal ?? 0, tillkommande_volym_m3: skarvar?.tillkommande_volym_m3 ?? 0 })}.`;
      }
    } catch (e) {
      kontroll = null;
      kontrollFel = e instanceof Error ? e.message : String(e);
      skarvar = null;
    }
    if (ctx.arAvslutad()) return;
    ritaSparStatus();
    if (kontroll?.giltig) {
      sparKo = sparKo.then(() => spara(forslagKropp(t.dok, t.takform)));
      await sparKo;
    }
    planeraRitning();
  };

  const planeraKontroll = (): void => {
    if (kontrollTimer !== null) window.clearTimeout(kontrollTimer);
    kontrollTimer = window.setTimeout(() => void kontrolleraOchSpara(), 250);
    planeraRitning();
  };

  const sparaNu = async (): Promise<boolean> => {
    if (kontrollTimer !== null) window.clearTimeout(kontrollTimer);
    kontrollTimer = null;
    if (t.dok.tom()) {
      // Ett tomt förslag sparas inte; det senast sparade får inte räknas i dess ställe (W13).
      ritaSparStatus();
      return false;
    }
    const namnFalt = el<HTMLInputElement>("ar-namn");
    if (!namnFalt.value.trim()) {
      namnFalt.value = "Mitt förslag";
      t.namn = "Mitt förslag";
      sparaTillstand(t);
    }
    sparFel = null;
    await sparKo;
    await kontrolleraOchSpara();
    return !sparFel && kontroll?.giltig === true && Boolean(t.scenario);
  };

  const ritaSparade = (): void => {
    el("ar-sparade").innerHTML = sparadeListaHtml(scenarier, t.scenario?.slug, listFel);
  };

  const lasSparade = async (): Promise<void> => {
    try {
      scenarier = (await deps.listaScenarier(projekt)).scenarier;
    } catch {
      /* Behåll befintlig lista. */
    }
    if (!ctx.arAvslutad()) ritaSparade();
  };

  const oppnaScenario = async (slug: string): Promise<void> => {
    const d = await deps.hamtaScenario(projekt, slug);
    if (ctx.arAvslutad()) return;
    t.takform = takformFran(d.andringar);
    verktyg?.markera(null);
    t.dok.fran(d.fria_andringar ?? d.andringar, d.ritlager);
    t.scenario = { slug: d.slug, namn: d.namn };
    t.namn = d.namn;
    el<HTMLInputElement>("ar-namn").value = d.namn;
    sparat = JSON.stringify(forslagKropp(t.dok, t.takform)) + d.namn;
    sparaTillstand(t);
    if (rensaEfterSnabbskiss(projekt)) ctx.onEfterSnabbskissRensad?.();
    ritaSparade();
    ctx.ritaRegnOchKor();
    ctx.hamtaBullerKontroller()?.uppdateraKontext();
    ctx.cadBimKontroller.uppdateraKontext();
  };

  // GeoJSON-filimport
  el<HTMLInputElement>("ar-fil").addEventListener(
    "change",
    () => {
      const filFalt = el<HTMLInputElement>("ar-fil");
      const fil = filFalt.files?.[0];
      filFalt.value = "";
      if (!fil) return;
      void fil.text().then((text) => {
        const res = tolkaFil(text);
        if (res.slag === "fel") meddelande = { typ: "fel", text: res.text };
        else if (res.slag === "forslag") {
          t.takform = takformFran(res.andringar);
          t.dok.fran(res.andringar, { kontrakt: "floden-ritlager/v1", objekt: [] });
          meddelande = { typ: "info", text: `Läste in ${res.andringar.length} ändringar ur förslagsfilen.` };
        } else {
          const roller = ctx.hamtaInfo()?.ritlager?.roller ?? [];
          t.dok.grupp("fil", () => {
            if (res.hus.length > 0) {
              aktiveraRollLager(t.dok, "byggnad", roller);
              for (const h of res.hus) t.dok.laggTillHus(h.ring, h.hojd_m ?? deps.FORVALD_HOJD_M);
            }
            for (const l of res.linjer) {
              aktiveraRollLager(t.dok, l.roll, roller);
              const lid = t.dok.aktivtLager;
              if (lid) t.dok.laggTillFigur("linje", l.punkter, lid, l.egenskaper);
            }
            for (const y of res.ytor) {
              aktiveraRollLager(t.dok, y.roll, roller);
              const lid = t.dok.aktivtLager;
              if (lid) t.dok.laggTillFigur("yta", y.ring, lid, y.egenskaper);
            }
          });
          meddelande = { typ: "info", text: `Läste in ${res.sammanfattning.text}.` };
        }
        ctx.visaHjalp();
        planeraKontroll();
      });
    },
    { signal: ac.signal },
  );

  // Skarvar
  el("ar-skarv").addEventListener(
    "click",
    (h) => {
      const k = (h.target as Element).closest<HTMLElement>("[data-skarv],[data-skarv-fynd]");
      const info = ctx.hamtaInfo();
      if (!k || !info) return;
      if (k.dataset.skarvFynd) {
        const f = skarvar?.fynd.find((x) => String(x.nr) === k.dataset.skarvFynd);
        if (f) ctx.hamtaKartaA()?.anpassa(fyndUtbredning(f));
        return;
      }
      const vad = k.dataset.skarv;
      if (vad === "avbryt") {
        skarvForslag = null;
        skarvFel = null;
      } else if (vad === "jamna") {
        skarvFel = null;
        skarvMeddelande = null;
        skarvForeslar = true;
        const nr = t.dok.andringsNr;
        ritaSkarv();
        void deps
          .foreslaSkarvatgard(projekt, forslagKropp(t.dok, t.takform))
          .then((res) => {
            skarvForslag = res;
            skarvForslagNr = nr;
          })
          .catch((e: unknown) => {
            skarvFel = e instanceof Error ? e.message : String(e);
          })
          .finally(() => {
            skarvForeslar = false;
            if (!ctx.arAvslutad()) ritaSkarv();
          });
      } else if (vad === "tillampa" && skarvForslag?.atgard) {
        if (skarvForslagNr !== t.dok.andringsNr) {
          skarvFel = "Förslaget har ändrats sedan åtgärden föreslogs.";
          skarvForslag = null;
        } else {
          const res = tillampaAtgard(t.dok, skarvForslag.atgard, info.ritlager?.roller ?? []);
          if (res.ok) {
            skarvMeddelande = "Åtgärden är tillämpad (Ångra tar tillbaka den).";
            skarvTillampad = true;
            skarvFel = null;
            skarvForslag = null;
            verktyg?.markera(null);
          } else skarvFel = res.fel;
        }
      }
      ritaSkarv();
    },
    { signal: ac.signal },
  );

  // Sparade förslag
  el("ar-sparade").addEventListener(
    "click",
    (h) => {
      const k = (h.target as Element).closest<HTMLButtonElement>("button");
      if (!k) return;
      const fel = (e: unknown): void => {
        listFel = e instanceof Error ? e.message : String(e);
        ritaSparade();
      };
      if (k.id === "ar-nytt") {
        t.dok.rensa();
        verktyg?.markera(null);
        t.scenario = null;
        t.namn = "";
        t.takform.clear();
        el<HTMLInputElement>("ar-namn").value = "";
        sparat = "";
        kontroll = null;
        sparaTillstand(t);
        if (rensaEfterSnabbskiss(projekt)) ctx.onEfterSnabbskissRensad?.();
        planeraKontroll();
        ritaSparade();
      } else if (k.dataset.oppna) {
        listFel = null;
        void oppnaScenario(k.dataset.oppna).catch(fel);
      } else if (k.dataset.bytnamn) {
        const slug = k.dataset.bytnamn;
        const gammalt = scenarier.find((x) => x.slug === slug)?.namn ?? "";
        const nytt = window.prompt("Nytt namn på förslaget", gammalt);
        if (!nytt || nytt.trim() === gammalt) return;
        void deps.bytScenarioNamn(projekt, slug, nytt.trim()).then((d) => {
          if (t.scenario?.slug === slug) {
            t.scenario = { slug: d.slug ?? slug, namn: d.namn };
            t.namn = d.namn;
            el<HTMLInputElement>("ar-namn").value = d.namn;
            sparat = JSON.stringify(forslagKropp(t.dok, t.takform)) + d.namn;
            sparaTillstand(t);
          }
          return lasSparade();
        }, fel);
      } else if (k.dataset.tabort) {
        const slug = k.dataset.tabort;
        const namn = scenarier.find((x) => x.slug === slug)?.namn ?? slug;
        if (!window.confirm(`Ta bort förslaget ${namn}?`)) return;
        void deps.taBortScenario(projekt, slug).then(() => {
          if (t.scenario?.slug === slug) {
            t.scenario = null;
            sparat = "";
            sparaTillstand(t);
          }
          return lasSparade();
        }, fel);
      }
    },
    { signal: ac.signal },
  );

  // CAD-måttformulär: Enter eller "Lägg till punkt" + öppna/stäng-tillstånd på <details id="ar-cad">
  lyssna(rot, "submit", (h) => {
    const form = (h.target as Element | null)?.closest<HTMLFormElement>("#ar-cad-form");
    if (!form || !verktyg) return;
    h.preventDefault();
    const res = tillampaCadInmatning(verktyg, {
      lage: cadLage,
      langdText: cadLangdText,
      baringText: cadBaringText,
      eText: cadEText,
      nText: cadNText,
    });
    if (!res.ok) {
      cadFel = meddelande?.typ === "fel" ? meddelande.text : res.fel;
      cadOppen = true;
      uppdateraCadPanel(true);
      return;
    }
    cadFel = null;
    cadOppen = true;
    cadManuelltLage = false;
    if (cadLage === "sweref") {
      cadEText = "";
      cadNText = "";
    }
    planeraRitning();
    uppdateraCadPanel(true);
    window.requestAnimationFrame(() => {
      const nastaFalt = rot.querySelector<HTMLInputElement>(cadLage === "matt" ? "#ar-cad-langd" : "#ar-cad-e");
      nastaFalt?.focus();
      nastaFalt?.select();
    });
  });
  rot.addEventListener(
    "toggle",
    (h) => {
      const d = h.target as HTMLDetailsElement | null;
      if (d?.id === "ar-cad") cadOppen = d.open;
    },
    { capture: true, signal: ac.signal },
  );

  const initieraVerktyg = async (info: ProjektInfo): Promise<void> => {
    const dok = t.dok;
    verktyg = deps.skapaRitverktyg(
      dok,
      info.byggnader.map((bx) => ({
        id: bx.id,
        ring: bx.ring.map(([x, y]) => ({ x, y })),
        hal: bx.hal.map((hl) => hl.map(([x, y]) => ({ x, y }))),
        hojd_m: bx.hojd_m,
      })),
      {
        meterPerPx: () => ctx.hamtaKartaA()?.meterPerPx() ?? 1,
        meddela: (m) => {
          meddelande = m;
          ctx.visaHjalp();
        },
        figurSkapad: (id) => {
          const f = dok.figurer.get(id);
          const roll = f ? dok.lagerForFigur(f)?.roll : undefined;
          if (f && roll === "mark" && hojdlage(f.egenskaper) === undefined) {
            dok.sattFigurEgenskaper(id, { delta_m: 0.5 });
          }
          window.requestAnimationFrame(() => el("ar-figur-falt").querySelector<HTMLElement>("input,select")?.focus());
        },
        husSkapat: () =>
          window.requestAnimationFrame(() => {
            const f = el<HTMLInputElement>("ar-hojd");
            if (!f.disabled) {
              f.focus();
              f.select();
            }
          }),
      },
      [
        ...(info.avgransning_polygon_3011
          ? [
              {
                id: "avgr",
                punkter: (info.avgransning_polygon_3011.coordinates[0] ?? [])
                  .slice(0, -1)
                  .map(([x, y]) => ({ x: x as number, y: y as number })),
                sluten: true,
              },
            ]
          : []),
        ...(info.brytlinjer ?? []).map((br, i) => ({
          id: `bl:${i}`,
          punkter: br.koordinater.map(([x, y]) => ({ x: x as number, y: y as number })),
          sluten: false,
        })),
      ],
    );
    try {
      verktyg.tangentkarta = lasTangenter(window.localStorage.getItem(LAGRINGSNYCKEL));
    } catch {
      /* Förval gäller. */
    }
    verktyg.vidAndring(planeraRitning);

    // Tangenter i inställningsrutan
    const ritaTangenter = (): void => {
      if (!verktyg) return;
      el("ar-tangenter").innerHTML = tangenterTabellHtml(verktyg.tangentkarta);
    };
    el("ar-tangenter").addEventListener(
      "keydown",
      (h) => {
        const m = h.target as HTMLInputElement;
        const c = m.dataset["kommando"] as Kommando | undefined;
        if (!c || h.key === "Tab" || !verktyg) return;
        h.preventDefault();
        const bnd = bindningAv(h);
        if (!bnd) return;
        const res = medBindning(verktyg.tangentkarta, c, bnd);
        verktyg.tangentkarta = res.karta;
        try {
          window.localStorage.setItem(LAGRINGSNYCKEL, sparaTangenter(res.karta));
        } catch {
          /* Lokal lagring otillgänglig. */
        }
        ritaTangenter();
      },
      { signal: ac.signal },
    );
    el("ar-tangenter").addEventListener(
      "click",
      (h) => {
        if ((h.target as Element).id !== "ar-tangenter-forval" || !verktyg) return;
        verktyg.tangentkarta = lasTangenter(null);
        try {
          window.localStorage.removeItem(LAGRINGSNYCKEL);
        } catch {
          /* Lokal lagring otillgänglig. */
        }
        ritaTangenter();
      },
      { signal: ac.signal },
    );
    ritaTangenter();

    // Ladda ev. sparat förslag
    const namnFalt = el<HTMLInputElement>("ar-namn");
    namnFalt.value = t.namn || t.scenario?.namn || "";
    if (t.scenario && dok.tom()) {
      try {
        const d = await deps.hamtaScenario(projekt, t.scenario.slug);
        if (ctx.arAvslutad()) return;
        t.takform = takformFran(d.andringar);
        dok.fran(d.fria_andringar ?? d.andringar, d.ritlager);
        namnFalt.value = d.namn;
        t.namn = d.namn;
        sparat = JSON.stringify(forslagKropp(dok, t.takform)) + d.namn;
      } catch {
        t.scenario = null;
      }
    }
    dok.vidAndring(() => {
      kontroll = null;
      planeraKontroll();
      ctx.planera3d();
    });
    ritaSparade();
    void lasSparade();
    if (!dok.tom()) planeraKontroll();
  };

  const hanteraKlick = (m: HTMLElement): boolean => {
    const info = ctx.hamtaInfo();
    if (m.dataset.cadLage) {
      cadLage = m.dataset.cadLage === "sweref" ? "sweref" : "matt";
      cadManuelltLage = true;
      cadOppen = true;
      cadFel = null;
      uppdateraCadPanel(true);
      return true;
    }
    if (m.id === "ar-riv-knapp" && verktyg?.val && !verktyg.val.ny) {
      const id = verktyg.val.id;
      const riven = t.dok.bort.has(id);
      t.dok.sattBort(id, !riven);
      planeraRitning();
      return true;
    }
    if (m.dataset.friytaRoll && verktyg && info) {
      friYtaRoll = m.dataset.friytaRoll as FriYtaRoll;
      huvudVal = "friyta";
      aktiveraRollLager(t.dok, friYtaRoll, info.ritlager?.roller ?? []);
      verktyg.sattVerktyg("yta");
      planeraRitning();
      return true;
    }
    if (m.id === "ar-spara") {
      void sparaNu().then((ok) => {
        if (ctx.arAvslutad()) return;
        meddelande =
          ok && !t.dok.tom() ? { typ: "info", text: `Förslaget är sparat som ${t.scenario?.namn ?? ""}.` } : null;
        ctx.visaHjalp();
      });
      return true;
    }
    if (m.dataset.markDelta && verktyg) {
      const f = verktyg.linje.figur(verktyg.linje.val);
      const d = Number(m.dataset.markDelta);
      if (f && Number.isFinite(d)) {
        t.dok.sattFigurEgenskaper(f.id, { niva_rh2000: null, lutning: null, terrang: null, delta_m: d });
        faltFel = null;
        uppdateraFigurPanel();
        planeraKontroll();
      }
      return true;
    }
    if (m.dataset.hv && verktyg && info) {
      if (mat.aktiv) mat.sattAktiv(false);
      if (sektion.aktiv) sektion.avsluta();
      meddelande = null;
      const hv = m.dataset.hv as HuvudVerktyg;
      huvudVal = hv;
      const roller = info.ritlager?.roller ?? [];
      if (hv === "valj") verktyg.sattVerktyg("valj");
      else if (hv === "hus") {
        aktiveraRollLager(t.dok, "byggnad", roller);
        verktyg.sattVerktyg("hus");
      } else if (hv === "mark") {
        aktiveraRollLager(t.dok, "mark", roller);
        verktyg.sattVerktyg("yta");
      } else if (hv === "friyta") {
        aktiveraRollLager(t.dok, friYtaRoll, roller);
        verktyg.sattVerktyg("yta");
      } else if (hv === "mur") {
        aktiveraRollLager(t.dok, "brytlinje", roller);
        verktyg.sattVerktyg("linje");
      } else if (hv === "oppning") {
        aktiveraRollLager(t.dok, "oppning", roller);
        verktyg.sattVerktyg("linje");
      }
      planeraRitning();
      return true;
    }
    if (m.dataset.v && verktyg) {
      if (mat.aktiv) mat.sattAktiv(false);
      if (sektion.aktiv) sektion.avsluta();
      meddelande = null;
      const vid = m.dataset.v;
      if (vid === "bort") verktyg.taBortVal();
      else if (vid === "angra") verktyg.angra();
      else if (vid === "goraom") verktyg.goraOm();
      else if (vid === "fast") verktyg.vaxlaFast();
      else if (vid === "rat") verktyg.vaxlaRatVinkel();
      else if (vid === "foljkant") verktyg.vaxlaFoljKant();
      else if (vid === "vand") verktyg.kommando("vand");
      else if (vid === "forenkla") verktyg.kommando("forenkla");
      else if (vid === "klar")
        verktyg.tangent({
          key: "Enter",
          code: "Enter",
          shiftKey: false,
          ctrlKey: false,
          metaKey: false,
          altKey: false,
        });
      else if (vid === "backa")
        verktyg.tangent({
          key: "Backspace",
          code: "Backspace",
          shiftKey: false,
          ctrlKey: false,
          metaKey: false,
          altKey: false,
        });
      else if (vid === "avbryt")
        verktyg.tangent({
          key: "Escape",
          code: "Escape",
          shiftKey: false,
          ctrlKey: false,
          metaKey: false,
          altKey: false,
        });
      else if (vid === "fil") el<HTMLInputElement>("ar-fil").click();
      else verktyg.sattVerktyg(vid as Verktyg);
      planeraRitning();
      return true;
    }
    return false;
  };

  const hanteraInput = (s: HTMLInputElement): boolean => {
    if (s.id === "ar-namn") {
      ritaSparStatus();
      return true;
    }
    if (s.id === "ar-cad-langd") {
      cadLangdText = s.value;
      cadFel = null;
      return true;
    }
    if (s.id === "ar-cad-baring") {
      cadBaringText = s.value;
      cadFel = null;
      return true;
    }
    if (s.id === "ar-cad-e") {
      cadEText = s.value;
      cadFel = null;
      return true;
    }
    if (s.id === "ar-cad-n") {
      cadNText = s.value;
      cadFel = null;
      return true;
    }
    return false;
  };

  const hanteraChange = (m: HTMLInputElement | HTMLSelectElement): boolean => {
    if (m.id === "ar-hojd" && verktyg) {
      const n = Number(m.value.replace(",", "."));
      if (m.value.trim() === "" || !Number.isFinite(n)) {
        meddelande = { typ: "fel", text: "Ange höjden som ett tal i meter." };
        ctx.visaHjalp();
        return true;
      }
      meddelande = null;
      verktyg.sattHojd(n);
      return true;
    }
    if (m.id === "ar-tak" && verktyg) {
      const v = verktyg.val;
      if (!v?.ny) return true;
      if (m.value === FORVALD_TAKFORM) t.takform.delete(v.id);
      else t.takform.set(v.id, m.value);
      planeraKontroll();
      return true;
    }
    if (m.id === "ar-namn") {
      t.namn = m.value.trim();
      sparaTillstand(t);
      planeraKontroll();
      return true;
    }
    if (m.dataset.nyckel && verktyg) {
      const nyckel = m.dataset.nyckel;
      const f = verktyg.linje.figur(verktyg.linje.val);
      if (!f) return true;
      faltFel = null;
      if (nyckel === "hornhojd") {
        const text = (m as HTMLInputElement).value;
        const v = tolkaTal(text);
        if (text.trim() !== "" && v === undefined)
          faltFel = { nyckel, text: "Skriv höjden som ett tal, till exempel 12,5." };
        else verktyg.linje.sattPunktHojd(v);
        if (faltFel) uppdateraFigurPanel();
        return true;
      }
      const roll = t.dok.lagerForFigur(f)?.roll ?? "mark";
      const text =
        m instanceof HTMLInputElement && m.type === "checkbox" ? (m.checked ? "ja" : "nej") : m.value;
      let res = andraFalt(roll, f.egenskaper, nyckel, text, { punkter: f.punkter });
      if (nyckel === "hojdlage" && text === "hornhojder") {
        const l = lutningFranHornhojder(f.punkter);
        if ("fel" in l) {
          faltFel = { nyckel, text: l.fel };
          res = { patch: { niva_rh2000: null, delta_m: null, terrang: null, lutning: null } };
        } else res = { patch: { niva_rh2000: null, delta_m: null, terrang: null, lutning: l.lutning } };
      }
      if ("fel" in res) faltFel = { nyckel, text: res.fel };
      else t.dok.sattFigurEgenskaper(f.id, res.patch);
      uppdateraFigurPanel();
      planeraKontroll();
      return true;
    }
    return false;
  };

  return {
    hamtaVerktyg: () => verktyg,
    hamtaMeddelande: () => meddelande,
    hamtaVerktygHjalpText: () => {
      if (!verktyg) return "";
      const aktivRoll = t.dok.lagerAv(t.dok.aktivtLager)?.roll;
      return hjalpText(verktyg, aktivRoll, deps.arGrovPekare());
    },
    planeraRitning,
    planeraKontroll,
    sparaNu,
    ritaSparade,
    lasSparade,
    initieraVerktyg,
    hanteraKlick,
    hanteraInput,
    hanteraChange,
    avsluta: () => {
      if (kontrollTimer !== null) window.clearTimeout(kontrollTimer);
      if (ritaBegard) window.cancelAnimationFrame(ritaBegard);
    },
  };
}
