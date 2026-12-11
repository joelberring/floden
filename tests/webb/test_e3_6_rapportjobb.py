# ruff: noqa: E501
"""Åtgärdsplan 3.6 (fynd R6 och punkt 3 i serveravläsningen 2026-12-04): ett rapportjobb som inte blir klart
slutar alltid som `fel` med besked, en halvfärdig rapport märks som ofullständig och går inte att exportera, och
samma rapport kan inte beställas om och om igen (med AI-text kostar varje försök på användarens nyckel).

Mot demovärlden (påhittad). Språkmodellen är testernas låtsasleverantör; inget test går ut på nätet."""

from __future__ import annotations

import fcntl
import json
import os
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet

from konto.nycklar import NyckelForrad
from rapport.skissrapport import RapportFel
from tests.demovarld.test_demo import Demo
from tests.konto.conftest import Miljo
from tests.rapport.test_resonemang import GRANSKARE, SKRIBENT
from tests.webb.test_rapport_ai import KROPP as AI_KROPP
from tests.webb.test_rapport_ai import Leverantor, _spara_nyckel
from tests.webb.test_skapa_rapport import DEMO, REPO, Varld
from webb.api import FlodenApiApp

SKYFALL = {"amne": "skyfall", "bestallning": {"syfte": "Sållning av skyfall för ett nytt hus"}}


@pytest.fixture
def v(demo: Demo, miljo: Miljo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Varld:
    monkeypatch.setenv("FLODEN_AI_SKRIBENT", SKRIBENT)
    monkeypatch.setenv("FLODEN_AI_GRANSKARE", GRANSKARE)
    monkeypatch.delenv("FLODEN_AI_RESONEMANG", raising=False)
    for namn in ("FLODEN_RAPPORT_MAX_PER_TIMME", "FLODEN_RAPPORT_AI_MAX_PER_DYGN", "FLODEN_AI_MAX_TOKEN_PER_DAG"):
        monkeypatch.delenv(namn, raising=False)
    miljo.adapter.nycklar = NyckelForrad(miljo.register, Fernet.generate_key().decode(), miljo.klocka)
    return Varld(demo, miljo, tmp_path)


def _ny_app(v: Varld) -> FlodenApiApp:
    """Samma server efter en omstart: samma mappar, ingenting i minnet."""
    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[v.demo.fragor],
        cachemapp=v.demo.rot / "cache",
        korningsmapp=v.demo.rot / "korningar",
        kartverktygsmapp=v.rot / "kartverktyg",
        datamappar=[v.rot / "data"],
        rapportmapp=v.rot / "rapporter",
        konto=v.miljo.adapter,
    )
    app.fragor.demomapp = v.demo.varld
    return app


def _jobbpost(jobb_id: str, **andringar: Any) -> dict[str, Any]:
    post: dict[str, Any] = {
        "jobb_id": jobb_id,
        "projekt": DEMO,
        "amne": "skyfall",
        "amnen": ["skyfall"],
        "korning_id": "demo-vatten",
        "korningar": ["demo-vatten"],
        "underlag": None,
        "bestallning_id": "b-000000000000",
        "status": "kor",
        "steg": "skapar",
        "rapport_id": None,
        "kontroll": None,
        "fel": None,
        "skapad": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()),
        "start": None,
        "slut": None,
    }
    post.update(andringar)
    return post


def _las_jobb(v: Varld, jobb_id: str) -> dict[str, Any]:
    return json.loads((v.rot / "rapporter" / "jobb" / f"{jobb_id}.json").read_text(encoding="utf-8"))


def _vanta_tills(villkor: Any, max_s: float = 60.0) -> None:
    t0 = time.monotonic()
    while time.monotonic() - t0 < max_s:
        if villkor():
            return
        time.sleep(0.1)
    raise AssertionError("villkoret uppfylldes aldrig")


# ---------------------------------------------------------------- (b) jobb utan slutstatus


def test_uppstart_markerar_jobb_utan_agare_som_fel_men_inte_jobb_som_ags(v: Varld) -> None:
    """Servern dog mitt i: vid uppstart blir jobbet `fel` direkt, utan att någon behöver fråga efter det.
    Ett jobb som en levande process äger (ägarlåset hålls) lämnas orört."""
    jobbmapp = v.rot / "rapporter" / "jobb"
    jobbmapp.mkdir(parents=True)
    (jobbmapp / "j-aaaaaaaaaaaa.json").write_text(json.dumps(_jobbpost("j-aaaaaaaaaaaa")), encoding="utf-8")
    (jobbmapp / "j-bbbbbbbbbbbb.json").write_text(
        json.dumps(_jobbpost("j-bbbbbbbbbbbb", status="ko", steg=None)), encoding="utf-8"
    )
    (jobbmapp / "j-cccccccccccc.json").write_text(json.dumps(_jobbpost("j-cccccccccccc")), encoding="utf-8")
    fd = os.open(jobbmapp / "j-cccccccccccc.las", os.O_RDWR | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # "en annan process" äger jobbet
    try:
        app = _ny_app(v)
        app.rapportjobb  # noqa: B018 - tjänsten startas
        for jid in ("j-aaaaaaaaaaaa", "j-bbbbbbbbbbbb"):
            p = _las_jobb(v, jid)
            assert p["status"] == "fel" and p["slut"], p
            assert "avbröts" in p["fel"] and "igen" in p["fel"], p["fel"]
        assert _las_jobb(v, "j-cccccccccccc")["status"] == "kor"
        assert app.rapportjobb.status(DEMO, "j-cccccccccccc")["status"] == "kor"
    finally:
        os.close(fd)
    # Låset är släppt: ingen äger jobbet längre.
    assert app.rapportjobb.status(DEMO, "j-cccccccccccc")["status"] == "fel"


def _rapportfil(v: Varld, rid: str) -> dict[str, Any]:
    return json.loads((v.rot / "rapporter" / rid / "rapport.json").read_text(encoding="utf-8"))


def _ar_markerad(r: Mapping[str, Any]) -> bool:
    k = r.get("kontroll") or {}
    return (
        k.get("godkand") is False
        and (k.get("punkter") or [{}])[0].get("id") == "rapportjobb"
        and HANDELSE in [h["handelse"] for h in r["handelser"]]
    )


HANDELSE = "jobb_avbrutet"


def test_steg_som_hanger_doms_av_vakten_ensam_och_kon_gar_vidare(v: Varld, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ett steg som inte blir klart i tid: vakten (timern) gör jobbet `fel` utan att någon frågar efter det,
    rapporten märks, en ny arbetare tar nästa jobb medan tråden hänger, och när tråden till slut släpps skriver
    den varken i jobbet eller i rapporten (märkningen står kvar)."""
    import rapport.webbflode as wf

    slapp = threading.Event()
    original = wf.pastaenden_for
    hangande = threading.Event()

    def hanger(rt: Any, r: Any) -> Any:
        if not hangande.is_set():  # bara första jobbet hänger
            hangande.set()
            slapp.wait(300)
        return original(rt, r)

    monkeypatch.setattr(wf, "pastaenden_for", hanger)
    rj = v.app.rapportjobb
    vanlig_grans = dict(rj.steg_max_s)
    rj.steg_max_s = {**rj.steg_max_s, "paastaenden": 1.0}
    s, d = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", SKYFALL)
    assert s == 202, d
    # Ingen statusfråga här: bara jobbfilen läses.
    _vanta_tills(lambda: _las_jobb(v, d["jobb_id"])["status"] == "fel", max_s=120)
    assert hangande.is_set() and not slapp.is_set()
    p = _las_jobb(v, d["jobb_id"])
    assert "tidsgräns" in p["fel"] and "påståenden" in p["fel"], p
    rid = p["rapport_id"]
    assert rid is not None and _ar_markerad(_rapportfil(v, rid))
    lista = v.json(v.anna, "GET", f"/api/projekt/{DEMO}/rapporter")[1]["rapporter"]
    assert lista[0]["rapport_id"] == rid and lista[0]["kontroll"]["godkand"] is False
    with pytest.raises(RapportFel, match="ofullständig"):
        rj.rt.exportera(rid, "pdf", av="test")
    # Samma rapport kan beställas igen: det dömda jobbet räknas inte som pågående, och en ny arbetare tar det.
    # Det andra jobbet får den vanliga stegfristen: gränsen på 1 s gällde bara det hängande steget, och ett
    # friskt steg kan ta längre än så på en belastad maskin (föll i CI på 543b116).
    rj.steg_max_s = vanlig_grans
    s2, d2 = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", SKYFALL)
    assert s2 == 202, d2
    slut2 = v.vanta(v.anna, d2)
    assert slut2["status"] == "klar" and slut2["kontroll"]["exporterad"], slut2
    assert not slapp.is_set()
    # Tråden släpps: den försöker skriva påståenden, men märkningen står kvar och jobbet förblir fel.
    slapp.set()
    _vanta_tills(lambda: d["jobb_id"] not in rj._aktiva, max_s=300)  # noqa: SLF001
    p = _las_jobb(v, d["jobb_id"])
    assert p["status"] == "fel" and "tidsgräns" in p["fel"], p
    r = _rapportfil(v, rid)
    assert _ar_markerad(r) and r["pastaenden"] == [], r["kontroll"]
    assert not (v.rot / "rapporter" / rid / "export").exists()


def test_kat_jobb_har_en_tidsgrans_som_vakten_ensam_haller(v: Varld, monkeypatch: pytest.MonkeyPatch) -> None:
    import rapport.webbflode as wf

    slapp = threading.Event()
    original = wf.pastaenden_for

    def hanger(rt: Any, r: Any) -> Any:
        slapp.wait(300)
        return original(rt, r)

    monkeypatch.setattr(wf, "pastaenden_for", hanger)
    rj = v.app.rapportjobb
    rj.steg_max_s = {**rj.steg_max_s, "ko": 1.0}
    s1, d1 = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", SKYFALL)
    _vanta_tills(lambda: _las_jobb(v, d1["jobb_id"])["steg"] == "paastaenden", max_s=120)
    s2, d2 = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", {"amne": "dagsljus"})
    assert s1 == 202 and s2 == 202, (d1, d2)
    _vanta_tills(lambda: _las_jobb(v, d2["jobb_id"])["status"] == "fel", max_s=30)
    p2 = _las_jobb(v, d2["jobb_id"])
    assert "kö" in p2["fel"] and p2["rapport_id"] is None and p2["start"] is None, p2
    slapp.set()
    assert v.vanta(v.anna, d1)["status"] == "klar"
    _vanta_tills(lambda: not rj._aktiva, max_s=60)  # noqa: SLF001
    assert _las_jobb(v, d2["jobb_id"])["start"] is None  # startades aldrig


def test_tidsgrans_i_skapar_knyter_och_marker_rapporten(v: Varld, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tidsgränsen i steget "skapar", både när rapporten redan finns och när den sparas först efter domen."""
    rj = v.app.rapportjobb
    rj.steg_max_s = {**rj.steg_max_s, "skapar": 1.0}
    original = rj.rt.skapa
    slapp = threading.Event()
    lage = {"fore": False}

    def skapa_hanger(*a: Any, **k: Any) -> Any:
        if lage["fore"]:
            slapp.wait(300)
            return original(*a, **k)
        r = original(*a, **k)
        slapp.wait(300)
        return r

    monkeypatch.setattr(rj.rt, "skapa", skapa_hanger)
    for fore in (False, True):
        slapp.clear()
        lage["fore"] = fore
        s, d = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", SKYFALL)
        assert s == 202, d
        _vanta_tills(lambda d=d: _las_jobb(v, d["jobb_id"])["status"] == "fel", max_s=120)
        slapp.set()
        _vanta_tills(lambda d=d: d["jobb_id"] not in rj._aktiva, max_s=300)  # noqa: SLF001
        p = _las_jobb(v, d["jobb_id"])
        assert p["status"] == "fel" and "tidsgräns" in p["fel"] and p["rapport_id"], (fore, p)
        assert _ar_markerad(_rapportfil(v, p["rapport_id"])), fore
        with pytest.raises(RapportFel, match="ofullständig"):
            rj.rt.exportera(p["rapport_id"], "pdf", av="test")


def test_fel_efter_att_rapporten_skapats_gor_den_ofullstandig_och_ej_exporterbar(
    v: Varld, monkeypatch: pytest.MonkeyPatch
) -> None:
    rj = v.app.rapportjobb

    def trasig(*args: object, **kwargs: object) -> object:
        raise RuntimeError("trasig kontroll")

    monkeypatch.setattr(rj.rt, "kontrollera", trasig)
    s, d = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", SKYFALL)
    assert s == 202
    slut = v.vanta(v.anna, d)
    assert slut["status"] == "fel" and slut["rapport_id"] and "RuntimeError" in slut["fel"], slut
    monkeypatch.undo()
    with pytest.raises(RapportFel, match="ofullständig"):
        rj.rt.exportera(slut["rapport_id"], "pdf", av="test")
    lista = v.json(v.anna, "GET", f"/api/projekt/{DEMO}/rapporter")[1]["rapporter"]
    assert lista[0]["kontroll"]["godkand"] is False


def test_rapport_fran_jobb_som_aldre_kod_skrev_exporteras_som_forut(v: Varld) -> None:
    """Ett jobb som dog utan ägarlås (skrivet av en äldre version): jobbet blir `fel`, men rapporten är inte
    märkt, lämnas orörd och exporteras efter den vanliga kontrollen. Bara den nya märkningen spärrar."""
    s, d = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", SKYFALL)
    slut = v.vanta(v.anna, d)
    assert slut["status"] == "klar"
    rid = slut["rapport_id"]
    jobbmapp = v.rot / "rapporter" / "jobb"
    for jid, status in (("j-dddddddddddd", "kor"), ("j-ffffffffffff", "fel")):
        (jobbmapp / f"{jid}.json").write_text(
            json.dumps(_jobbpost(jid, status=status, steg="kontrollerar", rapport_id=rid)), encoding="utf-8"
        )
    rapportfil = v.rot / "rapporter" / rid / "rapport.json"
    fore = rapportfil.read_bytes()
    app = _ny_app(v)
    assert app.rapportjobb.status(DEMO, "j-dddddddddddd")["status"] == "fel"
    assert rapportfil.read_bytes() == fore
    fil = app.rapportjobb.rt.exportera(rid, "pdf", av="test")
    assert fil.is_file() and fil.read_bytes().startswith(b"%PDF")


# ---------------------------------------------------------------- AI-steget har en tidsgräns


class LangsamLeverantor(Leverantor):
    def __init__(self, paus_s: float) -> None:
        super().__init__()
        self.paus_s = paus_s
        self.tidsgranser: list[float] = []

    def __call__(self, url: str, huvuden: Mapping[str, str], kropp: bytes, tidsgrans_s: float) -> tuple[int, bytes]:
        self.tidsgranser.append(tidsgrans_s)
        time.sleep(self.paus_s)
        return super().__call__(url, huvuden, kropp, tidsgrans_s)


def test_ai_steget_stannar_vid_sin_tidsgrans_och_rapporten_blir_klar_med_mall(v: Varld) -> None:
    _spara_nyckel(v)
    lev = LangsamLeverantor(paus_s=1.0)
    rj = v.app.rapportjobb
    rj.ai_skicka = lev
    rj.steg_max_s = {**rj.steg_max_s, "resonemang": 2.5}
    s, d = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", AI_KROPP)
    assert s == 202, d
    slut = v.vanta(v.anna, d)
    assert slut["status"] == "klar", slut
    # Utan tidsgräns blir det minst åtta anrop (fyra kapitel, skribent och granskare).
    assert 1 <= len(lev.nycklar) <= 3, len(lev.nycklar)
    assert all(t <= 2.5 for t in lev.tidsgranser), lev.tidsgranser
    text = json.dumps(slut["ai"], ensure_ascii=False)
    assert "tidsgräns" in text, slut["ai"]


# ---------------------------------------------------------------- (c) inte obegränsat


class DyrLeverantor(Leverantor):
    """Som `Leverantor`, men varje anrop kostar 4 200 token (ett tak på 10 000 nås i första rapporten)."""

    def __call__(self, url: str, huvuden: Mapping[str, str], kropp: bytes, tidsgrans_s: float) -> tuple[int, bytes]:
        status, data = super().__call__(url, huvuden, kropp, tidsgrans_s)
        d = json.loads(data)
        d["usage"] = {"input_tokens": 4000, "output_tokens": 200}
        return status, json.dumps(d).encode()


def test_samma_rapport_kan_inte_bestallas_obegransat(v: Varld, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLODEN_RAPPORT_MAX_PER_TIMME", "2")
    s1, d1 = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", SKYFALL)
    assert s1 == 202
    # Samma ämne i samma projekt medan det första jobbet pågår.
    s2, d2 = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", SKYFALL)
    assert s2 == 409 and "pågår redan" in d2["fel"], d2
    assert v.vanta(v.anna, d1)["status"] == "klar"
    s3, d3 = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", SKYFALL)
    assert s3 == 202
    v.vanta(v.anna, d3)
    antal_best = len(list((v.rot / "rapporter" / "bestallningar").glob("b-*.json")))
    s4, d4 = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", SKYFALL)
    assert s4 == 409 and "högst 2" in d4["fel"] and "timme" in d4["fel"], d4
    # Ingen beställning skapades för det nekade försöket.
    assert len(list((v.rot / "rapporter" / "bestallningar").glob("b-*.json"))) == antal_best
    # Gränsen gäller per ämne: dagsljus går fortfarande.
    s5, d5 = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", {"amne": "dagsljus"})
    assert s5 == 202, d5
    v.vanta(v.anna, d5)


def test_ai_rapporter_har_en_grans_per_dygn_och_ett_tak_som_overlever_omstart(
    v: Varld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLODEN_AI_MAX_TOKEN_PER_DAG", "10000")
    monkeypatch.setenv("FLODEN_RAPPORT_AI_MAX_PER_DYGN", "2")
    _spara_nyckel(v)
    lev = DyrLeverantor()
    v.app.rapportjobb.ai_skicka = lev
    slut = v.vanta(v.anna, v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", AI_KROPP)[1])
    assert slut["status"] == "klar" and slut["ai"]["tokens"]["in"] > 0, slut
    assert slut["ai"]["tokens"]["in"] + slut["ai"]["tokens"]["ut"] >= 10000
    # Servern startas om: taket i minnet är borta, men det som använts står i jobbfilerna.
    v.app = _ny_app(v)
    v.app.rapportjobb.ai_skicka = lev
    antal = len(lev.nycklar)
    slut2 = v.vanta(v.anna, v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", AI_KROPP)[1])
    assert slut2["status"] == "klar" and slut2["ai"]["status"] == "mall", slut2
    assert "dygnets tak" in slut2["ai"]["orsak"] and len(lev.nycklar) == antal
    # Två AI-försök på samma ämne i dag: det tredje nekas innan något görs.
    s3, d3 = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", AI_KROPP)
    assert s3 == 409 and "AI" in d3["fel"] and "högst 2" in d3["fel"], d3
    # Utan AI går det.
    utan = {k: x for k, x in AI_KROPP.items() if k != "ai_resonemang"}
    s4, d4 = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", utan)
    assert s4 == 202, d4
    v.vanta(v.anna, d4)


def test_ett_ai_steg_som_dog_raknas_som_hela_rapportens_tak(v: Varld, monkeypatch: pytest.MonkeyPatch) -> None:
    """Dog servern under AI-steget vet ingen hur mycket som gick åt: det räknas som rapportens hela tak."""
    from rapport.resonemang import STANDARD_MAX_TOKEN

    monkeypatch.setenv("FLODEN_AI_MAX_TOKEN_PER_DAG", str(STANDARD_MAX_TOKEN))
    _spara_nyckel(v)
    jobbmapp = v.rot / "rapporter" / "jobb"
    jobbmapp.mkdir(parents=True)
    (jobbmapp / "j-eeeeeeeeeeee.json").write_text(
        json.dumps(_jobbpost("j-eeeeeeeeeeee", steg="resonemang", ai={"begard": True, "status": "vantar", "kapitel": [], "orsak": None})),
        encoding="utf-8",
    )
    v.app = _ny_app(v)
    lev = Leverantor()
    v.app.rapportjobb.ai_skicka = lev
    slut = v.vanta(v.anna, v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", AI_KROPP)[1])
    assert slut["status"] == "klar" and slut["ai"]["status"] == "mall", slut
    assert "dygnets tak" in slut["ai"]["orsak"] and lev.nycklar == []
