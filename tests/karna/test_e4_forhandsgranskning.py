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
    res = forhandsgranska(plan, ram_grans_mb=500.0, tid_grans_s=60.0)
    assert res.godkand, res.hinder
    j = res.jobb[0]
    # Över både mätmaskinens (16,1 s) och granskarens (19,9 s) CPU-tid, med marginal.
    assert 19.9 <= j.uppskattad_tid_s <= 2.0 * 16.1
    assert 327.3 <= j.uppskattad_ram_mb <= 1.25 * 327.3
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
    assert any("avbrytas" in v and "osäker" in v for v in strax.varningar)
    assert strax.jobb[0].skattning_osaker
    langt = forhandsgranska(plan, ram_grans_mb=2200.0, tid_grans_s=0.2 * tid)
    assert not langt.godkand


def test_kalibrerad_skattning_nekas_bara_utanfor_felmarginalen(
    tmp_path: Path, ruta_500: Path
) -> None:
    """Kalibrerad lösare (granskningen av #274): över gränsen nekas, i bandet strax under
    varnas, längre ned godkänns utan varning. Ingen gråzon över gränsen."""
    plan = _plan(tmp_path, ruta_500, "dagsljus.soltimmar_mark", SOL)
    tid = forhandsgranska(plan).jobb[0].uppskattad_tid_s
    assert not forhandsgranska(plan, tid_grans_s=0.99 * tid).godkand
    nara = forhandsgranska(plan, tid_grans_s=tid / (0.5 * (1.0 + korplan_mod.VARNINGSBAND)))
    assert nara.godkand and any("avbrytas av tidsgränsen" in v for v in nara.varningar)
    langt = forhandsgranska(plan, tid_grans_s=2.0 * tid)
    assert langt.godkand and not langt.varningar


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
    res = forhandsgranska(plan, ram_grans_mb=2200.0, tid_grans_s=15.0)
    assert not res.godkand
    rad = " ".join(res.atgarder)
    m = re.search(r"med (\d+)–(\d+) skattas (\d+) s och (\d+) MB", rad)
    assert m is not None, rad
    assert int(m.group(3)) <= 15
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
        tid_grans_s=15.0,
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

    svf = _plan(
        tmp_path, ruta_500, "dagsljus.svf_mark", {"cellstorlek_m": 1, "azimutriktningar": 180}
    )
    res = forhandsgranska(svf, ram_grans_mb=2200.0, tid_grans_s=30.0)
    assert not res.godkand
    assert all("avgränsning" not in a and "cellstorlek_m = 2" in a for a in res.atgarder)
    # Rådet om grövre celler ges bara när förhandsgranskningen skattar att det ryms.
    m = re.search(r"cellstorlek_m = 2: skattas (\d+) s", " ".join(res.atgarder))
    assert m is not None and int(m.group(1)) <= 30
    ingen = forhandsgranska(svf, ram_grans_mb=250.0, tid_grans_s=300.0)
    assert ingen.atgarder and all("cellstorlek_m = 2:" not in a for a in ingen.atgarder)
    assert any("Inte heller" in a for a in ingen.atgarder)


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


# --------------------------------------------------------------------------- 4.1 numeriska gränser
# Alla uppmätta fall (CPU-tid s, toppminne MB; None = inte mätt): bench/forhandsgranskning
# (mätmaskinen), granskarens omkörning av #274 (annan maskin), demovärlden, bench/verklig_storlek
# och bench/tillrinning. Skattningen (med marginaler) får inte ligga under något av dem, och inte
# över 3,5 gånger (då nekas för mycket). Halverade konstanter fångas här.

_SOL_FALL = [
    # (sida m, cellstorlek m, riktningar: "sol" | "alla" | (start, slut), cpu_s, ram_mb, källa)
    (500, 1, "sol", 16.1, 327.3, "mätmaskinen"),
    (500, 1, "sol", 19.9, None, "granskaren"),
    (500, 1, "sol", 20.4, None, "demovärlden, granskaren"),
    (1000, 1, "sol", 90.2, 634.8, "mätmaskinen"),
    (1000, 1, "sol", 86.1, 635.9, "demovärlden"),
    (1500, 1, "sol", 253.5, 1149.0, "granskaren"),
    (1874, 1, "sol", 508.9, 1673.1, "bench/verklig_storlek"),
    (1874, 1, (10, 14), 157.0, 945.4, "mätmaskinen, rådet"),
    (500, 2, "sol", 3.7, 262.7, "mätmaskinen"),
    (500, 2, "sol", 4.6, None, "granskaren"),
    (1000, 2, "sol", 15.6, 338.4, "mätmaskinen"),
    (1874, 2, "sol", 54.2, 629.8, "mätmaskinen"),
    (500, 1, "alla", 32.6, 408.0, "mätmaskinen, SVF"),
    (1000, 1, "alla", 181.4, 963.3, "mätmaskinen, SVF"),
    # Servern 2026-12-08 (väggtid s, RSS MB; matning-server.json). Fall under 10 s: bara RAM.
    (500, 1, "sol", 18.6, 353.2, "servern"),
    (500, 2, "sol", 5.5, 274.0, "servern"),
    (500, 1, "alla", 34.0, 431.9, "servern, SVF"),
    (1000, 1, "sol", 85.8, 670.7, "servern"),
    (1000, 2, "sol", 14.8, 354.6, "servern"),
    (1000, 1, "alla", 169.3, 989.9, "servern, SVF"),
    (1874, 1, "sol", 348.7, 1732.3, "servern"),
    (1874, 1, (10, 14), 140.0, 1005.2, "servern"),
    (1874, 2, "sol", 55.4, 617.8, "servern"),
]


def _sol_geometri(sida: int, cell: int, rikt: Any) -> tuple[int, int, int]:
    """(riktningar, målceller, cellsteg) för en ensam K1-ruta som i mätfallet."""
    n = round(sida / cell)
    radie = 60.0 / __import__("math").tan(__import__("math").radians(5.0))
    if rikt == "alla":
        riktningar: Any = range(180)
    else:
        start, slut = (0.0, 24.0) if rikt == "sol" else rikt
        riktningar = korplan_mod._sol_riktningar(  # noqa: SLF001
            SOL, 180, 150_000.0 + sida / 2, 6_575_000.0 + sida / 2, start, slut
        )
    steg = korplan_mod._cellsteg_per_riktning(  # noqa: SLF001
        180, riktningar, radie / cell, (n, n), (0, n, 0, n)
    )
    return len(riktningar), n * n, sum(steg.values())


def _ra(kal: Any, tid: float, ram: float) -> tuple[float, float]:
    """Modellen utan marginaler: på mätmaskinen (där konstanterna anpassades "hellre över")
    ska den ligga på eller över det uppmätta; då fångas en halverad konstant även när
    marginalerna annars skulle dölja den."""
    f = korplan_mod.TIDSFAKTOR_SERVER * korplan_mod.SAKERHETSMARGINAL_TID * kal.marginal_tid
    return tid / f, ram / kal.marginal_ram


_EGNA = ("mätmaskinen", "verklig_storlek", "bench/verklig_storlek", "tillrinning")


def _inte_under(kalla: str, tid: float, uppmatt_s: float) -> bool:
    """Skattningen (med marginaler) är på eller över det uppmätta. Servern jämförs mot den fulla
    skattningen (TIDSFAKTOR_SERVER beskriver servern) och bara för väggtid ≥ 10 s: kortare fall
    domineras av barnprocessens fasta start (2,4–2,8 s på servern mot `tid_bas_s` 1–2 s), som
    räknas en gång per körning (test_fasta_starttiden_raknas_en_gang_per_korning) och inte bedöms
    under tidsgränsen 10 s (`MIN_BEDOMBAR_TIDSGRANS_S`)."""
    if kalla.startswith("servern"):
        return uppmatt_s < korplan_mod.MIN_BEDOMBAR_TIDSGRANS_S or tid >= uppmatt_s
    return uppmatt_s <= tid


@pytest.mark.parametrize(("sida", "cell", "rikt", "cpu_s", "ram_mb", "kalla"), _SOL_FALL)
def test_horisontpass_inte_under_nagot_uppmatt_fall(
    sida: int, cell: int, rikt: Any, cpu_s: float, ram_mb: float | None, kalla: str
) -> None:
    kal = korplan_mod.KALIBRERING["dagsljus.horisontpass"]
    n_rikt, mal, cellsteg = _sol_geometri(sida, cell, rikt)
    tid = korplan_mod._tid_s(kal, cellsteg, n_rikt * mal)  # noqa: SLF001
    assert _inte_under(kalla, tid, cpu_s) and tid <= 3.5 * cpu_s, (kalla, tid)
    k1 = mal * cell * cell
    ram = korplan_mod._ram_mb(  # noqa: SLF001
        kal, mal, 4.0 * n_rikt * mal + kal.ram_mb_per_mcell_k1 * k1 * 2**20 / 1e6
    )
    ra_tid, ra_ram = _ra(kal, tid, ram)
    if kalla.startswith(_EGNA):
        assert ra_tid >= cpu_s, (kalla, ra_tid)
    if ram_mb is not None:
        assert ram_mb <= ram <= 1.5 * ram_mb, (kalla, ram)
        if kalla.startswith(_EGNA):
            assert ra_ram >= ram_mb, (kalla, ra_ram)


@pytest.mark.parametrize(
    ("namn", "arbete", "celler", "cpu_s", "ram_mb", "kalla"),
    [
        ("vatten.statisk_fyllning", 250_000, 250_000, 1.5, 265.2, "mätmaskinen"),
        ("vatten.statisk_fyllning", 250_000, 250_000, 1.9, None, "granskaren"),
        ("vatten.statisk_fyllning", 1_000_000, 1_000_000, 3.7, 396.7, "mätmaskinen"),
        ("vatten.statisk_fyllning", 3_511_876, 3_511_876, 14.9, 855.5, "verklig_storlek"),
        ("vatten.statisk_fyllning", 4_301_476, 4_301_476, 18.6, 965.4, "tillrinning"),
        ("vatten.statisk_fyllning", 11_383_876, 11_383_876, 52.9, 2297.3, "tillrinning"),
        ("vatten.statisk_fyllning", 23_755_876, 23_755_876, 103.5, 4262.7, "tillrinning"),
        ("vatten.dynamik", 3_511_876, 3_511_876, 22.5, 724.6, "tillrinning"),
        ("vatten.dynamik", 3_896_676, 3_896_676, 22.3, 762.9, "tillrinning"),
        ("vatten.dynamik", 5_635_876, 5_635_876, 37.7, 1057.4, "tillrinning"),
        ("vatten.dynamik", 11_383_876, 11_383_876, 76.9, 1879.4, "tillrinning"),
        ("vatten.dynamik", 23_755_876, 23_755_876, 155.5, 3288.2, "tillrinning"),
        ("dagsljus.vsc_fasad", 250_000, 250_000, 1.2, 245.4, "mätmaskinen"),
        ("dagsljus.vsc_fasad", 250_000, 250_000, 3.5, 309.0, "demovärlden, granskaren"),
        ("dagsljus.vsc_fasad", 1_000_000, 1_000_000, 2.7, 317.5, "mätmaskinen"),
        ("dagsljus.vsc_fasad", 3_511_876, 3_511_876, 11.3, 378.2, "verklig_storlek"),
        ("ekologi.konnektivitet", 10, 250_000, 1.2, 246.1, "mätmaskinen, 5 fläckar"),
        ("ekologi.konnektivitet", 300, 1_000_000, 2.6, 291.6, "mätmaskinen, 25 fläckar"),
        ("ekologi.konnektivitet", 11_175, 3_511_876, 19.5, 452.1, "verklig_storlek, 150"),
        ("dagsljus.forberaknad_horisont", 180 * 250_000, 250_000, 1.8, None, "mätmaskinen, varm"),
        ("dagsljus.forberaknad_horisont", 180_000_000, 1_000_000, 4.3, None, "mätmaskinen, varm"),
        ("vatten.dynamik", 250_000, 250_000, 1.4, 241.2, "lokal"),
        ("vatten.dynamik", 1_000_000, 1_000_000, 3.1, 392.6, "lokal"),
        ("vatten.dynamik", 3_511_876, 3_511_876, 10.3, 812.0, "lokal"),
        # Servern 2026-12-08 och 2026-12-11 (väggtid s, RSS MB; matning-server.json)
        ("vatten.statisk_fyllning", 250_000, 250_000, 3.6, 284.6, "servern"),
        ("vatten.statisk_fyllning", 1_000_000, 1_000_000, 6.8, 414.9, "servern"),
        ("vatten.statisk_fyllning", 3_511_876, 3_511_876, 19.5, 884.0, "servern"),
        ("vatten.dynamik", 250_000, 250_000, 4.0, 283.9, "servern"),
        ("vatten.dynamik", 1_000_000, 1_000_000, 8.0, 405.3, "servern"),
        ("vatten.dynamik", 3_511_876, 3_511_876, 23.3, 743.1, "servern"),
        ("dagsljus.vsc_fasad", 250_000, 250_000, 2.9, 263.1, "servern"),
        ("dagsljus.vsc_fasad", 1_000_000, 1_000_000, 4.3, 336.4, "servern"),
        ("dagsljus.vsc_fasad", 3_511_876, 3_511_876, 10.2, 396.9, "servern"),
        ("ekologi.konnektivitet", 10, 250_000, 2.8, 265.1, "servern, 5 fläckar"),
        ("ekologi.konnektivitet", 300, 1_000_000, 5.0, 317.4, "servern, 25 fläckar"),
        ("ekologi.konnektivitet", 11_175, 3_511_876, 17.8, 496.6, "servern, 150"),
    ],
)
def test_kalibrerade_losare_inte_under_nagot_uppmatt_fall(
    namn: str, arbete: int, celler: int, cpu_s: float, ram_mb: float | None, kalla: str
) -> None:
    kal = korplan_mod.KALIBRERING[namn]
    tid = korplan_mod._tid_s(kal, arbete, celler if namn.startswith("ekologi") else 0.0)  # noqa: SLF001
    # VSC beror på antalet fasadpunkter, inte bara cellerna: samma storlek tog 1,2 och 3,5 s i två
    # världar, så den övre gränsen är vidare (VSC är billig; överskattningen nekar inget).
    tak = 4.0 if namn == "dagsljus.vsc_fasad" else 3.5
    assert _inte_under(kalla, tid, cpu_s) and tid <= tak * cpu_s, (kalla, tid)
    ram = korplan_mod._ram_mb(kal, celler)  # noqa: SLF001
    ra_tid, ra_ram = _ra(kal, tid, ram)
    if kalla.startswith(_EGNA):
        assert ra_tid >= cpu_s, (kalla, ra_tid)
    if ram_mb is not None:
        assert ram_mb <= ram <= 1.5 * ram_mb, (kalla, ram)
        if kalla.startswith(_EGNA):
            assert ra_ram >= ram_mb, (kalla, ra_ram)


def test_tidens_osakerhet_ar_skild_fran_minnets(tmp_path: Path, ruta_500: Path) -> None:
    """Granskningen av #274: omätt minne (sammanhängande sol) gav också tiden den vida
    gråzonen (/3), så ett jobb över tidsgränsen godkändes. Tiden är horisontpassets och
    kalibrerad: över gränsen nekas."""
    plan = _plan(tmp_path, ruta_500, "dagsljus.soltimmar_sammanhangande", SOL)
    tid = forhandsgranska(plan).jobb[0].uppskattad_tid_s
    res = forhandsgranska(plan, tid_grans_s=0.9 * tid)
    assert not res.godkand, res.varningar


def test_solfasaden_ar_omatt(tmp_path: Path, ruta_500: Path) -> None:
    plan = _plan(tmp_path, ruta_500, "dagsljus.soltimmar_fasad", {"cellstorlek_m": 1})
    j = forhandsgranska(plan).jobb[0]
    assert any("soltimmar_fasad" in o for o in j.skattning_osaker)


def test_skyfall_1000_m_pa_servern_inte_under_uppmatt() -> None:
    """Skyfall 1 000 m tog 6,8 s väggtid på servern (matning-server.json). Fallet är under 10 s och
    undantas av `_inte_under`, men det är just det som kräver `marginal_tid` 1,2 för
    vatten.statisk_fyllning: med 1,1 skattas 6,78 s, alltså under det uppmätta."""
    kal = korplan_mod.KALIBRERING["vatten.statisk_fyllning"]
    assert korplan_mod._tid_s(kal, 1_000_000) >= 6.8  # noqa: SLF001


def test_sakerhetsmarginalen_ar_minst_1_1() -> None:
    """Ett golv, inte ett mätkrav: servermätningen kräver den inte (lägsta kvot skattat/uppmätt för
    fall ≥ 10 s är 1,16). Den står kvar som spridning mellan körningar på samma maskin (delade
    vCPU, annan belastning); sänks den under 1,1 ska det vara ett medvetet beslut med ny mätning."""
    assert korplan_mod.SAKERHETSMARGINAL_TID >= 1.1


def test_svf_1000_m_under_300_s_med_tva_termsmodell() -> None:
    """2-termsmodellen för dagsljus sänker SVF 1 000 m under 300 s (server 169,3 s, CPU 181,4 s),
    utan att modellen utan marginaler ligger under mätmaskinen."""
    kal = korplan_mod.KALIBRERING["dagsljus.horisontpass"]
    n_rikt, mal, cellsteg = _sol_geometri(1000, 1, "alla")
    tid = korplan_mod._tid_s(kal, cellsteg, n_rikt * mal)  # noqa: SLF001
    ra_tid, _ = _ra(kal, tid, 0.0)
    assert ra_tid >= 181.4
    assert 169.3 <= tid < 300.0


@pytest.mark.parametrize(
    ("dx_m", "server_vagg_s", "server_rss_mb"),
    [
        (16.0, 33.5, 150.1),
        (12.0, 48.65, 150.1),
        (8.0, 132.38, 158.4),
    ],
)
def test_luft_kalibrering_mot_server_och_omatt_status(
    tmp_path: Path, ruta_500: Path, dx_m: float, server_vagg_s: float, server_rss_mb: float
) -> None:
    """KALIBRERING['luft'] täcker matning_luft-server.json (dx 16/12/8 m) men behåller
    kalibrerad=False (omätt i full projektstorlek)."""
    kal = korplan_mod.KALIBRERING["luft"]
    assert kal.kalibrerad is False
    assert kal.matt_max_celler == 57_879

    # Samma 500 m-geometri och domänparametrar som i matning_luft-server.json (1 riktning, 2 g).
    vader = tmp_path / "vader.csv"
    vader.write_text("tid,vindriktning_grad,vindhastighet_m_s\n2026-01-01T00:00,270,5\n", "utf-8")
    hojd_m = 96.0 if dx_m == 16.0 else (72.0 if dx_m == 12.0 else 64.0)
    plan = _plan(
        tmp_path,
        ruta_500,
        "luft.vindkomfort",
        {"dx_m": dx_m, "riktningar": 1, "genomstromningar": 2.0, "hojd_doman_m": hojd_m},
        indata={"vader": str(vader)},
    )
    res = forhandsgranska(plan, ram_grans_mb=2200.0, tid_grans_s=300.0)
    j = res.jobb[0]
    assert res.godkand  # varnar som omätt, nekas först över 3 * 300 = 900 s
    assert j.skattning_osaker
    assert server_vagg_s <= j.uppskattad_tid_s < 3.0 * 300.0
    assert j.uppskattad_ram_mb >= server_rss_mb


@pytest.mark.parametrize(
    ("sida", "server_vagg_s", "server_rss_mb", "lokal_cpu_s", "lokal_ram_mb"),
    [
        (500, 4.0, 283.9, 1.4, 241.2),
        (1000, 8.0, 405.3, 3.1, 392.6),
        (1874, 23.3, 743.1, 10.3, 812.0),
    ],
)
def test_vatten_dynamik_server_och_lokal_godkanns_och_inte_under(
    sida: int,
    server_vagg_s: float,
    server_rss_mb: float,
    lokal_cpu_s: float,
    lokal_ram_mb: float,
) -> None:
    """vatten.dynamik (500 / 1 000 / 1 874 m) ryms i serverns budget (300 s, 2 200 MB) och
    skattningen ligger på eller över uppmätt RAM samt uppmätt väggtid >= 10 s."""
    celler = sida * sida
    kal = korplan_mod.KALIBRERING["vatten.dynamik"]
    tid = korplan_mod._tid_s(kal, celler)  # noqa: SLF001
    ram = korplan_mod._ram_mb(kal, celler)  # noqa: SLF001
    assert tid < 300.0 and ram < 2200.0
    assert tid >= lokal_cpu_s
    if server_vagg_s >= korplan_mod.MIN_BEDOMBAR_TIDSGRANS_S:
        assert tid >= server_vagg_s
    assert ram >= server_rss_mb and ram >= lokal_ram_mb
