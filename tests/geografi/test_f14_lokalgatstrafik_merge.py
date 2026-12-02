# ruff: noqa: E501
"""Enhets- och regressionstester för F14: `[trafik]` i `goteborg.toml`, gatunamn ur `gator.gpkg` och icke-exklusiv sammanslagning."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
from shapely.geometry import LineString

from gemensamt.koordinater import EPSG_INTERN, EPSG_LANTMATERIET, transformera
from geografi.komplettera import komplettera_geografi
from geografi.mappa import _lankar_fran_gator_gpkg
from geografi.modell import (
    KONTRAKT_GEOGRAFI,
    STATUS_PUBLICERAD,
    lagra,
    skriv_manifest,
    versionsmapp,
)
from geografi.trafik_lager import las_trafik_lager
from kommuner.konfig import KommunKonfigFel, TrafikKonfig, las_kommun, tolka_kommun
from kommuner.skapa import skriv_oppenhet_toml
from markmodell.byggnadsregister import skriv_byggnader_gpkg
from testsvit.k1_io import skriv_geotiff

REPO_ROT = Path(__file__).resolve().parents[2]
E0, N0 = 150_000.0, 6_580_000.0


def test_goteborg_toml_och_konfig_trafik_validering() -> None:
    got = las_kommun("goteborg", rot=REPO_ROT)
    assert isinstance(got.trafik, TrafikKonfig)
    assert "goteborg_trafikmangder_amvd.csv" in got.trafik.referens_csv
    assert got.trafik.licens == "CC0-1.0"

    stockholm = las_kommun("stockholm", rot=REPO_ROT)
    assert stockholm.trafik is None

    # Strikt nyckelkontroll av [trafik]
    import tomllib

    raw = tomllib.loads((REPO_ROT / "data" / "kommuner" / "goteborg.toml").read_text(encoding="utf-8"))
    raw["trafik"]["okand_nyckel"] = 1
    with pytest.raises(KommunKonfigFel, match="okända nycklar"):
        tolka_kommun(raw)


def test_lankar_fran_gator_gpkg_bevarar_gatunamn_och_ignorerar_nan(tmp_path: Path) -> None:
    gpkg = tmp_path / "gator.gpkg"
    gpd.GeoDataFrame(
        {
            "kategori": ["gata", "gata", "gata", "kaj"],
            "namn": ["Vasagatan", "nan", None, "Packhuskajen"],
        },
        geometry=[
            LineString([(E0 + 2.0, N0 + 10.0), (E0 + 30.0, N0 + 10.0)]),
            LineString([(E0 + 2.0, N0 + 20.0), (E0 + 30.0, N0 + 20.0)]),
            LineString([(E0 + 2.0, N0 + 30.0), (E0 + 30.0, N0 + 30.0)]),
            LineString([(E0 + 2.0, N0 + 35.0), (E0 + 30.0, N0 + 35.0)]),
        ],
        crs="EPSG:3011",
    ).to_file(gpkg, layer="gator", driver="GPKG")

    lankar = _lankar_fran_gator_gpkg(gpkg, (E0, N0, E0 + 40.0, N0 + 40.0))
    assert len(lankar) == 3  # kaj exkluderas
    assert lankar[0].gatunamn == "Vasagatan"
    assert lankar[1].gatunamn is None
    assert lankar[2].gatunamn is None
    assert all(lk.adt_fordon_dygn is None and lk.adt_kalla is None for lk in lankar)


def test_komplettera_bevarar_nvdb_kommun_amvd_och_omatchad_gator_gpkg(tmp_path: Path) -> None:
    geo_rot = tmp_path / "geo"
    sida_m = 40.0
    rid = f"mm_{int(E0)}_{int(N0)}"
    tmp_k1 = geo_rot / "_tmp_k1"
    rm = tmp_k1 / rid
    rm.mkdir(parents=True, exist_ok=True)
    terr = np.full((40, 40), 12.0, dtype=np.float32)
    osak = np.full((40, 40), 0.02, dtype=np.float32)
    ms = np.full((40, 40), 1, dtype=np.uint8)
    kw_tif = {"x_min": E0, "y_max": N0 + sida_m, "pixelstorlek": 1.0}
    skriv_geotiff(rm / "mark.tif", terr, **kw_tif)
    skriv_geotiff(rm / "terrang.tif", terr, **kw_tif)
    skriv_geotiff(rm / "osakerhet.tif", osak, **kw_tif)
    skriv_geotiff(rm / "markslag.tif", ms, **kw_tif)
    skriv_byggnader_gpkg(rm / "byggnader.gpkg", (), (E0, N0, E0 + sida_m, N0 + sida_m))
    (rm / "recept.json").write_text(
        json.dumps({"geo_id": "gbg-merge", "ruta_id": rid, "k1_version": 2, "overlapp_m": 0.0}),
        encoding="utf-8",
    )
    gpd.GeoDataFrame(
        {
            "kategori": ["gata", "gata"],
            "gatunamn": ["Parkgatan", "Okand Sidogata"],
        },
        geometry=[
            LineString([(E0 + 4.0, N0 + 16.0), (E0 + 36.0, N0 + 16.0)]),
            LineString([(E0 + 4.0, N0 + 28.0), (E0 + 36.0, N0 + 28.0)]),
        ],
        crs="EPSG:3011",
    ).to_file(tmp_k1 / "gator.gpkg", layer="gator", driver="GPKG")
    lg_k1 = lagra(geo_rot, tmp_k1)
    skriv_oppenhet_toml(lg_k1.mapp, oppen=True, licens="CC0-1.0", kalla="Test K1", anledning="Test")

    tmp_ra = geo_rot / "_tmp_ra"
    tmp_ra.mkdir(parents=True, exist_ok=True)
    (tmp_ra / "kallor.json").write_text('{"kalla": "test"}\n', encoding="utf-8")
    lg_ra = lagra(geo_rot, tmp_ra)
    skriv_oppenhet_toml(lg_ra.mapp, oppen=False, licens="intern", kalla="Test", anledning="Test")

    skriv_manifest(
        geo_rot,
        {
            "kontrakt": KONTRAKT_GEOGRAFI,
            "id": "gbg-merge",
            "version": "v1",
            "status": STATUS_PUBLICERAD,
            "namn": "Test merge v1",
            "kommun": "goteborg",
            "koordinater": {"publicering_epsg": 3011, "intern_epsg": 3011},
            "karna_3011": [E0 + 4.0, N0 + 4.0, E0 + sida_m - 4.0, N0 + sida_m - 4.0],
            "gransen_3011": [E0, N0, E0 + sida_m, N0 + sida_m],
            "kvalitetsgrind": {"godkand": True, "tid": "2026-12-01T00:00:00Z"},
            "parametrar": {"upplosning_m": 1.0, "byggnadskalla": "filpaket", "villkor_kontrollerade": True},
            "lager": {
                "k1_rutnat": {"sha256": lg_k1.sha256, "rutor": [rid], "filer": [{"fil": f, "sha256": s} for f, s in lg_k1.filer]},
                "radata": {"sha256": lg_ra.sha256, "filer": [{"fil": f, "sha256": s} for f, s in lg_ra.filer]},
            },
            "kallor": {"hojd": {"kalla": "Test", "licens": "CC0-1.0"}, "byggnader": {"kalla": "Test", "licens": "CC0-1.0"}},
            "oppen_for_mcp": True,
        },
    )
    skriv_oppenhet_toml(
        versionsmapp(geo_rot, "gbg-merge", "v1"),
        oppen=True,
        licens="CC0-1.0",
        kalla="Test bas",
        anledning="Öppen basgeografi för test.",
    )

    e_a, n_a = transformera(E0 + 5.0, N0 + 8.0, EPSG_INTERN, EPSG_LANTMATERIET)
    e_b, n_b = transformera(E0 + 35.0, N0 + 8.0, EPSG_INTERN, EPSG_LANTMATERIET)

    def fake_nvdb(_url: str, _body: bytes, _headers: Mapping[str, str]) -> bytes:
        return json.dumps(
            {
                "RESPONSE": {
                    "RESULT": [
                        {
                            "Trafik": [
                                {
                                    "Element_Id": "nvdb_e6",
                                    "Gatunamn": "Parkgatan",  # Samma gatunamn som kommun-CSV: NVDB ska INTE skrivas över!
                                    "Vaghallare": "Statlig",
                                    "Hastighetsgrans": 70,
                                    "ADT_fordon": 31000,
                                    "ADT_lastbilar": 3100,
                                    "Geometry": {
                                        "WKT-SWEREF99TM-3D": f"LINESTRING Z ({e_a:.2f} {n_a:.2f} 0, {e_b:.2f} {n_b:.2f} 0)"
                                    },
                                }
                            ]
                        }
                    ]
                }
            }
        ).encode("utf-8")

    res_v2 = komplettera_geografi(
        geo_rot,
        "gbg-merge@v1",
        hamta_trafikverket=True,
        trafikverket_nyckel="dummy-test-nyckel",
        trafikverket_hamtare=fake_nvdb,
        trafik_fil=REPO_ROT / "data" / "referens" / "goteborg_trafikmangder_amvd.csv",
        trafik_fran_baskarta=True,
        villkor_kontrollerade=True,
        kommun=las_kommun("goteborg", rot=REPO_ROT),
        skriv=lambda _rad: None,
    )
    lager = las_trafik_lager(geo_rot / "gbg-merge" / res_v2.version / "manifest.json")
    assert len(lager.lankar) == 3
    assert len({lk.lank_id for lk in lager.lankar}) == 3

    nvdb_lk = next(lk for lk in lager.lankar if lk.lank_id == "nvdb_e6")
    assert nvdb_lk.adt_fordon_dygn == 31000.0
    assert nvdb_lk.adt_kalla is not None and "NVDB" in nvdb_lk.adt_kalla

    kommun_lk = next(lk for lk in lager.lankar if lk.gatunamn == "Parkgatan" and lk.lank_id != "nvdb_e6")
    assert kommun_lk.adt_fordon_dygn is not None
    assert kommun_lk.adt_kalla is not None and "Trafikmängdskatalogen" in kommun_lk.adt_kalla

    okand_lk = next(lk for lk in lager.lankar if lk.gatunamn == "Okand Sidogata")
    assert okand_lk.adt_fordon_dygn is None
    assert okand_lk.adt_kalla is None


def test_komplettera_namnlos_gator_gpkg_och_automatisk_goteborg_referens_csv(tmp_path: Path) -> None:
    """Namnlös `gator.gpkg` (verkligt Göteborgsschema) + omätt NVDB-länk + `trafik_fil=None` löser `[trafik].referens_csv`."""
    geo_rot = tmp_path / "geo_auto"
    sida_m = 40.0
    rid = f"mm_{int(E0)}_{int(N0)}"
    tmp_k1 = geo_rot / "_tmp_k1"
    rm = tmp_k1 / rid
    rm.mkdir(parents=True, exist_ok=True)
    terr = np.full((40, 40), 12.0, dtype=np.float32)
    osak = np.full((40, 40), 0.02, dtype=np.float32)
    ms = np.full((40, 40), 1, dtype=np.uint8)
    kw_tif = {"x_min": E0, "y_max": N0 + sida_m, "pixelstorlek": 1.0}
    skriv_geotiff(rm / "mark.tif", terr, **kw_tif)
    skriv_geotiff(rm / "terrang.tif", terr, **kw_tif)
    skriv_geotiff(rm / "osakerhet.tif", osak, **kw_tif)
    skriv_geotiff(rm / "markslag.tif", ms, **kw_tif)
    skriv_byggnader_gpkg(rm / "byggnader.gpkg", (), (E0, N0, E0 + sida_m, N0 + sida_m))
    (rm / "recept.json").write_text(
        json.dumps({"geo_id": "gbg-auto", "ruta_id": rid, "k1_version": 2, "overlapp_m": 0.0}),
        encoding="utf-8",
    )
    # Verklig baskarte-gator.gpkg saknar gatunamnskolumn (bara kategori + typ).
    gpd.GeoDataFrame(
        {"kategori": ["gata"], "typ": ["Vägkant"]},
        geometry=[LineString([(E0 + 4.0, N0 + 28.0), (E0 + 36.0, N0 + 28.0)])],
        crs="EPSG:3011",
    ).to_file(tmp_k1 / "gator.gpkg", layer="gator", driver="GPKG")
    lg_k1 = lagra(geo_rot, tmp_k1)
    skriv_oppenhet_toml(lg_k1.mapp, oppen=True, licens="CC0-1.0", kalla="Test K1", anledning="Test")

    tmp_ra = geo_rot / "_tmp_ra"
    tmp_ra.mkdir(parents=True, exist_ok=True)
    (tmp_ra / "kallor.json").write_text('{"kalla": "test"}\n', encoding="utf-8")
    lg_ra = lagra(geo_rot, tmp_ra)
    skriv_oppenhet_toml(lg_ra.mapp, oppen=False, licens="intern", kalla="Test", anledning="Test")

    skriv_manifest(
        geo_rot,
        {
            "kontrakt": KONTRAKT_GEOGRAFI,
            "id": "gbg-auto",
            "version": "v1",
            "status": STATUS_PUBLICERAD,
            "namn": "Test auto goteborg v1",
            "kommun": "goteborg",
            "koordinater": {"publicering_epsg": 3011, "intern_epsg": 3011},
            "karna_3011": [E0 + 4.0, N0 + 4.0, E0 + sida_m - 4.0, N0 + sida_m - 4.0],
            "gransen_3011": [E0, N0, E0 + sida_m, N0 + sida_m],
            "kvalitetsgrind": {"godkand": True, "tid": "2026-12-01T00:00:00Z"},
            "parametrar": {"upplosning_m": 1.0, "byggnadskalla": "filpaket", "villkor_kontrollerade": True},
            "lager": {
                "k1_rutnat": {"sha256": lg_k1.sha256, "rutor": [rid], "filer": [{"fil": f, "sha256": s} for f, s in lg_k1.filer]},
                "radata": {"sha256": lg_ra.sha256, "filer": [{"fil": f, "sha256": s} for f, s in lg_ra.filer]},
            },
            "kallor": {"hojd": {"kalla": "Test", "licens": "CC0-1.0"}, "byggnader": {"kalla": "Test", "licens": "CC0-1.0"}},
            "oppen_for_mcp": True,
        },
    )
    skriv_oppenhet_toml(
        versionsmapp(geo_rot, "gbg-auto", "v1"),
        oppen=True,
        licens="CC0-1.0",
        kalla="Test bas",
        anledning="Öppen basgeografi för test.",
    )

    e_a, n_a = transformera(E0 + 5.0, N0 + 8.0, EPSG_INTERN, EPSG_LANTMATERIET)
    e_b, n_b = transformera(E0 + 35.0, N0 + 8.0, EPSG_INTERN, EPSG_LANTMATERIET)
    e_c, n_c = transformera(E0 + 5.0, N0 + 18.0, EPSG_INTERN, EPSG_LANTMATERIET)
    e_d, n_d = transformera(E0 + 35.0, N0 + 18.0, EPSG_INTERN, EPSG_LANTMATERIET)

    def fake_nvdb(_url: str, _body: bytes, _headers: Mapping[str, str]) -> bytes:
        return json.dumps(
            {
                "RESPONSE": {
                    "RESULT": [
                        {
                            "Trafik": [
                                {
                                    "Element_Id": "nvdb_vasagatan_umat",
                                    "Gatunamn": "Vasagatan",
                                    "Vaghallare": "Kommun",
                                    "Hastighetsgrans": 30,
                                    "ADT_fordon": None,
                                    "Geometry": {
                                        "WKT-SWEREF99TM-3D": f"LINESTRING Z ({e_a:.2f} {n_a:.2f} 0, {e_b:.2f} {n_b:.2f} 0)"
                                    },
                                },
                                {
                                    "Element_Id": "nvdb_statlig_mat",
                                    "Gatunamn": "Oscarsleden",
                                    "Vaghallare": "Statlig",
                                    "Hastighetsgrans": 70,
                                    "ADT_fordon": 24500,
                                    "ADT_lastbilar": 2450,
                                    "Geometry": {
                                        "WKT-SWEREF99TM-3D": f"LINESTRING Z ({e_c:.2f} {n_c:.2f} 0, {e_d:.2f} {n_d:.2f} 0)"
                                    },
                                },
                            ]
                        }
                    ]
                }
            }
        ).encode("utf-8")

    # trafik_fil=None ska automatiskt plocka upp goteborg.toml [trafik].referens_csv!
    res_v2 = komplettera_geografi(
        geo_rot,
        "gbg-auto@v1",
        hamta_trafikverket=True,
        trafikverket_nyckel="dummy-test-nyckel",
        trafikverket_hamtare=fake_nvdb,
        trafik_fil=None,
        trafik_fran_baskarta=True,
        villkor_kontrollerade=False,
        kommun=las_kommun("goteborg", rot=REPO_ROT),
        skriv=lambda _rad: None,
    )
    assert res_v2.oppen_for_mcp is True
    lager = las_trafik_lager(geo_rot / "gbg-auto" / res_v2.version / "manifest.json")
    assert len(lager.lankar) == 3

    vasa = next(lk for lk in lager.lankar if lk.lank_id == "nvdb_vasagatan_umat")
    assert vasa.adt_fordon_dygn == 6900.0
    assert vasa.adt_kalla is not None and "Trafikmängdskatalogen" in vasa.adt_kalla

    statlig = next(lk for lk in lager.lankar if lk.lank_id == "nvdb_statlig_mat")
    assert statlig.adt_fordon_dygn == 24500.0
    assert statlig.adt_kalla is not None and "NVDB" in statlig.adt_kalla

    gator_lk = next(lk for lk in lager.lankar if lk.lank_id.startswith("baskarta_gata_"))
    assert gator_lk.gatunamn is None
    assert gator_lk.adt_fordon_dygn is None
    assert gator_lk.adt_kalla is None


def test_komplettera_deduplicerar_gator_gpkg_mot_amvd_linjestring_gpkg(tmp_path: Path) -> None:
    """LineString-.gpkg + `gator.gpkg` får aldrig dubbla gator eller falsk ÅDT=null-varning och bevarar omatchade från båda källor."""
    from unittest.mock import patch

    from data_inlasning.cache import DataInlasningFel
    from geografi.mappa import _las_rumslig_trafik_fil

    geo_rot = tmp_path / "geo_gpkg_merge"
    sida_m = 40.0
    rid = f"mm_{int(E0)}_{int(N0)}"
    tmp_k1 = geo_rot / "_tmp_k1"
    rm = tmp_k1 / rid
    rm.mkdir(parents=True, exist_ok=True)
    terr = np.full((40, 40), 12.0, dtype=np.float32)
    osak = np.full((40, 40), 0.02, dtype=np.float32)
    ms = np.full((40, 40), 1, dtype=np.uint8)
    kw_tif = {"x_min": E0, "y_max": N0 + sida_m, "pixelstorlek": 1.0}
    skriv_geotiff(rm / "mark.tif", terr, **kw_tif)
    skriv_geotiff(rm / "terrang.tif", terr, **kw_tif)
    skriv_geotiff(rm / "osakerhet.tif", osak, **kw_tif)
    skriv_geotiff(rm / "markslag.tif", ms, **kw_tif)
    skriv_byggnader_gpkg(rm / "byggnader.gpkg", (), (E0, N0, E0 + sida_m, N0 + sida_m))
    (rm / "recept.json").write_text(
        json.dumps({"geo_id": "gbg-gpkg-merge", "ruta_id": rid, "k1_version": 2, "overlapp_m": 0.0}),
        encoding="utf-8",
    )
    gpd.GeoDataFrame(
        {
            "kategori": ["gata", "gata"],
            "gatunamn": ["Storgatan", "Okand Sidogata"],
        },
        geometry=[
            LineString([(E0 + 4.0, N0 + 16.0), (E0 + 36.0, N0 + 16.0)]),
            LineString([(E0 + 4.0, N0 + 32.0), (E0 + 36.0, N0 + 32.0)]),
        ],
        crs="EPSG:3011",
    ).to_file(tmp_k1 / "gator.gpkg", layer="gator", driver="GPKG")
    lg_k1 = lagra(geo_rot, tmp_k1)
    skriv_oppenhet_toml(lg_k1.mapp, oppen=True, licens="CC0-1.0", kalla="Test K1", anledning="Test")

    tmp_ra = geo_rot / "_tmp_ra"
    tmp_ra.mkdir(parents=True, exist_ok=True)
    (tmp_ra / "kallor.json").write_text('{"kalla": "test"}\n', encoding="utf-8")
    lg_ra = lagra(geo_rot, tmp_ra)
    skriv_oppenhet_toml(lg_ra.mapp, oppen=False, licens="intern", kalla="Test", anledning="Test")

    skriv_manifest(
        geo_rot,
        {
            "kontrakt": KONTRAKT_GEOGRAFI,
            "id": "gbg-gpkg-merge",
            "version": "v1",
            "status": STATUS_PUBLICERAD,
            "namn": "Test gpkg merge v1",
            "kommun": "goteborg",
            "koordinater": {"publicering_epsg": 3011, "intern_epsg": 3011},
            "karna_3011": [E0 + 4.0, N0 + 4.0, E0 + sida_m - 4.0, N0 + sida_m - 4.0],
            "gransen_3011": [E0, N0, E0 + sida_m, N0 + sida_m],
            "kvalitetsgrind": {"godkand": True, "tid": "2026-12-01T00:00:00Z"},
            "parametrar": {"upplosning_m": 1.0, "byggnadskalla": "filpaket", "villkor_kontrollerade": True},
            "lager": {
                "k1_rutnat": {"sha256": lg_k1.sha256, "rutor": [rid], "filer": [{"fil": f, "sha256": s} for f, s in lg_k1.filer]},
                "radata": {"sha256": lg_ra.sha256, "filer": [{"fil": f, "sha256": s} for f, s in lg_ra.filer]},
            },
            "kallor": {"hojd": {"kalla": "Test", "licens": "CC0-1.0"}, "byggnader": {"kalla": "Test", "licens": "CC0-1.0"}},
            "oppen_for_mcp": True,
        },
    )
    skriv_oppenhet_toml(
        versionsmapp(geo_rot, "gbg-gpkg-merge", "v1"),
        oppen=True,
        licens="CC0-1.0",
        kalla="Test bas",
        anledning="Öppen basgeografi för test.",
    )

    amvd_gpkg = tmp_path / "amvd_linjer.gpkg"
    gpd.GeoDataFrame(
        {
            "gatunamn": ["Storgatan", "Tvargatan"],
            "adt": [4500, 1200],
        },
        geometry=[
            LineString([(E0 + 4.0, N0 + 16.0), (E0 + 36.0, N0 + 16.0)]),
            LineString([(E0 + 20.0, N0 + 4.0), (E0 + 20.0, N0 + 36.0)]),
        ],
        crs="EPSG:3011",
    ).to_file(amvd_gpkg, driver="GPKG")

    # 1. komplettera_geografi (och samma _las_rumslig_trafik_fil används i mappa_geografi):
    #    Storgatan ska dedupliceras bort ur gator_lankar -> exakt 3 länkar (Tvargatan + Okand Sidogata bevarade)
    #    och ingen falsk dubblettlänk med Storgatan + ÅDT=null.
    res_v2 = komplettera_geografi(
        geo_rot,
        "gbg-gpkg-merge@v1",
        trafik_fil=amvd_gpkg,
        trafik_fran_baskarta=True,
        villkor_kontrollerade=True,
        kommun=las_kommun("goteborg", rot=REPO_ROT),
        skriv=lambda _rad: None,
    )
    lager = las_trafik_lager(geo_rot / "gbg-gpkg-merge" / res_v2.version / "manifest.json")
    assert {(lk.gatunamn, lk.adt_fordon_dygn) for lk in lager.lankar} == {
        ("Storgatan", 4500.0),
        ("Tvargatan", 1200.0),
        ("Okand Sidogata", None),
    }
    assert len(lager.lankar) == 3

    # 2. Fall då las_lastkajen_trafik_gpkg kastar DataInlasningFel: kommunal LineString-läsare måste ändå
    #    anropas med vagnat_lankar=None först så Tvargatan (saknas i gator.gpkg) bevaras och Storgatan dedupliceras.
    gator_orig = _lankar_fran_gator_gpkg(lg_k1.mapp / "gator.gpkg", (E0, N0, E0 + sida_m, N0 + sida_m))
    with patch(
        "data_inlasning.trafikverket.las_lastkajen_trafik_gpkg",
        side_effect=DataInlasningFel("simulerat lastkajen-schemafel"),
    ):
        fil_lk, kvar_gator, _ = _las_rumslig_trafik_fil(
            amvd_gpkg,
            extent=(E0, N0, E0 + sida_m, N0 + sida_m),
            kall_epsg=3011,
            gator_lankar=gator_orig,
            nvdb_lankar=[],
        )
    assert [(lk.gatunamn, lk.adt_fordon_dygn) for lk in fil_lk] == [
        ("Storgatan", 4500.0),
        ("Tvargatan", 1200.0),
    ]
    assert [(lk.gatunamn, lk.adt_fordon_dygn) for lk in kvar_gator] == [("Okand Sidogata", None)]
