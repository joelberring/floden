/*
 * Steg 2 · Karta & analys: den sammanhållna arbetsytan som förenar Nuläge, Redigera förslag,
 * Efter, Skillnad, Svep och 3D på samma karta.
 */
import { avbrytEkologiAnalys, hamtaEkologiAnalys, hamtaProjekt, hamtaProjektLista, hamtaResultat, lasJson, type EkologiAnalysFraga } from "../api.ts";
import { ApiFel, felMedRad } from "../apifel.ts";
import type { ResultatSvar } from "../fragor-typer.ts";
import { fordrojd } from "../karta/fordrojning.ts";
import {
  bytScenarioNamn, foreslaSkarvatgard, hamtaBifurkationer, hamtaProjektInfo, hamtaScenario,
  hamtaSektion, hamtaSvfIntervall, hamtaTidsserie, hamtaVattenIntervall, kontrolleraAndringar,
  lageIdagStatus, listaScenarier, scenarioStatus, sparaScenario, taBortScenario,
  type BifurkationsPunktPost, type ProjektInfo,
} from "../karta/kartapi.ts";
import { arGrovPekare, Kartmotor, TOM_RITVY, type RasterLager } from "../karta/kartmotor.ts";
import { LagerLista } from "../karta/lager.ts";
import { monteraLagerpanel } from "../karta/lagerpanel.ts";
import { monteraRitlagerpanel } from "../karta/ritlagerpanel.ts";
import { FORVALD_HOJD_M, Ritverktyg, TANGENTER } from "../karta/ritverktyg.ts";
import type { ArbetsLage, Lage } from "../kartforklaring.ts";
import { fasadForklaringHtml, skapa3dVy, VY3D_ID } from "../kartsida3d.ts";
import { kontoLage } from "../konto.ts";
import { esc } from "../sidor.ts";
import { swerefTillWgs84, wgs84TillSweref } from "../sweref.ts";
import { formatera } from "../tal.ts";
import type { ProjektSvar, ProjektVy } from "../types.ts";
import { meterPerPxFranZoom, zoomFranMeterPerPx } from "../vy3d/koord.ts";
import { flodeAdress } from "./adress.ts";
import {
  forvaldNyckel, lagerVal, valText, vektorScenario, vektorUrl, vektorVal, vyMedVal,
  type LagerVal, type VektorSlag, type VektorSvar,
} from "./analyslager.ts";
import {
  AMNESNAMN, amneForAnalysId, analyserForAktivtAmne, arLasare, EKOLOGI_UTAN_NMD_TEXT,
  forvaldaAnalyserForInfo, hamtaProjektRoll, lageTillatetForRoll, LASARE_TEXT, harEkologiUnderlag, kanStartaKorningForAnalyser,
  korKnappEtiketterForAmne, lagerGruppEtikettForAmne, lagerPost, lasKartanForAmne,
  nulageEkologiTalHtml, nulageTipsHtmlForAmne, OSAKERHET_KNAPP_ID, RASTER_OPACITET_FORVAL,
  renderaHjalpElement, skapa3dAterkoppling, skiktVaxlaEtikett, skiktVaxlaIkon,
  underlagEtikettForAmne, valjAmneEfterKorning,
  type EkologiMedLager, type Kalla, type MarkSvar, type ProjektEkologiSkrivbordApiSvar,
  type ProjektVaderLuftApiSvar, type ResultatAmne,
} from "./arbetsyta-hjalp.ts";
import {
  dpcTabellHtml, ekoLagerVaxelHtml, ekologiUtanVyHtml, kartaOverlaggHtml, korKnapparForRoll, korStatusHtml, utanResultatHtml,
  luftMedVyHtml, luftUtanVyHtml, redigeraPanelHtml, redigeraVerktygHtml, snabbLagerInnehallHtml,
  vaxelOchVattenUnderHtml,
} from "./arbetsyta-html.ts";
import { skapaKartaKontroller } from "./arbetsyta-karta.ts";
import {
  byggAnalysVektor, byggOsakerhetVisning, byggUnderlag, hanteraArbetsytaChange,
  hanteraArbetsytaInput, hanteraArbetsytaKlick, hanteraLuftOchEkologiSkrivbordChange,
  kopplaKartKallbacksOchPekare, kopplaTangentbordsHandelser, korLaddaOsakerhet,
  laddaProjektTillaggslager, renderaSkiktPanelDOM,
} from "./arbetsyta-paneler.ts";
import { skapaRedigeraKontroller } from "./arbetsyta-redigera.ts";
import {
  hanteraRegnForlustSolChange, hanteraRegnForlustSolInput, hanteraRegnForlustSolKlick,
  skapaTroskelKontroller,
} from "./arbetsyta-skyfall.ts";
import { berakningsomfangHtml, type BerakningsomfangInfo } from "./berakningsomfang.ts";
import {
  kopplaBullerPanel, projektTrafikUrl, tolkaProjektTrafikGeoJson,
  type BullerKontroller, type BullerLagerRef, type TrafikLank,
} from "./bullerflik.ts";
import { kopplaCadBimPanel, laggInCadImportIDok, type CadBimKontroller } from "./cadbim.ts";
import { standardSkrivbordLagerVal, type EkologiSkrivbordLagerId } from "./ekologi_skrivbord.ts";
import { felBeskedHtml, kopplaLaddaOm, sidFel } from "./felhandling.ts";
import { aktuellGrundkarta, grundkartvalHtml, tillgangligaGrundkartor } from "./grundkartval.ts";
import {
  forvaldGyfProfilForKommun, kopplaGyfUtciPaneler,
  type GyfUtciKontroller, type VarmestressLagerRef,
} from "./gyf-utci.ts";
import { BasLager, byggnaderMedForslag, skapaKarta } from "./kartdel.ts";
import { laddaVyResultat } from "./resultatladdning.ts";
import { arPagaende, aterupptaKorning, avbrytVantan, fortsattVanta, senasteKlaraAvsnitt, startaKorning, startaLageIdag, stoppaTomtForslag, vidKorning } from "./korning.ts";
import { LUFT_AMNE, luftLagerVal, luftNyckeltal, type EmissionsKallaVal, type LuftSkissAnalysSvar, type LuftVindVal } from "./luftflik.ts";
import { formateraDjupCm, MatVerktyg } from "./matverktyg.ts";
import {
  antagandeRader, intervallForklaring, jamforelse, kallRad, nyckeltal,
  regnText, resultatEtikett, slutsats, type Amne,
} from "./nyckeltal.ts";
import type { OsakerhetSvar } from "./osakerhet.ts";
import { kroppHtml, ordlistaHtml, osakerhetHtml } from "./panelhtml.ts";
import { projektKallaText } from "./projektkalla.ts";
import type { Avslutbar } from "./projektlista.ts";
import { regnEtikett, regnValHtml, valdRegnText, valideraForlustVal, valideraRegnVal } from "./regnval.ts";
import { teckenHtml } from "./resultat.ts";
import { sektionVattenLager, SektionVerktyg } from "./sektion.ts";
import { solValHtml, valideraSolVal } from "./solval.ts";
import {
  korSnabbskiss, rensaSnabbskiss, snabbskissSteg2Html, snabbskissTillstandFor, vaxlaSnabbskissAnalys,
} from "./snabbskiss.ts";
import {
  aktuellForlust, aterladdaSparadeVyer, bedomInstallningsStatus, lasArbetsytaUiLage,
  skapaDokFor, sparaTillstand, TAKFORMER, tillstandFor,
} from "./tillstand.ts";
import { monteraUnderlagForm, taBortUnderlag } from "./underlag.ts";

// Publika re-exports för full bakåtkompatibilitet med externa importer och enhetstester.
export {
  AMNEN_ORDNING, AMNESNAMN, AMNESNAMN_KORT, amneForAnalysId, analyserForAktivtAmne,
  arKartcentrumKortkommando, arPilTangent, beraknaKartcentrumSweref, domanStatus,
  EKOLOGI_UTAN_NMD_TEXT, forflyttaKartvyMedPil, formateraKartcentrumEtikett,
  forvaldaAnalyserForInfo, harEkologiUnderlag, kanStartaKorningForAnalyser,
  klammaRasterOpacitet, korbaraAmnenI, korKnappEtiketterForAmne, lagerGruppEtikettForAmne,
  lasKartanForAmne, nulageEkologiTalHtml, nulageTipsHtmlForAmne, OSAKERHET_KNAPP_ID,
  RASTER_OPACITET_FORVAL, RASTER_OPACITET_MAX, RASTER_OPACITET_MIN, renderaAvlasningElement,
  renderaHjalpElement, skapa3dAterkoppling, skapaTangentbordsAvlasning, skiktDomanerHtml,
  skiktLagerHtml, skiktPanelHtml, skiktVaxlaEtikett, skiktVaxlaIkon, tillampaCadInmatning,
  underlagEtikettForAmne, valjAmneEfterKorning,
  type DomanStatusIndata, type DomanStatusUt, type PilTangent, type PlaneringsDoman,
  type SkiktPanelIndata,
} from "./arbetsyta-hjalp.ts";

/** Delegerad klickselektor i arbetsytan (Steg 2). */
export const ARBETSYTA_KLICK_SELEKTOR =
  "[data-lage],[data-amne],[data-kalla],[data-vy],[data-lager-val],[data-eko-lager],[data-vektor-knapp],[data-regn-forval],[data-regn-eget],[data-skyfall-metod],[data-regn-berakningstyp],[data-regn-regntyp],[data-forlust-profil],[data-troskel-cm],[data-troskel-lage],[data-sol-lage],[data-sol-datum],[data-sol-brukstid],[data-grundkarta],[data-grundkarta-vaxla],[data-dock-flik],[data-sektion-handling],[data-tid-handling],[data-hv],[data-friyta-roll],[data-v],[data-mark-delta],[data-cad-lage],[data-ekologi-checklista-export],[data-snabbskiss-analys],[data-snabbskiss-lage],#ar-snabbskiss-kor,#ar-luft-skiss-kor,#rs-osakerhet,#ar-kor-nulage,#ar-tom-kor-nulage,#ar-kor-forslag,#ar-kor-alla,#ar-kor-avbryt,#ar-kor-fortsatt,#ar-eko-avbryt,#ar-luft-skiss-avbryt,#ar-resultat-igen,#ar-rita-forslag,#ar-skikt-vaxla,#ar-tecken-vaxla,#ar-sanka-stang,#ar-panel-vaxla,#ar-mat-knapp,#ar-sektion-knapp,#ar-las-centrum,#ar-redigera-3d-knapp,#ar-redigera-3d-stang,#ar-riv-knapp,#ar-in,#ar-ut,#ar-anpassa,#ar-spara";

export function visaArbetsyta(rot: HTMLElement, projekt: string, initialtLage: ArbetsLage = "nulage"): Avslutbar {
  const t = tillstandFor(projekt);
  let avslutad = false;
  const ac = new AbortController();
  const avbryt: Array<() => void> = [];

  // Analys- & karttillstånd
  let projektSvar: ProjektSvar | null = null;
  let info: ProjektInfo | null = null;
  let amne: ResultatAmne = "vatten";
  let kalla: Kalla = "projekt";
  let vy: ProjektVy | null = null;
  let vyBas: ProjektVy | null = null;
  let valtNyckel: string | null = null;
  let r: ResultatSvar | undefined;
  /** Felet från senaste resultatanropet (W9); visas i stället för "Inga beräknade resultat". */
  let resultatFel: string | null = null;
  let mark: MarkSvar | null = null;
  let ekologi: EkologiMedLager | null = null;
  let ekoLagerVal: "stromtathet" | "kansighet" = "stromtathet";
  let ekologiFel: string | null = null;
  let ekologiLaddar = false;
  /** "Väntar på ledig plats …" medan servern nekar ekologianropet med 503 (W8). */
  let ekologiVantText: string | null = null;
  let ekologiSeq = 0;
  let aktivtVarmelager: VarmestressLagerRef | null = null;
  let aktivtBullerlager: BullerLagerRef | null = null;
  let trafikLankar: TrafikLank[] = [];
  /** Varför luftskissen saknar trafikdata (L7), ur serverns trafiksvar. */
  let trafikSaknas: string | null = null;
  let vaderLuftData: ProjektVaderLuftApiSvar | null = null;
  let luftEmissionsVal: EmissionsKallaVal = { lage: "egen_tabell" };
  let luftEmissionText: string | null = null;
  let luftEmissionFormat: "csv" | "toml" | null = null;
  let luftSkissSvar: LuftSkissAnalysSvar | null = null;
  let luftSkissLaddar = false;
  let luftSkissFel: string | null = null;
  let luftSkissVantText: string | null = null;
  /** Var projektets vind räknas (KL3). Null tills läget är hämtat. */
  let luftVind: LuftVindVal | null = null;
  const luftVindUrl = `/api/projekt/${encodeURIComponent(projekt)}/luft/webgpu`;
  const harWebGpu = typeof navigator !== "undefined" && "gpu" in navigator;
  let ekologiSkrivbordData: ProjektEkologiSkrivbordApiSvar | null = null;
  let ekologiSkrivbordLagerVal: Record<EkologiSkrivbordLagerId, boolean> = standardSkrivbordLagerVal(null, null);
  let ekologiSkrivbordLaddar = false;
  let ekologiSkrivbordFel: string | null = null;
  let natverkLista: Array<{ natverk_id: string; visningsnamn: string; korbar: boolean; lokalt: boolean }> = [];
  let valtNatverk: string | null = null;
  let lage: ArbetsLage = initialtLage;
  /** Kontots roll i projektet (W12); läsare får avstängda rit- och kör-knappar med en förklaring. */
  let roll: string | null = null;
  let svep = 0.5;
  let visaTak = false;
  let visaVattenUnder = true;
  let visaFlodeUnder = false;
  let rasterOpacitetVal = RASTER_OPACITET_FORVAL;
  let skiktHopfalld = typeof window !== "undefined" && window.innerWidth <= 860;
  let avtappningFel = false;
  let regnFel: string | null = valideraRegnVal(t.regn);
  let forlustFel: string | null = valideraForlustVal(aktuellForlust(t), t.skyfallMetod);
  let solFel: string | null = valideraSolVal(t.sol);

  // Vektorlager, osäkerhet och 3D
  const vektorPa = new Set<VektorSlag>();
  const vektorCache = new Map<string, VektorSvar>();
  const vektorLaddar = new Set<VektorSlag>();
  const vektorAvbryt = new Map<VektorSlag, { nyckel: string; ctrl: AbortController }>();
  const vektorFelPerSlag = new Map<VektorSlag, string>();
  const vektorGrans: Partial<Record<VektorSlag, number>> = {};
  const osak: OsakerhetSvar = { vatten: null, svf: null, bifurkation: null, fel: [] };
  const osakPa = new Set<Amne>();
  let osakLaddar = false;
  let overfall: BifurkationsPunktPost[] = [];
  let onskadVy: string | null = null;
  const cache = new Map<string, ResultatSvar>();

  // Kartmotorer, 3D och verktyg
  let a: Kartmotor | null = null;
  let b: Kartmotor | null = null;
  let bas: BasLager | null = null;
  let basLagerListan: RasterLager[] = [];
  let vy3d: { avmontera(): void; uppdatera?(): void; uppdateraPlan?(): void } | null = null;
  let vy3dDock: { avmontera(): void; uppdatera?(): void; uppdateraPlan?(): void } | null = null;
  let redigera3dPa = false;
  const planera3d = fordrojd(() => {
    vy3d?.uppdateraPlan?.();
    vy3dDock?.uppdateraPlan?.();
  }, 150);
  const kartLager = new LagerLista(projekt);
  const lager3dLista = new LagerLista(projekt, null);
  const mat = new MatVerktyg();
  const sektion = new SektionVerktyg();
  let seq = 0;
  let treDText: string | null = null;
  let treDFel: string | null = null;
  let korAutoByt: "nulage" | "efter" | null = null;
  const uiLage = lasArbetsytaUiLage();
  if (skiktHopfalld) uiLage.teckenMinimerad = true;
  let ritaGrundkarta = (): void => {};
  let synkaSnabbskissRef = (): void => {};

  rot.innerHTML = `
    <div class="flode-sida flode-fast ar-sida${uiLage.panelDold ? " panel-dold" : ""}">
      <section class="flode-karta ar-karta" aria-label="Karta">
        <div class="flode-karta-yta" id="ar-a" tabindex="0" role="region" aria-label="Karta i SWEREF 99 18 00. Använd piltangenter för att flytta kartan och Alt+I eller Enter för att läsa av kartcentrum."></div>
        <div class="flode-karta-yta flode-b" id="ar-b" hidden></div>
        <div class="flode-karta-yta" id="ar-3d" hidden></div>
        <div class="ar-centrum-sikte" id="ar-centrum-sikte" aria-hidden="true" hidden></div>
        ${vaxelOchVattenUnderHtml(lage, underlagEtikettForAmne(amne))}
        <nav class="ar-skikt-panel${skiktHopfalld ? " ar-skikt-hopfalld" : ""}" id="ar-skikt-panel" aria-label="Planeringsskikt och kartlager"${lage === "redigera" ? " hidden" : ""}>
          <div class="ar-skikt-flikar">
            <div role="tablist" aria-label="Planeringsdomäner" aria-orientation="vertical" class="ar-skikt-domaner" id="ar-flikar"></div>
            <button type="button" class="ar-skikt-vaxla" id="ar-skikt-vaxla" aria-expanded="${!skiktHopfalld}" aria-controls="ar-skikt-kropp" aria-label="${esc(skiktVaxlaEtikett(skiktHopfalld, "vatten"))}" title="${esc(skiktVaxlaEtikett(skiktHopfalld, "vatten"))}">${skiktVaxlaIkon(skiktHopfalld)}</button>
          </div>
          <div class="ar-skikt-kropp" id="ar-skikt-kropp"${skiktHopfalld ? " hidden" : ""} data-skikt-amne="vatten">
            <div class="ar-skikt-huvud" id="ar-skikt-huvud"><span class="ar-skikt-titel" id="ar-skikt-titel">${esc(AMNESNAMN.vatten)}</span></div>
            <div class="ar-skikt-lager" id="ar-skikt-lager"></div>
            <div class="ar-skikt-opacitet-block">
              <label class="ar-skikt-opacitet" for="ar-raster-opacitet">
                <span class="ar-skikt-opacitet-rad"><span>Opacitet</span><output id="ar-raster-opacitet-ut">${Math.round(rasterOpacitetVal * 100)}\u202F%</output></span>
                <input type="range" id="ar-raster-opacitet" min="20" max="100" step="5" value="${Math.round(rasterOpacitetVal * 100)}" aria-label="Opacitet för aktivt analyslager" />
              </label>
            </div>
          </div>
        </nav>
        ${redigeraVerktygHtml(TANGENTER)}
        <div class="ar-kartverktyg">
          <div class="ar-zoomrad" id="ar-zoomrad" role="group" aria-label="Kartverktyg">
            <button type="button" id="ar-mat-knapp" aria-pressed="false" title="Mät bredd eller avstånd i meter mellan två punkter (M)">Mät bredd</button>
            <button type="button" id="ar-sektion-knapp" aria-pressed="false" title="Rita sektion för mark-, byggnads- och vattenprofil (S)">Sektion</button>
            <button type="button" id="ar-las-centrum" title="Läs av kartvärde och markhöjd vid kartcentrum (Alt+I)">Läs av kartcentrum</button>
            <span class="ar-zoom-skil" aria-hidden="true"></span>
            <button type="button" id="ar-in" aria-label="Zooma in">+</button>
            <button type="button" id="ar-ut" aria-label="Zooma ut">−</button>
            <button type="button" id="ar-anpassa">Anpassa</button>
          </div>
          <div class="ar-grundkarta" id="ar-grundkarta" hidden></div>
        </div>
        ${kartaOverlaggHtml()}
        <div class="ar-hoger-botten" id="ar-hoger-botten">
          <div class="flode-kartkort ar-sanka-kort" id="ar-sanka" role="status" hidden></div>
          <div class="flode-kartkort flode-avlasning ar-avlasning" id="ar-avl" role="status" aria-live="polite" aria-atomic="true" hidden></div>
          <div class="ar-notis" id="ar-notis" hidden></div>
          <div class="ar-skalstock" id="ar-skalstock" aria-live="off"></div>
        </div>
        <button type="button" class="ar-panel-vaxla" id="ar-panel-vaxla" aria-expanded="${!uiLage.panelDold}" aria-label="${uiLage.panelDold ? "Visa sidopanel" : "Dölj sidopanel"}" title="${uiLage.panelDold ? "Visa sidopanel" : "Dölj sidopanel"}">${uiLage.panelDold ? "⟨" : "⟩"}</button>
        <div class="ar-botten-dock" id="ar-botten-dock" hidden></div>
        <div class="flode-kartkort flode-kartkort-hoger" id="ar-laddar">Hämtar kartan …</div>
      </section>
      <aside class="flode-panel ar-panel" aria-label="Analys och förslag">
        <div id="ar-regn-plats"></div>
        <div class="ar-kor-block" id="ar-kor-block"></div>
        <div id="ar-analys-del">
          <div id="ar-troskel-plats" hidden></div>
          <div id="ar-innehall" class="flode-panelinnehall"><p class="flode-dampad">Hämtar underlag …</p></div>
          <div id="ar-ekologi-skrivbord-plats" class="ar-ekologi-skrivbord-plats" hidden></div>
          <div id="ar-gyf-utci-plats" class="ar-gyf-utci-plats" hidden></div>
          <div id="ar-buller-plats" class="ar-buller-plats" hidden></div>
        </div>
        ${redigeraPanelHtml(TAKFORMER, TANGENTER)}
        <div id="ar-cadbim-plats" class="ar-cadbim-plats"></div>
        ${ordlistaHtml()}
        <div class="flode-rad-slut"><a class="flode-knapp stor" href="${flodeAdress(projekt, "rapport")}">Gå vidare till rapport</a></div>
      </aside>
    </div>`;

  const el = <T extends HTMLElement>(id: string): T => rot.querySelector(`#${id}`) as T;
  const lyssna = (m: HTMLElement, typ: string, f: (h: Event) => void): void => m.addEventListener(typ, f, { signal: ac.signal });
  let bullerKontroller: BullerKontroller | null = null;
  let ritaSkiktPanel = (): void => {};
  let synkaMatOchBullerLinje = (): void => {};
  let synkaTrafikKartaRef = (): void => {};
  let synkaMarkorStilRef = (): void => {};
  let visaHjalpRef = (): void => {};
  let ritaAnalysPanelRef = (): void => {};
  let synkaKartaRef = (): void => {};
  let planeraKontrollRef = (): void => {};
  let planeraRitningRef = (): void => {};

  const gyfUtciKontroller: GyfUtciKontroller = kopplaGyfUtciPaneler(el("ar-gyf-utci-plats"), {
    projekt,
    hamtaScenario: () => (kalla === "ritat" && t.scenario ? t.scenario.slug : null),
    hamtaLage: () => lage,
    hamtaAktivDoman: () => amne,
    onVarmelagerAndrat: (nytt) => {
      if (nytt) bullerKontroller?.rensaBullerlager();
      aktivtVarmelager = nytt;
      synkaKartaRef();
    },
    onStatusAndrad: () => ritaSkiktPanel(),
    signal: ac.signal,
  });
  bullerKontroller = kopplaBullerPanel(el("ar-buller-plats"), {
    projekt,
    hamtaScenario: () => (kalla === "ritat" && t.scenario ? t.scenario.slug : null),
    hamtaLage: () => lage,
    hamtaUtbredning: () => info?.utbredning ?? null,
    hamtaAktivDoman: () => amne,
    onBullerlagerAndrat: (nytt) => {
      if (nytt) gyfUtciKontroller.rensaVarmelager();
      aktivtBullerlager = nytt;
      synkaKartaRef();
    },
    hamtaLasare: () => arLasare(roll),
    onRitaVagAndrad: (aktiv) => {
      if (aktiv) {
        if (mat.aktiv) mat.sattAktiv(false);
        if (sektion.aktiv) sektion.avsluta();
      }
      synkaMarkorStilRef();
      visaHjalpRef();
    },
    onVagLinjeAndrad: () => synkaMatOchBullerLinje(),
    onValdaTrafikAndrade: () => {
      synkaTrafikKartaRef();
      if (amne === LUFT_AMNE) ritaAnalysPanelRef();
    },
    onSparaTrafik: async (payload) => {
      const svar = await lasJson<unknown>(projektTrafikUrl(projekt), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      trafikLankar = tolkaProjektTrafikGeoJson(svar);
      synkaTrafikKartaRef();
      return trafikLankar;
    },
    onStatusAndrad: () => ritaSkiktPanel(),
    signal: ac.signal,
  });
  const cadBimKontroller: CadBimKontroller = kopplaCadBimPanel(el("ar-cadbim-plats"), {
    projekt,
    hamtaScenario: () => (t.scenario ? t.scenario.slug : null),
    onImporterat: (svar) => {
      const utfall = laggInCadImportIDok(t.dok, svar, info?.ritlager?.roller ?? []);
      planeraKontrollRef();
      planeraRitningRef();
      return utfall;
    },
    signal: ac.signal,
  });

  const vyerFor = (k: Kalla): ProjektVy[] =>
    (k === "ritat" ? t.ritVyer : k === "lage" ? t.lageVyer : (projektSvar?.vyer ?? [])).filter((v) => v.avsnitt === amne);
  const harEfter = (): boolean => Boolean(vy && !vy.lage_idag && lagerPost(r, vy.efter_lager));
  const harFore = (): boolean => Boolean(vy && lagerPost(r, vy.fore_lager));
  const forvaldaAnalyser = (): string[] => forvaldaAnalyserForInfo(info);
  const aktivaAnalyser = (): string[] => analyserForAktivtAmne(info, amne);
  const korningRegnRad = (): string | null => {
    if (!r || amne !== "vatten") return null;
    const regnPost = r.antaganden.regn[0];
    return regnEtikett(regnPost) ?? regnText(regnPost);
  };

  // ---------- Tröskelläge (Etapp 1C) ----------
  const troskel = skapaTroskelKontroller({
    projekt, t, el, arAvslutad: () => avslutad, hamtaAmne: () => amne, hamtaLage: () => lage,
    hamtaVy: () => vy, hamtaResultat: () => r, harEfter, synkaKarta: () => synkaKartaRef(),
  });
  avbryt.push(() => troskel.avsluta());

  // ---------- Regn & körningsblock ----------
  type ForberaknadBasInfo = { kalla?: string; kommun?: string; antal_rutor?: number };
  const forberaknadBasRad = (): string => {
    const fb = (info as (ProjektInfo & { forberaknad_bas?: ForberaknadBasInfo | null }) | null)?.forberaknad_bas;
    const plats = fb?.kommun || fb?.kalla;
    if (!fb || !plats) return "";
    const rutor = typeof fb.antal_rutor === "number" && Number.isFinite(fb.antal_rutor) ? ` (${formatera(fb.antal_rutor, 0)} rutor)` : "";
    return `<p class="flode-liten flode-dampad ar-forberaknad">Förberäknat underlag: ${esc(plats)}${esc(rutor)}</p>`;
  };

  const ritaRegnOchKor = (): void => {
    const regnPlats = el("ar-regn-plats");
    const visaRegn = amne === "vatten" || lage === "redigera";
    regnPlats.hidden = !visaRegn;
    const forlustNu = aktuellForlust(t);
    regnPlats.innerHTML = visaRegn
      ? regnValHtml(t.regn, info?.regn_forval, t.avtappning, regnFel, avtappningFel, t.skyfallMetod, forlustNu, forlustFel)
      : "";

    const pagar = arPagaende(t);
    const harRitatForslag = !t.dok.tom();
    const korBlock = el("ar-kor-block");
    const arEgenDoman = amne === "mikroklimat" || amne === "buller";
    const arTomLuft = amne === "luft" && aktivaAnalyser().length === 0;
    const arEkologiUtanNmd = amne === "ekologi" && Boolean(info) && !harEkologiUnderlag(info);

    if (lage !== "redigera" && (arEgenDoman || arTomLuft)) {
      korBlock.hidden = true;
      korBlock.innerHTML = "";
      el("ar-tom-kort").hidden = true;
      ritaSkiktPanel();
      return;
    }
    korBlock.hidden = false;

    const korAmne: ResultatAmne = lage === "redigera" && aktivaAnalyser().length === 0 ? "vatten" : amne;
    const malAnalyser = lage === "redigera" && aktivaAnalyser().length === 0 ? forvaldaAnalyser() : aktivaAnalyser();
    const inst = bedomInstallningsStatus(t, korAmne, projektSvar?.vyer);
    const etiketter = korKnappEtiketterForAmne(info, korAmne);
    const harEgetAmne = Boolean(info?.analyser?.some((a) => amneForAnalysId(a.id, a.mall) === korAmne));
    const harAktuellt =
      korAmne === "vatten"
        ? !inst.regnUtdaterat
        : korAmne === "dagsljus"
          ? !inst.solUtdaterat
          : harEgetAmne && (vyerFor("lage").length > 0 || vyerFor("ritat").length > 0 || vyerFor("projekt").length > 0);
    const visatRegn = korAmne === "vatten" ? korningRegnRad() : null;
    const valtRegn = korAmne === "vatten" ? valdRegnText(t.regn, info?.regn_forval, t.avtappning, t.skyfallMetod, forlustNu) : null;
    const aktivVarning =
      arEkologiUtanNmd && lage !== "redigera"
        ? EKOLOGI_UTAN_NMD_TEXT
        : korAmne === "vatten"
          ? inst.regnUtdaterat
            ? visatRegn && valtRegn
              ? `Visar just nu ${visatRegn}. Tryck på knappen ovan för att räkna om med ${valtRegn}.`
              : t.skyfallMetod === "2d"
                ? "Vald skyfallsmetod (2D) eller regn skiljer sig från visat resultat (eller saknar beräkning)."
                : "Valt regn skiljer sig från visat resultat (eller saknar beräkning)."
            : null
          : korAmne === "dagsljus" && inst.solUtdaterat
            ? "Vald solinställning skiljer sig från visat resultat (eller saknar beräkning)."
            : null;
    const { knappar, allaKnapp, kanKoraAktivt } = korKnapparForRoll({
      arEkologiUtanNmd, lage, harRitatForslag, harAktuellt, pagar, korningLage: t.korning?.lage, etiketter, roll,
      kanStartaAktivt: kanStartaKorningForAnalyser(malAnalyser, regnFel, avtappningFel, solFel, forlustFel),
      kanStartaAlla: kanStartaKorningForAnalyser(forvaldaAnalyser(), regnFel, avtappningFel, solFel, forlustFel),
    });
    const status = korStatusHtml({
      pagar, text: t.korning?.text ?? "", tillagg: valtRegn, fel: t.korning?.fel ?? null,
      kanFortsatta: Boolean(t.korning?.kanFortsatta), varning: aktivVarning, besked: t.korning?.besked ?? null,
    });
    const omfangInfo = (info as (ProjektInfo & { berakningsomfang?: BerakningsomfangInfo | null }) | null)?.berakningsomfang ?? null;
    const omfangHtml = korAmne === "vatten" ? berakningsomfangHtml(omfangInfo) : "";
    korBlock.innerHTML = `<div class="ar-kor-knappar">${knappar}</div>${allaKnapp}${omfangHtml}${status}${korAmne === "vatten" ? forberaknadBasRad() : ""}`;

    const tomKort = el("ar-tom-kort");
    const visaTomKort =
      lage === "nulage" && !harFore() && !(amne === "ekologi" && ekologi !== null) && !pagar && Boolean(info) &&
      !arEgenDoman && !arTomLuft && !arEkologiUtanNmd && malAnalyser.length > 0;
    tomKort.hidden = !visaTomKort;
    if (visaTomKort) {
      const tomBeskrivning =
        amne === "vatten"
          ? `Kör en skyfallsberäkning för projektets befintliga läge med <strong>${esc(valdRegnText(t.regn, info?.regn_forval, t.avtappning, t.skyfallMetod, forlustNu))}</strong> så visas vattendjup och flödesvägar direkt på kartan.`
          : amne === "dagsljus"
            ? "Kör en nulägesberäkning för projektets befintliga läge så visas soltimmar och skuggning direkt på kartan."
            : amne === "ekologi"
              ? "Kör en nulägesberäkning för projektets befintliga läge så visas ekologisk konnektivitet direkt på kartan."
              : "Kör en nulägesberäkning för projektets befintliga läge så visas vindkomfort och luftresultat direkt på kartan.";
      const tomOmfang = amne === "vatten" ? berakningsomfangHtml(omfangInfo, { medId: false }) : "";
      tomKort.innerHTML = `<h2>Nuläget är inte beräknat än</h2><p>${tomBeskrivning}</p>${tomOmfang}<button type="button" class="flode-knapp svart stor" id="ar-tom-kor-nulage"${kanKoraAktivt ? "" : " disabled"}>${esc(etiketter.nulage)}</button>`;
    }
    ritaSkiktPanel();
  };

  // ---------- Vektorlager & snabbknappar ----------
  const kartLageForAnalys = (): Lage => (lage === "nulage" || lage === "redigera" ? "fore" : lage);
  const vektorNyckel = (slag: VektorSlag): string | null => {
    const sc = r && vy ? vektorScenario(r.lager, vy, kartLageForAnalys()) : null;
    return sc && vy ? `${vy.korning_id}|${sc}|${slag}|${vektorGrans[slag] ?? ""}` : null;
  };
  const vektorerForResultat = () => {
    if (!r || amne === "mikroklimat" || amne === "buller") return [];
    const alla = vektorVal(amne, r.antaganden.analyser);
    if (!Array.isArray(r.vektorlager)) return alla;
    const harRannsten = r.vektorlager.some((v) => v.roll === "rannsten_flode");
    return alla.filter((v) => v.slag !== "rannsten_flode" || harRannsten);
  };
  const tillgangligaVektorer = (): VektorSlag[] => vektorerForResultat().map((x) => x.slag);
  const aktivaVektorer = (): VektorSvar[] => {
    if (lage === "3d") return [];
    const onskade: ReadonlySet<VektorSlag> =
      lage === "redigera" ? (visaFlodeUnder ? new Set<VektorSlag>(["flodesvagar"]) : new Set<VektorSlag>()) : vektorPa;
    return tillgangligaVektorer().filter((s) => onskade.has(s)).map((s) => vektorCache.get(vektorNyckel(s) ?? "")).filter((x): x is VektorSvar => Boolean(x));
  };
  const sattVektorer = (): void => {
    a?.settAnalysVektor(byggAnalysVektor({ aktivaVektorer: aktivaVektorer(), amne, ekologi, lage }));
    b?.settAnalysVektor(null);
  };
  const vektorEtikett = (slag: VektorSlag): string =>
    slag === "sankor" ? "sänkor" : slag === "flodesvagar" ? "flödesvägar" : slag === "rannsten_flode" ? "rännstenar" : "fasadpunkter";
  const arAvbrutetVektorFel = (e: unknown, signal: AbortSignal): boolean =>
    signal.aborted || (e instanceof Error && e.name === "AbortError");
  const rollerNu = (): LagerVal[] =>
    !vyBas || !r || amne === "mikroklimat" || amne === "buller" ? [] : amne === LUFT_AMNE ? luftLagerVal(r.lager, vyBas) : lagerVal(r.lager, vyBas, amne);
  const tillampaVal = (): ProjektVy | null =>
    vyBas ? vyMedVal(vyBas, rollerNu().find((x) => x.nyckel === valtNyckel) ?? null) : null;

  const lagerNotData = (): { text: string; arFel: boolean; arVarning: boolean } => {
    const roller = rollerNu();
    const aktivNyckel = valtNyckel ?? (vyBas ? forvaldNyckel(roller, vyBas) : null);
    const valdRoll = roller.find((x) => x.nyckel === aktivNyckel);
    const arKontrollVatten = amne === "vatten" && Boolean(valdRoll?.kontroll);
    const basText = arKontrollVatten && valdRoll
      ? `Visar kontrollager i stället för vattendjup (${valdRoll.etikett}). Välj Vattendjup ovan för att se regnets vatten på kartan.`
      : valdRoll && vyBas ? valText(valdRoll, kartLageForAnalys(), Boolean(vyBas.lage_idag)) : "";
    const laddText = vektorLaddar.size > 0 ? `Hämtar ${[...vektorLaddar].map(vektorEtikett).join(", ")} …` : "";
    const felLista = [...vektorFelPerSlag.values()];
    return { text: [basText, laddText, ...felLista].filter(Boolean).join(" "), arFel: felLista.length > 0, arVarning: arKontrollVatten && felLista.length === 0 };
  };

  const uppdateraLagerNot = (): void => {
    const notEl = rot.querySelector<HTMLElement>("#ar-lager-not");
    if (!notEl) return;
    const { text, arFel, arVarning } = lagerNotData();
    notEl.textContent = text;
    notEl.hidden = text.length === 0;
    notEl.classList.toggle("flode-fel", arFel);
    notEl.classList.toggle("ar-lager-varning", arVarning);
    notEl.classList.toggle("flode-dampad", !arFel && !arVarning);
  };

  const laddaVektorer = async (): Promise<void> => {
    const onskade: ReadonlySet<VektorSlag> =
      lage === "redigera" ? (visaFlodeUnder ? new Set<VektorSlag>(["flodesvagar"]) : new Set<VektorSlag>()) : vektorPa;
    const tillgangliga = new Set<VektorSlag>(tillgangligaVektorer());
    const behov = [...tillgangliga].filter((s) => onskade.has(s));

    for (const [slag, post] of [...vektorAvbryt.entries()]) {
      const ny = onskade.has(slag) && tillgangliga.has(slag) ? vektorNyckel(slag) : null;
      if (!ny || ny !== post.nyckel) {
        post.ctrl.abort();
        vektorAvbryt.delete(slag);
        vektorLaddar.delete(slag);
      }
    }
    for (const slag of [...vektorFelPerSlag.keys()]) {
      if (!onskade.has(slag) || !tillgangliga.has(slag)) vektorFelPerSlag.delete(slag);
    }

    const uppdrag: Promise<void>[] = [];
    for (const slag of behov) {
      const nyckel = vektorNyckel(slag);
      if (!nyckel || !vy) continue;
      if (vektorCache.has(nyckel)) {
        vektorFelPerSlag.delete(slag);
        continue;
      }
      if (vektorAvbryt.get(slag)?.nyckel === nyckel) continue;
      const [kid, sc] = nyckel.split("|") as [string, string];
      const ctrl = new AbortController();
      vektorAvbryt.set(slag, { nyckel, ctrl });
      vektorLaddar.add(slag);
      vektorFelPerSlag.delete(slag);
      uppdrag.push(
        (async () => {
          try {
            const svar = await lasJson<VektorSvar>(vektorUrl(kid, sc, slag, vektorGrans[slag] ?? null), { signal: ctrl.signal });
            if (avslutad || vektorAvbryt.get(slag)?.ctrl !== ctrl) return;
            vektorAvbryt.delete(slag);
            vektorLaddar.delete(slag);
            vektorCache.set(nyckel, svar);
            sattVektorer();
            karta.ritaTecken();
            uppdateraLagerNot();
          } catch (e) {
            if (avslutad || arAvbrutetVektorFel(e, ctrl.signal) || vektorAvbryt.get(slag)?.ctrl !== ctrl) return;
            vektorAvbryt.delete(slag);
            vektorLaddar.delete(slag);
            vektorFelPerSlag.set(slag, `${vektorEtikett(slag)[0]?.toUpperCase()}${vektorEtikett(slag).slice(1)} gick inte att hämta: ${e instanceof Error ? e.message : String(e)}`);
            uppdateraLagerNot();
          }
        })(),
      );
    }
    uppdateraLagerNot();
    if (uppdrag.length > 0) await Promise.all(uppdrag);
  };

  const snabbLagerHtml = (): string => {
    if (!r || !vyBas) return "";
    const roller = rollerNu();
    const vektorer = vektorerForResultat();
    if (roller.length === 0 && vektorer.length === 0) return "";
    const { knapparHtml, gransRaderHtml } = snabbLagerInnehallHtml({
      roller, aktivNyckel: valtNyckel ?? forvaldNyckel(roller, vyBas), vektorer, vektorPa, vektorGrans,
    });
    const notData = lagerNotData();
    const notKlass = notData.arFel ? "flode-liten flode-fel" : notData.arVarning ? "flode-liten ar-lager-varning" : "flode-liten flode-dampad";
    return `<div class="ar-lagerblock" aria-label="Kartlager">
      <span class="ar-sektion-rubrik">Kartlager</span>
      <div class="ar-lagerknappar" role="group" aria-label="${esc(lagerGruppEtikettForAmne(amne))}">${knapparHtml}</div>
      ${gransRaderHtml ? `<div class="ar-grans-rader">${gransRaderHtml}</div>` : ""}
      <p class="${notKlass}" id="ar-lager-not" role="status" aria-live="polite"${notData.text ? "" : " hidden"}>${esc(notData.text)}</p>
    </div>`;
  };

  // ---------- Redigeringskontroller & kartkontroller ----------
  const redigera = skapaRedigeraKontroller({
    projekt, rot, t, ac, mat, sektion, el, lyssna, arAvslutad: () => avslutad, hamtaLage: () => lage,
    hamtaInfo: () => info, hamtaKartaA: () => a, hamtaBullerKontroller: () => bullerKontroller,
    cadBimKontroller, visaHjalp: () => visaHjalpRef(), ritaRegnOchKor, planera3d,
    onEfterSnabbskissRensad: () => synkaSnabbskissRef(),
    deps: {
      arGrovPekare, TOM_RITVY, FORVALD_HOJD_M, byggnaderMedForslag,
      skapaRitverktyg: (dok, byggnader, cbs, refs) => new Ritverktyg(dok, byggnader, cbs, refs),
      sparaScenario, bytScenarioNamn, kontrolleraAndringar, listaScenarier, hamtaScenario, taBortScenario, foreslaSkarvatgard,
    },
  });
  planeraKontrollRef = redigera.planeraKontroll;
  planeraRitningRef = redigera.planeraRitning;
  avbryt.push(() => redigera.avsluta());

  const karta = skapaKartaKontroller({
    projekt, rot, t, ac, uiLage, kartLager, lager3dLista, mat, sektion, osakPa, vektorPa, troskel, el, lyssna,
    arAvslutad: () => avslutad, hamtaInfo: () => info, hamtaAmne: () => amne, hamtaLage: () => lage,
    hamtaSvep: () => svep, hamtaVy: () => vy, hamtaResultat: () => r, hamtaEkologi: () => ekologi,
    hamtaEkoLagerVal: () => ekoLagerVal, hamtaAktivtVarmelager: () => aktivtVarmelager,
    hamtaAktivtBullerlager: () => aktivtBullerlager, hamtaTrafikLankar: () => trafikLankar,
    hamtaEkologiSkrivbordData: () => ekologiSkrivbordData, hamtaEkologiSkrivbordLagerVal: () => ekologiSkrivbordLagerVal,
    hamtaEkologiSkrivbordLaddar: () => ekologiSkrivbordLaddar, hamtaEkologiSkrivbordFel: () => ekologiSkrivbordFel,
    hamtaLasare: () => arLasare(roll),
    hamtaLuftEmissionsVal: () => luftEmissionsVal, hamtaLuftEmissionText: () => luftEmissionText,
    hamtaLuftEmissionFormat: () => luftEmissionFormat,
    hamtaTrafikSaknas: () => trafikSaknas,
    sattLuftSkissState: (patch) => {
      if (patch.svar !== undefined) luftSkissSvar = patch.svar;
      if (patch.laddar !== undefined) luftSkissLaddar = patch.laddar;
      if (patch.fel !== undefined) luftSkissFel = patch.fel;
      if (patch.vantText !== undefined) luftSkissVantText = patch.vantText;
    },
    hamtaVisaTak: () => visaTak, hamtaVisaVattenUnder: () => visaVattenUnder, hamtaVisaFlodeUnder: () => visaFlodeUnder,
    hamtaRasterOpacitet: () => rasterOpacitetVal, hamtaOverfall: () => overfall,
    hamtaKartaA: () => a, hamtaKartaB: () => b, sattKartaB: (nyB) => { b = nyB; },
    hamtaBas: () => bas, hamtaBasLagerListan: () => basLagerListan,
    hamtaVy3d: () => vy3d, hamtaVy3dDock: () => vy3dDock, hamtaBullerKontroller: () => bullerKontroller,
    hamtaTreDText: () => treDText, sattTreDText: (v) => { treDText = v; },
    harEfter, korningRegnRad, kartLageForAnalys, tillgangligaVektorer, aktivaVektorer, sattVektorer, laddaVektorer,
    synkaMatOchBullerLinje: () => synkaMatOchBullerLinje(), ritaVaxel: () => ritaVaxel(), ritaRegnOchKor,
    ritaAnalysPanel: () => ritaAnalysPanelRef(), ritaSkiktPanel: () => ritaSkiktPanel(), planeraRitning: redigera.planeraRitning,
    deps: { TOM_RITVY, byggnaderMedForslag, skapaKartmotor: (elB, v) => new Kartmotor(elB, v), teckenHtml, fasadForklaringHtml, hamtaTidsserie },
  });
  synkaKartaRef = karta.synkaKarta;
  synkaTrafikKartaRef = karta.synkaTrafikKarta;
  avbryt.push(() => karta.avsluta());

  const hamtaSektionForLinje = async (): Promise<void> => {
    const pts = sektion.punkterSomPar();
    if (pts.length < 2) return;
    const nr = karta.okaSektionSeq();
    karta.sattSektionTillstand({ laddar: true, fel: null, aktivIndex: null, dockFlik: "sektion" });
    a?.settSektionMarkor(null);
    b?.settSektionMarkor(null);
    karta.ritaBottenDock();
    try {
      const vattenLager = sektionVattenLager(r?.lager, vy);
      const svar = await hamtaSektion(projekt, {
        punkter: pts, korning_id: vy?.korning_id ?? null, fore_lager: vattenLager.fore_lager, efter_lager: vattenLager.efter_lager,
      });
      if (nr !== karta.hamtaSektionSeq() || avslutad) return;
      karta.sattSektionTillstand({ data: svar, laddar: false, fel: null });
    } catch (e) {
      if (nr !== karta.hamtaSektionSeq() || avslutad) return;
      karta.sattSektionTillstand({ data: null, laddar: false, fel: e instanceof Error ? e.message : String(e) });
    }
    karta.ritaBottenDock();
  };

  const ritaVaxel = (): void => {
    const efterFinns = harEfter();
    for (const k of Array.from(rot.querySelectorAll<HTMLButtonElement>("#ar-vaxel [data-lage]"))) {
      const id = k.dataset.lage as ArbetsLage;
      k.setAttribute("aria-pressed", String(id === lage));
      const behovEfter = id === "efter" || id === "skillnad" || id === "svep";
      const lasSparr = !lageTillatetForRoll(id, roll);
      k.disabled = (behovEfter && !efterFinns) || lasSparr;
      k.title = lasSparr ? LASARE_TEXT : behovEfter && !efterFinns ? "Beräkna ett förslag först" : "";
    }
    const redigera = lage === "redigera";
    el("ar-verktyg").hidden = !redigera;
    el("ar-skikt-panel").hidden = redigera;
    rot.querySelector<HTMLElement>(".ar-karta")?.classList.toggle("har-skikt-panel", !redigera && !skiktHopfalld);
    rot.querySelector<HTMLElement>(".ar-karta")?.classList.toggle("har-skikt-flikar", !redigera);
    rot.querySelector<HTMLElement>(".ar-karta")?.classList.toggle("har-ritpanel", redigera);
    el("ar-verktyg").dataset.skiktAmne = amne;
    el("ar-hjalp").dataset.skiktAmne = amne;
    el("ar-analys-del").hidden = redigera;
    el("ar-redigera-del").hidden = !redigera;
    el("ar-mat-knapp").setAttribute("aria-pressed", String(mat.aktiv));
    el("ar-sektion-knapp").setAttribute("aria-pressed", String(sektion.aktiv));
    el("ar-redigera-3d-knapp").setAttribute("aria-pressed", String(redigera3dPa));
    visaHjalp();
  };

  const visaHjalp = (): void => {
    const bullerRitar = Boolean(amne === "buller" && bullerKontroller?.arRitarVag());
    renderaHjalpElement(el("ar-hjalp"), {
      treDFel, sektionAktiv: sektion.aktiv, sektionText: sektion.hjalpText(),
      matAktiv: mat.aktiv || bullerRitar, matText: bullerRitar ? (bullerKontroller?.hjalpText() ?? "") : mat.hjalpText(),
      redigeraAktiv: lage === "redigera" && Boolean(redigera.hamtaVerktyg()),
      meddelande: redigera.hamtaMeddelande(), verktygText: redigera.hamtaVerktygHjalpText(),
    });
  };
  visaHjalpRef = visaHjalp;

  // ---------- 3D-vy ----------
  const kartvy3d = (): { e: number; n: number; mpp: number; hojdPx: number } => {
    const v = (a as Kartmotor).hamtaVy();
    const [e, n] = wgs84TillSweref(v.lng, v.lat);
    return { e, n, mpp: meterPerPxFranZoom(v.zoom, v.lat), hojdPx: el("ar-a").clientHeight || 600 };
  };
  const koppla3dAterkoppling = () =>
    skapa3dAterkoppling({
      avlasning: karta.planeraAvlasning,
      sattText: (txt) => { treDText = txt; karta.ritaAvlasning(); },
      sattFel: (txt) => { treDFel = txt; visaHjalp(); },
    });
  const bullerFasadKontext = () => {
    if (amne !== "buller") return null;
    const s = bullerKontroller?.svar();
    if (!s || !s.fasad_buller?.features?.length) return null;
    const basNyckel = [
      s.lager?.ekvivalent_ljudniva_dba_fore?.id ?? "",
      s.lager?.ekvivalent_ljudniva_dba_efter?.id ?? "",
      String(s.fasad_buller.features.length),
      String(s.sammanfattning?.fasad_laeq_max_dba ?? ""),
      String(s.sammanfattning?.fasad_lafmax_max_dba ?? ""),
    ].join("|");
    const aktivFasad =
      lage === "nulage"
        ? (s.fasad_buller_fore ?? s.fasad_buller)
        : (s.fasad_buller_efter ?? s.fasad_buller);
    const aktivSam = lage === "nulage" ? s.fore : (s.efter ?? s.sammanfattning);
    const foreFasad = s.fasad_buller_fore ?? (s.efter ? null : s.fasad_buller);
    return {
      aktiv: {
        fasad: aktivFasad,
        tystSida: aktivSam?.tyst_sida ?? s.sammanfattning?.tyst_sida ?? null,
        nyckel: `${basNyckel}|${lage}`,
      },
      fore: foreFasad
        ? {
            fasad: foreFasad,
            tystSida: s.fore?.tyst_sida ?? null,
            nyckel: `${basNyckel}|fore`,
          }
        : null,
    };
  };
  lager3dLista.vidAndring(() => karta.ritaTecken());
  lager3dLista.registrera({ id: "geo:byggnader", grupp: "geometri", namn: "Byggnader", synlig: true, opacitet: 1, hjalp: "Byggnaderna i 3D." });
  lager3dLista.registrera({ id: "plan:aktuellt", grupp: "planforslag", namn: "Aktuellt förslag", synlig: true, opacitet: 1, hjalp: "Det du ritar just nu." });

  const sattRedigera3d = (pa: boolean): void => {
    redigera3dPa = pa && lage === "redigera";
    el("ar-redigera-3d").hidden = !redigera3dPa;
    el("ar-redigera-3d-knapp").setAttribute("aria-pressed", String(redigera3dPa));
    const yta3d = el("ar-redigera-3d-yta");
    if (redigera3dPa && !vy3dDock && a && info) {
      treDText = null;
      treDFel = null;
      visaHjalp();
      lager3dLista.sattSynlig(VY3D_ID, true);
      vy3dDock = skapa3dVy({
        projekt, lager: lager3dLista, info, dok: t.dok, takform: () => t.takform,
        vy: () => vy, resultat: () => r, lage: () => "fore", svep: () => svep, arRitatResultat: () => kalla === "ritat",
        amne: () => amne, bullerFasad: bullerFasadKontext,
        kartvy: () => {
          const v = (a as Kartmotor).hamtaVy();
          const [e, n] = wgs84TillSweref(v.lng, v.lat);
          return { e, n, mpp: meterPerPxFranZoom(v.zoom, v.lat), hojdPx: yta3d.clientHeight || 220 };
        },
        settKartvy: () => undefined,
        ...koppla3dAterkoppling(),
      }).montera(yta3d);
    } else if (!redigera3dPa && vy3dDock) {
      vy3dDock.avmontera();
      vy3dDock = null;
      treDText = null;
      treDFel = null;
      karta.planeraAvlasning(null, null);
      visaHjalp();
    }
  };

  const stallLage = (nytt: ArbetsLage): void => {
    if ((nytt === "efter" || nytt === "skillnad" || nytt === "svep") && !harEfter()) return;
    if (!lageTillatetForRoll(nytt, roll)) return;
    const till3d = nytt === "3d";
    lage = nytt;
    if (lage === "redigera" || lage === "3d") bullerKontroller?.avbrytVagRitning();
    if (lage !== "redigera" && redigera3dPa) sattRedigera3d(false);
    if (till3d && !vy3d && a && info) {
      treDText = null;
      treDFel = null;
      karta.planeraAvlasning(null, null);
      const harSkill = Boolean(vy && lagerPost(r, vy.skillnad_lager));
      for (const id of ["fore", "efter", "skillnad"]) lager3dLista.sattSynlig(`res:${id}`, id === (harSkill ? "skillnad" : "fore"));
      lager3dLista.sattSynlig(VY3D_ID, true);
      el("ar-3d").hidden = false;
      el("ar-a").style.visibility = "hidden";
      vy3d = skapa3dVy({
        projekt, lager: lager3dLista, info, dok: t.dok, takform: () => t.takform,
        vy: () => vy, resultat: () => r, lage: () => (harSkill ? "skillnad" : "fore"),
        svep: () => svep, arRitatResultat: () => kalla === "ritat",
        amne: () => amne, bullerFasad: bullerFasadKontext, kartvy: kartvy3d,
        settKartvy: (e, n, mpp) => {
          const [lng, lat] = swerefTillWgs84(e, n);
          a?.settVy({ lng, lat, zoom: zoomFranMeterPerPx(mpp, lat) });
        },
        ...koppla3dAterkoppling(),
      }).montera(el("ar-3d"));
    } else if (!till3d && vy3d) {
      vy3d.avmontera();
      vy3d = null;
      treDText = null;
      treDFel = null;
      karta.planeraAvlasning(null, null);
      el("ar-3d").hidden = true;
      el("ar-a").style.visibility = "";
      window.requestAnimationFrame(() => a?.matOm());
    }
    void karta.laddaTidsserie();
    gyfUtciKontroller.synkaVarmelager();
    bullerKontroller?.synkaBullerlager();
    karta.synkaKarta();
    if ((osak.scenario ?? null) !== aktivtOsakScenario()) {
      osak.vatten = null;
      osak.svf = null;
      osak.scenario = undefined;
      if ((amne === "vatten" || amne === "dagsljus") && osakPa.has(amne)) void laddaOsakerhet(amne);
    }
    if (lage === "redigera") redigera.planeraRitning();
    else ritaAnalysPanel();
  };

  // ---------- Analyspanel & skiktpanel ----------
  const aktivtOsakScenario = (): string | null =>
    kalla === "ritat" && lage !== "nulage" && t.scenario ? t.scenario.slug : null;
  const underlag = () => byggUnderlag({ r, vy, amne, mark, ekologi });
  const osakerhetVisning = () =>
    byggOsakerhetVisning({
      amne,
      osak,
      osakPa,
      osakLaddar,
      kartLager,
      overfall,
      arForslag: aktivtOsakScenario() !== null && (osak.vatten?.lage === "efter" || osak.svf?.lage === "efter"),
    });
  const laddaOsakerhet = async (ny: ResultatAmne): Promise<void> =>
    korLaddaOsakerhet({
      ny,
      projekt,
      scenario: aktivtOsakScenario(),
      osak,
      osakPa,
      kartLager,
      arAvslutad: () => avslutad,
      sattOsakLaddar: (v) => { osakLaddar = v; },
      sattOverfall: (v) => { overfall = v; },
      ritaAnalysPanel,
      ritaRegnOchKor,
      synkaKarta: karta.synkaKarta,
      hamtaVattenIntervall,
      hamtaBifurkationer,
      hamtaSvfIntervall,
    });

  ritaSkiktPanel = (): void => {
    if (avslutad) return;
    renderaSkiktPanelDOM({
      rot, el, amne, lage, skiktHopfalld, rasterOpacitetVal, t, projektSvar, info, ekologi, luftSkissSvar,
      gyfUtciKontroller, bullerKontroller, kartLager, tillgangligaVektorer: tillgangligaVektorer(), vektorPa,
    });
  };

  const ritaAnalysPanel = (): void => {
    if (avslutad) return;
    ritaSkiktPanel();
    gyfUtciKontroller.sattAktivDoman(amne);
    bullerKontroller?.sattAktivDoman(amne);
    karta.ritaEkologiSkrivbord();
    const inne = el("ar-innehall");
    if (amne === "mikroklimat" || amne === "buller") {
      inne.hidden = true;
      inne.innerHTML = "";
      return;
    }
    inne.hidden = false;

    const pagar = arPagaende(t);
    const solUtdaterat = amne === "dagsljus" && !pagar && !solFel && bedomInstallningsStatus(t, amne, projektSvar?.vyer).solUtdaterat;
    const harSnabbskissForslag =
      t.dok.tillAndringar().length > 0 ||
      t.dok.figurer.size > 0 ||
      t.dok.tillFriaAndringar().length > 0 ||
      Boolean(t.scenario?.slug);
    const snabbskissHtml = amne === "dagsljus"
      ? snabbskissSteg2Html({ tillstand: snabbskissTillstandFor(projekt), harForslag: harSnabbskissForslag })
      : "";
    const solBlock = amne === "dagsljus"
      ? solValHtml(t.sol, solFel) + snabbskissHtml + (solUtdaterat ? `<p class="flode-liten flode-dampad ar-sol-utdaterad" role="status">Vald solinställning skiljer sig från visat resultat (eller saknar beräkning).</p>` : "")
      : "";
    const harKansighetLager = Boolean(ekologi?.lager?.kansighet_fore || ekologi?.lager?.kansighet_efter || ekologi?.lager?.kansighet_skillnad);
    const ekoLagerHtml = harKansighetLager ? ekoLagerVaxelHtml(amne, ekologi, ekoLagerVal, rollerNu()) : "";
    const dpcHtml = dpcTabellHtml(amne, ekologi);

    if (!vy || !r) {
      if (amne === LUFT_AMNE) {
        inne.innerHTML = luftUtanVyHtml({
          pagar, korningText: t.korning?.text ?? "", vaderLuftData, luftEmissionsVal, luftSkissSvar,
          antalValda: (bullerKontroller?.valdaTrafikLankar() ?? []).length, trafikSaknas, lasare: arLasare(roll),
          luftSkissLaddar, luftSkissFel, luftSkissVantText, harMall: aktivaAnalyser().length > 0, rapportHref: flodeAdress(projekt, "rapport"), luftVind,
        });
        return;
      }
      if (amne === "ekologi") {
        const ekoHtml = ekologiUtanVyHtml({
          info, harUnderlag: harEkologiUnderlag(info), natverkLista, valtNatverk, ekologi, ekologiFel,
          ekologiLaddar, ekologiVantText, underlag: underlag(), ekoLagerHtml, dpcHtml,
        });
        if (ekoHtml !== null) {
          inne.innerHTML = ekoHtml;
          return;
        }
      }
      const nulageKnappNamn = korKnappEtiketterForAmne(info, amne).nulage;
      inne.innerHTML = utanResultatHtml({
        amne, amnesnamn: AMNESNAMN[amne], pagar, korningText: t.korning?.text ?? "", resultatFel,
        nulageKnapp: nulageKnappNamn, solBlock,
      });
      return;
    }

    const vyer = vyerFor(kalla);
    const kallKnappar = [
      t.ritVyer.length > 0 ? `<button type="button" data-kalla="ritat" aria-pressed="${kalla === "ritat"}">Ditt förslag</button>` : "",
      t.lageVyer.length > 0 ? `<button type="button" data-kalla="lage" aria-pressed="${kalla === "lage"}">Nuläge (eget)</button>` : "",
      (projektSvar?.vyer?.length ?? 0) > 0 ? `<button type="button" data-kalla="projekt" aria-pressed="${kalla === "projekt"}">Projektets exempel</button>` : "",
    ].filter(Boolean);
    const kallVal = kallKnappar.length > 1 ? `<div class="flode-segment liten" role="group" aria-label="Resultatkälla">${kallKnappar.join("")}</div>` : "";
    const lagerBlock = snabbLagerHtml() + ekoLagerHtml;

    if (amne === LUFT_AMNE) {
      inne.innerHTML = luftMedVyHtml({
        kallVal, lagerBlock, korningId: vy.korning_id, roller: rollerNu(),
        tal: luftNyckeltal(r.tabeller, lagerPost(r, vy.fore_lager)?.scenario, lagerPost(r, vy.efter_lager)?.scenario),
        las: lasKartanForAmne(amne, vy, kartLageForAnalys(), info?.paahittat !== false),
        lageIdag: kalla === "lage", vaderLuftData, luftEmissionsVal, luftSkissSvar,
        antalValda: (bullerKontroller?.valdaTrafikLankar() ?? []).length, trafikSaknas, lasare: arLasare(roll),
        luftSkissLaddar, luftSkissFel, luftSkissVantText, harMall: aktivaAnalyser().length > 0, rapportHref: flodeAdress(projekt, "rapport"), luftVind,
      });
      return;
    }

    const u = underlag();
    const regn = amne === "vatten" ? korningRegnRad() : null;
    const vattenAnt = amne === "vatten" ? [...new Set((r.antaganden.vatten ?? []).flatMap((x) => [x.takvatten_text, x.avtappning_text]).filter((x): x is string => Boolean(x)))] : [];
    const natverkVal = amne === "ekologi" && natverkLista.length > 0
      ? `<label class="flode-liten">Habitatnätverk <select id="ar-natverk" aria-label="Habitatnätverk">${natverkLista.map((n) => `<option value="${esc(n.natverk_id)}"${n.natverk_id === (valtNatverk ?? ekologi?.artprofil_id) ? " selected" : ""}>${esc(n.visningsnamn)}</option>`).join("")}</select></label>`
      : "";
    const ekoKalla = amne === "ekologi" ? [resultatEtikett(ekologi), kallRad(ekologi), ...antagandeRader(ekologi), intervallForklaring(ekologi)].filter(Boolean) : [];
    const ekoVarning = amne === "ekologi" ? [...(ekologi?.varningar ?? []), ...(ekologiFel ? [`Ekologisvaret gick inte att hämta: ${ekologiFel}`] : [])] : [];

    if (kalla === "lage" || lage === "nulage") {
      const djupTxt = u.foreDjup_m !== null && u.foreDjup_m !== undefined ? formateraDjupCm(u.foreDjup_m) : "–";
      const volTxt = u.foreLagrat_m3 !== null && u.foreLagrat_m3 !== undefined ? `${formatera(u.foreLagrat_m3, 0)} m³` : "–";
      const utTxt = u.foreUt_m3 !== null && u.foreUt_m3 !== undefined ? `${formatera(u.foreUt_m3, 0)} m³` : null;
      const arStatiskVatten = amne === "vatten" && r.antaganden.analyser.some((a) => a.losare === "vatten.statisk_fyllning");
      let nulageTal = "";
      if (amne === "vatten") {
        const utRad = utTxt !== null ? `<div><dt>Avrunnet ut ur området</dt><dd>${esc(utTxt)}</dd></div>` : "";
        const statiskNot = arStatiskVatten
          ? `<p class="flode-liten flode-dampad">Statisk beräkning fyller lågpunkter upp till bräddpunkten; överskottet rinner vidare (Avrunnet). Fulla lågpunkter blir inte djupare vid större regn — välj Flöde i tid (dynamisk) eller 2D lokal tröghet för rinnande flödesdjup.</p>`
          : "";
        nulageTal = `<dl class="flode-tal"><div><dt>Största djup i nuläget</dt><dd>${esc(djupTxt)}</dd></div><div><dt>Stående vatten i lågpunkter</dt><dd>${esc(volTxt)}</dd></div>${utRad}</dl>${statiskNot}`;
      } else if (amne === "ekologi") {
        nulageTal = nulageEkologiTalHtml(u);
      }
      const ekoKallaHtml = ekoKalla.length > 0 ? `<ul class="flode-liten flode-dampad" id="rs-eko-kalla">${ekoKalla.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : "";
      const nulageOsakHtml = amne === "vatten" || amne === "dagsljus" ? osakerhetHtml(osakerhetVisning()) : "";
      const anm = [regn ? `Regn: ${regn}.` : "", ...vattenAnt.map((x) => `${x}.`), ...ekoVarning, `Körning ${vy.korning_id}.`].filter(Boolean).join(" ");
      const visatRegnHtml = regn ? `<p class="flode-liten ar-visat-regn" id="ar-visat-regn"><strong>Visat regn:</strong> ${esc(regn)}</p>` : "";
      inne.innerHTML = `${kallVal}${solBlock}${natverkVal}${lagerBlock}
        <h1 class="flode-h" id="ar-rubrik">Nuläge · ${esc(AMNESNAMN[amne])}</h1>
        ${visatRegnHtml}${nulageTal}${nulageOsakHtml}${dpcHtml}${ekoKallaHtml}
        <p class="flode-liten flode-dampad">${nulageTipsHtmlForAmne(amne)}</p>
        <p class="flode-liten flode-dampad">${esc(anm)}</p>
        <details class="flode-detalj"><summary>Så läser du kartan</summary><p class="flode-liten flode-dampad">${esc(lasKartanForAmne(amne, vy, "fore", info?.paahittat !== false))}</p></details>`;
      return;
    }

    const ingress = amne === "dagsljus" || amne === "ekologi" ? projektSvar?.avsnitt?.find((x) => x.id === amne)?.ingress : null;
    const raderRegn = [regn ? `Regn: ${regn}.` : "", ...vattenAnt.map((x) => `${x}.`), ingress ?? "", ...ekoVarning, `Körning ${vy.korning_id}.`].filter(Boolean).join(" ");
    const visatRegnHtml = regn ? `<p class="flode-liten ar-visat-regn" id="ar-visat-regn"><strong>Visat regn:</strong> ${esc(regn)}</p>` : "";
    const vyVal = vyer.length > 1
      ? `<div class="flode-chips liten" role="group" aria-label="Förändring">${vyer.map((v) => `<button type="button" data-vy="${esc(v.id)}" aria-pressed="${v.id === vy?.id}">${esc(v.efter_namn)}</button>`).join("")}</div>`
      : "";
    inne.innerHTML = `${kallVal}${vyVal}${solBlock}${natverkVal}${lagerBlock}${visatRegnHtml}${kroppHtml({
      slutsats: slutsats(amne, u), tal: nyckeltal(amne, u), jamforelse: jamforelse(amne, u), kalla: ekoKalla,
      anmarkning: raderRegn, osakerhet: amne === "ekologi" ? null : osakerhetVisning(),
      las: lasKartanForAmne(amne, vy, kartLageForAnalys(), info?.paahittat !== false),
    })}${dpcHtml}`;
  };
  ritaAnalysPanelRef = ritaAnalysPanel;

  // ---------- Laddning av resultatvy ----------
  const valjVy = async (ny: ProjektVy | null): Promise<void> => {
    const nr = ++seq;
    if (ny?.id !== vyBas?.id) valtNyckel = null;
    vyBas = ny;
    vy = ny;
    r = undefined;
    resultatFel = null;
    mark = null;
    ekologi = null;
    ekoLagerVal = "stromtathet";
    ekologiFel = null;
    ekologiLaddar = false;
    ekologiVantText = null;
    const ekoNr = ++ekologiSeq;
    if (ny) {
      // Felet visas som fel med Försök igen, inte som "Inga beräknade resultat" (W9).
      const ut = await laddaVyResultat<ResultatSvar, MarkSvar>(ny, {
        cache,
        hamtaResultat,
        hamtaMark: () =>
          amne === "ekologi" || amne === LUFT_AMNE || amne === "mikroklimat" || amne === "buller" || kalla === "lage" || ny.lage_idag
            ? null
            : lasJson<MarkSvar>(`/api/korningar/${encodeURIComponent(ny.korning_id)}/marksiffror?lager=${encodeURIComponent(ny.skillnad_lager)}`),
      });
      if (nr !== seq || avslutad) return;
      r = ut.r;
      mark = ut.mark;
      resultatFel = ut.fel;
      if (r) vy = tillampaVal() ?? ny;
    }
    if ((lage === "efter" || lage === "skillnad" || lage === "svep") && !harEfter()) lage = "nulage";
    if (amne === "ekologi" && harEkologiUnderlag(info)) ekologiLaddar = true;
    void karta.laddaTidsserie();
    gyfUtciKontroller.uppdateraKontext();
    if (amne === "ekologi") gyfUtciKontroller.sakerstallGyfLaddad?.();
    bullerKontroller?.uppdateraKontext();
    cadBimKontroller.uppdateraKontext();
    ritaAnalysPanel();
    ritaRegnOchKor();
    karta.synkaKarta();

    if (amne === "ekologi" && harEkologiUnderlag(info)) {
      void (async () => {
        let eko: EkologiMedLager | null = null;
        let ekoFel: string | null = null;
        if (natverkLista.length === 0) {
          natverkLista = await lasJson<{ natverk: typeof natverkLista }>("/api/ekologi/natverk")
            .then((s) => s.natverk.filter((n) => n.korbar && !n.lokalt))
            .catch(() => []);
          if (nr !== seq || ekoNr !== ekologiSeq || avslutad) return;
          ritaAnalysPanel();
        }
        const ekoFraga: EkologiAnalysFraga = {
          omrade_id: projekt,
          ...(valtNatverk ? { natverk: valtNatverk } : {}),
          ...(kalla === "ritat" && t.scenario ? { scenario: t.scenario.slug } : {}),
        };
        try {
          eko = await hamtaEkologiAnalys<EkologiMedLager>(ekoFraga, {
            vidVantan: (text) => {
              if (nr !== seq || ekoNr !== ekologiSeq || avslutad) return;
              ekologiVantText = text;
              ritaAnalysPanel();
            },
          });
        } catch (e) {
          ekoFel = e instanceof Error ? e.message : String(e);
        }
        if (nr !== seq || ekoNr !== ekologiSeq || avslutad) return;
        ekologiLaddar = false;
        ekologiVantText = null;
        ekologi = eko;
        ekologiFel = ekoFel;
        if ((lage === "efter" || lage === "skillnad" || lage === "svep") && !harEfter()) lage = "nulage";
        ritaAnalysPanel();
        ritaRegnOchKor();
        karta.synkaKarta();
      })();
    }
  };

  const valjAmne = async (ny: ResultatAmne): Promise<void> => {
    amne = ny;
    valtNyckel = null;
    if (amne !== "buller") bullerKontroller?.avbrytVagRitning();
    gyfUtciKontroller.sattAktivDoman(amne);
    bullerKontroller?.sattAktivDoman(amne);
    if (vyerFor(kalla).length === 0) {
      kalla = t.ritVyer.some((v) => v.avsnitt === ny) ? "ritat" : t.lageVyer.some((v) => v.avsnitt === ny) ? "lage" : "projekt";
    }
    const onskad = onskadVy ? vyerFor(kalla).find((v) => v.id === onskadVy) : undefined;
    onskadVy = null;
    await valjVy(onskad ?? vyerFor(kalla)[0] ?? null);
    ritaRegnOchKor();
  };

  // ---------- Körningar direkt från kartan ----------
  const korNulageNu = async (omfang: "aktivt" | "alla" = "aktivt"): Promise<void> => {
    const analyser = omfang === "alla" ? forvaldaAnalyser() : lage === "redigera" && aktivaAnalyser().length === 0 ? forvaldaAnalyser() : aktivaAnalyser();
    regnFel = valideraRegnVal(t.regn);
    forlustFel = valideraForlustVal(aktuellForlust(t), t.skyfallMetod);
    solFel = valideraSolVal(t.sol);
    if (!kanStartaKorningForAnalyser(analyser, regnFel, avtappningFel, solFel, forlustFel)) return;
    korAutoByt = "nulage";
    // Räkna alla (W7): varje ämne startas för sig, så att ett nekat ämne inte stoppar de andra.
    await startaLageIdag(t, analyser, undefined, { perAmne: omfang === "alla" });
  };

  const korForslagNu = async (omfang: "aktivt" | "alla" = "aktivt"): Promise<void> => {
    const analyser = omfang === "alla" ? forvaldaAnalyser() : lage === "redigera" && aktivaAnalyser().length === 0 ? forvaldaAnalyser() : aktivaAnalyser();
    regnFel = valideraRegnVal(t.regn);
    forlustFel = valideraForlustVal(aktuellForlust(t), t.skyfallMetod);
    solFel = valideraSolVal(t.sol);
    if (!kanStartaKorningForAnalyser(analyser, regnFel, avtappningFel, solFel, forlustFel)) return;
    // Ett tomt förslag räknas inte (W13): då skulle det senast sparade förslaget räknas i stället.
    if (stoppaTomtForslag(t)) return;
    const ok = await redigera.sparaNu();
    if (!ok || !t.scenario || avslutad) {
      if (lage !== "redigera") stallLage("redigera");
      return;
    }
    korAutoByt = "efter";
    await startaKorning(t, analyser, undefined, { perAmne: omfang === "alla" });
  };

  const synkaSnabbskiss = (): void => {
    if (avslutad) return;
    ritaAnalysPanel();
    karta.synkaKarta();
    karta.ritaTecken();
    karta.ritaAvlasning();
  };
  synkaSnabbskissRef = synkaSnabbskiss;

  const korSnabbskissNu = async (altLage?: "nulage" | "efter"): Promise<void> => {
    const ovriga = t.dok
      .tillFriaAndringar()
      .filter((a) => a.typ !== "byggnad_hojd" && a.typ !== "byggnad_bort");
    const andringar = [...t.dok.tillAndringar(), ...ovriga];
    const harTerrangFigurer = t.dok.figurer.size > 0 || ovriga.length > 0;
    const malLage: "nulage" | "efter" =
      altLage ??
      (lage === "redigera" ||
      lage === "efter" ||
      ((andringar.length > 0 || harTerrangFigurer) && lage !== "nulage")
        ? "efter"
        : "nulage");
    if (malLage === "efter" && harTerrangFigurer) {
      await redigera.sparaNu();
    }
    await korSnabbskiss(projekt, {
      lage: malLage,
      scenarioSlug: t.scenario?.slug ?? null,
      andringar,
      befintligaByggnader: info?.byggnader ?? [],
      harTerrangFigurer,
      onUppdatering: synkaSnabbskiss,
    });
  };

  const valjSnabbskissAnalys = (ny: "soltimmar_mark" | "svf_mark"): void => {
    vaxlaSnabbskissAnalys(projekt, ny);
    synkaSnabbskiss();
  };

  const valjSnabbskissLage = (ny: "nulage" | "efter"): void => {
    snabbskissTillstandFor(projekt).lage = ny;
    if (snabbskissTillstandFor(projekt).resultat) {
      void korSnabbskissNu(ny);
    } else {
      ritaAnalysPanel();
    }
  };

  let senastHanteradKorning: typeof t.korning = null;
  const avlyssnaKorning = vidKorning(() => {
    if (avslutad) return;
    ritaRegnOchKor();
    if (t.korning?.klar && t.korning !== senastHanteradKorning) {
      senastHanteradKorning = t.korning;
      const klaraAvsnitt = senasteKlaraAvsnitt(projekt);
      const harNyaKlara = !t.korning.fel || klaraAvsnitt.length > 0;
      if (harNyaKlara && t.korning.lage && t.lageVyer.length > 0) {
        kalla = "lage";
        if (korAutoByt === "nulage") lage = "nulage";
        korAutoByt = null;
        void valjAmne(valjAmneEfterKorning(amne, t.lageVyer, klaraAvsnitt));
        return;
      }
      if (harNyaKlara && !t.korning.lage && t.ritVyer.length > 0) {
        kalla = "ritat";
        if (korAutoByt === "efter") lage = "efter";
        korAutoByt = null;
        void valjAmne(valjAmneEfterKorning(amne, t.ritVyer, klaraAvsnitt));
        return;
      }
      korAutoByt = null;
    }
    ritaAnalysPanel();
  });
  avbryt.push(avlyssnaKorning);
  // Stängs arbetsytan slutar ekologiväntan (paket 2.3): anropet avbryts och återanropet släpps.
  avbryt.push(avbrytEkologiAnalys);
  avbryt.push(() => rensaSnabbskiss(projekt));

  // ---------- Mät- och sektionsverktyg ----------
  synkaMatOchBullerLinje = (): void => {
    const linje = mat.linje() ?? (amne === "buller" && lage !== "redigera" && lage !== "3d" ? (bullerKontroller?.vagLinje() ?? null) : null);
    a?.settMatLinje(linje);
    b?.settMatLinje(linje);
  };
  const synkaMarkorStil = (): void => {
    const v = redigera.hamtaVerktyg();
    a?.settMarkorstil(
      sektion.aktiv || mat.aktiv || (amne === "buller" && Boolean(bullerKontroller?.arRitarVag()))
        ? "crosshair"
        : lage === "redigera" && v && v.verktyg !== "valj" ? "crosshair" : "",
    );
  };
  synkaMarkorStilRef = synkaMarkorStil;
  mat.vidAndring(() => {
    if (mat.aktiv && sektion.aktiv) sektion.avsluta();
    if (mat.aktiv) bullerKontroller?.avbrytVagRitning();
    synkaMatOchBullerLinje();
    synkaMarkorStil();
    ritaVaxel();
  });
  let sektionVarKlar = false;
  sektion.vidAndring(() => {
    if (sektion.aktiv && mat.aktiv) mat.sattAktiv(false);
    if (sektion.aktiv) bullerKontroller?.avbrytVagRitning();
    const l = sektion.linje();
    const pts = l ? l.punkter.map((p) => [p.x, p.y] as [number, number]) : null;
    a?.settSektionLinje(pts);
    b?.settSektionLinje(pts);
    synkaMarkorStil();
    ritaVaxel();
    if (sektion.klar && !sektionVarKlar) {
      sektionVarKlar = true;
      void hamtaSektionForLinje();
    } else if (!sektion.klar) sektionVarKlar = false;
  });

  // ---------- Händelsehantering ----------
  const regnSolCtx = {
    t, rot, troskel,
    sattRegnFel: (v: string | null) => { regnFel = v; },
    sattForlustFel: (v: string | null) => { forlustFel = v; },
    sattAvtappningFel: (v: boolean) => { avtappningFel = v; },
    sattSolFel: (v: string | null) => { solFel = v; },
    ritaRegnOchKor, ritaAnalysPanel,
  };

  lyssna(rot, "click", (h) => {
    const target = h.target as Element;
    const m = target.closest<HTMLElement>(ARBETSYTA_KLICK_SELEKTOR);
    if (!m) return;
    if (m.dataset.skyfallMetod) {
      t.skyfallMetod = m.dataset.skyfallMetod === "2d" ? "2d" : "graf";
      regnFel = valideraRegnVal(t.regn);
      forlustFel = valideraForlustVal(aktuellForlust(t), t.skyfallMetod);
      sparaTillstand(t);
      ritaRegnOchKor();
      return;
    }
    if (m.id === OSAKERHET_KNAPP_ID) {
      if ((amne === "vatten" || amne === "dagsljus") && osakPa.has(amne)) {
        osakPa.delete(amne);
        ritaAnalysPanel();
        karta.synkaKarta();
      } else void laddaOsakerhet(amne);
      return;
    }
    if (hanteraRegnForlustSolKlick(m, regnSolCtx)) return;
    // Väntan på en beräkning (W1, W10) och nytt försök att hämta resultatet (W9).
    if (m.id === "ar-kor-avbryt") {
      avbrytVantan(t);
      return;
    }
    // Avbryt på de synkrona analysanropen (paket 2.3): slutar vänta, panelen visar beskedet.
    if (m.id === "ar-eko-avbryt") {
      avbrytEkologiAnalys();
      return;
    }
    if (m.id === "ar-luft-skiss-avbryt") {
      karta.avbrytLuftSkiss();
      return;
    }
    if (m.id === "ar-kor-fortsatt") {
      const forra = t.korning;
      void fortsattVanta(t).then((fann) => {
        if (fann || avslutad || t.korning !== forra || !forra) return;
        t.korning = {
          ...forra,
          kanFortsatta: false,
          fel: "Servern har ingen pågående beräkning för projektet. Ladda om sidan för att se det senaste resultatet, eller räkna igen.",
        };
        ritaRegnOchKor();
      });
      return;
    }
    if (m.id === "ar-resultat-igen") {
      if (vyBas) cache.delete(vyBas.korning_id);
      void valjVy(vyBas);
      return;
    }
    if (
      hanteraArbetsytaKlick(m, {
        projekt, rot, uiLage, kartLager, mat, sektion, vektorPa,
        hamtaInfo: () => info, hamtaAmne: () => amne, hamtaKalla: () => kalla,
        sattKalla: (k) => {
          kalla = k;
          const sc = aktivtOsakScenario();
          if ((osak.scenario ?? null) !== sc) {
            osak.vatten = null;
            osak.svf = null;
            osak.scenario = undefined;
            if ((amne === "vatten" || amne === "dagsljus") && osakPa.has(amne)) void laddaOsakerhet(amne);
          }
        },
        hamtaLage: () => lage, sattLageDirekt: (l) => { lage = l; },
        hamtaSkiktHopfalld: () => skiktHopfalld, sattSkiktHopfalld: (v) => { skiktHopfalld = v; },
        hamtaRedigera3dPa: () => redigera3dPa, hamtaEkologiSkrivbordData: () => ekologiSkrivbordData,
        hamtaKartaA: () => a, hamtaKartaB: () => b, hamtaBasLager: () => bas?.lagerListan() ?? [],
        sattBasLagerListan: (l) => { basLagerListan = l; }, sattEkoLagerVal: (v) => { ekoLagerVal = v; },
        sattValtNyckel: (v) => { valtNyckel = v; }, vyerFor, korLuftSkissNu: karta.korLuftSkissNu,
        korSnabbskissNu, valjSnabbskissAnalys, valjSnabbskissLage,
        laddaNerFil: karta.laddaNerFil, ritaSkiktPanel, ritaVaxel, ritaTecken: karta.ritaTecken,
        ritaGrundkarta: () => ritaGrundkarta(), rensaSanka: karta.rensaSanka, stallLage,
        lasAvKartcentrum: karta.lasAvKartcentrum, sattRedigera3d, hanteraDockKlick: karta.hanteraDockKlick,
        synkaKarta: karta.synkaKarta, ritaAnalysPanel, korNulageNu, korForslagNu, valjAmne, valjVy,
        tillampaVal: () => { vy = tillampaVal(); }, sattVektorer, laddaVektorer,
      })
    ) {
      return;
    }
    redigera.hanteraKlick(m);
  });

  lyssna(rot, "input", (h) => {
    const s = h.target as HTMLInputElement;
    if (hanteraRegnForlustSolInput(s, regnSolCtx)) return;
    if (karta.hanteraTidSliderInput(s)) return;
    if (redigera.hanteraInput(s)) return;
    hanteraArbetsytaInput(s, {
      rot, el, kartLager, sattRasterOpacitet: (v) => { rasterOpacitetVal = v; },
      sattBasLagerListan: (l) => { basLagerListan = l; }, hamtaBasLager: () => bas?.lagerListan() ?? [],
      sattSvep: (v) => { svep = v; }, uppdateraVy3d: () => vy3d?.uppdatera?.(), synkaKarta: karta.synkaKarta,
    });
  });

  lyssna(rot, "change", (h) => {
    const m = h.target as HTMLInputElement | HTMLSelectElement;
    if (m.id === "ar-luft-vind-klient" && m instanceof HTMLInputElement) {
      const vind = m.checked ? "klient" : "server";
      luftVind = { vind: luftVind?.vind ?? "server", webgpu: harWebGpu, sparar: true };
      ritaAnalysPanel();
      void lasJson<{ vind: "server" | "klient" }>(`${luftVindUrl}/vind`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ vind }),
      })
        .then((svar) => { luftVind = { vind: svar.vind, webgpu: harWebGpu }; })
        .catch((e: unknown) => { luftVind = { vind: luftVind?.vind ?? "server", webgpu: harWebGpu, fel: felMedRad(e) }; })
        .finally(() => { if (!avslutad && amne === LUFT_AMNE) ritaAnalysPanel(); });
      return;
    }
    if (
      hanteraLuftOchEkologiSkrivbordChange(m, {
        projekt, arAvslutad: () => avslutad, hamtaLuftEmissionsVal: () => luftEmissionsVal,
        sattLuftEmissionsVal: (v) => { luftEmissionsVal = v; },
        sattLuftEmissionFil: (text, fmt) => { luftEmissionText = text; luftEmissionFormat = fmt; },
        sattLuftSkissFel: (v) => { luftSkissFel = v; },
        hamtaEkologiSkrivbordData: () => ekologiSkrivbordData, sattEkologiSkrivbordData: (v) => { ekologiSkrivbordData = v; },
        hamtaEkologiSkrivbordLagerVal: () => ekologiSkrivbordLagerVal, sattEkologiSkrivbordLagerVal: (v) => { ekologiSkrivbordLagerVal = v; },
        sattEkologiSkrivbordLaddar: (v) => { ekologiSkrivbordLaddar = v; }, sattEkologiSkrivbordFel: (v) => { ekologiSkrivbordFel = v; },
        ritaAnalysPanel, ritaEkologiSkrivbord: karta.ritaEkologiSkrivbord, synkaEkologiSkrivbordKarta: karta.synkaEkologiSkrivbordKarta,
        hamtaLasare: () => arLasare(roll),
      })
    ) return;
    if (hanteraRegnForlustSolChange(m, regnSolCtx)) return;
    if (
      hanteraArbetsytaChange(m, {
        kartLager, vektorPa, vektorGrans, hamtaBasLager: () => bas?.lagerListan() ?? [],
        sattBasLagerListan: (l) => { basLagerListan = l; },
        sattVisaVattenUnder: (v) => { visaVattenUnder = v; }, sattVisaFlodeUnder: (v) => { visaFlodeUnder = v; },
        sattVisaTak: (v) => { visaTak = v; }, sattValtNatverk: (v) => { valtNatverk = v; },
        hamtaVy: () => vy, rensaSanka: karta.rensaSanka, synkaKarta: karta.synkaKarta,
        ritaSkiktPanel, ritaAnalysPanel, sattVektorer, ritaTecken: karta.ritaTecken, laddaVektorer, valjVy,
      })
    ) return;
    redigera.hanteraChange(m);
  });

  kopplaTangentbordsHandelser({
    rot, el, ac, avbryt, mat, sektion, hamtaAmne: () => amne, hamtaLage: () => lage,
    hamtaBullerKontroller: () => bullerKontroller,
    hamtaVerktygTangent: () => { const v = redigera.hamtaVerktyg(); return v ? (h) => v.tangent(h) : null; },
    valjAmne, stegPil: (tangent, finsteg) => karta.stegPil(tangent, finsteg),
    lasAvKartcentrum: karta.lasAvKartcentrum, rensaCentrumAvlasning: karta.rensaCentrumAvlasning,
    synkaMarkorStil, visaHjalp,
  });

  // ---------- Initiering ----------
  const klar = (async () => {
    try {
      [projektSvar, info, , roll] = await Promise.all([
        hamtaProjekt(projekt).catch((e: unknown) => {
          if (e instanceof ApiFel && e.status === 404) return null;
          throw e;
        }),
        hamtaProjektInfo(projekt),
        aterladdaSparadeVyer(t, { lageIdagStatus, scenarioStatus, listaScenarier }),
        // Rollen som servern lämnar ut i projektlistan (W12); utan svar avgör servern som förut.
        hamtaProjektRoll(projekt, () => hamtaProjektLista()),
      ]);
      if (!lageTillatetForRoll(lage, roll)) lage = "nulage";
    } catch (e) {
      el("ar-laddar").innerHTML = felBeskedHtml(sidFel(e, "Kartan", kontoLage(), `/#/p/${encodeURIComponent(projekt)}/karta`), esc);
      kopplaLaddaOm(el("ar-laddar"));
      return;
    }
    if (avslutad) return;
    el("ar-laddar").hidden = true;
    gyfUtciKontroller.sattStandardProfil(forvaldGyfProfilForKommun(info.kommun, info.geografi));

    const kallText = projektKallaText(info);
    if (kallText) {
      el("ar-projektkalla").textContent = kallText;
      el("ar-projektkalla").hidden = false;
    }

    skapaDokFor(t, info);
    const dok = t.dok;
    if (dok.lager.length === 0) dok.sattLager(info.ritlager?.lager ?? []);

    a = skapaKarta(el("ar-a"), info);
    kopplaKartKallbacksOchPekare(a, {
      mat, sektion, hamtaB: () => b, hamtaAmne: () => amne, hamtaLage: () => lage,
      hamtaBullerKontroller: () => bullerKontroller, hamtaVerktyg: () => redigera.hamtaVerktyg(),
      planeraRitning: redigera.planeraRitning, uppdateraSkalstock: karta.uppdateraSkalstock,
      planeraAvlasning: karta.planeraAvlasning, visaSanka: karta.visaSanka, synkaMarkorStil, visaHjalp,
    });

    laddaProjektTillaggslager({
      projekt, signal: ac.signal, arAvslutad: () => avslutad, hamtaAmne: () => amne,
      bullerKontroller, gyfUtciKontroller,
      sattTrafikLankar: (v) => { trafikLankar = v; },
      sattTrafikSaknas: (v) => { trafikSaknas = v; },
      sattVaderLuftData: (v) => { vaderLuftData = v; },
      sattEkologiSkrivbord: (data, val) => { ekologiSkrivbordData = data; ekologiSkrivbordLagerVal = val; },
      synkaTrafikKarta: karta.synkaTrafikKarta, ritaAnalysPanel,
      ritaEkologiSkrivbord: karta.ritaEkologiSkrivbord, synkaEkologiSkrivbordKarta: karta.synkaEkologiSkrivbordKarta,
    });

    void lasJson<{ vind: "server" | "klient" }>(luftVindUrl, { signal: ac.signal })
      .then((svar) => {
        if (avslutad) return;
        luftVind = { vind: svar.vind, webgpu: harWebGpu };
        if (amne === LUFT_AMNE) ritaAnalysPanel();
      })
      .catch(() => undefined);

    bas = new BasLager(a, info, kartLager);
    bas.registrera(projekt);
    ritaGrundkarta = (): void => {
      const gkEl = el("ar-grundkarta");
      const nu = aktuellGrundkarta(kartLager);
      gkEl.innerHTML = grundkartvalHtml(nu.val, nu.opacitet, tillgangligaGrundkartor(kartLager), uiLage.grundkartaOppen);
      gkEl.hidden = false;
    };
    const synkaBas = (): void => {
      if (!bas) return;
      basLagerListan = bas.lagerListan();
      ritaGrundkarta();
      ritaSkiktPanel();
      karta.synkaKarta();
    };
    kartLager.vidAndring(() => { ritaGrundkarta(); ritaSkiktPanel(); });
    ritaGrundkarta();
    monteraLagerpanel(el("ar-lagerpanel"), kartLager, { andrad: synkaBas, taBort: (id) => taBortUnderlag(projekt, bas!, id), grupper: ["underlag", "geometri"] });
    monteraRitlagerpanel(el("ar-ritlager"), dok, info.ritlager?.roller ?? [], { andrad: () => redigera.planeraRitning() });
    monteraUnderlagForm(el("ar-underlag"), projekt, bas, ac.signal);
    void bas.ladda(projekt).then(synkaBas);

    await redigera.initieraVerktyg(info);

    const vyUtanLank = new URLSearchParams(window.location.hash.split("?")[1] ?? "").get("vy");
    const vyAvLank = vyUtanLank ? projektSvar?.vyer.find((v) => v.id === vyUtanLank) : undefined;
    kalla = vyAvLank ? "projekt" : t.ritVyer.length > 0 && !t.korning?.lage ? "ritat" : t.lageVyer.length > 0 ? "lage" : "projekt";
    if (vyAvLank) {
      amne = vyAvLank.avsnitt as ResultatAmne;
      onskadVy = vyAvLank.id;
    }
    ritaSkiktPanel();
    ritaRegnOchKor();
    await valjAmne(amne);
    // Efter en omladdning mitt i en beräkning: följ den igen så att förloppet och resultatet syns (W10).
    if (!avslutad) void aterupptaKorning(t);
    if (lage === "redigera") redigera.planeraRitning();
    karta.uppdateraSkalstock(a.meterPerPx());
    window.requestAnimationFrame(() => window.requestAnimationFrame(() => a?.matOm()));
  })();

  return {
    klar,
    avsluta: () => {
      avslutad = true;
      for (const post of vektorAvbryt.values()) post.ctrl.abort();
      vektorAvbryt.clear();
      vektorLaddar.clear();
      planera3d.avbryt();
      ac.abort();
      for (const f of avbryt) f();
      vy3d?.avmontera();
      vy3dDock?.avmontera();
      b?.avsluta();
      a?.avsluta();
      bas?.avsluta();
    },
  };
}
