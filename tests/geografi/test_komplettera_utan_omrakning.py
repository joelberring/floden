# ruff: noqa: E501, F811
"""Tester för Etapp A: modulär påfyllning utan omräkning (`komplettera_geografi`),
snabbspår i `projektflytt.py` (< 50 ms, 0 cache-invalidering), `GET /api/projekt/<id>/installningar`,
CLI `floden geografi komplettera` samt MCP `utv_geografi_komplettera`.
"""

from __future__ import annotations

import json
import time
import tomllib
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pytest
from shapely.geometry import LineString, Point
from starlette.testclient import TestClient
from tests.floden_mcp.test_mcp_http import _initiera, anropa_verktyg
from tests.floden_mcp.test_mcp_utvecklingslage import _skapa_superadmin
from tests.floden_mcp.test_v1_mcp_sakerhet import _token
from tests.konto.conftest import (
    ANNA,
    Miljo,
    idp,  # noqa: F401
    klocka,  # noqa: F401
    miljo,  # noqa: F401
)
from tests.webb.test_skapa_projekt import Varld, skapa

from floden.cli import main as floden_main
from floden_mcp.dataklass import Policy
from floden_mcp.http import KontoSkydd
from floden_mcp.karna_api import FlodenTjanst
from floden_mcp.korlogg import Korlogg
from floden_mcp.server import bygg_server
from gemensamt.hash import sha256_fil
from geografi.komplettera import komplettera_geografi
from geografi.modell import (
    KONTRAKT_GEOGRAFI,
    STATUS_ARKIVERAD,
    STATUS_PUBLICERAD,
    STATUS_UTKAST,
    GeografiFel,
    lagra,
    las_manifest,
    manifest_status,
    skriv_manifest,
    versionsmapp,
)
from kommuner.konfig import KommunKonfig, las_kommun
from kommuner.projekt import hitta_grundfraga_fil, las_projekt, skapa_projekt
from kommuner.skapa import skriv_oppenhet_toml
from markmodell.byggnadsregister import ByggnadsPost, skriv_byggnader_gpkg
from testsvit.k1_io import skriv_geotiff
from webb.api import FlodenApiApp
from webb.projektflytt import (
    ar_ren_tillaggsuppdatering,
    flytta_projekt,
    hitta_nyare_tillaggs_geografi,
    torrkor_projektflytt,
)
from webb.projektkalla import hitta_projektmapp, projekt_oppenhet

REPO = Path(__file__).resolve().parents[2]
E0, N0 = 150_000.0, 6_580_000.0


def _kommun_goteborg() -> KommunKonfig:
    return las_kommun("goteborg", rot=REPO)


def _hus(bid: str, x0: float, y0: float, sida: float = 4.0) -> ByggnadsPost:
    return ByggnadsPost(
        byggnad_id=bid,
        polygon=(
            (x0, y0),
            (x0 + sida, y0),
            (x0 + sida, y0 + sida),
            (x0, y0 + sida),
            (x0, y0),
        ),
        takhojd_rh2000=22.0,
        markhojd_rh2000=12.0,
        hojd_m=10.0,
        kalla="laser",
        takform="platt",
        hojdkalla="laser_klass6",
    )


def _skapa_publicerad_bas(
    geo_rot: Path,
    *,
    geo_id: str = "goteborg-test",
    version: str = "v1",
    status: str = STATUS_PUBLICERAD,
    grind_godkand: bool = True,
    oppen_for_mcp: bool = True,
    stangd_baskarta: bool = False,
    s3_geografi: bool = False,
    kommun_id: str = "goteborg",
) -> tuple[str, dict[str, Any], str]:
    """Skapar en komplett K46-basgeografi med k1_rutnat, sankgraf_k2, horisont och radata."""
    sida_m = 40.0
    dx = 1.0
    n = int(sida_m / dx)
    y_max = N0 + sida_m
    rid = f"mm_{int(E0)}_{int(N0)}"

    lager_dict: dict[str, Any] = {}
    rutindex_innehall: bytes | None = None
    if s3_geografi:
        ri_obj = {
            "kontrakt": "floden-rutindex/v1",
            "kommun": kommun_id,
            "epsg": 3011,
            "rutstorlek_m": 500.0,
            "s3_prefix": f"geografi/{kommun_id}/",
            "rutor": {
                rid: {
                    "bbox_3011": [E0, N0, E0 + sida_m, y_max],
                    "k1_sha256": "a" * 64,
                    "sankgraf_k2_sha256": "b" * 64,
                    "horisont_sha256": "c" * 64,
                    "har_nan_i_karna": False,
                    "nan_andel_karna": 0.0,
                }
            },
        }
        rutindex_innehall = (json.dumps(ri_obj, indent=2, sort_keys=True) + "\n").encode("utf-8")
        vmapp = versionsmapp(geo_rot, geo_id, version)
        vmapp.mkdir(parents=True, exist_ok=True)
        ri_fil = vmapp / "rutindex.json"
        ri_fil.write_bytes(rutindex_innehall)
        ri_sha = sha256_fil(ri_fil)
        lager_dict["k1_rutnat"] = {
            "lagring": "s3",
            "kommun": kommun_id,
            "rutindex_fil": "rutindex.json",
            "rutindex_sha256": ri_sha,
            "sha256": ri_sha,
            "antal_rutor": 1,
            "rutor": [rid],
        }
        lager_dict["sankgraf_k2"] = {
            "lagring": "s3",
            "sha256": "b" * 64,
            "k1_sha256": ri_sha,
            "rutor": [rid],
        }
        lager_dict["horisont"] = {
            "lagring": "s3",
            "sha256": "c" * 64,
            "k1_sha256": ri_sha,
            "rutor": [rid],
        }
    else:
        terr = np.full((n, n), 12.0, dtype=np.float32)
        osak = np.full((n, n), 0.02, dtype=np.float32)
        ms = np.full((n, n), 1, dtype=np.uint8)
        tmp_k1 = geo_rot / f"_tmp_k1_{geo_id}_{version}"
        rm = tmp_k1 / rid
        rm.mkdir(parents=True, exist_ok=True)
        kw = {"x_min": E0, "y_max": y_max, "pixelstorlek": dx}
        skriv_geotiff(rm / "mark.tif", terr, **kw)
        skriv_geotiff(rm / "terrang.tif", terr, **kw)
        skriv_geotiff(rm / "osakerhet.tif", osak, **kw)
        skriv_geotiff(rm / "markslag.tif", ms, **kw)
        skriv_byggnader_gpkg(rm / "byggnader.gpkg", (_hus("b-1", E0 + 10.0, N0 + 10.0),), (E0, N0, E0 + sida_m, y_max))
        (rm / "recept.json").write_text(
            json.dumps({"geo_id": geo_id, "ruta_id": rid, "k1_version": 2, "overlapp_m": 0.0}) + "\n",
            encoding="utf-8",
        )
        lg_k1 = lagra(geo_rot, tmp_k1)
        skriv_oppenhet_toml(
            lg_k1.mapp,
            oppen=oppen_for_mcp and not stangd_baskarta,
            licens="intern" if stangd_baskarta else "CC0-1.0",
            kalla="Test K1",
            anledning="Test",
        )

        # Syntetiska förberäknade sankgraf_k2, horisont och radata för att bevisa exakt SHA-bevarande.
        for namn_l, filnamn, innehall in (
            ("sankgraf_k2", "sankgraf_k2.json", f'{{"kontrakt":"test-sg","geo":"{geo_id}"}}\n'),
            ("horisont", "horisont_lager.json", f'{{"kontrakt":"test-hor","geo":"{geo_id}"}}\n'),
            ("radata", "kallor.json", f'{{"kalla":"test","geo":"{geo_id}"}}\n'),
        ):
            tmp_l = geo_rot / f"_tmp_{namn_l}_{geo_id}_{version}"
            tmp_l.mkdir(parents=True, exist_ok=True)
            (tmp_l / filnamn).write_text(innehall, encoding="utf-8")
            lg_l = lagra(geo_rot, tmp_l)
            skriv_oppenhet_toml(
                lg_l.mapp,
                oppen=(oppen_for_mcp and not stangd_baskarta and namn_l != "radata"),
                licens="intern" if (stangd_baskarta or namn_l == "radata") else "CC0-1.0",
                kalla=f"Test {namn_l}",
                anledning="Test",
            )
            lager_dict[namn_l] = {
                "sha256": lg_l.sha256,
                **({"k1_sha256": lg_k1.sha256, "rutor": [rid]} if namn_l != "radata" else {}),
                "filer": [{"fil": f, "sha256": s} for f, s in lg_l.filer],
            }
        lager_dict["k1_rutnat"] = {
            "sha256": lg_k1.sha256,
            "rutor": [rid],
            "filer": [{"fil": f, "sha256": s} for f, s in lg_k1.filer],
        }

    manifest: dict[str, Any] = {
        "kontrakt": KONTRAKT_GEOGRAFI,
        "id": geo_id,
        "version": version,
        "status": status,
        "namn": f"Test {geo_id} {version}",
        "kommun": kommun_id,
        "koordinater": {"publicering_epsg": 3011, "intern_epsg": 3011},
        "karna_3011": [E0 + 4.0, N0 + 4.0, E0 + sida_m - 4.0, y_max - 4.0],
        "gransen_3011": [E0, N0, E0 + sida_m, y_max],
        "buffert": {"vald_m": 4.0, "tillrinning_nar_kanten": False},
        "parametrar": {
            "upplosning_m": dx,
            "byggnadskalla": "lokal_fil" if stangd_baskarta else "filpaket",
            "villkor_kontrollerade": oppen_for_mcp and not stangd_baskarta,
        },
        "forberakningar": {
            "tillrinning": {"nar_kanten": False},
            "hojdmodell_kvalitet": {"hog_nan_flagga": False, "rutor_over_troskel": []},
        },
        "kvalitetsgrind": {
            "godkand": grind_godkand,
            "k1_sha256": lager_dict["k1_rutnat"]["sha256"],
            "fel": [] if grind_godkand else ["NaN-lucka i kärnan"],
        },
        "flaggor": {"kvalitetsgrind_godkand": grind_godkand},
        "kallor": {
            "hojd": {"kalla": "filpaket", "licens": "CC0-1.0"},
            "byggnader": {
                "kalla": "lokal_fil" if stangd_baskarta else "filpaket",
                "licens": "intern" if stangd_baskarta else "CC0-1.0",
                "stangd": stangd_baskarta,
            },
        },
        "lager": lager_dict,
        "oppen_for_mcp": oppen_for_mcp and not stangd_baskarta,
        "varningar": [],
    }
    skriv_oppenhet_toml(
        versionsmapp(geo_rot, geo_id, version),
        oppen=oppen_for_mcp and not stangd_baskarta,
        licens="intern" if stangd_baskarta else "CC0-1.0",
        kalla="Basgeografi test",
        anledning="Test",
    )
    _, sha = skriv_manifest(geo_rot, manifest)
    return f"{geo_id}@{version}", manifest, sha


def _skriv_trafik_gpkg_fixture(fil: Path, *, adt: float = 8500.0) -> Path:
    gdf = gpd.GeoDataFrame(
        {
            "gatunamn": ["Haga Nygata", "Sprängkullsgatan"],
            "ADT_total": [adt, adt + 1500.0],
            "ADT_tung": [425.0, 600.0],
            "hastighet": [40.0, 50.0],
            "matar": [2025, 2025],
        },
        geometry=[
            LineString([(E0 + 8.0, N0 + 15.0), (E0 + 32.0, N0 + 15.0)]),
            LineString([(E0 + 15.0, N0 + 8.0), (E0 + 15.0, N0 + 32.0)]),
        ],
        crs=3011,
    )
    gdf.to_file(fil, driver="GPKG")
    return fil


def _skriv_trad_gpkg_fixture(fil: Path) -> Path:
    gdf = gpd.GeoDataFrame(
        {
            "Tradslag": ["Ek", "Bok"],
            "Stamomkrets": [310.0, 220.0],
            "Diameter": [None, 70.0],
        },
        geometry=[
            Point(E0 + 18.0, N0 + 18.0),
            Point(E0 + 22.0, N0 + 22.0),
        ],
        crs=3011,
    )
    gdf.to_file(fil, driver="GPKG")
    return fil


def _tom_geojson_hamtare(_url: str) -> bytes:
    return json.dumps({"type": "FeatureCollection", "features": []}).encode("utf-8")


# ------------------------------------------------------------------ 1. 0 omräkning & K38


def test_komplettera_geografi_0_omrakning_identiska_sha_och_arkiverar_v1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bevisar 0 anrop till K1-/sänkgraf-/horisontbyggare, bitidentiska SHA-256-pekare,
    kopierad grön kvalitetsgrind, additiva bas_version/andrade_lager och arkiverad v1."""
    geo_rot = tmp_path / "geo"
    ref_v1, m_v1, sha_v1 = _skapa_publicerad_bas(geo_rot, version="v1", oppen_for_mcp=True)
    trafik_fil = _skriv_trafik_gpkg_fixture(tmp_path / "trafik.gpkg")

    # Monkeypatcha samtliga tunga byggare till att kasta AssertionError -> bevisar 0 anrop!
    def _forbjudet(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("K1-/sänkgraf-/horisontbyggare får ALDRIG anropas under komplettera_geografi!")

    import dagsljus.horisont as hor_mod
    import geografi.kvalitetsgrind as grind_mod
    import geografi.mappa as mappa_mod
    import kommuner.k1_filpaket as k1fp_mod
    import lantmateriet.bygg as lmbygg_mod
    import vatten.blaytor as blaytor_mod

    monkeypatch.setattr(mappa_mod, "mappa_geografi", _forbjudet)
    monkeypatch.setattr(mappa_mod, "forberakna_geografi_lager", _forbjudet)
    monkeypatch.setattr(mappa_mod, "forberakna_sankgraf_k2_lager", _forbjudet)
    monkeypatch.setattr(mappa_mod, "forberakna_horisont_lager", _forbjudet)
    monkeypatch.setattr(grind_mod, "kor_kvalitetsgrind", _forbjudet)
    monkeypatch.setattr(k1fp_mod, "bygg_omrade_filpaket", _forbjudet)
    monkeypatch.setattr(lmbygg_mod, "bygg_omrade", _forbjudet)
    monkeypatch.setattr(blaytor_mod, "bygg_graf", _forbjudet)
    monkeypatch.setattr(hor_mod, "horisont_riktning_ruta", _forbjudet)

    res = komplettera_geografi(
        geo_rot,
        ref_v1,
        trafik_fil=trafik_fil,
        hamta_skyddad_natur=True,
        skyddad_natur_hamtare=_tom_geojson_hamtare,
        skogsstyrelsen_hamtare=_tom_geojson_hamtare,
        vmi_hamtare=lambda _url: b"",
        villkor_kontrollerade=True,
        kommun=_kommun_goteborg(),
        skriv=lambda _rad: None,
    )

    assert res.ref == "goteborg-test@v2"
    assert res.bas_ref == "goteborg-test@v1"
    assert res.bas_version == "v1"
    assert res.version == "v2"
    assert res.status == STATUS_PUBLICERAD
    assert res.andrade_lager == ("skyddad_natur", "trafik")
    assert res.arkiverade_versioner == ("v1",)
    assert res.oppen_for_mcp is True

    # Verifiera att v2 pekar på EXAKT samma SHA-256 för k1_rutnat, sankgraf_k2, horisont och radata!
    m_v2, sha_v2 = las_manifest(geo_rot, res.ref, verifiera=True)
    assert sha_v2 == res.manifest_sha256
    assert m_v2["bas_version"] == "v1"
    assert m_v2["andrade_lager"] == ["skyddad_natur", "trafik"]
    assert m_v2["kvalitetsgrind"] == m_v1["kvalitetsgrind"]
    for oforandrat in ("k1_rutnat", "sankgraf_k2", "horisont", "radata"):
        assert m_v2["lager"][oforandrat] == m_v1["lager"][oforandrat]
    assert m_v2["lager"]["trafik"]["antal_lankar"] == 2
    assert m_v2["lager"]["trafik"]["antal_med_adt"] == 2
    assert "skyddad_natur" in m_v2["lager"]

    # v1 har arkiverats enbart via status.json -> v1/manifest.json SHA-256 är 100 % oförändrad!
    m_v1_efter, sha_v1_efter = las_manifest(geo_rot, ref_v1, verifiera=False)
    assert sha_v1_efter == sha_v1
    assert manifest_status(m_v1_efter) == STATUS_ARKIVERAD
    assert m_v1_efter["ersatt_av"] == "v2"

    # K38: v2/oppenhet.toml är öppen eftersom bas och nya lager är öppna!
    with (versionsmapp(geo_rot, "goteborg-test", "v2") / "oppenhet.toml").open("rb") as fh:
        opp_v2 = tomllib.load(fh)
    assert opp_v2["oppen"] is True
    assert opp_v2["licens"] == "CC0-1.0"


def test_komplettera_geografi_k38_fail_closed_och_nekar_utkast_och_underkand(tmp_path: Path) -> None:
    """K38 fail-closed: trad_fil utan villkor_kontrollerade stänger oppen_for_mcp + oppenhet.toml;
    utkast och underkänd kvalitetsgrind nekas hårt."""
    geo_rot = tmp_path / "geo"
    ref_v1, _, _ = _skapa_publicerad_bas(geo_rot, version="v1", oppen_for_mcp=True)
    trad_fil = _skriv_trad_gpkg_fixture(tmp_path / "trad.gpkg")

    # 1. trad_fil UTAN villkor_kontrollerade -> K38 fail-closed!
    res_stangd = komplettera_geografi(
        geo_rot,
        ref_v1,
        trad_fil=trad_fil,
        villkor_kontrollerade=False,
        kommun=_kommun_goteborg(),
        skriv=lambda _rad: None,
    )
    assert res_stangd.oppen_for_mcp is False
    assert res_stangd.andrade_lager == ("tradpunkter",)
    m_v2, _ = las_manifest(geo_rot, res_stangd.ref, verifiera=True)
    assert m_v2["oppen_for_mcp"] is False
    with (versionsmapp(geo_rot, "goteborg-test", "v2") / "oppenhet.toml").open("rb") as fh:
        opp_v2 = tomllib.load(fh)
    assert opp_v2["oppen"] is False

    # 2. trad_fil MED villkor_kontrollerade på öppen bas -> bevarar öppenhet!
    res_oppen = komplettera_geografi(
        geo_rot,
        ref_v1,
        trad_fil=trad_fil,
        villkor_kontrollerade=True,
        kommun=_kommun_goteborg(),
        skriv=lambda _rad: None,
    )
    assert res_oppen.version == "v3"
    assert res_oppen.oppen_for_mcp is True
    with (versionsmapp(geo_rot, "goteborg-test", "v3") / "oppenhet.toml").open("rb") as fh:
        opp_v3 = tomllib.load(fh)
    assert opp_v3["oppen"] is True

    # 3. Utkast nekas hårt!
    _skapa_publicerad_bas(geo_rot, geo_id="utkast-geo", version="utkast", status=STATUS_UTKAST)
    with pytest.raises(GeografiFel):
        komplettera_geografi(
            geo_rot,
            "utkast-geo@utkast",
            trad_fil=trad_fil,
            skriv=lambda _rad: None,
        )

    # 4. Underkänd kvalitetsgrind nekas hårt!
    _skapa_publicerad_bas(
        geo_rot, geo_id="underkand-geo", version="v1", status=STATUS_PUBLICERAD, grind_godkand=False
    )
    with pytest.raises(GeografiFel, match="underkänd kvalitetsgrind"):
        komplettera_geografi(
            geo_rot,
            "underkand-geo@v1",
            trad_fil=trad_fil,
            skriv=lambda _rad: None,
        )

    # 5. Utan begärda källor nekas hårt!
    with pytest.raises(GeografiFel, match="minst en tilläggskälla"):
        komplettera_geografi(geo_rot, ref_v1, skriv=lambda _rad: None)


def test_komplettera_geografi_bevarar_s3_stadsgeografi_och_rutindex(tmp_path: Path) -> None:
    """S3-stadsgeografi (`lagring: 's3'`, `rutindex_fil`) behåller alla S3-fält och kopierar rutindex.json."""
    geo_rot = tmp_path / "geo"
    ref_v1, m_v1, _ = _skapa_publicerad_bas(
        geo_rot, geo_id="goteborg-centrum", version="v1", s3_geografi=True, oppen_for_mcp=True
    )
    trafik_fil = _skriv_trafik_gpkg_fixture(tmp_path / "gbg_trafik.gpkg")

    res = komplettera_geografi(
        geo_rot,
        ref_v1,
        trafik_fil=trafik_fil,
        villkor_kontrollerade=True,
        kommun=_kommun_goteborg(),
        skriv=lambda _rad: None,
    )
    assert res.ref == "goteborg-centrum@v2"
    m_v2, _ = las_manifest(geo_rot, res.ref, verifiera=False)
    assert m_v2["lager"]["k1_rutnat"] == m_v1["lager"]["k1_rutnat"]
    assert m_v2["lager"]["k1_rutnat"]["lagring"] == "s3"
    assert m_v2["lager"]["k1_rutnat"]["rutindex_fil"] == "rutindex.json"
    assert m_v2["lager"]["sankgraf_k2"] == m_v1["lager"]["sankgraf_k2"]
    assert m_v2["lager"]["horisont"] == m_v1["lager"]["horisont"]
    assert (versionsmapp(geo_rot, "goteborg-centrum", "v2") / "rutindex.json").is_file()
    assert ar_ren_tillaggsuppdatering(m_v1, m_v2) is True

    # Ändrad rutindex_sha256 -> INTE ren tilläggsuppdatering!
    m_v2_annan_ri = json.loads(json.dumps(m_v2))
    m_v2_annan_ri["lager"]["k1_rutnat"]["rutindex_sha256"] = "f" * 64
    assert ar_ren_tillaggsuppdatering(m_v1, m_v2_annan_ri) is False


# ------------------------------------------------------------------ 2. Snabbspår projektflytt (< 50 ms)


def test_projektflytt_snabbspar_under_50ms_utan_omrakning_och_bevarar_cacher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ren tilläggsuppdatering hoppar över terräng-/skyfallsdiff, går på < 50 ms, lämnar
    skyfall.toml/dagsljus.toml/K50 helt orörda och följer K38 fail-closed."""
    geo_rot = tmp_path / "geo"
    proj_rot = tmp_path / "projekt"
    konfig_fil = tmp_path / "config.toml"
    konfig_fil.write_text("", encoding="utf-8")
    kommun = _kommun_goteborg()

    ref_v1, m_v1, _ = _skapa_publicerad_bas(geo_rot, version="v1", oppen_for_mcp=True)
    avgr = (E0 + 6.0, N0 + 6.0, E0 + 34.0, N0 + 34.0)
    proj = skapa_projekt(
        kommun,
        ref=ref_v1,
        avgransning=avgr,
        namn="Haga Snabbspår",
        konto_id=None,
        geo_rot=geo_rot,
        projektrot=proj_rot,
        konfig={},
        konfig_fil=konfig_fil,
        skriv=lambda _: None,
    )

    # Spara användarritat K50-lager och registrera ursprungliga mtime_ns på frågefilerna.
    k50_fil = proj.mapp / "k50_ritlager.json"
    k50_text = json.dumps({"kontrakt": "floden-ritlager/v1", "objekt": [{"typ": "byggnad_ny"}]})
    k50_fil.write_text(k50_text, encoding="utf-8")
    sky_fil = hitta_grundfraga_fil(proj.mapp, "skyfall")
    dag_fil = hitta_grundfraga_fil(proj.mapp, "dagsljus")
    assert sky_fil is not None and dag_fil is not None
    sky_mtime_fore = sky_fil.stat().st_mtime_ns
    dag_mtime_fore = dag_fil.stat().st_mtime_ns

    # Komplettera v1 -> v2 med trafik.
    trafik_fil = _skriv_trafik_gpkg_fixture(tmp_path / "trafik.gpkg")
    res_v2 = komplettera_geografi(
        geo_rot,
        ref_v1,
        trafik_fil=trafik_fil,
        villkor_kontrollerade=True,
        kommun=kommun,
        skriv=lambda _: None,
    )

    # Upptäckt av nyare tilläggsgeografi före flytt.
    nyare = hitta_nyare_tillaggs_geografi(proj.mapp, geo_rot)
    assert nyare is not None
    assert nyare["ref"] == res_v2.ref
    assert nyare["andrade_lager"] == ["trafik"]
    assert "väglänkar" in nyare["sammanfattning"]

    # Monkeypatcha tunga diff-funktioner i projektflytt till att kasta AssertionError!
    import webb.projektflytt as pf_mod

    def _ingen_tung_diff(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("Tung terräng-/skyfallsdiff får aldrig köras vid ren tilläggsuppdatering!")

    monkeypatch.setattr(pf_mod, "_berakna_byggnads_diff", _ingen_tung_diff)
    monkeypatch.setattr(pf_mod, "_berakna_markhojd_diff", _ingen_tung_diff)
    monkeypatch.setattr(pf_mod, "_berakna_skyfall_diff", _ingen_tung_diff)

    diff = torrkor_projektflytt(proj.mapp, geo_rot, res_v2.ref)
    assert diff.geometri_oforandrad is True
    assert len(diff.andrade_tillaggslager) == 1
    assert diff.andrade_tillaggslager[0]["lager"] == "trafik"
    assert diff.andrade_tillaggslager[0]["status"] == "tillagd"

    t0 = time.perf_counter()
    ut = flytta_projekt(proj.mapp, geo_rot, res_v2.ref, utford_av="konto-anna", kommun=kommun)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert elapsed_ms < 50.0, f"Snabbspår projektflytt tog {elapsed_ms:.1f} ms (krav < 50 ms)!"
    assert ut["geometri_oforandrad"] is True
    assert ut["regenererade_fragor"] == []
    assert ut["andrade_tillaggslager"][0]["lager"] == "trafik"

    # skyfall.toml, dagsljus.toml och K50 är 100 % bit- och mtime-oförändrade (0 cache-invalidering)!
    assert sky_fil.stat().st_mtime_ns == sky_mtime_fore
    assert dag_fil.stat().st_mtime_ns == dag_mtime_fore
    assert k50_fil.read_text(encoding="utf-8") == k50_text
    assert las_projekt(proj.mapp)["geografi"] == res_v2.ref
    assert projekt_oppenhet(proj.mapp)[0] is True

    # Efter flytt finns ingen nyare tilläggsgeografi längre.
    assert hitta_nyare_tillaggs_geografi(proj.mapp, geo_rot) is None

    # Komplettera v2 -> v3 med stängt trädlager (K38 fail-closed): projektets oppenhet.toml blir stängt!
    trad_fil = _skriv_trad_gpkg_fixture(tmp_path / "trad.gpkg")
    res_v3 = komplettera_geografi(
        geo_rot,
        res_v2.ref,
        trad_fil=trad_fil,
        villkor_kontrollerade=False,
        kommun=kommun,
        skriv=lambda _: None,
    )
    assert res_v3.oppen_for_mcp is False
    flytta_projekt(proj.mapp, geo_rot, res_v3.ref, kommun=kommun)
    assert projekt_oppenhet(proj.mapp)[0] is False
    assert len(las_projekt(proj.mapp)["flyttlogg"]) == 2


# ------------------------------------------------------------------ 3. API installningar + 1-klicksflytt


def test_api_projekt_installningar_exponerar_nyare_tillagg_endast_for_utredare_och_1_klick(
    tmp_path: Path, miljo: Miljo
) -> None:
    """`GET /api/projekt/<id>/installningar` exponerar `nyare_tillaggs_geografi` enbart för
    utredare/ägare/superadmin (aldrig för läsare/utomstående), och 1-klicks-POST aktiverar
    trafiklagret direkt utan omräkning."""
    geo_rot = tmp_path / "geo"
    (tmp_path / "config.toml").write_text("", encoding="utf-8")
    kommun = _kommun_goteborg()
    ref_v1, _, _ = _skapa_publicerad_bas(geo_rot, version="v1", oppen_for_mcp=True)

    v = Varld({"rot": tmp_path, "kommun": kommun}, miljo)
    try:
        avgr = [E0 + 6.0, N0 + 6.0, E0 + 34.0, N0 + 34.0]
        st_sk, d_sk = skapa(v, "anna", "Haga Tillägg", avgr)
        assert st_sk == 201, d_sk
        pid = d_sk["projekt_id"]
        mapp = hitta_projektmapp(v.rot / "projekt", pid, tillat_projektid=False)
        assert mapp is not None
        v.reg.ge_projektroll(v.konton["anna"], v.konton["bo"], pid, "lasare")

        # Komplettera v1 -> v2 med trafik.
        trafik_fil = _skriv_trafik_gpkg_fixture(tmp_path / "trafik.gpkg")
        res_v2 = komplettera_geografi(
            geo_rot,
            ref_v1,
            trafik_fil=trafik_fil,
            villkor_kontrollerade=True,
            kommun=kommun,
            skriv=lambda _: None,
        )

        # 1. Utloggad -> 401; utomstående (Di) -> 404.
        assert v.http(None, "GET", f"/api/projekt/{pid}/installningar")[0] == 401
        assert v.http("di", "GET", f"/api/projekt/{pid}/installningar")[0] == 404

        # 2. Läsare (Bo) -> 200 men FÅR INTE se `nyare_tillaggs_geografi`!
        st_bo, d_bo = v.http("bo", "GET", f"/api/projekt/{pid}/installningar")
        assert st_bo == 200, d_bo
        assert "nyare_tillaggs_geografi" not in d_bo

        # 3. Utredare/ägare (Anna) och superadmin (Cy) ser `nyare_tillaggs_geografi`!
        for akt in ("anna", "cy"):
            st_i, d_i = v.http(akt, "GET", f"/api/projekt/{pid}/installningar")
            assert st_i == 200, d_i
            ny = d_i.get("nyare_tillaggs_geografi")
            assert isinstance(ny, dict)
            assert ny["ref"] == res_v2.ref
            assert ny["andrade_lager"] == ["trafik"]
            assert "sammanfattning" in ny and ny["sammanfattning"]

        # 4. 1-klicksaktivering via POST /api/projekt/<id>/flytta med CSRF!
        st_fl, d_fl = v.http(
            "anna",
            "POST",
            f"/api/projekt/{pid}/flytta",
            {"geografi": res_v2.ref, "torrkor": False},
        )
        assert st_fl == 200, d_fl
        assert d_fl["geometri_oforandrad"] is True
        assert d_fl["till_geografi"] == res_v2.ref

        # Efter aktivering: nyare_tillaggs_geografi är None och projektets trafiklager syns direkt!
        st_efter, d_efter = v.http("anna", "GET", f"/api/projekt/{pid}/installningar")
        assert st_efter == 200
        assert d_efter["nyare_tillaggs_geografi"] is None
        st_tr, d_tr = v.http("anna", "GET", f"/api/projekt/{pid}/trafik")
        assert st_tr == 200, d_tr
        assert d_tr["har_trafiklager"] is True
        assert len(d_tr["features"]) == 2
    finally:
        v.app.stang()


# ------------------------------------------------------------------ 4. CLI & MCP


def test_cli_geografi_komplettera_skapar_ny_version_med_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`floden geografi komplettera <id@v1> --trafik-fil ... --villkor-kontrollerade --json`."""
    geo_rot = tmp_path / "geo"
    ref_v1, m_v1, _ = _skapa_publicerad_bas(geo_rot, version="v1", oppen_for_mcp=True)
    trafik_fil = _skriv_trafik_gpkg_fixture(tmp_path / "cli_trafik.gpkg")

    rc = floden_main(
        [
            "geografi",
            "komplettera",
            ref_v1,
            "--georot",
            str(geo_rot),
            "--trafik-fil",
            str(trafik_fil),
            "--villkor-kontrollerade",
            "--json",
        ]
    )
    assert rc == 0
    ut = json.loads(capsys.readouterr().out)
    assert ut["ref"] == "goteborg-test@v2"
    assert ut["bas_version"] == "v1"
    assert ut["andrade_lager"] == ["trafik"]
    assert ut["oppen_for_mcp"] is True

    m_v2, _ = las_manifest(geo_rot, "goteborg-test@v2", verifiera=True)
    assert m_v2["lager"]["k1_rutnat"]["sha256"] == m_v1["lager"]["k1_rutnat"]["sha256"]


def test_mcp_utv_geografi_komplettera_trippellas_och_k38(
    miljo: Miljo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`utv_geografi_komplettera` följer trippellås + K38 (nekar stängd geografi) och fungerar för superadmin."""
    _, sup_token = _skapa_superadmin(miljo)
    anna_token = _token(miljo, ANNA)
    konfig_fil = tmp_path / "config.toml"
    konfig_fil.write_text("", encoding="utf-8")
    geo_rot = tmp_path / "geo"
    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=konfig_fil,
        fragemappar=[tmp_path / "fragor"],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        kartverktygsmapp=tmp_path / "kartverktyg",
        rapportmapp=tmp_path / "rapporter",
        geomapp=geo_rot,
        projektmapp=tmp_path / "projekt",
        konto=miljo.adapter,
    )
    tjanst = FlodenTjanst(app, rot=REPO, mcp_mapp=tmp_path / "mcp")
    logg = Korlogg(tmp_path / "mcp" / "korlogg.jsonl")
    server = bygg_server(
        tjanst,
        policy=Policy(),
        logg=logg,
        miljo={"FLODEN_MCP_UTVECKLINGSLAGE": "1"},
        behorighet=miljo.adapter.har_roll,
    )
    skydd = KontoSkydd(
        server.streamable_http_app(host="0.0.0.0"),  # noqa: S104
        miljo.adapter,
    )
    _skapa_publicerad_bas(geo_rot, geo_id="goteborg-test", version="v1", oppen_for_mcp=True)
    _skapa_publicerad_bas(
        geo_rot,
        geo_id="stockholm-test",
        version="v1",
        oppen_for_mcp=False,
        stangd_baskarta=True,
        kommun_id="stockholm",
    )

    # Stubba externa WFS-/VMI-hämtare i skyddad_natur så testet är 100 % offline.
    import data_inlasning.skyddad_natur as sn_mod
    from data_inlasning.skyddad_natur import (
        SkogligaVardenResultat,
        SkyddadNaturFel,
        SkyddadNaturResultat,
    )

    monkeypatch.setattr(
        sn_mod,
        "hamta_skyddad_natur_wfs",
        lambda karna, **_kw: SkyddadNaturResultat(
            karna_3011=karna, buffert_m=1000.0, omraden=(), kallor_sha256={}, varningar=()
        ),
    )
    monkeypatch.setattr(
        sn_mod,
        "hamta_skogsstyrelsen_naturvarden",
        lambda karna, **_kw: SkogligaVardenResultat(
            karna_3011=karna, buffert_m=1000.0, objekt=(), kallor_sha256={}, varningar=()
        ),
    )
    monkeypatch.setattr(
        sn_mod,
        "hamta_vmi_lan_zip",
        lambda *_a, **_kw: (_ for _ in ()).throw(SkyddadNaturFel("offline i test")),
    )

    try:
        with TestClient(skydd, base_url="http://floden.test") as klient:
            # 1. Icke-superadmin nekas av trippellåset (403)!
            sess_a = _initiera(klient, {"Authorization": f"Bearer {anna_token}"})
            fel_a, text_a, _ = anropa_verktyg(
                klient,
                sess_a,
                "utv_geografi_komplettera",
                {"ref": "goteborg-test@v1", "hamta_skyddad_natur": True},
            )
            assert fel_a and "403" in text_a

            sess = _initiera(klient, {"Authorization": f"Bearer {sup_token}"})

            # 2. Stängd geografi (Stockholm) nekas alltid av K38!
            fel_st, text_st, _ = anropa_verktyg(
                klient,
                sess,
                "utv_geografi_komplettera",
                {"ref": "stockholm-test@v1", "hamta_skyddad_natur": True, "villkor_kontrollerade": True},
            )
            assert fel_st and "K38" in text_st

            # 3. Öppen Göteborgsgeografi kompletteras utan omräkning!
            fel_ok, text_ok, data_ok = anropa_verktyg(
                klient,
                sess,
                "utv_geografi_komplettera",
                {"ref": "goteborg-test@v1", "hamta_skyddad_natur": True, "villkor_kontrollerade": True},
            )
            assert not fel_ok, text_ok
            assert data_ok["ref"] == "goteborg-test@v2"
            assert data_ok["bas_version"] == "v1"
            assert "skyddad_natur" in data_ok["andrade_lager"]
            assert data_ok["oppen_for_mcp"] is True
    finally:
        app.stang()


def test_komplettera_goteborg_centrum_s3_med_trafikverket_och_artfynd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S3-stadsgeografi med Göteborgs 5x5 km + 1,5 km buffert kompletteras med Trafikverket (kvadträd) och
    Artdatabanken (flersidig/delad) utan omräkning av K1/sänkgraf/horisont/rutindex och utan OSL-/nyckelläckage."""
    import xml.etree.ElementTree as ET
    from collections.abc import Mapping

    from shapely.geometry import Point as ShpPoint
    from shapely.geometry import Polygon
    from shapely.geometry import box as shp_box

    from gemensamt.koordinater import EPSG_INTERN, EPSG_LANTMATERIET, transformera

    geo_rot = tmp_path / "geo"
    geo_id = "goteborg-centrum"
    karna = [-212461.09, 6411565.29, -207461.09, 6416565.29]
    extent = [-213961.09, 6410065.29, -205961.09, 6418065.29]

    # Bygg S3-basgeografi med Göteborgs verkliga 5x5 km kärna + 1.5 km buffert
    rid = "mm_-212461_6411565"
    ri_obj = {
        "kontrakt": "floden-rutindex/v1",
        "kommun": "goteborg",
        "epsg": 3011,
        "rutstorlek_m": 500.0,
        "s3_prefix": "geografi/goteborg/",
        "rutor": {
            rid: {
                "bbox_3011": extent,
                "k1_sha256": "a" * 64,
                "sankgraf_k2_sha256": "b" * 64,
                "horisont_sha256": "c" * 64,
                "har_nan_i_karna": False,
                "nan_andel_karna": 0.0,
            }
        },
    }
    vmapp = versionsmapp(geo_rot, geo_id, "v2")
    vmapp.mkdir(parents=True, exist_ok=True)
    ri_fil = vmapp / "rutindex.json"
    ri_bytes = (json.dumps(ri_obj, indent=2, sort_keys=True) + "\n").encode("utf-8")
    ri_fil.write_bytes(ri_bytes)
    ri_sha = sha256_fil(ri_fil)

    m_v2: dict[str, Any] = {
        "kontrakt": KONTRAKT_GEOGRAFI,
        "id": geo_id,
        "version": "v2",
        "status": STATUS_PUBLICERAD,
        "namn": "Göteborg centrum",
        "kommun": "goteborg",
        "koordinater": {"publicering_epsg": 3011, "intern_epsg": 3011},
        "karna_3011": karna,
        "gransen_3011": extent,
        "buffert": {"vald_m": 1500.0, "tillrinning_nar_kanten": False},
        "parametrar": {"upplosning_m": 1.0, "byggnadskalla": "filpaket", "villkor_kontrollerade": True},
        "kvalitetsgrind": {"godkand": True, "k1_sha256": ri_sha, "fel": []},
        "flaggor": {"kvalitetsgrind_godkand": True},
        "kallor": {
            "hojd": {"kalla": "filpaket", "licens": "CC0-1.0"},
            "byggnader": {"kalla": "filpaket", "licens": "CC0-1.0", "stangd": False},
        },
        "lager": {
            "k1_rutnat": {
                "lagring": "s3",
                "kommun": "goteborg",
                "rutindex_fil": "rutindex.json",
                "rutindex_sha256": ri_sha,
                "sha256": ri_sha,
                "antal_rutor": 1,
                "rutor": [rid],
            },
            "sankgraf_k2": {"lagring": "s3", "sha256": "b" * 64, "k1_sha256": ri_sha, "rutor": [rid]},
            "horisont": {"lagring": "s3", "sha256": "c" * 64, "k1_sha256": ri_sha, "rutor": [rid]},
        },
        "oppen_for_mcp": True,
        "varningar": [],
    }
    skriv_oppenhet_toml(vmapp, oppen=True, licens="CC0-1.0", kalla="Test", anledning="Test")
    _, _ = skriv_manifest(geo_rot, m_v2)

    # Förbjud all omräkning av K1/sänkgraf/horisont
    import dagsljus.horisont as hor_mod
    import geografi.kvalitetsgrind as grind_mod
    import geografi.mappa as mappa_mod
    import vatten.blaytor as blaytor_mod

    def _forbjudet(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("K1/sänkgraf/horisont får aldrig räknas om!")

    monkeypatch.setattr(mappa_mod, "forberakna_geografi_lager", _forbjudet)
    monkeypatch.setattr(mappa_mod, "forberakna_sankgraf_k2_lager", _forbjudet)
    monkeypatch.setattr(mappa_mod, "forberakna_horisont_lager", _forbjudet)
    monkeypatch.setattr(grind_mod, "kor_kvalitetsgrind", _forbjudet)
    monkeypatch.setattr(blaytor_mod, "bygg_graf", _forbjudet)
    monkeypatch.setattr(hor_mod, "horisont_riktning_ruta", _forbjudet)

    # Mocka Trafikverket med liten gräns för att tvinga fram delrutor + gränsöverskridande länk
    def _wkt(pts: list[tuple[float, float]]) -> str:
        p3006 = [transformera(e, n, EPSG_INTERN, EPSG_LANTMATERIET) for e, n in pts]
        return "LINESTRING (" + ", ".join(f"{e:.3f} {n:.3f}" for e, n in p3006) + ")"

    tv_data = [
        ("gbg_1", [(-213000.0, 6411000.0), (-212000.0, 6411000.0)], 11000),
        ("gbg_2", [(-208000.0, 6411000.0), (-207000.0, 6411000.0)], 9500),
        ("gbg_3", [(-210400.0, 6413000.0), (-209500.0, 6413000.0)], 14000),  # korsar mittlinjen
    ]
    tv_3006 = [
        (LineString([transformera(e, n, EPSG_INTERN, EPSG_LANTMATERIET) for e, n in pts]), lid, pts, adt)
        for lid, pts, adt in tv_data
    ]

    def fake_tv(_url: str, body: bytes, _headers: Mapping[str, str]) -> bytes:
        rot = ET.fromstring(body.decode("utf-8"))
        within = rot.find("QUERY/FILTER/WITHIN")
        assert within is not None
        p0_s, p1_s = within.attrib["value"].split(",")
        e0_q, n0_q = (float(v) for v in p0_s.strip().split())
        e1_q, n1_q = (float(v) for v in p1_s.strip().split())
        qb = shp_box(e0_q, n0_q, e1_q, n1_q)
        poster = [
            {
                "LinkId": lid,
                "StreetName": f"Gata {lid}",
                "AverageDailyTraffic": adt,
                "Geometry": {"SWEREF99TM": _wkt(pts)},
            }
            for g, lid, pts, adt in tv_3006
            if g.intersects(qb)
        ]
        return json.dumps({"RESPONSE": {"RESULT": [{"RoadData": poster}]}}).encode("utf-8")

    # Mocka Artdatabanken med 1 publik och 1 skyddad post
    art_poster = [
        (
            (-210000.0, 6414000.0),
            {
                "occurrence": {"occurrenceId": "gbg-pub-1"},
                "taxon": {"id": 1001, "vernacularName": "Ekoxe", "scientificName": "Lucanus cervus", "redListCategory": "NT"},
                "event": {"startDate": "2024-06-15"},
                "location": {"e_m": -210000.0, "n_m": 6414000.0, "coordinateUncertaintyInMeters": 20, "accessLevel": "public"},
            },
        ),
        (
            (-209800.0, 6413900.0),
            {
                "occurrence": {"occurrenceId": "gbg-osl-1"},
                "taxon": {"id": 1002, "vernacularName": "Kungsörn", "scientificName": "Aquila chrysaetos", "redListCategory": "NT"},
                "event": {"startDate": "2024-06-16"},
                "location": {"e_m": -209800.0, "n_m": 6413900.0, "coordinateUncertaintyInMeters": 100},
                "isProtected": True,
            },
        ),
    ]

    def fake_sos(url: str, _headers: Mapping[str, str], kropp: bytes) -> bytes:
        import urllib.parse

        skip = int(urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["skip"][0])
        ring = json.loads(kropp.decode("utf-8"))["geographics"]["geometries"][0]["coordinates"][0]
        poly = Polygon([transformera(lon, lat, 4326, EPSG_INTERN) for lon, lat in ring]).buffer(5.0)
        traffar = [p for (e, n), p in art_poster if poly.contains(ShpPoint(e, n))]
        return json.dumps({"totalCount": len(traffar), "records": traffar[skip : skip + 1]}).encode("utf-8")

    tv_nyckel = "tv-hemlig-gbg-111"
    art_nyckel = "art-hemlig-gbg-222"

    res = komplettera_geografi(
        geo_rot,
        "goteborg-centrum@v2",
        hamta_trafikverket=True,
        trafikverket_nyckel=tv_nyckel,
        trafikverket_hamtare=fake_tv,
        hamta_artfynd=True,
        artdatabanken_nyckel=art_nyckel,
        artdatabanken_hamtare=fake_sos,
        kommun=_kommun_goteborg(),
        skriv=lambda _r: None,
    )
    assert res.ref == "goteborg-centrum@v3"
    assert res.andrade_lager == ("artfynd_publika", "trafik")
    assert res.oppen_for_mcp is True

    m_v3, _ = las_manifest(geo_rot, res.ref, verifiera=False)
    assert m_v3["lager"]["k1_rutnat"] == m_v2["lager"]["k1_rutnat"]
    assert m_v3["lager"]["sankgraf_k2"] == m_v2["lager"]["sankgraf_k2"]
    assert m_v3["lager"]["horisont"] == m_v2["lager"]["horisont"]
    assert (versionsmapp(geo_rot, geo_id, "v3") / "rutindex.json").read_bytes() == ri_bytes
    assert m_v3["lager"]["trafik"]["antal_lankar"] == 3
    assert m_v3["lager"]["artfynd_publika"]["antal_publika_fynd"] == 1
    assert m_v3["lager"]["artfynd_publika"]["antal_skyddsklassade_filtrerade"] == 1

    # Verifiera att inga skyddsklassade koordinater/namn eller API-nycklar finns på disk
    art_dir = geo_rot / "_lager" / m_v3["lager"]["artfynd_publika"]["sha256"]
    disk_art = (art_dir / "artlista.json").read_text(encoding="utf-8") + (art_dir / "publika_fynd.geojson").read_text(encoding="utf-8")
    assert "Kungsörn" not in disk_art
    assert "-209800" not in disk_art
    assert tv_nyckel not in json.dumps(m_v3)
    assert art_nyckel not in json.dumps(m_v3)

    # Felvägar läcker aldrig API-nycklar i varningar/GeografiFel (inkl. strippad nyckel)
    def krasch_tv(*_a: Any, **_kw: Any) -> bytes:
        raise RuntimeError(f"boom {tv_nyckel}")

    def krasch_art(*_a: Any, **_kw: Any) -> bytes:
        raise RuntimeError(f"boom {art_nyckel}")

    with pytest.raises(GeografiFel) as exc_info:
        komplettera_geografi(
            geo_rot,
            "goteborg-centrum@v2",
            hamta_trafikverket=True,
            trafikverket_nyckel=f" {tv_nyckel} ",
            trafikverket_hamtare=krasch_tv,
            hamta_artfynd=True,
            artdatabanken_nyckel=f" {art_nyckel} ",
            artdatabanken_hamtare=krasch_art,
            kommun=_kommun_goteborg(),
            skriv=lambda _r: None,
        )
    assert tv_nyckel not in str(exc_info.value)
    assert art_nyckel not in str(exc_info.value)
