"""Tier 1 E2E-tester för Milstolpe M1 (F1, F2, F3, F8) — funktionstäckning (happy path)."""

from __future__ import annotations

import dataclasses
import json
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
import pytest

import surrogat
from gemensamt.hash import sha256_fil
from lapp.kontrakt import HojdYta, ProjektLapp
from lapp.tillampa import tillampa_lapp
from surrogat import (
    BESKED_ETIKETTER,
    STANDARD_MANNING_N,
    ByggbarhetsVillkor,
    DesignRum,
    FlodenMotor,
    LisfloodExportResultat,
    LisfloodMotor,
    MotorIndata,
    MotorResultat,
    MottagarBesked,
    Mottagare,
    ParameterSpec,
    RasterUnderlag,
    SkyfallsMotor,
    SurrogatModell,
    UrvalsStrategi,
    exportera_lisflood_indata,
    klassificera_besked,
    las_lisflood_max_raster,
    las_lisflood_maxdjup,
    skapa_mottagarbesked,
)
from tests.surrogat_e2e._stod import (
    REPO_ROT,
    bygg_syntetisk_motor_indata,
    skanna_otillatna_importer,
    skapa_mock_lisflood_skript,
    skriv_esri_ascii_max,
    verifiera_skyddade_baslinjehashar,
)
from testsvit.k1_io import skriv_geotiff

pytestmark = [pytest.mark.tier1, pytest.mark.target_milestone("m1")]

_FORVANTADE_ALL: tuple[str, ...] = (
    "BESKED_ETIKETTER",
    "BeskedStatus",
    "ByggbarhetsVillkor",
    "DesignRum",
    "FlodenMotor",
    "LISFLOOD_ENV_VAR",
    "LISFLOOD_NODATA",
    "LisfloodExportResultat",
    "LisfloodFel",
    "LisfloodMotor",
    "LisfloodSaknasFel",
    "MARKSLAG_BYGGNAD",
    "MotorIndata",
    "MotorKvalitet",
    "MotorResultat",
    "MottagarBesked",
    "MottagarKategori",
    "Mottagare",
    "ParameterRoll",
    "ParameterSpec",
    "RasterUnderlag",
    "STANDARD_MANNING_N",
    "SkyfallsMotor",
    "SurrogatFel",
    "SurrogatModell",
    "UrvalsStrategi",
    "exportera_lisflood_indata",
    "extrahera_mottagardjup",
    "klassificera_besked",
    "las_esri_ascii_raster",
    "las_lisflood_max_raster",
    "las_lisflood_maxdjup",
    "skapa_mottagarbesked",
)


# ---------------------------------------------------------------------------
# F1: Motoroberoende kontrakt och protokoll
# ---------------------------------------------------------------------------


@pytest.mark.feature("f1")
def test_f1_publikt_api_exporter() -> None:
    """`surrogat.__all__` exponerar M1-kärnsymboler sorterat utan dubbletter."""
    assert set(_FORVANTADE_ALL) <= set(surrogat.__all__)
    assert len(surrogat.__all__) == len(set(surrogat.__all__))
    assert list(surrogat.__all__) == sorted(surrogat.__all__)
    for namn in surrogat.__all__:
        assert hasattr(surrogat, namn)


@pytest.mark.feature("f1")
def test_f1_dataklasser_oforanderliga_och_json_serialiserbara(
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """Dataklasserna i `kontrakt` är frysta och kan serialiseras till ren JSON."""
    mott = Mottagare(
        mottagare_id="m_forskola",
        namn="Förskolegård",
        e_m=150008.0,
        n_m=6576008.0,
        gransvarde_m=0.10,
        radie_m=1.5,
        kategori="kanslig",
    )
    spec = ParameterSpec(
        namn="magasin_djup_m",
        enhet="m",
        min_varde=0.0,
        max_varde=0.8,
        roll="magasin_djup_m",
        nivaer=(0.0, 0.4, 0.8),
        mal_id="mag_1",
    )
    res = MotorResultat(
        motor_namn="floden_statisk",
        kvalitet="statisk",
        punkt_sha256="a" * 64,
        djup_per_mottagare_m={"m_forskola": 0.08},
        kortid_s=0.12,
        volymfel_rel=0.0,
        varningar=("testvarning",),
    )
    besked = skapa_mottagarbesked("m_forskola", 0.06, 0.09, 0.10)

    with pytest.raises(dataclasses.FrozenInstanceError):
        mott.gransvarde_m = 0.20  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.max_varde = 1.0  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        res.kortid_s = 1.0  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        besked.status = "over"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        syntetisk_motor_indata.k1_mapp = Path(".")  # type: ignore[misc]

    assert isinstance(res.djup_per_mottagare_m, MappingProxyType)
    with pytest.raises(TypeError):
        res.djup_per_mottagare_m["m_forskola"] = 0.5  # type: ignore[index]

    for obj in (mott, spec, res, besked):
        text = json.dumps(obj.till_dict(), ensure_ascii=False)
        assert isinstance(text, str) and len(text) > 10


@pytest.mark.feature("f1")
def test_f1_klassificera_besked_och_svenska_etiketter() -> None:
    """`klassificera_besked` och `skapa_mottagarbesked` ger korrekta trevägsutfall och etiketter."""
    assert klassificera_besked(0.01, 0.09, 0.10) == "under"
    assert klassificera_besked(0.10, 0.18, 0.10) == "over"
    assert klassificera_besked(0.08, 0.14, 0.10) == "osakert"

    b_under = skapa_mottagarbesked("r1", 0.02, 0.07, 0.10)
    b_over = skapa_mottagarbesked("r2", 0.12, 0.18, 0.10)
    b_osakert = skapa_mottagarbesked("r3", 0.07, 0.12, 0.10)

    assert isinstance(b_under, MottagarBesked)
    assert b_under.status == "under"
    assert b_under.etikett == BESKED_ETIKETTER["under"] == "Under gränsvärdet"
    assert b_over.status == "over"
    assert b_over.etikett == BESKED_ETIKETTER["over"] == "Över gränsvärdet"
    assert b_osakert.status == "osakert"
    assert b_osakert.etikett == BESKED_ETIKETTER["osakert"] == "Osäkert: simulera i 2D"


@pytest.mark.feature("f1")
def test_f1_byggbarhetsvillkor_linjar_funktion_och_serialisering() -> None:
    """`ByggbarhetsVillkor` hanterar linjär olikhet, Python-funktion och kombinerat villkor."""
    linjart = ByggbarhetsVillkor(
        namn="budget_linjar",
        beskrivning="Total höjd + vall <= 1.0 m",
        koefficienter={"vall": 1.0, "schakt": 0.5},
        max_summa=1.0,
    )
    assert linjart.utvardera({"vall": 0.6, "schakt": 0.8}) is True
    assert linjart.utvardera({"vall": 0.7, "schakt": 0.8}) is False
    d_lin = linjart.till_dict()
    assert d_lin["typ"] == "linjar"
    assert d_lin["har_funktion"] is False
    assert d_lin["koefficienter"] == {"vall": 1.0, "schakt": 0.5}
    assert d_lin["max_summa"] == 1.0
    json.dumps(d_lin)

    funktionellt = ByggbarhetsVillkor(
        namn="ej_samtidig_max",
        beskrivning="Vall får inte överstiga schakt",
        kontroll=lambda p: p["vall"] <= p["schakt"],
    )
    assert funktionellt.utvardera({"vall": 0.3, "schakt": 0.5}) is True
    assert funktionellt.utvardera({"vall": 0.6, "schakt": 0.5}) is False
    d_fn = funktionellt.till_dict()
    assert d_fn["typ"] == "funktion"
    assert d_fn["har_funktion"] is True
    assert "koefficienter" not in d_fn

    kombinerat = ByggbarhetsVillkor(
        namn="kombo",
        beskrivning="Linjär och funktionell kontroll",
        koefficienter={"vall": 1.0},
        max_summa=0.5,
        kontroll=lambda p: p["vall"] >= 0.1,
    )
    assert kombinerat.utvardera({"vall": 0.3}) is True
    assert kombinerat.utvardera({"vall": 0.05}) is False
    assert kombinerat.till_dict()["typ"] == "kombinerad"


@pytest.mark.feature("f1")
def test_f1_runtime_checkable_protokoll_efterlevnad(
    syntetisk_motor_indata: MotorIndata,
    a1_k1_indata: Any,
) -> None:
    """`SkyfallsMotor`, `RasterUnderlag`, `DesignRum`, `UrvalsStrategi`, `SurrogatModell` funkar."""
    assert isinstance(FlodenMotor("statisk"), SkyfallsMotor)
    assert isinstance(FlodenMotor("2d"), SkyfallsMotor)
    assert isinstance(LisfloodMotor(), SkyfallsMotor)
    assert isinstance(syntetisk_motor_indata, RasterUnderlag)
    assert isinstance(a1_k1_indata, RasterUnderlag)

    class _DummyMall:
        @property
        def parametrar(self) -> tuple[ParameterSpec, ...]:
            return (
                ParameterSpec("x", "m", 0.0, 1.0, "vall_hojd_m"),
            )

        @property
        def villkor(self) -> tuple[ByggbarhetsVillkor, ...]:
            return ()

    class _DummyUrval:
        @property
        def namn(self) -> str:
            return "dummy_urval"

        def valj_punkter(self, mall: DesignRum, antal: int) -> list[dict[str, float]]:
            return [{"x": 0.5} for _ in range(antal)]

    class _DummySurrogat:
        @property
        def namn(self) -> str:
            return "dummy_surrogat"

        def anpassa(
            self,
            punkter: Sequence[Mapping[str, float]],
            mal_djup_m: Sequence[float],
            *,
            bas_djup_m: Sequence[float] | None = None,
        ) -> None:
            return None

        def prediktera(
            self,
            punkter: Sequence[Mapping[str, float]],
            *,
            bas_djup_m: Sequence[float] | None = None,
        ) -> list[tuple[float, float]]:
            return [(0.0, 0.1) for _ in punkter]

    mall = _DummyMall()
    assert isinstance(mall, DesignRum)
    assert isinstance(_DummyUrval(), UrvalsStrategi)
    assert isinstance(_DummySurrogat(), SurrogatModell)


# ---------------------------------------------------------------------------
# F2: FlodenMotor ("statisk" och "2d")
# ---------------------------------------------------------------------------


@pytest.mark.feature("f2")
def test_f2_floden_motor_statisk_a1_enkel_sanka(
    a1_k1_indata: Any,
    a1_facit: dict[str, Any],
) -> None:
    """`FlodenMotor('statisk')` på `A1_enkel_sanka` (300 mm) ger 0,50 m och volymfel < 1e-12."""
    motor = FlodenMotor("statisk")
    mott = [Mottagare("a1_centrum", "Sänkans mitt", 150007.5, 6576007.5, 0.25, radie_m=0.5)]
    res = motor.kor(a1_k1_indata, {"regn_mm": 300.0}, mott, "a1_statisk_300mm")

    assert res.kvalitet == "statisk"
    assert res.motor_namn == "floden_statisk"
    assert res.punkt_sha256 == "a1_statisk_300mm"
    assert res.djup_per_mottagare_m["a1_centrum"] == pytest.approx(
        float(a1_facit["max_djup_m"]), abs=1e-6
    )
    assert res.volymfel_rel is not None and res.volymfel_rel < 1e-12
    assert res.kortid_s >= 0.0


@pytest.mark.feature("f2")
def test_f2_floden_motor_2d_a1_enkel_sanka_regn_csv(
    a1_k1_indata: Any,
    a1_regn_serie: list[tuple[float, float]],
) -> None:
    """`FlodenMotor('2d')` på `A1_enkel_sanka` med `regn.csv` ger 2D-djup och volymfel < 1e-12."""
    motor = FlodenMotor("2d")
    mott = [Mottagare("a1_centrum", "Sänkans mitt", 150007.5, 6576007.5, 0.20, radie_m=0.5)]
    tider = [t for t, _ in a1_regn_serie]
    intens = [i for _, i in a1_regn_serie]

    res = motor.kor(
        a1_k1_indata,
        {"regn_tid_s": tider, "regn_intensitet_mm_h": intens},
        mott,
        "a1_2d_72mm",
    )

    assert res.kvalitet == "2d"
    assert res.motor_namn == "floden_2d"
    assert res.djup_per_mottagare_m["a1_centrum"] == pytest.approx(0.159, abs=0.01)
    assert res.volymfel_rel is not None and res.volymfel_rel < 1e-12
    assert res.kortid_s > 0.0


@pytest.mark.feature("f2")
def test_f2_floden_motor_statisk_syntetisk_sluttande_sanka(
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """Statisk motor fyller sänkan i syntetisk sluttning medan höjdryggen förblir torr."""
    motor = FlodenMotor("statisk")
    mott = [
        Mottagare("sanka", "Lågpunkt", 150008.0, 6576008.0, 0.10, radie_m=1.0),
        Mottagare("rygg", "Högrygg", 150014.5, 6576001.5, 0.10, radie_m=0.5),
    ]
    res = motor.kor(syntetisk_motor_indata, {"regn_mm": 100.0}, mott, "synt_statisk")

    assert res.djup_per_mottagare_m["sanka"] > 0.10
    assert res.djup_per_mottagare_m["rygg"] == pytest.approx(0.0, abs=1e-6)
    assert res.volymfel_rel is not None and res.volymfel_rel < 1e-12


@pytest.mark.feature("f2")
def test_f2_floden_motor_2d_regnskalning_monoton(
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """Högre regnvolym i `FlodenMotor('2d')` ger större mottagardjup och bevarad volym."""
    motor = FlodenMotor("2d", anvand_rust=False)
    mott = [Mottagare("sanka", "Lågpunkt", 150008.0, 6576008.0, 0.10, radie_m=1.0)]

    res_lag = motor.kor(
        syntetisk_motor_indata,
        {"regn_mm": 30.0, "varaktighet_min": 10.0},
        mott,
        "2d_30mm",
    )
    res_hog = motor.kor(
        syntetisk_motor_indata,
        {"regn_mm": 90.0, "varaktighet_min": 10.0},
        mott,
        "2d_90mm",
    )

    assert res_hog.djup_per_mottagare_m["sanka"] > res_lag.djup_per_mottagare_m["sanka"]
    assert res_lag.volymfel_rel is not None and res_lag.volymfel_rel < 1e-9
    assert res_hog.volymfel_rel is not None and res_hog.volymfel_rel < 1e-9


@pytest.mark.feature("f2")
def test_f2_floden_motor_forbered_bas_inkrementell_cache_ekvivalent(
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """`forbered_bas` + lokal K3-omräkning ger samma mottagardjup som full omkörning."""
    bas_sha = "b" * 64
    polygon = (
        (150006.0, 6576006.0),
        (150010.0, 6576006.0),
        (150010.0, 6576010.0),
        (150006.0, 6576010.0),
    )
    lapp = ProjektLapp(
        lapp_id="test_grop",
        bas_recept=(bas_sha,),
        hojdytor=(HojdYta(yta_id="grop", polygon=polygon, delta_m=-0.20),),
    )
    tillampning = tillampa_lapp(
        syntetisk_motor_indata.mark_z,
        syntetisk_motor_indata.osakerhet_z,
        syntetisk_motor_indata.markslag,
        syntetisk_motor_indata.geo,
        lapp,
        bas_recept_sha256=bas_sha,
    )
    mott = [
        Mottagare("sanka", "Sänka", 150008.0, 6576008.0, 0.15, radie_m=1.0),
        Mottagare("kant", "Kant", 150003.0, 6576013.0, 0.15, radie_m=1.0),
    ]

    cachad_motor = FlodenMotor("statisk")
    cachad_motor.forbered_bas(syntetisk_motor_indata, bas_recept_sha256=bas_sha)
    res_cache = cachad_motor.kor(tillampning, {"regn_mm": 80.0}, mott, "lapp_cache")

    full_indata = MotorIndata(
        mark_z=tillampning.mark_z,
        osakerhet_z=tillampning.osakerhet_z,
        markslag=tillampning.markslag,
        geo=tillampning.geo,
    )
    res_full = FlodenMotor("statisk").kor(full_indata, {"regn_mm": 80.0}, mott, "lapp_full")

    assert set(res_cache.djup_per_mottagare_m) == {"sanka", "kant"}
    for mid in ("sanka", "kant"):
        assert res_cache.djup_per_mottagare_m[mid] == pytest.approx(
            res_full.djup_per_mottagare_m[mid], abs=1e-6
        )


# ---------------------------------------------------------------------------
# F3: LisfloodMotor och ESRI ASCII / .max I/O
# ---------------------------------------------------------------------------


@pytest.mark.feature("f3")
def test_f3_exportera_lisflood_indata_skriver_filer_och_sha256(
    tmp_path: Path,
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """`exportera_lisflood_indata` skapar `.dem`, `.rain`, `.par`, `.bci` och exakta SHA-256."""
    ut_mapp = tmp_path / "lisflood_export"
    exp = exportera_lisflood_indata(
        syntetisk_motor_indata.mark_z,
        syntetisk_motor_indata.geo,
        regn_mm_h=72.0,
        varaktighet_s=600.0,
        ut_mapp=ut_mapp,
        markslag=syntetisk_motor_indata.markslag,
    )

    assert isinstance(exp, LisfloodExportResultat)
    assert exp.dem_fil.is_file()
    assert exp.rain_fil.is_file()
    assert exp.par_fil.is_file()
    assert exp.bci_fil is not None and exp.bci_fil.is_file()

    assert exp.dem_sha256 == sha256_fil(exp.dem_fil)
    assert exp.rain_sha256 == sha256_fil(exp.rain_fil)
    assert exp.par_sha256 == sha256_fil(exp.par_fil)
    assert exp.bci_sha256 == sha256_fil(exp.bci_fil)

    dem_rader = exp.dem_fil.read_text(encoding="utf-8").splitlines()
    assert dem_rader[0].startswith("ncols") and dem_rader[0].endswith("16")
    assert dem_rader[1].startswith("nrows") and dem_rader[1].endswith("16")
    assert dem_rader[2].startswith("xllcorner")
    assert dem_rader[3].startswith("yllcorner")
    assert dem_rader[4].startswith("cellsize")
    assert dem_rader[5].startswith("NODATA_value")
    assert len(dem_rader) == 6 + 16

    rain_txt = exp.rain_fil.read_text(encoding="utf-8")
    assert "2 seconds" in rain_txt
    assert "72.000000 0.000" in rain_txt
    assert "72.000000 600.000" in rain_txt

    par_txt = exp.par_fil.read_text(encoding="utf-8")
    assert "DEMfile         modell.dem" in par_txt
    assert "rainfall        modell.rain" in par_txt
    assert "bcifile         modell.bci" in par_txt
    assert f"fpfric          {STANDARD_MANNING_N:.6f}" in par_txt


@pytest.mark.feature("f3")
def test_f3_las_lisflood_maxdjup_esri_ascii(
    tmp_path: Path,
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """`las_lisflood_maxdjup` extraherar exakt maxdjup per mottagare ur ESRI ASCII `.max`."""
    geo = syntetisk_motor_indata.geo
    max_mat = np.zeros((geo.hojd, geo.bredd), dtype=np.float32)
    max_mat[8, 8] = 0.37
    max_mat[2, 2] = 0.09
    max_fil = skriv_esri_ascii_max(tmp_path / "utdata" / "res.max", max_mat, geo)

    mott = [
        Mottagare("m1", "Sänka", 150008.5, 6576007.5, 0.20, radie_m=1.0),
        Mottagare("m2", "Hörn", 150002.5, 6576013.5, 0.20, radie_m=0.5),
    ]
    djup = las_lisflood_maxdjup(max_fil, mott, geo=geo, markslag=syntetisk_motor_indata.markslag)

    assert djup["m1"] == pytest.approx(0.37, abs=1e-4)
    assert djup["m2"] == pytest.approx(0.09, abs=1e-4)


@pytest.mark.feature("f3")
def test_f3_las_lisflood_maxdjup_geotiff(
    tmp_path: Path,
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """`las_lisflood_max_raster` och `las_lisflood_maxdjup` stöder GeoTIFF `.max.tif`."""
    geo = syntetisk_motor_indata.geo
    max_mat = np.full((geo.hojd, geo.bredd), 0.02, dtype=np.float32)
    max_mat[7, 7] = 0.44
    tif_fil = skriv_geotiff(
        tmp_path / "res.max.tif",
        max_mat,
        x_min=geo.x_min,
        y_max=geo.y_max,
        pixelstorlek=geo.pixelstorlek_x,
    )

    arr, last_geo = las_lisflood_max_raster(tif_fil)
    assert arr.shape == (geo.hojd, geo.bredd)
    assert last_geo.epsg == 3011

    mott = [Mottagare("m_tif", "Tiff-punkt", 150007.5, 6576008.5, 0.20, radie_m=0.5)]
    djup = las_lisflood_maxdjup(tif_fil, mott, geo=geo)
    assert djup["m_tif"] == pytest.approx(0.44, abs=1e-5)


@pytest.mark.feature("f3")
def test_f3_lisflood_motor_kor_med_mock_skript(
    tmp_path: Path,
    syntetisk_motor_indata: MotorIndata,
    syntetisk_k1_v1_mapp: Path,
) -> None:
    """`LisfloodMotor.kor` kör extern binär via `subprocess.run` och parsar `.max` + `.mass`."""
    geo = syntetisk_motor_indata.geo
    max_mat = np.zeros((geo.hojd, geo.bredd), dtype=np.float32)
    max_mat[8, 8] = 0.29
    mock_bin = skapa_mock_lisflood_skript(
        tmp_path / "bin",
        max_matris=max_mat,
        geo=geo,
        vol_m3=12.8,
        verror_m3=0.00128,
    )
    motor = LisfloodMotor(
        binar_sokvag=mock_bin,
        arbets_rot=tmp_path / "lisflood_arb",
        timeout_s=10.0,
    )
    mott = [Mottagare("sanka", "Sänka", 150008.5, 6576007.5, 0.20, radie_m=1.0)]

    res = motor.kor(
        syntetisk_motor_indata,
        {"regn_mm": 50.0, "varaktighet_min": 30.0},
        mott,
        "c" * 64,
    )

    assert isinstance(res, MotorResultat)
    assert res.kvalitet == "2d"
    assert res.motor_namn == "lisflood"
    assert res.djup_per_mottagare_m["sanka"] == pytest.approx(0.29, abs=1e-4)
    # total_regn_in_m3 = 0.05 m * 256 m2 = 12.8 m3 -> 0.00128 / 12.8 = 1e-4
    assert res.volymfel_rel == pytest.approx(1e-4, rel=1e-4)
    assert res.kortid_s >= 0.0

    # Verifiera även Path-baserad K1/v1-indata från fixturen
    res_k1 = motor.kor(
        syntetisk_k1_v1_mapp,
        {"regn_mm": 50.0, "varaktighet_min": 30.0},
        mott,
        "d" * 64,
    )
    assert res_k1.djup_per_mottagare_m["sanka"] == pytest.approx(0.29, abs=1e-4)


@pytest.mark.feature("f3")
def test_f3_deterministisk_export_kontrollsummor(
    tmp_path: Path,
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """Två identiska LISFLOOD-exporter ger exakt samma SHA-256 på samtliga indatafiler."""
    exp1 = exportera_lisflood_indata(
        syntetisk_motor_indata.mark_z,
        syntetisk_motor_indata.geo,
        regn_mm_h=[40.0, 80.0, 20.0],
        regn_tid_s=[0.0, 300.0, 600.0],
        varaktighet_s=900.0,
        ut_mapp=tmp_path / "exp1",
        markslag=syntetisk_motor_indata.markslag,
    )
    exp2 = exportera_lisflood_indata(
        syntetisk_motor_indata.mark_z,
        syntetisk_motor_indata.geo,
        regn_mm_h=[40.0, 80.0, 20.0],
        regn_tid_s=[0.0, 300.0, 600.0],
        varaktighet_s=900.0,
        ut_mapp=tmp_path / "exp2",
        markslag=syntetisk_motor_indata.markslag,
    )

    assert exp1.dem_sha256 == exp2.dem_sha256
    assert exp1.rain_sha256 == exp2.rain_sha256
    assert exp1.par_sha256 == exp2.par_sha256
    assert exp1.bci_sha256 == exp2.bci_sha256


# ---------------------------------------------------------------------------
# F8: AGENTS.md, paketisolering och skyddade invarianter
# ---------------------------------------------------------------------------


@pytest.mark.feature("f8")
def test_f8_ast_noll_importer_fran_webb_och_floden_mcp() -> None:
    """`src/surrogat/` importerar varken `webb` eller `floden_mcp`."""
    overtramp = skanna_otillatna_importer()
    assert overtramp == [], f"Otillåtna importer hittades: {overtramp}"


@pytest.mark.feature("f8")
def test_f8_skyddade_baslinjefiler_oforandrade_mot_main() -> None:
    """`DATAKONTRAKT.md`, `BESLUT.md`, `metodstatus.toml` och `pyproject.toml` matchar `main`."""
    avvikelser = verifiera_skyddade_baslinjehashar()
    assert avvikelser == {}, f"Skyddade filer ändrade: {avvikelser}"

    har_main = subprocess.run(
        ["git", "rev-parse", "--verify", "main"],
        cwd=str(REPO_ROT),
        capture_output=True,
        text=True,
        check=False,
    )
    if har_main.returncode == 0:
        diff = subprocess.run(
            [
                "git",
                "diff",
                "main",
                "--",
                "docs/DATAKONTRAKT.md",
                "docs/BESLUT.md",
                "data/mcp/metodstatus.toml",
                "pyproject.toml",
            ],
            cwd=str(REPO_ROT),
            capture_output=True,
            text=True,
            check=True,
        )
        assert diff.stdout.strip() == ""


@pytest.mark.feature("f8")
def test_f8_inga_teamwork_metadata_eller_agentregler_i_kodtraden() -> None:
    """Repot saknar `.agents/teamwork/` och innehåller inga `AGENTS.md`/`GEMINI.md` i kodmappar."""
    assert not (REPO_ROT / ".agents" / "teamwork").exists()
    for rot_namn in ("src", "tests", "tools"):
        rot = REPO_ROT / rot_namn
        if not rot.exists():
            continue
        for filnamn in ("AGENTS.md", "GEMINI.md"):
            traffar = list(rot.rglob(filnamn))
            assert traffar == [], f"Otillåten regel-fil i {rot_namn}: {traffar}"


@pytest.mark.feature("f8")
def test_f8_si_enhetsnamngivning_pa_offentliga_datatyper() -> None:
    """Numeriska fält på offentliga datatyper och `ParameterRoll` bär explicita SI-suffix."""
    mott_falt = {f.name for f in dataclasses.fields(Mottagare)}
    assert {"e_m", "n_m", "gransvarde_m", "radie_m"} <= mott_falt

    res_falt = {f.name for f in dataclasses.fields(MotorResultat)}
    assert {"djup_per_mottagare_m", "kortid_s", "volymfel_rel"} <= res_falt

    besked_falt = {f.name for f in dataclasses.fields(MottagarBesked)}
    assert {"djup_min_m", "djup_max_m", "gransvarde_m"} <= besked_falt

    for roll in (
        "hojdyta_delta_m",
        "magasin_djup_m",
        "vall_hojd_m",
        "hardgjord_andel",
        "klimatfaktor",
        "regn_varaktighet_min",
    ):
        spec = ParameterSpec(namn=roll, enhet="enhet", min_varde=0.0, max_varde=1.0, roll=roll)
        assert spec.roll == roll


@pytest.mark.feature("f8")
def test_f8_inga_personuppgifter_eller_riktiga_ledningsnat_i_surrogat() -> None:
    """`src/surrogat/` refererar inte till personuppgifter, samråd eller riktiga ledningsnät."""
    forbjudna_ord = (
        "personnummer",
        "samrådsyttrande",
        "samradsyttrande",
        "köpeskilling",
        "kopeskilling",
        "config.local.toml",
        "ledningsnat.gpkg",
    )
    surrogat_mapp = REPO_ROT / "src" / "surrogat"
    for pyfil in sorted(surrogat_mapp.glob("*.py")):
        innehall = pyfil.read_text(encoding="utf-8").lower()
        for ord_txt in forbjudna_ord:
            assert ord_txt not in innehall, f"{ord_txt!r} hittades i {pyfil.name}"
        # Kontrollera även att bygg_syntetisk_motor_indata ger ren syntetisk indata
    indata = bygg_syntetisk_motor_indata()
    assert indata.mark_z.shape == (16, 16)
