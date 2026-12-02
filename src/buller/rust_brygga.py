# Copyright (C) Floden-projektet. Licens: GPL-3.0-or-later.
"""Pythonbrygga till den fristående Rust-kärnan ``buller_karna`` (Spår 4A).

Stöder binär IPC ``FLBK_V01`` med IEEE CRC-32-kontroll i två lägen:
- Läge 1 (``P2P_BATCH``): explicit ``Terrangprofil[]`` + homogen ``Vader[]``
- Läge 2 (``SCEN_KLUSTER``): komplett bullerscen med KD-träklustring och 1:a ordningens reflexer

Kärnan stöder enbart homogen atmosfär (``vind_m_s == 0``, ``dt_dz_k_m == 0``,
``std_vind_m_s == 0``, ``std_dt_dz_k_m == 0``) och avvisar övriga väderklasser rent
med :class:`BullerRustFel`.
"""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import tempfile
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np
from numpy.typing import NDArray

from buller.scen.bullerscen import Bullerscen
from buller.scen.markklass import Markklasstabell, las_markklasstabell
from buller.typer import (
    BullerFel,
    Flyttal,
    Kallsegment,
    Mottagare,
    Terrangprofil,
    Vader,
)

_MAGIC = b"FLBK_V01"
_FORMAT_VERSION = 1
_MODE_P2P_BATCH = 1
_MODE_SCEN_KLUSTER = 2
_HEADER_STRUCT = struct.Struct("<8sIBB2s")
_CRC_STRUCT = struct.Struct("<I")
_VADER_STRUCT = struct.Struct("<12d")
_ANTAL_BAND = 27
_ENV_BINAR = "FLODEN_BULLER_KARNA"
_ENV_LAGE = "FLODEN_BULLER_RUST"


class BullerRustFel(BullerFel, RuntimeError):
    """Fel från eller vid kommunikation med Rust-kärnan ``buller_karna``."""


@dataclass(frozen=True, eq=False)
class RustScenResultat:
    """Resultat från ``kor_scen_rust`` (Läge 2: ``SCEN_KLUSTER``)."""

    niva_a_db: NDArray[np.float64]
    felgrans_db: NDArray[np.float64]
    antal_banor_uppskattad: int
    antal_beraknade_par: int
    antal_reservbanor: int
    okant_markslag_traff: bool


def _ar_korbar_fil(sokvag: Path) -> bool:
    return sokvag.is_file() and os.access(sokvag, os.X_OK)


def hitta_buller_karna(binar: str | Path | None = None) -> Path | None:
    """Lokalisera körbar ``buller_karna``-binär i prioriterad ordning."""
    if binar is not None:
        p = Path(binar).expanduser()
        return p if _ar_korbar_fil(p) else None

    env_sokvag = os.environ.get(_ENV_BINAR, "").strip()
    if env_sokvag:
        p_env = Path(env_sokvag).expanduser()
        if _ar_korbar_fil(p_env):
            return p_env

    kandidater: list[Path] = [
        Path("/usr/local/bin/buller_karna"),
        Path(__file__).resolve().parents[2]
        / "rust"
        / "buller_karna"
        / "target"
        / "release"
        / "buller_karna",
    ]
    for k in kandidater:
        if _ar_korbar_fil(k):
            return k

    i_path = shutil.which("buller_karna")
    if i_path:
        p_which = Path(i_path)
        if _ar_korbar_fil(p_which):
            return p_which

    return None


def rust_tillganglig(binar: str | Path | None = None) -> bool:
    """Returnerar ``True`` om en körbar ``buller_karna``-binär hittas."""
    return hitta_buller_karna(binar) is not None


def rust_lage() -> Literal["auto", "alltid", "av"]:
    """Läser styrning från ``FLODEN_BULLER_RUST`` (``auto``, ``1``/``alltid``, ``0``/``av``)."""
    raw = os.environ.get(_ENV_LAGE, "").strip().lower()
    if raw in ("", "auto"):
        return "auto"
    if raw in ("1", "alltid"):
        return "alltid"
    if raw in ("0", "av"):
        return "av"
    raise ValueError(
        f"Ogiltigt värde för {_ENV_LAGE}: {raw!r} (förväntade 'auto', '1' eller '0')."
    )


def _validera_homogent_vader(vader: Vader, index: int | None = None) -> None:
    prefix = f"Väderklass {index}: " if index is not None else ""
    if vader.vind_m_s != 0.0 or vader.dt_dz_k_m != 0.0:
        raise BullerRustFel(
            f"{prefix}buller_karna stöder enbart homogen atmosfär "
            "(vind_m_s == 0 och dt_dz_k_m == 0)."
        )
    if vader.std_vind_m_s != 0.0 or vader.std_dt_dz_k_m != 0.0:
        raise BullerRustFel(
            f"{prefix}buller_karna stöder inte fluktuerande refraktion "
            "(std_vind_m_s/std_dt_dz_k_m != 0)."
        )


def _packa_vader(buf: bytearray, vader: Vader) -> None:
    buf.extend(
        _VADER_STRUCT.pack(
            float(vader.temperatur_c),
            float(vader.relativ_fuktighet_procent),
            float(vader.lufttryck_kpa),
            float(vader.vind_m_s),
            float(vader.zu_m),
            float(vader.z0_m),
            float(vader.dt_dz_k_m),
            float(vader.std_vind_m_s),
            float(vader.std_dt_dz_k_m),
            float(vader.cv2),
            float(vader.ct2),
            float(vader.vikt),
        )
    )


def _skriv_flbk(sokvag: Path, mode: int, flags: int, kropp: bytes) -> None:
    buf = bytearray()
    buf.extend(_HEADER_STRUCT.pack(_MAGIC, _FORMAT_VERSION, mode, flags, b"\x00\x00"))
    buf.extend(kropp)
    crc = zlib.crc32(buf) & 0xFFFFFFFF
    buf.extend(_CRC_STRUCT.pack(crc))
    sokvag.write_bytes(bytes(buf))


def _las_och_verifiera_flbk(sokvag: Path, forvantat_mode: int) -> memoryview:
    try:
        data = sokvag.read_bytes()
    except OSError as exc:
        raise BullerRustFel(f"Kunde inte läsa utdatafil {sokvag}: {exc}") from exc

    if len(data) < _HEADER_STRUCT.size + _CRC_STRUCT.size:
        raise BullerRustFel(
            f"Trunkerad FLBK_V01-utdatafil ({len(data)} byte)."
        )

    kropp = memoryview(data)[:-4]
    fil_crc = _CRC_STRUCT.unpack_from(data, len(data) - 4)[0]
    ber_crc = zlib.crc32(kropp) & 0xFFFFFFFF
    if fil_crc != ber_crc:
        raise BullerRustFel(
            f"CRC-32-fel i utdatafil: beräknade {ber_crc:#010x}, filen angav {fil_crc:#010x}."
        )

    magic, version, mode, status, _res = _HEADER_STRUCT.unpack_from(kropp, 0)
    if magic != _MAGIC:
        raise BullerRustFel(f"Ogiltig magisk signatur i utdatafil: {magic!r}.")
    if version != _FORMAT_VERSION:
        raise BullerRustFel(f"Okänd formatversion i utdatafil: {version}.")
    if mode != forvantat_mode:
        raise BullerRustFel(
            f"Oväntat läge i utdatafil: fick {mode}, förväntade {forvantat_mode}."
        )
    if status != 0:
        raise BullerRustFel(f"Rust-kärnan returnerade felstatus {status}.")

    return kropp[_HEADER_STRUCT.size :]


def _kor_subproccess(
    exe: Path,
    indata_fil: Path,
    utdata_fil: Path,
    tradar: int | None,
    timeout_s: float | None,
) -> None:
    if tradar is not None and tradar < 1:
        raise BullerRustFel(f"tradar måste vara >= 1, fick {tradar}.")
    if timeout_s is not None and timeout_s <= 0.0:
        raise BullerRustFel(f"timeout_s måste vara > 0, fick {timeout_s}.")

    cmd = [str(exe), str(indata_fil), str(utdata_fil)]
    if tradar is not None:
        cmd.append(str(int(tradar)))

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise BullerRustFel(
            f"buller_karna överskred tidsgränsen ({timeout_s} s)."
        ) from exc
    except OSError as exc:
        raise BullerRustFel(f"Kunde inte starta buller_karna ({exe}): {exc}") from exc

    if proc.returncode != 0:
        detalj = proc.stderr.strip() or proc.stdout.strip() or f"kod {proc.returncode}"
        raise BullerRustFel(f"buller_karna misslyckades: {detalj}")


def berakna_p2p_batch_rust(
    profiler: Sequence[Terrangprofil],
    vaderklasser: Sequence[Vader],
    *,
    forenkla_tc_101327: bool = True,
    tillat_baslinje_reserv: bool = True,
    binar: str | Path | None = None,
    tradar: int | None = None,
    timeout_s: float | None = None,
) -> tuple[NDArray[np.float64], int]:
    """Kör Mode 1 (``P2P_BATCH``) i Rust för alla ``(profil, vader)``-par.

    Returnerar ``(h_db, antal_reservbanor)`` där ``h_db`` har form
    ``(len(profiler), len(vaderklasser), 27)``.
    """
    exe = hitta_buller_karna(binar)
    if exe is None:
        raise BullerRustFel("Ingen körbar buller_karna-binär hittades.")

    for vi, vader in enumerate(vaderklasser):
        _validera_homogent_vader(vader, index=vi)

    n_prof = len(profiler)
    n_vader = len(vaderklasser)

    kropp = bytearray()
    kropp.extend(struct.pack("<II", n_prof, n_vader))
    for vader in vaderklasser:
        _packa_vader(kropp, vader)

    for prof in profiler:
        x = np.ascontiguousarray(prof.x_m, dtype="<f8")
        z = np.ascontiguousarray(prof.z_m, dtype="<f8")
        sigma = np.ascontiguousarray(prof.flodesresistivitet_kNsm4, dtype="<f8")
        rahet = np.ascontiguousarray(prof.rahet_m, dtype="<f8")
        n_pts = int(x.shape[0])
        if (
            z.shape != (n_pts,)
            or sigma.shape != (max(n_pts - 1, 0),)
            or rahet.shape != (max(n_pts - 1, 0),)
        ):
            raise BullerRustFel("Ogiltig fältlängd i Terrangprofil.")
        kropp.extend(
            struct.pack(
                "<Idd",
                n_pts,
                float(prof.kalla_hojd_m),
                float(prof.mottagare_hojd_m),
            )
        )
        kropp.extend(x.tobytes())
        kropp.extend(z.tobytes())
        kropp.extend(sigma.tobytes())
        kropp.extend(rahet.tobytes())

    flags = (1 if forenkla_tc_101327 else 0) | (2 if tillat_baslinje_reserv else 0)

    tmp_dir = Path(tempfile.mkdtemp(prefix="floden_buller_rust_"))
    try:
        in_fil = tmp_dir / "indata.flbk"
        ut_fil = tmp_dir / "utdata.flbk"
        _skriv_flbk(in_fil, _MODE_P2P_BATCH, flags, bytes(kropp))
        _kor_subproccess(exe, in_fil, ut_fil, tradar, timeout_s)
        nyttolast = _las_och_verifiera_flbk(ut_fil, _MODE_P2P_BATCH)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    if len(nyttolast) < 16:
        raise BullerRustFel("Trunkerad nyttolast i Läge 1-utdata.")
    ut_n_prof, ut_n_vader, antal_reservbanor = struct.unpack_from("<IIQ", nyttolast, 0)
    if ut_n_prof != n_prof or ut_n_vader != n_vader:
        raise BullerRustFel(
            f"Oväntad form i Läge 1-utdata: ({ut_n_prof}, {ut_n_vader}) != ({n_prof}, {n_vader})."
        )
    forvantade_bytes = 16 + n_prof * n_vader * _ANTAL_BAND * 8
    if len(nyttolast) != forvantade_bytes:
        raise BullerRustFel(
            f"Fel storlek på Läge 1-utdata: {len(nyttolast)} != {forvantade_bytes}."
        )

    h_db = np.frombuffer(nyttolast[16:], dtype="<f8").astype(np.float64, copy=True)
    return h_db.reshape((n_prof, n_vader, _ANTAL_BAND)), int(antal_reservbanor)


def _bygg_mark_luts(
    tabell: Markklasstabell,
    okand_klass: str | None,
) -> tuple[NDArray[np.float64], NDArray[np.float64], float, float, float, float, bool]:
    sigma_lut, rahet_lut = tabell.uppslag()
    sigma_lut = np.ascontiguousarray(sigma_lut, dtype="<f8")
    rahet_lut = np.ascontiguousarray(rahet_lut, dtype="<f8")

    byggnad_sigma = float(tabell.byggnadsyta.flodesresistivitet_kNsm4)
    byggnad_rahet = float(tabell.byggnadsyta.rahet_m)

    if okand_klass is not None:
        okand_sigma, okand_rahet = tabell.egenskaper_for_impedansklass(okand_klass)
        has_okand = True
    else:
        okand_sigma = float("nan")
        okand_rahet = float("nan")
        has_okand = False

    return (
        sigma_lut,
        rahet_lut,
        byggnad_sigma,
        byggnad_rahet,
        float(okand_sigma),
        float(okand_rahet),
        has_okand,
    )


def kor_scen_rust(
    scen: Bullerscen,
    mottagare: Sequence[Mottagare],
    kallor: Sequence[Kallsegment],
    lw_db: Flyttal,
    vader: Vader,
    a_vagning_db: Flyttal,
    *,
    maxradie_m: float = 2000.0,
    reflexordning: int = 1,
    egen_fasad_reflex: bool = False,
    steg_m: float = 1.0,
    skarm_dx_m: float = 0.01,
    fasadmarginal_m: float = 0.05,
    felgrans_db: float = 0.5,
    ovre_grans_marginal_db: float = 15.0,
    kontrollmottagare_antal: int = 2,
    okand_klass: str | None = None,
    tabell: Markklasstabell | None = None,
    binar: str | Path | None = None,
    tradar: int | None = None,
    timeout_s: float | None = None,
) -> RustScenResultat:
    """Kör Mode 2 (``SCEN_KLUSTER``) i Rust för en hel bullerscen."""
    exe = hitta_buller_karna(binar)
    if exe is None:
        raise BullerRustFel("Ingen körbar buller_karna-binär hittades.")

    _validera_homogent_vader(vader)
    if reflexordning < 0 or reflexordning > 1:
        raise BullerRustFel(
            f"buller_karna stöder reflexordning 0 eller 1, fick {reflexordning}."
        )
    if kontrollmottagare_antal < 0:
        raise BullerRustFel(
            f"kontrollmottagare_antal får inte vara negativt: {kontrollmottagare_antal}."
        )

    a_arr = np.ascontiguousarray(a_vagning_db, dtype="<f8")
    if a_arr.shape != (_ANTAL_BAND,):
        raise BullerRustFel(
            f"a_vagning_db måste ha form ({_ANTAL_BAND},), fick {a_arr.shape}."
        )

    n_k = len(kallor)
    lw_arr = np.ascontiguousarray(lw_db, dtype="<f8")
    if lw_arr.shape != (n_k, _ANTAL_BAND):
        raise BullerRustFel(
            f"lw_db måste ha form ({n_k}, {_ANTAL_BAND}), fick {lw_arr.shape}."
        )

    terrang = np.ascontiguousarray(scen.terrang_rh2000_m, dtype="<f8")
    markslag = np.ascontiguousarray(scen.markslag, dtype=np.uint8)
    if terrang.ndim != 2 or markslag.shape != terrang.shape:
        raise BullerRustFel("Scenens terräng- och markslagsrutnät måste vara 2D med lika form.")
    n_rad, n_kol = int(terrang.shape[0]), int(terrang.shape[1])

    aktiv_tabell = las_markklasstabell() if tabell is None else tabell
    (
        sigma_lut,
        rahet_lut,
        byggnad_sigma,
        byggnad_rahet,
        okand_sigma,
        okand_rahet,
        has_okand,
    ) = _bygg_mark_luts(aktiv_tabell, okand_klass)

    lovstorlek = 8
    kropp = bytearray()
    _packa_vader(kropp, vader)
    kropp.extend(a_arr.tobytes())
    kropp.extend(
        struct.pack(
            "<6d3I3d2I4d",
            float(maxradie_m),
            float(steg_m),
            float(skarm_dx_m),
            float(fasadmarginal_m),
            float(felgrans_db),
            float(ovre_grans_marginal_db),
            int(reflexordning),
            int(kontrollmottagare_antal),
            int(lovstorlek),
            float(scen.e_min_m),
            float(scen.n_max_m),
            float(scen.cell_m),
            n_rad,
            n_kol,
            byggnad_sigma,
            byggnad_rahet,
            okand_sigma,
            okand_rahet,
        )
    )
    kropp.extend(sigma_lut.tobytes())
    kropp.extend(rahet_lut.tobytes())
    kropp.extend(terrang.tobytes())
    kropp.extend(markslag.tobytes())

    byggnad_idx_per_id = {b.id: i for i, b in enumerate(scen.byggnader)}
    kropp.extend(struct.pack("<I", len(scen.byggnader)))
    for bygg in scen.byggnader:
        be = np.ascontiguousarray(bygg.e_m, dtype="<f8")
        bn = np.ascontiguousarray(bygg.n_m, dtype="<f8")
        if be.ndim != 1 or bn.shape != be.shape or be.shape[0] < 3:
            raise BullerRustFel("Byggnadspolygon måste ha minst 3 hörn och lika långa e_m/n_m.")
        n_vert = int(be.shape[0])
        kropp.extend(
            struct.pack(
                "<2dI",
                float(bygg.tak_rh2000_m),
                float(bygg.reflektionsforlust_db),
                n_vert,
            )
        )
        kropp.extend(be.tobytes())
        kropp.extend(bn.tobytes())

    k_e = np.array([k.e_m for k in kallor], dtype="<f8")
    k_n = np.array([k.n_m for k in kallor], dtype="<f8")
    k_h = np.array([k.hojd_over_mark_m for k in kallor], dtype="<f8")
    kropp.extend(struct.pack("<I", n_k))
    kropp.extend(k_e.tobytes())
    kropp.extend(k_n.tobytes())
    kropp.extend(k_h.tobytes())
    kropp.extend(lw_arr.tobytes())

    n_m = len(mottagare)
    m_e = np.array([m.e_m for m in mottagare], dtype="<f8")
    m_n = np.array([m.n_m for m in mottagare], dtype="<f8")
    m_h = np.array([m.hojd_over_mark_m for m in mottagare], dtype="<f8")
    m_b = np.array(
        [
            -1 if m.byggnad_id is None else byggnad_idx_per_id.get(m.byggnad_id, -1)
            for m in mottagare
        ],
        dtype="<i4",
    )
    kropp.extend(struct.pack("<I", n_m))
    kropp.extend(m_e.tobytes())
    kropp.extend(m_n.tobytes())
    kropp.extend(m_h.tobytes())
    kropp.extend(m_b.tobytes())

    flags = (
        (1 if egen_fasad_reflex else 0)
        | (2 if has_okand else 0)
        | 4  # forenkla_tc_101327
        | 8  # tillat_baslinje_reserv
    )

    tmp_dir = Path(tempfile.mkdtemp(prefix="floden_buller_rust_"))
    try:
        in_fil = tmp_dir / "indata.flbk"
        ut_fil = tmp_dir / "utdata.flbk"
        _skriv_flbk(in_fil, _MODE_SCEN_KLUSTER, flags, bytes(kropp))
        _kor_subproccess(exe, in_fil, ut_fil, tradar, timeout_s)
        nyttolast = _las_och_verifiera_flbk(ut_fil, _MODE_SCEN_KLUSTER)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    if len(nyttolast) < 32:
        raise BullerRustFel("Trunkerad nyttolast i Läge 2-utdata.")
    ut_n_m, okant_u8, _pad0, _pad1, _pad2, uppsk, ber, reserv = struct.unpack_from(
        "<I4B3Q", nyttolast, 0
    )
    if ut_n_m != n_m:
        raise BullerRustFel(f"Oväntat antal mottagare i utdata: {ut_n_m} != {n_m}.")
    forvantade_bytes = 32 + n_m * 16
    if len(nyttolast) != forvantade_bytes:
        raise BullerRustFel(
            f"Fel storlek på Läge 2-utdata: {len(nyttolast)} != {forvantade_bytes}."
        )

    niva_bytes = nyttolast[32 : 32 + n_m * 8]
    fel_bytes = nyttolast[32 + n_m * 8 :]
    niva_a_db = np.frombuffer(niva_bytes, dtype="<f8").astype(np.float64, copy=True)
    felgrans_db_ut = np.frombuffer(fel_bytes, dtype="<f8").astype(np.float64, copy=True)

    return RustScenResultat(
        niva_a_db=niva_a_db,
        felgrans_db=felgrans_db_ut,
        antal_banor_uppskattad=int(uppsk),
        antal_beraknade_par=int(ber),
        antal_reservbanor=int(reserv),
        okant_markslag_traff=bool(okant_u8),
    )
