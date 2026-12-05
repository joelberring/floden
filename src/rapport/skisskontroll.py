# ruff: noqa: E501
"""Kontroll inför export av ett skissunderlag (rapportstod.md, tabellen "Kontroll inför export").

Deterministisk: inga modeller, inga uppskattningar. Varje kontroll ger en punkt med id, rubrik,
godkänd och felmeddelanden. **Ett enda fel stoppar exporten** (`rapport.skissexport.ExportStoppad`).

| Punkt | Vad som kontrolleras med dagens data |
| --- | --- |
| `sparbarhet` | Varje belägg hämtas på nytt ur Floden: samma värde (före avrundning), samma sha256 för resultatfil och K0-manifest. Inga siffror utanför platshållare. Kartorna: bildfilen är oförändrad och datan kartan ritades ur (raster, utbredning, byggnader, maskernas källor; `rapport.kartdata`) är densamma i körningen; ritningen i sig jämförs inte. Äldre kartor utan dataavtryck ritas om och jämförs, och godtas annars om bilden, körningens manifest och resultatfilerna mot sina manifest är oförändrade. |
| `scenario` | Jämförelser och påståenden bygger på scenarier med samma analysparametrar (regn, avtappning, takvatten); ingen bedömning mot regel i nivå 1. |
| `mottagare` | Ett påstående gäller en nämnare (hela området på mark, en namngiven mottagare, en körning); områdesbelägg pekar på rapportens mottagare. |
| `matt` | Storhet, tidsdefinition, statistik och enhet finns; platshållarens enhet och avrundning följer belägget; ett maxdjup kallas inte vattennivå, ett största värde inte medelvärde. Luft: ett påstående om att normen klaras eller överskrids kräver att intervallet ligger helt under respektive över högsta antalet dygn; korsar det gränsen stoppas påståendet. |
| `osakerhet` | Antagandena (regn, takvatten, avtappning) finns med; skissmetoder beskrivs inte som verifierade; villkorade påståenden har förutsättning och ansvarig. Luft: serien är extern, bakgrunden ett antagande, intervallet en känslighet och före/efter två serier. |
| `karta` | Teckenförklaring, enhet, tomvärde, norr, skalstock och scenario i bildtexten; före och efter har samma färgskala; filen är oförändrad. |
| `status` | Statusreglerna; varje fråga i rapporten har minst ett påstående; nivå 1 är sållning (inga lämplighets- eller kravformuleringar). |
| `dataskydd` | Rapportens dataklass är `oppet`; inga e-postadresser eller personnummer i texterna. |
| `metodstatus` | Varje lösare som ett belägg kommer ur har sin valideringsstatus i rapporten, oförändrad sedan rapporten skapades, och den syns i dokumentet. |
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from gemensamt.hash import sha256_fil
from rapport.belaggskalla import HELA_OMRADET_NAMN, PROJEKTOMRADE_NAMN, BelaggFel
from rapport.pastaende import (
    Belagg,
    Pastaende,
    PastaendeFel,
    statusfel,
    text_utan_platshallare,
    textfel,
)

if TYPE_CHECKING:
    from rapport.skissrapport import Karta, Rapport, RapportTjanst

PUNKTER: Final[tuple[tuple[str, str], ...]] = (
    ("sparbarhet", "Spåra tal och figurer"),
    ("scenario", "Scenario och regelår"),
    ("mottagare", "Mottagare och nämnare"),
    ("matt", "Mått och tidsstatistik"),
    ("osakerhet", "Osäkerhet"),
    ("karta", "Kartan"),
    ("status", "Status per fråga"),
    ("dataskydd", "Dataskydd"),
    ("metodstatus", "Metodernas valideringsstatus"),
)

_PARAMETERSTAT: Final[tuple[str, ...]] = ("parameter i måttets definition", "parameter (indata)")
"""Beläggens statistik för parametrar i dagsljusmåtten: de gäller alla nämnare."""
_NIVA1_FORBJUDET: Final[tuple[str, ...]] = (
    "uppfyller kravet",
    "uppfyller kraven",
    "klarar kravet",
    "klarar kraven",
    "klarar riktvärdet",
    "är godkänd",
    "godkänns",
    "marken är lämplig",
    "lämplig för bebyggelse",
    "är lämplig",
    "är olämplig",
    "inga risker",
    "ingen risk",
)
_SAKERHETSORD: Final[tuple[str, ...]] = (
    "verifierad",
    "verifierat",
    "säkerställd",
    "säkerställt",
    "bekräftad",
    "bekräftat",
    "validerad",
    "validerat",
)
_PRECISION_FORBJUDET: Final[tuple[str, ...]] = (
    "mycket hög precision",
    "hög numerisk precision",
)
_NIVAORD: Final[re.Pattern[str]] = re.compile(r"\b(vattennivå\w*|vattenyta\w*|nivå\w*)\b", re.I)
_MEDELORD: Final[re.Pattern[str]] = re.compile(r"\b(medel\w*|genomsnitt\w*|i snitt)\b", re.I)
_MAXORD: Final[re.Pattern[str]] = re.compile(r"\b(störst\w*|högst\w*|max\w*)\b", re.I)
_EPOST: Final[re.Pattern[str]] = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_PERSONNR: Final[re.Pattern[str]] = re.compile(r"\b(?:19|20)?\d{6}[-+]\d{4}\b")


def _pid(p: Pastaende) -> str:
    return f"{p.pastaende_id} ({p.fraga_id})"


# ---------------------------------------------------------------------- per påstående


def mattfel(p: Pastaende) -> list[str]:
    fel: list[str] = []
    text = " ".join(text_utan_platshallare(p.text).split())
    for b in p.belagg:
        for falt in ("storhet", "tidsdefinition", "statistik"):
            if not str(getattr(b, falt)).strip():
                fel.append(f"{_pid(p)}: belägget {b.adress} saknar {falt}.")
        if b.upplosning <= 0 or not math.isfinite(b.upplosning):
            fel.append(f"{_pid(p)}: belägget {b.adress} saknar upplösning (precision).")
    if any("vattendjup" in b.storhet for b in p.belagg) and _NIVAORD.search(text):
        ord_ = _NIVAORD.search(text)
        fel.append(
            f"{_pid(p)}: texten säger '{ord_.group(0) if ord_ else ''}' men belägget är ett "
            "vattendjup över markytan, inte en vattennivå i RH 2000."
        )
    stat = " ".join(b.statistik for b in p.belagg)
    if ("största" in stat or "max" in stat) and "medel" not in stat and _MEDELORD.search(text):
        fel.append(f"{_pid(p)}: texten talar om medelvärde, men beläggen är största värden (max).")
    if "medelvärde" in stat and "största" not in stat and _MAXORD.search(text):
        fel.append(f"{_pid(p)}: texten talar om största värde, men belägget är ett medelvärde.")
    fel += dagsljusfel(p, text)
    fel += ekologifel(p, text)
    fel += luftfel(p, text)
    try:
        p.fylld_text()
    except PastaendeFel as exc:
        fel.append(f"{_pid(p)}: {exc}")
    return fel


# "dagsljusfaktor" (även med stor bokstav) om ett VSC-belägg, utom när texten säger att den inte är
# beräknad ("inte dagsljusfaktor", "ingen dagsljusfaktor").
_DF_ORD: Final[re.Pattern[str]] = re.compile(
    r"(?<!inte )(?<!ingen )(?<!Inte )(?<!Ingen )\b(dagsljusfaktor\w*|Dagsljusfaktor\w*|DF)\b"
)
_FASADSOL_ORD: Final[re.Pattern[str]] = re.compile(
    r"\b(sol|soltimmar|solljus)\s+(på|vid|mot|i)\s+(fasad\w*|fönster\w*|rum\w*)", re.I
)
_SAMMANHANGANDE_ORD: Final[re.Pattern[str]] = re.compile(
    r"(?<!inte )(?<!ingen )(?<!saknar )(?<!saknas )(?<!utan )"
    r"(?<!Inte )(?<!Ingen )(?<!Saknar )(?<!Saknas )(?<!Utan )\bsammanhängande\b",
    re.I,
)
_VERKLIGA_FONSTER: Final[re.Pattern[str]] = re.compile(
    r"\b(grannens|grannarnas|bostadens|lägenhetens)\s+fönster", re.I
)


def dagsljusfel(p: Pastaende, text: str) -> list[str]:
    """Mått och tidsstatistik för dagsljus: VSC är ingen dagsljusfaktor, soltimmar gäller marken
    och är en summa (inte sammanhängande tid), fasadpunkter är inga verkliga fönster."""
    fel: list[str] = []
    norm = " ".join(text.split())
    vsc = any(b.matt.startswith("vsc:") for b in p.belagg)
    sol = any(b.losare == "dagsljus.soltimmar_mark" and "soltim" in b.matt for b in p.belagg)
    if vsc and (m := _DF_ORD.search(norm)):
        fel.append(
            f"{_pid(p)}: texten säger '{m.group(0)}' men belägget är vertikal himmelskomponent "
            "(VSC) vid fasadpunkt, inte dagsljusfaktor i rum."
        )
    if vsc and (m := _VERKLIGA_FONSTER.search(norm)):
        fel.append(
            f"{_pid(p)}: texten säger '{m.group(0)}' men fasadpunkterna är genererade punkter, "
            "inte verkliga fönster."
        )
    if sol and (m := _FASADSOL_ORD.search(norm)):
        fel.append(
            f"{_pid(p)}: texten säger '{m.group(0)}' men soltimmarna gäller markytan, inte "
            "fasad eller fönster."
        )
    if sol and _SAMMANHANGANDE_ORD.search(norm):
        fel.append(
            f"{_pid(p)}: soltimmarna är en summa per dygn, inte sammanhängande tid."
        )
    return fel


_LIVSMILJO: Final[re.Pattern[str]] = re.compile(r"(?<!potentiell )(?<!Potentiell )\blivsmilj\w*", re.I)
_EKO_FORBJUDET: Final[tuple[str, ...]] = (
    "arten förekommer",
    "arterna förekommer",
    "arten finns",
    "arterna finns",
    "häckar i",
    "livskraftig",
    "livskraftiga",
    "hög kvalitet",
    "god kvalitet",
    "högt naturvärde",
    "värdefull livsmiljö",
    "säkrar spridningen",
    "säkrat samband",
    "sambandet är säkrat",
    "sambandet bevaras",
)


_EKO_BORTTAGNING: Final[re.Pattern[str]] = re.compile(
    r"\b(tas bort|tas ned|tagits bort|avverkas|fälls|försvinner|går förlorad\w*|förloras|kopplas bort|"
    r"kapas|bryts|isoleras|kopplar ihop|kopplas ihop|förbinder)\b|\bdungen\b",
    re.I,
)
_EKO_KONTAKTMATT: Final[re.Pattern[str]] = re.compile(r"\.(eca_m2|pc|delta_eca_m2|delta_eca_procent|delta_pc)$")
_EKO_ALTERNATIV: Final[re.Pattern[str]] = re.compile(r"\balternativ\w* (väg|vägar|passage\w*|förbindelse\w*)\b|\bomväg\w*", re.I)


def ekologifel(p: Pastaende, text: str) -> list[str]:
    """Ekologi (skiss): NMD ger potentiell livsmiljö med okänd kvalitet; inget om verklig förekomst."""
    if not any(b.losare == "ekologi.konnektivitet" for b in p.belagg):
        return []
    fel: list[str] = []
    norm = " ".join(text.split())
    if m := _LIVSMILJO.search(norm):
        fel.append(
            f"{_pid(p)}: texten säger '{m.group(0)}' om ett habitat ur NMD. Skriv 'potentiell "
            "livsmiljö, okänd kvalitet': NMD säger inget om ålder, struktur eller naturvärde."
        )
    low = norm.lower()
    for fras in _EKO_FORBJUDET:
        if fras in low:
            fel.append(
                f"{_pid(p)}: '{fras}' är en slutsats om verklig förekomst eller kvalitet. "
                "Beräkningen visar potentiell livsmiljö och en modell för spridning, inte arternas förekomst."
            )
    fel += _borttagningsfel(p, norm)
    return fel


_NORMORD: Final[str] = r"(?:mkn|miljökvalitetsnorm\w*|normen|normerna|dygnsnormen|årsnormen|gränsvärde\w*|mkn-gräns\w*)"
_KLARAR_VERB: Final[str] = r"(?:klarar|klaras|klarade|uppfyller|uppfylls|innehålls|underskrider|underskrids|understiger)"
_OVERSKRIDER_VERB: Final[str] = r"(?:överskrider|överskrids|överskred|överstiger|överträder|överträds|bryter mot)"
_LUFT_PAASTAENDE: Final[re.Pattern[str]] = re.compile(
    rf"\b({_KLARAR_VERB}|{_OVERSKRIDER_VERB})\b", re.I
)
_LUFT_NEGATION: Final[re.Pattern[str]] = re.compile(r"\b(inte|ej|icke|aldrig|knappast)\b", re.I)
_LUFT_FORBEHALL: Final[re.Pattern[str]] = re.compile(
    r"\b(om|huruvida|ifall|vare sig|varken|oklart|oavgjort|avgör\w*|prövas|prövar|bör prövas|ska prövas|kan ingen säga|går inte att säga|"
    r"kan inte (?:säga|avgöra|bedöma)|går inte att (?:säga|avgöra|bedöma))\b",
    re.I,
)
_LUFT_BERAKNAT: Final[re.Pattern[str]] = re.compile(
    r"\b(?:beräkna[dt]\w*|framräkna[dt]\w*|modellera[dt]\w*)\s+(?:(?:den|det|de|en|ett)\s+)?(?:lokal\w*\s+)?(?:halt\w*|spridning\w*)\b|"
    r"\b(?:halt\w*|spridning\w*|haltbidrag\w*)\s+(?:(?:skulle\s+kunna|kan|skulle)\s+(?:ha\s+)?|(?:är|har)\s+)?(?:beräkna[dt]\w*|beräknas|beräknats|framräkna[dt]\w*|framräknas|framräknats|modellera[dt]\w*|modelleras|modellerats)\b|"
    r"\bfloden\s+(?:(?:skulle\s+kunna|kan|skulle)\s+(?:ha\s+)?|har\s+)?(?:beräkna|beräknat|beräknar|beräknade|framräkna|framräknat|framräknar|framräknade|räkna|räknat|räknar|räknade|modellera|modellerat|modellerar|modellerade)\s+(?:ut\s+|fram\s+)?(?:(?:den|det|de|en|ett)\s+)?(?:lokal\w*\s+)?(?:halt\w*|spridning\w*|haltbidrag\w*)\b",
    re.I,
)
_LUFT_EXTERN: Final[re.Pattern[str]] = re.compile(
    r"\b(extern\w*|given\w*|utanför floden|annat verktyg|annan modell)\b", re.I
)
_LUFT_NEG_FORE: Final[re.Pattern[str]] = re.compile(
    r"(?:\b(?:inte|ej|icke|aldrig|knappast|ingen|inget|inga|knappt|varken)\b|\butan\s+att\b)"
    r"(?:(?!\b(?:och|men|utan)\b)[^,;.]){0,60}$",
    re.I,
)
_LUFT_INTE_FLODEN: Final[re.Pattern[str]] = re.compile(
    r"\b(?:inte|ej|icke)\s+(?:av|i|från|med|hos)\s+floden\b", re.I
)
_LUFT_FLODEN_SUBJ: Final[re.Pattern[str]] = re.compile(r"^\s*floden\b", re.I)
_LUFT_FLODEN_POSS_FORE: Final[re.Pattern[str]] = re.compile(
    r"\bflodens\s+(?:lokal\w*\s+)?$", re.I
)
_LUFT_FLODEN_PREP: Final[re.Pattern[str]] = re.compile(
    r"\b(?:av|i|med|genom|hos)\s+(?:hjälp\s+av\s+)?floden\b", re.I
)
_KONFIDENS_RE: Final[re.Pattern[str]] = re.compile(r"\bkonfidens\w*", re.I)


def _ar_positiv_floden_attribution(mening: str, m: re.Match[str]) -> bool:
    if _LUFT_FLODEN_SUBJ.match(m.group(0)):
        return True
    if _LUFT_FLODEN_POSS_FORE.search(mening[: m.start()]):
        return True
    # Avgränsa till samma sats (mellan komman/semikolon runt träffen)
    klaus_start = max(mening.rfind(",", 0, m.start()), mening.rfind(";", 0, m.start())) + 1
    c_end = mening.find(",", m.end())
    s_end = mening.find(";", m.end())
    slut = [i for i in (c_end, s_end) if i != -1]
    klaus_slut = min(slut) if slut else len(mening)
    klaus = mening[klaus_start:klaus_slut]
    for fm in _LUFT_FLODEN_PREP.finditer(klaus):
        if not _LUFT_NEG_FORE.search(klaus[: fm.start()]):
            return True
    return False


def _meningar(text: str) -> list[str]:
    samlat = re.sub(r"\s+", " ", text).strip()
    if not samlat:
        return []
    return [m.strip() for m in re.split(r"(?<=[.!?])\s+", samlat) if m.strip()]


def luftfel(p: Pastaende, text: str) -> list[str]:
    """Luft (skiss): MKN-intervallet är en känslighet för två faktorer ur en given serie och en antagen bakgrund.

    Ett påstående om att normen klaras eller överskrids kräver att intervallet (lägst, högst och högsta tillåtna
    antal dygn, alla tre som belägg i påståendet) ligger helt under respektive helt över gränsen och att texten
    säger att det gäller i intervallet. Korsar intervallet gränsen stoppas påståendet. Haltbidraget är en given
    serie: texten får inte säga att Floden har beräknat halten eller spridningen, och intervallet är ingen konfidens."""
    if not any(b.losare == "luft.mkn" for b in p.belagg):
        return []
    from rapport.luftbelagg import intervallrelation

    fel: list[str] = []
    ren = text_utan_platshallare(text)
    meningar = _meningar(ren)
    for mening in meningar:
        for m in _LUFT_BERAKNAT.finditer(mening):
            if _LUFT_NEG_FORE.search(mening[: m.start()]):
                continue
            if not _ar_positiv_floden_attribution(mening, m) and (
                _LUFT_EXTERN.search(mening) or _LUFT_INTE_FLODEN.search(mening)
            ):
                continue
            fel.append(
                f"{_pid(p)}: texten säger '{m.group(0)}', men det lokala haltbidraget är en given timserie som "
                "har räknats fram utanför Floden. Floden har inte beräknat halten eller spridningen."
            )
            break
    konfidens_fel = False
    for mening in meningar:
        for klaus in re.split(r"[,;:]", mening):
            for km in _KONFIDENS_RE.finditer(klaus):
                if not _LUFT_NEG_FORE.search(klaus[: km.start()]):
                    fel.append(
                        f"{_pid(p)}: intervallet är en känslighet för två faktorer, inte en statistisk konfidens. "
                        "Skriv att det inte är en konfidens, eller använd ordet känslighet."
                    )
                    konfidens_fel = True
                    break
            if konfidens_fel:
                break
        if konfidens_fel:
            break
    relation = intervallrelation(p.belagg)
    for mening in meningar:
        if not re.search(_NORMORD, mening, re.I):
            continue
        verb = _LUFT_PAASTAENDE.search(mening)
        if verb is None or _LUFT_FORBEHALL.search(mening):
            continue
        negerad = bool(_LUFT_NEGATION.search(mening))
        klarar_verb = re.fullmatch(_KLARAR_VERB, verb.group(1), re.I) is not None
        pastar = "klarar" if klarar_verb != negerad else "overskrids"
        pastar_text = "att normen klaras" if pastar == "klarar" else "att normen överskrids"
        if re.search(r"årsmedel|årsnorm", mening, re.I):
            fel.append(
                f"{_pid(p)}: '{mening}' jämför årsmedel mot en norm, men körningen har ingen gräns för årsmedel "
                "(luft.mkn prövar dygnsgränsen och högsta antal dygn). Skriv årsmedlet som ett intervall utan jämförelse."
            )
            continue
        luft = relation
        if not luft or any(v is None for v in luft.values()):
            fel.append(
                f"{_pid(p)}: texten säger {pastar_text}, men påståendets belägg visar inte intervallet mot högsta "
                "antalet dygn (lägst och högst antal dygn samt högsta tillåtna antal behövs som belägg)."
            )
            continue
        korsar = sorted(f"{a}/{s}" for (a, s), v in luft.items() if v == "korsar")
        if korsar:
            fel.append(
                f"{_pid(p)}: texten säger {pastar_text}, men intervallet korsar gränsen för {', '.join(korsar)}: "
                "antal dygn över gränsen ligger både under och över högsta antalet i intervallet. Skriv att "
                "underlaget varken kan säga att normen klaras eller att den överskrids, och att frågan behöver utredas vidare."
            )
            continue
        motsatt = sorted(
            f"{a}/{s}" for (a, s), v in luft.items() if v == ("over" if pastar == "klarar" else "under")
        )
        if motsatt:
            fel.append(
                f"{_pid(p)}: texten säger {pastar_text}, men beläggen för {', '.join(motsatt)} visar motsatsen "
                "(intervallet ligger helt på andra sidan om högsta antalet dygn)."
            )
            continue
        if not re.search(r"intervall", ren, re.I):
            fel.append(
                f"{_pid(p)}: texten säger {pastar_text} utan att säga att det gäller i hela intervallet (givet "
                "bakgrunden och den givna serien). Skriv det, eller skriv bara hur intervallet förhåller sig "
                "till högsta antalet dygn."
            )
    return fel


def _borttagningsfel(p: Pastaende, text: str) -> list[str]:
    """Kontrollfallet i `docs/utredningar-stockholm/ekologi.md`: en dunge tas bort och underlaget är en habitatkarta.

    Ett påstående om vad som händer när ett habitat tas bort eller en förbindelse bryts kräver
    kontakten (ECA eller PC) före och efter, eller en jämförelse av dem, och att en alternativ väg
    redovisas (finns den inte i underlaget ska texten säga det). Med bara habitatkartan
    (fläckar och area) får påståendet säga att planen berör ett modellerat samband."""
    m = _EKO_BORTTAGNING.search(text_utan_platshallare(text))
    if m is None:
        return []
    kontakt = [b for b in p.belagg if _EKO_KONTAKTMATT.search(b.adress)]
    fore_efter = any(b.adress.startswith("ekojamforelse.") for b in kontakt) or (
        len({s for b in kontakt for s in b.scenarier}) >= 2
    )
    fel: list[str] = []
    if not fore_efter:
        fel.append(
            f"{_pid(p)}: texten säger '{m.group(0)}', men beläggen visar inte kontakten (ECA eller PC) "
            "före och efter. Med bara habitatkartan kan rapporten säga att planen berör ett modellerat "
            "samband; frågan om förändrad konnektivitet får status underlag saknas."
        )
    if not _EKO_ALTERNATIV.search(text):
        fel.append(
            f"{_pid(p)}: texten säger '{m.group(0)}' utan att redovisa en alternativ väg. Redovisa "
            "alternativa vägar för arten, eller skriv att de inte är undersökta."
        )
    return fel


def mottagarfel(p: Pastaende, r: Rapport) -> list[str]:
    fel: list[str] = []
    # parametrar (BRE:s gräns, datum) är indata till måttet och gäller alla nämnare
    namnare = sorted({b.namnare for b in p.belagg if not b.statistik.startswith(_PARAMETERSTAT)})
    if len(namnare) > 1:
        fel.append(
            f"{_pid(p)}: beläggen gäller olika nämnare ({'; '.join(namnare)}). Ett påstående "
            "ska gälla en mottagare och en nämnare; dela upp det i flera påståenden."
        )
    for b in p.belagg:
        if b.adress.startswith("omrade."):
            namn = b.adress.split(".")[1]
            if namn not in r.mottagare_per_namn and namn not in (HELA_OMRADET_NAMN, PROJEKTOMRADE_NAMN):
                fel.append(f"{_pid(p)}: mottagaren '{namn}' finns inte i rapporten.")
            if p.mottagare and p.mottagare != namn:
                fel.append(
                    f"{_pid(p)}: påståendet anger mottagaren '{p.mottagare}', men belägget "
                    f"{b.adress} gäller '{namn}'."
                )
    if (
        p.mottagare
        and p.mottagare not in r.mottagare_per_namn
        and p.mottagare not in (HELA_OMRADET_NAMN, PROJEKTOMRADE_NAMN)
    ):
        fel.append(
            f"{_pid(p)}: mottagaren '{p.mottagare}' finns inte i rapporten (eller 'hela_omradet'/'projektomrade')."
        )
    return fel


def scenariofel(p: Pastaende, r: Rapport) -> list[str]:
    fel: list[str] = []
    for b in p.belagg:
        if b.jamforbarhet.startswith("EJ_JAMFORBAR"):
            fel.append(
                f"{_pid(p)}: {b.adress} jämför scenarier med olika analysparametrar "
                f"({b.jamforbarhet.removeprefix('EJ_JAMFORBAR:')}); samma regn, domän och villkor "
                "krävs för en jämförelse."
            )
    per_analys: dict[str, set[str]] = {}
    for b in p.belagg:
        per_analys.setdefault(f"{b.losare}", set()).add(b.jamforbarhet)
    for losare, hashar in per_analys.items():
        if len(hashar) > 1:
            fel.append(
                f"{_pid(p)}: beläggen från {losare} kommer ur scenarier med olika analysparametrar "
                "(t.ex. olika regn); de kan inte jämföras i samma påstående."
            )
    if r.niva == 1 and (p.bedomningsgrund or any(b.bedomningsgrund for b in p.belagg)):
        fel.append(
            f"{_pid(p)}: bedömning mot regel eller krav (bedomningsgrund) hör till nivå 2; "
            "nivå 1 är sållning."
        )
    return fel


def sprakfel(p: Pastaende, r: Rapport) -> list[str]:
    fel: list[str] = []
    texter = " ".join(
        " ".join(
            t for t in (p.text, p.forutsattning, p.motivering, *p.saknat_underlag) if t
        )
        .lower()
        .split()
    )
    if r.niva == 1:
        for fras in _NIVA1_FORBJUDET:
            if fras in texter:
                fel.append(
                    f"{_pid(p)}: '{fras}' är en bedömning mot krav eller av lämplighet. Ett "
                    "skissunderlag (nivå 1) sållar: skriv vad Floden visar och om frågan behöver "
                    "fördjupas."
                )
    skiss = {m["losare"] for m in r.metoder if m.get("status") != "rapport"}
    if any(b.losare in skiss for b in p.belagg):
        for o in _SAKERHETSORD:
            if re.search(rf"\b{o}\b", texter):
                fel.append(
                    f"{_pid(p)}: '{o}' passar inte för ett resultat från en metod som är "
                    "klassad som skiss."
                )
    for fras in _PRECISION_FORBJUDET:
        if fras in texter:
            fel.append(
                f"{_pid(p)}: '{fras}' passar inte i en skissrapport. Numerisk vattenbalans "
                "hör till den tekniska bilagan och säger inget om säkerheten i indata eller "
                "modellantaganden."
            )
    for monster, vad in ((_EPOST, "e-postadress"), (_PERSONNR, "personnummer")):
        if monster.search(texter):
            fel.append(f"{_pid(p)}: texten innehåller något som liknar en {vad}.")
    return fel


def pastaendefel(p: Pastaende, r: Rapport) -> list[str]:
    """Kontroller som görs redan när ett påstående läggs till (utöver status- och textregler)."""
    return mattfel(p) + mottagarfel(p, r) + scenariofel(p, r) + sprakfel(p, r)


# ---------------------------------------------------------------------- hela rapporten


def _jamfor_belagg(lagrat: Belagg, nu: Belagg, pid: str) -> list[str]:
    fel: list[str] = []
    if not math.isclose(lagrat.varde, nu.varde, rel_tol=1e-12, abs_tol=1e-15):
        fel.append(
            f"{pid}: talet för {lagrat.adress} stämmer inte med körningen {lagrat.korning_id}: "
            f"rapporten har {lagrat.varde!r}, Floden ger {nu.varde!r}."
        )
    if lagrat.fil_sha256 != nu.fil_sha256:
        fel.append(
            f"{pid}: resultatfilen {lagrat.fil} har ändrats sedan belägget hämtades "
            f"(sha256 {str(lagrat.fil_sha256)[:12]} -> {str(nu.fil_sha256)[:12]})."
        )
    if lagrat.manifest_sha256 != nu.manifest_sha256:
        fel.append(f"{pid}: K0-manifestet {lagrat.manifest} har ändrats sedan belägget hämtades.")
    for falt in ("enhet", "namnare", "tidsdefinition", "statistik", "jamforbarhet"):
        if getattr(lagrat, falt) != getattr(nu, falt):
            fel.append(
                f"{pid}: beläggets {falt} för {lagrat.adress} stämmer inte med Floden "
                f"('{getattr(lagrat, falt)}' mot '{getattr(nu, falt)}')."
            )
    return fel


def _aldre_karta_matchar_utom_sidfotsversion(
    fil: Path,
    png: bytes,
    *,
    r: Rapport,
    k: Karta,
    tj: RapportTjanst,
    max_px: int,
) -> bool:
    """Bakåtkompatibel spårbarhetskontroll för äldre kartor utan lagrad `k.meta['kodversion']`.

    Kräver oförändrad fil på disk (`sha256_fil(fil) == k.png_sha256`) och att den sparade PNG-bilden
    är pixel-för-pixel identisk med dagens GeoTIFF-omritning överallt utom i det smala fältet
    `<kodversion> · Ritad ur körningens GeoTIFF` i `rapport.figurer`s spårbarhetsfot.
    """
    if not fil.is_file() or sha256_fil(fil) != k.png_sha256:
        return False

    import numpy as np
    from PIL import Image, ImageDraw

    from rapport.figurer import _text_storlek, _typsnitt

    with Image.open(fil) as im_sparat:
        arr_sparat = np.asarray(im_sparat.convert("RGB"))
    with Image.open(io.BytesIO(png)) as im_ny:
        arr_ny = np.asarray(im_ny.convert("RGB"))

    if arr_sparat.shape == arr_ny.shape:
        total_h, total_w, _ = arr_ny.shape
        marg_x = 26
        marg_botten = 18
        skiss = str(k.meta.get("metodstatus") or "skiss") != "rapport"
        anm = (
            "SKISS: metoden är inte klassad för formell rapport. "
            "Ingen AI har räknat eller ritat talen."
            if skiss
            else "Ingen AI har räknat eller ritat talen."
        )
        mat_rit = ImageDraw.Draw(Image.new("RGB", (10, 10)))
        font_fot = _typsnitt("PublicSans-Regular.ttf", 11)
        font_anm = _typsnitt("PublicSans-Italic.ttf", 10)
        fot_txt_h = _text_storlek(mat_rit, "SWEREF 99 18 00", font_fot)[1]
        anm_txt_h = _text_storlek(mat_rit, anm, font_anm)[1]
        fot_y = total_h - marg_botten - (12 + fot_txt_h + 6 + anm_txt_h)
        prefix = "SWEREF 99 18 00 · RH 2000 · Källa: Floden "
        ex_fot = f"{prefix}0000000000000000 · Ritad ur körningens GeoTIFF"
        cur_fot = f"{prefix}{tj.tjanst.kodversion} · Ritad ur körningens GeoTIFF"
        ex_bbox = mat_rit.textbbox((0, 0), ex_fot, font=font_fot)
        cur_bbox = mat_rit.textbbox((0, 0), cur_fot, font=font_fot)
        y0 = max(0, fot_y + 8 + min(int(ex_bbox[1]), int(cur_bbox[1])) - 2)
        y1 = min(total_h, fot_y + 8 + max(int(ex_bbox[3]), int(cur_bbox[3])) + 2)
        x0 = max(0, marg_x + _text_storlek(mat_rit, prefix, font_fot)[0] - 4)
        max_w = max(
            _text_storlek(mat_rit, ex_fot, font_fot)[0],
            _text_storlek(mat_rit, cur_fot, font_fot)[0],
        )
        x1 = min(total_w - marg_x, marg_x + max_w + 8)
        diff = np.any(arr_sparat != arr_ny, axis=-1)
        diff[y0:y1, x0:x1] = False
        return not bool(np.any(diff))

    # Smalt utsnitt där `min_bredd` i `rapport.figurer` påverkat bildbredden: pröva kända kandidater.
    kandidater: list[str] = []
    for kp in r.korningar:
        if kp.get("korning_id") == k.korning_id:
            kv = str(kp.get("kodversion") or "").strip()
            if kv and kv not in kandidater and kv != tj.tjanst.kodversion:
                kandidater.append(kv)
    if "okand" not in kandidater and tj.tjanst.kodversion != "okand":
        kandidater.append("okand")
    for cand in kandidater:
        cand_png, _meta = tj.tjanst.karta(
            k.korning_id,
            k.analys,
            typ=k.typ,
            scenario=k.scenario,
            roll=k.meta.get("roll"),
            utsnitt=k.meta.get("utsnitt"),
            max_px=max_px,
            rubrik=k.meta.get("rubrik"),
            kodversion=cand,
        )
        if hashlib.sha256(cand_png).hexdigest() == k.png_sha256:
            return True
    return False


def _kartdatafel(k: Karta, tj: RapportTjanst) -> list[str]:
    """Jämför kartans sparade dataavtryck (`meta['kartdata']`) med datan i körningen i dag."""
    from rapport.kartdata import KARTDATA_VERSION, KartdataFel, andrade_delar, kartdata

    lagrad = k.meta.get("kartdata")
    if not isinstance(lagrad, Mapping) or lagrad.get("version") != KARTDATA_VERSION:
        return [f"Kartan {k.kart_id}: dataavtrycket har okänt format och kan inte prövas."]
    if lagrad.get("png_sha256") != k.png_sha256:
        return [
            f"Kartan {k.kart_id}: bilden är inte den som ritades ur körningens data "
            "(sha256 stämmer inte med dataavtrycket)."
        ]
    try:
        nu = kartdata(
            tj,
            korning_id=k.korning_id,
            analys=k.analys,
            typ=k.typ,
            scenario=k.scenario,
            lager_id=k.lager_id,
            meta=k.meta,
        )
    except KartdataFel as exc:
        return [f"Kartan {k.kart_id}: kartans data går inte att läsa ur körningen: {exc}."]
    if nu["sha256"] == lagrad.get("sha256"):
        return []
    andrat = ", ".join(andrade_delar(lagrad, nu)) or "avtrycket"
    return [
        f"Kartan {k.kart_id} bygger inte längre på samma data i körningen {k.korning_id} "
        f"({andrat} har ändrats sedan kartan ritades)."
    ]


def _aldre_karta_datafel(r: Rapport, k: Karta, tj: RapportTjanst) -> str | None:
    """Äldre karta utan dataavtryck: styrker att datan den ritades ur är oförändrad, annars orsaken.

    Kräver att körningen finns i rapporten med oförändrat K0-manifest, och att varje resultatfil som
    lagret ritas ur (för en skillnadskarta: före- och efterlagret) finns och stämmer med sha256 i sitt
    eget K0-manifest (`run.json` bredvid filen). Kartor ur projektets sparade analyser och VSC på fasad
    kan inte styrkas så; de behöver ritas om.
    """
    kp = next((x for x in r.korningar if x.get("korning_id") == k.korning_id), None)
    if kp is None:
        return "körningen saknas i rapportens körningar"
    try:
        utmapp = tj.kalla.utmapp(k.korning_id)
        res = tj.kalla._resultat(k.korning_id)  # noqa: SLF001
    except BelaggFel as exc:
        return str(exc)
    if sha256_fil(utmapp / "run.json") != kp.get("manifest_sha256"):
        return "körningens K0-manifest har ändrats"
    lager = {str(la.get("id")): la for la in res.get("lager", [])}
    la = lager.get(k.lager_id)
    if la is None:
        return f"lagret {k.lager_id} finns inte i körningen"
    if la.get("typ") == "skillnad":
        kallor = [
            lager.get(f"{la.get('analys')}.{la.get(sid)}.{la.get('roll')}") for sid in ("fore", "efter")
        ]
    else:
        kallor = [la]
    for kalla in kallor:
        if kalla is None or not kalla.get("geotiff"):
            return f"resultatfilerna för {k.lager_id} går inte att hitta"
        for g in kalla["geotiff"]:
            rel = str(g.get("url") or "").split("/fil/", 1)
            if len(rel) != 2 or not rel[1]:
                return f"resultatfilerna för {k.lager_id} går inte att hitta"
            f = utmapp / rel[1]
            if not f.is_file() or not f.resolve().is_relative_to(utmapp.resolve()):
                return f"resultatfilen {rel[1]} saknas"
            try:
                m = json.loads((f.parent / "run.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return f"K0-manifestet för {rel[1]} saknas"
            lista = m.get("utdata") if isinstance(m, Mapping) else None
            sha = next(
                (
                    p.get("sha256")
                    for p in (lista if isinstance(lista, list) else [])
                    if isinstance(p, Mapping) and p.get("fil") == f.name
                ),
                None,
            )
            if not sha:
                return f"{rel[1]} står inte i sitt K0-manifest"
            if sha256_fil(f) != sha:
                return f"{rel[1]} stämmer inte med sitt K0-manifest"
    return None


def _sparbarhet(r: Rapport, tj: RapportTjanst) -> tuple[list[str], int]:
    from rapport.skissrapport import KART_PX

    fel: list[str] = []
    antal = 0
    mott = r.mottagare_per_namn
    for p in r.pastaenden:
        fel += textfel(p)
        for b in p.belagg:
            antal += 1
            try:
                nu = tj.kalla.hamta(
                    b.adress,
                    b.korning_id,
                    mott,
                    skyfall_troskel_m=r.installningar.skyfall_troskel_m,
                )
            except (BelaggFel, PastaendeFel) as exc:
                fel.append(f"{_pid(p)}: belägget {b.adress} går inte att hämta: {exc}")
                continue
            fel += _jamfor_belagg(b, nu, _pid(p))
    mapp = tj.arkiv.rapportmapp(r.rapport_id)
    for k in r.kartor:
        antal += 1
        fil = mapp / k.fil
        if not fil.is_file():
            fel.append(f"Kartan {k.kart_id}: filen {k.fil} saknas.")
            continue
        fil_ok = sha256_fil(fil) == k.png_sha256
        if not fil_ok:
            fel.append(f"Kartan {k.kart_id}: filen har ändrats (sha256 stämmer inte).")
        if "kartdata" in k.meta:
            # R1: kartan jämförs med datan den ritades ur, inte bildpunkt för bildpunkt.
            fel += _kartdatafel(k, tj)
            continue
        lagrad_kod = k.meta.get("kodversion")
        pin_kod = (
            lagrad_kod.strip()
            if isinstance(lagrad_kod, str) and lagrad_kod.strip()
            else None
        )
        try:
            if k.typ == "troskel":
                tr_v = k.meta.get("troskel_m")
                if not isinstance(tr_v, int | float):
                    raise ValueError("tröskelvärde saknas i kartans metadata")
                png, _meta = tj.rendera_troskelkarta_bytes(
                    k.korning_id,
                    k.analys,
                    k.scenario,
                    float(tr_v),
                    utsnitt=k.meta.get("utsnitt"),
                    rubrik=k.meta.get("rubrik"),
                    max_px=KART_PX,
                )
            else:
                png, _meta = tj.tjanst.karta(
                    k.korning_id,
                    k.analys,
                    typ=k.typ,
                    scenario=k.scenario,
                    roll=k.meta.get("roll"),
                    utsnitt=k.meta.get("utsnitt"),
                    max_px=KART_PX,
                    rubrik=k.meta.get("rubrik"),
                    kodversion=pin_kod,
                )
        except Exception as exc:  # FlodenFel / RapportFel / ValueError
            fel.append(f"Kartan {k.kart_id} kan inte ritas om ur körningen: {exc}")
            continue
        if hashlib.sha256(png).hexdigest() != k.png_sha256 and not (
            fil_ok
            and k.typ != "troskel"
            and pin_kod is None
            and _aldre_karta_matchar_utom_sidfotsversion(
                fil,
                png,
                r=r,
                k=k,
                tj=tj,
                max_px=KART_PX,
            )
        ):
            # Äldre karta utan dataavtryck som inte längre ritas likadant: godta den om bilden är
            # oförändrad och körningens data stämmer med körningens egna manifest (R1).
            orsak = (
                _aldre_karta_datafel(r, k, tj)
                if fil_ok
                else "bildfilen är ändrad"
            )
            if orsak is not None:
                fel.append(
                    f"Kartan {k.kart_id} ritas inte likadant ur körningen i dag (figuren har ersatts "
                    f"eller körningen ändrats), och kartans data kan inte styrkas: {orsak}."
                )
    for kp in r.korningar:
        try:
            utmapp = tj.kalla.utmapp(kp["korning_id"])
        except BelaggFel as exc:
            fel.append(str(exc))
            continue
        if sha256_fil(utmapp / "run.json") != kp["manifest_sha256"]:
            fel.append(f"Körningen {kp['korning_id']}: K0-manifestet har ändrats.")
    return fel, antal


def _scenario(r: Rapport, tj: RapportTjanst) -> tuple[list[str], int]:
    fel: list[str] = []
    for p in r.pastaenden:
        fel += scenariofel(p, r)
    for k in r.korningar:
        for j in k["jamforelser"]:
            h = tj.kalla._jamforbarhet(  # noqa: SLF001
                k["korning_id"], j["analys"], (j["fore"], j["efter"])
            )
            if h.startswith("EJ_JAMFORBAR"):
                fel.append(
                    f"Jämförelsen {j['namn']} i {k['korning_id']} har olika analysparametrar i "
                    f"före och efter ({h.removeprefix('EJ_JAMFORBAR:')})."
                )
    return fel, len(r.pastaenden)


def _karta(r: Rapport, tj: RapportTjanst) -> tuple[list[str], int]:
    from rapport.amnestext import tomvarde_lagrad, tomvarde_sbk
    from rapport.samlad import amne_for_karta
    from rapport.skissmall import bildtext
    from rapport.sprak import scenarionamn

    fel: list[str] = []
    for k in r.kartor:
        k_amne = amne_for_karta(r, k)
        m = k.meta
        if m.get("norr") != "uppat":
            fel.append(f"Kartan {k.kart_id}: norr är inte uppåt (eller anges inte).")
        if not m.get("skalstock_m") or float(m["skalstock_m"]) <= 0:
            fel.append(f"Kartan {k.kart_id}: skalstock saknas.")
        if not m.get("enhet"):
            fel.append(f"Kartan {k.kart_id}: enheten saknas i teckenförklaringen.")
        if not m.get("skala"):
            fel.append(f"Kartan {k.kart_id}: värdeskalan (teckenförklaringen) saknas.")
        # Bildtexten som Floden lagrade (K33) och bildtexten som står i dokumentet (språkprofil).
        visad = bildtext(k, r)
        for text, tomvarde, scen in (
            (k.bildtext, tomvarde_lagrad(k_amne), k.scenario),
            (visad, tomvarde_sbk(k_amne) if r.installningar.sbk else tomvarde_lagrad(k_amne),
             scenarionamn(k.scenario) if r.installningar.sbk else k.scenario),
        ):  # fmt: skip
            if tomvarde not in text:
                fel.append(
                    f"Kartan {k.kart_id}: bildtexten förklarar inte tomvärdet (tak och celler "
                    "utan värde får inte se torra ut)."
                )
            if k.typ != "skillnad" and scen and scen not in text:
                fel.append(f"Kartan {k.kart_id}: scenariot '{scen}' står inte i bildtexten.")
            if m.get("enhet") and str(m["enhet"]) not in text:
                fel.append(f"Kartan {k.kart_id}: enheten står inte i bildtexten.")
    for kp in r.korningar:
        for j in kp["jamforelser"]:
            bas = next(
                (
                    k
                    for k in r.kartor
                    if k.typ == "bas"
                    and k.analys == j["analys"]
                    and k.scenario == j["fore"]
                    and (not k.meta.get("roll") or k.meta.get("roll") == j["utdata"])
                ),
                None,
            )
            efter = next(
                (k for k in r.kartor if k.typ == "scenario" and k.jamforelse == j["namn"]), None
            )
            skillnad = next(
                (k for k in r.kartor if k.typ == "skillnad" and k.jamforelse == j["namn"]), None
            )
            for typ, kart in (("bas", bas), ("scenario", efter), ("skillnad", skillnad)):
                if kart is None:
                    fel.append(f"Kartan för {j['namn']} ({typ}) saknas i rapporten.")
            if bas is not None and efter is not None and bas.meta.get("skala") != efter.meta.get("skala"):
                fel.append(
                    f"Kartorna före och efter för {j['namn']} har olika färgskalor; samma skala "
                    "krävs för att en förändring ska synas."
                )
    return fel, len(r.kartor)


def _status(r: Rapport) -> tuple[list[str], int]:
    fel: list[str] = []
    for p in r.pastaenden:
        fel += statusfel(p)
        fel += [f for f in sprakfel(p, r) if "nivå 1" in f]
        if p.fraga_id not in r.fragor:
            fel.append(f"{_pid(p)}: frågan ingår inte i rapporten.")
    besvarade = {p.fraga_id for p in r.pastaenden}
    for f in r.fragor:
        if f not in besvarade:
            fel.append(
                f"Frågan {f} saknar påstående. Ge den en status (t.ex. 'underlag saknas' med vad "
                "som saknas, eller 'ej tillämpligt' med motivering)."
            )
    return fel, len(r.fragor)


def _dataskydd(r: Rapport, tj: RapportTjanst) -> tuple[list[str], int]:
    from floden_mcp.dataklass import DataKlass

    fel: list[str] = []
    klass = tj.policy.klass_for(DataKlass.OPPET, r.projekt).value
    if klass != r.dataklass:
        fel.append(f"Rapportens dataklass '{r.dataklass}' stämmer inte med projektets '{klass}'.")
    for kl in {klass, r.dataklass}:
        if kl != DataKlass.OPPET.value:
            fel.append(
                f"Rapporten har dataklassen '{kl}'. Ett skissunderlag exporteras bara med "
                "dataklassen 'oppet' (projektets data är inte öppna)."
            )
    for p in r.pastaenden:
        fel += [f for f in sprakfel(p, r) if "e-post" in f or "personnummer" in f]
    if r.bestallning is not None and any(
        mo.search(r.bestallning.syfte) for mo in (_EPOST, _PERSONNR)
    ):
        fel.append("Beställningens syfte liknar en e-postadress eller ett personnummer.")
    for m in r.mottagare:
        if _EPOST.search(m.beskrivning) or _PERSONNR.search(m.beskrivning):
            fel.append(f"Mottagaren {m.namn}: beskrivningen liknar en personuppgift.")
    return fel, 1 + len(r.pastaenden)


def _ekologitext(r: Rapport, text: str) -> list[str]:
    """Ekologirapportens fasta villkor: signalart och källa, etikett för NMD-habitat och d50-antagandet."""
    from rapport.samlad import amne_for_karta

    fel: list[str] = []
    low = " ".join(text.lower().split())
    if "potentiell livsmiljö, okänd kvalitet" not in low:
        fel.append("Dokumentet säger inte 'potentiell livsmiljö, okänd kvalitet' (resultatets etikett).")
    if "signalart" not in low:
        fel.append("Dokumentet anger ingen signalart.")
    if "källa:" not in low:
        fel.append("Dokumentet anger ingen källa för nätverket (signalart och källa ska stå).")
    eko_korningar = [
        k
        for k in r.korningar
        if any(a.get("losare") == "ekologi.konnektivitet" for a in k.get("analyser", ()))
    ] or list(r.korningar)
    antagen = any("d50 = tröskel/2" in a for k in eko_korningar for a in k.get("antaganden", []))
    if antagen and "p saknas i källan; d50 = tröskel/2" not in low:
        fel.append("Antagandet 'p saknas i källan; d50 = tröskel/2' syns inte i dokumentet.")
    kartor = {k.typ for k in r.kartor if amne_for_karta(r, k) == "ekologi"}
    har_jamforelser = any(bool(k.get("jamforelser")) for k in eko_korningar)
    if har_jamforelser:
        if not {"bas", "scenario", "skillnad"} <= kartor:
            fel.append("Flaskhalskartan (strömtäthet) saknas före, efter eller som skillnad.")
    elif "bas" not in kartor:
        fel.append("Flaskhalskartan (strömtäthet) för läget idag saknas.")
    return fel


def _bullertext(r: Rapport, text: str) -> list[str]:
    """Kontrollerar buller-spärr eller obligatoriska skiss-brasklappar (`NORD2000_KONFORM = False`)."""
    from buller.losare_k21 import NORD2000_KONFORM, RAPPORT_SPARRAD

    del r
    fel: list[str] = []
    low = " ".join(text.lower().split())
    if RAPPORT_SPARRAD:
        if not NORD2000_KONFORM:
            if "buller" not in low or "spärrat" not in low:
                fel.append(
                    "Den samlade rapporten anger inte uttryckligen att buller är spärrat och exkluderat."
                )
            for m_db in re.finditer(
                r"(?<![0-9A-Za-z_-])\d+(?:[.,]\d+)?\s*[dD][bB](?:[Ll](?:_?[dD][eE][nN]|[aA][eE][qQ])?|[ACZacz]|\((?:[ACZacz]|[Ll](?:_?[dD][eE][nN]|[aA][eE][qQ]))\))?(?![0-9A-Za-z_])",
                text,
            ):
                if re.fullmatch(r"[0-9a-f]{8,}", m_db.group(0)):
                    continue
                fel.append(
                    "Dokumentet innehåller ljudnivå i dB trots att buller är spärrat (NORD2000_KONFORM = False)."
                )
                break
        return fel

    if not NORD2000_KONFORM:
        from rapport.kontroll import bedom_nord2000_brasklapp

        if "buller" not in low or "skiss" not in low:
            fel.append("Rapporten saknar tydlig skissmarkering för buller.")
        har_avsaknad, har_falskt = bedom_nord2000_brasklapp(low)
        if not har_avsaknad:
            fel.append(
                "Rapporten anger inte uttryckligen att buller inte är Nord2000-konformt (NORD2000_KONFORM = False)."
            )
        if har_falskt:
            fel.append(
                "Dokumentet påstår felaktigt att buller är Nord2000-konformt (NORD2000_KONFORM = True)."
            )
    return fel


def _lufttext(r: Rapport, text: str) -> list[str]:
    """Luftrapportens fasta villkor för `luft.mkn` eller `luft.halt`/`luft.vindkomfort` i skissläge."""
    fel: list[str] = []
    low = " ".join(text.lower().split())
    analyser_mkn = [a for k in r.korningar for a in k["analyser"] if a["losare"] == "luft.mkn"]
    analyser_3d = [
        a
        for k in r.korningar
        for a in k["analyser"]
        if a["losare"] in ("luft.halt", "luft.vindkomfort")
    ]
    if analyser_mkn:
        for fras, vad in (
            ("räknats fram utanför floden", "att haltbidraget är en given serie som räknats fram utanför Floden"),
            ("bakgrunden är ett antagande", "att bakgrunden är ett antagande"),
            ("inte en statistisk konfidens", "att intervallet inte är en statistisk konfidens"),
            ("metoden är en skiss", "att metoden är en skiss"),
        ):
            if fras not in low:
                fel.append(f"Dokumentet säger inte {vad}.")
        if len(analyser_mkn) >= 2 and "två separata serier" not in low:
            fel.append("Dokumentet säger inte att före och efter bygger på två separata serier.")
        if len(analyser_mkn) == 1 and "kräver två serier" not in low:
            fel.append("Dokumentet säger inte att före och efter kräver två serier (underlaget har bara en).")
        if any("bakgrund" in a.lower() and "olika" in a.lower() and "varning" in a.lower() for k in r.korningar for a in k.get("antaganden", [])):
            fel.append("Analyserna för före och efter har olika bakgrund, faktorintervall eller gräns: de kan inte jämföras.")
    if analyser_3d:
        from rapport.kontroll import bedom_cedval_brasklapp

        if "skiss" not in low:
            fel.append("Dokumentet saknar tydlig skissmarkering för 3D-luftmodellen.")
        if "inte en statistisk konfidens" not in low:
            fel.append("Dokumentet säger inte att resultatet inte är en statistisk konfidens.")
        har_cedval_avsaknad, har_cedval_pastaende = bedom_cedval_brasklapp(low)
        if har_cedval_pastaende:
            fel.append(
                "Dokumentet påstår felaktigt att 3D-luftmodellen är validerad mot CEDVAL eller vindtunneldata."
            )
        elif not har_cedval_avsaknad:
            fel.append("Dokumentet anger inte att 3D-luftmodellen saknar CEDVAL-vindtunnelvalidering.")
    if not analyser_mkn and not analyser_3d:
        fel.append("Rapporten har ingen analys med lösaren luft.mkn, luft.halt eller luft.vindkomfort.")
    return fel


def _osaker_data_notis_for_korning(
    k: Mapping[str, Any], tj: RapportTjanst | None
) -> str | None:
    """Returnerar en tydlig osäkerhetsnotis om körningen har höjdluckor (`osaker_data` klass 1/2)."""
    od = k.get("osaker_data")
    if isinstance(od, Mapping) and bool(od.get("har_osaker_data")):
        k2 = int(od.get("saknar_hojd_celler") or 0)
        k1 = int(od.get("paverkad_av_lucka_celler") or 0)
        if k2 > 0 or k1 > 0:
            return str(
                od.get("notis")
                or f"Körningen {k['korning_id']} har osäker höjddata "
                f"(klass 2: {k2} celler, klass 1: {k1} celler)."
            )
    if tj is None:
        return None
    try:
        utmapp = tj.kalla.utmapp(str(k["korning_id"]))
    except BelaggFel:
        return None
    from rapport.skissrapport import _sammanfatta_osaker_data_i_korning

    try:
        res = tj.kalla._resultat(str(k["korning_id"]))  # noqa: SLF001
    except BelaggFel:
        res = {}
    info = _sammanfatta_osaker_data_i_korning(
        utmapp, getattr(tj.tjanst, "fragor", None), str(k["korning_id"]), res
    )
    return None if info is None else str(info["notis"])


def _osakerhet(
    r: Rapport,
    dokumenttext: Callable[[], str] | None = None,
    tj: RapportTjanst | None = None,
) -> tuple[list[str], int, list[str]]:
    from rapport.samlad import aktiva_amnen

    fel: list[str] = []
    varningar: list[str] = []
    dok_text: str | None = None
    aktiva = aktiva_amnen(r)
    if "ekologi" in aktiva and dokumenttext is not None:
        dok_text = dokumenttext()
        fel += _ekologitext(r, dok_text)
    if "luft" in aktiva and dokumenttext is not None:
        dok_text = dok_text if dok_text is not None else dokumenttext()
        fel += _lufttext(r, dok_text)
    if (r.amne in ("samlad", "buller") or "buller" in aktiva) and dokumenttext is not None:
        dok_text = dok_text if dok_text is not None else dokumenttext()
        fel += _bullertext(r, dok_text)
    for k in r.korningar:
        antag = list(k.get("antaganden") or ())
        if not antag:
            fel.append(
                f"Körningen {k['korning_id']} saknar antaganden (regn, takvatten, avtappning) i "
                "rapporten."
            )
        osak_notis = _osaker_data_notis_for_korning(k, tj)
        if osak_notis is not None:
            varningar.append(f"Körningen {k['korning_id']}: {osak_notis}")
            har_i_antag = any(
                nyckel in str(a).lower()
                for a in antag
                for nyckel in ("osaker_data", "höjddata", "höjdlucka")
            )
            if not har_i_antag:
                fel.append(
                    f"Körningen {k['korning_id']} har osäker höjddata (osaker_data klass 1/2), "
                    "men rapportens antaganden saknar osäkerhetsnotis om höjdluckorna."
                )
            if dokumenttext is not None:
                if dok_text is None:
                    dok_text = dokumenttext()
                low_dok = " ".join(dok_text.lower().split())
                if not any(
                    nyckel in low_dok for nyckel in ("osaker_data", "höjddata", "höjdlucka")
                ):
                    fel.append(
                        f"Körningen {k['korning_id']} har osäker höjddata (osaker_data klass 1/2), "
                        "men rapportdokumentet saknar osäkerhetsnotis om höjdluckorna."
                    )
    for p in r.pastaenden:
        fel += [f for f in sprakfel(p, r) if "skiss" in f]
    return fel, len(r.korningar), varningar


def _metodstatus(
    r: Rapport, tj: RapportTjanst, dokumenttext: Callable[[], str]
) -> tuple[list[str], int]:
    fel: list[str] = []
    kanda = {m["losare"]: m for m in r.metoder}
    anvanda = {b.losare for p in r.pastaenden for b in p.belagg} | {
        a["losare"] for k in r.korningar for a in k["analyser"]
    }
    for losare in sorted(anvanda):
        m = kanda.get(losare)
        if m is None:
            fel.append(f"Metoden {losare} används men saknar valideringsstatus i rapporten.")
            continue
        nu = tj.tjanst.metodstatus(losare)["status"]
        if nu != m.get("status"):
            fel.append(
                f"Metoden {losare}: valideringsstatus har ändrats ({m.get('status')} -> {nu}); "
                "skapa rapporten på nytt."
            )
    text = dokumenttext()
    for losare, m in kanda.items():
        if losare not in text:
            fel.append(f"Metoden {losare} syns inte i dokumentet.")
        elif str(m.get("status")) not in text:
            fel.append(f"Valideringsstatus för {losare} syns inte i dokumentet.")
    for p in r.pastaenden:
        try:
            fylld = p.fylld_text()
        except PastaendeFel:
            continue
        if " ".join(fylld.split()) not in text:
            fel.append(f"{_pid(p)}: påståendets text står inte oförändrad i dokumentet.")
    return fel, len(anvanda)


def kontrollera_skissrapport(r: Rapport, tj: RapportTjanst) -> dict[str, Any]:
    """Alla kontroller inför export. `godkand` är sant bara om ingen punkt har fel."""
    from rapport.skissmall import bygg_bilagedokument, bygg_dokument, dokumentets_text

    cache: dict[str, str] = {}

    def dokumenttext() -> str:
        if "t" not in cache:
            try:
                dok = bygg_dokument(r, tj, korlogg_rader=[])
                delar = [dokumentets_text(dok)]
                if r.installningar.bilaga_separat:
                    delar.append(dokumentets_text(bygg_bilagedokument(r, tj, korlogg_rader=[])))
                cache["t"] = " ".join(" ".join(delar).split())
            except (PastaendeFel, KeyError, ValueError, LookupError) as exc:
                cache["t"] = f"[dokumentet kunde inte byggas: {exc}]"
        return cache["t"]

    from rapport.resonemang import resonemangsfel

    res_matt, res_spar, res_antal = resonemangsfel(r)

    def med(punkt: tuple[list[str], int], fel: list[str], antal: int = 0) -> tuple[list[str], int]:
        return punkt[0] + fel, punkt[1] + antal

    # Ämnets fasta besked (t.ex. att luftserien är räknad utanför Floden) ska stå i rapporten,
    # inte bara i bilagan, också när löptexten är skriven av en språkmodell.
    from rapport.samlad import aktiva_amnen

    aktiva = aktiva_amnen(r)
    res_text: list[str] = []
    regler: list[Callable[[Rapport, str], list[str]]] = []
    if "ekologi" in aktiva:
        regler.append(_ekologitext)
    if "luft" in aktiva:
        regler.append(_lufttext)
    if r.amne in ("samlad", "buller") or "buller" in aktiva:
        regler.append(_bullertext)
    if res_antal and not res_spar and regler:
        try:
            huvud_med = dokumentets_text(bygg_dokument(r, tj, korlogg_rader=[]))
            huvud_utan = dokumentets_text(
                bygg_dokument(r.med(resonemang=None), tj, korlogg_rader=[])
            )
            for amnesregel in regler:
                nya = [f for f in amnesregel(r, huvud_med) if f not in amnesregel(r, huvud_utan)]
                res_text.extend(
                    f"Den AI-skrivna löptexten har tappat ett fast besked: {f}" for f in nya
                )
        except (PastaendeFel, KeyError, ValueError, LookupError):
            pass  # ett dokument som inte går att bygga rapporteras av de andra punkterna

    osak_fel, osak_antal, osak_varningar = _osakerhet(r, dokumenttext, tj)
    resultat: dict[str, tuple[list[str], int]] = {
        "sparbarhet": med(_sparbarhet(r, tj), res_spar),
        "scenario": _scenario(r, tj),
        "mottagare": (
            [f for p in r.pastaenden for f in mottagarfel(p, r)],
            len(r.pastaenden),
        ),
        "matt": med(
            ([f for p in r.pastaenden for f in mattfel(p)], len(r.pastaenden)), res_matt, res_antal
        ),
        "osakerhet": med((osak_fel, osak_antal), res_text),
        "karta": _karta(r, tj),
        "status": _status(r),
        "dataskydd": _dataskydd(r, tj),
        "metodstatus": _metodstatus(r, tj, dokumenttext),
    }
    varningar_per_punkt: dict[str, list[str]] = {
        "osakerhet": list(dict.fromkeys(osak_varningar)),
    }
    punkter = []
    for pid, rubrik in PUNKTER:
        fel, antal = resultat[pid]
        unika = list(dict.fromkeys(fel))
        post: dict[str, Any] = {
            "id": pid,
            "rubrik": rubrik,
            "godkand": not unika,
            "granskat": antal,
            "fel": unika,
        }
        if varningar_per_punkt.get(pid):
            post["varningar"] = varningar_per_punkt[pid]
        punkter.append(post)
    return {
        "godkand": all(p["godkand"] for p in punkter),
        "tid": datetime.now(UTC).isoformat(timespec="seconds"),
        "punkter": punkter,
    }


def kontroll_text(resultat: dict[str, Any]) -> str:
    """Kontrollresultatet som klartext (för felmeddelanden och CLI)."""
    rader = ["Kontrollen inför export: " + ("godkänd." if resultat["godkand"] else "UNDERKÄND.")]
    for p in resultat["punkter"]:
        varn = list(p.get("varningar") or ())
        if not p["godkand"]:
            status_txt = "FEL"
        elif varn:
            status_txt = "VARNING (osäker höjddata)"
        else:
            status_txt = "ok"
        rader.append(f"- {p['rubrik']}: {status_txt}")
        rader.extend(f"    {f}" for f in p["fel"])
        rader.extend(f"    ANMÄRKNING: {v}" for v in varn)
    return "\n".join(rader)


__all__ = [
    "PUNKTER",
    "kontroll_text",
    "kontrollera_skissrapport",
    "mattfel",
    "ekologifel",
    "luftfel",
    "mottagarfel",
    "pastaendefel",
    "scenariofel",
    "sprakfel",
]
