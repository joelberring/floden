# ruff: noqa: E501
"""Tester för Etapp 3A: kvalitetsgrind (A6), utkast/publicering/arkivering (A7) och
förberäknad K2-sänkgraf & komprimerade horisontprofiler (A20 + S3-synk).
"""

from __future__ import annotations

import json
import shutil
import tomllib
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from tests.geografi.test_etapp1_mappa_nmd_och_geometri import _bygg_kompletta_paket
from tests.geografi.test_s3_k1_sync import _RaknandeLagring, _skriv_k1_v2_ruta_med_recept
from tests.kommuner.test_filpaket_mappa import HOJD_URL, FalskFilhamtare, inga_nycklar
from tests.kommuner.test_skapa import REPO, bygg_varld, mappa
from tests.lantmateriet.conftest import lm  # noqa: F401
from tests.lantmateriet.falsk_server import FalskLm

import dagsljus.floden_losare as floden_losare_mod
import vatten.losare as vatten_losare_mod
from dagsljus.exempelkvarter import bygg_ruta, rektangel
from dagsljus.floden_losare import rensa_forberaknad_horisont, rensa_horisont_cache
from dagsljus.horisont import (
    HORISONT_PROFIL_FIL,
    HorisontFel,
    kvantisera_horisont_uint16,
    las_horisont_profil,
    skriv_horisont_profil,
)
from floden_mcp.oppenhet import Oppenhet
from gemensamt.hash import sha256_fil
from gemensamt.objektlagring import LokalLagring
from geografi.kvalitetsgrind import (
    KvalitetsgrindFel,
    kor_kvalitetsgrind,
)
from geografi.mappa import (
    forberakna_horisont_lager,
    forberakna_sankgraf_k2_lager,
)
from geografi.modell import (
    KONTRAKT_GEOGRAFI,
    STATUS_ARKIVERAD,
    STATUS_PUBLICERAD,
    STATUS_UTKAST,
    GeografiFel,
    lager_mapp,
    lagra,
    las_manifest,
    lista_versioner,
    manifest_status,
    publicera_utkast,
    skriv_manifest,
    tolka_ref,
    utkast_mapp,
)
from geografi.s3_sync import (
    HORISONT_MANIFEST_FIL,
    SANKGRAF_K2_MANIFEST_FIL,
    K38SyncNekad,
    S3SyncFel,
    horisont_s3_nyckel,
    sankgraf_k2_s3_nyckel,
    synka_k1_till_s3,
)
from karna import Berakningsgraf, Cache, Planscenario
from karna.korplan import kor_utredning
from karna.resultatcache import ResultatCache
from karna.scenario import Andring, skriv_scenario
from karna.utredning import fraga_fran_dict
from kommuner.konfig import tolka_kommun
from kommuner.projekt import skapa_projekt
from markmodell.byggnadsregister import ByggnadsPost, skriv_byggnader_gpkg
from markmodell.rutnat import Ruta
from sankgraf.k2_las import FILER as K2_FILER
from testsvit.k1_io import las_geotiff, skriv_geotiff
from vatten import blaytor_nod, registrera_bas
from vatten.losare import rensa_forberaknad_sankgraf


def _skapa_ren_filpaket_varld(lm_srv: FalskLm, rot: Path) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Bygger en liten Göteborg-filpaketvärld med 100 % täckande höjdmodell (0 NaN i alla rutor)."""
    v = bygg_varld(lm_srv, rot)
    with (REPO / "data/kommuner/goteborg.toml").open("rb") as fh:
        d = tomllib.load(fh)
    d["omraden"]["haga"]["bbox"] = [147450.0, 6397550.0, 147550.0, 6397650.0]
    d["lantmateriet"].update(kontext_m=20.0, upplosning_m=2.0)
    d["dagsljus"].update(azimutriktningar=16, hojd_max_m=3, cellstorlek_m=2)
    d["geografier"]["goteborg-test"]["max_buffert_m"] = 200.0
    d["filpaket"]["hojdmodell"]["urlar"] = [HOJD_URL]
    v["kommun"] = tolka_kommun(d)

    paket = _bygg_kompletta_paket(rot)
    # 2,5 × 2,5 km höjdmodell som täcker alla 500 m-snäppta K1-rutor med 0 NaN och liten sänka.
    stor_t = rot / "p_ren.tif"
    yy, xx = np.mgrid[0:500, 0:500]
    z = (10.0 + 0.002 * ((yy - 250.0) ** 2 + (xx - 250.0) ** 2)).astype(np.float32)
    with rasterio.open(
        stor_t,
        "w",
        driver="GTiff",
        height=500,
        width=500,
        count=1,
        dtype="float32",
        crs="EPSG:3007",
        transform=from_origin(146500.0, 6399000.0, 5.0, 5.0),
        nodata=-9999.0,
    ) as ds:
        ds.write(z, 1)
    zh_stor = rot / "h_ren.zip"
    with zipfile.ZipFile(zh_stor, "w") as zf:
        zf.write(stor_t, "h/ren.tif")
    paket[HOJD_URL] = zh_stor.read_bytes()
    return v, paket


def _skapa_trasig_hojd_zip(rot: Path, namn: str = "h_hal.zip") -> bytes:
    """Höjdplatta med stora NaN-hål i dagsljusbufferten (simulering av Guldheden-felet)."""
    t = rot / f"{namn}.tif"
    z = np.full((500, 500), 12.0, dtype=np.float32)
    # Stort hål i bufferten (> 150 m brett så det inte småhålsfylls)
    z[:, :160] = -9999.0
    with rasterio.open(
        t,
        "w",
        driver="GTiff",
        height=500,
        width=500,
        count=1,
        dtype="float32",
        crs="EPSG:3007",
        transform=from_origin(146500.0, 6399000.0, 5.0, 5.0),
        nodata=-9999.0,
    ) as ds:
        ds.write(z, 1)
    zh = rot / namn
    with zipfile.ZipFile(zh, "w") as zf:
        zf.write(t, "h/hal.tif")
    return zh.read_bytes()


# ------------------------------------------------------------------ 1. A6 Kvalitetsgrind


def test_kvalitetsgrind_stoppar_nan_hal_i_dagsljusbuffert_med_rutenamn_och_bbox(tmp_path: Path) -> None:
    """Injicerat NaN-hål i en granne inom dagsljusbufferten stoppar publicering med exakt rutenamn,
    antal hålceller och EPSG:3011-bbox; en avlägsen ruta utanför bufferten berörs inte."""
    k1_rot = tmp_path / "k1"
    r_karna = Ruta(e_min_m=150000.0, n_min_m=6580000.0, storlek_m=100.0, overlapp_m=0.0, upplosning_m=5.0)
    r_buff = Ruta(e_min_m=150100.0, n_min_m=6580000.0, storlek_m=100.0, overlapp_m=0.0, upplosning_m=5.0)
    r_langt = Ruta(e_min_m=150800.0, n_min_m=6580000.0, storlek_m=100.0, overlapp_m=0.0, upplosning_m=5.0)

    _skriv_k1_v2_ruta_med_recept(k1_rot, r_karna)
    buff_mapp = _skriv_k1_v2_ruta_med_recept(k1_rot, r_buff)
    langt_mapp = _skriv_k1_v2_ruta_med_recept(k1_rot, r_langt)

    # Injicera exakt 6×7 = 42 NaN-celler i dagsljusbuffertens terrang.tif + mark.tif
    for filnamn in ("terrang.tif", "mark.tif"):
        arr, geo = las_geotiff(buff_mapp / filnamn)
        arr_f = np.asarray(arr, dtype=np.float32).copy()
        arr_f[2:8, 4:11] = np.nan
        skriv_geotiff(
            buff_mapp / filnamn,
            arr_f,
            x_min=geo.x_min,
            y_max=geo.y_max,
            pixelstorlek=geo.pixelstorlek_x,
        )

    # Injicera även NaN i den avlägsna rutan (700 m bort, utanför buffert=150 m)
    arr_l, geo_l = las_geotiff(langt_mapp / "terrang.tif")
    arr_lf = np.asarray(arr_l, dtype=np.float32).copy()
    arr_lf[0:4, 0:4] = np.nan
    skriv_geotiff(
        langt_mapp / "terrang.tif",
        arr_lf,
        x_min=geo_l.x_min,
        y_max=geo_l.y_max,
        pixelstorlek=geo_l.pixelstorlek_x,
    )

    karna = (150010.0, 6580010.0, 150090.0, 6580090.0)
    res = kor_kvalitetsgrind(
        k1_rot,
        karna_3011=karna,
        dagsljus_buffert_m=150.0,
        hojd_max_m=15.0,
        h_min_grader=5.0,
        dagsljus_cell_m=5.0,
        kor_roktest=True,
    )

    # Partiell lucka (42/400 = 10,5 % i buffert med > 0 giltiga celler) blockerar inte staden
    # utan rapporteras med exakt rutenamn, antal hålceller, EPSG:3011-bbox och osakra_rutor.
    assert res.godkand is True
    assert res.terrang.godkand is True
    assert res.osakra_rutor == (r_buff.namn,)
    assert res.terrang.karna_rutor == (r_karna.namn,)
    assert res.terrang.dagsljusbuffert_rutor == (r_buff.namn,)
    assert r_langt.namn not in res.terrang.kontrollerade_rutor
    assert res.terrang.totalt_hal_celler == 42
    assert len(res.terrang.fynd) == 1

    fynd = res.terrang.fynd[0]
    assert fynd.ruta == r_buff.namn
    assert fynd.zon == "dagsljusbuffert"
    assert fynd.antal_hal_celler == 42
    assert fynd.mark_nan_celler == 42
    assert fynd.terrang_nan_celler == 42
    # Exakt EPSG:3011-bbox för rader 2..8, kol 4..11 vid x_min=150100, y_max=6580100, dx=5 m
    assert fynd.hal_bbox_3011 == pytest.approx((150120.0, 6580060.0, 150155.0, 6580090.0))
    assert any(r_buff.namn in w and "42" in w for w in res.varningar)

    # Katastrofal lucka (100 % NaN / 0 giltiga celler i buffert) stoppar fortsatt publicering hårt!
    for filnamn in ("terrang.tif", "mark.tif"):
        arr, geo = las_geotiff(buff_mapp / filnamn)
        arr_f = np.full_like(np.asarray(arr, dtype=np.float32), np.nan)
        skriv_geotiff(
            buff_mapp / filnamn,
            arr_f,
            x_min=geo.x_min,
            y_max=geo.y_max,
            pixelstorlek=geo.pixelstorlek_x,
        )
    res_kat = kor_kvalitetsgrind(
        k1_rot,
        karna_3011=karna,
        dagsljus_buffert_m=150.0,
        hojd_max_m=15.0,
        h_min_grader=5.0,
        dagsljus_cell_m=5.0,
        kor_roktest=True,
    )
    assert res_kat.godkand is False
    assert res_kat.terrang.godkand is False
    assert r_buff.namn in res_kat.fel[0]
    assert res_kat.roktest.kord is False
    assert res_kat.roktest.orsak == "hoppad_pga_terrangfel"


def test_kvalitetsgrind_godkand_med_och_utan_roktest_laget_idag(tmp_path: Path) -> None:
    """Ren terräng passerar både terrängkontrollen och det deterministiska röktestet läget idag."""
    k1_rot = tmp_path / "k1_ren"
    r1 = Ruta(e_min_m=150000.0, n_min_m=6580000.0, storlek_m=100.0, overlapp_m=0.0, upplosning_m=5.0)
    r2 = Ruta(e_min_m=150100.0, n_min_m=6580000.0, storlek_m=100.0, overlapp_m=0.0, upplosning_m=5.0)
    _skriv_k1_v2_ruta_med_recept(k1_rot, r1)
    _skriv_k1_v2_ruta_med_recept(k1_rot, r2)

    karna = (150010.0, 6580010.0, 150090.0, 6580090.0)
    res = kor_kvalitetsgrind(
        k1_rot,
        karna_3011=karna,
        dagsljus_buffert_m=120.0,
        hojd_max_m=20.0,
        h_min_grader=10.0,
        dagsljus_cell_m=5.0,
        kor_roktest=True,
    )
    assert res.godkand is True
    assert res.terrang.godkand is True
    assert res.terrang.totalt_hal_celler == 0
    assert res.roktest.kord is True
    assert res.roktest.godkand is True
    steg_per_namn = {s.namn: s for s in res.roktest.steg}
    assert set(steg_per_namn) == {"vatten.skyfall", "dagsljus.svf", "dagsljus.sol"}
    assert all(s.godkand for s in steg_per_namn.values())
    assert steg_per_namn["vatten.skyfall"].matvarden["rimlighet_ok"] is True
    assert steg_per_namn["vatten.skyfall"].matvarden["volymbalans_ok"] is True
    assert 0.0 < steg_per_namn["dagsljus.svf"].matvarden["svf_medel"] < 1.0
    assert steg_per_namn["dagsljus.sol"].matvarden["soltimmar_max_h"] > 0.0

    # Inga absoluta sökvägar i grindrapporten (K46 reproducerbarhet)
    rapport_txt = json.dumps(res.till_dict(), sort_keys=True, ensure_ascii=False)
    assert str(tmp_path) not in rapport_txt

    # kor_roktest=False hoppar över röktestet men behåller terrängkontrollen
    res_utan = kor_kvalitetsgrind(
        k1_rot,
        karna_3011=karna,
        dagsljus_buffert_m=120.0,
        kor_roktest=False,
    )
    assert res_utan.godkand is True
    assert res_utan.roktest.kord is False
    assert res_utan.roktest.orsak == "avstangd"


# ------------------------------------------------------------------ 2. A7 Utkast, publicering & arkivering


def test_aldre_manifest_utan_status_tolkas_som_publicerad_och_tolka_ref(tmp_path: Path) -> None:
    """Äldre K46-manifest utan `status` tolkas som `publicerad`; `tolka_ref` stöder `@utkast`."""
    assert tolka_ref("goteborg-test@v1") == ("goteborg-test", "v1")
    assert tolka_ref("goteborg-test@utkast") == ("goteborg-test", "utkast")
    with pytest.raises(GeografiFel):
        tolka_ref("goteborg-test@utkast", tillat_utkast=False)

    geo = tmp_path / "geo"
    src = tmp_path / "k1_src"
    src.mkdir()
    (src / "a.bin").write_bytes(b"data")
    lag = lagra(geo, src)
    skriv_manifest(
        geo,
        {
            "kontrakt": KONTRAKT_GEOGRAFI,
            "id": "aldre-geo",
            "version": "v1",
            "lager": {"k1_rutnat": {"sha256": lag.sha256}},
        },
    )
    d, _ = las_manifest(geo, "aldre-geo@v1")
    assert d["status"] == STATUS_PUBLICERAD
    assert manifest_status({"kontrakt": KONTRAKT_GEOGRAFI, "version": "v1"}) == STATUS_PUBLICERAD


def test_utkast_ommappning_publicering_och_arkivering_bevarar_projekt(
    lm: FalskLm, tmp_path: Path  # noqa: F811
) -> None:
    """Full livscykel: trasigt utkast stoppas -> om-mappas i utkast utan att bränna vN ->
    publiceras som v1 -> projekt låses mot v1 -> nytt utkast -> publiceras som v2 ->
    v1 arkiveras med OFÖRÄNDRAD manifest-SHA256 så befintligt projekt fungerar oförändrat."""
    v, rena_paket = _skapa_ren_filpaket_varld(lm, tmp_path)
    geo_rot = v["rot"] / "geo"
    trasiga_paket = dict(rena_paket)
    trasiga_paket[HOJD_URL] = _skapa_trasig_hojd_zip(tmp_path)

    # 1. Mappa trasig terräng som utkast -> ingen v1 bränns, grinden underkänd!
    res_u1 = mappa(
        v,
        utkast=True,
        villkor_kontrollerade=True,
        nycklar_fran=inga_nycklar,
        filhamtare=FalskFilhamtare(trasiga_paket),
    )
    assert res_u1.ref == "goteborg-test@utkast"
    assert res_u1.status == STATUS_UTKAST
    assert res_u1.oppen_for_mcp is False
    assert res_u1.kvalitetsgrind is not None and res_u1.kvalitetsgrind["godkand"] is False
    assert (utkast_mapp(geo_rot, "goteborg-test") / "manifest.json").is_file()
    assert lista_versioner(geo_rot, "goteborg-test") == []

    # 2. Försök publicera trasigt utkast -> KvalitetsgrindFel, fortfarande inga vN brända!
    with pytest.raises(KvalitetsgrindFel) as exc_info:
        publicera_utkast(geo_rot, "goteborg-test", skriv=lambda _: None)
    assert exc_info.value.resultat.terrang.fynd
    assert lista_versioner(geo_rot, "goteborg-test") == []

    # 3. Mappa om utkast med hel höjdmodell (rensa _filcache så nya paketet läses) -> skriver över utkast fritt!
    shutil.rmtree(geo_rot / "_filcache", ignore_errors=True)
    res_u2 = mappa(
        v,
        utkast=True,
        villkor_kontrollerade=True,
        nycklar_fran=inga_nycklar,
        filhamtare=FalskFilhamtare(rena_paket),
    )
    assert res_u2.ref == "goteborg-test@utkast"
    assert res_u2.status == STATUS_UTKAST
    assert res_u2.oppen_for_mcp is False  # utkast öppnas aldrig för MCP förrän det publiceras
    assert res_u2.kvalitetsgrind is not None and res_u2.kvalitetsgrind["godkand"] is True
    assert lista_versioner(geo_rot, "goteborg-test") == []

    # 4. Publicera utkast -> blir oföränderlig v1 (publicerad, öppen, med förberäknad sänkgraf + horisont)!
    pub1 = publicera_utkast(geo_rot, "goteborg-test", skriv=lambda _: None)
    assert pub1.ref == "goteborg-test@v1"
    assert pub1.version == "v1"
    assert pub1.status == STATUS_PUBLICERAD
    assert pub1.arkiverade_versioner == ()
    assert pub1.oppen_for_mcp is True
    assert lista_versioner(geo_rot, "goteborg-test") == ["v1"]

    d1_fore, sha1_fore = las_manifest(geo_rot, "goteborg-test@v1")
    assert d1_fore["status"] == STATUS_PUBLICERAD
    assert "sankgraf_k2" in d1_fore["lager"]
    assert "horisont" in d1_fore["lager"]
    assert d1_fore["forberakningar"]["sankgraf"]["forberaknad"] is True
    assert d1_fore["forberakningar"]["horisont"]["forberaknad"] is True

    # 5. Skapa ett verkligt projekt låst mot goteborg-test@v1
    k = d1_fore["karna_3011"]
    avgr = (k[0] + 10.0, k[1] + 10.0, k[2] - 10.0, k[3] - 10.0)
    proj = skapa_projekt(
        v["kommun"],
        ref="goteborg-test@v1",
        avgransning=avgr,
        namn="Haga Låst Projekt",
        konto_id=None,
        geo_rot=geo_rot,
        projektrot=v["rot"] / "projekt",
        konfig={},
        konfig_fil=v["rot"] / "config.toml",
        skriv=lambda _: None,
    )
    p_json = json.loads((proj.mapp / "projekt.json").read_text(encoding="utf-8"))
    assert p_json["geografi"] == "goteborg-test@v1"
    assert p_json["geografi_manifest_sha256"] == sha1_fore

    # 6. Mappa om utkast igen och publicera -> blir v2 och arkiverar v1!
    # Delat K1-lager från publicerad v1 får INTE nedgraderas till oppen=False av utkastet.
    mappa(
        v,
        utkast=True,
        villkor_kontrollerade=True,
        nycklar_fran=inga_nycklar,
        filhamtare=FalskFilhamtare(rena_paket),
    )
    k1_dir_v1 = lager_mapp(geo_rot, d1_fore["lager"]["k1_rutnat"]["sha256"])
    assert tomllib.loads((k1_dir_v1 / "oppenhet.toml").read_text(encoding="utf-8"))["oppen"] is True
    assert (
        tomllib.loads((utkast_mapp(geo_rot, "goteborg-test") / "oppenhet.toml").read_text(encoding="utf-8"))[
            "oppen"
        ]
        is False
    )
    pub2 = publicera_utkast(geo_rot, "goteborg-test", skriv=lambda _: None)
    assert pub2.ref == "goteborg-test@v2"
    assert pub2.status == STATUS_PUBLICERAD
    assert pub2.arkiverade_versioner == ("v1",)
    assert lista_versioner(geo_rot, "goteborg-test") == ["v1", "v2"]

    # 7. v1 är nu arkiverad MEN har exakt oförändrad manifest-SHA256 så befintligt projekt fungerar oförändrat!
    d1_efter, sha1_efter = las_manifest(geo_rot, "goteborg-test@v1")
    assert d1_efter["status"] == STATUS_ARKIVERAD
    assert d1_efter["ersatt_av"] == "v2"
    assert sha1_efter == sha1_fore
    assert p_json["geografi_manifest_sha256"] == sha1_efter

    # Befintligt projekt mot arkiverad v1 går fortsatt att skapa/återöppna idempotent utan 409/fel
    proj_igen = skapa_projekt(
        v["kommun"],
        ref="goteborg-test@v1",
        avgransning=avgr,
        namn="Haga Låst Projekt",
        konto_id=None,
        geo_rot=geo_rot,
        projektrot=v["rot"] / "projekt",
        konfig={},
        konfig_fil=v["rot"] / "config.toml",
        skriv=lambda _: None,
    )
    assert not proj_igen.nytt

    # Försök skriva över befintlig oföränderlig v1 nekas
    with pytest.raises(GeografiFel, match="oföränderlig"):
        publicera_utkast(geo_rot, "goteborg-test", version="v1", skriv=lambda _: None)


def test_mappa_default_publicera_stoppar_trasig_och_publicerar_ren(
    lm: FalskLm, tmp_path: Path  # noqa: F811
) -> None:
    """`mappa_geografi` med default `publicera=True`: trasig terräng sparas som `status='utkast'`,
    ren terräng publiceras med förberäknad sänkgraf + horisont."""
    v, rena_paket = _skapa_ren_filpaket_varld(lm, tmp_path / "ren")
    res_ren = mappa(v, nycklar_fran=inga_nycklar, filhamtare=FalskFilhamtare(rena_paket))
    assert res_ren.status == STATUS_PUBLICERAD
    d_ren, _ = las_manifest(v["rot"] / "geo", res_ren.ref)
    assert d_ren["status"] == STATUS_PUBLICERAD
    assert d_ren["kvalitetsgrind"]["godkand"] is True
    assert "sankgraf_k2" in d_ren["lager"]
    assert "horisont" in d_ren["lager"]
    assert isinstance(d_ren["forberakningar"]["sankgraf"], dict)
    assert d_ren["forberakningar"]["sankgraf"]["forberaknad"] is True
    assert d_ren["forberakningar"]["horisont"]["forberaknad"] is True

    # Trasig terräng med default publicera=True -> status='utkast' + tydlig grindrapport i manifestet
    v_trasig, paket_t = _skapa_ren_filpaket_varld(lm, tmp_path / "trasig")
    paket_t[HOJD_URL] = _skapa_trasig_hojd_zip(tmp_path / "trasig")
    res_t = mappa(
        v_trasig,
        villkor_kontrollerade=True,
        nycklar_fran=inga_nycklar,
        filhamtare=FalskFilhamtare(paket_t),
    )
    assert res_t.status == STATUS_UTKAST
    assert res_t.oppen_for_mcp is False
    d_t, _ = las_manifest(v_trasig["rot"] / "geo", res_t.ref)
    assert d_t["status"] == STATUS_UTKAST
    assert d_t["kvalitetsgrind"]["godkand"] is False
    assert d_t["flaggor"]["kvalitetsgrind_godkand"] is False
    assert "sankgraf_k2" not in d_t["lager"]
    assert any("Kvalitetsgrinden stoppade publicering" in w for w in d_t["varningar"])


# ------------------------------------------------------------------ 3. A20 Förberäknad K2-sänkgraf & horisont


def test_forberaknad_sankgraf_k2_bitidentisk_och_noll_omrakning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Förberäknad `lager.sankgraf_k2` återanvänds direkt (0 anrop till `bygg_graf`) med
    bitidentiskt resultat mot kall körning; ändrad K1-fil tvingar omräkning."""
    rensa_forberaknad_sankgraf()
    geo_rot = tmp_path / "geo"
    staging = tmp_path / "k1_src"
    ruta = Ruta(e_min_m=150000.0, n_min_m=6580000.0, storlek_m=100.0, overlapp_m=0.0, upplosning_m=5.0)
    _skriv_k1_v2_ruta_med_recept(staging, ruta)

    # Skapa en fristående kopia för kall referenskörning (utanför geo_rot)
    kall_ruta = tmp_path / "kall" / ruta.namn
    shutil.copytree(staging / ruta.namn, kall_ruta)

    lager_k1 = lagra(geo_rot, staging)
    sg_lager, sg_info = forberakna_sankgraf_k2_lager(
        geo_rot,
        tmp_path / "bygge_sg",
        k1_mapp=lager_k1.mapp,
        k1_sha256=lager_k1.sha256,
        skriv=lambda _: None,
    )
    assert sg_info["sankgraf"]["forberaknad"] is True
    assert sg_lager["sankgraf_k2"]["k1_sha256"] == lager_k1.sha256

    skriv_manifest(
        geo_rot,
        {
            "kontrakt": KONTRAKT_GEOGRAFI,
            "id": "sg-test",
            "version": "v1",
            "status": STATUS_PUBLICERAD,
            "kommun": "goteborg",
            "lager": {
                "k1_rutnat": {"sha256": lager_k1.sha256, "rutor": [ruta.namn]},
                **sg_lager,
            },
        },
    )

    # 1. Kall körning (referens)
    kall_recept = sha256_fil(kall_ruta / "recept.json") + "_kall"
    registrera_bas(kall_recept, kall_ruta)
    graf_kall = Berakningsgraf(Cache(tmp_path / "cache_kall"))
    nod_kall = blaytor_nod(Planscenario("fore_kall", (kall_recept,)), 80.0)
    res_kall = graf_kall.kor(nod_kall)
    sg_nod_kall = nod_kall.indata["sankgraf"]
    assert not isinstance(sg_nod_kall, Path)
    sg_res_kall = graf_kall.kor(sg_nod_kall)
    assert sg_res_kall.matvarden["forberaknad_ateranvand"] is False

    # 2. Körning mot geografin med spion som förbjuder bygg_graf -> 0 omräkning!
    def _forbjuden_bygg_graf(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("bygg_graf får INTE anropas när lager.sankgraf_k2 matchar K1 SHA-256!")

    monkeypatch.setattr(vatten_losare_mod, "bygg_graf", _forbjuden_bygg_graf)

    geo_ruta_mapp = lager_k1.mapp / ruta.namn
    geo_recept = sha256_fil(geo_ruta_mapp / "recept.json") + "_geo"
    registrera_bas(geo_recept, geo_ruta_mapp)
    graf_forb = Berakningsgraf(Cache(tmp_path / "cache_forb"))
    nod_forb = blaytor_nod(Planscenario("fore_geo", (geo_recept,)), 80.0)
    res_forb = graf_forb.kor(nod_forb)

    # Verifiera att sänkgrafnoden återanvände förberäknad K2 och gav bitidentiskt djup + K2-filer
    sg_nod_forb = nod_forb.indata["sankgraf"]
    assert not isinstance(sg_nod_forb, Path)
    sg_res_forb = graf_forb.kor(sg_nod_forb)
    assert sg_res_forb.matvarden["forberaknad_ateranvand"] is True

    djup_kall, _ = las_geotiff(res_kall.katalog / "max_djup.tif")
    djup_forb, _ = las_geotiff(res_forb.katalog / "max_djup.tif")
    np.testing.assert_array_equal(djup_forb, djup_kall)
    assert res_forb.matvarden["lagrat_m3"] == pytest.approx(res_kall.matvarden["lagrat_m3"], abs=1e-12)

    sg_k2_kall = sg_res_kall.katalog / "k2"
    sg_k2_forb = sg_res_forb.katalog / "k2"
    for filnamn in K2_FILER:
        assert (sg_k2_forb / filnamn).is_file()
        assert (sg_k2_forb / filnamn).read_bytes() == (sg_k2_kall / filnamn).read_bytes(), filnamn

    # 3. Ändrad mark.tif (t.ex. K9-ändring) -> SHA-256 matchar inte -> omräkning triggas!
    monkeypatch.undo()
    andrad_mapp = tmp_path / "andrad" / ruta.namn
    shutil.copytree(geo_ruta_mapp, andrad_mapp)
    zm, gm = las_geotiff(andrad_mapp / "mark.tif")
    zm_ny = np.asarray(zm, dtype=np.float32).copy()
    zm_ny[10, 10] -= 0.5
    skriv_geotiff(andrad_mapp / "mark.tif", zm_ny, x_min=gm.x_min, y_max=gm.y_max, pixelstorlek=gm.pixelstorlek_x)
    andrad_recept = "andrad_recept_sha"
    registrera_bas(andrad_recept, andrad_mapp)
    graf_andrad = Berakningsgraf(Cache(tmp_path / "cache_andrad"))
    nod_andrad = blaytor_nod(Planscenario("andrad", (andrad_recept,)), 80.0)
    graf_andrad.kor(nod_andrad)
    sg_nod_andrad = nod_andrad.indata["sankgraf"]
    assert not isinstance(sg_nod_andrad, Path)
    sg_andrad = graf_andrad.kor(sg_nod_andrad)
    assert sg_andrad.matvarden["forberaknad_ateranvand"] is False


def test_horisont_profil_komprimerad_uint16_och_deterministisk_sha256(tmp_path: Path) -> None:
    """`skriv_horisont_profil` skriver komprimerad `.npz` med `uint16` (0,01 grader) och deterministisk SHA-256."""
    rng = np.random.default_rng(42)
    h = rng.uniform(0.0, 1.2, size=(16, 20, 20)).astype(np.float32)
    f1 = skriv_horisont_profil(tmp_path / "h1.npz", h)
    f2 = skriv_horisont_profil(tmp_path / "h2.npz", h)
    assert sha256_fil(f1) == sha256_fil(f2)

    with np.load(f1, allow_pickle=False) as arkiv:
        assert "h_centideg" in arkiv and arkiv["h_centideg"].dtype == np.uint16
        assert "h_rad" in arkiv and arkiv["h_rad"].dtype == np.float32
        np.testing.assert_array_equal(arkiv["h_centideg"], kvantisera_horisont_uint16(h))

    h_last, h0_last = las_horisont_profil(f1)
    assert h0_last is None
    np.testing.assert_array_equal(h_last, h)

    # Rent uint16-läge (lagra_exakt_f32=False) går också att läsa tillbaka inom 0,01 grader
    f_u16 = skriv_horisont_profil(tmp_path / "hu16.npz", h, lagra_exakt_f32=False)
    h_u16, _ = las_horisont_profil(f_u16)
    np.testing.assert_allclose(np.degrees(h_u16), np.degrees(h), atol=0.01)

    # Intervallskydd (inga tysta uint16-överslag): negativa och > pi/2 vinklar avvisas,
    # medan litet flyttalsbrus kring 0 och pi/2 klipps rent till [0, 9000].
    brus = np.array([[[-5e-7, 0.0, float(np.pi / 2.0) + 5e-5]]], dtype=np.float32)
    np.testing.assert_array_equal(
        kvantisera_horisont_uint16(brus),
        np.array([[[0, 0, 9000]]], dtype=np.uint16),
    )
    with pytest.raises(HorisontFel, match="intervall"):
        kvantisera_horisont_uint16(np.array([[[-1e-3]]], dtype=np.float32))
    with pytest.raises(HorisontFel, match="intervall"):
        kvantisera_horisont_uint16(np.array([[[float(np.pi / 2.0) + 1e-2]]], dtype=np.float32))


def test_forberaknad_horisont_bitidentisk_och_noll_omrakning_for_horisont_svf_och_sol(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Förberäknad `lager.horisont` återanvänds av `dagsljus.horisont`, `dagsljus.svf_mark` och
    `dagsljus.soltimmar_mark` med 0 anrop till `horisont_riktning_ruta` och 100 % bitidentiskt resultat."""
    rensa_horisont_cache()
    rensa_forberaknad_horisont()

    geo_rot = tmp_path / "geo"
    staging = tmp_path / "k1_hor_src"
    hus_a = [rektangel(150020.0, 150032.0, 6576020.0, 6576035.0, 14.0, "hus_a")]
    hus_b = [rektangel(150070.0, 150082.0, 6576025.0, 6576045.0, 18.0, "hus_b")]
    ra = bygg_ruta(staging, 150000.0, 6576000.0, 60.0, hus_a)
    rb = bygg_ruta(staging, 150060.0, 6576000.0, 60.0, hus_b)
    # Lägg till en byggnad med standardhöjd i granne rb så att även h0_rad testas bitidentiskt!
    bef_b = ByggnadsPost(
        byggnad_id="hus_std_b",
        polygon=((150095.0, 6576010.0), (150105.0, 6576010.0), (150105.0, 6576020.0), (150095.0, 6576020.0)),
        takhojd_rh2000=12.0,
        markhojd_rh2000=0.0,
        hojd_m=12.0,
        kalla="test",
        hojdkalla="standard",
        osakerhet_hojd_m=3.0,
    )
    from karna.geometri import las_byggnader

    skriv_byggnader_gpkg(rb / "byggnader.gpkg", (*las_byggnader(rb), bef_b), (150060.0, 6576000.0, 150120.0, 6576060.0))

    # Fristående kopia för kall referenskörning (utanför geo_rot)
    kall_bas = tmp_path / "kall_bas"
    shutil.copytree(staging, kall_bas)

    lager_k1 = lagra(geo_rot, staging)
    par_bas = {"azimutriktningar": 32, "hojd_max_m": 20.0, "h_min_grader": 10.0, "cellstorlek_m": 1.0}
    hor_lager, hor_info = forberakna_horisont_lager(
        geo_rot,
        tmp_path / "bygge_hor",
        k1_mapp=lager_k1.mapp,
        k1_sha256=lager_k1.sha256,
        karna_3011=(150010.0, 6576010.0, 150050.0, 6576050.0),
        azimutriktningar=32,
        hojd_max_m=20.0,
        h_min_grader=10.0,
        cellstorlek_m=1.0,
        skriv=lambda _: None,
    )
    assert hor_info["horisont"]["forberaknad"] is True
    assert hor_lager["horisont"]["rutor"] == [ra.name]

    skriv_manifest(
        geo_rot,
        {
            "kontrakt": KONTRAKT_GEOGRAFI,
            "id": "hor-test",
            "version": "v1",
            "status": STATUS_PUBLICERAD,
            "kommun": "goteborg",
            "lager": {
                "k1_rutnat": {"sha256": lager_k1.sha256, "rutor": sorted([ra.name, rb.name])},
                **hor_lager,
            },
        },
    )

    analyser = [
        {"id": "hor", "losare": "dagsljus.horisont", "fokus": [150010.0, 6576010.0, 150050.0, 6576050.0], "parametrar": par_bas},
        {"id": "svf", "losare": "dagsljus.svf_mark", "fokus": [150010.0, 6576010.0, 150050.0, 6576050.0], "parametrar": par_bas},
        {
            "id": "sol",
            "losare": "dagsljus.soltimmar_mark",
            "fokus": [150010.0, 6576010.0, 150050.0, 6576050.0],
            "parametrar": {**par_bas, "datum": ["2026-03-20"], "steg_min": 20.0},
        },
    ]

    # 1. Kall körning (referens)
    rensa_horisont_cache()
    fraga_kall = fraga_fran_dict(
        {"kontrakt": "K20/v1", "fraga_id": "hor-kall", "scenarier": {"bas": {"bas": str(kall_bas)}}, "analyser": analyser},
        tmp_path,
    )
    kor_utredning(fraga_kall, ResultatCache(tmp_path / "rc_kall"), tmp_path / "ut_kall")

    # 2. Körning mot geografin med spion som förbjuder horisont_riktning_ruta -> 0 omräkning!
    rensa_horisont_cache()

    def _forbjuden_horisont(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("horisont_riktning_ruta får INTE anropas vid förberäknat lager.horisont!")

    monkeypatch.setattr(floden_losare_mod, "horisont_riktning_ruta", _forbjuden_horisont)

    fraga_forb = fraga_fran_dict(
        {"kontrakt": "K20/v1", "fraga_id": "hor-forb", "scenarier": {"bas": {"bas": str(lager_k1.mapp)}}, "analyser": analyser},
        tmp_path,
    )
    res_forb = kor_utredning(fraga_forb, ResultatCache(tmp_path / "rc_forb"), tmp_path / "ut_forb")
    jobb_per_analys = {j["analys"]: j for j in res_forb.sammanstallning["jobb"]}
    assert jobb_per_analys["hor"]["matvarden"]["inkrementell"] is True
    assert jobb_per_analys["hor"]["matvarden"]["inkrementell_orsak"] == "forberaknad_geografi"

    # Bitidentisk kontroll för horisont, SVF, soltimmar, trunkering och standardhöjdsflagga!
    rid = ra.name
    np.testing.assert_array_equal(
        np.load(tmp_path / "ut_forb" / "hor" / "bas" / rid / "horisont.npy"),
        np.load(tmp_path / "ut_kall" / "hor" / "bas" / rid / "horisont.npy"),
    )
    for analys_id, filnamn in (
        ("svf", "svf.tif"),
        ("svf", "trunkering.tif"),
        ("svf", "standardhojd.tif"),
        ("sol", "soltimmar.tif"),
        ("sol", "standardhojd.tif"),
    ):
        a_forb, _ = las_geotiff(tmp_path / "ut_forb" / analys_id / "bas" / rid / filnamn)
        a_kall, _ = las_geotiff(tmp_path / "ut_kall" / analys_id / "bas" / rid / filnamn)
        np.testing.assert_array_equal(a_forb, a_kall)

    # 3. K9-ändring i rutan ska INTE återanvända gammal bas-horisont blint -> exakt uppdaterat resultat!
    monkeypatch.undo()
    rensa_horisont_cache()
    bas_sha = sha256_fil(lager_k1.mapp / rid / "recept.json")
    k9_fil = skriv_scenario(
        Planscenario(
            "nytt-hus",
            (bas_sha,),
            (
                Andring(
                    "byggnad_ny",
                    "nytt_k9",
                    {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [150035.0, 6576035.0],
                                [150045.0, 6576035.0],
                                [150045.0, 6576045.0],
                                [150035.0, 6576045.0],
                                [150035.0, 6576035.0],
                            ]
                        ],
                    },
                    {"hojd_m": 16.0},
                ),
            ),
        ),
        tmp_path / "k9.json",
    )
    fraga_k9 = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "hor-k9",
            "scenarier": {"efter": {"bas": str(lager_k1.mapp), "k9": [str(k9_fil)]}},
            "analyser": [analyser[1]],
        },
        tmp_path,
    )
    res_k9 = kor_utredning(fraga_k9, ResultatCache(tmp_path / "rc_k9"), tmp_path / "ut_k9")
    svf_k9, _ = las_geotiff(tmp_path / "ut_k9" / "svf" / "efter" / rid / "svf.tif")
    svf_bas, _ = las_geotiff(tmp_path / "ut_kall" / "svf" / "bas" / rid / "svf.tif")
    assert res_k9.sammanstallning["jobb"][0]["matvarden"]["inkrementell_orsak"] != "forberaknad_geografi"
    assert float(svf_k9.mean()) < float(svf_bas.mean())


# ------------------------------------------------------------------ 4. S3-synk av sankgraf_k2 & horisont + utkastspärr


def test_s3_sync_synkar_forberaknad_sankgraf_k2_och_horisont_samt_nekar_utkast(tmp_path: Path) -> None:
    """`synka_k1_till_s3` synkar även `sankgraf_k2` & `horisont` med SHA-256-hopp, och nekar utkast och K38-brott."""
    geo_rot = tmp_path / "geo"
    staging = tmp_path / "k1_s3"
    ra_src = tmp_path / "ra_s3"
    ra_src.mkdir()
    (ra_src / "hemlig_radata.txt").write_text("radata", encoding="utf-8")

    r1 = Ruta(e_min_m=150000.0, n_min_m=6580000.0, storlek_m=100.0, overlapp_m=0.0, upplosning_m=5.0)
    _skriv_k1_v2_ruta_med_recept(staging, r1)
    lager_k1 = lagra(geo_rot, staging)
    lager_ra = lagra(geo_rot, ra_src)
    sg_lager, _ = forberakna_sankgraf_k2_lager(
        geo_rot, tmp_path / "bygge_s3", k1_mapp=lager_k1.mapp, k1_sha256=lager_k1.sha256, skriv=lambda _: None
    )
    hor_lager, _ = forberakna_horisont_lager(
        geo_rot,
        tmp_path / "bygge_s3_h",
        k1_mapp=lager_k1.mapp,
        k1_sha256=lager_k1.sha256,
        azimutriktningar=16,
        hojd_max_m=20.0,
        h_min_grader=10.0,
        cellstorlek_m=5.0,
        skriv=lambda _: None,
    )

    sg_mapp = lager_mapp(geo_rot, sg_lager["sankgraf_k2"]["sha256"])
    hor_mapp = lager_mapp(geo_rot, hor_lager["horisont"]["sha256"])
    opp_text = 'kontrakt = "floden-oppenhet/v1"\noppen = true\nlicens = "CC0-1.0"\n'
    (lager_ra.mapp / "oppenhet.toml").write_text(
        'kontrakt = "floden-oppenhet/v1"\noppen = false\nlicens = "intern"\n', encoding="utf-8"
    )
    for m in (lager_k1.mapp, sg_mapp, hor_mapp, geo_rot / "goteborg-test" / "v1"):
        m.mkdir(parents=True, exist_ok=True)
        (m / "oppenhet.toml").write_text(opp_text, encoding="utf-8")

    manifest_bas: dict[str, Any] = {
        "kontrakt": KONTRAKT_GEOGRAFI,
        "id": "goteborg-test",
        "version": "v1",
        "status": STATUS_PUBLICERAD,
        "kommun": "goteborg",
        "parametrar": {"byggnadskalla": "filpaket"},
        "kallor": {"byggnader": {"kalla": "filpaket", "stangd": False}},
        "lager": {
            "k1_rutnat": {"sha256": lager_k1.sha256, "rutor": [r1.namn]},
            "radata": {"sha256": lager_ra.sha256},
            **sg_lager,
            **hor_lager,
        },
        "oppen_for_mcp": True,
        "varningar": [],
    }
    skriv_manifest(geo_rot, manifest_bas)

    lokal_s3 = LokalLagring(tmp_path / "s3_bucket")
    spion = _RaknandeLagring(lokal_s3)
    opp = Oppenhet(REPO)

    res = synka_k1_till_s3("goteborg-test@v1", geo_rot, objektlagring=spion, torrkor=False, oppenhet=opp, rot=REPO)
    assert res.sankgraf_k2_lager_sha256 == sg_lager["sankgraf_k2"]["sha256"]
    assert res.horisont_lager_sha256 == hor_lager["horisont"]["sha256"]
    assert res.sankgraf_k2_filer_uppladdade >= 6
    assert res.horisont_filer_uppladdade == 2
    assert lokal_s3.finns(sankgraf_k2_s3_nyckel("goteborg", r1.namn, "sankgraf.json"))
    assert lokal_s3.finns(sankgraf_k2_s3_nyckel("goteborg", r1.namn, SANKGRAF_K2_MANIFEST_FIL))
    assert lokal_s3.finns(horisont_s3_nyckel("goteborg", r1.namn, HORISONT_PROFIL_FIL))
    assert lokal_s3.finns(horisont_s3_nyckel("goteborg", r1.namn, HORISONT_MANIFEST_FIL))
    # Varken rådata eller run.json får laddas upp
    alla_nycklar = lokal_s3.lista_prefix("")
    assert all("radata" not in k and not k.endswith("/run.json") for k in alla_nycklar)

    # Andra synken ska hoppa över alla K1-, sankgraf_k2- och horisontfiler via SHA-256!
    spion.uppladdade_nycklar.clear()
    res2 = synka_k1_till_s3("goteborg-test@v1", geo_rot, objektlagring=spion, torrkor=False, oppenhet=opp, rot=REPO)
    assert res2.antal_filer_uppladdade == 0
    assert res2.sankgraf_k2_filer_hoppade == res.sankgraf_k2_filer_uppladdade
    assert res2.horisont_filer_hoppade == 2
    assert spion.uppladdade_nycklar == []

    # Utkast nekas alltid vid S3-synk (både @utkast och vN med status="utkast")
    with pytest.raises(S3SyncFel):
        synka_k1_till_s3("goteborg-test@utkast", geo_rot, objektlagring=spion, torrkor=False, oppenhet=opp, rot=REPO)
    manifest_utkast_v2 = {**manifest_bas, "version": "v2", "status": STATUS_UTKAST}
    (geo_rot / "goteborg-test" / "v2").mkdir(parents=True, exist_ok=True)
    (geo_rot / "goteborg-test" / "v2" / "oppenhet.toml").write_text(opp_text, encoding="utf-8")
    skriv_manifest(geo_rot, manifest_utkast_v2)
    with pytest.raises(S3SyncFel, match="Utkast"):
        synka_k1_till_s3("goteborg-test@v2", geo_rot, objektlagring=spion, torrkor=False, oppenhet=opp, rot=REPO)

    # K38: om oppenhet.toml på horisont-lagret är false -> K38SyncNekad!
    (hor_mapp / "oppenhet.toml").write_text(
        'kontrakt = "floden-oppenhet/v1"\noppen = false\nlicens = "intern"\n', encoding="utf-8"
    )
    with pytest.raises(K38SyncNekad):
        synka_k1_till_s3("goteborg-test@v1", geo_rot, objektlagring=spion, torrkor=False, oppenhet=opp, rot=REPO)
