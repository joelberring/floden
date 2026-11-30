# ruff: noqa: E501
"""AI-skriven löptext i Skapa rapport (K48): valet, behörigheten till nyckeln och att rapporten
skapas också när språkmodellen inte går att använda. Språkmodellen är en låtsasmodell bakom
samma HTTP-form som leverantören; inget test går ut på nätet."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pypdf
import pytest
from cryptography.fernet import Fernet

from konto.nycklar import NyckelForrad
from tests.demovarld.test_demo import Demo
from tests.konto.conftest import Miljo
from tests.rapport.test_resonemang import GRANSKARE, INLEDNING, SKRIBENT, Latsasmodell
from tests.webb.test_skapa_rapport import DEMO, Varld

NYCKEL = "sk-ant-api03-ANNAS-HEMLIGA-NYCKEL-wxyz"
KROPP = {"amne": "skyfall", "bestallning": {"syfte": "Sållning av skyfall för ett nytt hus"}, "ai_resonemang": True}


@pytest.fixture
def v(demo: Demo, miljo: Miljo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Varld:
    monkeypatch.setenv("FLODEN_AI_SKRIBENT", SKRIBENT)
    monkeypatch.setenv("FLODEN_AI_GRANSKARE", GRANSKARE)
    monkeypatch.delenv("FLODEN_AI_RESONEMANG", raising=False)
    miljo.adapter.nycklar = NyckelForrad(miljo.register, Fernet.generate_key().decode(), miljo.klocka)
    return Varld(demo, miljo, tmp_path)


class Leverantor:
    """Svarar som Anthropics Messages API, med låtsasmodellens text."""

    def __init__(self, status: int = 200) -> None:
        self.modell = Latsasmodell()
        self.status = status
        self.nycklar: list[str] = []

    def __call__(self, url: str, huvuden: Mapping[str, str], kropp: bytes, tidsgrans_s: float) -> tuple[int, bytes]:
        self.nycklar.append(huvuden["x-api-key"])
        if self.status != 200:
            return self.status, json.dumps({"type": "error", "error": {"type": "authentication_error", "message": "x"}}).encode()
        d = json.loads(kropp)
        svar = self.modell.fraga(
            modell=d["model"], system=d["system"], anvandare=d["messages"][0]["content"], max_tokens=d["max_tokens"]
        )
        return 200, json.dumps(
            {
                "model": d["model"],
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": svar.text}],
                "usage": {"input_tokens": 500, "output_tokens": 200},
            }
        ).encode()


def _spara_nyckel(v: Varld) -> str:
    """Anna sparar sin nyckel på kontosidan. Returnerar hennes konto-id."""
    h = {"Origin": "https://floden.test", **v.anna.csrf_headers()}
    status, _, _ = v.anna.anrop("PUT", "/konto/nycklar/anthropic", headers=h, kropp=json.dumps({"nyckel": NYCKEL}).encode())
    assert status == 200
    with v.miljo.register.db.lasning() as c:
        rader = c.execute("SELECT konto_id FROM konto_nyckel WHERE typ = 'anthropic'").fetchall()
    assert len(rader) == 1
    return str(rader[0]["konto_id"])


def test_utan_nyckel_gar_valet_inte_att_gora(v: Varld) -> None:
    s, d = v.json(v.anna, "GET", f"/api/projekt/{DEMO}/rapporter")
    assert s == 200 and d["ai"]["tillganglig"] is False
    assert "Spara en API-nyckel" in d["ai"]["forklaring"] and d["ai"]["leverantor"] == "anthropic"
    s, d = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", KROPP)
    assert s == 409 and "nyckel" in d["fel"]
    s, d = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", {**KROPP, "ai_resonemang": "ja"})
    assert s == 400 and "true eller false" in d["fel"]


def test_avstangt_pa_servern(v: Varld, monkeypatch: pytest.MonkeyPatch) -> None:
    _spara_nyckel(v)
    monkeypatch.setenv("FLODEN_AI_RESONEMANG", "0")
    s, d = v.json(v.anna, "GET", f"/api/projekt/{DEMO}/rapporter")
    assert d["ai"]["tillganglig"] is False and "avstängd" in d["ai"]["forklaring"]
    assert v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", KROPP)[0] == 409


def test_med_egen_nyckel_skrivs_loptexten_och_nyckeln_stannar_pa_servern(v: Varld) -> None:
    konto_id = _spara_nyckel(v)
    lev = Leverantor()
    v.app.rapportjobb.ai_skicka = lev
    s, d = v.json(v.anna, "GET", f"/api/projekt/{DEMO}/rapporter")
    assert d["ai"] == {"tillganglig": True, "leverantor": "anthropic", "skribent": SKRIBENT, "granskare": GRANSKARE, "forklaring": None}
    # nyckeln är Annas: Bo får inte använda den
    s, d = v.json(v.bo, "GET", f"/api/projekt/{DEMO}/rapporter")
    assert d["ai"]["tillganglig"] is False
    assert v.json(v.bo, "POST", f"/api/projekt/{DEMO}/rapporter", KROPP)[0] == 409
    assert lev.nycklar == []

    s, d = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", KROPP)
    assert s == 202 and d["steg_totalt"] == 5 and d["ai"]["status"] == "vantar"
    jobbfil = v.app.rapportjobb.mapp / f"{d['jobb_id']}.json"
    slut = v.vanta(v.anna, d)
    assert slut["status"] == "klar" and slut["kontroll"]["exporterad"], slut
    ai = slut["ai"]
    assert ai["status"] == "skrivet" and "resultat" in ai["kapitel"] and ai["skribent"] == SKRIBENT
    assert ai["tokens"]["in"] > 0 and ai["orsak"] is None
    assert set(lev.nycklar) == {NYCKEL}

    # varken nyckeln eller kontot står i jobbfilen, svaret eller rapporten
    rapportfil = v.app.rapportjobb.rt.arkiv.rapportmapp(slut["rapport_id"]) / "rapport.json"
    for text in (jobbfil.read_text(encoding="utf-8"), json.dumps(slut), rapportfil.read_text(encoding="utf-8")):
        assert NYCKEL not in text and konto_id not in text
    r = json.loads(rapportfil.read_text(encoding="utf-8"))
    assert r["resonemang"]["skribent"] == SKRIBENT and "resonemang_skrivet" in [h["handelse"] for h in r["handelser"]]

    status, _, pdf = v.http(v.anna, "GET", slut["lankar"]["pdf"])
    assert status == 200
    import io

    text = " ".join(" ".join((p.extract_text() or "") for p in pypdf.PdfReader(io.BytesIO(pdf)).pages).split())
    assert INLEDNING in text and "inte av en människa" in text


def test_fel_fran_leverantoren_ger_rapport_med_fasta_formuleringar(v: Varld) -> None:
    _spara_nyckel(v)
    v.app.rapportjobb.ai_skicka = Leverantor(status=401)
    s, d = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", KROPP)
    assert s == 202
    slut = v.vanta(v.anna, d)
    assert slut["status"] == "klar" and slut["kontroll"]["exporterad"], slut
    assert slut["ai"]["status"] == "mall" and "nyckeln godtogs inte" in slut["ai"]["orsak"]
    assert NYCKEL not in json.dumps(slut)
    rapportfil = v.app.rapportjobb.rt.arkiv.rapportmapp(slut["rapport_id"]) / "rapport.json"
    assert "resonemang" not in json.loads(rapportfil.read_text(encoding="utf-8"))


def test_utan_valet_ar_allt_som_forut(v: Varld) -> None:
    _spara_nyckel(v)
    lev = Leverantor()
    v.app.rapportjobb.ai_skicka = lev
    s, d = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", {k: x for k, x in KROPP.items() if k != "ai_resonemang"})
    assert s == 202 and d["steg_totalt"] == 4 and d["ai"] is None
    slut = v.vanta(v.anna, d)
    assert slut["status"] == "klar" and slut["ai"] is None and lev.nycklar == []


def test_dygnstaket_stoppar_nasta_rapport(v: Varld, monkeypatch: pytest.MonkeyPatch) -> None:
    _spara_nyckel(v)
    monkeypatch.setenv("FLODEN_AI_MAX_TOKEN_PER_DAG", "10000")
    lev = Leverantor()
    v.app.rapportjobb.ai_skicka = lev
    for _ in range(4):
        antal = len(lev.nycklar)
        slut = v.vanta(v.anna, v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", KROPP)[1])
        assert slut["status"] == "klar" and slut["kontroll"]["exporterad"]
        if slut["ai"]["status"] == "mall" and "dygnets tak" in (slut["ai"]["orsak"] or ""):
            assert len(lev.nycklar) == antal  # inget anrop gjordes
            break
    else:
        raise AssertionError("dygnstaket slog aldrig till")
    assert antal > 0


def test_ovantat_fel_i_skriv_resonemang_faller_tillbaka_till_mall_utan_nyckellackage(
    v: Varld, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rapport.pastaende import PastaendeFel

    _spara_nyckel(v)
    v.app.rapportjobb.ai_skicka = Leverantor()

    def kasta_pastaende(*args: object, **kwargs: object) -> object:
        raise PastaendeFel(f"felaktigt påstående med {NYCKEL} och Bearer hemligtoken")

    monkeypatch.setattr(v.app.rapportjobb.rt, "skriv_resonemang", kasta_pastaende)
    s, d = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", KROPP)
    assert s == 202
    slut = v.vanta(v.anna, d)
    assert slut["status"] == "klar" and slut["kontroll"]["exporterad"], slut
    assert slut["ai"]["status"] == "mall"
    assert NYCKEL not in json.dumps(slut)
    assert "hemligtoken" not in json.dumps(slut)

    def kasta_ovantat(*args: object, **kwargs: object) -> object:
        raise RuntimeError(f"trasig intern kod {NYCKEL}")

    monkeypatch.setattr(v.app.rapportjobb.rt, "skriv_resonemang", kasta_ovantat)
    s2, d2 = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", KROPP)
    assert s2 == 202
    slut2 = v.vanta(v.anna, d2)
    assert slut2["status"] == "klar" and slut2["kontroll"]["exporterad"], slut2
    assert slut2["ai"]["status"] == "mall"
    assert NYCKEL not in json.dumps(slut2)


def test_avvisade_och_fel_fran_skriv_resonemang_rensas_fran_hemligheter(
    v: Varld, monkeypatch: pytest.MonkeyPatch
) -> None:
    egen_nyckel = "egen-hemlig-nyckel-utan-sk-ant-prefix-9988"
    h = {"Origin": "https://floden.test", **v.anna.csrf_headers()}
    st, _, _ = v.anna.anrop(
        "PUT",
        "/konto/nycklar/anthropic",
        headers=h,
        kropp=json.dumps({"nyckel": egen_nyckel}).encode(),
    )
    assert st == 200
    v.app.rapportjobb.ai_skicka = Leverantor()

    def returnera_avvisad(*args: object, **kwargs: object) -> dict[str, object]:
        return {
            "status": "mall",
            "kapitel": [],
            "avvisade": {"resultat": f"fel med {egen_nyckel} och Bearer abc_secret_token"},
            "fel": [f"fel med {egen_nyckel} och Bearer abc_secret_token"],
            "skribent": SKRIBENT,
            "granskare": GRANSKARE,
            "tokens": {"in": 10, "ut": 5},
        }

    monkeypatch.setattr(v.app.rapportjobb.rt, "skriv_resonemang", returnera_avvisad)
    s, d = v.json(v.anna, "POST", f"/api/projekt/{DEMO}/rapporter", KROPP)
    assert s == 202
    slut = v.vanta(v.anna, d)
    assert slut["status"] == "klar" and slut["kontroll"]["exporterad"], slut
    assert slut["ai"]["status"] == "mall"
    hela = json.dumps(slut)
    assert egen_nyckel not in hela
    assert "abc_secret_token" not in hela
    assert "resultat" in slut["ai"]["avvisade"]
    assert slut["ai"]["orsak"] is not None


def test_samlad_ai_resonemang_och_export_via_webb(v: Varld) -> None:
    _spara_nyckel(v)
    lev = Leverantor()
    v.app.rapportjobb.ai_skicka = lev
    s, d = v.json(
        v.anna,
        "POST",
        f"/api/projekt/{DEMO}/rapporter",
        {
            "amne": "samlad",
            "amnen": ["skyfall", "ekologi", "luft"],
            "fragor": ["SK-01", "SK-06", "EK-08", "LU-01"],
            "bestallning": {"syfte": "Samlad AI-sållning av skyfall, ekologi och luft"},
            "ai_resonemang": True,
        },
    )
    assert s == 202, d
    slut = v.vanta(v.anna, d)
    assert slut["status"] == "klar", slut
    assert slut["kontroll"]["exporterad"] is True, slut
    assert slut["ai"]["status"] == "skrivet", slut["ai"]
    assert {"sammanfattning", "analys", "diskussion"}.issubset(set(slut["ai"]["kapitel"]))
    assert NYCKEL not in json.dumps(slut)
    assert lev.nycklar and all(k == NYCKEL for k in lev.nycklar)

    st_pdf, _, pdf_bytes = v.http(v.anna, "GET", slut["lankar"]["pdf"])
    assert st_pdf == 200 and pdf_bytes.startswith(b"%PDF")
    pdf_txt = "".join((p.extract_text() or "") for p in pypdf.PdfReader(__import__("io").BytesIO(pdf_bytes)).pages)
    assert INLEDNING in pdf_txt or "NORD2000_KONFORM" in pdf_txt
