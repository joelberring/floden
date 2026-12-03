# Copyright (C) Floden-projektet. Licens: GPL-3.0-or-later.
"""Tester för ``buller.rust_brygga`` och Rust-kärnan ``buller_karna`` (Spår 4A)."""

from __future__ import annotations

import dataclasses
import math
import os
import resource
import stat
import sys
import time
import tracemalloc
from pathlib import Path

import numpy as np
import pytest

from buller.akustik import BaslinjeKarna, a_vagning_db
from buller.banor.banfinnare import bygg_banuppsattning
from buller.lagen.korning import kor_buller
from buller.lagen.profil import SKISSMARKNING, Toleransprofil
from buller.nord2000 import Nord2000Karna
from buller.nord2000.terrang_forenkling import REGLER_TC_101327, forenkla_terrang
from buller.rust_brygga import (
    BullerRustFel,
    berakna_p2p_batch_rust,
    hitta_buller_karna,
    kor_scen_rust,
    rust_lage,
    rust_tillganglig,
)
from buller.scen.bullerscen import Bullerscen
from buller.scen.markklass import Markklass, Markklasstabell, las_markklasstabell
from buller.typer import (
    ANTAL_BAND,
    BullerFel,
    Byggnad,
    Kallsegment,
    Mottagare,
    Terrangprofil,
    Vader,
)


def _homogent_vader(temperatur_c: float = 15.0, fukt_pct: float = 70.0) -> Vader:
    return Vader(
        temperatur_c=temperatur_c,
        relativ_fuktighet_procent=fukt_pct,
        lufttryck_kpa=101.325,
        vind_m_s=0.0,
        zu_m=10.0,
        z0_m=0.05,
        dt_dz_k_m=0.0,
        std_vind_m_s=0.0,
        std_dt_dz_k_m=0.0,
        cv2=0.0,
        ct2=0.0,
        vikt=1.0,
    )


def _krav_rust_binar() -> None:
    if os.environ.get("FLODEN_KRAV_RUST_BULLER") == "1":
        assert rust_tillganglig(), (
            "FLODEN_KRAV_RUST_BULLER=1 kräver körbar buller_karna-binär."
        )
        return
    if os.environ.get("FLODEN_BULLER_RUST", "").strip().lower() in ("0", "av"):
        pytest.skip("FLODEN_BULLER_RUST=0 — hoppar över tester mot binär.")
    if not rust_tillganglig():
        pytest.skip("buller_karna-binär saknas lokalt.")


def _gor_falskt_skript(sokvag: Path, kod: str) -> Path:
    sokvag.write_text(f"#!{sys.executable}\n{kod}\n", encoding="utf-8")
    sokvag.chmod(sokvag.stat().st_mode | stat.S_IXUSR)
    return sokvag


def test_rust_lage_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FLODEN_BULLER_RUST", raising=False)
    assert rust_lage() == "auto"
    monkeypatch.setenv("FLODEN_BULLER_RUST", "1")
    assert rust_lage() == "alltid"
    monkeypatch.setenv("FLODEN_BULLER_RUST", "0")
    assert rust_lage() == "av"
    monkeypatch.setenv("FLODEN_BULLER_RUST", "ogiltig")
    with pytest.raises(ValueError, match="FLODEN_BULLER_RUST"):
        rust_lage()


def test_hitta_buller_karna_prioritet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    explicit = _gor_falskt_skript(tmp_path / "exp_bin", "import sys; sys.exit(0)")
    env_bin = _gor_falskt_skript(tmp_path / "env_bin", "import sys; sys.exit(0)")
    monkeypatch.setenv("FLODEN_BULLER_KARNA", str(env_bin))

    assert hitta_buller_karna(explicit) == explicit
    assert hitta_buller_karna() == env_bin

    icke_korbar = tmp_path / "ej_korbar"
    icke_korbar.write_text("hej", encoding="utf-8")
    assert hitta_buller_karna(icke_korbar) is None
    assert not rust_tillganglig(icke_korbar)


def test_avvisar_saknad_binar_och_refraktivt_vader(tmp_path: Path) -> None:
    saknas = tmp_path / "finns_ej"
    prof = Terrangprofil(
        x_m=np.array([0.0, 100.0]),
        z_m=np.array([0.0, 0.0]),
        flodesresistivitet_kNsm4=np.array([200.0]),
        rahet_m=np.array([0.05]),
        kalla_hojd_m=1.0,
        mottagare_hojd_m=2.0,
    )
    with pytest.raises(BullerRustFel, match="hittades"):
        berakna_p2p_batch_rust([prof], [_homogent_vader()], binar=saknas)

    dummy_bin = _gor_falskt_skript(tmp_path / "dummy", "import sys; sys.exit(0)")
    refraktivt = Vader(
        temperatur_c=15.0,
        relativ_fuktighet_procent=70.0,
        lufttryck_kpa=101.325,
        vind_m_s=2.0,
        zu_m=10.0,
        z0_m=0.05,
        dt_dz_k_m=0.0,
        std_vind_m_s=0.0,
        std_dt_dz_k_m=0.0,
        cv2=0.0,
        ct2=0.0,
        vikt=1.0,
    )
    with pytest.raises(BullerRustFel, match="homogen"):
        berakna_p2p_batch_rust([prof], [refraktivt], binar=dummy_bin)

    flukt = Vader(
        temperatur_c=15.0,
        relativ_fuktighet_procent=70.0,
        lufttryck_kpa=101.325,
        vind_m_s=0.0,
        zu_m=10.0,
        z0_m=0.05,
        dt_dz_k_m=0.0,
        std_vind_m_s=0.5,
        std_dt_dz_k_m=0.0,
        cv2=0.0,
        ct2=0.0,
        vikt=1.0,
    )
    with pytest.raises(BullerRustFel, match="fluktuerande"):
        berakna_p2p_batch_rust([prof], [flukt], binar=dummy_bin)


def test_avvisar_felkod_timeout_och_crc_fel(tmp_path: Path) -> None:
    prof = Terrangprofil(
        x_m=np.array([0.0, 100.0]),
        z_m=np.array([0.0, 0.0]),
        flodesresistivitet_kNsm4=np.array([200.0]),
        rahet_m=np.array([0.05]),
        kalla_hojd_m=1.0,
        mottagare_hojd_m=2.0,
    )
    v = _homogent_vader()

    fel_bin = _gor_falskt_skript(
        tmp_path / "fel_bin",
        "import sys; sys.stderr.write('trasig\\n'); sys.exit(2)",
    )
    with pytest.raises(BullerRustFel, match="trasig"):
        berakna_p2p_batch_rust([prof], [v], binar=fel_bin)

    langsam_bin = _gor_falskt_skript(
        tmp_path / "langsam_bin",
        "import time; time.sleep(2.0)",
    )
    with pytest.raises(BullerRustFel, match="tidsgränsen"):
        berakna_p2p_batch_rust([prof], [v], binar=langsam_bin, timeout_s=0.1)

    crc_bin = _gor_falskt_skript(
        tmp_path / "crc_bin",
        (
            "import sys, pathlib\n"
            "out = pathlib.Path(sys.argv[2])\n"
            "out.write_bytes(b'FLBK_V01' + b'\\x00' * 32)\n"
        ),
    )
    with pytest.raises(BullerRustFel, match="CRC-32"):
        berakna_p2p_batch_rust([prof], [v], binar=crc_bin)


def _python_forenklad_overforing(
    profil: Terrangprofil,
    vader: Vader,
    *,
    forenkla_tc_101327: bool = True,
) -> tuple[np.ndarray, bool]:
    karna = Nord2000Karna()
    p = (
        forenkla_terrang(profil, regler=REGLER_TC_101327)
        if forenkla_tc_101327 and profil.x_m.shape[0] > 12
        else profil
    )
    try:
        return np.asarray(karna.overforing_db(p, vader), dtype=np.float64), False
    except (BullerFel, ValueError, ZeroDivisionError):
        return (
            np.asarray(BaslinjeKarna().overforing_db(p, vader), dtype=np.float64),
            True,
        )


def test_mode1_paritet_27_band_mot_python() -> None:
    _krav_rust_binar()

    # 1. Platt 1-segmentsmark (Delmodell 1)
    p_platt = Terrangprofil(
        x_m=np.array([0.0, 120.0]),
        z_m=np.array([10.0, 10.0]),
        flodesresistivitet_kNsm4=np.array([200.0]),
        rahet_m=np.array([0.05]),
        kalla_hojd_m=1.2,
        mottagare_hojd_m=2.5,
    )
    # 2. Platt fler-segmentsmark (Delmodell 2: gras -> asfalt -> gras)
    p_fler = Terrangprofil(
        x_m=np.array([0.0, 40.0, 90.0, 150.0]),
        z_m=np.array([5.0, 5.0, 5.0, 5.0]),
        flodesresistivitet_kNsm4=np.array([200.0, 20000.0, 200.0]),
        rahet_m=np.array([0.05, 0.0, 0.05]),
        kalla_hojd_m=0.8,
        mottagare_hojd_m=2.0,
    )
    # 3. Kuperad dal / kulle utan skarm (Delmodell 3 konkav/konvex)
    p_dal = Terrangprofil(
        x_m=np.array([0.0, 30.0, 75.0, 120.0, 160.0]),
        z_m=np.array([12.0, 8.0, 5.0, 9.0, 12.0]),
        flodesresistivitet_kNsm4=np.array([200.0, 500.0, 500.0, 200.0]),
        rahet_m=np.array([0.05, 0.02, 0.02, 0.05]),
        kalla_hojd_m=1.5,
        mottagare_hojd_m=2.0,
    )
    # 4. 1-kantskarm (Delmodell 4 + 7)
    p_skarm1 = Terrangprofil(
        x_m=np.array([0.0, 49.99, 50.0, 50.01, 120.0]),
        z_m=np.array([0.0, 0.0, 4.5, 0.0, 0.0]),
        flodesresistivitet_kNsm4=np.array([200.0, 20000.0, 20000.0, 200.0]),
        rahet_m=np.array([0.05, 0.0, 0.0, 0.05]),
        kalla_hojd_m=1.0,
        mottagare_hojd_m=1.8,
    )
    # 5. Tjock byggnadsskarm (Delmodell 5 + 7)
    p_tjock = Terrangprofil(
        x_m=np.array([0.0, 39.99, 40.0, 55.0, 55.01, 130.0]),
        z_m=np.array([0.0, 0.0, 6.0, 6.0, 0.0, 0.0]),
        flodesresistivitet_kNsm4=np.array([200.0, 20000.0, 20000.0, 20000.0, 200.0]),
        rahet_m=np.array([0.05, 0.0, 0.0, 0.0, 0.05]),
        kalla_hojd_m=1.0,
        mottagare_hojd_m=2.0,
    )
    # 6. Tva atskilda skarmar (Delmodell 6 + 7)
    p_skarm2 = Terrangprofil(
        x_m=np.array([0.0, 29.99, 30.0, 30.01, 89.99, 90.0, 90.01, 140.0]),
        z_m=np.array([0.0, 0.0, 5.0, 0.0, 0.0, 4.0, 0.0, 0.0]),
        flodesresistivitet_kNsm4=np.array(
            [200.0, 20000.0, 20000.0, 200.0, 200.0, 20000.0, 20000.0]
        ),
        rahet_m=np.array([0.05, 0.0, 0.0, 0.05, 0.05, 0.0, 0.0]),
        kalla_hojd_m=1.0,
        mottagare_hojd_m=2.0,
    )
    # 7. Exakt n_pts == 12 (ej forenklad) och n_pts == 13 (TC-101327 aktiveras)
    x12 = np.linspace(0.0, 220.0, 12)
    z12 = 10.0 + 1.5 * np.sin(x12 / 40.0)
    p_12 = Terrangprofil(
        x_m=x12,
        z_m=z12,
        flodesresistivitet_kNsm4=np.full(11, 200.0),
        rahet_m=np.full(11, 0.05),
        kalla_hojd_m=1.0,
        mottagare_hojd_m=2.0,
    )
    x13 = np.linspace(0.0, 220.0, 13)
    z13 = 10.0 + 1.5 * np.sin(x13 / 40.0)
    p_13 = Terrangprofil(
        x_m=x13,
        z_m=z13,
        flodesresistivitet_kNsm4=np.full(12, 200.0),
        rahet_m=np.full(12, 0.05),
        kalla_hojd_m=1.0,
        mottagare_hojd_m=2.0,
    )
    # 8. Mycket kort profil dar BaslinjeKarna-reserv kan aktiveras eller raknas rent
    p_reserv = Terrangprofil(
        x_m=np.array([0.0, 1.0]),
        z_m=np.array([0.0, 25.0]),
        flodesresistivitet_kNsm4=np.array([200.0]),
        rahet_m=np.array([0.05]),
        kalla_hojd_m=0.5,
        mottagare_hojd_m=0.5,
    )

    profiler = [p_platt, p_fler, p_dal, p_skarm1, p_tjock, p_skarm2, p_12, p_13, p_reserv]
    vaderklasser = [_homogent_vader(15.0, 70.0), _homogent_vader(5.0, 85.0)]

    h_rust, reserv_rust = berakna_p2p_batch_rust(profiler, vaderklasser, tradar=2)
    assert h_rust.shape == (len(profiler), len(vaderklasser), ANTAL_BAND)
    assert np.all(np.isfinite(h_rust))

    max_diff = 0.0
    reserv_py = 0
    for pi, prof in enumerate(profiler):
        for vi, vad in enumerate(vaderklasser):
            h_py, anvande_res = _python_forenklad_overforing(prof, vad)
            if anvande_res:
                reserv_py += 1
            diff = float(np.max(np.abs(h_rust[pi, vi] - h_py)))
            max_diff = max(max_diff, diff)
            assert diff < 0.05, (
                f"Paritetsfel > 0.05 dB för profil {pi}, väder {vi}: max_diff={diff:.4f} dB"
            )
    assert reserv_rust == reserv_py


def _bygg_test_scen() -> tuple[Bullerscen, list[Mottagare], list[Kallsegment], np.ndarray]:
    n_rad, n_kol = 41, 41
    cell_m = 5.0
    terrang = np.full((n_rad, n_kol), 10.0, dtype=np.float64)
    # Svag backe i norr
    for r in range(n_rad):
        terrang[r, :] = 10.0 + 0.02 * (n_rad - 1 - r) * cell_m
    markslag = np.full((n_rad, n_kol), 2, dtype=np.uint8)  # gras/mjuk mark
    markslag[5:15, :] = 1  # hard vagyta

    byggnader = (
        Byggnad(
            id="B1",
            e_m=np.array([70.0, 110.0, 110.0, 70.0]),
            n_m=np.array([1080.0, 1080.0, 1105.0, 1105.0]),
            tak_rh2000_m=18.0,
            reflektionsforlust_db=1.0,
        ),
        Byggnad(
            id="B2",
            e_m=np.array([125.0, 160.0, 160.0, 125.0]),
            n_m=np.array([1130.0, 1130.0, 1155.0, 1155.0]),
            tak_rh2000_m=20.0,
            reflektionsforlust_db=1.0,
        ),
    )
    scen = Bullerscen(
        terrang_rh2000_m=terrang,
        markslag=markslag,
        e_min_m=0.0,
        n_max_m=1200.0,
        cell_m=cell_m,
        byggnader=byggnader,
    )
    kallor = [
        Kallsegment(
            id=i,
            e_m=40.0 + i * 25.0,
            n_m=1170.0,
            hojd_over_mark_m=0.5,
            langd_m=25.0,
            vag_id="V1",
        )
        for i in range(6)
    ]
    mottagare = [
        Mottagare(id=0, e_m=90.0, n_m=1105.05, hojd_over_mark_m=2.0, byggnad_id="B1"),
        Mottagare(id=1, e_m=90.0, n_m=1079.95, hojd_over_mark_m=2.0, byggnad_id="B1"),
        Mottagare(id=2, e_m=140.0, n_m=1129.95, hojd_over_mark_m=2.0, byggnad_id="B2"),
        Mottagare(id=3, e_m=45.0, n_m=1060.0, hojd_over_mark_m=2.0, byggnad_id=None),
    ]
    lw_db = np.full((len(kallor), ANTAL_BAND), 92.0, dtype=np.float64)
    return scen, mottagare, kallor, lw_db


def test_mode2_paritet_och_determinism() -> None:
    _krav_rust_binar()
    scen, mottagare, kallor, lw_db = _bygg_test_scen()
    vader = _homogent_vader()
    karna = Nord2000Karna()
    a_vagning = a_vagning_db()

    class _ForenkladNord2000:
        namn = karna.namn
        version = karna.version
        nord2000_konform = karna.nord2000_konform

        def overforing_db(self, prof: Terrangprofil, v: Vader) -> np.ndarray:
            h, _ = _python_forenklad_overforing(prof, v)
            return h

        def ovre_grans_db(self, avstand_m: float) -> np.ndarray:
            return np.asarray(BaslinjeKarna().ovre_grans_db(avstand_m), dtype=np.float64) + 15.0

    forenklad_karna = _ForenkladNord2000()

    for reflexordning in (0, 1):
        banor = bygg_banuppsattning(
            scen,
            mottagare,
            kallor,
            maxradie_m=500.0,
            reflexordning=reflexordning,
            egen_fasad_reflex=False,
            steg_m=5.0,
            skarm_dx_m=0.01,
            fasadmarginal_m=0.05,
        )
        tolerans = Toleransprofil(
            namn=f"test_exakt_{reflexordning}",
            version="1",
            lage="skiss",
            markning=SKISSMARKNING,
            klustring_felgrans_db=0.0,
            kontrollmottagare_antal=0,
            maxradie_m=500.0,
            reflexordning=reflexordning,
            sha256="0" * 64,
        )
        py_res = kor_buller(
            mottagare=mottagare,
            kallor=kallor,
            lw_db=lw_db,
            vaderklasser=[vader],
            parberaknare=banor.parberaknare(forenklad_karna, [vader]),
            ovre_grans=banor.ovre_grans_par(forenklad_karna.ovre_grans_db),
            a_vagning_db=a_vagning,
            karna=forenklad_karna,
            profil=tolerans,
            reflexordning=reflexordning,
            antal_banor=len(banor.banor),
        )
        py_niva = np.asarray(py_res.resultat.niva_a_db, dtype=np.float64)

        r1 = kor_scen_rust(
            scen,
            mottagare,
            kallor,
            lw_db,
            vader,
            a_vagning,
            maxradie_m=500.0,
            reflexordning=reflexordning,
            egen_fasad_reflex=False,
            steg_m=5.0,
            skarm_dx_m=0.01,
            fasadmarginal_m=0.05,
            felgrans_db=0.0,
            tradar=1,
        )
        r2 = kor_scen_rust(
            scen,
            mottagare,
            kallor,
            lw_db,
            vader,
            a_vagning,
            maxradie_m=500.0,
            reflexordning=reflexordning,
            egen_fasad_reflex=False,
            steg_m=5.0,
            skarm_dx_m=0.01,
            fasadmarginal_m=0.05,
            felgrans_db=0.0,
            tradar=2,
        )
        np.testing.assert_array_equal(r1.niva_a_db, r2.niva_a_db)
        diff = float(np.max(np.abs(r1.niva_a_db - py_niva)))
        assert diff < 0.05, (
            f"Mode 2 paritetsfel (reflexordning={reflexordning}): diff={diff:.4f} dB, "
            f"rust={r1.niva_a_db}, py={py_niva}"
        )

        # Skiss-felgrans (0.5 dB) ska halla sin teoretiska felgrans mot exakt
        r_skiss = kor_scen_rust(
            scen,
            mottagare,
            kallor,
            lw_db,
            vader,
            a_vagning,
            maxradie_m=500.0,
            reflexordning=reflexordning,
            egen_fasad_reflex=False,
            steg_m=5.0,
            felgrans_db=0.5,
            tradar=2,
        )
        assert float(np.max(np.abs(r_skiss.niva_a_db - r1.niva_a_db))) <= 0.55


def test_cx23_benchmark_2000_fasadpunkter() -> None:
    _krav_rust_binar()
    cell_m = 5.0
    n_rad, n_kol = 200, 200
    terrang = np.full((n_rad, n_kol), 10.0, dtype=np.float64)
    markslag = np.full((n_rad, n_kol), 2, dtype=np.uint8)
    markslag[95:105, :] = 1

    byggnader: list[Byggnad] = []
    mottagare: list[Mottagare] = []
    mid = 0
    for rad_i in range(4):
        for kol_i in range(10):
            be0 = 50.0 + kol_i * 90.0
            bn0 = 1040.0 + rad_i * 90.0
            if rad_i >= 2:
                bn0 += 50.0
            bid = f"B_{rad_i}_{kol_i}"
            byggnader.append(
                Byggnad(
                    id=bid,
                    e_m=np.array([be0, be0 + 40.0, be0 + 40.0, be0]),
                    n_m=np.array([bn0, bn0, bn0 + 30.0, bn0 + 30.0]),
                    tak_rh2000_m=18.0,
                    reflektionsforlust_db=1.0,
                )
            )
            # 50 fasadpunkter runt varje byggnad -> 40 * 50 = 2000 mottagare
            for k in range(50):
                sida = k % 4
                fr = (k // 4) / 13.0
                if sida == 0:
                    me, mn = be0 + 5.0 + fr * 30.0, bn0 - 0.05
                elif sida == 1:
                    me, mn = be0 + 40.05, bn0 + 3.0 + fr * 24.0
                elif sida == 2:
                    me, mn = be0 + 5.0 + fr * 30.0, bn0 + 30.05
                else:
                    me, mn = be0 - 0.05, bn0 + 3.0 + fr * 24.0
                mottagare.append(
                    Mottagare(
                        id=mid,
                        e_m=me,
                        n_m=mn,
                        hojd_over_mark_m=2.0,
                        byggnad_id=bid,
                    )
                )
                mid += 1

    scen = Bullerscen(
        terrang_rh2000_m=terrang,
        markslag=markslag,
        e_min_m=0.0,
        n_max_m=2000.0,
        cell_m=cell_m,
        byggnader=tuple(byggnader),
    )
    kallor = [
        Kallsegment(
            id=i,
            e_m=20.0 + i * 20.0,
            n_m=1240.0,
            hojd_over_mark_m=0.5,
            langd_m=20.0,
            vag_id="E6",
        )
        for i in range(48)
    ]
    lw_db = np.full((len(kallor), ANTAL_BAND), 90.0, dtype=np.float64)
    vader = _homogent_vader()

    self_fore = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    child_fore = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    var_tm = tracemalloc.is_tracing()
    if not var_tm:
        tracemalloc.start()
    else:
        tracemalloc.reset_peak()
    try:
        t0 = time.perf_counter()
        res = kor_scen_rust(
            scen,
            mottagare,
            kallor,
            lw_db,
            vader,
            a_vagning_db(),
            maxradie_m=2000.0,
            reflexordning=1,
            steg_m=5.0,
            felgrans_db=0.5,
            tradar=2,
        )
        dt = time.perf_counter() - t0
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        if not var_tm:
            tracemalloc.stop()
    self_raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    child_raw = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    rss_div = (1024.0 * 1024.0) if sys.platform == "darwin" else 1024.0
    rss_delta_mb = max(self_raw - self_fore, child_raw - child_fore) / rss_div
    peak_mb = peak_bytes / (1024.0 * 1024.0)

    assert len(res.niva_a_db) == 2000
    assert np.all(np.isfinite(res.niva_a_db))
    assert dt < 10.0, f"CX23-benchmark överskred 10 s: {dt:.2f} s"
    assert rss_delta_mb < 2200.0, f"Topp-RSS-delta överskred 2200 MB: {rss_delta_mb:.1f} MB"
    assert peak_mb < 2200.0, f"Tracemalloc-topp överskred 2200 MB: {peak_mb:.1f} MB"


def _kor_py_och_rust_paritet(
    scen: Bullerscen,
    mottagare: list[Mottagare],
    kallor: list[Kallsegment],
    lw_db: np.ndarray,
    *,
    maxradie_m: float = 500.0,
    reflexordning: int = 1,
    steg_m: float = 5.0,
    skarm_dx_m: float = 0.01,
    fasadmarginal_m: float = 0.05,
) -> tuple[np.ndarray, np.ndarray, int, int]:
    vader = _homogent_vader()
    karna = Nord2000Karna()
    a_vagning = a_vagning_db()

    class _ForenkladNord2000:
        namn = karna.namn
        version = karna.version
        nord2000_konform = karna.nord2000_konform

        def overforing_db(self, prof: Terrangprofil, v: Vader) -> np.ndarray:
            h, _ = _python_forenklad_overforing(prof, v)
            return h

        def ovre_grans_db(self, avstand_m: float) -> np.ndarray:
            return np.asarray(BaslinjeKarna().ovre_grans_db(avstand_m), dtype=np.float64) + 15.0

    forenklad = _ForenkladNord2000()
    banor = bygg_banuppsattning(
        scen,
        mottagare,
        kallor,
        maxradie_m=maxradie_m,
        reflexordning=reflexordning,
        egen_fasad_reflex=False,
        steg_m=steg_m,
        skarm_dx_m=skarm_dx_m,
        fasadmarginal_m=fasadmarginal_m,
    )
    tolerans = Toleransprofil(
        namn=f"paritet_{reflexordning}",
        version="1",
        lage="skiss",
        markning=SKISSMARKNING,
        klustring_felgrans_db=0.0,
        kontrollmottagare_antal=0,
        maxradie_m=maxradie_m,
        reflexordning=reflexordning,
        sha256="0" * 64,
    )
    py_res = kor_buller(
        mottagare=mottagare,
        kallor=kallor,
        lw_db=lw_db,
        vaderklasser=[vader],
        parberaknare=banor.parberaknare(forenklad, [vader]),
        ovre_grans=banor.ovre_grans_par(forenklad.ovre_grans_db),
        a_vagning_db=a_vagning,
        karna=forenklad,
        profil=tolerans,
        reflexordning=reflexordning,
        antal_banor=len(banor.banor),
    )
    ru_res = kor_scen_rust(
        scen,
        mottagare,
        kallor,
        lw_db,
        vader,
        a_vagning,
        maxradie_m=maxradie_m,
        reflexordning=reflexordning,
        egen_fasad_reflex=False,
        steg_m=steg_m,
        skarm_dx_m=skarm_dx_m,
        fasadmarginal_m=fasadmarginal_m,
        felgrans_db=0.0,
        tradar=2,
    )
    return (
        ru_res.niva_a_db,
        np.asarray(py_res.resultat.niva_a_db, dtype=np.float64),
        ru_res.antal_beraknade_par,
        len(banor.banor),
    )


def test_mode2_paritet_kuperad_terrang_utan_byggnader() -> None:
    _krav_rust_binar()
    n_rad, n_kol = 40, 60
    e_coords = np.linspace(0.0, 295.0, n_kol)
    n_coords = np.linspace(1000.0, 1195.0, n_rad)
    ee, nn = np.meshgrid(e_coords, n_coords)
    terrang = (
        12.0
        + 0.04 * (ee - 100.0)
        + 3.5 * np.sin((ee - 50.0) / 35.0) * np.cos((nn - 1100.0) / 40.0)
    )
    markslag = np.full((n_rad, n_kol), 2, dtype=np.uint8)
    scen = Bullerscen(
        terrang_rh2000_m=terrang,
        markslag=markslag,
        e_min_m=0.0,
        n_max_m=1200.0,
        cell_m=5.0,
        byggnader=(),
    )
    kallor = [
        Kallsegment(id=0, e_m=30.0, n_m=1100.0, hojd_over_mark_m=0.5, langd_m=10.0, vag_id="V1"),
        Kallsegment(id=1, e_m=80.0, n_m=1075.0, hojd_over_mark_m=1.0, langd_m=10.0, vag_id="V1"),
    ]
    mottagare = [
        Mottagare(id=0, e_m=142.3, n_m=1112.7, hojd_over_mark_m=2.0),
        Mottagare(id=1, e_m=215.8, n_m=1091.2, hojd_over_mark_m=4.0),
    ]
    lw_db = np.full((len(kallor), ANTAL_BAND), 92.0, dtype=np.float64)
    ru, py, ru_par, py_par = _kor_py_och_rust_paritet(
        scen, mottagare, kallor, lw_db, reflexordning=0
    )
    assert ru_par == py_par
    assert float(np.max(np.abs(ru - py))) < 0.05


def test_mode2_paritet_heterogent_markslag_cellgrans() -> None:
    _krav_rust_binar()
    n_rad, n_kol = 30, 40
    terrang = np.full((n_rad, n_kol), 10.0, dtype=np.float64)
    markslag = np.full((n_rad, n_kol), 2, dtype=np.uint8)
    markslag[:, 10:20] = 1
    markslag[10:20, 20:30] = 3
    scen = Bullerscen(
        terrang_rh2000_m=terrang,
        markslag=markslag,
        e_min_m=0.0,
        n_max_m=1150.0,
        cell_m=5.0,
        byggnader=(),
    )
    kallor = [
        Kallsegment(id=0, e_m=22.4, n_m=1072.4, hojd_over_mark_m=0.5, langd_m=10.0, vag_id="V1"),
    ]
    mottagare = [
        Mottagare(id=0, e_m=99.9, n_m=1072.4, hojd_over_mark_m=1.5),
        Mottagare(id=1, e_m=150.1, n_m=1099.9, hojd_over_mark_m=2.0),
        Mottagare(id=2, e_m=174.9, n_m=1100.1, hojd_over_mark_m=2.0),
    ]
    lw_db = np.full((len(kallor), ANTAL_BAND), 90.0, dtype=np.float64)
    ru, py, ru_par, py_par = _kor_py_och_rust_paritet(
        scen, mottagare, kallor, lw_db, reflexordning=0
    )
    assert ru_par == py_par
    assert float(np.max(np.abs(ru - py))) < 0.05


def test_mode2_paritet_tunn_skarm_och_nara_byggnader() -> None:
    _krav_rust_binar()
    n_rad, n_kol = 30, 40
    terrang = np.full((n_rad, n_kol), 10.0, dtype=np.float64)
    markslag = np.full((n_rad, n_kol), 2, dtype=np.uint8)
    skarm = Byggnad(
        id="SKARM",
        e_m=np.array([75.0, 75.2, 75.2, 75.0]),
        n_m=np.array([1030.0, 1030.0, 1110.0, 1110.0]),
        tak_rh2000_m=14.0,
        reflektionsforlust_db=1.0,
    )
    b1 = Byggnad(
        id="B1",
        e_m=np.array([95.0, 115.0, 115.0, 95.0]),
        n_m=np.array([1055.0, 1055.0, 1085.0, 1085.0]),
        tak_rh2000_m=18.0,
        reflektionsforlust_db=1.0,
    )
    # Gap till B1 = 0.02 m < 3 * skarm_dx_m (0.03 m) -> intervallsammanslagning
    b2 = Byggnad(
        id="B2",
        e_m=np.array([115.02, 135.0, 135.0, 115.02]),
        n_m=np.array([1055.0, 1055.0, 1085.0, 1085.0]),
        tak_rh2000_m=18.0,
        reflektionsforlust_db=1.0,
    )
    scen = Bullerscen(
        terrang_rh2000_m=terrang,
        markslag=markslag,
        e_min_m=0.0,
        n_max_m=1150.0,
        cell_m=5.0,
        byggnader=(skarm, b1, b2),
    )
    kallor = [
        Kallsegment(id=0, e_m=40.0, n_m=1070.0, hojd_over_mark_m=0.5, langd_m=10.0, vag_id="V1"),
    ]
    mottagare = [
        Mottagare(id=0, e_m=150.0, n_m=1070.0, hojd_over_mark_m=1.5),
        Mottagare(id=1, e_m=85.0, n_m=1070.0, hojd_over_mark_m=2.0),
    ]
    lw_db = np.full((len(kallor), ANTAL_BAND), 94.0, dtype=np.float64)
    ru, py, ru_par, py_par = _kor_py_och_rust_paritet(
        scen, mottagare, kallor, lw_db, reflexordning=1, skarm_dx_m=0.01
    )
    assert ru_par == py_par
    assert float(np.max(np.abs(ru - py))) < 0.05


def test_mode2_paritet_radhus_villkor5_och_banantal() -> None:
    _krav_rust_binar()
    n_rad, n_kol = 30, 40
    terrang = np.full((n_rad, n_kol), 10.0, dtype=np.float64)
    markslag = np.full((n_rad, n_kol), 2, dtype=np.uint8)
    # Tva radhusdelar som delar brandvagg vid e = 80.0 (Villkor 5)
    a1 = Byggnad(
        id="A1",
        e_m=np.array([60.0, 80.0, 80.0, 60.0]),
        n_m=np.array([1060.0, 1060.0, 1090.0, 1090.0]),
        tak_rh2000_m=18.0,
        reflektionsforlust_db=1.0,
    )
    a2 = Byggnad(
        id="A2",
        e_m=np.array([80.0, 100.0, 100.0, 80.0]),
        n_m=np.array([1060.0, 1060.0, 1090.0, 1090.0]),
        tak_rh2000_m=18.0,
        reflektionsforlust_db=1.0,
    )
    scen = Bullerscen(
        terrang_rh2000_m=terrang,
        markslag=markslag,
        e_min_m=0.0,
        n_max_m=1150.0,
        cell_m=5.0,
        byggnader=(a1, a2),
    )
    kallor = [
        Kallsegment(id=0, e_m=50.0, n_m=1040.0, hojd_over_mark_m=0.5, langd_m=10.0, vag_id="V1"),
        Kallsegment(id=1, e_m=110.0, n_m=1040.0, hojd_over_mark_m=0.5, langd_m=10.0, vag_id="V1"),
    ]
    mottagare = [
        Mottagare(id=0, e_m=100.05, n_m=1075.0, hojd_over_mark_m=2.0, byggnad_id="A2"),
        Mottagare(id=1, e_m=70.0, n_m=1045.0, hojd_over_mark_m=2.0),
    ]
    lw_db = np.full((len(kallor), ANTAL_BAND), 92.0, dtype=np.float64)
    ru, py, ru_par, py_par = _kor_py_och_rust_paritet(
        scen, mottagare, kallor, lw_db, reflexordning=1, fasadmarginal_m=0.05
    )
    assert ru_par == py_par
    assert float(np.max(np.abs(ru - py))) < 0.05


def test_mode2_nara_kalla_klustring_felgrans() -> None:
    _krav_rust_binar()
    terrang = np.full((30, 40), 10.0, dtype=np.float64)
    markslag = np.full((30, 40), 2, dtype=np.uint8)
    scen = Bullerscen(
        terrang_rh2000_m=terrang,
        markslag=markslag,
        e_min_m=0.0,
        n_max_m=1150.0,
        cell_m=5.0,
        byggnader=(),
    )
    # 32 kallor inkl. mycket nara kalla (0.05 m) dar noden omsluter mottagaren (min_d <= 0)
    kallor = [
        Kallsegment(
            id=i,
            e_m=50.0 + i * 5.0,
            n_m=1075.0,
            hojd_over_mark_m=0.5,
            langd_m=5.0,
            vag_id="V1",
        )
        for i in range(32)
    ]
    mottagare = [
        Mottagare(id=0, e_m=80.05, n_m=1075.0, hojd_over_mark_m=0.5),
    ]
    lw_db = np.full((len(kallor), ANTAL_BAND), 90.0, dtype=np.float64)
    vader = _homogent_vader()
    a_vag = a_vagning_db()
    r_exakt = kor_scen_rust(
        scen, mottagare, kallor, lw_db, vader, a_vag,
        maxradie_m=500.0, reflexordning=0, felgrans_db=0.0, tradar=2,
    )
    r_skiss = kor_scen_rust(
        scen, mottagare, kallor, lw_db, vader, a_vag,
        maxradie_m=500.0, reflexordning=0, felgrans_db=0.5, tradar=2,
    )
    assert np.all(np.isfinite(r_exakt.niva_a_db))
    assert float(np.max(np.abs(r_skiss.niva_a_db - r_exakt.niva_a_db))) <= 0.5


def test_mode2_tomma_kallor_ger_neg_inf() -> None:
    _krav_rust_binar()
    terrang = np.full((10, 10), 10.0, dtype=np.float64)
    markslag = np.full((10, 10), 2, dtype=np.uint8)
    scen = Bullerscen(
        terrang_rh2000_m=terrang,
        markslag=markslag,
        e_min_m=0.0,
        n_max_m=1050.0,
        cell_m=5.0,
        byggnader=(),
    )
    mottagare = [
        Mottagare(id=0, e_m=20.0, n_m=1025.0, hojd_over_mark_m=2.0),
        Mottagare(id=1, e_m=30.0, n_m=1030.0, hojd_over_mark_m=2.0),
    ]
    lw_db = np.empty((0, ANTAL_BAND), dtype=np.float64)
    res = kor_scen_rust(
        scen, mottagare, [], lw_db, _homogent_vader(), a_vagning_db(),
        maxradie_m=500.0, reflexordning=0, felgrans_db=0.0, tradar=2,
    )
    assert len(res.niva_a_db) == 2
    assert not np.any(np.isfinite(res.niva_a_db))
    assert np.all(res.niva_a_db == -np.inf)


def test_cx23_benchmark_2000_fasad_och_markraster() -> None:
    _krav_rust_binar()
    cell_m = 5.0
    n_rad, n_kol = 200, 200
    terrang = np.full((n_rad, n_kol), 10.0, dtype=np.float64)
    markslag = np.full((n_rad, n_kol), 2, dtype=np.uint8)
    markslag[95:105, :] = 1

    byggnader: list[Byggnad] = []
    mottagare: list[Mottagare] = []
    mid = 0
    for rad_i in range(4):
        for kol_i in range(10):
            be0 = 50.0 + kol_i * 90.0
            bn0 = 1040.0 + rad_i * 90.0 + (50.0 if rad_i >= 2 else 0.0)
            bid = f"B_{rad_i}_{kol_i}"
            byggnader.append(
                Byggnad(
                    id=bid,
                    e_m=np.array([be0, be0 + 40.0, be0 + 40.0, be0]),
                    n_m=np.array([bn0, bn0, bn0 + 30.0, bn0 + 30.0]),
                    tak_rh2000_m=18.0,
                    reflektionsforlust_db=1.0,
                )
            )
            for k in range(50):
                sida = k % 4
                fr = (k // 4) / 13.0
                if sida == 0:
                    me, mn = be0 + 5.0 + fr * 30.0, bn0 - 0.05
                elif sida == 1:
                    me, mn = be0 + 40.05, bn0 + 3.0 + fr * 24.0
                elif sida == 2:
                    me, mn = be0 + 5.0 + fr * 30.0, bn0 + 30.05
                else:
                    me, mn = be0 - 0.05, bn0 + 3.0 + fr * 24.0
                mottagare.append(
                    Mottagare(
                        id=mid,
                        e_m=me,
                        n_m=mn,
                        hojd_over_mark_m=2.0,
                        byggnad_id=bid,
                    )
                )
                mid += 1

    scen = Bullerscen(
        terrang_rh2000_m=terrang,
        markslag=markslag,
        e_min_m=0.0,
        n_max_m=2000.0,
        cell_m=cell_m,
        byggnader=tuple(byggnader),
    )
    # Lagg till 5 m markraster till 4 148 mottagare totalt
    for ei in range(0, 180):
        me = 52.5 + ei * 5.0
        for ni in range(0, 22):
            mn = 1182.5 + ni * 5.0
            if not scen.i_byggnad(me, mn):
                mottagare.append(
                    Mottagare(id=mid, e_m=me, n_m=mn, hojd_over_mark_m=2.0)
                )
                mid += 1
                if len(mottagare) == 4148:
                    break
        if len(mottagare) == 4148:
            break

    kallor = [
        Kallsegment(
            id=i,
            e_m=20.0 + i * 20.0,
            n_m=1240.0,
            hojd_over_mark_m=0.5,
            langd_m=20.0,
            vag_id="E6",
        )
        for i in range(48)
    ]
    lw_db = np.full((len(kallor), ANTAL_BAND), 90.0, dtype=np.float64)
    vader = _homogent_vader()

    self_fore = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    child_fore = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    var_tm = tracemalloc.is_tracing()
    if not var_tm:
        tracemalloc.start()
    else:
        tracemalloc.reset_peak()
    try:
        t0 = time.perf_counter()
        res = kor_scen_rust(
            scen,
            mottagare,
            kallor,
            lw_db,
            vader,
            a_vagning_db(),
            maxradie_m=2000.0,
            reflexordning=1,
            steg_m=5.0,
            felgrans_db=0.5,
            tradar=2,
        )
        dt = time.perf_counter() - t0
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        if not var_tm:
            tracemalloc.stop()
    self_raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    child_raw = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    rss_div = (1024.0 * 1024.0) if sys.platform == "darwin" else 1024.0
    rss_delta_mb = max(self_raw - self_fore, child_raw - child_fore) / rss_div
    peak_mb = peak_bytes / (1024.0 * 1024.0)

    assert len(res.niva_a_db) == 4148
    assert np.all(np.isfinite(res.niva_a_db))
    assert dt < 10.0, f"CX23-benchmark (4148) överskred 10 s: {dt:.2f} s"
    assert rss_delta_mb < 2200.0, f"Topp-RSS-delta överskred 2200 MB: {rss_delta_mb:.1f} MB"
    assert peak_mb < 2200.0, f"Tracemalloc-topp överskred 2200 MB: {peak_mb:.1f} MB"


def test_mode2_paritet_fasadavstand_mindre_an_fasadmarginal() -> None:
    _krav_rust_binar()
    terrang = np.full((30, 40), 10.0, dtype=np.float64)
    markslag = np.full((30, 40), 2, dtype=np.uint8)
    for tak_m in (13.5, 18.0):
        bex = Byggnad(
            id="BEX",
            e_m=np.array([70.0, 90.0, 90.0, 70.0]),
            n_m=np.array([1060.0, 1060.0, 1090.0, 1090.0]),
            tak_rh2000_m=tak_m,
            reflektionsforlust_db=1.0,
        )
        scen = Bullerscen(
            terrang_rh2000_m=terrang,
            markslag=markslag,
            e_min_m=0.0,
            n_max_m=1150.0,
            cell_m=5.0,
            byggnader=(bex,),
        )
        kallor = [
            Kallsegment(
                id=0, e_m=50.0, n_m=1075.0, hojd_over_mark_m=0.5, langd_m=10.0, vag_id="V1"
            ),
        ]
        mottagare = [
            Mottagare(id=0, e_m=90.02, n_m=1075.0, hojd_over_mark_m=2.0, byggnad_id="BEX"),
        ]
        lw_db = np.full((1, ANTAL_BAND), 92.0, dtype=np.float64)
        ru, py, ru_par, py_par = _kor_py_och_rust_paritet(
            scen,
            mottagare,
            kallor,
            lw_db,
            reflexordning=1,
            fasadmarginal_m=0.05,
        )
        assert ru_par == py_par
        assert float(np.max(np.abs(ru - py))) < 0.05


def test_mode2_avvisar_mottagare_inuti_eller_pa_byggnad() -> None:
    _krav_rust_binar()
    terrang = np.full((30, 40), 10.0, dtype=np.float64)
    markslag = np.full((30, 40), 2, dtype=np.uint8)
    bin_hus = Byggnad(
        id="BIN",
        e_m=np.array([70.0, 90.0, 90.0, 70.0]),
        n_m=np.array([1060.0, 1060.0, 1090.0, 1090.0]),
        tak_rh2000_m=18.0,
        reflektionsforlust_db=1.0,
    )
    scen = Bullerscen(
        terrang_rh2000_m=terrang,
        markslag=markslag,
        e_min_m=0.0,
        n_max_m=1150.0,
        cell_m=5.0,
        byggnader=(bin_hus,),
    )
    kallor = [
        Kallsegment(
            id=0, e_m=50.0, n_m=1075.0, hojd_over_mark_m=0.5, langd_m=10.0, vag_id="V1"
        ),
    ]
    lw_db = np.full((1, ANTAL_BAND), 92.0, dtype=np.float64)
    vader = _homogent_vader()
    a_vag = a_vagning_db()

    # Inuti byggnad (med och utan byggnad_id) samt pa/inom 1e-6 m av vagg
    ogiltiga_mottagare = [
        Mottagare(id=0, e_m=80.0, n_m=1075.0, hojd_over_mark_m=2.0, byggnad_id="BIN"),
        Mottagare(id=0, e_m=80.0, n_m=1075.0, hojd_over_mark_m=2.0, byggnad_id=None),
        Mottagare(id=0, e_m=90.0, n_m=1075.0, hojd_over_mark_m=2.0, byggnad_id="BIN"),
        Mottagare(id=0, e_m=90.0 + 5e-7, n_m=1075.0, hojd_over_mark_m=2.0, byggnad_id="BIN"),
    ]
    for m in ogiltiga_mottagare:
        with pytest.raises(BullerRustFel):
            kor_scen_rust(
                scen,
                [m],
                kallor,
                lw_db,
                vader,
                a_vag,
                maxradie_m=500.0,
                reflexordning=1,
                steg_m=5.0,
                felgrans_db=0.0,
                tradar=1,
            )


def test_mode2_paritet_roterad_byggnad_och_hornreflex() -> None:
    _krav_rust_binar()
    terrang = np.full((30, 40), 10.0, dtype=np.float64)
    markslag = np.full((30, 40), 2, dtype=np.uint8)
    # Medurs U-format hus + roterad byggnad + sammanbyggda radhus med reflex mot horn
    u_cw = Byggnad(
        id="U_CW",
        e_m=np.array([30.0, 30.0, 55.0, 55.0, 48.0, 48.0, 37.0, 37.0]),
        n_m=np.array([1060.0, 1095.0, 1095.0, 1060.0, 1060.0, 1085.0, 1085.0, 1060.0]),
        tak_rh2000_m=18.0,
        reflektionsforlust_db=1.0,
    )
    roterad = Byggnad(
        id="ROT",
        e_m=np.array([120.0, 134.0, 126.0, 112.0]),
        n_m=np.array([1065.0, 1073.0, 1087.0, 1079.0]),
        tak_rh2000_m=17.0,
        reflektionsforlust_db=1.0,
    )
    a1 = Byggnad(
        id="A1",
        e_m=np.array([65.0, 80.0, 80.0, 65.0]),
        n_m=np.array([1090.0, 1090.0, 1110.0, 1110.0]),
        tak_rh2000_m=18.0,
        reflektionsforlust_db=1.0,
    )
    a2 = Byggnad(
        id="A2",
        e_m=np.array([80.0, 95.0, 95.0, 80.0]),
        n_m=np.array([1090.0, 1090.0, 1110.0, 1110.0]),
        tak_rh2000_m=18.0,
        reflektionsforlust_db=1.0,
    )
    scen = Bullerscen(
        terrang_rh2000_m=terrang,
        markslag=markslag,
        e_min_m=0.0,
        n_max_m=1150.0,
        cell_m=5.0,
        byggnader=(u_cw, roterad, a1, a2),
    )
    kallor = [
        Kallsegment(
            id=0, e_m=42.5, n_m=1045.0, hojd_over_mark_m=0.5, langd_m=10.0, vag_id="V1"
        ),
        Kallsegment(
            id=1, e_m=105.0, n_m=1050.0, hojd_over_mark_m=0.5, langd_m=10.0, vag_id="V1"
        ),
    ]
    mottagare = [
        Mottagare(id=0, e_m=42.5, n_m=1075.0, hojd_over_mark_m=2.0),
        Mottagare(id=1, e_m=80.0, n_m=1070.0, hojd_over_mark_m=2.0),
        Mottagare(id=2, e_m=110.0, n_m=1092.0, hojd_over_mark_m=2.0),
    ]
    lw_db = np.full((len(kallor), ANTAL_BAND), 92.0, dtype=np.float64)
    ru, py, ru_par, py_par = _kor_py_och_rust_paritet(
        scen,
        mottagare,
        kallor,
        lw_db,
        reflexordning=1,
        fasadmarginal_m=0.05,
    )
    assert ru_par == py_par
    assert float(np.max(np.abs(ru - py))) < 0.05


def test_mode2_paritet_kollinear_vaggkant() -> None:
    _krav_rust_binar()
    terrang = np.full((30, 40), 10.0, dtype=np.float64)
    markslag = np.full((30, 40), 2, dtype=np.uint8)
    edge_box = Byggnad(
        id="EDGE_BOX",
        e_m=np.array([60.0, 80.0, 80.0, 60.0]),
        n_m=np.array([1060.0, 1060.0, 1075.0, 1075.0]),
        tak_rh2000_m=18.0,
        reflektionsforlust_db=1.0,
    )
    rot_edge = Byggnad(
        id="ROT_EDGE",
        e_m=np.array([100.0, 110.0, 102.0, 92.0]),
        n_m=np.array([1060.0, 1066.0, 1080.0, 1074.0]),
        tak_rh2000_m=18.0,
        reflektionsforlust_db=1.0,
    )
    scen = Bullerscen(
        terrang_rh2000_m=terrang,
        markslag=markslag,
        e_min_m=0.0,
        n_max_m=1150.0,
        cell_m=5.0,
        byggnader=(edge_box, rot_edge),
    )
    lw_db = np.full((1, ANTAL_BAND), 92.0, dtype=np.float64)

    # Kollineara stralar langs bottom, top, left, right samt tva roterade kanter
    par_fall = [
        # (k_e, k_n, m_e, m_n)
        (40.0, 1060.0, 90.0, 1060.0),  # bottom (n_min)
        (40.0, 1075.0, 90.0, 1075.0),  # top (n_max)
        (60.0, 1045.0, 60.0, 1090.0),  # left (e_min)
        (80.0, 1045.0, 80.0, 1090.0),  # right (e_max)
        (90.0, 1054.0, 120.0, 1072.0),  # rot_edge_1: (100,1060)-(110,1066)
        (112.0, 1086.0, 82.0, 1068.0),  # rot_edge_2: (102,1080)-(92,1074)
    ]
    for idx, (ke, kn, me, mn) in enumerate(par_fall):
        kallor = [
            Kallsegment(
                id=0, e_m=ke, n_m=kn, hojd_over_mark_m=0.5, langd_m=10.0, vag_id=f"E{idx}"
            )
        ]
        mottagare = [Mottagare(id=0, e_m=me, n_m=mn, hojd_over_mark_m=2.0)]
        for refl in (0, 1):
            ru, py, ru_par, py_par = _kor_py_och_rust_paritet(
                scen,
                mottagare,
                kallor,
                lw_db,
                reflexordning=refl,
                fasadmarginal_m=0.05,
            )
            assert ru_par == py_par
            diff = float(np.max(np.abs(ru - py)))
            assert diff < 0.05, f"Kollinear kant {idx} (refl={refl}): diff={diff:.4f} dB"


def test_mode2_avvisar_submillimeter_ben() -> None:
    _krav_rust_binar()
    terrang = np.full((10, 10), 10.0, dtype=np.float64)
    markslag = np.full((10, 10), 2, dtype=np.uint8)
    scen = Bullerscen(
        terrang_rh2000_m=terrang,
        markslag=markslag,
        e_min_m=0.0,
        n_max_m=1050.0,
        cell_m=5.0,
        byggnader=(),
    )
    kallor = [
        Kallsegment(id=0, e_m=25.0, n_m=1025.0, hojd_over_mark_m=0.5, langd_m=10.0, vag_id="V1")
    ]
    mottagare = [Mottagare(id=0, e_m=25.0 + 5e-4, n_m=1025.0, hojd_over_mark_m=2.0)]
    lw_db = np.full((1, ANTAL_BAND), 90.0, dtype=np.float64)

    with pytest.raises(BullerFel):
        bygg_banuppsattning(scen, mottagare, kallor, maxradie_m=500.0, reflexordning=0)

    with pytest.raises(BullerRustFel):
        kor_scen_rust(
            scen,
            mottagare,
            kallor,
            lw_db,
            _homogent_vader(),
            a_vagning_db(),
            maxradie_m=500.0,
            reflexordning=0,
            felgrans_db=0.0,
            tradar=1,
        )

    # Reflexben kortare an 1 mm (d1 = 5e-4, d2 = 5e-4, samt same_side eps = 2e-6)
    rbox = Byggnad(
        id="RBOX",
        e_m=np.array([20.0, 30.0, 30.0, 20.0]),
        n_m=np.array([1030.0, 1030.0, 1040.0, 1040.0]),
        tak_rh2000_m=18.0,
        reflektionsforlust_db=1.0,
    )
    scen_refl = Bullerscen(
        terrang_rh2000_m=terrang,
        markslag=markslag,
        e_min_m=0.0,
        n_max_m=1050.0,
        cell_m=5.0,
        byggnader=(rbox,),
    )
    vader = _homogent_vader()
    a_vag = a_vagning_db()
    for ke, kn, me, mn in (
        (25.0, 1030.0 - 5e-4, 25.0, 1020.0),  # d1 = 5e-4 m
        (25.0, 1020.0, 25.0, 1030.0 - 5e-4),  # d2 = 5e-4 m
        (25.0, 1020.0, 25.0, 1030.0 - 2e-6),  # same_side eps = 2e-6 m
    ):
        k_refl = [
            Kallsegment(id=0, e_m=ke, n_m=kn, hojd_over_mark_m=0.5, langd_m=10.0, vag_id="V1")
        ]
        m_refl = [Mottagare(id=0, e_m=me, n_m=mn, hojd_over_mark_m=2.0)]
        with pytest.raises(BullerFel):
            bygg_banuppsattning(
                scen_refl,
                m_refl,
                k_refl,
                maxradie_m=500.0,
                reflexordning=1,
                fasadmarginal_m=0.05,
            )
        with pytest.raises(BullerRustFel):
            kor_scen_rust(
                scen_refl,
                m_refl,
                k_refl,
                lw_db,
                vader,
                a_vag,
                maxradie_m=500.0,
                reflexordning=1,
                fasadmarginal_m=0.05,
                felgrans_db=0.0,
                tradar=1,
            )

    # Precis over 1 mm (1.001e-3 m) ska ge matchande OK i bade Python och Rust
    for ke, kn, me, mn in (
        (25.0, 1030.0 - 1.001e-3, 25.0, 1020.0),
        (25.0, 1020.0, 25.0, 1030.0 - 1.001e-3),
    ):
        k_ok = [
            Kallsegment(id=0, e_m=ke, n_m=kn, hojd_over_mark_m=0.5, langd_m=10.0, vag_id="V1")
        ]
        m_ok = [Mottagare(id=0, e_m=me, n_m=mn, hojd_over_mark_m=2.0)]
        ru, py, ru_par, py_par = _kor_py_och_rust_paritet(
            scen_refl,
            m_ok,
            k_ok,
            lw_db,
            maxradie_m=500.0,
            reflexordning=1,
            fasadmarginal_m=0.05,
        )
        assert ru_par == py_par == 2
        assert float(np.max(np.abs(ru - py))) < 0.05


def test_mode2_kallgrupp_och_flervaningskolumn_paritet() -> None:
    _krav_rust_binar()
    terrang = np.full((36, 36), 10.0, dtype=np.float64)
    markslag = np.full((36, 36), 2, dtype=np.uint8)
    b1 = Byggnad(
        id="B1",
        e_m=np.array([65.0, 78.0, 78.0, 65.0]),
        n_m=np.array([1040.0, 1040.0, 1140.0, 1140.0]),
        tak_rh2000_m=25.0,
        reflektionsforlust_db=1.0,
    )
    b2 = Byggnad(
        id="B2",
        e_m=np.array([105.0, 118.0, 118.0, 105.0]),
        n_m=np.array([1040.0, 1040.0, 1140.0, 1140.0]),
        tak_rh2000_m=25.0,
        reflektionsforlust_db=1.0,
    )
    m_bygg = Byggnad(
        id="MF",
        e_m=np.array([145.0, 158.0, 158.0, 145.0]),
        n_m=np.array([1055.0, 1055.0, 1125.0, 1125.0]),
        tak_rh2000_m=25.0,
        reflektionsforlust_db=1.0,
    )
    scen = Bullerscen(
        terrang_rh2000_m=terrang,
        markslag=markslag,
        e_min_m=0.0,
        n_max_m=1180.0,
        cell_m=5.0,
        byggnader=(b1, b2, m_bygg),
    )

    kallor: list[Kallsegment] = []
    lw_rows: list[np.ndarray] = []
    for n_pos in (1060.0, 1080.0, 1100.0, 1120.0):
        for h_k, lw_bas in ((0.05, 87.0), (0.30, 82.0), (0.75, 85.0)):
            kallor.append(
                Kallsegment(
                    id=len(kallor),
                    e_m=35.0,
                    n_m=n_pos,
                    hojd_over_mark_m=h_k,
                    langd_m=20.0,
                    vag_id="V_KG",
                )
            )
            rad = np.full(ANTAL_BAND, lw_bas, dtype=np.float64)
            rad[14:19] += 5.0
            lw_rows.append(rad)
    lw_db = np.vstack(lw_rows)

    mottagare: list[Mottagare] = []
    for van, mh in enumerate((2.0, 5.0, 8.0, 11.0, 14.0), start=1):
        mottagare.append(
            Mottagare(
                id=len(mottagare),
                e_m=144.95,
                n_m=1090.0,
                hojd_over_mark_m=mh,
                byggnad_id="MF",
                vaning=van,
            )
        )
    mottagare.append(Mottagare(id=len(mottagare), e_m=92.0, n_m=1090.0, hojd_over_mark_m=2.0))
    mottagare.append(Mottagare(id=len(mottagare), e_m=132.0, n_m=1090.0, hojd_over_mark_m=2.0))

    ru, py, ru_par, py_par = _kor_py_och_rust_paritet(
        scen,
        mottagare,
        kallor,
        lw_db,
        maxradie_m=500.0,
        reflexordning=1,
    )
    assert ru_par == py_par
    max_diff = float(np.max(np.abs(ru - py)))
    assert max_diff < 0.05, f"KallGrupp/flervaningsparitet avvek: {max_diff:.4f} dB"

    res_t1 = kor_scen_rust(
        scen,
        mottagare,
        kallor,
        lw_db,
        _homogent_vader(),
        a_vagning_db(),
        maxradie_m=500.0,
        reflexordning=1,
        felgrans_db=0.0,
        tradar=1,
    )
    assert np.array_equal(ru, res_t1.niva_a_db)


def test_mode2_tat_stad_och_kuperad_felgrans_garanti() -> None:
    _krav_rust_binar()
    n_cell = 44
    cell_m = 5.0
    xs = np.arange(n_cell)[None, :] * cell_m
    ys = np.arange(n_cell)[:, None] * cell_m
    plan_z = np.full((n_cell, n_cell), 10.0, dtype=np.float64)
    kuperad_z = 10.0 + 1.8 * np.sin(2.0 * np.pi * xs / 220.0) + 0.02 * ys
    markslag = np.full((n_cell, n_cell), 2, dtype=np.uint8)

    byggnader: list[Byggnad] = []
    for ix, e0 in enumerate((25.0, 80.0, 155.0)):
        for iy, n0 in enumerate((1025.0, 1085.0, 1145.0)):
            byggnader.append(
                Byggnad(
                    id=f"G_{ix}_{iy}",
                    e_m=np.array([e0, e0 + 22.0, e0 + 22.0, e0]),
                    n_m=np.array([n0, n0, n0 + 22.0, n0 + 22.0]),
                    tak_rh2000_m=30.0,
                    reflektionsforlust_db=1.0,
                )
            )

    kallor: list[Kallsegment] = []
    lw_rows: list[np.ndarray] = []
    for n_pos in np.linspace(1020.0, 1185.0, 8):
        for h_k, lw_bas in ((0.05, 88.0), (0.30, 83.0), (0.75, 85.0)):
            kallor.append(
                Kallsegment(
                    id=len(kallor),
                    e_m=120.0,
                    n_m=float(n_pos),
                    hojd_over_mark_m=h_k,
                    langd_m=22.0,
                    vag_id="V_MAIN",
                )
            )
            lw_rows.append(np.full(ANTAL_BAND, lw_bas, dtype=np.float64))
    lw_db = np.vstack(lw_rows)

    mottagare: list[Mottagare] = []
    for b_idx, b in enumerate(byggnader):
        be = float(np.min(b.e_m)) - 0.05 if b_idx >= 3 else float(np.max(b.e_m)) + 0.05
        bn = float(0.5 * (np.min(b.n_m) + np.max(b.n_m)))
        for van, mh in enumerate((2.0, 5.0, 8.0, 11.0, 14.0), start=1):
            mottagare.append(
                Mottagare(
                    id=len(mottagare),
                    e_m=be,
                    n_m=bn,
                    hojd_over_mark_m=mh,
                    byggnad_id=b.id,
                    vaning=van,
                )
            )
    for me in (10.0, 58.0, 138.0, 195.0):
        for mn in (1060.0, 1115.0, 1175.0):
            mottagare.append(Mottagare(id=len(mottagare), e_m=me, n_m=mn, hojd_over_mark_m=2.0))

    vader = _homogent_vader()
    a_vag = a_vagning_db()
    for namn, terrang in (("plan", plan_z), ("kuperad", kuperad_z)):
        scen = Bullerscen(
            terrang_rh2000_m=terrang,
            markslag=markslag,
            e_min_m=0.0,
            n_max_m=1220.0,
            cell_m=cell_m,
            byggnader=tuple(byggnader),
        )
        r0 = kor_scen_rust(
            scen,
            mottagare,
            kallor,
            lw_db,
            vader,
            a_vag,
            maxradie_m=1000.0,
            reflexordning=1,
            felgrans_db=0.0,
            tradar=2,
        )
        r5_t2 = kor_scen_rust(
            scen,
            mottagare,
            kallor,
            lw_db,
            vader,
            a_vag,
            maxradie_m=1000.0,
            reflexordning=1,
            felgrans_db=0.5,
            tradar=2,
        )
        r5_t1 = kor_scen_rust(
            scen,
            mottagare,
            kallor,
            lw_db,
            vader,
            a_vag,
            maxradie_m=1000.0,
            reflexordning=1,
            felgrans_db=0.5,
            tradar=1,
        )
        assert np.array_equal(r5_t2.niva_a_db, r5_t1.niva_a_db), f"{namn}: ej trad-deterministisk"
        assert r5_t2.antal_beraknade_par < r0.antal_beraknade_par, (
            f"{namn}: gallring uteblev ({r5_t2.antal_beraknade_par} >= {r0.antal_beraknade_par})"
        )
        diff = r0.niva_a_db - r5_t2.niva_a_db
        assert float(np.min(diff)) >= -1e-6, (
            f"{namn}: ovre grans brots: min_diff={float(np.min(diff)):.6f}"
        )
        assert float(np.max(diff)) <= 0.5 + 1e-6, (
            f"{namn}: felgrans > 0.5 dB: {float(np.max(diff)):.6f}"
        )


def test_mode2_m41b_motexempel_felgrans_garanti() -> None:
    """Verifierar ``0 <= L_exact - L_pruned <= felgrans_db`` på samtliga M4.1b-motexempel."""
    _krav_rust_binar()
    base_tab = las_markklasstabell()
    markslag = dict(base_tab.markslag)
    markslag[20] = Markklass(
        kod=20,
        namn="mjuk20",
        impedansklass="A",
        flodesresistivitet_kNsm4=20.0,
        rahetsklass="C",
        rahet_m=0.2,
    )
    markslag[21] = Markklass(
        kod=21,
        namn="hard100k",
        impedansklass="G",
        flodesresistivitet_kNsm4=100000.0,
        rahetsklass="N",
        rahet_m=0.0,
    )
    markslag[22] = Markklass(
        kod=22,
        namn="gras200_r005",
        impedansklass="D",
        flodesresistivitet_kNsm4=200.0,
        rahetsklass="M",
        rahet_m=0.05,
    )
    tab: Markklasstabell = dataclasses.replace(base_tab, markslag=markslag)
    vader = _homogent_vader()
    a_vag = a_vagning_db()

    def _lw_band(band_idx: int, level: float) -> np.ndarray:
        lw = np.full(ANTAL_BAND, -200.0, dtype=np.float64)
        lw[band_idx] = level
        return lw

    def _box(bid: str, e0: float, e1: float, n0: float, n1: float, tak: float) -> Byggnad:
        return Byggnad(
            id=bid,
            e_m=np.array([e0, e1, e1, e0], dtype=np.float64),
            n_m=np.array([n0, n0, n1, n1], dtype=np.float64),
            tak_rh2000_m=tak,
            reflektionsforlust_db=1.0,
        )

    def _kalla(kid: int, e: float, n: float, h: float, vag: str = "V0") -> Kallsegment:
        return Kallsegment(id=kid, e_m=e, n_m=n, hojd_over_mark_m=h, langd_m=1.0, vag_id=vag)

    def _verifiera(
        namn: str,
        scen: Bullerscen,
        mottagare: list[Mottagare],
        kallor: list[Kallsegment],
        lw_db: np.ndarray,
        *,
        fg: float = 0.5,
        refl: int = 0,
        ovre: float = 15.0,
        krav_gallring: bool = True,
    ) -> None:
        r0 = kor_scen_rust(
            scen,
            mottagare,
            kallor,
            lw_db,
            vader,
            a_vag,
            maxradie_m=2000.0,
            reflexordning=refl,
            felgrans_db=0.0,
            ovre_grans_marginal_db=ovre,
            tabell=tab,
            tradar=2,
        )
        rp_t2 = kor_scen_rust(
            scen,
            mottagare,
            kallor,
            lw_db,
            vader,
            a_vag,
            maxradie_m=2000.0,
            reflexordning=refl,
            felgrans_db=fg,
            ovre_grans_marginal_db=ovre,
            tabell=tab,
            tradar=2,
        )
        rp_t1 = kor_scen_rust(
            scen,
            mottagare,
            kallor,
            lw_db,
            vader,
            a_vag,
            maxradie_m=2000.0,
            reflexordning=refl,
            felgrans_db=fg,
            ovre_grans_marginal_db=ovre,
            tabell=tab,
            tradar=1,
        )
        assert np.array_equal(rp_t2.niva_a_db, rp_t1.niva_a_db), f"{namn}: ej trad-deterministisk"
        if krav_gallring:
            assert rp_t2.antal_beraknade_par < r0.antal_beraknade_par, (
                f"{namn}: gallring uteblev "
                f"({rp_t2.antal_beraknade_par} vs {r0.antal_beraknade_par})"
            )
        diff = r0.niva_a_db - rp_t2.niva_a_db
        assert float(np.min(diff)) >= -1e-6, f"{namn}: ovre grans brots ({float(np.min(diff)):.6f})"
        assert float(np.max(diff)) <= fg + 1e-6, f"{namn}: diff > {fg}: {float(np.max(diff)):.6f}"
        assert bool(np.all(diff <= rp_t2.felgrans_db + 1e-6)), (
            f"{namn}: diff > res.felgrans_db ({float(np.max(diff - rp_t2.felgrans_db)):.6f})"
        )

    # 1. Auditor probe8: BaslinjeKarna fallback under hull_double
    scen_p8 = Bullerscen(
        terrang_rh2000_m=np.full((24, 26), 10.0),
        markslag=np.full((24, 26), 22, dtype=np.uint8),
        e_min_m=0.0,
        n_max_m=1270.0,
        cell_m=10.0,
        byggnader=(
            _box("b1", 21.1276, 31.9935, 1050.0, 1250.0, 27.5655),
            _box("b2", 33.7143, 39.4765, 1050.0, 1250.0, 33.5093),
        ),
    )
    k_p8 = [_kalla(0, 200.0, 1150.0, 0.5, "V_FAR")]
    lw_p8 = [_lw_band(20, 105.0)]
    for j in range(1, 21):
        k_p8.append(_kalla(j, 10.0, 1150.0 + j * 0.001, 0.54345, "V_SCR"))
        lw_p8.append(_lw_band(20, 99.0))
    _verifiera(
        "probe8",
        scen_p8,
        [Mottagare(0, 40.6124, 1150.0, 21.5369)],
        k_p8,
        np.vstack(lw_p8),
        krav_gallring=False,
    )

    # 2-5. Challenger 2-byggnadsfall (flat_5709, flat_2507, sloped_3805, sloped_3846)
    def _2bldg_scen(
        namn: str,
        d: float,
        z0: float,
        slope: float,
        hs: float,
        hr: float,
        code: int,
        ivs: list[tuple[float, float, float]],
        b_idx: int,
        near_boost: float,
    ) -> None:
        nx = int(math.ceil((d + 80.0) / 10.0)) + 2
        e_cols = np.arange(nx, dtype=np.float64) * 10.0 + 5.0
        terr = np.broadcast_to((z0 + slope * e_cols)[None, :], (30, nx)).copy()
        scen = Bullerscen(
            terrang_rh2000_m=terr,
            markslag=np.full((30, nx), code, dtype=np.uint8),
            e_min_m=0.0,
            n_max_m=1300.0,
            cell_m=10.0,
            byggnader=(
                _box("b1", ivs[0][0], ivs[0][1], 1040.0, 1260.0, ivs[0][2]),
                _box("b2", ivs[1][0], ivs[1][1], 1040.0, 1260.0, ivs[1][2]),
            ),
        )
        kallor = [_kalla(j, d + 1.0 + 0.1 * j, 1150.0, 0.5, "VN") for j in range(4)] + [
            _kalla(4 + j, 0.0, 1150.0 + 0.001 * j, hs, "VS") for j in range(8)
        ]
        lw = np.vstack(
            [_lw_band(b_idx, 90.0 + near_boost) for _ in range(4)]
            + [_lw_band(b_idx, 100.0) for _ in range(8)]
        )
        for fg in (0.05, 0.5, 1.0):
            _verifiera(f"{namn}_fg{fg}", scen, [Mottagare(0, d, 1150.0, hr)], kallor, lw, fg=fg)

    _2bldg_scen(
        "flat_5709",
        44.98,
        10.0,
        0.0,
        0.05,
        5.0,
        20,
        [
            (2.875115809021613, 14.431591405430092, 23.84282395941286),
            (40.57831782772597, 43.97687778614725, 24.96414050932731),
        ],
        16,
        25.0,
    )
    _2bldg_scen(
        "flat_2507",
        62.20,
        10.0,
        0.0,
        0.005,
        2.0,
        1,
        [
            (2.170409752206403, 26.694576804723894, 14.203955020937356),
            (55.87647264169016, 61.20172662224054, 12.745262065413204),
        ],
        16,
        25.0,
    )
    _2bldg_scen(
        "sloped_3805",
        54.482,
        8.004,
        0.0218,
        0.005,
        2.0,
        21,
        [
            (3.3780950312521862, 12.805082409023774, 10.483119568637527),
            (15.31632531539595, 24.08757420548119, 11.005250986153516),
        ],
        17,
        45.0,
    )
    _2bldg_scen(
        "sloped_3846",
        314.055,
        7.432,
        0.1224,
        0.05,
        14.0,
        21,
        [
            (28.947997498083463, 42.56767614529187, 31.43576975674257),
            (50.341780845223056, 67.63834023784563, 28.76862343294509),
        ],
        13,
        55.0,
    )

    # 6. Reviewer 8% lutande dalgang med reflexordning=1
    y_c = 1300.0 - (np.arange(40, dtype=np.float64) + 0.5) * 10.0
    terr_v = np.broadcast_to((26.0 - 0.08 * (y_c - 900.0))[:, None], (40, 30)).copy()
    scen_v = Bullerscen(
        terrang_rh2000_m=terr_v,
        markslag=np.full((40, 30), 1, dtype=np.uint8),
        e_min_m=0.0,
        n_max_m=1300.0,
        cell_m=10.0,
        byggnader=(
            _box("rw1", 120.0, 140.0, 950.0, 1250.0, 35.0),
            _box("rw2", 160.0, 180.0, 950.0, 1250.0, 45.0),
        ),
    )
    _verifiera(
        "slope_8pct_refl1",
        scen_v,
        [Mottagare(0, 150.0, 1020.0, 4.0)],
        [_kalla(0, 149.0, 1021.0, 0.5, "VN"), _kalla(1, 145.0, 1150.5, 0.5, "VS")],
        np.vstack([_lw_band(10, 95.0), _lw_band(10, 100.0)]),
        refl=1,
    )

    # 7. Reviewer lag byggnad h_b=0.72 m pa plan mark
    scen_low = Bullerscen(
        terrang_rh2000_m=np.full((30, 45), 10.0),
        markslag=np.full((30, 45), 1, dtype=np.uint8),
        e_min_m=0.0,
        n_max_m=1300.0,
        cell_m=10.0,
        byggnader=(_box("low", 160.0, 172.0, 1050.0, 1250.0, 10.72),),
    )
    _verifiera(
        "low_hb_0.72m",
        scen_low,
        [Mottagare(0, 345.53, 1150.0, 2.96)],
        [_kalla(j, 340.0 + 0.1 * j, 1150.0, 0.75, "VN") for j in range(4)]
        + [_kalla(4 + j, 20.0, 1150.0 + 0.001 * j, 0.75, "VS") for j in range(8)],
        np.vstack([_lw_band(6, 85.0) for _ in range(4)] + [_lw_band(6, 100.0) for _ in range(8)]),
    )

    # 8. Snävt ovre_grans_marginal_db=3.0 pa hard plan mark (50 Hz)
    scen_ovre = Bullerscen(
        terrang_rh2000_m=np.full((20, 20), 10.0),
        markslag=np.full((20, 20), 21, dtype=np.uint8),
        e_min_m=0.0,
        n_max_m=200.0,
        cell_m=10.0,
        byggnader=(),
    )
    _verifiera(
        "ovre_grans_3.0",
        scen_ovre,
        [Mottagare(0, 180.0, 100.0, 0.005)],
        [_kalla(j, 178.0 + 0.1 * j, 100.0, 0.005, "VN") for j in range(4)]
        + [_kalla(4 + j, 10.0, 100.0 + 0.001 * j, 0.005, "VS") for j in range(8)],
        np.vstack([_lw_band(3, 60.0) for _ in range(4)] + [_lw_band(3, 100.0) for _ in range(8)]),
        ovre=3.0,
    )

    # 9. Kuperad hard mark (sigma=200k) utan byggnader (45 dB non-planar fallback)
    xs = (np.arange(30, dtype=np.float64) + 0.5) * 10.0
    ridge_z = 10.0 + 8.0 * np.exp(-((xs - 150.0) / 30.0) ** 2)
    scen_ridge = Bullerscen(
        terrang_rh2000_m=np.broadcast_to(ridge_z[None, :], (20, 30)).copy(),
        markslag=np.full((20, 30), 2, dtype=np.uint8),
        e_min_m=0.0,
        n_max_m=200.0,
        cell_m=10.0,
        byggnader=(),
    )
    _verifiera(
        "sigma200k_curved_ridge",
        scen_ridge,
        [Mottagare(0, 260.0, 100.0, 1.5)],
        [_kalla(j, 255.0 + 0.1 * j, 100.0, 0.5, "VN") for j in range(4)]
        + [_kalla(4 + j, 40.0, 100.0 + 0.001 * j, 0.5, "VS") for j in range(8)],
        np.vstack(
            [_lw_band(24, 110.0) for _ in range(4)] + [_lw_band(24, 110.0) for _ in range(8)]
        ),
    )


def test_mode2_m41b_r4_koherent_mark_motexempel_felgrans_garanti() -> None:
    """Verifierar ``0 <= L_exact - L_pruned <= felgrans_db`` på 11 r3/r4-motexempel."""
    _krav_rust_binar()
    tab = las_markklasstabell()
    vader = _homogent_vader()
    a_vag = a_vagning_db()

    def _lw_band(band_idx: int, level: float) -> np.ndarray:
        lw = np.full(ANTAL_BAND, -200.0, dtype=np.float64)
        lw[band_idx] = level
        return lw

    def _box(bid: str, e0: float, e1: float, n0: float, n1: float, tak: float) -> Byggnad:
        return Byggnad(
            id=bid,
            e_m=np.array([e0, e1, e1, e0], dtype=np.float64),
            n_m=np.array([n0, n0, n1, n1], dtype=np.float64),
            tak_rh2000_m=tak,
            reflektionsforlust_db=1.0,
        )

    def _kalla(kid: int, e: float, n: float, h: float, vag: str = "V0") -> Kallsegment:
        return Kallsegment(id=kid, e_m=e, n_m=n, hojd_over_mark_m=h, langd_m=1.0, vag_id=vag)

    # 7 Challenger-3 + 4 Explorer-1 motexempel for koherent 4-strale markreflektion & TC-101327
    motexempel: list[
        tuple[
            str,
            int,
            int,
            float,
            float,
            float,
            float,
            list[tuple[float, float, float]],
            float,
            float,
        ]
    ] = [
        (
            "double_sigma20k_b15",
            1,
            15,
            343.47,
            0.0,
            0.0066,
            1.8154,
            [(150.198626, 157.927645, 25.426064), (169.194733, 173.764667, 28.883651)],
            153.0,
            2.0,
        ),
        (
            "Case_3672",
            2,
            11,
            374.98,
            0.0,
            0.1009,
            0.3265,
            [(196.206785, 206.619082, 16.912591), (219.302854, 221.029613, 12.942590)],
            141.0,
            2.0,
        ),
        (
            "single_w12_b21",
            2,
            21,
            393.28,
            0.0,
            0.0557,
            0.1300,
            [(230.682039, 242.911183, 15.736933)],
            151.0,
            2.0,
        ),
        (
            "Case_3092",
            2,
            13,
            415.27,
            0.0,
            0.0312,
            0.2850,
            [(224.883761, 232.565195, 18.460194)],
            142.5,
            2.0,
        ),
        (
            "Case_6002",
            2,
            11,
            404.99,
            0.0,
            0.1932,
            0.3788,
            [(238.327919, 245.803882, 16.728591), (269.120166, 288.282587, 12.341302)],
            139.5,
            2.0,
        ),
        (
            "single_w12_sigma20k",
            1,
            13,
            381.04,
            0.0,
            0.2182,
            0.0057,
            [(170.066193, 184.152671, 19.774138)],
            145.5,
            2.0,
        ),
        (
            "Case_987",
            2,
            15,
            406.79,
            0.0,
            0.3954,
            3.6659,
            [(178.262417, 185.634738, 23.086843), (196.395658, 215.976137, 19.503846)],
            148.5,
            2.0,
        ),
        (
            "Worst_n1",
            1,
            9,
            377.1461130590828,
            -0.06982700378750453,
            0.006220505559625064,
            0.009339447281034231,
            [(122.15155761219592, 124.01999097938452, 26.751630568571358)],
            135.0,
            2.0,
        ),
        (
            "Worst_n2",
            4,
            0,
            374.41270720133707,
            0.0,
            0.17404217099684333,
            0.029534937917532308,
            [
                (78.01465886298188, 114.44499700988564, 19.354456326691256),
                (119.23867149343992, 154.73912389303888, 20.077126025011275),
                (155.49994442359775, 188.11653658937, 16.436632460849093),
            ],
            145.0,
            12.0,
        ),
        (
            "Worst_h2",
            1,
            6,
            142.62202513507768,
            -0.013357871434225555,
            0.048993686977320365,
            0.021612119083596233,
            [
                (25.774963956025633, 49.73342111197353, 11.196920903811515),
                (75.15504451982532, 90.70259093809206, 11.443503502941693),
            ],
            145.0,
            12.0,
        ),
        (
            "Worst_h3",
            2,
            17,
            436.8934262778787,
            -0.0009943458820492702,
            0.07844393253461467,
            0.020035194805795225,
            [
                (37.4007859496376, 75.96967719225842, 28.17402393545144),
                (84.72977779641292, 86.67085949873865, 38.956650070326354),
                (106.63501919054866, 115.02184580677991, 25.759130298877608),
                (128.58226081080036, 158.43039142148555, 25.539527864948028),
            ],
            145.0,
            2.0,
        ),
    ]

    for namn, code, b_idx, d, slope, hs, hr, ivs, far_lw, near_dx in motexempel:
        nx = int(math.ceil((d + 40.0) / 10.0)) + 2
        e_cols = np.arange(nx, dtype=np.float64) * 10.0 + 5.0
        terr = np.broadcast_to((10.0 + slope * (e_cols - 10.0))[None, :], (26, nx)).copy()
        scen = Bullerscen(
            terrang_rh2000_m=terr,
            markslag=np.full((26, nx), code, dtype=np.uint8),
            e_min_m=0.0,
            n_max_m=1250.0,
            cell_m=10.0,
            byggnader=tuple(
                _box(f"b{idx}", xa, xb, 1020.0, 1220.0, tak)
                for idx, (xa, xb, tak) in enumerate(ivs)
            ),
        )
        mottagare = [Mottagare(0, 10.0 + d, 1120.0, hr)]
        kallor = [
            _kalla(j, 10.0 + d + near_dx + 0.01 * j, 1120.0, 0.5, "VN") for j in range(16)
        ] + [
            _kalla(16 + j, 10.0, 1120.0 + 0.001 * j, hs, "VS") for j in range(8)
        ]
        lw_db = np.vstack(
            [_lw_band(b_idx, 90.0) for _ in range(16)]
            + [_lw_band(b_idx, far_lw) for _ in range(8)]
        )
        r0 = kor_scen_rust(
            scen,
            mottagare,
            kallor,
            lw_db,
            vader,
            a_vag,
            maxradie_m=2000.0,
            reflexordning=0,
            felgrans_db=0.0,
            ovre_grans_marginal_db=15.0,
            tabell=tab,
            tradar=2,
        )
        rp_t2 = kor_scen_rust(
            scen,
            mottagare,
            kallor,
            lw_db,
            vader,
            a_vag,
            maxradie_m=2000.0,
            reflexordning=0,
            felgrans_db=0.5,
            ovre_grans_marginal_db=15.0,
            tabell=tab,
            tradar=2,
        )
        rp_t1 = kor_scen_rust(
            scen,
            mottagare,
            kallor,
            lw_db,
            vader,
            a_vag,
            maxradie_m=2000.0,
            reflexordning=0,
            felgrans_db=0.5,
            ovre_grans_marginal_db=15.0,
            tabell=tab,
            tradar=1,
        )
        assert np.array_equal(rp_t2.niva_a_db, rp_t1.niva_a_db), f"{namn}: ej trad-deterministisk"
        diff = float(r0.niva_a_db[0] - rp_t2.niva_a_db[0])
        assert diff >= -1e-6, f"{namn}: ovre grans brots ({diff:.6f})"
        assert diff <= 0.5 + 1e-6, f"{namn}: diff={diff:.6f} > 0.5"
        assert diff <= float(rp_t2.felgrans_db[0]) + 1e-6, (
            f"{namn}: diff={diff:.6f} > res.felgrans_db={float(rp_t2.felgrans_db[0]):.6f}"
        )


def test_extrem_luftabsorption_paritet_och_mode2_felgrans() -> None:
    """Regression för klampad monoton A0 (> 315.32 dB) och täta t2/t3-tangenter."""
    _krav_rust_binar()

    # 1. Mode 1 paritet mot Python Nord2000Karna(luftabsorption="monoton")
    mode1_fall = [
        ("25C_20RH_1995m", 25.0, 20.0, 1995.0),
        ("15C_70RH_1623.24m", 15.0, 70.0, 1623.24),
        ("15C_70RH_4829m", 15.0, 70.0, 4829.0),
        ("30C_15RH_4000m", 30.0, 15.0, 4000.0),
    ]
    for namn, temp_c, rh_pct, dist_m in mode1_fall:
        prof = Terrangprofil(
            x_m=np.array([0.0, dist_m]),
            z_m=np.array([10.0, 10.0]),
            flodesresistivitet_kNsm4=np.array([20000.0]),
            rahet_m=np.array([0.0]),
            kalla_hojd_m=0.5,
            mottagare_hojd_m=2.0,
        )
        vad = _homogent_vader(temp_c, rh_pct)
        h_rust, res_rust = berakna_p2p_batch_rust([prof], [vad], tradar=2)
        h_py, anv_res = _python_forenklad_overforing(prof, vad)
        assert res_rust == (1 if anv_res else 0), f"{namn}: reserv mismatch"
        max_diff = float(np.max(np.abs(h_rust[0, 0] - h_py)))
        assert max_diff < 1e-6, f"{namn}: Mode 1 paritetsfel {max_diff:.6e} dB"

    # 2. Mode 2 paritet (< 0.05 dB) och felgransgaranti vid 25C, 20% RH, d = 1995 m (A0 > 315.32 dB)
    scen = Bullerscen(
        terrang_rh2000_m=np.full((4, 410), 10.0, dtype=np.float64),
        markslag=np.full((4, 410), 1, dtype=np.uint8),
        e_min_m=0.0,
        n_max_m=20.0,
        cell_m=5.0,
        byggnader=(),
    )
    mottagare = [Mottagare(id=0, e_m=2000.0, n_m=10.0, hojd_over_mark_m=2.0)]
    kallor = [
        Kallsegment(
            id=i,
            e_m=1990.0 + 0.01 * i,
            n_m=10.0,
            hojd_over_mark_m=0.5,
            langd_m=1.0,
            vag_id="VN",
        )
        for i in range(16)
    ] + [
        Kallsegment(id=16, e_m=5.0, n_m=10.0, hojd_over_mark_m=0.5, langd_m=1.0, vag_id="VF")
    ]
    lw_db = np.full((17, ANTAL_BAND), -200.0, dtype=np.float64)
    lw_db[:16, 26] = 90.0
    # Kalibrerad fjarrkalla vid d = 1995 m sa att 10 kHz-bandet gallras nar A0 klampas
    lw_db[16, 26] = 278.0
    vader_25 = _homogent_vader(25.0, 20.0)
    a_vag = a_vagning_db()

    r0 = kor_scen_rust(
        scen,
        mottagare,
        kallor,
        lw_db,
        vader_25,
        a_vag,
        maxradie_m=2000.0,
        reflexordning=0,
        felgrans_db=0.0,
        tradar=2,
    )
    rp_t2 = kor_scen_rust(
        scen,
        mottagare,
        kallor,
        lw_db,
        vader_25,
        a_vag,
        maxradie_m=2000.0,
        reflexordning=0,
        felgrans_db=0.5,
        tradar=2,
    )
    rp_t1 = kor_scen_rust(
        scen,
        mottagare,
        kallor,
        lw_db,
        vader_25,
        a_vag,
        maxradie_m=2000.0,
        reflexordning=0,
        felgrans_db=0.5,
        tradar=1,
    )
    assert np.array_equal(rp_t2.niva_a_db, rp_t1.niva_a_db)
    assert rp_t2.antal_beraknade_par < r0.antal_beraknade_par, (
        f"25C/20%/1995m gallring uteblev ({rp_t2.antal_beraknade_par} vs {r0.antal_beraknade_par})"
    )
    diff = float(r0.niva_a_db[0] - rp_t2.niva_a_db[0])
    assert -1e-6 <= diff <= 0.5 + 1e-6, f"25C/20%/1995m Mode 2 felgrans brots: diff={diff:.6f}"
    assert diff <= float(rp_t2.felgrans_db[0]) + 1e-6, (
        f"25C/20%/1995m diff={diff:.6f} > res.felgrans_db={float(rp_t2.felgrans_db[0]):.6f}"
    )

    # Mode 2 paritet mot Python vid felgrans_db=0.0
    karna = Nord2000Karna()
    py_energi = 0.0
    for ki, k in enumerate(kallor):
        d = math.hypot(mottagare[0].e_m - k.e_m, mottagare[0].n_m - k.n_m)
        prof = Terrangprofil(
            x_m=np.array([0.0, d]),
            z_m=np.array([10.0, 10.0]),
            flodesresistivitet_kNsm4=np.array([20000.0]),
            rahet_m=np.array([0.0]),
            kalla_hojd_m=k.hojd_over_mark_m,
            mottagare_hojd_m=mottagare[0].hojd_over_mark_m,
        )
        h_py = np.asarray(karna.overforing_db(prof, vader_25), dtype=np.float64)
        band_a = lw_db[ki] + h_py + a_vag
        py_energi += float(np.sum(10.0 ** (0.1 * band_a)))
    py_niva = 10.0 * math.log10(py_energi)
    assert abs(float(r0.niva_a_db[0]) - py_niva) < 0.05, (
        f"25C/20%/1995m Mode 2 paritet: rust={r0.niva_a_db[0]:.4f}, py={py_niva:.4f}"
    )

