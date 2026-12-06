# ruff: noqa: E501
"""Rapportverktygen över MCP (in-process): frågekatalog, rapport, påståenden, kontroll, export."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client

from rapport.referensflode import gardens_mottagare, pastaenden
from tests.demovarld.test_demo import Demo
from tests.floden_mcp.test_mcp import Mcp

RAPPORTVERKTYG = {
    "fragekatalog_sok", "rapport_skapa", "rapport_installningar", "pastaende_lagg_till",
    "rapport_kontrollera", "rapport_exportera", "rapport_hamta", "bestallning_skapa",
    "bestallning_hamta",
}  # fmt: skip


@pytest.fixture(scope="module")
def mcp(demo: Demo, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Mcp]:
    rot = tmp_path_factory.mktemp("mcp_rapport")
    m = Mcp(demo, rot)
    m.app.rapportmapp = rot / "rapporter"
    from floden_mcp.server import bygg_server

    m.server = bygg_server(m.tjanst, logg=m.logg, miljo={"FLODEN_MCP_MODELL": "testmodell"})
    yield m


def _lagg(mcp: Mcp, rid: str, kw: Mapping[str, Any]) -> Any:
    arg: dict[str, Any] = {"rapport_id": rid, "text_med_platshallare": kw["text"]}
    arg.update({k: v for k, v in kw.items() if k != "text"})
    return mcp.anropa("pastaende_lagg_till", arg)


def test_verktyg_resurs_och_prompt_finns(mcp: Mcp) -> None:
    async def _k() -> Any:
        async with Client(mcp.server) as c:
            return (
                await c.list_tools(),
                await c.list_resource_templates(),
                await c.get_prompt("skissunderlag_skyfall", {"plats": "demokvarteret"}),
            )

    tools, mallar, prompt = anyio.run(_k)
    assert {t.name for t in tools.tools} >= RAPPORTVERKTYG
    assert "floden://rapport/{rapport_id}" in {m.uri_template for m in mallar.resource_templates}
    assert "{{matt:<adress>}}" in prompt.messages[0].content.text


def test_fragekatalog_sok(mcp: Mcp) -> None:
    s = mcp.ok("fragekatalog_sok", {"omrade": "skyfall"})
    assert s["antal"] == 15 and s["dataklass"] == "oppet"
    sk06 = next(f for f in s["fragor"] if f["id"] == "SK-06")
    assert sk06["floden"]["niva"] == "kan"
    assert mcp.ok("fragekatalog_sok", {"ids": ["LU-01"]})["fragor"][0]["omrade"] == "luft"


def test_hela_flodet_via_mcp_och_korloggen(mcp: Mcp) -> None:
    r = mcp.ok(
        "rapport_skapa",
        {"korningar": ["demo-vatten"], "mottagare": [gardens_mottagare()]},
    )
    rid = r["rapport_id"]
    assert len(r["fragor"]) == 15 and len(r["kartor"]) == 3
    assert "jamforelse.skyfall_max_djup_efter_minus_fore.yta_okning_m2" in r["belagg_adresser"]

    # en egen siffra vägras och lagras inte
    nej = _lagg(mcp, rid, {"fraga_id": "SK-06", "status": "visat", "fordjupning": "ja",
                           "text": "Vattnet blir 20 cm djupare.", "belagg": []})  # fmt: skip
    assert nej.is_error and "kommer inte ur något belägg" in nej.content[0].text

    # export före alla frågor är besvarade stoppas
    tidig = mcp.anropa("rapport_exportera", {"rapport_id": rid, "format": "pdf"})
    assert tidig.is_error and "saknar påstående" in tidig.content[0].text

    for kw in pastaenden():
        p = _lagg(mcp, rid, kw)
        assert not p.is_error, p.content[0].text
        sc = p.structured_content
        assert "{{" not in sc["fylld_text"]
    k = mcp.ok("rapport_kontrollera", {"rapport_id": rid})
    assert k["godkand"], k
    for fmt, slut in (("word", ".docx"), ("pdf", ".pdf")):
        e = mcp.ok("rapport_exportera", {"rapport_id": rid, "format": fmt})
        assert e["fil"].endswith(slut) and Path(e["fil"]).is_file() and e["storlek_byte"] > 10_000

    h = mcp.ok("rapport_hamta", {"rapport_id": rid})
    assert h["metodnotis"]["ai_stod"] is True
    assert h["metodnotis"]["modeller"] == ["testmodell"]
    assert len(h["pastaenden"]) == 16 and all(p["fylld_text"] for p in h["pastaenden"])
    assert {e["format"] for e in h["exporter"]} == {"word", "pdf"}
    lista = mcp.ok("rapport_hamta", {})["rapporter"]
    assert rid in {x["rapport_id"] for x in lista}

    async def _resurs() -> Any:
        async with Client(mcp.server) as c:
            return await c.read_resource(f"floden://rapport/{rid}")

    res = anyio.run(_resurs)
    assert json.loads(res.contents[0].text)["rapport_id"] == rid

    rader = [x for x in mcp.logg.las() if rid in x.get("rapport_id", [])]
    verktyg = [x["verktyg"] for x in rader]
    assert verktyg.count("pastaende_lagg_till") == 17  # 16 godkända och ett vägrat
    assert {"rapport_skapa", "rapport_kontrollera", "rapport_exportera", "rapport_hamta"} <= set(
        verktyg
    )
    assert any(x["utfall"] == "fel" for x in rader if x["verktyg"] == "pastaende_lagg_till")
    assert all(x["modell"] == "testmodell" for x in rader)
    assert mcp.logg.verifiera()[0]

    # körloggen är bilaga i PDF:en
    import pypdf

    # (den tekniska bilagan är ett eget dokument bredvid rapporten)
    pdf = next(Path(e["fil"]) for e in [mcp.ok("rapport_exportera", {"rapport_id": rid})])
    bilaga = pdf.with_name(f"{pdf.stem}_bilaga.pdf")
    text = " ".join(
        p.extract_text() or "" for f in (pdf, bilaga) for p in pypdf.PdfReader(str(f)).pages
    )
    assert "MCP-körloggen" in text and "pastaende_lagg_till" in text
    assert "AI-stöd (testmodell)" in " ".join(text.split())


def test_rapport_installningar_via_mcp_utan_sokvagar(mcp: Mcp, tmp_path: Path) -> None:
    from PIL import Image

    logo = tmp_path / "hemlig_mapp" / "logotyp.png"
    logo.parent.mkdir()
    Image.new("RGB", (60, 20), (20, 60, 120)).save(logo)
    r = mcp.ok(
        "rapport_skapa",
        {"korningar": ["demo-vatten"], "installningar": {"diarienummer": "Dnr 2026-00001"}},
    )
    rid = r["rapport_id"]
    assert r["installningar"]["sprakprofil"] == "sbk"
    assert r["installningar"]["numrerade_rubriker"] is False
    assert r["installningar"]["diarienummer"] == "Dnr 2026-00001"
    visad = mcp.ok("rapport_installningar", {"rapport_id": rid})["installningar"]
    assert visad["avsandare"] == "Stadsbyggnadskontoret" and visad["logotyp"] is None

    ny = mcp.ok(
        "rapport_installningar",
        {
            "rapport_id": rid,
            "andringar": {"numrerade_rubriker": True, "avsandare": "", "logotyp": str(logo)},
        },
    )["installningar"]
    assert ny["numrerade_rubriker"] is True and ny["avsandare"] == ""
    assert len(ny["logotyp"]["sha256"]) == 64
    fel = mcp.anropa("rapport_installningar", {"rapport_id": rid, "andringar": {"farg": "röd"}})
    assert fel.is_error and "Okänd inställning" in fel.content[0].text
    saknas = mcp.anropa(
        "rapport_installningar",
        {"rapport_id": rid, "andringar": {"logotyp": str(tmp_path / "hemlig_mapp" / "x.png")}},
    )
    assert saknas.is_error and "hemlig_mapp" not in saknas.content[0].text

    # sökvägen finns varken i rapporten, i svaren eller i körloggen
    h = json.dumps(mcp.ok("rapport_hamta", {"rapport_id": rid}), ensure_ascii=False)
    assert "hemlig_mapp" not in h and str(tmp_path) not in h
    logg = json.dumps(list(mcp.logg.las()), ensure_ascii=False)
    assert "hemlig_mapp" not in logg


def test_bestallning_till_export_via_mcp_for_dagsljus(mcp: Mcp) -> None:
    """Hela kedjan beställning, frågor, rapport, påståenden, kontroll och export via MCP."""
    from rapport.referensflode_dagsljus import kontekst_fran_rapport
    from rapport.referensflode_dagsljus import pastaenden as pastaenden_dagsljus
    from rapport.skissrapport import RapportTjanst

    kat = mcp.ok("fragekatalog_sok", {"omrade": "dagsljus"})
    assert kat["antal"] == 15
    assert mcp.ok("fragekatalog_sok", {"omrade": "sol"})["antal"] == 15
    dl10 = next(f for f in kat["fragor"] if f["id"] == "DL-10")
    assert dl10["floden"]["markning"] == "visat"
    assert any(f["floden"]["markning"] == "ej_tillampligt" for f in kat["fragor"])

    b = mcp.ok("bestallning_skapa", {
        "syfte": "Skissa hur ett höjt hus påverkar sol på marken och dagsljus vid fasad",
        "amnen": ["dagsljus", "sol"],
        "bara_med_underlag": True,
        "scenario": {"fore": "bas", "efter": ["hojd", "nytt_hus"]},
    })  # fmt: skip
    assert b["antal_fragor"] == 15 and b["utelamnade"] == 15
    assert mcp.ok("bestallning_hamta", {"bestallning_id": b["bestallning_id"]})["syfte"] == b["syfte"]
    assert b["bestallning_id"] in {x["bestallning_id"] for x in mcp.ok("bestallning_hamta", {})["bestallningar"]}

    # skedet planunderlag kan inte köras än
    pu = mcp.ok("bestallning_skapa", {"syfte": "Granska", "amnen": ["dagsljus"], "skede": "planunderlag"})
    nej = mcp.anropa("rapport_skapa", {"korningar": ["demo-dagsljus"], "bestallning_id": pu["bestallning_id"]})
    assert nej.is_error and "R3" in nej.content[0].text

    r = mcp.ok("rapport_skapa", {
        "korningar": ["demo-dagsljus"], "bestallning_id": b["bestallning_id"],
        "mottagare": [gardens_mottagare()],
    })  # fmt: skip
    rid = r["rapport_id"]
    assert len(r["fragor"]) == 15 and len(r["kartor"]) == 5
    assert "fasadjamforelse.vsc.bas.hojd.antal_under_grans_efter" in r["belagg_adresser"]

    rt = RapportTjanst(mcp.tjanst)  # samma arkiv som servern (läser bara kontext, inga tal)
    rapport = rt.hamta(rid)
    for kw in pastaenden_dagsljus(kontekst_fran_rapport(rt, rapport), rapport.fragor):
        p = _lagg(mcp, rid, kw)
        assert not p.is_error, p.content[0].text
    assert mcp.ok("rapport_kontrollera", {"rapport_id": rid})["godkand"]
    e = mcp.ok("rapport_exportera", {"rapport_id": rid, "format": "pdf"})
    assert Path(e["fil"]).is_file()


def test_rapport_skapa_utan_korningar_valjer_projektets_underlag_och_sager_det(mcp: Mcp) -> None:
    """U2: utan `korningar` väljs förvalet (här demokörningen, inget eget förslag finns) och det står i svaret och rapporten."""
    r = mcp.ok("rapport_skapa", {"amne": "skyfall"})
    assert r["korningar"] == ["demo-vatten"]
    assert r["underlag"] == [{"korning_id": "demo-vatten", "slag": "demo", "scenario": None}]
    # Ett förslag som inte finns ger ett tydligt fel, inte en tyst reserv.
    nej = mcp.anropa("rapport_skapa", {"amne": "skyfall", "forslag": "finns-inte"})
    assert nej.is_error and "finns inte" in nej.content[0].text


def test_beställningens_frågor_styr_rapporten_utan_korningar(mcp: Mcp) -> None:
    best = mcp.ok("bestallning_skapa", {"syfte": "Några skyfallsfrågor", "amnen": ["skyfall"], "fragor": ["SK-01", "SK-06"]})
    r = mcp.ok("rapport_skapa", {"bestallning_id": best["bestallning_id"]})
    assert [f["id"] for f in r["fragor"]] == ["SK-01", "SK-06"]
    assert r["korningar"] == ["demo-vatten"]


def test_mcp_samlad_rapport_buller_sparr_och_ai_resonemang(
    demo: Demo, miljo: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cryptography.fernet import Fernet

    from floden_mcp.server import bygg_server
    from konto.nycklar import NyckelForrad
    from rapport.aiklient import kor_ai_resonemang
    from rapport.skissrapport import RapportTjanst
    from tests.konto.conftest import ANNA
    from tests.konto.test_nycklar import _inloggad
    from tests.rapport.test_resonemang import GRANSKARE, SKRIBENT
    from tests.webb.test_rapport_ai import Leverantor

    monkeypatch.setenv("FLODEN_AI_SKRIBENT", SKRIBENT)
    monkeypatch.setenv("FLODEN_AI_GRANSKARE", GRANSKARE)
    monkeypatch.delenv("FLODEN_AI_RESONEMANG", raising=False)

    rot = tmp_path / "mcp_samlad"
    m = Mcp(demo, rot)
    m.app.rapportmapp = rot / "rapporter"

    # 1. Hård bullerspärr och samlad rapport utan inloggning
    nyckel_lokal = "sk-ant-api03-MCP-LOKAL-HEMLIG-1234"
    monkeypatch.setenv("FLODEN_ANTHROPIC_NYCKEL", nyckel_lokal)
    lev = Leverantor()
    srv_lokal = bygg_server(
        m.tjanst, logg=m.logg, miljo={"FLODEN_MCP_MODELL": "testmodell"}, ai_skicka=lev
    )

    async def _kor_lokal() -> tuple[Any, Any, Any]:
        async with Client(srv_lokal) as c:
            sparr = await c.call_tool("rapport_skapa", {"amne": "buller"})
            sam = await c.call_tool(
                "rapport_skapa",
                {
                    "amne": "samlad",
                    "amnen": ["skyfall", "ekologi"],
                    "fragor": ["SK-01", "SK-06", "EK-08"],
                    "mottagare": [gardens_mottagare()],
                    "ai_resonemang": True,
                },
            )
            assert not sam.is_error, sam.content[0].text
            rid = sam.structured_content["rapport_id"]
            hamt = await c.call_tool("rapport_hamta", {"rapport_id": rid})
            return sparr, sam, hamt

    sparr, sam, hamt = anyio.run(_kor_lokal)
    assert sparr.is_error  # Demokvarteret saknar bullerkörning -> tydligt underlagsfel
    sam_d = dict(sam.structured_content or {})
    assert sam_d["amne"] == "samlad"
    assert sam_d["aktiva_amnen"] == ["skyfall", "ekologi"]
    assert sam_d["buller_sparrad"]["sparrad"] is False
    assert sam_d["buller_sparrad"]["nord2000_konform"] is False
    assert sam_d["buller_sparrad"]["skissrapport_tillaten"] is True
    assert sam_d["ai_resonemang"]["status"] == "skrivet"
    assert {"sammanfattning", "analys", "diskussion"}.issubset(set(sam_d["ai_resonemang"]["kapitel"]))
    assert nyckel_lokal not in json.dumps(sam_d)
    assert lev.nycklar == [nyckel_lokal] * len(lev.nycklar) and len(lev.nycklar) >= 2

    hamt_d = dict(hamt.structured_content or {})
    assert hamt_d["ai_resonemang"] is not None
    assert {"sammanfattning", "analys", "diskussion"}.issubset(set(hamt_d["ai_resonemang"]["kapitel"]))
    assert nyckel_lokal not in json.dumps(hamt_d)
    assert nyckel_lokal not in m.logg.sokvag.read_text(encoding="utf-8")

    # 2. Krypterat NyckelForrad med inloggning aktiv: riktig nyckelupplåsning & säker fallback utan nyckel
    miljo.adapter.nycklar = NyckelForrad(miljo.register, Fernet.generate_key().decode(), miljo.klocka)
    _, konto_med = _inloggad(miljo, ANNA)
    konto_utan = "k-utan-sparad-nyckel"
    nyckel_konto = "sk-ant-api03-MCP-KONTO-HEMLIG-7788"
    miljo.adapter.nycklar.spara(konto_med, "anthropic", {"nyckel": nyckel_konto})
    adapter = miljo.adapter
    m.app.konto = adapter

    lev2 = Leverantor()
    rt = RapportTjanst(m.tjanst)
    r_ut = rt.skapa(
        projekt="demokvarteret",
        amne="samlad",
        korningar=["demo-vatten", "demo-ekologi"],
        fragor=["SK-01", "EK-08"],
        mottagare=[gardens_mottagare()],
        ai_stod=False,
    )
    from rapport.webbflode import pastaenden_for

    for kw in pastaenden_for(rt, r_ut):
        rt.lagg_till_pastaende(r_ut.rapport_id, forfattare="referensflode", av="mcp", **kw)

    # Konto utan nyckel -> säker fallback till mall (använder INTE lokal miljövariabel när konto.aktiv=True!)
    fb = kor_ai_resonemang(
        rt, r_ut.rapport_id, konto=adapter, konto_id=konto_utan, av="mcp", skicka=lev2
    )
    assert fb["status"] == "mall" and "nyckel" in (fb["orsak"] or "").lower()
    assert lev2.nycklar == []

    # Konto med krypterad nyckel -> låser upp rätt nyckel utan att läcka den
    ok_ai = kor_ai_resonemang(
        rt, r_ut.rapport_id, konto=adapter, konto_id=konto_med, av="mcp", skicka=lev2
    )
    assert ok_ai["status"] == "skrivet"
    assert nyckel_konto not in json.dumps(ok_ai)
    assert lev2.nycklar and all(k == nyckel_konto for k in lev2.nycklar)

    # MCP-anrop utan inloggad session när konto.aktiv=True -> ai_resonemang=True faller tillbaka till mall
    srv_aktiv = bygg_server(
        m.tjanst, logg=m.logg, miljo={"FLODEN_MCP_MODELL": "testmodell"}, ai_skicka=lev2
    )

    async def _kor_utan_session() -> Any:
        async with Client(srv_aktiv) as c:
            return await c.call_tool(
                "rapport_skapa",
                {
                    "amne": "samlad",
                    "amnen": ["skyfall", "ekologi"],
                    "fragor": ["SK-01", "EK-08"],
                    "mottagare": [gardens_mottagare()],
                    "ai_resonemang": True,
                },
            )

    res_ut = anyio.run(_kor_utan_session)
    assert not res_ut.is_error
    assert res_ut.structured_content["ai_resonemang"]["status"] == "mall"
    assert nyckel_konto not in json.dumps(res_ut.structured_content)


def test_mcp_samlad_ett_amne_bestallning_och_amnen_filtrering(
    demo: Demo, tmp_path: Path
) -> None:
    import shutil

    from floden_mcp.dataklass import Policy
    from floden_mcp.karna_api import FlodenTjanst
    from floden_mcp.korlogg import Korlogg
    from floden_mcp.server import bygg_server
    from tests.floden_mcp.test_mcp import REPO
    from webb.api import FlodenApiApp

    rot = tmp_path / "mcp_samlad_fixar"
    korn_mapp = rot / "korningar"
    shutil.copytree(demo.rot / "korningar", korn_mapp)

    # Skapa en verklig fleromradeskörning ('multi-sky-eko') genom att slå ihop demo-vatten + demo-ekologi
    multi_mapp = korn_mapp / "multi-sky-eko"
    shutil.copytree(korn_mapp / "demo-vatten", multi_mapp)
    for post in (korn_mapp / "demo-ekologi" / "resultat").iterdir():
        if post.is_dir() and not (multi_mapp / "resultat" / post.name).exists():
            shutil.copytree(post, multi_mapp / "resultat" / post.name)
    kj = json.loads((multi_mapp / "korning.json").read_text(encoding="utf-8"))
    kj["korning_id"] = "multi-sky-eko"
    kj["projekt_id"] = "demokvarteret"  # rapport_skapa kräver att körningen hör till projektet (R10)
    (multi_mapp / "korning.json").write_text(
        json.dumps(kj, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    sam_sky = json.loads((korn_mapp / "demo-vatten" / "resultat" / "sammanstallning.json").read_text(encoding="utf-8"))
    sam_eko = json.loads((korn_mapp / "demo-ekologi" / "resultat" / "sammanstallning.json").read_text(encoding="utf-8"))
    sam_multi = {
        **sam_sky,
        "jobb": [*sam_sky.get("jobb", []), *sam_eko.get("jobb", [])],
        "jamforelser": [*sam_sky.get("jamforelser", []), *sam_eko.get("jamforelser", [])],
    }
    (multi_mapp / "resultat" / "sammanstallning.json").write_text(
        json.dumps(sam_multi, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    m = Mcp(demo, rot)
    m.app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[demo.fragor],
        cachemapp=demo.rot / "cache",
        korningsmapp=korn_mapp,
        kartverktygsmapp=rot / "kartverktyg",
        datamappar=[rot / "data"],
        rapportmapp=rot / "rapporter",
    )
    m.app.fragor.demomapp = demo.varld
    m.tjanst = FlodenTjanst(m.app, rot=REPO, mcp_mapp=rot / "mcp")
    m.logg = Korlogg(rot / "mcp" / "korlogg.jsonl")
    m.server = bygg_server(m.tjanst, policy=Policy(), logg=m.logg, miljo={"FLODEN_MCP_MODELL": "testmodell"})

    b_sky = m.ok("bestallning_skapa", {"syfte": "Samlad 1-domän skyfall", "amnen": ["skyfall"]})
    b_eko = m.ok("bestallning_skapa", {"syfte": "Samlad 1-domän ekologi", "amnen": ["ekologi"]})

    # 1-domän samlad med matchande 1-domän beställning ska fungera
    r_1 = m.ok(
        "rapport_skapa",
        {
            "amne": "samlad",
            "amnen": ["skyfall"],
            "bestallning_id": b_sky["bestallning_id"],
            "mottagare": [gardens_mottagare()],
        },
    )
    assert r_1["amne"] == "samlad"
    assert r_1["aktiva_amnen"] == ["skyfall"]
    assert r_1["buller_sparrad"]["sparrad"] is False
    assert r_1["buller_sparrad"]["nord2000_konform"] is False
    assert all(f["id"].startswith("SK-") for f in r_1["fragor"])

    # Mismatchad 1-domän beställning (ekologi vs amnen=['skyfall']) ska nekas direkt
    fel = m.anropa(
        "rapport_skapa",
        {
            "amne": "samlad",
            "amnen": ["skyfall"],
            "bestallning_id": b_eko["bestallning_id"],
        },
    )
    assert fel.is_error and "Beställningen gäller" in fel.content[0].text

    # Explicit fleromradeskörning + amne='samlad' + amnen=['skyfall'] ska filtreras till enbart skyfall
    r_filt = m.ok(
        "rapport_skapa",
        {
            "amne": "samlad",
            "amnen": ["skyfall"],
            "korningar": ["multi-sky-eko"],
            "mottagare": [gardens_mottagare()],
        },
    )
    assert r_filt["amne"] == "samlad"
    assert r_filt["aktiva_amnen"] == ["skyfall"]
    assert all(met["losare"].startswith("vatten.") for met in r_filt["metoder"])
    assert all(f["id"].startswith("SK-") for f in r_filt["fragor"])
