"""Deterministiska regressionstester för K-B4 (`NaN` i K1 v2 i `karna.geometri.tillampa`)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from karna.geometri.rasterfil import las_raster, skriv_raster
from karna.geometri.tillampa import (
    _polygon,
    _rivning_markslag,
    _rutmask_polygon,
    _tal,
    tillampa_pa_v2_ruta,
)
from karna.k9_till_k1 import _linje, _ring, k9_till_lapp
from karna.k9_till_k1 import _tal as k9_tal
from karna.scenario import Andring, Planscenario, ScenarioFel
from lapp.kontrakt import HojdYta, ProjektLapp
from markmodell.byggnadsregister import ByggnadsPost, skriv_byggnader_gpkg
from markmodell.hinder_oppningar import BYGGNAD, brann_in_byggnader
from markmodell.rutnat import Ruta
from testsvit.k1_io import EPSG_SWEREF99_1800, GeoTransformInfo


def _skapa_v2_ruta_med_nan(mapp: Path) -> tuple[Path, GeoTransformInfo, int]:
    """Bygger en 20×20 K1 v2-ruta med 40 `NaN`-celler (t.ex. kust/saknad laser)."""
    mapp.mkdir(parents=True, exist_ok=True)
    h, b = 20, 20
    dx = 0.5
    x_min, y_max = 150000.0, 6580010.0
    geo = GeoTransformInfo(
        bredd=b,
        hojd=h,
        x_min=x_min,
        y_max=y_max,
        pixelstorlek_x=dx,
        pixelstorlek_y=dx,
        epsg=EPSG_SWEREF99_1800,
        dtype="float32",
    )
    mark = np.full((h, b), 10.0, dtype=np.float32)
    mark[:2, :] = np.nan  # 40 NaN-celler längs norra kanten
    terrang = mark.copy()
    osak = np.full((h, b), 0.03, dtype=np.float32)
    osak[:2, :] = np.nan
    slag = np.full((h, b), 1, dtype=np.uint8)

    skriv_raster(mapp / "mark.tif", mark, geo)
    skriv_raster(mapp / "terrang.tif", terrang, geo)
    skriv_raster(mapp / "osakerhet.tif", osak, geo)
    skriv_raster(mapp / "markslag.tif", slag, geo)
    skriv_byggnader_gpkg(
        mapp / "byggnader.gpkg",
        (),
        (geo.x_min, geo.y_min, geo.x_max, geo.y_max),
    )
    (mapp / "recept.json").write_text(
        json.dumps({"kontrakt": "K1/v2", "ruta_id": "mm_nan", "installningar": {"k1_version": 2}}),
        encoding="utf-8",
    )
    return mapp, geo, 40


def test_kb4_tom_andring_pa_v2_ruta_med_nan_ger_andrad_false(tmp_path: Path) -> None:
    """Tom K9-ändring och ändring utanför rutan på NaN-ruta ger `False` (cache bevaras)."""
    bas, _geo, _n_nan = _skapa_v2_ruta_med_nan(tmp_path / "bas")

    # 1. Helt tom ändring
    ut1 = tmp_path / "ut_tom"
    andrad1 = tillampa_pa_v2_ruta(
        bas,
        ut1,
        lapp=None,
        sektioner=None,
        geometri=(),
        bas_recept_sha256="a" * 64,
    )
    assert andrad1 is False
    assert not ut1.exists()

    # 2. Lapp med höjdyta utanför rutans bbox
    lapp_utanfor = ProjektLapp(
        lapp_id="utanfor",
        bas_recept=("a" * 64,),
        hojdytor=(
            HojdYta(
                yta_id="h-borta",
                polygon=(
                    (150500.0, 6580500.0),
                    (150510.0, 6580500.0),
                    (150510.0, 6580510.0),
                    (150500.0, 6580510.0),
                ),
                hojd_rh2000=12.0,
            ),
        ),
    )
    ut2 = tmp_path / "ut_utanfor"
    andrad2 = tillampa_pa_v2_ruta(
        bas,
        ut2,
        lapp=lapp_utanfor,
        sektioner=None,
        geometri=(),
        bas_recept_sha256="a" * 64,
    )
    assert andrad2 is False
    assert not ut2.exists()


def test_kb4_verklig_andring_pa_v2_ruta_med_nan_raknar_ej_nan_som_andrade(tmp_path: Path) -> None:
    """En 2×2 m höjdändring (16 celler) på en ruta med 40 NaN räknar exakt 16 ändrade celler."""
    bas, _geo, _n_nan = _skapa_v2_ruta_med_nan(tmp_path / "bas")
    lapp_inuti = ProjektLapp(
        lapp_id="inuti",
        bas_recept=("a" * 64,),
        hojdytor=(
            HojdYta(
                yta_id="h-inuti",
                polygon=(
                    (150002.0, 6580002.0),
                    (150004.0, 6580002.0),
                    (150004.0, 6580004.0),
                    (150002.0, 6580004.0),
                ),
                hojd_rh2000=11.5,
            ),
        ),
    )
    ut = tmp_path / "ut_inuti"
    andrad = tillampa_pa_v2_ruta(
        bas,
        ut,
        lapp=lapp_inuti,
        sektioner=None,
        geometri=(),
        bas_recept_sha256="a" * 64,
    )
    assert andrad is True
    recept = json.loads((ut / "recept.json").read_text(encoding="utf-8"))
    assert recept["antal_andrade_celler"] == 16


def test_byggnad_bort_ogiltig_markslag_avvisas_med_scenariofel(tmp_path: Path) -> None:
    """Gap 1: `byggnad_bort` med ogiltig `markslag` kastar `ScenarioFel`, aldrig `OverflowError`."""
    mapp = tmp_path / "bas_riv"
    mapp.mkdir(parents=True, exist_ok=True)
    h, b, dx = 20, 20, 0.5
    x_min, y_max = 150000.0, 6580010.0
    geo = GeoTransformInfo(
        bredd=b,
        hojd=h,
        x_min=x_min,
        y_max=y_max,
        pixelstorlek_x=dx,
        pixelstorlek_y=dx,
        epsg=EPSG_SWEREF99_1800,
        dtype="float32",
    )
    hus = ByggnadsPost(
        byggnad_id="b1",
        polygon=(
            (150002.0, 6580002.0),
            (150006.0, 6580002.0),
            (150006.0, 6580006.0),
            (150002.0, 6580006.0),
        ),
        hal=(),
        takhojd_rh2000=16.0,
        markhojd_rh2000=10.0,
        hojd_m=6.0,
        kalla="test",
    )
    terrang = np.full((h, b), 10.0, dtype=np.float32)
    slag0 = np.ones((h, b), dtype=np.uint8)
    osak = np.full((h, b), 0.03, dtype=np.float32)
    ruta = Ruta(
        e_min_m=x_min,
        n_min_m=y_max - h * dx,
        storlek_m=b * dx,
        overlapp_m=0.0,
        upplosning_m=dx,
    )
    mark, slag = brann_in_byggnader(terrang, slag0, ruta, [hus.till_byggnad()])
    skriv_raster(mapp / "mark.tif", np.asarray(mark, dtype=np.float32), geo)
    skriv_raster(mapp / "terrang.tif", terrang, geo)
    skriv_raster(mapp / "osakerhet.tif", osak, geo)
    skriv_raster(mapp / "markslag.tif", np.asarray(slag, dtype=np.uint8), geo)
    skriv_byggnader_gpkg(
        mapp / "byggnader.gpkg", (hus,), (geo.x_min, geo.y_min, geo.x_max, geo.y_max)
    )
    (mapp / "recept.json").write_text(
        json.dumps({"kontrakt": "K1/v2", "ruta_id": "mm_riv", "installningar": {"k1_version": 2}}),
        encoding="utf-8",
    )

    for idx, ogiltig in enumerate(
        (999, -1, 256, BYGGNAD, 1e30, True, False, 1.5, "1", "x", [1])
    ):
        with pytest.raises(ScenarioFel):
            tillampa_pa_v2_ruta(
                mapp,
                tmp_path / f"ut_bad_{idx}",
                lapp=None,
                sektioner=None,
                geometri=(
                    Andring(
                        typ="byggnad_bort",
                        andring_id=f"riv_bad_{idx}",
                        geometri=None,
                        egenskaper={"byggnads_id": "b1", "markslag": ogiltig},
                    ),
                ),
                bas_recept_sha256="a" * 64,
            )

    for ogiltig_flyt in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ScenarioFel):
            _rivning_markslag(ogiltig_flyt)

    ut_ok = tmp_path / "ut_ok"
    andrad = tillampa_pa_v2_ruta(
        mapp,
        ut_ok,
        lapp=None,
        sektioner=None,
        geometri=(
            Andring(
                typ="byggnad_bort",
                andring_id="riv_ok",
                geometri=None,
                egenskaper={"byggnads_id": "b1", "markslag": 4},
            ),
        ),
        bas_recept_sha256="a" * 64,
    )
    assert andrad is True
    slag_ut, _ = las_raster(ut_ok / "markslag.tif")
    bygg_mask = slag == BYGGNAD
    assert np.all(slag_ut[bygg_mask] == 4)


def test_tillampa_och_k9_till_k1_avvisar_overflow_och_bool_med_scenariofel() -> None:
    """Findings 2 & 3: `10**400`, `inf`, `nan`, `bool` ger `ScenarioFel`, ej `OverflowError`."""
    dummy_andring = Andring(
        typ="byggnad_ny",
        andring_id="b_test",
        geometri={"type": "Polygon", "coordinates": [[[0.0, 0.0], [10.0, 0.0], [10.0, 10.0]]]},
        egenskaper={"hojd_m": 10**400},
    )
    for bad_val in (10**400, True, False, float("inf"), float("nan")):
        with pytest.raises(ScenarioFel):
            _tal({"x": bad_val}, "x", dummy_andring)
        with pytest.raises(ScenarioFel):
            k9_tal({"x": bad_val}, "x", dummy_andring)

    bad_poly_andring = Andring(
        typ="byggnad_ny",
        andring_id="b_poly",
        geometri={
            "type": "Polygon",
            "coordinates": [[[10**400, 0.0], [10.0, 0.0], [10.0, 10.0], [10**400, 0.0]]],
        },
        egenskaper={"hojd_m": 8.0},
    )
    with pytest.raises(ScenarioFel):
        _polygon(bad_poly_andring)
    with pytest.raises(ScenarioFel):
        _ring(bad_poly_andring.geometri, bad_poly_andring)

    bad_line_andring = Andring(
        typ="brytlinje_ny",
        andring_id="l_bad",
        geometri={"type": "LineString", "coordinates": [[10**400, 0.0], [10.0, 0.0]]},
        egenskaper={"typ": "mur", "hojd_m": 0.5},
    )
    with pytest.raises(ScenarioFel):
        _linje(bad_line_andring.geometri, bad_line_andring)

    geo = GeoTransformInfo(
        bredd=10,
        hojd=10,
        x_min=150000.0,
        y_max=6580010.0,
        pixelstorlek_x=0.5,
        pixelstorlek_y=0.5,
        epsg=EPSG_SWEREF99_1800,
        dtype="float32",
    )
    # Överlappande 1e308-polygon med dx=0.5 får aldrig kasta OverflowError i floor/ceil
    traff = _rutmask_polygon(
        ((-1e308, -1e308), (1e308, -1e308), (1e308, 1e308), (-1e308, 1e308)),
        (),
        geo,
    )
    assert traff is not None

    sc = Planscenario(scenario_id="sc", bas_recept=("a" * 64,))
    ok_poly = {
        "type": "Polygon",
        "coordinates": [[[150001.0, 6580001.0], [150005.0, 6580001.0], [150005.0, 6580005.0]]],
    }
    for bad_k3 in (
        Andring(
            typ="byggnad_ny",
            andring_id="k3_b",
            geometri=ok_poly,
            egenskaper={"entre_rh2000": 10.0, "entre_punkt": [10**400, 6580002.0]},
        ),
        Andring(
            typ="byggnad_ny",
            andring_id="k3_btak",
            geometri=ok_poly,
            egenskaper={
                "entre_rh2000": 10.0,
                "entre_punkt": [150002.0, 6580002.0],
                "tak_rh2000": 10**400,
            },
        ),
        Andring(
            typ="magasin",
            andring_id="k3_mag",
            geometri=ok_poly,
            egenskaper={"volym_m3": 100.0, "botten_rh2000": 10**400},
        ),
    ):
        with pytest.raises(ScenarioFel):
            k9_till_lapp((bad_k3,), sc)
