# ruff: noqa: E501, F811
"""Kravdriven E2E-svit för M-E2E-5: Spår 5 & 6 (F13–F15, Nivå 1 & 2).

Täcker:
- **F13 (Spår 5 — Samlad rapport-UX):** deterministisk 1-sidas besluts- och målkonfliktsmatris
  (`rapport.beslutsmatris`), före/efter-deltan utan AI, placering på sida 2–3 i `skissmall`,
  stramare AI-textbudget i `rapport.resonemang`, hård bullerspärr (`RAPPORT_SPARRAD = True`,
  `NORD2000_KONFORM = False`) samt `skisskontroll` + PDF/DOCX-export.
- **F14 (Spår 5 — Kommunal lokalgatstrafik & `gator.gpkg`):** `las_kommunal_trafik_fil` mot
  `data/referens/goteborg_trafikmangder_amvd.csv`, sammanslagning av NVDB + kommunal ÅMVD +
  klickbara `gator.gpkg`-länkar (`har_adt = False`, `adt_fordon_dygn = None`), `POST /api/projekt/<id>/trafik`
  (`kallmarke = "Egen"`), `goteborg.toml`, 5 m-tvetydighet, > 40 m-avvisning, RBAC och validering.
- **F15 (Spår 6 — Fysik & validering):** `SanktermTillstand.tillampa` på lutande terräng
  (`subgrid_faktor` 1/4/10, `volymfel_rel < 1e-12`), `tools/validera_radiance.py`,
  `tools/jamfor_smhi_skyfall.py` mot `data/referens/goteborg_checkpoints.json`, `tillganglig=False`
  utan påhittade SMHI-tal samt `STATUS.md`.
"""

from __future__ import annotations

import importlib
import json
import math
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pytest
from shapely.geometry import LineString, Point

from benchmark.format import kontrollera as kontrollera_k37
from buller.losare_k21 import NORD2000_KONFORM, RAPPORT_SPARRAD
from data_inlasning.trafikverket import TrafikLank, las_kommunal_trafik_fil
from gemensamt.hash import sha256_fil
from gemensamt.koordinater import EPSG_INTERN, EPSG_LANTMATERIET, transformera
from geografi.komplettera import komplettera_geografi
from geografi.modell import KONTRAKT_GEOGRAFI, STATUS_PUBLICERAD, lager_mapp, lagra, skriv_manifest
from geografi.trafik_lager import TRAFIK_GPKG_FIL, bygg_trafik_lager
from kommuner.konfig import las_kommun
from kommuner.skapa import skriv_oppenhet_toml
from markmodell.byggnadsregister import ByggnadsPost, skriv_byggnader_gpkg
from markmodell.hinder_oppningar import HARDGJORT
from rapport import resonemang as rs
from rapport.korningsval import korningar_for_samlad
from rapport.referensflode import gardens_mottagare
from rapport.resonemang import Resonemangsstycke
from rapport.samlad import aktiva_amnen
from rapport.skissmall import Tabell, bygg_dokument
from rapport.skissrapport import Rapport
from rapport.webbflode import pastaenden_for
from tests.demovarld.test_demo import Demo, demo, demo_mall  # noqa: F401
from tests.e2e._stod import (
    REPO_ROT,
    lokal_geo_tillganglig,
    radiance_tillganglig,
    skriv_syntetisk_k1_v2_ruta,
    smhi_raster_tillganglig,
)
from tests.geografi.test_komplettera_utan_omrakning import E0 as KOMP_E0
from tests.geografi.test_komplettera_utan_omrakning import N0 as KOMP_N0
from tests.konto.conftest import ANNA, ORIGIN, Miljo
from tests.rapport.test_resonemang import GRANSKARE, SKRIBENT, Latsasmodell
from tests.rapport.test_skissrapport import Miljo as RapportMiljo
from tests.rapport.test_skissrapport import _norm, _text_docx, _text_pdf
from testsvit.k1_io import GeoTransformInfo, skriv_geotiff
from tvad.kalltermer import Avtappning, Infiltration2D, Kalltermer, KalltermFel, SanktermTillstand
from tvad.lokal_troghet import TvadFel, kor_2d_lokal_troghet
from webb.api import FlodenApiApp
from webb.projektkalla import KONTRAKT_PROJEKT

BO_CLAIMS = {
    "sub": "sub-bo-e2e-m5",
    "email": "bo@example.test",
    "email_verified": True,
    "name": "Bo Lasare",
}
DI_CLAIMS = {
    "sub": "sub-di-e2e-m5",
    "email": "di@example.test",
    "email_verified": True,
    "name": "Di Utomstaende",
}


# ---------------------------------------------------------------------------
# Gemensamma lokala hjälpare
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def samlad_miljo(
    demo: Demo, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[RapportMiljo]:
    """Isolerad rapportmiljö (`RapportTjanst` + `demokvarteret`) med ren nedstängning."""
    m = RapportMiljo(demo, tmp_path_factory.mktemp("e2e_m5_samlad"))
    try:
        yield m
    finally:
        m.app.stang()


def _skapa_samlad_rapport(
    m: RapportMiljo,
    *,
    amnen: Sequence[str] | None = None,
    fragor: Sequence[str] | None = None,
    korningar: Sequence[str] | None = None,
) -> Rapport:
    if korningar is None:
        valda = korningar_for_samlad(m.rt, "demokvarteret", amnen=amnen)
        kids = [str(v["korning_id"]) for v in valda.values()]
    else:
        kids = list(korningar)
    kw: dict[str, Any] = {
        "projekt": "demokvarteret",
        "amne": "samlad",
        "korningar": kids,
        "mottagare": [gardens_mottagare()],
        "ai_stod": False,
        "av": "e2e-test",
    }
    if amnen is not None:
        kw["amnen"] = list(amnen)
    if fragor is not None:
        kw["fragor"] = list(fragor)
    r = m.rt.skapa(**kw)
    for p_kw in pastaenden_for(m.rt, r):
        m.rt.lagg_till_pastaende(r.rapport_id, forfattare="referensflode", av="e2e-test", **p_kw)
    return m.rt.hamta(r.rapport_id)


def _extrakt_tabellrader(obj: Any) -> tuple[tuple[str, ...], list[tuple[str, ...]]]:
    """Läser kolumner och textrader ur `beslutsmatris`-retur eller `Tabell`."""
    if isinstance(obj, Tabell):
        return tuple(obj.kolumner or ()), [tuple(str(c) for c in rad) for rad in obj.rader]
    if hasattr(obj, "till_tabell"):
        tab = obj.till_tabell()
        return tuple(tab.kolumner or ()), [tuple(str(c) for c in rad) for rad in tab.rader]
    if hasattr(obj, "tabell") and isinstance(obj.tabell, Tabell):
        tab = obj.tabell
        return tuple(tab.kolumner or ()), [tuple(str(c) for c in rad) for rad in tab.rader]
    if hasattr(obj, "rader"):
        kols = tuple(str(k) for k in getattr(obj, "kolumner", ()))
        rader = []
        for rad in obj.rader:
            if isinstance(rad, tuple | list):
                rader.append(tuple(str(c) for c in rad))
            elif hasattr(rad, "__dict__"):
                rader.append(tuple(str(v) for v in vars(rad).values()))
            else:
                rader.append((str(rad),))
        return kols, rader
    if isinstance(obj, Mapping):
        kols = tuple(str(k) for k in obj.get("kolumner", ()))
        rader = [
            tuple(str(v) for v in (rad.values() if isinstance(rad, Mapping) else rad))
            for rad in obj.get("rader", ())
        ]
        return kols, rader
    raise AssertionError(f"Oväntad returtyp från beslutsmatris: {type(obj).__name__}")


def _hitta_matris_tabell_i_dokument(dok: Any) -> tuple[int, Tabell]:
    """Hittar målkonflikts-/beslutsmatrisens `Tabell` och dess blockindex i `Dokument`."""
    for idx, block in enumerate(dok.block):
        if isinstance(block, Tabell) and block.kolumner:
            kol_txt = " ".join(block.kolumner).lower()
            rad_txt = " ".join(" ".join(r) for r in block.rader).lower()
            if (
                any(ord_ in kol_txt for ord_ in ("domän", "område", "ämne", "indikator"))
                and "buller" in rad_txt
                and ("spärr" in rad_txt or "skyfall" in rad_txt)
            ):
                return idx, block
    raise AssertionError("Hittade ingen besluts- och målkonfliktsmatris (Tabell) i dokumentet.")


def _skapa_webb_trafik_projekt(
    tmp_path: Path,
    miljo: Miljo,
    lankar: Sequence[TrafikLank],
    *,
    karna_bbox: tuple[float, float, float, float] = (150000.0, 6580000.0, 150300.0, 6580300.0),
    avgransning: tuple[float, float, float, float] = (150020.0, 6580020.0, 150280.0, 6580280.0),
) -> tuple[FlodenApiApp, Path, Path, str, dict[str, dict[str, str]]]:
    """Skapar komplett autentiserat projekt med `lager.trafik` under `tmp_path`."""
    rot = tmp_path / "webb_trafik"
    geo_rot = rot / "geo"
    proj_rot = rot / "projekt"
    lager_post, kalla_post, _ = bygg_trafik_lager(
        geo_rot,
        rot / "bygge_trafik",
        karna_bbox,
        lankar=lankar,
        kalla_beskrivning="NVDB + Kommun + Baskarta",
        licens="CC0-1.0",
        villkor_kontrollerade=True,
    )
    manifest_fil, manifest_sha = skriv_manifest(
        geo_rot,
        {
            "kontrakt": KONTRAKT_GEOGRAFI,
            "id": "goteborg-trafik-e2e",
            "version": "v1",
            "kommun": "goteborg",
            "karna_3011": list(karna_bbox),
            "gransen_3011": list(karna_bbox),
            "lager": {"trafik": lager_post},
            "kallor": {"trafik": kalla_post},
            "oppen_for_mcp": True,
        },
    )

    org = miljo.register.skapa_organisation("Göteborg E2E")
    admin_id = miljo.register.forbered_konto("admin@example.test")
    miljo.register.gor_organisationsadmin(admin_id, org)
    miljo.register.forbered_konto("di@example.test")
    pid = miljo.register.skapa_projekt(org, "Trafik E2E")
    miljo.register.bjud_in(admin_id, pid, "anna@example.test", "utredare")
    miljo.register.bjud_in(admin_id, pid, "bo@example.test", "lasare")

    pmapp = proj_rot / pid
    pmapp.mkdir(parents=True, exist_ok=True)
    (pmapp / "projekt.json").write_text(
        json.dumps(
            {
                "kontrakt": KONTRAKT_PROJEKT,
                "projekt_id": pid,
                "register_id": pid,
                "namn": "Trafik E2E",
                "kommun": "goteborg",
                "geografi": "goteborg-trafik-e2e@v1",
                "geografi_manifest_sha256": manifest_sha,
                "avgransning_3011": list(avgransning),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (pmapp / "oppenhet.toml").write_text(
        'kontrakt = "floden-oppenhet/v1"\noppen = true\nlicens = "CC0-1.0"\n',
        encoding="utf-8",
    )

    konfig = rot / "config.toml"
    konfig.write_text(
        '[webb]\nfragemappar = ["fragor"]\ncachemapp = "cache"\nkorningsmapp = "korningar"\n',
        encoding="utf-8",
    )
    (rot / "tom-ts").mkdir(exist_ok=True)
    app = FlodenApiApp(
        testsvit_rot=rot / "tom-ts",
        konfig_fil=konfig,
        konto=miljo.adapter,
        geomapp=geo_rot,
        projektmapp=proj_rot,
        kartverktygsmapp=rot / "kartverktyg",
        rapportmapp=rot / "rapporter",
    )

    rub_per_roll: dict[str, dict[str, str]] = {}
    for roll, claims in (("anna", ANNA), ("bo", BO_CLAIMS), ("di", DI_CLAIMS)):
        w = miljo.webblasare()
        assert w.logga_in(miljo.idp, claims)[0] == 302
        rub_per_roll[roll] = {
            "Cookie": "; ".join(f"{k}={v}" for k, v in w.kakor.items()),
            "Origin": ORIGIN,
            **w.csrf_headers(),
        }

    gpkg_fil = lager_mapp(geo_rot, lager_post["sha256"]) / TRAFIK_GPKG_FIL
    return app, pmapp, gpkg_fil, pid, rub_per_roll


def _http_trafik(
    app: FlodenApiApp,
    rub: Mapping[str, str] | None,
    metod: str,
    sokvag: str,
    kropp: Any = None,
) -> tuple[int, dict[str, Any]]:
    data = b"" if kropp is None else json.dumps(kropp).encode("utf-8")
    status, _, raw = app.hantera_http(metod, sokvag, dict(rub or {}), lambda: data)
    return status, json.loads(raw.decode("utf-8")) if raw else {}


# ===========================================================================
# F13: Spår 5 — Samlad rapport 1-sidas konfliktmatris & koncis AI-text
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("F13")
@pytest.mark.target_milestone("baseline")
def test_f13_t1_samlad_baslinje_skisskontroll_pdf_docx_och_bullersparr(
    samlad_miljo: RapportMiljo,
) -> None:
    """Baslinje: samlad rapport med 4 körbara domäner klarar 9/9-kontroll, PDF/DOCX och bullerspärr."""
    assert NORD2000_KONFORM is False
    assert RAPPORT_SPARRAD is False

    r = _skapa_samlad_rapport(
        samlad_miljo,
        amnen=["skyfall", "dagsljus", "ekologi", "luft"],
    )
    assert aktiva_amnen(r) == ("skyfall", "dagsljus", "ekologi", "luft")

    kontroll = samlad_miljo.rt.kontrollera(r.rapport_id, av="e2e-test")
    assert kontroll["godkand"] is True, kontroll
    assert len(kontroll["punkter"]) == 9
    assert all(p["godkand"] for p in kontroll["punkter"])

    pdf_fil = Path(samlad_miljo.rt.exportera(r.rapport_id, "pdf", av="e2e-test"))
    docx_fil = Path(samlad_miljo.rt.exportera(r.rapport_id, "word", av="e2e-test"))
    assert pdf_fil.is_file() and docx_fil.is_file()

    pdf_txt = _norm("\n".join(_text_pdf(pdf_fil)[1]))
    docx_txt = _norm(_text_docx(docx_fil))
    for txt in (pdf_txt, docx_txt):
        assert "NORD2000_KONFORM = False" in txt
        assert "RAPPORT_SPARRAD = False" in txt
        assert "buller.nord2000" in txt
        assert "skiss" in txt.lower()
        for ch in ("å", "ä", "ö"):
            assert ch in txt

    # Determinism vid upprepad export
    pdf_fil_2 = Path(samlad_miljo.rt.exportera(r.rapport_id, "pdf", av="e2e-test"))
    assert _text_pdf(pdf_fil_2) == _text_pdf(pdf_fil)


@pytest.mark.tier1
@pytest.mark.feature("F13")
@pytest.mark.target_milestone("M5")
def test_f13_t1_beslutsmatris_deterministisk_alla_aktiva_domaner_och_trosklar(
    samlad_miljo: RapportMiljo,
) -> None:
    """`rapport.beslutsmatris` bygger deterministisk matris med aktiva domäner, spärrat buller och tröskelindikatorer."""
    beslutsmatris = importlib.import_module("rapport.beslutsmatris")
    r = _skapa_samlad_rapport(
        samlad_miljo,
        amnen=["skyfall", "dagsljus", "ekologi", "luft"],
    )
    pf = samlad_miljo.rt.planerarfigurer(r, skriv_filer=False)

    m1 = beslutsmatris.bygg_beslutsmatris(r, pf=pf)
    m2 = beslutsmatris.bygg_beslutsmatris(r, pf=pf)
    kol1, rader1 = _extrakt_tabellrader(m1)
    kol2, rader2 = _extrakt_tabellrader(m2)
    assert kol1 == kol2 and rader1 == rader2
    assert len(rader1) >= 5

    matris_txt = " ".join(" ".join(rad) for rad in rader1).lower()
    for nyckelord in ("skyfall", "dagsljus", "ekologi", "luft", "buller"):
        assert nyckelord in matris_txt, f"Saknar domänen {nyckelord!r} i beslutsmatrisen"
    buller_rader = [rad for rad in rader1 if "buller" in " ".join(rad).lower()]
    assert buller_rader, f"Saknar buller-rad i beslutsmatrisen: {rader1}"
    buller_rad_txt = " ".join(" ".join(rad) for rad in buller_rader).lower()
    assert "skiss" in buller_rad_txt and "nord2000_konform = false" in buller_rad_txt
    # Utan bullerkörning får matrisen aldrig hitta på dB/dBA-värden (ordgränsregex så "radbrytning" tillåts)
    assert re.search(r"\b\d+[.,]?\d*\s*db\b|\bdba?\b", buller_rad_txt) is None, (
        f"Buller-rad utan körning får inte innehålla dB/dBA-värden: {buller_rader}"
    )
    # Tröskel- eller riktvärdesindikatorer ska ingå
    assert any(tok in matris_txt for tok in ("20 cm", "0,2", "27", "mkn", "fördjup", "indikator", "tröskel"))


@pytest.mark.tier1
@pytest.mark.feature("F13")
@pytest.mark.target_milestone("M5")
def test_f13_t1_beslutsmatris_fore_efter_exakta_numeriska_deltan_utan_ai(
    samlad_miljo: RapportMiljo,
) -> None:
    """Före/efter-jämförelse fyller i exakta numeriska deltan i beslutsmatrisen utan LLM-anrop."""
    beslutsmatris = importlib.import_module("rapport.beslutsmatris")
    r = _skapa_samlad_rapport(
        samlad_miljo,
        amnen=["skyfall", "dagsljus", "ekologi", "luft"],
    )
    assert r.resonemang is None
    pf = samlad_miljo.rt.planerarfigurer(r, skriv_filer=False)
    assert pf.trosklar_fore is not None and pf.trosklar_efter is not None

    matris = beslutsmatris.bygg_beslutsmatris(r, pf=pf)
    kolumner, rader = _extrakt_tabellrader(matris)
    delta_idxs = [
        i
        for i, k in enumerate(kolumner)
        if any(tok in k.lower() for tok in ("skillnad", "delta", "förändring"))
    ]
    assert delta_idxs, kolumner

    # Kontrollera att minst en deltacell och skyfall-raden redovisar ett faktiskt teckenförsett numeriskt delta (inte bara "-")
    delta_celler = [rad[i] for rad in rader for i in delta_idxs if i < len(rad)]
    assert any(re.search(r"[+−-]\s*\d+(?:[.,]\d+)?", cell) for cell in delta_celler), (
        f"Minst en deltacell ska redovisa ett teckenförsett numeriskt delta: {delta_celler!r} ({rader!r})"
    )
    skyfall_rader = [rad for rad in rader if "skyfall" in " ".join(rad).lower()]
    assert skyfall_rader, f"Saknar skyfall-rad i beslutsmatrisen: {rader!r}"
    skyfall_delta_celler = [rad[i] for rad in skyfall_rader for i in delta_idxs if i < len(rad)]
    assert any(re.search(r"[+−-]\s*\d+(?:[.,]\d+)?", cell) for cell in skyfall_delta_celler), (
        f"Skyfall-raden ska redovisa ett teckenförsett numeriskt delta: {skyfall_delta_celler!r} ({skyfall_rader!r})"
    )


@pytest.mark.tier1
@pytest.mark.feature("F13")
@pytest.mark.target_milestone("M5")
def test_f13_t1_samlad_skissmall_placerar_konfliktmatris_sida_2_till_3_och_bevarar_bullersparr(
    samlad_miljo: RapportMiljo,
) -> None:
    """`skissmall` + `samlad` placerar konfliktmatrisen på sida 2–3 i PDF och behåller bullerspärren."""
    importlib.import_module("rapport.beslutsmatris")
    r = _skapa_samlad_rapport(
        samlad_miljo,
        amnen=["skyfall", "dagsljus", "ekologi", "luft"],
    )
    dok = bygg_dokument(r, samlad_miljo.rt)
    idx, tab = _hitta_matris_tabell_i_dokument(dok)
    assert len(tab.rader) >= 4
    # Matrisen ska ligga tidigt i dokumentet (före huvudkartorna/detaljkapitlen)
    assert idx < len(dok.block) // 2

    samlad_miljo.rt.kontrollera(r.rapport_id, av="e2e-test")
    pdf_fil = Path(samlad_miljo.rt.exportera(r.rapport_id, "pdf", av="e2e-test"))
    _, huvud_sidor = _text_pdf(pdf_fil, med_bilaga=False)
    assert len(huvud_sidor) >= 3
    def _norm_matris_pdf(text: str) -> str:
        return " ".join(
            _norm(text)
            .replace("\u2212", "-")
            .replace("\u2013", "-")
            .replace("\u2014", "-")
            .lower()
            .split()
        )

    def _cell_visad(j: int, cell: str) -> str:
        if tab.ljus_kolumn == j and cell in ("nej", "ja", "kan_inte_avgoras"):
            return dok.utseende.ljus.get(cell, cell)
        return cell

    kol_tokens = [tok for k in (tab.kolumner or ()) if (tok := _norm_matris_pdf(k))]
    rad_tokens = [
        tok
        for rad in tab.rader
        for j, cell in enumerate(rad)
        if (tok := _norm_matris_pdf(_cell_visad(j, cell))) and tok != "-"
    ]
    assert kol_tokens and rad_tokens
    assert any(
        all(tok in (sida_norm := _norm_matris_pdf(sida)) for tok in kol_tokens)
        and all(tok in sida_norm for tok in rad_tokens)
        and "buller" in sida_norm
        and "skiss" in sida_norm
        for sida in huvud_sidor[1:3]
    ), (
        "Hela målkonfliktsmatrisen (kolumnrubriker, samtliga radceller och buller-skissnotis) "
        "ska rymmas på en enda sida (sida 2 eller 3)"
    )
    full_pdf = _norm("\n".join(huvud_sidor))
    assert "NORD2000_KONFORM = False" in full_pdf
    assert "RAPPORT_SPARRAD = False" in full_pdf


@pytest.mark.tier1
@pytest.mark.feature("F13")
@pytest.mark.target_milestone("M5")
def test_f13_t1_resonemang_stramare_budget_och_ingen_metodupprepning_i_samlad(
    samlad_miljo: RapportMiljo,
) -> None:
    """`resonemang.py` håller stramare koncis budget i samlad rapport och undviker metodupprepning."""
    r_samlad = _skapa_samlad_rapport(
        samlad_miljo,
        amnen=["skyfall", "dagsljus", "ekologi", "luft"],
    )
    # I samlad rapport får maxbudget per kapitel inte eskalera till 32 × 1 800 = 57 600 tecken;
    # antingen max_stycken_for eller max_tecken_for måste stramas åt för samlade rapporter.
    max_st_res = rs.max_stycken_for(r_samlad, "resultat")
    max_tecken_eff = (
        rs.max_tecken_for(r_samlad, "resultat")
        if hasattr(rs, "max_tecken_for")
        else rs.MAX_TECKEN
    )
    assert max_st_res * max_tecken_eff < 32 * 1800, (
        f"Samlad budget {max_st_res} * {max_tecken_eff} är inte åtskruvad mot baslinjen 32 * 1800"
    )
    sys_txt, usr_txt = rs.skribentprompt(r_samlad, "diskussion")
    samlad_prompt = (sys_txt + "\n" + usr_txt).lower()
    assert any(
        fras in samlad_prompt
        for fras in ("upprepa inte", "koncis", "kortfatt", "utan upprep")
    )


@pytest.mark.tier1
@pytest.mark.feature("F13")
@pytest.mark.target_milestone("M5")
def test_f13_t1_samlad_med_konfliktmatris_passerar_skisskontroll_pdf_och_docx(
    samlad_miljo: RapportMiljo,
) -> None:
    """Full samlad rapport med beslutsmatris och AI-text klarar `skisskontroll` 9/9 och PDF/DOCX."""
    importlib.import_module("rapport.beslutsmatris")
    r = _skapa_samlad_rapport(
        samlad_miljo,
        amnen=["skyfall", "dagsljus", "ekologi", "luft"],
        fragor=["SK-02", "SK-06", "DL-10", "EK-08", "LU-01"],
    )
    svar = samlad_miljo.rt.skriv_resonemang(
        r.rapport_id,
        Latsasmodell(),
        skribent=SKRIBENT,
        granskare=GRANSKARE,
        av="e2e-test",
    )
    assert svar["status"] == "skrivet", svar
    kontroll = samlad_miljo.rt.kontrollera(r.rapport_id, av="e2e-test")
    assert kontroll["godkand"] is True, kontroll

    pdf_fil = Path(samlad_miljo.rt.exportera(r.rapport_id, "pdf", av="e2e-test"))
    docx_fil = Path(samlad_miljo.rt.exportera(r.rapport_id, "word", av="e2e-test"))
    assert pdf_fil.is_file() and docx_fil.is_file()
    raw_pdf = "\n".join(_text_pdf(pdf_fil, med_bilaga=False)[1])
    assert "\x00" not in raw_pdf
    assert "NORD2000_KONFORM = False" in _norm(raw_pdf)
    assert "NORD2000_KONFORM = False" in _norm(_text_docx(docx_fil, med_bilaga=False))


@pytest.mark.tier2
@pytest.mark.feature("F13")
@pytest.mark.target_milestone("M5")
def test_f13_t2_single_domain_samlad_matris_endast_aktiva_rader(
    samlad_miljo: RapportMiljo,
) -> None:
    """Endast `skyfall` aktiv i `samlad` ger bara aktiv domän + spärrad buller-rad (inga tomma spökrader)."""
    beslutsmatris = importlib.import_module("rapport.beslutsmatris")
    r = _skapa_samlad_rapport(
        samlad_miljo,
        amnen=["skyfall"],
        korningar=["demo-vatten"],
    )
    pf = samlad_miljo.rt.planerarfigurer(r, skriv_filer=False)
    matris = beslutsmatris.bygg_beslutsmatris(r, pf=pf)
    _, rader = _extrakt_tabellrader(matris)
    forsta_kol = [rad[0].lower() for rad in rader]
    assert any("skyfall" in k for k in forsta_kol)
    assert any("buller" in k for k in forsta_kol)
    for inaktiv in ("dagsljus", "ekologi", "luft"):
        assert not any(inaktiv in k for k in forsta_kol), (
            f"Inaktiv domän {inaktiv!r} ska inte ritas i enämnes-matris: {rader}"
        )


@pytest.mark.tier2
@pytest.mark.feature("F13")
@pytest.mark.target_milestone("M5")
def test_f13_t2_saknad_jamforelse_utelamnar_deltakolumn_graciost(
    samlad_miljo: RapportMiljo,
) -> None:
    """Nulägesrapport utan jämförelser (`jamforelser=[]`) utelämnar deltakolumn utan påhitt eller fel."""
    beslutsmatris = importlib.import_module("rapport.beslutsmatris")
    r = _skapa_samlad_rapport(
        samlad_miljo,
        amnen=["skyfall", "ekologi"],
    )
    korningar_utan_jfr = [{**k, "jamforelser": []} for k in r.korningar]
    r_nulage = r.med(korningar=tuple(korningar_utan_jfr))
    pf = samlad_miljo.rt.planerarfigurer(r_nulage, skriv_filer=False)

    matris = beslutsmatris.bygg_beslutsmatris(r_nulage, pf=pf)
    kolumner, rader = _extrakt_tabellrader(matris)
    assert len(rader) >= 2
    kol_txt = " ".join(kolumner).lower()
    assert not any(ord_ in kol_txt for ord_ in ("skillnad", "delta", "förändring")), kolumner


@pytest.mark.tier2
@pytest.mark.feature("F13")
@pytest.mark.target_milestone("M5")
def test_f13_t2_resonemang_overbudget_eller_upprepning_avvisas_i_samlad(
    samlad_miljo: RapportMiljo,
) -> None:
    """Överlång eller metodupprepande AI-text i `samlad` avvisas av `resonemang.styckefel`."""
    r = _skapa_samlad_rapport(
        samlad_miljo,
        amnen=["skyfall", "dagsljus", "ekologi", "luft"],
        fragor=["SK-02", "DL-10", "EK-08", "LU-01"],
    )
    p = next(p for p in rs.kapitelpastaenden(r)["sammanfattning"] if p.belagg)
    # Bygg ett stycke med upprepad metodtext (1705 tecken på demokvarteret) som fortfarande klarade gamla 1800-teckengränsen
    upprepad_fras = (
        " Detta är en tidig sållning med förenklad metod och schablonmässiga antaganden i underlaget."
    )
    svulstig_text = p.text + upprepad_fras * 14
    assert len(svulstig_text) < 1800
    fel = rs.styckefel(
        r,
        "sammanfattning",
        [Resonemangsstycke(svulstig_text, (p.pastaende_id,))],
    )
    assert fel, "Samlad rapport ska avvisa svulstig/upprepande text under stramare budget"


@pytest.mark.tier2
@pytest.mark.feature("F13")
@pytest.mark.target_milestone("M5")
def test_f13_t2_beslutsmatris_nan_eller_saknat_matt_visar_underlag_saknas(
    samlad_miljo: RapportMiljo,
) -> None:
    """`NaN` i påståendebelägg eller saknade `PlanerarFigurer`-mått ger `'Underlag saknas'` (aldrig påhittade tal eller `nan`)."""
    beslutsmatris = importlib.import_module("rapport.beslutsmatris")
    r = _skapa_samlad_rapport(
        samlad_miljo,
        amnen=["skyfall", "dagsljus"],
        fragor=["SK-01", "DL-02", "DL-10", "DL-15"],
    )
    pf_giltig = samlad_miljo.rt.planerarfigurer(r, skriv_filer=False)
    assert pf_giltig.trosklar_fore is not None and pf_giltig.trosklar_efter is not None

    # Fall 1: Giltig `pf` men `NaN` i dagsljus-belägg -> dagsljusraden måste visa 'Underlag saknas'
    dl_ps = []
    dl_nan_injicerad = False
    for p in r.pastaenden:
        if p.fraga_id.startswith(("DL-", "SO-")) and p.belagg:
            nan_belagg = tuple(replace(b, varde=float("nan")) for b in p.belagg)
            dl_ps.append(p.med(belagg=nan_belagg))
            dl_nan_injicerad = True
        else:
            dl_ps.append(p)
    assert dl_nan_injicerad
    r_nan_dl = r.med(pastaenden=tuple(dl_ps))
    matris_dl = beslutsmatris.bygg_beslutsmatris(r_nan_dl, pf=pf_giltig)
    _, rader_dl = _extrakt_tabellrader(matris_dl)
    matris_dl_txt = " ".join(" ".join(rad) for rad in rader_dl)
    assert re.search(r"\bnan\b", matris_dl_txt.lower()) is None
    dl_rader = [rad for rad in rader_dl if "dagsljus" in " ".join(rad).lower()]
    assert dl_rader, f"Saknar dagsljus-rad i beslutsmatris: {rader_dl}"
    assert any("Underlag saknas" in " ".join(rad) for rad in dl_rader), dl_rader

    # Fall 2: `NaN` i samtliga belägg + tom `PlanerarFigurer` -> saknade skyfallsmått ger 'Underlag saknas'
    alla_ps = []
    for p in r.pastaenden:
        if p.belagg:
            nan_belagg = tuple(replace(b, varde=float("nan")) for b in p.belagg)
            alla_ps.append(p.med(belagg=nan_belagg))
        else:
            alla_ps.append(p)
    r_nan_alla = r.med(pastaenden=tuple(alla_ps))
    pf_utan = type(pf_giltig)()
    matris_utan = beslutsmatris.bygg_beslutsmatris(r_nan_alla, pf=pf_utan)
    _, rader_utan = _extrakt_tabellrader(matris_utan)
    matris_utan_txt = " ".join(" ".join(rad) for rad in rader_utan)
    assert re.search(r"\bnan\b", matris_utan_txt.lower()) is None
    assert "Underlag saknas" in matris_utan_txt


@pytest.mark.tier2
@pytest.mark.feature("F13")
@pytest.mark.target_milestone("M5")
def test_f13_t2_beslutsmatris_ogiltig_domannyckel_kastar_value_error(
    samlad_miljo: RapportMiljo,
) -> None:
    """Ogiltig domännyckel till `rapport.beslutsmatris` kastar explicit `ValueError`."""
    beslutsmatris = importlib.import_module("rapport.beslutsmatris")
    r = _skapa_samlad_rapport(samlad_miljo, amnen=["skyfall"], korningar=["demo-vatten"])
    pf = samlad_miljo.rt.planerarfigurer(r, skriv_filer=False)

    with pytest.raises(ValueError):
        beslutsmatris.bygg_beslutsmatris(r, pf=pf, amnen=["okand_doman"])


@pytest.mark.tier2
@pytest.mark.feature("F13")
@pytest.mark.target_milestone("baseline")
def test_f13_t2_samlad_resonemang_stoppar_siffror_och_kravord_baslinje(
    samlad_miljo: RapportMiljo,
) -> None:
    """Baslinje: `resonemang.styckefel` stoppar råa siffror och kravbedömningar i samlad rapport."""
    r = _skapa_samlad_rapport(
        samlad_miljo,
        amnen=["skyfall", "dagsljus", "ekologi", "luft"],
        fragor=["SK-02", "DL-10", "EK-08", "LU-01"],
    )
    p = next(p for p in rs.kapitelpastaenden(r)["sammanfattning"] if p.belagg)

    fel_siffra = rs.styckefel(
        r, "sammanfattning", [Resonemangsstycke(f"{p.text} Djupet är 0,3 m.", (p.pastaende_id,))]
    )
    assert any("siffror" in f for f in fel_siffra)

    fel_krav = rs.styckefel(
        r, "sammanfattning", [Resonemangsstycke(f"{p.text} Förslaget klarar kravet.", (p.pastaende_id,))]
    )
    assert any("nivå 1" in f or "krav" in f.lower() for f in fel_krav)


# ===========================================================================
# F14: Spår 5 — Kommunal lokalgatstrafik & klickbara `gator.gpkg`-länkar
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("F14")
@pytest.mark.target_milestone("baseline")
def test_f14_t1_las_kommunal_trafik_fil_goteborg_amvd_och_kallmarke_kommun(
    tmp_path: Path,
    e2e_miljo: Miljo,
) -> None:
    """`las_kommunal_trafik_fil` läser Göteborgs öppna ÅMVD-CSV och märker länkar som `Kommun`."""
    ref_csv = REPO_ROT / "data" / "referens" / "goteborg_trafikmangder_amvd.csv"
    assert ref_csv.is_file()

    gata_bas = TrafikLank(
        lank_id="gbg_sprangkull_1",
        koordinater_3011=((150040.0, 6580100.0), (150240.0, 6580100.0)),
        gatunamn="Sprängkullsgatan",
        vaghallare="kommunal",
    )
    matchade = las_kommunal_trafik_fil(ref_csv, vagnat_lankar=[gata_bas])
    assert len(matchade) == 1
    lk = matchade[0]
    assert lk.adt_fordon_dygn in (10300.0, 11700.0)
    assert lk.adt_kalla is not None and "Göteborgs Stad" in lk.adt_kalla

    app, _, _, pid, rub = _skapa_webb_trafik_projekt(tmp_path, e2e_miljo, matchade)
    try:
        st, fc = _http_trafik(app, rub["anna"], "GET", f"/api/projekt/{pid}/trafik")
        assert st == 200, fc
        props = fc["features"][0]["properties"]
        assert props["kallmarke"] == "Kommun"
        assert props["har_adt"] is True
        assert props["adt_fordon_dygn"] == lk.adt_fordon_dygn
    finally:
        app.stang()


@pytest.mark.tier1
@pytest.mark.feature("F14")
@pytest.mark.target_milestone("M5")
def test_f14_t1_nvdb_kommun_amvd_och_gator_gpkg_merge_bevarar_proveniens(
    tmp_path: Path,
) -> None:
    """Sammanslagning av NVDB + kommunal ÅMVD-CSV + `gator.gpkg` bevarar NVDB, Kommun och klickbara gator utan ÅDT."""
    geo_rot = tmp_path / "geo"
    sida_m = 40.0
    rid = f"mm_{int(KOMP_E0)}_{int(KOMP_N0)}"
    tmp_k1 = geo_rot / "_tmp_k1"
    rm = tmp_k1 / rid
    rm.mkdir(parents=True, exist_ok=True)
    terr = np.full((40, 40), 12.0, dtype=np.float32)
    osak = np.full((40, 40), 0.02, dtype=np.float32)
    ms = np.full((40, 40), 1, dtype=np.uint8)
    kw_tif = {"x_min": KOMP_E0, "y_max": KOMP_N0 + sida_m, "pixelstorlek": 1.0}
    skriv_geotiff(rm / "mark.tif", terr, **kw_tif)
    skriv_geotiff(rm / "terrang.tif", terr, **kw_tif)
    skriv_geotiff(rm / "osakerhet.tif", osak, **kw_tif)
    skriv_geotiff(rm / "markslag.tif", ms, **kw_tif)
    skriv_byggnader_gpkg(rm / "byggnader.gpkg", (), (KOMP_E0, KOMP_N0, KOMP_E0 + sida_m, KOMP_N0 + sida_m))
    (rm / "recept.json").write_text(
        json.dumps({"geo_id": "goteborg-test", "ruta_id": rid, "k1_version": 2, "overlapp_m": 0.0}),
        encoding="utf-8",
    )
    # Baskartans gator.gpkg med 2 kommunala gator (en med ÅMVD i CSV, en okänd lokalgata)
    gpd.GeoDataFrame(
        {
            "typ": ["Vägkant", "Vägkant"],
            "kategori": ["gata", "gata"],
            "gatunamn": ["Vasagatan", "Lilla Lokalgatan"],
        },
        geometry=[
            LineString([(KOMP_E0 + 4.0, KOMP_N0 + 18.0), (KOMP_E0 + 36.0, KOMP_N0 + 18.0)]),
            LineString([(KOMP_E0 + 4.0, KOMP_N0 + 30.0), (KOMP_E0 + 36.0, KOMP_N0 + 30.0)]),
        ],
        crs="EPSG:3011",
    ).to_file(tmp_k1 / "gator.gpkg", layer="gator", driver="GPKG")
    lg_k1 = lagra(geo_rot, tmp_k1)
    skriv_oppenhet_toml(lg_k1.mapp, oppen=True, licens="CC0-1.0", kalla="Test K1", anledning="Test")

    tmp_ra = geo_rot / "_tmp_ra"
    tmp_ra.mkdir(parents=True, exist_ok=True)
    (tmp_ra / "kallor.json").write_text('{"kalla": "test"}\n', encoding="utf-8")
    lg_ra = lagra(geo_rot, tmp_ra)
    skriv_oppenhet_toml(lg_ra.mapp, oppen=False, licens="intern", kalla="Test", anledning="Test")

    skriv_manifest(
        geo_rot,
        {
            "kontrakt": KONTRAKT_GEOGRAFI,
            "id": "goteborg-test",
            "version": "v1",
            "status": STATUS_PUBLICERAD,
            "namn": "Test goteborg-test v1",
            "kommun": "goteborg",
            "koordinater": {"publicering_epsg": 3011, "intern_epsg": 3011},
            "karna_3011": [KOMP_E0 + 4.0, KOMP_N0 + 4.0, KOMP_E0 + sida_m - 4.0, KOMP_N0 + sida_m - 4.0],
            "gransen_3011": [KOMP_E0, KOMP_N0, KOMP_E0 + sida_m, KOMP_N0 + sida_m],
            "kvalitetsgrind": {"godkand": True, "tid": "2026-12-01T00:00:00Z"},
            "parametrar": {"upplosning_m": 1.0, "byggnadskalla": "filpaket", "villkor_kontrollerade": True},
            "lager": {
                "k1_rutnat": {"sha256": lg_k1.sha256, "rutor": [rid], "filer": [{"fil": f, "sha256": s} for f, s in lg_k1.filer]},
                "radata": {"sha256": lg_ra.sha256, "filer": [{"fil": f, "sha256": s} for f, s in lg_ra.filer]},
            },
            "kallor": {"hojd": {"kalla": "Test", "licens": "CC0-1.0"}, "byggnader": {"kalla": "Test", "licens": "CC0-1.0"}},
            "oppen_for_mcp": True,
        },
    )
    ref_v1 = "goteborg-test@v1"

    # Mocka NVDB med en statlig väg (skall behålla "NVDB") i SWEREF 99 TM (EPSG:3006)
    e_a, n_a = transformera(KOMP_E0 + 5.0, KOMP_N0 + 8.0, EPSG_INTERN, EPSG_LANTMATERIET)
    e_b, n_b = transformera(KOMP_E0 + 35.0, KOMP_N0 + 8.0, EPSG_INTERN, EPSG_LANTMATERIET)

    def fake_nvdb(_url: str, _body: bytes, _headers: Mapping[str, str]) -> bytes:
        return json.dumps(
            {
                "RESPONSE": {
                    "RESULT": [
                        {
                            "Trafik": [
                                {
                                    "Element_Id": "nvdb_statlig_1",
                                    "Gatunamn": "Oscarsleden",
                                    "Vaghallare": "Statlig",
                                    "Hastighetsgrans": 70,
                                    "ADT_fordon": 24500,
                                    "ADT_lastbilar": 2450,
                                    "Geometry": {
                                        "WKT-SWEREF99TM-3D": (
                                            f"LINESTRING Z ({e_a:.2f} {n_a:.2f} 0, "
                                            f"{e_b:.2f} {n_b:.2f} 0)"
                                        )
                                    },
                                }
                            ]
                        }
                    ]
                }
            }
        ).encode("utf-8")

    # Komplettera med NVDB + goteborg_trafikmangder_amvd.csv + trafik_fran_baskarta=True
    from geografi.trafik_lager import las_trafik_lager

    res_v2 = komplettera_geografi(
        geo_rot,
        ref_v1,
        hamta_trafikverket=True,
        trafikverket_nyckel="dummy-test-nyckel",
        trafikverket_hamtare=fake_nvdb,
        trafik_fil=REPO_ROT / "data" / "referens" / "goteborg_trafikmangder_amvd.csv",
        trafik_fran_baskarta=True,
        villkor_kontrollerade=True,
        kommun=las_kommun("goteborg", rot=REPO_ROT),
        skriv=lambda _rad: None,
    )
    lager = las_trafik_lager(geo_rot / "goteborg-test" / res_v2.version / "manifest.json")
    assert len(lager.lankar) >= 3, (
        "NVDB + kommunal CSV + gator.gpkg ska bevara alla 3 väglänkar, inte tappa gator.gpkg när NVDB finns"
    )
    med_adt = [lk for lk in lager.lankar if lk.adt_fordon_dygn is not None]
    utan_adt = [lk for lk in lager.lankar if lk.adt_fordon_dygn is None]
    assert any("NVDB" in (lk.adt_kalla or "") or "Trafikverket" in (lk.adt_kalla or "") for lk in med_adt)
    assert any("Kommun" in (lk.adt_kalla or "") or "Trafikmängdskatalogen" in (lk.adt_kalla or "") for lk in med_adt)
    assert len(utan_adt) >= 1


@pytest.mark.tier1
@pytest.mark.feature("F14")
@pytest.mark.target_milestone("baseline")
def test_f14_t1_omatchade_gator_gpkg_klickbara_utan_pahittat_adt(
    tmp_path: Path,
    e2e_miljo: Miljo,
) -> None:
    """Omatchade länkar ur `gator.gpkg` exponeras klickbara i `GET /api/projekt/<id>/trafik` med `har_adt=False`."""
    from geografi.mappa import _lankar_fran_gator_gpkg

    gator_fil = tmp_path / "gator.gpkg"
    gpd.GeoDataFrame(
        {"kategori": ["gata", "kaj"]},
        geometry=[
            LineString([(150030.0, 6580120.0), (150250.0, 6580120.0)]),
            LineString([(150030.0, 6580180.0), (150250.0, 6580180.0)]),
        ],
        crs="EPSG:3011",
    ).to_file(gator_fil, layer="gator", driver="GPKG")

    lankar = _lankar_fran_gator_gpkg(gator_fil, (150000.0, 6580000.0, 150300.0, 6580300.0))
    assert len(lankar) == 1
    assert lankar[0].adt_fordon_dygn is None

    app, _, _, pid, rub = _skapa_webb_trafik_projekt(tmp_path, e2e_miljo, lankar)
    try:
        st, fc = _http_trafik(app, rub["bo"], "GET", f"/api/projekt/{pid}/trafik")
        assert st == 200, fc
        assert fc["har_trafiklager"] is True
        assert fc["sammanfattning"]["antal_lankar"] == 1
        assert fc["sammanfattning"]["antal_utan_adt"] == 1
        props = fc["features"][0]["properties"]
        assert props["har_adt"] is False
        assert props["adt_fordon_dygn"] is None
        assert props["andel_tung_pct"] is None
        assert props["kallmarke"] is None
    finally:
        app.stang()


@pytest.mark.tier1
@pytest.mark.feature("F14")
@pytest.mark.target_milestone("baseline")
def test_f14_t1_post_projekt_trafik_spara_egen_adt_roundtrip(
    tmp_path: Path,
    e2e_miljo: Miljo,
) -> None:
    """`POST /api/projekt/<id>/trafik` sparar användarens ÅDT (`kallmarke='Egen'`) och lämnar rådata orörd."""
    lankar = [
        TrafikLank(
            lank_id="baskarta_gata_0001",
            koordinater_3011=((150040.0, 6580140.0), (150240.0, 6580140.0)),
            vaghallare="kommunal",
            adt_fordon_dygn=None,
        )
    ]
    app, _, gpkg_fil, pid, rub = _skapa_webb_trafik_projekt(tmp_path, e2e_miljo, lankar)
    sha_fore = sha256_fil(gpkg_fil)
    try:
        st_post, post_fc = _http_trafik(
            app,
            rub["anna"],
            "POST",
            f"/api/projekt/{pid}/trafik",
            {
                "justeringar": [
                    {
                        "lank_id": "baskarta_gata_0001",
                        "adt_fordon_dygn": 3400.0,
                        "prognos_adt_fordon_dygn": 4200.0,
                        "hastighet_km_h": 30.0,
                        "andel_tung_pct": 6.0,
                    }
                ]
            },
        )
        assert st_post == 200, post_fc
        props = post_fc["features"][0]["properties"]
        assert props["kallmarke"] == "Egen"
        assert props["har_adt"] is True
        assert props["adt_fordon_dygn"] == 3400.0
        assert props["original_adt_fordon_dygn"] is None

        st_get, get_fc = _http_trafik(app, rub["bo"], "GET", f"/api/projekt/{pid}/trafik")
        assert st_get == 200
        assert get_fc["features"][0]["properties"]["adt_fordon_dygn"] == 3400.0
        assert get_fc["features"][0]["properties"]["kallmarke"] == "Egen"
        assert sha256_fil(gpkg_fil) == sha_fore
    finally:
        app.stang()


@pytest.mark.tier1
@pytest.mark.feature("F14")
@pytest.mark.target_milestone("M5")
def test_f14_t1_goteborg_toml_definierar_oppen_kommunal_trafikkalla() -> None:
    """`data/kommuner/goteborg.toml` anger öppen kommunal trafikkälla (`goteborg_trafikmangder_amvd.csv`)."""
    toml_fil = REPO_ROT / "data" / "kommuner" / "goteborg.toml"
    data = tomllib.loads(toml_fil.read_text(encoding="utf-8"))
    assert "trafik" in data, "goteborg.toml saknar [trafik]-avsnitt för öppen kommunal trafikdata"
    trafik_sec = data["trafik"]
    assert isinstance(trafik_sec, Mapping)
    assert "goteborg_trafikmangder_amvd.csv" in json.dumps(trafik_sec, ensure_ascii=False)
    konfig = las_kommun("goteborg", rot=REPO_ROT)
    assert getattr(konfig, "trafik", None) is not None


@pytest.mark.tier2
@pytest.mark.feature("F14")
@pytest.mark.target_milestone("baseline")
def test_f14_t2_rumslig_tvetydighet_inom_5m_satter_osaker(tmp_path: Path) -> None:
    """Två kommunala mätpunkter inom 5 m med olika ÅMVD-värden sätter `osaker=True`, > 5 m ger `osaker=False`."""
    lank = TrafikLank(
        lank_id="v_tvetydig",
        koordinater_3011=((150000.0, 6580100.0), (150200.0, 6580100.0)),
        gatunamn="Vasagatan",
    )
    geojson_fil = tmp_path / "punkter.geojson"
    gpd.GeoDataFrame(
        {
            "id": ["p1", "p2"],
            "gatunamn": ["Vasagatan", "Vasagatan"],
            "ÅMVD": [6900.0, 11200.0],
            "mätår": [2020, 2020],
        },
        geometry=[Point(150100.0, 6580102.0), Point(150120.0, 6580105.0)],  # diff = 3.0 m <= 5.0 m
        crs=f"EPSG:{EPSG_INTERN}",
    ).to_file(geojson_fil, driver="GeoJSON")

    ut = las_kommunal_trafik_fil(geojson_fil, vagnat_lankar=[lank], kall_epsg=EPSG_INTERN)
    assert len(ut) == 1
    assert ut[0].osaker is True
    assert ut[0].adt_fordon_dygn == 6900.0

    # Motsatt gränssida: diff = 6.0 m > 5.0 m (båda <= 40 m) ska INTE flagga osäkerhet
    geojson_otvetydig = tmp_path / "punkter_6m.geojson"
    gpd.GeoDataFrame(
        {
            "id": ["p1", "p2"],
            "gatunamn": ["Vasagatan", "Vasagatan"],
            "ÅMVD": [6900.0, 11200.0],
            "mätår": [2020, 2020],
        },
        geometry=[Point(150100.0, 6580102.0), Point(150120.0, 6580108.0)],  # diff = 6.0 m > 5.0 m
        crs=f"EPSG:{EPSG_INTERN}",
    ).to_file(geojson_otvetydig, driver="GeoJSON")

    ut_ej = las_kommunal_trafik_fil(geojson_otvetydig, vagnat_lankar=[lank], kall_epsg=EPSG_INTERN)
    assert len(ut_ej) == 1
    assert ut_ej[0].osaker is False
    assert ut_ej[0].adt_fordon_dygn == 6900.0


@pytest.mark.tier2
@pytest.mark.feature("F14")
@pytest.mark.target_milestone("baseline")
def test_f14_t2_gata_over_40m_bort_matchas_inte_till_kommun_csv(
    tmp_path: Path,
    e2e_miljo: Miljo,
) -> None:
    """Kommunal punkt <= 40 m (39 m) matchas, medan punkt > 40 m (45 m) INTE matchas (`har_adt=False`, `adt=None`)."""
    lank = TrafikLank(
        lank_id="v_langt_bort",
        koordinater_3011=((150040.0, 6580100.0), (150240.0, 6580100.0)),
        gatunamn="Parkgatan",
    )
    geojson_39m = tmp_path / "punkt_39m.geojson"
    gpd.GeoDataFrame(
        {"id": ["p_nara"], "gatunamn": ["Parkgatan"], "ÅMVD": [10100.0]},
        geometry=[Point(150140.0, 6580139.0)],  # exakt 39 m <= 40 m
        crs=f"EPSG:{EPSG_INTERN}",
    ).to_file(geojson_39m, driver="GeoJSON")

    ut_inom = las_kommunal_trafik_fil(geojson_39m, vagnat_lankar=[lank], kall_epsg=EPSG_INTERN)
    assert len(ut_inom) == 1
    assert ut_inom[0].adt_fordon_dygn == 10100.0

    geojson_fil = tmp_path / "punkt_45m.geojson"
    gpd.GeoDataFrame(
        {"id": ["p_fjarran"], "gatunamn": ["Parkgatan"], "ÅMVD": [10100.0]},
        geometry=[Point(150140.0, 6580145.0)],  # exakt 45 m > 40 m
        crs=f"EPSG:{EPSG_INTERN}",
    ).to_file(geojson_fil, driver="GeoJSON")

    ut = las_kommunal_trafik_fil(geojson_fil, vagnat_lankar=[lank], kall_epsg=EPSG_INTERN)
    assert len(ut) == 1
    assert ut[0].adt_fordon_dygn is None

    app, _, _, pid, rub = _skapa_webb_trafik_projekt(tmp_path, e2e_miljo, ut)
    try:
        st, fc = _http_trafik(app, rub["bo"], "GET", f"/api/projekt/{pid}/trafik")
        assert st == 200
        assert fc["features"][0]["properties"]["har_adt"] is False
        assert fc["features"][0]["properties"]["adt_fordon_dygn"] is None
    finally:
        app.stang()


@pytest.mark.tier2
@pytest.mark.feature("F14")
@pytest.mark.target_milestone("baseline")
def test_f14_t2_negativ_eller_trasig_adt_ger_http_400_pa_post_trafik(
    tmp_path: Path,
    e2e_miljo: Miljo,
) -> None:
    """Negativ ÅDT, nollhastighet, >100 % tung andel eller saknad `justeringar` ger HTTP 400/422."""
    lank = TrafikLank(
        lank_id="gata_1",
        koordinater_3011=((150040.0, 6580100.0), (150240.0, 6580100.0)),
    )
    app, _, _, pid, rub = _skapa_webb_trafik_projekt(tmp_path, e2e_miljo, [lank])
    try:
        for dalig in (
            {"justeringar": [{"lank_id": "gata_1", "adt_fordon_dygn": -50.0}]},
            {"justeringar": [{"lank_id": "gata_1", "hastighet_km_h": 0.0}]},
            {"justeringar": [{"lank_id": "gata_1", "andel_tung_pct": 120.0}]},
            {"justeringar": [{"lank_id": "gata_1", "adt_fordon_dygn": "inte_ett_tal"}]},
            {},
        ):
            st, svar = _http_trafik(app, rub["anna"], "POST", f"/api/projekt/{pid}/trafik", dalig)
            assert st in (400, 422), (dalig, st, svar)
    finally:
        app.stang()


@pytest.mark.tier2
@pytest.mark.feature("F14")
@pytest.mark.target_milestone("baseline")
def test_f14_t2_demokvarteret_returnerar_har_trafiklager_false(
    tmp_path: Path,
    e2e_miljo: Miljo,
) -> None:
    """`GET /api/projekt/demokvarteret/trafik` returnerar `har_trafiklager=False` och `features=[]`."""
    lank = TrafikLank(
        lank_id="gata_1",
        koordinater_3011=((150040.0, 6580100.0), (150240.0, 6580100.0)),
    )
    app, _, _, _, rub = _skapa_webb_trafik_projekt(tmp_path, e2e_miljo, [lank])
    try:
        st, fc = _http_trafik(app, rub["bo"], "GET", "/api/projekt/demokvarteret/trafik")
        assert st == 200, fc
        assert fc["har_trafiklager"] is False
        assert fc["features"] == []
    finally:
        app.stang()


@pytest.mark.tier2
@pytest.mark.feature("F14")
@pytest.mark.target_milestone("baseline")
def test_f14_t2_lasare_nekas_403_pa_post_men_far_200_pa_get_trafik(
    tmp_path: Path,
    e2e_miljo: Miljo,
) -> None:
    """RBAC: `lasare` får 200 på GET och 403 på POST `/api/projekt/<id>/trafik`; utomstående 403; anonym 401."""
    lank = TrafikLank(
        lank_id="gata_rbac",
        koordinater_3011=((150040.0, 6580100.0), (150240.0, 6580100.0)),
    )
    app, _, _, pid, rub = _skapa_webb_trafik_projekt(tmp_path, e2e_miljo, [lank])
    payload = {"justeringar": [{"lank_id": "gata_rbac", "adt_fordon_dygn": 1500.0}]}
    try:
        assert _http_trafik(app, None, "GET", f"/api/projekt/{pid}/trafik")[0] == 401
        assert _http_trafik(app, None, "POST", f"/api/projekt/{pid}/trafik", payload)[0] == 401
        assert _http_trafik(app, rub["di"], "GET", f"/api/projekt/{pid}/trafik")[0] == 403
        assert _http_trafik(app, rub["di"], "POST", f"/api/projekt/{pid}/trafik", payload)[0] == 403
        assert _http_trafik(app, rub["bo"], "GET", f"/api/projekt/{pid}/trafik")[0] == 200
        assert _http_trafik(app, rub["bo"], "POST", f"/api/projekt/{pid}/trafik", payload)[0] == 403
    finally:
        app.stang()


# ===========================================================================
# F15: Spår 6 — Fysik & validering (`kalltermer.py`, Radiance, SMHI 10 m)
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("F15")
@pytest.mark.target_milestone("baseline")
def test_f15_t1_kalltermer_sluttande_terrang_subgrid_1_4_10_volymfel() -> None:
    """`SanktermTillstand.tillampa` på lutning håller exakt massbalans (`volymfel_rel < 1e-12`) för subgrid 1/4/10."""
    h, b = 40, 40
    x = np.arange(b, dtype=np.float32)
    z = np.broadcast_to(12.0 - 0.05 * x, (h, b)).copy()
    ms_gras = np.full((h, b), 4, dtype=np.uint8)
    geo = GeoTransformInfo(
        bredd=b,
        hojd=h,
        x_min=150000.0,
        y_max=6580040.0,
        pixelstorlek_x=1.0,
        pixelstorlek_y=1.0,
        epsg=3011,
        dtype="float32",
    )
    tider = [0.0, 3600.0]
    mm_h = [68.19, 68.19]
    kt = Kalltermer(
        avtappning=Avtappning.likformig((h, b), 15.0),
        infiltration=Infiltration2D.fran_markslag(ms_gras, "moran", initial_mm=2.0),
    )

    r1 = kor_2d_lokal_troghet(
        z, ms_gras, geo, tider, mm_h, subgrid_faktor=1, kalltermer=kt, anvand_rust=False
    )
    assert r1.volymfel_rel < 1e-12
    for f in (4, 10):
        rf = kor_2d_lokal_troghet(
            z, ms_gras, geo, tider, mm_h, subgrid_faktor=f, kalltermer=kt, anvand_rust=False
        )
        assert rf.volymfel_rel < 1e-12
        assert rf.initial_forlust_m3 == pytest.approx(r1.initial_forlust_m3, rel=1e-4)
        assert rf.infiltrerat_m3 == pytest.approx(r1.infiltrerat_m3, rel=2e-2)
        assert rf.avtappat_m3 == pytest.approx(r1.avtappat_m3, rel=2e-2)


@pytest.mark.tier1
@pytest.mark.feature("F15")
@pytest.mark.target_milestone("baseline")
def test_f15_t1_validera_radiance_cli_help_och_syntetisk_k37_torrkorning(tmp_path: Path) -> None:
    """`tools/validera_radiance.py` `--help` samt syntetisk K37-torrkörning med giltig `.rad`/`.pts`/JSON."""
    import tools.validera_radiance as vr

    help_res = subprocess.run(
        [sys.executable, str(REPO_ROT / "tools" / "validera_radiance.py"), "--help"],
        cwd=str(REPO_ROT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert help_res.returncode == 0
    assert "--k1-ruta" in help_res.stdout

    # Bygg syntetisk 64x64 m K1 v2-ruta med två byggnader (enkel gårdsgata)
    byggnader = (
        ByggnadsPost(
            byggnad_id="rad_b1",
            polygon=((-209986.0, 6413514.0), (-209974.0, 6413514.0), (-209974.0, 6413550.0), (-209986.0, 6413550.0)),
            takhojd_rh2000=22.0,
            markhojd_rh2000=10.0,
            hojd_m=12.0,
            kalla="syntetisk",
        ),
        ByggnadsPost(
            byggnad_id="rad_b2",
            polygon=((-209962.0, 6413514.0), (-209950.0, 6413514.0), (-209950.0, 6413550.0), (-209962.0, 6413550.0)),
            takhojd_rh2000=22.0,
            markhojd_rh2000=10.0,
            hojd_m=12.0,
            kalla="syntetisk",
        ),
    )
    ruta_mapp = skriv_syntetisk_k1_v2_ruta(
        tmp_path / "k1_rad",
        storlek=64,
        upplosning_m=1.0,
        origo_x=-210000.0,
        origo_y=6413500.0,
        mark_z=np.full((64, 64), 10.0, dtype=np.float32),
        markslag=np.full((64, 64), HARDGJORT, dtype=np.uint8),
        byggnader=byggnader,
    )
    ut_kat = tmp_path / "rad_ut"
    ut_json = tmp_path / "k37_radiance.json"
    ut_md = tmp_path / "k37_radiance.md"

    rc = vr.main(
        [
            "--k1-ruta",
            str(ruta_mapp),
            "--omrade",
            "syntetisk_gard",
            "--datum",
            "2026-03-20",
            "--kantmarginal-vsc-m",
            "5.0",
            "--kantmarginal-sol-m",
            "5.0",
            "--fasad-steg-m",
            "3.0",
            "--max-vsc-punkter",
            "80",
            "--max-sol-punkter",
            "50",
            "--azimutriktningar",
            "64",
            "--ut-katalog",
            str(ut_kat),
            "--ut-json",
            str(ut_json),
            "--ut-md",
            str(ut_md),
        ]
    )
    assert rc == 0
    assert ut_json.is_file() and ut_md.is_file()
    dok = json.loads(ut_json.read_text(encoding="utf-8"))
    kontrollera_k37(dok)
    det = dok["delar"]["dagsljus"]["fall"][0]["detaljer"]
    assert (ut_kat / "scen.rad").is_file()
    assert (ut_kat / "sensorer_vsc.pts").is_file()
    assert (ut_kat / "vsc_jamforelse.csv").is_file()
    assert det["vsc_floden"]["antal_giltiga_valda"] > 0
    if not radiance_tillganglig():
        assert det["jamford_mot_radiance"] is False


@pytest.mark.tier1
@pytest.mark.feature("F15")
@pytest.mark.target_milestone("baseline")
@pytest.mark.radiance
@pytest.mark.skipif(
    not radiance_tillganglig(),
    reason="Radiance (`rtrace`/`oconv` eller körande Docker) saknas lokalt",
)
def test_f15_t1_validera_radiance_skarp_rtrace_mot_a13(tmp_path: Path) -> None:
    """Skarp Radiance `rtrace`-validering mot Joels låsta `A13_DAGSLJUS_GRANSER` (>= 200 punkter)."""
    import tools.validera_radiance as vr

    byggnader = tuple(
        ByggnadsPost(
            byggnad_id=f"rad_hus_{i}",
            polygon=(
                (-209988.0 + (i % 2) * 28.0, 6413512.0 + (i // 2) * 24.0),
                (-209972.0 + (i % 2) * 28.0, 6413512.0 + (i // 2) * 24.0),
                (-209972.0 + (i % 2) * 28.0, 6413528.0 + (i // 2) * 24.0),
                (-209988.0 + (i % 2) * 28.0, 6413528.0 + (i // 2) * 24.0),
            ),
            takhojd_rh2000=25.0,
            markhojd_rh2000=10.0,
            hojd_m=15.0,
            kalla="syntetisk",
        )
        for i in range(6)
    )
    ruta_mapp = skriv_syntetisk_k1_v2_ruta(
        tmp_path / "k1_rad_skarp",
        storlek=100,
        upplosning_m=1.0,
        origo_x=-210000.0,
        origo_y=6413500.0,
        mark_z=np.full((100, 100), 10.0, dtype=np.float32),
        markslag=np.full((100, 100), HARDGJORT, dtype=np.uint8),
        byggnader=byggnader,
    )
    dok = vr.kor_radiance_validering(
        ruta_mapp,
        ut_katalog=tmp_path / "rad_skarp_ut",
        omrade="syntetisk_a13",
        kantmarginal_vsc_m=5.0,
        kantmarginal_sol_m=5.0,
        fasad_steg_m=3.0,
        max_vsc_punkter=250,
    )
    det = dok["delar"]["dagsljus"]["fall"][0]["detaljer"]
    assert det["jamford_mot_radiance"] is True
    assert det["a13_utvardering"]["komplett_a13_uppfylld"] is True


@pytest.mark.tier1
@pytest.mark.feature("F15")
@pytest.mark.target_milestone("baseline")
@pytest.mark.local_geo
@pytest.mark.skipif(
    not lokal_geo_tillganglig("goteborg-lindholmen"),
    reason="Lokal geografi `data/lokal/geo/goteborg-lindholmen/v*` saknas",
)
def test_f15_t1_goteborg_checkpoints_schema_och_lokal_tile_kontroll(tmp_path: Path) -> None:
    """Validerar `goteborg_checkpoints.json`-schema och lokal Lindholmen-ruta i `jamfor_smhi_skyfall`."""
    import tools.jamfor_smhi_skyfall as js

    cp_fil = REPO_ROT / "data" / "referens" / "goteborg_checkpoints.json"
    cp_data = json.loads(cp_fil.read_text(encoding="utf-8"))
    assert cp_data["schema_version"] == "floden-referens-punkter/v1"
    assert cp_data["koordinatsystem"] == "EPSG:3007"
    assert {"haga", "lindholmen", "guldheden"} <= set(cp_data["omraden"])

    ut_json = tmp_path / "lindholmen_lokal.json"
    rc = js.main(
        [
            "--geografi-rot",
            str(REPO_ROT / "data" / "lokal" / "geo"),
            "--geografi",
            "goteborg-lindholmen",
            "--rutor",
            "mm_-211500_6414500",
            "--omrade",
            "lindholmen",
            "--profil",
            "mike21_matchad",
            "--subgrid-faktor",
            "10",
            "--ref-punkter",
            str(cp_fil),
            "--ut-json",
            str(ut_json),
        ]
    )
    assert rc == 0
    dok = json.loads(ut_json.read_text(encoding="utf-8"))
    kontrollera_k37(dok)
    pj = dok["delar"]["skyfall"]["fall"][0]["detaljer"]["punkt_jamforelse"]
    assert pj["antal_djup_utvarderade"] >= 1


@pytest.mark.tier1
@pytest.mark.feature("F15")
@pytest.mark.target_milestone("baseline")
@pytest.mark.smhi_raster
@pytest.mark.skipif(
    smhi_raster_tillganglig() is None,
    reason="Lokalt SMHI 2026 10 m GeoTIFF-raster saknas",
)
def test_f15_t1_jamfor_smhi_skyfall_skarp_10m_raster(tmp_path: Path) -> None:
    """Skarp SMHI 10 m-jämförelse när lokalt SMHI-raster finns."""
    import tools.jamfor_smhi_skyfall as js

    smhi_fil = smhi_raster_tillganglig()
    assert smhi_fil is not None
    # Bygg syntetiskt skyfallsraster med samma projektion (EPSG:3011) för skarp körning mot SMHI-filen
    floden_tif = tmp_path / "floden_max_djup.tif"
    skriv_geotiff(
        floden_tif,
        np.full((20, 20), 0.25, dtype=np.float32),
        x_min=-211500.0,
        y_max=6415000.0,
        pixelstorlek=5.0,
    )
    dok = js.kor_jamforelse(
        floden_raster=floden_tif,
        ref_raster=smhi_fil,
        ref_kalla="smhi_2026",
        omrade="lindholmen",
    )
    kontrollera_k37(dok)
    upp = dok["delar"]["skyfall"]["fall"][0]["detaljer"]["referens_uppdelning"]
    assert upp["smhi_2026_lisflood_10m"]["tillganglig"] is True


@pytest.mark.tier1
@pytest.mark.feature("F15")
@pytest.mark.target_milestone("baseline")
def test_f15_t1_jamfor_smhi_skyfall_utan_smhi_raster_rapporterar_tillganglig_false(
    tmp_path: Path,
) -> None:
    """Utan SMHI 10 m-raster markeras `tillganglig=False` och inga påhittade IoU/recall-tal skrivs."""
    import tools.jamfor_smhi_skyfall as js

    cp_fil = REPO_ROT / "data" / "referens" / "goteborg_checkpoints.json"
    floden_tif = tmp_path / "haga_max_djup.tif"
    skriv_geotiff(
        floden_tif,
        np.full((20, 20), 0.15, dtype=np.float32),
        x_min=-211300.0,
        y_max=6415100.0,
        pixelstorlek=10.0,
    )
    dok = js.kor_jamforelse(
        floden_raster=floden_tif,
        ref_raster=None,
        ref_punkter=cp_fil,
        omrade="lindholmen",
    )
    kontrollera_k37(dok)
    det = dok["delar"]["skyfall"]["fall"][0]["detaljer"]
    smhi = det["referens_uppdelning"]["smhi_2026_lisflood_10m"]
    assert smhi["tillganglig"] is False
    assert det["a13_utvardering"]["saknar_externt_facit"] is True
    assert det["a13_utvardering"]["krav"]["smhi_iou_vid_0_20m"]["uppmatt"] is None


@pytest.mark.tier2
@pytest.mark.feature("F15")
@pytest.mark.target_milestone("baseline")
def test_f15_t2_sankterm_tillstand_ogiltig_subgrid_och_noll_varaktighet() -> None:
    """Ogiltig `subgrid_faktor <= 0` kastar fel och `dt=0.0` bevarar massbalans utan krasch."""
    h, b = 10, 10
    z = np.full((h, b), 10.0, dtype=np.float32)
    ms = np.full((h, b), 4, dtype=np.uint8)
    geo = GeoTransformInfo(
        bredd=b,
        hojd=h,
        x_min=150000.0,
        y_max=6580010.0,
        pixelstorlek_x=1.0,
        pixelstorlek_y=1.0,
        epsg=3011,
        dtype="float32",
    )
    with pytest.raises(TvadFel, match="subgrid_faktor"):
        kor_2d_lokal_troghet(z, ms, geo, [0.0, 60.0], [30.0, 30.0], subgrid_faktor=0)

    kt = Kalltermer(avtappning=Avtappning.likformig((h, b), 20.0))
    with pytest.raises((KalltermFel, ValueError)):
        SanktermTillstand.bygg(
            kt, (h, b), aktiv_area_fin=np.ones((h, b), dtype=np.float64), subgrid_faktor=0
        )

    sank = SanktermTillstand.bygg(
        Kalltermer(
            avtappning=Avtappning.likformig((2, 2), 36.0),
            infiltration=Infiltration2D.fran_markslag(np.full((2, 2), 4, dtype=np.uint8), "moran", initial_mm=0.0),
        ),
        (2, 2),
    )
    vol = np.full((2, 2), 0.25, dtype=np.float64)
    area = np.full((2, 2), 4.0, dtype=np.float64)
    sank.tillampa(vol, area, dt=0.0)
    assert math.isclose(float(np.sum(vol)), 1.0, rel_tol=1e-14)
    assert sank.avtappat_m3 == 0.0
    assert sank.infiltrerat_m3 == 0.0


@pytest.mark.tier2
@pytest.mark.feature("F15")
@pytest.mark.target_milestone("baseline")
def test_f15_t2_validera_radiance_saknad_ruta_ger_nollskild_returkod(tmp_path: Path) -> None:
    """`tools/validera_radiance.py` avslutar med nollskild felkod (och exit 2 utan traceback för saknad geografi/--egen-ruta)."""
    import tools.validera_radiance as vr

    rc_geo = vr.main(
        [
            "--geografi-rot",
            str(tmp_path / "geo_saknas"),
            "--geografi",
            "saknad-geo",
            "--egen-ruta",
            "mm_0_0",
        ]
    )
    assert rc_geo == 2

    proc_geo = subprocess.run(
        [
            sys.executable,
            str(REPO_ROT / "tools" / "validera_radiance.py"),
            "--geografi-rot",
            str(tmp_path / "geo_saknas"),
            "--geografi",
            "saknad-geo",
            "--egen-ruta",
            "mm_0_0",
        ],
        cwd=str(REPO_ROT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc_geo.returncode == 2
    assert "Traceback" not in proc_geo.stderr
    assert "Fel:" in proc_geo.stderr

    proc_utan_egen = subprocess.run(
        [
            sys.executable,
            str(REPO_ROT / "tools" / "validera_radiance.py"),
            "--geografi-rot",
            str(tmp_path / "geo_saknas"),
            "--geografi",
            "saknad-geo",
        ],
        cwd=str(REPO_ROT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc_utan_egen.returncode == 2
    assert "Traceback" not in proc_utan_egen.stderr
    assert "Fel:" in proc_utan_egen.stderr

    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROT / "tools" / "validera_radiance.py"),
            "--k1-ruta",
            str(tmp_path / "saknad_ruta"),
        ],
        cwd=str(REPO_ROT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode != 0


@pytest.mark.tier2
@pytest.mark.feature("F15")
@pytest.mark.target_milestone("baseline")
def test_f15_t2_jamfor_smhi_skyfall_saknad_ref_raster_ger_fel_eller_tillganglig_false(
    tmp_path: Path,
) -> None:
    """Saknad `--ref-raster`-fil avslutar med felkod, och `ref_raster=None` sätter `tillganglig=False`."""
    import tools.jamfor_smhi_skyfall as js

    floden_tif = tmp_path / "floden.tif"
    skriv_geotiff(
        floden_tif,
        np.full((10, 10), 0.1, dtype=np.float32),
        x_min=150000.0,
        y_max=6580010.0,
        pixelstorlek=10.0,
    )
    rc = js.main(
        [
            "--floden-raster",
            str(floden_tif),
            "--ref-raster",
            str(tmp_path / "finns_inte_smhi.tif"),
        ]
    )
    assert rc != 0

    with pytest.raises(ValueError):
        js.kor_jamforelse(floden_raster=floden_tif, ref_raster=None, ref_punkter=None)


@pytest.mark.tier2
@pytest.mark.feature("F15")
@pytest.mark.target_milestone("M5")
def test_f15_t2_a13_skyfall_granser_underkanner_krav_godkand_vid_lag_iou(tmp_path: Path) -> None:
    """`--krav-godkand` returnerar nollskild felkod när syntetisk avvikelse bryter `smhi_min_iou=0.55`."""
    import tools.jamfor_smhi_skyfall as js

    floden_arr = np.zeros((10, 10), dtype=np.float32)
    floden_arr[:5, :5] = 0.35
    ref_arr = np.zeros((10, 10), dtype=np.float32)
    ref_arr[5:, 5:] = 0.35  # Disjunkta våtytor -> IoU = 0.0 < 0.55

    floden_tif = tmp_path / "floden_disjunkt.tif"
    ref_tif = tmp_path / "smhi_ref_disjunkt.tif"
    ut_json = tmp_path / "disjunkt.json"
    skriv_geotiff(floden_tif, floden_arr, x_min=150000.0, y_max=6580100.0, pixelstorlek=10.0)
    skriv_geotiff(ref_tif, ref_arr, x_min=150000.0, y_max=6580100.0, pixelstorlek=10.0)

    rc = js.main(
        [
            "--floden-raster",
            str(floden_tif),
            "--ref-raster",
            str(ref_tif),
            "--ref-kalla",
            "smhi_2026",
            "--krav-godkand",
            "--ut-json",
            str(ut_json),
        ]
    )
    dok = json.loads(ut_json.read_text(encoding="utf-8"))
    a13 = dok["delar"]["skyfall"]["fall"][0]["detaljer"]["a13_utvardering"]
    assert a13["krav"]["smhi_iou_vid_0_20m"]["uppfylld"] is False
    assert rc != 0, "`--krav-godkand` ska ge nollskild returkod när A13 `smhi_min_iou=0.55` underkänns"


@pytest.mark.tier2
@pytest.mark.feature("F15")
@pytest.mark.target_milestone("baseline")
def test_f15_t2_status_md_finns_och_ar_lasbar_utf8() -> None:
    """`STATUS.md` finns i repots rot, är läsbar UTF-8 och innehåller dokumenterade statusposter."""
    status_fil = REPO_ROT / "STATUS.md"
    assert status_fil.is_file()
    text = status_fil.read_text(encoding="utf-8")
    assert text.startswith("# Status")
    assert "## 20" in text
    assert "Mätt:" in text
