# ruff: noqa: E501
"""Tester för M2.3: samlad flerområdesrapport (`amne="samlad"`), hård bullerspärr, AI-resonemang och PDF/DOCX-export."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from buller.losare_k21 import NORD2000_KONFORM, RAPPORT_SPARRAD
from rapport.bestallning import BestallningFel
from rapport.korningsval import korningar_for_samlad
from rapport.referensflode import gardens_mottagare
from rapport.referensflode_ekologi import kontekst_fran_rapport as ekologi_kontekst
from rapport.referensflode_ekologi import pastaenden as ekologi_pastaenden
from rapport.samlad import (
    aktiva_amnen,
    auto_korning_for_belagg,
    buller_sparr_info,
    korning_for_amne,
)
from rapport.skissexport import skriv_pdf, skriv_word
from rapport.skisskontroll import _bullertext, kontrollera_skissrapport
from rapport.skissmall import Dokument, Figur, Marginaltal, Nyckeltal, Utseende
from rapport.skissrapport import RapportFel
from rapport.webbflode import pastaenden_for
from tests.demovarld.test_demo import Demo
from tests.rapport.test_resonemang import GRANSKARE, SKRIBENT, Latsasmodell
from tests.rapport.test_skissrapport import Miljo, _norm, _text_docx, _text_pdf


@pytest.fixture(scope="module")
def m(demo: Demo, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Miljo]:
    yield Miljo(demo, tmp_path_factory.mktemp("samlad_rapport"))


def test_buller_ar_hart_sparrat_i_bestallning_och_skissrapport(m: Miljo) -> None:
    assert NORD2000_KONFORM is False
    assert RAPPORT_SPARRAD is True
    sparr = buller_sparr_info()
    assert sparr["sparrad"] is True
    assert sparr["nord2000_konform"] is False
    assert sparr["rapport_sparrad"] is True

    for amnen in (["buller"], ["buller.nord2000"], ["skyfall", "buller"]):
        with pytest.raises(BestallningFel, match=r"(Nord2000|NORD2000_KONFORM)"):
            m.rt.bestallning_skapa(
                syfte="Bullerprov",
                amnen=amnen,
                projekt="demokvarteret",
                skede="skiss",
                mottagare_roll="planhandlaggare",
            )

    with pytest.raises(RapportFel, match=r"(ingen skissrapport|Nord2000|NORD2000_KONFORM)"):
        m.rt.skapa(
            projekt="demokvarteret",
            amne="buller",
            korningar=["demo-vatten"],
            ai_stod=False,
        )


def test_samlad_rapport_alla_domaner_kontroll_och_export_pdf_docx(m: Miljo) -> None:
    valda = korningar_for_samlad(m.rt, "demokvarteret")
    assert set(valda) == {"skyfall", "dagsljus", "ekologi", "luft"}
    kids = [str(v["korning_id"]) for v in valda.values()]

    best = m.rt.bestallning_skapa(
        syfte="Samlad skissbedömning av skyfall, dagsljus/sol, ekologi och luft",
        amnen=["skyfall", "dagsljus", "sol", "ekologi", "luft"],
        projekt="demokvarteret",
        skede="skiss",
        mottagare_roll="planhandlaggare",
    )
    assert best.rapportamne == "samlad"

    r = m.rt.skapa(
        projekt="demokvarteret",
        amne="samlad",
        bestallning=best.bestallning_id,
        korningar=kids,
        mottagare=[gardens_mottagare()],
        ai_stod=False,
        av="test",
    )
    assert aktiva_amnen(r) == ("skyfall", "dagsljus", "ekologi", "luft")
    assert korning_for_amne(r, "skyfall") is not None
    assert korning_for_amne(r, "ekologi") is not None
    assert korning_for_amne(r, "luft") is not None

    # Kontrollera entydig auto-upplösning av korning_id för domänspecifikt belägg
    assert auto_korning_for_belagg(r, "ekonatverk.ekologi.bas.e30.storsta_komponent_ha") == "demo-ekologi"
    assert auto_korning_for_belagg(r, "matvarde.mkn_fore.bas.over_dygnsnorm_max_dagar") == "demo-luft"
    assert auto_korning_for_belagg(r, "matvarde.luft_fore.bas.over_dygnsnorm_max_dagar") == "demo-luft"

    for kw in pastaenden_for(m.rt, r):
        m.rt.lagg_till_pastaende(r.rapport_id, forfattare="referensflode", av="test", **kw)

    kontroll = m.rt.kontrollera(r.rapport_id, av="test")
    assert kontroll["godkand"], kontroll

    pdf_fil = Path(m.rt.exportera(r.rapport_id, "pdf", av="test"))
    docx_fil = Path(m.rt.exportera(r.rapport_id, "word", av="test"))
    assert pdf_fil.is_file() and docx_fil.is_file()
    exp_mapp = m.rt.arkiv.rapportmapp(r.rapport_id) / "export"
    assert (exp_mapp / f"{r.rapport_id}_bilaga.pdf").is_file()
    assert (exp_mapp / f"{r.rapport_id}_bilaga.docx").is_file()

    pdf_txt = _norm("\n".join(_text_pdf(pdf_fil)[1]))
    docx_txt = _norm(_text_docx(docx_fil))
    for text in (pdf_txt, docx_txt):
        assert "Samlad rapport" in text or "samlad" in text.lower()
        assert "skyfall" in text.lower()
        assert "dagsljus" in text.lower()
        assert "ekologi" in text.lower()
        assert "luft" in text.lower()
        assert "NORD2000_KONFORM = False" in text
        assert "RAPPORT_SPARRAD = True" in text
        assert "buller.nord2000" in text
        assert "potentiell livsmiljö, okänd kvalitet" in text
        assert "känslighetsintervall" in text or "känslighet" in text
        # Svenska tecken åäöÅÄÖ bevaras
        for ch in ("å", "ä", "ö"):
            assert ch in text

    # Determinism: upprepad export ger exakt samma PDF/DOCX-innehåll (via kontrollerade bytes / text)
    pdf_fil2 = Path(m.rt.exportera(r.rapport_id, "pdf", av="test"))
    docx_fil2 = Path(m.rt.exportera(r.rapport_id, "word", av="test"))
    assert _text_pdf(pdf_fil2) == _text_pdf(pdf_fil)
    assert _text_docx(docx_fil2) == _text_docx(docx_fil)

    # Protokoll-disposition (inkl. delad faktaruta utan LayoutError) fungerar också rent
    m.rt.andra_installningar(r.rapport_id, {"disposition": "protokoll"}, av="test")
    assert m.rt.kontrollera(r.rapport_id, av="test")["godkand"]
    proto_pdf = Path(m.rt.exportera(r.rapport_id, "pdf", av="test"))
    proto_docx = Path(m.rt.exportera(r.rapport_id, "word", av="test"))
    assert proto_pdf.is_file() and proto_docx.is_file()


def test_samlad_kontroll_kraver_disclaimers_och_ekologi_lage_idag(
    m: Miljo, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Verifiera att referensflode_ekologi klarar lage_idag utan jamforelser
    stub = SimpleNamespace(
        amne="ekologi",
        projekt="p-nulage",
        installningar=SimpleNamespace(sprakprofil="sbk"),
        korningar=[
            {
                "korning_id": "k-eko-idag",
                "underlag": {"slag": "lage_idag", "scenario": None},
                "analyser": [{"analys": "ekologi", "losare": "ekologi.konnektivitet"}],
                "scenarier": [{"namn": "fore"}],
                "jamforelser": [],
                "antaganden": [{"signalart": "talltita"}],
            }
        ],
        kartor=(),
        fragor=("EK-08", "EK-10", "EK-11", "EK-12"),
    )
    orig_res = m.rt.tjanst.resultat_sammanfattning
    monkeypatch.setattr(
        m.rt.tjanst,
        "resultat_sammanfattning",
        lambda kid, **kw: (
            {
                "matvarden": [],
                "antaganden": [{"signalart": "talltita"}],
                "nätverk": {"d50_m": 500},
            }
            if kid == "k-eko-idag"
            else orig_res(kid, **kw)
        ),
    )
    orig_utmapp = m.rt.kalla.utmapp
    monkeypatch.setattr(
        m.rt.kalla,
        "utmapp",
        lambda kid: orig_utmapp("demo-ekologi") if kid == "k-eko-idag" else orig_utmapp(kid),
    )
    monkeypatch.setattr(
        "rapport.ekologibelagg._forsta_dok",
        lambda kalla, kid, analys, scen: {
            "signalart": "talltita",
            "d50_m": 500,
            "kalla": "Stockholms stad (2020)",
        },
    )
    eko_k = ekologi_kontekst(m.rt, stub)  # type: ignore[arg-type]
    assert eko_k.efter == ()
    ps = ekologi_pastaenden(eko_k, list(stub.fragor))
    assert len(ps) == 4
    assert all("{{matt:" in p["text"] for p in ps if p["fraga_id"] in ("EK-08", "EK-10", "EK-11"))

    # Kontrollera att saknad buller/ekologi/luft-notis stoppar samlad rapport i skisskontroll
    valda = korningar_for_samlad(m.rt, "demokvarteret", amnen=["skyfall", "ekologi", "luft"])
    r = m.rt.skapa(
        projekt="demokvarteret",
        amne="samlad",
        korningar=[str(v["korning_id"]) for v in valda.values()],
        fragor=["SK-01", "EK-08", "LU-01"],
        mottagare=[gardens_mottagare()],
        ai_stod=False,
    )
    for kw in pastaenden_for(m.rt, r):
        m.rt.lagg_till_pastaende(r.rapport_id, forfattare="referensflode", av="test", **kw)
    r_farsk = m.rt.hamta(r.rapport_id)
    monkeypatch.setattr("rapport.skissmall.dokumentets_text", lambda dok: "Okänd text utan disclaimers")
    res_ok = kontrollera_skissrapport(r_farsk, m.rt)
    assert not res_ok["godkand"]
    alla_fel = json.dumps(res_ok, ensure_ascii=False).lower()
    assert "buller" in alla_fel and "spärrat" in alla_fel
    assert "potentiell livsmiljö" in alla_fel
    assert "statistisk konfidens" in alla_fel
    assert any("dB" in f for f in _bullertext(r_farsk, "buller är spärrat men 65 dBA står här"))


def test_samlad_ai_resonemang_grundad_och_export(m: Miljo) -> None:
    valda = korningar_for_samlad(m.rt, "demokvarteret", amnen=["skyfall", "dagsljus", "ekologi", "luft"])
    r = m.rt.skapa(
        projekt="demokvarteret",
        amne="samlad",
        korningar=[str(v["korning_id"]) for v in valda.values()],
        fragor=["SK-02", "SK-06", "DL-10", "EK-08", "LU-01"],
        mottagare=[gardens_mottagare()],
        ai_stod=False,
    )
    for kw in pastaenden_for(m.rt, r):
        m.rt.lagg_till_pastaende(r.rapport_id, forfattare="referensflode", av="test", **kw)

    modell = Latsasmodell()
    svar = m.rt.skriv_resonemang(
        r.rapport_id,
        modell,
        skribent=SKRIBENT,
        granskare=GRANSKARE,
        av="test",
    )
    assert svar["status"] == "skrivet", svar
    assert {"sammanfattning", "analys", "diskussion"}.issubset(set(svar["kapitel"]))

    k = m.rt.kontrollera(r.rapport_id, av="test")
    assert k["godkand"], k
    pdf_fil = Path(m.rt.exportera(r.rapport_id, "pdf", av="test"))
    docx_fil = Path(m.rt.exportera(r.rapport_id, "word", av="test"))
    assert pdf_fil.is_file() and docx_fil.is_file()
    assert "NORD2000_KONFORM = False" in _norm("\n".join(_text_pdf(pdf_fil)[1]))
    assert "NORD2000_KONFORM = False" in _norm(_text_docx(docx_fil))


def test_skissexport_marginal_och_saknad_figur_kraschar_inte(tmp_path: Path) -> None:
    dok = Dokument(
        titel="Test långa nyckeltal",
        sidhuvud="Samlad rapport",
        sidfot="Floden",
        utseende=Utseende(amne="samlad", text_till_hoger=True),
        block=[
            Marginaltal(
                tal=(
                    Nyckeltal(
                        etikett="Mycket långt värde",
                        varde="123 456 789,5 m² / extremt lång text utan paus i tabell",
                        undertitel="Förklarande undertitel med åäö",
                    ),
                )
            ),
        ],
    )
    skriv_pdf(dok, tmp_path / "ut.pdf", tmp_path)
    skriv_word(dok, tmp_path / "ut.docx", tmp_path)
    assert (tmp_path / "ut.pdf").is_file()
    assert (tmp_path / "ut.docx").is_file()
    assert "123 456 789,5" in "\n".join(_text_pdf(tmp_path / "ut.pdf")[1])

    dok_saknad = Dokument(
        titel="Saknad figur",
        sidhuvud="Samlad rapport",
        sidfot="Floden",
        utseende=Utseende(amne="samlad"),
        block=[
            Figur(nummer=1, fil=tmp_path / "finns_inte.png", bildtext="Saknad bild"),
        ],
    )
    with pytest.raises(RapportFel, match="saknas vid export"):
        skriv_pdf(dok_saknad, tmp_path / "fel.pdf", tmp_path)
    with pytest.raises(RapportFel, match="saknas vid export"):
        skriv_word(dok_saknad, tmp_path / "fel.docx", tmp_path)
