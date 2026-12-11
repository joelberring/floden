# Copyright (C) Floden-projektet. Licens: GPL-3.0-or-later.
"""Enhetstester för växel (``buller.vaxel``) och Nord2000-snabbläget."""

from __future__ import annotations

import math

import numpy as np
import pytest

from buller.akustik.band import a_vagning_db
from buller.emission.modell import Trafikflode, Vagemission
from buller.nord2000.snabblage import (
    NORD2000_KONFORM,
    aggregera_emission_oktav_db,
    berakna_punkter_nord2000,
)
from buller.scen.bullerscen import Bullerscen, Vag
from buller.scen.kallsegment import kallsegment_fran_vagar
from buller.typer import Byggnad, Mottagare, Vader
from buller.vaxel import (
    LANG_MJUK_MARK,
    NARA_RIKTVARDE,
    SKUGGZONSKANT,
    SLUTEN_GARD,
    SkissFasadResultat,
    berakna_riskflaggor,
    generera_utvarderingspunkter,
    jamfor_skuggzon_med_refraktiv_bifurkation,
    valj_kritiska_punkter,
)


def _gor_punkt(
    pid: str,
    *,
    laeq: float = 55.0,
    lmin: float = 52.0,
    lmax: float = 58.0,
    skugg_marg: float | None = None,
    skarm_db: float = 0.0,
    omsl: int = 0,
    dom_r: float | None = 30.0,
    dom_g: float | None = 0.1,
) -> SkissFasadResultat:
    return SkissFasadResultat(
        fasadpunkt_id=pid,
        byggnad_id="b1",
        vaning=1,
        e_m=100.0,
        n_m=100.0,
        hojd_over_mark_m=4.0,
        fasadnormal_deg=0.0,
        ar_k11=True,
        laeq_dba=laeq,
        ljudniva_min_dba=lmin,
        ljudniva_max_dba=lmax,
        flaggor=0,
        topp_kallor=(),
        min_skuggzonsmarginal_m=skugg_marg,
        skarmdampning_db=skarm_db,
        antal_omslutande_riktningar=omsl,
        dominant_kalla_avstand_m=dom_r,
        dominant_kalla_g=dom_g,
    )


def test_alla_fyra_bitmaskflaggor() -> None:
    """Verifierar exakta villkor för alla 4 bitar i uint8-bitmasken."""
    # Bit 0: NARA_RIKTVARDE ([lmin, lmax] överlappar [limit - 4, limit + 4])
    p_nara = _gor_punkt("p_nara", laeq=54.0, lmin=51.0, lmax=56.0)
    assert berakna_riskflaggor(p_nara, riktvarden_db=(55.0, 60.0)) == NARA_RIKTVARDE

    p_sakert_lag = _gor_punkt("p_lag", laeq=45.0, lmin=43.0, lmax=48.0)
    assert berakna_riskflaggor(p_sakert_lag, riktvarden_db=(55.0, 60.0)) == 0

    p_sakert_hog = _gor_punkt("p_hog", laeq=68.0, lmin=65.0, lmax=71.0)
    assert berakna_riskflaggor(p_sakert_hog, riktvarden_db=(55.0, 60.0)) == 0

    # Bit 1: SKUGGZONSKANT (|marginal| <= 1.0 m)
    p_skugg = _gor_punkt("p_skugg", laeq=45.0, lmin=43.0, lmax=48.0, skugg_marg=-0.8)
    assert berakna_riskflaggor(p_skugg) == SKUGGZONSKANT
    p_ej_skugg = _gor_punkt("p_ej_skugg", laeq=45.0, lmin=43.0, lmax=48.0, skugg_marg=1.2)
    assert berakna_riskflaggor(p_ej_skugg) == 0

    # Bit 2: SLUTEN_GARD (> 18 dB eller >= 3 omslutande riktningar)
    p_gard_db = _gor_punkt("p_gard1", laeq=45.0, lmin=43.0, lmax=48.0, skarm_db=19.0)
    assert berakna_riskflaggor(p_gard_db) == SLUTEN_GARD
    p_gard_omsl = _gor_punkt("p_gard2", laeq=45.0, lmin=43.0, lmax=48.0, omsl=3)
    assert berakna_riskflaggor(p_gard_omsl) == SLUTEN_GARD

    # Bit 3: LANG_MJUK_MARK (R > 150 m och G > 0.5)
    p_lang = _gor_punkt("p_lang", laeq=45.0, lmin=43.0, lmax=48.0, dom_r=180.0, dom_g=0.7)
    assert berakna_riskflaggor(p_lang) == LANG_MJUK_MARK


def test_valj_kritiska_punkter_prioritet_och_tak() -> None:
    """Deterministisk prioritet, permutationsinvarians och avklippning vid max_punkter."""
    p_t1 = _gor_punkt("id_tier1", laeq=55.0, lmin=53.0, lmax=57.0, skugg_marg=0.4)
    p_t1_b = _gor_punkt("id_tier1_gard", laeq=59.5, lmin=57.0, lmax=62.0, omsl=3)
    p_t2 = _gor_punkt("id_tier2", laeq=55.2, lmin=53.0, lmax=58.0)
    p_t3 = _gor_punkt("id_tier3", laeq=42.0, lmin=40.0, lmax=45.0, dom_r=200.0, dom_g=0.9)
    p_none = _gor_punkt("id_unflagged", laeq=42.0, lmin=40.0, lmax=45.0)

    lista_a = [p_none, p_t3, p_t2, p_t1_b, p_t1]
    lista_b = [p_t1, p_t2, p_none, p_t1_b, p_t3]

    urval_a = valj_kritiska_punkter(lista_a, max_punkter=500)
    urval_b = valj_kritiska_punkter(lista_b, max_punkter=500)

    assert urval_a.valda_ids == urval_b.valda_ids
    assert urval_a.antal_flaggade == 4
    assert urval_a.avklippt is False
    assert urval_a.antal_overblivna == 0
    # Tier 1 före Tier 2 före Tier 3; p_none exkluderad
    assert set(urval_a.valda_ids[:2]) == {"id_tier1", "id_tier1_gard"}
    assert urval_a.valda_ids[2] == "id_tier2"
    assert urval_a.valda_ids[3] == "id_tier3"
    assert "id_unflagged" not in urval_a.valda_ids

    urval_cap = valj_kritiska_punkter(lista_a, max_punkter=2)
    assert len(urval_cap.valda) == 2
    assert urval_cap.avklippt is True
    assert urval_cap.antal_overblivna == 2
    assert set(urval_cap.valda_ids) == {"id_tier1", "id_tier1_gard"}


def test_utvarderingspunkter_k11_och_fallback() -> None:
    """Primärt K11-punkter; fallback skapar fasad (2 m ut / 5 m / 4 m) + gård (1,5 m)."""
    # Kvarter med innergård som hål
    b_ring = Byggnad(
        id="block",
        e_m=np.array([40.0, 80.0, 80.0, 40.0]),
        n_m=np.array([40.0, 40.0, 80.0, 80.0]),
        tak_rh2000_m=12.0,
    )
    scen = Bullerscen(
        terrang_rh2000_m=np.zeros((24, 24), dtype=np.float64),
        markslag=np.ones((24, 24), dtype=np.uint8),
        e_min_m=0.0,
        n_max_m=120.0,
        cell_m=5.0,
        byggnader=(b_ring,),
    )
    utv_fb = generera_utvarderingspunkter(scen)
    assert utv_fb.kalla_typ == "fallback"
    fasad_pts = [m for m in utv_fb.mottagare if m.byggnad_id is not None]
    gard_pts = [m for m in utv_fb.mottagare if m.byggnad_id is None]
    assert len(fasad_pts) == 4 * 8  # 4 väggar * 40 m / 5 m = 32 punkter
    assert all(m.hojd_over_mark_m == pytest.approx(4.0) for m in fasad_pts)
    # 2 m utanför fasaden (exempelvis väggen på n=40 -> n=38)
    assert any(abs(m.n_m - 38.0) < 1e-6 for m in fasad_pts)
    assert len(gard_pts) > 0
    assert all(m.hojd_over_mark_m == pytest.approx(1.5) for m in gard_pts)

    # K11-primär
    class _MockK11:
        fasadpunkt_id = np.array(["fp:1", "fp:2"])
        byggnad_id = np.array(["block", "block"])
        vaning = np.array([1, 2], dtype=np.int32)
        e_m = np.array([60.0, 60.0])
        n_m = np.array([40.0, 40.0])
        hojd_over_mark_m = np.array([1.5, 4.5])
        normal_azimut_grader = np.array([180.0, 180.0])
        normal_e = np.array([0.0, 0.0])
        normal_n = np.array([-1.0, -1.0])

        def __len__(self) -> int:
            return 2

    utv_k11 = generera_utvarderingspunkter(scen, k11_fasadpunkter=_MockK11())
    assert utv_k11.kalla_typ == "k11"
    assert len(utv_k11.mottagare) == 2
    assert all(utv_k11.ar_k11.values())


def test_snabblage_oktav_och_full_nord2000() -> None:
    """Oktav-snabbläget summerar 25–40 Hz in i 63 Hz och matchar full Nord2000 nära."""
    em = Vagemission()
    aw = a_vagning_db()
    lw = em.ljudeffekt_db(
        [Trafikflode(1, 5000.0, 50.0), Trafikflode(3, 500.0, 50.0)],
        20.0,
        86_400.0,
    )
    w_okt = aggregera_emission_oktav_db(lw, aw)
    assert w_okt.shape == (3, 8)
    # Summa A-vägd oktavenergi == summa A-vägd tersbandsenergi
    e27 = float(np.sum(np.where(np.isfinite(lw + aw), 10.0 ** ((lw + aw) / 10.0), 0.0)))
    e8 = float(np.sum(np.where(np.isfinite(w_okt), 10.0 ** (w_okt / 10.0), 0.0)))
    assert abs(10.0 * math.log10(e8) - 10.0 * math.log10(e27)) < 1.0e-12

    scen = Bullerscen(
        terrang_rh2000_m=np.zeros((20, 20), dtype=np.float64),
        markslag=np.full((20, 20), 4, dtype=np.uint8),
        e_min_m=0.0,
        n_max_m=200.0,
        cell_m=10.0,
    )
    vag = Vag(id="gata", e_m=np.array([20.0, 180.0]), n_m=np.array([40.0, 40.0]))
    kallor = kallsegment_fran_vagar([vag], max_langd_m=20.0, delkallhojder_m=em.delkallhojder_m)
    lw_all = np.vstack([lw for _ in range(len(kallor) // 3)])
    mott = [
        Mottagare(id=1, e_m=100.0, n_m=70.0, hojd_over_mark_m=2.0),
        Mottagare(id=2, e_m=100.0, n_m=120.0, hojd_over_mark_m=4.0),
    ]
    res_full = berakna_punkter_nord2000(
        scen, mott, kallor, lw_all, lage="full", reflexordning=0, steg_m=10.0
    )
    res_okt = berakna_punkter_nord2000(
        scen,
        mott,
        kallor,
        lw_all,
        lage="oktav",
        vaderklasser=(
            Vader(temperatur_c=10.0, relativ_fuktighet_procent=70.0, vikt=0.5),
            Vader(temperatur_c=10.0, relativ_fuktighet_procent=70.0, vikt=0.5),
        ),
        reflexordning=0,
        steg_m=10.0,
    )
    assert res_full.nord2000_konform is NORD2000_KONFORM is False
    assert res_okt.nord2000_konform is NORD2000_KONFORM is False
    assert np.all(np.abs(res_okt.niva_a_db - res_full.niva_a_db) < 0.8)

    # Synkning med optimering.detektera_akustiska_bifurkationer (d=350 m -> g_krit ≈ -0.036 s^-1)
    pt = _gor_punkt("p_bif", skugg_marg=0.5, dom_r=350.0, dom_g=0.8)
    sam = jamfor_skuggzon_med_refraktiv_bifurkation([pt])
    assert sam[0][1] is True
    assert sam[0][2] is not None and sam[0][2].skuggzon_bifurkation is True

    # Rust- och Python-snabbläge ska överensstämma inom 0.3 dB
    res_rust = berakna_punkter_nord2000(
        scen,
        mott,
        kallor,
        lw_all,
        lage="oktav",
        reflexordning=0,
        steg_m=10.0,
        felgrans_db=0.05,
        anvand_rust=True,
        tradar=1,
    )
    res_py = berakna_punkter_nord2000(
        scen,
        mott,
        kallor,
        lw_all,
        lage="oktav",
        reflexordning=0,
        steg_m=10.0,
        anvand_rust=False,
    )
    assert np.all(np.abs(res_rust.niva_a_db - res_py.niva_a_db) < 0.3)
