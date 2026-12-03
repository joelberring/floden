# ruff: noqa: E501
"""Mallens ämnesspecifika text: skyfall (R1) samt dagsljus/sol, ekologi och luft (R2).

Allt här är fast text (utan tal ur körningar) som skissmallen, kartorna och kontrollen delar.
Skyfalls texter är oförändrade sedan R1. Beställningen (K30) styr ingressen: syfte, skede och
mottagare. Texten säger aldrig att förvaltningen tar ställning.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Final

from rapport.bestallning import MOTTAGARTEXT
from rapport.sprak import TOMVARDE_SBK, scenarionamn

if TYPE_CHECKING:
    from rapport.skissrapport import Rapport

_TOMVARDE_LAGRAD: Final[dict[str, str]] = {
    "skyfall": (
        "Vitt: mark under teckenförklaringens lägsta klass. Ljusgrått: byggnadernas tak eller "
        "celler utan värde."
    ),
    "dagsljus": (
        "Ljusgrått: byggnadernas tak eller celler utan värde. I skillnadskartan är marken vit "
        "där förändringen är mindre än tröskeln."
    ),
    "ekologi": (
        "Ljusgrått: byggnadernas tak eller celler utan värde. I skillnadskartan är marken vit "
        "där förändringen är mindre än tröskeln."
    ),
    "luft": (
        "Ljusgrått: omgivande bebyggelse eller celler utan trafikberäkning. I skillnadskartan är "
        "marken vit där förändringen är mindre än tröskeln."
    ),
    "buller": (
        "Ljusgrått: byggnadernas tak eller celler utan beräknad ljudnivå. I skillnadskartan är "
        "marken vit där förändringen är mindre än tröskeln."
    ),
}
_TOMVARDE_SBK: Final[dict[str, str]] = {
    "skyfall": TOMVARDE_SBK,
    "dagsljus": (
        "Ljusgrått: tak och ytor utan beräknat värde. I skillnadskartan är marken vit där "
        "förändringen är mindre än tröskelvärdet."
    ),
    "ekologi": (
        "Ljusgrått: tak, byggnader och ytor utan beräknat värde. I skillnadskartan är marken "
        "vit där förändringen är mindre än tröskelvärdet."
    ),
    "luft": (
        "Ljusgrått: byggnader och ytor utanför vägnätet utan beräknad halt. I skillnadskartan "
        "är marken vit där förändringen är mindre än tröskelvärdet."
    ),
    "buller": (
        "Ljusgrått: tak och ytor utan beräknat värde. I skillnadskartan är marken vit där "
        "förändringen är mindre än tröskelvärdet."
    ),
}
EKOLOGI_ENHET: Final[str] = "normaliserad strömtäthet (0-1)"
EKOLOGI_KANSLIGHET_ENHET: Final[str] = "relativ känslighet (0-1)"
"""Strömtätheten saknar fysikalisk enhet (normaliserad 0-1); kartor och bildtexter säger det."""
EKOLOGI_ETIKETT: Final[str] = "potentiell livsmiljö, okänd kvalitet"
TITEL: Final[dict[str, str]] = {
    "skyfall": "Skissunderlag skyfall",
    "dagsljus": "Skissunderlag dagsljus och sol",
    "ekologi": "Skissunderlag ekologi: grön infrastruktur och spridningssamband",
    "luft": "Skissunderlag luft: PM10 mot miljökvalitetsnormen som intervall",
    "buller": "Skissunderlag buller (ej Nord2000-konformt)",
    "samlad": "Samlat skissunderlag",
}


def tomvarde_lagrad(amne: str) -> str:
    return _TOMVARDE_LAGRAD[amne]


def tomvarde_sbk(amne: str) -> str:
    return _TOMVARDE_SBK[amne]


def lage(amne: str, scenario: str) -> str:
    """Scenariots läge i löptext: "före förslaget" (skyfall) eller "i nuläget" (dagsljus)."""
    namn = scenarionamn(scenario)
    if amne == "dagsljus":
        return "i nuläget" if namn == "nuläge" else f"i alternativet {namn}"
    if namn in ("före", "efter"):
        return f"{namn} förslaget"
    return f"i alternativet {namn}"


def kartrubrik(
    amne: str,
    typ: str,
    scenario: str | None,
    fore: str,
    efter: str,
    *,
    roll: str | None = None,
    troskel_m: float | None = None,
) -> str:
    """Kartans rubrik i bilden (ritas av Floden), i klarspråk."""
    if amne == "ekologi":
        if roll == "gyf":
            if typ == "skillnad":
                return f"Skillnad i grönytefaktor (GYF), {scenarionamn(efter)} minus {scenarionamn(fore)}"
            return f"Grönytefaktor (GYF, skiss) {lage(amne, scenario or '')}"
        if roll == "kansighet":
            if typ == "skillnad":
                return (
                    f"Skillnad i känslighet för motstånd, {scenarionamn(efter)} minus "
                    f"{scenarionamn(fore)}"
                )
            return f"Känslighet för motstånd {lage(amne, scenario or '')}"
        if typ == "skillnad":
            return f"Skillnad i strömtäthet (flaskhalsar), {scenarionamn(efter)} minus {scenarionamn(fore)}"
        return f"Strömtäthet (flaskhalsar) {lage(amne, scenario or '')}"
    if amne == "luft":
        if typ == "skillnad":
            return f"Skillnad i kvävedioxidhalt (NO₂, skiss), {scenarionamn(efter)} minus {scenarionamn(fore)}"
        return f"Kvävedioxidhalt längs vägnätet (NO₂, skiss) {lage(amne, scenario or '')}"
    if amne == "buller":
        if typ == "skillnad":
            return (
                f"Skillnad i orienterande ljudnivå LAeq,24h (skiss, ej Nord2000-konformt), "
                f"{scenarionamn(efter)} minus {scenarionamn(fore)}"
            )
        return f"Orienterande ljudnivå LAeq,24h (skiss, ej Nord2000-konformt) {lage(amne, scenario or '')}"
    if amne == "dagsljus":
        if roll == "vsc_fasad":
            return f"Vertikal himmelskomponent på fasad (VSC) {lage(amne, scenario or '')}"
        if roll == "sammanhangande_soltimmar":
            if typ == "skillnad":
                return f"Skillnad i sammanhängande soltimmar, {scenarionamn(efter)} minus {scenarionamn(fore)}"
            return f"Sammanhängande soltimmar på marken {lage(amne, scenario or '')}"
        if roll == "svf":
            if typ == "skillnad":
                return f"Skillnad i himmelsexponering (SVF), {scenarionamn(efter)} minus {scenarionamn(fore)}"
            return f"Himmelsexponering (SVF) på marken {lage(amne, scenario or '')}"
        if roll == "utci_c":
            if typ == "skillnad":
                return f"Skillnad i termisk komfort (UTCI), {scenarionamn(efter)} minus {scenarionamn(fore)}"
            return f"Termisk komfort (UTCI, skiss) {lage(amne, scenario or '')}"
        if typ == "skillnad":
            return f"Skillnad i soltimmar på marken, {scenarionamn(efter)} minus {scenarionamn(fore)}"
        return f"Soltimmar på marken {lage(amne, scenario or '')}"
    if typ == "troskel" and troskel_m is not None:
        from rapport.figurer import formatera_troskel_text

        tr = formatera_troskel_text(troskel_m)
        if fore == efter:
            return f"Översvämmade ytor ≥ {tr} (läget idag)"
        return f"Översvämmade ytor ≥ {tr} ({lage(amne, scenario or efter)})"
    if typ == "skillnad":
        return f"Skillnad i största vattendjup, {scenarionamn(efter)} minus {scenarionamn(fore)}"
    return f"Största vattendjup {lage(amne, scenario or '')}"


def bildtext_lagrad(
    amne: str,
    typ: str,
    j: Mapping[str, Any],
    meta: Mapping[str, Any],
    losare: str,
    korning: str,
    *,
    roll: str | None = None,
    troskel_m: float | None = None,
) -> str:
    """Flodens neutrala bildtext, lagrad i K33 (kontrollen läser den)."""
    vad = {
        "bas": f"före (scenario {j['fore']})",
        "scenario": f"efter (scenario {j['efter']})",
        "skillnad": f"skillnad, efter minus före ({j['efter']} − {j['fore']})",
        "troskel": (
            f"läget idag (scenario {j['efter']})"
            if j["fore"] == j["efter"]
            else f"efter (scenario {j['efter']})"
        ),
    }[typ]
    enhet = meta.get("enhet") or ""
    if amne == "ekologi":
        eff_roll = roll or str(j.get("utdata") or meta.get("roll") or "")
        if eff_roll == "gyf":
            return (
                f"Grönytefaktor (GYF, skiss), {vad}, enhetslös faktor {enhet or '0–1'}. "
                f"Körning {korning}. Norr uppåt; skalstock i kartan. {tomvarde_lagrad(amne)}"
            )
        if eff_roll == "kansighet":
            return (
                f"Känslighet för motstånd för {EKOLOGI_ETIKETT}, {vad}, i {EKOLOGI_KANSLIGHET_ENHET}. "
                "Hög känslighet: ökat spridningsmotstånd i cellen påverkar landskapssambandet mest. "
                f"Körning {korning}. Norr uppåt; skalstock i kartan. {tomvarde_lagrad(amne)}"
            )
        return (
            f"Strömtäthet (flaskhalsar) för {EKOLOGI_ETIKETT}, {vad}, i {EKOLOGI_ENHET}. "
            "Hög strömtäthet: rörelsen genom sambandet är koncentrerad till få passager. "
            f"Körning {korning}. Norr uppåt; skalstock i kartan. {tomvarde_lagrad(amne)}"
        )
    if amne == "luft":
        return (
            f"Skissad kvävedioxidhalt (NO₂) längs studerade väglänkar, {vad}, i {enhet or 'µg/m³'}. "
            f"Körning {korning}. Norr uppåt; skalstock i kartan. {tomvarde_lagrad(amne)}"
        )
    if amne == "buller":
        return (
            f"Orienterande ekvivalent ljudnivå LAeq,24h (skiss, NORD2000_KONFORM = False), {vad}, "
            f"i {enhet or 'dBA'}. Homogen atmosfär i skisskärnan ({losare}). "
            f"Körning {korning}. Norr uppåt; skalstock i kartan. {tomvarde_lagrad(amne)}"
        )
    if amne == "dagsljus":
        eff_roll = roll or str(j.get("utdata") or meta.get("roll") or "")
        if eff_roll == "vsc_fasad":
            return (
                f"Vertikal himmelskomponent (VSC) på fasadpunkter, {vad}, i {enhet or '%'}. "
                f"BRE-klasser (5 %, 15 %, 27 %). Körning {korning}. Norr uppåt; skalstock i kartan. "
                f"{tomvarde_lagrad(amne)}"
            )
        if eff_roll == "sammanhangande_soltimmar":
            return (
                f"Längsta sammanhängande soltid på marken, {vad}, i {enhet} per dygn. "
                f"Körning {korning}. Norr uppåt; skalstock i kartan. {tomvarde_lagrad(amne)}"
            )
        if eff_roll == "svf":
            return (
                f"Himmelsexponering (Sky View Factor, SVF) på marken, {vad}, skala {enhet or '0–1'}. "
                f"Körning {korning}. Norr uppåt; skalstock i kartan. {tomvarde_lagrad(amne)}"
            )
        if eff_roll == "utci_c":
            return (
                f"Termisk komfort (UTCI, skiss) utomhus, {vad}, i {enhet or '°C'}. "
                f"Körning {korning}. Norr uppåt; skalstock i kartan. {tomvarde_lagrad(amne)}"
            )
        return (
            f"Direkt sol på marken, {vad}, i {enhet} per dygn. Dygnssumma: timmar per dygn, medel "
            f"över de valda datumen. Körning {korning}. Norr uppåt; skalstock i kartan. "
            f"{tomvarde_lagrad(amne)}"
        )
    tid = (
        "Statisk fyllning: läget vid regnets slut."
        if losare == "vatten.statisk_fyllning"
        else "Högsta djup per cell under händelsen."
    )
    if typ == "troskel" and troskel_m is not None:
        from rapport.figurer import formatera_troskel_text

        tr = formatera_troskel_text(troskel_m)
        return (
            f"Översvämmade ytor ≥ {tr} över mark (transparent under {tr}), {vad}, i {enhet}. "
            f"{tid} Körning {korning}. Norr uppåt; skalstock i kartan. {tomvarde_lagrad(amne)}"
        )
    return (
        f"Största vattendjup över mark, {vad}, i {enhet}. {tid} Körning {korning}. "
        f"Norr uppåt; skalstock i kartan. {tomvarde_lagrad(amne)}"
    )


_INFINITIV_START: Final[tuple[str, ...]] = (
    "skissa",
    "utreda",
    "bedöma",
    "pröva",
    "undersöka",
    "jämföra",
    "analysera",
    "belysa",
    "kartlägga",
    "kontrollera",
    "visa",
    "granska",
    "beräkna",
    "sålla",
    "ta ",
    "ge ",
    "se ",
    "klargöra",
    "fastställa",
    "stödja",
    "värdera",
    "följa",
    "beskriva",
    "redovisa",
    "utvärdera",
    "verifiera",
    "belysa",
    "avgöra",
)


def _syftesmening(syfte_ra: str, sbk: bool) -> str:
    """Grammatiskt korrekt svensk syftesmening — dubblerar aldrig 'för att skissunderlag'."""
    syfte = " ".join(str(syfte_ra).split()).rstrip(".")
    if not syfte:
        return "Underlaget är ett skissunderlag för tidig sållning." if sbk else "Skissunderlag."
    low = syfte.lower()
    inled_l = syfte[:1].lower() + syfte[1:]
    inled_u = syfte[:1].upper() + syfte[1:]
    if low.startswith("för att "):
        return f"Underlaget är beställt {inled_l}." if sbk else f"Skissunderlag beställt {inled_l}."
    if low.startswith("att "):
        return f"Underlaget är beställt för {inled_l}." if sbk else f"Skissunderlag beställt för {inled_l}."
    forstam = low.split(" ", 1)[0]
    if any(low.startswith(v) for v in _INFINITIV_START) or (
        forstam.endswith("a") and len(forstam) > 3 and forstam not in ("solstudie", "karta", "skala", "yta", "data", "några", "alla", "olika", "stora", "nya")
    ):
        return (
            f"Underlaget är beställt för att {inled_l}."
            if sbk
            else f"Skissunderlag beställt för att {inled_l}."
        )
    return (
        f"Beställningen avser: {inled_u}."
        if sbk
        else f"Beställningen avser: {inled_u}."
    )


def bildtext_sbk(
    amne: str,
    typ: str,
    scenario: str,
    fore: str,
    efter: str,
    korning: str,
    losare: str,
    *,
    roll: str | None = None,
    troskel_m: float | None = None,
) -> str:
    """Bildtexten i språkprofilen sbk (utan figurnummer och utan råa körnings-slugs)."""
    del korning  # körnings-id hör hemma i teknisk spårbarhetsbilaga
    if amne == "ekologi":
        if roll == "gyf":
            vad = f"Grönytefaktor (GYF, skiss) {lage(amne, scenario)}, i skala 0–1."
            return f"{vad} Norr uppåt. {tomvarde_sbk(amne)}"
        if roll == "kansighet":
            if typ == "skillnad":
                vad = (
                    f"Skillnad i känslighet för motstånd, {scenarionamn(efter)} minus "
                    f"{scenarionamn(fore)}, i {EKOLOGI_KANSLIGHET_ENHET}. Rött: högre känslighet, blått: lägre."
                )
            else:
                vad = f"Känslighet för motstånd {lage(amne, scenario)}, i {EKOLOGI_KANSLIGHET_ENHET}."
            return f"{vad} Gäller {EKOLOGI_ETIKETT} för signalarten. Norr uppåt. {tomvarde_sbk(amne)}"
        if typ == "skillnad":
            vad = (
                f"Skillnad i strömtäthet (flaskhalsar), {scenarionamn(efter)} minus "
                f"{scenarionamn(fore)}, i {EKOLOGI_ENHET}. Rött: mer koncentrerad rörelse, blått: mindre."
            )
        else:
            vad = f"Strömtäthet (flaskhalsar) {lage(amne, scenario)}, i {EKOLOGI_ENHET}."
        return f"{vad} Gäller {EKOLOGI_ETIKETT} för signalarten. Norr uppåt. {tomvarde_sbk(amne)}"
    if amne == "luft":
        vad = f"Skissad kvävedioxidhalt (NO₂) {lage(amne, scenario)}, i µg/m³."
        return f"{vad} Avser årsmedelhalt längs studerade väglänkar. Norr uppåt. {tomvarde_sbk(amne)}"
    if amne == "buller":
        vad = (
            f"Orienterande ekvivalent ljudnivå LAeq,24h (skiss, ej Nord2000-konformt) "
            f"{lage(amne, scenario)}, i dBA."
        )
        return f"{vad} Avser beräkning i skissläge utan formell Nord2000-konformitet. Norr uppåt. {tomvarde_sbk(amne)}"
    if amne == "dagsljus":
        if roll == "vsc_fasad":
            vad = (
                f"Vertikal himmelskomponent (VSC) på fasad {lage(amne, scenario)}, i %. "
                "Klassad enligt BRE-gränser (5 %, 15 %, 27 %)."
            )
            return f"{vad} Norr uppåt. {tomvarde_sbk(amne)}"
        if roll == "sammanhangande_soltimmar":
            vad = f"Längsta sammanhängande soltid på marken {lage(amne, scenario)}, i timmar (h) per dygn."
            return f"{vad} Norr uppåt. {tomvarde_sbk(amne)}"
        if roll == "svf":
            vad = f"Himmelsexponering (SVF) på marken {lage(amne, scenario)}, i skala 0–1."
            return f"{vad} Norr uppåt. {tomvarde_sbk(amne)}"
        if roll == "utci_c":
            vad = f"Termisk komfort (UTCI, skiss) {lage(amne, scenario)}, i °C."
            return f"{vad} Norr uppåt. {tomvarde_sbk(amne)}"
        if typ == "skillnad":
            vad = (
                f"Skillnad i direkt sol på marken, {scenarionamn(efter)} minus "
                f"{scenarionamn(fore)}, i timmar (h) per dygn. Blått: färre soltimmar, rött: fler."
            )
        else:
            vad = f"Direkt sol på marken {lage(amne, scenario)}, i timmar (h) per dygn."
        return f"{vad} Dygnssumma: medel över de valda datumen. Norr uppåt. {tomvarde_sbk(amne)}"
    statisk = losare == "vatten.statisk_fyllning"
    tid = (
        "Läget när regnet har slutat (statisk fyllning)."
        if statisk
        else "Det största djupet under regnet."
    )
    if typ == "troskel" and troskel_m is not None:
        from rapport.figurer import formatera_troskel_text

        tr = formatera_troskel_text(troskel_m)
        if fore == efter:
            sc_namn = scenarionamn(scenario)
            lage_txt = f"i läget idag ({sc_namn})" if sc_namn else "i läget idag"
        else:
            lage_txt = lage(amne, scenario)
        vad = (
            f"Översvämmade ytor ≥ {tr} på marken {lage_txt}, i meter (m). "
            f"Ytor under {tr} visas transparenta."
        )
    elif typ == "skillnad":
        vad = (
            f"Skillnad i största vattendjup på marken, {scenarionamn(efter)} minus "
            f"{scenarionamn(fore)} förslaget, i meter (m). Rött: djupare, blått: grundare."
        )
    else:
        vad = f"Största vattendjup på marken {lage(amne, scenario)}, i meter (m)."
    return f"{vad} {tid} Norr uppåt. {tomvarde_sbk(amne)}"


def fragenamn(r: Rapport) -> str:
    """"skyfallsfrågorna", "dagsljus- och solfrågorna" …"""
    if r.amne == "samlad":
        from rapport.samlad import samlad_fragenamn

        return samlad_fragenamn(r)
    if r.amne == "skyfall":
        return "skyfallsfrågorna"
    if r.amne == "ekologi":
        return "ekologifrågorna"
    if r.amne == "luft":
        return "luftfrågorna"
    if r.amne == "buller":
        return "bullerfrågorna"
    prefix = {f[:2] for f in r.fragor}
    if prefix == {"DL"}:
        return "dagsljusfrågorna"
    if prefix == {"SO"}:
        return "solfrågorna"
    return "dagsljus- och solfrågorna"


def amnesnamn(r: Rapport) -> str:
    if r.amne == "samlad":
        from rapport.samlad import samlad_amnesnamn

        return samlad_amnesnamn(r)
    return {
        "skyfall": "Skyfall",
        "dagsljus": "Dagsljus och sol",
        "ekologi": "Ekologi",
        "luft": "Luft",
        "buller": "Buller (skiss)",
    }[r.amne]


def _luft_losare(r: Rapport) -> set[str]:
    return {
        str(a.get("losare", ""))
        for k in r.korningar
        for a in k.get("analyser", ())
        if str(a.get("losare", "")).startswith("luft.")
    }


def ingress(r: Rapport, sbk: bool, demo: bool) -> str:
    """Ingressen. Beställningen (K30) styr: syfte, mottagare och hur urvalet gjordes."""
    if r.amne == "samlad":
        from rapport.samlad import samlad_ingress

        return samlad_ingress(r, sbk, demo)
    b = r.bestallning
    if r.amne == "skyfall" and b is None:
        if sbk:
            text = (
                "Underlaget är en tidig sållning av skyfallsfrågorna för förslaget. Det visar "
                "vilka frågor som behöver utredas vidare och vilket underlag som saknas. "
                "Underlaget prövar inte förslaget mot krav."
            )
            if demo:
                text += " Demokvarteret är påhittat. Inga verkliga data eller byggnader ingår."
        else:
            text = (
                "Skissunderlag för tidig sållning: vilka skyfallsfrågor behöver fördjupas, och "
                "vad saknas för att kunna svara? Underlaget bedömer inte förslaget mot krav."
            )
            if demo:
                text += " Demokvarteret är påhittat; inga verkliga data eller byggnader."
        return text
    namn = fragenamn(r)
    if r.amne == "dagsljus":
        sak = "sol på marken och dagsljus vid fasad före och efter förslaget"
    elif r.amne == "ekologi":
        sak = "grön infrastruktur och spridningssamband för en signalart före och efter förslaget"
    elif r.amne == "luft":
        luft_los = _luft_losare(r)
        if luft_los and "luft.mkn" not in luft_los:
            sak = "3D-spridning av luftföroreningar och/eller vindkomfort på gånghöjd i skissläge"
        else:
            sak = (
                "PM10 mot dygnsnormen för luft som intervall, ur en given timserie och en angiven bakgrund"
            )
    elif r.amne == "buller":
        sak = (
            "orienterande trafikbullernivåer i skissläge (NORD2000_KONFORM = False; "
            "får inte användas för formell riktvärdesprövning)"
        )
    else:
        sak = "skyfall före och efter förslaget"
    if b is None:
        delar = [
            f"Underlaget är en tidig sållning av {namn} för förslaget: {sak}."
            if sbk
            else f"Skissunderlag för tidig sållning av {namn}: {sak}.",
            "Det visar vilka frågor som behöver utredas vidare och vilket underlag som saknas. "
            "Underlaget prövar inte förslaget mot krav.",
        ]
    else:
        roll = MOTTAGARTEXT[b.mottagare_roll]
        delar = [
            _syftesmening(b.syfte, sbk),
            {
                "planhandlaggare": (
                    "Det är skrivet för planhandläggaren: det visar vilka frågor som behöver "
                    "utredas vidare i planarbetet och vilket underlag som saknas."
                ),
                "byggaktor": (
                    "Det är skrivet för byggaktören: det visar vad beräkningen säger om "
                    "förslaget och vilket underlag byggaktören behöver ta fram i det fortsatta "
                    "arbetet."
                ),
                "granskare": (
                    "Det är skrivet för granskaren: varje tal har ett belägg i bilagan, så att "
                    "beräkningen kan följas från karta och tabell till körning och fil."
                ),
            }[b.mottagare_roll],
        ]
        delar.append(_urvalstext(r, roll))
        delar.append("Underlaget prövar inte förslaget mot krav.")
    text = " ".join(delar)
    if demo:
        text += (
            " Demokvarteret är påhittat. Inga verkliga data eller byggnader ingår."
            if sbk
            else " Demokvarteret är påhittat; inga verkliga data eller byggnader."
        )
    return text


def _urvalstext(r: Rapport, roll: str) -> str:
    b = r.bestallning
    assert b is not None
    tot = len(b.urval) + b.utelamnade
    if b.fragor:
        grund = "valda uttryckligen i beställningen"
    elif b.bara_med_underlag:
        grund = "de frågor där beräkningen kan ge underlag helt eller delvis"
    elif b.mottagare_roll != "planhandlaggare":
        grund = f"de frågor som är relevanta för en {roll}"
    elif b.villkor:
        grund = "de frågor som matchar beställningens villkor"
    else:
        grund = "alla frågor i ämnet"
    if b.utelamnade == 0:
        return f"Alla {tot} frågor i frågekatalogen för ämnet ingår ({grund})."
    return (
        f"Underlaget tar upp {len(b.urval)} av {tot} frågor i frågekatalogen: {grund}."
    )


def resultatintro(r: Rapport, sbk: bool, bilref: str) -> str:
    if r.amne == "samlad":
        from rapport.samlad import samlad_resultatintro

        return samlad_resultatintro(r, sbk, bilref)
    har_jfr = any(bool(k.get("jamforelser")) for k in r.korningar)
    if r.amne == "luft":
        luft_los = _luft_losare(r)
        if luft_los and "luft.mkn" not in luft_los:
            if sbk:
                return (
                    "Resultatet redovisas i skissläge för lokal 3D-luftmiljö (luft.halt och/eller "
                    "luft.vindkomfort). Modellerna är en tidig sållning och saknar ännu verifierad "
                    f"validering mot vindtunneldata. Varje tal har ett belägg i {bilref}."
                )
            return (
                "Resultatet avser 3D-skissmodell för luftmiljö (luft.halt / luft.vindkomfort); "
                f"varje tal har ett belägg i {bilref}. Modellen saknar ännu CEDVAL-vindtunnelvalidering."
            )
        if sbk:
            return (
                "Resultatet redovisas som intervall för PM10: antal dygn över gränsen per år, årsmedel och "
                "90,4-percentil, ur en given timserie och en angiven bakgrund. Det finns ingen karta. Talen i "
                "texten är framräknade av Floden ur serien. Varje tal har ett belägg i "
                f"{bilref}. Intervallet är en känslighet för två faktorer, inte en statistisk konfidens."
            )
        return (
            "Resultatet är intervall för PM10 (antal dygn över gränsen, årsmedel och 90,4-percentil) ur en given "
            "timserie och en angiven bakgrund; ingen karta. Talen i texten är ifyllda av Floden ur körningen; "
            f"varje tal har ett belägg i {bilref}. Intervallet är en känslighet, ingen statistisk konfidens."
        )
    if r.amne == "buller":
        if sbk:
            return (
                "Kartorna och tabellerna nedan visar orienterande ekvivalent ljudnivå LAeq,24h och "
                "fasadnivåer i skissläge. Beräkningen har metodstatus skiss (NORD2000_KONFORM = False; "
                f"33/80 godkända i testsvit N). Varje tal har ett belägg i {bilref}."
            )
        return (
            "Kartor och värden avser orienterande ljudnivå LAeq,24h i skissläge (NORD2000_KONFORM = False). "
            f"Talen är ifyllda av Floden ur körningen; varje tal har ett belägg i {bilref}."
        )
    if r.amne == "ekologi":
        if not har_jfr:
            if sbk:
                return (
                    "Kartan nedan visar var rörelsen genom sambandet är koncentrerad (flaskhalsar) "
                    f"i läget idag. Resultatet gäller {EKOLOGI_ETIKETT}, inte verkliga arters förekomst. "
                    f"Talen i texten är framräknade av Floden ur beräkningen. Varje tal har ett belägg i {bilref}."
                )
            return (
                f"Kartan visar strömtäthet (flaskhalsar) i läget idag. Resultatet gäller {EKOLOGI_ETIKETT}. "
                f"Talen i texten är ifyllda av Floden ur körningen; varje tal har ett belägg i {bilref}."
            )
        if sbk:
            return (
                "Kartorna nedan visar var rörelsen genom sambandet är koncentrerad (flaskhalsar) "
                "före och efter förslaget, med samma färgskala, och skillnaden mellan dem. "
                f"Resultatet gäller {EKOLOGI_ETIKETT}, inte verkliga arters förekomst. Talen i "
                f"texten är framräknade av Floden ur beräkningen. Varje tal har ett belägg i {bilref}."
            )
        return (
            "Kartorna visar strömtäthet (flaskhalsar) före och efter förslaget, med samma "
            "färgskala, och skillnaden efter minus före. Resultatet gäller "
            f"{EKOLOGI_ETIKETT}. Talen i texten är ifyllda av Floden ur körningen; varje tal har "
            f"ett belägg i {bilref}."
        )
    if r.amne == "dagsljus":
        if not har_jfr:
            if sbk:
                return (
                    "Kartan nedan visar direkt sol på marken i läget idag. Talen i texten är "
                    f"framräknade av Floden ur beräkningen. Varje tal har ett belägg i {bilref}."
                )
            return (
                "Kartan visar direkt sol på marken (timmar per dygn) i läget idag. Talen i texten "
                f"är ifyllda av Floden ur körningen; varje tal har ett belägg i {bilref}."
            )
        if sbk:
            return (
                "Kartorna nedan visar direkt sol på marken före och efter förslaget, med samma "
                "färgskala, och skillnaden mellan dem. Talen i texten är framräknade av Floden "
                f"ur beräkningen. Varje tal har ett belägg i {bilref}."
            )
        return (
            "Kartorna visar direkt sol på marken (timmar per dygn) före och efter förslaget, med "
            "samma färgskala, och skillnaden efter minus före. Talen i texten är ifyllda av "
            f"Floden ur körningen; varje tal har ett belägg i {bilref}."
        )
    if not har_jfr:
        if sbk:
            return (
                "Kartorna nedan visar det största vattendjupet på marken i läget idag. Talen i "
                f"texten är framräknade av Floden ur beräkningen. Varje tal har ett belägg i {bilref}."
            )
        return (
            "Kartorna visar största vattendjup över mark i läget idag. Talen i texten är ifyllda "
            f"av Floden ur körningen; varje tal har ett belägg i {bilref}."
        )
    if sbk:
        return (
            "Kartorna nedan visar det största vattendjupet på marken före och efter förslaget, "
            "med samma färgskala, och skillnaden mellan dem. Talen i texten är framräknade av "
            f"Floden ur beräkningen. Varje tal har ett belägg i {bilref}."
        )
    return (
        "Kartorna visar största vattendjup över mark före och efter förslaget, med samma "
        "färgskala, och skillnaden efter minus före. Talen i texten är ifyllda av Floden ur "
        f"körningen; varje tal har ett belägg i {bilref}."
    )


def osakerhet(r: Rapport, sbk: bool, bilaga1: str) -> tuple[str, list[str]]:
    """Inledning och punkter under "Metod och osäkerhet" (utöver metodnotis och metodtabell)."""
    if r.amne == "samlad":
        from rapport.samlad import samlad_osakerhet

        return samlad_osakerhet(r, sbk, bilaga1)
    if r.amne == "luft":
        luft_los = _luft_losare(r)
        if luft_los and "luft.mkn" not in luft_los:
            if sbk:
                return "Resultatet ska läsas med följande begränsningar:", [
                    "Metoden är en skiss. 3D-modellen (luft.halt / luft.vindkomfort) saknar ännu "
                    "verifierad validering mot vindtunneldata (CEDVAL).",
                    "Resultatet är inte en statistisk konfidens och kan inte ensamt användas för formell "
                    "prövning av miljökvalitetsnormer.",
                    "Spridningsberäkningen (luft.halt) bygger på förenklad emissionsschablon och fotokemisk "
                    "jämvikt utan dynamisk timvis 3D-NO₂-kemi eller fullständig vägslitage-/resuspensionsmodell.",
                    "Vindkomfort (luft.vindkomfort) klassas enligt NEN 8100 / Lawson LDDC i avsaknad av svensk norm.",
                    f"{bilaga1} anger för varje tal vad det mäter och vilken körning och fil det kommer ur.",
                ]
            return "Begränsningar:", [
                "Metoden är en skiss: 3D-modellen saknar ännu CEDVAL-vindtunnelvalidering.",
                "Resultatet är inte en statistisk konfidens och ersätter inte formell MKN-utredning.",
                "luft.halt använder förenklad fotokemisk jämvikt och emissionsschablon.",
                "luft.vindkomfort använder NEN 8100 / Lawson LDDC utan svensk norm.",
                f"Varje beläggs tidsdefinition och statistik står i {bilaga1}.",
            ]
        if sbk:
            return "Resultatet ska läsas med följande begränsningar:", [
                "Metoden är en skiss. Floden räknar inte fram halten: det lokala haltbidraget är en given "
                "timserie från ett annat verktyg, och Floden har inte granskat serien eller hur den togs fram.",
                "Bakgrunden är ett antagande: en konstant halt som läggs till hela serien. Dess källa ansvarar "
                "den för som angav bakgrunden; Floden prövar den inte.",
                "Intervallet är en känslighet för två faktorer (källstyrka och utspädning) på det lokala "
                "bidraget. Det är inte en statistisk konfidens och täcker inte osäkerheten i serien, "
                "bakgrunden eller vädret.",
                "Antal dygn över gränsen gäller de hela dygn som serien har. En serie som inte är ett helt år "
                "kan inte jämföras med normen för ett år.",
                "Korsar intervallet gränsen kan underlaget varken säga att normen klaras eller att den "
                "överskrids. Frågan behöver då utredas vidare.",
                "Före och efter förslaget kräver två serier från samma externa modell, med samma bakgrund, "
                "samma faktorintervall och samma gräns.",
                f"{bilaga1} anger för varje tal vad det mäter och vilken körning och fil det kommer ur.",
            ]
        return "Begränsningar:", [
            "Metoden är en skiss: haltbidraget är en given extern timserie, inte beräknat av Floden.",
            "Bakgrunden är ett antagande (konstant halt); dess källa prövas inte av Floden.",
            "Intervallet är en känslighet för två faktorer, ingen statistisk konfidens.",
            "Antal dygn över gränsen gäller bara de hela dygn som serien har.",
            "Korsar intervallet gränsen sägs varken att normen klaras eller att den överskrids.",
            "Före och efter kräver två serier från samma externa modell med samma bakgrund, faktorer och gräns.",
            f"Varje beläggs tidsdefinition och statistik står i {bilaga1}.",
        ]
    if r.amne == "ekologi":
        if sbk:
            return "Resultatet ska läsas med följande begränsningar:", [
                f"Markunderlaget (NMD) visar {EKOLOGI_ETIKETT}: det säger inget om skogens ålder, "
                "struktur eller naturvärde och inte om signalarten finns där.",
                "Sambandet räknas för en signalart eller artgrupp med den spridningsförmåga och det "
                "motstånd per markslag som nätverkets källa anger. Där källan saknar sannolikheten p "
                "är det ett antagande i Floden (d50 = tröskel/2).",
                "Intervallet är källbaserat: det går mellan nätverkets tröskelscenarier. Det är "
                "inte en statistisk konfidens och täcker inte osäkerheten i habitatvalet.",
                "Strömtätheten är normaliserad (0-1) och visar flaskhalsar i modellen, inte "
                "barriärer som är mätta i fält. Ändringar under tröskelvärdet markeras inte i kartan.",
                f"{bilaga1} anger för varje tal vad det mäter och vilken körning och fil det kommer ur.",
            ]
        return "Begränsningar:", [
            f"NMD ger {EKOLOGI_ETIKETT}: ålder, struktur och naturvärde saknas; förekomst av arten är okänd.",
            "Signalart, spridningströskel och motstånd per markslag är nätverkets källa; där p saknas "
            "gäller antagandet d50 = tröskel/2.",
            "Intervallet är källbaserat (mellan tröskelscenarier), ingen statistisk konfidens.",
            "Strömtätheten är normaliserad (0-1); flaskhalsar är modellresultat, inte fältmätta barriärer.",
            f"Varje beläggs tidsdefinition och statistik står i {bilaga1}.",
        ]
    if r.amne == "dagsljus":
        if sbk:
            return "Resultatet ska läsas med följande begränsningar:", [
                "Soltimmarna är direkt sol på markytan, som dygnssumma (timmar per dygn, medel "
                "över de valda datumen). Sol vid fönster och på fasad räknas inte.",
                "Dagsljuset är den vertikala himmelskomponenten (VSC) vid fasadpunkter under "
                "mulen himmel. Det är inte dagsljusfaktor i rum. Fasadpunkterna är genererade, "
                "inte verkliga fönster.",
                "Taken är platta på sin höjd. Balkonger, takutsprång och sadeltak ingår inte, "
                "och vegetation ingår inte. Reflekterat ljus ingår inte.",
                "Taken räknas inte som mark när läget före och efter förslaget jämförs.",
                f"{bilaga1} anger för varje tal vad det mäter och vilka punkter eller celler "
                "det gäller.",
            ]
        return "Begränsningar:", [
            "Soltimmar är direkt sol på markytan (dygnssumma, medel över valda datum), inte sol "
            "på fasad eller vid fönster.",
            "VSC är himmelskomponent vid fasadpunkter under mulen CIE-himmel, inte "
            "dagsljusfaktor i rum; fasadpunkterna är inte verkliga fönster.",
            "Platta tak; balkonger, utsprång och vegetation ingår inte; ingen reflektion.",
            "Byggnadernas tak räknas inte som mark i jämförelserna (samma takmask som webben).",
            f"Varje beläggs tidsdefinition och statistik står i {bilaga1}.",
        ]
    if r.amne == "buller":
        if sbk:
            return "Resultatet ska läsas med följande begränsningar:", [
                "Metoden är en skiss och inte Nord2000-konform (NORD2000_KONFORM = False): "
                "endast 33 av 80 referensfall är godkända i testsvit grupp N.",
                "Beräkningen i Rust-kärnan antar homogen atmosfär och upp till en reflexordning "
                "(reflexordning <= 1). Årsmedelviktning enligt VTT-R-02530-06 och Lden saknas.",
                "Detaljerade terrängfall (motvind_terrang, kulle_och_bank) och icke-stödda käll-/skärmtyper "
                "ingår inte eller faller tillbaka till skissapproximation.",
                "Underlaget ger enbart orienterande värden och får inte användas för formell "
                "riktvärdesprövning enligt förordning (2015:216) om trafikbuller vid bostadsbyggnader.",
                f"{bilaga1} anger för varje tal vad det mäter och vilken körning och fil det kommer ur.",
            ]
        return "Begränsningar:", [
            "Metoden är en skiss (NORD2000_KONFORM = False; 33/80 godkända i testsvit grupp N).",
            "Homogen atmosfär i Rust-kärnan, reflexordning <= 1; årsmedel (VTT-R-02530-06) och Lden saknas.",
            "Får inte användas för formell riktvärdesprövning eller detaljdimensionering av bullerskydd.",
            f"Varje beläggs tidsdefinition och statistik står i {bilaga1}.",
        ]
    raise KeyError(r.amne)


__all__ = [
    "EKOLOGI_ENHET",
    "EKOLOGI_KANSLIGHET_ENHET",
    "EKOLOGI_ETIKETT",
    "TITEL",
    "amnesnamn",
    "bildtext_lagrad",
    "bildtext_sbk",
    "fragenamn",
    "ingress",
    "kartrubrik",
    "lage",
    "osakerhet",
    "resultatintro",
    "tomvarde_lagrad",
    "tomvarde_sbk",
]


_KRAV: dict[str, tuple[str, ...]] = {
    "skyfall": (
        "Plan- och bygglagen kräver att bebyggelse lokaliseras till mark som är lämplig med hänsyn "
        "till risken för översvämning. Länsstyrelsen kan upphäva en detaljplan där bebyggelsen "
        "blir olämplig i det avseendet, och frågan behöver därför vara utredd när planen ställs ut.",
        "Länsstyrelsens rekommendationer för hantering av översvämning till följd av skyfall utgår "
        "från ett klimatanpassat hundraårsregn. Ny bebyggelse ska planeras så att den inte tar "
        "skada av ett sådant regn och inte förvärrar läget för omgivningen, och framkomligheten "
        "till och från området ska bedömas.",
        "Kartorna och tabellerna i underlaget redovisar vattendjup i tre klasser. De svarar mot "
        "märkbart vatten, den nivå där räddningstjänstens framkomlighet brukar bedömas och den "
        "nivå där byggnader riskerar skador. Klasserna är hjälpmedel för att läsa resultaten "
        "och inte gränser som är fastställda för planen.",
    ),
    "dagsljus": (
        "Vid planläggning ska bebyggelse utformas med hänsyn till ljusförhållandena, både för de "
        "bostäder som planeras och för dem som redan finns. Boverkets byggregler ställer krav på "
        "tillgång till dagsljus och direkt solljus i bostäder, och de kraven prövas slutligt i "
        "bygglovet och det tekniska samrådet.",
        "I planskedet handlar frågan om förutsättningar: om volymerna lämnar tillräckligt med "
        "himmel och sol för att kraven ska gå att klara, och hur gårdar, lekytor och grannar "
        "påverkas. Underlaget redovisar därför soltimmar på mark och himmelsfaktor på fasad, som "
        "är mått på förutsättningarna och inte på dagsljuset inne i rummen.",
    ),
    "ekologi": (
        "Vid planläggning ska hänsyn tas till natur- och kulturvärden, och miljöbalkens "
        "bestämmelser om skyddade arter och områden gäller oberoende av planen. Staden arbetar "
        "dessutom med grönytefaktor för kvartersmark, som ett sätt att säkra ekosystemtjänster "
        "när marken bebyggs.",
        "I planskedet behöver det framgå vilka livsmiljöer och spridningssamband som berörs och "
        "om förslaget försvagar dem. Underlaget redovisar förändringen i sammanhängande "
        "livsmiljö som ett mått på förutsättningarna. Det ersätter inte en naturvärdesinventering "
        "eller en artskyddsutredning.",
    ),
    "luft": (
        "Miljökvalitetsnormerna för utomhusluft ska följas vid planläggning, och en detaljplan "
        "får inte medverka till att en norm överskrids. Normerna gäller där människor vistas, och "
        "frågan behöver därför vara belyst för gaturum, gårdar och entréer i planen.",
        "I planskedet handlar det om hur bebyggelsens form påverkar ventilationen av gaturummet "
        "och var människor kommer att vistas. Underlaget redovisar beräknade halter som "
        "intervall för givna lägen. Det ersätter inte en spridningsberäkning med fastställda "
        "trafikflöden och bakgrundshalter.",
    ),
    "buller": (
        "Vid planläggning ska bebyggelse lokaliseras till mark som är lämpad med hänsyn till "
        "möjligheterna att förebygga olägenhet för människors hälsa i fråga om omgivningsbuller "
        "(PBL 2 kap. 5 § och förordning 2015:216 om trafikbuller vid bostadsbyggnader).",
        "Flodens bullerberäkning har metodstatus skiss och NORD2000_KONFORM = False. Den ger "
        "orienterande värden för tidig sållning och ersätter inte en konform Nord2000-utredning "
        "eller akustikers bedömning vid detaljplanering.",
    ),
}
_KRAV_SLUT = (
    "Det här är ett skissunderlag. Det prövar inte förslaget mot kraven, utan visar vad "
    "beräkningarna tyder på och vad som behöver utredas innan en sådan prövning kan göras."
)


def krav(r: Rapport) -> tuple[str, ...]:
    """Kapitlet Krav och utgångspunkter (rapportmall v2): vad som ska uppnås, per ämne."""
    if r.amne == "samlad":
        from rapport.samlad import samlad_krav

        return samlad_krav(r)
    return (*_KRAV.get(r.amne, ()), _KRAV_SLUT)


def analysintro(r: Rapport) -> str:
    """Inledningen till kapitlet Analys (rapportmall v2)."""
    del r
    return (
        "Kapitlet går igenom vad resultaten betyder för de frågor som planen behöver kunna "
        "svara på, och var underlaget ännu inte räcker för en bedömning."
    )
