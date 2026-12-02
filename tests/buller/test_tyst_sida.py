"""Enhetstester för `buller.tyst_sida` (Trafikbullerförordningen SFS 2015:216)."""

from __future__ import annotations

from buller.tyst_sida import FasadPunktNiva, punkt_ar_tyst_sida, sammanstall_tyst_sida


def test_punkt_ar_tyst_sida_exakta_granser() -> None:
    """Prövar exakta gränsvärden 55,0 dBA L_Aeq och 70,0 dBA L_AFmax samt None."""
    assert punkt_ar_tyst_sida(55.0, 70.0) is True
    assert punkt_ar_tyst_sida(55.0, None) is True
    assert punkt_ar_tyst_sida(55.0001, 65.0) is False
    assert punkt_ar_tyst_sida(52.0, 70.0001) is False
    assert punkt_ar_tyst_sida(None, 60.0) is False
    assert punkt_ar_tyst_sida(float("nan"), 60.0) is False


def test_sammanstall_tyst_sida_gransfall_och_vaningsaggregering() -> None:
    """Prövar 60 dBA-regel, avsaknad av tyst sida, None, enpunkt och byggnadsrollup."""
    punkter = [
        # Byggnad A, vån 1: exponerad > 60 men skyddad <= 55 och max <= 70 -> klarar via tyst sida.
        FasadPunktNiva("bA", 1, 66.2, 78.4),
        FasadPunktNiva("bA", 1, 55.0, 70.0),
        # Byggnad A, vån 2: exponerad > 60, skyddad <= 55 men max > 70 -> klarar INTE.
        FasadPunktNiva("bA", 2, 65.0, 79.0),
        FasadPunktNiva("bA", 2, 54.0, 70.1),
        # Byggnad B, vån 1: max <= 60,0 med L_AFmax > 70 -> klarar (tyst sida krävs ej).
        FasadPunktNiva("bB", 1, 60.0, 75.5),
        FasadPunktNiva("bB", 1, 57.0, 73.0),
        # Byggnad C, vån 1: en enda fasadpunkt > 60 -> ingen tyst sida, klarar ej.
        FasadPunktNiva("bC", 1, 60.1, 72.0),
        # Byggnad D, vån 1: 0 ÅDT (None) -> False och None.
        FasadPunktNiva("bD", 1, None, None),
    ]

    sam, tyst_map = sammanstall_tyst_sida(punkter)
    assert sam["antal_byggnad_vaningar"] == 5
    assert sam["antal_med_tyst_sida"] == 1
    assert sam["antal_klarar_2015_216"] == 2

    per_bv = {(r["byggnad_id"], r["vaning"]): r for r in sam["per_byggnad_vaning"]}
    assert per_bv[("bA", 1)]["har_tyst_sida"] is True
    assert per_bv[("bA", 1)]["klarar_2015_216"] is True
    assert per_bv[("bA", 2)]["har_tyst_sida"] is False
    assert per_bv[("bA", 2)]["klarar_2015_216"] is False
    assert per_bv[("bB", 1)]["har_tyst_sida"] is False
    assert per_bv[("bB", 1)]["klarar_2015_216"] is True
    assert per_bv[("bC", 1)]["antal_punkter"] == 1
    assert per_bv[("bC", 1)]["klarar_2015_216"] is False
    assert per_bv[("bD", 1)]["laeq_max_dba"] is None
    assert per_bv[("bD", 1)]["klarar_2015_216"] is False

    assert tyst_map[("bA", 1)] is True
    assert tyst_map[("bA", 2)] is False

    per_b = {r["byggnad_id"]: r for r in sam["per_byggnad"]}
    assert per_b["bA"]["antal_vaningar"] == 2
    assert per_b["bA"]["vaningar_med_tyst_sida"] == 1
    assert per_b["bA"]["klarar_alla_vaningar"] is False
    assert per_b["bA"]["laeq_min_dba"] == 54.0
    assert per_b["bA"]["laeq_max_dba"] == 66.2
    assert per_b["bA"]["lafmax_max_dba"] == 79.0
    assert per_b["bB"]["klarar_alla_vaningar"] is True


def test_sammanstall_tyst_sida_avrundar_fyra_decimaler_konsistent() -> None:
    """Direktanrop med 55,00004 / 70,00004 ger konsekvent 4-decimalsavrundning i flagga och min."""
    sam, tyst_map = sammanstall_tyst_sida(
        [
            FasadPunktNiva("b_avrund_ok", 1, 65.0, 75.0),
            FasadPunktNiva("b_avrund_ok", 1, 55.00004, 70.00004),
            FasadPunktNiva("b_avrund_ej", 1, 65.0, 75.0),
            FasadPunktNiva("b_avrund_ej", 1, 55.00006, 70.0),
        ]
    )
    per_bv = {(r["byggnad_id"], r["vaning"]): r for r in sam["per_byggnad_vaning"]}
    assert per_bv[("b_avrund_ok", 1)]["laeq_min_dba"] == 55.0
    assert per_bv[("b_avrund_ok", 1)]["lafmax_min_dba"] == 70.0
    assert per_bv[("b_avrund_ok", 1)]["har_tyst_sida"] is True
    assert per_bv[("b_avrund_ok", 1)]["klarar_2015_216"] is True
    assert tyst_map[("b_avrund_ok", 1)] is True

    assert per_bv[("b_avrund_ej", 1)]["laeq_min_dba"] == 55.0001
    assert per_bv[("b_avrund_ej", 1)]["har_tyst_sida"] is False
    assert per_bv[("b_avrund_ej", 1)]["klarar_2015_216"] is False
    assert tyst_map[("b_avrund_ej", 1)] is False
