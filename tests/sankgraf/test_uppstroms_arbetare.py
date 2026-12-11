"""Tester för >12M uppströmsförberäkning via arbetaren (Fas 3B-Worker)."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import LineString

from drift.arbetare import (
    HttpsJobbKontext,
    LeasatHttpsJobb,
    _standard_https_exekverare,
    packa_upp_tar_gz_sakert,
    skapa_deterministisk_tar_gz,
)
from drift.arbetare_cli import (
    ArbetareJobbFel,
    JobbKontext,
    JobbKorUtfall,
    _kor_batch_jobb,
)
from drift.jobbko import JobbKo, JobbPost
from gemensamt.objektlagring import LokalLagring
from markmodell.byggnadsregister import ByggnadsPost, skriv_byggnader_gpkg
from sankgraf.uppstroms import (
    STANDARD_MAX_GEOGRAFI_CELLER,
    Forberakning,
    UppstromsFel,
    forbered_geografi_eller_koa,
    installera_uppstroms_resultat,
    skarva,
)
from testsvit.k1_io import GeoTransformInfo
from webb.api_arbetare import sparr_orsak_indata_for_arbetare


def _skriv_syntetisk_k1(
    k1_rot: Path,
    *,
    n: int = 40,
    oppen: bool = True,
    med_recipient: bool = True,
    med_brytlinje: bool = True,
    med_byggnad: bool = True,
    ruta_namn: str = "r0_c0",
) -> Path:
    """Skapar en syntetisk K1-mapp med underruta i EPSG:3011."""
    k1_rot.mkdir(parents=True, exist_ok=True)
    mapp = k1_rot / ruta_namn
    mapp.mkdir(parents=True, exist_ok=True)
    x0, y1 = 150_000.0, 6_400_000.0 + float(n)
    transform = from_origin(x0, y1, 1.0, 1.0)

    ax = np.arange(n, dtype=np.float64)
    rr, cc = np.meshgrid(ax, ax, indexing="ij")
    # Sänka centrerad i (10, 10) + lutning mot recipient i östra kanten.
    sanka = np.maximum(0.0, 2.0 - 0.25 * np.hypot(rr - 10.0, cc - 10.0))
    z = (15.0 + 0.05 * (n - cc) - sanka).astype(np.float32)

    profil = {
        "driver": "GTiff",
        "height": n,
        "width": n,
        "count": 1,
        "dtype": "float32",
        "crs": "EPSG:3011",
        "transform": transform,
        "nodata": -9999.0,
    }
    with rasterio.open(mapp / "mark.tif", "w", **profil) as dst:
        dst.write(z, 1)

    ms = np.ones((n, n), dtype=np.uint8)
    ms_profil = {**profil, "dtype": "uint8", "nodata": 0}
    with rasterio.open(mapp / "markslag.tif", "w", **ms_profil) as dst:
        dst.write(ms, 1)

    if med_recipient:
        rec = np.zeros((n, n), dtype=np.uint8)
        rec[:, -2:] = 1
        with rasterio.open(
            mapp / "recipient.tif", "w", **{**profil, "dtype": "uint8", "nodata": 0}
        ) as dst:
            dst.write(rec, 1)

    if med_brytlinje:
        linje = LineString([(x0 + 28.0, y1 - 4.0), (x0 + 28.0, y1 - 24.0)])
        gdf = gpd.GeoDataFrame(
            {"hojd_m": [16.5], "typ": ["vall"]},
            geometry=[linje],
            crs="EPSG:3011",
        )
        gdf.to_file(mapp / "brytlinjer.gpkg", driver="GPKG")

    if med_byggnad:
        poly = (
            (x0 + 5.0, y1 - 9.0),
            (x0 + 9.0, y1 - 9.0),
            (x0 + 9.0, y1 - 5.0),
            (x0 + 5.0, y1 - 5.0),
        )
        post = ByggnadsPost(
            byggnad_id="b_test_1",
            polygon=poly,
            takhojd_rh2000=22.0,
            markhojd_rh2000=16.0,
            hojd_m=6.0,
            kalla="syntetisk_test",
        )
        skriv_byggnader_gpkg(mapp / "byggnader.gpkg", [post], (x0, y1 - n, x0 + n, y1))

    opp_toml = (
        f"oppen = {'true' if oppen else 'false'}\n"
        f'licens = "{"CC0-1.0" if oppen else "Okand"}"\n'
        'kalla = "syntetisk_test"\n'
        'godkand_datum = "2026-12-11"\n'
    )
    (k1_rot / "oppenhet.toml").write_text(opp_toml, encoding="utf-8")
    (mapp / "oppenhet.toml").write_text(opp_toml, encoding="utf-8")
    return mapp


def _skriv_k46_manifest(
    geomapp: Path,
    gid: str,
    gver: str,
    *,
    oppen: bool = True,
) -> Path:
    v_mapp = geomapp / gid / gver
    v_mapp.mkdir(parents=True, exist_ok=True)
    mfil = v_mapp / "manifest.json"
    mfil.write_text(
        json.dumps(
            {
                "format": "floden-geografi/v1",
                "geografi_id": gid,
                "version": gver,
                "oppen_for_mcp": oppen,
                "dataklass": "oppet" if oppen else "internt",
                "kallor": {"mark": {"licens": "CC0-1.0", "oppen": oppen}},
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return mfil


def _dummy_jobb_post(jobb_id: str, typ: str, nyttolast: dict[str, Any]) -> JobbPost:
    return JobbPost(
        jobb_id=jobb_id,
        org_id="org-test",
        konto_id="konto-test",
        projekt_id="proj-test",
        typ=typ,
        nyttolast=nyttolast,
        prioritet=1,
        status="kor",
        uppskattad_kostnad_sek=0.0,
        faktisk_kostnad_sek=None,
        skapad_utc=1000.0,
        ar_manad="2026-12",
        arbetare_id="arb-1",
        lease_utgar_utc=2000.0,
        forsok=1,
        max_forsok=1,
        startad_utc=1000.0,
        avslutad_utc=None,
        resultat_meta=None,
        feltext=None,
    )


def test_forbered_geografi_eller_koa_over_12m_laddar_upp_och_koar(tmp_path: Path) -> None:
    k1 = tmp_path / "k1"
    _skriv_syntetisk_k1(k1)
    lagring = LokalLagring(tmp_path / "lagring")
    ko = JobbKo(tmp_path / "ko.sqlite")
    ko.satt_kvot("org-test", max_aktiva_jobb=5, manadsbudget_sek=500.0)

    # Utan jobbkö ska > 12M alltid ge UppstromsFel.
    with pytest.raises(UppstromsFel, match="12000000"):
        forbered_geografi_eller_koa(
            k1,
            tmp_path / "ut_fail",
            regn_m=0.08,
            anvand_rust=False,
            antal_celler_overstyr=STANDARD_MAX_GEOGRAFI_CELLER + 1,
        )

    svar = forbered_geografi_eller_koa(
        k1,
        tmp_path / "ut",
        regn_m=0.08,
        takvatten=True,
        takvatten_andel_ledning=0.2,
        anvand_rust=False,
        jobbko=ko,
        lagring=lagring,
        arbetare_aktiv=True,
        org_id="org-test",
        konto_id="konto-test",
        geografi_id="gbg_test",
        geografi_version="v1",
        antal_celler_overstyr=STANDARD_MAX_GEOGRAFI_CELLER + 500,
    )
    assert svar["status"] == "ko"
    assert svar["antal_celler"] == STANDARD_MAX_GEOGRAFI_CELLER + 500
    in_nyckel = svar["nyttolast"]["indata_nyckel"]
    assert in_nyckel == "geografier/gbg_test/v1/k1.tar.gz"
    assert len(svar["nyttolast"]["indata_sha256"]) == 64
    assert lagring.finns(in_nyckel)

    jobb = ko.hamta_jobb(svar["jobb_id"])
    assert jobb is not None
    assert jobb.typ == "batch"
    assert jobb.nyttolast["uppdrag"] == "uppstroms_forberakning"
    assert jobb.nyttolast["dataklass"] == "oppet"
    assert jobb.nyttolast["geografi_id"] == "gbg_test"
    assert jobb.nyttolast["indata_nyckel"] == in_nyckel
    assert jobb.nyttolast["indata_sha256"] == svar["nyttolast"]["indata_sha256"]
    assert jobb.nyttolast["takvatten_andel_ledning"] == pytest.approx(0.2)
    assert jobb.nyttolast["anvand_rust"] is False


def test_kor_batch_jobb_uppstroms_lagring_och_installation(tmp_path: Path) -> None:
    k1 = tmp_path / "k1"
    ruta_mapp = _skriv_syntetisk_k1(k1, n=32)
    lagring = LokalLagring(tmp_path / "lagring")
    ko = JobbKo(tmp_path / "ko.sqlite")
    ko.satt_kvot("org-test", max_aktiva_jobb=5, manadsbudget_sek=500.0)

    ko_svar = forbered_geografi_eller_koa(
        k1,
        tmp_path / "ignored_out",
        regn_m=0.10,
        takvatten=True,
        takvatten_andel_ledning=0.1,
        anvand_rust=False,
        jobbko=ko,
        lagring=lagring,
        arbetare_aktiv=True,
        org_id="org-test",
        konto_id="konto-test",
        geografi_id="gbg_haga",
        geografi_version="v2",
        antal_celler_overstyr=STANDARD_MAX_GEOGRAFI_CELLER + 1,
    )
    jobb = ko.hamta_jobb(ko_svar["jobb_id"])
    assert jobb is not None

    kontext = JobbKontext(
        arbetare_id="arb-test-1",
        enhet="cpu",
        lagring=lagring,
        lagring_typ="lokal",
        arbetsrot=tmp_path / "arbetsrot",
        stopp_event=threading.Event(),
        lease_forlorad=threading.Event(),
    )
    utfall = _kor_batch_jobb(jobb, kontext)
    assert isinstance(utfall, JobbKorUtfall)
    meta_u = dict(utfall.resultat_meta)
    assert meta_u["typ"] == "batch"
    assert meta_u["uppdrag"] == "uppstroms_forberakning"
    res_nyckel = str(meta_u["resultat_nyckel"])
    res_sha = str(meta_u["resultat_sha256"])
    assert lagring.finns(res_nyckel)
    assert meta_u["meta"]["format"] == "floden-uppstroms-forberakning/v1"

    # Installera resultatet i geografin och verifiera K46 manifest + Forberakning.las + skarva.
    geomapp = tmp_path / "geo"
    mfil = _skriv_k46_manifest(geomapp, "gbg_haga", "v2", oppen=True)
    mal = geomapp / "gbg_haga" / "v2" / "forberakningar" / "uppstroms"
    inst = installera_uppstroms_resultat(
        mal_mapp=mal,
        resultat_nyckel=res_nyckel,
        lagring=lagring,
        forvantad_sha256=res_sha,
        manifest_fil=mfil,
    )
    assert Path(inst["mapp"]) == mal.resolve()
    assert (mal / "meta.json").is_file()
    assert (mal / "recipient.npy").is_file()
    assert (mal / "brytlinjer.json").is_file()

    manifest = json.loads(mfil.read_text(encoding="utf-8"))
    k46_upp = manifest["forberakningar"]["uppstroms"]
    assert k46_upp["kontrakt"] == "floden-uppstroms-forberakning/v1"
    assert k46_upp["mapp"] == "forberakningar/uppstroms"
    assert k46_upp["sha256_meta"] == inst["sha256_meta"]
    assert k46_upp["regn_m"] == pytest.approx(0.10)

    fb = Forberakning.las(mal)
    assert fb.recipient is not None and bool(np.any(fb.recipient))
    assert fb.brytlinjer

    with rasterio.open(ruta_mapp / "mark.tif") as src:
        z_full = src.read(1)
        tr = src.transform
    with rasterio.open(ruta_mapp / "markslag.tif") as src:
        ms_full = src.read(1)
    prc = (8, 24, 8, 24)
    r0, r1, c0, c1 = fb.bbox(prc)
    x0, _, _, y1 = fb.xy(r0, r1, c0, c1)
    geo = GeoTransformInfo(
        bredd=c1 - c0,
        hojd=r1 - r0,
        x_min=x0,
        y_max=y1,
        pixelstorlek_x=float(tr.a),
        pixelstorlek_y=float(-tr.e),
        epsg=3011,
        dtype="float32",
    )
    sk = skarva(
        fb,
        prc,
        np.ascontiguousarray(z_full[r0:r1, c0:c1]),
        np.ascontiguousarray(ms_full[r0:r1, c0:c1]),
        geo,
        anvand_rust=False,
        k1_rotter=[k1],
    )
    assert sk.graf is not None


def test_kor_batch_jobb_stangd_dataklass_sparras_fail_closed(tmp_path: Path) -> None:
    k1 = tmp_path / "k1"
    _skriv_syntetisk_k1(k1, n=16)
    lagring = LokalLagring(tmp_path / "lagring")
    jobb = _dummy_jobb_post(
        "jobb-stangd-1",
        "batch",
        {
            "uppdrag": "uppstroms_forberakning",
            "dataklass": "skyddad",
            "k1_mapp": str(k1),
            "regn_m": 0.08,
            "resultat_nyckel": "uppstroms/stangd/res.tar.gz",
        },
    )
    kontext = JobbKontext(
        arbetare_id="arb-test-2",
        enhet="cpu",
        lagring=lagring,
        lagring_typ="lokal",
        arbetsrot=tmp_path / "arbetsrot",
        stopp_event=threading.Event(),
        lease_forlorad=threading.Event(),
    )
    with pytest.raises(ArbetareJobbFel, match="bara för öppna data"):
        _kor_batch_jobb(jobb, kontext)


def test_standard_https_exekverare_uppstroms_forberakning(tmp_path: Path) -> None:
    k1 = tmp_path / "k1"
    _skriv_syntetisk_k1(k1, n=28, med_recipient=True, med_brytlinje=False, med_byggnad=False)
    indata_arkiv = tmp_path / "indata.tar.gz"
    skapa_deterministisk_tar_gz(k1, indata_arkiv)

    indata_mapp = tmp_path / "uppackad_indata"
    packa_upp_tar_gz_sakert(indata_arkiv, indata_mapp)
    ut_mapp = tmp_path / "ut_https"
    ut_mapp.mkdir(parents=True, exist_ok=True)

    jobb = LeasatHttpsJobb(
        jobb_id="https-upp-1",
        typ="batch",
        projekt_id="p1",
        nyttolast={
            "uppdrag": "uppstroms_forberakning",
            "dataklass": "oppet",
            "regn_m": 0.075,
            "takvatten": True,
            "takvatten_andel_ledning": 0.0,
            "anvand_rust": False,
        },
        lease_utgar_utc=9999.0,
    )
    kontext = HttpsJobbKontext(
        arbetare_id="https-arb-1",
        enhet="cpu",
        arbetsrot=tmp_path / "arb_https",
        stopp_event=threading.Event(),
        lease_forlorad=threading.Event(),
    )
    utfall = _standard_https_exekverare(jobb, indata_mapp, ut_mapp, kontext)
    assert isinstance(utfall, JobbKorUtfall)
    assert utfall.resultat_meta["uppdrag"] == "uppstroms_forberakning"
    assert (ut_mapp / "meta.json").is_file()

    # Simulera serverns tar.gz-uppladdning + säker nedladdning via installera_uppstroms_resultat.
    res_arkiv = tmp_path / "https_res.tar.gz"
    res_sha, _ = skapa_deterministisk_tar_gz(ut_mapp, res_arkiv)
    mal = tmp_path / "installed_https"
    installera_uppstroms_resultat(
        mal_mapp=mal,
        resultat_arkiv=res_arkiv,
        forvantad_sha256=res_sha,
    )
    fb = Forberakning.las(mal)
    assert fb.meta["regn_m"] == pytest.approx(0.075)
    assert fb.recipient is not None


def test_api_arbetare_sparr_orsak_uppstroms_fail_closed(tmp_path: Path) -> None:
    rot = tmp_path / "arbetsyta"
    k1_oppet = rot / "k1_oppet"
    _skriv_syntetisk_k1(k1_oppet, n=12, oppen=True)
    k1_stangt = rot / "k1_stangt"
    _skriv_syntetisk_k1(k1_stangt, n=12, oppen=False)

    geomapp = rot / "geografier"
    _skriv_k46_manifest(geomapp, "geo-open", "v1", oppen=True)
    _skriv_k46_manifest(geomapp, "geo-closed", "v1", oppen=False)

    # 1. Öppet K46 + öppen K1 -> godkänt (None).
    assert (
        sparr_orsak_indata_for_arbetare(
            {
                "uppdrag": "uppstroms_forberakning",
                "dataklass": "oppet",
                "geografi_id": "geo-open",
                "geografi_version": "v1",
                "k1_mapp": str(k1_oppet),
            },
            rot=rot,
            geomapp=geomapp,
            extra_oppna=(rot,),
        )
        is None
    )

    # 2. Stängd K1 spärras fail-closed.
    fel_k1 = sparr_orsak_indata_for_arbetare(
        {
            "uppdrag": "uppstroms_forberakning",
            "dataklass": "oppet",
            "geografi_id": "geo-open",
            "geografi_version": "v1",
            "k1_mapp": str(k1_stangt),
        },
        rot=rot,
        geomapp=geomapp,
        extra_oppna=(rot,),
    )
    assert fel_k1 is not None

    # 3. Stängd K46-geografi spärras fail-closed.
    fel_k46 = sparr_orsak_indata_for_arbetare(
        {
            "uppdrag": "uppstroms_forberakning",
            "dataklass": "oppet",
            "geografi_id": "geo-closed",
            "geografi_version": "v1",
            "k1_mapp": str(k1_oppet),
        },
        rot=rot,
        geomapp=geomapp,
        extra_oppna=(rot,),
    )
    assert fel_k46 is not None

    # 4. Avsaknad av verifierad källa eller stängd dataklass spärras fail-closed.
    assert (
        sparr_orsak_indata_for_arbetare(
            {"uppdrag": "uppstroms_forberakning", "dataklass": "oppet"},
            rot=rot,
            geomapp=geomapp,
            extra_oppna=(rot,),
        )
        is not None
    )
    assert (
        sparr_orsak_indata_for_arbetare(
            {
                "uppdrag": "uppstroms_forberakning",
                "dataklass": "internt",
                "geografi_id": "geo-open",
                "geografi_version": "v1",
            },
            rot=rot,
            geomapp=geomapp,
            extra_oppna=(rot,),
        )
        is not None
    )


def test_kor_batch_jobb_vanlig_karna_batch_kraver_omrade_fil(tmp_path: Path) -> None:
    """Säkerställer att befintligt `karna.batch`-läge fortfarande körs och valideras som förr."""
    lagring = LokalLagring(tmp_path / "lagring")
    jobb = _dummy_jobb_post(
        "batch-vanlig-1",
        "batch",
        {
            "dataklass": "oppet",
            "batch_namn": "test_batch",
        },
    )
    kontext = JobbKontext(
        arbetare_id="arb-batch-1",
        enhet="cpu",
        lagring=lagring,
        lagring_typ="lokal",
        arbetsrot=tmp_path / "arbetsrot",
        stopp_event=threading.Event(),
        lease_forlorad=threading.Event(),
    )
    with pytest.raises(ArbetareJobbFel, match="omrade_fil"):
        _kor_batch_jobb(jobb, kontext)


def test_api_arbetare_sparr_orsak_uppstroms_sakerhetsgranser(tmp_path: Path) -> None:
    """Tom manifest, traversal-nycklar, saknad geomapp & främmande indata_nyckel spärras."""
    rot = tmp_path / "arbetsyta"
    k1_oppet = rot / "k1_oppet"
    _skriv_syntetisk_k1(k1_oppet, n=12, oppen=True)
    geomapp = rot / "geografier"
    _skriv_k46_manifest(geomapp, "geo-open", "v1", oppen=True)

    # Tomt / blankt manifest får aldrig öppna spärren.
    for tom_man in ("", "   "):
        assert (
            sparr_orsak_indata_for_arbetare(
                {"uppdrag": "uppstroms_forberakning", "dataklass": "oppet", "manifest": tom_man},
                rot=rot,
                geomapp=geomapp,
                extra_oppna=(rot,),
            )
            is not None
        )
        assert (
            sparr_orsak_indata_for_arbetare(
                {
                    "uppdrag": "uppstroms_forberakning",
                    "dataklass": "oppet",
                    "geografi_manifest": tom_man,
                    "k1_mapp": str(k1_oppet),
                },
                rot=rot,
                geomapp=geomapp,
                extra_oppna=(rot,),
            )
            is not None
        )

    # Traversal, ledande '/' eller tom nyckel i indata_nyckel / resultat_nyckel spärras.
    for nyckel_falt in ("indata_nyckel", "resultat_nyckel"):
        for dalig in ("../hemlig.tar.gz", "/abs/nyckel.tar.gz", "   ", "a/../../b.tar.gz"):
            assert (
                sparr_orsak_indata_for_arbetare(
                    {
                        "uppdrag": "uppstroms_forberakning",
                        "dataklass": "oppet",
                        "geografi_id": "geo-open",
                        "geografi_version": "v1",
                        nyckel_falt: dalig,
                    },
                    rot=rot,
                    geomapp=geomapp,
                    extra_oppna=(rot,),
                )
                is not None
            )

    # geografi_id / geografi utan geomapp får aldrig hoppa över K46-kontroll.
    for nycklar in (
        {"geografi_id": "geo-open", "geografi_version": "v1"},
        {"geografi": "geo-open@v1"},
    ):
        assert (
            sparr_orsak_indata_for_arbetare(
                {
                    "uppdrag": "uppstroms_forberakning",
                    "dataklass": "oppet",
                    "k1_mapp": str(k1_oppet),
                    **nycklar,
                },
                rot=rot,
                geomapp=None,
                extra_oppna=(rot,),
            )
            is not None
        )

    # indata_nyckel utan fraga_fil måste tillhöra verifierad öppen K46-geografi.
    assert (
        sparr_orsak_indata_for_arbetare(
            {
                "uppdrag": "uppstroms_forberakning",
                "dataklass": "oppet",
                "k1_mapp": str(k1_oppet),
                "indata_nyckel": "okand/stangd/k1.tar.gz",
            },
            rot=rot,
            geomapp=geomapp,
            extra_oppna=(rot,),
        )
        is not None
    )
    assert (
        sparr_orsak_indata_for_arbetare(
            {
                "uppdrag": "uppstroms_forberakning",
                "dataklass": "oppet",
                "geografi_id": "geo-open",
                "geografi_version": "v1",
                "k1_mapp": str(k1_oppet),
                "indata_nyckel": "annan-geo/v1/k1.tar.gz",
            },
            rot=rot,
            geomapp=geomapp,
            extra_oppna=(rot,),
        )
        is not None
    )
    assert (
        sparr_orsak_indata_for_arbetare(
            {
                "uppdrag": "uppstroms_forberakning",
                "dataklass": "oppet",
                "geografi_id": "geo-open",
                "geografi_version": "v1",
                "indata_nyckel": "geografier/geo-open/v1/k1.tar.gz",
                "resultat_nyckel": "geografier/geo-open/v1/uppstroms.tar.gz",
            },
            rot=rot,
            geomapp=geomapp,
            extra_oppna=(rot,),
        )
        is None
    )


def test_forbered_geografi_eller_koa_flerruta_dedup_och_recipient(tmp_path: Path) -> None:
    """Flerrutigeografi deduplicerar brytlinjer/byggnader & klipper recipient via kärnägande."""
    from testsvit.k1_io import skriv_geotiff

    k1 = tmp_path / "k1_flerruta"
    k1.mkdir(parents=True)
    # Två överlappande rutor (24x24, 1m/px, överlapp 2m -> kärna 20x20 per ruta, global 20x40).
    x0_v, y1 = 150_000.0, 6_400_024.0
    x0_o = x0_v + 20.0
    n = 24
    ax = np.arange(n, dtype=np.float64)
    rr, cc = np.meshgrid(ax, ax, indexing="ij")
    poly_dela = (
        (x0_v + 21.0, y1 - 12.0),
        (x0_v + 23.0, y1 - 12.0),
        (x0_v + 23.0, y1 - 10.0),
        (x0_v + 21.0, y1 - 10.0),
    )
    bryt_dela = LineString([(x0_v + 21.5, y1 - 4.0), (x0_v + 21.5, y1 - 18.0)])

    for idx, (rnamn, xr) in enumerate((("r0_c0", x0_v), ("r0_c1", x0_o))):
        rm = k1 / rnamn
        rm.mkdir()
        (rm / "recept.json").write_text(json.dumps({"overlapp_m": 2.0}), encoding="utf-8")
        # Sänka på vänster sida i r0_c0, lutning mot östra kanten.
        sanka = np.maximum(0.0, 2.0 - 0.3 * np.hypot(rr - 12.0, cc - (8.0 if idx == 0 else 2.0)))
        z = (15.0 + 0.05 * (24 - cc) - sanka).astype(np.float32)
        skriv_geotiff(rm / "mark.tif", z, x_min=xr, y_max=y1, pixelstorlek=1.0)
        ms = np.ones((n, n), dtype=np.uint8)
        skriv_geotiff(rm / "markslag.tif", ms, x_min=xr, y_max=y1, pixelstorlek=1.0)
        # Sätt recipient=1 i yttre överlappningsmarginal på vänster ruta som INTE tillhör kärnan!
        rec = np.zeros((n, n), dtype=np.uint8)
        if idx == 0:
            rec[:, -1] = 1  # i överlappsbandet som klipps bort!
        else:
            rec[:, -3] = 1  # riktig recipient precis på kärnans östra kant (kol 21 -> -1)
        skriv_geotiff(rm / "recipient.tif", rec, x_min=xr, y_max=y1, pixelstorlek=1.0)

        gdf = gpd.GeoDataFrame(
            {"hojd_m": [16.5], "typ": ["vall"]}, geometry=[bryt_dela], crs="EPSG:3011"
        )
        gdf.to_file(rm / "brytlinjer.gpkg", driver="GPKG")
        post = ByggnadsPost(
            byggnad_id="b_delad",
            polygon=poly_dela,
            takhojd_rh2000=22.0,
            markhojd_rh2000=16.0,
            hojd_m=6.0,
            kalla="syntetisk_test",
        )
        skriv_byggnader_gpkg(rm / "byggnader.gpkg", [post], (xr, y1 - n, xr + n, y1))

    ut = tmp_path / "ut_multi"
    svar = forbered_geografi_eller_koa(k1, ut, regn_m=0.08, takvatten=True, anvand_rust=False)
    assert svar["status"] == "klar"
    fb = Forberakning.las(ut)
    # Global storlek efter överlappsklippning: 20 rader x 40 kolumner.
    assert fb.z.shape == (20, 40)
    # Duplicerad brytlinje ska bara finnas 1 gång!
    assert len(fb.brytlinjer) == 1
    # Recipient-flaggan i r0_c0:s bortklippta överlappsrand får inte läcka in i kärnan (kol 21).
    assert fb.recipient is not None
    assert not bool(fb.recipient[:, 21].any())
    assert bool(fb.recipient[:, -1].all())
