"""Enhetstester för `src/surrogat/motor_floden.py` inklusive testsvit/A1_enkel_sanka."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np

from lapp.kontrakt import HojdYta, ProjektLapp
from lapp.tillampa import tillampa_lapp
from markmodell.byggnadsregister import ByggnadsPost, skriv_byggnader_gpkg
from sankgraf.typer import MARKSLAG_BYGGNAD
from surrogat import FlodenMotor, MotorIndata, Mottagare, SurrogatFel
from testsvit.k1_io import EPSG_SWEREF99_1800, GeoTransformInfo, skriv_geotiff
from vatten.blaytor import k1_filer, las_k1

_REPO_ROT = Path(__file__).resolve().parents[2]
_A1_INDATA = _REPO_ROT / "testsvit" / "A1_enkel_sanka" / "indata"


def _syntetisk_geo(hojd: int = 20, bredd: int = 20, dx: float = 1.0) -> GeoTransformInfo:
    return GeoTransformInfo(
        bredd=bredd,
        hojd=hojd,
        x_min=150000.0,
        y_max=6576000.0 + hojd * dx,
        pixelstorlek_x=dx,
        pixelstorlek_y=dx,
        epsg=EPSG_SWEREF99_1800,
        dtype="float32",
    )


class TestFlodenMotor(unittest.TestCase):
    """Verifierar `FlodenMotor` i lägena `'statisk'` och `'2d'` mot facit och kantfall."""

    def test_a1_enkel_sanka_statisk_och_2d(self) -> None:
        k1 = las_k1(k1_filer(_A1_INDATA))
        mottagare = [
            Mottagare(
                mottagare_id="sanka_centrum",
                namn="Sänka centrum",
                e_m=150007.625,
                n_m=6576007.375,
                gransvarde_m=0.20,
                radie_m=0.5,
            )
        ]

        motor_stat = FlodenMotor("statisk")
        res_300 = motor_stat.kor(k1, {"regn_mm": 300.0}, mottagare, "a1_stat_300")
        self.assertIsNotNone(res_300.volymfel_rel)
        assert res_300.volymfel_rel is not None
        self.assertLess(res_300.volymfel_rel, 1e-12)
        self.assertAlmostEqual(res_300.djup_per_mottagare_m["sanka_centrum"], 0.50, delta=1e-5)
        self.assertGreater(res_300.kortid_s, 0.0)

        res_72 = motor_stat.kor(k1, {"regn_mm": 72.0}, mottagare, "a1_stat_72")
        assert res_72.volymfel_rel is not None
        self.assertLess(res_72.volymfel_rel, 1e-12)
        self.assertAlmostEqual(res_72.djup_per_mottagare_m["sanka_centrum"], 0.15939, delta=1e-3)

        motor_2d = FlodenMotor("2d", subgrid_faktor=2)
        res_2d_72 = motor_2d.kor(
            k1,
            {
                "regn_tid_s": [0.0, 3600.0],
                "regn_intensitet_mm_h": [72.0, 72.0],
                "slut_tid_s": 3700.0,
            },
            mottagare,
            "a1_2d_72",
        )
        assert res_2d_72.volymfel_rel is not None
        self.assertLess(res_2d_72.volymfel_rel, 1e-12)
        self.assertAlmostEqual(
            res_2d_72.djup_per_mottagare_m["sanka_centrum"],
            res_72.djup_per_mottagare_m["sanka_centrum"],
            delta=0.01,
        )
        self.assertGreater(res_2d_72.kortid_s, 0.0)

        res_2d_300 = motor_2d.kor(
            k1,
            {"regn_mm": 300.0, "varaktighet_min": 10.0, "slut_tid_s": 1200.0},
            mottagare,
            "a1_2d_300",
        )
        assert res_2d_300.volymfel_rel is not None
        self.assertLess(res_2d_300.volymfel_rel, 1e-12)
        djup_2d_300 = res_2d_300.djup_per_mottagare_m["sanka_centrum"]
        self.assertGreaterEqual(djup_2d_300, 0.49)
        self.assertLessEqual(djup_2d_300, 0.65)

    def test_lokal_cache_uppdaterar_endast_mal_sanka_och_matchar_full_ombyggnad(self) -> None:
        geo = _syntetisk_geo(20, 20, dx=1.0)
        mark_z = np.full((20, 20), 10.15, dtype=np.float32)
        # Vänster sänka (kol 2..7, rad 6..13) och höger sänka (kol 12..17, rad 6..13)
        mark_z[6:14, 2:8] = 10.0
        mark_z[6:14, 12:18] = 10.0
        osak = np.full((20, 20), 0.05, dtype=np.float32)
        slag = np.ones((20, 20), dtype=np.uint8)
        bas_sha = "b" * 64
        bas_indata = MotorIndata(mark_z=mark_z, osakerhet_z=osak, markslag=slag, geo=geo)

        # Sänk botten i höger sänka med 0.4 m via ProjektLapp (ökar maxdjupet från 0.15 till 0.55 m)
        lapp = ProjektLapp(
            lapp_id="lapp_hoger",
            bas_recept=(bas_sha,),
            hojdytor=(
                HojdYta(
                    yta_id="hoger_sanka",
                    polygon=(
                        (150012.0, 6576006.0),
                        (150018.0, 6576006.0),
                        (150018.0, 6576014.0),
                        (150012.0, 6576014.0),
                    ),
                    delta_m=-0.4,
                ),
            ),
        )
        till = tillampa_lapp(mark_z, osak, slag, geo, lapp, bas_recept_sha256=bas_sha)

        mottagare = [
            Mottagare("vanster", "Vänster", 150005.5, 6576010.5, 0.20, radie_m=0.5),
            Mottagare("hoger", "Höger", 150015.5, 6576010.5, 0.20, radie_m=0.5),
        ]

        motor_cachad = FlodenMotor("statisk", persistens_faktor=2.0)
        motor_cachad.forbered_bas(bas_indata, bas_recept_sha256=bas_sha)
        res_cachad = motor_cachad.kor(till, {"regn_mm": 500.0}, mottagare, "p1")

        motor_full = FlodenMotor("statisk", persistens_faktor=2.0)
        res_full = motor_full.kor(till, {"regn_mm": 500.0}, mottagare, "p1")

        self.assertAlmostEqual(
            res_cachad.djup_per_mottagare_m["vanster"],
            res_full.djup_per_mottagare_m["vanster"],
            delta=1e-6,
        )
        self.assertAlmostEqual(
            res_cachad.djup_per_mottagare_m["hoger"],
            res_full.djup_per_mottagare_m["hoger"],
            delta=1e-6,
        )
        self.assertAlmostEqual(res_cachad.djup_per_mottagare_m["vanster"], 0.15, delta=1e-4)
        self.assertGreater(
            res_cachad.djup_per_mottagare_m["hoger"],
            res_cachad.djup_per_mottagare_m["vanster"] + 0.30,
        )

    def test_byggnad_nan_takvatten_och_ogiltiga_regnparametrar(self) -> None:
        geo = _syntetisk_geo(12, 12, dx=1.0)
        mark_z = np.full((12, 12), 11.0, dtype=np.float32)
        mark_z[4:8, 4:8] = 10.0
        osak = np.zeros((12, 12), dtype=np.float32)
        slag = np.ones((12, 12), dtype=np.uint8)
        # Stor byggnad i kanten som avleder takvatten till sänkan (med takvatten=True)
        slag[2:4, 4:8] = np.uint8(MARKSLAG_BYGGNAD)

        indata = MotorIndata(mark_z=mark_z, osakerhet_z=osak, markslag=slag, geo=geo)
        m_sanka = Mottagare("sanka", "Sänka", 150005.5, 6576005.5, 0.10, radie_m=0.5)
        m_bygg = Mottagare("bygg", "Byggnad", 150005.5, 6576009.5, 0.10, radie_m=0.0)
        m_kant = Mottagare("kant", "Byggnad+mark", 150005.5, 6576008.5, 0.10, radie_m=1.2)

        res_med_tak = FlodenMotor("statisk", takvatten=True).kor(
            indata, {"regn_mm": 60.0}, [m_sanka, m_kant], "tak_1"
        )
        res_utan_tak = FlodenMotor("statisk", takvatten=False).kor(
            indata, {"regn_mm": 60.0}, [m_sanka, m_kant], "tak_0"
        )
        self.assertGreater(
            res_med_tak.djup_per_mottagare_m["sanka"],
            res_utan_tak.djup_per_mottagare_m["sanka"],
        )
        self.assertGreater(res_med_tak.djup_per_mottagare_m["kant"], 0.0)

        with self.assertRaises(SurrogatFel):
            FlodenMotor("statisk").kor(indata, {"regn_mm": 60.0}, [m_bygg], "bygg_fel")

        mark_nan = mark_z.copy()
        mark_nan[6, 5] = np.float32(np.nan)
        indata_nan = MotorIndata(mark_z=mark_nan, osakerhet_z=osak, markslag=slag, geo=geo)
        with self.assertRaises(SurrogatFel):
            FlodenMotor("statisk").kor(indata_nan, {"regn_mm": 60.0}, [m_sanka], "nan_fel")

        with self.assertRaises(SurrogatFel):
            FlodenMotor("2d").kor(indata, {"regn_mm": 60.0}, [m_sanka], "saknar_varaktighet")

        with self.assertRaises(SurrogatFel):
            FlodenMotor("2d").kor(
                indata,
                {"regn_mm": 60.0, "varaktighet_min": 10.0, "initialforlust_mm": 2.0},
                [m_sanka],
                "saknar_jordart",
            )

    def test_ogiltig_regnserie_och_okand_jordart_kastar_surrogatfel(self) -> None:
        geo = _syntetisk_geo(8, 8, dx=1.0)
        mark_z = np.full((8, 8), 10.5, dtype=np.float32)
        mark_z[2:6, 2:6] = 10.0
        indata = MotorIndata(
            mark_z=mark_z,
            osakerhet_z=np.zeros((8, 8), dtype=np.float32),
            markslag=np.ones((8, 8), dtype=np.uint8),
            geo=geo,
        )
        m = [Mottagare("sanka", "Sänka", 150003.5, 6576003.5, 0.10, radie_m=0.4)]

        ogiltiga_serier: list[dict[str, object]] = [
            {"regn_tid_s": [], "regn_intensitet_mm_h": []},
            {"regn_tid_s": [0.0], "regn_intensitet_mm_h": [10.0]},
            {"regn_tid_s": [0.0, 600.0], "regn_intensitet_mm_h": [10.0]},
            {"regn_tid_s": [600.0, 0.0], "regn_intensitet_mm_h": [10.0, 20.0]},
        ]
        for kvalitet in ("statisk", "2d"):
            motor = FlodenMotor(kvalitet)
            for idx, regn in enumerate(ogiltiga_serier):
                with self.subTest(kvalitet=kvalitet, idx=idx), self.assertRaises(SurrogatFel):
                    motor.kor(indata, regn, m, f"ogiltig_{kvalitet}_{idx}")

        with self.assertRaises(SurrogatFel):
            FlodenMotor("2d").kor(
                indata,
                {
                    "regn_tid_s": [0.0, 600.0],
                    "regn_intensitet_mm_h": [20.0, 20.0],
                    "slut_tid_s": 300.0,
                },
                m,
                "slut_fore_regnslut",
            )

        with self.assertRaises(SurrogatFel):
            FlodenMotor("2d").kor(
                indata,
                {
                    "regn_mm": 40.0,
                    "varaktighet_min": 10.0,
                    "initialforlust_mm": 1.0,
                    "jordart": "okand_jordart_xyz",
                },
                m,
                "okand_jordart",
            )

    def test_k1_v2_takvatten_bevaras_for_cachad_lapp_statisk_och_2d(self) -> None:
        h, b = 16, 16
        dx = 1.0
        x_min, y_max = 150000.0, 6576016.0
        y_min = y_max - h * dx

        # Långsträckt byggnad i mitten: kol 4..12 (8 m), rad 6..10 (4 m).
        # Västsänka vid kortsidan (kol 2..4, rad 6..10) omgiven av 10.5-vall medan övrig mark
        # ligger på 10.4 (så långsidornas takvatten rinner bort, inte in i västsänkan).
        # Västsänkan får då takvatten endast om `byggnader.gpkg` (`takform="platt"`) används.
        mark_z = np.full((h, b), 10.4, dtype=np.float32)
        mark_z[5:11, 1:4] = 10.5
        mark_z[6:10, 2:4] = 10.0
        mark_z[6:10, 4:12] = 20.0
        osak = np.zeros((h, b), dtype=np.float32)
        slag = np.ones((h, b), dtype=np.uint8)
        slag[6:10, 4:12] = np.uint8(MARKSLAG_BYGGNAD)

        bygg_poly = (
            (150004.0, 6576006.0),
            (150012.0, 6576006.0),
            (150012.0, 6576010.0),
            (150004.0, 6576010.0),
        )
        bygg_post = ByggnadsPost(
            byggnad_id="hus_platt",
            polygon=bygg_poly,
            takhojd_rh2000=20.0,
            markhojd_rh2000=10.5,
            hojd_m=9.5,
            kalla="test",
            takform="platt",
            hojdkalla="kalla_tak",
        )

        m_kortsida = [
            Mottagare("kortsida", "Kortsida sänka", 150003.5, 6576008.0, 0.08, radie_m=0.5)
        ]

        with tempfile.TemporaryDirectory() as tmp:
            k1_mapp = Path(tmp) / "k1_v2"
            k1_mapp.mkdir(parents=True, exist_ok=True)
            skriv_geotiff(k1_mapp / "mark.tif", mark_z, x_min=x_min, y_max=y_max, pixelstorlek=dx)
            skriv_geotiff(
                k1_mapp / "osakerhet.tif", osak, x_min=x_min, y_max=y_max, pixelstorlek=dx
            )
            skriv_geotiff(k1_mapp / "markslag.tif", slag, x_min=x_min, y_max=y_max, pixelstorlek=dx)
            skriv_byggnader_gpkg(
                k1_mapp / "byggnader.gpkg",
                [bygg_post],
                (x_min, y_min, x_min + b * dx, y_max),
            )

            k1 = las_k1(k1_filer(k1_mapp))
            bas_sha = "f" * 64

            # Lapp med noll-delta och en med minimal markändring i hörn (långt från hus/sänka)
            lapp_noll = ProjektLapp(
                lapp_id="noll_delta",
                bas_recept=(bas_sha,),
                hojdytor=(
                    HojdYta(
                        yta_id="horn_noll",
                        polygon=(
                            (150013.0, 6576013.0),
                            (150015.0, 6576013.0),
                            (150015.0, 6576015.0),
                            (150013.0, 6576015.0),
                        ),
                        delta_m=0.0,
                    ),
                ),
            )
            lapp_horn = ProjektLapp(
                lapp_id="horn_liten",
                bas_recept=(bas_sha,),
                hojdytor=(
                    HojdYta(
                        yta_id="horn_hojd",
                        polygon=(
                            (150013.0, 6576013.0),
                            (150015.0, 6576013.0),
                            (150015.0, 6576015.0),
                            (150013.0, 6576015.0),
                        ),
                        delta_m=0.02,
                    ),
                ),
            )
            till_noll = tillampa_lapp(
                k1.mark_z, k1.osakerhet_z, k1.markslag, k1.geo, lapp_noll, bas_recept_sha256=bas_sha
            )
            till_horn = tillampa_lapp(
                k1.mark_z, k1.osakerhet_z, k1.markslag, k1.geo, lapp_horn, bas_recept_sha256=bas_sha
            )

            # Utan k1_mapp (TAKFORM_OKAND -> inget takvatten till kortsidan)
            utan_gpkg = MotorIndata(
                mark_z=k1.mark_z, osakerhet_z=k1.osakerhet_z, markslag=k1.markslag, geo=k1.geo
            )

            motor_stat = FlodenMotor("statisk")
            res_stat_bas = motor_stat.kor(k1, {"regn_mm": 50.0}, m_kortsida, "stat_bas")
            res_stat_utan_gpkg = motor_stat.kor(
                utan_gpkg, {"regn_mm": 50.0}, m_kortsida, "stat_utan"
            )
            motor_stat.forbered_bas(k1, bas_recept_sha256=bas_sha)
            res_stat_noll = motor_stat.kor(till_noll, {"regn_mm": 50.0}, m_kortsida, "stat_noll")
            res_stat_horn = motor_stat.kor(till_horn, {"regn_mm": 50.0}, m_kortsida, "stat_horn")

            self.assertGreater(
                res_stat_bas.djup_per_mottagare_m["kortsida"],
                res_stat_utan_gpkg.djup_per_mottagare_m["kortsida"] + 0.01,
            )
            self.assertAlmostEqual(
                res_stat_noll.djup_per_mottagare_m["kortsida"],
                res_stat_bas.djup_per_mottagare_m["kortsida"],
                delta=1e-6,
            )
            self.assertAlmostEqual(
                res_stat_horn.djup_per_mottagare_m["kortsida"],
                res_stat_bas.djup_per_mottagare_m["kortsida"],
                delta=1e-6,
            )

            motor_2d = FlodenMotor("2d")
            regn_2d = {"regn_mm": 50.0, "varaktighet_min": 10.0, "slut_tid_s": 900.0}
            res_2d_bas = motor_2d.kor(k1, regn_2d, m_kortsida, "2d_bas")
            res_2d_utan_gpkg = motor_2d.kor(utan_gpkg, regn_2d, m_kortsida, "2d_utan")
            motor_2d.forbered_bas(k1, bas_recept_sha256=bas_sha)
            res_2d_noll = motor_2d.kor(till_noll, regn_2d, m_kortsida, "2d_noll")

            self.assertGreater(
                res_2d_bas.djup_per_mottagare_m["kortsida"],
                res_2d_utan_gpkg.djup_per_mottagare_m["kortsida"] + 0.01,
            )
            self.assertAlmostEqual(
                res_2d_noll.djup_per_mottagare_m["kortsida"],
                res_2d_bas.djup_per_mottagare_m["kortsida"],
                delta=1e-6,
            )
