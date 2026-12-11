# Copyright (C) Floden-projektet. Licens: GPL-3.0-or-later.
"""Snabbläge för punktvis Nord2000-beräkning (``full`` 27 tersband eller ``oktav`` 8 oktavband).

Anropar befintlig ``Nord2000Karna`` och ``sammansattning.terrangeffekt`` för utvalda
kritiska punkter utan att ändra delmodell 3–6 eller sammansättningen.

``NORD2000_KONFORM`` är alltid ``False``.
"""

from __future__ import annotations

import math
import os
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

import numpy as np
from numpy.typing import NDArray

from buller.akustik.band import a_vagning_db
from buller.akustik.baslinje import BaslinjeKarna
from buller.banor.banfinnare import bygg_banuppsattning
from buller.nord2000 import delmodell8
from buller.nord2000.karna import (
    Nord2000Karna,
    luftabsorption_monoton_db,
    sfarisk_spridning_db,
)
from buller.nord2000.refraktion import Atmosfar, atmosfar_ur_vader
from buller.nord2000.sammansattning import forberakna_profilgeometri, terrangeffekt
from buller.nord2000.terrang_forenkling import REGLER_TC_101327, forenkla_terrang
from buller.rust_brygga import kor_scen_rust, rust_tillganglig
from buller.scen.bullerscen import Bullerscen
from buller.typer import (
    ANTAL_BAND,
    BullerFel,
    Flyttal,
    Kallsegment,
    Mottagare,
    Terrangprofil,
    Vader,
)

NORD2000_KONFORM: Final[bool] = False

# Exakta oktavbandscentra 63..8000 Hz i Nord2000:s frekvenssystem 10^((nr + 13) / 10).
_OKTAV_TERSNR: Final[tuple[int, ...]] = (5, 8, 11, 14, 17, 20, 23, 26)
OKTAVBAND_NOMINELLA_HZ: Final[tuple[float, ...]] = (
    63.0, 125.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0
)
# Partitionsintervall över de 27 tersbanden (25..10000 Hz): 25–40 Hz energisummeras in i 63 Hz.
OKTAVBAND_TERSSLICES: Final[tuple[slice, ...]] = (
    slice(0, 6),   # 25, 31.5, 40, 50, 63, 80 -> 63 Hz
    slice(6, 9),   # 100, 125, 160 -> 125 Hz
    slice(9, 12),  # 200, 250, 315 -> 250 Hz
    slice(12, 15), # 400, 500, 630 -> 500 Hz
    slice(15, 18), # 800, 1000, 1250 -> 1000 Hz
    slice(18, 21), # 1600, 2000, 2500 -> 2000 Hz
    slice(21, 24), # 3150, 4000, 5000 -> 4000 Hz
    slice(24, 27), # 6300, 8000, 10000 -> 8000 Hz
)
_OKTAV_REPRESENTANT_IDX: Final[tuple[int, ...]] = (4, 7, 10, 13, 16, 19, 22, 25)

STANDARD_VADER_SKISS: Final[Vader] = Vader(temperatur_c=10.0, relativ_fuktighet_procent=70.0)


@dataclass(frozen=True)
class SnabblageResultat:
    """Resultat från punktvis Nord2000-beräkning i ``full``- eller ``oktav``-läge."""

    lage: Literal["full", "oktav"]
    mottagare_id: NDArray[np.int64]
    niva_a_db: Flyttal
    per_band_db: Flyttal  # (n_mottagare, 27) för "full" eller (n_mottagare, 8) för "oktav"
    frekvenser_hz: Flyttal
    nord2000_konform: bool
    antal_banor: int
    antal_reservbanor: int
    kortid_s: float
    varningar: tuple[str, ...]


def exakta_oktavfrekvenser_hz() -> Flyttal:
    """Exakta mittfrekvenser för 8 oktavband (63..8000 Hz) enligt Nord2000, form (8,)."""
    nr = np.asarray(_OKTAV_TERSNR, dtype=np.float64)
    out: Flyttal = 10.0 ** ((nr + 13.0) / 10.0)
    return out


def aggregera_emission_oktav_db(
    lw_27_db: Flyttal,
    a_vagning_27_db: Flyttal | None = None,
) -> Flyttal:
    """Energisummerar A-vägd emission från 27 tersband till 8 oktavband (63..8000 Hz).

    Banden 25–40 Hz energisummeras tillsammans med 50–80 Hz in i 63 Hz-bandet.
    Returnerar A-vägd ljudeffektnivå per oktavband i dB(A), form ``(..., 8)``.
    """
    lw = np.asarray(lw_27_db, dtype=np.float64)
    if lw.shape[-1] != ANTAL_BAND:
        raise BullerFel(f"Förväntade {ANTAL_BAND} tersband i sista axeln, fick {lw.shape}.")
    aw = (
        a_vagning_db()
        if a_vagning_27_db is None
        else np.asarray(a_vagning_27_db, dtype=np.float64)
    )
    if aw.shape != (ANTAL_BAND,):
        raise BullerFel(f"a_vagning_27_db ska ha form ({ANTAL_BAND},), fick {aw.shape}.")

    la_27 = lw + aw
    energi_27 = np.where(np.isfinite(la_27), np.power(10.0, la_27 / 10.0), 0.0)
    band_energier = [np.sum(energi_27[..., sl], axis=-1) for sl in OKTAVBAND_TERSSLICES]
    e_okt = np.stack(band_energier, axis=-1)
    with np.errstate(divide="ignore"):
        out: Flyttal = np.where(e_okt > 0.0, 10.0 * np.log10(e_okt), -np.inf)
    return out


def _overforing_oktav_db(
    karna: Nord2000Karna,
    profil: Terrangprofil,
    atmosfar: Atmosfar,
    f_okt: Flyttal,
    pg: object | None = None,
) -> Flyttal:
    """Räknar utbredning ``L_p - L_W`` per oktavband via ``sammansattning.terrangeffekt``."""
    if pg is None:
        pg = forberakna_profilgeometri(profil)
    effekt = terrangeffekt(
        f_okt,
        profil,
        atmosfar,
        karna.val(),
        profilgeometri=pg,  # type: ignore[arg-type]
    )
    terrang = effekt.delta_l_db
    if karna.delmodell8 != "utelamna" and atmosfar.har_refraktion:
        dl8 = delmodell8.flera_markreflexer(f_okt, profil, atmosfar, karna.delmodell8)
        if dl8.bidrar:
            terrang = delmodell8.energisumma_db(terrang, dl8.delta_l_db)
    r_sr = pg.geo.r_sr_m  # type: ignore[attr-defined]
    spridning = sfarisk_spridning_db(r_sr)
    luft_fn = luftabsorption_monoton_db if karna.luftabsorption == "monoton" else None
    if luft_fn is not None:
        luft = luft_fn(
            f_okt,
            r_sr,
            atmosfar.temperatur_luft_c,
            atmosfar.relativ_fuktighet_procent,
            atmosfar.lufttryck_kpa,
        )
    else:
        from buller.nord2000.luftabsorption import luftabsorption_db

        luft = luftabsorption_db(
            f_okt,
            r_sr,
            atmosfar.temperatur_luft_c,
            atmosfar.relativ_fuktighet_procent,
            atmosfar.lufttryck_kpa,
        )
    out: Flyttal = spridning + luft + terrang
    return out


def _ar_homogent_vader(vader: Vader) -> bool:
    return (
        float(vader.vind_m_s) == 0.0
        and float(vader.dt_dz_k_m) == 0.0
        and float(vader.std_vind_m_s) == 0.0
        and float(vader.std_dt_dz_k_m) == 0.0
    )


def berakna_punkter_nord2000(
    scen: Bullerscen,
    mottagare: Sequence[Mottagare],
    kallor: Sequence[Kallsegment],
    lw_27_db: Flyttal,
    *,
    lage: Literal["full", "oktav"] = "oktav",
    vaderklasser: Sequence[Vader] | None = None,
    maxradie_m: float = 2000.0,
    reflexordning: int = 1,
    egen_fasad_reflex: bool = False,
    steg_m: float = 4.0,
    okand_klass: str | None = None,
    karna: Nord2000Karna | None = None,
    felgrans_db: float = 0.25,
    anvand_rust: bool | None = None,
    tradar: int | None = None,
) -> SnabblageResultat:
    """Beräknar utvalda mottagare med Nord2000-kärnan i ``full`` (27 band) eller ``oktav`` (8 band).

    I ``oktav``-läge används 8 oktavband (63..8000 Hz, där 25–40 Hz energisummeras in i
    63 Hz) och 1–2 ``Vader``-klasser. Fall utanför ``Nord2000Karna``:s nuvarande
    delmodelltäckning räknas deterministiskt med ``BaslinjeKarna`` och redovisas i
    ``antal_reservbanor``. För större punktmängder (``> 64`` par) används den befintliga
    kompilerade Rust-kärnan automatiskt när ``karna is None`` och vädret är homogent
    (eller enligt ``anvand_rust``).
    """
    t0 = time.perf_counter()
    if lage not in ("full", "oktav"):
        raise BullerFel(f"Okänt snabbläge {lage!r}; förväntade 'full' eller 'oktav'.")

    mott_t = tuple(mottagare)
    kall_t = tuple(kallor)
    lw = np.asarray(lw_27_db, dtype=np.float64)
    if lw.shape != (len(kall_t), ANTAL_BAND):
        raise BullerFel(
            f"lw_27_db ska ha form ({len(kall_t)}, {ANTAL_BAND}), fick {lw.shape}."
        )

    vader_t: tuple[Vader, ...] = (
        (STANDARD_VADER_SKISS,) if vaderklasser is None else tuple(vaderklasser)
    )
    if not vader_t:
        raise BullerFel("Minst en Vader-klass måste anges.")
    if lage == "oktav" and len(vader_t) > 2:
        raise BullerFel(
            f"Oktav-snabbläget stöder 1–2 Vader-klasser för snabb punktomräkning, "
            f"fick {len(vader_t)}."
        )
    viktsumma = sum(float(v.vikt) for v in vader_t)
    if not math.isfinite(viktsumma) or abs(viktsumma - 1.0) > 1.0e-6:
        raise BullerFel(f"Väderklassernas vikter måste summera till 1,0, fick {viktsumma:g}.")

    karna_obj = karna if karna is not None else Nord2000Karna()
    if karna_obj.nord2000_konform is not False:
        raise BullerFel("Hård invariant bruten: nord2000_konform måste vara False.")

    n_m = len(mott_t)
    aw = a_vagning_db()
    f_frek = (
        exakta_oktavfrekvenser_hz()
        if lage == "oktav"
        else np.asarray(
            10.0 ** ((np.arange(1, ANTAL_BAND + 1, dtype=np.float64) + 13.0) / 10.0),
            dtype=np.float64,
        )
    )
    n_band = int(f_frek.shape[0])

    if n_m == 0 or len(kall_t) == 0:
        return SnabblageResultat(
            lage=lage,
            mottagare_id=np.asarray([m.id for m in mott_t], dtype=np.int64),
            niva_a_db=np.full(n_m, -np.inf, dtype=np.float64),
            per_band_db=np.full((n_m, n_band), -np.inf, dtype=np.float64),
            frekvenser_hz=f_frek,
            nord2000_konform=NORD2000_KONFORM,
            antal_banor=0,
            antal_reservbanor=0,
            kortid_s=round(time.perf_counter() - t0, 4),
            varningar=(),
        )

    ska_anvanda_rust = (
        (n_m * len(kall_t) > 64 if anvand_rust is None else anvand_rust)
        and karna is None
        and rust_tillganglig()
        and all(_ar_homogent_vader(v) for v in vader_t if float(v.vikt) > 0.0)
    )
    if ska_anvanda_rust:
        if lage == "oktav":
            w_okt = aggregera_emission_oktav_db(lw, aw)
            lw_rust = np.full_like(lw, -np.inf)
            for oi, ti in enumerate(_OKTAV_REPRESENTANT_IDX):
                lw_rust[:, ti] = w_okt[:, oi] - aw[ti]
        else:
            lw_rust = lw
        tradar_eff = tradar
        if tradar_eff is None and os.environ.get("OMP_NUM_THREADS") == "1":
            tradar_eff = 1

        energi_a = np.zeros(n_m, dtype=np.float64)
        tot_banor = 0
        tot_reserv = 0
        okant_traff = False
        for vader in vader_t:
            if float(vader.vikt) <= 0.0:
                continue
            r_res = kor_scen_rust(
                scen,
                mott_t,
                kall_t,
                lw_rust,
                vader,
                aw,
                maxradie_m=maxradie_m,
                reflexordning=reflexordning,
                egen_fasad_reflex=egen_fasad_reflex,
                steg_m=steg_m,
                felgrans_db=felgrans_db,
                okand_klass=okand_klass,
                tradar=tradar_eff,
            )
            tot_banor += int(r_res.antal_banor_uppskattad)
            tot_reserv += int(r_res.antal_reservbanor)
            okant_traff = okant_traff or bool(r_res.okant_markslag_traff)
            energi_a += float(vader.vikt) * np.where(
                np.isfinite(r_res.niva_a_db), np.power(10.0, r_res.niva_a_db / 10.0), 0.0
            )

        with np.errstate(divide="ignore"):
            niva_a_db = np.where(energi_a > 0.0, 10.0 * np.log10(energi_a), -np.inf)
        varningar_r: list[str] = []
        if okant_traff:
            varningar_r.append(
                "Utbredningsbanor passerade okänt markslag (K1-kod 0) "
                f"med impedansklass '{okand_klass}'."
            )
        return SnabblageResultat(
            lage=lage,
            mottagare_id=np.asarray([m.id for m in mott_t], dtype=np.int64),
            niva_a_db=niva_a_db,
            per_band_db=np.full((n_m, n_band), np.nan, dtype=np.float64),
            frekvenser_hz=f_frek,
            nord2000_konform=NORD2000_KONFORM,
            antal_banor=tot_banor,
            antal_reservbanor=tot_reserv,
            kortid_s=round(time.perf_counter() - t0, 4),
            varningar=tuple(varningar_r),
        )

    atmosfar_lista = [
        (vader, atmosfar_ur_vader(vader))
        for vader in vader_t
        if float(vader.vikt) > 0.0
    ]

    banuppsattning = bygg_banuppsattning(
        scen,
        mott_t,
        kall_t,
        maxradie_m=maxradie_m,
        reflexordning=reflexordning,
        egen_fasad_reflex=egen_fasad_reflex,
        steg_m=steg_m,
        okand_klass=okand_klass,
    )

    varningar: list[str] = []
    if bool(banuppsattning.okant_markslag.any()):
        n_okant = int(np.count_nonzero(banuppsattning.okant_markslag))
        varningar.append(
            f"{n_okant} utbredningsbanor passerar okänt markslag (K1-kod 0) "
            f"med impedansklass '{okand_klass}'."
        )

    reserv = BaslinjeKarna()
    m_index = {m.id: i for i, m in enumerate(mott_t)}
    k_index = {k.id: i for i, k in enumerate(kall_t)}

    if lage == "oktav":
        w_band_db = aggregera_emission_oktav_db(lw, aw)
        aw_i = np.zeros(n_band, dtype=np.float64)  # A-vägningen är redan inkluderad i w_band_db
    else:
        w_band_db = lw
        aw_i = aw

    energi_per_mott = np.zeros((n_m, n_band), dtype=np.float64)
    reserv_banor = 0
    reserv_orsaker: list[str] = []

    for bana in banuppsattning.banor:
        mi = m_index[bana.mottagare_id]
        ki = k_index[bana.kalla_id]
        w_k = w_band_db[ki]
        if not bool(np.any(np.isfinite(w_k))):
            continue

        profil = (
            forenkla_terrang(bana.profil, REGLER_TC_101327)
            if bana.profil.x_m.shape[0] > 12
            else bana.profil
        )
        pg = forberakna_profilgeometri(profil) if lage == "oktav" else None
        r_loss = (
            bana.reflexforlust_db[list(_OKTAV_REPRESENTANT_IDX)]
            if lage == "oktav"
            else bana.reflexforlust_db
        )

        for vader, atm in atmosfar_lista:
            try:
                if lage == "full":
                    h_db = karna_obj.overforing_db(profil, vader)
                else:
                    h_db = _overforing_oktav_db(karna_obj, profil, atm, f_frek, pg=pg)
            except (BullerFel, ValueError, ZeroDivisionError) as exc:
                reserv_banor += 1
                orsak = str(exc) or type(exc).__name__
                if orsak not in reserv_orsaker:
                    reserv_orsaker.append(orsak)
                h27 = reserv.overforing_db(profil, vader)
                h_db = h27[list(_OKTAV_REPRESENTANT_IDX)] if lage == "oktav" else h27

            tot_db = w_k + aw_i + h_db - r_loss
            energi_per_mott[mi] += float(vader.vikt) * np.where(
                np.isfinite(tot_db), np.power(10.0, tot_db / 10.0), 0.0
            )

    if reserv_banor > 0:
        varningar.append(
            f"{reserv_banor} baneanrop låg utanför Nord2000-kärnans täckning och "
            f"räknades med BaslinjeKarna: {'; '.join(reserv_orsaker[:3])}."
        )

    with np.errstate(divide="ignore"):
        per_band_db = np.where(energi_per_mott > 0.0, 10.0 * np.log10(energi_per_mott), -np.inf)
        tot_energi = np.sum(energi_per_mott, axis=1)
        niva_a_db = np.where(tot_energi > 0.0, 10.0 * np.log10(tot_energi), -np.inf)

    return SnabblageResultat(
        lage=lage,
        mottagare_id=np.asarray([m.id for m in mott_t], dtype=np.int64),
        niva_a_db=niva_a_db,
        per_band_db=per_band_db,
        frekvenser_hz=f_frek,
        nord2000_konform=NORD2000_KONFORM,
        antal_banor=len(banuppsattning.banor),
        antal_reservbanor=reserv_banor,
        kortid_s=round(time.perf_counter() - t0, 4),
        varningar=tuple(varningar),
    )
