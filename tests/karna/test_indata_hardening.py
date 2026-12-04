# ruff: noqa: E501
"""Direkta enhetstester för kärnans indatahärdning (Reviewer 9 + syskonsvep)."""

from __future__ import annotations

import pytest

from karna.analyslosare import LosarFel
from karna.ekologi_losare import Konnektivitet
from karna.ritat import RitatFel, kontrollera_andringar, kontrollera_ring
from karna.ritlager import RitlagerFel, kontrollera_dokument, kontrollera_lager
from karna.scenario import Andring, ScenarioFel
from lapp.kontrakt import (
    HojdYta,
    LappBrytlinje,
    LappBrytlinjeBort,
    LappByggnad,
    LappFel,
    LappGata,
    LappMagasin,
    LappMarkslag,
    LappOperation,
    LappOppning,
    ProjektLapp,
    normalisera_lutning,
)


def test_ekologi_losare_avvisar_overflow_och_ohashbar_profil() -> None:
    losare = Konnektivitet()
    for bad_param in (
        {"artprofil": "pollinerare", "cellstorlek_m": 10**400},
        {"artprofil": "pollinerare", "max_flackar": 10**400},
        {"artprofil": "pollinerare", "max_celler": 10**400},
        {"artprofil": "pollinerare", "spridning_faktor_intervall": [10**400, 1.25]},
        {"artprofil": "pollinerare", "motstand_faktor_intervall": [0.8, 10**400]},
        {"artprofil": {"a": 1}},
        {"artprofil": ["pollinerare"]},
        {"natverk": {"a": 1}},
    ):
        with pytest.raises(LosarFel):
            losare.validera_parametrar(bad_param)


def test_ritat_kontrollera_ring_och_andringar_avvisar_ohashbart_och_dict() -> None:
    with pytest.raises(RitatFel):
        kontrollera_ring([{"a": 1}], "Test")  # type: ignore[list-item]
    with pytest.raises(RitatFel):
        kontrollera_ring({"a": 1}, "Test")  # type: ignore[arg-type]
    with pytest.raises(RitatFel):
        kontrollera_ring("abcd", "Test")  # type: ignore[arg-type]

    rutor = [(0.0, 0.0, 100.0, 100.0)]
    poly = {"type": "Polygon", "coordinates": [[[10, 10], [20, 10], [20, 20], [10, 10]]]}
    for bad_typ in ({"a": 1}, ["byggnad_ny"], 123, None, True):
        with pytest.raises(RitatFel):
            kontrollera_andringar(
                [
                    {
                        "typ": bad_typ,
                        "andring_id": "a1",
                        "geometri": poly,
                        "egenskaper": {"hojd_m": 8.0},
                    }
                ],
                rutor,
            )


def test_ritlager_kontrollera_lager_och_linje_avvisar_ohashbart() -> None:
    for bad_lager in (
        {
            "lager_id": "hus",
            "namn": "Hus",
            "roll": "byggnad",
            "egenskaper_mall": {"hojd_m": {"a": 1}},
        },
        {
            "lager_id": "hus",
            "namn": "Hus",
            "roll": "byggnad",
            "egenskaper_mall": {"hojd_m": ["tal"]},
        },
        {
            "lager_id": "hus",
            "namn": "Hus",
            "roll": {"a": 1},
        },
        {
            "lager_id": "hus",
            "namn": "Hus",
            "roll": "byggnad",
            "geometri": {"a": 1},
        },
        {
            "lager_id": "hus",
            "namn": "Hus",
            "roll": "byggnad",
            "dataklass": {"a": 1},
        },
    ):
        with pytest.raises(RitlagerFel):
            kontrollera_lager(bad_lager)

    # Linjeobjekt med bool-koordinat eller sträng-koordinat avvisas med RitlagerFel
    with pytest.raises(RitlagerFel):
        kontrollera_dokument(
            {
                "lager": [
                    {
                        "lager_id": "mur",
                        "namn": "Mur",
                        "roll": "brytlinje",
                    }
                ],
                "objekt": [
                    {
                        "objekt_id": "m1",
                        "lager_id": "mur",
                        "geometri": {"type": "LineString", "coordinates": [[True, False], [10, 10]]},
                        "egenskaper": {"typ": "mur", "hojd_m": 1.0},
                    }
                ],
            }
        )


def test_scenario_andring_och_lapp_kontrakt_syskonhardning() -> None:
    poly = {"type": "Polygon", "coordinates": [[[0, 0], [10, 0], [10, 10], [0, 0]]]}
    with pytest.raises(ScenarioFel):
        Andring(typ={"a": 1}, andring_id="a1", geometri=poly, egenskaper={})  # type: ignore[arg-type]
    with pytest.raises(ScenarioFel):
        Andring(typ="byggnad_bort", andring_id="a1", geometri=None, egenskaper=123)  # type: ignore[arg-type]
    with pytest.raises(ScenarioFel):
        Andring.fran_dict({"typ": {"a": 1}, "andring_id": "a1", "geometri": poly})

    with pytest.raises(LappFel):
        LappOperation(typ={"a": 1}, lager="x")  # type: ignore[arg-type]
    with pytest.raises(LappFel):
        LappBrytlinje.fran_dict(
            {
                "brytlinje_id": "b1",
                "koordinater": [[0, 0], [10, 0]],
                "typ": "mur",
                "hojd_m": 10**400,
            }
        )
    with pytest.raises(LappFel):
        LappBrytlinjeBort.fran_dict(
            {
                "bort_id": "b2",
                "koordinater": [[0, 0], [10, 0]],
                "tolerans_m": 10**400,
            }
        )
    with pytest.raises(LappFel):
        LappOppning.fran_dict(
            {
                "oppning_id": "o1",
                "koordinater": [[0, 0], [10, 0]],
                "typ": "trumma",
                "bredd_m": 10**400,
                "botten_rh2000": 5.0,
            }
        )


def test_lapp_kontrakt_normalisera_lutning_och_hojdyta_hardning() -> None:
    import warnings

    # _punkt3 med 10**400, sträng, dict, bool i samtliga fyra lutningsformer
    for bad_val in (10**400, "abc", "1.5", {"a": 1}, True, False, None, float("nan"), float("inf")):
        for lut in (
            {"punkter": [[0.0, 0.0, bad_val], [10.0, 0.0, 1.0], [0.0, 10.0, 2.0]]},
            {"a": [0.0, 0.0, bad_val], "b": [10.0, 0.0, 1.0]},
            {"punkt": [0.0, 0.0, bad_val], "fall": 0.02},
            {
                "hojdlinje_a": [[0.0, 0.0, bad_val], [0.0, 10.0, 1.0]],
                "hojdlinje_b": [[10.0, 0.0, 2.0], [10.0, 10.0, 2.0]],
            },
        ):
            with pytest.raises(LappFel):
                normalisera_lutning(lut)

    # Blandade nyckeltyper i normalisera_lutning får aldrig ge TypeError
    with pytest.raises(LappFel):
        normalisera_lutning({1: 2, "a": 3})

    # Stora ändliga 1e308-koordinater: kolinjära -> LappFel, icke-kolinjära -> ingen varning/krasch
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        with pytest.raises(LappFel):
            normalisera_lutning(
                {"punkter": [[1e308, 0.0, 1.0], [1e308, 1.0, 2.0], [1e308, 2.0, 3.0]]}
            )
        ok_huge = normalisera_lutning(
            {"punkter": [[-1e308, 0.0, 1.0], [1e308, 0.0, 2.0], [0.0, 1e308, 3.0]]}
        )
        assert len(ok_huge["punkter"]) == 3

    # HojdYta markslag / slant_markslag / fran_dict med ogiltiga typer/tal
    poly = ((0.0, 0.0), (10.0, 0.0), (0.0, 10.0))
    for bad_ms in ({"a": 1}, "abc", True, 1.5, 10**400, 10):
        with pytest.raises(LappFel):
            HojdYta(yta_id="y1", polygon=poly, hojd_rh2000=5.0, markslag=bad_ms)  # type: ignore[arg-type]
        with pytest.raises(LappFel):
            HojdYta(
                yta_id="y2",
                polygon=poly,
                hojd_rh2000=5.0,
                slant_forhallande=2.0,
                slant_markslag=bad_ms,  # type: ignore[arg-type]
            )
        with pytest.raises(LappFel):
            LappMarkslag(omrade_id="m1", polygon=poly, markslag=bad_ms)  # type: ignore[arg-type]
        with pytest.raises(LappFel):
            LappMagasin(magasin_id="mag1", polygon=poly, volym_m3=10.0, markslag=bad_ms)  # type: ignore[arg-type]
        with pytest.raises(LappFel):
            LappGata(
                gata_id="g1",
                mittlinje=((0.0, 0.0), (10.0, 0.0)),
                sektion="standard-12m",
                markslag_korbana=bad_ms,  # type: ignore[arg-type]
            )

    # Syskon: _validera_punkt / fran_dict med 10**400, bool, dict, str
    for bad_p in ([10**400, 0.0], [True, 0.0], ["abc", 0.0], [{"a": 1}, 0.0], "ab", {"a": 1, "b": 2}):
        with pytest.raises(LappFel):
            HojdYta(yta_id="yp", polygon=(bad_p, (10.0, 0.0), (0.0, 10.0)), hojd_rh2000=5.0)  # type: ignore[arg-type]
    with pytest.raises(LappFel):
        HojdYta.fran_dict(
            {
                "yta_id": "yf",
                "polygon": [[0.0, 0.0], [10.0, 0.0], [0.0, 10.0]],
                "delta_m": 10**400,
            }
        )
    with pytest.raises(LappFel):
        LappByggnad.fran_dict(
            {
                "byggnad_id": "b1",
                "polygon": [[0, 0], [10, 0], [0, 10]],
                "entre_rh2000": 10**400,
                "entre_punkt": [1.0, 1.0],
            }
        )
    with pytest.raises(LappFel):
        LappGata.fran_dict(
            {
                "gata_id": "g1",
                "mittlinje": [[0, 0], [10, 0]],
                "sektion": "standard-12m",
                "profil_rh2000": [10**400, 10.0],
            }
        )
    with pytest.raises(LappFel):
        ProjektLapp.fran_dict(
            {
                "kontrakt": "K3/v1",
                "lapp_id": "p1",
                "bas_recept": ["abc"],
                "operationer": [],
                "hojdytor": 123,
            }
        )


def test_challenger6_koordinater_och_experiment_och_dynamik_hardning() -> None:
    import numpy as np

    from dynamik.intervall import kor_monoton_intervallanalys
    from dynamik.nodmodell import DynamikFel, DynamikResultat, EntrePunkt, utvardera_entreer
    from dynamik.risk import berakna_kumulativ_oversvamningsrisk
    from gemensamt.koordinater import (
        KoordinatFel,
        skapa_transformator,
        skapa_transformator_till_3011,
        transformera,
    )
    from lapp.experiment import (
        DikeAtgard,
        ExperimentAtgarder,
        ExperimentFel,
        GrundmodellRattning,
        HojdRattning,
        MarkJusteringAtgard,
        OppnaPassage,
        tillampa_experiment,
        tillampa_grundmodell_rattning,
    )
    from lapp.fore_efter import _utvardera_projekt_entreer
    from lapp.tillampa import LappTillampning, RegistreradEntre
    from sankgraf.hierarki import bygg_sankgraf
    from testsvit.k1_io import GeoTransformInfo

    # Gap 2 unit: koordinater
    for bad_epsg in (999999, 0, -1, True):
        with pytest.raises(KoordinatFel):
            skapa_transformator_till_3011(bad_epsg)  # type: ignore[arg-type]
        with pytest.raises(KoordinatFel):
            skapa_transformator(bad_epsg, 3011)  # type: ignore[arg-type]
        with pytest.raises(KoordinatFel):
            transformera(1.0, 2.0, bad_epsg)  # type: ignore[arg-type]

    # Gap 3 unit: lapp.experiment
    for bad_val in (10**400, np.bool_(True), True, "1.5", b"1.5", float("inf"), float("nan")):
        with pytest.raises(ExperimentFel):
            DikeAtgard(
                atgard_id="d1",
                linje=((150001.0, 6576001.0), (150005.0, 6576001.0)),
                djup_m=bad_val,  # type: ignore[arg-type]
            )
        with pytest.raises(ExperimentFel):
            HojdRattning(
                rattning_id="h1",
                polygon=((150001.0, 6576001.0), (150005.0, 6576001.0), (150001.0, 6576005.0)),
                delta_z_m=bad_val,  # type: ignore[arg-type]
            )

    geo = GeoTransformInfo(
        bredd=10,
        hojd=10,
        x_min=150000.0,
        y_max=6576010.0,
        pixelstorlek_x=1.0,
        pixelstorlek_y=1.0,
        epsg=3011,
        dtype="float32",
    )
    mark_z = np.full((10, 10), 10.0, dtype=np.float32)
    osak_z = np.full((10, 10), 0.05, dtype=np.float32)
    markslag = np.full((10, 10), 4, dtype=np.uint8)

    for poly_bad in (
        ((-1e308, -1e308), (1e308, -1e308), (1e308, 1e308)),
        ((-1e200, -1e200), (1e200, -1e200), (1e200, 1e200)),
    ):
        with pytest.raises(ExperimentFel):
            tillampa_grundmodell_rattning(
                mark_z,
                osak_z,
                markslag,
                geo,
                GrundmodellRattning(
                    hojd_rattningar=(
                        HojdRattning(rattning_id="r_ovf", polygon=poly_bad, delta_z_m=0.1),
                    )
                ),
            )
        with pytest.raises(ExperimentFel):
            tillampa_experiment(
                mark_z,
                osak_z,
                markslag,
                geo,
                ExperimentAtgarder(
                    mark_justeringar=(
                        MarkJusteringAtgard(atgard_id="m_ovf", polygon=poly_bad, delta_z_m=0.1),
                    )
                ),
            )

    for linje_bad in (
        ((150002.0, 6576002.0), (1e308, 1e308)),
        ((150002.0, 6576002.0), (1e200, 1e200)),
    ):
        with pytest.raises(ExperimentFel):
            tillampa_grundmodell_rattning(
                mark_z,
                osak_z,
                markslag,
                geo,
                GrundmodellRattning(
                    passager=(OppnaPassage(passage_id="p_ovf", typ="bro", linje=linje_bad),)
                ),
            )
        with pytest.raises(ExperimentFel):
            tillampa_experiment(
                mark_z,
                osak_z,
                markslag,
                geo,
                ExperimentAtgarder(
                    diken=(DikeAtgard(atgard_id="d_ovf", linje=linje_bad, djup_m=0.4),)
                ),
            )

    # Legitimt utanför-rutnät-klippning + lång ändlig linje i _supercover_celler fungerar utan hängning
    res_ok = tillampa_experiment(
        mark_z,
        osak_z,
        markslag,
        geo,
        ExperimentAtgarder(
            mark_justeringar=(
                MarkJusteringAtgard(
                    atgard_id="m_out",
                    polygon=((150200.0, 6576200.0), (150210.0, 6576200.0), (150200.0, 6576210.0)),
                    delta_z_m=0.2,
                ),
            ),
            diken=(
                DikeAtgard(
                    atgard_id="d_long",
                    linje=((150002.0, 6576002.0), (150002.0 + 1e9, 6576002.0)),
                    djup_m=0.3,
                ),
            ),
        ),
    )
    assert res_ok.antal_andrade_celler > 0

    # Gap 4 & 5 unit: dynamik.nodmodell, dynamik.intervall, dynamik.risk, lapp.fore_efter
    graf = bygg_sankgraf(mark_z, osak_z, markslag, geo)
    tom_dyn = DynamikResultat(
        tider_s=(0.0, 60.0),
        noder={},
        max_djup_m=np.zeros((10, 10), dtype=np.float32),
        tid_till_0_1m_s=np.full((10, 10), np.nan, dtype=np.float32),
        tid_till_0_2m_s=np.full((10, 10), np.nan, dtype=np.float32),
        overfallsordning=[],
        in_m3=0.0,
        lagrat_m3=0.0,
        ut_m3=0.0,
        volymfel_rel=0.0,
        kortid_s=0.0,
        metod="handelsestyrd",
    )
    bad_entre = EntrePunkt(entre_id="e_1e308", e_m=1e308, n_m=1e308, gransdjup_m=0.1)
    with pytest.raises(DynamikFel):
        utvardera_entreer(tom_dyn, graf, [bad_entre])
    with pytest.raises(DynamikFel):
        kor_monoton_intervallanalys(
            graf,
            (0.0, 600.0),
            (20.0, 20.0),
            entreer=[bad_entre],
        )
    with pytest.raises(DynamikFel):
        kor_monoton_intervallanalys(
            graf,
            (0.0, 600.0),
            (20.0, 20.0),
            klimatfaktor_intervall=(10**400, 1.2),  # type: ignore[arg-type]
        )
    with pytest.raises(DynamikFel):
        berakna_kumulativ_oversvamningsrisk(
            graf,
            entreer=[bad_entre],
        )
    with pytest.raises(DynamikFel):
        berakna_kumulativ_oversvamningsrisk(
            graf,
            gransdjup_m=10**400,  # type: ignore[arg-type]
        )

    till = LappTillampning(
        lapp_id="lp",
        bas_recept_sha256="a" * 64,
        nytt_recept_sha256="b" * 64,
        recept_data={},
        mark_z=mark_z,
        osakerhet_z=osak_z,
        markslag=markslag,
        geo=geo,
        andrad_mask=np.zeros((10, 10), dtype=bool),
        projekt_mask=np.zeros((10, 10), dtype=bool),
        bas_brytlinjer=(),
        kantstens_brytlinjer=(),
        oppningar=(),
        registrerade_entreer=(
            RegistreradEntre(
                byggnad_id="b_1e308",
                entre_punkt=(1e308, 1e308),
                entre_rh2000=10.5,
                gransdjup_m=0.1,
            ),
        ),
        magasin_botten_rh2000={},
    )
    with pytest.raises(LappFel):
        _utvardera_projekt_entreer(till, graf, tom_dyn)
