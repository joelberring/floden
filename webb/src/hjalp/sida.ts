/*
 * Hjälp (#/hjalp): hur Floden används, hur det fungerar tekniskt och begränsningarna just nu.
 * Innehållet kommer ur data.generated.ts, som genereras ur data/hjalp/*.toml (och metodregistret för
 * metodstatus), så att sidan, docs/HJALP.md och MCP-verktyget `hjalp` inte kan glida isär.
 *
 * Adresser: `#/hjalp` (hela hjälpen), `#/hjalp/<avsnitt>` (hoppar till ett avsnitt) och
 * `#/hjalp?steg=<steg>` (från Hjälp i sidhuvudet: avsnitten för steget man stod i står först).
 * Sökfältet filtrerar avsnitten i webbläsaren; inget skickas till servern.
 */
import { esc } from "../sidor.ts";
import { formatera } from "../tal.ts";
import { HJALP } from "./data.generated.ts";
import type { HjalpAvsnitt, HjalpData, HjalpDel, HjalpLank } from "./typer.ts";

/** Brödtext ur datafilen: HTML-säker, med `kod` mellan bakåtcitattecken som <code>. */
export function txt(text: string): string {
  return esc(text).replace(/`([^`]+)`/g, "<code>$1</code>");
}

function kallaHtml(l: HjalpLank): string {
  return l.href
    ? `<a href="${esc(l.href)}" target="_blank" rel="noopener noreferrer"><code>${esc(l.text)}</code></a>`
    : `<code>${esc(l.text)}</code>`;
}

/** Ämnets färgklass (samma ämnesfärger som flikarna; skyfall heter vatten i tokens). */
function amneKlass(amne: string): string {
  return amne === "skyfall" ? "vatten" : amne;
}

export function avsnittAdress(id: string): string {
  return `#/hjalp/${encodeURIComponent(id)}`;
}

/** Texten som sökfältet matchar mot, i gemener. */
export function sokText(a: HjalpAvsnitt): string {
  return [a.rubrik, ...a.text, ...a.punkter, ...a.tips, ...a.fragor.flatMap((q) => [q.f, q.s])].join(" ").toLowerCase();
}

/** Matchar alla ord i frågan (skiftlägesokänsligt) någonstans i avsnittet? */
export function matchar(a: HjalpAvsnitt, fraga: string): boolean {
  const ord = fraga.toLowerCase().split(/\s+/).filter((o) => o.length > 0);
  if (!ord.length) return true;
  const t = sokText(a);
  return ord.every((o) => t.includes(o));
}

export function avsnittForSteg(data: HjalpData, steg: string): { del: HjalpDel; avsnitt: HjalpAvsnitt }[] {
  return data.delar.flatMap((d) => d.avsnitt.filter((a) => a.steg.includes(steg)).map((a) => ({ del: d, avsnitt: a })));
}

function etiketter(a: HjalpAvsnitt, data: HjalpData): string {
  const steg = a.steg.map((s) => `<span class="hjalp-etikett">${esc(data.steg[s] ?? s)}</span>`);
  const amnen = a.amne.map(
    (x) => `<span class="hjalp-etikett hjalp-amne" data-amne="${esc(amneKlass(x))}">${esc(data.amnen[x] ?? x)}</span>`,
  );
  const alla = [...steg, ...amnen];
  return alla.length ? `<p class="hjalp-etiketter">${alla.join("")}</p>` : "";
}

export function avsnittHtml(a: HjalpAvsnitt, data: HjalpData = HJALP): string {
  const stycken = a.text.map((s) => `<p class="hjalp-text">${txt(s)}</p>`).join("");
  const punkter = a.punkter.length
    ? `<ul class="hjalp-lista">${a.punkter.map((p) => `<li>${txt(p)}</li>`).join("")}</ul>`
    : "";
  const tips = a.tips.length
    ? `<aside class="hjalp-tips" aria-label="Tips"><p class="hjalp-tips-rubrik">Tips</p><ul class="hjalp-lista">${a.tips
        .map((t) => `<li>${txt(t)}</li>`)
        .join("")}</ul></aside>`
    : "";
  const fragor = a.fragor
    .map((q) => `<details class="hjalp-fraga"><summary>${txt(q.f)}</summary><p class="hjalp-text">${txt(q.s)}</p></details>`)
    .join("");
  const kallor = a.kallor.length
    ? `<p class="hjalp-kallor">Bygger på ${a.kallor.map(kallaHtml).join(", ")}</p>`
    : "";
  return `
    <article class="hjalp-avsnitt" id="hjalp-${esc(a.id)}" data-avsnitt="${esc(a.id)}" data-sok="${esc(sokText(a))}">
      <h3 class="hjalp-h3"><a class="hjalp-ankare" href="${avsnittAdress(a.id)}">${esc(a.rubrik)}</a></h3>
      ${etiketter(a, data)}
      ${stycken}${punkter}${tips}${fragor}${kallor}
    </article>`;
}

function metodstatusHtml(data: HjalpData): string {
  const m = data.metodAntal;
  return `<p class="hjalp-status"><strong>Metodstatus:</strong> ${esc(formatera(m.skiss, 0))} av ${esc(formatera(m.alla, 0))} metoder är skisser och ${esc(formatera(m.rapport, 0))} är klassade som rapportmetod. Klassningen görs av en människa i <code>data/mcp/metodstatus.toml</code>.</p>`;
}

export function delHtml(d: HjalpDel, data: HjalpData = HJALP): string {
  return `
    <section class="hjalp-del" id="hjalp-del-${esc(d.id)}" data-del="${esc(d.id)}" aria-labelledby="hjalp-rubrik-${esc(d.id)}">
      <h2 class="hjalp-h2" id="hjalp-rubrik-${esc(d.id)}">${esc(d.rubrik)}</h2>
      <p class="hjalp-ingress">${txt(d.ingress)} <span class="hjalp-dampad">Avstämd mot koden ${esc(d.uppdaterad)}.</span></p>
      ${d.id === "begransningar" ? metodstatusHtml(data) : ""}
      ${d.avsnitt.map((a) => avsnittHtml(a, data)).join("")}
    </section>`;
}

function innehallHtml(data: HjalpData): string {
  return data.delar
    .map(
      (d) => `
      <div class="hjalp-toc-del">
        <a class="hjalp-toc-delrubrik" href="${avsnittAdress(d.avsnitt[0]?.id ?? "")}" data-hopp="hjalp-del-${esc(d.id)}">${esc(d.rubrik)}</a>
        <ul>${d.avsnitt
          .map((a) => `<li data-toc="${esc(a.id)}"><a href="${avsnittAdress(a.id)}" data-hopp="hjalp-${esc(a.id)}">${esc(a.rubrik)}</a></li>`)
          .join("")}</ul>
      </div>`,
    )
    .join("");
}

function forStegetHtml(data: HjalpData, steg: string | null): string {
  if (!steg || !data.steg[steg]) return "";
  const poster = avsnittForSteg(data, steg);
  if (!poster.length) return "";
  return `
    <aside class="hjalp-forsteg" aria-labelledby="hjalp-forsteg-rubrik">
      <p class="hjalp-tips-rubrik" id="hjalp-forsteg-rubrik">För steget ${esc(data.steg[steg])}</p>
      <ul class="hjalp-lista">${poster
        .map(
          (p) =>
            `<li><a href="${avsnittAdress(p.avsnitt.id)}" data-hopp="hjalp-${esc(p.avsnitt.id)}">${esc(p.avsnitt.rubrik)}</a> <span class="hjalp-dampad">${esc(p.del.rubrik)}</span></li>`,
        )
        .join("")}</ul>
    </aside>`;
}

/** Hela sidan. `steg` kommer från `?steg=` när man går till hjälpen från ett steg i flödet. */
export function hjalpHtml(data: HjalpData = HJALP, steg: string | null = null): string {
  return `
    <div class="hjalp-sida">
      <nav class="hjalp-toc" aria-label="Hjälpens innehåll">
        <p class="hjalp-toc-rubrik">Innehåll</p>
        ${innehallHtml(data)}
      </nav>
      <div class="hjalp-innehall">
        <h1 class="flode-h">Hjälp</h1>
        <p class="hjalp-ingress">Hur du använder Floden, hur det fungerar och vad som inte går än. Samma text finns i <a href="${esc(data.kodbas)}" target="_blank" rel="noopener noreferrer"><code>docs/HJALP.md</code></a> och för AI-klienter i MCP-verktyget <code>hjalp</code>. Senast avstämd ${esc(data.uppdaterad)}.</p>
        <div class="hjalp-sok">
          <label for="hjalp-sokfalt">Sök i hjälpen</label>
          <input id="hjalp-sokfalt" type="search" autocomplete="off" placeholder="t.ex. tröskel, token, rapport">
          <p class="hjalp-dampad" id="hjalp-sokresultat" aria-live="polite"></p>
        </div>
        ${forStegetHtml(data, steg)}
        ${data.delar.map((d) => delHtml(d, data)).join("")}
      </div>
    </div>`;
}

/** Filtrerar avsnitten efter sökfältet; döljer tomma delar. Ger antalet träffar. */
export function filtreraSida(rot: ParentNode, fraga: string): number {
  const ord = fraga.toLowerCase().split(/\s+/).filter((o) => o.length > 0);
  let traffar = 0;
  rot.querySelectorAll<HTMLElement>(".hjalp-del").forEach((del) => {
    let iDelen = 0;
    del.querySelectorAll<HTMLElement>(".hjalp-avsnitt").forEach((a) => {
      const t = a.dataset.sok ?? "";
      const syns = ord.every((o) => t.includes(o));
      a.hidden = !syns;
      if (syns) iDelen += 1;
      const toc = rot.querySelector<HTMLElement>(`[data-toc="${a.dataset.avsnitt ?? ""}"]`);
      if (toc) toc.hidden = !syns;
    });
    del.hidden = iDelen === 0;
    traffar += iDelen;
  });
  const forsteg = rot.querySelector<HTMLElement>(".hjalp-forsteg");
  if (forsteg) forsteg.hidden = ord.length > 0;
  return traffar;
}

/** Kopplar hopp inom sidan, sökfältet, och hoppar till avsnittet i adressen (`#/hjalp/<id>`). */
export function kopplaHjalp(rot: HTMLElement, avsnitt: string | null): void {
  rot.querySelectorAll<HTMLAnchorElement>("a[data-hopp]").forEach((a) =>
    a.addEventListener("click", (h) => {
      const mal = document.getElementById(a.dataset.hopp ?? "");
      if (!mal) return;
      h.preventDefault();
      // Adressen följer avsnittet så att länken går att kopiera, utan att sidan ritas om.
      history.replaceState(null, "", a.getAttribute("href") ?? "#/hjalp");
      mal.scrollIntoView({ block: "start" });
    }),
  );
  const falt = rot.querySelector<HTMLInputElement>("#hjalp-sokfalt");
  const svar = rot.querySelector<HTMLElement>("#hjalp-sokresultat");
  falt?.addEventListener("input", () => {
    const n = filtreraSida(rot, falt.value);
    if (svar) svar.textContent = falt.value.trim() ? (n ? `${formatera(n, 0)} avsnitt` : "Inga avsnitt matchar.") : "";
  });
  if (avsnitt) {
    window.requestAnimationFrame(() => document.getElementById(`hjalp-${avsnitt}`)?.scrollIntoView({ block: "start" }));
  }
}
