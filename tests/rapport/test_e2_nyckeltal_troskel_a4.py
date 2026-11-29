# ruff: noqa: E501
"""Tester för Etapp 2 (A3, A4, F10) och Etapp 1C rapportstöd (skyfall_troskel_m).

Verifierar:
- A3: `omrade.projektomrade` auto-registreras ur `projekt.json` (`avgransning_polygon_3011` /
  `avgransning_3011`) separat från `omrade.hela_omradet`,
- A3: sida 1:s nyckeltal visar förslagets påverkan inom projektområdet först, därefter
  översvämmad markyta ≥ 20 cm (eller vald tröskel) och största djup inom projektområdet, i både
  `utredning` (`Marginaltal`) och `protokoll` (`Nyckeltalsrad` + `Faktaruta`),
- F10: deterministisk schaktflagga när markhöjd < −1,0 m RH 2000 (ex. −7,06 m / 6,87 m) så att
  schakt aldrig sätts som rubrikdjup och flaggas sakligt i sammanfattningen,
- Etapp 1C: `skyfall_troskel_m` (0,02–5,0 m) renderar en extra spårbar riskkarta transparent under
  tröskeln, spårbara belägg (`yta_over_troskel_m2`, `antal_byggnader_over_troskel`), med i både PDF
  och DOCX och `9/9` i `skisskontroll`, för både jämförelse och `lage_idag`,
- A4 (F9): `volymfel_rel` flyttad till tekniska bilagan, `"mycket hög precision"` borta och spärrad
  i `skisskontroll`, SK-10 redovisar verklig indata- och metodosäkerhet.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from rapport.belaggskalla import (
    PROJEKTOMRADE_NAMN,
    SCHAKT_MARKHOJD_GRANS_M,
    FlodenBelaggKalla,
    SkyfallsTroskelytor,
    detektera_schakt_artefakt,
)
from rapport.figurer import (
    bygg_skyfall_troskel_stil,
    formatera_troskel_text,
    klassificera_skyfall_troskel_rgba,
    rendera_skyfall_troskelkarta,
)
from rapport.installningar import InstallningsFel, RapportInstallningar, tillampa
from rapport.pastaende import PastaendeFel
from rapport.referensflode import gardens_mottagare, pastaenden
from rapport.skissmall import (
    Faktaruta,
    Marginaltal,
    Nyckeltalsrad,
    _bygg_faktaruta,
    _bygg_nyckeltalsrad,
    bygg_bilagedokument,
    bygg_dokument,
    dokumentets_text,
    huvudtext,
)
from rapport.skissrapport import PlanerarFigurer, Rapport
from rapport.sprak import ENGELSKA_ORD, SBK_FORBJUDET
from rapport.webbflode import skyfall_pastaenden
from tests.demovarld.test_demo import Demo
from tests.rapport.test_skissrapport import Miljo, _norm, _text_docx, _text_pdf
from testsvit.k1_io import GeoTransformInfo


@pytest.fixture(scope="module")
def m(demo: Demo, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Miljo]:
    yield Miljo(demo, tmp_path_factory.mktemp("e2_rapport"))


def _full(m: Miljo, **over: Any) -> Rapport:
    r = m.ny_rapport(**over)
    for kw in pastaenden(sprakprofil=r.installningar.sprakprofil):
        m.rt.lagg_till_pastaende(r.rapport_id, forfattare="referensflode", **kw)
    return m.rt.hamta(r.rapport_id)


# ------------------------------------------------------------------ 1. Inställningar & RGBA (1C)


def test_skyfall_troskel_installning_validering(tmp_path: Path) -> None:
    bas = RapportInstallningar()
    assert bas.skyfall_troskel_m is None

    for ok_in, vantad in ((0.20, 0.20), (0.02, 0.02), (5.0, 5.0), ("0,25", 0.25), ("", None), (None, None)):
        ny = tillampa(bas, {"skyfall_troskel_m": ok_in}, tmp_path)
        assert ny.skyfall_troskel_m == vantad
        assert RapportInstallningar.fran_dict(ny.till_dict()) == ny

    for fel_in in (0.01, 5.01, -0.2, 0.0, True, "ej_tal", float("nan")):
        with pytest.raises(InstallningsFel):
            tillampa(bas, {"skyfall_troskel_m": fel_in}, tmp_path)


def test_troskelkarta_rgba_transparent_under_troskel() -> None:
    arr = np.array(
        [
            [0.0, 0.19, 0.20, 0.45],
            [0.10, np.nan, 0.25, 0.80],
        ],
        dtype=np.float64,
    )
    tak = np.array([[False, False, False, True], [False, False, False, False]], dtype=bool)
    rgba = klassificera_skyfall_troskel_rgba(arr, 0.20, byggnad_mask=tak)
    assert rgba.shape == (2, 4, 4)
    # Strikt transparent under 0,20 m, vid NaN och på byggnadstak
    assert rgba[0, 0, 3] == 0
    assert rgba[0, 1, 3] == 0
    assert rgba[1, 0, 3] == 0
    assert rgba[1, 1, 3] == 0
    assert rgba[0, 3, 3] == 0  # tak
    # Synliga färglagda celler ≥ 0,20 m på mark
    assert rgba[0, 2, 3] > 0
    assert rgba[1, 2, 3] > 0
    assert rgba[1, 3, 3] > 0
    assert formatera_troskel_text(0.20) == "20 cm"
    assert formatera_troskel_text(1.5) == "1,5 m"
    stil = bygg_skyfall_troskel_stil(0.20)
    assert stil.klasser[0].min_varde == pytest.approx(0.20)
    img = rendera_skyfall_troskelkarta(arr, 0.20, byggnad_mask=tak)
    assert img.size[0] > 100 and img.size[1] > 100


# ------------------------------------------------------------------ 2. A3: projektomrade & KPI-ordning


def test_projektomrade_polygon_lases_deterministiskt_ur_projekt_json(tmp_path: Path) -> None:
    proj_rot = tmp_path / "projekt"
    # 1. avgransning_polygon_3011 (GeoJSON Polygon)
    p1 = proj_rot / "haga-poly"
    p1.mkdir(parents=True)
    (p1 / "projekt.json").write_text(
        json.dumps(
            {
                "projekt_id": "haga-poly",
                "avgransning_polygon_3011": {
                    "type": "Polygon",
                    "coordinates": [[[100.0, 200.0], [160.0, 200.0], [160.0, 250.0], [100.0, 250.0], [100.0, 200.0]]],
                },
            }
        ),
        encoding="utf-8",
    )
    # 2. avgransning_3011 (bbox [x0, y0, x1, y1])
    p2 = proj_rot / "haga-bbox"
    p2.mkdir(parents=True)
    (p2 / "projekt.json").write_text(
        json.dumps({"projekt_id": "haga-bbox", "avgransning_3011": [10.0, 20.0, 50.0, 60.0]}),
        encoding="utf-8",
    )

    fake_tjanst = SimpleNamespace(
        fragor=SimpleNamespace(projektrot=proj_rot),
        app=SimpleNamespace(projektmapp=proj_rot),
    )
    kalla = FlodenBelaggKalla(fake_tjanst)  # type: ignore[arg-type]
    assert kalla.projektomrade_polygon("k-1", projekt="haga-poly") == (
        (100.0, 200.0),
        (160.0, 200.0),
        (160.0, 250.0),
        (100.0, 250.0),
    )
    assert kalla.projektomrade_polygon("k-2", projekt="haga-bbox") == (
        (10.0, 20.0),
        (50.0, 20.0),
        (50.0, 60.0),
        (10.0, 60.0),
    )


def test_projektomrade_autoregistreras_ur_projekt_json_och_bevarar_hela_omradet(
    m: Miljo, monkeypatch: pytest.MonkeyPatch
) -> None:
    res = m.rt.kalla._resultat("demo-vatten")  # noqa: SLF001
    u = res["lager"][0]["utbredning"]
    x0, y0, x1, y1 = float(u["x_min"]), float(u["y_min"]), float(u["x_max"]), float(u["y_max"])
    # Projektpolygon som täcker en inre del av rastret
    dx, dy = (x1 - x0) * 0.2, (y1 - y0) * 0.2
    proj_poly = (
        (x0 + dx, y0 + dy),
        (x1 - dx, y0 + dy),
        (x1 - dx, y1 - dy),
        (x0 + dx, y1 - dy),
    )
    monkeypatch.setattr(
        type(m.rt.kalla),
        "projektomrade_polygon",
        lambda self, korning_id, *, projekt=None: proj_poly,
    )

    r = m.rt.skapa(
        projekt="demokvarteret",
        amne="skyfall",
        korningar=["demo-vatten"],
        mottagare=[gardens_mottagare()],
        installningar={"skyfall_troskel_m": 0.20},
    )
    assert PROJEKTOMRADE_NAMN in r.mottagare_per_namn
    assert "garden" in r.mottagare_per_namn
    assert r.mottagare_per_namn[PROJEKTOMRADE_NAMN].beskrivning == "projektområdet"

    adresser = set(m.rt.adresser(r))
    assert "omrade.projektomrade.skyfall.efter.max_djup.max" in adresser
    assert "omrade.projektomrade.skyfall.efter.max_djup.yta_over_troskel_m2" in adresser
    assert "omrade.projektomrade.skyfall.efter.max_djup.antal_byggnader_over_troskel" in adresser
    assert "omrade.projektomrade.skillnad.skyfall_max_djup_efter_minus_fore.max_okning" in adresser
    assert "omrade.projektomrade.skillnad.skyfall_max_djup_efter_minus_fore.yta_okning_m2" in adresser
    assert "omrade.hela_omradet.skyfall.efter.max_djup.yta_over_troskel_m2" in adresser

    b_proj = m.rt.kalla.hamta(
        "omrade.projektomrade.skyfall.efter.max_djup.yta_over_troskel_m2",
        "demo-vatten",
        r.mottagare_per_namn,
        skyfall_troskel_m=0.20,
    )
    b_hela = m.rt.kalla.hamta(
        "omrade.hela_omradet.skyfall.efter.max_djup.yta_over_troskel_m2",
        "demo-vatten",
        r.mottagare_per_namn,
        skyfall_troskel_m=0.20,
    )
    assert b_proj.mottagare == "projektområdet"
    assert b_proj.varde <= b_hela.varde + 1e-6
    assert b_proj.fil.endswith("max_djup.tif") and b_proj.fil_sha256 is not None

    # Påståenden med omrade.projektomrade + omrade.hela_omradet ska klara 9/9-kontroll
    for kw in pastaenden(sprakprofil="sbk"):
        m.rt.lagg_till_pastaende(r.rapport_id, forfattare="referensflode", **kw)
    m.rt.lagg_till_pastaende(
        r.rapport_id,
        fraga_id="SK-01",
        status="visat",
        fordjupning="ja",
        mottagare="projektomrade",
        text=(
            "Inom projektområdet uppgår markytan med vatten över tröskeln till "
            "{{matt:omrade.projektomrade.skyfall.efter.max_djup.yta_over_troskel_m2}} och "
            "antalet berörda byggnader till "
            "{{matt:omrade.projektomrade.skyfall.efter.max_djup.antal_byggnader_over_troskel|enhet=nej}}."
        ),
        belagg=[
            "omrade.projektomrade.skyfall.efter.max_djup.yta_over_troskel_m2",
            "omrade.projektomrade.skyfall.efter.max_djup.antal_byggnader_over_troskel",
        ],
    )
    k = m.rt.kontrollera(r.rapport_id)
    assert k["godkand"], k

    # Sida 1 KPI-ordning i både utredning (Marginaltal) och protokoll (Nyckeltalsrad)
    r_klar = m.rt.hamta(r.rapport_id)
    dok_u = bygg_dokument(r_klar, m.rt)
    marg = next(b for b in dok_u.block if isinstance(b, Marginaltal))
    assert len(marg.tal) == 3
    assert "projektområdet" in marg.tal[0].etikett.lower() or "ökat djup" in marg.tal[0].etikett.lower()
    assert "20 cm" in marg.tal[1].etikett
    assert "största djup" in marg.tal[2].etikett.lower()

    m.rt.andra_installningar(r.rapport_id, {"disposition": "protokoll"})
    dok_p = bygg_dokument(m.rt.hamta(r.rapport_id), m.rt)
    nyck = next(b for b in dok_p.block if isinstance(b, Nyckeltalsrad))
    assert len(nyck.kort) == 4
    assert "ökat djup" in nyck.kort[0].etikett.lower()
    assert "20 cm" in nyck.kort[1].etikett
    assert "största djup" in nyck.kort[2].etikett.lower()
    assert nyck.kort[3].etikett == "Frågor att utreda"
    fakta = next(b for b in dok_p.block if isinstance(b, Faktaruta))
    assert fakta.punkter[0].startswith("Vad förslaget förändrar:")


# ------------------------------------------------------------------ 3. F10: schaktflagga


def test_schaktflagga_f10_extern_och_intern_mark_under_minus_1m_rh2000(m: Miljo) -> None:
    geo = GeoTransformInfo(
        bredd=10,
        hojd=10,
        x_min=100000.0,
        y_max=6500000.0,
        pixelstorlek_x=2.0,
        pixelstorlek_y=2.0,
        epsg=3011,
        dtype="float32",
    )
    mark_z = np.full((10, 10), 3.5, dtype=np.float64)
    djup = np.full((10, 10), 0.10, dtype=np.float64)
    # Normal lågpunkt på +3,5 m (0,42 m djup)
    djup[5, 5] = 0.42
    # Västlänkens byggschakt: −7,06 m RH 2000 med 6,87 m djup i hörnet
    mark_z[0, 0] = -7.06
    djup[0, 0] = 6.87

    sa = detektera_schakt_artefakt(djup, mark_z, geo)
    assert sa is not None
    assert sa.antal_celler == 1
    assert sa.min_markhojd_rh2000_m == pytest.approx(-7.06)
    assert sa.max_djup_m == pytest.approx(6.87)
    assert sa.yta_m2 == pytest.approx(4.0)

    # Projektmask som exkluderar hörncellen: inget schakt inom projektet
    pmask = np.zeros((10, 10), dtype=bool)
    pmask[3:8, 3:8] = True
    assert detektera_schakt_artefakt(djup, mark_z, geo, projekt_mask=pmask) is None

    # Normal mark över −1,0 m ger ingen flagga
    mark_ok = np.full((10, 10), SCHAKT_MARKHOJD_GRANS_M + 0.5, dtype=np.float64)
    assert detektera_schakt_artefakt(djup, mark_ok, geo) is None

    # Verifiera KPI + Faktaruta med intern schaktflagga: 6,87 m sätts ALDRIG som rubriktal
    r = _full(m, installningar={"disposition": "protokoll"})
    tr = SkyfallsTroskelytor(
        scenario="efter",
        max_djup_m=6.87,
        yta_over_0_1m_m2=120.0,
        yta_over_0_2m_m2=40.0,
        yta_over_0_3m_m2=16.0,
        cellstorlek_m=2.0,
        fil="skyfall/efter/max_djup.tif",
        fil_sha256="a" * 64,
    )
    pf_intern = PlanerarFigurer(
        trosklar_efter=tr,
        projekt_har_avgransning=True,
        projekt_yta_okning_m2=28.0,
        projekt_max_okning_m=0.14,
        projekt_cellstorlek_m=2.0,
        schakt_artefakt=sa,
        schakt_inom_projekt=True,
        projekt_max_djup_utan_schakt_m=0.42,
    )
    antal = {"ja": 6, "kan_inte_avgoras": 3, "nej": 6}
    kpi = _bygg_nyckeltalsrad(r, pf_intern, antal)
    assert kpi is not None
    djup_kort = next(k for k in kpi.kort if "största djup" in k.etikett.lower())
    assert "0,42" in djup_kort.varde
    assert "6,87" not in djup_kort.varde
    assert "schakt" in djup_kort.undertitel.lower()

    fakta = _bygg_faktaruta(r, pf_intern, antal)
    obs = next((p for p in fakta.punkter if p.startswith("Obs om höjdmodell:")), None)
    assert obs is not None
    assert "−7,06" in obs and "6,87" in obs and "byggschakt" in obs.lower()
    # SBK-språksäkerhet i varningstexten
    assert "_" not in obs
    assert "bedömer" not in obs.lower()
    for f_ord in SBK_FORBJUDET:
        assert f_ord not in obs.lower()

    # Externt schakt (utanför projektområdet): nyckeltal visar projektets djup och noterar externt schakt
    pf_extern = PlanerarFigurer(
        trosklar_efter=SkyfallsTroskelytor(
            scenario="efter",
            max_djup_m=0.42,
            yta_over_0_1m_m2=120.0,
            yta_over_0_2m_m2=40.0,
            yta_over_0_3m_m2=16.0,
            cellstorlek_m=2.0,
            fil="skyfall/efter/max_djup.tif",
            fil_sha256="a" * 64,
        ),
        projekt_har_avgransning=True,
        projekt_yta_okning_m2=28.0,
        projekt_max_okning_m=0.14,
        projekt_cellstorlek_m=2.0,
        schakt_artefakt=sa,
        schakt_inom_projekt=False,
    )
    kpi_e = _bygg_nyckeltalsrad(r, pf_extern, antal)
    assert kpi_e is not None
    djup_kort_e = next(k for k in kpi_e.kort if "största djup" in k.etikett.lower())
    assert "0,42" in djup_kort_e.varde
    assert "utanför" in djup_kort_e.undertitel.lower()
    fakta_e = _bygg_faktaruta(r, pf_extern, antal)
    obs_e = next((p for p in fakta_e.punkter if p.startswith("Obs om höjdmodell:")), None)
    assert obs_e is not None and "utanför projektområdet" in obs_e


# ------------------------------------------------------------------ 4. 1C: Tröskelkarta PDF/DOCX & 9/9


def test_troskelkarta_pdf_docx_sparbarhet_och_dynamisk_andring(m: Miljo) -> None:
    r = _full(m, installningar={"disposition": "utredning", "skyfall_troskel_m": 0.20})
    assert any(k.typ == "troskel" for k in r.kartor)
    tr_k = next(k for k in r.kartor if k.typ == "troskel")
    assert tr_k.meta["troskel_m"] == pytest.approx(0.20)
    assert "20 cm" in tr_k.bildtext

    k = m.rt.kontrollera(r.rapport_id)
    assert k["godkand"], k
    assert len(k["punkter"]) == 9 and all(p["godkand"] for p in k["punkter"])

    # Exportera både PDF och DOCX i utredningsläget
    pdf_fil = m.rt.exportera(r.rapport_id, "pdf")
    docx_fil = m.rt.exportera(r.rapport_id, "word")
    pdf_txt = _norm(" ".join(_text_pdf(pdf_fil)[1])).lower()
    docx_txt = _norm(_text_docx(docx_fil)).lower()
    assert "översvämmade ytor ≥ 20 cm" in pdf_txt
    assert "översvämmade ytor ≥ 20 cm" in docx_txt
    assert "vald tröskelkarta" in pdf_txt
    assert "vald tröskelkarta" in docx_txt

    # Även i protokoll-läget klarar den 9/9 och exporterar båda formaten
    m.rt.andra_installningar(r.rapport_id, {"disposition": "protokoll"})
    kp = m.rt.kontrollera(r.rapport_id)
    assert kp["godkand"], kp
    assert m.rt.exportera(r.rapport_id, "pdf").is_file()
    assert m.rt.exportera(r.rapport_id, "word").is_file()

    # Manipulation av tröskelkartans PNG fångas av skisskontroll (spårbarhet)
    png_fil = m.rt.arkiv.rapportmapp(r.rapport_id) / tr_k.fil
    orig = png_fil.read_bytes()
    try:
        png_fil.write_bytes(orig + b"tamper")
        k_bad = m.rt.kontrollera(r.rapport_id)
        assert not k_bad["godkand"]
        sp = next(p for p in k_bad["punkter"] if p["id"] == "sparbarhet")
        assert not sp["godkand"] and any(tr_k.kart_id in f for f in sp["fel"])
    finally:
        png_fil.write_bytes(orig)

    # Ändra tröskel via andra_installningar: 0,20 -> 0,30 -> None
    m.rt.andra_installningar(r.rapport_id, {"skyfall_troskel_m": 0.30})
    r30 = m.rt.hamta(r.rapport_id)
    tr30 = [k for k in r30.kartor if k.typ == "troskel"]
    assert len(tr30) == 1 and tr30[0].meta["troskel_m"] == pytest.approx(0.30)
    assert m.rt.kontrollera(r.rapport_id)["godkand"]

    m.rt.andra_installningar(r.rapport_id, {"skyfall_troskel_m": None})
    r_ingen = m.rt.hamta(r.rapport_id)
    assert not any(k.typ == "troskel" for k in r_ingen.kartor)
    assert m.rt.kontrollera(r.rapport_id)["godkand"]


# ------------------------------------------------------------------ 5. A4: volymfel_rel & precision (F9)


def test_a4_volymfel_endast_i_teknisk_bilaga_och_ingen_mycket_hog_precision(m: Miljo) -> None:
    for disp in ("utredning", "protokoll"):
        r = _full(m, installningar={"disposition": disp})
        dok = bygg_dokument(r, m.rt)
        ht = huvudtext(dok)
        ht_low = ht.lower()

        assert "mycket hög precision" not in ht_low
        assert "hög numerisk precision" not in ht_low
        assert "volymfel_rel" not in ht_low
        assert "relativa felet i beräkningens vattenbalans" not in ht_low
        assert "× 10" not in ht and "×\u00a010" not in ht
        # SK-10 och osäkerhetsavsnittet pratar om verklig osäkerhet
        assert "höjdmodell" in ht_low
        assert "ledningsavdrag" in ht_low
        assert "infiltration" in ht_low
        assert "klimatfaktor" in ht_low
        # SBK-renhet
        assert "_" not in ht
        for ord_ in ENGELSKA_ORD:
            assert f" {ord_} " not in f" {ht_low} "

        # Tekniska bilagan innehåller numerisk vattenbalans (volymfel_rel)
        bil_txt = (
            dokumentets_text(bygg_bilagedokument(r, m.rt))
            if disp == "utredning"
            else dokumentets_text(dok)
        )
        assert "Numerisk vattenbalans" in bil_txt
        assert "volymfel_rel" in bil_txt
        assert "mycket hög precision" not in bil_txt.lower()

    # Påstående med "mycket hög precision" vägras direkt
    r_test = m.ny_rapport()
    with pytest.raises(PastaendeFel, match="mycket hög precision"):
        m.rt.lagg_till_pastaende(
            r_test.rapport_id,
            fraga_id="SK-10",
            status="underlag_saknas",
            fordjupning="ja",
            text="Beräkningen har mycket hög precision i hela området.",
            saknat_underlag=["Känslighetsanalys saknas."],
        )


# ------------------------------------------------------------------ 6. läget idag + tröskel + 9/9


def test_lage_idag_skyfall_med_troskel_klarar_9_av_9_i_bada_dispositioner(m: Miljo) -> None:
    kv = m.app.kartverktyg
    svar = kv.kor_lage_idag("demokvarteret", ["vatten.skyfall"])
    kid = str(svar["fragor"][0]["korning"]["korning_id"])
    slut = time.monotonic() + 180
    while m.app.fragor.korning_status(kid)["status"] not in ("klar", "fel"):
        assert time.monotonic() < slut
        time.sleep(0.2)
    assert m.app.fragor.korning_status(kid)["status"] == "klar"

    for disp in ("utredning", "protokoll"):
        r = m.rt.skapa(
            projekt="demokvarteret",
            amne="skyfall",
            korningar=[kid],
            installningar={"disposition": disp, "skyfall_troskel_m": 0.20},
        )
        assert any(k.typ == "troskel" for k in r.kartor)
        for kw in skyfall_pastaenden(r, demo=False, regn_ur_idf=True):
            m.rt.lagg_till_pastaende(r.rapport_id, forfattare="referensflode", **kw)
        kontroll = m.rt.kontrollera(r.rapport_id)
        assert kontroll["godkand"], kontroll
        dok = bygg_dokument(m.rt.hamta(r.rapport_id), m.rt)
        ht = huvudtext(dok)
        assert "volymfel_rel" not in ht.lower()
        assert "översvämmade ytor ≥ 20 cm på marken i läget idag" in ht.lower()
        assert "i alternativet nuläge" not in ht.lower()
        assert m.rt.exportera(r.rapport_id, "pdf").is_file()
        assert m.rt.exportera(r.rapport_id, "word").is_file()
