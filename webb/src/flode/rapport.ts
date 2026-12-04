/*
 * Steg 3 · Rapport: innehållsförteckning med en statusprick per fråga, förhandsvisning (serif i
 * brödtexten) och kontroll med export (PDF och Word). Innehållet kommer ur rapportarkivet
 * (`GET /api/projekt/<id>/rapporter/<rapport>`); talen är Flodens värden ur påståendenas belägg och
 * markeras. Panelen "Skapa rapport" (rapportskapa.ts) startar ett jobb på servern (K48), visar förloppet och
 * läser sedan in den nya rapporten med export.
 */
import { hamtaRapportJobb, lasJson, startaRapportJobb } from "../api.ts";
import { esc } from "../sidor.ts";
import { formatera } from "../tal.ts";
import { felBeskedHtml, kopplaLaddaOm, sidFel } from "./felhandling.ts";
import { kontoLage } from "../konto.ts";
import type {
  BullerSparr,
  RapportAiMojlighet,
  RapportAmne,
  RapportJobb,
  RapportRad,
} from "../types.ts";
import type { Avslutbar } from "./projektlista.ts";
import { flodeAdress } from "./adress.ts";
import { hamtaFragelista } from "./fragor.ts";
import {
  arPagaende,
  behoverLuftForm,
  byggRapportValForSkapa,
  knappLage,
  MAX_LUFT_CSV_BYTES,
  SAMLAD_AMNEN_ORDNING,
  skapaPanelHtml,
  TOMT_LUFT_FORM,
  valideraLuftIndata,
  valjUnderlag,
  type LuftFormTillstand,
} from "./rapportskapa.ts";
import type { FlodeFraga } from "./status.ts";
import { sparaTillstand, tillstandFor } from "./tillstand.ts";
import { troskelRapportVarde } from "./troskelval.ts";
import { efterFel, efterSvar, harStannat, nyVakt, type Vakt } from "./vantan.ts";

export interface RapportDel {
  text: string;
  tal: boolean;
}
export interface RapportPastaende {
  pastaende_id: string;
  status: string;
  status_text: string;
  fordjupning: string;
  fordjupning_text: string;
  delar: RapportDel[];
  belagg: string[];
  forutsattning: string | null;
  saknat_underlag: string[];
}
export interface RapportFraga {
  id: string;
  fraga: string;
  pastaenden: RapportPastaende[];
}
export interface RapportInnehall extends RapportRad {
  skede: string;
  avsandare: string;
  fragor: RapportFraga[];
  metodnotis: string;
  kontroll_punkter: Array<{ id: string; rubrik: string; godkand: boolean; fel: string[] }>;
  ai_resonemang?: { skribent?: string | null; granskare?: string | null; kapitel?: string[] } | null;
}

export type Prick = "gron" | "gul" | "gra";

/** Statusprick per fråga ur påståendenas fördjupningsbehov (samma trafikljus som rapporten): sämst gäller. */
export function prickFor(f: RapportFraga): Prick {
  if (f.pastaenden.length === 0) return "gra";
  if (f.pastaenden.some((p) => p.fordjupning === "kan_inte_avgoras")) return "gra";
  if (f.pastaenden.some((p) => p.fordjupning === "ja")) return "gul";
  return "gron";
}

export const PRICK_TEXT: Record<Prick, string> = {
  gron: "Ingen fördjupning behövs i detta skede",
  gul: "Behöver fördjupas",
  gra: "Kan inte avgöras med nuvarande underlag",
};

/** Kort synlig statustext bredvid varje färgprick i rapportens innehållsförteckning (U5e). */
export const PRICK_ETIKETT: Record<Prick, string> = {
  gron: "Klar",
  gul: "Fördjupa",
  gra: "Underlag saknas",
};

export type StatusMarkorLage = Prick | "klar" | "pagar" | "koad" | "ko" | "kor" | "fel" | "kontrollera";

export interface StatusMarkorInfo {
  prick: Prick | "fel";
  etikett: string;
  beskrivning: string;
}

/** Samtliga statuslägen med synlig textetikett och skärmläsarbeskrivning (aldrig enbart färg). */
export const STATUS_MARKOR_INFO: Record<StatusMarkorLage, StatusMarkorInfo> = {
  gron: { prick: "gron", etikett: PRICK_ETIKETT.gron, beskrivning: PRICK_TEXT.gron },
  gul: { prick: "gul", etikett: PRICK_ETIKETT.gul, beskrivning: PRICK_TEXT.gul },
  gra: { prick: "gra", etikett: PRICK_ETIKETT.gra, beskrivning: PRICK_TEXT.gra },
  klar: { prick: "gron", etikett: "Klar", beskrivning: "Klar" },
  pagar: { prick: "gul", etikett: "Pågår", beskrivning: "Pågår" },
  kor: { prick: "gul", etikett: "Pågår", beskrivning: "Pågår" },
  koad: { prick: "gra", etikett: "Köad", beskrivning: "Köad" },
  ko: { prick: "gra", etikett: "Köad", beskrivning: "Köad" },
  kontrollera: { prick: "gul", etikett: "Kontrollera", beskrivning: "Kontrollera" },
  fel: { prick: "fel", etikett: "Fel", beskrivning: "Fel" },
};

/** Statusprick med synlig text bredvid pricken (tillgänglig för färgblinda och skärmläsare). */
export function statusMarkorHtml(lage: StatusMarkorLage, beskrivning?: string): string {
  const info = STATUS_MARKOR_INFO[lage];
  const full = beskrivning ?? info.beskrivning;
  const aria = full && full !== info.etikett ? `${info.etikett}: ${full}` : info.etikett;
  return `<span class="flode-statusmarkor ${info.prick}" data-status-lage="${esc(lage)}" role="status" title="${esc(full)}" aria-label="${esc(aria)}"><span class="flode-prick ${info.prick}" aria-hidden="true"></span><span class="flode-statusmarkor-text">${esc(info.etikett)}</span></span>`;
}

/** En frågerad i rapportens innehållsförteckning: frågetext + tillgänglig statusmarkör med text. */
export function innehallRadHtml(f: RapportFraga): string {
  const p = prickFor(f);
  return `<button type="button" class="flode-innehall-rad" data-mal="fraga-${esc(f.id)}"><span class="flode-innehall-titel">${esc(f.id)} ${esc(f.fraga)}</span>${statusMarkorHtml(p)}</button>`;
}

/** Sammanfattningens mening, bara räknad på rapportens egna frågor. */
export function sammanfattningsText(fragor: ReadonlyArray<RapportFraga>): string {
  const n = fragor.length;
  const gul = fragor.filter((f) => prickFor(f) === "gul").length;
  const gra = fragor.filter((f) => prickFor(f) === "gra").length;
  return `Av de ${n} frågorna behöver ${gul} utredas vidare och ${gra} kan inte bedömas med nuvarande underlag.`;
}

const datum = (iso: string): string => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso.slice(0, 10) : d.toLocaleDateString("sv-SE", { year: "numeric", month: "long", day: "numeric" });
};

export function pastaendeHtml(p: RapportPastaende): string {
  const text = p.delar.map((d) => (d.tal ? `<mark>${esc(d.text)}</mark>` : esc(d.text))).join("");
  const meta = [p.status_text, p.fordjupning_text, p.belagg.length > 0 ? `Belägg: ${p.belagg.join(", ")}` : ""].filter(Boolean).join(". ");
  const saknat = p.saknat_underlag.length > 0 ? ` Saknas: ${p.saknat_underlag.join(" ")}` : "";
  return `<p class="flode-brodtext">${text}</p><p class="flode-rapport-meta">${esc(meta)}.${esc(saknat)}</p>`;
}

export function visaRapport(rot: HTMLElement, projekt: string): Avslutbar {
  let avslutad = false;
  rot.innerHTML = `<div class="flode-sida"><p class="flode-dampad flode-pad">Hämtar rapporten …</p></div>`;
  const bas = `/api/projekt/${encodeURIComponent(projekt)}/rapporter`;
  const t = tillstandFor(projekt);
  const ac = new AbortController();
  kopplaLaddaOm(rot, ac.signal);
  let amnen: RapportAmne[] = [];
  let korbaraAmnen: string[] = [];
  let samladValdaAmnen: string[] = [];
  let bullerSparrad: BullerSparr | null = null;
  let ai: RapportAiMojlighet | null = null;
  let aiVald = false;
  let valtAmne = "skyfall";
  let jobb: RapportJobb | null = null;
  let jobbFel: string | null = null;
  let katalog: FlodeFraga[] | null = null;
  let timer: number | null = null;
  const luftForm: LuftFormTillstand = { ...TOMT_LUFT_FORM };

  const aktivtAmne = (): RapportAmne | undefined => amnen.find((a) => a.id === valtAmne);

  const underlagNu = (): ReturnType<typeof valjUnderlag> =>
    valjUnderlag(
      aktivtAmne(),
      t.scenario,
      t.valda,
      katalog,
      luftForm.anvandNySerie,
      amnen,
      valtAmne === "samlad" ? samladValdaAmnen : undefined,
    );

  const uppdateraLuftKnappOchFel = (): void => {
    const amne = aktivtAmne();
    const lage = knappLage(
      amne,
      t.bestallning,
      arPagaende(jobb),
      underlagNu().saknasKorning,
      luftForm,
      valtAmne === "samlad" ? samladValdaAmnen : undefined,
    );
    const knapp = rot.querySelector<HTMLButtonElement>("#rp-skapa-knapp");
    if (knapp) knapp.disabled = !lage.aktiv;
    const not = rot.querySelector<HTMLElement>("#rp-knapp-not");
    if (not) not.textContent = lage.text;
    const felEl = rot.querySelector<HTMLElement>("#rp-luft-fel");
    if (felEl) {
      const luftFel = behoverLuftForm(
        amne,
        luftForm,
        valtAmne === "samlad" ? samladValdaAmnen : undefined,
      )
        ? valideraLuftIndata(luftForm)
        : null;
      felEl.hidden = !luftFel;
      felEl.textContent = luftFel ?? "";
    }
  };

  const frageurvalHtml = (): string => {
    const amnesFragor = (katalog ?? []).filter((f) => {
      if (valtAmne === "samlad") {
        const a = f.amne === "sol" ? "dagsljus" : f.amne;
        const tillatna = samladValdaAmnen.length > 0 ? samladValdaAmnen : korbaraAmnen;
        return tillatna.length > 0 ? tillatna.includes(a) : SAMLAD_AMNEN_ORDNING.includes(a as (typeof SAMLAD_AMNEN_ORDNING)[number]);
      }
      return f.amne === valtAmne;
    });
    const valdaAntal = amnesFragor.filter((f) => t.valda?.has(f.id)).length;
    const listaHtml =
      amnesFragor.length > 0
        ? `<div class="ar-rapport-fraglista">${amnesFragor
            .map(
              (f) => `<label class="ar-rapport-fragarad"><input type="checkbox" data-rp-fraga="${esc(f.id)}"${t.valda?.has(f.id) ? " checked" : ""} /><span>${esc(f.id)} ${esc(f.text)}</span></label>`,
            )
            .join("")}</div>`
        : `<p class="flode-liten flode-dampad">Inga katalogfrågor hämtade för det här ämnet än.</p>`;
    return `<details class="ar-rapport-fragor" id="rp-frageurval">
      <summary>Frågeurval &amp; beställning (${amnesFragor.length > 0 ? `${valdaAntal} av ${amnesFragor.length} valda` : "alla frågor"})</summary>
      ${listaHtml}
      <p class="flode-liten flode-dampad">Välj vilka frågor som ska ingå i rapporten, eller öppna <a href="${flodeAdress(projekt, "fragor")}">hela frågevyn</a>.</p>
    </details>`;
  };

  const ritaSkapa = (): void => {
    const m = rot.querySelector<HTMLElement>("#rp-skapa");
    if (!m) return;
    const oppen = m.querySelector<HTMLDetailsElement>("#rp-frageurval")?.open ?? false;
    m.innerHTML =
      frageurvalHtml() +
      skapaPanelHtml({
        projekt,
        underlag: underlagNu(),
        amnen,
        valt: valtAmne,
        best: t.bestallning,
        jobb,
        fel: jobbFel,
        luftForm,
        skyfallTroskel: t.troskel,
        ai,
        aiVald,
        samladAmnen: samladValdaAmnen,
        korbaraAmnen,
        bullerSparrad,
      });
    if (oppen) {
      const det = m.querySelector<HTMLDetailsElement>("#rp-frageurval");
      if (det) det.open = true;
    }
  };

  const ritaTom = (text: string, fel = false, ferdig = false): void => {
    rot.innerHTML = `
      <div class="flode-sida"><section class="flode-bred" aria-labelledby="rp-rubrik">
        <h1 id="rp-rubrik" class="flode-h">Rapport</h1>
        ${ferdig ? text : `<p class="${fel ? "flode-fel" : "flode-dampad"}"${fel ? ' role="alert"' : ""}>${text}</p>`}
        <div id="rp-skapa"></div>
      </section></div>`;
    ritaSkapa();
  };

  const rita = (r: RapportInnehall, lista: RapportRad[]): void => {
    const nav = r.fragor.map(innehallRadHtml).join("");
    const val = lista.length > 1
      ? `<label class="flode-falt"><span class="flode-liten flode-dampad">Rapport</span><select id="rp-val">${lista.map((x) => `<option value="${esc(x.rapport_id)}"${x.rapport_id === r.rapport_id ? " selected" : ""}>${esc(x.titel)} (${esc(x.skapad.slice(0, 10))})</option>`).join("")}</select></label>`
      : "";
    const fragorHtml = r.fragor
      .map((f) => `<h2 id="fraga-${esc(f.id)}">${esc(f.id)} ${esc(f.fraga)}</h2>${f.pastaenden.length > 0 ? f.pastaenden.map(pastaendeHtml).join("") : `<p class="flode-rapport-meta">Inget påstående för frågan i den här rapporten.</p>`}`)
      .join("");
    const k = r.kontroll;
    const kontrollRuta = !k
      ? `<p class="flode-ruta">Rapporten är inte kontrollerad än. Export kräver en godkänd kontroll.</p>`
      : k.godkand
        ? `<p class="flode-ruta ok">Kontrollen är godkänd. Markerade tal hämtas ur Floden och kan inte skrivas för hand.</p>`
        : `<p class="flode-ruta varning">Kontrollen hittade ${k.antal_fel} fel. Rapporten kan inte exporteras förrän de är rättade.</p>`;
    const punkter = r.kontroll_punkter
      .map((q) => `<li><span>${esc(q.rubrik)}</span><span class="${q.godkand ? "ok" : "fel"}">${q.godkand ? "Godkänd" : "Fel"}</span></li>`)
      .join("");
    const knapp = (fmt: "pdf" | "word", namn: string, svart: boolean): string =>
      r.filer[fmt]
        ? `<a class="flode-knapp stor${svart ? " svart" : ""}" href="${bas}/${encodeURIComponent(r.rapport_id)}/fil/${fmt}" download>${namn}</a>`
        : `<span class="flode-knapp stor inaktiv" aria-disabled="true">${namn}</span>`;
    // den tekniska bilagan är ett eget dokument i utredningsdispositionen
    const bilageknapp = (fmt: "pdf" | "word", namn: string): string =>
      r.filer[`${fmt}_bilaga`]
        ? `<a class="flode-knapp stor" href="${bas}/${encodeURIComponent(r.rapport_id)}/fil/${fmt}-bilaga" download>${namn}</a>`
        : "";
    const harFil = Boolean(r.filer.pdf || r.filer.word);
    const aiNotis = r.ai_resonemang
      ? `<p class="flode-ruta" id="rp-ai-meta">Löptexten skrevs och granskades med språkmodell (${esc(r.ai_resonemang.skribent ?? "okänd")}, granskare ${esc(r.ai_resonemang.granskare ?? "okänd")}). Alla tal kommer från Floden.</p>`
      : "";
    rot.innerHTML = `
      <div class="flode-sida flode-rapportsida">
        <nav class="flode-innehall" aria-labelledby="innehall-rubrik">
          <h2 id="innehall-rubrik" class="flode-liten-rubrik">Innehåll</h2>
          ${val}
          <button type="button" class="flode-innehall-rad" data-mal="rp-sammanfattning">Sammanfattning</button>
          ${nav}
          <button type="button" class="flode-innehall-rad" data-mal="rp-metod">Metod och osäkerhet</button>
        </nav>
        <section class="flode-forhandsvisning" aria-label="Förhandsvisning" tabindex="0">
          <article class="flode-papper">
            <div class="flode-rapport-huvud"><strong>${esc(r.avsandare || "Floden")}</strong><span>Skissunderlag · ${esc(datum(r.skapad))}</span></div>
            <h1 id="rp-rubrik" class="flode-rapport-titel">${esc(r.titel)}</h1>
            ${aiNotis}
            <h2 id="rp-sammanfattning" class="visuellt-dold">Sammanfattning</h2>
            <p class="flode-brodtext">${esc(sammanfattningsText(r.fragor))}</p>
            ${fragorHtml}
            <h2 id="rp-metod">Metod och osäkerhet</h2>
            <p class="flode-brodtext">${esc(r.metodnotis || "Metodens och osäkerhetens redovisning finns i den exporterade rapporten.")}</p>
          </article>
        </section>
        <aside class="flode-panel" aria-labelledby="kontroll-rubrik">
          <div id="rp-skapa"></div>
          <h2 id="kontroll-rubrik" class="flode-h">Kontroll</h2>
          ${kontrollRuta}
          <ul class="flode-kontrollista">${punkter}</ul>
          <div class="flode-rad-slut">
            ${harFil ? "" : `<p class="flode-liten flode-dampad">Ingen fil är exporterad ännu. Exporten görs efter en godkänd kontroll.</p>`}
            <div class="flode-export">${knapp("pdf", "PDF", true)}${knapp("word", "Word", false)}${bilageknapp("pdf", "Teknisk bilaga (PDF)")}${bilageknapp("word", "Teknisk bilaga (Word)")}</div>
          </div>
        </aside>
      </div>`;
    ritaSkapa();
    rot.querySelector<HTMLSelectElement>("#rp-val")?.addEventListener("change", (h) => void ladda((h.target as HTMLSelectElement).value, lista));
    for (const b of Array.from(rot.querySelectorAll<HTMLButtonElement>("[data-mal]"))) {
      b.addEventListener("click", () => rot.querySelector<HTMLElement>(`#${CSS.escape(b.dataset.mal ?? "")}`)?.scrollIntoView({ block: "start", behavior: "smooth" }));
    }
  };

  const ladda = async (id: string, lista: RapportRad[]): Promise<void> => {
    try {
      const r = await lasJson<RapportInnehall>(`${bas}/${encodeURIComponent(id)}`);
      if (!avslutad) rita(r, lista);
    } catch (e) {
      if (!avslutad) ritaTom(felBeskedHtml(sidFel(e, "Rapporten", kontoLage(), `/#/p/${encodeURIComponent(projekt)}/rapport`), esc), true, true);
    }
  };

  const stoppaTimer = (): void => {
    if (timer !== null) window.clearInterval(timer);
    timer = null;
  };
  const lasAmneLista = (svar: {
    amnen?: RapportAmne[];
    samlad?: RapportAmne;
    korbara_amnen?: string[];
    buller_sparrad?: BullerSparr;
    ai?: RapportAiMojlighet;
  }): void => {
    const basAmnen = svar.amnen ?? amnen.filter((a) => a.id !== "samlad");
    amnen = svar.samlad ? [...basAmnen, svar.samlad] : basAmnen;
    korbaraAmnen = svar.korbara_amnen ?? svar.samlad?.korbara_amnen ?? korbaraAmnen;
    if (samladValdaAmnen.length === 0 && korbaraAmnen.length > 0) {
      samladValdaAmnen = [...korbaraAmnen];
    }
    bullerSparrad = svar.buller_sparrad ?? bullerSparrad;
    ai = svar.ai ?? ai;
  };
  const efterJobb = async (): Promise<void> => {
    // Läs in listan på nytt och visa den nya rapporten (med export om kontrollen godkände den).
    try {
      const svar = await lasJson<{
        rapporter: RapportRad[];
        amnen?: RapportAmne[];
        samlad?: RapportAmne;
        korbara_amnen?: string[];
        buller_sparrad?: BullerSparr;
        ai?: RapportAiMojlighet;
      }>(bas);
      lasAmneLista(svar);
      const nyId = jobb?.rapport_id ?? svar.rapporter[0]?.rapport_id;
      if (nyId && !avslutad) await ladda(nyId, svar.rapporter);
    } catch (e) {
      jobbFel = e instanceof Error ? e.message : String(e);
      if (!avslutad) ritaSkapa();
    }
  };
  // Uppföljningen tål tillfälliga fel och har en tidsgräns (W15, samma regler som beräkningarna i vantan.ts).
  let vakt: Vakt = nyVakt(Date.now());
  let foljer = false;
  const RAPPORT_STILLA_GRANS_MS = 10 * 60_000;
  const folj = async (): Promise<void> => {
    if (!jobb || avslutad || foljer || Date.now() < vakt.nastaForsokMs) return;
    foljer = true;
    try {
      jobb = await hamtaRapportJobb(jobb.status_url);
    } catch (e) {
      const { vakt: ny, beslut } = efterFel(vakt, e, Date.now(), { basMs: 1500 });
      vakt = ny;
      if (beslut.slag === "forsok_igen") {
        jobbFel = beslut.text;
      } else {
        stoppaTimer();
        jobbFel = `${beslut.text.replace("Beräkningen", "Rapporten")} Ladda om sidan om en stund för att se om den blev klar.`;
        jobb = null;
      }
      ritaSkapa();
      return;
    } finally {
      foljer = false;
    }
    jobbFel = null;
    vakt = efterSvar(vakt, `${jobb.status}|${jobb.steg_nr}|${jobb.steg ?? ""}|${jobb.text}`, Date.now());
    if (arPagaende(jobb) && harStannat(vakt, Date.now(), RAPPORT_STILLA_GRANS_MS)) {
      stoppaTimer();
      jobbFel = `Rapporten har inte kommit vidare på ${formatera(RAPPORT_STILLA_GRANS_MS / 60_000, 0)} min och kan ha fastnat på servern. Ladda om sidan senare för att se om den blev klar, eller skapa den igen.`;
      jobb = null;
      ritaSkapa();
      return;
    }
    if (!arPagaende(jobb)) {
      stoppaTimer();
      if (jobb.rapport_id) await efterJobb();
      else ritaSkapa();
      return;
    }
    ritaSkapa();
  };
  const startaJobb = async (): Promise<void> => {
    jobbFel = null;
    const tillatTroskel =
      valtAmne === "skyfall" || (valtAmne === "samlad" && samladValdaAmnen.includes("skyfall"));
    const valRes = byggRapportValForSkapa(
      aktivtAmne(),
      underlagNu(),
      luftForm,
      tillatTroskel ? troskelRapportVarde(t.troskel) : null,
      valtAmne === "samlad" ? samladValdaAmnen : undefined,
    );
    if (!valRes.ok) {
      jobbFel = valRes.fel;
      ritaSkapa();
      return;
    }
    try {
      jobb = await startaRapportJobb(
        projekt,
        valtAmne,
        { syfte: t.bestallning.syfte, skede: t.bestallning.skede, mottagare_roll: t.bestallning.mottagare },
        aiVald && ai?.tillganglig ? { ...valRes.val, ai_resonemang: true } : valRes.val,
      );
    } catch (e) {
      jobbFel = e instanceof Error ? e.message : String(e);
      jobb = null;
      ritaSkapa();
      return;
    }
    ritaSkapa();
    stoppaTimer();
    vakt = nyVakt(Date.now());
    timer = window.setInterval(() => void folj(), 1500);
  };
  rot.addEventListener(
    "click",
    (h) => {
      const m = (h.target as Element).closest<HTMLElement>("[data-rp-amne],[data-rp-skede],[data-rp-luft-lage],#rp-skapa-knapp");
      if (!m) return;
      if (m.dataset.rpAmne) {
        valtAmne = m.dataset.rpAmne;
        jobbFel = null;
      } else if (m.dataset.rpLuftLage) {
        luftForm.anvandNySerie = m.dataset.rpLuftLage === "ny";
        jobbFel = null;
      } else if (m.dataset.rpSkede) {
        t.bestallning.skede = m.dataset.rpSkede as "skiss" | "planunderlag";
        sparaTillstand(t);
      } else if (m.id === "rp-skapa-knapp") {
        void startaJobb();
        return;
      }
      ritaSkapa();
    },
    { signal: ac.signal },
  );
  rot.addEventListener(
    "change",
    (h) => {
      const m = h.target as HTMLInputElement | HTMLSelectElement;
      if (m.id === "rp-mottagare") {
        t.bestallning.mottagare = m.value;
        sparaTillstand(t);
      } else if (m.id === "rp-ai") {
        aiVald = (m as HTMLInputElement).checked;
      } else if (m.id === "rp-skyfall-troskel") {
        t.troskel = { ...t.troskel, taMedIRapport: (m as HTMLInputElement).checked };
        sparaTillstand(t);
        ritaSkapa();
      } else if (m.dataset.rpSamladAmne) {
        const aId = m.dataset.rpSamladAmne;
        const next = new Set(samladValdaAmnen);
        if ((m as HTMLInputElement).checked) next.add(aId);
        else next.delete(aId);
        samladValdaAmnen = SAMLAD_AMNEN_ORDNING.filter((x) => next.has(x));
        ritaSkapa();
      } else if (m.dataset.rpFraga) {
        t.valda ??= new Set();
        if ((m as HTMLInputElement).checked) t.valda.add(m.dataset.rpFraga);
        else t.valda.delete(m.dataset.rpFraga);
        sparaTillstand(t);
        ritaSkapa();
      } else if (m.dataset.rpLuftFil) {
        const filFalt = m as HTMLInputElement;
        const fil = filFalt.files?.[0];
        const roll = m.dataset.rpLuftFil;
        filFalt.value = "";
        if (!fil) return;
        if (fil.size > MAX_LUFT_CSV_BYTES) {
          jobbFel = "CSV-filen är för stor (högst 5 MB).";
          ritaSkapa();
          return;
        }
        void fil.text().then(
          (txt) => {
            if (avslutad) return;
            if (roll === "fore") luftForm.serie_fore_csv = txt;
            else luftForm.serie_efter_csv = txt;
            jobbFel = null;
            ritaSkapa();
          },
          () => {
            if (avslutad) return;
            jobbFel = "CSV-filen kunde inte läsas.";
            ritaSkapa();
          },
        );
      }
    },
    { signal: ac.signal },
  );
  rot.addEventListener(
    "input",
    (h) => {
      const m = h.target as HTMLTextAreaElement | HTMLInputElement;
      if (m.id === "rp-syfte") {
        t.bestallning.syfte = m.value;
        sparaTillstand(t);
      } else if (m.dataset.rpLuftFalt) {
        const falt = m.dataset.rpLuftFalt;
        if (falt === "serie_fore_csv") luftForm.serie_fore_csv = m.value;
        else if (falt === "serie_efter_csv") luftForm.serie_efter_csv = m.value;
        else if (falt === "bakgrund_text") luftForm.bakgrund_text = m.value;
        jobbFel = null;
        uppdateraLuftKnappOchFel();
      }
    },
    { signal: ac.signal },
  );

  const klar = (async () => {
    // Frågorna ur huvudkatalogen; utan katalog skickas inga och rapporten tar alla frågor för ämnet.
    void hamtaFragelista()
      .then((l) => {
        katalog = l.kalla === "katalog" ? l.fragor : null;
        if (!avslutad) ritaSkapa();
      })
      .catch(() => undefined);
    let lista: RapportRad[];
    try {
      const svar = await lasJson<{
        rapporter: RapportRad[];
        amnen?: RapportAmne[];
        samlad?: RapportAmne;
        korbara_amnen?: string[];
        buller_sparrad?: BullerSparr;
        ai?: RapportAiMojlighet;
      }>(bas);
      lista = svar.rapporter;
      lasAmneLista(svar);
      valtAmne = amnen.find((a) => a.kan_skapas)?.id ?? amnen[0]?.id ?? "skyfall";
    } catch (e) {
      if (!avslutad) ritaTom(felBeskedHtml(sidFel(e, "Rapporterna", kontoLage(), `/#/p/${encodeURIComponent(projekt)}/rapport`), esc), true, true);
      return;
    }
    if (avslutad) return;
    const forsta = lista[0];
    if (!forsta) {
      ritaTom("Det finns ingen rapport för projektet än. Skapa en här: välj ämne nedan och tryck Skapa rapport. (Du kan också låta en AI-assistent skapa den via MCP, se Nycklar.)");
      return;
    }
    await ladda(forsta.rapport_id, lista);
  })();

  return {
    klar,
    avsluta: () => {
      avslutad = true;
      stoppaTimer();
      ac.abort();
    },
  };
}
