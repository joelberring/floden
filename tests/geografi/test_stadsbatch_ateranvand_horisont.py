"""Tester för `--ateranvand-horisont` / `horisont_fran_version` i `stadsbatch.py`."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import numpy as np

from dagsljus.exempelkvarter import bygg_ruta, rektangel
from gemensamt.objektlagring import LokalLagring
from geografi.stadsbatch import StadsbatchKonfig, kor_stadsbatch
from kommuner.skapa import skriv_omrade_gpkg
from markmodell.hinder_oppningar import HARDGJORT, VATTEN
from markmodell.rutnat import Ruta
from testsvit.k1_io import las_geotiff, skriv_geotiff

REPO = Path(__file__).resolve().parents[2]


def test_ateranvand_horisont_hoppar_over_fas2_trots_andrad_k1_sha(tmp_path: Path) -> None:
    """`horisont_fran_version='v5'` återanvänder horisont när enbart K1 ändras i v6."""
    omrade_fil = skriv_omrade_gpkg(
        (-209990.0, 6413510.0, -209810.0, 6413590.0), tmp_path / "omrade.gpkg"
    )
    lagring = LokalLagring(tmp_path / "s3")
    geo_rot = tmp_path / "geo"

    fas_v = {"recipient": False}

    def _bygg_k1(ruta: Ruta, ut_rot: Path) -> Path:
        hus = [
            rektangel(
                ruta.e_min_m + 20.0,
                ruta.e_min_m + 40.0,
                ruta.n_min_m + 20.0,
                ruta.n_min_m + 40.0,
                12.0,
                f"hus_{ruta.namn}",
            )
        ]
        mapp = bygg_ruta(
            ut_rot,
            ruta.e_min_m,
            ruta.n_min_m,
            ruta.storlek_m,
            hus,
            upplosning_m=ruta.upplosning_m,
        )
        if fas_v["recipient"]:
            slag, geo = las_geotiff(mapp / "markslag.tif")
            slag_u8 = np.asarray(slag, dtype=np.uint8).copy()
            slag_u8[0:2, 0:2] = VATTEN
            skriv_geotiff(
                mapp / "markslag.tif",
                slag_u8,
                x_min=geo.x_min,
                y_max=geo.y_max,
                pixelstorlek=ruta.upplosning_m,
            )
            rec_u8 = np.zeros_like(slag_u8, dtype=np.uint8)
            rec_u8[0:2, 0:2] = 1
            skriv_geotiff(
                mapp / "recipient.tif",
                rec_u8,
                x_min=geo.x_min,
                y_max=geo.y_max,
                pixelstorlek=ruta.upplosning_m,
            )
        return mapp

    konfig_v5 = StadsbatchKonfig(
        kommun_id="goteborg",
        geografi_id="goteborg-centrum",
        version="v5",
        geo_rot=geo_rot,
        enhet="cpu",
        rutstorlek_m=100.0,
        upplosning_m=5.0,
        azimutriktningar=16,
        hojd_max_m=15.0,
        h_min_grader=10.0,
        dagsljus_cell_m=5.0,
        omrade_fil=omrade_fil,
        kommun_rot=REPO,
    )
    res_v5 = kor_stadsbatch(
        konfig_v5, objektlagring=lagring, k1_rutbyggare=_bygg_k1, skriv=lambda _: None
    )
    assert res_v5.horisont_byggda == 2
    assert res_v5.horisont_hoppade == 0

    # I v6 uppdateras K1 med recipient.tif -> k1_sha256 ändras, men horisont räknas inte om.
    fas_v["recipient"] = True
    konfig_v6 = StadsbatchKonfig(
        kommun_id="goteborg",
        geografi_id="goteborg-centrum",
        version="v6",
        geo_rot=geo_rot,
        enhet="cpu",
        rutstorlek_m=100.0,
        upplosning_m=5.0,
        azimutriktningar=16,
        hojd_max_m=15.0,
        h_min_grader=10.0,
        dagsljus_cell_m=5.0,
        omrade_fil=omrade_fil,
        kommun_rot=REPO,
        tvinga_omrakning=True,
        horisont_fran_version="v5",
    )
    with patch(
        "geografi.stadsbatch.berakna_horisont_for_ruta",
        side_effect=AssertionError("Fas 2 horisont ska inte räknas om vid --ateranvand-horisont"),
    ):
        res_v6 = kor_stadsbatch(
            konfig_v6, objektlagring=lagring, k1_rutbyggare=_bygg_k1, skriv=lambda _: None
        )

    assert res_v6.k1_byggda == 2
    assert res_v6.horisont_byggda == 0
    assert res_v6.horisont_hoppade == 2
    v5_hor = {r.rut_id: r.horisont_sha256 for r in res_v5.rutor}
    v6_hor = {r.rut_id: r.horisont_sha256 for r in res_v6.rutor}
    assert v5_hor == v6_hor
    assert all(isinstance(v, str) and len(v) == 64 for v in v6_hor.values())
    # Bekräfta även att K1 SHA ändrades (dvs att v5!=v6 i K1 men horisont bars över)
    assert {r.rut_id: r.k1_sha256 for r in res_v5.rutor} != {
        r.rut_id: r.k1_sha256 for r in res_v6.rutor
    }
    assert HARDGJORT != VATTEN


def test_ateranvand_horisont_invalideras_nar_grannrutas_dsm_andras(tmp_path: Path) -> None:
    """Ändrad `byggnader.gpkg` i en granne måste ogiltigförklara horisont-carry-over."""
    omrade_fil = skriv_omrade_gpkg(
        (-209990.0, 6413510.0, -209810.0, 6413590.0), tmp_path / "omrade.gpkg"
    )
    lagring = LokalLagring(tmp_path / "s3")
    geo_rot = tmp_path / "geo"
    extra_hus = {"aktiv": False}

    def _bygg_k1(ruta: Ruta, ut_rot: Path) -> Path:
        hus = [
            rektangel(
                ruta.e_min_m + 20.0,
                ruta.e_min_m + 40.0,
                ruta.n_min_m + 20.0,
                ruta.n_min_m + 40.0,
                12.0,
                f"hus_{ruta.namn}",
            )
        ]
        if extra_hus["aktiv"] and ruta.e_min_m > -210000.0:
            hus.append(
                rektangel(
                    ruta.e_min_m + 55.0,
                    ruta.e_min_m + 75.0,
                    ruta.n_min_m + 55.0,
                    ruta.n_min_m + 75.0,
                    25.0,
                    f"ny_{ruta.namn}",
                )
            )
        return bygg_ruta(
            ut_rot,
            ruta.e_min_m,
            ruta.n_min_m,
            ruta.storlek_m,
            hus,
            upplosning_m=ruta.upplosning_m,
        )

    konfig_v5 = StadsbatchKonfig(
        kommun_id="goteborg",
        geografi_id="goteborg-centrum",
        version="v5",
        geo_rot=geo_rot,
        enhet="cpu",
        rutstorlek_m=100.0,
        upplosning_m=5.0,
        azimutriktningar=16,
        hojd_max_m=15.0,
        h_min_grader=10.0,
        dagsljus_cell_m=5.0,
        omrade_fil=omrade_fil,
        kommun_rot=REPO,
    )
    res_v5 = kor_stadsbatch(
        konfig_v5, objektlagring=lagring, k1_rutbyggare=_bygg_k1, skriv=lambda _: None
    )
    assert res_v5.horisont_byggda == 2

    extra_hus["aktiv"] = True
    konfig_v6 = StadsbatchKonfig(
        kommun_id="goteborg",
        geografi_id="goteborg-centrum",
        version="v6",
        geo_rot=geo_rot,
        enhet="cpu",
        rutstorlek_m=100.0,
        upplosning_m=5.0,
        azimutriktningar=16,
        hojd_max_m=15.0,
        h_min_grader=10.0,
        dagsljus_cell_m=5.0,
        omrade_fil=omrade_fil,
        kommun_rot=REPO,
        tvinga_omrakning=True,
        horisont_fran_version="v5",
    )
    res_v6 = kor_stadsbatch(
        konfig_v6, objektlagring=lagring, k1_rutbyggare=_bygg_k1, skriv=lambda _: None
    )
    # Både den ändrade rutan OCH dess dagsljusgranne måste räkna om horisont
    assert res_v6.horisont_byggda == 2
    assert res_v6.horisont_hoppade == 0


def test_ateranvand_horisont_resume_fran_pre_m1_v5_manifest_utan_dsm_grannar(
    tmp_path: Path,
) -> None:
    """Pre-M1 v5-manifest utan `k1_dsm_grannar_sha256`: även andra v6-körningen hoppar Fas 2."""
    import json

    from geografi.stadsbatch import HORISONT_MANIFEST_FIL, horisont_s3_nyckel

    omrade_fil = skriv_omrade_gpkg(
        (-209990.0, 6413510.0, -209810.0, 6413590.0), tmp_path / "omrade.gpkg"
    )
    lagring = LokalLagring(tmp_path / "s3")
    geo_rot = tmp_path / "geo"
    fas_v = {"recipient": False}

    def _bygg_k1(ruta: Ruta, ut_rot: Path) -> Path:
        hus = [
            rektangel(
                ruta.e_min_m + 20.0,
                ruta.e_min_m + 40.0,
                ruta.n_min_m + 20.0,
                ruta.n_min_m + 40.0,
                12.0,
                f"hus_{ruta.namn}",
            )
        ]
        mapp = bygg_ruta(
            ut_rot,
            ruta.e_min_m,
            ruta.n_min_m,
            ruta.storlek_m,
            hus,
            upplosning_m=ruta.upplosning_m,
        )
        if fas_v["recipient"]:
            slag, geo = las_geotiff(mapp / "markslag.tif")
            slag_u8 = np.asarray(slag, dtype=np.uint8).copy()
            slag_u8[0:2, 0:2] = VATTEN
            skriv_geotiff(
                mapp / "markslag.tif",
                slag_u8,
                x_min=geo.x_min,
                y_max=geo.y_max,
                pixelstorlek=ruta.upplosning_m,
            )
            rec_u8 = np.zeros_like(slag_u8, dtype=np.uint8)
            rec_u8[0:2, 0:2] = 1
            skriv_geotiff(
                mapp / "recipient.tif",
                rec_u8,
                x_min=geo.x_min,
                y_max=geo.y_max,
                pixelstorlek=ruta.upplosning_m,
            )
        return mapp

    konfig_v5 = StadsbatchKonfig(
        kommun_id="goteborg",
        geografi_id="goteborg-centrum",
        version="v5",
        geo_rot=geo_rot,
        enhet="cpu",
        rutstorlek_m=100.0,
        upplosning_m=5.0,
        azimutriktningar=16,
        hojd_max_m=15.0,
        h_min_grader=10.0,
        dagsljus_cell_m=5.0,
        omrade_fil=omrade_fil,
        kommun_rot=REPO,
    )
    res_v5 = kor_stadsbatch(
        konfig_v5, objektlagring=lagring, k1_rutbyggare=_bygg_k1, skriv=lambda _: None
    )
    assert res_v5.horisont_byggda == 2

    # Simulera pre-M1 @v5 S3 horisont/manifest.json utan k1_dsm_sha256 & k1_dsm_grannar_sha256
    for r in res_v5.rutor:
        nyckel = horisont_s3_nyckel("goteborg", r.rut_id, HORISONT_MANIFEST_FIL)
        man_fil = tmp_path / f"man_{r.rut_id}.json"
        lagring.ladda_ner_fil(nyckel, man_fil)
        data = json.loads(man_fil.read_text(encoding="utf-8"))
        data.pop("k1_dsm_sha256", None)
        data.pop("k1_dsm_grannar_sha256", None)
        man_fil.write_text(json.dumps(data), encoding="utf-8")
        lagring.ladda_upp_fil(man_fil, nyckel)

    fas_v["recipient"] = True
    konfig_v6 = StadsbatchKonfig(
        kommun_id="goteborg",
        geografi_id="goteborg-centrum",
        version="v6",
        geo_rot=geo_rot,
        enhet="cpu",
        rutstorlek_m=100.0,
        upplosning_m=5.0,
        azimutriktningar=16,
        hojd_max_m=15.0,
        h_min_grader=10.0,
        dagsljus_cell_m=5.0,
        omrade_fil=omrade_fil,
        kommun_rot=REPO,
        tvinga_omrakning=True,
        horisont_fran_version="v5",
    )

    with patch(
        "geografi.stadsbatch.berakna_horisont_for_ruta",
        side_effect=AssertionError(
            "Fas 2 horisont ska inte räknas om vid @v6 körning 1 eller resume 2"
        ),
    ):
        res_v6_1 = kor_stadsbatch(
            konfig_v6, objektlagring=lagring, k1_rutbyggare=_bygg_k1, skriv=lambda _: None
        )
        res_v6_2 = kor_stadsbatch(
            konfig_v6, objektlagring=lagring, k1_rutbyggare=_bygg_k1, skriv=lambda _: None
        )

    assert res_v6_1.horisont_byggda == 0 and res_v6_1.horisont_hoppade == 2
    assert res_v6_2.horisont_byggda == 0 and res_v6_2.horisont_hoppade == 2


def test_versionerade_s3_nycklar_och_tillat_horisont_vid_dem_diff_samexisterar_med_v5(
    tmp_path: Path,
) -> None:
    """v6 med versionerade S3-nycklar + tillat_horisont_vid_dem_diff lämnar v5 helt orörd
    och ger 100 % träff på förberäknad horisont i runtime även när terrang.tif ändrats."""
    import json

    import pytest

    from dagsljus.floden_losare import (
        _hamta_forberaknad_horisont,
        registrera_forberaknad_horisont_mapp,
        rensa_forberaknad_horisont,
    )
    from dagsljus.ruta import bygg_mosaik
    from geografi.s3_rutkalla import sakerstall_rutor_lokalt
    from geografi.s3_sync import (
        K1_MANIFEST_FIL,
        SANKGRAF_K2_MANIFEST_FIL,
        S3SyncFel,
        k1_s3_nyckel,
        sankgraf_k2_s3_nyckel,
    )
    from geografi.stadsbatch import StadsbatchFel
    from karna.analyslosare import LosarKontext
    from karna.rutscenario import Ruta as KarnaRuta
    from karna.rutscenario import RutScenario

    with pytest.raises(S3SyncFel):
        k1_s3_nyckel("goteborg", "mm_0_0", "mark.tif", version="../v6")

    omrade_fil = skriv_omrade_gpkg(
        (-209990.0, 6413510.0, -209810.0, 6413590.0), tmp_path / "omrade.gpkg"
    )
    lagring = LokalLagring(tmp_path / "s3")
    geo_rot = tmp_path / "geo"
    fas_v = {"sank_vatten": False}

    def _bygg_k1(ruta: Ruta, ut_rot: Path) -> Path:
        hus = [
            rektangel(
                ruta.e_min_m + 20.0,
                ruta.e_min_m + 40.0,
                ruta.n_min_m + 20.0,
                ruta.n_min_m + 40.0,
                12.0,
                f"hus_{ruta.namn}",
            )
        ]
        mapp = bygg_ruta(
            ut_rot,
            ruta.e_min_m,
            ruta.n_min_m,
            ruta.storlek_m,
            hus,
            upplosning_m=ruta.upplosning_m,
        )
        if fas_v["sank_vatten"]:
            terr, geo = las_geotiff(mapp / "terrang.tif")
            terr_ny = np.asarray(terr, dtype=np.float32).copy()
            terr_ny[0:2, 0:2] -= 1.25
            skriv_geotiff(
                mapp / "terrang.tif",
                terr_ny,
                x_min=geo.x_min,
                y_max=geo.y_max,
                pixelstorlek=ruta.upplosning_m,
            )
        return mapp

    konfig_v5 = StadsbatchKonfig(
        kommun_id="goteborg",
        geografi_id="goteborg-centrum",
        version="v5",
        geo_rot=geo_rot,
        enhet="cpu",
        rutstorlek_m=100.0,
        upplosning_m=5.0,
        azimutriktningar=16,
        hojd_max_m=15.0,
        h_min_grader=10.0,
        dagsljus_cell_m=5.0,
        omrade_fil=omrade_fil,
        kommun_rot=REPO,
    )
    res_v5 = kor_stadsbatch(
        konfig_v5, objektlagring=lagring, k1_rutbyggare=_bygg_k1, skriv=lambda _: None
    )
    assert res_v5.horisont_byggda == 2

    # Spara exakt v5-manifestinnehåll i S3 före v6-bygge (får aldrig muteras)
    v5_k1_fore = {
        r.rut_id: (lagring.rot / k1_s3_nyckel("goteborg", r.rut_id, K1_MANIFEST_FIL)).read_bytes()
        for r in res_v5.rutor
    }

    # Fail-closed: tillat_horisont_vid_dem_diff utan horisont_fran_version ska avvisas
    with pytest.raises(StadsbatchFel):
        kor_stadsbatch(
            StadsbatchKonfig(
                kommun_id="goteborg",
                geografi_id="goteborg-centrum",
                version="v6",
                geo_rot=geo_rot,
                enhet="cpu",
                rutstorlek_m=100.0,
                upplosning_m=5.0,
                azimutriktningar=16,
                hojd_max_m=15.0,
                h_min_grader=10.0,
                dagsljus_cell_m=5.0,
                omrade_fil=omrade_fil,
                kommun_rot=REPO,
                tillat_horisont_vid_dem_diff=True,
            ),
            objektlagring=lagring,
            k1_rutbyggare=_bygg_k1,
            skriv=lambda _: None,
        )

    fas_v["sank_vatten"] = True
    konfig_v6 = StadsbatchKonfig(
        kommun_id="goteborg",
        geografi_id="goteborg-centrum",
        version="v6",
        geo_rot=geo_rot,
        enhet="cpu",
        rutstorlek_m=100.0,
        upplosning_m=5.0,
        azimutriktningar=16,
        hojd_max_m=15.0,
        h_min_grader=10.0,
        dagsljus_cell_m=5.0,
        omrade_fil=omrade_fil,
        kommun_rot=REPO,
        tvinga_omrakning=True,
        horisont_fran_version="v5",
        versionerade_s3_nycklar=True,
        tillat_horisont_vid_dem_diff=True,
    )
    with patch(
        "geografi.stadsbatch.berakna_horisont_for_ruta",
        side_effect=AssertionError(
            "Fas 2 horisont ska inte räknas om med tillat_horisont_vid_dem_diff"
        ),
    ):
        res_v6 = kor_stadsbatch(
            konfig_v6, objektlagring=lagring, k1_rutbyggare=_bygg_k1, skriv=lambda _: None
        )

    assert res_v6.horisont_byggda == 0
    assert res_v6.horisont_hoppade == 2
    for r in res_v5.rutor:
        # v5:s oversionerade S3-nycklar är 100 % orörda
        assert (
            lagring.rot / k1_s3_nyckel("goteborg", r.rut_id, K1_MANIFEST_FIL)
        ).read_bytes() == v5_k1_fore[r.rut_id]
        # v6 skrev sina K1/sankgraf_k2 under /v6/
        v6_k1_man = lagring.rot / k1_s3_nyckel("goteborg", r.rut_id, K1_MANIFEST_FIL, version="v6")
        assert v6_k1_man.is_file()
        assert (
            lagring.rot
            / sankgraf_k2_s3_nyckel("goteborg", r.rut_id, SANKGRAF_K2_MANIFEST_FIL, version="v6")
        ).is_file()

    rutindex_v6_fil = geo_rot / "goteborg-centrum" / "v6" / "rutindex.json"
    rutindex_v6 = json.loads(rutindex_v6_fil.read_text("utf-8"))
    assert rutindex_v6["s3_lager_versioner"] == {"k1": "v6", "sankgraf_k2": "v6"}

    man_v5 = json.loads((geo_rot / "goteborg-centrum" / "v5" / "manifest.json").read_text("utf-8"))
    man_v6 = json.loads((geo_rot / "goteborg-centrum" / "v6" / "manifest.json").read_text("utf-8"))
    assert man_v6["forberakningar"]["horisont"]["horisont_ateranvand_vid_dem_diff"] is True
    assert man_v6["forberakningar"]["horisont"]["horisont_dem_diff_rutor"] == 2

    # Samtidig S3-rutströmning för både v5 och v6 mot samma LRU-cache fungerar utan kollision
    cache_rot = tmp_path / "cache"
    bbox = (-209990.0, 6413510.0, -209810.0, 6413590.0)
    vy_v5 = sakerstall_rutor_lokalt(
        geo_rot, man_v5, bbox, lagring=lagring, cache_rot=cache_rot, synkron_stadning=True
    )
    vy_v6 = sakerstall_rutor_lokalt(
        geo_rot, man_v6, bbox, lagring=lagring, cache_rot=cache_rot, synkron_stadning=True
    )
    assert vy_v5.horisont_rot is not None and vy_v6.horisont_rot is not None
    hor_meta_v5 = json.loads((vy_v5.horisont_rot / "horisont_meta.json").read_text("utf-8"))
    hor_meta_v6 = json.loads((vy_v6.horisont_rot / "horisont_meta.json").read_text("utf-8"))
    assert "k1_dem_diff_godkand" not in hor_meta_v5
    assert hor_meta_v6.get("k1_dem_diff_godkand") is True

    # Runtime-verifiering: dagsljus._hamta_forberaknad_horisont träffar v5-horisonten på v6!
    rid0 = vy_v6.rutor_k1[0]
    rut_post0 = rutindex_v6["rutor"][rid0]
    bb0 = rut_post0["bbox_3011"]
    rut_ref = KarnaRuta(
        ruta_id=rid0,
        mapp=vy_v6.k1_rot / rid0,
        hash=str(rut_post0["k1_sha256"]),
        x_min=float(bb0[0]),
        y_min=float(bb0[1]),
        x_max=float(bb0[2]),
        y_max=float(bb0[3]),
    )
    mosaik = bygg_mosaik(vy_v6.k1_rot / rid0, (), 5.0, "medel", vegetation=False)
    scen = RutScenario(
        id="test_v6",
        nyckel="test_v6_nyckel",
        rutor=(rut_ref,),
    )
    kontext = LosarKontext(
        utmapp=tmp_path / "ut_runtime",
        scenario=scen,
        parametrar={"vegetation": False, "omsampling": "medel"},
        indata={},
        beroenden={},
        ruta=rut_ref,
        grannar=(),
    )
    from karna.paverkan import dagsljus_paverkansradie_m

    radie = dagsljus_paverkansradie_m(15.0, 10.0)
    try:
        registrera_forberaknad_horisont_mapp(vy_v6.horisont_rot)
        forb = _hamta_forberaknad_horisont(
            kontext, mosaik, dsm_sha="ny_dsm", dsm0_sha="", antal=16, radie=radie
        )
        assert forb is not None, "Förberäknad horisont ska träffa på v6 med godkänt DEM-undantag"
        assert forb[2] is True  # genvag_match
    finally:
        rensa_forberaknad_horisont()
