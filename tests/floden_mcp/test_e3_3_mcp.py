# ruff: noqa: E501
"""Paket 3.3 i åtgärdsplanen (kodgenomlysningen 2026-12-03, granskning 05): MCP-servern.

R3: scenarioexemplet i `bestallning_skapa` går att köra som det står för ett ritat förslag.
R4: `rapport_skapa` med auto-påståenden fungerar i demokvarteret utan egen mottagare.
R7: `rapport_hamta` ger ett svar av hanterbar storlek, med sidor och utdrag.
R8: ett fel av oväntad typ ger feltext (typ och text, utan sökvägar), inte bara "Error executing tool X".
R10: `rapport_skapa` nekar körningar som inte hör till rapportens projekt.
R16 (del): `vanta` tar både `korning_ids` och `korning_id`.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator
from typing import Any

import anyio
import pytest
from mcp import Client

from demovarld.demo import LITEN
from demovarld.varld import nytt_hus_polygon
from floden_mcp import server as server_mod
from floden_mcp.server import bygg_server
from rapport.referensflode import gardens_mottagare
from tests.demovarld.test_demo import Demo
from tests.floden_mcp.test_mcp import Mcp


@pytest.fixture(scope="module")
def mcp(demo: Demo, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Mcp]:
    rot = tmp_path_factory.mktemp("mcp_e3_3")
    m = Mcp(demo, rot)
    m.app.rapportmapp = rot / "rapporter"
    m.server = bygg_server(m.tjanst, logg=m.logg, miljo={"FLODEN_MCP_MODELL": "testmodell"})
    yield m


def _verktyg(mcp: Mcp, namn: str) -> Any:
    async def _k() -> Any:
        async with Client(mcp.server) as c:
            return await c.list_tools()

    return next(t for t in anyio.run(_k).tools if t.name == namn)


# ------------------------------------------------------------------ R4 (R16): vanta tar båda namnen


def test_vanta_tar_korning_id_och_korning_ids(mcp: Mcp) -> None:
    gammal = mcp.ok("vanta", {"korning_ids": ["demo-vatten"], "tidsgrans_s": 0})
    assert gammal["alla_klara"] and [k["korning_id"] for k in gammal["korningar"]] == ["demo-vatten"]
    ny = mcp.ok("vanta", {"korning_id": "demo-vatten", "tidsgrans_s": 0})
    assert ny["alla_klara"] and [k["korning_id"] for k in ny["korningar"]] == ["demo-vatten"]
    # Båda: unionen, utan dubbletter, i ordning.
    bada = mcp.ok("vanta", {"korning_id": "demo-dagsljus", "korning_ids": ["demo-vatten", "demo-dagsljus"], "tidsgrans_s": 0})
    assert [k["korning_id"] for k in bada["korningar"]] == ["demo-vatten", "demo-dagsljus"]
    # Inget av dem: tydligt fel, som förut för en tom lista.
    for arg in ({}, {"korning_ids": []}):
        r = mcp.anropa("vanta", arg)
        assert r.is_error and "korning_id" in r.content[0].text, r.content[0].text
    schema = _verktyg(mcp, "vanta").input_schema
    assert {"korning_ids", "korning_id", "tidsgrans_s"} <= set(schema["properties"])


# ------------------------------------------------------------------ R8: feltexten följer med


_HEMLIGT = (
    "/srv/min katalog/data/x.json",
    "C:\\Users\\anna\\Dokument\\x.json",
    "./hemlig.txt",
    "floden_pat_AbCdEf1234567890xyz",
    "tok_9f8e7d6c5b4a",
    "projekt-hemligt-q",
)


@pytest.mark.parametrize(
    "fel",
    [
        OSError(2, "Filen saknas", "/srv/min katalog/data/x.json"),
        RuntimeError(
            "kunde inte läsa /srv/min katalog/data/x.json, C:\\Users\\anna\\Dokument\\x.json och "
            "./hemlig.txt med token=floden_pat_AbCdEf1234567890xyz i projekt-hemligt-q"
        ),
        KeyError(
            "SELECT * FROM t WHERE token='tok_9f8e7d6c5b4a' AND projekt='projekt-hemligt-q' "
            "/srv/min katalog/data/x.json"
        ),
    ],
    ids=["OSError", "RuntimeError", "KeyError"],
)
def test_ovantat_fel_ger_typ_och_referens_men_aldrig_undantagets_text(
    demo: Demo, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, fel: Exception
) -> None:
    m = Mcp(demo, tmp_path / "r8")

    def _krasch(*_a: Any, **_k: Any) -> Any:
        raise fel

    monkeypatch.setattr(m.tjanst, "vanta", _krasch)
    m.server = bygg_server(m.tjanst, logg=m.logg, miljo={})
    with caplog.at_level("ERROR", logger="floden_mcp.server"):
        r = m.anropa("vanta", {"korning_ids": ["demo-vatten"], "tidsgrans_s": 0})
    assert r.is_error
    text = r.content[0].text
    assert type(fel).__name__ in text and "[floden]ovantat_fel" in text, text
    ref = re.search(r"felreferens ([0-9a-f]{12})", text)
    assert ref is not None, text
    logg_fil = (tmp_path / "r8" / "mcp" / "korlogg.jsonl").read_text(encoding="utf-8")
    for bit in (*_HEMLIGT, "katalog", "Dokument", "Filen saknas", "SELECT"):
        assert bit not in text, (bit, text)
        assert bit not in logg_fil, (bit, logg_fil)
    rad = m.logg.las(verktyg="vanta")[-1]
    assert rad["utfall"] == "fel" and ref.group(1) in str(rad.get("fel"))
    # Serverns egen logg har texten och stackspåret, med samma referens.
    poster = [p for p in caplog.records if ref.group(1) in p.getMessage()]
    assert poster and poster[0].exc_info is not None


# ------------------------------------------------------------------ R4: auto-påståenden i demon


def test_auto_pastaenden_i_demokvarteret_utan_egen_mottagare(mcp: Mcp) -> None:
    r = mcp.anropa("rapport_skapa", {"korningar": ["demo-vatten"], "auto_pastaenden": True})
    assert not r.is_error, r.content[0].text
    d = dict(r.structured_content)
    h = mcp.ok("rapport_hamta", {"rapport_id": d["rapport_id"]})
    assert h["pastaenden"], "auto-påståendena saknas"
    assert "garden" in {mt["namn"] for mt in h["mottagare"]}


# ------------------------------------------------------------------ R10: körningarna hör till projektet


def test_rapport_skapa_nekar_korning_fran_annat_projekt(
    mcp: Mcp, monkeypatch: pytest.MonkeyPatch
) -> None:
    fore = len(mcp.ok("rapport_hamta")["rapporter"])
    original = mcp.app.projekt_for_korning
    monkeypatch.setattr(
        mcp.app,
        "projekt_for_korning",
        lambda kid: "projekt-q" if kid == "demo-vatten" else original(kid),
    )
    r = mcp.anropa("rapport_skapa", {"korningar": ["demo-vatten"]})
    assert r.is_error, "körning från annat projekt godtogs"
    text = r.content[0].text
    assert "demo-vatten" in text and "hör inte till projektet 'demokvarteret'" in text, text
    assert len(mcp.ok("rapport_hamta")["rapporter"]) == fore  # ingen halv rapport sparad
    # En körning utan projekt (testsviten, äldre körningar) nekas, som i webben.
    monkeypatch.setattr(mcp.app, "projekt_for_korning", lambda kid: None)
    r = mcp.anropa("rapport_skapa", {"korningar": ["demo-vatten"]})
    assert r.is_error and "hör inte till projektet 'demokvarteret'" in r.content[0].text, r.content[0].text
    monkeypatch.setattr(mcp.app, "projekt_for_korning", original)
    # En demokörning (påhittade tal) går inte in i ett annat projekts rapport. Projektet klassas som öppet
    # så att datapolicyn släpper fram anropet till verktyget.
    from floden_mcp.dataklass import STANDARD_PROJEKTKLASSER, DataKlass, Policy

    policy = Policy(projektklasser={**STANDARD_PROJEKTKLASSER, "projekt-q": DataKlass.OPPET})
    monkeypatch.setattr(mcp, "server", bygg_server(mcp.tjanst, policy=policy, logg=mcp.logg, miljo={}))
    r = mcp.anropa("rapport_skapa", {"projekt": "projekt-q", "korningar": ["demo-vatten"]})
    assert r.is_error and "hör inte till projektet 'projekt-q'" in r.content[0].text, r.content[0].text
    assert len(mcp.ok("rapport_hamta")["rapporter"]) == fore
    # Projektets egen (demo-)körning går som förut.
    assert mcp.ok("rapport_skapa", {"korningar": ["demo-vatten"]})["rapport_id"]


# ------------------------------------------------------------------ R7: rapport_hamta i hanterbar storlek


def _storlek(d: Any) -> int:
    return len(json.dumps(d, ensure_ascii=False))


def test_rapport_hamta_delar_upp_stora_rapporter(
    mcp: Mcp, monkeypatch: pytest.MonkeyPatch
) -> None:
    rid = mcp.ok(
        "rapport_skapa",
        {"korningar": ["demo-vatten"], "mottagare": [gardens_mottagare()], "auto_pastaenden": True},
    )["rapport_id"]
    hel = mcp.ok("rapport_hamta", {"rapport_id": rid})
    assert "sidindelning" not in hel  # en liten rapport kommer hel, som förut
    n_p = len(hel["pastaenden"])
    assert n_p > 5

    grans = 12_000
    monkeypatch.setattr(server_mod, "RAPPORT_HAMTA_MAX_TECKEN", grans)
    kort = mcp.ok("rapport_hamta", {"rapport_id": rid})
    assert set(hel) <= set(kort), set(hel) - set(kort)  # alla fält finns kvar
    assert _storlek(kort) <= grans, _storlek(kort)
    si = kort["sidindelning"]
    assert si["delad"] is True and si["pastaenden"]["totalt"] == n_p
    assert 0 < len(kort["pastaenden"]) < n_p
    assert kort["pastaenden"] == hel["pastaenden"][: len(kort["pastaenden"])]
    assert "avsnitt" in si["hamta_mer"]

    # Sida för sida ger hela listan, oförändrad (inga tal ändras).
    per = 4
    sidor: list[dict[str, Any]] = []
    sida = 1
    while True:
        s = mcp.ok("rapport_hamta", {"rapport_id": rid, "avsnitt": "pastaenden", "sida": sida, "per_sida": per})
        assert s["rapport_id"] == rid and s["avsnitt"] == "pastaenden"
        sidor.extend(s["pastaenden"])
        if sida >= s["sidindelning"]["pastaenden"]["sidor"]:
            break
        sida += 1
    assert sidor == hel["pastaenden"]

    # Utdrag per fråga.
    fid = hel["pastaenden"][0]["fraga_id"]
    f = mcp.ok("rapport_hamta", {"rapport_id": rid, "fraga_id": fid})
    assert f["pastaenden"] and all(p["fraga_id"] == fid for p in f["pastaenden"])
    assert f["pastaenden"] == [p for p in hel["pastaenden"] if p["fraga_id"] == fid][: len(f["pastaenden"])]

    # Ett avsnitt som inte är en lista kommer helt.
    k = mcp.ok("rapport_hamta", {"rapport_id": rid, "avsnitt": "katalog"})
    assert k["katalog"] == hel["katalog"]

    # Okänt avsnitt: tydligt fel med giltiga namn.
    e = mcp.anropa("rapport_hamta", {"rapport_id": rid, "avsnitt": "finns_inte"})
    assert e.is_error and "pastaenden" in e.content[0].text

    schema = _verktyg(mcp, "rapport_hamta").input_schema
    assert {"rapport_id", "avsnitt", "fraga_id", "sida", "per_sida"} <= set(schema["properties"])


# ------------------------------------------------------------------ R3: scenarioexemplet går att köra


def _exempel_scenario(mcp: Mcp) -> dict[str, Any]:
    beskr = _verktyg(mcp, "bestallning_skapa").input_schema["properties"]["scenario"]["description"]
    m = re.search(r"\{'fore'[^}]*\}", beskr)
    assert m is not None, beskr
    return dict(ast.literal_eval(m.group(0)))


def test_scenarioexemplet_gar_att_kora_for_ett_ritat_forslag(mcp: Mcp) -> None:
    exempel = _exempel_scenario(mcp)
    ring = [[e, n] for e, n in nytt_hus_polygon(LITEN.varld())]
    # Samma hus som demons (18 m): kärnans cache gör körningen snabb.
    sc = mcp.ok("scenario_skapa", {"namn": "r3 hus", "hus": [{"id": "nytt_hus", "polygon": ring, "hojd_m": 18.0}]})
    assert sc["sparat"]
    kor = mcp.ok("kor", {"scenario": sc["scenario"], "analyser": ["vatten.skyfall"]})
    ids = [k["korning_id"] for k in kor["korningar"]]
    assert mcp.ok("vanta", {"korning_ids": ids, "tidsgrans_s": 600})["alla_klara"]
    best = mcp.ok("bestallning_skapa", {"syfte": "Pröva exemplet", "amnen": ["skyfall"], "scenario": exempel})
    r = mcp.anropa("rapport_skapa", {"korningar": ids, "bestallning_id": best["bestallning_id"]})
    assert not r.is_error, r.content[0].text


def test_rapport_utdrag_for_en_rapport_i_serverns_storlek() -> None:
    """Syntetiskt svar i storleken från servern (ca 230 000 tecken): det delade svaret ryms, och varje
    fält finns kvar."""
    d: dict[str, Any] = {
        "rapport_id": "r-000000000000",
        "pastaenden": [{"pastaende_id": f"p-{i:03d}", "fraga_id": f"SK-{i % 15:02d}", "text": "x" * 2500} for i in range(60)],
        "handelser": [{"tid": "t", "handelse": "påstående tillagt", "detalj": "y" * 200} for i in range(200)],
        "resonemang": {"kapitel": {"analys": [{"text": "z" * 30_000}]}, "version": 1},
        "katalog": {"fragor": {f"SK-{i:02d}": {"fraga": "f" * 400} for i in range(60)}},
        "sammanfattning": {"antal": 60},
        "amne": "samlad",
    }
    assert _storlek(d) > 200_000
    ut = server_mod._rapport_utdrag(d, None, None, None, None)  # noqa: SLF001
    assert _storlek(ut) <= server_mod.RAPPORT_HAMTA_MAX_TECKEN
    assert set(d) <= set(ut)
    assert ut["pastaenden"] == d["pastaenden"][: len(ut["pastaenden"])] and ut["pastaenden"]
    assert "resonemang" in ut["sidindelning"]["kortade"]
    hel = server_mod._rapport_utdrag(d, "resonemang", None, None, None)  # noqa: SLF001
    assert hel["resonemang"] == d["resonemang"]


# ------------------------------------------------------------------ R4: halv rapport märks och exporteras inte


def test_auto_pastaenden_forkontroll_lagger_inte_till_nagot(mcp: Mcp, monkeypatch: pytest.MonkeyPatch) -> None:
    import rapport.webbflode as wf

    original = wf.pastaenden_for

    def _med_okand_mottagare(rt: Any, r: Any) -> list[Any]:
        kws = [dict(k) for k in original(rt, r)]
        kws[-1]["mottagare"] = "finns_ej"
        return kws

    monkeypatch.setattr(wf, "pastaenden_for", _med_okand_mottagare)
    r = mcp.anropa("rapport_skapa", {"korningar": ["demo-vatten"], "auto_pastaenden": True})
    assert r.is_error
    text = r.content[0].text
    rid = re.search(r"Rapporten (r-[0-9a-f]{12})", text)
    assert rid is not None and "OFULLSTÄNDIG" in text and "finns_ej" in text, text
    assert "Inget påstående lades till" in text and "Exportkontrollen stoppar" in text, text
    assert mcp.ok("rapport_hamta", {"rapport_id": rid.group(1)})["pastaenden"] == []
    e = mcp.anropa("rapport_exportera", {"rapport_id": rid.group(1), "format": "pdf"})
    assert e.is_error and "export_stoppad" in e.content[0].text, e.content[0].text


def test_auto_pastaenden_som_faller_halvvags_marks_och_exporteras_inte(
    mcp: Mcp, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rapport.pastaende import PastaendeFel
    from rapport.skissrapport import RapportTjanst

    original = RapportTjanst.lagg_till_pastaende
    antal = {"n": 0}

    def _faller_pa_tredje(self: Any, *a: Any, **k: Any) -> Any:
        antal["n"] += 1
        if antal["n"] == 3:
            raise PastaendeFel("påhittat fel i tredje påståendet")
        return original(self, *a, **k)

    monkeypatch.setattr(RapportTjanst, "lagg_till_pastaende", _faller_pa_tredje)
    r = mcp.anropa("rapport_skapa", {"korningar": ["demo-vatten"], "auto_pastaenden": True})
    monkeypatch.setattr(RapportTjanst, "lagg_till_pastaende", original)
    assert r.is_error
    text = r.content[0].text
    rid = re.search(r"Rapporten (r-[0-9a-f]{12})", text)
    assert rid is not None and "OFULLSTÄNDIG" in text and "2 av" in text, text
    assert "Exportkontrollen stoppar" in text, text
    assert len(mcp.ok("rapport_hamta", {"rapport_id": rid.group(1)})["pastaenden"]) == 2
    e = mcp.anropa("rapport_exportera", {"rapport_id": rid.group(1), "format": "pdf"})
    assert e.is_error and "export_stoppad" in e.content[0].text, e.content[0].text


def _stor_rapport() -> dict[str, Any]:
    return {
        "rapport_id": "r-000000000000",
        "pastaenden": [{"pastaende_id": f"p-{i:03d}", "fraga_id": f"SK-{i % 15:02d}", "text": "x" * 2500} for i in range(60)],
        "handelser": [{"tid": "t", "handelse": "påstående tillagt", "detalj": "y" * 200} for i in range(200)],
        "resonemang": {"version": 1, "kapitel": {f"k{i}": [{"text": "z" * 12_000}] for i in range(4)}},
        "katalog": {"fil": "f.toml", "fragor": {f"SK-{i:02d}": {"fraga": "f" * 1500} for i in range(60)}},
        "kontroll": {"godkand": False, "tid": "2026-12-05T10:00:00+00:00", "punkter": [{"id": i, "fel": ["e" * 300]} for i in range(40)]},
        "granskning": {"anmarkningar": ["g" * 9000]},
        "sammanfattning": {"antal": 60},
        "amne": "samlad",
    }


def test_kortade_falt_har_uttrycklig_markor_och_kontrollens_status(monkeypatch: pytest.MonkeyPatch) -> None:
    d = _stor_rapport()
    monkeypatch.setattr(server_mod, "RAPPORT_HAMTA_MAX_TECKEN", 20_000)
    ut = server_mod._rapport_utdrag(d, None, None, None, None)  # noqa: SLF001
    assert _storlek(ut) <= server_mod.RAPPORT_HAMTA_MAX_TECKEN
    si = ut["sidindelning"]
    assert si["kortade"], si
    for falt in si["kortade"]:
        assert ut[falt]["_kortad"] is True and ut[falt]["hamta_med"] == {"avsnitt": falt}, (falt, ut[falt])
    # Inget fält är tomt i stället för kortat.
    for falt, v in ut.items():
        assert v not in ({}, [], ""), falt
    assert "kontroll" in si["kortade"], si
    assert ut["kontroll"]["godkand"] is False and ut["kontroll"]["tid"] == d["kontroll"]["tid"]
    assert "over_grans" not in si


def test_objekt_delas_over_nycklar_och_over_grans_sags_uttryckligen(monkeypatch: pytest.MonkeyPatch) -> None:
    d = _stor_rapport()
    monkeypatch.setattr(server_mod, "RAPPORT_HAMTA_MAX_TECKEN", 20_000)
    # katalog.fragor: 60 nycklar, sida för sida, alla ryms och tillsammans blir det originalet.
    hopsatt: dict[str, Any] = {}
    sida = 1
    while True:
        s = server_mod._rapport_utdrag(d, "katalog.fragor", None, sida, 5)  # noqa: SLF001
        assert _storlek(s) <= 20_000 and "over_grans" not in s["sidindelning"]
        info = s["sidindelning"]["katalog.fragor"]
        assert info["delat_over"] == "nycklar" and len(info["nycklar"]) == 60
        hopsatt.update(s["katalog.fragor"])
        if sida >= info["sidor"]:
            break
        sida += 1
    assert hopsatt == d["katalog"]["fragor"] and list(hopsatt) == list(d["katalog"]["fragor"])
    # Utan per_sida minskas sidan tills den ryms.
    s = server_mod._rapport_utdrag(d, "resonemang.kapitel", None, None, None)  # noqa: SLF001
    assert _storlek(s) <= 20_000 and s["resonemang.kapitel"]
    # En enskild post större än gränsen: sägs uttryckligen.
    monkeypatch.setattr(server_mod, "RAPPORT_HAMTA_MAX_TECKEN", 8_000)
    s = server_mod._rapport_utdrag(d, "resonemang.kapitel", None, None, None)  # noqa: SLF001
    assert s["sidindelning"]["over_grans"] is True and s["sidindelning"]["svar_tecken"] > 8_000
    assert s["resonemang.kapitel"] == {"k0": d["resonemang"]["kapitel"]["k0"]}
    with pytest.raises(ValueError, match="Nycklar"):
        server_mod._rapport_utdrag(d, "katalog.finns_inte", None, None, None)  # noqa: SLF001
    with pytest.raises(ValueError, match="avsnitt"):
        server_mod._rapport_utdrag(d, None, None, 2, None)  # noqa: SLF001
