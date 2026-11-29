# ruff: noqa: E501
"""Tester för Etapp 2 (A21 + F15 + Etapp 1C MCP-stöd).

Verifierar:
- A21: `bestallning_skapa` ger alltid icke-tom, begriplig svensk feltext vid `BestallningFel`,
  `ValueError`/`TypeError` och Pydantic-valideringsfel, och `korlogg` innehåller aldrig tom `fel`
  när `utfall == "fel"`,
- A21: `rapport_skapa` med en ren `lage_idag`-körning skapar en ren nulägesrapport utan fel, medan
  en beställning som uttryckligen begär jämförelse mot ett efter-scenario ger exakt svensk
  förklaring av vad som saknas och hur man kör det,
- 1C MCP: `rapport_skapa(installningar={"skyfall_troskel_m": 0.20})` skapar tröskelkarta och
  klarar `9/9` kontroll + export,
- F15: alla 7 tidigare tomma metoder i `metoder_lista` har sanningsenligt, icke-tomt `underlag`
  och samtliga metoder behåller `status == "skiss"`.
"""

from __future__ import annotations

import time
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from rapport.bestallning import BestallningFel
from rapport.referensflode import gardens_mottagare, pastaenden
from rapport.webbflode import skyfall_pastaenden
from tests.demovarld.test_demo import Demo
from tests.floden_mcp.test_mcp import Mcp

REPO = Path(__file__).resolve().parents[2]
F15_METODER = (
    "buller.nord2000",
    "dagsljus.skuggmask_vid_klockslag",
    "dagsljus.soltimmar_fasad",
    "dagsljus.soltimmar_sammanhangande",
    "geometri.lutning",
    "luft.mkn",
    "vatten.2d",
)


@pytest.fixture(scope="module")
def mcp(demo: Demo, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Mcp]:
    rot = tmp_path_factory.mktemp("mcp_e2_a21_f15")
    m = Mcp(demo, rot)
    m.app.rapportmapp = rot / "rapporter"
    from floden_mcp.server import bygg_server

    m.server = bygg_server(m.tjanst, logg=m.logg, miljo={"FLODEN_MCP_MODELL": "testmodell"})
    yield m


def test_bestallning_fel_aldrig_tom_text() -> None:
    assert str(BestallningFel("")).strip()
    assert str(BestallningFel("   ")).strip()


def test_bestallning_skapa_ger_svenska_fel_och_aldrig_tom_felrad_i_korlogg(mcp: Mcp) -> None:
    fore_antal = len(mcp.logg.las())
    ogiltiga: list[dict[str, Any]] = [
        # BestallningFel (domänvalidering)
        {"syfte": "   ", "amnen": ["skyfall"]},
        {"syfte": "Pröva skyfall.", "amnen": ["okant_amne"]},
        {"syfte": "Pröva skyfall.", "amnen": ["skyfall"], "scenario": {"fore": "bas", "efter": []}},
        {"syfte": "Pröva skyfall.", "amnen": ["skyfall"], "scenario": {"fore": "bas", "efter": ["efter"], "extra": 1}},
        # Pydantic-valideringsfel (fel datatyp / saknat obligatoriskt fält)
        {"syfte": "Pröva skyfall.", "amnen": "skyfall"},
        {"amnen": ["skyfall"]},
        {"syfte": "Pröva skyfall.", "amnen": ["skyfall"], "scenario": "bas"},
    ]
    for indata in ogiltiga:
        res = mcp.anropa("bestallning_skapa", indata)
        assert res.is_error, f"Förväntade fel för {indata}"
        txt = res.content[0].text.strip()
        assert txt, f"Tom feltext för {indata}"
        assert "validation error" not in txt.lower(), f"Rå engelsk Pydantic-text: {txt}"
        assert "for further information" not in txt.lower(), f"Läckt Pydantic-länk: {txt}"
        assert "errors.pydantic.dev" not in txt.lower(), f"Läckt Pydantic-URL: {txt}"

    nya_rader = mcp.logg.las()[fore_antal:]
    assert len(nya_rader) == len(ogiltiga)
    for rad in nya_rader:
        assert rad["verktyg"] == "bestallning_skapa"
        assert rad["utfall"] == "fel"
        assert isinstance(rad["fel"], str) and rad["fel"].strip(), f"Tom felrad i korlogg: {rad}"
        assert "validation error" not in rad["fel"].lower()
        assert "for further information" not in rad["fel"].lower()
        assert "errors.pydantic.dev" not in rad["fel"].lower()
    assert mcp.logg.verifiera()[0]


def test_rapport_skapa_lage_idag_och_explicit_scenario_feltext(mcp: Mcp) -> None:
    kv = mcp.app.kartverktyg
    svar = kv.kor_lage_idag("demokvarteret", ["vatten.skyfall"])
    kid = str(svar["fragor"][0]["korning"]["korning_id"])
    slut = time.monotonic() + 180
    while mcp.app.fragor.korning_status(kid)["status"] not in ("klar", "fel"):
        assert time.monotonic() < slut
        time.sleep(0.2)
    assert mcp.app.fragor.korning_status(kid)["status"] == "klar"

    # 1. Ren lage_idag-körning utan scenario i beställningen skapar nulägesrapport utan fel
    r = mcp.ok(
        "rapport_skapa",
        {
            "korningar": [kid],
            "amne": "skyfall",
            "installningar": {"skyfall_troskel_m": 0.20},
        },
    )
    rid = r["rapport_id"]
    assert any(k["kart_id"].endswith(".troskel") for k in r["kartor"])

    # Fyll nulägespåståenden och verifiera 9/9 via MCP
    from rapport.skissrapport import RapportArkiv

    r_obj = RapportArkiv(mcp.app.rapportmapp).las(rid)
    for kw in skyfall_pastaenden(r_obj, demo=False, regn_ur_idf=True):
        arg: dict[str, Any] = {"rapport_id": rid, "text_med_platshallare": kw["text"]}
        arg.update({k: v for k, v in kw.items() if k != "text"})
        p = mcp.anropa("pastaende_lagg_till", arg)
        assert not p.is_error, p.content[0].text
    k = mcp.ok("rapport_kontrollera", {"rapport_id": rid})
    assert k["godkand"], k

    # 2. Beställning med uttryckligt efter-scenario mot en ren lage_idag-körning ger exakt svensk förklaring
    b = mcp.ok(
        "bestallning_skapa",
        {
            "syfte": "Jämföra nytt hus mot nuläget.",
            "amnen": ["skyfall"],
            "scenario": {"fore": "fore", "efter": ["efter"]},
        },
    )
    fel = mcp.anropa(
        "rapport_skapa",
        {"korningar": [kid], "bestallning_id": b["bestallning_id"]},
    )
    assert fel.is_error
    msg = fel.content[0].text
    assert "nuläget" in msg.lower()
    assert "scenario_skapa" in msg
    assert "[[jamforelser]]" in msg
    assert "utelämna" in msg.lower()


def test_mcp_rapport_skapa_med_skyfall_troskel_m_och_export(mcp: Mcp) -> None:
    r = mcp.ok(
        "rapport_skapa",
        {
            "korningar": ["demo-vatten"],
            "mottagare": [gardens_mottagare()],
            "installningar": {"skyfall_troskel_m": 0.20, "disposition": "utredning"},
        },
    )
    rid = r["rapport_id"]
    assert r["installningar"]["skyfall_troskel_m"] == pytest.approx(0.20)
    assert len(r["kartor"]) == 4  # bas, scenario, skillnad + troskel
    assert any(k["kart_id"].endswith(".troskel") for k in r["kartor"])
    assert "omrade.garden.skyfall.efter.max_djup.yta_over_troskel_m2" in r["belagg_adresser"]
    assert "omrade.garden.skyfall.efter.max_djup.antal_byggnader_over_troskel" in r["belagg_adresser"]

    for kw in pastaenden():
        arg: dict[str, Any] = {"rapport_id": rid, "text_med_platshallare": kw["text"]}
        arg.update({k: v for k, v in kw.items() if k != "text"})
        res = mcp.anropa("pastaende_lagg_till", arg)
        assert not res.is_error, res.content[0].text

    kontroll = mcp.ok("rapport_kontrollera", {"rapport_id": rid})
    assert kontroll["godkand"], kontroll
    for fmt in ("pdf", "word"):
        exp = mcp.ok("rapport_exportera", {"rapport_id": rid, "format": fmt})
        assert Path(exp["fil"]).is_file()


def test_f15_metoder_lista_alla_har_underlag_och_status_skiss(mcp: Mcp) -> None:
    svar = mcp.ok("metoder_lista", {})
    per_namn = {m["namn"]: m for m in svar["metoder"]}
    for namn in F15_METODER:
        assert namn in per_namn, f"{namn} saknas i metoder_lista"
        val = per_namn[namn]["validering"]
        assert val["status"] == "skiss", f"{namn} får inte ändras från skiss"
        assert isinstance(val["underlag"], list) and len(val["underlag"]) >= 1
        assert all(isinstance(u, str) and u.strip() for u in val["underlag"])

    # Samtliga metoder i metoder_lista har icke-tomt underlag och status 'skiss'
    for m in svar["metoder"]:
        val = m["validering"]
        assert val["status"] == "skiss", f"{m['namn']} har oväntad status {val['status']}"
        assert isinstance(val["underlag"], list) and len(val["underlag"]) >= 1, (
            f"{m['namn']} saknar underlag i metodstatus.toml"
        )

    # Kontrollera också själva TOML-filen
    with (REPO / "data" / "mcp" / "metodstatus.toml").open("rb") as fh:
        toml_data = tomllib.load(fh)
    for nyckel, post in toml_data.items():
        assert post.get("status") == "skiss", f"{nyckel} i metodstatus.toml ska vara skiss"
        if nyckel != "defaults":
            assert isinstance(post.get("underlag"), list) and len(post["underlag"]) >= 1, nyckel
