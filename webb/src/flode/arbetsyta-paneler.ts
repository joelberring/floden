/*
 * Skiktpanel, osäkerhetsladdning, underlagsbygge och panel-/tangentbordshändelser
 * för Steg 2 · Karta & analys (arbetsyta).
 * Inga direkta webbläsar-/WebGL-beroenden: fullt importbar direkt i Node 24.
 */
import { LASARE_TEXT } from "./roll.ts";
import { lasJson } from "../api.ts";
import type { ResultatSvar } from "../fragor-typer.ts";
import type { BifurkationsPunktPost, ProjektInfo } from "../karta/kartapi.ts";
import type { AnalysVektor, Kartmotor, RasterLager } from "../karta/kartmotor.ts";
import type { LagerLista } from "../karta/lager.ts";
import { OSM_ID } from "../karta/osm.ts";
import { OVERFALL_LAGER_ID, overfallLager, ritadeOverfall } from "../karta/overfall.ts";
import type { Ritverktyg } from "../karta/ritverktyg.ts";
import type { ArbetsLage } from "../kartforklaring.ts";
import { swerefTillWgs84 } from "../sweref.ts";
import { formatera, formateraHogst } from "../tal.ts";
import type { ProjektSvar, ProjektVy } from "../types.ts";
import {
  GRANSER,
  OSAKER_DATA_LAGER_ID,
  gransVarde,
  osakerDataKryssHtml,
  vektorTillKarta,
  type VektorSlag,
  type VektorSvar,
} from "./analyslager.ts";
import {
  AMNEN_ORDNING,
  AMNESNAMN,
  arKartcentrumKortkommando,
  arPilTangent,
  bytesTillBase64,
  harEkologiUnderlag,
  klammaRasterOpacitet,
  lagerPost,
  sha256HexAvText,
  skiktDomanerHtml,
  skiktLagerHtml,
  skiktVaxlaEtikett,
  skiktVaxlaIkon,
  type DomanStatusIndata,
  type EkologiFaltlagerApiPost,
  type EkologiMedLager,
  type Kalla,
  type MarkSvar,
  type PlaneringsDoman,
  type ProjektEkologiSkrivbordApiSvar,
  type ProjektVaderLuftApiSvar,
  type ResultatAmne,
} from "./arbetsyta-hjalp.ts";
import { projektTrafikUrl, tolkaProjektTrafikGeoJson, type BullerKontroller, type TrafikLank } from "./bullerflik.ts";
import {
  exporteraFaltchecklistaCsv,
  exporteraFaltchecklistaMarkdown,
  standardSkrivbordLagerVal,
  valideraFaltlagerFil,
  type EkologiSkrivbordLagerId,
} from "./ekologi_skrivbord.ts";
import { aktuellGrundkarta, tillampaGrundkarta, type GrundkartaVal } from "./grundkartval.ts";
import type { GyfUtciKontroller, PlatsensVaderUtciInfo } from "./gyf-utci.ts";
import { arPagaende } from "./korning.ts";
import { LUFT_AMNE, trafikSaknasText, type EmissionsKallaVal, type LuftSkissAnalysSvar } from "./luftflik.ts";
import type { MatVerktyg } from "./matverktyg.ts";
import { flaskhalsPunkter, type Amne, type Underlag } from "./nyckeltal.ts";
import { osakerhetTal, overfallRader, type OsakerhetSvar } from "./osakerhet.ts";
import type { OsakerhetVisning } from "./panelhtml.ts";
import { BYGGNADER_ID, HOJDKURVOR_ID } from "./rasterlager.ts";
import type { SektionVerktyg } from "./sektion.ts";
import { sparaArbetsytaUiLage, type ArbetsytaUiLage, type FlodeTillstand } from "./tillstand.ts";

export function byggUnderlag(indata: {
  r: ResultatSvar | undefined;
  vy: ProjektVy | null;
  amne: ResultatAmne;
  mark: MarkSvar | null;
  ekologi: EkologiMedLager | null;
}): Underlag {
  const { r, vy, amne, mark, ekologi } = indata;
  const fore = lagerPost(r, vy?.fore_lager ?? null);
  const efter = lagerPost(r, vy?.efter_lager ?? null);
  const tab = r?.tabeller.find((x) => x.analys === (amne === "vatten" ? "skyfall" : "sol"));
  const rad = (sc: string | undefined): Record<string, unknown> | undefined =>
    tab?.rader.find((x) => x.scenario === sc)?.varden;
  const num = (o: Record<string, unknown> | undefined, k: string): number | null =>
    typeof o?.[k] === "number" ? (o[k] as number) : null;
  const rf = rad(fore?.scenario);
  const re = rad(efter?.scenario);
  return {
    troskel: mark?.troskel ?? null,
    siffror: mark?.siffror ?? null,
    ekologi,
    foreDjup_m: num(rf, "max_djup_m"),
    efterDjup_m: num(re, "max_djup_m"),
    foreLagrat_m3: num(rf, "lagrat_m3"),
    efterLagrat_m3: num(re, "lagrat_m3"),
    foreUt_m3: num(rf, "ut_m3"),
    efterUt_m3: num(re, "ut_m3"),
  };
}

export function byggOsakerhetVisning(indata: {
  amne: ResultatAmne;
  osak: OsakerhetSvar;
  osakPa: ReadonlySet<Amne>;
  osakLaddar: boolean;
  kartLager: LagerLista;
  overfall: readonly BifurkationsPunktPost[];
  arForslag?: boolean;
}): OsakerhetVisning {
  const { amne, osak, osakPa, osakLaddar, kartLager, overfall, arForslag } = indata;
  const a2: Amne = amne === "vatten" || amne === "dagsljus" ? amne : "ekologi";
  const arOsakAmne = amne === "vatten" || amne === "dagsljus";
  return {
    pa: arOsakAmne && osakPa.has(a2),
    laddar: osakLaddar,
    tal: osakerhetTal(a2, osak),
    rader: amne === "vatten" ? overfallRader(osak.bifurkation) : [],
    fel: osak.fel,
    overfallLager:
      amne === "vatten" && osak.bifurkation
        ? { synlig: Boolean(kartLager.hamta(OVERFALL_LAGER_ID)?.synlig), antal: overfall.length }
        : null,
    arForslag: Boolean(arForslag ?? (osak.vatten?.lage === "efter" || osak.svf?.lage === "efter")),
  };
}

export function samlaTillgangligaVyerSet(
  projektSvar: ProjektSvar | null,
  t: FlodeTillstand,
  luftSkissSvar: LuftSkissAnalysSvar | null,
): Set<string> {
  const s = new Set<string>();
  for (const v of [...(projektSvar?.vyer ?? []), ...t.ritVyer, ...t.lageVyer]) {
    if (v?.avsnitt) s.add(v.avsnitt);
  }
  if (luftSkissSvar !== null) s.add(LUFT_AMNE);
  return s;
}

export function renderaSkiktPanelDOM(indata: {
  rot: HTMLElement;
  el: <T extends HTMLElement>(id: string) => T;
  amne: ResultatAmne;
  lage: ArbetsLage;
  skiktHopfalld: boolean;
  rasterOpacitetVal: number;
  t: FlodeTillstand;
  projektSvar: ProjektSvar | null;
  info: ProjektInfo | null;
  ekologi: EkologiMedLager | null;
  luftSkissSvar: LuftSkissAnalysSvar | null;
  gyfUtciKontroller: GyfUtciKontroller;
  bullerKontroller: BullerKontroller | null;
  kartLager: LagerLista;
  tillgangligaVektorer: readonly VektorSlag[];
  vektorPa: ReadonlySet<VektorSlag>;
}): void {
  const {
    rot,
    el,
    amne,
    lage,
    skiktHopfalld,
    rasterOpacitetVal,
    t,
    projektSvar,
    info,
    ekologi,
    luftSkissSvar,
    gyfUtciKontroller,
    bullerKontroller,
    kartLager,
    tillgangligaVektorer,
    vektorPa,
  } = indata;
  const panel = el("ar-skikt-panel");
  const huvud = el("ar-skikt-huvud");
  const kropp = el("ar-skikt-kropp");
  const flikarEl = el("ar-flikar");
  const lagerEl = el("ar-skikt-lager");
  const opSlider = rot.querySelector<HTMLInputElement>("#ar-raster-opacitet");
  const opUt = rot.querySelector<HTMLElement>("#ar-raster-opacitet-ut");

  const aktivFokusAmne =
    document.activeElement instanceof HTMLElement && flikarEl.contains(document.activeElement)
      ? document.activeElement.dataset.amne
      : null;

  panel.classList.toggle("ar-skikt-hopfalld", skiktHopfalld);
  kropp.hidden = skiktHopfalld;
  const aktivDoman = (AMNEN_ORDNING as readonly string[]).includes(amne) ? (amne as PlaneringsDoman) : "vatten";
  kropp.dataset.skiktAmne = aktivDoman;
  const titelEl = huvud.querySelector<HTMLElement>("#ar-skikt-titel");
  if (titelEl) titelEl.textContent = AMNESNAMN[aktivDoman];
  const vaxlaEl = rot.querySelector<HTMLButtonElement>("#ar-skikt-vaxla");
  if (vaxlaEl) {
    const etikett = skiktVaxlaEtikett(skiktHopfalld, aktivDoman);
    vaxlaEl.setAttribute("aria-expanded", String(!skiktHopfalld));
    vaxlaEl.setAttribute("aria-label", etikett);
    vaxlaEl.title = etikett;
    vaxlaEl.innerHTML = skiktVaxlaIkon(skiktHopfalld);
  }

  const gyfVs = gyfUtciKontroller.status();
  const bl = bullerKontroller?.status() ?? { laddar: false, harSvar: false, ritarVag: false };
  const statusIndata: DomanStatusIndata = {
    aktivDoman: amne,
    pagarK20: arPagaende(t),
    harVyer: samlaTillgangligaVyerSet(projektSvar, t, luftSkissSvar),
    harNmd: harEkologiUnderlag(info),
    ekologiHarSvar: ekologi !== null,
    gyfLaddar: gyfVs.gyfLaddar,
    gyfHarSvar: gyfVs.gyfHarSvar,
    vsLaddar: gyfVs.vsLaddar,
    vsHarSvar: gyfVs.vsHarSvar,
    bullerLaddar: bl.laddar,
    bullerHarSvar: bl.harSvar,
  };
  flikarEl.innerHTML = skiktDomanerHtml(amne, statusIndata);
  if (aktivFokusAmne) {
    flikarEl.querySelector<HTMLElement>(`[data-amne="${aktivFokusAmne}"]`)?.focus();
  }

  lagerEl.innerHTML = skiktLagerHtml({
    basSynlig: {
      osm: Boolean(kartLager.hamta(OSM_ID)?.synlig),
      hojdkurvor: Boolean(kartLager.hamta(HOJDKURVOR_ID)?.synlig),
      byggnader: Boolean(kartLager.hamta(BYGGNADER_ID)?.synlig),
    },
    tillgangligaVektorer,
    aktivaVektorer: vektorPa,
  });
  const osakerLagerDef = kartLager.hamta(OSAKER_DATA_LAGER_ID);
  if (osakerLagerDef?.data?.finns === true) {
    const lista = lagerEl.querySelector<HTMLElement>(".ar-skikt-krysslista");
    if (lista) lista.insertAdjacentHTML("beforeend", osakerDataKryssHtml(osakerLagerDef.synlig));
  }

  const opPct = Math.round(klammaRasterOpacitet(rasterOpacitetVal) * 100);
  if (opSlider && document.activeElement !== opSlider) opSlider.value = String(opPct);
  if (opUt) opUt.textContent = `${opPct}\u202F%`;
  const kartEl = rot.querySelector<HTMLElement>(".ar-karta");
  kartEl?.classList.toggle("har-skikt-panel", lage !== "redigera" && !skiktHopfalld);
  kartEl?.classList.toggle("har-skikt-flikar", lage !== "redigera");
  kartEl?.classList.toggle("har-ritpanel", lage === "redigera");
}

export async function korLaddaOsakerhet(indata: {
  ny: ResultatAmne;
  projekt: string;
  scenario?: string | null;
  osak: OsakerhetSvar;
  osakPa: Set<Amne>;
  kartLager: LagerLista;
  arAvslutad: () => boolean;
  sattOsakLaddar: (v: boolean) => void;
  sattOverfall: (v: BifurkationsPunktPost[]) => void;
  ritaAnalysPanel: () => void;
  ritaRegnOchKor: () => void;
  synkaKarta: () => void;
  hamtaVattenIntervall: (
    projekt: string,
    klimatfaktor_intervall?: [number, number],
    scenario?: string | null,
  ) => Promise<NonNullable<OsakerhetSvar["vatten"]>>;
  hamtaBifurkationer: (projekt: string) => Promise<NonNullable<OsakerhetSvar["bifurkation"]>>;
  hamtaSvfIntervall: (
    projekt: string,
    osakerhet_byggnad_m?: number,
    antal_riktningar?: number,
    scenario?: string | null,
  ) => Promise<NonNullable<OsakerhetSvar["svf"]>>;
}): Promise<void> {
  const { ny, projekt, osak, osakPa, kartLager } = indata;
  const sc = indata.scenario ?? null;
  if (ny !== "vatten" && ny !== "dagsljus") return;
  osakPa.add(ny);
  osak.fel = [];
  if ((osak.scenario ?? null) !== sc) {
    osak.vatten = null;
    osak.svf = null;
    osak.scenario = sc;
  }
  const behovs = ny === "vatten" ? !osak.vatten || !osak.bifurkation : !osak.svf;
  if (!behovs) {
    indata.ritaAnalysPanel();
    indata.synkaKarta();
    return;
  }
  indata.sattOsakLaddar(true);
  indata.ritaAnalysPanel();
  const msg = (e: unknown): string => (e instanceof Error ? e.message : String(e));
  if (ny === "vatten") {
    const [v, bRes] = await Promise.allSettled([
      indata.hamtaVattenIntervall(projekt, [1.0, 1.25], sc),
      indata.hamtaBifurkationer(projekt),
    ]);
    if (v.status === "fulfilled") osak.vatten = v.value;
    else osak.fel.push(`Skyfallsintervallet gick inte att hämta: ${msg(v.reason)}`);
    if (bRes.status === "fulfilled") {
      osak.bifurkation = bRes.value;
      const ov = ritadeOverfall(bRes.value.punkter);
      indata.sattOverfall(ov);
      kartLager.registrera(overfallLager(ov.length));
    } else osak.fel.push(`Överfallen gick inte att hämta: ${msg(bRes.reason)}`);
  } else {
    try {
      osak.svf = await indata.hamtaSvfIntervall(projekt, 1.0, 16, sc);
    } catch (e) {
      osak.fel.push(`Soluppskattningen gick inte att hämta: ${msg(e)}`);
    }
  }
  indata.sattOsakLaddar(false);
  if (indata.arAvslutad()) return;
  indata.ritaAnalysPanel();
  indata.ritaRegnOchKor();
  indata.synkaKarta();
}

export function hanteraEkologiChecklistaExport(
  fmt: string,
  projekt: string,
  projektNamn: string,
  data: ProjektEkologiSkrivbordApiSvar | null,
  laddaNerFil: (innehall: string, filnamn: string, mime: string) => void,
): void {
  const rader = data?.faltchecklista ?? [];
  if (fmt === "md") {
    laddaNerFil(
      exporteraFaltchecklistaMarkdown(rader, projektNamn),
      `nvi-checklista-${projekt}.md`,
      "text/markdown;charset=utf-8",
    );
  } else if (fmt === "csv") {
    laddaNerFil(exporteraFaltchecklistaCsv(rader), `nvi-checklista-${projekt}.csv`, "text/csv;charset=utf-8");
  }
}

export function hanteraLuftOchEkologiSkrivbordChange(
  m: HTMLInputElement | HTMLSelectElement,
  ctx: {
    projekt: string;
    arAvslutad: () => boolean;
    hamtaLuftEmissionsVal: () => EmissionsKallaVal;
    sattLuftEmissionsVal: (v: EmissionsKallaVal) => void;
    sattLuftEmissionFil: (text: string, fmt: "csv" | "toml") => void;
    sattLuftSkissFel: (v: string | null) => void;
    hamtaEkologiSkrivbordData: () => ProjektEkologiSkrivbordApiSvar | null;
    sattEkologiSkrivbordData: (v: ProjektEkologiSkrivbordApiSvar) => void;
    hamtaEkologiSkrivbordLagerVal: () => Record<EkologiSkrivbordLagerId, boolean>;
    sattEkologiSkrivbordLagerVal: (v: Record<EkologiSkrivbordLagerId, boolean>) => void;
    sattEkologiSkrivbordLaddar: (v: boolean) => void;
    sattEkologiSkrivbordFel: (v: string | null) => void;
    ritaAnalysPanel: () => void;
    ritaEkologiSkrivbord: () => void;
    synkaEkologiSkrivbordKarta: () => void;
    /** Sant för rollen läsare (W12): importen skickas inte. */
    hamtaLasare?: () => boolean;
  },
): boolean {
  if (m instanceof HTMLInputElement && m.name === "ar-luft-emissionskalla") {
    ctx.sattLuftEmissionsVal({
      ...ctx.hamtaLuftEmissionsVal(),
      lage: m.value === "skiss_schablon" ? "skiss_schablon" : "egen_tabell",
    });
    ctx.sattLuftSkissFel(null);
    ctx.ritaAnalysPanel();
    return true;
  }
  if (m.id === "ar-luft-schablon-bekrafta" && m instanceof HTMLInputElement) {
    ctx.sattLuftEmissionsVal({ ...ctx.hamtaLuftEmissionsVal(), schablonBekraftad: m.checked });
    ctx.sattLuftSkissFel(null);
    ctx.ritaAnalysPanel();
    return true;
  }
  if (m.id === "ar-luft-emission-fil" && m instanceof HTMLInputElement) {
    const fil = m.files?.[0];
    m.value = "";
    if (!fil) return true;
    const arToml = fil.name.toLowerCase().endsWith(".toml");
    void fil.text().then(async (text) => {
      if (ctx.arAvslutad()) return;
      ctx.sattLuftEmissionFil(text, arToml ? "toml" : "csv");
      const sha = await sha256HexAvText(text);
      if (ctx.arAvslutad()) return;
      ctx.sattLuftEmissionsVal({
        ...ctx.hamtaLuftEmissionsVal(),
        lage: "egen_tabell",
        egenFilnamn: fil.name,
        egenSha256: sha,
      });
      ctx.sattLuftSkissFel(null);
      ctx.ritaAnalysPanel();
    });
    return true;
  }
  if (m.dataset.ekologiSkrivbordLager && m instanceof HTMLInputElement) {
    const id = m.dataset.ekologiSkrivbordLager as EkologiSkrivbordLagerId;
    ctx.sattEkologiSkrivbordLagerVal({ ...ctx.hamtaEkologiSkrivbordLagerVal(), [id]: m.checked });
    ctx.synkaEkologiSkrivbordKarta();
    return true;
  }
  if (m.dataset.ekologiFaltlagerFil !== undefined && m instanceof HTMLInputElement) {
    const fil = m.files?.[0];
    m.value = "";
    if (!fil) return true;
    if (ctx.hamtaLasare?.()) {
      ctx.sattEkologiSkrivbordFel(LASARE_TEXT);
      ctx.ritaEkologiSkrivbord();
      return true;
    }
    const check = valideraFaltlagerFil(fil.name, fil.size);
    if (!check.ok) {
      ctx.sattEkologiSkrivbordFel(check.fel);
      ctx.ritaEkologiSkrivbord();
      return true;
    }
    ctx.sattEkologiSkrivbordLaddar(true);
    ctx.sattEkologiSkrivbordFel(null);
    ctx.ritaEkologiSkrivbord();
    void fil
      .arrayBuffer()
      .then((buf) =>
        lasJson<EkologiFaltlagerApiPost>(
          `/api/projekt/${encodeURIComponent(ctx.projekt)}/ekologi/faltlager`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              filnamn: fil.name,
              innehall_base64: bytesTillBase64(new Uint8Array(buf)),
            }),
          },
        ),
      )
      .then((svar) => {
        if (ctx.arAvslutad()) return;
        const nu = ctx.hamtaEkologiSkrivbordData();
        if (nu) {
          ctx.sattEkologiSkrivbordData({ ...nu, faltlager: svar });
        } else {
          ctx.sattEkologiSkrivbordData({
            projekt_id: ctx.projekt,
            har_skrivbord: false,
            sammanfattning: {
              skyddad_natur_tillganglig: false,
              artfynd_tillganglig: false,
              skyddade_omraden: { antal: 0, antal_overlappar_karna: 0, overlapp_karna_m2: 0, minsta_avstand_m: null },
              skogliga_varden: {
                antal: 0,
                antal_overlappar_karna: 0,
                overlapp_karna_m2: 0,
                minsta_avstand_m: null,
                antal_nyckelbiotoper: 0,
                antal_sumpskogar: 0,
              },
              vmi: { tillganglig: false, antal_polygoner: 0, overlapp_karna_m2: 0 },
              artfynd_publika: null,
            },
            faltlager: svar,
          });
        }
        ctx.sattEkologiSkrivbordLagerVal({
          ...ctx.hamtaEkologiSkrivbordLagerVal(),
          faltlager: svar.antal_objekt > 0,
        });
        ctx.sattEkologiSkrivbordFel(null);
      })
      .catch((e: unknown) => {
        if (ctx.arAvslutad()) return;
        ctx.sattEkologiSkrivbordFel(e instanceof Error ? e.message : String(e));
      })
      .finally(() => {
        if (ctx.arAvslutad()) return;
        ctx.sattEkologiSkrivbordLaddar(false);
        ctx.ritaEkologiSkrivbord();
        ctx.synkaEkologiSkrivbordKarta();
      });
    return true;
  }
  return false;
}

export function kopplaTangentbordsHandelser(ctx: {
  rot: HTMLElement;
  el: <T extends HTMLElement>(id: string) => T;
  ac: AbortController;
  avbryt: Array<() => void>;
  mat: MatVerktyg;
  sektion: SektionVerktyg;
  hamtaAmne: () => ResultatAmne;
  hamtaLage: () => ArbetsLage;
  hamtaBullerKontroller: () => BullerKontroller | null;
  hamtaVerktygTangent: () => ((h: KeyboardEvent) => boolean) | null;
  valjAmne: (ny: ResultatAmne) => Promise<void>;
  stegPil: (tangent: "ArrowUp" | "ArrowDown" | "ArrowLeft" | "ArrowRight", finsteg: boolean) => void;
  lasAvKartcentrum: () => void;
  rensaCentrumAvlasning: () => boolean;
  synkaMarkorStil: () => void;
  visaHjalp: () => void;
}): void {
  const { rot, el, ac, avbryt, mat, sektion } = ctx;

  // Tangentbord på ämnesflikar (piltangenter, Home/End genom alla 6 domäner)
  el("ar-flikar").addEventListener(
    "keydown",
    (h) => {
      const ke = h as KeyboardEvent;
      const k = ke.key;
      if (
        k === "ArrowRight" ||
        k === "ArrowDown" ||
        k === "ArrowLeft" ||
        k === "ArrowUp" ||
        k === "Home" ||
        k === "End"
      ) {
        ke.preventDefault();
        const n = AMNEN_ORDNING.length;
        const idx = Math.max(0, AMNEN_ORDNING.indexOf(ctx.hamtaAmne()));
        const nasta =
          k === "Home"
            ? (AMNEN_ORDNING[0] as PlaneringsDoman)
            : k === "End"
              ? (AMNEN_ORDNING[n - 1] as PlaneringsDoman)
              : (AMNEN_ORDNING[(idx + (k === "ArrowRight" || k === "ArrowDown" ? 1 : n - 1)) % n] as PlaneringsDoman);
        void ctx
          .valjAmne(nasta)
          .then(() => rot.querySelector<HTMLElement>(`#ar-flikar [data-amne="${ctx.hamtaAmne()}"]`)?.focus());
      }
    },
    { signal: ac.signal },
  );

  // Tangentbord på fokuserad kartbehållare (#ar-a): piltangenter flyttar och läser av kartcentrum (U5c)
  el("ar-a").addEventListener(
    "keydown",
    (h) => {
      const lage = ctx.hamtaLage();
      if (lage === "3d" || h.ctrlKey || h.metaKey || h.altKey) return;
      if (arPilTangent(h.key)) {
        h.preventDefault();
        h.stopPropagation();
        ctx.stegPil(h.key, h.shiftKey);
        return;
      }
      if ((h.key === "Enter" || h.key === " ") && lage !== "redigera" && !mat.aktiv && !sektion.aktiv) {
        h.preventDefault();
        ctx.lasAvKartcentrum();
      }
    },
    { capture: true, signal: ac.signal },
  );

  // Tangentbord (Alt+I för kartcentrum, Esc, S för Sektion, M för Mät bredd i alla 2D-lägen, samt ritverktyg)
  const tangent = (h: KeyboardEvent): void => {
    const m = h.target as HTMLElement | null;
    if (m && (m.tagName === "INPUT" || m.tagName === "TEXTAREA" || m.tagName === "SELECT" || m.isContentEditable))
      return;
    if (arKartcentrumKortkommando(h)) {
      h.preventDefault();
      ctx.lasAvKartcentrum();
      return;
    }
    const lage = ctx.hamtaLage();
    if (h.key === "Escape") {
      if (ctx.hamtaBullerKontroller()?.avbrytVagRitning()) {
        ctx.synkaMarkorStil();
        ctx.visaHjalp();
        h.preventDefault();
        return;
      }
      if (sektion.aktiv) {
        if (sektion.avbryt()) h.preventDefault();
        return;
      }
      if (mat.aktiv) {
        if (mat.avbryt()) h.preventDefault();
        return;
      }
      if (lage !== "redigera" && ctx.rensaCentrumAvlasning()) {
        h.preventDefault();
        return;
      }
    }
    if (!h.ctrlKey && !h.metaKey && !h.altKey && !h.shiftKey && lage !== "3d") {
      const k = h.key.toLowerCase();
      if (k === "m") {
        h.preventDefault();
        if (sektion.aktiv) sektion.avsluta();
        mat.vaxla();
        return;
      }
      if (k === "s" && (lage !== "redigera" || sektion.aktiv)) {
        h.preventDefault();
        if (mat.aktiv) mat.sattAktiv(false);
        sektion.vaxla();
        return;
      }
    }
    const verktygTangent = ctx.hamtaVerktygTangent();
    if (lage === "redigera" && verktygTangent && verktygTangent(h)) h.preventDefault();
  };
  document.addEventListener("keydown", tangent);
  avbryt.push(() => document.removeEventListener("keydown", tangent));
}

export function byggAnalysVektor(indata: {
  aktivaVektorer: readonly VektorSvar[];
  amne: ResultatAmne;
  ekologi: EkologiMedLager | null;
  lage: ArbetsLage;
}): AnalysVektor | null {
  const alla = indata.aktivaVektorer.map(vektorTillKarta);
  if (indata.amne === "ekologi" && indata.ekologi && indata.lage !== "3d" && indata.lage !== "redigera") {
    const punkter = flaskhalsPunkter(indata.ekologi, indata.lage === "nulage" ? "fore" : "efter");
    if (punkter.length > 0) {
      alla.push({
        fc: {
          type: "FeatureCollection",
          features: punkter.map((p, idx) => ({
            type: "Feature",
            properties: { farg: "#111111", beskrivning: `Flaskhals ${idx + 1} · Strömtäthet ${p.stromtathet_text}` },
            geometry: { type: "Point", coordinates: swerefTillWgs84(p.e_m, p.n_m) },
          })),
        },
        etiketter: [],
      });
    }
  }
  return alla.length === 0
    ? null
    : {
        fc: { type: "FeatureCollection", features: alla.flatMap((x) => x.fc.features) },
        etiketter: alla.flatMap((x) => x.etiketter),
      };
}

export function laddaProjektTillaggslager(ctx: {
  projekt: string;
  signal: AbortSignal;
  arAvslutad: () => boolean;
  hamtaAmne: () => ResultatAmne;
  bullerKontroller: BullerKontroller | null;
  gyfUtciKontroller: GyfUtciKontroller;
  sattTrafikLankar: (v: TrafikLank[]) => void;
  /** Skälet till att trafikdata saknas (L7), eller null. */
  sattTrafikSaknas?: (text: string | null) => void;
  sattVaderLuftData: (v: ProjektVaderLuftApiSvar) => void;
  sattEkologiSkrivbord: (
    data: ProjektEkologiSkrivbordApiSvar,
    val: Record<EkologiSkrivbordLagerId, boolean>,
  ) => void;
  synkaTrafikKarta: () => void;
  ritaAnalysPanel: () => void;
  ritaEkologiSkrivbord: () => void;
  synkaEkologiSkrivbordKarta: () => void;
}): void {
  const { projekt, signal } = ctx;
  void lasJson<unknown>(projektTrafikUrl(projekt), { signal })
    .then((svar) => {
      if (ctx.arAvslutad()) return;
      const lankar = tolkaProjektTrafikGeoJson(svar);
      ctx.sattTrafikLankar(lankar);
      ctx.sattTrafikSaknas?.(trafikSaknasText(svar));
      if (ctx.hamtaAmne() === LUFT_AMNE) ctx.ritaAnalysPanel();
      ctx.bullerKontroller?.sattTrafikLankar(lankar);
      ctx.synkaTrafikKarta();
    })
    .catch(() => undefined);

  void lasJson<ProjektVaderLuftApiSvar>(`/api/projekt/${encodeURIComponent(projekt)}/vader_luft`, { signal })
    .then((svar) => {
      if (ctx.arAvslutad()) return;
      ctx.sattVaderLuftData(svar);
      if (svar.har_vader_luft && svar.utci_forval) {
        const pv: PlatsensVaderUtciInfo = {
          station_id: svar.station?.id ?? null,
          station_namn: svar.station?.namn ?? null,
          station_avstand_km: svar.station?.avstand_km ?? null,
          ar: svar.station?.ar ?? null,
          kalla: svar.kalla ?? null,
          kalla_text: svar.kalla_text ?? null,
          lager_sha256: svar.lager_sha256 ?? null,
          forval: {
            platsens_smhi_p95: svar.utci_forval.platsens_smhi_p95 ?? null,
            platsens_smhi_p99: svar.utci_forval.platsens_smhi_p99 ?? null,
          },
        };
        ctx.gyfUtciKontroller.sattPlatsensVader?.(pv);
      }
      if (ctx.hamtaAmne() === LUFT_AMNE) ctx.ritaAnalysPanel();
    })
    .catch(() => undefined);

  void lasJson<ProjektEkologiSkrivbordApiSvar>(
    `/api/projekt/${encodeURIComponent(projekt)}/ekologi/skrivbord`,
    { signal },
  )
    .then((svar) => {
      if (ctx.arAvslutad()) return;
      ctx.sattEkologiSkrivbord(svar, standardSkrivbordLagerVal(svar.sammanfattning, svar.faltlager ?? null));
      if (ctx.hamtaAmne() === "ekologi") {
        ctx.ritaEkologiSkrivbord();
        ctx.synkaEkologiSkrivbordKarta();
      }
    })
    .catch(() => undefined);
}

export function kopplaKartKallbacksOchPekare(
  a: Kartmotor,
  ctx: {
    mat: MatVerktyg;
    sektion: SektionVerktyg;
    hamtaB: () => Kartmotor | null;
    hamtaAmne: () => ResultatAmne;
    hamtaLage: () => ArbetsLage;
    hamtaBullerKontroller: () => BullerKontroller | null;
    hamtaVerktyg: () => Ritverktyg | null;
    planeraRitning: () => void;
    uppdateraSkalstock: (mpp: number) => void;
    planeraAvlasning: (e: number | null, n: number | null) => void;
    visaSanka: (e: number, n: number) => void;
    synkaMarkorStil: () => void;
    visaHjalp: () => void;
  },
): void {
  a.onVyAndrad = () => {
    const b = ctx.hamtaB();
    if (b) b.settVy(a.hamtaVy());
    if (ctx.hamtaLage() === "redigera") ctx.planeraRitning();
  };
  a.onSkalaAndrad = ctx.uppdateraSkalstock;
  a.onMarkor = (e, n) => {
    if (ctx.hamtaAmne() === "buller" && ctx.hamtaBullerKontroller()?.arRitarVag()) {
      ctx.hamtaBullerKontroller()?.uppdateraForhandPunkt(e, n);
    }
    ctx.planeraAvlasning(e, n);
  };
  a.onKlickPunkt = (e, n) => {
    const lage = ctx.hamtaLage();
    if (
      lage !== "redigera" &&
      lage !== "3d" &&
      ctx.hamtaAmne() === "buller" &&
      ctx.hamtaBullerKontroller()?.hanteraKartKlick(e, n)
    ) {
      ctx.synkaMarkorStil();
      ctx.visaHjalp();
      return;
    }
    ctx.visaSanka(e, n);
  };
  a.onTrafikLankKlick = (lankId) => {
    const lage = ctx.hamtaLage();
    const amne = ctx.hamtaAmne();
    if (lage === "redigera" || lage === "3d") return false;
    if (amne === "buller" && ctx.hamtaBullerKontroller()?.arRitarVag()) return false;
    if (amne !== "buller" && amne !== LUFT_AMNE) return false;
    return ctx.hamtaBullerKontroller()?.klickaTrafikLank(lankId) ?? false;
  };
  a.settPekare({
    ror: (pt, e) => {
      if (ctx.sektion.aktiv) {
        ctx.sektion.ror(pt);
        return;
      }
      if (ctx.mat.aktiv) {
        ctx.mat.ror(pt);
        return;
      }
      if (ctx.hamtaLage() === "redigera") ctx.hamtaVerktyg()?.ror(pt, e);
    },
    klick: (pt, e) => {
      if (ctx.sektion.aktiv) {
        ctx.sektion.klick(pt, { shift: e.shift });
        return;
      }
      if (ctx.mat.aktiv) {
        ctx.mat.klick(pt);
        return;
      }
      if (ctx.hamtaLage() === "redigera") ctx.hamtaVerktyg()?.klick(pt, e);
    },
    dubbelklick: () => {
      if (ctx.sektion.aktiv) {
        ctx.sektion.slutfor();
        return;
      }
      if (ctx.mat.aktiv) return;
      if (ctx.hamtaLage() === "redigera") ctx.hamtaVerktyg()?.dubbelklick();
    },
    ned: (pt, e) => {
      if (ctx.sektion.aktiv || ctx.mat.aktiv) return false;
      return ctx.hamtaLage() === "redigera" ? Boolean(ctx.hamtaVerktyg()?.ned(pt, e)) : false;
    },
    upp: () => {
      if (ctx.hamtaLage() === "redigera") ctx.hamtaVerktyg()?.upp();
    },
    lamnar: () => {
      if (ctx.sektion.aktiv) ctx.sektion.lamnar();
      if (ctx.mat.aktiv) ctx.mat.lamnar();
      if (ctx.hamtaLage() === "redigera") ctx.hamtaVerktyg()?.lamnar();
    },
  });
}

export function hanteraArbetsytaKlick(
  m: HTMLElement,
  ctx: {
    projekt: string;
    rot: HTMLElement;
    uiLage: ArbetsytaUiLage;
    kartLager: LagerLista;
    mat: MatVerktyg;
    sektion: SektionVerktyg;
    vektorPa: Set<VektorSlag>;
    hamtaInfo: () => ProjektInfo | null;
    hamtaAmne: () => ResultatAmne;
    hamtaKalla: () => Kalla;
    sattKalla: (k: Kalla) => void;
    hamtaLage: () => ArbetsLage;
    sattLageDirekt: (l: ArbetsLage) => void;
    hamtaSkiktHopfalld: () => boolean;
    sattSkiktHopfalld: (v: boolean) => void;
    hamtaRedigera3dPa: () => boolean;
    hamtaEkologiSkrivbordData: () => ProjektEkologiSkrivbordApiSvar | null;
    hamtaKartaA: () => Kartmotor | null;
    hamtaKartaB: () => Kartmotor | null;
    hamtaBasLager: () => RasterLager[];
    sattBasLagerListan: (l: RasterLager[]) => void;
    sattEkoLagerVal: (v: "stromtathet" | "kansighet") => void;
    sattValtNyckel: (v: string) => void;
    vyerFor: (k: Kalla) => ProjektVy[];
    korLuftSkissNu: () => Promise<void>;
    korSnabbskissNu?: (lage?: "nulage" | "efter") => Promise<void>;
    valjSnabbskissAnalys?: (analys: "soltimmar_mark" | "svf_mark") => void;
    valjSnabbskissLage?: (lage: "nulage" | "efter") => void;
    laddaNerFil: (innehall: string, filnamn: string, mime: string) => void;
    ritaSkiktPanel: () => void;
    ritaVaxel: () => void;
    ritaTecken: () => void;
    ritaGrundkarta: () => void;
    rensaSanka: () => void;
    stallLage: (nytt: ArbetsLage) => void;
    lasAvKartcentrum: () => void;
    sattRedigera3d: (pa: boolean) => void;
    hanteraDockKlick: (m: HTMLElement) => boolean;
    synkaKarta: () => void;
    ritaAnalysPanel: () => void;
    korNulageNu: (omfang: "aktivt" | "alla") => Promise<void>;
    korForslagNu: (omfang: "aktivt" | "alla") => Promise<void>;
    valjAmne: (ny: ResultatAmne) => Promise<void>;
    valjVy: (ny: ProjektVy | null) => Promise<void>;
    tillampaVal: () => void;
    sattVektorer: () => void;
    laddaVektorer: () => Promise<void>;
  },
): boolean {
  const { projekt, rot, uiLage, kartLager, mat, sektion, vektorPa } = ctx;
  if (m.id === "ar-luft-skiss-kor") {
    void ctx.korLuftSkissNu();
    return true;
  }
  if (m.id === "ar-snabbskiss-kor") {
    void ctx.korSnabbskissNu?.();
    return true;
  }
  if (m.dataset.snabbskissAnalys === "soltimmar_mark" || m.dataset.snabbskissAnalys === "svf_mark") {
    ctx.valjSnabbskissAnalys?.(m.dataset.snabbskissAnalys);
    return true;
  }
  if (m.dataset.snabbskissLage === "nulage" || m.dataset.snabbskissLage === "efter") {
    ctx.valjSnabbskissLage?.(m.dataset.snabbskissLage);
    return true;
  }
  if (m.dataset.ekologiChecklistaExport) {
    hanteraEkologiChecklistaExport(
      m.dataset.ekologiChecklistaExport,
      projekt,
      ctx.hamtaInfo()?.namn ?? projekt,
      ctx.hamtaEkologiSkrivbordData(),
      ctx.laddaNerFil,
    );
    return true;
  }
  if (m.id === "ar-skikt-vaxla") {
    ctx.sattSkiktHopfalld(!ctx.hamtaSkiktHopfalld());
    ctx.ritaSkiktPanel();
    ctx.ritaVaxel();
    return true;
  }
  if (m.id === "ar-tecken-vaxla") {
    uiLage.teckenMinimerad = !uiLage.teckenMinimerad;
    sparaArbetsytaUiLage(uiLage);
    ctx.ritaTecken();
    return true;
  }
  if (m.dataset.grundkartaVaxla !== undefined) {
    uiLage.grundkartaOppen = !uiLage.grundkartaOppen;
    sparaArbetsytaUiLage(uiLage);
    ctx.ritaGrundkarta();
    return true;
  }
  if (m.id === "ar-sanka-stang") {
    ctx.rensaSanka();
    return true;
  }
  if (m.id === "ar-panel-vaxla") {
    uiLage.panelDold = !uiLage.panelDold;
    sparaArbetsytaUiLage(uiLage);
    rot.querySelector<HTMLElement>(".ar-sida")?.classList.toggle("panel-dold", uiLage.panelDold);
    m.textContent = uiLage.panelDold ? "⟨" : "⟩";
    m.setAttribute("aria-expanded", String(!uiLage.panelDold));
    const etikett = uiLage.panelDold ? "Visa sidopanel" : "Dölj sidopanel";
    m.setAttribute("aria-label", etikett);
    m.title = etikett;
    window.requestAnimationFrame(() => {
      ctx.hamtaKartaA()?.matOm();
      ctx.hamtaKartaB()?.matOm();
    });
    return true;
  }
  if (m.id === "ar-rita-forslag") {
    ctx.stallLage("redigera");
    return true;
  }
  if (m.id === "ar-mat-knapp") {
    if (sektion.aktiv) sektion.avsluta();
    mat.vaxla();
    return true;
  }
  if (m.id === "ar-sektion-knapp") {
    if (mat.aktiv) mat.sattAktiv(false);
    sektion.vaxla();
    return true;
  }
  if (m.id === "ar-las-centrum") {
    ctx.lasAvKartcentrum();
    return true;
  }
  if (m.id === "ar-redigera-3d-knapp") {
    ctx.sattRedigera3d(!ctx.hamtaRedigera3dPa());
    return true;
  }
  if (m.id === "ar-redigera-3d-stang") {
    ctx.sattRedigera3d(false);
    return true;
  }
  if (ctx.hanteraDockKlick(m)) return true;
  if (m.dataset.grundkarta) {
    const val = m.dataset.grundkarta as GrundkartaVal;
    const nu = aktuellGrundkarta(kartLager);
    tillampaGrundkarta(val, nu.val === "ren" ? 0.85 : nu.opacitet, kartLager);
    ctx.sattBasLagerListan(ctx.hamtaBasLager());
    ctx.synkaKarta();
    return true;
  }
  if (m.dataset.ekoLager) {
    ctx.sattEkoLagerVal(m.dataset.ekoLager === "kansighet" ? "kansighet" : "stromtathet");
    ctx.ritaAnalysPanel();
    ctx.synkaKarta();
    return true;
  }
  if (m.id === "ar-in") {
    ctx.hamtaKartaA()?.zooma(0.7);
    return true;
  }
  if (m.id === "ar-ut") {
    ctx.hamtaKartaA()?.zooma(1 / 0.7);
    return true;
  }
  if (m.id === "ar-anpassa") {
    const info = ctx.hamtaInfo();
    if (info) ctx.hamtaKartaA()?.anpassa(info.utbredning);
    return true;
  }
  if (m.id === "ar-kor-nulage" || m.id === "ar-tom-kor-nulage") {
    void ctx.korNulageNu("aktivt");
    return true;
  }
  if (m.id === "ar-kor-forslag") {
    void ctx.korForslagNu("aktivt");
    return true;
  }
  if (m.id === "ar-kor-alla") {
    if (m.dataset.korAlla === "forslag") void ctx.korForslagNu("alla");
    else void ctx.korNulageNu("alla");
    return true;
  }
  if (m.dataset.lage) {
    ctx.stallLage(m.dataset.lage as ArbetsLage);
    return true;
  }
  if (m.dataset.amne) {
    if (m.closest("#ar-flikar")) {
      if (m.dataset.amne === ctx.hamtaAmne()) {
        ctx.sattSkiktHopfalld(!ctx.hamtaSkiktHopfalld());
        ctx.ritaSkiktPanel();
        ctx.ritaVaxel();
        return true;
      }
      ctx.sattSkiktHopfalld(false);
    }
    void ctx.valjAmne(m.dataset.amne as ResultatAmne);
    return true;
  }
  if (m.dataset.kalla) {
    const nyKalla = m.dataset.kalla as Kalla;
    ctx.sattKalla(nyKalla);
    const lage = ctx.hamtaLage();
    if (nyKalla === "lage" && lage !== "nulage" && lage !== "redigera" && lage !== "3d") ctx.sattLageDirekt("nulage");
    void ctx.valjVy(ctx.vyerFor(nyKalla)[0] ?? null);
    return true;
  }
  if (m.dataset.vy) {
    void ctx.valjVy(ctx.vyerFor(ctx.hamtaKalla()).find((v) => v.id === m.dataset.vy) ?? null);
    return true;
  }
  if (m.dataset.lagerVal) {
    ctx.sattValtNyckel(m.dataset.lagerVal);
    ctx.tillampaVal();
    ctx.ritaAnalysPanel();
    ctx.synkaKarta();
    return true;
  }
  if (m.dataset.vektorKnapp) {
    const slag = m.dataset.vektorKnapp as VektorSlag;
    if (vektorPa.has(slag)) vektorPa.delete(slag);
    else vektorPa.add(slag);
    if (slag === "sankor" && !vektorPa.has(slag)) ctx.rensaSanka();
    ctx.ritaAnalysPanel();
    ctx.sattVektorer();
    ctx.ritaTecken();
    void ctx.laddaVektorer();
    return true;
  }
  return false;
}

export function hanteraArbetsytaInput(
  s: HTMLInputElement,
  ctx: {
    rot: HTMLElement;
    el: <T extends HTMLElement>(id: string) => T;
    kartLager: LagerLista;
    sattRasterOpacitet: (v: number) => void;
    sattBasLagerListan: (l: RasterLager[]) => void;
    hamtaBasLager: () => RasterLager[];
    sattSvep: (v: number) => void;
    uppdateraVy3d: () => void;
    synkaKarta: () => void;
  },
): boolean {
  if (s.id === "ar-raster-opacitet") {
    const val = klammaRasterOpacitet(Number(s.value) / 100);
    ctx.sattRasterOpacitet(val);
    const ut = ctx.rot.querySelector<HTMLElement>("#ar-raster-opacitet-ut");
    if (ut) ut.textContent = `${Math.round(val * 100)}\u202F%`;
    ctx.synkaKarta();
    return true;
  }
  if (s.dataset.grundkartaOpacitet !== undefined) {
    const nu = aktuellGrundkarta(ctx.kartLager);
    const op = Math.min(1, Math.max(0, Number(s.value) / 100));
    tillampaGrundkarta(nu.val, op, ctx.kartLager);
    const procentEl = ctx.rot.querySelector<HTMLElement>(".gk-procent");
    if (procentEl) procentEl.textContent = `${formatera(Math.round(op * 100), 0)}\u202F%`;
    ctx.sattBasLagerListan(ctx.hamtaBasLager());
    ctx.synkaKarta();
    return true;
  }
  if (s.id === "ar-svep") {
    const sv = Number(s.value) / 100;
    ctx.sattSvep(sv);
    ctx.el("ar-b").style.clipPath = `inset(0 0 0 ${Math.round(sv * 1000) / 10}%)`;
    ctx.uppdateraVy3d();
    return true;
  }
  const slag = s.dataset.grans as VektorSlag | undefined;
  const g = slag ? GRANSER[slag] : undefined;
  if (slag && g) {
    const ut = ctx.rot.querySelector(`[data-grans-ut="${slag}"]`);
    if (ut) ut.textContent = `${formateraHogst(gransVarde(g, Number(s.value)), 1)} ${g.enhet}`;
    return true;
  }
  return false;
}

export function hanteraArbetsytaChange(
  m: HTMLInputElement | HTMLSelectElement,
  ctx: {
    kartLager: LagerLista;
    vektorPa: Set<VektorSlag>;
    vektorGrans: Partial<Record<VektorSlag, number>>;
    hamtaBasLager: () => RasterLager[];
    sattBasLagerListan: (l: RasterLager[]) => void;
    sattVisaVattenUnder: (v: boolean) => void;
    sattVisaFlodeUnder: (v: boolean) => void;
    sattVisaTak: (v: boolean) => void;
    sattValtNatverk: (v: string) => void;
    hamtaVy: () => ProjektVy | null;
    rensaSanka: () => void;
    synkaKarta: () => void;
    ritaSkiktPanel: () => void;
    ritaAnalysPanel: () => void;
    sattVektorer: () => void;
    ritaTecken: () => void;
    laddaVektorer: () => Promise<void>;
    valjVy: (ny: ProjektVy | null) => Promise<void>;
  },
): boolean {
  if (m.dataset.skiktOsakerData !== undefined) {
    ctx.kartLager.sattSynlig(OSAKER_DATA_LAGER_ID, (m as HTMLInputElement).checked);
    ctx.synkaKarta();
    ctx.ritaTecken();
    ctx.ritaSkiktPanel();
    return true;
  }
  if (m.dataset.skiktBas) {
    ctx.kartLager.sattSynlig(m.dataset.skiktBas, (m as HTMLInputElement).checked);
    ctx.sattBasLagerListan(ctx.hamtaBasLager());
    ctx.synkaKarta();
    ctx.ritaSkiktPanel();
    return true;
  }
  if (m.dataset.skiktVektor) {
    const slag = m.dataset.skiktVektor as VektorSlag;
    if ((m as HTMLInputElement).checked) ctx.vektorPa.add(slag);
    else ctx.vektorPa.delete(slag);
    if (slag === "sankor" && !ctx.vektorPa.has(slag)) ctx.rensaSanka();
    ctx.ritaAnalysPanel();
    ctx.sattVektorer();
    ctx.ritaTecken();
    void ctx.laddaVektorer();
    return true;
  }
  if (m.id === "ar-vatten-under") {
    ctx.sattVisaVattenUnder((m as HTMLInputElement).checked);
    ctx.synkaKarta();
    return true;
  }
  if (m.id === "ar-flode-under") {
    ctx.sattVisaFlodeUnder((m as HTMLInputElement).checked);
    ctx.synkaKarta();
    return true;
  }
  if (m.id === "ar-visa-tak") {
    ctx.sattVisaTak((m as HTMLInputElement).checked);
    ctx.synkaKarta();
    return true;
  }
  if (m.id === "rs-overfall") {
    ctx.kartLager.sattSynlig(OVERFALL_LAGER_ID, (m as HTMLInputElement).checked);
    ctx.synkaKarta();
    return true;
  }
  if (m.id === "ar-natverk") {
    ctx.sattValtNatverk(m.value);
    void ctx.valjVy(ctx.hamtaVy());
    return true;
  }
  if (m.dataset.grans) {
    const slag = m.dataset.grans as VektorSlag;
    const g = GRANSER[slag];
    if (g) {
      ctx.vektorGrans[slag] = gransVarde(g, Number(m.value));
      void ctx.laddaVektorer();
    }
    return true;
  }
  return false;
}
