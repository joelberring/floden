# ruff: noqa: E501
"""MCP-verktyget `hjalp`: samma hjälp som sidan Hjälp i webben, läst ur `data/hjalp/*.toml` vid anrop.

Testerna bygger en egen liten hjälpmapp (tmp) och beror inte på innehållet i repots hjälpfiler.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client
from mcp_types import Implementation
from starlette.testclient import TestClient

from floden_mcp.dataklass import DataKlass, Policy
from floden_mcp.korlogg import Korlogg
from floden_mcp.server import INSTRUKTIONER, SKRIVVERKTYG, UTAN_ROLLKRAV, bygg_server
from gemensamt import hjalp as hjalpen
from tests.demovarld.test_demo import Demo
from tests.floden_mcp.test_mcp import Mcp
from tests.floden_mcp.test_mcp_http import Stack, _initiera, _skapa_token, anropa_verktyg
from tests.konto.conftest import ANNA, Miljo
from tests.konto.test_nycklar import _inloggad
from tests.konto.test_projekt_per_anvandare_hjalp import setup_projekt

ANVANDA = """
[del]
id = "anvanda"
rubrik = "Så använder du Floden"
uppdaterad = "2026-11-20"
ingress = "Prov."

[[avsnitt]]
id = "kom-igang"
rubrik = "Kom igång"
steg = ["projekt"]
text = ["Välj ett projekt och öppna Karta."]
kallor = ["README.md"]

[[avsnitt]]
id = "kartan"
rubrik = "Kartan"
steg = ["karta"]
amne = ["skyfall"]
text = ["Kartan visar SKYFALL och dagsljus."]
kallor = ["README.md"]
"""

TEKNIK = """
[del]
id = "teknik"
rubrik = "Så fungerar Floden"
uppdaterad = "2026-11-28"
ingress = "Prov."

[[avsnitt]]
id = "losare"
rubrik = "Lösarna"
steg = ["karta"]
amne = ["buller", "luft"]
text = ["Bullret räknas med en förenklad metod."]
fragor = [{ f = "Varför?", s = "Därför att källan säger så." }]
kallor = ["README.md"]
"""

BEGRANSNINGAR = """
[del]
id = "begransningar"
rubrik = "Begränsningar just nu"
uppdaterad = "2026-11-29"
ingress = "Prov."

[[avsnitt]]
id = "skisser"
rubrik = "Alla metoder är skisser"
steg = ["rapport", "mcp"]
punkter = ["Ingen metod är klassad som rapportmetod."]
kallor = ["README.md"]
"""

INNEHALL = [
    {"del": "anvanda", "avsnitt": "kom-igang", "rubrik": "Kom igång"},
    {"del": "anvanda", "avsnitt": "kartan", "rubrik": "Kartan"},
    {"del": "teknik", "avsnitt": "losare", "rubrik": "Lösarna"},
    {"del": "begransningar", "avsnitt": "skisser", "rubrik": "Alla metoder är skisser"},
]


def skriv_hjalp(mapp: Path, *, utan: tuple[str, ...] = ()) -> Path:
    mapp.mkdir(parents=True, exist_ok=True)
    for namn, text in (("anvanda", ANVANDA), ("teknik", TEKNIK), ("begransningar", BEGRANSNINGAR)):
        if namn not in utan:
            (mapp / f"{namn}.toml").write_text(text, encoding="utf-8")
    return mapp


class Hjalp:
    """En MCP-server (demovärlden) vars `hjalp` läser en tillfällig hjälpmapp (`FLODEN_HJALP_MAPP`)."""

    def __init__(self, demo: Demo, rot: Path, mapp: Path) -> None:
        self.mcp = Mcp(demo, rot)
        self.mapp = mapp
        self.logg = Korlogg(rot / "mcp" / "hjalp-korlogg.jsonl")
        self.server = bygg_server(
            self.mcp.tjanst,
            policy=Policy(),
            logg=self.logg,
            miljo={"FLODEN_HJALP_MAPP": str(mapp)},
        )

    def anropa(self, argument: dict[str, Any] | None = None) -> Any:
        async def _k() -> Any:
            async with Client(
                self.server, client_info=Implementation(name="testklient", version="1.0")
            ) as c:
                return await c.call_tool("hjalp", argument or {})

        return anyio.run(_k)

    def ok(self, argument: dict[str, Any] | None = None) -> dict[str, Any]:
        r = self.anropa(argument)
        assert not r.is_error, r.content[0].text
        assert r.structured_content is not None
        return dict(r.structured_content)


@pytest.fixture(scope="module")
def hj(demo: Demo, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Hjalp]:
    rot = tmp_path_factory.mktemp("hjalp-mcp")
    yield Hjalp(demo, rot, skriv_hjalp(rot / "hjalp"))


def _avsnitt(svar: dict[str, Any]) -> list[str]:
    return [a["id"] for d in svar["delar"] for a in d["avsnitt"]]


# ------------------------------------------------------------------ listan och klassningen


def test_hjalp_listas_med_schema_och_klassas_som_lasande_utan_rollkrav(hj: Hjalp) -> None:
    async def _k() -> Any:
        async with Client(hj.server) as c:
            return await c.list_tools()

    verktyg = {t.name: t for t in anyio.run(_k).tools}
    assert "hjalp" in verktyg
    t = verktyg["hjalp"]
    assert "Hjälp" in (t.description or "") and "innehållsförteckning" in (t.description or "")
    egenskaper = t.input_schema["properties"]
    assert {"del", "avsnitt", "steg", "amne", "sok", "modell", "roll"} <= set(egenskaper)
    assert not t.input_schema.get("required")
    assert "hjalp" in UTAN_ROLLKRAV and "hjalp" not in SKRIVVERKTYG
    assert "hjalp(del='begransningar')" in INSTRUKTIONER


# ------------------------------------------------------------------ innehåll och urval


def test_utan_argument_ger_innehallsforteckning_och_metodstatus_men_ingen_text(hj: Hjalp) -> None:
    svar = hj.ok()
    assert svar["dataklass"] == "oppet"
    assert svar["uppdaterad"] == "2026-11-29"
    assert svar["metodstatus"] == hjalpen.metodantal()
    assert set(svar["metodstatus"]) == {"alla", "skiss", "rapport"}
    assert svar["innehall"] == INNEHALL
    assert "Ange del" in svar["tips"]
    assert "delar" not in svar and "saknade_delar" not in svar
    # Tomma strängar räknas som inget urval.
    assert hj.ok({"del": "", "sok": "  "})["innehall"] == INNEHALL


def test_urval_pa_del_avsnitt_steg_amne_och_sok_ger_full_text(hj: Hjalp) -> None:
    teknik = hj.ok({"del": "teknik"})
    assert [d["id"] for d in teknik["delar"]] == ["teknik"]
    assert _avsnitt(teknik) == ["losare"] and teknik["antal_avsnitt"] == 1
    a = teknik["delar"][0]["avsnitt"][0]
    assert a["text"] == ["Bullret räknas med en förenklad metod."]
    assert a["fragor"] == [{"f": "Varför?", "s": "Därför att källan säger så."}]
    assert teknik["urval"] == {"del": "teknik"}
    assert teknik["metodstatus"] == hjalpen.metodantal()
    assert "innehall" not in teknik

    assert _avsnitt(hj.ok({"steg": "karta"})) == ["kartan", "losare"]
    assert _avsnitt(hj.ok({"amne": "buller"})) == ["losare"]
    assert _avsnitt(hj.ok({"avsnitt": "skisser"})) == ["skisser"]
    # Fritext: skiftlägesokänslig, i rubrik, text, punkter och frågor.
    assert _avsnitt(hj.ok({"sok": "skyfall"})) == ["kartan"]
    assert _avsnitt(hj.ok({"sok": "RAPPORTMETOD"})) == ["skisser"]
    assert _avsnitt(hj.ok({"sok": "källan säger"})) == ["losare"]
    # Villkoren gäller tillsammans.
    assert _avsnitt(hj.ok({"del": "anvanda", "steg": "karta"})) == ["kartan"]
    assert _avsnitt(hj.ok({"steg": "karta", "amne": "luft", "sok": "förenklad"})) == ["losare"]


def test_inga_traffar_ger_tom_lista_och_innehallsforteckning_inte_fel(hj: Hjalp) -> None:
    for urval in (
        {"sok": "finns-inte-någonstans"},
        {"avsnitt": "okant-id"},
        {"del": "teknik", "steg": "rapport"},
    ):
        svar = hj.ok(urval)
        assert svar["delar"] == [] and svar["antal_avsnitt"] == 0, urval
        assert svar["innehall"] == INNEHALL and "Inga avsnitt" in svar["tips"]


@pytest.mark.parametrize(
    ("argument", "faltet"),
    [({"del": "handbok"}, "del"), ({"steg": "export"}, "steg"), ({"amne": "trafik"}, "amne")],
)
def test_ogiltigt_varde_ger_tydligt_svenskt_fel(
    hj: Hjalp, argument: dict[str, str], faltet: str
) -> None:
    r = hj.anropa(argument)
    assert r.is_error
    text = r.content[0].text
    assert "Ogiltiga indata i hjalp" in text and f"för {faltet}" in text and "välj ett av" in text
    assert hj.logg.las()[-1]["utfall"] == "fel"


def test_saknad_del_och_andringar_syns_utan_omstart(demo: Demo, tmp_path: Path) -> None:
    mapp = skriv_hjalp(tmp_path / "hjalp", utan=("teknik",))
    h = Hjalp(demo, tmp_path, mapp)
    svar = h.ok()
    assert svar["saknade_delar"] == ["teknik"]
    assert [x["del"] for x in svar["innehall"]] == ["anvanda", "anvanda", "begransningar"]
    tom = h.ok({"del": "teknik"})
    assert tom["delar"] == [] and tom["saknade_delar"] == ["teknik"]
    # Filen skrivs: nästa anrop ser den (ingen omstart, ingen cache).
    (mapp / "teknik.toml").write_text(TEKNIK, encoding="utf-8")
    svar = h.ok()
    assert "saknade_delar" not in svar and svar["innehall"] == INNEHALL
    # En trasig fil ger ett tydligt fel, inte ett tyst tomt svar.
    (mapp / "teknik.toml").write_text("[del\nid = ", encoding="utf-8")
    r = h.anropa()
    assert r.is_error and "inte giltig TOML" in r.content[0].text
    # Helt tom mapp: tom förteckning och alla delar saknas.
    tom_mapp = tmp_path / "tom"
    tom_mapp.mkdir()
    h2 = Hjalp(demo, tmp_path / "h2", tom_mapp)
    svar = h2.ok()
    assert svar["innehall"] == [] and svar["saknade_delar"] == list(hjalpen.DELAR)


# ------------------------------------------------------------------ inloggning och token-omfång


def test_hjalp_kraver_ingen_projektroll_och_gar_med_lasartoken(
    demo: Demo, miljo: Miljo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Med inloggning på: en lasare-token för ett konto utan roll i demon når hjalp men inte projektverktygen."""
    monkeypatch.setattr(hjalpen, "HJALP_MAPP", skriv_hjalp(tmp_path / "hjalp"))
    ids = setup_projekt(miljo)  # Anna: lasare i ett projekt
    webb, _ = _inloggad(miljo, ANNA)
    tok_las = _skapa_token(webb, "anna-lasare", omfang="lasare")
    tok_utr = _skapa_token(webb, "anna-utredare", omfang="utredare")
    miljo.adapter.konfig = replace(miljo.adapter.konfig, demoprojekt_roll="av")
    klasser = {"demokvarteret": DataKlass.OPPET, ids.anna_projekt: DataKlass.OPPET}
    stack = Stack(
        demo, miljo, tmp_path / "stack", behorighet=True, policy=Policy(projektklasser=klasser)
    )
    with TestClient(stack.skydd, base_url="http://floden.test") as klient:
        for tok in (tok_las, tok_utr):
            sess = _initiera(klient, {"Authorization": f"Bearer {tok['token']}"})
            fel, text, svar = anropa_verktyg(klient, sess, "hjalp", {})
            assert not fel, text
            assert svar["dataklass"] == "oppet" and svar["innehall"] == INNEHALL
            fel, text, svar = anropa_verktyg(klient, sess, "hjalp", {"del": "begransningar"})
            assert not fel and [a["id"] for d in svar["delar"] for a in d["avsnitt"]] == ["skisser"]
            # Rollkontrollen är på: projektverktyg i demon (ingen roll där) nekas.
            fel, text, _ = anropa_verktyg(klient, sess, "projekt_info", {})
            assert fel and "saknar rollen lasare" in text
    rader = [r for r in stack.logg.las() if r.get("verktyg") == "hjalp"]
    assert len(rader) == 4 and all(r["utfall"] == "ok" for r in rader)
    assert {r["token_omfang"] for r in rader} == {"lasare", "utredare"}


def test_hjalp_utan_konto_nekas_inte_nar_inloggning_ar_pa(
    demo: Demo, miljo: Miljo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """stdio utan konto mot en server med inloggning: projektverktygen nekas, hjalp går (som metoder_lista)."""
    monkeypatch.setattr(hjalpen, "HJALP_MAPP", skriv_hjalp(tmp_path / "hjalp"))
    stack = Stack(demo, miljo, tmp_path / "stack", behorighet=True)

    async def kor() -> tuple[Any, Any]:
        async with Client(stack.server) as c:
            return await c.call_tool("hjalp", {"amne": "buller"}), await c.call_tool(
                "projekt_info", {}
            )

    h, p = anyio.run(kor)
    assert not h.is_error and [
        a["id"] for d in h.structured_content["delar"] for a in d["avsnitt"]
    ] == ["losare"]
    assert p.is_error and "Inloggning krävs" in p.content[0].text
