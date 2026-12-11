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
    aktiva: list[Path] = []
    andras_status: list[Any] = []

    def kor(**kw: Any) -> Any:
        # Startar ett barn medan ett annat lever ska det andra vila mellan jobb (status `paus`).
        andras_status.extend(
            (fragor_mod.las_framsteg(f) or {}).get("status") for f in list(aktiva)
        )
        aktiva.append(Path(kw["status_fil"]))
        try:
            with rakna:
                forsta_inne.set()
                time.sleep(1.0)
                return ursprunglig(**kw)
        finally:
            aktiva.remove(Path(kw["status_fil"]))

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
        assert rakna.anrop == 2  # ett barn per körning
        # Den köade körningens barn vilade mellan två jobb (platsen utlånad) när det synkrona
        # anropets barn startade; de räknade aldrig samtidigt.
        assert andras_status in ([], ["paus"]), andras_status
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
        fragor_mod.fore_tung_berakning()  # som den riktiga analysen före inläsningen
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


# ------------------------------------------------------------------ väntan tar inte hälsans trådar


def _hall_platserna(t: FragaTjanst) -> tuple[threading.Event, threading.Thread]:
    """Håller platserna i en annan tråd tills händelsen sätts."""
    slapp = threading.Event()
    tagna = threading.Event()

    def hall() -> None:
        assert t.platser.ta(5.0)
        tagna.set()
        slapp.wait(120)
        t.platser.slapp()

    trad = threading.Thread(target=hall, daemon=True)
    trad.start()
    assert tagna.wait(10)
    return slapp, trad


def _ledig_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _get(port: int, sokvag: str, tid_s: float) -> int:
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{sokvag}", timeout=tid_s) as svar:
            return int(svar.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


def test_vantande_get_analyser_tar_inte_tradarna_fran_halsan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Granskningen av #268: med en plats upptagen och fler väntande `GET /api/analys/gyf` än
    asyncio-poolen har trådar svarade `/api/halsa` inte på 20 s. Väntande anrop ska aldrig ta
    slut på trådarna: de som inte ryms bland de väntande får 503 direkt (riktig ASGI-server)."""
    uvicorn = pytest.importorskip("uvicorn")
    from webb import gyf_utci
    from webb.asgi import FlodenAsgiApp

    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "1")
    app = _app(tmp_path)
    app.fragor.tung_plats_vanta_s = 60.0
    inne = threading.Event()
    slapp = threading.Event()

    def blockerar(*_a: Any, **_kw: Any) -> dict[str, Any]:
        fragor_mod.fore_tung_berakning()
        inne.set()
        slapp.wait(120)
        return {}

    monkeypatch.setattr(gyf_utci, "kor_gyf_analys", blockerar)
    port = _ledig_port()
    server = uvicorn.Server(
        uvicorn.Config(FlodenAsgiApp(app), host="127.0.0.1", port=port, log_level="warning",
                       lifespan="off")
    )  # fmt: skip
    servertrad = threading.Thread(target=server.run, daemon=True)
    servertrad.start()
    sokvag = "/api/analys/gyf?omrade_id=A1_enkel_sanka"
    tradar: list[tuple[threading.Thread, dict[str, Any]]] = []
    try:
        slut = time.monotonic() + 30
        while not server.started:
            assert time.monotonic() < slut
            time.sleep(0.05)
        tradar.append(_i_trad(lambda: _get(port, sokvag, 120)))
        assert inne.wait(30 * TIDSFAKTOR)
        pool = min(32, (os.cpu_count() or 1) + 4)
        tradar += [_i_trad(lambda: _get(port, sokvag, 120)) for _ in range(pool + 2)]
        time.sleep(2.0)  # alla anrop har nått servern
        t0 = time.monotonic()
        assert _get(port, "/api/halsa", 10) == 200
        assert time.monotonic() - t0 < 1.0
    finally:
        slapp.set()
        for trad, _ in tradar:
            trad.join(60)
        server.should_exit = True
        servertrad.join(30)
        app.fragor.stang()
    svar = [ut.get("svar") for _, ut in tradar]
    assert svar.count(503) == len(svar) - 1 - app.fragor.max_vantande_anrop, svar
    assert svar.count(200) == 1 + app.fragor.max_vantande_anrop, svar


@pytest.mark.parametrize(
    ("metod", "sokvag", "kropp"),
    [
        ("GET", "/api/analys/gyf?profil=okand", b""),
        ("GET", "/api/analys/varmestress?omrade_id=A1_enkel_sanka&forval=okant", b""),
        ("POST", "/api/analys/intervall", b'{"omrade_id": ""}'),
        ("POST", "/api/analys/svf-intervall", b'{"omrade_id": "x", "antal_riktningar": 2}'),
    ],
)
def test_ogiltigt_anrop_far_sitt_fel_utan_att_vanta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, metod: str, sokvag: str, kropp: bytes
) -> None:
    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "1")
    app = _app(tmp_path)
    app.fragor.tung_plats_vanta_s = 3.0
    slapp, trad = _hall_platserna(app.fragor)
    try:
        t0 = time.monotonic()
        status, _, _ = app.hantera_forfragan(metod, sokvag, kropp)
        tid = time.monotonic() - t0
    finally:
        slapp.set()
        trad.join(10)
        app.fragor.stang()
    assert int(status) == 400
    assert tid < 1.0


# ------------------------------------------------------------ platsen per jobb, lätta analyser


@pytest.mark.parametrize(
    ("exekutor", "namn", "varv"),
    [("process", "kor_fraga_i_barnprocess", 1), ("trad", "kor_utredning", 2)],
)
def test_platsen_slapps_mellan_jobben(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exekutor: str, namn: str, varv: int
) -> None:
    """Ägarens beslut 2026-12-05: en köad körning släpper platsen efter varje jobb, så att ett
    väntande synkront anrop kommer in mellan jobben i stället för efter hela körningen."""
    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "1")
    monkeypatch.setenv("FLODEN_EXEKUTOR", exekutor)
    t = FragaTjanst(
        rot=REPO,
        fragemappar=[REPO / "exempel" / "fragor"],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        jobb_max_tid_s=120.0,
    )
    ursprunglig = getattr(fragor_mod, namn)
    barn: list[float] = []
    forsta = threading.Event()
    fortsatt = threading.Event()

    def kor(*a: Any, **kw: Any) -> Any:
        barn.append(time.monotonic())
        if len(barn) == 1:
            forsta.set()
            fortsatt.wait(30)
        return ursprunglig(*a, **kw)

    monkeypatch.setattr(fragor_mod, namn, kor)
    sett: dict[str, Any] = {}
    try:
        s = t.starta_korning(FRAGA)
        assert forsta.wait(30 * TIDSFAKTOR)

        def synk() -> None:
            with t.tung_plats("testet"):
                sett["status"] = t.korning_status(s["korning_id"])["status"]
                sett["barn"] = len(barn)

        trad, ut = _i_trad(synk)
        time.sleep(0.3)  # det synkra anropet står i kö
        fortsatt.set()
        trad.join(120 * TIDSFAKTOR)
        assert "fel" not in ut, ut.get("fel")
        slut = time.monotonic() + 120 * TIDSFAKTOR
        while t.korning_status(s["korning_id"])["status"] in ("ko", "kor"):
            assert time.monotonic() < slut
            time.sleep(0.05)
        assert t.korning_status(s["korning_id"])["status"] == "klar"
        # Det synkra anropet fick platsen efter första jobbet, medan körningen pågick.
        assert sett == {"status": "kor", "barn": 1}
        # Processläget: ett barn för hela körningen, som väntade mellan jobben. Trådläget: ett
        # nytt varv i `kor_utredning` efter pausen.
        assert len(barn) == varv
    finally:
        t.stang()


@pytest.mark.parametrize(
    ("sokvag", "namn"),
    [("/api/analys/gyf", "kor_gyf_analys"), ("/api/analys/varmestress", "kor_varmestress_analys")],
)
def test_gyf_och_utci_vantar_pa_upptagen_plats_och_syns_i_kon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sokvag: str, namn: str
) -> None:
    """Joels beslut 2026-12-05 ("GYF kan få vänta"): en kö. GYF och UTCI delar plats med
    körningarna, väntar på en upptagen plats, syns som köade i hälsan och räknar när den släpps."""
    from webb import gyf_utci

    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "1")
    app = _app(tmp_path)
    app.fragor.tung_plats_vanta_s = 30.0
    sett: list[dict[str, int]] = []

    def falsk(*_a: Any, **_kw: Any) -> dict[str, Any]:
        fragor_mod.fore_tung_berakning()
        sett.append(app.fragor.ko_status())
        return {}

    monkeypatch.setattr(gyf_utci, namn, falsk)
    slapp = threading.Event()

    def hall_tung() -> None:
        with app.fragor.tung_plats("en lång körning"):
            slapp.wait(60)

    hallare, _ = _i_trad(hall_tung)
    try:
        time.sleep(0.2)
        trad, ut = _i_trad(lambda: _post(app, sokvag, {"omrade_id": "A1_enkel_sanka"}))
        time.sleep(0.5)
        assert sett == []  # väntar
        ko = app.halsa()["ko"]
        assert ko["koade"] == 1 and ko["pagaende"] == 1
        slapp.set()
        trad.join(30 * TIDSFAKTOR)
        assert ut.get("svar") == 200, ut
        assert sett == [{"koade": 0, "pagaende": 1, "max_ko": app.fragor.max_ko}]
    finally:
        slapp.set()
        hallare.join(10)
        app.fragor.stang()


def test_vantan_tacker_ett_jobb_och_ryms_i_webbklientens_grans(tmp_path: Path) -> None:
    """Normalfallet: ett jobb på upp till jobbets tidsgräns pågår. Ett anrop väntar på det i ett
    enda försök, och väntan lämnar minst 90 s åt analysen inom webbklientens 7 min
    (`ANALYS_TIDSGRANS_MS` i `webb/src/flode/analysvantan.ts`)."""
    t = FragaTjanst(
        rot=REPO,
        fragemappar=[REPO / "exempel" / "fragor"],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        jobb_max_tid_s=300.0,
    )
    try:
        vanta = t._tung_plats_vanta_s()
        assert vanta >= 300.0
        assert vanta + 90.0 <= 420.0
    finally:
        t.stang()


# ------------------------------------------------------------------ bakgrundsjobb väntar på sin tur


def test_bakgrundsjobb_vantar_langre_an_ett_anrop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rapportjobbets luftsteg (`kor_synkront(..., bakgrund=True)`) ger inte upp efter ett anrops
    väntan: det väntar på sin tur upp till några gånger jobbets tidsgräns."""
    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "1")
    t = _tjanst(tmp_path)
    t.tung_plats_vanta_s = 0.3
    slapp = threading.Event()

    def hall() -> None:
        with t.tung_plats("en lång körning"):
            slapp.wait(60)

    hallare, _ = _i_trad(hall)
    try:
        time.sleep(0.2)
        trad, ut = _i_trad(lambda: t.kor_synkront(FRAGA, "rapport-luft", bakgrund=True))
        time.sleep(1.5)  # längre än ett anrops väntan
        assert "fel" not in ut, ut.get("fel")
        assert t.ko_status()["koade"] == 1
        slapp.set()
        trad.join(120 * TIDSFAKTOR)
        assert "fel" not in ut, ut.get("fel")
        assert ut["svar"][0]["status"] == "klar"
    finally:
        slapp.set()
        hallare.join(10)
        t.stang()


def test_rapportjobbets_luftsteg_vantar_som_bakgrundsjobb(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import types

    from webb.rapportjobb import RapportJobbTjanst

    anrop: list[dict[str, Any]] = []

    class Stopp(Exception):
        pass

    def kor_synkront(ref: str, kid: str, **kw: Any) -> Any:
        anrop.append({"ref": ref, "kid": kid, **kw})
        raise Stopp

    app = types.SimpleNamespace(
        rapportmapp=tmp_path / "rapporter",
        fragor=types.SimpleNamespace(kor_synkront=kor_synkront),
    )
    monkeypatch.setattr(RapportJobbTjanst, "rt", property(lambda _self: None))
    tjanst = RapportJobbTjanst(app)  # type: ignore[arg-type]
    post = {"jobb_id": "j-0123456789ab", "projekt": "demo", "korning_id": "k1",
            "luft_fraga_ref": "luft-fraga"}  # fmt: skip
    tjanst._skriv(post)
    with pytest.raises(Stopp):
        tjanst._kor_inre(post)
    assert anrop == [{"ref": "luft-fraga", "kid": "k1", "projekt_id": "demo", "bakgrund": True}]


# ---------------------------------------------------------- testluckor (granskningen av #268)


@pytest.mark.parametrize(
    ("sokvag", "namn"),
    [
        ("/api/analys/gyf?omrade_id=A1_enkel_sanka", "kor_gyf_analys"),
        ("/api/analys/varmestress?omrade_id=A1_enkel_sanka", "kor_varmestress_analys"),
    ],
)
def test_get_gyf_och_varmestress_tar_platsen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sokvag: str, namn: str
) -> None:
    from webb import gyf_utci

    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "1")
    app = _app(tmp_path)
    app.fragor.tung_plats_vanta_s = 0.2

    def falsk(*_a: Any, **_kw: Any) -> dict[str, Any]:
        fragor_mod.fore_tung_berakning()
        return {}

    monkeypatch.setattr(gyf_utci, namn, falsk)
    slapp, trad = _hall_platserna(app.fragor)
    try:
        status, huvud, _ = app.hantera_forfragan("GET", sokvag, b"")
        assert int(status) == 503
        assert int(huvud["Retry-After"]) > 0
    finally:
        slapp.set()
        trad.join(10)
    try:
        status, _, _ = app.hantera_forfragan("GET", sokvag, b"")
        assert int(status) == 200
    finally:
        app.fragor.stang()


def test_koad_korning_vantar_pa_upptagen_plats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "1")
    t = _tjanst(tmp_path)
    ursprunglig = fragor_mod.kor_fraga_i_barnprocess
    startade: list[float] = []

    def kor(**kw: Any) -> Any:
        startade.append(time.monotonic())
        return ursprunglig(**kw)

    monkeypatch.setattr(fragor_mod, "kor_fraga_i_barnprocess", kor)
    slapp = threading.Event()

    def hall() -> None:
        with t.tung_plats("en annan beräkning"):
            slapp.wait(60)

    hallare, _ = _i_trad(hall)
    try:
        time.sleep(0.2)
        s = t.starta_korning(FRAGA)
        time.sleep(1.5)
        assert startade == []
        assert t.korning_status(s["korning_id"])["status"] == "ko"
        slapp.set()
        slut = time.monotonic() + 120 * TIDSFAKTOR
        while t.korning_status(s["korning_id"])["status"] in ("ko", "kor"):
            assert time.monotonic() < slut
            time.sleep(0.05)
        assert t.korning_status(s["korning_id"])["status"] == "klar"
        assert startade
    finally:
        slapp.set()
        hallare.join(10)
        t.stang()


def test_andra_anropet_raknar_sjalv_nar_det_forsta_faller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Två anrop med samma körnings-id: faller det första får det andra inte det första felet,
    utan räknar själv när det fått låset."""
    t = _tjanst(tmp_path)
    ursprunglig = fragor_mod.kor_fraga_i_barnprocess
    forsta_inne = threading.Event()
    andra_vantar = threading.Event()
    anrop: list[int] = []

    def kor(**kw: Any) -> Any:
        anrop.append(threading.get_ident())
        if len(anrop) == 1:
            forsta_inne.set()
            andra_vantar.wait(30)
            time.sleep(0.3)
            raise fragor_mod.SubprocFel("påhittat fel i första anropet")
        return ursprunglig(**kw)

    monkeypatch.setattr(fragor_mod, "kor_fraga_i_barnprocess", kor)
    try:
        t1, u1 = _i_trad(lambda: t.kor_synkront(FRAGA, "api-ekologi-faller"))
        assert forsta_inne.wait(30 * TIDSFAKTOR)
        t2, u2 = _i_trad(lambda: t.kor_synkront(FRAGA, "api-ekologi-faller"))
        time.sleep(0.3)
        andra_vantar.set()
        for trad in (t1, t2):
            trad.join(120 * TIDSFAKTOR)
        assert "påhittat fel" in str(u1.get("fel"))
        assert "fel" not in u2, u2.get("fel")
        assert u2["svar"][0]["status"] == "klar"
        assert u2["svar"][1] is False
        assert len(set(anrop)) == 2
    finally:
        t.stang()


def test_laset_per_korningsid_tas_bort_efterat(tmp_path: Path) -> None:
    """`_korningslas` växte med en nyckel `synkron:<id>` per synkront anrop. Nyckeln tas bort när
    ingen håller eller väntar på den."""
    t = _tjanst(tmp_path)
    t.max_vantande_anrop = 0  # det andra anropet nedan får 503 direkt, också det städas
    try:
        for i in range(3):
            t.kor_synkront(FRAGA, f"api-ekologi-las-{i}")
        assert [k for k in t._korningslas if k.startswith("synkron:")] == []
        hallen = threading.Event()
        slapp = threading.Event()

        def hall() -> None:
            las = t._korningslas.get("synkron:api-ekologi-las-0") or t._las_for_nyckel(
                "synkron:api-ekologi-las-0"
            )
            with las:
                hallen.set()
                slapp.wait(30)

        trad, _ = _i_trad(hall)
        assert hallen.wait(10)
        with pytest.raises(fragor_mod.KoFullFel):
            t.kor_synkront(FRAGA, "api-ekologi-las-0")
        slapp.set()
        trad.join(10)
        t._korningslas.pop("synkron:api-ekologi-las-0", None)  # testets eget lås
        assert [k for k in t._korningslas if k.startswith("synkron:")] == []
    finally:
        t.stang()


def test_annan_process_dommer_inte_en_korning_som_vantar_mellan_jobben(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Omgranskningen av #268: en annan instans dömde en frisk körning `fel` efter jobbgränsen +
    marginalen räknat från körningens start. Nu räknas den från senaste framsteget, och ägaren
    förnyar framsteget (pulsen, `PAUS_PULS_S` = 5 s) medan körningen väntar på plats mellan
    jobben. Pausen här (12 s) är längre än b:s fastnad-gräns (7 s): utan pulsen döms den `fel`."""
    from webb import subproc_kor

    assert subproc_kor.PAUS_PULS_S < 7.0
    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "1")
    a = _tjanst(tmp_path)
    b = FragaTjanst(
        rot=REPO,
        fragemappar=[REPO / "exempel" / "fragor"],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        exekutor="process",
        jobb_max_tid_s=7.0,
    )
    b.KOR_MARGINAL_S = 0.0  # type: ignore[misc]
    ursprunglig = fragor_mod.kor_fraga_i_barnprocess
    barnet_startat = threading.Event()

    def kor(**kw: Any) -> Any:
        barnet_startat.set()
        return ursprunglig(**kw)

    monkeypatch.setattr(fragor_mod, "kor_fraga_i_barnprocess", kor)
    lanat = threading.Event()

    def lana() -> None:
        with a.tung_plats("en analys mellan jobben"):
            lanat.set()
            time.sleep(12.0)

    try:
        s = a.starta_korning(FRAGA)
        assert barnet_startat.wait(30 * TIDSFAKTOR)
        trad, _ = _i_trad(lana)
        assert lanat.wait(60 * TIDSFAKTOR)  # körningen vilar mellan jobben
        slut_paus = time.monotonic() + 11.0
        while time.monotonic() < slut_paus:  # längre än b:s gräns sedan pausens början
            assert b.korning_status(s["korning_id"])["status"] == "kor"
            time.sleep(0.5)
        trad.join(30)
        slut = time.monotonic() + 120 * TIDSFAKTOR
        while a.korning_status(s["korning_id"])["status"] in ("ko", "kor"):
            assert time.monotonic() < slut
            time.sleep(0.05)
        assert a.korning_status(s["korning_id"])["status"] == "klar"
    finally:
        b.stang()
        a.stang()


def test_pausad_korning_visar_platsen_i_kon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Medan körningen vilar mellan jobben syns dess plats i kön (`ko_plats`), så att webbens väntan
    (status, framsteg, köplats) ser en ändring och inte räknar pausen som stillastående."""
    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "1")
    t = _tjanst(tmp_path)
    ursprunglig = fragor_mod.kor_fraga_i_barnprocess
    barnet_startat = threading.Event()

    def kor(**kw: Any) -> Any:
        barnet_startat.set()
        return ursprunglig(**kw)

    monkeypatch.setattr(fragor_mod, "kor_fraga_i_barnprocess", kor)
    lanat = threading.Event()
    slapp = threading.Event()

    def lana() -> None:
        with t.tung_plats("en analys mellan jobben"):
            lanat.set()
            slapp.wait(30)

    try:
        s = t.starta_korning(FRAGA)
        assert barnet_startat.wait(30 * TIDSFAKTOR)
        trad, _ = _i_trad(lana)
        assert lanat.wait(60 * TIDSFAKTOR)
        st = t.korning_status(s["korning_id"])
        assert st["status"] == "kor" and st["ko_plats"] == 1
        slapp.set()
        trad.join(30)
        slut = time.monotonic() + 120 * TIDSFAKTOR
        while t.korning_status(s["korning_id"])["status"] in ("ko", "kor"):
            assert time.monotonic() < slut
            time.sleep(0.05)
        assert "ko_plats" not in t.korning_status(s["korning_id"])
    finally:
        slapp.set()
        t.stang()



def test_barnet_far_klartecken_aven_nar_ingen_langre_vill_lana_platsen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tredje granskningen av #268: gav väntaren upp (eller slutade vilominnet rymmas) efter att
    barnet läst flaggan och gått in i paus, fick barnet aldrig klartecken och hängde till
    tidsgränsen. Nu får varje paus klartecken; lånar ingen platsen fortsätter barnet direkt."""
    t = FragaTjanst(
        rot=REPO,
        fragemappar=[REPO / "exempel" / "fragor"],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        exekutor="process",
        jobb_max_tid_s=30.0 * TIDSFAKTOR,
    )

    def onskas(self: Any, _rss: float | None) -> bool:
        # Vill pausa tills barnet har gått in i paus, sedan inte längre (väntaren gav upp).
        post = fragor_mod.las_framsteg(self._k.mapp / "framsteg.json")
        return not (post is not None and post.get("status") == "paus")

    monkeypatch.setattr(fragor_mod._PlatsPaus, "onskas", onskas)
    try:
        t0 = time.monotonic()
        status, _ = t.kor_synkront(FRAGA, "api-ekologi-hanger")
        assert status["status"] == "klar"
        assert time.monotonic() - t0 < 15.0 * TIDSFAKTOR
    finally:
        t.stang()
