"""Tier 5 E2E-tester — adversariella gränsfall, felkontrakt och täckningshärdning."""

from __future__ import annotations

import math
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pyarrow.parquet as pq
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import Polygon
from tools import kor_surrogat_pilot as pilot_mod

from gemensamt.manifest import las_manifest
from gemensamt.regn import skapa_regn_fran_spec
from lapp.kontrakt import LappOppning, ProjektLapp
from lapp.tillampa import tillampa_lapp
from sankgraf.hierarki import bygg_sankgraf
from surrogat import (
    MARKSLAG_BYGGNAD,
    ByggbarhetsVillkor,
    DesignRum,
    FlodenMotor,
    GeometriSpec,
    LatinHypercubeUrval,
    LisfloodFel,
    LisfloodMotor,
    MotorIndata,
    MotorResultat,
    Mottagare,
    ParameterSpec,
    ParametriseradMall,
    SlumpatUrval,
    SurrogatFel,
    bygg_lapp_och_regn,
    exportera_lisflood_indata,
    extrahera_mottagardjup,
    las_esri_ascii_raster,
    las_lisflood_max_raster,
    las_lisflood_maxdjup,
    skriv_forskningsdataset,
    validera_byggbarhet,
)
from tests.surrogat_e2e._stod import (
    A1_INDATA_MAPP,
    REPO_ROT,
    bygg_syntetisk_motor_indata,
    rensa_lisflood_env,
    skapa_mock_lisflood_skript,
    skriv_esri_ascii_max,
)
from testsvit.k1_io import EPSG_SWEREF99_1800, GeoTransformInfo, OppningPost
from vatten.blaytor import blaytor_vid_mm

pytestmark = [pytest.mark.tier5, pytest.mark.target_milestone("m4")]


def _rektangel(e0: float, n0: float, e1: float, n1: float) -> tuple[tuple[float, float], ...]:
    return ((e0, n0), (e1, n0), (e1, n1), (e0, n1))


def _geo(hojd: int = 6, bredd: int = 6, dx: float = 1.0) -> GeoTransformInfo:
    return GeoTransformInfo(
        bredd=bredd,
        hojd=hojd,
        x_min=150000.0,
        y_max=6576000.0 + hojd * dx,
        pixelstorlek_x=dx,
        pixelstorlek_y=dx,
        epsg=EPSG_SWEREF99_1800,
        dtype="float32",
    )


def _kor_pilot_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(REPO_ROT / "tools" / "kor_surrogat_pilot.py"), *args],
        cwd=str(REPO_ROT),
        capture_output=True,
        text=True,
        check=False,
    )


# ---------------------------------------------------------------------------
# Grupp 1: Regressionstester för Bugg 1–7
# ---------------------------------------------------------------------------


@pytest.mark.feature("f6")
@pytest.mark.parametrize("tom_ut", ["", "   ", "\t\n", ".", "./", "sub/.."])
def test_t5_bug1_pilot_avvisar_tom_och_blank_ut_mapp_utan_repo_nedskrapning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tom_ut: str,
) -> None:
    """Tom/blank/`.`/`sub/..` `--ut-mapp` får aldrig skriva till `REPO_ROT` (kod 2)."""
    fake_repo = tmp_path / "fake_repo"
    fake_repo.mkdir()
    monkeypatch.setattr(pilot_mod, "REPO_ROT", fake_repo)

    with pytest.raises(SurrogatFel):
        pilot_mod.kor_surrogat_pilot(
            k1_mapp=A1_INDATA_MAPP,
            ut_mapp=tom_ut,
            antal_punkter=1,
            endast_statisk=True,
            mall_typ="enkel",
            skriv_ut=False,
        )
    assert list(fake_repo.iterdir()) == []

    proc = _kor_pilot_cli(
        [
            "--k1-mapp",
            str(A1_INDATA_MAPP),
            "--ut-mapp",
            tom_ut,
            "--mall-typ",
            "enkel",
            "--antal-punkter",
            "1",
            "--endast-statisk",
        ]
    )
    assert proc.returncode == 2
    assert "Fel:" in proc.stderr
    assert not (REPO_ROT / "dataset.parquet").exists()
    assert not (REPO_ROT / "designrum.json").exists()
    assert not (REPO_ROT / "run.json").exists()


@pytest.mark.feature("f6")
def test_t5_bug1_pilot_avvisar_path_rot_men_tillater_giltig_undermapp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`Path("")`/`Path(".")`/`Path("./")`/`Path("sub/..")` avvisas, men `./valid_sub` fungerar."""
    fake_repo = tmp_path / "fake_repo_path"
    fake_repo.mkdir()
    monkeypatch.setattr(pilot_mod, "REPO_ROT", fake_repo)

    for bad_path in (Path(""), Path("."), Path("./"), Path("sub/..")):
        with pytest.raises(SurrogatFel):
            pilot_mod.kor_surrogat_pilot(
                k1_mapp=A1_INDATA_MAPP,
                ut_mapp=bad_path,
                antal_punkter=1,
                endast_statisk=True,
                mall_typ="enkel",
                skriv_ut=False,
            )
    assert list(fake_repo.iterdir()) == []

    for idx, good_rel in enumerate(("./valid_sub_str", Path("./valid_sub_path"))):
        pilot_mod.kor_surrogat_pilot(
            k1_mapp=A1_INDATA_MAPP,
            ut_mapp=good_rel,
            antal_punkter=1,
            endast_statisk=True,
            mall_typ="enkel",
            skriv_ut=False,
        )
        sub_namn = "valid_sub_str" if idx == 0 else "valid_sub_path"
        assert (fake_repo / sub_namn / "dataset.parquet").is_file()
        assert (fake_repo / sub_namn / "designrum.json").is_file()
        assert (fake_repo / sub_namn / "run.json").is_file()
    assert not (fake_repo / "dataset.parquet").exists()


@pytest.mark.feature("f6")
@pytest.mark.parametrize("ogiltig_subgrid", [0, -1, -4])
def test_t5_bug2_pilot_avvisar_ogiltig_subgrid_faktor_aven_under_endast_statisk(
    tmp_path: Path,
    ogiltig_subgrid: int,
) -> None:
    """`--subgrid-faktor <= 0` ska avvisas direkt med kod 2 även med `--endast-statisk`."""
    ut_mapp = tmp_path / f"sg_{ogiltig_subgrid}"
    with pytest.raises(SurrogatFel):
        pilot_mod.kor_surrogat_pilot(
            k1_mapp=A1_INDATA_MAPP,
            ut_mapp=ut_mapp,
            antal_punkter=1,
            subgrid_faktor=ogiltig_subgrid,
            endast_statisk=True,
            mall_typ="enkel",
            skriv_ut=False,
        )
    assert not (ut_mapp / "run.json").exists()

    proc = _kor_pilot_cli(
        [
            "--k1-mapp",
            str(A1_INDATA_MAPP),
            "--ut-mapp",
            str(ut_mapp),
            "--mall-typ",
            "enkel",
            "--antal-punkter",
            "1",
            "--endast-statisk",
            "--subgrid-faktor",
            str(ogiltig_subgrid),
        ]
    )
    assert proc.returncode == 2
    assert "Fel:" in proc.stderr
    assert not (ut_mapp / "run.json").exists()


@pytest.mark.feature("f1", "f4", "f5")
def test_t5_bug3_byggbarhetsvillkor_kontroll_exception_wrap_utan_krasch() -> None:
    """`ByggbarhetsVillkor.kontroll` som kastar t.ex. `ZeroDivisionError` blir `SurrogatFel`."""
    villkor = ByggbarhetsVillkor(
        namn="div_x",
        beskrivning="1.0 / x <= 5.0",
        kontroll=lambda p: (1.0 / p["x"]) <= 5.0,
    )
    with pytest.raises(SurrogatFel):
        villkor.utvardera({"x": 0.0})

    poly = _rektangel(150002.0, 6576002.0, 150006.0, 6576006.0)
    mall_utanfor = ParametriseradMall(
        mall_id="div_mall_inre",
        bas_recept_sha256="a" * 64,
        parametrar=(ParameterSpec("x", "m", 0.1, 1.0, "vall_hojd_m"),),
        villkor=(villkor,),
        geometrier={"x": poly},
    )
    ok_out, orsaker_out = validera_byggbarhet(mall_utanfor, {"x": 0.0})
    assert ok_out is False
    assert len(orsaker_out) == 2
    assert any("div_x" in o for o in orsaker_out)

    mall_rand = ParametriseradMall(
        mall_id="div_mall_rand",
        bas_recept_sha256="a" * 64,
        parametrar=(
            ParameterSpec("x", "m", 0.0, 1.0, "vall_hojd_m", nivaer=(0.0, 0.25, 0.5, 1.0)),
        ),
        villkor=(villkor,),
        geometrier={"x": poly},
    )
    ok_edge, orsaker_edge = validera_byggbarhet(mall_rand, {"x": 0.0})
    assert ok_edge is False
    assert len(orsaker_edge) == 1
    assert "div_x" in orsaker_edge[0]

    # Urvalsstrategier ska överleva singulariteter på randen och enbart returnera byggbara punkter
    for strategi in (SlumpatUrval(slumpfro=7), LatinHypercubeUrval(slumpfro=7)):
        punkter = strategi.valj_punkter(mall_rand, 4)
        assert len(punkter) == 4
        assert all(p["x"] >= 0.25 for p in punkter)


@pytest.mark.feature("f2")
def test_t5_bug4_floden_forbered_bas_kastar_surrogatfel_vid_formfel() -> None:
    """`FlodenMotor.forbered_bas` måste wrappa `SankGrafFel`/`ValueError` i `SurrogatFel`."""

    class _FelGeoIndata:
        mark_z = np.ones((4, 4), dtype=np.float32)
        osakerhet_z = np.zeros((4, 4), dtype=np.float32)
        markslag = np.ones((4, 4), dtype=np.uint8)
        geo = _geo(8, 8, dx=1.0)

    motor = FlodenMotor("statisk")
    with pytest.raises(SurrogatFel):
        motor.forbered_bas(_FelGeoIndata(), bas_recept_sha256="a" * 64)


@pytest.mark.feature("f3")
def test_t5_bug5_lisflood_kor_felaktig_tupel_och_mapping_kastar_lisfloodfel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`LisfloodMotor.kor` avvisar trasig tupel/mapping och använder `bas_recept`."""
    rensa_lisflood_env(monkeypatch)
    indata = bygg_syntetisk_motor_indata(bredd=4, hojd=4)
    geo = indata.geo
    mock_bin = skapa_mock_lisflood_skript(tmp_path / "bin", geo=geo)
    mott = [Mottagare("m1", "M1", 150002.0, 6576014.0, 0.10, radie_m=0.8)]
    regn = {"regn_mm": 30.0, "varaktighet_min": 10.0}
    motor = LisfloodMotor(binar_sokvag=mock_bin)

    # Trasig tupel (ej ProjektLapp) -> LisfloodFel, inte AttributeError
    with pytest.raises(LisfloodFel):
        motor.kor((indata, "inte_en_lapp"), regn, mott, "bad_tup")

    # Trasig mapping (ogiltig geo / mark_z) -> LisfloodFel, inte AttributeError/ValueError
    with pytest.raises(LisfloodFel):
        motor.kor({"mark_z": indata.mark_z, "geo": "bad_geo"}, regn, mott, "bad_map_geo")
    with pytest.raises(LisfloodFel):
        motor.kor({"mark_z": "bad_array", "geo": geo}, regn, mott, "bad_map_arr")

    # Giltig (bas, ProjektLapp) med egen bas_recept-SHA (inte "0"*64) ska fungera via bas_recept[0]
    egen_sha = "e" * 64
    mall = ParametriseradMall(
        mall_id="lf_tup",
        bas_recept_sha256=egen_sha,
        parametrar=(ParameterSpec("vall", "m", 0.0, 1.0, "vall_hojd_m"),),
        geometrier={"vall": _rektangel(150001.0, 6576013.0, 150003.0, 6576015.0)},
    )
    lapp, regn_lapp = bygg_lapp_och_regn(mall, {"vall": 0.4}, bas_recept_sha256=egen_sha)
    res = motor.kor((indata, lapp), regn_lapp, mott, "ok_tup")
    assert res.kvalitet == "2d"
    assert res.djup_per_mottagare_m["m1"] >= 0.0


@pytest.mark.feature("f3")
def test_t5_bug6_exportera_lisflood_oppningar_utan_markslag_kastar_lisfloodfel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`oppningar` utan `markslag` får aldrig ignoreras tyst utan ska kasta `LisfloodFel`."""
    geo = _geo(4, 4, dx=1.0)
    mark_z = np.full((4, 4), 10.0, dtype=np.float32)
    opp = OppningPost(
        typ="port",
        bredd_m=1.2,
        botten_rh2000=5.0,
        kalla="port",
        koordinater=((150001.5, 6576001.5), (150001.5, 6576003.5)),
    )

    with pytest.raises(LisfloodFel):
        exportera_lisflood_indata(
            mark_z,
            geo,
            regn_mm_h=50.0,
            varaktighet_s=600.0,
            ut_mapp=tmp_path / "exp_utan_slag",
            markslag=None,
            oppningar=(opp,),
        )

    rensa_lisflood_env(monkeypatch)
    mock_bin = skapa_mock_lisflood_skript(tmp_path / "bin", geo=geo)
    mott = [Mottagare("m1", "M1", 150002.0, 6576002.0, 0.10, radie_m=0.8)]
    with pytest.raises(LisfloodFel):
        LisfloodMotor(binar_sokvag=mock_bin).kor(
            {"mark_z": mark_z, "geo": geo, "oppningar": (opp,)},
            {"regn_mm": 30.0, "varaktighet_min": 10.0},
            mott,
            "map_opp_utan_slag",
        )


@pytest.mark.feature("f2", "f3")
def test_t5_felaktigt_oppning_element_kastar_lisfloodfel_och_surrogatfel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ogiltiga element i `oppningar` får inte läcka `AttributeError` eller `TypeError`."""
    geo = _geo(4, 4, dx=1.0)
    mark_z = np.full((4, 4), 10.0, dtype=np.float32)
    osakerhet_z = np.zeros((4, 4), dtype=np.float32)
    markslag = np.ones((4, 4), dtype=np.uint8)
    mott = [Mottagare("m1", "M1", 150002.0, 6576002.0, 0.10, radie_m=0.8)]
    bad_opp: tuple[object, ...] = ("bad_opp",)

    with pytest.raises(LisfloodFel):
        exportera_lisflood_indata(
            mark_z,
            geo,
            regn_mm_h=50.0,
            varaktighet_s=600.0,
            ut_mapp=tmp_path / "exp_bad_opp",
            markslag=markslag,
            oppningar=bad_opp,  # type: ignore[arg-type]
        )

    rensa_lisflood_env(monkeypatch)
    mock_bin = skapa_mock_lisflood_skript(tmp_path / "bin_bad_opp", geo=geo)
    with pytest.raises(LisfloodFel):
        LisfloodMotor(binar_sokvag=mock_bin).kor(
            {"mark_z": mark_z, "markslag": markslag, "geo": geo, "oppningar": bad_opp},
            {"regn_mm": 30.0, "varaktighet_min": 10.0},
            mott,
            "map_bad_opp",
        )

    bad_ind = MotorIndata(
        mark_z=mark_z,
        osakerhet_z=osakerhet_z,
        markslag=markslag,
        geo=geo,
        oppningar=bad_opp,
    )
    with pytest.raises(SurrogatFel):
        FlodenMotor("statisk").kor(bad_ind, {"regn_mm": 30.0}, mott, "stat_bad_opp")
    with pytest.raises(SurrogatFel):
        FlodenMotor("2d").kor(
            bad_ind,
            {"regn_mm": 30.0, "varaktighet_min": 10.0},
            mott,
            "twod_bad_opp",
        )


@pytest.mark.feature("f1")
def test_t5_bug7_extrahera_mottagardjup_avvisar_tomt_raster_och_ogiltig_geo() -> None:
    """`0x0`-raster och ogiltig `geo` i `extrahera_mottagardjup` ger `SurrogatFel`."""
    m0 = Mottagare("m0", "M0", 150000.0, 6576000.0, 0.10, radie_m=0.0)
    m1 = Mottagare("m1", "M1", 150000.0, 6576000.0, 0.10, radie_m=1.0)
    geo_0 = GeoTransformInfo(0, 0, 150000.0, 6576000.0, 1.0, 1.0, EPSG_SWEREF99_1800, "float32")
    z0 = np.zeros((0, 0), dtype=np.float32)
    s0 = np.zeros((0, 0), dtype=np.uint8)

    with pytest.raises(SurrogatFel):
        extrahera_mottagardjup(z0, s0, geo_0, [m0])
    with pytest.raises(SurrogatFel):
        extrahera_mottagardjup(z0, s0, geo_0, [m1])

    z4 = np.zeros((4, 4), dtype=np.float32)
    s4 = np.ones((4, 4), dtype=np.uint8)
    for bad_geo in (None, "bad_geo", object()):
        with pytest.raises(SurrogatFel):
            extrahera_mottagardjup(z4, s4, bad_geo, [m0])


# ---------------------------------------------------------------------------
# Grupp 2: Otestade LisfloodMotor- och exportalternativ
# ---------------------------------------------------------------------------


@pytest.mark.feature("f3")
def test_t5_lisflood_export_hojd_manning_routing_och_stangda_rander(tmp_path: Path) -> None:
    """`byggnad_hantering='hojd'`, `skriv_manning_raster`, `routing` och `oppna_rander=False`."""
    geo = _geo(4, 4, dx=1.0)
    mark_z = np.full((4, 4), 10.0, dtype=np.float32)
    mark_z[1, 1] = 12.0
    markslag = np.ones((4, 4), dtype=np.uint8)
    markslag[1, 1] = np.uint8(MARKSLAG_BYGGNAD)
    markslag[2, 2] = 4

    exp = exportera_lisflood_indata(
        mark_z,
        geo,
        regn_mm_h=45.0,
        varaktighet_s=600.0,
        ut_mapp=tmp_path / "exp_opts",
        markslag=markslag,
        byggnad_hantering="hojd",
        byggnad_hojd_m=8.5,
        skriv_manning_raster=True,
        manning_tabell={1: 0.017, 4: 0.055},
        losare_lage="routing",
        oppna_rander=False,
    )

    assert exp.bci_fil is None
    assert exp.bci_sha256 is None
    assert not (exp.modell_mapp / "modell.bci").exists()
    assert exp.manning_fil is not None and exp.manning_fil.is_file()
    assert exp.manning_sha256 is not None

    par_txt = exp.par_fil.read_text(encoding="utf-8")
    assert "manningfile     modell.man" in par_txt
    assert "routing" in par_txt
    assert "acceleration" not in par_txt
    assert "bcifile" not in par_txt
    assert "fpfric" not in par_txt

    dem_rader = exp.dem_fil.read_text(encoding="utf-8").splitlines()[6:]
    assert dem_rader[1].split()[1] == "20.5000"

    man_rader = exp.manning_fil.read_text(encoding="utf-8").splitlines()[6:]
    assert man_rader[0].split()[0] == "0.01700"
    assert man_rader[2].split()[2] == "0.05500"


@pytest.mark.feature("f3")
def test_t5_lisflood_env_var_oppningar_xllcenter_inf_och_fel_epsg(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`FLODEN_LISFLOOD_BIN` happy-path, `oppningar`-inbränning, `xllcenter`, `inf` och fel EPSG."""
    geo = _geo(4, 4, dx=1.0)
    mark_z = np.full((4, 4), 10.5, dtype=np.float32)
    mark_z[1, 1:3] = 20.0
    markslag = np.ones((4, 4), dtype=np.uint8)
    markslag[1, 1:3] = np.uint8(MARKSLAG_BYGGNAD)

    opp = OppningPost(
        typ="port",
        bredd_m=1.2,
        botten_rh2000=10.0,
        kalla="port",
        koordinater=((150001.5, 6576001.5), (150001.5, 6576003.5)),
    )
    indata_opp = MotorIndata(
        mark_z=mark_z,
        osakerhet_z=np.zeros((4, 4), dtype=np.float32),
        markslag=markslag,
        geo=geo,
        oppningar=(opp,),
    )
    arbets_rot = tmp_path / "work"
    mock_bin = skapa_mock_lisflood_skript(tmp_path / "bin_env", geo=geo)
    rensa_lisflood_env(monkeypatch)
    monkeypatch.setenv("FLODEN_LISFLOOD_BIN", str(mock_bin))

    mott = [Mottagare("port", "Port", 150001.5, 6576002.5, 0.10, radie_m=0.4)]
    motor = LisfloodMotor(arbets_rot=arbets_rot)
    sha_indata = "1" * 64
    res_ind = motor.kor(indata_opp, {"regn_mm": 30.0, "varaktighet_min": 10.0}, mott, sha_indata)
    assert res_ind.kvalitet == "2d"
    dem_ind = (arbets_rot / f"lisflood_{sha_indata[:12]}" / "modell.dem").read_text(
        encoding="utf-8"
    ).splitlines()
    assert dem_ind[7].split()[1] == "10.0000"
    assert dem_ind[7].split()[2] == "-9999.0000"

    # Tuple (bas, ProjektLapp med LappOppning) via FLODEN_LISFLOOD_BIN
    bas_ind = MotorIndata(
        mark_z=mark_z,
        osakerhet_z=np.zeros((4, 4), dtype=np.float32),
        markslag=markslag,
        geo=geo,
    )
    lapp = ProjektLapp(
        lapp_id="port_lapp",
        bas_recept=("2" * 64,),
        oppningar_nya=(
            LappOppning(
                oppning_id="p1",
                typ="port",
                koordinater=((150001.5, 6576001.5), (150001.5, 6576003.5)),
                bredd_m=1.2,
                botten_rh2000=10.0,
            ),
        ),
    )
    sha_tup = "3" * 64
    res_tup = motor.kor((bas_ind, lapp), {"regn_mm": 30.0, "varaktighet_min": 10.0}, mott, sha_tup)
    assert res_tup.djup_per_mottagare_m["port"] >= 0.0
    dem_tup = (arbets_rot / f"lisflood_{sha_tup[:12]}" / "modell.dem").read_text(
        encoding="utf-8"
    ).splitlines()
    assert dem_tup[7].split()[1] == "10.0000"

    # xllcenter / yllcenter .max-parsning
    mat_center = np.zeros((4, 4), dtype=np.float32)
    mat_center[1, 1] = 0.44
    center_fil = skriv_esri_ascii_max(
        tmp_path / "center.max", mat_center, geo, ll_typ="center"
    )
    assert las_lisflood_maxdjup(center_fil, mott)["port"] == pytest.approx(0.44, abs=1e-4)

    # ESRI ASCII inf / -inf avvisas med LisfloodFel
    for inf_str in ("inf", "-inf"):
        inf_fil = tmp_path / f"bad_{inf_str}.max"
        inf_fil.write_text(
            "\n".join(
                [
                    "ncols 4",
                    "nrows 4",
                    "xllcorner 150000.0",
                    "yllcorner 6576000.0",
                    "cellsize 1.0",
                    "NODATA_value -9999.0",
                    "0.0 0.0 0.0 0.0",
                    f"0.0 {inf_str} 0.0 0.0",
                    "0.0 0.0 0.0 0.0",
                    "0.0 0.0 0.0 0.0",
                ]
            ),
            encoding="utf-8",
        )
        with pytest.raises(LisfloodFel):
            las_lisflood_maxdjup(inf_fil, mott)

    # GeoTIFF med fel EPSG (t.ex. EPSG:3006) avvisas med LisfloodFel
    bad_tif = tmp_path / "fel_epsg.max.tif"
    with rasterio.open(
        bad_tif,
        "w",
        driver="GTiff",
        height=4,
        width=4,
        count=1,
        dtype="float32",
        crs="EPSG:3006",
        transform=from_origin(geo.x_min, geo.y_max, 1.0, 1.0),
        nodata=-9999.0,
    ) as dst:
        dst.write(np.full((4, 4), 0.1, dtype=np.float32), 1)
    with pytest.raises(LisfloodFel):
        las_lisflood_maxdjup(bad_tif, mott, geo=geo)


# ---------------------------------------------------------------------------
# Grupp 3: Otestade FlodenMotor-grenar
# ---------------------------------------------------------------------------


@pytest.mark.feature("f2")
def test_t5_floden_regnseriek4_forbered_bas_brytlinje_slant_och_2d_infiltration() -> None:
    """`RegnSerieK4`, `forbered_bas` + `LappBrytlinje` + slänt, `initialforlust_mm` + `jordart`."""
    geo = _geo(16, 16, dx=1.0)
    kol_x = np.arange(16, dtype=np.float32)
    mark_z = np.broadcast_to(12.0 - 0.1 * kol_x, (16, 16)).copy()
    mark_z[:, 11:14] = 10.0
    mark_z[0:2, :] = 13.0
    mark_z[-2:, :] = 13.0
    mark_z[:, 0:2] = 13.0
    osak = np.zeros((16, 16), dtype=np.float32)
    slag = np.ones((16, 16), dtype=np.uint8)
    bas_indata = MotorIndata(mark_z=mark_z, osakerhet_z=osak, markslag=slag, geo=geo)
    mott = [Mottagare("sanka", "Sänka", 150012.5, 6576008.5, 0.10, radie_m=0.5)]

    # 1. RegnSerieK4 direkt i både "statisk" och "2d"
    serie = skapa_regn_fran_spec(aterkomsttid_ar=100.0, varaktighet_min=10.0, klimatfaktor=1.2)
    res_k4_stat = FlodenMotor("statisk").kor(bas_indata, serie, mott, "k4_stat")
    res_k4_2d = FlodenMotor("2d", subgrid_faktor=2).kor(bas_indata, serie, mott, "k4_2d")
    assert res_k4_stat.djup_per_mottagare_m["sanka"] > 0.0
    assert res_k4_2d.djup_per_mottagare_m["sanka"] > 0.0

    # 2. forbered_bas + LappBrytlinje + slant_forhallande + referens_niva_rh2000 paritet mot full
    bas_sha = "f" * 64
    mall_paritet = ParametriseradMall(
        mall_id="paritet_bryt_slant",
        bas_recept_sha256=bas_sha,
        parametrar=(
            ParameterSpec("vall", "m", 0.0, 2.0, "vall_hojd_m"),
            ParameterSpec("terrass", "m", -0.5, 0.5, "hojdyta_delta_m"),
        ),
        geometrier={
            "vall": GeometriSpec(
                polygon=((150008.5, 6576002.0), (150008.5, 6576014.0)),
                typ="brytlinje",
                brytlinje_typ="bankkant",
            ),
            "terrass": GeometriSpec(
                polygon=_rektangel(150003.0, 6576004.0, 150006.0, 6576012.0),
                referens_niva_rh2000=11.8,
                slant_forhallande=2.0,
            ),
        },
        bas_regn_mm=60.0,
        bas_varaktighet_min=10.0,
    )
    lapp_p, regn_p = bygg_lapp_och_regn(
        mall_paritet, {"vall": 1.2, "terrass": -0.2}, bas_recept_sha256=bas_sha
    )
    till_p = tillampa_lapp(
        mark_z, osak, slag, geo, lapp_p, bas_recept_sha256=bas_sha
    )

    m_cachad = FlodenMotor("statisk")
    m_cachad.forbered_bas(bas_indata, bas_recept_sha256=bas_sha)
    res_cachad = m_cachad.kor(till_p, regn_p, mott, "par_c")

    graf_full = bygg_sankgraf(
        till_p.mark_z,
        till_p.osakerhet_z,
        till_p.markslag,
        till_p.geo,
        brytlinjer=till_p.alla_brytlinjer,
    )
    full_blaytor = blaytor_vid_mm(graf_full, regn_p["regn_mm"])
    djup_full = extrahera_mottagardjup(full_blaytor.djup_m, graf_full.markslag, geo, mott)
    assert res_cachad.djup_per_mottagare_m["sanka"] == pytest.approx(djup_full["sanka"], abs=1e-6)

    # 3. 2D initialforlust_mm > 0 + giltig jordart ("lera", "sand", int kod 3) + nollregn
    m_2d = FlodenMotor("2d", subgrid_faktor=2)
    for jord in ("lera", "sand", 3):
        res_inf = m_2d.kor(
            bas_indata,
            {
                "regn_mm": 50.0,
                "varaktighet_min": 10.0,
                "initialforlust_mm": 2.5,
                "jordart": jord,
            },
            mott,
            f"inf_{jord}",
        )
        assert res_inf.volymfel_rel is not None
        assert res_inf.volymfel_rel < 1e-12

    res_noll = m_2d.kor(
        bas_indata,
        {
            "regn_mm": 0.0,
            "varaktighet_min": 10.0,
            "initialforlust_mm": 5.0,
            "jordart": "sand",
        },
        mott,
        "noll_inf",
    )
    assert res_noll.djup_per_mottagare_m["sanka"] == 0.0
    assert res_noll.volymfel_rel == 0.0

    # 4. regn_mm_h=None fallback-fälla och okänd int jordart=99 -> SurrogatFel
    for motor in (FlodenMotor("statisk"), m_2d):
        with pytest.raises(SurrogatFel):
            motor.kor(
                bas_indata,
                {"regn_mm_h": None, "varaktighet_min": 10.0},
                mott,
                "none_regn",
            )
    with pytest.raises(SurrogatFel):
        m_2d.kor(
            bas_indata,
            {
                "regn_mm": 40.0,
                "varaktighet_min": 10.0,
                "initialforlust_mm": 1.0,
                "jordart": 99,
            },
            mott,
            "bad_jord_99",
        )


# ---------------------------------------------------------------------------
# Grupp 4: Geometri- och hörnfall i param_lapp.py & kontrakt.py
# ---------------------------------------------------------------------------


@pytest.mark.feature("f4", "f1")
def test_t5_hardgjord_u_polygon_bisektion_och_extrahera_fyra_horn_minus_noll() -> None:
    """Icke-konvex U-polygon `hardgjord_andel` + 4 exakta bbox-hörn med `-0.0` normaliserat."""
    # Krokad U-polygon med 2 armar mot öster
    u_poly = (
        (150000.0, 6576000.0),
        (150010.0, 6576000.0),
        (150010.0, 6576003.0),
        (150003.0, 6576003.0),
        (150003.0, 6576007.0),
        (150010.0, 6576007.0),
        (150010.0, 6576010.0),
        (150000.0, 6576010.0),
    )
    total_area = float(Polygon(u_poly).area)
    mall = ParametriseradMall(
        mall_id="u_bisektion",
        bas_recept_sha256="u" * 64,
        parametrar=(ParameterSpec("andel", "andel", 0.0, 1.0, "hardgjord_andel"),),
        geometrier={"andel": u_poly},
    )
    for fraktion in (0.0, 1e-6, 0.1, 0.333333, 0.85, 0.999999, 1.0):
        lapp, _ = bygg_lapp_och_regn(mall, {"andel": fraktion})
        assert ProjektLapp.fran_dict(lapp.till_dict()) == lapp
        hard_area = 0.0
        for ms in lapp.markslag_andringar:
            poly = Polygon(ms.polygon)
            assert len(poly.interiors) == 0
            if ms.markslag == 1:
                hard_area += float(poly.area)
        assert abs(hard_area / total_area - fraktion) < 1e-6

    # 4 exakta bbox-hörn med radie_m=0.0 och negativ noll (-0.0 -> +0.0)
    geo = _geo(4, 4, dx=1.0)
    djup = np.array(
        [
            [-0.0, 0.0, 0.0, 0.2],
            [0.0, 0.0, 0.0, 0.0],
            [0.0, 0.0, 0.0, 0.0],
            [0.3, 0.0, 0.0, 0.4],
        ],
        dtype=np.float32,
    )
    slag = np.ones((4, 4), dtype=np.uint8)
    x_min, x_max = geo.x_min, geo.x_min + geo.bredd * geo.pixelstorlek_x
    y_max, y_min = geo.y_max, geo.y_max - geo.hojd * geo.pixelstorlek_y
    mott_horn = [
        Mottagare("nw", "NV", x_min, y_max, 0.1, radie_m=0.0),
        Mottagare("ne", "NO", x_max, y_max, 0.1, radie_m=0.0),
        Mottagare("sw", "SV", x_min, y_min, 0.1, radie_m=0.0),
        Mottagare("se", "SO", x_max, y_min, 0.1, radie_m=0.0),
    ]
    ut = extrahera_mottagardjup(djup, slag, geo, mott_horn)
    assert ut["nw"] == 0.0
    assert math.copysign(1.0, ut["nw"]) > 0.0
    assert ut["ne"] == pytest.approx(0.2, abs=1e-6)
    assert ut["sw"] == pytest.approx(0.3, abs=1e-6)
    assert ut["se"] == pytest.approx(0.4, abs=1e-6)


# ---------------------------------------------------------------------------
# Grupp 5: Urval-, dataset-export- och CLI-kantfall
# ---------------------------------------------------------------------------


@pytest.mark.feature("f5", "f6")
def test_t5_urval_konstant_diskret_dataset_blandad_ord_och_cli_guldheden_pa_a1(
    tmp_path: Path,
) -> None:
    """1D diskret `antal > len(nivaer)`, konstant+villkor, `mottagare=None` och CLI fel-mall."""
    # 1. LatinHypercubeUrval(scramble=False) 1D diskret med antal > len(nivaer)
    class _Diskret1DRum:
        parametrar = (
            ParameterSpec("n", "m", 0.1, 0.9, "vall_hojd_m", nivaer=(0.1, 0.5, 0.9)),
        )
        villkor = ()

    rum_1d: DesignRum = _Diskret1DRum()
    pts_1d = LatinHypercubeUrval(slumpfro=42, scramble=False).valj_punkter(rum_1d, 5)
    assert len(pts_1d) == 5
    assert all(p["n"] in (0.1, 0.5, 0.9) for p in pts_1d)

    # 2. Konstant parameter + linjärt villkor
    poly = _rektangel(150002.0, 6576002.0, 150006.0, 6576006.0)
    mall_konst = ParametriseradMall(
        mall_id="konst_villkor",
        bas_recept_sha256="k" * 64,
        parametrar=(
            ParameterSpec("konst", "-", 1.2, 1.2, "klimatfaktor"),
            ParameterSpec("vall", "m", 0.0, 1.0, "vall_hojd_m"),
        ),
        villkor=(
            ByggbarhetsVillkor(
                namn="tak",
                beskrivning="konst + vall <= 1.7",
                koefficienter={"konst": 1.0, "vall": 1.0},
                max_summa=1.7,
            ),
        ),
        geometrier={"vall": poly},
    )
    for strat in (SlumpatUrval(slumpfro=11), LatinHypercubeUrval(slumpfro=11)):
        pts_k = strat.valj_punkter(mall_konst, 4)
        assert len(pts_k) == 4
        assert all(p["konst"] == 1.2 and p["vall"] <= 0.5 + 1e-12 for p in pts_k)

    # 3. skriv_forskningsdataset(mottagare=None) med blandad nyckelordning & alla volymfel=None
    r1 = MotorResultat(
        motor_namn="lisflood",
        kvalitet="2d",
        punkt_sha256="p1",
        djup_per_mottagare_m={"b": 0.2, "a": 0.1},
        kortid_s=1.0,
        volymfel_rel=None,
    )
    r2 = MotorResultat(
        motor_namn="lisflood",
        kvalitet="2d",
        punkt_sha256="p2",
        djup_per_mottagare_m={"a": 0.3, "b": 0.4},
        kortid_s=1.5,
        volymfel_rel=None,
    )
    ut_mix = tmp_path / "mix_export"
    filer = skriv_forskningsdataset([r1, r2], mall_konst, ut_mix, punkter=None, mottagare=None)
    tab = pq.read_table(filer["dataset_parquet"])
    assert tab.column_names == [
        "punkt_sha256",
        "motor_namn",
        "kvalitet",
        "djup_b_m",
        "djup_a_m",
        "kortid_s",
        "volymfel_rel",
        "antal_varningar",
    ]
    assert tab.to_pylist()[1]["djup_a_m"] == pytest.approx(0.3)
    assert tab.to_pylist()[1]["djup_b_m"] == pytest.approx(0.4)
    man = las_manifest(filer["run"])
    assert man.matvarden["volymfel_max_rel"] is None

    # 4. CLI --mall-typ guldheden mot A1 -> mottagare utanför ruta -> exit code 2
    proc = _kor_pilot_cli(
        [
            "--k1-mapp",
            str(A1_INDATA_MAPP),
            "--ut-mapp",
            str(tmp_path / "fel_mall_a1"),
            "--mall-typ",
            "guldheden",
            "--antal-punkter",
            "1",
            "--endast-statisk",
        ]
    )
    assert proc.returncode == 2
    assert "Fel:" in proc.stderr


# ---------------------------------------------------------------------------
# Grupp 6: Iter 3 gräns- och felinpackningsregressioner (M4.3)
# ---------------------------------------------------------------------------


@pytest.mark.feature("f1", "f2")
def test_t5_floden_2d_och_statisk_avvisar_trasig_geo_pixelstorlek_och_brytlinjer() -> None:
    """`FlodenMotor` ('statisk' och '2d') kastar `SurrogatFel` vid dålig `geo`/`brytlinjer`."""
    z4 = np.full((4, 4), 10.0, dtype=np.float32)
    osak4 = np.zeros((4, 4), dtype=np.float32)
    s4 = np.ones((4, 4), dtype=np.uint8)
    g = _geo(4, 4, dx=1.0)
    mott = [Mottagare("m1", "M1", 150002.0, 6576002.0, 0.10, radie_m=0.8)]

    ind_bad_bryt = MotorIndata(
        mark_z=z4,
        osakerhet_z=osak4,
        markslag=s4,
        geo=g,
        brytlinjer=("bad_bryt",),
    )
    with pytest.raises(SurrogatFel):
        FlodenMotor("statisk").kor(ind_bad_bryt, {"regn_mm": 30.0}, mott, "stat_bad_bryt")
    with pytest.raises(SurrogatFel):
        FlodenMotor("2d").kor(
            ind_bad_bryt,
            {"regn_mm": 30.0, "varaktighet_min": 10.0},
            mott,
            "2d_bad_bryt",
        )

    for bad_geo in (
        None,
        "bad",
        SimpleNamespace(
            hojd=4,
            bredd=4,
            pixelstorlek_x=0.0,
            pixelstorlek_y=1.0,
            x_min=150000.0,
            y_max=6576004.0,
        ),
        SimpleNamespace(
            hojd=4,
            bredd=4,
            pixelstorlek_x=1.0,
            pixelstorlek_y=-1.0,
            x_min=150000.0,
            y_max=6576004.0,
        ),
        SimpleNamespace(
            hojd=4,
            bredd=4,
            pixelstorlek_x=float("nan"),
            pixelstorlek_y=1.0,
            x_min=150000.0,
            y_max=6576004.0,
        ),
    ):
        duck = SimpleNamespace(mark_z=z4, osakerhet_z=osak4, markslag=s4, geo=bad_geo)
        with pytest.raises(SurrogatFel):
            FlodenMotor("statisk").kor(duck, {"regn_mm": 30.0}, mott, "stat_bad_geo")  # type: ignore[arg-type]
        with pytest.raises(SurrogatFel):
            FlodenMotor("2d").kor(
                duck,  # type: ignore[arg-type]
                {"regn_mm": 30.0, "varaktighet_min": 10.0},
                mott,
                "2d_bad_geo",
            )


@pytest.mark.feature("f3")
def test_t5_exportera_lisflood_avvisar_ogiltig_geo_ut_mapp_och_manning_tabell(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`exportera_lisflood_indata` kastar `LisfloodFel` för trasig `geo`, `ut_mapp` & `manning`."""
    z4 = np.full((4, 4), 10.0, dtype=np.float32)
    s4 = np.ones((4, 4), dtype=np.uint8)
    g = _geo(4, 4, dx=1.0)

    for bad_geo in (
        None,
        "bad",
        GeoTransformInfo(0, 0, 150000.0, 6576000.0, 1.0, 1.0, EPSG_SWEREF99_1800, "float32"),
        GeoTransformInfo(4, 4, 150000.0, 6576004.0, 0.0, 1.0, EPSG_SWEREF99_1800, "float32"),
    ):
        with pytest.raises(LisfloodFel):
            exportera_lisflood_indata(
                z4,
                bad_geo,  # type: ignore[arg-type]
                regn_mm_h=30.0,
                varaktighet_s=600.0,
                ut_mapp=tmp_path / "bad_geo_ut",
            )

    rensa_ut = tmp_path / "cwd_skydd"
    rensa_ut.mkdir()
    monkeypatch.chdir(rensa_ut)
    for bad_ut in ("", "   ", Path("   "), None, 123):
        with pytest.raises(LisfloodFel):
            exportera_lisflood_indata(
                z4,
                g,
                regn_mm_h=30.0,
                varaktighet_s=600.0,
                ut_mapp=bad_ut,  # type: ignore[arg-type]
            )
    assert list(rensa_ut.iterdir()) == []

    for bad_tabell in (
        {"bad": 0.03},
        {True: 0.03},
        {1.5: 0.03},
        {1: 0.0},
        {1: float("nan")},
    ):
        with pytest.raises(LisfloodFel):
            exportera_lisflood_indata(
                z4,
                g,
                regn_mm_h=30.0,
                varaktighet_s=600.0,
                ut_mapp=tmp_path / "bad_manning",
                markslag=s4,
                skriv_manning_raster=True,
                manning_tabell=bad_tabell,  # type: ignore[arg-type]
            )


@pytest.mark.feature("f1", "f2", "f3")
def test_t5_kontrakt_motorindata_och_mottagare_typvalidering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`MotorIndata`, `extrahera_mottagardjup` och motorer avvisar felaktiga typer med rätt fel."""
    z4 = np.full((4, 4), 10.0, dtype=np.float32)
    osak4 = np.zeros((4, 4), dtype=np.float32)
    s4 = np.ones((4, 4), dtype=np.uint8)
    g = _geo(4, 4, dx=1.0)

    with pytest.raises(SurrogatFel):
        MotorIndata(
            mark_z=[[1.0]],  # type: ignore[arg-type]
            osakerhet_z=np.zeros((1, 1), dtype=np.float32),
            markslag=np.ones((1, 1), dtype=np.uint8),
            geo=_geo(1, 1, dx=1.0),
        )
    for bad_geo in (
        None,
        "bad",
        SimpleNamespace(hojd="bad", bredd=4, pixelstorlek_x=1.0, pixelstorlek_y=1.0),
        SimpleNamespace(hojd=True, bredd=4, pixelstorlek_x=1.0, pixelstorlek_y=1.0),
        SimpleNamespace(hojd=4, bredd=4, pixelstorlek_x=0.0, pixelstorlek_y=1.0),
        SimpleNamespace(hojd=4, bredd=4),
    ):
        with pytest.raises(SurrogatFel):
            MotorIndata(mark_z=z4, osakerhet_z=osak4, markslag=s4, geo=bad_geo)

    for bad_mott in (["bad_mott"], "bad_mott", None, 123):
        with pytest.raises(SurrogatFel):
            extrahera_mottagardjup(z4, s4, g, bad_mott)  # type: ignore[arg-type]

    ind_ok = MotorIndata(mark_z=z4, osakerhet_z=osak4, markslag=s4, geo=g)
    rensa_lisflood_env(monkeypatch)
    mock_bin = skapa_mock_lisflood_skript(tmp_path / "bin_bad_mott", geo=g)
    with pytest.raises(LisfloodFel):
        LisfloodMotor(binar_sokvag=mock_bin).kor(
            ind_ok,
            {"regn_mm": 30.0, "varaktighet_min": 10.0},
            ["bad_mott"],  # type: ignore[list-item]
            "bad_mott_lf",
        )
    with pytest.raises(SurrogatFel):
        FlodenMotor("statisk").kor(
            ind_ok,
            {"regn_mm": 30.0},
            ["bad_mott"],  # type: ignore[list-item]
            "bad_mott_fl",
        )


# ---------------------------------------------------------------------------
# Grupp 7: Iter 4 gräns- och felinpackningsregressioner (M4.3)
# ---------------------------------------------------------------------------


@pytest.mark.feature("f1", "f2")
def test_t5_geo_none_koordinater_kastar_surrogatfel_ej_assertion() -> None:
    """`geo` med `x_min=None` eller `y_max=None` kastar `SurrogatFel` (aldrig `AssertionError`)."""
    z4 = np.full((4, 4), 10.0, dtype=np.float32)
    osak4 = np.zeros((4, 4), dtype=np.float32)
    s4 = np.ones((4, 4), dtype=np.uint8)
    mott = [Mottagare("m1", "M1", 150002.0, 6576002.0, 0.10, radie_m=0.8)]

    for bad_geo in (
        SimpleNamespace(
            hojd=4, bredd=4, pixelstorlek_x=1.0, pixelstorlek_y=1.0, x_min=None, y_max=6576004.0
        ),
        SimpleNamespace(
            hojd=4, bredd=4, pixelstorlek_x=1.0, pixelstorlek_y=1.0, x_min=150000.0, y_max=None
        ),
        SimpleNamespace(
            hojd=4, bredd=4, pixelstorlek_x=1.0, pixelstorlek_y=1.0, x_min=None, y_max=None
        ),
    ):
        with pytest.raises(SurrogatFel):
            extrahera_mottagardjup(z4, s4, bad_geo, mott)
        duck = SimpleNamespace(mark_z=z4, osakerhet_z=osak4, markslag=s4, geo=bad_geo)
        with pytest.raises(SurrogatFel):
            FlodenMotor("statisk").forbered_bas(duck, bas_recept_sha256="a" * 64)  # type: ignore[arg-type]
        with pytest.raises(SurrogatFel):
            FlodenMotor("statisk").kor(duck, {"regn_mm": 30.0}, mott, "none_xy_stat")  # type: ignore[arg-type]
        with pytest.raises(SurrogatFel):
            FlodenMotor("2d").kor(
                duck,  # type: ignore[arg-type]
                {"regn_mm": 30.0, "varaktighet_min": 10.0},
                mott,
                "none_xy_2d",
            )


@pytest.mark.feature("f1")
def test_t5_extrahera_mottagardjup_avvisar_ogiltiga_array_dtypes() -> None:
    """`extrahera_mottagardjup` avvisar sträng/bool/float-dtypes i `djup_m` och `markslag`."""
    z4 = np.full((4, 4), 0.25, dtype=np.float32)
    s4 = np.ones((4, 4), dtype=np.uint8)
    g = _geo(4, 4, dx=1.0)
    m_rad = [Mottagare("m1", "M1", 150002.5, 6576002.5, 0.10, radie_m=0.8)]
    m_punkt = [Mottagare("m0", "M0", 150002.5, 6576002.5, 0.10, radie_m=0.0)]

    for bad_djup in (
        np.array([["bad"] * 4] * 4),
        np.full((4, 4), True, dtype=np.bool_),
        np.full((4, 4), object(), dtype=object),
    ):
        for m in (m_rad, m_punkt):
            with pytest.raises(SurrogatFel):
                extrahera_mottagardjup(bad_djup, s4, g, m)  # type: ignore[arg-type]

    for bad_slag in (
        np.array([["bad"] * 4] * 4),
        np.full((4, 4), True, dtype=np.bool_),
        np.full((4, 4), 1.0, dtype=np.float64),
    ):
        for m in (m_rad, m_punkt):
            with pytest.raises(SurrogatFel):
                extrahera_mottagardjup(z4, bad_slag, g, m)  # type: ignore[arg-type]


@pytest.mark.feature("f3")
def test_t5_lisflood_manning_inf_och_las_max_felinpackning(tmp_path: Path) -> None:
    """`manning_tabell` +/-inf och ogiltiga `.max`-indata/icke-UTF-8 kastar `LisfloodFel`."""
    z4 = np.full((4, 4), 10.0, dtype=np.float32)
    s4 = np.ones((4, 4), dtype=np.uint8)
    g = _geo(4, 4, dx=1.0)
    mott = [Mottagare("m1", "M1", 150002.5, 6576002.5, 0.10, radie_m=0.4)]

    for kod_inf in (float("inf"), float("-inf")):
        with pytest.raises(LisfloodFel):
            exportera_lisflood_indata(
                z4,
                g,
                regn_mm_h=30.0,
                varaktighet_s=600.0,
                ut_mapp=tmp_path / "inf_manning",
                markslag=s4,
                skriv_manning_raster=True,
                manning_tabell={kod_inf: 0.03},  # type: ignore[dict-item]
            )

    binar_max = tmp_path / "trasig.max"
    binar_max.write_bytes(b"\xff\xfe\x00\x80trasigt")
    for bad_fil in (None, 123, "", "   ", Path(""), Path("."), binar_max):
        with pytest.raises(LisfloodFel):
            las_lisflood_maxdjup(bad_fil, mott)  # type: ignore[arg-type]
        with pytest.raises(LisfloodFel):
            las_lisflood_max_raster(bad_fil)  # type: ignore[arg-type]
        with pytest.raises(LisfloodFel):
            las_esri_ascii_raster(bad_fil)  # type: ignore[arg-type]


@pytest.mark.feature("f3", "f5")
def test_t5_ut_mapp_avvisar_tom_och_cwd_path_men_tillater_relativ_undermapp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`exportera_lisflood_indata` och `skriv_forskningsdataset` skyddar CWD mot tom/`.`."""
    z4 = np.full((4, 4), 10.0, dtype=np.float32)
    g = _geo(4, 4, dx=1.0)
    poly = _rektangel(150002.0, 6576002.0, 150006.0, 6576006.0)
    mall = ParametriseradMall(
        mall_id="cwd_skydd_mall",
        bas_recept_sha256="c" * 64,
        parametrar=(ParameterSpec("vall", "m", 0.0, 1.0, "vall_hojd_m"),),
        geometrier={"vall": poly},
    )
    res_ok = [
        MotorResultat(
            motor_namn="floden_statisk",
            kvalitet="statisk",
            punkt_sha256="p1",
            djup_per_mottagare_m={"m1": 0.1},
            kortid_s=0.1,
            volymfel_rel=0.0,
        )
    ]

    cwd_skydd = tmp_path / "ren_cwd"
    cwd_skydd.mkdir()
    monkeypatch.chdir(cwd_skydd)

    for bad_ut in (
        "",
        "   ",
        ".",
        "./",
        "sub/..",
        Path(""),
        Path("."),
        Path("./"),
        Path("   "),
        Path("sub/.."),
        None,
        123,
    ):
        with pytest.raises(LisfloodFel):
            exportera_lisflood_indata(
                z4,
                g,
                regn_mm_h=30.0,
                varaktighet_s=600.0,
                ut_mapp=bad_ut,  # type: ignore[arg-type]
            )
        with pytest.raises(SurrogatFel):
            skriv_forskningsdataset(res_ok, mall, bad_ut)  # type: ignore[arg-type]

    assert list(cwd_skydd.iterdir()) == []

    # Giltiga relativa undermappar fungerar fortfarande normalt
    exp_rel = exportera_lisflood_indata(
        z4,
        g,
        regn_mm_h=30.0,
        varaktighet_s=600.0,
        ut_mapp="./lf_rel_sub",
    )
    assert exp_rel.dem_fil.is_file()
    ds_rel = skriv_forskningsdataset(res_ok, mall, Path("ds_rel_sub"))
    assert ds_rel["dataset_parquet"].is_file()


# ---------------------------------------------------------------------------
# Grupp 8: Iter 5 strikt dtype-, NUL-byte- och extra_parametrar-validering (M4.3)
# ---------------------------------------------------------------------------


@pytest.mark.feature("f1", "f2", "f3")
def test_t5_motorindata_och_floden_avvisar_ogiltiga_dtypes_for_z_markslag_och_mask() -> None:
    """`MotorIndata` och `FlodenMotor` avvisar bool/str/complex/float-markslag och str-mask."""
    z4 = np.full((4, 4), 10.0, dtype=np.float32)
    osak4 = np.zeros((4, 4), dtype=np.float32)
    s4 = np.ones((4, 4), dtype=np.uint8)
    g = _geo(4, 4, dx=1.0)
    mott = [Mottagare("m1", "M1", 150002.0, 6576002.0, 0.10, radie_m=0.8)]

    bool_arr = np.full((4, 4), True, dtype=np.bool_)
    str_arr = np.array([["1.0"] * 4] * 4)
    complex_arr = np.full((4, 4), 1.0 + 0.0j, dtype=np.complex64)
    obj_arr = np.full((4, 4), 1.0, dtype=object)
    float_slag = np.full((4, 4), 1.5, dtype=np.float32)

    for bad_num in (bool_arr, str_arr, complex_arr, obj_arr):
        with pytest.raises(SurrogatFel):
            MotorIndata(mark_z=bad_num, osakerhet_z=osak4, markslag=s4, geo=g)  # type: ignore[arg-type]
        with pytest.raises(SurrogatFel):
            MotorIndata(mark_z=z4, osakerhet_z=bad_num, markslag=s4, geo=g)  # type: ignore[arg-type]

    for bad_slag in (float_slag, bool_arr, str_arr, complex_arr, obj_arr):
        with pytest.raises(SurrogatFel):
            MotorIndata(mark_z=z4, osakerhet_z=osak4, markslag=bad_slag, geo=g)  # type: ignore[arg-type]

    for bad_mask in (str_arr, s4, z4, obj_arr):
        with pytest.raises(SurrogatFel):
            MotorIndata(
                mark_z=z4,
                osakerhet_z=osak4,
                markslag=s4,
                geo=g,
                recipient_mask=bad_mask,  # type: ignore[arg-type]
            )
        duck_mask = SimpleNamespace(
            mark_z=z4, osakerhet_z=osak4, markslag=s4, geo=g, recipient_mask=bad_mask
        )
        with pytest.raises(SurrogatFel):
            FlodenMotor("statisk").kor(duck_mask, {"regn_mm": 30.0}, mott, "bad_mask_stat")  # type: ignore[arg-type]
        with pytest.raises(SurrogatFel):
            FlodenMotor("2d").kor(
                duck_mask,  # type: ignore[arg-type]
                {"regn_mm": 30.0, "varaktighet_min": 10.0},
                mott,
                "bad_mask_2d",
            )

    for bad_num in (bool_arr, str_arr, complex_arr, obj_arr):
        duck_z = SimpleNamespace(mark_z=bad_num, osakerhet_z=osak4, markslag=s4, geo=g)
        with pytest.raises(SurrogatFel):
            FlodenMotor("statisk").kor(duck_z, {"regn_mm": 30.0}, mott, "bad_z_stat")  # type: ignore[arg-type]

    # Giltiga float64/int32/uint8/bool-indata ska fortsatt fungera
    ind_ok = MotorIndata(
        mark_z=z4.astype(np.float64),  # type: ignore[arg-type]
        osakerhet_z=np.zeros((4, 4), dtype=np.int32),  # type: ignore[arg-type]
        markslag=np.ones((4, 4), dtype=np.int32),  # type: ignore[arg-type]
        geo=g,
        recipient_mask=np.zeros((4, 4), dtype=np.bool_),
    )
    res_ok = FlodenMotor("statisk").kor(ind_ok, {"regn_mm": 30.0}, mott, "ok_dtypes_floden")
    assert res_ok.djup_per_mottagare_m["m1"] >= 0.0


@pytest.mark.feature("f3")
def test_t5_lisflood_kor_avvisar_bool_str_och_float_dtypes_i_alla_tre_indatagrenar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`LisfloodMotor.kor` avvisar ogiltiga dtypes för RasterUnderlag, tuple & Mapping."""
    rensa_lisflood_env(monkeypatch)
    g = _geo(4, 4, dx=1.0)
    mock_bin = skapa_mock_lisflood_skript(tmp_path / "bin_dtypes", geo=g)
    motor = LisfloodMotor(binar_sokvag=mock_bin)
    mott = [Mottagare("m1", "M1", 150002.0, 6576002.0, 0.10, radie_m=0.8)]
    regn = {"regn_mm": 30.0, "varaktighet_min": 10.0}

    z4 = np.full((4, 4), 10.0, dtype=np.float32)
    osak4 = np.zeros((4, 4), dtype=np.float32)
    s4 = np.ones((4, 4), dtype=np.uint8)
    bool_arr = np.full((4, 4), True, dtype=np.bool_)
    str_arr = np.array([["1.0"] * 4] * 4)
    complex_arr = np.full((4, 4), 1.0 + 0.0j, dtype=np.complex64)
    obj_arr = np.full((4, 4), 1.0, dtype=object)
    float_slag = np.full((4, 4), 1.5, dtype=np.float32)

    mall = ParametriseradMall(
        mall_id="lf_dtype_mall",
        bas_recept_sha256="d" * 64,
        parametrar=(ParameterSpec("vall", "m", 0.0, 1.0, "vall_hojd_m"),),
        geometrier={"vall": _rektangel(150001.0, 6576001.0, 150003.0, 6576003.0)},
    )
    lapp, regn_lapp = bygg_lapp_och_regn(mall, {"vall": 0.2}, bas_recept_sha256="d" * 64)

    for bad_z in (bool_arr, str_arr, complex_arr, obj_arr):
        duck_z = SimpleNamespace(mark_z=bad_z, osakerhet_z=osak4, markslag=s4, geo=g)
        with pytest.raises(LisfloodFel):
            motor.kor(duck_z, regn, mott, "lf_duck_bad_z")  # type: ignore[arg-type]
        with pytest.raises(LisfloodFel):
            motor.kor((duck_z, lapp), regn_lapp, mott, "lf_tup_bad_z")
        with pytest.raises(LisfloodFel):
            motor.kor({"mark_z": bad_z, "markslag": s4, "geo": g}, regn, mott, "lf_map_bad_z")

    duck_oz = SimpleNamespace(mark_z=z4, osakerhet_z=bool_arr, markslag=s4, geo=g)
    with pytest.raises(LisfloodFel):
        motor.kor((duck_oz, lapp), regn_lapp, mott, "lf_tup_bad_oz")

    for bad_slag in (float_slag, bool_arr, str_arr, complex_arr, obj_arr):
        duck_s = SimpleNamespace(mark_z=z4, osakerhet_z=osak4, markslag=bad_slag, geo=g)
        with pytest.raises(LisfloodFel):
            motor.kor(duck_s, regn, mott, "lf_duck_bad_slag")  # type: ignore[arg-type]
        with pytest.raises(LisfloodFel):
            motor.kor((duck_s, lapp), regn_lapp, mott, "lf_tup_bad_slag")
        with pytest.raises(LisfloodFel):
            motor.kor({"mark_z": z4, "markslag": bad_slag, "geo": g}, regn, mott, "lf_map_bad_slag")

    # Giltiga float64/int32-indata ska fungera över samtliga tre grenar
    ind_f64 = MotorIndata(
        mark_z=z4.astype(np.float64),  # type: ignore[arg-type]
        osakerhet_z=osak4.astype(np.float64),  # type: ignore[arg-type]
        markslag=s4.astype(np.int32),  # type: ignore[arg-type]
        geo=g,
    )
    assert motor.kor(ind_f64, regn, mott, "lf_ok_ind").djup_per_mottagare_m["m1"] >= 0.0
    assert (
        motor.kor((ind_f64, lapp), regn_lapp, mott, "lf_ok_tup").djup_per_mottagare_m["m1"]
        >= 0.0
    )
    assert (
        motor.kor(
            {"mark_z": z4.astype(np.int32), "markslag": s4.astype(np.int32), "geo": g},
            regn,
            mott,
            "lf_ok_map",
        ).djup_per_mottagare_m["m1"]
        >= 0.0
    )


@pytest.mark.feature("f3", "f5")
def test_t5_nul_byte_sokvagar_och_skriv_forskningsdataset_extra_parametrar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """NUL-byte i sökvägar och ogiltiga `extra_parametrar`/manifestfel avvisas strikt."""
    z4 = np.full((4, 4), 10.0, dtype=np.float32)
    g = _geo(4, 4, dx=1.0)
    mott = [Mottagare("m1", "M1", 150002.0, 6576002.0, 0.10, radie_m=0.8)]
    mall = ParametriseradMall(
        mall_id="nul_extra_mall",
        bas_recept_sha256="e" * 64,
        parametrar=(ParameterSpec("vall", "m", 0.0, 1.0, "vall_hojd_m"),),
        geometrier={"vall": _rektangel(150001.0, 6576001.0, 150003.0, 6576003.0)},
    )
    res_ok = [
        MotorResultat(
            motor_namn="floden_statisk",
            kvalitet="statisk",
            punkt_sha256="p1",
            djup_per_mottagare_m={"m1": 0.1},
            kortid_s=0.1,
            volymfel_rel=0.0,
        )
    ]

    for bad_nul in (tmp_path / "bad\x00dir", "bad\x00dir"):
        with pytest.raises(LisfloodFel):
            exportera_lisflood_indata(
                z4, g, regn_mm_h=30.0, varaktighet_s=600.0, ut_mapp=bad_nul
            )
        with pytest.raises(LisfloodFel):
            LisfloodMotor(arbets_rot=bad_nul)
        with pytest.raises(LisfloodFel):
            LisfloodMotor(binar_sokvag=bad_nul)
        with pytest.raises(SurrogatFel):
            skriv_forskningsdataset(res_ok, mall, bad_nul)

    rensa_lisflood_env(monkeypatch)
    mock_bin = skapa_mock_lisflood_skript(tmp_path / "bin_nul", geo=g)
    with pytest.raises(LisfloodFel):
        LisfloodMotor(binar_sokvag=mock_bin, arbets_rot=tmp_path / "ok_rot").kor(
            {"mark_z": z4, "geo": g},
            {"regn_mm": 30.0, "varaktighet_min": 10.0},
            mott,
            "sha\x00nul",
        )

    # Ogiltiga extra_parametrar och manifestfel i skriv_forskningsdataset -> SurrogatFel
    for idx, bad_extra in enumerate(
        (
            {"k": object()},
            {"k": float("nan")},
            {"k": float("inf")},
            {123: "v"},
            {" ": "v"},
        )
    ):
        with pytest.raises(SurrogatFel):
            skriv_forskningsdataset(
                res_ok,
                mall,
                tmp_path / f"bad_extra_{idx}",
                extra_parametrar=bad_extra,  # type: ignore[arg-type]
            )

    with pytest.raises(SurrogatFel):
        skriv_forskningsdataset(
            res_ok,
            mall,
            tmp_path / "bad_kodversion",
            kodversion="   ",
        )
