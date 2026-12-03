# ruff: noqa: E501
"""Tester för M2.3: samlad flerområdesrapport (`amne="samlad"`), hård bullerspärr, AI-resonemang och PDF/DOCX-export."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from buller.losare_k21 import NORD2000_KONFORM, RAPPORT_SPARRAD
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
    assert RAPPORT_SPARRAD is False
    sparr = buller_sparr_info()
    assert sparr["sparrad"] is False
    assert sparr["skissrapport_tillaten"] is True
    assert sparr["nord2000_konform"] is False
    assert sparr["rapport_sparrad"] is False
    assert "NORD2000_KONFORM = False" in sparr["brasklapp"]

    for amnen in (["buller"], ["skyfall", "buller"]):
        best_b = m.rt.bestallning_skapa(
            syfte="Bullerprov",
            amnen=amnen,
            projekt="demokvarteret",
            skede="skiss",
            mottagare_roll="planhandlaggare",
        )
        assert "buller" in best_b.amnen

    # Demokvarteret har ingen körd bulleranalys i basdemon -> tydligt RapportFel om saknad bulleranalys
    with pytest.raises(RapportFel, match=r"bulleranalys|buller\.nord2000|Nord2000"):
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
        assert "RAPPORT_SPARRAD = False" in text
        assert "buller.nord2000" in text
        assert "skiss" in text.lower()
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
    assert "buller" in alla_fel and ("nord2000" in alla_fel or "skiss" in alla_fel)
    assert "potentiell livsmiljö" in alla_fel
    assert "statistisk konfidens" in alla_fel

    # I upplåst läge (RAPPORT_SPARRAD = False) krävs alltid skiss + NORD2000_KONFORM = False,
    # och påståendet får aldrig hävda NORD2000_KONFORM = True.
    assert _bullertext(r_farsk, "Buller skiss NORD2000_KONFORM = False") == []
    assert any("skiss" in f.lower() for f in _bullertext(r_farsk, "Buller utan märkning"))
    assert any("nord2000" in f.lower() for f in _bullertext(r_farsk, "Buller skiss"))
    assert any("True" in f for f in _bullertext(r_farsk, "Buller skiss NORD2000_KONFORM = False NORD2000_KONFORM = True"))

    # När RAPPORT_SPARRAD = True blockeras alla ljudnivåer i dB utom ID/hex-hashar.
    monkeypatch.setattr("buller.losare_k21.RAPPORT_SPARRAD", True)
    for buller_prov in (
        "55 dB",
        "55dB",
        "55,4 dBA",
        "55.4 dBA",
        "65 dB(A)",
        "60\u00a0dBC",
        "70 db",
        "70 DB",
        "50dBa",
        "50 dBa",
        "50 dB(Z)",
        "50 dBZ",
        "50 dB(A) Lden",
        "50 dB(Lden)",
        "50dB(A)",
        "50 dB(a)",
        "50 db(a)",
        "50 dba",
        "50db(a)",
        "50dba",
        "50db",
        "50DB",
        "50 dBLden",
        "50dBLden",
        "55 dB.",
        "55 dB,",
        "55\ndB",
        "55 dBC",
        "55 dB(C)",
        "55dBC",
    ):
        fel = _bullertext(r_farsk, f"buller är spärrat men {buller_prov} står här")
        assert any("dB" in f for f in fel), f"Missade ljudnivåformat: {buller_prov!r}"
    for id_prov in (
        "0123dbafefbc",
        "r-4dbafefabc12",
        "luft-j-5dbaefabcdef",
        "sha256 9876dBabcdef",
        "r-1234dbca99",
        "55dbafef",
        "indata 0123456789db",
        "indata 012345678dba",
        "indata 012345678dbc",
    ):
        assert _bullertext(r_farsk, f"buller är spärrat {id_prov}") == [], (
            f"Falskt utslag på ID/hash: {id_prov!r}"
        )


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


def test_samlad_utesluten_luft_skippar_luft_skiss_och_1_doman_bestallning(
    m: Miljo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rapport.skissmall import bygg_dokument, dokumentets_text
    from webb.analys_lagring import spara_luft_skiss_resultat

    # Skapa projektmapp med sparad luft_skiss i analys_resultat/luft_skiss/senaste.json
    pm = tmp_path / "projekt_med_luft_skiss"
    pm.mkdir()
    spara_luft_skiss_resultat(
        pm,
        resultat={
            "metodstatus": "skiss",
            "totalt": {
                "no2_arsmedel_ug_m3": 18.4,
                "pm10_arsmedel_ug_m3": 14.2,
                "pm10_dygn_90_4_ug_m3": 27.6,
            },
        },
        omrade_id="demokvarteret",
    )
    monkeypatch.setattr(m.rt, "_hitta_projektmapp_for_korning", lambda kid, projekt=None: pm)

    # 1. samlad utan 'luft' ska INTE ta med luft_skiss-tabellen (även utan beställning och utan luft.mkn)
    from rapport import korningsval as kv_mod

    orig_korningar_for = kv_mod.korningar_for
    monkeypatch.setattr(
        kv_mod,
        "korningar_for",
        lambda rt, proj, amne: [] if amne == "luft" else orig_korningar_for(rt, proj, amne),
    )
    valda_utan = korningar_for_samlad(m.rt, "demokvarteret", amnen=["skyfall", "ekologi"])
    r_utan = m.rt.skapa(
        projekt="demokvarteret",
        amne="samlad",
        amnen=["skyfall", "ekologi"],
        korningar=[str(v["korning_id"]) for v in valda_utan.values()],
        fragor=["SK-01", "EK-08"],
        mottagare=[gardens_mottagare()],
        ai_stod=False,
    )
    assert r_utan.amnen == ("skyfall", "ekologi")
    assert aktiva_amnen(r_utan) == ("skyfall", "ekologi")
    txt_utan = dokumentets_text(bygg_dokument(r_utan, m.rt))
    assert "Kompletterande luft- och vindunderlag" not in txt_utan
    assert "luft_skiss" not in txt_utan
    # Också efter serialisering via rapport.json (utan beställning och utan luft.mkn)
    r_utan_laddad = m.rt.hamta(r_utan.rapport_id)
    assert r_utan_laddad.amnen == ("skyfall", "ekologi")
    assert "luft_skiss" not in dokumentets_text(bygg_dokument(r_utan_laddad, m.rt))
    monkeypatch.undo()
    monkeypatch.setattr(m.rt, "_hitta_projektmapp_for_korning", lambda kid, projekt=None: pm)

    # 2. samlad med 'luft' ska ta med luft_skiss-tabellen
    valda_med = korningar_for_samlad(m.rt, "demokvarteret", amnen=["skyfall", "luft"])
    r_med = m.rt.skapa(
        projekt="demokvarteret",
        amne="samlad",
        amnen=["skyfall", "luft"],
        korningar=[str(v["korning_id"]) for v in valda_med.values()],
        fragor=["SK-01", "LU-01"],
        mottagare=[gardens_mottagare()],
        ai_stod=False,
    )
    assert aktiva_amnen(r_med) == ("skyfall", "luft")
    txt_med = dokumentets_text(bygg_dokument(r_med, m.rt))
    assert "Kompletterande luft- och vindunderlag (skiss)" in txt_med
    assert "luft_skiss" in txt_med

    # 3. skissrapport.skapa med 1-domän 'samlad' + 1-domän beställning och mismatch-skydd
    b_sky = m.rt.bestallning_skapa(syfte="Endast skyfall", amnen=["skyfall"], projekt="demokvarteret")
    b_eko = m.rt.bestallning_skapa(syfte="Endast ekologi", amnen=["ekologi"], projekt="demokvarteret")
    r_en = m.rt.skapa(
        projekt="demokvarteret",
        amne="samlad",
        amnen=["skyfall"],
        korningar=["demo-vatten"],
        bestallning=b_sky,
        mottagare=[gardens_mottagare()],
        ai_stod=False,
    )
    assert r_en.amne == "samlad"
    assert aktiva_amnen(r_en) == ("skyfall",)
    with pytest.raises(RapportFel, match="Beställningen gäller"):
        m.rt.skapa(
            projekt="demokvarteret",
            amne="samlad",
            amnen=["skyfall"],
            korningar=["demo-vatten"],
            bestallning=b_eko,
            ai_stod=False,
        )


def test_samlad_utan_luft_mkn_inkluderar_sparad_luft_skiss_och_klarar_ai_kontroll(
    m: Miljo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """När projektet saknar `luft.mkn` ska auto-samlad rapport ändå ta med sparad `luft_skiss`
    och klara AI-resonemang, `skisskontroll` och PDF/DOCX-export."""
    from rapport import korningsval as kv_mod
    from webb.analys_lagring import spara_luft_skiss_resultat

    pm = tmp_path / "projekt_utan_mkn_med_luft_skiss"
    pm.mkdir()
    spara_luft_skiss_resultat(
        pm,
        resultat={
            "metodstatus": "skiss",
            "totalt": {
                "no2_arsmedel_ug_m3": 62.7,
                "pm10_arsmedel_ug_m3": 38.9,
                "pm10_dygn_90_4_ug_m3": 54.0,
            },
        },
        omrade_id="demokvarteret",
    )
    monkeypatch.setattr(m.rt, "_hitta_projektmapp_for_korning", lambda kid, projekt=None: pm)
    orig_korningar_for = kv_mod.korningar_for
    monkeypatch.setattr(
        kv_mod,
        "korningar_for",
        lambda rt, proj, amne: [] if amne == "luft" else orig_korningar_for(rt, proj, amne),
    )

    valda = korningar_for_samlad(m.rt, "demokvarteret")
    assert set(valda) == {"skyfall", "dagsljus", "ekologi"}
    r = m.rt.skapa(
        projekt="demokvarteret",
        amne="samlad",
        korningar=[str(v["korning_id"]) for v in valda.values()],
        fragor=["SK-02", "DL-10", "EK-08"],
        mottagare=[gardens_mottagare()],
        ai_stod=False,
    )
    assert aktiva_amnen(r) == ("skyfall", "dagsljus", "ekologi")
    for kw in pastaenden_for(m.rt, r):
        m.rt.lagg_till_pastaende(r.rapport_id, forfattare="referensflode", av="test", **kw)

    svar = m.rt.skriv_resonemang(
        r.rapport_id,
        Latsasmodell(),
        skribent=SKRIBENT,
        granskare=GRANSKARE,
        av="test",
    )
    assert svar["status"] == "skrivet", svar

    kontroll = m.rt.kontrollera(r.rapport_id, av="test")
    assert kontroll["godkand"], kontroll

    pdf_fil = Path(m.rt.exportera(r.rapport_id, "pdf", av="test"))
    docx_fil = Path(m.rt.exportera(r.rapport_id, "word", av="test"))
    raw_pdf_text = "\n".join(_text_pdf(pdf_fil)[1])
    assert "\x00" not in raw_pdf_text
    assert "NO2" in raw_pdf_text or "NO 2" in raw_pdf_text
    for text in (_norm(raw_pdf_text), _norm(_text_docx(docx_fil))):
        assert "Kompletterande luft- och vindunderlag (skiss)" in text
        assert "62,7" in text
        assert "38,9" in text
        assert "54,0" in text
        assert "NORD2000_KONFORM = False" in text


def test_ek09_och_pdf_nedsankta_tecken(m: Miljo) -> None:
    """EK-09 säger inte 'Förslaget är beräknat' på läget idag, och _pdf_text gör NO₂ -> <sub>."""
    from rapport.referensflode_ekologi import EkologiKontekst
    from rapport.referensflode_ekologi import pastaenden as eko_ps
    from rapport.skissexport import _pdf_text

    assert _pdf_text("Total NO₂ årsmedel och PM₁₀") == "Total NO<sub>2</sub> årsmedel och PM<sub>10</sub>"

    k_idag = EkologiKontekst(
        analys="ekologi",
        fore="fore",
        efter=(),
        ruta=None,
        signalarter=("talltita",),
        natverk_namn="Barrskog",
        kalla_kort="Stockholms stad",
        d50_antagen=False,
    )
    ek09_idag = next(p for p in eko_ps(k_idag, ["EK-09"]) if p["fraga_id"] == "EK-09")
    assert "Förslaget är beräknat" not in ek09_idag["text"]
    assert "utan ritförslag" in ek09_idag["text"]

    k_forslag = EkologiKontekst(
        analys="ekologi",
        fore="fore",
        efter=(("efter", "jfr"),),
        ruta=None,
        signalarter=("talltita",),
        natverk_namn="Barrskog",
        kalla_kort="Stockholms stad",
        d50_antagen=False,
    )
    ek09_forslag = next(p for p in eko_ps(k_forslag, ["EK-09"]) if p["fraga_id"] == "EK-09")
    assert "Förslaget är beräknat ensamt mot nuläget" in ek09_forslag["text"]
