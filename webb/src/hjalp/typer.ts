/* Formen på src/hjalp/data.generated.ts (genereras av tools/generera_hjalp.py ur data/hjalp/*.toml). */
export interface HjalpLank {
  text: string;
  /** Länk till filen på GitHub; null när sökvägen inte finns. */
  href: string | null;
}

export interface HjalpFraga {
  f: string;
  s: string;
}

export type HjalpSteg = "projekt" | "karta" | "rapport" | "installningar" | "mcp";

export interface HjalpAvsnitt {
  id: string;
  rubrik: string;
  steg: string[];
  amne: string[];
  text: string[];
  punkter: string[];
  tips: string[];
  fragor: HjalpFraga[];
  kallor: HjalpLank[];
}

export interface HjalpDel {
  id: string;
  rubrik: string;
  uppdaterad: string;
  ingress: string;
  avsnitt: HjalpAvsnitt[];
}

export interface HjalpData {
  uppdaterad: string;
  kodbas: string;
  metodAntal: { alla: number; skiss: number; rapport: number };
  /** Steg-id → visningsnamn. */
  steg: Record<string, string>;
  /** Ämnes-id → visningsnamn. */
  amnen: Record<string, string>;
  delar: HjalpDel[];
}
