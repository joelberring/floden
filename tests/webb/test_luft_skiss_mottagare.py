"""Luftskissens total räknas i en mottagarpunkt: en uppdelad gata räknas en gång.

Bakgrund: med koordinater från trafiklagret lades varje vägbits egen närhalt (oändlig linje
10 m bort) ihop, så att en gata uppdelad i åtta bitar gav åtta gånger halten (Masthuggskajen,
2026-12-16: NO₂ 62,7 µg/m³ i totalen mot 17–18 µg/m³ per bit på kartan).
"""

from __future__ import annotations

import math
from typing import Any

import pytest

from webb.gyf_utci import (
    _luft_skiss_mottagarpunkter,
    _luft_skiss_vinkelvikter,
    kor_luft_skiss_analys,
)

_VINDROS: dict[str, Any] = {
    "medelvind_m_s": 3.0,
    "sektorer": [{"namn": f"s{i}", "andel_pct": 6.25, "medelvind_m_s": 3.0} for i in range(16)],
}
_BAKGRUND: dict[str, float] = {
    "no2_arsmedel_ug_m3": 10.0,
    "pm10_arsmedel_ug_m3": 12.0,
    "pm10_p90_4_ug_m3": 20.0,
    "o3_arsmedel_ug_m3": 50.0,
}
_TRAFIK: dict[str, Any] = {"adt_fordon_dygn": 20000, "hastighet_km_h": 50.0, "andel_tung_pct": 7.0}


def _kor(vag: list[dict[str, Any]]) -> dict[str, Any]:
    return kor_luft_skiss_analys(
        None,
        {
            "vagsegment": vag,
            "anvand_skiss_schablon": True,
            "vindros": _VINDROS,
            "bakgrund": _BAKGRUND,
        },
    )


def _rak_gata(x0: float, x1: float, y: float, bitar: int, prefix: str) -> list[dict[str, Any]]:
    steg = (x1 - x0) / bitar
    return [
        {
            "id": f"{prefix}{i}",
            "koordinater": [[x0 + i * steg, y], [x0 + (i + 1) * steg, y]],
            **_TRAFIK,
        }
        for i in range(bitar)
    ]


def test_vinkelvikt_kant_svar() -> None:
    # Mottagare 10 m från mitten av en 20 m lång bit: vinkeln är 2·atan(1) = π/2 → vikt 0,5.
    ((vikt, d_min),) = _luft_skiss_vinkelvikter((0.0, 10.0), [[-10.0, 0.0], [10.0, 0.0]])
    assert vikt == pytest.approx(0.5)
    assert d_min == pytest.approx(10.0)
    # En lång rak väg delad i bitar: vikterna summerar till samma vinkel som den hela vägen.
    hel = _luft_skiss_vinkelvikter((0.0, 10.0), [[-1000.0, 0.0], [1000.0, 0.0]])
    delad = _luft_skiss_vinkelvikter((0.0, 10.0), [[-1000.0 + 250.0 * i, 0.0] for i in range(9)])
    assert sum(v for v, _ in delad) == pytest.approx(sum(v for v, _ in hel))
    assert sum(v for v, _ in hel) == pytest.approx(2.0 * math.atan(100.0) / math.pi)


def test_mottagarpunkter_pa_var_sida_om_mittpunkten() -> None:
    punkter = _luft_skiss_mottagarpunkter([[0.0, 0.0], [30.0, 0.0], [30.0, 10.0]], 10.0)
    # Längd 40 m, mittpunkt 20 m in på första delen (20, 0); normal (0, ±1).
    assert punkter == [(20.0, 10.0), (20.0, -10.0)]
    assert _luft_skiss_mottagarpunkter([[1.0, 1.0], [1.0, 1.0]], 10.0) == []


def test_uppdelad_gata_raknas_en_gang() -> None:
    hel = _kor(_rak_gata(0.0, 2000.0, 0.0, 1, "h"))
    delad = _kor(_rak_gata(0.0, 2000.0, 0.0, 8, "d"))
    nox_hel = hel["lokalt_tillskott"]["nox_arsmedel_ug_m3"]
    nox_delad = delad["lokalt_tillskott"]["nox_arsmedel_ug_m3"]
    # Den delade gatans mottagare ligger mitt för en bit i stället för mitt på gatan; vinkeln från
    # den hela 2 km-gatan skiljer bara i tredje decimalen.
    assert nox_delad == pytest.approx(nox_hel, rel=0.01)
    # Bidragen i den valda mottagaren summerar till totalen.
    assert sum(s["lokalt_tillskott_nox_arsmedel_ug_m3"] for s in delad["per_segment"]) == (
        pytest.approx(nox_delad, abs=0.01)
    )
    assert delad["mottagare"]["metod"] == "vinkelviktad_linjekalla"
    assert delad["totalt"]["no2_arsmedel_ug_m3"] == pytest.approx(
        hel["totalt"]["no2_arsmedel_ug_m3"], rel=0.01
    )


def test_lang_gata_med_koordinater_som_utan() -> None:
    med = _kor(_rak_gata(0.0, 2000.0, 0.0, 1, "m"))
    utan = _kor([{"id": "u", "langd_m": 2000.0, **_TRAFIK}])
    assert utan["mottagare"]["metod"] == "gemensam_mottagare"
    vikt = 2.0 * math.atan(100.0) / math.pi
    assert med["lokalt_tillskott"]["nox_arsmedel_ug_m3"] == pytest.approx(
        vikt * utan["lokalt_tillskott"]["nox_arsmedel_ug_m3"], rel=1e-3
    )


def test_tva_parallella_gator_adderas() -> None:
    en = _kor(_rak_gata(0.0, 2000.0, 0.0, 4, "a"))
    tva = _kor(_rak_gata(0.0, 2000.0, 0.0, 4, "a") + _rak_gata(0.0, 2000.0, 30.0, 4, "b"))
    nox_en = en["lokalt_tillskott"]["nox_arsmedel_ug_m3"]
    nox_tva = tva["lokalt_tillskott"]["nox_arsmedel_ug_m3"]
    # Mottagaren mellan gatorna (10 m och 20 m bort) får mer än från en gata, men mindre än två
    # gator på 10 m.
    assert nox_en < nox_tva < 2.0 * nox_en


def test_karta_visar_halten_vid_varje_bit() -> None:
    res = _kor(_rak_gata(0.0, 2000.0, 0.0, 8, "k"))
    for seg in res["per_segment"]:
        vid = seg["vid_segment"]
        assert vid["no2_arsmedel_ug_m3"] <= res["totalt"]["no2_arsmedel_ug_m3"] + 1e-9
    egenskaper = [f["properties"] for f in res["vektorlager"]["features"]]
    assert max(e["no2_arsmedel_ug_m3"] for e in egenskaper) == pytest.approx(
        res["totalt"]["no2_arsmedel_ug_m3"]
    )


def test_blandade_segment_varnar() -> None:
    res = _kor(_rak_gata(0.0, 500.0, 0.0, 1, "g") + [{"id": "x", "langd_m": 200.0, **_TRAFIK}])
    assert any("saknar koordinater" in v for v in res["varningar"])
