/*
 * Rena HTML-mallar och tabell-/panelbyggare för Steg 2 · Karta & analys (arbetsyta).
 * Inga direkta webbläsar-/WebGL-beroenden: fullt importbar direkt i Node 24.
 */
import type { Falt } from "../karta/egenskaper.ts";
import type { ProjektInfo, ScenarioPost } from "../karta/kartapi.ts";
import { KOMMANDON, tangentEtikett, type Kommando, type Tangentkarta } from "../karta/tangenter.ts";
import { ARBETSLAGEN, type ArbetsLage } from "../kartforklaring.ts";
import { esc } from "../sidor.ts";
import { formatera, formateraHogst } from "../tal.ts";
import { arLasare, LASARE_TEXT } from "./arbetsyta-hjalp.ts";
import { AVBRYT_NOT } from "./vantan.ts";
import { analysVantarHtml } from "./analysvantan.ts";
import { GRANSER, gransPos, type LagerVal, type VektorSlag } from "./analyslager.ts";
import {
  EKOLOGI_UTAN_NMD_TEXT,
  MARK_SNABB_M,
  nulageEkologiTalHtml,
  nulageTipsHtmlForAmne,
  ROLL_SNABBNAMN,
  type EkologiMedLager,
  type ProjektVaderLuftApiSvar,
  type ResultatAmne,
} from "./arbetsyta-hjalp.ts";
import {
  luftPanelHtml,
  luftSteg2PanelHtml,
  luftTomPanelHtml,
  luftVindValHtml,
  type LuftVindVal,
  type EmissionsKallaVal,
  type LuftSkissAnalysSvar,
} from "./luftflik.ts";
import {
  antagandeRader,
  dpcTabellRader,
  intervallForklaring,
  kallRad,
  nyckeltal,
  resultatEtikett,
  type Tal,
  type Underlag,
} from "./nyckeltal.ts";
import { talListaHtml } from "./panelhtml.ts";
import { avlasningVidIndex, ritaSektionSvg, type SektionSvar } from "./sektion.ts";

export interface TangenterMall {
  valj: string;
  hus: string;
  yta: string;
  linje: string;
  angra: string;
  laggtill: string;
  tabort: string;
  klipp: string;
  ihop: string;
  vand: string;
  forenkla: string;
  fast: string;
  foljkant: string;
  ratVinkel: string;
}

export function redigeraVerktygHtml(tangenter: TangenterMall): string {
  return `<div class="ar-verktyg" id="ar-verktyg" role="toolbar" aria-label="Ritverktyg" aria-orientation="vertical" data-skikt-amne="vatten" hidden>
          <div class="ar-verktyg-huvud" aria-hidden="true"><span class="ar-skikt-titel">Rita förslag</span><span class="ar-skikt-rubrik">Verktyg</span></div>
          <button type="button" data-hv="valj" aria-pressed="true" title="Flytta eller markera hus, markytor och linjer (${tangenter.valj})">Flytta / markera</button>
          <button type="button" data-hv="hus" aria-pressed="false" title="Rita nytt hus (${tangenter.hus})">Nytt hus</button>
          <button type="button" data-hv="mark" aria-pressed="false" title="Rita en yta för att höja eller sänka marken (${tangenter.yta})">Höj / sänk mark</button>
          <button type="button" data-hv="mur" aria-pressed="false" title="Rita mur, vall eller kantsten (${tangenter.linje})">Mur / vall</button>
          <button type="button" data-hv="oppning" aria-pressed="false" title="Rita öppning, trumma eller dike">Öppning / dike</button>
          <button type="button" data-hv="friyta" aria-pressed="false" title="Rita hårdgjord yta, vegetation eller vattenyta">Fri yta</button>
          <div class="ar-friyta-roller" id="ar-friyta-roller" role="group" aria-label="Roll för fri yta" hidden>
            <button type="button" data-friyta-roll="hardgjort" aria-pressed="true">Hårdgjort</button>
            <button type="button" data-friyta-roll="vegetation" aria-pressed="false">Vegetation</button>
            <button type="button" data-friyta-roll="vatten" aria-pressed="false">Vatten</button>
          </div>
          <button type="button" data-v="bort" title="Ta bort markerat eller riv befintligt hus (Delete)" disabled>Ta bort</button>
          <span class="flode-verktyg-skil" aria-hidden="true"></span>
          <button type="button" id="ar-redigera-3d-knapp" aria-pressed="false" title="Visa dockad 3D-förhandsvisning medan du ritar">3D-vy</button>
          <div class="ar-verktyg-par">
            <button type="button" data-v="angra" title="Ångra (${tangenter.angra})" disabled>Ångra</button>
            <button type="button" data-v="goraom" title="Gör om (Skift+${tangenter.angra})" disabled>Gör om</button>
          </div>
          <div class="ar-verktyg-par" id="ar-rit-kontroller" hidden>
            <button type="button" data-v="klar" title="Avsluta ritning (Enter)">Klar</button>
            <button type="button" data-v="backa" title="Backa en punkt (Backsteg)">Backa</button>
          </div>
          <details class="ar-fler" id="ar-fler">
            <summary>Fler ▾</summary>
            <div class="ar-fler-lista">
              <button type="button" data-v="laggtill" aria-pressed="false" title="Lägg till hörn (${tangenter.laggtill})">Lägg till hörn</button>
              <button type="button" data-v="tabort" aria-pressed="false" title="Ta bort hörn (${tangenter.tabort})">Ta bort hörn</button>
              <button type="button" data-v="klipp" aria-pressed="false" title="Klipp linje (${tangenter.klipp})">Klipp</button>
              <button type="button" data-v="ihop" aria-pressed="false" title="Slå ihop linjer (${tangenter.ihop})">Slå ihop</button>
              <button type="button" data-v="vand" title="Vänd linjens riktning (${tangenter.vand})" disabled>Vänd</button>
              <button type="button" data-v="forenkla" title="Förenkla figur (${tangenter.forenkla})" disabled>Förenkla</button>
              <span class="flode-verktyg-skil" aria-hidden="true"></span>
              <button type="button" data-v="fast" aria-pressed="true" title="Fäst mot hörn och kanter (${tangenter.fast})">Fäst</button>
              <button type="button" data-v="foljkant" aria-pressed="false" title="Följ kant (${tangenter.foljkant})">Följ kant</button>
              <button type="button" data-v="rat" aria-pressed="false" title="Rät vinkel (${tangenter.ratVinkel})">Rät vinkel</button>
              <button type="button" data-v="avbryt" title="Avbryt ritning (Esc)" disabled>Avbryt</button>
              <span class="flode-verktyg-skil" aria-hidden="true"></span>
              <button type="button" data-v="fil" title="Läs in hus, linjer och ytor ur en GeoJSON-fil eller sparat förslag">Läs in GeoJSON</button>
              <input type="file" id="ar-fil" aria-label="Välj en GeoJSON-fil" accept=".geojson,.json,application/geo+json,application/json" hidden />
            </div>
          </details>
        </div>`;
}

export function redigeraPanelHtml(
  takformer: ReadonlyArray<{ readonly id: string; readonly namn: string }>,
  tangenter: TangenterMall,
): string {
  return `<div id="ar-redigera-del" class="flode-panelinnehall" hidden>
          <div class="flode-panelhuvud">
            <h1 class="flode-h" id="ar-redigera-rubrik">Redigera förslag</h1>
            <p class="flode-liten flode-dampad">Rita nya hus eller höj/sänk mark direkt ovanpå nuläget.</p>
          </div>
          <div class="flode-falt"><label for="ar-namn">Förslagets namn</label>
            <input id="ar-namn" type="text" maxlength="80" placeholder="Mitt förslag" autocomplete="off" /></div>
          <div class="flode-sparrad">
            <button type="button" class="flode-knapp" id="ar-spara" aria-describedby="ar-sparstatus">Spara</button>
            <p class="flode-liten flode-dampad flode-sparstatus" id="ar-sparstatus" role="status" aria-live="polite"></p>
          </div>

          <div id="ar-cad-plats" hidden></div>

          <section class="flode-ruta" id="ar-hus-kort" aria-label="Valt hus" hidden>
            <div class="flode-tva">
              <div class="flode-falt"><label for="ar-hojd">Höjd (m)</label>
                <input id="ar-hojd" type="text" inputmode="decimal" aria-describedby="ar-hojd-hjalp" disabled /></div>
              <div class="flode-falt"><label for="ar-tak">Tak</label>
                <select id="ar-tak" disabled>${takformer.map((f) => `<option value="${f.id}">${esc(f.namn)}</option>`).join("")}</select></div>
            </div>
            <div class="ar-hus-atgarder" id="ar-hus-atgarder" hidden>
              <button type="button" class="flode-knapp" id="ar-riv-knapp">Riv byggnad</button>
            </div>
            <p class="flode-liten flode-dampad" id="ar-hojd-hjalp"></p>
          </section>

          <section class="flode-ruta" id="ar-figur" aria-labelledby="ar-figur-rubrik" hidden>
            <h2 class="flode-h2" id="ar-figur-rubrik">Egenskaper</h2>
            <div class="ar-linje-kontext" id="ar-linje-kontext" role="group" aria-label="Linjeredigering" hidden>
              <button type="button" data-v="klipp" aria-pressed="false" title="Klipp linje (${tangenter.klipp})">Klipp</button>
              <button type="button" data-v="ihop" aria-pressed="false" title="Slå ihop linjer (${tangenter.ihop})">Slå ihop</button>
              <button type="button" data-v="vand" title="Vänd linjens riktning (${tangenter.vand})">Vänd</button>
              <button type="button" data-v="forenkla" title="Förenkla linje (${tangenter.forenkla})">Förenkla</button>
            </div>
            <div id="ar-mark-snabb-plats"></div>
            <div id="ar-figur-falt"></div>
            <p class="flode-liten flode-dampad" id="ar-figur-info"></p>
          </section>

          <div class="flode-ruta" id="ar-info" role="status"></div>
          <p class="flode-liten ar-markvolym" id="ar-markvolym" hidden></p>
          <section class="flode-ruta" id="ar-skarv" aria-labelledby="skarv-rubrik" hidden></section>
          <p class="flode-liten flode-dampad" id="ar-projektkalla" hidden></p>

          <details class="flode-detalj" id="ar-ritlager-ruta">
            <summary>Ritlager</summary>
            <div class="ritlagerpanel" id="ar-ritlager"></div>
          </details>
          <details class="flode-detalj" id="ar-lager-ruta">
            <summary>Lager och underlag</summary>
            <div class="lagerpanel" id="ar-lagerpanel"></div>
            <details class="flode-detalj inre" id="ar-underlag-ruta"><summary>Lägg till underlag från en tjänst</summary><div id="ar-underlag"></div></details>
          </details>
          <details class="flode-detalj" id="ar-sparade-ruta">
            <summary>Sparade förslag</summary>
            <div id="ar-sparade"></div>
          </details>
          <details class="flode-detalj" id="ar-tangenter-ruta">
            <summary>Tangenter</summary>
            <div id="ar-tangenter"></div>
          </details>
        </div>`;
}

export function sektionDockInnehallHtml(
  sektionData: SektionSvar | null,
  sektionLaddar: boolean,
  sektionFel: string | null,
  sektionAktivIndex: number | null,
): string {
  if (sektionLaddar) {
    return `<div class="ar-sektion-huvud"><span class="ar-sektion-samman">Hämtar sektion …</span><div class="ar-sektion-knappar"><button type="button" data-sektion-handling="stang" aria-label="Stäng sektion">×</button></div></div>`;
  }
  if (sektionFel) {
    return `<div class="ar-sektion-huvud"><span class="flode-fel flode-liten" role="alert">${esc(sektionFel)}</span><div class="ar-sektion-knappar"><button type="button" data-sektion-handling="stang" aria-label="Stäng sektion">×</button></div></div>`;
  }
  if (!sektionData) return "";
  const s = sektionData.sammanfattning;
  const langdTxt = `${formatera(s.langd_m, s.langd_m >= 100 ? 0 : 1)} m`;
  const brFore = s.oversvammad_bredd_010m_fore_m;
  const brEfter = s.oversvammad_bredd_010m_efter_m;
  const breddDel =
    sektionData.har_efter && brEfter !== null
      ? `Översvämmad bredd (≥ 10 cm): ${brFore !== null ? formatera(brFore, 1) : "–"} → ${formatera(brEfter, 1)} m`
      : brFore !== null
        ? `Översvämmad bredd (≥ 10 cm): ${formatera(brFore, 1)} m`
        : "Översvämmad bredd (≥ 10 cm): –";
  const avl = sektionAktivIndex !== null ? avlasningVidIndex(sektionData, sektionAktivIndex) : null;
  const avlRad = avl
    ? `Avstånd ${avl.avstandText} · Mark ${avl.markForeText} · Djup ${avl.djupForeText}${sektionData.har_efter ? ` → ${avl.djupEfterText}` : ""} · Vattenyta ${avl.vattenYtaForeText}`
    : "Hovra över profilen för exakt avläsning i kartan.";
  const svg = ritaSektionSvg(sektionData, {
    bredd: 720,
    hojd: 176,
    aktivIndex: sektionAktivIndex,
    visaFore: true,
    visaEfter: sektionData.har_efter,
  });
  return `<div class="ar-sektion-huvud">
      <span class="ar-sektion-samman"><strong>Sektion ${esc(langdTxt)}</strong> · ${esc(breddDel)}</span>
      <div class="ar-sektion-knappar">
        <button type="button" data-sektion-handling="svg" title="Ladda ner profil som SVG">SVG</button>
        <button type="button" data-sektion-handling="csv" title="Ladda ner samplade värden som CSV">CSV</button>
        <button type="button" data-sektion-handling="stang" aria-label="Stäng sektion">×</button>
      </div>
    </div>
    <div class="ar-sektion-avl" id="ar-sektion-avl">${esc(avlRad)}</div>
    <div class="ar-sektion-svg" data-sektion-svg>${svg}</div>`;
}

export function ekoLagerVaxelHtml(
  amne: ResultatAmne,
  ekologi: EkologiMedLager | null,
  ekoLagerVal: "stromtathet" | "kansighet",
  roller: readonly LagerVal[],
): string {
  if (amne !== "ekologi" || !ekologi?.lager) return "";
  const harKansighet = Boolean(
    ekologi.lager.kansighet_fore || ekologi.lager.kansighet_efter || ekologi.lager.kansighet_skillnad,
  );
  if (!harKansighet) return "";
  if (roller.some((x) => x.roll === "kansighet")) return "";
  return `<div class="ar-lagerblock" aria-label="Ekologilager">
      <span class="ar-sektion-rubrik">Ekologilager</span>
      <div class="flode-segment liten" role="group" aria-label="Välj ekologilager">
        <button type="button" data-eko-lager="stromtathet" aria-pressed="${ekoLagerVal === "stromtathet"}">Strömtäthet (flaskhalsar)</button>
        <button type="button" data-eko-lager="kansighet" aria-pressed="${ekoLagerVal === "kansighet"}">Känslighet (åtgärdspotential)</button>
      </div>
      <p class="flode-liten flode-dampad">${
        ekoLagerVal === "kansighet"
          ? "Förbättringspotential (känslighet ∂R/∂G): visar var åtgärder ger störst förbättring av konnektiviteten."
          : "Strömtäthet (flaskhalsar): visar var spridningsflödet koncentreras i landskapet."
      }</p>
    </div>`;
}

export function dpcTabellHtml(amne: ResultatAmne, ekologi: EkologiMedLager | null): string {
  if (amne !== "ekologi" || !ekologi) return "";
  const rader = dpcTabellRader(ekologi, 5);
  if (rader.length === 0) return "";
  return `<section class="ar-dpc" aria-label="Viktigaste habitatfläckar (dPC)">
      <span class="ar-sektion-rubrik">Viktigaste habitatfläckar (dPC)</span>
      <table class="flode-tabell ar-dpc-tabell">
        <thead><tr><th>Fläck</th><th>Area</th><th>dPC</th><th>Intra</th><th>Flux</th><th>Conn.</th></tr></thead>
        <tbody>${rader
          .map(
            (rad) =>
              `<tr><td>${esc(rad.flack_id)}</td><td>${esc(rad.area)}</td><td><strong>${esc(rad.dpc_procent)}</strong></td><td>${esc(rad.intra)}</td><td>${esc(rad.flux)}</td><td>${esc(rad.connector)}</td></tr>`,
          )
          .join("")}</tbody>
      </table>
    </section>`;
}

export function luftUtanVyHtml(indata: {
  pagar: boolean;
  korningText: string;
  vaderLuftData: ProjektVaderLuftApiSvar | null;
  luftEmissionsVal: EmissionsKallaVal;
  luftSkissSvar: LuftSkissAnalysSvar | null;
  antalValda: number;
  trafikSaknas?: string | null;
  lasare?: boolean;
  luftSkissLaddar: boolean;
  luftSkissFel: string | null;
  luftSkissVantText?: string | null;
  harMall: boolean;
  rapportHref: string;
  luftVind?: LuftVindVal | null;
}): string {
  const vindVal = indata.harMall ? luftVindValHtml(indata.luftVind, indata.lasare) : "";
  if (indata.pagar) {
    return `<h1 class="flode-h" id="ar-rubrik">Beräknar …</h1><p class="flode-dampad" role="status">${esc(indata.korningText)}</p>`;
  }
  if (indata.vaderLuftData?.har_vader_luft && indata.vaderLuftData.vindros) {
    return luftSteg2PanelHtml({
      vaderLuft: indata.vaderLuftData,
      emissionsVal: indata.luftEmissionsVal,
      skissResultat: indata.luftSkissSvar,
      antalVaglankar: indata.antalValda,
      trafikSaknas: indata.trafikSaknas ?? null,
      lasare: indata.lasare,
      laddar: indata.luftSkissLaddar,
      fel: indata.luftSkissFel,
      vantText: indata.luftSkissVantText ?? null,
      harMall: indata.harMall,
      rapportHref: indata.rapportHref,
    }) + vindVal;
  }
  return luftTomPanelHtml({
    harMall: indata.harMall,
    rapportHref: indata.rapportHref,
    vaderLuft: indata.vaderLuftData,
    emissionsVal: indata.luftEmissionsVal,
    skissResultat: indata.luftSkissSvar,
    laddar: indata.luftSkissLaddar,
    fel: indata.luftSkissFel,
    vantText: indata.luftSkissVantText ?? null,
  }) + vindVal;
}

export function luftMedVyHtml(indata: {
  kallVal: string;
  lagerBlock: string;
  korningId: string;
  roller: LagerVal[];
  tal: Tal[];
  las: string;
  lageIdag: boolean;
  vaderLuftData: ProjektVaderLuftApiSvar | null;
  luftEmissionsVal: EmissionsKallaVal;
  luftSkissSvar: LuftSkissAnalysSvar | null;
  antalValda: number;
  trafikSaknas?: string | null;
  lasare?: boolean;
  luftSkissLaddar: boolean;
  luftSkissFel: string | null;
  luftSkissVantText?: string | null;
  harMall: boolean;
  rapportHref: string;
  luftVind?: LuftVindVal | null;
}): string {
  const steg2Extra =
    indata.vaderLuftData?.har_vader_luft && indata.vaderLuftData.vindros
      ? luftSteg2PanelHtml({
          vaderLuft: indata.vaderLuftData,
          emissionsVal: indata.luftEmissionsVal,
          skissResultat: indata.luftSkissSvar,
          antalVaglankar: indata.antalValda,
          trafikSaknas: indata.trafikSaknas ?? null,
      lasare: indata.lasare,
          laddar: indata.luftSkissLaddar,
          fel: indata.luftSkissFel,
          vantText: indata.luftSkissVantText ?? null,
          harMall: indata.harMall,
          rapportHref: indata.rapportHref,
        })
      : "";
  return `${indata.kallVal}${indata.lagerBlock}${luftPanelHtml({
    korningId: indata.korningId,
    roller: indata.roller,
    tal: indata.tal,
    las: indata.las,
    lageIdag: indata.lageIdag,
  })}${steg2Extra}${indata.harMall ? luftVindValHtml(indata.luftVind, indata.lasare) : ""}`;
}

/**
 * Felet från `/api/analys/ekologi` i ekologipanelen. När nätverket ger fler habitatfläckar än serverns
 * tidsgräns räcker till (åtgärdsplan 3.2, W6) visas lösarens besked som en förklaring, med det
 * användaren kan göra här: välja ett annat habitatnätverk i listan ovanför (räknas om direkt).
 */
export function ekologiFelHtml(fel: string, kanBytaNatverk: boolean): string {
  if (!/habitatfläckar|tidsgräns/.test(fel)) {
    return `<p class="flode-liten flode-fel" role="alert">Ekologikonnektivitet kunde inte hämtas: ${esc(fel)}</p>`;
  }
  const rad = kanBytaNatverk
    ? `<p class="flode-liten" id="ar-eko-rad">Välj ett annat habitatnätverk i listan ovan, så räknas ekologin om.</p>`
    : "";
  return `<p class="flode-ruta varning flode-liten" role="alert" id="ar-eko-for-manga">Ekologin går inte att räkna för det valda nätverket i det här området: ${esc(fel)}</p>${rad}`;
}

export function ekologiUtanVyHtml(indata: {
  info: ProjektInfo | null;
  harUnderlag: boolean;
  natverkLista: ReadonlyArray<{ natverk_id: string; visningsnamn: string }>;
  valtNatverk: string | null;
  ekologi: EkologiMedLager | null;
  ekologiFel: string | null;
  ekologiLaddar: boolean;
  /** "Väntar på ledig plats …" medan servern svarar 503 (W8). */
  ekologiVantText?: string | null;
  underlag: Underlag;
  ekoLagerHtml: string;
  dpcHtml: string;
}): string | null {
  if (indata.info && !indata.harUnderlag) {
    return `<div class="ar-doman-huvud"><h1 class="flode-h" id="ar-rubrik">Ekologi &amp; GYF</h1><span class="ar-skiss-badge">SKISS</span></div>
            <p class="flode-ruta varning flode-liten" id="ar-eko-utan-nmd">${esc(EKOLOGI_UTAN_NMD_TEXT)}</p>`;
  }
  const natverkValDirekt =
    indata.natverkLista.length > 0
      ? `<label class="flode-liten">Habitatnätverk <select id="ar-natverk" aria-label="Habitatnätverk">${indata.natverkLista.map((n) => `<option value="${esc(n.natverk_id)}"${n.natverk_id === (indata.valtNatverk ?? indata.ekologi?.artprofil_id) ? " selected" : ""}>${esc(n.visningsnamn)}</option>`).join("")}</select></label>`
      : "";
  if (indata.ekologi) {
    const ekoKallaDirekt = [
      resultatEtikett(indata.ekologi),
      kallRad(indata.ekologi),
      ...antagandeRader(indata.ekologi),
      intervallForklaring(indata.ekologi),
    ].filter(Boolean);
    const ekoKallaHtmlDirekt =
      ekoKallaDirekt.length > 0
        ? `<ul class="flode-liten flode-dampad" id="rs-eko-kalla">${ekoKallaDirekt.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>`
        : "";
    const ekoVarningDirekt = [
      ...(indata.ekologi.varningar ?? []),
      ...(indata.ekologiFel ? [`Ekologisvaret gick inte att hämta: ${indata.ekologiFel}`] : []),
    ];
    const ekoTalDirekt = indata.ekologi.efter
      ? talListaHtml(nyckeltal("ekologi", indata.underlag))
      : nulageEkologiTalHtml(indata.underlag);
    return `${natverkValDirekt}${indata.ekoLagerHtml}
            <div class="ar-doman-huvud"><h1 class="flode-h" id="ar-rubrik">Ekologi · Konnektivitet</h1><span class="ar-skiss-badge">SKISS</span></div>
            ${ekoTalDirekt}
            ${indata.dpcHtml}
            ${ekoKallaHtmlDirekt}
            ${ekoVarningDirekt.length > 0 ? `<p class="flode-liten flode-dampad">${esc(ekoVarningDirekt.join(" "))}</p>` : ""}
            <p class="flode-liten flode-dampad">${nulageTipsHtmlForAmne("ekologi")}</p>`;
  }
  if (indata.ekologiFel) {
    return `${natverkValDirekt}<h1 class="flode-h" id="ar-rubrik">Ekologi &amp; GYF</h1>
            ${ekologiFelHtml(indata.ekologiFel, indata.natverkLista.length > 1)}
            <p class="flode-liten flode-dampad">Du kan ändå använda Skrivbordskontroll och Grönytefaktor (GYF) nedan.</p>`;
  }
  if (indata.ekologiLaddar) {
    return `${natverkValDirekt}<div class="ar-doman-huvud"><h1 class="flode-h" id="ar-rubrik">Ekologi · Konnektivitet</h1><span class="ar-skiss-badge">SKISS</span></div>
            ${analysVantarHtml("Beräknar ekologisk konnektivitet (ECA, PC, dPC och strömtäthet) … Skrivbordskontroll och GYF nedan kan användas direkt.", indata.ekologiVantText, "ar-eko-avbryt", "ar-eko-laddar")}`;
  }
  return null;
}

export function faltHtml(f: Falt, fel: string | undefined): string {
  const id = `ar-f-${f.nyckel}`;
  const hjalp = f.hjalp ? `<span class="flode-liten flode-dampad" id="${id}-h">${esc(f.hjalp)}</span>` : "";
  const beskr = ` aria-describedby="${id}-h${fel ? ` ${id}-fel` : ""}"`;
  let k: string;
  if (f.slag === "val") {
    k = `<select id="${id}" data-nyckel="${f.nyckel}"${beskr}>${(f.alternativ ?? []).map((opt) => `<option value="${esc(opt.varde)}"${opt.varde === f.varde ? " selected" : ""}>${esc(opt.etikett)}</option>`).join("")}</select>`;
  } else if (f.slag === "ja_nej") {
    k = `<input type="checkbox" id="${id}" data-nyckel="${f.nyckel}"${f.varde === "ja" ? " checked" : ""}${beskr} />`;
  } else {
    k = `<input type="text" inputmode="decimal" id="${id}" data-nyckel="${f.nyckel}" value="${esc(f.varde)}"${beskr} autocomplete="off" />${f.enhet ? ` <span class="flode-dampad">${esc(f.enhet)}</span>` : ""}`;
  }
  return `<div class="flode-falt"><label for="${id}">${esc(f.etikett)}</label>${k}${hjalp}${fel ? `<span class="flode-fel flode-liten" id="${id}-fel" role="alert">${esc(fel)}</span>` : ""}</div>`;
}

export function markSnabbHtml(nuDelta: number | null): string {
  return `<div class="ar-mark-snabb" role="group" aria-label="Snabbval höj eller sänk mark">
        ${MARK_SNABB_M.map((d) => {
          const text = `${d > 0 ? "+" : "−"}${formatera(Math.abs(d), 1)} m`;
          const aktiv = nuDelta !== null && Math.abs(nuDelta - d) < 1e-6;
          return `<button type="button" data-mark-delta="${d}" aria-pressed="${aktiv}">${esc(text)}</button>`;
        }).join("")}
      </div>`;
}

export function sparadeListaHtml(
  scenarier: readonly ScenarioPost[],
  aktivSlug: string | null | undefined,
  listFel: string | null,
): string {
  const rad = scenarier
    .map(
      (x) => `<li class="flode-scen${aktivSlug === x.slug ? " aktivt" : ""}">
          <span>${esc(x.namn)} <span class="flode-dampad flode-liten">${formatera(x.antal_andringar, 0)} ändring${x.antal_andringar === 1 ? "" : "ar"}</span></span>
          <span class="flode-scen-knappar">
            <button type="button" data-oppna="${esc(x.slug)}">Öppna</button>
            <button type="button" data-bytnamn="${esc(x.slug)}">Byt namn</button>
            <button type="button" data-tabort="${esc(x.slug)}" aria-label="Ta bort ${esc(x.namn)}">Ta bort</button>
          </span></li>`,
    )
    .join("");
  return `
      <div class="flode-rad"><button type="button" class="flode-knapp" id="ar-nytt">Nytt tomt förslag</button></div>
      ${listFel ? `<p class="flode-fel flode-liten" role="alert">${esc(listFel)}</p>` : ""}
      ${rad ? `<ul class="flode-scenlista">${rad}</ul>` : `<p class="flode-liten flode-dampad">Inga sparade förslag än.</p>`}`;
}

export const KOMMANDONAMN: Record<Kommando, string> = {
  valj: "Flytta / markera",
  hus: "Nytt hus",
  linje: "Mur / linje",
  yta: "Mark / yta",
  laggtill: "Lägg till hörn",
  tabort: "Ta bort hörn",
  klipp: "Klipp",
  ihop: "Slå ihop",
  vand: "Vänd",
  forenkla: "Förenkla",
  foljkant: "Följ kant",
  fast: "Fäst",
  ratVinkel: "Rät vinkel",
  angra: "Ångra",
  goraOm: "Gör om",
};

export function tangenterTabellHtml(k: Tangentkarta): string {
  return `<table class="flode-tabell"><tbody>${KOMMANDON.map((c) => `<tr><th scope="row">${esc(KOMMANDONAMN[c])}</th><td><input type="text" readonly data-kommando="${c}" value="${esc(tangentEtikett(k[c]))}" aria-label="Tangent för ${esc(KOMMANDONAMN[c])}" size="6" /></td></tr>`).join("")}</tbody></table>
        <button type="button" class="flode-knapp" id="ar-tangenter-forval">Återställ förval</button>`;
}

export function vaxelOchVattenUnderHtml(lage: ArbetsLage, underlagEtikett: string): string {
  return `<div class="ar-vaxel" role="group" aria-label="Kartläge" id="ar-vaxel">
          ${ARBETSLAGEN.map(([id, n]) => `<button type="button" data-lage="${id}" aria-pressed="${id === lage}">${esc(n)}</button>`).join("")}
        </div>
        <div class="ar-vattenunder" id="ar-vattenunder" hidden>
          <label class="flode-kryss"><input type="checkbox" id="ar-vatten-under" checked /> <span id="ar-vatten-under-text">${esc(underlagEtikett)}</span></label>
          <label class="flode-kryss" id="ar-flode-under-rad" hidden><input type="checkbox" id="ar-flode-under" /> Flödesvägar under</label>
        </div>`;
}

export function kartaOverlaggHtml(): string {
  return `<div class="ar-redigera-3d" id="ar-redigera-3d" hidden>
          <div class="ar-redigera-3d-huvud"><span>3D-vy</span><button type="button" id="ar-redigera-3d-stang" aria-label="Stäng 3D-förhandsvisning">×</button></div>
          <div class="ar-redigera-3d-yta" id="ar-redigera-3d-yta"></div>
        </div>
        <div class="flode-svep" id="ar-svep-rad" hidden>
          <span>Nuläge</span><input id="ar-svep" type="range" min="0" max="100" value="50" aria-label="Svepgräns: till vänster nuläge, till höger efter" /><span>Efter</span>
        </div>
        <div class="ar-tom-kort" id="ar-tom-kort" hidden></div>
        <div class="flode-kartkort flode-forklaring ar-tecken" id="ar-tecken" hidden></div>
        <div class="flode-kartkort ar-hjalp" id="ar-hjalp" role="status" hidden></div>`;
}

export function snabbLagerInnehallHtml(indata: {
  roller: readonly LagerVal[];
  aktivNyckel: string | null;
  vektorer: ReadonlyArray<{ slag: VektorSlag; namn: string; hjalp: string }>;
  vektorPa: ReadonlySet<VektorSlag>;
  vektorGrans: Partial<Record<VektorSlag, number>>;
}): { knapparHtml: string; gransRaderHtml: string } {
  const matt = indata.roller.filter((x) => !x.kontroll);
  const kontroller = indata.roller.filter((x) => x.kontroll);
  const knappar: string[] = [];
  for (const m of matt) {
    const etikett = ROLL_SNABBNAMN[m.roll] ?? m.etikett;
    knappar.push(`<button type="button" data-lager-val="${esc(m.nyckel)}" aria-pressed="${m.nyckel === indata.aktivNyckel}">${esc(etikett)}</button>`);
  }
  for (const v of indata.vektorer) {
    const kort = v.slag === "sankor" ? "Sänkor" : v.slag === "flodesvagar" ? "Flödesvägar" : v.slag === "rannsten_flode" ? "Rännstenar" : v.namn;
    knappar.push(`<button type="button" data-vektor-knapp="${v.slag}" aria-pressed="${indata.vektorPa.has(v.slag)}" title="${esc(v.hjalp)}">${esc(kort)}</button>`);
  }
  for (const k of kontroller) {
    knappar.push(`<button type="button" data-lager-val="${esc(k.nyckel)}" aria-pressed="${k.nyckel === indata.aktivNyckel}">${esc(k.etikett)}</button>`);
  }
  const gransRaderHtml = indata.vektorer
    .filter((x) => indata.vektorPa.has(x.slag) && GRANSER[x.slag])
    .map((x) => {
      const g = GRANSER[x.slag]!;
      const v = indata.vektorGrans[x.slag] ?? g.forval;
      return `<label class="ar-grans-rad">${esc(g.namn)} <input type="range" min="0" max="100" value="${gransPos(g, v)}" data-grans="${x.slag}" aria-label="${esc(g.namn)}" /> <output data-grans-ut="${x.slag}">${formateraHogst(v, 1)} ${esc(g.enhet)}</output></label>`;
    })
    .join("");
  return { knapparHtml: knappar.join(""), gransRaderHtml };
}

export function korKnapparBlockHtml(indata: {
  arEkologiUtanNmd: boolean;
  lage: ArbetsLage;
  harRitatForslag: boolean;
  harAktuellt: boolean;
  pagar: boolean;
  korningLage: boolean | undefined;
  kanKoraAktivt: boolean;
  kanKoraAlla: boolean;
  etiketter: { arFlerAmnen: boolean; nulage: string; raknaOmNulage: string; forslag: string; allaNulage: string; allaForslag: string };
  /** Rollen läsare (W12): knapparna stängs av och en rad säger varför. */
  lasare?: boolean;
}): { knappar: string; allaKnapp: string } {
  const { arEkologiUtanNmd, lage, harRitatForslag, harAktuellt, pagar, korningLage, kanKoraAktivt, kanKoraAlla, etiketter } = indata;
  if (indata.lasare) {
    const av = ` disabled title="${esc(LASARE_TEXT)}"`;
    const knappar = (harAktuellt && !harRitatForslag ? `<button type="button" class="flode-knapp" id="ar-rita-forslag"${av}>Rita förslag</button>` : "")
      + `<button type="button" class="flode-knapp" id="ar-kor-nulage"${av}>${esc(harAktuellt ? etiketter.raknaOmNulage : etiketter.nulage)}</button>`
      + `<p class="flode-liten flode-dampad" id="ar-lasare">${esc(LASARE_TEXT)}</p>`;
    return { knappar, allaKnapp: "" };
  }
  let knappar = "";
  let allaMal: "nulage" | "forslag" = "nulage";
  if (arEkologiUtanNmd && lage !== "redigera") {
    knappar = `<button type="button" class="flode-knapp" id="ar-kor-nulage" disabled title="Geografin saknar NMD-underlag för konnektivitet">Beräkna konnektivitet (saknar NMD)</button>`;
  } else if (harRitatForslag) {
    if (lage === "nulage" && !harAktuellt) {
      knappar = `<button type="button" class="flode-knapp svart" id="ar-kor-nulage"${kanKoraAktivt ? "" : " disabled"}>${pagar && korningLage ? "Beräknar …" : esc(etiketter.nulage)}</button>`
        + `<button type="button" class="flode-knapp" id="ar-kor-forslag"${kanKoraAktivt ? "" : " disabled"}>${pagar && !korningLage ? "Beräknar …" : esc(etiketter.forslag)}</button>`;
    } else {
      knappar = `<button type="button" class="flode-knapp svart" id="ar-kor-forslag"${kanKoraAktivt ? "" : " disabled"}>${pagar && !korningLage ? "Beräknar …" : esc(etiketter.forslag)}</button>`;
      if (!harAktuellt) {
        knappar += `<button type="button" class="flode-knapp" id="ar-kor-nulage"${kanKoraAktivt ? "" : " disabled"}>${pagar && korningLage ? "Beräknar …" : esc(etiketter.nulage)}</button>`;
      }
      allaMal = "forslag";
    }
  } else if (!harAktuellt) {
    knappar = `<button type="button" class="flode-knapp svart" id="ar-kor-nulage"${kanKoraAktivt ? "" : " disabled"}>${pagar ? "Beräknar …" : esc(etiketter.nulage)}</button>`;
  } else {
    knappar = `<button type="button" class="flode-knapp" id="ar-rita-forslag">Rita förslag</button><button type="button" class="flode-knapp" id="ar-kor-nulage"${kanKoraAktivt ? "" : " disabled"}>${pagar ? "Beräknar …" : esc(etiketter.raknaOmNulage)}</button>`;
  }
  const allaKnapp =
    etiketter.arFlerAmnen && !arEkologiUtanNmd
      ? `<button type="button" class="flode-knapp diskret ar-kor-alla" id="ar-kor-alla" data-kor-alla="${allaMal}"${kanKoraAlla ? "" : " disabled"}>${esc(allaMal === "forslag" ? etiketter.allaForslag : etiketter.allaNulage)}</button>`
      : "";
  return { knappar, allaKnapp };
}

/**
 * Kör-knapparna utifrån projektrollen (W12): för läsare kan ingen körning startas, och knapparna är
 * avstängda med förklaring. `kanStartaAktivt`/`kanStartaAlla` är vad valen i övrigt tillåter.
 */
export function korKnapparForRoll(
  indata: Omit<Parameters<typeof korKnapparBlockHtml>[0], "kanKoraAktivt" | "kanKoraAlla" | "lasare"> & {
    roll: string | null | undefined;
    kanStartaAktivt: boolean;
    kanStartaAlla: boolean;
  },
): { knappar: string; allaKnapp: string; kanKoraAktivt: boolean } {
  const { roll, kanStartaAktivt, kanStartaAlla, ...rest } = indata;
  const lasare = arLasare(roll);
  const kanKoraAktivt = !lasare && !rest.pagar && kanStartaAktivt;
  const kanKoraAlla = !lasare && !rest.pagar && kanStartaAlla;
  return { ...korKnapparBlockHtml({ ...rest, kanKoraAktivt, kanKoraAlla, lasare }), kanKoraAktivt };
}

/**
 * Statusraden under kör-knapparna (W1): förloppet med Avbryt under väntan, felet som fel, och
 * Fortsätt vänta när väntan slutade utan svar från servern.
 */
export function korStatusHtml(indata: {
  pagar: boolean;
  text: string;
  /** Text efter förloppet (valt regn). */
  tillagg: string | null;
  fel: string | null;
  kanFortsatta: boolean;
  varning: string | null;
  /** Upplysning efter en klar körning som inte är ett fel (t.ex. inget kartlager att visa). */
  besked?: string | null;
}): string {
  if (indata.pagar) {
    return `<p class="flode-liten" role="status" aria-live="polite">${esc(indata.text || "Beräknar …")}${indata.tillagg ? ` · ${esc(indata.tillagg)}` : ""}</p>`
      + `<button type="button" class="flode-knapp diskret" id="ar-kor-avbryt">Avbryt</button>`
      + `<p class="flode-liten flode-dampad">${esc(AVBRYT_NOT)}</p>`;
  }
  if (indata.fel) {
    const fortsatt = indata.kanFortsatta
      ? `<button type="button" class="flode-knapp diskret" id="ar-kor-fortsatt">Fortsätt vänta</button>`
      : "";
    return `<p class="flode-fel flode-liten" role="alert">${esc(indata.fel)}</p>${fortsatt}`;
  }
  const besked = indata.besked ? `<p class="flode-liten" role="status">${esc(indata.besked)}</p>` : "";
  return besked + (indata.varning ? `<p class="flode-liten flode-dampad">${esc(indata.varning)}</p>` : "");
}

/**
 * Panelen när ämnet saknar visat resultat (W9): under en beräkning förloppet, efter ett misslyckat
 * resultatanrop felet med Försök igen, och först annars texten att inget är beräknat än.
 */
export function utanResultatHtml(indata: {
  amne: string;
  amnesnamn: string;
  pagar: boolean;
  korningText: string;
  resultatFel: string | null;
  nulageKnapp: string;
  solBlock: string;
}): string {
  const { amnesnamn, pagar, korningText, resultatFel, nulageKnapp, solBlock } = indata;
  if (pagar) {
    return `${solBlock}<h1 class="flode-h" id="ar-rubrik">Beräknar …</h1><p class="flode-dampad" role="status">${esc(korningText)}</p>`;
  }
  if (resultatFel) {
    return `${solBlock}<h1 class="flode-h" id="ar-rubrik">${esc(amnesnamn)} – nuläge</h1>
           <div class="flode-ruta varning" role="alert"><p><strong>Resultatet för ${esc(amnesnamn.toLowerCase())} gick inte att hämta</strong></p><p>${esc(resultatFel)}</p>
           <div class="flode-handlingar"><button type="button" class="flode-knapp svart" id="ar-resultat-igen">Försök igen</button></div></div>`;
  }
  return `${solBlock}<h1 class="flode-h" id="ar-rubrik">${esc(amnesnamn)} – nuläge</h1>
           <p class="flode-dampad">Inga beräknade resultat för ${esc(amnesnamn.toLowerCase())} ännu. Tryck <strong>${esc(nulageKnapp)}</strong> ovan för att räkna ut projektets befintliga läge, eller byt till <strong>Redigera förslag</strong> för att rita ändringar.</p>`;
}
