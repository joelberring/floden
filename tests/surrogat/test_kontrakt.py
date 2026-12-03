"""Enhetstester och kontraktsverifiering för `src/surrogat/kontrakt.py`."""

from __future__ import annotations

import json
import math
import unittest
from dataclasses import FrozenInstanceError
from typing import Any

import numpy as np

from surrogat import (
    BESKED_ETIKETTER,
    MARKSLAG_BYGGNAD,
    ByggbarhetsVillkor,
    DesignRum,
    FlodenMotor,
    LisfloodMotor,
    MotorIndata,
    MotorResultat,
    MottagarBesked,
    Mottagare,
    ParameterSpec,
    RasterUnderlag,
    SkyfallsMotor,
    SurrogatFel,
    SurrogatModell,
    UrvalsStrategi,
    extrahera_mottagardjup,
    klassificera_besked,
    skapa_mottagarbesked,
)
from testsvit.k1_io import EPSG_SWEREF99_1800, GeoTransformInfo


def _skapa_geo(hojd: int = 10, bredd: int = 10, dx: float = 1.0) -> GeoTransformInfo:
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


class TestKontrakt(unittest.TestCase):
    """Testar oföränderliga datatyper, NaN/bool-avvisning, klassificering och protokoll."""

    def test_mottagare_validering_oforanderlighet_och_json(self) -> None:
        m = Mottagare(
            mottagare_id="  m1 ",
            namn=" Förskola ",
            e_m=150005.0,
            n_m=6576005.0,
            gransvarde_m=0.10,
            radie_m=2.0,
            kategori="kanslig",
        )
        self.assertEqual(m.mottagare_id, "m1")
        self.assertEqual(m.namn, "Förskola")
        payload = json.loads(json.dumps(m.till_dict()))
        self.assertEqual(payload["gransvarde_m"], 0.10)
        self.assertEqual(payload["kategori"], "kanslig")

        with self.assertRaises(FrozenInstanceError):
            m.gransvarde_m = 0.20  # type: ignore[misc]

        for ogiltig in (math.nan, math.inf, -math.inf, True, np.bool_(True), "1.0", None):
            with self.assertRaises(SurrogatFel):
                Mottagare("m1", "Namn", ogiltig, 6576005.0, 0.10)  # type: ignore[arg-type]
        with self.assertRaises(SurrogatFel):
            Mottagare("m1", "Namn", 150000.0, 6576005.0, -0.01)
        with self.assertRaises(SurrogatFel):
            Mottagare("m1", "Namn", 150000.0, 6576005.0, 0.10, radie_m=-1.0)
        with self.assertRaises(SurrogatFel):
            Mottagare(" ", "Namn", 150000.0, 6576005.0, 0.10)

    def test_parameterspec_validering_och_nivaer(self) -> None:
        p = ParameterSpec(
            namn="magasin_djup",
            enhet="m",
            min_varde=0.0,
            max_varde=1.5,
            roll="magasin_djup_m",
            nivaer=(0.0, 0.5, 1.0, 1.5),
            mal_id="mag_1",
        )
        self.assertEqual(json.loads(json.dumps(p.till_dict()))["nivaer"], [0.0, 0.5, 1.0, 1.5])

        with self.assertRaises(SurrogatFel):
            ParameterSpec("x", "m", 2.0, 1.0, "vall_hojd_m")
        with self.assertRaises(SurrogatFel):
            ParameterSpec("x", "m", 0.0, 1.0, "vall_hojd_m", nivaer=(0.0, 0.5, 0.5))
        with self.assertRaises(SurrogatFel):
            ParameterSpec("x", "m", 0.0, 1.0, "vall_hojd_m", nivaer=(0.0, 1.2))
        with self.assertRaises(SurrogatFel):
            ParameterSpec("x", "m", False, 1.0, "vall_hojd_m")  # type: ignore[arg-type]
        with self.assertRaises(SurrogatFel):
            ParameterSpec("x", "m", 0.0, math.nan, "vall_hojd_m")

    def test_byggbarhetsvillkor_linjar_funktion_och_strikt_nan(self) -> None:
        lin = ByggbarhetsVillkor(
            namn="total_schakt",
            beskrivning="x1 + 2*x2 <= 3.0",
            koefficienter={"x1": 1.0, "x2": 2.0},
            max_summa=3.0,
        )
        self.assertTrue(lin.utvardera({"x1": 1.0, "x2": 1.0}))
        self.assertFalse(lin.utvardera({"x1": 1.1, "x2": 1.0}))
        self.assertEqual(json.loads(json.dumps(lin.till_dict()))["typ"], "linjar")

        with self.assertRaises(SurrogatFel):
            lin.utvardera({"x1": math.nan, "x2": 1.0})
        with self.assertRaises(SurrogatFel):
            lin.utvardera({"x1": True, "x2": 1.0})  # type: ignore[dict-item]
        with self.assertRaises(SurrogatFel):
            lin.utvardera({"x1": 1.0})

        kombi = ByggbarhetsVillkor(
            namn="kombi",
            beskrivning="linjär + paritet",
            kontroll=lambda pt: pt["x1"] >= 0.0,
            koefficienter={"x1": 1.0},
            max_summa=2.0,
        )
        self.assertTrue(kombi.utvardera({"x1": 1.5}))
        self.assertFalse(kombi.utvardera({"x1": -0.5}))
        self.assertEqual(kombi.till_dict()["typ"], "kombinerad")

        with self.assertRaises(SurrogatFel):
            ByggbarhetsVillkor(namn="tom", beskrivning="saknar villkor")
        with self.assertRaises(SurrogatFel):
            ByggbarhetsVillkor(namn="halv", beskrivning="halvt linjärt", koefficienter={"x": 1.0})

    def test_klassificera_besked_och_mottagarbesked(self) -> None:
        self.assertEqual(klassificera_besked(0.01, 0.099, 0.10), "under")
        self.assertEqual(klassificera_besked(0.10, 0.10, 0.10), "over")
        self.assertEqual(klassificera_besked(0.12, 0.25, 0.10), "over")
        self.assertEqual(klassificera_besked(0.05, 0.10, 0.10), "osakert")
        self.assertEqual(klassificera_besked(0.05, 0.15, 0.10), "osakert")

        besked = skapa_mottagarbesked("m1", 0.05, 0.15, 0.10)
        self.assertIsInstance(besked, MottagarBesked)
        self.assertEqual(besked.status, "osakert")
        self.assertEqual(besked.etikett, BESKED_ETIKETTER["osakert"])
        self.assertEqual(json.loads(json.dumps(besked.till_dict()))["status"], "osakert")

        with self.assertRaises(SurrogatFel):
            klassificera_besked(0.20, 0.10, 0.15)
        with self.assertRaises(SurrogatFel):
            klassificera_besked(math.nan, 0.10, 0.10)
        with self.assertRaises(SurrogatFel):
            MottagarBesked("m1", 0.01, 0.05, 0.10, "over", "Fel status")

    def test_motor_resultat_oforanderlig_och_strikt(self) -> None:
        res = MotorResultat(
            motor_namn="floden_statisk",
            kvalitet="statisk",
            punkt_sha256="a" * 64,
            djup_per_mottagare_m={"m1": 0.12},
            kortid_s=0.25,
            volymfel_rel=1e-13,
            varningar=("obs",),
        )
        self.assertEqual(res.djup_per_mottagare_m["m1"], 0.12)
        with self.assertRaises(TypeError):
            res.djup_per_mottagare_m["m1"] = 0.0  # type: ignore[index]
        self.assertEqual(json.loads(json.dumps(res.till_dict()))["kortid_s"], 0.25)

        with self.assertRaises(SurrogatFel):
            MotorResultat("m", "statisk", "abc", {"m1": math.nan}, 0.1)
        with self.assertRaises(SurrogatFel):
            MotorResultat("m", "statisk", "abc", {"m1": -0.01}, 0.1)

    def test_extrahera_mottagardjup_byggnad_nan_och_granser(self) -> None:
        geo = _skapa_geo(6, 6, dx=1.0)
        djup = np.zeros((6, 6), dtype=np.float32)
        markslag = np.ones((6, 6), dtype=np.uint8)

        # Byggnadscell med NaN bredvid våt markcell (rad=2, kol=2 är byggnad, (2, 3) är våt mark)
        markslag[2, 2] = np.uint8(MARKSLAG_BYGGNAD)
        djup[2, 2] = np.float32(np.nan)
        djup[2, 3] = np.float32(0.42)

        m_overlap = Mottagare(
            "m_over",
            "Överlapp",
            e_m=150002.5,  # centrum på kol=2 (byggnad)
            n_m=6576003.5,  # centrum på rad=2
            gransvarde_m=0.10,
            radie_m=1.2,
        )
        ut = extrahera_mottagardjup(djup, markslag, geo, [m_overlap])
        self.assertAlmostEqual(ut["m_over"], 0.42, places=6)

        # radie_m=0.0 mitt i byggnadscell -> SurrogatFel
        m_bygg = Mottagare(
            "m_bygg", "På tak", e_m=150002.5, n_m=6576003.5, gransvarde_m=0.10, radie_m=0.0
        )
        with self.assertRaises(SurrogatFel):
            extrahera_mottagardjup(djup, markslag, geo, [m_bygg])

        # Markcell med NaN -> SurrogatFel
        djup_nan = djup.copy()
        djup_nan[2, 3] = np.float32(np.nan)
        with self.assertRaises(SurrogatFel):
            extrahera_mottagardjup(djup_nan, markslag, geo, [m_overlap])

        # Utanför rasterutbredning -> SurrogatFel
        m_utanfor = Mottagare("m_out", "Utanför", e_m=149999.0, n_m=6576003.5, gransvarde_m=0.10)
        with self.assertRaises(SurrogatFel):
            extrahera_mottagardjup(djup, markslag, geo, [m_utanfor])

        # Liten radie som inte träffar något cellcentrum -> SurrogatFel (ingen tyst expansion)
        m_liten = Mottagare(
            "m_tiny", "Liten", e_m=150001.0, n_m=6576001.0, gransvarde_m=0.10, radie_m=0.2
        )
        with self.assertRaises(SurrogatFel):
            extrahera_mottagardjup(djup, markslag, geo, [m_liten])

    def test_runtime_protokoll_efterlevnad(self) -> None:
        geo = _skapa_geo(4, 4, dx=1.0)
        indata = MotorIndata(
            mark_z=np.ones((4, 4), dtype=np.float32),
            osakerhet_z=np.zeros((4, 4), dtype=np.float32),
            markslag=np.ones((4, 4), dtype=np.uint8),
            geo=geo,
        )
        self.assertIsInstance(indata, RasterUnderlag)
        self.assertIsInstance(FlodenMotor("statisk"), SkyfallsMotor)
        self.assertIsInstance(FlodenMotor("2d"), SkyfallsMotor)
        self.assertIsInstance(LisfloodMotor(), SkyfallsMotor)

        class _DummyRum:
            parametrar = (ParameterSpec("a", "m", 0.0, 1.0, "vall_hojd_m"),)
            villkor = ()

        class _DummyUrval:
            namn = "dummy"

            def valj_punkter(self, mall: DesignRum, antal: int) -> list[dict[str, float]]:
                return []

        class _DummyModell:
            namn = "dummy"

            def anpassa(
                self,
                punkter: Any,
                mal_djup_m: Any,
                *,
                bas_djup_m: Any = None,
            ) -> None:
                return None

            def prediktera(
                self,
                punkter: Any,
                *,
                bas_djup_m: Any = None,
            ) -> list[tuple[float, float]]:
                return []

        self.assertIsInstance(_DummyRum(), DesignRum)
        self.assertIsInstance(_DummyUrval(), UrvalsStrategi)
        self.assertIsInstance(_DummyModell(), SurrogatModell)
