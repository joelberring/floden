export type BboxTuple = [number, number, number, number];

export type PercentilNyckel = "p10" | "p50" | "p90";

export type JamforLage = "svep" | "fore" | "efter" | "differens" | "sidavid";

export type LagerId =
  | "hillshade"
  | "byggnader"
  | "brytlinjer"
  | "sankor"
  | "flodesvagar"
  | "maxdjup"
  | "osakerhet"
  | "differens"
  | "risk"
  | "rutt";

export interface GatusektionSpec {
  namn: string;
  total_bredd_m: number;
  korbana_bredd_m: number;
  gangbana_bredd_m: number;
  kantsten_hojd_m: number;
  tvarfall_korbana_andel: number;
  tvarfall_gangbana_andel: number;
  brunnsavstand_m: number;
}

export interface HalsaSvar {
  status: string;
  version: string;
  kontrakt: {
    manifest: string;
    lapp: string;
    resultat: string;
  };
  epsg: number;
  hojdsystem: string;
  kallor: string[];
  gatusektioner: GatusektionSpec[];
}

export interface OmradeSammanfattning {
  omrade_id: string;
  kod: string;
  namn: string;
  grupp: string;
  beskrivning: string;
  bredd_px: number;
  hojd_px: number;
  upplosning_m: number;
  bbox_3011: BboxTuple;
  bbox_wgs84: BboxTuple;
  standard_regn: {
    intensitet_mm_h: number;
    varaktighet_s: number;
  };
  kallor: string[];
}

export interface OmradenSvar {
  epsg: number;
  hojdsystem: string;
  omraden: OmradeSammanfattning[];
}

export interface GeoJsonFeature<P = Record<string, unknown>> {
  type: "Feature";
  id?: string | number;
  geometry: {
    type: "Point" | "LineString" | "Polygon";
    coordinates: number[] | number[][] | number[][][];
  };
  properties: P;
}

export interface GeoJsonCollection<P = Record<string, unknown>> {
  type: "FeatureCollection";
  features: Array<GeoJsonFeature<P>>;
}

export interface RasterBild {
  png_base64: string;
  data_uri: string;
  bredd_px: number;
  hojd_px: number;
}

export interface HillshadeBild extends RasterBild {
  z_min_rh2000: number;
  z_max_rh2000: number;
}

export interface DjupLagerData extends RasterBild {
  max_djup_m: number;
  medel_djup_m: number;
  oversvammad_area_m2: number;
}

export interface SimuleringDjupData extends DjupLagerData {
  in_m3: number;
  lagrat_m3: number;
  ut_m3: number;
  volymfel_rel: number;
}

export interface DiffLagerData extends RasterBild {
  min_diff_m: number;
  max_diff_m: number;
  max_okning_djup_granne_m?: number;
}

export interface OsakerhetBlock {
  mark_osakerhet_medel_m?: number;
  mark_osakerhet_max_m?: number;
  percentiler: number[];
  antal_scenarier: number;
  max_volymfel_rel: number;
  total_kortid_s: number;
  p10: DjupLagerData;
  p50: DjupLagerData;
  p90: DjupLagerData;
}

export interface OmradeLagerSvar {
  omrade_id: string;
  kod: string;
  namn: string;
  beskrivning: string;
  epsg: number;
  hojdsystem: string;
  bas_recept_sha256: string;
  upplosning_m: number;
  bredd_px: number;
  hojd_px: number;
  bbox_3011: BboxTuple;
  bbox_wgs84: BboxTuple;
  standard_regn: {
    tid_s: number[];
    intensitet_mm_h: number[];
    intensitet_mm_h_medel: number;
    varaktighet_s: number;
  };
  hillshade: HillshadeBild;
  bas_max_djup: DjupLagerData;
  sankor: GeoJsonCollection;
  flodesvagar: GeoJsonCollection;
  brytlinjer: GeoJsonCollection;
  byggnader: GeoJsonCollection;
  osakerhet: OsakerhetBlock;
  gatusektioner: GatusektionSpec[];
  kallor: string[];
}

export interface LappGataPayload {
  gata_id: string;
  mittlinje: Array<[number, number]>;
  sektion: string;
}

export interface LappByggnadPayload {
  byggnad_id: string;
  polygon: Array<[number, number]>;
  entre_rh2000: number;
  entre_punkt: [number, number];
}

export interface LappMagasinPayload {
  magasin_id: string;
  polygon: Array<[number, number]>;
  volym_m3: number;
}

export type RegnTyp = "cds" | "block";

export interface RegnForvalInfo {
  regn_id: string;
  namn: string;
  region: string;
  typ: string;
  aterkomsttid_ar: number;
  klimatfaktor: number;
  varaktighet_min: number;
  tidssteg_min: number;
  toppfaktor: number;
  statistikkalla: string;
  beskrivning: string;
  total_djup_mm: number;
  max_intensitet_mm_h: number;
}

export interface RegnKatalogSvar {
  kontrakt: string;
  standard_aterkomsttider_ar: number[];
  standard_klimatfaktorer: number[];
  forval: RegnForvalInfo[];
}

export interface ForlusterBegaran {
  aktivera: boolean;
  jordart: string;
  grundvatten: "normal" | "hog";
  tjale: boolean;
  initial_mm: number;
}

export interface ForlusterSammanfattning {
  jordart: string;
  grundvatten: string;
  tjale: boolean;
  initial_mm: number;
  brunnar_igensatta_andel: number;
  brutto_regn_mm: number;
  initial_forlust_medel_mm: number;
  infiltration_medel_mm: number;
  netto_avrinning_medel_mm: number;
  effektiv_avrinningskoefficient: number;
}

export interface OppnaPassagePayload {
  passage_id: string;
  typ: "bro" | "trumma" | "port";
  linje: Array<[number, number]>;
  bredd_m: number;
  botten_rh2000?: number | null;
  aktiv: boolean;
}

export interface HojdRattningPayload {
  rattning_id: string;
  polygon: Array<[number, number]>;
  utjamna_fran_rand?: boolean;
  delta_z_m?: number | null;
  ta_bort_byggnad?: boolean;
  aktiv: boolean;
}

export interface GrundmodellRattningPayload {
  rattning_id?: string;
  passager?: OppnaPassagePayload[];
  hojd_rattningar?: HojdRattningPayload[];
}

export interface DikeAtgardPayload {
  atgard_id: string;
  linje: Array<[number, number]>;
  botten_bredd_m: number;
  slantslutning: number;
  djup_m: number;
  aktiv: boolean;
}

export interface VallAtgardPayload {
  atgard_id: string;
  linje: Array<[number, number]>;
  kron_bredd_m: number;
  slantslutning: number;
  hojd_over_mark_m: number;
  aktiv: boolean;
}

export interface GataHojdsattningPayload {
  atgard_id: string;
  linje: Array<[number, number]>;
  bredd_m: number;
  delta_z_m: number;
  tvarfall: number;
  kantsten_hojd_m: number;
  aktiv: boolean;
}

export interface MarkJusteringPayload {
  atgard_id: string;
  polygon: Array<[number, number]>;
  delta_z_m: number;
  aktiv: boolean;
}

export interface ExperimentAtgarderPayload {
  experiment_id?: string;
  diken?: DikeAtgardPayload[];
  vallar?: VallAtgardPayload[];
  gator?: GataHojdsattningPayload[];
  mark_justeringar?: MarkJusteringPayload[];
}

export interface KorBegaran {
  omrade_id: string;
  intensitet_mm_h?: number;
  varaktighet_s?: number;
  regn_id?: string;
  aterkomsttid_ar?: number;
  klimatfaktor?: number;
  varaktighet_min?: number;
  regntyp?: RegnTyp;
  lapp_id?: string;
  landxml?: string;
  gator?: LappGataPayload[];
  byggnader?: LappByggnadPayload[];
  magasin?: LappMagasinPayload[];
  forluster?: ForlusterBegaran;
  grundmodell_rattning?: GrundmodellRattningPayload;
  experiment?: ExperimentAtgarderPayload;
}

export interface RunManifestK0 {
  kontrakt: string;
  modul: string;
  kodversion: string;
  start: string;
  indata: Array<{ roll: string; fil: string; sha256: string }>;
  parametrar: Record<string, unknown>;
  utdata: Array<{ roll: string; fil: string; sha256: string }>;
  matvarden: Record<string, unknown>;
  varningar: string[];
}

export interface KorSvar {
  omrade_id: string;
  lapp_id: string | null;
  har_lapp: boolean;
  epsg: number;
  hojdsystem: string;
  bbox_3011: BboxTuple;
  bbox_wgs84: BboxTuple;
  regn: {
    tid_s: number[];
    intensitet_mm_h: number[];
    regn_id?: string;
    namn?: string;
    total_djup_mm?: number;
    max_intensitet_mm_h?: number;
    klimatfaktor?: number;
    aterkomsttid_ar?: number;
    statistikkalla?: string;
  };
  fore: SimuleringDjupData;
  efter: SimuleringDjupData;
  differens: DiffLagerData;
  efter_hillshade: HillshadeBild;
  efter_lager: {
    sankor: GeoJsonCollection;
    flodesvagar: GeoJsonCollection;
    brytlinjer: GeoJsonCollection;
    byggnader: GeoJsonCollection;
  };
  osakerhet: OsakerhetBlock;
  fordrojningsvolym_m3: number;
  grann_forsamring_volym_m3: number;
  max_okning_djup_granne_m: number;
  nya_drabbade_entreer: Array<{
    entre_id: string;
    fore_max_djup_m: number;
    efter_max_djup_m: number;
    diff_max_djup_m: number;
  }>;
  projekt_entreer: Array<{
    byggnad_id: string;
    entre_rh2000: number;
    max_vattenniva_rh2000: number;
    marginal_m: number;
    overstiger_entre: boolean;
  }>;
  forluster?: ForlusterSammanfattning | null;
  grundmodell_rattning?: {
    antal_aktiva_rattningar: number;
    antal_andrade_celler: number;
  } | null;
  experiment?: {
    antal_aktiva_atgarder: number;
    antal_andrade_celler: number;
    schakt_volym_m3: number;
    fyll_volym_m3: number;
  } | null;
  kortid_s: number;
  manifest: RunManifestK0;
  kallor: string[];
}

export interface RiskBegaran {
  omrade_id: string;
  gransdjup_m: number;
  max_aterkomsttid_ar: number;
  klimatfaktor: number;
  tidshorisont_ar: number;
  varaktighet_min?: number;
  regntyp?: RegnTyp;
  aterkomsttider_ar?: number[];
  jordart?: string;
  grundvatten?: "normal" | "hog";
  tjale?: boolean;
  initial_mm?: number;
}

export interface RiskRasterData extends RasterBild {
  max_sannolikhet: number;
}

export interface RiskStegPost {
  aterkomsttid_ar: number;
  total_djup_mm: number;
  max_djup_m: number;
  area_over_grans_m2: number;
}

export interface RiskSvar {
  omrade_id: string;
  epsg: number;
  hojdsystem: string;
  bbox_3011: BboxTuple;
  bbox_wgs84: BboxTuple;
  gransdjup_m: number;
  max_aterkomsttid_ar: number;
  aterkomsttider_ar: number[];
  klimatfaktor: number;
  tidshorisont_ar: number;
  varaktighet_min: number;
  regntyp: string;
  statistikkalla: string;
  kumulativ_risk_karta: RiskRasterData;
  max_djup_vid_tmax: DjupLagerData;
  sammanfattning: {
    area_over_grans_m2: number;
    andel_over_grans: number;
    max_arlig_sannolikhet: number;
    max_kumulativ_sannolikhet: number;
    min_kritisk_aterkomsttid_ar: number | null;
    max_forvantat_arligt_djup_m: number;
    max_volymfel_rel: number;
    antal_aterkomsttider: number;
  };
  steg: RiskStegPost[];
  kortid_s: number;
  manifest: RunManifestK0;
  kallor: string[];
}

export type RapportTyp =
  | "skyfall_oversikt"
  | "detaljplan_fore_efter"
  | "fastighetsagare"
  | "raddningstjanst"
  | "klimatanpassning";

export type RapportFormat = "html" | "md" | "docx";

export interface RapportBegaran {
  omrade_id: string;
  rapporttyp: RapportTyp;
  format: RapportFormat;
  titel?: string;
  regn_id?: string;
  aterkomsttid_ar?: number;
  klimatfaktor?: number;
  intensitet_mm_h?: number;
  varaktighet_s?: number;
  forluster?: ForlusterBegaran;
}

export interface RapportSvar {
  omrade_id: string;
  rapporttyp: string;
  format: string;
  filnamn: string;
  mime_typ: string;
  innehall_base64: string;
  storlek_bytes: number;
  kontroll_godkand: boolean;
  antal_kontrollerade_tal: number;
  varningar: string[];
  kortid_s: number;
  manifest: RunManifestK0;
  kallor: string[];
}

export type FordonTyp = "slacksbil" | "ambulans" | "storskalig";

export interface RuttBegaran {
  omrade_id: string;
  fordon_typ: FordonTyp;
  gransdjup_m: number;
  max_aterkomsttid_ar: number;
  klimatfaktor: number;
  tidshorisont_ar: number;
  tillat_testvarden: boolean;
}

export interface RuttKantPost {
  kant_id: string;
  kritisk_aterkomsttid_ar: number | null;
  arlig_overskridande_sannolikhet: number;
  kumulativ_sannolikhet: number;
  max_djup_vid_tmax_m: number;
}

export interface RuttSvar {
  omrade_id: string;
  fordon_typ: string;
  gransdjup_m: number;
  max_aterkomsttid_ar: number;
  klimatfaktor: number;
  tidshorisont_ar: number;
  testvarden_anvanda: boolean;
  varning: string;
  antal_kanter_totalt: number;
  antal_kanter_med_risk: number;
  max_kumulativ_kant_sannolikhet: number;
  kanter: RuttKantPost[];
  vagnat_geojson: GeoJsonCollection;
  kortid_s: number;
  manifest: RunManifestK0;
  kallor: string[];
}

export type ModulStatus =
  | "finns_i_demon"
  | "finns_ej_forberaknad"
  | "finns"
  | "under_utveckling";

export interface ModulInfo {
  modul_id: string;
  nr: string;
  namn: string;
  beskrivning: string;
  status: ModulStatus;
  /** Färdig text för statusen; samma text visas överallt. */
  status_text: string;
  finns_i_karnan: boolean;
  analystyper: string[];
  losare?: ModulLosare[];
  kartfarg: string;
}

export interface ModulLosare {
  namn: string;
  visningsnamn: string;
  version: string;
  doman: string;
  beskrivning: string;
  indataroller: string[];
  valfria_indataroller: string[];
  utdataroller: string[];
  radie_m: number | null;
  radie_kalla: "standardparametrar" | "kraver_parametrar";
}

export interface ModulerSvar {
  moduler: ModulInfo[];
}

/* ---------- Projekt (demokvarteret) ---------- */

export interface ProjektMatt {
  namn: string;
  enhet: string;
  decimaler: number;
  varden: Record<string, number>;
}

export interface ProjektRegn {
  kalla: string;
  aterkomsttid_ar: number | null;
  varaktighet_min: number | null;
  klimatfaktor: number | null;
  regn_mm: number;
  text: string;
}

export interface ProjektTeknisk {
  fraga_id: string;
  korning_id: string;
  fraga_fil: string | null;
  losare: Array<{ visningsnamn: string; namn: string; version: string; kodversion: string | null }>;
  jobb: number;
  fran_cache: number;
  korda: number;
  total_tid_s: number;
  koordinatsystem: string;
  manifest: string;
}

export interface ProjektAvsnitt {
  id: string;
  rubrik: string;
  ingress: string;
  kolumner: Array<{ id: string; rubrik: string }>;
  matt: ProjektMatt[];
  regn?: ProjektRegn | null;
  /** Lösarens egna antaganden (takvatten, avtappning), som text. */
  antaganden?: string[];
  teknisk: ProjektTeknisk;
}

export interface ProjektVy {
  id: string;
  avsnitt: string;
  rubrik: string;
  mattnamn: string;
  korning_id: string;
  fore_lager: string | null;
  efter_lager: string | null;
  skillnad_lager: string;
  /** Kontrollraster för slutna områden (vattnet har ingen väg ut) i efter-läget, om det finns. */
  markering_lager?: string | null;
  efter_namn: string;
  /** Vad som ändras i efter-läget (ur scenariofilen). */
  andring: string;
  /** Sant för läget idag (U5a): bara före; `efter_lager` är null och `skillnad_lager` är samma lager som `fore_lager`. */
  lage_idag?: boolean;
}

export interface ProjektSvar {
  id: string;
  namn: string;
  undertitel: string;
  paahittat: boolean;
  paahittat_text: string;
  beskrivning: string;
  andringar: Array<{ id: string; rubrik: string; text: string }>;
  avsnitt: ProjektAvsnitt[];
  vyer: ProjektVy[];
  /** Projektets rapporter (R1), senaste först. Saknas i äldre svar. */
  rapporter?: RapportRad[];
}

/** En rapport i projektets lista: kontrollens utfall och nedladdningsbara filer. */
export interface RapportRad {
  rapport_id: string;
  titel: string;
  projekt: string;
  amne: string;
  niva: number;
  skapad: string;
  antal_pastaenden: number;
  antal_fragor: number;
  korningar: string[];
  kontroll: { godkand: boolean; tid: string | null; antal_fel: number } | null;
  filer: { word?: string | null; pdf?: string | null; pdf_bilaga?: string | null; word_bilaga?: string | null };
  dataklass: string;
}

export interface ProjektListaPost {
  id: string;
  namn: string;
  undertitel: string;
  paahittat: boolean;
  beskrivning: string;
  /** Kontots roll i projektet (bara när inloggning är på). */
  roll?: string;
  /** Falskt för ett projekt ur kontoregistret som ännu saknar beräkningar. */
  finns?: boolean;
  /** Projekt ur kontoregistret: delat med organisationen (organisationsroller ger rätt). */
  organisation_synlig?: boolean;
  /** `projekt` (uttrycklig roll) eller `organisation` (rollen kommer av organisationsrollen). */
  kalla?: string;
  /** Projekt ur kontoregistret: arkiverat (döljs i listan; syns med `?arkiverade=1`). */
  arkiverad?: boolean;
}

export interface ProjektListaSvar {
  projekt: ProjektListaPost[];
}

/* ---------- Nycklar och administration (/konto/nycklar, /konto/admin) ---------- */

export interface NyckelFaltInfo {
  id: string;
  namn: string;
  krav: boolean;
  val: string[];
  /** Texten användaren ser för varje värde i `val` (till exempel inloggningssätten hos Lantmäteriet). */
  val_etiketter?: Record<string, string>;
  /** Förvalt värde när fältet lämnas tomt. */
  standard?: string | null;
}

/** En rad i tabellen "Produkter att beställa på Geotorget" (ur data/lantmateriet/produkter.toml). */
export interface NyckelProdukt {
  roll: string;
  namn: string;
  stac: string;
  anvands_till: string;
  behovs: boolean;
  anmarkning: string;
}

/** Status för en sparad nyckel. Själva nyckeln lämnar aldrig servern efter att den sparats. */
export interface NyckelStatus {
  typ: string;
  namn: string;
  kategori?: "data" | "ai";
  beskrivning: string;
  falt: NyckelFaltInfo[];
  sparad: number | null;
  sparad_datum: string | null;
  slutar_pa: string | null;
  /** Bara för Lantmäteriet: produkterna som ska beställas på Geotorget. */
  produkter?: NyckelProdukt[];
  bestallning_text?: string;
  geotorget_url?: string;
}

export interface NycklarSvar {
  paslagen: boolean;
  orsak: string | null;
  text: string | null;
  typer: NyckelStatus[];
  /** Kontots aktiva/primära AI-leverantör (t.ex. "anthropic", "gemini", "openai"), eller null. */
  primar_ai?: string | null;
  ai_leverantorer?: string[];
}

/** En personlig MCP-token som lista: aldrig själva token, bara namn, datum och fyra sista tecken. */
export interface McpTokenPost {
  id: string;
  namn: string;
  skapad_datum: string | null;
  senast_anvand_datum: string | null;
  slutar_pa: string;
}

export interface McpTokenSvar {
  tokens: McpTokenPost[];
  max: number;
  /** Adressen klienten ska ansluta till, t.ex. https://floden.berring.se/mcp */
  mcp_url: string;
}

/** Svaret på att skapa en token: `token` finns bara i det här svaret och visas en gång. */
export interface NyMcpToken extends McpTokenPost {
  token: string;
}

/** En app som kontot godkänt via OAuth (t.ex. Claude-appen). Aldrig token. */
export interface OauthAnslutning {
  id: string;
  namn: string;
  skapad_datum: string | null;
  senast_anvand_datum: string | null;
}

export interface OauthSvar {
  anslutningar: OauthAnslutning[];
}

export interface AdminProjekt {
  id: string;
  namn: string;
  organisation_id: string;
  organisation: string;
  medlemmar: number;
  oppna_inbjudningar: number;
  /** Projektet är delat med organisationen. Utelämnat av äldre servrar (tolkas som privat). */
  organisation_synlig?: boolean;
  /** Får kontot ändra delningen (projektets utredare och skaparen)? */
  kan_andra_delning?: boolean;
}

export interface AdminMedlem {
  konto_id: string;
  namn: string;
  epost: string | null;
  roll: string;
  kalla: string;
  sparrad: boolean;
}

export interface AdminInbjudan {
  id: string;
  epost: string;
  roll: string;
  skapad: number;
  giltig_till: number;
  status: "oppen" | "anvand" | "utgangen";
}

export interface AdminProjektDetalj {
  projekt: AdminProjekt;
  roller: string[];
  medlemmar: AdminMedlem[];
  inbjudningar: AdminInbjudan[];
}

/** En organisation utföraren får administrera (`GET /konto/admin/organisationer`). */
export interface AdminOrganisation {
  id: string;
  namn: string;
  /** Utförarens egen roll: medlem, ledare, organisationsadmin, agare eller superadmin. */
  din_roll: string;
  far_byta_namn: boolean;
  /** Alla organisationsroller, i stigande ordning. */
  roller: string[];
  /** Rollerna utföraren får bjuda in med och ge (organisationsadmin: bara medlem och ledare). */
  tillatna_roller: string[];
}

export interface AdminOrganisationDetalj {
  organisation: AdminOrganisation;
  roller: string[];
  medlemmar: AdminMedlem[];
  inbjudningar: AdminInbjudan[];
}

/* ---------- Skapa projekt och rapport i webben (K48) ---------- */

export type Rektangel3011 = [number, number, number, number];

export interface GeografiPost {
  ref: string;
  id: string;
  version: string;
  namn: string;
  kommun: string;
  epsg: number;
  karna_3011: Rektangel3011;
  karna_polygon_3011: GeoJSON.Polygon;
  gransen_3011: Rektangel3011;
  gransen_polygon_3011: GeoJSON.Polygon;
  buffert_m: number | null;
  varningar: string[];
  manifest_sha256: string;
  far_skapa_projekt: boolean;
}

export interface GeografierSvar {
  geografier: GeografiPost[];
  far_skapa_projekt: boolean;
  organisationer: Array<{ id: string; namn: string }>;
}

export interface SkapaProjektBegaran {
  geografi: string;
  namn: string;
  avgransning: GeoJSON.Polygon | Rektangel3011;
  organisation_synlig?: boolean;
  organisation?: string;
}

export interface SkapaProjektSvar {
  kontrakt: string;
  projekt_id: string;
  namn: string;
  organisation: string;
  organisation_synlig: boolean;
  geografi: string;
  /** Rektangeln runt avgränsningen: beräkningsrutnätet och bufferten utgår från den. */
  avgransning_3011: Rektangel3011;
  /** `polygon` om avgränsningen är en riktig polygon (den avgör vad som räknas till projektet), annars `rektangel`. */
  avgransning_slag?: "polygon" | "rektangel";
  /** Avgränsningen som GeoJSON (polygonen, eller rektangeln som polygon). */
  avgransning_polygon_3011?: GeoJSON.Polygon;
  roll: string;
  varningar: string[];
  /** Upplysningar som inte är varningar, till exempel hur polygonen räknas. */
  info?: string[];
}

export interface RapportAmne {
  id: string;
  namn: string;
  kan_skapas: boolean;
  forklaring: string | null;
  mall: boolean;
  forval_korning: string | null;
  /** Slag på förvalskörningen: förslag, läget idag, egen eller demo (K48). */
  forval_slag?: KorningSlag | null;
  korningar: RapportKorning[];
  /** För samlad rapport: vilka enskilda ämnen som har klar körning. */
  korbara_amnen?: string[];
}

export interface BullerSparr {
  sparrad: boolean;
  namn: string;
  skal: string;
  nord2000_konform: boolean;
  rapport_sparrad: boolean;
}

export type KorningSlag = "forslag" | "lage_idag" | "egen" | "demo" | "okand";

export interface RapportKorning {
  korning_id: string;
  fraga_id: string;
  skapad: string | null;
  slag?: KorningSlag;
  scenario?: { slug: string; namn: string } | null;
}

export interface RapportUnderlag {
  slag: KorningSlag;
  scenario: { slug: string; namn: string } | null;
  fragor: string[];
  demo: boolean;
}

export interface RapportBestallningBegaran {
  syfte?: string;
  skede?: string;
  mottagare_roll?: string;
}

/** Extern luftindata (timserie i CSV + explicit bakgrundshalt) till `POST /api/projekt/<id>/rapporter`. */
export interface LuftRapportIndata {
  serie_fore_csv: string;
  serie_efter_csv?: string | null;
  bakgrund_ug_m3: number;
  osakerhet_halt_rel?: number;
  osakerhet_bakgrund_ug_m3?: number;
}

/** Valen som följer med när rapporten skapas (K48): körningen, förslaget, frågorna och ev. luftindata/risktröskel. */
export interface RapportVal {
  korning_id?: string;
  korningar?: string[];
  amnen?: string[];
  scenario?: string;
  fragor?: string[];
  luft?: LuftRapportIndata;
  /** Låt en språkmodell skriva löptexten ur påståendena (användarens egen nyckel). */
  ai_resonemang?: boolean;
  /** Valfri skyfallströskel (meter, 0,02–5,00) för extra riskkarta i skyfallsrapporten. */
  skyfall_troskel_m?: number | null;
}

/** Om den inloggade kan låta en språkmodell skriva rapportens löptext, och annars varför inte. */
export interface RapportAiMojlighet {
  tillganglig: boolean;
  leverantor: string;
  skribent: string;
  granskare: string;
  forklaring: string | null;
}

/** Hur det gick med den AI-skrivna löptexten i ett rapportjobb. */
export interface RapportJobbAi {
  begard: boolean;
  status: "vantar" | "skrivet" | "mall";
  kapitel: string[];
  orsak: string | null;
  avvisade?: Record<string, string>;
  skribent?: string;
  granskare?: string;
  tokens?: { in: number; ut: number };
}

export interface RapportJobb {
  kontrakt: string;
  jobb_id: string;
  projekt: string;
  amne: string;
  amnen?: string[];
  korning_id: string;
  korningar?: string[];
  bestallning_id: string;
  underlag?: RapportUnderlag | null;
  skyfall_troskel_m?: number | null;
  status: "ko" | "kor" | "klar" | "fel";
  steg: string | null;
  steg_nr: number;
  steg_totalt: number;
  text: string;
  rapport_id: string | null;
  kontroll: { godkand: boolean; antal_fel: number; exporterad: boolean; fel?: string[] } | null;
  lankar: { pdf: string; word: string; pdf_bilaga?: string; word_bilaga?: string } | null;
  fel: string | null;
  status_url: string;
  ai?: RapportJobbAi | null;
}

/* ---------- Projektinställningar (/konto/projekt/<id>/installningar, /api/projekt/<id>/namn och /radera) ---------- */

export interface InstallningarMedlem {
  konto_id: string;
  namn: string;
  roll: string;
  ar_agare: boolean;
  ar_du: boolean;
  sparrad: boolean;
  /** Bara för den som får ändra medlemmar. */
  epost?: string;
}

export interface ProjektInstallningar {
  projekt: { id: string; namn: string; organisation_id: string; organisation: string; organisation_synlig: boolean; arkiverad: boolean; skapad: number };
  din_roll: string | null;
  din_roll_kalla: string;
  ar_agare: boolean;
  /** Namn, medlemmar och inbjudningar. */
  far_andra: boolean;
  far_andra_delning: boolean;
  /** Arkivera, återställa och radera: projektets ägare och superadmin. */
  far_arkivera_radera: boolean;
  roller: string[];
  medlemmar: InstallningarMedlem[];
  inbjudningar: AdminInbjudan[];
}

export interface RaderaSvar {
  status: string;
  projekt_id: string;
  borttaget: { projektmapp: number; korningar: number; rapporter: number; bestallningar: number; roller: number; inbjudningar: number };
}
