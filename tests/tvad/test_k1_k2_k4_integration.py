"""Skarpa integrationstester för Våg 4 (K1, K2, K4):

- K1.1: Live K21 `TvadLokalTroghet` skriver äkta tidssammanfallande `fara.tif` (`max_t(h·v)`).
- K1.2: Live K21 `TvadLokalTroghet` stöder `uppstroms_inflode` (auto-extraktion från yttre
  K1-rutor + manuellt `RandInflode`) och `max_fysikalisk_hastighet_m_s`.
- K2.1: Live K21 `_bygg_sankgraf_for_rutor` återanvänder geografins förberäknade
  `lager.sankgraf_k2` med 0 omräkning och bitidentiskt resultat vid exakt K1-SHA256-match.
- K2.2: `karna.batch.skapa_s3_k1_rutkorare` och `hamta_s3_forberaknade_lager` hämtar och
  SHA-256-verifierar `sankgraf_k2/` och `horisont/` från S3 fail-closed.
- K4: Subgrid-sänktermer (`SanktermTillstand.tillampa`) ger fysikaliskt konsekvent initial-
  förlust, Green–Ampt-infiltration och avtappning över `subgrid_faktor = 1, 4, 10` med
  `volymfel_rel < 1e-12`.
"""

from __future__ import annotations

import json
import math
import shutil
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rasterio

import sankgraf.hierarki as sankgraf_hierarki_mod
from floden_mcp.oppenhet import Oppenhet
from gemensamt.hash import sha256_fil
from gemensamt.manifest import las_manifest
from gemensamt.objektlagring import LokalLagring
from geografi.mappa import forberakna_horisont_lager, forberakna_sankgraf_k2_lager
from geografi.modell import (
    KONTRAKT_GEOGRAFI,
    STATUS_PUBLICERAD,
    lagra,
    skriv_manifest,
    versionsmapp,
)
from geografi.s3_sync import (
    HORISONT_MANIFEST_FIL,
    SANKGRAF_K2_MANIFEST_FIL,
    horisont_s3_nyckel,
    sankgraf_k2_s3_nyckel,
    synka_k1_till_s3,
)
from karna.analyslosare import LosarFel, hamta_losare
from karna.batch import (
    BatchFel,
    BatchKonfig,
    hamta_s3_forberaknade_lager,
    kor_batch_rutor,
    skapa_s3_k1_rutkorare,
)
from karna.inbyggda import rensa_sankgraf_cache
from karna.korplan import kor_utredning, las_jobbutdata
from karna.resultatcache import ResultatCache
from karna.utredning import fraga_fran_dict
from lapp.kontrakt import HojdYta, ProjektLapp, skriv_lapp_k3
from markmodell.rutnat import Ruta
from sankgraf.k2_las import las_sankgraf_k2
from testsvit.k1_io import GeoTransformInfo, las_geotiff, skriv_geotiff
from tvad.kalltermer import Avtappning, Infiltration2D, Kalltermer, KalltermFel, SanktermTillstand
from tvad.lokal_troghet import kor_2d_lokal_troghet
from tvad.uppstroms_inflode import (
    UPPSTROMS_RAND_OPPEN_VARNING,
    RandInflode,
    RandInflodesPunkt,
)
from vatten.losare import rensa_forberaknad_sankgraf

REPO = Path(__file__).resolve().parents[2]


def _skriv_k1_ruta(
    mapp: Path,
    z: np.ndarray,
    markslag: np.ndarray,
    *,
    x_min: float,
    y_max: float,
    dx: float = 1.0,
    overlapp_m: float = 0.0,
    v2: bool = False,
) -> Path:
    mapp.mkdir(parents=True, exist_ok=True)
    osak = np.full(z.shape, 0.02, dtype=np.float32)
    skriv_geotiff(
        mapp / "mark.tif", z.astype(np.float32), x_min=x_min, y_max=y_max, pixelstorlek=dx
    )
    skriv_geotiff(
        mapp / "markslag.tif", markslag.astype(np.uint8), x_min=x_min, y_max=y_max, pixelstorlek=dx
    )
    skriv_geotiff(mapp / "osakerhet.tif", osak, x_min=x_min, y_max=y_max, pixelstorlek=dx)
    if v2:
        from markmodell.byggnadsregister import skriv_byggnader_gpkg

        skriv_geotiff(
            mapp / "terrang.tif", z.astype(np.float32), x_min=x_min, y_max=y_max, pixelstorlek=dx
        )
        skriv_byggnader_gpkg(
            mapp / "byggnader.gpkg",
            [],
            bbox_fallback=(x_min, y_max - z.shape[0] * dx, x_min + z.shape[1] * dx, y_max),
        )
    recept = {"ruta_id": mapp.name, "overlapp_m": overlapp_m}
    (mapp / "recept.json").write_text(
        json.dumps(recept, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return mapp


# ---------------------------------------------------------------------------
# K4: Subgrid-sänktermer på sluttning (f=1 vs f=4 vs f=10)
# ---------------------------------------------------------------------------


def test_k4_subgrid_sanktermer_pa_sluttning_matchar_fin_2d() -> None:
    """Initialförlust, avtappning och Green–Ampt ska vara oberoende av subgrid på sluttning."""
    h, b = 40, 40
    x = np.arange(b, dtype=np.float32)
    z = np.broadcast_to(12.0 - 0.05 * x, (h, b)).copy()
    ms_hard = np.full((h, b), 1, dtype=np.uint8)
    ms_gras = np.full((h, b), 4, dtype=np.uint8)
    geo = GeoTransformInfo(
        bredd=b,
        hojd=h,
        x_min=150000.0,
        y_max=6580040.0,
        pixelstorlek_x=1.0,
        pixelstorlek_y=1.0,
        epsg=3011,
        dtype="float32",
    )
    tider = [0.0, 3600.0]
    mm_h = [68.19, 68.19]

    # 1. Initialförlust 18 mm på 40×40 m = exakt 28,80 m³ för f=1, f=4 och f=10
    z0 = np.zeros((h, b), dtype=np.float64)
    kt_init = Kalltermer(infiltration=Infiltration2D(z0, z0, z0, np.full((h, b), 18.0)))
    for f in (1, 4, 10):
        r = kor_2d_lokal_troghet(
            z, ms_hard, geo, tider, mm_h, subgrid_faktor=f, kalltermer=kt_init, anvand_rust=False
        )
        assert r.initial_forlust_m3 == pytest.approx(28.80, abs=1e-4)
        assert r.volymfel_rel < 1e-12

    # 2. Avtappning 20 mm/h under 1 h på 40×40 m = 32,00 m³ för f=1, f=4 och f=10
    kt_avt = Kalltermer(avtappning=Avtappning.likformig((h, b), 20.0))
    for f in (1, 4, 10):
        r = kor_2d_lokal_troghet(
            z, ms_hard, geo, tider, mm_h, subgrid_faktor=f, kalltermer=kt_avt, anvand_rust=False
        )
        assert r.avtappat_m3 == pytest.approx(32.00, rel=1e-3)
        assert r.volymfel_rel < 1e-12

    # 3. Green–Ampt (gräs + morän + 2 mm initial): f=4 och f=10 matchar f=1
    kt_ga = Kalltermer(infiltration=Infiltration2D.fran_markslag(ms_gras, "moran", initial_mm=2.0))
    r1 = kor_2d_lokal_troghet(
        z, ms_gras, geo, tider, mm_h, subgrid_faktor=1, kalltermer=kt_ga, anvand_rust=False
    )
    assert r1.infiltrerat_m3 > 20.0
    assert r1.volymfel_rel < 1e-12
    for f in (4, 10):
        rf = kor_2d_lokal_troghet(
            z, ms_gras, geo, tider, mm_h, subgrid_faktor=f, kalltermer=kt_ga, anvand_rust=False
        )
        assert rf.initial_forlust_m3 == pytest.approx(r1.initial_forlust_m3, rel=1e-4)
        assert rf.infiltrerat_m3 == pytest.approx(r1.infiltrerat_m3, rel=1e-2)
        assert rf.volymfel_rel < 1e-12


def test_k4_sankterm_tillstand_exakt_massbevarande_med_vat_area_argument() -> None:
    """`SanktermTillstand.tillampa` verkar över aktiv grovcellsyta och bevarar massan exakt."""
    kap = np.array([[36.0]], dtype=np.float64)  # 36 mm/h = 1e-5 m/s
    sank = SanktermTillstand.bygg(
        Kalltermer(
            avtappning=Avtappning(kap),
            infiltration=Infiltration2D(
                ksat_mm_h=np.array([[10.0]]),
                psi_m=np.array([[0.1]]),
                delta_theta=np.array([[0.2]]),
                initial_mm=np.array([[5.0]]),
            ),
        ),
        (1, 1),
    )
    vol_start = 0.5
    volym = np.array([[vol_start]], dtype=np.float64)
    area = np.array([[16.0]], dtype=np.float64)
    vat_area = np.array([[1.0]], dtype=np.float64)  # liten momentan pöl
    sank.tillampa(volym, area, dt=100.0, vat_area=vat_area)

    # Initial lagring: 0.005 m * 16 m² = 0.08 m³ (inte 0.005 * 1 = 0.005 m³!)
    assert math.isclose(sank.initial_m3, 0.08, rel_tol=1e-12)
    assert math.isclose(float(sank.initial_fylld_m[0, 0]), 0.005, rel_tol=1e-12)
    # Avtappning: 1e-5 m/s * 100 s * 16 m² = 0.016 m³
    assert math.isclose(sank.avtappat_m3, 0.016, rel_tol=1e-12)
    assert sank.infiltrerat_m3 > 0.01
    # Exakt massbalans
    borttaget = sank.initial_m3 + sank.infiltrerat_m3 + sank.avtappat_m3
    assert math.isclose(float(volym[0, 0]) + borttaget, vol_start, rel_tol=1e-14, abs_tol=1e-15)


def test_k4_subgrid_blandat_markslag_och_goteborg_regression() -> None:
    """`subgrid_faktor < 1` och saknad `aktiv_area_fin` vid subgrid ger `KalltermFel`."""
    with pytest.raises(KalltermFel, match="subgrid_faktor"):
        SanktermTillstand.bygg(Kalltermer(), (4, 4), subgrid_faktor=0)
    with pytest.raises(KalltermFel, match="aktiv_area_fin"):
        SanktermTillstand.bygg(
            Kalltermer(avtappning=Avtappning(np.ones((20, 20), dtype=np.float64))),
            (2, 2),
            aktiv_area_fin=None,
            subgrid_faktor=10,
        )

    # Blandat markslag (hårt 1, gräs 4, vatten 8, byggnad 9) på 40×40 m sluttning
    h, b = 40, 40
    x = np.arange(b, dtype=np.float32)
    z = np.broadcast_to(12.0 - 0.04 * x, (h, b)).copy()
    ms = np.full((h, b), 1, dtype=np.uint8)
    ms[:20, :] = 4  # gräs
    ms[30:35, 30:35] = 9  # byggnad (inaktiv yta)
    ms[35:, 35:] = 8  # vatten

    geo = GeoTransformInfo(
        bredd=b,
        hojd=h,
        x_min=150000.0,
        y_max=6580040.0,
        pixelstorlek_x=1.0,
        pixelstorlek_y=1.0,
        epsg=3011,
        dtype="float32",
    )
    inf = Infiltration2D.fran_markslag(ms, "moran", initial_mm=2.0)
    kap = np.where(ms == 1, 20.0, 0.0)
    kt = Kalltermer(infiltration=inf, avtappning=Avtappning(kap))
    tider = [0.0, 1200.0]
    mm_h = [68.19, 68.19]

    r1 = kor_2d_lokal_troghet(
        z, ms, geo, tider, mm_h, subgrid_faktor=1, kalltermer=kt, anvand_rust=False
    )
    r10 = kor_2d_lokal_troghet(
        z, ms, geo, tider, mm_h, subgrid_faktor=10, kalltermer=kt, anvand_rust=False
    )
    assert r1.volymfel_rel < 1e-12
    assert r10.volymfel_rel < 1e-12
    assert r10.initial_forlust_m3 == pytest.approx(r1.initial_forlust_m3, rel=0.05)
    assert r10.infiltrerat_m3 == pytest.approx(r1.infiltrerat_m3, rel=0.05)
    assert r10.avtappat_m3 == pytest.approx(r1.avtappat_m3, rel=0.05)

    # Lokal `goteborg-test/v1` om tillgänglig (annars passerar testet i ren CI utan lokal data)
    lokal_manifest = REPO / "data" / "lokal" / "geo" / "goteborg-test" / "v1" / "manifest.json"
    lokal_ruta: Path | None = None
    if lokal_manifest.is_file():
        manifest_data = json.loads(lokal_manifest.read_text(encoding="utf-8"))
        k1_sha = manifest_data.get("lager", {}).get("k1_rutnat", {}).get("sha256")
        if isinstance(k1_sha, str) and k1_sha:
            kandidat = REPO / "data" / "lokal" / "geo" / "_lager" / k1_sha / "mm_-210000_6413500"
            if (kandidat / "mark.tif").is_file() and (kandidat / "markslag.tif").is_file():
                lokal_ruta = kandidat
    if lokal_ruta is not None:
        z_full, geo_full = las_geotiff(lokal_ruta / "mark.tif")
        ms_full, _ = las_geotiff(lokal_ruta / "markslag.tif")
        # 100×100 m vatten-inklusivt utsnitt [400:500, 0:100] (eller [150:250, 150:250])
        z_crop = z_full[150:250, 150:250].copy()
        ms_crop = ms_full[150:250, 150:250].astype(np.uint8)
        geo_crop = GeoTransformInfo(
            bredd=100,
            hojd=100,
            x_min=geo_full.x_min + 150.0 * geo_full.pixelstorlek_x,
            y_max=geo_full.y_max - 150.0 * geo_full.pixelstorlek_y,
            pixelstorlek_x=geo_full.pixelstorlek_x,
            pixelstorlek_y=geo_full.pixelstorlek_y,
            epsg=geo_full.epsg,
            dtype=geo_full.dtype,
        )
        kap_lokal = np.where(ms_crop == 1, 20.0, 0.0)
        inf_lokal = Infiltration2D.fran_markslag(ms_crop, "moran", initial_mm=1.0)
        kt_lokal = Kalltermer(infiltration=inf_lokal, avtappning=Avtappning(kap_lokal))
        rg1 = kor_2d_lokal_troghet(
            z_crop,
            ms_crop,
            geo_crop,
            [0.0, 600.0],
            [68.19, 68.19],
            subgrid_faktor=1,
            kalltermer=kt_lokal,
            anvand_rust=False,
        )
        rg10 = kor_2d_lokal_troghet(
            z_crop,
            ms_crop,
            geo_crop,
            [0.0, 600.0],
            [68.19, 68.19],
            subgrid_faktor=10,
            kalltermer=kt_lokal,
            anvand_rust=False,
        )
        assert rg1.volymfel_rel < 1e-12
        assert rg10.volymfel_rel < 1e-12
        assert rg10.initial_forlust_m3 == pytest.approx(rg1.initial_forlust_m3, rel=0.02)
        assert rg10.avtappat_m3 == pytest.approx(rg1.avtappat_m3, rel=0.02)


# ---------------------------------------------------------------------------
# K1.1 & K1.2: Live K21 `TvadLokalTroghet` (`fara.tif`, `uppstroms_inflode`, rimlighet)
# ---------------------------------------------------------------------------


def test_k1_tvad_k21_skriver_akta_fara_tif_och_stoder_max_hastighet(tmp_path: Path) -> None:
    """K21 `vatten.2d` skriver äkta `fara.tif` och skickar hastighetstak till rimlighet."""
    los = hamta_losare("vatten.2d")
    assert "fara" in los.utdataroller

    h, b = 16, 16
    x = np.arange(b, dtype=np.float32)
    z = np.broadcast_to(11.5 - 0.05 * x, (h, b)).copy()
    z[6:10, 10:14] = np.float32(10.2)
    ms = np.full((h, b), 1, dtype=np.uint8)
    k1 = _skriv_k1_ruta(tmp_path / "k1", z, ms, x_min=150000.0, y_max=6580016.0, dx=1.0)

    fraga = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "k1-fara-test",
            "scenarier": {"bas": {"bas": str(k1)}},
            "analyser": [
                {
                    "id": "tvad",
                    "losare": "vatten.2d",
                    "parametrar": {
                        "regn_mm": 40.0,
                        "varaktighet_min": 5.0,
                        "oppna_rander": False,
                        "takvatten": False,
                    },
                }
            ],
        },
        tmp_path,
    )
    cache = ResultatCache(tmp_path / "cache")
    res = kor_utredning(fraga, cache, tmp_path / "ut")

    ut_mapp = tmp_path / "ut" / "tvad" / "bas"
    fara_fil = ut_mapp / "fara.tif"
    assert fara_fil.is_file()
    with rasterio.open(fara_fil) as ds:
        assert ds.crs.to_epsg() == 3011
        assert ds.compression is not None

    fara, geo = las_geotiff(fara_fil)
    assert float(np.nanmax(fara)) > 0.0
    assert np.all(np.isfinite(fara))
    assert np.all(fara >= 0.0)

    # Jämför direkt mot `kor_2d_lokal_troghet`: ska vara bitidentiskt!
    ref = kor_2d_lokal_troghet(
        z, ms, geo, [0.0, 300.0], [480.0, 480.0], oppna_rander=False, takvatten=None
    )
    np.testing.assert_array_equal(fara, ref.fara_m2_s)

    jobb = res.sammanstallning["jobb"][0]
    utdata = las_jobbutdata(cache, jobb["nyckel"])
    assert utdata["filer"]["fara"]["fil"] == "fara.tif"
    assert jobb["matvarden"]["max_fara_m2_s"] == pytest.approx(float(np.nanmax(ref.fara_m2_s)))

    # K1.2: `max_fysikalisk_hastighet_m_s` skickas till `kontrollera_skyfall_rimlighet`
    fraga_tak = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "k1-hast-tak",
            "scenarier": {"bas": {"bas": str(k1)}},
            "analyser": [
                {
                    "id": "tvad",
                    "losare": "vatten.2d",
                    "parametrar": {
                        "regn_mm": 40.0,
                        "varaktighet_min": 5.0,
                        "oppna_rander": False,
                        "takvatten": False,
                        "max_fysikalisk_hastighet_m_s": 0.005,
                    },
                }
            ],
        },
        tmp_path,
    )
    with pytest.raises(LosarFel, match="Ofysikalisk strömningshastighet"):
        kor_utredning(fraga_tak, ResultatCache(tmp_path / "cache_tak"), tmp_path / "ut_tak")


def test_k1_tvad_k21_uppstroms_inflode_auto_och_manuellt(tmp_path: Path) -> None:
    """K21 `vatten.2d` extraherar uppströms Q(t) från yttre rutor + stöder manuellt inflöde."""
    bas_rot = tmp_path / "rutor"
    # Två angränsande 20×20 m rutor (dx=1 m, 400 m²/ruta) med väst→öst lutning in i målrutan
    h, b = 20, 20
    x_v = np.arange(b, dtype=np.float32)
    z_vast = np.broadcast_to(14.0 - 0.05 * x_v, (h, b)).copy()
    z_mal = np.broadcast_to(13.0 - 0.05 * x_v, (h, b)).copy()
    # Svag V-form mot mittraden så tillrinningen samlas till en tydlig ingångspunkt (>= 100 m²)
    y_dist = np.abs(np.arange(h, dtype=np.float32) - 9.5)[:, None]
    z_vast += 0.03 * y_dist
    z_mal += 0.03 * y_dist
    ms = np.full((h, b), 1, dtype=np.uint8)

    _skriv_k1_ruta(bas_rot / "mm_150000_6580000", z_vast, ms, x_min=150000.0, y_max=6580020.0)
    mal_mapp = _skriv_k1_ruta(
        bas_rot / "mm_150020_6580000", z_mal, ms, x_min=150020.0, y_max=6580020.0
    )

    bas_param = {
        "regn_tid_s": [0.0, 120.0],
        "regn_mm_h": [120.0, 120.0],
        "slut_tid_s": 180.0,
        "takvatten": False,
        "oppna_rander": True,
    }

    # 1. Utan uppströms inflöde (referens)
    f_utan = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "k1-upp-utan",
            "scenarier": {"bas": {"bas": str(mal_mapp)}},
            "analyser": [{"id": "tvad", "losare": "vatten.2d", "parametrar": bas_param}],
        },
        tmp_path,
    )
    res_utan = kor_utredning(f_utan, ResultatCache(tmp_path / "c1"), tmp_path / "u1")
    mv_utan = res_utan.sammanstallning["jobb"][0]["matvarden"]
    assert mv_utan["rand_in_m3"] == pytest.approx(0.0, abs=1e-12)

    # 2. Med automatisk uppströms extraktion (tid_area_manning) mot syskonrutan i samma katalog
    f_auto = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "k1-upp-auto",
            "scenarier": {"bas": {"bas": str(mal_mapp)}},
            "analyser": [
                {
                    "id": "tvad",
                    "losare": "vatten.2d",
                    "parametrar": {
                        **bas_param,
                        "uppstroms_inflode": {
                            "aktiv": True,
                            "metod": "tid_area_manning",
                            "min_tillrinning_m2": 100.0,
                        },
                    },
                }
            ],
        },
        tmp_path,
    )
    res_auto = kor_utredning(f_auto, ResultatCache(tmp_path / "c2"), tmp_path / "u2")
    mv_auto = res_auto.sammanstallning["jobb"][0]["matvarden"]
    assert mv_auto["rand_in_m3"] > 0.5
    assert mv_auto["in_m3"] > mv_utan["in_m3"] + 0.5
    assert mv_auto["max_djup_m"] > mv_utan["max_djup_m"]
    assert mv_auto["uppstroms_nar_yttre_kant"] is True
    assert mv_auto["volymfel_rel"] < 1e-12
    run_auto = json.loads((tmp_path / "u2" / "tvad" / "bas" / "run.json").read_text("utf-8"))
    assert UPPSTROMS_RAND_OPPEN_VARNING in run_auto["varningar"]

    # 3. Manuellt färdigt RandInflode (exakt integral: 0.05 m³/s * 120 s = 6.0 m³)
    manuell = RandInflode(
        punkter=(
            RandInflodesPunkt(
                rad=9,
                kol=0,
                tid_s=(0.0, 120.0),
                q_m3_s=(0.05, 0.05),
                yttre_tillrinning_m2=600.0,
                sida="vast",
            ),
        ),
        metod="manuell",
        nar_yttre_kant=False,
    )
    f_man = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "k1-upp-man",
            "scenarier": {"bas": {"bas": str(mal_mapp)}},
            "analyser": [
                {
                    "id": "tvad",
                    "losare": "vatten.2d",
                    "parametrar": {**bas_param, "uppstroms_inflode": manuell.till_dict()},
                }
            ],
        },
        tmp_path,
    )
    res_man = kor_utredning(f_man, ResultatCache(tmp_path / "c3"), tmp_path / "u3")
    mv_man = res_man.sammanstallning["jobb"][0]["matvarden"]
    assert mv_man["rand_in_m3"] == pytest.approx(6.0, rel=1e-12)
    assert mv_man["uppstroms_nar_yttre_kant"] is False
    assert mv_man["volymfel_rel"] < 1e-12

    # 4. Inga yttre rutor (fristående mapp) -> kraschar inte, flaggar nar_yttre_kant=True + varning
    ensam = _skriv_k1_ruta(tmp_path / "ensam" / "r0", z_mal, ms, x_min=150020.0, y_max=6580020.0)
    f_ensam = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "k1-upp-ensam",
            "scenarier": {"bas": {"bas": str(ensam)}},
            "analyser": [
                {
                    "id": "tvad",
                    "losare": "vatten.2d",
                    "parametrar": {**bas_param, "uppstroms_inflode": {"aktiv": True}},
                }
            ],
        },
        tmp_path,
    )
    res_ensam = kor_utredning(f_ensam, ResultatCache(tmp_path / "c4"), tmp_path / "u4")
    mv_ensam = res_ensam.sammanstallning["jobb"][0]["matvarden"]
    assert mv_ensam["rand_in_m3"] == pytest.approx(0.0, abs=1e-12)
    assert mv_ensam["uppstroms_nar_yttre_kant"] is True


# ---------------------------------------------------------------------------
# K2.1: Förberäknad `lager.sankgraf_k2` i live K21 (`_bygg_sankgraf_for_rutor`)
# ---------------------------------------------------------------------------


def test_k2_live_k21_ateranvander_forberaknad_sankgraf_k2_bitidentiskt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Live K21 `vatten.statisk_fyllning` och `vatten.dynamik` laddar `lager.sankgraf_k2` direkt."""
    rensa_sankgraf_cache()
    rensa_forberaknad_sankgraf()

    geo_rot = tmp_path / "geo"
    staging = tmp_path / "k1_src"
    h, b = 20, 20
    yy, xx = np.mgrid[0:h, 0:b]
    z = (11.0 + 0.02 * np.hypot(yy - 10.0, xx - 10.0)).astype(np.float32)
    z[7:13, 7:13] = np.float32(10.0)
    ms = np.full((h, b), 1, dtype=np.uint8)
    rut_namn = "mm_150000_6580000"
    _skriv_k1_ruta(staging / rut_namn, z, ms, x_min=150000.0, y_max=6580100.0, dx=5.0, v2=True)

    # Fristående kopia för kall referens (utanför geo_rot)
    kall_mapp = tmp_path / "kall" / rut_namn
    shutil.copytree(staging / rut_namn, kall_mapp)

    lager_k1 = lagra(geo_rot, staging)
    sg_lager, _ = forberakna_sankgraf_k2_lager(
        geo_rot,
        tmp_path / "bygge_sg",
        k1_mapp=lager_k1.mapp,
        k1_sha256=lager_k1.sha256,
        skriv=lambda _: None,
    )
    skriv_manifest(
        geo_rot,
        {
            "kontrakt": KONTRAKT_GEOGRAFI,
            "id": "k2-live-test",
            "version": "v1",
            "status": STATUS_PUBLICERAD,
            "kommun": "goteborg",
            "lager": {
                "k1_rutnat": {"sha256": lager_k1.sha256, "rutor": [rut_namn]},
                **sg_lager,
            },
        },
    )

    # 1. Kall K21-referenskörning
    def _gor_fraga(bas_mapp: Path, fid: str, lapp: Path | None = None) -> Any:
        scen: dict[str, Any] = {"bas": str(bas_mapp)}
        if lapp is not None:
            scen["lappar"] = [str(lapp)]
        return fraga_fran_dict(
            {
                "kontrakt": "K20/v1",
                "fraga_id": fid,
                "scenarier": {"fore": scen},
                "analyser": [
                    {
                        "id": "stat",
                        "losare": "vatten.statisk_fyllning",
                        "parametrar": {"regn_mm": 80.0, "takvatten": False},
                    },
                    {
                        "id": "dyn",
                        "losare": "vatten.dynamik",
                        "parametrar": {
                            "regn_tid_s": [0.0, 600.0],
                            "regn_mm_h": [120.0, 120.0],
                            "takvatten": False,
                        },
                    },
                ],
            },
            tmp_path,
        )

    res_kall = kor_utredning(
        _gor_fraga(kall_mapp, "k2-kall"),
        ResultatCache(tmp_path / "cache_kall"),
        tmp_path / "ut_kall",
    )
    jobb_kall = {j["analys"]: j["matvarden"] for j in res_kall.sammanstallning["jobb"]}
    assert jobb_kall["stat"]["forberaknad_ateranvand"] is False

    # 2. Kör mot geografin med spion som förbjuder `bygg_sankgraf` -> 0 omräkning!
    rensa_sankgraf_cache()

    def _forbjuden_bygg_sankgraf(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("bygg_sankgraf får INTE anropas när lager.sankgraf_k2 matchar K1!")

    monkeypatch.setattr(sankgraf_hierarki_mod, "bygg_sankgraf", _forbjuden_bygg_sankgraf)

    geo_ruta = lager_k1.mapp / rut_namn
    res_forb = kor_utredning(
        _gor_fraga(geo_ruta, "k2-forb"),
        ResultatCache(tmp_path / "cache_forb"),
        tmp_path / "ut_forb",
    )
    jobb_forb = {j["analys"]: j["matvarden"] for j in res_forb.sammanstallning["jobb"]}
    for aid in ("stat", "dyn"):
        assert jobb_forb[aid]["forberaknad_ateranvand"] is True
        assert jobb_forb[aid]["inkrementell_orsak"] == "forberaknad_geografi"
        assert jobb_forb[aid]["omraknade_celler"] == 0
        djup_k, _ = las_geotiff(tmp_path / "ut_kall" / aid / "fore" / "max_djup.tif")
        djup_f, _ = las_geotiff(tmp_path / "ut_forb" / aid / "fore" / "max_djup.tif")
        np.testing.assert_array_equal(djup_f, djup_k)

    # 3. Med K3-ändring på rutan -> ska INTE falskt återanvända basens K2 direkt, utan räkna om!
    monkeypatch.undo()
    lapp = ProjektLapp(
        lapp_id="hojd-i-sanka",
        bas_recept=(sha256_fil(geo_ruta / "recept.json"),),
        hojdytor=(
            HojdYta(
                yta_id="kulle",
                polygon=(
                    (150035.0, 6580035.0),
                    (150055.0, 6580035.0),
                    (150055.0, 6580055.0),
                    (150035.0, 6580055.0),
                ),
                hojd_rh2000=12.0,
            ),
        ),
    )
    lapp_fil = skriv_lapp_k3(lapp, tmp_path / "lapp.json")
    res_lapp = kor_utredning(
        _gor_fraga(geo_ruta, "k2-lapp", lapp=lapp_fil),
        ResultatCache(tmp_path / "cache_lapp"),
        tmp_path / "ut_lapp",
    )
    jobb_lapp = {j["analys"]: j["matvarden"] for j in res_lapp.sammanstallning["jobb"]}
    assert jobb_lapp["stat"]["forberaknad_ateranvand"] is False
    assert jobb_lapp["stat"]["inkrementell_orsak"] != "forberaknad_geografi"


# ---------------------------------------------------------------------------
# K2.2: `batch.py` hämtar & verifierar `sankgraf_k2/` och `horisont/` från S3
# ---------------------------------------------------------------------------


def test_k2_batch_s3_hamtar_sankgraf_k2_och_horisont_fail_closed(tmp_path: Path) -> None:
    """`skapa_s3_k1_rutkorare` hämtar & SHA-256-verifierar `sankgraf_k2/` + `horisont/` från S3."""
    geo_rot = tmp_path / "geo"
    staging = tmp_path / "k1_src"
    ruta = Ruta(
        e_min_m=150000.0, n_min_m=6580000.0, storlek_m=100.0, overlapp_m=0.0, upplosning_m=5.0
    )
    h, b = 20, 20
    z = np.full((h, b), 10.0, dtype=np.float32)
    z[8:12, 8:12] = np.float32(9.4)
    ms = np.full((h, b), 1, dtype=np.uint8)
    _skriv_k1_ruta(staging / ruta.namn, z, ms, x_min=150000.0, y_max=6580100.0, dx=5.0, v2=True)

    lager_k1 = lagra(geo_rot, staging)
    (lager_k1.mapp / "oppenhet.toml").write_text(
        'kontrakt = "floden-oppenhet/v1"\noppen = true\nlicens = "CC0-1.0"\n', encoding="utf-8"
    )
    sg_lager, _ = forberakna_sankgraf_k2_lager(
        geo_rot,
        tmp_path / "bygge_sg",
        k1_mapp=lager_k1.mapp,
        k1_sha256=lager_k1.sha256,
        skriv=lambda _: None,
    )
    hor_lager, _ = forberakna_horisont_lager(
        geo_rot,
        tmp_path / "bygge_hor",
        k1_mapp=lager_k1.mapp,
        k1_sha256=lager_k1.sha256,
        azimutriktningar=24,
        hojd_max_m=10.0,
        h_min_grader=5.710593137499642,  # ger radie ~100 m
        skriv=lambda _: None,
    )
    for sha_key in (sg_lager["sankgraf_k2"]["sha256"], hor_lager["horisont"]["sha256"]):
        (geo_rot / "_lager" / sha_key / "oppenhet.toml").write_text(
            'kontrakt = "floden-oppenhet/v1"\noppen = true\nlicens = "CC0-1.0"\n', encoding="utf-8"
        )
    vmapp = versionsmapp(geo_rot, "gbg-s3-forb", "v1")
    vmapp.mkdir(parents=True, exist_ok=True)
    (vmapp / "oppenhet.toml").write_text(
        'kontrakt = "floden-oppenhet/v1"\noppen = true\nlicens = "CC0-1.0"\n', encoding="utf-8"
    )
    skriv_manifest(
        geo_rot,
        {
            "kontrakt": KONTRAKT_GEOGRAFI,
            "id": "gbg-s3-forb",
            "version": "v1",
            "status": STATUS_PUBLICERAD,
            "kommun": "goteborg",
            "oppen_for_mcp": True,
            "parametrar": {"byggnadskalla": "filpaket", "upplosning_m": 5.0},
            "kallor": {"byggnader": {"kalla": "filpaket", "stangd": False}},
            "lager": {
                "k1_rutnat": {"sha256": lager_k1.sha256, "rutor": [ruta.namn]},
                **sg_lager,
                **hor_lager,
            },
        },
    )

    lagring = LokalLagring(tmp_path / "s3_bucket")
    sync_res = synka_k1_till_s3(
        "gbg-s3-forb@v1",
        geo_rot,
        objektlagring=lagring,
        torrkor=False,
        oppenhet=Oppenhet(REPO),
        rot=REPO,
        verifiera_lager=False,
        synka_forberakningar=True,
    )
    assert sync_res.sankgraf_k2_filer_uppladdade >= 6
    assert sync_res.horisont_filer_uppladdade == 2

    # 1. Direkt hämtning via `hamta_s3_forberaknade_lager` + verifiera laddbar K2-sänkgraf
    dl_mapp = tmp_path / "dl_forb"
    forb = hamta_s3_forberaknade_lager(
        lagring,
        "goteborg",
        ruta.namn,
        dl_mapp,
        forvantad_k1_lager_sha256=lager_k1.sha256,
    )
    assert set(forb) == {"sankgraf_k2", "horisont"}
    graf_s3 = las_sankgraf_k2(forb["sankgraf_k2"]["mapp"])
    assert len(graf_s3.noder) >= 1
    assert (forb["horisont"]["mapp"] / "horisont.npz").is_file()
    assert (forb["horisont"]["mapp"] / "horisont.json").is_file()

    # 2. Komplett batch-körning via `skapa_s3_k1_rutkorare` -> loggar hämtning + rensar temp
    hor_radie = float(
        json.loads((forb["horisont"]["mapp"] / "horisont.json").read_text("utf-8"))["max_avstand_m"]
    )
    k1_tmp_rot = tmp_path / "k1_dl_tmp"
    korare = skapa_s3_k1_rutkorare(
        lagring,
        "goteborg",
        azimutriktningar=24,
        dagsljus_radie_m=hor_radie,
        tmp_rot=k1_tmp_rot,
    )
    konfig = BatchKonfig(
        moduler=("vatten2d", "dagsljus"),
        utdata_rot=tmp_path / "batch_status",
        enhet="cpu",
        precision="f64",
        dataklass="oppen",
        rutstorlek_m=100.0,
        overlapp_m=0.0,
        upplosning_m=5.0,
        kommun="goteborg",
        lagring_typ="s3",
    )
    status = kor_batch_rutor(
        [ruta], konfig, rutkorare=korare, objektlagring=lagring, miljo={}, avbryt_vid_fel=True
    )
    assert status.klara == (ruta.namn,)
    assert list(k1_tmp_rot.iterdir()) == []

    run_dl = tmp_path / "run_s3.json"
    lagring.ladda_ner_fil(f"geografi/goteborg/{ruta.namn}/run.json", run_dl)
    man = las_manifest(run_dl)
    assert man.matvarden["s3_sankgraf_k2_hamtad"] is True
    assert man.matvarden["s3_horisont_hamtad"] is True
    assert man.matvarden["dagsljus_horisont_ateranvand"] is True

    # 3. Fail-closed: manipulerad SHA-256 i sankgraf_k2 -> BatchFel + 0 kvarvarande tempfiler
    trasig = tmp_path / "trasig.json"
    trasig.write_text('{"korrupt": true}\n', encoding="utf-8")
    lagring.ladda_upp_fil(trasig, sankgraf_k2_s3_nyckel("goteborg", ruta.namn, "sankgraf.json"))
    with pytest.raises(BatchFel, match="SHA-256"):
        hamta_s3_forberaknade_lager(lagring, "goteborg", ruta.namn, tmp_path / "dl_err")

    # 4. Fail-closed: path traversal i sankgraf_k2_manifest.json -> BatchFel
    trav_sg = tmp_path / "trav_sg.json"
    trav_sg.write_text(
        json.dumps(
            {
                "kontrakt": "floden-sankgraf-k2-s3/v1",
                "dataklass": "oppen",
                "kommun": "goteborg",
                "rut_id": ruta.namn,
                "filer": [{"fil": "../secret.json", "sha256": "a" * 64}],
            }
        ),
        encoding="utf-8",
    )
    lagring.ladda_upp_fil(
        trav_sg, sankgraf_k2_s3_nyckel("goteborg", ruta.namn, SANKGRAF_K2_MANIFEST_FIL)
    )
    with pytest.raises(BatchFel, match="Otillåtet filnamn"):
        hamta_s3_forberaknade_lager(lagring, "goteborg", ruta.namn, tmp_path / "dl_trav")

    # 5. Fail-closed: dataklass="intern" i horisont_manifest.json -> Dataskyddsspärr
    lagring.radera_prefix(f"geografi/goteborg/{ruta.namn}/sankgraf_k2/")
    stangt_hor = tmp_path / "stangt_hor.json"
    stangt_hor.write_text(
        json.dumps(
            {
                "kontrakt": "floden-horisont-s3/v1",
                "dataklass": "intern",
                "kommun": "goteborg",
                "rut_id": ruta.namn,
                "filer": [{"fil": "horisont.json", "sha256": "a" * 64}],
            }
        ),
        encoding="utf-8",
    )
    lagring.ladda_upp_fil(
        stangt_hor, horisont_s3_nyckel("goteborg", ruta.namn, HORISONT_MANIFEST_FIL)
    )
    with pytest.raises(BatchFel, match="Dataskyddsspärr"):
        hamta_s3_forberaknade_lager(lagring, "goteborg", ruta.namn, tmp_path / "dl_intern")


def test_k1_v2_batch_dagsljus_fallback_anvander_terrang_z_pa_sluttning(tmp_path: Path) -> None:
    """Utan förberäknad horisont ska K1 v2 batch-SVF använda `terrang_z_m` bilinjär markfysik."""
    from dagsljus.horisont import Hojdfalt, horisont_ruta_iter
    from karna.batch import skapa_k1_rutkorare
    from markmodell.byggnadsregister import ByggnadsPost, skriv_byggnader_gpkg

    k1_rot = tmp_path / "k1_v2"
    ruta = Ruta(
        e_min_m=150000.0, n_min_m=6580000.0, storlek_m=60.0, overlapp_m=0.0, upplosning_m=2.0
    )
    h, b = 30, 30
    x_idx = np.arange(b, dtype=np.float32)
    # Tydlig 1:10-sluttning (ger skild SVF med vs utan terrang_z_m) + ett hus
    terr = np.broadcast_to(10.0 + 0.2 * x_idx, (h, b)).copy()
    ms = np.full((h, b), 1, dtype=np.uint8)
    r_mapp = _skriv_k1_ruta(
        k1_rot / ruta.namn, terr, ms, x_min=150000.0, y_max=6580060.0, dx=2.0, v2=True
    )
    hus = ByggnadsPost(
        byggnad_id="hus_1",
        polygon=(
            (150020.0, 6580020.0),
            (150030.0, 6580020.0),
            (150030.0, 6580030.0),
            (150020.0, 6580030.0),
        ),
        markhojd_rh2000=12.5,
        takhojd_rh2000=20.5,
        hojd_m=8.0,
        kalla="test",
    )
    skriv_byggnader_gpkg(
        r_mapp / "byggnader.gpkg",
        [hus],
        bbox_fallback=(150000.0, 6580000.0, 150060.0, 6580060.0),
    )

    ut_rot = tmp_path / "batch_ut"
    korare = skapa_k1_rutkorare(
        k1_rot,
        azimutriktningar=12,
        dagsljus_radie_m=40.0,
    )
    konfig = BatchKonfig(
        moduler=("dagsljus",),
        utdata_rot=ut_rot,
        enhet="cpu",
        precision="f64",
        dataklass="oppen",
        rutstorlek_m=60.0,
        overlapp_m=0.0,
        upplosning_m=2.0,
    )
    status = kor_batch_rutor([ruta], konfig, rutkorare=korare, avbryt_vid_fel=True)
    assert status.klara == (ruta.namn,)

    svf_batch, _ = las_geotiff(ut_rot / ruta.namn / "dagsljus" / "svf.tif")

    from karna.geometri import las_terrang, las_ytmodell

    dsm_z, geo = las_ytmodell(r_mapp, vegetation=False)
    terr_z, _ = las_terrang(r_mapp)
    falt_med_terr = Hojdfalt(
        z_m=np.asarray(dsm_z, dtype=np.float64),
        cell_m=float(geo.pixelstorlek_x),
        x_min_m=float(geo.x_min),
        y_max_m=float(geo.y_max),
        terrang_z_m=np.asarray(terr_z, dtype=np.float32),
    )
    summa_med = np.zeros(dsm_z.shape, dtype=np.float64)
    for _k, _phi, h_rad, _tr in horisont_ruta_iter(falt_med_terr, 12, 40.0, enhet="cpu"):
        summa_med += np.sin(h_rad.astype(np.float64)) ** 2
    svf_ref_med = np.clip(1.0 - summa_med / 12.0, 0.0, 1.0).astype(np.float32)

    np.testing.assert_allclose(svf_batch, svf_ref_med, atol=1e-5, rtol=0.0)

