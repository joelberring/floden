"""Tier 1 E2E-tester för Milstolpe M2 (F4 `param_lapp`) — funktionstäckning (happy path)."""

from __future__ import annotations

import json

import numpy as np
import pytest

import surrogat
from gemensamt.regn import dahlstrom_2010_intensitet_mm_h
from lapp.kontrakt import KONTRAKT_K3, ProjektLapp
from lapp.tillampa import tillampa_lapp
from surrogat import (
    ByggbarhetsVillkor,
    DesignRum,
    GeometriSpec,
    MotorIndata,
    ParameterSpec,
    ParametriseradMall,
    berakna_punkt_sha256,
    bygg_lapp_och_regn,
    validera_byggbarhet,
)

pytestmark = [
    pytest.mark.tier1,
    pytest.mark.target_milestone("m2"),
    pytest.mark.feature("f4"),
]

_M2_EXPORTER: tuple[str, ...] = (
    "GeometriSpec",
    "GeometriTyp",
    "ParametriseradMall",
    "berakna_punkt_sha256",
    "bygg_lapp_och_regn",
    "validera_byggbarhet",
)

_FORVANTADE_REGN_NYCKLAR: frozenset[str] = frozenset(
    {
        "regn_mm",
        "klimatfaktor",
        "varaktighet_min",
        "varaktighet_s",
        "regn_mm_h",
        "regn_tid_slut_s",
        "slut_tid_s",
    }
)


def _rektangel(e0: float, n0: float, e1: float, n1: float) -> tuple[tuple[float, float], ...]:
    return ((e0, n0), (e1, n0), (e1, n1), (e0, n1))


def _skapa_komplett_mall(
    *,
    aterkomsttid_ar: float | None = None,
    efterrinning_s: float = 600.0,
) -> ParametriseradMall:
    bas_sha = "a" * 64
    parametrar = (
        ParameterSpec("hojdyta_delta_m", "m", -0.5, 0.5, "hojdyta_delta_m"),
        ParameterSpec("magasin_djup_m", "m", 0.0, 1.0, "magasin_djup_m"),
        ParameterSpec("vall_hojd_m", "m", 0.0, 0.8, "vall_hojd_m"),
        ParameterSpec("hardgjord_andel", "andel", 0.0, 1.0, "hardgjord_andel"),
        ParameterSpec("klimatfaktor", "-", 1.0, 1.5, "klimatfaktor", nivaer=(1.0, 1.25, 1.4, 1.5)),
        ParameterSpec("regn_varaktighet_min", "min", 10.0, 180.0, "regn_varaktighet_min"),
    )
    villkor = (
        ByggbarhetsVillkor(
            namn="budget_schakt_och_vall",
            beskrivning="magasin_djup_m + vall_hojd_m <= 1.2",
            koefficienter={"magasin_djup_m": 1.0, "vall_hojd_m": 1.0},
            max_summa=1.2,
        ),
        ByggbarhetsVillkor(
            namn="klimat_med_magasin",
            beskrivning="Om klimatfaktor >= 1.4 krävs magasin_djup_m >= 0.1",
            kontroll=lambda p: p["klimatfaktor"] < 1.4 or p["magasin_djup_m"] >= 0.1,
        ),
    )
    geometrier = {
        "hojdyta_delta_m": GeometriSpec(
            polygon=_rektangel(150010.0, 6576010.0, 150014.0, 6576014.0)
        ),
        "magasin_djup_m": GeometriSpec(
            polygon=_rektangel(150002.0, 6576005.0, 150005.0, 6576009.0),
            markslag=4,
        ),
        "vall_hojd_m": GeometriSpec(
            polygon=_rektangel(150002.0, 6576010.0, 150005.0, 6576014.0),
            markslag=3,
        ),
        "hardgjord_andel": GeometriSpec(
            polygon=_rektangel(150000.0, 6576000.0, 150008.0, 6576004.0),
            markslag=1,
            markslag_genomslapplig=4,
        ),
    }
    return ParametriseradMall(
        mall_id="m2_happy",
        bas_recept_sha256=bas_sha,
        parametrar=parametrar,
        villkor=villkor,
        geometrier=geometrier,
        bas_regn_mm=60.0,
        bas_klimatfaktor=1.0,
        bas_varaktighet_min=60.0,
        efterrinning_s=efterrinning_s,
        aterkomsttid_ar=aterkomsttid_ar,
    )


def test_f4_publikt_api_mall_geometrispec_hash_och_designrum_json() -> None:
    """`ParametriseradMall` & `GeometriSpec` uppfyller `DesignRum`, hash och JSON."""
    assert set(_M2_EXPORTER) <= set(surrogat.__all__)
    for namn in _M2_EXPORTER:
        assert hasattr(surrogat, namn)

    poly_spec = GeometriSpec(polygon=_rektangel(150002.0, 6576002.0, 150006.0, 6576006.0))
    bryt_spec = GeometriSpec(
        polygon=((150001.0, 6576010.0), (150009.0, 6576010.0)),
        typ="brytlinje",
        brytlinje_typ="mur",
    )
    assert poly_spec.area_m2 == pytest.approx(16.0)
    assert bryt_spec.area_m2 == 0.0

    spec_hojd = ParameterSpec("hojdyta_delta_m", "m", -0.5, 0.5, "hojdyta_delta_m", mal_id="yta_1")
    spec_vall = ParameterSpec("vall_hojd_m", "m", 0.0, 0.6, "vall_hojd_m")
    spec_auto = ParameterSpec("magasin_djup_m", "m", 0.0, 0.8, "magasin_djup_m")

    mall = ParametriseradMall(
        mall_id="designrum_test",
        bas_recept_sha256="b" * 64,
        parametrar=(spec_hojd, spec_vall, spec_auto),
        geometrier={
            "yta_1": poly_spec,
            "vall_hojd_m": bryt_spec,
            # Rå koordinatlista ska automatiskt konverteras till polygon-GeometriSpec
            "magasin_djup_m": _rektangel(150008.0, 6576008.0, 150012.0, 6576012.0),
        },
    )

    assert isinstance(mall, DesignRum)
    mall_hash = hash(mall)
    assert isinstance(mall_hash, int)
    assert mall.geometri_for(spec_hojd) == poly_spec
    assert mall.geometri_for(spec_vall) == bryt_spec
    assert mall.geometri_for(spec_auto).area_m2 == pytest.approx(16.0)

    data = mall.till_dict(inkludera_geometrier=True)
    assert data["kontrakt"] == "surrogat-designrum/v1"
    assert data["epsg"] == 3011
    assert data["mall_id"] == "designrum_test"
    assert data["bas_recept_sha256"] == "b" * 64
    assert len(data["parametrar"]) == 3
    assert "polygon" in data["geometrier"]["yta_1"]
    assert data["geometrier"]["vall_hojd_m"]["typ"] == "brytlinje"
    assert data["geometrier"]["vall_hojd_m"]["area_m2"] == 0.0
    json.dumps(data, ensure_ascii=False)

    data_utan_poly = mall.till_dict(inkludera_geometrier=False)
    assert "polygon" not in data_utan_poly["geometrier"]["yta_1"]
    assert data_utan_poly["geometrier"]["yta_1"]["area_m2"] == pytest.approx(16.0)
    json.dumps(data_utan_poly, ensure_ascii=False)


def test_f4_validera_byggbarhet_giltig_inre_punkt() -> None:
    """`validera_byggbarhet` returnerar `(True, [])` för en byggbar inre parameterpunkt."""
    mall = _skapa_komplett_mall()
    punkt = {
        "hojdyta_delta_m": np.float64(-0.15),
        "magasin_djup_m": 0.4,
        "vall_hojd_m": 0.3,
        "hardgjord_andel": 0.5,
        "klimatfaktor": 1.25,
        "regn_varaktighet_min": 45,
    }
    ok, orsaker = validera_byggbarhet(mall, punkt)
    assert ok is True
    assert orsaker == []


def test_f4_berakna_punkt_sha256_deterministisk_och_nyckelordningsinvariant() -> None:
    """`berakna_punkt_sha256` ger 64 hex-tecken och är invariant mot ordning och `-0.0`."""
    mall = _skapa_komplett_mall()
    punkt_a = {
        "hojdyta_delta_m": 0.0,
        "magasin_djup_m": 0.25,
        "vall_hojd_m": 0.0,
        "hardgjord_andel": 0.0,
        "klimatfaktor": 1.0,
        "regn_varaktighet_min": 60,
    }
    punkt_b = {
        "regn_varaktighet_min": 60.0,
        "klimatfaktor": 1,
        "hardgjord_andel": -0.0,
        "vall_hojd_m": -0.0,
        "magasin_djup_m": 0.25,
        "hojdyta_delta_m": -0.0,
    }

    sha_a = berakna_punkt_sha256(mall, punkt_a)
    sha_b = berakna_punkt_sha256(mall, punkt_b)

    assert len(sha_a) == 64
    assert set(sha_a) <= set("0123456789abcdef")
    assert sha_a == sha_b


def test_f4_bygg_lapp_och_regn_k3_roundtrip_och_tillampa_lapp_alla_spatiala_roller(
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """`bygg_lapp_och_regn` ger `K3/v1`-lapp och `tillampa_lapp` muterar aldrig basdata."""
    mall = _skapa_komplett_mall()
    bas_sha = mall.bas_recept_sha256
    punkt = {
        "hojdyta_delta_m": -0.20,
        "magasin_djup_m": 0.35,
        "vall_hojd_m": 0.25,
        "hardgjord_andel": 0.25,
        "klimatfaktor": 1.25,
        "regn_varaktighet_min": 30.0,
    }

    punkt_sha = berakna_punkt_sha256(mall, punkt, bas_sha)
    lapp, regn = bygg_lapp_och_regn(mall, punkt, bas_sha)

    assert isinstance(lapp, ProjektLapp)
    assert lapp.kontrakt == KONTRAKT_K3
    assert lapp.lapp_id == f"{mall.mall_id}_{punkt_sha[:16]}"
    assert lapp.bas_recept == (bas_sha,)
    assert len(lapp.hojdytor) == 2  # hojdyta_delta_m + polygon vall_hojd_m
    assert len(lapp.magasin) == 1
    assert len(lapp.markslag_andringar) == 2  # genomslapplig + hardgjord

    lapp_roundtrip = ProjektLapp.fran_dict(lapp.till_dict())
    assert lapp_roundtrip.lapp_sha256() == lapp.lapp_sha256()

    bas_z_kopia = syntetisk_motor_indata.mark_z.copy()
    bas_osak_kopia = syntetisk_motor_indata.osakerhet_z.copy()
    bas_slag_kopia = syntetisk_motor_indata.markslag.copy()

    till = tillampa_lapp(
        syntetisk_motor_indata.mark_z,
        syntetisk_motor_indata.osakerhet_z,
        syntetisk_motor_indata.markslag,
        syntetisk_motor_indata.geo,
        lapp,
        bas_recept_sha256=bas_sha,
    )

    # Baslinjearrayer får aldrig muteras
    assert np.array_equal(syntetisk_motor_indata.mark_z, bas_z_kopia)
    assert np.array_equal(syntetisk_motor_indata.osakerhet_z, bas_osak_kopia)
    assert np.array_equal(syntetisk_motor_indata.markslag, bas_slag_kopia)

    # hojdyta_delta_m (-0.20 m) på kolumner 10..13, rader 2..5
    assert np.allclose(till.mark_z[2:6, 10:14], bas_z_kopia[2:6, 10:14] - 0.20, atol=1e-5)

    # vall_hojd_m (+0.25 m) på kolumner 2..4, rader 2..5 och markslag=3
    assert np.allclose(till.mark_z[2:6, 2:5], bas_z_kopia[2:6, 2:5] + 0.25, atol=1e-5)
    assert np.all(till.markslag[2:6, 2:5] == 3)

    # magasin_djup_m (0.35 m) gräver ut magasinet (rader 7..10, kolumner 2..4) under tröskelkant
    assert float(np.max(till.mark_z[7:11, 2:5])) < float(np.min(bas_z_kopia[7:11, 2:5]))
    assert np.all(till.markslag[7:11, 2:5] == 4)

    # hardgjord_andel=0.25 längs ostlig bisektion av kolumner 0..7, rader 12..15:
    # västra 25 % (kol 0..1) hårdgjord (1), östra 75 % (kol 2..7) genomsläpplig (4)
    assert np.all(till.markslag[12:16, 0:2] == 1)
    assert np.all(till.markslag[12:16, 2:8] == 4)
    assert set(regn) == _FORVANTADE_REGN_NYCKLAR


def test_f4_bygg_lapp_och_regn_brytlinje_vall_skapar_lappbrytlinje() -> None:
    """`vall_hojd_m` med `typ='brytlinje'` genererar `LappBrytlinje` i `ProjektLapp`."""
    mall = ParametriseradMall(
        mall_id="bryt_mall",
        bas_recept_sha256="c" * 64,
        parametrar=(ParameterSpec("skyddsvall", "m", 0.0, 0.5, "vall_hojd_m"),),
        geometrier={
            "skyddsvall": GeometriSpec(
                polygon=((150002.0, 6576008.0), (150014.0, 6576008.0)),
                typ="brytlinje",
                brytlinje_typ="mur",
            )
        },
    )
    lapp, _ = bygg_lapp_och_regn(mall, {"skyddsvall": 0.35})
    assert len(lapp.brytlinjer_nya) == 1
    bryt = lapp.brytlinjer_nya[0]
    assert bryt.typ == "mur"
    assert bryt.hojd_m == pytest.approx(0.35)
    assert ProjektLapp.fran_dict(lapp.till_dict()).lapp_sha256() == lapp.lapp_sha256()


def test_f4_bygg_lapp_och_regn_regnskalning_standard_och_dahlstrom() -> None:
    """`regn_parametrar` returnerar exakta 7 flyttalsnycklar i både standard- och Dahlström-läge."""
    mall_std = _skapa_komplett_mall(aterkomsttid_ar=None, efterrinning_s=600.0)
    punkt = {
        "hojdyta_delta_m": 0.0,
        "magasin_djup_m": 0.2,
        "vall_hojd_m": 0.1,
        "hardgjord_andel": 0.5,
        "klimatfaktor": 1.25,
        "regn_varaktighet_min": 30.0,
    }
    _, regn_std = bygg_lapp_och_regn(mall_std, punkt)

    assert set(regn_std.keys()) == _FORVANTADE_REGN_NYCKLAR
    assert "aterkomsttid_ar" not in regn_std
    assert all(type(v) is float for v in regn_std.values())
    assert regn_std["regn_mm"] == pytest.approx(60.0 * 1.25, rel=1e-12)
    assert regn_std["klimatfaktor"] == pytest.approx(1.25)
    assert regn_std["varaktighet_min"] == pytest.approx(30.0)
    assert regn_std["varaktighet_s"] == pytest.approx(1800.0)
    assert regn_std["regn_mm_h"] == pytest.approx((60.0 * 1.25) / 0.5, rel=1e-12)
    assert regn_std["regn_tid_slut_s"] == pytest.approx(2400.0)
    assert regn_std["slut_tid_s"] == pytest.approx(2400.0)

    # Dahlström (2010) IDF-läge med aterkomsttid_ar=100.0
    mall_idf = _skapa_komplett_mall(aterkomsttid_ar=100.0, efterrinning_s=300.0)
    _, regn_idf = bygg_lapp_och_regn(mall_idf, punkt)

    forv_intens = dahlstrom_2010_intensitet_mm_h(30.0, 100.0, klimatfaktor=1.25)
    assert set(regn_idf.keys()) == _FORVANTADE_REGN_NYCKLAR
    assert "aterkomsttid_ar" not in regn_idf
    assert all(type(v) is float for v in regn_idf.values())
    assert regn_idf["regn_mm_h"] == pytest.approx(forv_intens, rel=1e-12)
    assert regn_idf["regn_mm"] == pytest.approx(forv_intens * 0.5, rel=1e-12)
    assert regn_idf["varaktighet_s"] == pytest.approx(1800.0)
    assert regn_idf["regn_tid_slut_s"] == pytest.approx(2100.0)
    assert regn_idf["slut_tid_s"] == pytest.approx(2100.0)
