"""Enhetstester för årsmedel (L_den, Met. statistics och väderklassviktning)."""

from __future__ import annotations

import math
import unittest
from typing import Any, cast

import numpy as np

from buller.nord2000.arsmedel import (
    PeriodStatistik,
    VaderklassBas,
    berakna_arsmedel_rak_vag,
    berakna_lden_db,
    las_met_statistik,
)
from buller.testfall.format import N2kFall, Terrangdata
from buller.typer import ANTAL_BAND, BullerFel, Flyttal, Terrangprofil, Vader


class _KonstantKarna:
    namn = "test-konstant"
    nord2000_konform = False

    def overforing_db(self, profil: Terrangprofil, vader: Vader) -> Flyttal:
        return np.full(ANTAL_BAND, -50.0, dtype=np.float64)


class _KonstantEmission:
    @property
    def delkallhojder_m(self) -> tuple[float, ...]:
        return (0.01,)

    def ljudeffekt_db(
        self,
        trafik: object,
        segment_langd_m: float,
        period_s: float,
        delkallhojder_m: object = None,
        forhallanden: object = None,
    ) -> Flyttal:
        return np.full((1, ANTAL_BAND), 100.0, dtype=np.float64)


def _syntetisk_met_statistik() -> list[list[str]]:
    """Minsta möjliga giltiga `Met. statistics` med 9 tabeller och 4 riktningar (0–270°)."""
    rader: list[list[str]] = []
    for _ in range(3):  # andel (%) dag, kväll, natt
        rader.append(["Direction", "0", "90", "180", "270"])
        rader.append(["M1", "0", "0", "0", "0"])
        rader.append(["M3", "60", "40", "20", "80"])
        rader.append(["M8", "40", "60", "80", "20"])
        rader.append([])
    for _ in range(3):  # temperatur (°C)
        rader.append(["Direction", "0", "90", "180", "270"])
        rader.append(["M1", "", "", "", ""])
        rader.append(["M3", "10", "12", "14", "8"])
        rader.append(["M8", "15", "15", "15", "15"])
        rader.append([])
    for _ in range(3):  # relativ fuktighet (%)
        rader.append(["Direction", "0", "90", "180", "270"])
        rader.append(["M1", "", "", "", ""])
        rader.append(["M3", "70", "75", "80", "65"])
        rader.append(["M8", "80", "80", "80", "80"])
        rader.append([])
    return rader


class TestArsmedel(unittest.TestCase):
    def test_lden_exakt_analytiskt_svar(self) -> None:
        # Konstant nivå 60 dB hela dygnet ger 60 + 10·lg((12 + 3·10^0,5 + 9·10)/24) ≈ 66,67 dB.
        lden = float(berakna_lden_db(60.0, 60.0, 60.0))
        vantat = 60.0 + 10.0 * math.log10((12.0 + 3.0 * math.sqrt(10.0) + 90.0) / 24.0)
        self.assertAlmostEqual(lden, vantat, places=12)

    def test_lden_vektor_och_ogiltiga_timmar(self) -> None:
        v = berakna_lden_db(
            np.full(ANTAL_BAND, 50.0), np.full(ANTAL_BAND, 50.0), np.full(ANTAL_BAND, 50.0)
        )
        self.assertEqual(v.shape, (ANTAL_BAND,))
        with self.assertRaises(BullerFel):
            berakna_lden_db(50.0, 50.0, 50.0, timmar=(12.0, 4.0, 9.0))

    def test_las_met_statistik_och_cirkular_interpolation(self) -> None:
        met = las_met_statistik(_syntetisk_met_statistik())
        self.assertEqual(met.aktiva_klasser(), ("M3", "M8"))
        # Mitt mellan 270° och 0° (315°): M3 = (0,8 + 0,6)/2 = 0,7; temp = (8 + 10)/2 = 9 °C.
        klasser = met.dag.for_riktning(315.0)
        self.assertAlmostEqual(klasser["M3"][0], 0.7, places=12)
        self.assertAlmostEqual(klasser["M3"][1], 9.0, places=12)
        self.assertAlmostEqual(klasser["M3"][2], 67.5, places=12)
        self.assertAlmostEqual(klasser["M8"][0], 0.3, places=12)

    def test_saknade_vaderklasser_ger_tydligt_fel(self) -> None:
        met = las_met_statistik(_syntetisk_met_statistik())
        fall = N2kFall(
            id="N18A1",
            namn="Test",
            typ="nord2000_arsmedel",
            beskrivning="Syntetiskt test",
            status="ofullstandig",
            kalla={"dokument": "test"},
            indata_fullstandig=False,
            indata_saknas=("test",),
            mottagare_x_m=100.0,
            mottagare_hojd_m=1.5,
            terrang=Terrangdata((3.25, 100.0), (0.0, 0.0), (200.0,), (0.0,)),
            ovrigt={
                "antal_fordon_dag": 7889.0,
                "antal_fordon_kvall": 791.0,
                "antal_fordon_natt": 1320.0,
                "hastighet_km_h": 80.0,
            },
        )
        with self.assertRaises(BullerFel) as ctx:
            berakna_arsmedel_rak_vag(
                _KonstantKarna(),
                _KonstantEmission(),
                fall,
                met,
                {},
                90.0,
                np.zeros(ANTAL_BAND),
                antal_kallpunkter=3,
                vinkelupplosning_grader=10.0,
            )
        self.assertIn("VTT-R-02530-06", str(ctx.exception))
        self.assertIn("M3", str(ctx.exception))

    def test_berakna_arsmedel_med_syntetiska_klasser(self) -> None:
        met = las_met_statistik(_syntetisk_met_statistik())
        klasser = {
            "M3": VaderklassBas("M3", 0.0, 0.0, 0.5, 0.0, 0.12, 0.008),
            "M8": VaderklassBas("M8", 3.0, 0.0, 0.5, 0.0, 0.12, 0.008),
        }
        fall = N2kFall(
            id="N18A1",
            namn="Test",
            typ="nord2000_arsmedel",
            beskrivning="Syntetiskt test",
            status="ofullstandig",
            kalla={"dokument": "test"},
            indata_fullstandig=False,
            indata_saknas=("test",),
            mottagare_x_m=100.0,
            mottagare_hojd_m=1.5,
            terrang=Terrangdata((3.25, 100.0), (0.0, 0.0), (200.0,), (0.0,)),
            ovrigt={
                "antal_fordon_dag": 7889.0,
                "antal_fordon_kvall": 791.0,
                "antal_fordon_natt": 1320.0,
                "hastighet_km_h": 80.0,
            },
        )
        res = berakna_arsmedel_rak_vag(
            _KonstantKarna(),
            _KonstantEmission(),
            fall,
            met,
            klasser,
            90.0,
            np.zeros(ANTAL_BAND),
            antal_kallpunkter=3,
            vinkelupplosning_grader=10.0,
        )
        # 3 källpunkter med L_W + H = 50 dB, vikt = 1 i varje period → 50 + 10·lg(3) per band.
        vantat_band = 50.0 + 10.0 * math.log10(3.0)
        np.testing.assert_allclose(res.ldag_spektrum_db, vantat_band, atol=1e-10)
        vantat_lden = float(berakna_lden_db(vantat_band, vantat_band, vantat_band))
        np.testing.assert_allclose(res.lden_spektrum_db, vantat_lden, atol=1e-10)

    def test_avvisar_negativa_och_icke_andliga_riktningsvikter(self) -> None:
        # Negativ vikt (-0,10 + 1,10 = 1,00) och dolt negativ vid interpolation (45° mellan 0°/90°).
        p_neg = PeriodStatistik(
            riktningar_grader=(0.0, 90.0),
            andelar={"M3": (-0.10, 0.20), "M8": (1.10, 0.80)},
            temperatur_c={"M3": (10.0, 10.0), "M8": (15.0, 15.0)},
            relativ_fuktighet_procent={"M3": (70.0, 70.0), "M8": (80.0, 80.0)},
        )
        for rikt in (0.0, 45.0):
            with self.assertRaises(BullerFel):
                p_neg.for_riktning(rikt)

        for ogiltig in (float("nan"), float("inf"), float("-inf")):
            p_nan = PeriodStatistik(
                riktningar_grader=(0.0,),
                andelar={"M3": (ogiltig,), "M8": (1.0,)},
                temperatur_c={"M3": (10.0,), "M8": (15.0,)},
                relativ_fuktighet_procent={"M3": (70.0,), "M8": (80.0,)},
            )
            with self.assertRaises(BullerFel):
                p_nan.for_riktning(0.0)

        with self.assertRaises(BullerFel):
            p_ok = las_met_statistik(_syntetisk_met_statistik()).dag
            p_ok.for_riktning(float("nan"))

    def test_avvisar_icke_ett_viktsumma_och_bevarar_avrundningstolerans(self) -> None:
        # 1,6e-8 avvikelse (typisk Excel-avrundning i Met. statistics) och 5e-7 ska godtas.
        p_tolerans_ok = PeriodStatistik(
            riktningar_grader=(0.0, 180.0),
            andelar={
                "M3": (0.60 - 1.6e-8, 0.50 + 5.0e-7),
                "M8": (0.40, 0.50),
            },
            temperatur_c={"M3": (10.0, 10.0), "M8": (15.0, 15.0)},
            relativ_fuktighet_procent={"M3": (70.0, 70.0), "M8": (80.0, 80.0)},
        )
        klasser_ok = p_tolerans_ok.for_riktning(90.0)
        self.assertAlmostEqual(sum(v for v, _, _ in klasser_ok.values()), 1.0, places=6)

        # Utanför tolerans (2e-6 respektive 0,50) ska avvisas med BullerFel.
        for fel_summa in (0.60 - 2.0e-6, 0.10):
            p_fel = PeriodStatistik(
                riktningar_grader=(0.0,),
                andelar={"M3": (fel_summa,), "M8": (0.40,)},
                temperatur_c={"M3": (10.0,), "M8": (15.0,)},
                relativ_fuktighet_procent={"M3": (70.0,), "M8": (80.0,)},
            )
            with self.assertRaises(BullerFel):
                p_fel.for_riktning(0.0)

    def test_berakna_arsmedel_avvisar_ogiltiga_vikter_aven_vid_nollflode(self) -> None:
        met = las_met_statistik(_syntetisk_met_statistik())
        # Byt enbart nattperioden till viktsumma 0,50 trots att nattflödet är 0.
        natt_ogiltig = PeriodStatistik(
            riktningar_grader=met.natt.riktningar_grader,
            andelar={"M3": (0.30, 0.30, 0.30, 0.30), "M8": (0.20, 0.20, 0.20, 0.20)},
            temperatur_c=met.natt.temperatur_c,
            relativ_fuktighet_procent=met.natt.relativ_fuktighet_procent,
        )
        from dataclasses import replace

        met_fel = replace(met, natt=natt_ogiltig)
        klasser = {
            "M3": VaderklassBas("M3", 0.0, 0.0, 0.5, 0.0, 0.12, 0.008),
            "M8": VaderklassBas("M8", 3.0, 0.0, 0.5, 0.0, 0.12, 0.008),
        }
        fall = N2kFall(
            id="N18A1",
            namn="Test",
            typ="nord2000_arsmedel",
            beskrivning="Syntetiskt test",
            status="ofullstandig",
            kalla={"dokument": "test"},
            indata_fullstandig=False,
            indata_saknas=("test",),
            mottagare_x_m=100.0,
            mottagare_hojd_m=1.5,
            terrang=Terrangdata((3.25, 100.0), (0.0, 0.0), (200.0,), (0.0,)),
            ovrigt={
                "antal_fordon_dag": 7889.0,
                "antal_fordon_kvall": 791.0,
                "antal_fordon_natt": 0.0,
                "hastighet_km_h": 80.0,
            },
        )
        with self.assertRaises(BullerFel):
            berakna_arsmedel_rak_vag(
                _KonstantKarna(),
                _KonstantEmission(),
                fall,
                met_fel,
                klasser,
                90.0,
                np.zeros(ANTAL_BAND),
                antal_kallpunkter=3,
                vinkelupplosning_grader=10.0,
            )

    def test_avvisar_saknad_eller_felaktig_langd_pa_temperatur_och_fuktighet(self) -> None:
        # Saknad aktiv klass eller felaktig längd i temperatur/RH ska ge BullerFel, inte IndexError.
        p_saknar_temp = PeriodStatistik(
            riktningar_grader=(0.0, 90.0),
            andelar={"M3": (0.6, 0.4), "M8": (0.4, 0.6)},
            temperatur_c={"M3": (10.0, 12.0)},
            relativ_fuktighet_procent={"M3": (70.0, 75.0), "M8": (80.0, 80.0)},
        )
        with self.assertRaises(BullerFel):
            p_saknar_temp.for_riktning(45.0)

        p_saknar_rh = PeriodStatistik(
            riktningar_grader=(0.0, 90.0),
            andelar={"M3": (0.6, 0.4), "M8": (0.4, 0.6)},
            temperatur_c={"M3": (10.0, 12.0), "M8": (15.0, 15.0)},
            relativ_fuktighet_procent={"M3": (70.0, 75.0)},
        )
        with self.assertRaises(BullerFel):
            p_saknar_rh.for_riktning(45.0)

        p_kort_temp = PeriodStatistik(
            riktningar_grader=(0.0, 90.0, 180.0),
            andelar={"M3": (0.5, 0.5, 0.5), "M8": (0.5, 0.5, 0.5)},
            temperatur_c={"M3": (10.0,), "M8": (15.0, 15.0, 15.0)},
            relativ_fuktighet_procent={"M3": (70.0, 75.0, 80.0), "M8": (80.0, 80.0, 80.0)},
        )
        with self.assertRaises(BullerFel):
            p_kort_temp.for_riktning(45.0)

        p_lang_rh = PeriodStatistik(
            riktningar_grader=(0.0, 90.0),
            andelar={"M3": (0.6, 0.4), "M8": (0.4, 0.6)},
            temperatur_c={"M3": (10.0, 12.0), "M8": (15.0, 15.0)},
            relativ_fuktighet_procent={"M3": (70.0, 75.0), "M8": (80.0, 80.0, 80.0)},
        )
        with self.assertRaises(BullerFel):
            p_lang_rh.for_riktning(45.0)

        # Inaktiv klass (andel 0) utan temperatur/RH-rad ska däremot godtas.
        p_inaktiv_ok = PeriodStatistik(
            riktningar_grader=(0.0, 90.0),
            andelar={"M1": (0.0, 0.0), "M3": (1.0, 1.0)},
            temperatur_c={"M3": (10.0, 12.0)},
            relativ_fuktighet_procent={"M3": (70.0, 75.0)},
        )
        self.assertIn("M3", p_inaktiv_ok.for_riktning(45.0))

    def test_avvisar_osorterade_duplicerade_och_ogiltiga_riktningar(self) -> None:
        ogiltiga_riktningar: tuple[tuple[float, ...], ...] = (
            (0.0, 180.0, 90.0),  # osorterad
            (270.0, 180.0, 90.0, 0.0),  # fallande
            (0.0, 90.0, 90.0, 180.0),  # dubblett
            (-10.0, 90.0),  # negativ (< 0)
            (0.0, 360.0),  # >= 360
            (0.0, 370.0),  # > 360
        )
        for rikts in ogiltiga_riktningar:
            k = len(rikts)
            p = PeriodStatistik(
                riktningar_grader=rikts,
                andelar={"M3": (0.4,) * k, "M8": (0.6,) * k},
                temperatur_c={"M3": (10.0,) * k, "M8": (15.0,) * k},
                relativ_fuktighet_procent={"M3": (70.0,) * k, "M8": (80.0,) * k},
            )
            with self.assertRaises(BullerFel):
                p.validera_vikter()
            with self.assertRaises(BullerFel):
                p.for_riktning(45.0)

    def test_avvisar_bool_icke_numeriska_och_ogiltig_tolerans_eller_klimatvarden(self) -> None:
        # bool och icke-numeriska värden i andelar, riktningar och tolerans.
        p_bool_vikt = PeriodStatistik(
            riktningar_grader=(0.0,),
            andelar={"M3": cast(Any, (True,)), "M8": cast(Any, (False,))},
            temperatur_c={"M3": (10.0,), "M8": (15.0,)},
            relativ_fuktighet_procent={"M3": (70.0,), "M8": (80.0,)},
        )
        with self.assertRaises(BullerFel):
            p_bool_vikt.validera_vikter()

        p_bool_rikt = PeriodStatistik(
            riktningar_grader=cast(Any, (False, True)),
            andelar={"M3": (0.5, 0.5), "M8": (0.5, 0.5)},
            temperatur_c={"M3": (10.0, 10.0), "M8": (15.0, 15.0)},
            relativ_fuktighet_procent={"M3": (70.0, 70.0), "M8": (80.0, 80.0)},
        )
        with self.assertRaises(BullerFel):
            p_bool_rikt.validera_vikter()

        for bad_val in ("0.5", None):
            p_bad_w = PeriodStatistik(
                riktningar_grader=(0.0,),
                andelar={"M3": cast(Any, (bad_val,)), "M8": (1.0,)},
                temperatur_c={"M3": (10.0,), "M8": (15.0,)},
                relativ_fuktighet_procent={"M3": (70.0,), "M8": (80.0,)},
            )
            with self.assertRaises(BullerFel):
                p_bad_w.validera_vikter()

        p_ok = las_met_statistik(_syntetisk_met_statistik()).dag
        for bad_tol in (float("nan"), float("inf"), -1.0e-9, True, "1e-6"):
            with self.assertRaises(BullerFel):
                p_ok.validera_vikter(tolerans=cast(Any, bad_tol))

        for bad_dir in (True, "90", None):
            with self.assertRaises(BullerFel):
                p_ok.for_riktning(cast(Any, bad_dir))

        # Icke-ändliga eller bool/str i temperatur_c och relativ_fuktighet_procent.
        for bad_temp in (float("nan"), float("inf"), float("-inf"), True, "10"):
            p_bad_t = PeriodStatistik(
                riktningar_grader=(0.0,),
                andelar={"M3": (0.6,), "M8": (0.4,)},
                temperatur_c={"M3": cast(Any, (bad_temp,)), "M8": (15.0,)},
                relativ_fuktighet_procent={"M3": (70.0,), "M8": (80.0,)},
            )
            with self.assertRaises(BullerFel):
                p_bad_t.for_riktning(0.0)

        for bad_rh in (float("nan"), float("inf"), float("-inf"), False, "70"):
            p_bad_rh = PeriodStatistik(
                riktningar_grader=(0.0,),
                andelar={"M3": (0.6,), "M8": (0.4,)},
                temperatur_c={"M3": (10.0,), "M8": (15.0,)},
                relativ_fuktighet_procent={"M3": (70.0,), "M8": cast(Any, (bad_rh,))},
            )
            with self.assertRaises(BullerFel):
                p_bad_rh.for_riktning(0.0)


if __name__ == "__main__":
    unittest.main()
