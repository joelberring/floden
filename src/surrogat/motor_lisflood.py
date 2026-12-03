"""Adapter och I/O för LISFLOOD-FP (`LisfloodMotor`, ESRI ASCII-export och `.max`-inläsning)."""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import numpy as np
import rasterio
from numpy.typing import NDArray

from gemensamt.hash import sha256_fil
from gemensamt.regn import RegnFel, RegnSerieK4, skapa_regn_fran_spec
from sankgraf.flodesvagar import MANNING_N_PER_MARKSLAG
from sankgraf.fyllning import berakna_total_regn_m
from sankgraf.hierarki import _applicera_oppningar
from sankgraf.typer import SankGrafFel
from surrogat.kontrakt import (
    MARKSLAG_BYGGNAD,
    MotorKvalitet,
    MotorResultat,
    Mottagare,
    RasterUnderlag,
    SurrogatFel,
    _ar_reell_heltals_dtype,
    _ar_reell_numerisk_dtype,
    _validera_andlig,
    _validera_mottagarlista,
    _validera_text,
    _validera_ut_mapp,
    extrahera_mottagardjup,
)
from testsvit.k1_io import EPSG_SWEREF99_1800, GeoTransformInfo, K1FormatFel
from tvad.lokal_troghet import TvadFel, validera_regnserie

LISFLOOD_ENV_VAR = "FLODEN_LISFLOOD_BIN"
LISFLOOD_NODATA = -9999.0
STANDARD_MANNING_N = 0.030

_HEADER_NYCKLAR = frozenset(
    {
        "ncols",
        "nrows",
        "xllcorner",
        "xllcenter",
        "yllcorner",
        "yllcenter",
        "cellsize",
        "nodata_value",
    }
)


class LisfloodFel(Exception):
    """Fel vid export, körning eller tolkning av resultat för LISFLOOD-FP."""


class LisfloodSaknasFel(LisfloodFel):
    """Kastas när lokal LISFLOOD-FP-binär saknas eller inte är körbar."""


@dataclass(frozen=True)
class LisfloodExportResultat:
    """Sökvägar och SHA-256-kontrollsummor för exporterade LISFLOOD-FP-indata."""

    modell_mapp: Path
    dem_fil: Path
    rain_fil: Path
    par_fil: Path
    dem_sha256: str
    rain_sha256: str
    par_sha256: str
    geo: GeoTransformInfo
    nodata_varde: float = LISFLOOD_NODATA
    manning_fil: Path | None = None
    manning_sha256: str | None = None
    bci_fil: Path | None = None
    bci_sha256: str | None = None
    resroot: str = "res"
    dirroot: str = "utdata"


def _tal(varde: Any, namn: str, *, minst: float | None = None, storre: bool = False) -> float:
    try:
        return _validera_andlig(varde, namn, minst=minst, storre_an_minst=storre)
    except SurrogatFel as exc:
        raise LisfloodFel(str(exc)) from exc


def _validera_fil_sokvag(fil: Any, namn: str) -> Path:
    if not isinstance(fil, str | Path):
        raise LisfloodFel(f"{namn} måste vara str eller Path, fick {type(fil).__name__}.")
    raw_str = fil if isinstance(fil, str) else str(fil)
    if "\x00" in raw_str:
        raise LisfloodFel(f"{namn} får inte innehålla NUL-tecken (\\x00).")
    stripped = raw_str.strip()
    if not stripped or os.path.normpath(stripped) == ".":
        raise LisfloodFel(f"{namn} måste vara en giltig filsökväg (inte tom eller '.').")
    return Path(fil) if isinstance(fil, str) else fil


def _konvertera_mark_z(raw: Any, namn: str = "mark_z") -> NDArray[np.float32]:
    try:
        arr = np.asarray(raw)
    except (TypeError, ValueError) as exc:
        raise LisfloodFel(f"Ogiltig {namn}-array: {exc}.") from exc
    if not _ar_reell_numerisk_dtype(arr.dtype):
        raise LisfloodFel(
            f"{namn} måste ha reell numerisk dtype (float/int, inte bool/complex/str/object), "
            f"fick {arr.dtype}."
        )
    try:
        return np.asarray(arr, dtype=np.float32)
    except (TypeError, ValueError) as exc:
        raise LisfloodFel(f"Kunde inte konvertera {namn} till float32: {exc}.") from exc


def _konvertera_markslag(raw: Any, namn: str = "markslag") -> NDArray[np.uint8]:
    try:
        arr = np.asarray(raw)
    except (TypeError, ValueError) as exc:
        raise LisfloodFel(f"Ogiltig {namn}-array: {exc}.") from exc
    if not _ar_reell_heltals_dtype(arr.dtype):
        raise LisfloodFel(
            f"{namn} måste ha heltalsdtype (inte bool/float/str/object), fick {arr.dtype}."
        )
    try:
        return np.asarray(arr, dtype=np.uint8)
    except (TypeError, ValueError) as exc:
        raise LisfloodFel(f"Kunde inte konvertera {namn} till uint8: {exc}.") from exc


def _normalisera_regnrader(
    regn_mm_h: float | Sequence[float],
    varaktighet_s: float | None,
    regn_tid_s: Sequence[float] | None,
) -> tuple[list[tuple[float, float]], float]:
    if isinstance(regn_mm_h, Sequence) and not isinstance(regn_mm_h, str | bytes):
        if regn_tid_s is None:
            raise LisfloodFel("regn_tid_s måste anges när regn_mm_h är en sekvens.")
        if isinstance(regn_tid_s, str | bytes) or not isinstance(regn_tid_s, Sequence):
            raise LisfloodFel("regn_tid_s måste vara en sekvens av tal.")
        tider = [_tal(t, f"regn_tid_s[{i}]", minst=0.0) for i, t in enumerate(regn_tid_s)]
        intens = [_tal(v, f"regn_mm_h[{i}]", minst=0.0) for i, v in enumerate(regn_mm_h)]
        if len(tider) != len(intens):
            raise LisfloodFel(
                f"regn_tid_s ({len(tider)}) och regn_mm_h ({len(intens)}) måste ha samma längd."
            )
        if len(tider) < 2:
            raise LisfloodFel("Regntidsserien måste innehålla minst två tidpunkter.")
        sim_time = (
            _tal(varaktighet_s, "varaktighet_s", minst=0.0, storre=True)
            if varaktighet_s is not None
            else float(tider[-1])
        )
        try:
            validera_regnserie(tider, intens, sim_time)
        except (TvadFel, SankGrafFel, RegnFel, ValueError) as exc:
            raise LisfloodFel(str(exc)) from exc
        if sim_time < tider[-1]:
            raise LisfloodFel(
                f"varaktighet_s ({sim_time}) får inte vara mindre än sista regntid ({tider[-1]})."
            )
        if sim_time <= 0.0:
            raise LisfloodFel(f"sim_time måste vara > 0 s, fick {sim_time}.")
        return list(zip(tider, intens, strict=True)), sim_time

    if regn_tid_s is not None:
        raise LisfloodFel("regn_tid_s får inte anges tillsammans med skalär regn_mm_h.")
    intens_val = _tal(regn_mm_h, "regn_mm_h", minst=0.0)
    if varaktighet_s is None:
        raise LisfloodFel("varaktighet_s krävs för skalär regn_mm_h.")
    dur_s = _tal(varaktighet_s, "varaktighet_s", minst=0.0, storre=True)
    return [(0.0, intens_val), (dur_s, intens_val)], dur_s


def _skriv_esri_ascii(
    fil: Path,
    matris: NDArray[np.float64],
    geo: GeoTransformInfo,
    nodata_varde: float,
    *,
    varde_format: str = "{:.4f}",
) -> None:
    rader_txt = [
        f"ncols         {geo.bredd}",
        f"nrows         {geo.hojd}",
        f"xllcorner     {geo.x_min:.6f}",
        f"yllcorner     {geo.y_min:.6f}",
        f"cellsize      {geo.pixelstorlek_x:.6f}",
        f"NODATA_value  {nodata_varde:.4f}",
    ]
    for rad in range(geo.hojd):
        rader_txt.append(" ".join(varde_format.format(float(v)) for v in matris[rad, :]))
    fil.write_text("\n".join(rader_txt) + "\n", encoding="utf-8")


def exportera_lisflood_indata(
    mark_z: NDArray[np.floating[Any]],
    geo: GeoTransformInfo,
    regn_mm_h: float | Sequence[float],
    varaktighet_s: float | None,
    ut_mapp: str | Path,
    *,
    regn_tid_s: Sequence[float] | None = None,
    markslag: NDArray[np.uint8] | None = None,
    oppningar: Sequence[Any] = (),
    byggnad_hantering: Literal["nodata", "hojd"] = "nodata",
    byggnad_hojd_m: float = 10.0,
    manning_n: float = STANDARD_MANNING_N,
    manning_tabell: Mapping[int, float] | None = None,
    skriv_manning_raster: bool = False,
    nodata_varde: float = LISFLOOD_NODATA,
    initial_tstep_s: float = 1.0,
    massint_s: float = 60.0,
    saveint_s: float | None = None,
    resroot: str = "res",
    dirroot: str = "utdata",
    losare_lage: Literal["acceleration", "routing"] = "acceleration",
    oppna_rander: bool = True,
) -> LisfloodExportResultat:
    """Exporterar K1-raster och punktregn till LISFLOOD-FP (`.dem`, `.rain`, `.par`, `.bci`)."""
    try:
        ut = _validera_ut_mapp(ut_mapp, "ut_mapp")
    except SurrogatFel as exc:
        raise LisfloodFel(str(exc)) from exc

    geo = _normalisera_geo(geo)

    try:
        z_arr = np.asarray(mark_z)
        if not _ar_reell_numerisk_dtype(z_arr.dtype):
            raise LisfloodFel(
                "mark_z måste ha reell numerisk dtype (float/int, inte bool/complex/str/object), "
                f"fick {z_arr.dtype}."
            )
        if z_arr.ndim != 2:
            raise LisfloodFel(f"mark_z måste vara 2D, fick {z_arr.ndim}D.")
        if z_arr.shape != (geo.hojd, geo.bredd):
            raise LisfloodFel(
                f"mark_z har form {z_arr.shape}, förväntade ({geo.hojd}, {geo.bredd})."
            )
        dem_arr = np.asarray(z_arr, dtype=np.float64).copy()
    except LisfloodFel:
        raise
    except (TypeError, ValueError) as exc:
        raise LisfloodFel(f"Ogiltig mark_z-array: {exc}.") from exc

    x_min = geo.x_min
    dx = geo.pixelstorlek_x
    dy = geo.pixelstorlek_y
    if not math.isclose(dx, dy, rel_tol=1e-9, abs_tol=1e-12):
        raise LisfloodFel(
            f"LISFLOOD-FP ESRI ASCII kräver kvadratiska celler, fick dx={dx}, dy={dy}."
        )

    nodata = _tal(nodata_varde, "nodata_varde")
    eff_manning = _tal(manning_n, "manning_n", minst=0.0, storre=True)
    eff_tstep = _tal(initial_tstep_s, "initial_tstep_s", minst=0.0, storre=True)
    eff_massint = _tal(massint_s, "massint_s", minst=0.0, storre=True)
    eff_bygg_hojd = _tal(byggnad_hojd_m, "byggnad_hojd_m", minst=0.0, storre=True)
    if saveint_s is not None:
        eff_saveint = _tal(saveint_s, "saveint_s", minst=0.0, storre=True)
    else:
        eff_saveint = None
    if byggnad_hantering not in ("nodata", "hojd"):
        raise LisfloodFel(
            f"Ogiltig byggnad_hantering {byggnad_hantering!r}, måste vara 'nodata' eller 'hojd'."
        )
    if losare_lage not in ("acceleration", "routing"):
        raise LisfloodFel(
            f"Ogiltigt losare_lage {losare_lage!r}, måste vara 'acceleration' eller 'routing'."
        )
    try:
        resroot_txt = _validera_text(resroot, "resroot")
        dirroot_txt = _validera_text(dirroot, "dirroot")
    except SurrogatFel as exc:
        raise LisfloodFel(str(exc)) from exc
    if "\x00" in resroot_txt or "\x00" in dirroot_txt:
        raise LisfloodFel("resroot och dirroot får inte innehålla NUL-tecken (\\x00).")

    tabell = dict(MANNING_N_PER_MARKSLAG)
    if manning_tabell is not None:
        if not isinstance(manning_tabell, Mapping):
            raise LisfloodFel("manning_tabell måste vara en Mapping.")
        for kod, val in manning_tabell.items():
            if isinstance(kod, bool | np.bool_):
                raise LisfloodFel(
                    f"Markslagskod i manning_tabell får inte vara bool: {kod!r}."
                )
            if isinstance(kod, float | np.floating) and not math.isfinite(float(kod)):
                raise LisfloodFel(
                    f"Ogiltig markslagskod i manning_tabell: {kod!r}."
                )
            try:
                kod_int = int(kod)
            except (ValueError, TypeError, OverflowError) as exc:
                raise LisfloodFel(
                    f"Ogiltig markslagskod i manning_tabell: {kod!r}."
                ) from exc
            if isinstance(kod, float | np.floating) and kod_int != float(kod):
                raise LisfloodFel(
                    f"Markslagskod i manning_tabell måste vara heltal, fick {kod!r}."
                )
            tabell[kod_int] = _tal(val, f"manning_tabell[{kod!r}]", minst=0.0, storre=True)

    slag_arr: NDArray[np.uint8] | None = None
    if markslag is not None:
        try:
            slag_raw = np.asarray(markslag)
            if np.issubdtype(slag_raw.dtype, np.bool_) or not np.issubdtype(
                slag_raw.dtype, np.integer
            ):
                raise LisfloodFel(
                    f"markslag måste ha heltalsdtype (inte bool/float/str), fick {slag_raw.dtype}."
                )
            slag_arr = np.asarray(slag_raw, dtype=np.uint8)
        except LisfloodFel:
            raise
        except (TypeError, ValueError) as exc:
            raise LisfloodFel(f"Ogiltig markslag-array: {exc}.") from exc
        if slag_arr.ndim != 2 or slag_arr.shape != z_arr.shape:
            raise LisfloodFel(
                f"markslag har form {slag_arr.shape}, förväntade {z_arr.shape}."
            )

    regn_rader, sim_time = _normalisera_regnrader(regn_mm_h, varaktighet_s, regn_tid_s)
    if eff_saveint is None:
        eff_saveint = sim_time

    if isinstance(oppningar, str | bytes):
        raise LisfloodFel("oppningar måste vara en sekvens av öppningsposter, inte str/bytes.")
    try:
        opp_tuple = tuple(oppningar)
    except TypeError as exc:
        raise LisfloodFel(f"oppningar måste vara itererbar: {exc}.") from exc
    if opp_tuple:
        if slag_arr is None:
            raise LisfloodFel("markslag krävs när oppningar anges vid LISFLOOD-export.")
        try:
            z_opp, slag_arr = _applicera_oppningar(
                np.asarray(z_arr, dtype=np.float32), slag_arr, geo, opp_tuple
            )
            dem_arr = np.asarray(z_opp, dtype=np.float64).copy()
        except (SankGrafFel, ValueError, TypeError, AttributeError) as exc:
            raise LisfloodFel(str(exc)) from exc

    giltig_z = np.isfinite(dem_arr)
    if slag_arr is not None:
        bygg_mask = slag_arr == MARKSLAG_BYGGNAD
        if byggnad_hantering == "nodata":
            dem_arr[bygg_mask] = nodata
            giltig_z &= ~bygg_mask
        else:
            dem_arr[bygg_mask & giltig_z] += eff_bygg_hojd
    if not bool(np.any(giltig_z)):
        raise LisfloodFel("Inga giltiga aktiva markceller kvar i DEM efter byggnadshantering.")
    dem_out = np.where(np.isfinite(dem_arr) & giltig_z, dem_arr, nodata)
    if slag_arr is not None and byggnad_hantering == "hojd":
        # Behåll byggnadsceller med giltig ursprungshöjd + pålagd byggnadshöjd
        bygg_giltig = (slag_arr == MARKSLAG_BYGGNAD) & np.isfinite(dem_arr)
        dem_out = np.where(giltig_z | bygg_giltig, dem_arr, nodata)

    try:
        ut.mkdir(parents=True, exist_ok=True)
        (ut / dirroot_txt).mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError) as exc:
        raise LisfloodFel(f"Kunde inte skapa utdatakatalog {ut}: {exc}.") from exc

    dem_fil = ut / "modell.dem"
    _skriv_esri_ascii(dem_fil, dem_out, geo, nodata, varde_format="{:.4f}")

    rain_linjer = [
        "# LISFLOOD-FP punktregn (intensitet mm/h, tid s)",
        f"{len(regn_rader)} seconds",
    ]
    for tid_s, intens_mm_h in regn_rader:
        rain_linjer.append(f"{intens_mm_h:.6f} {tid_s:.3f}")
    rain_fil = ut / "modell.rain"
    rain_fil.write_text("\n".join(rain_linjer) + "\n", encoding="utf-8")

    manning_fil: Path | None = None
    manning_sha256: str | None = None
    if skriv_manning_raster and slag_arr is not None:
        man_arr = np.full(slag_arr.shape, eff_manning, dtype=np.float64)
        for kod_u8 in np.unique(slag_arr):
            kod_i = int(kod_u8)
            if kod_i in tabell:
                man_arr[slag_arr == kod_i] = tabell[kod_i]
        man_arr[~giltig_z] = nodata
        manning_fil = ut / "modell.man"
        _skriv_esri_ascii(manning_fil, man_arr, geo, nodata, varde_format="{:.5f}")
        manning_sha256 = sha256_fil(manning_fil)

    bci_fil: Path | None = None
    bci_sha256: str | None = None
    if oppna_rander:
        x_max = x_min + geo.bredd * dx
        y_min = geo.y_min
        y_max = geo.y_max
        bci_linjer = [
            f"N {x_min:.6f} {x_max:.6f} FREE",
            f"S {x_min:.6f} {x_max:.6f} FREE",
            f"E {y_min:.6f} {y_max:.6f} FREE",
            f"W {y_min:.6f} {y_max:.6f} FREE",
        ]
        bci_fil = ut / "modell.bci"
        bci_fil.write_text("\n".join(bci_linjer) + "\n", encoding="utf-8")
        bci_sha256 = sha256_fil(bci_fil)

    par_linjer = [
        "DEMfile         modell.dem",
        f"resroot         {resroot_txt}",
        f"dirroot         {dirroot_txt}",
        f"sim_time        {sim_time:.3f}",
        f"initial_tstep   {eff_tstep:.3f}",
        f"massint         {eff_massint:.3f}",
        f"saveint         {eff_saveint:.3f}",
        (
            "manningfile     modell.man"
            if manning_fil is not None
            else f"fpfric          {eff_manning:.6f}"
        ),
        "rainfall        modell.rain",
    ]
    if bci_fil is not None:
        par_linjer.append("bcifile         modell.bci")
    par_linjer.append(losare_lage)

    par_fil = ut / "modell.par"
    par_fil.write_text("\n".join(par_linjer) + "\n", encoding="utf-8")

    return LisfloodExportResultat(
        modell_mapp=ut,
        dem_fil=dem_fil,
        rain_fil=rain_fil,
        par_fil=par_fil,
        dem_sha256=sha256_fil(dem_fil),
        rain_sha256=sha256_fil(rain_fil),
        par_sha256=sha256_fil(par_fil),
        geo=geo,
        nodata_varde=nodata,
        manning_fil=manning_fil,
        manning_sha256=manning_sha256,
        bci_fil=bci_fil,
        bci_sha256=bci_sha256,
        resroot=resroot_txt,
        dirroot=dirroot_txt,
    )


def las_esri_ascii_raster(
    fil: str | Path,
) -> tuple[NDArray[np.float32], GeoTransformInfo, float]:
    """Läser ett ESRI ASCII-raster (`.dem`/`.max`) till nord-upp `float32`-array med NaN."""
    sokvag = _validera_fil_sokvag(fil, "fil")
    try:
        ar_fil = sokvag.is_file()
    except (OSError, ValueError) as exc:
        raise LisfloodFel(f"Ogiltig sökväg till ESRI ASCII-fil {sokvag}: {exc}.") from exc
    if not ar_fil:
        raise LisfloodFel(f"ESRI ASCII-filen saknas: {sokvag}.")

    try:
        text = sokvag.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise LisfloodFel(f"Kunde inte läsa ESRI ASCII-filen {sokvag}: {exc}.") from exc
    rader = [rad.strip() for rad in text.splitlines() if rad.strip()]
    if len(rader) < 6:
        raise LisfloodFel(f"För få rader i ESRI ASCII-filen {sokvag}.")

    header: dict[str, float] = {}
    data_start = 0
    for idx, rad in enumerate(rader):
        delar = rad.split()
        if len(delar) == 2 and delar[0].lower() in _HEADER_NYCKLAR:
            nyckel = delar[0].lower()
            if nyckel in header:
                raise LisfloodFel(f"Duplicerad ESRI ASCII-header '{nyckel}' i {sokvag}.")
            try:
                header[nyckel] = float(delar[1])
            except ValueError as exc:
                raise LisfloodFel(
                    f"Ogiltigt tal för header '{nyckel}' i {sokvag}: {delar[1]!r}."
                ) from exc
            data_start = idx + 1
        else:
            break

    for krav in ("ncols", "nrows", "cellsize"):
        if krav not in header:
            raise LisfloodFel(f"ESRI ASCII-filen {sokvag} saknar '{krav}' i headern.")

    har_x_corner = "xllcorner" in header
    har_x_center = "xllcenter" in header
    har_y_corner = "yllcorner" in header
    har_y_center = "yllcenter" in header
    if har_x_corner == har_x_center:
        raise LisfloodFel(f"ESRI ASCII-filen {sokvag} måste ha exakt en av xllcorner/xllcenter.")
    if har_y_corner == har_y_center:
        raise LisfloodFel(f"ESRI ASCII-filen {sokvag} måste ha exakt en av yllcorner/yllcenter.")

    ncols_f = header["ncols"]
    nrows_f = header["nrows"]
    cellsize = header["cellsize"]
    if (
        not math.isfinite(ncols_f)
        or not math.isfinite(nrows_f)
        or ncols_f <= 0
        or nrows_f <= 0
        or int(ncols_f) != ncols_f
        or int(nrows_f) != nrows_f
    ):
        raise LisfloodFel(f"Ogiltiga ncols/nrows i {sokvag}: {ncols_f}, {nrows_f}.")
    ncols = int(ncols_f)
    nrows = int(nrows_f)
    if not math.isfinite(cellsize) or cellsize <= 0.0:
        raise LisfloodFel(f"Ogiltig cellsize i {sokvag}: {cellsize}.")

    nodata = header.get("nodata_value", LISFLOOD_NODATA)
    if not math.isfinite(nodata):
        raise LisfloodFel(f"Ogiltigt NODATA_value i {sokvag}: {nodata}.")

    x_min = (
        header["xllcorner"]
        if har_x_corner
        else header["xllcenter"] - 0.5 * cellsize
    )
    y_min = (
        header["yllcorner"]
        if har_y_corner
        else header["yllcenter"] - 0.5 * cellsize
    )
    if not math.isfinite(x_min) or not math.isfinite(y_min):
        raise LisfloodFel(f"Ogiltig xll/yll-koordinat i {sokvag}.")
    y_max = y_min + nrows * cellsize

    tokens: list[str] = []
    for rad in rader[data_start:]:
        tokens.extend(rad.split())
    forvantat = nrows * ncols
    if len(tokens) != forvantat:
        raise LisfloodFel(
            f"ESRI ASCII-filen {sokvag} har {len(tokens)} datavärden, förväntade {forvantat}."
        )

    try:
        arr = np.asarray([float(tok) for tok in tokens], dtype=np.float64).reshape((nrows, ncols))
    except ValueError as exc:
        raise LisfloodFel(f"Icke-numeriskt rastervärde i {sokvag}: {exc}.") from exc

    nodata_mask = (~np.isfinite(arr)) | np.isclose(arr, nodata, rtol=0.0, atol=1e-6)
    arr = np.where(nodata_mask, np.nan, arr)

    geo = GeoTransformInfo(
        bredd=ncols,
        hojd=nrows,
        x_min=float(x_min),
        y_max=float(y_max),
        pixelstorlek_x=float(cellsize),
        pixelstorlek_y=float(cellsize),
        epsg=EPSG_SWEREF99_1800,
        dtype="float32",
    )
    return arr.astype(np.float32), geo, float(nodata)


def las_lisflood_max_raster(max_fil: str | Path) -> tuple[NDArray[np.float32], GeoTransformInfo]:
    """Läser LISFLOOD-FP `.max` (ESRI ASCII eller GeoTIFF) med NaN för NoData."""
    sokvag = _validera_fil_sokvag(max_fil, "max_fil")
    try:
        ar_fil = sokvag.is_file()
    except (OSError, ValueError) as exc:
        raise LisfloodFel(f"Ogiltig sökväg till resultatfil {sokvag}: {exc}.") from exc
    if not ar_fil:
        raise LisfloodFel(f"Resultatfilen saknas: {sokvag}.")

    if sokvag.suffix.lower() in {".tif", ".tiff"}:
        try:
            with rasterio.open(sokvag) as ds:
                if ds.count < 1:
                    raise LisfloodFel(f"GeoTIFF {sokvag} saknar rasterband.")
                tr = ds.transform
                dx = float(tr.a)
                dy = float(-tr.e)
                if not (math.isfinite(dx) and dx > 0.0 and math.isfinite(dy) and dy > 0.0):
                    raise LisfloodFel(f"Ogiltig geotransform i GeoTIFF {sokvag}: dx={dx}, dy={dy}.")
                epsg = 0
                if ds.crs is not None:
                    parsed_epsg = ds.crs.to_epsg()
                    if parsed_epsg is not None:
                        epsg = int(parsed_epsg)
                if epsg not in (0, EPSG_SWEREF99_1800):
                    raise LisfloodFel(
                        f"GeoTIFF {sokvag} har EPSG:{epsg}, förväntade EPSG:{EPSG_SWEREF99_1800}."
                    )
                band = ds.read(1).astype(np.float64)
                if ds.nodata is not None and math.isfinite(float(ds.nodata)):
                    nd = float(ds.nodata)
                    band = np.where(np.isclose(band, nd, rtol=0.0, atol=1e-6), np.nan, band)
                band = np.where(np.isfinite(band), band, np.nan)
                geo = GeoTransformInfo(
                    bredd=int(ds.width),
                    hojd=int(ds.height),
                    x_min=float(tr.c),
                    y_max=float(tr.f),
                    pixelstorlek_x=dx,
                    pixelstorlek_y=dy,
                    epsg=epsg if epsg != 0 else EPSG_SWEREF99_1800,
                    dtype="float32",
                )
                return band.astype(np.float32), geo
        except LisfloodFel:
            raise
        except Exception as exc:
            raise LisfloodFel(f"Kunde inte läsa GeoTIFF {sokvag}: {exc}.") from exc

    arr, geo, _ = las_esri_ascii_raster(sokvag)
    return arr, geo


def las_lisflood_maxdjup(
    max_fil: str | Path,
    mottagare: Sequence[Mottagare],
    *,
    geo: GeoTransformInfo | None = None,
    markslag: NDArray[np.uint8] | None = None,
) -> dict[str, float]:
    """Läser LISFLOOD-FP `.max` och extraherar mottagardjup med strikt NoData/byggnadskontroll."""
    djup, djup_geo = las_lisflood_max_raster(max_fil)

    if geo is not None:
        geo = _normalisera_geo(geo)
        if (djup_geo.hojd, djup_geo.bredd) != (geo.hojd, geo.bredd):
            raise LisfloodFel(
                f"Rastermått i {max_fil} ({djup_geo.hojd}x{djup_geo.bredd}) matchar inte "
                f"förväntad geo ({geo.hojd}x{geo.bredd})."
            )
        for attr in ("x_min", "y_max", "pixelstorlek_x", "pixelstorlek_y"):
            if not math.isclose(
                float(getattr(djup_geo, attr)),
                float(getattr(geo, attr)),
                rel_tol=0.0,
                abs_tol=1e-6,
            ):
                raise LisfloodFel(
                    f"Geotransform {attr} i {max_fil} ({getattr(djup_geo, attr)}) avviker från "
                    f"förväntad ({getattr(geo, attr)})."
                )

    if markslag is not None:
        try:
            slag_raw = np.asarray(markslag)
            if np.issubdtype(slag_raw.dtype, np.bool_) or not np.issubdtype(
                slag_raw.dtype, np.integer
            ):
                raise LisfloodFel(
                    f"markslag måste ha heltalsdtype (inte bool/float/str), fick {slag_raw.dtype}."
                )
            slag_arr = np.asarray(slag_raw, dtype=np.uint8)
        except LisfloodFel:
            raise
        except (TypeError, ValueError) as exc:
            raise LisfloodFel(f"Ogiltig markslag-array: {exc}.") from exc
        if slag_arr.ndim != 2 or slag_arr.shape != djup.shape:
            raise LisfloodFel(
                f"markslag har form {slag_arr.shape}, förväntade {djup.shape}."
            )
        eff_slag = slag_arr
    else:
        eff_slag = np.zeros(djup.shape, dtype=np.uint8)

    try:
        return extrahera_mottagardjup(djup, eff_slag, djup_geo, mottagare)
    except SurrogatFel as exc:
        raise LisfloodFel(str(exc)) from exc


class LisfloodMotor:
    """Adapter som uppfyller `SkyfallsMotor` ovanpå extern LISFLOOD-FP-binär."""

    def __init__(
        self,
        *,
        binar_sokvag: str | Path | None = None,
        timeout_s: float = 300.0,
        arbets_rot: str | Path | None = None,
        namn: str = "lisflood",
        manning_n: float = STANDARD_MANNING_N,
        byggnad_hantering: Literal["nodata", "hojd"] = "nodata",
        byggnad_hojd_m: float = 10.0,
        skriv_manning_raster: bool = False,
        initial_tstep_s: float = 1.0,
        massint_s: float = 60.0,
        saveint_s: float | None = None,
        losare_lage: Literal["acceleration", "routing"] = "acceleration",
        oppna_rander: bool = True,
    ) -> None:
        try:
            self._namn = _validera_text(namn, "namn")
        except SurrogatFel as exc:
            raise LisfloodFel(str(exc)) from exc
        if binar_sokvag is not None:
            self._binar_sokvag: Path | None = _validera_fil_sokvag(binar_sokvag, "binar_sokvag")
        else:
            self._binar_sokvag = None
        self._timeout_s = _tal(timeout_s, "timeout_s", minst=0.0, storre=True)
        if arbets_rot is not None:
            try:
                self._arbets_rot: Path | None = _validera_ut_mapp(arbets_rot, "arbets_rot")
            except SurrogatFel as exc:
                raise LisfloodFel(str(exc)) from exc
        else:
            self._arbets_rot = None
        self._manning_n = _tal(manning_n, "manning_n", minst=0.0, storre=True)
        if byggnad_hantering not in ("nodata", "hojd"):
            raise LisfloodFel(f"Ogiltig byggnad_hantering: {byggnad_hantering!r}.")
        self._byggnad_hantering: Literal["nodata", "hojd"] = byggnad_hantering
        self._byggnad_hojd_m = _tal(byggnad_hojd_m, "byggnad_hojd_m", minst=0.0, storre=True)
        self._skriv_manning_raster = bool(skriv_manning_raster)
        self._initial_tstep_s = _tal(initial_tstep_s, "initial_tstep_s", minst=0.0, storre=True)
        self._massint_s = _tal(massint_s, "massint_s", minst=0.0, storre=True)
        self._saveint_s = (
            _tal(saveint_s, "saveint_s", minst=0.0, storre=True)
            if saveint_s is not None
            else None
        )
        if losare_lage not in ("acceleration", "routing"):
            raise LisfloodFel(f"Ogiltigt losare_lage: {losare_lage!r}.")
        self._losare_lage: Literal["acceleration", "routing"] = losare_lage
        self._oppna_rander = bool(oppna_rander)

    @property
    def namn(self) -> str:
        """Motorns unika namn."""
        return self._namn

    @property
    def kvalitet(self) -> MotorKvalitet:
        """Motorns beräkningskvalitet (`"2d"`)."""
        return "2d"

    def kor(
        self,
        indata_eller_lapp: RasterUnderlag | Path | str | tuple[Any, Any] | Mapping[str, Any],
        regn_parametrar: Mapping[str, Any] | RegnSerieK4,
        mottagare: Sequence[Mottagare],
        punkt_sha256: str,
    ) -> MotorResultat:
        """Exporterar indata, kör LISFLOOD-FP via `subprocess.run` och läser `.max`."""
        try:
            sha = _validera_text(punkt_sha256, "punkt_sha256")
        except SurrogatFel as exc:
            raise LisfloodFel(str(exc)) from exc
        if "\x00" in sha:
            raise LisfloodFel("punkt_sha256 får inte innehålla NUL-tecken (\\x00).")

        binar = _hitta_lisflood_binar(self._binar_sokvag)
        try:
            mott_lista = _validera_mottagarlista(mottagare)
        except SurrogatFel as exc:
            raise LisfloodFel(str(exc)) from exc
        mark_z, markslag, geo = _tolka_indata_lisflood(indata_eller_lapp)
        regn_mm_h, regn_tid_s, varaktighet_s, total_regn_m = _tolka_regn_lisflood(regn_parametrar)

        t0 = time.perf_counter()
        if self._arbets_rot is not None:
            arbets_mapp = self._arbets_rot / f"lisflood_{sha[:12]}"
            try:
                arbets_mapp.mkdir(parents=True, exist_ok=True)
            except (OSError, ValueError) as exc:
                raise LisfloodFel(f"Kunde inte skapa arbetskatalog {arbets_mapp}: {exc}.") from exc
            return self._kor_i_mapp(
                binar=binar,
                arbets_mapp=arbets_mapp,
                mark_z=mark_z,
                markslag=markslag,
                geo=geo,
                regn_mm_h=regn_mm_h,
                regn_tid_s=regn_tid_s,
                varaktighet_s=varaktighet_s,
                total_regn_m=total_regn_m,
                mottagare=mott_lista,
                sha=sha,
                t0=t0,
            )

        with tempfile.TemporaryDirectory(prefix="floden_lisflood_") as tmp_dir:
            return self._kor_i_mapp(
                binar=binar,
                arbets_mapp=Path(tmp_dir),
                mark_z=mark_z,
                markslag=markslag,
                geo=geo,
                regn_mm_h=regn_mm_h,
                regn_tid_s=regn_tid_s,
                varaktighet_s=varaktighet_s,
                total_regn_m=total_regn_m,
                mottagare=mott_lista,
                sha=sha,
                t0=t0,
            )

    def _kor_i_mapp(
        self,
        *,
        binar: str,
        arbets_mapp: Path,
        mark_z: NDArray[np.float32],
        markslag: NDArray[np.uint8] | None,
        geo: GeoTransformInfo,
        regn_mm_h: float | Sequence[float],
        regn_tid_s: Sequence[float] | None,
        varaktighet_s: float | None,
        total_regn_m: float,
        mottagare: Sequence[Mottagare],
        sha: str,
        t0: float,
    ) -> MotorResultat:
        export = exportera_lisflood_indata(
            mark_z,
            geo,
            regn_mm_h,
            varaktighet_s,
            arbets_mapp,
            regn_tid_s=regn_tid_s,
            markslag=markslag,
            byggnad_hantering=self._byggnad_hantering,
            byggnad_hojd_m=self._byggnad_hojd_m,
            manning_n=self._manning_n,
            skriv_manning_raster=self._skriv_manning_raster,
            initial_tstep_s=self._initial_tstep_s,
            massint_s=self._massint_s,
            saveint_s=self._saveint_s,
            losare_lage=self._losare_lage,
            oppna_rander=self._oppna_rander,
        )

        try:
            proc = subprocess.run(
                [binar, "-v", export.par_fil.name],
                cwd=str(export.modell_mapp),
                capture_output=True,
                text=True,
                timeout=self._timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise LisfloodFel(
                f"LISFLOOD-FP överskred tidsgränsen ({self._timeout_s} s)."
            ) from exc
        except OSError as exc:
            raise LisfloodFel(f"Kunde inte starta LISFLOOD-FP ({binar}): {exc}.") from exc

        if proc.returncode != 0:
            detalj = (proc.stderr or proc.stdout or "").strip()
            raise LisfloodFel(
                f"LISFLOOD-FP avslutades med felkod {proc.returncode}: {detalj}"
            )

        max_fil = _hitta_utdatafil(export, suffixes=(".max", ".max.tif", ".max.tiff"))
        if max_fil is None:
            raise LisfloodFel(
                f"LISFLOOD-FP skapade ingen .max-fil under {export.modell_mapp}."
            )
        djup_map = las_lisflood_maxdjup(max_fil, mottagare, geo=geo, markslag=markslag)

        if markslag is not None and self._byggnad_hantering == "nodata":
            aktiv_mask = (markslag != MARKSLAG_BYGGNAD) & np.isfinite(mark_z)
        else:
            aktiv_mask = np.isfinite(mark_z)
        aktiv_area_m2 = (
            float(np.count_nonzero(aktiv_mask))
            * float(geo.pixelstorlek_x)
            * float(geo.pixelstorlek_y)
        )
        total_regn_in_m3 = total_regn_m * aktiv_area_m2
        mass_fil = _hitta_utdatafil(export, suffixes=(".mass",))
        volymfel_rel = _las_mass_volymfel(mass_fil, total_regn_in_m3) if mass_fil else None

        kortid_s = max(0.0, time.perf_counter() - t0)
        return MotorResultat(
            motor_namn=self._namn,
            kvalitet="2d",
            punkt_sha256=sha,
            djup_per_mottagare_m=djup_map,
            kortid_s=kortid_s,
            volymfel_rel=volymfel_rel,
            varningar=(),
        )


def _hitta_lisflood_binar(binar_sokvag: Path | None) -> str:
    if binar_sokvag is not None:
        kand = str(binar_sokvag)
        if binar_sokvag.is_file() and os.access(binar_sokvag, os.X_OK):
            return str(binar_sokvag)
        funnen = shutil.which(kand)
        if funnen is not None:
            return funnen
        raise LisfloodSaknasFel(
            f"Angiven LISFLOOD-FP-binär hittades inte eller är inte körbar: {kand!r}."
        )

    env_val = os.environ.get(LISFLOOD_ENV_VAR, "").strip()
    if env_val:
        env_path = Path(env_val)
        if env_path.is_file() and os.access(env_path, os.X_OK):
            return str(env_path)
        funnen = shutil.which(env_val)
        if funnen is not None:
            return funnen
        raise LisfloodSaknasFel(
            f"{LISFLOOD_ENV_VAR}={env_val!r} pekar inte på en körbar LISFLOOD-FP-binär."
        )

    funnen = shutil.which("lisflood")
    if funnen is not None:
        return funnen
    raise LisfloodSaknasFel(
        "Ingen lokal LISFLOOD-FP-binär ('lisflood') hittades i PATH och "
        f"{LISFLOOD_ENV_VAR} är inte satt."
    )


def _normalisera_geo(raw_geo: Any) -> GeoTransformInfo:
    for attr in ("bredd", "hojd", "x_min", "y_max", "pixelstorlek_x", "pixelstorlek_y"):
        if not hasattr(raw_geo, attr):
            raise LisfloodFel(f"Ogiltig geo: saknar attribut {attr!r}.")
    try:
        raw_bredd = raw_geo.bredd
        raw_hojd = raw_geo.hojd
        if (
            isinstance(raw_bredd, bool | np.bool_)
            or not isinstance(raw_bredd, int | np.integer)
            or isinstance(raw_hojd, bool | np.bool_)
            or not isinstance(raw_hojd, int | np.integer)
        ):
            raise LisfloodFel(
                f"geo.bredd och geo.hojd måste vara heltal, fick ({raw_bredd!r}, {raw_hojd!r})."
            )
        bredd = int(raw_bredd)
        hojd = int(raw_hojd)
        if hojd <= 0 or bredd <= 0:
            raise LisfloodFel(f"Ogiltiga rastermått: ({hojd}, {bredd}).")
        x_min = _tal(raw_geo.x_min, "geo.x_min")
        y_max = _tal(raw_geo.y_max, "geo.y_max")
        dx = _tal(raw_geo.pixelstorlek_x, "geo.pixelstorlek_x", minst=0.0, storre=True)
        dy = _tal(raw_geo.pixelstorlek_y, "geo.pixelstorlek_y", minst=0.0, storre=True)
        if isinstance(raw_geo, GeoTransformInfo):
            return raw_geo
        raw_epsg = getattr(raw_geo, "epsg", EPSG_SWEREF99_1800)
        if isinstance(raw_epsg, bool | np.bool_) or not isinstance(raw_epsg, int | np.integer):
            raise LisfloodFel(f"geo.epsg måste vara heltal, fick {raw_epsg!r}.")
        return GeoTransformInfo(
            bredd=bredd,
            hojd=hojd,
            x_min=x_min,
            y_max=y_max,
            pixelstorlek_x=dx,
            pixelstorlek_y=dy,
            epsg=int(raw_epsg),
            dtype=str(getattr(raw_geo, "dtype", "float32")),
        )
    except LisfloodFel:
        raise
    except (AttributeError, TypeError, ValueError) as exc:
        raise LisfloodFel(f"Ogiltig geo-specifikation för LISFLOOD-FP: {exc}.") from exc


def _tolka_indata_lisflood(
    indata_eller_lapp: RasterUnderlag | Path | str | tuple[Any, Any] | Mapping[str, Any],
) -> tuple[NDArray[np.float32], NDArray[np.uint8] | None, GeoTransformInfo]:
    mark_z: NDArray[np.float32]
    markslag: NDArray[np.uint8] | None = None
    geo: GeoTransformInfo
    oppningar: tuple[Any, ...] = ()

    if isinstance(indata_eller_lapp, RasterUnderlag):
        try:
            mark_z = _konvertera_mark_z(indata_eller_lapp.mark_z, "mark_z")
            markslag = _konvertera_markslag(indata_eller_lapp.markslag, "markslag")
            geo = _normalisera_geo(indata_eller_lapp.geo)
            raw_opp = getattr(indata_eller_lapp, "oppningar", ())
            if isinstance(raw_opp, str | bytes):
                raise LisfloodFel("oppningar får inte vara str/bytes.")
            oppningar = tuple(raw_opp) if raw_opp is not None else ()
        except LisfloodFel:
            raise
        except (AttributeError, TypeError, ValueError) as exc:
            raise LisfloodFel(f"Ogiltig RasterUnderlag-indata: {exc}.") from exc
    elif isinstance(indata_eller_lapp, Path | str):
        from vatten.blaytor import BlaytorFel, k1_filer, las_k1

        try:
            k1 = las_k1(k1_filer(indata_eller_lapp))
        except (BlaytorFel, K1FormatFel, OSError, ValueError) as exc:
            raise LisfloodFel(f"Kunde inte läsa K1-mapp {indata_eller_lapp}: {exc}.") from exc
        mark_z, markslag, geo = k1.mark_z, k1.markslag, k1.geo
        oppningar = tuple(getattr(k1, "oppningar", ()))
    elif isinstance(indata_eller_lapp, tuple) and len(indata_eller_lapp) == 2:
        k1_obj, lapp_obj = indata_eller_lapp
        if not isinstance(k1_obj, RasterUnderlag):
            raise LisfloodFel("Första elementet i indata-tupel måste uppfylla RasterUnderlag.")
        from lapp.kontrakt import LappFel, ProjektLapp
        from lapp.tillampa import tillampa_lapp

        if not isinstance(lapp_obj, ProjektLapp):
            raise LisfloodFel(
                "Andra elementet i indata-tupel måste vara ProjektLapp, "
                f"fick {type(lapp_obj).__name__}."
            )
        bas_sha = (
            str(lapp_obj.bas_recept[0])
            if lapp_obj.bas_recept
            else str(getattr(lapp_obj, "bas_recept_sha256", "0" * 64))
        )
        geo_k1 = _normalisera_geo(k1_obj.geo)
        k1_mz = _konvertera_mark_z(k1_obj.mark_z, "mark_z")
        k1_oz = _konvertera_mark_z(k1_obj.osakerhet_z, "osakerhet_z")
        k1_slag = _konvertera_markslag(k1_obj.markslag, "markslag")
        try:
            till = tillampa_lapp(
                k1_mz,
                k1_oz,
                k1_slag,
                geo_k1,
                lapp_obj,
                bas_recept_sha256=bas_sha,
                bas_brytlinjer=tuple(getattr(k1_obj, "brytlinjer", ())),
                bas_oppningar=tuple(getattr(k1_obj, "oppningar", ())),
            )
        except (LappFel, ValueError, TypeError, AttributeError) as exc:
            raise LisfloodFel(str(exc)) from exc
        mark_z, markslag, geo = till.mark_z, till.markslag, till.geo
        oppningar = tuple(getattr(till, "oppningar", ()))
    elif isinstance(indata_eller_lapp, Mapping):
        if "mark_z" not in indata_eller_lapp or "geo" not in indata_eller_lapp:
            raise LisfloodFel(
                "Mapping-indata till LisfloodMotor måste innehålla 'mark_z' och 'geo'."
            )
        mark_z = _konvertera_mark_z(indata_eller_lapp["mark_z"], "mark_z")
        raw_slag = indata_eller_lapp.get("markslag")
        markslag = _konvertera_markslag(raw_slag, "markslag") if raw_slag is not None else None
        geo = _normalisera_geo(indata_eller_lapp["geo"])
        raw_opp = indata_eller_lapp.get("oppningar", ())
        if isinstance(raw_opp, str | bytes):
            raise LisfloodFel("oppningar i Mapping-indata får inte vara str/bytes.")
        try:
            oppningar = tuple(raw_opp) if raw_opp is not None else ()
        except TypeError as exc:
            raise LisfloodFel(f"Ogiltig oppningar i Mapping-indata: {exc}.") from exc
    else:
        raise LisfloodFel(
            f"Ogiltig indatatyp till LisfloodMotor.kor: {type(indata_eller_lapp).__name__}."
        )

    if oppningar:
        if markslag is None:
            raise LisfloodFel("markslag krävs när oppningar anges vid LISFLOOD-export.")
        if mark_z.ndim != 2 or mark_z.shape != (geo.hojd, geo.bredd):
            raise LisfloodFel(
                f"mark_z har form {mark_z.shape}, förväntade ({geo.hojd}, {geo.bredd})."
            )
        if markslag.shape != mark_z.shape:
            raise LisfloodFel(
                f"markslag har form {markslag.shape}, förväntade {mark_z.shape}."
            )
        try:
            mark_z, markslag = _applicera_oppningar(mark_z, markslag, geo, oppningar)
        except (SankGrafFel, ValueError, TypeError, AttributeError) as exc:
            raise LisfloodFel(str(exc)) from exc

    return mark_z, markslag, geo


def _tolka_regn_lisflood(
    regn_parametrar: Mapping[str, Any] | RegnSerieK4,
) -> tuple[float | Sequence[float], Sequence[float] | None, float | None, float]:
    if isinstance(regn_parametrar, RegnSerieK4):
        tider = list(regn_parametrar.tid_s)
        intens = list(regn_parametrar.intensitet_mm_h)
        if len(tider) != len(intens) or len(tider) < 2:
            raise LisfloodFel(
                "RegnSerieK4 måste innehålla minst två lika långa tid/intensitet-punkter."
            )
        return (
            intens,
            tider,
            float(tider[-1]),
            float(regn_parametrar.total_djup_mm) / 1000.0,
        )
    if not isinstance(regn_parametrar, Mapping):
        raise LisfloodFel("regn_parametrar måste vara Mapping eller RegnSerieK4.")

    if regn_parametrar.get("regn_tid_s") is not None:
        raw_tid = regn_parametrar["regn_tid_s"]
        raw_int = regn_parametrar.get("regn_intensitet_mm_h", regn_parametrar.get("regn_mm_h"))
        if isinstance(raw_tid, str | bytes) or not isinstance(raw_tid, Sequence):
            raise LisfloodFel("regn_tid_s måste vara en sekvens av tal.")
        if isinstance(raw_int, str | bytes) or not isinstance(raw_int, Sequence):
            raise LisfloodFel("regn_mm_h / regn_intensitet_mm_h måste vara en sekvens av tal.")
        tider = [_tal(t, f"regn_tid_s[{i}]", minst=0.0) for i, t in enumerate(raw_tid)]
        intens = [_tal(v, f"regn_mm_h[{i}]", minst=0.0) for i, v in enumerate(raw_int)]
        if len(tider) != len(intens):
            raise LisfloodFel(
                f"regn_tid_s ({len(tider)}) och regn_mm_h ({len(intens)}) måste ha samma längd."
            )
        if len(tider) < 2:
            raise LisfloodFel("Regntidsserien måste innehålla minst två tidpunkter.")
        raw_slut = regn_parametrar.get("slut_tid_s", regn_parametrar.get("regn_tid_slut_s"))
        slut = (
            _tal(raw_slut, "slut_tid_s", minst=0.0, storre=True)
            if raw_slut is not None
            else float(tider[-1])
        )
        try:
            validera_regnserie(tider, intens, slut)
            total_m = berakna_total_regn_m(list(zip(tider, intens, strict=True)))
        except (TvadFel, SankGrafFel, RegnFel, ValueError) as exc:
            raise LisfloodFel(str(exc)) from exc
        if slut < tider[-1]:
            raise LisfloodFel(
                f"slut_tid_s ({slut}) får inte vara mindre än sista regntid ({tider[-1]})."
            )
        return intens, tider, slut, total_m

    if (
        regn_parametrar.get("regn_id") is not None
        or regn_parametrar.get("aterkomsttid_ar") is not None
    ):
        kw: dict[str, Any] = {}
        try:
            if regn_parametrar.get("regn_id") is not None:
                kw["regn_id"] = _validera_text(regn_parametrar["regn_id"], "regn_id")
        except SurrogatFel as exc:
            raise LisfloodFel(str(exc)) from exc
        if regn_parametrar.get("aterkomsttid_ar") is not None:
            kw["aterkomsttid_ar"] = _tal(
                regn_parametrar["aterkomsttid_ar"], "aterkomsttid_ar", minst=0.0, storre=True
            )
        if regn_parametrar.get("klimatfaktor") is not None:
            kw["klimatfaktor"] = _tal(
                regn_parametrar["klimatfaktor"], "klimatfaktor", minst=0.0, storre=True
            )
        if regn_parametrar.get("varaktighet_min") is not None:
            kw["varaktighet_min"] = _tal(
                regn_parametrar["varaktighet_min"], "varaktighet_min", minst=0.0, storre=True
            )
        try:
            serie = skapa_regn_fran_spec(**kw)
        except (RegnFel, TvadFel, SankGrafFel, ValueError) as exc:
            raise LisfloodFel(str(exc)) from exc
        raw_slut = regn_parametrar.get("slut_tid_s", regn_parametrar.get("regn_tid_slut_s"))
        slut = (
            _tal(raw_slut, "slut_tid_s", minst=0.0, storre=True)
            if raw_slut is not None
            else float(serie.tid_s[-1])
        )
        if slut < serie.tid_s[-1]:
            raise LisfloodFel(
                f"slut_tid_s ({slut}) får inte vara mindre än sista regntid ({serie.tid_s[-1]})."
            )
        return (
            list(serie.intensitet_mm_h),
            list(serie.tid_s),
            slut,
            float(serie.total_djup_mm) / 1000.0,
        )

    dur_s: float | None = None
    if regn_parametrar.get("varaktighet_s") is not None:
        dur_s = _tal(regn_parametrar["varaktighet_s"], "varaktighet_s", minst=0.0, storre=True)
    elif regn_parametrar.get("varaktighet_min") is not None:
        dur_s = (
            _tal(regn_parametrar["varaktighet_min"], "varaktighet_min", minst=0.0, storre=True)
            * 60.0
        )
    elif regn_parametrar.get("regn_tid_slut_s") is not None:
        dur_s = _tal(regn_parametrar["regn_tid_slut_s"], "regn_tid_slut_s", minst=0.0, storre=True)
    elif regn_parametrar.get("slut_tid_s") is not None:
        dur_s = _tal(regn_parametrar["slut_tid_s"], "slut_tid_s", minst=0.0, storre=True)

    if (
        regn_parametrar.get("regn_mm_h") is not None
        or regn_parametrar.get("regn_intensitet_mm_h") is not None
    ):
        raw_i = regn_parametrar.get("regn_mm_h", regn_parametrar.get("regn_intensitet_mm_h"))
        intens_val = _tal(raw_i, "regn_mm_h", minst=0.0)
        if dur_s is None:
            raise LisfloodFel("varaktighet_s eller varaktighet_min krävs för skalär regn_mm_h.")
        raw_slut = regn_parametrar.get("slut_tid_s", regn_parametrar.get("regn_tid_slut_s"))
        slut = (
            _tal(raw_slut, "slut_tid_s", minst=0.0, storre=True)
            if raw_slut is not None
            else dur_s
        )
        if slut < dur_s:
            raise LisfloodFel(f"slut_tid_s ({slut}) får inte vara < varaktighet ({dur_s}).")
        total_m = (intens_val * (dur_s / 3600.0)) / 1000.0
        if slut > dur_s:
            return [intens_val, intens_val, 0.0, 0.0], [0.0, dur_s, dur_s, slut], slut, total_m
        return intens_val, None, dur_s, total_m

    if regn_parametrar.get("regn_mm") is not None:
        regn_mm = _tal(regn_parametrar["regn_mm"], "regn_mm", minst=0.0)
        if dur_s is None:
            raise LisfloodFel("varaktighet_s eller varaktighet_min krävs när regn_mm anges.")
        intens_val = regn_mm / (dur_s / 3600.0)
        raw_slut = regn_parametrar.get("slut_tid_s", regn_parametrar.get("regn_tid_slut_s"))
        slut = (
            _tal(raw_slut, "slut_tid_s", minst=0.0, storre=True)
            if raw_slut is not None
            else dur_s
        )
        if slut < dur_s:
            raise LisfloodFel(f"slut_tid_s ({slut}) får inte vara < varaktighet ({dur_s}).")
        total_m = regn_mm / 1000.0
        if slut > dur_s:
            return [intens_val, intens_val, 0.0, 0.0], [0.0, dur_s, dur_s, slut], slut, total_m
        return intens_val, None, dur_s, total_m

    raise LisfloodFel("regn_parametrar saknar giltig regnspecifikation för LISFLOOD-FP.")


def _hitta_utdatafil(export: LisfloodExportResultat, suffixes: tuple[str, ...]) -> Path | None:
    kataloger = (export.modell_mapp / export.dirroot, export.modell_mapp)
    for kat in kataloger:
        for suf in suffixes:
            kand = kat / f"{export.resroot}{suf}"
            if kand.is_file():
                return kand
    return None


def _las_mass_volymfel(mass_fil: Path, total_regn_in_m3: float) -> float | None:
    try:
        rader = [r.strip() for r in mass_fil.read_text(encoding="utf-8").splitlines() if r.strip()]
    except (OSError, UnicodeDecodeError):
        return None
    if len(rader) < 2:
        return None
    kolumner = [k.lower() for k in rader[0].split()]
    if "verror" not in kolumner:
        return None
    idx_verr = kolumner.index("verror")
    idx_vol = kolumner.index("vol") if "vol" in kolumner else None
    sista = rader[-1].split()
    if idx_verr >= len(sista):
        return None
    try:
        verror = float(sista[idx_verr])
    except ValueError:
        return None
    if not math.isfinite(verror):
        return None
    namnare = total_regn_in_m3
    if namnare <= 0.0 and idx_vol is not None and idx_vol < len(sista):
        try:
            vol_val = float(sista[idx_vol])
            if math.isfinite(vol_val) and vol_val > 0.0:
                namnare = vol_val
        except ValueError:
            pass
    if not (math.isfinite(namnare) and namnare > 0.0):
        return None
    return abs(verror) / namnare
