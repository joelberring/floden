"""Analytiska facit- och regressionstester för M2 (F5 färgskalor/vattenmask & F6 UTCI)."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import rasterio

from dagsljus.floden_losare import SoltimmarMark
from dagsljus.horisont import (
    HORISONT_PROFIL_FIL,
    Hojdfalt,
    horisont_ruta_iter,
    skriv_horisont_profil,
)
from dagsljus.solposition import lat_lon_fran_3011, solposition
from karna.analyslosare import LosarKontext
from karna.rutscenario import Ruta, RutScenario
from mikroklimat import berakna_varmestress
from rapport.figurer import (
    FARG_VATTEN,
    FIGURSTILAR,
    hamta_figurstil,
    klass_farg_for_varde,
    klassificera_raster,
)
from tests.e2e._stod import skriv_syntetisk_k1_v2_ruta
from tests.webb.test_gyf_utci_api import _bygg_demo_app, _get_json, _post_json
from testsvit.k1_io import las_geotiff, skriv_geotiff
from webb.resultatlager import PALETTER, percentil_intervall, rita_bild


def test_f5_fargskalor_antal_klasser_och_vattenfarg() -> None:
    """Verifierar 8–10 klasser per F5-figurstil, BRE/MKN-gränser och unikhet mot FARG_VATTEN."""
    forvantat_antal = {
        "skyfall_djup": 8,
        "dagsljus_soltimmar": 9,
        "mikroklimat_utci": 10,
        "buller_dba": 9,
        "dagsljus_vsc_fasad": 9,
        "ekologi_gyf": 8,
        "luft_no2": 9,
    }
    for namn, antal in forvantat_antal.items():
        stil = hamta_figurstil(namn)
        assert len(stil.klasser) == antal, (
            f"{namn}: väntade {antal} klasser, fick {len(stil.klasser)}"
        )
        for kl in stil.klasser:
            assert kl.farg != FARG_VATTEN, f"{namn} klass {kl.etikett} krockar med FARG_VATTEN"

    # Luminansmonoton YlOrRd-ramp (9 steg) i resultatlager.PALETTER['varme']
    assert len(PALETTER["varme"]) == 9
    for idx, stopp in enumerate(PALETTER["varme"]):
        assert stopp.startswith("#") and len(stopp) == 7
        if idx > 0:
            r0, g0, b0 = (
                int(PALETTER["varme"][idx - 1][1:3], 16),
                int(PALETTER["varme"][idx - 1][3:5], 16),
                int(PALETTER["varme"][idx - 1][5:7], 16),
            )
            r1, g1, b1 = int(stopp[1:3], 16), int(stopp[3:5], 16), int(stopp[5:7], 16)
            lum0 = 0.2126 * r0 + 0.7152 * g0 + 0.0722 * b0
            lum1 = 0.2126 * r1 + 0.7152 * g1 + 0.0722 * b1
            assert lum1 < lum0

    # BRE-gränser för VSC (5 %, 15 %, 27 %) och MKN för NO₂ (40 µg/m³)
    _, k_vsc_4 = klass_farg_for_varde(4.0, "dagsljus_vsc_fasad")
    _, k_vsc_16 = klass_farg_for_varde(16.0, "dagsljus_vsc_fasad")
    _, k_vsc_30 = klass_farg_for_varde(30.0, "dagsljus_vsc_fasad")
    assert "mycket låg" in k_vsc_4
    assert "måttlig" in k_vsc_16
    assert "god" in k_vsc_30

    _, k_no2_39 = klass_farg_for_varde(39.0, "luft_no2")
    _, k_no2_41 = klass_farg_for_varde(41.0, "luft_no2")
    assert "MKN" not in k_no2_39
    assert "över MKN" in k_no2_41

    # klassificera_raster målar vatten_mask även där raster är NaN
    ras = np.array([[np.nan, 0.25], [1.2, np.nan]], dtype=np.float64)
    vm = np.array([[True, False], [False, False]], dtype=bool)
    rgb = klassificera_raster(ras, FIGURSTILAR["skyfall_djup"], vatten_mask=vm)
    assert tuple(rgb[0, 0]) == FARG_VATTEN
    assert tuple(rgb[1, 1]) == FIGURSTILAR["skyfall_djup"].tomvarde_farg

    # percentil_intervall hanterar platta & all-NaN-raster utan noll-division i rita_bild
    assert percentil_intervall([np.full((4, 4), np.nan, dtype=np.float32)]) == (0.0, 0.0)
    plat = np.full((4, 4), 25.0, dtype=np.float32)
    lo_f, hi_f = percentil_intervall([plat])
    assert lo_f == 25.0 and hi_f == 25.0
    bild_plat = rita_bild(plat, "varme", lo=lo_f, hi=hi_f)
    assert bild_plat.png.startswith(b"\x89PNG\r\n\x1a\n")


def test_f5_soltimmar_mark_maskar_vatten_och_hanterar_enbart_vatten(tmp_path: Path) -> None:
    """SoltimmarMark.kor maskar vatten (markslag=8) till NaN och kraschar inte på enbart vatten."""
    n = 16
    ms_blandad = np.full((n, n), 1, dtype=np.uint8)
    ms_blandad[:, : n // 2] = 8  # vatten på västra halvan
    ruta_blandad = skriv_syntetisk_k1_v2_ruta(
        mapp=tmp_path / "ruta_blandad",
        storlek=n,
        upplosning_m=2.0,
        origo_x=674000.0,
        origo_y=6580000.0 - n * 2.0,
        terrang_z=np.full((n, n), 10.0, dtype=np.float32),
        markslag=ms_blandad,
        byggnader=[],
    )

    ut_blandad = tmp_path / "ut_blandad"
    los = SoltimmarMark()
    r_b = Ruta(
        ruta_id="r_blandad",
        mapp=ruta_blandad,
        hash="b",
        x_min=674000.0,
        y_min=6580000.0 - n * 2.0,
        x_max=674000.0 + n * 2.0,
        y_max=6580000.0,
    )
    params_b = los.validera_parametrar(
        {
            "cellstorlek_m": 2.0,
            "datum": ["2026-06-21"],
            "steg_min": 60.0,
            "start_timme": 10.0,
            "slut_timme": 14.0,
            "azimutriktningar": 8,
            "hojd_max_m": 10.0,
            "h_min_grader": 15.0,
        }
    )
    res = los.kor(
        LosarKontext(
            utmapp=ut_blandad,
            scenario=RutScenario(id="bas", nyckel="bas", rutor=(r_b,), lappar=()),
            parametrar=params_b,
            indata={},
            beroenden={},
            ruta=r_b,
            grannar=(),
        )
    )
    sol_ras, _ = las_geotiff(ut_blandad / "soltimmar.tif")
    assert np.all(np.isnan(sol_ras[:, : n // 2]))
    assert np.all(np.isfinite(sol_ras[:, n // 2 :]))
    assert res.matvarden["soltimmar_medel_h"] is not None

    # Enbart vatten: ingen crash, None-statistik + varning
    ruta_vatten = skriv_syntetisk_k1_v2_ruta(
        mapp=tmp_path / "ruta_vatten",
        storlek=n,
        upplosning_m=2.0,
        origo_x=674000.0,
        origo_y=6580000.0 - n * 2.0,
        terrang_z=np.full((n, n), 0.0, dtype=np.float32),
        markslag=np.full((n, n), 8, dtype=np.uint8),
        byggnader=[],
    )
    ut_vatten = tmp_path / "ut_vatten"
    r_v = Ruta(
        ruta_id="r_vatten",
        mapp=ruta_vatten,
        hash="v",
        x_min=674000.0,
        y_min=6580000.0 - n * 2.0,
        x_max=674000.0 + n * 2.0,
        y_max=6580000.0,
    )
    res_v = los.kor(
        LosarKontext(
            utmapp=ut_vatten,
            scenario=RutScenario(id="bas", nyckel="bas", rutor=(r_v,), lappar=()),
            parametrar=params_b,
            indata={},
            beroenden={},
            ruta=r_v,
            grannar=(),
        )
    )
    assert res_v.matvarden["soltimmar_medel_h"] is None
    assert len(res_v.varningar) > 0


def test_f6_utci_k180_dygnsprofil_facit_och_geotiff(tmp_path: Path) -> None:
    """Verifierar K=180 horisont.npz, dygnsprofil 09/12/15/18, paritet, vattenmask och GeoTIFF."""
    app, ruta = _bygg_demo_app(tmp_path)
    # Skapa en K=180 horisontprofil för rutans faktiska DSM och verifiera paritet i en fri punkt.
    with rasterio.open(ruta / "terrang.tif") as ds:
        cell_m = float(ds.transform.a)
        x_min = float(ds.transform.c)
        y_max = float(ds.transform.f)
    with rasterio.open(ruta / "markslag.tif") as ds_ms:
        ms = np.asarray(ds_ms.read(1), dtype=np.uint8)
        # Lägg in en vattenremsa (markslag == 8) för att testa F6 vattenexkludering
        ms[10:20, 10:20] = 8
    skriv_geotiff(ruta / "markslag.tif", ms, x_min=x_min, y_max=y_max, pixelstorlek=cell_m)

    # Beräkna exakt DSM inkl. brända byggnader precis som gyf_utci gör, och spara K=180 horisont.npz
    from webb.gyf_utci import _brann_byggnader_mask, _ladda_projekt_geometri

    geom = _ladda_projekt_geometri(
        app.kartverktyg,
        app.projekt,
        "demokvarteret",
        krav_v2_terrang=True,
    )
    dsm, _ = _brann_byggnader_mask(geom.terrang_m, geom.geo, geom.byggnader)
    falt = Hojdfalt(
        z_m=np.asarray(dsm, dtype=np.float64),
        cell_m=float(geom.geo.pixelstorlek_x),
        x_min_m=float(geom.geo.x_min),
        y_max_m=float(geom.geo.y_max),
    )
    k_ref = 180
    h_kub = np.empty((k_ref, falt.hojd, falt.bredd), dtype=np.float32)
    max_avst = min(200.0, float(math.hypot(falt.bredd * cell_m, falt.hojd * cell_m)))
    for k, _, h_rad, _ in horisont_ruta_iter(falt, k_ref, max_avst):
        h_kub[k] = h_rad
    skriv_horisont_profil(ruta / HORISONT_PROFIL_FIL, h_kub)
    (ruta / "horisont_meta.json").write_text(
        json.dumps(
            {
                "x_min_m": x_min,
                "y_max_m": y_max,
                "cellstorlek_m": cell_m,
                "rader": falt.hojd,
                "kolumner": falt.bredd,
                "azimutriktningar": k_ref,
            }
        ),
        encoding="utf-8",
    )

    # 1. GET (skrivlös) med dygnsprofil
    fore_snap = sorted(
        p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()
    )
    status, data_get = _get_json(
        app,
        "/api/analys/varmestress?omrade_id=demokvarteret&forval=sommardag_dygnsprofil",
    )
    assert status == 200
    assert data_get["horisont_kalla"] == "horisont.npz"
    assert data_get["parametrar"]["antal_riktningar"] == 180
    assert data_get["dygnsprofil"]["timmar"] == [9, 12, 15, 18]
    assert len(data_get["dygnsprofil"]["steg"]) == 4
    assert data_get["geotiff"]["utci_c"] is None
    assert data_get["geotiff"]["utci_c_url"]
    efter_get_snap = sorted(
        p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()
    )
    assert efter_get_snap == fore_snap

    # Hämta GeoTIFF direkt från minnescache på GET-körning
    tif_url = data_get["geotiff"]["utci_12_c_url"]
    assert tif_url
    st_tif, hdr_tif, tif_bytes = app.hantera_forfragan("GET", str(tif_url), b"")
    assert st_tif == 200
    assert hdr_tif.get("Content-Type", "").startswith("image/tiff")
    assert tif_bytes[:4] in (b"II*\x00", b"MM\x00*")

    # 2. Spara med projektmapp (spara=True) skriver GeoTIFFs till disk + verifiera paritet
    pm_ut = tmp_path / "sparad_projektmapp"
    pm_ut.mkdir(parents=True, exist_ok=True)
    from webb.gyf_utci import kor_varmestress_analys

    data_post = kor_varmestress_analys(
        app.kartverktyg,
        app.projekt,
        {"omrade_id": "demokvarteret", "forval": "sommardag_dygnsprofil"},
        lager_cache=app._varmestress_lager,
        spara=True,
        projekt_mapp=pm_ut,
    )
    _status_p, _ = _post_json(
        app,
        "/api/analys/varmestress",
        {"omrade_id": "demokvarteret", "forval": "sommardag_dygnsprofil"},
    )
    assert _status_p == 200
    utci_tif_path = Path(str(data_post["geotiff"]["utci_c"]))
    assert utci_tif_path.is_file()
    for nyckel in (
        "t_mrt_c",
        "utci_09_c",
        "utci_12_c",
        "utci_15_c",
        "utci_18_c",
        "utci_dygn_max_c",
    ):
        assert Path(str(data_post["geotiff"][nyckel])).is_file()

    # Vattenmask (ms == 8 vid [10:20, 10:20]) ska vara NaN i utci_c.tif & t_mrt_c.tif
    utci_disk, geo_u = las_geotiff(utci_tif_path)
    tmrt_disk, _ = las_geotiff(Path(str(data_post["geotiff"]["t_mrt_c"])))
    assert geo_u.epsg == 3011
    # Beräkna index i utci_c.tif som motsvarar ruta[10:20, 10:20]
    r_w0 = int(round((y_max - geo_u.y_max) / cell_m))
    c_w0 = int(round((geo_u.x_min - x_min) / cell_m))
    # Hitta giltiga vattenpixlar inne i projektfönstret
    fria_vatten = (geom.tomt_mask & (~geom.bygg_mask) & (geom.markslag == 8))[
        r_w0 : r_w0 + utci_disk.shape[0], c_w0 : c_w0 + utci_disk.shape[1]
    ]
    if bool(np.any(fria_vatten)):
        assert np.all(np.isnan(utci_disk[fria_vatten]))
        assert np.all(np.isnan(tmrt_disk[fria_vatten]))

    # Punktparitet mot fristående berakna_varmestress på 4 klockslag + dygnsmax
    fria_land = (geom.tomt_mask & (~geom.bygg_mask) & (geom.markslag != 8))[
        r_w0 : r_w0 + utci_disk.shape[0], c_w0 : c_w0 + utci_disk.shape[1]
    ]
    rr_l, cc_l = np.nonzero(fria_land)
    pr, pc = int(rr_l[len(rr_l) // 2]), int(cc_l[len(cc_l) // 2])
    gr, gc = r_w0 + pr, c_w0 + pc

    h_pt = h_kub[:, gr, gc].astype(np.float64)
    svf_pt = float(1.0 - np.mean(np.sin(h_pt) ** 2))
    trad_pt = bool(geom.vegetation_m[gr, gc] >= 3.0)
    e_c = geo_u.x_min + 0.5 * utci_disk.shape[1] * geo_u.pixelstorlek_x
    n_c = geo_u.y_max - 0.5 * utci_disk.shape[0] * geo_u.pixelstorlek_y
    lat_c, lon_c = lat_lon_fran_3011(e_c, n_c)
    tid_utc = np.array(
        [f"2026-07-21T{h - 2:02d}:00:00" for h in (9, 12, 15, 18)],
        dtype="datetime64[s]",
    )
    hojd_arr, az_arr = solposition(tid_utc, lat_c, lon_c)
    max_pt = -1e9
    for idx, h_kl in enumerate((9, 12, 15, 18)):
        sol_h_rad = float(hojd_arr[idx])
        sol_az_deg = math.degrees(float(az_arr[idx])) % 360.0
        pos = (sol_az_deg / 360.0) * k_ref
        i0 = int(math.floor(pos)) % k_ref
        i1 = (i0 + 1) % k_ref
        w = pos - math.floor(pos)
        h_sol = (1.0 - w) * h_pt[i0] + w * h_pt[i1]
        sk = 1.0 if sol_h_rad > h_sol else 0.0
        res_pt = berakna_varmestress(
            svf=svf_pt,
            skuggmask=sk,
            solhojd_rad=max(0.0, sol_h_rad),
            sol_direkt_w_m2=650.0,
            sol_diffus_w_m2=130.0,
            t_luft_c=24.0,
            relativ_fuktighet_pct=45.0,
            vind_10m_m_s=2.0,
            trad_mask=trad_pt,
            tillat_utci_extrapolering=False,
        )
        utci_ref = float(res_pt.utci.utci_c)
        step_tif, _ = las_geotiff(Path(str(data_post["geotiff"][f"utci_{h_kl:02d}_c"])))
        assert abs(float(step_tif[pr, pc]) - utci_ref) < 1e-5
        max_pt = max(max_pt, utci_ref)
    dmax_tif, _ = las_geotiff(Path(str(data_post["geotiff"]["utci_dygn_max_c"])))
    assert abs(float(dmax_tif[pr, pc]) - max_pt) < 1e-5

    # Direkt float64-paritet (< 1e-12 °C) via horisont-strömmaren + berakna_varmestress
    from webb.gyf_utci import (
        Utbredning,
        _fonster_for_mask,
        _las_horisont_rutor_for_fonster,
        _las_svf_och_skuggor_fran_horisont,
    )

    fr0, fr1, fc0, fc1 = _fonster_for_mask(geom.tomt_mask)
    utb_f = Utbredning(
        x_min=geom.geo.x_min + fc0 * geom.geo.pixelstorlek_x,
        y_min=geom.geo.y_max - fr1 * geom.geo.pixelstorlek_y,
        x_max=geom.geo.x_min + fc1 * geom.geo.pixelstorlek_x,
        y_max=geom.geo.y_max - fr0 * geom.geo.pixelstorlek_y,
    )
    h_rutor = _las_horisont_rutor_for_fonster(geom.rutor, utb_f)
    assert h_rutor is not None
    sol_steg = [
        (f"{h_kl:02d}", math.degrees(float(hojd_arr[i])), math.degrees(float(az_arr[i])) % 360.0)
        for i, h_kl in enumerate((9, 12, 15, 18))
    ]
    h_stream = _las_svf_och_skuggor_fran_horisont(
        h_rutor,
        geom.geo,
        (fr0, fr1, fc0, fc1),
        sol_steg=sol_steg,
        begart_k=None,
    )
    assert h_stream is not None
    _, svf_stream, sk_stream, _ = h_stream
    res_stream = berakna_varmestress(
        svf=float(svf_stream[pr, pc]),
        skuggmask=float(sk_stream["15"][pr, pc]),
        solhojd_rad=max(0.0, float(hojd_arr[2])),
        sol_direkt_w_m2=650.0,
        sol_diffus_w_m2=130.0,
        t_luft_c=24.0,
        relativ_fuktighet_pct=45.0,
        vind_10m_m_s=2.0,
        trad_mask=trad_pt,
        tillat_utci_extrapolering=False,
    )
    az_15 = math.degrees(float(az_arr[2])) % 360.0
    pos_15 = (az_15 / 360.0) * k_ref
    i0_15 = int(math.floor(pos_15)) % k_ref
    i1_15 = (i0_15 + 1) % k_ref
    w_15 = pos_15 - math.floor(pos_15)
    h_sol_15 = (1.0 - w_15) * h_pt[i0_15] + w_15 * h_pt[i1_15]
    res_ref_15 = berakna_varmestress(
        svf=svf_pt,
        skuggmask=1.0 if float(hojd_arr[2]) > h_sol_15 else 0.0,
        solhojd_rad=max(0.0, float(hojd_arr[2])),
        sol_direkt_w_m2=650.0,
        sol_diffus_w_m2=130.0,
        t_luft_c=24.0,
        relativ_fuktighet_pct=45.0,
        vind_10m_m_s=2.0,
        trad_mask=trad_pt,
        tillat_utci_extrapolering=False,
    )
    assert abs(float(res_stream.utci.utci_c) - float(res_ref_15.utci.utci_c)) < 1e-12

    # 3. Bröde out-of-range (vind < 0.5 m/s) flaggas 100 % utan tyst klippning
    st_oob, data_oob = _get_json(
        app,
        "/api/analys/varmestress?omrade_id=demokvarteret&vind_10m_m_s=0.2",
    )
    assert st_oob == 200
    assert data_oob["utanfor_giltighetsomrade_pct"] == 100.0
    assert data_oob["utci_medel_c"] is None

    # 4. Korrupt horisont.npz ska ge explicit 400-fel (aldrig tyst fallback)
    (ruta / HORISONT_PROFIL_FIL).write_bytes(b"inte-en-zipfil")
    st_bad, bad_json = _get_json(
        app,
        "/api/analys/varmestress?omrade_id=demokvarteret&forval=sommardag_dygnsprofil",
    )
    assert st_bad == 400
    assert "fel" in bad_json


def _bygg_s3_k46_projekt_med_horisont(
    rot: Path,
    *,
    storlek: int = 24,
    upplosning_m: float = 1.0,
    dagsljus_cell_m: float = 1.0,
    k_hor: int = 180,
) -> tuple[Any, str, Path]:
    """Skapar en äkta S3-läges K46-geografi (`lagring: 's3'`) och projekt med `_s3_vy/horisont`."""
    from gemensamt.objektlagring import LokalLagring
    from geografi.rutindex import ar_s3_geografi
    from geografi.stadsbatch import Ruta as BatchRuta
    from geografi.stadsbatch import StadsbatchKonfig, kor_stadsbatch
    from kommuner.konfig import las_kommun
    from kommuner.projekt import skapa_projekt
    from kommuner.skapa import skriv_omrade_gpkg
    from webb.api import FlodenApiApp

    repo_rot = Path(__file__).resolve().parents[2]
    x0, y0 = 674000.0, 6580000.0
    sida_m = storlek * upplosning_m
    omr_fil = skriv_omrade_gpkg((x0, y0, x0 + sida_m, y0 + sida_m), rot / "omrade.gpkg")

    terr = np.full((storlek, storlek), 10.0, dtype=np.float32)
    slag = np.full((storlek, storlek), 1, dtype=np.uint8)
    slag[2:5, 2:5] = 8  # vattenyta (markslag == 8)

    def _bygg_ruta(ruta_arg: BatchRuta, mal: Path, *, tvinga_omrakning: bool = False) -> Path:
        del tvinga_omrakning
        return skriv_syntetisk_k1_v2_ruta(
            mal,
            storlek=storlek,
            upplosning_m=upplosning_m,
            origo_x=ruta_arg.e_min_m,
            origo_y=ruta_arg.n_min_m,
            terrang_z=terr,
            markslag=slag,
            byggnader=[],
        )

    lagring = LokalLagring(rot / "s3_bucket")
    geo_rot = rot / "geo"
    res_batch = kor_stadsbatch(
        StadsbatchKonfig(
            kommun_id="goteborg",
            geografi_id="goteborg-s3-utci",
            version="v6",
            geo_rot=geo_rot,
            enhet="cpu",
            rutstorlek_m=sida_m,
            upplosning_m=upplosning_m,
            azimutriktningar=k_hor,
            hojd_max_m=30.0,
            h_min_grader=1.0,
            dagsljus_cell_m=dagsljus_cell_m,
            omrade_fil=omr_fil,
            kommun_rot=repo_rot,
        ),
        objektlagring=lagring,
        k1_rutbyggare=_bygg_ruta,
        skriv=lambda _: None,
    )
    assert res_batch.horisont_byggda >= 1

    # Verifiera att manifestet är S3-läge utan sha256 på lager.horisont (som goteborg-centrum@v6)
    mf = geo_rot / "goteborg-s3-utci" / "v6" / "manifest.json"
    m_dok = json.loads(mf.read_text(encoding="utf-8"))
    assert ar_s3_geografi(m_dok) is True
    assert "sha256" not in (m_dok.get("lager") or {}).get("horisont", {})

    konfig = rot / "config.toml"
    konfig.write_text(
        '[webb]\nfragemappar = ["fragor"]\ncachemapp = "cache"\nkorningsmapp = "korningar"\n',
        encoding="utf-8",
    )
    kommun = las_kommun("goteborg", rot=repo_rot)
    proj_rot = rot / "projekt"
    res_proj = skapa_projekt(
        kommun,
        ref="goteborg-s3-utci@v6",
        avgransning=(
            x0 + upplosning_m,
            y0 + upplosning_m,
            x0 + sida_m - upplosning_m,
            y0 + sida_m - upplosning_m,
        ),
        namn="S3 UTCI Test",
        konto_id=None,
        geo_rot=geo_rot,
        projektrot=proj_rot,
        konfig={},
        konfig_fil=konfig,
        skriv=lambda _: None,
        lagring=lagring,
        cache_rot=rot / "s3_cache",
    )
    proj_slug = res_proj.projekt_id

    (rot / "tom-testsvit").mkdir(exist_ok=True)
    app = FlodenApiApp(
        testsvit_rot=rot / "tom-testsvit",
        konfig_fil=konfig,
        geomapp=geo_rot,
        projektmapp=proj_rot,
        kartverktygsmapp=rot / "kartverktyg",
    )
    app.kartverktyg.lagring = lagring
    app.kartverktyg.cache_rot = rot / "s3_cache"
    return app, proj_slug, res_proj.mapp


def test_f6_s3_k46_horisont_discovery_och_paritet(tmp_path: Path) -> None:
    """S3-stadsgeografi (`lagring: 's3'`, `_s3_vy/horisont`) använder `horisont.npz` K=180."""
    from webb.gyf_utci import (
        Utbredning,
        _las_horisont_rutor_for_fonster,
        kor_varmestress_analys,
    )

    app, slug, pm = _bygg_s3_k46_projekt_med_horisont(
        tmp_path, storlek=20, upplosning_m=1.0, dagsljus_cell_m=1.0, k_hor=180
    )
    assert (pm / "_s3_vy" / "horisont").is_dir()

    # Direkt kontroll av _las_horisont_rutor_for_fonster utan horisont_dir (_s3_vy/k1 -> horisont)
    (k1_ruta,) = sorted((pm / "_s3_vy" / "k1").glob("mm_*"))
    h_rutor = _las_horisont_rutor_for_fonster(
        (k1_ruta,),
        Utbredning(x_min=674002.0, y_min=6580002.0, x_max=674018.0, y_max=6580018.0),
        horisont_dir=None,
    )
    assert h_rutor is not None and len(h_rutor) == 1
    assert h_rutor[0].npz_fil.parent.parent.name == "horisont"

    res = kor_varmestress_analys(
        app.kartverktyg,
        app.projekt,
        {"omrade_id": slug, "forval": "sommardag_dygnsprofil"},
        lager_cache=app._varmestress_lager,
        spara=False,
    )
    assert res["horisont_kalla"] == "horisont.npz"
    assert res["parametrar"]["antal_riktningar"] == 180

    # Paritet < 1e-12 °C mot fristående berakna_varmestress (platt öppen mark => h=0, svf=1)
    steg_15 = next(s for s in res["dygnsprofil"]["steg"] if s["timme"] == 15)
    sol_h_rad = math.radians(float(steg_15["solhojd_grad"]))
    # Läs direkt från GeoTIFF/minne via res["geotiff"]["utci_15_c_url"] och jämför dygnsmax/medel
    ut_st, _, ut_bytes = app.hantera_forfragan("GET", str(res["geotiff"]["utci_15_c_url"]), b"")
    assert ut_st == 200
    with rasterio.MemoryFile(ut_bytes) as mem, mem.open() as ds:
        arr_15 = ds.read(1)
        assert arr_15.shape == (18, 18)
        # Vattenmask (global [2:5, 2:5] -> fönster [1:4, 1:4]) ska vara NaN
        assert np.all(np.isnan(arr_15[1:4, 1:4]))

    # Exakt float64-paritet vid platt mark (h=0 => svf=1.0, skuggmask=1.0)
    from dagsljus.horisont import las_horisont_profil

    h_kub, _ = las_horisont_profil(h_rutor[0].npz_fil)
    assert h_kub.shape == (180, 20, 20)
    pr_g, pc_g = 10, 10
    h_pt = h_kub[:, pr_g, pc_g].astype(np.float64)
    svf_pt = float(1.0 - np.mean(np.sin(h_pt) ** 2))
    e_c = 674010.0
    n_c = 6580010.0
    lat_c, lon_c = lat_lon_fran_3011(e_c, n_c)
    tid_15 = np.array(["2026-07-21T13:00:00"], dtype="datetime64[s]")
    hojd_15, az_15 = solposition(tid_15, lat_c, lon_c)
    pos = ((math.degrees(float(az_15[0])) % 360.0) / 360.0) * 180
    i0 = int(math.floor(pos)) % 180
    i1 = (i0 + 1) % 180
    w = pos - math.floor(pos)
    h_sol = (1.0 - w) * h_pt[i0] + w * h_pt[i1]
    ref_15 = berakna_varmestress(
        svf=svf_pt,
        skuggmask=1.0 if float(hojd_15[0]) > h_sol else 0.0,
        solhojd_rad=max(0.0, float(hojd_15[0])),
        sol_direkt_w_m2=650.0,
        sol_diffus_w_m2=130.0,
        t_luft_c=24.0,
        relativ_fuktighet_pct=45.0,
        vind_10m_m_s=2.0,
        trad_mask=False,
        tillat_utci_extrapolering=False,
    )
    utci_15_medel = float(res["dygnsprofil"]["steg"][2]["utci_medel_c"])
    assert abs(utci_15_medel - float(ref_15.utci.utci_c)) < 1e-12
    assert sol_h_rad > 0.0


def test_f6_multiresolution_horisont_1m_med_05m_k1_terrang(tmp_path: Path) -> None:
    """Grövre `1.0 m` `horisont.npz` + `0.5 m` K1 `terrang.tif` ger giltig UTCI utan HTTP 400."""
    from webb.gyf_utci import kor_varmestress_analys

    # 40×40 vid 0.5 m = 20×20 m; horisont förberäknas vid 1.0 m => 20×20 i horisont.npz
    app, slug, pm = _bygg_s3_k46_projekt_med_horisont(
        tmp_path, storlek=40, upplosning_m=0.5, dagsljus_cell_m=1.0, k_hor=180
    )
    res = kor_varmestress_analys(
        app.kartverktyg,
        app.projekt,
        {"omrade_id": slug, "forval": "sommardag_dygnsprofil"},
        lager_cache=app._varmestress_lager,
        spara=False,
    )
    assert res["horisont_kalla"] == "horisont.npz"
    assert res["parametrar"]["antal_riktningar"] == 180
    assert res["geometri"]["cellstorlek_m"] == 0.5
    assert res["utci_medel_c"] is not None and math.isfinite(float(res["utci_medel_c"]))

    # Ta bort horisont.json så att endast horisont_meta.json finns kvar — ska fortfarande fungera
    for hj in (pm / "_s3_vy" / "horisont").rglob("horisont.json"):
        hj.unlink()
    res_meta_only = kor_varmestress_analys(
        app.kartverktyg,
        app.projekt,
        {"omrade_id": slug, "forval": "sommardag_dygnsprofil"},
        lager_cache=app._varmestress_lager,
        spara=False,
    )
    assert res_meta_only["horisont_kalla"] == "horisont.npz"
    assert abs(float(res_meta_only["utci_medel_c"]) - float(res["utci_medel_c"])) < 1e-12


def test_f6_k9_efter_scenario_med_horisont_k180(tmp_path: Path) -> None:
    """K9 `efter`-scenario (ny byggnad) med `K=180` `horisont.npz` uppdaterar SVF och UTCI rent."""
    from webb.gyf_utci import kor_varmestress_analys

    bygg_andring = [
        {
            "typ": "byggnad_ny",
            "andring_id": "nytt_torn_k9",
            "geometri": {
                "type": "Polygon",
                "coordinates": [
                    [
                        [674010.0, 6580008.0],
                        [674016.0, 6580008.0],
                        [674016.0, 6580014.0],
                        [674010.0, 6580014.0],
                        [674010.0, 6580008.0],
                    ]
                ],
            },
            "egenskaper": {"hojd_m": 20.0},
        }
    ]

    # 1. Samma upplösning (1.0 m + 1.0 m): inkrementell horisontuppdatering
    app_1m, slug_1m, _ = _bygg_s3_k46_projekt_med_horisont(
        tmp_path / "lika", storlek=25, upplosning_m=1.0, dagsljus_cell_m=1.0, k_hor=180
    )
    res_1m = kor_varmestress_analys(
        app_1m.kartverktyg,
        app_1m.projekt,
        {
            "omrade_id": slug_1m,
            "forval": "sommardag_dygnsprofil",
            "andringar": bygg_andring,
        },
        lager_cache=app_1m._varmestress_lager,
        spara=False,
    )
    assert res_1m["horisont_kalla"] == "horisont.npz"
    assert res_1m["efter"] is not None and res_1m["jamforelse"] is not None
    assert res_1m["geometri"]["svf_medel_efter"] < res_1m["geometri"]["svf_medel_fore"]
    assert res_1m["lager"]["utci_c_efter"] is not None
    assert res_1m["lager"]["utci_c_skillnad"] is not None
    dygn_1m = res_1m["dygnsprofil"]
    assert dygn_1m is not None
    for st in dygn_1m["steg"]:
        assert st["lager_fore"]["typ"] == "bas"
        assert st["lager"]["typ"] == "scenario"
        assert st["lager_fore"]["id"] != st["lager"]["id"]
        assert st["png_fore"] != st["png"]
        assert st["geotiff_fore_url"] != st["geotiff_url"]
        assert f"utci_{st['timme']:02d}_c_fore_url" in res_1m["geotiff"]
    dmax_1m = dygn_1m["utci_dygn_max_c"]
    assert dmax_1m["lager_fore"]["typ"] == "bas"
    assert dmax_1m["lager"]["typ"] == "scenario"
    assert dmax_1m["lager_fore"]["id"] != dmax_1m["lager"]["id"]
    assert dmax_1m["geotiff_fore_url"] != dmax_1m["geotiff_url"]

    # 2. Olika upplösning (0.5 m K1 + 1.0 m horisont.npz): ren fallback för efter utan krasch
    app_mix, slug_mix, _ = _bygg_s3_k46_projekt_med_horisont(
        tmp_path / "olika", storlek=50, upplosning_m=0.5, dagsljus_cell_m=1.0, k_hor=180
    )
    res_mix = kor_varmestress_analys(
        app_mix.kartverktyg,
        app_mix.projekt,
        {
            "omrade_id": slug_mix,
            "forval": "sommardag_dygnsprofil",
            "andringar": bygg_andring,
        },
        lager_cache=app_mix._varmestress_lager,
        spara=False,
    )
    assert res_mix["horisont_kalla"] == "horisont.npz"
    assert res_mix["efter"] is not None and res_mix["jamforelse"] is not None
    assert res_mix["geometri"]["svf_medel_efter"] < res_mix["geometri"]["svf_medel_fore"]


def test_f6_cx23_500_och_600_k180_dygnsprofil_under_5s(tmp_path: Path) -> None:
    """Verifierar att 500×500 och 600×600 `K=180` dygnsprofil klarar CX23 `< 5.0 s` väggtid."""
    import os
    import time

    from geografi.modell import KONTRAKT_GEOGRAFI, lager_mapp, lagra, skriv_manifest
    from webb.api import FlodenApiApp
    from webb.gyf_utci import kor_varmestress_analys
    from webb.projektkalla import KONTRAKT_PROJEKT

    for n in (500, 600):
        rot = tmp_path / f"cx23_{n}"
        rot.mkdir(parents=True, exist_ok=True)
        x0, y0 = 674000.0, 6580000.0
        ruta_id = f"mm_{int(x0)}_{int(y0)}"
        terr = np.full((n, n), 10.0, dtype=np.float32)
        slag = np.full((n, n), 1, dtype=np.uint8)
        slag[10:30, 10:30] = 8

        k1_bygge = rot / "k1_bygge"
        skriv_syntetisk_k1_v2_ruta(
            mapp=k1_bygge / ruta_id,
            storlek=n,
            upplosning_m=1.0,
            origo_x=x0,
            origo_y=y0,
            terrang_z=terr,
            markslag=slag,
            byggnader=[],
        )
        geo_rot = rot / "geo"
        geo_rot.mkdir(parents=True, exist_ok=True)
        k1_lager = lagra(geo_rot, k1_bygge)

        hor_bygge = rot / "hor_bygge"
        hor_ruta = hor_bygge / ruta_id
        h_kub = np.full((180, n, n), 0.1, dtype=np.float32)
        skriv_horisont_profil(hor_ruta / HORISONT_PROFIL_FIL, h_kub)
        del h_kub
        (hor_ruta / "horisont.json").write_text(
            json.dumps(
                {
                    "form": ["riktning", "rad", "kolumn"],
                    "form_dimensioner": [180, n, n],
                    "cellstorlek_m": 1.0,
                    "x_min_m": x0,
                    "y_max_m": y0 + n * 1.0,
                }
            ),
            encoding="utf-8",
        )
        hor_lager = lagra(geo_rot, hor_bygge)
        _, manifest_sha = skriv_manifest(
            geo_rot,
            {
                "kontrakt": KONTRAKT_GEOGRAFI,
                "id": f"cx23-geo-{n}",
                "version": "v1",
                "kommun": "goteborg",
                "karna_3011": [x0, y0, x0 + n, y0 + n],
                "gransen_3011": [x0, y0, x0 + n, y0 + n],
                "lager": {
                    "k1_rutnat": {"sha256": k1_lager.sha256},
                    "horisont": {"sha256": hor_lager.sha256},
                },
                "kallor": {
                    "hojd": {"licens": "CC0-1.0", "kalla": "Bench"},
                    "byggnader": {"licens": "CC0-1.0", "kalla": "Bench"},
                },
                "oppen_for_mcp": True,
            },
        )

        pm = rot / "projekt" / f"cx23-{n}"
        pm.mkdir(parents=True, exist_ok=True)
        (pm / "oppenhet.toml").write_text(
            'kontrakt = "floden-oppenhet/v1"\noppen = true\nlicens = "CC0-1.0"\n',
            encoding="utf-8",
        )
        (pm / "projekt.json").write_text(
            json.dumps(
                {
                    "kontrakt": KONTRAKT_PROJEKT,
                    "projekt_id": f"cx23-{n}",
                    "namn": f"CX23 {n}",
                    "kommun": "goteborg",
                    "geografi": f"cx23-geo-{n}@v1",
                    "geografi_manifest_sha256": manifest_sha,
                    "avgransning_3011": [x0, y0, x0 + n, y0 + n],
                }
            ),
            encoding="utf-8",
        )
        fdir = pm / "fragor"
        fdir.mkdir(parents=True, exist_ok=True)
        k1_rel = os.path.relpath(lager_mapp(geo_rot, k1_lager.sha256), fdir)
        (fdir / "skyfall.toml").write_text(
            f'kontrakt = "K20/v1"\nfraga_id = "cx23-{n}-skyfall"\nbeskrivning = "bench"\n\n'
            f'[scenarier.bas]\nbas = "{k1_rel}"\n\n'
            f'[[analyser]]\nid = "skyfall"\nlosare = "vatten.statisk_fyllning"\n'
            f"parametrar = {{ regn_mm = 50.0 }}\n",
            encoding="utf-8",
        )
        konfig = rot / "config.toml"
        konfig.write_text(
            '[webb]\nfragemappar = ["fragor"]\ncachemapp = "cache"\nkorningsmapp = "korningar"\n',
            encoding="utf-8",
        )
        (rot / "tom-testsvit").mkdir(exist_ok=True)
        app = FlodenApiApp(
            testsvit_rot=rot / "tom-testsvit",
            konfig_fil=konfig,
            geomapp=geo_rot,
            projektmapp=rot / "projekt",
            kartverktygsmapp=rot / "kartverktyg",
        )

        t0 = time.perf_counter()
        res = kor_varmestress_analys(
            app.kartverktyg,
            app.projekt,
            {"omrade_id": f"cx23-{n}", "forval": "sommardag_dygnsprofil"},
            lager_cache=app._varmestress_lager,
            spara=False,
        )
        elapsed_s = time.perf_counter() - t0
        assert res["horisont_kalla"] == "horisont.npz"
        assert res["parametrar"]["antal_riktningar"] == 180
        assert elapsed_s < 5.0, f"{n}×{n} tog {elapsed_s:.3f} s (>= 5.0 s)"


def test_f6_horisont_meta_fil_path_traversal_ger_400(tmp_path: Path) -> None:
    """Path traversal i `horisont_meta.json` (`meta_ruta["fil"]`) ska ge HTTP 400, inte 200."""
    import pytest

    from dagsljus.horisont import HORISONT_META_FIL
    from webb.fel import FlodenWebbFel
    from webb.gyf_utci import Utbredning, _las_horisont_rutor_for_fonster

    # 1. Direkt kontroll via _las_horisont_rutor_for_fonster på S3-layout (med och utan alt_npz)
    _app_s3, _slug_s3, pm = _bygg_s3_k46_projekt_med_horisont(
        tmp_path / "s3", storlek=20, upplosning_m=1.0, dagsljus_cell_m=1.0, k_hor=180
    )
    hor_dir = pm / "_s3_vy" / "horisont"
    meta_fil = hor_dir / HORISONT_META_FIL
    assert meta_fil.is_file()
    (k1_ruta,) = sorted((pm / "_s3_vy" / "k1").glob("mm_*"))
    utb = Utbredning(x_min=674002.0, y_min=6580002.0, x_max=674018.0, y_max=6580018.0)

    # Skriv en giltig npz utanför hor_dir som inte får nås via traversal
    outside_npz = tmp_path / "outside_secret.npz"
    skriv_horisont_profil(outside_npz, np.zeros((180, 20, 20), dtype=np.float32))

    # Fall A: alt_npz finns kvar, men meta_ruta["fil"] försöker traversera ut -> 400 direkt
    meta_dok = json.loads(meta_fil.read_text(encoding="utf-8"))
    meta_dok["rutor"][k1_ruta.name]["fil"] = "../../etc/passwd"
    meta_fil.write_text(json.dumps(meta_dok), encoding="utf-8")

    with pytest.raises(FlodenWebbFel) as exc_a:
        _las_horisont_rutor_for_fonster((k1_ruta,), utb, horisont_dir=hor_dir)
    assert exc_a.value.status_kod == 400

    # Fall B: alt_npz saknas och meta_ruta["fil"] pekar mot fil utanför hor_dir -> fortfarande 400
    alt_npz = hor_dir / k1_ruta.name / HORISONT_PROFIL_FIL
    if alt_npz.is_file():
        alt_npz.unlink()
    meta_dok["rutor"][k1_ruta.name]["fil"] = "../../../../outside_secret.npz"
    meta_fil.write_text(json.dumps(meta_dok), encoding="utf-8")

    with pytest.raises(FlodenWebbFel) as exc_b:
        _las_horisont_rutor_for_fonster((k1_ruta,), utb, horisont_dir=hor_dir)
    assert exc_b.value.status_kod == 400

    # 2. HTTP-slutpunkten GET /api/analys/varmestress ska returnera HTTP 400 (inte 200)
    app_lokal, ruta_lokal = _bygg_demo_app(tmp_path / "lokal")
    with rasterio.open(ruta_lokal / "terrang.tif") as ds:
        h_l, w_l = int(ds.height), int(ds.width)
        x_min_l, y_max_l = float(ds.transform.c), float(ds.transform.f)
        cell_l = float(ds.transform.a)
    skriv_horisont_profil(
        ruta_lokal / HORISONT_PROFIL_FIL,
        np.zeros((16, h_l, w_l), dtype=np.float32),
    )
    (ruta_lokal / HORISONT_META_FIL).write_text(
        json.dumps(
            {
                "x_min_m": x_min_l,
                "y_max_m": y_max_l,
                "cellstorlek_m": cell_l,
                "rader": h_l,
                "kolumner": w_l,
                "rutor": {ruta_lokal.name: {"fil": "../../etc/passwd"}},
            }
        ),
        encoding="utf-8",
    )
    st_api, bad_api = _get_json(
        app_lokal,
        "/api/analys/varmestress?omrade_id=demokvarteret&forval=sommardag_dygnsprofil",
    )
    assert st_api == 400
    assert "fel" in bad_api


def test_f6_k9_efter_pa_plats_och_remsa_exakt_paritet(tmp_path: Path) -> None:
    """Inkrementell K9 `efter` på plats + remsa matchar full `horisont_ruta_iter`-omräkning."""
    from markmodell.hinder_oppningar import VATTEN
    from webb.gyf_utci import (
        TRAD_HOJD_GRANS_M,
        _brann_byggnader_mask,
        _fonster_for_mask,
        _ladda_projekt_geometri,
        _tillampa_scenario_i_minnet,
        kor_varmestress_analys,
    )

    app, slug, _ = _bygg_s3_k46_projekt_med_horisont(
        tmp_path, storlek=30, upplosning_m=1.0, dagsljus_cell_m=1.0, k_hor=180
    )
    bygg_andring = [
        {
            "typ": "byggnad_ny",
            "andring_id": "torn_paritet",
            "geometri": {
                "type": "Polygon",
                "coordinates": [
                    [
                        [674012.0, 6580010.0],
                        [674018.0, 6580010.0],
                        [674018.0, 6580016.0],
                        [674012.0, 6580016.0],
                        [674012.0, 6580010.0],
                    ]
                ],
            },
            "egenskaper": {"hojd_m": 22.0},
        }
    ]
    res_efter = kor_varmestress_analys(
        app.kartverktyg,
        app.projekt,
        {
            "omrade_id": slug,
            "forval": "sommardag_dygnsprofil",
            "andringar": bygg_andring,
        },
        lager_cache=app._varmestress_lager,
        spara=False,
    )
    assert res_efter["horisont_kalla"] == "horisont.npz"
    assert res_efter["parametrar"]["antal_riktningar"] == 180

    # Oberoende full omräkning av efter-DSM via horisont_ruta_iter
    geom = _ladda_projekt_geometri(app.kartverktyg, app.projekt, slug, krav_v2_terrang=True)
    st_efter = _tillampa_scenario_i_minnet(geom, bygg_andring, "ritat")
    dsm_e, _ = _brann_byggnader_mask(st_efter.terrang_m, geom.geo, st_efter.byggnader)
    falt_e = Hojdfalt(
        z_m=np.asarray(dsm_e, dtype=np.float64),
        cell_m=float(geom.geo.pixelstorlek_x),
        x_min_m=float(geom.geo.x_min),
        y_max_m=float(geom.geo.y_max),
    )
    max_avst_e = min(
        200.0,
        float(math.hypot(falt_e.bredd * falt_e.cell_m, falt_e.hojd * falt_e.cell_m)),
    )
    h_ref_kub = np.empty((180, falt_e.hojd, falt_e.bredd), dtype=np.float32)
    for k, _, h_rad, _ in horisont_ruta_iter(falt_e, 180, max_avst_e):
        h_ref_kub[k] = h_rad

    # Välj en fri markcell inne i projektfönstret (t.ex. pr=4, pc=14 norr om tornet)
    er0, er1, ec0, ec1 = _fonster_for_mask(geom.tomt_mask)
    tomt_win = geom.tomt_mask[er0:er1, ec0:ec1]
    bygg_e_win = st_efter.bygg_mask[er0:er1, ec0:ec1]
    trad_e_win = st_efter.vegetation_m[er0:er1, ec0:ec1] >= TRAD_HOJD_GRANS_M
    vatten_e_win = st_efter.markslag[er0:er1, ec0:ec1] == VATTEN
    aktiv_e = tomt_win & (~bygg_e_win) & (~vatten_e_win)
    pr, pc = 4, 14
    gr, gc = er0 + pr, ec0 + pc
    assert bool(aktiv_e[pr, pc])

    h_pt = h_ref_kub[:, gr, gc].astype(np.float64)
    svf_pt = float(1.0 - np.mean(np.sin(h_pt) ** 2))
    e_c = geom.geo.x_min + 0.5 * geom.geo.pixelstorlek_x * (ec0 + ec1)
    n_c = geom.geo.y_max - 0.5 * geom.geo.pixelstorlek_y * (er0 + er1)
    lat_c, lon_c = lat_lon_fran_3011(e_c, n_c)
    tid_utc = np.array(
        [f"2026-07-21T{h - 2:02d}:00:00" for h in (9, 12, 15, 18)],
        dtype="datetime64[s]",
    )
    hojd_arr, az_arr = solposition(tid_utc, lat_c, lon_c)
    az_12 = math.degrees(float(az_arr[1])) % 360.0
    pos_12 = (az_12 / 360.0) * 180
    i0 = int(math.floor(pos_12)) % 180
    i1 = (i0 + 1) % 180
    w = pos_12 - math.floor(pos_12)
    h_sol_12 = (1.0 - w) * h_pt[i0] + w * h_pt[i1]
    ref_12 = berakna_varmestress(
        svf=svf_pt,
        skuggmask=1.0 if float(hojd_arr[1]) > h_sol_12 else 0.0,
        solhojd_rad=max(0.0, float(hojd_arr[1])),
        sol_direkt_w_m2=650.0,
        sol_diffus_w_m2=130.0,
        t_luft_c=24.0,
        relativ_fuktighet_pct=45.0,
        vind_10m_m_s=2.0,
        trad_mask=bool(trad_e_win[pr, pc]),
        tillat_utci_extrapolering=False,
    )
    utci_12_url = str(res_efter["geotiff"]["utci_12_c_url"])
    st_12, _, bytes_12 = app.hantera_forfragan("GET", utci_12_url, b"")
    assert st_12 == 200
    with rasterio.MemoryFile(bytes_12) as mem_12, mem_12.open() as ds_12:
        arr_12 = ds_12.read(1)
        assert abs(float(arr_12[pr, pc]) - float(ref_12.utci.utci_c)) < 1e-5

    # Jämför direkt mot svf_medel_efter och utci_medel_c kl 12 (< 1e-12 °C) över aktiva celler
    h_win_ref = h_ref_kub[:, er0:er1, ec0:ec1].astype(np.float64)
    svf_win_ref = 1.0 - np.mean(np.sin(h_win_ref) ** 2, axis=0)
    svf_medel_ref = float(np.mean(svf_win_ref[aktiv_e]))
    assert abs(float(res_efter["geometri"]["svf_medel_efter"]) - svf_medel_ref) < 1e-12

    h0_12 = h_win_ref[i0]
    h1_12 = h_win_ref[i1]
    sk_win_12 = np.where(float(hojd_arr[1]) > ((1.0 - w) * h0_12 + w * h1_12), 1.0, 0.0)
    res_win_12 = berakna_varmestress(
        svf=np.where(aktiv_e, svf_win_ref, np.nan),
        skuggmask=np.where(aktiv_e, sk_win_12, np.nan),
        solhojd_rad=max(0.0, float(hojd_arr[1])),
        sol_direkt_w_m2=650.0,
        sol_diffus_w_m2=130.0,
        t_luft_c=24.0,
        relativ_fuktighet_pct=45.0,
        vind_10m_m_s=2.0,
        trad_mask=trad_e_win & aktiv_e,
        tillat_utci_extrapolering=False,
    )
    utci_12_medel_ref = float(np.nanmean(res_win_12.utci.utci_c))
    utci_12_medel_akt = float(res_efter["dygnsprofil"]["steg"][1]["utci_medel_c"])
    assert abs(utci_12_medel_akt - utci_12_medel_ref) < 1e-12


def test_f6_cx23_500_och_600_k9_efter_k180_dygnsprofil_under_5s(tmp_path: Path) -> None:
    """Verifierar att 500×500 och 600×600 K9 `efter` med `K=180` `horisont.npz` klarar `< 5.0 s`."""
    import os
    import time

    from geografi.modell import KONTRAKT_GEOGRAFI, lager_mapp, lagra, skriv_manifest
    from webb.api import FlodenApiApp
    from webb.gyf_utci import kor_varmestress_analys
    from webb.projektkalla import KONTRAKT_PROJEKT

    for n in (500, 600):
        rot = tmp_path / f"cx23_k9_{n}"
        rot.mkdir(parents=True, exist_ok=True)
        x0, y0 = 674000.0, 6580000.0
        ruta_id = f"mm_{int(x0)}_{int(y0)}"
        terr = np.full((n, n), 10.0, dtype=np.float32)
        slag = np.full((n, n), 1, dtype=np.uint8)
        slag[10:30, 10:30] = 8

        k1_bygge = rot / "k1_bygge"
        skriv_syntetisk_k1_v2_ruta(
            mapp=k1_bygge / ruta_id,
            storlek=n,
            upplosning_m=1.0,
            origo_x=x0,
            origo_y=y0,
            terrang_z=terr,
            markslag=slag,
            byggnader=[],
        )
        geo_rot = rot / "geo"
        geo_rot.mkdir(parents=True, exist_ok=True)
        k1_lager = lagra(geo_rot, k1_bygge)

        hor_bygge = rot / "hor_bygge"
        hor_ruta = hor_bygge / ruta_id
        h_kub = np.zeros((180, n, n), dtype=np.float32)
        skriv_horisont_profil(hor_ruta / HORISONT_PROFIL_FIL, h_kub)
        del h_kub
        (hor_ruta / "horisont.json").write_text(
            json.dumps(
                {
                    "form": ["riktning", "rad", "kolumn"],
                    "form_dimensioner": [180, n, n],
                    "cellstorlek_m": 1.0,
                    "x_min_m": x0,
                    "y_max_m": y0 + n * 1.0,
                }
            ),
            encoding="utf-8",
        )
        hor_lager = lagra(geo_rot, hor_bygge)
        _, manifest_sha = skriv_manifest(
            geo_rot,
            {
                "kontrakt": KONTRAKT_GEOGRAFI,
                "id": f"cx23-k9-geo-{n}",
                "version": "v1",
                "kommun": "goteborg",
                "karna_3011": [x0, y0, x0 + n, y0 + n],
                "gransen_3011": [x0, y0, x0 + n, y0 + n],
                "lager": {
                    "k1_rutnat": {"sha256": k1_lager.sha256},
                    "horisont": {"sha256": hor_lager.sha256},
                },
                "kallor": {
                    "hojd": {"licens": "CC0-1.0", "kalla": "Bench"},
                    "byggnader": {"licens": "CC0-1.0", "kalla": "Bench"},
                },
                "oppen_for_mcp": True,
            },
        )

        pm = rot / "projekt" / f"cx23-k9-{n}"
        pm.mkdir(parents=True, exist_ok=True)
        (pm / "oppenhet.toml").write_text(
            'kontrakt = "floden-oppenhet/v1"\noppen = true\nlicens = "CC0-1.0"\n',
            encoding="utf-8",
        )
        (pm / "projekt.json").write_text(
            json.dumps(
                {
                    "kontrakt": KONTRAKT_PROJEKT,
                    "projekt_id": f"cx23-k9-{n}",
                    "namn": f"CX23 K9 {n}",
                    "kommun": "goteborg",
                    "geografi": f"cx23-k9-geo-{n}@v1",
                    "geografi_manifest_sha256": manifest_sha,
                    "avgransning_3011": [x0, y0, x0 + n, y0 + n],
                }
            ),
            encoding="utf-8",
        )
        fdir = pm / "fragor"
        fdir.mkdir(parents=True, exist_ok=True)
        k1_rel = os.path.relpath(lager_mapp(geo_rot, k1_lager.sha256), fdir)
        (fdir / "skyfall.toml").write_text(
            f'kontrakt = "K20/v1"\nfraga_id = "cx23-k9-{n}-skyfall"\nbeskrivning = "bench"\n\n'
            f'[scenarier.bas]\nbas = "{k1_rel}"\n\n'
            f'[[analyser]]\nid = "skyfall"\nlosare = "vatten.statisk_fyllning"\n'
            f"parametrar = {{ regn_mm = 50.0 }}\n",
            encoding="utf-8",
        )
        konfig = rot / "config.toml"
        konfig.write_text(
            '[webb]\nfragemappar = ["fragor"]\ncachemapp = "cache"\nkorningsmapp = "korningar"\n',
            encoding="utf-8",
        )
        (rot / "tom-testsvit").mkdir(exist_ok=True)
        app = FlodenApiApp(
            testsvit_rot=rot / "tom-testsvit",
            konfig_fil=konfig,
            geomapp=geo_rot,
            projektmapp=rot / "projekt",
            kartverktygsmapp=rot / "kartverktyg",
        )

        bygg_andring = [
            {
                "typ": "byggnad_ny",
                "andring_id": "nytt_torn_cx23",
                "geometri": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [x0 + 200.0, y0 + 200.0],
                            [x0 + 220.0, y0 + 200.0],
                            [x0 + 220.0, y0 + 220.0],
                            [x0 + 200.0, y0 + 220.0],
                            [x0 + 200.0, y0 + 200.0],
                        ]
                    ],
                },
                "egenskaper": {"hojd_m": 30.0},
            }
        ]
        t0 = time.perf_counter()
        res = kor_varmestress_analys(
            app.kartverktyg,
            app.projekt,
            {
                "omrade_id": f"cx23-k9-{n}",
                "forval": "sommardag_dygnsprofil",
                "andringar": bygg_andring,
            },
            lager_cache=app._varmestress_lager,
            spara=False,
        )
        elapsed_s = time.perf_counter() - t0
        assert res["horisont_kalla"] == "horisont.npz"
        assert res["parametrar"]["antal_riktningar"] == 180
        assert res["geometri"]["svf_medel_efter"] < res["geometri"]["svf_medel_fore"]
        assert float(res["jamforelse"]["delta_utci_min_c"]) < -1.0
        assert res["lager"]["utci_c_efter"] is not None
        assert res["lager"]["utci_c_skillnad"] is not None
        tidsfaktor = max(1.0, float(os.environ.get("FLODEN_TIDSFAKTOR", "1.0")))
        grans_s = 5.0 * tidsfaktor
        assert elapsed_s < grans_s, f"{n}×{n} K9 efter tog {elapsed_s:.3f} s (>= {grans_s:.1f} s)"
