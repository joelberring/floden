"""Regressionstester för `buller.losare_k21` (inkl. Etapp 1A `bryt_mur_*`-överlapp på Haga)."""

from __future__ import annotations

import json
import math
import os
import sqlite3
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import shapely
from shapely.geometry import LineString

from buller.losare_k21 import (
    LOSARE,
    METODSTATUS,
    NORD2000_KONFORM,
    RAPPORT_SPARRAD,
    SKISSVARNING,
    BullerHybrid,
    BullerK21Fel,
    BullerNord2000,
    BullerSkiss,
    _rensa_overlappande_byggnader,
    _skarm_till_byggnader,
    _SkarmLinje,
)
from buller.scen.bullerscen import Bullerscen
from karna.analyslosare import LosarKontext, hamta_losare
from karna.geometri.rasterfil import ruta_fran_geo
from karna.jamfor import ICKE_RASTER_UTDATA, jamforbar_utdata, jamforbara_utdata
from karna.korplan import kor_utredning
from karna.resultatcache import ResultatCache
from karna.rutscenario import Ruta, RutScenario
from karna.utredning import Analys, Jamforelse, KorbarFraga, ScenarioSpec
from markmodell.byggnadsregister import ByggnadsPost, skriv_byggnader_gpkg
from markmodell.hinder_oppningar import brann_in_byggnader
from testsvit.k1_io import GeoTransformInfo, las_geotiff, skriv_geotiff

E0 = 150000.0
N0 = 6580000.0


def _gpkg_line_blob(koord: list[tuple[float, float]]) -> bytes:
    linje = LineString(koord)
    wkb = bytes(shapely.to_wkb(linje, byte_order=1))
    x0, y0, x1, y1 = linje.bounds
    return struct.pack("<2sBBi4d", b"GP", 0, 0x03, 3011, x0, x1, y0, y1) + wkb


def _skriv_brytlinjer_gpkg(
    fil: Path, poster: list[tuple[str, float, list[tuple[float, float]]]]
) -> None:
    if fil.exists():
        fil.unlink()
    conn = sqlite3.connect(str(fil))
    try:
        conn.execute("PRAGMA application_id = 1196444487;")
        conn.execute("PRAGMA user_version = 10300;")
        conn.executescript(
            """
            CREATE TABLE gpkg_geometry_columns (
                table_name TEXT NOT NULL,
                column_name TEXT NOT NULL,
                geometry_type_name TEXT NOT NULL,
                srs_id INTEGER NOT NULL,
                z TINYINT NOT NULL,
                m TINYINT NOT NULL
            );
            CREATE TABLE brytlinjer (
                fid INTEGER PRIMARY KEY AUTOINCREMENT,
                geom BLOB NOT NULL,
                typ TEXT NOT NULL,
                hojd_m REAL NOT NULL
            );
            """
        )
        conn.execute(
            "INSERT INTO gpkg_geometry_columns "
            "VALUES ('brytlinjer', 'geom', 'LINESTRING', 3011, 0, 0)"
        )
        for typ, hojd_m, koord in poster:
            conn.execute(
                "INSERT INTO brytlinjer (geom, typ, hojd_m) VALUES (?, ?, ?)",
                (_gpkg_line_blob(koord), typ, float(hojd_m)),
            )
        conn.commit()
    finally:
        conn.close()


def _skapa_k1_v2_ruta_med_murar(
    mapp: Path,
    *,
    byggnader: tuple[ByggnadsPost, ...],
    murar: list[tuple[str, float, list[tuple[float, float]]]],
    sida_m: float = 60.0,
    pixel_m: float = 5.0,
) -> Path:
    mapp.mkdir(parents=True, exist_ok=True)
    n = round(sida_m / pixel_m)
    x_min = E0
    y_max = N0 + sida_m
    terrang = np.full((n, n), 10.0, dtype=np.float32)
    markslag = np.full((n, n), 4, dtype=np.uint8)
    osak = np.full((n, n), 0.05, dtype=np.float32)
    geo = GeoTransformInfo(
        bredd=n,
        hojd=n,
        x_min=x_min,
        y_max=y_max,
        pixelstorlek_x=pixel_m,
        pixelstorlek_y=pixel_m,
        epsg=3011,
        dtype="float32",
    )
    if byggnader:
        mark, markslag = brann_in_byggnader(
            terrang, markslag, ruta_fran_geo(geo), [b.till_byggnad() for b in byggnader]
        )
        mark = np.asarray(mark, dtype=np.float32)
    else:
        mark = terrang.copy()

    skriv_geotiff(mapp / "terrang.tif", terrang, x_min=x_min, y_max=y_max, pixelstorlek=pixel_m)
    skriv_geotiff(mapp / "mark.tif", mark, x_min=x_min, y_max=y_max, pixelstorlek=pixel_m)
    skriv_geotiff(mapp / "markslag.tif", markslag, x_min=x_min, y_max=y_max, pixelstorlek=pixel_m)
    skriv_geotiff(mapp / "osakerhet.tif", osak, x_min=x_min, y_max=y_max, pixelstorlek=pixel_m)
    skriv_byggnader_gpkg(
        mapp / "byggnader.gpkg",
        byggnader,
        bbox_fallback=(x_min, N0, x_min + sida_m, y_max),
    )
    _skriv_brytlinjer_gpkg(mapp / "brytlinjer.gpkg", murar)
    (mapp / "recept.json").write_text(
        json.dumps({"kontrakt": "K1/v2", "ruta_id": "mm_haga_mur", "epsg": 3011}),
        encoding="utf-8",
    )
    return mapp


def test_overlappande_och_slutna_bryt_mur_polygoner_ger_noll_overlapp_och_bevarar_skarmning(
    tmp_path: Path,
) -> None:
    """Regressionstest för Haga `bryt_mur_*`-överlapp: korsande, parallella och slutna gårdsmurar
    intill/runt byggnader ska passera `Bullerscen` utan fel och ge fysisk skärmdämpning."""
    hus = ByggnadsPost(
        byggnad_id="haga_hus_1",
        polygon=(
            (E0 + 30.0, N0 + 22.0),
            (E0 + 42.0, N0 + 22.0),
            (E0 + 42.0, N0 + 38.0),
            (E0 + 30.0, N0 + 38.0),
        ),
        hal=(),
        takhojd_rh2000=22.0,
        markhojd_rh2000=10.0,
        hojd_m=12.0,
        kalla="test",
    )

    # Sammansatt Haga-liknande uppsättning murar i `brytlinjer.gpkg`:
    # 1. Sluten gårdsmur (ringpolygon med hål!) runt huset och en inre mur
    # 2. Två korsande murar (X-korsning) framför huset
    # 3. Parallell tät mur 5 cm bredvid huvudmuren (överlappande 20 cm-buffertar)
    # 4. Mur som nuddar/skär in i husets vägg
    murar: list[tuple[str, float, list[tuple[float, float]]]] = [
        (
            "mur",
            2.5,
            [
                (E0 + 24.0, N0 + 16.0),
                (E0 + 48.0, N0 + 16.0),
                (E0 + 48.0, N0 + 44.0),
                (E0 + 24.0, N0 + 44.0),
                (E0 + 24.0, N0 + 16.0),
            ],
        ),
        ("mur", 4.0, [(E0 + 14.0, N0 + 8.0), (E0 + 14.0, N0 + 52.0)]),
        ("stodmur", 2.0, [(E0 + 14.05, N0 + 12.0), (E0 + 14.05, N0 + 48.0)]),
        ("mur", 3.0, [(E0 + 10.0, N0 + 30.0), (E0 + 35.0, N0 + 30.0)]),
        ("mur", 2.0, [(E0 + 27.0, N0 + 20.0), (E0 + 27.0, N0 + 40.0)]),
    ]

    ruta_mapp = _skapa_k1_v2_ruta_med_murar(
        tmp_path / "k1_haga_murar",
        byggnader=(hus,),
        murar=murar,
    )
    ruta_obj = Ruta(
        ruta_id="mm_haga_mur",
        mapp=ruta_mapp,
        hash="a" * 64,
        x_min=E0,
        y_min=N0,
        x_max=E0 + 60.0,
        y_max=N0 + 60.0,
    )
    scen = RutScenario(id="haga-murar", nyckel="b" * 64, rutor=(ruta_obj,))

    losare = BullerNord2000()
    utmapp = tmp_path / "ut_murar"
    utmapp.mkdir()
    kontext = LosarKontext(
        utmapp=utmapp,
        scenario=scen,
        parametrar={
            "vagsegment": [
                {
                    "id": "sprangkullsgatan",
                    "koordinater": [[E0 + 4.0, N0 + 4.0], [E0 + 4.0, N0 + 56.0]],
                    "adt_fordon_dygn": 10000.0,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 10.0,
                }
            ],
            "mottagarhojd_m": 2.0,
            "raster_cell_m": 5.0,
            "segment_langd_m": 15.0,
            "fasad_steg_m": 10.0,
            "max_vaningar": 1,
            "reflexordning": 0,
            # Dessutom en explicit bullerskärm som korsar brytlinjemurarna!
            "bullerskarmar": [
                {
                    "id": "extra_skarm",
                    "koordinater": [[E0 + 12.0, N0 + 20.0], [E0 + 22.0, N0 + 20.0]],
                    "hojd_m": 3.5,
                }
            ],
        },
        indata={},
        beroenden={},
    )

    losare.kor(kontext)

    sam: dict[str, Any] = json.loads(
        (utmapp / "buller_sammanfattning.json").read_text(encoding="utf-8")
    )
    assert sam["laeq_max_dba"] is not None
    assert sam["antal_bullerskarmar"] >= 3
    # Hårda invarianter får aldrig rubbas.
    assert NORD2000_KONFORM is False
    assert RAPPORT_SPARRAD is False
    assert METODSTATUS == "skiss"
    assert sam["nord2000_konform"] is False
    assert sam["rapport_sparrad"] is False
    assert sam["metodstatus"] == "skiss"

    # Jämför ljudnivå direkt bakom 4 m-muren (E+20, N+32) med ljudnivå framför muren (E+7, N+32).
    arr, geo = las_geotiff(utmapp / "ekvivalent_ljudniva_dba.tif")
    def _sampla(e: float, n: float) -> float:
        k = int(np.floor((e - geo.x_min) / geo.pixelstorlek_x))
        r = int(np.floor((geo.y_max - n) / geo.pixelstorlek_y))
        return float(arr[r, k])

    framfor = _sampla(E0 + 7.5, N0 + 32.5)
    bakom = _sampla(E0 + 20.5, N0 + 32.5)
    assert np.isfinite(framfor) and np.isfinite(bakom)
    assert bakom < framfor - 8.0


def test_skarm_till_byggnader_hojdforetrade_och_noll_overlapp_i_bullerscen() -> None:
    """Direkttest: `_skarm_till_byggnader` + rensning ger höjd-företräde och 0 överlapp."""
    terrang = np.full((12, 12), 10.0, dtype=np.float64)
    markslag = np.full((12, 12), 4, dtype=np.uint8)
    skarmar = [
        _SkarmLinje(
            "bryt_mur_lag", ((E0 + 15.0, N0 + 10.0), (E0 + 15.0, N0 + 40.0)), 1.5, 0.2, 1.0
        ),
        _SkarmLinje(
            "bryt_mur_hog", ((E0 + 15.05, N0 + 10.0), (E0 + 15.05, N0 + 40.0)), 4.0, 0.2, 1.0
        ),
        _SkarmLinje(
            "bryt_mur_ring",
            (
                (E0 + 25.0, N0 + 15.0),
                (E0 + 40.0, N0 + 15.0),
                (E0 + 40.0, N0 + 35.0),
                (E0 + 25.0, N0 + 35.0),
                (E0 + 25.0, N0 + 15.0),
            ),
            2.5,
            0.2,
            1.0,
        ),
        _SkarmLinje(
            "bryt_mur_inre", ((E0 + 30.0, N0 + 20.0), (E0 + 35.0, N0 + 30.0)), 2.0, 0.2, 1.0
        ),
    ]

    hinder, _ = _skarm_till_byggnader(skarmar, terrang, E0, N0 + 60.0, 5.0, ())
    skarm_ids = frozenset(h.id for h in hinder)
    rensade, _ = _rensa_overlappande_byggnader(hinder, skarm_ids=skarm_ids)

    # Den höga muren (4 m -> tak 14 m) ska finnas kvar hel med företräde över den låga (1,5 m).
    hog = [h for h in rensade if h.id.startswith("bryt_mur_hog")]
    assert hog and hog[0].tak_rh2000_m == 14.0
    # Den inre muren inuti gårdsmuren får inte ha svalts av ett igenfyllt hål.
    assert any(h.id.startswith("bryt_mur_inre") for h in rensade)

    # Strikt `Bullerscen` accepterar samtliga hinder utan överlappsfel.
    scen = Bullerscen(
        terrang_rh2000_m=terrang,
        markslag=markslag,
        e_min_m=E0,
        n_max_m=N0 + 60.0,
        cell_m=5.0,
        byggnader=tuple(rensade),
    )
    assert len(scen.byggnader) == len(rensade)


def _skapa_enkelt_kvarter_k1_v2(mapp: Path) -> Path:
    hus = ByggnadsPost(
        byggnad_id="kvarter_hus_1",
        polygon=(
            (E0 + 26.0, N0 + 20.0),
            (E0 + 42.0, N0 + 20.0),
            (E0 + 42.0, N0 + 40.0),
            (E0 + 26.0, N0 + 40.0),
        ),
        hal=(),
        takhojd_rh2000=18.0,
        markhojd_rh2000=10.0,
        hojd_m=8.0,
        kalla="test",
    )
    return _skapa_k1_v2_ruta_med_murar(mapp, byggnader=(hus,), murar=[])


def test_buller_skiss_och_hybrid_registrerade_i_karna() -> None:
    """`buller.skiss` och `buller.hybrid` finns i `LOSARE` och hittas via `hamta_losare`."""
    namn = [los.namn for los in LOSARE]
    assert namn == ["buller.nord2000", "buller.skiss", "buller.hybrid"]
    assert isinstance(hamta_losare("buller.skiss"), BullerSkiss)
    assert isinstance(hamta_losare("buller.hybrid"), BullerHybrid)
    assert isinstance(hamta_losare("buller.nord2000"), BullerNord2000)


def test_losare_skiss_import_utan_cirkel() -> None:
    """Fristående `import buller.losare_skiss` och båda importordningarna saknar importcykel."""
    src_rot = str(Path(__file__).resolve().parents[2] / "src")
    env = {**os.environ, "PYTHONPATH": src_rot}
    for kod in (
        "import buller.losare_skiss as ls; assert ls.BullerSkiss.namn == 'buller.skiss'",
        (
            "import buller.losare_skiss, buller.losare_k21 as k21; "
            "assert [l.namn for l in k21.LOSARE] == "
            "['buller.nord2000', 'buller.skiss', 'buller.hybrid']"
        ),
        (
            "import buller.losare_k21 as k21, buller.losare_skiss as ls; "
            "assert k21.BullerHybrid is ls.BullerHybrid"
        ),
    ):
        proc = subprocess.run(
            [sys.executable, "-c", kod],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"Import misslyckades för {kod!r}:\n{proc.stderr}"


def test_buller_skiss_k21_utdata_intervall_flaggor_och_kallor(tmp_path: Path) -> None:
    """`BullerSkiss` producerar alla 6 K21-utdata, monotont [L_min, L_max] och källfördelning."""
    ruta_mapp = _skapa_enkelt_kvarter_k1_v2(tmp_path / "k1_skiss")
    ruta_obj = Ruta(
        ruta_id="mm_haga_mur",
        mapp=ruta_mapp,
        hash="c" * 64,
        x_min=E0,
        y_min=N0,
        x_max=E0 + 60.0,
        y_max=N0 + 60.0,
    )
    scen = RutScenario(id="skiss-scen", nyckel="d" * 64, rutor=(ruta_obj,))
    utmapp = tmp_path / "ut_skiss"
    utmapp.mkdir()
    kontext = LosarKontext(
        utmapp=utmapp,
        scenario=scen,
        parametrar={
            "vagsegment": [
                {
                    "id": "gata_huvud",
                    "koordinater": [[E0 + 6.0, N0 + 5.0], [E0 + 6.0, N0 + 55.0]],
                    "adt_fordon_dygn": 9000.0,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 10.0,
                },
                {
                    "id": "gata_sido",
                    "koordinater": [[E0 + 54.0, N0 + 5.0], [E0 + 54.0, N0 + 55.0]],
                    "adt_fordon_dygn": 1000.0,
                    "hastighet_km_h": 30.0,
                    "andel_tung_pct": 5.0,
                },
            ],
            "raster_cell_m": 5.0,
            "fasad_steg_m": 8.0,
            "max_vaningar": 2,
        },
        indata={},
        beroenden={},
    )

    losare = BullerSkiss()
    ut = losare.kor(kontext)
    assert set(ut.filer) == {
        "ekvivalent_ljudniva",
        "ljudniva_min",
        "ljudniva_max",
        "flagga_mask",
        "fasad_buller",
        "buller_sammanfattning",
    }

    laeq, _ = las_geotiff(utmapp / "ekvivalent_ljudniva_dba.tif")
    lmin, _ = las_geotiff(utmapp / "ljudniva_min_dba.tif")
    lmax, _ = las_geotiff(utmapp / "ljudniva_max_dba.tif")
    flagg, _ = las_geotiff(utmapp / "flagga_mask.tif")
    assert flagg.dtype == np.uint8

    gilt = np.isfinite(laeq)
    assert bool(np.any(gilt))
    assert bool(np.all(lmin[gilt] <= laeq[gilt] + 1.0e-4))
    assert bool(np.all(laeq[gilt] <= lmax[gilt] + 1.0e-4))
    # Byggnadsceller är NaN i flyttalsraster och 255 i uint8-bitmask
    assert bool(np.any(~gilt))
    assert bool(np.all(flagg[~gilt] == 255))

    sam = json.loads((utmapp / "buller_sammanfattning.json").read_text(encoding="utf-8"))
    assert sam["losare"] == "buller.skiss"
    assert sam["metod"] == "skiss"
    assert sam["nord2000_konform"] is False
    assert sam["metodstatus"] == "skiss"
    assert sam["rapport_sparrad"] is False
    assert sam["skissvarning"] == SKISSVARNING
    assert SKISSVARNING in sam["varningar"]
    assert sam["vaxel_avklippt"] is False
    assert sam["antal_overblivna"] == 0
    assert sam["antal_nord2000_omraknade"] == 0
    assert sam["fasad_lafmax_max_dba"] is None
    assert sam["antal_fasadpunkter"] > 0
    assert sam["tyst_sida"]["antal_byggnad_vaningar"] > 0

    geojson = json.loads((utmapp / "fasad_buller.geojson").read_text(encoding="utf-8"))
    assert len(geojson["features"]) == sam["antal_fasadpunkter"]
    for feat in geojson["features"]:
        props = feat["properties"]
        assert props["berakningsmetod"] == "skiss"
        assert props["ljudniva_min_dba"] <= props["laeq_24h_dba"] <= props["ljudniva_max_dba"]
        assert isinstance(props["flaggor"], int)
        assert 1 <= len(props["topp_kallor"]) <= 3
        pct_sum = sum(k["andel_pct"] for k in props["topp_kallor"])
        assert 99.5 <= pct_sum <= 100.1


def test_buller_skiss_noll_adt_ger_none_utan_inf(tmp_path: Path) -> None:
    """ÅDT = 0 ger `None` (aldrig `-inf`/`NaN` i JSON) och tydlig varning."""
    ruta_mapp = _skapa_enkelt_kvarter_k1_v2(tmp_path / "k1_noll")
    scen = RutScenario(
        id="noll-scen",
        nyckel="e" * 64,
        rutor=(
            Ruta(
                ruta_id="mm_haga_mur",
                mapp=ruta_mapp,
                hash="c" * 64,
                x_min=E0,
                y_min=N0,
                x_max=E0 + 60.0,
                y_max=N0 + 60.0,
            ),
        ),
    )
    utmapp = tmp_path / "ut_noll"
    utmapp.mkdir()
    kontext = LosarKontext(
        utmapp=utmapp,
        scenario=scen,
        parametrar={
            "vagsegment": [
                {
                    "id": "tom_gata",
                    "koordinater": [[E0 + 6.0, N0 + 5.0], [E0 + 6.0, N0 + 55.0]],
                    "adt_fordon_dygn": 0.0,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 0.0,
                }
            ],
            "raster_cell_m": 10.0,
            "fasad_steg_m": 10.0,
            "max_vaningar": 1,
        },
        indata={},
        beroenden={},
    )
    BullerSkiss().kor(kontext)
    sam_txt = (utmapp / "buller_sammanfattning.json").read_text(encoding="utf-8")
    assert "Infinity" not in sam_txt and "NaN" not in sam_txt
    sam = json.loads(sam_txt)
    assert sam["laeq_max_dba"] is None
    assert sam["fasad_laeq_max_dba"] is None
    assert any("0 fordon/dygn" in v for v in sam["varningar"])

    geojson = json.loads((utmapp / "fasad_buller.geojson").read_text(encoding="utf-8"))
    for feat in geojson["features"]:
        assert feat["properties"]["laeq_24h_dba"] is None
        assert feat["properties"]["ljudniva_min_dba"] is None
        assert feat["properties"]["ljudniva_max_dba"] is None


def test_buller_hybrid_omraknar_flaggade_fasadpunkter_och_respekterar_budgettak(
    tmp_path: Path,
) -> None:
    """`BullerHybrid` räknar om flaggade K11-fasadpunkter med Nord2000 oktav + respekterar tak."""
    ruta_mapp = _skapa_enkelt_kvarter_k1_v2(tmp_path / "k1_hybrid")
    scen = RutScenario(
        id="hybrid-scen",
        nyckel="f" * 64,
        rutor=(
            Ruta(
                ruta_id="mm_haga_mur",
                mapp=ruta_mapp,
                hash="c" * 64,
                x_min=E0,
                y_min=N0,
                x_max=E0 + 60.0,
                y_max=N0 + 60.0,
            ),
        ),
    )
    vag_param = [
        {
            "id": "gata_huvud",
            "koordinater": [[E0 + 6.0, N0 + 5.0], [E0 + 6.0, N0 + 55.0]],
            "adt_fordon_dygn": 4000.0,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 10.0,
        }
    ]

    utmapp_full = tmp_path / "ut_hybrid_full"
    utmapp_full.mkdir()
    BullerHybrid().kor(
        LosarKontext(
            utmapp=utmapp_full,
            scenario=scen,
            parametrar={
                "vagsegment": vag_param,
                "raster_cell_m": 10.0,
                "fasad_steg_m": 6.0,
                "max_vaningar": 1,
                "reflexordning": 0,
            },
            indata={},
            beroenden={},
        )
    )
    sam_full = json.loads((utmapp_full / "buller_sammanfattning.json").read_text(encoding="utf-8"))
    assert sam_full["losare"] == "buller.hybrid"
    assert sam_full["metod"] == "hybrid"
    assert sam_full["nord2000_konform"] is False
    assert sam_full["rapport_sparrad"] is False
    assert sam_full["antal_flaggade_fasadpunkter"] >= 2
    assert sam_full["antal_nord2000_omraknade"] == sam_full["antal_flaggade_fasadpunkter"]
    assert sam_full["vaxel_avklippt"] is False
    assert sam_full["antal_overblivna"] == 0

    gj_full = json.loads((utmapp_full / "fasad_buller.geojson").read_text(encoding="utf-8"))
    metoder_full = {f["properties"]["berakningsmetod"] for f in gj_full["features"]}
    assert "nord2000_oktav" in metoder_full
    for f in gj_full["features"]:
        assert f["properties"]["laeq_24h_dba"] is None or math.isfinite(
            f["properties"]["laeq_24h_dba"]
        )

    # Pröva budgettak = 1 -> explicit avklippt och resterande kvar som "skiss".
    utmapp_cap = tmp_path / "ut_hybrid_cap"
    utmapp_cap.mkdir()
    BullerHybrid().kor(
        LosarKontext(
            utmapp=utmapp_cap,
            scenario=scen,
            parametrar={
                "vagsegment": vag_param,
                "raster_cell_m": 10.0,
                "fasad_steg_m": 6.0,
                "max_vaningar": 1,
                "reflexordning": 0,
                "max_kritiska_punkter": 1,
            },
            indata={},
            beroenden={},
        )
    )
    sam_cap = json.loads((utmapp_cap / "buller_sammanfattning.json").read_text(encoding="utf-8"))
    assert sam_cap["vaxel_avklippt"] is True
    assert sam_cap["antal_overblivna"] == sam_full["antal_flaggade_fasadpunkter"] - 1
    assert sam_cap["antal_nord2000_omraknade"] == 1
    gj_cap = json.loads((utmapp_cap / "fasad_buller.geojson").read_text(encoding="utf-8"))
    metoder_cap = [f["properties"]["berakningsmetod"] for f in gj_cap["features"]]
    assert metoder_cap.count("nord2000_oktav") == 1
    assert "skiss" in metoder_cap

    # Parametervalidering
    with pytest.raises(BullerK21Fel):
        BullerHybrid().validera_parametrar({"vagsegment": vag_param, "nord2000_lage": "ogiltig"})
    with pytest.raises(BullerK21Fel):
        BullerHybrid().validera_parametrar(
            {"vagsegment": vag_param, "max_kritiska_punkter": 5, "max_punkter": 10}
        )


def test_karna_jamfor_buller_skiss_och_hybrid(tmp_path: Path) -> None:
    """K20 `Jamforelse` jämför float32-rastren och hoppar över GeoJSON/JSON/`flagga_mask`."""
    for namn in ("buller.skiss", "buller.hybrid"):
        assert ICKE_RASTER_UTDATA[namn] == ("fasad_buller", "buller_sammanfattning", "flagga_mask")
        roller = hamta_losare(namn).utdataroller
        assert jamforbara_utdata(namn, roller) == (
            "ekvivalent_ljudniva",
            "ljudniva_min",
            "ljudniva_max",
        )
        assert jamforbar_utdata(namn, roller, "flagga_mask") is not None
        assert jamforbar_utdata(namn, roller, "ekvivalent_ljudniva") is None

    hus = ByggnadsPost(
        byggnad_id="jamf_hus",
        polygon=(
            (E0 + 30.0, N0 + 20.0),
            (E0 + 44.0, N0 + 20.0),
            (E0 + 44.0, N0 + 40.0),
            (E0 + 30.0, N0 + 40.0),
        ),
        hal=(),
        takhojd_rh2000=18.0,
        markhojd_rh2000=10.0,
        hojd_m=8.0,
        kalla="test",
    )
    fore_mapp = _skapa_k1_v2_ruta_med_murar(tmp_path / "k1_fore", byggnader=(hus,), murar=[])
    efter_mapp = _skapa_k1_v2_ruta_med_murar(
        tmp_path / "k1_efter",
        byggnader=(hus,),
        murar=[("bullerskarm", 4.0, [(E0 + 16.0, N0 + 10.0), (E0 + 16.0, N0 + 50.0)])],
    )
    fraga = KorbarFraga(
        fraga_id="q-buller-skiss-jamfor",
        beskrivning="Före/efter bullerskärm med buller.skiss",
        scenarier={
            "fore": ScenarioSpec(id="fore", bas=fore_mapp),
            "efter": ScenarioSpec(id="efter", bas=efter_mapp),
        },
        analyser=(
            Analys(
                id="buller",
                losare="buller.skiss",
                scenarier=("fore", "efter"),
                parametrar={
                    "vagsegment": [
                        {
                            "id": "gata",
                            "koordinater": [[E0 + 6.0, N0 + 5.0], [E0 + 6.0, N0 + 55.0]],
                            "adt_fordon_dygn": 10000.0,
                            "hastighet_km_h": 50.0,
                            "andel_tung_pct": 10.0,
                        }
                    ],
                    "raster_cell_m": 10.0,
                    "fasad_steg_m": 10.0,
                    "max_vaningar": 1,
                },
            ),
        ),
        jamforelser=(
            Jamforelse(
                analys="buller",
                utdata="ekvivalent_ljudniva",
                fore="fore",
                efter="efter",
                troskel=0.5,
            ),
        ),
    )
    utmapp = tmp_path / "ut_jamfor"
    res = kor_utredning(fraga, ResultatCache(tmp_path / "cache"), utmapp)
    jamforelser = res.sammanstallning["jamforelser"]
    assert len(jamforelser) == 1
    jf = jamforelser[0]
    assert jf["max_minskning"] > 3.0
    assert jf["yta_minskning_m2"] > 0.0
    diff_fil = (
        utmapp / "jamforelser" / "buller_ekvivalent_ljudniva_efter_minus_fore" / "diff.tif"
    )
    assert diff_fil.is_file()
