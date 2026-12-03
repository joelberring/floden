"""Tier 3 E2E-tester — parvisa tvärfunktionskombinationer (M1 × M2 × M3)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
import pytest

from gemensamt.hash import sha256_fil
from gemensamt.manifest import KONTRAKT_K0, las_manifest
from lapp.tillampa import tillampa_lapp
from surrogat import (
    BESKED_ETIKETTER,
    ByggbarhetsVillkor,
    FlodenMotor,
    GeometriSpec,
    LatinHypercubeUrval,
    LisfloodMotor,
    MotorIndata,
    MottagarBesked,
    Mottagare,
    ParameterSpec,
    ParametriseradMall,
    SlumpatUrval,
    berakna_punkt_sha256,
    bygg_lapp_och_regn,
    exportera_lisflood_indata,
    klassificera_besked,
    las_esri_ascii_raster,
    skapa_mottagarbesked,
    skriv_forskningsdataset,
)
from tests.surrogat_e2e._stod import (
    A1_INDATA_MAPP,
    REPO_ROT,
    bygg_syntetisk_motor_indata,
    skapa_mock_lisflood_skript,
)

pytestmark = [pytest.mark.tier3]


def _rektangel(e0: float, n0: float, e1: float, n1: float) -> tuple[tuple[float, float], ...]:
    return ((e0, n0), (e1, n0), (e1, n1), (e0, n1))


def _sluttande_avrinnings_indata() -> MotorIndata:
    """16×16-terräng som sluttar från väst (kol 0) mot östlig mottagarsänka (kol 11..13)."""
    hojd, bredd = 16, 16
    kols = np.arange(bredd, dtype=np.float32)[np.newaxis, :]
    rader = np.arange(hojd, dtype=np.float32)[:, np.newaxis]
    # Lätt ränna kring rad 7..8 som lutar mot öster
    mark_z = 12.0 - 0.08 * kols + 0.01 * np.abs(rader - 7.5)
    # Nedströms mottagarsänka i öster (rader 6..9, kol 11..13)
    mark_z[6:10, 11:14] = 10.6
    return bygg_syntetisk_motor_indata(mark_z=mark_z.astype(np.float32))


@pytest.mark.target_milestone("m2")
@pytest.mark.feature("f4", "f2")
def test_f4_f2_mall_till_floden_statisk_forbered_bas_och_noll_delta_cache(
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """`ParametriseradMall` -> `tillampa_lapp` -> `FlodenMotor('statisk')` med cache."""
    bas_sha = "a" * 64
    mall = ParametriseradMall(
        mall_id="statisk_k3",
        bas_recept_sha256=bas_sha,
        parametrar=(
            ParameterSpec("magasin_djup_m", "m", 0.0, 0.8, "magasin_djup_m"),
            ParameterSpec("vall_hojd_m", "m", 0.0, 0.6, "vall_hojd_m"),
        ),
        geometrier={
            # Sluttande västsida (kol 2..4, rader 7..10) så magasinet ändrar lokal topografi
            "magasin_djup_m": GeometriSpec(
                polygon=_rektangel(150002.0, 6576005.0, 150005.0, 6576009.0),
                markslag=4,
            ),
            "vall_hojd_m": GeometriSpec(
                polygon=_rektangel(150002.0, 6576010.0, 150005.0, 6576014.0),
                markslag=3,
            ),
        },
        bas_regn_mm=90.0,
    )
    mott = [
        Mottagare("nytt_mag", "Nytt magasin", 150003.5, 6576007.0, 0.20, radie_m=0.5),
        Mottagare("sanka", "Sänka", 150008.0, 6576008.0, 0.20, radie_m=1.0),
        Mottagare("rygg", "Högrygg", 150014.5, 6576001.5, 0.10, radie_m=0.5),
    ]
    mott_ids = ("nytt_mag", "sanka", "rygg")

    # 1. Aktiv åtgärd: lokal cacheuppdatering ska skilja sig från bas och matcha full körning
    punkt = {"magasin_djup_m": 0.40, "vall_hojd_m": 0.30}
    punkt_sha = berakna_punkt_sha256(mall, punkt, bas_sha)
    lapp, regn = bygg_lapp_och_regn(mall, punkt, bas_sha)
    till = tillampa_lapp(
        syntetisk_motor_indata.mark_z,
        syntetisk_motor_indata.osakerhet_z,
        syntetisk_motor_indata.markslag,
        syntetisk_motor_indata.geo,
        lapp,
        bas_recept_sha256=bas_sha,
    )

    motor_statisk = FlodenMotor("statisk")
    res_bas = motor_statisk.kor(syntetisk_motor_indata, regn, mott, "bas_opatchad")

    cachad_motor = FlodenMotor("statisk")
    cachad_motor.forbered_bas(syntetisk_motor_indata, bas_recept_sha256=bas_sha)
    res_cache = cachad_motor.kor(till, regn, mott, punkt_sha)

    full_indata = MotorIndata(
        mark_z=till.mark_z,
        osakerhet_z=till.osakerhet_z,
        markslag=till.markslag,
        geo=till.geo,
    )
    res_full = FlodenMotor("statisk").kor(full_indata, regn, mott, punkt_sha)

    # Icke-vakuum: K3-lappen måste ge mätbar djupändring mot opatchad baslinje
    assert (
        abs(
            res_full.djup_per_mottagare_m["nytt_mag"]
            - res_bas.djup_per_mottagare_m["nytt_mag"]
        )
        > 0.02
    )
    assert (
        abs(
            res_full.djup_per_mottagare_m["sanka"]
            - res_bas.djup_per_mottagare_m["sanka"]
        )
        > 0.02
    )

    for mid in mott_ids:
        assert res_cache.djup_per_mottagare_m[mid] == pytest.approx(
            res_full.djup_per_mottagare_m[mid], abs=1e-6
        )
    assert res_cache.volymfel_rel is not None and res_cache.volymfel_rel < 1e-12
    assert res_full.volymfel_rel is not None and res_full.volymfel_rel < 1e-12

    # 2. Noll-delta-punkt: andrad_mask är False och cacheträff matchar baslinjen
    punkt_noll = {"magasin_djup_m": 0.0, "vall_hojd_m": 0.0}
    lapp_noll, regn_noll = bygg_lapp_och_regn(mall, punkt_noll, bas_sha)
    till_noll = tillampa_lapp(
        syntetisk_motor_indata.mark_z,
        syntetisk_motor_indata.osakerhet_z,
        syntetisk_motor_indata.markslag,
        syntetisk_motor_indata.geo,
        lapp_noll,
        bas_recept_sha256=bas_sha,
    )
    assert not bool(np.any(till_noll.andrad_mask))

    res_noll_cache = cachad_motor.kor(till_noll, regn_noll, mott, "noll_cache")
    res_noll_bas = motor_statisk.kor(syntetisk_motor_indata, regn_noll, mott, "noll_bas")
    for mid in mott_ids:
        assert res_noll_cache.djup_per_mottagare_m[mid] == pytest.approx(
            res_noll_bas.djup_per_mottagare_m[mid], abs=1e-6
        )


@pytest.mark.target_milestone("m2")
@pytest.mark.feature("f4", "f2")
def test_f4_f2_magasin_och_vall_minskar_nedstroms_djup_i_2d() -> None:
    """Fördröjningsmagasin + skyddsvall minskar nedströmsdjup i `FlodenMotor('2d')`."""
    indata = _sluttande_avrinnings_indata()
    bas_sha = "b" * 64
    mall = ParametriseradMall(
        mall_id="atgard_2d",
        bas_recept_sha256=bas_sha,
        parametrar=(
            ParameterSpec("magasin_djup_m", "m", 0.0, 1.0, "magasin_djup_m"),
            ParameterSpec("vall_hojd_m", "m", 0.0, 1.0, "vall_hojd_m"),
        ),
        geometrier={
            # Uppströms magasin (kol 3..6, rader 5..10)
            "magasin_djup_m": GeometriSpec(
                polygon=_rektangel(150003.0, 6576005.0, 150007.0, 6576011.0),
                markslag=4,
            ),
            # Skyddsvall väster om nedströms mottagare (kol 9..10, rader 4..11)
            "vall_hojd_m": GeometriSpec(
                polygon=_rektangel(150009.0, 6576004.0, 150011.0, 6576012.0),
            ),
        },
        bas_regn_mm=80.0,
        bas_varaktighet_min=15.0,
        efterrinning_s=180.0,
    )
    mott = [
        Mottagare("nedstroms", "Nedströms sänka", 150012.5, 6576008.0, 0.15, radie_m=1.0),
    ]

    lapp_bas, regn_bas = bygg_lapp_och_regn(
        mall, {"magasin_djup_m": 0.0, "vall_hojd_m": 0.0}, bas_sha
    )
    till_bas = tillampa_lapp(
        indata.mark_z,
        indata.osakerhet_z,
        indata.markslag,
        indata.geo,
        lapp_bas,
        bas_recept_sha256=bas_sha,
    )

    lapp_atg, regn_atg = bygg_lapp_och_regn(
        mall, {"magasin_djup_m": 0.50, "vall_hojd_m": 0.50}, bas_sha
    )
    till_atg = tillampa_lapp(
        indata.mark_z,
        indata.osakerhet_z,
        indata.markslag,
        indata.geo,
        lapp_atg,
        bas_recept_sha256=bas_sha,
    )

    motor_2d = FlodenMotor("2d", anvand_rust=False)
    motor_2d_standard = FlodenMotor("2d")
    res_bas = motor_2d.kor(till_bas, regn_bas, mott, "bas_2d")
    res_atg = motor_2d.kor(till_atg, regn_atg, mott, "atg_2d")
    res_atg_standard = motor_2d_standard.kor(till_atg, regn_atg, mott, "atg_2d_std")

    assert res_bas.djup_per_mottagare_m["nedstroms"] > 0.05
    assert res_atg.djup_per_mottagare_m["nedstroms"] < res_bas.djup_per_mottagare_m["nedstroms"]
    assert res_atg_standard.djup_per_mottagare_m["nedstroms"] == pytest.approx(
        res_atg.djup_per_mottagare_m["nedstroms"], abs=1e-6
    )
    assert res_bas.volymfel_rel is not None and res_bas.volymfel_rel < 1e-9
    assert res_atg.volymfel_rel is not None and res_atg.volymfel_rel < 1e-9
    assert res_atg_standard.volymfel_rel is not None and res_atg_standard.volymfel_rel < 1e-9


@pytest.mark.target_milestone("m2")
@pytest.mark.feature("f4", "f2")
def test_f4_f2_klimatfaktor_och_varaktighet_monoton_i_floden_2d(
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """`klimatfaktor` och `regn_varaktighet_min` ger monotont större 2D-djup."""
    bas_sha = "c" * 64
    mall = ParametriseradMall(
        mall_id="klimat_2d",
        bas_recept_sha256=bas_sha,
        parametrar=(
            ParameterSpec("klimatfaktor", "-", 1.0, 1.5, "klimatfaktor"),
            ParameterSpec("regn_varaktighet_min", "min", 5.0, 60.0, "regn_varaktighet_min"),
        ),
        bas_regn_mm=50.0,
        bas_klimatfaktor=1.0,
        bas_varaktighet_min=10.0,
        efterrinning_s=120.0,
    )
    mott = [Mottagare("sanka", "Centrumsänka", 150008.0, 6576008.0, 0.10, radie_m=1.0)]
    motor_2d = FlodenMotor("2d", anvand_rust=False)

    lapp_10, regn_10 = bygg_lapp_och_regn(
        mall, {"klimatfaktor": 1.0, "regn_varaktighet_min": 10.0}, bas_sha
    )
    lapp_14, regn_14 = bygg_lapp_och_regn(
        mall, {"klimatfaktor": 1.4, "regn_varaktighet_min": 10.0}, bas_sha
    )

    till_10 = tillampa_lapp(
        syntetisk_motor_indata.mark_z,
        syntetisk_motor_indata.osakerhet_z,
        syntetisk_motor_indata.markslag,
        syntetisk_motor_indata.geo,
        lapp_10,
        bas_recept_sha256=bas_sha,
    )
    till_14 = tillampa_lapp(
        syntetisk_motor_indata.mark_z,
        syntetisk_motor_indata.osakerhet_z,
        syntetisk_motor_indata.markslag,
        syntetisk_motor_indata.geo,
        lapp_14,
        bas_recept_sha256=bas_sha,
    )

    res_10 = motor_2d.kor(till_10, regn_10, mott, "kf_10")
    res_14 = motor_2d.kor(till_14, regn_14, mott, "kf_14")

    assert res_14.djup_per_mottagare_m["sanka"] > res_10.djup_per_mottagare_m["sanka"]
    assert res_10.volymfel_rel is not None and res_10.volymfel_rel < 1e-9
    assert res_14.volymfel_rel is not None and res_14.volymfel_rel < 1e-9

    # Variera regn_varaktighet_min (15 vs 60 min) vid fast klimatfaktor=1.2 och aterkomsttid=100 år
    mall_idf = ParametriseradMall(
        mall_id="klimat_idf_2d",
        bas_recept_sha256=bas_sha,
        parametrar=(
            ParameterSpec("klimatfaktor", "-", 1.0, 1.5, "klimatfaktor"),
            ParameterSpec("regn_varaktighet_min", "min", 5.0, 60.0, "regn_varaktighet_min"),
        ),
        efterrinning_s=60.0,
        aterkomsttid_ar=100.0,
    )
    lapp_15m, regn_15m = bygg_lapp_och_regn(
        mall_idf, {"klimatfaktor": 1.2, "regn_varaktighet_min": 15.0}, bas_sha
    )
    lapp_60m, regn_60m = bygg_lapp_och_regn(
        mall_idf, {"klimatfaktor": 1.2, "regn_varaktighet_min": 60.0}, bas_sha
    )
    assert regn_60m["regn_mm"] > regn_15m["regn_mm"]
    assert regn_60m["regn_mm_h"] < regn_15m["regn_mm_h"]

    till_15m = tillampa_lapp(
        syntetisk_motor_indata.mark_z,
        syntetisk_motor_indata.osakerhet_z,
        syntetisk_motor_indata.markslag,
        syntetisk_motor_indata.geo,
        lapp_15m,
        bas_recept_sha256=bas_sha,
    )
    till_60m = tillampa_lapp(
        syntetisk_motor_indata.mark_z,
        syntetisk_motor_indata.osakerhet_z,
        syntetisk_motor_indata.markslag,
        syntetisk_motor_indata.geo,
        lapp_60m,
        bas_recept_sha256=bas_sha,
    )

    motor_2d_standard = FlodenMotor("2d")
    res_15m = motor_2d_standard.kor(till_15m, regn_15m, mott, "var_15m")
    res_60m = motor_2d_standard.kor(till_60m, regn_60m, mott, "var_60m")

    assert res_60m.djup_per_mottagare_m["sanka"] > res_15m.djup_per_mottagare_m["sanka"]
    assert res_15m.volymfel_rel is not None and res_15m.volymfel_rel < 1e-9
    assert res_60m.volymfel_rel is not None and res_60m.volymfel_rel < 1e-9


@pytest.mark.target_milestone("m2")
@pytest.mark.feature("f4", "f2", "f1")
def test_f4_f2_f1_multifidelitets_triage_under_over_osakert(
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """Samma `ParametriseradMall`-punkt i statisk + 2D ger `'under'`, `'over'` och `'osakert'`."""
    bas_sha = "d" * 64
    mall = ParametriseradMall(
        mall_id="triage_mall",
        bas_recept_sha256=bas_sha,
        parametrar=(
            ParameterSpec("magasin_djup_m", "m", 0.0, 0.8, "magasin_djup_m"),
            ParameterSpec("klimatfaktor", "-", 1.0, 1.5, "klimatfaktor"),
            ParameterSpec("regn_varaktighet_min", "min", 5.0, 60.0, "regn_varaktighet_min"),
        ),
        geometrier={
            "magasin_djup_m": GeometriSpec(
                polygon=_rektangel(150002.0, 6576005.0, 150005.0, 6576009.0),
                markslag=4,
            )
        },
        bas_regn_mm=60.0,
        efterrinning_s=60.0,
    )

    punkt = {"magasin_djup_m": 0.25, "klimatfaktor": 1.2, "regn_varaktighet_min": 10.0}
    punkt_sha = berakna_punkt_sha256(mall, punkt, bas_sha)
    lapp, regn = bygg_lapp_och_regn(mall, punkt, bas_sha)
    till = tillampa_lapp(
        syntetisk_motor_indata.mark_z,
        syntetisk_motor_indata.osakerhet_z,
        syntetisk_motor_indata.markslag,
        syntetisk_motor_indata.geo,
        lapp,
        bas_recept_sha256=bas_sha,
    )

    # Tre mottagare:
    # - rygg: torr i statisk & 2D (< 0.10 m) -> "under"
    # - magasin: fylls i både statisk & 2D (>= 0.15 m) -> "over"
    # - sanka_djup: statisk < 0.30 m men dynamisk 2D-uppdämning >= 0.30 m -> "osakert"
    mott = [
        Mottagare("rygg", "Högrygg", 150014.5, 6576001.5, 0.10, radie_m=0.5),
        Mottagare("magasin", "Magasin", 150003.5, 6576007.0, 0.15, radie_m=0.5),
        Mottagare("sanka_djup", "Centrumsänka", 150008.0, 6576008.0, 0.30, radie_m=1.0),
    ]

    res_stat = FlodenMotor("statisk").kor(till, regn, mott, punkt_sha)
    res_2d = FlodenMotor("2d", anvand_rust=False).kor(till, regn, mott, punkt_sha)

    besked: dict[str, MottagarBesked] = {}
    for m in mott:
        d_stat = res_stat.djup_per_mottagare_m[m.mottagare_id]
        d_2d = res_2d.djup_per_mottagare_m[m.mottagare_id]
        besked[m.mottagare_id] = skapa_mottagarbesked(
            m.mottagare_id,
            min(d_stat, d_2d),
            max(d_stat, d_2d),
            m.gransvarde_m,
        )

    assert besked["rygg"].status == "under"
    assert besked["rygg"].etikett == BESKED_ETIKETTER["under"]
    assert besked["magasin"].status == "over"
    assert besked["magasin"].etikett == BESKED_ETIKETTER["over"]
    assert besked["sanka_djup"].status == "osakert"
    assert besked["sanka_djup"].etikett == BESKED_ETIKETTER["osakert"]


@pytest.mark.target_milestone("m2")
@pytest.mark.feature("f4", "f3")
def test_f4_f3_mall_till_lisflood_motor_kor_exporterar_lapp_och_skalat_regn(
    tmp_path: Path,
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """`ParametriseradMall` -> `bygg_lapp_och_regn` -> `LisfloodMotor.kor((indata, lapp), ...)`."""
    bas_sha = "e" * 64
    mall = ParametriseradMall(
        mall_id="lisflood_k3",
        bas_recept_sha256=bas_sha,
        parametrar=(
            ParameterSpec("hojdyta_delta_m", "m", -0.5, 0.5, "hojdyta_delta_m"),
            ParameterSpec("vall_hojd_m", "m", 0.0, 0.8, "vall_hojd_m"),
            ParameterSpec("klimatfaktor", "-", 1.0, 1.5, "klimatfaktor"),
            ParameterSpec("regn_varaktighet_min", "min", 5.0, 120.0, "regn_varaktighet_min"),
        ),
        geometrier={
            "hojdyta_delta_m": GeometriSpec(
                polygon=_rektangel(150010.0, 6576010.0, 150014.0, 6576014.0),
            ),
            "vall_hojd_m": GeometriSpec(
                polygon=_rektangel(150002.0, 6576010.0, 150005.0, 6576014.0),
            ),
        },
        bas_regn_mm=40.0,
        bas_klimatfaktor=1.0,
        bas_varaktighet_min=30.0,
        efterrinning_s=450.0,
    )

    punkt = {
        "hojdyta_delta_m": -0.25,
        "vall_hojd_m": 0.40,
        "klimatfaktor": 1.35,
        "regn_varaktighet_min": 30.0,
    }
    punkt_sha = berakna_punkt_sha256(mall, punkt, bas_sha)
    lapp, regn_params = bygg_lapp_och_regn(mall, punkt, bas_sha)

    geo = syntetisk_motor_indata.geo
    max_mat = np.full((geo.hojd, geo.bredd), 0.05, dtype=np.float32)
    max_mat[8, 8] = 0.31
    mock_bin = skapa_mock_lisflood_skript(
        tmp_path / "bin",
        max_matris=max_mat,
        geo=geo,
        vol_m3=13.824,
        verror_m3=0.0,
    )

    mott = [Mottagare("sanka", "Centrumsänka", 150008.5, 6576007.5, 0.15, radie_m=1.0)]

    arb_bas = tmp_path / "arb_bas"
    motor_bas = LisfloodMotor(binar_sokvag=mock_bin, arbets_rot=arb_bas, timeout_s=10.0)
    motor_bas.kor(syntetisk_motor_indata, regn_params, mott, "bas_" + punkt_sha[:12])

    arb_lapp = tmp_path / "arb_lapp"
    motor_lapp = LisfloodMotor(binar_sokvag=mock_bin, arbets_rot=arb_lapp, timeout_s=10.0)
    res_lapp = motor_lapp.kor((syntetisk_motor_indata, lapp), regn_params, mott, punkt_sha)

    assert res_lapp.kvalitet == "2d"
    assert res_lapp.motor_namn == "lisflood"
    assert res_lapp.punkt_sha256 == punkt_sha
    assert res_lapp.djup_per_mottagare_m["sanka"] == pytest.approx(0.31, abs=1e-4)
    assert res_lapp.volymfel_rel == pytest.approx(0.0, abs=1e-9)

    dem_bas_fil = next(arb_bas.rglob("modell.dem"))
    dem_lapp_fil = next(arb_lapp.rglob("modell.dem"))
    dem_bas, _, _ = las_esri_ascii_raster(dem_bas_fil)
    dem_lapp, _, _ = las_esri_ascii_raster(dem_lapp_fil)

    # Exporterad .dem måste spegla både sänkningen (-0.25 m) och vallen (+0.40 m)
    assert np.allclose(dem_lapp[2:6, 10:14] - dem_bas[2:6, 10:14], -0.25, atol=1e-3)
    assert np.allclose(dem_lapp[2:6, 2:5] - dem_bas[2:6, 2:5], 0.40, atol=1e-3)

    # Exporterad .rain måste spegla skalad regn_mm_h och efterrinning_s=450 s
    rain_txt = next(arb_lapp.rglob("modell.rain")).read_text(encoding="utf-8")
    forv_intens = regn_params["regn_mm_h"]
    assert "4 seconds" in rain_txt
    assert f"{forv_intens:.6f} 0.000" in rain_txt
    assert f"{forv_intens:.6f} {regn_params['varaktighet_s']:.3f}" in rain_txt
    assert f"0.000000 {regn_params['varaktighet_s']:.3f}" in rain_txt
    assert f"0.000000 {regn_params['slut_tid_s']:.3f}" in rain_txt

    par_txt = next(arb_lapp.rglob("modell.par")).read_text(encoding="utf-8")
    assert f"sim_time        {regn_params['slut_tid_s']:.3f}" in par_txt


# ---------------------------------------------------------------------------
# M3-tillägg: Parvisa kombinationer med urval, export, LISFLOOD & pilot-CLI
# ---------------------------------------------------------------------------


def _m3_kors_mall(bas_sha: str = "f" * 64) -> ParametriseradMall:
    return ParametriseradMall(
        mall_id="m3_kors_mall",
        bas_recept_sha256=bas_sha,
        parametrar=(
            ParameterSpec("magasin_djup_m", "m", 0.0, 0.6, "magasin_djup_m"),
            ParameterSpec("vall_hojd_m", "m", 0.0, 0.5, "vall_hojd_m"),
            ParameterSpec("klimatfaktor", "-", 1.0, 1.4, "klimatfaktor"),
            ParameterSpec("regn_varaktighet_min", "min", 10.0, 30.0, "regn_varaktighet_min"),
        ),
        villkor=(
            ByggbarhetsVillkor(
                namn="budget_schakt_vall",
                beskrivning="magasin_djup_m + vall_hojd_m <= 0.85",
                koefficienter={"magasin_djup_m": 1.0, "vall_hojd_m": 1.0},
                max_summa=0.85,
            ),
        ),
        geometrier={
            "magasin_djup_m": GeometriSpec(
                polygon=_rektangel(150002.0, 6576005.0, 150005.0, 6576009.0),
                markslag=4,
            ),
            "vall_hojd_m": GeometriSpec(
                polygon=_rektangel(150002.0, 6576010.0, 150005.0, 6576014.0),
                markslag=3,
            ),
        },
        bas_regn_mm=55.0,
        bas_klimatfaktor=1.0,
        bas_varaktighet_min=15.0,
        efterrinning_s=120.0,
    )


@pytest.mark.target_milestone("m3")
@pytest.mark.feature("f5", "f4", "f2")
def test_f5_f4_f2_slumpat_urval_mall_floden_statisk_och_dataset_export(
    tmp_path: Path,
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """`SlumpatUrval` -> `ParametriseradMall` -> `FlodenMotor('statisk')` -> GIS-fri export."""
    mall = _m3_kors_mall("1" * 64)
    punkter = SlumpatUrval(slumpfro=42).valj_punkter(mall, 3)
    mott = [
        Mottagare("sanka", "Sänka", 150008.0, 6576008.0, 0.15, radie_m=1.0),
        Mottagare("rygg", "Högrygg", 150014.5, 6576001.5, 0.10, radie_m=0.5),
    ]
    motor = FlodenMotor("statisk")
    motor.forbered_bas(syntetisk_motor_indata, bas_recept_sha256=mall.bas_recept_sha256)

    resultat = []
    for p in punkter:
        lapp, regn = bygg_lapp_och_regn(mall, p, mall.bas_recept_sha256)
        p_sha = berakna_punkt_sha256(mall, p, mall.bas_recept_sha256)
        till = tillampa_lapp(
            syntetisk_motor_indata.mark_z,
            syntetisk_motor_indata.osakerhet_z,
            syntetisk_motor_indata.markslag,
            syntetisk_motor_indata.geo,
            lapp,
            bas_recept_sha256=mall.bas_recept_sha256,
        )
        resultat.append(motor.kor(till, regn, mott, p_sha))

    filer = skriv_forskningsdataset(
        resultat, mall, tmp_path / "slump_statisk", punkter=punkter, mottagare=mott
    )
    tabell = pq.read_table(filer["dataset_parquet"])
    assert tabell.num_rows == 3
    assert set(tabell["kvalitet"].to_pylist()) == {"statisk"}
    assert all(v is not None and v < 1e-12 for v in tabell["volymfel_rel"].to_pylist())

    manifest = las_manifest(filer["run"])
    assert manifest.kontrakt == KONTRAKT_K0
    assert manifest.matvarden["antal_korningar"] == 3


@pytest.mark.target_milestone("m3")
@pytest.mark.feature("f5", "f4", "f2")
def test_f5_f4_f2_lhs_mall_floden_2d_och_dataset_export(
    tmp_path: Path,
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """`LatinHypercubeUrval` -> `ParametriseradMall` -> `FlodenMotor('2d')` -> export."""
    mall = _m3_kors_mall("2" * 64)
    punkter = LatinHypercubeUrval(slumpfro=42).valj_punkter(mall, 2)
    mott = [Mottagare("sanka", "Sänka", 150008.0, 6576008.0, 0.15, radie_m=1.0)]
    motor_2d = FlodenMotor("2d", anvand_rust=False)

    resultat = []
    for p in punkter:
        lapp, regn = bygg_lapp_och_regn(mall, p, mall.bas_recept_sha256)
        p_sha = berakna_punkt_sha256(mall, p, mall.bas_recept_sha256)
        till = tillampa_lapp(
            syntetisk_motor_indata.mark_z,
            syntetisk_motor_indata.osakerhet_z,
            syntetisk_motor_indata.markslag,
            syntetisk_motor_indata.geo,
            lapp,
            bas_recept_sha256=mall.bas_recept_sha256,
        )
        resultat.append(motor_2d.kor(till, regn, mott, p_sha))

    filer = skriv_forskningsdataset(
        resultat, mall, tmp_path / "lhs_2d", punkter=punkter, mottagare=mott
    )
    tabell = pq.read_table(filer["dataset_parquet"])
    assert tabell.num_rows == 2
    assert set(tabell["kvalitet"].to_pylist()) == {"2d"}
    assert set(tabell["motor_namn"].to_pylist()) == {"floden_2d"}
    assert all(d > 0.0 for d in tabell["djup_sanka_m"].to_pylist())
    assert all(v is not None and v < 1e-9 for v in tabell["volymfel_rel"].to_pylist())

    designrum = json.loads(filer["designrum_json"].read_text(encoding="utf-8"))
    assert designrum["gis_fri"] is True
    assert set(designrum["kolumner"]["parametrar"]) == {
        "magasin_djup_m",
        "vall_hojd_m",
        "klimatfaktor",
        "regn_varaktighet_min",
    }


@pytest.mark.target_milestone("m3")
@pytest.mark.feature("f5", "f4", "f3")
def test_f5_f4_f3_lhs_mall_och_exportera_lisflood_indata(
    tmp_path: Path,
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """`LatinHypercubeUrval` -> `ParametriseradMall` -> `exportera_lisflood_indata`."""
    mall = _m3_kors_mall("3" * 64)
    punkt = LatinHypercubeUrval(slumpfro=7).valj_punkter(mall, 1)[0]
    lapp, regn = bygg_lapp_och_regn(mall, punkt, mall.bas_recept_sha256)
    till = tillampa_lapp(
        syntetisk_motor_indata.mark_z,
        syntetisk_motor_indata.osakerhet_z,
        syntetisk_motor_indata.markslag,
        syntetisk_motor_indata.geo,
        lapp,
        bas_recept_sha256=mall.bas_recept_sha256,
    )

    exp_bas = exportera_lisflood_indata(
        syntetisk_motor_indata.mark_z,
        syntetisk_motor_indata.geo,
        regn_mm_h=[regn["regn_mm_h"], regn["regn_mm_h"], 0.0, 0.0],
        regn_tid_s=[0.0, regn["varaktighet_s"], regn["varaktighet_s"], regn["slut_tid_s"]],
        varaktighet_s=None,
        ut_mapp=tmp_path / "lis_bas",
        markslag=syntetisk_motor_indata.markslag,
    )
    exp_lapp = exportera_lisflood_indata(
        till.mark_z,
        till.geo,
        regn_mm_h=[regn["regn_mm_h"], regn["regn_mm_h"], 0.0, 0.0],
        regn_tid_s=[0.0, regn["varaktighet_s"], regn["varaktighet_s"], regn["slut_tid_s"]],
        varaktighet_s=None,
        ut_mapp=tmp_path / "lis_lapp",
        markslag=till.markslag,
    )

    assert exp_lapp.dem_sha256 == sha256_fil(exp_lapp.dem_fil)
    assert exp_lapp.dem_sha256 != exp_bas.dem_sha256
    dem_bas, _, _ = las_esri_ascii_raster(exp_bas.dem_fil)
    dem_lapp, _, _ = las_esri_ascii_raster(exp_lapp.dem_fil)
    # Vallen i norr ska ha höjt markytan jämfört med baslinjen
    assert float(np.max(dem_lapp[2:6, 2:5] - dem_bas[2:6, 2:5])) > 0.01

    rain_txt = exp_lapp.rain_fil.read_text(encoding="utf-8")
    assert f"{regn['regn_mm_h']:.6f} 0.000" in rain_txt
    par_txt = exp_lapp.par_fil.read_text(encoding="utf-8")
    assert f"sim_time        {regn['slut_tid_s']:.3f}" in par_txt


@pytest.mark.target_milestone("m3")
@pytest.mark.feature("f3", "f2", "f5")
def test_f3_f2_f5_lisflood_och_floden_statisk_sammanslagna_i_dataset(
    tmp_path: Path,
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """`LisfloodMotor` + `FlodenMotor('statisk')` slås ihop via `skriv_forskningsdataset`."""
    mall = _m3_kors_mall("4" * 64)
    punkter = LatinHypercubeUrval(slumpfro=42).valj_punkter(mall, 2)
    mott = [
        Mottagare("sanka", "Sänka", 150008.0, 6576008.0, 0.15, radie_m=1.0),
        Mottagare("rygg", "Rygg", 150014.5, 6576001.5, 0.10, radie_m=0.5),
    ]

    geo = syntetisk_motor_indata.geo
    max_mat = np.zeros((geo.hojd, geo.bredd), dtype=np.float32)
    max_mat[8, 8] = 0.27
    mock_bin = skapa_mock_lisflood_skript(
        tmp_path / "bin",
        max_matris=max_mat,
        geo=geo,
        vol_m3=12.0,
        verror_m3=0.0,
    )
    motor_lis = LisfloodMotor(
        binar_sokvag=mock_bin,
        arbets_rot=tmp_path / "lis_arb",
        timeout_s=10.0,
    )
    motor_stat = FlodenMotor("statisk")
    motor_stat.forbered_bas(syntetisk_motor_indata, bas_recept_sha256=mall.bas_recept_sha256)

    resultat = []
    for p in punkter:
        lapp, regn = bygg_lapp_och_regn(mall, p, mall.bas_recept_sha256)
        p_sha = berakna_punkt_sha256(mall, p, mall.bas_recept_sha256)
        till = tillampa_lapp(
            syntetisk_motor_indata.mark_z,
            syntetisk_motor_indata.osakerhet_z,
            syntetisk_motor_indata.markslag,
            syntetisk_motor_indata.geo,
            lapp,
            bas_recept_sha256=mall.bas_recept_sha256,
        )
        resultat.append(motor_stat.kor(till, regn, mott, p_sha))
        resultat.append(motor_lis.kor((syntetisk_motor_indata, lapp), regn, mott, p_sha))

    filer = skriv_forskningsdataset(
        resultat, mall, tmp_path / "merged_export", punkter=punkter, mottagare=mott
    )
    tabell = pq.read_table(filer["dataset_parquet"])
    assert tabell.num_rows == 4
    assert set(tabell["motor_namn"].to_pylist()) == {"floden_statisk", "lisflood"}

    manifest = las_manifest(filer["run"])
    assert manifest.kontrakt == KONTRAKT_K0
    assert set(manifest.matvarden["per_motor"]) == {"floden_statisk", "lisflood"}
    assert manifest.matvarden["antal_punkter"] == 2
    assert manifest.matvarden["antal_korningar"] == 4


@pytest.mark.target_milestone("m3")
@pytest.mark.feature("f6", "f5", "f1", "f8")
def test_f6_f5_f1_pilot_cli_omlast_dataset_och_klassificera_besked(tmp_path: Path) -> None:
    """Pilot-CLI -> omläst Parquet + `designrum.json` + `run.json` -> `klassificera_besked`."""
    ut_mapp = tmp_path / "pilot_t3"
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROT / "tools" / "kor_surrogat_pilot.py"),
            "--k1-mapp",
            str(A1_INDATA_MAPP),
            "--mall-typ",
            "enkel",
            "--antal-punkter",
            "2",
            "--slumpfro",
            "42",
            "--motorer",
            "bada",
            "--subgrid-faktor",
            "1",
            "--ut-mapp",
            str(ut_mapp),
        ],
        cwd=str(REPO_ROT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}"

    manifest = las_manifest(ut_mapp / "run.json")
    assert manifest.kontrakt == KONTRAKT_K0
    designrum = json.loads((ut_mapp / "designrum.json").read_text(encoding="utf-8"))
    assert designrum["gis_fri"] is True

    tabell = pq.read_table(ut_mapp / "dataset.parquet")
    rader = tabell.to_pylist()
    assert len(rader) == 4  # 2 punkter × 2 motorer

    for mot_post in designrum["mottagare"]:
        mid = mot_post["mottagare_id"]
        grans = float(mot_post["gransvarde_m"])
        kol = f"djup_{mid}_m"
        djup_varden = [float(r[kol]) for r in rader]
        status = klassificera_besked(min(djup_varden), max(djup_varden), grans)
        besked = skapa_mottagarbesked(mid, min(djup_varden), max(djup_varden), grans)
        assert isinstance(besked, MottagarBesked)
        assert besked.status == status
        assert besked.etikett == BESKED_ETIKETTER[status]
