"""Åtgärdsplan 3.2 (L2, G6, W6, T3): ekologins fläckgräns följer området och serverns tidsgräns.

Före rättningen nekade lösaren alltid fler än `max_flackar = 120` fläckar (`LosarFel`), även när
beräkningen ryms. Nu: fall med högst 120 fläckar och fall med ett annat uttryckligt `max_flackar`
räknas exakt som förut; bara där lösaren tidigare nekade prövas fläckarna mot kostnadsmodellen
(samma cell, grövre cell eller ett fel med råd).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import karna.ekologi_losare as el
from data_inlasning.nmd import NmdLager, skriv_nmd
from karna.analyslosare import LosarFel, LosarKontext
from karna.ekologi_losare import (
    STANDARD_MAX_FLACKAR,
    Konnektivitet,
    ekologi_flackgrans,
    skattad_ekologikostnad,
)
from karna.rutscenario import RutScenario, _las_ruta
from markmodell.byggnadsregister import ByggnadsPost, skriv_byggnader_gpkg
from testsvit.k1_io import skriv_geotiff

X0, Y1 = 150000.0, 6581080.0
PERIOD = 9  # 8 × 8 celler barrskog (6 400 m² >= 5 000 m²) och en cell öppen mark emellan
RUTOR = 12  # 12 × 12 = 144 fläckar > 120


def _nmd(tmp: Path) -> Path:
    n = PERIOD * RUTOR
    nmd = np.full((n, n), 42, dtype=np.uint8)
    for i in range(RUTOR):
        for j in range(RUTOR):
            nmd[i * PERIOD : i * PERIOD + 8, j * PERIOD : j * PERIOD + 8] = 111
    return skriv_nmd(NmdLager(nmd, X0, Y1, 10.0), tmp / "nmd.tif")


def _k1(mapp: Path, *, hus: bool) -> Path:
    """K1 v2-ruta 200 × 200 m i nordvästra hörnet, med eller utan ett hus över en fläck."""
    mapp.mkdir(parents=True, exist_ok=True)
    n, cell = 20, 10.0
    terr = np.full((n, n), 10.0, dtype=np.float32)
    mark = terr.copy()
    slag = np.full((n, n), 4, dtype=np.uint8)
    poster: list[ByggnadsPost] = []
    if hus:
        mark[2:6, 0:8] = 22.0
        slag[2:6, 0:8] = 9
        poster.append(
            ByggnadsPost(
                byggnad_id="hus", polygon=((X0, Y1 - 60), (X0 + 80, Y1 - 60), (X0 + 80, Y1 - 20),
                                           (X0, Y1 - 20)),
                takhojd_rh2000=22.0, markhojd_rh2000=10.0, hojd_m=12.0, kalla="syntetisk",
                hojdkalla="laser_klass6", osakerhet_hojd_m=0.2,
            )
        )  # fmt: skip
    for namn, arr in (("mark.tif", mark), ("terrang.tif", terr), ("markslag.tif", slag)):
        skriv_geotiff(mapp / namn, arr, x_min=X0, y_max=Y1, pixelstorlek=cell)
    skriv_geotiff(
        mapp / "osakerhet.tif", np.full((n, n), 0.1, dtype=np.float32), x_min=X0, y_max=Y1,
        pixelstorlek=cell,
    )  # fmt: skip
    skriv_byggnader_gpkg(mapp / "byggnader.gpkg", poster, (X0, Y1 - n * cell, X0 + n * cell, Y1))
    (mapp / "recept.json").write_text(json.dumps({"format": "k1/v2", "k1_version": 2}) + "\n")
    return mapp


def _kor(tmp: Path, namn: str, par: dict[str, Any], *, hus: bool = False) -> dict[str, Any]:
    nmd = tmp / "nmd.tif" if (tmp / "nmd.tif").is_file() else _nmd(tmp)
    ruta = _las_ruta(_k1(tmp / f"k1_{namn}", hus=hus), "r0")
    ut = tmp / f"ut_{namn}"
    ut.mkdir()
    losare = Konnektivitet()
    p = losare.validera_parametrar({"natverk": "barrskog-nacka", **par})
    losare.kor(LosarKontext(ut, RutScenario(namn, namn, (ruta,)), p, {"nmd": nmd}, {}))
    return dict(json.loads((ut / "ekologi.json").read_text(encoding="utf-8")))


def _budget(monkeypatch: pytest.MonkeyPatch, tid_s: float) -> None:
    monkeypatch.setattr(el, "EKOLOGI_BUDGET_TID_S", tid_s)


def test_kostnadsmodellen_ger_mattfallets_utfall() -> None:
    # bench/verklig_storlek: 35 344 celler à 10 m, 150 fläckar, tre beräkningar, mätt 16,6 s CPU,
    # 452 MB; 220 900 celler och 146 fläckar mätt 76,9 s CPU, 457 MB (matning_ekologi.json).
    t, ram = skattad_ekologikostnad(150, 35_344, 3)
    assert 16.6 <= t <= 0.5 * 300.0 and 452.0 <= ram <= 2200.0
    t2, _ = skattad_ekologikostnad(146, 220_900, 3)
    assert 76.9 <= t2 <= 0.5 * 300.0
    assert ekologi_flackgrans(35_344, 3) >= 150  # mätfallet ryms vid 10 m
    granser = [ekologi_flackgrans(n, 3) for n in (2_000, 35_000, 250_000, 2_000_000)]
    assert granser == sorted(granser, reverse=True) and granser[-1] < granser[0]


def test_hogst_120_flackar_och_uttryckligt_max_flackar_ror_inte_den_nya_vagen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def far_inte_anropas(*a: Any, **k: Any) -> Any:
        raise AssertionError("den nya vägen får bara gälla där lösaren tidigare nekade")

    monkeypatch.setattr(el, "_valj_cell_for_flackar", far_inte_anropas)
    # Uttryckligt max_flackar (inte förvalet) är en fast gräns precis som förut.
    with pytest.raises(LosarFel, match="144 habitatfläckar, över max_flackar=100"):
        _kor(tmp_path, "fast", {"max_flackar": 100})
    dok = _kor(tmp_path, "rymligt", {"max_flackar": 1000})
    assert dok["antal_flackar"] == 144 and dok["cellstorlek_m"] == 10.0
    assert not any("förvalsgränsen" in v for v in dok["varningar"])


def test_fler_an_120_som_ryms_ger_samma_resultat_som_hojd_grans(tmp_path: Path) -> None:
    """Tidigare: LosarFel. Nu: samma resultat som med höjt max_flackar, plus en varning."""
    auto = _kor(tmp_path, "auto", {})
    hojd = _kor(tmp_path, "hojd", {"max_flackar": 1000})
    assert auto["antal_flackar"] == 144 > STANDARD_MAX_FLACKAR
    extra = [v for v in auto["varningar"] if v not in hojd["varningar"]]
    assert len(extra) == 1 and "förvalsgränsen 120" in extra[0] and "oförändrad" in extra[0]
    assert {k: v for k, v in auto.items() if k != "varningar"} == {
        k: v for k, v in hojd.items() if k != "varningar"
    }
    for roll in ("stromtathet.tif", "kansighet.tif"):
        a = (tmp_path / "ut_auto" / roll).read_bytes()
        assert a == (tmp_path / "ut_hojd" / roll).read_bytes()


def test_grovre_cell_valjs_lika_for_fore_och_efter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _budget(monkeypatch, 24.0)  # liten tidsgräns: 144 fläckar ryms inte vid 10 m
    assert ekologi_flackgrans(PERIOD * RUTOR * PERIOD * RUTOR, 3) < 144
    fore = _kor(tmp_path, "fore", {})
    efter = _kor(tmp_path, "efter", {}, hus=True)
    assert fore["cellstorlek_m"] == efter["cellstorlek_m"] > 10.0
    assert fore["cellstorlek_m"] % 10.0 == 0.0
    assert fore["cellstorlek_m"] <= 5000.0**0.5  # minsta fläcken täcker minst en cell
    v = next(x for x in fore["varningar"] if "valdes automatiskt" in x)
    assert "144 habitatfläckar vid 10 m" in v and "Ange cellstorlek_m" in v
    # Vad det betyder i tal (granskningen av #276, punkt 4): fläckar före och efter bytet.
    c = fore["cellstorlek_m"]
    assert f"144 fläckar vid 10 m blev {fore['antal_flackar']} vid {c:g} m" in v
    # Beskedet säger inte emot sig självt (punkt 1): gränsen i texten är den som valet prövade.
    g_mal = ekologi_flackgrans(PERIOD * RUTOR * PERIOD * RUTOR, 3)
    assert f"(högst {g_mal} vid den cellstorleken" in v and g_mal < 144
    # Samma rutnät före och efter: jämförelsen (K20 [[jamforelser]]) går att göra.
    from testsvit.k1_io import las_geotiff

    a, ga = las_geotiff(tmp_path / "ut_fore" / "stromtathet.tif")
    b, gb = las_geotiff(tmp_path / "ut_efter" / "stromtathet.tif")
    assert a.shape == b.shape and ga.pixelstorlek_x == gb.pixelstorlek_x


def test_beskedet_nar_inget_ryms_sager_vad_anvandaren_kan_gora(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _budget(monkeypatch, 6.0)  # inte ens 0 fläckar ryms
    with pytest.raises(LosarFel) as fel:
        _kor(tmp_path, "inget", {})
    text = str(fel.value)
    assert "144 habitatfläckar för nätverket barrskog-nacka" in text
    assert "Välj ett annat habitatnätverk" in text and "upp till 70 m" in text
    with pytest.raises(LosarFel, match="Ta bort cellstorlek_m"):
        _kor(tmp_path, "angiven", {"cellstorlek_m": 10.0})


def test_forhandsgranskningen_nekar_inte_langre_pa_forvalsgransen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T3: förhandsgranskningen nekade mätfallet på fläckgränsen 120 innan lösaren fick välja."""
    from karna import korplan
    from karna.korplan import forhandsgranska, planera
    from karna.resultatcache import ResultatCache
    from karna.utredning import fraga_fran_dict

    assert korplan._LOSARENS_MAX_FLACKAR == STANDARD_MAX_FLACKAR
    nmd = _nmd(tmp_path)
    bas = _k1(tmp_path / "k1", hus=False)

    def granska(par: dict[str, Any]) -> Any:
        fraga = fraga_fran_dict(
            {"kontrakt": "K20/v1", "fraga_id": "e32", "scenarier": {"bas": {"bas": str(bas)}},
             "analyser": [{"id": "k", "losare": "ekologi.konnektivitet",
                           "indata": {"nmd": str(nmd)},
                           "parametrar": {"natverk": "barrskog-nacka", **par}}]},
            tmp_path,
        )  # fmt: skip
        return forhandsgranska(planera(fraga, ResultatCache(tmp_path / "cache")))

    res = granska({})
    assert res.jobb[0].ekologi_flackar == 144
    assert not any("habitatfläckar" in h for h in res.hinder)
    fast = granska({"max_flackar": 100})  # uttrycklig gräns: nekas som förut
    assert fast.godkand is False and any("144 habitatfläckar" in h for h in fast.hinder)
    _budget(monkeypatch, 24.0)
    res2 = granska({})
    assert not any("habitatfläckar" in h for h in res2.hinder)
    assert any("väljer en grövre cellstorlek själv" in a for a in res2.atgarder)


def _budget_for_grans(monkeypatch: pytest.MonkeyPatch, celler: int, grans: int) -> None:
    for tiondel in range(100, 3000):
        _budget(monkeypatch, tiondel / 10.0)
        if ekologi_flackgrans(celler, 3) == grans:
            return
    raise AssertionError(f"ingen budget ger gränsen {grans}")


def test_fore_och_efter_far_samma_cellstorlek_nar_huset_tar_bort_en_flack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Huset i `efter` tar bort en fläck (144 -> 143). Med gränsen 143 skulle ett val på
    scenariots egna fläckar ge 10 m för efter men grövre för före (olika rutnät); valet görs på
    markunderlaget (144) och ger samma, grövre cell för båda (granskningen av #276, punkt 3)."""
    _budget_for_grans(monkeypatch, PERIOD * RUTOR * PERIOD * RUTOR, 143)
    fore = _kor(tmp_path, "fore", {})
    efter = _kor(tmp_path, "efter", {}, hus=True)
    assert fore["cellstorlek_m"] == efter["cellstorlek_m"] > 10.0
    assert any("144 habitatfläckar vid 10 m" in v for v in fore["varningar"])
    assert any("143 habitatfläckar vid 10 m" in v and "144 i markunderlaget" in v
               for v in efter["varningar"])


def test_uttrycklig_cellstorlek_valjs_aldrig_om(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Med `cellstorlek_m` angiven byts den aldrig, även när en grövre cell skulle rymmas."""
    _budget(monkeypatch, 24.0)
    assert _kor(tmp_path, "auto", {})["cellstorlek_m"] > 10.0  # utan uttrycklig cell: grövre
    with pytest.raises(LosarFel, match="Ta bort cellstorlek_m"):
        _kor(tmp_path, "angiven", {"cellstorlek_m": 10.0})


def test_budgeten_galler_hela_korningen_med_fore_och_efter() -> None:
    """Tidsgränsen (300 s) gäller körningen, där före och efter räknas efter varandra."""
    assert el.EKOLOGI_JOBB_PER_KORNING == 2
    for n in (2_209, 35_344, 220_900):
        g = ekologi_flackgrans(n, 3, el.EKOLOGI_GRANS_ANDEL)
        t, _ = skattad_ekologikostnad(g, n, 3)
        assert 2 * t <= el.EKOLOGI_GRANS_ANDEL * el.EKOLOGI_BUDGET_TID_S
    # Granskarens fall: 289 fläckar vid 23 409 celler mätte 92 s CPU och 179 s väggtid för ETT
    # scenario; det ska inte längre släppas igenom (två scenarier gick över 300 s).
    assert ekologi_flackgrans(23_409, 3, el.EKOLOGI_GRANS_ANDEL) < 289
