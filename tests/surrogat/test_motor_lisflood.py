"""Enhetstester för `src/surrogat/motor_lisflood.py`."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import rasterio
from rasterio.transform import from_origin

from gemensamt.hash import sha256_fil
from lapp.kontrakt import LappOppning, ProjektLapp
from sankgraf.typer import MARKSLAG_BYGGNAD, MARKSLAG_HARDGJORT
from surrogat import (
    LISFLOOD_ENV_VAR,
    LisfloodFel,
    LisfloodMotor,
    LisfloodSaknasFel,
    MotorIndata,
    Mottagare,
    exportera_lisflood_indata,
    las_lisflood_maxdjup,
)
from surrogat.motor_lisflood import _tolka_indata_lisflood
from testsvit.k1_io import EPSG_SWEREF99_1800, GeoTransformInfo, OppningPost


def _geo(hojd: int = 6, bredd: int = 8, dx: float = 1.0) -> GeoTransformInfo:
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


class TestLisfloodMotor(unittest.TestCase):
    """Verifierar export, `.max`-inläsning, binärkontroll och mockad subprocess."""

    def test_exportera_lisflood_indata_dem_rain_par_och_sha256(self) -> None:
        geo = _geo(6, 8, dx=1.0)
        mark_z = np.arange(48, dtype=np.float32).reshape((6, 8)) + np.float32(10.0)
        mark_z[0, 1] = np.float32(np.nan)
        markslag = np.ones((6, 8), dtype=np.uint8)
        markslag[2, 3] = np.uint8(MARKSLAG_BYGGNAD)

        with tempfile.TemporaryDirectory() as tmp:
            ut = Path(tmp) / "lf_case"
            exp = exportera_lisflood_indata(
                mark_z,
                geo,
                regn_mm_h=[36.0, 72.0, 0.0],
                varaktighet_s=1200.0,
                regn_tid_s=[0.0, 600.0, 1200.0],
                ut_mapp=ut,
                markslag=markslag,
            )

            self.assertEqual(exp.dem_sha256, sha256_fil(exp.dem_fil))
            self.assertEqual(exp.rain_sha256, sha256_fil(exp.rain_fil))
            self.assertEqual(exp.par_sha256, sha256_fil(exp.par_fil))
            assert exp.bci_fil is not None and exp.bci_sha256 is not None
            self.assertEqual(exp.bci_sha256, sha256_fil(exp.bci_fil))

            dem_rader = exp.dem_fil.read_text(encoding="utf-8").splitlines()
            self.assertIn("ncols         8", dem_rader[0])
            self.assertIn("nrows         6", dem_rader[1])
            self.assertIn("xllcorner     150000.000000", dem_rader[2])
            self.assertIn("yllcorner     6576000.000000", dem_rader[3])
            self.assertIn("cellsize      1.000000", dem_rader[4])
            self.assertIn("NODATA_value  -9999.0000", dem_rader[5])

            # Nord-upp: första dataraden motsvarar rad 0 (mark_z[0, 0] == 10.0, [0, 1] == NaN)
            rad0 = dem_rader[6].split()
            self.assertEqual(rad0[0], "10.0000")
            self.assertEqual(rad0[1], "-9999.0000")
            rad2 = dem_rader[8].split()
            self.assertEqual(rad2[3], "-9999.0000")

            rain_rader = exp.rain_fil.read_text(encoding="utf-8").splitlines()
            self.assertEqual(rain_rader[1], "3 seconds")
            self.assertEqual(rain_rader[2], "36.000000 0.000")
            self.assertEqual(rain_rader[3], "72.000000 600.000")

            par_txt = exp.par_fil.read_text(encoding="utf-8")
            for nyckel in (
                "DEMfile",
                "resroot",
                "dirroot",
                "sim_time",
                "initial_tstep",
                "massint",
                "saveint",
                "fpfric",
                "rainfall",
                "bcifile",
                "acceleration",
            ):
                self.assertIn(nyckel, par_txt)

        # Skalärt regn och icke-kvadratiska celler
        icke_kvadrat = GeoTransformInfo(
            4, 4, 150000.0, 6576004.0, 1.0, 2.0, EPSG_SWEREF99_1800, "f32"
        )
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(LisfloodFel):
            exportera_lisflood_indata(
                np.ones((4, 4), dtype=np.float32),
                icke_kvadrat,
                regn_mm_h=50.0,
                varaktighet_s=600.0,
                ut_mapp=Path(tmp) / "bad",
            )

    def test_las_lisflood_maxdjup_esri_ascii_xllcorner_och_xllcenter(self) -> None:
        m = Mottagare("m1", "Punkt", e_m=150002.5, n_m=6576002.5, gransvarde_m=0.10, radie_m=0.4)
        with tempfile.TemporaryDirectory() as tmp:
            max_corner = Path(tmp) / "corner.max"
            max_corner.write_text(
                "\n".join(
                    [
                        "ncols 4",
                        "nrows 4",
                        "xllcorner 150000.0",
                        "yllcorner 6576000.0",
                        "cellsize 1.0",
                        "NODATA_value -9999",
                        "0.0 0.0 0.0 0.0",
                        "0.0 0.0 0.35 0.0",
                        "0.0 0.0 0.0 0.0",
                        "0.0 0.0 0.0 0.0",
                    ]
                ),
                encoding="utf-8",
            )
            ut1 = las_lisflood_maxdjup(max_corner, [m])
            self.assertAlmostEqual(ut1["m1"], 0.35, places=6)

            max_center = Path(tmp) / "center.max"
            max_center.write_text(
                "\n".join(
                    [
                        "NCOLS 4",
                        "NROWS 4",
                        "XLLCENTER 150000.5",
                        "YLLCENTER 6576000.5",
                        "CELLSIZE 1.0",
                        "nodata_value -9999",
                        "0.0 0.0 0.0 0.0",
                        "0.0 0.0 0.45 0.0",
                        "0.0 0.0 0.0 0.0",
                        "0.0 0.0 0.0 0.0",
                    ]
                ),
                encoding="utf-8",
            )
            ut2 = las_lisflood_maxdjup(max_center, [m])
            self.assertAlmostEqual(ut2["m1"], 0.45, places=6)

    def test_las_lisflood_maxdjup_geotiff_via_rasterio(self) -> None:
        geo = _geo(4, 4, dx=1.0)
        data = np.full((4, 4), 0.10, dtype=np.float32)
        data[1, 2] = np.float32(0.55)
        data[3, 0] = np.float32(-9999.0)

        with tempfile.TemporaryDirectory() as tmp:
            tif = Path(tmp) / "res.max.tif"
            with rasterio.open(
                tif,
                "w",
                driver="GTiff",
                height=4,
                width=4,
                count=1,
                dtype="float32",
                crs=f"EPSG:{EPSG_SWEREF99_1800}",
                transform=from_origin(geo.x_min, geo.y_max, 1.0, 1.0),
                nodata=-9999.0,
            ) as dst:
                dst.write(data, 1)

            m_ok = Mottagare("ok", "OK", 150002.5, 6576002.5, 0.20, radie_m=0.4)
            ut = las_lisflood_maxdjup(tif, [m_ok], geo=geo)
            self.assertAlmostEqual(ut["ok"], 0.55, places=6)

            m_nd = Mottagare("nd", "NoData", 150000.5, 6576000.5, 0.20, radie_m=0.4)
            with self.assertRaises(LisfloodFel):
                las_lisflood_maxdjup(tif, [m_nd], geo=geo)

    def test_las_lisflood_maxdjup_strikt_nodata_nan_utanfor_och_byggnad(self) -> None:
        geo = _geo(4, 4, dx=1.0)
        markslag = np.ones((4, 4), dtype=np.uint8)
        markslag[1, 1] = np.uint8(MARKSLAG_BYGGNAD)

        with tempfile.TemporaryDirectory() as tmp:
            max_fil = Path(tmp) / "strikt.max"
            max_fil.write_text(
                "\n".join(
                    [
                        "ncols 4",
                        "nrows 4",
                        "xllcorner 150000.0",
                        "yllcorner 6576000.0",
                        "cellsize 1.0",
                        "NODATA_value -9999.0",
                        "0.0 0.0 0.0 0.0",
                        "0.0 -9999.0 0.25 0.0",
                        "0.0 0.0 -9999.0 0.0",
                        "0.0 0.0 0.0 0.0",
                    ]
                ),
                encoding="utf-8",
            )

            # Byggnadscell med NoData + våt granne (1, 2)=0.25 -> ok när markslag ges
            m_mix = Mottagare("mix", "Mix", 150001.5, 6576002.5, 0.10, radie_m=1.1)
            ut = las_lisflood_maxdjup(max_fil, [m_mix], geo=geo, markslag=markslag)
            self.assertAlmostEqual(ut["mix"], 0.25, places=6)

            # Samma mottagare utan markslag -> träffar NoData -> LisfloodFel
            with self.assertRaises(LisfloodFel):
                las_lisflood_maxdjup(max_fil, [m_mix], geo=geo, markslag=None)

            # Enbart byggnadscell -> LisfloodFel
            m_bygg = Mottagare("bygg", "Bygg", 150001.5, 6576002.5, 0.10, radie_m=0.4)
            with self.assertRaises(LisfloodFel):
                las_lisflood_maxdjup(max_fil, [m_bygg], geo=geo, markslag=markslag)

            # Aktiv markcell med NoData (2, 2) -> LisfloodFel (aldrig 0.0)
            m_nd = Mottagare("nd", "NoDataMark", 150002.5, 6576001.5, 0.10, radie_m=0.4)
            with self.assertRaises(LisfloodFel):
                las_lisflood_maxdjup(max_fil, [m_nd], geo=geo, markslag=markslag)

            # Utanför raster -> LisfloodFel
            m_out = Mottagare("out", "Utanför", 149995.0, 6576001.5, 0.10, radie_m=0.4)
            with self.assertRaises(LisfloodFel):
                las_lisflood_maxdjup(max_fil, [m_out], geo=geo, markslag=markslag)

    def test_lisflood_saknas_fel_nar_binar_saknas(self) -> None:
        geo = _geo(4, 4, dx=1.0)
        indata = MotorIndata(
            mark_z=np.ones((4, 4), dtype=np.float32),
            osakerhet_z=np.zeros((4, 4), dtype=np.float32),
            markslag=np.ones((4, 4), dtype=np.uint8),
            geo=geo,
        )
        mottagare = [Mottagare("m1", "Punkt", 150001.5, 6576001.5, 0.10, radie_m=0.4)]
        regn = {"regn_mm_h": 50.0, "varaktighet_s": 600.0}

        with self.assertRaises(LisfloodSaknasFel):
            LisfloodMotor(binar_sokvag="obefintlig_lisflood_binar_xyz").kor(
                indata, regn, mottagare, "sha1"
            )

        with (
            mock.patch.dict(os.environ, {LISFLOOD_ENV_VAR: "/tmp/finns_inte_lisflood_xyz"}),
            self.assertRaises(LisfloodSaknasFel),
        ):
            LisfloodMotor().kor(indata, regn, mottagare, "sha2")

        with (
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch("surrogat.motor_lisflood.shutil.which", return_value=None),
        ):
            os.environ.pop(LISFLOOD_ENV_VAR, None)
            with self.assertRaises(LisfloodSaknasFel):
                LisfloodMotor().kor(indata, regn, mottagare, "sha3")

    def test_lisflood_motor_mockad_subprocess_happy_path_mass_och_timeout(self) -> None:
        geo = _geo(4, 4, dx=1.0)
        indata = MotorIndata(
            mark_z=np.full((4, 4), 10.0, dtype=np.float32),
            osakerhet_z=np.zeros((4, 4), dtype=np.float32),
            markslag=np.ones((4, 4), dtype=np.uint8),
            geo=geo,
        )
        mottagare = [Mottagare("m1", "Punkt", 150002.5, 6576002.5, 0.10, radie_m=0.4)]
        regn = {"regn_mm": 60.0, "varaktighet_min": 10.0}

        def _fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            cwd = Path(str(kwargs["cwd"]))
            ut = cwd / "utdata"
            ut.mkdir(parents=True, exist_ok=True)
            (ut / "res.max").write_text(
                "\n".join(
                    [
                        "ncols 4",
                        "nrows 4",
                        "xllcorner 150000.0",
                        "yllcorner 6576000.0",
                        "cellsize 1.0",
                        "NODATA_value -9999.0",
                        "0.0 0.0 0.0 0.0",
                        "0.0 0.0 0.31 0.0",
                        "0.0 0.0 0.0 0.0",
                        "0.0 0.0 0.0 0.0",
                    ]
                ),
                encoding="utf-8",
            )
            (ut / "res.mass").write_text(
                "Time Tstep MinTstep NumTsteps Area Vol Qin Qout Qerror Verror\n"
                "600.0 1.0 0.5 600 16.0 0.96 0.0 0.0 0.0 0.00096\n",
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

        with (
            mock.patch(
                "surrogat.motor_lisflood.shutil.which", return_value="/usr/local/bin/lisflood"
            ),
            mock.patch("surrogat.motor_lisflood.subprocess.run", side_effect=_fake_run) as run_mock,
        ):
            res = LisfloodMotor(timeout_s=45.0).kor(indata, regn, mottagare, "a" * 64)
            self.assertEqual(res.kvalitet, "2d")
            self.assertAlmostEqual(res.djup_per_mottagare_m["m1"], 0.31, places=6)
            self.assertIsNotNone(res.volymfel_rel)
            assert res.volymfel_rel is not None
            self.assertAlmostEqual(res.volymfel_rel, 0.001, places=6)
            self.assertGreaterEqual(res.kortid_s, 0.0)
            args, kwargs = run_mock.call_args
            self.assertEqual(args[0], ["/usr/local/bin/lisflood", "-v", "modell.par"])
            self.assertEqual(kwargs["timeout"], 45.0)

        with (
            mock.patch(
                "surrogat.motor_lisflood.shutil.which", return_value="/usr/local/bin/lisflood"
            ),
            mock.patch(
                "surrogat.motor_lisflood.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd="lisflood", timeout=10.0),
            ),
            self.assertRaises(LisfloodFel),
        ):
            LisfloodMotor(timeout_s=10.0).kor(indata, regn, mottagare, "b" * 64)

        with (
            mock.patch(
                "surrogat.motor_lisflood.shutil.which", return_value="/usr/local/bin/lisflood"
            ),
            mock.patch(
                "surrogat.motor_lisflood.subprocess.run",
                return_value=subprocess.CompletedProcess(["lisflood"], 2, stdout="", stderr="boom"),
            ),
            self.assertRaises(LisfloodFel),
        ):
            LisfloodMotor(timeout_s=10.0).kor(indata, regn, mottagare, "c" * 64)

    def test_ogiltiga_regnserier_kastar_lisfloodfel_inte_raka_fel(self) -> None:
        geo = _geo(4, 4, dx=1.0)
        mark_z = np.full((4, 4), 10.0, dtype=np.float32)
        markslag = np.ones((4, 4), dtype=np.uint8)
        indata = MotorIndata(
            mark_z=mark_z,
            osakerhet_z=np.zeros((4, 4), dtype=np.float32),
            markslag=markslag,
            geo=geo,
        )
        mottagare = [Mottagare("m1", "Punkt", 150002.5, 6576002.5, 0.10, radie_m=0.4)]

        # 1. exportera_lisflood_indata (_normalisera_regnrader)
        with tempfile.TemporaryDirectory() as tmp:
            export_fall: list[tuple[list[float], list[float], float | None]] = [
                ([], [], None),
                ([10.0], [0.0], None),
                ([10.0], [0.0, 600.0], None),
                ([10.0, 20.0], [600.0, 0.0], None),
                ([10.0, 20.0], [0.0, 600.0], 300.0),
            ]
            for idx, (intens, tider, dur) in enumerate(export_fall):
                with self.subTest(export_idx=idx), self.assertRaises(LisfloodFel):
                    exportera_lisflood_indata(
                        mark_z,
                        geo,
                        regn_mm_h=intens,
                        varaktighet_s=dur,
                        regn_tid_s=tider,
                        ut_mapp=Path(tmp) / f"bad_{idx}",
                    )

        # 2. LisfloodMotor.kor (_tolka_regn_lisflood)
        motor_fall: list[dict[str, object]] = [
            {"regn_tid_s": [], "regn_intensitet_mm_h": []},
            {"regn_tid_s": [0.0], "regn_intensitet_mm_h": [10.0]},
            {"regn_tid_s": [0.0, 600.0], "regn_intensitet_mm_h": [10.0]},
            {"regn_tid_s": [600.0, 0.0], "regn_intensitet_mm_h": [10.0, 20.0]},
            {
                "regn_tid_s": [0.0, 600.0],
                "regn_intensitet_mm_h": [10.0, 20.0],
                "slut_tid_s": 300.0,
            },
        ]
        with mock.patch(
            "surrogat.motor_lisflood.shutil.which", return_value="/usr/local/bin/lisflood"
        ):
            motor = LisfloodMotor()
            for idx, regn in enumerate(motor_fall):
                with self.subTest(motor_idx=idx), self.assertRaises(LisfloodFel):
                    motor.kor(indata, regn, mottagare, f"bad_regn_{idx}")

    def test_tolka_indata_och_kor_applicerar_oppningar_pa_byggnad(self) -> None:
        geo = _geo(4, 4, dx=1.0)
        mark_z = np.full((4, 4), 10.5, dtype=np.float32)
        markslag = np.ones((4, 4), dtype=np.uint8)
        # Byggnad på rad 1, kol 1..2 (y in [6576002, 6576003], x in [150001, 150003])
        mark_z[1, 1:3] = 20.0
        markslag[1, 1:3] = np.uint8(MARKSLAG_BYGGNAD)

        oppning = OppningPost(
            typ="port",
            bredd_m=1.2,
            botten_rh2000=10.0,
            kalla="port",
            koordinater=((150001.5, 6576001.5), (150001.5, 6576003.5)),
        )
        indata_med_opp = MotorIndata(
            mark_z=mark_z,
            osakerhet_z=np.zeros((4, 4), dtype=np.float32),
            markslag=markslag,
            geo=geo,
            oppningar=(oppning,),
        )

        # _tolka_indata_lisflood bränner in öppningen i (mark_z, markslag)
        eff_z, eff_slag, _ = _tolka_indata_lisflood(indata_med_opp)
        assert eff_slag is not None
        self.assertEqual(int(eff_slag[1, 1]), MARKSLAG_HARDGJORT)
        self.assertAlmostEqual(float(eff_z[1, 1]), 10.0, places=5)
        self.assertEqual(int(eff_slag[1, 2]), MARKSLAG_BYGGNAD)

        # Tuple (bas_indata, ProjektLapp med LappOppning) bränner också in öppningen
        bas_utan_opp = MotorIndata(
            mark_z=mark_z,
            osakerhet_z=np.zeros((4, 4), dtype=np.float32),
            markslag=markslag,
            geo=geo,
        )
        lapp_med_opp = ProjektLapp(
            lapp_id="lapp_port",
            bas_recept=("0" * 64,),
            oppningar_nya=(
                LappOppning(
                    oppning_id="port_1",
                    typ="port",
                    koordinater=((150001.5, 6576001.5), (150001.5, 6576003.5)),
                    bredd_m=1.2,
                    botten_rh2000=10.0,
                ),
            ),
        )
        tup_z, tup_slag, _ = _tolka_indata_lisflood((bas_utan_opp, lapp_med_opp))
        assert tup_slag is not None
        self.assertEqual(int(tup_slag[1, 1]), MARKSLAG_HARDGJORT)
        self.assertAlmostEqual(float(tup_z[1, 1]), 10.0, places=5)

        # LisfloodMotor.kor exporterar öppningen som aktiv markcell (10.0000, ej -9999.0000)
        captured_dem: list[str] = []

        def _fake_run_opp(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            cwd = Path(str(kwargs["cwd"]))
            captured_dem.append((cwd / "modell.dem").read_text(encoding="utf-8"))
            ut = cwd / "utdata"
            ut.mkdir(parents=True, exist_ok=True)
            (ut / "res.max").write_text(
                "\n".join(
                    [
                        "ncols 4",
                        "nrows 4",
                        "xllcorner 150000.0",
                        "yllcorner 6576000.0",
                        "cellsize 1.0",
                        "NODATA_value -9999.0",
                        "0.0 0.0 0.0 0.0",
                        "0.0 0.18 -9999.0 0.0",
                        "0.0 0.0 0.0 0.0",
                        "0.0 0.0 0.0 0.0",
                    ]
                ),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

        m_port = [Mottagare("port", "Port", 150001.5, 6576002.5, 0.10, radie_m=0.4)]
        with (
            mock.patch(
                "surrogat.motor_lisflood.shutil.which", return_value="/usr/local/bin/lisflood"
            ),
            mock.patch("surrogat.motor_lisflood.subprocess.run", side_effect=_fake_run_opp),
        ):
            res = LisfloodMotor().kor(
                indata_med_opp, {"regn_mm": 40.0, "varaktighet_min": 10.0}, m_port, "opp_sha"
            )
        self.assertAlmostEqual(res.djup_per_mottagare_m["port"], 0.18, places=6)
        dem_rader = captured_dem[0].splitlines()
        rad1 = dem_rader[7].split()
        self.assertEqual(rad1[1], "10.0000")
        self.assertEqual(rad1[2], "-9999.0000")
