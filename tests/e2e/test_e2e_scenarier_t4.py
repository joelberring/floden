"""E2E Nivå 4 — Verklighetsnära Göteborgsscenarier (`>= 8` scenarier).

Implementerar samtliga 8 verklighetsnära helhetsscenarier från `TEST_INFRA.md § Real-World
Application Scenarios`:
1. Inom Vallgraven: kanal + brokontinuitet + P1–P3 torr gata + `@v6` horisont (M1)
2. Göta älv / Kajkant: högvatten (`+1.8 m`) + skyfall + komplett kartpaket (M2)
3. Slottsskogen / Gård: dygns-UTCI (`09/12/15/18` + max) med `K=180` + vattenmask + 8–10 steg (M2)
4. Tät innergård: våningsvis VSC + BRE 209 + grannpåverkan + `Nivå 3A` DF + FL3D `/api/3d/` (M3)
5. Masthuggskajen: tät stad (`>= 80` hus, `>= 2 000` pts, `< 10 s`, `L_AFmax`, tyst sida) (M4)
6. Lokalgatstrafik & samlad rapport: NVDB + ÅMVD + `gator.gpkg` (`har_adt=false`) -> matris (M5)
7. Lokal Göteborg K1 (`goteborg-test/v1`) + `goteborg_checkpoints.json` (M1, `local_geo`)
8. Full CX23 resurs- & konkurrensbelastning: ASGI `503` + subgrid `1/10` + A18/spärrar (baseline)
"""

from __future__ import annotations

import asyncio
import csv
import importlib
import io
import json
import math
import os
import signal
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import docx
import numpy as np
import pypdf
import pytest

from buller.losare_k21 import NORD2000_KONFORM, RAPPORT_SPARRAD
from dagsljus.horisont import HORISONT_PROFIL_FIL, las_horisont_profil
from data_inlasning.nmd import NmdLager, skriv_nmd
from data_inlasning.trafikverket import TrafikLank, las_kommunal_trafik_fil
from demovarld import varld as demo_varld
from demovarld.demo import LITEN
from gemensamt.hash import sha256_fil
from gemensamt.koordinater import transformera
from gemensamt.objektlagring import LokalLagring
from geografi.mappa_horisont import forberakna_horisont_lager
from geografi.modell import KONTRAKT_GEOGRAFI, lager_mapp, lagra, skriv_manifest
from geografi.s3_sync import horisont_s3_nyckel
from geografi.stadsbatch import StadsbatchKonfig, kor_stadsbatch
from geografi.trafik_lager import bygg_trafik_lager
from karna.analyslosare import LosarKontext
from karna.rutscenario import Ruta as ScenarioRuta
from karna.rutscenario import RutScenario
from karna.scenario import Planscenario, skriv_scenario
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
    lokal_geo_tillganglig,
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


def _registrera_projekt(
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
        "kallor": {"hojd": {"licens": "CC0-1.0", "kalla": "Syntetisk T4"}},
        "oppen_for_mcp": True,
    }
    if extra_manifest:
        manifest_body.update(extra_manifest)
    _, manifest_sha = skriv_manifest(geo_rot, manifest_body)

    org = miljo.register.skapa_organisation("GoteborgT4Org")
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
        'beskrivning = "Grundfråga T4"\n\n'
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
                "geografi": f"{geo_id}@v1",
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
# Scenario 1: Inom Vallgraven synthetic canal + bridge continuity + P1-P3 + @v6 carry-over
# ---------------------------------------------------------------------------


@pytest.mark.tier4
@pytest.mark.feature("F1")
@pytest.mark.feature("F2")
@pytest.mark.feature("F3")
@pytest.mark.feature("F4")
@pytest.mark.target_milestone("M1")
def test_t4_s1_inom_vallgraven_kanal_bro_p1_p3_och_v6_horisont(tmp_path: Path) -> None:
    """Scenario 1: *Inom Vallgraven* med brokontinuitet, torra P1–P3 och @v6 horisont."""
    e0, n0 = -210000.0, 6413600.0
    storlek, dx = 80, 1.0  # 80x80 m
    ruta = Ruta(e_min_m=e0, n_min_m=n0, storlek_m=80.0, overlapp_m=0.0, upplosning_m=dx)

    # Vallgraven genom mitten (rad 35..43, vattenyta 0.0 m), gator norr/söder (+2.5 m)
    z = np.full((storlek, storlek), 2.5, dtype=np.float32)
    z[35:43, :] = -0.5
    # Två gatulågpunkter på torra gator (> 30 m isär)
    z[12:18, 12:18] = 2.0
    z[62:68, 60:66] = 1.9

    strand_linjer = [
        np.array([[e0, n0 + 45.0, 0.2], [e0 + 80.0, n0 + 45.0, 0.2]], dtype=np.float64),
        np.array([[e0, n0 + 37.0, 0.2], [e0 + 80.0, n0 + 37.0, 0.2]], dtype=np.float64),
    ]
    nmd = np.full((storlek, storlek), 51, dtype=np.uint8)
    nmd[35:43, :] = 61
    nmd[35:43, 36:44] = 51  # Kungsportsbron med NMD HARDGJORT=51 ovanpå vattnet

    bro = BroSpan(
        linje=((e0 + 34.0, n0 + 41.0), (e0 + 46.0, n0 + 41.0)),
        bredd_m=6.0,
        fotavtryck_xy=(
            (e0 + 36.0, n0 + 36.0),
            (e0 + 44.0, n0 + 36.0),
            (e0 + 44.0, n0 + 46.0),
            (e0 + 36.0, n0 + 46.0),
            (e0 + 36.0, n0 + 36.0),
        ),
        kalla_id="kungsportsbron_t4",
    )
    rec_ut: list[np.ndarray[Any, Any]] = []
    vatten_res = vattenytor_for_rutor(
        [(ruta, z)],
        strand_linjer,
        marginal_m=0.1,
        max_avstand_m=3.0,
        nmd_per_ruta=[nmd],
        bro_span=[bro],
        recipient_ut=rec_ut,
    )
    v_mask, _ = vatten_res[0]
    rec_mask = rec_ut[0]
    assert np.all(v_mask[37:41, :])
    assert np.all(rec_mask[37:41, :])

    slag = np.full((storlek, storlek), HARDGJORT, dtype=np.uint8)
    slag[v_mask] = VATTEN
    opp = Oppning(
        typ="passage",
        bredd_m=6.0,
        botten_rh2000=-0.5,
        kalla="baskarta_bro",
        linje=((e0 + 34.0, n0 + 41.0), (e0 + 46.0, n0 + 41.0)),
    )
    k1_mapp = skriv_syntetisk_k1_v2_ruta(
        tmp_path / "k1_vallgraven",
        storlek=storlek,
        upplosning_m=dx,
        origo_x=e0,
        origo_y=n0,
        mark_z=z,
        markslag=slag,
        recipient_mask=rec_mask,
        oppningar=[opp],
    )
    mark_arr, geo = las_geotiff(k1_mapp / "mark.tif")
    osak_arr, _ = las_geotiff(k1_mapp / "osakerhet.tif")
    slag_arr, _ = las_geotiff(k1_mapp / "markslag.tif")
    rec_arr, _ = las_geotiff(k1_mapp / "recipient.tif")
    rec_b = np.asarray(rec_arr, dtype=np.uint8) > 0

    graf = bygg_sankgraf(
        np.asarray(mark_arr, dtype=np.float32),
        np.asarray(osak_arr, dtype=np.float32),
        np.asarray(slag_arr, dtype=np.uint8),
        geo,
        recipient_mask=rec_b,
    )
    assert np.all(graf.cell_till_nod[rec_b] == HAV_NOD_ID)

    res_2d = kor_2d_lokal_troghet(
        np.asarray(mark_arr, dtype=np.float32),
        np.asarray(slag_arr, dtype=np.uint8),
        geo,
        [0.0, 600.0],
        [1500.0, 1500.0],
        slut_tid_s=600.0,
        oppna_rander=False,
        recipient_mask=rec_b,
        recipient_vattenniva_rh2000_m=0.0,
    )
    assert res_2d.volymfel_rel < 1e-12
    vatten_mask = (np.asarray(slag_arr, dtype=np.uint8) == VATTEN) | rec_b
    lagp = detektera_lagpunkter(
        res_2d.max_djup_m,
        geo,
        vatten_mask=vatten_mask,
        mark_z=np.asarray(mark_arr, dtype=np.float32),
    )
    assert len(lagp) >= 2
    assert all(not vatten_mask[p.rad, p.kol] for p in lagp)
    assert detektera_schakt_artefakt(
        res_2d.max_djup_m, np.asarray(mark_arr, dtype=np.float32), geo, vatten_mask=vatten_mask
    ) is None

    # @v5 -> @v6 horisontåteranvändning
    lagring = LokalLagring(tmp_path / "s3_vg")
    omr_fil = skriv_omrade_gpkg((e0, n0, e0 + 80.0, n0 + 80.0), tmp_path / "omr_vg.gpkg")
    geo_rot = tmp_path / "geo_vg"
    st_state = {"v": 5}

    def _bygg_vg(ruta_arg: Ruta, mal: Path, *, tvinga_omrakning: bool = False) -> Path:
        del tvinga_omrakning
        return skriv_syntetisk_k1_v2_ruta(
            mal,
            storlek=storlek,
            upplosning_m=dx,
            origo_x=ruta_arg.e_min_m,
            origo_y=ruta_arg.n_min_m,
            mark_z=z,
            markslag=slag,
            recipient_mask=rec_b if st_state["v"] == 6 else None,
            oppningar=[opp] if st_state["v"] == 6 else (),
        )

    r_v5 = kor_stadsbatch(
        StadsbatchKonfig(
            kommun_id="goteborg",
            geografi_id="goteborg-vg",
            version="v5",
            geo_rot=geo_rot,
            enhet="cpu",
            rutstorlek_m=80.0,
            upplosning_m=dx,
            azimutriktningar=180,
            hojd_max_m=30.0,
            h_min_grader=1.0,
            dagsljus_cell_m=4.0,
            omrade_fil=omr_fil,
            kommun_rot=REPO_ROT,
        ),
        objektlagring=lagring,
        k1_rutbyggare=_bygg_vg,
        skriv=lambda _: None,
    )
    assert r_v5.horisont_byggda == r_v5.antal_rutor
    rut_id = r_v5.rutor[0].rut_id
    h5 = tmp_path / "h5.npz"
    lagring.ladda_ner_fil(horisont_s3_nyckel("goteborg", rut_id, "horisont.npz"), h5)

    st_state["v"] = 6
    r_v6 = kor_stadsbatch(
        StadsbatchKonfig(
            kommun_id="goteborg",
            geografi_id="goteborg-vg",
            version="v6",
            geo_rot=geo_rot,
            enhet="cpu",
            rutstorlek_m=80.0,
            upplosning_m=dx,
            azimutriktningar=180,
            hojd_max_m=30.0,
            h_min_grader=1.0,
            dagsljus_cell_m=4.0,
            omrade_fil=omr_fil,
            kommun_rot=REPO_ROT,
            horisont_fran_version="v5",
        ),
        objektlagring=lagring,
        k1_rutbyggare=_bygg_vg,
        skriv=lambda _: None,
    )
    assert r_v6.horisont_byggda == 0 and r_v6.horisont_hoppade == r_v5.antal_rutor
    h6 = tmp_path / "h6.npz"
    lagring.ladda_ner_fil(horisont_s3_nyckel("goteborg", rut_id, "horisont.npz"), h6)
    assert sha256_fil(h6) == sha256_fil(h5)


# ---------------------------------------------------------------------------
# Scenario 2: Göta älv / Kajkant storm surge (+1.8 m) + rain + combined map pack
# ---------------------------------------------------------------------------


@pytest.mark.tier4
@pytest.mark.feature("F2")
@pytest.mark.feature("F4")
@pytest.mark.feature("F5")
@pytest.mark.feature("F7")
@pytest.mark.target_milestone("M2")
def test_t4_s2_gota_alv_kajkant_hogvatten_och_komplett_kartpaket(tmp_path: Path) -> None:
    """Scenario 2: *Göta älv / Kajkant* med högvatten (`+1.8 m`), skyfall och 8–10-stegskartor."""
    storlek, dx = 40, 2.0
    z = np.full((storlek, storlek), 3.0, dtype=np.float32)
    z[:10, :] = -1.0  # Älven i norr
    z[10:15, :] = 1.4  # Låg kaj under +1.8 m högvatten
    z[15:20, :] = 2.6  # Skyddad högre kajkant
    z[28:34, 15:25] = 2.5  # Lågpunkt bakom kaj (av regn)

    rec_mask = np.zeros((storlek, storlek), dtype=bool)
    rec_mask[:10, :] = True
    slag = np.full((storlek, storlek), HARDGJORT, dtype=np.uint8)
    slag[:10, :] = VATTEN

    k1_mapp = skriv_syntetisk_k1_v2_ruta(
        tmp_path / "k1_alv",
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

    res = kor_2d_lokal_troghet(
        np.asarray(mark_arr, dtype=np.float32),
        np.asarray(slag_arr, dtype=np.uint8),
        geo,
        [0.0, 600.0],
        [40.0, 40.0],
        slut_tid_s=600.0,
        oppna_rander=False,
        recipient_mask=rec_b,
        recipient_vattenniva_rh2000_m=1.8,
    )
    assert res.volymfel_rel < 1e-12
    # Låga kajen (1.4 m) ska översvämmas av +1.8 m älvstånd
    assert float(np.mean(res.max_djup_m[10:14, :])) > 0.25
    # P1–P3 exkluderar vattenytor
    vatten_mask = (np.asarray(slag_arr, dtype=np.uint8) == VATTEN) | rec_b
    lagp = detektera_lagpunkter(
        res.max_djup_m,
        geo,
        vatten_mask=vatten_mask,
        mark_z=np.asarray(mark_arr, dtype=np.float32),
    )
    assert all(not vatten_mask[p.rad, p.kol] for p in lagp)

    # 8-10 stegs kartor + komplett kartpaket
    djup_stil = FIGURSTILAR["skyfall_djup"]
    assert 8 <= len(djup_stil.klasser) <= 10, (
        f"skyfall_djup har {len(djup_stil.klasser)} klasser, förväntade 8–10"
    )
    img = rendera_kartfigur(
        res.max_djup_m, "skyfall_djup", geo=geo, vatten_mask=vatten_mask, titel="Kajkant +1.8 m"
    )
    rgb = np.asarray(img.convert("RGB"))
    assert bool(np.any(np.all(rgb == np.array(FARG_VATTEN, dtype=np.uint8), axis=-1)))
    assert {"max_djup", "soltimmar", "vsc_fasad", "utci_c", "stromtathet"}.issubset(
        {r for roller in _PRIMAR_KARTROLL.values() for r in roller}
    )


# ---------------------------------------------------------------------------
# Scenario 3: Slottsskogen / Gård diurnal UTCI (09/12/15/18 + max) with K=180 & water mask
# ---------------------------------------------------------------------------


@pytest.mark.tier4
@pytest.mark.feature("F5")
@pytest.mark.feature("F6")
@pytest.mark.feature("F7")
@pytest.mark.target_milestone("M2")
def test_t4_s3_slottsskogen_gard_dygn_utci_k180_och_vattenmask(
    tmp_path: Path, e2e_miljo: Miljo
) -> None:
    """Scenario 3: *Slottsskogen / Gård* dygns-UTCI (`09/12/15/18` + max), `K=180` och vatten."""
    from mikroklimat.fysik import berakna_varmestress

    e0, n0 = -210000.0, 6413500.0
    storlek, dx = 20, 2.0
    z = np.full((storlek, storlek), 12.0, dtype=np.float32)
    slag = np.full((storlek, storlek), GRAS, dtype=np.uint8)
    slag[:4, :] = VATTEN  # Parkdamm i norr
    hus = ByggnadsPost(
        byggnad_id="slotts_paviljong",
        polygon=(
            (e0 + 12.0, n0 + 10.0),
            (e0 + 24.0, n0 + 10.0),
            (e0 + 24.0, n0 + 20.0),
            (e0 + 12.0, n0 + 20.0),
        ),
        hal=(),
        takhojd_rh2000=22.0,
        markhojd_rh2000=12.0,
        hojd_m=10.0,
        kalla="t4",
    )
    k1_mapp = skriv_syntetisk_k1_v2_ruta(
        tmp_path / "k1_src" / "mm_-210000_6413500",
        storlek=storlek,
        upplosning_m=dx,
        origo_x=e0,
        origo_y=n0,
        mark_z=z,
        markslag=slag,
        byggnader=(hus,),
    )
    slag_raw, _ = las_geotiff(k1_mapp / "markslag.tif")
    slag_arr = np.asarray(slag_raw, dtype=np.uint8)

    geo_rot, proj_rot, w_anna, reg_id, k1_lagrad = _registrera_projekt(
        e2e_miljo,
        tmp_path,
        "slottsskogen-utci",
        "goteborg-slotts",
        k1_mapp.parent,
        (e0, n0, e0 + storlek * dx, n0 + storlek * dx),
        med_horisont_k=180,
        horisont_cell_m=dx,
    )
    mf_fil = geo_rot / "goteborg-slotts" / "v1" / "manifest.json"
    mf = json.loads(mf_fil.read_text(encoding="utf-8"))
    hor_rot = lager_mapp(geo_rot, mf["lager"]["horisont"]["sha256"])
    hor_fil = hor_rot / k1_mapp.name / HORISONT_PROFIL_FIL
    assert hor_fil.is_file()
    slag_lagrad, _ = las_geotiff(k1_lagrad / k1_mapp.name / "markslag.tif")
    assert np.array_equal(np.asarray(slag_lagrad, dtype=np.uint8), slag_arr)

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
        assert isinstance(dygn, Mapping), "UTCI-dygnsprofil saknas i API-svar"
        assert [int(s["timme"]) for s in dygn.get("steg", ())] == [9, 12, 15, 18]
        assert "utci_dygn_max_c" in svar_dygn or "utci_dygn_max_c" in dygn

        pmapp = proj_rot / "slottsskogen-utci"
        utci_dygn_gt = (
            svar_dygn.get("geotiff", {}).get("utci_c")
            or (svar_dygn.get("lager", {}).get("utci_c_fore") or {}).get("geotiff")
            or (svar_dygn.get("lager", {}).get("utci_c_fore") or {}).get("geotiff_fil")
        )
        utci_dygn_tif = (
            Path(utci_dygn_gt)
            if isinstance(utci_dygn_gt, str) and Path(utci_dygn_gt).is_file()
            else None
        )
        if utci_dygn_tif is None:
            traffar = sorted(pmapp.rglob("utci_c.tif"))
            utci_dygn_tif = traffar[-1] if traffar else None
        assert utci_dygn_tif is not None and utci_dygn_tif.is_file(), "Exporterad utci_c.tif saknas"
        utci_dygn_arr, geo = las_geotiff(utci_dygn_tif)
        vatten_m = slag_arr == VATTEN
        assert np.all(np.isnan(np.asarray(utci_dygn_arr)[vatten_m]))

        assert 8 <= len(FIGURSTILAR["mikroklimat_utci"].klasser) <= 10
        img = rendera_kartfigur(
            np.asarray(utci_dygn_arr, dtype=np.float64),
            "mikroklimat_utci",
            geo=geo,
            vatten_mask=vatten_m,
            titel="Slottsskogen UTCI",
        )
        rgb = np.asarray(img.convert("RGB"))
        assert bool(np.any(np.all(rgb == np.array(FARG_VATTEN, dtype=np.uint8), axis=-1)))

        # Enstegs-anrop med K=180 för exakt < 1e-12 °C paritet mot `berakna_varmestress`
        st, svar = _http_json(
            app,
            w_anna,
            "POST",
            "/api/analys/varmestress",
            {
                "omrade_id": reg_id,
                "t_luft_c": 30.0,
                "relativ_fuktighet_pct": 45.0,
                "vind_10m_m_s": 1.5,
                "sol_direkt_w_m2": 750.0,
                "sol_diffus_w_m2": 120.0,
                "solhojd_grad": 50.0,
                "solazimut_grad": 180.0,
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
        utci_gt = (
            svar.get("geotiff", {}).get("utci_c")
            or (svar.get("lager", {}).get("utci_c_fore") or {}).get("geotiff")
            or (svar.get("lager", {}).get("utci_c_fore") or {}).get("geotiff_fil")
        )
        utci_tif = Path(utci_gt) if isinstance(utci_gt, str) and Path(utci_gt).is_file() else None
        if utci_tif is None:
            traffar = sorted(pmapp.rglob("utci_c.tif"))
            utci_tif = traffar[-1] if traffar else None
        assert utci_tif is not None and utci_tif.is_file()
        utci_arr, _ = las_geotiff(utci_tif)
        torr_och_mark = (~vatten_m) & (slag_arr != BYGGNAD)
        assert (
            abs(float(svar["utci_medel_c"]) - float(np.nanmean(ref.utci.utci_c[torr_och_mark])))
            < 1e-12
        )
        utci_f64 = np.asarray(utci_arr, dtype=np.float64)[torr_och_mark]
        max_utci_diff = float(np.nanmax(np.abs(utci_f64 - ref.utci.utci_c[torr_och_mark])))
        assert max_utci_diff < 1e-5
    finally:
        app.stang()


# ---------------------------------------------------------------------------
# Scenario 4: Tight courtyard housing block multi-floor VSC + BRE 209 + DF + FL3D
# ---------------------------------------------------------------------------


@pytest.mark.tier4
@pytest.mark.feature("F8")
@pytest.mark.feature("F9")
@pytest.mark.target_milestone("M3")
def test_t4_s4_tat_innergard_vaningsvis_vsc_bre209_df_och_fl3d(
    tmp_path: Path, e2e_miljo: Miljo
) -> None:
    """Scenario 4: Tät innergård med våningsvis VSC, BRE 209, `Nivå 3A` DF och FL3D."""
    inomhus = importlib.import_module("dagsljus.inomhus_sallning")
    from dagsljus.floden_losare import VscFasad

    e0, n0 = -210000.0, 6413500.0
    byggnader = (
        ByggnadsPost(
            byggnad_id="gard_vast",
            polygon=(
                (e0 + 8.0, n0 + 10.0),
                (e0 + 16.0, n0 + 10.0),
                (e0 + 16.0, n0 + 38.0),
                (e0 + 8.0, n0 + 38.0),
            ),
            hal=(),
            takhojd_rh2000=22.0,
            markhojd_rh2000=10.0,
            hojd_m=12.0,
            kalla="t4",
        ),
        ByggnadsPost(
            byggnad_id="gard_ost",
            polygon=(
                (e0 + 26.0, n0 + 10.0),
                (e0 + 34.0, n0 + 10.0),
                (e0 + 34.0, n0 + 38.0),
                (e0 + 26.0, n0 + 38.0),
            ),
            hal=(),
            takhojd_rh2000=22.0,
            markhojd_rh2000=10.0,
            hojd_m=12.0,
            kalla="t4",
        ),
        ByggnadsPost(
            byggnad_id="gard_norr",
            polygon=(
                (e0 + 16.0, n0 + 32.0),
                (e0 + 26.0, n0 + 32.0),
                (e0 + 26.0, n0 + 38.0),
                (e0 + 16.0, n0 + 38.0),
            ),
            hal=(),
            takhojd_rh2000=22.0,
            markhojd_rh2000=10.0,
            hojd_m=12.0,
            kalla="t4",
        ),
    )
    k1_fore = skriv_syntetisk_k1_v2_ruta(
        tmp_path / "k1_src" / "mm_-210000_6413500",
        storlek=48,
        upplosning_m=1.0,
        origo_x=e0,
        origo_y=n0,
        byggnader=byggnader,
    )
    ut_fore = tmp_path / "ut_fore"
    ut_fore.mkdir()
    losare = VscFasad()
    param = losare.validera_parametrar({"azimutriktningar": 16, "fasad_steg_m": 4.0})
    r = ScenarioRuta(
        ruta_id=k1_fore.name,
        mapp=k1_fore,
        hash="a" * 64,
        x_min=e0,
        y_min=n0,
        x_max=e0 + 48.0,
        y_max=n0 + 48.0,
    )
    losare.kor(
        LosarKontext(
            utmapp=ut_fore,
            scenario=RutScenario(id="fore", nyckel="b" * 64, rutor=(r,)),
            parametrar=param,
            indata={},
            beroenden={},
            ruta=r,
        )
    )
    with (ut_fore / "vsc.csv").open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        cols = set(reader.fieldnames or ())
        rader = list(reader)
    assert {"vaning", "hojd_over_mark_m", "vaderstreck"}.issubset(cols)
    assert {int(r["vaning"]) for r in rader} >= {1, 2, 3, 4}

    assert hasattr(inomhus, "klassificera_bre_209")
    assert hasattr(inomhus, "grannpaverkan_bre")
    assert hasattr(inomhus, "salla_typrum_df")
    vsc_varden = [float(r["vsc_procent"]) for r in rader if r["vsc_procent"]]
    assert vsc_varden
    assert any(inomhus.klassificera_bre_209(v) is not None for v in vsc_varden)
    # Grannpåverkan: 25% -> 18% ger kvot 0.72 (< 0.80 och < 27 %)
    gp = inomhus.grannpaverkan_bre(25.0, 18.0)
    assert gp.paverkad is True
    df = inomhus.salla_typrum_df(vsc_varden[0])
    assert df.metodstatus == "skiss"

    geo_rot, proj_rot, w_anna, reg_id, k1_lagrad = _registrera_projekt(
        e2e_miljo,
        tmp_path,
        "gard-fl3d",
        "goteborg-gard",
        k1_fore.parent,
        (e0, n0, e0 + 48.0, n0 + 48.0),
    )
    fdir = proj_rot / "gard-fl3d" / "fragor"
    fdir.mkdir(parents=True, exist_ok=True)
    (fdir / "vsc.toml").write_text(
        'kontrakt = "K20/v1"\n'
        'fraga_id = "gard-fl3d-vsc"\n'
        'beskrivning = "Innergard T4"\n\n'
        f'[scenarier.fore]\nbas = "{k1_lagrad.as_posix()}"\n\n'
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
        st_kor, _ = app.fragor.kor_synkront("vsc", "kor_gard", projekt_id=reg_id)
        assert st_kor["status"] == "klar", st_kor
        st_3d, _, raw_3d = _http_raw(
            app, w_anna, "GET", f"/api/3d/{reg_id}/fasad/kor_gard/fore?analys=vsc"
        )
        assert st_3d == 200
        huvud, delar = packa_upp_fl3d(raw_3d)
        assert int(huvud["antal"]) == len(rader)
        assert int(np.max(delar["vaning"])) >= 4
    finally:
        app.stang()


# ---------------------------------------------------------------------------
# Scenario 5: Masthuggskajen dense urban noise (>=80 buildings, >=2000 pts, <10 s)
# ---------------------------------------------------------------------------


@pytest.mark.tier4
@pytest.mark.feature("F1")
@pytest.mark.feature("F10")
@pytest.mark.feature("F11")
@pytest.mark.target_milestone("M4")
def test_t4_s5_masthuggskajen_tat_stad_buller_over_2000_punkter_lafmax_tyst_sida(
    tmp_path: Path, e2e_miljo: Miljo
) -> None:
    """Scenario 5: *Masthuggskajen* (`>= 80` hus, `>= 2 000` pts, `< 10 s`, `L_AFmax`)."""
    e0, n0 = -210000.0, 6413500.0
    byggnader: list[ByggnadsPost] = []
    idx = 0
    for r in range(9):
        for c in range(9):  # 81 byggnader > 80-byggnadströskeln
            x = e0 + 10.0 + c * 14.0
            y = n0 + 18.0 + r * 14.0
            byggnader.append(
                ByggnadsPost(
                    byggnad_id=f"mast_{idx:03d}",
                    polygon=((x, y), (x + 8.0, y), (x + 8.0, y + 8.0), (x, y + 8.0)),
                    hal=(),
                    takhojd_rh2000=19.0,
                    markhojd_rh2000=10.0,
                    hojd_m=9.0,
                    kalla="t4_mast",
                )
            )
            idx += 1

    k1_mapp = skriv_syntetisk_k1_v2_ruta(
        tmp_path / "k1_src" / "mm_-210000_6413500",
        storlek=80,
        upplosning_m=2.0,
        origo_x=e0,
        origo_y=n0,
        markslag=np.full((80, 80), HARDGJORT, dtype=np.uint8),
        byggnader=byggnader,
    )
    geo_rot, proj_rot, w_anna, reg_id, _ = _registrera_projekt(
        e2e_miljo,
        tmp_path,
        "masthuggskajen-t4",
        "goteborg-mast",
        k1_mapp.parent,
        (e0, n0, e0 + 160.0, n0 + 160.0),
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

    tidsfaktor = max(1.0, float(os.environ.get("FLODEN_TIDSFAKTOR", "1.0")))
    grans_s = 10.0 * tidsfaktor
    alarm_s = max(15, round(15.0 * tidsfaktor))

    def _timeout_handler(_signum: int, _frame: Any) -> None:
        raise TimeoutError(
            f"Masthuggskajen POST /api/analys/buller överskred {alarm_s} s "
            f"(budget < {grans_s:.1f} s)"
        )

    prev_handler = signal.signal(signal.SIGALRM, _timeout_handler)
    signal.alarm(alarm_s)
    try:
        t0 = time.perf_counter()
        st, svar = _http_json(
            app,
            w_anna,
            "POST",
            "/api/analys/buller",
            {
                "omrade_id": reg_id,
                "metod": "nord2000",
                "vagsegment": [
                    {
                        "id": "oscar_ii_led",
                        "koordinater": [[e0 + 4.0, n0 + 4.0], [e0 + 152.0, n0 + 4.0]],
                        "adt_fordon_dygn": 24000.0,
                        "hastighet_km_h": 50.0,
                        "andel_tung_pct": 10.0,
                    }
                ],
                "raster_cell_m": 10.0,
                "fasad_steg_m": 3.0,
                "max_vaningar": None,
                "reflexordning": 1,
            },
        )
        dt_s = time.perf_counter() - t0
        assert st == 200, svar
        assert dt_s < grans_s, f"Masthuggskajen tog {dt_s:.2f} s (>= {grans_s:.1f} s)"
        sam = svar["sammanfattning"]
        assert int(sam["antal_fasadpunkter"]) >= 2000, (
            f"Strypning kvarstår: fick {sam['antal_fasadpunkter']} fasadpunkter (< 2000)"
        )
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
        assert svar["nord2000_konform"] is False
        assert svar["rapport_sparrad"] is False
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, prev_handler)
        app.stang()


# ---------------------------------------------------------------------------
# Scenario 6: Local Street Traffic & Combined Report -> 1-page conflict matrix PDF/DOCX
# ---------------------------------------------------------------------------


@pytest.mark.tier4
@pytest.mark.feature("F7")
@pytest.mark.feature("F13")
@pytest.mark.feature("F14")
@pytest.mark.target_milestone("M5")
def test_t4_s6_lokalgatstrafik_amvd_gator_och_samlad_konfliktmatris_pdf_docx(
    tmp_path: Path, e2e_miljo: Miljo
) -> None:
    """Scenario 6: NVDB + ÅMVD + `gator.gpkg` (`har_adt=false`) -> samlad 1-sidas matris."""
    matris_mod = importlib.import_module("rapport.beslutsmatris")
    assert hasattr(matris_mod, "bygg_beslutsmatris")

    v = LITEN.varld()
    varld_dir = tmp_path / "varld"
    bas_v = demo_varld.bygg_ruta_vatten(v, varld_dir / "vatten" / "bas")
    nmd, x0, y1, cell = demo_varld.bygg_nmd(v)
    skriv_nmd(NmdLager(nmd, x0, y1, cell), varld_dir / "ekologi" / "nmd.tif")

    fe0, fn0, _, _ = v.fokus_3011
    lankar_bas = [
        TrafikLank(
            lank_id="amvd_linne",
            koordinater_3011=((fe0 + 10.0, fn0 + 10.0), (fe0 + 90.0, fn0 + 10.0)),
            gatunamn="Nya Allén",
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
            lank_id="baskarta_gata_0001",
            koordinater_3011=((fe0 + 10.0, fn0 + 60.0), (fe0 + 90.0, fn0 + 60.0)),
            gatunamn="Lokal Sidogata",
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
    matchad = las_kommunal_trafik_fil(
        REPO_ROT / "data" / "referens" / "goteborg_trafikmangder_amvd.csv",
        vagnat_lankar=lankar_bas,
        max_avstand_m=200_000.0,
    )
    geo_rot, proj_rot, w_anna, reg_id, k1_lagrad = _registrera_projekt(
        e2e_miljo,
        tmp_path,
        "gbg-trafik-samlad",
        "goteborg-tr-sam",
        bas_v,
        v.fokus_3011,
        trafik_lankar=matchad,
    )

    k9_fil = varld_dir / "vatten" / "k9_nytt_hus.json"
    recept_sha = tuple(sha256_fil(f) for f in sorted(k1_lagrad.glob("mm_*/recept.json")))
    assert recept_sha, f"Saknar recept.json under {k1_lagrad}"
    skriv_scenario(
        Planscenario(
            "efter",
            recept_sha,
            (demo_varld.andring_nytt_hus(v),),
            beskrivning="Nytt hus i fokusområdet",
        ),
        k9_fil,
    )

    fdir = proj_rot / "gbg-trafik-samlad" / "fragor"
    fdir.mkdir(parents=True, exist_ok=True)
    (fdir / "skyfall.toml").write_text(
        'kontrakt = "K20/v1"\n'
        'fraga_id = "gbg-trafik-samlad-skyfall"\n'
        'beskrivning = "Skyfall T4"\n\n'
        f'[scenarier.fore]\nbas = "{k1_lagrad.as_posix()}"\n\n'
        f'[scenarier.efter]\nbas = "{k1_lagrad.as_posix()}"\nk9 = ["{k9_fil.as_posix()}"]\n\n'
        '[[analyser]]\nid = "skyfall"\nlosare = "vatten.statisk_fyllning"\n'
        "parametrar = { regn_mm = 40.0 }\n\n"
        '[[jamforelser]]\nanalys = "skyfall"\nutdata = "max_djup"\n'
        'fore = "fore"\nefter = "efter"\ntroskel = 0.01\n',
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
        rapportmapp=tmp_path / "rapporter",
    )
    try:
        st_get, tr_get = _http_json(app, w_anna, "GET", f"/api/projekt/{reg_id}/trafik")
        assert st_get == 200
        props = {f["properties"]["lank_id"]: f["properties"] for f in tr_get["features"]}
        assert props["amvd_linne"]["har_adt"] is True
        assert props["baskarta_gata_0001"]["har_adt"] is False

        # Användaren fyller i sidogatan -> ÅDT blir Egen
        st_post, tr_post = _http_json(
            app,
            w_anna,
            "POST",
            f"/api/projekt/{reg_id}/trafik",
            {
                "justeringar": [
                    {
                        "lank_id": "baskarta_gata_0001",
                        "adt_fordon_dygn": 2100.0,
                        "hastighet_km_h": 30.0,
                        "andel_tung_pct": 3.0,
                    }
                ]
            },
        )
        assert st_post == 200, tr_post

        st_kor, _ = app.fragor.kor_synkront(
            "gbg-trafik-samlad-skyfall", "kor_t4_s6", projekt_id=reg_id
        )
        assert st_kor["status"] == "klar", st_kor
        st_rap, jobb = _http_json(
            app,
            w_anna,
            "POST",
            f"/api/projekt/{reg_id}/rapporter",
            {"amne": "samlad", "korning_id": "kor_t4_s6"},
        )
        assert st_rap == 202, jobb
        slut = _vanta_rapportjobb(app, w_anna, jobb)
        assert slut["status"] == "klar", slut
        assert slut["kontroll"]["godkand"] is True, slut["kontroll"]
        s_pdf, _, pdf_b = _http_raw(app, w_anna, "GET", slut["lankar"]["pdf"])
        s_doc, _, doc_b = _http_raw(app, w_anna, "GET", slut["lankar"]["word"])
        assert s_pdf == 200 and pdf_b.startswith(b"%PDF")
        assert s_doc == 200 and doc_b.startswith(b"PK")

        doc = docx.Document(io.BytesIO(doc_b))
        matris_tabeller = [
            tab
            for tab in doc.tables
            if (
                tab_txt := "\n".join(c.text for row in tab.rows for c in row.cells).lower()
            )
            and "buller" in tab_txt
            and "skyfall" in tab_txt
            and "skiss" in tab_txt
            and "nord2000_konform = false" in tab_txt
        ]
        assert matris_tabeller, (
            "Samlad DOCX saknar 1-sidas besluts-/målkonfliktsmatris i doc.tables"
        )

        pdf_sidor = [
            " ".join((p.extract_text() or "").replace("\xa0", " ").replace("\u202f", " ").split())
            for p in pypdf.PdfReader(io.BytesIO(pdf_b)).pages
        ]
        assert len(pdf_sidor) >= 2
        assert any(
            all(
                tok in s.lower()
                for tok in ("skyfall", "buller", "skiss", "nord2000_konform = false")
            )
            for s in pdf_sidor[1:4]
        ), "Samlad PDF saknar 1-sidas målkonfliktsmatris på tidig rapportsida"
        assert "NORD2000_KONFORM = False" in "\n".join(pdf_sidor)
    finally:
        app.stang()


# ---------------------------------------------------------------------------
# Scenario 7: Local Gothenburg K1 (goteborg-test/v1) + goteborg_checkpoints.json
# ---------------------------------------------------------------------------


@pytest.mark.tier4
@pytest.mark.local_geo
@pytest.mark.skipif(
    not lokal_geo_tillganglig("goteborg-test"),
    reason="Kräver lokala K1-data under data/lokal/geo/goteborg-test/v1",
)
@pytest.mark.feature("F1")
@pytest.mark.feature("F2")
@pytest.mark.feature("F4")
@pytest.mark.feature("F14")
@pytest.mark.feature("F15")
@pytest.mark.target_milestone("M1")
def test_t4_s7_lokal_goteborg_k1_och_checkpoints_validering(tmp_path: Path) -> None:
    """Scenario 7: Verklig lokal `goteborg-test/v1` + `goteborg_checkpoints.json`."""
    geo_rot = REPO_ROT / "data" / "lokal" / "geo"
    mf_fil = geo_rot / "goteborg-test" / "v1" / "manifest.json"
    mf = json.loads(mf_fil.read_text(encoding="utf-8"))
    k1_sha = mf["lager"]["k1_rutnat"]["sha256"]
    ruta_dir = lager_mapp(geo_rot, k1_sha) / "mm_-210000_6413500"
    assert ruta_dir.is_dir()

    # Kontrollera CX23 RSS-budget vid Sänkgraf-bygge på verklig 500x500 Göteborgsruta
    kod = f"""
from pathlib import Path
import numpy as np
from sankgraf.hierarki import bygg_sankgraf
from testsvit.k1_io import las_geotiff

mapp = Path({str(ruta_dir)!r})
mark, geo = las_geotiff(mapp / "mark.tif")
osak, _ = las_geotiff(mapp / "osakerhet.tif")
slag, _ = las_geotiff(mapp / "markslag.tif")
rec_fil = mapp / "recipient.tif"
rec = None
if rec_fil.is_file():
    r_arr, _ = las_geotiff(rec_fil)
    rec = np.asarray(r_arr, dtype=np.uint8) > 0
graf = bygg_sankgraf(
    np.asarray(mark, dtype=np.float32),
    np.asarray(osak, dtype=np.float32),
    np.asarray(slag, dtype=np.uint8),
    geo,
    recipient_mask=rec,
)
print("NODER:", len(graf.noder))
"""
    res_sub = mat_resursbudget_subproc(kod, cwd=REPO_ROT, timeout_s=60.0)
    assert res_sub["returncode"] == 0, res_sub["stderr"]
    assert res_sub["rss_topp_mb"] <= 2200.0

    # Validera checkpoint-punkterna i Haga (Västlänkens schakt vs Rosenlundskanalen)
    cp = json.loads(
        (REPO_ROT / "data" / "referens" / "goteborg_checkpoints.json").read_text(encoding="utf-8")
    )
    haga_pts = {p["id"]: p for p in cp["punkter"] if p["omrade"] == "haga"}
    sch_e, sch_n = transformera(
        haga_pts["haga_vastlanken_schakt"]["e_m"],
        haga_pts["haga_vastlanken_schakt"]["n_m"],
        3007,
        3011,
    )
    mark_arr, geo = las_geotiff(ruta_dir / "mark.tif")
    slag_arr, _ = las_geotiff(ruta_dir / "markslag.tif")

    # Skär ut 120x120 m fönster kring schaktet och Rosenlundskanalen för snabb 2D-körning
    c0 = max(0, min(geo.bredd - 120, int((sch_e - geo.x_min) / geo.pixelstorlek_x) - 60))
    r0 = max(0, min(geo.hojd - 120, int((geo.y_max - sch_n) / geo.pixelstorlek_y) - 60))
    m_crop = np.asarray(mark_arr[r0 : r0 + 120, c0 : c0 + 120], dtype=np.float32)
    s_crop = np.asarray(slag_arr[r0 : r0 + 120, c0 : c0 + 120], dtype=np.uint8)
    geo_crop = GeoTransformInfo(
        bredd=120,
        hojd=120,
        x_min=geo.x_min + c0 * geo.pixelstorlek_x,
        y_max=geo.y_max - r0 * geo.pixelstorlek_y,
        pixelstorlek_x=geo.pixelstorlek_x,
        pixelstorlek_y=geo.pixelstorlek_y,
        epsg=3011,
        dtype="float32",
    )
    vatten_m = s_crop == VATTEN
    res_2d = kor_2d_lokal_troghet(
        m_crop,
        s_crop,
        geo_crop,
        [0.0, 300.0],
        [60.0, 60.0],
        slut_tid_s=300.0,
        recipient_mask=vatten_m if np.any(vatten_m) else None,
        recipient_vattenniva_rh2000_m=0.0 if np.any(vatten_m) else None,
    )
    assert res_2d.volymfel_rel < 1e-12
    lagp = detektera_lagpunkter(
        res_2d.max_djup_m,
        geo_crop,
        tak_mask=(s_crop == BYGGNAD),
        vatten_mask=vatten_m,
        mark_z=m_crop,
    )
    assert all(not vatten_m[p.rad, p.kol] for p in lagp)
    schakt = detektera_schakt_artefakt(
        res_2d.max_djup_m, m_crop, geo_crop, tak_mask=(s_crop == BYGGNAD), vatten_mask=vatten_m
    )
    assert schakt is not None and schakt.min_markhojd_rh2000_m < -5.0

    # Verifiera även kommunal ÅMVD-matchning
    amvd = las_kommunal_trafik_fil(
        REPO_ROT / "data" / "referens" / "goteborg_trafikmangder_amvd.csv",
        vagnat_lankar=[
            TrafikLank(
                lank_id="haga_sprangkull",
                koordinater_3011=((sch_e, sch_n), (sch_e + 40.0, sch_n)),
                gatunamn="Sprängkullsgatan",
                vagnummer=None,
                vaghallare="kommunal",
                hastighet_km_h=40.0,
                korfalt=2,
                adt_fordon_dygn=None,
                andel_tung_pct=None,
                matar=None,
                adt_kalla=None,
                osaker=False,
            )
        ],
        max_avstand_m=200_000.0,
    )
    assert amvd[0].adt_fordon_dygn is not None and amvd[0].adt_fordon_dygn > 0


# ---------------------------------------------------------------------------
# Scenario 8: Full CX23 Resource & Concurrency Stress + Subgrid + A18/Lock Compliance
# ---------------------------------------------------------------------------


@pytest.mark.tier4
@pytest.mark.feature("F1")
@pytest.mark.feature("F12")
@pytest.mark.feature("F15")
@pytest.mark.target_milestone("baseline")
def test_t4_s8_full_cx23_resurs_konkurrens_subgrid_och_a18_sparr_efterlevnad(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario 8: CX23 ASGI `503`-köskydd, subgrid `1/10`-invarians och A18/spärrar."""
    # 1. A18 och spärrar
    kontroll = kontrollera_a18_och_sparrar(REPO_ROT)
    assert kontroll["a18_ok"] is True, (
        f"A18-övertramp: api={kontroll['overtramp_api']} ts={kontroll['overtramp_ts']}"
    )
    assert kontroll["sparrar_ok"] is True, kontroll
    assert NORD2000_KONFORM is False
    assert RAPPORT_SPARRAD is False

    # 2. Webbklientens byggda bundle i webb/dist (om byggd) har uppdelad lazy 3D-chunk
    dist_assets = REPO_ROT / "webb" / "dist" / "assets"
    if dist_assets.is_dir():
        js_filer = list(dist_assets.glob("*.js"))
        assert any(p.name.startswith("vy3d-") for p in js_filer), "3D-koden ska vara lazy-laddad"
        for js in js_filer:
            assert js.stat().st_size < 3 * 1024 * 1024

    # 3. CX23 ASGI konkurrensvakt (`503` + `Retry-After`)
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

    async def _kor_stress() -> None:
        t1 = asyncio.create_task(_anropa("POST", "/api/kor"))
        t2 = asyncio.create_task(_anropa("POST", "/api/analys/sankor"))
        try:
            deadline = time.monotonic() + 5.0
            while not tva_inne.is_set():
                assert time.monotonic() < deadline
                await asyncio.sleep(0.01)
            h_st, _, h_body = await _anropa("GET", "/api/halsa", b"")
            assert h_st == 200
            assert json.loads(h_body.decode("utf-8"))["status"] == "ok"
            p3_st, p3_hdr, _ = await _anropa("POST", "/api/analys/intervall")
            assert p3_st == 503
            assert int(p3_hdr["retry-after"]) > 0
        finally:
            slapp.set()
        r1, r2 = await asyncio.gather(t1, t2)
        assert r1[0] != 503 and r2[0] != 503

    try:
        asyncio.run(_kor_stress())
    finally:
        api_app.stang()

    # 4. Subgrid 1/10 invarians under sänktermer på sluttande mark
    ny, nx, dx = 20, 20, 1.0
    col_x = np.arange(nx, dtype=np.float32)
    z = np.broadcast_to(12.0 + 0.06 * (nx - 1 - col_x), (ny, nx)).copy()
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
    res_1 = kor_2d_lokal_troghet(
        z,
        slag,
        geo,
        [0.0, 300.0],
        [45.0, 45.0],
        slut_tid_s=300.0,
        subgrid_faktor=1,
        kalltermer=Kalltermer(
            avtappning=Avtappning(np.full((ny, nx), 15.0, dtype=np.float64)),
            infiltration=Infiltration2D.fran_markslag(slag, "moran", initial_mm=4.0),
        ),
    )
    res_10 = kor_2d_lokal_troghet(
        z,
        slag,
        geo,
        [0.0, 300.0],
        [45.0, 45.0],
        slut_tid_s=300.0,
        subgrid_faktor=10,
        kalltermer=Kalltermer(
            avtappning=Avtappning(np.full((ny, nx), 15.0, dtype=np.float64)),
            infiltration=Infiltration2D.fran_markslag(slag, "moran", initial_mm=4.0),
        ),
    )
    assert res_1.volymfel_rel < 1e-12
    assert res_10.volymfel_rel < 1e-12
    assert math.isfinite(res_10.infiltrerat_m3 + res_10.avtappat_m3)
    loss_1 = res_1.infiltrerat_m3 + res_1.avtappat_m3 + res_1.initial_forlust_m3
    loss_10 = res_10.infiltrerat_m3 + res_10.avtappat_m3 + res_10.initial_forlust_m3
    assert loss_10 == pytest.approx(loss_1, rel=0.15)
