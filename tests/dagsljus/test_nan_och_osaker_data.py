# ruff: noqa: E501
"""Tester för icke-kraschande partiella NaN, horisont-genväg och rött osäkerhetsraster (Joels #3)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from dagsljus.exempelkvarter import bygg_ruta, rektangel
from dagsljus.ruta import RutaFel, bygg_mosaik
from geografi.kvalitetsgrind import kontrollera_terrang_k1
from geografi.mappa import berakna_horisont_for_ruta
from karna.analyslosare import LosarFel
from karna.korplan import kor_utredning
from karna.resultatcache import ResultatCache
from karna.utredning import fraga_fran_dict
from markmodell.hinder_oppningar import BYGGNAD, HARDGJORT
from testsvit.k1_io import las_geotiff, skriv_geotiff
from webb.fragor import FragaTjanst
from webb.resultatlager import SKALA_FOR_ROLL, mark_osaker_data_mosaik, rita_bild, teckenforklaring

REPO = Path(__file__).resolve().parents[2]
PAR = {"hojd_max_m": 10.0, "h_min_grader": 20.0, "azimutriktningar": 16}


def _fraga(bas: Path, analyser: list[dict[str, Any]], extra: dict[str, Any] | None = None) -> Any:
    return fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "nan-osaker-test",
            "scenarier": {"s": {"bas": str(bas)}, **(extra or {})},
            "analyser": analyser,
        },
        REPO,
    )


def test_partiell_nan_i_egen_och_granne_kraschar_inte_och_gissar_aldrig_hojd(tmp_path: Path) -> None:
    """Delvis NaN i egen ruta + grannbuffert kraschar inte, lämnar strikt NaN i utdata och skriver osaker_data.tif."""
    bas = tmp_path / "bas"
    # Två rutor 60×60 m, radie = 10 / tan(20°) ≈ 27,5 m -> celler långt bort i A ska bli klass 0.
    mapp_a = bygg_ruta(bas, 150000.0, 6576000.0, 60.0, [])
    mapp_b = bygg_ruta(bas, 150060.0, 6576000.0, 60.0, [])

    # 4 NaN-celler i nordvästra hörnet av egen ruta A
    za, geo_a = las_geotiff(mapp_a / "terrang.tif")
    za[2:4, 2:4] = np.nan
    skriv_geotiff(mapp_a / "terrang.tif", za, x_min=geo_a.x_min, y_max=geo_a.y_max, pixelstorlek=1.0)

    # 9 NaN-celler nära västra kanten av grannruta B (påverkar östra kanten av A inom radie_m)
    zb, geo_b = las_geotiff(mapp_b / "terrang.tif")
    zb[50:53, 1:4] = np.nan
    skriv_geotiff(mapp_b / "terrang.tif", zb, x_min=geo_b.x_min, y_max=geo_b.y_max, pixelstorlek=1.0)

    cache = ResultatCache(tmp_path / "cache")
    ut = tmp_path / "ut"
    sol_par = {**PAR, "datum": ["2026-06-21"], "steg_min": 30}
    res = kor_utredning(
        _fraga(
            bas,
            [
                {"id": "svf", "losare": "dagsljus.svf_mark", "parametrar": PAR},
                {"id": "sol", "losare": "dagsljus.soltimmar_mark", "parametrar": sol_par},
            ],
        ),
        cache,
        ut,
    )

    for analys_id, utfil in (("svf", "svf.tif"), ("sol", "soltimmar.tif")):
        rm = ut / analys_id / "s" / "mm_150000_6576000"
        val, _ = las_geotiff(rm / utfil)
        osak, _ = las_geotiff(rm / "osaker_data.tif")
        osak_u8 = np.asarray(osak, dtype=np.uint8)

        # Strikt NaN på egna saknade celler (ingen gissad höjd!), ändliga värden i övrigt
        assert np.all(np.isnan(val[2:4, 2:4]))
        giltig_mask = np.ones_like(val, dtype=bool)
        giltig_mask[2:4, 2:4] = False
        assert np.all(np.isfinite(val[giltig_mask]))

        # Klass 2 exakt på egna NaN-celler
        assert np.all(osak_u8[2:4, 2:4] == 2)
        assert int(np.count_nonzero(osak_u8 == 2)) == 4
        # Klass 1 nära både egen NaN och grannluckan i B
        assert int(osak_u8[5, 5]) == 1
        assert int(osak_u8[51, 58]) == 1
        # Klass 0 på celler långt bort (> radie_m ≈ 27,5 m) från både (2..3, 2..3) och (50..52, 61..63)
        assert int(osak_u8[55, 5]) == 0
        assert int(osak_u8[5, 55]) == 0

        # Fria giltiga celler ska INTE få falsk skugga från ersatta NaN-celler (plan mark -> SVF = 1,0)
        if analys_id == "svf":
            assert np.allclose(val[giltig_mask], 1.0, atol=1e-4)

        run = json.loads((rm / "run.json").read_text(encoding="utf-8"))
        assert run["matvarden"]["saknar_hojd_celler"] == 4
        assert run["matvarden"]["paverkad_av_lucka_celler"] > 0
        assert run["matvarden"]["osaker_andel_pct"] > 0.0
        assert any("osaker_data.tif" in w for w in run["varningar"])

    # Sammanställningen har också mätvärdena
    svf_jobb_a = [
        j for j in res.sammanstallning["jobb"] if j["analys"] == "svf" and j["ruta"] == "mm_150000_6576000"
    ][0]
    assert svf_jobb_a["matvarden"]["saknar_hojd_celler"] == 4


def test_hundra_procent_nan_och_strikt_policy_ger_fortsatt_fel(tmp_path: Path) -> None:
    """100 % NaN i egen ruta ger alltid RutaFel/LosarFel, och nan_policy='fel' ger fel på partiell NaN."""
    bas_hel = tmp_path / "hel_nan"
    m_hel = bygg_ruta(bas_hel, 150000.0, 6576000.0, 20.0, [])
    z, geo = las_geotiff(m_hel / "terrang.tif")
    z[:, :] = np.nan
    skriv_geotiff(m_hel / "terrang.tif", z, x_min=geo.x_min, y_max=geo.y_max, pixelstorlek=1.0)

    with pytest.raises(RutaFel, match="100 %"):
        bygg_mosaik(m_hel, (), 1.0, "medel", nan_policy="maskera")

    with pytest.raises(LosarFel, match="NaN"):
        kor_utredning(
            _fraga(bas_hel, [{"id": "svf", "losare": "dagsljus.svf_mark", "parametrar": PAR}]),
            ResultatCache(tmp_path / "cache_hel"),
            tmp_path / "ut_hel",
        )

    # Partiell NaN med explicit nan_policy='fel' kastar fortfarande
    bas_del = tmp_path / "del_nan"
    m_del = bygg_ruta(bas_del, 150000.0, 6576000.0, 20.0, [])
    z2, geo2 = las_geotiff(m_del / "terrang.tif")
    z2[4, 4] = np.nan
    skriv_geotiff(m_del / "terrang.tif", z2, x_min=geo2.x_min, y_max=geo2.y_max, pixelstorlek=1.0)

    with pytest.raises(RutaFel, match="NaN"):
        bygg_mosaik(m_del, (), 1.0, "medel", nan_policy="fel")
    with pytest.raises(LosarFel, match="NaN"):
        kor_utredning(
            _fraga(
                bas_del,
                [{"id": "svf", "losare": "dagsljus.svf_mark", "parametrar": {**PAR, "nan_policy": "fel"}}],
            ),
            ResultatCache(tmp_path / "cache_del"),
            tmp_path / "ut_del",
        )


def test_horisont_genvag_utan_nedladdade_grannrutor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SoltimmarMark & SvfMark läser direkt ur egen ruta + horisont.npz även utan lokala grannrutor."""
    from dataclasses import dataclass

    import dagsljus.floden_losare as floden_losare_mod
    from dagsljus.floden_losare import (
        registrera_forberaknad_horisont_mapp,
        rensa_forberaknad_horisont,
        rensa_horisont_cache,
    )

    @dataclass(frozen=True)
    class _Ref:
        ruta_id: str
        mapp: Path

    bas_full = tmp_path / "bas_full"
    hus_i_b = [rektangel(150068.0, 150082.0, 6576015.0, 6576045.0, 16.0, "grannhus")]
    m_a = bygg_ruta(bas_full, 150000.0, 6576000.0, 60.0, [])
    m_b = bygg_ruta(bas_full, 150060.0, 6576000.0, 60.0, hus_i_b)

    par = {"hojd_max_m": 16.0, "h_min_grader": 10.0, "azimutriktningar": 16, "cellstorlek_m": 1.0}
    hor_lager = tmp_path / "hor_lager"
    berakna_horisont_for_ruta(
        _Ref("mm_150000_6576000", m_a),
        [_Ref("mm_150060_6576000", m_b)],
        hor_lager / "mm_150000_6576000",
        azimutriktningar=16,
        hojd_max_m=16.0,
        h_min_grader=10.0,
        cellstorlek_m=1.0,
        enhet="cpu",
    )

    # Full körning med granne som referens
    rensa_horisont_cache()
    rensa_forberaknad_horisont()
    ut_ref = tmp_path / "ut_ref"
    sol_par = {**par, "datum": ["2026-03-20"], "steg_min": 20}
    kor_utredning(
        _fraga(
            bas_full,
            [
                {"id": "svf", "losare": "dagsljus.svf_mark", "parametrar": par},
                {"id": "sol", "losare": "dagsljus.soltimmar_mark", "parametrar": sol_par},
            ],
        ),
        ResultatCache(tmp_path / "cache_ref"),
        ut_ref,
    )
    svf_ref, _ = las_geotiff(ut_ref / "svf" / "s" / "mm_150000_6576000" / "svf.tif")
    sol_ref, _ = las_geotiff(ut_ref / "sol" / "s" / "mm_150000_6576000" / "soltimmar.tif")
    # Grannhuset i B skuggar verkligen östra kanten av A!
    assert float(svf_ref[30, 58]) < 0.90

    # Skapa en basmapp som ENBART innehåller egen ruta A (grannrutan B är inte nedladdad!)
    import shutil

    bas_bara_a = tmp_path / "bas_bara_a"
    bas_bara_a.mkdir()
    shutil.copytree(m_a, bas_bara_a / "mm_150000_6576000")

    anrop_raycast = 0
    orig_ray = floden_losare_mod.horisont_riktning_ruta

    def _spion(*args: Any, **kwargs: Any) -> Any:
        nonlocal anrop_raycast
        anrop_raycast += 1
        return orig_ray(*args, **kwargs)

    monkeypatch.setattr(floden_losare_mod, "horisont_riktning_ruta", _spion)
    rensa_horisont_cache()
    registrera_forberaknad_horisont_mapp(hor_lager)
    try:
        fraga_genvag = fraga_fran_dict(
            {
                "kontrakt": "K20/v1",
                "fraga_id": "hor-genvag",
                "scenarier": {"s": {"bas": str(bas_bara_a)}},
                "analyser": [
                    {"id": "svf", "losare": "dagsljus.svf_mark", "parametrar": par},
                    {"id": "sol", "losare": "dagsljus.soltimmar_mark", "parametrar": sol_par},
                ],
            },
            REPO,
        )
        ut_genvag = tmp_path / "ut_genvag"
        res_gv = kor_utredning(fraga_genvag, ResultatCache(tmp_path / "cache_gv"), ut_genvag)
    finally:
        rensa_forberaknad_horisont()
        rensa_horisont_cache()

    assert anrop_raycast == 0

    svf_gv, _ = las_geotiff(ut_genvag / "svf" / "s" / "mm_150000_6576000" / "svf.tif")
    sol_gv, _ = las_geotiff(ut_genvag / "sol" / "s" / "mm_150000_6576000" / "soltimmar.tif")
    assert np.allclose(svf_gv, svf_ref, atol=2e-3)
    assert np.allclose(sol_gv, sol_ref, atol=0.05)

    for j in res_gv.sammanstallning["jobb"]:
        assert j["matvarden"]["inkrementell_orsak"] == "forberaknad_horisont_genvag"


def test_rott_streckat_osakerhetsraster_och_fragor_for_dagsljus_och_skyfall(tmp_path: Path) -> None:
    """Verifierar RGBA-färgkodning (klass 0/1/2), skyfalls-härledning ur mark.tif samt avläsning i fragor.py."""
    assert "osaker_data" in SKALA_FOR_ROLL
    leg = teckenforklaring("osaker_data", 0.0, 2.0)
    assert leg["typ"] == "kategorier"
    assert len(leg["kategorier"]) == 2

    klass = np.zeros((12, 12), dtype=np.float32)
    klass[1:4, 1:4] = 1.0  # påverkad
    klass[6:10, 6:10] = 2.0  # saknar höjddata
    png_bytes = rita_bild(klass, "osaker_data", lo=0.0, hi=2.0).png
    img = np.asarray(Image.open(io.BytesIO(png_bytes)).convert("RGBA"))

    # Klass 0 -> helt transparent
    assert int(img[0, 0, 3]) == 0
    # Klass 1 -> #e57373 (229, 115, 115), alpha 135
    assert tuple(int(x) for x in img[2, 2]) == (229, 115, 115, 135)
    # Klass 2 -> #c62828 (198, 40, 40), diagonalt rutmönster med både alpha 210 och 110
    klass2_block = img[6:10, 6:10]
    assert np.all(klass2_block[:, :, 0] == 198)
    assert np.all(klass2_block[:, :, 1] == 40)
    assert np.all(klass2_block[:, :, 2] == 40)
    assert set(int(a) for a in np.unique(klass2_block[:, :, 3])) == {110, 210}

    # Skyfall: mark_osaker_data_mosaik flaggar NaN på icke-byggnadsmark, INTE byggnad (9)
    bas_sk = tmp_path / "bas_skyfall"
    m_sk = bygg_ruta(bas_sk, 150000.0, 6576000.0, 20.0, [])
    mark, geo = las_geotiff(m_sk / "mark.tif")
    slag = np.full(mark.shape, HARDGJORT, dtype=np.uint8)
    slag[0:5, 0:5] = BYGGNAD
    mark[2, 2] = np.nan  # byggnadscell -> får INTE bli klass 2
    mark[12, 12] = np.nan  # öppen mark saknar höjd -> SKA bli klass 2
    skriv_geotiff(m_sk / "mark.tif", mark, x_min=geo.x_min, y_max=geo.y_max, pixelstorlek=1.0)
    skriv_geotiff(m_sk / "markslag.tif", slag, x_min=geo.x_min, y_max=geo.y_max, pixelstorlek=1.0)

    from webb.resultatlager import Mosaik, Utbredning

    mall = Mosaik(
        np.asarray(mark, dtype=np.float32),
        Utbredning(geo.x_min, geo.y_min, geo.x_max, geo.y_max),
        1.0,
    )
    osak_sk = mark_osaker_data_mosaik(mall, [m_sk])
    assert osak_sk is not None
    assert float(osak_sk.raster[2, 2]) == 0.0
    assert float(osak_sk.raster[12, 12]) == 2.0

    # Dagsljus i fragor.py: auto-inkluderar osaker_data + avlasning ger svensk text på klass 2
    bas_dl = tmp_path / "bas_dl"
    m_dl = bygg_ruta(bas_dl, 150000.0, 6576000.0, 30.0, [])
    zd, geod = las_geotiff(m_dl / "terrang.tif")
    zd[5:7, 5:7] = np.nan
    skriv_geotiff(m_dl / "terrang.tif", zd, x_min=geod.x_min, y_max=geod.y_max, pixelstorlek=1.0)

    fragemapp = tmp_path / "fragor"
    fragemapp.mkdir()
    fraga_fil = fragemapp / "dl_nan.json"
    fraga_fil.write_text(
        json.dumps(
            {
                "kontrakt": "K20/v1",
                "fraga_id": "dl-nan-webb",
                "scenarier": {"s": {"bas": str(bas_dl)}},
                "analyser": [{"id": "svf", "losare": "dagsljus.svf_mark", "parametrar": PAR}],
            }
        ),
        encoding="utf-8",
    )
    tjanst = FragaTjanst(
        rot=tmp_path,
        fragemappar=[fragemapp],
        cachemapp=tmp_path / "webb_cache",
        korningsmapp=tmp_path / "korningar",
        exekutor="trad",
    )
    try:
        # Kör synkront och läs ut resultatlagren via FragaTjanst
        korn_id = "k-dl-nan"
        kmapp = tmp_path / "korningar" / korn_id
        utmapp = kmapp / "resultat"
        kor_utredning(
            _fraga(bas_dl, [{"id": "svf", "losare": "dagsljus.svf_mark", "parametrar": PAR}]),
            ResultatCache(tmp_path / "webb_cache"),
            utmapp,
        )
        (kmapp / "korning.json").write_text(
            json.dumps(
                {
                    "korning_id": korn_id,
                    "ref": "dl-nan",
                    "fraga_id": "dl-nan-webb",
                    "fraga_fil": str(fraga_fil.relative_to(tmp_path)),
                    "status": "klar",
                    "skapad": "2026-11-29T00:00:00Z",
                    "start": "2026-11-29T00:00:00Z",
                    "slut": "2026-11-29T00:00:01Z",
                    "fel": None,
                    "jobb_totalt": 1,
                    "plan_nyckel": "test",
                }
            ),
            encoding="utf-8",
        )
        res_webb = tjanst.resultat(korn_id)
        osak_lista = [lg for lg in res_webb["lager"] if lg["roll"] == "osaker_data"]
        assert len(osak_lista) == 1
        assert osak_lista[0]["farg"] == "osaker_data"
        assert osak_lista[0]["analys"] == "svf"
        assert osak_lista[0]["teckenforklaring"]["typ"] == "kategorier"

        # Avläsning mitt i klass-2-cellen (rad 5, kol 5 -> x = 150005.5, y = 6576030 - 5.5 = 6576024.5)
        avl_nan = tjanst.avlasning(korn_id, "svf.s.svf", 150005.5, 6576024.5)
        rad_nan = avl_nan["varden"][0]
        assert rad_nan["varde"] is None
        assert rad_nan["osaker_klass"] == 2
        assert "Saknar höjddata" in rad_nan["osaker_text"]

        # Avläsning i närliggande giltig cell (klass 1)
        avl_pav = tjanst.avlasning(korn_id, "svf.s.svf", 150008.5, 6576024.5)
        rad_pav = avl_pav["varden"][0]
        assert rad_pav["varde"] is not None
        assert rad_pav["osaker_klass"] == 1
    finally:
        tjanst.stang()


def test_kvalitetsgrind_tillater_partiell_lucka_och_blockerar_katastrofal(tmp_path: Path) -> None:
    """Kvalitetsgrinden rapporterar < 50 % NaN som osäker ruta men stoppar >= 50 % NaN hårt."""
    bas_ok = tmp_path / "partiell"
    m_ok = bygg_ruta(bas_ok, 150000.0, 6576000.0, 20.0, [])
    z, geo = las_geotiff(m_ok / "terrang.tif")
    z[0:2, 0:5] = np.nan  # 10 / 400 = 2,5 % (< 50 %)
    skriv_geotiff(m_ok / "terrang.tif", z, x_min=geo.x_min, y_max=geo.y_max, pixelstorlek=1.0)
    res_ok = kontrollera_terrang_k1(
        bas_ok, karna_3011=(150000.0, 6576000.0, 150020.0, 6576020.0), dagsljus_buffert_m=10.0
    )
    assert res_ok.godkand is True
    assert res_ok.osakra_rutor == ("mm_150000_6576000",)
    assert res_ok.fynd[0].antal_hal_celler == 10
    assert res_ok.varningar

    bas_fel = tmp_path / "katastrof"
    m_fel = bygg_ruta(bas_fel, 150000.0, 6576000.0, 20.0, [])
    z2, geo2 = las_geotiff(m_fel / "terrang.tif")
    z2[0:12, :] = np.nan  # 240 / 400 = 60 % (>= 50 %)
    skriv_geotiff(m_fel / "terrang.tif", z2, x_min=geo2.x_min, y_max=geo2.y_max, pixelstorlek=1.0)
    res_fel = kontrollera_terrang_k1(
        bas_fel, karna_3011=(150000.0, 6576000.0, 150020.0, 6576020.0), dagsljus_buffert_m=10.0
    )
    assert res_fel.godkand is False
    assert res_fel.fel


def test_s3_vy_horisont_aterupptacks_efter_omstart_utan_registrering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1.4: `_kandidat_horisont_mappar` hittar `<vy_rot>/horisont` när rutan ligger under `<vy_rot>/k1/<rut_id>`."""
    import shutil
    from dataclasses import dataclass

    import dagsljus.floden_losare as floden_losare_mod
    from dagsljus.floden_losare import rensa_forberaknad_horisont, rensa_horisont_cache

    @dataclass(frozen=True)
    class _Ref:
        ruta_id: str
        mapp: Path

    bas_full = tmp_path / "bas_full"
    hus_i_b = [rektangel(150068.0, 150082.0, 6576015.0, 6576045.0, 16.0, "grannhus")]
    m_a = bygg_ruta(bas_full, 150000.0, 6576000.0, 60.0, [])
    m_b = bygg_ruta(bas_full, 150060.0, 6576000.0, 60.0, hus_i_b)

    par = {"hojd_max_m": 16.0, "h_min_grader": 10.0, "azimutriktningar": 16, "cellstorlek_m": 1.0}
    vy_rot = tmp_path / "_s3_vy"
    shutil.copytree(m_a, vy_rot / "k1" / "mm_150000_6576000")
    berakna_horisont_for_ruta(
        _Ref("mm_150000_6576000", m_a),
        [_Ref("mm_150060_6576000", m_b)],
        vy_rot / "horisont" / "mm_150000_6576000",
        azimutriktningar=16,
        hojd_max_m=16.0,
        h_min_grader=10.0,
        cellstorlek_m=1.0,
        enhet="cpu",
    )

    anrop_raycast = 0
    orig_ray = floden_losare_mod.horisont_riktning_ruta

    def _spion(*args: Any, **kwargs: Any) -> Any:
        nonlocal anrop_raycast
        anrop_raycast += 1
        return orig_ray(*args, **kwargs)

    monkeypatch.setattr(floden_losare_mod, "horisont_riktning_ruta", _spion)
    rensa_horisont_cache()
    rensa_forberaknad_horisont()  # Simulerar ren serveromstart (ingen manuell registrering!)
    res = kor_utredning(
        _fraga(vy_rot / "k1", [{"id": "svf", "losare": "dagsljus.svf_mark", "parametrar": par}]),
        ResultatCache(tmp_path / "cache_s3"),
        tmp_path / "ut_s3",
    )
    assert anrop_raycast == 0
    assert res.sammanstallning["jobb"][0]["matvarden"]["inkrementell_orsak"] == (
        "forberaknad_horisont_genvag"
    )
    svf_arr, _ = las_geotiff(tmp_path / "ut_s3" / "svf" / "s" / "mm_150000_6576000" / "svf.tif")
    assert float(svf_arr[30, 58]) < 0.90


def test_horisont_genvag_bevarar_buffert_nan_klass1_och_varning(tmp_path: Path) -> None:
    """4.4: När `horisont.json` har `buffert_nan_celler > 0` utan lokala grannrutor behålls klass-1-indikator & varning."""
    import shutil
    from dataclasses import dataclass

    from dagsljus.floden_losare import rensa_forberaknad_horisont, rensa_horisont_cache

    @dataclass(frozen=True)
    class _Ref:
        ruta_id: str
        mapp: Path

    bas_full = tmp_path / "bas_full"
    m_a = bygg_ruta(bas_full, 150000.0, 6576000.0, 40.0, [])
    m_b = bygg_ruta(bas_full, 150040.0, 6576000.0, 40.0, [])
    zb, geob = las_geotiff(m_b / "terrang.tif")
    zb[10:15, 1:4] = np.nan
    skriv_geotiff(m_b / "terrang.tif", zb, x_min=geob.x_min, y_max=geob.y_max, pixelstorlek=1.0)

    par = {"hojd_max_m": 12.0, "h_min_grader": 15.0, "azimutriktningar": 8, "cellstorlek_m": 1.0}
    vy_rot = tmp_path / "_s3_vy_bnan"
    shutil.copytree(m_a, vy_rot / "k1" / "mm_150000_6576000")
    berakna_horisont_for_ruta(
        _Ref("mm_150000_6576000", m_a),
        [_Ref("mm_150040_6576000", m_b)],
        vy_rot / "horisont" / "mm_150000_6576000",
        azimutriktningar=8,
        hojd_max_m=12.0,
        h_min_grader=15.0,
        cellstorlek_m=1.0,
        enhet="cpu",
    )

    rensa_horisont_cache()
    rensa_forberaknad_horisont()
    ut = tmp_path / "ut_bnan"
    kor_utredning(
        _fraga(vy_rot / "k1", [{"id": "svf", "losare": "dagsljus.svf_mark", "parametrar": par}]),
        ResultatCache(tmp_path / "cache_bnan"),
        ut,
    )
    rm = ut / "svf" / "s" / "mm_150000_6576000"
    osak, _ = las_geotiff(rm / "osaker_data.tif")
    assert int(np.count_nonzero(np.asarray(osak, dtype=np.uint8) == 1)) > 0
    run = json.loads((rm / "run.json").read_text(encoding="utf-8"))
    assert run["matvarden"]["buffert_nan_celler"] >= 15
    assert run["matvarden"]["paverkad_av_lucka_celler"] > 0
    assert any("osaker_data.tif" in w for w in run["varningar"])


def test_horisont_skuggmask_vsc_och_soltimmar_fasad_hanterar_nan_och_skriver_osaker_data(
    tmp_path: Path,
) -> None:
    """4.4: Horisont, SkuggmaskKlockslag, VscFasad och SoltimmarFasad gissar aldrig och skriver osaker_data.tif."""
    bas = tmp_path / "bas_fasad"
    hus = [rektangel(150012.0, 150020.0, 6576012.0, 6576020.0, 8.0, "h1")]
    rm_k1 = bygg_ruta(bas, 150000.0, 6576000.0, 30.0, hus)
    z, geo = las_geotiff(rm_k1 / "terrang.tif")
    z[2:5, 2:5] = np.nan  # 9 NaN-celler i nordväst
    skriv_geotiff(rm_k1 / "terrang.tif", z, x_min=geo.x_min, y_max=geo.y_max, pixelstorlek=1.0)

    ut = tmp_path / "ut_alla"
    kor_utredning(
        _fraga(
            bas,
            [
                {"id": "hor", "losare": "dagsljus.horisont", "parametrar": PAR},
                {
                    "id": "skugga",
                    "losare": "dagsljus.skuggmask_vid_klockslag",
                    "parametrar": {**PAR, "datum": "2026-06-21", "klockslag": [12.0]},
                },
                {"id": "vsc", "losare": "dagsljus.vsc_fasad", "parametrar": PAR},
                {
                    "id": "solf",
                    "losare": "dagsljus.soltimmar_fasad",
                    "parametrar": {**PAR, "datum": ["2026-06-21"], "steg_min": 60},
                },
            ],
        ),
        ResultatCache(tmp_path / "cache_alla"),
        ut,
    )

    # 1. Horisont: NaN på egen_nan_mask i horisont.npy och rimlig horisont_max_grader (aldrig 89.71° från -1000 m!)
    hor_rm = ut / "hor" / "s" / "mm_150000_6576000"
    hor_npy = np.load(hor_rm / "horisont.npy")
    assert np.all(np.isnan(hor_npy[:, 2:5, 2:5]))
    hor_run = json.loads((hor_rm / "run.json").read_text(encoding="utf-8"))
    assert hor_run["matvarden"]["horisont_max_grader"] < 89.0
    assert (hor_rm / "osaker_data.tif").is_file()

    # 2. SkuggmaskKlockslag: nodata 255 på NaN-celler (aldrig falsk 1/0), osaker_data.tif och varning
    sk_rm = ut / "skugga" / "s" / "mm_150000_6576000"
    sk_arr = np.load(sk_rm / "skuggmask.npy")
    assert np.all(np.asarray(sk_arr, dtype=np.uint8)[:, 2:5, 2:5] == 255)
    sk_meta = json.loads((sk_rm / "skuggmask.json").read_text(encoding="utf-8"))
    assert sk_meta["nodata"] == 255
    assert (sk_rm / "osaker_data.tif").is_file()
    sk_run = json.loads((sk_rm / "run.json").read_text(encoding="utf-8"))
    assert sk_run["matvarden"]["saknar_hojd_celler"] == 9
    assert any("osaker_data.tif" in w for w in sk_run["varningar"])

    # 3. VscFasad & SoltimmarFasad: skriver osaker_data.tif + NaN-mätvärden + varning
    for aid in ("vsc", "solf"):
        f_rm = ut / aid / "s" / "mm_150000_6576000"
        assert (f_rm / "osaker_data.tif").is_file()
        f_osak, _ = las_geotiff(f_rm / "osaker_data.tif")
        assert np.all(np.asarray(f_osak, dtype=np.uint8)[2:5, 2:5] == 2)
        f_run = json.loads((f_rm / "run.json").read_text(encoding="utf-8"))
        assert f_run["matvarden"]["saknar_hojd_celler"] == 9
        assert any("osaker_data.tif" in w for w in f_run["varningar"])


def test_skyfall_statisk_och_2d_bevarar_nan_aldrig_falskt_noll(tmp_path: Path) -> None:
    """4.2: Vatten (statisk fyllning & 2D lokal tröghet, Python + ev. Rust) ger np.nan på NaN-mark, inte 0.0."""
    from sankgraf.fyllning import statisk_fyllning
    from sankgraf.hierarki import bygg_sankgraf
    from testsvit.k1_io import GeoTransformInfo
    from tvad.lokal_troghet import kor_2d_lokal_troghet
    from tvad.rust_backend import hitta_tvad_karna

    z = np.full((24, 24), 10.0, dtype=np.float32)
    z[4:10, 4:10] = 9.5  # sänka som ska fyllas med vatten
    z[18:22, 18:22] = np.nan  # 16 celler utan höjddata
    slag = np.full((24, 24), HARDGJORT, dtype=np.uint8)
    geo = GeoTransformInfo(
        x_min=150000.0,
        y_max=6576024.0,
        pixelstorlek_x=1.0,
        pixelstorlek_y=1.0,
        bredd=24,
        hojd=24,
        epsg=3011,
        dtype="float32",
    )

    # 1. Statisk sänkgraf-fyllning
    graf = bygg_sankgraf(z, np.zeros_like(z), slag, geo)
    fyll = statisk_fyllning(graf, regn_m=0.05)
    assert np.all(np.isnan(fyll.djup_m[18:22, 18:22]))
    assert np.all(np.isnan(fyll.vattenniva_rh2000[18:22, 18:22]))
    assert float(np.nanmax(fyll.djup_m[4:10, 4:10])) > 0.04
    assert abs(fyll.volymfel_rel) < 1e-12

    # Även vid 0 mm regn ska NaN bevaras som NaN
    fyll0 = statisk_fyllning(graf, regn_m=0.0)
    assert np.all(np.isnan(fyll0.djup_m[18:22, 18:22]))

    # 2. 2D lokal tröghet (Python CPU och, om byggd, Rust-vägen)
    from tvad.lokal_troghet import TvadFel

    regn_tid_s = np.array([0.0, 60.0, 120.0], dtype=np.float64)
    regn_mm_h = np.array([1200.0, 1200.0, 0.0], dtype=np.float64)
    vagar = [False]
    try:
        hitta_tvad_karna()
    except TvadFel:
        pass
    else:
        vagar.append(True)
    for anvand_rust in vagar:
        res_2d = kor_2d_lokal_troghet(
            z,
            slag,
            geo,
            regn_tid_s=regn_tid_s,
            regn_intensitet_mm_h=regn_mm_h,
            slut_tid_s=150.0,
            anvand_rust=anvand_rust,
        )
        assert np.all(np.isnan(res_2d.max_djup_m[18:22, 18:22]))
        assert np.all(np.isnan(res_2d.slut_djup_m[18:22, 18:22]))
        assert np.all(np.isnan(res_2d.max_hastighet_m_s[18:22, 18:22]))
        assert np.all(np.isnan(res_2d.fara_m2_s[18:22, 18:22]))
        assert float(np.nanmax(res_2d.max_djup_m[4:10, 4:10])) > 0.02
        assert abs(res_2d.volymfel_rel) < 1e-4
