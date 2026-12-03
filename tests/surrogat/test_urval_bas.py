"""Enhetstester och integrationstester för `src/surrogat/urval_bas.py` och pilot-CLI."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import pyarrow.parquet as pq

from gemensamt.hash import sha256_fil
from gemensamt.manifest import las_manifest
from surrogat import (
    ByggbarhetsVillkor,
    DesignRum,
    GeometriSpec,
    LatinHypercubeUrval,
    MotorResultat,
    Mottagare,
    ParameterSpec,
    ParametriseradMall,
    SlumpatUrval,
    SurrogatFel,
    UrvalsStrategi,
    berakna_punkt_sha256,
    skriv_forskningsdataset,
    validera_byggbarhet,
)

_REPO_ROT = Path(__file__).resolve().parents[2]
_A1_INDATA = _REPO_ROT / "testsvit" / "A1_enkel_sanka" / "indata"
_PILOT_SKRIPT = _REPO_ROT / "tools" / "kor_surrogat_pilot.py"
_BAS_SHA = "a" * 64
_FORBJUDNA_GIS = {"geom", "geometry", "wkb", "wkt", "polygon", "e_m", "n_m"}


def _rektangel(e0: float, n0: float, e1: float, n1: float) -> tuple[tuple[float, float], ...]:
    return ((e0, n0), (e1, n0), (e1, n1), (e0, n1))


class _GenerisktDesignRum:
    """Minimal implementation av `DesignRum` som inte är `ParametriseradMall`."""

    def __init__(
        self,
        parametrar: tuple[ParameterSpec, ...],
        villkor: tuple[ByggbarhetsVillkor, ...] = (),
    ) -> None:
        self._parametrar = parametrar
        self._villkor = villkor

    @property
    def parametrar(self) -> tuple[ParameterSpec, ...]:
        return self._parametrar

    @property
    def villkor(self) -> tuple[ByggbarhetsVillkor, ...]:
        return self._villkor


def _bygg_test_mall(*, med_funktionsvillkor: bool = True) -> ParametriseradMall:
    villkor: list[ByggbarhetsVillkor] = [
        ByggbarhetsVillkor(
            namn="schakt_balans",
            beskrivning="gard_hojd_delta_m - 0.5 * magasin_djup_m <= 0.15",
            koefficienter={"gard_hojd_delta_m": 1.0, "magasin_djup_m": -0.5},
            max_summa=0.15,
        ),
    ]
    if med_funktionsvillkor:
        villkor.append(
            ByggbarhetsVillkor(
                namn="kombinerad_marginal",
                beskrivning="magasin_djup_m + hardgjord_andel <= 1.7",
                kontroll=lambda p: p["magasin_djup_m"] + p["hardgjord_andel"] <= 1.7,
            )
        )

    return ParametriseradMall(
        mall_id="test_designrum_v1",
        bas_recept_sha256=_BAS_SHA,
        parametrar=(
            ParameterSpec("gard_hojd_delta_m", "m", -0.4, 0.4, "hojdyta_delta_m"),
            ParameterSpec(
                "magasin_djup_m",
                "m",
                0.0,
                1.0,
                "magasin_djup_m",
                nivaer=(0.0, 0.25, 0.5, 1.0),
            ),
            ParameterSpec("hardgjord_andel", "andel", 0.2, 0.9, "hardgjord_andel"),
            ParameterSpec("fast_klimat", "-", 1.2, 1.2, "klimatfaktor"),
        ),
        villkor=tuple(villkor),
        geometrier={
            "gard_hojd_delta_m": GeometriSpec(_rektangel(150002.0, 6576002.0, 150006.0, 6576006.0)),
            "magasin_djup_m": GeometriSpec(_rektangel(150008.0, 6576002.0, 150012.0, 6576006.0)),
            "hardgjord_andel": GeometriSpec(_rektangel(150002.0, 6576008.0, 150006.0, 6576012.0)),
        },
        bas_regn_mm=40.0,
        bas_klimatfaktor=1.0,
        bas_varaktighet_min=10.0,
        efterrinning_s=300.0,
    )


def _test_mottagare() -> list[Mottagare]:
    return [
        Mottagare("m_hus", "Känsligt hus", 150004.0, 6576004.0, 0.20, kategori="kanslig"),
        Mottagare("m_gata", "Gata", 150010.0, 6576004.0, 0.30, kategori="ovrigt"),
    ]


class TestUrvalBas(unittest.TestCase):
    """Verifierar `SlumpatUrval`, `LatinHypercubeUrval`, `skriv_forskningsdataset` och pilot-CLI."""

    def test_protokoll_reproducerbarhet_och_byggbarhet(self) -> None:
        mall = _bygg_test_mall()
        for strategi in (SlumpatUrval(slumpfro=42), LatinHypercubeUrval(slumpfro=42)):
            self.assertIsInstance(strategi, UrvalsStrategi)

        s1 = SlumpatUrval(slumpfro=123).valj_punkter(mall, 10)
        s2 = SlumpatUrval(slumpfro=123).valj_punkter(mall, 10)
        s3 = SlumpatUrval(slumpfro=124).valj_punkter(mall, 10)
        self.assertEqual(s1, s2)
        self.assertNotEqual(s1, s3)

        l1 = LatinHypercubeUrval(slumpfro=123).valj_punkter(mall, 10)
        l2 = LatinHypercubeUrval(slumpfro=123).valj_punkter(mall, 10)
        l3 = LatinHypercubeUrval(slumpfro=124).valj_punkter(mall, 10)
        self.assertEqual(l1, l2)
        self.assertNotEqual(l1, l3)

        for punkt in (*s1, *l1):
            ok, orsaker = validera_byggbarhet(mall, punkt)
            self.assertTrue(ok, msg=f"Ogiltig punkt {punkt}: {orsaker}")
            self.assertIn(punkt["magasin_djup_m"], (0.0, 0.25, 0.5, 1.0))
            self.assertEqual(punkt["fast_klimat"], 1.2)

    def test_generiskt_designrum_utan_parametriserad_mall(self) -> None:
        generisk = _GenerisktDesignRum(
            parametrar=(
                ParameterSpec("delta_a", "m", -0.5, 0.5, "hojdyta_delta_m"),
                ParameterSpec("mag_b", "m", 0.0, 1.0, "magasin_djup_m", nivaer=(0.0, 0.5, 1.0)),
            ),
            villkor=(
                ByggbarhetsVillkor(
                    namn="summa_tak",
                    beskrivning="delta_a + mag_b <= 0.8",
                    koefficienter={"delta_a": 1.0, "mag_b": 1.0},
                    max_summa=0.8,
                ),
            ),
        )
        self.assertIsInstance(generisk, DesignRum)
        for strategi in (SlumpatUrval(slumpfro=7), LatinHypercubeUrval(slumpfro=7)):
            punkter = strategi.valj_punkter(generisk, 6)
            self.assertEqual(len(punkter), 6)
            for p in punkter:
                self.assertIn(p["mag_b"], (0.0, 0.5, 1.0))
                self.assertLessEqual(p["delta_a"] + p["mag_b"], 0.8 + 1e-12)

    def test_latin_hypercube_stratifiering_utan_villkor(self) -> None:
        generisk = _GenerisktDesignRum(
            parametrar=(ParameterSpec("x", "m", 0.0, 10.0, "hojdyta_delta_m"),),
        )
        punkter = LatinHypercubeUrval(slumpfro=11, scramble=False).valj_punkter(generisk, 5)
        sorterade = sorted(p["x"] for p in punkter)
        for idx, val in enumerate(sorterade):
            self.assertGreaterEqual(val, idx * 2.0)
            self.assertLessEqual(val, (idx + 1) * 2.0)

    def test_ogiltiga_argument_och_obygbart_rum_kastar_surrogatfel(self) -> None:
        with self.assertRaises(SurrogatFel):
            SlumpatUrval(slumpfro=-1)
        with self.assertRaises(SurrogatFel):
            SlumpatUrval(slumpfro=True)
        with self.assertRaises(SurrogatFel):
            SlumpatUrval(max_forsok_faktor=0)
        with self.assertRaises(SurrogatFel):
            LatinHypercubeUrval(scramble="ja")  # type: ignore[arg-type]

        mall = _bygg_test_mall()
        for strategi in (SlumpatUrval(slumpfro=42), LatinHypercubeUrval(slumpfro=42)):
            with self.assertRaises(SurrogatFel):
                strategi.valj_punkter(mall, 0)
            with self.assertRaises(SurrogatFel):
                strategi.valj_punkter(mall, True)
            with self.assertRaises(SurrogatFel):
                strategi.valj_punkter("inte_designrum", 2)  # type: ignore[arg-type]

        omojlig = _GenerisktDesignRum(
            parametrar=(ParameterSpec("x", "m", 0.0, 1.0, "magasin_djup_m"),),
            villkor=(
                ByggbarhetsVillkor(
                    namn="omojlig",
                    beskrivning="x <= -1.0",
                    koefficienter={"x": 1.0},
                    max_summa=-1.0,
                ),
            ),
        )
        with self.assertRaises(SurrogatFel):
            SlumpatUrval(slumpfro=1, max_forsok_faktor=5).valj_punkter(omojlig, 2)
        with self.assertRaises(SurrogatFel):
            LatinHypercubeUrval(slumpfro=1, max_forsok_faktor=5).valj_punkter(omojlig, 2)

    def test_skriv_forskningsdataset_gis_fri_och_med_geometri(self) -> None:
        mall = _bygg_test_mall(med_funktionsvillkor=True)
        mottagare = _test_mottagare()
        punkter = LatinHypercubeUrval(slumpfro=42).valj_punkter(mall, 3)

        resultat: list[MotorResultat] = []
        for idx, p in enumerate(punkter):
            sha = berakna_punkt_sha256(mall, p)
            resultat.append(
                MotorResultat(
                    motor_namn="floden_statisk",
                    kvalitet="statisk",
                    punkt_sha256=sha,
                    djup_per_mottagare_m={"m_hus": 0.05 * idx, "m_gata": 0.10 * idx},
                    kortid_s=0.12 + 0.01 * idx,
                    volymfel_rel=1e-14,
                    varningar=(),
                )
            )
            resultat.append(
                MotorResultat(
                    motor_namn="floden_2d",
                    kvalitet="2d",
                    punkt_sha256=sha,
                    djup_per_mottagare_m={"m_hus": 0.06 * idx, "m_gata": 0.11 * idx},
                    kortid_s=1.50 + 0.1 * idx,
                    volymfel_rel=None,
                    varningar=("testvarning",),
                )
            )

        with tempfile.TemporaryDirectory() as tmp:
            ut_fri = Path(tmp) / "gis_fri"
            filer = skriv_forskningsdataset(
                resultat,
                mall,
                ut_fri,
                punkter=punkter,
                mottagare=mottagare,
            )
            self.assertTrue(filer["dataset_parquet"].is_file())
            self.assertTrue(filer["designrum_json"].is_file())
            self.assertTrue(filer["run"].is_file())

            tabell = pq.read_table(filer["dataset_parquet"])
            self.assertEqual(tabell.num_rows, 6)
            kolumner = set(tabell.column_names)
            self.assertTrue(_FORBJUDNA_GIS.isdisjoint({c.lower() for c in kolumner}))
            for spec in mall.parametrar:
                self.assertIn(spec.namn, kolumner)
            for mot in mottagare:
                self.assertIn(f"djup_{mot.mottagare_id}_m", kolumner)

            rader = tabell.to_pylist()
            self.assertEqual(rader[0]["punkt_sha256"], rader[1]["punkt_sha256"])
            self.assertEqual(rader[0]["gard_hojd_delta_m"], rader[1]["gard_hojd_delta_m"])
            self.assertEqual(rader[0]["antal_varningar"], 0)
            self.assertEqual(rader[1]["antal_varningar"], 1)
            self.assertIsNone(rader[1]["volymfel_rel"])

            dr_data = json.loads(filer["designrum_json"].read_text(encoding="utf-8"))
            self.assertTrue(dr_data["gis_fri"])
            for g in dr_data["geometrier"].values():
                self.assertNotIn("polygon", g)
            for m_post in dr_data["mottagare"]:
                self.assertNotIn("e_m", m_post)
                self.assertNotIn("n_m", m_post)

            manifest = las_manifest(filer["run"])
            self.assertEqual(manifest.kontrakt, "K0/v1")
            self.assertEqual(manifest.matvarden["antal_korningar"], 6)
            self.assertEqual(manifest.matvarden["antal_punkter"], 3)
            self.assertIn("floden_2d", manifest.matvarden["per_motor"])
            utdata_sha = {p.roll: p.sha256 for p in manifest.utdata}
            self.assertEqual(utdata_sha["dataset_parquet"], sha256_fil(filer["dataset_parquet"]))
            self.assertEqual(utdata_sha["designrum_json"], sha256_fil(filer["designrum_json"]))
            self.assertTrue(
                any("koefficienter" in v or "Funktionsvillkor" in v for v in manifest.varningar)
            )

            ut_med = Path(tmp) / "med_geom"
            filer_med = skriv_forskningsdataset(
                resultat,
                mall,
                ut_med,
                punkter={berakna_punkt_sha256(mall, p): p for p in punkter},
                mottagare=mottagare,
                inkludera_geometrier=True,
            )
            dr_med = json.loads(filer_med["designrum_json"].read_text(encoding="utf-8"))
            self.assertFalse(dr_med["gis_fri"])
            for g in dr_med["geometrier"].values():
                self.assertIn("polygon", g)
            for m_post in dr_med["mottagare"]:
                self.assertIn("e_m", m_post)
                self.assertIn("n_m", m_post)

    def test_skriv_forskningsdataset_3arg_fallback_och_felhantering(self) -> None:
        mall = _bygg_test_mall(med_funktionsvillkor=False)
        res = [
            MotorResultat(
                motor_namn="floden_statisk",
                kvalitet="statisk",
                punkt_sha256="p1",
                djup_per_mottagare_m={"m_hus": 0.1, "m_gata": 0.2},
                kortid_s=0.1,
                volymfel_rel=0.0,
            )
        ]

        with tempfile.TemporaryDirectory() as tmp:
            ut = Path(tmp) / "tre_arg"
            filer = skriv_forskningsdataset(res, mall, ut)
            tabell = pq.read_table(filer["dataset_parquet"])
            self.assertEqual(
                tabell.column_names,
                [
                    "punkt_sha256",
                    "motor_namn",
                    "kvalitet",
                    "djup_m_hus_m",
                    "djup_m_gata_m",
                    "kortid_s",
                    "volymfel_rel",
                    "antal_varningar",
                ],
            )
            manifest = las_manifest(filer["run"])
            self.assertTrue(any("punkter=None" in v for v in manifest.varningar))

            with self.assertRaises(SurrogatFel):
                skriv_forskningsdataset([], mall, Path(tmp) / "tom")

            with self.assertRaises(SurrogatFel):
                skriv_forskningsdataset(
                    res,
                    mall,
                    Path(tmp) / "saknad_m",
                    mottagare=[Mottagare("okand", "Okänd", 150004.0, 6576004.0, 0.2)],
                )

            with self.assertRaises(SurrogatFel):
                skriv_forskningsdataset(
                    res,
                    mall,
                    Path(tmp) / "fel_sha",
                    punkter={"annan_sha": SlumpatUrval().valj_punkter(mall, 1)[0]},
                    mottagare=_test_mottagare(),
                )

            krock_mall = ParametriseradMall(
                mall_id="krock_mall",
                bas_recept_sha256=_BAS_SHA,
                parametrar=(ParameterSpec("e_m", "m", -0.2, 0.2, "hojdyta_delta_m"),),
                geometrier={"e_m": _rektangel(150002.0, 6576002.0, 150006.0, 6576006.0)},
            )
            krock_punkt = {"e_m": 0.1}
            krock_res = [
                MotorResultat(
                    motor_namn="floden_statisk",
                    kvalitet="statisk",
                    punkt_sha256=berakna_punkt_sha256(krock_mall, krock_punkt),
                    djup_per_mottagare_m={"m_hus": 0.1, "m_gata": 0.2},
                    kortid_s=0.1,
                    volymfel_rel=0.0,
                )
            ]
            with self.assertRaises(SurrogatFel):
                skriv_forskningsdataset(
                    krock_res,
                    krock_mall,
                    Path(tmp) / "gis_krock",
                    punkter=[krock_punkt],
                    mottagare=_test_mottagare(),
                )

            reserverad_mall = ParametriseradMall(
                mall_id="reserverad_mall",
                bas_recept_sha256=_BAS_SHA,
                parametrar=(ParameterSpec("KORTID_S", "s", 0.0, 1.0, "hojdyta_delta_m"),),
                geometrier={"KORTID_S": _rektangel(150002.0, 6576002.0, 150006.0, 6576006.0)},
            )
            reserverad_punkt = {"KORTID_S": 0.2}
            reserverad_res = [
                MotorResultat(
                    motor_namn="floden_statisk",
                    kvalitet="statisk",
                    punkt_sha256=berakna_punkt_sha256(reserverad_mall, reserverad_punkt),
                    djup_per_mottagare_m={"m_hus": 0.1, "m_gata": 0.2},
                    kortid_s=0.1,
                    volymfel_rel=0.0,
                )
            ]
            with self.assertRaises(SurrogatFel):
                skriv_forskningsdataset(
                    reserverad_res,
                    reserverad_mall,
                    Path(tmp) / "reserverad_krock",
                    punkter=[reserverad_punkt],
                    mottagare=_test_mottagare(),
                )

    def test_skriv_forskningsdataset_sequence_punkter_sha_mismatch_kastar_surrogatfel(
        self,
    ) -> None:
        mall = _bygg_test_mall(med_funktionsvillkor=False)
        mottagare = _test_mottagare()
        punkter = LatinHypercubeUrval(slumpfro=42).valj_punkter(mall, 2)
        annan_bas_sha = "c" * 64

        res_annan_bas = [
            MotorResultat(
                motor_namn="floden_statisk",
                kvalitet="statisk",
                punkt_sha256=berakna_punkt_sha256(mall, p, bas_recept_sha256=annan_bas_sha),
                djup_per_mottagare_m={"m_hus": 0.1, "m_gata": 0.2},
                kortid_s=0.1,
                volymfel_rel=0.0,
            )
            for p in reversed(punkter)
        ]

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SurrogatFel):
                skriv_forskningsdataset(
                    res_annan_bas,
                    mall,
                    Path(tmp) / "seq_mismatch",
                    punkter=punkter,
                    mottagare=mottagare,
                )

            with self.assertRaises(SurrogatFel):
                skriv_forskningsdataset(
                    res_annan_bas[:1],
                    mall,
                    Path(tmp) / "map_mismatch",
                    punkter={res_annan_bas[0].punkt_sha256: punkter[1]},
                    mottagare=mottagare,
                )

    def test_latin_hypercube_1d_unscrambled_begransat_rum_inga_dubbletter(self) -> None:
        rum_1d = _GenerisktDesignRum(
            parametrar=(ParameterSpec("x", "m", 0.0, 1.0, "magasin_djup_m"),),
            villkor=(
                ByggbarhetsVillkor(
                    namn="x_tak",
                    beskrivning="x <= 0.13",
                    koefficienter={"x": 1.0},
                    max_summa=0.13,
                ),
            ),
        )
        pts = LatinHypercubeUrval(
            slumpfro=42, max_forsok_faktor=8, scramble=False
        ).valj_punkter(rum_1d, 16)
        self.assertEqual(len(pts), 16)
        self.assertEqual(len({p["x"] for p in pts}), 16)
        for p in pts:
            self.assertLessEqual(p["x"], 0.13)

    def test_pilot_cli_slut_tid_s_nan_och_inf_endast_statisk_kastar_fel(self) -> None:
        kommandon = [
            ["--slut-tid-s", "nan"],
            ["--slut-tid-s=inf"],
            ["--slut-tid-s=-inf"],
            ["--slut-tid-s=0"],
        ]
        for tid_flaggor in kommandon:
            with tempfile.TemporaryDirectory() as tmp:
                ut_mapp = Path(tmp) / "ut"
                res = subprocess.run(
                    [
                        sys.executable,
                        str(_PILOT_SKRIPT),
                        "--k1-mapp",
                        str(_A1_INDATA),
                        "--ut-mapp",
                        str(ut_mapp),
                        "--mall-typ",
                        "enkel",
                        "--antal-punkter",
                        "1",
                        "--endast-statisk",
                        *tid_flaggor,
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(res.returncode, 0, msg=f"tid_flaggor={tid_flaggor}")
                self.assertIn("Fel:", res.stderr, msg=f"tid_flaggor={tid_flaggor}")
                self.assertFalse((ut_mapp / "run.json").exists())

    def test_pilot_cli_help_och_fel_vid_saknad_k1_mapp(self) -> None:
        help_res = subprocess.run(
            [sys.executable, str(_PILOT_SKRIPT), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(help_res.returncode, 0, msg=help_res.stderr)
        self.assertIn("kor_surrogat_pilot", help_res.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            saknad_res = subprocess.run(
                [
                    sys.executable,
                    str(_PILOT_SKRIPT),
                    "--k1-mapp",
                    str(Path(tmp) / "finns_inte"),
                    "--ut-mapp",
                    str(Path(tmp) / "ut"),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(saknad_res.returncode, 0)
            self.assertIn("Fel:", saknad_res.stderr)

    def test_pilot_cli_end_to_end_pa_a1_enkel_sanka(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ut_mapp = Path(tmp) / "pilot_a1"
            res = subprocess.run(
                [
                    sys.executable,
                    str(_PILOT_SKRIPT),
                    "--k1-mapp",
                    str(_A1_INDATA),
                    "--ut-mapp",
                    str(ut_mapp),
                    "--mall-typ",
                    "enkel",
                    "--antal-punkter",
                    "2",
                    "--subgrid-faktor",
                    "1",
                    "--slumpfro",
                    "42",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, msg=f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")
            self.assertIn("Sammanfattning surrogatpilot", res.stdout)

            parquet_fil = ut_mapp / "dataset.parquet"
            designrum_fil = ut_mapp / "designrum.json"
            run_fil = ut_mapp / "run.json"
            self.assertTrue(parquet_fil.is_file())
            self.assertTrue(designrum_fil.is_file())
            self.assertTrue(run_fil.is_file())

            tabell = pq.read_table(parquet_fil)
            self.assertEqual(tabell.num_rows, 4)
            self.assertTrue(_FORBJUDNA_GIS.isdisjoint({c.lower() for c in tabell.column_names}))
            self.assertIn("djup_sanka_centrum_m", tabell.column_names)
            self.assertIn("magasin_djup_m", tabell.column_names)

            dr = json.loads(designrum_fil.read_text(encoding="utf-8"))
            self.assertTrue(dr["gis_fri"])
            for g in dr["geometrier"].values():
                self.assertNotIn("polygon", g)

            manifest = las_manifest(run_fil)
            self.assertEqual(manifest.kontrakt, "K0/v1")
            self.assertEqual(manifest.matvarden["antal_korningar"], 4)
            self.assertLess(manifest.matvarden["volymfel_max_rel"], 1e-12)


if __name__ == "__main__":
    unittest.main()
