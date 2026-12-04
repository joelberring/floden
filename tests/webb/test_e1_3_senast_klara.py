"""Åtgärdsplan 1.3 (W3): pekaren till senaste lyckade nuläget behålls tills den nya körningen
är klar.

Projekt b8428a41 hade ett lyckat skyfall i nuläget; nästa körning fastnade eller föll, och efter
en omladdning visade webben "Nuläget är inte beräknat än". Klienten återladdar bara poster med
status `klar` ur `GET .../lage-idag/status` (`klaraVyerFran`), så statusvägen måste fortsätta ge
det gamla klara resultatet tills ett nytt är klart.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from tests.webb.test_kartverktyg import Kv, P
from webb import fragor as fragor_mod


def _vanta_pa(kv: Kv, kid: str, tid_s: float = 600.0) -> dict[str, Any]:
    slut = time.monotonic() + tid_s
    while True:
        st = kv.app.fragor.korning_status(kid)
        if st["status"] in ("klar", "fel") or time.monotonic() > slut:
            return st
        time.sleep(0.2)


def _starta(kv: Kv, kropp: dict[str, Any]) -> str:
    status, svar = kv.json("POST", f"{P}/lage-idag/kor", kropp)
    assert status == 202, svar
    (f,) = svar["fragor"]
    return str(f["korning"]["korning_id"])


def _klara_vyer(st: dict[str, Any]) -> list[dict[str, Any]]:
    """Samma urval som klientens `klaraVyerFran` (webb/src/flode/tillstand.ts)."""
    return [v for x in st["korningar"] if x["status"]["status"] == "klar" for v in x["vyer"]]


def test_misslyckad_ny_korning_tar_inte_bort_senaste_lyckade_nulaget(
    demo: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kv = Kv(demo, tmp_path)
    gammal = _starta(kv, {"analyser": ["vatten.skyfall"]})
    assert _vanta_pa(kv, gammal)["status"] == "klar"
    _, st = kv.json("GET", f"{P}/lage-idag/status")
    assert {v["korning_id"] for v in _klara_vyer(st)} == {gammal}

    # Nästa körning (andra inställningar) faller, som vid OOM eller tidsgräns.
    def faller(*_a: Any, **_kw: Any) -> None:
        raise MemoryError("simulerat: minnet tog slut")

    monkeypatch.setattr(fragor_mod, "kor_utredning", faller)
    ny = _starta(kv, {"analyser": ["vatten.skyfall"], "avtappning_mm_h": 7.0})
    assert ny != gammal
    assert _vanta_pa(kv, ny)["status"] == "fel"

    _, st = kv.json("GET", f"{P}/lage-idag/status")
    poster = {x["status"]["korning_id"]: x for x in st["korningar"]}
    assert poster[ny]["status"]["status"] == "fel"  # felet syns för den som väntar på det
    vyer = _klara_vyer(st)
    assert vyer, "det senaste lyckade nuläget försvann ur statusvägen"
    assert {v["korning_id"] for v in vyer} == {gammal}
    assert poster[gammal]["mall"] == "vatten"
    # Bestämd ordning (DATAKONTRAKT.md, U5a 2026-12-04): senaste först, sedan senast klara.
    assert [(x["mall"], x["status"]["korning_id"]) for x in st["korningar"]] == [
        ("vatten", ny),
        ("vatten", gammal),
    ]

    # När en ny körning blir klar ersätter den det gamla: bara en post per mall igen.
    monkeypatch.undo()
    tredje = _starta(kv, {"analyser": ["vatten.skyfall"], "avtappning_mm_h": 7.0})
    assert _vanta_pa(kv, tredje)["status"] == "klar"
    _, st = kv.json("GET", f"{P}/lage-idag/status")
    assert [x["status"]["korning_id"] for x in st["korningar"]] == [tredje]
    assert {v["korning_id"] for v in _klara_vyer(st)} == {tredje}
