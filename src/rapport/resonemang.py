"""Löptext skriven av en språkmodell i utredningsdispositionen (valfritt, K33-fältet `resonemang`).

Rapportens tal och påståenden kommer alltid ur Floden. Den här modulen låter en språkmodell
skriva den löpande texten i kapitlen Sammanfattning, Resultat, Analys och Diskussion ur
påståendena, och ser till att modellen inte kan lägga till något eget:

- **Modellen äger inga tal.** Texten får inte innehålla en enda siffra. Varje tal skrivs som
  platshållaren `{{matt:<adress>}}`, och Floden fyller i värdet ur belägget.
- **Varje stycke pekar ut sina påståenden** (`stoder`). Platshållarna i stycket måste höra till
  de påståendenas belägg, och i Resultat och Analys ska varje påstående bäras av något stycke.
- **Samma regler som för påståenden** gäller texten (`skisskontroll.mattfel`, `sprakfel`): inga
  bedömningar mot krav i ett skissunderlag, inga säkerhetsord om skissmetoder, vattendjup är inte
  vattennivå och så vidare.
- **En granskarmodell** läser stycke för stycke mot påståendena. Underkänns ett kapitel får
  skribenten ett försök till; går det inte heller skrivs kapitlet med de fasta formuleringarna.
- **Texten lagras** i rapporten med modellnamn, prompt-hash och påståendenas hash. Exporten ritar
  den lagrade texten, så samma rapport ger alltid samma fil. Ändras påståendena gäller texten inte
  längre.
- **Bara öppna data lämnar servern.** Skrivningen vägras om rapportens dataklass inte är `oppet`.
  Projektnamn, diarienummer, handläggare och beställningens syfte skickas aldrig.

Modulen gör inga nätverksanrop själv; den får en `Sprakmodell` (se `rapport.aiklient`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final, Protocol

from floden_mcp.korlogg import hash_av
from rapport import amnestext
from rapport.pastaende import (
    Belagg,
    Pastaende,
    PastaendeFel,
    formatera_tal,
    fyll_text,
    las_platshallare,
    ordna_fordjupning,
    siffror_utanfor_platshallare,
    standardsteg,
    text_utan_platshallare,
)

if TYPE_CHECKING:
    from rapport.skissrapport import Rapport

KAPITEL: Final[tuple[str, ...]] = ("sammanfattning", "resultat", "analys", "diskussion")
KAPITELNAMN: Final[dict[str, str]] = {
    "sammanfattning": "Sammanfattning",
    "resultat": "Resultat",
    "analys": "Analys",
    "diskussion": "Diskussion",
}
# Kapitel där varje påstående ska bäras av minst ett stycke.
_TACKANDE: Final[frozenset[str]] = frozenset({"resultat", "analys"})

PROMPTVERSION: Final = "1"
MAX_STYCKEN: Final = 8
MAX_TECKEN: Final = 1800
MAX_FORSOK: Final = 3
MAX_TOKEN_PER_ANROP: Final = 16_384
STANDARD_MAX_TOKEN: Final = 150_000
"""Tak för summan av in- och uttoken per rapport. Nås taket skrivs resten med mallen."""


class ResonemangFel(Exception):
    """Resonemanget kan inte skrivas eller användas. Texten nämner aldrig en nyckel."""


class ModellFel(Exception):
    """Anropet till språkmodellen misslyckades. Texten nämner aldrig en nyckel."""


@dataclass(frozen=True)
class Modellsvar:
    text: str
    tokens_in: int = 0
    tokens_ut: int = 0
    modell: str = ""


class Sprakmodell(Protocol):
    """Det enda en språkmodell behöver kunna: svara med text på en system- och en användartext."""

    leverantor: str

    def fraga(self, *, modell: str, system: str, anvandare: str, max_tokens: int) -> Modellsvar: ...


@dataclass(frozen=True)
class Resonemangsstycke:
    text: str
    """Texten med platshållare (`{{matt:<adress>}}`), aldrig med ifyllda tal."""
    stoder: tuple[str, ...]
    """Påståendena (`pastaende_id`) som stycket bygger på."""

    def till_dict(self) -> dict[str, Any]:
        return {"text": self.text, "stoder": list(self.stoder)}


@dataclass(frozen=True)
class Resonemang:
    kapitel: dict[str, tuple[Resonemangsstycke, ...]]
    pastaenden_sha256: str
    leverantor: str
    skribent: str
    granskare: str
    prompt_sha256: str
    tid: str
    tokens_in: int = 0
    tokens_ut: int = 0
    granskning: tuple[dict[str, Any], ...] = ()
    """Per kapitel: `{kapitel, forsok, godkand, anmarkningar}`."""
    avvisade: dict[str, str] = field(default_factory=dict)
    """Kapitel som skrivs med mallen i stället, med orsaken."""

    def till_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "kapitel": {k: [s.till_dict() for s in v] for k, v in self.kapitel.items()},
            "pastaenden_sha256": self.pastaenden_sha256,
            "leverantor": self.leverantor,
            "skribent": self.skribent,
            "granskare": self.granskare,
            "prompt_sha256": self.prompt_sha256,
            "tid": self.tid,
            "tokens": {"in": self.tokens_in, "ut": self.tokens_ut},
            "granskning": [dict(g) for g in self.granskning],
            "avvisade": dict(self.avvisade),
        }

    @classmethod
    def fran_dict(cls, d: Mapping[str, Any]) -> Resonemang:
        try:
            if int(d["version"]) != 1:
                raise ResonemangFel(f"Okänd version av resonemanget: {d['version']!r}.")
            kapitel: dict[str, tuple[Resonemangsstycke, ...]] = {}
            for namn, stycken in dict(d["kapitel"]).items():
                if namn not in KAPITEL:
                    raise ResonemangFel(f"Okänt kapitel i resonemanget: {namn!r}.")
                kapitel[namn] = tuple(
                    Resonemangsstycke(str(s["text"]), tuple(str(x) for x in s["stoder"]))
                    for s in stycken
                )
            tokens = dict(d.get("tokens") or {})
            return cls(
                kapitel=kapitel,
                pastaenden_sha256=str(d["pastaenden_sha256"]),
                leverantor=str(d["leverantor"]),
                skribent=str(d["skribent"]),
                granskare=str(d["granskare"]),
                prompt_sha256=str(d["prompt_sha256"]),
                tid=str(d["tid"]),
                tokens_in=int(tokens.get("in", 0)),
                tokens_ut=int(tokens.get("ut", 0)),
                granskning=tuple(dict(g) for g in d.get("granskning", [])),
                avvisade={str(k): str(v) for k, v in dict(d.get("avvisade") or {}).items()},
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ResonemangFel(f"Resonemanget i rapporten är ofullständigt: {exc}.") from exc


# ---------------------------------------------------------------------- kapitlens påståenden


def pastaendehash(r: Rapport) -> str:
    """Hash av rapportens påståenden. Resonemanget gäller bara för just de här påståendena."""
    return hash_av([p.till_dict() for p in r.pastaenden])


def kapitelpastaenden(r: Rapport) -> dict[str, list[Pastaende]]:
    """Påståendena som varje kapitel får bygga på. Samma uppdelning som i `skissmall`:
    Resultat = frågor med belägg utan behov av fördjupning, Analys = frågor med belägg i övrigt.
    Sammanfattning och Diskussion får bygga på alla påståenden som prövas."""
    per_fraga: dict[str, list[Pastaende]] = {f: [] for f in r.fragor}
    for p in r.pastaenden:
        per_fraga.setdefault(p.fraga_id, []).append(p)
    ut: dict[str, list[Pastaende]] = {k: [] for k in KAPITEL}
    for ps in per_fraga.values():
        aktiva = [p for p in ps if p.status != "ej_tillampligt"]
        if not aktiva:
            continue
        ut["sammanfattning"] += aktiva
        ut["diskussion"] += aktiva
        if not any(p.belagg for p in aktiva):
            continue
        if ordna_fordjupning([p.fordjupning for p in ps]) == "nej":
            ut["resultat"] += aktiva
        else:
            ut["analys"] += aktiva
    return ut


def gallande(r: Rapport) -> Resonemang | None:
    """Rapportens resonemang, om det finns och är skrivet för de påståenden rapporten har nu.
    Annars None (då gäller de fasta formuleringarna). Fel i lagrad data ger också None; kontrollen
    inför export rapporterar felet."""
    ra = getattr(r, "resonemang", None)
    if not ra or not r.installningar.utredning:
        return None
    try:
        res = Resonemang.fran_dict(ra)
    except ResonemangFel:
        return None
    return res if res.pastaenden_sha256 == pastaendehash(r) else None


# ---------------------------------------------------------------------- kontroll av stycken


def _belagg_for(stycke: Resonemangsstycke, tillatna: Mapping[str, Pastaende]) -> dict[str, Belagg]:
    ut: dict[str, Belagg] = {}
    for pid in stycke.stoder:
        p = tillatna.get(pid)
        if p is None:
            continue
        for b in p.belagg:
            annan = ut.get(b.adress)
            if annan is not None and annan != b:
                raise PastaendeFel(
                    f"Adressen {b.adress} betyder olika saker i påståendena stycket bygger på "
                    "(olika körningar). Dela stycket."
                )
            ut[b.adress] = b
    return ut


def _platser(text: str) -> list[Any]:
    try:
        return list(las_platshallare(text))
    except PastaendeFel:
        return []


def fyllt(stycke: Resonemangsstycke, r: Rapport, kapitel: str) -> str:
    """Stycket med talen ifyllda ur beläggen."""
    tillatna = {p.pastaende_id: p for p in kapitelpastaenden(r)[kapitel]}
    return fyll_text(stycke.text, _belagg_for(stycke, tillatna))


_SAMLAD_TECKEN_KORT: Final = 1200
_SAMLAD_TECKEN_TACKANDE: Final = 1350
_SAMLAD_KORTA_KAPITEL: Final[frozenset[str]] = frozenset({"sammanfattning", "diskussion"})


def max_stycken_for(r: Rapport, kapitel: str | None = None) -> int:
    """Högsta tillåtna antal stycken i ett kapitel (skalar per domän i samlade täckande kapitel)."""
    if getattr(r, "amne", None) == "samlad" and kapitel in _TACKANDE:
        from rapport.samlad import aktiva_amnen

        return MAX_STYCKEN * max(1, len(aktiva_amnen(r)))
    return MAX_STYCKEN


def max_tecken_for(r: Rapport, kapitel: str | None = None) -> int:
    """Högsta tillåtna antal tecken per stycke (stramare budget i samlade rapporter)."""
    if getattr(r, "amne", None) == "samlad":
        if kapitel in _SAMLAD_KORTA_KAPITEL:
            return _SAMLAD_TECKEN_KORT
        return _SAMLAD_TECKEN_TACKANDE
    return MAX_TECKEN


def _samlad_upprepningsfel(var: str, text: str) -> list[str]:
    """Avvisar upprepade meningar eller schablonfraser inom samma stycke i samlade rapporter."""
    ren = text_utan_platshallare(text)
    meningar = [
        " ".join(m.lower().split()).rstrip(".")
        for m in re.split(r"(?<=[.!?])\s+", ren)
        if m.strip()
    ]
    sedda_meningar: dict[str, int] = {}
    for m in meningar:
        if len(m) < 30:
            continue
        sedda_meningar[m] = sedda_meningar.get(m, 0) + 1
        if sedda_meningar[m] >= 2:
            return [
                f"{var}: upprepar samma mening flera gånger; skriv koncist utan upprepning."
            ]
    ord_lista = re.findall(r"[0-9a-zåäö]+", ren.lower())
    if len(ord_lista) >= 24:
        ngram_antal: dict[tuple[str, ...], int] = {}
        for idx in range(len(ord_lista) - 7):
            ng = tuple(ord_lista[idx : idx + 8])
            ngram_antal[ng] = ngram_antal.get(ng, 0) + 1
            if ngram_antal[ng] >= 3:
                return [
                    f"{var}: upprepar samma schablonfras flera gånger; "
                    "skriv koncist utan upprepning."
                ]
    return []


def styckefel(
    r: Rapport,
    kapitel: str,
    stycken: Sequence[Resonemangsstycke],
    *,
    krav_tackning: bool = True,
    max_stycken: int | None = None,
    tacknings_urval: Sequence[Pastaende] | None = None,
) -> list[str]:
    """Alla regler ett kapitel ska klara. Tom lista = texten får användas."""
    from rapport.skisskontroll import mattfel, sprakfel  # cirkulär import undviks

    namn = KAPITELNAMN[kapitel]
    ps = kapitelpastaenden(r)[kapitel]
    tillatna = {p.pastaende_id: p for p in ps}
    tillaten_max = max_stycken_for(r, kapitel) if max_stycken is None else max_stycken
    tillaten_tecken = max_tecken_for(r, kapitel)
    ar_samlad = getattr(r, "amne", None) == "samlad"
    fel: list[str] = []
    if not stycken:
        return [f"{namn}: inga stycken."]
    if len(stycken) > tillaten_max:
        fel.append(f"{namn}: {len(stycken)} stycken, högst {tillaten_max}.")
    burna: set[str] = set()
    sedda_kapitel_meningar: dict[str, int] = {}
    for i, s in enumerate(stycken, start=1):
        var = f"{namn}, stycke {i}"
        text = s.text.strip()
        if not text:
            fel.append(f"{var}: tomt.")
            continue
        if len(text) > tillaten_tecken:
            fel.append(f"{var}: {len(text)} tecken, högst {tillaten_tecken}.")
        if ar_samlad:
            fel.extend(_samlad_upprepningsfel(var, text))
            for m in re.split(r"(?<=[.!?])\s+", text):
                norm_m = " ".join(m.lower().split()).rstrip(".")
                if len(norm_m) >= 45:
                    sedda_kapitel_meningar[norm_m] = sedda_kapitel_meningar.get(norm_m, 0) + 1
                    if sedda_kapitel_meningar[norm_m] >= 3:
                        fel.append(
                            f"{var}: upprepar samma formulering genom kapitlet; "
                            "upprepa inte allmän metodtext."
                        )
                        break
        if "\n" in text or text.lstrip().startswith(("-", "•", "*", "#")):
            fel.append(
                f"{var}: ska vara ett stycke löpande text utan radbrytning, lista eller rubrik."
            )
        if not s.stoder:
            fel.append(f"{var}: anger inget påstående som stycket bygger på.")
        okanda = [pid for pid in s.stoder if pid not in tillatna]
        if okanda:
            fel.append(
                f"{var}: bygger på {', '.join(okanda)}, som inte hör till kapitlet. "
                f"Tillåtna: {', '.join(tillatna) or 'inga'}."
            )
        burna.update(pid for pid in s.stoder if pid in tillatna)
        siffror = siffror_utanfor_platshallare(text)
        if siffror:
            fel.append(
                f"{var}: talet {', '.join(repr(x) for x in siffror)} står som siffror. Tal skrivs "
                "bara som platshållare {{matt:<adress>}}; Floden fyller i värdet."
            )
        try:
            belagg = _belagg_for(s, tillatna)
            for pl in las_platshallare(text):
                if pl.adress not in belagg:
                    fel.append(
                        f"{var}: platshållaren för '{pl.adress}' hör inte till något belägg i "
                        "påståendena stycket bygger på."
                    )
        except PastaendeFel as exc:
            fel.append(f"{var}: {exc}")
            continue
        # Samma regler som för ett påstående: måttens betydelse, ämnets regler och språket.
        prov = Pastaende(
            pastaende_id=var,
            fraga_id="resonemang",
            status="visat",
            text=text,
            belagg=tuple(belagg.values()),
            fordjupning="nej",
        )
        for f in mattfel(prov) + sprakfel(prov, r):
            # mattfel upprepar fel om beläggens egna fält, som redan prövas per påstående
            if "belägget" in f and "saknar" in f:
                continue
            fel.append(f.replace(f"{var} (resonemang)", var))
    if krav_tackning and kapitel in _TACKANDE:
        urval = list(tacknings_urval) if tacknings_urval is not None else ps
        saknas = [p.pastaende_id for p in urval if p.pastaende_id not in burna]
        if saknas:
            fel.append(
                f"{namn}: påståendena {', '.join(saknas)} bärs inte av något stycke. Varje "
                "påstående i kapitlet ska återges i sak."
            )
        # Att ett stycke säger sig bygga på ett påstående räcker inte: påståendets tal ska synas.
        for p in urval:
            if p.pastaende_id not in burna:
                continue
            try:
                egna = {pl.adress for pl in las_platshallare(p.text)}
            except PastaendeFel:
                continue
            anvanda = {
                pl.adress
                for s in stycken
                if p.pastaende_id in s.stoder
                for pl in _platser(s.text)
            }
            if egna and not egna & anvanda:
                fel.append(
                    f"{namn}: påståendet {p.pastaende_id} sägs bäras av texten, men inget av dess "
                    "tal står där. Återge påståendet med minst ett av dess tal."
                )
    return list(dict.fromkeys(fel))


def resonemangsfel(r: Rapport) -> tuple[list[str], list[str], int]:
    """Kontrollen inför export: `(fel om tal och språk, fel om spårbarhet, antal stycken)`."""
    ra = getattr(r, "resonemang", None)
    if not ra:
        return [], [], 0
    try:
        res = Resonemang.fran_dict(ra)
    except ResonemangFel as exc:
        return [], [str(exc)], 0
    spar: list[str] = []
    if not r.installningar.utredning:
        spar.append(
            "Rapporten har ett AI-skrivet resonemang, men dispositionen är inte 'utredning'. "
            "Ta bort resonemanget eller byt disposition."
        )
    if r.dataklass != "oppet":
        spar.append("Rapporten har ett AI-skrivet resonemang men dataklassen är inte 'oppet'.")
    if res.pastaenden_sha256 != pastaendehash(r):
        spar.append(
            "Resonemanget är skrivet för andra påståenden än rapporten har nu. Skriv det på nytt "
            "eller ta bort det."
        )
        return [], spar, sum(len(v) for v in res.kapitel.values())
    matt: list[str] = []
    for kapitel, stycken in res.kapitel.items():
        matt += styckefel(r, kapitel, stycken)
    return matt, spar, sum(len(v) for v in res.kapitel.values())


# ---------------------------------------------------------------------- underlag och promptar


def _vardetext(b: Belagg) -> str:
    return formatera_tal(b.varde, b.enhet, standardsteg(b.enhet, b.varde, b.upplosning))


def _ar_enbart_lage_idag(r: Rapport) -> bool:
    """Sant om rapporten enbart redovisar läget i dag utan ritförslag/jämförelse."""
    korningar = getattr(r, "korningar", ())
    if not korningar or getattr(r, "amne", None) == "luft":
        return False
    return not any(k.get("jamforelser") for k in korningar)


def underlag(
    r: Rapport, kapitel: str, *, pastaenden_urval: Sequence[Pastaende] | None = None
) -> dict[str, Any]:
    """Faktaunderlaget som skickas till modellen för ett kapitel. Bara det som redan står i
    rapportens påståenden, plus kravtexterna. Inga projektnamn, inga personer, inga rådata."""
    fragor = dict(r.katalog.get("fragor", {}))
    pastaenden = []
    kalla_ps = kapitelpastaenden(r)[kapitel] if pastaenden_urval is None else pastaenden_urval
    for p in kalla_ps:
        pastaenden.append(
            {
                "id": p.pastaende_id,
                "fraga": str(dict(fragor.get(p.fraga_id, {})).get("fraga", "")),
                "status": p.status,
                "behover_fordjupas": p.fordjupning,
                "text": p.text,
                "belagg": [
                    {
                        "adress": b.adress,
                        "vad": b.storhet,
                        "statistik": b.statistik,
                        "tid": b.tidsdefinition,
                        "plats": b.mottagare,
                        "lage": list(b.scenarier),
                        "varde_for_din_forstaelse": _vardetext(b),
                    }
                    for b in p.belagg
                ],
                "forutsattning": p.forutsattning,
                "saknat_underlag": list(p.saknat_underlag),
            }
        )
    return {
        "amne": amnestext.amnesnamn(r),
        "skede": "skiss, tidig sållning inför detaljplan",
        "enbart_lage_idag": _ar_enbart_lage_idag(r),
        "krav_och_utgangspunkter": list(amnestext.krav(r)) if kapitel != "resultat" else [],
        "pastaenden": pastaenden,
    }


_UPPDRAG: Final[dict[str, str]] = {
    "sammanfattning": (
        "Skriv rapportens sammanfattning i två eller tre stycken: vad beräkningen visar, vad "
        "förslaget förändrar jämfört med i dag och vad som behöver utredas vidare. Ta bara med det "
        "viktigaste och använd högst ett fåtal tal. Peka i varje stycke bara ut de två till fyra "
        "påståenden (stoder) du faktiskt sammanfattar, så att område, nyckelförbehåll (t.ex. "
        "statisk fyllning vid regnets slut, mulen himmel för VSC, potentiell livsmiljö av okänd "
        "kvalitet, ögonblicksbild av öppna registerdata samt skillnad mellan planområde och "
        "buffert) och eventuella nollöverlapp (t.ex. 0 m² skyddat område) blir exakta. Om "
        "ekologisk konnektivitet (ECA) nämns, ange även källans intervall eller håll "
        "ekologidelen till överlapp, publika fynd och okänd kvalitet. Undvik långa utläggningar "
        "om plan- och bygglagen."
    ),
    "resultat": (
        "Skriv kapitlet Resultat som löpande text. Redovisa vad beräkningen visar, plats för plats "
        "eller fråga för fråga i en ordning som går att följa. Varje påstående i underlaget ska "
        "återges i sak, med sina förbehåll och utan tillägg om skede eller metod utöver det som "
        "står i påståendet. Tolka inte resultaten här; det görs i nästa kapitel."
    ),
    "analys": (
        "Skriv kapitlet Analys som löpande text. Redogör tydligt för varje påstående i "
        "underlaget: vad beräkningen visar (med rätt område ur beläggen), vilka förbehåll, "
        "antaganden och saknade underlag som gäller (t.ex. att vatten i beräkningen rinner fritt "
        "ut över beräkningsområdets kant) samt vad behover_fordjupas anger. Gör inga egna "
        "kopplingar mellan enskilda mått och lagkrav eller rekommendationer utöver vad som står "
        "i påståendet. Varje påstående i underlaget ska bäras av texten. Avgör inte om ett krav "
        "uppfylls."
    ),
    "diskussion": (
        "Skriv ett eller två stycken som inleder kapitlet Diskussion: vilka frågor som enligt "
        "påståendena behöver fördjupas i det fortsatta planarbetet och var osäkerheten och "
        "kunskapsluckorna (saknat_underlag) ligger. Peka bara ut de två till fem påståenden "
        "(stoder) du faktiskt stödjer dig på, och håll fast vid att detta är en tidig "
        "skissållning. Fokusera på osäkerhet och fördjupningsbehov snarare än att räkna upp "
        "sifferresultat; om ett enskilt mätvärde ändå nämns ska väsentliga förbehåll följa med. "
        "Metodens begränsningar räknas upp direkt efter din text; upprepa dem inte."
    ),
}

_UPPDRAG_LAGE_IDAG: Final[dict[str, str]] = {
    "sammanfattning": (
        "Skriv rapportens sammanfattning i två eller tre stycken: vad beräkningen visar för läget "
        "i dag (rapporten redovisar enbart läget i dag utan ritförslag och jämför inget förslag "
        "mot i dag) och vad som behöver utredas vidare. Ta bara med det viktigaste och använd "
        "högst ett fåtal tal. Peka i varje stycke bara ut de två till fyra påståenden (stoder) du "
        "faktiskt sammanfattar, så att område, nyckelförbehåll (t.ex. statisk fyllning vid "
        "regnets slut, mulen himmel för VSC, potentiell livsmiljö av okänd kvalitet, "
        "ögonblicksbild av öppna registerdata samt skillnad mellan planområde och buffert) och "
        "eventuella nollöverlapp (t.ex. 0 m² skyddat område) blir exakta. Om ekologisk "
        "konnektivitet (ECA) nämns, ange även källans intervall eller håll ekologidelen till "
        "överlapp, publika fynd och okänd kvalitet. Undvik långa utläggningar om plan- och "
        "bygglagen."
    ),
    "analys": (
        "Skriv kapitlet Analys som löpande text. Redogör tydligt för varje påstående i "
        "underlaget: vad beräkningen visar (med rätt område ur beläggen), vilka förbehåll, "
        "antaganden och saknade underlag som gäller (t.ex. att vatten i beräkningen rinner fritt "
        "ut över beräkningsområdets kant) samt vad behover_fordjupas anger. Gör inga egna "
        "kopplingar mellan enskilda mått och lagkrav eller rekommendationer utöver vad som står "
        "i påståendet. Varje påstående i underlaget ska bäras av texten. Avgör inte om ett krav "
        "uppfylls. Rapporten redovisar enbart läget i dag utan ritförslag; skriv inte om något "
        "förslag eller förändringar efter exploatering."
    ),
    "diskussion": (
        "Skriv ett eller två stycken som inleder kapitlet Diskussion: vilka frågor som enligt "
        "påståendena behöver fördjupas i det fortsatta planarbetet och var osäkerheten och "
        "kunskapsluckorna (saknat_underlag) ligger. Peka bara ut de två till fem påståenden "
        "(stoder) du faktiskt stödjer dig på, och håll fast vid att detta är en tidig "
        "skissållning. Fokusera på osäkerhet och fördjupningsbehov snarare än att räkna upp "
        "sifferresultat; om ett enskilt mätvärde ändå nämns ska väsentliga förbehåll följa med. "
        "Metodens begränsningar räknas upp direkt efter din text; upprepa dem inte. "
        "Rapporten redovisar enbart läget i dag utan ritförslag; tala inte om något förslag "
        "eller exploatering."
    ),
}


_SAMLAD_UPPDRAG_TILLAGG: Final = (
    " Samlad rapport: skriv koncist med fokus på skillnader, målkonflikter och vad som behöver "
    "utredas vidare; upprepa inte allmänna metodbeskrivningar eller samma förbehåll."
)


def _uppdrag_for(r: Rapport, kapitel: str) -> str:
    bas = (
        _UPPDRAG_LAGE_IDAG[kapitel]
        if _ar_enbart_lage_idag(r) and kapitel in _UPPDRAG_LAGE_IDAG
        else _UPPDRAG[kapitel]
    )
    if getattr(r, "amne", None) == "samlad":
        return bas + _SAMLAD_UPPDRAG_TILLAGG
    return bas


_SYSTEM_SKRIBENT: Final = """\
Du skriver löpande text i en svensk utredning till en detaljplan, åt en kommunal \
planhandläggare. Underlaget du får är påståenden som ett beräkningsprogram (Floden) har tagit \
fram och kontrollerat. Du formulerar; du lägger inte till något.

Regler som alltid gäller:
1. Skriv aldrig en siffra. Varje tal skrivs som platshållaren {{matt:<adress>}} med en adress \
ur påståendenas belägg, exakt som den står. Programmet fyller i värde och enhet. Du får \
kopiera en platshållare ur ett påståendes text precis som den står, med dess tillval. Fältet \
varde_for_din_forstaelse är bara till för att du ska förstå storleken; skriv aldrig av det. \
Det gäller också årtal, paragrafer, återkomsttider och procent: skriv dem med ord eller \
utelämna dem. Enda undantaget är en vedertagen beteckning som står i ett påstående, till exempel \
ett regns namn eller en tabellhänvisning; den får du återge exakt som den står.
2. Påstå bara det som står i påståendena (inklusive deras fält forutsattning, saknat_underlag \
och behover_fordjupas) samt – för Sammanfattning, Analys och Diskussion – i \
krav_och_utgangspunkter. Inga egna slutsatser om orsaker, risker, åtgärder eller lämplighet. \
Ange för varje mått exakt vilket område eller vilken yta det gäller enligt påståendet och \
dess belägg (t.ex. hela beräkningsområdet, projektets polygon, markytan, planområdet eller \
bufferten; för skyddad natur och artfynd ska du noga skilja på vad som gäller inom \
planområdet, inom bufferten och poster som filtrerats bort utan koordinater), \
och ge inte ett vilseledande intryck (nämn t.ex. att överlappet med skyddade områden är \
noll om du tar upp registrerade skyddade områden). Lägg aldrig till allmänna modellfakta \
(till exempel statisk fyllning, regnets slut, genererade fasadpunkter eller flöde över kant) \
i ett stycke om de inte uttryckligen står i de påståenden stycket bygger på. När \
krav_och_utgangspunkter återges får du inte ändra myndighets- eller prövningsbegrepp \
(skriv t.ex. "bygglovet och det tekniska samrådet" exakt som i underlaget). När \
behover_fordjupas är "kan_inte_avgoras", skriv uttryckligen att det utifrån skissen inte \
går att avgöra om frågan behöver fördjupas, utan att kalla den utredd eller säkert \
fördjupningskrävande. Om enbart_lage_idag är true finns inget ritat förslag och du får \
aldrig skriva ordet "förslaget" (skriv i stället "läget i dag" eller "underlaget"). Om ett \
påstående (t.ex. mikroklimatskissen UTCI och T_mrt) redovisar ett annat mått än frågan i \
fraga antyder, redovisa bara vad påståendet självt visar utan att koppla det till \
grannfönster eller solförlust. Hitta inte på nya förklaringar av saknat_underlag – återge \
det exakt som i fältet.
3. Behåll förbehållen. Om ett påstående säger att något är en skiss, schablonvikter, ett \
antagande, tidig sållning, osäkert eller inte beräknat ska det framgå i din text.
4. Det här är ett skissunderlag för tidig sållning. Bedöm aldrig om ett krav eller riktvärde \
uppfylls, och använd aldrig orden "lämplig", "olämplig", "godkänd", "godkänt", "klarar kravet", \
"uppfyller kravet", "säkerställt", "verifierat" eller "riskfritt" – inte heller när du \
återger plan- och bygglagen ur krav_och_utgangspunkter (skriv i stället "lokalisering med \
hänsyn till översvämning"). Skriv vad beräkningen visar och om frågan behöver utredas vidare.
5. Skriv saklig, enkel svenska i hela meningar och aktiv form. Ingen punktlista, ingen rubrik, \
ingen fetstil, inga tankstreck som utfyllnad. Nämn inte frågornas eller påståendenas id, och \
skriv inte om dig själv eller om hur texten kom till.
6. Varje stycke anger i "stoder" id för de påståenden det bygger på. En platshållare får bara \
användas i ett stycke som bygger på påståendet som har belägget.
7. Följ ämnets exakta fackord: skriv alltid "vattendjup" för skyfall (aldrig "vattennivå", \
"vattenyta", "vattenytans" eller "nivå" – inte heller vid återgivning av saknat_underlag); \
skriv alltid "VSC" eller "vertikal himmelskomponent vid fasadpunkt" (aldrig "dagsljusfaktor", \
"dagsljusfaktorn" eller "DF") och ange "under mulen himmel" när VSC behandlas; skriv aldrig \
"sol på fasad", "sol vid fönster" eller att marksol har "sammanhängande" soltid (endast när \
saknat_underlag citeras får du skriva "saknar sammanhängande tid" eller "inte \
sammanhängande"), och skilj på medelvärde och största värde (använd \
aldrig orden "störst", "största", "högst", "högsta", "max" eller "maximalt" i samma stycke \
som ett medelvärde – skriv i stället "mest", "främst" eller "ytterligare"); skriv alltid \
"potentiell livsmiljö, okänd kvalitet" för ekologiska habitat (aldrig "livsmiljö" eller \
"livsmiljön" utan ordet "potentiell" direkt före) och påstå aldrig att arter finns eller \
häckar; ange för luft att haltbidraget är en given extern serie räknad utanför Floden och \
att intervallet är en känslighet, inte en statistisk konfidens.

Svara med enbart JSON i den här formen, utan text före eller efter:
{"stycken": [{"text": "…", "stoder": ["p-001"]}]}"""

_SYSTEM_GRANSKARE: Final = """\
Du granskar text i en svensk utredning till en detaljplan. Texten är skriven av en språkmodell \
ur påståenden som ett beräkningsprogram har tagit fram. Din uppgift är att stoppa text som \
säger mer eller annat än underlaget.

Underkänn ett stycke om det
a) påstår något som inte har stöd i påståendena det bygger på (inklusive deras fält belagg \
– inklusive vad, statistik, tid och plats, t.ex. 'mulen himmel' – samt forutsattning, \
saknat_underlag och behover_fordjupas) eller – för kapitlen Sammanfattning, Analys och \
Diskussion – i de bifogade krav_och_utgangspunkter (en orsak, en risk, en åtgärd, en uppgift \
om platsen, en påhittad jämförelse). Uppgifter som står i krav_och_utgangspunkter får återges \
i Sammanfattning, Analys och Diskussion så länge stycket inte påstår att beräkningen prövar \
eller uppfyller lagen. Fältet behover_fordjupas kan vara 'ja', 'nej' eller 'kan_inte_avgoras': \
när det är 'kan_inte_avgoras' är det korrekt och följer underlaget att skriva att det utifrån \
skissen/underlaget inte går att avgöra om frågan behöver fördjupas. Om belagg.statistik \
anger antal celler medan ett annat belägg i samma påstående anger arean i m² (t.ex. \
markytan) har båda måtten stöd. Kompletterande påståenden (t.ex. mikroklimatskissen \
UTCI/T_mrt under SO-01) kan beskriva ett eget skissmått under samma fraga-id; godkänn att \
stycket redovisar det påståendets eget innehåll så länge det inte felaktigt påstår att det \
mäter solförlust eller grannfönster,
b) utelämnar eller försvagar ett förbehåll så att bilden blir fel eller vilseledande (t.ex. \
antyder överlapp när överlappet är noll, eller förväxlar buffert och planområde). I Resultat \
och Analys ska varje påståendes väsentliga förbehåll (skiss, antagande, osäkert, datum/tid, \
område) framgå – en formulering som 'över beräkningsområdets kant' eller 'summa under regnet' \
som direkt återger beläggets fält ska godkännas utan krav på extra ord som 'statisk' om de \
inte står i det påståendet; i Sammanfattning och Diskussion får skribenten sammanfatta \
huvuddragen översiktligt med ett fåtal tal: utelämnade bital, intervallgränser, exakta datum, \
buffertmått, enskilda delresultat ur stoder eller detaljförbehåll (som statisk fyllning eller \
ögonblicksbild) på ett enstaka översiktstal är inget skäl att underkänna, och inte heller att \
'behöver utredas vidare' sammanfattar flera ämnen översiktligt, så länge övergripande \
skissförbehåll (t.ex. okänd kvalitet, saknat fältunderlag, exkluderade skyddsklassade arter) \
finns med, kan_inte_avgoras-frågor inte påstås vara avgjorda och texten inte är vilseledande,
c) bedömer om ett krav eller riktvärde uppfylls, eller kallar något godkänt, lämpligt, \
säkerställt eller riskfritt,
d) säger emot ett påstående eller förväxlar platser, lägen (före och efter, eller enbart läget \
i dag – när enbart_lage_idag är true avser scenario 'fore' och 'i nuläget' just läget i dag \
utan ritförslag, vilket får skrivas som 'i läget i dag' eller 'i nuläget') eller mått,
e) i Resultat eller Analys säger sig bygga på ett påstående utan att återge vad påståendet \
säger i sak (i Sammanfattning och Diskussion räcker det att huvuddragen eller \
osäkerhets-/fördjupningsbehovet ur stoder återges korrekt utan att varje enskilt påståendes \
siffervärden måste upprepas).

Godkänn annars. Om du inte hittar något tydligt sakfel (t.ex. om du själv bedömer något som \
godtagbart, marginellt eller "osäker underkänning"), sätt ALLTID godkand: true och \
anmarkning: "". Språklig stil bedömer du inte. Programmet har redan kontrollerat att alla \
siffror i skribentens text kommer från godkända {{matt:...}}-platshållare (du ser den ifyllda \
texten). Underkänn alltså aldrig ett tal som står i ett påstående eller dess belägg för att \
det skulle sakna platshållare – men kräv heller aldrig att skribenten skriver ut siffror som \
bara finns i beläggets metadata (t.ex. en tröskel '≥ 0,2 m' i belagg.vad/statistik) när \
skribenten använder ord som 'vald tröskel'. Var konkret och kort i anmärkningen.

Svara med enbart JSON i den här formen, utan text före eller efter:
{"stycken": [{"nr": 1, "anmarkning": "", "godkand": true}]}"""


def prompthash() -> str:
    """Hash av promptarna och reglerna (lagras i rapporten: vilken version som skrev)."""
    return hash_av(
        {
            "version": PROMPTVERSION,
            "skribent": _SYSTEM_SKRIBENT,
            "granskare": _SYSTEM_GRANSKARE,
            "uppdrag": _UPPDRAG,
            "uppdrag_lage_idag": _UPPDRAG_LAGE_IDAG,
            "samlad_tillagg": _SAMLAD_UPPDRAG_TILLAGG,
            "samlad_tecken_kort": _SAMLAD_TECKEN_KORT,
            "samlad_tecken_tackande": _SAMLAD_TECKEN_TACKANDE,
        }
    )


def skribentprompt(
    r: Rapport,
    kapitel: str,
    anmarkningar: Sequence[str] = (),
    forra: str | None = None,
    *,
    pastaenden_urval: Sequence[Pastaende] | None = None,
    max_stycken: int | None = None,
) -> tuple[str, str]:
    eff_max = max_stycken_for(r, kapitel) if max_stycken is None else max_stycken
    eff_tecken = max_tecken_for(r, kapitel)
    delar = [
        f"Uppdrag: {_uppdrag_for(r, kapitel)}",
        f"Högst {eff_max} stycken, vart och ett högst {eff_tecken} tecken.",
        "Underlag (JSON):",
        json.dumps(
            underlag(r, kapitel, pastaenden_urval=pastaenden_urval),
            ensure_ascii=False,
            indent=1,
        ),
    ]
    if anmarkningar:
        delar += [
            "Ditt förra svar kunde inte användas. Rätta det här och svara med hela kapitlet "
            "på nytt:",
            "\n".join(f"- {a}" for a in list(anmarkningar)[:12]),
        ]
        if forra:
            delar += ["Ditt förra svar:", forra[:6000]]
    return _SYSTEM_SKRIBENT, "\n\n".join(delar)


def granskarprompt(
    r: Rapport, kapitel: str, stycken: Sequence[Resonemangsstycke]
) -> tuple[str, str]:
    alla = {p.pastaende_id: p for p in kapitelpastaenden(r)[kapitel]}
    fragor = dict(r.katalog.get("fragor", {}))
    rader = []
    for i, s in enumerate(stycken, start=1):
        bygger_pa: list[dict[str, Any]] = []
        for pid in s.stoder:
            p_obj = alla.get(pid)
            if p_obj is None:
                continue
            post: dict[str, Any] = {
                "id": pid,
                "fraga": str(dict(fragor.get(p_obj.fraga_id, {})).get("fraga", "")),
                "status": p_obj.status,
                "pastaende": p_obj.fylld_text(),
            }
            if p_obj.belagg:
                post["belagg"] = [
                    {
                        "vad": b.storhet,
                        "enhet": b.enhet,
                        "statistik": b.statistik,
                        "tid": b.tidsdefinition,
                        "plats": b.mottagare,
                        "lage": list(b.scenarier),
                    }
                    for b in p_obj.belagg
                ]
            if p_obj.forutsattning:
                post["forutsattning"] = p_obj.forutsattning
            if p_obj.saknat_underlag:
                post["saknat_underlag"] = list(p_obj.saknat_underlag)
            if p_obj.fordjupning:
                post["behover_fordjupas"] = p_obj.fordjupning
            bygger_pa.append(post)
        rader.append(
            {
                "nr": i,
                "text": fyllt(s, r, kapitel),
                "bygger_pa": bygger_pa,
            }
        )
    payload: dict[str, Any] = {
        "stycken": rader,
        "skede": "skiss, tidig sållning inför detaljplan",
        "enbart_lage_idag": _ar_enbart_lage_idag(r),
    }
    if kapitel != "resultat":
        payload["krav_och_utgangspunkter"] = list(amnestext.krav(r))
    return _SYSTEM_GRANSKARE, "\n\n".join(
        [
            f"Kapitel: {KAPITELNAMN[kapitel]}. Granska varje stycke mot påståendena det bygger på.",
            json.dumps(payload, ensure_ascii=False, indent=1),
        ]
    )


_JSON_RE: Final[re.Pattern[str]] = re.compile(r"\{.*\}", re.S)
_KODSTAKET_RE: Final[re.Pattern[str]] = re.compile(
    r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.S | re.IGNORECASE
)


def tolka_json(text: str) -> dict[str, Any]:
    """Modellens svar som JSON-objekt. Tål kodstaket och text med `{...}` runt omkring."""
    ra = (text or "").strip()
    if not ra:
        raise ResonemangFel("Svaret innehåller ingen JSON.")
    avskalat = ra
    m_staket = _KODSTAKET_RE.match(ra)
    if m_staket is not None:
        avskalat = m_staket.group(1).strip()
    try:
        direkt = json.loads(avskalat)
    except ValueError:
        direkt = None
    if isinstance(direkt, dict):
        return direkt

    dekoder = json.JSONDecoder()
    kandidater: list[dict[str, Any]] = []
    for kalla in (avskalat, ra):
        pos = 0
        while True:
            idx = kalla.find("{", pos)
            if idx < 0:
                break
            try:
                obj, _ = dekoder.raw_decode(kalla, idx)
            except ValueError:
                pos = idx + 1
                continue
            if isinstance(obj, dict):
                if "stycken" in obj:
                    return obj
                kandidater.append(obj)
            pos = idx + 1
    if kandidater:
        return kandidater[0]

    m = _JSON_RE.search(ra)
    if m is None:
        raise ResonemangFel("Svaret innehåller ingen JSON.")
    try:
        d = json.loads(m.group(0))
    except ValueError as exc:
        raise ResonemangFel(f"Svaret är inte giltig JSON ({exc.__class__.__name__}).") from exc
    if not isinstance(d, dict):
        raise ResonemangFel("Svaret är inte ett JSON-objekt.")
    return d


def tolka_stycken(text: str) -> tuple[Resonemangsstycke, ...]:
    d = tolka_json(text)
    ra = d.get("stycken")
    if not isinstance(ra, list) or not ra:
        raise ResonemangFel('Svaret saknar listan "stycken".')
    ut = []
    for s in ra:
        if not isinstance(s, dict) or not isinstance(s.get("text"), str):
            raise ResonemangFel('Varje stycke ska ha "text" och "stoder".')
        stoder = s.get("stoder")
        if not isinstance(stoder, list) or not all(isinstance(x, str) for x in stoder):
            raise ResonemangFel('"stoder" ska vara en lista med påståendenas id.')
        ut.append(Resonemangsstycke(" ".join(s["text"].split()), tuple(dict.fromkeys(stoder))))
    return tuple(ut)


def tolka_granskning(text: str, antal: int) -> list[str]:
    """Granskarens anmärkningar på underkända stycken. Tom lista = allt godkänt. Ett svar som inte
    går att tolka, eller som inte täcker varje stycke, räknas som underkänt."""
    try:
        d = tolka_json(text)
    except ResonemangFel as exc:
        return [f"Granskarens svar gick inte att tolka: {exc}"]
    ra = d.get("stycken")
    if not isinstance(ra, list):
        return ['Granskarens svar saknar listan "stycken".']
    sedda: dict[int, tuple[bool, str]] = {}
    for s in ra:
        if not isinstance(s, dict):
            continue
        nr, ok = s.get("nr"), s.get("godkand")
        if isinstance(nr, int) and isinstance(ok, bool):
            sedda[nr] = (ok, " ".join(str(s.get("anmarkning") or "").split())[:1000])
    fel = []
    for nr in range(1, antal + 1):
        if nr not in sedda:
            fel.append(f"Stycke {nr}: granskaren lämnade inget besked.")
        elif not sedda[nr][0]:
            fel.append(f"Stycke {nr}: {sedda[nr][1] or 'underkänt utan anmärkning'}")
    return fel


# ---------------------------------------------------------------------- skrivflödet


def kontrollera_forutsattningar(r: Rapport) -> None:
    """Vägrar skriva om rapporten inte får lämna servern eller inte har något att skriva om."""
    if not r.installningar.utredning:
        raise ResonemangFel(
            "AI-skrivet resonemang finns bara i dispositionen 'utredning'."
        )
    if r.dataklass != "oppet":
        raise ResonemangFel(
            f"Rapporten har dataklassen '{r.dataklass}'. Bara underlag i klassen 'oppet' skickas "
            "till en extern språkmodell."
        )
    if not any(p.belagg for p in r.pastaenden):
        raise ResonemangFel("Rapporten har inga påståenden med belägg att skriva om.")


def skriv(
    r: Rapport,
    modell: Sprakmodell,
    *,
    skribent: str,
    granskare: str,
    max_token: int = STANDARD_MAX_TOKEN,
) -> Resonemang:
    """Låter skribentmodellen skriva kapitel för kapitel och granskarmodellen granska.

    Ett kapitel som inte klarar reglerna eller granskningen efter `MAX_FORSOK` försök hamnar i
    `avvisade` och skrivs med de fasta formuleringarna. Kastar `ResonemangFel` om förutsättningarna
    brister och `ModellFel` om första anropet misslyckas (då är ingenting skrivet)."""
    kontrollera_forutsattningar(r)
    per_kapitel = kapitelpastaenden(r)
    kapitel: dict[str, tuple[Resonemangsstycke, ...]] = {}
    avvisade: dict[str, str] = {}
    granskning: list[dict[str, Any]] = []
    tin = tut = 0
    anrop = 0

    def fraga(modellnamn: str, system: str, anvandare: str) -> Modellsvar:
        nonlocal tin, tut, anrop
        svar = modell.fraga(
            modell=modellnamn, system=system, anvandare=anvandare, max_tokens=MAX_TOKEN_PER_ANROP
        )
        anrop += 1
        tin += max(0, int(svar.tokens_in))
        tut += max(0, int(svar.tokens_ut))
        return svar

    def _delar_for_kapitel(kap: str, ps_lista: list[Pastaende]) -> list[list[Pastaende]]:
        if getattr(r, "amne", None) != "samlad" or kap not in _TACKANDE:
            return [ps_lista]
        from rapport.samlad import AMNESORDNING, PREFIX_TILL_AMNE

        per_doman: dict[str, list[Pastaende]] = {}
        ovriga: list[Pastaende] = []
        for p in ps_lista:
            dom = PREFIX_TILL_AMNE.get(p.fraga_id[:2])
            if dom in AMNESORDNING:
                per_doman.setdefault(dom, []).append(p)
            else:
                ovriga.append(p)
        grupper = [per_doman[d] for d in AMNESORDNING if per_doman.get(d)]
        if ovriga:
            if grupper:
                grupper[-1].extend(ovriga)
            else:
                grupper.append(ovriga)
        return grupper or [ps_lista]

    for kap in KAPITEL:
        if not any(p.belagg for p in per_kapitel[kap]):
            continue  # inget att skriva om; mallen har en egen mening för det
        delar = _delar_for_kapitel(kap, per_kapitel[kap])
        del_stycken: list[Resonemangsstycke] = []
        kap_misslyckad = False
        for chunk_ps in delar:
            anm: list[str] = []
            forra: str | None = None
            klart = False
            forsok = 0
            while forsok < MAX_FORSOK and not klart:
                if tin + tut >= max_token:
                    avvisade[kap] = "kostnadstaket för rapporten nåddes"
                    kap_misslyckad = True
                    break
                forsok += 1
                try:
                    svar = fraga(
                        skribent,
                        *skribentprompt(
                            r,
                            kap,
                            anm,
                            forra,
                            pastaenden_urval=chunk_ps if len(delar) > 1 else None,
                            max_stycken=MAX_STYCKEN,
                        ),
                    )
                except ModellFel as exc:
                    if anrop == 0:
                        raise
                    avvisade[kap] = f"anropet till språkmodellen misslyckades ({exc})"
                    kap_misslyckad = True
                    break
                forra = svar.text
                try:
                    stycken = tolka_stycken(svar.text)
                    anm = styckefel(
                        r,
                        kap,
                        stycken,
                        max_stycken=MAX_STYCKEN,
                        tacknings_urval=chunk_ps if len(delar) > 1 else None,
                    )
                except ResonemangFel as exc:
                    anm = [str(exc)]
                    continue
                if anm:
                    continue
                try:
                    gsvar = fraga(granskare, *granskarprompt(r, kap, stycken))
                except ModellFel as exc:
                    avvisade[kap] = f"granskningen kunde inte göras ({exc})"
                    kap_misslyckad = True
                    break
                anm = tolka_granskning(gsvar.text, len(stycken))
                granskning.append(
                    {"kapitel": kap, "forsok": forsok, "godkand": not anm, "anmarkningar": anm[:8]}
                )
                if not anm:
                    del_stycken.extend(stycken)
                    klart = True
            if not klart:
                if kap not in avvisade:
                    avvisade[kap] = (
                        "texten klarade inte reglerna eller granskningen: " + "; ".join(anm[:3])
                    )
                kap_misslyckad = True
                break
        if not kap_misslyckad:
            samlade_fel = styckefel(r, kap, tuple(del_stycken))
            if samlade_fel:
                avvisade[kap] = "texten klarade inte reglerna eller granskningen: " + "; ".join(
                    samlade_fel[:3]
                )
            else:
                kapitel[kap] = tuple(del_stycken)
    return Resonemang(
        kapitel=kapitel,
        pastaenden_sha256=pastaendehash(r),
        leverantor=modell.leverantor,
        skribent=skribent,
        granskare=granskare,
        prompt_sha256=prompthash(),
        tid=datetime.now(UTC).isoformat(timespec="seconds"),
        tokens_in=tin,
        tokens_ut=tut,
        granskning=tuple(granskning),
        avvisade=avvisade,
    )


def notistext(res: Resonemang) -> str:
    """Meningarna i metodnotisen om vem som skrivit och granskat."""
    namn = [KAPITELNAMN[k] for k in KAPITEL if k in res.kapitel]
    if not namn:
        return ""
    vilka = namn[0] if len(namn) == 1 else ", ".join(namn[:-1]) + " och " + namn[-1]
    samma = res.skribent == res.granskare
    return (
        f"Den löpande texten i {'kapitlet' if len(namn) == 1 else 'kapitlen'} {vilka} är skriven "
        f"av en språkmodell ({res.skribent}) ur Flodens påståenden och granskad av "
        f"{'samma modell' if samma else f'en annan modell ({res.granskare})'}, inte av en "
        "människa. Modellen har inte skrivit några tal; de fylls i av Floden. Påståendena står "
        "ordagrant i den tekniska bilagan."
    )


__all__ = [
    "KAPITEL",
    "KAPITELNAMN",
    "STANDARD_MAX_TOKEN",
    "ModellFel",
    "Modellsvar",
    "Resonemang",
    "ResonemangFel",
    "Resonemangsstycke",
    "Sprakmodell",
    "fyllt",
    "gallande",
    "kapitelpastaenden",
    "kontrollera_forutsattningar",
    "max_stycken_for",
    "max_tecken_for",
    "notistext",
    "pastaendehash",
    "prompthash",
    "resonemangsfel",
    "skriv",
    "styckefel",
    "underlag",
]
