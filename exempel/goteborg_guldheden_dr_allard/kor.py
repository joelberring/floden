# SPDX-License-Identifier: GPL-3.0-or-later
"""Körbart öppet Göteborgsexempel: Guldheden / Doktor Allards Gata (samtliga Floden-domäner).

Körs utan stängda data:
    PYTHONPATH=src .venv/bin/python exempel/goteborg_guldheden_dr_allard/kor.py
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

EXEMPEL_ROT = Path(__file__).resolve().parent
REPO_ROT = EXEMPEL_ROT.parents[1]
for _p in (REPO_ROT, REPO_ROT / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from exempel.goteborg_gemensamt import GoteborgExempelKonfig, kor_cli  # noqa: E402
from tools.kor_surrogat_pilot import bygg_guldheden_designrum  # noqa: E402

KONFIG = GoteborgExempelKonfig(
    exempel_rot=EXEMPEL_ROT,
    projekt_id="goteborg-guldheden-dr-allard",
    projekt_namn="Göteborg – Guldheden och Doktor Allards Gata",
    geografi_id="goteborg-guldheden-exempel",
    scenario_slug="guldheden-bostad-och-skarm",
    scenario_namn="Guldheden förtätning och bullerskärmande mur mot Doktor Allards Gata",
    scenario_beskrivning=(
        "Nytt bostadshus (12 m) vid Doktor Fries Torg-stråket samt 2,5 m skärmande mur "
        "längs Doktor Allards Gata."
    ),
    scenario_kropp={
        "namn": "Guldheden förtätning och bullerskärmande mur mot Doktor Allards Gata",
        "beskrivning": "Nytt bostadshus (12 m) samt 2,5 m mur längs Doktor Allards Gata.",
        "andringar": [
            {
                "typ": "byggnad_ny",
                "andring_id": "guldheden_ny_byggnad_1",
                "geometri": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [-209264.0, 6412138.0],
                            [-209244.0, 6412138.0],
                            [-209244.0, 6412158.0],
                            [-209264.0, 6412158.0],
                            [-209264.0, 6412138.0],
                        ]
                    ],
                },
                "egenskaper": {
                    "hojd_m": 12.0,
                    "entre_punkt": [-209243.0, 6412148.0],
                    "entre_rh2000": 69.90,
                },
            },
            {
                "typ": "brytlinje_ny",
                "andring_id": "guldheden_skarm_dr_allard",
                "geometri": {
                    "type": "LineString",
                    "coordinates": [
                        [-209440.0, 6412130.0],
                        [-209440.0, 6412250.0],
                    ],
                },
                "egenskaper": {
                    "typ": "mur",
                    "hojd_m": 2.5,
                },
            },
        ],
    },
    ekologi_natverk="mindre-hackspett-nacka",
    ekologi_kvalitetskalla_notis=(
        "Göteborg 2023:11 (mindre-hackspett-goteborg-2023.toml) + barrskog-nacka/adellov-nacka"
    ),
    surrogat_byggare=bygg_guldheden_designrum,
    omrade_karaktar=(
        "Brant kuperad urbergsterräng (25,16 m relief i delrutan 400×400 m, +56,26 till "
        "+81,42 m RH 2000; ~37 m på den omgivande 500 m-rutan), gröna "
        "ekologiska stråk, uppmätt tung trafikandel (8–10 %) och hastigheter (37–48 km/h) "
        "längs Doktor Allards Gata samt Guldhedens fulla surrogat-designrum."
    ),
)


def main(argv: Sequence[str] | None = None) -> int:
    return kor_cli(KONFIG, argv)


if __name__ == "__main__":
    raise SystemExit(main())
