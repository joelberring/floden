"""Enhets- och fysiktester för `buller.lafmax` (SP Rapport 2006:12 § 2.6, ekv. 2.13–2.15)."""

from __future__ import annotations

import math

import numpy as np
import pytest

from buller.lafmax import (
    FAST_TIDSKONSTANT_S,
    _fast_filtrera_energi,
    berakna_lafmax_mottagare,
    energimedel_till_aritmetiskt_db,
    standardavvikelse_lafmax_db,
)
from buller.rust_brygga import rust_tillganglig
from buller.scen.bullerscen import Bullerscen
from buller.typer import BullerFel, Byggnad, Mottagare


def _fri_scen() -> Bullerscen:
    n = 16
    return Bullerscen(
        terrang_rh2000_m=np.full((n, n), 10.0, dtype=np.float64),
        markslag=np.full((n, n), 1, dtype=np.uint8),
        e_min_m=150_000.0,
        n_max_m=6_580_080.0,
        cell_m=5.0,
    )


def test_standardavvikelse_och_ekv_2_13_sp_2006_12() -> None:
    """Ekv. (2.13)–(2.15) i SP Rapport 2006:12 matchar analytiska värden."""
    assert standardavvikelse_lafmax_db(1, 20.0) == pytest.approx(5.5 * math.exp(-0.7 * 30.0 / 50.0))
    assert standardavvikelse_lafmax_db(1, 50.0) == pytest.approx(5.5 * math.exp(-0.7))
    assert standardavvikelse_lafmax_db(1, 70.0) == pytest.approx(5.5 * math.exp(-0.7 * 1.4))

    assert standardavvikelse_lafmax_db(3, 40.0) == pytest.approx(4.1)
    assert standardavvikelse_lafmax_db(3, 50.0) == pytest.approx(4.1)
    assert standardavvikelse_lafmax_db(3, 70.0) == pytest.approx(10.0 * math.exp(-0.9 * 1.4))

    assert energimedel_till_aritmetiskt_db(80.0, 4.1) == pytest.approx(
        80.0 - 0.05 * math.log(10.0) * (4.1**2)
    )

    with pytest.raises(BullerFel):
        standardavvikelse_lafmax_db(4, 50.0)
    with pytest.raises(BullerFel):
        standardavvikelse_lafmax_db(1, 0.0)


def test_fast_filtrera_energi_tidsvagning() -> None:
    """IEC 61672-1 FAST (0,125 s) bevarar konstant signal och dämpar kort spik."""
    t = np.linspace(0.0, 2.0, 11)
    konst = np.full_like(t, 100.0)
    assert _fast_filtrera_energi(t, konst, tau_s=FAST_TIDSKONSTANT_S) == pytest.approx(100.0)

    # Enstaka punkt returnerar direktvärdet utan NaN.
    assert _fast_filtrera_energi(np.array([0.0]), np.array([42.0])) == pytest.approx(42.0)


def test_lafmax_0_adt_0_tung_hastighet_och_riktningsinvarians() -> None:
    """0 ÅDT -> NaN; 0 % tungt -> enbart kat 1; högre hastighet/tungt ökar; riktning invariant."""
    scen = _fri_scen()
    mott = [
        Mottagare(id=0, e_m=150_027.5, n_m=6_580_040.0, hojd_over_mark_m=1.5),
        Mottagare(id=1, e_m=150_027.5, n_m=6_580_040.0, hojd_over_mark_m=4.5),
    ]

    # 1. 0 ÅDT -> alla NaN, 0 reservbanor.
    vag_0 = [
        {
            "id": "v0",
            "koordinater": [[150_010.0, 6_580_005.0], [150_010.0, 6_580_075.0]],
            "adt_fordon_dygn": 0.0,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 10.0,
        }
    ]
    res_0, res_ban_0 = berakna_lafmax_mottagare(scen, mott, vag_0)
    assert np.all(np.isnan(res_0))
    assert res_ban_0 == 0

    # 2. 0 % tung trafik (enbart lätta fordon, kat 1).
    vag_latt = [
        {
            "id": "v_latt",
            "koordinater": [[150_010.0, 6_580_005.0], [150_010.0, 6_580_075.0]],
            "adt_fordon_dygn": 4000.0,
            "hastighet_km_h": 40.0,
            "andel_tung_pct": 0.0,
        }
    ]
    res_latt, _ = berakna_lafmax_mottagare(scen, mott, vag_latt)
    assert np.all(np.isfinite(res_latt))

    # 3. Med tung trafik (> 0 %) ska L_AFmax vara högre än enbart lätta fordon.
    vag_tung = [
        {
            "id": "v_tung",
            "koordinater": [[150_010.0, 6_580_005.0], [150_010.0, 6_580_075.0]],
            "adt_fordon_dygn": 4000.0,
            "hastighet_km_h": 40.0,
            "andel_tung_pct": 15.0,
        }
    ]
    res_tung, _ = berakna_lafmax_mottagare(scen, mott, vag_tung)
    assert np.all(res_tung > res_latt + 2.0)

    # 4. Högre hastighet ger högre L_AFmax.
    vag_70 = [{**vag_tung[0], "hastighet_km_h": 70.0}]
    res_70, _ = berakna_lafmax_mottagare(scen, mott, vag_70)
    assert np.all(res_70 > res_tung)

    # 5. Omvänd polylinjeriktning ger identiskt resultat (båda färdriktningar ±u prövas).
    vag_rev = [
        {**vag_tung[0], "koordinater": [[150_010.0, 6_580_075.0], [150_010.0, 6_580_005.0]]}
    ]
    res_rev, _ = berakna_lafmax_mottagare(scen, mott, vag_rev)
    np.testing.assert_allclose(res_rev, res_tung, atol=1.0e-10)

    # 6. Utanför maxradie_m -> NaN.
    res_utanfor, _ = berakna_lafmax_mottagare(scen, mott, vag_tung, maxradie_m=5.0)
    assert np.all(np.isnan(res_utanfor))


def test_lafmax_skarmning_och_rust_python_paritet(monkeypatch: pytest.MonkeyPatch) -> None:
    """Byggnadsskärm sänker L_AFmax tydligt och Rust Mode 1 matchar Python (< 0,05 dB)."""
    n = 16
    bygg = Byggnad(
        id="skarm_hus",
        e_m=np.array([150_020.0, 150_030.0, 150_030.0, 150_020.0]),
        n_m=np.array([6_580_020.0, 6_580_020.0, 6_580_060.0, 6_580_060.0]),
        tak_rh2000_m=19.0,
    )
    scen = Bullerscen(
        terrang_rh2000_m=np.full((n, n), 10.0, dtype=np.float64),
        markslag=np.full((n, n), 4, dtype=np.uint8),
        e_min_m=150_000.0,
        n_max_m=6_580_080.0,
        cell_m=5.0,
        byggnader=(bygg,),
    )
    mott = [
        Mottagare(id=0, e_m=150_019.5, n_m=6_580_040.0, hojd_over_mark_m=1.5),  # exponerad
        Mottagare(id=1, e_m=150_030.5, n_m=6_580_040.0, hojd_over_mark_m=1.5),  # skärmad
    ]
    vag = [
        {
            "id": "v1",
            "koordinater": [[150_008.0, 6_580_005.0], [150_008.0, 6_580_075.0]],
            "adt_fordon_dygn": 8000.0,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 10.0,
        }
    ]
    monkeypatch.setenv("FLODEN_BULLER_RUST", "0")
    res_py, _ = berakna_lafmax_mottagare(scen, mott, vag)
    assert res_py[0] > res_py[1] + 10.0

    if rust_tillganglig():
        monkeypatch.setenv("FLODEN_BULLER_RUST", "1")
        res_rust, _ = berakna_lafmax_mottagare(scen, mott, vag)
        np.testing.assert_allclose(res_rust, res_py, atol=0.05)


def test_lafmax_max_lankar_tappar_aldrig_oskarmad_motorvag(monkeypatch: pytest.MonkeyPatch) -> None:
    """3 närmare skärmade lokalgator får inte tränga undan en oskärmad dominerande motorväg."""
    monkeypatch.setenv("FLODEN_BULLER_RUST", "0")
    n = 40
    road_e = 150_020.0
    rec_n = 6_580_100.0
    bygg = Byggnad(
        id="hus_b",
        e_m=np.array([road_e + 10.0, road_e + 22.0, road_e + 22.0, road_e + 10.0]),
        n_m=np.array([rec_n - 20.0, rec_n - 20.0, rec_n + 20.0, rec_n + 20.0]),
        tak_rh2000_m=22.0,
    )
    scen = Bullerscen(
        terrang_rh2000_m=np.full((n, n), 10.0, dtype=np.float64),
        markslag=np.full((n, n), 4, dtype=np.uint8),
        e_min_m=150_000.0,
        n_max_m=6_580_200.0,
        cell_m=5.0,
        byggnader=(bygg,),
    )
    vagar = [
        {
            "id": "lokal_1",
            "koordinater": [[road_e + 9.0, 6_580_010.0], [road_e + 9.0, 6_580_190.0]],
            "adt_fordon_dygn": 2000.0,
            "hastighet_km_h": 60.0,
            "andel_tung_pct": 10.0,
        },
        {
            "id": "lokal_2",
            "koordinater": [[road_e + 8.5, 6_580_010.0], [road_e + 8.5, 6_580_190.0]],
            "adt_fordon_dygn": 2000.0,
            "hastighet_km_h": 60.0,
            "andel_tung_pct": 10.0,
        },
        {
            "id": "lokal_3",
            "koordinater": [[road_e + 8.0, 6_580_010.0], [road_e + 8.0, 6_580_190.0]],
            "adt_fordon_dygn": 2000.0,
            "hastighet_km_h": 60.0,
            "andel_tung_pct": 10.0,
        },
        {
            "id": "motorvag",
            "koordinater": [[road_e + 80.0, 6_580_010.0], [road_e + 80.0, 6_580_190.0]],
            "adt_fordon_dygn": 40000.0,
            "hastighet_km_h": 110.0,
            "andel_tung_pct": 20.0,
        },
    ]
    mott = [
        Mottagare(id=0, e_m=road_e + 22.5, n_m=rec_n, hojd_over_mark_m=1.5),  # 0,5 m utanför
        Mottagare(id=1, e_m=road_e + 22.05, n_m=rec_n, hojd_over_mark_m=1.5),  # 0,05 m utanför
    ]
    res_top3, _ = berakna_lafmax_mottagare(scen, mott, vagar, max_lankar_per_mottagare=3)
    res_alla, _ = berakna_lafmax_mottagare(scen, mott, vagar, max_lankar_per_mottagare=None)
    np.testing.assert_allclose(res_top3, res_alla, atol=0.05)


def test_lafmax_nara_avstand_hog_hastighet_mot_kontinuerlig_fast(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Vid d=2,0 m och 110 km/h stämmer L_AFmax (< 0,3 dB) mot kontinuerlig FAST-integration."""
    from scipy.signal import lfilter

    from buller.akustik import BaslinjeKarna
    from buller.akustik.band import a_vagning_db
    from buller.emission.direktivitet import Kallriktning
    from buller.emission.modell import Trafikflode, Vagemission
    from buller.typer import Terrangprofil, Vader

    monkeypatch.setenv("FLODEN_BULLER_RUST", "0")
    scen = Bullerscen(
        terrang_rh2000_m=np.full((40, 40), 10.0, dtype=np.float64),
        markslag=np.full((40, 40), 4, dtype=np.uint8),
        e_min_m=150_000.0,
        n_max_m=6_580_200.0,
        cell_m=5.0,
    )
    em = Vagemission()
    a_vagn = a_vagning_db()
    bas = BaslinjeKarna()
    vader = Vader()
    delhojder = tuple(float(h) for h in em.delkallhojder_m)
    cat_sub = {
        1: tuple(i for i, h in enumerate(delhojder) if h <= 0.35),
        3: tuple(i for i, h in enumerate(delhojder) if abs(h - 0.30) > 0.05),
    }

    d_m = 2.0
    v_km_h = 110.0
    v_ms = v_km_h / 3.6
    mott = [Mottagare(id=0, e_m=150_100.0 + d_m, n_m=6_580_100.0, hojd_over_mark_m=1.5)]
    for pct, cat in ((0.0, 1), (100.0, 3)):
        vag = [
            {
                "id": f"e4_{cat}",
                "koordinater": [[150_100.0, 6_580_002.0], [150_100.0, 6_580_198.0]],
                "adt_fordon_dygn": 10000.0,
                "hastighet_km_h": v_km_h,
                "andel_tung_pct": pct,
            }
        ]
        res, _ = berakna_lafmax_mottagare(scen, mott, vag, karna="baslinje")

        s_max = d_m * math.tan(math.radians(85.0))
        dt = 0.002
        t = np.arange(-s_max / v_ms, s_max / v_ms + 0.5 * dt, dt)
        e = np.zeros_like(t)
        flode = Trafikflode(cat, 1.0, v_km_h)
        for k, tk in enumerate(t):
            s = float(tk) * v_ms
            r_hor = math.hypot(d_m, s)
            fi = math.acos(max(-1.0, min(1.0, -s / r_hor)))
            psi = tuple(math.atan2(1.5 - kh, r_hor) for kh in delhojder)
            lw = em.ljudeffekt_per_fordon_db(
                cat, v_km_h, flode=flode, riktning=Kallriktning(fi, psi)
            )
            e_tot = 0.0
            for si in cat_sub[cat]:
                prof = Terrangprofil(
                    x_m=np.array([0.0, r_hor]),
                    z_m=np.array([10.0, 10.0]),
                    flodesresistivitet_kNsm4=np.array([200.0]),
                    rahet_m=np.array([0.0]),
                    kalla_hojd_m=delhojder[si],
                    mottagare_hojd_m=1.5,
                )
                h_db = bas.overforing_db(prof, vader)
                e_band = 10.0 ** ((lw[si] + h_db + a_vagn) / 10.0)
                e_tot += float(np.sum(np.where(np.isfinite(e_band), e_band, 0.0)))
            e[k] = e_tot
        alpha = math.exp(-dt / FAST_TIDSKONSTANT_S)
        y, _ = lfilter([1.0 - alpha], [1.0, -alpha], e, zi=[0.0])
        l_em_ref = 10.0 * math.log10(float(np.max(y)))
        ref = energimedel_till_aritmetiskt_db(
            l_em_ref, standardavvikelse_lafmax_db(cat, v_km_h)
        )
        assert abs(float(res[0]) - ref) < 0.3


def test_lafmax_flerstralig_los_tappar_aldrig_delvis_skarmad_huvudled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Smal skärm vid (ke0, kn0) får inte dölja en oskärmad huvudled vid ±45°..±70°."""
    monkeypatch.setenv("FLODEN_BULLER_RUST", "0")
    e0, n0 = 150_000.0, 6_580_000.0
    b_rec = Byggnad(
        id="b_rec",
        e_m=np.array([e0 + 190.0, e0 + 200.0, e0 + 200.0, e0 + 190.0]),
        n_m=np.array([n0 + 160.0, n0 + 160.0, n0 + 240.0, n0 + 240.0]),
        tak_rh2000_m=25.0,
    )
    b_smal = Byggnad(
        id="narrow",
        e_m=np.array([e0 + 215.0, e0 + 227.0, e0 + 227.0, e0 + 215.0]),
        n_m=np.array([n0 + 194.0, n0 + 194.0, n0 + 206.0, n0 + 206.0]),
        tak_rh2000_m=25.0,
    )
    scen = Bullerscen(
        terrang_rh2000_m=np.full((80, 80), 10.0, dtype=np.float64),
        markslag=np.full((80, 80), 4, dtype=np.uint8),
        e_min_m=e0,
        n_max_m=n0 + 400.0,
        cell_m=5.0,
        byggnader=(b_rec, b_smal),
    )
    vagar = [
        {
            "id": f"lokal_{i}",
            "koordinater": [[e0 + 185.0 - i, n0 + 50.0], [e0 + 185.0 - i, n0 + 350.0]],
            "adt_fordon_dygn": 3000.0,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 10.0,
        }
        for i in range(3)
    ] + [
        {
            "id": "arterial_70",
            "koordinater": [
                [e0 + 245.5, n0 + 50.0],
                [e0 + 245.5, n0 + 200.0],
                [e0 + 245.5, n0 + 350.0],
            ],
            "adt_fordon_dygn": 20000.0,
            "hastighet_km_h": 70.0,
            "andel_tung_pct": 15.0,
        }
    ]
    mott = [
        Mottagare(id=0, e_m=e0 + 200.5, n_m=n0 + 200.0, hojd_over_mark_m=1.5),
        Mottagare(id=1, e_m=e0 + 200.05, n_m=n0 + 200.0, hojd_over_mark_m=4.5),
    ]
    for karna in ("nord2000", "baslinje"):
        res_top3, _ = berakna_lafmax_mottagare(
            scen, mott, vagar, karna=karna, max_lankar_per_mottagare=3
        )
        res_alla, _ = berakna_lafmax_mottagare(
            scen, mott, vagar, karna=karna, max_lankar_per_mottagare=None
        )
        np.testing.assert_allclose(res_top3, res_alla, atol=0.05)


def test_lafmax_ovre_fast_laddning_korta_stumpar(monkeypatch: pytest.MonkeyPatch) -> None:
    """3 korta (0,3 m) vägstumpar i 110 km/h får inte tränga undan en 200 m väg."""
    monkeypatch.setenv("FLODEN_BULLER_RUST", "0")
    e0, n0 = 150_000.0, 6_580_000.0
    scen = Bullerscen(
        terrang_rh2000_m=np.full((60, 60), 10.0, dtype=np.float64),
        markslag=np.full((60, 60), 4, dtype=np.uint8),
        e_min_m=e0,
        n_max_m=n0 + 300.0,
        cell_m=5.0,
    )
    mott = [Mottagare(id=0, e_m=e0 + 150.0, n_m=n0 + 150.0, hojd_over_mark_m=1.5)]
    vagar = [
        {
            "id": f"stump_{i}",
            "koordinater": [
                [e0 + 142.0, n0 + 149.85 + 0.05 * i],
                [e0 + 142.0, n0 + 150.15 + 0.05 * i],
            ],
            "adt_fordon_dygn": 5000.0,
            "hastighet_km_h": 110.0,
            "andel_tung_pct": 20.0,
        }
        for i in range(3)
    ] + [
        {
            "id": "lang_vag",
            "koordinater": [[e0 + 160.0, n0 + 50.0], [e0 + 160.0, n0 + 250.0]],
            "adt_fordon_dygn": 5000.0,
            "hastighet_km_h": 110.0,
            "andel_tung_pct": 20.0,
        }
    ]
    res_top3, _ = berakna_lafmax_mottagare(
        scen, mott, vagar, karna="baslinje", max_lankar_per_mottagare=3
    )
    res_alla, _ = berakna_lafmax_mottagare(
        scen, mott, vagar, karna="baslinje", max_lankar_per_mottagare=None
    )
    np.testing.assert_allclose(res_top3, res_alla, atol=0.05)


def test_lafmax_ovre_s_korrektion_hastighet(monkeypatch: pytest.MonkeyPatch) -> None:
    """s-korrektion i ovre förhindrar att 50 km/h kat 3 (s=4,1) slår ut 110 km/h kat 3 (s=1,38)."""
    monkeypatch.setenv("FLODEN_BULLER_RUST", "0")
    e0, n0 = 150_000.0, 6_580_000.0
    scen = Bullerscen(
        terrang_rh2000_m=np.full((60, 60), 10.0, dtype=np.float64),
        markslag=np.full((60, 60), 4, dtype=np.uint8),
        e_min_m=e0,
        n_max_m=n0 + 300.0,
        cell_m=5.0,
    )
    mott = [Mottagare(id=0, e_m=e0 + 150.0, n_m=n0 + 150.0, hojd_over_mark_m=1.5)]
    vagar = [
        {
            "id": f"tung_50_{i}",
            "koordinater": [[e0 + 150.0 - 9.49, n0 + 50.0], [e0 + 150.0 - 9.49, n0 + 250.0]],
            "adt_fordon_dygn": 5000.0,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 100.0,
        }
        for i in range(3)
    ] + [
        {
            "id": "tung_110",
            "koordinater": [[e0 + 180.0, n0 + 50.0], [e0 + 180.0, n0 + 250.0]],
            "adt_fordon_dygn": 5000.0,
            "hastighet_km_h": 110.0,
            "andel_tung_pct": 100.0,
        }
    ]
    res_top3, _ = berakna_lafmax_mottagare(
        scen, mott, vagar, karna="baslinje", max_lankar_per_mottagare=3
    )
    res_alla, _ = berakna_lafmax_mottagare(
        scen, mott, vagar, karna="baslinje", max_lankar_per_mottagare=None
    )
    np.testing.assert_allclose(res_top3, res_alla, atol=0.05)

    res_em_top3, _ = berakna_lafmax_mottagare(
        scen,
        mott,
        vagar,
        karna="baslinje",
        max_lankar_per_mottagare=3,
        aritmetiskt_medelvarde=False,
    )
    res_em_alla, _ = berakna_lafmax_mottagare(
        scen,
        mott,
        vagar,
        karna="baslinje",
        max_lankar_per_mottagare=None,
        aritmetiskt_medelvarde=False,
    )
    np.testing.assert_allclose(res_em_top3, res_em_alla, atol=0.05)


def test_lafmax_ovre_3d_avstand_vaning_4_vs_narliggande_lokalgata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Challenge A: 3D-avstånd i ovre hindrar 30 km/h lokalgata att slå ut 70 km/h led (vån 4)."""
    monkeypatch.setenv("FLODEN_BULLER_RUST", "0")
    e0, n0 = 150_000.0, 6_580_000.0
    b_rec = Byggnad(
        id="b_rec",
        e_m=np.array([e0 + 190.0, e0 + 200.0, e0 + 200.0, e0 + 190.0]),
        n_m=np.array([n0 + 160.0, n0 + 160.0, n0 + 240.0, n0 + 240.0]),
        tak_rh2000_m=25.0,
    )
    scen = Bullerscen(
        terrang_rh2000_m=np.full((80, 80), 10.0, dtype=np.float64),
        markslag=np.full((80, 80), 4, dtype=np.uint8),
        e_min_m=e0,
        n_max_m=n0 + 400.0,
        cell_m=5.0,
        byggnader=(b_rec,),
    )
    mott = [
        Mottagare(id=0, e_m=e0 + 200.5, n_m=n0 + 200.0, hojd_over_mark_m=11.0),
    ]
    for d_loc in (0.1, 1.0, 2.0):
        vagar = [
            {
                "id": f"lokal_{i}",
                "koordinater": [
                    [e0 + 200.5 + d_loc + 0.05 * i, n0 + 50.0],
                    [e0 + 200.5 + d_loc + 0.05 * i, n0 + 350.0],
                ],
                "adt_fordon_dygn": 400.0,
                "hastighet_km_h": 30.0,
                "andel_tung_pct": 0.0,
            }
            for i in range(3)
        ] + [
            {
                "id": "arterial_70",
                "koordinater": [[e0 + 220.5, n0 + 50.0], [e0 + 220.5, n0 + 350.0]],
                "adt_fordon_dygn": 15000.0,
                "hastighet_km_h": 70.0,
                "andel_tung_pct": 20.0,
            }
        ]
        res_top3, _ = berakna_lafmax_mottagare(
            scen, mott, vagar, karna="nord2000", max_lankar_per_mottagare=3
        )
        res_alla, _ = berakna_lafmax_mottagare(
            scen, mott, vagar, karna="nord2000", max_lankar_per_mottagare=None
        )
        assert float(res_top3[0]) > 70.0
        np.testing.assert_allclose(res_top3, res_alla, atol=0.05)


def test_lafmax_sju_vinklar_los_fangar_luckor_och_andpunkter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Challenge B: 7-vinkel-LOS fångar både (±20°..±45°)-luckor och ändpunktsklämda länkar."""
    monkeypatch.setenv("FLODEN_BULLER_RUST", "0")
    e0, n0 = 150_000.0, 6_580_000.0
    b_rec = Byggnad(
        id="b_rec",
        e_m=np.array([e0 + 190.0, e0 + 200.0, e0 + 200.0, e0 + 190.0]),
        n_m=np.array([n0 + 160.0, n0 + 160.0, n0 + 240.0, n0 + 240.0]),
        tak_rh2000_m=25.0,
    )
    blk_0 = Byggnad(
        id="blk_0",
        e_m=np.array([e0 + 215.0, e0 + 225.0, e0 + 225.0, e0 + 215.0]),
        n_m=np.array([n0 + 195.0, n0 + 195.0, n0 + 205.0, n0 + 205.0]),
        tak_rh2000_m=25.0,
    )
    blk_p = Byggnad(
        id="blk_p",
        e_m=np.array([e0 + 215.0, e0 + 225.0, e0 + 225.0, e0 + 215.0]),
        n_m=np.array([n0 + 240.0, n0 + 240.0, n0 + 310.0, n0 + 310.0]),
        tak_rh2000_m=25.0,
    )
    blk_m = Byggnad(
        id="blk_m",
        e_m=np.array([e0 + 215.0, e0 + 225.0, e0 + 225.0, e0 + 215.0]),
        n_m=np.array([n0 + 90.0, n0 + 90.0, n0 + 160.0, n0 + 160.0]),
        tak_rh2000_m=25.0,
    )
    lokala = [
        {
            "id": f"lokal_{i}",
            "koordinater": [[e0 + 185.0 - i, n0 + 50.0], [e0 + 185.0 - i, n0 + 350.0]],
            "adt_fordon_dygn": 3000.0,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 10.0,
        }
        for i in range(3)
    ]
    mott = [Mottagare(id=0, e_m=e0 + 200.5, n_m=n0 + 200.0, hojd_over_mark_m=2.0)]

    # 1. Ändpunktsklämd huvudled (s0 = 0,0) med 0° och +65° blockerade, +20°..+45° öppna.
    scen_end = Bullerscen(
        terrang_rh2000_m=np.full((80, 80), 10.0, dtype=np.float64),
        markslag=np.full((80, 80), 4, dtype=np.uint8),
        e_min_m=e0,
        n_max_m=n0 + 400.0,
        cell_m=5.0,
        byggnader=(b_rec, blk_0, blk_p),
    )
    vag_end = lokala + [
        {
            "id": "arterial_end",
            "koordinater": [[e0 + 245.5, n0 + 200.0], [e0 + 245.5, n0 + 350.0]],
            "adt_fordon_dygn": 20000.0,
            "hastighet_km_h": 70.0,
            "andel_tung_pct": 15.0,
        }
    ]
    res_end_top3, _ = berakna_lafmax_mottagare(
        scen_end, mott, vag_end, karna="nord2000", max_lankar_per_mottagare=3
    )
    res_end_alla, _ = berakna_lafmax_mottagare(
        scen_end, mott, vag_end, karna="nord2000", max_lankar_per_mottagare=None
    )
    np.testing.assert_allclose(res_end_top3, res_end_alla, atol=0.05)

    # 2. Tre byggnader blockerar -65°, 0°, +65° och lämnar -20°..-45° öppet.
    scen_gap = Bullerscen(
        terrang_rh2000_m=np.full((80, 80), 10.0, dtype=np.float64),
        markslag=np.full((80, 80), 4, dtype=np.uint8),
        e_min_m=e0,
        n_max_m=n0 + 400.0,
        cell_m=5.0,
        byggnader=(b_rec, blk_0, blk_p, blk_m),
    )
    vag_gap = lokala + [
        {
            "id": "arterial_gap",
            "koordinater": [[e0 + 245.5, n0 + 50.0], [e0 + 245.5, n0 + 350.0]],
            "adt_fordon_dygn": 20000.0,
            "hastighet_km_h": 70.0,
            "andel_tung_pct": 15.0,
        }
    ]
    res_gap_top3, _ = berakna_lafmax_mottagare(
        scen_gap, mott, vag_gap, karna="nord2000", max_lankar_per_mottagare=3
    )
    res_gap_alla, _ = berakna_lafmax_mottagare(
        scen_gap, mott, vag_gap, karna="nord2000", max_lankar_per_mottagare=None
    )
    np.testing.assert_allclose(res_gap_top3, res_gap_alla, atol=0.05)


def test_lafmax_byggnadsfilter_fore_lanktrunkering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Challenge C: Länkar vars alla punkter ligger i byggnad filtreras bort före [:max_lankar]."""
    monkeypatch.setenv("FLODEN_BULLER_RUST", "0")
    e0, n0 = 150_000.0, 6_580_000.0
    b_rec = Byggnad(
        id="b_rec",
        e_m=np.array([e0 + 190.0, e0 + 200.0, e0 + 200.0, e0 + 190.0]),
        n_m=np.array([n0 + 160.0, n0 + 160.0, n0 + 240.0, n0 + 240.0]),
        tak_rh2000_m=25.0,
    )
    skjul = Byggnad(
        id="skjul_2m",
        e_m=np.array([e0 + 203.0, e0 + 208.0, e0 + 208.0, e0 + 203.0]),
        n_m=np.array([n0 + 180.0, n0 + 180.0, n0 + 220.0, n0 + 220.0]),
        tak_rh2000_m=12.0,  # 2 m över mark (10,0 m), lägre än vån 4 (11,0 m)
    )
    scen = Bullerscen(
        terrang_rh2000_m=np.full((80, 80), 10.0, dtype=np.float64),
        markslag=np.full((80, 80), 4, dtype=np.uint8),
        e_min_m=e0,
        n_max_m=n0 + 400.0,
        cell_m=5.0,
        byggnader=(b_rec, skjul),
    )
    vagar = [
        {
            "id": f"i_skjul_{i}",
            "koordinater": [
                [e0 + 205.0 + 0.5 * i, n0 + 182.0],
                [e0 + 205.0 + 0.5 * i, n0 + 218.0],
            ],
            "adt_fordon_dygn": 5000.0,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 10.0,
        }
        for i in range(3)
    ] + [
        {
            "id": "oppen_led",
            "koordinater": [[e0 + 230.0, n0 + 50.0], [e0 + 230.0, n0 + 350.0]],
            "adt_fordon_dygn": 15000.0,
            "hastighet_km_h": 70.0,
            "andel_tung_pct": 15.0,
        }
    ]
    mott = [Mottagare(id=0, e_m=e0 + 200.5, n_m=n0 + 200.0, hojd_over_mark_m=11.0)]
    res_top3, _ = berakna_lafmax_mottagare(
        scen, mott, vagar, karna="nord2000", max_lankar_per_mottagare=3
    )
    res_alla, _ = berakna_lafmax_mottagare(
        scen, mott, vagar, karna="nord2000", max_lankar_per_mottagare=None
    )
    assert np.isfinite(res_top3[0])
    np.testing.assert_allclose(res_top3, res_alla, atol=0.05)


def test_lafmax_fresnel_tecken_over_skjul_oskarmad(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect 1: Oskärmad stråle 0,13 m ovanför skjul (tak_b < z_los) får ej märkas skärmad."""
    monkeypatch.setenv("FLODEN_BULLER_RUST", "0")
    e0, n0 = 150_000.0, 6_580_000.0
    b_rec = Byggnad(
        id="b_rec",
        e_m=np.array([e0 + 199.0, e0 + 200.0, e0 + 200.0, e0 + 199.0]),
        n_m=np.array([n0 + 160.0, n0 + 160.0, n0 + 240.0, n0 + 240.0]),
        tak_rh2000_m=40.0,
    )
    # Vid d_art=25 m, mh=11 m (z_r=21 m), kalla_h=0,75 m (z_s=10,75 m) och t_v=0,54 är
    # z_los = 16,285 m; tak_b = z_los - 0,13 = 16,155 m passerar 0,13 m under siktlinjen.
    skjul = Byggnad(
        id="skjul_over",
        e_m=np.array([e0 + 211.0, e0 + 213.0, e0 + 213.0, e0 + 211.0]),
        n_m=np.array([n0 + 160.0, n0 + 160.0, n0 + 240.0, n0 + 240.0]),
        tak_rh2000_m=16.155,
    )
    scen = Bullerscen(
        terrang_rh2000_m=np.full((80, 80), 10.0, dtype=np.float64),
        markslag=np.full((80, 80), 4, dtype=np.uint8),
        e_min_m=e0,
        n_max_m=n0 + 400.0,
        cell_m=5.0,
        byggnader=(b_rec, skjul),
    )
    vagar = [
        {
            "id": f"lokal_{i}",
            "koordinater": [
                [e0 + 198.0 - 0.1 * i, n0 + 50.0],
                [e0 + 198.0 - 0.1 * i, n0 + 350.0],
            ],
            "adt_fordon_dygn": 3000.0,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 15.0,
        }
        for i in range(3)
    ] + [
        {
            "id": "arterial_over",
            "koordinater": [[e0 + 225.5, n0 + 50.0], [e0 + 225.5, n0 + 350.0]],
            "adt_fordon_dygn": 20000.0,
            "hastighet_km_h": 70.0,
            "andel_tung_pct": 0.0,
        }
    ]
    mott = [Mottagare(id=0, e_m=e0 + 200.5, n_m=n0 + 200.0, hojd_over_mark_m=11.0)]
    res_top3, _ = berakna_lafmax_mottagare(
        scen, mott, vagar, karna="nord2000", max_lankar_per_mottagare=3
    )
    res_alla, _ = berakna_lafmax_mottagare(
        scen, mott, vagar, karna="nord2000", max_lankar_per_mottagare=None
    )
    np.testing.assert_allclose(res_top3, res_alla, atol=0.05)


def test_lafmax_tyst_sida_skarmade_rankas_med_skarmhojd(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect 2: Alla länkar skärmade -> låg skärm/plank (1,3–2,0 m) slår 30 m kvarter."""
    monkeypatch.setenv("FLODEN_BULLER_RUST", "0")
    e0, n0 = 150_000.0, 6_580_000.0
    b_rec = Byggnad(
        id="b_rec_30m",
        e_m=np.array([e0 + 199.0, e0 + 200.0, e0 + 200.0, e0 + 199.0]),
        n_m=np.array([n0 + 160.0, n0 + 160.0, n0 + 240.0, n0 + 240.0]),
        tak_rh2000_m=40.0,
    )
    for tak_rh, mh in ((11.30, 0.5), (12.00, 1.5), (14.00, 1.5)):
        plank = Byggnad(
            id="lag_skarm",
            e_m=np.array([e0 + 215.0, e0 + 216.0, e0 + 216.0, e0 + 215.0]),
            n_m=np.array([n0 + 160.0, n0 + 160.0, n0 + 240.0, n0 + 240.0]),
            tak_rh2000_m=tak_rh,
        )
        scen = Bullerscen(
            terrang_rh2000_m=np.full((80, 80), 10.0, dtype=np.float64),
            markslag=np.full((80, 80), 4, dtype=np.uint8),
            e_min_m=e0,
            n_max_m=n0 + 400.0,
            cell_m=5.0,
            byggnader=(b_rec, plank),
        )
        vagar = [
            {
                "id": f"lokal_{i}",
                "koordinater": [
                    [e0 + 198.0 - 0.1 * i, n0 + 50.0],
                    [e0 + 198.0 - 0.1 * i, n0 + 350.0],
                ],
                "adt_fordon_dygn": 3000.0,
                "hastighet_km_h": 50.0,
                "andel_tung_pct": 20.0,
            }
            for i in range(3)
        ] + [
            {
                "id": "motorvag_skarmad",
                "koordinater": [[e0 + 218.5, n0 + 50.0], [e0 + 218.5, n0 + 350.0]],
                "adt_fordon_dygn": 20000.0,
                "hastighet_km_h": 110.0,
                "andel_tung_pct": 0.0,
            }
        ]
        mott = [Mottagare(id=0, e_m=e0 + 200.5, n_m=n0 + 200.0, hojd_over_mark_m=mh)]
        res_top3, _ = berakna_lafmax_mottagare(
            scen, mott, vagar, karna="nord2000", max_lankar_per_mottagare=3
        )
        res_alla, _ = berakna_lafmax_mottagare(
            scen, mott, vagar, karna="nord2000", max_lankar_per_mottagare=None
        )
        np.testing.assert_allclose(res_top3, res_alla, atol=0.05)


def test_lafmax_vektoriserad_fast_och_emission_exakt() -> None:
    """Vektoriserad FAST-batch och snabb direktivitet stämmer mot skalär referens (< 1e-12)."""
    from buller.emission.modell import Vagemission
    from buller.lafmax import _fast_filtrera_energi_batch, _VagemissionSnabb

    rng = np.random.default_rng(7)
    n_pass = 24
    max_k = 7
    t_knots = np.empty((n_pass, max_k), dtype=np.float64)
    e_knots = np.empty((n_pass, max_k), dtype=np.float64)
    n_knots = np.empty(n_pass, dtype=np.int64)
    ref = np.empty(n_pass, dtype=np.float64)
    for i in range(n_pass):
        nk = int(rng.integers(1, max_k + 1))
        n_knots[i] = nk
        tk = np.cumsum(rng.uniform(0.1, 2.5, size=nk))
        ek = rng.uniform(0.0, 1e6, size=nk)
        ref[i] = _fast_filtrera_energi(tk, ek)
        t_knots[i, :nk] = tk
        t_knots[i, nk:] = tk[-1]
        e_knots[i, :nk] = ek
        e_knots[i, nk:] = ek[-1]

    ut = _fast_filtrera_energi_batch(t_knots, e_knots, n_knots)
    np.testing.assert_allclose(ut, ref, rtol=1e-12, atol=1e-12)

    for h_verkan in ("delkalla", "bullertyp"):
        em = Vagemission(horisontell_verkan=h_verkan)
        delh = tuple(float(h) for h in em.delkallhojder_m)
        snabb = _VagemissionSnabb(em, None, delh)
        h_lin = rng.uniform(0.0, 1.0, size=(5, 27))
        p3 = np.array([0, 1, 2, 3, 4], dtype=np.int64)
        fi = np.array([0.2, 0.9, 1.57, 2.2, 3.0], dtype=np.float64)
        psi = np.array([-0.2, 0.0, 0.15, 0.4, 0.8], dtype=np.float64)
        for cat, s_idx in ((1, 0), (1, 1), (3, 0), (3, 2)):
            ut_vec = np.zeros(5, dtype=np.float64)
            snabb.ackumulera_energi(cat, 70.0, s_idx, fi, psi, h_lin, p3, ut_vec)
            for k in range(5):
                from buller.emission.direktivitet import Kallriktning

                lw_mat = em.ljudeffekt_per_fordon_db(
                    cat, 70.0, riktning=Kallriktning(float(fi[k]), float(psi[k]))
                )
                lw_lin = np.where(np.isfinite(lw_mat), 10.0 ** (lw_mat / 10.0), 0.0)
                ut_ref = float(np.dot(lw_lin[s_idx], h_lin[p3[k]]))
                assert ut_vec[k] == pytest.approx(ut_ref, rel=1e-12, abs=1e-12)


def test_fast_filtrera_energi_batch_duplicerade_tidpunkter_exakt() -> None:
    """Batchad FAST-tidsvägning matchar ``np.interp`` exakt även vid duplicerade ``t_k``."""
    from buller.lafmax import _fast_filtrera_energi_batch

    tk_ex = np.array([[0.0, 0.0, 0.3, 0.3, 0.3, 1.1, 1.1]])
    ek_ex = np.array([[1.53e8, 2.63e7, 1.10e3, 1.09e3, 3.20e2, 2.13e6, 9.59e8]])
    nk_ex = np.array([7], dtype=np.int64)
    ut_ex = _fast_filtrera_energi_batch(tk_ex, ek_ex, nk_ex)
    ref_ex = _fast_filtrera_energi(tk_ex[0], ek_ex[0])
    assert abs(10.0 * math.log10(float(ut_ex[0]) / ref_ex)) < 1.0e-12

    rng = np.random.default_rng(2026)
    n_pass = 256
    max_k = 7
    t_knots = np.empty((n_pass, max_k), dtype=np.float64)
    e_knots = np.empty((n_pass, max_k), dtype=np.float64)
    n_knots = np.empty(n_pass, dtype=np.int64)
    ref = np.empty(n_pass, dtype=np.float64)
    for i in range(n_pass):
        nk = int(rng.integers(1, max_k + 1))
        n_knots[i] = nk
        dts = np.where(rng.random(nk) < 0.45, 0.0, rng.uniform(0.01, 2.0, size=nk))
        dts[0] = rng.uniform(0.0, 1.0)
        tk = np.cumsum(dts)
        ek = 10.0 ** rng.uniform(0.0, 9.0, size=nk)
        ref[i] = _fast_filtrera_energi(tk, ek)
        t_knots[i, :nk] = tk
        t_knots[i, nk:] = tk[-1]
        e_knots[i, :nk] = ek
        e_knots[i, nk:] = ek[-1]

    ut = _fast_filtrera_energi_batch(t_knots, e_knots, n_knots)
    db_err = np.abs(10.0 * np.log10(np.maximum(ut, 1.0e-300) / np.maximum(ref, 1.0e-300)))
    assert float(np.max(db_err)) < 1.0e-12


def test_lafmax_terrang_kulle_overpass_per_strale_dz(monkeypatch: pytest.MonkeyPatch) -> None:
    """Lokal kulle/viadukt (z=55 m) vid s0 får ej pruna bort dominerande rampväg."""
    monkeypatch.setenv("FLODEN_BULLER_RUST", "0")
    e0, n0 = 150_000.0, 6_580_000.0
    mott = [Mottagare(id=0, e_m=e0 + 200.0, n_m=n0 + 200.0, hojd_over_mark_m=2.0)]
    for z_mound, d_anch in ((38.0, 10.0), (55.0, 42.0)):
        ter = np.full((200, 200), 10.0, dtype=np.float64)
        ter[99:101, 100:103] = z_mound
        scen = Bullerscen(
            terrang_rh2000_m=ter,
            markslag=np.full((200, 200), 4, dtype=np.uint8),
            e_min_m=e0,
            n_max_m=n0 + 400.0,
            cell_m=2.0,
        )
        vagar = [
            {
                "id": f"anchor_{i}",
                "koordinater": [
                    [e0 + 200.0 - d_anch - 0.1 * i, n0 + 20.0],
                    [e0 + 200.0 - d_anch - 0.1 * i, n0 + 380.0],
                ],
                "adt_fordon_dygn": 10_000.0,
                "hastighet_km_h": 70.0,
                "andel_tung_pct": 0.0,
            }
            for i in range(3)
        ] + [
            {
                "id": "ramp_road",
                "koordinater": [[e0 + 202.5, n0 + 20.0], [e0 + 202.5, n0 + 380.0]],
                "adt_fordon_dygn": 10_000.0,
                "hastighet_km_h": 70.0,
                "andel_tung_pct": 0.0,
            }
        ]
        res_top3, _ = berakna_lafmax_mottagare(scen, mott, vagar, max_lankar_per_mottagare=3)
        res_alla, _ = berakna_lafmax_mottagare(scen, mott, vagar, max_lankar_per_mottagare=None)
        np.testing.assert_allclose(res_top3, res_alla, atol=0.05)


def test_lafmax_bakgard_bevarar_lag_skarm_bakom_hoga_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Alla skärmade länkar bevaras före steg 2 så höga block ej döljer gata bakom garage."""
    e0, n0 = 150_000.0, 6_580_000.0
    ter = np.full((250, 250), 10.0, dtype=np.float64)
    mark = np.full((250, 250), 4, dtype=np.uint8)
    mott = [Mottagare(id=0, e_m=e0 + 300.0, n_m=n0 + 300.0, hojd_over_mark_m=2.0)]
    rust_lagen = ("0", "1") if rust_tillganglig() else ("0",)

    for h_bldg, n_art, hast, tung in (
        (12.0, 3, 90.0, 50.0),
        (25.0, 3, 110.0, 100.0),
        (20.0, 10, 110.0, 100.0),
    ):
        b_tall = Byggnad(
            id="hogt_kvarter",
            e_m=np.array([e0 + 280.0, e0 + 292.0, e0 + 292.0, e0 + 280.0]),
            n_m=np.array([n0 + 200.0, n0 + 200.0, n0 + 400.0, n0 + 400.0]),
            tak_rh2000_m=10.0 + h_bldg,
        )
        b_gar = Byggnad(
            id="lagt_garage",
            e_m=np.array([e0 + 306.0, e0 + 308.0, e0 + 308.0, e0 + 306.0]),
            n_m=np.array([n0 + 200.0, n0 + 200.0, n0 + 400.0, n0 + 400.0]),
            tak_rh2000_m=12.2,
        )
        scen = Bullerscen(
            terrang_rh2000_m=ter,
            markslag=mark,
            e_min_m=e0,
            n_max_m=n0 + 500.0,
            cell_m=2.0,
            byggnader=(b_tall, b_gar),
        )
        vagar = [
            {
                "id": f"art_{i}",
                "koordinater": [
                    [e0 + 275.0 - 0.5 * i, n0 + 100.0],
                    [e0 + 275.0 - 0.5 * i, n0 + 450.0],
                ],
                "adt_fordon_dygn": 20_000.0,
                "hastighet_km_h": hast,
                "andel_tung_pct": tung,
            }
            for i in range(n_art)
        ] + [
            {
                "id": "lokalgata",
                "koordinater": [[e0 + 322.0, n0 + 100.0], [e0 + 322.0, n0 + 450.0]],
                "adt_fordon_dygn": 2_000.0,
                "hastighet_km_h": 50.0,
                "andel_tung_pct": 0.0,
            }
        ]
        for rflag in rust_lagen:
            monkeypatch.setenv("FLODEN_BULLER_RUST", rflag)
            res_top3, _ = berakna_lafmax_mottagare(
                scen, mott, vagar, max_lankar_per_mottagare=3
            )
            res_alla, _ = berakna_lafmax_mottagare(
                scen, mott, vagar, max_lankar_per_mottagare=None
            )
            assert float(res_alla[0]) > 44.0
            np.testing.assert_allclose(res_top3, res_alla, atol=1.0e-6)


def test_lafmax_smal_terrangas_vid_andpunkt(monkeypatch: pytest.MonkeyPatch) -> None:
    """Smal 2 m terrängås (k=1 eller k=n-1 vid n_steg >= 5) ger rätt skärmklassificering."""
    monkeypatch.setenv("FLODEN_BULLER_RUST", "0")
    e0, n0 = 150_000.0, 6_580_000.0
    mott = [Mottagare(id=0, e_m=e0 + 100.0, n_m=n0 + 100.0, hojd_over_mark_m=2.0)]
    for col_ridge in (52, 73):  # 4 m från mottagare (k=1) resp. 4 m från källa (k=n-1)
        ter = np.full((100, 100), 10.0, dtype=np.float64)
        ter[:, col_ridge] = 30.0
        scen = Bullerscen(
            terrang_rh2000_m=ter,
            markslag=np.full((100, 100), 4, dtype=np.uint8),
            e_min_m=e0,
            n_max_m=n0 + 200.0,
            cell_m=2.0,
        )
        vagar = [
            {
                "id": f"blocked_{i}",
                "koordinater": [
                    [e0 + 150.0 + 0.1 * i, n0 + 20.0],
                    [e0 + 150.0 + 0.1 * i, n0 + 180.0],
                ],
                "adt_fordon_dygn": 10_000.0,
                "hastighet_km_h": 70.0,
                "andel_tung_pct": 10.0,
            }
            for i in range(4)
        ] + [
            {
                "id": "open_road",
                "koordinater": [[e0 + 40.0, n0 + 20.0], [e0 + 40.0, n0 + 180.0]],
                "adt_fordon_dygn": 10_000.0,
                "hastighet_km_h": 70.0,
                "andel_tung_pct": 10.0,
            }
        ]
        res_top3, _ = berakna_lafmax_mottagare(scen, mott, vagar, max_lankar_per_mottagare=3)
        res_alla, _ = berakna_lafmax_mottagare(scen, mott, vagar, max_lankar_per_mottagare=None)
        np.testing.assert_allclose(res_top3, res_alla, atol=1.0e-6)


def test_lafmax_blandad_mark_och_delvis_skarmning_flervaning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Challenge 1: blandad mark, partiell skärmning och flervåning tappar aldrig länk (k=1, 3)."""
    e0, n0 = 150_000.0, 6_580_000.0
    rust_lagen = ("0", "1") if rust_tillganglig() else ("0",)

    # 1. Plan mark med mjuk gräsmark (markslag=4) väst och hård asfalt (markslag=1) öst.
    mark = np.full((250, 250), 4, dtype=np.uint8)
    mark[:, 126:] = 1  # gräns vid e0 + 252 m
    ter = np.full((250, 250), 10.0, dtype=np.float64)
    scen_mix = Bullerscen(
        terrang_rh2000_m=ter,
        markslag=mark,
        e_min_m=e0,
        n_max_m=n0 + 500.0,
        cell_m=2.0,
    )
    mott_mix = [Mottagare(id=0, e_m=e0 + 250.0, n_m=n0 + 250.0, hojd_over_mark_m=1.5)]
    for dw, de in ((50.0, 52.0), (200.0, 205.0)):
        vagar_mix = [
            {
                "id": f"mjuk_{i}",
                "koordinater": [
                    [e0 + 250.0 - dw - 0.1 * i, n0 + 20.0],
                    [e0 + 250.0 - dw - 0.1 * i, n0 + 480.0],
                ],
                "adt_fordon_dygn": 10_000.0,
                "hastighet_km_h": 50.0,
                "andel_tung_pct": 0.0,
            }
            for i in range(3)
        ] + [
            {
                "id": "hard_ost",
                "koordinater": [[e0 + 250.0 + de, n0 + 20.0], [e0 + 250.0 + de, n0 + 480.0]],
                "adt_fordon_dygn": 10_000.0,
                "hastighet_km_h": 50.0,
                "andel_tung_pct": 0.0,
            }
        ]
        for rflag in rust_lagen:
            monkeypatch.setenv("FLODEN_BULLER_RUST", rflag)
            res_alla, _ = berakna_lafmax_mottagare(
                scen_mix, mott_mix, vagar_mix, max_lankar_per_mottagare=None
            )
            for k_val in (1, 3):
                res_k, _ = berakna_lafmax_mottagare(
                    scen_mix, mott_mix, vagar_mix, max_lankar_per_mottagare=k_val
                )
                np.testing.assert_allclose(res_k, res_alla, atol=1.0e-6)

    # 2. Partiell byggnadsskärmning (5/7 strålar blockerade, 2/7 stryker över gräs) vs öppen asfalt.
    b_kort = Byggnad(
        id="short25",
        e_m=np.array([e0 + 238.0, e0 + 242.0, e0 + 242.0, e0 + 238.0]),
        n_m=np.array([n0 + 232.0, n0 + 232.0, n0 + 268.0, n0 + 268.0]),
        tak_rh2000_m=25.0,
    )
    scen_pb = Bullerscen(
        terrang_rh2000_m=ter,
        markslag=mark,
        e_min_m=e0,
        n_max_m=n0 + 500.0,
        cell_m=2.0,
        byggnader=(b_kort,),
    )
    vagar_pb = [
        {
            "id": f"partiell_{i}",
            "koordinater": [
                [e0 + 225.0 - 0.1 * i, n0 + 20.0],
                [e0 + 225.0 - 0.1 * i, n0 + 480.0],
            ],
            "adt_fordon_dygn": 10_000.0,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 0.0,
        }
        for i in range(3)
    ] + [
        {
            "id": "oppen_asfalt",
            "koordinater": [[e0 + 325.0, n0 + 20.0], [e0 + 325.0, n0 + 480.0]],
            "adt_fordon_dygn": 10_000.0,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 0.0,
        }
    ]
    for rflag in rust_lagen:
        monkeypatch.setenv("FLODEN_BULLER_RUST", rflag)
        res_alla, _ = berakna_lafmax_mottagare(
            scen_pb, mott_mix, vagar_pb, max_lankar_per_mottagare=None
        )
        for k_val in (1, 3):
            res_k, _ = berakna_lafmax_mottagare(
                scen_pb, mott_mix, vagar_pb, max_lankar_per_mottagare=k_val
            )
            np.testing.assert_allclose(res_k, res_alla, atol=1.0e-6)

    # 3. MixedMultiFloor: 5 våningsplan, 3 byggnader i olika höjd och 6 blandade väglänkar.
    b1 = Byggnad(
        id="mm_b1",
        e_m=np.array([e0 + 230.0, e0 + 240.0, e0 + 240.0, e0 + 230.0]),
        n_m=np.array([n0 + 210.0, n0 + 210.0, n0 + 290.0, n0 + 290.0]),
        tak_rh2000_m=18.0,
    )
    b2 = Byggnad(
        id="mm_b2",
        e_m=np.array([e0 + 260.0, e0 + 268.0, e0 + 268.0, e0 + 260.0]),
        n_m=np.array([n0 + 230.0, n0 + 230.0, n0 + 270.0, n0 + 270.0]),
        tak_rh2000_m=14.5,
    )
    b3 = Byggnad(
        id="mm_b3",
        e_m=np.array([e0 + 246.0, e0 + 254.0, e0 + 254.0, e0 + 246.0]),
        n_m=np.array([n0 + 258.0, n0 + 258.0, n0 + 275.0, n0 + 275.0]),
        tak_rh2000_m=24.0,
    )
    scen_mm = Bullerscen(
        terrang_rh2000_m=ter,
        markslag=mark,
        e_min_m=e0,
        n_max_m=n0 + 500.0,
        cell_m=2.0,
        byggnader=(b1, b2, b3),
    )
    mott_mm = [
        Mottagare(id=i, e_m=e0 + 250.0, n_m=n0 + 250.0, hojd_over_mark_m=1.5 + 3.0 * i)
        for i in range(5)
    ]
    vagar_mm = [
        {
            "id": f"lok_w_{i}",
            "koordinater": [[e0 + 220.0 - 2.0 * i, n0 + 40.0], [e0 + 220.0 - 2.0 * i, n0 + 460.0]],
            "adt_fordon_dygn": 4000.0,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 10.0,
        }
        for i in range(3)
    ] + [
        {
            "id": "e_skarmad",
            "koordinater": [[e0 + 285.0, n0 + 40.0], [e0 + 285.0, n0 + 460.0]],
            "adt_fordon_dygn": 15_000.0,
            "hastighet_km_h": 70.0,
            "andel_tung_pct": 15.0,
        },
        {
            "id": "s_oppen_asfalt",
            "koordinater": [[e0 + 255.0, n0 + 185.0], [e0 + 380.0, n0 + 185.0]],
            "adt_fordon_dygn": 8000.0,
            "hastighet_km_h": 60.0,
            "andel_tung_pct": 5.0,
        },
        {
            "id": "n_hog_trafik",
            "koordinater": [[e0 + 120.0, n0 + 330.0], [e0 + 380.0, n0 + 330.0]],
            "adt_fordon_dygn": 25_000.0,
            "hastighet_km_h": 90.0,
            "andel_tung_pct": 20.0,
        },
    ]
    for rflag in rust_lagen:
        monkeypatch.setenv("FLODEN_BULLER_RUST", rflag)
        res_alla, _ = berakna_lafmax_mottagare(
            scen_mm, mott_mm, vagar_mm, max_lankar_per_mottagare=None
        )
        for k_val in (1, 3):
            res_k, _ = berakna_lafmax_mottagare(
                scen_mm, mott_mm, vagar_mm, max_lankar_per_mottagare=k_val
            )
            np.testing.assert_allclose(res_k, res_alla, atol=1.0e-6)


def test_lafmax_uttommande_inre_terrangasar(monkeypatch: pytest.MonkeyPatch) -> None:
    """Challenge 2: uttömmande smala terrängåsar k=1..n-1 (n_steg=8 och 20) inkl. sned miss."""
    e0, n0 = 150_000.0, 6_580_000.0
    mott = [Mottagare(id=0, e_m=e0 + 250.0, n_m=n0 + 250.0, hojd_over_mark_m=1.5)]
    mark = np.full((250, 250), 4, dtype=np.uint8)
    rust_lagen = ("0", "1") if rust_tillganglig() else ("0",)

    for rflag in rust_lagen:
        monkeypatch.setenv("FLODEN_BULLER_RUST", rflag)
        for n_steg, dist in ((8, 31.0), (20, 79.0)):
            vagar = [
                {
                    "id": f"skymd_{i}",
                    "koordinater": [
                        [e0 + 250.0 - dist - 0.1 * i, n0 + 20.0],
                        [e0 + 250.0 - dist - 0.1 * i, n0 + 480.0],
                    ],
                    "adt_fordon_dygn": 10_000.0,
                    "hastighet_km_h": 110.0,
                    "andel_tung_pct": 100.0,
                }
                for i in range(3)
            ] + [
                {
                    "id": "oppen_gata",
                    "koordinater": [[e0 + 290.0, n0 + 20.0], [e0 + 290.0, n0 + 480.0]],
                    "adt_fordon_dygn": 10_000.0,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 0.0,
                }
            ]
            for k in range(1, n_steg):
                ter = np.full((250, 250), 10.0, dtype=np.float64)
                col = int(round((250.0 - (k / n_steg) * dist) / 2.0))
                ter[:, col] = 35.0
                scen = Bullerscen(
                    terrang_rh2000_m=ter,
                    markslag=mark,
                    e_min_m=e0,
                    n_max_m=n0 + 500.0,
                    cell_m=2.0,
                )
                res_top3, _ = berakna_lafmax_mottagare(
                    scen, mott, vagar, max_lankar_per_mottagare=3
                )
                res_alla, _ = berakna_lafmax_mottagare(
                    scen, mott, vagar, max_lankar_per_mottagare=None
                )
                np.testing.assert_allclose(res_top3, res_alla, atol=1.0e-6)


def test_lafmax_steg2_ovre_grans_kantfall(monkeypatch: pytest.MonkeyPatch) -> None:
    """Steg 2-pruning klarar kort stump (X1), låg skärm/KA-golv (X2) och medvind (Vader)."""
    from buller.typer import Vader

    e0, n0 = 150_000.0, 6_580_000.0
    rust_lagen = ("0", "1") if rust_tillganglig() else ("0",)
    mott = [Mottagare(id=0, e_m=e0 + 300.0, n_m=n0 + 300.0, hojd_over_mark_m=0.1)]

    # 1. Flat X1: kort 0,2 m vägstump över hård mark utan hinder.
    scen_x1 = Bullerscen(
        terrang_rh2000_m=np.full((120, 120), 10.0, dtype=np.float64),
        markslag=np.full((120, 120), 1, dtype=np.uint8),
        e_min_m=e0,
        n_max_m=n0 + 600.0,
        cell_m=5.0,
    )
    vagar_x1 = [
        {
            "id": f"stump_ank_{i}",
            "koordinater": [
                [e0 + 289.9 - 0.01 * i, n0 + 300.0],
                [e0 + 290.0 - 0.01 * i, n0 + 300.0],
            ],
            "adt_fordon_dygn": 5000.0,
            "hastighet_km_h": 30.0,
            "andel_tung_pct": 100.0,
        }
        for i in range(3)
    ] + [
        {
            "id": "stump_b",
            "koordinater": [[e0 + 313.8, n0 + 300.0], [e0 + 314.0, n0 + 300.0]],
            "adt_fordon_dygn": 5000.0,
            "hastighet_km_h": 30.0,
            "andel_tung_pct": 100.0,
        }
    ]
    for rflag in rust_lagen:
        monkeypatch.setenv("FLODEN_BULLER_RUST", rflag)
        res_alla, _ = berakna_lafmax_mottagare(
            scen_x1, mott, vagar_x1, max_lankar_per_mottagare=None
        )
        for k_val in (1, 3):
            res_k, _ = berakna_lafmax_mottagare(
                scen_x1, mott, vagar_x1, max_lankar_per_mottagare=k_val
            )
            np.testing.assert_allclose(res_k, res_alla, atol=1.0e-6)

    # 2. Low-barrier X2: strykande hinder (KA 5 dB golv) mellan två långa vägar.
    b_w = Byggnad(
        id="bw",
        e_m=np.array([e0 + 279.0, e0 + 281.0, e0 + 281.0, e0 + 279.0]),
        n_m=np.array([n0 + 100.0, n0 + 100.0, n0 + 500.0, n0 + 500.0]),
        tak_rh2000_m=11.925,
    )
    b_e = Byggnad(
        id="be",
        e_m=np.array([e0 + 324.0, e0 + 326.0, e0 + 326.0, e0 + 324.0]),
        n_m=np.array([n0 + 100.0, n0 + 100.0, n0 + 500.0, n0 + 500.0]),
        tak_rh2000_m=10.975,
    )
    scen_x2 = Bullerscen(
        terrang_rh2000_m=np.full((120, 120), 10.0, dtype=np.float64),
        markslag=np.full((120, 120), 1, dtype=np.uint8),
        e_min_m=e0,
        n_max_m=n0 + 600.0,
        cell_m=5.0,
        byggnader=(b_w, b_e),
    )
    vagar_x2 = [
        {
            "id": "A_west",
            "koordinater": [[e0 + 10.0, n0 + 300.0], [e0 + 260.0, n0 + 300.0]],
            "adt_fordon_dygn": 5000.0,
            "hastighet_km_h": 30.0,
            "andel_tung_pct": 100.0,
        },
        {
            "id": "B_east",
            "koordinater": [[e0 + 590.0, n0 + 300.0], [e0 + 350.0, n0 + 300.0]],
            "adt_fordon_dygn": 5000.0,
            "hastighet_km_h": 30.0,
            "andel_tung_pct": 100.0,
        },
    ]
    for rflag in rust_lagen:
        monkeypatch.setenv("FLODEN_BULLER_RUST", rflag)
        res_alla, _ = berakna_lafmax_mottagare(
            scen_x2, mott, vagar_x2, max_lankar_per_mottagare=None
        )
        for k_val in (1, 3):
            res_k, _ = berakna_lafmax_mottagare(
                scen_x2, mott, vagar_x2, max_lankar_per_mottagare=k_val
            )
            np.testing.assert_allclose(res_k, res_alla, atol=1.0e-6)

    # 3. Medvind (Vader(vind_m_s=5.0), RUST=0): krökta strålar böjer över hinder.
    monkeypatch.setenv("FLODEN_BULLER_RUST", "0")
    b_low = Byggnad(
        id="b_low",
        e_m=np.array([e0 + 499.0, e0 + 501.0, e0 + 501.0, e0 + 499.0]),
        n_m=np.array([n0 + 400.0, n0 + 400.0, n0 + 600.0, n0 + 600.0]),
        tak_rh2000_m=15.0,
    )
    b_tall_e = Byggnad(
        id="b_tall_e",
        e_m=np.array([e0 + 1099.0, e0 + 1101.0, e0 + 1101.0, e0 + 1099.0]),
        n_m=np.array([n0 + 400.0, n0 + 400.0, n0 + 600.0, n0 + 600.0]),
        tak_rh2000_m=28.0,
    )
    scen_vind = Bullerscen(
        terrang_rh2000_m=np.full((200, 320), 10.0, dtype=np.float64),
        markslag=np.full((200, 320), 1, dtype=np.uint8),
        e_min_m=e0,
        n_max_m=n0 + 1000.0,
        cell_m=5.0,
        byggnader=(b_low, b_tall_e),
    )
    mott_vind = [Mottagare(id=0, e_m=e0 + 800.0, n_m=n0 + 500.0, hojd_over_mark_m=0.1)]
    vagar_vind = [
        {
            "id": "decoy_east",
            "koordinater": [[e0 + 1395.0, n0 + 500.0], [e0 + 1590.0, n0 + 500.0]],
            "adt_fordon_dygn": 5000.0,
            "hastighet_km_h": 30.0,
            "andel_tung_pct": 100.0,
        },
        {
            "id": "far_west",
            "koordinater": [[e0 + 10.0, n0 + 500.0], [e0 + 200.0, n0 + 500.0]],
            "adt_fordon_dygn": 5000.0,
            "hastighet_km_h": 30.0,
            "andel_tung_pct": 100.0,
        },
    ]
    vader_medvind = Vader(vind_m_s=5.0)
    res_alla_v, _ = berakna_lafmax_mottagare(
        scen_vind, mott_vind, vagar_vind, vader=vader_medvind, max_lankar_per_mottagare=None
    )
    for k_val in (1, 3):
        res_k_v, _ = berakna_lafmax_mottagare(
            scen_vind, mott_vind, vagar_vind, vader=vader_medvind, max_lankar_per_mottagare=k_val
        )
        np.testing.assert_allclose(res_k_v, res_alla_v, atol=1.0e-6)


def test_lafmax_p3_tabell_av_paritet(monkeypatch: pytest.MonkeyPatch) -> None:
    """use_p3_table=False matchar use_p3_table=True (< 1e-12) för både snabb och fallback."""
    from buller.emission.modell import Vagemission

    class EmSub(Vagemission):
        pass

    e0, n0 = 150_000.0, 6_580_000.0
    b_skarm = Byggnad(
        id="skarm",
        e_m=np.array([e0 + 70.0, e0 + 74.0, e0 + 74.0, e0 + 70.0]),
        n_m=np.array([n0 + 20.0, n0 + 20.0, n0 + 140.0, n0 + 140.0]),
        tak_rh2000_m=15.0,
    )
    scen = Bullerscen(
        terrang_rh2000_m=np.full((32, 32), 10.0, dtype=np.float64),
        markslag=np.full((32, 32), 4, dtype=np.uint8),
        e_min_m=e0,
        n_max_m=n0 + 160.0,
        cell_m=5.0,
        byggnader=(b_skarm,),
    )
    mott = [
        Mottagare(id=i, e_m=e0 + 90.0, n_m=n0 + 80.0, hojd_over_mark_m=1.5 + 1.5 * i)
        for i in range(10)
    ]
    vagar = [
        {
            "id": "vag_skarmad",
            "koordinater": [[e0 + 40.0, n0 + 10.0], [e0 + 40.0, n0 + 150.0]],
            "adt_fordon_dygn": 10_000.0,
            "hastighet_km_h": 70.0,
            "andel_tung_pct": 15.0,
        },
        {
            "id": "vag_oppen",
            "koordinater": [[e0 + 130.0, n0 + 10.0], [e0 + 130.0, n0 + 150.0]],
            "adt_fordon_dygn": 4000.0,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 10.0,
        },
    ]
    monkeypatch.setenv("FLODEN_BULLER_RUST", "0")
    for em in (Vagemission(), EmSub()):
        monkeypatch.setattr("buller.lafmax._P3_TABLE_MAX_CELLS", 5_000_000)
        ref, res_ref = berakna_lafmax_mottagare(scen, mott, vagar, emission=em)

        monkeypatch.setattr("buller.lafmax._P3_TABLE_MAX_CELLS", 0)
        ut, res_ut = berakna_lafmax_mottagare(scen, mott, vagar, emission=em)

        assert res_ut == res_ref
        np.testing.assert_allclose(ut, ref, rtol=1.0e-12, atol=1.0e-12)


def test_lafmax_klippt_enpunkt_och_kort_spann_steg2_ovre_grans(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Klippta enpunkts- och kortspanns-vägar (1-pt & 2-pt) tappar aldrig länk i Steg 2."""
    e0, n0 = 150_000.0, 6_580_000.0
    rust_lagen = ("0", "1") if rust_tillganglig() else ("0",)
    ter = np.full((120, 120), 10.0, dtype=np.float64)
    mark = np.full((120, 120), 1, dtype=np.uint8)

    # 1. Long100m_Clipped_1pt: 100 m väg klippt till 0,005 m vid domänrand + byggnad -> 1 punkt.
    b_edge = Byggnad(
        id="b_edge",
        e_m=np.array([e0 + 599.996, e0 + 605.0, e0 + 605.0, e0 + 599.996]),
        n_m=np.array([n0 + 280.0, n0 + 280.0, n0 + 320.0, n0 + 320.0]),
        tak_rh2000_m=15.0,
    )
    scen_edge = Bullerscen(
        terrang_rh2000_m=ter,
        markslag=mark,
        e_min_m=e0,
        n_max_m=n0 + 600.0,
        cell_m=5.0,
        byggnader=(b_edge,),
    )
    mott_edge = [Mottagare(id=0, e_m=e0 + 580.0, n_m=n0 + 300.0, hojd_over_mark_m=1.5)]
    vagar_edge = [
        {
            "id": "ankare_30",
            "koordinater": [[e0 + 560.0, n0 + 200.0], [e0 + 560.0, n0 + 400.0]],
            "adt_fordon_dygn": 5000.0,
            "hastighet_km_h": 30.0,
            "andel_tung_pct": 100.0,
        },
        {
            "id": "klippt_100m_1pt",
            "koordinater": [[e0 + 599.994, n0 + 300.0], [e0 + 700.0, n0 + 300.0]],
            "adt_fordon_dygn": 5000.0,
            "hastighet_km_h": 110.0,
            "andel_tung_pct": 100.0,
        },
    ]
    for rflag in rust_lagen:
        monkeypatch.setenv("FLODEN_BULLER_RUST", rflag)
        for amean in (True, False):
            ref, _ = berakna_lafmax_mottagare(
                scen_edge,
                mott_edge,
                vagar_edge,
                max_lankar_per_mottagare=None,
                aritmetiskt_medelvarde=amean,
            )
            for k_val in (1, 3):
                got, _ = berakna_lafmax_mottagare(
                    scen_edge,
                    mott_edge,
                    vagar_edge,
                    max_lankar_per_mottagare=k_val,
                    aritmetiskt_medelvarde=amean,
                )
                np.testing.assert_allclose(got, ref, atol=1.0e-6)

    # 2. Targeted_n_knots_1_building_clipped: 0,005 m & 0,08 m stumpar klippta till 1 punkt
    #    av byggnad, parade med 30 km/h och 110 km/h ankare.
    mott_clip = [Mottagare(id=0, e_m=e0 + 300.0, n_m=n0 + 300.0, hojd_over_mark_m=1.5)]
    for stub_len in (0.005, 0.08):
        b_e0 = e0 + 320.0 + 0.5 * stub_len
        b_clip = Byggnad(
            id=f"b_clip_{stub_len}",
            e_m=np.array([b_e0, e0 + 325.0, e0 + 325.0, b_e0]),
            n_m=np.array([n0 + 280.0, n0 + 280.0, n0 + 320.0, n0 + 320.0]),
            tak_rh2000_m=15.0,
        )
        scen_clip = Bullerscen(
            terrang_rh2000_m=ter,
            markslag=mark,
            e_min_m=e0,
            n_max_m=n0 + 600.0,
            cell_m=5.0,
            byggnader=(b_clip,),
        )
        for anchor_v in (30.0, 110.0):
            vagar_clip = [
                {
                    "id": f"ankare_{int(anchor_v)}",
                    "koordinater": [[e0 + 280.0, n0 + 200.0], [e0 + 280.0, n0 + 400.0]],
                    "adt_fordon_dygn": 5000.0,
                    "hastighet_km_h": anchor_v,
                    "andel_tung_pct": 100.0,
                },
                {
                    "id": "stump_1pt",
                    "koordinater": [[e0 + 320.0, n0 + 300.0], [e0 + 320.0 + stub_len, n0 + 300.0]],
                    "adt_fordon_dygn": 5000.0,
                    "hastighet_km_h": 110.0,
                    "andel_tung_pct": 100.0,
                },
            ]
            for rflag in rust_lagen:
                monkeypatch.setenv("FLODEN_BULLER_RUST", rflag)
                ref, _ = berakna_lafmax_mottagare(
                    scen_clip, mott_clip, vagar_clip, max_lankar_per_mottagare=None
                )
                for k_val in (1, 3):
                    got, _ = berakna_lafmax_mottagare(
                        scen_clip, mott_clip, vagar_clip, max_lankar_per_mottagare=k_val
                    )
                    np.testing.assert_allclose(got, ref, atol=1.0e-6)

    # 3. 2-punkts kort spann (n_grid=2) inkl. stark medvind/refraktion (Vader).
    from buller.typer import Vader

    scen_2pt = Bullerscen(
        terrang_rh2000_m=np.full((40, 240), 10.0, dtype=np.float64),
        markslag=np.full((40, 240), 1, dtype=np.uint8),
        e_min_m=e0,
        n_max_m=n0 + 200.0,
        cell_m=5.0,
    )
    mott_2pt = [Mottagare(id=0, e_m=e0 + 50.0, n_m=n0 + 100.0, hojd_over_mark_m=0.01)]
    monkeypatch.setenv("FLODEN_BULLER_RUST", "0")
    vagar_2pt = [
        {
            "id": "ankare_kort_kat1",
            "koordinater": [[e0 + 180.0011, n0 + 100.0], [e0 + 180.0, n0 + 100.0]],
            "adt_fordon_dygn": 5000.0,
            "hastighet_km_h": 10.0,
            "andel_tung_pct": 0.0,
        },
        {
            "id": "stump_2pt",
            "koordinater": [[e0 + 1050.0011, n0 + 100.0], [e0 + 1050.0, n0 + 100.0]],
            "adt_fordon_dygn": 5000.0,
            "hastighet_km_h": 10.0,
            "andel_tung_pct": 100.0,
        },
    ]
    vad_ref = Vader(vind_m_s=15.0, dt_dz_k_m=0.15)
    ref_2pt, _ = berakna_lafmax_mottagare(
        scen_2pt, mott_2pt, vagar_2pt, vader=vad_ref, max_lankar_per_mottagare=None
    )
    for k_val in (1, 3):
        got_2pt, _ = berakna_lafmax_mottagare(
            scen_2pt, mott_2pt, vagar_2pt, vader=vad_ref, max_lankar_per_mottagare=k_val
        )
        np.testing.assert_allclose(got_2pt, ref_2pt, atol=1.0e-6)
