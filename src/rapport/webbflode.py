# ruff: noqa: E501
"""Referensflödet för rapporter som skapas i webben (utan AI): påståenden ur körningens egna scenarier.

`rapport.referensflode` (skyfall) och `rapport.referensflode_dagsljus` är skrivna för demokvarteret
(scenarierna `fore`/`efter`, jämförelsen `skyfall_max_djup_efter_minus_fore`, mottagaren gården). Här läses analys,
före-scenario, efter-scenario och jämförelsens namn ur körningen, så att samma påståenden gäller för ett projekt
i en geografi (scenarierna `bas` och projektets egna) och även när körningen enbart visar **läget idag** (nuläge
utan ritförslag). Texterna och beläggsformen är oförändrade; ingen modell används och inget tal skrivs för hand
(talen är platshållare som Floden fyller).

När `omrade.projektomrade` finns registrerat och läsbart används projektområdets egna belägg
(`omrade.projektomrade.*`) för skyfallspåståenden så att text och nämnare alltid stämmer.
Helområdes-`matvarde.*`-belägg märks aldrig om till `"inom projektets polygon"`.
Ämnen som saknar rapportmall (`AMNEN_MED_MALL`) kan inte skapas här; `saknad_mall` förklarar varför.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from rapport.belaggskalla import HELA_OMRADET_NAMN, PROJEKTOMRADE_NAMN
from rapport.luftbelagg import LUFT_LOSARE
from rapport.referensflode import JFR, gardens_mottagare, pastaenden, sk05_pastaende
from rapport.referensflode_dagsljus import DagsljusKontekst, kontekst_fran_rapport
from rapport.referensflode_dagsljus import pastaenden as pastaenden_dagsljus
from rapport.referensflode_ekologi import EkologiKontekst, _kalla_kort
from rapport.referensflode_ekologi import pastaenden as pastaenden_ekologi
from rapport.referensflode_luft import kontekst_fran_rapport as kontekst_luft_fran_rapport
from rapport.referensflode_luft import pastaenden as pastaenden_luft
from rapport.referensflode_luft import skiss_pastaenden as pastaenden_luft_skiss
from rapport.skissrapport import AMNEN_NIVA1

if TYPE_CHECKING:
    from rapport.skissrapport import Rapport, RapportTjanst

AMNEN_MED_MALL: Final[tuple[str, ...]] = ("skyfall", "dagsljus", "ekologi", "luft", "buller", "samlad")
"""Ämnen som webbflödet har påståenden för (R1 och R2)."""

AMNESNAMN: Final[dict[str, str]] = {
    "skyfall": "Skyfall",
    "dagsljus": "Dagsljus och sol",
    "ekologi": "Ekologi",
    "luft": "Luft",
    "buller": "Buller (skiss)",
    "samlad": "Samlad rapport",
}

INOM_PROJEKTETS_POLYGON: Final[str] = "inom projektets polygon"
"""Ersätter 'hela beräkningsområdet' i webbflödets påståenden när beläggen gäller projektpolygonen."""

_PARAMETER_MATVARDEN: Final[frozenset[str]] = frozenset(
    {
        "datum",
        "aterkomsttid_ar",
        "varaktighet_min",
        "klimatfaktor",
        "regn_mm",
        "avtappning_mm_h",
        "takvatten_andel_ledning",
        "lat_grader",
        "lon_grader",
        "cellstorlek_m",
    }
)
"""Indata- och parametermätvärden som gäller hela körningen och inte är en helområdesstatistik."""

_MATVARDE_PLATS_RE: Final[re.Pattern[str]] = re.compile(
    r"\{\{\s*matt\s*:\s*(matvarde\.[^}|]+?)\s*(?:\|[^}]*)?\}\}"
)


def _m(adress: str, opt: str = "") -> str:
    return "{{matt:" + adress + (f"|{opt}" if opt else "") + "}}"


def _ar_helomrades_matvarde_adress(adress: str) -> bool:
    """Sant om beläggsadressen är ett helområdes-`matvarde.*` som aldrig får märkas om till projektpolygon."""
    ren = adress.strip()
    if not ren.startswith("matvarde."):
        return False
    matt = ren.rsplit(".", 1)[-1]
    return matt not in _PARAMETER_MATVARDEN


def _har_helomrades_matvarde(p: Mapping[str, Any]) -> bool:
    """Sant om påståendet använder minst ett helområdes-`matvarde.*` (i `belagg` eller platshållare)."""
    belagg = p.get("belagg")
    if isinstance(belagg, Sequence) and not isinstance(belagg, str | bytes):
        for adr in belagg:
            if isinstance(adr, str) and _ar_helomrades_matvarde_adress(adr):
                return True
    text = p.get("text")
    if isinstance(text, str):
        for m in _MATVARDE_PLATS_RE.finditer(text):
            if _ar_helomrades_matvarde_adress(m.group(1)):
                return True
    return False


def anpassa_omradestext(
    text: str,
    *,
    har_avgransning: bool,
    belagg: Sequence[str] = (),
) -> str:
    """Ersätter 'hela beräkningsområdet' med 'inom projektets polygon' när en projektpolygon finns.

    Märker aldrig om text som lutar sig på ett helområdes-`matvarde.*`-belägg (t.ex. `max_djup_m`),
    eftersom sådana mått alltid avser hela beräkningsområdet.
    """
    if not har_avgransning:
        return text
    if _har_helomrades_matvarde({"belagg": belagg, "text": text}):
        return text
    return (
        text.replace("i hela beräkningsområdet", INOM_PROJEKTETS_POLYGON)
        .replace("hela beräkningsområdet", INOM_PROJEKTETS_POLYGON)
    )


def _anpassa_pastaende(p: Mapping[str, Any], *, har_avgransning: bool) -> dict[str, Any]:
    d = dict(p)
    if not har_avgransning or _har_helomrades_matvarde(d):
        return d
    belagg_raw = d.get("belagg")
    belagg: Sequence[str] = (
        [str(b) for b in belagg_raw]
        if isinstance(belagg_raw, Sequence) and not isinstance(belagg_raw, str | bytes)
        else ()
    )
    if "text" in d and isinstance(d["text"], str):
        d["text"] = anpassa_omradestext(d["text"], har_avgransning=True, belagg=belagg)
    if "motivering" in d and isinstance(d["motivering"], str):
        d["motivering"] = anpassa_omradestext(d["motivering"], har_avgransning=True, belagg=belagg)
    if "saknat_underlag" in d and isinstance(d["saknat_underlag"], list):
        d["saknat_underlag"] = [
            anpassa_omradestext(s, har_avgransning=True, belagg=belagg) if isinstance(s, str) else s
            for s in d["saknat_underlag"]
        ]
    return d


def _mottagarnamn(r: Rapport) -> list[str]:
    ut: list[str] = []
    for m in getattr(r, "mottagare", None) or ():
        namn = m.get("namn") if isinstance(m, Mapping) else getattr(m, "namn", None)
        if isinstance(namn, str) and namn:
            ut.append(namn)
    return ut


def _har_extra_delmottagare(r: Rapport) -> bool:
    return any(
        namn not in (PROJEKTOMRADE_NAMN, HELA_OMRADET_NAMN) for namn in _mottagarnamn(r)
    )


def har_projektomrade(
    r: Rapport,
    *,
    rt: RapportTjanst | None = None,
    analys: str | None = None,
    scenarier: Sequence[str] = (),
    jamforelse: str | None = None,
) -> bool:
    """Sant om `omrade.projektomrade.*` finns registrerat och läsbart för rapportens skyfallslager."""
    from rapport.samlad import korning_for_amne

    registrerad = PROJEKTOMRADE_NAMN in _mottagarnamn(r)
    k = (
        korning_for_amne(r, "skyfall")
        if getattr(r, "korningar", None)
        else None
    ) or (r.korningar[0] if getattr(r, "korningar", None) else None)
    kid = str(k["korning_id"]) if isinstance(k, Mapping) and k.get("korning_id") else None
    kalla = getattr(rt, "kalla", None) if rt is not None else None
    res: Mapping[str, Any] | None = None

    if kalla is not None and kid is not None and hasattr(kalla, "_resultat"):
        try:
            r_raw = kalla._resultat(kid)  # noqa: SLF001
            if isinstance(r_raw, Mapping):
                res = r_raw
        except Exception:  # noqa: BLE001
            res = None

    if not registrerad:
        if kalla is None or kid is None or not hasattr(kalla, "projektomrade_polygon"):
            return False
        try:
            poly = kalla.projektomrade_polygon(kid, projekt=getattr(r, "projekt", None))
        except Exception:  # noqa: BLE001
            return False
        if poly is None or len(poly) < 3:
            return False
        if res is not None and res.get("lager"):
            px0 = min(float(p[0]) for p in poly)
            px1 = max(float(p[0]) for p in poly)
            py0 = min(float(p[1]) for p in poly)
            py1 = max(float(p[1]) for p in poly)
            overlappar = False
            for la in res.get("lager", ()):
                u = la.get("utbredning") if isinstance(la, Mapping) else None
                if not isinstance(u, Mapping):
                    continue
                if (
                    px1 > float(u["x_min"])
                    and px0 < float(u["x_max"])
                    and py1 > float(u["y_min"])
                    and py0 < float(u["y_max"])
                ):
                    overlappar = True
                    break
            if not overlappar:
                return False

    if (
        kalla is not None
        and kid is not None
        and analys
        and scenarier
        and hasattr(kalla, "har_max_djup_raster")
    ):
        try:
            if not all(bool(kalla.har_max_djup_raster(kid, analys, str(s))) for s in scenarier):
                return False
        except Exception:  # noqa: BLE001
            return False

    if jamforelse and res is not None and res.get("lager"):
        lager_ider = {str(la.get("id")) for la in res.get("lager", ()) if isinstance(la, Mapping)}
        if f"skillnad.{jamforelse}" not in lager_ider:
            return False

    return True


def har_avgransningspolygon(rt: RapportTjanst | None, r: Rapport) -> bool:
    """Avgör om projektet / körningen har en avgränsningspolygon i EPSG:3011."""
    if not r.korningar:
        return False
    for k in r.korningar:
        if k.get("har_avgransning") or k.get("avgransning_polygon_3011"):
            return True
    if rt is not None:
        kalla = getattr(rt, "kalla", None)
        if kalla is not None and hasattr(kalla, "har_avgransning"):
            for k in r.korningar:
                korning_id = k.get("korning_id")
                if korning_id:
                    try:
                        if bool(kalla.har_avgransning(str(korning_id))):
                            return True
                    except Exception:  # noqa: BLE001 - hellre False än oväntad krasch
                        continue
    return False


def _bas_scenario(k: Mapping[str, Any], analys: str) -> str | None:
    """Läser bas-/nulägesscenariot ur körningsposten utan att gissa om inga scenarier finns."""
    kandidater: list[str] = []
    for a in k.get("analyser", ()):
        if a.get("analys") == analys and a.get("scenarier"):
            kandidater.extend(str(s) for s in a["scenarier"])
    if not kandidater and k.get("scenarier"):
        kandidater.extend(str(s) for s in k["scenarier"])
    if not kandidater:
        return None
    for forval in ("fore", "bas", "nulage", "lage_idag"):
        if forval in kandidater:
            return forval
    return kandidater[0]


def ar_lage_idag(r: Rapport) -> bool:
    """Sant om rapportens körning enbart avser läget idag (nuläge utan jämförelse mot ritförslag)."""
    if not r.korningar:
        return False
    from rapport.samlad import korning_for_amne

    k = korning_for_amne(r, "skyfall") or r.korningar[0]
    underlag = k.get("underlag")
    if isinstance(underlag, Mapping) and underlag.get("slag") == "lage_idag":
        return True
    return not k.get("jamforelser")


def saknad_mall(amne: str) -> str | None:
    """Text som förklarar varför ämnet inte kan bli en rapport än, annars None."""
    if amne == "samlad":
        return None
    if amne not in AMNESNAMN:
        return f"Okänt ämne '{amne}'."
    if amne not in AMNEN_NIVA1:
        return (
            f"Rapportmall (R2) för {AMNESNAMN[amne].lower()} saknas än: rapporten kan inte skapas förrän mallen "
            "finns. Beräkningsresultaten finns i steg 2."
        )
    if amne not in AMNEN_MED_MALL:
        return (
            f"Webbflödet har inga påståenden för {AMNESNAMN[amne].lower()} än. Skissunderlaget (R2) kan "
            "skapas via MCP (rapport_skapa)."
        )
    return None


def _regnkalla_och_typ(
    r: Rapport,
    *,
    rt: RapportTjanst | None = None,
    analys: str | None = None,
) -> tuple[str, str | None]:
    """Läser faktisk IDF-källa och regntyp ur körningens antaganden (med bakåtkompatibel reserv)."""
    from rapport.samlad import korning_for_amne

    standard = ("Stockholmsregn 2024 (Tabell 7)", "block")
    if not r.korningar:
        return standard
    k = korning_for_amne(r, "skyfall") or r.korningar[0]
    if rt is not None:
        kalla = getattr(rt, "kalla", None)
        if kalla is not None and hasattr(kalla, "_resultat"):
            try:
                res = kalla._resultat(str(k["korning_id"]))  # noqa: SLF001
                for post in res.get("antaganden", {}).get("regn", []):
                    if analys is not None and post.get("analys") != analys:
                        continue
                    rapport = post.get("rapport") or post.get("kalla")
                    if rapport:
                        tabell = post.get("tabell")
                        namn = f"{rapport} ({tabell})" if tabell else str(rapport)
                        rtyp = str(post["regntyp"]) if post.get("regntyp") else None
                        return namn, rtyp
            except Exception:  # noqa: BLE001 - faller tillbaka till lagrade antaganden
                pass
    for rad in k.get("antaganden", ()):
        s = str(rad).strip()
        if not s.startswith("Regn:"):
            continue
        efter_prefix = s.removeprefix("Regn:").strip()
        forsta = efter_prefix.split(",", 1)[0].strip().rstrip(".")
        if not forsta or forsta.lower().startswith(("angiven regnmängd", "angivet regn")):
            continue
        rtyp_text: str | None = None
        if "blockregn" in efter_prefix:
            rtyp_text = "block"
        elif "cdsregn" in efter_prefix:
            rtyp_text = "cds"
        return forsta, rtyp_text
    return standard


def _las_jobbparametrar(
    k: Mapping[str, Any],
    analys_post: Mapping[str, Any],
    analys: str,
    scenario: str,
    *,
    rt: RapportTjanst | None = None,
) -> dict[str, Any]:
    """Läser körningens faktiska parametrar ur jobbets `run.json` (med säker reserv till körningsposten)."""
    par: dict[str, Any] = {}
    for kalla_par in (k.get("parametrar"), analys_post.get("parametrar")):
        if isinstance(kalla_par, Mapping):
            par.update(kalla_par)
    for nyckel in ("avtappning_mm_h", "infiltration", "forlust_profil", "avtappning_omraden"):
        if nyckel not in par and nyckel in analys_post:
            par[nyckel] = analys_post[nyckel]
        if nyckel not in par and nyckel in k:
            par[nyckel] = k[nyckel]
    underlag = k.get("underlag")
    if isinstance(underlag, Mapping) and "forlust_profil" not in par and underlag.get("forlust_profil"):
        par["forlust_profil"] = underlag["forlust_profil"]

    kid = str(k["korning_id"]) if k.get("korning_id") else None
    kalla = getattr(rt, "kalla", None) if rt is not None else None
    if kalla is not None and kid is not None:
        if hasattr(kalla, "jobbparametrar"):
            try:
                fran_json = kalla.jobbparametrar(kid, analys, scenario)
                if isinstance(fran_json, Mapping):
                    par.update(fran_json)
                    return par
            except Exception:  # noqa: BLE001
                pass
        if hasattr(kalla, "utmapp"):
            try:
                rot = Path(kalla.utmapp(kid))
                fil = rot / analys / scenario / "run.json"
                if not fil.is_file():
                    kandidater = sorted((rot / analys / scenario).glob("*/run.json"))
                    fil = kandidater[0] if kandidater else fil
                if fil.is_file():
                    dok = json.loads(fil.read_text(encoding="utf-8"))
                    if isinstance(dok, Mapping) and isinstance(dok.get("parametrar"), Mapping):
                        par.update(dok["parametrar"])
            except Exception:  # noqa: BLE001
                pass
    return par


def _skyfall_forlustkontext(
    r: Rapport,
    analys_post: Mapping[str, Any],
    analys: str,
    scenario: str,
    *,
    rt: RapportTjanst | None = None,
) -> dict[str, Any]:
    """Sammanställer faktisk lösare och förlustparametrar ur `run.json` och `matvarden` för SK-05."""
    from rapport.samlad import korning_for_amne

    k = korning_for_amne(r, "skyfall") or r.korningar[0]
    losare = str(analys_post.get("losare") or "vatten.statisk_fyllning")
    par = _las_jobbparametrar(k, analys_post, analys, scenario, rt=rt)

    varden: dict[str, Any] = {}
    tjanst = getattr(rt, "tjanst", None) if rt is not None else None
    kid = str(k["korning_id"]) if k.get("korning_id") else None
    if tjanst is not None and kid is not None and hasattr(tjanst, "resultat_sammanfattning"):
        try:
            svar = tjanst.resultat_sammanfattning(
                kid, analys=analys, scenario=scenario, ruta=None, max_rader=500
            )
            rader = [x for t in svar.get("matvarden", ()) for x in t.get("rader", ())]
            if rader and isinstance(rader[0].get("varden"), Mapping):
                varden = dict(rader[0]["varden"])
        except Exception:  # noqa: BLE001
            varden = {}

    def _tal_eller_noll(val: Any) -> float:
        if isinstance(val, bool) or not isinstance(val, int | float):
            return 0.0
        fv = float(val)
        return fv if math.isfinite(fv) else 0.0

    avt_raw = par.get("avtappning_mm_h")
    if avt_raw is None:
        avt_raw = varden.get("avtappning_mm_h")
    avtappning_mm_h = _tal_eller_noll(avt_raw)

    avt_omr_raw = par.get("avtappning_omraden")
    har_avtappning_omraden = bool(
        isinstance(avt_omr_raw, Sequence)
        and not isinstance(avt_omr_raw, str | bytes)
        and len(avt_omr_raw) > 0
    )

    inf_raw = par.get("infiltration")
    har_infiltration = isinstance(inf_raw, Mapping) and len(inf_raw) > 0
    if (
        not har_infiltration
        and losare == "vatten.2d"
        and (
            _tal_eller_noll(varden.get("infiltrerat_m3")) > 0.0
            or _tal_eller_noll(varden.get("initial_forlust_m3")) > 0.0
        )
    ):
        har_infiltration = True

    har_infiltrationsbelagg = (
        losare == "vatten.2d"
        and isinstance(varden.get("infiltrerat_m3"), int | float)
        and not isinstance(varden.get("infiltrerat_m3"), bool)
        and isinstance(varden.get("initial_forlust_m3"), int | float)
        and not isinstance(varden.get("initial_forlust_m3"), bool)
    )

    fp_raw = par.get("forlust_profil")
    forlust_profil = str(fp_raw).strip() if isinstance(fp_raw, str) and fp_raw.strip() else None

    return {
        "losare": losare,
        "avtappning_mm_h": avtappning_mm_h,
        "har_infiltration": har_infiltration,
        "forlust_profil": forlust_profil,
        "har_infiltrationsbelagg": har_infiltrationsbelagg,
        "har_avtappning_omraden": har_avtappning_omraden,
    }


def _sk07_projektomrade_lage_idag(
    po_bas: str,
    *,
    sprakprofil: str,
    har_extra_delmottagare: bool,
) -> dict[str, Any]:
    sbk = sprakprofil == "sbk"
    delmott_txt = (
        "Utöver projektområdet finns separata delmottagare registrerade i rapporten för riktad uppföljning."
        if har_extra_delmottagare
        else (
            "Enskilda byggnader, entréer eller grannfastigheter har inte pekats ut som separata delmottagare."
            if sbk
            else "Enskilda byggnader, entréer eller grannfastigheter är inte angivna som separata delmottagare."
        )
    )
    text = (
        f"Analysen avser projektområdet som helhet; i läget idag är det största vattendjupet på mark "
        f"{INOM_PROJEKTETS_POLYGON} {_m(po_bas + '.max')} och den översvämmade markytan över vald tröskel "
        f"{_m(po_bas + '.yta_over_troskel_m2')}. {delmott_txt}"
        if sbk
        else f"Analysen avser projektområdet som helhet: i läget idag är största vattendjup på mark "
        f"{INOM_PROJEKTETS_POLYGON} {_m(po_bas + '.max')} och översvämmad markyta över vald tröskel "
        f"{_m(po_bas + '.yta_over_troskel_m2')}. {delmott_txt}"
    )
    return {
        "fraga_id": "SK-07",
        "status": "underlag_saknas",
        "fordjupning": "ja",
        "mottagare": PROJEKTOMRADE_NAMN,
        "text": text,
        "belagg": [f"{po_bas}.max", f"{po_bas}.yta_over_troskel_m2"],
        "saknat_underlag": [
            "Separata delmottagare (enskilda byggnader, entréer, grannfastigheter och mottagare nedströms) "
            "som polygoner i EPSG:3011 samt jämförelse mot ett ritförslag."
        ],
    }


def _sk07_projektomrade_jamforelse(
    po_efter: str,
    po_jf: str,
    *,
    sprakprofil: str,
    har_extra_delmottagare: bool,
) -> dict[str, Any]:
    sbk = sprakprofil == "sbk"
    delmott_txt = (
        "Utöver projektområdet finns separata delmottagare registrerade i rapporten för riktad uppföljning."
        if har_extra_delmottagare
        else (
            "Enskilda byggnader, entréer eller grannfastigheter har inte pekats ut som separata delmottagare."
            if sbk
            else "Enskilda byggnader, entréer eller grannfastigheter är inte angivna som separata delmottagare."
        )
    )
    text = (
        f"Analysen avser projektområdet som helhet; efter förslaget är det största vattendjupet på mark "
        f"{INOM_PROJEKTETS_POLYGON} {_m(po_efter + '.max')}, den översvämmade markytan över vald tröskel "
        f"{_m(po_efter + '.yta_over_troskel_m2')} och vattendjupet ökar mer än tröskelvärdet på "
        f"{_m(po_jf + '.yta_okning_m2')} mark. {delmott_txt}"
        if sbk
        else f"Analysen avser projektområdet som helhet: efter förslaget är största vattendjup på mark "
        f"{INOM_PROJEKTETS_POLYGON} {_m(po_efter + '.max')}, översvämmad markyta över vald tröskel "
        f"{_m(po_efter + '.yta_over_troskel_m2')} och djupet ökar mer än tröskeln på "
        f"{_m(po_jf + '.yta_okning_m2')}. {delmott_txt}"
    )
    return {
        "fraga_id": "SK-07",
        "status": "underlag_saknas",
        "fordjupning": "ja",
        "mottagare": PROJEKTOMRADE_NAMN,
        "text": text,
        "belagg": [
            f"{po_efter}.max",
            f"{po_efter}.yta_over_troskel_m2",
            f"{po_jf}.yta_okning_m2",
        ],
        "saknat_underlag": [
            "Separata delmottagare (enskilda byggnader, entréer, grannfastigheter och mottagare nedströms) "
            "som polygoner i EPSG:3011."
        ],
    }


def _skyfall_pastaenden_lage_idag(
    analys: str,
    bas: str,
    *,
    demo: bool,
    regn_ur_idf: bool,
    sprakprofil: str,
    regnkalla: str = "Stockholmsregn 2024 (Tabell 7)",
    regntyp: str | None = "block",
    har_projektomrade: bool = False,
    har_extra_delmottagare: bool = False,
    losare: str = "vatten.statisk_fyllning",
    avtappning_mm_h: float = 0.0,
    har_infiltration: bool = False,
    forlust_profil: str | None = None,
    har_infiltrationsbelagg: bool = False,
    har_avtappning_omraden: bool = False,
) -> list[Mapping[str, Any]]:
    """Påståenden för en skyfallsrapport som enbart redovisar läget idag (utan ritförslag)."""
    mv = f"matvarde.{analys}.{bas}"
    po = f"omrade.{PROJEKTOMRADE_NAMN}.{analys}.{bas}.max_djup"
    sbk = sprakprofil == "sbk"
    regntyp_del = f" som {regntyp}regn" if regntyp else ""

    if har_projektomrade:
        sk01: dict[str, Any] = {
            "fraga_id": "SK-01",
            "status": "underlag_saknas",
            "fordjupning": "ja",
            "mottagare": PROJEKTOMRADE_NAMN,
            "text": (
                f"I läget idag är det största vattendjupet på mark {INOM_PROJEKTETS_POLYGON} {_m(po + '.max')}. "
                "Rapporten avser enbart befintligt läge utan ritförslag; underlag saknas för att bedöma hur "
                "översvämningen påverkar markens användning."
                if sbk
                else f"Största vattendjup på mark {INOM_PROJEKTETS_POLYGON} i läget idag är {_m(po + '.max')} "
                "(inget ritförslag ingår)."
            ),
            "belagg": [f"{po}.max"],
            "saknat_underlag": [
                "Markanvändning, känsliga byggnader, entréer och riskkällor ingår inte i underlaget."
            ],
            "ansvarig_funktion": "Beställaren (planhandläggaren)",
        }
        sk12: dict[str, Any] = {
            "fraga_id": "SK-12",
            "status": "underlag_saknas",
            "fordjupning": "ja",
            "mottagare": PROJEKTOMRADE_NAMN,
            "text": (
                "Kartorna visar det största vattendjupet i meter i läget idag, med teckenförklaring och "
                f"förklaring av ytor utan värde. Det största djupet på mark {INOM_PROJEKTETS_POLYGON} "
                f"är {_m(po + '.max')}."
            ),
            "belagg": [f"{po}.max"],
            "saknat_underlag": [
                "Vattenytans höjd i höjdsystemet RH 2000, sektioner genom kritiska passager och tidsserie."
            ],
        }
    else:
        sk01 = {
            "fraga_id": "SK-01",
            "status": "underlag_saknas",
            "fordjupning": "ja",
            "text": (
                f"I läget idag är det största vattendjupet i hela beräkningsområdet {_m(mv + '.max_djup_m')}. "
                "Rapporten avser enbart befintligt läge utan ritförslag; underlag saknas för att bedöma hur "
                "översvämningen påverkar markens användning."
                if sbk
                else f"Största vattendjup i hela beräkningsområdet i läget idag är {_m(mv + '.max_djup_m')} "
                "(inget ritförslag ingår)."
            ),
            "belagg": [f"{mv}.max_djup_m"],
            "saknat_underlag": [
                "Markanvändning, känsliga byggnader, entréer och riskkällor ingår inte i underlaget."
            ],
            "ansvarig_funktion": "Beställaren (planhandläggaren)",
        }
        sk12 = {
            "fraga_id": "SK-12",
            "status": "underlag_saknas",
            "fordjupning": "ja",
            "text": (
                "Kartorna visar det största vattendjupet i meter i läget idag, med teckenförklaring och "
                f"förklaring av ytor utan värde. Det största djupet i hela beräkningsområdet är {_m(mv + '.max_djup_m')}."
            ),
            "belagg": [f"{mv}.max_djup_m"],
            "saknat_underlag": [
                "Vattenytans höjd i höjdsystemet RH 2000, sektioner genom kritiska passager och tidsserie."
            ],
        }

    if demo:
        sk07: dict[str, Any] = {
            "fraga_id": "SK-07",
            "status": "underlag_saknas",
            "fordjupning": "ja",
            "text": (
                f"Den stående vattenvolymen i lågpunkterna är {_m(mv + '.lagrat_m3')} i läget idag. "
                "Underlag saknas för att bedöma skaderisk för grannar eller nedströms."
            ),
            "belagg": [f"{mv}.lagrat_m3"],
            "saknat_underlag": [
                "Flöde och varaktighet vid grannar och mottagare nedströms samt jämförelse mot ett ritförslag."
            ],
        }
    elif har_projektomrade:
        sk07 = _sk07_projektomrade_lage_idag(
            po, sprakprofil=sprakprofil, har_extra_delmottagare=har_extra_delmottagare
        )
    else:
        sk07 = {
            "fraga_id": "SK-07",
            "status": "underlag_saknas",
            "fordjupning": "kan_inte_avgoras",
            "text": "Platser som påverkas (mottagare) är inte angivna för projektet, så skadeverkan på enskilda platser bedöms inte.",
            "saknat_underlag": ["Mottagare: platser som påverkas, som polygoner i EPSG:3011."],
        }

    ut: list[Mapping[str, Any]] = [
        sk01,
        (
            {
                "fraga_id": "SK-02",
                "status": "villkorat",
                "fordjupning": "ja",
                "text": (
                    f"Sållningen av läget idag är gjord med {regnkalla}{regntyp_del}: "
                    f"återkomsttid {_m(mv + '.aterkomsttid_ar')}, varaktighet "
                    f"{_m(mv + '.varaktighet_min')}, klimatfaktor "
                    f"{_m(mv + '.klimatfaktor', 'avrundning=0,1')} och regnmängd "
                    f"{_m(mv + '.regn_mm', 'avrundning=1')}. Vilket regn och vilken säkerhetsnivå som ska "
                    "gälla behöver bestämmas i planarbetet."
                ),
                "belagg": [
                    f"{mv}.aterkomsttid_ar",
                    f"{mv}.varaktighet_min",
                    f"{mv}.klimatfaktor",
                    f"{mv}.regn_mm",
                ],
                "forutsattning": "Beställaren bestämmer dimensionerande regn och säkerhetsnivå, "
                "med högre nivå om samhällsviktig verksamhet berörs.",
                "ansvarig_funktion": "Beställaren tillsammans med stadens skyfallsfunktion",
            }
            if regn_ur_idf
            else {
                "fraga_id": "SK-02",
                "status": "underlag_saknas",
                "fordjupning": "kan_inte_avgoras",
                "text": "Körningen använder ett fast regndjup utan återkomsttid och varaktighet som mätvärden, så regnet "
                "kan inte redovisas här. Vilket regn och vilken säkerhetsnivå som ska gälla behöver bestämmas i planarbetet.",
                "saknat_underlag": ["Dimensionerande regn (återkomsttid, varaktighet, klimatfaktor) för projektet."],
            }
        ),
        {
            "fraga_id": "SK-03",
            "status": "underlag_saknas",
            "fordjupning": "kan_inte_avgoras",
            "text": (
                f"Under regnet rinner {_m(mv + '.ut_m3')} vatten ut över beräkningsområdets kant i läget idag. "
                "Underlag saknas för att bedöma vart vattnet tar vägen efter plangränsen."
            ),
            "belagg": [f"{mv}.ut_m3"],
            "saknat_underlag": [
                "Tillrinningsområde, plangräns och mottagare nedströms. Beräkningen låter vattnet rinna fritt ut över områdets kant."
            ],
        },
        {
            "fraga_id": "SK-04",
            "status": "underlag_saknas",
            "fordjupning": "kan_inte_avgoras",
            "text": "Beräkningen redovisar inte höjder och öppningar för enskilda objekt. Frågan behöver utredas vidare i planarbetet.",
            "saknat_underlag": [
                "Terrängmodell med portar, trummor, kantstenar och trösklar vid entréer i höjdsystemet RH 2000, kontrollerad på plats."
            ],
        },
        sk05_pastaende(
            mv,
            sprakprofil=sprakprofil,
            losare=losare,
            avtappning_mm_h=avtappning_mm_h,
            har_infiltration=har_infiltration,
            forlust_profil=forlust_profil,
            har_infiltrationsbelagg=har_infiltrationsbelagg,
            har_avtappning_omraden=har_avtappning_omraden,
        ),
        {
            "fraga_id": "SK-06",
            "status": "ej_tillampligt",
            "fordjupning": "nej",
            "text": "Rapporten redovisar enbart läget idag utan ritförslag; ingen förändring före och efter har beräknats.",
            "motivering": "Inget ritförslag är prövat i körningen (enbart nuläge).",
        },
        sk07,
        {
            "fraga_id": "SK-08",
            "status": "underlag_saknas",
            "fordjupning": "kan_inte_avgoras",
            "text": "Framkomligheten är inte bedömd. Underlag saknas för att bedöma när tillträdet begränsas.",
            "saknat_underlag": [
                "Väg till entréerna, fastställd gräns för hur djupt vatten fordon klarar och tidsserie för vattendjup och hastighet."
            ],
        },
        {
            "fraga_id": "SK-09",
            "status": "ej_tillampligt",
            "fordjupning": "nej",
            "text": "Skissen prövar ingen skyddsåtgärd.",
            "motivering": "Frågan gäller genomförande och drift av en skyddsåtgärd; körningen visar enbart läget idag.",
        },
        {
            "fraga_id": "SK-10",
            "status": "underlag_saknas",
            "fordjupning": "ja",
            "text": (
                "Känslighetsberäkningar har inte gjorts för läget idag. Osäkerheten i underlaget "
                "styrs främst av höjdmodellens årgång och upplösning (inklusive eventuella "
                "tillfälliga byggschakt och mindre hinder), schablonmässigt ledningsavdrag, "
                "antagen infiltration i marken samt val av dimensionerande regn och klimatfaktor. "
                "Numerisk vattenbalans redovisas i den tekniska bilagan."
            ),
            "saknat_underlag": [
                "Känslighetsberäkningar för höjdmodell, regn, klimatfaktor, infiltration och "
                "ledningsavdrag, samt jämförelse med ett oberoende underlag."
            ],
        },
        {
            "fraga_id": "SK-11",
            "status": "ej_tillampligt",
            "fordjupning": "nej",
            "text": "Underlaget är ingen dagvattenutredning.",
            "motivering": "Floden räknar inte vardagsregn och rening. Frågan prövas i dagvattenutredningen.",
        },
        sk12,
        {
            "fraga_id": "SK-13",
            "status": "ej_tillampligt",
            "fordjupning": "nej",
            "text": "Inga åtgärder utanför beräkningsområdet ingår.",
            "motivering": "Skissen redovisar enbart läget idag utan åtgärder utanför området.",
        },
        {
            "fraga_id": "SK-14",
            "status": "underlag_saknas",
            "fordjupning": "kan_inte_avgoras",
            "text": "Räddningsväg och insatsplats är inte bedömda.",
            "saknat_underlag": [
                "Gräns för fordonens framkomlighet ur brandunderlaget och beräkning av vattendjup och hastighet längs räddningsvägen."
            ],
        },
        {
            "fraga_id": "SK-15",
            "status": "ej_tillampligt",
            "fordjupning": "nej",
            "text": "Underlaget omfattar ett beräkningsområde och en utredning.",
            "motivering": "Ingen sammanvägning av flera delområden eller utredningar behövs.",
        },
    ]
    return ut


def skyfall_pastaenden(
    r: Rapport,
    *,
    demo: bool,
    regn_ur_idf: bool = True,
    har_avgransning: bool = False,
    regnkalla: str | None = None,
    regntyp: str | None = None,
    rt: RapportTjanst | None = None,
    har_projektomrade_belagg: bool | None = None,
    avtappning_mm_h: float | None = None,
    har_infiltration: bool | None = None,
    forlust_profil: str | None = None,
    har_infiltrationsbelagg: bool | None = None,
    har_avtappning_omraden: bool | None = None,
) -> list[Mapping[str, Any]]:
    from rapport.samlad import korning_for_amne

    k = korning_for_amne(r, "skyfall") or r.korningar[0]
    analys_post = next((a for a in k["analyser"] if str(a["losare"]).startswith("vatten.")), None)
    if analys_post is None:
        raise ValueError("Körningen har ingen skyfallsanalys (vatten.*).")
    analys = str(analys_post["analys"])
    if regnkalla is None:
        hittad_kalla, hittad_typ = _regnkalla_och_typ(r, rt=rt, analys=analys)
        regnkalla = hittad_kalla
        if regntyp is None:
            regntyp = hittad_typ
    jf = next((j for j in k["jamforelser"] if j["analys"] == analys and j["utdata"] == "max_djup"), None)
    extra_delmott = _har_extra_delmottagare(r)
    if jf is None:
        bas = _bas_scenario(k, analys)
        if bas is None:
            raise ValueError(
                "Körningen har ingen skyfallsanalys med jämförelse av maxdjup före och efter (K20 [[jamforelser]]) "
                "och saknar angivet scenario för läget idag."
            )
        forlust = _skyfall_forlustkontext(r, analys_post, analys, bas, rt=rt)
        projekt_aktiv = (
            bool(har_projektomrade_belagg)
            if har_projektomrade_belagg is not None
            else har_projektomrade(r, rt=rt, analys=analys, scenarier=(bas,))
        )
        alla = _skyfall_pastaenden_lage_idag(
            analys,
            bas,
            demo=demo,
            regn_ur_idf=regn_ur_idf,
            sprakprofil=r.installningar.sprakprofil,
            regnkalla=regnkalla,
            regntyp=regntyp,
            har_projektomrade=projekt_aktiv,
            har_extra_delmottagare=extra_delmott,
            losare=str(forlust["losare"]),
            avtappning_mm_h=(
                float(avtappning_mm_h) if avtappning_mm_h is not None else float(forlust["avtappning_mm_h"])
            ),
            har_infiltration=(
                bool(har_infiltration) if har_infiltration is not None else bool(forlust["har_infiltration"])
            ),
            forlust_profil=forlust_profil if forlust_profil is not None else forlust["forlust_profil"],
            har_infiltrationsbelagg=(
                bool(har_infiltrationsbelagg)
                if har_infiltrationsbelagg is not None
                else bool(forlust["har_infiltrationsbelagg"])
            ),
            har_avtappning_omraden=(
                bool(har_avtappning_omraden)
                if har_avtappning_omraden is not None
                else bool(forlust["har_avtappning_omraden"])
            ),
        )
        return [_anpassa_pastaende(p, har_avgransning=har_avgransning) for p in alla]

    fore, efter, namn = str(jf["fore"]), str(jf["efter"]), str(jf["namn"])
    forlust = _skyfall_forlustkontext(r, analys_post, analys, efter, rt=rt)
    projekt_aktiv = (
        bool(har_projektomrade_belagg)
        if har_projektomrade_belagg is not None
        else har_projektomrade(r, rt=rt, analys=analys, scenarier=(fore, efter), jamforelse=namn)
    )
    sbk = r.installningar.sprakprofil == "sbk"
    po_fore = f"omrade.{PROJEKTOMRADE_NAMN}.{analys}.{fore}.max_djup"
    po_efter = f"omrade.{PROJEKTOMRADE_NAMN}.{analys}.{efter}.max_djup"
    po_jf = f"omrade.{PROJEKTOMRADE_NAMN}.skillnad.{namn}"

    def byt(t: str) -> str:
        return (
            t.replace(f"matvarde.{analys}.fore.", f"matvarde.{analys}.{fore}.")
            .replace(f"matvarde.{analys}.efter.", f"matvarde.{analys}.{efter}.")
            .replace(f".{analys}.efter.", f".{analys}.{efter}.")
            .replace(JFR, namn)
        )

    ut: list[Mapping[str, Any]] = []
    for p in pastaenden(
        analys,
        r.installningar.sprakprofil,
        regnkalla=regnkalla,
        regntyp=regntyp,
        losare=str(forlust["losare"]),
        avtappning_mm_h=(
            float(avtappning_mm_h) if avtappning_mm_h is not None else float(forlust["avtappning_mm_h"])
        ),
        har_infiltration=(
            bool(har_infiltration) if har_infiltration is not None else bool(forlust["har_infiltration"])
        ),
        forlust_profil=forlust_profil if forlust_profil is not None else forlust["forlust_profil"],
        har_infiltrationsbelagg=(
            bool(har_infiltrationsbelagg)
            if har_infiltrationsbelagg is not None
            else bool(forlust["har_infiltrationsbelagg"])
        ),
        har_avtappning_omraden=(
            bool(har_avtappning_omraden)
            if har_avtappning_omraden is not None
            else bool(forlust["har_avtappning_omraden"])
        ),
    ):
        d = dict(p)
        fid = str(d["fraga_id"])
        if fid == "SK-07" and not demo:
            if d.get("mottagare") == "garden":
                continue
            if projekt_aktiv:
                d = _sk07_projektomrade_jamforelse(
                    po_efter,
                    po_jf,
                    sprakprofil=r.installningar.sprakprofil,
                    har_extra_delmottagare=extra_delmott,
                )
            else:
                # Mottagare (platser som påverkas) anges inte i webbflödet: säg det i stället för att gissa.
                d = {
                    "fraga_id": "SK-07",
                    "status": "underlag_saknas",
                    "fordjupning": "kan_inte_avgoras",
                    "text": "Platser som påverkas (mottagare) är inte angivna för projektet, så skadeverkan på enskilda platser bedöms inte.",
                    "saknat_underlag": ["Mottagare: platser som påverkas, som polygoner i EPSG:3011."],
                }
        elif fid == "SK-02" and not regn_ur_idf:
            # Projektets körning har ett fast regndjup (`regn_mm`), inte en IDF-källa: regnet finns då inte som
            # mätvärden alls, så ingen siffra påstås.
            d = {
                "fraga_id": "SK-02",
                "status": "underlag_saknas",
                "fordjupning": "kan_inte_avgoras",
                "text": "Körningen använder ett fast regndjup utan återkomsttid och varaktighet som mätvärden, så regnet "
                "kan inte redovisas här. Vilket regn och vilken säkerhetsnivå som ska gälla behöver bestämmas i planarbetet.",
                "saknat_underlag": ["Dimensionerande regn (återkomsttid, varaktighet, klimatfaktor) för projektet."],
            }
        elif fid == "SK-01" and projekt_aktiv:
            d["mottagare"] = PROJEKTOMRADE_NAMN
            d["belagg"] = [f"{po_fore}.max", f"{po_efter}.max"]
            d["text"] = (
                f"Det största vattendjupet på mark {INOM_PROJEKTETS_POLYGON} är "
                f"{_m(po_fore + '.max')} före och {_m(po_efter + '.max')} efter förslaget. "
                "Underlag saknas för att bedöma hur översvämningen påverkar markens användning."
                if sbk
                else f"Största vattendjup på mark {INOM_PROJEKTETS_POLYGON} är "
                f"{_m(po_fore + '.max')} före och {_m(po_efter + '.max')} efter förslaget."
            )
        elif fid == "SK-06" and projekt_aktiv:
            d["mottagare"] = PROJEKTOMRADE_NAMN
            d["belagg"] = [f"{po_jf}.yta_okning_m2", f"{po_jf}.max_okning", f"{po_jf}.yta_minskning_m2"]
            d["text"] = (
                f"Med förslaget blir vattnet djupare än tröskelvärdet på {_m(po_jf + '.yta_okning_m2')} "
                f"mark {INOM_PROJEKTETS_POLYGON}. Den största ökningen i en enskild beräkningsruta är "
                f"{_m(po_jf + '.max_okning')}. Vattendjupet minskar mer än tröskelvärdet på "
                f"{_m(po_jf + '.yta_minskning_m2')} mark. Frågan behöver utredas vidare i planarbetet."
                if sbk
                else f"Med förslaget blir vattnet djupare än tröskeln på {_m(po_jf + '.yta_okning_m2')} "
                f"mark {INOM_PROJEKTETS_POLYGON}, och den största ökningen i en cell är "
                f"{_m(po_jf + '.max_okning')}. Ytan där djupet minskar mer än tröskeln är "
                f"{_m(po_jf + '.yta_minskning_m2')}."
            )
        elif fid == "SK-12" and projekt_aktiv:
            d["mottagare"] = PROJEKTOMRADE_NAMN
            d["belagg"] = [f"{po_efter}.max"]
            d["text"] = (
                "Kartorna visar det största vattendjupet i meter, med teckenförklaring och förklaring av "
                f"ytor utan värde. Det största djupet på mark {INOM_PROJEKTETS_POLYGON} efter förslaget "
                f"är {_m(po_efter + '.max')}."
                if sbk
                else "Kartorna visar största vattendjup i meter med teckenförklaring och tomvärde; "
                f"det största djupet på mark {INOM_PROJEKTETS_POLYGON} efter förslaget är "
                f"{_m(po_efter + '.max')}."
            )
        else:
            d["text"] = byt(str(d["text"]))
            if "belagg" in d:
                d["belagg"] = [byt(b) for b in d["belagg"]]
        ut.append(_anpassa_pastaende(d, har_avgransning=har_avgransning))
    return ut


def dagsljus_pastaenden(
    rt: RapportTjanst,
    r: Rapport,
    *,
    har_avgransning: bool = False,
) -> list[Mapping[str, Any]]:
    """Påståenden för dagsljus och sol — stöder både före/efter och enbart läget idag."""
    from rapport.samlad import korning_for_amne

    k = korning_for_amne(r, "dagsljus") or r.korningar[0]
    sol = next((a["analys"] for a in k["analyser"] if a["losare"] == "dagsljus.soltimmar_mark"), None)
    if sol is None:
        raise ValueError("Körningen har ingen soltimmar-analys (dagsljus.soltimmar_mark).")
    jf = [j for j in k["jamforelser"] if j["analys"] == sol]
    if jf:
        alla = pastaenden_dagsljus(kontekst_fran_rapport(rt, r), r.fragor)
        return [_anpassa_pastaende(p, har_avgransning=har_avgransning) for p in alla]

    bas = _bas_scenario(k, sol)
    if bas is None:
        raise ValueError(
            "Körningen har ingen jämförelse av soltimmar före och efter och saknar angivet scenario för läget idag."
        )
    vsc = next((a["analys"] for a in k["analyser"] if a["losare"] == "dagsljus.vsc_fasad"), None)
    ruta: str | None = None
    try:
        svar = rt.tjanst.resultat_sammanfattning(str(k["korning_id"]), analys=sol, scenario=bas, max_rader=1)
        rad = next((x for t in svar["matvarden"] for x in t["rader"]), None)
        ruta = None if rad is None else rad["ruta"]
    except Exception:  # noqa: BLE001 - ruta kan saknas i syntetiska tester
        ruta = None

    kontekst = DagsljusKontekst(
        sol=sol,
        vsc=vsc,
        fore=bas,
        efter=(),
        ruta=ruta,
        mottagare=r.mottagare[0].namn if r.mottagare else None,
    )
    ersatt_lage_idag: dict[str, dict[str, Any]] = {
        "DL-10": {
            "fraga_id": "DL-10",
            "status": "ej_tillampligt",
            "fordjupning": "nej",
            "text": "Rapporten redovisar enbart läget idag utan ritförslag; ingen jämförelse före och efter har gjorts.",
            "motivering": "Inget ritförslag är prövat i körningen (enbart nuläge).",
        },
        "DL-15": {
            "fraga_id": "DL-15",
            "status": "ej_tillampligt",
            "fordjupning": "nej",
            "text": "Rapporten redovisar enbart läget idag utan ritförslag; ingen kvot före och efter har beräknats.",
            "motivering": "Inget ritförslag är prövat i körningen (enbart nuläge).",
        },
        "SO-01": {
            "fraga_id": "SO-01",
            "status": "ej_tillampligt",
            "fordjupning": "nej",
            "text": "Rapporten redovisar enbart läget idag utan ritförslag; ingen solförlust mot nuläget har beräknats.",
            "motivering": "Inget ritförslag är prövat i körningen (enbart nuläge).",
        },
        "SO-09": {
            "fraga_id": "SO-09",
            "status": "ej_tillampligt",
            "fordjupning": "nej",
            "text": "Rapporten redovisar enbart läget idag utan ritförslag; inga differenskartor ingår.",
            "motivering": "Inget ritförslag är prövat i körningen (enbart nuläge).",
        },
        "SO-11": {
            "fraga_id": "SO-11",
            "status": "ej_tillampligt",
            "fordjupning": "nej",
            "text": "Rapporten redovisar enbart läget idag utan ritförslag; inga alternativ jämförs.",
            "motivering": "Inget ritförslag är prövat i körningen (enbart nuläge).",
        },
    }
    ut: list[Mapping[str, Any]] = []
    for p in pastaenden_dagsljus(kontekst, r.fragor):
        fid = str(p["fraga_id"])
        if fid in ersatt_lage_idag:
            d = dict(ersatt_lage_idag[fid])
        elif fid == "SO-15" and ruta is not None:
            d = dict(p)
            d["text"] = (
                f"Kartorna visar dygnssumman av direkt sol på marken i läget idag, som medel över "
                f"{_m(f'matvarde.{sol}.{bas}.{ruta}.datum', 'enhet=nej')} datum i hela beräkningsområdet. "
                "Det är ingen ögonblicksbild."
            )
        else:
            d = dict(p)
        ut.append(_anpassa_pastaende(d, har_avgransning=har_avgransning))
    return ut


def mottagare_for(demo: bool) -> list[dict[str, Any]]:
    return [gardens_mottagare()] if demo else []


def _regn_ur_idf(rt: RapportTjanst, r: Rapport) -> bool:
    """Har körningens scenario regnets återkomsttid som mätvärde (IDF-källa), inte bara ett fast regndjup?"""
    from rapport.samlad import korning_for_amne

    k = korning_for_amne(r, "skyfall") or r.korningar[0]
    analys = next((a["analys"] for a in k["analyser"] if str(a["losare"]).startswith("vatten.")), None)
    if analys is None:
        return True
    jf = next((j for j in k["jamforelser"] if j["analys"] == analys and j["utdata"] == "max_djup"), None)
    scenario = str(jf["efter"]) if jf is not None else _bas_scenario(k, analys)
    if scenario is None:
        return True
    try:
        svar = rt.tjanst.resultat_sammanfattning(
            str(k["korning_id"]), analys=analys, scenario=scenario, ruta=None, max_rader=500
        )
    except Exception:  # noqa: BLE001 - beläggskontrollen ger det riktiga felet
        return True
    rader = [x for t in svar["matvarden"] for x in t["rader"]]
    return bool(rader) and "aterkomsttid_ar" in rader[0]["varden"]


def ekologi_pastaenden(
    rt: RapportTjanst,
    r: Rapport,
    *,
    demo: bool,
    har_avgransning: bool = False,
) -> list[Mapping[str, Any]]:
    """Påståenden för ekologi (EK-01–EK-15) ur `referensflode_ekologi`.

    Deduplicerar efter-scenarier när körningen har flera utdataroller (t.ex. `stromtathet` och
    `kansighet`), anpassar EK-14 när projektet inte är demokvarteret, och stöder även nuläge
    (`lage_idag` utan jämförelse) när sådant underlag skickas in direkt."""
    from rapport.ekologibelagg import EKOLOGI_LOSARE, _forsta_dok, skrivbord_pastaendeforslag
    from rapport.samlad import korning_for_amne

    k = korning_for_amne(r, "ekologi") or r.korningar[0]
    analys = next((a["analys"] for a in k["analyser"] if a["losare"] == EKOLOGI_LOSARE), None)
    if analys is None:
        raise ValueError("Körningen har ingen ekologianalys (ekologi.konnektivitet).")
    jf = [j for j in k["jamforelser"] if j["analys"] == analys]
    if jf:
        ordnade_jf = sorted(jf, key=lambda j: 0 if j.get("utdata") == "stromtathet" else 1)
        fore = str(ordnade_jf[0]["fore"])
        sedda_efter: set[str] = set()
        efter_par: list[tuple[str, str]] = []
        for j in ordnade_jf:
            if str(j["fore"]) != fore:
                continue
            efter_id = str(j["efter"])
            if efter_id in sedda_efter:
                continue
            sedda_efter.add(efter_id)
            efter_par.append((efter_id, str(j["namn"])))
    else:
        bas = _bas_scenario(k, analys)
        if bas is None:
            raise ValueError(
                "Körningen har ingen ekologianalys med jämförelse före och efter och saknar scenario för läget idag."
            )
        fore = bas
        efter_par = []

    ruta: str | None = None
    try:
        svar = rt.tjanst.resultat_sammanfattning(str(k["korning_id"]), analys=analys, scenario=fore, max_rader=1)
        rad = next((x for t in svar["matvarden"] for x in t["rader"]), None)
        ruta = None if rad is None else rad["ruta"]
    except Exception:  # noqa: BLE001 - ruta kan saknas i syntetiska tester
        ruta = None

    dok = _forsta_dok(rt.kalla, str(k["korning_id"]), analys, fore)
    if dok is None:
        raise ValueError("Körningen saknar ekologi.json.")
    nv = dok.get("natverk", {})
    kontekst = EkologiKontekst(
        analys=analys,
        fore=fore,
        efter=tuple(efter_par),
        ruta=ruta,
        signalarter=tuple(str(a) for a in nv.get("signalarter", [])),
        natverk_namn=str(nv.get("namn", "")),
        kalla_kort=_kalla_kort(str(nv.get("kalla", {}).get("referens", ""))),
        d50_antagen=bool(nv.get("d50_antagen")),
    )
    ruta_sfx = f".{ruta}" if ruta else ""

    def mv(matt: str) -> str:
        return f"matvarde.{analys}.{fore}{ruta_sfx}.{matt}"

    def nv_adr(matt: str) -> str:
        return f"ekonatverk.{analys}.{fore}{ruta_sfx}.{matt}"

    skrivbord_forslag: dict[str, dict[str, Any]] = {}
    try:
        skrivbord_forslag = skrivbord_pastaendeforslag(rt.kalla.utmapp(str(k["korning_id"])))
    except Exception:  # noqa: BLE001 - saknad eller ogiltig skrivbordsmapp faller tillbaka rent
        skrivbord_forslag = {}

    ut: list[Mapping[str, Any]] = []
    for p in pastaenden_ekologi(kontekst, r.fragor):
        d = dict(p)
        fid = str(d["fraga_id"])
        if fid in skrivbord_forslag:
            d = dict(skrivbord_forslag[fid])
        if not efter_par:
            if fid == "EK-08":
                bel = [
                    mv("eca_m2"),
                    mv("pc"),
                    mv("antal_flackar"),
                    mv("eca_min_m2"),
                    mv("eca_max_m2"),
                ]
                d["text"] = (
                    f"I läget idag är ECA, den ekvivalenta sammanhängande habitatarean för potentiell livsmiljö, "
                    f"okänd kvalitet, {_m(bel[0])}. PC är {_m(bel[1], 'avrundning=0,00001|enhet=nej')} och antalet "
                    f"habitatfläckar är {_m(bel[2], 'enhet=nej')}. Mellan källans tröskelscenarier ligger ECA mellan "
                    f"{_m(bel[3])} och {_m(bel[4])}. Rapporten redovisar enbart läget idag utan ritförslag."
                )
                d["belagg"] = bel
            elif fid == "EK-10":
                bel = [mv("cellstorlek_m"), mv("antal_flackar")]
                d["text"] = (
                    "Kartan visar strömtäthet (flaskhalsar) i läget idag. Strömtätheten är normaliserad och visar var "
                    f"rörelsen mellan habitatfläckarna är koncentrerad i modellen. Rastrets cellstorlek är "
                    f"{_m(bel[0], 'avrundning=1')} och antalet habitatfläckar är {_m(bel[1], 'enhet=nej')}. "
                    "Fläckarnas betydelse för sambandet (dPC) finns i körningens resultatfil men redovisas inte som tal här."
                )
                d["belagg"] = bel
            elif fid == "EK-11":
                bel = [nv_adr("troskel_m"), nv_adr("troskel_hog_m"), mv("pc_min"), mv("pc_max")]
                d["text"] = (
                    f"Det källbaserade intervallet följer källans två spridningströsklar, {_m(bel[0])} och {_m(bel[1])}. "
                    f"I läget idag ligger PC mellan {_m(bel[2], 'avrundning=0,00001|enhet=nej')} och "
                    f"{_m(bel[3], 'avrundning=0,00001|enhet=nej')}. Intervallet visar inte osäkerheten i habitatval, "
                    "motstånd per markslag eller signalartens verkliga spridning."
                )
                d["belagg"] = bel
            elif fid == "EK-12":
                d = {
                    "fraga_id": "EK-12",
                    "status": "ej_tillampligt",
                    "fordjupning": "nej",
                    "text": "Rapporten redovisar enbart läget idag utan ritförslag; inga alternativ jämförs.",
                    "motivering": "Inget ritförslag är prövat i körningen (enbart nuläge).",
                }
        if fid == "EK-14" and not demo:
            d["saknat_underlag"] = [
                "Markunderlagets källa, version och licensvillkor för projektet samt eventuella lokala uppdateringar."
            ]
        ut.append(_anpassa_pastaende(d, har_avgransning=har_avgransning))
    return ut


def luft_pastaenden(
    rt: RapportTjanst,
    r: Rapport,
    *,
    har_avgransning: bool = False,
) -> list[Mapping[str, Any]]:
    """Påståenden för luft (LU-01–LU-15) ur `luft.mkn` eller skissläge (`luft.halt` / `luft.vindkomfort`)."""
    from rapport.samlad import korning_for_amne

    k = korning_for_amne(r, "luft") or r.korningar[0]
    har_mkn = any(a.get("losare") == LUFT_LOSARE and a.get("scenarier") for a in k.get("analyser", ()))
    if har_mkn:
        alla = pastaenden_luft(kontekst_luft_fran_rapport(rt, r), r.fragor)
    else:
        alla = pastaenden_luft_skiss(rt, r, r.fragor)
    return [_anpassa_pastaende(p, har_avgransning=har_avgransning) for p in alla]


def buller_pastaenden(
    rt: RapportTjanst,
    r: Rapport,
    *,
    har_avgransning: bool = False,
) -> list[Mapping[str, Any]]:
    """Påståenden för buller (BU-01–BU-15) i orienterande skissläge (`NORD2000_KONFORM = False`)."""
    from buller.losare_k21 import NORD2000_KONFORM
    from rapport.samlad import korning_for_amne

    k = korning_for_amne(r, "buller") or r.korningar[0]
    a_info = next(
        (
            a
            for a in k.get("analyser", ())
            if str(a.get("losare", "")).startswith("buller.") and a.get("scenarier")
        ),
        None,
    )
    if a_info is None:
        raise ValueError("Körningen har ingen körd bulleranalys (`buller.nord2000`).")
    analys = str(a_info["analys"])
    scen = str(a_info["scenarier"][-1])

    def mv(matt: str) -> str:
        return f"matvarde.{analys}.{scen}.{matt}"

    b_max = mv("laeq_max_dba")
    b_med = mv("laeq_medel_dba")
    b_eme = mv("laeq_energimedel_dba")
    b_o55 = mv("andel_over_55_dba_pct")
    b_o60 = mv("andel_over_60_dba_pct")
    b_nfp = mv("antal_fasadpunkter")
    b_fmax = mv("fasad_laeq_max_dba")
    b_flaf = mv("fasad_lafmax_max_dba")
    b_nvag = mv("antal_vagsegment")
    b_nkal = mv("antal_kallsegment")
    b_nbyg = mv("antal_byggnader")
    b_nskr = mv("antal_bullerskarmar")
    b_kfel = mv("garanterad_klustringsfelgrans_max_db")
    b_resv = mv("antal_baslinje_reservbanor")

    har_fasad = True
    try:
        rt.kalla.hamta(b_fmax, str(k["korning_id"]), {})
        rt.kalla.hamta(b_flaf, str(k["korning_id"]), {})
    except Exception:  # noqa: BLE001
        har_fasad = False

    skiss_fras = (
        f"Beräkningen har metodstatus skiss och är inte Nord2000-konform (NORD2000_KONFORM = {NORD2000_KONFORM}; "
        "referenssvit grupp N är inte godkänd) och får inte användas för formell riktvärdesprövning."
    )

    ut: list[dict[str, Any]] = []

    def add(fid: str, status: str, fordj: str, text: str, **kw: Any) -> None:
        ut.append({"fraga_id": fid, "status": status, "fordjupning": fordj, "text": text, **kw})

    add("BU-01", "ej_tillampligt", "nej",
        f"Regelval och formella riktvärdesbedömningar avgörs i ärendet. Floden redovisar orienterande ekvivalenta skissnivåer på mark upp till {_m(b_max)}. {skiss_fras}",
        belagg=[b_max],
        motivering="Skisskärnan ersätter inte formell prövning mot gällande trafikbullerförordning.")
    add("BU-02", "underlag_saknas", "ja",
        f"Trafikunderlaget består av {_m(b_nvag)} vägsegment uppdelade i {_m(b_nkal)} källsegment i beräkningsscenen, men trafikårsprognos och fastställd tung andel redovisas inte komplett i skissrapporten. {skiss_fras}",
        belagg=[b_nvag, b_nkal],
        saknat_underlag=["Prognosår, fastställt ÅDT, hastighetsskyltning, tung andel och beläggningstyp per vägsegment."])
    b_fmax_del = f" och {_m(b_fmax)} vid fasad" if har_fasad else ""
    add("BU-03", "underlag_saknas", "ja",
        f"Skissberäkningen redovisar ekvivalent dygnsnivå (högst {_m(b_max)} på mark{b_fmax_del}) i homogen atmosfär; meteorologisk årsmedelviktning samt Lden saknas. {skiss_fras}",
        belagg=[b_max, b_fmax] if har_fasad else [b_max],
        saknat_underlag=["Nord2000-konform meteorologisk årsmedelviktning samt Lden-viktning (dag/kväll/natt)."])
    add("BU-04", "underlag_saknas", "ja",
        f"Beräkningen innefattar {_m(b_nbyg)} byggnader och {_m(b_nskr)} bullerskärmar med homogen ljudutbredning och högst en reflexordning. {skiss_fras}",
        belagg=[b_nbyg, b_nskr],
        saknat_underlag=["Konform refraktiv terräng- och mångreflektionsberäkning med krökta ljudbanor och detaljerade marktyper."])
    if har_fasad:
        add("BU-05", "visat", "ja",
            f"Fasadpunkterna ({_m(b_nfp)}) ger orienterande frifältsvärden upp till {_m(b_fmax)} för ekvivalent nivå (markenergimedel {_m(b_eme)}) och {_m(b_flaf)} för maximalnivå. {skiss_fras}",
            belagg=[b_nfp, b_fmax, b_eme, b_flaf])
        add("BU-06", "underlag_saknas", "ja",
            f"Modellen använder genererade fasadpunkter per våningsplan utan planlösning, genomgående lägenheter eller tyst sida-prövning ({_m(b_nfp)} fasadpunkter, högst {_m(b_fmax)}). {skiss_fras}",
            belagg=[b_nfp, b_fmax],
            saknat_underlag=["Lägenhetsplanlösningar, rumsfönster, vädringsfönster och faktisk ljuddämpning mot tyst sida."])
    else:
        add("BU-05", "visat", "ja",
            f"Beräkningen innehåller {_m(b_nfp)} fasadpunkter och ger orienterande marknivå upp till {_m(b_max)} (energimedel {_m(b_eme)}). {skiss_fras}",
            belagg=[b_nfp, b_max, b_eme])
        add("BU-06", "underlag_saknas", "ja",
            f"Modellen saknar beräknade fasadpunkter med ljudnivå i körningen ({_m(b_nfp)} fasadpunkter, högst {_m(b_max)} på mark). {skiss_fras}",
            belagg=[b_nfp, b_max],
            saknat_underlag=["Byggnadskroppar med genererade fasadpunkter samt lägenhetsplanlösningar och tyst sida-prövning."])
    add("BU-07", "underlag_saknas", "ja",
        f"Marknivån i beräkningen överstiger den lägre skissgränsen på {_m(b_o55)} och den högre skissgränsen på {_m(b_o60)} av giltig markyta (medel {_m(b_med)}), men avgränsade uteplatser prövas inte automatiskt. {skiss_fras}",
        belagg=[b_o55, b_o60, b_med],
        saknat_underlag=["Fastställd avgränsning av gemensamma och enskilda uteplatser samt lek- och rekreationsytor."])
    add("BU-08", "underlag_saknas", "ja",
        f"Scenen innehåller {_m(b_nvag)} vägsegment och tar inte in spår-, industri- eller byggbuller i samma körning. {skiss_fras}",
        belagg=[b_nvag],
        saknat_underlag=["Kompletterande redovisning av spårtrafik, industribuller och övriga lokala bullerkällor."])
    add("BU-09", "ej_tillampligt", "nej",
        "Flygbuller ingår inte i Flodens bullerberäkning.",
        motivering="Flygbullerkonturer från Swedavia/Transportstyrelsen hanteras utanför denna beräkningskärna.")
    add("BU-10", "underlag_saknas", "ja",
        f"Skissberäkningen omfattar {_m(b_nskr)} skärmobjekt och ger högst {_m(b_max)} på mark, men utvärderar inte byggnadsteknisk fasaddämpning eller detaljdimensionering av skärmar. {skiss_fras}",
        belagg=[b_nskr, b_max],
        saknat_underlag=["Akustisk detaljdimensionering av skärmar, absorbenter och fönster-/väggkonstruktioner."])
    add("BU-11", "underlag_saknas", "ja",
        "Underlaget gör ingen teknisk eller ekonomisk prövning av bullerskyddande åtgärder eller källåtgärder.",
        saknat_underlag=["Kostnads-, konstruktions- och gestaltningsteknisk utredning av skärmar och trafikåtgärder."])
    add("BU-12", "underlag_saknas", "ja",
        "Osäkerhet och modellavvikelser hanteras i skissläge; byggskedets temporära buller ingår inte. "
        f"{skiss_fras}",
        saknat_underlag=["Bedömning av byggbuller enligt gällande allmänna råd samt mätkalibrering på plats."])
    add("BU-13", "underlag_saknas", "ja",
        "Eventuell samlad bedömning av flera bullerkällor och riktvärdesjämförelse vid planändring kräver konform utredning.",
        saknat_underlag=["Konform Nord2000-beräkning för nuläge och planförslag vid samtliga berörda mottagare."])
    add("BU-14", "underlag_saknas", "ja",
        f"Särskild bedömning av ljudmiljö för skolor, förskolor och äldreboenden redovisas inte separat i skisskörningen ({_m(b_o55)} av markytan över den lägre skissgränsen). {skiss_fras}",
        belagg=[b_o55],
        saknat_underlag=["Riktad utredning av skolgårdar och känsliga verksamheters vistelseytor."])
    add("BU-15", "visat", "ja",
        f"Varje tal i skissunderlaget är spårbart till aktuell körning med klustringsfelgräns högst {_m(b_kfel)} och {_m(b_resv)} baslinjereservanrop. {skiss_fras}",
        belagg=[b_kfel, b_resv])

    valda = set(r.fragor)
    return [_anpassa_pastaende(p, har_avgransning=har_avgransning) for p in ut if p["fraga_id"] in valda]


def _med_korning(
    poster: Sequence[Mapping[str, Any]], korning_id: str | None
) -> list[dict[str, Any]]:
    """Binder belägg i varje påstående till explicit `korning_id` när rapporten har flera körningar."""
    ut: list[dict[str, Any]] = []
    for p in poster:
        d = dict(p)
        if korning_id and d.get("belagg"):
            d["belagg"] = [
                {"adress": b, "korning_id": korning_id} if isinstance(b, str) else b
                for b in d["belagg"]
            ]
        ut.append(d)
    return ut


def _gyf_pastaende(rt: RapportTjanst, r: Rapport, korning_id: str) -> dict[str, Any] | None:
    from rapport.gyf_utci_belagg import hitta_gyf_scenarier

    try:
        utmapp = rt.kalla.utmapp(korning_id)
    except Exception:  # noqa: BLE001
        return None
    scens = hitta_gyf_scenarier(utmapp)
    if not scens:
        return None
    fid = (
        "EK-08"
        if "EK-08" in r.fragor
        else (next((f for f in r.fragor if f.startswith("EK-")), "") or None)
    )
    if fid is None:
        return None
    nycklar = list(scens.keys())
    fore_s = next((s for s in ("fore", "bas", "nulage", "lage_idag") if s in scens), nycklar[0])
    efter_s = next((s for s in nycklar if s != fore_s), None)
    if efter_s is not None:
        bel = [
            f"gyf.{fore_s}.gyf",
            f"gyf.{efter_s}.gyf",
            f"gyf.{efter_s}.riktmarke",
            f"gyf.{efter_s}.eko_effektiv_area_m2",
            f"gyf.{efter_s}.total_area_m2",
        ]
        text = (
            f"Grönytefaktorn i skissberäkningen är {{{{matt:gyf.{fore_s}.gyf}}}} i utgångsläget "
            f"och {{{{matt:gyf.{efter_s}.gyf}}}} i förslaget mot riktmärket "
            f"{{{{matt:gyf.{efter_s}.riktmarke}}}} (ekoeffektiv yta "
            f"{{{{matt:gyf.{efter_s}.eko_effektiv_area_m2}}}} av "
            f"{{{{matt:gyf.{efter_s}.total_area_m2}}}}). Underlaget avser schablonvikter i tidig sållning."
        )
    else:
        bel = [
            f"gyf.{fore_s}.gyf",
            f"gyf.{fore_s}.riktmarke",
            f"gyf.{fore_s}.eko_effektiv_area_m2",
            f"gyf.{fore_s}.total_area_m2",
        ]
        text = (
            f"Grönytefaktorn i läget idag är {{{{matt:gyf.{fore_s}.gyf}}}} mot riktmärket "
            f"{{{{matt:gyf.{fore_s}.riktmarke}}}} (ekoeffektiv yta "
            f"{{{{matt:gyf.{fore_s}.eko_effektiv_area_m2}}}} av "
            f"{{{{matt:gyf.{fore_s}.total_area_m2}}}}). Underlaget avser schablonvikter i tidig sållning."
        )
    return {
        "fraga_id": fid,
        "status": "visat",
        "fordjupning": "ja",
        "text": text,
        "belagg": [{"adress": a, "korning_id": korning_id} for a in bel],
        "saknat_underlag": ["Detaljerad projektering av grönytor och markuppbyggnad i nästa skede."],
    }


def _utci_pastaende(rt: RapportTjanst, r: Rapport, korning_id: str) -> dict[str, Any] | None:
    from rapport.gyf_utci_belagg import hitta_utci_scenarier

    try:
        utmapp = rt.kalla.utmapp(korning_id)
    except Exception:  # noqa: BLE001
        return None
    scens = hitta_utci_scenarier(utmapp)
    if not scens:
        return None
    fid = (
        "SO-01"
        if "SO-01" in r.fragor
        else (next((f for f in r.fragor if f.startswith(("SO-", "DL-"))), "") or None)
    )
    if fid is None:
        return None
    nycklar = list(scens.keys())
    fore_s = next((s for s in ("bas", "fore", "nulage", "lage_idag") if s in scens), nycklar[0])
    efter_s = next((s for s in nycklar if s != fore_s), None)
    if efter_s is not None:
        bel = [
            f"utci.{fore_s}.utci_medel_c",
            f"utci.{efter_s}.utci_medel_c",
            f"utci.{efter_s}.utci_p90_c",
            f"utci.{efter_s}.t_mrt_medel_c",
            f"utci.{efter_s}.andel_stark_varmestress_pct",
        ]
        text = (
            f"I mikroklimatskissen är UTCI i medel {{{{matt:utci.{fore_s}.utci_medel_c}}}} före och "
            f"{{{{matt:utci.{efter_s}.utci_medel_c}}}} efter förslaget (övre percentil "
            f"{{{{matt:utci.{efter_s}.utci_p90_c}}}}, T_mrt i medel "
            f"{{{{matt:utci.{efter_s}.t_mrt_medel_c}}}}). Andelen med minst stark värmestress är "
            f"{{{{matt:utci.{efter_s}.andel_stark_varmestress_pct}}}}."
        )
    else:
        bel = [
            f"utci.{fore_s}.utci_medel_c",
            f"utci.{fore_s}.utci_p90_c",
            f"utci.{fore_s}.t_mrt_medel_c",
            f"utci.{fore_s}.andel_stark_varmestress_pct",
        ]
        text = (
            f"I mikroklimatskissen för läget idag är UTCI i medel "
            f"{{{{matt:utci.{fore_s}.utci_medel_c}}}} (övre percentil "
            f"{{{{matt:utci.{fore_s}.utci_p90_c}}}}, T_mrt i medel "
            f"{{{{matt:utci.{fore_s}.t_mrt_medel_c}}}}). Andelen med minst stark värmestress är "
            f"{{{{matt:utci.{fore_s}.andel_stark_varmestress_pct}}}}."
        )
    return {
        "fraga_id": fid,
        "status": "visat",
        "fordjupning": "ja",
        "text": text,
        "belagg": [{"adress": a, "korning_id": korning_id} for a in bel],
        "saknat_underlag": ["Kompletterande platsspecifik vind- och grönskeanalys vid detaljprojektering."],
    }


def pastaenden_for(rt: RapportTjanst, r: Rapport) -> list[Mapping[str, Any]]:
    """Påståendena för rapportens ämne och frågor. Kastar `ValueError` om en fråga saknar påstående."""
    from rapport.samlad import aktiva_amnen, korning_for_amne

    demo = r.projekt == "demokvarteret"
    avgransad = har_avgransningspolygon(rt, r)
    flera = len(r.korningar) > 1

    def _skyfall_for() -> list[Mapping[str, Any]]:
        k_sky = korning_for_amne(r, "skyfall") or (r.korningar[0] if r.korningar else None)
        analys = (
            next(
                (a["analys"] for a in k_sky["analyser"] if str(a["losare"]).startswith("vatten.")),
                None,
            )
            if k_sky is not None
            else None
        )
        regnkalla, regntyp = _regnkalla_och_typ(r, rt=rt, analys=analys)
        ps = skyfall_pastaenden(
            r,
            demo=demo,
            regn_ur_idf=_regn_ur_idf(rt, r),
            har_avgransning=avgransad,
            regnkalla=regnkalla,
            regntyp=regntyp,
            rt=rt,
        )
        return list(_med_korning(ps, str(k_sky["korning_id"]) if (flera and k_sky) else None))

    def _dagsljus_for() -> list[Mapping[str, Any]]:
        k_dl = korning_for_amne(r, "dagsljus") or (r.korningar[0] if r.korningar else None)
        ps = dagsljus_pastaenden(rt, r, har_avgransning=avgransad)
        ut_dl: list[Mapping[str, Any]] = list(
            _med_korning(ps, str(k_dl["korning_id"]) if (flera and k_dl) else None)
        )
        if k_dl is not None:
            utci_p = _utci_pastaende(rt, r, str(k_dl["korning_id"]))
            if utci_p is not None:
                ut_dl.append(utci_p)
        return ut_dl

    def _ekologi_for() -> list[Mapping[str, Any]]:
        k_ek = korning_for_amne(r, "ekologi") or (r.korningar[0] if r.korningar else None)
        ps = ekologi_pastaenden(rt, r, demo=demo, har_avgransning=avgransad)
        ut_ek: list[Mapping[str, Any]] = list(
            _med_korning(ps, str(k_ek["korning_id"]) if (flera and k_ek) else None)
        )
        if k_ek is not None:
            gyf_p = _gyf_pastaende(rt, r, str(k_ek["korning_id"]))
            if gyf_p is not None:
                ut_ek.append(gyf_p)
        return ut_ek

    def _luft_for() -> list[Mapping[str, Any]]:
        k_lu = korning_for_amne(r, "luft") or (r.korningar[0] if r.korningar else None)
        ps = luft_pastaenden(rt, r, har_avgransning=avgransad)
        return list(_med_korning(ps, str(k_lu["korning_id"]) if (flera and k_lu) else None))

    def _buller_for() -> list[Mapping[str, Any]]:
        k_bu = korning_for_amne(r, "buller") or (r.korningar[0] if r.korningar else None)
        ps = buller_pastaenden(rt, r, har_avgransning=avgransad)
        return list(_med_korning(ps, str(k_bu["korning_id"]) if (flera and k_bu) else None))

    if r.amne == "skyfall":
        alla = _skyfall_for()
    elif r.amne == "dagsljus":
        alla = _dagsljus_for()
    elif r.amne == "ekologi":
        alla = _ekologi_for()
    elif r.amne == "luft":
        alla = _luft_for()
    elif r.amne == "buller":
        alla = _buller_for()
    elif r.amne == "samlad":
        alla = []
        for a in aktiva_amnen(r):
            if a == "skyfall" and korning_for_amne(r, "skyfall") is not None:
                alla.extend(_skyfall_for())
            elif a == "dagsljus" and korning_for_amne(r, "dagsljus") is not None:
                alla.extend(_dagsljus_for())
            elif a == "ekologi" and korning_for_amne(r, "ekologi") is not None:
                alla.extend(_ekologi_for())
            elif a == "luft" and korning_for_amne(r, "luft") is not None:
                alla.extend(_luft_for())
            elif a == "buller" and korning_for_amne(r, "buller") is not None:
                alla.extend(_buller_for())
    else:
        raise ValueError(saknad_mall(r.amne) or "Ämnet saknar påståenden.")
    valda = [p for p in alla if p["fraga_id"] in set(r.fragor)]
    saknas: Sequence[str] = [f for f in r.fragor if f not in {p["fraga_id"] for p in valda}]
    if saknas:
        raise ValueError(f"Webbflödet har inga påståenden för frågorna {', '.join(saknas)}.")
    return valda
