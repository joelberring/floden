"""Etapp 4 (åtgärdsplanen 2026-12-03): förhandsgranskningens skattning, nekande och råd.

Fynd K5, T2, L6, G7. Talen i kommentarerna är uppmätta i `bench/forhandsgranskning`
(CPU-tid och toppminne i serverns barnprocessväg, 0,25 M celler, samma geometri som här):
sol 16 s / 327 MB, VSC 1,2 s / 245 MB. Före etapp 4 skattades de till 75 s / 443 MB och 36 s.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from karna import korplan as korplan_mod
from karna.analyslosare import hamta_losare
from karna.korplan import forhandsgranska, planera
from karna.resultatcache import ResultatCache
from karna.utredning import fraga_fran_dict
from tests.karna.test_e3_korplan_a9_a10 import _skapa_k1_v2_ruta

SOL = {
    "datum": ["2026-03-20", "2026-09-22"],
    "steg_min": 10,
    "azimutriktningar": 180,
    "cellstorlek_m": 1,
    "hojd_max_m": 60,
    "h_min_grader": 5,
}
"""Stockholms förval för sol (data/kommuner/stockholm.toml), som i mätfallet."""


def _plan(tmp_path: Path, bas: Path, losare: str, parametrar: dict[str, Any], **extra: Any) -> Any:
    analys: dict[str, Any] = {"id": "a", "losare": losare, "parametrar": parametrar, **extra}
    fraga = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": f"e4-{losare.replace('.', '-')}",
            "scenarier": {"bas": {"bas": str(bas)}},
            "analyser": [analys],
        },
        tmp_path,
    )
    return planera(fraga, ResultatCache(tmp_path / "cache"))


@pytest.fixture(scope="module")
def ruta_500(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """En K1 v2-ruta 500 × 500 m i 1 m (0,25 M celler), som mätfallets minsta storlek."""
    return _skapa_k1_v2_ruta(
        tmp_path_factory.mktemp("k1") / "mm_150000_6575000",
        x_min=150_000.0,
        y_min=6_575_000.0,
        n=500,
        dx=1.0,
    )


# --------------------------------------------------------------------------- 4.1 kalibrering


def test_vsc_godkanns_nar_den_ryms(tmp_path: Path, ruta_500: Path) -> None:
    """T2: VSC nekades på tid (skattat 36 s här, uppmätt 1,2 s)."""
    plan = _plan(tmp_path, ruta_500, "dagsljus.vsc_fasad", {"cellstorlek_m": 1})
    res = forhandsgranska(plan, ram_grans_mb=2200.0, tid_grans_s=10.0)
    assert res.godkand, res.hinder
    assert res.jobb[0].uppskattad_tid_s < 5.0


def test_sol_skattning_nara_uppmatt_och_hellre_over(tmp_path: Path, ruta_500: Path) -> None:
    """T2/G7: sol skattades till 75 s och 443 MB (uppmätt 16 s CPU och 327 MB)."""
    plan = _plan(tmp_path, ruta_500, "dagsljus.soltimmar_mark", SOL)
    res = forhandsgranska(plan, ram_grans_mb=400.0, tid_grans_s=60.0)
    assert res.godkand, res.hinder
    j = res.jobb[0]
    assert 16.1 <= j.uppskattad_tid_s <= 1.5 * 16.1
    assert 327.3 <= j.uppskattad_ram_mb <= 1.15 * 327.3
    assert j.skattning_osaker == ()


def test_sammanhangande_sol_med_tidsfonster_skattas_billigare(
    tmp_path: Path, ruta_500: Path
) -> None:
    """Solens riktningar räknas som lösaren gör: ett kortare tidsfönster ger färre riktningar."""
    hel = forhandsgranska(_plan(tmp_path, ruta_500, "dagsljus.soltimmar_mark", SOL))
    kort = forhandsgranska(
        _plan(
            tmp_path,
            ruta_500,
            "dagsljus.soltimmar_mark",
            {**SOL, "start_timme": 10, "slut_timme": 14},
        )
    )
    assert kort.jobb[0].uppskattad_tid_s < 0.6 * hel.jobb[0].uppskattad_tid_s
    assert kort.jobb[0].uppskattad_ram_mb < hel.jobb[0].uppskattad_ram_mb


def test_forberaknad_horisont_laser_hela_kuben(
    tmp_path: Path, ruta_500: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Med förberäknad horisont läses kuben för alla 180 riktningar (uppmätt 445 MB mot 327 MB
    kallt, 500 m), så minnet blir större fast tiden blir kortare."""
    kall = forhandsgranska(_plan(tmp_path, ruta_500, "dagsljus.soltimmar_mark", SOL)).jobb[0]
    monkeypatch.setattr(korplan_mod, "_har_forberaknad_horisont", lambda *_a, **_k: True)
    varm = forhandsgranska(_plan(tmp_path, ruta_500, "dagsljus.soltimmar_mark", SOL)).jobb[0]
    assert varm.uppskattad_tid_s < kall.uppskattad_tid_s / 3
    assert varm.uppskattad_ram_mb >= 444.6
    assert varm.uppskattad_ram_mb > kall.uppskattad_ram_mb


def test_celltaket_for_sankgrafen_ar_hinder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1: förhandsgranskningen godkände fall som sedan stoppades av celltaket."""
    bas = _skapa_k1_v2_ruta(tmp_path / "k1", n=40, dx=1.0)
    monkeypatch.setenv("FLODEN_MAX_SANKGRAF_CELLER", "1000")
    plan = _plan(
        tmp_path, bas, "vatten.statisk_fyllning", {"regn_mm": 50.0, "takvatten": False}
    )
    res = forhandsgranska(plan, ram_grans_mb=2200.0, tid_grans_s=300.0)
    assert not res.godkand
    assert any("celltak" in h and "FLODEN_MAX_SANKGRAF_CELLER" in h for h in res.hinder)
    monkeypatch.delenv("FLODEN_MAX_SANKGRAF_CELLER")
    assert forhandsgranska(plan, ram_grans_mb=2200.0, tid_grans_s=300.0).godkand


def test_celltaket_for_dagsljus_ar_hinder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bas = _skapa_k1_v2_ruta(tmp_path / "k1", n=40, dx=1.0)
    monkeypatch.setenv("FLODEN_MAX_DAGSLJUS_CELLER", "1000")
    plan = _plan(
        tmp_path, bas, "dagsljus.svf_mark", {"cellstorlek_m": 1.0, "azimutriktningar": 8}
    )
    res = forhandsgranska(plan, ram_grans_mb=2200.0, tid_grans_s=300.0)
    assert not res.godkand
    assert any("FLODEN_MAX_DAGSLJUS_CELLER" in h for h in res.hinder)


def test_osaker_skattning_varnar_i_stallet_for_att_neka(tmp_path: Path) -> None:
    """2D-lösaren är inte uppmätt: strax över gränsen blir en varning, långt över ett hinder."""
    bas = _skapa_k1_v2_ruta(tmp_path / "k1", n=120, dx=0.5)
    plan = _plan(
        tmp_path,
        bas,
        "vatten.2d",
        {"regn_mm": 60.0, "varaktighet_min": 60.0, "subgrid_faktor": 1, "takvatten": False},
    )
    tid = forhandsgranska(plan).jobb[0].uppskattad_tid_s
    strax = forhandsgranska(plan, ram_grans_mb=2200.0, tid_grans_s=0.8 * tid)
    assert strax.godkand, strax.hinder
    assert any("felmarginal" in v and "osäker" in v for v in strax.varningar)
    assert strax.jobb[0].skattning_osaker
    langt = forhandsgranska(plan, ram_grans_mb=2200.0, tid_grans_s=0.2 * tid)
    assert not langt.godkand


def test_kalibrerad_skattning_nekas_bara_utanfor_felmarginalen(
    tmp_path: Path, ruta_500: Path
) -> None:
    plan = _plan(tmp_path, ruta_500, "dagsljus.soltimmar_mark", SOL)
    tid = forhandsgranska(plan).jobb[0].uppskattad_tid_s
    nara = forhandsgranska(plan, tid_grans_s=tid / (0.5 * (1.0 + korplan_mod.OSAKERHET_TID)))
    assert nara.godkand and nara.varningar
    over = forhandsgranska(plan, tid_grans_s=0.9 * tid / korplan_mod.OSAKERHET_TID)
    assert not over.godkand


def test_luft_lbm_pa_en_kvadratkilometer_nekas(tmp_path: Path) -> None:
    """L6: 1 km² med dx 4 m skattades till 7,5 s och godkändes; LBM tar timmar på CPU."""
    bas = _skapa_k1_v2_ruta(tmp_path / "k1", n=250, dx=4.0)
    vader = tmp_path / "vader.csv"
    vader.write_text("tid,vindriktning_grad,vindhastighet_m_s\n2026-01-01T00:00,270,5\n", "utf-8")
    plan = _plan(
        tmp_path, bas, "luft.vindkomfort", {"dx_m": 4.0}, indata={"vader": str(vader)}
    )
    res = forhandsgranska(plan, ram_grans_mb=2200.0, tid_grans_s=300.0)
    assert not res.godkand, res.jobb[0].uppskattad_tid_s
    assert res.jobb[0].uppskattad_tid_s > 3 * 300.0
    assert res.jobb[0].skattning_osaker


# --------------------------------------------------------------------------- 4.2 råd


def test_rad_for_sol_ger_ett_tidsfonster_som_ryms(tmp_path: Path, ruta_500: Path) -> None:
    """K5: rådet nämnde cellstorlek_m och azimutriktningar, som webben inte kan ändra."""
    plan = _plan(tmp_path, ruta_500, "dagsljus.soltimmar_mark", SOL)
    res = forhandsgranska(plan, ram_grans_mb=2200.0, tid_grans_s=6.0)
    assert not res.godkand
    rad = " ".join(res.atgarder)
    m = re.search(r"med (\d+)–(\d+) skattas (\d+) s och (\d+) MB", rad)
    assert m is not None, rad
    assert int(m.group(3)) <= 6
    # Inställningarna som rådet nämner finns i webben och i frågan.
    from webb.kartverktyg import _SOL_NYCKLAR

    assert {"start_timme", "slut_timme"} <= set(_SOL_NYCKLAR)
    kort = forhandsgranska(
        _plan(
            tmp_path,
            ruta_500,
            "dagsljus.soltimmar_mark",
            {**SOL, "start_timme": int(m.group(1)), "slut_timme": int(m.group(2))},
        ),
        ram_grans_mb=2200.0,
        tid_grans_s=6.0,
    )
    assert kort.godkand, kort.hinder
    assert "azimutriktningar" not in rad


@pytest.mark.parametrize(
    ("losare", "parametrar"),
    [
        ("dagsljus.soltimmar_mark", SOL),
        ("dagsljus.svf_mark", {"cellstorlek_m": 1, "azimutriktningar": 180}),
        ("dagsljus.vsc_fasad", {"cellstorlek_m": 1}),
        ("vatten.statisk_fyllning", {"regn_mm": 50.0, "takvatten": False}),
        ("vatten.dynamik", {"regn_tid_s": [0.0, 3600.0], "regn_mm_h": [50.0, 0.0]}),
    ],
)
def test_inga_rad_som_inte_gar_att_folja(
    tmp_path: Path, ruta_500: Path, losare: str, parametrar: dict[str, Any]
) -> None:
    """Inga råd om bakgrundsarbetare (inte driftsatt, K9) eller fokusområde (går inte att
    ändra i ett projekt); parametrar som nämns ska finnas i lösarens frågeparametrar."""
    plan = _plan(tmp_path, ruta_500, losare, parametrar)
    res = forhandsgranska(plan, ram_grans_mb=100.0, tid_grans_s=0.01)
    assert not res.godkand
    rad = " ".join(res.atgarder)
    assert rad
    assert "bakgrundsarbetare" not in rad
    assert "fokusområde" not in rad
    for namn in re.findall(r"\b(cellstorlek_m|subgrid_faktor|start_timme|slut_timme)\b", rad):
        hamta_losare(losare).validera_parametrar({**parametrar, namn: 2})


def test_rad_beror_pa_orsaken(tmp_path: Path, ruta_500: Path) -> None:
    """Statisk fyllning är snabbare än dynamik men kräver mer minne (bench/tillrinning): rådet
    om statisk ges bara när tiden är för lång. Ett dagsljusjobb är en ruta med buffert, så en
    mindre avgränsning gör inte jobbet mindre: då råds grövre celler i stället."""
    dyn = _plan(
        tmp_path,
        ruta_500,
        "vatten.dynamik",
        {"regn_tid_s": [0.0, 3600.0], "regn_mm_h": [50.0, 0.0]},
    )
    bara_ram = forhandsgranska(dyn, ram_grans_mb=100.0, tid_grans_s=300.0)
    assert not bara_ram.godkand
    assert not any("statisk" in a for a in bara_ram.atgarder)
    bara_tid = forhandsgranska(dyn, ram_grans_mb=2200.0, tid_grans_s=0.01)
    assert any("statisk" in a for a in bara_tid.atgarder)

    svf = _plan(tmp_path, ruta_500, "dagsljus.svf_mark", {"cellstorlek_m": 1})
    res = forhandsgranska(svf, ram_grans_mb=2200.0, tid_grans_s=1.0)
    assert not res.godkand
    assert all("avgränsning" not in a and "cellstorlek_m = 2" in a for a in res.atgarder)


def test_fasta_starttiden_raknas_en_gang_per_korning(tmp_path: Path) -> None:
    """Alla jobb i en körning går i samma barnprocess: barnprocessens start och import (1–2 s)
    betalas en gång. Med två små jobb och tidsgränsen 1 s (som i testerna av tidsgränsvakten)
    nekades körningen i förväg på summan 2 s fast den inte säkert överskrider gränsen."""
    bas = _skapa_k1_v2_ruta(tmp_path / "k1", n=24, dx=0.5)
    fraga = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "e4-tva-sma",
            "scenarier": {"bas": {"bas": str(bas)}},
            "analyser": [
                {"id": f"s{i}", "losare": "vatten.statisk_fyllning",
                 "parametrar": {"regn_mm": 40.0 + i, "takvatten": False}}
                for i in range(2)
            ],
        },
        tmp_path,
    )  # fmt: skip
    res = forhandsgranska(planera(fraga, ResultatCache(tmp_path / "cache")), tid_grans_s=1.0)
    assert len(res.jobb) == 2
    assert res.godkand, res.hinder
    bas_s = korplan_mod.KALIBRERING["vatten.statisk_fyllning"].tid_bas_s
    assert res.total_uppskattad_tid_s < sum(j.uppskattad_tid_s for j in res.jobb)
    assert res.total_uppskattad_tid_s >= bas_s
