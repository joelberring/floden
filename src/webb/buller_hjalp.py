"""Webb-API-hjälpare för buller-skissanalys (U13) och projektets trafiklager.

Alla beräkningar sker deterministiskt i SWEREF 99 18 00 (EPSG:3011) och RH 2000
(SI-enheter: ``_m``, ``dB(A)``), utan att ändra projektets rådata på disk:

1. **Buller-skissanalys (`POST /api/analys/buller` + `/api/kartverktyg/<id>/buller/*.png`)**:
   - Anropar K21-skisslösaren ``buller.nord2000`` (``buller.losare_k21.BullerNord2000``) på
     projektets K1 v2-geometri (+ valfritt K9-scenario för före/efter skärm/hus) med
     uttryckliga ``vagsegment``.
   - Hårda invarianter: ``nord2000_konform`` är alltid ``False``, ``metodstatus`` är alltid
     ``"skiss"``, ``rapport_sparrad`` speglar ``RAPPORT_SPARRAD`` (``False`` med obligatoriska
     skiss-brasklappar).
   - När den snabba Rust-kärnan (``buller_karna``) är aktiv för ``karna="nord2000"`` lyfts
     tät-kvartersstadsstrypningen (``5 m`` / ``2 m`` fokus upp till ``10 000`` celler,
     ``3 m`` fasadsteg, samtliga våningar, ``5 000`` fasadpunkter, ``reflexordning=1``).
2. **Projektets väglänkar & trafik (`GET/POST /api/projekt/<id>/trafik`)**:
   - Läser och validerar trafikjusteringar mot geografins ``lager.trafik``.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import tempfile
import threading
import urllib.parse
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import numpy as np
import shapely
from numpy.typing import NDArray
from shapely.geometry import Polygon

from buller.losare_k21 import (
    FORMAT_BULLER_K21,
    NORD2000_KONFORM,
    RAPPORT_SPARRAD,
    SKISSMARKNING_K21,
    SKISSVARNING,
    BullerK21Fel,
    BullerNord2000,
)
from buller.losare_k21 import METODSTATUS as BULLER_METODSTATUS
from buller.rust_brygga import BullerRustFel, rust_lage, rust_tillganglig
from data_inlasning.trafikverket import TrafikLank
from gemensamt.hash import sha256_fil
from gemensamt.koordinater import HOJDSYSTEM
from geografi.modell import GeografiFel, tolka_ref, versionsmapp
from geografi.trafik_lager import (
    STANDARD_EGEN_KALLA,
    ProjektTrafikJustering,
    las_projekt_trafik_justeringar,
    las_trafik_lager,
    spara_projekt_trafik_justeringar,
    validera_trafik_justering,
)
from karna.analyslosare import LosarFel, LosarKontext
from karna.geometri import GeometriFel
from karna.geometri.lasa import alla_byggnader
from karna.resultatcache import ResultatCache
from karna.rutscenario import Ruta, RutScenario, las_bas, materialisera_scenario
from karna.rutscenario import ScenarioFel as RutScenarioFel
from karna.scenario import Andring, Planscenario, ScenarioFel, skriv_scenario
from karna.utredning import ScenarioSpec
from lapp.cad_bim import CRS_EPSG_3011
from testsvit.k1_io import las_geotiff
from webb.fel import FlodenWebbFel
from webb.gyf_utci import (
    FLODEN_MAX_WEBB_PNG_CACHE_MB_ENV,
    STANDARD_MAX_WEBB_PNG_CACHE_MB,
    _ladda_projekt_geometri,
    _ladda_scenario_andringar,
    _las_miljo_celltak,
    _uppskatta_k1_mosaik_celler,
    max_webb_png_cache_bytes,
    tolka_json_kropp,
)
from webb.kartverktyg import KartverktygTjanst
from webb.projekt import PROJEKT_ID, ProjektTjanst
from webb.resultatlager import (
    LagerFel,
    Mosaik,
    Utbredning,
    etikett_och_enhet,
    farg_for_roll,
    rita_bild,
    skillnad_mosaik,
    tak_mask,
    takkalla_for_roll,
    teckenforklaring,
    varde_intervall,
)

FORMAT_BULLER_WEBB: Final[str] = "floden-buller-webb/v1"
FORMAT_PROJEKT_TRAFIK_WEBB: Final[str] = "floden-projekt-trafik/v1"
KOORDINATSYSTEM_EPSG: Final[str] = CRS_EPSG_3011
ROLL_BULLER_LAEQ: Final[str] = "ekvivalent_ljudniva_dba"

MAX_PROJEKT_TRAFIK_BYTES: Final[int] = 2 * 1024 * 1024

STANDARD_MAX_BULLER_CELLER: Final[int] = 4_000_000
FLODEN_MAX_BULLER_CELLER_ENV: Final[str] = "FLODEN_MAX_BULLER_CELLER"
STANDARD_MAX_BULLER_RASTERCELLER: Final[int] = 10_000
FLODEN_MAX_BULLER_RASTERCELLER_ENV: Final[str] = "FLODEN_MAX_BULLER_RASTERCELLER"
STANDARD_MAX_BULLER_FASADPUNKTER: Final[int] = 5_000
FLODEN_MAX_BULLER_FASADPUNKTER_ENV: Final[str] = "FLODEN_MAX_BULLER_FASADPUNKTER"
STANDARD_BULLER_FOKUS_MARGINAL_M: Final[float] = 80.0
_WEBB_TAT_BYGGNADER_TROSKEL: Final[int] = 80
_WEBB_MEDEL_BYGGNADER_TROSKEL: Final[int] = 20
_WEBB_SKISS_FASAD_STEG_M: Final[float] = 10.0
_WEBB_SKISS_MAX_VANINGAR: Final[int] = 4
_WEBB_SKISS_TAT_MAX_FASADPUNKTER: Final[int] = 60
_WEBB_SKISS_MEDEL_MAX_FASADPUNKTER: Final[int] = 120
_WEBB_SKISS_TAT_MAX_RASTERCELLER: Final[int] = 100
_WEBB_SKISS_TAT_SEGMENT_MIN_M: Final[float] = 25.0
_WEBB_SKISS_TAT_SEGMENT_MAX_M: Final[float] = 65.0
_WEBB_RUST_FASAD_STEG_M: Final[float] = 3.0
_WEBB_RUST_MAX_FASADPUNKTER: Final[int] = 5_000

_BILD_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9][a-z0-9_.\-]{0,120}$")


def max_buller_celler() -> int:
    """Fail-fast K1-celltak för bulleranalys (`FLODEN_MAX_BULLER_CELLER`, 4 000 000)."""
    return _las_miljo_celltak(FLODEN_MAX_BULLER_CELLER_ENV, STANDARD_MAX_BULLER_CELLER)


def max_buller_rasterceller() -> int:
    """Fail-fast tak för akustiska mottagarceller (`FLODEN_MAX_BULLER_RASTERCELLER`, 10 000)."""
    return _las_miljo_celltak(
        FLODEN_MAX_BULLER_RASTERCELLER_ENV, STANDARD_MAX_BULLER_RASTERCELLER
    )


def max_buller_fasadpunkter() -> int:
    """Fail-fast tak för fasadmottagare (`FLODEN_MAX_BULLER_FASADPUNKTER`, 5 000)."""
    return _las_miljo_celltak(
        FLODEN_MAX_BULLER_FASADPUNKTER_ENV, STANDARD_MAX_BULLER_FASADPUNKTER
    )


class BullerLagerCache:
    """Trådsäker, projekt-nycklad och bytebegränsad LRU-cache för renderade buller-PNG:er."""

    def __init__(self, max_poster: int = 64, *, max_bytes: int | None = None) -> None:
        self._max_poster = max(1, int(max_poster))
        if max_bytes is not None and (isinstance(max_bytes, bool) or int(max_bytes) < 0):
            raise ValueError(f"max_bytes måste vara >= 0, fick {max_bytes!r}.")
        self._max_bytes_fast: int | None = None if max_bytes is None else int(max_bytes)
        self._lock = threading.Lock()
        self._data: OrderedDict[tuple[str, str], tuple[bytes, Utbredning]] = OrderedDict()
        self._total_bytes = 0

    def _budget_bytes(self) -> int:
        return (
            self._max_bytes_fast
            if self._max_bytes_fast is not None
            else max_webb_png_cache_bytes()
        )

    @property
    def antal_bytes(self) -> int:
        with self._lock:
            return self._total_bytes

    @property
    def antal_poster(self) -> int:
        with self._lock:
            return len(self._data)

    def rensa(self) -> None:
        with self._lock:
            self._data.clear()
            self._total_bytes = 0

    def satt(self, projekt_id: str, bild_id: str, png: bytes, utbredning: Utbredning) -> None:
        nyckel = (projekt_id.strip(), bild_id)
        budget = self._budget_bytes()
        storlek = len(png)
        with self._lock:
            gammal = self._data.pop(nyckel, None)
            if gammal is not None:
                self._total_bytes -= len(gammal[0])
            if budget <= 0:
                self._data.clear()
                self._total_bytes = 0
                return
            if storlek > budget:
                while self._data and self._total_bytes > budget:
                    _, (bort_png, _) = self._data.popitem(last=False)
                    self._total_bytes -= len(bort_png)
                return
            self._data[nyckel] = (png, utbredning)
            self._data.move_to_end(nyckel)
            self._total_bytes += storlek
            while self._data and (
                len(self._data) > self._max_poster or self._total_bytes > budget
            ):
                _, (bort_png, _) = self._data.popitem(last=False)
                self._total_bytes -= len(bort_png)

    def hamta(self, projekt_id: str, bild_id: str) -> tuple[bytes, Utbredning] | None:
        if not _BILD_ID_RE.match(bild_id):
            raise FlodenWebbFel("Ogiltigt bullerlager-id.", status_kod=400)
        if self._budget_bytes() <= 0:
            return None
        nyckel = (projekt_id.strip(), bild_id)
        with self._lock:
            post = self._data.get(nyckel)
            if post is not None:
                self._data.move_to_end(nyckel)
            return post


def _validera_projekt_finns(
    kartverktyg: KartverktygTjanst,
    projekt_tjanst: ProjektTjanst,
    projekt_id: str,
) -> str:
    pid = projekt_id.strip()
    if not pid:
        raise FlodenWebbFel("Projekt-id saknas eller är tomt.", status_kod=400)
    if pid == PROJEKT_ID:
        try:
            kartverktyg.kalla(pid)
            return pid
        except FlodenWebbFel:
            projekt_tjanst.markmodell_rutor(pid)
            return pid
    if not projekt_tjanst.ar_projekt(pid):
        raise FlodenWebbFel(f"Okänt projekt '{pid}'.", status_kod=404)
    return pid


def _rust_snabbkarna_aktiv(karna: str) -> bool:
    if karna != "nord2000":
        return False
    try:
        lage = rust_lage()
    except ValueError as exc:
        raise FlodenWebbFel(str(exc), status_kod=500) from exc
    if lage == "av":
        return False
    return rust_tillganglig()


def _valj_rust_raster_cell_m(
    px_k1: float,
    aktiv_bbox: tuple[float, float, float, float],
    max_rasterceller: int,
    *,
    mal_cell_m: float = 5.0,
) -> float:
    """Väljer K1-multipel ``<= mal_cell_m`` (om möjligt) inom ``max_rasterceller``."""
    ax0, ay0, ax1, ay1 = aktiv_bbox

    def _antal(c: float) -> int:
        if not (math.isfinite(c) and c > 0.0):
            raise FlodenWebbFel("Ogiltig rastercellstorlek för bulleranalys.", status_kod=400)
        try:
            x0, x1 = math.floor(ax0 / c + 1.0e-6) * c, math.ceil(ax1 / c - 1.0e-6) * c
            y0, y1 = math.floor(ay0 / c + 1.0e-6) * c, math.ceil(ay1 / c - 1.0e-6) * c
            return max(1, round((x1 - x0) / c)) * max(1, round((y1 - y0) / c))
        except OverflowError as exc:
            raise FlodenWebbFel("Rutnätet för bulleranalys svämmade över.", status_kod=400) from exc

    faktor = max(1, int(math.floor(mal_cell_m / px_k1 + 1.0e-9)))
    while _antal(faktor * px_k1) > max_rasterceller:
        faktor += 1
    return float(faktor * px_k1)


# ------------------------------------------------------------------ 3. Buller-skissanalys (U13)


def _projekt_k1_v2_rutor(
    kartverktyg: KartverktygTjanst,
    projekt_tjanst: ProjektTjanst,
    omrade_id: str,
) -> tuple[Path, ...]:
    """Löser upp projektets skrivskyddade K1 v2-rutor för K21-bullerlösaren."""
    try:
        kalla = kartverktyg.kalla(omrade_id)
    except FlodenWebbFel as exc:
        if omrade_id == PROJEKT_ID and exc.status_kod == 404:
            rutor = projekt_tjanst.markmodell_rutor(omrade_id)
        else:
            raise
    else:
        mall = (
            kalla.mallar.get("vatten")
            or kalla.mallar.get("dagsljus")
            or next(iter(kalla.mallar.values()), None)
        )
        if mall is None:
            raise FlodenWebbFel(f"Projektet '{omrade_id}' saknar K1-bas.", status_kod=404)
        rutor = tuple(r.mapp for r in mall.rutor if (r.mapp / "mark.tif").is_file())

    if not rutor:
        raise FlodenWebbFel(
            f"Projektet '{omrade_id}' saknar K1 v2-rutor för bulleranalys.",
            status_kod=404,
        )
    for mapp in rutor:
        if not (mapp / "terrang.tif").is_file():
            raise FlodenWebbFel(
                f"K1-rutan '{mapp.name}' saknar terrang.tif (K1 v2 krävs för buller.nord2000).",
                status_kod=400,
            )
    return rutor


def _bygg_rutscenario_fran_rutor(
    rutor: Sequence[Path],
    scenario_id: str,
) -> RutScenario:
    """Bygger ett `RutScenario` direkt ur befintliga K1-rutor utan att skriva i dem."""
    ruta_obj: list[Ruta] = []
    for mapp in rutor:
        ruta_obj.extend(las_bas(mapp))
    ruta_obj.sort(key=lambda r: r.ruta_id)
    nyckel = hashlib.sha256(
        json.dumps([[r.ruta_id, r.hash] for r in ruta_obj], separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return RutScenario(id=scenario_id, nyckel=nyckel, rutor=tuple(ruta_obj))


def _materialisera_efter_scenario(
    bas_rutor: Sequence[Path],
    andringar: Sequence[Mapping[str, Any]],
    tmp_rot: Path,
    scenario_namn: str,
) -> RutScenario:
    """Materialiserar K9-ändringar i en temporär katalog (helt skrivlös mot projektmappen)."""
    k9_andringar: list[Andring] = []
    for a in andringar:
        try:
            k9_andringar.append(Andring.fran_dict(a))
        except (ScenarioFel, KeyError, TypeError, ValueError, IndexError, OverflowError) as exc:
            raise FlodenWebbFel(
                f"Ogiltig K9-ändring för bulleranalys: {exc}", status_kod=400
            ) from exc

    bas_recept_hashes: list[str] = []
    for mapp in bas_rutor:
        rec = mapp / "recept.json"
        if rec.is_file():
            bas_recept_hashes.append(sha256_fil(rec))
    if not bas_recept_hashes:
        bas_recept_hashes = [r.hash for r in _bygg_rutscenario_fran_rutor(bas_rutor, "bas").rutor]

    k9_fil = skriv_scenario(
        Planscenario(
            scenario_id=scenario_namn,
            bas_recept=tuple(dict.fromkeys(bas_recept_hashes)),
            andringar=tuple(k9_andringar),
            beskrivning=f"Webb-buller scenario {scenario_namn}",
        ),
        tmp_rot / "scenario_k9.json",
    )

    if len(bas_rutor) == 1:
        bas_path = bas_rutor[0]
    else:
        bas_path = tmp_rot / "bas_rutor"
        bas_path.mkdir(parents=True, exist_ok=True)
        for mapp in bas_rutor:
            lank = bas_path / mapp.name
            if not lank.exists():
                lank.symlink_to(mapp)

    spec = ScenarioSpec(id=scenario_namn, bas=bas_path, k9=(k9_fil,))
    cache = ResultatCache(tmp_rot / "scenario_cache")
    try:
        return materialisera_scenario(spec, cache)
    except (
        RutScenarioFel,
        ScenarioFel,
        GeometriFel,
        KeyError,
        TypeError,
        ValueError,
        IndexError,
    ) as exc:
        raise FlodenWebbFel(
            f"Scenariot '{scenario_namn}' kunde inte materialiseras för bulleranalys: {exc}",
            status_kod=400,
        ) from exc


def _tak_mask_for_bullermosaik(
    mosaik: Mosaik,
    rutor: Sequence[Path],
) -> NDArray[np.bool_]:
    """Bygger garanterad byggnadstakmask på bullerrastrets rutnät (med fallback vid grov offset)."""
    try:
        return tak_mask(mosaik, rutor, kalla=takkalla_for_roll(ROLL_BULLER_LAEQ))
    except LagerFel:
        pass

    h, b = mosaik.raster.shape
    u = mosaik.utbredning
    px = mosaik.pixelstorlek_m
    bygg_poster = tuple(alla_byggnader(list(rutor)).values())
    if not bygg_poster:
        return np.zeros((h, b), dtype=np.bool_)

    polys = []
    for post in bygg_poster:
        try:
            poly = Polygon(post.polygon, holes=post.hal if post.hal else None)
            if not poly.is_empty:
                polys.append(poly)
        except (TypeError, ValueError):
            continue
    if not polys:
        return np.zeros((h, b), dtype=np.bool_)

    e_kol = u.x_min + (np.arange(b, dtype=np.float64) + 0.5) * px
    n_rad = u.y_max - (np.arange(h, dtype=np.float64) + 0.5) * px
    ge, gn = np.meshgrid(e_kol, n_rad)
    pts = shapely.points(ge.ravel(), gn.ravel())
    trad = shapely.STRtree(polys)
    traff, _ = trad.query(pts, predicate="intersects")
    mask = np.zeros(h * b, dtype=np.bool_)
    if traff.size > 0:
        mask[traff] = True
    return mask.reshape((h, b))


def _rendera_buller_lager(
    *,
    omrade_id: str,
    typ: str,
    bild_id: str,
    raster_f32: NDArray[np.float32],
    tak_m: NDArray[np.bool_],
    utbredning: Utbredning,
    cell_m: float,
    lo: float,
    hi: float,
    lager_cache: BullerLagerCache | None,
) -> dict[str, Any]:
    skillnad = typ == "skillnad"
    farg = farg_for_roll(ROLL_BULLER_LAEQ, skillnad=skillnad, lo=lo, hi=hi)
    etikett, enhet = etikett_och_enhet(ROLL_BULLER_LAEQ)
    har_tak = bool(np.any(tak_m))
    troskel = 0.5 if skillnad else 0.0
    try:
        bild = rita_bild(
            raster_f32,
            farg,
            lo=lo,
            hi=hi,
            troskel=troskel,
            dold=tak_m if har_tak else None,
        )
    except LagerFel as exc:
        raise FlodenWebbFel(f"Kunde inte rendera bullerlager: {exc}", status_kod=500) from exc

    if lager_cache is not None:
        lager_cache.satt(omrade_id, bild_id, bild.png, utbredning)

    kodat_proj = urllib.parse.quote(omrade_id, safe="")
    kodat_id = urllib.parse.quote(bild_id, safe="")
    return {
        "id": bild_id,
        "roll": ROLL_BULLER_LAEQ,
        "typ": typ,
        "etikett": etikett,
        "enhet": enhet,
        "farg": farg,
        "skala": {"min": float(-hi if skillnad else lo), "max": float(hi)},
        "teckenforklaring": teckenforklaring(farg, lo, hi, troskel=troskel),
        "utbredning": utbredning.som_dict(),
        "pixelstorlek_m": float(cell_m),
        "bredd_px": int(bild.bredd_px),
        "hojd_px": int(bild.hojd_px),
        "tak_maskat": har_tak,
        "png": f"/api/kartverktyg/{kodat_proj}/buller/{kodat_id}.png",
    }


def _kor_en_buller_scen(
    losare: BullerNord2000,
    scen: RutScenario,
    parametrar: Mapping[str, Any],
    utmapp: Path,
) -> tuple[dict[str, Any], dict[str, Any], Mosaik, NDArray[np.bool_]]:
    utmapp.mkdir(parents=True, exist_ok=True)
    kontext = LosarKontext(
        utmapp=utmapp,
        scenario=scen,
        parametrar=dict(parametrar),
        indata={},
        beroenden={},
    )
    try:
        losare.kor(kontext)
    except (BullerK21Fel, BullerRustFel, LosarFel, ValueError) as exc:
        raise FlodenWebbFel(str(exc), status_kod=400) from exc

    sam = json.loads((utmapp / "buller_sammanfattning.json").read_text(encoding="utf-8"))
    fasad = json.loads((utmapp / "fasad_buller.geojson").read_text(encoding="utf-8"))
    arr, geo = las_geotiff(utmapp / "ekvivalent_ljudniva_dba.tif")
    mosaik = Mosaik(
        raster=np.asarray(arr, dtype=np.float32),
        utbredning=Utbredning(
            x_min=float(geo.x_min),
            y_min=float(geo.y_min),
            x_max=float(geo.x_max),
            y_max=float(geo.y_max),
        ),
        pixelstorlek_m=float(geo.pixelstorlek_x),
    )
    tak_m = _tak_mask_for_bullermosaik(mosaik, [r.mapp for r in scen.rutor])

    if (
        NORD2000_KONFORM is not False
        or sam.get("nord2000_konform") is not False
        or sam.get("metodstatus") != "skiss"
        or sam.get("rapport_sparrad") is not RAPPORT_SPARRAD
    ):
        raise FlodenWebbFel(
            "Hård invariant bruten i buller.nord2000: nord2000_konform måste vara False, "
            "metodstatus 'skiss' och rapport_sparrad matcha RAPPORT_SPARRAD.",
            status_kod=500,
        )
    return sam, fasad, mosaik, tak_m


def _jamfor_buller_resultat(
    sam_fore: Mapping[str, Any],
    sam_efter: Mapping[str, Any],
    mosaik_fore: Mosaik,
    mosaik_efter: Mosaik,
    tak_fore: NDArray[np.bool_],
    tak_efter: NDArray[np.bool_],
) -> tuple[dict[str, Any], Mosaik | None]:
    diff_m = skillnad_mosaik(mosaik_fore, mosaik_efter)
    tak_gem = tak_fore | tak_efter
    min_delta: float | None = None
    max_delta: float | None = None
    medel_delta: float | None = None
    max_dampning: float | None = None
    antal_jamforda = 0
    if diff_m is not None:
        arr_ren = np.where(tak_gem, np.float32(np.nan), diff_m.raster)
        diff_m = Mosaik(arr_ren, diff_m.utbredning, diff_m.pixelstorlek_m)
        giltig = arr_ren[np.isfinite(arr_ren)]
        antal_jamforda = int(giltig.size)
        if giltig.size > 0:
            min_v = float(np.min(giltig))
            max_v = float(np.max(giltig))
            min_delta = round(min_v, 4)
            max_delta = round(max_v, 4)
            medel_delta = round(float(np.mean(giltig)), 4)
            max_dampning = round(max(0.0, -min_v), 4)

    def _delta(nyckel: str) -> float | None:
        a = sam_fore.get(nyckel)
        b = sam_efter.get(nyckel)
        if isinstance(a, int | float) and isinstance(b, int | float):
            return round(float(b) - float(a), 4)
        return None

    ts_fore = sam_fore.get("tyst_sida")
    ts_efter = sam_efter.get("tyst_sida")
    delta_klarar_2015_216: int | None = None
    if isinstance(ts_fore, Mapping) and isinstance(ts_efter, Mapping):
        kf = ts_fore.get("antal_klarar_2015_216")
        ke = ts_efter.get("antal_klarar_2015_216")
        if isinstance(kf, int) and isinstance(ke, int):
            delta_klarar_2015_216 = ke - kf

    jamforelse: dict[str, Any] = {
        "delta_laeq_max_dba": _delta("laeq_max_dba"),
        "delta_laeq_medel_dba": _delta("laeq_medel_dba"),
        "delta_laeq_energimedel_dba": _delta("laeq_energimedel_dba"),
        "delta_andel_over_55_dba_pct": _delta("andel_over_55_dba_pct"),
        "delta_andel_over_60_dba_pct": _delta("andel_over_60_dba_pct"),
        "delta_fasad_laeq_max_dba": _delta("fasad_laeq_max_dba"),
        "delta_fasad_laeq_medel_dba": _delta("fasad_laeq_medel_dba"),
        "delta_fasad_lafmax_max_dba": _delta("fasad_lafmax_max_dba"),
        "delta_klarar_2015_216": delta_klarar_2015_216,
        "min_delta_dba": min_delta,
        "max_delta_dba": max_delta,
        "medel_delta_dba": medel_delta,
        "max_dampning_dba": max_dampning,
        "antal_jamforda_celler": antal_jamforda,
        "nord2000_konform": False,
        "metodstatus": BULLER_METODSTATUS,
        "rapport_sparrad": RAPPORT_SPARRAD,
    }
    return jamforelse, diff_m


def _projekt_fokus_avgransning_3011(
    kartverktyg: KartverktygTjanst,
    omrade_id: str,
) -> tuple[float, float, float, float] | None:
    """Läser projektets fokusavgränsning (`avgransning_3011`) ur `projekt.json` eller `kalla`."""
    try:
        pmapp = kartverktyg.projektmapp(omrade_id)
    except FlodenWebbFel:
        pmapp = None
    if pmapp is not None:
        pfil = pmapp / "projekt.json"
        if pfil.is_file():
            try:
                raw = json.loads(pfil.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw = None
            if isinstance(raw, Mapping):
                avgr = raw.get("avgransning_3011")
                if isinstance(avgr, Sequence) and len(avgr) == 4:
                    try:
                        vals = tuple(float(v) for v in avgr)
                        if (
                            all(math.isfinite(v) for v in vals)
                            and vals[0] < vals[2]
                            and vals[1] < vals[3]
                        ):
                            return (vals[0], vals[1], vals[2], vals[3])
                    except (TypeError, ValueError, OverflowError):
                        pass
    try:
        kalla = kartverktyg.kalla(omrade_id)
    except FlodenWebbFel:
        return None
    if kalla.avgransning is not None and len(kalla.avgransning) == 4:
        x0, y0, x1, y1 = (float(v) for v in kalla.avgransning)
        if all(math.isfinite(v) for v in (x0, y0, x1, y1)) and x0 < x1 and y0 < y1:
            return (x0, y0, x1, y1)
    return None


def _berakna_buller_utsnitt_3011(
    fokus_avgr: tuple[float, float, float, float] | None,
    vagsegment: Sequence[Mapping[str, Any]],
    bullerskarmar: Sequence[Mapping[str, Any]],
    k1_bbox: tuple[float, float, float, float],
    *,
    marginal_m: float = STANDARD_BULLER_FOKUS_MARGINAL_M,
) -> tuple[list[float] | None, list[float] | None]:
    """Beräknar `(utsnitt_3011, fasad_utsnitt_3011)` beskuret till fokus + vägsegment + marginal."""
    kx0, ky0, kx1, ky1 = k1_bbox
    k1_area = max(1.0, (kx1 - kx0) * (ky1 - ky0))

    if fokus_avgr is None:
        return None, None

    e0, n0, e1, n1 = fokus_avgr
    for seg in vagsegment:
        for pt in seg.get("koordinater", ()):
            pe, pn = float(pt[0]), float(pt[1])
            e0 = min(e0, pe)
            e1 = max(e1, pe)
            n0 = min(n0, pn)
            n1 = max(n1, pn)
    for sk in bullerskarmar:
        for pt in sk.get("koordinater", ()):
            pe, pn = float(pt[0]), float(pt[1])
            e0 = min(e0, pe)
            e1 = max(e1, pe)
            n0 = min(n0, pn)
            n1 = max(n1, pn)

    ux0 = max(kx0, e0 - marginal_m)
    uy0 = max(ky0, n0 - marginal_m)
    ux1 = min(kx1, e1 + marginal_m)
    uy1 = min(ky1, n1 + marginal_m)
    if ux1 <= ux0 or uy1 <= uy0:
        return None, None

    utsnitt_area = (ux1 - ux0) * (uy1 - uy0)
    utsnitt = [ux0, uy0, ux1, uy1] if utsnitt_area < 0.95 * k1_area else None

    fx0 = max(kx0, fokus_avgr[0])
    fy0 = max(ky0, fokus_avgr[1])
    fx1 = min(kx1, fokus_avgr[2])
    fy1 = min(ky1, fokus_avgr[3])
    fasad_area = max(0.0, fx1 - fx0) * max(0.0, fy1 - fy0)
    fasad_utsnitt = (
        [fx0, fy0, fx1, fy1] if (fx1 > fx0 and fy1 > fy0 and fasad_area < 0.95 * k1_area) else None
    )
    return utsnitt, fasad_utsnitt


def _total_vaglangd_m(
    vagsegment: Sequence[Mapping[str, Any]],
    klipp_bbox: tuple[float, float, float, float] | None = None,
) -> float:
    from gemensamt.geometri_klipp import klipp_polylinje_till_box

    tot = 0.0
    for seg in vagsegment:
        koord = [(float(pt[0]), float(pt[1])) for pt in seg.get("koordinater", ())]
        delar = klipp_polylinje_till_box(koord, *klipp_bbox) if klipp_bbox is not None else [koord]
        for del_pts in delar:
            tot += sum(
                math.hypot(p1[0] - p0[0], p1[1] - p0[1])
                for p0, p1 in zip(del_pts[:-1], del_pts[1:], strict=True)
            )
    return tot


def _begransa_segment_langd(vag_l: float, lo: float, hi: float, delare: float) -> float:
    return (
        float(hi)
        if not math.isfinite(vag_l)
        else float(min(hi, max(lo, math.ceil(vag_l / delare))))
    )


def kor_buller_analys(
    kartverktyg: KartverktygTjanst,
    projekt_tjanst: ProjektTjanst,
    payload: Mapping[str, Any],
    *,
    lager_cache: BullerLagerCache | None = None,
) -> dict[str, Any]:
    """Deterministisk buller-skissanalys (U13) med `buller.nord2000` (`POST /api/analys/buller`)."""
    omrade_ra = payload.get("omrade_id")
    if omrade_ra is None or omrade_ra == "":
        omrade_ra = payload.get("projekt_id")
    if not isinstance(omrade_ra, str) or not omrade_ra.strip():
        raise FlodenWebbFel("Obligatoriskt fält 'omrade_id' saknas eller är tomt.", status_kod=400)
    omrade_id = _validera_projekt_finns(kartverktyg, projekt_tjanst, omrade_ra.strip())

    scenario_ra = payload.get("scenario")
    scenario: str | None = None
    if scenario_ra is not None and scenario_ra != "":
        if not isinstance(scenario_ra, str) or not scenario_ra.strip():
            raise FlodenWebbFel(
                "Fältet 'scenario' måste vara ett sparat scenarios id (text).", status_kod=400
            )
        scenario = scenario_ra.strip()

    inline_ritlager = payload.get("ritlager")
    if inline_ritlager is not None and not isinstance(inline_ritlager, Mapping):
        raise FlodenWebbFel("Fältet 'ritlager' måste vara ett K50-JSON-objekt.", status_kod=400)
    inline_andringar = payload.get("andringar")
    if inline_andringar is not None and not isinstance(inline_andringar, list):
        raise FlodenWebbFel(
            "Fältet 'andringar' måste vara en lista av K9-ändringar.", status_kod=400
        )

    webb_nycklar = {"omrade_id", "projekt_id", "scenario", "ritlager", "andringar"}
    losar_param_in = {k: v for k, v in payload.items() if k not in webb_nycklar}
    webb_skiss_varningar: list[str] = []

    begard_karna = str(losar_param_in.get("karna", "nord2000"))
    rust_aktiv = _rust_snabbkarna_aktiv(begard_karna)

    if "reflexordning" not in losar_param_in:
        if rust_aktiv:
            losar_param_in["reflexordning"] = 1
        else:
            losar_param_in["reflexordning"] = 0
            webb_skiss_varningar.append(
                "Snabbskiss i Steg 2 använder direkta banor och skärmning (reflexordning=0) för "
                "låg svarstid och begränsad minnesanvändning; ange reflexordning=1 uttryckligen "
                "för första ordningens fasadreflexer."
            )

    losare = BullerNord2000()
    try:
        validerade_param = losare.validera_parametrar(losar_param_in)
    except (BullerK21Fel, LosarFel, ValueError) as exc:
        raise FlodenWebbFel(str(exc), status_kod=400) from exc

    max_k1_celler = max_buller_celler()
    max_raster = max_buller_rasterceller()
    max_fasad = max_buller_fasadpunkter()
    if (
        "max_rasterceller" in losar_param_in
        and int(validerade_param["max_rasterceller"]) > max_raster
    ):
        raise FlodenWebbFel(
            f"Begärt 'max_rasterceller' ({validerade_param['max_rasterceller']}) överstiger "
            f"serverns gräns på {max_raster} mottagarceller "
            f"({FLODEN_MAX_BULLER_RASTERCELLER_ENV}). "
            "Minska max_rasterceller eller öka raster_cell_m.",
            status_kod=400,
        )
    if (rust_aktiv and "max_rasterceller" not in losar_param_in) or (
        int(validerade_param["max_rasterceller"]) > max_raster
    ):
        validerade_param["max_rasterceller"] = max_raster

    if (
        "max_fasadpunkter" in losar_param_in
        and validerade_param["max_fasadpunkter"] is not None
        and int(validerade_param["max_fasadpunkter"]) > max_fasad
    ):
        raise FlodenWebbFel(
            f"Begärt 'max_fasadpunkter' ({validerade_param['max_fasadpunkter']}) överstiger "
            f"serverns gräns på {max_fasad} fasadpunkter ({FLODEN_MAX_BULLER_FASADPUNKTER_ENV}). "
            "Minska max_fasadpunkter eller öka fasad_steg_m.",
            status_kod=400,
        )

    rutor = _projekt_k1_v2_rutor(kartverktyg, projekt_tjanst, omrade_id)

    hojd_k1, bredd_k1, x0_k1, y1_k1, px_k1, _ = _uppskatta_k1_mosaik_celler(
        rutor, filnamn="terrang.tif", krav_samma_rutnat=False
    )
    n_k1_celler = hojd_k1 * bredd_k1
    if n_k1_celler > max_k1_celler:
        rut_txt = "ruta" if len(rutor) == 1 else "rutor"
        raise FlodenWebbFel(
            f"Projektområdet omfattar {n_k1_celler} celler ({len(rutor)} {rut_txt}), vilket "
            f"överstiger serverns minnesgräns på {max_k1_celler} celler för bulleranalys "
            f"({FLODEN_MAX_BULLER_CELLER_ENV}). Välj ett mindre projektområde eller kör på en "
            "maskin med mer RAM.",
            status_kod=400,
        )

    k1_bbox = (x0_k1, y1_k1 - hojd_k1 * px_k1, x0_k1 + bredd_k1 * px_k1, y1_k1)
    if "utsnitt_3011" not in losar_param_in:
        fokus_avgr = _projekt_fokus_avgransning_3011(kartverktyg, omrade_id)
        auto_utsnitt, auto_fasad_utsnitt = _berakna_buller_utsnitt_3011(
            fokus_avgr,
            validerade_param["vagsegment"],
            validerade_param["bullerskarmar"],
            k1_bbox,
        )
        if auto_utsnitt is not None:
            validerade_param["utsnitt_3011"] = auto_utsnitt
            webb_skiss_varningar.append(
                f"Beräkningsutsnittet beskars till projektets fokusområde och aktiva vägsegment "
                f"med {STANDARD_BULLER_FOKUS_MARGINAL_M:g} m marginal."
            )
        if "fasad_utsnitt_3011" not in losar_param_in and auto_fasad_utsnitt is not None:
            validerade_param["fasad_utsnitt_3011"] = auto_fasad_utsnitt

    aktiv_bbox = (
        tuple(float(v) for v in validerade_param["utsnitt_3011"])
        if validerade_param["utsnitt_3011"] is not None
        else k1_bbox
    )
    ax0 = max(k1_bbox[0], aktiv_bbox[0])
    ay0 = max(k1_bbox[1], aktiv_bbox[1])
    ax1 = min(k1_bbox[2], aktiv_bbox[2])
    ay1 = min(k1_bbox[3], aktiv_bbox[3])
    if ax1 <= ax0 or ay1 <= ay0:
        ax0, ay0, ax1, ay1 = k1_bbox

    try:
        bygg_i_utsnitt = [
            bp
            for bp in alla_byggnader(list(rutor)).values()
            if max(pt[0] for pt in bp.polygon) >= ax0
            and min(pt[0] for pt in bp.polygon) <= ax1
            and max(pt[1] for pt in bp.polygon) >= ay0
            and min(pt[1] for pt in bp.polygon) <= ay1
        ]
    except GeometriFel:
        bygg_i_utsnitt = []
    n_bygg_utsnitt = len(bygg_i_utsnitt)

    if rust_aktiv:
        if "raster_cell_m" not in losar_param_in:
            max_rc = int(validerade_param["max_rasterceller"])
            validerade_param["raster_cell_m"] = _valj_rust_raster_cell_m(
                px_k1, (ax0, ay0, ax1, ay1), max_rc, mal_cell_m=5.0
            )
        if "fasad_steg_m" not in losar_param_in:
            validerade_param["fasad_steg_m"] = _WEBB_RUST_FASAD_STEG_M
        if "max_fasadpunkter" not in losar_param_in or validerade_param["max_fasadpunkter"] is None:
            validerade_param["max_fasadpunkter"] = max_fasad
        if "segment_langd_m" not in losar_param_in:
            vag_l = _total_vaglangd_m(validerade_param["vagsegment"], (ax0, ay0, ax1, ay1))
            if n_bygg_utsnitt > _WEBB_TAT_BYGGNADER_TROSKEL:
                validerade_param["segment_langd_m"] = _begransa_segment_langd(
                    vag_l, 20.0, 25.0, 40.0
                )
            elif vag_l > 400.0:
                validerade_param["segment_langd_m"] = _begransa_segment_langd(
                    vag_l, 10.0, 25.0, 40.0
                )
    else:
        if n_bygg_utsnitt > _WEBB_TAT_BYGGNADER_TROSKEL:
            if "fasad_steg_m" not in losar_param_in:
                validerade_param["fasad_steg_m"] = _WEBB_SKISS_FASAD_STEG_M
            if "max_vaningar" not in losar_param_in:
                validerade_param["max_vaningar"] = _WEBB_SKISS_MAX_VANINGAR
            if "max_fasadpunkter" not in losar_param_in:
                validerade_param["max_fasadpunkter"] = _WEBB_SKISS_TAT_MAX_FASADPUNKTER
            if "segment_langd_m" not in losar_param_in:
                vag_l = _total_vaglangd_m(validerade_param["vagsegment"], (ax0, ay0, ax1, ay1))
                validerade_param["segment_langd_m"] = _begransa_segment_langd(
                    vag_l, _WEBB_SKISS_TAT_SEGMENT_MIN_M, _WEBB_SKISS_TAT_SEGMENT_MAX_M, 6.0
                )
            if "raster_cell_m" not in losar_param_in and "max_rasterceller" not in losar_param_in:
                validerade_param["max_rasterceller"] = min(
                    int(validerade_param["max_rasterceller"]), _WEBB_SKISS_TAT_MAX_RASTERCELLER
                )
            webb_skiss_varningar.append(
                f"Tät kvartersstad ({n_bygg_utsnitt} byggnader i beräkningsutsnittet): webbskiss "
                f"använder fasad_steg_m={validerade_param['fasad_steg_m']:g} m, "
                f"max_vaningar={validerade_param['max_vaningar']} och "
                f"segment_langd_m={validerade_param['segment_langd_m']:g} m för snabb och "
                "minnessnål beräkning."
            )
        elif n_bygg_utsnitt > _WEBB_MEDEL_BYGGNADER_TROSKEL:
            if "fasad_steg_m" not in losar_param_in:
                validerade_param["fasad_steg_m"] = _WEBB_SKISS_FASAD_STEG_M
            if "max_vaningar" not in losar_param_in:
                validerade_param["max_vaningar"] = _WEBB_SKISS_MAX_VANINGAR
            if "max_fasadpunkter" not in losar_param_in:
                validerade_param["max_fasadpunkter"] = _WEBB_SKISS_MEDEL_MAX_FASADPUNKTER

    if validerade_param["raster_cell_m"] is not None:
        cell_beg = float(validerade_param["raster_cell_m"])
        try:
            est_mott = (
                max(1, math.ceil((ax1 - ax0) / cell_beg))
                * max(1, math.ceil((ay1 - ay0) / cell_beg))
            )
        except OverflowError as exc:
            raise FlodenWebbFel(
                f"Vald raster_cell_m={cell_beg:g} m är för liten.", status_kod=400
            ) from exc
        if est_mott > max_raster:
            raise FlodenWebbFel(
                f"Vald raster_cell_m={cell_beg:g} m ger ca {est_mott} mottagarceller över "
                f"projektområdet, vilket överstiger serverns gräns på {max_raster} mottagarceller "
                f"({FLODEN_MAX_BULLER_RASTERCELLER_ENV}). Öka raster_cell_m eller minska området.",
                status_kod=400,
            )

    sc_pack: tuple[list[dict[str, Any]], str] | None = None
    if scenario is not None or inline_ritlager is not None or inline_andringar is not None:
        proj_geom = _ladda_projekt_geometri(
            kartverktyg,
            projekt_tjanst,
            omrade_id,
            krav_v2_terrang=True,
            max_celler=max_k1_celler,
            max_celler_kontext="bulleranalys",
            max_celler_env=FLODEN_MAX_BULLER_CELLER_ENV,
        )
        sc_pack = _ladda_scenario_andringar(
            kartverktyg,
            proj_geom,
            scenario,
            inline_ritlager=inline_ritlager,
            inline_andringar=inline_andringar,
        )

    with tempfile.TemporaryDirectory(prefix="floden-buller-") as tmp_str:
        tmp_rot = Path(tmp_str)
        fore_scen = _bygg_rutscenario_fran_rutor(rutor, "fore")
        sam_fore, fasad_fore, mosaik_fore, tak_fore = _kor_en_buller_scen(
            losare, fore_scen, validerade_param, tmp_rot / "fore"
        )

        sam_efter = fasad_efter = mosaik_efter = tak_efter = jamforelse = diff_mosaik = None
        sc_nyckel = "nulage"
        if sc_pack is not None:
            andringar, sc_nyckel = sc_pack
            efter_scen = _materialisera_efter_scenario(
                rutor, andringar, tmp_rot / "efter_mat", scenario or f"forslag-{sc_nyckel[:8]}"
            )
            sam_efter, fasad_efter, mosaik_efter, tak_efter = _kor_en_buller_scen(
                losare, efter_scen, validerade_param, tmp_rot / "efter"
            )
            jamforelse, diff_mosaik = _jamfor_buller_resultat(
                sam_fore, sam_efter, mosaik_fore, mosaik_efter, tak_fore, tak_efter
            )

    signatur = {
        "omrade_id": omrade_id,
        "fore": fore_scen.nyckel[:16],
        "sc": sc_nyckel,
        "param": validerade_param,
    }
    bas_tag = hashlib.sha256(
        json.dumps(signatur, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:12]

    rastren_skala = [np.where(tak_fore, np.float32(np.nan), mosaik_fore.raster)]
    if mosaik_efter is not None and tak_efter is not None:
        rastren_skala.append(np.where(tak_efter, np.float32(np.nan), mosaik_efter.raster))
    lo, hi = varde_intervall(rastren_skala)
    if lo == hi and hi > 0.0:
        lo = max(0.0, lo - 5.0)
        hi = hi + 5.0

    lager: dict[str, dict[str, Any] | None] = {
        "ekvivalent_ljudniva_dba_fore": _rendera_buller_lager(
            omrade_id=omrade_id, typ="bas", bild_id=f"bl_{bas_tag}_laeq_fore",
            raster_f32=mosaik_fore.raster, tak_m=tak_fore,
            utbredning=mosaik_fore.utbredning, cell_m=mosaik_fore.pixelstorlek_m,
            lo=lo, hi=hi, lager_cache=lager_cache,
        ),
        "ekvivalent_ljudniva_dba_efter": None,
        "ekvivalent_ljudniva_dba_skillnad": None,
    }

    if mosaik_efter is not None and tak_efter is not None:
        lager["ekvivalent_ljudniva_dba_efter"] = _rendera_buller_lager(
            omrade_id=omrade_id, typ="scenario", bild_id=f"bl_{bas_tag}_laeq_efter",
            raster_f32=mosaik_efter.raster, tak_m=tak_efter,
            utbredning=mosaik_efter.utbredning, cell_m=mosaik_efter.pixelstorlek_m,
            lo=lo, hi=hi, lager_cache=lager_cache,
        )
    if diff_mosaik is not None and tak_efter is not None:
        d_lo, d_hi = varde_intervall([diff_mosaik.raster])
        lager["ekvivalent_ljudniva_dba_skillnad"] = _rendera_buller_lager(
            omrade_id=omrade_id, typ="skillnad", bild_id=f"bl_{bas_tag}_laeq_skillnad",
            raster_f32=diff_mosaik.raster, tak_m=tak_fore | tak_efter,
            utbredning=diff_mosaik.utbredning, cell_m=diff_mosaik.pixelstorlek_m,
            lo=0.0, hi=max(abs(d_lo), abs(d_hi), 1.0), lager_cache=lager_cache,
        )

    aktiv_sam = dict(sam_efter if sam_efter is not None else sam_fore)
    aktiv_sam["nord2000_konform"] = False
    aktiv_sam["metodstatus"] = BULLER_METODSTATUS
    aktiv_sam["rapport_sparrad"] = RAPPORT_SPARRAD
    aktiv_fasad = fasad_efter if fasad_efter is not None else fasad_fore
    aktiv_lager = lager["ekvivalent_ljudniva_dba_efter"] or lager["ekvivalent_ljudniva_dba_fore"]
    varningar = list(dict.fromkeys([
        SKISSVARNING, *webb_skiss_varningar,
        *(sam_fore.get("varningar") or ()), *((sam_efter or {}).get("varningar") or ()),
    ]))

    return {
        "format": FORMAT_BULLER_WEBB,
        "k21_format": FORMAT_BULLER_K21,
        "koordinatsystem": KOORDINATSYSTEM_EPSG,
        "hojdsystem": HOJDSYSTEM,
        "omrade_id": omrade_id,
        "scenario": scenario,
        "nord2000_konform": False,
        "metodstatus": BULLER_METODSTATUS,
        "rapport_sparrad": RAPPORT_SPARRAD,
        "markning": SKISSMARKNING_K21,
        "skissvarning": SKISSVARNING,
        "sammanfattning": aktiv_sam,
        "fore": sam_fore,
        "efter": sam_efter,
        "jamforelse": jamforelse,
        "fasad_buller": aktiv_fasad,
        "fasad_buller_fore": fasad_fore,
        "fasad_buller_efter": fasad_efter,
        "lager": lager,
        "png": aktiv_lager["png"] if aktiv_lager is not None else None,
        "varningar": varningar,
    }


# ----------------------------------------------------------------- 4. Projektets väglänkar & trafik


def _klassificera_trafik_kallmarke(
    adt_fordon_dygn: float | None,
    adt_kalla: str | None,
    *,
    egen_justering: bool,
    vaghallare: str | None = None,
) -> str | None:
    """Kort källmärke för UI: `'NVDB'`, `'Kommun'`, `'Egen'` eller `None` när ÅDT saknas."""
    if adt_fordon_dygn is None:
        return None
    if egen_justering:
        return "Egen"
    k = (adt_kalla or "").strip().lower()
    if "egen" in k:
        return "Egen"
    if any(ord_ in k for ord_ in ("nvdb", "trafikverket", "lastkajen", "statlig")):
        return "NVDB"
    if any(
        ord_ in k
        for ord_ in ("kommun", "göteborg", "goteborg", "stockholm", "åmvd", "amvd", "stad")
    ):
        return "Kommun"
    if (vaghallare or "").strip().lower() == "statlig":
        return "NVDB"
    return "Kommun"


def _losa_projekt_trafik_kontext(
    projekt_mapp: Path,
    *,
    geo_rot: str | Path | None,
    manifest_fil: str | Path | None,
    bbox_3011: tuple[float, float, float, float] | None,
) -> tuple[str, Path | None, tuple[float, float, float, float] | None, str | None]:
    """Läser projektmetadata och löser upp geografimanifest + avgränsning i EPSG:3011."""
    if not projekt_mapp.is_dir():
        raise FlodenWebbFel(f"Projektmappen '{projekt_mapp.name}' finns inte.", status_kod=404)

    projekt_id = projekt_mapp.name
    geo_ref: str | None = None
    eff_bbox = bbox_3011
    eff_manifest: Path | None = Path(manifest_fil) if manifest_fil is not None else None

    proj_fil = projekt_mapp / "projekt.json"
    if proj_fil.is_file():
        try:
            proj = json.loads(proj_fil.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise FlodenWebbFel(
                f"Projektfilen '{proj_fil.name}' kunde inte läsas: {exc}", status_kod=409
            ) from exc
        if isinstance(proj, Mapping):
            rid = proj.get("register_id") or proj.get("projekt_id")
            if isinstance(rid, str) and rid.strip():
                projekt_id = rid.strip()
            ref_ra = proj.get("geografi")
            if isinstance(ref_ra, str) and ref_ra.strip():
                geo_ref = ref_ra.strip()
            if eff_bbox is None:
                avgr_ra = proj.get("avgransning_3011")
                if isinstance(avgr_ra, Sequence) and len(avgr_ra) == 4:
                    try:
                        vals = tuple(float(v) for v in avgr_ra)
                        if (
                            all(math.isfinite(v) for v in vals)
                            and vals[0] < vals[2]
                            and vals[1] < vals[3]
                        ):
                            eff_bbox = (vals[0], vals[1], vals[2], vals[3])
                    except (TypeError, ValueError, OverflowError):
                        pass
            if eff_manifest is None and geo_ref is not None and geo_rot is not None:
                try:
                    gid, gver = tolka_ref(geo_ref)
                except GeografiFel as exc:
                    raise FlodenWebbFel(str(exc), status_kod=409) from exc
                kandidat = versionsmapp(Path(geo_rot), gid, gver) / "manifest.json"
                if kandidat.is_file():
                    eff_manifest = kandidat
            if eff_manifest is None:
                mf_ra = proj.get("geografi_manifest")
                if isinstance(mf_ra, str) and mf_ra.strip():
                    kandidat = Path(mf_ra.strip())
                    if kandidat.is_file():
                        eff_manifest = kandidat

    return projekt_id, eff_manifest, eff_bbox, geo_ref


def hamta_projekt_trafik(
    projekt_mapp: str | Path,
    *,
    geo_rot: str | Path | None = None,
    manifest_fil: str | Path | None = None,
    bbox_3011: tuple[float, float, float, float] | None = None,
) -> dict[str, Any]:
    """`GET /api/projekt/<id>/trafik`: returnerar projektets klippta väglänkar som GeoJSON."""
    mapp = Path(projekt_mapp)
    projekt_id, eff_manifest, eff_bbox, geo_ref = _losa_projekt_trafik_kontext(
        mapp, geo_rot=geo_rot, manifest_fil=manifest_fil, bbox_3011=bbox_3011
    )

    try:
        justeringar = las_projekt_trafik_justeringar(mapp)
    except GeografiFel as exc:
        raise FlodenWebbFel(str(exc), status_kod=409) from exc

    har_trafiklager = False
    trafik_sha: str | None = None
    lager_kalla: str | None = None
    lager_licens: str | None = None
    varningar: list[str] = []
    bas_lankar: tuple[TrafikLank, ...] = ()

    if eff_manifest is not None:
        try:
            mf_raw = json.loads(eff_manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise FlodenWebbFel(
                f"Geografimanifestet kunde inte läsas: {exc}", status_kod=409
            ) from exc
        if isinstance(mf_raw, Mapping) and "trafik" in (mf_raw.get("lager") or {}):
            try:
                lager = las_trafik_lager(eff_manifest, bbox_3011=eff_bbox)
            except GeografiFel as exc:
                raise FlodenWebbFel(str(exc), status_kod=409) from exc
            har_trafiklager = True
            geo_ref, trafik_sha = lager.ref, lager.trafik_sha256
            lager_kalla, lager_licens, bas_lankar = lager.kalla, lager.licens, lager.lankar
        else:
            varningar.append(
                "Projektets geografi saknar trafiklager (lager.trafik); rita väg manuellt eller "
                "mappa om geografin med trafikdata."
            )
    else:
        varningar.append(
            "Inget geografimanifest med trafiklager kopplat till projektet; rita väg manuellt "
            "på kartan."
        )

    features: list[dict[str, Any]] = []
    antal_med_adt = antal_med_prognos = antal_egna = antal_osakra = 0
    for lk in bas_lankar:
        just = justeringar.get(lk.lank_id)
        egen_adt = just is not None and just.adt_fordon_dygn is not None
        egen_prognos = just is not None and just.prognos_adt_fordon_dygn is not None
        egen_hast = just is not None and just.hastighet_km_h is not None
        egen_tung = just is not None and just.andel_tung_pct is not None
        har_egen = bool(egen_adt or egen_prognos or egen_hast or egen_tung)
        eff_adt = just.adt_fordon_dygn if (just is not None and egen_adt) else lk.adt_fordon_dygn
        eff_prognos = just.prognos_adt_fordon_dygn if just is not None else None
        eff_hast = just.hastighet_km_h if (just is not None and egen_hast) else lk.hastighet_km_h
        eff_tung = just.andel_tung_pct if (just is not None and egen_tung) else lk.andel_tung_pct
        if eff_adt is None and eff_prognos is None:
            eff_tung, eff_kalla = None, None
        elif har_egen:
            eff_kalla = just.kalla if just is not None else STANDARD_EGEN_KALLA
        else:
            eff_kalla = lk.adt_kalla
        eff_osaker = False if egen_adt else bool(lk.osaker)
        kallmarke = _klassificera_trafik_kallmarke(
            eff_adt if eff_adt is not None else eff_prognos,
            eff_kalla, egen_justering=har_egen, vaghallare=lk.vaghallare,
        )
        antal_med_adt += int(eff_adt is not None)
        antal_med_prognos += int(eff_prognos is not None)
        antal_egna += int(har_egen)
        antal_osakra += int(eff_osaker)
        koord_ut = [[round(e, 3), round(n, 3)] for e, n in lk.koordinater_3011]
        features.append({
            "type": "Feature", "id": lk.lank_id,
            "geometry": {"type": "LineString", "coordinates": koord_ut},
            "properties": {
                "lank_id": lk.lank_id, "gatunamn": lk.gatunamn, "vagnummer": lk.vagnummer,
                "vaghallare": lk.vaghallare, "hastighet_km_h": eff_hast, "korfalt": lk.korfalt,
                "adt_fordon_dygn": eff_adt, "prognos_adt_fordon_dygn": eff_prognos,
                "andel_tung_pct": eff_tung, "matar": lk.matar, "adt_kalla": eff_kalla,
                "kallmarke": kallmarke, "osaker": eff_osaker, "har_adt": eff_adt is not None,
                "egen_justering": har_egen, "original_adt_fordon_dygn": lk.adt_fordon_dygn,
                "original_hastighet_km_h": lk.hastighet_km_h,
                "original_andel_tung_pct": lk.andel_tung_pct, "original_adt_kalla": lk.adt_kalla,
                "kommentar": just.kommentar if just is not None else None,
            },
        })

    return {
        "type": "FeatureCollection",
        "format": FORMAT_PROJEKT_TRAFIK_WEBB,
        "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::3011"}},
        "koordinatsystem": KOORDINATSYSTEM_EPSG,
        "projekt_id": projekt_id,
        "har_trafiklager": har_trafiklager,
        "geografi": geo_ref,
        "trafik_lager_sha256": trafik_sha,
        "kalla": lager_kalla,
        "licens": lager_licens,
        "sammanfattning": {
            "antal_lankar": len(features),
            "antal_med_adt": antal_med_adt,
            "antal_utan_adt": len(features) - antal_med_adt,
            "antal_med_prognos": antal_med_prognos,
            "antal_egna_justeringar": antal_egna,
            "antal_osakra": antal_osakra,
        },
        "features": features,
        "varningar": varningar,
    }


def spara_projekt_trafik(
    projekt_mapp: str | Path,
    kropp: bytes | Mapping[str, Any],
    *,
    geo_rot: str | Path | None = None,
    manifest_fil: str | Path | None = None,
    bbox_3011: tuple[float, float, float, float] | None = None,
) -> dict[str, Any]:
    """`POST /api/projekt/<id>/trafik`: validerar och sparar projektets ÅDT-/prognosredigeringar."""
    mapp = Path(projekt_mapp)
    if not mapp.is_dir():
        raise FlodenWebbFel(f"Projektmappen '{mapp.name}' finns inte.", status_kod=404)

    if isinstance(kropp, bytes | bytearray):
        if len(kropp) > MAX_PROJEKT_TRAFIK_BYTES:
            raise FlodenWebbFel(
                f"Trafikbegäran överskrider maxgränsen ({MAX_PROJEKT_TRAFIK_BYTES} byte).",
                status_kod=413,
            )
        payload: Mapping[str, Any] = tolka_json_kropp(bytes(kropp))
    elif isinstance(kropp, Mapping):
        payload = kropp
    else:
        raise FlodenWebbFel("Begäranskroppen måste vara JSON.", status_kod=400)

    poster_ra = payload.get("justeringar")
    if poster_ra is None:
        poster_ra = payload.get("poster")
    if poster_ra is None:
        poster_ra = payload.get("lankar")
    if poster_ra is None:
        raise FlodenWebbFel(
            "Obligatoriskt fält 'justeringar' (lista eller objekt per lank_id) saknas.",
            status_kod=400,
        )

    ersatt = bool(payload.get("ersatt", False))
    try:
        aktuella: dict[str, ProjektTrafikJustering] = (
            {} if ersatt else las_projekt_trafik_justeringar(mapp)
        )
    except GeografiFel as exc:
        raise FlodenWebbFel(str(exc), status_kod=409) from exc

    def _hantera_en_post(obj: Any, fallback_id: str | None = None) -> None:
        if not isinstance(obj, Mapping):
            raise FlodenWebbFel("Varje trafikjustering måste vara ett JSON-objekt.", status_kod=400)
        ta_bort = bool(obj.get("ta_bort", False))
        lid_ra = obj.get("lank_id", fallback_id)
        if not isinstance(lid_ra, str) or not lid_ra.strip():
            raise FlodenWebbFel(
                "Varje trafikjustering måste ha ett icke-tomt 'lank_id'.", status_kod=400
            )
        lid = lid_ra.strip()
        if ta_bort:
            aktuella.pop(lid, None)
            return
        try:
            just = validera_trafik_justering(obj, fallback_lank_id=lid)
        except GeografiFel as exc:
            raise FlodenWebbFel(str(exc), status_kod=400) from exc
        if (
            just.adt_fordon_dygn is None
            and just.prognos_adt_fordon_dygn is None
            and just.hastighet_km_h is None
            and just.andel_tung_pct is None
            and just.kommentar is None
        ):
            aktuella.pop(just.lank_id, None)
        else:
            aktuella[just.lank_id] = just

    if isinstance(poster_ra, Mapping):
        for lid, obj in poster_ra.items():
            _hantera_en_post(obj, fallback_id=str(lid))
    elif isinstance(poster_ra, list):
        for obj in poster_ra:
            _hantera_en_post(obj)
    else:
        raise FlodenWebbFel(
            "Fältet 'justeringar' måste vara en lista eller ett objekt per lank_id.",
            status_kod=400,
        )

    try:
        spara_projekt_trafik_justeringar(mapp, aktuella)
    except GeografiFel as exc:
        raise FlodenWebbFel(str(exc), status_kod=400) from exc

    return hamta_projekt_trafik(
        mapp, geo_rot=geo_rot, manifest_fil=manifest_fil, bbox_3011=bbox_3011
    )


__all__ = [
    "BULLER_METODSTATUS",
    "FLODEN_MAX_BULLER_CELLER_ENV",
    "FLODEN_MAX_BULLER_FASADPUNKTER_ENV",
    "FLODEN_MAX_BULLER_RASTERCELLER_ENV",
    "FLODEN_MAX_WEBB_PNG_CACHE_MB_ENV",
    "FORMAT_BULLER_K21",
    "FORMAT_BULLER_WEBB",
    "FORMAT_PROJEKT_TRAFIK_WEBB",
    "KOORDINATSYSTEM_EPSG",
    "MAX_PROJEKT_TRAFIK_BYTES",
    "NORD2000_KONFORM",
    "RAPPORT_SPARRAD",
    "ROLL_BULLER_LAEQ",
    "SKISSMARKNING_K21",
    "SKISSVARNING",
    "STANDARD_BULLER_FOKUS_MARGINAL_M",
    "STANDARD_MAX_BULLER_CELLER",
    "STANDARD_MAX_BULLER_FASADPUNKTER",
    "STANDARD_MAX_BULLER_RASTERCELLER",
    "STANDARD_MAX_WEBB_PNG_CACHE_MB",
    "BullerLagerCache",
    "hamta_projekt_trafik",
    "kor_buller_analys",
    "max_buller_celler",
    "max_buller_fasadpunkter",
    "max_buller_rasterceller",
    "spara_projekt_trafik",
]
