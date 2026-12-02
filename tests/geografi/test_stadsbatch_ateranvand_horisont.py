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
