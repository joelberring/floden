/*
 * Körningen av det ritade förslaget med de befintliga scenario-API:erna (`kor`, `status`). Lever i
 * modulen, inte i sidan, så att den fortsätter om man byter steg; sidorna prenumererar på läget.
 */
import type {
  ForlustProfilId,
  InfiltrationParam,
  KorningPost,
  RegnParam,
  SkyfallMetod,
  SolParam,
} from "../karta/kartapi.ts";
import { ApiFel, felMedRad, OinloggadFel } from "../apifel.ts";
import { formatera } from "../tal.ts";
import type { ProjektVy } from "../types.ts";
import { regnSignaturFranKorningar, tillForlustParam, tillRegnParam } from "./regnval.ts";
import { solSignaturFranKorningar, tillSolParam } from "./solval.ts";
import { aktuellForlust, type FlodeTillstand } from "./tillstand.ts";
import {
  arTillfalligtFel,
  AVBRUTEN_TEXT,
  efterFel,
  efterSvar,
  harStannat,
  nyVakt,
  STANDARD_STILLA_GRANS_MS,
  stillaText,
  type Vakt,
} from "./vantan.ts";

export interface KorningApi {
  korScenario: (
    projekt: string,
    slug: string,
    analyser: string[],
    avtappning_mm_h: number | null,
    regn: RegnParam | null,
    sol: SolParam | null,
    skyfall_metod?: SkyfallMetod | null,
    forlust_profil?: ForlustProfilId | null,
    infiltration?: InfiltrationParam | null,
  ) => Promise<unknown>;
  korLageIdag: (
    projekt: string,
    analyser: string[],
    avtappning_mm_h: number | null,
    regn: RegnParam | null,
    sol: SolParam | null,
    skyfall_metod?: SkyfallMetod | null,
    forlust_profil?: ForlustProfilId | null,
    infiltration?: InfiltrationParam | null,
  ) => Promise<unknown>;
  scenarioStatus: (projekt: string, slug: string) => Promise<{ korningar: KorningPost[] }>;
  lageIdagStatus: (projekt: string) => Promise<{ korningar: KorningPost[] }>;
  /**
   * Valfri (KL3): när projektets vind räknas i webbläsaren räknas de vindfält som saknas här,
   * före start. Gör ingenting när vinden räknas på servern. `framsteg` får texten som visas.
   */
  forberedVind?: (
    projekt: string,
    slug: string | null,
    analyser: string[],
    framsteg: (text: string) => void,
  ) => Promise<unknown>;
  /** Valfri poll-intervall i ms (främst för deterministiska tester; standard 1200 ms). */
  intervallMs?: number;
  /** Hur länge statusen får stå helt still innan väntan avslutas med ett besked (för tester; standard 7 min). */
  stillaGransMs?: number;
  /** Misslyckade statusanrop i rad innan klienten ger upp (för tester; standard i `vantan.ts`). */
  maxFelIRad?: number;
}

export interface AktivKorningFilter {
  korningIds: Set<string>;
  mallar: Set<string>;
  analyser: string[];
}

async function standardApi(): Promise<KorningApi> {
  return import("../karta/kartapi.ts");
}

type Lyssnare = () => void;
const lyssnare = new Set<Lyssnare>();
const timers = new Map<string, ReturnType<typeof setInterval>>();
const startTimers = new Map<string, ReturnType<typeof setInterval>>();
const aktivaFilter = new Map<string, AktivKorningFilter>();
const pagaendeKoll = new Set<string>();
const klaraAvsnittPerProjekt = new Map<string, string[]>();
const senasteRitSlug = new Map<string, string>();
/** Felräkning, väntetid och senaste ändring per projekt (W1, W4). */
const vakter = new Map<string, Vakt>();
/** Vilka körningar väntan gällde när den slutade utan svar, så att Fortsätt vänta kan ta upp samma igen. */
const avbrutnaFilter = new Map<string, AktivKorningFilter>();
/** Svenskt besked när en tung öppen körning köas till extern beräkningsarbetare (Spår C del 2). */
const arbetareBeskedPerProjekt = new Map<string, string>();
const avbrutetArbetareBesked = new Map<string, string>();

/**
 * "Räkna alla" (W7): ämnen som inte gick att starta (nekade i förväg eller fel vid start), per
 * projekt. Redovisas när de startade ämnena är klara; töms vid nästa start.
 */
interface EjStartat {
  mall: string;
  text: string;
  nekad: boolean;
}
const ejStartadePerProjekt = new Map<string, EjStartat[]>();

function sparaForFortsatt(projekt: string): void {
  const f = aktivaFilter.get(projekt);
  if (f) avbrutnaFilter.set(projekt, f);
  const arb = arbetareBeskedPerProjekt.get(projekt);
  if (arb) avbrutetArbetareBesked.set(projekt, arb);
  else avbrutetArbetareBesked.delete(projekt);
}

const MALL_ETIKETT: Record<string, string> = {
  vatten: "Skyfall",
  skyfall: "Skyfall",
  dagsljus: "Dagsljus",
  sol: "Dagsljus",
  ekologi: "Ekologi",
  luft: "Luft",
};

function normaliseraMall(mall: string | null | undefined): string | null {
  const m = (mall ?? "").trim().toLowerCase();
  if (!m) return null;
  if (m === "vatten" || m === "skyfall") return "vatten";
  if (m === "dagsljus" || m === "sol") return "dagsljus";
  if (m === "ekologi") return "ekologi";
  if (m === "luft") return "luft";
  return m;
}

function mallEtikett(mall: string | null | undefined): string {
  const k = (mall ?? "").trim().toLowerCase();
  return MALL_ETIKETT[k] ?? (mall?.trim() || "Analys");
}

function mallarFranAnalyser(analyser: readonly string[]): Set<string> {
  const ut = new Set<string>();
  for (const id of analyser) {
    const prefix = id.includes(".") ? id.slice(0, id.indexOf(".")) : id;
    const m = normaliseraMall(prefix);
    if (m) ut.add(m);
  }
  return ut;
}

/**
 * Förhandsgranskningens varningar ur startsvaren (etapp 4, additivt fält
 * `forhandsgranskning_varningar` per fråga), t.ex. att körningen kan komma att avbrytas av
 * tidsgränsen. Visas som besked medan körningen pågår; serverns ord, ingen egen tolkning.
 */
export function forhandsVarningar(svar: unknown): string[] {
  const ut: string[] = [];
  if (!svar || typeof svar !== "object" || !Array.isArray((svar as { fragor?: unknown }).fragor)) return ut;
  for (const post of (svar as { fragor: unknown[] }).fragor) {
    const v = (post as { korning?: { forhandsgranskning_varningar?: unknown } | null } | null)?.korning
      ?.forhandsgranskning_varningar;
    if (!Array.isArray(v)) continue;
    for (const t of v) if (typeof t === "string" && t.trim() && !ut.includes(t.trim())) ut.push(t.trim());
  }
  return ut;
}

export const STANDARD_ARBETARE_BESKED =
  "Körningen ryms inte på basservern och skickas till beräkningsarbetaren (kan ta några minuter extra vid uppstart).";

/**
 * Läser besked om att körningen köas till beräkningsarbetaren ur startsvaret (Spår C del 2,
 * additiva fält `till_arbetare` / `arbetare_besked` på toppnivå eller per fråga/körning).
 * Returnerar `null` för vanliga lokala körningar där `till_arbetare` saknas eller är `false`.
 */
export function arbetareBesked(svar: unknown): string | null {
  if (!svar || typeof svar !== "object") return null;
  const rot = svar as {
    till_arbetare?: unknown;
    arbetare_besked?: unknown;
    fragor?: unknown;
  };
  let harArbetare = rot.till_arbetare === true;
  const texter: string[] = [];
  const laggTillText = (v: unknown): void => {
    if (typeof v !== "string") return;
    const t = v.trim();
    if (t && !texter.includes(t)) texter.push(t);
  };
  if (rot.till_arbetare !== false) {
    laggTillText(rot.arbetare_besked);
    if (typeof rot.arbetare_besked === "string" && rot.arbetare_besked.trim()) harArbetare = true;
  }
  if (Array.isArray(rot.fragor)) {
    for (const post of rot.fragor) {
      if (!post || typeof post !== "object") continue;
      const p = post as {
        till_arbetare?: unknown;
        arbetare_besked?: unknown;
        korning?: { till_arbetare?: unknown; arbetare_besked?: unknown } | null;
      };
      const pTill = p.till_arbetare;
      const kTill = p.korning?.till_arbetare;
      if (pTill === true || kTill === true) harArbetare = true;
      if (pTill !== false && kTill !== false) {
        laggTillText(p.arbetare_besked);
        laggTillText(p.korning?.arbetare_besked);
        if (
          (typeof p.arbetare_besked === "string" && p.arbetare_besked.trim()) ||
          (typeof p.korning?.arbetare_besked === "string" && p.korning.arbetare_besked.trim())
        ) {
          harArbetare = true;
        }
      }
    }
  }
  if (!harArbetare) return null;
  return texter.length > 0 ? texter.join(" ") : STANDARD_ARBETARE_BESKED;
}

function arbetareBeskedFranStatus(poster: readonly KorningPost[]): string | null {
  let harArbetare = false;
  const texter: string[] = [];
  for (const p of poster) {
    const pObj = p as unknown as Record<string, unknown>;
    const stObj = (p.status ?? {}) as Record<string, unknown>;
    if (pObj.till_arbetare === true || stObj.till_arbetare === true) harArbetare = true;
    for (const kalla of [pObj.arbetare_besked, stObj.arbetare_besked]) {
      if (typeof kalla === "string" && kalla.trim()) {
        harArbetare = true;
        if (!texter.includes(kalla.trim())) texter.push(kalla.trim());
      }
    }
  }
  if (!harArbetare) return null;
  return texter.length > 0 ? texter.join(" ") : STANDARD_ARBETARE_BESKED;
}

/** Sätter förhandsgranskningens varningar och ev. arbetarbesked på den pågående körningen. */
function sattStartBesked(t: FlodeTillstand, svar: unknown): void {
  const arb = arbetareBesked(svar);
  const fg = forhandsVarningar(svar);
  if (arb) {
    arbetareBeskedPerProjekt.set(t.projekt, arb);
  } else {
    arbetareBeskedPerProjekt.delete(t.projekt);
  }
  if (!t.korning) return;
  const delar: string[] = [];
  if (arb) delar.push(arb);
  if (fg.length > 0) delar.push(`Förhandsgranskningen: ${fg.join(" ")}`);
  if (delar.length > 0) {
    t.korning = {
      ...t.korning,
      besked: delar.join(" "),
      ...(arb ? { text: `${t.korning.text} ${arb}`.trim() } : {}),
    };
  }
}

function extraktStartatFilter(svar: unknown, analyser: readonly string[]): AktivKorningFilter {
  const korningIds = new Set<string>();
  const mallar = new Set<string>();
  if (svar && typeof svar === "object" && Array.isArray((svar as { fragor?: unknown }).fragor)) {
    for (const post of (svar as { fragor: unknown[] }).fragor) {
      if (!post || typeof post !== "object") continue;
      const p = post as { mall?: unknown; korning_id?: unknown; korning?: { korning_id?: unknown } | null };
      const kid = typeof p.korning?.korning_id === "string"
        ? p.korning.korning_id
        : typeof p.korning_id === "string"
          ? p.korning_id
          : null;
      if (kid && kid.trim()) korningIds.add(kid.trim());
      if (typeof p.mall === "string") {
        const m = normaliseraMall(p.mall);
        if (m) mallar.add(m);
      }
    }
  }
  if (mallar.size === 0) {
    for (const m of mallarFranAnalyser(analyser)) mallar.add(m);
  }
  return { korningIds, mallar, analyser: [...analyser] };
}

function explicitKorningId(post: KorningPost): string | null {
  const stId = post?.status?.korning_id;
  if (typeof stId === "string" && stId.trim()) return stId.trim();
  const topId = (post as { korning_id?: unknown })?.korning_id;
  if (typeof topId === "string" && topId.trim()) return topId.trim();
  return null;
}

function matcharMall(post: KorningPost, mallar: ReadonlySet<string>): boolean {
  const m = normaliseraMall(post?.mall);
  if (m && mallar.has(m)) return true;
  if (Array.isArray(post?.vyer)) {
    for (const v of post.vyer) {
      const av = normaliseraMall(v?.avsnitt);
      if (av && mallar.has(av)) return true;
    }
  }
  return false;
}

/**
 * Filtrerar serverns statuslista till de körningar som faktiskt startades i aktuell batch
 * (i första hand via `korning_id`, med bakåtkompatibel reserv via mall/ämne när mock-API saknar id).
 */
export function filtreraStartadeKorningar(
  alla: readonly KorningPost[],
  filter: { korningIds?: ReadonlySet<string>; mallar?: ReadonlySet<string> } | null | undefined,
): KorningPost[] {
  if (!filter) return [...alla];
  const ids = filter.korningIds;
  const mallar = filter.mallar;
  const harIds = Boolean(ids && ids.size > 0);
  const harMallar = Boolean(mallar && mallar.size > 0);
  if (!harIds && !harMallar) return [...alla];
  return alla.filter((post) => {
    if (harIds && ids) {
      const kid = explicitKorningId(post);
      if (kid !== null) return ids.has(kid);
      if (
        Array.isArray(post?.vyer) &&
        post.vyer.some((v) => typeof v?.korning_id === "string" && ids.has(v.korning_id))
      ) {
        return true;
      }
    }
    if (harMallar && mallar) return matcharMall(post, mallar);
    return true;
  });
}

function arPagaendeStatus(status: string | undefined): boolean {
  return status !== "klar" && status !== "fel";
}

function felTextForPost(post: KorningPost): string {
  const f = post.status.fel_forklaring ?? post.status.fel;
  return String(f ?? "okänt fel");
}

function ejStartatText(e: EjStartat): string {
  // Serverns text börjar redan med "Körningen nekades i förväg" vid 422.
  return e.nekad ? `${mallEtikett(e.mall)}: ${e.text}` : `${mallEtikett(e.mall)} kunde inte startas: ${e.text}`;
}

/** Beskedet när väntan slutar utan resultat, med de ämnen som inte startade (W7). */
function medEjStartade(text: string, projekt: string): string {
  const ej = ejStartadePerProjekt.get(projekt) ?? [];
  return ej.length > 0 ? `${text} Startades inte: ${ej.map(ejStartatText).join(" · ")}` : text;
}

/** Texten när "Räkna före och efter" trycks utan några ändringar i förslaget (W13). */
export const INGA_ANDRINGAR_TEXT = "Förslaget har inga ändringar. Rita en ändring, eller räkna nuläget.";

/**
 * Före en körning av förslaget (W13): ett tomt förslag räknas inte, eftersom servern då skulle räkna
 * det senast sparade. Sätter beskedet och ger sant när körningen inte ska startas (också när en
 * beräkning redan pågår).
 */
export function stoppaTomtForslag(t: FlodeTillstand): boolean {
  if (arPagaende(t)) return true;
  if (!t.dok.tom()) return false;
  klaraAvsnittPerProjekt.set(t.projekt, []);
  t.korning = { slug: t.scenario?.slug ?? "", text: "", klar: true, fel: INGA_ANDRINGAR_TEXT, startadMs: Date.now() };
  signalera();
  return true;
}

function formateraDelFel(
  felade: readonly KorningPost[],
  klara: readonly KorningPost[],
  ejStartade: readonly EjStartat[] = [],
): string {
  if (ejStartade.length > 0) {
    const delar = [
      ...felade.map((f) => `${mallEtikett(f.mall)} misslyckades: ${felTextForPost(f)}`),
      ...ejStartade.map(ejStartatText),
    ].join(" · ");
    const klaraNamn = [...new Set(klara.map((c) => mallEtikett(c.mall)))].join(", ");
    return klara.length > 0 ? `${delar} (${klaraNamn} blev klar och visas på kartan.)` : delar;
  }
  if (klara.length > 0) {
    const felDelar = felade.map((f) => `${mallEtikett(f.mall)} misslyckades: ${felTextForPost(f)}`).join(" · ");
    const klaraNamn = [...new Set(klara.map((c) => mallEtikett(c.mall)))].join(", ");
    return `${felDelar} (${klaraNamn} blev klar och visas på kartan.)`;
  }
  if (felade.length === 1) {
    const f = felade[0]!;
    return `Beräkningen misslyckades (${mallEtikett(f.mall)}): ${felTextForPost(f)}`;
  }
  return `Beräkningen misslyckades: ${felade.map((f) => `${mallEtikett(f.mall)}: ${felTextForPost(f)}`).join(" · ")}`;
}

/** Avsnitt (ämnen) som faktiskt blev klara med vyer i senaste avslutade körningen för projektet. */
export function senasteKlaraAvsnitt(projekt: string): readonly string[] {
  return klaraAvsnittPerProjekt.get(projekt) ?? [];
}

export function vidKorning(f: Lyssnare): () => void {
  lyssnare.add(f);
  return () => lyssnare.delete(f);
}

function signalera(): void {
  for (const f of lyssnare) f();
}

export function arPagaende(t: FlodeTillstand): boolean {
  return Boolean(t.korning && !t.korning.klar);
}

function stoppaStartTimer(projekt: string): void {
  const sid = startTimers.get(projekt);
  if (sid !== undefined) clearInterval(sid);
  startTimers.delete(projekt);
}

function stoppa(projekt: string): void {
  stoppaStartTimer(projekt);
  const id = timers.get(projekt);
  if (id !== undefined) clearInterval(id);
  timers.delete(projekt);
}

function startaVanteKlocka(t: FlodeTillstand, startadMs: number, prefix: string): void {
  stoppaStartTimer(t.projekt);
  startTimers.set(
    t.projekt,
    setInterval(() => {
      const k = t.korning;
      if (!k || k.klar || k.startadMs !== startadMs) {
        stoppaStartTimer(t.projekt);
        return;
      }
      const s = Math.max(0, Math.round((Date.now() - startadMs) / 1000));
      t.korning = { ...k, text: `${prefix} (${formatera(s, 0)} s)` };
      signalera();
    }, 1000),
  );
}

/**
 * Tillämpar klara serverkörningar på projektets tillstånd genom att slå ihop nya vyer per `avsnitt`
 * med befintliga vyer för övriga ämnen (så att t.ex. Dagsljus inte raderar tidigare Skyfall-vyer).
 * Regn- och solsignaturer beräknas uteslutande ur serverns körningsdata (`regnSignaturFranKorningar` /
 * `solSignaturFranKorningar`), aldrig ur klientens aktuella inställningar (W-B9).
 */
export function tillampaKlaraKorningar(
  t: Pick<
    FlodeTillstand,
    "lageVyer" | "ritVyer" | "lageRegnSignatur" | "ritRegnSignatur" | "lageSolSignatur" | "ritSolSignatur"
  >,
  korningar: readonly KorningPost[],
  lage: boolean,
): void {
  const klara = korningar.filter((x) => x?.status?.status === "klar");
  if (klara.length === 0) return;
  const nyaVyer = klara.flatMap((x) => (Array.isArray(x.vyer) ? x.vyer : [])) as ProjektVy[];
  const uppdateradeAvsnitt = new Set<string>();
  for (const v of nyaVyer) {
    if (v?.avsnitt) uppdateradeAvsnitt.add(v.avsnitt);
  }
  for (const k of klara) {
    // Utan nya vyer behålls ämnets tidigare vyer (W9): en klar körning vars resultat inte gick att läsa
    // får inte tömma kartan.
    if (!Array.isArray(k.vyer) || k.vyer.length === 0) continue;
    const avs = normaliseraMall(k.mall);
    if (avs === "vatten" || avs === "dagsljus" || avs === "ekologi" || avs === "luft") {
      uppdateradeAvsnitt.add(avs);
    }
  }
  const befintliga = lage ? t.lageVyer : t.ritVyer;
  const sammanslagna = [
    ...befintliga.filter((v) => !uppdateradeAvsnitt.has(v.avsnitt)),
    ...nyaVyer,
  ];
  const harVatten = uppdateradeAvsnitt.has("vatten");
  const harSol = uppdateradeAvsnitt.has("dagsljus");
  if (lage) {
    t.lageVyer = sammanslagna;
    if (harVatten) t.lageRegnSignatur = regnSignaturFranKorningar(klara);
    if (harSol) t.lageSolSignatur = solSignaturFranKorningar(klara);
  } else {
    t.ritVyer = sammanslagna;
    if (harVatten) t.ritRegnSignatur = regnSignaturFranKorningar(klara);
    if (harSol) t.ritSolSignatur = solSignaturFranKorningar(klara);
  }
}

/** Analyserna grupperade per ämne (mall), i den ordning de först förekommer. */
function analyserPerAmne(analyser: readonly string[]): Array<{ mall: string; analyser: string[] }> {
  const ut = new Map<string, string[]>();
  for (const id of analyser) {
    const prefix = id.includes(".") ? id.slice(0, id.indexOf(".")) : id;
    const m = normaliseraMall(prefix) ?? prefix;
    const lista = ut.get(m) ?? [];
    lista.push(id);
    ut.set(m, lista);
  }
  return [...ut].map(([mall, a]) => ({ mall, analyser: a }));
}

interface StartUtfall {
  /** Serverns svar, sammanslagna (`fragor` ur varje lyckad start). */
  svar: unknown;
  /** Analyserna i de ämnen som startade. */
  startade: string[];
  ejStartade: EjStartat[];
}

/**
 * Startar analyserna. Med `perAmne` (Räkna alla, W7) startas varje ämne för sig, så att ett ämne som
 * nekas eller faller vid start inte stoppar de andra. Utan `perAmne`, eller med ett enda ämne, är det
 * ett anrop som förut, och ett fel kastas vidare. Startar inget ämne kastas inget: `startade` är tom.
 */
async function startaAnalyser(
  analyser: string[],
  perAmne: boolean,
  anrop: (analyser: string[]) => Promise<unknown>,
): Promise<StartUtfall> {
  const grupper = analyserPerAmne(analyser);
  if (!perAmne || grupper.length <= 1) {
    return { svar: await anrop(analyser), startade: [...analyser], ejStartade: [] };
  }
  const fragor: unknown[] = [];
  const startade: string[] = [];
  const ejStartade: EjStartat[] = [];
  let tillArbetare = false;
  const arbetareTexter: string[] = [];
  for (const g of grupper) {
    try {
      const svar = await anrop(g.analyser);
      if (svar && typeof svar === "object") {
        const sObj = svar as { fragor?: unknown; till_arbetare?: unknown; arbetare_besked?: unknown };
        if (Array.isArray(sObj.fragor)) fragor.push(...sObj.fragor);
        if (sObj.till_arbetare === true) tillArbetare = true;
        if (sObj.till_arbetare !== false && typeof sObj.arbetare_besked === "string" && sObj.arbetare_besked.trim()) {
          tillArbetare = true;
          if (!arbetareTexter.includes(sObj.arbetare_besked.trim())) arbetareTexter.push(sObj.arbetare_besked.trim());
        }
      }
      startade.push(...g.analyser);
    } catch (e) {
      if (e instanceof OinloggadFel) throw e;
      ejStartade.push({ mall: g.mall, text: felMedRad(e), nekad: e instanceof ApiFel && e.status === 422 });
    }
  }
  return {
    svar: {
      fragor,
      ...(tillArbetare ? { till_arbetare: true } : {}),
      ...(arbetareTexter.length > 0 ? { arbetare_besked: arbetareTexter.join(" ") } : {}),
    },
    startade,
    ejStartade,
  };
}

/**
 * Vind i webbläsaren (KL3): räknar vindfälten som luftanalyserna behöver innan körningen startas.
 * Returnerar false när det inte gick (felet står då i `t.korning`), annars true.
 */
async function vindForeStart(
  t: FlodeTillstand,
  kApi: KorningApi,
  slug: string | null,
  analyser: readonly string[],
  startadMs: number,
): Promise<boolean> {
  const luft = analyser.filter((a) => a.startsWith("luft."));
  if (luft.length === 0 || !kApi.forberedVind) return true;
  const prefix = slug === null ? "Beräknar nuläge …" : "Beräknar …";
  try {
    await kApi.forberedVind(t.projekt, slug, luft, (text) => {
      const k = t.korning;
      if (!k || k.klar || k.startadMs !== startadMs) return;
      stoppaStartTimer(t.projekt); // framstegstexten ersätter sekundräknaren
      t.korning = { ...k, text };
      signalera();
    });
  } catch (e) {
    stoppaStartTimer(t.projekt);
    const k = t.korning;
    if (k && k.startadMs === startadMs) {
      t.korning = { ...k, text: "", klar: true, fel: `Vinden kunde inte räknas på den här datorn. ${felMedRad(e)}` };
      signalera();
    }
    return false;
  }
  const k = t.korning;
  if (!k || k.klar || k.startadMs !== startadMs) return false;
  if (!startTimers.has(t.projekt)) startaVanteKlocka(t, startadMs, prefix);
  return true;
}

/** Startar körningen av förslaget (sparat som scenario) för de valda analyserna. */
export async function startaKorning(
  t: FlodeTillstand,
  analyser: string[],
  api?: KorningApi,
  opts: { perAmne?: boolean } = {},
): Promise<void> {
  const sc = t.scenario;
  if (!sc || analyser.length === 0) return;
  const kApi = api ?? (await standardApi());
  const startadMs = Date.now();
  const forraSlug = senasteRitSlug.get(t.projekt);
  if (forraSlug !== undefined && forraSlug !== sc.slug) {
    t.ritVyer = [];
    t.ritRegnSignatur = null;
    t.ritSolSignatur = null;
  }
  senasteRitSlug.set(t.projekt, sc.slug);
  stoppa(t.projekt);
  aktivaFilter.delete(t.projekt);
  avbrutnaFilter.delete(t.projekt);
  arbetareBeskedPerProjekt.delete(t.projekt);
  avbrutetArbetareBesked.delete(t.projekt);
  klaraAvsnittPerProjekt.set(t.projekt, []);
  ejStartadePerProjekt.delete(t.projekt);
  t.korning = { slug: sc.slug, text: "Beräknar … (0 s)", klar: false, fel: null, startadMs };
  signalera();
  startaVanteKlocka(t, startadMs, "Beräknar …");
  const mallar = mallarFranAnalyser(analyser);
  const harVatten = mallar.has("vatten");
  const harSol = mallar.has("dagsljus");
  const fp = harVatten
    ? tillForlustParam(aktuellForlust(t), t.avtappning, t.skyfallMetod)
    : { avtappning_mm_h: null, forlust_profil: null, infiltration: null };
  if (!(await vindForeStart(t, kApi, sc.slug, analyser, startadMs))) return;
  let utfall: StartUtfall;
  try {
    utfall = await startaAnalyser(analyser, Boolean(opts.perAmne), (del) => kApi.korScenario(
      t.projekt,
      sc.slug,
      del,
      fp.avtappning_mm_h,
      harVatten ? tillRegnParam(t.regn, t.skyfallMetod) : null,
      harSol ? tillSolParam(t.sol) : null,
      harVatten ? t.skyfallMetod : null,
      fp.forlust_profil,
      fp.infiltration,
    ));
  } catch (e) {
    stoppaStartTimer(t.projekt);
    t.korning = { slug: sc.slug, text: "", klar: true, fel: felMedRad(e), startadMs };
    signalera();
    return;
  } finally {
    stoppaStartTimer(t.projekt);
  }
  if (utfall.startade.length === 0) {
    t.korning = { slug: sc.slug, text: "", klar: true, fel: formateraDelFel([], [], utfall.ejStartade), startadMs };
    signalera();
    return;
  }
  if (utfall.ejStartade.length > 0) ejStartadePerProjekt.set(t.projekt, utfall.ejStartade);
  aktivaFilter.set(t.projekt, extraktStartatFilter(utfall.svar, utfall.startade));
  sattStartBesked(t, utfall.svar);
  await borjaFolja(t, kApi);
}

/** Startar körningen av läget idag (projektets befintliga läge, bara före) för de valda analyserna. */
export async function startaLageIdag(
  t: FlodeTillstand,
  analyser: string[],
  api?: KorningApi,
  opts: { perAmne?: boolean } = {},
): Promise<void> {
  if (analyser.length === 0) return;
  const kApi = api ?? (await standardApi());
  const startadMs = Date.now();
  stoppa(t.projekt);
  aktivaFilter.delete(t.projekt);
  avbrutnaFilter.delete(t.projekt);
  arbetareBeskedPerProjekt.delete(t.projekt);
  avbrutetArbetareBesked.delete(t.projekt);
  klaraAvsnittPerProjekt.set(t.projekt, []);
  ejStartadePerProjekt.delete(t.projekt);
  t.korning = { slug: "", text: `Beräknar nuläge … (${formatera(0, 0)} s)`, klar: false, fel: null, startadMs, lage: true };
  signalera();
  startaVanteKlocka(t, startadMs, "Beräknar nuläge …");
  const mallar = mallarFranAnalyser(analyser);
  const harVatten = mallar.has("vatten");
  const harSol = mallar.has("dagsljus");
  const fp = harVatten
    ? tillForlustParam(aktuellForlust(t), t.avtappning, t.skyfallMetod)
    : { avtappning_mm_h: null, forlust_profil: null, infiltration: null };
  if (!(await vindForeStart(t, kApi, null, analyser, startadMs))) return;
  let utfall: StartUtfall;
  try {
    utfall = await startaAnalyser(analyser, Boolean(opts.perAmne), (del) => kApi.korLageIdag(
      t.projekt,
      del,
      fp.avtappning_mm_h,
      harVatten ? tillRegnParam(t.regn, t.skyfallMetod) : null,
      harSol ? tillSolParam(t.sol) : null,
      harVatten ? t.skyfallMetod : null,
      fp.forlust_profil,
      fp.infiltration,
    ));
  } catch (e) {
    stoppaStartTimer(t.projekt);
    t.korning = { slug: "", text: "", klar: true, fel: felMedRad(e), startadMs, lage: true };
    signalera();
    return;
  } finally {
    stoppaStartTimer(t.projekt);
  }
  if (utfall.startade.length === 0) {
    t.korning = { slug: "", text: "", klar: true, fel: formateraDelFel([], [], utfall.ejStartade), startadMs, lage: true };
    signalera();
    return;
  }
  if (utfall.ejStartade.length > 0) ejStartadePerProjekt.set(t.projekt, utfall.ejStartade);
  aktivaFilter.set(t.projekt, extraktStartatFilter(utfall.svar, utfall.startade));
  sattStartBesked(t, utfall.svar);
  await borjaFolja(t, kApi);
}

function intervallFor(api: KorningApi): number {
  return typeof api.intervallMs === "number" && api.intervallMs > 0 ? api.intervallMs : 1200;
}

/** Börjar fråga servern om läget för `t.korning` (som redan är satt) med en ny vakt. */
async function borjaFolja(t: FlodeTillstand, kApi: KorningApi): Promise<void> {
  stoppa(t.projekt);
  vakter.set(t.projekt, nyVakt(Date.now()));
  timers.set(
    t.projekt,
    setInterval(() => void kolla(t, kApi), intervallFor(kApi)),
  );
  await kolla(t, kApi);
}

/**
 * Avbryt (W1): slutar fråga servern och låser upp knapparna. Beräkningen på servern stoppas inte
 * (det finns ingen väg för det i API:t); beskedet säger det, och Fortsätt vänta tar upp den igen.
 */
export function avbrytVantan(t: FlodeTillstand): void {
  const k = t.korning;
  if (k && !k.klar) sparaForFortsatt(t.projekt);
  stoppa(t.projekt);
  aktivaFilter.delete(t.projekt);
  arbetareBeskedPerProjekt.delete(t.projekt);
  vakter.delete(t.projekt);
  if (!k || k.klar) return;
  klaraAvsnittPerProjekt.set(t.projekt, []);
  t.korning = { ...k, klar: true, text: "", fel: medEjStartade(AVBRUTEN_TEXT, t.projekt), kanFortsatta: true };
  signalera();
}

/**
 * Fortsätt vänta: följer samma körningar igen som när väntan slutade (Avbryt, tidsgräns eller för
 * många fel). Blev de klara under tiden visas resultatet direkt. Utan sparad väntan som återupptagen
 * väntan efter omladdning (`aterupptaKorning`). Ger sant om en väntan togs upp.
 */
export async function fortsattVanta(t: FlodeTillstand, api?: KorningApi): Promise<boolean> {
  const k = t.korning;
  const f = avbrutnaFilter.get(t.projekt);
  if (!k || !k.klar || !k.kanFortsatta || !f) return aterupptaKorning(t, api);
  const kApi = api ?? (await standardApi());
  avbrutnaFilter.delete(t.projekt);
  const sparatArb = avbrutetArbetareBesked.get(t.projekt);
  avbrutetArbetareBesked.delete(t.projekt);
  if (sparatArb) arbetareBeskedPerProjekt.set(t.projekt, sparatArb);
  else arbetareBeskedPerProjekt.delete(t.projekt);
  aktivaFilter.set(t.projekt, f);
  klaraAvsnittPerProjekt.set(t.projekt, []);
  t.korning = {
    slug: k.slug,
    lage: k.lage,
    startadMs: k.startadMs,
    klar: false,
    fel: null,
    text: k.lage ? "Beräknar nuläge …" : "Beräknar …",
    ...(sparatArb ? { besked: sparatArb } : {}),
  };
  signalera();
  await borjaFolja(t, kApi);
  return true;
}

function serverStartMs(post: KorningPost): number | null {
  const s = post.status.start ?? post.status.skapad;
  if (typeof s !== "string") return null;
  const ms = Date.parse(s);
  return Number.isFinite(ms) && ms <= Date.now() ? ms : null;
}

/**
 * Efter en omladdning eller Fortsätt vänta (W10): finns en pågående beräkning för läget idag eller för
 * projektets förslag hos servern börjar klienten följa den igen. Startar aldrig en ny beräkning.
 * Ger sant om en väntan togs upp.
 */
export async function aterupptaKorning(t: FlodeTillstand, api?: KorningApi): Promise<boolean> {
  if (arPagaende(t)) return true;
  const kApi = api ?? (await standardApi());
  const kandidater: { lage: boolean; slug: string; hamta: () => Promise<{ korningar: KorningPost[] }> }[] = [
    { lage: true, slug: "", hamta: () => kApi.lageIdagStatus(t.projekt) },
  ];
  const sc = t.scenario;
  if (sc) kandidater.push({ lage: false, slug: sc.slug, hamta: () => kApi.scenarioStatus(t.projekt, sc.slug) });
  for (const kand of kandidater) {
    // Ett tillfälligt fel ger nytt försök enligt samma regler som väntan; ger klienten upp syns ett
    // besked med Fortsätt vänta (granskningen av #259). 404 betyder att det inte finns något att följa.
    let poster: KorningPost[] | null = null;
    let vakt = nyVakt(Date.now());
    const fore = t.korning;
    while (poster === null) {
      try {
        poster = (await kand.hamta())?.korningar ?? [];
      } catch (e) {
        if (e instanceof ApiFel && e.status === 404) {
          poster = [];
          break;
        }
        const { vakt: ny, beslut } = efterFel(vakt, e, Date.now(), { basMs: intervallFor(kApi), maxFelIRad: kApi.maxFelIRad });
        vakt = ny;
        if (t.korning !== fore) return arPagaende(t);
        if (beslut.slag === "ge_upp") {
          t.korning = {
            slug: kand.slug, lage: kand.lage, startadMs: Date.now(), klar: true, text: "",
            fel: `Floden kunde inte fråga servern om pågående beräkningar. ${beslut.text}`,
            ...(arTillfalligtFel(e) ? { kanFortsatta: true } : {}),
          };
          signalera();
          return false;
        }
        await new Promise((r) => setTimeout(r, Math.max(0, ny.nastaForsokMs - Date.now())));
        if (t.korning !== fore) return arPagaende(t);
      }
    }
    if (arPagaende(t)) return true;
    const pagaende = poster.filter((p) => p?.status && arPagaendeStatus(p.status.status));
    if (pagaende.length === 0) continue;
    const korningIds = new Set(pagaende.map(explicitKorningId).filter((x): x is string => x !== null));
    const mallar = new Set(pagaende.map((p) => normaliseraMall(p.mall)).filter((x): x is string => x !== null));
    const starter = pagaende.map(serverStartMs).filter((x): x is number => x !== null);
    const startadMs = starter.length > 0 ? Math.min(...starter) : Date.now();
    avbrutnaFilter.delete(t.projekt);
    avbrutetArbetareBesked.delete(t.projekt);
    const arb = arbetareBeskedFranStatus(pagaende);
    if (arb) arbetareBeskedPerProjekt.set(t.projekt, arb);
    else arbetareBeskedPerProjekt.delete(t.projekt);
    aktivaFilter.set(t.projekt, { korningIds, mallar, analyser: [] });
    klaraAvsnittPerProjekt.set(t.projekt, []);
    const prefix = kand.lage ? "Beräknar nuläge …" : "Beräknar …";
    t.korning = {
      slug: kand.slug,
      text: arb ? `${prefix} ${arb}` : prefix,
      klar: false,
      fel: null,
      startadMs,
      lage: kand.lage,
      ...(arb ? { besked: arb } : {}),
    };
    signalera();
    await borjaFolja(t, kApi);
    return true;
  }
  return false;
}

/**
 * En klar körning utan vyer: `las_fel` när resultatet inte gick att hämta, `inget_kartlager` när
 * körningen lyckades men saknar ett primärt (skillnads)lager. Servern (`status`, `status_lage_idag` i
 * `src/webb/kartverktyg.py`) sätter `varningar` först efter att resultatet lästs; sväljer den ett fel
 * i läsningen saknas fältet. Ett uttryckligt `fel_vyer` (text) räknas också som läsfel.
 */
export function klarUtanVyerSlag(post: KorningPost): "las_fel" | "inget_kartlager" {
  const fv = (post as { fel_vyer?: unknown }).fel_vyer;
  if (typeof fv === "string" && fv.trim()) return "las_fel";
  return Array.isArray(post.varningar) ? "inget_kartlager" : "las_fel";
}

function lasFelText(post: KorningPost): string {
  const fv = (post as { fel_vyer?: unknown }).fel_vyer;
  const orsak = typeof fv === "string" && fv.trim() ? ` (${fv.trim()})` : "";
  return `beräkningen blev klar men resultatet gick inte att hämta${orsak}. Försök igen; kvarstår det, kontakta den som driftar Floden.`;
}

function statusSignatur(poster: readonly KorningPost[]): string {
  return poster
    .map((p) => {
      const st = p.status ?? { status: "" };
      const fr = st.framsteg as { klara?: unknown } | undefined;
      return `${explicitKorningId(p) ?? p.mall}:${String(st.status)}:${String(fr?.klara ?? "")}:${String(st.ko_plats ?? "")}`;
    })
    .sort()
    .join("|");
}

async function kolla(t: FlodeTillstand, api: KorningApi): Promise<void> {
  const k = t.korning;
  if (!k || k.klar) {
    stoppa(t.projekt);
    return;
  }
  if (pagaendeKoll.has(t.projekt)) return;
  const vakt = vakter.get(t.projekt) ?? nyVakt(Date.now());
  if (Date.now() < vakt.nastaForsokMs) return;
  pagaendeKoll.add(t.projekt);
  const filter = aktivaFilter.get(t.projekt);
  let signaleraEfter = false;
  try {
    const st = k.lage ? await api.lageIdagStatus(t.projekt) : await api.scenarioStatus(t.projekt, k.slug);
    if (t.korning !== k || k.klar) return;
    const relevanta = filtreraStartadeKorningar(st.korningar, filter);
    const pagaende = relevanta.filter((x) => arPagaendeStatus(x.status?.status));
    // En klar beräkning utan vyer har inget att visa (resultatet gick inte att läsa): ett fel, inte "Klart" (W9).
    const klaraUtanVyer = relevanta.filter(
      (x) => x.status?.status === "klar" && !(Array.isArray(x.vyer) && x.vyer.length > 0),
    );
    // Två fall (granskningen av #259): resultatet gick inte att hämta är ett fel; en körning som
    // lyckades men saknar kartlager (t.ex. ögonblicksskugga, bara skuggmask.npy) är det inte.
    const lasFel = klaraUtanVyer.filter((x) => klarUtanVyerSlag(x) === "las_fel");
    const utanKartlager = klaraUtanVyer.filter((x) => !lasFel.includes(x));
    const felade = [
      ...relevanta.filter((x) => x.status?.status === "fel"),
      ...lasFel.map((x) => ({ ...x, status: { ...x.status, fel_forklaring: lasFelText(x) } })),
    ];
    const besked = utanKartlager.length > 0
      ? `${[...new Set(utanKartlager.map((x) => mallEtikett(x.mall)))].join(", ")} blev klar men gav inget kartlager att visa.`
      : null;
    const klara = relevanta.filter((x) => x.status?.status === "klar" && !klaraUtanVyer.includes(x));
    const nuVakt = efterSvar(vakt, statusSignatur(relevanta), Date.now());
    vakter.set(t.projekt, nuVakt);
    const vantarPaFler =
      relevanta.length === 0 ||
      Boolean(filter && filter.korningIds.size > 0 && relevanta.length < filter.korningIds.size);
    const s = Math.max(0, Math.round((Date.now() - k.startadMs) / 1000));
    const gransMs = typeof api.stillaGransMs === "number" && api.stillaGransMs > 0 ? api.stillaGransMs : STANDARD_STILLA_GRANS_MS;
    if ((pagaende.length > 0 || vantarPaFler) && harStannat(nuVakt, Date.now(), gransMs)) {
      // Tidsgräns (W1): statusen har stått helt still. Sluta vänta och lås upp knapparna.
      sparaForFortsatt(t.projekt);
      stoppa(t.projekt);
      aktivaFilter.delete(t.projekt);
      arbetareBeskedPerProjekt.delete(t.projekt);
      vakter.delete(t.projekt);
      klaraAvsnittPerProjekt.set(t.projekt, []);
      t.korning = { ...k, klar: true, text: "", fel: medEjStartade(stillaText(gransMs), t.projekt), kanFortsatta: true };
    } else if (pagaende.length > 0 || vantarPaFler) {
      const arb = arbetareBeskedPerProjekt.get(t.projekt);
      const fr = relevanta
        .map((x) => x.status.framsteg as { klara: number; totalt: number } | undefined)
        .filter((x): x is { klara: number; totalt: number } => Boolean(x));
      const klara_ = fr.reduce((a, b) => a + b.klara, 0);
      const tot = fr.reduce((a, b) => a + b.totalt, 0);
      const koarPaArbetare =
        Boolean(arb) &&
        (relevanta.length === 0 || relevanta.every((x) => x.status?.status === "ko"));
      const basText = tot > 0
        ? `Beräknar … ${formatera(klara_, 0)} av ${formatera(tot, 0)} delar klara (${formatera(s, 0)} s).`
        : koarPaArbetare
          ? `Väntar i kö hos beräkningsarbetaren … (${formatera(s, 0)} s)`
          : `Beräknar … (${formatera(s, 0)} s)`;
      t.korning = {
        ...k,
        text: arb ? `${basText} ${arb}` : basText,
      };
    } else {
      stoppa(t.projekt);
      aktivaFilter.delete(t.projekt);
      arbetareBeskedPerProjekt.delete(t.projekt);
      if (klara.length > 0) {
        tillampaKlaraKorningar(t, klara, Boolean(k.lage));
        const avsnitt = [
          ...new Set(klara.flatMap((x) => (Array.isArray(x.vyer) ? x.vyer.map((v) => v.avsnitt) : []))),
        ];
        klaraAvsnittPerProjekt.set(t.projekt, avsnitt);
      } else {
        klaraAvsnittPerProjekt.set(t.projekt, []);
      }
      const ej = ejStartadePerProjekt.get(t.projekt) ?? [];
      if ((felade.length > 0 || ej.length > 0) && klara.length > 0) {
        t.korning = {
          ...k,
          klar: true,
          text: `Delvis klart på ${formatera(s, 0)} s.`,
          fel: formateraDelFel(felade, klara, ej),
          besked,
        };
      } else if (felade.length > 0 || ej.length > 0) {
        t.korning = { ...k, klar: true, text: "", fel: formateraDelFel(felade, [], ej), besked };
      } else {
        t.korning = { ...k, klar: true, fel: null, text: `Klart på ${formatera(s, 0)} s.`, besked };
      }
    }
    signaleraEfter = true;
  } catch (e) {
    if (t.korning === k && !k.klar) {
      // Ett misslyckat statusanrop avslutar inte väntan om felet kan gå över (W4).
      const { vakt: ny, beslut } = efterFel(vakt, e, Date.now(), { basMs: intervallFor(api), maxFelIRad: api.maxFelIRad });
      if (beslut.slag === "forsok_igen") {
        vakter.set(t.projekt, ny);
        t.korning = { ...k, text: beslut.text };
      } else {
        if (arTillfalligtFel(e)) sparaForFortsatt(t.projekt);
        stoppa(t.projekt);
        aktivaFilter.delete(t.projekt);
        arbetareBeskedPerProjekt.delete(t.projekt);
        vakter.delete(t.projekt);
        klaraAvsnittPerProjekt.set(t.projekt, []);
        t.korning = { ...k, klar: true, text: "", fel: medEjStartade(beslut.text, t.projekt), ...(arTillfalligtFel(e) ? { kanFortsatta: true } : {}) };
      }
      signaleraEfter = true;
    }
  } finally {
    pagaendeKoll.delete(t.projekt);
  }
  if (signaleraEfter) signalera();
}
