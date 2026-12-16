"""Webbens tjänst för Flodens utredningsfrågor (K20): lista, planera, köra och läsa resultat.

Allt läser och körs via kärnans API (`karna.utredning.las_fraga`, `karna.korplan.planera` och
`kor_utredning`, `karna.resultatcache.ResultatCache`, `karna.analyslosare`). Webben räknar
ingenting själv: den väljer fråga, visar planen, startar körningen i en bakgrundstråd i samma
process (ingen extern kö) och läser det kärnan skrev i resultatmappen.

Körningar ligger på lokal disk under `korningsmapp/<körnings-id>/`:

    korning.json       status (webbens egen, ingår inte i kärnans K0/K22)
    .agare.las         låsfil: processen som äger en köad/pågående körning håller ett `flock` på den
    resultat/          kärnans utmapp: sammanstallning.json, run.json, <analys>/<scenario>/...
    webb/              PNG-förhandsvisningar och lager.json (cache av det som ritats)

Inloggning och konton finns inte; servern är till för lokal användning.
"""

from __future__ import annotations

import contextlib
import csv
import errno
import hashlib
import importlib
import json
import logging
import math
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import urllib.parse
from collections import defaultdict, deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from rasterio.windows import Window
from shapely import contains_xy
from shapely.geometry import Polygon, box

from gemensamt import avgransning as avgr
from gemensamt.hash import sha256_fil
from karna.analyslosare import LosarFel, hamta_losare
from karna.geometri import GeometriFel, las_byggnader
from karna.korplan import (
    ForhandsgranskningResultat,
    Plan,
    forhandsgranska,
    kor_utredning,
    planera,
)
from karna.resultatcache import CacheFel, ResultatCache
from karna.rutscenario import ScenarioFel, materialisera_scenario
from karna.utredning import FragaFel, KorbarFraga, las_fraga
from webb import analysvektor
from webb.fel import FlodenWebbFel
from webb.felforklaring import forklara_fel
from webb.moduler import losarinfo, visningsnamn
from webb.resultatlager import (
    KONTROLLROLLER,
    MASKADE_ROLLER,
    VATTEN_MASK_LAGEN,
    VATTEN_TROSKEL_MAX_M,
    VATTEN_TROSKEL_MIN_M,
    LagerFel,
    Mosaik,
    Utbredning,
    etikett_och_enhet,
    fara_mosaik,
    farg_for_roll,
    mark_osaker_data_mosaik,
    rita_bild,
    sammanfoga,
    skillnad_mosaik,
    tak_mask,
    takkalla_for_roll,
    teckenforklaring,
    varde_intervall,
)
from webb.subproc_kor import (
    STANDARD_JOBB_MAX_RAM_MB,
    STANDARD_JOBB_MAX_TID_S,
    PausEfterJobb,
    SubprocAvbrutenFel,
    SubprocFel,
    SubprocHanterare,
    SubprocMinneFel,
    SubprocTimeoutFel,
    befintlig_sokvag,
    cgroup_minne_grans_mb,
    inre_tidsgrans_s,
    kor_fraga_i_barnprocess,
    kor_vektor_i_barnprocess,
    las_framsteg,
    paus_efter_nytt_jobb,
    process_rss_mb,
)

try:  # fcntl finns inte på Windows; då gäller bara regeln vid första inläsningen
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

_logg = logging.getLogger(__name__)
AGARLAS = ".agare.las"
_LAST_AV_ANNAN = frozenset({errno.EWOULDBLOCK, errno.EAGAIN})
"""`flock`-fel som betyder att en annan process håller låset; andra fel betyder att låsning
inte stöds och att ägarlåset hoppas över."""
"""Låsfil i körningens mapp. Ägande process håller ett `flock` från att körningen skapas
tills den är klar eller fel; dör processen släpper kärnan låset (åtgärdsplan 1.1, K1)."""
FEL_UTAN_AGARE = (
    "Körningen avbröts när servern stoppades eller startades om: ingen serverprocess kör den "
    "längre. Starta körningen igen."
)
_ID = re.compile(r"^[a-z0-9][a-z0-9_.\-]*$")
_FRAGEFEL = (FragaFel, LosarFel, ScenarioFel, CacheFel)
MAX_TABELLRADER = 200
LAGER_VERSION = 15
STANDARD_MAX_KO = 16
STANDARD_EXEKUTOR = "trad"
STANDARD_MIN_LEDIG_DISK_MB = 500.0
_GILTIGA_EXEKUTORER = frozenset({"trad", "process", "jobbko"})
_JOBBKO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}$")


def las_exekutor_lage(varde: str | None = None) -> str:
    """Läser exekutorläge (`'trad'`, `'process'` eller opt-in `'jobbko'`).

    Prioritet: argument > `FLODEN_EXEKUTOR` > `'trad'`.
    """
    raw = varde if varde is not None else os.environ.get("FLODEN_EXEKUTOR")
    if raw is None or not raw.strip():
        return STANDARD_EXEKUTOR
    lage = raw.strip().lower()
    if lage not in _GILTIGA_EXEKUTORER:
        raise ValueError(
            f"Ogiltigt värde för FLODEN_EXEKUTOR={raw!r}: "
            "förväntade 'trad', 'process' eller 'jobbko'."
        )
    return lage


def _saker_jobbko_id(varde: str | None, *, standard: str = "lokal") -> str:
    """Normaliserar ett anonymt ID för `JobbKo` (0 PII, aldrig e-postadresser)."""
    if not isinstance(varde, str):
        return standard
    ren = varde.strip()
    if not ren or "@" in ren:
        return standard
    ren = re.sub(r"[^A-Za-z0-9_.\-]+", "-", ren).strip("-_.")[:128]
    if not ren or not _JOBBKO_ID_RE.match(ren):
        return standard
    return ren


def _las_positivt_tal_env(
    varde: float | None,
    env_namn: str,
    standard: float,
    *,
    tillat_noll: bool = False,
) -> float:
    if varde is not None:
        if isinstance(varde, bool):
            raise ValueError(f"{env_namn} måste vara ett tal, inte bool.")
        tal = float(varde)
    else:
        raw = os.environ.get(env_namn)
        if raw is None or not raw.strip():
            return float(standard)
        try:
            tal = float(raw.strip())
        except ValueError as exc:
            raise ValueError(f"Ogiltigt värde för {env_namn}={raw!r}: ange ett tal.") from exc
    if not math.isfinite(tal) or (tal < 0.0 if tillat_noll else tal <= 0.0):
        villkor = ">= 0" if tillat_noll else "> 0"
        raise ValueError(
            f"Ogiltigt värde för {env_namn}={tal!r}: måste vara ändligt och {villkor}."
        )
    return tal


def las_jobb_max_ram_mb(varde: float | None = None) -> float:
    """Läser RAM-gräns per K20-barnprocess i MB (`FLODEN_JOBB_MAX_RAM_MB`, standard 2200)."""
    return _las_positivt_tal_env(varde, "FLODEN_JOBB_MAX_RAM_MB", STANDARD_JOBB_MAX_RAM_MB)


def las_jobb_max_tid_s(varde: float | None = None) -> float:
    """Läser tidsgräns per K20-barnprocess i sekunder (`FLODEN_JOBB_MAX_TID_S`, standard 300)."""
    return _las_positivt_tal_env(varde, "FLODEN_JOBB_MAX_TID_S", STANDARD_JOBB_MAX_TID_S)


def las_min_ledig_disk_mb(varde: float | None = None) -> float:
    """Läser minsta lediga diskutrymme i MB (`FLODEN_MIN_LEDIG_DISK_MB`, standard 500)."""
    return _las_positivt_tal_env(
        varde,
        "FLODEN_MIN_LEDIG_DISK_MB",
        STANDARD_MIN_LEDIG_DISK_MB,
        tillat_noll=True,
    )


STANDARD_MAX_VANTANDE_ANROP = 2
"""Högst så många anrop (HTTP och MCP) väntar samtidigt på en plats; fler får 503 med
`Retry-After` direkt. Ett väntande anrop håller en tråd, i ASGI-servern ur asyncio:s standardpool
(`min(32, kärnor + 4)`, 6 trådar på 2 vCPU) som `/api/halsa` och statusanropen delar. Med högst två
väntande blir alltid trådar över åt dem (granskningen av #268)."""
VANTANDE_FULLT_RETRY_AFTER_S = 30
"""`Retry-After` när redan `STANDARD_MAX_VANTANDE_ANROP` anrop väntar."""

_FORE_TUNG = threading.local()


def fore_tung_berakning() -> None:
    """Anropas av analyserna i anropet precis före den tunga delen (inläsningen av underlaget),
    efter att indata är validerade: tar då den plats som `FragaTjanst.plats_efter_validering`
    håller öppen. Ett ogiltigt anrop får därmed sitt fel direkt i stället för att först vänta på
    en plats. Utan öppen plats (andra anropare) gör funktionen ingenting."""
    plats = getattr(_FORE_TUNG, "plats", None)
    if plats is not None:
        plats.ta()


class SenPlats:
    """En plats som tas först när analysen anropar `fore_tung_berakning()` (eller `ta()`), och
    släpps när blocket lämnas."""

    def __init__(self, tjanst: FragaTjanst, vad: str) -> None:
        self._tjanst = tjanst
        self._vad = vad
        self._cm: contextlib.AbstractContextManager[None] | None = None
        self._forra: SenPlats | None = None

    def ta(self) -> None:
        if self._cm is None:
            cm = self._tjanst.tung_plats(self._vad)
            cm.__enter__()
            self._cm = cm

    def __enter__(self) -> SenPlats:
        self._forra = getattr(_FORE_TUNG, "plats", None)
        _FORE_TUNG.plats = self
        return self

    def __exit__(self, *exc: Any) -> None:
        _FORE_TUNG.plats = self._forra
        cm, self._cm = self._cm, None
        if cm is not None:
            cm.__exit__(*exc)


STANDARD_MAX_SAMTIDIGA_BERAKNINGAR = 4
"""Förval för `FLODEN_MAX_SAMTIDIGA_BERAKNINGAR` (samma som i `webb.asgi`)."""
VANTA_MARGINAL_S = 20.0
"""Utöver jobbets tidsgräns: vaktens avslut av en barnprocess och städningen efter jobbet."""
STANDARD_TUNG_PLATS_VANTA_S = 320.0
"""Längsta väntan på en tung plats för ett synkront anrop innan det får 503 med `Retry-After`
(högst jobbets tidsgräns + `VANTA_MARGINAL_S`). Platsen släpps efter varje jobb, så normalfallet,
att ett jobb på upp till 300 s pågår, ryms i ett enda försök, och väntan lämnar 100 s åt analysen
inom webbklientens tidsgräns för ett analysanrop (7 min, `analysvantan.ts`). Gäller alla analyser
i anropet, även GYF och UTCI (Joels beslut 2026-12-05: en kö, "GYF kan få vänta")."""
MIN_JOBB_RAM_MB = 300.0
"""Lägsta gräns per jobb som är värd att köra mot: barnprocessen har ca 260 MB redan efter
importerna (`karna.korplan._BAS_RAM_MB`). Blir den härledda gränsen lägre nekas tunga jobb med en
text om serverns minne i stället för en gräns som ingenting ryms i (granskningen av #268)."""
BAKGRUND_VANTA_FAKTOR = 4.0
"""Bakgrundsjobb (rapportjobbens luftsteg) och nästa jobb i en körning väntar på en plats högst
så många gånger jobbets tidsgräns."""


def las_max_samtidiga_berakningar(varde: int | None = None) -> int:
    """Antal platser för tunga beräkningar: argument > `FLODEN_MAX_SAMTIDIGA_BERAKNINGAR` > 4.

    Samma variabel och regler som HTTP-taket i `webb.asgi` (åtgärdsplan 2.1)."""
    if varde is not None:
        if isinstance(varde, bool) or int(varde) <= 0:
            raise ValueError("max_samtidiga_berakningar måste vara > 0.")
        return int(varde)
    raw = os.environ.get("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR")
    if raw is None or not raw.strip():
        return STANDARD_MAX_SAMTIDIGA_BERAKNINGAR
    try:
        antal = int(raw.strip())
    except ValueError as exc:
        raise ValueError(
            f"Ogiltigt värde i FLODEN_MAX_SAMTIDIGA_BERAKNINGAR={raw!r}: ange ett positivt heltal."
        ) from exc
    if antal <= 0:
        raise ValueError(
            f"Ogiltigt värde i FLODEN_MAX_SAMTIDIGA_BERAKNINGAR={raw!r}: måste vara > 0."
        )
    return antal


MINNESMARGINAL_MB = 256.0
"""Säkerhetsmarginal i containerns minnesbudget (åtgärdsplan 2.2): sidcache, trådstackar och
att huvudprocessen växer under ett jobb."""


def _ram_uttrycklig(varde: float | None) -> bool:
    raw = os.environ.get("FLODEN_JOBB_MAX_RAM_MB")
    return varde is not None or (raw is not None and bool(raw.strip()))


def _platser_uttryckliga(varde: int | None) -> bool:
    raw = os.environ.get("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR")
    return varde is not None or (raw is not None and bool(raw.strip()))


class TungaPlatser:
    """Platser för tunga beräkningar, delade av kön och alla synkrona vägar (åtgärdsplan 2.1).

    Platserna delas ut i tur och ordning (FIFO), så att kön och synkrona anrop inte tränger undan
    varandra. En tråd som redan har en plats får ingen ny (inget dödläge när en tung väg anropar en
    annan)."""

    def __init__(self, antal: int) -> None:
        if antal <= 0:
            raise ValueError("antal platser måste vara > 0.")
        self.antal = int(antal)
        self._cv = threading.Condition()
        self._upptagna = 0
        self._vantande: deque[object] = deque()
        self._lokal = threading.local()

    def har_plats(self) -> bool:
        return int(getattr(self._lokal, "djup", 0)) > 0

    def satt_antal(self, antal: int) -> None:
        with self._cv:
            self.antal = max(1, int(antal))
            self._cv.notify_all()

    def ta(self, vanta_s: float | None) -> bool:
        """Tar en plats; väntar högst `vanta_s` sekunder (`None` = utan gräns)."""
        djup = int(getattr(self._lokal, "djup", 0))
        if djup > 0:
            self._lokal.djup = djup + 1
            return True
        biljett = object()
        slut = None if vanta_s is None else time.monotonic() + max(0.0, vanta_s)
        with self._cv:
            self._vantande.append(biljett)
            try:
                while not (self._vantande[0] is biljett and self._upptagna < self.antal):
                    if slut is None:
                        self._cv.wait()
                        continue
                    kvar = slut - time.monotonic()
                    if kvar <= 0.0:
                        return False
                    self._cv.wait(kvar)
                self._vantande.popleft()
                self._upptagna += 1
            finally:
                if biljett in self._vantande:
                    self._vantande.remove(biljett)
                self._cv.notify_all()
        self._lokal.djup = 1
        return True

    def har_vantande(self) -> bool:
        with self._cv:
            return bool(self._vantande)

    def ta_biljett(self) -> object:
        """Ställer sig sist i kön utan att vänta; `forsok_biljett` tar platsen när det är dags."""
        biljett = object()
        with self._cv:
            self._vantande.append(biljett)
        return biljett

    def forsok_biljett(self, biljett: object) -> bool:
        with self._cv:
            forst = bool(self._vantande) and self._vantande[0] is biljett
            if not (forst and self._upptagna < self.antal):
                return False
            self._vantande.popleft()
            self._upptagna += 1
            self._cv.notify_all()
        self._lokal.djup = 1
        return True

    def plats_i_kon(self, biljett: object) -> int | None:
        with self._cv:
            for i, b in enumerate(self._vantande):
                if b is biljett:
                    return i + 1
        return None

    def avbryt_biljett(self, biljett: object) -> None:
        with self._cv:
            if biljett in self._vantande:
                self._vantande.remove(biljett)
            self._cv.notify_all()

    def slapp(self) -> None:
        djup = int(getattr(self._lokal, "djup", 0))
        if djup <= 0:
            return
        self._lokal.djup = djup - 1
        if djup == 1:
            with self._cv:
                self._upptagna -= 1
                self._cv.notify_all()


class _PlatsPaus:
    """`PausStyrning` för en körnings barnprocess (åtgärdsplan 2.1, ägarens beslut 2026-12-05):
    väntar någon på platsen och ryms barnets vilominne lånas platsen ut mellan två jobb."""

    def __init__(self, tjanst: FragaTjanst, k: Korning, vanta_s: float | None) -> None:
        self._tjanst = tjanst
        self._k = k
        self._vanta_s = vanta_s
        self.flagga = k.mapp / ".paus.flagga"
        self.klartecken = k.mapp / ".paus.klartecken"
        self._biljett: object | None = None
        self._sedan = 0.0

    def onskas(self, rss_mb: float | None) -> bool:
        t = self._tjanst
        return t._nagon_vantar_pa_plats() and t._vilominne_ryms(rss_mb)  # noqa: SLF001

    def slapp(self, rss_mb: float | None) -> None:
        t = self._tjanst
        with t._lock:  # noqa: SLF001
            t._vilande_rss_mb[self._k.korning_id] = float(rss_mb or 0.0)  # noqa: SLF001
        t.platser.slapp()
        self._biljett = t.platser.ta_biljett()
        self._sedan = time.monotonic()
        with t._lock:  # noqa: SLF001
            t._pauser[self._k.korning_id] = self  # noqa: SLF001

    def plats_i_kon(self) -> int | None:
        biljett = self._biljett
        return None if biljett is None else self._tjanst.platser.plats_i_kon(biljett)

    def forsok_ta(self) -> bool:
        t = self._tjanst
        if self._biljett is None:
            return True
        if t.platser.forsok_biljett(self._biljett):
            self._biljett = None
            self._glom_vila()
            return True
        if self._vanta_s is not None and time.monotonic() - self._sedan > self._vanta_s:
            raise FlodenWebbFel(
                f"Körningen {self._k.korning_id} fick ingen plats för nästa jobb inom "
                f"{self._vanta_s:.0f} s; de klara jobben ligger kvar i cachen. Kör igen.",
                status_kod=503,
            )
        return False

    def avbryt(self) -> None:
        if self._biljett is not None:
            self._tjanst.platser.avbryt_biljett(self._biljett)
            self._biljett = None
        self._glom_vila()

    def _glom_vila(self) -> None:
        t = self._tjanst
        with t._lock:  # noqa: SLF001
            t._vilande_rss_mb.pop(self._k.korning_id, None)  # noqa: SLF001
            t._pauser.pop(self._k.korning_id, None)  # noqa: SLF001


class KoFullFel(FlodenWebbFel):
    """Körningskön är full (eller servern stänger ner) — motsvarar HTTP 503 med `Retry-After`."""

    def __init__(self, meddelande: str, *, retry_after_s: int = 5) -> None:
        super().__init__(meddelande, status_kod=503)
        self.retry_after_s = int(retry_after_s)


def skriv_atomiskt_bytes(mal: Path, data: bytes) -> None:
    """Skriver `data` atomiskt till `mal` via unik tempfil i samma katalog + `os.replace`."""
    mal.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_namn = tempfile.mkstemp(prefix=f".{mal.name}.", suffix=".tmp", dir=mal.parent)
    tmp = Path(tmp_namn)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, mal)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def skriv_atomiskt_text(mal: Path, text: str) -> None:
    """Skriver UTF-8-text atomiskt till `mal` via tempfil i samma katalog + `os.replace`."""
    skriv_atomiskt_bytes(mal, text.encode("utf-8"))


def _spara_npy_atomiskt(mal: Path, arr: np.ndarray[Any, Any]) -> None:
    """Skriver en `.npy`-fil atomiskt via unik tempfil i samma katalog + `os.replace`."""
    mal.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_namn = tempfile.mkstemp(prefix=f".{mal.name}.", suffix=".tmp", dir=mal.parent)
    tmp = Path(tmp_namn)
    try:
        with os.fdopen(fd, "wb") as fh:
            np.save(fh, arr)
        os.replace(tmp, mal)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


_SCENARIOTEXT = {"fore": "före", "hojd": "höjd"}


def _scen(scenario_id: str) -> str:
    """Scenario-id som läsbar text (`nytt_hus` blir `nytt hus`)."""
    return _SCENARIOTEXT.get(scenario_id, scenario_id).replace("_", " ")


def _nu() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _plan_nyckel(plan: Plan) -> str:
    nycklar = "\n".join(sorted(j.nyckel for j in plan.jobb))
    return hashlib.sha256(nycklar.encode("utf-8")).hexdigest()


def _kontrollera_id(varde: str, vad: str) -> str:
    if not _ID.match(varde) or ".." in varde:
        raise FlodenWebbFel(f"Ogiltigt {vad}: {varde!r}.", status_kod=400)
    return varde


from sankgraf.avrinningsnat import STANDARD_MIN_YTA_M2  # noqa: E402

VAT_YTA_M = 0.02
"""Vattenyta: celler med större djup än så här (2 cm)."""
_SANKMATT = ("max_djup_m", "medel_djup_m", "vat_yta_m2", "volym_m3")

STANDARD_ARBETARE_BESKED = (
    "Körningen ryms inte på basservern och skickas till beräkningsarbetaren "
    "(kan ta några minuter extra vid uppstart)."
)
_KVALITETS_HINDER_MARKORER = (
    "over_troskel",
    "höjdmodellluckor",
    "höjdluckor",
    "habitatfläckar",
)


def _ar_enbart_resursgrans_hinder(granskning: ForhandsgranskningResultat) -> bool:
    """True endast när samtliga hinder avser basserverns resursgränser (RAM, körtid, celltak)."""
    if granskning.godkand or not granskning.hinder:
        return False
    for hinder in granskning.hinder:
        if any(m in hinder for m in _KVALITETS_HINDER_MARKORER):
            return False
        ar_ram = "topp-RAM" in hinder and "överstiger gränsen" in hinder
        ar_tid = "körtid" in hinder and "överstiger gränsen" in hinder
        ar_sankgraf = "FLODEN_MAX_SANKGRAF_CELLER" in hinder
        ar_dagsljus = "FLODEN_MAX_DAGSLJUS_CELLER" in hinder
        if not (ar_ram or ar_tid or ar_sankgraf or ar_dagsljus):
            return False
    return True


def _klassificera_arbetar_jobbtyp(fraga: KorbarFraga) -> str:
    """Klassificerar frågans analyser till en giltig JobbKo-jobbtyp (`2d`, `lbm` eller `batch`)."""
    if any(a.losare == "luft.skiss_lbm" or a.losare.startswith("luft.") for a in fraga.analyser):
        return "lbm"
    if any(a.losare.startswith("vatten.") for a in fraga.analyser):
        return "2d"
    return "batch"


@dataclass
class Korning:
    """En körning av en fråga. Skrivs till `korning.json` vid varje statusbyte."""

    korning_id: str
    ref: str
    fraga_id: str
    fraga_fil: str
    mapp: Path
    status: str = "ko"  # ko | kor | klar | fel
    skapad: str = field(default_factory=_nu)
    start: str | None = None
    slut: str | None = None
    fel: str | None = None
    jobb_totalt: int = 0
    plan_nyckel: str | None = None
    """sha256 över planens jobbnycklar: samma nyckel betyder att körningen redan är gjord."""
    plan: Plan | None = None
    """Planen hålls i minnet så länge körningen pågår (för framstegsmätning)."""
    projekt_id: str | None = None
    """Projektet körningen hör till (valfritt tillägg i `korning.json`). Saknas det hör körningen
    inte till något projekt, utom demokörningarna som `demo.json` pekar ut."""
    jobbko_id: str | None = None
    """Valfritt jobb-ID i `drift.jobbko.JobbKo` när `FLODEN_EXEKUTOR=jobbko` används (K5)."""
    till_arbetare: bool = False
    """True när körningen köats till extern beräkningsarbetare (Spår C del 2)."""
    arbetare_besked: str | None = None
    """Användarvänligt besked om arbetarkö (Spår C del 2)."""
    fragekopia: Path | None = None
    """Körningens låsta kopia av frågefilen (`<mapp>/fraga.<suffix>`, 1.2/K4); bara i minnet."""

    @property
    def utmapp(self) -> Path:
        return self.mapp / "resultat"

    def som_dict(self) -> dict[str, Any]:
        projekt = {} if self.projekt_id is None else {"projekt_id": self.projekt_id}
        jobbko = {} if self.jobbko_id is None else {"jobbko_id": self.jobbko_id}
        arbetare: dict[str, Any] = {}
        if self.till_arbetare:
            arbetare["till_arbetare"] = True
            if self.arbetare_besked is not None:
                arbetare["arbetare_besked"] = self.arbetare_besked
        return {
            **projekt,
            **jobbko,
            **arbetare,
            "korning_id": self.korning_id,
            "ref": self.ref,
            "fraga_id": self.fraga_id,
            "fraga_fil": self.fraga_fil,
            "status": self.status,
            "skapad": self.skapad,
            "start": self.start,
            "slut": self.slut,
            "fel": self.fel,
            "fel_forklaring": forklara_fel(self.fel),
            "jobb_totalt": self.jobb_totalt,
            "plan_nyckel": self.plan_nyckel,
        }


class FragaTjanst:
    """Lista, planera, köra och läsa resultat för K20-frågor."""

    def __init__(
        self,
        *,
        rot: Path,
        fragemappar: list[Path],
        cachemapp: Path,
        korningsmapp: Path,
        demomapp: Path | None = None,
        projektrot: Path | None = None,
        max_ko: int = STANDARD_MAX_KO,
        exekutor: str | None = None,
        jobb_max_ram_mb: float | None = None,
        jobb_max_tid_s: float | None = None,
        min_ledig_disk_mb: float | None = None,
        jobbko_rot: Path | None = None,
        max_samtidiga_berakningar: int | None = None,
        geomapp: Path | None = None,
        kv_rot: Path | None = None,
        konfig: Mapping[str, Any] | None = None,
        arbetare_lagring: Any = None,
    ) -> None:
        if max_ko < 0:
            raise ValueError("max_ko måste vara >= 0.")
        self.demomapp = demomapp
        self.projektrot = projektrot
        """Rotmapp för kommunprojekt (`floden projekt skapa`): varje `<projekt>/fragor`
        under den räknas som en frågemapp, så att projektens frågor syns utan ändrad konfig."""
        self.rot = rot
        self.fragemappar = fragemappar
        self.cachemapp = cachemapp
        self.korningsmapp = korningsmapp
        self.max_ko = int(max_ko)
        self.exekutor_lage = las_exekutor_lage(exekutor)
        self.jobb_max_ram_mb = las_jobb_max_ram_mb(jobb_max_ram_mb)
        self.jobb_max_tid_s = las_jobb_max_tid_s(jobb_max_tid_s)
        self._env_ram_vid_start = os.environ.get("FLODEN_JOBB_MAX_RAM_MB")
        self._env_tid_vid_start = os.environ.get("FLODEN_JOBB_MAX_TID_S")
        self._ram_vid_start = self.jobb_max_ram_mb
        self._tid_vid_start = self.jobb_max_tid_s
        self.min_ledig_disk_mb = las_min_ledig_disk_mb(min_ledig_disk_mb)
        self.jobbko_rot = jobbko_rot
        self.geomapp = geomapp
        self.kv_rot = kv_rot
        self.konfig: dict[str, Any] | None = dict(konfig) if konfig is not None else None
        self.arbetare_lagring = arbetare_lagring
        self._jobbko_instans: Any = None
        self._cache: ResultatCache | None = None
        self._lock = threading.RLock()
        self._korningslas: dict[str, threading.RLock] = {}
        self._synk_id_anvandare: dict[str, int] = {}
        """Hur många anrop som håller eller väntar på låset `synkron:<id>` (tas bort vid 0)."""
        self._korningar: dict[str, Korning] = {}
        self._ko_ordning: list[str] = []
        self._aktiva_korningar: set[str] = set()
        self._agarlas: dict[str, int | None] = {}
        self._flock_varnad = False
        """Körningar som den här instansen äger (köade eller pågående), med låsfilens fd."""
        self._disk_stampel: dict[str, int] = {}
        """`korning.json`:s mtime (ns) när den senast lästes eller skrevs härifrån."""
        self._stangd = False
        self._ko_snapshot: dict[str, int] = {"koade": 0, "pagaende": 0, "max_ko": self.max_ko}
        self._inlast = False
        self._mapp_stampel = -1
        self._subproc = SubprocHanterare()
        self._exekutor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="floden-kor")
        self._vilande_rss_mb: dict[str, float] = {}
        """Minne hos barnprocesser som vilar mellan jobb medan platsen är utlånad (per körning)."""
        self._pauser: dict[str, _PlatsPaus] = {}
        self._ram_uttrycklig = _ram_uttrycklig(jobb_max_ram_mb)
        self._platser_uttryckliga = _platser_uttryckliga(max_samtidiga_berakningar)
        self._platser_begarda = las_max_samtidiga_berakningar(max_samtidiga_berakningar)
        self.platser = TungaPlatser(self._platser_for_budget())
        """Platser för tunga beräkningar: kön, synkrona körningar och analyser i anropet (2.1),
        så många som containerns minnesbudget räcker till (2.2)."""
        for varning in self.minnesbudget()["varningar"]:
            _logg.warning("Minnesbudget: %s", varning)
        if self.platser.antal < self._platser_begarda:
            _, _, budget = self._budget_mb()
            _logg.info(
                "Minnesbudget: %d tunga platser i stället för begärda %d (budgeten %.0f MB räcker "
                "till %d).",
                self.platser.antal,
                self._platser_begarda,
                budget or 0.0,
                self.platser.antal,
            )
        self._synk_vantande = 0
        self._synk_pagaende = 0
        self._anrop_vantande = 0
        self.max_vantande_anrop = STANDARD_MAX_VANTANDE_ANROP
        """Högst så många anrop väntar samtidigt på en plats (se `STANDARD_MAX_VANTANDE_ANROP`)."""
        self.tung_plats_vanta_s: float | None = None
        """Hur länge ett synkront anrop väntar på en plats innan det får 503 (`None` = det minsta
        av `STANDARD_TUNG_PLATS_VANTA_S` och jobbets tidsgräns + `VANTA_MARGINAL_S`)."""

    KOR_MARGINAL_S = 120.0
    """Marginal utöver jobbgränsen innan en körning som en annan process äger och som står
    som `kor` räknas som fastnad."""

    def _uppdatera_ko_snapshot(self) -> None:
        """Byter ut den oföränderliga kö-ögonblicksbilden (anropas under `self._lock`)."""
        self._ko_snapshot = {
            "koade": len(self._ko_ordning) + self._synk_vantande,
            "pagaende": len(self._aktiva_korningar) + self._synk_pagaende,
            "max_ko": self.max_ko,
        }

    def ko_status(self) -> dict[str, int]:
        """Låsfri ögonblicksbild av körkön för `GET /api/halsa`. Synkrona körningar och analyser
        som räknas i anropet ingår: `pagaende` när de har en plats, `koade` medan de väntar."""
        return dict(self._ko_snapshot)

    @contextlib.contextmanager
    def _som_vantande(self, vad: str, *, bakgrund: bool = False) -> Iterator[None]:
        """Räknar ett anrop som väntar (`koade` i `/api/halsa`). Väntar redan
        `max_vantande_anrop` anrop får det 503 direkt, så att väntande anrop aldrig tar alla
        trådar som hälsa och status behöver (granskningen av #268). Bakgrundsjobb (rapportjobb)
        väntar i egna trådar och räknas inte mot gränsen."""
        with self._lock:
            if self._stangd:
                raise KoFullFel(
                    "Servern håller på att stängas ner och tar inte emot nya beräkningar."
                )
            if not bakgrund and self._anrop_vantande >= self.max_vantande_anrop:
                raise KoFullFel(
                    f"Servern är upptagen: {self._anrop_vantande} anrop väntar redan på en plats "
                    f"för tunga beräkningar, och {vad} ställs inte i kö. Försök igen om "
                    f"{VANTANDE_FULLT_RETRY_AFTER_S} s.",
                    retry_after_s=VANTANDE_FULLT_RETRY_AFTER_S,
                )
            if not bakgrund:
                self._anrop_vantande += 1
            self._synk_vantande += 1
            self._uppdatera_ko_snapshot()
        try:
            yield
        finally:
            with self._lock:
                if not bakgrund:
                    self._anrop_vantande -= 1
                self._synk_vantande -= 1
                self._uppdatera_ko_snapshot()

    def plats_efter_validering(self, vad: str) -> SenPlats:
        """En plats för en analys i anropet som tas först när analysen har validerat sina indata
        och anropar `fore_tung_berakning()` (åtgärdsplan 2.1, granskningen av #268)."""
        return SenPlats(self, vad)

    def _tung_plats_vanta_s(self) -> float:
        if self.tung_plats_vanta_s is not None:
            return self.tung_plats_vanta_s
        return min(
            STANDARD_TUNG_PLATS_VANTA_S, self._effektiv_jobb_max_tid_s() + VANTA_MARGINAL_S
        )

    @contextlib.contextmanager
    def tung_plats(
        self, vad: str, *, bakgrund: bool = False
    ) -> Iterator[None]:
        """En plats för en tung beräkning i anropets tråd (åtgärdsplan 2.1, W5, L8, K8).

        Väntar i tur och ordning med kön och andra synkrona anrop. Får anropet ingen plats inom
        `tung_plats_vanta_s` (förval jobbets tidsgräns + 20 s, högst 320 s) kastas `KoFullFel`
        (HTTP 503 med `Retry-After`); väntar redan `max_vantande_anrop` anrop kastas det direkt.
        `bakgrund`: ett
        bakgrundsjobb, som väntar upp till `BAKGRUND_VANTA_FAKTOR` gånger jobbets tidsgräns och
        inte räknas mot gränsen för väntande anrop. Har tråden redan platsen räknas den inte
        igen."""
        platser = self.platser
        if platser.har_plats():
            yield
            return
        with self._lock:
            if self._stangd:
                raise KoFullFel(
                    "Servern håller på att stängas ner och tar inte emot nya beräkningar."
                )
        if bakgrund:
            vanta_s = BAKGRUND_VANTA_FAKTOR * self._effektiv_jobb_max_tid_s()
        else:
            vanta_s = self._tung_plats_vanta_s()
        fick = platser.ta(0.0)
        if not fick:
            with self._som_vantande(vad, bakgrund=bakgrund):
                fick = platser.ta(vanta_s)
        if not fick:
            raise KoFullFel(
                f"Servern räknar redan så många beräkningar som den har plats för "
                f"({platser.antal} åt gången), och {vad} fick ingen plats inom "
                f"{vanta_s:.0f} s. Försök igen om en stund.",
                retry_after_s=10,
            )
        with self._lock:
            self._synk_pagaende += 1
            self._uppdatera_ko_snapshot()
        try:
            yield
        finally:
            platser.slapp()
            with self._lock:
                self._synk_pagaende -= 1
                self._uppdatera_ko_snapshot()

    def _nagon_vantar_pa_plats(self) -> bool:
        return self.platser.har_plats() and self.platser.har_vantande()

    def _vilominne_ryms(self, rss_mb: float | None) -> bool:
        """Ryms ett pausat barns minne (`rss_mb`) bredvid den som lånar platsen? Utan känd
        containergräns: ja. Med härledd gräns: budgeten minus vilande barn delat på platserna
        ska nå `MIN_JOBB_RAM_MB`. Med uttrycklig gräns: platserna × gränsen ska rymmas."""
        _, _, budget = self._budget_mb()
        if budget is None:
            return True
        kvar = budget - (rss_mb or 0.0)
        if self._ram_kalla() == "harledd":
            return kvar / self.platser.antal >= MIN_JOBB_RAM_MB
        return kvar >= self.platser.antal * self._effektiv_jobb_max_ram_mb(kontrollera=False)

    def _byt_plats_mellan_jobb(self, k: Korning, vanta_s: float | None) -> None:
        """Släpper platsen efter ett jobb och väntar på den igen i tur och ordning, så att anrop
        som väntar kommer in mellan jobben (ägarens beslut 2026-12-05). Minnesgränsen räknas om
        före nästa jobb."""
        if not self.platser.har_plats():
            return
        self.platser.slapp()
        if not self.platser.ta(vanta_s):
            raise FlodenWebbFel(
                f"Körningen {k.korning_id} fick ingen plats för nästa jobb inom "
                f"{vanta_s or 0.0:.0f} s; de klara jobben ligger kvar i cachen. Kör igen.",
                status_kod=503,
            )
        with self._lock:
            stangd = self._stangd
        if stangd:
            raise SubprocAvbrutenFel("Körningen avbröts när servern stoppades.")

    def _las_for_nyckel(self, nyckel: str) -> threading.RLock:
        """Finkornigt lås per nyckel (t.ex. körning eller enskilt vektorlager)."""
        with self._lock:
            las = self._korningslas.get(nyckel)
            if las is None:
                las = threading.RLock()
                self._korningslas[nyckel] = las
            return las

    def _anvand_synk_id_las(self, nyckel: str) -> threading.RLock:
        """Låset per körnings-id för synkrona körningar; räknar användarna (2.1, T6)."""
        with self._lock:
            self._synk_id_anvandare[nyckel] = self._synk_id_anvandare.get(nyckel, 0) + 1
            return self._las_for_nyckel(nyckel)

    def _slapp_synk_id_las(self, nyckel: str) -> None:
        """Tar bort låset när ingen håller eller väntar på det, så att `_korningslas` inte växer
        med ett lås per synkront anrop."""
        with self._lock:
            kvar = self._synk_id_anvandare.get(nyckel, 1) - 1
            if kvar > 0:
                self._synk_id_anvandare[nyckel] = kvar
            else:
                self._synk_id_anvandare.pop(nyckel, None)
                self._korningslas.pop(nyckel, None)

    def _las_for_korning(self, korning_id: str) -> threading.RLock:
        """Per-körningslås så tung PNG/mosaik/byggnads-rendering inte blockerar andra körningar."""
        return self._las_for_nyckel(korning_id)

    def stang(self, *, vanta: bool = True) -> None:
        """Stänger bakgrundsexekutorn och ev. barnprocesser rent (idempotent, inga zombies)."""
        with self._lock:
            if self._stangd:
                return
            self._stangd = True
        # Avbryt pågående barnprocesser FÖRE `shutdown(wait=True)` så arbetstråden inte hänger.
        self._subproc.avbryt_alla()
        self.platser.satt_antal(max(self.platser.antal, 1 << 20))  # ingen väntar på en plats
        self._exekutor.shutdown(wait=vanta, cancel_futures=True)
        with self._lock:
            kvar = list(self._ko_ordning)
            self._ko_ordning.clear()
            for kid in kvar:
                k = self._korningar.get(kid)
                if k is not None and k.status == "ko":
                    k.status = "fel"
                    k.fel = "Körningen avbröts när servern stoppades."
                    k.slut = k.slut or _nu()
                    k.plan = None
                    self._skriv_status(k)
                self._slapp_agarlas(kid)
            self._uppdatera_ko_snapshot()

    def _kontrollera_diskutrymme(self) -> None:
        """Pre-flight diskvakt: avvisar nya körningar med HTTP 507 om ledig disk är för låg."""
        if self.min_ledig_disk_mb <= 0.0:
            return
        sokvag = befintlig_sokvag(self.cachemapp)
        try:
            anvandning = shutil.disk_usage(sokvag)
        except OSError as exc:
            _logg.warning("Kunde inte kontrollera ledigt diskutrymme för %s: %s", sokvag, exc)
            return
        ledig_mb = anvandning.free / (1024.0 * 1024.0)
        if ledig_mb < self.min_ledig_disk_mb:
            raise FlodenWebbFel(
                f"Serverns diskutrymme är för lågt ({ledig_mb:.0f} MB ledigt, "
                f"kräver minst {self.min_ledig_disk_mb:.0f} MB). "
                "Frigör diskutrymme eller rensa gammal cache innan ny beräkning startas.",
                status_kod=507,
            )

    # ------------------------------------------------------------------ hjälpfunktioner

    def cache(self) -> ResultatCache:
        with self._lock:
            if self._cache is None:
                self._cache = ResultatCache(self.cachemapp)
            return self._cache

    def _visa(self, sokvag: Path) -> str:
        try:
            return sokvag.resolve().relative_to(self.rot.resolve()).as_posix()
        except ValueError:
            return str(sokvag)

    _PROJEKT_GRUNDFRAGOR = frozenset({"skyfall", "dagsljus", "ekologi", "luft"})

    def _projekt_slug_for_grundfil(self, fil: Path, stem: str) -> str | None:
        """Returnerar projektets slug för en projektbunden grundfråga (`skyfall`/`dagsljus`/
        `ekologi`/`luft`), så att `fragor_lista` ger `<projekt_slug>-skyfall` i stället för
        anonyma `skyfall-2..skyfall-9`-dubbletter (F21)."""
        if stem not in self._PROJEKT_GRUNDFRAGOR:
            return None
        ren = fil.resolve()
        if self.projektrot is not None:
            ren_rot = self.projektrot.resolve()
            if ren.is_relative_to(ren_rot):
                rel = ren.relative_to(ren_rot)
                if len(rel.parts) == 3 and rel.parts[1] == "fragor":
                    return re.sub(r"[^a-z0-9_\-]+", "-", rel.parts[0].lower()).strip("-") or None
        if ren.parent.name == "fragor" and (ren.parent.parent / "projekt.json").is_file():
            return re.sub(r"[^a-z0-9_\-]+", "-", ren.parent.parent.name.lower()).strip("-") or None
        return None

    def _fragefiler(self) -> dict[str, Path]:
        """ref -> fil. Projektets grundfrågor får projektbunden ref `<projekt>-<namn>` (F21);
        övriga använder filnamnet utan ändelse (med -2, -3 endast vid faktisk krock)."""
        ut: dict[str, Path] = {}
        mappar = list(self.fragemappar)
        if self.projektrot is not None and self.projektrot.is_dir():
            mappar += sorted(p for p in self.projektrot.glob("*/fragor") if p.is_dir())
        sedda: set[Path] = set()
        for mapp in mappar:
            if not mapp.is_dir():
                continue
            for fil in sorted([*mapp.glob("*.toml"), *mapp.glob("*.json")]):
                if fil.resolve() in sedda:
                    continue
                sedda.add(fil.resolve())
                stem = re.sub(r"[^a-z0-9_\-]+", "-", fil.stem.lower()).strip("-") or "fraga"
                proj_slug = self._projekt_slug_for_grundfil(fil, stem)
                bas = f"{proj_slug}-{stem}" if proj_slug else stem
                ref, n = bas, 2
                while ref in ut:
                    ref = f"{bas}-{n}"
                    n += 1
                ut[ref] = fil
        return ut

    def _uppslag_fragefil(self, ref: str) -> Path | None:
        filer = self._fragefiler()
        fil = filer.get(ref)
        if fil is not None:
            return fil
        # Bakåtkompatibel entydig upplösning när det bara finns en enda grundfråga av slaget.
        if ref in self._PROJEKT_GRUNDFRAGOR:
            kandidater = [f for f in filer.values() if f.stem.lower() == ref]
            if len(kandidater) == 1:
                return kandidater[0]
        return None

    def _fil_for(self, ref: str) -> Path:
        _kontrollera_id(ref, "frågereferens")
        fil = self._uppslag_fragefil(ref)
        if fil is None:
            raise FlodenWebbFel(f"Okänd fråga '{ref}'.", status_kod=404)
        return fil

    def fragefil_eller_none(self, ref: str) -> Path | None:
        """Frågefilen för `ref`, eller `None` om frågan inte finns (kastar 400 vid ogiltigt id)."""
        _kontrollera_id(ref, "frågereferens")
        return self._uppslag_fragefil(ref)

    def _projekt_id_i_mapp(self, pmapp: Path, *, kraver_registerid: bool) -> str | None:
        """Projektets id ur `<projektmapp>/projekt.json` (`register_id` när inloggning är aktiv)."""
        try:
            d = json.loads((pmapp / "projekt.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(d, dict) or d.get("kontrakt") != "floden-projekt/v1":
            return None
        rid = d.get("register_id")
        if isinstance(rid, str) and rid.strip():
            return rid.strip()
        if not kraver_registerid:
            pid = d.get("projekt_id")
            if isinstance(pid, str) and pid.strip():
                return pid.strip()
        return None

    def agarprojekt_for_fil(
        self,
        ref: str,
        fil: Path | None = None,
        *,
        kraver_registerid: bool = False,
        demo_fragemapp: Path | None = None,
    ) -> str | None:
        """Ägarprojektet för frågan `ref` (eller `None` för fristående frågor utanför projekt).

        - Frågor under `<projektrot>/<mapp>/...` binds till projektets `register_id` ur
          `projekt.json` (eller `projekt_id` när `kraver_registerid` är falskt).
        - Demofrågor (`demo.json`, `demomapp`, eller `demo_fragemapp`) hör till `demokvarteret`.
        - Övriga frågor utanför projekt ger `None` (endast superadmin när inloggning är på).
        """
        if fil is None:
            fil = self._uppslag_fragefil(ref)
        if fil is not None:
            ren = fil.resolve()
            if self.projektrot is not None:
                ren_rot = self.projektrot.resolve()
                if ren.is_relative_to(ren_rot):
                    rel = ren.relative_to(ren_rot)
                    if len(rel.parts) >= 2:
                        return self._projekt_id_i_mapp(
                            ren_rot / rel.parts[0], kraver_registerid=kraver_registerid
                        )
                    return None
            if self.demomapp is not None and ren.is_relative_to(self.demomapp.resolve()):
                return "demokvarteret"
            if demo_fragemapp is not None and ren.is_relative_to(demo_fragemapp.resolve()):
                return "demokvarteret"
        demo = self.demo()
        delar = demo.get("delar", {}) if demo.get("finns") else {}
        if isinstance(delar, Mapping) and ref in delar:
            return "demokvarteret"
        return None

    @staticmethod
    def _inledande_kommentar(fil: Path) -> str:
        """Frågefilens inledande `#`-kommentar (så står byggkommandot för demodata där)."""
        if fil.suffix.lower() != ".toml":
            return ""
        rader: list[str] = []
        for rad in fil.read_text(encoding="utf-8").splitlines():
            if rad.startswith("#"):
                rader.append(rad[1:].removeprefix(" "))
            elif rad.strip() == "" and rader:
                break
            else:
                break
        return "\n".join(rader)

    def _beskriv(self, ref: str, fil: Path) -> dict[str, Any]:
        post: dict[str, Any] = {
            "ref": ref,
            "fil": self._visa(fil),
            "hjalp": self._inledande_kommentar(fil),
        }
        try:
            fraga = las_fraga(fil)
        except FragaFel as exc:
            return {**post, "fraga_id": ref, "beskrivning": "", "giltig": False, "fel": str(exc)}
        problem: list[str] = []
        analyser: list[dict[str, Any]] = []
        for a in fraga.analyser:
            info: dict[str, Any] | None = None
            try:
                info = losarinfo(hamta_losare(a.losare))
            except LosarFel as exc:
                problem.append(str(exc))
            analyser.append(
                {
                    "id": a.id,
                    "losare": a.losare,
                    "doman": None if info is None else info["doman"],
                    "visningsnamn": visningsnamn(a.losare),
                    "scenarier": list(a.scenarier),
                    "parametrar": dict(a.parametrar),
                    "beror_pa": list(a.beror_pa),
                }
            )
        scenarier: list[dict[str, Any]] = []
        saknas: list[str] = []
        for s in fraga.scenarier.values():
            for p in (s.bas, *s.k9, *s.lappar):
                if not p.exists():
                    saknas.append(self._visa(p))
            scenarier.append(
                {
                    "id": s.id,
                    "bas": self._visa(s.bas),
                    "k9": [self._visa(p) for p in s.k9],
                    "lappar": [self._visa(p) for p in s.lappar],
                }
            )
        return {
            **post,
            "fraga_id": fraga.fraga_id,
            "beskrivning": fraga.beskrivning,
            "giltig": not problem,
            "fel": "; ".join(problem) or None,
            "scenarier": scenarier,
            "analyser": analyser,
            "jamforelser": [
                {
                    "analys": j.analys,
                    "utdata": j.utdata,
                    "fore": j.fore,
                    "efter": j.efter,
                    "troskel": j.troskel,
                }
                for j in fraga.jamforelser
            ],
            "indata_saknas": sorted(set(saknas)),
        }

    def _las(self, ref: str) -> tuple[Path, KorbarFraga]:
        fil = self._fil_for(ref)
        try:
            return fil, las_fraga(fil)
        except FragaFel as exc:
            raise FlodenWebbFel(str(exc), status_kod=422) from exc

    # ------------------------------------------------------------------ frågor och plan

    def demo(self) -> dict[str, Any]:
        """Demons översikt (`demo.json`, skriven av `floden demo`), eller `finns: false`."""
        fil = None if self.demomapp is None else self.demomapp / "demo.json"
        if fil is None or not fil.is_file():
            return {"finns": False}
        try:
            d: dict[str, Any] = json.loads(fil.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"finns": False}
        return {"finns": True, **d}

    def lista_fragor(
        self,
        *,
        filtrera: Callable[[str, Path], bool] | None = None,
    ) -> dict[str, Any]:
        demo_refs = {
            r
            for r, d in self.demo().get("delar", {}).items()
            if isinstance(d, dict) and "jobb" in d
        }
        fragor = [
            {**self._beskriv(ref, fil), "i_demon": ref in demo_refs}
            for ref, fil in self._fragefiler().items()
            if filtrera is None or filtrera(ref, fil)
        ]
        return {
            "fragemappar": [self._visa(m) for m in self.fragemappar],
            "fragor": fragor,
        }

    def hamta_fraga(self, ref: str) -> dict[str, Any]:
        return self._beskriv(ref, self._fil_for(ref))

    def _planera(self, fraga: KorbarFraga) -> Plan:
        try:
            return planera(fraga, self.cache())
        except _FRAGEFEL as exc:
            raise FlodenWebbFel(str(exc), status_kod=422) from exc
        except OSError as exc:
            raise FlodenWebbFel(f"Kunde inte planera frågan: {exc}", status_kod=422) from exc

    def planera_fraga(self, ref: str) -> dict[str, Any]:
        _, fraga = self._las(ref)
        plan = self._planera(fraga)
        return {
            "ref": ref,
            "fraga_id": fraga.fraga_id,
            "plan_nyckel": _plan_nyckel(plan),
            **_beskriv_plan(plan),
        }

    # ------------------------------------------------------------------ minnesbudget (2.2, K3)

    def _budget_mb(self) -> tuple[float | None, float | None, float | None]:
        """(containerns gräns, huvudprocessens RSS, budget för tunga jobb) i MB. Budgeten är
        gränsen minus huvudprocessens minne, `MINNESMARGINAL_MB` och minnet hos barn som vilar
        mellan jobb medan de lånat ut platsen (`_PlatsPaus`); `None` utan känd gräns."""
        grans = cgroup_minne_grans_mb()
        rss = process_rss_mb()
        if grans is None:
            return None, rss, None
        vilande = sum(self._vilande_rss_mb.values())
        return grans, rss, grans - (rss or 0.0) - MINNESMARGINAL_MB - vilande

    def _platser_for_budget(self) -> int:
        """Så många av de begärda platserna som budgeten räcker till, minst en."""
        _, _, budget = self._budget_mb()
        if budget is None:
            return self._platser_begarda
        per_jobb = self.jobb_max_ram_mb if self._ram_uttrycklig else STANDARD_JOBB_MAX_RAM_MB
        return max(1, min(self._platser_begarda, int(budget // per_jobb)))

    def _harledd_jobb_max_ram_mb(self) -> float:
        """Gränsen per jobb utan `FLODEN_JOBB_MAX_RAM_MB`: budgeten nu delad på platserna (kan
        vara under `MIN_JOBB_RAM_MB`, även negativ; `_effektiv_jobb_max_ram_mb` nekar då)."""
        _, _, budget = self._budget_mb()
        if budget is None:
            return STANDARD_JOBB_MAX_RAM_MB
        return round(budget / self.platser.antal, 1)

    def _budget_forklaring(self) -> str:
        """Hur den härledda gränsen per jobb är räknad, för feltexter."""
        grans, rss, budget = self._budget_mb()
        return (
            f"containerns gräns {grans or 0.0:.0f} MB, varav huvudprocessen använder "
            f"{rss or 0.0:.0f} MB av {grans or 0.0:.0f} MB, minus marginalen "
            f"{MINNESMARGINAL_MB:.0f} MB ger "
            f"{budget or 0.0:.0f} MB, delat på {self.platser.antal} plats(er)"
        )

    def _for_lite_minne_text(self) -> str:
        grans, rss, _ = self._budget_mb()
        return (
            f"Serverns minne räcker inte för en tung beräkning just nu: huvudprocessen använder "
            f"{rss or 0.0:.0f} MB av {grans or 0.0:.0f} MB (containerns gräns), och gränsen per "
            f"jobb som härleds ur minnesbudgeten blir {self._harledd_jobb_max_ram_mb():.0f} MB, "
            f"under minsta nivån {MIN_JOBB_RAM_MB:.0f} MB ({self._budget_forklaring()}). "
            "Starta om servern eller ge containern mer minne."
        )

    def _ram_kalla(self) -> str:
        if self.jobb_max_ram_mb != self._ram_vid_start:
            return "satt"
        raw = os.environ.get("FLODEN_JOBB_MAX_RAM_MB")
        if raw != self._env_ram_vid_start:
            return "miljo" if raw is not None and raw.strip() else "harledd"
        return "miljo" if self._ram_uttrycklig else "harledd"

    def _effektiv_jobb_max_ram_mb(self, *, kontrollera: bool = True) -> float:
        """Gränsen per jobb. Med `kontrollera` nekas (HTTP 500 med förklaring) en härledd gräns
        under `MIN_JOBB_RAM_MB`."""
        kalla = self._ram_kalla()
        if kalla == "satt":
            return self.jobb_max_ram_mb
        if os.environ.get("FLODEN_JOBB_MAX_RAM_MB") != self._env_ram_vid_start and kalla == "miljo":
            return las_jobb_max_ram_mb()
        if kalla == "miljo":
            return self.jobb_max_ram_mb
        ram = self._harledd_jobb_max_ram_mb()
        if kontrollera and ram < MIN_JOBB_RAM_MB:
            raise FlodenWebbFel(self._for_lite_minne_text(), status_kod=500)
        return ram

    def minnesbudget(self) -> dict[str, Any]:
        """Minnesbudgeten för `/api/halsa` (åtgärdsplan 2.2): gräns, huvudprocess, budget,
        platser och gräns per jobb, med varningar när uttryckliga värden inte går ihop."""
        grans, rss, budget = self._budget_mb()
        ram = self._effektiv_jobb_max_ram_mb(kontrollera=False)
        kalla = self._ram_kalla()
        platser = self.platser.antal
        varningar: list[str] = []
        if budget is not None and kalla != "harledd":
            if platser < self._platser_begarda and self._platser_uttryckliga:
                varningar.append(
                    f"FLODEN_MAX_SAMTIDIGA_BERAKNINGAR={self._platser_begarda} och "
                    f"FLODEN_JOBB_MAX_RAM_MB={ram:.0f} ryms inte i containerns budget "
                    f"{budget:.0f} MB (gränsen {grans:.0f} MB minus huvudprocessen "
                    f"{rss or 0.0:.0f} MB och marginalen {MINNESMARGINAL_MB:.0f} MB): servern "
                    f"räknar {platser} tung beräkning(ar) åt gången."
                )
            if platser * ram > budget:
                varningar.append(
                    f"FLODEN_JOBB_MAX_RAM_MB={ram:.0f} × {platser} plats(er) är mer än "
                    f"containerns budget {budget:.0f} MB (gränsen {grans:.0f} MB minus "
                    f"huvudprocessen {rss or 0.0:.0f} MB och marginalen "
                    f"{MINNESMARGINAL_MB:.0f} MB): containerns minnesgräns kan döda ett jobb "
                    "(eller servern) innan RSS-vakten hinner. Sänk FLODEN_JOBB_MAX_RAM_MB eller "
                    "ta bort den, så härleds gränsen ur budgeten."
                )
        if kalla == "harledd" and budget is not None and budget > 0.0 and ram < MIN_JOBB_RAM_MB:
            varningar.append(self._for_lite_minne_text())
        if budget is not None and budget <= 0.0:
            varningar.append(
                f"Containerns gräns {grans:.0f} MB räcker inte ens till huvudprocessen "
                f"({rss or 0.0:.0f} MB) och marginalen {MINNESMARGINAL_MB:.0f} MB."
            )
        return {
            "grans_mb": grans,
            "huvudprocess_mb": rss,
            "marginal_mb": MINNESMARGINAL_MB,
            "budget_mb": None if budget is None else round(budget, 1),
            "platser": platser,
            "platser_begarda": self._platser_begarda,
            "jobb_max_ram_mb": round(ram, 1),
            "jobb_max_ram_kalla": kalla,
            "varningar": varningar,
        }

    def _effektiv_jobb_max_tid_s(self) -> float:
        if self.jobb_max_tid_s != self._tid_vid_start:
            return self.jobb_max_tid_s
        if os.environ.get("FLODEN_JOBB_MAX_TID_S") != self._env_tid_vid_start:
            return las_jobb_max_tid_s()
        return self.jobb_max_tid_s

    def _arbetare_konfig(self) -> tuple[bool, str | None, str]:
        from drift.arbetarserver import ArbetarserverFel, las_arbetarserver_konfig

        try:
            k = las_arbetarserver_konfig()
        except ArbetarserverFel as exc:
            return False, str(exc), "liten"
        return k.aktiv, None, k.klass

    def _effektiv_konfig(self, konfig: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if konfig is not None:
            return dict(konfig)
        if self.konfig is not None:
            return dict(self.konfig)
        from gemensamt.konfig import KonfigFel, las_konfig

        huvud = self.rot / "config.toml"
        lokal = self.rot / "config.local.toml"
        if huvud.is_file() or lokal.is_file():
            with contextlib.suppress(KonfigFel):
                return las_konfig(huvud, lokal if lokal.is_file() else None)
        return {}

    def _effektiv_geomapp(self, geomapp: Path | None = None) -> Path | None:
        if geomapp is not None:
            return geomapp
        if self.geomapp is not None:
            return self.geomapp
        kandidat = self.rot / "data" / "geografi"
        return kandidat if kandidat.is_dir() else None

    def _effektiv_kv_rot(self, kv_rot: Path | None = None) -> Path | None:
        return kv_rot if kv_rot is not None else self.kv_rot

    def _kontrollera_arbetare_forutsattningar(
        self,
        fraga: KorbarFraga,
        granskning: ForhandsgranskningResultat,
        *,
        projekt_id: str | None = None,
        kv_rot: Path | None = None,
        geomapp: Path | None = None,
        konfig: Mapping[str, Any] | None = None,
        lagring: Any = None,
    ) -> tuple[Any | None, str | None]:
        """Fail-closed 3-stegskontroll innan tung körning får köas till arbetaren:
        (a) S3 krävs, (b) rekursiv öppenhet via `Oppenhet.bedom`, (c) budget/spärr."""
        from gemensamt.objektlagring import (
            ObjektLagringFel,
            S3Lagring,
            las_lagring_konfig,
            skapa_lagring,
        )
        from webb.api_arbetare import (
            kan_koa_till_arbetare,
            sparr_orsak_indata_for_arbetare,
        )

        eff_konfig = self._effektiv_konfig(konfig)
        try:
            lk = las_lagring_konfig(eff_konfig)
        except ObjektLagringFel as exc:
            return None, f"Körningen kräver giltig S3-lagring för beräkningsarbetaren: {exc}"
        if lk.typ != "s3":
            return (
                None,
                "Körningen ryms inte på basservern och kan inte skickas till beräkningsarbetaren "
                'eftersom S3-lagring inte är aktiverad ([lagring].typ = "s3" krävs, '
                "lokal lagring stöds inte).",
            )
        if not (
            lk.endpoint
            and lk.endpoint.strip()
            and lk.bucket
            and lk.bucket.strip()
            and lk.access_key
            and lk.access_key.strip()
            and lk.secret_key
            and lk.secret_key.strip()
        ):
            return (
                None,
                "Körningen kan inte skickas till beräkningsarbetaren eftersom S3-konfigurationen "
                "saknar endpoint, bucket eller nycklar.",
            )
        kand_lagring = lagring if lagring is not None else self.arbetare_lagring
        if isinstance(kand_lagring, S3Lagring):
            eff_lagring: Any = kand_lagring
        else:
            try:
                eff_lagring = skapa_lagring(lk)
            except ObjektLagringFel as exc:
                return None, f"Kunde inte initiera S3-lagring för beräkningsarbetaren: {exc}"

        fraga_fil = fraga.kalla
        if fraga_fil is None:
            return None, "Frågan saknar källfil och kan inte verifieras för beräkningsarbetaren."

        nyttolast_kontroll: dict[str, Any] = {
            "dataklass": "oppet",
            "fraga_fil": str(fraga_fil.resolve()),
        }
        sparr = sparr_orsak_indata_for_arbetare(
            nyttolast_kontroll,
            rot=self.rot,
            kv_rot=self._effektiv_kv_rot(kv_rot),
            konfig=eff_konfig,
            geomapp=self._effektiv_geomapp(geomapp),
            projektmapp=self.projektrot,
            projekt_id=projekt_id,
            krav_dataklass_falt=True,
        )
        if sparr is not None:
            return (
                None,
                f"Körningen innehåller stängd eller ej verifierad data ({sparr}) och får "
                "aldrig skickas till extern beräkningsarbetare.",
            )

        uppskattad_tid_s = float(granskning.total_uppskattad_tid_s or 0.0)
        ok_budget, budget_fel = kan_koa_till_arbetare(
            self._jobbko(),
            uppskattad_tid_s=uppskattad_tid_s,
        )
        if not ok_budget:
            return (
                None,
                budget_fel or "Månadens arbetarbudget eller spärr hindrar start av arbetare.",
            )

        return eff_lagring, None

    def forhandsgranska_fraga(
        self,
        ref: str,
        *,
        tillat_isolerad_2d_nan: bool = False,
        tillat_arbetare: bool = True,
    ) -> ForhandsgranskningResultat:
        """Deterministisk A9-förhandsgranskning av frågan `ref` mot serverns RAM-/tidsgräns.

        Partiella höjdluckor (`0 < andel < 50 %` NaN i synliga kärnrutor och `> 0` giltiga celler)
        tillåts för samtliga lösare med tydlig varning (`osaker_data`-raster), medan katastrofala
        luckor (`>= 50 %` NaN i kärnruta, 100 % NaN eller blockerande `over_troskel`) stoppas hårt
        tillsammans med RAM-, tids- och ekologi-fläckgränser.
        """
        _ = tillat_isolerad_2d_nan  # behållen signatur för bakåtkompatibilitet med kartverktyget
        _, fraga = self._las(ref)
        plan = self._planera(fraga)
        ram_grans = self._effektiv_jobb_max_ram_mb()
        tid_grans = self._effektiv_jobb_max_tid_s()
        res = forhandsgranska(plan, ram_grans_mb=ram_grans, tid_grans_s=tid_grans)
        if self._ram_kalla() == "harledd" and self._budget_mb()[2] is not None:
            # Gränsen är inte satt av någon: säg varifrån den kommer (granskningen av #268).
            not_ = f" (gränsen är härledd ur serverns minnesbudget: {self._budget_forklaring()})"
            res = replace(
                res, hinder=tuple(h + not_ if "topp-RAM" in h else h for h in res.hinder)
            )
        if tillat_arbetare and not res.godkand:
            aktiv, konfig_fel, _ = self._arbetare_konfig()
            if konfig_fel is not None:
                return replace(res, godkand=False, hinder=(konfig_fel, *res.hinder), atgarder=())
            if aktiv and _ar_enbart_resursgrans_hinder(res):
                _, sparr_fel = self._kontrollera_arbetare_forutsattningar(fraga, res)
                if sparr_fel is not None:
                    return replace(res, godkand=False, hinder=(sparr_fel, *res.hinder), atgarder=())
                return replace(
                    res,
                    godkand=True,
                    hinder=(),
                    atgarder=(),
                    varningar=(*res.varningar, STANDARD_ARBETARE_BESKED),
                )
        return res

    def _jobbko(self) -> Any:
        """Öppnar SQLite-pullkön `drift.jobbko.JobbKo` för opt-in `FLODEN_EXEKUTOR=jobbko` (K5)."""
        from drift.arbetare_cli import (
            FLODEN_JOBBKO_ROT_ENV,
            STANDARD_KO_FILNAMN,
            STANDARD_KO_ROT,
            los_ko_databas,
        )
        from drift.jobbko import JobbKo, OrgKvot

        with self._lock:
            if self._jobbko_instans is None:
                if self.jobbko_rot is not None:
                    db = los_ko_databas(self.jobbko_rot)
                elif os.environ.get(FLODEN_JOBBKO_ROT_ENV, "").strip():
                    db = los_ko_databas(None)
                else:
                    db = self.rot / STANDARD_KO_ROT / STANDARD_KO_FILNAMN
                self._jobbko_instans = JobbKo(
                    db,
                    standard_kvot=OrgKvot(
                        max_aktiva_jobb=max(1, self.max_ko),
                        manadsbudget_sek=0.0,
                    ),
                )
            return self._jobbko_instans

    def _sakerstall_arbetarresultat(self, k: Korning, post: Any) -> str | None:
        """Verifierar lokalt arbetarresultat och installerar atomärt från S3 vid behov."""
        if (k.utmapp / "sammanstallning.json").is_file():
            return None
        res_nyckel_raw = post.nyttolast.get("resultat_nyckel")
        res_nyckel = (
            str(res_nyckel_raw).strip()
            if isinstance(res_nyckel_raw, str) and res_nyckel_raw.strip()
            else f"arbetare/resultat/{post.jobb_id}/resultat.tar.gz"
        )
        from drift.arbetare import BuntFel, las_bunt_granser, packa_upp_tar_gz_sakert
        from gemensamt.objektlagring import (
            ObjektLagringFel,
            S3Lagring,
            las_lagring_konfig,
            skapa_lagring,
        )
        from webb.api_arbetare import _installera_katalog_atomiskt, _sammanfoga_resultatcache

        lagring: Any = self.arbetare_lagring
        if not isinstance(lagring, S3Lagring):
            try:
                lk = las_lagring_konfig(self._effektiv_konfig())
                if lk.typ != "s3" or not (
                    lk.endpoint and lk.bucket and lk.access_key and lk.secret_key
                ):
                    return None
                lagring = skapa_lagring(lk)
            except ObjektLagringFel:
                return None

        try:
            if not lagring.finns(res_nyckel):
                return None
        except ObjektLagringFel:
            return None

        _, max_upp_bytes, max_filer = las_bunt_granser()
        max_komp_bytes = max(max_upp_bytes, 512 * 1024 * 1024)
        tmp_rot = Path(tempfile.mkdtemp(prefix=f"floden_synk_{k.korning_id}_"))
        try:
            arkiv = tmp_rot / "resultat.tar.gz"
            lagring.ladda_ner_fil(res_nyckel, arkiv)
            staging = tmp_rot / "staging"
            packa_upp_tar_gz_sakert(
                arkiv,
                staging,
                max_komprimerad_bytes=max_komp_bytes,
                max_uppackad_bytes=max_upp_bytes,
                max_filer=max_filer,
            )
            res_kalla = staging / "resultat" if (staging / "resultat").is_dir() else staging
            _installera_katalog_atomiskt(res_kalla, k.utmapp)
            if (staging / "cache").is_dir():
                _sammanfoga_resultatcache(staging / "cache", self.cache().rot)
            return None
        except (BuntFel, ObjektLagringFel, OSError) as exc:
            return f"Kunde inte hämta eller packa upp arbetarens resultatbunt: {exc}"
        finally:
            shutil.rmtree(tmp_rot, ignore_errors=True)

    def _synka_jobbko_status(self, k: Korning) -> None:
        """Speglar live-status från `JobbKo` in i `Korning` och `korning.json`."""
        if not k.jobbko_id or k.status not in ("ko", "kor"):
            return
        from drift.jobbko import JobbKoFel

        try:
            post = self._jobbko().hamta_jobb(k.jobbko_id)
        except (JobbKoFel, OSError) as exc:
            _logg.warning("Kunde inte läsa jobbstatus från JobbKo (%s): %s", k.jobbko_id, exc)
            return
        if post is None:
            return
        install_fel: str | None = None
        if post.status == "klar":
            install_fel = self._sakerstall_arbetarresultat(k, post)
        with self._lock:
            if k.status not in ("ko", "kor"):
                return
            andrad = False
            if post.status == "ko" and k.status != "ko":
                k.status = "ko"
                andrad = True
            elif post.status == "pagaende" and k.status != "kor":
                k.status = "kor"
                k.start = k.start or _nu()
                andrad = True
            elif post.status == "klar":
                if install_fel is not None:
                    k.status = "fel"
                    k.slut = k.slut or _nu()
                    k.fel = install_fel
                    k.plan = None
                else:
                    k.status = "klar"
                    k.start = k.start or _nu()
                    k.slut = k.slut or _nu()
                    k.plan = None
                andrad = True
            elif post.status in ("misslyckad", "avbruten"):
                k.status = "fel"
                k.slut = k.slut or _nu()
                k.fel = post.feltext or f"Jobb i pull-kön avslutades med status '{post.status}'."
                k.plan = None
                andrad = True
            if andrad:
                self._skriv_status(k)
                self._uppdatera_ko_snapshot()

    # ------------------------------------------------------------------ körningar

    def _skriv_status(self, k: Korning) -> None:
        fil = k.mapp / "korning.json"
        skriv_atomiskt_text(fil, json.dumps(k.som_dict(), indent=2, ensure_ascii=False) + "\n")
        try:
            self._disk_stampel[k.korning_id] = fil.stat().st_mtime_ns
        except OSError:
            self._disk_stampel.pop(k.korning_id, None)

    # ------------------------------------------------------------------ ägande (1.1, K1)

    def _ta_agarlas(self, k: Korning) -> None:
        """Gör den här instansen till körningens ägare. Anropas innan `korning.json` skrivs
        första gången, så att ingen annan process kan se körningen utan att låset hålls."""
        fd: int | None = None
        if fcntl is not None:
            k.mapp.mkdir(parents=True, exist_ok=True)
            fd = os.open(k.mapp / AGARLAS, os.O_RDWR | os.O_CREAT, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                os.close(fd)
                if exc.errno in _LAST_AV_ANNAN:
                    raise FlodenWebbFel(
                        f"Körningen {k.korning_id} ägs redan av en annan process.", status_kod=409
                    ) from exc
                # Filsystemet stöder inte flock: kör utan ägarlås. Andra processer ser då
                # låsfilen men kan inte pröva den, och faller tillbaka på tidsgränsen.
                fd = None
                if not self._flock_varnad:
                    self._flock_varnad = True
                    _logg.warning(
                        "Ägarlås (flock) stöds inte i %s (%s); körningar övervakas bara med "
                        "tidsgränsen.",
                        self.korningsmapp,
                        exc,
                    )
        with self._lock:
            self._agarlas[k.korning_id] = fd

    def _slapp_agarlas(self, korning_id: str) -> None:
        with self._lock:
            fd = self._agarlas.pop(korning_id, None)
        if fd is not None:
            os.close(fd)

    def _las_status_fran_disk(self, k: Korning) -> None:
        """Läser körningens status ur `korning.json` (skriven av en annan process)."""
        fil = k.mapp / "korning.json"
        try:
            stampel = fil.stat().st_mtime_ns
            d = json.loads(fil.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(d, dict) or d.get("korning_id") != k.korning_id:
            return
        status = d.get("status")
        if status not in ("ko", "kor", "klar", "fel"):
            return
        with self._lock:
            k.status = status
            k.start = d.get("start")
            k.slut = d.get("slut")
            k.fel = d.get("fel")
            with contextlib.suppress(TypeError, ValueError):
                k.jobb_totalt = int(d.get("jobb_totalt", k.jobb_totalt))
            if isinstance(d.get("plan_nyckel"), str):
                k.plan_nyckel = d["plan_nyckel"]
            if isinstance(d.get("till_arbetare"), bool):
                k.till_arbetare = d["till_arbetare"]
            if isinstance(d.get("arbetare_besked"), str):
                k.arbetare_besked = d["arbetare_besked"]
            elif not k.till_arbetare:
                k.arbetare_besked = None
            if status not in ("ko", "kor"):
                k.plan = None
            self._disk_stampel[k.korning_id] = stampel

    def _tid_overskriden(self, k: Korning) -> str | None:
        """Besked om körningen har stått utan framsteg längre än jobbgränsen plus marginal.

        Räknas från senaste tecknet på liv: körningens start eller senaste skrivningen av
        `framsteg.json` (barnet skriver vid varje jobb, ägaren förnyar filens tid medan körningen
        väntar på plats mellan jobben). En frisk körning med många jobb, eller en som väntar,
        döms alltså inte efter sin totala tid (granskningen av #268)."""
        if k.status != "kor" or not k.start:
            return None
        try:
            start = datetime.fromisoformat(k.start)
        except ValueError:
            return None
        if start.tzinfo is None:
            start = start.replace(tzinfo=UTC)
        senast = start
        with contextlib.suppress(OSError):
            andrad = datetime.fromtimestamp((k.mapp / "framsteg.json").stat().st_mtime, UTC)
            senast = max(senast, andrad)
        grans_s = self._effektiv_jobb_max_tid_s() + float(self.KOR_MARGINAL_S)
        gatt_s = (datetime.now(UTC) - senast).total_seconds()
        if gatt_s <= grans_s:
            return None
        return (
            f"Körningen har stått utan framsteg i {gatt_s:.0f} s, längre än tidsgränsen "
            f"{grans_s:.0f} s (jobbgränsen plus marginal), och räknas som misslyckad. "
            "Starta körningen igen."
        )

    def _markera_fel(self, k: Korning, orsak: str) -> None:
        with self._lock:
            if k.status not in ("ko", "kor"):
                return
            k.status = "fel"
            k.slut = k.slut or _nu()
            k.fel = orsak
            k.plan = None
            self._skriv_status(k)

    def _kontrollera_agare(self, k: Korning) -> None:
        """En köad/pågående körning som den här instansen inte äger: blir `fel` om ingen
        process håller dess låsfil, eller om den har stått som `kor` för länge."""
        if fcntl is None:
            orsak = self._tid_overskriden(k)
            if orsak is not None:
                self._markera_fel(k, orsak)
            return
        try:
            fd: int | None = os.open(k.mapp / AGARLAS, os.O_RDWR)
        except FileNotFoundError:
            fd = None  # skriven av en process utan ägarlås (äldre version): ingen äger den
        except OSError:
            return
        try:
            if fd is not None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    # Låst av en levande process, eller låsning stöds inte (ENOLCK m.fl.): i
                    # båda fallen avgör bara tidsgränsen, aldrig ett saknat lås.
                    orsak = self._tid_overskriden(k)
                    if orsak is not None:
                        self._markera_fel(k, orsak)
                    return
                # Ingen äger låset. Ägaren skriver slutstatus innan den släpper låset, så
                # läs om disken under låset: en körning som hann bli klar ska bli klar.
                self._las_status_fran_disk(k)
            if k.status in ("ko", "kor"):
                self._markera_fel(k, FEL_UTAN_AGARE)
        finally:
            if fd is not None:
                os.close(fd)

    def _uppdatera_fran_disk(self, k: Korning) -> None:
        """Läser om status för en körning som den här instansen inte äger (K1, W1)."""
        if k.jobbko_id is not None:
            return
        with self._lock:
            if k.korning_id in self._agarlas:
                return
            kand = self._disk_stampel.get(k.korning_id)
        try:
            stampel = (k.mapp / "korning.json").stat().st_mtime_ns
        except OSError:
            return
        if stampel != kand:
            self._las_status_fran_disk(k)
        if k.status in ("ko", "kor"):
            self._kontrollera_agare(k)

    def _lasta_korningar(self) -> None:
        """Läser körregistret från disk: allt vid första anropet (en körning som stod som pågående
        då är avbruten), därefter bara körningar som tillkommit sedan sist (skrivna av en annan
        process, t.ex. `floden projekt skapa`). Mappens ändringstid avgör om det är värt
        att titta; en känd körning skrivs aldrig över härifrån."""
        with self._lock:
            forsta = not self._inlast
            self._inlast = True
            if not self.korningsmapp.is_dir():
                return
            try:
                stampel = self.korningsmapp.stat().st_mtime_ns
            except OSError:
                return
            if not forsta and stampel == self._mapp_stampel:
                return
            self._mapp_stampel = stampel
            for fil in sorted(self.korningsmapp.glob("*/korning.json")):
                if fil.parent.name in self._korningar:
                    continue
                try:
                    d = json.loads(fil.read_text(encoding="utf-8"))
                    k = Korning(
                        korning_id=d["korning_id"],
                        ref=d["ref"],
                        fraga_id=d["fraga_id"],
                        fraga_fil=d["fraga_fil"],
                        mapp=fil.parent,
                        status=d["status"],
                        skapad=d["skapad"],
                        start=d.get("start"),
                        slut=d.get("slut"),
                        fel=d.get("fel"),
                        jobb_totalt=int(d.get("jobb_totalt", 0)),
                        plan_nyckel=d.get("plan_nyckel"),
                        projekt_id=(
                            d["projekt_id"] if isinstance(d.get("projekt_id"), str) else None
                        ),
                        jobbko_id=(
                            d["jobbko_id"] if isinstance(d.get("jobbko_id"), str) else None
                        ),
                        till_arbetare=bool(d.get("till_arbetare", False)),
                        arbetare_besked=(
                            d["arbetare_besked"]
                            if isinstance(d.get("arbetare_besked"), str)
                            else None
                        ),
                    )
                except (OSError, ValueError, KeyError):
                    continue  # en trasig post hindrar inte de andra
                with contextlib.suppress(OSError):
                    self._disk_stampel[k.korning_id] = fil.stat().st_mtime_ns
                self._korningar[k.korning_id] = k
                if k.status in ("ko", "kor") and not k.jobbko_id:
                    if fcntl is not None:
                        # Läggs bara som `fel` om ingen levande process äger den (1.1, K1).
                        self._kontrollera_agare(k)
                    elif forsta:
                        self._markera_fel(k, "Körningen avbröts när servern stoppades.")

    def korningar_for_projekt(self, projekt_id: str) -> list[Korning]:
        """Alla körningar (på disk och i minnet) vars `korning.json` har projektets id."""
        self._lasta_korningar()
        with self._lock:
            lista = [k for k in self._korningar.values() if k.projekt_id == projekt_id]
        for k in lista:
            self._uppdatera_fran_disk(k)
            self._synka_jobbko_status(k)
        return lista

    def glom_korningar(self, korning_ids: list[str]) -> None:
        """Tar körningarna ur minnet (filerna har tagits bort av anroparen)."""
        with self._lock:
            for kid in korning_ids:
                self._korningar.pop(kid, None)
                self._korningslas.pop(kid, None)
                self._disk_stampel.pop(kid, None)
                prefix = f"vektor:{kid}:"
                for nyckel in [k for k in self._korningslas if k.startswith(prefix)]:
                    self._korningslas.pop(nyckel, None)
                if kid in self._ko_ordning:
                    self._ko_ordning.remove(kid)
                self._aktiva_korningar.discard(kid)
            self._uppdatera_ko_snapshot()

    def _hitta_pagande(
        self, ref: str, projekt_id: str | None, plan_nyckel: str | None = None
    ) -> Korning | None:
        """Pågående/köad körning för `(ref, projekt_id)` och ev. `plan_nyckel`.

        Bara en körning som den här instansen själv har i kön eller kör (eller som ligger i
        pull-jobbkön) återanvänds; en körning som står som `kor` på disk utan ägare har
        fastnat och får aldrig återanvändas (1.1, K1/W1)."""
        for k in self._korningar.values():
            # Återanvänd bara en pågående körning i samma projekt: annars skulle någon få ett
            # körnings-id som den inte har rätt att läsa. Skiljer sig `plan_nyckel` (t.ex. byte
            # från Standard till 10-årsregn på samma frågefil) startas en ny körning.
            if (
                k.ref == ref
                and k.status in ("ko", "kor")
                and k.projekt_id == projekt_id
                and (k.korning_id in self._agarlas or k.jobbko_id is not None)
                and (plan_nyckel is None or k.plan_nyckel is None or k.plan_nyckel == plan_nyckel)
            ):
                return k
        return None

    def starta_korning(
        self,
        ref: str,
        projekt_id: str | None = None,
        *,
        kv_rot: Path | None = None,
        geomapp: Path | None = None,
        konfig: Mapping[str, Any] | None = None,
        lagring: Any = None,
    ) -> dict[str, Any]:
        fil, fraga = self._las(ref)
        # Ögonblicksbild av frågefilen som körningens kopia (1.2, K4). Hinner filen ändras mellan
        # inläsningen och kopian upptäcker barnprocessen det på planens nyckel.
        try:
            fragedata: bytes | None = fil.read_bytes()
        except OSError:
            fragedata = None
        self._lasta_korningar()
        with self._lock:
            if self._stangd:
                raise KoFullFel(
                    "Servern håller på att stängas ner och tar inte emot nya körningar."
                )
        self._kontrollera_diskutrymme()
        plan = self._planera(fraga)  # tydligt fel direkt, innan något köas
        plan_nyckel = _plan_nyckel(plan)

        skickas_till_arbetare = False
        eff_arbetar_lagring: Any = None
        arbetar_klass = "liten"
        aktiv_arbetare, konfig_fel, arbetar_klass = self._arbetare_konfig()
        if konfig_fel is not None:
            raise FlodenWebbFel(konfig_fel, status_kod=422)
        if aktiv_arbetare:
            granskning = forhandsgranska(
                plan,
                ram_grans_mb=self._effektiv_jobb_max_ram_mb(),
                tid_grans_s=self._effektiv_jobb_max_tid_s(),
            )
            if not granskning.godkand:
                if not _ar_enbart_resursgrans_hinder(granskning):
                    raise FlodenWebbFel(
                        "; ".join(granskning.hinder) or "Körningen nekades i förhandsgranskningen.",
                        status_kod=422,
                    )
                if any(a.parametrar.get("backend") == "klient" for a in fraga.analyser):
                    # Vindfälten från webbläsaren (KL3) ligger bara på den här servern.
                    raise FlodenWebbFel(
                        "Körningen läser vindfält som räknats i webbläsaren och kan inte skickas "
                        "till beräkningsarbetaren: "
                        + ("; ".join(granskning.hinder) or "resursgränsen överskrids."),
                        status_kod=422,
                    )
                eff_arbetar_lagring, sparr_fel = self._kontrollera_arbetare_forutsattningar(
                    fraga,
                    granskning,
                    projekt_id=projekt_id,
                    kv_rot=kv_rot,
                    geomapp=geomapp,
                    konfig=konfig,
                    lagring=lagring,
                )
                if sparr_fel is not None:
                    raise FlodenWebbFel(sparr_fel, status_kod=422)
                skickas_till_arbetare = True

        korning_id = (
            f"{fraga.fraga_id}-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
        )
        k = Korning(
            korning_id=korning_id,
            ref=ref,
            fraga_id=fraga.fraga_id,
            fraga_fil=self._visa(fil),
            mapp=self.korningsmapp / korning_id,
            jobb_totalt=len(plan.jobb),
            plan_nyckel=plan_nyckel,
            plan=plan,
            projekt_id=projekt_id,
            till_arbetare=skickas_till_arbetare,
            arbetare_besked=STANDARD_ARBETARE_BESKED if skickas_till_arbetare else None,
        )
        with self._lock:
            if self._stangd:
                raise KoFullFel(
                    "Servern håller på att stängas ner och tar inte emot nya körningar."
                )
            # Omkontroll under `_lock` efter `_planera` för att förhindra TOCTOU-dubbelkörning.
            befintlig = self._hitta_pagande(ref, projekt_id, plan_nyckel)
            if befintlig is not None:
                self._synka_jobbko_status(befintlig)
                if befintlig.status in ("ko", "kor"):
                    return {**self._status(befintlig), "ateranvand": True}
            if skickas_till_arbetare:
                fraga_fil = fraga.kalla
                if fraga_fil is None:
                    raise FlodenWebbFel(
                        "Frågan saknar källfil och kan inte paketeras till beräkningsarbetaren.",
                        status_kod=422,
                    )
                from drift.arbetare import BuntFel
                from drift.jobbko import JobbKoFel, KvotOverskridenFel
                from gemensamt.objektlagring import ObjektLagringFel
                from webb.api_arbetare import ladda_upp_indatabunt

                indata_mal_nyckel = f"arbetare/indata/{korning_id}/indata.tar.gz"
                try:
                    uppladdad_nyckel, indata_sha, _ = ladda_upp_indatabunt(
                        fraga_fil,
                        eff_arbetar_lagring,
                        indata_mal_nyckel,
                    )
                except (BuntFel, ObjektLagringFel) as exc:
                    raise FlodenWebbFel(
                        f"Kunde inte paketera eller ladda upp indata till S3: {exc}",
                        status_kod=422,
                    ) from exc

                try:
                    post = self._jobbko().lagg_till(
                        org_id="webb",
                        konto_id="webb",
                        projekt_id=_saker_jobbko_id(projekt_id, standard="lokal"),
                        typ=_klassificera_arbetar_jobbtyp(fraga),
                        nyttolast={
                            "fraga_fil": str(fraga_fil.resolve()),
                            "cache_mapp": str(self.cachemapp.resolve()),
                            "ut_mapp": str(k.utmapp.resolve()),
                            "korning_id": k.korning_id,
                            "dataklass": "oppet",
                            "indata_nyckel": uppladdad_nyckel,
                            "indata_sha256": indata_sha,
                            "klass": arbetar_klass,
                        },
                        uppskattad_kostnad_sek=0.0,
                    )
                except KvotOverskridenFel as exc:
                    with contextlib.suppress(Exception):
                        eff_arbetar_lagring.radera_prefix(f"arbetare/indata/{korning_id}/")
                    raise KoFullFel(str(exc), retry_after_s=10) from exc
                except JobbKoFel as exc:
                    with contextlib.suppress(Exception):
                        eff_arbetar_lagring.radera_prefix(f"arbetare/indata/{korning_id}/")
                    raise FlodenWebbFel(
                        f"Kunde inte lägga körningen i pull-jobbkön: {exc}",
                        status_kod=500,
                    ) from exc
                k.jobbko_id = post.jobb_id
                self._korningar[korning_id] = k
                self._skriv_status(k)
                self._uppdatera_ko_snapshot()
                return {**self._status(k), "ateranvand": False}
            if self.exekutor_lage == "jobbko":
                fraga_fil = fraga.kalla
                if fraga_fil is None:
                    raise FlodenWebbFel(
                        "Frågan saknar källfil och kan inte läggas i pull-jobbkön.",
                        status_kod=500,
                    )
                from drift.jobbko import JobbKoFel, KvotOverskridenFel

                try:
                    post = self._jobbko().lagg_till(
                        org_id="webb",
                        konto_id="webb",
                        projekt_id=_saker_jobbko_id(projekt_id, standard="lokal"),
                        typ="2d",
                        nyttolast={
                            "fraga_fil": str(fraga_fil.resolve()),
                            "cache_mapp": str(self.cachemapp.resolve()),
                            "ut_mapp": str(k.utmapp.resolve()),
                            "korning_id": k.korning_id,
                        },
                        uppskattad_kostnad_sek=0.0,
                    )
                except KvotOverskridenFel as exc:
                    raise KoFullFel(str(exc), retry_after_s=10) from exc
                except JobbKoFel as exc:
                    raise FlodenWebbFel(
                        f"Kunde inte lägga körningen i pull-jobbkön: {exc}",
                        status_kod=500,
                    ) from exc
                k.jobbko_id = post.jobb_id
                self._korningar[korning_id] = k
                self._skriv_status(k)
                self._uppdatera_ko_snapshot()
                return {**self._status(k), "ateranvand": False}
            if len(self._aktiva_korningar) + len(self._ko_ordning) >= 1 + self.max_ko:
                raise KoFullFel(
                    f"Körningskön är full ({len(self._ko_ordning)}/{self.max_ko} köade jobb). "
                    "Försök igen om en stund.",
                    retry_after_s=5,
                )
            self._ta_agarlas(k)
            # Frågan låses till körningen: barnprocessen läser kopian, inte frågefilen som
            # en senare begäran kan skriva om medan körningen står i kön (1.2, K4).
            if fragedata is not None:
                k.fragekopia = k.mapp / f"fraga{fil.suffix.lower()}"
                skriv_atomiskt_bytes(k.fragekopia, fragedata)
            self._korningar[korning_id] = k
            self._ko_ordning.append(korning_id)
            self._skriv_status(k)
            self._uppdatera_ko_snapshot()
            try:
                self._exekutor.submit(self._kor_fran_ko, k, fraga, plan)
            except RuntimeError as exc:
                self._korningar.pop(korning_id, None)
                if korning_id in self._ko_ordning:
                    self._ko_ordning.remove(korning_id)
                self._slapp_agarlas(korning_id)
                self._uppdatera_ko_snapshot()
                raise KoFullFel(
                    "Servern håller på att stängas ner och tar inte emot nya körningar."
                ) from exc
            return {**self._status(k), "ateranvand": False}

    def _kor_synkront_fraga(
        self,
        ref: str,
        fil: Path,
        fraga: KorbarFraga,
        korning_id: str,
        projekt_id: str | None = None,
        *,
        bakgrund: bool = False,
    ) -> tuple[dict[str, Any], bool]:
        self._lasta_korningar()
        plan = self._planera(fraga)
        plan_nyckel = _plan_nyckel(plan)
        _kontrollera_id(korning_id, "körnings-id")
        # Ett anrop i taget per körnings-id: ett likadant anrop väntar och får sedan den första
        # körningens resultat, i stället för att radera mappen medan den räknar (2.1, T6).
        id_nyckel = f"synkron:{korning_id}"
        id_las = self._anvand_synk_id_las(id_nyckel)
        vanta_s = self._effektiv_jobb_max_tid_s() + STANDARD_TUNG_PLATS_VANTA_S
        if bakgrund:
            vanta_s = BAKGRUND_VANTA_FAKTOR * self._effektiv_jobb_max_tid_s()
        fick_id = id_las.acquire(blocking=False)
        try:
            if not fick_id:
                with self._som_vantande(f"körningen {korning_id}", bakgrund=bakgrund):
                    fick_id = id_las.acquire(timeout=vanta_s)
        finally:
            if not fick_id:
                self._slapp_synk_id_las(id_nyckel)
        if not fick_id:
            raise KoFullFel(
                f"En likadan beräkning ({korning_id}) pågår redan och blev inte klar inom "
                f"{vanta_s:.0f} s. Försök igen om en stund.",
                retry_after_s=10,
            )
        try:
            with self._lock:
                gammal = self._korningar.get(korning_id)
                if (
                    gammal is not None
                    and gammal.status == "klar"
                    and gammal.plan_nyckel == plan_nyckel
                    and (gammal.utmapp / "sammanstallning.json").is_file()
                ):
                    return self._status(gammal), True
            with self.tung_plats(f"körningen {korning_id}", bakgrund=bakgrund):
                with self._lock:
                    self._kontrollera_diskutrymme()
                    k = Korning(
                        korning_id=korning_id,
                        ref=ref,
                        fraga_id=fraga.fraga_id,
                        fraga_fil=self._visa(fil),
                        mapp=self.korningsmapp / korning_id,
                        jobb_totalt=len(plan.jobb),
                        plan_nyckel=plan_nyckel,
                        plan=plan,
                        projekt_id=projekt_id,
                    )
                    # Ägarlåset först (409 om en annan process räknar samma id), sedan töms
                    # mappen utom låsfilen: en levande körnings filer raderas aldrig.
                    k.mapp.mkdir(parents=True, exist_ok=True)
                    self._ta_agarlas(k)
                    for gammal_fil in list(k.mapp.iterdir()):
                        if gammal_fil.name == AGARLAS:
                            continue
                        if gammal_fil.is_dir() and not gammal_fil.is_symlink():
                            shutil.rmtree(gammal_fil)
                        else:
                            gammal_fil.unlink(missing_ok=True)
                    self._korningar[korning_id] = k
                    self._skriv_status(k)
                try:
                    self._kor(
                        k,
                        fraga,
                        plan,
                        mellan_jobb_vanta_s=(
                            BAKGRUND_VANTA_FAKTOR * self._effektiv_jobb_max_tid_s()
                        ),
                    )
                finally:
                    self._slapp_agarlas(korning_id)
        finally:
            id_las.release()
            self._slapp_synk_id_las(id_nyckel)
        if k.status != "klar":
            raise FlodenWebbFel(f"Körningen {korning_id} misslyckades: {k.fel}", status_kod=500)
        return self._status(k), False

    def kor_synkront(
        self,
        ref: str,
        korning_id: str,
        projekt_id: str | None = None,
        *,
        bakgrund: bool = False,
    ) -> tuple[dict[str, Any], bool]:
        """Kör frågan i anropets tråd under ett fast `korning_id` (för `floden demo`).

        Är en körning med samma id redan klar för exakt samma plan (samma jobbnycklar) lämnas den
        orörd och `(status, True)` returneras; annars körs frågan (jobb som finns i cachen körs
        inte om) och resultatet ersätter den gamla körningen. Fel kastas som `FlodenWebbFel`.
        `bakgrund`: anroparen är ett bakgrundsjobb (rapportjobb) som väntar på sin tur upp till
        `BAKGRUND_VANTA_FAKTOR` gånger jobbets tidsgräns i stället för ett anrops väntan.
        """
        fil, fraga = self._las(ref)
        return self._kor_synkront_fraga(ref, fil, fraga, korning_id, projekt_id, bakgrund=bakgrund)

    def kor_fil_synkront(
        self, fil: Path, korning_id: str, projekt_id: str | None = None
    ) -> tuple[dict[str, Any], bool]:
        """Kör en K20-frågefil synkront utan att registrera den i publika `fragemappar`.

        Används av läsande analyser (t.ex. `GET /api/analys/ekologi`) som skriver till en intern
        cachekatalog utan att mutera projektets mappar eller scenarier.
        """
        try:
            fraga = las_fraga(fil)
        except FragaFel as exc:
            raise FlodenWebbFel(str(exc), status_kod=422) from exc
        ref = re.sub(r"[^a-z0-9_\-]+", "-", fil.stem.lower()).strip("-") or "fraga"
        return self._kor_synkront_fraga(ref, fil, fraga, korning_id, projekt_id)

    def _kor_fran_ko(self, k: Korning, fraga: KorbarFraga, plan: Plan) -> None:
        # Körningen står kvar som köad tills den har fått en av de tunga platserna (2.1).
        self.platser.ta(None)
        try:
            self._kor_fran_ko_med_plats(k, fraga, plan)
        finally:
            self.platser.slapp()

    def _kor_fran_ko_med_plats(self, k: Korning, fraga: KorbarFraga, plan: Plan) -> None:
        with self._lock:
            if k.korning_id in self._ko_ordning:
                self._ko_ordning.remove(k.korning_id)
            self._aktiva_korningar.add(k.korning_id)
            self._uppdatera_ko_snapshot()
        try:
            self._kor(k, fraga, plan)
        finally:
            with self._lock:
                self._aktiva_korningar.discard(k.korning_id)
                self._uppdatera_ko_snapshot()
            # Släpps efter att slutstatus är skriven: en annan process som tar låset ser den.
            self._slapp_agarlas(k.korning_id)

    def _kor(
        self,
        k: Korning,
        fraga: KorbarFraga,
        plan: Plan,
        *,
        mellan_jobb_vanta_s: float | None = None,
    ) -> None:
        """Kör körningens jobb ett i taget och släpper platsen mellan dem (`_byt_plats_mellan_jobb`;
        `mellan_jobb_vanta_s` är hur länge nästa jobb väntar, `None` = utan gräns)."""
        with self._lock:
            if self._stangd:
                k.status, k.slut = "fel", k.slut or _nu()
                k.fel = "Körningen avbröts när servern stoppades."
                k.plan = None
                self._skriv_status(k)
                return
            k.status, k.start = "kor", _nu()
            self._skriv_status(k)
        try:
            if self.exekutor_lage == "process":
                fraga_fil = fraga.kalla
                if fraga_fil is None:
                    raise FlodenWebbFel(
                        "Frågan saknar källfil och kan inte köras i separat barnprocess.",
                        status_kod=500,
                    )
                kopia = k.fragekopia
                # Ett barn per körning, som behåller sitt minne mellan jobben. Väntar någon på
                # platsen pausar barnet efter ett jobb och platsen lånas ut (`_PlatsPaus`).
                kor_fraga_i_barnprocess(
                    fraga_fil=kopia if kopia is not None else fraga_fil,
                    fraga_kalla=fraga_fil if kopia is not None else None,
                    plan_nyckel=k.plan_nyckel if kopia is not None else None,
                    cachemapp=self.cachemapp,
                    utmapp=k.utmapp,
                    status_fil=k.mapp / "framsteg.json",
                    max_ram_mb=self._effektiv_jobb_max_ram_mb(),
                    max_tid_s=self._effektiv_jobb_max_tid_s(),
                    hanterare=self._subproc,
                    paus=_PlatsPaus(self, k, mellan_jobb_vanta_s),
                )
            else:
                cache = self.cache()
                efter_jobb = paus_efter_nytt_jobb(plan, cache, self._nagon_vantar_pa_plats)
                while True:
                    tidsgrans_s = inre_tidsgrans_s(self._effektiv_jobb_max_tid_s())
                    try:
                        kor_utredning(
                            fraga,
                            cache,
                            k.utmapp,
                            plan=plan,
                            tidsgrans_s=tidsgrans_s,
                            on_jobb_klart=efter_jobb,
                        )
                    except PausEfterJobb:
                        self._byt_plats_mellan_jobb(k, mellan_jobb_vanta_s)
                        continue
                    break
        except SubprocAvbrutenFel:
            with self._lock:
                k.status, k.slut = "fel", _nu()
                k.fel = "Körningen avbröts när servern stoppades."
                k.plan = None
                self._skriv_status(k)
            return
        except SubprocFel as exc:
            fel_typ = exc.ursprunglig_typ or type(exc).__name__
            not_ = ""
            if isinstance(exc, SubprocMinneFel) and self._ram_kalla() == "harledd":
                not_ = (
                    " (gränsen är härledd ur serverns minnesbudget: "
                    f"{self._budget_forklaring()})"
                )
            with self._lock:
                k.status, k.slut, k.fel = "fel", _nu(), f"{fel_typ}: {exc}{not_}"
                k.plan = None
                self._skriv_status(k)
            return
        except Exception as exc:  # noqa: BLE001 - felet sparas och visas, inget sväljs
            with self._lock:
                k.status, k.slut, k.fel = "fel", _nu(), f"{type(exc).__name__}: {exc}"
                k.plan = None
                self._skriv_status(k)
            return
        with self._lock:
            k.status, k.slut, k.plan = "klar", _nu(), None
            self._skriv_status(k)

    def _hamta(self, korning_id: str) -> Korning:
        _kontrollera_id(korning_id, "körnings-id")
        self._lasta_korningar()
        with self._lock:
            k = self._korningar.get(korning_id)
        if k is None:
            raise FlodenWebbFel(f"Okänd körning '{korning_id}'.", status_kod=404)
        self._uppdatera_fran_disk(k)
        self._synka_jobbko_status(k)
        return k

    def korning_eller_none(self, korning_id: str) -> Korning | None:
        """Körningen om den finns, annars None (utan fel; för behörighetskontroller)."""
        try:
            return self._hamta(korning_id)
        except FlodenWebbFel:
            return None

    def _status(self, k: Korning) -> dict[str, Any]:
        self._synka_jobbko_status(k)
        with self._lock:
            bas = k.som_dict()
            status = k.status
            plan = k.plan
            jobb_totalt = k.jobb_totalt
            ko_langd = len(self._ko_ordning)
            ko_plats = (
                self._ko_ordning.index(k.korning_id) + 1
                if status == "ko" and k.korning_id in self._ko_ordning
                else None
            )
        if status == "klar":
            klara = jobb_totalt
        else:
            klara = 0
            if plan is not None:
                # Antal jobb i cachen: kärnans cache är facit för vad som är klart.
                klara = sum(1 for j in plan.jobb if self.cache().finns("jobb", j.nyckel))
            framsteg = las_framsteg(k.mapp / "framsteg.json")
            if framsteg is not None:
                klara_fil = framsteg.get("klara")
                if (
                    isinstance(klara_fil, int)
                    and not isinstance(klara_fil, bool)
                    and klara_fil >= 0
                ):
                    klara = max(klara, min(klara_fil, jobb_totalt))
        ut: dict[str, Any] = {**bas, "framsteg": {"klara": klara, "totalt": jobb_totalt}}
        if status == "ko":
            ut["ko_plats"] = ko_plats
            ut["ko_langd"] = ko_langd
        elif status == "kor":
            # Pausad mellan två jobb medan platsen är utlånad (2.1): platsen i kön syns, så att
            # webbens väntan ser en ändring och inte räknar pausen som stillastående.
            plats = self._plats_i_kon_mellan_jobb(k.korning_id)
            if plats is not None:
                ut["ko_plats"] = plats
        return ut

    def _plats_i_kon_mellan_jobb(self, korning_id: str) -> int | None:
        with self._lock:
            paus = self._pauser.get(korning_id)
        return None if paus is None else paus.plats_i_kon()

    def korning_status(self, korning_id: str) -> dict[str, Any]:
        return self._status(self._hamta(korning_id))

    def lista_korningar(self) -> dict[str, Any]:
        self._lasta_korningar()
        with self._lock:
            alla = sorted(self._korningar.values(), key=lambda k: k.skapad, reverse=True)
        for k in alla:
            self._uppdatera_fran_disk(k)
        return {"korningar": [self._status(k) for k in alla]}

    # ------------------------------------------------------------------ resultat

    def _sammanstallning(self, k: Korning) -> dict[str, Any]:
        if k.status == "fel":
            raise FlodenWebbFel(f"Körningen misslyckades: {k.fel}", status_kod=409)
        if k.status != "klar":
            raise FlodenWebbFel(f"Körningen är inte klar (status: {k.status}).", status_kod=409)
        try:
            data = json.loads(
                (k.utmapp / "sammanstallning.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError) as exc:
            raise FlodenWebbFel(f"Resultatet kan inte läsas: {exc}", status_kod=500) from exc
        if not isinstance(data, dict):
            raise FlodenWebbFel(
                "Resultatet kan inte läsas: sammanstallning.json är inte ett JSON-objekt.",
                status_kod=500,
            )
        return data

    def _jobbmapp(self, k: Korning, j: dict[str, Any]) -> Path:
        mapp: Path = k.utmapp / str(j["analys"]) / str(j["scenario"])
        return mapp / str(j["ruta"]) if j.get("ruta") else mapp

    def _roller(self, k: Korning, j: dict[str, Any]) -> dict[str, str]:
        """roll -> filnamn för ett jobb, ur dess run.json (K0).

        Saknad eller oläsbar `run.json` (t.ex. äldre eller avbruten körning på disk) loggar en
        varning och returnerar `{}` i stället för att krascha med HTTP 500.
        """
        fil = self._jobbmapp(k, j) / "run.json"
        try:
            manifest = json.loads(fil.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            _logg.warning(
                "run.json saknas eller går inte att läsa för körning %s (%s/%s): %s",
                k.korning_id,
                j.get("analys"),
                j.get("scenario"),
                exc,
            )
            return {}
        if not isinstance(manifest, dict):
            _logg.warning(
                "run.json har ogiltigt format för körning %s (%s/%s)",
                k.korning_id,
                j.get("analys"),
                j.get("scenario"),
            )
            return {}
        utdata = manifest.get("utdata", [])
        if not isinstance(utdata, list):
            return {}
        return {
            str(p["roll"]): str(p["fil"])
            for p in utdata
            if isinstance(p, dict)
            and isinstance(p.get("roll"), str)
            and isinstance(p.get("fil"), str)
        }

    def _url_fil(self, k: Korning, rel: Path) -> str:
        return f"/api/korningar/{k.korning_id}/fil/{rel.relative_to(k.utmapp).as_posix()}"

    def resultat(self, korning_id: str) -> dict[str, Any]:
        k = self._hamta(korning_id)
        s = self._sammanstallning(k)
        lager, lagervarningar = self._lager(k, s)
        byggnader, byggnadsvarning = self._byggnader(k, s, lager)
        if byggnadsvarning:
            lagervarningar = [*lagervarningar, byggnadsvarning]
        projekt_poly = self._projektpolygon(k)
        byggnader = self._markera_projektbyggnader(byggnader, projekt_poly)
        return {
            "korning": self._status(k),
            "fraga_id": s["fraga_id"],
            "beskrivning": s.get("beskrivning", ""),
            "sammanfattning": s["sammanfattning"],
            "scenarier": [
                {"id": sid, "nyckel": v["nyckel"], "rutor": len(v["rutor"])}
                for sid, v in s["scenarier"].items()
            ],
            "tabeller": _matvardestabeller(s),
            "jamforelser": [
                {k2: v for k2, v in jf.items() if k2 not in ("per_ruta", "mapp")}
                for jf in s["jamforelser"]
            ],
            "varningar": [*_varningar(s), *(_webbvarning(t) for t in lagervarningar)],
            "lager": lager,
            "byggnader": byggnader,
            "projekt_avgransning": (
                self.projekt_avgransning(korning_id) if projekt_poly is not None else None
            ),
            "antaganden": self._antaganden(k, s),
            "datatabeller": self._datatabeller(k, s),
            "vektorlager": self._vektorlager(k, s),
            "tidsserie_scenarier": self._tidsserie_scenarier(k, s),
        }

    def _tidsserie_scenarier(self, k: Korning, s: dict[str, Any]) -> list[str]:
        """Sorterad lista av scenario-id i körningen som har `tidsserie.json`."""
        scenarier = {
            str(j["scenario"])
            for j in s.get("jobb", [])
            if (self._jobbmapp(k, j) / "tidsserie.json").is_file()
        }
        return sorted(scenarier)

    def _tidsserie_jobb(
        self, k: Korning, s: dict[str, Any], scenario: str | None, filnamn: str
    ) -> tuple[str, list[dict[str, Any]]]:
        tillgangliga = self._tidsserie_scenarier(k, s)
        if not tillgangliga:
            raise FlodenWebbFel("Körningen har ingen dynamisk tidsserie.", status_kod=404)
        if scenario is None or scenario == "":
            sid = tillgangliga[0]
        else:
            sid = _kontrollera_id(scenario, "scenario")
        jobb = [
            j
            for j in s.get("jobb", [])
            if str(j["scenario"]) == sid and (self._jobbmapp(k, j) / filnamn).is_file()
        ]
        if not jobb:
            raise FlodenWebbFel(
                f"Scenario '{sid}' saknar dynamisk tidsserie i körningen.", status_kod=404
            )
        return sid, jobb

    def _utbredning_for_jobb(self, k: Korning, jobb: list[dict[str, Any]]) -> dict[str, float]:
        x_mins: list[float] = []
        y_mins: list[float] = []
        x_maxs: list[float] = []
        y_maxs: list[float] = []
        for j in jobb:
            tif = self._jobbmapp(k, j) / "max_djup.tif"
            if not tif.is_file():
                continue
            with rasterio.open(tif) as ds:
                b = ds.bounds
                x_mins.append(float(b.left))
                y_mins.append(float(b.bottom))
                x_maxs.append(float(b.right))
                y_maxs.append(float(b.top))
        if not x_mins:
            raise FlodenWebbFel("Kunde inte läsa utbredning för tidsserien.", status_kod=500)
        return {
            "x_min": min(x_mins),
            "y_min": min(y_mins),
            "x_max": max(x_maxs),
            "y_max": max(y_maxs),
        }

    def tidsserie(self, korning_id: str, scenario: str | None = None) -> dict[str, Any]:
        """Returnerar `tidsserie.json` kompletterad med `utbredning` och `tidssteg`-länkar."""
        k = self._hamta(korning_id)
        s = self._sammanstallning(k)
        sid, jobb = self._tidsserie_jobb(k, s, scenario, "tidsserie.json")
        try:
            delar = [
                json.loads((self._jobbmapp(k, j) / "tidsserie.json").read_text(encoding="utf-8"))
                for j in jobb
            ]
        except (OSError, ValueError) as exc:
            raise FlodenWebbFel(f"Tidsserien kunde inte läsas: {exc}", status_kod=500) from exc
        data: dict[str, Any] = dict(delar[0])
        if len(delar) > 1:
            # Flerrutskörning: aggregera ytor, volymer och maxdjup per samplad tidpunkt.
            bas_punkter = [dict(p) for p in data.get("punkter", [])]
            for extra in delar[1:]:
                extra_punkter = extra.get("punkter", [])
                for p0, p1 in zip(bas_punkter, extra_punkter, strict=False):
                    p0["max_djup_m"] = round(
                        max(float(p0["max_djup_m"]), float(p1["max_djup_m"])), 4
                    )
                    p0["vat_yta_01m_m2"] = round(
                        float(p0["vat_yta_01m_m2"]) + float(p1["vat_yta_01m_m2"]), 2
                    )
                    p0["vat_yta_03m_m2"] = round(
                        float(p0["vat_yta_03m_m2"]) + float(p1["vat_yta_03m_m2"]), 2
                    )
                    p0["volym_m3"] = round(float(p0["volym_m3"]) + float(p1["volym_m3"]), 3)
                    p0["utflode_kum_m3"] = round(
                        float(p0["utflode_kum_m3"]) + float(p1["utflode_kum_m3"]), 3
                    )
            data["punkter"] = bas_punkter
        utbredning = self._utbredning_for_jobb(k, jobb)
        tidssteg = [
            {
                "index": i,
                "tid_min": float(t_min),
                "png_url": f"/api/korningar/{korning_id}/tidssteg/{sid}/{i}.png",
            }
            for i, t_min in enumerate(data.get("tidssteg_tid_min", []))
        ]
        return {
            **data,
            "scenario": sid,
            "utbredning": utbredning,
            "tidssteg": tidssteg,
        }

    def tidssteg_png(self, korning_id: str, scenario: str, index: int) -> bytes:
        """Renderar ett tidssteg ur `tidssteg.npz` som transparent vatten-PNG och cachar på disk."""
        k = self._hamta(korning_id)
        sid = _kontrollera_id(scenario, "scenario")
        if index < 0:
            raise FlodenWebbFel(f"Ogiltigt tidsstegsindex: {index}.", status_kod=400)
        cachefil = k.mapp / "webb" / "tidssteg" / f"{sid}_{index}.png"
        las = self._las_for_korning(k.korning_id)
        with las:
            if cachefil.is_file():
                return cachefil.read_bytes()
        s = self._sammanstallning(k)
        _, jobb = self._tidsserie_jobb(k, s, sid, "tidssteg.npz")
        delar: list[tuple[np.ndarray[Any, Any], float, float, float]] = []
        px: float | None = None
        for j in jobb:
            jmapp = self._jobbmapp(k, j)
            try:
                with np.load(jmapp / "tidssteg.npz") as npz:
                    stack = npz["djup_mm"]
                    if index >= int(stack.shape[0]):
                        max_idx = int(stack.shape[0]) - 1
                        raise FlodenWebbFel(
                            f"Tidsstegsindex {index} ligger utanför [0, {max_idx}].",
                            status_kod=404,
                        )
                    djup_m = np.asarray(stack[index], dtype=np.float32) / 1000.0
                    faktor = int(npz["nedsampling"]) if "nedsampling" in npz else 1
                with rasterio.open(jmapp / "max_djup.tif") as ds:
                    b = ds.bounds
                    cell = float(ds.transform.a) * max(1, faktor)
                    x_min, y_max = float(b.left), float(b.top)
            except FlodenWebbFel:
                raise
            except (OSError, ValueError, KeyError, rasterio.errors.RasterioError) as exc:
                raise FlodenWebbFel(f"Tidssteget kunde inte läsas: {exc}", status_kod=500) from exc
            if px is None:
                px = cell
            elif abs(px - cell) > 1e-6:
                raise FlodenWebbFel("Tidsstegen har olika upplösning mellan rutor.", status_kod=500)
            delar.append((djup_m, x_min, y_max, cell))
        assert px is not None
        if len(delar) == 1:
            arr, x0, y1, _ = delar[0]
            h, b_px = arr.shape
            utbredning = Utbredning(x0, y1 - h * px, x0 + b_px * px, y1)
            mosaik = Mosaik(arr, utbredning, px)
        else:
            x0 = min(x for _, x, _, _ in delar)
            y1 = max(y for _, _, y, _ in delar)
            x1 = max(x + a.shape[1] * px for a, x, _, _ in delar)
            y0 = min(y - a.shape[0] * px for a, _, y, _ in delar)
            bredd = round((x1 - x0) / px)
            hojd = round((y1 - y0) / px)
            ut = np.full((hojd, bredd), np.nan, dtype=np.float32)
            djupast = np.full((hojd, bredd), -np.inf, dtype=np.float32)
            for arr, x, y, _ in delar:
                c0i = round((x - x0) / px)
                r0i = round((y1 - y) / px)
                h, b_px = arr.shape
                rr = np.arange(h, dtype=np.float32)
                cc = np.arange(b_px, dtype=np.float32)
                avst = np.minimum(
                    np.minimum(rr[:, None] + 0.5, h - rr[:, None] - 0.5),
                    np.minimum(cc[None, :] + 0.5, b_px - cc[None, :] - 0.5),
                )
                fonster = (slice(r0i, r0i + h), slice(c0i, c0i + b_px))
                battre = avst > djupast[fonster]
                ut[fonster] = np.where(battre, arr, ut[fonster])
                djupast[fonster] = np.where(battre, avst, djupast[fonster])
            mosaik = Mosaik(ut, Utbredning(x0, y0, x1, y1), px)

        tak: Any = None
        rutor_per_scenario, _ = self._scenariorutor(k, s)
        if rutor_per_scenario is not None:
            mappar = list(rutor_per_scenario.get(sid, {}).values())
            if mappar:
                try:
                    tak = tak_mask(mosaik, mappar, takkalla_for_roll("max_djup"))
                except (LagerFel, OSError, ValueError):
                    tak = None
        har_tak = tak is not None and bool(tak.any())
        bild = rita_bild(
            mosaik.raster,
            "vatten",
            lo=0.0,
            hi=1.0,
            dold=tak if har_tak else None,
        )
        with las:
            skriv_atomiskt_bytes(cachefil, bild.png)
        return bild.png

    @staticmethod
    def _markera_projektbyggnader(
        byggnader: dict[str, Any] | None, poly: Polygon | None
    ) -> dict[str, Any] | None:
        """Lägger `i_projektet` (sant/falskt) på varje byggnad och `antal_i_projektet` per scenario
        när projektet har en polygon. En byggnad räknas till projektet om fotavtryckets inre punkt
        är inne i polygonen. Byggnader utanför visas fortfarande (de ger skuggor och hinder) men
        räknas inte. Utan polygon returneras byggnaderna orörda."""
        if poly is None or byggnader is None:
            return byggnader
        ut: dict[str, Any] = {**byggnader, "avgransad_till_projektet": True, "scenarier": {}}
        antal: dict[str, int] = {}
        for sid, lista in byggnader["scenarier"].items():
            ny = [
                {**b, "i_projektet": avgr.byggnad_inne(poly, b["ring"], b.get("hal", ()))}
                for b in lista
            ]
            ut["scenarier"][sid] = ny
            antal[sid] = sum(1 for b in ny if b["i_projektet"])
        ut["antal_i_projektet"] = antal
        return ut

    # Lager -------------------------------------------------------------------------------

    def _lager(self, k: Korning, s: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
        cachefil = k.mapp / "webb" / "lager.json"
        with self._las_for_korning(k.korning_id):
            if cachefil.is_file():
                d = json.loads(cachefil.read_text(encoding="utf-8"))
                if d.get("version") == LAGER_VERSION:
                    return d["lager"], d["varningar"]
            lager, varningar = self._bygg_lager(k, s)
            skriv_atomiskt_text(
                cachefil,
                json.dumps(
                    {"version": LAGER_VERSION, "lager": lager, "varningar": varningar},
                    ensure_ascii=False,
                )
                + "\n",
            )
            return lager, varningar

    def _bygg_lager(self, k: Korning, s: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
        ut = k.mapp / "webb"
        ut.mkdir(parents=True, exist_ok=True)
        varningar: list[str] = []
        scenarioordning = list(s["scenarier"])
        fore = {jf["fore"] for jf in s["jamforelser"]}
        efter = {jf["efter"] for jf in s["jamforelser"]}

        def typ(sid: str) -> str:
            if sid in efter:
                return "scenario"
            return "bas" if sid in fore or sid == scenarioordning[0] else "scenario"

        # (analys, scenario) -> jobb
        grupper: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for j in s["jobb"]:
            grupper[(j["analys"], j["scenario"])].append(j)

        # Ämnet är lösarens namnrymd (`dagsljus.svf_mark` -> dagsljus), som lösarnas `doman`.
        doman_for: dict[str, str] = {}
        for j in s["jobb"]:
            doman_for.setdefault(j["analys"], str(j["losare"]).split(".", 1)[0])

        poster: list[dict[str, Any]] = []  # lager före rendering
        for (analys, sid), jobb in grupper.items():
            roller: dict[str, str] = {}
            for j_kand in jobb:
                for rk, rn in self._roller(k, j_kand).items():
                    roller.setdefault(rk, rn)
            if not roller:
                varningar.append(
                    f"Utdata saknas för {analys}/{sid} (run.json saknas eller kunde inte läsas)."
                )
                continue
            try:
                primar_ordning = list(hamta_losare(jobb[0]["losare"]).utdataroller)
            except LosarFel:
                primar_ordning = list(roller)
            for roll, namn in roller.items():
                if not namn.lower().endswith((".tif", ".tiff")):
                    continue
                if roll == "osaker_data":
                    par = [
                        (j.get("ruta"), self._jobbmapp(k, j) / namn)
                        for j in jobb
                        if (self._jobbmapp(k, j) / namn).is_file()
                    ]
                    if not par:
                        continue
                    ruta_ider = [r_id for r_id, _ in par]
                    filer = [f for _, f in par]
                else:
                    filer = [self._jobbmapp(k, j) / namn for j in jobb]
                    ruta_ider = [j.get("ruta") for j in jobb]
                poster.append(
                    {
                        "id": f"{analys}.{sid}.{roll}",
                        "analys": analys,
                        "scenario": sid,
                        "roll": roll,
                        "typ": typ(sid),
                        "primar": bool(primar_ordning) and roll == primar_ordning[0],
                        "filer": filer,
                        "ruta_ider": ruta_ider,
                        "skillnad": False,
                        "troskel": 0.0,
                    }
                )
        for jf in s["jamforelser"]:
            mapp = Path(k.utmapp / "jamforelser" / jf["namn"])
            filer = sorted(mapp.glob("*.tif"))
            poster.append(
                {
                    "id": f"skillnad.{jf['namn']}",
                    "analys": jf["analys"],
                    "scenario": jf["efter"],
                    "roll": jf["utdata"],
                    "typ": "skillnad",
                    "primar": True,
                    "filer": filer,
                    "ruta_ider": [None if f.stem == "diff" else f.stem for f in filer],
                    "skillnad": True,
                    "troskel": float(jf["troskel"]),
                    "fore": jf["fore"],
                    "efter": jf["efter"],
                }
            )

        mosaiker: dict[str, Mosaik] = {}
        filtrerade_poster: list[dict[str, Any]] = []
        for p in poster:
            try:
                m_in = sammanfoga(p["filer"])
            except (LagerFel, OSError, ValueError) as exc:
                varningar.append(f"Lagret {p['id']} kunde inte visas: {exc}")
                filtrerade_poster.append(p)
                continue
            if p["roll"] == "osaker_data":
                giltig_osak = np.isfinite(m_in.raster) & (m_in.raster > 0.0)
                if not bool(giltig_osak.any()):
                    continue
            mosaiker[p["id"]] = m_in
            filtrerade_poster.append(p)
        poster = filtrerade_poster

        rutor_per_scenario, rutvarning = self._scenariorutor(k, s)
        if rutvarning:
            varningar.append(rutvarning)

        # Sann tidssammanfallande `fara` (`max_t(h·v)`, m²/s) från 2D-lösarens `fara.tif` används
        # alltid när filen finns (via `run.json` eller direkt i jobbmappen). Bara när `fara.tif`
        # saknas faller webben tillbaka på den härledda produkten `max_djup * hastighet`.
        per_as_roll: dict[tuple[str, str, str], dict[str, Any]] = {
            (str(p["analys"]), str(p["scenario"]), str(p["roll"])): p
            for p in poster
            if not p["skillnad"] and p["id"] in mosaiker
        }
        for (analys_id, scen_id, roll), p_djup in list(per_as_roll.items()):
            if roll != "max_djup" or (analys_id, scen_id, "fara") in per_as_roll:
                continue
            jobb_grupp = grupper.get((analys_id, scen_id), [])
            fara_filer = [self._jobbmapp(k, j) / "fara.tif" for j in jobb_grupp]
            har_fara_fil = bool(fara_filer) and all(f.is_file() for f in fara_filer)
            p_hast = per_as_roll.get((analys_id, scen_id, "hastighet"))
            fara_m: Mosaik | None = None
            harledd_fara = True
            if har_fara_fil:
                try:
                    fara_raw = sammanfoga(fara_filer)
                except (LagerFel, OSError, ValueError) as exc:
                    varningar.append(
                        f"Lagret {analys_id}.{scen_id}.fara (fara.tif) kunde inte visas: {exc}"
                    )
                    fara_raw = None
                if fara_raw is not None:
                    fara_m = fara_mosaik(
                        mosaiker[p_djup["id"]],
                        mosaiker[p_hast["id"]] if p_hast is not None else mosaiker[p_djup["id"]],
                        fara=fara_raw,
                    )
                    if fara_m is not None:
                        harledd_fara = False
            if fara_m is None:
                if p_hast is None:
                    continue
                fara_m = fara_mosaik(mosaiker[p_djup["id"]], mosaiker[p_hast["id"]])
            if fara_m is None:
                continue
            fara_id = f"{analys_id}.{scen_id}.fara"
            mosaiker[fara_id] = fara_m
            poster.append(
                {
                    "id": fara_id,
                    "analys": analys_id,
                    "scenario": scen_id,
                    "roll": "fara",
                    "typ": p_djup["typ"],
                    "primar": False,
                    "filer": [] if harledd_fara else fara_filer,
                    "ruta_ider": [] if harledd_fara else [j.get("ruta") for j in jobb_grupp],
                    "skillnad": False,
                    "troskel": 0.0,
                    "harledd": harledd_fara,
                }
            )
        # Skyfall (`doman == "vatten"`): härled `osaker_data` direkt ur `mark.tif` NaN-celler på
        # icke-byggnadsmark så snart minst en markcell saknar höjddata.
        if rutor_per_scenario is not None:
            for (analys_id, scen_id, roll), p_djup in list(per_as_roll.items()):
                if (
                    roll != "max_djup"
                    or doman_for.get(analys_id) != "vatten"
                    or (analys_id, scen_id, "osaker_data") in per_as_roll
                ):
                    continue
                mappar = list(rutor_per_scenario.get(scen_id, {}).values())
                if not mappar:
                    continue
                try:
                    osak_m = mark_osaker_data_mosaik(mosaiker[p_djup["id"]], mappar)
                except (LagerFel, OSError, ValueError) as exc:
                    varningar.append(
                        f"Osäkerhetsraster för {analys_id}/{scen_id} kunde inte byggas: {exc}"
                    )
                    continue
                if osak_m is None:
                    continue
                osak_id = f"{analys_id}.{scen_id}.osaker_data"
                mosaiker[osak_id] = osak_m
                p_osak = {
                    "id": osak_id,
                    "analys": analys_id,
                    "scenario": scen_id,
                    "roll": "osaker_data",
                    "typ": p_djup["typ"],
                    "primar": False,
                    "filer": [],
                    "ruta_ider": [],
                    "skillnad": False,
                    "troskel": 0.0,
                    "harledd": True,
                }
                poster.append(p_osak)
                per_as_roll[(analys_id, scen_id, "osaker_data")] = p_osak
        # Roller som frågan inte jämför får ändå en skillnad (efter minus före, cell för cell),
        # så att varje roll går att se som före, efter och skillnad.
        jamforda = {(p["analys"], p["roll"], p["scenario"]) for p in poster if p["skillnad"]}
        basposter = {
            (p["analys"], p["roll"]): p for p in poster if p["typ"] == "bas" and not p["skillnad"]
        }
        for p in [q for q in poster if q["typ"] == "scenario" and not q["skillnad"]]:
            bas = basposter.get((p["analys"], p["roll"]))
            if bas is None or (p["analys"], p["roll"], p["scenario"]) in jamforda:
                continue
            if (
                p["roll"] in KONTROLLROLLER
                or p["roll"] == "osaker_data"
                or bas["id"] not in mosaiker
                or p["id"] not in mosaiker
            ):
                continue
            diff = skillnad_mosaik(mosaiker[bas["id"]], mosaiker[p["id"]])
            if diff is None:
                continue
            nytt_id = f"skillnad.{p['analys']}.{p['roll']}.{p['scenario']}"
            mosaiker[nytt_id] = diff
            poster.append(
                {
                    "id": nytt_id,
                    "analys": p["analys"],
                    "scenario": p["scenario"],
                    "roll": p["roll"],
                    "typ": "skillnad",
                    "primar": False,
                    "filer": [],
                    "ruta_ider": [],
                    "skillnad": True,
                    "troskel": 1e-6,
                    "fore": bas["scenario"],
                    "efter": p["scenario"],
                    "harledd": True,
                }
            )
        # Gemensam skala per (analys, roll) så att bas och scenario går att jämföra.
        skalor: dict[tuple[str, str], tuple[float, float]] = {}
        for nyckel in {(p["analys"], p["roll"]) for p in poster if not p["skillnad"]}:
            if nyckel[1] == "osaker_data":
                skalor[nyckel] = (0.0, 2.0)
                continue
            ras = [
                mosaiker[p["id"]].raster
                for p in poster
                if (p["analys"], p["roll"]) == nyckel and not p["skillnad"] and p["id"] in mosaiker
            ]
            skalor[nyckel] = varde_intervall(ras)

        lager: list[dict[str, Any]] = []
        for p in poster:
            m = mosaiker.get(p["id"])
            if m is None:
                continue
            etikett, enhet = etikett_och_enhet(p["roll"])
            if p["skillnad"]:
                lo, hi = varde_intervall([m.raster])
                lo, hi = 0.0, max(abs(lo), abs(hi))
                namn = f"{etikett} · {_scen(p['efter'])} − {_scen(p['fore'])}"
            else:
                lo, hi = skalor[(p["analys"], p["roll"])]
                namn = f"{etikett} · {_scen(p['scenario'])}"
            farg = farg_for_roll(p["roll"], skillnad=p["skillnad"], lo=lo, hi=hi)
            # Byggnadernas tak är inte mark: maskas i markrastren (soltimmar, SVF, djup). Skillnaden
            # maskar fotavtrycket i före och efter, så att ett nytt hus inte syns som ändrad mark.
            tak: Any = None
            if rutor_per_scenario is not None and p["roll"] in MASKADE_ROLLER:
                scen = [p["fore"], p["efter"]] if p["skillnad"] else [p["scenario"]]
                try:
                    mappar = [
                        mapp for sid in scen for mapp in rutor_per_scenario.get(sid, {}).values()
                    ]
                    tak = tak_mask(m, mappar, takkalla_for_roll(p["roll"]))
                except (LagerFel, OSError, ValueError) as exc:
                    varningar.append(f"Takmasken för {p['id']} kunde inte byggas: {exc}")
            har_tak = tak is not None and bool(tak.any())
            vatten_mask: np.ndarray[Any, Any] | None = None
            if (
                doman_for.get(p["analys"]) == "vatten"
                and p["roll"] not in KONTROLLROLLER
                and p["roll"] != "osaker_data"
            ):
                scen_v = [p["fore"], p["efter"]] if p["skillnad"] else [p["scenario"]]
                if rutor_per_scenario is not None:
                    sedda_v: set[Path] = set()
                    v_mappar: list[Path] = []
                    for sid in scen_v:
                        for mapp in rutor_per_scenario.get(sid, {}).values():
                            ren = mapp.resolve()
                            if ren not in sedda_v:
                                sedda_v.add(ren)
                                v_mappar.append(mapp)
                else:
                    v_mappar = self._vatten_rutor_for_lager(k, s, scenarier=scen_v)
                if v_mappar:
                    try:
                        vatten_mask = self._vatten_mask_for_rutor(
                            v_mappar,
                            m.utbredning.som_dict(),
                            float(m.pixelstorlek_m),
                            (int(m.raster.shape[0]), int(m.raster.shape[1])),
                        )
                    except (LagerFel, OSError, ValueError) as exc:
                        varningar.append(
                            f"Vattenmasken för {p['id']} kunde inte byggas: {exc}"
                        )
            har_vatten = vatten_mask is not None and bool(vatten_mask.any())
            dold: Any = tak if har_tak else None
            if har_vatten:
                dold = vatten_mask if dold is None else (dold | vatten_mask)
            bild = rita_bild(
                m.raster,
                farg,
                lo=lo,
                hi=hi,
                troskel=float(p["troskel"]),
                dold=dold,
            )
            skriv_atomiskt_bytes(ut / f"{p['id']}.png", bild.png)
            png_tak = None
            if har_tak:
                med = rita_bild(
                    m.raster,
                    farg,
                    lo=lo,
                    hi=hi,
                    troskel=float(p["troskel"]),
                    dold=vatten_mask if har_vatten else None,
                )
                skriv_atomiskt_bytes(ut / f"{p['id']}.tak.png", med.png)
                png_tak = f"/api/korningar/{k.korning_id}/lager/{p['id']}.tak.png"
            _spara_npy_atomiskt(ut / f"{p['id']}.npy", m.raster)
            if tak is not None:
                _spara_npy_atomiskt(ut / f"{p['id']}.tak.npy", tak)
            faktor = bild.faktor
            if faktor > 1:
                varningar.append(
                    f"Förhandsvisningen av {p['id']} är nedsamplad {faktor} gånger; "
                    "GeoTIFF-filerna har full upplösning."
                )
            u = m.utbredning
            synlig = None
            if bild.synlig_px is not None:
                c0, r0, c1, r1 = bild.synlig_px
                cell = m.pixelstorlek_m * faktor
                synlig = {
                    "x_min": u.x_min + c0 * cell,
                    "x_max": min(u.x_max, u.x_min + c1 * cell),
                    "y_max": u.y_max - r0 * cell,
                    "y_min": max(u.y_min, u.y_max - r1 * cell),
                }
            lager.append(
                {
                    "id": p["id"],
                    "namn": namn,
                    "etikett": etikett,
                    "analys": p["analys"],
                    "scenario": p["scenario"],
                    "roll": p["roll"],
                    "typ": p["typ"],
                    "primar": p["primar"],
                    "doman": doman_for.get(p["analys"], ""),
                    "kontroll": p["roll"] in KONTROLLROLLER or p["roll"] == "osaker_data",
                    "harledd": bool(p.get("harledd")),
                    "enhet": enhet,
                    "farg": farg,
                    "skala": {"min": lo, "max": hi},
                    "teckenforklaring": teckenforklaring(farg, lo, hi, float(p["troskel"])),
                    "utbredning": m.utbredning.som_dict(),
                    "synlig_utbredning": synlig,
                    "pixelstorlek_m": m.pixelstorlek_m,
                    "bredd_px": bild.bredd_px,
                    "hojd_px": bild.hojd_px,
                    "nedsampling": faktor,
                    "png": f"/api/korningar/{k.korning_id}/lager/{p['id']}.png",
                    "png_med_tak": png_tak,
                    "tak_maskat": har_tak,
                    "tak_celler": int(tak.sum()) if tak is not None else 0,
                    "tak_yta_m2": (
                        float(tak.sum()) * m.pixelstorlek_m**2 if tak is not None else 0.0
                    ),
                    "geotiff": [
                        {"ruta": rid, "fil": f.name, "url": self._url_fil(k, f)}
                        for rid, f in zip(p["ruta_ider"], p["filer"], strict=True)
                    ],
                    **({"fore": p["fore"], "efter": p["efter"]} if p["skillnad"] else {}),
                }
            )
        ordning = {"bas": 0, "scenario": 1, "skillnad": 2}
        lager.sort(key=lambda x: (not x["primar"], x["analys"], ordning[x["typ"]], x["id"]))
        return lager, varningar

    def lager_png(self, korning_id: str, lager_id: str) -> bytes:
        k = self._hamta(korning_id)
        _kontrollera_id(lager_id, "lager-id")
        self.resultat(korning_id)  # ritar lagren första gången
        fil = k.mapp / "webb" / f"{lager_id}.png"
        if not fil.is_file():
            raise FlodenWebbFel(f"Okänt lager '{lager_id}'.", status_kod=404)
        return fil.read_bytes()

    def vektor(
        self,
        korning_id: str,
        scenario: str,
        slag: str,
        *,
        min_yta_m2: float | None = None,
        min_volym_m3: float | None = None,
        min_djup_m: float | None = None,
    ) -> dict[str, Any]:
        """Vektordata ur körningen för kartan: `sankor`, `flodesvagar` (ur sänkgrafen) eller `vsc`.

        Sänkgrafen byggs om för scenariots K1-ruta med samma markmodell och samma antaganden
        (takvatten, persistens) som lösaren fick, ur jobbets `run.json`; samma kod, inget nytt tal.
        Svaret sparas bredvid lagren och kräver samma behörighet som körningens övriga resultat.

        `flodesvagar` är avrinningsnätet (`sankgraf.avrinningsnat`); `min_yta_m2` är minsta
        tillrinning för ett stråk (förval 500). `sankor` slår ihop sänkor som fylls ihop;
        `min_volym_m3` (förval 1) och `min_djup_m` (förval 0,05) döljer småsänkor."""
        k = self._hamta(korning_id)
        yta = STANDARD_MIN_YTA_M2 if min_yta_m2 is None else float(min_yta_m2)
        vol = 1.0 if min_volym_m3 is None else float(min_volym_m3)
        djup = 0.05 if min_djup_m is None else float(min_djup_m)
        for namn, v in (("min_yta_m2", yta), ("min_volym_m3", vol), ("min_djup_m", djup)):
            if not (math.isfinite(v) and 0.0 <= v <= 1e7) or (namn == "min_yta_m2" and v <= 0.0):
                raise FlodenWebbFel(f"Parametern {namn} har ett ogiltigt värde.", status_kod=400)
        _kontrollera_id(scenario, "scenario")
        if slag not in analysvektor.SLAG:
            raise FlodenWebbFel(f"Okänt vektorlager '{slag}'.", status_kod=404)
        s = self._sammanstallning(k)
        if scenario not in s["scenarier"]:
            raise FlodenWebbFel(f"Okänt scenario '{scenario}'.", status_kod=404)
        suffix = {
            "flodesvagar": f".v4.{yta:g}",
            "sankor": f".v2.{vol:g}.{djup:g}",
        }.get(slag, "")
        cachefil = k.mapp / "webb" / f"vektor.{scenario}.{slag}{suffix}.json"
        las = self._las_for_nyckel(f"vektor:{k.korning_id}:{scenario}:{slag}")
        with las:
            if cachefil.is_file():
                cachad: dict[str, Any] = json.loads(cachefil.read_text(encoding="utf-8"))
                return cachad
            if slag == "vsc":
                fil = next(
                    (
                        self._jobbmapp(k, j) / "vsc.csv"
                        for j in s["jobb"]
                        if j["scenario"] == scenario and "vsc" in self._roller(k, j)
                    ),
                    None,
                )
                if fil is None or not fil.is_file():
                    raise FlodenWebbFel("Körningen har inga fasadpunkter med VSC.", status_kod=404)
                ut = analysvektor.vsc_geojson(fil)
            elif slag == "rannsten_flode":
                fil = next(
                    (
                        self._jobbmapp(k, j) / roller["rannsten_flode"]
                        for j in s["jobb"]
                        if j["scenario"] == scenario
                        and "rannsten_flode" in (roller := self._roller(k, j))
                    ),
                    None,
                )
                if fil is None or not fil.is_file():
                    raise FlodenWebbFel(
                        "Körningen har inget 1D-rännstenslager (underlaget saknar 3D-kantsten).",
                        status_kod=404,
                    )
                try:
                    ut = analysvektor.rannsten_flode_geojson(fil)
                except (OSError, ValueError) as exc:
                    raise FlodenWebbFel(
                        f"Kunde inte läsa 1D-rännstenslagret: {exc}", status_kod=500
                    ) from exc
            else:
                ut = self._sankgraf_vektor(k, s, scenario, slag, yta, vol, djup)
            ut = {"slag": slag, "scenario": scenario, "korning_id": korning_id, **ut}
            skriv_atomiskt_text(cachefil, json.dumps(ut, ensure_ascii=False) + "\n")
            return ut

    @staticmethod
    def _bestam_overlapp_m(mappar: Sequence[Path], geos: Sequence[Any]) -> float:
        """Rutöverlapp (m) ur `recept.json` eller rutgeometri (samma regel som `karna.inbyggda`)."""
        recept_varden: list[float] = []
        for mapp in mappar:
            recept = mapp / "recept.json"
            if not recept.is_file():
                continue
            try:
                data = json.loads(recept.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and "overlapp_m" in data:
                ov = data["overlapp_m"]
                if (
                    not isinstance(ov, bool)
                    and isinstance(ov, int | float)
                    and math.isfinite(float(ov))
                ):
                    if float(ov) < 0.0:
                        raise ValueError(f"Ogiltigt overlapp_m ({ov}) i {recept}.")
                    recept_varden.append(float(ov))
        if len(recept_varden) == len(mappar) and recept_varden:
            for ov in recept_varden[1:]:
                if not math.isclose(ov, recept_varden[0], rel_tol=0.0, abs_tol=1e-6):
                    unika = sorted(set(recept_varden))
                    raise ValueError(f"Oförenliga overlapp_m i rutornas recept.json: {unika}.")
            return recept_varden[0]

        kandidater: list[float] = []
        tol = 1e-6
        for i in range(len(geos)):
            ga = geos[i]
            for j in range(i + 1, len(geos)):
                gb = geos[j]
                if min(ga.y_max, gb.y_max) > max(ga.y_min, gb.y_min) + tol:
                    v, o = (ga, gb) if ga.x_min <= gb.x_min else (gb, ga)
                    if (
                        v.x_min < o.x_min - tol
                        and v.x_max >= o.x_min - tol
                        and v.x_max < o.x_max - tol
                    ):
                        kandidater.append(max(0.0, 0.5 * (v.x_max - o.x_min)))
                if min(ga.x_max, gb.x_max) > max(ga.x_min, gb.x_min) + tol:
                    s_geo, n_geo = (ga, gb) if ga.y_min <= gb.y_min else (gb, ga)
                    if (
                        s_geo.y_min < n_geo.y_min - tol
                        and s_geo.y_max >= n_geo.y_min - tol
                        and s_geo.y_max < n_geo.y_max - tol
                    ):
                        kandidater.append(max(0.0, 0.5 * (s_geo.y_max - n_geo.y_min)))
        if not kandidater:
            return 0.0
        for ov in kandidater[1:]:
            if not math.isclose(ov, kandidater[0], rel_tol=0.0, abs_tol=1e-6):
                unika_k = sorted(set(kandidater))
                raise ValueError(
                    f"Oförenliga rutöverlapp mellan angränsande K1-rutor: {unika_k}."
                )
        return kandidater[0]

    @classmethod
    def _bygg_flerruts_sankgraf(
        cls,
        mappar: Sequence[Path],
        *,
        persistens_faktor: float | None,
        takvatten: bool,
        takvatten_andel_ledning: float,
    ) -> Any:
        """Bygger sammanslagen sänkgraf över flera K1-rutor (samma regel som `karna.inbyggda`)."""
        from sankgraf.hierarki import bygg_sankgraf, sammanfoga_rutor
        from sankgraf.persistens import filtrera_persistens
        from sankgraf.takvatten import bygg_takvatten, las_takpolygoner
        from sankgraf.typer import (
            MARKSLAG_BYGGNAD,
            las_brytlinjer_fran_gpkg,
            las_oppningar_fran_gpkg,
        )
        from testsvit.k1_io import las_geotiff

        rut_data: list[tuple[Any, Any, Any, Any]] = []
        rec_lista: list[Any] = []
        har_rec = False
        geos: list[Any] = []
        brytlinjer: list[Any] = []
        oppningar: list[Any] = []
        sedda_bryt: set[Any] = set()
        sedda_opp: set[Any] = set()
        tak_per_id: dict[str, Any] = {}

        for mapp in mappar:
            mark_raw, geo = las_geotiff(mapp / "mark.tif")
            osak_raw, _ = las_geotiff(mapp / "osakerhet.tif")
            slag_raw, _ = las_geotiff(mapp / "markslag.tif")
            geos.append(geo)
            rut_data.append(
                (
                    geo,
                    np.asarray(mark_raw, dtype=np.float32),
                    np.asarray(osak_raw, dtype=np.float32),
                    np.asarray(slag_raw, dtype=np.uint8),
                )
            )
            rec_fil = mapp / "recipient.tif"
            if rec_fil.is_file():
                rec_raw, _ = las_geotiff(rec_fil)
                rec_lista.append(np.asarray(rec_raw, dtype=np.uint8) > 0)
                har_rec = True
            else:
                rec_lista.append(None)
            bryt_fil = mapp / "brytlinjer.gpkg"
            if bryt_fil.is_file():
                for b in las_brytlinjer_fran_gpkg(bryt_fil):
                    nyckel_b = (b.typ, b.hojd_m, tuple(b.koordinater), b.z_kron_rh2000)
                    if nyckel_b not in sedda_bryt:
                        sedda_bryt.add(nyckel_b)
                        brytlinjer.append(b)
            opp_fil = mapp / "oppningar.gpkg"
            if opp_fil.is_file():
                for o in las_oppningar_fran_gpkg(opp_fil):
                    nyckel_o = (o.typ, o.bredd_m, o.botten_rh2000, tuple(o.koordinater))
                    if nyckel_o not in sedda_opp:
                        sedda_opp.add(nyckel_o)
                        oppningar.append(o)
            if takvatten:
                bygg_fil = mapp / "byggnader.gpkg"
                if bygg_fil.is_file():
                    for tp in las_takpolygoner(bygg_fil):
                        tak_per_id.setdefault(tp.byggnad_id, tp)

        overlapp_m = cls._bestam_overlapp_m(mappar, geos)
        glob_geo, glob_mark, glob_osak, glob_slag = sammanfoga_rutor(
            rut_data, overlapp_m=overlapp_m
        )
        glob_rec: np.ndarray[Any, Any] | None = None
        if har_rec:
            rec_rutor = [
                (
                    g,
                    np.zeros_like(mz, dtype=np.float32),
                    np.zeros_like(oz, dtype=np.float32),
                    (
                        rm.astype(np.uint8)
                        if rm is not None
                        else np.zeros(mz.shape, dtype=np.uint8)
                    ),
                )
                for (g, mz, oz, _), rm in zip(rut_data, rec_lista, strict=True)
            ]
            _, _, _, glob_rec_u8 = sammanfoga_rutor(rec_rutor, overlapp_m=overlapp_m)
            glob_rec = np.asarray(glob_rec_u8 > 0, dtype=np.bool_)
        from karna.inbyggda import kontrollera_sankgraf_celler

        kontrollera_sankgraf_celler(int(glob_mark.shape[0] * glob_mark.shape[1]), len(mappar))
        if glob_rec is not None:
            graf = bygg_sankgraf(
                glob_mark,
                glob_osak,
                glob_slag,
                glob_geo,
                brytlinjer=brytlinjer,
                oppningar=oppningar,
                recipient_mask=glob_rec,
            )
        else:
            graf = bygg_sankgraf(
                glob_mark,
                glob_osak,
                glob_slag,
                glob_geo,
                brytlinjer=brytlinjer,
                oppningar=oppningar,
            )
        if persistens_faktor is not None:
            graf = filtrera_persistens(graf, faktor=persistens_faktor)
        if takvatten:
            takpolygoner = tuple(tak_per_id[bid] for bid in sorted(tak_per_id))
            oppning_mask = np.asarray(
                (glob_slag == MARKSLAG_BYGGNAD) & (graf.markslag != MARKSLAG_BYGGNAD),
                dtype=np.bool_,
            )
            tv = bygg_takvatten(
                graf.mark_z,
                graf.markslag,
                graf.geo,
                byggnader=takpolygoner,
                andel_ledning=takvatten_andel_ledning,
                oppning_mask=oppning_mask if np.any(oppning_mask) else None,
            )
            graf = replace(graf, takvatten=tv)
        return graf

    @classmethod
    def _ladda_avrinningsnat_underlag(
        cls,
        mappar: Sequence[Path],
        *,
        takvatten: bool,
        takvatten_andel_ledning: float,
    ) -> tuple[
        Any,
        np.ndarray[Any, Any],
        np.ndarray[Any, Any],
        np.ndarray[Any, Any] | None,
        list[Any],
    ]:
        """Läser höjd, markslag, brytlinjer, öppningar och ev. takvatten för flödesvägar."""
        glob_geo, eff_z, aktiv, extra, brytlinjer, _ = (
            cls._ladda_avrinningsnat_underlag_med_recipient(
                mappar,
                takvatten=takvatten,
                takvatten_andel_ledning=takvatten_andel_ledning,
            )
        )
        return glob_geo, eff_z, aktiv, extra, brytlinjer

    @classmethod
    def _ladda_avrinningsnat_underlag_med_recipient(
        cls,
        mappar: Sequence[Path],
        *,
        takvatten: bool,
        takvatten_andel_ledning: float,
    ) -> tuple[
        Any,
        np.ndarray[Any, Any],
        np.ndarray[Any, Any],
        np.ndarray[Any, Any] | None,
        list[Any],
        np.ndarray[Any, Any] | None,
    ]:
        """Läser höjd, markslag, brytlinjer, öppningar, ev. takvatten och recipientmask."""
        from karna.inbyggda import kontrollera_sankgraf_celler
        from sankgraf.hierarki import _applicera_oppningar, sammanfoga_rutor
        from sankgraf.takvatten import bygg_takvatten, las_takpolygoner
        from sankgraf.typer import (
            MARKSLAG_BYGGNAD,
            las_brytlinjer_fran_gpkg,
            las_oppningar_fran_gpkg,
        )
        from testsvit.k1_io import las_geotiff

        brytlinjer: list[Any] = []
        oppningar: list[Any] = []
        sedda_bryt: set[Any] = set()
        sedda_opp: set[Any] = set()
        tak_per_id: dict[str, Any] = {}
        glob_rec: np.ndarray[Any, Any] | None = None

        if len(mappar) == 1:
            mapp = mappar[0]
            mark_raw, glob_geo = las_geotiff(mapp / "mark.tif")
            slag_raw, _ = las_geotiff(mapp / "markslag.tif")
            glob_mark = np.asarray(mark_raw, dtype=np.float32)
            glob_slag = np.asarray(slag_raw, dtype=np.uint8)
            rec_fil = mapp / "recipient.tif"
            if rec_fil.is_file():
                rec_raw, _ = las_geotiff(rec_fil)
                glob_rec = np.asarray(rec_raw, dtype=np.uint8) > 0
            bryt_fil = mapp / "brytlinjer.gpkg"
            if bryt_fil.is_file():
                for b in las_brytlinjer_fran_gpkg(bryt_fil):
                    nyckel_b = (b.typ, b.hojd_m, tuple(b.koordinater), b.z_kron_rh2000)
                    if nyckel_b not in sedda_bryt:
                        sedda_bryt.add(nyckel_b)
                        brytlinjer.append(b)
            opp_fil = mapp / "oppningar.gpkg"
            if opp_fil.is_file():
                oppningar = list(las_oppningar_fran_gpkg(opp_fil))
            if takvatten:
                bygg_fil = mapp / "byggnader.gpkg"
                if bygg_fil.is_file():
                    for tp in las_takpolygoner(bygg_fil):
                        tak_per_id.setdefault(tp.byggnad_id, tp)
        else:
            rut_data: list[tuple[Any, Any, Any, Any]] = []
            rec_lista: list[Any] = []
            har_rec = False
            geos: list[Any] = []
            for mapp in mappar:
                mark_raw, geo = las_geotiff(mapp / "mark.tif")
                slag_raw, _ = las_geotiff(mapp / "markslag.tif")
                mark_f32 = np.asarray(mark_raw, dtype=np.float32)
                geos.append(geo)
                rut_data.append(
                    (
                        geo,
                        mark_f32,
                        np.zeros_like(mark_f32, dtype=np.float32),
                        np.asarray(slag_raw, dtype=np.uint8),
                    )
                )
                rec_fil = mapp / "recipient.tif"
                if rec_fil.is_file():
                    rec_raw, _ = las_geotiff(rec_fil)
                    rec_lista.append(np.asarray(rec_raw, dtype=np.uint8) > 0)
                    har_rec = True
                else:
                    rec_lista.append(None)
                bryt_fil = mapp / "brytlinjer.gpkg"
                if bryt_fil.is_file():
                    for b in las_brytlinjer_fran_gpkg(bryt_fil):
                        nyckel_b = (b.typ, b.hojd_m, tuple(b.koordinater), b.z_kron_rh2000)
                        if nyckel_b not in sedda_bryt:
                            sedda_bryt.add(nyckel_b)
                            brytlinjer.append(b)
                opp_fil = mapp / "oppningar.gpkg"
                if opp_fil.is_file():
                    for o in las_oppningar_fran_gpkg(opp_fil):
                        nyckel_o = (o.typ, o.bredd_m, o.botten_rh2000, tuple(o.koordinater))
                        if nyckel_o not in sedda_opp:
                            sedda_opp.add(nyckel_o)
                            oppningar.append(o)
                if takvatten:
                    bygg_fil = mapp / "byggnader.gpkg"
                    if bygg_fil.is_file():
                        for tp in las_takpolygoner(bygg_fil):
                            tak_per_id.setdefault(tp.byggnad_id, tp)
            overlapp_m = cls._bestam_overlapp_m(mappar, geos)
            glob_geo, glob_mark, _glob_osak, glob_slag = sammanfoga_rutor(
                rut_data, overlapp_m=overlapp_m
            )
            if har_rec:
                rec_rutor = [
                    (
                        g,
                        np.zeros_like(mz, dtype=np.float32),
                        np.zeros_like(oz, dtype=np.float32),
                        (
                            rm.astype(np.uint8)
                            if rm is not None
                            else np.zeros(mz.shape, dtype=np.uint8)
                        ),
                    )
                    for (g, mz, oz, _), rm in zip(rut_data, rec_lista, strict=True)
                ]
                _, _, _, glob_rec_u8 = sammanfoga_rutor(rec_rutor, overlapp_m=overlapp_m)
                glob_rec = np.asarray(glob_rec_u8 > 0, dtype=np.bool_)
            del _glob_osak, rut_data

        kontrollera_sankgraf_celler(int(glob_mark.shape[0] * glob_mark.shape[1]), len(mappar))
        eff_z, eff_slag = _applicera_oppningar(glob_mark, glob_slag, glob_geo, oppningar)
        aktiv = np.asarray(eff_slag != MARKSLAG_BYGGNAD, dtype=bool) & np.isfinite(eff_z)

        extra: np.ndarray[Any, Any] | None = None
        if takvatten:
            takpolygoner = tuple(tak_per_id[bid] for bid in sorted(tak_per_id))
            oppning_mask = np.asarray(
                (glob_slag == MARKSLAG_BYGGNAD) & (eff_slag != MARKSLAG_BYGGNAD),
                dtype=np.bool_,
            )
            tv = bygg_takvatten(
                eff_z,
                eff_slag,
                glob_geo,
                byggnader=takpolygoner,
                andel_ledning=takvatten_andel_ledning,
                oppning_mask=oppning_mask if np.any(oppning_mask) else None,
            )
            if not tv.tom:
                extra = np.asarray(tv.extra_area_m2, dtype=np.float64)
        return glob_geo, eff_z, aktiv, extra, brytlinjer, glob_rec

    @staticmethod
    def _spara_avrinningsnat_bas_atomiskt(
        mal: Path,
        *,
        z: np.ndarray[Any, Any],
        flow: np.ndarray[Any, Any],
        ordn: np.ndarray[Any, Any],
        a: np.ndarray[Any, Any],
        x_min: float,
        y_max: float,
        pixel_m: float,
    ) -> None:
        mal.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_namn = tempfile.mkstemp(prefix=f".{mal.name}.", suffix=".tmp", dir=mal.parent)
        tmp = Path(tmp_namn)
        try:
            with os.fdopen(fd, "wb") as fh:
                np.savez(
                    fh,
                    z=np.asarray(z, dtype=np.float32),
                    flow=np.asarray(flow, dtype=np.int32),
                    ordn=np.asarray(ordn, dtype=np.int32),
                    a=np.asarray(a, dtype=np.float64),
                    geo=np.asarray([float(x_min), float(y_max), float(pixel_m)], dtype=np.float64),
                )
            os.replace(tmp, mal)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    @staticmethod
    def _las_avrinningsnat_bas(
        mal: Path,
    ) -> tuple[
        np.ndarray[Any, Any],
        np.ndarray[Any, Any],
        np.ndarray[Any, Any],
        np.ndarray[Any, Any],
        float,
        float,
        float,
    ] | None:
        if not mal.is_file():
            return None
        try:
            with np.load(mal, allow_pickle=False) as d:
                z = np.asarray(d["z"], dtype=np.float32)
                flow = np.asarray(d["flow"], dtype=np.int32)
                ordn = np.asarray(d["ordn"], dtype=np.int32)
                a = np.asarray(d["a"], dtype=np.float64)
                geo = np.asarray(d["geo"], dtype=np.float64)
            if geo.size != 3 or z.ndim != 2 or flow.size != z.size or a.size != z.size:
                raise ValueError("Ogiltiga dimensioner i avrinningsnat-cache.")
            return z, flow, ordn, a, float(geo[0]), float(geo[1]), float(geo[2])
        except Exception:  # noqa: BLE001 - trasig cachefil rensas och räknas om rent
            mal.unlink(missing_ok=True)
            return None

    @classmethod
    def _berakna_sankgraf_vektor_fran_mappar(
        cls,
        mappar: Sequence[Path],
        *,
        slag: str,
        persistens_faktor: float | None,
        takvatten: bool,
        takvatten_andel_ledning: float,
        min_yta_m2: float,
        min_volym_m3: float,
        min_djup_m: float,
        bas_npz: Path | None = None,
    ) -> dict[str, Any]:
        """Bygger `sankor` eller `flodesvagar` ur K1-rutor (anropas direkt eller i barnprocess)."""
        if slag == "flodesvagar":
            from sankgraf.avrinningsnat import berakna_avrinningsfalt, strackor_fran_falt
            from sankgraf.typer import las_brytlinjer_fran_gpkg

            cachad = cls._las_avrinningsnat_bas(bas_npz) if bas_npz is not None else None
            if cachad is not None:
                z_arr, flow, ordn, a, x_min, y_max, pixel_m = cachad
                brytlinjer: list[Any] = []
                sedda_bryt: set[Any] = set()
                for mapp in mappar:
                    bryt_fil = mapp / "brytlinjer.gpkg"
                    if bryt_fil.is_file():
                        for b in las_brytlinjer_fran_gpkg(bryt_fil):
                            nyckel_b = (b.typ, b.hojd_m, tuple(b.koordinater), b.z_kron_rh2000)
                            if nyckel_b not in sedda_bryt:
                                sedda_bryt.add(nyckel_b)
                                brytlinjer.append(b)
            else:
                glob_geo, eff_z, aktiv, extra, brytlinjer, glob_rec = (
                    cls._ladda_avrinningsnat_underlag_med_recipient(
                        mappar,
                        takvatten=takvatten,
                        takvatten_andel_ledning=takvatten_andel_ledning,
                    )
                )
                pixel_m = float(glob_geo.pixelstorlek_x)
                x_min = float(glob_geo.x_min)
                y_max = float(glob_geo.y_max)
                z64 = np.asarray(eff_z, dtype=np.float64)
                if glob_rec is not None:
                    flow, ordn, a = berakna_avrinningsfalt(
                        z64,
                        aktiv,
                        extra,
                        pixel_m=pixel_m,
                        x_min=x_min,
                        y_max=y_max,
                        brytlinjer=brytlinjer,
                        recipient_mask=glob_rec,
                    )
                else:
                    flow, ordn, a = berakna_avrinningsfalt(
                        z64,
                        aktiv,
                        extra,
                        pixel_m=pixel_m,
                        x_min=x_min,
                        y_max=y_max,
                        brytlinjer=brytlinjer,
                    )
                z_arr = eff_z
                if bas_npz is not None:
                    cls._spara_avrinningsnat_bas_atomiskt(
                        bas_npz,
                        z=z_arr,
                        flow=flow,
                        ordn=ordn,
                        a=a,
                        x_min=x_min,
                        y_max=y_max,
                        pixel_m=pixel_m,
                    )
            vagar = strackor_fran_falt(
                z_arr,
                flow,
                ordn,
                a,
                x_min=x_min,
                y_max=y_max,
                pixel_m=pixel_m,
                min_yta_m2=min_yta_m2,
                brytlinjer=brytlinjer,
            )
            return analysvektor.flodesvagar_fran_strackor(vagar, min_yta_m2)

        from sankgraf.fyllning import kor_statisk_k1_mapp

        if len(mappar) == 1:
            graf, _ = kor_statisk_k1_mapp(
                mappar[0],
                regn_m=0.0,
                persistens_faktor=persistens_faktor,
                takvatten=takvatten,
                takvatten_andel_ledning=takvatten_andel_ledning,
            )
        else:
            graf = cls._bygg_flerruts_sankgraf(
                mappar,
                persistens_faktor=persistens_faktor,
                takvatten=takvatten,
                takvatten_andel_ledning=takvatten_andel_ledning,
            )
        return analysvektor.sankor_geojson(
            graf, min_volym_m3=min_volym_m3, min_djup_m=min_djup_m
        )

    def _sankgraf_vektor(
        self,
        k: Korning,
        s: dict[str, Any],
        scenario: str,
        slag: str,
        min_yta_m2: float,
        min_volym_m3: float,
        min_djup_m: float,
    ) -> dict[str, Any]:
        jobb = next(
            (
                j
                for j in s["jobb"]
                if j["scenario"] == scenario
                and str(j["losare"]) in ("vatten.statisk_fyllning", "vatten.dynamik")
            ),
            None,
        )
        if jobb is None:
            raise FlodenWebbFel(
                "Körningen har ingen vattenberäkning för scenariot, så det finns ingen sänkgraf.",
                status_kod=404,
            )
        rutor, varning = self._scenariorutor(k, s)
        scen_rutor = (rutor or {}).get(scenario, {})
        run_fil = self._jobbmapp(k, jobb) / "run.json"
        try:
            run_data = json.loads(run_fil.read_text(encoding="utf-8"))
            if not isinstance(run_data, dict):
                raise TypeError("run.json är inte ett JSON-objekt")
            par_raw = run_data["parametrar"]
            if not isinstance(par_raw, dict):
                raise TypeError("parametrar i run.json är inte ett JSON-objekt")
            par = dict(par_raw)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            _logg.warning(
                "run.json saknas eller går inte att läsa i _sankgraf_vektor för körning %s: %s",
                k.korning_id,
                exc,
            )
            raise FlodenWebbFel(
                "Körningens manifest (run.json) saknas eller kan inte läsas "
                "för sänkor och flödesvägar.",
                status_kod=409,
            ) from exc
        indata_raw = run_data.get("indata", [])
        indata_lista = indata_raw if isinstance(indata_raw, list) else []
        ruta_ids = [
            str(p["fil"])
            for p in indata_lista
            if isinstance(p, dict)
            and isinstance(p.get("roll"), str)
            and p["roll"].startswith("ruta:")
            and isinstance(p.get("fil"), str)
        ]
        if ruta_ids and all(rid in scen_rutor for rid in ruta_ids):
            mappar = [scen_rutor[rid] for rid in sorted(set(ruta_ids))]
        else:
            mappar = [m for _, m in sorted(scen_rutor.items())]
        if not mappar:
            raise FlodenWebbFel(
                varning or "Scenariot saknar K1-rutor för sänkor och flödesvägar.",
                status_kod=409,
            )
        persistens_faktor = par.get("persistens_faktor")
        takvatten = bool(par.get("takvatten", True))
        takvatten_andel_ledning = float(par.get("takvatten_andel_ledning", 0.0))
        bas_npz = k.mapp / "webb" / f"avrinningsnat.{scenario}.v3.npz"

        # Snabbväg: när avrinningsfältet redan är beräknat och cachat räcker en lätt tröskling.
        if slag == "flodesvagar" and bas_npz.is_file():
            try:
                return self._berakna_sankgraf_vektor_fran_mappar(
                    mappar,
                    slag=slag,
                    persistens_faktor=persistens_faktor,
                    takvatten=takvatten,
                    takvatten_andel_ledning=takvatten_andel_ledning,
                    min_yta_m2=min_yta_m2,
                    min_volym_m3=min_volym_m3,
                    min_djup_m=min_djup_m,
                    bas_npz=bas_npz,
                )
            except Exception as exc:  # ett tydligt fel i stället för ett tyst tomt lager
                raise FlodenWebbFel(
                    f"Flödesvägarna kunde inte byggas: {exc}", status_kod=409
                ) from exc

        if self.exekutor_lage == "process":
            webbmapp = k.mapp / "webb"
            webbmapp.mkdir(parents=True, exist_ok=True)
            fd, tmp_ut = tempfile.mkstemp(
                prefix=f".vektor_ut_{scenario}_{slag}_", suffix=".json", dir=str(webbmapp)
            )
            os.close(fd)
            ut_fil = Path(tmp_ut)
            ut_fil.unlink(missing_ok=True)
            try:
                kor_vektor_i_barnprocess(
                    slag=slag,
                    mappar=mappar,
                    persistens_faktor=persistens_faktor,
                    takvatten=takvatten,
                    takvatten_andel_ledning=takvatten_andel_ledning,
                    min_yta_m2=min_yta_m2,
                    min_volym_m3=min_volym_m3,
                    min_djup_m=min_djup_m,
                    ut_json=ut_fil,
                    bas_npz=bas_npz if slag == "flodesvagar" else None,
                    max_ram_mb=self._effektiv_jobb_max_ram_mb(),
                    max_tid_s=self.jobb_max_tid_s,
                    hanterare=self._subproc,
                )
                ut_data: dict[str, Any] = json.loads(ut_fil.read_text(encoding="utf-8"))
                return ut_data
            except (SubprocMinneFel, SubprocTimeoutFel, SubprocAvbrutenFel) as exc:
                raise FlodenWebbFel(str(exc), status_kod=503) from exc
            except SubprocFel as exc:
                raise FlodenWebbFel(
                    f"Sänkgrafen kunde inte byggas: {exc}", status_kod=409
                ) from exc
            except (OSError, ValueError) as exc:
                raise FlodenWebbFel(
                    f"Vektorlagret kunde inte läsas från barnprocessen: {exc}", status_kod=500
                ) from exc
            finally:
                ut_fil.unlink(missing_ok=True)

        try:
            return self._berakna_sankgraf_vektor_fran_mappar(
                mappar,
                slag=slag,
                persistens_faktor=persistens_faktor,
                takvatten=takvatten,
                takvatten_andel_ledning=takvatten_andel_ledning,
                min_yta_m2=min_yta_m2,
                min_volym_m3=min_volym_m3,
                min_djup_m=min_djup_m,
                bas_npz=bas_npz if slag == "flodesvagar" else None,
            )
        except Exception as exc:  # ett tydligt fel i stället för ett tyst tomt lager
            raise FlodenWebbFel(f"Sänkgrafen kunde inte byggas: {exc}", status_kod=409) from exc

    # Byggnader, antaganden och avläsning --------------------------------------------------

    def _fil_for_korning(self, k: Korning) -> Path:
        """Frågefilen för en körning: först via `k.ref`, annars direkt via `k.fraga_fil`."""
        try:
            return self._fil_for(k.ref)
        except FlodenWebbFel:
            p = Path(k.fraga_fil)
            if not p.is_absolute():
                p = self.rot / p
            if p.is_file():
                return p
            raise

    def _scenariorutor(
        self, k: Korning, s: dict[str, Any]
    ) -> tuple[dict[str, dict[str, Path]] | None, str | None]:
        """K1-rutornas kataloger per scenario (kärnans materialisering ur cachen).

        Stämmer inte scenariots nyckel med den som körningen fick (frågefilen eller indata har
        ändrats sedan dess) returneras inget, så att byggnader och tak aldrig kommer från en annan
        värld än resultatet."""
        try:
            fraga = las_fraga(self._fil_for_korning(k))
            ut: dict[str, dict[str, Path]] = {}
            for sid, spec in fraga.scenarier.items():
                sc = materialisera_scenario(spec, self.cache())
                kand = s["scenarier"].get(sid)
                if kand is not None and kand["nyckel"] != sc.nyckel:
                    return None, (
                        "Frågefilen eller dess indata har ändrats sedan körningen: byggnadslagret "
                        "och takmaskerna visas inte. Kör frågan igen."
                    )
                ut[sid] = {r.ruta_id: Path(r.mapp) for r in sc.rutor}
            return ut, None
        except (FlodenWebbFel, *_FRAGEFEL, OSError) as exc:
            return None, f"Byggnadslagret och takmaskerna kunde inte läsas: {exc}"

    def _byggnader(
        self, k: Korning, s: dict[str, Any], lager: list[dict[str, Any]]
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Byggnadsfotavtryck per scenario ur K1 v2-rutornas byggnadsregister (`byggnader.gpkg`).

        Bara byggnader i rutor som ligger i lagrens utsträckning. `status` jämför med första
        scenariot: `ny`, `andrad` (annan takhöjd) eller `oforandrad`."""
        if not lager:
            return None, None
        cachefil = k.mapp / "webb" / "byggnader.json"
        with self._las_for_korning(k.korning_id):
            if cachefil.is_file():
                d = json.loads(cachefil.read_text(encoding="utf-8"))
                if d.get("version") == LAGER_VERSION:
                    return d["byggnader"], d.get("varning")
            rutor, varning = self._scenariorutor(k, s)
            if rutor is None:
                return None, varning
            x0 = min(la["utbredning"]["x_min"] for la in lager)
            y0 = min(la["utbredning"]["y_min"] for la in lager)
            x1 = max(la["utbredning"]["x_max"] for la in lager)
            y1 = max(la["utbredning"]["y_max"] for la in lager)
            ordning = list(s["scenarier"])
            per_scen: dict[str, dict[str, dict[str, Any]]] = {}
            try:
                for sid in ordning:
                    poster: dict[str, dict[str, Any]] = {}
                    for mapp in rutor.get(sid, {}).values():
                        for b in las_byggnader(mapp):
                            xs = [p[0] for p in b.polygon]
                            ys = [p[1] for p in b.polygon]
                            if max(xs) < x0 or min(xs) > x1 or max(ys) < y0 or min(ys) > y1:
                                continue
                            poster[b.byggnad_id] = {
                                "id": b.byggnad_id,
                                "ring": [[float(x), float(y)] for x, y in b.polygon],
                                "hal": [[[float(x), float(y)] for x, y in r] for r in b.hal],
                                "hojd_m": float(b.hojd_m),
                                "takhojd_rh2000": float(b.takhojd_rh2000),
                                "hojdkalla": b.hojdkalla,
                            }
                    per_scen[sid] = poster
            except (GeometriFel, OSError, ValueError) as exc:
                return None, f"Byggnadsregistret kunde inte läsas: {exc}"
            bas_id = ordning[0]
            bas = per_scen.get(bas_id, {})
            ut: dict[str, Any] = {"bas": bas_id, "scenarier": {}}
            for sid in ordning:
                lista: list[dict[str, Any]] = []
                for bid, post in sorted(per_scen[sid].items()):
                    if sid == bas_id:
                        status = "oforandrad"
                    elif bid not in bas:
                        status = "ny"
                    elif abs(bas[bid]["takhojd_rh2000"] - post["takhojd_rh2000"]) > 1e-6:
                        status = "andrad"
                    else:
                        status = "oforandrad"
                    lista.append({**post, "status": status})
                ut["scenarier"][sid] = lista
            skriv_atomiskt_text(
                cachefil,
                json.dumps(
                    {"version": LAGER_VERSION, "byggnader": ut, "varning": None}, ensure_ascii=False
                )
                + "\n",
            )
            return ut, None

    def _antaganden(self, k: Korning, s: dict[str, Any]) -> dict[str, Any]:
        """Regnkälla och parametrar per analys, rakt ur jobbens K0-manifest (`run.json`).

        Webben räknar inget: `regn_mm` och källan är det lösaren skrev. Samma parametrar i flera
        jobb ger en post."""
        regn: list[dict[str, Any]] = []
        analyser: list[dict[str, Any]] = []
        vatten: list[dict[str, Any]] = []
        sedda: set[str] = set()
        for j in s["jobb"]:
            if j["analys"] in sedda:
                continue
            sedda.add(j["analys"])
            try:
                m = json.loads((self._jobbmapp(k, j) / "run.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(m, dict):
                _logg.warning(
                    "run.json har ogiltigt format i _antaganden för körning %s (%s/%s)",
                    k.korning_id,
                    j.get("analys"),
                    j.get("scenario"),
                )
                continue
            par_raw = m.get("parametrar")
            mv_raw = m.get("matvarden")
            par: dict[str, Any] = dict(par_raw) if isinstance(par_raw, dict) else {}
            mv: dict[str, Any] = dict(mv_raw) if isinstance(mv_raw, dict) else {}
            enkla = {
                n: v
                for n, v in par.items()
                if n not in ("nyckel", "losare_version")
                and not isinstance(v, dict | list)
                and not n.startswith("idf_")
            }
            analyser.append(
                {
                    "analys": j["analys"],
                    "losare": j["losare"],
                    "version": j["version"],
                    "kodversion": m.get("kodversion"),
                    "parametrar": enkla,
                }
            )
            if "idf_kalla" in par:
                regn.append(
                    {
                        "analys": j["analys"],
                        "kalla": par["idf_kalla"],
                        "rapport": par.get("idf_rapport"),
                        "tabell": par.get("idf_tabell"),
                        "url": par.get("idf_url"),
                        "aterkomsttid_ar": par.get("aterkomsttid_ar"),
                        "varaktighet_min": par.get("varaktighet_min"),
                        "regntyp": par.get("regntyp"),
                        "klimatfaktor": par.get("idf_klimatfaktor"),
                        "klimatfaktor_ingar_i_tabell": par.get("idf_klimatfaktor_ingar_i_tabell"),
                        "regn_mm": mv.get("regn_mm"),
                        "sha256": par.get("idf_sha256"),
                    }
                )
            elif "regn_mm" in par:
                regn_post: dict[str, Any] = {
                    "analys": j["analys"],
                    "kalla": None,
                    "regn_mm": par["regn_mm"],
                    "klimatfaktor": None,
                }
                if par.get("varaktighet_min") is not None:
                    regn_post["varaktighet_min"] = par.get("varaktighet_min")
                regn.append(regn_post)
            if "takvatten_antagande" in mv or "avtappning_antagande" in mv:
                vatten.append(
                    {
                        "analys": j["analys"],
                        "takvatten": mv.get("takvatten"),
                        "takvatten_text": mv.get("takvatten_antagande"),
                        "avtappning_mm_h": mv.get("avtappning_mm_h"),
                        "avtappning_kalla": mv.get("avtappning_kalla"),
                        "avtappning_text": mv.get("avtappning_antagande"),
                    }
                )
        return {"regn": regn, "analyser": analyser, "vatten": vatten}

    def avlasning(self, korning_id: str, lager_id: str, e: float, n: float) -> dict[str, Any]:
        """Värdena i punkten (e, n) i alla lager för samma analys och roll som `lager_id`.

        Läser cellen ur de rasterlager som ritats (samma celler som syns); inget räknas om. `tak`
        är sant när cellen är en byggnads fotavtryck."""
        k = self._hamta(korning_id)
        _kontrollera_id(lager_id, "lager-id")
        lager = self.resultat(korning_id)["lager"]
        valt = next((la for la in lager if la["id"] == lager_id), None)
        if valt is None:
            raise FlodenWebbFel(f"Okänt lager '{lager_id}'.", status_kod=404)
        osaker_per_as: dict[tuple[str, str], dict[str, Any]] = {
            (str(la["analys"]), str(la["scenario"])): la
            for la in lager
            if la.get("roll") == "osaker_data" and la.get("typ") != "skillnad"
        }
        rader: list[dict[str, Any]] = []
        for la in lager:
            if la["analys"] != valt["analys"] or la["roll"] != valt["roll"]:
                continue
            u = la["utbredning"]
            px = la["pixelstorlek_m"]
            kol, rad = int((e - u["x_min"]) // px), int((u["y_max"] - n) // px)
            inom = u["x_min"] <= e < u["x_max"] and u["y_min"] < n <= u["y_max"]
            varde: float | None = None
            tak = False
            osaker_klass = 0
            if inom:
                arr = np.load(k.mapp / "webb" / f"{la['id']}.npy", mmap_mode="r")
                if 0 <= rad < arr.shape[0] and 0 <= kol < arr.shape[1]:
                    v = float(arr[rad, kol])
                    varde = v if np.isfinite(v) else None
                    takfil = k.mapp / "webb" / f"{la['id']}.tak.npy"
                    if takfil.is_file():
                        tak = bool(np.load(takfil, mmap_mode="r")[rad, kol])
                osak_kandidater: list[dict[str, Any]] = []
                if la.get("roll") == "osaker_data":
                    osak_kandidater.append(la)
                elif la.get("typ") == "skillnad":
                    for sc_namn in (la.get("fore"), la.get("efter"), la.get("scenario")):
                        if sc_namn:
                            cand = osaker_per_as.get((str(la["analys"]), str(sc_namn)))
                            if cand is not None and cand not in osak_kandidater:
                                osak_kandidater.append(cand)
                else:
                    cand = osaker_per_as.get((str(la["analys"]), str(la["scenario"])))
                    if cand is not None:
                        osak_kandidater.append(cand)
                for la_osak in osak_kandidater:
                    ou = la_osak["utbredning"]
                    opx = la_osak["pixelstorlek_m"]
                    if ou["x_min"] <= e < ou["x_max"] and ou["y_min"] < n <= ou["y_max"]:
                        okol = int((e - ou["x_min"]) // opx)
                        orad = int((ou["y_max"] - n) // opx)
                        oarr = np.load(k.mapp / "webb" / f"{la_osak['id']}.npy", mmap_mode="r")
                        if 0 <= orad < oarr.shape[0] and 0 <= okol < oarr.shape[1]:
                            ov = float(oarr[orad, okol])
                            if np.isfinite(ov) and round(ov) >= 1:
                                osaker_klass = max(osaker_klass, int(round(ov)))
            rad_post: dict[str, Any] = {
                "lager_id": la["id"],
                "namn": la["namn"],
                "typ": la["typ"],
                "scenario": la["scenario"],
                "enhet": la["enhet"],
                "etikett": la["etikett"],
                "varde": varde,
                "tak": tak,
                "inom": inom,
                "kalla": self._cellkalla(k, la, e, n) if inom else None,
            }
            if osaker_klass >= 2:
                rad_post["osaker_klass"] = 2
                rad_post["osaker_text"] = "Saknar höjddata (osäker cell)"
            elif osaker_klass == 1:
                rad_post["osaker_klass"] = 1
                rad_post["osaker_text"] = "Påverkad av närliggande höjdlucka"
            rader.append(rad_post)
        ordning = {"bas": 0, "scenario": 1, "skillnad": 2}
        rader.sort(key=lambda x: (ordning[x["typ"]], x["lager_id"]))
        return {"e": e, "n": n, "analys": valt["analys"], "roll": valt["roll"], "varden": rader}

    def sanka(
        self, korning_id: str, e: float, n: float, scenario: str | None = None
    ) -> dict[str, Any]:
        """Den sammanhängande vattenytan i (e, n) ur körningens största vattendjup (`max_djup`).

        Vattenyta = celler med djup över 2 cm som hänger ihop (4-grannar) med cellen i punkten.
        Ger per läge (före, efter) största och medeldjup, våt yta (m²) och volym (summa djup
        gånger cellyta, m³), och skillnaden efter minus före. Läser bara de ritade lagren."""
        from scipy import ndimage

        k = self._hamta(korning_id)
        if scenario is not None:
            _kontrollera_id(scenario, "scenario")
        lager = [
            la
            for la in self.resultat(korning_id)["lager"]
            if la["roll"] == "max_djup" and la["typ"] in ("bas", "scenario")
        ]
        if not lager:
            raise FlodenWebbFel("Körningen har inget lager med största vattendjup.", status_kod=404)
        lager.sort(key=lambda la: (la["typ"] != "bas", la["id"]))
        rader: list[dict[str, Any]] = []
        for la in lager:
            u, px = la["utbredning"], float(la["pixelstorlek_m"])
            kol, rad = int((e - u["x_min"]) // px), int((u["y_max"] - n) // px)
            rad_ut: dict[str, Any] = {
                "lager_id": la["id"],
                "scenario": la["scenario"],
                "typ": la["typ"],
                "vatt": False,
            }
            arr = np.load(k.mapp / "webb" / f"{la['id']}.npy", mmap_mode="r")
            if 0 <= rad < arr.shape[0] and 0 <= kol < arr.shape[1]:
                d = np.nan_to_num(np.asarray(arr, dtype=np.float64), nan=0.0)
                if d[rad, kol] > VAT_YTA_M:
                    etik, _ = ndimage.label(d > VAT_YTA_M)
                    yta = etik == etik[rad, kol]
                    dj = d[yta]
                    rad_ut.update(
                        vatt=True,
                        max_djup_m=float(dj.max()),
                        medel_djup_m=float(dj.mean()),
                        vat_yta_m2=float(dj.size * px * px),
                        volym_m3=float(dj.sum() * px * px),
                    )
            rader.append(rad_ut)
        fore = next((r for r in rader if r["typ"] == "bas"), None)
        efter = next((r for r in rader if r["typ"] == "scenario"), None)
        skillnad: dict[str, float] | None = None
        if fore and efter:
            f = {m: fore.get(m, 0.0) for m in _SANKMATT}
            g = {m: efter.get(m, 0.0) for m in _SANKMATT}
            skillnad = {m: g[m] - f[m] for m in _SANKMATT}
        return {"e": e, "n": n, "grans_m": VAT_YTA_M, "lagen": rader, "skillnad": skillnad}

    def _cellkalla(
        self, k: Korning, la: dict[str, Any], e: float, n: float
    ) -> dict[str, Any] | None:
        """Vilken GeoTIFF i resultatet (och vilken cell) som ger värdet i (e, n): belägget.

        Där rutor överlappar gäller samma regel som när lagret lades ihop (`sammanfoga`): rutan där
        punkten ligger djupast inne. Filens sha256 tas ur jobbets `run.json` (K0) när den finns där,
        annars räknas den."""
        basta: tuple[float, dict[str, Any]] | None = None
        for g in la["geotiff"]:
            rel = str(g["url"]).split("/fil/", 1)[1]
            fil = k.utmapp / rel
            try:
                with rasterio.open(fil) as ds:
                    b = ds.bounds
                    px = float(ds.transform.a)
            except (OSError, rasterio.errors.RasterioError):
                continue
            inne = min(e - b.left, b.right - e, n - b.bottom, b.top - n)
            if inne < 0 or (basta is not None and inne <= basta[0]):
                continue
            basta = (
                inne,
                {
                    "fil": rel,
                    "ruta": g["ruta"],
                    "fil_sha256": self._fil_sha256(fil),
                    "cell": {
                        "e_mitt": b.left + (int((e - b.left) // px) + 0.5) * px,
                        "n_mitt": b.top - (int((b.top - n) // px) + 0.5) * px,
                        "storlek_m": px,
                    },
                },
            )
        return None if basta is None else basta[1]

    @staticmethod
    def _fil_sha256(fil: Path) -> str:
        """sha256 för en resultatfil: ur K0-manifestet bredvid den, annars räknad."""
        run = fil.parent / "run.json"
        try:
            m = json.loads(run.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            m = None
        if isinstance(m, dict):
            utdata = m.get("utdata")
            if isinstance(utdata, list):
                for p in utdata:
                    if isinstance(p, dict) and p.get("fil") == fil.name and p.get("sha256"):
                        return str(p["sha256"])
        return sha256_fil(fil)

    def _osaker_data_for_lager(
        self,
        k: Korning,
        lager: Sequence[Mapping[str, Any]],
        la: Mapping[str, Any],
        mal_form: tuple[int, ...],
    ) -> np.ndarray[Any, Any] | None:
        """Hämtar matchande `osaker_data`-mask (uint8: 0/1/2) när minst 1 osäker cell finns."""
        if la.get("roll") == "osaker_data":
            return None
        analys = str(la.get("analys") or "")
        if not analys:
            return None
        scenarier: list[str] = []
        if la.get("typ") == "skillnad":
            for nyckel in ("fore", "efter", "scenario"):
                val = la.get(nyckel)
                if val and str(val) not in scenarier:
                    scenarier.append(str(val))
        else:
            val = la.get("scenario")
            if val:
                scenarier.append(str(val))
        komb: np.ndarray[Any, Any] | None = None
        for sc in scenarier:
            osak_la = next(
                (
                    x
                    for x in lager
                    if x.get("roll") == "osaker_data"
                    and x.get("typ") != "skillnad"
                    and str(x.get("analys") or "") == analys
                    and str(x.get("scenario") or "") == sc
                ),
                None,
            )
            if osak_la is None:
                continue
            fil = k.mapp / "webb" / f"{osak_la['id']}.npy"
            if not fil.is_file():
                continue
            arr = np.load(fil)
            if arr.shape != mal_form:
                continue
            arr_u8 = np.where(np.isfinite(arr), np.clip(np.rint(arr), 0, 2), 0).astype(np.uint8)
            komb = arr_u8 if komb is None else np.maximum(komb, arr_u8)
        if komb is None or not bool(np.any(komb > 0)):
            return None
        return komb

    def lager_raster(self, korning_id: str, lager_id: str) -> dict[str, Any]:
        """Lagrets raster (rad 0 = norr, NaN där värde saknas), utbredning, cellstorlek, takmask
        och valfri `osaker_data`-mask (uint8: 0/1/2).

        Samma raster som visas i kartan; inget räknas om."""
        k = self._hamta(korning_id)
        _kontrollera_id(lager_id, "lager-id")
        lager = self.resultat(korning_id)["lager"]
        la = next((x for x in lager if x["id"] == lager_id), None)
        if la is None:
            raise FlodenWebbFel(f"Okänt lager '{lager_id}'.", status_kod=404)
        takfil = k.mapp / "webb" / f"{lager_id}.tak.npy"
        raster = np.load(k.mapp / "webb" / f"{lager_id}.npy")
        return {
            "lager": la,
            "raster": raster,
            "tak": np.load(takfil) if takfil.is_file() else None,
            "osaker_data": self._osaker_data_for_lager(k, lager, la, raster.shape),
        }

    def _projektomrade_polygon(
        self, k: Korning, projekt_override: str | None = None
    ) -> Polygon | None:
        """Projektets avgränsning som Shapely-polygon (`avgransning_polygon_3011`, eller
        `avgransning_3011` som rektangel), eller `None` när projektet saknar avgränsning."""
        pid_mal = projekt_override or k.projekt_id
        if not pid_mal or self.projektrot is None or not self.projektrot.is_dir():
            return None
        for fil in sorted(self.projektrot.glob("*/projekt.json")):
            try:
                d = json.loads(fil.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(d, dict):
                continue
            pid = d.get("register_id") or d.get("projekt_id")
            if pid != pid_mal:
                continue
            poly = avgr.fran_projekt(d)
            if poly is not None:
                return poly
            box_raw = d.get("avgransning_3011")
            if isinstance(box_raw, list | tuple) and len(box_raw) == 4:
                try:
                    x0, y0, x1, y1 = (float(c) for c in box_raw)
                except (TypeError, ValueError):
                    return None
                if all(math.isfinite(c) for c in (x0, y0, x1, y1)) and x1 > x0 and y1 > y0:
                    return box(x0, y0, x1, y1)
            return None
        return None

    @staticmethod
    def _validera_troskel(min_djup_m: float, mask_lage: str) -> tuple[float, int, str]:
        """Validerar tröskeldjup (`0.02–5.00 m`) och visningsläge (`klasser` | `varningsmask`)."""
        if (
            isinstance(min_djup_m, bool)
            or not isinstance(min_djup_m, int | float)
            or not math.isfinite(float(min_djup_m))
        ):
            raise FlodenWebbFel(
                "Parametern 'min_djup_m' måste vara ett ändligt tal i "
                f"[{VATTEN_TROSKEL_MIN_M:.2f}, {VATTEN_TROSKEL_MAX_M:.2f}] m.",
                status_kod=400,
            )
        val = float(min_djup_m)
        if val < VATTEN_TROSKEL_MIN_M - 1e-9 or val > VATTEN_TROSKEL_MAX_M + 1e-9:
            raise FlodenWebbFel(
                f"Parametern 'min_djup_m' måste ligga i [{VATTEN_TROSKEL_MIN_M:.2f}, "
                f"{VATTEN_TROSKEL_MAX_M:.2f}] m, fick {val:g}.",
                status_kod=400,
            )
        mm = max(
            round(VATTEN_TROSKEL_MIN_M * 1000.0),
            min(round(VATTEN_TROSKEL_MAX_M * 1000.0), round(val * 1000.0)),
        )
        if not isinstance(mask_lage, str) or mask_lage not in VATTEN_MASK_LAGEN:
            raise FlodenWebbFel(
                f"Parametern 'mask_lage' måste vara 'klasser' eller 'varningsmask', "
                f"fick {mask_lage!r}.",
                status_kod=400,
            )
        return mm / 1000.0, int(mm), mask_lage

    def _las_max_djup_for_troskel(
        self, k: Korning, s: dict[str, Any], scenario: str
    ) -> tuple[str, str, Mosaik, np.ndarray[Any, Any] | None, list[Path]]:
        """Läser fullupplöst `float32` `max_djup.tif` och takmask direkt för tröskelanalys."""
        sid_in = _kontrollera_id(scenario, "scenario")
        scenarioordning = list(s.get("scenarier", {}))
        fore_set = {str(jf["fore"]) for jf in s.get("jamforelser", [])}
        efter_set = {str(jf["efter"]) for jf in s.get("jamforelser", [])}

        grupper: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for j in s.get("jobb", []):
            grupper[(str(j["analys"]), str(j["scenario"]))].append(j)

        kandidater: list[tuple[str, str, str, list[Path]]] = []
        for (analys_id, scen_id), jobb in grupper.items():
            roller: dict[str, str] = {}
            for j_kand in jobb:
                roller = self._roller(k, j_kand)
                if roller:
                    break
            filnamn = roller.get("max_djup")
            if not filnamn or not filnamn.lower().endswith((".tif", ".tiff")):
                continue
            filer = [self._jobbmapp(k, j) / filnamn for j in jobb]
            if not all(f.is_file() for f in filer):
                continue
            if scen_id in efter_set:
                typ = "scenario"
            elif scen_id in fore_set or (scenarioordning and scen_id == scenarioordning[0]):
                typ = "bas"
            else:
                typ = "scenario"
            kandidater.append((analys_id, scen_id, typ, filer))

        if not kandidater:
            raise FlodenWebbFel(
                "Körningen saknar raster för största vattendjup (max_djup.tif).",
                status_kod=404,
            )

        vald: tuple[str, str, str, list[Path]] | None = None
        if sid_in == "fore":
            vald = next((c for c in kandidater if c[1] == "fore"), None) or next(
                (c for c in kandidater if c[2] == "bas"), None
            )
        elif sid_in == "efter":
            vald = next((c for c in kandidater if c[1] == "efter"), None) or next(
                (c for c in kandidater if c[2] == "scenario"), None
            )
        else:
            vald = next((c for c in kandidater if c[1] == sid_in), None)

        if vald is None:
            raise FlodenWebbFel(
                f"Körningen saknar max_djup.tif för scenario '{sid_in}'.",
                status_kod=404,
            )
        analys_id, faktiskt_sid, _, filer = vald
        lager_id = f"{analys_id}.{faktiskt_sid}.max_djup"
        try:
            mosaik = sammanfoga(filer)
        except (LagerFel, OSError, ValueError) as exc:
            raise FlodenWebbFel(
                f"Kunde inte läsa fullupplöst max_djup.tif för '{lager_id}': {exc}",
                status_kod=500,
            ) from exc

        rutor_per_scenario, _ = self._scenariorutor(k, s)
        mappar = list((rutor_per_scenario or {}).get(faktiskt_sid, {}).values())
        tak: np.ndarray[Any, Any] | None = None
        if mappar:
            try:
                tak = tak_mask(mosaik, mappar, takkalla_for_roll("max_djup"))
            except (LagerFel, OSError, ValueError):
                tak = None
        if tak is None:
            takfil = k.mapp / "webb" / f"{lager_id}.tak.npy"
            if takfil.is_file():
                try:
                    t_arr = np.asarray(np.load(takfil), dtype=np.bool_)
                    if t_arr.shape == mosaik.raster.shape:
                        tak = t_arr
                except (OSError, ValueError):
                    tak = None
        return lager_id, faktiskt_sid, mosaik, tak, mappar

    @staticmethod
    def _byggnader_inom_avstand(
        mosaik: Mosaik,
        vat_mask: np.ndarray[Any, Any],
        mappar: Sequence[Path],
        poly: Polygon | None,
        *,
        avstand_m: float = 1.0,
    ) -> list[str]:
        """Deterministisk lista av `byggnad_id` (inom `poly` om angiven) som har minst en
        översvämmad markcell i `vat_mask` inom `avstand_m` från byggnadens fasad."""
        if not mappar or not bool(np.any(vat_mask)):
            return []
        u = mosaik.utbredning
        px = float(mosaik.pixelstorlek_m)
        rader, kolumner = mosaik.raster.shape
        from markmodell.byggnadsregister import ByggnadsregisterFel, las_byggnader_gpkg

        bygg_per_id: dict[str, Any] = {}
        for mapp in mappar:
            gpkg = mapp / "byggnader.gpkg"
            if not gpkg.is_file():
                continue
            try:
                for b in las_byggnader_gpkg(gpkg):
                    bygg_per_id.setdefault(b.byggnad_id, b)
            except (ByggnadsregisterFel, GeometriFel, OSError, ValueError):
                continue
        if not bygg_per_id:
            return []

        marginal = avstand_m + 0.5 * px
        traff: list[str] = []
        for bid in sorted(bygg_per_id):
            b = bygg_per_id[bid]
            if poly is not None and not avgr.byggnad_inne(poly, b.polygon, b.hal):
                continue
            try:
                b_poly = Polygon(b.polygon, [list(h) for h in b.hal])
                if not b_poly.is_valid:
                    b_poly = b_poly.buffer(0)
            except (ValueError, TypeError):
                continue
            bx0, by0, bx1, by1 = b_poly.bounds
            c0 = max(0, int(math.floor((bx0 - marginal - u.x_min) / px)))
            c1 = min(kolumner, int(math.ceil((bx1 + marginal - u.x_min) / px)))
            r0 = max(0, int(math.floor((u.y_max - (by1 + marginal)) / px)))
            r1 = min(rader, int(math.ceil((u.y_max - (by0 - marginal)) / px)))
            if r1 <= r0 or c1 <= c0:
                continue
            del_mask = vat_mask[r0:r1, c0:c1]
            if not bool(np.any(del_mask)):
                continue
            rr_lok, cc_lok = np.nonzero(del_mask)
            nara = False
            halv = 0.5 * px
            for rl, cl in zip(rr_lok.tolist(), cc_lok.tolist(), strict=True):
                cx = u.x_min + (c0 + cl + 0.5) * px
                cy = u.y_max - (r0 + rl + 0.5) * px
                if box(cx - halv, cy - halv, cx + halv, cy + halv).distance(b_poly) <= (
                    avstand_m + 1e-9
                ):
                    nara = True
                    break
            if nara:
                traff.append(bid)
        return traff

    @staticmethod
    def _sampla_mark_och_slag(
        mappar: Sequence[Path], e: float, n: float
    ) -> tuple[float, int | None] | None:
        """Läser `(mark_z, markslag)` ur djupast täckande K1-rutas mark/markslag-raster."""
        basta: tuple[float, float, int | None] | None = None
        for mapp in mappar:
            fil = mapp / "mark.tif"
            if not fil.is_file():
                continue
            try:
                with rasterio.open(fil) as ds:
                    b = ds.bounds
                    inne = min(e - b.left, b.right - e, n - b.bottom, b.top - n)
                    if inne < 0.0 or (basta is not None and inne <= basta[0]):
                        continue
                    px_x = abs(float(ds.transform.a))
                    px_y = abs(float(ds.transform.e))
                    col = min(ds.width - 1, max(0, int((e - b.left) // px_x)))
                    row = min(ds.height - 1, max(0, int((b.top - n) // px_y)))
                    val = float(ds.read(1, window=Window(col, row, 1, 1))[0, 0])
                    if not math.isfinite(val):
                        continue
                slag: int | None = None
                slag_fil = mapp / "markslag.tif"
                if slag_fil.is_file():
                    with rasterio.open(slag_fil) as ds_s:
                        bs = ds_s.bounds
                        if bs.left <= e <= bs.right and bs.bottom <= n <= bs.top:
                            spx_x = abs(float(ds_s.transform.a))
                            spx_y = abs(float(ds_s.transform.e))
                            scol = min(ds_s.width - 1, max(0, int((e - bs.left) // spx_x)))
                            srow = min(ds_s.height - 1, max(0, int((bs.top - n) // spx_y)))
                            slag = int(ds_s.read(1, window=Window(scol, srow, 1, 1))[0, 0])
                basta = (inne, val, slag)
            except (OSError, rasterio.errors.RasterioError, ValueError):
                continue
        return None if basta is None else (basta[1], basta[2])

    @classmethod
    def _kolla_schakt_artefakt(
        cls,
        mosaik: Mosaik,
        mask_projekt: np.ndarray[Any, Any] | None,
        giltig_mark: np.ndarray[Any, Any],
        mappar: Sequence[Path],
        *,
        schakt_grans_z_m: float = -1.0,
    ) -> str | None:
        """Flaggar om högsta vattendjup ligger i landcell med `mark_z < -1,0 m` RH 2000.

        Kända vattenytor (`markslag == 8`, t.ex. älv, kanal eller hav) undantas eftersom deras
        botten naturligt kan ligga under −1,0 m RH 2000.
        """
        if not mappar:
            return None
        u = mosaik.utbredning
        px = float(mosaik.pixelstorlek_m)
        raster = mosaik.raster
        markslag_vatten = 8

        def _sv(v: float, dec: int = 2) -> str:
            return f"{v:.{dec}f}".replace(".", ",").replace("-", "−")

        def _kolla_del(del_mask: np.ndarray[Any, Any], etikett: str) -> str | None:
            if not bool(np.any(del_mask)):
                return None
            max_d = float(np.max(raster[del_mask]))
            if not math.isfinite(max_d) or max_d <= 0.0:
                return None
            topp = del_mask & (raster >= np.float32(max_d - 1e-6))
            rr, cc = np.nonzero(topp)
            lagsta_z: float | None = None
            for r_i, c_i in zip(rr.tolist()[:16], cc.tolist()[:16], strict=True):
                e_m = u.x_min + (c_i + 0.5) * px
                n_m = u.y_max - (r_i + 0.5) * px
                prov = cls._sampla_mark_och_slag(mappar, e_m, n_m)
                if prov is None:
                    continue
                z_val, slag = prov
                if slag == markslag_vatten:
                    continue
                if lagsta_z is None or z_val < lagsta_z:
                    lagsta_z = z_val
            if lagsta_z is not None and lagsta_z < schakt_grans_z_m:
                return (
                    f"Möjlig schakt- eller höjdartefakt: högsta vattendjup i {etikett} "
                    f"({_sv(max_d)} m) ligger vid markhöjd {_sv(lagsta_z)} m RH 2000 (< −1,0 m)."
                )
            return None

        if mask_projekt is not None:
            varn_p = _kolla_del(giltig_mark & mask_projekt, "projektområdet")
            if varn_p is not None:
                return varn_p
        return _kolla_del(giltig_mark, "hela beräkningsområdet")

    def _troskel_cachefil(
        self, k: Korning, faktiskt_sid: str, min_djup_mm: int, mask_lage: str
    ) -> Path:
        return k.mapp / "webb" / "troskel" / f"{faktiskt_sid}_{min_djup_mm}mm_{mask_lage}.png"

    def _vatten_rutor_for_lager(
        self,
        k: Korning,
        s: Mapping[str, Any] | None = None,
        *,
        scenarier: Sequence[str] = (),
    ) -> list[Path]:
        """Hämtar K1-rutor med `markslag.tif` eller `recipient.tif` för vattenmaskning."""
        sedda: list[Path] = []
        sett: set[Path] = set()

        def lagg_till(mapp: Path) -> None:
            ren = mapp.resolve()
            if ren not in sett and (
                (mapp / "markslag.tif").is_file() or (mapp / "recipient.tif").is_file()
            ):
                sett.add(ren)
                sedda.append(mapp)

        if s is None:
            try:
                s = self._sammanstallning(k)
            except (FlodenWebbFel, OSError, ValueError):
                s = None

        if s is not None:
            rutor_per_scen, _ = self._scenariorutor(k, dict(s))
            if rutor_per_scen:
                if scenarier:
                    for sid in scenarier:
                        for mapp in rutor_per_scen.get(sid, {}).values():
                            lagg_till(Path(mapp))
                if not sedda:
                    for rutmap in rutor_per_scen.values():
                        for mapp in rutmap.values():
                            lagg_till(Path(mapp))
            if not sedda:
                scen_dict = s.get("scenarier")
                if isinstance(scen_dict, Mapping):
                    sids = scenarier if scenarier else tuple(str(sid) for sid in scen_dict)
                    for sid in sids:
                        post = scen_dict.get(sid)
                        if not isinstance(post, Mapping):
                            continue
                        for r in post.get("rutor", ()):
                            if isinstance(r, Mapping) and r.get("mapp"):
                                lagg_till(Path(str(r["mapp"])))

        if not sedda:
            try:
                fraga = las_fraga(self._fil_for_korning(k))
                for spec in fraga.scenarier.values():
                    bas = Path(spec.bas)
                    if (bas / "markslag.tif").is_file() or (bas / "recipient.tif").is_file():
                        lagg_till(bas)
                    elif bas.is_dir():
                        for barn in sorted(bas.iterdir()):
                            if barn.is_dir():
                                lagg_till(barn)
            except (FlodenWebbFel, *_FRAGEFEL, OSError, ValueError):
                pass
        return sedda

    @staticmethod
    def _vatten_mask_for_rutor(
        rutor: Sequence[Path],
        utbredning: Mapping[str, Any],
        pixelstorlek_m: float,
        raster_shape: tuple[int, int],
    ) -> np.ndarray[Any, Any] | None:
        """Mask för permanent vatten (`markslag == 8`) och öppna recipienter (`recipient.tif`)."""
        if not rutor:
            return None
        from markmodell.hinder_oppningar import VATTEN as MARKSLAG_VATTEN
        from testsvit.k1_io import las_geotiff

        x_min = float(utbredning["x_min"])
        y_max = float(utbredning["y_max"])
        px = float(pixelstorlek_m)
        h, b = raster_shape
        ut = np.zeros((h, b), dtype=np.bool_)
        for mapp in rutor:
            fil = mapp / "markslag.tif"
            rec_fil = mapp / "recipient.tif"
            vatten: np.ndarray[Any, Any] | None = None
            geo: Any = None
            if fil.is_file():
                try:
                    arr, geo = las_geotiff(fil)
                    vatten = np.asarray(arr) == MARKSLAG_VATTEN
                except (OSError, ValueError) as exc:
                    _logg.warning("Kunde inte läsa markslag.tif i '%s': %s", mapp, exc)
                    vatten = None
            if rec_fil.is_file():
                try:
                    rec_arr, rec_geo = las_geotiff(rec_fil)
                    rec_mask = np.asarray(rec_arr, dtype=np.uint8) > 0
                    if vatten is None:
                        vatten = rec_mask
                        geo = rec_geo
                    elif rec_mask.shape == vatten.shape:
                        vatten = vatten | rec_mask
                except (OSError, ValueError) as exc:
                    _logg.warning("Kunde inte läsa recipient.tif i '%s': %s", mapp, exc)
            if vatten is None or geo is None or not bool(vatten.any()):
                continue
            vatten_eff = vatten
            f = px / float(geo.pixelstorlek_x)
            if f >= 1.0 - 1e-9 and abs(f - round(f)) <= 1e-6:
                fi = round(f)
                if fi > 1:
                    hh = (vatten_eff.shape[0] // fi) * fi
                    bb = (vatten_eff.shape[1] // fi) * fi
                    vatten_eff = (
                        vatten_eff[:hh, :bb]
                        .reshape(hh // fi, fi, bb // fi, fi)
                        .any(axis=(1, 3))
                    )
            elif f > 0.0 and abs((1.0 / f) - round(1.0 / f)) <= 1e-6:
                up = round(1.0 / f)
                vatten_eff = np.repeat(np.repeat(vatten_eff, up, axis=0), up, axis=1)
            else:
                continue
            c0f = (float(geo.x_min) - x_min) / px
            r0f = (y_max - float(geo.y_max)) / px
            if abs(c0f - round(c0f)) > 1e-3 or abs(r0f - round(r0f)) > 1e-3:
                continue
            c0, r0 = round(c0f), round(r0f)
            rs, cs = max(0, r0), max(0, c0)
            re_i, ce_i = min(h, r0 + vatten_eff.shape[0]), min(b, c0 + vatten_eff.shape[1])
            if re_i <= rs or ce_i <= cs:
                continue
            ut[rs:re_i, cs:ce_i] |= vatten_eff[rs - r0 : re_i - r0, cs - c0 : ce_i - c0]
        return ut if bool(ut.any()) else None

    def _ar_vatten_lager(self, k: Korning, lager: Mapping[str, Any]) -> bool:
        analys = lager.get("analys")
        if not analys:
            return False
        try:
            s = self._sammanstallning(k)
        except FlodenWebbFel:
            return False
        return any(
            str(j.get("analys") or "") == str(analys)
            and str(j.get("losare") or "").startswith("vatten.")
            for j in s.get("jobb", [])
        )

    def _vatten_mask_for_webblager(
        self, k: Korning, lager: Mapping[str, Any], raster_shape: tuple[int, int]
    ) -> np.ndarray[Any, Any] | None:
        if not self._ar_vatten_lager(k, lager):
            return None
        try:
            s = self._sammanstallning(k)
        except FlodenWebbFel:
            s = None
        if lager.get("fore") and lager.get("efter"):
            scenarier: tuple[str, ...] = (str(lager["fore"]), str(lager["efter"]))
        elif lager.get("scenario"):
            scenarier = (str(lager["scenario"]),)
        else:
            scenarier = ()
        rutor = self._vatten_rutor_for_lager(k, s, scenarier=scenarier)
        return self._vatten_mask_for_rutor(
            rutor,
            lager["utbredning"],
            float(lager["pixelstorlek_m"]),
            raster_shape,
        )

    def _rendera_troskel_png(
        self,
        k: Korning,
        faktiskt_sid: str,
        mosaik: Mosaik,
        tak: np.ndarray[Any, Any] | None,
        eff_m: float,
        min_djup_mm: int,
        mask_lage: str,
        *,
        vatten_mask: np.ndarray[Any, Any] | None = None,
    ) -> bytes:
        cachefil = self._troskel_cachefil(k, faktiskt_sid, min_djup_mm, mask_lage)
        las = self._las_for_korning(k.korning_id)
        with las:
            if cachefil.is_file():
                return cachefil.read_bytes()
        dold: np.ndarray[Any, Any] | None = tak if (tak is not None and bool(tak.any())) else None
        if vatten_mask is not None and bool(vatten_mask.any()):
            dold = vatten_mask if dold is None else (dold | vatten_mask)
        bild = rita_bild(
            mosaik.raster,
            "vatten",
            lo=0.0,
            hi=1.0,
            dold=dold,
            min_djup_m=eff_m,
            mask_lage=mask_lage,
        )
        with las:
            skriv_atomiskt_bytes(cachefil, bild.png)
        return bild.png

    def troskel_bild_png(
        self,
        korning_id: str,
        scenario: str = "fore",
        min_djup_m: float = 0.02,
        mask_lage: str = "klasser",
    ) -> bytes:
        """Renderar och cachar transparent PNG för tröskelläget (`min_djup_m`, `mask_lage`)."""
        eff_m, min_djup_mm, eff_lage = self._validera_troskel(min_djup_m, mask_lage)
        k = self._hamta(korning_id)
        s = self._sammanstallning(k)
        _, faktiskt_sid, mosaik, tak, mappar = self._las_max_djup_for_troskel(k, s, scenario)
        rutor = mappar or self._vatten_rutor_for_lager(k, s, scenarier=(faktiskt_sid,))
        vatten_mask = self._vatten_mask_for_rutor(
            rutor,
            mosaik.utbredning.som_dict(),
            float(mosaik.pixelstorlek_m),
            (int(mosaik.raster.shape[0]), int(mosaik.raster.shape[1])),
        )
        return self._rendera_troskel_png(
            k, faktiskt_sid, mosaik, tak, eff_m, min_djup_mm, eff_lage, vatten_mask=vatten_mask
        )

    def troskel_analys(
        self,
        korning_id: str,
        scenario: str = "fore",
        min_djup_m: float = 0.02,
        mask_lage: str = "klasser",
        *,
        projekt: str | None = None,
    ) -> dict[str, Any]:
        """Deterministisk tröskelanalys direkt ur fullupplöst `float32` `max_djup.tif`.

        Räknar exakt översvämmad yta, andel av markyta, största djup och antal byggnader inom
        1 m för projektområdet (klippt mot `avgransning_polygon_3011` / `avgransning_3011`) samt
        hela området, och cachar en transparent PNG för valt tröskeldjup och visningsläge.
        """
        eff_m, min_djup_mm, eff_lage = self._validera_troskel(min_djup_m, mask_lage)
        k = self._hamta(korning_id)
        s = self._sammanstallning(k)
        lager_id, faktiskt_sid, mosaik, tak, mappar = self._las_max_djup_for_troskel(k, s, scenario)
        rutor = mappar or self._vatten_rutor_for_lager(k, s, scenarier=(faktiskt_sid,))
        vatten_mask = self._vatten_mask_for_rutor(
            rutor,
            mosaik.utbredning.som_dict(),
            float(mosaik.pixelstorlek_m),
            (int(mosaik.raster.shape[0]), int(mosaik.raster.shape[1])),
        )
        self._rendera_troskel_png(
            k, faktiskt_sid, mosaik, tak, eff_m, min_djup_mm, eff_lage, vatten_mask=vatten_mask
        )

        raster = mosaik.raster
        px = float(mosaik.pixelstorlek_m)
        cell_yta = px * px
        giltig_mark = np.isfinite(raster)
        if tak is not None:
            giltig_mark = giltig_mark & ~tak
        if vatten_mask is not None:
            giltig_mark = giltig_mark & ~vatten_mask
        vat_mask = giltig_mark & (raster >= np.float32(eff_m))

        poly = self._projektomrade_polygon(k, projekt_override=projekt)
        inne_proj: np.ndarray[Any, Any] | None = None
        if poly is not None:
            u = mosaik.utbredning
            inne_proj = avgr.celler_inne(
                poly,
                x_min=u.x_min,
                y_max=u.y_max,
                pixel_m=px,
                rader=raster.shape[0],
                kolumner=raster.shape[1],
            )

        def _omrades_mått(del_mask: np.ndarray[Any, Any]) -> dict[str, Any]:
            mark_celler = int(np.count_nonzero(del_mask))
            vat_del = del_mask & vat_mask
            vat_celler = int(np.count_nonzero(vat_del))
            mark_yta = float(mark_celler) * cell_yta
            vat_yta = float(vat_celler) * cell_yta
            andel = (100.0 * vat_celler / mark_celler) if mark_celler > 0 else 0.0
            max_d = float(np.max(raster[del_mask])) if mark_celler > 0 else 0.0
            if not math.isfinite(max_d) or max_d < 0.0:
                max_d = 0.0
            return {
                "yta_m2": round(vat_yta, 2),
                "andel_markyta_pct": round(andel, 2),
                "markyta_totalt_m2": round(mark_yta, 2),
                "max_djup_m": round(max_d, 4),
            }

        hela = _omrades_mått(giltig_mark)
        proj_mask = (giltig_mark & inne_proj) if inne_proj is not None else giltig_mark
        proj_siffror = _omrades_mått(proj_mask)
        byggnad_ids = self._byggnader_inom_avstand(mosaik, vat_mask, mappar, poly, avstand_m=1.0)
        proj_siffror["antal_byggnader_inom_1m"] = len(byggnad_ids)
        proj_siffror["byggnad_ids"] = byggnad_ids

        schakt_varning = self._kolla_schakt_artefakt(mosaik, inne_proj, giltig_mark, mappar)
        eff_projekt = projekt or k.projekt_id
        q_par: list[tuple[str, str]] = []
        if eff_projekt:
            q_par.append(("projekt", eff_projekt))
        q_par.extend(
            [
                ("korning_id", k.korning_id),
                ("scenario", scenario),
                ("min_djup_m", f"{eff_m:.3f}".rstrip("0").rstrip(".")),
                ("mask_lage", eff_lage),
            ]
        )
        bild_url = f"/api/analys/troskel/bild?{urllib.parse.urlencode(q_par)}"
        return {
            "format": "floden-troskel/v1",
            "projekt": eff_projekt,
            "korning_id": k.korning_id,
            "scenario": scenario,
            "faktiskt_scenario": faktiskt_sid,
            "lager_id": lager_id,
            "min_djup_m": eff_m,
            "min_djup_mm": min_djup_mm,
            "mask_lage": eff_lage,
            "bild_url": bild_url,
            "utbredning": mosaik.utbredning.som_dict(),
            "pixelstorlek_m": px,
            "har_projektpolygon": poly is not None,
            "projektomrade": proj_siffror,
            "hela_omradet": hela,
            "schakt_artefakt_varning": schakt_varning,
            "teckenforklaring": teckenforklaring(
                "vatten", 0.0, 1.0, min_djup_m=eff_m, mask_lage=eff_lage
            ),
        }

    def _projektpolygon(self, k: Korning) -> Polygon | None:
        """Projektets avgränsningspolygon (`avgransning_polygon_3011` i `projekt.json`) för
        körningens projekt, eller `None`: körning utan projekt (demokvarteret, testsviten),
        projekt utan polygon (ritat som rektangel eller skapat före polygonstödet) och polygon
        som inte går att läsa. Då räknas hela rutan som förut."""
        if not k.projekt_id or self.projektrot is None or not self.projektrot.is_dir():
            return None
        for fil in sorted(self.projektrot.glob("*/projekt.json")):
            try:
                d = json.loads(fil.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            # Registrets id; lokalt utan inloggning har projektet bara projektid.
            pid = (d.get("register_id") or d.get("projekt_id")) if isinstance(d, dict) else None
            if pid == k.projekt_id and isinstance(d, dict):
                return avgr.fran_projekt(d)
        return None

    def projekt_avgransning(self, korning_id: str) -> dict[str, Any] | None:
        """Polygonen som avgör vad som räknas till körningens projekt, som GeoJSON (EPSG:3011) med
        yta, eller `None` (hela rutan räknas)."""
        poly = self._projektpolygon(self._hamta(korning_id))
        if poly is None:
            return None
        return {"polygon_3011": avgr.till_geojson(poly), "yta_m2": float(poly.area), "epsg": 3011}

    def _inne_i_projektet(
        self, k: Korning, lager: dict[str, Any], rader: int, kolumner: int
    ) -> np.ndarray[Any, Any] | None:
        """Cellmask (sant = cellens mittpunkt är inne i projektets polygon) för ett lager, eller
        `None` utan polygon."""
        poly = self._projektpolygon(k)
        if poly is None:
            return None
        u = lager["utbredning"]
        return avgr.celler_inne(
            poly,
            x_min=float(u["x_min"]),
            y_max=float(u["y_max"]),
            pixel_m=float(lager["pixelstorlek_m"]),
            rader=rader,
            kolumner=kolumner,
        )

    def _markvarden(
        self, korning_id: str, lager: dict[str, Any]
    ) -> tuple[np.ndarray[Any, Any], float] | None:
        """Lagrets värden på **mark** (ändliga celler utanför takmasken) och cellens yta (m²).

        Samma takmask som `marksiffror` och kartan (`<lager>.tak.npy`). Har projektet en polygon
        räknas bara celler vars mittpunkt är inne i den; annars hela rutan. `None` om lagret saknar
        markvärden."""
        k = self._hamta(korning_id)
        lager_id = str(lager["id"])
        fil = k.mapp / "webb" / f"{lager_id}.npy"
        if not fil.is_file():
            return None
        d = np.asarray(np.load(fil), dtype=np.float64)
        giltig = np.isfinite(d)
        takfil = k.mapp / "webb" / f"{lager_id}.tak.npy"
        if takfil.is_file():
            giltig &= ~np.load(takfil)
        vatten_mask = self._vatten_mask_for_webblager(k, lager, (d.shape[0], d.shape[1]))
        if vatten_mask is not None:
            giltig &= ~vatten_mask
        inne = self._inne_i_projektet(k, lager, d.shape[0], d.shape[1])
        if inne is not None:
            giltig &= inne
        if not giltig.any():
            return None
        px = float(lager["pixelstorlek_m"])
        return d[giltig], px * px

    def marksiffror(
        self, korning_id: str, lager: dict[str, Any], troskel: float
    ) -> dict[str, float] | None:
        """Ytor (m²) och största förändring på **mark** i ett skillnadslager, utan byggnadernas tak.

        Den enda funktionen för dessa mått: projektsidan och MCP-servern använder den. Takmasken är
        den som kartan ritar bilderna med (`<lager>.tak.npy`); kärnans egen jämförelse räknar alla
        celler, tak inräknade. För `vatten.*`-lager undantas även permanent vatten (`markslag == 8`)
        och öppna recipienter (`recipient.tif`). Har projektet en polygon räknas bara celler inne i
        den. `None` om lagret inte har något markvärde."""
        k = self._hamta(korning_id)
        fil = k.mapp / "webb" / f"{lager['id']}.npy"
        if not fil.is_file():
            return None
        d = np.asarray(np.load(fil), dtype=np.float64)
        giltig = np.isfinite(d)
        takfil = k.mapp / "webb" / f"{lager['id']}.tak.npy"
        if takfil.is_file():
            giltig &= ~np.load(takfil)
        vatten_mask = self._vatten_mask_for_webblager(k, lager, (d.shape[0], d.shape[1]))
        if vatten_mask is not None:
            giltig &= ~vatten_mask
        inne = self._inne_i_projektet(k, lager, d.shape[0], d.shape[1])
        if inne is not None:
            giltig &= inne
        if not giltig.any():
            return None
        cell = float(lager["pixelstorlek_m"]) ** 2
        v = d[giltig]
        return {
            "yta_minskning_m2": float(np.count_nonzero(v < -troskel)) * cell,
            "yta_okning_m2": float(np.count_nonzero(v > troskel)) * cell,
            "max_minskning": float(max(0.0, -v.min())),
            "max_okning": float(max(0.0, v.max())),
        }

    def markyta_over(
        self, korning_id: str, lager: dict[str, Any], troskel: float, riktning: str
    ) -> float | None:
        """Yta (m²) på **mark** där ett skillnadslager har minskat (`minskning`) eller ökat
        (`okning`) mer än `troskel`, med samma takmask som `marksiffror`.

        Används för rapportmåttet "yta som förlorar mer än X timmar sol". `None` om lagret saknar
        markvärden."""
        if riktning not in ("minskning", "okning"):
            raise FlodenWebbFel("riktning ska vara 'minskning' eller 'okning'.", status_kod=422)
        if not (troskel >= 0.0 and np.isfinite(troskel)):
            raise FlodenWebbFel("Tröskeln ska vara ett tal som inte är negativt.", status_kod=422)
        mark = self._markvarden(korning_id, lager)
        if mark is None:
            return None
        v, cell = mark
        antal = (
            np.count_nonzero(v < -troskel)
            if riktning == "minskning"
            else np.count_nonzero(v > troskel)
        )
        return float(antal) * cell

    def omradesstatistik(
        self, korning_id: str, lager_id: str, ring: list[list[float]]
    ) -> dict[str, Any]:
        """Min, medel, median och max av lagrets celler vars mittpunkt ligger i polygonen `ring`.

        Byggnadernas tak räknas inte som mark (samma regel som kartan): celler i takmasken
        utesluts och antalet redovisas. För skillnadslager redovisas även ytan som ökat och
        minskat över lagrets tröskel (samma regel som jämförelsens ytmått). Polygonen anges i
        EPSG:3011."""
        d = self.lager_raster(korning_id, lager_id)
        la, raster, tak = d["lager"], d["raster"], d["tak"]
        if len(ring) < 3:
            raise FlodenWebbFel("Polygonen behöver minst tre hörn.", status_kod=422)
        try:
            poly = Polygon([(float(p[0]), float(p[1])) for p in ring])
        except (TypeError, ValueError, IndexError) as exc:
            raise FlodenWebbFel("Polygonens hörn ska vara [e, n]-par.", status_kod=422) from exc
        if not poly.is_valid or poly.area <= 0.0:
            raise FlodenWebbFel(
                "Polygonen är ogiltig (korsar sig själv eller har ingen yta).", status_kod=422
            )
        u, px = la["utbredning"], float(la["pixelstorlek_m"])
        rader, kolumner = raster.shape
        xs = u["x_min"] + (np.arange(kolumner) + 0.5) * px
        ys = u["y_max"] - (np.arange(rader) + 0.5) * px
        gx, gy = np.meshgrid(xs, ys)
        inne = np.asarray(contains_xy(poly, gx, gy), dtype=bool)
        antal_i_omradet = int(inne.sum())
        tak_ute = inne & tak if tak is not None else np.zeros_like(inne)
        vatten_mask: np.ndarray[Any, Any] | None = None
        if la.get("roll") not in KONTROLLROLLER and la.get("roll") != "osaker_data":
            try:
                k = self._hamta(korning_id)
            except (AttributeError, FlodenWebbFel):
                k = None
            if k is not None:
                vatten_mask = self._vatten_mask_for_webblager(k, la, (rader, kolumner))
        vatten_ute = (
            inne & ~tak_ute & vatten_mask
            if vatten_mask is not None and vatten_mask.shape == raster.shape
            else np.zeros_like(inne)
        )
        giltig = inne & ~tak_ute & ~vatten_ute & np.isfinite(raster)
        v = raster[giltig].astype(np.float64)
        ut: dict[str, Any] = {
            "lager_id": lager_id,
            "typ": la["typ"],
            "scenario": la["scenario"],
            "etikett": la["etikett"],
            "enhet": la["enhet"],
            "cellstorlek_m": px,
            "antal_celler_i_omradet": antal_i_omradet,
            "antal_celler_tak_uteslutna": int(tak_ute.sum()),
            "antal_celler_vatten_uteslutna": int(vatten_ute.sum()),
            "antal_celler_med_varde": int(v.size),
            "yta_med_varde_m2": float(v.size) * px * px,
        }
        if v.size:
            ut.update(
                min=float(v.min()),
                medel=float(v.mean()),
                median=float(np.median(v)),
                max=float(v.max()),
            )
            if la["typ"] == "skillnad":
                t = float(la["teckenforklaring"].get("troskel", 0.0))
                ut["troskel"] = t
                ut["yta_okning_m2"] = float((v > t).sum()) * px * px
                ut["yta_minskning_m2"] = float((v < -t).sum()) * px * px
        else:
            ut.update(min=None, medel=None, median=None, max=None)
        return ut

    # Filer och tabeller --------------------------------------------------------------------

    def _fil_i_resultat(self, k: Korning, rel: str) -> Path:
        if k.status != "klar":
            raise FlodenWebbFel("Körningen är inte klar.", status_kod=409)
        rot = k.utmapp.resolve()
        fil = (rot / rel).resolve()
        if not fil.is_relative_to(rot) or not fil.is_file():
            raise FlodenWebbFel(f"Okänd fil '{rel}'.", status_kod=404)
        return fil

    def fil_sokvag(self, korning_id: str, rel: str) -> Path:
        """Sökväg till en fil i en klar körnings resultat (för kod i webbpaketet)."""
        return self._fil_i_resultat(self._hamta(korning_id), rel)

    def fil(self, korning_id: str, rel: str) -> tuple[bytes, str]:
        fil = self._fil_i_resultat(self._hamta(korning_id), rel)
        typer = {
            ".tif": "image/tiff",
            ".tiff": "image/tiff",
            ".csv": "text/csv; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".geojson": "application/geo+json; charset=utf-8",
            ".png": "image/png",
        }
        return fil.read_bytes(), typer.get(fil.suffix.lower(), "application/octet-stream")

    def _vektorlager(self, k: Korning, s: dict[str, Any]) -> list[dict[str, Any]]:
        """Vektorfiler (GeoJSON) som lösarna skrivit i resultatet (t.ex. `rannsten_flode`)."""
        ut: list[dict[str, Any]] = []
        for j in s["jobb"]:
            for roll, namn in self._roller(k, j).items():
                if namn.lower().endswith(".geojson"):
                    fil = self._jobbmapp(k, j) / namn
                    etikett, enhet = etikett_och_enhet(roll)
                    ut.append(
                        {
                            "analys": j["analys"],
                            "scenario": j["scenario"],
                            "ruta": j.get("ruta"),
                            "roll": roll,
                            "etikett": etikett,
                            "enhet": enhet,
                            "fil": namn,
                            "url": self._url_fil(k, fil),
                            "vektor_url": (
                                f"/api/korningar/{k.korning_id}/vektor/{j['scenario']}/{roll}"
                            ),
                        }
                    )
        return ut

    def _datatabeller(self, k: Korning, s: dict[str, Any]) -> list[dict[str, Any]]:
        ut: list[dict[str, Any]] = []
        for j in s["jobb"]:
            for roll, namn in self._roller(k, j).items():
                if namn.lower().endswith((".csv", ".parquet")):
                    fil = self._jobbmapp(k, j) / namn
                    ut.append(
                        {
                            "analys": j["analys"],
                            "scenario": j["scenario"],
                            "ruta": j.get("ruta"),
                            "roll": roll,
                            "fil": namn,
                            "url": self._url_fil(k, fil),
                            "forhandsvisning": self._url_fil(k, fil).replace("/fil/", "/tabell/"),
                        }
                    )
        return ut

    def tabell(self, korning_id: str, rel: str) -> dict[str, Any]:
        """Första raderna ur en CSV- eller Parquet-fil i resultatet."""
        fil = self._fil_i_resultat(self._hamta(korning_id), rel)
        if fil.suffix.lower() == ".csv":
            with fil.open(encoding="utf-8", newline="") as fh:
                läsare = csv.DictReader(fh)
                kolumner = list(läsare.fieldnames or [])
                rader: list[dict[str, str]] = []
                antal = 0
                for rad in läsare:
                    antal += 1
                    if len(rader) < MAX_TABELLRADER:
                        rader.append(rad)
            return {"fil": rel, "kolumner": kolumner, "rader": rader, "antal_rader": antal}
        if fil.suffix.lower() == ".parquet":
            pq: Any = importlib.import_module("pyarrow.parquet")
            tabell = pq.read_table(fil)
            ark = tabell.slice(0, MAX_TABELLRADER).to_pylist()
            return {
                "fil": rel,
                "kolumner": list(tabell.column_names),
                "rader": [{kol: _json_varde(v) for kol, v in r.items()} for r in ark],
                "antal_rader": tabell.num_rows,
            }
        raise FlodenWebbFel(f"Bara CSV och Parquet kan visas som tabell ('{rel}').", status_kod=415)


def _json_varde(v: Any) -> Any:
    return v if v is None or isinstance(v, str | int | float | bool) else str(v)


def _beskriv_plan(plan: Plan) -> dict[str, Any]:
    scenarier = []
    for sid, sc in plan.scenarier.items():
        scenarier.append(
            {
                "id": sid,
                "nyckel": sc.nyckel,
                "antal_rutor": len(sc.rutor),
                "rutor": [
                    {
                        "ruta_id": r.ruta_id,
                        "x_min": r.x_min,
                        "y_min": r.y_min,
                        "x_max": r.x_max,
                        "y_max": r.y_max,
                        "hash": r.hash[:12],
                    }
                    for r in sc.rutor
                ],
            }
        )
    alla = [r for sc in plan.scenarier.values() for r in sc.rutor]
    utbredning = (
        {
            "x_min": min(r.x_min for r in alla),
            "y_min": min(r.y_min for r in alla),
            "x_max": max(r.x_max for r in alla),
            "y_max": max(r.y_max for r in alla),
        }
        if alla
        else None
    )
    jobb = [
        {
            "etikett": j.etikett,
            "analys": j.analys.id,
            "scenario": j.scenario.id,
            "ruta": None if j.ruta is None else j.ruta.ruta_id,
            "losare": j.losare.namn,
            "version": j.losare.version,
            "radie_m": j.radie_m,
            "grannar": [g.ruta_id for g in j.grannar],
            "nyckel": j.nyckel[:12],
            "i_cache": j.i_cache,
        }
        for j in plan.jobb
    ]
    per_analys: dict[str, dict[str, int]] = {}
    for j in plan.jobb:
        p = per_analys.setdefault(j.analys.id, {"jobb": 0, "i_cache": 0, "att_kora": 0})
        p["jobb"] += 1
        p["i_cache" if j.i_cache else "att_kora"] += 1
    return {
        "sammanfattning": plan.sammanfattning(),
        "per_analys": per_analys,
        "scenarier": scenarier,
        "utbredning": utbredning,
        "jobb": jobb,
    }


def _matvardestabeller(s: dict[str, Any]) -> list[dict[str, Any]]:
    """Mätvärden per analys: en rad per jobb (scenario × ruta), kolumner = mätvärdesnamn."""
    per: dict[str, dict[str, Any]] = {}
    for j in s["jobb"]:
        t = per.setdefault(
            j["analys"],
            {"analys": j["analys"], "losare": j["losare"], "kolumner": [], "rader": []},
        )
        for namn in j["matvarden"]:
            if namn not in t["kolumner"]:
                t["kolumner"].append(namn)
        t["rader"].append(
            {
                "scenario": j["scenario"],
                "ruta": j.get("ruta"),
                "fran_cache": j["fran_cache"],
                "kortid_s": j["kortid_s"],
                "varden": j["matvarden"],
            }
        )
    return list(per.values())


_TAL_I_TEXT = re.compile(r"\d+(?:[.,]\d+)?")


def _varningar(s: dict[str, Any]) -> list[dict[str, Any]]:
    """Lösarnas varningar som grupper.

    Varningar som bara skiljer sig i tal (t.ex. antal fasadpunkter per ruta) hamnar i samma grupp;
    gruppen visar första texten och listar alla varianter. Inget tal ändras eller summeras.
    """
    grupper: dict[str, dict[str, Any]] = {}
    for j in s["jobb"]:
        for text in j["varningar"]:
            g = grupper.setdefault(
                _TAL_I_TEXT.sub("#", text),
                {
                    "text": text,
                    "antal_jobb": 0,
                    "analyser": set(),
                    "scenarier": set(),
                    "varianter": {},
                },
            )
            g["antal_jobb"] += 1
            g["analyser"].add(j["analys"])
            g["scenarier"].add(j["scenario"])
            g["varianter"][text] = g["varianter"].get(text, 0) + 1
    return [
        {
            "text": g["text"],
            "kalla": "losare",
            "antal_jobb": g["antal_jobb"],
            "analyser": sorted(g["analyser"]),
            "scenarier": sorted(g["scenarier"]),
            "varianter": (
                [{"text": t, "antal_jobb": n} for t, n in sorted(g["varianter"].items())]
                if len(g["varianter"]) > 1
                else []
            ),
        }
        for g in grupper.values()
    ]


def _webbvarning(text: str) -> dict[str, Any]:
    return {
        "text": text,
        "kalla": "webb",
        "antal_jobb": 0,
        "analyser": [],
        "scenarier": [],
        "varianter": [],
    }
