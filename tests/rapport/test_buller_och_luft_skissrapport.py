# ruff: noqa: E501
"""Regressionstester för upplåst skissrapportexport av `buller` (fristående & samlad) och 3D-`luft` med brasklappar."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from buller.losare_k21 import METODSTATUS, NORD2000_KONFORM, RAPPORT_SPARRAD
from floden_mcp.karna_api import FlodenTjanst
from gemensamt.manifest import FilPost, RunManifest, skriv_manifest
from karna.korplan import kor_utredning
from karna.resultatcache import ResultatCache
from karna.utredning import fraga_fran_dict
from markmodell.byggnadsregister import ByggnadsPost
from rapport.export import generera_rapport
from rapport.kontroll import RapportKontrollFel, kontrollera_rapport
from rapport.pastaende import Belagg, Pastaende
from rapport.referensflode import gardens_mottagare
from rapport.skisskontroll import _bullertext, _lufttext, luftfel
from rapport.skissrapport import Rapport, RapportTjanst
from rapport.underlag import RapportUnderlag, TabellData
from rapport.webbflode import pastaenden_for
from tests.buller.test_buller_k21 import _skapa_k1_v2_ruta
from tests.demovarld.test_demo import Demo
from tests.rapport.test_skissrapport import _norm, _text_docx, _text_pdf
from webb.api import FlodenApiApp

REPO = Path(__file__).resolve().parents[2]
E0 = 150000.0
N0 = 6580000.0


def _bygg_buller_och_skyfall_korning(
    korningsmapp: Path,
    fragemapp: Path,
    cachemapp: Path,
    korning_id: str,
    projekt_id: str,
) -> None:
    hus = ByggnadsPost(
        byggnad_id="reg_hus_1",
        polygon=(
            (E0 + 25.0, N0 + 20.0),
            (E0 + 40.0, N0 + 20.0),
            (E0 + 40.0, N0 + 40.0),
            (E0 + 25.0, N0 + 40.0),
        ),
        hal=(),
        takhojd_rh2000=16.0,
        markhojd_rh2000=10.0,
        hojd_m=6.0,
        kalla="test",
    )
    ruta_dir, _ = _skapa_k1_v2_ruta(
        cachemapp.parent / "k1_ruta",
        sida_m=60.0,
        pixel_m=5.0,
        byggnader=(hus,),
    )

    fraga_dict: dict[str, Any] = {
        "kontrakt": "K20/v1",
        "fraga_id": korning_id,
        "beskrivning": "Syntetisk testkörning för skissrapport (buller och skyfall)",
        "scenarier": {"bas": {"bas": str(ruta_dir)}},
        "analyser": [
            {
                "id": "skyfall",
                "losare": "vatten.statisk_fyllning",
                "parametrar": {"regn_mm": 60.0, "avtappning_mm_h": 10.0, "varaktighet_min": 60},
            },
            {
                "id": "buller",
                "losare": "buller.nord2000",
                "parametrar": {
                    "vagsegment": [
                        {
                            "id": "v_reg_1",
                            "koordinater": [[E0 + 5.0, N0 + 5.0], [E0 + 5.0, N0 + 55.0]],
                            "adt_fordon_dygn": 9000.0,
                            "hastighet_km_h": 50.0,
                            "andel_tung_pct": 8.0,
                        }
                    ],
                    "mottagarhojd_m": 2.0,
                    "raster_cell_m": 5.0,
                    "segment_langd_m": 15.0,
                    "fasad_steg_m": 10.0,
                    "max_vaningar": 1,
                    "reflexordning": 0,
                },
            },
        ],
    }
    fraga_fil = fragemapp / f"{korning_id}.json"
    fraga_fil.write_text(json.dumps(fraga_dict, ensure_ascii=False), encoding="utf-8")

    fraga = fraga_fran_dict(fraga_dict, cachemapp.parent)
    kmapp = korningsmapp / korning_id
    res_mapp = kmapp / "resultat"
    kor_utredning(fraga, ResultatCache(cachemapp), res_mapp)
    (kmapp / "korning.json").write_text(
        json.dumps(
            {
                "korning_id": korning_id,
                "ref": korning_id,
                "fraga_id": korning_id,
                "fraga_fil": str(fraga_fil),
                "status": "klar",
                "skapad": "2026-12-03T00:00:00Z",
                "projekt_id": projekt_id,
            }
        ),
        encoding="utf-8",
    )


def _miljo_med_korning(demo: Demo, rot: Path) -> tuple[FlodenApiApp, RapportTjanst]:
    km = rot / "korningar"
    fm = rot / "fragor"
    cm = rot / "cache"
    km.mkdir(parents=True, exist_ok=True)
    fm.mkdir(parents=True, exist_ok=True)
    cm.mkdir(parents=True, exist_ok=True)
    shutil.copytree(demo.rot / "korningar" / "demo-vatten", km / "demo-vatten")
    _bygg_buller_och_skyfall_korning(km, fm, cm, "reg-buller-skyfall", "demokvarteret")
    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[demo.fragor, fm],
        cachemapp=cm,
        korningsmapp=km,
        kartverktygsmapp=rot / "kartverktyg",
        datamappar=[rot / "data"],
        rapportmapp=rot / "rapporter",
    )
    app.fragor.demomapp = demo.varld
    tjanst = FlodenTjanst(app, rot=REPO, mcp_mapp=rot / "mcp")
    rt = RapportTjanst(tjanst, lokala_forval={})
    return app, rt


def test_fristaende_och_samlad_buller_skissrapport_med_brasklappar(
    demo: Demo, tmp_path: Path
) -> None:
    """Buller kan exporteras både fristående (`amne='buller'`) och i `samlad`, alltid med skiss & NORD2000_KONFORM=False."""
    assert NORD2000_KONFORM is False
    assert METODSTATUS == "skiss"
    assert RAPPORT_SPARRAD is False

    app, rt = _miljo_med_korning(demo, tmp_path / "miljo")
    try:
        # 1. Fristående bullerskissrapport (BU-01..BU-15)
        best = rt.bestallning_skapa(
            syfte="Skissa orienterande trafikbuller vid planstart",
            amnen=["buller"],
            projekt="demokvarteret",
            skede="skiss",
            mottagare_roll="planhandlaggare",
        )
        r = rt.skapa(
            projekt="demokvarteret",
            bestallning=best,
            korningar=["reg-buller-skyfall"],
            ai_stod=False,
            av="test",
        )
        assert r.amne == "buller"
        assert len(r.fragor) == 15
        for kw in pastaenden_for(rt, r):
            rt.lagg_till_pastaende(r.rapport_id, forfattare="referensflode", av="test", **kw)

        kontroll = rt.kontrollera(r.rapport_id, av="test")
        assert kontroll["godkand"] is True, kontroll
        assert len(kontroll["punkter"]) == 9

        pdf_fil = Path(rt.exportera(r.rapport_id, "pdf", av="test"))
        docx_fil = Path(rt.exportera(r.rapport_id, "word", av="test"))
        assert pdf_fil.is_file() and docx_fil.is_file()
        for txt in (_norm("\n".join(_text_pdf(pdf_fil)[1])), _norm(_text_docx(docx_fil))):
            assert "skiss" in txt.lower()
            assert "NORD2000_KONFORM = False" in txt
            assert "33/80" in txt
            assert "homogen" in txt.lower()
            assert "riktvärdesprövning" in txt.lower()

        # 2. Samlad rapport som inkluderar buller tillsammans med skyfall
        r_sam = rt.skapa(
            projekt="demokvarteret",
            amne="samlad",
            amnen=["skyfall", "buller"],
            korningar=["reg-buller-skyfall"],
            fragor=["SK-01", "SK-06", "BU-01", "BU-05", "BU-15"],
            mottagare=[gardens_mottagare()],
            ai_stod=False,
            av="test",
        )
        for kw in pastaenden_for(rt, r_sam):
            rt.lagg_till_pastaende(r_sam.rapport_id, forfattare="referensflode", av="test", **kw)
        assert rt.kontrollera(r_sam.rapport_id, av="test")["godkand"] is True
        sam_pdf = Path(rt.exportera(r_sam.rapport_id, "pdf", av="test"))
        sam_txt = _norm("\n".join(_text_pdf(sam_pdf)[1]))
        assert "NORD2000_KONFORM = False" in sam_txt
        assert "buller.nord2000" in sam_txt

        # 3. Skisskontroll avvisar manipulering (saknad skiss/NORD2000_KONFORM=False eller falskt True)
        r_farsk = rt.hamta(r.rapport_id)
        assert _bullertext(r_farsk, "Rapport utan anmärkning")
        assert _bullertext(r_farsk, "Buller skiss NORD2000_KONFORM = True")

        # 4. rapport.export.generera_rapport (MD + HTML + DOCX) bär också toppbrasklapp för buller
        underlag = RapportUnderlag(
            rapport_typ="planbeskrivning",
            titel="Buller skissunderlag",
            omrade="Demokvarteret",
            metod="Nord2000 skiss",
            osakerhet_text="NORD2000_KONFORM = False; testsvit grupp N inte godkänd.",
            kalla_angivelser=("Trafikindata syntetisk",),
            manifest=RunManifest(
                modul="buller.nord2000",
                kodversion="0.1.0",
                start="2026-12-03T00:00:00Z",
                indata=[FilPost(roll="trafik", fil="trafik.json", sha256="b" * 64)],
                parametrar={"metodstatus": "skiss"},
                utdata=[FilPost(roll="sammanfattning", fil="buller_sammanfattning.json", sha256="a" * 64)],
            ),
            tal={"laeq_max_dba": 61.5},
            gransvarden=[],
            tabeller=[
                TabellData(
                    titel="Nyckeltal buller (skiss)",
                    kolumner=["Mått", "Värde"],
                    rader=[["LAeq,24h max", 61.5]],
                ),
            ],
        )
        exp_res = generera_rapport(underlag, tmp_path / "exp_buller")
        for fmt_key in ("md", "html"):
            innehall = exp_res.filer[fmt_key].read_text(encoding="utf-8")
            assert "NORD2000_KONFORM = False" in innehall
            assert "skiss" in innehall.lower()
        assert exp_res.filer["docx"].is_file()
    finally:
        app.stang()


def test_luft_3d_skissrapport_utan_luft_mkn_och_cedval_brasklapp(
    demo: Demo, tmp_path: Path
) -> None:
    """Fristående `amne='luft'` med `luft.halt` + `luft.vindkomfort` (utan `luft.mkn`) klarar kontroll och export med CEDVAL-brasklapp."""
    rot = tmp_path / "luft3d"
    km = rot / "korningar"
    fm = rot / "fragor"
    km.mkdir(parents=True)
    fm.mkdir(parents=True)

    kid = "reg-luft-3d"
    res_mapp = km / kid / "resultat"
    (res_mapp / "halt" / "bas").mkdir(parents=True)
    (res_mapp / "vk" / "bas").mkdir(parents=True)

    halt_manifest = RunManifest(
        modul="luft",
        kodversion="0.1.0",
        start="2026-12-03T00:00:00Z",
        indata=[],
        parametrar={"metodstatus": "skiss"},
        utdata=[],
        matvarden={"max_arsmedel_ug_m3": 18.4, "antal_linjer": 3},
        varningar=["Förenklad fotokemisk jämvikt; saknar CEDVAL-vindtunnelvalidering."],
    )
    vind_manifest = RunManifest(
        modul="luft",
        kodversion="0.1.0",
        start="2026-12-03T00:00:00Z",
        indata=[],
        parametrar={"metodstatus": "skiss"},
        utdata=[],
        matvarden={
            "komfortklass_max": 2.0,
            "forstarkning_max": 1.42,
            "z0_markyta_m": 0.3,
            "luftceller_rutnat": 4096,
        },
        varningar=["NEN 8100 / Lawson LDDC utan svensk norm."],
    )
    skriv_manifest(halt_manifest, res_mapp / "halt" / "bas" / "run.json")
    skriv_manifest(vind_manifest, res_mapp / "vk" / "bas" / "run.json")
    skriv_manifest(
        RunManifest(
            modul="karna",
            kodversion="0.1.0",
            start="2026-12-03T00:00:00Z",
            indata=[],
            parametrar={},
            utdata=[],
        ),
        res_mapp / "run.json",
    )
    (res_mapp / "sammanstallning.json").write_text(
        json.dumps(
            {
                "kontrakt": "K21/v1",
                "fraga_id": kid,
                "beskrivning": "3D-skiss luft och vindkomfort",
                "scenarier": {"bas": {"nyckel": "n1", "rutor": {}, "lappar": []}},
                "jamforelser": [],
                "jobb": [
                    {
                        "analys": "halt",
                        "losare": "luft.halt",
                        "version": "1",
                        "scenario": "bas",
                        "ruta": None,
                        "nyckel": "nh",
                        "fran_cache": False,
                        "kortid_s": 0.1,
                        "matvarden": halt_manifest.matvarden,
                        "varningar": halt_manifest.varningar,
                    },
                    {
                        "analys": "vk",
                        "losare": "luft.vindkomfort",
                        "version": "1",
                        "scenario": "bas",
                        "ruta": None,
                        "nyckel": "nv",
                        "fran_cache": False,
                        "kortid_s": 0.1,
                        "matvarden": vind_manifest.matvarden,
                        "varningar": vind_manifest.varningar,
                    },
                ],
                "sammanfattning": {"jobb": 2, "i_cache": 0, "att_kora": 2, "total_tid_s": 0.2},
            }
        ),
        encoding="utf-8",
    )
    fraga_fil = fm / f"{kid}.json"
    fraga_fil.write_text(json.dumps({"kontrakt": "K20/v1", "fraga_id": kid}), encoding="utf-8")
    (km / kid / "korning.json").write_text(
        json.dumps(
            {
                "korning_id": kid,
                "ref": kid,
                "fraga_id": kid,
                "fraga_fil": str(fraga_fil),
                "status": "klar",
                "skapad": "2026-12-03T00:00:00Z",
                "projekt_id": "demokvarteret",
            }
        ),
        encoding="utf-8",
    )

    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[demo.fragor, fm],
        cachemapp=rot / "cache",
        korningsmapp=km,
        kartverktygsmapp=rot / "kartverktyg",
        datamappar=[rot / "data"],
        rapportmapp=rot / "rapporter",
    )
    app.fragor.demomapp = demo.varld
    try:
        rt = RapportTjanst(FlodenTjanst(app, rot=REPO, mcp_mapp=rot / "mcp"), lokala_forval={})
        r = rt.skapa(
            projekt="demokvarteret",
            amne="luft",
            korningar=[kid],
            ai_stod=False,
            av="test",
        )
        assert len(r.fragor) == 15
        for kw in pastaenden_for(rt, r):
            rt.lagg_till_pastaende(r.rapport_id, forfattare="referensflode", av="test", **kw)

        kontroll = rt.kontrollera(r.rapport_id, av="test")
        assert kontroll["godkand"] is True, kontroll
        pdf_fil = Path(rt.exportera(r.rapport_id, "pdf", av="test"))
        docx_fil = Path(rt.exportera(r.rapport_id, "word", av="test"))
        for txt in (_norm("\n".join(_text_pdf(pdf_fil)[1])), _norm(_text_docx(docx_fil))):
            assert "skiss" in txt.lower()
            assert "inte en statistisk konfidens" in txt.lower()
            assert "cedval" in txt.lower()

        r_farsk = rt.hamta(r.rapport_id)
        assert _lufttext(r_farsk, "Text som saknar begränsning")
        assert _lufttext(r_farsk, "Metoden är en skiss. Inte en statistisk konfidens. Saknar CEDVAL.") == []
    finally:
        app.stang()


def _syntetiskt_underlag(modul: str, *, nyckel: str, varde: float) -> RapportUnderlag:
    return RapportUnderlag(
        rapport_typ="planbeskrivning",
        titel=f"Skissunderlag ({modul})",
        omrade="Göteborg centrum",
        metod="Skissmetod",
        osakerhet_text="Orienterande skissunderlag.",
        kalla_angivelser=("Öppen testdata",),
        manifest=RunManifest(
            modul=modul,
            kodversion="0.1.0",
            start="2026-12-03T00:00:00Z",
            indata=[FilPost(roll="indata", fil="indata.json", sha256="c" * 64)],
            parametrar={"metodstatus": "skiss"},
            utdata=[FilPost(roll="sammanfattning", fil="sammanfattning.json", sha256="d" * 64)],
        ),
        tal={nyckel: varde},
        gransvarden=[],
        tabeller=[
            TabellData(
                titel="Nyckeltal",
                kolumner=["Mått", "Värde"],
                rader=[[nyckel, varde]],
            ),
        ],
    )


def test_generera_rapport_karna_prefix_och_text_leverantor_kan_inte_kringga_brasklappar(
    tmp_path: Path,
) -> None:
    """`generera_rapport` med `karna:`-prefix och/eller `text_leverantor` bär alltid skiss-brasklappar i MD/HTML/DOCX, och `kontrollera_rapport` stoppar avskalad text."""
    underlag_buller = _syntetiskt_underlag(
        "karna:buller.nord2000", nyckel="laeq_max_dba", varde=64.2
    )
    underlag_luft = _syntetiskt_underlag(
        "karna:luft.halt", nyckel="max_arsmedel_ug_m3", varde=18.4
    )

    # 1. Standardmall med karna:-prefix för buller och luft (MD, HTML, DOCX)
    res_b = generera_rapport(underlag_buller, tmp_path / "karna_buller")
    for text_b in (
        res_b.filer["md"].read_text(encoding="utf-8"),
        res_b.filer["html"].read_text(encoding="utf-8"),
        _norm(_text_docx(res_b.filer["docx"])),
    ):
        assert "skiss" in text_b.lower()
        assert "NORD2000_KONFORM = False" in text_b

    res_l = generera_rapport(underlag_luft, tmp_path / "karna_luft")
    for text_l in (
        res_l.filer["md"].read_text(encoding="utf-8"),
        res_l.filer["html"].read_text(encoding="utf-8"),
        _norm(_text_docx(res_l.filer["docx"])),
    ):
        assert "skiss" in text_l.lower()
        assert "cedval" in text_l.lower()
        assert "inte en statistisk konfidens" in text_l.lower()

    # 2. Custom text_leverantor kan inte strippa bort toppbrasklappen
    res_b_lev = generera_rapport(
        underlag_buller,
        tmp_path / "lev_buller",
        text_leverantor=lambda _u: "# {{meta:titel}}\n\nLjudnivå: {{tal:laeq_max_dba}} dBA.\n",
    )
    for text_b_lev in (
        res_b_lev.filer["md"].read_text(encoding="utf-8"),
        res_b_lev.filer["html"].read_text(encoding="utf-8"),
        _norm(_text_docx(res_b_lev.filer["docx"])),
    ):
        assert "skiss" in text_b_lev.lower()
        assert "NORD2000_KONFORM = False" in text_b_lev

    res_l_lev = generera_rapport(
        underlag_luft,
        tmp_path / "lev_luft",
        text_leverantor=lambda _u: "# {{meta:titel}}\n\nHalt: {{tal:max_arsmedel_ug_m3}} ug/m3.\n",
    )
    for text_l_lev in (
        res_l_lev.filer["md"].read_text(encoding="utf-8"),
        res_l_lev.filer["html"].read_text(encoding="utf-8"),
        _norm(_text_docx(res_l_lev.filer["docx"])),
    ):
        assert "skiss" in text_l_lev.lower()
        assert "cedval" in text_l_lev.lower()

    # 3. Direkt kontrollera_rapport avvisar avskalad text eller falskt NORD2000_KONFORM = True
    with pytest.raises(RapportKontrollFel):
        kontrollera_rapport(
            "# Bullerutredning\n\nLjudnivå: 64.2 dBA.\n",
            underlag_buller,
        )
    with pytest.raises(RapportKontrollFel):
        kontrollera_rapport(
            "# Bullerutredning (skiss)\n\nNORD2000_KONFORM = True.\n",
            underlag_buller,
        )
    with pytest.raises(RapportKontrollFel):
        kontrollera_rapport(
            "# Luftutredning\n\nHalt: 18.4 ug/m3.\n",
            underlag_luft,
        )


def test_lufttext_kombinerad_mkn_och_halt_kraver_cedval_brasklapp() -> None:
    """Om en rapport kombinerar `luft.mkn` och 3D `luft.halt` måste `_lufttext` kontrollera både MKN- och CEDVAL-brasklappar."""
    r = Rapport(
        rapport_id="rap-kombo-luft",
        niva=1,
        amne="luft",
        projekt="demokvarteret",
        titel="Kombinerad luftskiss",
        skapad="2026-12-03T00:00:00Z",
        fragor=("LU-01",),
        korningar=(
            {
                "korning_id": "k-kombo",
                "analyser": [
                    {"id": "mkn", "losare": "luft.mkn"},
                    {"id": "halt3d", "losare": "luft.halt"},
                ],
                "antaganden": [],
            },
        ),
        mottagare=(),
        pastaenden=(),
        kartor=(),
        metoder=(),
        metodnotis={},
        dataklass="oppen",
        handelser=(),
    )
    mkn_utan_cedval = (
        "Haltbidraget har räknats fram utanför Floden. Bakgrunden är ett antagande. "
        "Intervallet är inte en statistisk konfidens. Metoden är en skiss. "
        "Före och efter kräver två serier."
    )
    fel = _lufttext(r, mkn_utan_cedval)
    assert any("CEDVAL" in f for f in fel), fel

    med_cedval = f"{mkn_utan_cedval} 3D-modellen saknar CEDVAL-vindtunnelvalidering."
    assert _lufttext(r, med_cedval) == []


def test_bullertext_och_kontrollera_rapport_avvisar_nord2000_konform_utan_mellanslag() -> None:
    """`NORD2000_KONFORM=true`/`False` utan mellanslag runt `=` hanteras konsekvent i `_bullertext` och `kontrollera_rapport`."""
    r_dummy = Rapport(
        rapport_id="rap-buller-regex",
        niva=1,
        amne="buller",
        projekt="demokvarteret",
        titel="Buller regex-test",
        skapad="2026-12-03T00:00:00Z",
        fragor=("BU-01",),
        korningar=(),
        mottagare=(),
        pastaenden=(),
        kartor=(),
        metoder=(),
        metodnotis={},
        dataklass="oppen",
        handelser=(),
    )
    fel_true = _bullertext(r_dummy, "Buller skiss NORD2000_KONFORM = False NORD2000_KONFORM=true")
    assert any("NORD2000_KONFORM = True" in f for f in fel_true), fel_true

    assert _bullertext(r_dummy, "Buller skiss NORD2000_KONFORM=False") == []

    underlag_buller = _syntetiskt_underlag(
        "karna:buller.nord2000", nyckel="laeq_max_dba", varde=64.2
    )
    with pytest.raises(RapportKontrollFel, match="NORD2000_KONFORM = True"):
        kontrollera_rapport(
            "# Bullerutredning (skiss)\n\nNORD2000_KONFORM = False\nNORD2000_KONFORM=true.\n",
            underlag_buller,
        )


def test_luftfel_avvisar_radbrytning_och_kombinerad_konfidensnegation() -> None:
    """`luftfel` fångar radbrytningar mitt i fras och kombinerad konfidensnegation utan falsklarm på giltiga förbehåll."""
    bel = Belagg(
        adress="mkn.fore.lagst_antal_dygn",
        korning_id="k-luft",
        fil="mkn.json",
        fil_sha256="a" * 64,
        manifest="run.json",
        manifest_sha256="b" * 64,
        analys="mkn",
        losare="luft.mkn",
        scenarier=("bas",),
        mottagare="mark",
        namnare="hel",
        matt="lagst_antal_dygn",
        storhet="dygn",
        enhet="dygn",
        tidsdefinition="dygn",
        statistik="min",
        varde=5.0,
        upplosning=1.0,
        jamforbarhet="j" * 64,
    )
    p = Pastaende(
        pastaende_id="p-luft-1",
        fraga_id="LU-01",
        status="visat",
        text="Platshållare.",
        belagg=(bel,),
        fordjupning="nej",
    )

    fel_radbrytning = luftfel(p, "Floden har\nberäknat halten.")
    assert any("given timserie" in f for f in fel_radbrytning), fel_radbrytning

    fel_kombo = luftfel(
        p,
        "Floden har\nberäknat halten och intervallet är inte en statistisk konfidens: {{matt:mkn.fore.lagst_antal_dygn}}.",
    )
    assert any("given timserie" in f for f in fel_kombo), fel_kombo

    fel_mkn_radbrytning = luftfel(p, "MKN\nklaras.")
    assert any("belägg" in f for f in fel_mkn_radbrytning), fel_mkn_radbrytning

    for giltig_text in (
        "Haltbidraget är en given serie och inte beräknat av Floden.",
        "Spridningen är beräknad\ni ett annat verktyg.",
        "Beräknad halt och spridning kommer från en extern modell.",
        "Det är inte så att Floden har beräknat halten.",
        "Haltbidraget är framräknat utanför Floden.",
        "Haltbidraget är beräknat av en extern modell, inte av Floden.",
        "Floden har inte beräknat halten.",
        "Floden har inte\n\nberäknat halten.",
        "Intervallet är en känslighet, inte en statistisk konfidens.",
        "Det är inte en statistisk konfidens utan en känslighet.",
        "Flodens indata kommer från en extern modell där halten är beräknad.",
    ):
        assert luftfel(p, giltig_text) == [], f"Oväntat fel för {giltig_text!r}"

    # Gap 1: styckebrytning mitt i mening, passiva/neutrumformer, preteritum, överbrett 'utan', satsgränsad konfidens
    for otillaten_text in (
        "Floden har\n\nberäknat halten för området.",
        "Haltbidraget är beräknat i Floden från en given trafikserie.",
        "Haltbidraget har beräknats av Floden ur en extern serie.",
        "Flodens beräknade halt från given serie.",
        "Floden beräknade halten ur en given serie.",
        "Floden räknade den lokala halten.",
        "Utan tvekan har Floden beräknat halten.",
        "Detta är inte antaget utan Floden har beräknat halten.",
        "Haltbidraget är beräknat.",
        "Haltbidraget är modellerat.",
    ):
        fel = luftfel(p, otillaten_text)
        assert any("given timserie" in f for f in fel), (otillaten_text, fel)

    for konf_fel_text in (
        "Det är inte sant; intervallet är en statistisk konfidens.",
        "Intervallet är en konfidens. Det är inte en statistisk konfidens.",
        "Det är inte en känslighet utan en statistisk konfidens.",
        "Intervallet är en\n\nstatistisk konfidens.",
    ):
        fel = luftfel(p, konf_fel_text)
        assert any("statistisk konfidens" in f for f in fel), (konf_fel_text, fel)

    # Polariteten får inte vändas av '\n\n': "Normen klaras\n\ninte i intervallet." ska tolkas som "överskrids", inte "klaras"
    b_under = [
        Belagg(
            adress="matvarde.mkn_fore.bas.lagst_antal_dygn",
            korning_id="k-luft",
            fil="mkn.json",
            fil_sha256="a" * 64,
            manifest="run.json",
            manifest_sha256="b" * 64,
            analys="mkn_fore",
            losare="luft.mkn",
            scenarier=("bas",),
            mottagare="mark",
            namnare="hel",
            matt="lagst_antal_dygn",
            storhet="dygn",
            enhet="dygn",
            tidsdefinition="dygn",
            statistik="min",
            varde=5.0,
            upplosning=1.0,
            jamforbarhet="j" * 64,
        ),
        Belagg(
            adress="matvarde.mkn_fore.bas.hogst_antal_dygn",
            korning_id="k-luft",
            fil="mkn.json",
            fil_sha256="a" * 64,
            manifest="run.json",
            manifest_sha256="b" * 64,
            analys="mkn_fore",
            losare="luft.mkn",
            scenarier=("bas",),
            mottagare="mark",
            namnare="hel",
            matt="hogst_antal_dygn",
            storhet="dygn",
            enhet="dygn",
            tidsdefinition="dygn",
            statistik="max",
            varde=20.0,
            upplosning=1.0,
            jamforbarhet="j" * 64,
        ),
        Belagg(
            adress="matvarde.mkn_fore.bas.max_dygn_ar_antal_dygn",
            korning_id="k-luft",
            fil="mkn.json",
            fil_sha256="a" * 64,
            manifest="run.json",
            manifest_sha256="b" * 64,
            analys="mkn_fore",
            losare="luft.mkn",
            scenarier=("bas",),
            mottagare="mark",
            namnare="hel",
            matt="max_dygn_ar_antal_dygn",
            storhet="dygn",
            enhet="dygn",
            tidsdefinition="dygn",
            statistik="parameter",
            varde=35.0,
            upplosning=1.0,
            jamforbarhet="j" * 64,
        ),
    ]
    p_under = Pastaende(
        pastaende_id="p-luft-pol",
        fraga_id="LU-08",
        status="visat",
        text="Platshållare.",
        belagg=tuple(b_under),
        fordjupning="nej",
    )
    fel_pol = luftfel(p_under, "Normen klaras\n\ninte i intervallet.")
    assert any("normen överskrids" in f and "motsatsen" in f for f in fel_pol), fel_pol


def test_cedval_jakande_pastaende_och_radbrytning_i_sprak_och_slutsatskontroll() -> None:
    """Gap 2: jakande CEDVAL-påstående avvisas i `_lufttext` och `kontrollera_rapport`, och whitespace normaliseras i `sprakfel`."""
    from rapport.skisskontroll import sprakfel
    from rapport.underlag import GransvardeKontroll

    r_luft3d = Rapport(
        rapport_id="rap-cedval-neg",
        niva=1,
        amne="luft",
        projekt="demokvarteret",
        titel="3D luft",
        skapad="2026-12-03T00:00:00Z",
        fragor=("LU-01",),
        korningar=(
            {
                "korning_id": "k-3d",
                "analyser": [{"id": "halt3d", "losare": "luft.halt"}],
                "antaganden": [],
            },
        ),
        mottagare=(),
        pastaenden=(),
        kartor=(),
        metoder=(),
        metodnotis={},
        dataklass="oppen",
        handelser=(),
    )
    for falsk_cedval in (
        "Skiss. Intervallet är inte en statistisk konfidens. 3D-luftmodellen är fullt validerad mot CEDVAL-vindtunneldata.",
        "Skiss. Intervallet är inte en statistisk konfidens. Modellen är validerad mot CEDVAL.",
        "Skiss. Intervallet är inte en statistisk konfidens. Saknar CEDVAL-vindtunnelvalidering. Men modellen är validerad mot CEDVAL.",
        "Skiss. Intervallet är inte en statistisk konfidens. Modellen är vindtunnelvaliderad.",
    ):
        fel = _lufttext(r_luft3d, falsk_cedval)
        assert any("CEDVAL" in f or "vindtunnel" in f for f in fel), (falsk_cedval, fel)

    for giltig_cedval in (
        "Skiss. Intervallet är inte en statistisk konfidens. 3D-modellen saknar ännu CEDVAL-vindtunnelvalidering.",
        "Skiss. Intervallet är inte en statistisk konfidens. Modellerna saknar ännu verifierad validering mot vindtunneldata (CEDVAL).",
        "Skiss. Intervallet är inte en statistisk konfidens. Resultatet redovisas utan CEDVAL-validering.",
        "Skiss (ej CEDVAL-validerad). Intervallet är inte en statistisk konfidens.",
    ):
        assert _lufttext(r_luft3d, giltig_cedval) == [], giltig_cedval

    underlag_luft = _syntetiskt_underlag(
        "karna:luft.halt", nyckel="max_arsmedel_ug_m3", varde=18.4
    )
    underlag_med_gv = RapportUnderlag(
        rapport_typ=underlag_luft.rapport_typ,
        titel=underlag_luft.titel,
        omrade=underlag_luft.omrade,
        manifest=underlag_luft.manifest,
        metod=underlag_luft.metod,
        osakerhet_text=underlag_luft.osakerhet_text,
        kalla_angivelser=underlag_luft.kalla_angivelser,
        tal=underlag_luft.tal,
        tabeller=underlag_luft.tabeller,
        kartor=underlag_luft.kartor,
        gransvarden=[
            GransvardeKontroll(
                namn="PM10 dygn", uppmatt=55.0, grans=50.0, enhet="µg/m³", godkand=False
            )
        ],
    )
    with pytest.raises(RapportKontrollFel) as exc_info:
        kontrollera_rapport(
            "Skissrapport. Modellen är validerad mot CEDVAL.\nAlla\ngränsvärden klaras.",
            underlag_med_gv,
        )
    avv = " | ".join(exc_info.value.avvikelser)
    assert "CEDVAL" in avv
    assert "Motstridig slutsats" in avv

    with pytest.raises(RapportKontrollFel, match="CEDVAL"):
        kontrollera_rapport(
            "Skissrapport. Intervallet är inte en statistisk konfidens. Modellen är CEDVAL-validerad.",
            underlag_luft,
        )

    # sprakfel måste normalisera radbrytningar innan fraskontroll
    bel_skiss = Belagg(
        adress="matvarde.halt.bas.max_arsmedel_ug_m3",
        korning_id="k-3d",
        fil="halt.json",
        fil_sha256="a" * 64,
        manifest="run.json",
        manifest_sha256="b" * 64,
        analys="halt",
        losare="luft.halt",
        scenarier=("bas",),
        mottagare="mark",
        namnare="hel",
        matt="max_arsmedel_ug_m3",
        storhet="halt",
        enhet="µg/m³",
        tidsdefinition="år",
        statistik="max",
        varde=18.4,
        upplosning=0.1,
        jamforbarhet="j" * 64,
    )
    r_med_metod = Rapport(
        rapport_id="rap-sprak-ws",
        niva=1,
        amne="luft",
        projekt="demokvarteret",
        titel="Språk whitespace",
        skapad="2026-12-03T00:00:00Z",
        fragor=("LU-01",),
        korningar=(),
        mottagare=(),
        pastaenden=(),
        kartor=(),
        metoder=({"losare": "luft.halt", "status": "skiss"},),
        metodnotis={},
        dataklass="oppen",
        handelser=(),
    )
    p_ws = Pastaende(
        pastaende_id="p-ws",
        fraga_id="LU-01",
        status="visat",
        text="Området\nuppfyller\nkravet och har\nhög\nnumerisk precision.",
        belagg=(bel_skiss,),
        fordjupning="nej",
    )
    sfel = sprakfel(p_ws, r_med_metod)
    assert any("uppfyller kravet" in f for f in sfel), sfel
    assert any("hög numerisk precision" in f for f in sfel), sfel


def test_tier5_gap4_gap5_gap6_luft_cedval_och_nord2000_prosakontroll() -> None:
    """Regressionstester för Gap 4 (`_LUFT_BERAKNAT`), Gap 5 (`bedom_cedval_brasklapp`) och Gap 6 (Nord2000-prosa)."""
    from rapport.kontroll import bedom_cedval_brasklapp, bedom_nord2000_brasklapp

    # Gap 4: modal+infinitiv, presens passiv -as och plural 'de' i luftfel
    bel_mkn = Belagg(
        adress="mkn.fore.lagst_antal_dygn",
        korning_id="k-luft",
        fil="mkn.json",
        fil_sha256="a" * 64,
        manifest="run.json",
        manifest_sha256="b" * 64,
        analys="mkn",
        losare="luft.mkn",
        scenarier=("bas",),
        mottagare="mark",
        namnare="hel",
        matt="lagst_antal_dygn",
        storhet="dygn",
        enhet="dygn",
        tidsdefinition="dygn",
        statistik="min",
        varde=5.0,
        upplosning=1.0,
        jamforbarhet="j" * 64,
    )
    p_mkn = Pastaende(
        pastaende_id="p-gap4",
        fraga_id="LU-01",
        status="visat",
        text="Platshållare.",
        belagg=(bel_mkn,),
        fordjupning="nej",
    )
    for otillaten in (
        "Floden skulle beräkna den lokala halten.",
        "Floden kan beräkna halten.",
        "Floden skulle räkna ut halten.",
        "Floden kan modellera spridningen.",
        "Floden kan ha beräknat halten.",
        "Floden skulle ha modellerat spridningen.",
        "Floden har beräknat de lokala halterna.",
        "Halten beräknas i Floden.",
        "Haltbidraget beräknas av Floden.",
        "Spridningen modelleras i Floden.",
    ):
        fel = luftfel(p_mkn, otillaten)
        assert any("given timserie" in f for f in fel), (otillaten, fel)

    for giltig in (
        "Floden kan inte beräkna halten.",
        "Floden skulle inte räkna ut halten.",
        "Det är inte så att Floden kan beräkna halten.",
        "Floden har inte beräknat de lokala halterna.",
        "Halten beräknas i ett annat verktyg.",
        "Halten beräknas inte av Floden.",
    ):
        assert luftfel(p_mkn, giltig) == [], giltig

    # Gap 5: negation före 'och', ':', '(' får inte dölja efterföljande CEDVAL-påstående
    for falsk_cedval in (
        "Saknar detaljer och är validerad mot CEDVAL.",
        "Saknar stöd: modellen är validerad mot CEDVAL.",
        "Modellen saknar CEDVAL-validering (validerad mot vindtunnel).",
        "Modellen är ännu inte validerad mot CEDVAL och är godkänd mot vindtunnel.",
    ):
        _, har_falskt = bedom_cedval_brasklapp(falsk_cedval)
        assert har_falskt is True, falsk_cedval

    for giltig_cedval in (
        "Modellerna saknar ännu verifierad validering mot vindtunneldata (CEDVAL).",
        "Modellen saknar validering mot CEDVAL och vindtunneldata.",
        "Modellen saknar validering mot vindtunnel och är inte CEDVAL-validerad.",
    ):
        har_avsaknad, har_falskt = bedom_cedval_brasklapp(giltig_cedval)
        assert (har_avsaknad, har_falskt) == (True, False), giltig_cedval

    # Gap 6: jakande Nord2000-konformt prosapåstående avvisas trots samtidig brasklapp
    r_buller = Rapport(
        rapport_id="rap-gap6",
        niva=1,
        amne="buller",
        projekt="demokvarteret",
        titel="Buller gap6",
        skapad="2026-12-03T00:00:00Z",
        fragor=("BU-01",),
        korningar=(),
        mottagare=(),
        pastaenden=(),
        kartor=(),
        metoder=(),
        metodnotis={},
        dataklass="oppen",
        handelser=(),
    )
    underlag_buller = _syntetiskt_underlag(
        "karna:buller.nord2000", nyckel="laeq_max_dba", varde=64.2
    )
    for falsk_nord in (
        "Buller skiss, ej Nord2000-konformt. Resultatet är fullt Nord2000-konformt.",
        "Buller skiss, ej Nord2000-konformt. Modellen är fullt Nord2000-konform.",
        "Buller skiss, NORD2000_KONFORM = False. Resultatet är Nord2000-konformt.",
        "Buller skiss, ej Nord2000-konformt. Detta är en Nord2000-konform modell.",
        "Buller skiss, ej Nord2000-konformt. Beräkningen är konform med Nord2000.",
    ):
        fel_b = _bullertext(r_buller, falsk_nord)
        assert any("Nord2000-konformt" in f for f in fel_b), (falsk_nord, fel_b)
        with pytest.raises(RapportKontrollFel, match="Nord2000-konformt"):
            kontrollera_rapport(falsk_nord, underlag_buller)

    for giltig_nord in (
        "Buller skiss, ej Nord2000-konformt.",
        "Buller skiss, inte Nord2000-konformt. Saknat underlag: Nord2000-konform meteorologisk årsmedelviktning samt Lden-viktning (dag/kväll/natt).",
        "Buller skiss. Beräkningen är inte Nord2000-konform (NORD2000_KONFORM = False). Saknat underlag: Konform Nord2000-beräkning.",
        "Buller skiss. Beräkningen är inte i dagsläget Nord2000-konform.",
    ):
        assert _bullertext(r_buller, giltig_nord) == [], giltig_nord
        assert kontrollera_rapport(giltig_nord, underlag_buller).godkand is True
        har_avs, har_falsk = bedom_nord2000_brasklapp(giltig_nord)
        assert (har_avs, har_falsk) == (True, False), giltig_nord

    # Gap 7 (Iter 3): adverbiella fraser före Nord2000-konform + kedjade modaler i luftfel
    for falsk_adv in (
        "Buller skiss, ej Nord2000-konformt. Beräkningen är i dagsläget Nord2000-konform.",
        "Buller skiss, ej Nord2000-konformt. Modellen är i nuläget konform med Nord2000.",
        "Buller skiss, ej Nord2000-konformt. Resultatet blir i praktiken Nord2000-konformt.",
    ):
        fel_adv = _bullertext(r_buller, falsk_adv)
        assert any("Nord2000-konformt" in f for f in fel_adv), (falsk_adv, fel_adv)
        with pytest.raises(RapportKontrollFel, match="Nord2000-konformt"):
            kontrollera_rapport(falsk_adv, underlag_buller)

    for otillaten_kedja in (
        "Floden skulle kunna beräkna halten.",
        "Floden skulle kunna räkna ut halten.",
        "Floden skulle kunna ha modellerat spridningen.",
        "Det lokala haltbidraget skulle kunna beräknas i Floden.",
    ):
        fel_k = luftfel(p_mkn, otillaten_kedja)
        assert any("given timserie" in f for f in fel_k), (otillaten_kedja, fel_k)

    for tillaten_kedja in (
        "Floden skulle inte kunna beräkna halten.",
        "Det lokala haltbidraget skulle kunna beräknas i ett annat verktyg.",
    ):
        assert luftfel(p_mkn, tillaten_kedja) == [], tillaten_kedja
