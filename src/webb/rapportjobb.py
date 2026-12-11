# ruff: noqa: E501
"""Skapa rapport i webben: `POST /api/projekt/<id>/rapporter` och jobbets status (K48).

Samma kod som MCP-verktygen `bestallning_skapa` och `rapport_skapa` (`RapportTjanst`), därefter påståenden ur
referensflödet (`rapport.webbflode`, utan AI), kontroll och export till PDF och Word. Rapporten tar tid (kartor,
kontroll, två exporter), så den körs som ett **jobb** med status, som körningarna (`webb.fragor`): ett anrop startar
(HTTP 202), `GET .../rapporter/jobb/<jobb_id>` följs tills `status` är `klar` eller `fel`. Jobbet sparas som
`<rapportmapp>/jobb/<jobb_id>.json`. Ett jobb i taget (kartritningen är tung); fler köas.

Ett jobb som inte blir klart slutar alltid som `fel` med besked (åtgärdsplan 3.6): processen som äger ett köat eller
pågående jobb håller ett ägarlås (`flock` på `<jobb_id>.las` bredvid jobbfilen, samma mönster som körningarnas
`.agare.las` i `webb.fragor`), och jobb som ingen levande process äger blir `fel` när tjänsten startar och när någon
frågar efter dem. Varje steg har en tidsgräns (`STEG_MAX_S`). Blir jobbet `fel` efter att rapporten skapats märks
rapporten som ofullständig (en underkänd kontrollpunkt `rapportjobb` och händelsen `jobb_avbrutet`), och
`ofullstandig_orsak` gör att den inte går att exportera. Samma rapport (projekt och ämne) kan inte beställas medan ett
jobb pågår, högst `FLODEN_RAPPORT_MAX_PER_TIMME` gånger per timme och, med AI-skriven text, högst
`FLODEN_RAPPORT_AI_MAX_PER_DYGN` gånger per dygn; AI-tokenen räknas också per projekt och dygn ur jobbfilerna, så att
taket gäller efter en omstart.

Behörighet prövas av `FlodenApiApp.hantera_http` (utredare i projektet, `effektiv_projektroll`). Körningen som
rapporten bygger på måste höra till projektet. Inga personuppgifter: jobbfilen och loggen har id:n, ämne och
status, aldrig syftestext.
"""

from __future__ import annotations

import contextlib
import csv
import errno
import io
import json
import logging
import math
import os
import queue
import re
import threading
import time
import urllib.parse
from collections.abc import Mapping, Sequence
from dataclasses import fields as dataclass_fields
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from webb.fel import FlodenWebbFel
from webb.resultatlager import VATTEN_TROSKEL_MAX_M, VATTEN_TROSKEL_MIN_M

if TYPE_CHECKING:
    from rapport.skissrapport import RapportTjanst
    from webb.api import FlodenApiApp

# `rapport.*` och `floden_mcp.*` importerar `webb.api`: de importeras först när de behövs (cirkelimport).

try:  # fcntl finns inte på Windows; då gäller bara jobben i den egna processens minne
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

_logg = logging.getLogger(__name__)

AMNEN_ORDNING: Final[tuple[str, ...]] = ("skyfall", "dagsljus", "ekologi", "luft", "buller")
RAPPORT_AMNEN: Final[tuple[str, ...]] = (*AMNEN_ORDNING, "samlad")
STEG: Final[tuple[tuple[str, str], ...]] = (
    ("skapar", "Skapar rapporten och ritar kartor"),
    ("paastaenden", "Skriver påståenden med belägg"),
    ("kontrollerar", "Kontrollerar rapporten"),
    ("exporterar", "Exporterar PDF och Word"),
)
STEG_RESONEMANG: Final = ("resonemang", "Låter språkmodellen skriva löptexten och granskar den")
LOKAL_NYCKEL_MILJO: Final = "FLODEN_ANTHROPIC_NYCKEL"
"""Bara utan inloggning (egen dator): nyckeln läses ur miljön i stället för ur kontot."""
_JOBB_RE = re.compile(r"^j-[0-9a-f]{12}$")

STEG_MAX_S: Final[dict[str, float]] = {
    "ko": 3600.0,
    "skapar": 1800.0,
    "paastaenden": 900.0,
    "resonemang": 1800.0,
    "kontrollerar": 1200.0,
    "exporterar": 1800.0,
}
"""Tidsgräns per steg i sekunder (3.6); `ko` är längsta tiden i kö. För `resonemang` gäller gränsen anropen till språkmodellen; kontrollen av
texten efteråt får `RESONEMANG_MARGINAL_S` till innan jobbet räknas som fastnat."""
RESONEMANG_MARGINAL_S: Final = 600.0
MILJO_MAX_PER_TIMME: Final = "FLODEN_RAPPORT_MAX_PER_TIMME"
STANDARD_MAX_PER_TIMME: Final = 6
"""Högst så många rapportjobb per projekt och ämne under den senaste timmen (alla, även de som blev `fel`)."""
MILJO_AI_MAX_PER_DYGN: Final = "FLODEN_RAPPORT_AI_MAX_PER_DYGN"
STANDARD_AI_MAX_PER_DYGN: Final = 3
"""Högst så många rapportjobb med AI-skriven text per projekt och ämne under det senaste dygnet."""
FEL_UTAN_AGARE: Final = (
    "Rapportjobbet avbröts när servern stoppades eller startades om: ingen serverprocess kör det längre. "
    "Rapporten blev inte klar och kan inte exporteras. Skapa rapporten igen."
)
HANDELSE_AVBRUTET: Final = "jobb_avbrutet"
"""Händelsen i rapportens `handelser` (K33) när rapportjobbet slutade som `fel` efter att rapporten skapats."""
_LAST_AV_ANNAN: Final = frozenset({errno.EWOULDBLOCK, errno.EAGAIN})


class _JobbAvbrutet(Exception):
    """Jobbet är redan `fel` (tidsgränsen): tråden slutar utan att skriva över beskedet."""


class _Tidsgrans(Exception):
    def __init__(self, steg: str, grans_s: float) -> None:
        super().__init__(steg)
        self.steg = steg
        self.grans_s = grans_s


def _env_heltal(namn: str, forval: int) -> int:
    try:
        tal = int(os.environ.get(namn, "") or forval)
    except ValueError:
        return forval
    return tal if tal >= 1 else forval


def _las_jobbfil(fil: Path) -> dict[str, Any] | None:
    try:
        d = json.loads(fil.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def _agare_lever(las_fil: Path) -> bool:
    """Sant om en levande process (också den här) håller jobbets ägarlås. Saknas låsfilen (jobbet skrevs av en
    äldre version), går låset att ta, eller stöds inte låsning, äger ingen jobbet."""
    if fcntl is None:
        return False
    try:
        fd = os.open(las_fil, os.O_RDWR)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            return exc.errno in _LAST_AV_ANNAN
        return False
    finally:
        os.close(fd)


def _alder_s(p: Mapping[str, Any], nu: datetime) -> float:
    try:
        t = datetime.fromisoformat(str(p.get("skapad")))
    except ValueError:
        return math.inf
    if t.tzinfo is None:
        t = t.replace(tzinfo=UTC)
    return max(0.0, (nu - t).total_seconds())


def ofullstandig_orsak(rapportmapp: str | Path, rapport: Any) -> str | None:
    """Varför rapporten är ofullständig, eller None. Bara rapporter som den här koden har märkt räknas: händelsen
    `jobb_avbrutet` eller kontrollpunkten `rapportjobb` (ett rapportjobb som dömdes som `fel` efter att rapporten
    skapats). Rapporter från jobb som äldre kod skrev exporteras efter den vanliga kontrollen, som förut.
    Används av `RapportTjanst.exportera`. `rapportmapp` används inte längre men behålls i anropet."""
    del rapportmapp
    for h in getattr(rapport, "handelser", ()) or ():
        if isinstance(h, Mapping) and h.get("handelse") == HANDELSE_AVBRUTET:
            return str(h.get("detalj") or "rapportjobbet blev inte klart")
    kontroll = getattr(rapport, "kontroll", None)
    if isinstance(kontroll, Mapping):
        for q in kontroll.get("punkter", []) or []:
            if isinstance(q, Mapping) and q.get("id") == "rapportjobb" and not q.get("godkand"):
                fel = q.get("fel") or []
                return str(fel[0]) if fel else "rapportjobbet blev inte klart"
    return None


def _steg_for(p: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    """Jobbets steg. Med AI-skrivet resonemang tillkommer ett steg före kontrollen."""
    ai = p.get("ai")
    if isinstance(ai, dict) and ai.get("begard"):
        return (*STEG[:2], STEG_RESONEMANG, *STEG[2:])
    return STEG
_BEST_FALT = {"syfte", "skede", "mottagare_roll", "amnen", "villkor", "fragor", "bara_med_underlag", "scenario", "projekt"}
_LUFT_FALT = {
    "serie_fore_csv",
    "serie_efter_csv",
    "bakgrund_ug_m3",
    "osakerhet_halt_rel",
    "osakerhet_bakgrund_ug_m3",
    "emissionsfaktor_intervall",
    "depositionsfaktor_intervall",
    "grans_dygn_ug_m3",
    "max_dygn_ar",
    "receptor",
}
_LUFT_HALT_KOLUMNER: Final[tuple[str, ...]] = ("lokal_ug_m3", "halt_ug_m3", "halt_bidrag_ug_m3")
_LUFT_TID_KOLUMNER: Final[tuple[str, ...]] = ("tid", "tid_s", "timme")
_MAX_LUFT_CSV_BYTES: Final[int] = 5 * 1024 * 1024
_MAX_FRAGOR = 200
STANDARD_SYFTE = "Tidig sållning av frågorna för förslaget."
LUFT_INDATA_TEXT = (
    "Skissunderlaget för luft (PM10, luft.mkn) bygger på en extern timserie (CSV) och en uttryckligt "
    "angiven bakgrundshalt (µg/m³). Ange timserie och bakgrund för att skapa rapporten."
)


def _nu() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _krav_tal(varde: Any, namn: str, *, minst: float | None = None, over: float | None = None, under: float | None = None) -> float:
    if isinstance(varde, bool) or not isinstance(varde, int | float):
        raise FlodenWebbFel(f"{namn} måste vara ett ändligt tal.", status_kod=400)
    try:
        tal = float(varde)
    except OverflowError as exc:
        raise FlodenWebbFel(
            f"{namn} måste vara ett ändligt tal (inte NaN eller oändligt).",
            status_kod=400,
        ) from exc
    if not math.isfinite(tal):
        raise FlodenWebbFel(f"{namn} måste vara ett ändligt tal (inte NaN eller oändligt).", status_kod=400)
    if minst is not None and tal < minst:
        raise FlodenWebbFel(f"{namn} måste vara >= {minst:g} (fick {tal:g}).", status_kod=400)
    if over is not None and tal <= over:
        raise FlodenWebbFel(f"{namn} måste vara > {over:g} (fick {tal:g}).", status_kod=400)
    if under is not None and tal >= under:
        raise FlodenWebbFel(f"{namn} måste vara < {under:g} (fick {tal:g}).", status_kod=400)
    return tal


def _tolka_intervall(varde: Any, namn: str, *, strikt_positiv: bool) -> list[float]:
    if not isinstance(varde, list | tuple) or len(varde) != 2:
        raise FlodenWebbFel(f"{namn} måste vara två tal [lägst, högst].", status_kod=400)
    lo = _krav_tal(varde[0], f"{namn}[0]", over=0.0 if strikt_positiv else None, minst=None if strikt_positiv else 0.0)
    hi = _krav_tal(varde[1], f"{namn}[1]", over=0.0 if strikt_positiv else None, minst=None if strikt_positiv else 0.0)
    if lo > hi:
        raise FlodenWebbFel(f"{namn}: undre gräns ({lo:g}) får inte vara större än övre ({hi:g}).", status_kod=400)
    return [lo, hi]


def _tolka_luft_bool(varde: str | None, kolumn: str, namn: str, rad_nr: int) -> bool:
    text = (varde or "").strip().lower()
    if text in ("1", "true", "ja", "sant"):
        return True
    if text in ("0", "false", "nej", "falskt", ""):
        return False
    raise FlodenWebbFel(f"{namn} rad {rad_nr}: ogiltigt värde {varde!r} i '{kolumn}'.", status_kod=400)


def _validera_luft_csv(raw: Any, namn: str, *, receptor: str | None = None) -> str:
    """Validerar en extern eller Floden-genererad timserie-CSV för `luft.mkn`.

    För Flodens timserieformat (`halt_bidrag_ug_m3`, med valfria `receptor`, `svag_vind`,
    `ogiltig`) följs samma regler som `karna.luft_losare.LuftMkn` och originalkolumnerna
    bevaras så att `svag_vind`/`ogiltig` och receptorurval följer med till `luft.mkn`.
    Enkla externa serier (`lokal_ug_m3`/`halt_ug_m3`) normaliseras till `tid,lokal_ug_m3`.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise FlodenWebbFel(f"{namn} måste vara en icke-tom CSV-text.", status_kod=400)
    if len(raw.encode("utf-8")) > _MAX_LUFT_CSV_BYTES:
        raise FlodenWebbFel(f"{namn} är för stor (högst 5 MB).", status_kod=400)
    text = raw.lstrip("\ufeff")
    lasare = csv.reader(io.StringIO(text))
    rubrik = next(lasare, None)
    if not rubrik:
        raise FlodenWebbFel(f"{namn} saknar rubrikrad (ange t.ex. tid,lokal_ug_m3 eller tid_s,halt_ug_m3).", status_kod=400)
    norm_rubrik = [k.strip().lower() for k in rubrik]
    kol_per_namn = {k: i for i, k in enumerate(norm_rubrik) if k}
    if "halt_bidrag_ug_m3" in kol_per_namn:
        halt_kol = kol_per_namn["halt_bidrag_ug_m3"]
        rec_kol = kol_per_namn.get("receptor")
        svag_kol = kol_per_namn.get("svag_vind")
        ogilt_kol = kol_per_namn.get("ogiltig")
        alla_rader = [
            (rad_nr, rad)
            for rad_nr, rad in enumerate(lasare, start=2)
            if rad and any(cell.strip() for cell in rad)
        ]
        if rec_kol is not None:
            alla_rec = sorted(
                {rad[rec_kol].strip() if rec_kol < len(rad) else "" for _, rad in alla_rader}
            )
            if receptor is not None:
                valda_rader = [
                    (nr, rad)
                    for nr, rad in alla_rader
                    if (rad[rec_kol].strip() if rec_kol < len(rad) else "") == receptor
                ]
                if not valda_rader:
                    raise FlodenWebbFel(
                        f"{namn}: receptorn '{receptor}' saknas (tillgängliga: {alla_rec}).",
                        status_kod=400,
                    )
            elif "maxcell" in alla_rec:
                valda_rader = [
                    (nr, rad)
                    for nr, rad in alla_rader
                    if (rad[rec_kol].strip() if rec_kol < len(rad) else "") == "maxcell"
                ]
            elif len(alla_rec) <= 1:
                valda_rader = alla_rader
            else:
                raise FlodenWebbFel(
                    f"{namn} innehåller flera receptorer ({', '.join(alla_rec)}); "
                    "ange parametern 'receptor' eller en timserie med en enda receptor (eller 'maxcell').",
                    status_kod=400,
                )
        elif receptor is not None and receptor != "maxcell":
            raise FlodenWebbFel(
                f"{namn}: parametern receptor='{receptor}' angavs, men timserien saknar kolumnen 'receptor'.",
                status_kod=400,
            )
        else:
            valda_rader = alla_rader

        antal_giltiga = 0
        for rad_nr, rad in valda_rader:
            svag = (
                _tolka_luft_bool(rad[svag_kol] if svag_kol < len(rad) else "", "svag_vind", namn, rad_nr)
                if svag_kol is not None
                else False
            )
            ogilt = (
                _tolka_luft_bool(rad[ogilt_kol] if ogilt_kol < len(rad) else "", "ogiltig", namn, rad_nr)
                if ogilt_kol is not None
                else False
            )
            if ogilt or svag:
                continue
            if halt_kol >= len(rad):
                raise FlodenWebbFel(f"{namn} rad {rad_nr}: haltvärde saknas.", status_kod=400)
            halt_text = rad[halt_kol].strip()
            try:
                halt = float(halt_text)
            except ValueError as exc:
                raise FlodenWebbFel(f"{namn} rad {rad_nr}: '{halt_text}' är inte ett giltigt tal.", status_kod=400) from exc
            if not math.isfinite(halt) or halt < 0.0:
                raise FlodenWebbFel(
                    f"{namn} rad {rad_nr}: haltbidraget måste vara ett ändligt tal >= 0 (fick {halt_text!r}).",
                    status_kod=400,
                )
            antal_giltiga += 1
        if antal_giltiga < 24:
            raise FlodenWebbFel(
                f"{namn} måste innehålla minst 24 giltiga timvärden (1 helt dygn, utöver svag_vind/ogiltig), fick {antal_giltiga}.",
                status_kod=400,
            )
        buf = io.StringIO()
        skrivare = csv.writer(buf, lineterminator="\n")
        skrivare.writerow(norm_rubrik)
        for _, rad in valda_rader:
            skrivare.writerow(rad)
        return buf.getvalue()

    enkel_halt_kol = next((kol_per_namn[k] for k in _LUFT_HALT_KOLUMNER if k in kol_per_namn), None)
    if enkel_halt_kol is None:
        raise FlodenWebbFel(
            f"{namn} saknar haltkolumn (förväntade lokal_ug_m3, halt_ug_m3 eller halt_bidrag_ug_m3).",
            status_kod=400,
        )
    if receptor is not None:
        raise FlodenWebbFel(
            f"{namn}: parametern receptor='{receptor}' stöds inte för enkel timserie utan kolumnen 'halt_bidrag_ug_m3'.",
            status_kod=400,
        )
    rec_kol_enkel = kol_per_namn.get("receptor")
    tid_kol = next((kol_per_namn[k] for k in _LUFT_TID_KOLUMNER if k in kol_per_namn), None)
    ut_rader = ["tid,lokal_ug_m3"]
    antal = 0
    enkla_receptorer: set[str] = set()
    for rad_nr, rad in enumerate(lasare, start=2):
        if not rad or all(not cell.strip() for cell in rad):
            continue
        if rec_kol_enkel is not None:
            enkla_receptorer.add(rad[rec_kol_enkel].strip() if rec_kol_enkel < len(rad) else "")
        if enkel_halt_kol >= len(rad):
            raise FlodenWebbFel(f"{namn} rad {rad_nr}: haltvärde saknas.", status_kod=400)
        halt_text = rad[enkel_halt_kol].strip()
        try:
            halt = float(halt_text)
        except ValueError as exc:
            raise FlodenWebbFel(f"{namn} rad {rad_nr}: '{halt_text}' är inte ett giltigt tal.", status_kod=400) from exc
        if not math.isfinite(halt) or halt < 0.0:
            raise FlodenWebbFel(
                f"{namn} rad {rad_nr}: haltbidraget måste vara ett ändligt tal >= 0 (fick {halt_text!r}).",
                status_kod=400,
            )
        tid_text = (
            rad[tid_kol].strip().replace(",", " ").replace("\n", " ").replace("\r", " ")
            if tid_kol is not None and tid_kol < len(rad) and rad[tid_kol].strip()
            else str(antal)
        )
        ut_rader.append(f"{tid_text},{halt_text}")
        antal += 1
    if len(enkla_receptorer) > 1:
        raise FlodenWebbFel(
            f"{namn} innehåller flera receptorer ({', '.join(sorted(enkla_receptorer))}); skicka en timserie per receptor.",
            status_kod=400,
        )
    if antal < 24:
        raise FlodenWebbFel(
            f"{namn} måste innehålla minst 24 timvärden (1 helt dygn), fick {antal}.",
            status_kod=400,
        )
    return "\n".join(ut_rader) + "\n"


def _tolka_luft_indata(raw: Any) -> dict[str, Any]:
    """Validerar det valfria `luft`-objektet i `POST /api/projekt/<id>/rapporter` (Uppdrag 4)."""
    if not isinstance(raw, dict):
        raise FlodenWebbFel("Fältet 'luft' måste vara ett JSON-objekt.", status_kod=400)
    okanda = set(raw) - _LUFT_FALT
    if okanda:
        raise FlodenWebbFel(f"Okända fält i 'luft': {', '.join(sorted(okanda))}.", status_kod=400)
    if "bakgrund_ug_m3" not in raw or raw["bakgrund_ug_m3"] is None:
        raise FlodenWebbFel(
            "luft.bakgrund_ug_m3 måste anges som ett ändligt tal >= 0 (µg/m³); Floden hittar aldrig på en bakgrundshalt.",
            status_kod=400,
        )
    bakgrund = _krav_tal(raw["bakgrund_ug_m3"], "luft.bakgrund_ug_m3", minst=0.0)
    raw_receptor = raw.get("receptor")
    receptor: str | None = None
    if raw_receptor is not None:
        if not isinstance(raw_receptor, str) or not raw_receptor.strip():
            raise FlodenWebbFel("luft.receptor måste vara en icke-tom text.", status_kod=400)
        receptor = raw_receptor.strip()
    fore_csv = _validera_luft_csv(raw.get("serie_fore_csv"), "luft.serie_fore_csv", receptor=receptor)
    raw_efter = raw.get("serie_efter_csv")
    if raw_efter is None or (isinstance(raw_efter, str) and not raw_efter.strip()):
        efter_csv: str | None = None
    else:
        efter_csv = _validera_luft_csv(raw_efter, "luft.serie_efter_csv", receptor=receptor)

    osak_rel = (
        _krav_tal(raw["osakerhet_halt_rel"], "luft.osakerhet_halt_rel", minst=0.0, under=1.0)
        if raw.get("osakerhet_halt_rel") is not None
        else None
    )
    osak_bg = (
        _krav_tal(raw["osakerhet_bakgrund_ug_m3"], "luft.osakerhet_bakgrund_ug_m3", minst=0.0)
        if raw.get("osakerhet_bakgrund_ug_m3") is not None
        else None
    )
    parametrar: dict[str, Any] = {"bakgrund_ug_m3": bakgrund}
    if receptor is not None:
        parametrar["receptor"] = receptor
    if raw.get("emissionsfaktor_intervall") is not None:
        parametrar["emissionsfaktor_intervall"] = _tolka_intervall(
            raw["emissionsfaktor_intervall"], "luft.emissionsfaktor_intervall", strikt_positiv=False
        )
    elif osak_rel is not None:
        parametrar["emissionsfaktor_intervall"] = [round(1.0 - osak_rel, 6), round(1.0 + osak_rel, 6)]
    if raw.get("depositionsfaktor_intervall") is not None:
        parametrar["depositionsfaktor_intervall"] = _tolka_intervall(
            raw["depositionsfaktor_intervall"], "luft.depositionsfaktor_intervall", strikt_positiv=True
        )
    elif osak_rel is not None:
        parametrar["depositionsfaktor_intervall"] = [1.0, 1.0]
    if raw.get("grans_dygn_ug_m3") is not None:
        parametrar["grans_dygn_ug_m3"] = _krav_tal(raw["grans_dygn_ug_m3"], "luft.grans_dygn_ug_m3", over=0.0)
    if raw.get("max_dygn_ar") is not None:
        v_max = _krav_tal(raw["max_dygn_ar"], "luft.max_dygn_ar", minst=0.0)
        if v_max != int(v_max):
            raise FlodenWebbFel("luft.max_dygn_ar måste vara ett heltal >= 0.", status_kod=400)
        parametrar["max_dygn_ar"] = int(v_max)
    return {
        "serie_fore_csv": fore_csv,
        "serie_efter_csv": efter_csv,
        "parametrar": parametrar,
        "osakerhet_bakgrund_ug_m3": osak_bg,
    }


_INSTALLNINGAR_WEBB_FALT: Final[frozenset[str]] = frozenset({"skyfall_troskel_m"})


def _tolka_skyfall_troskel(
    d: Mapping[str, Any], amne: str, valda_amnen: tuple[str, ...] = ()
) -> float | None:
    """Validerar valfri `skyfall_troskel_m` (toppnivå eller i `installningar`) för riskkarta."""
    raw_top = d.get("skyfall_troskel_m")
    raw_inst = d.get("installningar")
    raw_inre: Any = None
    if raw_inst is not None:
        if not isinstance(raw_inst, dict):
            raise FlodenWebbFel("Fältet 'installningar' måste vara ett JSON-objekt.", status_kod=400)
        okanda_i = set(raw_inst) - _INSTALLNINGAR_WEBB_FALT
        if okanda_i:
            raise FlodenWebbFel(
                f"Okända fält i 'installningar': {', '.join(sorted(okanda_i))}.",
                status_kod=400,
            )
        raw_inre = raw_inst.get("skyfall_troskel_m")

    def _val(v: Any, namn: str) -> float:
        tal = _krav_tal(v, namn, minst=VATTEN_TROSKEL_MIN_M)
        if tal > VATTEN_TROSKEL_MAX_M:
            raise FlodenWebbFel(
                f"{namn} måste ligga mellan {VATTEN_TROSKEL_MIN_M:g} och {VATTEN_TROSKEL_MAX_M:g} m (fick {tal:g}).",
                status_kod=400,
            )
        return round(tal, 3)

    v_top = _val(raw_top, "skyfall_troskel_m") if raw_top is not None else None
    v_inre = _val(raw_inre, "installningar.skyfall_troskel_m") if raw_inre is not None else None
    if v_top is not None and v_inre is not None and abs(v_top - v_inre) > 1e-9:
        raise FlodenWebbFel(
            "Ange 'skyfall_troskel_m' antingen på toppnivå eller i 'installningar', inte olika värden i båda.",
            status_kod=400,
        )
    vald = v_top if v_top is not None else v_inre
    tillaten = amne == "skyfall" or (
        amne == "samlad" and (not valda_amnen or "skyfall" in valda_amnen)
    )
    if vald is not None and not tillaten:
        raise FlodenWebbFel(
            "Fältet 'skyfall_troskel_m' får bara anges när ämnet är 'skyfall' eller 'samlad' med skyfall.",
            status_kod=400,
        )
    return vald


def _skriv_atomiskt(fil: Path, text: str) -> None:
    fil.parent.mkdir(parents=True, exist_ok=True)
    tmp = fil.parent / f".{fil.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, fil)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _tolka_bestallning_str_lista(varde: Any, faltnamn: str) -> list[str]:
    if (
        isinstance(varde, str | bytes | Mapping)
        or not isinstance(varde, Sequence)
        or not all(isinstance(x, str) for x in varde)
    ):
        raise FlodenWebbFel(
            f"bestallning.{faltnamn} ska vara en lista med textsträngar.",
            status_kod=400,
        )
    return list(varde)


class RapportJobbTjanst:
    def __init__(self, app: FlodenApiApp) -> None:
        self.app = app
        self.mapp = app.rapportmapp / "jobb"
        self._lock = threading.RLock()
        self._aktiva: set[str] = set()
        self._stangd = False
        # En arbetare i taget. Döms ett jobb medan dess tråd hänger kvar ersätts arbetaren av en ny tråd; den
        # gamla får inte skriva i jobbet eller rapporten (`_satt`, `_spara_vaktat`) och slutar efter steget.
        self._ko: queue.Queue[str | None] = queue.Queue()
        self._arbetare: threading.Thread | None = None
        self._antal_arbetare = 0
        self._kor_i: dict[str, threading.Thread] = {}
        self._trad = threading.local()
        self._rt: RapportTjanst | None = None
        # Vem som bad om AI-skrivet resonemang, per jobb. Bara i minnet: kontot skrivs inte i
        # jobbfilen, och nyckeln läses först när steget körs.
        self._ai_konto: dict[str, str | None] = {}
        self._ai_dygn: dict[tuple[str, str], int] = {}  # (dygn UTC, konto) -> token använda
        self.ai_skicka: Any = None
        """Utbytbar sändare för anropet till språkmodellen (tester); None = riktigt nätanrop."""
        self.steg_max_s: dict[str, float] = dict(STEG_MAX_S)
        """Tidsgräns per steg (s); utbytbar i tester."""
        self._agarlas: dict[str, int] = {}
        self._frist: dict[str, tuple[str, float, float]] = {}  # jobb -> (steg, monotonisk frist, gräns s)
        self._vakter: dict[str, threading.Timer] = {}
        self._svep_vid_start()

    # ------------------------------------------------------------------ ägande och tidsgränser (3.6)

    def _lasfil(self, jobb_id: str) -> Path:
        return self.mapp / f"{jobb_id}.las"

    def _ta_agarlas(self, jobb_id: str) -> None:
        """Den här processen äger jobbet tills slutstatus är skriven (samma mönster som körningarna, 1.1)."""
        if fcntl is None:
            return
        self.mapp.mkdir(parents=True, exist_ok=True)
        fd = os.open(self._lasfil(jobb_id), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            _logg.warning("rapportjobb ägarlås gick inte att ta jobb=%s (%s)", jobb_id, type(exc).__name__)
            return
        self._agarlas[jobb_id] = fd

    def _slapp_agarlas(self, jobb_id: str) -> None:
        with self._lock:
            fd = self._agarlas.pop(jobb_id, None)
        if fd is not None:
            os.close(fd)

    def _har_agare(self, jobb_id: str) -> bool:
        if jobb_id in self._aktiva:
            return True
        return _agare_lever(self._lasfil(jobb_id))

    def _alla_jobb(self) -> list[dict[str, Any]]:
        if not self.mapp.is_dir():
            return []
        ut: list[dict[str, Any]] = []
        for fil in sorted(self.mapp.glob("j-*.json")):
            if _JOBB_RE.match(fil.stem):
                p = _las_jobbfil(fil)
                if p is not None:
                    ut.append(p)
        return ut

    def _svep_vid_start(self) -> None:
        """Jobb som stod som köade eller pågående när servern dog blir `fel` direkt vid uppstart."""
        for p in self._alla_jobb():
            if p.get("status") in ("ko", "kor"):
                try:
                    self._avsluta_utan_agare(str(p.get("jobb_id")))
                except Exception:  # noqa: BLE001 - ett trasigt jobb får inte hindra uppstarten
                    _logg.exception("rapportjobb svep vid uppstart jobb=%s", p.get("jobb_id"))

    def _avsluta_utan_agare(self, jobb_id: str) -> None:
        """Ett köat eller pågående jobb som ingen levande process äger blir `fel`. Rapporten märks bara om jobbet
        skrevs av den här versionen (låsfilen finns): äldre rapporter lämnas orörda, men går ändå inte att
        exportera (`ofullstandig_orsak`)."""
        with self._lock:
            p = self._las(jobb_id)
            if p is None or p.get("status") not in ("ko", "kor") or self._har_agare(jobb_id):
                return
            p.update(status="fel", fel=FEL_UTAN_AGARE, slut=_nu())
            self._skriv(p)
            rid = p.get("rapport_id")
            ny_version = self._lasfil(jobb_id).exists()
        _logg.info("rapportjobb utan ägare blev fel jobb=%s", jobb_id)
        if rid and ny_version:
            self._markera_ofullstandig(str(rid), FEL_UTAN_AGARE)

    def _steg_grans_s(self, steg: str) -> float:
        grans = float(self.steg_max_s.get(steg, STEG_MAX_S.get(steg, 1800.0)))
        return grans + (RESONEMANG_MARGINAL_S if steg == "resonemang" else 0.0)

    @staticmethod
    def _tidsgrans_text(steg: str, grans_s: float) -> str:
        if steg == "ko":
            return (
                f"Jobbet väntade i kö längre än tidsgränsen ({grans_s:g} s) och startades aldrig. "
                "Skapa rapporten igen."
            )
        namn = dict((*STEG, STEG_RESONEMANG)).get(steg, steg)
        return (
            f"Steget ”{namn}” blev inte klart inom tidsgränsen ({grans_s:g} s). Jobbet avbröts; "
            "rapporten är ofullständig och kan inte exporteras. Skapa rapporten igen."
        )

    def _satt_frist(self, jobb_id: str, steg: str) -> None:
        grans = self._steg_grans_s(steg)
        vakt = threading.Timer(grans, self._vakta, (jobb_id, steg))
        vakt.daemon = True
        with self._lock:
            gammal = self._vakter.pop(jobb_id, None)
            self._frist[jobb_id] = (steg, time.monotonic() + grans, grans)
            self._vakter[jobb_id] = vakt
        if gammal is not None:
            gammal.cancel()
        vakt.start()

    def _avsluta_frist(self, jobb_id: str) -> None:
        with self._lock:
            self._frist.pop(jobb_id, None)
            vakt = self._vakter.pop(jobb_id, None)
        if vakt is not None:
            vakt.cancel()

    def _overskriden(self, jobb_id: str, steg: str | None = None) -> tuple[str, float] | None:
        with self._lock:
            f = self._frist.get(jobb_id)
        if f is None or (steg is not None and f[0] != steg) or time.monotonic() < f[1]:
            return None
        return f[0], f[2]

    def _vakta(self, jobb_id: str, steg: str | None = None) -> None:
        """Vakten (timer) och statusfrågan: ett steg som har passerat sin tidsgräns gör jobbet `fel` direkt,
        också om tråden fortfarande hänger i steget. Tråden slutar vid nästa steg (`_JobbAvbrutet`)."""
        over = self._overskriden(jobb_id, steg)
        if over is not None:
            _logg.warning("rapportjobb tidsgräns jobb=%s steg=%s grans_s=%g", jobb_id, over[0], over[1])
            self._avsluta_med_fel(jobb_id, self._tidsgrans_text(*over))

    def _i_tid(self, jobb_id: str) -> None:
        """Anropas av jobbets tråd mellan stegen."""
        over = self._overskriden(jobb_id)
        if over is not None:
            raise _Tidsgrans(*over)

    def _byt_steg(self, jobb_id: str, steg: str, **andringar: Any) -> None:
        self._i_tid(jobb_id)
        self._satt(jobb_id, steg=steg, **andringar)
        self._satt_frist(jobb_id, steg)

    def _avsluta_med_fel(self, jobb_id: str, text: str) -> None:
        """Jobbet blir `fel` med beskedet (om det inte redan har en slutstatus), och rapporten, om den hann
        skapas, märks som ofullständig. Allt under låset som jobbtrådens skrivningar också tar: efter domen
        skriver tråden varken i jobbet eller i rapporten. Döms jobbet av någon annan än tråden som kör det
        (vakten, en statusfråga) ersätts arbetaren, så att kön inte står still bakom en hängande tråd."""
        with self._lock:
            p = self._las(jobb_id)
            if p is None or p.get("status") not in ("ko", "kor"):
                return
            p.update(status="fel", fel=text, slut=_nu())
            self._skriv(p)
            rid = p.get("rapport_id")
            if rid:
                self._markera_ofullstandig(str(rid), text)
            trad = self._kor_i.get(jobb_id)
            if (
                trad is not None
                and trad is self._arbetare
                and trad is not threading.current_thread()
                and not self._stangd
            ):
                _logg.warning("rapportjobb arbetaren ersätts, tråden hänger i jobb=%s", jobb_id)
                self._ny_arbetare()

    def _markera_ofullstandig(self, rapport_id: str, text: str) -> None:
        """Märker rapporten: en underkänd kontrollpunkt `rapportjobb` först i kontrollen (syns i listan och i
        förhandsvisningen) och händelsen `jobb_avbrutet`. Befintliga fält i K33; inget tas bort."""
        from rapport.skissrapport import RapportArkiv, RapportFel

        try:
            arkiv = self._rt.arkiv if self._rt is not None else RapportArkiv(self.app.rapportmapp)
            r = arkiv.las(rapport_id)
            if any(h.get("handelse") == HANDELSE_AVBRUTET for h in r.handelser):
                return
            punkt = {
                "id": "rapportjobb",
                "rubrik": "Rapportjobbet blev inte klart",
                "godkand": False,
                "granskat": 1,
                "fel": [text],
            }
            gammal = r.kontroll if isinstance(r.kontroll, dict) else {}
            kontroll = {
                **gammal,
                "godkand": False,
                "tid": _nu(),
                "punkter": [punkt, *[q for q in gammal.get("punkter", []) if q.get("id") != "rapportjobb"]],
            }
            handelse = {"tid": _nu(), "handelse": HANDELSE_AVBRUTET, "av": "webb", "modell": None, "detalj": text}
            fri_fore = getattr(self._trad, "fri", False)
            self._trad.fri = True  # märkningen går förbi vakten i `_spara_vaktat`
            try:
                arkiv.spara(r.med(kontroll=kontroll, handelser=(*r.handelser, handelse)))
            finally:
                self._trad.fri = fri_fore
        except (RapportFel, OSError, ValueError, TypeError, AttributeError):
            _logg.exception("rapportjobb kunde inte märka rapport=%s som ofullständig", rapport_id)

    # ------------------------------------------------------------------ gränser (3.6, R6)

    def _rapport_tak(self, p: Mapping[str, Any]) -> int:
        """Taket per rapport för AI-steget, som i `rapport.aiklient.kor_ai_resonemang`."""
        from rapport.aiklient import MILJO_MAX_TOKEN, installning
        from rapport.resonemang import STANDARD_MAX_TOKEN

        tak = int(installning()["max_token"])
        if p.get("amne") == "samlad" and tak == STANDARD_MAX_TOKEN and not os.environ.get(MILJO_MAX_TOKEN, "").strip():
            tak = STANDARD_MAX_TOKEN * 3
        return tak

    def _ai_anvant_i_dag(self, projekt: str, utom: str) -> int:
        """Token som AI-steget har använt i projektet i dag (UTC), ur jobbfilerna; överlever en omstart. Ett AI-steg
        som inte blev klart (servern dog, tidsgränsen, oväntat fel) räknas som rapportens hela tak: ingen vet hur
        mycket det kostade."""
        idag = datetime.now(UTC).strftime("%Y-%m-%d")
        summa = 0
        for p in self._alla_jobb():
            if p.get("projekt") != projekt or p.get("jobb_id") == utom or not str(p.get("skapad", "")).startswith(idag):
                continue
            ai = p.get("ai")
            if not isinstance(ai, dict) or not ai.get("begard"):
                continue
            tok = ai.get("tokens")
            if isinstance(tok, dict):
                with contextlib.suppress(TypeError, ValueError):
                    summa += max(0, int(tok.get("in", 0))) + max(0, int(tok.get("ut", 0)))
            elif (ai.get("status") == "vantar" and p.get("steg") == "resonemang") or "oväntat fel" in str(ai.get("orsak") or ""):
                summa += self._rapport_tak(p)
        return summa

    def _grans_besked(self, projekt: str, amne: str, vill_ai: bool) -> str | None:
        """Varför samma rapport inte kan beställas nu, eller None (409 med beskedet)."""
        nu = datetime.now(UTC)
        jobb = [p for p in self._alla_jobb() if p.get("projekt") == projekt and p.get("amne") == amne]
        for p in jobb:
            if p.get("status") in ("ko", "kor") and self._har_agare(str(p.get("jobb_id"))):
                return (
                    f"Ett rapportjobb om {amne} pågår redan i projektet ({p.get('jobb_id')}). Vänta tills det är "
                    "klart innan du beställer samma rapport igen."
                )
        max_timme = _env_heltal(MILJO_MAX_PER_TIMME, STANDARD_MAX_PER_TIMME)
        timme = [a for p in jobb if (a := _alder_s(p, nu)) < 3600.0]
        if len(timme) >= max_timme:
            minuter = max(1, math.ceil((3600.0 - max(timme)) / 60.0))
            return (
                f"Gränsen är nådd: högst {max_timme} rapporter om {amne} per timme i samma projekt. "
                f"Försök igen om {minuter} minuter."
            )
        if vill_ai:
            max_ai = _env_heltal(MILJO_AI_MAX_PER_DYGN, STANDARD_AI_MAX_PER_DYGN)
            dygn = [
                a
                for p in jobb
                if isinstance(p.get("ai"), dict) and p["ai"].get("begard") and (a := _alder_s(p, nu)) < 86400.0
            ]
            if len(dygn) >= max_ai:
                timmar = max(1, math.ceil((86400.0 - max(dygn)) / 3600.0))
                return (
                    f"Gränsen för AI-skriven löptext är nådd: högst {max_ai} rapporter om {amne} med AI-text per "
                    "dygn i samma projekt. Varje försök går på din nyckel hos Anthropic. Skapa rapporten utan "
                    f"AI-text, eller försök igen om {timmar} timmar."
                )
        return None

    # ------------------------------------------------------------------ AI-skrivet resonemang

    def _ai_nyckel(self, konto_id: str | None) -> str | None:
        """Kontots nyckel hos Anthropic, eller None. Utan inloggning (egen dator) ur miljön."""
        from rapport.aiklient import las_anthropic_nyckel

        return las_anthropic_nyckel(self.app.konto, konto_id)

    def ai_mojlighet(self, konto_id: str | None) -> dict[str, Any]:
        """Om den som frågar kan låta en språkmodell skriva löptexten, och annars varför inte."""
        from rapport.aiklient import installning

        inst = installning()
        ut: dict[str, Any] = {
            "tillganglig": False,
            "leverantor": "anthropic",
            "skribent": inst["skribent"],
            "granskare": inst["granskare"],
            "forklaring": None,
        }
        konto = self.app.konto
        if not inst["paslagen"]:
            ut["forklaring"] = "AI-skriven löptext är avstängd på servern."
        elif not konto.aktiv:
            har = bool(os.environ.get(LOKAL_NYCKEL_MILJO, "").strip())
            ut["tillganglig"] = har
            if not har:
                ut["forklaring"] = (
                    f"Sätt miljövariabeln {LOKAL_NYCKEL_MILJO} för att låta en språkmodell skriva "
                    "löptexten."
                )
        elif konto.nycklar is None or not konto.nycklar.paslagen:
            ut["forklaring"] = "Nyckelhanteringen är inte påslagen på servern."
        elif konto_id is None:
            ut["forklaring"] = "Logga in för att använda din egen nyckel."
        else:
            har = konto.nycklar.status(konto_id, "anthropic").get("sparad") is not None
            ut["tillganglig"] = har
            if not har:
                ut["forklaring"] = (
                    "Spara en API-nyckel för Anthropic under Konto för att låta en språkmodell "
                    "skriva löptexten. Anropen går på din nyckel."
                )
        return ut

    def _skriv_resonemang(self, jid: str, rapport_id: str) -> dict[str, Any]:
        """Steget i jobbet. Misslyckas det följer rapporten de fasta formuleringarna; rapporten
        skapas ändå. Svaret (till jobbposten) har aldrig någon nyckel eller text ur modellen."""
        from rapport.aiklient import _skicka_urllib, installning, kor_ai_resonemang
        from rapport.resonemang import ModellFel

        inst = installning()
        p = self._las(jid) or {}
        with self._lock:
            kand = jid in self._ai_konto
            konto_id = self._ai_konto.pop(jid, None)
            dygn = (datetime.now(UTC).strftime("%Y-%m-%d"), konto_id or "")
            self._ai_dygn = {k: n for k, n in self._ai_dygn.items() if k[0] == dygn[0]}
            kvar = int(inst["max_token_dag"]) - self._ai_dygn.get(dygn, 0)
        # Taket per konto ligger i minnet; taket per projekt räknas ur jobbfilerna och gäller efter en omstart.
        kvar = min(kvar, int(inst["max_token_dag"]) - self._ai_anvant_i_dag(str(p.get("projekt")), jid))
        grans_s = float(self.steg_max_s.get("resonemang", STEG_MAX_S["resonemang"]))
        frist = time.monotonic() + grans_s
        bas = self.ai_skicka or _skicka_urllib

        def skicka(url: str, huvuden: Mapping[str, str], kropp: bytes, tidsgrans_s: float) -> tuple[int, bytes]:
            kvar_s = frist - time.monotonic()
            if kvar_s <= 0:
                raise ModellFel(f"tidsgränsen för AI-steget ({grans_s:g} s) nåddes")
            return bas(url, huvuden, kropp, min(float(tidsgrans_s), kvar_s))

        ut = kor_ai_resonemang(
            self.rt,
            rapport_id,
            konto=self.app.konto,
            konto_id=konto_id,
            av="webb",
            skicka=skicka,
            max_token_kvar=kvar,
            har_konto_begaran=kand,
        )
        if "tokens" in ut:
            anvant = int(ut["tokens"]["in"]) + int(ut["tokens"]["ut"])
            with self._lock:
                self._ai_dygn[dygn] = self._ai_dygn.get(dygn, 0) + anvant
            # modell och token loggas per rapport; aldrig nyckel, konto eller text
            _logg.info(
                "rapportjobb resonemang jobb=%s rapport=%s status=%s skribent=%s granskare=%s token_in=%s token_ut=%s",
                jid, rapport_id, ut["status"], ut.get("skribent"), ut.get("granskare"),
                ut["tokens"]["in"], ut["tokens"]["ut"],
            )  # fmt: skip
        elif ut.get("orsak") and "oväntat fel" in str(ut["orsak"]):
            _logg.warning("rapportjobb resonemang ovantat fel jobb=%s", jid)
        return ut

    def stang(self, *, vanta: bool = True) -> None:
        """Stänger arbetaren rent vid serveravstängning (idempotent). Köade jobb startas inte; de står kvar som
        `ko` och blir `fel` vid nästa uppstart."""
        with self._lock:
            if self._stangd:
                return
            self._stangd = True
            trad = self._arbetare
            self._arbetare = None
        with contextlib.suppress(queue.Empty):
            while True:
                self._ko.get_nowait()
        self._ko.put(None)
        if vanta and trad is not None and trad is not threading.current_thread():
            trad.join()

    # ------------------------------------------------------------------ arbetaren (3.6)

    def _ny_arbetare(self) -> None:
        """Startar en ny arbetartråd (anropas under låset). En tidigare arbetare slutar efter sitt jobb."""
        self._antal_arbetare += 1
        trad = threading.Thread(
            target=self._arbeta, name=f"floden-rapport-{self._antal_arbetare}", daemon=True
        )
        self._arbetare = trad
        trad.start()

    def _arbeta(self) -> None:
        jag = threading.current_thread()
        while True:
            with self._lock:
                if self._arbetare is not jag:
                    return
            jobb_id = self._ko.get()
            if jobb_id is None:
                return
            with self._lock:
                if self._arbetare is not jag:  # ersatt medan den väntade: lämna jobbet åt den nya
                    self._ko.put(jobb_id)
                    return
                self._kor_i[jobb_id] = jag
            try:
                self._kor(jobb_id)
            finally:
                with self._lock:
                    self._kor_i.pop(jobb_id, None)

    def _spara_vaktat(self, spara: Any, rapport: Any) -> Path:
        """`RapportArkiv.spara` för jobbtrådarna: under låset, och bara så länge jobbet inte är dömt. Sparas
        rapporten första gången knyts den till jobbet (`rapport_id`) direkt; skapas den efter domen sparas
        den, knyts och märks som ofullständig, och tråden avbryts."""
        jid = getattr(self._trad, "jobb", None)
        if jid is None or getattr(self._trad, "fri", False):
            return spara(rapport)  # type: ignore[no-any-return]
        rid = str(rapport.rapport_id)
        with self._lock:
            p = self._las(jid)
            if p is None:
                return spara(rapport)  # type: ignore[no-any-return]
            if p.get("status") == "fel":
                if not p.get("rapport_id"):
                    spara(rapport)
                    p["rapport_id"] = rid
                    self._skriv(p)
                    self._markera_ofullstandig(rid, str(p.get("fel") or ""))
                raise _JobbAvbrutet(jid)
            fil: Path = spara(rapport)
            if not p.get("rapport_id"):
                p["rapport_id"] = rid
                self._skriv(p)
            return fil

    @property
    def rt(self) -> RapportTjanst:
        """Samma `RapportTjanst` som MCP bygger (egen instans över samma rapportmapp)."""
        with self._lock:
            if self._rt is None:
                from floden_mcp.karna_api import FlodenTjanst
                from floden_mcp.oppenhet import Oppenhet
                from gemensamt.konfig import KonfigFel, las_konfig
                from rapport.skissrapport import RapportTjanst

                rot = self.app.konfig_fil.resolve().parent
                tjanst = FlodenTjanst(self.app, rot=rot)
                konfig: dict[str, Any] | None = None
                if self.app.konfig_fil.is_file():
                    try:
                        konfig = las_konfig(
                            self.app.konfig_fil,
                            self.app.konfig_fil.with_name("config.local.toml"),
                        )
                    except KonfigFel:
                        konfig = None
                tjanst.oppenhet = Oppenhet.for_tjanst(tjanst, konfig=konfig)
                rt = RapportTjanst(
                    tjanst,
                    rapportmapp=self.app.rapportmapp,
                    projekt_oppen=tjanst.projekt_oppen,
                )
                spara = rt.arkiv.spara

                def vaktad(rapport: Any) -> Path:
                    return self._spara_vaktat(spara, rapport)

                rt.arkiv.spara = vaktad  # type: ignore[method-assign]
                self._rt = rt
            return self._rt

    # ------------------------------------------------------------------ vad som går att skapa

    def _korningar_for(self, projekt: str, amne: str) -> list[dict[str, Any]]:
        """Klara körningar i projektet som rapporten kan bygga på, i förvalsordning (`rapport.korningsval`)."""
        from rapport.korningsval import korningar_for

        return korningar_for(self.rt, projekt, amne)

    def mojligheter(self, projekt: str) -> dict[str, Any]:
        """Tillägg i `GET /api/projekt/<id>/rapporter` (K48): ämnena, om rapportmall finns och vilken körning som används."""
        from rapport.samlad import buller_sparr_info
        from rapport.webbflode import AMNESNAMN, saknad_mall

        amnen: list[dict[str, Any]] = []
        for a in AMNEN_ORDNING:
            saknad = saknad_mall(a)
            kor: list[dict[str, Any]] = []
            if saknad is None:
                kor = self._korningar_for(projekt, a)
            if a == "luft" and saknad is None:
                kan_skapas = True
                forklaring: str | None = None if kor else LUFT_INDATA_TEXT
            else:
                forklaring = saknad
                if forklaring is None and not kor:
                    forklaring = (
                        f"Det finns ingen klar beräkning av {AMNESNAMN[a].lower()} (läget idag eller förslag) i projektet. "
                        "Kör en beräkning i steg 2 (Karta & analys) först."
                    )
                kan_skapas = forklaring is None
            amnen.append(
                {
                    "id": a,
                    "namn": AMNESNAMN[a],
                    "kan_skapas": kan_skapas,
                    "forklaring": forklaring,
                    "mall": saknad is None,
                    "forval_korning": kor[0]["korning_id"] if kor else None,
                    "forval_slag": kor[0]["slag"] if kor else None,
                    "korningar": kor,
                }
            )
        from webb.aktuellt_konto import aktuellt_konto_id

        korbara_amnen = [str(a["id"]) for a in amnen if a["korningar"]]
        samlad_mall = saknad_mall("samlad")
        samlad_kan = samlad_mall is None and bool(korbara_amnen)
        samlad_forklaring = samlad_mall
        if samlad_forklaring is None and not korbara_amnen:
            samlad_forklaring = (
                "Det finns ingen klar beräkning att samla i projektet ännu. "
                "Kör minst ett ämne i steg 2 (Karta & analys) först."
            )
        return {
            "amnen": amnen,
            "samlad": {
                "id": "samlad",
                "namn": AMNESNAMN["samlad"],
                "kan_skapas": samlad_kan,
                "forklaring": samlad_forklaring,
                "mall": samlad_mall is None,
                "korbara_amnen": korbara_amnen,
            },
            "korbara_amnen": korbara_amnen,
            "buller_sparrad": buller_sparr_info(),
            "ai": self.ai_mojlighet(aktuellt_konto_id()),
        }

    # ------------------------------------------------------------------ starta

    def _tolka(self, kropp: bytes) -> dict[str, Any]:
        try:
            d = json.loads(kropp.decode("utf-8") or "{}")
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise FlodenWebbFel("Kroppen ska vara JSON.", status_kod=400) from exc
        if not isinstance(d, dict):
            raise FlodenWebbFel("Kroppen ska vara ett JSON-objekt.", status_kod=400)
        okanda = set(d) - {
            "amne",
            "amnen",
            "korning_id",
            "korningar",
            "bestallning",
            "fragor",
            "scenario",
            "luft",
            "skyfall_troskel_m",
            "installningar",
            "ai_resonemang",
        }
        if okanda:
            raise FlodenWebbFel(f"Okända fält: {', '.join(sorted(okanda))}.", status_kod=400)
        return d

    @classmethod
    def _valj_amne_och_lista(cls, d: Mapping[str, Any]) -> tuple[str, tuple[str, ...]]:
        from buller.losare_k21 import RAPPORT_SPARRAD
        from rapport.samlad import AMNESORDNING, ar_buller_amne, buller_avvisningsmeddelande

        raw_amne = d.get("amne")
        raw_amnen = d.get("amnen")
        amne_fran_lista: str | None = None
        valda_amnen: tuple[str, ...] = ()
        if raw_amnen is not None:
            if not isinstance(raw_amnen, list) or not raw_amnen or not all(isinstance(a, str) for a in raw_amnen):
                raise FlodenWebbFel("Fältet 'amnen' ska vara en icke-tom lista med ämnesnamn.", status_kod=400)
            if RAPPORT_SPARRAD and any(ar_buller_amne(a) for a in raw_amnen):
                raise FlodenWebbFel(buller_avvisningsmeddelande(), status_kod=400)
            unika = list(dict.fromkeys(raw_amnen))
            norm = ["dagsljus" if a == "sol" else ("buller" if ar_buller_amne(a) else a) for a in unika]
            norm_unika = list(dict.fromkeys(norm))
            for a in norm_unika:
                if a != "samlad" and a not in AMNEN_ORDNING:
                    raise FlodenWebbFel(
                        f"Okänt delämne '{a}'. Välj bland: {', '.join(AMNEN_ORDNING)}.",
                        status_kod=400,
                    )
            if "samlad" in norm_unika:
                amne_fran_lista = "samlad"
                ov = [a for a in norm_unika if a != "samlad"]
                valda_amnen = tuple(a for a in AMNESORDNING if a in ov)
            elif set(unika) == {"dagsljus", "sol"} or norm_unika == ["dagsljus"]:
                amne_fran_lista = "dagsljus"
                valda_amnen = ("dagsljus",)
            elif len(norm_unika) == 1:
                amne_fran_lista = norm_unika[0]
                valda_amnen = (norm_unika[0],)
            else:
                amne_fran_lista = "samlad"
                valda_amnen = tuple(a for a in AMNESORDNING if a in norm_unika)
        if raw_amne is not None:
            if not isinstance(raw_amne, str):
                raise FlodenWebbFel("Fältet 'amne' ska vara text.", status_kod=400)
            if RAPPORT_SPARRAD and ar_buller_amne(raw_amne):
                raise FlodenWebbFel(buller_avvisningsmeddelande(), status_kod=400)
            if ar_buller_amne(raw_amne):
                raw_amne = "buller"
            if amne_fran_lista is not None and raw_amne != "samlad" and amne_fran_lista != raw_amne:
                raise FlodenWebbFel(
                    f"Fälten 'amne' ({raw_amne}) och 'amnen' ({raw_amne}) stämmer inte överens.",
                    status_kod=400,
                )
            amne = raw_amne
        elif amne_fran_lista is not None:
            amne = amne_fran_lista
        else:
            amne = "skyfall"
        if amne not in RAPPORT_AMNEN:
            raise FlodenWebbFel(f"Okänt ämne. Välj bland: {', '.join(RAPPORT_AMNEN)}.", status_kod=400)
        for a in valda_amnen:
            if a not in AMNEN_ORDNING:
                raise FlodenWebbFel(f"Okänt delämne '{a}'. Välj bland: {', '.join(AMNEN_ORDNING)}.", status_kod=400)
        return amne, valda_amnen

    @classmethod
    def _valj_amne(cls, d: Mapping[str, Any]) -> str:
        return cls._valj_amne_och_lista(d)[0]

    def _luft_bas_och_fragedir(self, projekt: str) -> tuple[Path, Path]:
        kalla = self.app.kartverktyg.kalla(projekt)
        forsta_mall = next(iter(kalla.mallar.values()), None)
        if forsta_mall is None:
            raise FlodenWebbFel(
                f"Projektet '{projekt}' saknar markmodell att koppla luftfrågan till.",
                status_kod=409,
            )
        fragedir = kalla.fragedir or self.app.kartverktyg.fragedir
        return forsta_mall.bas, fragedir

    def _skriv_luft_fraga(
        self,
        projekt: str,
        jobb_id: str,
        luft_data: Mapping[str, Any],
        bas: Path,
        fragedir: Path,
    ) -> tuple[str, str]:
        """Skriver validerade CSV-filer i jobbets arbetsmapp och K20-fråga för `luft.mkn`."""
        arbetsmapp = self.mapp / jobb_id
        arbetsmapp.mkdir(parents=True, exist_ok=True)
        fore_fil = arbetsmapp / "serie_fore.csv"
        _skriv_atomiskt(fore_fil, str(luft_data["serie_fore_csv"]))
        efter_fil: Path | None = None
        if luft_data.get("serie_efter_csv") is not None:
            efter_fil = arbetsmapp / "serie_efter.csv"
            _skriv_atomiskt(efter_fil, str(luft_data["serie_efter_csv"]))

        fragedir.mkdir(parents=True, exist_ok=True)
        fraga_id = f"luft-{jobb_id}"
        fraga_fil = fragedir / f"{fraga_id}.json"
        fil_mapp = fraga_fil.parent.resolve()
        rel_bas = Path(os.path.relpath(bas.resolve(), fil_mapp)).as_posix()
        parametrar = dict(luft_data["parametrar"])
        analyser: list[dict[str, Any]] = [
            {
                "id": "mkn_fore",
                "losare": "luft.mkn",
                "parametrar": parametrar,
                "indata": {"timserie": Path(os.path.relpath(fore_fil.resolve(), fil_mapp)).as_posix()},
            }
        ]
        if efter_fil is not None:
            analyser.append(
                {
                    "id": "mkn_efter",
                    "losare": "luft.mkn",
                    "parametrar": parametrar,
                    "indata": {"timserie": Path(os.path.relpath(efter_fil.resolve(), fil_mapp)).as_posix()},
                }
            )
        bg = float(parametrar["bakgrund_ug_m3"])
        osak_bg = luft_data.get("osakerhet_bakgrund_ug_m3")
        extra_bg = f" (angiven bakgrundsosäkerhet ±{float(osak_bg):g} µg/m³)" if osak_bg is not None else ""
        innehall = {
            "kontrakt": "K20/v1",
            "fraga_id": fraga_id,
            "beskrivning": (
                f"PM10 mot dygnsnormen (MKN) som intervall för projekt '{projekt}' ur extern timserie (CSV) "
                f"och uttryckligt angiven bakgrund {bg:g} µg/m³{extra_bg}."
            ),
            "scenarier": {"bas": {"bas": rel_bas}},
            "analyser": analyser,
        }
        _skriv_atomiskt(fraga_fil, json.dumps(innehall, indent=2, ensure_ascii=False) + "\n")
        ref = next(
            (r for r, f in self.app.fragor._fragefiler().items() if f.resolve() == fraga_fil.resolve()),  # noqa: SLF001
            None,
        )
        if ref is None:
            raise FlodenWebbFel("Den skapade luftfrågan hittades inte i frågemapparna.", status_kod=500)
        return ref, fraga_id

    def starta(self, projekt: str, kropp: bytes) -> dict[str, Any]:
        d = self._tolka(kropp)
        amne, valda_amnen = self._valj_amne_och_lista(d)
        from webb.aktuellt_konto import aktuellt_konto_id

        vill_ai = d.get("ai_resonemang", False)
        if not isinstance(vill_ai, bool):
            raise FlodenWebbFel("ai_resonemang ska vara true eller false.", status_kod=400)
        konto_id = aktuellt_konto_id()
        if vill_ai:
            mojl = self.ai_mojlighet(konto_id)
            if not mojl["tillganglig"]:
                raise FlodenWebbFel(str(mojl["forklaring"]), status_kod=409)
        besked = self._grans_besked(projekt, amne, vill_ai)
        if besked is not None:
            raise FlodenWebbFel(besked, status_kod=409)
        from rapport.bestallning import AMNE_TILL_RAPPORTAMNE, BestallningFel
        from rapport.samlad import AMNESORDNING, korning_amnen
        from rapport.skissrapport import RapportFel
        from rapport.webbflode import saknad_mall

        forklaring = saknad_mall(amne)
        if forklaring is not None:
            raise FlodenWebbFel(forklaring, status_kod=409)
        from rapport.korningsval import UnderlagFel, korningar_for_samlad, valj_korning

        kid = d.get("korning_id")
        if kid is not None and not isinstance(kid, str):
            raise FlodenWebbFel("korning_id ska vara text.", status_kod=400)
        kids_in = d.get("korningar")
        if kids_in is not None:
            if not isinstance(kids_in, list) or not kids_in or not all(isinstance(x, str) and x for x in kids_in):
                raise FlodenWebbFel("korningar ska vara en icke-tom lista med körnings-id som text.", status_kod=400)
            if kid is not None and kids_in != [kid]:
                raise FlodenWebbFel("Ange antingen korning_id eller korningar, inte olika i båda.", status_kod=400)
            if amne != "samlad" and len(kids_in) == 1:
                kid = kids_in[0]
        sc = d.get("scenario")
        if sc is not None and not isinstance(sc, str):
            raise FlodenWebbFel("scenario ska vara förslagets namn (slug) som text.", status_kod=400)

        raw_luft = d.get("luft")
        luft_tillaten = amne == "luft" or (amne == "samlad" and (not valda_amnen or "luft" in valda_amnen))
        if raw_luft is not None and not luft_tillaten:
            raise FlodenWebbFel("Fältet 'luft' får bara anges när ämnet är 'luft' eller 'samlad' med luft.", status_kod=400)
        skyfall_troskel_m = _tolka_skyfall_troskel(d, amne, valda_amnen)
        if amne == "luft" and sc is not None and raw_luft is not None:
            raise FlodenWebbFel(
                "Luftunderlaget med extern timserie (luft.mkn) använder inte kartscenario; ange inget scenario.",
                status_kod=400,
            )

        luft_data: dict[str, Any] | None = None
        luft_bas_dir: tuple[Path, Path] | None = None
        valda_runs: list[dict[str, Any]] = []
        kids: list[str] = []
        funna_samlad_amnen: set[str] = set()
        if amne == "luft" and raw_luft is not None:
            if kid is not None or kids_in is not None:
                raise FlodenWebbFel(
                    "Ange antingen korning_id för en befintlig luftkörning eller fältet 'luft' för ny timserie, inte båda.",
                    status_kod=400,
                )
            luft_data = _tolka_luft_indata(raw_luft)
            luft_bas_dir = self._luft_bas_och_fragedir(projekt)
        elif amne != "samlad":
            if raw_luft is None and kids_in is not None and len(kids_in) > 1:
                for k_id in dict.fromkeys(kids_in):
                    try:
                        valda_runs.append(valj_korning(self.rt, projekt, amne, korning_id=k_id, scenario=sc))
                    except UnderlagFel as exc:
                        raise FlodenWebbFel(str(exc), status_kod=exc.status) from exc
                kids = [str(v["korning_id"]) for v in valda_runs]
            else:
                try:
                    valt = valj_korning(self.rt, projekt, amne, korning_id=kid, scenario=sc)
                except UnderlagFel as exc:
                    if amne == "luft" and exc.status == 409:
                        raise FlodenWebbFel(
                            "Det finns ingen klar luftberäkning (luft.mkn) i projektet. Ange fältet 'luft' med "
                            "serie_fore_csv och bakgrund_ug_m3 (>= 0).",
                            status_kod=400,
                        ) from exc
                    raise FlodenWebbFel(str(exc), status_kod=exc.status) from exc
                valda_runs = [valt]
                kids = [str(valt["korning_id"])]
        else:
            if raw_luft is not None:
                luft_data = _tolka_luft_indata(raw_luft)
                luft_bas_dir = self._luft_bas_och_fragedir(projekt)
                funna_samlad_amnen.add("luft")
            explicit_kids = kids_in if kids_in is not None else ([kid] if kid is not None else None)
            if explicit_kids is not None:
                katalog_k = {
                    str(k["korning_id"]): k
                    for k in self.app.fragor.lista_korningar()["korningar"]
                    if self.app.projekt_for_korning(str(k["korning_id"])) == projekt
                }
                for k_id in dict.fromkeys(explicit_kids):
                    post_k = katalog_k.get(k_id)
                    if post_k is None:
                        raise FlodenWebbFel(
                            f"Körningen '{k_id}' finns inte i projektet '{projekt}'.", status_kod=404
                        )
                    if post_k.get("status") != "klar":
                        raise FlodenWebbFel(
                            f"Körningen '{k_id}' är inte klar (status: {post_k.get('status')}).",
                            status_kod=409,
                        )
                    try:
                        kp = self.rt._korningspost(  # noqa: SLF001
                            k_id,
                            "samlad",
                            projekt=projekt,
                            amnen_filter=valda_amnen or None,
                        )
                    except Exception as exc:  # noqa: BLE001
                        kod = 400 if "ingen körbar analys" in str(exc) else 409
                        raise FlodenWebbFel(
                            f"Körningen '{k_id}' duger inte för rapport ({exc}).",
                            status_kod=kod,
                        ) from exc
                    kp_amnen = korning_amnen(kp)
                    if not kp_amnen:
                        raise FlodenWebbFel(
                            f"Körningen '{k_id}' har ingen körbar analys för den samlade rapporten.",
                            status_kod=400,
                        )
                    valt_for_kid: dict[str, Any] | None = None
                    sista_fel: UnderlagFel | None = None
                    for k_amne in kp_amnen:
                        try:
                            valt = valj_korning(self.rt, projekt, k_amne, korning_id=k_id)
                        except UnderlagFel as exc:
                            sista_fel = exc
                            continue
                        funna_samlad_amnen.add(k_amne)
                        if valt_for_kid is None:
                            valt_for_kid = valt
                    if valt_for_kid is None:
                        assert sista_fel is not None
                        raise FlodenWebbFel(str(sista_fel), status_kod=sista_fel.status) from sista_fel
                    valda_runs.append(valt_for_kid)
                if valda_amnen:
                    saknade = [a for a in valda_amnen if a not in funna_samlad_amnen]
                    if saknade:
                        raise FlodenWebbFel(
                            f"De valda körningarna saknar körbar analys för: {', '.join(saknade)}.",
                            status_kod=400,
                        )
                kids = [str(v["korning_id"]) for v in valda_runs]
            else:
                valda_karta: dict[str, dict[str, Any]]
                if luft_data is not None:
                    andra = tuple(a for a in valda_amnen if a != "luft")
                    if valda_amnen and andra:
                        try:
                            valda_karta = korningar_for_samlad(
                                self.rt, projekt, amnen=andra, scenario=sc
                            )
                        except UnderlagFel as exc:
                            raise FlodenWebbFel(str(exc), status_kod=exc.status) from exc
                    elif not valda_amnen:
                        try:
                            valda_karta = korningar_for_samlad(
                                self.rt, projekt, amnen=None, scenario=sc
                            )
                        except UnderlagFel as exc:
                            if exc.status != 409:
                                raise FlodenWebbFel(str(exc), status_kod=exc.status) from exc
                            valda_karta = {}
                        valda_karta.pop("luft", None)
                    else:
                        valda_karta = {}
                else:
                    try:
                        valda_karta = korningar_for_samlad(
                            self.rt, projekt, amnen=valda_amnen or None, scenario=sc
                        )
                    except UnderlagFel as exc:
                        raise FlodenWebbFel(str(exc), status_kod=exc.status) from exc
                funna_samlad_amnen.update(valda_karta.keys())
                valda_runs = list(valda_karta.values())
                kids = list(dict.fromkeys(str(v["korning_id"]) for v in valda_runs))

        b_ra = d.get("bestallning")
        if b_ra is None:
            b: dict[str, Any] = {}
        elif not isinstance(b_ra, Mapping) or set(b_ra) - _BEST_FALT:
            raise FlodenWebbFel(
                f"bestallning: tillåtna fält är {', '.join(sorted(_BEST_FALT - {'projekt'}))}.", status_kod=400
            )
        else:
            b = dict(b_ra)
        if b.get("projekt", projekt) != projekt:
            raise FlodenWebbFel("bestallning.projekt ska vara projektet i adressen.", status_kod=400)

        b_fragor_ra = b.get("fragor")
        b_fragor = (
            _tolka_bestallning_str_lista(b_fragor_ra, "fragor")
            if b_fragor_ra is not None
            else []
        )
        b_villkor_ra = b.get("villkor")
        b_villkor = (
            _tolka_bestallning_str_lista(b_villkor_ra, "villkor")
            if b_villkor_ra is not None
            else []
        )
        b_amnen_ra = b.get("amnen")
        b_amnen_val = (
            _tolka_bestallning_str_lista(b_amnen_ra, "amnen")
            if b_amnen_ra is not None
            else None
        )
        b_syfte_ra = b.get("syfte")
        if b_syfte_ra is not None and not isinstance(b_syfte_ra, str):
            raise FlodenWebbFel("bestallning.syfte ska vara text.", status_kod=400)
        b_skede_ra = b.get("skede")
        if b_skede_ra is not None and not isinstance(b_skede_ra, str):
            raise FlodenWebbFel("bestallning.skede ska vara text.", status_kod=400)
        b_roll_ra = b.get("mottagare_roll")
        if b_roll_ra is not None and not isinstance(b_roll_ra, str):
            raise FlodenWebbFel("bestallning.mottagare_roll ska vara text.", status_kod=400)
        b_bara_ra = b.get("bara_med_underlag")
        if b_bara_ra is not None and not isinstance(b_bara_ra, bool):
            raise FlodenWebbFel("bestallning.bara_med_underlag ska vara true eller false.", status_kod=400)

        fragor_in = d.get("fragor")
        if fragor_in is not None:
            if (
                not isinstance(fragor_in, list)
                or len(fragor_in) > _MAX_FRAGOR
                or not all(isinstance(f, str) and len(f) <= 20 for f in fragor_in)
            ):
                raise FlodenWebbFel("fragor ska vara en lista med fråge-id ur frågekatalogen (till exempel SK-03).", status_kod=400)
            if b_fragor and b_fragor != fragor_in:
                raise FlodenWebbFel("Ange frågorna antingen i fragor eller i bestallning.fragor, inte olika i båda.", status_kod=400)
            b_fragor = list(fragor_in)

        if amne == "samlad":
            if valda_amnen:
                aktiva_amnen_val = valda_amnen
            else:
                aktiva_amnen_val = tuple(a for a in AMNESORDNING if a in funna_samlad_amnen)
                if not aktiva_amnen_val:
                    raise FlodenWebbFel(
                        "Det finns inga körbara ämnen i de valda körningarna eller projektet för en samlad rapport.",
                        status_kod=400,
                    )
            default_best_amnen: list[str] = []
            for a in aktiva_amnen_val:
                if a == "dagsljus":
                    default_best_amnen.extend(["dagsljus", "sol"])
                else:
                    default_best_amnen.append(a)
        else:
            aktiva_amnen_val = (amne,)
            default_best_amnen = ["dagsljus", "sol"] if amne == "dagsljus" else [amne]

        try:
            best = self.rt.bestallning_skapa(
                syfte=b_syfte_ra or STANDARD_SYFTE,
                amnen=b_amnen_val if b_amnen_val is not None else default_best_amnen,
                projekt=projekt,
                skede=b_skede_ra if b_skede_ra is not None else "skiss",
                mottagare_roll=b_roll_ra if b_roll_ra is not None else "planhandlaggare",
                fragor=b_fragor,
                villkor=b_villkor,
                bara_med_underlag=b_bara_ra if b_bara_ra is not None else (amne == "dagsljus"),
                scenario=b.get("scenario"),
            )
        except (BestallningFel, RapportFel) as exc:
            raise FlodenWebbFel(str(exc), status_kod=400) from exc
        if best.skede != "skiss":
            raise FlodenWebbFel(
                "Rapporten för planunderlag finns inte än (R3). Välj skedet skiss; beräkningarna körs som vanligt.",
                status_kod=409,
            )
        best_domaner = {
            AMNE_TILL_RAPPORTAMNE[a]
            for a in best.amnen
            if a in AMNE_TILL_RAPPORTAMNE
        }
        if amne == "samlad":
            if best_domaner != set(aktiva_amnen_val):
                raise FlodenWebbFel(
                    f"Beställningens ämnen hör till {', '.join(sorted(best_domaner))}, inte {', '.join(aktiva_amnen_val)}.",
                    status_kod=400,
                )
        elif best.rapportamne != amne:
            raise FlodenWebbFel(f"Beställningens ämnen hör till {best.rapportamne}, inte {amne}.", status_kod=400)

        jobb_id = "j-" + os.urandom(6).hex()
        luft_fraga_ref: str | None = None
        luft_kid: str | None = None
        if luft_data is not None and luft_bas_dir is not None:
            luft_fraga_ref, luft_kid = self._skriv_luft_fraga(
                projekt, jobb_id, luft_data, luft_bas_dir[0], luft_bas_dir[1]
            )
            if luft_kid not in kids:
                kids.append(luft_kid)
        if luft_data is not None and not valda_runs:
            underlag = {
                "slag": "egen",
                "scenario": None,
                "fragor": list(best.urval),
                "demo": False,
            }
        else:
            forsta = valda_runs[0]
            underlag = {
                "slag": forsta["slag"],
                "scenario": forsta["scenario"],
                "fragor": list(best.urval),
                "demo": all(v["slag"] == "demo" for v in valda_runs) and luft_data is None,
            }
        post: dict[str, Any] = {
            "jobb_id": jobb_id,
            "projekt": projekt,
            "amne": amne,
            "amnen": list(aktiva_amnen_val),
            "korning_id": kids[0],
            "korningar": kids,
            "underlag": underlag,
            "bestallning_id": best.bestallning_id,
            "status": "ko",
            "steg": None,
            "rapport_id": None,
            "kontroll": None,
            "fel": None,
            "skapad": _nu(),
            "start": None,
            "slut": None,
        }
        if luft_fraga_ref is not None and luft_kid is not None:
            post["luft_fraga_ref"] = luft_fraga_ref
            post["luft_korning_id"] = luft_kid
        if vill_ai:
            post["ai"] = {"begard": True, "status": "vantar", "kapitel": [], "orsak": None}
        if skyfall_troskel_m is not None:
            post["skyfall_troskel_m"] = skyfall_troskel_m
        with self._lock:
            if self._stangd:
                raise FlodenWebbFel("Rapporttjänsten håller på att stängas.", status_kod=503)
            besked = self._grans_besked(projekt, amne, vill_ai)  # igen: två anrop samtidigt
            if besked is not None:
                raise FlodenWebbFel(besked, status_kod=409)
            if vill_ai:
                self._ai_konto[jobb_id] = konto_id
            # Ägarlåset tas innan jobbfilen skrivs: ingen annan process ser jobbet utan att låset hålls.
            self._ta_agarlas(jobb_id)
            self._skriv(post)
            self._aktiva.add(jobb_id)
            self._satt_frist(jobb_id, "ko")
            if self._arbetare is None:
                self._ny_arbetare()
            self._ko.put(jobb_id)
        _logg.info("rapportjobb startat jobb=%s projekt=%s amne=%s", jobb_id, projekt, amne)
        return self._svar(post)

    # ------------------------------------------------------------------ status

    def _fil(self, jobb_id: str) -> Path:
        return self.mapp / f"{jobb_id}.json"

    def _skriv(self, post: Mapping[str, Any]) -> None:
        self.mapp.mkdir(parents=True, exist_ok=True)
        fil = self._fil(str(post["jobb_id"]))
        _skriv_atomiskt(fil, json.dumps(post, ensure_ascii=False, indent=2) + "\n")

    def _las(self, jobb_id: str) -> dict[str, Any] | None:
        if not _JOBB_RE.match(jobb_id):
            return None
        try:
            d = json.loads(self._fil(jobb_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return d if isinstance(d, dict) else None

    def _svar(self, p: Mapping[str, Any]) -> dict[str, Any]:
        steg_id = p.get("steg")
        steg = _steg_for(p)
        nr = next((i + 1 for i, (s, _) in enumerate(steg) if s == steg_id), 0)
        klar = p["status"] == "klar"
        lankar: dict[str, str] | None = None
        k = p.get("kontroll")
        if klar and p.get("rapport_id") and isinstance(k, dict) and k.get("exporterad"):
            bas = f"/api/projekt/{urllib.parse.quote(str(p['projekt']), safe='')}/rapporter/{p['rapport_id']}/fil"
            lankar = {"pdf": f"{bas}/pdf", "word": f"{bas}/word"}
            # den tekniska bilagan är ett eget dokument i utredningsdispositionen
            exp = self.rt.arkiv.rapportmapp(str(p["rapport_id"])) / "export"
            for fmt, andelse in (("pdf", "pdf"), ("word", "docx")):
                if (exp / f"{p['rapport_id']}_bilaga.{andelse}").is_file():
                    lankar[f"{fmt}_bilaga"] = f"{bas}/{fmt}-bilaga"
        text = {
            "ko": "Väntar på sin tur.",
            "fel": "Rapporten kunde inte skapas.",
        }.get(str(p["status"]))
        if text is None:
            text = (
                ("Klar." if not k or k.get("exporterad") else "Rapporten är skapad men kontrollen underkände den.")
                if klar
                else dict(steg).get(str(steg_id), "Startar.")
            )
        ut: dict[str, Any] = {
            "kontrakt": "K48/v1",
            "jobb_id": p["jobb_id"],
            "projekt": p["projekt"],
            "amne": p["amne"],
            "korning_id": p["korning_id"],
            "bestallning_id": p["bestallning_id"],
            "underlag": p.get("underlag"),
            "status": p["status"],
            "steg": steg_id,
            "steg_nr": nr,
            "steg_totalt": len(steg),
            "ai": p.get("ai"),
            "text": text,
            "rapport_id": p.get("rapport_id"),
            "kontroll": k,
            "lankar": lankar,
            "fel": p.get("fel"),
            "status_url": f"/api/projekt/{urllib.parse.quote(str(p['projekt']), safe='')}/rapporter/jobb/{p['jobb_id']}",
        }
        if p.get("skyfall_troskel_m") is not None:
            ut["skyfall_troskel_m"] = float(p["skyfall_troskel_m"])
        if isinstance(p.get("korningar"), list):
            ut["korningar"] = list(p["korningar"])
        if isinstance(p.get("amnen"), list):
            ut["amnen"] = list(p["amnen"])
        return ut

    def status(self, projekt: str, jobb_id: str) -> dict[str, Any]:
        p = self._las(jobb_id)
        if p is None or p.get("projekt") != projekt:
            raise FlodenWebbFel(f"Okänt rapportjobb '{jobb_id}'.", status_kod=404)
        if p["status"] in ("ko", "kor"):
            self._vakta(jobb_id)
            self._avsluta_utan_agare(jobb_id)
            p = self._las(jobb_id) or p
        return self._svar(dict(p))

    # ------------------------------------------------------------------ köra

    def _satt(self, jobb_id: str, **andringar: Any) -> dict[str, Any]:
        with self._lock:
            p = self._las(jobb_id) or {}
            if p.get("status") != "fel" or andringar.get("status") == "fel":
                p.update(andringar)
                self._skriv(p)
                return p
            # Jobbet är dömt: beskedet står kvar. En rapport som skapades under tiden knyts till jobbet och
            # märks som ofullständig.
            if andringar.get("rapport_id") and not p.get("rapport_id"):
                p["rapport_id"] = andringar["rapport_id"]
                self._skriv(p)
                self._markera_ofullstandig(str(andringar["rapport_id"]), str(p.get("fel") or ""))
        raise _JobbAvbrutet(jobb_id)

    def _kor(self, jobb_id: str) -> None:
        from rapport.bestallning import BestallningFel
        from rapport.pastaende import PastaendeFel
        from rapport.skissexport import ExportStoppad
        from rapport.skissrapport import RapportFel

        self._trad.jobb = jobb_id
        try:
            with self._lock:
                p = self._las(jobb_id)
            if p is None or p.get("status") != "ko":
                return  # dömt i kön (tidsgränsen): startas inte
            self._kor_inre(p)
        except _JobbAvbrutet:
            _logg.info("rapportjobb tråden slutade efter tidsgränsen jobb=%s", jobb_id)
        except _Tidsgrans as exc:
            self._avsluta_med_fel(jobb_id, self._tidsgrans_text(exc.steg, exc.grans_s))
            _logg.warning("rapportjobb tidsgräns jobb=%s steg=%s", jobb_id, exc.steg)
        except (RapportFel, PastaendeFel, BestallningFel, FlodenWebbFel, ValueError) as exc:
            self._avsluta_med_fel(jobb_id, str(exc))
            _logg.info("rapportjobb fel jobb=%s typ=%s", jobb_id, type(exc).__name__)
        except ExportStoppad as exc:
            self._avsluta_med_fel(jobb_id, f"Exporten stoppades av kontrollen: {exc}")
        except Exception as exc:  # noqa: BLE001 - felet sparas på jobbet; loggen har bara typen
            self._avsluta_med_fel(jobb_id, f"Oväntat fel ({type(exc).__name__}).")
            _logg.exception("rapportjobb oväntat fel jobb=%s", jobb_id)
        finally:
            self._trad.jobb = None
            self._avsluta_frist(jobb_id)
            # Låset släpps efter att slutstatus är skriven: en annan process som tar det ser den.
            self._slapp_agarlas(jobb_id)
            with self._lock:
                self._aktiva.discard(jobb_id)

    def _kor_inre(self, p: Mapping[str, Any]) -> None:
        from rapport.webbflode import mottagare_for, pastaenden_for

        jid, projekt = str(p["jobb_id"]), str(p["projekt"])
        rt = self.rt
        self._byt_steg(jid, "skapar", status="kor", start=_nu())
        luft_ref = p.get("luft_fraga_ref")
        if isinstance(luft_ref, str) and luft_ref:
            luft_kid = str(p.get("luft_korning_id") or p["korning_id"])
            # Ett bakgrundsjobb väntar på sin tur i stället för att ge upp som ett anrop (2.1).
            self.app.fragor.kor_synkront(luft_ref, luft_kid, projekt_id=projekt, bakgrund=True)
        inst_arg: dict[str, Any] | None = None
        troskel_m = p.get("skyfall_troskel_m")
        if troskel_m is not None:
            from rapport.installningar import NYCKLAR as INST_NYCKLAR
            from rapport.installningar import RapportInstallningar

            if "skyfall_troskel_m" in INST_NYCKLAR or any(
                f.name == "skyfall_troskel_m" for f in dataclass_fields(RapportInstallningar)
            ):
                inst_arg = {"skyfall_troskel_m": float(troskel_m)}
        korningar_lista = [str(k) for k in (p.get("korningar") or [p["korning_id"]])]
        amnen_lista = (
            [str(a) for a in p["amnen"]]
            if isinstance(p.get("amnen"), list) and p["amnen"]
            else None
        )
        r = rt.skapa(
            projekt=projekt,
            amne=str(p["amne"]),
            amnen=amnen_lista,
            korningar=korningar_lista,
            mottagare=mottagare_for(
                projekt == "demokvarteret" and p["amne"] in ("skyfall", "dagsljus", "samlad")
            ),
            ai_stod=False,
            av="webb",
            installningar=inst_arg,
            bestallning=str(p["bestallning_id"]),
        )
        self._byt_steg(jid, "paastaenden", rapport_id=r.rapport_id)
        for kw in pastaenden_for(rt, r):
            rt.lagg_till_pastaende(r.rapport_id, forfattare="referensflode", av="webb", **kw)
        ai = p.get("ai")
        if isinstance(ai, dict) and ai.get("begard"):
            self._byt_steg(jid, "resonemang")
            self._satt(jid, ai=self._skriv_resonemang(jid, r.rapport_id))
        self._byt_steg(jid, "kontrollerar")
        k = rt.kontrollera(r.rapport_id, av="webb")
        antal_fel = sum(len(x.get("fel", [])) for x in k["punkter"])
        kontroll: dict[str, Any] = {"godkand": bool(k["godkand"]), "antal_fel": antal_fel, "exporterad": False}
        if not k["godkand"]:
            kontroll["fel"] = [str(f)[:300] for x in k["punkter"] for f in x.get("fel", [])][:10]
        if k["godkand"]:
            self._byt_steg(jid, "exporterar", kontroll=kontroll)
            rt.exportera(r.rapport_id, "pdf", av="webb")
            rt.exportera(r.rapport_id, "word", av="webb")
            kontroll["exporterad"] = True
        self._i_tid(jid)
        self._satt(jid, status="klar", steg=None, kontroll=kontroll, slut=_nu())
