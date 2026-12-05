"""Åtgärdsplan 3.1 (W2): kartverktygets standardjämförelser går att jämföra, och ett jämförelsefel
förklaras på vanlig svenska."""

from __future__ import annotations

import pytest

from karna.analyslosare import hamta_losare
from karna.jamfor import jamforbar_utdata
from webb.felforklaring import JAMFOR_TEXT, forklara_fel
from webb.kartverktyg import _STANDARDJAMFORELSE


@pytest.mark.parametrize("losarnamn", sorted(_STANDARDJAMFORELSE))
def test_standardjamforelsen_pekar_pa_jamforbar_utdata(losarnamn: str) -> None:
    losare = hamta_losare(losarnamn)
    utdata, _troskel = _STANDARDJAMFORELSE[losarnamn]
    assert utdata in losare.utdataroller
    assert jamforbar_utdata(losare.namn, tuple(losare.utdataroller), utdata) is None


def test_jamforfel_far_klarsprak() -> None:
    teknisk = "JamforFel: Jämförelse sol: scenarierna 'fore' och 'ritat' har olika rutor."
    assert forklara_fel(teknisk) == JAMFOR_TEXT
