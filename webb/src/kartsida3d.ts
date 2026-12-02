/*
 * 3D-vyn i Resultat (steg 4): ett lager (egen vy) i samma lagerlista som kartan. Den här filen är liten och
 * laddas med flödet; själva 3D-koden och Three.js hämtas först när användaren öppnar 3D.
 *
 * Här kopplas stegets tillstånd (valt resultat, läge, lager i panelen, ritat förslag) till
 * 3D-scenen, och kameran synkas med kartan vid växling. Inget här räknar ett värde: scenen visar
 * serverns buffertar, och värden på marken läses av servern som i 2D.
 */
import type { LagerPost, ResultatSvar } from "./fragor-typer";
import { LAGEN, type Lage } from "./kartforklaring";
import type { ProjektInfo } from "./karta/kartapi";
import type { EgenVy, LagerDef, LagerLista } from "./karta/lager";
import type { PlanDok } from "./karta/plandok";
import { formatera } from "./tal";
import { avstandFranMpp, mppFranKamera, SYNFALT_GRADER } from "./vy3d/koord";
import { valjSidor, type Lage as Lage3, type LagerUrval } from "./vy3d/lagerval";
import { BRE_VSC_TECKENFORKLARING, VSC_TECKENFORKLARING } from "./vy3d/farger";
import { BULLER_PALETT, byggBuller3dUnderlag, synkaBuller3dLagerLage, type BullerMatt } from "./vy3d/buller";
import type { Hover, Stil, Tillstand, Vy3d, Hamtare, Vy3dInfo } from "./vy3d/index";
import { planHus, planInnehall, planMark, planMurar } from "./vy3d/planinnehall.ts";
import type { ProjektVy } from "./types";

export { planHus, planInnehall, planMark, planMurar };

export const VY3D_ID = "vy:3d";

export interface Kontext3d {
  projekt: string;
  lager: LagerLista;
  info: ProjektInfo;
  dok: PlanDok;
  vy(): ProjektVy | null;
  resultat(): ResultatSvar | undefined;
  lage(): Lage;
  svep(): number;
  /** Takform per nytt hus (id -> K9-takform), bara avvikelser från förvalet (brutet tak). Utan: alla hus brutet tak. */
  takform?(): ReadonlyMap<string, string>;
  /** Visar resultatet av ett ritat förslag (då ritas förslaget inte om en gång till som överlägg). */
  arRitatResultat(): boolean;
  /** Kartans mitt (SWEREF), meter per pixel och ytans höjd i pixlar. */
  kartvy(): { e: number; n: number; mpp: number; hojdPx: number };
  /** Sätter kartans mitt och skala (när man går tillbaka till 2D). */
  settKartvy(e: number, n: number, mpp: number): void;
  /** Markens värden på en punkt (som när pekaren är över kartan); null när pekaren lämnar vyn. */
  avlasning(e: number | null, n: number | null): void;
  /** Text under vyn (fasadpunkt eller byggnad). */
  text(text: string | null): void;
  fel(text: string): void;
  /** Aktiv domän i Steg 2 (t.ex. `"buller"`). */
  amne?(): string;
  /** Buller-fasadpunkter per våning i EPSG:3011 + RH 2000 (skiss). */
  bullerFasad?(): {
    aktiv: { fasad: unknown; tystSida?: unknown; nyckel: string } | null;
    fore?: { fasad: unknown; tystSida?: unknown; nyckel: string } | null;
  } | null;
}

const lagerPost = (r: ResultatSvar | undefined, id: string | null): LagerPost | null => (id && r ? (r.lager.find((l) => l.id === id) ?? null) : null);

/** Lagren som är 3D-bara. Fasadlagret är tillgängligt först när körningen har fasadresultat. */
export function registrera3dLager(
  lager: LagerLista,
  fasad: { finns: boolean; skal: string },
  luft: string,
  buller: string | { finns: boolean; skal: string },
  amne?: string,
): void {
  // Panelen ritas om vid varje registrering: registrera bara när något ändrats, annars blir det en loop.
  const tand = (id: string, namn: string, hjalp: string, extra: Partial<LagerDef> = {}): void => {
    const g = lager.hamta(id);
    if (g && g.hjalp === hjalp && g.ejTillgangligt === extra.ejTillgangligt) return;
    lager.registrera({ id, grupp: "resultat", namn, synlig: true, opacitet: 1, hjalp, visning: "3d", ...extra });
  };
  if (!lager.hamta("3d:terrang")) lager.registrera({ id: "3d:terrang", grupp: "geometri", namn: "Terräng", synlig: true, opacitet: 1, hjalp: "Marken som höjdfält, rutvis och med olika detaljnivå efter avstånd.", visning: "3d" });
  tand("3d:fasad", "Dagsljus på fasaderna (VSC)", "Färgade punkter på fasaderna, en per våning (K11-fasadpunkter).", fasad.finns ? { opacitet: 1 } : { ejTillgangligt: fasad.skal, synlig: false });
  tand("3d:luft", "Luft: halter och vind", luft, { ejTillgangligt: luft, synlig: false });
  const bullerObj = typeof buller === "string" ? { finns: false, skal: buller } : buller;
  const forraEjTillgangligt = Boolean(lager.hamta("3d:buller")?.ejTillgangligt);
  const bullerTillaten = amne === undefined || amne === "buller";
  tand(
    "3d:buller",
    "Buller på fasaderna",
    bullerObj.finns
      ? "Färgade punkter på fasaderna per våning (L_Aeq / L_AFmax, skiss — ej Nord2000-konform)."
      : bullerObj.skal,
    bullerObj.finns
      ? { opacitet: 1, synlig: bullerTillaten }
      : { ejTillgangligt: bullerObj.skal, synlig: false },
  );
  if (bullerObj.finns && forraEjTillgangligt && bullerTillaten) {
    lager.sattSynlig("3d:buller", true);
  }
}

function stilFran(lager: LagerLista, id: string): { synlig: boolean; opacitet: number } {
  const l = lager.hamta(id);
  return { synlig: Boolean(l?.synlig && !l.ejTillgangligt), opacitet: l?.opacitet ?? 1 };
}

/** 3D-vyn som egen vy i lagerpanelen. */
export function skapa3dVy(ktx: Kontext3d): EgenVy {
  return {
    id: "3d",
    namn: "3D-vy",
    knapp: { av: "Visa 3D", pa: "Visa kartan" },
    montera: (yta) => montera(ktx, yta),
  };
}

function montera(ktx: Kontext3d, yta: HTMLElement): { avmontera(): void; uppdatera(): void; uppdateraPlan(): void } {
  let vy: Vy3d | null = null;
  let hamtare: Hamtare | null = null;
  let info: Vy3dInfo | null = null;
  let avmonterad = false;
  let fasadAnalys: string | null = null;
  let tid = 0;
  let startHojd = 600;
  let bullerMatt: BullerMatt = "laeq";
  let bullerVaning: number | null = null;
  let bullerVarAktiv = false;
  let fasadVaning: number | null = null;
  let fasadVscLage: "kontinuerlig" | "bre" = "kontinuerlig";
  let senasteKorning: string | null = null;
  let senasteTillstand: Tillstand | null = null;
  yta.innerHTML = `<div class="vy3d-laddar dampad" role="status">Laddar 3D-vyn …</div>`;

  const bygg = async (): Promise<Tillstand> => {
    const v = ktx.vy();
    const nyKorning = v?.korning_id ?? null;
    if (nyKorning !== senasteKorning) {
      senasteKorning = nyKorning;
      fasadVaning = null;
      bullerVaning = null;
    }
    const r = ktx.resultat();
    const urval: LagerUrval = { fore: lagerPost(r, v?.fore_lager ?? null), efter: lagerPost(r, v?.efter_lager ?? null), skillnad: lagerPost(r, v?.skillnad_lager ?? null) };
    let fasadScen: string[] = [];
    let kor = null;
    if (v && hamtare) {
      try {
        kor = await hamtare.korning(v.korning_id);
      } catch {
        kor = null;
      }
    }
    fasadAnalys = kor ? (Object.keys(kor.fasad)[0] ?? null) : null;
    if (kor && fasadAnalys) fasadScen = kor.fasad[fasadAnalys] ?? [];
    const bullerKalla = ktx.bullerFasad?.() ?? null;
    const bullerFasad = bullerKalla?.aktiv
      ? byggBuller3dUnderlag(
          bullerKalla.aktiv.fasad as Parameters<typeof byggBuller3dUnderlag>[0],
          bullerKalla.aktiv.tystSida as Parameters<typeof byggBuller3dUnderlag>[1],
          bullerKalla.aktiv.nyckel,
        )
      : null;
    const bullerFasadFore = bullerKalla?.fore
      ? byggBuller3dUnderlag(
          bullerKalla.fore.fasad as Parameters<typeof byggBuller3dUnderlag>[0],
          bullerKalla.fore.tystSida as Parameters<typeof byggBuller3dUnderlag>[1],
          bullerKalla.fore.nyckel,
        )
      : null;
    if (bullerFasad && bullerVaning !== null && !bullerFasad.vaningar.includes(bullerVaning)) {
      bullerVaning = null;
    }
    const harBullerPunkter = Boolean(bullerFasad && bullerFasad.punkter.length > 0);
    const amne = ktx.amne?.();
    registrera3dLager(
      ktx.lager,
      {
        finns: fasadScen.length > 0,
        skal: v ? "Den här beräkningen har inga fasadresultat. Dagsljus på fasader (VSC) finns i vyerna för dagsljus." : "Välj ett resultat för att se fasadresultat.",
      },
      luftText(kor?.doman ?? {}),
      {
        finns: harBullerPunkter,
        skal: "Kör en bullerskiss under fliken Buller i Steg 2 för att se buller per våning på fasaderna i 3D.",
      },
      amne,
    );
    bullerVarAktiv = synkaBuller3dLagerLage(ktx.lager, {
      amne,
      harBullerPunkter,
      harFasad: fasadScen.length > 0,
      bullerVarAktiv,
    });
    const stil: Stil = {
      terrang: stilFran(ktx.lager, "3d:terrang"),
      byggnader: stilFran(ktx.lager, "geo:byggnader"),
      resultat: resultatStil(ktx.lager),
      fasad: stilFran(ktx.lager, "3d:fasad"),
      buller: stilFran(ktx.lager, "3d:buller"),
      plan: stilFran(ktx.lager, "plan:aktuellt"),
    };
    return {
      korning: v?.korning_id ?? null,
      uppdelning: valjSidor(ktx.lage() as Lage3, urval, fasadScen),
      stil,
      svep: ktx.svep(),
      plan: planHus(ktx),
      planMark: planMark(ktx),
      planMurar: planMurar(ktx),
      fasadAnalys,
      fasadVaning:
        vy && vy.fasadVaningar().length > 0 && fasadVaning !== null && !vy.fasadVaningar().includes(fasadVaning)
          ? null
          : fasadVaning,
      fasadVscLage,
      vattenTroskel: 0.02,
      bullerFasad,
      bullerFasadFore,
      bullerMatt,
      bullerVaning,
    };
  };

  const uppdatera = async (): Promise<void> => {
    if (!vy) return;
    const nr = ++tid;
    const t = await bygg();
    if (nr !== tid || avmonterad || !vy) return;
    senasteTillstand = t;
    vy.satt(t);
    visaKontroller(yta, ktx, t, vy);
  };

  void (async () => {
    try {
      const modul = await import("./vy3d/index");
      const k = ktx.kartvy();
      startHojd = k.hojdPx;
      const { hamtare: h, info: i, skapa } = await modul.skapaVy3d(yta, ktx.projekt);
      if (avmonterad) return;
      hamtare = h;
      info = i;
      yta.querySelector(".vy3d-laddar")?.remove();
      vy = skapa({ e: k.e, n: k.n, mpp: k.mpp, hojdPx: k.hojdPx });
      vy.onFel = (text) => ktx.fel(text);
      vy.onFasadRedo = () => {
        if (avmonterad || !senasteTillstand || !vy) return;
        const tillgangliga = vy.fasadVaningar();
        if (
          fasadVaning !== null &&
          tillgangliga.length > 0 &&
          !tillgangliga.includes(fasadVaning)
        ) {
          fasadVaning = null;
          senasteTillstand = { ...senasteTillstand, fasadVaning: null };
          vy.satt(senasteTillstand);
        }
        visaKontroller(yta, ktx, senasteTillstand, vy);
      };
      // Mäthandtag för tools/webb_skarmbild.py --3d (bildfrekvens, rutstatus); används inte av sidan.
      (window as unknown as { __floden3d?: unknown }).__floden3d = vy;
      vy.onHover = (hov: Hover) => {
        if (hov === null) {
          ktx.avlasning(null, null);
          ktx.text(null);
        } else if (hov.slag === "mark") {
          ktx.text(null);
          ktx.avlasning(hov.e, hov.n);
        } else {
          ktx.avlasning(null, null);
          ktx.text(hov.text);
        }
      };
      monteraKnappar(
        yta,
        ktx,
        () => vy,
        () => info,
        {
          onBullerMatt: (m) => {
            bullerMatt = m;
            void uppdatera();
          },
          onBullerVaning: (v) => {
            bullerVaning = v;
            void uppdatera();
          },
          onFasadSkala: (s) => {
            fasadVscLage = s;
            void uppdatera();
          },
          onFasadVaning: (v) => {
            fasadVaning = v;
            void uppdatera();
          },
        },
      );
      await uppdatera();
      // Snett från början så att höjder syns; synken till kartan är exakt i startögonblicket.
      window.setTimeout(() => {
        if (vy && !avmonterad) lutaTill(vy, 52, 650);
      }, 350);
    } catch (e) {
      yta.innerHTML = `<p class="fel-text" role="alert">3D-vyn kunde inte startas: ${esc(e instanceof Error ? e.message : String(e))}. Kartan fungerar som vanligt.</p>`;
      ktx.fel(e instanceof Error ? e.message : String(e));
    }
  })();

  return {
    avmontera: () => {
      avmonterad = true;
      if (vy) {
        // Samma ruta i kartan som i 3D: måltavlan och avståndet ger kartans mitt och skala.
        const k = vy.hamtaKamera();
        ktx.settKartvy(k.mal.e, k.mal.n, mppFranKamera(k, yta.clientHeight || startHojd, SYNFALT_GRADER));
        vy.avmontera();
      }
      vy = null;
      yta.innerHTML = "";
    },
    uppdatera: () => void uppdatera(),
    // Bara det ritade förslaget byts (live medan man ritar); terräng och byggnader byggs inte om.
    uppdateraPlan: () => vy?.settPlan(planInnehall(ktx)),
  };
}

function luftText(doman: Record<string, string[]>): string {
  if (doman.luft) return "Luftresultatet visas som ett vanligt resultatlager (färg på marken). Vindfält i 3D finns inte i resultatet.";
  return "Luft är inte förkörd i demon: en beräkning tar mer än tio minuter. När ett luftresultat finns visas halter och vindkomfort här som en färgad yta på gånghöjd. Resultatet har en höjd, inget vindfält.";
}

function resultatStil(lager: LagerLista): { synlig: boolean; opacitet: number } {
  const tand = lager.iGrupp("resultat").filter((l) => l.id.startsWith("res:") && l.synlig);
  const forsta = tand[0];
  return { synlig: tand.length > 0, opacitet: forsta?.opacitet ?? 0.85 };
}

function esc(s: string): string {
  return s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c] as string);
}

/** Lutar kameran mjukt från nuvarande lutning till `mal` grader (synken är exakt i starten, sedan lutas den). */
function lutaTill(vy: Vy3d, mal: number, ms: number): void {
  const start = vy.hamtaKamera();
  const t0 = performance.now();
  const steg = (): void => {
    const f = Math.min(1, (performance.now() - t0) / ms);
    const e = f * f * (3 - 2 * f);
    vy.settKamera({ ...vy.hamtaKamera(), lutning: start.lutning + (mal - start.lutning) * e });
    if (f < 1) requestAnimationFrame(steg);
  };
  requestAnimationFrame(steg);
}

function fyllUtbredning(vy: Vy3d, info: Vy3dInfo, ktx: Kontext3d): void {
  const u = info.utbredning;
  const mitt = { e: (u.x_min + u.x_max) / 2, n: (u.y_min + u.y_max) / 2, z: vy.markHojd((u.x_min + u.x_max) / 2, (u.y_min + u.y_max) / 2) };
  const bredd = Math.max(u.x_max - u.x_min, u.y_max - u.y_min);
  const hojdPx = Math.max(200, ktx.kartvy().hojdPx);
  vy.settKamera({ mal: mitt, avstand: avstandFranMpp((bredd * 1.15) / hojdPx, hojdPx, SYNFALT_GRADER), azimut: vy.hamtaKamera().azimut, lutning: 52 });
}

/** Knappar för kameran, i vyns hörn: bara kamerarörelser, inga värden. */
function monteraKnappar(
  yta: HTMLElement,
  ktx: Kontext3d,
  vy: () => Vy3d | null,
  info: () => Vy3dInfo | null,
  bullerCb?: {
    onBullerMatt: (m: BullerMatt) => void;
    onBullerVaning: (v: number | null) => void;
    onFasadSkala?: (s: "kontinuerlig" | "bre") => void;
    onFasadVaning?: (v: number | null) => void;
  },
): void {
  const rad = document.createElement("div");
  rad.className = "vy3d-knappar";
  rad.innerHTML = `
    <button type="button" class="knapp knapp-liten" data-kam="upp">Rakt uppifrån</button>
    <button type="button" class="knapp knapp-liten" data-kam="snett">Snett</button>
    <button type="button" class="knapp knapp-liten" data-kam="norr">Norr uppåt</button>
    <button type="button" class="knapp knapp-liten" data-kam="hel">Hela kvarteret</button>`;
  rad.addEventListener("click", (h) => {
    const v = vy();
    const i = info();
    const knapp = (h.target as HTMLElement).closest<HTMLElement>("[data-kam]");
    if (!v || !i || !knapp) return;
    const k = v.hamtaKamera();
    switch (knapp.dataset.kam) {
      case "upp":
        v.settKamera({ ...k, lutning: 0 });
        break;
      case "snett":
        v.settKamera({ ...k, lutning: 52 });
        break;
      case "norr":
        v.settKamera({ ...k, azimut: 0 });
        break;
      default:
        fyllUtbredning(v, i, ktx);
    }
  });
  yta.appendChild(rad);
  const hjalp = document.createElement("p");
  hjalp.className = "vy3d-hjalp dampad";
  hjalp.textContent = "Dra för att rotera, högerknapp för att flytta, rulla för att zooma.";
  yta.appendChild(hjalp);
  const delare = document.createElement("div");
  delare.className = "vy3d-delare";
  delare.hidden = true;
  yta.appendChild(delare);

  const bullerOverlay = document.createElement("div");
  bullerOverlay.className = "vy3d-buller-kontroller";
  bullerOverlay.hidden = true;
  const arHelskarm = yta.id === "ar-3d";
  bullerOverlay.setAttribute(
    "style",
    `position:absolute;right:12px;top:${arHelskarm ? "102px" : "8px"};z-index:5;display:none;flex-direction:column;gap:6px;padding:8px 10px;background:var(--f-yta,#ffffff);border:1px solid var(--f-linje-stark,#111111);color:var(--f-text,#111111);font-size:12px;max-width:248px;max-height:calc(100% - ${arHelskarm ? "160px" : "16px"});overflow-y:auto;`,
  );
  bullerOverlay.addEventListener("click", (h) => {
    const btn = (h.target as Element).closest<HTMLElement>("[data-vy3d-buller-matt]");
    if (!btn) return;
    const m = btn.dataset.vy3dBullerMatt;
    if (m === "laeq" || m === "lafmax") bullerCb?.onBullerMatt(m);
  });
  bullerOverlay.addEventListener("change", (h) => {
    const sel = (h.target as Element).closest<HTMLSelectElement>("[data-vy3d-buller-vaning]");
    if (!sel) return;
    const raw = sel.value.trim();
    const v = raw === "" ? null : Math.round(Number(raw));
    bullerCb?.onBullerVaning(v !== null && Number.isFinite(v) ? v : null);
  });
  yta.appendChild(bullerOverlay);

  const fasadOverlay = document.createElement("div");
  fasadOverlay.className = "vy3d-fasad-kontroller";
  fasadOverlay.hidden = true;
  fasadOverlay.setAttribute(
    "style",
    `position:absolute;right:12px;top:${arHelskarm ? "102px" : "8px"};z-index:5;display:none;flex-direction:column;gap:6px;padding:8px 10px;background:var(--f-yta,#ffffff);border:1px solid var(--f-linje-stark,#111111);color:var(--f-text,#111111);font-size:12px;max-width:248px;max-height:calc(100% - ${arHelskarm ? "160px" : "16px"});overflow-y:auto;`,
  );
  fasadOverlay.addEventListener("click", (h) => {
    const btn = (h.target as Element).closest<HTMLElement>("[data-vy3d-fasad-skala]");
    if (!btn) return;
    const s = btn.dataset.vy3dFasadSkala;
    if (s === "kontinuerlig" || s === "bre") bullerCb?.onFasadSkala?.(s);
  });
  fasadOverlay.addEventListener("change", (h) => {
    const sel = (h.target as Element).closest<HTMLSelectElement>("[data-vy3d-fasad-vaning]");
    if (!sel) return;
    const raw = sel.value.trim();
    const v = raw === "" ? null : Math.round(Number(raw));
    bullerCb?.onFasadVaning?.(v !== null && Number.isFinite(v) ? v : null);
  });
  yta.appendChild(fasadOverlay);
}

function visaKontroller(yta: HTMLElement, ktx: Kontext3d, t: Tillstand, vy?: Vy3d | null): void {
  const delare = yta.querySelector<HTMLElement>(".vy3d-delare");
  if (delare) {
    delare.hidden = t.uppdelning.delning === "ingen";
    delare.style.left = t.uppdelning.delning === "svep" ? `${t.svep * 100}%` : "50%";
  }
  const bullerOverlay = yta.querySelector<HTMLElement>(".vy3d-buller-kontroller");
  const bullerSynlig = Boolean(t.bullerFasad && t.bullerFasad.punkter.length > 0 && t.stil.buller?.synlig);
  if (bullerOverlay) {
    const underlag = t.bullerFasad;
    bullerOverlay.hidden = !bullerSynlig;
    bullerOverlay.style.display = bullerSynlig ? "flex" : "none";
    if (bullerSynlig && underlag) {
      const matt: BullerMatt = t.bullerMatt ?? "laeq";
      const vaning = t.bullerVaning ?? null;
      const valOptions = [
        `<option value=""${vaning === null ? " selected" : ""}>Alla våningar (${esc(formatera(underlag.punkter.length, 0))} pkt)</option>`,
        ...underlag.vaningar.map(
          (v) => `<option value="${v}"${vaning === v ? " selected" : ""}>Plan ${v}</option>`,
        ),
      ].join("");
      const lafmaxNot =
        matt === "lafmax" && !underlag.harLafmax
          ? `<span class="dampad" style="font-size:11px;">L<sub>AFmax</sub> saknas i denna körning (punkter visas grå).</span>`
          : "";
      const palettHtml = BULLER_PALETT.map(
        (k) =>
          `<span><i style="background:${esc(k.farg)};width:11px;height:10px;margin-right:5px;"></i>${esc(k.etikett)}</span>`,
      ).join("");
      bullerOverlay.innerHTML = `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
          <strong>Buller på fasader</strong>
          <span class="ar-skiss-badge" title="Ej Nord2000-konform — formell bullerrapport spärrad">SKISS</span>
        </div>
        <div class="flode-segment liten" role="group" aria-label="Bullermått i 3D">
          <button type="button" data-vy3d-buller-matt="laeq" aria-pressed="${matt === "laeq"}">L<sub>Aeq</sub></button>
          <button type="button" data-vy3d-buller-matt="lafmax" aria-pressed="${matt === "lafmax"}">L<sub>AFmax</sub></button>
        </div>
        ${lafmaxNot}
        <label style="display:flex;flex-direction:column;gap:3px;">
          <span>Våningsfilter</span>
          <select data-vy3d-buller-vaning aria-label="Våningsfilter för buller i 3D" style="min-height:28px;font:inherit;padding:2px 6px;border:1px solid var(--f-linje,#d9d9d9);background:var(--f-yta,#ffffff);color:var(--f-text,#111111);">
            ${valOptions}
          </select>
        </label>
        <div class="flode-klasser" aria-label="Teckenförklaring buller dB(A)" style="font-size:11px;gap:2px;border-top:1px solid var(--f-linje,#d9d9d9);padding-top:6px;">
          ${palettHtml}
          <span class="dampad" style="font-size:11px;margin-top:2px;">SKISS — ej Nord2000-konform (rapport spärrad)</span>
        </div>`;
    } else {
      bullerOverlay.innerHTML = "";
    }
  }
  const fasadOverlay = yta.querySelector<HTMLElement>(".vy3d-fasad-kontroller");
  if (fasadOverlay) {
    const visaFasad = Boolean(t.fasadAnalys && t.stil.fasad.synlig && !bullerSynlig);
    fasadOverlay.hidden = !visaFasad;
    fasadOverlay.style.display = visaFasad ? "flex" : "none";
    if (visaFasad) {
      const vscLage = t.fasadVscLage ?? "kontinuerlig";
      const vaning = t.fasadVaning ?? null;
      const vaningar = vy?.fasadVaningar() ?? [];
      const arSkillnad = Boolean(t.uppdelning.a?.fasad?.jamfor);
      const valOptions = [
        `<option value=""${vaning === null ? " selected" : ""}>Alla våningar</option>`,
        ...vaningar.map(
          (v) => `<option value="${v}"${vaning === v ? " selected" : ""}>Plan ${v}</option>`,
        ),
      ].join("");
      const skalaHtml =
        arSkillnad
          ? `<span class="dampad" style="font-size:11px;">Skillnadsläge: VSC efter minus före (procentenheter).</span>`
          : vscLage === "bre" && BRE_VSC_TECKENFORKLARING.typ === "klasser"
            ? [...BRE_VSC_TECKENFORKLARING.klasser]
                .reverse()
                .map(
                  (k) =>
                    `<span><i style="background:${esc(k.farg)};width:11px;height:10px;margin-right:5px;display:inline-block;"></i>${esc(k.etikett)}</span>`,
                )
                .join("")
            : VSC_TECKENFORKLARING.typ === "kontinuerlig"
              ? `<div class="skala-rad"><span class="mono">0 %</span><span class="skala-band" style="background:linear-gradient(to right,${VSC_TECKENFORKLARING.stopp.join(",")})"></span><span class="mono">40 %</span></div>`
              : "";
      fasadOverlay.innerHTML = `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
          <strong>Dagsljus på fasader</strong>
          <span class="ar-skiss-badge" title="Typrum DF är översiktlig sållning (Nivå 3A, skiss)">SKISS</span>
        </div>
        ${
          arSkillnad
            ? ""
            : `<div class="flode-segment liten" role="group" aria-label="Färgskala för VSC i 3D">
          <button type="button" data-vy3d-fasad-skala="kontinuerlig" aria-pressed="${vscLage === "kontinuerlig"}">Kontinuerlig</button>
          <button type="button" data-vy3d-fasad-skala="bre" aria-pressed="${vscLage === "bre"}">BRE-trösklar</button>
        </div>`
        }
        <label style="display:flex;flex-direction:column;gap:3px;">
          <span>Våningsfilter</span>
          <select data-vy3d-fasad-vaning aria-label="Våningsfilter för fasad-VSC i 3D" style="min-height:28px;font:inherit;padding:2px 6px;border:1px solid var(--f-linje,#d9d9d9);background:var(--f-yta,#ffffff);color:var(--f-text,#111111);">
            ${valOptions}
          </select>
        </label>
        <div class="flode-klasser" aria-label="Teckenförklaring VSC" style="font-size:11px;gap:2px;border-top:1px solid var(--f-linje,#d9d9d9);padding-top:6px;">
          ${skalaHtml}
          <span class="dampad" style="font-size:11px;margin-top:2px;">Hovra punkt för typrum DF (Nivå 3A · skiss)</span>
        </div>`;
    } else {
      fasadOverlay.innerHTML = "";
    }
  }
  void ktx;
}

/** Teckenförklaring för fasadlagret (VSC) när det visas. */
export function fasadForklaringHtml(
  lage: Lage,
  harSkillnad: boolean,
  vscLage: "kontinuerlig" | "bre" = "kontinuerlig",
): string {
  const namn = LAGEN.find(([id]) => id === lage)?.[1] ?? "";
  if (lage === "skillnad" && harSkillnad) {
    return `<div class="teckenforklaring"><h3 class="etikett-liten">Dagsljus på fasader, skillnad</h3>
      <div class="skala-rad"><span class="mono">minskning</span><span class="skala-band" style="background:linear-gradient(to right,#2b5d8c,#f5f5f5,#b4462b)"></span><span class="mono">ökning</span></div>
      <p class="dampad liten-text">Punktens VSC efter minus före, i procentenheter. Grå punkt: ingen jämförelse (ny våning eller nytt hus).</p></div>`;
  }
  if (vscLage === "bre" && BRE_VSC_TECKENFORKLARING.typ === "klasser") {
    const klasserHtml = [...BRE_VSC_TECKENFORKLARING.klasser]
      .reverse()
      .map(
        (k) =>
          `<span><i style="background:${esc(k.farg)};width:11px;height:10px;margin-right:5px;display:inline-block;"></i>${esc(k.etikett)}</span>`,
      )
      .join("");
    return `<div class="teckenforklaring"><h3 class="etikett-liten">Dagsljus på fasader (VSC · BRE 209)${namn ? ` · ${esc(namn.toLowerCase())}` : ""}</h3>
      <div class="flode-klasser">${klasserHtml}</div>
      <p class="dampad liten-text">BRE 209-trösklar för VSC på genererade fasadpunkter (grön ≥ 27 %, gul 15–27 %, orange 5–15 %, röd &lt; 5 %).</p></div>`;
  }
  const tf = VSC_TECKENFORKLARING;
  if (tf.typ !== "kontinuerlig") return "";
  return `<div class="teckenforklaring"><h3 class="etikett-liten">Dagsljus på fasader (VSC)${namn ? ` · ${esc(namn.toLowerCase())}` : ""}</h3>
    <div class="skala-rad"><span class="mono">0</span><span class="skala-band" style="background:linear-gradient(to right,${tf.stopp.join(",")})"></span><span class="mono">40 %</span></div>
    <p class="dampad liten-text">VSC är andelen himmel som syns från punkten, mätt som dagsljus. 40 % är det mesta en lodrät fasad kan få.</p></div>`;
}
