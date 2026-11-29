"""Vattenmodulen (skyfall) ovanpå kärnan: blåytor vid X mm, scenario → lapp, lösare i grafen.

Importen anmäler analystyperna `blaytor_mm`, `maxdjup_2d`, `fara_2d` och `tid_till_djup`
till kärnans frågelager.
"""

from __future__ import annotations

from vatten.blaytor import (
    Blaytemodell,
    BlaytorFel,
    BlaytorResultat,
    blaytor_vid_mm,
    k1_filer,
    las_k1,
    skriv_blaytor,
)
from vatten.losare import (
    LOSARE_BLAYTOR,
    LOSARE_BLAYTOR_SCENARIO,
    LOSARE_SANKGRAF,
    blaytor_nod,
    registrera,
    registrera_bas,
    registrera_scenarier,
)
from vatten.losare_2d import LOSARE_2D, nod_2d, registrera_2d
from vatten.rimlighet import (
    ARTEFAKT_MAX_DJUP_UTANFOR_VATTEN_M,
    ARTEFAKT_MIN_MARK_Z_RH2000_M,
    MAX_FYSIKALISK_HASTIGHET_M_S,
    ArtefaktFlagga,
    RimlighetsFel,
    RimlighetsRapport,
    kontrollera_skyfall_rimlighet,
)
from vatten.scenario_lapp import ScenarioLappFel, scenario_till_lapp, tillampa_scenario

registrera()
registrera_2d()

__all__ = [
    "ARTEFAKT_MAX_DJUP_UTANFOR_VATTEN_M",
    "ARTEFAKT_MIN_MARK_Z_RH2000_M",
    "LOSARE_2D",
    "LOSARE_BLAYTOR",
    "LOSARE_BLAYTOR_SCENARIO",
    "LOSARE_SANKGRAF",
    "MAX_FYSIKALISK_HASTIGHET_M_S",
    "ArtefaktFlagga",
    "BlaytorFel",
    "BlaytorResultat",
    "Blaytemodell",
    "RimlighetsFel",
    "RimlighetsRapport",
    "ScenarioLappFel",
    "blaytor_nod",
    "blaytor_vid_mm",
    "kontrollera_skyfall_rimlighet",
    "nod_2d",
    "registrera_2d",
    "k1_filer",
    "las_k1",
    "registrera",
    "registrera_bas",
    "registrera_scenarier",
    "scenario_till_lapp",
    "skriv_blaytor",
    "tillampa_scenario",
]
