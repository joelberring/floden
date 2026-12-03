"""Tier 2 E2E-tester för Milstolpe M2 (F4 `param_lapp`) — gränsvärden, hörnfall och felhantering."""

from __future__ import annotations

import numpy as np
import pytest
from shapely.geometry import Polygon

from lapp.tillampa import tillampa_lapp
from surrogat import (
    ByggbarhetsVillkor,
    GeometriSpec,
    MotorIndata,
    ParameterSpec,
    ParametriseradMall,
    SurrogatFel,
    berakna_punkt_sha256,
    bygg_lapp_och_regn,
    validera_byggbarhet,
)

pytestmark = [
    pytest.mark.tier2,
    pytest.mark.target_milestone("m2"),
    pytest.mark.feature("f4"),
]


def _rektangel(e0: float, n0: float, e1: float, n1: float) -> tuple[tuple[float, float], ...]:
    return ((e0, n0), (e1, n0), (e1, n1), (e0, n1))


def test_f4_validera_byggbarhet_icke_kortslutande_samlar_alla_fel_och_bygg_lapp_avvisar() -> None:
    """`validera_byggbarhet` samlar saknade, ogiltiga, gränsfel och okända fält samtidigt."""
    poly = _rektangel(150002.0, 6576002.0, 150006.0, 6576006.0)
    mall = ParametriseradMall(
        mall_id="multi_fel",
        bas_recept_sha256="a" * 64,
        parametrar=(
            ParameterSpec("saknad", "m", 0.0, 1.0, "vall_hojd_m"),
            ParameterSpec("nan_v", "m", 0.0, 1.0, "magasin_djup_m"),
            ParameterSpec("bool_v", "andel", 0.0, 1.0, "hardgjord_andel"),
            ParameterSpec("utanfor", "m", -0.5, 0.5, "hojdyta_delta_m"),
        ),
        geometrier={
            "saknad": poly,
            "nan_v": poly,
            "bool_v": poly,
            "utanfor": poly,
        },
    )

    punkt_multi = {
        "nan_v": float("nan"),
        "bool_v": True,
        "utanfor": 1.2,
        "extra_okand": 0.5,
    }
    ok, orsaker = validera_byggbarhet(mall, punkt_multi)  # type: ignore[arg-type]
    assert ok is False
    # 1 saknad + 1 nan + 1 bool + 1 utanför + 1 okänd = 5 fel utan kortslutning
    assert len(orsaker) == 5

    with pytest.raises(SurrogatFel):
        bygg_lapp_och_regn(mall, punkt_multi)  # type: ignore[arg-type]

    # När alla värden är ändliga tal samlas både intervallfel och villkorsfel samtidigt
    mall_villkor = ParametriseradMall(
        mall_id="villkor_multi",
        bas_recept_sha256="a" * 64,
        parametrar=(
            ParameterSpec("x", "m", 0.0, 1.0, "vall_hojd_m"),
            ParameterSpec("y", "m", 0.0, 1.0, "magasin_djup_m"),
        ),
        villkor=(
            ByggbarhetsVillkor(
                namn="summa",
                beskrivning="x + y <= 1.0",
                koefficienter={"x": 1.0, "y": 1.0},
                max_summa=1.0,
            ),
        ),
        geometrier={"x": poly, "y": poly},
    )
    ok_v, orsaker_v = validera_byggbarhet(mall_villkor, {"x": 1.5, "y": 0.2})
    assert ok_v is False
    assert len(orsaker_v) == 2

    with pytest.raises(SurrogatFel):
        validera_byggbarhet("inte_en_mall", {"x": 0.1})  # type: ignore[arg-type]
    with pytest.raises(SurrogatFel):
        validera_byggbarhet(mall_villkor, ["inte", "en", "mapping"])  # type: ignore[arg-type]


def test_f4_linjart_villkor_och_diskreta_nivaer_exakta_gransvarden() -> None:
    """Linjärt bivillkor och diskreta nivåer (`abs_tol=1e-9`) testas vid exakta gränser."""
    poly = _rektangel(150002.0, 6576002.0, 150006.0, 6576006.0)
    mall = ParametriseradMall(
        mall_id="grans_mall",
        bas_recept_sha256="b" * 64,
        parametrar=(
            ParameterSpec("a", "m", 0.0, 1.0, "vall_hojd_m", nivaer=(0.0, 0.2, 0.4, 0.8)),
            ParameterSpec("b", "m", 0.0, 1.0, "magasin_djup_m"),
        ),
        villkor=(
            ByggbarhetsVillkor(
                namn="linjar_grans",
                beskrivning="a + 2*b <= 1.0",
                koefficienter={"a": 1.0, "b": 2.0},
                max_summa=1.0,
            ),
        ),
        geometrier={"a": poly, "b": poly},
    )

    # Exakt på linjär gräns (0.4 + 2*0.3 == 1.0) och exakt på nivå 0.4
    assert validera_byggbarhet(mall, {"a": 0.4, "b": 0.3}) == (True, [])

    # Överskridning med 1e-6 fäller linjärt villkor
    ok_over, orsaker_over = validera_byggbarhet(mall, {"a": 0.4, "b": 0.3 + 1e-6})
    assert ok_over is False
    assert any("linjar_grans" in msg for msg in orsaker_over)
    with pytest.raises(SurrogatFel):
        bygg_lapp_och_regn(mall, {"a": 0.4, "b": 0.3 + 1e-6})

    # Diskret nivåtolerans abs_tol=1e-9: 5e-10 inom tolerans, 2e-8 avvisas
    assert validera_byggbarhet(mall, {"a": 0.2 + 5e-10, "b": 0.1}) == (True, [])
    ok_niva, orsaker_niva = validera_byggbarhet(mall, {"a": 0.2 + 2e-8, "b": 0.1})
    assert ok_niva is False
    assert len(orsaker_niva) == 1
    with pytest.raises(SurrogatFel):
        bygg_lapp_och_regn(mall, {"a": 0.2 + 2e-8, "b": 0.1})


def test_f4_geometrispec_och_parametriserad_mall_valideringsavvisanden() -> None:
    """Ogiltiga `GeometriSpec`-former, släntkonflikter och rollgränser ger `SurrogatFel`."""
    # Degenererad, självkorsande eller för kort polygon
    with pytest.raises(SurrogatFel):
        GeometriSpec(polygon=((0.0, 0.0), (1.0, 0.0)))
    with pytest.raises(SurrogatFel):
        GeometriSpec(polygon=((0.0, 0.0), (2.0, 0.0), (4.0, 0.0)))
    with pytest.raises(SurrogatFel):
        GeometriSpec(polygon=((0.0, 0.0), (4.0, 4.0), (4.0, 0.0), (0.0, 4.0)))

    # Ogiltig brytlinje (< 2 punkter eller längd 0)
    with pytest.raises(SurrogatFel):
        GeometriSpec(polygon=((0.0, 0.0),), typ="brytlinje")
    with pytest.raises(SurrogatFel):
        GeometriSpec(polygon=((1.0, 1.0), (1.0, 1.0)), typ="brytlinje")

    # Ömsesidigt uteslutande slant_forhallande/slant_bredd_m samt ogiltigt markslag/brytlinje
    giltig_poly = _rektangel(150002.0, 6576002.0, 150006.0, 6576006.0)
    with pytest.raises(SurrogatFel):
        GeometriSpec(polygon=giltig_poly, slant_forhallande=2.0, slant_bredd_m=1.5)
    with pytest.raises(SurrogatFel):
        GeometriSpec(polygon=giltig_poly, slant_markslag=3)
    with pytest.raises(SurrogatFel):
        GeometriSpec(polygon=giltig_poly, markslag=10)
    with pytest.raises(SurrogatFel):
        GeometriSpec(
            polygon=((150000.0, 6576000.0), (150010.0, 6576000.0)),
            typ="brytlinje",
            brytlinje_typ="okand_typ",
        )

    # Ogiltiga rollgränser i ParametriseradMall
    with pytest.raises(SurrogatFel):
        ParametriseradMall(
            mall_id="fel_hardgjord",
            bas_recept_sha256="c" * 64,
            parametrar=(ParameterSpec("h", "andel", 0.0, 1.2, "hardgjord_andel"),),
            geometrier={"h": giltig_poly},
        )
    with pytest.raises(SurrogatFel):
        ParametriseradMall(
            mall_id="fel_kf",
            bas_recept_sha256="c" * 64,
            parametrar=(ParameterSpec("kf", "-", 0.0, 1.4, "klimatfaktor"),),
        )
    with pytest.raises(SurrogatFel):
        ParametriseradMall(
            mall_id="fel_var",
            bas_recept_sha256="c" * 64,
            parametrar=(ParameterSpec("v", "min", 0.0, 60.0, "regn_varaktighet_min"),),
        )
    with pytest.raises(SurrogatFel):
        ParametriseradMall(
            mall_id="fel_mag",
            bas_recept_sha256="c" * 64,
            parametrar=(ParameterSpec("m", "m", -0.1, 0.5, "magasin_djup_m"),),
            geometrier={"m": giltig_poly},
        )
    with pytest.raises(SurrogatFel):
        ParametriseradMall(
            mall_id="fel_vall",
            bas_recept_sha256="c" * 64,
            parametrar=(ParameterSpec("v", "m", -0.1, 0.5, "vall_hojd_m"),),
            geometrier={"v": giltig_poly},
        )

    # Saknad spatial geometri och icke-polygon för magasin/hojdyta/hardgjord
    with pytest.raises(SurrogatFel):
        ParametriseradMall(
            mall_id="saknar_geom",
            bas_recept_sha256="c" * 64,
            parametrar=(ParameterSpec("m", "m", 0.0, 0.5, "magasin_djup_m"),),
            geometrier={},
        )
    bryt = GeometriSpec(
        polygon=((150002.0, 6576002.0), (150006.0, 6576002.0)),
        typ="brytlinje",
    )
    for roll in ("magasin_djup_m", "hojdyta_delta_m", "hardgjord_andel"):
        with pytest.raises(SurrogatFel):
            ParametriseradMall(
                mall_id=f"ej_poly_{roll}",
                bas_recept_sha256="c" * 64,
                parametrar=(ParameterSpec("p", "enhet", 0.0, 1.0, roll),),  # type: ignore[arg-type]
                geometrier={"p": bryt},
            )

    # Duplicerat parameternamn och dubbla regnparametrar
    with pytest.raises(SurrogatFel):
        ParametriseradMall(
            mall_id="dupl",
            bas_recept_sha256="c" * 64,
            parametrar=(
                ParameterSpec("p", "m", 0.0, 0.5, "vall_hojd_m"),
                ParameterSpec("p", "m", 0.0, 0.5, "magasin_djup_m"),
            ),
            geometrier={"p": giltig_poly},
        )
    with pytest.raises(SurrogatFel):
        ParametriseradMall(
            mall_id="tva_kf",
            bas_recept_sha256="c" * 64,
            parametrar=(
                ParameterSpec("kf1", "-", 1.0, 1.4, "klimatfaktor"),
                ParameterSpec("kf2", "-", 1.0, 1.5, "klimatfaktor"),
            ),
        )


def test_f4_punkt_sha256_kanslighet_och_noll_delta_undertryckning(
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """`punkt_sha256` reagerar på `1e-6` och bas-SHA; noll-delta ger tom `andrad_mask`."""
    poly_a = _rektangel(150010.0, 6576010.0, 150014.0, 6576014.0)
    poly_b = _rektangel(150006.0, 6576006.0, 150010.0, 6576010.0)
    poly_c = _rektangel(150002.0, 6576010.0, 150005.0, 6576014.0)
    bas_sha_1 = "1" * 64
    bas_sha_2 = "2" * 64

    mall = ParametriseradMall(
        mall_id="noop_och_hash",
        bas_recept_sha256=bas_sha_1,
        parametrar=(
            ParameterSpec("delta", "m", -0.5, 0.5, "hojdyta_delta_m"),
            ParameterSpec("mag", "m", 0.0, 0.5, "magasin_djup_m"),
            ParameterSpec("vall", "m", 0.0, 0.5, "vall_hojd_m"),
        ),
        geometrier={
            "delta": GeometriSpec(polygon=poly_a, markslag=None, referens_niva_rh2000=None),
            "mag": GeometriSpec(polygon=poly_b, markslag=None, referens_niva_rh2000=None),
            "vall": GeometriSpec(polygon=poly_c),
        },
    )

    p0 = {"delta": 0.0, "mag": 0.0, "vall": 0.0}
    p_eps = {"delta": 1e-6, "mag": 0.0, "vall": 0.0}
    sha_0 = berakna_punkt_sha256(mall, p0)
    sha_eps = berakna_punkt_sha256(mall, p_eps)
    sha_bas2 = berakna_punkt_sha256(mall, p0, bas_recept_sha256=bas_sha_2)

    assert sha_0 != sha_eps
    assert sha_0 != sha_bas2

    # Noll-delta undertrycker alla operationer och håller till.andrad_mask helt False
    lapp_noop, _ = bygg_lapp_och_regn(mall, p0, bas_sha_1)
    assert lapp_noop.hojdytor == ()
    assert lapp_noop.magasin == ()
    assert lapp_noop.brytlinjer_nya == ()
    assert lapp_noop.operationer == ()

    till_noop = tillampa_lapp(
        syntetisk_motor_indata.mark_z,
        syntetisk_motor_indata.osakerhet_z,
        syntetisk_motor_indata.markslag,
        syntetisk_motor_indata.geo,
        lapp_noop,
        bas_recept_sha256=bas_sha_1,
    )
    assert not bool(np.any(till_noop.andrad_mask))

    # Med angiven referens_niva_rh2000 ska delta=0.0 fortfarande generera HojdYta
    mall_ref = ParametriseradMall(
        mall_id="ref_niva",
        bas_recept_sha256=bas_sha_1,
        parametrar=(ParameterSpec("delta", "m", -0.5, 0.5, "hojdyta_delta_m"),),
        geometrier={"delta": GeometriSpec(polygon=poly_a, referens_niva_rh2000=12.0)},
    )
    lapp_ref, _ = bygg_lapp_och_regn(mall_ref, {"delta": 0.0}, bas_sha_1)
    assert len(lapp_ref.hojdytor) == 1
    assert lapp_ref.hojdytor[0].hojd_rh2000 == pytest.approx(12.0)


def test_f4_hardgjord_andel_extremer_och_dahlstrom_varaktighetsgranser() -> None:
    """`hardgjord_andel` (0.0, 1.0, L-polygon) och Dahlström (2010) gränser `[5.0, 1440.0]` min."""
    l_polygon = (
        (150000.0, 6576000.0),
        (150008.0, 6576000.0),
        (150008.0, 6576004.0),
        (150004.0, 6576004.0),
        (150004.0, 6576008.0),
        (150000.0, 6576008.0),
    )
    total_area = Polygon(l_polygon).area  # 48 m^2

    mall_hard = ParametriseradMall(
        mall_id="hard_extrem",
        bas_recept_sha256="d" * 64,
        parametrar=(ParameterSpec("andel", "andel", 0.0, 1.0, "hardgjord_andel"),),
        geometrier={"andel": GeometriSpec(polygon=l_polygon, markslag=1, markslag_genomslapplig=4)},
    )

    lapp_0, _ = bygg_lapp_och_regn(mall_hard, {"andel": 0.0})
    assert len(lapp_0.markslag_andringar) == 1
    assert lapp_0.markslag_andringar[0].markslag == 4

    lapp_1, _ = bygg_lapp_och_regn(mall_hard, {"andel": 1.0})
    assert len(lapp_1.markslag_andringar) == 1
    assert lapp_1.markslag_andringar[0].markslag == 1

    lapp_halv, _ = bygg_lapp_och_regn(mall_hard, {"andel": 0.5})
    area_perm = sum(
        Polygon(ms.polygon).area for ms in lapp_halv.markslag_andringar if ms.markslag == 4
    )
    area_hard = sum(
        Polygon(ms.polygon).area for ms in lapp_halv.markslag_andringar if ms.markslag == 1
    )
    assert area_perm == pytest.approx(0.5 * total_area, rel=1e-6)
    assert area_hard == pytest.approx(0.5 * total_area, rel=1e-6)

    # Dahlström (2010) varaktighetsgräns [5.0, 1440.0] min
    mall_idf = ParametriseradMall(
        mall_id="idf_grans",
        bas_recept_sha256="e" * 64,
        parametrar=(ParameterSpec("dur", "min", 1.0, 2000.0, "regn_varaktighet_min"),),
        aterkomsttid_ar=100.0,
    )
    _, r_min = bygg_lapp_och_regn(mall_idf, {"dur": 5.0})
    _, r_max = bygg_lapp_och_regn(mall_idf, {"dur": 1440.0})
    assert r_min["regn_mm_h"] > r_max["regn_mm_h"] > 0.0

    for ogiltig_dur in (4.9, 1441.0):
        with pytest.raises(SurrogatFel):
            bygg_lapp_och_regn(mall_idf, {"dur": ogiltig_dur})
