# Copyright (C) Floden-projektet. Licens: GPL-3.0-or-later.
"""Analytiska och fysikaliska enhetstester för 3-bands 2.5D-skisskärnan (``buller.skiss``)."""

from __future__ import annotations

import math

import numpy as np

from buller.akustik.band import a_vagning_db
from buller.emission.modell import Trafikflode, Vagemission
from buller.scen.bullerscen import Bullerscen
from buller.skiss import (
    NORD2000_KONFORM,
    SkissAkustikParametrar,
    aggregera_emission_3band,
    bygg_overforingsoperator,
    kor_skiss,
    korte_maekawa_db,
    markslag_till_g,
    rensa_operator_cache,
)
from buller.typer import Byggnad, Mottagare
from buller.vaxel import OSAKER_MARKSLAG


def _plan_scen(
    *,
    nx: int = 80,
    ny: int = 80,
    cell_m: float = 5.0,
    markslag_kod: int = 1,
    byggnader: tuple[Byggnad, ...] = (),
) -> Bullerscen:
    return Bullerscen(
        terrang_rh2000_m=np.zeros((ny, nx), dtype=np.float64),
        markslag=np.full((ny, nx), markslag_kod, dtype=np.uint8),
        e_min_m=0.0,
        n_max_m=float(ny * cell_m),
        cell_m=cell_m,
        byggnader=byggnader,
    )


def test_fri_falt_3band_vs_27band_emission() -> None:
    """3-band A-vägd emission matchar 27-bands A-vägd summa inom < 0,05 dB."""
    em = Vagemission()
    aw = a_vagning_db()
    for hast in (30.0, 50.0, 70.0, 90.0):
        for tung in (0.0, 0.1, 0.5, 1.0):
            floden = []
            if 1.0 - tung > 0.0:
                floden.append(Trafikflode(1, 1000.0 * (1.0 - tung), hast))
            if tung > 0.0:
                floden.append(Trafikflode(3, 1000.0 * tung, hast))
            lw27 = em.ljudeffekt_db(floden, 25.0, 86_400.0)
            la27 = lw27 + aw
            e27 = float(np.sum(np.where(np.isfinite(la27), 10.0 ** (la27 / 10.0), 0.0)))
            w3 = aggregera_emission_3band(lw27, aw)
            e3 = float(np.sum(w3))
            diff_db = abs(10.0 * math.log10(e3) - 10.0 * math.log10(e27))
            assert diff_db < 0.05
            assert diff_db < 1.0e-12


def test_punktkalla_6_02_db_per_fordubbling() -> None:
    """Punktkälla i fritt fält avtar med -6,02 dB per avståndsfördubbling (< 1e-6 dB)."""
    rensa_operator_cache()
    scen = _plan_scen(nx=100, ny=100, cell_m=5.0, markslag_kod=1)
    # Kort vägsegment som punktkälla vid (50, 250)
    vag = [
        {
            "id": "punktkalla",
            "koordinater": [[50.0, 249.99], [50.0, 250.01]],
            "adt_fordon_dygn": 5000.0,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 10.0,
        }
    ]
    avstand = [25.0, 50.0, 100.0, 200.0]
    mott = [
        Mottagare(id=i, e_m=50.0 + d, n_m=250.0, hojd_over_mark_m=0.3)
        for i, d in enumerate(avstand)
    ]
    params = SkissAkustikParametrar(
        inkludera_markeffekt=False,
        inkludera_luftabsorption=False,
        inkludera_reflexer=False,
        inkludera_diffraktion=False,
        delkallhojder_m=(0.3,),
    )
    res = kor_skiss(
        scen,
        vag,
        fasad_mottagare=mott,
        inkluderar_raster=False,
        parametrar=params,
        anvand_cache=False,
    )
    nivaer = [p.laeq_dba for p in res.fasadresultat]
    for a, b in zip(nivaer[:-1], nivaer[1:], strict=True):
        diff = b - a
        assert abs(diff - (-10.0 * math.log10(4.0))) < 1.0e-6


def test_linjekalla_3_01_db_per_fordubbling() -> None:
    """Lång rak väg i fritt fält avtar med -3,01 dB per avståndsfördubbling (< 0,1 dB)."""
    rensa_operator_cache()
    scen = Bullerscen(
        terrang_rh2000_m=np.zeros((20, 20), dtype=np.float64),
        markslag=np.ones((20, 20), dtype=np.uint8),
        e_min_m=-5000.0,
        n_max_m=5000.0,
        cell_m=500.0,
    )
    vag = [
        {
            "id": "rak_vag",
            "koordinater": [[-4500.0, 0.0], [4500.0, 0.0]],
            "adt_fordon_dygn": 10000.0,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 10.0,
        }
    ]
    avstand = [10.0, 20.0, 40.0, 80.0]
    mott = [
        Mottagare(id=i, e_m=0.0, n_m=d, hojd_over_mark_m=1.5)
        for i, d in enumerate(avstand)
    ]
    params = SkissAkustikParametrar(
        max_segment_langd_m=25.0,
        maxradie_m=5000.0,
        inkludera_markeffekt=False,
        inkludera_luftabsorption=False,
        inkludera_reflexer=False,
        inkludera_diffraktion=False,
    )
    res = kor_skiss(
        scen,
        vag,
        fasad_mottagare=mott,
        inkluderar_raster=False,
        parametrar=params,
        anvand_cache=False,
    )
    nivaer = [p.laeq_dba for p in res.fasadresultat]
    for a, b in zip(nivaer[:-1], nivaer[1:], strict=True):
        diff = b - a
        assert abs(diff - (-10.0 * math.log10(2.0))) < 0.1


def test_maekawa_analytisk_exakthet() -> None:
    """Kurze–Anderson/Maekawa vid N ∈ {0, 0.5, 1, 5} matchar exakt formel (< 1e-6 dB)."""
    for n_val in (0.0, 0.5, 1.0, 5.0):
        got = float(korte_maekawa_db(n_val))
        if n_val == 0.0:
            exp = 5.0
        else:
            x = math.sqrt(2.0 * math.pi * n_val)
            exp = 5.0 + 20.0 * math.log10(x / math.tanh(x))
        assert abs(got - exp) < 1.0e-6


def test_plan_spegelreflex_3_01_och_2_54_db() -> None:
    """1:a ordningens spegelreflex ger +3,01 dB (0 dB förlust) och +2,54 dB (1 dB förlust)."""
    rensa_operator_cache()
    # Stor plan byggnadsvägg längs n = 100 m (e från 0 till 200 m, tak 20 m)
    ref_ok_0 = 10.0 * math.log10(2.0)
    ref_ok_1 = 10.0 * math.log10(1.0 + 10.0 ** (-0.1))
    for forlust_db, vantat_okning_db in ((0.0, ref_ok_0), (1.0, ref_ok_1)):
        vagg = Byggnad(
            id="spegelvagg",
            e_m=np.array([0.0, 200.0, 200.0, 0.0]),
            n_m=np.array([100.0, 100.0, 120.0, 120.0]),
            tak_rh2000_m=20.0,
            reflektionsforlust_db=forlust_db,
        )
        scen = _plan_scen(nx=50, ny=50, cell_m=5.0, markslag_kod=1, byggnader=(vagg,))
        vag = [
            {
                "id": "gata",
                "koordinater": [[100.0, 79.99], [100.0, 80.01]],
                "adt_fordon_dygn": 4000.0,
                "hastighet_km_h": 50.0,
                "andel_tung_pct": 0.0,
            }
        ]
        # Mottagare mycket nära spegelväggen (R_refl ≈ R_dir -> +3.01 / +2.54 dB)
        mott = [Mottagare(id=1, e_m=100.0, n_m=99.99, hojd_over_mark_m=1.5)]
        p_utan = SkissAkustikParametrar(
            inkludera_markeffekt=False,
            inkludera_luftabsorption=False,
            inkludera_reflexer=False,
            delkallhojder_m=(0.3,),
        )
        p_med = SkissAkustikParametrar(
            inkludera_markeffekt=False,
            inkludera_luftabsorption=False,
            inkludera_reflexer=True,
            delkallhojder_m=(0.3,),
        )
        r0 = kor_skiss(
            scen, vag, fasad_mottagare=mott, inkluderar_raster=False,
            parametrar=p_utan, anvand_cache=False,
        )
        r1 = kor_skiss(
            scen, vag, fasad_mottagare=mott, inkluderar_raster=False,
            parametrar=p_med, anvand_cache=False,
        )
        diff = r1.fasadresultat[0].laeq_dba - r0.fasadresultat[0].laeq_dba
        assert abs(diff - vantat_okning_db) < 0.02


def test_kallfordelning_summerar_till_100_och_adt_dubbel_och_cache() -> None:
    """Källfördelning = 100 % (< 1e-12), ÅDT ×2 = +3,01 dB, och trafikändring träffar cache."""
    rensa_operator_cache()
    bygg = Byggnad(
        id="hus1",
        e_m=np.array([90.0, 110.0, 110.0, 90.0]),
        n_m=np.array([90.0, 90.0, 110.0, 110.0]),
        tak_rh2000_m=12.0,
    )
    scen = _plan_scen(nx=40, ny=40, cell_m=5.0, markslag_kod=4, byggnader=(bygg,))
    vag = [
        {
            "id": f"vag_{i}",
            "koordinater": [[20.0 + i * 40.0, 40.0], [20.0 + i * 40.0, 160.0]],
            "adt_fordon_dygn": 3000.0 * (i + 1),
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 10.0,
        }
        for i in range(4)
    ]
    res1 = kor_skiss(scen, vag, raster_cell_m=10.0)
    assert res1.nord2000_konform is NORD2000_KONFORM is False
    assert res1.cache_traff is False
    assert len(res1.fasadresultat) > 0

    for fp in res1.fasadresultat:
        assert abs(fp.alla_kallor_andel_summa_pct - 100.0) < 1.0e-12
        assert len(fp.topp_kallor) == 3
        a0, a1, a2 = (k.andel_pct for k in fp.topp_kallor)
        assert a0 >= a1 >= a2
        assert fp.ljudniva_min_dba <= fp.laeq_dba <= fp.ljudniva_max_dba

    gilt = np.isfinite(res1.ekvivalent_ljudniva_dba)
    assert np.all(res1.ljudniva_min_dba[gilt] <= res1.ekvivalent_ljudniva_dba[gilt] + 1e-5)
    assert np.all(res1.ekvivalent_ljudniva_dba[gilt] <= res1.ljudniva_max_dba[gilt] + 1e-5)

    # Dubbla ÅDT -> exakt +3.0103 dB och SHA-256 cacheträff
    vag2 = [{**s, "adt_fordon_dygn": float(s["adt_fordon_dygn"]) * 2.0} for s in vag]
    res2 = kor_skiss(scen, vag2, raster_cell_m=10.0)
    assert res2.cache_traff is True
    assert res2.operator.geometri_hash == res1.operator.geometri_hash

    delta_r = res2.ekvivalent_ljudniva_dba[gilt] - res1.ekvivalent_ljudniva_dba[gilt]
    assert np.max(np.abs(delta_r - 10.0 * math.log10(2.0))) < 1.0e-4
    for fp1, fp2 in zip(res1.fasadresultat, res2.fasadresultat, strict=True):
        assert abs((fp2.laeq_dba - fp1.laeq_dba) - 10.0 * math.log10(2.0)) < 1.0e-6


def test_okant_markslag_flaggas_utan_gissning() -> None:
    """K1 markslag kod 0 ger NaN i G, flaggas med OSAKER_MARKSLAG i raster och fasad."""
    rensa_operator_cache()
    ms = np.ones((20, 20), dtype=np.uint8)
    ms[5:15, 5:15] = 0
    g_arr, okant_mask = markslag_till_g(ms)
    assert bool(np.all(np.isnan(g_arr[5:15, 5:15])))
    assert bool(np.all(okant_mask[5:15, 5:15]))

    scen = Bullerscen(
        terrang_rh2000_m=np.zeros((20, 20), dtype=np.float64),
        markslag=ms,
        e_min_m=0.0,
        n_max_m=200.0,
        cell_m=10.0,
    )
    vag = [
        {
            "id": "v1",
            "koordinater": [[20.0, 20.0], [180.0, 20.0]],
            "adt_fordon_dygn": 5000.0,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 10.0,
        }
    ]
    res = kor_skiss(scen, vag, raster_cell_m=10.0, anvand_cache=False)
    assert bool(np.any((res.flagga_mask & OSAKER_MARKSLAG) != 0))
    assert any(
        fp.okant_markslag and (fp.flaggor & OSAKER_MARKSLAG) != 0
        for fp in res.fasadresultat
    )


def test_lokal_patchuppdatering_matchar_full_omberakning() -> None:
    """uppdatera_lokalt ger identiskt resultat som full operatorberäkning."""
    rensa_operator_cache()
    scen0 = _plan_scen(nx=40, ny=40, cell_m=5.0, markslag_kod=1)
    mott = [
        Mottagare(id=1, e_m=50.0, n_m=120.0, hojd_over_mark_m=2.0),
        Mottagare(id=2, e_m=160.0, n_m=120.0, hojd_over_mark_m=2.0),
    ]
    skarm = Byggnad(
        id="skarm",
        e_m=np.array([35.0, 75.0, 75.0, 35.0]),
        n_m=np.array([70.0, 70.0, 72.0, 72.0]),
        tak_rh2000_m=4.0,
    )
    scen1 = Bullerscen(
        terrang_rh2000_m=scen0.terrang_rh2000_m,
        markslag=scen0.markslag,
        e_min_m=scen0.e_min_m,
        n_max_m=scen0.n_max_m,
        cell_m=scen0.cell_m,
        byggnader=(skarm,),
        vagar=scen0.vagar,
    )

    from buller.scen.bullerscen import Vag

    vagar_obj = [Vag(id="v1", e_m=np.array([20.0, 180.0]), n_m=np.array([30.0, 30.0]))]
    op0, _ = bygg_overforingsoperator(scen0, mott, vagar_obj, anvand_cache=False)
    op_patch = op0.uppdatera_lokalt(scen1, (35.0, 70.0, 75.0, 72.0))
    op_full, _ = bygg_overforingsoperator(scen1, mott, vagar_obj, anvand_cache=False)

    assert np.allclose(op_patch.t_nom, op_full.t_nom, rtol=1e-12, atol=1e-15)
    assert np.allclose(op_patch.t_min, op_full.t_min, rtol=1e-12, atol=1e-15)
    assert np.allclose(op_patch.t_max, op_full.t_max, rtol=1e-12, atol=1e-15)


def test_sidodiffraktion_och_skarm_fore_efter_delta_l() -> None:
    """2.5D-sidodiffraktion ökar nivån bakom fristående hus, och bullerskärm sänker nivån."""
    rensa_operator_cache()
    hus = Byggnad(
        id="hus",
        e_m=np.array([92.0, 108.0, 108.0, 92.0]),
        n_m=np.array([90.0, 90.0, 102.0, 102.0]),
        tak_rh2000_m=15.0,
    )
    scen_hus = _plan_scen(nx=40, ny=40, cell_m=5.0, markslag_kod=1, byggnader=(hus,))
    vag = [
        {
            "id": "v1",
            "koordinater": [[20.0, 60.0], [180.0, 60.0]],
            "adt_fordon_dygn": 8000.0,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 10.0,
        }
    ]
    mott = [Mottagare(id=1, e_m=100.0, n_m=104.0, hojd_over_mark_m=2.0)]
    res_med_sido = kor_skiss(
        scen_hus,
        vag,
        fasad_mottagare=mott,
        inkluderar_raster=False,
        anvand_cache=False,
        parametrar=SkissAkustikParametrar(
            inkludera_sidodiffraktion=True, inkludera_reflexer=False
        ),
    )
    res_utan_sido = kor_skiss(
        scen_hus,
        vag,
        fasad_mottagare=mott,
        inkluderar_raster=False,
        anvand_cache=False,
        parametrar=SkissAkustikParametrar(
            inkludera_sidodiffraktion=False, inkludera_reflexer=False
        ),
    )
    assert res_med_sido.fasadresultat[0].laeq_dba > res_utan_sido.fasadresultat[0].laeq_dba + 1.0
    # Vertikal takskärmdämpning > 18 dB bakom ett 15 m högt hus
    assert res_med_sido.fasadresultat[0].skarmdampning_db > 18.0

    # Skärm före/efter ger negativt ΔL (> 5 dB dämpning)
    scen_fore = _plan_scen(nx=40, ny=40, cell_m=5.0, markslag_kod=1)
    skarm = Byggnad(
        id="skarm",
        e_m=np.array([40.0, 160.0, 160.0, 40.0]),
        n_m=np.array([80.0, 80.0, 81.0, 81.0]),
        tak_rh2000_m=4.0,
    )
    scen_efter = _plan_scen(nx=40, ny=40, cell_m=5.0, markslag_kod=1, byggnader=(skarm,))
    r_f = kor_skiss(
        scen_fore, vag, fasad_mottagare=mott, inkluderar_raster=False, anvand_cache=False
    )
    r_e = kor_skiss(
        scen_efter, vag, fasad_mottagare=mott, inkluderar_raster=False, anvand_cache=False
    )
    assert r_e.fasadresultat[0].laeq_dba < r_f.fasadresultat[0].laeq_dba - 5.0


def test_osaker_markslag_icke_dominerande_vag_oberoende_av_id_ordning() -> None:
    """OSAKER_MARKSLAG ska sättas även när icke-dominerande väg (högre/lägre id) korsar kod 0."""
    rensa_operator_cache()
    # Väg på sydsidan (y=30) har hög ÅDT över känd mark (kod 1); väg på nordsidan (y=170)
    # har lägre ÅDT men passerar okänt markslag (kod 0) mitt på rad 34 (y=170..175).
    ms = np.ones((40, 40), dtype=np.uint8)
    ms[4:7, 15:25] = 0  # n in [165, 180], e in [75, 125]
    scen = Bullerscen(
        terrang_rh2000_m=np.zeros((40, 40), dtype=np.float64),
        markslag=ms,
        e_min_m=0.0,
        n_max_m=200.0,
        cell_m=5.0,
    )
    mott = [Mottagare(id=1, e_m=100.0, n_m=50.0, hojd_over_mark_m=2.0)]

    for dom_id, okant_id in (("a_dom", "z_okant"), ("z_dom", "a_okant")):
        vag = [
            {
                "id": dom_id,
                "koordinater": [[80.0, 30.0], [120.0, 30.0]],
                "adt_fordon_dygn": 20_000.0,
                "hastighet_km_h": 50.0,
                "andel_tung_pct": 10.0,
            },
            {
                "id": okant_id,
                "koordinater": [[95.0, 170.0], [105.0, 170.0]],
                "adt_fordon_dygn": 100.0,
                "hastighet_km_h": 50.0,
                "andel_tung_pct": 0.0,
            },
        ]
        res = kor_skiss(
            scen, vag, fasad_mottagare=mott, inkluderar_raster=False, anvand_cache=False
        )
        fp = res.fasadresultat[0]
        assert fp.okant_markslag is True
        assert (fp.flaggor & OSAKER_MARKSLAG) != 0


def test_uppdatera_lokalt_spegelreflex_ben_repro() -> None:
    """Blockerare längs spegelreflex-ben s->P (utanför r->s + 50 m) ska ge 0 dB avvikelse."""
    rensa_operator_cache()
    from buller.scen.bullerscen import Vag

    ms = np.ones((240, 240), dtype=np.uint8)
    vagg = Byggnad(
        id="vagg",
        e_m=np.array([-59.0, -49.0, -49.0, -59.0]),
        n_m=np.array([-100.0, -100.0, 500.0, 500.0]),
        tak_rh2000_m=30.0,
        reflektionsforlust_db=1.0,
    )
    blockerare = Byggnad(
        id="ny_block",
        e_m=np.array([-45.0, -35.0, -35.0, -45.0]),
        n_m=np.array([260.0, 260.0, 275.0, 275.0]),
        tak_rh2000_m=30.0,
    )
    scen0 = Bullerscen(
        terrang_rh2000_m=np.zeros((240, 240), dtype=np.float64),
        markslag=ms,
        e_min_m=-100.0,
        n_max_m=1100.0,
        cell_m=5.0,
        byggnader=(vagg,),
    )
    scen1 = Bullerscen(
        terrang_rh2000_m=scen0.terrang_rh2000_m,
        markslag=ms,
        e_min_m=-100.0,
        n_max_m=1100.0,
        cell_m=5.0,
        byggnader=(vagg, blockerare),
    )
    vag = [
        {
            "id": "v1",
            "koordinater": [[99.9, 1000.0], [100.1, 1000.0]],
            "adt_fordon_dygn": 5000.0,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 10.0,
        }
    ]
    vagar_obj = [Vag(id="v1", e_m=np.array([99.9, 100.1]), n_m=np.array([1000.0, 1000.0]))]
    mott = [Mottagare(id=1, e_m=0.0, n_m=0.0, hojd_over_mark_m=2.0)]

    op0, _ = bygg_overforingsoperator(scen0, mott, vagar_obj, anvand_cache=False)
    op_patch = op0.uppdatera_lokalt(scen1, (-45.0, 260.0, -35.0, 275.0))
    res_patch = kor_skiss(
        scen1, vag, fasad_mottagare=mott, inkluderar_raster=False, operator=op_patch
    )
    res_full = kor_skiss(
        scen1, vag, fasad_mottagare=mott, inkluderar_raster=False, anvand_cache=False
    )
    assert abs(res_patch.fasadresultat[0].laeq_dba - res_full.fasadresultat[0].laeq_dba) < 1.0e-12


def test_uppdatera_lokalt_omsl_med_liten_marginal_och_fasadnormal_hash() -> None:
    """uppdatera_lokalt(..., marginal_m=10.0) uppdaterar omsl för ny byggnad 35 m bort."""
    rensa_operator_cache()
    from buller.scen.bullerscen import Vag

    scen0 = _plan_scen(nx=40, ny=40, cell_m=5.0, markslag_kod=1)
    ny_hus = Byggnad(
        id="hus_35m",
        e_m=np.array([85.0, 115.0, 115.0, 85.0]),
        n_m=np.array([135.0, 135.0, 155.0, 155.0]),
        tak_rh2000_m=15.0,
    )
    scen1 = Bullerscen(
        terrang_rh2000_m=scen0.terrang_rh2000_m,
        markslag=scen0.markslag,
        e_min_m=scen0.e_min_m,
        n_max_m=scen0.n_max_m,
        cell_m=scen0.cell_m,
        byggnader=(ny_hus,),
    )
    vagar_obj = [Vag(id="v1", e_m=np.array([20.0, 180.0]), n_m=np.array([30.0, 30.0]))]
    mott = [Mottagare(id=1, e_m=100.0, n_m=100.0, hojd_over_mark_m=2.0, fasadnormal_deg=0.0)]

    op0, _ = bygg_overforingsoperator(scen0, mott, vagar_obj, anvand_cache=False)
    op_patch = op0.uppdatera_lokalt(scen1, (85.0, 135.0, 115.0, 155.0), marginal_m=10.0)
    op_full, _ = bygg_overforingsoperator(scen1, mott, vagar_obj, anvand_cache=False)
    assert np.array_equal(
        op_patch.mottagare_omslutande_riktningar, op_full.mottagare_omslutande_riktningar
    )
    assert int(op_patch.mottagare_omslutande_riktningar[0]) == 1

    # fasadnormal_deg ingår i geometri-hashen
    mott_rot = [
        Mottagare(id=1, e_m=100.0, n_m=100.0, hojd_over_mark_m=2.0, fasadnormal_deg=45.0)
    ]
    op_rot, cache_traff = bygg_overforingsoperator(scen1, mott_rot, vagar_obj, anvand_cache=True)
    assert cache_traff is False
    assert op_rot.geometri_hash != op_full.geometri_hash


def test_autoupplosningstak_tatt_raster() -> None:
    """raster_cell_m=None begränsar antalet rasterceller till <= 400 även på 1 m-raster."""
    rensa_operator_cache()
    scen = _plan_scen(nx=200, ny=200, cell_m=1.0, markslag_kod=1)
    vag = [
        {
            "koordinater": [[20.0, 50.0], [180.0, 50.0]],
            "adt_fordon_dygn": 4000.0,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 10.0,
        }
    ]
    res = kor_skiss(scen, vag, raster_cell_m=None, anvand_cache=False)
    assert res.ekvivalent_ljudniva_dba.size <= 400
    assert res.cell_m >= 10.0


