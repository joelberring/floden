/*
 * Körs med `npm test`. Fas 2 (Spår C del 2): arbetarkö-besked i `kartapi.ts` och `korning.ts`
 * när en tung öppen beräkning köas till den externa HTTPS-arbetaren (`till_arbetare` / `arbetare_besked`).
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import type { KorSvar, KorningPost, LageIdagKorSvar } from "../karta/kartapi.ts";
import type { ProjektVy } from "../types.ts";
import { korStatusHtml } from "./arbetsyta-html.ts";
import {
  arPagaende,
  arbetareBesked,
  avbrytVantan,
  fortsattVanta,
  STANDARD_ARBETARE_BESKED,
  startaKorning,
  startaLageIdag,
  type KorningApi,
} from "./korning.ts";
import { tillstandFor } from "./tillstand.ts";

function skapaVy(id: string, avsnitt: ProjektVy["avsnitt"], lageIdag: boolean, korningId = `k-${id}`): ProjektVy {
  return {
    id,
    avsnitt,
    rubrik: `${avsnitt}-${id}`,
    korning_id: korningId,
    fore_lager: `${avsnitt}.fore`,
    efter_lager: lageIdag ? null : `${avsnitt}.efter`,
    skillnad_lager: lageIdag ? `${avsnitt}.fore` : `${avsnitt}.skillnad`,
    efter_namn: lageIdag ? "Läget idag" : "Förslag",
    andring: "",
    mattnamn: avsnitt,
    lage_idag: lageIdag,
  };
}

function vantaKlar(t: ReturnType<typeof tillstandFor>, timeoutMs = 1500): Promise<void> {
  if (t.korning?.klar) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      reject(new Error(`Timeout i väntan på klar körning (text=${t.korning?.text ?? "-"})`));
    }, timeoutMs);
    const id = setInterval(() => {
      if (t.korning?.klar) {
        clearInterval(timer);
        clearInterval(id);
        resolve();
      }
    }, 5);
  });
}

test("arbetareBesked tolkar toppnivå och per-fråga-fält och lämnar lokala körningar orörda", () => {
  assert.equal(arbetareBesked(null), null);
  assert.equal(arbetareBesked(undefined), null);
  assert.equal(arbetareBesked({}), null);
  assert.equal(
    arbetareBesked({ lage: "idag", fragor: [{ mall: "vatten", korning: { korning_id: "k1" } }] }),
    null,
  );
  assert.equal(
    arbetareBesked({
      lage: "idag",
      till_arbetare: false,
      arbetare_besked: "Ska inte visas",
      fragor: [{ mall: "vatten", korning: { korning_id: "k1", till_arbetare: false } }],
    }),
    null,
  );

  // Toppnivå med till_arbetare=true utan text använder svensk standardtext.
  assert.equal(
    arbetareBesked({ slug: "s1", till_arbetare: true, fragor: [] }),
    STANDARD_ARBETARE_BESKED,
  );

  // Toppnivå med serverns arbetare_besked.
  assert.equal(
    arbetareBesked({
      slug: "s1",
      till_arbetare: true,
      arbetare_besked: "Köas till extern arbetare.",
      fragor: [],
    }),
    "Köas till extern arbetare.",
  );

  // Per-fråga under `korning` och direkt på frågeposten, med deduplicering.
  assert.equal(
    arbetareBesked({
      lage: "idag",
      fragor: [
        { mall: "vatten", korning: { korning_id: "k1", till_arbetare: true, arbetare_besked: "Arbetare köad." } },
        { mall: "dagsljus", till_arbetare: true, arbetare_besked: "Arbetare köad.", korning: { korning_id: "k2" } },
      ],
    }),
    "Arbetare köad.",
  );
  assert.equal(
    arbetareBesked({
      lage: "idag",
      fragor: [{ mall: "vatten", korning: { korning_id: "k1", arbetare_besked: "Väntar på arbetare." } }],
    }),
    "Väntar på arbetare.",
  );
});

test("kartapi-typerna KorSvar och LageIdagKorSvar tillåter till_arbetare och arbetare_besked", () => {
  const korSvar: KorSvar = {
    slug: "forslag-1",
    till_arbetare: true,
    arbetare_besked: STANDARD_ARBETARE_BESKED,
    fragor: [
      {
        mall: "vatten",
        ref: "r1",
        fraga_id: "f1",
        k9: "",
        k9_nyckel: "",
        analyser: ["vatten.skyfall"],
        paverkansradie_m: {},
        uppskattad_tid_s: 400,
        tid_text: "6 min",
        plan: { jobb: [] },
        till_arbetare: true,
        arbetare_besked: STANDARD_ARBETARE_BESKED,
        korning: {
          korning_id: "k-1",
          till_arbetare: true,
          arbetare_besked: STANDARD_ARBETARE_BESKED,
        },
      },
    ],
  };
  const lageSvar: LageIdagKorSvar = {
    lage: "idag",
    till_arbetare: false,
    fragor: [],
  };
  assert.equal(korSvar.till_arbetare, true);
  assert.equal(lageSvar.till_arbetare, false);
});

test("startaLageIdag visar svenskt arbetarbesked i kö och under körning samt städar när körningen blir klar", async () => {
  const t = tillstandFor("arb-lage-flode");
  t.lageVyer = [];
  let anrop = 0;
  let textUnderKo: string | undefined;
  let beskedUnderKo: string | null | undefined;
  let textUnderKor: string | undefined;

  const api: KorningApi = {
    intervallMs: 5,
    korLageIdag: async () => ({
      lage: "idag",
      till_arbetare: true,
      arbetare_besked: STANDARD_ARBETARE_BESKED,
      fragor: [{ mall: "vatten", korning: { korning_id: "k-arb-1", till_arbetare: true } }],
    }),
    korScenario: async () => ({}),
    lageIdagStatus: async () => {
      anrop += 1;
      if (anrop === 1) {
        return {
          korningar: [{ mall: "vatten", status: { korning_id: "k-arb-1", status: "ko", ko_plats: 1 }, vyer: [] }],
        };
      }
      if (anrop === 2) {
        textUnderKo = t.korning?.text;
        beskedUnderKo = t.korning?.besked;
        return {
          korningar: [
            {
              mall: "vatten",
              status: { korning_id: "k-arb-1", status: "kor", framsteg: { klara: 1, totalt: 2 } },
              vyer: [],
            },
          ],
        };
      }
      if (anrop === 3) {
        textUnderKor = t.korning?.text;
      }
      return {
        korningar: [
          {
            mall: "vatten",
            status: { korning_id: "k-arb-1", status: "klar", framsteg: { klara: 2, totalt: 2 } },
            vyer: [skapaVy("v-arb-1", "vatten", true, "k-arb-1")],
          },
        ],
      };
    },
    scenarioStatus: async () => ({ korningar: [] }),
  };

  await startaLageIdag(t, ["vatten.skyfall"], api);
  assert.equal(arPagaende(t), true);
  await vantaKlar(t);

  assert.match(textUnderKo ?? "", /Väntar i kö hos beräkningsarbetaren/);
  assert.match(textUnderKo ?? "", /skickas till beräkningsarbetaren/);
  assert.equal(beskedUnderKo, STANDARD_ARBETARE_BESKED);

  // Kontrollera att körningspanelens status-HTML renderar ett icke-blockerande statusbesked (inte alert).
  const statusHtml = korStatusHtml({
    pagar: true,
    text: textUnderKo ?? "",
    tillagg: "100-årsregn",
    fel: null,
    kanFortsatta: false,
    varning: null,
    besked: beskedUnderKo,
  });
  assert.match(statusHtml, /role="status"/);
  assert.doesNotMatch(statusHtml, /role="alert"/);
  assert.match(statusHtml, /skickas till beräkningsarbetaren/);

  assert.match(textUnderKor ?? "", /1 av 2 delar klara/);
  assert.match(textUnderKor ?? "", /skickas till beräkningsarbetaren/);

  assert.equal(t.korning?.klar, true);
  assert.equal(t.korning?.fel, null);
  assert.match(t.korning?.text ?? "", /^Klart på/);
  assert.equal(t.korning?.besked ?? null, null);
  assert.deepEqual(t.lageVyer.map((v) => v.id), ["v-arb-1"]);
});

test("startaKorning med perAmne bevarar per-fråga arbetarbesked och Avbryt/Fortsätt vänta behåller beskedet", async () => {
  const t = tillstandFor("arb-scenario-per-amne");
  t.scenario = { slug: "forslag-tungt", namn: "Tungt förslag" };
  let steg = 0;

  const api: KorningApi = {
    intervallMs: 5,
    korLageIdag: async () => ({}),
    korScenario: async (_p, _slug, analyser) => {
      if (analyser.some((a) => a.startsWith("vatten"))) {
        return {
          slug: "forslag-tungt",
          till_arbetare: true,
          arbetare_besked: "Skyfall körs på beräkningsarbetaren.",
          fragor: [{ mall: "vatten", korning: { korning_id: "k-vat-arb" } }],
        };
      }
      return {
        slug: "forslag-tungt",
        fragor: [{ mall: "dagsljus", korning: { korning_id: "k-sol-lok" } }],
      };
    },
    lageIdagStatus: async () => ({ korningar: [] }),
    scenarioStatus: async (): Promise<{ korningar: KorningPost[] }> => {
      steg += 1;
      if (steg <= 2) {
        return {
          korningar: [
            { mall: "vatten", status: { korning_id: "k-vat-arb", status: "ko" }, vyer: [] },
            { mall: "dagsljus", status: { korning_id: "k-sol-lok", status: "kor" }, vyer: [] },
          ],
        };
      }
      return {
        korningar: [
          {
            mall: "vatten",
            status: { korning_id: "k-vat-arb", status: "klar" },
            vyer: [skapaVy("vat-a", "vatten", false, "k-vat-arb")],
          },
          {
            mall: "dagsljus",
            status: { korning_id: "k-sol-lok", status: "klar" },
            vyer: [skapaVy("sol-a", "dagsljus", false, "k-sol-lok")],
          },
        ],
      };
    },
  };

  await startaKorning(t, ["vatten.skyfall", "dagsljus.sol"], api, { perAmne: true });
  assert.match(t.korning?.text ?? "", /Skyfall körs på beräkningsarbetaren\./);
  assert.equal(t.korning?.besked, "Skyfall körs på beräkningsarbetaren.");

  avbrytVantan(t);
  assert.equal(t.korning?.klar, true);
  assert.equal(t.korning?.kanFortsatta, true);

  const ater = await fortsattVanta(t, api);
  assert.equal(ater, true);
  await vantaKlar(t);
  assert.equal(t.korning?.klar, true);
  assert.equal(t.korning?.fel, null);
  assert.deepEqual(
    t.ritVyer.map((v) => v.id),
    ["vat-a", "sol-a"],
  );
});

test("vanlig lokal körning utan till_arbetare visar inget arbetarbesked även vid status='ko'", async () => {
  const t = tillstandFor("arb-lokal-utan");
  let textUnderKo: string | undefined;
  let beskedUnderKo: string | null | undefined;
  let n = 0;

  const api: KorningApi = {
    intervallMs: 5,
    korLageIdag: async () => ({
      lage: "idag",
      till_arbetare: false,
      fragor: [{ mall: "vatten", korning: { korning_id: "k-lok" } }],
    }),
    korScenario: async () => ({}),
    lageIdagStatus: async () => {
      n += 1;
      if (n === 1) {
        return { korningar: [{ mall: "vatten", status: { korning_id: "k-lok", status: "ko", ko_plats: 1 }, vyer: [] }] };
      }
      textUnderKo = t.korning?.text;
      beskedUnderKo = t.korning?.besked;
      return {
        korningar: [
          {
            mall: "vatten",
            status: { korning_id: "k-lok", status: "klar" },
            vyer: [skapaVy("lok-1", "vatten", true, "k-lok")],
          },
        ],
      };
    },
    scenarioStatus: async () => ({ korningar: [] }),
  };

  await startaLageIdag(t, ["vatten.skyfall"], api);
  await vantaKlar(t);
  assert.match(textUnderKo ?? "", /^Beräknar … \(\d+ s\)$/);
  assert.equal(beskedUnderKo, undefined);
});

test("vind i webbläsaren räknas före start, och ett fel där stoppar körningen med besked", async () => {
  const t = tillstandFor("p-vind-klient");
  const ordning: string[] = [];
  let vindText: string | undefined;
  const api: KorningApi = {
    intervallMs: 5,
    forberedVind: async (projekt, slug, analyser, framsteg) => {
      ordning.push(`vind:${projekt}:${String(slug)}:${analyser.join("+")}`);
      framsteg("Räknar vinden på den här datorn: vindriktning 1 av 2 (0°), 50 %");
      vindText = t.korning?.text;
    },
    korLageIdag: async (_p, analyser) => {
      ordning.push(`kor:${analyser.join("+")}`);
      return { lage: "idag", fragor: [{ mall: "luft", korning: { korning_id: "k-luft-1" } }] };
    },
    korScenario: async () => ({}),
    lageIdagStatus: async () => ({
      korningar: [{ mall: "luft", status: { korning_id: "k-luft-1", status: "klar" }, vyer: [skapaVy("v-l", "luft", true, "k-luft-1")] }],
    }),
    scenarioStatus: async () => ({ korningar: [] }),
  };
  await startaLageIdag(t, ["luft.vindkomfort", "vatten.skyfall"], api);
  await vantaKlar(t);
  // Bara luftens analyser går till vindberäkningen, och den kommer före start.
  assert.deepEqual(ordning, ["vind:p-vind-klient:null:luft.vindkomfort", "kor:luft.vindkomfort+vatten.skyfall"]);
  assert.match(vindText ?? "", /vindriktning 1 av 2/);
  assert.equal(t.korning?.fel ?? null, null);

  // Utan luftanalyser anropas den inte.
  ordning.length = 0;
  await startaLageIdag(t, ["vatten.skyfall"], api);
  await vantaKlar(t);
  assert.deepEqual(ordning, ["kor:vatten.skyfall"]);

  // Fel i vindberäkningen: inget startas, och felet säger var det gick snett.
  const t2 = tillstandFor("p-vind-klient-fel");
  let startad = false;
  await startaLageIdag(t2, ["luft.vindkomfort"], {
    ...api,
    forberedVind: async () => {
      throw new Error("Webbläsaren har inte WebGPU.");
    },
    korLageIdag: async () => {
      startad = true;
      return {};
    },
  });
  assert.equal(startad, false);
  assert.equal(t2.korning?.klar, true);
  assert.match(t2.korning?.fel ?? "", /Vinden kunde inte räknas på den här datorn\. .*WebGPU/);
});
