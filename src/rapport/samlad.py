# ruff: noqa: E501
"""Hjälpmodul för samlade flerområdesrapporter (`amne = "samlad"`) och hård bullerspärr.

Håller `skissmall.py`, `skissrapport.py`, `amnestext.py`, `skisskontroll.py` och `webbflode.py`
små och bakåtkompatibla med enskilda ämnesrapporter (`skyfall`, `dagsljus`, `ekologi`, `luft`).

Principer:
- Endast körbara ämnen med verkligt underlag ingår; inga tal gissas eller interpoleras.
- `buller` / `buller.nord2000` är alltid spärrat så länge `NORD2000_KONFORM = False` eller
  `RAPPORT_SPARRAD = True` (`rapport.r2_domaner.buller_spar()`).
"""

from __future__ import annotations

import contextlib
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from rapport.pastaende import Belagg, formatera_tal, standardsteg

if TYPE_CHECKING:
    from rapport.skissmall import Dokument, Nyckeltal
    from rapport.skissrapport import Karta, PlanerarFigurer, Rapport, RapportTjanst

KORBARA_AMNEN: Final[tuple[str, ...]] = ("skyfall", "dagsljus", "ekologi", "luft", "buller")
RAPPORTAMNEN: Final[tuple[str, ...]] = (*KORBARA_AMNEN, "samlad")
AMNESORDNING: Final[tuple[str, ...]] = ("skyfall", "dagsljus", "ekologi", "luft", "buller")

AMNES_ETIKETT: Final[dict[str, str]] = {
    "skyfall": "Skyfall",
    "dagsljus": "Dagsljus och sol",
    "ekologi": "Ekologi",
    "luft": "Luft",
    "buller": "Buller",
}

AMNE_TILL_PREFIX: Final[dict[str, tuple[str, ...]]] = {
    "skyfall": ("SK",),
    "dagsljus": ("DL", "SO"),
    "ekologi": ("EK",),
    "luft": ("LU",),
    "buller": ("BU",),
}

PREFIX_TILL_AMNE: Final[dict[str, str]] = {
    "SK": "skyfall",
    "DL": "dagsljus",
    "SO": "dagsljus",
    "EK": "ekologi",
    "LU": "luft",
    "BU": "buller",
}


# ---------------------------------------------------------------------- bullerspärr


def ar_buller_amne(amne: str) -> bool:
    """Sant om ämnet syftar på buller eller Nord2000."""
    return str(amne).strip().lower() in ("buller", "buller.nord2000")


def buller_sparr_info() -> dict[str, Any]:
    """Aktuell spärr- och skissstatus för buller direkt från `buller.losare_k21` och `r2_domaner`."""
    from buller.losare_k21 import METODSTATUS, NORD2000_KONFORM, RAPPORT_SPARRAD
    from rapport.r2_domaner import buller_brasklapp, buller_spar

    sparr = buller_spar()
    ar_sparrat = sparr is not None or bool(RAPPORT_SPARRAD)
    brasklapp = buller_brasklapp()
    return {
        "sparrad": ar_sparrat,
        "skissrapport_tillaten": not ar_sparrat,
        "namn": "Buller",
        "skal": sparr or brasklapp,
        "brasklapp": brasklapp,
        "metodstatus": str(METODSTATUS),
        "nord2000_konform": bool(NORD2000_KONFORM),
        "rapport_sparrad": bool(RAPPORT_SPARRAD),
    }


def buller_avvisningsmeddelande() -> str:
    """Tydligt avvisningsbesked när `buller` är spärrat (t.ex. om RAPPORT_SPARRAD sätts True)."""
    info = buller_sparr_info()
    return (
        f"Buller är spärrat för rapport (NORD2000_KONFORM = {info['nord2000_konform']}, "
        f"RAPPORT_SPARRAD = {info['rapport_sparrad']}). {info['skal']}"
    )


def buller_uteslutningstext() -> str:
    """Fast skiss-brasklapp för buller (`NORD2000_KONFORM = False`, testsvit N 33/80)."""
    from buller.losare_k21 import NORD2000_KONFORM, RAPPORT_SPARRAD

    if RAPPORT_SPARRAD:
        return (
            "Buller (buller.nord2000) är spärrat och ingår inte i denna samlade rapport "
            f"(NORD2000_KONFORM = {NORD2000_KONFORM}, RAPPORT_SPARRAD = {RAPPORT_SPARRAD}): "
            "Nord2000-kärnan har inte godkänts i testsvit N och inga bullervärden eller ljudnivåer "
            "redovisas därför."
        )
    return (
        "Buller (buller.nord2000) har metodstatus skiss och är inte Nord2000-konformt "
        f"(NORD2000_KONFORM = {NORD2000_KONFORM}, RAPPORT_SPARRAD = {RAPPORT_SPARRAD}, testsvit "
        "grupp N 33/80 godkända; Rust-kärnan antar homogen atmosfär). Resultaten är orienterande "
        "och får inte användas för formell riktvärdesprövning."
    )


# ---------------------------------------------------------------------- ämnes- och körningsuppslag


def amne_for_tabell_losare(losare: str) -> str | None:
    """Mappar lösarnamn i K20-resultat till rapportämne."""
    ren = str(losare or "").strip()
    if ren.startswith("vatten."):
        return "skyfall"
    if ren.startswith("dagsljus.") or ren == "mikroklimat.utci":
        return "dagsljus"
    if ren.startswith("ekologi."):
        return "ekologi"
    if ren.startswith("luft."):
        return "luft"
    if ren.startswith("buller."):
        return "buller"
    return None


def korning_amnen(k: Mapping[str, Any]) -> tuple[str, ...]:
    """Körbara rapportämnen som finns i en körningspost `k`."""
    funna = {
        a_amne
        for a in k.get("analyser", ())
        if (a_amne := amne_for_tabell_losare(str(a.get("losare", "")))) is not None
    }
    return tuple(a for a in AMNESORDNING if a in funna)


def amne_for_korning(k: Mapping[str, Any], fallback: str = "skyfall") -> str:
    """Primärt rapportämne för en körningspost."""
    amnen = korning_amnen(k)
    return amnen[0] if amnen else fallback


def korning_for_amne(r: Rapport, amne: str) -> dict[str, Any] | None:
    """Första körningsposten i `r.korningar` som innehåller analyser för `amne`."""
    for k in r.korningar:
        if amne in korning_amnen(k):
            return k
    return None


def aktiva_amnen(r: Rapport) -> tuple[str, ...]:
    """Aktiva rapportämnen i `r` i fast ordning (`skyfall`, `dagsljus`, `ekologi`, `luft`).

    För enämnesrapporter returneras `(r.amne,)` oförändrat för 100 % bakåtkompatibilitet.
    """
    r_amne = getattr(r, "amne", None)
    if r_amne is not None and r_amne != "samlad":
        return (str(r_amne),)
    funna: set[str] = set()
    r_amnen = getattr(r, "amnen", None)
    if r_amnen is not None:
        for a in r_amnen:
            norm = "dagsljus" if a == "sol" else str(a)
            if norm in KORBARA_AMNEN:
                funna.add(norm)
    b = getattr(r, "bestallning", None)
    if b is not None:
        for a in getattr(b, "amnen", ()):
            norm = "dagsljus" if a == "sol" else str(a)
            if norm in KORBARA_AMNEN:
                funna.add(norm)
    for k in getattr(r, "korningar", ()):
        funna.update(korning_amnen(k))
    for fid in getattr(r, "fragor", ()):
        pref = str(fid)[:2]
        if pref in PREFIX_TILL_AMNE:
            funna.add(PREFIX_TILL_AMNE[pref])
    for met in getattr(r, "metoder", ()):
        a = amne_for_tabell_losare(str(met.get("losare", "")))
        if a is not None:
            funna.add(a)
    if not funna:
        return KORBARA_AMNEN
    return tuple(a for a in AMNESORDNING if a in funna)


def amne_for_karta(r: Rapport, k: Karta) -> str:
    """Rapportämnet för en specifik `Karta` (löser upp per karta i samlade rapporter)."""
    r_amne = getattr(r, "amne", None)
    if r_amne is not None and r_amne != "samlad":
        return str(r_amne)
    for kp in getattr(r, "korningar", ()):
        if kp.get("korning_id") == k.korning_id:
            for a in kp.get("analyser", ()):
                if a.get("analys") == k.analys:
                    hittat = amne_for_tabell_losare(str(a.get("losare", "")))
                    if hittat is not None:
                        return hittat
    roll = str((k.meta or {}).get("roll") or "")
    if roll in ("max_djup", "hastighet", "ankomsttid", "fara"):
        return "skyfall"
    if roll in (
        "soltimmar",
        "sammanhangande_soltimmar",
        "svf",
        "vsc_fasad",
        "vsc",
        "utci_c",
        "utci",
        "t_mrt_c",
    ):
        return "dagsljus"
    if roll in ("stromtathet", "kansighet", "gyf"):
        return "ekologi"
    if roll in ("luft_skiss", "no2_arsmedel", "arsmedel", "komfortklass", "faraklass", "forstarkning"):
        return "luft"
    if roll in ("ekvivalent_ljudniva", "ekvivalent_ljudniva_dba", "buller", "ljudniva", "laeq"):
        return "buller"
    analys = str(getattr(k, "analys", "") or "").lower()
    lager_id = str(getattr(k, "lager_id", "") or "").lower()
    if "ekologi" in analys or "ekologi" in lager_id or "gyf" in analys:
        return "ekologi"
    if "dagsljus" in analys or "sol" in analys or "vsc" in analys or "utci" in analys:
        return "dagsljus"
    if "luft" in analys:
        return "luft"
    if "buller" in analys or "buller" in lager_id or "ljud" in lager_id:
        return "buller"
    return "skyfall"


def auto_korning_for_belagg(r: Rapport, adress: str) -> str | None:
    """Försöker entydigt lösa `korning_id` för ett belägg när rapporten har flera körningar."""
    korningar = list(r.korningar)
    if len(korningar) == 1:
        return str(korningar[0]["korning_id"])
    delar = [d.strip() for d in adress.split(".") if d.strip()]
    if not delar:
        return None
    rot = delar[0]

    def _for_doman(doman: str) -> str | None:
        kand = [str(k["korning_id"]) for k in korningar if doman in korning_amnen(k)]
        return kand[0] if len(kand) == 1 else None

    if rot in ("ekojamforelse", "ekonatverk", "ekoskrivbord", "gyf"):
        return _for_doman("ekologi")
    if rot in ("fasad", "fasadjamforelse", "utci"):
        return _for_doman("dagsljus")
    if rot == "jamforelse" and len(delar) >= 2:
        jnamn = delar[1]
        kand = [
            str(k["korning_id"])
            for k in korningar
            if any(j.get("namn") == jnamn for j in k.get("jamforelser", ()))
        ]
        return kand[0] if len(kand) == 1 else None
    if rot == "omrade" and len(delar) >= 4:
        if delar[2] == "skillnad":
            jnamn = delar[3]
            kand = [
                str(k["korning_id"])
                for k in korningar
                if any(j.get("namn") == jnamn for j in k.get("jamforelser", ()))
            ]
            return kand[0] if len(kand) == 1 else None
        analys = delar[2]
        kand = [
            str(k["korning_id"])
            for k in korningar
            if any(a.get("analys") == analys for a in k.get("analyser", ()))
        ]
        if len(kand) == 1:
            return kand[0]
        if len(delar) >= 5 and delar[4] == "soltimmar":
            return _for_doman("dagsljus")
        if len(delar) >= 5 and delar[4] == "max_djup":
            return _for_doman("skyfall")
    if rot == "matvarde" and len(delar) >= 2:
        analys = delar[1]
        kand = [
            str(k["korning_id"])
            for k in korningar
            if any(a.get("analys") == analys for a in k.get("analyser", ()))
        ]
        if len(kand) == 1:
            return kand[0]
        if analys.startswith("luft") or any(
            s in adress
            for s in (
                "lagst_antal_dygn",
                "hogst_antal_dygn",
                "over_dygnsnorm",
                "dygnsnorm",
                "bakgrund_ug_m3",
                "arsmedel_",
                "p90_4_",
            )
        ):
            return _for_doman("luft")
        if any(s in adress for s in ("eca_m2", "antal_flackar", "total_habitat_area_m2")):
            return _for_doman("ekologi")
        if any(s in adress for s in ("max_djup_m", "regn_mm", "avtappning_mm_h")):
            return _for_doman("skyfall")
        if any(
            s in adress
            for s in (
                "laeq_",
                "fasad_la",
                "andel_over_55",
                "andel_over_60",
                "antal_vagsegment",
                "antal_bullerskarmar",
                "antal_fasadpunkter",
            )
        ):
            return _for_doman("buller")
    return None


# ---------------------------------------------------------------------- texter för samlad rapport


def samlad_amnesnamn(r: Rapport) -> str:
    aktiva = aktiva_amnen(r)
    etiketter = [AMNES_ETIKETT[a] for a in aktiva if a in AMNES_ETIKETT]
    if not etiketter:
        return "Samlad utredning"
    return f"Samlad utredning ({', '.join(etiketter)})"


def samlad_fragenamn(r: Rapport) -> str:
    aktiva = aktiva_amnen(r)
    namn_map = {
        "skyfall": "skyfalls-",
        "dagsljus": "dagsljus- och sol-",
        "ekologi": "ekologi-",
        "luft": "luft-",
        "buller": "buller-",
    }
    if len(aktiva) == 1:
        return {
            "skyfall": "skyfallsfrågorna",
            "dagsljus": "dagsljus- och solfrågorna",
            "ekologi": "ekologifrågorna",
            "luft": "luftfrågorna",
            "buller": "bullerfrågorna",
        }.get(aktiva[0], "planeringsfrågorna")
    delar = [namn_map[a] for a in aktiva if a in namn_map]
    if not delar:
        return "planeringsfrågorna"
    sista = delar[-1].rstrip("-") + "frågorna"
    if len(delar) == 1:
        return sista
    fore = ", ".join(d.rstrip("-") for d in delar[:-1])
    return f"{fore}- och {sista}"


def samlad_ingress(r: Rapport, sbk: bool, demo: bool) -> str:
    from rapport.amnestext import _syftesmening, _urvalstext
    from rapport.bestallning import MOTTAGARTEXT

    aktiva = aktiva_amnen(r)
    amnen_txt = ", ".join(AMNES_ETIKETT[a].lower() for a in aktiva if a in AMNES_ETIKETT)
    b = r.bestallning
    if b is None:
        delar = [
            f"Underlaget är en samlad tidig sållning inom {amnen_txt} för förslaget."
            if sbk
            else f"Skissunderlag för samlad tidig sållning inom {amnen_txt}.",
            "Det visar vilka frågor som behöver utredas vidare och vilket underlag som saknas. "
            "Underlaget prövar inte förslaget mot krav.",
        ]
    else:
        roll = MOTTAGARTEXT[b.mottagare_roll]
        delar = [
            _syftesmening(b.syfte, sbk),
            {
                "planhandlaggare": (
                    f"Det är ett samlat underlag inom {amnen_txt} skrivet för planhandläggaren: "
                    "det visar vilka frågor som behöver utredas vidare i planarbetet och vilket "
                    "underlag som saknas."
                ),
                "byggaktor": (
                    f"Det är ett samlat underlag inom {amnen_txt} skrivet för byggaktören: "
                    "det visar vad beräkningarna säger om förslaget och vilket underlag "
                    "byggaktören behöver ta fram i det fortsatta arbetet."
                ),
                "granskare": (
                    f"Det är ett samlat underlag inom {amnen_txt} skrivet för granskaren: "
                    "varje tal har ett belägg i bilagan, så att beräkningen kan följas från "
                    "karta och tabell till körning och fil."
                ),
            }[b.mottagare_roll],
            _urvalstext(r, roll),
            "Underlaget prövar inte förslaget mot krav.",
        ]
    delar.append(buller_uteslutningstext())
    text = " ".join(delar)
    if demo:
        text += (
            " Demokvarteret är påhittat. Inga verkliga data eller byggnader ingår."
            if sbk
            else " Demokvarteret är påhittat; inga verkliga data eller byggnader."
        )
    return text


def samlad_resultatintro(r: Rapport, sbk: bool, bilref: str) -> str:
    from rapport.amnestext import EKOLOGI_ETIKETT

    aktiva = aktiva_amnen(r)
    delar: list[str] = []
    if sbk:
        delar.append(
            "Nedan redovisas resultaten samlat för de körbara ämnesområden som ingår i beställningen. "
            f"Talen i texten är framräknade av Floden och varje tal har ett belägg i {bilref}."
        )
    else:
        delar.append(
            "Resultatet redovisas samlat per körbart ämnesområde. Talen är ifyllda av Floden ur "
            f"körningarna; varje tal har ett belägg i {bilref}."
        )
    if "skyfall" in aktiva:
        delar.append("Skyfall visar största vattendjup över mark i meter (m).")
    if "dagsljus" in aktiva:
        delar.append("Dagsljus och sol visar direkt sol på marken (timmar per dygn) samt VSC vid fasad.")
    if "ekologi" in aktiva:
        delar.append(
            f"Ekologi visar strömtäthet (flaskhalsar) för {EKOLOGI_ETIKETT}, inte verkliga arters förekomst."
        )
    if "luft" in aktiva:
        delar.append(
            "Luft redovisas som skissunderlag (PM10-känslighetsintervall, 3D-spridning/vindkomfort eller gaturumsskiss); "
            "ingen statistisk konfidens."
        )
    if "buller" in aktiva:
        delar.append(
            "Buller visar orienterande ekvivalent ljudnivå LAeq,24h och fasadnivåer i skissläge "
            "(NORD2000_KONFORM = False, homogen atmosfär)."
        )
    delar.append(buller_uteslutningstext())
    return " ".join(delar)


def samlad_osakerhet(r: Rapport, sbk: bool, bilaga1: str) -> tuple[str, list[str]]:
    from rapport.amnestext import osakerhet as enskild_osakerhet

    @contextlib.contextmanager
    def _als(amne_v: str) -> Any:
        # Använd samma fastställda texter som enskilda rapporter utan att duplicera dem.
        yield r.med(amne=amne_v)

    aktiva = aktiva_amnen(r)
    punkter: list[str] = []
    inledning = (
        "Resultatet ska läsas med följande begränsningar:" if sbk else "Begränsningar:"
    )
    for amne in aktiva:
        if amne in ("dagsljus", "ekologi", "luft", "buller"):
            with _als(amne) as sub_r:
                _inl, sub_osak = enskild_osakerhet(sub_r, sbk, bilaga1)
            for punkt in sub_osak:
                if punkt.startswith((f"{bilaga1} anger", "Varje beläggs tidsdefinition")):
                    continue
                punkter.append(punkt)
        elif amne == "skyfall":
            statisk = any(
                a["losare"] == "vatten.statisk_fyllning"
                for k in r.korningar
                for a in k.get("analyser", ())
            )
            if sbk:
                punkter.extend(
                    [
                        "Skyfall: Beräkningen är en statisk fyllning (visar läget vid regnets slut, utan förlopp eller hastighet)."
                        if statisk
                        else "Skyfall: Dynamisk beräkning med förenklad koppling till ledningsnätet med schablonmässigt ledningsavdrag.",
                        "Skyfall: Resultaten påverkas av höjdmodellens årgång och upplösning, antagen infiltration, ledningsavdrag och valt regn. Vattendjup anges över markytan, inte vattennivå i RH 2000; taken räknas inte som mark i jämförelsen.",
                    ]
                )
            else:
                punkter.extend(
                    [
                        "Skyfall: Statisk fyllning utan förlopp eller hastighet."
                        if statisk
                        else "Skyfall: Dynamisk beräkning med schablonmässigt ledningsavdrag.",
                        "Skyfall: Vattendjupet är djup över markytan (inte RH 2000); taken räknas inte som mark.",
                    ]
                )
    punkter.append(
        f"{bilaga1} anger för varje tal vad det mäter och vilken körning och fil det kommer ur."
        if sbk
        else f"Varje beläggs tidsdefinition och statistik står i {bilaga1}."
    )
    return inledning, list(dict.fromkeys(punkter))


def samlad_krav(r: Rapport) -> tuple[str, ...]:
    from rapport.amnestext import _KRAV, _KRAV_SLUT

    aktiva = aktiva_amnen(r)
    ut: list[str] = []
    for a in aktiva:
        ut.extend(_KRAV.get(a, ()))
    ut.append(buller_uteslutningstext())
    ut.append(_KRAV_SLUT)
    return tuple(dict.fromkeys(ut))


# ---------------------------------------------------------------------- nyckeltal, faktaruta & R2-block


def _hitta_belagg(r: Rapport, *nyckelord: str) -> Belagg | None:
    for p in r.pastaenden:
        for b in p.belagg:
            if all(k in b.adress for k in nyckelord):
                return b
    return None


def _fmt_belagg(b: Belagg, *, tecken: bool = False) -> str:
    s = standardsteg(b.enhet, b.varde, b.upplosning)
    return formatera_tal(b.varde, b.enhet, s, tecken=tecken)


def _fmt_yta(varde_m2: float, cell_m: float = 1.0) -> str:
    steg = max(1.0, cell_m * cell_m)
    return formatera_tal(varde_m2, "m²", steg)


def bygg_samlad_nyckeltal(
    r: Rapport,
    pf: PlanerarFigurer,
    antal: Mapping[str, int],
) -> list[Nyckeltal]:
    """Väljer upp till 3 verifierade nyckeltal från aktiva domäner + frågor-kort (max 4)."""
    from rapport.skissmall import Nyckeltal

    aktiva = aktiva_amnen(r)
    kort: list[Nyckeltal] = []
    if "skyfall" in aktiva:
        tr = pf.trosklar_efter or pf.trosklar_fore
        if tr is not None:
            djup_v = (
                pf.projekt_max_djup_utan_schakt_m
                if (pf.schakt_inom_projekt and pf.projekt_max_djup_utan_schakt_m is not None)
                else tr.max_djup_m
            )
            kort.append(
                Nyckeltal(
                    "Största vattendjup",
                    formatera_tal(djup_v, "m", 0.01),
                    f"≥ 20 cm: {_fmt_yta(tr.yta_over_0_2m_m2, tr.cellstorlek_m)}",
                    "234B66",
                )
            )
        elif (b_djup := _hitta_belagg(r, "omrade.projektomrade.", ".max_djup.max") or _hitta_belagg(r, ".max_djup_m")) is not None:
            kort.append(Nyckeltal("Största vattendjup", _fmt_belagg(b_djup), "skyfall över mark", "234B66"))

    if "dagsljus" in aktiva:
        b_sol = _hitta_belagg(r, "omrade.hela_omradet.", ".soltimmar.medel")
        if b_sol is not None:
            kort.append(Nyckeltal("Soltimmar (medel)", _fmt_belagg(b_sol), "direkt sol på marken", "8C5A00"))

    if "ekologi" in aktiva:
        b_deca = _hitta_belagg(r, "ekojamforelse.", ".delta_eca_procent")
        b_eca = _hitta_belagg(r, ".eca_m2")
        if b_deca is not None:
            kort.append(Nyckeltal("Förändring av ECA", _fmt_belagg(b_deca, tecken=True), "ekologisk konnektivitet", "2F4A2C"))
        elif b_eca is not None:
            kort.append(Nyckeltal("Habitatyta (ECA)", _fmt_belagg(b_eca), "potentiell livsmiljö", "2F4A2C"))

    if "luft" in aktiva and len(kort) < 3:
        b_e_lo = _hitta_belagg(r, "mkn_efter", ".lagst_antal_dygn") or _hitta_belagg(r, "mkn_fore", ".lagst_antal_dygn")
        b_e_hi = _hitta_belagg(r, "mkn_efter", ".hogst_antal_dygn") or _hitta_belagg(r, "mkn_fore", ".hogst_antal_dygn")
        b_halt = _hitta_belagg(r, ".max_arsmedel_ug_m3")
        if b_e_lo is not None and b_e_hi is not None:
            v_lo = formatera_tal(b_e_lo.varde, None, 1.0, visa_enhet=False)
            v_hi = formatera_tal(b_e_hi.varde, "dygn", 1.0)
            kort.append(Nyckeltal("PM10 över gräns", f"{v_lo}–{v_hi}", "känslighetsintervall", "4A7D8C"))
        elif b_halt is not None:
            kort.append(Nyckeltal("Max årsmedelhalt (skiss)", _fmt_belagg(b_halt), "luft.halt skiss", "4A7D8C"))

    if "buller" in aktiva and len(kort) < 3:
        b_bull = _hitta_belagg(r, ".fasad_laeq_max_dba") or _hitta_belagg(r, ".laeq_max_dba")
        if b_bull is not None:
            kort.append(
                Nyckeltal("Högsta ljudnivå (skiss)", _fmt_belagg(b_bull), "NORD2000_KONFORM = False", "8F3025")
            )

    return kort[:3]


def bygg_samlad_faktaruta_punkter(
    r: Rapport,
    pf: PlanerarFigurer,
) -> list[str]:
    """Konkreta punkter per aktivt ämne + spärrbesked för buller till samlad faktaruta/sammanfattning."""
    aktiva = aktiva_amnen(r)
    punkter: list[str] = []

    if "skyfall" in aktiva:
        tr = pf.trosklar_efter or pf.trosklar_fore
        if tr is not None:
            djup_v = (
                pf.projekt_max_djup_utan_schakt_m
                if (pf.schakt_inom_projekt and pf.projekt_max_djup_utan_schakt_m is not None)
                else tr.max_djup_m
            )
            punkter.append(
                f"Skyfall: Största beräknade vattendjup är {formatera_tal(djup_v, 'm', 0.01)} "
                f"(markyta ≥ 20 cm: {_fmt_yta(tr.yta_over_0_2m_m2, tr.cellstorlek_m)}, "
                f"≥ 30 cm: {_fmt_yta(tr.yta_over_0_3m_m2, tr.cellstorlek_m)})."
            )
        elif (b_d := _hitta_belagg(r, "omrade.projektomrade.", ".max_djup.max") or _hitta_belagg(r, ".max_djup_m")) is not None:
            punkter.append(f"Skyfall: Största beräknade vattendjup är {_fmt_belagg(b_d)}.")
        else:
            punkter.append("Skyfall: Tidig skyfallssållning över beräkningsområdet.")

    if "dagsljus" in aktiva:
        b_sol = _hitta_belagg(r, "omrade.hela_omradet.", ".soltimmar.medel")
        b_forl = _hitta_belagg(r, "jamforelse.", "yta_minskning_over_1h_m2") or _hitta_belagg(r, "jamforelse.", "yta_minskning_m2")
        if b_sol is not None and b_forl is not None:
            punkter.append(
                f"Dagsljus och sol: Direkt sol på marken ligger i medel kring {_fmt_belagg(b_sol)} per dygn "
                f"och markyta med minskad sol uppgår till {_fmt_belagg(b_forl)}."
            )
        elif b_sol is not None:
            punkter.append(
                f"Dagsljus och sol: Direkt sol på marken ligger i medel kring {_fmt_belagg(b_sol)} per dygn "
                "och kompletteras av VSC vid fasadpunkter."
            )
        else:
            punkter.append("Dagsljus och sol: Tidig sållning av soltimmar på mark och VSC vid fasad.")

    if "ekologi" in aktiva:
        b_eca = _hitta_belagg(r, ".eca_m2")
        b_dp = _hitta_belagg(r, "ekojamforelse.", ".delta_eca_procent")
        if b_eca is not None and b_dp is not None:
            punkter.append(
                f"Ekologi: Modellerad sammanhängande habitatarea (potentiell livsmiljö, okänd kvalitet) "
                f"är {_fmt_belagg(b_eca)} och ändras med {_fmt_belagg(b_dp, tecken=True)}."
            )
        elif b_eca is not None:
            punkter.append(
                f"Ekologi: Modellerad sammanhängande habitatarea (potentiell livsmiljö, okänd kvalitet) "
                f"är {_fmt_belagg(b_eca)}."
            )
        else:
            punkter.append("Ekologi: Tidig sållning av spridningssamband för potentiell livsmiljö, okänd kvalitet.")

    if "luft" in aktiva:
        b_halt = _hitta_belagg(r, ".max_arsmedel_ug_m3")
        b_vk = _hitta_belagg(r, ".forstarkning_max")
        if b_halt is not None:
            punkter.append(
                f"Luft (skiss): Högsta modellerade årsmedelhalt är {_fmt_belagg(b_halt)} (3D-spridning i skissläge)."
            )
        elif b_vk is not None:
            punkter.append(
                f"Luft / vindkomfort (skiss): Största vindförstärkning U_lok/U_ref är {_fmt_belagg(b_vk)} (NEN 8100/Lawson; ingen svensk norm)."
            )
        else:
            punkter.append(
                "Luft (PM10): Känslighetsintervall mot dygnsnormen ur givna externa timserier och angiven "
                "bakgrundshalt (ingen statistisk konfidens)."
            )

    if "buller" in aktiva:
        b_bmax = _hitta_belagg(r, ".laeq_max_dba")
        b_fmax = _hitta_belagg(r, ".fasad_laeq_max_dba")
        if b_bmax is not None and b_fmax is not None:
            punkter.append(
                f"Buller (skiss, NORD2000_KONFORM = False): Orienterande LAeq,24h på mark upp till "
                f"{_fmt_belagg(b_bmax)} och vid fasad {_fmt_belagg(b_fmax)}; ej verifierad mot testsvit N."
            )
        elif b_bmax is not None:
            punkter.append(
                f"Buller (skiss, NORD2000_KONFORM = False): Orienterande LAeq,24h upp till {_fmt_belagg(b_bmax)}; "
                "ej verifierad mot testsvit N."
            )
        else:
            punkter.append(f"Buller (skiss): {buller_uteslutningstext()}")
    else:
        punkter.append(f"Buller (brasklapp): {buller_uteslutningstext()}")
    return punkter


def lagg_till_samlad_luft_skiss(
    dok: Dokument,
    r: Rapport,
    tj: RapportTjanst,
    *,
    sbk: bool,
    rubrik: Any,
) -> None:
    """Lägger till eventuell projektsparad `luft_skiss` / `luft.halt` / `luft.vindkomfort`-översikt."""
    from rapport.referensflode_luft import (
        las_luft_halt_underlag,
        las_luft_skiss_underlag,
        las_luft_vindkomfort_underlag,
    )
    from rapport.skissmall import Tabell

    aktiva = aktiva_amnen(r)
    if "luft" not in aktiva:
        if r.amne != "samlad":
            return
        b = getattr(r, "bestallning", None)
        if b is not None and "luft" not in getattr(b, "amnen", ()):
            return
        expl_amnen = getattr(r, "amnen", None)
        if expl_amnen is not None and "luft" not in ("dagsljus" if a == "sol" else a for a in expl_amnen):
            return
        from rapport.korningsval import korningar_for

        har_luft_mkn = False
        with contextlib.suppress(Exception):
            har_luft_mkn = bool(korningar_for(tj, r.projekt, "luft"))
        if har_luft_mkn:
            return

    pm: Path | None = None
    k_luft = korning_for_amne(r, "luft") or (r.korningar[0] if r.korningar else None)
    if k_luft is not None and hasattr(tj, "_hitta_projektmapp_for_korning"):
        with contextlib.suppress(Exception):
            pm = tj._hitta_projektmapp_for_korning(str(k_luft["korning_id"]), projekt=r.projekt)  # noqa: SLF001

    luft_skiss = las_luft_skiss_underlag(pm)
    halt_rader: list[dict[str, Any]] = []
    vind_rader: list[dict[str, Any]] = []
    for k in r.korningar:
        try:
            utmapp = tj.kalla.utmapp(str(k["korning_id"]))
        except Exception:  # noqa: BLE001
            continue
        halt_rader.extend(las_luft_halt_underlag(utmapp))
        vind_rader.extend(las_luft_vindkomfort_underlag(utmapp))

    if luft_skiss is None and not halt_rader and not vind_rader:
        return

    rader: list[tuple[str, str, str]] = []
    if luft_skiss is not None:
        tot = luft_skiss.get("totalt") or {}
        metodst = str(luft_skiss.get("metodstatus") or "skiss")
        for nyckel, etikett in (
            ("no2_arsmedel_ug_m3", "Total NO₂ årsmedel (luft_skiss)"),
            ("pm10_arsmedel_ug_m3", "Total PM10 årsmedel (luft_skiss)"),
            ("pm10_dygn_90_4_ug_m3", "Total PM10 dygn 90,4-percentil (luft_skiss)"),
        ):
            v = tot.get(nyckel)
            if isinstance(v, int | float) and not isinstance(v, bool):
                rader.append((etikett, formatera_tal(float(v), "µg/m³", 0.1), metodst))
    for h in halt_rader:
        v = h.get("max_arsmedel_ug_m3")
        if isinstance(v, int | float) and not isinstance(v, bool):
            rader.append(
                (
                    f"3D-spridning luft.halt ({h.get('scenario')}, {h.get('amne')})",
                    formatera_tal(float(v), "µg/m³", 0.01),
                    str(h.get("metodstatus") or "skiss"),
                )
            )
    for v_post in vind_rader:
        fmax = v_post.get("forstarkning_max")
        if isinstance(fmax, int | float) and not isinstance(fmax, bool):
            rader.append(
                (
                    f"Vindkomfort luft.vindkomfort ({v_post.get('scenario')})",
                    formatera_tal(float(fmax), None, 0.01, visa_enhet=False),
                    str(v_post.get("metodstatus") or "skiss"),
                )
            )
    if not rader:
        return
    rubrik(2, "" if sbk else "", "Kompletterande luft- och vindunderlag (skiss)")
    dok.stycke(
        "Kompletterande deterministiskt skissunderlag från projektets sparade luft- och vindberäkningar "
        "(metodstatus: skiss).",
        "liten",
    )
    dok.block.append(
        Tabell(
            ("Mått", "Beräknat värde", "Status"),
            tuple(rader),
            (0.55, 0.25, 0.20),
            liten=True,
        )
    )


def lagg_till_samlad_buller_notis(
    dok: Dokument,
    r: Rapport,
    *,
    sbk: bool,
    rubrik: Any,
) -> None:
    """Lägger till uttrycklig skiss-brasklapp för buller i samlade och fristående bullerrapporter."""
    if r.amne not in ("samlad", "buller"):
        return
    from buller.losare_k21 import RAPPORT_SPARRAD

    titel = "Buller (spärrat ämne)" if RAPPORT_SPARRAD else "Buller (skiss – NORD2000_KONFORM = False)"
    rubrik(2, "" if not sbk else "", titel)
    dok.stycke(buller_uteslutningstext(), "notis")


__all__ = [
    "AMNESORDNING",
    "AMNES_ETIKETT",
    "AMNE_TILL_PREFIX",
    "KORBARA_AMNEN",
    "PREFIX_TILL_AMNE",
    "RAPPORTAMNEN",
    "aktiva_amnen",
    "amne_for_karta",
    "amne_for_korning",
    "amne_for_tabell_losare",
    "ar_buller_amne",
    "auto_korning_for_belagg",
    "buller_avvisningsmeddelande",
    "buller_sparr_info",
    "buller_uteslutningstext",
    "bygg_samlad_faktaruta_punkter",
    "bygg_samlad_nyckeltal",
    "korning_amnen",
    "korning_for_amne",
    "lagg_till_samlad_buller_notis",
    "lagg_till_samlad_luft_skiss",
    "samlad_amnesnamn",
    "samlad_fragenamn",
    "samlad_ingress",
    "samlad_krav",
    "samlad_osakerhet",
    "samlad_resultatintro",
]
