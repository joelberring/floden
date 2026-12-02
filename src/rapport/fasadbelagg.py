# ruff: noqa: E501
"""Belägg för VSC på fasadpunkter (dagsljus), ur körningens `vsc.csv` (R2).

`dagsljus.vsc_fasad` skriver en CSV per ruta och scenario (`vsc/<scenario>/<ruta>/vsc.csv`, en rad
per fasadpunkt ur K11 med `fasad_id`, `vsc_procent` och `status`). Rapporten räknar inget själv:
Floden (den här modulen, i beläggskällan) läser samma filer som webben visar i resultattabellen och
räknar antal och extremvärden. Kontrollsumman är en hash av alla filer som ingår (`sha256` per fil,
sorterade efter sökväg), så att kontrollen inför export upptäcker ett ändrat resultat.

Adresser (`FlodenBelaggKalla.hamta`):

| Adress | Mått |
| --- | --- |
| `fasad.<analys>.grans_procent`, `fasad.<analys>.kvot` | BRE:s gräns för VSC (27 %) och kvoten mot läget före (0,8): parametrar i måttet, inte resultat |
| `fasad.<analys>.<scenario>.<mått>` | `antal_punkter`, `antal_utan_varde`, `vsc_min_procent`, `vsc_medel_procent`, `antal_under_grans` |
| `fasadjamforelse.<analys>.<fore>.<efter>.<mått>` | punkter som finns i båda scenarierna (samma `fasad_id`): `antal_jamforbara`, `antal_nya`, `antal_borta`, `antal_under_grans_fore`, `antal_under_grans_efter`, `antal_nytt_under_grans`, `antal_under_kvot`, `antal_under_bada`, `max_minskning_procentenheter`, `min_kvot`, `antal_nya_under_grans` |

Gränsen och kvoten (BRE:s riktlinjer för grannpåverkan) är kriterier i *måttets definition*. Floden
anger bara hur många punkter som ligger under dem; ingen bedömning mot krav görs i nivå 1.
"""

from __future__ import annotations

import csv
import hashlib
import math
import statistics
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final

from dagsljus.inomhus_sallning import klassificera_bre_209, salla_typrum_df
from gemensamt.hash import sha256_fil
from rapport.pastaende import Belagg

if TYPE_CHECKING:
    from rapport.belaggskalla import FlodenBelaggKalla

BRE_VSC_GRANS_PROCENT: Final[float] = 27.0
"""BRE:s gräns för vertikal himmelskomponent (VSC) vid fasad: 27 %."""
BRE_VSC_KVOT: Final[float] = 0.8
"""Under gränsen: kvoten mot läget före (efter / före) som BRE kräver, 0,8."""

_TID_VSC: Final[str] = "ingen tidsdimension (mulen himmel)"
_NAMNARE_PUNKTER: Final[str] = (
    "fasadpunkter (K11) i hela området; inte verkliga fönster"
)
_NAMNARE_JFR: Final[str] = _NAMNARE_PUNKTER
"""Samma nämnare för enskilda scenarier och jämförelser (påståenden blandar dem); jämförelsens
urval (punkter som finns i både före och efter) står i måttets statistik."""

PUNKTMATT: Final[tuple[str, ...]] = (
    "antal_punkter",
    "antal_utan_varde",
    "vsc_min_procent",
    "vsc_medel_procent",
    "antal_under_grans",
)
VANINGSMATT: Final[tuple[str, ...]] = (
    *PUNKTMATT,
    "vsc_median_procent",
    "andel_under_27_pct",
    "andel_under_15_pct",
    "andel_under_5_pct",
)
JAMFORMATT: Final[tuple[str, ...]] = (
    "antal_jamforbara",
    "antal_nya",
    "antal_borta",
    "antal_under_grans_fore",
    "antal_under_grans_efter",
    "antal_nytt_under_grans",
    "antal_under_kvot",
    "antal_under_bada",
    "max_minskning_procentenheter",
    "min_kvot",
    "antal_nya_under_grans",
)
PARAMETRAR: Final[tuple[str, ...]] = ("grans_procent", "kvot")


class FasadFel(Exception):
    """Fasadpunkterna kan inte läsas ur körningen."""


@dataclass(frozen=True)
class Fasadvarden:
    """VSC per `fasad_id` för ett scenario, och vilka filer det kommer ur."""

    vsc: Mapping[str, float]
    antal_utan_varde: int
    filer: tuple[str, ...]
    sha256: str
    vaning: Mapping[str, int] = field(default_factory=dict)
    byggnad_id: Mapping[str, str] = field(default_factory=dict)
    vaderstreck: Mapping[str, str] = field(default_factory=dict)
    vaningar: Mapping[int, Fasadvarden] = field(default_factory=dict)
    antal_utan_varde_per_vaning: Mapping[int, int] = field(default_factory=dict)


@dataclass(frozen=True)
class ByggnadExponering:
    """Sammanfattning av fasadexponering (VSC & översiktlig typrumssållning) för en byggnad."""

    byggnad_id: str
    antal_punkter: int
    varsta_vaning: int | None
    vsc_min_procent: float
    vsc_median_procent: float
    vsc_medel_procent: float
    andel_under_27_pct: float
    andel_under_15_pct: float
    andel_under_5_pct: float
    bre_klass: str
    bre_etikett: str
    typrum_df_min_procent: float
    typrum_df_median_procent: float
    typrum_df_klass: str


def _vaning_fran_rad(rad: Mapping[str, str], fid: str, rel: str) -> int | None:
    raw = (rad.get("vaning") or "").strip()
    if raw:
        try:
            v = int(raw)
        except ValueError as exc:
            raise FasadFel(f"{rel}: ogiltigt våningsnummer '{raw}' för {fid}.") from exc
        if v < 1:
            raise FasadFel(f"{rel}: våningsnummer måste vara >= 1, fick {v} för {fid}.")
        return v
    svans = fid.rsplit(":", 1)[-1].strip()
    if svans.isdigit() and int(svans) >= 1:
        return int(svans)
    return None


def las_fasadvarden(utmapp: Path, analys: str, scenario: str) -> Fasadvarden:
    """Alla `vsc.csv` för analysen och scenariot (en per ruta), sammanslagna per `fasad_id`."""
    filer = sorted((utmapp / analys / scenario).glob("*/vsc.csv"))
    if not filer:
        raise FasadFel(f"Inga vsc.csv för {analys}/{scenario} i körningen (är analysen VSC?).")
    vsc: dict[str, float] = {}
    vaning_map: dict[str, int] = {}
    byggnad_map: dict[str, str] = {}
    vaderstreck_map: dict[str, str] = {}
    per_vaning_vsc: dict[int, dict[str, float]] = {}
    utan_per_vaning: dict[int, int] = {}
    utan = 0
    delar: list[str] = []
    for fil in filer:
        rel = fil.relative_to(utmapp).as_posix()
        delar.append(f"{rel}:{sha256_fil(fil)}")
        with fil.open(encoding="utf-8", newline="") as fh:
            for rad in csv.DictReader(fh):
                fid = rad.get("fasad_id", "")
                text = (rad.get("vsc_procent") or "").strip()
                if not fid:
                    raise FasadFel(f"{rel}: en rad saknar fasad_id.")
                if fid in vsc:
                    raise FasadFel(
                        f"{rel}: fasadpunkten {fid} finns i flera rutor (varje punkt ska ägas av "
                        "en ruta)."
                    )
                v_nr = _vaning_fran_rad(rad, fid, rel)
                if rad.get("status") != "ok" or not text:
                    utan += 1
                    if v_nr is not None:
                        utan_per_vaning[v_nr] = utan_per_vaning.get(v_nr, 0) + 1
                    continue
                v = float(text)
                if not math.isfinite(v):
                    raise FasadFel(f"{rel}: VSC för {fid} är inte ett ändligt tal.")
                vsc[fid] = v
                if v_nr is not None:
                    vaning_map[fid] = v_nr
                    per_vaning_vsc.setdefault(v_nr, {})[fid] = v
                bid = (rad.get("byggnad_id") or "").strip()
                if bid:
                    byggnad_map[fid] = bid
                vst = (rad.get("vaderstreck") or "").strip()
                if vst:
                    vaderstreck_map[fid] = vst
    filer_rel = tuple(f.relative_to(utmapp).as_posix() for f in filer)
    sha_tot = hashlib.sha256("\n".join(delar).encode("utf-8")).hexdigest()
    vaningar_ut: dict[int, Fasadvarden] = {}
    for k in sorted(per_vaning_vsc):
        kv = per_vaning_vsc[k]
        vaningar_ut[k] = Fasadvarden(
            vsc=kv,
            antal_utan_varde=utan_per_vaning.get(k, 0),
            filer=filer_rel,
            sha256=sha_tot,
            vaning={fid: k for fid in kv},
            byggnad_id={fid: byggnad_map[fid] for fid in kv if fid in byggnad_map},
            vaderstreck={fid: vaderstreck_map[fid] for fid in kv if fid in vaderstreck_map},
        )
    return Fasadvarden(
        vsc,
        utan,
        filer_rel,
        sha_tot,
        vaning=vaning_map,
        byggnad_id=byggnad_map,
        vaderstreck=vaderstreck_map,
        vaningar=vaningar_ut,
        antal_utan_varde_per_vaning=utan_per_vaning,
    )


def _kombinerad(*delar: Fasadvarden) -> str:
    return delar[0].sha256 if len(delar) == 1 else hashlib.sha256(
        "\n".join(d.sha256 for d in delar).encode("utf-8")
    ).hexdigest()


def _berakna_fasadmatt(
    vals: list[float],
    antal_utan: int,
    matt: str,
    *,
    tillatna: tuple[str, ...] = VANINGSMATT,
) -> tuple[float, str, float, str, str]:
    if matt == "antal_punkter":
        return float(len(vals)), "st", 1.0, "antal fasadpunkter med beräknat VSC", "antal"
    if matt == "antal_utan_varde":
        return (
            float(antal_utan), "st", 1.0,
            "antal fasadpunkter utan VSC (inuti hinder eller utanför data)", "antal",
        )  # fmt: skip
    if not vals:
        raise FasadFel("Inga fasadpunkter med VSC i scenariot.")
    if matt == "vsc_min_procent":
        return (
            min(vals), "%", 0.1, "vertikal himmelskomponent (VSC) vid fasad",
            "minsta värde bland fasadpunkterna",
        )  # fmt: skip
    if matt == "vsc_medel_procent":
        return (
            sum(vals) / len(vals), "%", 0.1, "vertikal himmelskomponent (VSC) vid fasad",
            "medelvärde över fasadpunkterna (inte viktat efter fasadlängd)",
        )  # fmt: skip
    if matt == "vsc_median_procent":
        return (
            float(statistics.median(vals)), "%", 0.1, "vertikal himmelskomponent (VSC) vid fasad",
            "median över fasadpunkterna (inte viktat efter fasadlängd)",
        )  # fmt: skip
    if matt == "antal_under_grans":
        n = sum(1 for x in vals if x < BRE_VSC_GRANS_PROCENT)
        return (
            float(n), "st", 1.0,
            "antal fasadpunkter med VSC under BRE:s gräns (parametern grans_procent)", "antal",
        )  # fmt: skip
    if matt == "andel_under_27_pct":
        pct = 100.0 * sum(1 for x in vals if x < 27.0) / len(vals)
        return (
            pct, "%", 0.1, "andel fasadpunkter med VSC under 27 % (BRE-gräns)",
            "andel av fasadpunkterna med giltigt VSC",
        )  # fmt: skip
    if matt == "andel_under_15_pct":
        pct = 100.0 * sum(1 for x in vals if x < 15.0) / len(vals)
        return (
            pct, "%", 0.1, "andel fasadpunkter med VSC under 15 % (starkt begränsad BRE-nivå)",
            "andel av fasadpunkterna med giltigt VSC",
        )  # fmt: skip
    if matt == "andel_under_5_pct":
        pct = 100.0 * sum(1 for x in vals if x < 5.0) / len(vals)
        return (
            pct, "%", 0.1, "andel fasadpunkter med VSC under 5 % (kritisk BRE-nivå)",
            "andel av fasadpunkterna med giltigt VSC",
        )  # fmt: skip
    raise FasadFel(f"Okänt mått '{matt}'. Tillåtna: {', '.join(tillatna)}.")


def punktmatt(v: Fasadvarden, matt: str) -> tuple[float, str, float, str, str]:
    """(värde, enhet, upplösning, storhet, statistik) för ett mått på ett scenario."""
    return _berakna_fasadmatt(list(v.vsc.values()), v.antal_utan_varde, matt)


def vaningsmatt(v: Fasadvarden, vaning: int, matt: str) -> tuple[float, str, float, str, str]:
    """(värde, enhet, upplösning, storhet, statistik) för en specifik våning i ett scenario."""
    sub = v.vaningar.get(vaning)
    if sub is None:
        utan = v.antal_utan_varde_per_vaning.get(vaning, 0)
        if matt == "antal_punkter":
            return 0.0, "st", 1.0, "antal fasadpunkter med beräknat VSC", "antal"
        if matt == "antal_utan_varde" and vaning in v.antal_utan_varde_per_vaning:
            return (
                float(utan), "st", 1.0,
                "antal fasadpunkter utan VSC (inuti hinder eller utanför data)", "antal",
            )  # fmt: skip
        raise FasadFel(f"Inga fasadpunkter med VSC på våning {vaning}.")
    return _berakna_fasadmatt(list(sub.vsc.values()), sub.antal_utan_varde, matt)


def topp_utsatta_byggnader(
    v: Fasadvarden, limit: int | None = 10
) -> tuple[ByggnadExponering, ...]:
    """Returnerar de mest utsatta byggnaderna sorterade efter lägsta VSC (sämst först)."""
    per_bygg: dict[str, list[tuple[float, int | None]]] = {}
    for fid, val in v.vsc.items():
        bid = v.byggnad_id.get(fid, "").strip()
        if not bid:
            continue
        per_bygg.setdefault(bid, []).append((val, v.vaning.get(fid)))
    poster: list[ByggnadExponering] = []
    for bid, punkter in per_bygg.items():
        vals = [val for val, _vn in punkter]
        n = len(vals)
        v_min = min(vals)
        v_med = float(statistics.median(vals))
        v_medel = sum(vals) / n
        varsta_vaning: int | None = None
        for _val, vn in sorted(punkter, key=lambda x: (x[0], x[1] if x[1] is not None else 10**6)):
            if vn is not None:
                varsta_vaning = vn
                break
        bre = klassificera_bre_209(min(100.0, max(0.0, v_min)))
        df_min = salla_typrum_df(min(100.0, max(0.0, v_min)))
        df_med = salla_typrum_df(min(100.0, max(0.0, v_med)))
        poster.append(
            ByggnadExponering(
                byggnad_id=bid,
                antal_punkter=n,
                varsta_vaning=varsta_vaning,
                vsc_min_procent=v_min,
                vsc_median_procent=v_med,
                vsc_medel_procent=v_medel,
                andel_under_27_pct=100.0 * sum(1 for x in vals if x < 27.0) / n,
                andel_under_15_pct=100.0 * sum(1 for x in vals if x < 15.0) / n,
                andel_under_5_pct=100.0 * sum(1 for x in vals if x < 5.0) / n,
                bre_klass=bre.klass,
                bre_etikett=bre.etikett,
                typrum_df_min_procent=df_min.df_procent,
                typrum_df_median_procent=df_med.df_procent,
                typrum_df_klass=df_min.bre_etikett,
            )
        )
    poster.sort(key=lambda b: (b.vsc_min_procent, b.vsc_median_procent, b.byggnad_id))
    if limit is not None:
        poster = poster[: max(0, int(limit))]
    return tuple(poster)


def jamformatt(
    fore: Fasadvarden, efter: Fasadvarden, matt: str
) -> tuple[float, str, float, str, str]:
    """(värde, enhet, upplösning, storhet, statistik) för ett mått över före och efter."""
    gemensamma = sorted(set(fore.vsc) & set(efter.vsc))
    par = [(fore.vsc[i], efter.vsc[i]) for i in gemensamma]
    g = BRE_VSC_GRANS_PROCENT
    k = BRE_VSC_KVOT
    antal = "antal"
    if matt == "antal_jamforbara":
        return float(len(par)), "st", 1.0, "antal fasadpunkter som finns både före och efter", antal
    if matt == "antal_nya":
        n = len(set(efter.vsc) - set(fore.vsc))
        return float(n), "st", 1.0, "antal fasadpunkter som bara finns efter (nya fasader)", antal
    if matt == "antal_borta":
        n = len(set(fore.vsc) - set(efter.vsc))
        return float(n), "st", 1.0, "antal fasadpunkter som bara finns före (borttagna fasader)", antal
    if matt == "antal_nya_under_grans":
        n = sum(1 for i in set(efter.vsc) - set(fore.vsc) if efter.vsc[i] < g)
        return (
            float(n), "st", 1.0,
            "antal nya fasadpunkter med VSC under BRE:s gräns (parametern grans_procent)", antal,
        )  # fmt: skip
    if not par:
        raise FasadFel("Inga fasadpunkter finns i både före och efter.")
    if matt == "antal_under_grans_fore":
        n = sum(1 for a, _b in par if a < g)
        return float(n), "st", 1.0, "antal jämförbara punkter med VSC före under BRE:s gräns", antal
    if matt == "antal_under_grans_efter":
        n = sum(1 for _a, b in par if b < g)
        return float(n), "st", 1.0, "antal jämförbara punkter med VSC efter under BRE:s gräns", antal
    if matt == "antal_nytt_under_grans":
        n = sum(1 for a, b in par if a >= g > b)
        return (
            float(n), "st", 1.0,
            "antal jämförbara punkter som går från över till under BRE:s gräns", antal,
        )  # fmt: skip
    if matt == "antal_under_kvot":
        n = sum(1 for a, b in par if a > 0 and b < k * a)
        return (
            float(n), "st", 1.0,
            "antal jämförbara punkter där VSC efter är lägre än kvoten (parametern kvot) av VSC före",
            antal,
        )  # fmt: skip
    if matt == "antal_under_bada":
        n = sum(1 for a, b in par if a > 0 and b < g and b < k * a)
        return (
            float(n), "st", 1.0,
            "antal jämförbara punkter som ligger under både BRE:s gräns och kvoten mot före", antal,
        )  # fmt: skip
    if matt == "max_minskning_procentenheter":
        return (
            max(0.0, max(a - b for a, b in par)), "procentenheter", 0.1,
            "största minskning av VSC i en fasadpunkt (före minus efter)",
            "största värde bland de jämförbara punkterna",
        )  # fmt: skip
    if matt == "min_kvot":
        kv = [b / a for a, b in par if a > 0]
        if not kv:
            raise FasadFel("Inga jämförbara punkter med VSC över noll före.")
        return (
            min(kv), "andel", 0.01, "kvot mellan VSC efter och före i en fasadpunkt",
            "minsta värde bland de jämförbara punkterna",
        )  # fmt: skip
    raise FasadFel(f"Okänt mått '{matt}'. Tillåtna: {', '.join(JAMFORMATT)}.")


def _forsta_scenario(kalla: FlodenBelaggKalla, korning_id: str, analys: str) -> str:
    for t in kalla._resultat(korning_id)["tabeller"]:  # noqa: SLF001
        if t["analys"] == analys and t["rader"]:
            return str(t["rader"][0]["scenario"])
    raise FasadFel(f"Analysen '{analys}' har inga resultat i körningen.")


def parameter_belagg(
    kalla: FlodenBelaggKalla, adress: str, korning_id: str, analys: str, namn: str
) -> Belagg:
    """BRE:s gräns eller kvoten som belägg (parametrar i måttets definition, inte resultat)."""
    losare = kalla._losare(korning_id, analys)  # noqa: SLF001
    _m, msha = kalla._manifest(korning_id, "run.json")  # noqa: SLF001
    if namn == "grans_procent":
        varde, enhet, upp = BRE_VSC_GRANS_PROCENT, "%", 0.1
        storhet = "BRE:s gräns för vertikal himmelskomponent (VSC) vid fasad"
    else:
        varde, enhet, upp = BRE_VSC_KVOT, "andel", 0.01
        storhet = "BRE:s kvot mellan VSC efter och före när VSC efter är under gränsen"
    return Belagg(
        adress=adress,
        korning_id=korning_id,
        fil="run.json",
        fil_sha256=msha,
        manifest="run.json",
        manifest_sha256=msha,
        analys=analys,
        losare=losare,
        scenarier=(),
        mottagare="måttets definition",
        namnare="parameter i måttet (gäller alla fasadpunkter)",
        matt=f"vsc:{namn}",
        storhet=storhet,
        enhet=enhet,
        tidsdefinition=_TID_VSC,
        statistik="parameter i måttets definition (indata, ingen statistik)",
        varde=varde,
        upplosning=upp,
        jamforbarhet=kalla._jamforbarhet(korning_id, analys, (_forsta_scenario(kalla, korning_id, analys),)),  # noqa: SLF001
    )


def fasad_belagg(
    kalla: FlodenBelaggKalla, adress: str, korning_id: str, delar: list[str]
) -> Belagg:
    """Belägg för adresserna `fasad.…` och `fasadjamforelse.…` (se modulens beskrivning)."""
    typ = delar[0]
    utmapp = kalla.utmapp(korning_id)
    try:
        if typ == "fasad" and len(delar) == 3 and delar[2] in PARAMETRAR:
            return parameter_belagg(kalla, adress, korning_id, delar[1], delar[2])
        if typ == "fasad" and len(delar) == 4:
            _t, analys, scenario, matt = delar
            v = las_fasadvarden(utmapp, analys, scenario)
            varde, enhet, upp, storhet, stat = punktmatt(v, matt)
            scen: tuple[str, ...] = (scenario,)
            sha, filer = v.sha256, f"{analys}/{scenario}/*/vsc.csv"
            namnare, mott = _NAMNARE_PUNKTER, f"scenario {scenario}"
            matt_kod = f"vsc:{matt}"
        elif typ == "fasad" and len(delar) == 5 and delar[3].startswith("vaning_"):
            _t, analys, scenario, vaning_del, matt = delar
            k_str = vaning_del[len("vaning_") :]
            if not k_str.isdigit() or int(k_str) < 1:
                raise FasadFel(f"Ogiltig våningsangivelse '{vaning_del}' i adressen '{adress}'.")
            vaning_nr = int(k_str)
            v = las_fasadvarden(utmapp, analys, scenario)
            varde, enhet, upp, storhet, stat = vaningsmatt(v, vaning_nr, matt)
            scen = (scenario,)
            sha, filer = v.sha256, f"{analys}/{scenario}/*/vsc.csv"
            namnare, mott = _NAMNARE_PUNKTER, f"scenario {scenario}, våning {vaning_nr}"
            matt_kod = f"vsc:vaning_{vaning_nr}:{matt}"
        elif typ == "fasadjamforelse" and len(delar) == 5:
            _t, analys, fore_id, efter_id, matt = delar
            fore = las_fasadvarden(utmapp, analys, fore_id)
            efter = las_fasadvarden(utmapp, analys, efter_id)
            varde, enhet, upp, storhet, stat = jamformatt(fore, efter, matt)
            scen = (fore_id, efter_id)
            sha = _kombinerad(fore, efter)
            filer = f"{analys}/{fore_id}/*/vsc.csv + {analys}/{efter_id}/*/vsc.csv"
            namnare, mott = _NAMNARE_JFR, "hela beräkningsområdet"
            matt_kod = f"vsc:{matt}"
        else:
            raise FasadFel(
                f"Adressen '{adress}' ska vara fasad.<analys>.<scenario>[.vaning_<k>].<mått>, "
                "fasad.<analys>.grans_procent|kvot eller "
                "fasadjamforelse.<analys>.<fore>.<efter>.<mått>."
            )
    except FasadFel as exc:
        from rapport.belaggskalla import BelaggFel

        raise BelaggFel(str(exc)) from exc
    losare = kalla._losare(korning_id, analys)  # noqa: SLF001
    _m, msha = kalla._manifest(korning_id, "run.json")  # noqa: SLF001
    if losare != "dagsljus.vsc_fasad":
        from rapport.belaggskalla import BelaggFel

        raise BelaggFel(f"Analysen '{analys}' är inte VSC på fasadpunkter ({losare}).")
    return Belagg(
        adress=adress,
        korning_id=korning_id,
        fil=filer,
        fil_sha256=sha,
        manifest="run.json",
        manifest_sha256=msha,
        analys=analys,
        losare=losare,
        scenarier=scen,
        mottagare=mott,
        namnare=namnare,
        matt=matt_kod,
        storhet=storhet,
        enhet=enhet,
        tidsdefinition=_TID_VSC,
        statistik=stat,
        varde=float(varde),
        upplosning=upp,
        jamforbarhet=kalla._jamforbarhet(korning_id, analys, scen),  # noqa: SLF001
    )


__all__ = [
    "BRE_VSC_GRANS_PROCENT",
    "BRE_VSC_KVOT",
    "JAMFORMATT",
    "PARAMETRAR",
    "PUNKTMATT",
    "VANINGSMATT",
    "ByggnadExponering",
    "FasadFel",
    "Fasadvarden",
    "fasad_belagg",
    "jamformatt",
    "las_fasadvarden",
    "punktmatt",
    "topp_utsatta_byggnader",
    "vaningsmatt",
]
