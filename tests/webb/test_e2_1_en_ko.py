"""Åtgärdsplan 2.1 (W5, L8, T6, K8): alla tunga beräkningar delar samma tak och syns i kön.

- Två synkrona körningar med samma körnings-id (som två `POST /api/analys/ekologi` med samma kropp)
  krockar inte: den andra väntar på den första och får dess resultat, i stället för att radera
  den första körningens mapp medan barnprocessen läser sin spec-fil (T6).
- En synkron körning syns som pågående i kön (`ko_status`, `/api/halsa`) (T6b).
- Synkrona körningar, köade körningar och analyserna som räknas i anropet (`intervall`,
  `svf-intervall`, GYF, UTCI, buller) delar på `FLODEN_MAX_SAMTIDIGA_BERAKNINGAR` platser.
- Den som inte får en plats i tid får HTTP 503 med `Retry-After`.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from webb import fragor as fragor_mod
from webb.api import FlodenApiApp
from webb.fragor import FragaTjanst

REPO = Path(__file__).resolve().parents[2]
FRAGA = "vatten_a1_uppfyllnad"
TIDSFAKTOR = max(1.0, float(os.environ.get("FLODEN_TIDSFAKTOR", "1")))


def _tjanst(tmp: Path) -> FragaTjanst:
    return FragaTjanst(
        rot=REPO,
        fragemappar=[REPO / "exempel" / "fragor"],
        cachemapp=tmp / "cache",
        korningsmapp=tmp / "korningar",
        exekutor="process",
        jobb_max_tid_s=120.0,
    )


class Samtidighet:
    """Räknar hur många tunga beräkningar som pågår samtidigt."""

    def __init__(self) -> None:
        self._las = threading.Lock()
        self.nu = 0
        self.max = 0
        self.anrop = 0

    def __enter__(self) -> None:
        with self._las:
            self.nu += 1
            self.anrop += 1
            self.max = max(self.max, self.nu)

    def __exit__(self, *_: object) -> None:
        with self._las:
            self.nu -= 1


@pytest.fixture
def tjanst(tmp_path: Path) -> Iterator[FragaTjanst]:
    t = _tjanst(tmp_path)
    yield t
    t.stang()


def _i_trad(fn: Callable[[], Any]) -> tuple[threading.Thread, dict[str, Any]]:
    ut: dict[str, Any] = {}

    def kor() -> None:
        try:
            ut["svar"] = fn()
        except BaseException as exc:  # noqa: BLE001 - redovisas i testet
            ut["fel"] = exc

    t = threading.Thread(target=kor, daemon=True)
    t.start()
    return t, ut


# ------------------------------------------------------------------ T6: krocken


def test_tva_synkrona_med_samma_id_krockar_inte(
    tjanst: FragaTjanst, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Den andra körningen raderar inte den första körningens mapp medan den räknar."""
    ursprunglig = fragor_mod.kor_fraga_i_barnprocess
    andra_startad = threading.Event()
    rakna = Samtidighet()

    def kor(**kw: Any) -> Any:
        with rakna:
            markor = Path(kw["utmapp"]).parent / f"medan-barnet-raknar-{threading.get_ident()}"
            markor.write_text("ja", encoding="utf-8")
            andra_startad.wait(10)
            time.sleep(1.0)  # den andra hinner fram till mappen
            if not markor.is_file():
                raise FileNotFoundError(f"{markor} (.subproc_spec_ raderad av en annan körning)")
            return ursprunglig(**kw)

    monkeypatch.setattr(fragor_mod, "kor_fraga_i_barnprocess", kor)
    t1, u1 = _i_trad(lambda: tjanst.kor_synkront(FRAGA, "api-ekologi-samma"))
    time.sleep(0.3)
    t2, u2 = _i_trad(lambda: tjanst.kor_synkront(FRAGA, "api-ekologi-samma"))
    andra_startad.set()
    for t in (t1, t2):
        t.join(120 * TIDSFAKTOR)
    assert "fel" not in u1, u1.get("fel")
    assert "fel" not in u2, u2.get("fel")
    assert u1["svar"][0]["status"] == "klar"
    assert u2["svar"][0]["status"] == "klar"
    # Den andra fick den första körningens resultat i stället för att räkna om.
    assert rakna.anrop == 1
    assert u2["svar"][1] is True


# ------------------------------------------------------------------ T6b: syns i kön


def test_synkron_korning_syns_som_pagaende(
    tjanst: FragaTjanst, monkeypatch: pytest.MonkeyPatch
) -> None:
    ursprunglig = fragor_mod.kor_fraga_i_barnprocess
    sett: list[dict[str, int]] = []

    def kor(**kw: Any) -> Any:
        sett.append(tjanst.ko_status())
        return ursprunglig(**kw)

    monkeypatch.setattr(fragor_mod, "kor_fraga_i_barnprocess", kor)
    status, _ = tjanst.kor_synkront(FRAGA, "api-ekologi-syns")
    assert status["status"] == "klar"
    assert sett and sett[0]["pagaende"] == 1
    assert tjanst.ko_status()["pagaende"] == 0


# ------------------------------------------------------------------ ett gemensamt tak


def test_synkron_och_koad_korning_delar_taket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Med taket 1 räknar en köad och en synkron körning aldrig samtidigt; den synkrona syns
    som köad medan den väntar."""
    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "1")
    t = _tjanst(tmp_path)
    ursprunglig = fragor_mod.kor_fraga_i_barnprocess
    rakna = Samtidighet()
    forsta_inne = threading.Event()

    def kor(**kw: Any) -> Any:
        with rakna:
            forsta_inne.set()
            time.sleep(1.0)
            return ursprunglig(**kw)

    monkeypatch.setattr(fragor_mod, "kor_fraga_i_barnprocess", kor)
    try:
        s = t.starta_korning(FRAGA)
        assert forsta_inne.wait(30 * TIDSFAKTOR)
        trad, ut = _i_trad(lambda: t.kor_synkront(FRAGA, "api-ekologi-tak"))
        time.sleep(0.3)
        mitt_i = t.ko_status()
        trad.join(120 * TIDSFAKTOR)
        assert "fel" not in ut, ut.get("fel")
        slut = time.monotonic() + 60 * TIDSFAKTOR
        while t.korning_status(s["korning_id"])["status"] in ("ko", "kor"):
            assert time.monotonic() < slut
            time.sleep(0.05)
        assert t.korning_status(s["korning_id"])["status"] == "klar"
        assert rakna.anrop == 2
        assert rakna.max == 1
        assert mitt_i["pagaende"] == 1 and mitt_i["koade"] == 1
    finally:
        t.stang()


def test_ingen_plats_i_tid_ger_503_med_retry_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "1")
    t = _tjanst(tmp_path)
    t.tung_plats_vanta_s = 0.2
    try:
        with t.tung_plats("test"), pytest.raises(fragor_mod.KoFullFel) as fel:
            _i_annan_trad_med_plats(t)
        assert fel.value.status_kod == 503
        assert fel.value.retry_after_s > 0
        assert t.ko_status() == {"koade": 0, "pagaende": 0, "max_ko": t.max_ko}
    finally:
        t.stang()


def _i_annan_trad_med_plats(t: FragaTjanst) -> None:
    trad, ut = _i_trad(lambda: t.kor_synkront(FRAGA, "api-ekologi-full"))
    trad.join(30 * TIDSFAKTOR)
    if "fel" in ut:
        raise ut["fel"]


# ------------------------------------------------------------------ analyser i anropet


def _app(tmp_path: Path) -> FlodenApiApp:
    return FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=tmp_path / "saknas.toml",
        fragemappar=[tmp_path / "fragor"],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        kartverktygsmapp=tmp_path / "kartverktyg",
    )


def _post(app: FlodenApiApp, sokvag: str, payload: dict[str, Any]) -> int:
    status, _, _ = app.hantera_forfragan(
        "POST", sokvag, json.dumps(payload, ensure_ascii=False).encode("utf-8")
    )
    return int(status)


def _fordrojd(rakna: Samtidighet, app_ref: list[FlodenApiApp], sett: list[dict[str, int]],
              fn: Callable[..., Any]) -> Callable[..., Any]:  # fmt: skip
    def ny(*a: Any, **kw: Any) -> Any:
        with rakna:
            sett.append(app_ref[0].fragor.ko_status())
            time.sleep(0.5)
            return fn(*a, **kw)

    return ny


@pytest.mark.parametrize(
    ("sokvag", "modul", "namn", "omrade"),
    [
        ("/api/analys/intervall", "webb.api", "kor_monoton_intervallanalys", "A1_enkel_sanka"),
        ("/api/analys/svf-intervall", "webb.api_analys", "kor_monoton_svf_intervall",
         "A8_port_byggnad"),
    ],
)  # fmt: skip
def test_analys_i_anropet_delar_taket_och_syns(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sokvag: str,
    modul: str,
    namn: str,
    omrade: str,
) -> None:
    import importlib

    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "1")
    app = _app(tmp_path)
    rakna = Samtidighet()
    sett: list[dict[str, int]] = []
    mod = importlib.import_module(modul)
    monkeypatch.setattr(mod, namn, _fordrojd(rakna, [app], sett, getattr(mod, namn)))
    try:
        tradar = [_i_trad(lambda: _post(app, sokvag, {"omrade_id": omrade})) for _ in range(2)]
        for trad, _ in tradar:
            trad.join(120 * TIDSFAKTOR)
        assert [ut.get("svar") for _, ut in tradar] == [200, 200], [ut for _, ut in tradar]
        assert rakna.anrop == 2
        assert rakna.max == 1
        assert sett and all(s["pagaende"] == 1 for s in sett)
    finally:
        app.fragor.stang()


@pytest.mark.parametrize(
    ("sokvag", "modul", "namn"),
    [
        ("/api/analys/gyf", "webb.gyf_utci", "kor_gyf_analys"),
        ("/api/analys/varmestress", "webb.gyf_utci", "kor_varmestress_analys"),
        ("/api/analys/buller", "webb.cad_buller_api", "kor_buller_analys"),
    ],
)
def test_gyf_utci_buller_tar_en_plats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sokvag: str, modul: str, namn: str
) -> None:
    import importlib

    app = _app(tmp_path)
    sett: list[dict[str, int]] = []

    def falsk(*_a: Any, **_kw: Any) -> dict[str, Any]:
        sett.append(app.fragor.ko_status())
        return {}

    monkeypatch.setattr(importlib.import_module(modul), namn, falsk)
    try:
        assert _post(app, sokvag, {"omrade_id": "A1_enkel_sanka"}) == 200
        assert sett == [{"koade": 0, "pagaende": 1, "max_ko": app.fragor.max_ko}]
    finally:
        app.fragor.stang()


# ------------------------------------------------------------------ lösarna vid första anropet


def test_samtidiga_forsta_anrop_ser_alla_losare(monkeypatch: pytest.MonkeyPatch) -> None:
    """Två samtidiga första anrop (som två ekologianrop direkt efter start) ska båda hitta
    lösarna; tidigare såg det andra ett tomt register medan det första registrerade."""
    from karna import analyslosare as al

    monkeypatch.setattr(al, "_REGISTER", {})
    monkeypatch.setattr(al, "_UPPTACKT", False)
    ursprunglig = al.registrera_losare

    def langsam(losare: Any, **kw: Any) -> None:
        time.sleep(0.01)
        ursprunglig(losare, **kw)

    monkeypatch.setattr(al, "registrera_losare", langsam)
    tradar = [_i_trad(lambda: al.hamta_losare("vatten.statisk_fyllning")) for _ in range(2)]
    for t, _ in tradar:
        t.join(60)
    assert [("fel" in ut) for _, ut in tradar] == [False, False], [ut for _, ut in tradar]
