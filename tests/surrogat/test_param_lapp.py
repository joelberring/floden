"""Enhetstester och integrationstester för `src/surrogat/param_lapp.py`."""

from __future__ import annotations

import json
import math
import tempfile
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

import numpy as np
from shapely.geometry import Polygon

from lapp.kontrakt import LappBrytlinje, ProjektLapp
from lapp.tillampa import tillampa_lapp
from sankgraf.hierarki import bygg_sankgraf
from surrogat import (
    ByggbarhetsVillkor,
    DesignRum,
    FlodenMotor,
    GeometriSpec,
    MotorIndata,
    Mottagare,
    ParameterSpec,
    ParametriseradMall,
    SurrogatFel,
    berakna_punkt_sha256,
    bygg_lapp_och_regn,
    exportera_lisflood_indata,
    validera_byggbarhet,
)
from testsvit.k1_io import EPSG_SWEREF99_1800, GeoTransformInfo

_BAS_SHA = "a" * 64


def _geo(hojd: int = 20, bredd: int = 20, dx: float = 1.0) -> GeoTransformInfo:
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


def _rektangel(e0: float, n0: float, e1: float, n1: float) -> tuple[tuple[float, float], ...]:
    return ((e0, n0), (e1, n0), (e1, n1), (e0, n1))


class TestParamLapp(unittest.TestCase):
    """Verifierar `GeometriSpec`, `ParametriseradMall`, byggbarhet, hashning och K3-lappar."""

    def _standard_mall(self) -> ParametriseradMall:
        p_hojd = ParameterSpec("gard_hojd", "m", -0.5, 0.5, "hojdyta_delta_m", mal_id="gard")
        p_mag = ParameterSpec(
            "magasin_djup", "m", 0.0, 1.5, "magasin_djup_m", nivaer=(0.0, 0.5, 1.0, 1.5)
        )
        p_vall = ParameterSpec("vall_hojd", "m", 0.0, 1.0, "vall_hojd_m")
        p_hard = ParameterSpec("hard_andel", "andel", 0.0, 1.0, "hardgjord_andel")
        p_kf = ParameterSpec("klimatfaktor", "-", 1.0, 1.5, "klimatfaktor")
        p_var = ParameterSpec("varaktighet", "min", 15.0, 120.0, "regn_varaktighet_min")

        villkor = (
            ByggbarhetsVillkor(
                namn="schakt_och_vall",
                beskrivning="magasin_djup + vall_hojd <= 2.0",
                koefficienter={"magasin_djup": 1.0, "vall_hojd": 1.0},
                max_summa=2.0,
            ),
            ByggbarhetsVillkor(
                namn="positiv_netto",
                beskrivning="gard_hojd + vall_hojd >= -0.2",
                kontroll=lambda pt: pt["gard_hojd"] + pt["vall_hojd"] >= -0.2,
            ),
        )
        return ParametriseradMall(
            mall_id="demo_mall",
            bas_recept_sha256=_BAS_SHA,
            parametrar=(p_hojd, p_mag, p_vall, p_hard, p_kf, p_var),
            villkor=villkor,
            geometrier={
                "gard": _rektangel(150002.0, 6576002.0, 150006.0, 6576006.0),
                "magasin_djup": _rektangel(150012.0, 6576012.0, 150016.0, 6576016.0),
                "vall_hojd": GeometriSpec(
                    polygon=_rektangel(150008.0, 6576002.0, 150010.0, 6576018.0),
                    markslag=4,
                ),
                "hard_andel": _rektangel(150002.0, 6576012.0, 150006.0, 6576016.0),
            },
            bas_regn_mm=60.0,
            bas_klimatfaktor=1.0,
            bas_varaktighet_min=60.0,
            efterrinning_s=300.0,
        )

    def test_designrum_protokoll_oforanderlighet_och_json_serialisering(self) -> None:
        mall = self._standard_mall()
        self.assertIsInstance(mall, DesignRum)
        self.assertIsInstance(hash(mall), int)

        with self.assertRaises(FrozenInstanceError):
            mall.mall_id = "annan"  # type: ignore[misc]

        med_geom = json.loads(json.dumps(mall.till_dict(inkludera_geometrier=True)))
        self.assertEqual(med_geom["kontrakt"], "surrogat-designrum/v1")
        self.assertEqual(med_geom["epsg"], 3011)
        self.assertEqual(med_geom["mall_id"], "demo_mall")
        self.assertEqual(med_geom["regn_bas"]["regn_mm"], 60.0)
        self.assertIn("polygon", med_geom["geometrier"]["gard"])
        self.assertEqual(med_geom["geometrier"]["gard"]["area_m2"], 16.0)

        utan_geom = json.loads(json.dumps(mall.till_dict(inkludera_geometrier=False)))
        self.assertNotIn("polygon", utan_geom["geometrier"]["gard"])
        self.assertEqual(utan_geom["geometrier"]["gard"]["area_m2"], 16.0)

    def test_geometrispec_och_mall_validering(self) -> None:
        # Självkorsande fjärilspolygon -> SurrogatFel
        with self.assertRaises(SurrogatFel):
            GeometriSpec(polygon=((0.0, 0.0), (2.0, 2.0), (2.0, 0.0), (0.0, 2.0)))
        # Kollinjära punkter (area == 0) -> SurrogatFel
        with self.assertRaises(SurrogatFel):
            GeometriSpec(polygon=((0.0, 0.0), (1.0, 0.0), (2.0, 0.0)))
        # Färre än 3 hörn för polygon -> SurrogatFel
        with self.assertRaises(SurrogatFel):
            GeometriSpec(polygon=((0.0, 0.0), (1.0, 0.0)))
        # Noll-längd brytlinje -> SurrogatFel
        with self.assertRaises(SurrogatFel):
            GeometriSpec(polygon=((0.0, 0.0), (0.0, 0.0)), typ="brytlinje")
        # Ömsesidigt uteslutande släntfält & slant_markslag utan slänt -> SurrogatFel
        with self.assertRaises(SurrogatFel):
            GeometriSpec(
                polygon=_rektangel(0.0, 0.0, 2.0, 2.0),
                slant_forhallande=2.0,
                slant_bredd_m=1.0,
            )
        with self.assertRaises(SurrogatFel):
            GeometriSpec(polygon=_rektangel(0.0, 0.0, 2.0, 2.0), slant_markslag=4)
        # Bool och ogiltigt markslag -> SurrogatFel
        with self.assertRaises(SurrogatFel):
            GeometriSpec(polygon=_rektangel(0.0, 0.0, 2.0, 2.0), markslag=True)  # type: ignore[arg-type]
        with self.assertRaises(SurrogatFel):
            GeometriSpec(polygon=_rektangel(0.0, 0.0, 2.0, 2.0), markslag=10)
        with self.assertRaises(SurrogatFel):
            GeometriSpec(polygon=_rektangel(0.0, 0.0, 2.0, 2.0), brytlinje_typ="vall")

        # Brytlinje-geometri funkar för vall_hojd_m men avvisas för magasin_djup_m
        bryt = GeometriSpec(polygon=((0.0, 0.0), (0.0, 5.0)), typ="brytlinje", brytlinje_typ="mur")
        self.assertEqual(bryt.area_m2, 0.0)
        with self.assertRaises(SurrogatFel):
            ParametriseradMall(
                mall_id="fel_mag",
                bas_recept_sha256=_BAS_SHA,
                parametrar=(ParameterSpec("mag", "m", 0.0, 1.0, "magasin_djup_m"),),
                geometrier={"mag": bryt},
            )
        # Saknad geometri för spatial parameter -> SurrogatFel
        with self.assertRaises(SurrogatFel):
            ParametriseradMall(
                mall_id="saknar_geom",
                bas_recept_sha256=_BAS_SHA,
                parametrar=(ParameterSpec("mag", "m", 0.0, 1.0, "magasin_djup_m"),),
                geometrier={},
            )
        # Dubblett på klimatfaktor -> SurrogatFel
        with self.assertRaises(SurrogatFel):
            ParametriseradMall(
                mall_id="dubbel_kf",
                bas_recept_sha256=_BAS_SHA,
                parametrar=(
                    ParameterSpec("kf1", "-", 1.0, 1.5, "klimatfaktor"),
                    ParameterSpec("kf2", "-", 1.0, 1.5, "klimatfaktor"),
                ),
            )

    def test_punkt_sha256_stabilitet_och_kanslighet(self) -> None:
        mall = self._standard_mall()
        punkt_a = {
            "gard_hojd": 0.0,
            "magasin_djup": 1,
            "vall_hojd": 0.5,
            "hard_andel": 0.25,
            "klimatfaktor": 1.2,
            "varaktighet": 30,
        }
        punkt_b = {
            "varaktighet": 30.0,
            "klimatfaktor": 1.2,
            "hard_andel": 0.25,
            "vall_hojd": 0.5,
            "magasin_djup": 1.0,
            "gard_hojd": -0.0,
        }
        sha_a = berakna_punkt_sha256(mall, punkt_a)
        sha_b = berakna_punkt_sha256(mall, punkt_b)
        self.assertEqual(len(sha_a), 64)
        self.assertEqual(sha_a, sha_b)

        # Känslig för ändring i parameter, bas_recept_sha256, mall_id och geometri
        punkt_c = dict(punkt_a, hard_andel=0.30)
        self.assertNotEqual(sha_a, berakna_punkt_sha256(mall, punkt_c))
        self.assertNotEqual(sha_a, berakna_punkt_sha256(mall, punkt_a, "b" * 64))

        mall_annan_id = ParametriseradMall(
            mall_id="annan_mall",
            bas_recept_sha256=mall.bas_recept_sha256,
            parametrar=mall.parametrar,
            villkor=mall.villkor,
            geometrier=mall.geometrier,
            bas_regn_mm=mall.bas_regn_mm,
            bas_klimatfaktor=mall.bas_klimatfaktor,
            bas_varaktighet_min=mall.bas_varaktighet_min,
            efterrinning_s=mall.efterrinning_s,
        )
        self.assertNotEqual(sha_a, berakna_punkt_sha256(mall_annan_id, punkt_a))

        nya_geom = dict(mall.geometrier)
        nya_geom["gard"] = _rektangel(150002.0, 6576002.0, 150007.0, 6576006.0)
        mall_annan_geom = ParametriseradMall(
            mall_id=mall.mall_id,
            bas_recept_sha256=mall.bas_recept_sha256,
            parametrar=mall.parametrar,
            villkor=mall.villkor,
            geometrier=nya_geom,
            bas_regn_mm=mall.bas_regn_mm,
            bas_klimatfaktor=mall.bas_klimatfaktor,
            bas_varaktighet_min=mall.bas_varaktighet_min,
            efterrinning_s=mall.efterrinning_s,
        )
        self.assertNotEqual(sha_a, berakna_punkt_sha256(mall_annan_geom, punkt_a))

    def test_validera_byggbarhet_samlar_alla_fel_utan_kortslutning(self) -> None:
        mall = self._standard_mall()

        with self.assertRaises(SurrogatFel):
            validera_byggbarhet("inte_en_mall", {})  # type: ignore[arg-type]
        with self.assertRaises(SurrogatFel):
            validera_byggbarhet(mall, ["inte_mapping"])  # type: ignore[arg-type]

        giltig = {
            "gard_hojd": 0.1,
            "magasin_djup": 0.5,
            "vall_hojd": 0.4,
            "hard_andel": 0.5,
            "klimatfaktor": 1.2,
            "varaktighet": 60.0,
        }
        ok, orsaker = validera_byggbarhet(mall, giltig)
        self.assertTrue(ok)
        self.assertEqual(orsaker, [])

        # Blandade fel: saknad nyckel, extra nyckel, NaN/bool, utanför intervall, fel nivå
        blandad = {
            "gard_hojd": math.nan,
            "magasin_djup": 0.25,  # ej i (0.0, 0.5, 1.0, 1.5)
            "vall_hojd": True,
            "hard_andel": 1.4,
            "klimatfaktor": 1.2,
            # "varaktighet" saknas
            "okand_nyckel": 99.0,
        }
        ok_b, orsaker_b = validera_byggbarhet(mall, blandad)  # type: ignore[arg-type]
        self.assertFalse(ok_b)
        samman = " | ".join(orsaker_b)
        self.assertIn("gard_hojd", samman)
        self.assertIn("magasin_djup", samman)
        self.assertIn("vall_hojd", samman)
        self.assertIn("hard_andel", samman)
        self.assertIn("varaktighet", samman)
        self.assertIn("okand_nyckel", samman)

        # Villkorstest: båda villkoren utvärderas utan kortslutning
        obyggbar_villkor = {
            "gard_hojd": -0.5,
            "magasin_djup": 1.5,
            "vall_hojd": 1.0,  # 1.5 + 1.0 > 2.0 (fel 1), men -0.5 + 1.0 >= -0.2 (ok)
            "hard_andel": 0.5,
            "klimatfaktor": 1.1,
            "varaktighet": 60.0,
        }
        ok_v, orsaker_v = validera_byggbarhet(mall, obyggbar_villkor)
        self.assertFalse(ok_v)
        self.assertEqual(len(orsaker_v), 1)
        self.assertIn("schakt_och_vall", orsaker_v[0])

        with self.assertRaises(SurrogatFel):
            bygg_lapp_och_regn(mall, obyggbar_villkor)

        # Villkor som kastar SurrogatFel fångas i validera_byggbarhet
        mall_trasigt_villkor = ParametriseradMall(
            mall_id="trasigt_villkor",
            bas_recept_sha256=_BAS_SHA,
            parametrar=(ParameterSpec("x", "-", 0.5, 1.5, "klimatfaktor"),),
            villkor=(
                ByggbarhetsVillkor(
                    namn="saknad_koeff",
                    beskrivning="y <= 1",
                    koefficienter={"y": 1.0},
                    max_summa=1.0,
                ),
            ),
        )
        ok_tv, orsaker_tv = validera_byggbarhet(mall_trasigt_villkor, {"x": 1.0})
        self.assertFalse(ok_tv)
        self.assertIn("saknad_koeff", orsaker_tv[0])

    def test_k3_roundtrip_och_noll_delta_no_op(self) -> None:
        mall = ParametriseradMall(
            mall_id="minimal",
            bas_recept_sha256=_BAS_SHA,
            parametrar=(
                ParameterSpec("gard_hojd", "m", -0.5, 0.5, "hojdyta_delta_m"),
                ParameterSpec("magasin", "m", 0.0, 1.0, "magasin_djup_m"),
                ParameterSpec("vall", "m", 0.0, 1.0, "vall_hojd_m"),
            ),
            geometrier={
                "gard_hojd": _rektangel(150002.0, 6576002.0, 150006.0, 6576006.0),
                "magasin": _rektangel(150012.0, 6576012.0, 150016.0, 6576016.0),
                "vall": _rektangel(150008.0, 6576002.0, 150010.0, 6576010.0),
            },
        )
        noll_punkt = {"gard_hojd": 0.0, "magasin": 0.0, "vall": 0.0}
        lapp_noll, regn_noll = bygg_lapp_och_regn(mall, noll_punkt)
        self.assertEqual(lapp_noll.kontrakt, "K3/v1")
        self.assertEqual(ProjektLapp.fran_dict(lapp_noll.till_dict()), lapp_noll)
        self.assertEqual(regn_noll["regn_mm"], 60.0)

        geo = _geo(20, 20, dx=1.0)
        bas_z = np.full((20, 20), 10.5, dtype=np.float32)
        bas_osak = np.full((20, 20), 0.05, dtype=np.float32)
        bas_slag = np.ones((20, 20), dtype=np.uint8)
        bas_z_kopia = bas_z.copy()
        bas_osak_kopia = bas_osak.copy()
        bas_slag_kopia = bas_slag.copy()

        till_noll = tillampa_lapp(
            bas_z, bas_osak, bas_slag, geo, lapp_noll, bas_recept_sha256=_BAS_SHA
        )
        self.assertFalse(bool(np.any(till_noll.andrad_mask)))
        np.testing.assert_array_equal(bas_z, bas_z_kopia)
        np.testing.assert_array_equal(bas_osak, bas_osak_kopia)
        np.testing.assert_array_equal(bas_slag, bas_slag_kopia)

        # Full K3-lapp med alla operationer -> exakt roundtrip och stabil hash
        mall_full = self._standard_mall()
        punkt_full = {
            "gard_hojd": 0.2,
            "magasin_djup": 1.0,
            "vall_hojd": 0.5,
            "hard_andel": 0.4,
            "klimatfaktor": 1.3,
            "varaktighet": 45.0,
        }
        lapp1, _ = bygg_lapp_och_regn(mall_full, punkt_full)
        lapp2, _ = bygg_lapp_och_regn(mall_full, dict(reversed(list(punkt_full.items()))))
        self.assertEqual(lapp1.lapp_sha256(), lapp2.lapp_sha256())
        self.assertEqual(ProjektLapp.fran_dict(lapp1.till_dict()), lapp1)

    def test_hardgjord_andel_bisektion_konvex_och_icke_konvex_samt_nesting(self) -> None:
        # 1) Rektangel (8x10 m, 80 celler à 1x1 m så att kvartar hamnar exakt på cellkanter)
        rekt = _rektangel(150002.0, 6576002.0, 150010.0, 6576012.0)
        mall_rekt = ParametriseradMall(
            mall_id="hard_rekt",
            bas_recept_sha256=_BAS_SHA,
            parametrar=(ParameterSpec("andel", "andel", 0.0, 1.0, "hardgjord_andel"),),
            geometrier={"andel": rekt},
        )
        geo = _geo(14, 14, dx=1.0)
        bas_z = np.full((14, 14), 10.0, dtype=np.float32)
        bas_osak = np.zeros((14, 14), dtype=np.float32)
        bas_slag = np.full((14, 14), 2, dtype=np.uint8)

        tidigare_hard_mask = np.zeros((14, 14), dtype=bool)
        for p in (0.0, 0.25, 0.5, 0.75, 1.0):
            lapp, _ = bygg_lapp_och_regn(mall_rekt, {"andel": p})
            hard_area = sum(
                float(Polygon(ms.polygon).area)
                for ms in lapp.markslag_andringar
                if ms.markslag == 1
            )
            perm_area = sum(
                float(Polygon(ms.polygon).area)
                for ms in lapp.markslag_andringar
                if ms.markslag == 4
            )
            self.assertAlmostEqual(hard_area / 80.0, p, delta=1e-9)
            self.assertAlmostEqual((hard_area + perm_area) / 80.0, 1.0, delta=1e-9)

            till = tillampa_lapp(bas_z, bas_osak, bas_slag, geo, lapp, bas_recept_sha256=_BAS_SHA)
            hard_mask = till.markslag == 1
            perm_mask = till.markslag == 4
            self.assertEqual(int(np.sum(hard_mask)), round(p * 80))
            self.assertEqual(int(np.sum(perm_mask)), round((1.0 - p) * 80))
            # Monoton inkludering: hårdgjorda celler vid mindre p ingår i större p
            self.assertTrue(bool(np.all(tidigare_hard_mask <= hard_mask)))
            tidigare_hard_mask = hard_mask

        # 2) Icke-konvex L-formad polygon (area = 48 m²)
        l_poly = (
            (150002.0, 6576002.0),
            (150010.0, 6576002.0),
            (150010.0, 6576006.0),
            (150006.0, 6576006.0),
            (150006.0, 6576010.0),
            (150002.0, 6576010.0),
        )
        l_area = float(Polygon(l_poly).area)
        mall_l = ParametriseradMall(
            mall_id="hard_l",
            bas_recept_sha256=_BAS_SHA,
            parametrar=(ParameterSpec("andel", "andel", 0.0, 1.0, "hardgjord_andel"),),
            geometrier={"andel": l_poly},
        )
        lapp_l, _ = bygg_lapp_och_regn(mall_l, {"andel": 0.5})
        hard_l = [ms for ms in lapp_l.markslag_andringar if ms.markslag == 1]
        self.assertAlmostEqual(
            sum(float(Polygon(ms.polygon).area) for ms in hard_l) / l_area, 0.5, delta=1e-9
        )

        # 3) Icke-konvex C-formad polygon som ger MultiPolygon vid klippning på mitten
        c_poly = (
            (150002.0, 6576002.0),
            (150010.0, 6576002.0),
            (150010.0, 6576004.0),
            (150004.0, 6576004.0),
            (150004.0, 6576008.0),
            (150010.0, 6576008.0),
            (150010.0, 6576010.0),
            (150002.0, 6576010.0),
        )
        c_area = float(Polygon(c_poly).area)  # 40 m²
        mall_c = ParametriseradMall(
            mall_id="hard_c",
            bas_recept_sha256=_BAS_SHA,
            parametrar=(ParameterSpec("andel", "andel", 0.0, 1.0, "hardgjord_andel"),),
            geometrier={"andel": c_poly},
        )
        lapp_c, _ = bygg_lapp_och_regn(mall_c, {"andel": 0.75})
        perm_c = [ms for ms in lapp_c.markslag_andringar if ms.markslag == 4]
        hard_c = [ms for ms in lapp_c.markslag_andringar if ms.markslag == 1]
        self.assertGreaterEqual(len(perm_c), 2)  # Delad i två övre/nedre armar
        self.assertAlmostEqual(
            sum(float(Polygon(ms.polygon).area) for ms in hard_c) / c_area, 0.75, delta=1e-9
        )
        self.assertEqual(ProjektLapp.fran_dict(lapp_c.till_dict()), lapp_c)

    def test_magasin_massbalans_statisk_och_2d(self) -> None:
        geo = _geo(16, 16, dx=1.0)
        bas_z = np.full((16, 16), 11.0, dtype=np.float32)
        bas_osak = np.zeros((16, 16), dtype=np.float32)
        bas_slag = np.ones((16, 16), dtype=np.uint8)
        bas_indata = MotorIndata(mark_z=bas_z, osakerhet_z=bas_osak, markslag=bas_slag, geo=geo)

        mall = ParametriseradMall(
            mall_id="mag_test",
            bas_recept_sha256=_BAS_SHA,
            parametrar=(ParameterSpec("djup", "m", 0.0, 2.0, "magasin_djup_m"),),
            geometrier={"djup": _rektangel(150006.0, 6576006.0, 150010.0, 6576010.0)},
            bas_regn_mm=100.0,
            bas_varaktighet_min=10.0,
            efterrinning_s=300.0,
        )
        lapp, regn = bygg_lapp_och_regn(mall, {"djup": 1.0})
        till = tillampa_lapp(bas_z, bas_osak, bas_slag, geo, lapp, bas_recept_sha256=_BAS_SHA)

        # Sänkgraf har exakt magasinsvolym 16 m³
        graf = bygg_sankgraf(till.mark_z, till.osakerhet_z, till.markslag, till.geo)
        self.assertGreaterEqual(sum(n.max_volym_m3 for n in graf.noder.values()), 16.0 - 1e-6)

        mottagare = [
            Mottagare("mag_c", "Magasin centrum", 150008.5, 6576008.5, 0.20, radie_m=0.5)
        ]
        m_stat = FlodenMotor("statisk")
        m_stat.forbered_bas(bas_indata, bas_recept_sha256=_BAS_SHA)
        res_stat = m_stat.kor(till, regn, mottagare, berakna_punkt_sha256(mall, {"djup": 1.0}))
        assert res_stat.volymfel_rel is not None
        self.assertLess(res_stat.volymfel_rel, 1e-12)
        self.assertGreater(res_stat.djup_per_mottagare_m["mag_c"], 0.4)

        m_2d = FlodenMotor("2d", subgrid_faktor=2)
        res_2d = m_2d.kor(till, regn, mottagare, berakna_punkt_sha256(mall, {"djup": 1.0}))
        assert res_2d.volymfel_rel is not None
        self.assertLess(res_2d.volymfel_rel, 1e-12)
        self.assertGreater(res_2d.djup_per_mottagare_m["mag_c"], 0.3)

    def test_vall_paritet_statisk_2d_och_lisflood_samt_brytlinje_lage(self) -> None:
        # Lutande plan från väster (hög) till öster (sänka med mottagare)
        geo = _geo(16, 20, dx=1.0)
        kol_x = np.arange(20, dtype=np.float32)
        bas_z = np.broadcast_to(12.0 - 0.1 * kol_x, (16, 20)).copy()
        bas_z[:, 14:18] = 10.0  # Uppsamlingssänka öster om vallen
        bas_z[:, 18:20] = 12.0
        bas_z[0:2, :] = 13.0
        bas_z[-2:, :] = 13.0
        bas_z[:, 0:2] = 13.0
        bas_osak = np.zeros((16, 20), dtype=np.float32)
        bas_slag = np.ones((16, 20), dtype=np.uint8)
        mottagare = [
            Mottagare("ost_sanka", "Östra sänkan", 150016.5, 6576008.5, 0.10, radie_m=0.5)
        ]

        # 2 m bred polygonvall tvärs över flödesvägen (kol 8..10, inpassad mot 2x2 subgrid)
        mall_poly = ParametriseradMall(
            mall_id="vall_poly",
            bas_recept_sha256=_BAS_SHA,
            parametrar=(ParameterSpec("vall", "m", 0.0, 2.0, "vall_hojd_m"),),
            geometrier={"vall": _rektangel(150008.0, 6576002.0, 150010.0, 6576014.0)},
            bas_regn_mm=80.0,
            bas_varaktighet_min=10.0,
            efterrinning_s=300.0,
        )
        lapp_0, regn = bygg_lapp_och_regn(mall_poly, {"vall": 0.0})
        lapp_h, _ = bygg_lapp_och_regn(mall_poly, {"vall": 1.5})

        till_0 = tillampa_lapp(bas_z, bas_osak, bas_slag, geo, lapp_0, bas_recept_sha256=_BAS_SHA)
        till_h = tillampa_lapp(bas_z, bas_osak, bas_slag, geo, lapp_h, bas_recept_sha256=_BAS_SHA)

        m_stat = FlodenMotor("statisk")
        d_stat_0 = m_stat.kor(till_0, regn, mottagare, "p0").djup_per_mottagare_m["ost_sanka"]
        d_stat_h = m_stat.kor(till_h, regn, mottagare, "ph").djup_per_mottagare_m["ost_sanka"]
        self.assertLess(d_stat_h, d_stat_0 - 0.10)

        m_2d = FlodenMotor("2d", subgrid_faktor=2)
        d_2d_0 = m_2d.kor(till_0, regn, mottagare, "p0").djup_per_mottagare_m["ost_sanka"]
        d_2d_h = m_2d.kor(till_h, regn, mottagare, "ph").djup_per_mottagare_m["ost_sanka"]
        self.assertLess(d_2d_h, d_2d_0 - 0.05)

        with tempfile.TemporaryDirectory() as tmp:
            exp = exportera_lisflood_indata(
                till_h.mark_z,
                till_h.geo,
                regn["regn_mm_h"],
                regn["varaktighet_s"],
                Path(tmp) / "lisflood",
                markslag=till_h.markslag,
            )
            self.assertTrue(exp.dem_fil.is_file())
            self.assertTrue(exp.rain_fil.is_file())
            self.assertTrue(exp.par_fil.is_file())
            par_txt = exp.par_fil.read_text(encoding="utf-8")
            self.assertIn("sim_time        600.000", par_txt)
            # Verifiera att vallceller i exporterad DEM höjdes med 1.5 m
            dem_rader = exp.dem_fil.read_text(encoding="utf-8").splitlines()[6:]
            dem_vals = np.array([[float(x) for x in rad.split()] for rad in dem_rader])
            self.assertGreater(float(dem_vals[8, 9]), float(bas_z[8, 9]) + 1.4)

        # Brytlinjeläge för vall_hojd_m: 0.0 -> inga brytlinjer, > 0.0 -> LappBrytlinje
        mall_linje = ParametriseradMall(
            mall_id="vall_linje",
            bas_recept_sha256=_BAS_SHA,
            parametrar=(ParameterSpec("vall", "m", 0.0, 2.0, "vall_hojd_m"),),
            geometrier={
                "vall": GeometriSpec(
                    polygon=((150009.5, 6576001.0), (150009.5, 6576015.0)),
                    typ="brytlinje",
                    brytlinje_typ="bankkant",
                )
            },
        )
        lapp_l0, _ = bygg_lapp_och_regn(mall_linje, {"vall": 0.0})
        lapp_lh, _ = bygg_lapp_och_regn(mall_linje, {"vall": 0.6})
        self.assertEqual(lapp_l0.brytlinjer_nya, ())
        self.assertEqual(len(lapp_lh.brytlinjer_nya), 1)
        self.assertIsInstance(lapp_lh.brytlinjer_nya[0], LappBrytlinje)
        self.assertEqual(lapp_lh.brytlinjer_nya[0].hojd_m, 0.6)

    def test_regnskalning_klimatfaktor_och_dahlstrom_idf(self) -> None:
        mall = ParametriseradMall(
            mall_id="regn_skala",
            bas_recept_sha256=_BAS_SHA,
            parametrar=(
                ParameterSpec("kf", "-", 1.0, 1.5, "klimatfaktor"),
                ParameterSpec("dur", "min", 10.0, 120.0, "regn_varaktighet_min"),
            ),
            bas_regn_mm=50.0,
            bas_klimatfaktor=1.0,
            bas_varaktighet_min=60.0,
            efterrinning_s=300.0,
        )
        _, regn = bygg_lapp_och_regn(mall, {"kf": 1.4, "dur": 30.0})
        self.assertAlmostEqual(regn["regn_mm"], 70.0)
        self.assertAlmostEqual(regn["klimatfaktor"], 1.4)
        self.assertAlmostEqual(regn["varaktighet_min"], 30.0)
        self.assertAlmostEqual(regn["varaktighet_s"], 1800.0)
        self.assertAlmostEqual(regn["regn_mm_h"], 140.0)
        self.assertAlmostEqual(regn["regn_tid_slut_s"], 2100.0)
        self.assertAlmostEqual(regn["slut_tid_s"], 2100.0)

        # Dahlström (2010) när aterkomsttid_ar är satt
        mall_idf = ParametriseradMall(
            mall_id="regn_idf",
            bas_recept_sha256=_BAS_SHA,
            parametrar=(
                ParameterSpec("kf", "-", 1.0, 1.5, "klimatfaktor"),
                ParameterSpec("dur", "min", 5.0, 120.0, "regn_varaktighet_min"),
            ),
            aterkomsttid_ar=100.0,
            efterrinning_s=0.0,
        )
        _, regn_idf = bygg_lapp_och_regn(mall_idf, {"kf": 1.2, "dur": 60.0})
        self.assertGreater(regn_idf["regn_mm"], 40.0)
        self.assertAlmostEqual(regn_idf["regn_mm_h"], regn_idf["regn_mm"])

        # Referensnivå + slänt på hojdyta_delta_m
        mall_slant = ParametriseradMall(
            mall_id="slant_test",
            bas_recept_sha256=_BAS_SHA,
            parametrar=(ParameterSpec("schakt", "m", -1.0, 1.0, "hojdyta_delta_m"),),
            geometrier={
                "schakt": GeometriSpec(
                    polygon=_rektangel(150004.0, 6576004.0, 150008.0, 6576008.0),
                    referens_niva_rh2000=10.5,
                    slant_forhallande=2.0,
                    slant_markslag=4,
                    markslag=4,
                )
            },
        )
        lapp_s, _ = bygg_lapp_och_regn(mall_slant, {"schakt": -0.3})
        self.assertEqual(len(lapp_s.hojdytor), 1)
        self.assertAlmostEqual(lapp_s.hojdytor[0].hojd_rh2000 or 0.0, 10.2)
        self.assertEqual(lapp_s.hojdytor[0].slant_forhallande, 2.0)
        self.assertEqual(ProjektLapp.fran_dict(lapp_s.till_dict()), lapp_s)
