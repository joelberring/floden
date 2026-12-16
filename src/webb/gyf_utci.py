"""Webb-API-hjälpare för Svensk Grönytefaktor (GYF, U16) och Värmestress UTCI/T_mrt (U15).

Alla beräkningar är 100 % deterministiska i SWEREF 99 18 00 (EPSG:3011) och RH 2000:
- GYF beräknas med `ekologi.gyf.berakna_gyf_fran_raster` och `jamfor_gyf` mot de kommunala
  skissprofilerna (`stockholm`, `goteborg`, `malmo`) i `data/gyf/profiler.toml`.
- Värmestress beräknar verklig Sky View Factor (`svf`) och solskuggmask (`skuggmask`) direkt ur
  projektets K1 v2-geometri (`terrang.tif` + `byggnader.gpkg` + valfri `vegetation.tif`) via
  Flodens dagsljusmotor (`dagsljus.horisont` + `dagsljus.matt`) och kör
  `mikroklimat.berakna_varmestress` / `jamfor_varmestress`.
- Scenarier (K50-ritlager och K9-ändringar) tillämpas rent i minnet utan att skriva i projektmappar
  eller ändra rådata.
- Renderade PNG-lager (`utci_c`, `t_mrt_c`) ritas med `webb.resultatlager` (takmaskade via
  `MASKADE_ROLLER`) och cachas säkert per `(projekt_id, lager_id)` i minnet.
"""

from __future__ import annotations

import contextlib
import gc
import hashlib
import itertools
import json
import math
import os
import re
import threading
import urllib.parse
import warnings
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final

import numpy as np
import rasterio
import shapely
from numpy.typing import NDArray
from rasterio.io import MemoryFile
from rasterio.transform import from_origin
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry

from dagsljus.horisont import (
    HORISONT_META_FIL,
    HORISONT_PROFIL_FIL,
    Hojdfalt,
    HorisontFel,
    horisont_riktning_ruta,
    horisont_ruta_iter,
    las_horisont_profil,
    riktningar_rad,
    stralsekvens,
)
from dagsljus.solposition import SolFel, lat_lon_fran_3011, solposition
from ekologi.gyf import (
    K1_MARKSLAG_BYGGNAD,
    GyfResultat,
    GyfTillagg,
    berakna_gyf_fran_raster,
    gyf_jamforelse_till_dict,
    gyf_till_dict,
    jamfor_gyf,
    ladda_gyf_profiler,
)
from ekologi.typer import EkologiFel
from gemensamt.hash import sha256_bytes
from karna import ritlager as ritl
from karna.geometri import (
    GeometriFel,
    k1_version,
    las_byggnader,
    las_markslag,
    las_terrang,
    las_vegetation,
)
from karna.geometri.lasa import vegetation_pa_marknat
from karna.ritat import RitatFel
from karna.scenario import Andring, ScenarioFel, las_scenario
from markmodell.byggnadsregister import ByggnadsPost, ByggnadsregisterFel
from markmodell.hinder_oppningar import HARDGJORT, VATTEN
from mikroklimat import (
    UTCI_STRESSKLASSER,
    VarmestressResultat,
    berakna_tmrt,
    berakna_utci,
    berakna_varmestress,
    jamfor_varmestress,
    klassificera_utci,
    mattat_angtryck_hpa,
    varmestress_jamforelse_till_dict,
    varmestress_till_dict,
)
from testsvit.k1_io import GeoTransformInfo, skriv_geotiff
from webb.fel import FlodenWebbFel
from webb.kartverktyg import KartverktygTjanst
from webb.projekt import PROJEKT_ID, ProjektTjanst
from webb.projektkalla import Projektkalla
from webb.resultatlager import (
    LagerFel,
    Utbredning,
    etikett_och_enhet,
    farg_for_roll,
    percentil_intervall,
    rita_bild,
    teckenforklaring,
    varde_intervall,
)

FORMAT_GYF_WEBB: Final[str] = "floden-gyf-webb/v1"
FORMAT_VARMESTRESS_WEBB: Final[str] = "floden-varmestress-webb/v1"
FORMAT_VADER_LUFT_WEBB: Final[str] = "floden-vader-luft-webb/v1"
FORMAT_LUFT_SKISS_WEBB: Final[str] = "floden-luft-skiss-webb/v1"
KOORDINATSYSTEM_EPSG: Final[str] = "EPSG:3011"

STANDARD_MAX_LUFT_SKISS_SEGMENT: Final[int] = 200
FLODEN_MAX_LUFT_SKISS_SEGMENT_ENV: Final[str] = "FLODEN_MAX_LUFT_SKISS_SEGMENT"
STANDARD_MAX_LUFT_SKISS_TIMMAR: Final[int] = 8784
FLODEN_MAX_LUFT_SKISS_TIMMAR_ENV: Final[str] = "FLODEN_MAX_LUFT_SKISS_TIMMAR"
_MKN_NO2_ARSMEDEL_UG_M3: Final[float] = 40.0
_MKN_PM10_ARSMEDEL_UG_M3: Final[float] = 40.0
_MKN_PM10_DYGN_90_4_UG_M3: Final[float] = 50.0
_K_NO_O3_STANDARD_PPB_1_S: Final[float] = 4.4e-4
_J_NO2_STANDARD_DAG_1_S: Final[float] = 5.0e-3

STANDARD_GYF_PROFIL: Final[str] = "stockholm"

STANDARD_T_LUFT_C: Final[float] = 30.0
STANDARD_RH_PCT: Final[float] = 45.0
STANDARD_VIND_10M_M_S: Final[float] = 1.5
STANDARD_SOL_DIREKT_W_M2: Final[float] = 750.0
STANDARD_SOL_DIFFUS_W_M2: Final[float] = 120.0
STANDARD_SOLHOJD_GRAD: Final[float] = 50.0
STANDARD_SOLAZIMUT_GRAD: Final[float] = 180.0
STANDARD_ANTAL_RIKTNINGAR: Final[int] = 16
STANDARD_MAX_AVSTAND_M: Final[float] = 200.0

TRAD_HOJD_GRANS_M: Final[float] = 2.0
BUSK_HOJD_MIN_M: Final[float] = 0.5
MAX_VARMESTRESS_CELLER: Final[int] = 360_000

STANDARD_MAX_WEBB_PNG_CACHE_MB: Final[float] = 32.0
FLODEN_MAX_WEBB_PNG_CACHE_MB_ENV: Final[str] = "FLODEN_MAX_WEBB_PNG_CACHE_MB"
STANDARD_MAX_WEBB_SVF_CACHE_MB: Final[float] = 32.0
FLODEN_MAX_WEBB_SVF_CACHE_MB_ENV: Final[str] = "FLODEN_MAX_WEBB_SVF_CACHE_MB"
STANDARD_MAX_GYF_CELLER: Final[int] = 4_000_000
FLODEN_MAX_GYF_CELLER_ENV: Final[str] = "FLODEN_MAX_GYF_CELLER"
STANDARD_MAX_VARMESTRESS_PROJEKT_CELLER: Final[int] = 4_000_000
FLODEN_MAX_VARMESTRESS_CELLER_ENV: Final[str] = "FLODEN_MAX_VARMESTRESS_CELLER"
_WEBB_GC_TROSKEL_CELLER: Final[int] = 500_000


def _las_miljo_cache_bytes(env_namn: str, standard_mb: float) -> int:
    """Läser cache-bytebudget (MB) ur en miljövariabel (`0` inaktiverar cachen helt)."""
    raw = os.environ.get(env_namn)
    if raw is None or not raw.strip():
        return max(1, int(standard_mb * 1024.0 * 1024.0))
    text = raw.strip()
    try:
        val = float(text)
    except ValueError as exc:
        raise FlodenWebbFel(
            f"Ogiltigt värde i {env_namn}={raw!r}: ange ett icke-negativt tal i MB "
            "(0 = inaktivera minnescache).",
            status_kod=500,
        ) from exc
    if not math.isfinite(val) or val < 0.0:
        raise FlodenWebbFel(
            f"Ogiltigt värde i {env_namn}={raw!r}: värdet måste vara ett ändligt tal >= 0 "
            "(0 = inaktivera minnescache).",
            status_kod=500,
        )
    if val == 0.0:
        return 0
    return max(1, int(val * 1024.0 * 1024.0))


def _las_miljo_grans_bytes(env_namn: str, standard_mb: float) -> int:
    """Läser storleksgräns i MB ur en miljövariabel (`0` eller tomt = standard)."""
    raw = os.environ.get(env_namn)
    if raw is None or not raw.strip():
        return max(1, int(standard_mb * 1024.0 * 1024.0))
    text = raw.strip()
    try:
        val = float(text)
    except ValueError as exc:
        raise FlodenWebbFel(
            f"Ogiltigt värde i {env_namn}={raw!r}: ange ett icke-negativt tal i MB "
            "(0 eller tomt = standard).",
            status_kod=500,
        ) from exc
    if not math.isfinite(val) or val < 0.0:
        raise FlodenWebbFel(
            f"Ogiltigt värde i {env_namn}={raw!r}: värdet måste vara ett ändligt tal >= 0 "
            "(0 eller tomt = standard).",
            status_kod=500,
        )
    eff_mb = standard_mb if val == 0.0 else val
    return max(1, int(eff_mb * 1024.0 * 1024.0))


def _las_miljo_celltak(env_namn: str, standard: int) -> int:
    """Läser cell- eller objekttak ur en miljövariabel (`0` eller tomt = standard)."""
    raw = os.environ.get(env_namn)
    if raw is None or not raw.strip():
        return standard
    text = raw.strip()
    try:
        val = int(text)
    except ValueError as exc:
        raise FlodenWebbFel(
            f"Ogiltigt värde i {env_namn}={raw!r}: ange ett icke-negativt heltal "
            "(0 eller tomt = standard).",
            status_kod=500,
        ) from exc
    if val < 0:
        raise FlodenWebbFel(
            f"Ogiltigt värde i {env_namn}={raw!r}: värdet får inte vara negativt "
            "(0 eller tomt = standard).",
            status_kod=500,
        )
    return standard if val == 0 else val


def max_webb_png_cache_bytes() -> int:
    """Konfigurerbar bytebudget per webb-PNG-cache (`FLODEN_MAX_WEBB_PNG_CACHE_MB`, 32 MB)."""
    return _las_miljo_cache_bytes(FLODEN_MAX_WEBB_PNG_CACHE_MB_ENV, STANDARD_MAX_WEBB_PNG_CACHE_MB)


def max_webb_svf_cache_bytes() -> int:
    """Konfigurerbar bytebudget för webbens SVF-cache (`FLODEN_MAX_WEBB_SVF_CACHE_MB`, 32 MB)."""
    return _las_miljo_cache_bytes(FLODEN_MAX_WEBB_SVF_CACHE_MB_ENV, STANDARD_MAX_WEBB_SVF_CACHE_MB)


def max_gyf_celler() -> int:
    """Fail-fast celltak för GYF-analys (`FLODEN_MAX_GYF_CELLER`, standard 4 000 000)."""
    return _las_miljo_celltak(FLODEN_MAX_GYF_CELLER_ENV, STANDARD_MAX_GYF_CELLER)


def max_varmestress_projekt_celler() -> int:
    """Fail-fast projektcelltak för värmestress (`FLODEN_MAX_VARMESTRESS_CELLER`, 4 000 000)."""
    return _las_miljo_celltak(
        FLODEN_MAX_VARMESTRESS_CELLER_ENV, STANDARD_MAX_VARMESTRESS_PROJEKT_CELLER
    )


@dataclass(frozen=True)
class _ProjektGeometri:
    """Sammanfogat K1 v2-underlag i EPSG:3011 för ett projekt (rent i minnet)."""

    omrade_id: str
    geo: GeoTransformInfo
    terrang_m: NDArray[np.float32]
    markslag: NDArray[np.float64]  # heltal 0..9 på giltiga celler, NaN utanför rutor
    har_data: NDArray[np.bool_]
    vegetation_m: NDArray[np.float32]
    byggnader: tuple[ByggnadsPost, ...]
    bygg_mask: NDArray[np.bool_]
    tomt_mask: NDArray[np.bool_]
    kalla: Projektkalla | None
    stampel: str
    rutor: tuple[Path, ...] = ()


@dataclass(frozen=True)
class _ScenarioTillstand:
    """In-memory-tillämpat scenario för före/efter-analys av GYF och värmestress."""

    terrang_m: NDArray[np.float32]
    markslag: NDArray[np.float64]
    vegetation_m: NDArray[np.float32]
    byggnader: tuple[ByggnadsPost, ...]
    bygg_mask: NDArray[np.bool_]
    yt_overlagring: dict[str, NDArray[np.bool_]]
    nya_trad_mask: NDArray[np.bool_]
    nya_busk_mask: NDArray[np.bool_]
    nyckel: str


_LAGER_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9][a-z0-9_.\-]{0,120}$")


class VarmestressLagerCache:
    """Trådsäker, bytebegränsad LRU-cache av värmestress-PNG:er per `(projekt_id, lager_id)`."""

    def __init__(self, max_poster: int = 64, *, max_bytes: int | None = None) -> None:
        self._max_poster = max(1, int(max_poster))
        if max_bytes is not None and (isinstance(max_bytes, bool) or int(max_bytes) < 0):
            raise ValueError(f"max_bytes måste vara >= 0, fick {max_bytes!r}.")
        self._max_bytes_fast: int | None = None if max_bytes is None else int(max_bytes)
        self._lock = threading.Lock()
        self._data: OrderedDict[tuple[str, str], tuple[bytes, Utbredning]] = OrderedDict()
        self._total_bytes = 0
        self._geotiff_data: OrderedDict[
            tuple[str, str],
            tuple[bytes | tuple[NDArray[np.float32], float], Utbredning],
        ] = OrderedDict()
        self._geotiff_bytes = 0

    def _budget_bytes(self) -> int:
        return (
            self._max_bytes_fast if self._max_bytes_fast is not None else max_webb_png_cache_bytes()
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
            self._geotiff_data.clear()
            self._geotiff_bytes = 0

    def satt(self, projekt_id: str, lager_id: str, png: bytes, utbredning: Utbredning) -> None:
        nyckel = (projekt_id, lager_id)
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
            while self._data and (len(self._data) > self._max_poster or self._total_bytes > budget):
                _, (bort_png, _) = self._data.popitem(last=False)
                self._total_bytes -= len(bort_png)

    def hamta(self, projekt_id: str, lager_id: str) -> tuple[bytes, Utbredning] | None:
        if not _LAGER_ID_RE.match(lager_id):
            raise FlodenWebbFel("Ogiltigt värmestresslager-id.", status_kod=400)
        if self._budget_bytes() <= 0:
            return None
        nyckel = (projekt_id, lager_id)
        with self._lock:
            post = self._data.get(nyckel)
            if post is not None:
                self._data.move_to_end(nyckel)
            return post

    @staticmethod
    def _geotiff_post_bytes(
        post: tuple[bytes | tuple[NDArray[np.float32], float], Utbredning],
    ) -> int:
        payload = post[0]
        if isinstance(payload, bytes):
            return len(payload)
        return int(payload[0].nbytes)

    def satt_geotiff(
        self, projekt_id: str, lager_id: str, tif_bytes: bytes, utbredning: Utbredning
    ) -> None:
        nyckel = (projekt_id, lager_id)
        budget = self._budget_bytes()
        storlek = len(tif_bytes)
        with self._lock:
            gammal = self._geotiff_data.pop(nyckel, None)
            if gammal is not None:
                self._geotiff_bytes -= self._geotiff_post_bytes(gammal)
            if budget <= 0 or storlek > budget:
                return
            self._geotiff_data[nyckel] = (tif_bytes, utbredning)
            self._geotiff_data.move_to_end(nyckel)
            self._geotiff_bytes += storlek
            while self._geotiff_data and (
                len(self._geotiff_data) > self._max_poster or self._geotiff_bytes > budget
            ):
                _, bort_post = self._geotiff_data.popitem(last=False)
                self._geotiff_bytes -= self._geotiff_post_bytes(bort_post)

    def satt_geotiff_raster(
        self,
        projekt_id: str,
        lager_id: str,
        raster_f32: NDArray[np.float32],
        utbredning: Utbredning,
        cell_m: float,
    ) -> None:
        """Lagrar float32-raster för lat GeoTIFF-kodning vid första `.tif`-anropet."""
        nyckel = (projekt_id, lager_id)
        budget = self._budget_bytes()
        arr = np.ascontiguousarray(raster_f32, dtype=np.float32)
        storlek = int(arr.nbytes)
        with self._lock:
            gammal = self._geotiff_data.pop(nyckel, None)
            if gammal is not None:
                self._geotiff_bytes -= self._geotiff_post_bytes(gammal)
            if budget <= 0 or storlek > budget:
                return
            self._geotiff_data[nyckel] = ((arr, float(cell_m)), utbredning)
            self._geotiff_data.move_to_end(nyckel)
            self._geotiff_bytes += storlek
            while self._geotiff_data and (
                len(self._geotiff_data) > self._max_poster or self._geotiff_bytes > budget
            ):
                _, bort_post = self._geotiff_data.popitem(last=False)
                self._geotiff_bytes -= self._geotiff_post_bytes(bort_post)

    def hamta_geotiff(self, projekt_id: str, lager_id: str) -> tuple[bytes, Utbredning] | None:
        if not _LAGER_ID_RE.match(lager_id):
            raise FlodenWebbFel("Ogiltigt värmestresslager-id.", status_kod=400)
        if self._budget_bytes() <= 0:
            return None
        nyckel = (projekt_id, lager_id)
        with self._lock:
            post = self._geotiff_data.get(nyckel)
            if post is None:
                return None
            self._geotiff_data.move_to_end(nyckel)
            payload, utbr = post
            if isinstance(payload, bytes):
                return payload, utbr
            arr, cell_m = payload
        tif_bytes = _geotiff_bytes_i_minnet(
            arr,
            x_min=utbr.x_min,
            y_max=utbr.y_max,
            cell_m=cell_m,
        )
        self.satt_geotiff(projekt_id, lager_id, tif_bytes, utbr)
        return tif_bytes, utbr


class _SvfCache:
    """Trådsäker, bytebegränsad LRU-cache för geometriberoende SVF-fält."""

    def __init__(self, max_poster: int = 16, *, max_bytes: int | None = None) -> None:
        self._max_poster = max(1, int(max_poster))
        if max_bytes is not None and (isinstance(max_bytes, bool) or int(max_bytes) < 0):
            raise ValueError(f"max_bytes måste vara >= 0, fick {max_bytes!r}.")
        self._max_bytes_fast: int | None = None if max_bytes is None else int(max_bytes)
        self._lock = threading.Lock()
        self._data: OrderedDict[tuple[str, int, float], NDArray[np.float64]] = OrderedDict()
        self._total_bytes = 0

    def _budget_bytes(self) -> int:
        return (
            self._max_bytes_fast if self._max_bytes_fast is not None else max_webb_svf_cache_bytes()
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

    def hamta(self, nyckel: tuple[str, int, float]) -> NDArray[np.float64] | None:
        if self._budget_bytes() <= 0:
            return None
        with self._lock:
            arr = self._data.get(nyckel)
            if arr is not None:
                self._data.move_to_end(nyckel)
            return arr

    def satt(self, nyckel: tuple[str, int, float], svf: NDArray[np.float64]) -> None:
        budget = self._budget_bytes()
        storlek = int(svf.nbytes)
        with self._lock:
            gammal = self._data.pop(nyckel, None)
            if gammal is not None:
                self._total_bytes -= int(gammal.nbytes)
            if budget <= 0:
                self._data.clear()
                self._total_bytes = 0
                return
            if storlek > budget:
                while self._data and self._total_bytes > budget:
                    _, bort_arr = self._data.popitem(last=False)
                    self._total_bytes -= int(bort_arr.nbytes)
                return
            self._data[nyckel] = svf
            self._data.move_to_end(nyckel)
            self._total_bytes += storlek
            while self._data and (len(self._data) > self._max_poster or self._total_bytes > budget):
                _, bort_arr = self._data.popitem(last=False)
                self._total_bytes -= int(bort_arr.nbytes)


_GLOBAL_SVF_CACHE = _SvfCache()


# ------------------------------------------------------------------ parametertolkning


def _tolka_andligt_tal(
    payload: Mapping[str, Any],
    namn: str,
    standard: float,
    *,
    min_v: float | None = None,
    max_v: float | None = None,
    strikt_min: bool = False,
) -> float:
    raw = payload.get(namn)
    if raw is None or raw == "":
        varde = float(standard)
    elif isinstance(raw, bool):
        raise FlodenWebbFel(
            f"Fältet '{namn}' måste vara ett tal, inte sant/falskt.", status_kod=400
        )
    elif isinstance(raw, int | float):
        try:
            varde = float(raw)
        except OverflowError as exc:
            raise FlodenWebbFel(
                f"Fältet '{namn}' är för stort för att vara ett ändligt tal.",
                status_kod=400,
            ) from exc
    elif isinstance(raw, str):
        try:
            varde = float(raw.strip().replace(",", "."))
        except (ValueError, OverflowError) as exc:
            raise FlodenWebbFel(
                f"Fältet '{namn}' måste vara ett tal, fick {raw!r}.", status_kod=400
            ) from exc
    else:
        raise FlodenWebbFel(f"Fältet '{namn}' måste vara ett tal.", status_kod=400)
    if not math.isfinite(varde):
        raise FlodenWebbFel(f"Fältet '{namn}' måste vara ett ändligt tal.", status_kod=400)
    if min_v is not None and (
        (strikt_min and varde <= min_v) or (not strikt_min and varde < min_v)
    ):
        op = ">" if strikt_min else ">="
        raise FlodenWebbFel(
            f"Fältet '{namn}' måste uppfylla {op} {min_v:g}, fick {varde:g}.", status_kod=400
        )
    if max_v is not None and varde > max_v:
        raise FlodenWebbFel(
            f"Fältet '{namn}' måste uppfylla <= {max_v:g}, fick {varde:g}.", status_kod=400
        )
    return varde


def _tolka_heltal(
    payload: Mapping[str, Any],
    namn: str,
    standard: int,
    *,
    min_v: int,
    max_v: int,
) -> int:
    raw = payload.get(namn)
    if raw is None or raw == "":
        return standard
    if isinstance(raw, bool):
        raise FlodenWebbFel(f"Fältet '{namn}' måste vara ett heltal.", status_kod=400)
    if isinstance(raw, int):
        varde = raw
    elif isinstance(raw, float) and math.isfinite(raw) and raw.is_integer():
        varde = int(raw)
    elif isinstance(raw, str):
        try:
            f = float(raw.strip())
        except (ValueError, OverflowError) as exc:
            raise FlodenWebbFel(f"Fältet '{namn}' måste vara ett heltal.", status_kod=400) from exc
        if not math.isfinite(f) or not f.is_integer():
            raise FlodenWebbFel(f"Fältet '{namn}' måste vara ett heltal.", status_kod=400)
        varde = int(f)
    else:
        raise FlodenWebbFel(f"Fältet '{namn}' måste vara ett heltal.", status_kod=400)
    if varde < min_v or varde > max_v:
        raise FlodenWebbFel(
            f"Fältet '{namn}' måste ligga mellan {min_v} och {max_v}, fick {varde}.",
            status_kod=400,
        )
    return varde


def tolka_json_kropp(kropp_bytes: bytes) -> dict[str, Any]:
    if not kropp_bytes.strip():
        raise FlodenWebbFel(
            "Tom förfrågningskropp; JSON-objekt med 'omrade_id' krävs.", status_kod=400
        )
    try:
        payload = json.loads(kropp_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}", status_kod=400) from exc
    if not isinstance(payload, Mapping):
        raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.", status_kod=400)
    return dict(payload)


def tolka_query_payload(
    query: Mapping[str, Sequence[str]], nycklar: Sequence[str]
) -> dict[str, Any]:
    ut: dict[str, Any] = {}
    for namn in nycklar:
        vals = query.get(namn)
        if vals and vals[0] != "":
            ut[namn] = vals[0]
    return ut


# ------------------------------------------------------------------ geometriladdning


def _punkter_i_ring(
    e_rutnat: NDArray[np.float64],
    n_rutnat: NDArray[np.float64],
    ring: Sequence[tuple[float, float]],
) -> NDArray[np.bool_]:
    """Vektoriserad ray-casting point-in-polygon (samma regel som markmodellens K1-bygge)."""
    innanfor = np.zeros(e_rutnat.shape, dtype=np.bool_)
    antal = len(ring)
    if antal < 3:
        return innanfor
    horn = ring[:-1] if ring[0] == ring[-1] and antal > 3 else ring
    m = len(horn)
    for i in range(m):
        e1, n1 = float(horn[i][0]), float(horn[i][1])
        e2, n2 = float(horn[(i + 1) % m][0]), float(horn[(i + 1) % m][1])
        korsar_n = (n1 > n_rutnat) != (n2 > n_rutnat)
        if not np.any(korsar_n):
            continue
        lutning = (e2 - e1) / ((n2 - n1) if n2 != n1 else 1e-18)
        skarning_e = e1 + (n_rutnat - n1) * lutning
        innanfor ^= korsar_n & (e_rutnat < skarning_e)
    return innanfor


def _byggnad_maske_geo(
    polygon: Sequence[tuple[float, float]],
    hal: Sequence[Sequence[tuple[float, float]]],
    geo: GeoTransformInfo,
) -> tuple[NDArray[np.bool_], tuple[int, int, int, int]] | None:
    """Byggnadens cellmask i godtyckligt rektangulärt `GeoTransformInfo` (1×2, 2×1, 2×2 m.fl.)."""
    if len(polygon) < 3:
        return None
    px_x = float(geo.pixelstorlek_x)
    px_y = float(geo.pixelstorlek_y)
    e_min_y = float(geo.x_min)
    n_max_y = float(geo.y_max)
    e_max_y = e_min_y + geo.bredd * px_x
    n_min_y = n_max_y - geo.hojd * px_y

    pe = [float(p[0]) for p in polygon]
    pn = [float(p[1]) for p in polygon]
    if not (all(math.isfinite(v) for v in pe) and all(math.isfinite(v) for v in pn)):
        return None
    b_emin, b_emax = min(pe), max(pe)
    b_nmin, b_nmax = min(pn), max(pn)
    if b_emax < e_min_y or b_emin > e_max_y or b_nmax < n_min_y or b_nmin > n_max_y:
        return None

    c_emin = max(b_emin, e_min_y - px_x)
    c_emax = min(b_emax, e_max_y + px_x)
    c_nmin = max(b_nmin, n_min_y - px_y)
    c_nmax = min(b_nmax, n_max_y + px_y)
    kol0 = max(0, int(math.floor((c_emin - e_min_y) / px_x)) - 1)
    kol1 = min(geo.bredd, int(math.ceil((c_emax - e_min_y) / px_x)) + 1)
    rad0 = max(0, int(math.floor((n_max_y - c_nmax) / px_y)) - 1)
    rad1 = min(geo.hojd, int(math.ceil((n_max_y - c_nmin) / px_y)) + 1)
    if kol1 <= kol0 or rad1 <= rad0:
        return None

    e_vek = e_min_y + (np.arange(kol0, kol1, dtype=np.float64) + 0.5) * px_x
    n_vek = n_max_y - (np.arange(rad0, rad1, dtype=np.float64) + 0.5) * px_y
    sub_e, sub_n = np.meshgrid(e_vek, n_vek)
    mask = _punkter_i_ring(sub_e, sub_n, polygon)
    for ring in hal:
        mask &= ~_punkter_i_ring(sub_e, sub_n, ring)
    if not np.any(mask):
        return None
    return mask, (rad0, rad1, kol0, kol1)


def _markhojd_under_byggnad_geo(
    terrang_z: NDArray[np.float32],
    geo: GeoTransformInfo,
    polygon: Sequence[tuple[float, float]],
    hal: Sequence[Sequence[tuple[float, float]]] = (),
) -> float:
    """Median av terrängen under byggnad på godtyckligt rektangulärt `GeoTransformInfo`."""
    traff = _byggnad_maske_geo(polygon, hal, geo)
    if traff is not None:
        mask, (r0, r1, k0, k1) = traff
        v = terrang_z[r0:r1, k0:k1][mask]
        if np.isfinite(v).any():
            return float(np.nanmedian(v))
        for marg in (2, 5, 10, 25, 50):
            ram = terrang_z[max(r0 - marg, 0) : r1 + marg, max(k0 - marg, 0) : k1 + marg]
            if np.isfinite(ram).any():
                return float(np.nanmedian(ram))
    cx = sum(float(p[0]) for p in polygon) / len(polygon)
    cy = sum(float(p[1]) for p in polygon) / len(polygon)
    if not (math.isfinite(cx) and math.isfinite(cy)):
        vals_ok = terrang_z[np.isfinite(terrang_z)]
        return float(np.nanmedian(vals_ok)) if vals_ok.size else float("nan")
    cx_c = min(
        max(cx, float(geo.x_min)),
        float(geo.x_min) + geo.bredd * float(geo.pixelstorlek_x),
    )
    cy_c = min(
        max(cy, float(geo.y_max) - geo.hojd * float(geo.pixelstorlek_y)),
        float(geo.y_max),
    )
    kol = min(max(int(math.floor((cx_c - geo.x_min) / geo.pixelstorlek_x)), 0), geo.bredd - 1)
    rad = min(max(int(math.floor((geo.y_max - cy_c) / geo.pixelstorlek_y)), 0), geo.hojd - 1)
    v0 = float(terrang_z[rad, kol])
    if np.isfinite(v0):
        return v0
    for marg in (2, 5, 10, 25, 50):
        ram = terrang_z[max(rad - marg, 0) : rad + marg + 1, max(kol - marg, 0) : kol + marg + 1]
        if np.isfinite(ram).any():
            return float(np.nanmedian(ram))
    return v0


def _brann_byggnader_mask(
    terrang: NDArray[np.float32],
    geo: GeoTransformInfo,
    byggnader: Sequence[ByggnadsPost],
) -> tuple[NDArray[np.float32], NDArray[np.bool_]]:
    """Bygger DSM och fotavtrycksmask på godtyckligt rektangulärt rutnät (samma regel som K1 v2)."""
    ny_z = np.array(terrang, dtype=np.float32, copy=True)
    bygg_mask = np.zeros(terrang.shape, dtype=np.bool_)
    if not byggnader:
        return ny_z, bygg_mask

    for post in byggnader:
        b = post.till_byggnad()
        traff = _byggnad_maske_geo(b.polygon, b.hal, geo)
        if traff is None:
            continue
        mask, (rad0, rad1, kol0, kol1) = traff
        z_sub = ny_z[rad0:rad1, kol0:kol1]
        mask_sub = bygg_mask[rad0:rad1, kol0:kol1]
        nya_bygg_mask = mask & (~mask_sub)
        if b.takhoyd_rh2000 is not None:
            takhoyd = np.float32(b.takhoyd_rh2000)
            z_sub[mask] = np.maximum(z_sub[mask], takhoyd)
        else:
            z_sub[nya_bygg_mask] = z_sub[nya_bygg_mask] + np.float32(b.hinderhojd_m)
        mask_sub |= mask

    return ny_z, bygg_mask


def _las_geotiff_huvud(fil: Path) -> GeoTransformInfo:
    """Läser georeferens och dimensioner ur ett GeoTIFF-huvud utan att läsa pixlar."""
    if not fil.is_file():
        raise FlodenWebbFel(f"Saknar rasterfil: {fil.name} i {fil.parent.name}.", status_kod=400)
    try:
        import rasterio
    except ImportError:  # pragma: no cover - rasterio är ett beroende
        from testsvit.k1_io import las_geotiff

        try:
            _, geo = las_geotiff(fil)
            return geo
        except Exception as exc:  # noqa: BLE001
            raise FlodenWebbFel(
                f"Kunde inte läsa {fil.name} i {fil.parent.name}: {exc}", status_kod=400
            ) from exc
    try:
        with rasterio.open(fil) as src:
            t = src.transform
            epsg = src.crs.to_epsg() if src.crs is not None else 0
            return GeoTransformInfo(
                bredd=int(src.width),
                hojd=int(src.height),
                x_min=float(t.c),
                y_max=float(t.f),
                pixelstorlek_x=float(t.a),
                pixelstorlek_y=float(-t.e),
                epsg=int(epsg or 0),
                dtype=str(src.dtypes[0]),
            )
    except (OSError, rasterio.errors.RasterioError) as exc:
        raise FlodenWebbFel(
            f"Kunde inte läsa {fil.name} i {fil.parent.name}: {exc}", status_kod=400
        ) from exc


def _uppskatta_k1_mosaik_celler(
    rutor: Sequence[Path],
    *,
    filnamn: str = "markslag.tif",
    krav_samma_rutnat: bool = True,
) -> tuple[int, int, float, float, float, list[GeoTransformInfo]]:
    """Beräknar mosaikens `(hojd, bredd, x0, y1, px, geos)` ur TIFF-huvuden (O(1) RAM)."""
    if not rutor:
        raise FlodenWebbFel("Projektet saknar K1-rutor att analysera.", status_kod=404)
    geos: list[GeoTransformInfo] = []
    px: float | None = None
    for mapp in rutor:
        g = _las_geotiff_huvud(mapp / filnamn)
        if abs(g.pixelstorlek_x - g.pixelstorlek_y) > 1e-9:
            raise FlodenWebbFel("Icke-kvadratiska celler i K1-rutan stöds inte.", status_kod=400)
        if px is None:
            px = float(g.pixelstorlek_x)
        elif abs(px - float(g.pixelstorlek_x)) > 1e-9:
            if krav_samma_rutnat:
                raise FlodenWebbFel(
                    f"K1-rutorna har olika cellstorlek ({px} m och {g.pixelstorlek_x} m).",
                    status_kod=400,
                )
            px = min(px, float(g.pixelstorlek_x))
        geos.append(g)

    assert px is not None
    if len(geos) == 1:
        g0 = geos[0]
        return g0.hojd, g0.bredd, float(g0.x_min), float(g0.y_max), px, geos

    x0 = min(float(g.x_min) for g in geos)
    y1 = max(float(g.y_max) for g in geos)
    x1 = max(float(g.x_min) + g.bredd * float(g.pixelstorlek_x) for g in geos)
    y0 = min(float(g.y_max) - g.hojd * float(g.pixelstorlek_y) for g in geos)
    bredd = max(1, round((x1 - x0) / px))
    hojd = max(1, round((y1 - y0) / px))
    if krav_samma_rutnat:
        for g in geos:
            c0f = (g.x_min - x0) / px
            r0f = (y1 - g.y_max) / px
            if abs(c0f - round(c0f)) > 1e-3 or abs(r0f - round(r0f)) > 1e-3:
                raise FlodenWebbFel("K1-rutorna ligger inte på samma cellrutnät.", status_kod=400)
    return hojd, bredd, x0, y1, px, geos


def _kontrollera_webb_celltak(
    n_celler: int,
    antal_rutor: int,
    max_celler: int | None,
    *,
    kontext: str,
    env_namn: str | None = None,
) -> None:
    if max_celler is None or n_celler <= max_celler:
        return
    rut_txt = "ruta" if antal_rutor == 1 else "rutor"
    env_del = f" ({env_namn})" if env_namn else ""
    raise FlodenWebbFel(
        f"Projektområdet omfattar {n_celler} celler ({antal_rutor} {rut_txt}), vilket "
        f"överstiger serverns minnesgräns på {max_celler} celler för {kontext}{env_del}. "
        "Välj ett mindre projektområde eller kör på en maskin med mer RAM.",
        status_kod=400,
    )


def _las_en_k1_ruta_data(
    mapp: Path,
    *,
    krav_v2_terrang: bool,
    bygg_per_id: dict[str, ByggnadsPost],
) -> tuple[NDArray[np.float32], NDArray[np.uint8], NDArray[np.float32], GeoTransformInfo]:
    """Läser terräng, markslag, vegetation och byggnader för en enskild K1-ruta."""
    try:
        slag, geo_s = las_markslag(mapp)
    except (GeometriFel, OSError, ValueError) as exc:
        raise FlodenWebbFel(
            f"Kunde inte läsa markslag.tif i {mapp.name}: {exc}", status_kod=400
        ) from exc

    if abs(geo_s.pixelstorlek_x - geo_s.pixelstorlek_y) > 1e-9:
        raise FlodenWebbFel("Icke-kvadratiska celler i K1-rutan stöds inte.", status_kod=400)

    try:
        v = k1_version(mapp)
        if v == 2 or krav_v2_terrang:
            terr, geo_t = las_terrang(mapp)
            for b in las_byggnader(mapp):
                bygg_per_id.setdefault(b.byggnad_id, b)
        elif (mapp / "terrang.tif").is_file():
            terr, geo_t = las_terrang(mapp)
        else:
            from karna.geometri import las_mark

            terr, geo_t = las_mark(mapp)
    except (GeometriFel, OSError, ValueError) as exc:
        raise FlodenWebbFel(
            f"Kunde inte läsa K1 v2-geometri i {mapp.name}: {exc}", status_kod=400
        ) from exc

    if terr.shape != slag.shape or abs(geo_t.x_min - geo_s.x_min) > 1e-6:
        raise FlodenWebbFel(
            f"terrang.tif och markslag.tif matchar inte i {mapp.name}.", status_kod=400
        )

    veg_res = las_vegetation(mapp)
    if veg_res is not None:
        try:
            veg_m = vegetation_pa_marknat(veg_res[0], veg_res[1], geo_s)
        except GeometriFel:
            veg_m = np.zeros(slag.shape, dtype=np.float32)
    else:
        veg_m = np.zeros(slag.shape, dtype=np.float32)
    veg_m = np.where(np.isfinite(veg_m), np.maximum(veg_m, np.float32(0.0)), np.float32(0.0))
    return np.asarray(terr, dtype=np.float32), slag, veg_m, geo_s


def _sammanfoga_k1_rutor(
    rutor: Sequence[Path],
    *,
    krav_v2_terrang: bool,
    max_celler: int | None = None,
    max_celler_kontext: str = "analysen",
    max_celler_env: str | None = None,
) -> tuple[
    GeoTransformInfo,
    NDArray[np.float32],
    NDArray[np.float64],
    NDArray[np.bool_],
    NDArray[np.float32],
    tuple[ByggnadsPost, ...],
]:
    """Sammanfogar en eller flera K1-rutor med regeln 'djupast inne i rutan' (strömmande i RAM)."""
    if not rutor:
        raise FlodenWebbFel("Projektet saknar K1-rutor att analysera.", status_kod=404)

    hojd, bredd, x0, y1, px, _ = _uppskatta_k1_mosaik_celler(rutor, filnamn="markslag.tif")
    _kontrollera_webb_celltak(
        hojd * bredd,
        len(rutor),
        max_celler,
        kontext=max_celler_kontext,
        env_namn=max_celler_env,
    )

    bygg_per_id: dict[str, ByggnadsPost] = {}
    if len(rutor) == 1:
        terr0, slag0, veg0, geo0 = _las_en_k1_ruta_data(
            rutor[0], krav_v2_terrang=krav_v2_terrang, bygg_per_id=bygg_per_id
        )
        byggnader = tuple(sorted(bygg_per_id.values(), key=lambda b: b.byggnad_id))
        har_data = np.ones(slag0.shape, dtype=np.bool_)
        return (
            geo0,
            terr0,
            slag0.astype(np.float64),
            har_data,
            veg0,
            byggnader,
        )

    terr_ut = np.full((hojd, bredd), np.nan, dtype=np.float32)
    slag_ut = np.full((hojd, bredd), np.nan, dtype=np.float64)
    veg_ut = np.zeros((hojd, bredd), dtype=np.float32)
    har_data = np.zeros((hojd, bredd), dtype=np.bool_)
    djupast = np.full((hojd, bredd), -np.inf, dtype=np.float32)

    for mapp in rutor:
        terr, slag, veg, g = _las_en_k1_ruta_data(
            mapp, krav_v2_terrang=krav_v2_terrang, bygg_per_id=bygg_per_id
        )
        c0f = (g.x_min - x0) / px
        r0f = (y1 - g.y_max) / px
        if abs(c0f - round(c0f)) > 1e-3 or abs(r0f - round(r0f)) > 1e-3:
            raise FlodenWebbFel("K1-rutorna ligger inte på samma cellrutnät.", status_kod=400)
        c0i, r0i = round(c0f), round(r0f)
        h_i, b_i = slag.shape
        rr = np.arange(h_i, dtype=np.float32)
        cc = np.arange(b_i, dtype=np.float32)
        avst = np.minimum(
            np.minimum(rr[:, None] + 0.5, h_i - rr[:, None] - 0.5),
            np.minimum(cc[None, :] + 0.5, b_i - cc[None, :] - 0.5),
        )
        fonster = (slice(r0i, r0i + h_i), slice(c0i, c0i + b_i))
        battre = avst > djupast[fonster]
        terr_ut[fonster] = np.where(battre, terr, terr_ut[fonster])
        slag_ut[fonster] = np.where(battre, slag.astype(np.float64), slag_ut[fonster])
        veg_ut[fonster] = np.where(battre, veg, veg_ut[fonster])
        har_data[fonster] |= battre
        djupast[fonster] = np.where(battre, avst, djupast[fonster])
        del terr, slag, veg, avst, battre

    del djupast
    byggnader = tuple(sorted(bygg_per_id.values(), key=lambda b: b.byggnad_id))
    geo_ut = GeoTransformInfo(
        bredd=bredd,
        hojd=hojd,
        x_min=float(x0),
        y_max=float(y1),
        pixelstorlek_x=float(px),
        pixelstorlek_y=float(px),
        epsg=3011,
        dtype="float32",
    )
    return geo_ut, terr_ut, slag_ut, har_data, veg_ut, byggnader


def _tomt_mask_fran_form(
    form: BaseGeometry | None,
    geo: GeoTransformInfo,
    har_data: NDArray[np.bool_],
) -> NDArray[np.bool_]:
    if form is None:
        return har_data.copy()
    px = float(geo.pixelstorlek_x)
    e = geo.x_min + (np.arange(geo.bredd, dtype=np.float64) + 0.5) * px
    n = geo.y_max - (np.arange(geo.hojd, dtype=np.float64) + 0.5) * px
    ge, gn = np.meshgrid(e, n)
    inom = np.asarray(shapely.contains_xy(form, ge, gn), dtype=np.bool_)
    mask = inom & har_data
    if not np.any(mask):
        # Om polygonens kanter tangerar cellmittpunkter (smal rektangel) prövas intersects.
        mask = np.asarray(shapely.intersects_xy(form, ge, gn), dtype=np.bool_) & har_data
    if not np.any(mask):
        raise FlodenWebbFel(
            "Projektets avgränsning täcker inga giltiga celler i K1-markmodellen.",
            status_kod=400,
        )
    return mask


def _ladda_projekt_geometri(
    kartverktyg: KartverktygTjanst,
    projekt_tjanst: ProjektTjanst,
    omrade_id: str,
    *,
    krav_v2_terrang: bool,
    max_celler: int | None = None,
    max_celler_kontext: str = "analysen",
    max_celler_env: str | None = None,
) -> _ProjektGeometri:
    """Laddar projektets K1-geometri via `kartverktyg.kalla(omrade_id)` (både demo och geografi)."""
    from webb.fragor import fore_tung_berakning

    fore_tung_berakning()  # indata är validerade; platsen tas före inläsningen (2.1)
    kalla: Projektkalla | None = None
    rutor: tuple[Path, ...] = ()
    form: BaseGeometry | None = None
    stampel_delar: list[str] = [omrade_id]

    try:
        kalla = kartverktyg.kalla(omrade_id)
    except FlodenWebbFel as exc:
        if omrade_id == PROJEKT_ID and exc.status_kod == 404:
            # Demokvarteret kan ha byggd K1-markmodell utan färdiga demokörningar (t.ex. i tester).
            rutor = projekt_tjanst.markmodell_rutor(omrade_id)
        else:
            raise

    if kalla is not None:
        mall = (
            kalla.mallar.get("vatten")
            or kalla.mallar.get("dagsljus")
            or next(iter(kalla.mallar.values()), None)
        )
        if mall is None:
            raise FlodenWebbFel(f"Projektet '{omrade_id}' saknar K1-bas.", status_kod=404)
        rutor = tuple(r.mapp for r in mall.rutor if (r.mapp / "markslag.tif").is_file())
        form = kalla.projektform()
        stampel_delar.append(str(kalla.stampel))

    if not rutor:
        raise FlodenWebbFel(
            f"Projektet '{omrade_id}' saknar K1-rutor med markslag.tif.",
            status_kod=404,
        )

    for mapp in rutor:
        for filnamn in ("terrang.tif", "markslag.tif", "byggnader.gpkg", "vegetation.tif"):
            p = mapp / filnamn
            if p.is_file():
                with contextlib.suppress(OSError):
                    stampel_delar.append(f"{mapp.name}/{filnamn}:{p.stat().st_mtime_ns}")

    geo, terrang_m, markslag, har_data, veg_m, byggnader = _sammanfoga_k1_rutor(
        rutor,
        krav_v2_terrang=krav_v2_terrang,
        max_celler=max_celler,
        max_celler_kontext=max_celler_kontext,
        max_celler_env=max_celler_env,
    )
    tomt_mask = _tomt_mask_fran_form(form, geo, har_data)
    _, bygg_mask = _brann_byggnader_mask(
        np.where(np.isfinite(terrang_m), terrang_m, np.float32(0.0)),
        geo,
        byggnader,
    )
    # För v1-rutor utan byggnader.gpkg används markslag 9 som byggnadsmask.
    if not byggnader:
        bygg_mask = np.isfinite(markslag) & (markslag == float(K1_MARKSLAG_BYGGNAD))
    else:
        bygg_mask &= har_data

    stampel = sha256_bytes("|".join(stampel_delar).encode("utf-8"))[:16]
    return _ProjektGeometri(
        omrade_id=omrade_id,
        geo=geo,
        terrang_m=terrang_m,
        markslag=markslag,
        har_data=har_data,
        vegetation_m=veg_m,
        byggnader=byggnader,
        bygg_mask=bygg_mask,
        tomt_mask=tomt_mask,
        kalla=kalla,
        stampel=stampel,
        rutor=rutor,
    )


# ------------------------------------------------------------------ scenarioladdning & minne


def _tolka_polygon_ringar(
    geometri: Mapping[str, Any] | None,
) -> list[list[tuple[float, float]]] | None:
    if not isinstance(geometri, Mapping) or geometri.get("type") != "Polygon":
        return None
    koord = geometri.get("coordinates")
    if not isinstance(koord, Sequence) or isinstance(koord, str | bytes) or not koord:
        return None
    ringar: list[list[tuple[float, float]]] = []
    for r in koord:
        if not isinstance(r, Sequence) or isinstance(r, str | bytes):
            raise ValueError("Ogiltig polygonring.")
        punkter: list[tuple[float, float]] = []
        for p in r:
            if not isinstance(p, Sequence) or isinstance(p, str | bytes) or len(p) < 2:
                raise ValueError("Ogiltig polygonpunkt.")
            raw_x, raw_y = p[0], p[1]
            if isinstance(raw_x, bool) or isinstance(raw_y, bool):
                raise ValueError("Polygonkoordinater måste vara ändliga tal.")
            try:
                fx, fy = float(raw_x), float(raw_y)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("Polygonkoordinater måste vara ändliga tal.") from exc
            if not (math.isfinite(fx) and math.isfinite(fy)):
                raise ValueError("Polygonkoordinater måste vara ändliga tal.")
            punkter.append((fx, fy))
        if len(punkter) >= 3:
            ringar.append(punkter)
    return ringar or None


def _rasterisera_polygon(
    geometri: Mapping[str, Any] | None,
    geo: GeoTransformInfo,
) -> NDArray[np.bool_] | None:
    ringar = _tolka_polygon_ringar(geometri)
    if not ringar:
        return None
    yttre = ringar[0]
    hal = ringar[1:]
    try:
        poly = Polygon(yttre, holes=hal)
    except (TypeError, ValueError):
        return None
    if poly.is_empty:
        return None
    minx, miny, maxx, maxy = poly.bounds
    if not (
        math.isfinite(minx) and math.isfinite(miny) and math.isfinite(maxx) and math.isfinite(maxy)
    ):
        raise ValueError("Polygonkoordinater måste vara ändliga tal.")
    px = float(geo.pixelstorlek_x)
    e_max = float(geo.x_min) + geo.bredd * px
    n_min = float(geo.y_max) - geo.hojd * px
    if maxx < geo.x_min or minx > e_max or maxy < n_min or miny > geo.y_max:
        return None
    cx0 = max(minx, geo.x_min - px)
    cx1 = min(maxx, e_max + px)
    cy0 = max(miny, n_min - px)
    cy1 = min(maxy, geo.y_max + px)
    try:
        k0 = max(int(math.floor((cx0 - geo.x_min) / px)) - 1, 0)
        k1 = min(int(math.ceil((cx1 - geo.x_min) / px)) + 1, geo.bredd)
        r0 = max(int(math.floor((geo.y_max - cy1) / px)) - 1, 0)
        r1 = min(int(math.ceil((geo.y_max - cy0) / px)) + 1, geo.hojd)
    except OverflowError as exc:
        raise ValueError("Polygonkoordinater ligger utanför giltigt talområde.") from exc
    if k1 <= k0 or r1 <= r0:
        return None
    e = geo.x_min + (np.arange(k0, k1, dtype=np.float64) + 0.5) * px
    n = geo.y_max - (np.arange(r0, r1, dtype=np.float64) + 0.5) * px
    ge, gn = np.meshgrid(e, n)
    lokal = np.asarray(shapely.contains_xy(poly, ge, gn), dtype=np.bool_)
    if not np.any(lokal):
        return None
    mask = np.zeros((geo.hojd, geo.bredd), dtype=np.bool_)
    mask[r0:r1, k0:k1] = lokal
    return mask


def _fyll_borttagen_byggnad_markslag(
    markslag: NDArray[np.float64],
    fyll: NDArray[np.bool_],
    giltig: NDArray[np.bool_],
) -> NDArray[np.float64]:
    """Ersätter riven byggnads celler med närmaste giltiga markslag (annars hårdgjort=1)."""
    from scipy import ndimage

    ut = markslag.copy()
    if not np.any(fyll):
        return ut
    kalla_ok = giltig & np.isfinite(ut) & (~fyll) & (ut != float(K1_MARKSLAG_BYGGNAD))
    if not np.any(kalla_ok):
        ut[fyll] = float(HARDGJORT)
        return ut
    idx: Any = ndimage.distance_transform_edt(
        ~kalla_ok, return_distances=False, return_indices=True
    )
    ut[fyll] = ut[idx[0][fyll], idx[1][fyll]]
    return ut


def _ladda_scenario_andringar(
    kartverktyg: KartverktygTjanst,
    proj_geom: _ProjektGeometri,
    scenario: str | None,
    inline_ritlager: Mapping[str, Any] | None = None,
    inline_andringar: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], str] | None:
    """Hämtar K9-ändringar för ett scenario eller inline-förslag utan att skriva något på disk."""
    andringar: list[dict[str, Any]] = []
    if scenario is not None:
        if kartverktyg.finns_scenario(proj_geom.omrade_id, scenario):
            sc_dok = (
                kartverktyg.hamta_scenario(proj_geom.omrade_id, scenario)
                if proj_geom.kalla is not None
                else kartverktyg._las(proj_geom.omrade_id, scenario)  # noqa: SLF001 - samma paket
            )
            ra_andringar = sc_dok.get("andringar")
            if isinstance(ra_andringar, list):
                andringar.extend(dict(a) for a in ra_andringar if isinstance(a, Mapping))
            elif sc_dok.get("ritlager") is not None:
                try:
                    andringar.extend(ritl.oversatt(sc_dok["ritlager"]).k9)
                except RitatFel as exc:
                    raise FlodenWebbFel(
                        f"Ogiltigt ritlager i scenario '{scenario}': {exc}", status_kod=400
                    ) from exc
        else:
            hittad_fil: Path | None = None
            kalla = proj_geom.kalla
            if kalla is not None and kalla.mapp is not None:
                sfil = kalla.mapp / "scenarier.json"
                if sfil.is_file():
                    try:
                        raw = json.loads(sfil.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        raw = {}
                    for post in raw.get("scenarier", []) if isinstance(raw, Mapping) else []:
                        if isinstance(post, Mapping) and post.get("slug") == scenario:
                            for nyckel in ("k9_vatten", "k9_dagsljus", "k9"):
                                rel = post.get(nyckel)
                                if isinstance(rel, str) and (kalla.mapp / rel).is_file():
                                    hittad_fil = kalla.mapp / rel
                                    break
                            break
            if hittad_fil is None:
                raise FlodenWebbFel(
                    f"Det finns inget sparat scenario '{scenario}' i projektet "
                    f"'{proj_geom.omrade_id}'.",
                    status_kod=404,
                )
            try:
                sc_obj = las_scenario(hittad_fil)
            except (ScenarioFel, OSError) as exc:
                raise FlodenWebbFel(
                    f"Kunde inte läsa scenario '{scenario}': {exc}", status_kod=400
                ) from exc
            andringar.extend(a.till_dict() for a in sc_obj.andringar)

    if inline_ritlager is not None or inline_andringar is not None:
        fria: list[dict[str, Any]] = []
        for idx, a in enumerate(inline_andringar or ()):
            if not isinstance(a, Mapping):
                raise FlodenWebbFel(
                    f"Ogiltig K9-ändring på index {idx}: måste vara ett JSON-objekt.",
                    status_kod=400,
                )
            fria.append(dict(a))
        try:
            ihop, _ = ritl.sla_ihop(fria, inline_ritlager)
        except RitatFel as exc:
            raise FlodenWebbFel(f"Ogiltigt ritlager/förslag: {exc}", status_kod=400) from exc
        andringar.extend(ihop)

    if scenario is None and inline_ritlager is None and inline_andringar is None:
        return None

    # Deterministisk sortering efter andring_id (samma regel som karna.k9_till_k1).
    andringar.sort(key=lambda a: str(a.get("andring_id", "")))
    nyckel = sha256_bytes(
        json.dumps(andringar, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    )[:16]
    return andringar, nyckel


def _k9_andligt_tal(v: Any, falt: str, a: Andring) -> float:
    if isinstance(v, bool) or not isinstance(v, int | float):
        raise FlodenWebbFel(
            f"Ogiltig K9-ändring ({a.typ} '{a.andring_id}'): '{falt}' måste vara ett ändligt tal.",
            status_kod=400,
        )
    try:
        fv = float(v)
    except (TypeError, ValueError, OverflowError) as exc:
        raise FlodenWebbFel(
            f"Ogiltig K9-ändring ({a.typ} '{a.andring_id}'): '{falt}' måste vara ett ändligt tal.",
            status_kod=400,
        ) from exc
    if not math.isfinite(fv):
        raise FlodenWebbFel(
            f"Ogiltig K9-ändring ({a.typ} '{a.andring_id}'): '{falt}' måste vara ett ändligt tal.",
            status_kod=400,
        )
    return fv


def _k9_heltal(
    v: Any, falt: str, a: Andring, *, minst: int | None = None, max_v: int | None = None
) -> int:
    if isinstance(v, bool) or not isinstance(v, int | float):
        raise FlodenWebbFel(
            f"Ogiltig K9-ändring ({a.typ} '{a.andring_id}'): '{falt}' måste vara ett heltal.",
            status_kod=400,
        )
    try:
        fv = float(v)
    except OverflowError as exc:
        raise FlodenWebbFel(
            f"Ogiltig K9-ändring ({a.typ} '{a.andring_id}'): '{falt}' måste vara ett heltal.",
            status_kod=400,
        ) from exc
    if not math.isfinite(fv) or not fv.is_integer():
        raise FlodenWebbFel(
            f"Ogiltig K9-ändring ({a.typ} '{a.andring_id}'): '{falt}' måste vara ett heltal.",
            status_kod=400,
        )
    iv = int(fv)
    if minst is not None and iv < minst:
        raise FlodenWebbFel(
            f"Ogiltig K9-ändring ({a.typ} '{a.andring_id}'): '{falt}' måste vara >= {minst}.",
            status_kod=400,
        )
    if max_v is not None and iv > max_v:
        raise FlodenWebbFel(
            f"Ogiltig K9-ändring ({a.typ} '{a.andring_id}'): '{falt}' måste vara <= {max_v}.",
            status_kod=400,
        )
    return iv


def _tillampa_scenario_i_minnet(
    proj_geom: _ProjektGeometri,
    andringar: Sequence[Mapping[str, Any]],
    nyckel: str,
) -> _ScenarioTillstand:
    """Tillämpar K9/K50-ändringar i minnet på terräng, markslag, vegetation och byggnader."""
    geo = proj_geom.geo
    terrang = proj_geom.terrang_m.copy()
    markslag = proj_geom.markslag.copy()
    veg = proj_geom.vegetation_m.copy()
    bygg_per_id: dict[str, ByggnadsPost] = {b.byggnad_id: b for b in proj_geom.byggnader}
    yt_overlagring: dict[str, NDArray[np.bool_]] = {}
    nya_trad_mask = np.zeros(proj_geom.tomt_mask.shape, dtype=np.bool_)
    nya_busk_mask = np.zeros(proj_geom.tomt_mask.shape, dtype=np.bool_)
    borttagna_bygg: list[ByggnadsPost] = []

    for ra in andringar:
        try:
            a = Andring.fran_dict(ra)
        except (ScenarioFel, KeyError, TypeError, ValueError, IndexError, OverflowError) as exc:
            raise FlodenWebbFel(f"Ogiltig K9-ändring: {exc}", status_kod=400) from exc
        e = a.egenskaper

        if a.typ == "byggnad_bort":
            bid = str(e.get("byggnads_id", ""))
            gammal = bygg_per_id.pop(bid, None)
            if gammal is not None:
                borttagna_bygg.append(gammal)

        elif a.typ == "byggnad_hojd":
            bid = str(e.get("byggnads_id", ""))
            bef = bygg_per_id.get(bid)
            ny_tak_val = (
                _k9_andligt_tal(e["tak_rh2000"], "tak_rh2000", a)
                if "tak_rh2000" in e and e["tak_rh2000"] is not None
                else None
            )
            ny_hojd_val = (
                _k9_andligt_tal(e["hojd_m"], "hojd_m", a)
                if "hojd_m" in e and e["hojd_m"] is not None
                else None
            )
            if bef is not None:
                if ny_tak_val is not None:
                    ny_tak = ny_tak_val
                    ny_hojd = max(0.1, ny_tak - bef.markhojd_rh2000)
                elif ny_hojd_val is not None:
                    ny_hojd = max(0.1, ny_hojd_val)
                    ny_tak = bef.markhojd_rh2000 + ny_hojd
                else:
                    continue
                bygg_per_id[bid] = replace(
                    bef,
                    takhojd_rh2000=ny_tak,
                    hojd_m=ny_hojd,
                    hojdkalla="andring",
                )

        elif a.typ == "byggnad_ny":
            if "tak_rh2000" in e and e["tak_rh2000"] is not None:
                tak_rh_forval: float | None = _k9_andligt_tal(e["tak_rh2000"], "tak_rh2000", a)
            else:
                tak_rh_forval = None
            hojd_raw = e.get("hojd_m", 9.0)
            hojd_forval = (
                max(0.1, _k9_andligt_tal(hojd_raw, "hojd_m", a)) if hojd_raw is not None else 9.0
            )
            vaningar_val = (
                _k9_heltal(e["vaningar"], "vaningar", a, minst=1)
                if e.get("vaningar") is not None
                else None
            )
            try:
                mask = _rasterisera_polygon(a.geometri, geo)
            except (TypeError, ValueError, IndexError, OverflowError) as exc:
                raise FlodenWebbFel(
                    f"Ogiltig geometri i byggnad_ny '{a.andring_id}': {exc}", status_kod=400
                ) from exc
            if mask is None:
                continue
            try:
                ringar = _tolka_polygon_ringar(a.geometri)
                if not ringar:
                    continue
                yttre = tuple(ringar[0])
                if len(yttre) > 1 and yttre[0] == yttre[-1]:
                    yttre = yttre[:-1]
                hal_ringar = tuple(
                    tuple(r[:-1] if len(r) > 1 and r[0] == r[-1] else r) for r in ringar[1:]
                )
            except (TypeError, ValueError, IndexError, OverflowError) as exc:
                raise FlodenWebbFel(
                    f"Ogiltig geometri i byggnad_ny '{a.andring_id}': {exc}", status_kod=400
                ) from exc
            terr_saker = np.where(np.isfinite(terrang), terrang, np.float32(0.0))
            try:
                mark_under = float(_markhojd_under_byggnad_geo(terr_saker, geo, yttre, hal_ringar))
            except Exception:  # noqa: BLE001 - fallback till medelvärde inom fotavtrycket
                vals = terrang[mask & np.isfinite(terrang)]
                mark_under = float(np.median(vals)) if vals.size else 0.0
            if tak_rh_forval is not None:
                tak_rh = tak_rh_forval
                hojd_m = max(0.1, tak_rh - mark_under)
            else:
                hojd_m = hojd_forval
                tak_rh = mark_under + hojd_m
            try:
                bygg_per_id[a.andring_id] = ByggnadsPost(
                    byggnad_id=a.andring_id,
                    polygon=yttre,
                    hal=hal_ringar,
                    takhojd_rh2000=tak_rh,
                    markhojd_rh2000=mark_under,
                    hojd_m=hojd_m,
                    takform=str(e["takform"]) if e.get("takform") is not None else None,
                    andamal=str(e["andamal"]) if e.get("andamal") is not None else None,
                    vaningar=vaningar_val,
                    kalla="plan",
                    osakerhet_hojd_m=None,
                    hojdkalla="andring",
                )
            except (ByggnadsregisterFel, TypeError, ValueError, OverflowError) as exc:
                raise FlodenWebbFel(
                    f"Ogiltig byggnad_ny '{a.andring_id}': {exc}", status_kod=400
                ) from exc
            markslag[mask & proj_geom.har_data] = float(K1_MARKSLAG_BYGGNAD)
            veg[mask] = np.float32(0.0)
            nya_trad_mask &= ~mask
            nya_busk_mask &= ~mask

        elif a.typ == "markhojd":
            niva_val = (
                _k9_andligt_tal(e["niva_rh2000"], "niva_rh2000", a)
                if "niva_rh2000" in e and e["niva_rh2000"] is not None
                else None
            )
            delta_val = (
                _k9_andligt_tal(e["delta_m"], "delta_m", a)
                if "delta_m" in e and e["delta_m"] is not None
                else None
            )
            ms_val = (
                _k9_heltal(e["markslag"], "markslag", a, minst=0, max_v=9)
                if "markslag" in e and e["markslag"] is not None
                else None
            )
            try:
                mask = _rasterisera_polygon(a.geometri, geo)
            except (TypeError, ValueError, IndexError, OverflowError) as exc:
                raise FlodenWebbFel(
                    f"Ogiltig geometri i markhojd '{a.andring_id}': {exc}", status_kod=400
                ) from exc
            if mask is None:
                continue
            if niva_val is not None:
                terrang[mask] = np.float32(niva_val)
            elif delta_val is not None:
                terrang[mask] = terrang[mask] + np.float32(delta_val)
            if ms_val is not None:
                markslag[mask & proj_geom.har_data] = float(ms_val)

        elif a.typ == "markslag":
            kod = e.get("kod")
            kod_val = _k9_heltal(kod, "kod", a, minst=0, max_v=9) if kod is not None else None
            try:
                mask = _rasterisera_polygon(a.geometri, geo)
            except (TypeError, ValueError, IndexError, OverflowError) as exc:
                raise FlodenWebbFel(
                    f"Ogiltig geometri i markslag '{a.andring_id}': {exc}", status_kod=400
                ) from exc
            if mask is None:
                continue
            if kod_val is not None:
                markslag[mask & proj_geom.har_data] = float(kod_val)

        elif a.typ == "magasin":
            ms_mag = (
                _k9_heltal(e["markslag"], "markslag", a, minst=0, max_v=9)
                if "markslag" in e and e["markslag"] is not None
                else None
            )
            try:
                mask = _rasterisera_polygon(a.geometri, geo)
            except (TypeError, ValueError, IndexError, OverflowError) as exc:
                raise FlodenWebbFel(
                    f"Ogiltig geometri i magasin '{a.andring_id}': {exc}", status_kod=400
                ) from exc
            if mask is None:
                continue
            if ms_mag is not None:
                markslag[mask & proj_geom.har_data] = float(ms_mag)
            else:
                bef_regn = yt_overlagring.get("regnbadd")
                yt_overlagring["regnbadd"] = (
                    (bef_regn | mask) if bef_regn is not None else mask.copy()
                )

        elif a.typ == "vegetation":
            hojd_raw = e.get("hojd_m")
            h_veg_val = (
                max(0.0, _k9_andligt_tal(hojd_raw, "hojd_m", a)) if hojd_raw is not None else None
            )
            try:
                mask = _rasterisera_polygon(a.geometri, geo)
            except (TypeError, ValueError, IndexError, OverflowError) as exc:
                raise FlodenWebbFel(
                    f"Ogiltig geometri i vegetation '{a.andring_id}': {exc}", status_kod=400
                ) from exc
            if mask is None:
                continue
            if h_veg_val is not None:
                h_m = h_veg_val
                veg[mask] = np.float32(h_m)
                if h_m >= TRAD_HOJD_GRANS_M:
                    nya_trad_mask |= mask
                    nya_busk_mask &= ~mask
                elif h_m >= BUSK_HOJD_MIN_M:
                    nya_busk_mask |= mask
                    nya_trad_mask &= ~mask
                else:
                    nya_trad_mask &= ~mask
                    nya_busk_mask &= ~mask

    bygg_efter = tuple(sorted(bygg_per_id.values(), key=lambda b: b.byggnad_id))
    _, bygg_mask_efter = _brann_byggnader_mask(
        np.where(np.isfinite(terrang), terrang, np.float32(0.0)),
        geo,
        bygg_efter,
    )
    bygg_mask_efter &= proj_geom.har_data

    if borttagna_bygg:
        _, bort_mask = _brann_byggnader_mask(
            np.where(np.isfinite(terrang), terrang, np.float32(0.0)),
            geo,
            borttagna_bygg,
        )
        rivna_celler = bort_mask & (~bygg_mask_efter) & (markslag == float(K1_MARKSLAG_BYGGNAD))
        markslag = _fyll_borttagen_byggnad_markslag(markslag, rivna_celler, proj_geom.har_data)

    return _ScenarioTillstand(
        terrang_m=terrang,
        markslag=markslag,
        vegetation_m=veg,
        byggnader=bygg_efter,
        bygg_mask=bygg_mask_efter,
        yt_overlagring=yt_overlagring,
        nya_trad_mask=nya_trad_mask,
        nya_busk_mask=nya_busk_mask,
        nyckel=nyckel,
    )


# ------------------------------------------------------------------ GYF (U16)


def _tolka_gyf_tillagg(raw: Any) -> list[GyfTillagg]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise FlodenWebbFel("Fältet 'tillagg' ska vara en lista av objekt.", status_kod=400)
    ut: list[GyfTillagg] = []
    for idx, post in enumerate(raw):
        if not isinstance(post, Mapping):
            raise FlodenWebbFel(f"tillagg[{idx}] måste vara ett JSON-objekt.", status_kod=400)
        tid = post.get("tillagg_id")
        if not isinstance(tid, str) or not tid.strip():
            raise FlodenWebbFel(f"tillagg[{idx}] saknar giltigt 'tillagg_id'.", status_kod=400)
        area = _tolka_andligt_tal(post, "area_m2", -1.0, min_v=0.0)
        faktor_raw = post.get("faktor")
        faktor: float | None = None
        if faktor_raw is not None:
            faktor = _tolka_andligt_tal(post, "faktor", 0.0, min_v=0.0)
        namn = str(post.get("namn", "")) if post.get("namn") is not None else ""
        try:
            ut.append(GyfTillagg(tillagg_id=tid.strip(), area_m2=area, faktor=faktor, namn=namn))
        except EkologiFel as exc:
            raise FlodenWebbFel(str(exc), status_kod=400) from exc
    return ut


def _gyf_faktor_raster(
    markslag: NDArray[np.float64],
    tomt_mask: NDArray[np.bool_],
    gyf_profil: Any,
    yt_overlagring: Mapping[str, NDArray[np.bool_]] | None = None,
) -> NDArray[np.float32]:
    """Bygger per-cell GYF-faktor-raster (float32, NaN utanför tomt) för spatial visning."""
    ut = np.full(markslag.shape, np.nan, dtype=np.float32)
    ok = tomt_mask & np.isfinite(markslag)
    ut[ok] = np.float32(0.0)
    for kod, df in gyf_profil.k1_kod_till_delfaktor().items():
        traff = ok & (markslag == float(kod))
        if bool(np.any(traff)):
            ut[traff] = np.float32(df.faktor)
    if yt_overlagring:
        sett = np.zeros(markslag.shape, dtype=bool)
        for fid in gyf_profil.effektiv_overlagring_prioritet():
            mask = yt_overlagring.get(fid)
            df = gyf_profil.delfaktorer.get(fid)
            if mask is None or df is None:
                continue
            ny = ok & mask & (~sett)
            if bool(np.any(ny)):
                ut[ny] = np.float32(df.faktor)
                sett |= ny
    return ut


def kor_gyf_analys(
    kartverktyg: KartverktygTjanst,
    projekt_tjanst: ProjektTjanst,
    payload: Mapping[str, Any],
    *,
    lager_cache: VarmestressLagerCache | None = None,
    spara: bool = False,
    projekt_mapp: Path | None = None,
) -> dict[str, Any]:
    """Deterministisk GYF-analys (med valfri före/efter-jämförelse) för `/api/analys/gyf`."""
    omrade_id = payload.get("omrade_id")
    if not isinstance(omrade_id, str) or not omrade_id.strip():
        raise FlodenWebbFel("Obligatoriskt fält 'omrade_id' saknas eller är tomt.", status_kod=400)
    omrade_id = omrade_id.strip()

    profil_raw = payload.get("profil", STANDARD_GYF_PROFIL)
    if profil_raw is None or profil_raw == "":
        profil_id = STANDARD_GYF_PROFIL
    elif isinstance(profil_raw, str):
        profil_id = profil_raw.strip().lower()
    else:
        raise FlodenWebbFel(
            "Fältet 'profil' måste vara text ('stockholm', 'goteborg' eller 'malmo').",
            status_kod=400,
        )

    profiler = ladda_gyf_profiler()
    gyf_profil = profiler.get(profil_id)
    if gyf_profil is None:
        giltiga = ", ".join(sorted(profiler))
        raise FlodenWebbFel(
            f"Okänd GYF-profil '{profil_id}'. Giltiga profiler: {giltiga}.",
            status_kod=400,
        )

    scenario_raw = payload.get("scenario")
    scenario: str | None = None
    if scenario_raw is not None and scenario_raw != "":
        if not isinstance(scenario_raw, str) or not scenario_raw.strip():
            raise FlodenWebbFel(
                "Fältet 'scenario' ska vara ett sparat scenarios id (text).", status_kod=400
            )
        scenario = scenario_raw.strip()

    inline_ritlager = payload.get("ritlager")
    if inline_ritlager is not None and not isinstance(inline_ritlager, Mapping):
        raise FlodenWebbFel("Fältet 'ritlager' måste vara ett K50-JSON-objekt.", status_kod=400)
    inline_andringar = payload.get("andringar")
    if inline_andringar is not None and not isinstance(inline_andringar, list):
        raise FlodenWebbFel(
            "Fältet 'andringar' måste vara en lista av K9-ändringar.", status_kod=400
        )

    extra_tillagg = _tolka_gyf_tillagg(payload.get("tillagg"))

    proj_geom = _ladda_projekt_geometri(
        kartverktyg,
        projekt_tjanst,
        omrade_id,
        krav_v2_terrang=False,
        max_celler=max_gyf_celler(),
        max_celler_kontext="GYF-analys",
        max_celler_env=FLODEN_MAX_GYF_CELLER_ENV,
    )
    cell_m = float(proj_geom.geo.pixelstorlek_x)
    cell_area_m2 = cell_m * cell_m

    sc_pack = _ladda_scenario_andringar(
        kartverktyg,
        proj_geom,
        scenario,
        inline_ritlager=inline_ritlager,
        inline_andringar=inline_andringar,
    )

    # Före: markslag + befintlig trädkrontäckning ur vegetation.tif (>= 2 m, ej på tak).
    bef_trad_fore = (
        proj_geom.tomt_mask & (~proj_geom.bygg_mask) & (proj_geom.vegetation_m >= TRAD_HOJD_GRANS_M)
    )
    tillagg_fore: list[GyfTillagg] = []
    if bool(np.any(bef_trad_fore)) and "befintligt_trad" in gyf_profil.tillaggsfaktorer:
        tillagg_fore.append(
            GyfTillagg(
                tillagg_id="befintligt_trad",
                area_m2=float(np.count_nonzero(bef_trad_fore)) * cell_area_m2,
            )
        )
    if sc_pack is None and extra_tillagg:
        tillagg_fore.extend(extra_tillagg)

    try:
        fore_res: GyfResultat = berakna_gyf_fran_raster(
            proj_geom.markslag,
            cell_m,
            profil=gyf_profil,
            tomt_mask=proj_geom.tomt_mask,
            tillagg=tillagg_fore,
        )
    except EkologiFel as exc:
        raise FlodenWebbFel(str(exc), status_kod=400) from exc

    fore_dict = gyf_till_dict(fore_res)
    efter_dict: dict[str, Any] | None = None
    jamforelse_dict: dict[str, Any] | None = None
    aktiv_dict: dict[str, Any] = fore_dict
    varningar: list[str] = list(fore_res.varningar)

    if sc_pack is not None:
        andringar, nyckel = sc_pack
        st_efter = _tillampa_scenario_i_minnet(proj_geom, andringar, nyckel)

        bevarade_trad = (
            proj_geom.tomt_mask
            & (~st_efter.bygg_mask)
            & (proj_geom.vegetation_m >= TRAD_HOJD_GRANS_M)
            & (st_efter.vegetation_m >= TRAD_HOJD_GRANS_M)
            & (~st_efter.nya_trad_mask)
        )
        nya_trad = proj_geom.tomt_mask & (~st_efter.bygg_mask) & st_efter.nya_trad_mask
        nya_buskar = (
            proj_geom.tomt_mask
            & (~st_efter.bygg_mask)
            & st_efter.nya_busk_mask
            & (~st_efter.nya_trad_mask)
        )
        tillagg_efter: list[GyfTillagg] = []
        if bool(np.any(bevarade_trad)) and "befintligt_trad" in gyf_profil.tillaggsfaktorer:
            tillagg_efter.append(
                GyfTillagg(
                    tillagg_id="befintligt_trad",
                    area_m2=float(np.count_nonzero(bevarade_trad)) * cell_area_m2,
                )
            )
        if bool(np.any(nya_trad)) and "trad_krontackning" in gyf_profil.tillaggsfaktorer:
            tillagg_efter.append(
                GyfTillagg(
                    tillagg_id="trad_krontackning",
                    area_m2=float(np.count_nonzero(nya_trad)) * cell_area_m2,
                )
            )
        if bool(np.any(nya_buskar)) and "buskskikt" in gyf_profil.tillaggsfaktorer:
            tillagg_efter.append(
                GyfTillagg(
                    tillagg_id="buskskikt",
                    area_m2=float(np.count_nonzero(nya_buskar)) * cell_area_m2,
                )
            )
        if extra_tillagg:
            tillagg_efter.extend(extra_tillagg)

        try:
            efter_res = berakna_gyf_fran_raster(
                st_efter.markslag,
                cell_m,
                profil=gyf_profil,
                tomt_mask=proj_geom.tomt_mask,
                yt_overlagring=st_efter.yt_overlagring or None,
                tillagg=tillagg_efter,
            )
            jfr = jamfor_gyf(fore_res, efter_res)
        except EkologiFel as exc:
            raise FlodenWebbFel(str(exc), status_kod=400) from exc

        efter_dict = gyf_till_dict(efter_res)
        jfr_ra = gyf_jamforelse_till_dict(jfr)
        jamforelse_dict = {
            "format": jfr_ra["format"],
            "profil_id": jfr_ra["profil_id"],
            "riktmarke": jfr_ra["riktmarke"],
            "delta_gyf": jfr_ra["delta_gyf"],
            "delta_eko_effektiv_area_m2": jfr_ra["delta_eko_effektiv_area_m2"],
            "delta_grund_eko_effektiv_area_m2": jfr_ra["delta_grund_eko_effektiv_area_m2"],
            "delta_tillagg_eko_effektiv_area_m2": jfr_ra["delta_tillagg_eko_effektiv_area_m2"],
            "delta_tomt_area_m2": jfr_ra["delta_tomt_area_m2"],
            "uppfyller_mal": bool(jfr.uppfyller_mal_efter),
            "uppfyller_mal_fore": bool(jfr.uppfyller_mal_fore),
            "uppfyller_mal_efter": bool(jfr.uppfyller_mal_efter),
            "saknas_till_mal_fore_m2": jfr_ra["saknas_till_mal_fore_m2"],
            "saknas_till_mal_m2": jfr_ra["saknas_till_mal_m2"],
            "per_delfaktor": jfr_ra["per_delfaktor"],
            "varningar": jfr_ra["varningar"],
        }
        aktiv_dict = efter_dict
        varningar = list(dict.fromkeys([*varningar, *jfr.varningar]))

    gyf_r0, gyf_r1, gyf_c0, gyf_c1 = _fonster_for_mask(proj_geom.tomt_mask)
    gyf_utbr = Utbredning(
        x_min=float(proj_geom.geo.x_min + gyf_c0 * cell_m),
        y_min=float(proj_geom.geo.y_max - gyf_r1 * cell_m),
        x_max=float(proj_geom.geo.x_min + gyf_c1 * cell_m),
        y_max=float(proj_geom.geo.y_max - gyf_r0 * cell_m),
    )
    gyf_ras_fore = _gyf_faktor_raster(
        proj_geom.markslag[gyf_r0:gyf_r1, gyf_c0:gyf_c1],
        proj_geom.tomt_mask[gyf_r0:gyf_r1, gyf_c0:gyf_c1],
        gyf_profil,
    )
    gyf_tag = hashlib.sha256(
        json.dumps(
            {
                "omrade_id": omrade_id,
                "stampel": proj_geom.stampel,
                "profil": gyf_profil.profil_id,
                "sc": sc_pack[1] if sc_pack is not None else "nulage",
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()[:12]

    def _bygg_gyf_lager(
        typ: str,
        lager_id: str,
        ras_f32: NDArray[np.float32],
        tak_w: NDArray[np.bool_],
        lo_v: float,
        hi_v: float,
    ) -> dict[str, Any]:
        skillnad = typ == "skillnad"
        farg_namn = "skillnad" if skillnad else "stromtathet"
        etikett, enhet = etikett_och_enhet("gyf")
        har_tak = bool(np.any(tak_w))
        troskel = 0.02 if skillnad else 0.0
        bild = rita_bild(
            ras_f32,
            farg_namn,
            lo=lo_v,
            hi=hi_v,
            troskel=troskel,
            dold=tak_w if har_tak else None,
        )
        if lager_cache is not None:
            lager_cache.satt(omrade_id, lager_id, bild.png, gyf_utbr)
        kodat_proj = urllib.parse.quote(omrade_id, safe="")
        kodat_id = urllib.parse.quote(lager_id, safe="")
        return {
            "id": lager_id,
            "roll": "gyf",
            "typ": typ,
            "etikett": etikett,
            "enhet": enhet,
            "farg": farg_namn,
            "stil": "ekologi_gyf",
            "skala": {"min": float(-hi_v if skillnad else lo_v), "max": float(hi_v)},
            "teckenforklaring": teckenforklaring(farg_namn, lo_v, hi_v, troskel=troskel),
            "utbredning": gyf_utbr.som_dict(),
            "pixelstorlek_m": float(cell_m),
            "bredd_px": int(bild.bredd_px),
            "hojd_px": int(bild.hojd_px),
            "tak_maskat": har_tak,
            "png": f"/api/kartverktyg/{kodat_proj}/gyf/{kodat_id}.png",
        }

    gyf_lager: dict[str, dict[str, Any] | None] = {
        "gyf_fore": _bygg_gyf_lager(
            "bas",
            f"gyf_{gyf_tag}_fore",
            gyf_ras_fore,
            proj_geom.bygg_mask[gyf_r0:gyf_r1, gyf_c0:gyf_c1],
            0.0,
            1.0,
        ),
        "gyf_efter": None,
        "gyf_skillnad": None,
    }
    if sc_pack is not None:
        yt_win = {k: v[gyf_r0:gyf_r1, gyf_c0:gyf_c1] for k, v in st_efter.yt_overlagring.items()}
        gyf_ras_efter = _gyf_faktor_raster(
            st_efter.markslag[gyf_r0:gyf_r1, gyf_c0:gyf_c1],
            proj_geom.tomt_mask[gyf_r0:gyf_r1, gyf_c0:gyf_c1],
            gyf_profil,
            yt_overlagring=yt_win or None,
        )
        gyf_ras_diff = np.asarray(gyf_ras_efter - gyf_ras_fore, dtype=np.float32)
        d_lo, d_hi = varde_intervall([gyf_ras_diff])
        gyf_lager["gyf_efter"] = _bygg_gyf_lager(
            "scenario",
            f"gyf_{gyf_tag}_efter",
            gyf_ras_efter,
            st_efter.bygg_mask[gyf_r0:gyf_r1, gyf_c0:gyf_c1],
            0.0,
            1.0,
        )
        gyf_lager["gyf_skillnad"] = _bygg_gyf_lager(
            "skillnad",
            f"gyf_{gyf_tag}_skillnad",
            gyf_ras_diff,
            (proj_geom.bygg_mask | st_efter.bygg_mask)[gyf_r0:gyf_r1, gyf_c0:gyf_c1],
            0.0,
            max(0.1, abs(d_lo), abs(d_hi)),
        )

    svar = {
        "format": FORMAT_GYF_WEBB,
        "koordinatsystem": KOORDINATSYSTEM_EPSG,
        "omrade_id": omrade_id,
        "profil": gyf_profil.profil_id,
        "profil_namn": gyf_profil.namn,
        "kommun": gyf_profil.kommun,
        "riktmarke": float(gyf_profil.riktmarke),
        "scenario": scenario,
        "metodstatus": fore_res.metodstatus,
        "fore": fore_dict,
        "efter": efter_dict,
        "jamforelse": jamforelse_dict,
        "delfaktorer": aktiv_dict["delfaktorer"],
        "tillagg": aktiv_dict["tillagg"],
        "flaggad_area_m2": float(aktiv_dict["flaggad_area_m2"]),
        "flaggad_andel_pct": float(aktiv_dict["flaggad_andel_pct"]),
        "lager": gyf_lager,
        "varningar": varningar,
        "tillgangliga_profiler": [
            {
                "profil_id": p.profil_id,
                "namn": p.namn,
                "kommun": p.kommun,
                "riktmarke": float(p.riktmarke),
                "status": p.status,
            }
            for p in profiler.values()
        ],
    }
    if spara:
        from webb.analys_lagring import spara_gyf_resultat

        pm = projekt_mapp if projekt_mapp is not None else kartverktyg.projektmapp(omrade_id)
        if pm is not None:
            spara_gyf_resultat(
                pm,
                omrade_id=omrade_id,
                scenario=scenario,
                har_ritat=sc_pack is not None,
                fore_dok=fore_dict,
                efter_dok=efter_dict,
                jamforelse=jamforelse_dict,
            )
    return svar


# ------------------------------------------------------------------ Värmestress UTCI / T_mrt (U15)


def _fonster_for_mask(mask: NDArray[np.bool_]) -> tuple[int, int, int, int]:
    rader, kol = np.nonzero(mask)
    if rader.size == 0:
        raise FlodenWebbFel("Projektområdet saknar aktiva celler.", status_kod=400)
    return int(rader.min()), int(rader.max()) + 1, int(kol.min()), int(kol.max()) + 1


def _maskera_icke_andlig_dsm(
    dsm: NDArray[np.float32],
) -> tuple[NDArray[np.float64], NDArray[np.bool_]]:
    """Förbereder DSM för horisontberäkning utan höjdgissning: NaN får icke-skymmande golv
    enbart i strålkastningen (som `dagsljus.ruta`) och återställs sedan till NaN."""
    arr = np.asarray(dsm, dtype=np.float64)
    nan_mask = ~np.isfinite(arr)
    if bool(np.all(nan_mask)):
        raise FlodenWebbFel("Ytmodellen saknar ändliga höjdvärden.", status_kod=400)
    if not bool(np.any(nan_mask)):
        return arr, nan_mask
    under = float(np.nanmin(arr)) - 1000.0
    return np.where(nan_mask, under, arr), nan_mask


def _berakna_verklig_svf_och_skugga(
    dsm_m: NDArray[np.float32],
    geo: GeoTransformInfo,
    fonster: tuple[int, int, int, int],
    *,
    antal_riktningar: int,
    max_avstand_m: float,
    solhojd_grad: float,
    solazimut_grad: float,
    cache_nyckel_geo: str,
) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """Beräknar verklig SVF och skuggmask ur DSM via dagsljusmotorn (`dagsljus.horisont`)."""
    dsm_ren, nan_mask = _maskera_icke_andlig_dsm(dsm_m)
    try:
        falt = Hojdfalt(
            z_m=dsm_ren,
            cell_m=float(geo.pixelstorlek_x),
            x_min_m=float(geo.x_min),
            y_max_m=float(geo.y_max),
        )
    except HorisontFel as exc:
        raise FlodenWebbFel(
            f"Ogiltigt höjdfält för värmestressanalys: {exc}", status_kod=400
        ) from exc

    r0, r1, c0, c1 = fonster
    nan_win = nan_mask[r0:r1, c0:c1]
    svf_key = (cache_nyckel_geo, int(antal_riktningar), float(max_avstand_m))
    svf_cachad = _GLOBAL_SVF_CACHE.hamta(svf_key)
    if svf_cachad is not None:
        svf = svf_cachad.copy()
    else:
        summa = np.zeros((r1 - r0, c1 - c0), dtype=np.float64)
        antal_iter = 0
        try:
            for _, _, h, _ in horisont_ruta_iter(
                falt,
                antal_riktningar,
                max_avstand_m,
                fonster=fonster,
            ):
                h64 = np.asarray(h, dtype=np.float64)
                if h64.size and (h64.min() < -1e-12 or h64.max() > math.pi / 2 + 1e-12):
                    raise HorisontFel("Horisontvinklar måste ligga i [0, pi/2].")
                summa += np.sin(h64) ** 2
                antal_iter += 1
        except HorisontFel as exc:
            raise FlodenWebbFel(f"Horisontberäkning misslyckades: {exc}", status_kod=400) from exc
        if antal_iter == 0:
            raise FlodenWebbFel("Horisontberäkning saknar riktningar.", status_kod=400)
        svf = np.asarray(1.0 - summa / float(antal_iter), dtype=np.float64)
        if bool(np.any(nan_win)):
            svf = np.where(nan_win, np.nan, svf)
        _GLOBAL_SVF_CACHE.satt(svf_key, svf)

    if solhojd_grad <= 0.0:
        skuggmask = np.zeros((r1 - r0, c1 - c0), dtype=np.float64)
    else:
        sol_az_rad = math.radians(solazimut_grad % 360.0)
        sol_hojd_rad = math.radians(solhojd_grad)
        try:
            h_sol, _ = horisont_riktning_ruta(
                falt,
                sol_az_rad,
                max_avstand_m,
                fonster=fonster,
            )
        except HorisontFel as exc:
            raise FlodenWebbFel(f"Skuggberäkning misslyckades: {exc}", status_kod=400) from exc
        skuggmask = np.asarray(sol_hojd_rad > h_sol.astype(np.float64), dtype=np.float64)
    if bool(np.any(nan_win)):
        svf = np.where(nan_win, np.nan, svf)
        skuggmask = np.where(nan_win, np.nan, skuggmask)

    stor_mosaik = falt.z_m.size >= _WEBB_GC_TROSKEL_CELLER
    del dsm_ren, falt
    if stor_mosaik:
        gc.collect()
    return svf, skuggmask


def _sammanfatta_varmestress(
    res: VarmestressResultat,
    aktiv_mark_mask: NDArray[np.bool_],
) -> dict[str, Any]:
    d = varmestress_till_dict(res)
    stat = res.statistik
    antal_aktiva = int(np.count_nonzero(aktiv_mark_mask))
    utanfor_pct = (
        100.0 * float(stat.antal_utanfor_giltighetsomrade) / float(antal_aktiva)
        if antal_aktiva > 0
        else 0.0
    )
    stressklasser = [
        {
            "klass_id": int(k.klass_id),
            "namn_sv": k.namn_sv,
            "nedre_grans_c": k.nedre_grans_c,
            "ovre_grans_c": k.ovre_grans_c,
            "andel": float(stat.klassfordelning_andel[k.klass_id]),
            "andel_pct": 100.0 * float(stat.klassfordelning_andel[k.klass_id]),
        }
        for k in UTCI_STRESSKLASSER
    ]
    return {
        "utci_medel_c": stat.utci_medel_c,
        "utci_min_c": stat.utci_min_c,
        "utci_max_c": stat.utci_max_c,
        "utci_p90_c": stat.utci_p90_c,
        "tmrt_medel_c": stat.t_mrt_medel_c,
        "tmrt_min_c": stat.t_mrt_min_c,
        "tmrt_max_c": stat.t_mrt_max_c,
        "tmrt_p90_c": stat.t_mrt_p90_c,
        "antal_aktiva_markceller": antal_aktiva,
        "antal_giltiga_celler": int(stat.antal_giltiga_celler),
        "utanfor_giltighetsomrade_pct": float(utanfor_pct),
        "stressklasser": stressklasser,
        "statistik": d["statistik"],
        "kontrollsummor": d["kontrollsummor"],
        "varningar": list(res.varningar),
    }


_DYGNSPROFIL_TIMMAR_CEST: tuple[int, ...] = (9, 12, 15, 18)
_DYGN_INTEGRATION_TIMMAR_CEST: tuple[int, ...] = (8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19)
_DYGNSPROFIL_DATUM = "2026-07-21"
_SOMMARDAG_T_LUFT_C = 24.0
_SOMMARDAG_RH_PCT = 45.0
_SOMMARDAG_VIND_10M_M_S = 2.0
_SOMMARDAG_SOL_DIREKT_W_M2 = 650.0
_SOMMARDAG_SOL_DIFFUS_W_M2 = 130.0
_SOMMARDAG_ENKEL_T_LUFT_C = 25.0
_SOMMARDAG_ENKEL_RH_PCT = 50.0
_SOMMARDAG_ENKEL_VIND_10M_M_S = 2.5
_SOMMARDAG_ENKEL_SOL_DIREKT_W_M2 = 650.0
_SOMMARDAG_ENKEL_SOL_DIFFUS_W_M2 = 110.0
_SOMMARDAG_ENKEL_SOLHOJD_GRAD = 48.0
_VARMEBOLJA_DYGN_AMPLITUD_C = 8.0
_VARMEBOLJA_DYGN_TOPP_TIMME_CEST = 15.0
_MAX_INKREMENTELL_KUB_BYTES = 300_000_000


def _dygns_meteo_for_timme(
    timme_cest: int,
    solhojd_grad: float,
    *,
    t_max_c: float,
    rh_vid_max_pct: float,
    sol_dir_ref_w_m2: float,
    sol_diff_ref_w_m2: float,
    ref_solhojd_grad: float = STANDARD_SOLHOJD_GRAD,
) -> tuple[float, float, float, float]:
    """Deterministisk klarhimmels-dygnskurva (skiss) för `(Ta, RH, DNI, DHI)` per klockslag.

    - Lufttemperatur `Ta(h)`: sinusformad klarhimmelskurva med dygnstopp `t_max_c` kl. 15:00 CEST
      och amplitud `_VARMEBOLJA_DYGN_AMPLITUD_C` (8 °C; kl. 08 ≈ T_max − 5 °C, kl. 15 = T_max).
    - Relativ luftfuktighet `RH(h)`: konstant ångtryck (konstant specifik fuktighet under klar
      sommardag) via Hardy (1998) `mattat_angtryck_hpa`, begränsat till `[5, 95]` %.
    - Direkt/diffus klarhimmelssol: optisk luftmassa enligt Kasten & Young (1989) och
      transmittans `0.7^(AM^0.678)` (Meinel & Meinel 1976), normerad mot `ref_solhojd_grad`.
    """
    fas = 2.0 * math.pi * (float(timme_cest) - _VARMEBOLJA_DYGN_TOPP_TIMME_CEST) / 24.0
    ta_h = float(t_max_c) - 0.5 * _VARMEBOLJA_DYGN_AMPLITUD_C * (1.0 - math.cos(fas))
    es_ref = float(mattat_angtryck_hpa(float(t_max_c)))
    es_h = float(mattat_angtryck_hpa(ta_h))
    if math.isfinite(es_ref) and math.isfinite(es_h) and es_h > 0.0:
        ea_ref = es_ref * (float(rh_vid_max_pct) / 100.0)
        rh_h = min(95.0, max(5.0, 100.0 * ea_ref / es_h))
    else:
        rh_h = float(rh_vid_max_pct)

    if solhojd_grad <= 0.0:
        return ta_h, rh_h, 0.0, 0.0

    def _luftmassa_ky(hojd_deg: float) -> float:
        h_eff = max(0.5, float(hojd_deg))
        return float(
            1.0 / (math.sin(math.radians(h_eff)) + 0.50572 * ((h_eff + 6.07995) ** (-1.6364)))
        )

    am_h = _luftmassa_ky(solhojd_grad)
    am_ref = _luftmassa_ky(ref_solhojd_grad)
    trans_kvot = (0.7 ** (am_h**0.678)) / (0.7 ** (am_ref**0.678))
    dni_h = max(0.0, float(sol_dir_ref_w_m2) * trans_kvot)
    sin_kvot = max(0.0, math.sin(math.radians(solhojd_grad))) / max(
        1e-6, math.sin(math.radians(ref_solhojd_grad))
    )
    dhi_h = max(0.0, float(sol_diff_ref_w_m2) * (sin_kvot**0.4))
    return ta_h, rh_h, dni_h, dhi_h


def _geotiff_bytes_i_minnet(
    raster_f32: NDArray[np.float32],
    *,
    x_min: float,
    y_max: float,
    cell_m: float,
    epsg: int = 3011,
) -> bytes:
    """Kodar ett float32-raster till GeoTIFF i minnet utan att skriva till disk."""
    arr = np.asarray(raster_f32, dtype=np.float32)
    with MemoryFile() as mem:
        with mem.open(
            driver="GTiff",
            height=int(arr.shape[0]),
            width=int(arr.shape[1]),
            count=1,
            dtype="float32",
            crs=f"EPSG:{epsg}",
            transform=from_origin(float(x_min), float(y_max), float(cell_m), float(cell_m)),
            nodata=np.nan,
            compress="deflate",
            zlevel=1,
        ) as ds:
            ds.write(arr, 1)
        return bytes(mem.read())


def _atomisk_skriv_geotiff(
    mal: Path,
    raster_f64: NDArray[np.float64],
    *,
    utbredning: Utbredning,
    cell_m: float,
) -> Path:
    """Skriver GeoTIFF (float32, EPSG:3011) atomiskt via `skriv_geotiff`."""
    mal.parent.mkdir(parents=True, exist_ok=True)
    tmp = mal.with_name(f".{mal.stem}.tmp.{os.getpid()}.{threading.get_ident()}.tif")
    try:
        skriv_geotiff(
            tmp,
            np.asarray(raster_f64, dtype=np.float32),
            x_min=float(utbredning.x_min),
            y_max=float(utbredning.y_max),
            pixelstorlek=float(cell_m),
            epsg=3011,
        )
        os.replace(tmp, mal)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return mal


def _punktvis_nanmax(rastren: Sequence[NDArray[np.float64]]) -> NDArray[np.float64]:
    """Punktvis max över rasterstack utan RuntimeWarning på all-NaN-celler."""
    stack = np.stack([np.asarray(a, dtype=np.float64) for a in rastren], axis=0)
    giltig = np.any(np.isfinite(stack), axis=0)
    ut = np.full(stack.shape[1:], np.nan, dtype=np.float64)
    if bool(np.any(giltig)):
        ut[giltig] = np.nanmax(stack[:, giltig], axis=0)
    return ut


def _punktvis_nanmean(rastren: Sequence[NDArray[np.float64]]) -> NDArray[np.float64]:
    """Punktvis medelvärde över rasterstack utan RuntimeWarning på all-NaN-celler."""
    stack = np.stack([np.asarray(a, dtype=np.float64) for a in rastren], axis=0)
    giltig = np.any(np.isfinite(stack), axis=0)
    ut = np.full(stack.shape[1:], np.nan, dtype=np.float64)
    if bool(np.any(giltig)):
        ut[giltig] = np.nanmean(stack[:, giltig], axis=0)
    return ut


def _sammanfatta_raster_stat(raster_f64: NDArray[np.float64]) -> dict[str, float | None]:
    """Sammanfattar medel/min/max/p90 med skydd för all-NaN-raster."""
    arr = np.asarray(raster_f64, dtype=np.float64)
    giltig = arr[np.isfinite(arr)]
    if giltig.size == 0:
        return {"medel_c": None, "min_c": None, "max_c": None, "p90_c": None}
    return {
        "medel_c": float(np.mean(giltig)),
        "min_c": float(np.min(giltig)),
        "max_c": float(np.max(giltig)),
        "p90_c": float(np.percentile(giltig, 90.0)),
    }


def _stressklasser_fran_utci_raster(raster_f64: NDArray[np.float64]) -> list[dict[str, Any]]:
    """Beräknar exakt Bröde (2012) stressklassfördelning direkt ur ett UTCI-raster."""
    arr = np.asarray(raster_f64, dtype=np.float64)
    giltig = np.isfinite(arr)
    antal = int(np.count_nonzero(giltig))
    klass_arr = klassificera_utci(arr[giltig]) if antal > 0 else np.empty(0, dtype=np.int8)
    ut: list[dict[str, Any]] = []
    for k in UTCI_STRESSKLASSER:
        andel = float(np.count_nonzero(klass_arr == k.klass_id) / antal) if antal > 0 else 0.0
        ut.append(
            {
                "klass_id": int(k.klass_id),
                "namn_sv": k.namn_sv,
                "nedre_grans_c": k.nedre_grans_c,
                "ovre_grans_c": k.ovre_grans_c,
                "andel": andel,
                "andel_pct": 100.0 * andel,
            }
        )
    return ut


def _sammanfatta_timmar_stat(raster_f64: NDArray[np.float64]) -> dict[str, float | None]:
    """Sammanfattar medel/min/max/p90 för ett timantalraster (`h`)."""
    arr = np.asarray(raster_f64, dtype=np.float64)
    giltig = arr[np.isfinite(arr)]
    if giltig.size == 0:
        return {"medel_h": None, "min_h": None, "max_h": None, "p90_h": None}
    return {
        "medel_h": float(np.mean(giltig)),
        "min_h": float(np.min(giltig)),
        "max_h": float(np.max(giltig)),
        "p90_h": float(np.percentile(giltig, 90.0)),
    }


def _utci_skala_for_kontrast(
    roll: str,
    rastren: Sequence[NDArray[np.float32]],
    kontrast: str,
) -> tuple[float, float]:
    """Returnerar (lo, hi) enligt valt kontrastläge ('p2_p98' eller 'fast')."""
    if roll == "utci_timmar_stress":
        return 0.0, float(len(_DYGN_INTEGRATION_TIMMAR_CEST))
    if kontrast == "fast":
        if roll == "utci_c":
            return 9.0, 46.0
        if roll == "t_mrt_c":
            return 10.0, 70.0
    return percentil_intervall(rastren, 2.0, 98.0)


@dataclass(frozen=True)
class _HorisontRutaInfo:
    ruta_mapp: Path
    npz_fil: Path
    hojd: int
    bredd: int
    x_min: float
    y_max: float
    cell_m: float


def _tolka_horisont_form_2d(val: Any) -> tuple[int, int] | None:
    """Tolkar `[K, H, W]` till `(H, W)` (ignorerar axelnamnslistor som `['riktning', ...]`)."""
    if (
        isinstance(val, list | tuple)
        and len(val) == 3
        and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in val)
    ):
        return int(val[1]), int(val[2])
    return None


def _las_json_horisont_meta(fil: Path) -> Mapping[str, Any]:
    """Läser ett JSON-objekt med horisontmetadata eller höjer `FlodenWebbFel(400)`."""
    try:
        ra = json.loads(fil.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise FlodenWebbFel(
            f"Korrupt horisontmetadata i '{fil.name}': {exc}",
            status_kod=400,
        ) from exc
    if not isinstance(ra, Mapping):
        raise FlodenWebbFel(
            f"Korrupt horisontmetadata i '{fil.name}': ej JSON-objekt.",
            status_kod=400,
        )
    return ra


def _las_horisont_rutor_for_fonster(
    rutor: tuple[Path, ...],
    utbredning: Utbredning,
    *,
    horisont_dir: Path | None = None,
) -> list[_HorisontRutaInfo] | None:
    """Returnerar metadata för alla rutor som överlappar fönstret om alla har `horisont.npz`.

    Returnerar `None` om någon överlappande ruta saknar `horisont.npz`.
    Höjer explicit `FlodenWebbFel(400)` om `horisont_meta.json` eller `horisont.json` är korrupt.
    """
    if not rutor:
        return None
    kandidater: list[_HorisontRutaInfo] = []
    for ruta_mapp in rutor:
        eff_hor_dir = horisont_dir
        if eff_hor_dir is None:
            try:
                rm = ruta_mapp.resolve()
            except OSError:
                rm = ruta_mapp
            if rm.parent.name == "k1":
                syskon_hor = rm.parent.parent / "horisont"
                if syskon_hor.is_dir():
                    eff_hor_dir = syskon_hor

        meta_kandidater = [ruta_mapp / HORISONT_META_FIL]
        json_kandidater = [ruta_mapp / "horisont.json"]
        if eff_hor_dir is not None:
            meta_kandidater.append(eff_hor_dir / ruta_mapp.name / HORISONT_META_FIL)
            meta_kandidater.append(eff_hor_dir / HORISONT_META_FIL)
            json_kandidater.append(eff_hor_dir / ruta_mapp.name / "horisont.json")

        meta: Mapping[str, Any] | None = None
        for meta_fil in meta_kandidater:
            if meta_fil.is_file():
                meta = _las_json_horisont_meta(meta_fil)
                break

        rut_json: Mapping[str, Any] | None = None
        for json_fil in json_kandidater:
            if json_fil.is_file():
                rut_json = _las_json_horisont_meta(json_fil)
                break

        meta_ruta: Mapping[str, Any] | None = None
        if meta is not None and isinstance(meta.get("rutor"), Mapping):
            cand_mr = meta["rutor"].get(ruta_mapp.name)
            if isinstance(cand_mr, Mapping):
                meta_ruta = cand_mr

        h_terr: int | None = None
        w_terr: int | None = None
        x_min_terr: float | None = None
        y_max_terr: float | None = None
        cell_terr: float | None = None
        for tif_namn in ("terrang.tif", "markmodell.tif"):
            tf = ruta_mapp / tif_namn
            if tf.is_file():
                with rasterio.open(tf) as ds:
                    h_terr = int(ds.height)
                    w_terr = int(ds.width)
                    x_min_terr = float(ds.transform.c)
                    y_max_terr = float(ds.transform.f)
                    cell_terr = float(ds.transform.a)
                break

        h_t: int | None = None
        w_t: int | None = None
        x_min_t: float | None = None
        y_max_t: float | None = None
        cell_t: float | None = None

        # Föredra horisontens eget rutnät från horisont.json / horisont_meta.json före terrang.tif
        for kalla_meta in (rut_json, meta_ruta):
            if kalla_meta is None:
                continue
            if h_t is None or w_t is None:
                form_2d = _tolka_horisont_form_2d(
                    kalla_meta.get("form_dimensioner")
                ) or _tolka_horisont_form_2d(kalla_meta.get("form"))
                if form_2d is not None:
                    h_t, w_t = form_2d
            if cell_t is None and kalla_meta.get("cellstorlek_m") is not None:
                cell_t = float(kalla_meta["cellstorlek_m"])
            if x_min_t is None and kalla_meta.get("x_min_m") is not None:
                x_min_t = float(kalla_meta["x_min_m"])
            if y_max_t is None and kalla_meta.get("y_max_m") is not None:
                y_max_t = float(kalla_meta["y_max_m"])

        if meta is not None:
            if h_t is None and meta.get("rader") is not None:
                h_t = int(meta["rader"])
            if w_t is None and meta.get("kolumner") is not None:
                w_t = int(meta["kolumner"])
            if cell_t is None and meta.get("cellstorlek_m") is not None:
                cell_t = float(meta["cellstorlek_m"])
            if x_min_t is None and meta.get("x_min_m") is not None:
                x_min_t = float(meta["x_min_m"])
            if y_max_t is None and meta.get("y_max_m") is not None:
                y_max_t = float(meta["y_max_m"])

        if h_t is None:
            h_t = h_terr
        if w_t is None:
            w_t = w_terr
        if cell_t is None:
            cell_t = cell_terr
        if x_min_t is None:
            x_min_t = x_min_terr
        if y_max_t is None:
            y_max_t = y_max_terr

        if h_t is None or w_t is None or x_min_t is None or y_max_t is None or cell_t is None:
            return None
        if cell_t <= 0.0 or h_t <= 0 or w_t <= 0:
            raise FlodenWebbFel(
                f"Ogiltig horisontgeometri i '{ruta_mapp.name}'.",
                status_kod=400,
            )
        x_max_t = x_min_t + w_t * cell_t
        y_min_t = y_max_t - h_t * cell_t
        overlappar = (
            x_max_t > utbredning.x_min
            and x_min_t < utbredning.x_max
            and y_max_t > utbredning.y_min
            and y_min_t < utbredning.y_max
        )
        if not overlappar:
            continue
        bas_hor_rot = eff_hor_dir if eff_hor_dir is not None else ruta_mapp
        rel_npz: Path | None = None
        if meta_ruta is not None and isinstance(meta_ruta.get("fil"), str):
            try:
                hor_rot_res = bas_hor_rot.resolve()
            except OSError:
                hor_rot_res = bas_hor_rot
            rel_npz = (bas_hor_rot / str(meta_ruta["fil"])).resolve()
            if not rel_npz.is_relative_to(hor_rot_res):
                raise FlodenWebbFel(
                    f"Ogiltig sökväg i horisontmetadata för '{ruta_mapp.name}'.",
                    status_kod=400,
                )

        npz_fil = ruta_mapp / HORISONT_PROFIL_FIL
        if not npz_fil.is_file() and eff_hor_dir is not None:
            if rel_npz is not None and rel_npz.is_file():
                npz_fil = rel_npz
            if not npz_fil.is_file():
                alt_npz = eff_hor_dir / ruta_mapp.name / HORISONT_PROFIL_FIL
                if alt_npz.is_file():
                    npz_fil = alt_npz
        if not npz_fil.is_file():
            return None
        kandidater.append(
            _HorisontRutaInfo(
                ruta_mapp=ruta_mapp,
                npz_fil=npz_fil,
                hojd=h_t,
                bredd=w_t,
                x_min=x_min_t,
                y_max=y_max_t,
                cell_m=cell_t,
            )
        )
    return kandidater if kandidater else None


def _skugga_fran_horisont_skiva(
    h_cube: NDArray[np.float64] | NDArray[np.float32],
    k_hor: int,
    solhojd_grad: float,
    solazimut_grad: float,
) -> NDArray[np.float64]:
    """Interpolerar horisontvinkel för solazimut cirkulärt mellan riktningsskivor."""
    if solhojd_grad <= 0.0:
        return np.zeros(h_cube.shape[1:], dtype=np.float64)
    pos = ((solazimut_grad % 360.0) / 360.0) * float(k_hor)
    i0 = int(math.floor(pos)) % k_hor
    i1 = (i0 + 1) % k_hor
    w = pos - math.floor(pos)
    h0 = np.asarray(h_cube[i0], dtype=np.float64)
    h1 = np.asarray(h_cube[i1], dtype=np.float64)
    h_sol = (1.0 - w) * h0 + w * h1
    sol_rad = math.radians(solhojd_grad)
    return np.where(sol_rad > h_sol, 1.0, 0.0)


def _las_svf_och_skuggor_fran_horisont(
    rutor_info: list[_HorisontRutaInfo],
    geo_eff: GeoTransformInfo,
    fonster_eff: tuple[int, int, int, int],
    *,
    sol_steg: Sequence[tuple[str, float, float]],
    begart_k: int | None,
    behov_kub: bool = False,
) -> (
    tuple[
        int,
        NDArray[np.float64],
        dict[str, NDArray[np.float64]],
        NDArray[np.float32] | None,
    ]
    | None
):
    """Strömmar förberäknad `horisont.npz` ruta för ruta till SVF + solskuggor.

    Om `begart_k` uttryckligen begärts av anroparen och skiljer sig från filens `K`,
    returneras `None` (efter validering) för CPU-fallback med begärt `K`.
    Höjer alltid `FlodenWebbFel(400)` om `.npz` är korrupt eller geometriskt ogiltig.
    """
    er0, er1, ec0, ec1 = fonster_eff
    h_win, w_win = er1 - er0, ec1 - ec0
    cell_eff_m = float(geo_eff.pixelstorlek_x)
    y_win = geo_eff.y_max - (np.arange(er0, er1, dtype=np.float64) + 0.5) * cell_eff_m
    x_win = geo_eff.x_min + (np.arange(ec0, ec1, dtype=np.float64) + 0.5) * cell_eff_m

    svf_ut = np.full((h_win, w_win), np.nan, dtype=np.float64)
    skugg_ut: dict[str, NDArray[np.float64]] = {
        nyckel: np.full((h_win, w_win), np.nan, dtype=np.float64) for nyckel, _, _ in sol_steg
    }
    k_hor: int | None = None
    h_kub_f32: NDArray[np.float32] | None = None
    samla_kub = False

    for info in rutor_info:
        try:
            h_rad, _ = las_horisont_profil(info.npz_fil)
        except HorisontFel as exc:
            raise FlodenWebbFel(
                f"Korrupt horisontprofil '{info.ruta_mapp.name}/{HORISONT_PROFIL_FIL}': {exc}",
                status_kod=400,
            ) from exc
        form_ruta = h_rad.shape[1:]
        if form_ruta != (info.hojd, info.bredd):
            del h_rad
            raise FlodenWebbFel(
                f"Horisontprofil i '{info.ruta_mapp.name}' har form {form_ruta} "
                f"men rutan är {info.hojd}×{info.bredd}.",
                status_kod=400,
            )
        k_ruta = int(h_rad.shape[0])
        if k_ruta < 4:
            del h_rad
            raise FlodenWebbFel(
                f"Horisontprofil i '{info.ruta_mapp.name}' har för få riktningar ({k_ruta}).",
                status_kod=400,
            )
        if k_hor is None:
            k_hor = k_ruta
            kub_bytes = k_hor * h_win * w_win * 4
            if (
                behov_kub
                and begart_k in (None, k_hor)
                and kub_bytes <= _MAX_INKREMENTELL_KUB_BYTES
                and abs(info.cell_m - cell_eff_m) <= 1e-6
            ):
                samla_kub = True
        elif k_ruta != k_hor:
            del h_rad
            raise FlodenWebbFel(
                f"Olika antal azimutriktningar mellan rutor ({k_hor} vs {k_ruta}).",
                status_kod=400,
            )
        if samla_kub and abs(info.cell_m - cell_eff_m) > 1e-6:
            samla_kub = False
            h_kub_f32 = None

        if begart_k is not None and begart_k != k_hor:
            del h_rad
            return None

        tr = np.floor((info.y_max - y_win) / info.cell_m).astype(np.int64)
        tc = np.floor((x_win - info.x_min) / info.cell_m).astype(np.int64)
        ok_r = (tr >= 0) & (tr < info.hojd)
        ok_c = (tc >= 0) & (tc < info.bredd)
        if bool(np.any(ok_r)) and bool(np.any(ok_c)):
            r_win_idx = np.flatnonzero(ok_r)
            c_win_idx = np.flatnonzero(ok_c)
            tr_ok = tr[r_win_idx]
            tc_ok = tc[c_win_idx]
            ateranvand_hel_ruta = (
                samla_kub
                and h_kub_f32 is None
                and len(rutor_info) == 1
                and h_rad.shape == (k_hor, h_win, w_win)
                and h_rad.flags.writeable
                and int(r_win_idx.size) == h_win
                and int(c_win_idx.size) == w_win
                and bool(np.array_equal(tr_ok, np.arange(h_win)))
                and bool(np.array_equal(tc_ok, np.arange(w_win)))
                and bool(np.array_equal(r_win_idx, np.arange(h_win)))
                and bool(np.array_equal(c_win_idx, np.arange(w_win)))
            )
            if samla_kub and h_kub_f32 is None and not ateranvand_hel_ruta:
                h_kub_f32 = np.zeros((k_hor, h_win, w_win), dtype=np.float32)

            rad_remsa = 64
            for r_start in range(0, int(r_win_idx.size), rad_remsa):
                r_end = min(int(r_win_idx.size), r_start + rad_remsa)
                rr_win = r_win_idx[r_start:r_end]
                tr_sub = tr_ok[r_start:r_end]
                h_slice = h_rad[:, tr_sub[:, None], tc_ok[None, :]]
                if samla_kub and h_kub_f32 is not None and not ateranvand_hel_ruta:
                    h_kub_f32[:, rr_win[:, None], c_win_idx[None, :]] = np.asarray(
                        h_slice, dtype=np.float32
                    )
                h_f64 = np.array(h_slice, dtype=np.float64, copy=True)
                del h_slice
                if h_f64.size and (
                    float(h_f64.min()) < -1e-6 or float(h_f64.max()) > math.pi / 2.0 + 1e-4
                ):
                    del h_f64, h_rad
                    raise FlodenWebbFel(
                        f"Horisontvinklar utanför [0, pi/2] i '{info.ruta_mapp.name}'.",
                        status_kod=400,
                    )
                rr_cc = np.ix_(rr_win, c_win_idx)
                for nyckel, solhojd_g, solaz_g in sol_steg:
                    skugg_ut[nyckel][rr_cc] = _skugga_fran_horisont_skiva(
                        h_f64, k_hor, solhojd_g, solaz_g
                    )
                np.sin(h_f64, out=h_f64)
                np.square(h_f64, out=h_f64)
                svf_ut[rr_cc] = 1.0 - np.mean(h_f64, axis=0)
                del h_f64
            if ateranvand_hel_ruta:
                h_kub_f32 = h_rad
            del h_rad
        else:
            del h_rad

    if k_hor is None or bool(np.any(~np.isfinite(svf_ut))):
        return None
    return k_hor, svf_ut, skugg_ut, h_kub_f32


def _uppdatera_horisont_inkrementellt_pa_plats(
    h_kub: NDArray[np.float32],
    falt_fore: Hojdfalt,
    falt_efter: Hojdfalt,
    max_avstand_m: float,
    *,
    fonster: tuple[int, int, int, int],
) -> NDArray[np.float32]:
    """Uppdaterar `(K, H, W)`-horisontkuben på plats för lokal DSM-ändring.

    Ger bitidentiskt resultat med `dagsljus.horisont.uppdatera_horisont_inkrementellt`
    utan att allokera en andra full `(K, H, W)`-kopia i minnet.
    """
    ny, nx = falt_efter.z_m.shape
    r_a, r_b, c_a, c_b = fonster
    antal_k = int(h_kub.shape[0])
    if falt_fore.z_m.shape != (ny, nx) or falt_fore.cell_m != falt_efter.cell_m:
        raise HorisontFel("falt_fore och falt_efter måste ha samma rutnät.")
    if h_kub.shape != (antal_k, r_b - r_a, c_b - c_a):
        raise HorisontFel(
            f"h_kub har form {h_kub.shape}, väntade {(antal_k, r_b - r_a, c_b - c_a)}."
        )
    andrad = falt_efter.z_m != falt_fore.z_m
    if not bool(np.any(andrad)):
        return h_kub

    ri, ci = np.nonzero(andrad)
    ar0, ar1 = int(ri.min()), int(ri.max()) + 1
    ac0, ac1 = int(ci.min()), int(ci.max()) + 1
    rmax_c = max_avstand_m / falt_efter.cell_m

    for k, phi in enumerate(riktningar_rad(antal_k)):
        dj, di, _ = stralsekvens(float(phi), rmax_c)
        if dj.size > 0:
            min_di = min(0, int(di.min()))
            max_di = max(0, int(di.max()))
            min_dj = min(0, int(dj.min()))
            max_dj = max(0, int(dj.max()))
        else:
            min_di = max_di = min_dj = max_dj = 0
        sr0 = max(r_a, ar0 - max_di)
        sr1 = min(r_b, ar1 - min_di)
        sc0 = max(c_a, ac0 - max_dj)
        sc1 = min(c_b, ac1 - min_dj)
        if sr0 >= sr1 or sc0 >= sc1:
            continue
        h_del, _ = horisont_riktning_ruta(
            falt_efter, float(phi), max_avstand_m, fonster=(sr0, sr1, sc0, sc1)
        )
        h_kub[k, sr0 - r_a : sr1 - r_a, sc0 - c_a : sc1 - c_a] = h_del
    return h_kub


def _rendera_varmestress_lager(
    *,
    omrade_id: str,
    roll: str,
    typ: str,
    lager_id: str,
    raster_f64: NDArray[np.float64],
    tak_mask_win: NDArray[np.bool_],
    utbredning: Utbredning,
    cell_m: float,
    lo: float,
    hi: float,
    kontrast: str = "p2_p98",
    lager_cache: VarmestressLagerCache | None,
    geotiff_sokvag: Path | None = None,
    etikett_override: str | None = None,
) -> dict[str, Any]:
    skillnad = typ == "skillnad"
    farg = farg_for_roll(roll, skillnad=skillnad, lo=lo, hi=hi)
    etikett_bas, enhet = etikett_och_enhet(roll)
    etikett = etikett_override if etikett_override else etikett_bas
    raster_f32 = np.asarray(raster_f64, dtype=np.float32)
    har_tak = bool(np.any(tak_mask_win))
    troskel = 0.05 if skillnad else 0.0
    try:
        bild = rita_bild(
            raster_f32,
            farg,
            lo=lo,
            hi=hi,
            troskel=troskel,
            dold=tak_mask_win if har_tak else None,
        )
    except LagerFel as exc:
        raise FlodenWebbFel(f"Kunde inte rendera {roll}-lager: {exc}", status_kod=500) from exc

    if lager_cache is not None:
        lager_cache.satt(omrade_id, lager_id, bild.png, utbredning)
        if not skillnad:
            lager_cache.satt_geotiff_raster(
                omrade_id,
                lager_id,
                raster_f32,
                utbredning,
                cell_m,
            )

    kodat_proj = urllib.parse.quote(omrade_id, safe="")
    kodat_id = urllib.parse.quote(lager_id, safe="")
    ut = {
        "id": lager_id,
        "roll": roll,
        "typ": typ,
        "etikett": etikett,
        "enhet": enhet,
        "farg": farg,
        "kontrast": kontrast,
        "skala_lage": kontrast,
        "skala": {"min": float(-hi if skillnad else lo), "max": float(hi)},
        "teckenforklaring": teckenforklaring(farg, lo, hi, troskel=troskel),
        "utbredning": utbredning.som_dict(),
        "pixelstorlek_m": float(cell_m),
        "bredd_px": int(bild.bredd_px),
        "hojd_px": int(bild.hojd_px),
        "tak_maskat": har_tak,
        "png": f"/api/kartverktyg/{kodat_proj}/varmestress/{kodat_id}.png",
        "geotiff": str(geotiff_sokvag) if geotiff_sokvag is not None else None,
        "geotiff_url": (
            None if skillnad else f"/api/kartverktyg/{kodat_proj}/varmestress/{kodat_id}.tif"
        ),
    }
    return ut


def kor_varmestress_analys(
    kartverktyg: KartverktygTjanst,
    projekt_tjanst: ProjektTjanst,
    payload: Mapping[str, Any],
    *,
    lager_cache: VarmestressLagerCache | None = None,
    spara: bool = False,
    projekt_mapp: Path | None = None,
) -> dict[str, Any]:
    """Deterministisk UTCI/T_mrt-analys ur K1 v2-geometri för `GET/POST /api/analys/varmestress`."""
    omrade_id = payload.get("omrade_id")
    if not isinstance(omrade_id, str) or not omrade_id.strip():
        raise FlodenWebbFel("Obligatoriskt fält 'omrade_id' saknas eller är tomt.", status_kod=400)
    omrade_id = omrade_id.strip()

    forval_ra = payload.get("forval")
    forval_id: str | None = None
    if forval_ra is not None and forval_ra != "":
        if not isinstance(forval_ra, str) or not forval_ra.strip():
            raise FlodenWebbFel("Fältet 'forval' måste vara en textsträng.", status_kod=400)
        forval_id = forval_ra.strip()

    # Läs valfritt SMHI-väderlager (`lager.vader_luft`) om projektet hör till en geografi.
    pm_laddad = projekt_mapp if projekt_mapp is not None else kartverktyg.projektmapp(omrade_id)
    vader_info: dict[str, Any] | None = None
    if pm_laddad is not None:
        with contextlib.suppress(FlodenWebbFel):
            vader_info = hamta_projekt_vader_luft(pm_laddad, geo_rot=kartverktyg.geomapp)

    platsens_vader_ut: dict[str, Any] | None = None
    if vader_info is not None and vader_info.get("har_vader_luft"):
        st = vader_info.get("station") or {}
        platsens_vader_ut = {
            "station_id": st.get("id"),
            "station_namn": st.get("namn"),
            "station_avstand_km": st.get("avstand_km"),
            "ar": st.get("ar"),
            "kalla": vader_info.get("kalla"),
            "kalla_text": vader_info.get("kalla_text"),
            "lager_sha256": vader_info.get("lager_sha256"),
            "forval": vader_info.get("utci_forval") or {},
        }

    # Standardparametrar, eventuellt förifyllda från platsens SMHI-värmebölja (p95 / p99).
    std_t_luft = STANDARD_T_LUFT_C
    std_rh = STANDARD_RH_PCT
    std_vind = STANDARD_VIND_10M_M_S
    std_sol_dir = STANDARD_SOL_DIREKT_W_M2
    std_sol_diff = STANDARD_SOL_DIFFUS_W_M2
    std_solhojd = STANDARD_SOLHOJD_GRAD
    std_solaz = STANDARD_SOLAZIMUT_GRAD
    forval_varningar: list[str] = []

    if forval_id in ("platsens_smhi_p95", "platsens_smhi_p99"):
        smhi_forval = (
            platsens_vader_ut["forval"].get(forval_id) if platsens_vader_ut is not None else None
        )
        if not isinstance(smhi_forval, Mapping):
            raise FlodenWebbFel(
                f"Projektet '{omrade_id}' saknar SMHI-väderlagret (lager.vader_luft) för "
                f"förvalet '{forval_id}'.",
                status_kod=400,
            )
        std_t_luft = float(smhi_forval["t_luft_c"])
        if smhi_forval.get("relativ_fuktighet_pct") is not None:
            std_rh = float(smhi_forval["relativ_fuktighet_pct"])
        elif payload.get("relativ_fuktighet_pct") in (None, ""):
            forval_varningar.append(
                f"SMHI-förvalet {forval_id} saknade samtida relativ luftfuktighet; "
                f"standardvärdet {STANDARD_RH_PCT:g} % användes."
            )
        if smhi_forval.get("vind_10m_m_s") is not None:
            std_vind = float(smhi_forval["vind_10m_m_s"])
        elif payload.get("vind_10m_m_s") in (None, ""):
            forval_varningar.append(
                f"SMHI-förvalet {forval_id} saknade samtida 10 m-vind; "
                f"standardvärdet {STANDARD_VIND_10M_M_S:g} m/s användes."
            )
        if smhi_forval.get("sol_direkt_w_m2") is not None:
            std_sol_dir = float(smhi_forval["sol_direkt_w_m2"])
        if smhi_forval.get("sol_diffus_w_m2") is not None:
            std_sol_diff = float(smhi_forval["sol_diffus_w_m2"])
        if smhi_forval.get("solhojd_grad") is not None:
            std_solhojd = float(smhi_forval["solhojd_grad"])
        if smhi_forval.get("solazimut_grad") is not None:
            std_solaz = float(smhi_forval["solazimut_grad"])
    elif forval_id == "sommardag_dygnsprofil":
        std_t_luft = _SOMMARDAG_T_LUFT_C
        std_rh = _SOMMARDAG_RH_PCT
        std_vind = _SOMMARDAG_VIND_10M_M_S
        std_sol_dir = _SOMMARDAG_SOL_DIREKT_W_M2
        std_sol_diff = _SOMMARDAG_SOL_DIFFUS_W_M2
    elif forval_id == "varmebolja_dygnsprofil":
        std_t_luft = STANDARD_T_LUFT_C
        std_rh = STANDARD_RH_PCT
        std_vind = STANDARD_VIND_10M_M_S
        std_sol_dir = STANDARD_SOL_DIREKT_W_M2
        std_sol_diff = STANDARD_SOL_DIFFUS_W_M2
    elif forval_id == "sommardag":
        std_t_luft = _SOMMARDAG_ENKEL_T_LUFT_C
        std_rh = _SOMMARDAG_ENKEL_RH_PCT
        std_vind = _SOMMARDAG_ENKEL_VIND_10M_M_S
        std_sol_dir = _SOMMARDAG_ENKEL_SOL_DIREKT_W_M2
        std_sol_diff = _SOMMARDAG_ENKEL_SOL_DIFFUS_W_M2
        std_solhojd = _SOMMARDAG_ENKEL_SOLHOJD_GRAD
    elif forval_id is not None and forval_id not in ("varmebolja", "anpassa"):
        raise FlodenWebbFel(
            f"Okänt UTCI-förval '{forval_id}'. Giltiga förval: varmebolja_dygnsprofil, "
            "sommardag_dygnsprofil, varmebolja, sommardag, platsens_smhi_p95, "
            "platsens_smhi_p99, anpassa.",
            status_kod=400,
        )

    kontrast_ra = payload.get("kontrast")
    kontrast = "p2_p98"
    if kontrast_ra is not None and kontrast_ra != "":
        if not isinstance(kontrast_ra, str) or kontrast_ra.strip() not in ("p2_p98", "fast"):
            raise FlodenWebbFel(
                f"Ogiltigt kontrastläge {kontrast_ra!r}. Giltiga val: 'p2_p98', 'fast'.",
                status_kod=400,
            )
        kontrast = kontrast_ra.strip()

    t_luft_c = _tolka_andligt_tal(payload, "t_luft_c", std_t_luft, min_v=-273.15, strikt_min=True)
    relativ_fuktighet_pct = _tolka_andligt_tal(
        payload, "relativ_fuktighet_pct", std_rh, min_v=0.0, max_v=100.0
    )
    vind_10m_m_s = _tolka_andligt_tal(payload, "vind_10m_m_s", std_vind, min_v=0.0)
    sol_direkt_w_m2 = _tolka_andligt_tal(payload, "sol_direkt_w_m2", std_sol_dir, min_v=0.0)
    sol_diffus_w_m2 = _tolka_andligt_tal(payload, "sol_diffus_w_m2", std_sol_diff, min_v=0.0)
    solhojd_grad = _tolka_andligt_tal(payload, "solhojd_grad", std_solhojd, min_v=-90.0, max_v=90.0)
    solazimut_grad = _tolka_andligt_tal(
        payload, "solazimut_grad", std_solaz, min_v=0.0, max_v=360.0
    )
    begart_k: int | None = None
    if payload.get("antal_riktningar") not in (None, ""):
        begart_k = _tolka_heltal(
            payload, "antal_riktningar", STANDARD_ANTAL_RIKTNINGAR, min_v=8, max_v=180
        )
    antal_riktningar = begart_k if begart_k is not None else STANDARD_ANTAL_RIKTNINGAR

    scenario_raw = payload.get("scenario")
    scenario: str | None = None
    if scenario_raw is not None and scenario_raw != "":
        if not isinstance(scenario_raw, str) or not scenario_raw.strip():
            raise FlodenWebbFel(
                "Fältet 'scenario' ska vara ett sparat scenarios id (text).", status_kod=400
            )
        scenario = scenario_raw.strip()

    inline_ritlager = payload.get("ritlager")
    if inline_ritlager is not None and not isinstance(inline_ritlager, Mapping):
        raise FlodenWebbFel("Fältet 'ritlager' måste vara ett K50-JSON-objekt.", status_kod=400)
    inline_andringar = payload.get("andringar")
    if inline_andringar is not None and not isinstance(inline_andringar, list):
        raise FlodenWebbFel(
            "Fältet 'andringar' måste vara en lista av K9-ändringar.", status_kod=400
        )

    proj_geom = _ladda_projekt_geometri(
        kartverktyg,
        projekt_tjanst,
        omrade_id,
        krav_v2_terrang=True,
        max_celler=max_varmestress_projekt_celler(),
        max_celler_kontext="värmestressanalys",
        max_celler_env=FLODEN_MAX_VARMESTRESS_CELLER_ENV,
    )
    geo = proj_geom.geo
    r0, r1, c0, c1 = _fonster_for_mask(proj_geom.tomt_mask)
    varningar: list[str] = []

    # Nedsampla bara om projektfönstret överstiger cellgränsen (flaggas alltid i varningar).
    win_h, win_b = r1 - r0, c1 - c0
    steg = 1
    if win_h * win_b > MAX_VARMESTRESS_CELLER:
        steg = max(2, math.ceil(math.sqrt((win_h * win_b) / MAX_VARMESTRESS_CELLER)))
        varningar.append(
            f"Projektfönstret ({win_h}×{win_b} celler) nedsamplades med faktor {steg} "
            f"(effektiv cellstorlek {geo.pixelstorlek_x * steg:g} m) för värmestressberäkningen."
        )

    def _forbered_dsm(
        terrang_m: NDArray[np.float32],
        byggnader: tuple[ByggnadsPost, ...],
        bygg_mask: NDArray[np.bool_],
        veg_m: NDArray[np.float32],
        markslag_arr: NDArray[np.floating[Any]] | NDArray[np.integer[Any]],
    ) -> tuple[
        NDArray[np.float32],
        GeoTransformInfo,
        tuple[int, int, int, int],
        NDArray[np.bool_],
        NDArray[np.bool_],
        NDArray[np.bool_],
        NDArray[np.bool_],
    ]:
        terr_nan = ~np.isfinite(terrang_m)
        if bool(np.all(terr_nan)):
            raise FlodenWebbFel("Terrängmodellen saknar ändliga höjdvärden.", status_kod=400)
        under = (
            np.float32(float(np.nanmin(terrang_m)) - 1000.0)
            if bool(np.any(terr_nan))
            else np.float32(0.0)
        )
        terr_saker = np.where(terr_nan, under, terrang_m)
        dsm_full, dsm_bygg = _brann_byggnader_mask(terr_saker, geo, byggnader)
        # Bevara strikt NaN på icke-byggnadsmark som saknar höjddata (ersätt aldrig NaN med 0.0 m!).
        if bool(np.any(terr_nan)):
            dsm_full = np.where(terr_nan & (~dsm_bygg) & (~bygg_mask), np.float32(np.nan), dsm_full)
        if steg == 1:
            tomt_w = proj_geom.tomt_mask[r0:r1, c0:c1]
            bygg_w = bygg_mask[r0:r1, c0:c1]
            veg_w = veg_m[r0:r1, c0:c1]
            vatten_w = markslag_arr[r0:r1, c0:c1] == VATTEN
            return (
                dsm_full,
                geo,
                (r0, r1, c0, c1),
                tomt_w,
                bygg_w,
                (veg_w >= TRAD_HOJD_GRANS_M),
                vatten_w,
            )

        dsm_s = dsm_full[::steg, ::steg]
        geo_s = GeoTransformInfo(
            bredd=int(dsm_s.shape[1]),
            hojd=int(dsm_s.shape[0]),
            x_min=float(geo.x_min),
            y_max=float(geo.y_max),
            pixelstorlek_x=float(geo.pixelstorlek_x * steg),
            pixelstorlek_y=float(geo.pixelstorlek_y * steg),
            epsg=geo.epsg,
            dtype=geo.dtype,
        )
        sr0, sr1 = r0 // steg, min(int(dsm_s.shape[0]), math.ceil(r1 / steg))
        sc0, sc1 = c0 // steg, min(int(dsm_s.shape[1]), math.ceil(c1 / steg))
        tomt_w = proj_geom.tomt_mask[::steg, ::steg][sr0:sr1, sc0:sc1]
        bygg_w = bygg_mask[::steg, ::steg][sr0:sr1, sc0:sc1]
        veg_w = veg_m[::steg, ::steg][sr0:sr1, sc0:sc1]
        vatten_w = markslag_arr[::steg, ::steg][sr0:sr1, sc0:sc1] == VATTEN
        return (
            dsm_s,
            geo_s,
            (sr0, sr1, sc0, sc1),
            tomt_w,
            bygg_w,
            (veg_w >= TRAD_HOJD_GRANS_M),
            vatten_w,
        )

    (
        dsm_fore,
        geo_eff,
        fonster_eff,
        tomt_win,
        bygg_fore_win,
        trad_raw_fore,
        vatten_fore_win,
    ) = _forbered_dsm(
        proj_geom.terrang_m,
        proj_geom.byggnader,
        proj_geom.bygg_mask,
        proj_geom.vegetation_m,
        proj_geom.markslag,
    )
    er0, er1, ec0, ec1 = fonster_eff
    cell_eff_m = float(geo_eff.pixelstorlek_x)
    utbredning = Utbredning(
        x_min=float(geo_eff.x_min + ec0 * cell_eff_m),
        y_min=float(geo_eff.y_max - er1 * cell_eff_m),
        x_max=float(geo_eff.x_min + ec1 * cell_eff_m),
        y_max=float(geo_eff.y_max - er0 * cell_eff_m),
    )
    max_avst_m = min(
        STANDARD_MAX_AVSTAND_M,
        float(math.hypot(geo_eff.bredd * cell_eff_m, geo_eff.hojd * cell_eff_m)),
    )
    max_avst_m = max(max_avst_m, cell_eff_m * 4.0)

    ar_dygnsprofil = forval_id in ("sommardag_dygnsprofil", "varmebolja_dygnsprofil")
    dynamisk_dygnsmeteo = forval_id == "varmebolja_dygnsprofil"
    visade_dygn_nycklar: tuple[str, ...] = tuple(f"{h:02d}" for h in _DYGNSPROFIL_TIMMAR_CEST)
    aktiva_int_timmar: tuple[int, ...] = (
        _DYGN_INTEGRATION_TIMMAR_CEST if dynamisk_dygnsmeteo else _DYGNSPROFIL_TIMMAR_CEST
    )
    if ar_dygnsprofil:
        e_c = 0.5 * (utbredning.x_min + utbredning.x_max)
        n_c = 0.5 * (utbredning.y_min + utbredning.y_max)
        lat_c, lon_c = lat_lon_fran_3011(e_c, n_c)
        tid_utc = np.array(
            [f"{_DYGNSPROFIL_DATUM}T{h - 2:02d}:00:00" for h in aktiva_int_timmar],
            dtype="datetime64[s]",
        )
        try:
            hojd_arr, az_arr = solposition(tid_utc, lat_c, lon_c)
        except SolFel as exc:
            raise FlodenWebbFel(
                f"Kunde inte beräkna solbanor för dygnsprofil: {exc}", status_kod=400
            ) from exc
        sol_steg: list[tuple[str, float, float]] = [
            (
                f"{h:02d}",
                float(math.degrees(float(hojd_arr[idx]))),
                float(math.degrees(float(az_arr[idx])) % 360.0),
            )
            for idx, h in enumerate(aktiva_int_timmar)
        ]
        sol_steg_visade: list[tuple[str, float, float]] = [
            s for s in sol_steg if s[0] in visade_dygn_nycklar
        ]
        steg_15 = next(s for s in sol_steg if s[0] == "15")
        solhojd_grad = steg_15[1]  # kl. 15:00 CEST som primärt klockslag
        solazimut_grad = steg_15[2]
        primar_nyckel = "15"
    else:
        sol_steg = [("primar", solhojd_grad, solazimut_grad)]
        sol_steg_visade = sol_steg
        primar_nyckel = "primar"

    def _meteo_for_steg(steg_nyckel: str, sh_g: float) -> tuple[float, float, float, float]:
        if dynamisk_dygnsmeteo and steg_nyckel.isdigit():
            return _dygns_meteo_for_timme(
                int(steg_nyckel),
                sh_g,
                t_max_c=t_luft_c,
                rh_vid_max_pct=relativ_fuktighet_pct,
                sol_dir_ref_w_m2=sol_direkt_w_m2,
                sol_diff_ref_w_m2=sol_diffus_w_m2,
            )
        return t_luft_c, relativ_fuktighet_pct, sol_direkt_w_m2, sol_diffus_w_m2

    sc_pack = _ladda_scenario_andringar(
        kartverktyg,
        proj_geom,
        scenario,
        inline_ritlager=inline_ritlager,
        inline_andringar=inline_andringar,
    )

    horisont_dir: Path | None = None
    if pm_laddad is not None and kartverktyg.geomapp is not None:
        with contextlib.suppress(Exception):
            mf = _hitta_geografi_manifest(pm_laddad, geo_rot=kartverktyg.geomapp)
            if mf is not None and mf.is_file():
                from geografi.modell import lager_mapp

                m_dok = json.loads(mf.read_text(encoding="utf-8"))
                hor_post = (m_dok.get("lager") or {}).get("horisont")
                if isinstance(hor_post, Mapping) and isinstance(hor_post.get("sha256"), str):
                    cand = lager_mapp(kartverktyg.geomapp, hor_post["sha256"])
                    if cand.is_dir():
                        horisont_dir = cand
    if horisont_dir is None and pm_laddad is not None:
        s3_hor = pm_laddad / "_s3_vy" / "horisont"
        if s3_hor.is_dir():
            horisont_dir = s3_hor

    horisont_kalla = "cpu_stralkastning"
    h_kub_fore_f32: NDArray[np.float32] | None = None
    horisont_rutor = _las_horisont_rutor_for_fonster(
        proj_geom.rutor, utbredning, horisont_dir=horisont_dir
    )
    hor_resultat = (
        _las_svf_och_skuggor_fran_horisont(
            horisont_rutor,
            geo_eff,
            fonster_eff,
            sol_steg=sol_steg,
            begart_k=begart_k,
            behov_kub=sc_pack is not None,
        )
        if horisont_rutor is not None
        else None
    )
    if hor_resultat is not None:
        antal_riktningar, svf_fore_raw, skugga_steg_fore_raw, h_kub_fore_f32 = hor_resultat
        horisont_kalla = "horisont.npz"
    else:
        skugga_steg_fore_raw = {}
        svf_fore_raw_opt: NDArray[np.float64] | None = None
        for steg_nyckel, sh_g, sa_g in sol_steg:
            svf_s, sk_s = _berakna_verklig_svf_och_skugga(
                dsm_fore,
                geo_eff,
                fonster_eff,
                antal_riktningar=antal_riktningar,
                max_avstand_m=max_avst_m,
                solhojd_grad=sh_g,
                solazimut_grad=sa_g,
                cache_nyckel_geo=f"{proj_geom.stampel}:fore:s{steg}:{fonster_eff}",
            )
            if svf_fore_raw_opt is None:
                svf_fore_raw_opt = svf_s
            skugga_steg_fore_raw[steg_nyckel] = sk_s
        assert svf_fore_raw_opt is not None
        svf_fore_raw = svf_fore_raw_opt

    dsm_fore_win_ok = np.isfinite(dsm_fore[er0:er1, ec0:ec1])
    mark_fore_mask = tomt_win & (~bygg_fore_win) & (~vatten_fore_win)
    nan_mark_fore = mark_fore_mask & ((~np.isfinite(svf_fore_raw)) | (~dsm_fore_win_ok))
    aktiv_fore = mark_fore_mask & np.isfinite(svf_fore_raw) & dsm_fore_win_ok
    if not np.any(aktiv_fore):
        raise FlodenWebbFel(
            "Projektområdet saknar giltiga fria markceller med höjddata för värmestressanalys.",
            status_kod=400,
        )
    tot_mark_fore = int(np.count_nonzero(mark_fore_mask))
    saknar_hojd_fore = int(np.count_nonzero(nan_mark_fore))
    saknar_hojd_andel_pct = round(100.0 * saknar_hojd_fore / max(1, tot_mark_fore), 2)
    tot_dsm_nan = int(np.count_nonzero(~np.isfinite(dsm_fore)))
    buffert_nan_antal = max(0, tot_dsm_nan - saknar_hojd_fore)
    if saknar_hojd_fore > 0:
        varningar.append(
            f"{saknar_hojd_fore} markceller ({saknar_hojd_andel_pct:.1f} %) i projektområdet "
            "saknar höjddata (NaN); inga höjder har extrapolerats eller gissats, cellerna "
            "lämnas som NaN i UTCI/T_mrt och utesluts ur statistiken."
        )
    elif buffert_nan_antal > 0:
        varningar.append(
            f"{buffert_nan_antal} celler i omgivande höjdbuffert saknar höjddata (NaN); "
            "inga höjder har extrapolerats och skugga från dessa riktningar kan underskattas."
        )

    svf_fore = np.where(aktiv_fore, svf_fore_raw, np.nan)
    trad_fore = trad_raw_fore & aktiv_fore

    res_steg_fore: dict[str, VarmestressResultat] = {}
    skugga_steg_fore: dict[str, NDArray[np.float64]] = {}
    meteo_per_steg: dict[str, tuple[float, float, float, float]] = {}
    utci_sum_fore = np.zeros(aktiv_fore.shape, dtype=np.float64)
    utci_cnt_fore = np.zeros(aktiv_fore.shape, dtype=np.int16)
    tmrt_sum_fore = np.zeros(aktiv_fore.shape, dtype=np.float64)
    tmrt_cnt_fore = np.zeros(aktiv_fore.shape, dtype=np.int16)
    utci_max_all_fore = np.full(aktiv_fore.shape, -np.inf, dtype=np.float64)
    timmar_over_32_fore = np.zeros(aktiv_fore.shape, dtype=np.int16)
    timmar_over_26_fore = np.zeros(aktiv_fore.shape, dtype=np.int16)
    for steg_nyckel, sh_g, _ in sol_steg:
        sk_f = np.where(aktiv_fore, skugga_steg_fore_raw[steg_nyckel], np.nan)
        sol_rad_s = math.radians(max(0.0, sh_g))
        ta_s, rh_s, dir_s, diff_s = _meteo_for_steg(steg_nyckel, sh_g)
        meteo_per_steg[steg_nyckel] = (ta_s, rh_s, dir_s, diff_s)
        behov_full = (
            not ar_dygnsprofil or steg_nyckel in visade_dygn_nycklar or steg_nyckel == primar_nyckel
        )
        try:
            if behov_full:
                res_s = berakna_varmestress(
                    svf=svf_fore,
                    skuggmask=sk_f,
                    solhojd_rad=sol_rad_s,
                    sol_direkt_w_m2=dir_s,
                    sol_diffus_w_m2=diff_s,
                    t_luft_c=ta_s,
                    relativ_fuktighet_pct=rh_s,
                    vind_10m_m_s=vind_10m_m_s,
                    trad_mask=trad_fore,
                    tillat_utci_extrapolering=False,
                )
                u_s = res_s.utci.utci_c
                t_s = res_s.tmrt.t_mrt_c
                res_steg_fore[steg_nyckel] = res_s
                skugga_steg_fore[steg_nyckel] = sk_f
                varningar.extend(res_s.varningar)
            else:
                tmrt_s = berakna_tmrt(
                    svf=svf_fore,
                    skuggmask=sk_f,
                    solhojd_rad=sol_rad_s,
                    sol_direkt_w_m2=dir_s,
                    sol_diffus_w_m2=diff_s,
                    t_luft_c=ta_s,
                    relativ_fuktighet_pct=rh_s,
                    trad_mask=trad_fore,
                )
                utci_s = berakna_utci(
                    t_luft_c=ta_s,
                    t_mrt_c=tmrt_s.t_mrt_c,
                    vind_10m_m_s=vind_10m_m_s,
                    relativ_fuktighet_pct=rh_s,
                    tillat_extrapolering=False,
                )
                u_s = utci_s.utci_c
                t_s = tmrt_s.t_mrt_c
                varningar.extend(utci_s.varningar)
        except ValueError as exc:
            raise FlodenWebbFel(f"Ogiltiga värmestressparametrar: {exc}", status_kod=400) from exc
        if ar_dygnsprofil:
            ok_u = np.isfinite(u_s)
            ok_t = np.isfinite(t_s)
            utci_sum_fore[ok_u] += u_s[ok_u]
            utci_cnt_fore[ok_u] += 1
            tmrt_sum_fore[ok_t] += t_s[ok_t]
            tmrt_cnt_fore[ok_t] += 1
            utci_max_all_fore[ok_u] = np.maximum(utci_max_all_fore[ok_u], u_s[ok_u])
            timmar_over_32_fore += (ok_u & (u_s > 32.0)).astype(np.int16)
            timmar_over_26_fore += (ok_u & (u_s > 26.0)).astype(np.int16)

    res_fore = res_steg_fore[primar_nyckel]
    skugga_fore = skugga_steg_fore[primar_nyckel]

    fore_block = _sammanfatta_varmestress(res_fore, aktiv_fore)

    svf_medel_fore = float(np.nanmean(svf_fore))
    sol_andel_fore_pct = 100.0 * float(np.nanmean(skugga_fore))
    trad_andel_fore_pct = (
        100.0 * float(np.count_nonzero(trad_fore)) / float(np.count_nonzero(aktiv_fore))
    )

    res_efter: VarmestressResultat | None = None
    res_steg_efter: dict[str, VarmestressResultat] = {}
    efter_block: dict[str, Any] | None = None
    jfr_block: dict[str, Any] | None = None
    bygg_efter_win: NDArray[np.bool_] | None = None
    delta_utci: NDArray[np.float64] | None = None
    delta_tmrt: NDArray[np.float64] | None = None
    utci_sum_efter: NDArray[np.float64] | None = None
    utci_cnt_efter: NDArray[np.int16] | None = None
    tmrt_sum_efter: NDArray[np.float64] | None = None
    tmrt_cnt_efter: NDArray[np.int16] | None = None
    utci_max_all_efter: NDArray[np.float64] | None = None
    timmar_over_32_efter: NDArray[np.int16] | None = None
    timmar_over_26_efter: NDArray[np.int16] | None = None
    geo_meta_efter: dict[str, Any] = {}
    sc_nyckel = "nulage"

    if sc_pack is not None:
        andringar, sc_nyckel = sc_pack
        st_efter = _tillampa_scenario_i_minnet(proj_geom, andringar, sc_nyckel)
        (
            dsm_efter,
            _,
            _,
            _,
            bygg_efter_win,
            trad_raw_efter,
            vatten_efter_win,
        ) = _forbered_dsm(
            st_efter.terrang_m,
            st_efter.byggnader,
            st_efter.bygg_mask,
            st_efter.vegetation_m,
            st_efter.markslag,
        )
        skugga_steg_efter_raw: dict[str, NDArray[np.float64]] = {}
        if horisont_kalla == "horisont.npz" and np.array_equal(dsm_efter, dsm_fore, equal_nan=True):
            h_kub_fore_f32 = None
            svf_efter_raw = svf_fore_raw
            skugga_steg_efter_raw = skugga_steg_fore_raw
        elif horisont_kalla == "horisont.npz" and h_kub_fore_f32 is not None:
            dsm_f_ren, nan_f_dsm = _maskera_icke_andlig_dsm(dsm_fore)
            dsm_e_ren, nan_e_dsm = _maskera_icke_andlig_dsm(dsm_efter)
            falt_fore_i = Hojdfalt(
                z_m=dsm_f_ren,
                cell_m=float(geo_eff.pixelstorlek_x),
                x_min_m=float(geo_eff.x_min),
                y_max_m=float(geo_eff.y_max),
            )
            falt_efter_i = Hojdfalt(
                z_m=dsm_e_ren,
                cell_m=float(geo_eff.pixelstorlek_x),
                x_min_m=float(geo_eff.x_min),
                y_max_m=float(geo_eff.y_max),
            )
            h_kub_efter_f32 = _uppdatera_horisont_inkrementellt_pa_plats(
                h_kub_fore_f32,
                falt_fore_i,
                falt_efter_i,
                max_avst_m,
                fonster=fonster_eff,
            )
            h_kub_fore_f32 = None
            del dsm_f_ren, dsm_e_ren, falt_fore_i, falt_efter_i

            h_win_e, w_win_e = er1 - er0, ec1 - ec0
            for steg_nyckel, sh_g, sa_g in sol_steg:
                skugga_steg_efter_raw[steg_nyckel] = _skugga_fran_horisont_skiva(
                    h_kub_efter_f32, antal_riktningar, sh_g, sa_g
                )
            svf_efter_raw = np.empty((h_win_e, w_win_e), dtype=np.float64)
            rad_remsa = 32
            for r0_e in range(0, h_win_e, rad_remsa):
                r1_e = min(h_win_e, r0_e + rad_remsa)
                h_remsa_f64 = np.array(
                    h_kub_efter_f32[:, r0_e:r1_e, :], dtype=np.float64, copy=True
                )
                np.sin(h_remsa_f64, out=h_remsa_f64)
                np.square(h_remsa_f64, out=h_remsa_f64)
                svf_efter_raw[r0_e:r1_e, :] = 1.0 - np.mean(h_remsa_f64, axis=0)
                del h_remsa_f64
            del h_kub_efter_f32

            nan_win_e = nan_e_dsm[er0:er1, ec0:ec1]
            if bool(np.any(nan_win_e)):
                svf_efter_raw[nan_win_e] = np.nan
                for steg_nyckel in skugga_steg_efter_raw:
                    skugga_steg_efter_raw[steg_nyckel][nan_win_e] = np.nan
            del nan_f_dsm, nan_e_dsm, nan_win_e
        else:
            svf_efter_raw_opt: NDArray[np.float64] | None = None
            for steg_nyckel, sh_g, sa_g in sol_steg:
                svf_e_s, sk_e_s = _berakna_verklig_svf_och_skugga(
                    dsm_efter,
                    geo_eff,
                    fonster_eff,
                    antal_riktningar=antal_riktningar,
                    max_avstand_m=max_avst_m,
                    solhojd_grad=sh_g,
                    solazimut_grad=sa_g,
                    cache_nyckel_geo=f"{proj_geom.stampel}:sc-{sc_nyckel}:s{steg}:{fonster_eff}",
                )
                if svf_efter_raw_opt is None:
                    svf_efter_raw_opt = svf_e_s
                skugga_steg_efter_raw[steg_nyckel] = sk_e_s
            assert svf_efter_raw_opt is not None
            svf_efter_raw = svf_efter_raw_opt

        aktiv_efter = (
            tomt_win
            & (~bygg_efter_win)
            & (~vatten_efter_win)
            & np.isfinite(svf_efter_raw)
            & np.isfinite(dsm_efter[er0:er1, ec0:ec1])
        )
        if not np.any(aktiv_efter):
            raise FlodenWebbFel(
                "Scenariot lämnar inga giltiga fria markceller med höjddata för värmestressanalys.",
                status_kod=400,
            )
        svf_efter = np.where(aktiv_efter, svf_efter_raw, np.nan)
        trad_efter = trad_raw_efter & aktiv_efter

        utci_sum_efter = np.zeros(aktiv_efter.shape, dtype=np.float64)
        utci_cnt_efter = np.zeros(aktiv_efter.shape, dtype=np.int16)
        tmrt_sum_efter = np.zeros(aktiv_efter.shape, dtype=np.float64)
        tmrt_cnt_efter = np.zeros(aktiv_efter.shape, dtype=np.int16)
        utci_max_all_efter = np.full(aktiv_efter.shape, -np.inf, dtype=np.float64)
        timmar_over_32_efter = np.zeros(aktiv_efter.shape, dtype=np.int16)
        timmar_over_26_efter = np.zeros(aktiv_efter.shape, dtype=np.int16)
        for steg_nyckel, sh_g, _ in sol_steg:
            sk_e = np.where(aktiv_efter, skugga_steg_efter_raw[steg_nyckel], np.nan)
            sol_rad_s = math.radians(max(0.0, sh_g))
            ta_s, rh_s, dir_s, diff_s = meteo_per_steg[steg_nyckel]
            behov_full_e = (
                not ar_dygnsprofil
                or steg_nyckel in visade_dygn_nycklar
                or steg_nyckel == primar_nyckel
            )
            try:
                if behov_full_e:
                    res_e_s = berakna_varmestress(
                        svf=svf_efter,
                        skuggmask=sk_e,
                        solhojd_rad=sol_rad_s,
                        sol_direkt_w_m2=dir_s,
                        sol_diffus_w_m2=diff_s,
                        t_luft_c=ta_s,
                        relativ_fuktighet_pct=rh_s,
                        vind_10m_m_s=vind_10m_m_s,
                        trad_mask=trad_efter,
                        tillat_utci_extrapolering=False,
                    )
                    u_e = res_e_s.utci.utci_c
                    t_e = res_e_s.tmrt.t_mrt_c
                    res_steg_efter[steg_nyckel] = res_e_s
                else:
                    tmrt_e_s = berakna_tmrt(
                        svf=svf_efter,
                        skuggmask=sk_e,
                        solhojd_rad=sol_rad_s,
                        sol_direkt_w_m2=dir_s,
                        sol_diffus_w_m2=diff_s,
                        t_luft_c=ta_s,
                        relativ_fuktighet_pct=rh_s,
                        trad_mask=trad_efter,
                    )
                    utci_e_s = berakna_utci(
                        t_luft_c=ta_s,
                        t_mrt_c=tmrt_e_s.t_mrt_c,
                        vind_10m_m_s=vind_10m_m_s,
                        relativ_fuktighet_pct=rh_s,
                        tillat_extrapolering=False,
                    )
                    u_e = utci_e_s.utci_c
                    t_e = tmrt_e_s.t_mrt_c
            except ValueError as exc:
                raise FlodenWebbFel(
                    f"Ogiltiga värmestressparametrar för scenario: {exc}", status_kod=400
                ) from exc
            if ar_dygnsprofil:
                ok_u = np.isfinite(u_e)
                ok_t = np.isfinite(t_e)
                utci_sum_efter[ok_u] += u_e[ok_u]
                utci_cnt_efter[ok_u] += 1
                tmrt_sum_efter[ok_t] += t_e[ok_t]
                tmrt_cnt_efter[ok_t] += 1
                utci_max_all_efter[ok_u] = np.maximum(utci_max_all_efter[ok_u], u_e[ok_u])
                timmar_over_32_efter += (ok_u & (u_e > 32.0)).astype(np.int16)
                timmar_over_26_efter += (ok_u & (u_e > 26.0)).astype(np.int16)

        res_efter = res_steg_efter[primar_nyckel]
        skugga_efter = np.where(aktiv_efter, skugga_steg_efter_raw[primar_nyckel], np.nan)
        try:
            jfr = jamfor_varmestress(res_fore, res_efter)
        except ValueError as exc:
            raise FlodenWebbFel(
                f"Kunde inte jämföra värmestress före/efter: {exc}", status_kod=400
            ) from exc

        efter_block = _sammanfatta_varmestress(res_efter, aktiv_efter)
        jfr_dict = varmestress_jamforelse_till_dict(jfr)
        jfr_block = {
            "delta_utci_medel_c": jfr.delta_utci_medel_c,
            "delta_utci_min_c": jfr.delta_utci_min_c,
            "delta_utci_max_c": jfr.delta_utci_max_c,
            "delta_tmrt_medel_c": jfr.delta_t_mrt_medel_c,
            "delta_t_mrt_medel_c": jfr.delta_t_mrt_medel_c,
            "delta_tmrt_min_c": jfr.delta_t_mrt_min_c,
            "delta_tmrt_max_c": jfr.delta_t_mrt_max_c,
            "delta_andel_stark_varmestress_pct": 100.0 * float(jfr.delta_andel_stark_varmestress),
            "delta_andel_mycket_stark_varmestress_pct": 100.0
            * float(jfr.delta_andel_mycket_stark_varmestress),
            "delta_andel_extrem_varmestress_pct": 100.0 * float(jfr.delta_andel_extrem_varmestress),
            "antal_jamforda_utci_celler": int(jfr.antal_jamforda_utci_celler),
            "antal_jamforda_tmrt_celler": int(jfr.antal_jamforda_tmrt_celler),
            "kontrollsummor": jfr_dict["kontrollsummor"],
            "varningar": list(jfr.varningar),
        }
        delta_utci = jfr.delta_utci_c
        delta_tmrt = jfr.delta_t_mrt_c
        varningar = list(dict.fromkeys([*varningar, *jfr.varningar]))
        geo_meta_efter = {
            "svf_medel_efter": float(np.nanmean(svf_efter)),
            "solbelyst_andel_efter_pct": 100.0 * float(np.nanmean(skugga_efter)),
            "trad_andel_efter_pct": (
                100.0 * float(np.count_nonzero(trad_efter)) / float(np.count_nonzero(aktiv_efter))
            ),
        }
    h_kub_fore_f32 = None

    param_signatur = {
        "omrade_id": omrade_id,
        "stampel": proj_geom.stampel,
        "sc": sc_nyckel,
        "forval": forval_id,
        "kontrast": kontrast,
        "t": t_luft_c,
        "rh": relativ_fuktighet_pct,
        "v": vind_10m_m_s,
        "dir": sol_direkt_w_m2,
        "diff": sol_diffus_w_m2,
        "sh": solhojd_grad,
        "sa": solazimut_grad,
        "k": antal_riktningar,
    }
    bas_tag = hashlib.sha256(
        json.dumps(param_signatur, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:12]

    # GeoTIFF-export (disk skrivs ENDAST vid spara=True; GET håller sig strikt skrivfri)
    scen_stor_nyckel = "ritat" if sc_pack is not None else "nulage"
    if scenario is not None:
        from webb.analys_lagring import validera_scenario_nyckel

        scen_stor_nyckel = validera_scenario_nyckel(
            scenario, fallback="ritat" if sc_pack is not None else "nulage"
        )
    utci_tif_mapp: Path | None = (
        pm_laddad / "analys_resultat" / "utci" / scen_stor_nyckel
        if (spara and pm_laddad is not None)
        else None
    )

    utci_dygn_medel_fore: NDArray[np.float64] | None = None
    utci_dygn_medel_efter: NDArray[np.float64] | None = None
    tmrt_dygn_medel_fore: NDArray[np.float64] | None = None
    tmrt_dygn_medel_efter: NDArray[np.float64] | None = None
    utci_dygn_max_fore: NDArray[np.float64] | None = None
    utci_dygn_max_efter: NDArray[np.float64] | None = None
    utci_timmar_stress_fore: NDArray[np.float64] | None = None
    utci_timmar_stress_efter: NDArray[np.float64] | None = None
    stress_troskel_c: float = 32.0
    if ar_dygnsprofil:
        utci_dygn_medel_fore = np.where(
            utci_cnt_fore > 0, utci_sum_fore / np.maximum(utci_cnt_fore, 1), np.nan
        )
        tmrt_dygn_medel_fore = np.where(
            tmrt_cnt_fore > 0, tmrt_sum_fore / np.maximum(tmrt_cnt_fore, 1), np.nan
        )
        if dynamisk_dygnsmeteo:
            utci_dygn_max_fore = np.where(utci_cnt_fore > 0, utci_max_all_fore, np.nan)
        else:
            utci_dygn_max_fore = _punktvis_nanmax([r.utci.utci_c for r in res_steg_fore.values()])
        if (
            res_efter is not None
            and utci_sum_efter is not None
            and utci_cnt_efter is not None
            and tmrt_sum_efter is not None
            and tmrt_cnt_efter is not None
            and utci_max_all_efter is not None
        ):
            utci_dygn_medel_efter = np.where(
                utci_cnt_efter > 0, utci_sum_efter / np.maximum(utci_cnt_efter, 1), np.nan
            )
            tmrt_dygn_medel_efter = np.where(
                tmrt_cnt_efter > 0, tmrt_sum_efter / np.maximum(tmrt_cnt_efter, 1), np.nan
            )
            if dynamisk_dygnsmeteo:
                utci_dygn_max_efter = np.where(utci_cnt_efter > 0, utci_max_all_efter, np.nan)
            else:
                utci_dygn_max_efter = _punktvis_nanmax(
                    [r.utci.utci_c for r in res_steg_efter.values()]
                )

        max_topp = (
            float(np.nanmax(utci_dygn_max_fore)) if np.any(np.isfinite(utci_dygn_max_fore)) else 0.0
        )
        if utci_dygn_max_efter is not None and np.any(np.isfinite(utci_dygn_max_efter)):
            max_topp = max(max_topp, float(np.nanmax(utci_dygn_max_efter)))
        stress_troskel_c = 32.0 if max_topp > 32.0 else 26.0
        tim_src_f = timmar_over_32_fore if stress_troskel_c >= 32.0 else timmar_over_26_fore
        utci_timmar_stress_fore = np.where(utci_cnt_fore > 0, tim_src_f.astype(np.float64), np.nan)
        if (
            utci_cnt_efter is not None
            and timmar_over_32_efter is not None
            and timmar_over_26_efter is not None
        ):
            tim_src_e = timmar_over_32_efter if stress_troskel_c >= 32.0 else timmar_over_26_efter
            utci_timmar_stress_efter = np.where(
                utci_cnt_efter > 0, tim_src_e.astype(np.float64), np.nan
            )
        if (
            jfr_block is not None
            and utci_dygn_medel_efter is not None
            and tmrt_dygn_medel_efter is not None
        ):
            delta_utci = np.asarray(utci_dygn_medel_efter - utci_dygn_medel_fore, dtype=np.float64)
            delta_tmrt = np.asarray(tmrt_dygn_medel_efter - tmrt_dygn_medel_fore, dtype=np.float64)
            du_ok = delta_utci[np.isfinite(delta_utci)]
            dt_ok = delta_tmrt[np.isfinite(delta_tmrt)]
            if du_ok.size > 0:
                jfr_block["delta_utci_medel_c"] = float(np.mean(du_ok))
                jfr_block["delta_utci_min_c"] = float(np.min(du_ok))
                jfr_block["delta_utci_max_c"] = float(np.max(du_ok))
            if dt_ok.size > 0:
                jfr_block["delta_tmrt_medel_c"] = float(np.mean(dt_ok))
                jfr_block["delta_t_mrt_medel_c"] = float(np.mean(dt_ok))
                jfr_block["delta_tmrt_min_c"] = float(np.min(dt_ok))
                jfr_block["delta_tmrt_max_c"] = float(np.max(dt_ok))

    utci_prim_fore_arr = (
        utci_dygn_medel_fore
        if (dynamisk_dygnsmeteo and utci_dygn_medel_fore is not None)
        else (utci_dygn_max_fore if utci_dygn_max_fore is not None else res_fore.utci.utci_c)
    )
    utci_prim_efter_arr: NDArray[np.float64] | None = (
        utci_dygn_medel_efter
        if (dynamisk_dygnsmeteo and utci_dygn_medel_efter is not None)
        else (
            utci_dygn_max_efter
            if utci_dygn_max_efter is not None
            else (res_efter.utci.utci_c if res_efter is not None else None)
        )
    )
    tmrt_prim_fore_arr = (
        tmrt_dygn_medel_fore
        if (dynamisk_dygnsmeteo and tmrt_dygn_medel_fore is not None)
        else res_fore.tmrt.t_mrt_c
    )
    tmrt_prim_efter_arr: NDArray[np.float64] | None = (
        tmrt_dygn_medel_efter
        if (dynamisk_dygnsmeteo and tmrt_dygn_medel_efter is not None)
        else (res_efter.tmrt.t_mrt_c if res_efter is not None else None)
    )

    utci_fore_tif: Path | None = None
    tmrt_fore_tif: Path | None = None
    utci_efter_tif: Path | None = None
    tmrt_efter_tif: Path | None = None
    utci_aktiv_tif: Path | None = None
    tmrt_aktiv_tif: Path | None = None
    if utci_tif_mapp is not None:
        utci_aktiv_arr = (
            utci_prim_efter_arr if utci_prim_efter_arr is not None else utci_prim_fore_arr
        )
        tmrt_aktiv_arr = (
            tmrt_prim_efter_arr if tmrt_prim_efter_arr is not None else tmrt_prim_fore_arr
        )
        utci_aktiv_tif = _atomisk_skriv_geotiff(
            utci_tif_mapp / "utci_c.tif",
            utci_aktiv_arr,
            utbredning=utbredning,
            cell_m=cell_eff_m,
        )
        tmrt_aktiv_tif = _atomisk_skriv_geotiff(
            utci_tif_mapp / "t_mrt_c.tif",
            tmrt_aktiv_arr,
            utbredning=utbredning,
            cell_m=cell_eff_m,
        )
        if res_efter is not None:
            utci_efter_tif = utci_aktiv_tif
            tmrt_efter_tif = tmrt_aktiv_tif
            utci_fore_tif = _atomisk_skriv_geotiff(
                utci_tif_mapp / "utci_fore_c.tif",
                utci_prim_fore_arr,
                utbredning=utbredning,
                cell_m=cell_eff_m,
            )
            tmrt_fore_tif = _atomisk_skriv_geotiff(
                utci_tif_mapp / "t_mrt_fore_c.tif",
                tmrt_prim_fore_arr,
                utbredning=utbredning,
                cell_m=cell_eff_m,
            )
        else:
            utci_fore_tif = utci_aktiv_tif
            tmrt_fore_tif = tmrt_aktiv_tif

    # Gemensamma skalor för före och efter så lagren går att jämföra direkt
    utci_prim_rastren = [np.asarray(utci_prim_fore_arr, dtype=np.float32)]
    if utci_prim_efter_arr is not None:
        utci_prim_rastren.append(np.asarray(utci_prim_efter_arr, dtype=np.float32))
    utci_prim_lo, utci_prim_hi = _utci_skala_for_kontrast("utci_c", utci_prim_rastren, kontrast)

    utci_steg_rastren = [
        np.asarray(r.utci.utci_c, dtype=np.float32) for r in res_steg_fore.values()
    ]
    utci_steg_rastren.extend(
        np.asarray(r.utci.utci_c, dtype=np.float32) for r in res_steg_efter.values()
    )
    if utci_dygn_max_fore is not None:
        utci_steg_rastren.append(np.asarray(utci_dygn_max_fore, dtype=np.float32))
    if utci_dygn_max_efter is not None:
        utci_steg_rastren.append(np.asarray(utci_dygn_max_efter, dtype=np.float32))
    utci_lo, utci_hi = _utci_skala_for_kontrast("utci_c", utci_steg_rastren, kontrast)
    if not dynamisk_dygnsmeteo:
        utci_prim_lo, utci_prim_hi = utci_lo, utci_hi

    tmrt_rastren = [np.asarray(tmrt_prim_fore_arr, dtype=np.float32)]
    if tmrt_prim_efter_arr is not None:
        tmrt_rastren.append(np.asarray(tmrt_prim_efter_arr, dtype=np.float32))
    tmrt_lo, tmrt_hi = _utci_skala_for_kontrast("t_mrt_c", tmrt_rastren, kontrast)

    prim_utci_etikett = (
        "Dagmedel UTCI (08–19)"
        if dynamisk_dygnsmeteo
        else ("Dygnsmax UTCI (09–18)" if ar_dygnsprofil else None)
    )
    prim_tmrt_etikett = "Dagmedel T_mrt (08–19)" if dynamisk_dygnsmeteo else None

    lager: dict[str, dict[str, Any] | None] = {
        "utci_c_fore": _rendera_varmestress_lager(
            omrade_id=omrade_id,
            roll="utci_c",
            typ="bas",
            lager_id=f"vs_{bas_tag}_utci_c_fore",
            raster_f64=utci_prim_fore_arr,
            tak_mask_win=bygg_fore_win,
            utbredning=utbredning,
            cell_m=cell_eff_m,
            lo=utci_prim_lo,
            hi=utci_prim_hi,
            kontrast=kontrast,
            lager_cache=lager_cache,
            geotiff_sokvag=utci_fore_tif,
            etikett_override=prim_utci_etikett,
        ),
        "t_mrt_c_fore": _rendera_varmestress_lager(
            omrade_id=omrade_id,
            roll="t_mrt_c",
            typ="bas",
            lager_id=f"vs_{bas_tag}_t_mrt_c_fore",
            raster_f64=tmrt_prim_fore_arr,
            tak_mask_win=bygg_fore_win,
            utbredning=utbredning,
            cell_m=cell_eff_m,
            lo=tmrt_lo,
            hi=tmrt_hi,
            kontrast=kontrast,
            lager_cache=lager_cache,
            geotiff_sokvag=tmrt_fore_tif,
            etikett_override=prim_tmrt_etikett,
        ),
        "utci_c_efter": None,
        "t_mrt_c_efter": None,
        "utci_c_skillnad": None,
        "t_mrt_c_skillnad": None,
    }

    if (
        res_efter is not None
        and bygg_efter_win is not None
        and delta_utci is not None
        and delta_tmrt is not None
    ):
        tak_skillnad = bygg_fore_win | bygg_efter_win
        d_utci_lo, d_utci_hi = percentil_intervall([np.asarray(delta_utci, dtype=np.float32)])
        d_tmrt_lo, d_tmrt_hi = percentil_intervall([np.asarray(delta_tmrt, dtype=np.float32)])
        lager["utci_c_efter"] = _rendera_varmestress_lager(
            omrade_id=omrade_id,
            roll="utci_c",
            typ="scenario",
            lager_id=f"vs_{bas_tag}_utci_c_efter",
            raster_f64=(
                utci_prim_efter_arr if utci_prim_efter_arr is not None else res_efter.utci.utci_c
            ),
            tak_mask_win=bygg_efter_win,
            utbredning=utbredning,
            cell_m=cell_eff_m,
            lo=utci_prim_lo,
            hi=utci_prim_hi,
            kontrast=kontrast,
            lager_cache=lager_cache,
            geotiff_sokvag=utci_efter_tif,
            etikett_override=prim_utci_etikett,
        )
        lager["t_mrt_c_efter"] = _rendera_varmestress_lager(
            omrade_id=omrade_id,
            roll="t_mrt_c",
            typ="scenario",
            lager_id=f"vs_{bas_tag}_t_mrt_c_efter",
            raster_f64=(
                tmrt_prim_efter_arr if tmrt_prim_efter_arr is not None else res_efter.tmrt.t_mrt_c
            ),
            tak_mask_win=bygg_efter_win,
            utbredning=utbredning,
            cell_m=cell_eff_m,
            lo=tmrt_lo,
            hi=tmrt_hi,
            kontrast=kontrast,
            lager_cache=lager_cache,
            geotiff_sokvag=tmrt_efter_tif,
            etikett_override=prim_tmrt_etikett,
        )
        lager["utci_c_skillnad"] = _rendera_varmestress_lager(
            omrade_id=omrade_id,
            roll="utci_c",
            typ="skillnad",
            lager_id=f"vs_{bas_tag}_utci_c_skillnad",
            raster_f64=delta_utci,
            tak_mask_win=tak_skillnad,
            utbredning=utbredning,
            cell_m=cell_eff_m,
            lo=0.0,
            hi=max(0.1, abs(d_utci_lo), abs(d_utci_hi)),
            kontrast=kontrast,
            lager_cache=lager_cache,
            etikett_override="Skillnad dagmedel UTCI (efter − före)" if ar_dygnsprofil else None,
        )
        lager["t_mrt_c_skillnad"] = _rendera_varmestress_lager(
            omrade_id=omrade_id,
            roll="t_mrt_c",
            typ="skillnad",
            lager_id=f"vs_{bas_tag}_t_mrt_c_skillnad",
            raster_f64=delta_tmrt,
            tak_mask_win=tak_skillnad,
            utbredning=utbredning,
            cell_m=cell_eff_m,
            lo=0.0,
            hi=max(0.1, abs(d_tmrt_lo), abs(d_tmrt_hi)),
            kontrast=kontrast,
            lager_cache=lager_cache,
            etikett_override="Skillnad dagmedel T_mrt (efter − före)" if ar_dygnsprofil else None,
        )

    aktiv_utci_lager = lager["utci_c_efter"] or lager["utci_c_fore"]
    aktiv_tmrt_lager = lager["t_mrt_c_efter"] or lager["t_mrt_c_fore"]
    geotiff_ut: dict[str, str | None] = {
        "utci_c": str(utci_aktiv_tif) if utci_aktiv_tif is not None else None,
        "t_mrt_c": str(tmrt_aktiv_tif) if tmrt_aktiv_tif is not None else None,
        "utci_c_url": aktiv_utci_lager["geotiff_url"] if aktiv_utci_lager is not None else None,
        "t_mrt_c_url": aktiv_tmrt_lager["geotiff_url"] if aktiv_tmrt_lager is not None else None,
        "utci_c_fore": str(utci_fore_tif) if utci_fore_tif is not None else None,
        "t_mrt_c_fore": str(tmrt_fore_tif) if tmrt_fore_tif is not None else None,
        "utci_c_fore_url": lager["utci_c_fore"]["geotiff_url"] if lager["utci_c_fore"] else None,
        "t_mrt_c_fore_url": lager["t_mrt_c_fore"]["geotiff_url"] if lager["t_mrt_c_fore"] else None,
    }
    if res_efter is not None:
        geotiff_ut["utci_c_efter"] = str(utci_efter_tif) if utci_efter_tif is not None else None
        geotiff_ut["t_mrt_c_efter"] = str(tmrt_efter_tif) if tmrt_efter_tif is not None else None
        geotiff_ut["utci_c_efter_url"] = (
            lager["utci_c_efter"]["geotiff_url"] if lager["utci_c_efter"] else None
        )
        geotiff_ut["t_mrt_c_efter_url"] = (
            lager["t_mrt_c_efter"]["geotiff_url"] if lager["t_mrt_c_efter"] else None
        )

    dygnsprofil_ut: dict[str, Any] | None = None
    utci_dygn_medel_summary: dict[str, Any] | None = None
    utci_dygn_max_summary: dict[str, Any] | None = None
    utci_timmar_summary: dict[str, Any] | None = None
    tmrt_dygn_medel_stat: dict[str, float | None] | None = None
    if ar_dygnsprofil:
        steg_lista: list[dict[str, Any]] = []
        for steg_nyckel, sh_g, sa_g in sol_steg_visade:
            r_f = res_steg_fore[steg_nyckel]
            r_e = res_steg_efter.get(steg_nyckel)
            aktiv_r = r_e if r_e is not None else r_f
            aktiv_tak = (
                bygg_efter_win
                if (r_e is not None and bygg_efter_win is not None)
                else bygg_fore_win
            )
            step_tif = (
                _atomisk_skriv_geotiff(
                    utci_tif_mapp / f"utci_{steg_nyckel}_c.tif",
                    aktiv_r.utci.utci_c,
                    utbredning=utbredning,
                    cell_m=cell_eff_m,
                )
                if utci_tif_mapp is not None
                else None
            )
            step_etikett = f"UTCI kl. {steg_nyckel}:00"
            step_lager = _rendera_varmestress_lager(
                omrade_id=omrade_id,
                roll="utci_c",
                typ="scenario" if r_e is not None else "bas",
                lager_id=f"vs_{bas_tag}_utci_{steg_nyckel}_c",
                raster_f64=aktiv_r.utci.utci_c,
                tak_mask_win=aktiv_tak,
                utbredning=utbredning,
                cell_m=cell_eff_m,
                lo=utci_lo,
                hi=utci_hi,
                kontrast=kontrast,
                lager_cache=lager_cache,
                geotiff_sokvag=step_tif,
                etikett_override=step_etikett,
            )
            if r_e is not None:
                step_fore_tif = (
                    _atomisk_skriv_geotiff(
                        utci_tif_mapp / f"utci_{steg_nyckel}_c_fore.tif",
                        r_f.utci.utci_c,
                        utbredning=utbredning,
                        cell_m=cell_eff_m,
                    )
                    if utci_tif_mapp is not None
                    else None
                )
                step_fore_lager = _rendera_varmestress_lager(
                    omrade_id=omrade_id,
                    roll="utci_c",
                    typ="bas",
                    lager_id=f"vs_{bas_tag}_utci_{steg_nyckel}_c_fore",
                    raster_f64=r_f.utci.utci_c,
                    tak_mask_win=bygg_fore_win,
                    utbredning=utbredning,
                    cell_m=cell_eff_m,
                    lo=utci_lo,
                    hi=utci_hi,
                    kontrast=kontrast,
                    lager_cache=lager_cache,
                    geotiff_sokvag=step_fore_tif,
                    etikett_override=step_etikett,
                )
                geotiff_ut[f"utci_{steg_nyckel}_c_fore"] = (
                    str(step_fore_tif) if step_fore_tif is not None else None
                )
                geotiff_ut[f"utci_{steg_nyckel}_c_fore_url"] = step_fore_lager["geotiff_url"]
            else:
                step_fore_tif = step_tif
                step_fore_lager = step_lager
            fore_s_block = _sammanfatta_varmestress(r_f, aktiv_fore)
            efter_s_block = _sammanfatta_varmestress(r_e, aktiv_efter) if r_e is not None else None
            aktiv_s_block = efter_s_block if efter_s_block is not None else fore_s_block
            sol_pct_f = 100.0 * float(np.nanmean(skugga_steg_fore[steg_nyckel]))
            ta_s, rh_s, dir_s, diff_s = meteo_per_steg[steg_nyckel]
            geotiff_ut[f"utci_{steg_nyckel}_c"] = str(step_tif) if step_tif is not None else None
            geotiff_ut[f"utci_{steg_nyckel}_c_url"] = step_lager["geotiff_url"]
            steg_lista.append(
                {
                    "timme": int(steg_nyckel),
                    "klockslag": f"{steg_nyckel}:00",
                    "t_luft_c": round(ta_s, 2),
                    "relativ_fuktighet_pct": round(rh_s, 1),
                    "sol_direkt_w_m2": round(dir_s, 1),
                    "sol_diffus_w_m2": round(diff_s, 1),
                    "solhojd_grad": round(sh_g, 3),
                    "solazimut_grad": round(sa_g, 3),
                    "solbelyst_andel_fore_pct": sol_pct_f,
                    "utci_medel_c": aktiv_s_block["utci_medel_c"],
                    "utci_min_c": aktiv_s_block["utci_min_c"],
                    "utci_max_c": aktiv_s_block["utci_max_c"],
                    "utci_p90_c": aktiv_s_block["utci_p90_c"],
                    "tmrt_medel_c": aktiv_s_block["tmrt_medel_c"],
                    "tmrt_max_c": aktiv_s_block["tmrt_max_c"],
                    "stressklasser": aktiv_s_block["stressklasser"],
                    "utanfor_giltighetsomrade_pct": aktiv_s_block["utanfor_giltighetsomrade_pct"],
                    "fore": fore_s_block,
                    "efter": efter_s_block,
                    "png": step_lager["png"],
                    "png_fore": step_fore_lager["png"],
                    "lager": step_lager,
                    "lager_fore": step_fore_lager,
                    "geotiff": str(step_tif) if step_tif is not None else None,
                    "geotiff_url": step_lager["geotiff_url"],
                    "geotiff_fore": str(step_fore_tif) if step_fore_tif is not None else None,
                    "geotiff_fore_url": step_fore_lager["geotiff_url"],
                }
            )

        assert utci_dygn_medel_fore is not None
        assert tmrt_dygn_medel_fore is not None
        assert utci_dygn_max_fore is not None
        assert utci_timmar_stress_fore is not None
        utci_dygn_medel_aktiv = (
            utci_dygn_medel_efter if utci_dygn_medel_efter is not None else utci_dygn_medel_fore
        )
        tmrt_dygn_medel_aktiv = (
            tmrt_dygn_medel_efter if tmrt_dygn_medel_efter is not None else tmrt_dygn_medel_fore
        )
        tmrt_dygn_medel_stat = _sammanfatta_raster_stat(tmrt_dygn_medel_aktiv)
        medel_etikett = "Dagmedel UTCI (08–19)" if dynamisk_dygnsmeteo else "Dagmedel UTCI (09–18)"
        if dynamisk_dygnsmeteo:
            medel_lager = lager["utci_c_efter"] or lager["utci_c_fore"]
            medel_fore_lager = lager["utci_c_fore"]
            medel_tif_ut = utci_aktiv_tif
            medel_fore_tif_ut = utci_fore_tif
        else:
            medel_rastren_s = [np.asarray(utci_dygn_medel_fore, dtype=np.float32)]
            if utci_dygn_medel_efter is not None:
                medel_rastren_s.append(np.asarray(utci_dygn_medel_efter, dtype=np.float32))
            m_lo, m_hi = _utci_skala_for_kontrast("utci_c", medel_rastren_s, kontrast)
            medel_tak = (
                bygg_efter_win
                if (res_efter is not None and bygg_efter_win is not None)
                else bygg_fore_win
            )
            medel_tif_ut = (
                _atomisk_skriv_geotiff(
                    utci_tif_mapp / "utci_dygn_medel_c.tif",
                    utci_dygn_medel_aktiv,
                    utbredning=utbredning,
                    cell_m=cell_eff_m,
                )
                if utci_tif_mapp is not None
                else None
            )
            medel_lager = _rendera_varmestress_lager(
                omrade_id=omrade_id,
                roll="utci_c",
                typ="scenario" if res_efter is not None else "bas",
                lager_id=f"vs_{bas_tag}_utci_dygn_medel_c",
                raster_f64=utci_dygn_medel_aktiv,
                tak_mask_win=medel_tak,
                utbredning=utbredning,
                cell_m=cell_eff_m,
                lo=m_lo,
                hi=m_hi,
                kontrast=kontrast,
                lager_cache=lager_cache,
                geotiff_sokvag=medel_tif_ut,
                etikett_override=medel_etikett,
            )
            if res_efter is not None:
                medel_fore_tif_ut = (
                    _atomisk_skriv_geotiff(
                        utci_tif_mapp / "utci_dygn_medel_c_fore.tif",
                        utci_dygn_medel_fore,
                        utbredning=utbredning,
                        cell_m=cell_eff_m,
                    )
                    if utci_tif_mapp is not None
                    else None
                )
                medel_fore_lager = _rendera_varmestress_lager(
                    omrade_id=omrade_id,
                    roll="utci_c",
                    typ="bas",
                    lager_id=f"vs_{bas_tag}_utci_dygn_medel_c_fore",
                    raster_f64=utci_dygn_medel_fore,
                    tak_mask_win=bygg_fore_win,
                    utbredning=utbredning,
                    cell_m=cell_eff_m,
                    lo=m_lo,
                    hi=m_hi,
                    kontrast=kontrast,
                    lager_cache=lager_cache,
                    geotiff_sokvag=medel_fore_tif_ut,
                    etikett_override=medel_etikett,
                )
            else:
                medel_fore_tif_ut = medel_tif_ut
                medel_fore_lager = medel_lager
        assert medel_lager is not None and medel_fore_lager is not None
        medel_stat_fore = _sammanfatta_raster_stat(utci_dygn_medel_fore)
        medel_stat_aktiv = _sammanfatta_raster_stat(utci_dygn_medel_aktiv)
        medel_klasser_aktiv = _stressklasser_fran_utci_raster(utci_dygn_medel_aktiv)
        utci_dygn_medel_summary = {
            **medel_stat_aktiv,
            "stressklasser": medel_klasser_aktiv,
            "fore": medel_stat_fore,
            "efter": medel_stat_aktiv if utci_dygn_medel_efter is not None else None,
            "png": medel_lager["png"],
            "png_fore": medel_fore_lager["png"],
            "lager": medel_lager,
            "lager_fore": medel_fore_lager,
            "geotiff": str(medel_tif_ut) if medel_tif_ut is not None else None,
            "geotiff_url": medel_lager["geotiff_url"],
            "geotiff_fore": str(medel_fore_tif_ut) if medel_fore_tif_ut is not None else None,
            "geotiff_fore_url": medel_fore_lager["geotiff_url"],
        }

        utci_dygn_max_aktiv = (
            utci_dygn_max_efter if utci_dygn_max_efter is not None else utci_dygn_max_fore
        )
        max_tif = (
            _atomisk_skriv_geotiff(
                utci_tif_mapp / "utci_dygn_max_c.tif",
                utci_dygn_max_aktiv,
                utbredning=utbredning,
                cell_m=cell_eff_m,
            )
            if utci_tif_mapp is not None
            else None
        )
        max_tak = (
            bygg_efter_win
            if (res_efter is not None and bygg_efter_win is not None)
            else bygg_fore_win
        )
        max_etikett = "Dygnsmax UTCI (08–19)" if dynamisk_dygnsmeteo else "Dygnsmax UTCI (09–18)"
        if not dynamisk_dygnsmeteo:
            prim_max_aktiv = lager["utci_c_efter"] or lager["utci_c_fore"]
            prim_max_fore = lager["utci_c_fore"]
            assert prim_max_aktiv is not None and prim_max_fore is not None
            max_lager = {
                **prim_max_aktiv,
                "geotiff": str(max_tif) if max_tif is not None else prim_max_aktiv["geotiff"],
            }
            if res_efter is not None:
                max_fore_tif = (
                    _atomisk_skriv_geotiff(
                        utci_tif_mapp / "utci_dygn_max_c_fore.tif",
                        utci_dygn_max_fore,
                        utbredning=utbredning,
                        cell_m=cell_eff_m,
                    )
                    if utci_tif_mapp is not None
                    else None
                )
                max_fore_lager = {
                    **prim_max_fore,
                    "geotiff": (
                        str(max_fore_tif) if max_fore_tif is not None else prim_max_fore["geotiff"]
                    ),
                }
                geotiff_ut["utci_dygn_max_c_fore"] = (
                    str(max_fore_tif) if max_fore_tif is not None else None
                )
                geotiff_ut["utci_dygn_max_c_fore_url"] = max_fore_lager["geotiff_url"]
            else:
                max_fore_tif = max_tif
                max_fore_lager = max_lager
        else:
            max_lager = _rendera_varmestress_lager(
                omrade_id=omrade_id,
                roll="utci_c",
                typ="scenario" if res_efter is not None else "bas",
                lager_id=f"vs_{bas_tag}_utci_dygn_max_c",
                raster_f64=utci_dygn_max_aktiv,
                tak_mask_win=max_tak,
                utbredning=utbredning,
                cell_m=cell_eff_m,
                lo=utci_lo,
                hi=utci_hi,
                kontrast=kontrast,
                lager_cache=lager_cache,
                geotiff_sokvag=max_tif,
                etikett_override=max_etikett,
            )
            if res_efter is not None:
                max_fore_tif = (
                    _atomisk_skriv_geotiff(
                        utci_tif_mapp / "utci_dygn_max_c_fore.tif",
                        utci_dygn_max_fore,
                        utbredning=utbredning,
                        cell_m=cell_eff_m,
                    )
                    if utci_tif_mapp is not None
                    else None
                )
                max_fore_lager = _rendera_varmestress_lager(
                    omrade_id=omrade_id,
                    roll="utci_c",
                    typ="bas",
                    lager_id=f"vs_{bas_tag}_utci_dygn_max_c_fore",
                    raster_f64=utci_dygn_max_fore,
                    tak_mask_win=bygg_fore_win,
                    utbredning=utbredning,
                    cell_m=cell_eff_m,
                    lo=utci_lo,
                    hi=utci_hi,
                    kontrast=kontrast,
                    lager_cache=lager_cache,
                    geotiff_sokvag=max_fore_tif,
                    etikett_override=max_etikett,
                )
                geotiff_ut["utci_dygn_max_c_fore"] = (
                    str(max_fore_tif) if max_fore_tif is not None else None
                )
                geotiff_ut["utci_dygn_max_c_fore_url"] = max_fore_lager["geotiff_url"]
            else:
                max_fore_tif = max_tif
                max_fore_lager = max_lager
        max_stat_fore = _sammanfatta_raster_stat(utci_dygn_max_fore)
        max_stat_aktiv = _sammanfatta_raster_stat(utci_dygn_max_aktiv)
        max_klasser_aktiv = _stressklasser_fran_utci_raster(utci_dygn_max_aktiv)
        geotiff_ut["utci_dygn_max_c"] = str(max_tif) if max_tif is not None else None
        geotiff_ut["utci_dygn_max_c_url"] = max_lager["geotiff_url"]
        utci_dygn_max_summary = {
            **max_stat_aktiv,
            "stressklasser": max_klasser_aktiv,
            "fore": max_stat_fore,
            "efter": max_stat_aktiv if utci_dygn_max_efter is not None else None,
            "png": max_lager["png"],
            "png_fore": max_fore_lager["png"],
            "lager": max_lager,
            "lager_fore": max_fore_lager,
            "geotiff": str(max_tif) if max_tif is not None else None,
            "geotiff_url": max_lager["geotiff_url"],
            "geotiff_fore": str(max_fore_tif) if max_fore_tif is not None else None,
            "geotiff_fore_url": max_fore_lager["geotiff_url"],
        }

        # Timmar med värmestress över Brödes tröskel (32 °C stark, annars 26 °C måttlig)
        utci_timmar_aktiv = (
            utci_timmar_stress_efter
            if utci_timmar_stress_efter is not None
            else utci_timmar_stress_fore
        )
        tim_lo, tim_hi = 0.0, float(len(aktiva_int_timmar))
        troskel_etikett = "stark värmestress" if stress_troskel_c >= 32.0 else "måttlig värmestress"
        tim_etikett = f"Timmar > {stress_troskel_c:g} °C ({troskel_etikett})"
        tim_tif = (
            _atomisk_skriv_geotiff(
                utci_tif_mapp / "utci_timmar_stress.tif",
                utci_timmar_aktiv,
                utbredning=utbredning,
                cell_m=cell_eff_m,
            )
            if utci_tif_mapp is not None
            else None
        )
        tim_lager = _rendera_varmestress_lager(
            omrade_id=omrade_id,
            roll="utci_timmar_stress",
            typ="scenario" if res_efter is not None else "bas",
            lager_id=f"vs_{bas_tag}_utci_timmar_stress",
            raster_f64=utci_timmar_aktiv,
            tak_mask_win=max_tak,
            utbredning=utbredning,
            cell_m=cell_eff_m,
            lo=tim_lo,
            hi=tim_hi,
            kontrast=kontrast,
            lager_cache=lager_cache,
            geotiff_sokvag=tim_tif,
            etikett_override=tim_etikett,
        )
        if res_efter is not None:
            tim_fore_tif = (
                _atomisk_skriv_geotiff(
                    utci_tif_mapp / "utci_timmar_stress_fore.tif",
                    utci_timmar_stress_fore,
                    utbredning=utbredning,
                    cell_m=cell_eff_m,
                )
                if utci_tif_mapp is not None
                else None
            )
            tim_fore_lager = _rendera_varmestress_lager(
                omrade_id=omrade_id,
                roll="utci_timmar_stress",
                typ="bas",
                lager_id=f"vs_{bas_tag}_utci_timmar_stress_fore",
                raster_f64=utci_timmar_stress_fore,
                tak_mask_win=bygg_fore_win,
                utbredning=utbredning,
                cell_m=cell_eff_m,
                lo=tim_lo,
                hi=tim_hi,
                kontrast=kontrast,
                lager_cache=lager_cache,
                geotiff_sokvag=tim_fore_tif,
                etikett_override=tim_etikett,
            )
            geotiff_ut["utci_timmar_stress_fore"] = (
                str(tim_fore_tif) if tim_fore_tif is not None else None
            )
            geotiff_ut["utci_timmar_stress_fore_url"] = tim_fore_lager["geotiff_url"]
        else:
            tim_fore_tif = tim_tif
            tim_fore_lager = tim_lager
        tim_stat_fore = _sammanfatta_timmar_stat(utci_timmar_stress_fore)
        tim_stat_aktiv = _sammanfatta_timmar_stat(utci_timmar_aktiv)
        geotiff_ut["utci_timmar_stress"] = str(tim_tif) if tim_tif is not None else None
        geotiff_ut["utci_timmar_stress_url"] = tim_lager["geotiff_url"]
        utci_timmar_summary = {
            **tim_stat_aktiv,
            "troskel_c": float(stress_troskel_c),
            "troskel_etikett": troskel_etikett,
            "antal_timmar_totalt": len(aktiva_int_timmar),
            "fore": tim_stat_fore,
            "efter": tim_stat_aktiv if utci_timmar_stress_efter is not None else None,
            "png": tim_lager["png"],
            "png_fore": tim_fore_lager["png"],
            "lager": tim_lager,
            "lager_fore": tim_fore_lager,
            "geotiff": str(tim_tif) if tim_tif is not None else None,
            "geotiff_url": tim_lager["geotiff_url"],
            "geotiff_fore": str(tim_fore_tif) if tim_fore_tif is not None else None,
            "geotiff_fore_url": tim_fore_lager["geotiff_url"],
        }

        dygnsprofil_ut = {
            "datum": _DYGNSPROFIL_DATUM,
            "tidszon": "CEST",
            "timmar": list(_DYGNSPROFIL_TIMMAR_CEST),
            "integration_timmar": list(aktiva_int_timmar),
            "dynamisk_meteo": bool(dynamisk_dygnsmeteo),
            "steg": steg_lista,
            "utci_dygn_medel_c": utci_dygn_medel_summary,
            "utci_dygn_max_c": utci_dygn_max_summary,
            "utci_timmar_stress": utci_timmar_summary,
        }

    aktiv = efter_block if efter_block is not None else fore_block
    prim_dygn_summary = (
        utci_dygn_medel_summary
        if (dynamisk_dygnsmeteo and utci_dygn_medel_summary is not None)
        else utci_dygn_max_summary
    )
    varningar = [*forval_varningar, *varningar]
    parametrar_ut = {
        "t_luft_c": float(t_luft_c),
        "relativ_fuktighet_pct": float(relativ_fuktighet_pct),
        "vind_10m_m_s": float(vind_10m_m_s),
        "sol_direkt_w_m2": float(sol_direkt_w_m2),
        "sol_diffus_w_m2": float(sol_diffus_w_m2),
        "solhojd_grad": float(solhojd_grad),
        "solazimut_grad": float(solazimut_grad),
        "antal_riktningar": int(antal_riktningar),
        "kontrast": kontrast,
    }
    svar = {
        "format": FORMAT_VARMESTRESS_WEBB,
        "koordinatsystem": KOORDINATSYSTEM_EPSG,
        "omrade_id": omrade_id,
        "scenario": scenario,
        "forval": forval_id,
        "kontrast": kontrast,
        "horisont_kalla": horisont_kalla,
        "metodstatus": res_fore.metodstatus,
        "parametrar": parametrar_ut,
        "platsens_vader": platsens_vader_ut,
        "geometri": {
            "cellstorlek_m": float(cell_eff_m),
            "utbredning": utbredning.som_dict(),
            "svf_medel_fore": svf_medel_fore,
            "solbelyst_andel_fore_pct": sol_andel_fore_pct,
            "trad_andel_fore_pct": trad_andel_fore_pct,
            **geo_meta_efter,
        },
        "utci_medel_c": (
            prim_dygn_summary["medel_c"] if prim_dygn_summary is not None else aktiv["utci_medel_c"]
        ),
        "utci_min_c": (
            prim_dygn_summary["min_c"] if prim_dygn_summary is not None else aktiv["utci_min_c"]
        ),
        "utci_max_c": (
            prim_dygn_summary["max_c"] if prim_dygn_summary is not None else aktiv["utci_max_c"]
        ),
        "utci_p90_c": (
            prim_dygn_summary["p90_c"] if prim_dygn_summary is not None else aktiv["utci_p90_c"]
        ),
        "tmrt_medel_c": (
            tmrt_dygn_medel_stat["medel_c"]
            if (dynamisk_dygnsmeteo and tmrt_dygn_medel_stat is not None)
            else aktiv["tmrt_medel_c"]
        ),
        "tmrt_min_c": (
            tmrt_dygn_medel_stat["min_c"]
            if (dynamisk_dygnsmeteo and tmrt_dygn_medel_stat is not None)
            else aktiv["tmrt_min_c"]
        ),
        "tmrt_max_c": (
            tmrt_dygn_medel_stat["max_c"]
            if (dynamisk_dygnsmeteo and tmrt_dygn_medel_stat is not None)
            else aktiv["tmrt_max_c"]
        ),
        "tmrt_p90_c": (
            tmrt_dygn_medel_stat["p90_c"]
            if (dynamisk_dygnsmeteo and tmrt_dygn_medel_stat is not None)
            else aktiv["tmrt_p90_c"]
        ),
        "utanfor_giltighetsomrade_pct": aktiv["utanfor_giltighetsomrade_pct"],
        "stressklasser": (
            prim_dygn_summary["stressklasser"]
            if prim_dygn_summary is not None
            else aktiv["stressklasser"]
        ),
        "fore": fore_block,
        "efter": efter_block,
        "jamforelse": jfr_block,
        "dygnsprofil": dygnsprofil_ut,
        "utci_dygn_medel_c": utci_dygn_medel_summary,
        "utci_dygn_max_c": utci_dygn_max_summary,
        "utci_timmar_stress": utci_timmar_summary,
        "lager": lager,
        "geotiff": geotiff_ut,
        "osaker_data": {
            "saknar_hojd_celler": saknar_hojd_fore,
            "totalt_markceller": tot_mark_fore,
            "saknar_hojd_andel_pct": saknar_hojd_andel_pct,
            "buffert_saknar_hojd_celler": buffert_nan_antal,
        },
        "varningar": list(dict.fromkeys(varningar)),
    }
    if spara and pm_laddad is not None:
        from webb.analys_lagring import spara_utci_resultat

        spara_utci_resultat(
            pm_laddad,
            omrade_id=omrade_id,
            scenario=scenario,
            har_ritat=sc_pack is not None,
            forval=forval_id,
            parametrar=parametrar_ut,
            fore_dok=varmestress_till_dict(res_fore),
            efter_dok=varmestress_till_dict(res_efter) if res_efter is not None else None,
            jamforelse=jfr_block,
        )
    return svar


# ------------------------------------------------------------------ Väderlager & Luft-skisskedja


def max_luft_skiss_segment() -> int:
    """Fail-fast tak för antal vägsegment i Luft-skissanalys (`FLODEN_MAX_LUFT_SKISS_SEGMENT`)."""
    return _las_miljo_celltak(FLODEN_MAX_LUFT_SKISS_SEGMENT_ENV, STANDARD_MAX_LUFT_SKISS_SEGMENT)


def max_luft_skiss_timmar() -> int:
    """Fail-fast tak för antal timmar i NORTRIP-skisskörning (`FLODEN_MAX_LUFT_SKISS_TIMMAR`)."""
    return _las_miljo_celltak(FLODEN_MAX_LUFT_SKISS_TIMMAR_ENV, STANDARD_MAX_LUFT_SKISS_TIMMAR)


def _hitta_geografi_manifest(
    projekt_mapp: Path | str | None,
    *,
    geo_rot: Path | str | None = None,
    manifest_fil: Path | str | None = None,
) -> Path | None:
    """Löser upp geografins K46-`manifest.json` för en projektmapp (eller `None` om saknas)."""
    from geografi.modell import MANIFEST_NAMN, STANDARD_GEOROT, GeografiFel, tolka_ref, versionsmapp

    if manifest_fil is not None:
        mf = Path(manifest_fil)
        return mf if mf.is_file() else None
    if projekt_mapp is None:
        return None
    pm = Path(projekt_mapp)
    pfil = pm / "projekt.json"
    if not pfil.is_file():
        return None
    try:
        pdok = json.loads(pfil.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(pdok, Mapping):
        return None

    expl_mf = pdok.get("geografi_manifest")
    if isinstance(expl_mf, str) and expl_mf.strip():
        cand_mf = Path(expl_mf)
        if cand_mf.is_file():
            return cand_mf

    ref = pdok.get("geografi")
    if not isinstance(ref, str) or "@" not in ref:
        return None
    try:
        gid, ver = tolka_ref(ref)
    except GeografiFel:
        return None

    kandidater: list[Path] = []
    if geo_rot is not None:
        kandidater.append(Path(geo_rot))
    kandidater.append(pm.parent.parent / "geo")
    kandidater.append(Path(STANDARD_GEOROT))

    for rot in kandidater:
        cand = versionsmapp(rot, gid, ver) / MANIFEST_NAMN
        if cand.is_file():
            return cand
    return None


def _ladda_projekt_vader_lager(
    projekt_mapp: Path | str | None,
    *,
    geo_rot: Path | str | None = None,
    manifest_fil: Path | str | None = None,
) -> Any | None:
    from geografi.modell import GeografiFel
    from geografi.vader_lager import las_vader_lager

    mf = _hitta_geografi_manifest(projekt_mapp, geo_rot=geo_rot, manifest_fil=manifest_fil)
    if mf is None:
        return None
    try:
        return las_vader_lager(mf)
    except GeografiFel as exc:
        raise FlodenWebbFel(f"Geografins väderlager är ogiltigt: {exc}", status_kod=409) from exc


def hamta_projekt_vader_luft(
    projekt_mapp: Path | str | None,
    *,
    geo_rot: Path | str | None = None,
    manifest_fil: Path | str | None = None,
) -> dict[str, Any]:
    """Läser SHA-256-verifierat `lager.vader_luft` för ett projekt (vindros, UTCI-förval, bakgrund).

    Returnerar alltid ett deterministiskt JSON-objekt utan påhittade värden. Saknar projektet
    eller dess geografi `lager.vader_luft` returneras `har_vader_luft = False`.
    """
    vl = _ladda_projekt_vader_lager(projekt_mapp, geo_rot=geo_rot, manifest_fil=manifest_fil)
    if vl is None:
        return {
            "format": FORMAT_VADER_LUFT_WEBB,
            "har_vader_luft": False,
            "geografi": None,
            "manifest_sha256": None,
            "lager_sha256": None,
            "station": None,
            "kalla_text": None,
            "kalla": None,
            "licens": None,
            "vindros": None,
            "utci_forval": None,
            "bakgrund_luft": None,
            "har_vader_timserie": False,
            "varningar": [
                "Projektets geografi saknar SMHI-väderlagret (lager.vader_luft). "
                "Vindros, platsens värmebölja och bakgrundsluft saknas."
            ],
        }

    return {
        "format": FORMAT_VADER_LUFT_WEBB,
        "har_vader_luft": True,
        "geografi": vl.ref,
        "manifest_sha256": vl.manifest_sha256,
        "lager_sha256": vl.lager_sha256,
        "station": {
            "id": vl.station_id,
            "namn": vl.station_namn,
            "avstand_km": vl.station_avstand_km,
            "ar": vl.ar,
        },
        "kalla_text": vl.kalla_text_kort(),
        "kalla": vl.kalla,
        "licens": vl.licens,
        "vindros": vl.vindros,
        "utci_forval": vl.utci_forval(),
        "bakgrund_luft": vl.bakgrund_luft,
        "har_vader_timserie": vl.har_vader_timserie,
        "varningar": list(vl.varningar),
    }


def _langd_fran_segment_dict(seg: Mapping[str, Any], ctx: str) -> float:
    raw_l = seg.get("langd_m")
    if raw_l is not None and raw_l != "":
        return _tolka_andligt_tal(seg, "langd_m", 0.0, min_v=0.0, strikt_min=True)
    koord = seg.get("koordinater")
    if isinstance(koord, Sequence) and not isinstance(koord, str | bytes) and len(koord) >= 2:
        tot = 0.0
        prev: tuple[float, float] | None = None
        for pt in koord:
            if (
                not isinstance(pt, Sequence)
                or isinstance(pt, str | bytes)
                or len(pt) < 2
                or isinstance(pt[0], bool)
                or isinstance(pt[1], bool)
            ):
                raise FlodenWebbFel(f"{ctx}: ogiltig koordinat i 'koordinater'.", status_kod=400)
            try:
                e_v, n_v = float(pt[0]), float(pt[1])
            except (TypeError, ValueError, OverflowError) as exc:
                raise FlodenWebbFel(
                    f"{ctx}: ogiltig koordinat i 'koordinater'.", status_kod=400
                ) from exc
            if not (math.isfinite(e_v) and math.isfinite(n_v)):
                raise FlodenWebbFel(f"{ctx}: koordinat måste vara ändlig.", status_kod=400)
            if prev is not None:
                tot += math.hypot(e_v - prev[0], n_v - prev[1])
            prev = (e_v, n_v)
        if not math.isfinite(tot):
            raise FlodenWebbFel(
                f"{ctx}: vägsegmentets koordinatavstånd är för stort.", status_kod=400
            )
        if tot > 0.0:
            return tot
    raise FlodenWebbFel(
        f"{ctx}: ange antingen 'langd_m' (> 0) eller 'koordinater' i EPSG:3011.",
        status_kod=400,
    )


def _extrahera_vindros_param(vindros: Mapping[str, Any]) -> dict[str, Any]:
    sektorer = vindros.get("sektorer")
    if (
        not isinstance(sektorer, Sequence)
        or isinstance(sektorer, str | bytes)
        or len(sektorer) != 16
    ):
        raise FlodenWebbFel("Ogiltig vindros: exakt 16 sektorer krävs.", status_kod=400)
    if vindros.get("medelvind_m_s") in (None, ""):
        raise FlodenWebbFel("Vindros saknar ändligt fält 'medelvind_m_s'.", status_kod=400)
    medelvind = _tolka_andligt_tal(vindros, "medelvind_m_s", 0.0, min_v=0.0, strikt_min=True)

    p95_ra = vindros.get("p95_vind_m_s")
    p95 = (
        _tolka_andligt_tal(vindros, "p95_vind_m_s", 0.0, min_v=0.0)
        if p95_ra not in (None, "")
        else None
    )
    svag_ra = vindros.get("andel_svag_vind_pct")
    svag_pct = (
        _tolka_andligt_tal(vindros, "andel_svag_vind_pct", 0.0, min_v=0.0)
        if svag_ra not in (None, "")
        else 0.0
    )

    # Harmoniskt viktad effektiv vindhastighet över 16 sektorer (ger fysisk vikt åt låg vind).
    sum_w = 0.0
    sum_w_inv_u = 0.0
    dom_namn = None
    dom_pct = -1.0
    for idx, s in enumerate(sektorer):
        if not isinstance(s, Mapping):
            raise FlodenWebbFel(
                f"Ogiltig vindros: sektor[{idx}] måste vara ett JSON-objekt.", status_kod=400
            )
        andel_ra = s.get("andel_pct")
        andel = (
            _tolka_andligt_tal(s, "andel_pct", 0.0, min_v=0.0)
            if andel_ra not in (None, "")
            else 0.0
        )
        if andel > dom_pct:
            dom_pct = andel
            dom_namn = str(s.get("namn", ""))
        u_s = s.get("medelvind_m_s")
        if u_s not in (None, ""):
            u_val = _tolka_andligt_tal(s, "medelvind_m_s", 0.0, min_v=0.0)
            if andel > 0.0 and u_val > 0.0:
                sum_w += andel
                sum_w_inv_u += andel / max(u_val, 1.0)
    if svag_pct > 0.0:
        sum_w += svag_pct
        sum_w_inv_u += svag_pct / 1.0

    eff_vind = (sum_w / sum_w_inv_u) if sum_w > 0.0 and sum_w_inv_u > 0.0 else max(medelvind, 1.0)
    # Lågvindsfaktor för höga dygn (90,4-percentil dygn) ur svagvindandel och effektiv vind.
    lag_bas = 0.55 * medelvind + 0.45 * (1.0 - min(svag_pct, 50.0) / 100.0)
    lag_vind = max(1.0, min(eff_vind, lag_bas))
    return {
        "station_id": vindros.get("station_id"),
        "station_namn": vindros.get("station_namn"),
        "ar": vindros.get("ar"),
        "medelvind_m_s": round(medelvind, 3),
        "p95_vind_m_s": round(p95, 3) if p95 is not None else None,
        "andel_svag_vind_pct": round(svag_pct, 2),
        "dominerande_sektor": dom_namn,
        "dominerande_sektor_pct": round(dom_pct, 2) if dom_pct >= 0.0 else None,
        "effektiv_vind_m_s": round(eff_vind, 3),
        "dygn_lagvind_m_s": round(lag_vind, 3),
    }


def _las_bakgrund_varde(
    expl: Mapping[str, Any] | None,
    lager_bakg: Mapping[str, Any] | None,
    amne: str,
    expl_nyckel: str,
    stat_nyckel: str = "arsmedel_ug_m3",
) -> tuple[float | None, str | None]:
    if expl is not None and expl.get(expl_nyckel) not in (None, ""):
        val = _tolka_andligt_tal(expl, expl_nyckel, 0.0, min_v=0.0)
        return val, "explicit"
    if isinstance(lager_bakg, Mapping) and lager_bakg.get("tillganglig"):
        amnen = lager_bakg.get("amnen")
        if isinstance(amnen, Mapping):
            post = amnen.get(amne)
            if isinstance(post, Mapping):
                ra = post.get(stat_nyckel)
                if (
                    isinstance(ra, int | float)
                    and not isinstance(ra, bool)
                    and math.isfinite(float(ra))
                    and float(ra) >= 0.0
                ):
                    kalla_lbl = str(
                        lager_bakg.get("station_namn")
                        or lager_bakg.get("kalla")
                        or "lager.vader_luft"
                    )
                    return float(ra), kalla_lbl
    return None, None


_LUFT_SKISS_MIN_AVSTAND_M: Final[float] = 2.0
"""Minsta avstånd mellan väg och mottagare i luftskissen (samma som för `avstand_m`)."""


def _luft_skiss_mottagarpunkter(
    koordinater: Sequence[Sequence[float]], avstand_m: float
) -> list[tuple[float, float]]:
    """Två mottagarpunkter, `avstand_m` på var sida om vägbitens mittpunkt (mätt längs linjen),
    vinkelrätt mot den del av linjen där mittpunkten ligger. Tom lista om linjen saknar längd."""
    delar: list[tuple[float, float, float, float, float]] = []
    for (x0, y0), (x1, y1) in itertools.pairwise((float(p[0]), float(p[1])) for p in koordinater):
        langd = math.hypot(x1 - x0, y1 - y0)
        if langd > 0.0:
            delar.append((x0, y0, x1, y1, langd))
    if not delar:
        return []
    kvar = 0.5 * sum(d[4] for d in delar)
    for x0, y0, x1, y1, langd in delar:
        if kvar <= langd or (x0, y0, x1, y1, langd) == delar[-1]:
            andel = min(1.0, kvar / langd)
            mx, my = x0 + andel * (x1 - x0), y0 + andel * (y1 - y0)
            nx, ny = -(y1 - y0) / langd, (x1 - x0) / langd
            return [
                (mx + avstand_m * nx, my + avstand_m * ny),
                (mx - avstand_m * nx, my - avstand_m * ny),
            ]
        kvar -= langd
    return []  # pragma: no cover - nås inte


def _luft_skiss_vinkelvikter(
    mottagare: tuple[float, float], koordinater: Sequence[Sequence[float]]
) -> list[tuple[float, float]]:
    """(vikt, vinkelrätt avstånd i m) per rak del av en vägbit sett från mottagaren.

    Vikten är vinkeln delen upptar sett från mottagaren delad med π (ändlig linjekälla): 1 för en
    oändlig rak väg. Avståndet är det vinkelräta avståndet till delens linje, som i formeln för en
    oändlig linje. Delarna av en rak gata som är uppdelad i bitar har samma avstånd och vinklar som
    summerar till den hela gatans, så gatan räknas en gång oavsett uppdelning."""
    rx, ry = mottagare
    ut: list[tuple[float, float]] = []
    for (x0, y0), (x1, y1) in itertools.pairwise((float(p[0]), float(p[1])) for p in koordinater):
        dx, dy = x1 - x0, y1 - y0
        langd = math.hypot(dx, dy)
        if langd <= 0.0:
            continue
        ax, ay = x0 - rx, y0 - ry
        bx, by = x1 - rx, y1 - ry
        vinkel = math.atan2(abs(ax * by - ay * bx), ax * bx + ay * by)
        h = abs(ax * dy - ay * dx) / langd
        ut.append((vinkel / math.pi, h))
    return ut


def kor_luft_skiss_analys(
    projekt_mapp: Path | str | None,
    kropp: Mapping[str, Any],
    *,
    geo_rot: Path | str | None = None,
    manifest_fil: Path | str | None = None,
    spara: bool = False,
) -> dict[str, Any]:
    """Deterministisk Luft-skissanalys som kopplar väglänkar, SMHI-vindros, bakgrund och emission.

    Följer val 3A och `AGENTS.md`:
    - `0` påhittade värden: saknad ÅDT/hastighet/tung %, saknad vindros eller saknad emissionskälla
      (utan uttryckligt `anvand_skiss_schablon=True`) ger alltid tydligt 400-fel.
    - Kör riktig NORTRIP (`luft.emission.berakna_emission`) när timvis väderserie finns och
      fotostationär `NO₂`-kemi (`luft.kemi.no2_fotostationar`) när urban `NO₂`+`O₃`-bakgrund finns.
    - Respekterar CX23-tak (`max_luft_skiss_segment`, `max_luft_skiss_timmar`).
    - Märker alltid resultatet `metodstatus = "skiss"`.
    """
    from data_inlasning.smhi_luft_strang import SmhiLuftStrangFel, las_vaderserie_csv
    from luft.emission import Trafikprofil, Vagavsnitt, berakna_emission, testparametrar
    from luft.kemi import no2_fotostationar
    from luft.skiss_emissionsfaktorer import hamta_emissionsfaktorer
    from luft.typer import LuftFel

    if not isinstance(kropp, Mapping):
        raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.", status_kod=400)

    # 1. Validera vägsegment (aldrig påhittad trafikdata, strikt CX23-tak).
    ra_seg = kropp.get("vagsegment")
    if not isinstance(ra_seg, list) or len(ra_seg) == 0:
        raise FlodenWebbFel(
            "Obligatoriskt fält 'vagsegment' saknas eller är tomt — Floden hittar aldrig "
            "på trafikdata.",
            status_kod=400,
        )
    max_seg = max_luft_skiss_segment()
    if len(ra_seg) > max_seg:
        raise FlodenWebbFel(
            f"Antal vägsegment ({len(ra_seg)}) överstiger serverns gräns på {max_seg} "
            f"({FLODEN_MAX_LUFT_SKISS_SEGMENT_ENV}).",
            status_kod=400,
        )

    segment_lista: list[dict[str, Any]] = []
    sedda_id: set[str] = set()
    for idx, post in enumerate(ra_seg):
        ctx = f"vagsegment[{idx}]"
        if not isinstance(post, Mapping):
            raise FlodenWebbFel(f"{ctx} måste vara ett JSON-objekt.", status_kod=400)
        seg_id = str(post.get("id") or post.get("lank_id") or f"vag_{idx + 1}").strip()
        if not seg_id or seg_id in sedda_id:
            raise FlodenWebbFel(f"{ctx}: unikt icke-tomt segment-id krävs.", status_kod=400)
        sedda_id.add(seg_id)

        if post.get("adt_fordon_dygn") is None or post.get("adt_fordon_dygn") == "":
            raise FlodenWebbFel(
                f"{ctx} ('{seg_id}'): ÅDT ('adt_fordon_dygn') saknas — Floden hittar aldrig "
                "på ÅDT.",
                status_kod=400,
            )
        if post.get("hastighet_km_h") is None or post.get("hastighet_km_h") == "":
            raise FlodenWebbFel(
                f"{ctx} ('{seg_id}'): skyltad hastighet ('hastighet_km_h') saknas.",
                status_kod=400,
            )
        adt = _tolka_andligt_tal(post, "adt_fordon_dygn", 0.0, min_v=0.0, max_v=500_000.0)
        hast = _tolka_andligt_tal(post, "hastighet_km_h", 0.0, min_v=5.0, max_v=130.0)
        if post.get("andel_tung_pct") not in (None, ""):
            tung_pct = _tolka_andligt_tal(post, "andel_tung_pct", 0.0, min_v=0.0, max_v=100.0)
        elif post.get("andel_tung") not in (None, ""):
            tung_pct = 100.0 * _tolka_andligt_tal(post, "andel_tung", 0.0, min_v=0.0, max_v=1.0)
        else:
            raise FlodenWebbFel(
                f"{ctx} ('{seg_id}'): tung andel ('andel_tung_pct') saknas.",
                status_kod=400,
            )
        langd_m = _langd_fran_segment_dict(post, ctx)
        korfalt = _tolka_heltal(post, "antal_korfalt", 2, min_v=1, max_v=12)
        vagbredd_m = _tolka_andligt_tal(
            post, "vagbredd_m", float(korfalt) * 3.5, min_v=2.0, max_v=60.0
        )
        avstand_m = _tolka_andligt_tal(post, "avstand_m", 10.0, min_v=2.0, max_v=500.0)
        gaturum_kvot = _tolka_andligt_tal(post, "gaturum_kvot", 0.5, min_v=0.0, max_v=4.0)
        dubb_l = _tolka_andligt_tal(post, "andel_dubbdack_latt", 0.0, min_v=0.0, max_v=1.0)
        dubb_t = _tolka_andligt_tal(post, "andel_dubbdack_tung", 0.0, min_v=0.0, max_v=1.0)

        koordinater_ut: list[list[float]] | None = None
        ra_koord = post.get("koordinater")
        if isinstance(ra_koord, Sequence) and not isinstance(ra_koord, str | bytes):
            punkter: list[list[float]] = []
            for p in ra_koord:
                if (
                    isinstance(p, Sequence)
                    and not isinstance(p, str | bytes)
                    and len(p) >= 2
                    and isinstance(p[0], int | float)
                    and not isinstance(p[0], bool)
                    and isinstance(p[1], int | float)
                    and not isinstance(p[1], bool)
                ):
                    try:
                        e_k, n_k = float(p[0]), float(p[1])
                    except OverflowError as exc:
                        raise FlodenWebbFel(
                            f"{ctx}: koordinat är för stor för att vara ett ändligt tal.",
                            status_kod=400,
                        ) from exc
                    if not (math.isfinite(e_k) and math.isfinite(n_k)):
                        raise FlodenWebbFel(f"{ctx}: koordinat måste vara ändlig.", status_kod=400)
                    punkter.append([e_k, n_k])
            if len(punkter) >= 2:
                koordinater_ut = punkter

        segment_lista.append(
            {
                "id": seg_id,
                "gatunamn": str(post.get("gatunamn") or seg_id),
                "langd_m": langd_m,
                "adt_fordon_dygn": adt,
                "hastighet_km_h": hast,
                "andel_tung_pct": tung_pct,
                "andel_tung": tung_pct / 100.0,
                "antal_korfalt": korfalt,
                "vagbredd_m": vagbredd_m,
                "avstand_m": avstand_m,
                "gaturum_kvot": gaturum_kvot,
                "andel_dubbdack_latt": dubb_l,
                "andel_dubbdack_tung": dubb_t,
                "koordinater": koordinater_ut,
            }
        )

    # 2. Ladda emissionsfaktorer (val 3A: lokal CSV/TOML eller aktivt skiss-schablonval).
    anvand_schablon = kropp.get("anvand_skiss_schablon") is True
    ef_fil = kropp.get("emissionsfaktorer_fil")
    ef_csv = kropp.get("emissionsfaktorer_csv")
    ef_toml = kropp.get("emissionsfaktorer_toml")
    ef_sha = kropp.get("emissionsfaktorer_sha256")
    try:
        ef_tabell = hamta_emissionsfaktorer(
            fil=str(ef_fil) if isinstance(ef_fil, str) and ef_fil.strip() else None,
            csv_text=str(ef_csv) if isinstance(ef_csv, str) and ef_csv.strip() else None,
            toml_text=str(ef_toml) if isinstance(ef_toml, str) and ef_toml.strip() else None,
            forvantad_sha256=str(ef_sha) if isinstance(ef_sha, str) and ef_sha.strip() else None,
            anvand_skiss_schablon=anvand_schablon,
        )
    except LuftFel as exc:
        raise FlodenWebbFel(str(exc), status_kod=400) from exc

    # 3. Ladda väderlager (`lager.vader_luft`) eller explicit vindros.
    vl = _ladda_projekt_vader_lager(projekt_mapp, geo_rot=geo_rot, manifest_fil=manifest_fil)
    vindros_obj: Mapping[str, Any] | None = None
    if "vindros" in kropp and kropp["vindros"] is not None:
        if not isinstance(kropp["vindros"], Mapping):
            raise FlodenWebbFel("Fältet 'vindros' måste vara ett JSON-objekt.", status_kod=400)
        vindros_obj = kropp["vindros"]
    elif vl is not None:
        vindros_obj = vl.vindros
    if vindros_obj is None:
        raise FlodenWebbFel(
            "SMHI-vindros saknas (varken lager.vader_luft i projektets geografi eller explicit "
            "'vindros' angiven) — Floden hittar aldrig på väderdata.",
            status_kod=400,
        )
    vind_param = _extrahera_vindros_param(vindros_obj)

    varningar: list[str] = [
        "Metodstatus: skiss. Tidig planeringsuppskattning baserad på linjekällespridning, "
        "SMHI-vindros och valda emissionsfaktorer; ersätter inte 3D-CFD/LES eller MKN-prövning."
    ]
    if ef_tabell.ar_schablon and ef_tabell.varning:
        varningar.append(ef_tabell.varning)

    # 4. Valfri timvis NORTRIP-körning för PM10-vägdamm om timserie finns.
    timserie_ra: str | None = None
    if isinstance(kropp.get("vader_timserie_csv"), str) and kropp["vader_timserie_csv"].strip():
        timserie_ra = kropp["vader_timserie_csv"]
    elif vl is not None and vl.har_vader_timserie:
        timserie_ra = vl.las_vader_timserie_csv()

    nortrip_per_seg: dict[str, dict[str, Any]] = {}
    nortrip_kord = False
    nortrip_antal_timmar = 0
    if timserie_ra is not None:
        try:
            vader_serie = las_vaderserie_csv(timserie_ra)
        except (SmhiLuftStrangFel, LuftFel, ValueError) as exc:
            raise FlodenWebbFel(
                f"Ogiltig vädertimserie för NORTRIP: {exc}", status_kod=400
            ) from exc
        max_tim = max_luft_skiss_timmar()
        if vader_serie.antal_timmar > max_tim:
            raise FlodenWebbFel(
                f"Vädertimserien har {vader_serie.antal_timmar} timmar, vilket överstiger gränsen "
                f"på {max_tim} timmar ({FLODEN_MAX_LUFT_SKISS_TIMMAR_ENV}).",
                status_kod=400,
            )
        # Kör NORTRIP med tabellens genomsnittliga avgasfaktorer + referensparametrar för vägdamm.
        ef_l_ref = ef_tabell.hamta_faktor("latt", segment_lista[0]["hastighet_km_h"])
        ef_t_ref = ef_tabell.hamta_faktor("tung", segment_lista[0]["hastighet_km_h"])
        nortrip_param = replace(
            testparametrar(),
            nox_latt_g_km=ef_l_ref.nox_g_km,
            nox_tung_g_km=ef_t_ref.nox_g_km,
            pm_avgas_latt_g_km=ef_l_ref.pm10_avgas_g_km,
            pm_avgas_tung_g_km=ef_t_ref.pm10_avgas_g_km,
            ar_testvarde=True,
        )
        vag_obj = [
            Vagavsnitt(
                id=s["id"],
                langd_m=s["langd_m"],
                adt_fordon_dygn=s["adt_fordon_dygn"],
                andel_tung=s["andel_tung"],
                andel_dubbdack_latt=s["andel_dubbdack_latt"],
                andel_dubbdack_tung=s["andel_dubbdack_tung"],
                hastighet_km_h=s["hastighet_km_h"],
                antal_korfalt=s["antal_korfalt"],
                vagbredd_m=s["vagbredd_m"],
            )
            for s in segment_lista
        ]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            em_res = berakna_emission(vag_obj, vader_serie, Trafikprofil.jamn(), nortrip_param)
        sam_em = em_res.sammanfattning()
        nortrip_kord = True
        nortrip_antal_timmar = em_res.antal_timmar
        for rad_av in sam_em["avsnitt"]:
            nortrip_per_seg[str(rad_av["id"])] = rad_av
        varningar.append(
            f"NORTRIP-vägdamm kördes timvis över {nortrip_antal_timmar} timmar med "
            "referensparametrar (v12) för vägslitage/fukt (metodstatus: skiss)."
        )
    else:
        varningar.append(
            "Timvis SMHI-väderserie saknas: PM10-slitage beräknas från "
            "emissionsfaktortabellen utan timvis NORTRIP-vägfuktmodell."
        )

    # 5. Deterministisk utsläpps- och linjekällespridning per segment.
    u_eff = float(vind_param["effektiv_vind_m_s"])
    u_lag = float(vind_param["dygn_lagvind_m_s"])
    dygn_faktor = u_eff / max(u_lag, 0.5)
    sqrt_2_pi = math.sqrt(2.0 / math.pi)

    per_segment_ut: list[dict[str, Any]] = []
    kallor: list[dict[str, Any]] = []

    def _sprid_ug_m3_per_g_m_s(d_m: float, canyon_faktor: float) -> float:
        """Gaussisk linjekälleskiss för en oändlig linje vinkelrätt mot vinden på avståndet `d_m`
        (neutral klass D + initial trafikblandning + gaturumsfaktor), µg/m³ per g/(m·s)."""
        d_m = max(d_m, _LUFT_SKISS_MIN_AVSTAND_M)
        sigma_z_d = 0.06 * d_m / math.sqrt(1.0 + 0.0015 * d_m)
        sigma_z_eff = math.hypot(1.5, sigma_z_d)
        return canyon_faktor * sqrt_2_pi / (u_eff * sigma_z_eff) * 1.0e6

    for seg in segment_lista:
        ef_l = ef_tabell.hamta_faktor("latt", seg["hastighet_km_h"])
        ef_t = ef_tabell.hamta_faktor("tung", seg["hastighet_km_h"])
        f_t = seg["andel_tung"]
        f_l = 1.0 - f_t
        fordon_per_s = seg["adt_fordon_dygn"] / 86_400.0

        ef_nox_g_km = f_l * ef_l.nox_g_km + f_t * ef_t.nox_g_km
        ef_pm10_avgas_g_km = f_l * ef_l.pm10_avgas_g_km + f_t * ef_t.pm10_avgas_g_km
        ef_pm10_slitage_g_km = f_l * ef_l.pm10_slitage_g_km + f_t * ef_t.pm10_slitage_g_km
        q_nox_g_m_s = fordon_per_s * ef_nox_g_km / 1000.0

        nt_post = nortrip_per_seg.get(seg["id"])
        if nt_post is not None:
            q_pm10_g_m_s = float(nt_post["arsmedel_pm10_g_m_s"])
            pm10_kalla = "nortrip_timvis"
        else:
            q_pm10_g_m_s = fordon_per_s * (ef_pm10_avgas_g_km + ef_pm10_slitage_g_km) / 1000.0
            pm10_kalla = "emissionsfaktortabell"

        # Direkt NO2-andel viktad på NOx-bidraget från lätta respektive tunga fordon.
        nox_l = f_l * ef_l.nox_g_km
        nox_t = f_t * ef_t.nox_g_km
        direkt_no2 = (
            (nox_l * ef_l.direkt_no2_andel + nox_t * ef_t.direkt_no2_andel) / (nox_l + nox_t)
            if (nox_l + nox_t) > 0.0
            else 0.0
        )

        d_m = seg["avstand_m"]
        seg_rad: dict[str, Any] = {
            "id": seg["id"],
            "gatunamn": seg["gatunamn"],
            "langd_m": round(seg["langd_m"], 2),
            "adt_fordon_dygn": round(seg["adt_fordon_dygn"], 1),
            "hastighet_km_h": round(seg["hastighet_km_h"], 1),
            "andel_tung_pct": round(seg["andel_tung_pct"], 2),
            "avstand_m": round(d_m, 1),
            "emission_nox_g_m_s": round(q_nox_g_m_s, 8),
            "emission_pm10_g_m_s": round(q_pm10_g_m_s, 8),
            "pm10_berakning": pm10_kalla,
            "direkt_no2_andel": round(direkt_no2, 4),
        }
        if seg.get("koordinater") is not None:
            seg_rad["koordinater"] = seg["koordinater"]
        if nt_post is not None:
            seg_rad["nortrip"] = {
                "andel_uppvirvling_pm10": round(float(nt_post["andel_uppvirvling_pm10"]), 4),
                "andel_vata_timmar": round(float(nt_post["andel_vata_timmar"]), 4),
                "utslapp_pm10_kg_ar": round(float(nt_post["utslapp_pm10_kg_ar"]), 3),
            }
        per_segment_ut.append(seg_rad)
        kallor.append(
            {
                "q_nox": q_nox_g_m_s,
                "q_pm10": q_pm10_g_m_s,
                "direkt_no2": direkt_no2,
                "canyon": 1.0 + seg["gaturum_kvot"],
                "avstand_m": d_m,
                "koordinater": seg.get("koordinater"),
            }
        )

    # Halten räknas i mottagarpunkter, inte genom att lägga ihop vägbitarnas egna närhalter.
    # Vägbitar med koordinater får en mottagare på var sida, `avstand_m` från mittpunkten, och
    # bidrar där med andelen (vinkeln vägbiten upptar sett från mottagaren) / π av halten från en
    # oändlig linje på bitens vinkelräta avstånd. En gata som är uppdelad i flera bitar räknas
    # därmed en gång. Vägbitar utan koordinater ligger per definition `avstand_m` från en gemensam
    # mottagare och bidrar med hela linjehalten (samma som tidigare).
    def _bidrag(kalla: Mapping[str, Any], mottagare: tuple[float, float] | None) -> float:
        """Spridningsfaktor (µg/m³ per g/(m·s)) för källan i mottagaren."""
        koord = kalla["koordinater"]
        if koord is None or mottagare is None:
            return _sprid_ug_m3_per_g_m_s(kalla["avstand_m"], kalla["canyon"])
        return sum(
            vikt * _sprid_ug_m3_per_g_m_s(h_m, kalla["canyon"])
            for vikt, h_m in _luft_skiss_vinkelvikter(mottagare, koord)
        )

    geometriska = [i for i, k in enumerate(kallor) if k["koordinater"] is not None]
    mottagare_lista: list[tuple[tuple[float, float] | None, int | None]] = []
    for i in geometriska:
        for punkt in _luft_skiss_mottagarpunkter(kallor[i]["koordinater"], kallor[i]["avstand_m"]):
            mottagare_lista.append((punkt, i))
    if not mottagare_lista:
        mottagare_lista.append((None, None))
    if geometriska and len(geometriska) < len(kallor):
        varningar.append(
            "Vissa vägsegment saknar koordinater: de räknas som liggande 'avstand_m' från varje "
            "mottagarpunkt och läggs till fullt, vilket kan överskatta halten."
        )

    # (faktor_per_kalla) per mottagare; dygn skalas linjärt med `dygn_faktor`.
    faktorer = [[_bidrag(k, punkt) for k in kallor] for punkt, _ in mottagare_lista]

    def _summa(fakt: Sequence[float]) -> tuple[float, float, float]:
        nox = sum(f * k["q_nox"] for f, k in zip(fakt, kallor, strict=True))
        pm10 = sum(f * k["q_pm10"] for f, k in zip(fakt, kallor, strict=True))
        no2_num = sum(f * k["q_nox"] * k["direkt_no2"] for f, k in zip(fakt, kallor, strict=True))
        return nox, pm10, no2_num

    summor = [_summa(f) for f in faktorer]
    # Mest utsatt mottagare: högst NOx-tillskott (första vid lika, deterministiskt).
    val = max(range(len(summor)), key=lambda m: (summor[m][0], -m))
    tot_nox_tillskott_ar, tot_pm10_tillskott_ar, viktad_no2_andel_num = summor[val]
    tot_nox_tillskott_dygn = tot_nox_tillskott_ar * dygn_faktor
    tot_pm10_tillskott_dygn = tot_pm10_tillskott_ar * dygn_faktor

    for seg_rad, kalla, f in zip(per_segment_ut, kallor, faktorer[val], strict=True):
        c_nox_ar = f * kalla["q_nox"]
        c_pm10_ar = f * kalla["q_pm10"]
        seg_rad["lokalt_tillskott_nox_arsmedel_ug_m3"] = round(c_nox_ar, 3)
        seg_rad["lokalt_tillskott_nox_dygn_ug_m3"] = round(c_nox_ar * dygn_faktor, 3)
        seg_rad["lokalt_tillskott_pm10_arsmedel_ug_m3"] = round(c_pm10_ar, 3)
        seg_rad["lokalt_tillskott_pm10_dygn_ug_m3"] = round(c_pm10_ar * dygn_faktor, 3)

    # Halten vid varje vägbit (dess mest utsatta egna mottagare) för kartan.
    vid_segment: dict[int, tuple[float, float, float]] = {}
    for m, (_, agare) in enumerate(mottagare_lista):
        if agare is None:
            continue
        if agare not in vid_segment or summor[m][0] > vid_segment[agare][0]:
            vid_segment[agare] = summor[m]

    val_punkt, val_agare = mottagare_lista[val]
    if val_punkt is None:
        mottagare_ut: dict[str, Any] = {
            "metod": "gemensam_mottagare",
            "x": None,
            "y": None,
            "segment_id": None,
            "beskrivning": (
                "Alla vägsegment ligger sitt angivna avstånd (avstand_m) från en gemensam "
                "mottagare; bidragen läggs ihop."
            ),
        }
    else:
        mottagare_ut = {
            "metod": "vinkelviktad_linjekalla",
            "x": round(val_punkt[0], 2),
            "y": round(val_punkt[1], 2),
            "segment_id": per_segment_ut[val_agare]["id"] if val_agare is not None else None,
            "antal_provade": len(mottagare_lista),
            "beskrivning": (
                "Totalen gäller den av de prövade mottagarpunkterna (avstand_m från varje "
                "vägbits mittpunkt, båda sidor) som får högst NOx-tillskott. Varje vägbit bidrar "
                "med den vinkel den upptar sett från punkten, så en uppdelad gata räknas en gång."
            ),
        }

    eff_direkt_no2 = (
        viktad_no2_andel_num / tot_nox_tillskott_ar if tot_nox_tillskott_ar > 0.0 else 0.0
    )

    # 6. Koppla urban bakgrundshalt (explicit eller från lager.vader_luft — aldrig påhittad!).
    expl_bakg = kropp.get("bakgrund") if isinstance(kropp.get("bakgrund"), Mapping) else None
    lager_bakg = vl.bakgrund_luft if vl is not None else None
    no2_b_ar, no2_b_kalla = _las_bakgrund_varde(expl_bakg, lager_bakg, "NO2", "no2_arsmedel_ug_m3")
    pm10_b_ar, pm10_b_kalla = _las_bakgrund_varde(
        expl_bakg, lager_bakg, "PM10", "pm10_arsmedel_ug_m3"
    )
    pm10_b_p90, _ = _las_bakgrund_varde(
        expl_bakg, lager_bakg, "PM10", "pm10_p90_4_ug_m3", stat_nyckel="percentil_90_4_ug_m3"
    )
    o3_b_ar, o3_b_kalla = _las_bakgrund_varde(expl_bakg, lager_bakg, "O3", "o3_arsmedel_ug_m3")

    # Fotostationär NO2-kemi när både NO2- och O3-bakgrund finns (annars varning + direkt NO2).
    strang_glob_w: float | None = None
    if vl is not None and isinstance(vl.utci_sommar.get("strang"), Mapping):
        g_ra = vl.utci_sommar["strang"].get("global_p95_dag_w_m2")
        if isinstance(g_ra, int | float) and math.isfinite(float(g_ra)) and float(g_ra) > 0.0:
            strang_glob_w = float(g_ra)
    j_no2 = (
        min(1.0e-2, max(1.0e-3, 1.0e-5 * strang_glob_w))
        if strang_glob_w is not None
        else _J_NO2_STANDARD_DAG_1_S
    )

    no2_tot_ar: float | None = None
    no2_tillskott_ar: float | None = None
    no2_tillskott_dygn: float | None = None
    no2_kemi_metod: str
    if no2_b_ar is not None and o3_b_ar is not None:
        no2_tot_ar = round(
            float(
                no2_fotostationar(
                    tot_nox_tillskott_ar,
                    no2_b_ar,
                    o3_b_ar,
                    eff_direkt_no2,
                    j_no2,
                    _K_NO_O3_STANDARD_PPB_1_S,
                )
            ),
            3,
        )
        no2_tot_dygn = float(
            no2_fotostationar(
                tot_nox_tillskott_dygn,
                no2_b_ar,
                o3_b_ar,
                eff_direkt_no2,
                j_no2,
                _K_NO_O3_STANDARD_PPB_1_S,
            )
        )
        no2_tillskott_ar = round(max(0.0, no2_tot_ar - no2_b_ar), 3)
        no2_tillskott_dygn = round(max(0.0, no2_tot_dygn - no2_b_ar), 3)
        no2_kemi_metod = "fotostationar_no_o3_no2"
    else:
        no2_tillskott_ar = round(tot_nox_tillskott_ar * eff_direkt_no2, 3)
        no2_tillskott_dygn = round(tot_nox_tillskott_dygn * eff_direkt_no2, 3)
        no2_kemi_metod = "endast_direkt_no2_saknar_o3_eller_no2_bakgrund"
        varningar.append(
            "Urban bakgrund för NO₂ och/eller O₃ saknas: fotostationär NO₂-kemi kunde inte "
            "beräkna total NO₂-halt (visar enbart lokalt NOx- och direkt NO₂-tillskott)."
        )

    # Halten vid varje vägbit med koordinater (kartan): samma kemi som totalen, i bitens egen
    # mest utsatta mottagare.
    for i, (nox_i, pm10_i, num_i) in vid_segment.items():
        no2_i: float | None = None
        if no2_b_ar is not None and o3_b_ar is not None:
            no2_i = round(
                float(
                    no2_fotostationar(
                        nox_i,
                        no2_b_ar,
                        o3_b_ar,
                        num_i / nox_i if nox_i > 0.0 else 0.0,
                        j_no2,
                        _K_NO_O3_STANDARD_PPB_1_S,
                    )
                ),
                3,
            )
        per_segment_ut[i]["vid_segment"] = {
            "nox_tillskott_arsmedel_ug_m3": round(nox_i, 3),
            "pm10_tillskott_arsmedel_ug_m3": round(pm10_i, 3),
            "no2_arsmedel_ug_m3": no2_i,
        }

    pm10_tot_ar = round(pm10_b_ar + tot_pm10_tillskott_ar, 3) if pm10_b_ar is not None else None
    pm10_tot_p90 = (
        round(pm10_b_p90 + tot_pm10_tillskott_dygn, 3) if pm10_b_p90 is not None else None
    )
    if pm10_b_ar is None:
        varningar.append(
            "Urban bakgrund för PM₁₀ saknas: visar enbart lokalt trafiktillskott utan totalhalt."
        )

    svar = {
        "format": FORMAT_LUFT_SKISS_WEBB,
        "metodstatus": "skiss",
        "ar_schablon": ef_tabell.ar_schablon,
        "emissionskalla": {
            "kalla": ef_tabell.kalla,
            "ar": ef_tabell.ar,
            "sha256": ef_tabell.sha256,
            "ar_schablon": ef_tabell.ar_schablon,
            "filnamn": ef_tabell.filnamn,
            "metodstatus": ef_tabell.metodstatus,
            "varning": ef_tabell.varning,
        },
        "nortrip_kord": nortrip_kord,
        "nortrip_antal_timmar": nortrip_antal_timmar,
        "vindros_param": vind_param,
        "no2_kemi_metod": no2_kemi_metod,
        "lokalt_tillskott": {
            "nox_arsmedel_ug_m3": round(tot_nox_tillskott_ar, 3),
            "nox_dygn_ug_m3": round(tot_nox_tillskott_dygn, 3),
            "no2_arsmedel_ug_m3": no2_tillskott_ar,
            "no2_dygn_ug_m3": no2_tillskott_dygn,
            "pm10_arsmedel_ug_m3": round(tot_pm10_tillskott_ar, 3),
            "pm10_dygn_ug_m3": round(tot_pm10_tillskott_dygn, 3),
        },
        "bakgrund": {
            "no2_arsmedel_ug_m3": no2_b_ar,
            "no2_kalla": no2_b_kalla,
            "pm10_arsmedel_ug_m3": pm10_b_ar,
            "pm10_p90_4_ug_m3": pm10_b_p90,
            "pm10_kalla": pm10_b_kalla,
            "o3_arsmedel_ug_m3": o3_b_ar,
            "o3_kalla": o3_b_kalla,
        },
        "totalt": {
            "no2_arsmedel_ug_m3": no2_tot_ar,
            "pm10_arsmedel_ug_m3": pm10_tot_ar,
            "pm10_dygn_90_4_ug_m3": pm10_tot_p90,
        },
        "mkn_jamforelse": {
            "no2_arsmedel_grans_ug_m3": _MKN_NO2_ARSMEDEL_UG_M3,
            "no2_arsmedel_klarar_skiss": (
                no2_tot_ar <= _MKN_NO2_ARSMEDEL_UG_M3 if no2_tot_ar is not None else None
            ),
            "pm10_arsmedel_grans_ug_m3": _MKN_PM10_ARSMEDEL_UG_M3,
            "pm10_arsmedel_klarar_skiss": (
                pm10_tot_ar <= _MKN_PM10_ARSMEDEL_UG_M3 if pm10_tot_ar is not None else None
            ),
            "pm10_dygn_90_4_grans_ug_m3": _MKN_PM10_DYGN_90_4_UG_M3,
            "pm10_dygn_90_4_klarar_skiss": (
                pm10_tot_p90 <= _MKN_PM10_DYGN_90_4_UG_M3 if pm10_tot_p90 is not None else None
            ),
        },
        "mottagare": mottagare_ut,
        "antal_segment": len(per_segment_ut),
        "per_segment": per_segment_ut,
        "varningar": list(dict.fromkeys(varningar)),
    }
    vektor = luft_skiss_vektorlager(svar)
    if vektor is not None:
        svar["vektorlager"] = vektor
    if spara and projekt_mapp is not None:
        from webb.analys_lagring import spara_luft_skiss_resultat

        scen_ra = kropp.get("scenario")
        scen_str = scen_ra if isinstance(scen_ra, str) else None
        pid_ra = kropp.get("omrade_id") or kropp.get("projekt_id")
        pid_str = pid_ra.strip() if isinstance(pid_ra, str) and pid_ra.strip() else None
        spara_luft_skiss_resultat(
            Path(projekt_mapp),
            resultat=svar,
            scenario=scen_str,
            omrade_id=pid_str,
        )
    return svar


def luft_skiss_vektorlager(svar: Mapping[str, Any]) -> dict[str, Any] | None:
    """Bygger GeoJSON-vektorlager med `luft_no2`-klasser och färger för segment med koordinater."""
    per_seg = svar.get("per_segment")
    if not isinstance(per_seg, Sequence) or isinstance(per_seg, str | bytes):
        return None
    from rapport.figurer import FIGURSTILAR, klass_farg_for_varde

    bakg = svar.get("bakgrund") if isinstance(svar.get("bakgrund"), Mapping) else {}
    lok = svar.get("lokalt_tillskott") if isinstance(svar.get("lokalt_tillskott"), Mapping) else {}
    bakg_no2 = bakg.get("no2_arsmedel_ug_m3") if bakg else None
    tot_nox = lok.get("nox_arsmedel_ug_m3") if lok else None
    tot_no2_tillskott = lok.get("no2_arsmedel_ug_m3") if lok else None

    features: list[dict[str, Any]] = []
    for idx, seg in enumerate(per_seg):
        if not isinstance(seg, Mapping):
            continue
        ra_koord = seg.get("koordinater")
        if not isinstance(ra_koord, Sequence) or isinstance(ra_koord, str | bytes):
            continue
        koords: list[list[float]] = []
        for p in ra_koord:
            if (
                isinstance(p, Sequence)
                and not isinstance(p, str | bytes)
                and len(p) >= 2
                and isinstance(p[0], int | float)
                and isinstance(p[1], int | float)
            ):
                koords.append([float(p[0]), float(p[1])])
        if len(koords) < 2:
            continue

        vid = seg.get("vid_segment") if isinstance(seg.get("vid_segment"), Mapping) else None
        seg_nox = float(
            (vid or {}).get("nox_tillskott_arsmedel_ug_m3")
            or seg.get("lokalt_tillskott_nox_arsmedel_ug_m3")
            or 0.0
        )
        direkt_no2 = float(seg.get("direkt_no2_andel") or 0.0)
        if vid is not None and isinstance(vid.get("no2_arsmedel_ug_m3"), int | float):
            seg_no2 = float(vid["no2_arsmedel_ug_m3"])
        elif vid is not None and isinstance(bakg_no2, int | float):
            seg_no2 = float(bakg_no2) + seg_nox * direkt_no2
        elif (
            isinstance(bakg_no2, int | float)
            and isinstance(tot_no2_tillskott, int | float)
            and isinstance(tot_nox, int | float)
            and float(tot_nox) > 0.0
        ):
            seg_no2 = float(bakg_no2) + float(tot_no2_tillskott) * (seg_nox / float(tot_nox))
        elif isinstance(bakg_no2, int | float):
            seg_no2 = float(bakg_no2) + seg_nox * direkt_no2
        else:
            seg_no2 = seg_nox * direkt_no2

        rgb, no2_klass = klass_farg_for_varde(seg_no2, "luft_no2")
        farg_hex = f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"
        features.append(
            {
                "type": "Feature",
                "id": f"segment-{seg.get('id', idx)}",
                "geometry": {"type": "LineString", "coordinates": koords},
                "properties": {
                    "segment_id": seg.get("id", ""),
                    "gatunamn": seg.get("gatunamn", ""),
                    "no2_arsmedel_ug_m3": round(seg_no2, 3),
                    "nox_tillskott_ug_m3": (vid or {}).get(
                        "nox_tillskott_arsmedel_ug_m3",
                        seg.get("lokalt_tillskott_nox_arsmedel_ug_m3"),
                    ),
                    "pm10_tillskott_ug_m3": (vid or {}).get(
                        "pm10_tillskott_arsmedel_ug_m3",
                        seg.get("lokalt_tillskott_pm10_arsmedel_ug_m3"),
                    ),
                    "adt_fordon_dygn": seg.get("adt_fordon_dygn"),
                    "no2_klass": no2_klass,
                    "farg": farg_hex,
                },
            }
        )

    if not features:
        return None
    stil_obj = FIGURSTILAR["luft_no2"]
    tecken = [
        {
            "etikett": k.etikett,
            "farg": f"#{k.farg[0]:02x}{k.farg[1]:02x}{k.farg[2]:02x}",
            "min": k.min_varde,
            "max": k.max_varde,
        }
        for k in stil_obj.klasser
    ]
    return {
        "type": "FeatureCollection",
        "roll": "luft_skiss",
        "stil": "luft_no2",
        "enhet": stil_obj.enhet,
        "koordinatsystem": KOORDINATSYSTEM_EPSG,
        "teckenforklaring": tecken,
        "features": features,
    }
