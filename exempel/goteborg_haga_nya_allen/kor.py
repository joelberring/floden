# SPDX-License-Identifier: GPL-3.0-or-later
"""Körbart öppet Göteborgsexempel: Haga / Nya Allén (samtliga Floden-domäner).

Körs utan stängda data:
    PYTHONPATH=src .venv/bin/python exempel/goteborg_haga_nya_allen/kor.py
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

EXEMPEL_ROT = Path(__file__).resolve().parent
REPO_ROT = EXEMPEL_ROT.parents[1]
for _p in (REPO_ROT, REPO_ROT / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from exempel.goteborg_gemensamt import GoteborgExempelKonfig, kor_cli  # noqa: E402, I001
from surrogat import (  # noqa: E402
    ByggbarhetsVillkor,
    GeometriSpec,
    Mottagare,
    ParameterSpec,
    ParametriseradMall,
)


def _rekt(e0: float, n0: float, e1: float, n1: float) -> tuple[tuple[float, float], ...]:
    return ((e0, n0), (e1, n0), (e1, n1), (e0, n1))


def bygg_haga_designrum(bas_recept_sha256: str) -> tuple[Any, list[Any]]:
    """Designrum för Haga / Hagakyrkan / Nya Allén i EPSG:3011."""
    parametrar = (
        ParameterSpec("gard_hojd_delta_m", "m", -0.35, 0.35, "hojdyta_delta_m"),
        ParameterSpec("magasin_djup_m", "m", 0.00, 1.00, "magasin_djup_m"),
        ParameterSpec("vall_hojd_m", "m", 0.00, 0.70, "vall_hojd_m"),
        ParameterSpec("hardgjord_andel", "andel", 0.25, 0.90, "hardgjord_andel"),
        ParameterSpec("klimatfaktor", "-", 1.20, 1.40, "klimatfaktor"),
        ParameterSpec("regn_varaktighet_min", "min", 5.0, 10.0, "regn_varaktighet_min"),
    )
    geometrier = {
        "gard_hojd_delta_m": GeometriSpec(
            polygon=_rekt(-209780.0, 6413745.0, -209760.0, 6413765.0),
            slant_forhallande=2.0,
        ),
        "magasin_djup_m": GeometriSpec(
            polygon=_rekt(-209805.0, 6413775.0, -209785.0, 6413795.0),
        ),
        "vall_hojd_m": GeometriSpec(
            polygon=_rekt(-209815.0, 6413830.0, -209785.0, 6413838.0),
            slant_forhallande=1.5,
        ),
        "hardgjord_andel": GeometriSpec(
            polygon=_rekt(-209760.0, 6413770.0, -209740.0, 6413790.0),
        ),
    }
    villkor = (
        ByggbarhetsVillkor(
            namn="schaktbalans_haga",
            beskrivning="gard_hojd_delta_m - 0.5 * magasin_djup_m <= 0.15",
            koefficienter={"gard_hojd_delta_m": 1.0, "magasin_djup_m": -0.5},
            max_summa=0.15,
        ),
        ByggbarhetsVillkor(
            namn="dagvatten_kapacitet_haga",
            beskrivning="0.5 * hardgjord_andel - magasin_djup_m <= 0.25",
            koefficienter={"hardgjord_andel": 0.5, "magasin_djup_m": -1.0},
            max_summa=0.25,
        ),
    )
    mall = ParametriseradMall(
        mall_id="goteborg_haga_nya_allen_v1",
        bas_recept_sha256=bas_recept_sha256,
        parametrar=parametrar,
        villkor=villkor,
        geometrier=geometrier,
        bas_regn_mm=35.0,
        bas_klimatfaktor=1.0,
        bas_varaktighet_min=10.0,
        efterrinning_s=240.0,
        aterkomsttid_ar=100.0,
    )
    mottagare = [
        Mottagare(
            mottagare_id="nya_allen",
            namn="Nya Allén",
            e_m=-209780.0,
            n_m=6413888.0,
            gransvarde_m=0.20,
            radie_m=2.0,
            kategori="kanslig",
        ),
        Mottagare(
            mottagare_id="vastlanken_kant",
            namn="Västlänken Station Haga (schaktkant)",
            e_m=-209796.5,
            n_m=6413851.5,
            gransvarde_m=0.30,
            radie_m=2.0,
            kategori="kanslig",
        ),
        Mottagare(
            mottagare_id="sprangkullsgatan",
            namn="Sprängkullsgatan",
            e_m=-209695.0,
            n_m=6413660.0,
            gransvarde_m=0.20,
            radie_m=2.0,
            kategori="ovrigt",
        ),
    ]
    return mall, mottagare


KONFIG = GoteborgExempelKonfig(
    exempel_rot=EXEMPEL_ROT,
    projekt_id="goteborg-haga-nya-allen",
    projekt_namn="Göteborg – Haga och Nya Allén",
    geografi_id="goteborg-haga-exempel",
    scenario_slug="haga-kvarter-och-skarm",
    scenario_namn="Haga kvarterstillägg och bullermur mot Nya Allén",
    scenario_beskrivning=(
        "Nytt flerbostadshus (15 m) i park-/gårdsstråket vid Hagakyrkan samt 3 m skärmande "
        "mur söder om Nya Allén."
    ),
    scenario_kropp={
        "namn": "Haga kvarterstillägg och bullermur mot Nya Allén",
        "beskrivning": "Nytt hus (15 m) samt 3 m mur mot Nya Allén.",
        "andringar": [
            {
                "typ": "byggnad_ny",
                "andring_id": "haga_ny_byggnad_1",
                "geometri": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [-209800.0, 6413745.0],
                            [-209780.0, 6413745.0],
                            [-209780.0, 6413765.0],
                            [-209800.0, 6413765.0],
                            [-209800.0, 6413745.0],
                        ]
                    ],
                },
                "egenskaper": {
                    "hojd_m": 15.0,
                    "entre_punkt": [-209779.0, 6413755.0],
                    "entre_rh2000": 9.10,
                },
            },
            {
                "typ": "brytlinje_ny",
                "andring_id": "haga_skarm_nya_allen",
                "geometri": {
                    "type": "LineString",
                    "coordinates": [
                        [-209850.0, 6413865.0],
                        [-209720.0, 6413865.0],
                    ],
                },
                "egenskaper": {
                    "typ": "mur",
                    "hojd_m": 3.0,
                },
            },
        ],
    },
    ekologi_natverk="barrskog-nacka",
    ekologi_kvalitetskalla_notis="NMD 10 m + stadsgrönska kring Nya Allén och Hagakyrkan",
    surrogat_byggare=bygg_haga_designrum,
    omrade_karaktar=(
        "Sluten kvartersstad, Rosenlundskanalen (markslag=8), Västlänkens schakt "
        "(-7,06 m RH 2000), parkstråk och tung stadstrafik på Nya Allén, "
        "Sprängkullsgatan och Vasagatan."
    ),
)


def main(argv: Sequence[str] | None = None) -> int:
    return kor_cli(KONFIG, argv)


if __name__ == "__main__":
    raise SystemExit(main())
