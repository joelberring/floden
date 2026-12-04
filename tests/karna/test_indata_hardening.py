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
