/*
 * 3D-modeller i CAD/BIM-panelen (Steg 2): Rhino `.3dm`, glTF `.glb`/`.gltf`, Wavefront `.obj`
 * och zip (t.ex. `.gltf` med `.bin`), via `webb.modell3d_api`:
 *
 * 1. Filen laddas upp rå (inte base64) till `POST /api/projekt/<id>/cad/3d/las`, som listar
 *    lagren med antal trianglar och ett förslag på roll.
 * 2. Användaren väljer roll per lager (byggnad, terräng, träd, ignorera) och georeferens: filens
 *    egen, angivet origo (E, N, Z) eller skattat ur kontrollpunkter (GeoPackage/GeoJSON med t.ex.
 *    inmätta träd). Rollerna gissas aldrig: förslagen är bara förifyllda val.
 * 3. `POST .../cad/3d/importera` ger samma svar som CAD/BIM-importen; husen läggs i ritlagret och
 *    terrängen och modellen kan hämtas som GeoTIFF och GeoPackage.
 * 4. `POST .../cad/3d/<uppladdning_id>/terrang` gör terrängen till en markyta i förslaget (K9
 *    `markhojd.terrang`) med en skarv där höjden går jämnt över till befintlig mark, och visar
 *    höjdskillnaden mot befintlig mark längs kanten så att en fel Z syns innan den läggs in.
 *
 * Inga WebGL-/Vite-specifika statiska importer, så modulen kan testas direkt i Node (`npm test`).
 */
import { esc } from "../sidor.ts";
import { formatera } from "../tal.ts";
import type { CadImportFeature, CadImportSvar, CadImportUtfall } from "./cadbim.ts";

export const MODELL3D_ACCEPT = ".3dm,.glb,.gltf,.obj,.zip";

export type Roll3d = "byggnad" | "terrang" | "trad" | "ignorera";
export type GeoLage = "fil" | "angiven" | "kontrollpunkter";

export const ROLLER_3D: ReadonlyArray<{ id: Roll3d; namn: string }> = [
  { id: "byggnad", namn: "Byggnad" },
  { id: "terrang", namn: "Terräng" },
  { id: "trad", namn: "Träd" },
  { id: "ignorera", namn: "Ignorera" },
];

export interface Lager3d {
  namn: string;
  trianglar: number;
  forslag: Roll3d | null;
}

export interface Las3dSvar {
  format: string;
  projekt_id: string;
  uppladdning_id: string;
  filnamn: string;
  filtyp: string;
  storlek_byte: number;
  enhet: string;
  georeferens: { ursprung_e_m: number; ursprung_n_m: number; ursprung_z_m: number; kalla: string } | null;
  lager: Lager3d[];
  ej_mesh: Record<string, number>;
  varningar: string[];
  max_byte: number;
}

export interface Import3dRapport {
  georeferens: { ursprung_e_m: number; ursprung_n_m: number; ursprung_z_m: number; kalla: string };
  antal: { byggnader: number; trad: number };
  terrang: {
    upplosning_m: number;
    rader: number;
    kolumner: number;
    tomma_celler: number;
    min_rh2000_m: number | null;
    max_rh2000_m: number | null;
  } | null;
  forskjutningsskattning?: {
    antal_par: number;
    median_avvikelse_m: number;
    p95_avvikelse_m: number;
    max_avvikelse_m: number;
  };
  nedladdningar: { gpkg?: string; terrang?: string };
}

export type Import3dSvar = CadImportSvar & { import3d: Import3dRapport };

/** Höjdskillnad terrängen minus befintlig mark i punkter strax innanför terrängytans kant. */
export interface TerrangKant {
  punkter: number;
  kantpunkter?: number;
  median_m?: number;
  p05_m?: number;
  p95_m?: number;
  max_abs_m?: number;
}

/** Svar från `POST .../cad/3d/<uppladdning_id>/terrang` (`floden-import3d-terrang/v1`). */
export interface TerrangForslagSvar {
  format: string;
  feature: { type: "Feature"; geometry: { type: "Polygon"; coordinates: number[][][] }; properties: Record<string, unknown> };
  cellstorlek_m: number;
  projektets_cellstorlek_m: number | null;
  skarv_m: number;
  z_justering_m: number;
  terrang: { cellstorlek_m: number; celler: number; fyllda_celler: number; area_m2: number; kodad_byte: number };
  kant_fore_justering: TerrangKant;
  kant: TerrangKant;
}

/** Över så här stor medianskillnad längs kanten föreslås en Z-justering. */
export const TERRANG_KANT_VARNING_M = 0.1;

export interface Modell3dTillstand {
  laddar: "" | "las" | "importera" | "terrang";
  fel: string | null;
  las: Las3dSvar | null;
  roller: Record<string, Roll3d>;
  geoLage: GeoLage;
  e: string;
  n: string;
  z: string;
  kpNamn: string;
  takhojd: "max" | "medel";
  upplosning: string;
  minArea: string;
  upp: "z" | "y";
  svar: Import3dSvar | null;
  inlagt: CadImportUtfall | null;
  /** Terrängen i förslaget: skarvens bredd, cellstorlek (tom = projektets) och Z-justering, som text. */
  terrSkarv: string;
  terrCell: string;
  terrJust: string;
  terrSvar: TerrangForslagSvar | null;
  terrInlagd: boolean;
}

export function nyttModell3dTillstand(): Modell3dTillstand {
  return {
    laddar: "",
    fel: null,
    las: null,
    roller: {},
    geoLage: "angiven",
    e: "",
    n: "",
    z: "",
    kpNamn: "",
    takhojd: "max",
    upplosning: "0,5",
    minArea: "2",
    upp: "z",
    svar: null,
    inlagt: null,
    terrSkarv: "10",
    terrCell: "",
    terrJust: "0",
    terrSvar: null,
    terrInlagd: false,
  };
}

export function modell3dLasUrl(projekt: string, filnamn: string): string {
  return `/api/projekt/${encodeURIComponent(projekt)}/cad/3d/las?filnamn=${encodeURIComponent(filnamn)}`;
}

export function modell3dImportUrl(projekt: string): string {
  return `/api/projekt/${encodeURIComponent(projekt)}/cad/3d/importera`;
}

export function modell3dTerrangUrl(projekt: string, uppladdning: string): string {
  return `/api/projekt/${encodeURIComponent(projekt)}/cad/3d/${encodeURIComponent(uppladdning)}/terrang`;
}

/** Kroppen till `POST .../terrang`; kastar `Error` vid tal som inte går att läsa. */
export function byggTerrangKropp(t: Modell3dTillstand): Record<string, number> {
  const kropp: Record<string, number> = {};
  const las = (text: string, namn: string): number | null => {
    if (!text.trim()) return null;
    const v = talEllerNull(text);
    if (v === null) throw new Error(`${namn}: skriv ett tal, till exempel 10.`);
    return v;
  };
  const skarv = las(t.terrSkarv, "Skarvens bredd");
  if (skarv !== null) kropp.skarv_m = skarv;
  const cell = las(t.terrCell, "Cellstorlek");
  if (cell !== null) kropp.cellstorlek_m = cell;
  const just = las(t.terrJust, "Z-justering");
  if (just !== null && just !== 0) kropp.z_justering_m = just;
  return kropp;
}

/** Z-justering som tar bort kantens medianskillnad, eller null när den redan är liten. */
export function foreslagenZJustering(svar: TerrangForslagSvar): number | null {
  const m = svar.kant.median_m;
  if (m === undefined || Math.abs(m) < TERRANG_KANT_VARNING_M) return null;
  return Math.round((svar.z_justering_m - m) * 100) / 100;
}

/** Förifyllda roller ur serverns förslag; lager utan förslag blir `ignorera` (syns i listan). */
export function forvaldaRoller(lager: readonly Lager3d[]): Record<string, Roll3d> {
  const ut: Record<string, Roll3d> = {};
  for (const l of lager) ut[l.namn] = l.forslag ?? "ignorera";
  return ut;
}

/** Tar emot läsningens svar: roller och georeferensläge förifylls. */
export function tillampaLas(t: Modell3dTillstand, las: Las3dSvar): void {
  t.las = las;
  t.roller = forvaldaRoller(las.lager);
  t.svar = null;
  t.inlagt = null;
  t.terrSvar = null;
  t.terrInlagd = false;
  t.fel = null;
  t.geoLage = las.georeferens ? "fil" : "angiven";
}

function talEllerNull(text: string): number | null {
  // Minustecken (U+2212) och tankstreck som formatera() och inklistrad text kan ge.
  const ren = text.trim().replace(/\s+/g, "").replace(/[\u2212\u2013]/g, "-").replace(",", ".");
  if (!ren) return null;
  const v = Number(ren);
  return Number.isFinite(v) ? v : null;
}

/**
 * Bygger kroppen till `POST .../cad/3d/importera`. Kastar `Error` med en begriplig text när
 * något obligatoriskt saknas (inga tysta förval för origo).
 */
export function bygg3dImportKropp(
  t: Modell3dTillstand,
  kontrollpunkter?: { filnamn: string; innehall_base64: string } | null,
): Record<string, unknown> {
  if (!t.las) throw new Error("Välj en 3D-fil först.");
  const roller: Record<string, Roll3d> = {};
  for (const l of t.las.lager) roller[l.namn] = t.roller[l.namn] ?? "ignorera";
  if (Object.values(roller).every((r) => r === "ignorera")) {
    throw new Error("Alla lager är satta till Ignorera; välj minst ett lager med byggnader, terräng eller träd.");
  }
  const georeferens: Record<string, unknown> = { lage: t.geoLage };
  if (t.geoLage === "angiven") {
    const e = talEllerNull(t.e);
    const n = talEllerNull(t.n);
    if (e === null || n === null) throw new Error("Ange origo: E och N i SWEREF 99 18 00 (meter).");
    georeferens.ursprung_e_m = e;
    georeferens.ursprung_n_m = n;
    georeferens.ursprung_z_m = talEllerNull(t.z) ?? 0;
  } else if (t.geoLage === "kontrollpunkter") {
    if (!kontrollpunkter) throw new Error("Välj en fil med kontrollpunkter (GeoPackage eller GeoJSON).");
    const z = talEllerNull(t.z);
    if (z === null) throw new Error("Ange Z (höjdförskjutningen skattas inte ur kontrollpunkterna; 0 om modellen redan är i RH 2000).");
    georeferens.ursprung_z_m = z;
    georeferens.kontrollpunkter = kontrollpunkter;
  } else if (!t.las.georeferens) {
    throw new Error("Filen saknar georeferens: ange origo eller kontrollpunkter.");
  }
  const kropp: Record<string, unknown> = {
    uppladdning_id: t.las.uppladdning_id,
    roller,
    georeferens,
    takhojd: t.takhojd,
    upp: t.upp,
  };
  const upplosning = talEllerNull(t.upplosning);
  if (upplosning !== null) kropp.upplosning_m = upplosning;
  const minArea = talEllerNull(t.minArea);
  if (minArea !== null) kropp.min_area_m2 = minArea;
  return kropp;
}

function mb(byte: number): string {
  return `${formatera(byte / (1024 * 1024), 0)} MB`;
}

function rollSelect(index: number, vald: Roll3d, namn: string): string {
  const alt = ROLLER_3D.map(
    (r) => `<option value="${r.id}"${r.id === vald ? " selected" : ""}>${esc(r.namn)}</option>`,
  ).join("");
  return `<select data-m3d-lager="${index}" aria-label="Roll för lagret ${esc(namn)}">${alt}</select>`;
}

function resultatHtml(t: Modell3dTillstand): string {
  const s = t.svar;
  if (!s) return "";
  const r = s.import3d;
  const g = r.georeferens;
  const fs = r.forskjutningsskattning;
  const terr = r.terrang;
  const rader: string[] = [
    `<li><strong>Inläst:</strong> ${esc(formatera(r.antal.byggnader, 0))} hus, ${esc(formatera(r.antal.trad, 0))} träd${terr ? ", terräng" : ""}</li>`,
    `<li><strong>Origo:</strong> E ${esc(formatera(g.ursprung_e_m, 2))}, N ${esc(formatera(g.ursprung_n_m, 2))}, Z ${esc(formatera(g.ursprung_z_m, 2))} <span class="flode-dampad">(${esc(g.kalla)})</span></li>`,
  ];
  if (fs) {
    rader.push(
      `<li><strong>Kontrollpunkter:</strong> ${esc(formatera(fs.antal_par, 0))} par, avvikelse median ${esc(formatera(fs.median_avvikelse_m, 2))} m, 95 % ${esc(formatera(fs.p95_avvikelse_m, 2))} m, max ${esc(formatera(fs.max_avvikelse_m, 2))} m</li>`,
    );
  }
  if (terr) {
    const spann =
      terr.min_rh2000_m !== null && terr.max_rh2000_m !== null
        ? `, ${esc(formatera(terr.min_rh2000_m, 1))}–${esc(formatera(terr.max_rh2000_m, 1))} m RH 2000`
        : "";
    rader.push(
      `<li><strong>Terräng:</strong> ${esc(formatera(terr.kolumner, 0))} × ${esc(formatera(terr.rader, 0))} celler à ${esc(formatera(terr.upplosning_m, 2))} m${spann}</li>`,
    );
  }
  const lankar: string[] = [];
  if (r.nedladdningar.gpkg) {
    lankar.push(`<a class="flode-knapp liten ar-cadbim-export-lank" href="${esc(r.nedladdningar.gpkg)}" download>Hus och träd <span>.gpkg</span></a>`);
  }
  if (r.nedladdningar.terrang) {
    lankar.push(`<a class="flode-knapp liten ar-cadbim-export-lank" href="${esc(r.nedladdningar.terrang)}" download>Terräng <span>.tif</span></a>`);
  }
  const inlagt = t.inlagt
    ? `<p class="flode-liten">Tillagt i ritlagret: <strong>${esc(formatera(t.inlagt.antalHus, 0))} hus</strong>. Träd läggs inte i ritlagret; hämta dem nedan. Terrängen läggs in i förslaget längre ner.</p>`
    : "";
  const varningar = s.varningar.length
    ? `<ul class="flode-liten flode-dampad ar-gyf-varningar">${s.varningar.map((v) => `<li>${esc(v)}</li>`).join("")}</ul>`
    : "";
  return `
    <ul class="flode-liten ar-m3d-sammanfattning">${rader.join("")}</ul>
    ${inlagt}
    ${lankar.length ? `<div class="ar-cadbim-export-grid">${lankar.join("")}</div>` : ""}
    ${varningar}
    ${terr ? terrangHtml(t) : ""}`;
}

function kantText(k: TerrangKant): string {
  if (!k.punkter || k.median_m === undefined) return "kunde inte jämföras (projektet saknar befintlig mark här)";
  // Under en halv centimeter visas 0,00 och inte −0,00.
  const m = (v: number | undefined): string => (v === undefined ? "–" : formatera(Math.abs(v) < 0.005 ? 0 : v, 2));
  return `median ${m(k.median_m)} m, 5–95 % ${m(k.p05_m)} till ${m(k.p95_m)} m (${formatera(k.punkter, 0)} punkter)`;
}

/** Avsnittet som lägger terrängen i förslaget som markyta med skarv. */
export function terrangHtml(t: Modell3dTillstand): string {
  const upptagen = t.laddar !== "";
  const ts = t.terrSvar;
  const proj = ts?.projektets_cellstorlek_m;
  const status = t.laddar === "terrang" ? `<p class="flode-liten flode-dampad" role="status">Förbereder terrängen …</p>` : "";
  let resultat = "";
  if (ts) {
    const forslag = foreslagenZJustering(ts);
    const justKnapp =
      forslag !== null
        ? `<button type="button" class="flode-knapp liten" id="ar-m3d-tjustera" data-just="${forslag}"${upptagen ? " disabled" : ""}>Justera Z till ${esc(formatera(forslag, 2))} m</button>`
        : "";
    const varning =
      forslag !== null
        ? `<p class="flode-liten flode-ruta varning">Terrängen ligger ${esc(formatera(Math.abs(ts.kant.median_m ?? 0), 2))} m ${(ts.kant.median_m ?? 0) > 0 ? "över" : "under"} befintlig mark längs kanten. Är det inte avsiktligt är modellens Z troligen fel; justera innan du lägger in den.</p>`
        : "";
    resultat = `
      <ul class="flode-liten ar-m3d-sammanfattning">
        <li><strong>Yta:</strong> ${esc(formatera(ts.terrang.area_m2, 0))} m², ${esc(formatera(ts.terrang.celler, 0))} celler à ${esc(formatera(ts.cellstorlek_m, 2))} m${ts.terrang.fyllda_celler ? `, ${esc(formatera(ts.terrang.fyllda_celler, 0))} hål fyllda` : ""}</li>
        <li><strong>Mot befintlig mark vid kanten:</strong> ${esc(kantText(ts.kant))}</li>
        ${ts.z_justering_m ? `<li><strong>Före Z-justering (${esc(formatera(ts.z_justering_m, 2))} m):</strong> ${esc(kantText(ts.kant_fore_justering))}</li>` : ""}
      </ul>
      ${varning}
      ${justKnapp}`;
  }
  const inlagd = t.terrInlagd
    ? `<p class="flode-liten">Terrängen ligger i förslagets lager <strong>Mark</strong>. Befintliga hus står kvar. Granska skarven med skarvkontrollen efter nästa körning.</p>`
    : "";
  return `
    <div class="ar-m3d-terrang" id="ar-m3d-terrang">
      <span class="ar-sektion-rubrik">Terrängen i förslaget</span>
      <p class="flode-liten flode-dampad">Den bearbetade terrängen blir en markyta. Innanför ytans kant går höjden jämnt över från befintlig mark till terrängen på skarvens bredd, så att inget trappsteg eller dike vid kanten fångar vatten.</p>
      <div class="ar-cadbim-ursprung-grid">
        <label class="flode-liten">Skarvens bredd (m)<input id="ar-m3d-tskarv" type="text" inputmode="decimal" value="${esc(t.terrSkarv)}" /></label>
        <label class="flode-liten">Cellstorlek (m)<input id="ar-m3d-tcell" type="text" inputmode="decimal" value="${esc(t.terrCell)}" placeholder="${proj ? esc(formatera(proj, 2)) : "projektets"}" /></label>
        <label class="flode-liten">Z-justering (m)<input id="ar-m3d-tjust" type="text" inputmode="decimal" value="${esc(t.terrJust)}" /></label>
      </div>
      <div class="ar-cadbim-importrad">
        <button type="button" class="flode-knapp liten" id="ar-m3d-tkontroll"${upptagen ? " disabled" : ""}>Jämför med befintlig mark</button>
        <button type="button" class="flode-knapp liten primar" id="ar-m3d-tlagg"${upptagen || t.terrInlagd ? " disabled" : ""}>Lägg in terrängen i förslaget</button>
      </div>
      ${status}${resultat}${inlagd}
    </div>`;
}

/** HTML för 3D-avsnittet i CAD/BIM-panelen. */
export function modell3dHtml(t: Modell3dTillstand): string {
  const upptagen = t.laddar !== "";
  const valjKnapp = `<button type="button" class="flode-knapp liten" id="ar-m3d-valj"${upptagen ? " disabled" : ""}>Välj 3D-modell (.3dm / .glb / .gltf / .obj / .zip)</button>`;
  const intro = `<p class="flode-liten flode-dampad">Detaljerade modeller från Rhino, Revit, SketchUp eller Blender översätts till fotavtryck med takhöjd, ett terrängraster och träd. Du väljer vad varje lager är.</p>`;
  let status = "";
  if (t.laddar === "las") status = `<p class="flode-liten flode-dampad" role="status">Laddar upp och läser lagren …</p>`;
  else if (t.laddar === "importera") status = `<p class="flode-liten flode-dampad" role="status">Översätter modellen …</p>`;
  const fel = t.fel ? `<p class="flode-liten flode-fel" role="alert">${esc(t.fel)}</p>` : "";

  const las = t.las;
  if (!las) {
    return `
      <div class="ar-cadbim-sektion" id="ar-m3d">
        <span class="ar-sektion-rubrik">3D-modell</span>
        ${intro}
        <div class="ar-cadbim-importrad">
          <input type="file" id="ar-m3d-fil" accept="${MODELL3D_ACCEPT}" aria-label="Välj 3D-modell" hidden />
          ${valjKnapp}
        </div>
        ${status}${fel}
      </div>`;
  }

  const lagerRader = las.lager
    .map((l, i) => {
      const vald = t.roller[l.namn] ?? "ignorera";
      const tomt = l.trianglar === 0 ? " ar-m3d-tomt" : "";
      return `<tr class="ar-m3d-rad${tomt}"><td class="ar-m3d-namn" title="${esc(l.namn)}">${esc(l.namn)}</td><td class="ar-m3d-tal">${esc(formatera(l.trianglar, 0))}</td><td>${rollSelect(i, vald, l.namn)}</td></tr>`;
    })
    .join("");
  const ejMesh = Object.entries(las.ej_mesh ?? {});
  const ejMeshHtml = ejMesh.length
    ? `<p class="flode-liten flode-dampad">Inte mesh (läses inte): ${esc(ejMesh.map(([k, v]) => `${k} (${formatera(v, 0)})`).join(", "))}.</p>`
    : "";
  const lasVarningar = las.varningar.length
    ? `<ul class="flode-liten flode-dampad ar-gyf-varningar">${las.varningar.map((v) => `<li>${esc(v)}</li>`).join("")}</ul>`
    : "";

  const radio = (lage: GeoLage, text: string, av = false): string =>
    `<label class="flode-liten"><input type="radio" name="ar-m3d-geo" value="${lage}"${t.geoLage === lage ? " checked" : ""}${av ? " disabled" : ""} /> ${text}</label>`;
  const filGeo = las.georeferens
    ? `Från filen (E ${esc(formatera(las.georeferens.ursprung_e_m, 2))}, N ${esc(formatera(las.georeferens.ursprung_n_m, 2))}, Z ${esc(formatera(las.georeferens.ursprung_z_m, 2))})`
    : "Från filen (saknas i den här filen)";
  const visaOrigo = t.geoLage !== "fil";
  const origo = visaOrigo
    ? `<div class="ar-cadbim-ursprung-grid">
        ${t.geoLage === "angiven" ? `<label class="flode-liten">E (m)<input id="ar-m3d-e" type="text" inputmode="decimal" value="${esc(t.e)}" placeholder="t.ex. 150500" /></label>
        <label class="flode-liten">N (m)<input id="ar-m3d-n" type="text" inputmode="decimal" value="${esc(t.n)}" placeholder="t.ex. 6575957" /></label>` : ""}
        <label class="flode-liten">Z (m)<input id="ar-m3d-z" type="text" inputmode="decimal" value="${esc(t.z)}" placeholder="0" /></label>
      </div>`
    : "";
  const kp =
    t.geoLage === "kontrollpunkter"
      ? `<div class="ar-cadbim-importrad">
          <input type="file" id="ar-m3d-kp" accept=".gpkg,.geojson,.json" aria-label="Välj kontrollpunkter" hidden />
          <button type="button" class="flode-knapp liten" id="ar-m3d-kp-valj"${upptagen ? " disabled" : ""}>${t.kpNamn ? `Kontrollpunkter: ${esc(t.kpNamn)}` : "Välj kontrollpunkter (.gpkg / .geojson)"}</button>
        </div>
        <p class="flode-liten flode-dampad">Modellens träd paras med punkterna för att skatta förskjutningen i plan. Höjden (Z) skattas inte. Granska avvikelserna efteråt.</p>`
      : "";

  const objUpp =
    las.filtyp === "obj"
      ? `<label class="flode-liten">Uppaxel i OBJ-filen
          <select id="ar-m3d-upp"><option value="z"${t.upp === "z" ? " selected" : ""}>Z upp (Rhino, Floden)</option><option value="y"${t.upp === "y" ? " selected" : ""}>Y upp (Blender, SketchUp)</option></select>
        </label>`
      : "";

  return `
    <div class="ar-cadbim-sektion" id="ar-m3d">
      <span class="ar-sektion-rubrik">3D-modell</span>
      <div class="ar-cadbim-importrad">
        <input type="file" id="ar-m3d-fil" accept="${MODELL3D_ACCEPT}" aria-label="Välj 3D-modell" hidden />
        ${valjKnapp}
      </div>
      <p class="flode-liten"><strong>${esc(las.filnamn)}</strong> <span class="flode-dampad">(${esc(las.filtyp)}, ${esc(mb(las.storlek_byte))}, enhet ${esc(las.enhet)}, ${esc(formatera(las.lager.length, 0))} lager)</span></p>
      <details class="flode-detalj inre" open>
        <summary class="flode-liten">Lager och roller</summary>
        <div class="ar-m3d-tabell-ram">
          <table class="ar-m3d-tabell">
            <colgroup><col /><col class="ar-m3d-kol-tal" /><col class="ar-m3d-kol-roll" /></colgroup>
            <thead><tr><th>Lager</th><th class="ar-m3d-tal">Trianglar</th><th>Roll</th></tr></thead>
            <tbody>${lagerRader}</tbody>
          </table>
        </div>
        <p class="flode-liten flode-dampad">Rollerna är förifyllda efter lagrens namn. Kontrollera dem: fönster, balkonger och detaljer ska ignoreras, annars blir fotavtrycken för stora.</p>
      </details>
      ${ejMeshHtml}${lasVarningar}
      <fieldset class="ar-m3d-geo">
        <legend class="flode-liten">Läge i SWEREF 99 18 00 och RH 2000</legend>
        ${radio("fil", filGeo, !las.georeferens)}
        ${radio("angiven", "Ange origo (modellens 0,0,0)")}
        ${radio("kontrollpunkter", "Skatta ur kontrollpunkter")}
        ${origo}
        ${kp}
      </fieldset>
      <div class="ar-m3d-installningar">
          <label class="flode-liten">Takhöjd
            <select id="ar-m3d-takhojd"><option value="max"${t.takhojd === "max" ? " selected" : ""}>Högsta punkt</option><option value="medel"${t.takhojd === "medel" ? " selected" : ""}>Medel av takytor</option></select>
          </label>
          <label class="flode-liten">Terrängens cellstorlek (m)<input id="ar-m3d-upplosning" type="text" inputmode="decimal" value="${esc(t.upplosning)}" /></label>
          <label class="flode-liten">Minsta fotavtryck (m²)<input id="ar-m3d-minarea" type="text" inputmode="decimal" value="${esc(t.minArea)}" /></label>
          ${objUpp}
      </div>
      <button type="button" class="flode-knapp liten primar" id="ar-m3d-importera"${upptagen ? " disabled" : ""}>Importera till ritlagret</button>
      ${status}${fel}
      <div id="ar-m3d-resultat">${resultatHtml(t)}</div>
    </div>`;
}

export interface Modell3dKopplingOpts {
  projekt: string;
  tillstand: Modell3dTillstand;
  rita(): void;
  onImporterat(svar: CadImportSvar): CadImportUtfall;
  signal: AbortSignal;
}

async function filTillBase64(fil: File): Promise<string> {
  const { bytesTillBase64 } = await import("./cadbim.ts");
  return bytesTillBase64(new Uint8Array(await fil.arrayBuffer()));
}

/** Kopplar händelserna för 3D-avsnittet; `behallare` är CAD/BIM-panelens plats. */
export function koppla3dImport(behallare: HTMLElement, opts: Modell3dKopplingOpts): void {
  const t = opts.tillstand;
  let kpFil: File | null = null;
  let seq = 0;

  const lasFil = async (fil: File): Promise<void> => {
    const nr = ++seq;
    t.laddar = "las";
    t.fel = null;
    opts.rita();
    try {
      if (t.las && fil.size > t.las.max_byte) {
        throw new Error(`Filen är ${mb(fil.size)}; största 3D-fil är ${mb(t.las.max_byte)}.`);
      }
      const { lasJson } = await import("../api.ts");
      const svar = await lasJson<Las3dSvar>(modell3dLasUrl(opts.projekt, fil.name), {
        method: "POST",
        headers: { "Content-Type": "application/octet-stream" },
        body: fil,
      });
      if (nr !== seq) return;
      tillampaLas(t, svar);
    } catch (e) {
      if (nr !== seq) return;
      t.fel = e instanceof Error ? e.message : String(e);
    } finally {
      if (nr === seq) {
        t.laddar = "";
        opts.rita();
      }
    }
  };

  const importera = async (): Promise<void> => {
    const nr = ++seq;
    try {
      const kp = t.geoLage === "kontrollpunkter" && kpFil
        ? { filnamn: kpFil.name, innehall_base64: await filTillBase64(kpFil) }
        : null;
      const kropp = bygg3dImportKropp(t, kp);
      t.laddar = "importera";
      t.fel = null;
      opts.rita();
      const { lasJson } = await import("../api.ts");
      const svar = await lasJson<Import3dSvar>(modell3dImportUrl(opts.projekt), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(kropp),
      });
      if (nr !== seq) return;
      t.svar = svar;
      t.terrSvar = null;
      t.terrInlagd = false;
      t.inlagt = opts.onImporterat(svar);
    } catch (e) {
      if (nr !== seq) return;
      t.fel = e instanceof Error ? e.message : String(e);
    } finally {
      if (nr === seq) {
        t.laddar = "";
        opts.rita();
      }
    }
  };

  const terrang = async (laggIn: boolean): Promise<void> => {
    const uppl = t.las?.uppladdning_id;
    if (!uppl || !t.svar) return;
    const nr = ++seq;
    try {
      let svar = t.terrSvar;
      if (!svar) {
        const kropp = byggTerrangKropp(t);
        t.laddar = "terrang";
        t.fel = null;
        opts.rita();
        const { lasJson } = await import("../api.ts");
        svar = await lasJson<TerrangForslagSvar>(modell3dTerrangUrl(opts.projekt, uppl), {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(kropp),
        });
        if (nr !== seq) return;
        t.terrSvar = svar;
      }
      if (laggIn && t.svar) {
        const f = svar.feature as CadImportFeature;
        opts.onImporterat({ ...t.svar, features: [f], geojson: { type: "FeatureCollection", features: [f] } });
        t.terrInlagd = true;
      }
    } catch (e) {
      if (nr !== seq) return;
      t.fel = e instanceof Error ? e.message : String(e);
    } finally {
      if (nr === seq) {
        t.laddar = "";
        opts.rita();
      }
    }
  };

  behallare.addEventListener(
    "click",
    (h) => {
      const m = (h.target as Element).closest<HTMLElement>(
        "#ar-m3d-valj, #ar-m3d-kp-valj, #ar-m3d-importera, #ar-m3d-tkontroll, #ar-m3d-tlagg, #ar-m3d-tjustera",
      );
      if (!m) return;
      if (m.id === "ar-m3d-valj") behallare.querySelector<HTMLInputElement>("#ar-m3d-fil")?.click();
      else if (m.id === "ar-m3d-kp-valj") behallare.querySelector<HTMLInputElement>("#ar-m3d-kp")?.click();
      else if (m.id === "ar-m3d-tkontroll") {
        t.terrSvar = null;
        void terrang(false);
      } else if (m.id === "ar-m3d-tlagg") void terrang(true);
      else if (m.id === "ar-m3d-tjustera") {
        t.terrJust = formatera(Number(m.dataset.just ?? "0"), 2);
        t.terrSvar = null;
        void terrang(false);
      } else void importera();
    },
    { signal: opts.signal },
  );

  behallare.addEventListener(
    "input",
    (h) => {
      const el = h.target as HTMLInputElement;
      if (el.id === "ar-m3d-e") t.e = el.value;
      else if (el.id === "ar-m3d-n") t.n = el.value;
      else if (el.id === "ar-m3d-z") t.z = el.value;
      else if (el.id === "ar-m3d-upplosning") t.upplosning = el.value;
      else if (el.id === "ar-m3d-minarea") t.minArea = el.value;
      else if (el.id === "ar-m3d-tskarv" || el.id === "ar-m3d-tcell" || el.id === "ar-m3d-tjust") {
        if (el.id === "ar-m3d-tskarv") t.terrSkarv = el.value;
        else if (el.id === "ar-m3d-tcell") t.terrCell = el.value;
        else t.terrJust = el.value;
        // Inställningarna ändrades: nästa knapptryck hämtar terrängen på nytt.
        t.terrSvar = null;
      }
    },
    { signal: opts.signal },
  );

  behallare.addEventListener(
    "change",
    (h) => {
      const el = h.target as HTMLInputElement | HTMLSelectElement;
      if (el.id === "ar-m3d-fil" || el.id === "ar-m3d-kp") {
        const inp = el as HTMLInputElement;
        const fil = inp.files?.[0] ?? null;
        inp.value = "";
        if (!fil) return;
        if (el.id === "ar-m3d-fil") void lasFil(fil);
        else {
          kpFil = fil;
          t.kpNamn = fil.name;
          opts.rita();
        }
        return;
      }
      const index = el.getAttribute("data-m3d-lager");
      if (index !== null && t.las) {
        const lager = t.las.lager[Number(index)];
        if (lager) t.roller[lager.namn] = el.value as Roll3d;
        return;
      }
      if (el instanceof HTMLInputElement && el.name === "ar-m3d-geo") {
        t.geoLage = el.value as GeoLage;
        opts.rita();
      } else if (el.id === "ar-m3d-takhojd") t.takhojd = el.value === "medel" ? "medel" : "max";
      else if (el.id === "ar-m3d-upp") t.upp = el.value === "y" ? "y" : "z";
    },
    { signal: opts.signal },
  );
}
