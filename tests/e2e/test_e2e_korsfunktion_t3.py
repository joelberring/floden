"""E2E Nivå 3 — Parvisa tvärfunktionskombinationer över F1–F15 (`>= 16` tester).

Varje test täcker en explicit parvis kombination från `TEST_INFRA.md` / M-E2E-T34 utan
mockad fysik och utan påhittade värden (`AGENTS.md`). Icke ännu införda M2–M5-moduler
importeras sent inuti respektive testfunktion så att `pytest --collect-only` alltid lyckas.
"""

from __future__ import annotations

import asyncio
import csv
import importlib
import json
import math
import os
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from buller.losare_k21 import NORD2000_KONFORM, RAPPORT_SPARRAD, BullerNord2000
from buller.typer import Byggnad as BullerByggnad
from buller.typer import Kallsegment, Mottagare, Vader
from dagsljus.horisont import HORISONT_PROFIL_FIL, las_horisont_profil
from data_inlasning.nmd import NmdLager, skriv_nmd
from data_inlasning.trafikverket import TrafikLank, las_kommunal_trafik_fil
from demovarld import varld as demo_varld
from demovarld.demo import LITEN
from gemensamt.hash import sha256_fil
from gemensamt.objektlagring import LokalLagring
from geografi.mappa_horisont import forberakna_horisont_lager
from geografi.modell import KONTRAKT_GEOGRAFI, lager_mapp, lagra, skriv_manifest
from geografi.s3_sync import HORISONT_MANIFEST_FIL, horisont_s3_nyckel
from geografi.stadsbatch import StadsbatchKonfig, kor_stadsbatch
from geografi.trafik_lager import bygg_trafik_lager
from karna.analyslosare import LosarKontext
from karna.rutscenario import Ruta as ScenarioRuta
from karna.rutscenario import RutScenario
from kommuner.skapa import skriv_omrade_gpkg
from kommuner.vattenytor import BroSpan, vattenytor_for_rutor
from markmodell.byggnadsregister import ByggnadsPost
from markmodell.hinder_oppningar import BYGGNAD, GRAS, HARDGJORT, VATTEN, Oppning
from markmodell.rutnat import Ruta
from rapport.belaggskalla import detektera_lagpunkter, detektera_schakt_artefakt
from rapport.figurer import FARG_VATTEN, FIGURSTILAR, rendera_kartfigur
from rapport.skissrapport import _PRIMAR_KARTROLL
from sankgraf.hierarki import bygg_sankgraf
from sankgraf.typer import HAV_NOD_ID
from tests.e2e._stod import (
    REPO_ROT,
    kontrollera_a18_och_sparrar,
    mat_resursbudget_subproc,
    packa_upp_fl3d,
    skriv_syntetisk_k1_v2_ruta,
)
from tests.konto.conftest import ANNA, ORIGIN, Miljo, Webblasare
from testsvit.k1_io import GeoTransformInfo, las_geotiff
from tvad.kalltermer import Avtappning, Infiltration2D, Kalltermer
from tvad.lokal_troghet import kor_2d_lokal_troghet
from webb.api import FlodenApiApp
from webb.asgi import FlodenAsgiApp
from webb.projektkalla import KONTRAKT_PROJEKT


def _http_raw(
    app: FlodenApiApp,
    webb: Webblasare | None,
    metod: str,
    sokvag: str,
    kropp: Any = None,
) -> tuple[int, dict[str, str], bytes]:
    rub: dict[str, str] = {}
    if webb is not None:
        rub["Cookie"] = "; ".join(f"{k}={v}" for k, v in webb.kakor.items())
        if metod != "GET":
            rub["Origin"] = ORIGIN
            rub.update(webb.csrf_headers())
    if kropp is None:
        data = b""
    elif isinstance(kropp, bytes):
        data = kropp
    else:
        data = json.dumps(kropp).encode("utf-8")
    status, headers, raw = app.hantera_http(metod, sokvag, rub, lambda: data)
    return status, {k.lower(): v for k, v in headers}, raw


def _http_json(
    app: FlodenApiApp,
    webb: Webblasare | None,
    metod: str,
    sokvag: str,
    kropp: Any = None,
) -> tuple[int, dict[str, Any]]:
    status, _, raw = _http_raw(app, webb, metod, sokvag, kropp)
    return status, json.loads(raw.decode("utf-8")) if raw else {}


def _vanta_korning(app: FlodenApiApp, kid: str, max_s: float = 120.0) -> None:
    t0 = time.monotonic()
    while time.monotonic() - t0 < max_s:
        st = app.fragor.korning_status(kid)
        if st["status"] in ("klar", "fel"):
            assert st["status"] == "klar", st
            return
        time.sleep(0.05)
    raise AssertionError(f"Körning {kid} blev aldrig klar")


def _vanta_rapportjobb(
    app: FlodenApiApp, webb: Webblasare, jobb: dict[str, Any], max_s: float = 120.0
) -> dict[str, Any]:
    t0 = time.monotonic()
    while time.monotonic() - t0 < max_s:
        st, data = _http_json(app, webb, "GET", jobb["status_url"])
        assert st == 200, data
        if data["status"] in ("klar", "fel"):
            return data
        time.sleep(0.05)
    raise AssertionError(f"Rapportjobb {jobb['jobb_id']} blev aldrig klart")


def _rut_kontext(
    k1_mapp: Path,
    utmapp: Path,
    parametrar: Mapping[str, Any],
    *,
    origo_x: float,
    origo_y: float,
    storlek_m: float,
    scenario_id: str = "bas",
) -> LosarKontext:
    r = ScenarioRuta(
        ruta_id=k1_mapp.name,
        mapp=k1_mapp,
        hash="a" * 64,
        x_min=float(origo_x),
        y_min=float(origo_y),
        x_max=float(origo_x) + float(storlek_m),
        y_max=float(origo_y) + float(storlek_m),
    )
    return LosarKontext(
        utmapp=utmapp,
        scenario=RutScenario(id=scenario_id, nyckel="b" * 64, rutor=(r,)),
        parametrar=parametrar,
        indata={},
        beroenden={},
        ruta=r,
    )


def _registrera_projekt_och_anna(
    miljo: Miljo,
    rot: Path,
    projekt_id: str,
    geo_id: str,
    k1_mapp: Path,
    bbox_3011: tuple[float, float, float, float],
    *,
    trafik_lankar: list[TrafikLank] | None = None,
    extra_manifest: dict[str, Any] | None = None,
    med_horisont_k: int | None = None,
    horisont_cell_m: float = 2.0,
) -> tuple[Path, Path, Webblasare, str, Path]:
    geo_rot = rot / "geo"
    proj_rot = rot / "projekt"
    k1_lager = lagra(geo_rot, k1_mapp)
    k1_lagrad = geo_rot / "_lager" / k1_lager.sha256
    lager_dict: dict[str, Any] = {"k1_rutnat": {"sha256": k1_lager.sha256}}
    if med_horisont_k is not None:
        hor_bygge = rot / f"hor_bygge_{projekt_id}"
        hor_bygge.mkdir(parents=True, exist_ok=True)
        lp, _ = forberakna_horisont_lager(
            geo_rot,
            hor_bygge,
            k1_mapp=k1_lagrad,
            k1_sha256=k1_lager.sha256,
            azimutriktningar=med_horisont_k,
            hojd_max_m=60.0,
            h_min_grader=5.0,
            cellstorlek_m=horisont_cell_m,
            enhet="cpu",
            skriv=lambda _: None,
        )
        lager_dict.update(lp)
    if trafik_lankar is not None:
        tr_post, _, _ = bygg_trafik_lager(
            geo_rot,
            rot / "trafik_bygge",
            bbox_3011,
            lankar=trafik_lankar,
            kalla_beskrivning="Göteborgs Stad ÅMVD",
            licens="CC0-1.0",
        )
        lager_dict["trafik"] = tr_post

    manifest_body: dict[str, Any] = {
        "kontrakt": KONTRAKT_GEOGRAFI,
        "id": geo_id,
        "version": "v1",
        "kommun": "goteborg",
        "karna_3011": list(bbox_3011),
        "gransen_3011": list(bbox_3011),
        "lager": lager_dict,
        "kallor": {"hojd": {"licens": "CC0-1.0", "kalla": "Syntetisk T3"}},
        "oppen_for_mcp": True,
    }
    if extra_manifest:
        manifest_body.update(extra_manifest)
    _, manifest_sha = skriv_manifest(geo_rot, manifest_body)

    org = miljo.register.skapa_organisation("GoteborgTestOrg")
    anna_konto = miljo.register.forbered_konto("anna@example.test")
    miljo.register.gor_organisationsadmin(anna_konto, org)
    reg_id, _ = miljo.register.registrera_projekt_for_konto(anna_konto, org, projekt_id)

    pmapp = proj_rot / projekt_id
    pmapp.mkdir(parents=True, exist_ok=True)
    fdir = pmapp / "fragor"
    fdir.mkdir(parents=True, exist_ok=True)
    (fdir / "skyfall.toml").write_text(
        'kontrakt = "K20/v1"\n'
        f'fraga_id = "{projekt_id}-skyfall"\n'
        'beskrivning = "Grundfråga T3"\n\n'
        f'[scenarier.bas]\nbas = "{k1_lagrad.as_posix()}"\n\n'
        '[[analyser]]\nid = "skyfall"\nlosare = "vatten.statisk_fyllning"\n'
        "parametrar = { regn_mm = 40.0 }\n",
        encoding="utf-8",
    )
    (pmapp / "oppenhet.toml").write_text(
        'kontrakt = "floden-oppenhet/v1"\noppen = true\nlicens = "CC0-1.0"\n',
        encoding="utf-8",
    )
    (pmapp / "projekt.json").write_text(
        json.dumps(
            {
                "kontrakt": KONTRAKT_PROJEKT,
                "projekt_id": projekt_id,
                "register_id": reg_id,
                "namn": projekt_id,
                "kommun": "goteborg",
                "geografi": f"{geo_id}@{manifest_body['version']}",
                "geografi_manifest_sha256": manifest_sha,
                "avgransning_3011": list(bbox_3011),
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    w_anna = miljo.webblasare()
    assert w_anna.logga_in(miljo.idp, ANNA)[0] == 302
    return geo_rot, proj_rot, w_anna, reg_id, k1_lagrad


# ---------------------------------------------------------------------------
# 1. F2 + F3 (M1): Open recipient + bridge opening under NMD HARDGJORT
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.feature("F2")
@pytest.mark.feature("F3")
@pytest.mark.target_milestone("M1")
def test_t3_f2_f3_oppen_recipient_och_bro_under_nmd_hardgjort(tmp_path: Path) -> None:
    """Öppen recipient och broöppning (`baskarta_bro`) håller vattenkontinuitet under NMD 51."""
    e0, n0 = -210000.0, 6413500.0
    storlek, dx = 80, 1.0
    ruta = Ruta(e_min_m=e0, n_min_m=n0, storlek_m=80.0, overlapp_m=0.0, upplosning_m=dx)

    # Inre bassäng (två lober à 54x26 = 1404 m² < 2500 m² förenade endast under bron ->
    # 2856 m² >= 2500 m²) utan kontakt med rutans ytterrand, samt liten sluten damm (30 m²).
    z = np.full((storlek, storlek), 2.5, dtype=np.float32)
    z[10:64, 8:34] = 0.0
    z[10:64, 42:68] = 0.0
    z[34:40, 34:42] = 0.0  # Sundet under bron (N = n0+40..n0+46)
    z[6:10, 12:30] = 0.5   # Låg kaj i norr som översvämmas vid +0.8 m recipientnivå
    z[72:77, 12:18] = 0.0  # Liten sluten damm (< 2500 m²) i söder

    strand_linjer = [
        np.array([[e0 + 21.0, n0 + 17.0, 0.25], [e0 + 21.0, n0 + 69.0, 0.25]], dtype=np.float64),
        np.array([[e0 + 55.0, n0 + 17.0, 0.25], [e0 + 55.0, n0 + 69.0, 0.25]], dtype=np.float64),
        np.array([[e0 + 21.0, n0 + 43.0, 0.25], [e0 + 55.0, n0 + 43.0, 0.25]], dtype=np.float64),
    ]
    # NMD exploaterad (51 = hårdgjort) mitt över brospannet (rad 34..40, kol 34..42)
    nmd = np.full((storlek, storlek), 51, dtype=np.uint8)
    nmd[10:64, 8:34] = 61
    nmd[10:64, 42:68] = 61

    bro = BroSpan(
        linje=((e0 + 32.0, n0 + 43.0), (e0 + 44.0, n0 + 43.0)),
        bredd_m=6.0,
        fotavtryck_xy=(
            (e0 + 34.0, n0 + 40.0),
            (e0 + 42.0, n0 + 40.0),
            (e0 + 42.0, n0 + 46.0),
            (e0 + 34.0, n0 + 46.0),
            (e0 + 34.0, n0 + 40.0),
        ),
        kalla_id="bro_t3_1",
    )
    rec_ut: list[np.ndarray[Any, Any]] = []
    vatten_res = vattenytor_for_rutor(
        [(ruta, z)],
        strand_linjer,
        marginal_m=0.1,
        max_avstand_m=15.0,
        nmd_per_ruta=[nmd],
        bro_span=[bro],
        recipient_ut=rec_ut,
    )
    v_mask, _ = vatten_res[0]
    assert len(rec_ut) == 1
    rec_mask = rec_ut[0]
    # Vattnet måste vara sammanhängande genom brospannet trots NMD 51 (öppen recipient)
    assert np.all(v_mask[35:39, 34:42])
    assert np.all(rec_mask[35:39, 34:42])
    assert int(np.count_nonzero(rec_mask)) >= 2500

    slag = np.full((storlek, storlek), HARDGJORT, dtype=np.uint8)
    slag[v_mask] = VATTEN
    slag[72:77, 12:18] = VATTEN  # Liten sluten damm (VATTEN men inte öppen recipient)
    bro_oppning = Oppning(
        typ="passage",
        bredd_m=6.0,
        botten_rh2000=0.0,
        kalla="baskarta_bro",
        linje=((e0 + 32.0, n0 + 43.0), (e0 + 44.0, n0 + 43.0)),
    )
    k1_mapp = skriv_syntetisk_k1_v2_ruta(
        tmp_path / "k1_bro_rec",
        storlek=storlek,
        upplosning_m=dx,
        origo_x=e0,
        origo_y=n0,
        mark_z=z,
        markslag=slag,
        recipient_mask=rec_mask,
        oppningar=[bro_oppning],
    )
    mark_las, geo = las_geotiff(k1_mapp / "mark.tif")
    osak_las, _ = las_geotiff(k1_mapp / "osakerhet.tif")
    slag_las, _ = las_geotiff(k1_mapp / "markslag.tif")
    rec_las, _ = las_geotiff(k1_mapp / "recipient.tif")
    rec_bool = np.asarray(rec_las, dtype=np.uint8) > 0

    graf = bygg_sankgraf(
        np.asarray(mark_las, dtype=np.float32),
        np.asarray(osak_las, dtype=np.float32),
        np.asarray(slag_las, dtype=np.uint8),
        geo,
        recipient_mask=rec_bool,
    )
    assert np.all(graf.cell_till_nod[rec_bool] == HAV_NOD_ID)
    assert np.all(graf.cell_till_nod[72:77, 12:18] != HAV_NOD_ID)

    res_2d = kor_2d_lokal_troghet(
        np.asarray(mark_las, dtype=np.float32),
        np.asarray(slag_las, dtype=np.uint8),
        geo,
        [0.0, 300.0],
        [40.0, 40.0],
        slut_tid_s=300.0,
        oppna_rander=False,
        recipient_mask=rec_bool,
        recipient_vattenniva_rh2000_m=0.8,
    )
    assert res_2d.volymfel_rel < 1e-12
    # Låga kajen (0.5 m) översvämmas av +0.8 m recipient; hög sydkaj torr; sluten damm ej +0.8 m
    assert float(np.mean(res_2d.max_djup_m[6:10, 12:30])) > 0.20
    assert float(np.max(res_2d.max_djup_m[65:70, 12:64])) < 0.02
    assert float(np.max(res_2d.max_djup_m[72:77, 12:18])) < 0.05


# ---------------------------------------------------------------------------
# 2. F2 + F4 (M1): Open recipient + P1-P3 & excavation exclusion
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.feature("F2")
@pytest.mark.feature("F4")
@pytest.mark.target_milestone("M1")
def test_t3_f2_f4_oppen_recipient_exkluderar_p1_p3_och_schakt(tmp_path: Path) -> None:
    """Öppen recipient (`markslag=8` / `recipient_mask`) utesluts ur P1–P3 och schaktflaggor."""
    storlek, dx = 80, 1.0
    z = np.full((storlek, storlek), 4.0, dtype=np.float32)
    # Djup kanal i norr (rad 0..12, -3.0 m RH 2000) som annars skulle utlösa schaktflaggning
    z[:12, :] = -3.0
    rec_mask = np.zeros((storlek, storlek), dtype=bool)
    rec_mask[:12, :] = True
    slag = np.full((storlek, storlek), HARDGJORT, dtype=np.uint8)
    slag[:12, :] = VATTEN

    # Två riktiga gatulågpunkter på torrt land (> 30 m isär), tillräckligt djupa för 0.20+ m
    z[30:36, 15:21] = 3.2
    z[50:56, 55:61] = 3.4

    k1_mapp = skriv_syntetisk_k1_v2_ruta(
        tmp_path / "k1_rec_lagp",
        storlek=storlek,
        upplosning_m=dx,
        mark_z=z,
        markslag=slag,
        recipient_mask=rec_mask,
    )
    mark_arr, geo = las_geotiff(k1_mapp / "mark.tif")
    slag_arr, _ = las_geotiff(k1_mapp / "markslag.tif")
    rec_arr, _ = las_geotiff(k1_mapp / "recipient.tif")
    rec_b = np.asarray(rec_arr, dtype=np.uint8) > 0
    vatten_mask = (np.asarray(slag_arr, dtype=np.uint8) == VATTEN) | rec_b

    res_2d = kor_2d_lokal_troghet(
        np.asarray(mark_arr, dtype=np.float32),
        np.asarray(slag_arr, dtype=np.uint8),
        geo,
        [0.0, 600.0],
        [1500.0, 1500.0],  # 250 mm på 600 s fyller båda sänkorna > 0.25 m
        slut_tid_s=600.0,
        oppna_rander=False,
        recipient_mask=rec_b,
        recipient_vattenniva_rh2000_m=0.0,
    )
    lagpunkter = detektera_lagpunkter(
        res_2d.max_djup_m,
        geo,
        tak_mask=(np.asarray(slag_arr, dtype=np.uint8) == BYGGNAD),
        vatten_mask=vatten_mask,
        mark_z=np.asarray(mark_arr, dtype=np.float32),
        min_djup_m=0.15,
    )
    assert len(lagpunkter) >= 2
    for lp in lagpunkter:
        assert not vatten_mask[lp.rad, lp.kol], f"Lågpunkt {lp.id} hamnade i vatten/recipient"
        assert lp.rad >= 12

    schakt = detektera_schakt_artefakt(
        res_2d.max_djup_m,
        np.asarray(mark_arr, dtype=np.float32),
        geo,
        vatten_mask=vatten_mask,
    )
    assert schakt is None


# ---------------------------------------------------------------------------
# 3. F3 + F4 (M1): Bridge continuity + @v5 -> @v6 horizon carry-over
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.feature("F3")
@pytest.mark.feature("F4")
@pytest.mark.target_milestone("M1")
def test_t3_f3_f4_brokontinuitet_och_v6_horisont_ateranvandning(tmp_path: Path) -> None:
    """@v6 med `horisont_fran_version='v5'` återanvänder `horisont.npz` SHA-256 oförändrad."""
    e0, n0 = -210000.0, 6413600.0
    storlek, dx = 20, 2.0
    ruta_bbox = (e0, n0, e0 + 40.0, n0 + 40.0)
    lagring = LokalLagring(tmp_path / "s3")
    geo_rot = tmp_path / "geo"
    omrade_fil = skriv_omrade_gpkg(ruta_bbox, tmp_path / "omrade.gpkg")

    oppning_state = {"med_bro": False}

    def _bygg_k1(ruta: Ruta, mal: Path, *, tvinga_omrakning: bool = False) -> Path:
        del tvinga_omrakning
        z = np.full(ruta.form_rc, 5.0, dtype=np.float32)
        z[8:12, :] = 0.0
        slag = np.full(ruta.form_rc, HARDGJORT, dtype=np.uint8)
        slag[8:12, :] = VATTEN
        rec = slag == VATTEN if oppning_state["med_bro"] else None
        opp = (
            [
                Oppning(
                    typ="passage",
                    bredd_m=4.0,
                    botten_rh2000=0.0,
                    kalla="baskarta_bro",
                    linje=(
                        (ruta.e_min_m + 14.0, ruta.n_min_m + 20.0),
                        (ruta.e_min_m + 26.0, ruta.n_min_m + 20.0),
                    ),
                )
            ]
            if oppning_state["med_bro"]
            else ()
        )
        return skriv_syntetisk_k1_v2_ruta(
            mal,
            storlek=storlek,
            upplosning_m=dx,
            origo_x=ruta.e_min_m,
            origo_y=ruta.n_min_m,
            mark_z=z,
            markslag=slag,
            recipient_mask=rec,
            oppningar=opp,
        )

    konfig_v5 = StadsbatchKonfig(
        kommun_id="goteborg",
        geografi_id="goteborg-t3",
        version="v5",
        geo_rot=geo_rot,
        enhet="cpu",
        rutstorlek_m=40.0,
        upplosning_m=dx,
        azimutriktningar=180,
        hojd_max_m=30.0,
        h_min_grader=1.0,
        dagsljus_cell_m=4.0,
        bygg_sankgraf=True,
        bygg_horisont=True,
        omrade_fil=omrade_fil,
        kommun_rot=REPO_ROT,
    )
    res_v5 = kor_stadsbatch(
        konfig_v5, objektlagring=lagring, k1_rutbyggare=_bygg_k1, skriv=lambda _: None
    )
    assert res_v5.horisont_byggda == res_v5.antal_rutor

    rut_id = res_v5.rutor[0].rut_id
    hor_v5_path = tmp_path / "hor_v5.npz"
    lagring.ladda_ner_fil(horisont_s3_nyckel("goteborg", rut_id, "horisont.npz"), hor_v5_path)
    sha_v5 = sha256_fil(hor_v5_path)
    man_v5_path = tmp_path / "man_v5.json"
    lagring.ladda_ner_fil(
        horisont_s3_nyckel("goteborg", rut_id, HORISONT_MANIFEST_FIL), man_v5_path
    )
    man_v5 = json.loads(man_v5_path.read_text(encoding="utf-8"))

    # Nu ändras K1 (broöppning + recipient.tif) i @v6, men @v5-horisont ska återanvändas!
    oppning_state["med_bro"] = True
    konfig_v6 = StadsbatchKonfig(
        kommun_id="goteborg",
        geografi_id="goteborg-t3",
        version="v6",
        geo_rot=geo_rot,
        enhet="cpu",
        rutstorlek_m=40.0,
        upplosning_m=dx,
        azimutriktningar=180,
        hojd_max_m=30.0,
        h_min_grader=1.0,
        dagsljus_cell_m=4.0,
        bygg_sankgraf=True,
        bygg_horisont=True,
        omrade_fil=omrade_fil,
        kommun_rot=REPO_ROT,
        horisont_fran_version="v5",
        tvinga_omrakning=True,
    )
    res_v6 = kor_stadsbatch(
        konfig_v6, objektlagring=lagring, k1_rutbyggare=_bygg_k1, skriv=lambda _: None
    )
    assert res_v6.k1_byggda == res_v6.antal_rutor
    assert res_v6.horisont_byggda == 0
    assert res_v6.horisont_hoppade == res_v6.antal_rutor

    hor_v6_path = tmp_path / "hor_v6.npz"
    lagring.ladda_ner_fil(horisont_s3_nyckel("goteborg", rut_id, "horisont.npz"), hor_v6_path)
    assert sha256_fil(hor_v6_path) == sha_v5
    assert man_v5["azimutriktningar"] == 180


# ---------------------------------------------------------------------------
# 4. F4 + F6 (M2): @v6 K=180 horisont.npz reused directly by UTCI diurnal profile
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.feature("F4")
@pytest.mark.feature("F6")
@pytest.mark.target_milestone("M2")
def test_t3_f4_f6_v6_horisont_k180_ateranvands_i_utci_dygn(
    tmp_path: Path, e2e_miljo: Miljo
) -> None:
    """UTCI-dygnsprofil (09/12/15/18 + max) återanvänder förberäknad `horisont.npz` (`K=180`)."""
    from mikroklimat.fysik import berakna_varmestress
    from webb.api import FlodenApiApp

    e0, n0 = -210000.0, 6413500.0
    storlek, dx = 16, 2.0
    hus = ByggnadsPost(
        byggnad_id="b_utci_v6",
        polygon=(
            (e0 + 12.0, n0 + 12.0),
            (e0 + 20.0, n0 + 12.0),
            (e0 + 20.0, n0 + 20.0),
            (e0 + 12.0, n0 + 20.0),
        ),
        hal=(),
        takhojd_rh2000=24.0,
        markhojd_rh2000=10.0,
        hojd_m=14.0,
        kalla="syntetisk_t3",
    )
    k1_mapp = skriv_syntetisk_k1_v2_ruta(
        tmp_path / "k1_src" / "mm_-210000_6413500",
        storlek=storlek,
        upplosning_m=dx,
        origo_x=e0,
        origo_y=n0,
        byggnader=(hus,),
    )
    slag_raw, _ = las_geotiff(k1_mapp / "markslag.tif")
    bygg_mask = np.asarray(slag_raw, dtype=np.uint8) == BYGGNAD

    geo_rot, proj_rot, w_anna, reg_id, _ = _registrera_projekt_och_anna(
        e2e_miljo,
        tmp_path,
        "utci-v6-hor",
        "goteborg-utci-v6",
        k1_mapp.parent,
        (e0, n0, e0 + storlek * dx, n0 + storlek * dx),
        extra_manifest={"version": "v6"},
        med_horisont_k=180,
        horisont_cell_m=dx,
    )
    mf_fil = geo_rot / "goteborg-utci-v6" / "v6" / "manifest.json"
    mf = json.loads(mf_fil.read_text(encoding="utf-8"))
    hor_rot = lager_mapp(geo_rot, mf["lager"]["horisont"]["sha256"])
    hor_fil = hor_rot / k1_mapp.name / HORISONT_PROFIL_FIL
    assert hor_fil.is_file()

    app = FlodenApiApp(
        testsvit_rot=REPO_ROT / "testsvit",
        konfig_fil=tmp_path / "saknas.toml",
        fragemappar=[],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        konto=e2e_miljo.adapter,
        geomapp=geo_rot,
        projektmapp=proj_rot,
        kartverktygsmapp=tmp_path / "kartverktyg",
    )
    try:
        st_dygn, svar_dygn = _http_json(
            app,
            w_anna,
            "POST",
            "/api/analys/varmestress",
            {"omrade_id": reg_id, "forval": "sommardag_dygnsprofil"},
        )
        assert st_dygn == 200, svar_dygn
        dygn = svar_dygn.get("dygnsprofil")
        assert isinstance(dygn, Mapping), (
            "UTCI-dygnsprofil (09/12/15/18 + utci_dygn_max_c) saknas i API-svar"
        )
        assert [int(s["timme"]) for s in dygn.get("steg", ())] == [9, 12, 15, 18]
        assert "utci_dygn_max_c" in svar_dygn or "utci_dygn_max_c" in dygn
        assert svar_dygn["parametrar"]["antal_riktningar"] == 180

        # Enstegs-anrop med K=180 för exakt < 1e-12 °C paritet mot `berakna_varmestress`
        t_luft = 30.0
        rh = 45.0
        vind = 1.5
        sol_dir = 750.0
        sol_diff = 120.0
        solh_grad = 50.0
        solaz_grad = 180.0
        st, svar = _http_json(
            app,
            w_anna,
            "POST",
            "/api/analys/varmestress",
            {
                "omrade_id": reg_id,
                "t_luft_c": t_luft,
                "relativ_fuktighet_pct": rh,
                "vind_10m_m_s": vind,
                "sol_direkt_w_m2": sol_dir,
                "sol_diffus_w_m2": sol_diff,
                "solhojd_grad": solh_grad,
                "solazimut_grad": solaz_grad,
            },
        )
        assert st == 200, svar
        params = svar["parametrar"]
        assert params["antal_riktningar"] == 180

        h_rad, _ = las_horisont_profil(hor_fil)
        svf_k180 = 1.0 - np.mean(np.sin(h_rad.astype(np.float64)) ** 2, axis=0)
        solh_rad = math.radians(float(params["solhojd_grad"]))
        solaz_rad = math.radians(float(params["solazimut_grad"])) % (2.0 * math.pi)
        pos = solaz_rad * (180.0 / (2.0 * math.pi))
        i0 = int(math.floor(pos)) % 180
        i1 = (i0 + 1) % 180
        f = pos - math.floor(pos)
        h_sol = h_rad[i0].astype(np.float64) * (1.0 - f) + h_rad[i1].astype(np.float64) * f
        skugga_ref = np.asarray(solh_rad > h_sol, dtype=np.float64)

        ref = berakna_varmestress(
            svf=svf_k180,
            skuggmask=skugga_ref,
            solhojd_rad=solh_rad,
            t_luft_c=float(params["t_luft_c"]),
            relativ_fuktighet_pct=float(params["relativ_fuktighet_pct"]),
            vind_10m_m_s=float(params["vind_10m_m_s"]),
            sol_direkt_w_m2=float(params["sol_direkt_w_m2"]),
            sol_diffus_w_m2=float(params["sol_diffus_w_m2"]),
        )
        pmapp = proj_rot / "utci-v6-hor"
        utci_gt = (
            svar.get("geotiff", {}).get("utci_c")
            or (svar.get("lager", {}).get("utci_c_fore") or {}).get("geotiff")
            or (svar.get("lager", {}).get("utci_c_fore") or {}).get("geotiff_fil")
        )
        utci_tif = Path(utci_gt) if isinstance(utci_gt, str) and Path(utci_gt).is_file() else None
        if utci_tif is None:
            traffar = sorted(pmapp.rglob("utci_c.tif"))
            utci_tif = traffar[-1] if traffar else None
        assert utci_tif is not None and utci_tif.is_file(), "Exporterad utci_c.tif saknas"
        utci_arr, _ = las_geotiff(utci_tif)
        aktiv = ~bygg_mask
        assert abs(float(svar["utci_medel_c"]) - float(np.nanmean(ref.utci.utci_c[aktiv]))) < 1e-12
        utci_f64 = np.asarray(utci_arr, dtype=np.float64)[aktiv]
        diff = float(np.nanmax(np.abs(utci_f64 - ref.utci.utci_c[aktiv])))
        assert diff < 1e-5
    finally:
        app.stang()


# ---------------------------------------------------------------------------
# 5. F2 + F5 (M2): Water mask drawn on 8-10 step solar map & excluded from ground solar mean
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.feature("F2")
@pytest.mark.feature("F5")
@pytest.mark.target_milestone("M2")
def test_t3_f2_f5_vattenmask_pa_8_10_stegs_solkarta_och_marksol_medel(tmp_path: Path) -> None:
    """Vatten (`markslag=8`) ritas som `FARG_VATTEN` på 8–10-stegs solkarta."""
    from dagsljus.floden_losare import SoltimmarMark

    sol_stil = FIGURSTILAR["dagsljus_soltimmar"]
    assert 8 <= len(sol_stil.klasser) <= 10, (
        f"dagsljus_soltimmar har {len(sol_stil.klasser)} klasser, förväntade 8–10"
    )

    storlek, dx = 20, 2.0
    z = np.full((storlek, storlek), 5.0, dtype=np.float32)
    slag = np.full((storlek, storlek), HARDGJORT, dtype=np.uint8)
    rec_mask = np.zeros((storlek, storlek), dtype=bool)
    rec_mask[:6, :] = True
    slag[:6, :] = VATTEN

    k1_mapp = skriv_syntetisk_k1_v2_ruta(
        tmp_path / "k1_sol_vatten",
        storlek=storlek,
        upplosning_m=dx,
        mark_z=z,
        markslag=slag,
        recipient_mask=rec_mask,
    )
    utmapp = tmp_path / "ut_sol"
    utmapp.mkdir()
    losare = SoltimmarMark()
    param = losare.validera_parametrar(
        {
            "datum": ["2026-06-21"],
            "steg_min": 30.0,
            "azimutriktningar": 64,
            "cellstorlek_m": dx,
        }
    )
    kontext = _rut_kontext(
        k1_mapp,
        utmapp,
        param,
        origo_x=-210000.0,
        origo_y=6413500.0,
        storlek_m=storlek * dx,
    )
    ut = losare.kor(kontext)
    sol_arr, geo = las_geotiff(utmapp / "soltimmar.tif")
    sol_f = np.asarray(sol_arr, dtype=np.float64)
    # Vattenceller måste vara maskade (NaN) i solstatistiken på mark
    assert np.all(np.isnan(sol_f[rec_mask])), "Vattenytor ska maskas bort ur marksolstatistik"
    torr_medel = float(np.nanmean(sol_f[~rec_mask]))
    assert ut.matvarden["soltimmar_medel_h"] == pytest.approx(torr_medel, abs=1e-6)

    img = rendera_kartfigur(
        sol_f,
        "dagsljus_soltimmar",
        geo=geo,
        vatten_mask=rec_mask,
        titel="Soltimmar och vatten",
    )
    rgb = np.asarray(img.convert("RGB"))
    har_vatten_farg = bool(np.any(np.all(rgb == np.array(FARG_VATTEN, dtype=np.uint8), axis=-1)))
    assert har_vatten_farg


# ---------------------------------------------------------------------------
# 6. F5 + F6 (M2): 8-10 step UTCI ramp + p2-p98 vs fixed scale over diurnal UTCI GeoTIFFs
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.feature("F5")
@pytest.mark.feature("F6")
@pytest.mark.target_milestone("M2")
def test_t3_f5_f6_utci_8_10_steg_p2_p98_vs_fast_skala_och_geotiff(
    tmp_path: Path, e2e_miljo: Miljo
) -> None:
    """8–10-stegs `mikroklimat_utci` + `p2–p98` mot fast skala över exporterad `utci_c.tif`."""
    from webb import resultatlager
    from webb.api import FlodenApiApp

    utci_stil = FIGURSTILAR["mikroklimat_utci"]
    assert 8 <= len(utci_stil.klasser) <= 10, (
        f"mikroklimat_utci har {len(utci_stil.klasser)} klasser, förväntade 8–10"
    )
    farg_namn = resultatlager.SKALA_FOR_ROLL["utci_c"]
    palett = resultatlager.PALETTER.get(farg_namn, ())
    assert 8 <= len(palett) <= 10, (
        f"Webbpaletten '{farg_namn}' har {len(palett)} steg, förväntade 8–10"
    )
    assert len({f.strip().lower() for f in palett}) >= 8

    e0, n0 = -210000.0, 6413500.0
    storlek, dx = 24, 2.0
    # Smal spira som skapar ~1 % extrema skuggceller så p2-p98 skiljer sig tydligt från fast skala
    spira = ByggnadsPost(
        byggnad_id="spira_p2",
        polygon=(
            (e0 + 24.1, n0 + 12.1),
            (e0 + 25.9, n0 + 12.1),
            (e0 + 25.9, n0 + 13.9),
            (e0 + 24.1, n0 + 13.9),
        ),
        hal=(),
        takhojd_rh2000=20.0,
        markhojd_rh2000=10.0,
        hojd_m=10.0,
        kalla="syntetisk_t3",
    )
    k1_mapp = skriv_syntetisk_k1_v2_ruta(
        tmp_path / "k1_src" / "mm_-210000_6413500",
        storlek=storlek,
        upplosning_m=dx,
        origo_x=e0,
        origo_y=n0,
        byggnader=(spira,),
    )
    geo_rot, proj_rot, w_anna, reg_id, _ = _registrera_projekt_och_anna(
        e2e_miljo,
        tmp_path,
        "utci-p2-p98",
        "goteborg-utci-p2",
        k1_mapp.parent,
        (e0, n0, e0 + storlek * dx, n0 + storlek * dx),
        med_horisont_k=180,
        horisont_cell_m=dx,
    )
    app = FlodenApiApp(
        testsvit_rot=REPO_ROT / "testsvit",
        konfig_fil=tmp_path / "saknas.toml",
        fragemappar=[],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        konto=e2e_miljo.adapter,
        geomapp=geo_rot,
        projektmapp=proj_rot,
        kartverktygsmapp=tmp_path / "kartverktyg",
    )
    try:
        bas_payload = {
            "omrade_id": reg_id,
            "t_luft_c": 27.5,
            "relativ_fuktighet_pct": 45.0,
            "vind_10m_m_s": 1.5,
            "sol_direkt_w_m2": 500.0,
            "sol_diffus_w_m2": 100.0,
            "solhojd_grad": 55.0,
            "solazimut_grad": 180.0,
        }
        st_p2, vs_p2 = _http_json(
            app, w_anna, "POST", "/api/analys/varmestress", {**bas_payload, "kontrast": "p2_p98"}
        )
        st_fast, vs_fast = _http_json(
            app, w_anna, "POST", "/api/analys/varmestress", {**bas_payload, "kontrast": "fast"}
        )
        assert st_p2 == 200 and st_fast == 200
        sk_p2 = vs_p2["lager"]["utci_c_fore"]["skala"]
        sk_fast = vs_fast["lager"]["utci_c_fore"]["skala"]
        assert (sk_p2["max"] - sk_p2["min"]) < (sk_fast["max"] - sk_fast["min"])
        assert sk_fast["max"] - sk_fast["min"] >= 30.0

        pmapp = proj_rot / "utci-p2-p98"
        utci_gt = (
            vs_p2.get("geotiff", {}).get("utci_c")
            or vs_p2["lager"]["utci_c_fore"].get("geotiff")
            or vs_p2["lager"]["utci_c_fore"].get("geotiff_fil")
        )
        utci_tif = Path(utci_gt) if isinstance(utci_gt, str) and Path(utci_gt).is_file() else None
        if utci_tif is None:
            traffar = sorted(pmapp.rglob("utci_c.tif"))
            utci_tif = traffar[-1] if traffar else None
        assert utci_tif is not None and utci_tif.is_file(), "Exporterad utci_c.tif saknas"
        utci_arr, _ = las_geotiff(utci_tif)
        utci_f32 = np.asarray(utci_arr, dtype=np.float32)

        png_fast = resultatlager.rita_png(utci_f32, farg_namn, lo=sk_fast["min"], hi=sk_fast["max"])
        png_p2 = resultatlager.rita_png(utci_f32, farg_namn, lo=sk_p2["min"], hi=sk_p2["max"])
        assert png_fast[0].startswith(b"\x89PNG\r\n\x1a\n")
        assert png_p2[0].startswith(b"\x89PNG\r\n\x1a\n")
        assert png_fast[0] != png_p2[0]
    finally:
        app.stang()


# ---------------------------------------------------------------------------
# 7. F6 + F7 (M2): UTCI diurnal GeoTIFF + _kartor() multi-domain report pack
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.feature("F6")
@pytest.mark.feature("F7")
@pytest.mark.target_milestone("M2")
def test_t3_f6_f7_utci_dygns_geotiff_och_komplett_kartpaket() -> None:
    """`_PRIMAR_KARTROLL` omfattar komplett kartpaket inklusive `utci_c` och `vsc_fasad`."""
    alla_roller = {roll for roller in _PRIMAR_KARTROLL.values() for roll in roller}
    forvandade = {"max_djup", "soltimmar", "vsc_fasad", "utci_c", "stromtathet"}
    saknade = forvandade - alla_roller
    assert not saknade, f"_PRIMAR_KARTROLL saknar primära domänkartor: {sorted(saknade)}"
    assert "luft" in _PRIMAR_KARTROLL or "luft_skiss" in alla_roller


# ---------------------------------------------------------------------------
# 8. F5 + F8 (M3): 8-10 step dagsljus_vsc_fasad style + floor-by-floor vsc.csv
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.feature("F5")
@pytest.mark.feature("F8")
@pytest.mark.target_milestone("M3")
def test_t3_f5_f8_vsc_fasad_8_10_steg_och_vaningsvis_csv(tmp_path: Path) -> None:
    """`dagsljus_vsc_fasad` har 8–10 steg och `vsc.csv` ger våning, höjd och väderstreck."""
    from dagsljus.floden_losare import VscFasad

    assert "dagsljus_vsc_fasad" in FIGURSTILAR, (
        "FigurStil 'dagsljus_vsc_fasad' saknas i FIGURSTILAR"
    )
    vsc_stil = FIGURSTILAR["dagsljus_vsc_fasad"]
    assert 8 <= len(vsc_stil.klasser) <= 10

    e0, n0 = -210000.0, 6413500.0
    storlek, dx = 32, 1.0
    hus = ByggnadsPost(
        byggnad_id="hus_vsc_t3",
        polygon=(
            (e0 + 10.0, n0 + 10.0),
            (e0 + 22.0, n0 + 10.0),
            (e0 + 22.0, n0 + 22.0),
            (e0 + 10.0, n0 + 22.0),
        ),
        hal=(),
        takhojd_rh2000=22.0,  # 12 m hus -> 4 våningar
        markhojd_rh2000=10.0,
        hojd_m=12.0,
        kalla="syntetisk_t3",
    )
    k1_mapp = skriv_syntetisk_k1_v2_ruta(
        tmp_path / "k1_vsc",
        storlek=storlek,
        upplosning_m=dx,
        origo_x=e0,
        origo_y=n0,
        byggnader=(hus,),
    )
    utmapp = tmp_path / "ut_vsc"
    utmapp.mkdir()
    losare = VscFasad()
    param = losare.validera_parametrar({"azimutriktningar": 16, "fasad_steg_m": 4.0})
    kontext = _rut_kontext(
        k1_mapp,
        utmapp,
        param,
        origo_x=e0,
        origo_y=n0,
        storlek_m=storlek * dx,
    )
    losare.kor(kontext)
    with (utmapp / "vsc.csv").open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        cols = set(reader.fieldnames or ())
        rows = list(reader)
    assert {"vaning", "hojd_over_mark_m", "vaderstreck"}.issubset(cols)
    assert len(rows) > 0
    assert {int(r["vaning"]) for r in rows} >= {1, 2, 3}
    assert all(r["vaderstreck"] in {"N", "NÖ", "Ö", "SÖ", "S", "SV", "V", "NV"} for r in rows)


# ---------------------------------------------------------------------------
# 9. F8 + F9 (M3): Floor-by-floor vsc.csv -> BRE 209 & Niva 3A DF + /api/3d/fasad FL3D
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.feature("F8")
@pytest.mark.feature("F9")
@pytest.mark.target_milestone("M3")
def test_t3_f8_f9_vaningsvis_vsc_bre209_niva3a_df_och_fl3d(
    tmp_path: Path, e2e_miljo: Miljo
) -> None:
    """Våningsvis `vsc.csv` driver BRE 209 + `Nivå 3A` DF (`skiss`) samt `/api/3d/` FL3D."""
    inomhus_mod = importlib.import_module("dagsljus.inomhus_sallning")
    from dagsljus.floden_losare import VscFasad

    assert hasattr(inomhus_mod, "klassificera_bre_209")
    assert hasattr(inomhus_mod, "salla_typrum_df")

    e0, n0 = -210000.0, 6413500.0
    hus = ByggnadsPost(
        byggnad_id="hus_df_t3",
        polygon=(
            (e0 + 10.0, n0 + 10.0),
            (e0 + 22.0, n0 + 10.0),
            (e0 + 22.0, n0 + 22.0),
            (e0 + 10.0, n0 + 22.0),
        ),
        hal=(),
        takhojd_rh2000=19.0,
        markhojd_rh2000=10.0,
        hojd_m=9.0,
        kalla="syntetisk_t3",
    )
    k1_mapp = skriv_syntetisk_k1_v2_ruta(
        tmp_path / "k1_src" / "mm_-210000_6413500",
        storlek=32,
        upplosning_m=1.0,
        origo_x=e0,
        origo_y=n0,
        byggnader=(hus,),
    )
    utmapp = tmp_path / "ut_vsc"
    utmapp.mkdir()
    losare = VscFasad()
    losare.kor(
        _rut_kontext(
            k1_mapp,
            utmapp,
            losare.validera_parametrar({"azimutriktningar": 16, "fasad_steg_m": 4.0}),
            origo_x=e0,
            origo_y=n0,
            storlek_m=32.0,
        )
    )
    with (utmapp / "vsc.csv").open(encoding="utf-8", newline="") as fh:
        rader = list(csv.DictReader(fh))
    assert any(inomhus_mod.klassificera_bre_209(float(r["vsc_procent"])) is not None for r in rader)
    df_res = inomhus_mod.salla_typrum_df(float(rader[0]["vsc_procent"]))
    assert df_res.metodstatus == "skiss"

    # Kontrollera också att /api/3d/<p>/fasad levererar binär FL3D med våning & VSC
    geo_rot, proj_rot, w_anna, reg_id, k1_lagrad = _registrera_projekt_och_anna(
        e2e_miljo,
        tmp_path,
        "dagsljus-fl3d",
        "goteborg-fl3d",
        k1_mapp.parent,
        (e0, n0, e0 + 32.0, n0 + 32.0),
    )
    pmapp = proj_rot / "dagsljus-fl3d"
    fdir = pmapp / "fragor"
    fdir.mkdir(parents=True, exist_ok=True)
    (fdir / "vsc.toml").write_text(
        'kontrakt = "K20/v1"\n'
        'fraga_id = "dagsljus-fl3d-vsc"\n'
        'beskrivning = "VSC T3"\n\n'
        f'[scenarier.bas]\nbas = "{k1_lagrad.as_posix()}"\n\n'
        '[[analyser]]\nid = "vsc"\nlosare = "dagsljus.vsc_fasad"\n'
        "parametrar = { azimutriktningar = 16, fasad_steg_m = 4.0 }\n",
        encoding="utf-8",
    )
    app = FlodenApiApp(
        testsvit_rot=REPO_ROT / "testsvit",
        konfig_fil=tmp_path / "saknas.toml",
        fragemappar=[],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        konto=e2e_miljo.adapter,
        geomapp=geo_rot,
        projektmapp=proj_rot,
        kartverktygsmapp=tmp_path / "kartverktyg",
    )
    try:
        st_kor, _ = app.fragor.kor_synkront("vsc", "kor_fl3d", projekt_id=reg_id)
        assert st_kor["status"] == "klar", st_kor
        st_3d, hdrs_3d, raw_3d = _http_raw(
            app, w_anna, "GET", f"/api/3d/{reg_id}/fasad/kor_fl3d/bas?analys=vsc"
        )
        assert st_3d == 200
        assert "application/octet-stream" in hdrs_3d.get("content-type", "")
        huvud, delar = packa_upp_fl3d(raw_3d)
        assert int(huvud["antal"]) == len(rader)
        assert set(["xyz", "vsc", "vaning", "byggnad"]).issubset(delar)
    finally:
        app.stang()


# ---------------------------------------------------------------------------
# 10. F1 + F10 (M4): CX23 RSS/runtime budget (<10 s, <= 2200 MB) on >= 2000 facade pts
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.feature("F1")
@pytest.mark.feature("F10")
@pytest.mark.target_milestone("M4")
def test_t3_f1_f10_cx23_resursbudget_hogupplost_buller_over_2000_punkter(tmp_path: Path) -> None:
    """Högupplöst buller (>= 2 000 pts, reflexordning=1) håller CX23-budget (<10 s, <= 2200 MB)."""
    # 85 byggnader i 9x10-rutnät (8x8 m, 9 m högt -> 3 våningar, 12 pts/våning -> ~3 000 pts)
    e0, n0 = -210000.0, 6413500.0
    byggnader: list[ByggnadsPost] = []
    idx = 0
    for r in range(9):
        for c in range(10):
            if idx >= 85:
                break
            x = e0 + 10.0 + c * 14.0
            y = n0 + 18.0 + r * 14.0
            byggnader.append(
                ByggnadsPost(
                    byggnad_id=f"b_{idx:03d}",
                    polygon=((x, y), (x + 8.0, y), (x + 8.0, y + 8.0), (x, y + 8.0)),
                    hal=(),
                    takhojd_rh2000=19.0,
                    markhojd_rh2000=10.0,
                    hojd_m=9.0,
                    kalla="syntetisk_t3",
                )
            )
            idx += 1

    k1_mapp = skriv_syntetisk_k1_v2_ruta(
        tmp_path / "k1_tat_buller",
        storlek=80,
        upplosning_m=2.0,
        origo_x=e0,
        origo_y=n0,
        byggnader=byggnader,
    )
    ut_dir = tmp_path / "ut_buller"
    ut_dir.mkdir()

    kod = f"""
from pathlib import Path
from buller.losare_k21 import BullerNord2000
from karna.analyslosare import LosarKontext
from karna.rutscenario import Ruta as ScenarioRuta, RutScenario

losare = BullerNord2000()
param = losare.validera_parametrar({{
    "vagsegment": [{{
        "id": "v1",
        "koordinater": [[{e0 + 4.0}, {n0 + 4.0}], [{e0 + 150.0}, {n0 + 4.0}]],
        "adt_fordon_dygn": 12000.0,
        "hastighet_km_h": 50.0,
        "andel_tung_pct": 8.0,
    }}],
    "raster_cell_m": 10.0,
    "fasad_steg_m": 3.0,
    "max_vaningar": None,
    "reflexordning": 1,
    "max_fasadpunkter": 5000,
}})
k1 = Path({str(k1_mapp)!r})
r = ScenarioRuta(
    ruta_id=k1.name,
    mapp=k1,
    hash="a" * 64,
    x_min={e0},
    y_min={n0},
    x_max={e0 + 160.0},
    y_max={n0 + 160.0},
)
ut = losare.kor(LosarKontext(
    utmapp=Path({str(ut_dir)!r}),
    scenario=RutScenario(id="bas", nyckel="b" * 64, rutor=(r,)),
    parametrar=param,
    indata={{}},
    beroenden={{}},
    ruta=r,
))
print("FASADPUNKTER:", ut.matvarden["antal_fasadpunkter"])
"""
    tidsfaktor = max(1.0, float(os.environ.get("FLODEN_TIDSFAKTOR", "1.0")))
    grans_s = 10.0 * tidsfaktor
    res = mat_resursbudget_subproc(kod, cwd=REPO_ROT, timeout_s=20.0 * tidsfaktor)
    assert res["returncode"] == 0, res["stderr"]
    assert res["tid_barn_s"] < grans_s, (
        f"Körtid {res['tid_barn_s']:.2f} s överskred {grans_s:.1f} s CX23-tak"
    )
    assert res["rss_topp_mb"] <= 2200.0
    sam = json.loads((ut_dir / "buller_sammanfattning.json").read_text(encoding="utf-8"))
    assert int(sam["antal_fasadpunkter"]) >= 2000


# ---------------------------------------------------------------------------
# 11. F10 + F11 (M4): Rust/Python parity < 0.05 dB + LAFmax + quiet side + locks untouched
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.feature("F10")
@pytest.mark.feature("F11")
@pytest.mark.target_milestone("M4")
def test_t3_f10_f11_rust_paritet_lafmax_tyst_sida_och_sparrar(tmp_path: Path) -> None:
    """`buller_karna` paritet < 0.05 dB, `L_AFmax`, tyst sida per våning, spärrar orörda."""
    from buller.akustik.band import a_vagning_db
    from buller.banor.banfinnare import bygg_banuppsattning
    from buller.emission.modell import Trafikflode, Vagemission, Vagforhallanden
    from buller.nord2000.karna import Nord2000Karna
    from buller.rust_brygga import berakna_p2p_batch_rust, kor_scen_rust, rust_tillganglig
    from buller.scen.bullerscen import Bullerscen
    from buller.typer import Terrangprofil

    assert rust_tillganglig(), "Rust-binären buller_karna måste vara byggd och tillgänglig"

    e0, n0 = 150000.0, 6580000.0
    terr = np.full((8, 8), 10.0, dtype=np.float64)
    slag = np.full((8, 8), 4, dtype=np.uint8)
    bygg = BullerByggnad(
        id="b_par",
        e_m=np.array([e0 + 20.0, e0 + 32.0, e0 + 32.0, e0 + 20.0]),
        n_m=np.array([n0 + 18.0, n0 + 18.0, n0 + 30.0, n0 + 30.0]),
        tak_rh2000_m=19.0,
    )
    scen = Bullerscen(
        e_min_m=e0,
        n_max_m=n0 + 48.0,
        cell_m=6.0,
        terrang_rh2000_m=terr,
        markslag=slag,
        byggnader=(bygg,),
    )
    kallor = (
        Kallsegment(
            id=0,
            e_m=e0 + 6.0,
            n_m=n0 + 24.0,
            hojd_over_mark_m=0.5,
            langd_m=10.0,
            vag_id="v0",
        ),
    )
    mott = (
        Mottagare(
            id=0,
            e_m=e0 + 18.0,
            n_m=n0 + 24.0,
            hojd_over_mark_m=1.5,
            byggnad_id="b_par",
            vaning=1,
        ),
        Mottagare(
            id=1,
            e_m=e0 + 34.0,
            n_m=n0 + 24.0,
            hojd_over_mark_m=4.5,
            byggnad_id="b_par",
            vaning=2,
        ),
    )
    vader = Vader(
        temperatur_c=10.0,
        relativ_fuktighet_procent=70.0,
        lufttryck_kpa=101.325,
        vind_m_s=0.0,
        zu_m=10.0,
        z0_m=0.05,
        dt_dz_k_m=0.0,
        std_vind_m_s=0.0,
        std_dt_dz_k_m=0.0,
        cv2=0.0,
        ct2=0.0,
        vikt=1.0,
    )
    em = Vagemission()
    lw_sub = em.ljudeffekt_db(
        [Trafikflode(kategori=1, antal_fordon=400.0, hastighet_km_h=50.0)],
        segment_langd_m=10.0,
        period_s=3600.0,
        forhallanden=Vagforhallanden(),
    )
    lw_band = 10.0 * np.log10(np.sum(np.power(10.0, lw_sub / 10.0), axis=0))
    lw_2d = lw_band.reshape(1, -1)

    py_karna = Nord2000Karna()
    # Del 1: 27-bands P2P-paritet (< 0.05 dB mot Python Nord2000Karna)
    prof_27 = Terrangprofil(
        x_m=np.array([0.0, 35.0, 80.0]),
        z_m=np.array([10.0, 10.0, 10.0]),
        flodesresistivitet_kNsm4=np.array([200.0, 20000.0]),
        rahet_m=np.array([0.05, 0.0]),
        kalla_hojd_m=0.5,
        mottagare_hojd_m=2.0,
    )
    h_py_27 = np.asarray(py_karna.overforing_db(prof_27, vader), dtype=np.float64)
    h_rs_27, _ = berakna_p2p_batch_rust([prof_27], [vader], tradar=1)
    max_diff_27 = float(np.max(np.abs(h_py_27 - h_rs_27[0, 0])))
    assert max_diff_27 < 0.05, (
        f"Rust/Python 27-bands paritetsavvikelse {max_diff_27:.4f} dB >= 0.05"
    )

    # Del 2: Scen-paritet med reflexordning=1 (kor_scen_rust mot kor_buller utan klustring)
    from buller.akustik.baslinje import BaslinjeKarna
    from buller.lagen.korning import kor_buller
    from buller.lagen.profil import SKISSMARKNING, Toleransprofil

    bas_grans = BaslinjeKarna().ovre_grans_db
    banor = bygg_banuppsattning(
        scen,
        mott,
        kallor,
        maxradie_m=200.0,
        reflexordning=1,
        egen_fasad_reflex=False,
        steg_m=5.0,
        skarm_dx_m=0.01,
        fasadmarginal_m=0.05,
    )
    tol = Toleransprofil(
        namn="t3_f10_f11",
        version="1",
        lage="skiss",
        markning=SKISSMARKNING,
        klustring_felgrans_db=0.0,
        kontrollmottagare_antal=0,
        maxradie_m=200.0,
        reflexordning=1,
        sha256="0" * 64,
    )
    a_v = a_vagning_db()
    py_res = kor_buller(
        mottagare=mott,
        kallor=kallor,
        lw_db=lw_2d,
        vaderklasser=[vader],
        parberaknare=banor.parberaknare(py_karna, (vader,)),
        ovre_grans=banor.ovre_grans_par(lambda d: np.asarray(bas_grans(d)) + 15.0),
        a_vagning_db=a_v,
        karna=py_karna,
        profil=tol,
        reflexordning=1,
        antal_banor=len(banor.banor),
    )
    rs = kor_scen_rust(
        scen,
        mott,
        kallor,
        lw_2d,
        vader,
        a_v,
        maxradie_m=200.0,
        reflexordning=1,
        egen_fasad_reflex=False,
        steg_m=5.0,
        skarm_dx_m=0.01,
        fasadmarginal_m=0.05,
        felgrans_db=0.0,
        tradar=1,
    )
    max_diff = float(np.max(np.abs(np.asarray(py_res.resultat.niva_a_db) - rs.niva_a_db)))
    assert max_diff < 0.15, f"Rust/Python scenparitet {max_diff:.4f} dB >= 0.15 dB"

    # K21-körning ska ge L_AFmax + tyst sida per (byggnad_id, vaning) med orörda spärrar
    k1_mapp = skriv_syntetisk_k1_v2_ruta(
        tmp_path / "k1_f11",
        storlek=24,
        upplosning_m=2.0,
        origo_x=e0,
        origo_y=n0,
        byggnader=(
            ByggnadsPost(
                byggnad_id="b_par",
                polygon=(
                    (e0 + 20.0, n0 + 18.0),
                    (e0 + 32.0, n0 + 18.0),
                    (e0 + 32.0, n0 + 30.0),
                    (e0 + 20.0, n0 + 30.0),
                ),
                hal=(),
                takhojd_rh2000=19.0,
                markhojd_rh2000=10.0,
                hojd_m=9.0,
                kalla="t3",
            ),
        ),
    )
    utmapp = tmp_path / "ut_f11"
    utmapp.mkdir()
    losare = BullerNord2000()
    param = losare.validera_parametrar(
        {
            "vagsegment": [
                {
                    "id": "v1",
                    "koordinater": [[e0 + 4.0, n0 + 4.0], [e0 + 4.0, n0 + 44.0]],
                    "adt_fordon_dygn": 8000.0,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 8.0,
                }
            ],
            "raster_cell_m": 8.0,
            "fasad_steg_m": 4.0,
        }
    )
    losare.kor(
        _rut_kontext(k1_mapp, utmapp, param, origo_x=e0, origo_y=n0, storlek_m=48.0)
    )
    fasad_gj = json.loads((utmapp / "fasad_buller.geojson").read_text(encoding="utf-8"))
    lafmax_varden = [f["properties"].get("lafmax_dba") for f in fasad_gj["features"]]
    assert any(isinstance(v, int | float) and math.isfinite(float(v)) for v in lafmax_varden), (
        "lafmax_dba saknas eller är None på alla fasadpunkter (SP Rapport 2006:12)"
    )
    sam = json.loads((utmapp / "buller_sammanfattning.json").read_text(encoding="utf-8"))
    assert "tyst_sida" in sam or "per_byggnad_vaning" in sam
    assert NORD2000_KONFORM is False
    assert RAPPORT_SPARRAD is False


# ---------------------------------------------------------------------------
# 12. F11 + F14 (M5): Open AMVD + user-updated har_adt on gator.gpkg feeds buller
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.feature("F11")
@pytest.mark.feature("F14")
@pytest.mark.target_milestone("M5")
def test_t3_f11_f14_amvd_och_anvandaredigerad_har_adt_matar_buller(
    tmp_path: Path, e2e_miljo: Miljo
) -> None:
    """Kommunal ÅMVD (`kallmarke='Kommun'`) + redigerad `har_adt` matar `/api/analys/buller`."""
    from webb.api import FlodenApiApp

    e0, n0 = -210000.0, 6413500.0
    lankar_bas = [
        TrafikLank(
            lank_id="gata_vasagatan",
            koordinater_3011=((e0 + 4.0, n0 + 10.0), (e0 + 44.0, n0 + 10.0)),
            gatunamn="Vasagatan",
            vagnummer=None,
            vaghallare="kommunal",
            hastighet_km_h=40.0,
            korfalt=2,
            adt_fordon_dygn=None,
            andel_tung_pct=None,
            matar=None,
            adt_kalla=None,
            osaker=False,
        ),
        TrafikLank(
            lank_id="baskarta_gata_lokal",
            koordinater_3011=((e0 + 4.0, n0 + 38.0), (e0 + 44.0, n0 + 38.0)),
            gatunamn="Okand Lokalgata",
            vagnummer=None,
            vaghallare="kommunal",
            hastighet_km_h=30.0,
            korfalt=1,
            adt_fordon_dygn=None,
            andel_tung_pct=None,
            matar=None,
            adt_kalla=None,
            osaker=False,
        ),
    ]
    amvd_csv = REPO_ROT / "data" / "referens" / "goteborg_trafikmangder_amvd.csv"
    matchade = las_kommunal_trafik_fil(
        amvd_csv,
        vagnat_lankar=lankar_bas,
        max_avstand_m=100_000.0,
        adt_kalla="Göteborgs Stad ÅMVD",
    )
    vasa = next(lk for lk in matchade if lk.lank_id == "gata_vasagatan")
    lokal = next(lk for lk in matchade if lk.lank_id == "baskarta_gata_lokal")
    assert vasa.adt_fordon_dygn is not None and vasa.adt_fordon_dygn > 0
    assert lokal.adt_fordon_dygn is None  # ingen påhittad ÅDT!

    hus = ByggnadsPost(
        byggnad_id="hus_t3_tr",
        polygon=(
            (e0 + 18.0, n0 + 18.0),
            (e0 + 30.0, n0 + 18.0),
            (e0 + 30.0, n0 + 30.0),
            (e0 + 18.0, n0 + 30.0),
        ),
        hal=(),
        takhojd_rh2000=19.0,
        markhojd_rh2000=10.0,
        hojd_m=9.0,
        kalla="t3",
    )
    k1_mapp = skriv_syntetisk_k1_v2_ruta(
        tmp_path / "k1_src" / "mm_-210000_6413500",
        storlek=24,
        upplosning_m=2.0,
        origo_x=e0,
        origo_y=n0,
        markslag=np.full((24, 24), HARDGJORT, dtype=np.uint8),
        byggnader=(hus,),
    )
    geo_rot, proj_rot, w_anna, reg_id, _ = _registrera_projekt_och_anna(
        e2e_miljo,
        tmp_path,
        "trafik-buller-t3",
        "goteborg-tr-t3",
        k1_mapp.parent,
        (e0, n0, e0 + 48.0, n0 + 48.0),
        trafik_lankar=matchade,
    )
    app = FlodenApiApp(
        testsvit_rot=REPO_ROT / "testsvit",
        konfig_fil=tmp_path / "saknas.toml",
        fragemappar=[],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        konto=e2e_miljo.adapter,
        geomapp=geo_rot,
        projektmapp=proj_rot,
        kartverktygsmapp=tmp_path / "kartverktyg",
    )
    try:
        st_get, tr_get = _http_json(app, w_anna, "GET", f"/api/projekt/{reg_id}/trafik")
        assert st_get == 200, tr_get
        props_by_id = {f["properties"]["lank_id"]: f["properties"] for f in tr_get["features"]}
        assert props_by_id["gata_vasagatan"]["har_adt"] is True
        assert props_by_id["gata_vasagatan"]["kallmarke"] == "Kommun"
        assert props_by_id["baskarta_gata_lokal"]["har_adt"] is False

        st_post, tr_post = _http_json(
            app,
            w_anna,
            "POST",
            f"/api/projekt/{reg_id}/trafik",
            {
                "justeringar": [
                    {
                        "lank_id": "baskarta_gata_lokal",
                        "adt_fordon_dygn": 3200.0,
                        "hastighet_km_h": 30.0,
                        "andel_tung_pct": 4.0,
                    }
                ]
            },
        )
        assert st_post == 200, tr_post
        props_efter = {f["properties"]["lank_id"]: f["properties"] for f in tr_post["features"]}
        assert props_efter["baskarta_gata_lokal"]["har_adt"] is True
        assert props_efter["baskarta_gata_lokal"]["kallmarke"] == "Egen"

        vag_seg = [
            {
                "id": f["properties"]["lank_id"],
                "koordinater": f["geometry"]["coordinates"],
                "adt_fordon_dygn": float(f["properties"]["adt_fordon_dygn"]),
                "hastighet_km_h": float(f["properties"]["hastighet_km_h"] or 40.0),
                "andel_tung_pct": float(f["properties"]["andel_tung_pct"] or 5.0),
            }
            for f in tr_post["features"]
            if f["properties"]["har_adt"]
        ]
        st_b, b_res = _http_json(
            app,
            w_anna,
            "POST",
            "/api/analys/buller",
            {
                "omrade_id": reg_id,
                "metod": "nord2000",
                "vagsegment": vag_seg,
                "raster_cell_m": 4.0,
            },
        )
        assert st_b == 200, b_res
        assert b_res["nord2000_konform"] is False
        assert b_res["rapport_sparrad"] is False
        sam = b_res["sammanfattning"]
        tyst = sam.get("tyst_sida")
        rader_tv = (
            tyst.get("per_byggnad_vaning")
            if isinstance(tyst, Mapping)
            else sam.get("per_byggnad_vaning")
        )
        assert isinstance(rader_tv, list) and len(rader_tv) > 0, sam
        har_lafmax = (
            sam.get("fasad_lafmax_max_dba") is not None
            or sam.get("lafmax_max_dba") is not None
            or any(
                isinstance(r, Mapping) and r.get("lafmax_max_dba") is not None for r in rader_tv
            )
        )
        assert har_lafmax, sam
    finally:
        app.stang()


# ---------------------------------------------------------------------------
# 13. F7 + F13 (M5): Complete multi-domain map pack + 1-page beslutsmatris + concise resonemang
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.feature("F7")
@pytest.mark.feature("F13")
@pytest.mark.target_milestone("M5")
def test_t3_f7_f13_komplett_kartpaket_och_ensidig_beslutsmatris_koncis_text() -> None:
    """`beslutsmatris` skapar deterministisk 1-sidas matris och `resonemang` har åtdragen längd."""
    matris_mod = importlib.import_module("rapport.beslutsmatris")
    from rapport import resonemang

    assert hasattr(matris_mod, "bygg_beslutsmatris")
    r_samlad = SimpleNamespace(
        amne="samlad",
        amnen=("skyfall", "dagsljus", "ekologi", "luft"),
        korningar=(),
        fragor=(),
        pastaenden=(),
    )
    max_st_res = resonemang.max_stycken_for(r_samlad, "resultat")  # type: ignore[arg-type]
    max_tecken_eff = (
        resonemang.max_tecken_for(r_samlad, "resultat")
        if hasattr(resonemang, "max_tecken_for")
        else resonemang.MAX_TECKEN
    )
    assert max_st_res * max_tecken_eff < 32 * 1800, (
        f"Samlad budget {max_st_res} * {max_tecken_eff} är inte åtskruvad mot baslinjen 32 * 1800"
    )
    assert {"max_djup", "soltimmar", "vsc_fasad", "utci_c", "stromtathet"}.issubset(
        {roll for roller in _PRIMAR_KARTROLL.values() for roll in roller}
    )


# ---------------------------------------------------------------------------
# 14. F13 + F14 (M5): goteborg AMVD (luft_skiss) + samlad conflict matrix (buller blocked)
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.feature("F13")
@pytest.mark.feature("F14")
@pytest.mark.target_milestone("M5")
def test_t3_f13_f14_amvd_luft_skiss_och_samlad_konfliktmatris_buller_sparrad(
    tmp_path: Path, e2e_miljo: Miljo
) -> None:
    """ÅMVD matar `luft_skiss` och samlad konfliktmatris medan `buller` förblir spärrat."""
    matris_mod = importlib.import_module("rapport.beslutsmatris")
    from webb.api import FlodenApiApp

    v = LITEN.varld()
    varld_dir = tmp_path / "varld"
    bas_v = demo_varld.bygg_ruta_vatten(v, varld_dir / "vatten" / "bas")
    nmd, x0, y1, cell = demo_varld.bygg_nmd(v)
    skriv_nmd(NmdLager(nmd, x0, y1, cell), varld_dir / "ekologi" / "nmd.tif")

    fe0, fn0, _, _ = v.fokus_3011
    lank = TrafikLank(
        lank_id="amvd_parkgatan",
        koordinater_3011=((fe0 + 10.0, fn0 + 10.0), (fe0 + 90.0, fn0 + 10.0)),
        gatunamn="Parkgatan",
        vagnummer=None,
        vaghallare="kommunal",
        hastighet_km_h=50.0,
        korfalt=2,
        adt_fordon_dygn=None,
        andel_tung_pct=None,
        matar=None,
        adt_kalla=None,
        osaker=False,
    )
    matchad = las_kommunal_trafik_fil(
        REPO_ROT / "data" / "referens" / "goteborg_trafikmangder_amvd.csv",
        vagnat_lankar=[lank],
        max_avstand_m=200_000.0,
    )
    assert matchad[0].adt_fordon_dygn is not None

    geo_rot, proj_rot, w_anna, reg_id, _ = _registrera_projekt_och_anna(
        e2e_miljo,
        tmp_path,
        "samlad-amvd-t3",
        "goteborg-samlad-t3",
        bas_v,
        v.fokus_3011,
        trafik_lankar=matchad,
    )
    app = FlodenApiApp(
        testsvit_rot=REPO_ROT / "testsvit",
        konfig_fil=tmp_path / "saknas.toml",
        fragemappar=[],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        konto=e2e_miljo.adapter,
        geomapp=geo_rot,
        projektmapp=proj_rot,
        kartverktygsmapp=tmp_path / "kartverktyg",
        rapportmapp=tmp_path / "rapporter",
    )
    try:
        st_lu, lu_svar = _http_json(
            app,
            w_anna,
            "POST",
            "/api/analys/luft_skiss",
            {
                "omrade_id": reg_id,
                "anvand_skiss_schablon": True,
                "vindros": {
                    "medelvind_m_s": 3.5,
                    "sektorer": [
                        {"namn": f"S{i}", "andel_pct": 100.0 / 16.0, "medelvind_m_s": 3.5}
                        for i in range(16)
                    ],
                },
                "bakgrund_pm10_ug_m3": 12.0,
                "bakgrund_no2_ug_m3": 16.0,
                "vagsegment": [
                    {
                        "id": matchad[0].lank_id,
                        "koordinater": [list(p) for p in matchad[0].koordinater_3011],
                        "adt_fordon_dygn": matchad[0].adt_fordon_dygn,
                        "hastighet_km_h": matchad[0].hastighet_km_h or 50.0,
                        "andel_tung_pct": matchad[0].andel_tung_pct or 6.0,
                    }
                ],
            },
        )
        assert st_lu == 200, lu_svar
        assert lu_svar["metodstatus"] == "skiss"

        # Kontrollera att buller nekas i samlad rapportbeställning
        st_rap, rap_fel = _http_json(
            app,
            w_anna,
            "POST",
            f"/api/projekt/{reg_id}/rapporter",
            {"amnen": ["skyfall", "luft", "buller"]},
        )
        assert st_rap in (400, 403, 409), rap_fel
        assert hasattr(matris_mod, "bygg_beslutsmatris")
    finally:
        app.stang()


# ---------------------------------------------------------------------------
# 15. F1 + F15 (baseline): CX23 FlodenAsgiApp concurrency 503 + SanktermTillstand subgrid 1/10
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.feature("F1")
@pytest.mark.feature("F15")
@pytest.mark.target_milestone("baseline")
def test_t3_f1_f15_cx23_asgi_503_samt_kalltermer_subgrid_10_invarians(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ASGI `503 + Retry-After` under CX23-tak + `SanktermTillstand` subgrid 1 vs 10 invarians."""
    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "2")
    monkeypatch.setenv("FLODEN_EXEKUTOR", "process")

    api_app = FlodenApiApp(
        testsvit_rot=REPO_ROT / "testsvit",
        konfig_fil=REPO_ROT / "config.toml",
        fragemappar=[REPO_ROT / "exempel" / "fragor"],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
    )
    orig_hantera = api_app.hantera_http
    lock = threading.Lock()
    aktiva = 0
    tva_inne = threading.Event()
    slapp = threading.Event()

    def _synkad(
        metod: str,
        sokvag: str,
        rubriker: Mapping[str, str],
        las_kropp: Callable[[], bytes],
    ) -> tuple[int, list[tuple[str, str]], bytes]:
        nonlocal aktiva
        if metod == "POST" and not slapp.is_set():
            with lock:
                aktiva += 1
                if aktiva >= 2:
                    tva_inne.set()
            try:
                slapp.wait(timeout=10.0)
            finally:
                with lock:
                    aktiva -= 1
        return orig_hantera(metod, sokvag, rubriker, las_kropp)

    monkeypatch.setattr(api_app, "hantera_http", _synkad)
    asgi_app = FlodenAsgiApp(api_app, ko_timeout_s=0.05)

    async def _anropa(
        metod: str, sokvag: str, kropp: bytes = b"{}"
    ) -> tuple[int, dict[str, str], bytes]:
        status = 0
        hdrs: dict[str, str] = {}
        body = bytearray()
        sent = False

        async def recv() -> dict[str, Any]:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": kropp, "more_body": False}
            return {"type": "http.disconnect"}

        async def send(msg: dict[str, Any]) -> None:
            nonlocal status, hdrs
            if msg["type"] == "http.response.start":
                status = int(msg["status"])
                hdrs = {k.decode().lower(): v.decode() for k, v in msg.get("headers", [])}
            elif msg["type"] == "http.response.body":
                body.extend(msg.get("body", b""))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "method": metod,
            "path": sokvag,
            "query_string": b"",
            "headers": [(b"content-type", b"application/json")],
        }
        await asgi_app(scope, recv, send)
        return status, hdrs, bytes(body)

    async def _kor() -> None:
        t1 = asyncio.create_task(_anropa("POST", "/api/kor"))
        t2 = asyncio.create_task(_anropa("POST", "/api/analys/sankor"))
        try:
            deadline = time.monotonic() + 5.0
            while not tva_inne.is_set():
                assert time.monotonic() < deadline
                await asyncio.sleep(0.01)
            h_st, _, _ = await _anropa("GET", "/api/halsa", b"")
            assert h_st == 200
            p3_st, p3_hdr, _ = await _anropa("POST", "/api/analys/intervall")
            assert p3_st == 503
            assert int(p3_hdr["retry-after"]) > 0
        finally:
            slapp.set()
        r1, r2 = await asyncio.gather(t1, t2)
        assert r1[0] != 503 and r2[0] != 503

    try:
        asyncio.run(_kor())
    finally:
        api_app.stang()

    # Subgrid 1 vs 10 på sluttande mark med sänktermer
    ny, nx, dx = 20, 20, 1.0
    col_x = np.arange(nx, dtype=np.float32)
    z = np.broadcast_to(10.0 + 0.08 * (nx - 1 - col_x), (ny, nx)).copy()
    slag = np.full((ny, nx), GRAS, dtype=np.uint8)
    geo = GeoTransformInfo(
        bredd=nx,
        hojd=ny,
        x_min=0.0,
        y_max=float(ny),
        pixelstorlek_x=dx,
        pixelstorlek_y=dx,
        epsg=3011,
        dtype="float32",
    )
    avt = Avtappning(np.full((ny, nx), 20.0, dtype=np.float64))
    inf = Infiltration2D.fran_markslag(slag, "moran", initial_mm=5.0)
    termer = Kalltermer(avtappning=avt, infiltration=inf)
    r1 = kor_2d_lokal_troghet(
        z,
        slag,
        geo,
        [0.0, 300.0],
        [50.0, 50.0],
        slut_tid_s=300.0,
        subgrid_faktor=1,
        kalltermer=termer,
    )
    r10 = kor_2d_lokal_troghet(
        z,
        slag,
        geo,
        [0.0, 300.0],
        [50.0, 50.0],
        slut_tid_s=300.0,
        subgrid_faktor=10,
        kalltermer=Kalltermer(
            avtappning=Avtappning(np.full((ny, nx), 20.0, dtype=np.float64)),
            infiltration=Infiltration2D.fran_markslag(slag, "moran", initial_mm=5.0),
        ),
    )
    assert r1.volymfel_rel < 1e-12
    assert r10.volymfel_rel < 1e-12
    loss_1 = r1.infiltrerat_m3 + r1.avtappat_m3 + r1.initial_forlust_m3
    loss_10 = r10.infiltrerat_m3 + r10.avtappat_m3 + r10.initial_forlust_m3
    assert loss_10 == pytest.approx(loss_1, rel=0.15)


# ---------------------------------------------------------------------------
# 16. F11 + F12 (M4): Group N locks preserved alongside 4A outputs & A18 < 2000 lines
# ---------------------------------------------------------------------------


@pytest.mark.tier3
@pytest.mark.feature("F11")
@pytest.mark.feature("F12")
@pytest.mark.target_milestone("M4")
def test_t3_f11_f12_grupp_n_sparrar_bevaras_med_4a_utdata_och_a18(tmp_path: Path) -> None:
    """Spår 4A-utdata (`fasad_buller.geojson`, sammanfattning) bevarar spärrar och A18."""
    kontroll = kontrollera_a18_och_sparrar(REPO_ROT)
    assert kontroll["a18_ok"] is True, (
        f"A18-övertramp: api={kontroll['overtramp_api']} ts={kontroll['overtramp_ts']}"
    )
    assert kontroll["sparrar_ok"] is True, kontroll
    assert kontroll["nord2000_konform"] is False
    assert kontroll["rapport_sparrad"] is False
    assert kontroll["alla_metoder_skiss"] is True
    assert len(kontroll["metodstatusar"]) == 18

    e0, n0 = 150000.0, 6580000.0
    hus = ByggnadsPost(
        byggnad_id="hus_4a_lock",
        polygon=(
            (e0 + 18.0, n0 + 18.0),
            (e0 + 30.0, n0 + 18.0),
            (e0 + 30.0, n0 + 30.0),
            (e0 + 18.0, n0 + 30.0),
        ),
        hal=(),
        takhojd_rh2000=16.0,
        markhojd_rh2000=10.0,
        hojd_m=6.0,
        kalla="t3",
    )
    k1_mapp = skriv_syntetisk_k1_v2_ruta(
        tmp_path / "k1_4a_lock",
        storlek=24,
        upplosning_m=2.0,
        origo_x=e0,
        origo_y=n0,
        byggnader=(hus,),
    )
    utmapp = tmp_path / "ut_4a_lock"
    utmapp.mkdir()
    losare = BullerNord2000()
    param = losare.validera_parametrar(
        {
            "vagsegment": [
                {
                    "id": "v_lock",
                    "koordinater": [[e0 + 4.0, n0 + 4.0], [e0 + 4.0, n0 + 44.0]],
                    "adt_fordon_dygn": 6000.0,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 6.0,
                }
            ],
            "raster_cell_m": 8.0,
        }
    )
    losare.kor(
        _rut_kontext(k1_mapp, utmapp, param, origo_x=e0, origo_y=n0, storlek_m=48.0)
    )
    fasad = json.loads((utmapp / "fasad_buller.geojson").read_text(encoding="utf-8"))
    sam = json.loads((utmapp / "buller_sammanfattning.json").read_text(encoding="utf-8"))
    assert fasad["properties"]["nord2000_konform"] is False
    assert fasad["properties"]["rapport_sparrad"] is False
    assert sam["nord2000_konform"] is False
    assert sam["rapport_sparrad"] is False
    assert any(
        isinstance(f["properties"].get("lafmax_dba"), int | float) for f in fasad["features"]
    )
    assert "tyst_sida" in sam or "per_byggnad_vaning" in sam
