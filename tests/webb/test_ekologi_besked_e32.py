"""Åtgärdsplan 3.2 (W6): `/api/analys/ekologi` ger lösarens besked utan körnings-id och feltyp, och
råd när ekologin når serverns tidsgräns."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from webb.api_analys import EKOLOGI_TIDSGRANS_RAD, kor_ekologi_analys
from webb.fel import FlodenWebbFel


def _app(fel: FlodenWebbFel) -> Any:
    def kor_ekologi(*a: Any, **k: Any) -> Any:
        raise fel

    kv = SimpleNamespace(kalla=lambda _id: SimpleNamespace(mallar={"ekologi": object()}),
                         kor_ekologi=kor_ekologi)  # fmt: skip
    return SimpleNamespace(projekt=SimpleNamespace(ar_projekt=lambda _id: True), kartverktyg=kv)


def test_losarens_besked_utan_korningsid_och_feltyp() -> None:
    besked = "144 habitatfläckar för nätverket barrskog-nacka i området (11664 celler à 10 m)."
    fel = FlodenWebbFel(
        f"Körningen api-ekologi-abc-123 misslyckades: LosarFel: ekologi.konnektivitet: {besked}",
        status_kod=500,
    )
    with pytest.raises(FlodenWebbFel) as ut:
        kor_ekologi_analys(_app(fel), b'{"omrade_id": "p"}')
    assert ut.value.status_kod == 400
    assert str(ut.value) == besked


def test_tidsgransen_far_ett_rad() -> None:
    text = (
        "Körningen api-ekologi-abc misslyckades: SubprocTimeoutFel: Beräkningen överskred "
        "serverns tidsgräns (300 s) och avbröts."
    )
    with pytest.raises(FlodenWebbFel) as ut:
        kor_ekologi_analys(_app(FlodenWebbFel(text, status_kod=500)), b'{"omrade_id": "p"}')
    assert str(ut.value).startswith(text) and str(ut.value).endswith(EKOLOGI_TIDSGRANS_RAD)
    assert "annat habitatnätverk" in str(ut.value) and ut.value.status_kod == 500
