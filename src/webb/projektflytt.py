# ruff: noqa: E501
"""Aktiv flytt av projekt till ny geografiversion med deterministisk nuläges-diff (A8).

Ett Floden-projekt är låst till en geografiversion (`geografi` + `geografi_manifest_sha256`).
När en ny version av geografin har mappats och publicerats kan utredare/ägare/admin:

1. **Torrköra flytten** (`torrkor_projektflytt`): verifierar att målgeografin finns och är hel,
   att projektets avgränsning ligger inom målgeografins yttre gräns och beräknar en
   deterministisk nuläges-diff inom projektets avgränsning:
   - antal byggnader (före → efter, `Δ`),
   - markhöjd `Δz` (`median_m`, `p95_abs_m`, `max_abs_m`),
   - snabb deterministisk skyfallsjämförelse (`Δmax_djup_m`, `Δyta_over_0_2m_m2`) om K1-data
     tillåter, samt eventuell NaN-varning på målgeografin.
2. **Genomföra flytten** (`flytta_projekt`): uppdaterar `projekt.json` atomiskt med ny
   `geografi` och `geografi_manifest_sha256`, regenererar projektets K20-frågefiler mot den
   nya geografin, bevarar alla användarritade K50-scenarier/ritlager helt orörda, och lägger
   till en oföränderlig historikpost i `flyttlogg`.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray
from shapely import contains_xy
from shapely.geometry import box
from shapely.geometry.base import BaseGeometry

from gemensamt.hash import sha256_fil
from geografi.modell import (
    MANIFEST_NAMN,
    STATUS_PUBLICERAD,
    STATUS_UTKAST,
    GeografiFel,
    ar_utkast_version,
    lager_mapp,
    las_manifest,
    lista_versioner,
    manifest_status,
    tolka_ref,
    trad_filer,
    trad_hash,
    versionsmapp,
)
from geografi.rutindex import ar_s3_geografi
from karna.geometri import GeometriFel, k1_version, las_byggnader
from karna.geometri.rasterfil import las_raster
from karna.rutscenario import Ruta, ScenarioFel, las_bas_klippt
from kommuner.konfig import (
    _REPO_ROT,
    KommunKonfig,
    KommunKonfigFel,
    hitta_kommun_for_geografi,
    las_kommun,
)
from kommuner.projekt import (
    Rektangel,
    _las_lokal_konfig_fallback,
    _licens,
    _vatten_ruta,
    ar_geografi_grind_underkand,
    hitta_grundfraga_fil,
    kontrollera_s3_karnrutor_kvalitet,
    las_projekt,
    projekt_polygon,
    skriv_fragor,
)
from kommuner.skapa import SkapaFel, skriv_oppenhet_toml
from sankgraf.typer import MARKSLAG_BYGGNAD
from webb.fel import FlodenWebbFel

MAX_TORRKOR_SKYFALL_CELLER = 400_000
STANDARD_TORRKOR_REGN_MM = 50.0
SKYFALL_TROSKEL_M = 0.20
STATUS_TORRKORT = "torrkort"
STATUS_FLYTTAT = "flyttat"
_MARKSLAG_TAK = 2
_MARKSLAG_BYGGNAD_KODER = (int(MARKSLAG_BYGGNAD), _MARKSLAG_TAK)


class ProjektflyttFel(FlodenWebbFel):
    """Fel vid torrkörning eller genomförande av projektflytt (A8)."""

    def __init__(self, meddelande: str, *, status_kod: int = 400) -> None:
        super().__init__(meddelande, status_kod=status_kod)


@dataclass(frozen=True)
class ByggnadsDiff:
    """Deterministisk byggnadsdiff inom projektets avgränsning."""

    fore: int
    efter: int
    delta: int
    tillagda_ids: tuple[str, ...] = ()
    borttagna_ids: tuple[str, ...] = ()

    def till_dict(self) -> dict[str, Any]:
        return {
            "fore": self.fore,
            "efter": self.efter,
            "delta": self.delta,
            "tillagda_ids": list(self.tillagda_ids),
            "borttagna_ids": list(self.borttagna_ids),
        }


@dataclass(frozen=True)
class MarkhojdDiff:
    """Deterministisk markhöjdsdiff (`efter - före`) inom projektets avgränsning."""

    antal_celler: int
    median_m: float | None
    p95_abs_m: float | None
    max_abs_m: float | None
    nan_fore: int = 0
    nan_efter: int = 0

    def till_dict(self) -> dict[str, Any]:
        return {
            "antal_celler": self.antal_celler,
            "median_m": self.median_m,
            "p95_abs_m": self.p95_abs_m,
            "max_abs_m": self.max_abs_m,
            "nan_fore": self.nan_fore,
            "nan_efter": self.nan_efter,
        }


@dataclass(frozen=True)
class SkyfallDiff:
    """Snabb deterministisk skyfallsjämförelse (statisk fyllning) inom projektets avgränsning."""

    beraknad: bool
    regn_mm: float | None = None
    max_djup_fore_m: float | None = None
    max_djup_efter_m: float | None = None
    delta_max_djup_m: float | None = None
    yta_over_0_2m_fore_m2: float | None = None
    yta_over_0_2m_efter_m2: float | None = None
    delta_yta_over_0_2m_m2: float | None = None
    orsak_ej_beraknad: str | None = None

    def till_dict(self) -> dict[str, Any]:
        return {
            "beraknad": self.beraknad,
            "regn_mm": self.regn_mm,
            "max_djup_fore_m": self.max_djup_fore_m,
            "max_djup_efter_m": self.max_djup_efter_m,
            "delta_max_djup_m": self.delta_max_djup_m,
            "yta_over_0_2m_fore_m2": self.yta_over_0_2m_fore_m2,
            "yta_over_0_2m_efter_m2": self.yta_over_0_2m_efter_m2,
            "delta_yta_over_0_2m_m2": self.delta_yta_over_0_2m_m2,
            "orsak_ej_beraknad": self.orsak_ej_beraknad,
        }


@dataclass(frozen=True)
class ProjektflyttDiff:
    """Komplett deterministisk nuläges-diff inför flytt av ett projekt till en ny geografiversion."""

    projekt_id: str
    fran_geografi: str
    till_geografi: str
    fran_sha256: str | None
    till_sha256: str
    samma_geografi: bool
    inom_grans: bool
    inom_karna: bool
    byggnader: ByggnadsDiff
    markhojd: MarkhojdDiff
    skyfall: SkyfallDiff
    nan_varning: str | None
    varningar: tuple[str, ...] = ()
    geometri_oforandrad: bool = False
    andrade_tillaggslager: tuple[dict[str, Any], ...] = ()

    def sammanfattning(self) -> dict[str, Any]:
        """Kompakt, oföränderlig sammanfattning för `projekt.json["flyttlogg"]`."""
        ut: dict[str, Any] = {
            "byggnader_fore": self.byggnader.fore,
            "byggnader_efter": self.byggnader.efter,
            "byggnader_delta": self.byggnader.delta,
            "markhojd_median_m": self.markhojd.median_m,
            "markhojd_p95_abs_m": self.markhojd.p95_abs_m,
            "markhojd_max_abs_m": self.markhojd.max_abs_m,
            "nan_efter": self.markhojd.nan_efter,
            "skyfall_beraknad": self.skyfall.beraknad,
            "geometri_oforandrad": self.geometri_oforandrad,
        }
        if self.andrade_tillaggslager:
            ut["andrade_tillaggslager"] = [dict(p) for p in self.andrade_tillaggslager]
        if self.skyfall.beraknad:
            ut["skyfall_regn_mm"] = self.skyfall.regn_mm
            ut["delta_max_djup_m"] = self.skyfall.delta_max_djup_m
            ut["delta_yta_over_0_2m_m2"] = self.skyfall.delta_yta_over_0_2m_m2
        if self.nan_varning is not None:
            ut["nan_varning"] = self.nan_varning
        return ut

    def till_dict(self) -> dict[str, Any]:
        return {
            "projekt_id": self.projekt_id,
            "fran_geografi": self.fran_geografi,
            "till_geografi": self.till_geografi,
            "fran_sha256": self.fran_sha256,
            "till_sha256": self.till_sha256,
            "samma_geografi": self.samma_geografi,
            "inom_grans": self.inom_grans,
            "inom_karna": self.inom_karna,
            "geometri_oforandrad": self.geometri_oforandrad,
            "andrade_tillaggslager": [dict(p) for p in self.andrade_tillaggslager],
            "byggnader": self.byggnader.till_dict(),
            "markhojd": self.markhojd.till_dict(),
            "skyfall": self.skyfall.till_dict(),
            "nan_varning": self.nan_varning,
            "varningar": list(self.varningar),
            "sammanfattning": self.sammanfattning(),
        }


def _skriv_json_atomiskt(fil: Path, data: Mapping[str, Any]) -> None:
    """Skriver JSON atomiskt via tempfil i samma katalog + `fsync` + `os.replace`."""
    fil.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_namn = tempfile.mkstemp(prefix=f".{fil.name}.", suffix=".tmp", dir=str(fil.parent))
    tmp = Path(tmp_namn)
    try:
        text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, fil)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _las_rektangel(varde: Any, namn: str) -> Rektangel:
    if not isinstance(varde, Sequence) or len(varde) != 4:
        raise ProjektflyttFel(f"Ogiltig rektangel i {namn}.", status_kod=409)
    try:
        x0, y0, x1, y1 = (float(c) for c in varde)
    except (TypeError, ValueError) as exc:
        raise ProjektflyttFel(f"Ogiltiga koordinater i {namn}.", status_kod=409) from exc
    if not all(math.isfinite(c) for c in (x0, y0, x1, y1)) or x1 <= x0 or y1 <= y0:
        raise ProjektflyttFel(f"Ogiltig utsträckning i {namn}.", status_kod=409)
    return (x0, y0, x1, y1)


def _sampla_hojd_pa_rutnat(
    rutor: Sequence[Ruta],
    avgr: Rektangel,
    dx: float,
) -> tuple[NDArray[np.float32], NDArray[np.float64], NDArray[np.float64], int]:
    """Bygger ett gemensamt höjdraster över `avgr` (steg `dx`) från `terrang.tif` (eller `mark.tif`).

    Returnerar `(z, xs, ys, totalt_nan_i_rutor)`.
    """
    x0, y0, x1, y1 = avgr
    nx = max(1, int(math.ceil((x1 - x0) / dx)))
    ny = max(1, int(math.ceil((y1 - y0) / dx)))
    xs = x0 + (np.arange(nx, dtype=np.float64) + 0.5) * dx
    ys = y1 - (np.arange(ny, dtype=np.float64) + 0.5) * dx
    ut = np.full((ny, nx), np.nan, dtype=np.float32)
    totalt_nan = 0

    for ruta in rutor:
        terrang_fil = ruta.mapp / "terrang.tif"
        mark_fil = ruta.mapp / "mark.tif"
        fil = terrang_fil if terrang_fil.is_file() else mark_fil
        arr_ra, geo = las_raster(fil)
        arr = np.asarray(arr_ra, dtype=np.float32)
        totalt_nan += int(arr.size - np.count_nonzero(np.isfinite(arr)))
        if terrang_fil.is_file() and mark_fil.is_file():
            # Kontrollera också mark.tif för NaN-varning även när terrang.tif är ren.
            mark_ra, _ = las_raster(mark_fil)
            mark_arr = np.asarray(mark_ra, dtype=np.float32)
            totalt_nan += int(mark_arr.size - np.count_nonzero(np.isfinite(mark_arr)))

        t_px = float(geo.pixelstorlek_x)
        c_mask = (xs >= geo.x_min) & (xs < geo.x_max)
        r_mask = (ys > geo.y_min) & (ys <= geo.y_max)
        if not np.any(c_mask) or not np.any(r_mask):
            continue
        c_idx = np.nonzero(c_mask)[0]
        r_idx = np.nonzero(r_mask)[0]
        sc = np.clip(np.floor((xs[c_idx] - geo.x_min) / t_px).astype(np.int64), 0, geo.bredd - 1)
        sr = np.clip(np.floor((geo.y_max - ys[r_idx]) / t_px).astype(np.int64), 0, geo.hojd - 1)
        del_arr = arr[np.ix_(sr, sc)]
        mal_sub = ut[np.ix_(r_idx, c_idx)]
        # Fyll bara celler som ännu är NaN (så överlappande rutor inte skriver över finit med NaN).
        skriv_mask = ~np.isfinite(mal_sub) & np.isfinite(del_arr)
        mal_sub = np.where(skriv_mask, del_arr, mal_sub)
        ut[np.ix_(r_idx, c_idx)] = mal_sub

    return ut, xs, ys, totalt_nan


def _rutans_pixelstorlek(rutor: Sequence[Ruta]) -> float:
    for r in rutor:
        fil = r.mapp / "terrang.tif" if (r.mapp / "terrang.tif").is_file() else r.mapp / "mark.tif"
        if fil.is_file():
            _, geo = las_raster(fil)
            if geo.pixelstorlek_x > 0:
                return float(geo.pixelstorlek_x)
    return 1.0


def _berakna_byggnads_diff(
    rutor_fore: Sequence[Ruta],
    rutor_efter: Sequence[Ruta],
    avgr: Rektangel,
    form: BaseGeometry,
) -> ByggnadsDiff:
    """Räknar byggnader före och efter inom `form` (exakt ID-mängd i K1 v2, fotavtryck i v1)."""

    def _ar_v2(rutor: Sequence[Ruta]) -> bool:
        for r in rutor:
            try:
                if k1_version(r.mapp) >= 2:
                    return True
            except GeometriFel:
                continue
        return False

    def _byggnad_ids(rutor: Sequence[Ruta]) -> set[str]:
        ids: set[str] = set()
        for r in rutor:
            if not (r.mapp / "byggnader.gpkg").is_file():
                continue
            for post in las_byggnader(r.mapp):
                if post.geometri().intersects(form):
                    ids.add(str(post.byggnad_id))
        return ids

    def _v1_antal(rutor: Sequence[Ruta]) -> int:
        from scipy.ndimage import label

        dx = _rutans_pixelstorlek(rutor)
        x0, y0, x1, y1 = avgr
        nx = max(1, int(math.ceil((x1 - x0) / dx)))
        ny = max(1, int(math.ceil((y1 - y0) / dx)))
        xs = x0 + (np.arange(nx, dtype=np.float64) + 0.5) * dx
        ys = y1 - (np.arange(ny, dtype=np.float64) + 0.5) * dx
        bygg_mask = np.zeros((ny, nx), dtype=bool)
        for r in rutor:
            ms_fil = r.mapp / "markslag.tif"
            if not ms_fil.is_file():
                continue
            arr_ra, geo = las_raster(ms_fil)
            arr = np.asarray(arr_ra, dtype=np.uint8)
            t_px = float(geo.pixelstorlek_x)
            c_idx = np.nonzero((xs >= geo.x_min) & (xs < geo.x_max))[0]
            r_idx = np.nonzero((ys > geo.y_min) & (ys <= geo.y_max))[0]
            if c_idx.size == 0 or r_idx.size == 0:
                continue
            sc = np.clip(np.floor((xs[c_idx] - geo.x_min) / t_px).astype(np.int64), 0, geo.bredd - 1)
            sr = np.clip(np.floor((geo.y_max - ys[r_idx]) / t_px).astype(np.int64), 0, geo.hojd - 1)
            bygg_mask[np.ix_(r_idx, c_idx)] |= np.isin(
                arr[np.ix_(sr, sc)], _MARKSLAG_BYGGNAD_KODER
            )
        xx, yy = np.meshgrid(xs, ys)
        inom = np.asarray(contains_xy(form, xx, yy), dtype=bool)
        _, antal = label(bygg_mask & inom)
        return int(antal)

    if _ar_v2(rutor_fore) and _ar_v2(rutor_efter):
        fore_ids = _byggnad_ids(rutor_fore)
        efter_ids = _byggnad_ids(rutor_efter)
        return ByggnadsDiff(
            fore=len(fore_ids),
            efter=len(efter_ids),
            delta=len(efter_ids) - len(fore_ids),
            tillagda_ids=tuple(sorted(efter_ids - fore_ids)),
            borttagna_ids=tuple(sorted(fore_ids - efter_ids)),
        )
    fore_n = len(_byggnad_ids(rutor_fore)) if _ar_v2(rutor_fore) else _v1_antal(rutor_fore)
    efter_n = len(_byggnad_ids(rutor_efter)) if _ar_v2(rutor_efter) else _v1_antal(rutor_efter)
    return ByggnadsDiff(fore=fore_n, efter=efter_n, delta=efter_n - fore_n)


def _berakna_markhojd_diff(
    rutor_fore: Sequence[Ruta],
    rutor_efter: Sequence[Ruta],
    avgr: Rektangel,
    form: BaseGeometry,
    *,
    har_polygon: bool,
) -> tuple[MarkhojdDiff, int]:
    """Beräknar `Δz = efter - före` inom `form` och returnerar `(diff, totalt_nan_efter_rutor)`."""
    dx = _rutans_pixelstorlek(rutor_efter)
    z_fore, xs, ys, _ = _sampla_hojd_pa_rutnat(rutor_fore, avgr, dx)
    z_efter, _, _, nan_efter_rutor = _sampla_hojd_pa_rutnat(rutor_efter, avgr, dx)

    if har_polygon:
        xx, yy = np.meshgrid(xs, ys)
        inom = np.asarray(contains_xy(form, xx, yy), dtype=bool)
    else:
        inom = np.ones(z_efter.shape, dtype=bool)

    zf = z_fore[inom]
    ze = z_efter[inom]
    nan_fore = int(np.count_nonzero(~np.isfinite(zf)))
    nan_efter = int(np.count_nonzero(~np.isfinite(ze)))
    giltiga = np.isfinite(zf) & np.isfinite(ze)
    n_giltiga = int(np.count_nonzero(giltiga))
    if n_giltiga == 0:
        return (
            MarkhojdDiff(
                antal_celler=0,
                median_m=None,
                p95_abs_m=None,
                max_abs_m=None,
                nan_fore=nan_fore,
                nan_efter=nan_efter,
            ),
            nan_efter_rutor,
        )
    dz = (ze[giltiga] - zf[giltiga]).astype(np.float64)
    abs_dz = np.abs(dz)
    return (
        MarkhojdDiff(
            antal_celler=n_giltiga,
            median_m=round(float(np.median(dz)), 4),
            p95_abs_m=round(float(np.percentile(abs_dz, 95)), 4),
            max_abs_m=round(float(np.max(abs_dz)), 4),
            nan_fore=nan_fore,
            nan_efter=nan_efter,
        ),
        nan_efter_rutor,
    )


def _nan_varning_for_malgeografi(
    ny_manifest: Mapping[str, Any],
    rutor_efter: Sequence[Ruta],
    nan_efter_inom: int,
    nan_efter_rutor: int,
) -> str | None:
    """Bygger en skarp svensk NaN-varning om målgeografin har höjdmodellluckor."""
    delar: list[str] = []
    if nan_efter_inom > 0:
        delar.append(f"{nan_efter_inom} NaN-celler i markhöjden inom projektets avgränsning")
    elif nan_efter_rutor > 0:
        delar.append(f"{nan_efter_rutor} NaN-celler i berörda K1-rutor på målgeografin")

    forb = ny_manifest.get("forberakningar")
    hk = forb.get("hojdmodell_kvalitet") if isinstance(forb, Mapping) else None
    if isinstance(hk, Mapping):
        rutor_set = {r.ruta_id for r in rutor_efter}
        over_rutor: list[str] = []
        raw_over = hk.get("rutor_over_troskel")
        if isinstance(raw_over, list):
            over_rutor = [str(x) for x in raw_over if not rutor_set or str(x) in rutor_set]
        if over_rutor:
            delar.append(
                f"manifestet flaggar over_troskel i {', '.join(over_rutor[:5])}"
            )
        elif bool(hk.get("hog_nan_flagga")):
            delar.append("manifestet har hog_nan_flagga=true")
    if not delar:
        return None
    return "NaN-varning på målgeografin: " + "; ".join(delar) + "."


def _regn_mm_for_projekt(projekt_mapp: Path, regn_mm: float | None) -> float:
    """Läser projektets standardregn (mm) ur `skyfall.toml` om inte `regn_mm` angetts."""
    if regn_mm is not None:
        if isinstance(regn_mm, bool) or not math.isfinite(float(regn_mm)) or float(regn_mm) <= 0.0:
            raise ProjektflyttFel("regn_mm måste vara ett ändligt tal > 0.", status_kod=400)
        return float(regn_mm)
    fil = hitta_grundfraga_fil(projekt_mapp, "skyfall")
    if fil is not None:
        try:
            from karna.utredning import las_fraga

            fraga = las_fraga(fil)
            for a in fraga.analyser:
                if a.losare.startswith("vatten."):
                    p = a.parametrar
                    if isinstance(p.get("regn_mm"), int | float) and float(p["regn_mm"]) > 0:
                        return float(p["regn_mm"])
                    if isinstance(p.get("idf"), str):
                        from gemensamt.regn import skapa_regn_fran_idf_kalla

                        serie = skapa_regn_fran_idf_kalla(
                            str(p["idf"]),
                            float(p.get("aterkomsttid_ar", 100.0)),
                            klimatfaktor=float(p.get("klimatfaktor", 1.25)),
                            typ=str(p.get("regntyp", "block")),
                            varaktighet_min=float(p.get("varaktighet_min", 60.0)),
                        )
                        return float(serie.total_djup_mm)
        except Exception:  # noqa: BLE001 - fall tillbaka på standardregn om frågefilen är otolkbar
            pass
    return STANDARD_TORRKOR_REGN_MM


def _kor_snabb_skyfall(
    rutor: Sequence[Ruta],
    form: BaseGeometry,
    regn_mm: float,
    *,
    max_celler: int,
) -> tuple[float, float] | tuple[None, str]:
    """Kör deterministisk statisk fyllning över `rutor` och mäter `(max_djup_m, yta_>=0.2m)` i `form`."""
    from karna.inbyggda import _bygg_sankgraf_for_rutor, _uppskatta_mosaik_celler
    from sankgraf.fyllning import statisk_fyllning

    uppskattade = _uppskatta_mosaik_celler(rutor)
    if uppskattade is not None and uppskattade > max_celler:
        return (
            None,
            f"K1-rutorna ({uppskattade} celler) överstiger snabbjämförelsens cellgräns ({max_celler}).",
        )
    for r in rutor:
        arr_ra, _ = las_raster(r.mapp / "mark.tif")
        if np.any(~np.isfinite(np.asarray(arr_ra, dtype=np.float32))):
            return (None, f"Rutan {r.ruta_id} innehåller NaN i mark.tif.")
    try:
        graf, geo, _ = _bygg_sankgraf_for_rutor(
            "projektflytt.torrkor",
            rutor,
            persistens_faktor=None,
            takvatten=False,
            takvatten_andel_ledning=0.0,
        )
        res = statisk_fyllning(graf, regn_mm / 1000.0)
    except Exception as exc:  # noqa: BLE001 - skyfallsjämförelse är valfri, inget tyst fel: orsak redovisas
        return (None, f"Skyfallsjämförelse kunde inte beräknas: {exc}")

    djup = np.asarray(res.djup_m, dtype=np.float64)
    markslag = np.asarray(graf.markslag, dtype=np.uint8)
    ny, nx = djup.shape
    dx = float(geo.pixelstorlek_x)
    xs = float(geo.x_min) + (np.arange(nx, dtype=np.float64) + 0.5) * dx
    ys = float(geo.y_max) - (np.arange(ny, dtype=np.float64) + 0.5) * dx
    xx, yy = np.meshgrid(xs, ys)
    inom = np.asarray(contains_xy(form, xx, yy), dtype=bool)
    mask = inom & ~np.isin(markslag, _MARKSLAG_BYGGNAD_KODER) & np.isfinite(djup)
    if not np.any(mask):
        return (0.0, 0.0)
    d_inom = djup[mask]
    max_djup = float(np.max(d_inom))
    yta_02 = float(np.count_nonzero(d_inom >= SKYFALL_TROSKEL_M)) * (dx * dx)
    return (max_djup, yta_02)


def _berakna_skyfall_diff(
    projekt_mapp: Path,
    rutor_fore: Sequence[Ruta],
    rutor_efter: Sequence[Ruta],
    form: BaseGeometry,
    *,
    inkluder_skyfall: bool,
    regn_mm: float | None,
    max_skyfall_celler: int,
) -> SkyfallDiff:
    if not inkluder_skyfall:
        return SkyfallDiff(beraknad=False, orsak_ej_beraknad="Skyfallsjämförelse avstängd.")
    regn = _regn_mm_for_projekt(projekt_mapp, regn_mm)
    res_f = _kor_snabb_skyfall(rutor_fore, form, regn, max_celler=max_skyfall_celler)
    if res_f[0] is None:
        return SkyfallDiff(beraknad=False, regn_mm=round(regn, 3), orsak_ej_beraknad=str(res_f[1]))
    res_e = _kor_snabb_skyfall(rutor_efter, form, regn, max_celler=max_skyfall_celler)
    if res_e[0] is None:
        return SkyfallDiff(beraknad=False, regn_mm=round(regn, 3), orsak_ej_beraknad=str(res_e[1]))

    max_f, yta_f = float(res_f[0]), float(res_f[1])
    max_e, yta_e = float(res_e[0]), float(res_e[1])
    return SkyfallDiff(
        beraknad=True,
        regn_mm=round(regn, 3),
        max_djup_fore_m=round(max_f, 4),
        max_djup_efter_m=round(max_e, 4),
        delta_max_djup_m=round(max_e - max_f, 4),
        yta_over_0_2m_fore_m2=round(yta_f, 2),
        yta_over_0_2m_efter_m2=round(yta_e, 2),
        delta_yta_over_0_2m_m2=round(yta_e - yta_f, 2),
    )


def _ar_s3_geografi_stangd_for_flytt(manifest: Mapping[str, Any]) -> bool:
    """Sant om en S3-geografi inte får strömma rutor (K38: `oppen_for_mcp != True` eller stängd byggnadskälla)."""
    if not ar_s3_geografi(manifest):
        return False
    if manifest.get("oppen_for_mcp") is not True:
        return True
    kallor = manifest.get("kallor")
    bygg = kallor.get("byggnader") if isinstance(kallor, Mapping) else None
    if isinstance(bygg, Mapping) and (bool(bygg.get("stangd")) or bygg.get("kalla") == "lokal_fil"):
        return True
    par = manifest.get("parametrar")
    return isinstance(par, Mapping) and par.get("byggnadskalla") == "lokal_fil"


def _kontrollera_s3_oppenhet_for_flytt(ny_ref: str, ny_manifest: Mapping[str, Any]) -> None:
    """P0-4: nekar explicit (HTTP 409) att flytta ett projekt till en stängd S3-geografi."""
    if _ar_s3_geografi_stangd_for_flytt(ny_manifest):
        raise ProjektflyttFel(
            f"Nekad (K38): S3-målgeografin {ny_ref} har oppen_for_mcp=false eller stängd "
            "byggnadskälla och kan inte strömma rutor. Flytt nekas för att inte bryta projektet.",
            status_kod=409,
        )


def _kontrollera_malgeografi_publicerad(
    geo_rot: Path,
    ny_ref: str,
    ny_manifest: Mapping[str, Any],
) -> None:
    """Nekar hårt (HTTP 409) att flytta skarpt projekt till utkast, grindunderkänd eller stängd S3-geografi."""
    if manifest_status(ny_manifest) == STATUS_UTKAST:
        raise ProjektflyttFel(
            f"Målgeografin {ny_ref} har status 'utkast' och kan inte användas för projektflytt. "
            "Publicera geografin med godkänd kvalitetsgrind (floden geografi publicera) först.",
            status_kod=409,
        )
    if ar_geografi_grind_underkand(geo_rot, ny_manifest):
        raise ProjektflyttFel(
            f"Målgeografin {ny_ref} har underkänd kvalitetsgrind och kan inte användas för projektflytt. "
            "Åtgärda kvalitetsfelen och publicera en godkänd version först.",
            status_kod=409,
        )
    _kontrollera_s3_oppenhet_for_flytt(ny_ref, ny_manifest)


def ar_ren_tillaggsuppdatering(
    gammal_manifest: Mapping[str, Any],
    ny_manifest: Mapping[str, Any],
) -> bool:
    """Sant när gammal och ny geografiversion delar exakt samma K1-rutnät (och ev. S3-rutindex).

    Då är markhöjd, byggnader, sänkgraf och horisont bitidentiska, så projektflytten kan
    gå snabbspåret (0 omräkning, 0 ogiltigförklarade skyfalls-/dagsljuscacher).
    """
    g_lager = gammal_manifest.get("lager")
    n_lager = ny_manifest.get("lager")
    if not isinstance(g_lager, Mapping) or not isinstance(n_lager, Mapping):
        return False
    g_k1 = g_lager.get("k1_rutnat")
    n_k1 = n_lager.get("k1_rutnat")
    if not isinstance(g_k1, Mapping) or not isinstance(n_k1, Mapping):
        return False
    g_sha = g_k1.get("sha256")
    n_sha = n_k1.get("sha256")
    if not isinstance(g_sha, str) or not g_sha or g_sha != n_sha:
        return False
    g_lagr = str(g_k1.get("lagring") or "lokal")
    n_lagr = str(n_k1.get("lagring") or "lokal")
    if g_lagr != n_lagr:
        return False
    if g_k1.get("rutindex_fil") != n_k1.get("rutindex_fil"):
        return False
    return bool(g_k1.get("rutindex_sha256") == n_k1.get("rutindex_sha256"))


def _sammanfatta_tillaggslager_post(
    namn: str,
    status: str,
    g_post: Mapping[str, Any] | None,
    n_post: Mapping[str, Any] | None,
) -> str:
    """Deterministisk svensk sammanfattning av ett nytt/uppdaterat/borttaget tilläggslager."""
    if status == "borttagen" or not isinstance(n_post, Mapping):
        return f"{namn}: borttaget"
    if namn == "trafik":
        n_lank = n_post.get("antal_lankar")
        n_adt = n_post.get("antal_med_adt")
        g_adt = g_post.get("antal_med_adt") if isinstance(g_post, Mapping) else None
        if isinstance(n_lank, int) and isinstance(n_adt, int):
            if status == "uppdaterad" and isinstance(g_adt, int) and g_adt != n_adt:
                return f"{g_adt} → {n_adt} sträckor med ÅDT ({n_lank} väglänkar)"
            return f"{n_lank} väglänkar ({n_adt} med ÅDT)"
        return f"trafiklager ({status})"
    if namn == "skyddad_natur":
        n_sk = n_post.get("antal_skyddade_omraden")
        n_sg = n_post.get("antal_skogliga_varden")
        if isinstance(n_sk, int) and isinstance(n_sg, int):
            return f"{n_sk} skyddade områden, {n_sg} skogliga naturvärden"
        return f"skyddad natur ({status})"
    if namn == "artfynd_publika":
        n_f = n_post.get("antal_publika_fynd")
        n_a = n_post.get("antal_unika_arter")
        if isinstance(n_f, int) and isinstance(n_a, int):
            return f"{n_f} publika fynd ({n_a} arter)"
        return f"publika artfynd ({status})"
    if namn == "vader_luft":
        station = n_post.get("station_namn") or n_post.get("station_id")
        ar = n_post.get("ar")
        if station and ar:
            return f"SMHI {station} ({ar})"
        if station:
            return f"SMHI {station}"
        return f"väder- och bakgrundsluft ({status})"
    if namn == "nmd":
        cell = n_post.get("cell_m")
        buf = n_post.get("buffert_m")
        if isinstance(cell, int | float) and isinstance(buf, int | float):
            return f"NMD marktäcke ({float(cell):g} m, buffert {float(buf):g} m)"
        return f"NMD marktäcke ({status})"
    if namn == "vmi":
        return f"VMI våtmarker ({status})"
    if namn == "tradpunkter":
        n_pt = n_post.get("antal_punkter")
        if isinstance(n_pt, int):
            return f"{n_pt} trädpunkter"
        return f"trädpunkter ({status})"
    if namn in ("sankgraf_k2", "horisont"):
        rutor = n_post.get("rutor")
        if isinstance(rutor, list):
            return f"{len(rutor)} förberäknade rutor"
    return f"{namn} ({status})"


def _berakna_andrade_tillaggslager(
    gammal_manifest: Mapping[str, Any],
    ny_manifest: Mapping[str, Any],
) -> tuple[dict[str, Any], ...]:
    """Listar tilläggslager som tillkommit, uppdaterats eller tagits bort mellan två versioner."""
    g_lager = gammal_manifest.get("lager")
    n_lager = ny_manifest.get("lager")
    g_map: Mapping[str, Any] = g_lager if isinstance(g_lager, Mapping) else {}
    n_map: Mapping[str, Any] = n_lager if isinstance(n_lager, Mapping) else {}

    ut: list[dict[str, Any]] = []
    for namn in sorted((set(g_map) | set(n_map)) - {"k1_rutnat", "radata"}):
        g_post = g_map.get(namn)
        n_post = n_map.get(namn)
        g_sha = str(g_post["sha256"]) if isinstance(g_post, Mapping) and isinstance(g_post.get("sha256"), str) else None
        n_sha = str(n_post["sha256"]) if isinstance(n_post, Mapping) and isinstance(n_post.get("sha256"), str) else None
        if g_sha == n_sha:
            continue
        if g_sha is None and n_sha is not None:
            status = "tillagd"
        elif g_sha is not None and n_sha is not None:
            status = "uppdaterad"
        else:
            status = "borttagen"
        ut.append(
            {
                "lager": namn,
                "status": status,
                "sammanfattning": _sammanfatta_tillaggslager_post(
                    namn,
                    status,
                    g_post if isinstance(g_post, Mapping) else None,
                    n_post if isinstance(n_post, Mapping) else None,
                ),
                "gammal_sha256": g_sha,
                "ny_sha256": n_sha,
            }
        )
    return tuple(ut)


def _verifiera_manifest_snabbt(
    geo_rot: Path,
    ref: str,
    manifest: Mapping[str, Any],
    *,
    bara_lager: Sequence[str] | None = None,
) -> None:
    """Verifierar målgeografins ändrade lokala tilläggslager (O(1) för oförändrad K1 och S3-lager)."""
    gid, gver = tolka_ref(ref)
    lager_map = manifest.get("lager")
    if not isinstance(lager_map, Mapping):
        raise GeografiFel(f"Manifestet för {ref} saknar lager.")
    k1 = lager_map.get("k1_rutnat")
    if not isinstance(k1, Mapping) or not isinstance(k1.get("sha256"), str) or not k1["sha256"]:
        raise GeografiFel(f"Manifestet för {ref} saknar giltigt lager.k1_rutnat.")

    if k1.get("lagring") == "s3":
        rfil = k1.get("rutindex_fil")
        if isinstance(rfil, str) and rfil.strip():
            ri_sokvag = versionsmapp(geo_rot, gid, gver) / rfil.strip()
            if not ri_sokvag.is_file():
                raise GeografiFel(f"Rutindex '{rfil}' saknas för S3-geografin {ref}.")
            forv = k1.get("rutindex_sha256")
            if isinstance(forv, str) and forv and sha256_fil(ri_sokvag) != forv:
                raise GeografiFel(f"Rutindex '{rfil}' i {ref} har ändrad sha256.")
    else:
        lager_mapp(geo_rot, str(k1["sha256"]))

    kontroll_namn = (
        list(bara_lager)
        if bara_lager is not None
        else [n for n in lager_map if n != "k1_rutnat"]
    )
    for namn in kontroll_namn:
        post = lager_map.get(namn)
        if not isinstance(post, Mapping) or post.get("lagring") == "s3":
            continue
        sha = post.get("sha256")
        if not isinstance(sha, str) or not sha:
            continue
        lmapp = lager_mapp(geo_rot, sha)
        if trad_hash(trad_filer(lmapp)) != sha:
            raise GeografiFel(
                f"Lagret '{namn}' i {ref} har ändrats efter mappningen (sha256 stämmer inte)."
            )


def _uppdatera_ekologifraga_vid_tillagg(
    pmapp: Path,
    grot: Path,
    ny_ref: str,
    ny_manifest: Mapping[str, Any],
    projekt: Mapping[str, Any],
    *,
    kommun_konfig: KommunKonfig | None,
    anvand_proj_namn: bool,
) -> list[str]:
    """Uppdaterar enbart `ekologi.toml` vid ren tilläggsuppdatering som berör `nmd`/`vmi`/`tradpunkter`.

    Rör aldrig `skyfall.toml` eller `dagsljus.toml`, så befintliga skyfalls- och dagsljuscacher
    förblir 100 % orörda.
    """
    from kommuner.projekt import (
        _ekologi_natverk,
        _har_ekologi_underlag,
        _rel,
        grundfraga_ref,
    )
    from kommuner.skapa import _toml_str

    fdir = pmapp / "fragor"
    gid, gver = tolka_ref(ny_ref)
    manifest_fil = versionsmapp(grot, gid, gver) / MANIFEST_NAMN
    rel_manifest = _rel(fdir, manifest_fil)
    pid = str(projekt["projekt_id"])
    bef_fil = hitta_grundfraga_fil(pmapp, "ekologi")

    if not _har_ekologi_underlag(ny_manifest):
        return []

    if bef_fil is not None and bef_fil.is_file():
        text = bef_fil.read_text(encoding="utf-8")
        ny_text = text
        # Uppdatera bara manifestpekaren `indata = { geografi = "..." }` och kommentarsraden.
        import re as _re

        ny_text = _re.sub(
            r'indata\s*=\s*\{\s*geografi\s*=\s*"[^"]*"\s*\}',
            f"indata = {{ geografi = {_toml_str(rel_manifest)} }}",
            ny_text,
        )
        if ny_text != text:
            fd, tmp_namn = tempfile.mkstemp(prefix=f".{bef_fil.name}.", suffix=".tmp", dir=str(bef_fil.parent))
            tmp = Path(tmp_namn)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(ny_text)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, bef_fil)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
            return [bef_fil.name]
        return []

    # `nmd` är helt ny i denna version: skapa enbart `ekologi.toml` med samma `bas` och `fokus` som `dagsljus.toml`.
    dag_fil = hitta_grundfraga_fil(pmapp, "dagsljus")
    if dag_fil is None or not dag_fil.is_file():
        return []
    import tomllib as _tomllib

    try:
        dag_data = _tomllib.loads(dag_fil.read_text(encoding="utf-8"))
    except (OSError, _tomllib.TOMLDecodeError):
        return []
    scen_bas = (dag_data.get("scenarier") or {}).get("bas")
    bas_str = scen_bas.get("bas") if isinstance(scen_bas, Mapping) else None
    analyser = dag_data.get("analyser") or []
    fokus_val = next(
        (a.get("fokus") for a in analyser if isinstance(a, Mapping) and isinstance(a.get("fokus"), list)),
        None,
    )
    if not isinstance(bas_str, str) or not isinstance(fokus_val, list):
        return []
    fok = "[" + ", ".join(f"{float(v):.1f}" for v in fokus_val) + "]"
    natverk = _ekologi_natverk(kommun_konfig) if kommun_konfig is not None else "barrskog-nacka"
    scen_fil = pmapp / "scenarier.json"
    scen = json.loads(scen_fil.read_text(encoding="utf-8"))["scenarier"] if scen_fil.is_file() else []
    eko = [
        f"# Ekologi i projektet {pid} (geografin {ny_ref}): nuläget och scenarier.",
        'kontrakt = "K20/v1"',
        f'fraga_id = {_toml_str(grundfraga_ref(pid, "ekologi"))}',
        f'beskrivning = {_toml_str("Ekologisk konnektivitet (skiss) i " + pid)}',
        "",
        "[scenarier.bas]",
        f"bas = {_toml_str(bas_str)}",
    ]
    for s in scen:
        slugg = str(s["slug"])
        eko += [
            "",
            f"[scenarier.{slugg}]",
            f"bas = {_toml_str(bas_str)}",
            f'k9 = [{_toml_str(_rel(fdir, pmapp / s["k9_dagsljus"]))}]',
        ]
    eko += [
        "",
        "[[analyser]]",
        'id = "konnektivitet"',
        'losare = "ekologi.konnektivitet"',
        f"fokus = {fok}",
        f"parametrar = {{ natverk = {_toml_str(natverk)} }}",
        f"indata = {{ geografi = {_toml_str(rel_manifest)} }}",
    ]
    for s in scen:
        slugg = str(s["slug"])
        eko += [
            "",
            "[[jamforelser]]",
            'analys = "konnektivitet"',
            'utdata = "stromtathet"',
            'fore = "bas"',
            f'efter = "{slugg}"',
            "troskel = 0.01",
            "",
            "[[jamforelser]]",
            'analys = "konnektivitet"',
            'utdata = "kansighet"',
            'fore = "bas"',
            f'efter = "{slugg}"',
            "troskel = 0.01",
        ]
    mal = fdir / (f"{grundfraga_ref(pid, 'ekologi')}.toml" if anvand_proj_namn else "ekologi.toml")
    fd, tmp_namn = tempfile.mkstemp(prefix=f".{mal.name}.", suffix=".tmp", dir=str(fdir))
    tmp = Path(tmp_namn)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(eko) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, mal)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return [mal.name]


def hitta_nyare_tillaggs_geografi(
    projekt_mapp: str | Path,
    geo_rot: str | Path,
) -> dict[str, Any] | None:
    """Letar efter en nyare publicerad `vM > vN` av samma geografi med exakt samma `k1_rutnat.sha256`.

    Returnerar `None` om projektet redan ligger på senaste kompatibla versionen, om ingen nyare
    publicerad version har godkänd kvalitetsgrind + identiskt K1-rutnät, eller om inga
    tilläggslager har tillkommit/uppdaterats.
    """
    pmapp = Path(projekt_mapp)
    grot = Path(geo_rot)
    try:
        projekt = las_projekt(pmapp)
    except (SkapaFel, OSError, ValueError):
        return None
    fran_ref = str(projekt.get("geografi", "")).strip()
    if not fran_ref:
        return None
    try:
        geo_id, nu_ver = tolka_ref(fran_ref, tillat_utkast=False)
        gammal_manifest, _ = las_manifest(grot, fran_ref, verifiera=False)
    except GeografiFel:
        return None

    nu_nr = int(nu_ver[1:])
    kalla_ar_s3 = ar_s3_geografi(gammal_manifest)
    versioner = lista_versioner(grot, geo_id, inkludera_utkast=False)
    for ver in reversed(versioner):
        ver_nr = int(ver[1:])
        if ver_nr <= nu_nr:
            break
        kand_ref = f"{geo_id}@{ver}"
        try:
            kand_manifest, kand_sha = las_manifest(grot, kand_ref, verifiera=False)
        except GeografiFel:
            continue
        if manifest_status(kand_manifest) != STATUS_PUBLICERAD:
            continue
        kand_ar_s3 = ar_s3_geografi(kand_manifest)
        # P0-4: erbjud ALDRIG en stängd S3-version i 1-klicksknappen (skulle bricka projektet med HTTP 409).
        if (kalla_ar_s3 or kand_ar_s3) and (
            _ar_s3_geografi_stangd_for_flytt(kand_manifest)
            or _geografi_oppenhet_stangd(grot, kand_ref)
        ):
            continue
        if ar_geografi_grind_underkand(grot, kand_manifest):
            continue
        grind = kand_manifest.get("kvalitetsgrind")
        if not kand_ar_s3 and isinstance(grind, Mapping) and grind.get("godkand") is not True:
            continue
        if not ar_ren_tillaggsuppdatering(gammal_manifest, kand_manifest):
            continue
        andrade = _berakna_andrade_tillaggslager(gammal_manifest, kand_manifest)
        if not andrade:
            continue
        sammanfattning = "; ".join(f"{p['lager']}: {p['sammanfattning']}" for p in andrade)
        return {
            "ref": kand_ref,
            "version": ver,
            "fran_ref": fran_ref,
            "manifest_sha256": kand_sha,
            "geometri_oforandrad": True,
            "andrade_lager": [str(p["lager"]) for p in andrade],
            "andrade_tillaggslager": [dict(p) for p in andrade],
            "sammanfattning": sammanfattning,
            "oppen_for_mcp": bool(kand_manifest.get("oppen_for_mcp")),
        }
    return None


def _los_k1_mapp_for_diff(
    geo_rot: Path,
    ref: str,
    manifest: Mapping[str, Any],
    avgr: Rektangel,
    *,
    konfig: Mapping[str, Any] | None = None,
    lagring: Any | None = None,
    cache_rot: Path | None = None,
) -> Path:
    """Returnerar lokal K1-katalog för nuläges-diff; materialiserar S3-rutor on-demand vid behov."""
    if ar_s3_geografi(manifest):
        from geografi.s3_rutkalla import sakerstall_rutor_lokalt

        eff_konfig = (
            konfig if konfig is not None else (_las_lokal_konfig_fallback() if lagring is None else {})
        )
        vy = sakerstall_rutor_lokalt(
            geo_rot,
            manifest,
            avgr,
            buffert_m=0.0,
            lager=("k1",),
            lagring=lagring,
            cache_rot=cache_rot,
            konfig=eff_konfig,
        )
        return vy.k1_rot
    return lager_mapp(geo_rot, str(manifest["lager"]["k1_rutnat"]["sha256"]))


def torrkor_projektflytt(
    projekt_mapp: str | Path,
    geo_rot: str | Path,
    ny_geografi_ref: str,
    *,
    inkluder_skyfall: bool = True,
    regn_mm: float | None = None,
    max_skyfall_celler: int = MAX_TORRKOR_SKYFALL_CELLER,
    tillat_utkast: bool = False,
    konfig: Mapping[str, Any] | None = None,
    lagring: Any | None = None,
    cache_rot: Path | None = None,
) -> ProjektflyttDiff:
    """Verifierar målgeografin och beräknar deterministisk nuläges-diff utan att ändra några filer."""
    pmapp = Path(projekt_mapp)
    grot = Path(geo_rot)
    try:
        projekt = las_projekt(pmapp)
    except SkapaFel as exc:
        raise ProjektflyttFel(str(exc), status_kod=404) from exc

    if not isinstance(ny_geografi_ref, str) or not ny_geografi_ref.strip():
        raise ProjektflyttFel(
            "Ange målgeografi som <id>@v<nummer>, t.ex. goteborg-test@v2.", status_kod=400
        )
    ny_ref = ny_geografi_ref.strip()
    try:
        gid, gver = tolka_ref(ny_ref)
    except GeografiFel as exc:
        raise ProjektflyttFel(str(exc), status_kod=400) from exc

    if not tillat_utkast and ar_utkast_version(gver):
        raise ProjektflyttFel(
            f"Målgeografin {ny_ref} har status 'utkast' och kan inte användas för projektflytt. "
            "Publicera geografin med godkänd kvalitetsgrind (floden geografi publicera) först.",
            status_kod=409,
        )
    if not (versionsmapp(grot, gid, gver) / MANIFEST_NAMN).is_file():
        raise ProjektflyttFel(f"Målgeografin {ny_ref} finns inte.", status_kod=404)
    try:
        ny_manifest, ny_sha = las_manifest(grot, ny_ref, verifiera=False)
    except GeografiFel as exc:
        raise ProjektflyttFel(f"Målgeografin {ny_ref} kan inte användas: {exc}", status_kod=409) from exc

    if not tillat_utkast:
        _kontrollera_malgeografi_publicerad(grot, ny_ref, ny_manifest)
    else:
        _kontrollera_s3_oppenhet_for_flytt(ny_ref, ny_manifest)

    fran_ref = str(projekt.get("geografi", "")).strip()
    if not fran_ref:
        raise ProjektflyttFel("Projektet saknar nuvarande geografireferens.", status_kod=409)
    fran_sha_raw = projekt.get("geografi_manifest_sha256")
    fran_sha = str(fran_sha_raw) if isinstance(fran_sha_raw, str) else None

    avgr = _las_rektangel(projekt.get("avgransning_3011"), "projekt.json avgransning_3011")
    poly = projekt_polygon(projekt)
    form: BaseGeometry = poly if poly is not None else box(*avgr)

    ny_grans = _las_rektangel(ny_manifest.get("gransen_3011"), f"{ny_ref} gransen_3011")
    ny_karna = _las_rektangel(ny_manifest.get("karna_3011"), f"{ny_ref} karna_3011")
    if not box(*ny_grans).covers(form):
        raise ProjektflyttFel(
            f"Projektets avgränsning ligger utanför målgeografins ({ny_ref}) yttre gräns "
            f"(EPSG:3011: {', '.join(f'{v:.0f}' for v in ny_grans)}).",
            status_kod=422,
        )
    if ar_s3_geografi(ny_manifest):
        try:
            kontrollera_s3_karnrutor_kvalitet(grot, ny_manifest, avgr, ref=ny_ref)
        except SkapaFel as exc:
            raise ProjektflyttFel(str(exc), status_kod=409) from exc

    varningar: list[str] = []
    inom_karna = bool(box(*ny_karna).covers(form))
    if not inom_karna:
        andel = 100.0 * form.difference(box(*ny_karna)).area / form.area
        varningar.append(
            f"{andel:.0f} % av avgränsningen ligger utanför målgeografins giltiga kärna "
            f"({', '.join(f'{v:.0f}' for v in ny_karna)}): buffertens villkor är inte garanterade."
        )
    if manifest_status(ny_manifest) == STATUS_UTKAST:
        varningar.append(
            f"Målgeografin {ny_ref} har status 'utkast' och är ännu inte publicerad "
            "(endast torrkörning; skarp flytt nekas tills geografin publicerats)."
        )

    try:
        gammal_manifest, _ = las_manifest(grot, fran_ref, verifiera=False)
    except GeografiFel as exc:
        raise ProjektflyttFel(
            f"Nuvarande geografi {fran_ref} kan inte läsas: {exc}",
            status_kod=409,
        ) from exc

    andrade_tillagg = _berakna_andrade_tillaggslager(gammal_manifest, ny_manifest)

    # Snabbspår: ren tilläggsuppdatering (identisk k1_rutnat.sha256 + ev. S3-rutindex) -> 0 omräkning!
    if ar_ren_tillaggsuppdatering(gammal_manifest, ny_manifest):
        try:
            _verifiera_manifest_snabbt(
                grot,
                ny_ref,
                ny_manifest,
                bara_lager=[str(p["lager"]) for p in andrade_tillagg],
            )
        except GeografiFel as exc:
            raise ProjektflyttFel(f"Målgeografin {ny_ref} kan inte användas: {exc}", status_kod=409) from exc

        nan_varn = _nan_varning_for_malgeografi(ny_manifest, (), 0, 0)
        if nan_varn is not None:
            varningar.append(nan_varn)
        return ProjektflyttDiff(
            projekt_id=str(projekt["projekt_id"]),
            fran_geografi=fran_ref,
            till_geografi=ny_ref,
            fran_sha256=fran_sha,
            till_sha256=ny_sha,
            samma_geografi=(fran_ref == ny_ref and fran_sha == ny_sha),
            inom_grans=True,
            inom_karna=inom_karna,
            byggnader=ByggnadsDiff(fore=0, efter=0, delta=0),
            markhojd=MarkhojdDiff(
                antal_celler=0,
                median_m=0.0,
                p95_abs_m=0.0,
                max_abs_m=0.0,
                nan_fore=0,
                nan_efter=0,
            ),
            skyfall=SkyfallDiff(
                beraknad=False,
                orsak_ej_beraknad=(
                    "Geometri och K1-rutnät är bitidentiska (ren tilläggsuppdatering; 0 omräkning)."
                ),
            ),
            nan_varning=nan_varn,
            varningar=tuple(varningar),
            geometri_oforandrad=True,
            andrade_tillaggslager=andrade_tillagg,
        )

    # Full verifiering och deterministisk nuläges-diff när K1-rutnätet har ändrats.
    try:
        ny_manifest, ny_sha = las_manifest(grot, ny_ref, verifiera=True)
    except GeografiFel as exc:
        raise ProjektflyttFel(f"Målgeografin {ny_ref} kan inte användas: {exc}", status_kod=409) from exc

    try:
        k1_fore = _los_k1_mapp_for_diff(
            grot,
            fran_ref,
            gammal_manifest,
            avgr,
            konfig=konfig,
            lagring=lagring,
            cache_rot=cache_rot,
        )
    except (GeografiFel, KeyError, TypeError) as exc:
        raise ProjektflyttFel(
            f"Nuvarande geografi {fran_ref} saknar läsbart K1-rutnät för nuläges-diff: {exc}",
            status_kod=409,
        ) from exc
    try:
        k1_efter = _los_k1_mapp_for_diff(
            grot,
            ny_ref,
            ny_manifest,
            avgr,
            konfig=konfig,
            lagring=lagring,
            cache_rot=cache_rot,
        )
    except (GeografiFel, KeyError, TypeError) as exc:
        raise ProjektflyttFel(
            f"Målgeografin {ny_ref} saknar sitt K1-rutnät: {exc}", status_kod=409
        ) from exc

    try:
        rutor_fore = las_bas_klippt(k1_fore, form)
        rutor_efter = las_bas_klippt(k1_efter, form)
    except ScenarioFel as exc:
        raise ProjektflyttFel(f"Kunde inte läsa K1-rutor inom projektets avgränsning: {exc}", status_kod=409) from exc

    bygg_diff = _berakna_byggnads_diff(rutor_fore, rutor_efter, avgr, form)
    mark_diff, nan_efter_rutor = _berakna_markhojd_diff(
        rutor_fore, rutor_efter, avgr, form, har_polygon=poly is not None
    )
    nan_varn = _nan_varning_for_malgeografi(
        ny_manifest, rutor_efter, mark_diff.nan_efter, nan_efter_rutor
    )
    if nan_varn is not None:
        varningar.append(nan_varn)

    skyfall_diff = _berakna_skyfall_diff(
        pmapp,
        rutor_fore,
        rutor_efter,
        form,
        inkluder_skyfall=inkluder_skyfall,
        regn_mm=regn_mm,
        max_skyfall_celler=max_skyfall_celler,
    )

    return ProjektflyttDiff(
        projekt_id=str(projekt["projekt_id"]),
        fran_geografi=fran_ref,
        till_geografi=ny_ref,
        fran_sha256=fran_sha,
        till_sha256=ny_sha,
        samma_geografi=(fran_ref == ny_ref and fran_sha == ny_sha),
        inom_grans=True,
        inom_karna=inom_karna,
        byggnader=bygg_diff,
        markhojd=mark_diff,
        skyfall=skyfall_diff,
        nan_varning=nan_varn,
        varningar=tuple(varningar),
        geometri_oforandrad=False,
        andrade_tillaggslager=andrade_tillagg,
    )


def _los_kommun(
    projekt: Mapping[str, Any],
    ny_geografi_ref: str,
    *,
    kommun: KommunKonfig | None,
    konfig_rot: Path | None,
) -> KommunKonfig:
    if kommun is not None:
        return kommun
    gid, _ = tolka_ref(ny_geografi_ref)
    rot_kandidater = [r for r in (konfig_rot, _REPO_ROT) if r is not None]
    for rot in rot_kandidater:
        try:
            return hitta_kommun_for_geografi(gid, rot=rot)
        except KommunKonfigFel:
            pass
        kommun_id = projekt.get("kommun")
        if isinstance(kommun_id, str) and kommun_id.strip():
            try:
                return las_kommun(kommun_id.strip(), rot=rot)
            except KommunKonfigFel:
                pass
    raise ProjektflyttFel(
        f"Kunde inte hitta kommunfil för geografin {ny_geografi_ref} (kommun={projekt.get('kommun')!r}).",
        status_kod=409,
    )


def _geografi_oppenhet_stangd(geo_rot: Path, ref: str) -> bool:
    """True om versionsmappens `oppenhet.toml` finns och uttryckligen markerar `oppen != true`."""
    import tomllib as _tomllib

    gid, gver = tolka_ref(ref)
    fil = versionsmapp(geo_rot, gid, gver) / "oppenhet.toml"
    if not fil.is_file():
        return False
    try:
        with fil.open("rb") as fh:
            data = _tomllib.load(fh)
    except (OSError, _tomllib.TOMLDecodeError):
        return True
    return data.get("oppen") is not True


def flytta_projekt(
    projekt_mapp: str | Path,
    geo_rot: str | Path,
    ny_geografi_ref: str,
    *,
    utford_av: str | None = None,
    kommun: KommunKonfig | None = None,
    konfig_rot: Path | None = None,
    inkluder_skyfall: bool = True,
    regn_mm: float | None = None,
    max_skyfall_celler: int = MAX_TORRKOR_SKYFALL_CELLER,
    konfig: Mapping[str, Any] | None = None,
    lagring: Any | None = None,
    cache_rot: Path | None = None,
) -> dict[str, Any]:
    """Flyttar ett projekt aktivt till `ny_geografi_ref` med atomisk uppdatering och flyttlogg.

    - Verifierar målgeografin och beräknar deterministisk nuläges-diff före skrivning
      (snabbspår utan omräkning när `ar_ren_tillaggsuppdatering` är sant).
    - Uppdaterar `projekt.json` atomiskt med ny `geografi`, `geografi_manifest_sha256` och en
      oföränderlig historikpost i `flyttlogg`.
    - Regenererar K20-frågefiler när K1 ändrats; vid ren tilläggsuppdatering lämnas
      `skyfall.toml` och `dagsljus.toml` 100 % orörda så alla cacher förblir giltiga.
    - Bevarar samtliga användarritade K50-scenarier/ritlager (`scenarier.json`, `k9/`,
      kartverktygets scenarier/ritlager) 100 % orörda.
    """
    pmapp = Path(projekt_mapp)
    grot = Path(geo_rot)
    diff = torrkor_projektflytt(
        pmapp,
        grot,
        ny_geografi_ref,
        inkluder_skyfall=inkluder_skyfall,
        regn_mm=regn_mm,
        max_skyfall_celler=max_skyfall_celler,
        tillat_utkast=False,
        konfig=konfig,
        lagring=lagring,
        cache_rot=cache_rot,
    )
    projekt = las_projekt(pmapp)
    ny_ref = diff.till_geografi
    ny_manifest, ny_sha = las_manifest(grot, ny_ref, verifiera=not diff.geometri_oforandrad)
    _kontrollera_malgeografi_publicerad(grot, ny_ref, ny_manifest)

    kommun_konfig: KommunKonfig | None = None
    if not diff.geometri_oforandrad:
        kommun_konfig = _los_kommun(projekt, ny_ref, kommun=kommun, konfig_rot=konfig_rot)
    else:
        try:
            kommun_konfig = _los_kommun(projekt, ny_ref, kommun=kommun, konfig_rot=konfig_rot)
        except ProjektflyttFel:
            kommun_konfig = None

    avgr = _las_rektangel(projekt.get("avgransning_3011"), "projekt.json avgransning_3011")
    ny_grans = _las_rektangel(ny_manifest.get("gransen_3011"), f"{ny_ref} gransen_3011")
    if diff.geometri_oforandrad and isinstance(projekt.get("vatten_ruta_3011"), list) and len(projekt["vatten_ruta_3011"]) == 4:
        vatten_ruta: Rektangel = tuple(float(c) for c in projekt["vatten_ruta_3011"])  # type: ignore[assignment]
    else:
        kontext_m = kommun_konfig.lantmateriet.kontext_m if kommun_konfig is not None else 0.0
        vatten_ruta = _vatten_ruta(avgr, ny_grans, kontext_m)

    # Uppdatera projektets varningar för den nya geografin.
    nya_varningar: list[str] = list(diff.varningar)
    raw_buffert = ny_manifest.get("buffert")
    buffert: Mapping[str, Any] = raw_buffert if isinstance(raw_buffert, Mapping) else {}
    raw_forb = ny_manifest.get("forberakningar")
    forb: Mapping[str, Any] = raw_forb if isinstance(raw_forb, Mapping) else {}
    if bool(buffert.get("tillrinning_nar_kanten")):
        v = (
            "Geografins förberäknade tillrinningsområde når kanten av det mappade området "
            "(forberakningar.tillrinning): skyfallsresultat nära uppströmsgränsen kan sakna tillrinning."
        )
        if v not in nya_varningar:
            nya_varningar.append(v)
    elif not isinstance(forb.get("tillrinning"), Mapping):
        v = (
            "Geografin saknar förberäknad tillrinning i manifestet (forberakningar.tillrinning): "
            "kontrollera att bufferten täcker uppströms avrinningsområde."
        )
        if v not in nya_varningar:
            nya_varningar.append(v)

    loggpost: dict[str, Any] = {
        "fran_geografi": diff.fran_geografi,
        "till_geografi": diff.till_geografi,
        "fran_sha256": diff.fran_sha256,
        "till_sha256": ny_sha,
        "diff_sammanfattning": diff.sammanfattning(),
        "tidpunkt": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    if utford_av is not None:
        loggpost["utford_av"] = str(utford_av)

    tidigare_logg = projekt.get("flyttlogg")
    flyttlogg: list[dict[str, Any]] = (
        [dict(p) for p in tidigare_logg if isinstance(p, Mapping)]
        if isinstance(tidigare_logg, list)
        else []
    )
    flyttlogg.append(loggpost)

    uppdaterat = dict(projekt)
    uppdaterat["geografi"] = ny_ref
    uppdaterat["geografi_manifest_sha256"] = ny_sha
    uppdaterat["vatten_ruta_3011"] = list(vatten_ruta)
    uppdaterat["varningar"] = nya_varningar
    uppdaterat["flyttlogg"] = flyttlogg

    # Atomisk uppdatering av projekt.json (befintliga scenarier.json, k9/ och K50-ritlager rörs aldrig).
    _skriv_json_atomiskt(pmapp / "projekt.json", uppdaterat)

    anvand_proj_namn = (
        (pmapp / "fragor" / f"{diff.projekt_id}-skyfall.toml").is_file()
        and not (pmapp / "fragor" / "skyfall.toml").is_file()
    )
    regenererade_namn: list[str] = []
    if diff.geometri_oforandrad:
        # Snabbspår: lämna skyfall.toml och dagsljus.toml 100 % orörda (0 cache-invalidering).
        # Uppdatera ekologi.toml om något ekologirelevant tilläggslager ändrats (P1-4).
        andrade_namn = {str(p["lager"]) for p in diff.andrade_tillaggslager}
        if andrade_namn & {"nmd", "vmi", "tradpunkter", "skyddad_natur", "artfynd_publika"}:
            regenererade_namn = _uppdatera_ekologifraga_vid_tillagg(
                pmapp,
                grot,
                ny_ref,
                ny_manifest,
                uppdaterat,
                kommun_konfig=kommun_konfig,
                anvand_proj_namn=anvand_proj_namn,
            )
    else:
        assert kommun_konfig is not None
        try:
            skrivna = skriv_fragor(
                pmapp,
                kommun_konfig,
                grot,
                ny_manifest,
                projektbunden_filnamn=anvand_proj_namn,
                konfig=konfig,
                lagring=lagring,
                cache_rot=cache_rot,
            )
            regenererade_namn = [p.name for p in skrivna]
        except (SkapaFel, GeografiFel) as exc:
            _skriv_json_atomiskt(pmapp / "projekt.json", projekt)
            raise ProjektflyttFel(
                f"Projektets frågefiler kunde inte regenereras mot {ny_ref}: {exc}", status_kod=409
            ) from exc

    # Uppdatera alltid oppenhet.toml efter målgeografin (K38 fail-closed när källmetadata saknas).
    kallor = ny_manifest.get("kallor")
    bygg_kalla = kallor.get("byggnader") if isinstance(kallor, Mapping) else None
    hojd_kalla = (
        (kallor.get("hojd") or kallor.get("lantmateriet"))
        if isinstance(kallor, Mapping)
        else None
    )
    oppen = (
        isinstance(bygg_kalla, Mapping)
        and isinstance(hojd_kalla, Mapping)
        and bool(ny_manifest.get("oppen_for_mcp"))
        and not bool(bygg_kalla.get("stangd"))
        and bygg_kalla.get("kalla") != "lokal_fil"
        and not _geografi_oppenhet_stangd(grot, ny_ref)
    )
    licens_str = (
        str(_licens(pmapp, grot, ny_manifest))
        if isinstance(bygg_kalla, Mapping) and isinstance(hojd_kalla, Mapping)
        else "intern"
    )
    kommun_namn = kommun_konfig.namn if kommun_konfig is not None else str(ny_manifest.get("kommun", "kommunen"))
    skriv_oppenhet_toml(
        pmapp,
        oppen=oppen,
        licens=licens_str,
        kalla=f"Projekt i geografin {ny_ref} (härlett ur Lantmäteriet och {kommun_namn}).",
        anledning=(
            "Följer geografin: "
            + (
                "villkoren är kontrollerade."
                if oppen
                else "villkoren är inte kontrollerade, stängt för MCP."
            )
        ),
    )

    return {
        "status": "flyttat",
        "torrkor": False,
        "projekt_id": diff.projekt_id,
        "fran_geografi": diff.fran_geografi,
        "till_geografi": ny_ref,
        "fran_sha256": diff.fran_sha256,
        "till_sha256": ny_sha,
        "geometri_oforandrad": diff.geometri_oforandrad,
        "andrade_tillaggslager": [dict(p) for p in diff.andrade_tillaggslager],
        "diff": diff.till_dict(),
        "flyttlogg_post": loggpost,
        "antal_flyttar": len(flyttlogg),
        "regenererade_fragor": regenererade_namn,
        "varningar": nya_varningar,
    }
