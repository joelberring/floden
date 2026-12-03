"""Simulerings-, risk-, rapport- och rutt-endpoints för Flodens webb-API."""

from __future__ import annotations

import base64
import json
import math
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from dynamik.ensemble import kor_ensemble
from dynamik.handelsestyrd import kor_dynamik_handelsestyrd
from dynamik.nodmodell import (
    DynamikFel,
    DynamikResultat,
)
from dynamik.risk import berakna_kumulativ_oversvamningsrisk
from gemensamt.koordinater import (
    EPSG_INTERN,
    HOJDSYSTEM,
)
from gemensamt.manifest import (
    FilPost,
    RunManifest,
    skapa_manifest,
)
from gemensamt.regn import (
    KONTRAKT_K4,
    STANDARD_ATERKOMSTTIDER_AR,
    STANDARD_KLIMATFAKTORER,
    STANDARD_VARAKTIGHET_MIN,
    RegnFel,
    lista_regnforval,
)
from lapp.experiment import (
    ExperimentAtgarder,
    ExperimentFel,
    ExperimentResultat,
    GrundmodellRattning,
    RattningResultat,
    tillampa_experiment,
    tillampa_grundmodell_rattning,
)
from lapp.fore_efter import (
    ForeEfterResultat,
    kor_fore_efter,
)
from lapp.kontrakt import LappFel
from mark_forluster.koppling import berakna_effektivt_regn_k5
from mark_forluster.parametrar import ForlustFel
from rapport.export import (
    RapportExportFel,
    generera_rapport,
)
from rapport.figurer import rendera_skyfall_troskelkarta
from rapport.kartor import rendera_djupkarta_png
from rapport.kontroll import RapportKontrollFel
from rapport.underlag import (
    GILTIGA_RAPPORTTYPER,
    KartReferens,
    RapportUnderlag,
    RapportUnderlagFel,
    TabellData,
)
from rutt.kritiska import valj_kritisk_insats_k
from rutt.parametrar import (
    FordonParametrar,
    RuttParametrarFel,
    RuttParametrarK7,
)
from rutt.risk import berakna_vag_kumulativ_risk
from rutt.vagnat import (
    VagKant,
    VagNat,
    VagNatFel,
    VagNod,
)
from sankgraf.hierarki import bygg_sankgraf
from sankgraf.takvatten import med_takvatten_graf
from sankgraf.typer import MARKSLAG_BYGGNAD, SankGrafFel
from webb.api_gemensamt import (
    _bygg_projektlapp_fran_payload,
    _ensemble_payload,
    _kopiera_entreer_fran_payload,
    _raster_statistik,
    _skapa_ensemble_scenarier,
    _till_andligt_tal,
    _tolka_forluster,
    _tolka_regnserie,
)
from webb.fel import FlodenWebbFel
from webb.rendering import (
    RenderingFel,
    bbox_3011_till_wgs84,
    brytlinjer_till_geojson,
    byggnader_till_geojson,
    koordinat_3011_till_wgs84,
    rendera_diff_png_base64,
    rendera_djup_png_base64,
    rendera_hillshade_png_base64,
    rendera_risk_png_base64,
    sankgraf_flodesvagar_till_geojson,
    sankgraf_noder_till_geojson,
)
from webb.resultatlager import (
    VATTEN_TROSKEL_MAX_M,
    VATTEN_TROSKEL_MIN_M,
)

if TYPE_CHECKING:
    from webb.api import FlodenApiApp


def kor_simulering(app: FlodenApiApp, kropp_bytes: bytes) -> dict[str, Any]:
    """Svar för `POST /api/kor`: kör före/efter + ensemble och returnerar manifest."""
    t_start = time.perf_counter()
    if not kropp_bytes.strip():
        raise FlodenWebbFel("Tom förfrågningskropp; JSON-objekt med 'omrade_id' krävs.")
    try:
        payload = json.loads(kropp_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}") from exc

    if not isinstance(payload, Mapping):
        raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.")

    omrade_id = payload.get("omrade_id")
    if not isinstance(omrade_id, str) or not omrade_id.strip():
        raise FlodenWebbFel("Obligatoriskt fält 'omrade_id' saknas eller är tomt.")

    omrade = app.ladda_omrade(omrade_id)
    regn_tid, regn_int, regn_meta = _tolka_regnserie(
        payload, omrade.regn_tid_s, omrade.regn_intensitet_mm_h
    )
    raw_rattning = payload.get("grundmodell_rattning")
    raw_experiment = payload.get("experiment")
    rattning: GrundmodellRattning | None = None
    experiment: ExperimentAtgarder | None = None
    ratt_res: RattningResultat | None = None
    exp_res: ExperimentResultat | None = None

    bas_mark_z = omrade.mark_z
    bas_osak_z = omrade.osakerhet_z
    bas_markslag = omrade.markslag
    bas_graf = omrade.bas_graf
    try:
        if raw_rattning is not None:
            rattning = GrundmodellRattning.fran_dict(raw_rattning)
            if rattning.har_aktiva():
                ratt_res = tillampa_grundmodell_rattning(
                    bas_mark_z,
                    bas_osak_z,
                    bas_markslag,
                    omrade.geo,
                    rattning,
                )
                bas_mark_z = ratt_res.mark_z
                bas_osak_z = ratt_res.osakerhet_z
                bas_markslag = ratt_res.markslag
                bas_graf = bygg_sankgraf(
                    bas_mark_z,
                    bas_osak_z,
                    bas_markslag,
                    omrade.geo,
                    brytlinjer=omrade.brytlinjer,
                    oppningar=omrade.oppningar,
                )
                bas_graf = med_takvatten_graf(bas_graf)
        if raw_experiment is not None:
            experiment = ExperimentAtgarder.fran_dict(raw_experiment)
    except (ExperimentFel, SankGrafFel) as exc:
        raise FlodenWebbFel(f"Ogiltig rättning eller experimentåtgärd: {exc}") from exc

    jordart_val, gw_val, tjale_val, init_mm_val = _tolka_forluster(payload)
    forluster_meta: dict[str, Any] | None = None
    if jordart_val is not None:
        try:
            koppl = berakna_effektivt_regn_k5(
                bas_markslag,
                regn_tid,
                regn_int,
                jordart=jordart_val,
                grundvatten=gw_val,
                tjale=tjale_val,
                initial_mm=init_mm_val,
                pixelstorlek_m=float(omrade.geo.pixelstorlek_x),
                mark_z=bas_mark_z,
                regn_ref=str(regn_meta.get("regn_id", "webb_regn")),
            )
        except ForlustFel as exc:
            raise FlodenWebbFel(f"Ogiltiga markförlustparametrar: {exc}") from exc
        regn_tid = koppl.effektiv_regn_tid_s
        regn_int = koppl.effektiv_regn_intensitet_mm_h
        forluster_meta = koppl.till_dict()
    try:
        grann_entreer = _kopiera_entreer_fran_payload(payload)
        lapp = _bygg_projektlapp_fran_payload(payload, omrade.bas_recept_sha256)
        sektioner = app.hamta_sektioner()

        fore_dyn: DynamikResultat = kor_dynamik_handelsestyrd(
            bas_graf,
            regn_tid,
            regn_int,
        )

        fe_res: ForeEfterResultat | None = None
        if lapp is not None:
            fe_res = kor_fore_efter(
                bas_graf,
                bas_mark_z,
                bas_osak_z,
                bas_markslag,
                lapp,
                regn_tid,
                regn_int,
                bas_recept_sha256=omrade.bas_recept_sha256,
                grann_entreer=grann_entreer,
                bas_brytlinjer=omrade.brytlinjer,
                bas_oppningar=omrade.oppningar,
                sektioner=sektioner if sektioner else None,
                lokal=True,
                fore_resultat=fore_dyn,
            )
            efter_dyn = fe_res.efter
            efter_graf = fe_res.efter_graf
            diff_arr = fe_res.diff_max_djup_m
            efter_mark_z = fe_res.tillampning.mark_z
            efter_osak_z = fe_res.tillampning.osakerhet_z
            efter_markslag = fe_res.tillampning.markslag
            efter_brytlinjer = fe_res.tillampning.alla_brytlinjer
            fordrojningsvolym = float(fe_res.fordrojningsvolym_m3)
            grann_forsamring = float(fe_res.grann_forsamring_volym_m3)
            max_okning_granne = float(fe_res.max_okning_djup_granne_m)
            nya_drabbade = [
                {
                    "entre_id": e.entre_id,
                    "fore_max_djup_m": float(e.fore_max_djup_m),
                    "efter_max_djup_m": float(e.efter_max_djup_m),
                    "diff_max_djup_m": float(e.diff_max_djup_m),
                }
                for e in fe_res.nya_drabbade_entreer
            ]
            projekt_entreer = [
                {
                    "byggnad_id": p.byggnad_id,
                    "entre_rh2000": float(p.entre_rh2000),
                    "max_vattenniva_rh2000": float(p.max_vattenniva_rh2000),
                    "marginal_m": float(p.marginal_m),
                    "overstiger_entre": bool(p.overstiger_entre),
                }
                for p in fe_res.projekt_entreer
            ]
        else:
            efter_dyn = fore_dyn
            efter_graf = bas_graf
            diff_arr = np.zeros_like(fore_dyn.max_djup_m, dtype=np.float32)
            efter_mark_z = bas_mark_z
            efter_osak_z = bas_osak_z
            efter_markslag = bas_markslag
            efter_brytlinjer = omrade.brytlinjer
            fordrojningsvolym = 0.0
            grann_forsamring = 0.0
            max_okning_granne = 0.0
            nya_drabbade = []
            projekt_entreer = []

        if experiment is not None and experiment.har_aktiva():
            exp_res = tillampa_experiment(
                efter_mark_z,
                efter_osak_z,
                efter_markslag,
                omrade.geo,
                experiment,
            )
            efter_mark_z = exp_res.mark_z
            efter_osak_z = exp_res.osakerhet_z
            efter_markslag = exp_res.markslag
            efter_graf = bygg_sankgraf(
                efter_mark_z,
                efter_osak_z,
                efter_markslag,
                omrade.geo,
                brytlinjer=efter_brytlinjer,
                oppningar=omrade.oppningar,
            )
            efter_graf = med_takvatten_graf(efter_graf)
            efter_dyn = kor_dynamik_handelsestyrd(efter_graf, regn_tid, regn_int)
            diff_arr = (efter_dyn.max_djup_m - fore_dyn.max_djup_m).astype(np.float32)
            cell_area = float(omrade.geo.pixelstorlek_x) * float(omrade.geo.pixelstorlek_y)
            grann_forsamring = float(np.sum(np.maximum(diff_arr, 0.0))) * cell_area
            max_okning_granne = (
                float(max(0.0, float(np.max(diff_arr)))) if diff_arr.size > 0 else 0.0
            )

        scenarier = _skapa_ensemble_scenarier(regn_tid, regn_int)
        ens_res = kor_ensemble(efter_graf, scenarier, percentiler=(10.0, 50.0, 90.0))
    except (
        LappFel,
        ExperimentFel,
        DynamikFel,
        SankGrafFel,
        RenderingFel,
        ValueError,
        TypeError,
        IndexError,
    ) as exc:
        raise FlodenWebbFel(f"Simuleringsfel: {exc}", status_kod=400) from exc

    kortid_s = time.perf_counter() - t_start
    max_skala = max(
        0.35,
        float(np.max(fore_dyn.max_djup_m)),
        float(np.max(efter_dyn.max_djup_m)),
        float(np.max(ens_res.max_djup_percentiler_m[90.0])),
    )
    max_diff_abs = max(0.15, float(np.max(np.abs(diff_arr))))

    manifest: RunManifest
    if fe_res is not None and exp_res is None and ratt_res is None:
        manifest = fe_res.manifest
    else:
        manifest_params: dict[str, Any] = {
            "omrade_id": omrade.omrade_id,
            "regn_tid_s": list(regn_tid),
            "regn_intensitet_mm_h": list(regn_int),
            "epsg": EPSG_INTERN,
        }
        if ratt_res is not None:
            manifest_params["grundmodell_rattning_sha256"] = ratt_res.rattning_sha256
        if exp_res is not None:
            manifest_params["experiment_sha256"] = exp_res.experiment_sha256
        manifest = skapa_manifest(
            modul="webb",
            indata=[
                FilPost(
                    roll="bas_recept",
                    fil=f"{omrade.omrade_id}/indata/recept.json",
                    sha256=omrade.bas_recept_sha256,
                )
            ],
            parametrar=manifest_params,
            utdata=[],
            matvarden={
                "kortid_s": float(kortid_s),
                "fore_volymfel_rel": float(fore_dyn.volymfel_rel),
                "efter_volymfel_rel": float(efter_dyn.volymfel_rel),
            },
        )

    rattning_payload: dict[str, Any] | None = None
    if ratt_res is not None and rattning is not None:
        rattning_payload = {
            "rattning_id": rattning.rattning_id,
            "antal_aktiva_rattningar": int(ratt_res.antal_aktiva_rattningar),
            "antal_andrade_celler": int(ratt_res.antal_andrade_celler),
            "rattning_sha256": ratt_res.rattning_sha256,
        }

    experiment_payload: dict[str, Any] | None = None
    if exp_res is not None and experiment is not None:
        experiment_payload = {
            "experiment_id": experiment.experiment_id,
            "antal_aktiva_atgarder": int(exp_res.antal_aktiva_atgarder),
            "antal_andrade_celler": int(exp_res.antal_andrade_celler),
            "schakt_volym_m3": float(exp_res.schakt_volym_m3),
            "fyll_volym_m3": float(exp_res.fyll_volym_m3),
            "experiment_sha256": exp_res.experiment_sha256,
        }

    geo = omrade.geo
    bbox_3011 = [float(geo.x_min), float(geo.y_min), float(geo.x_max), float(geo.y_max)]
    bbox_wgs84 = list(bbox_3011_till_wgs84(geo.x_min, geo.y_min, geo.x_max, geo.y_max))

    return {
        "omrade_id": omrade.omrade_id,
        "lapp_id": lapp.lapp_id if lapp is not None else None,
        "har_lapp": lapp is not None or exp_res is not None,
        "epsg": EPSG_INTERN,
        "hojdsystem": HOJDSYSTEM,
        "bbox_3011": bbox_3011,
        "bbox_wgs84": bbox_wgs84,
        "regn": {
            "tid_s": list(regn_tid),
            "intensitet_mm_h": list(regn_int),
            **regn_meta,
        },
        "fore": {
            **rendera_djup_png_base64(fore_dyn.max_djup_m, max_skala_m=max_skala),
            **_raster_statistik(fore_dyn.max_djup_m, geo),
            "in_m3": float(fore_dyn.in_m3),
            "lagrat_m3": float(fore_dyn.lagrat_m3),
            "ut_m3": float(fore_dyn.ut_m3),
            "volymfel_rel": float(fore_dyn.volymfel_rel),
        },
        "efter": {
            **rendera_djup_png_base64(efter_dyn.max_djup_m, max_skala_m=max_skala),
            **_raster_statistik(efter_dyn.max_djup_m, geo),
            "in_m3": float(efter_dyn.in_m3),
            "lagrat_m3": float(efter_dyn.lagrat_m3),
            "ut_m3": float(efter_dyn.ut_m3),
            "volymfel_rel": float(efter_dyn.volymfel_rel),
        },
        "differens": {
            **rendera_diff_png_base64(diff_arr, max_abs_m=max_diff_abs),
            "max_okning_djup_granne_m": max_okning_granne,
        },
        "efter_hillshade": rendera_hillshade_png_base64(
            efter_mark_z,
            efter_markslag,
            pixelstorlek_m=geo.pixelstorlek_x,
        ),
        "efter_lager": {
            "sankor": sankgraf_noder_till_geojson(efter_graf),
            "flodesvagar": sankgraf_flodesvagar_till_geojson(efter_graf),
            "brytlinjer": brytlinjer_till_geojson(efter_brytlinjer),
            "byggnader": byggnader_till_geojson(efter_markslag, geo),
        },
        "osakerhet": _ensemble_payload(ens_res, geo, max_skala_m=max_skala),
        "fordrojningsvolym_m3": fordrojningsvolym,
        "grann_forsamring_volym_m3": grann_forsamring,
        "max_okning_djup_granne_m": max_okning_granne,
        "nya_drabbade_entreer": nya_drabbade,
        "projekt_entreer": projekt_entreer,
        "forluster": forluster_meta,
        "grundmodell_rattning": rattning_payload,
        "experiment": experiment_payload,
        "kortid_s": float(kortid_s),
        "manifest": manifest.till_dict(),
        "kallor": list(omrade.kallor),
    }


def lista_regn(app: FlodenApiApp, *, region: str | None = None) -> dict[str, Any]:
    """Svar för `GET /api/regn`: listar svenska och stockholmska regnförval (K4/v1)."""
    try:
        forval = lista_regnforval(region=region)
    except RegnFel as exc:
        raise FlodenWebbFel(str(exc), status_kod=400) from exc
    return {
        "kontrakt": KONTRAKT_K4,
        "standard_aterkomsttider_ar": list(STANDARD_ATERKOMSTTIDER_AR),
        "standard_klimatfaktorer": list(STANDARD_KLIMATFAKTORER),
        "forval": [item.till_dict() for item in forval],
    }


def kor_kumulativ_risk(app: FlodenApiApp, kropp_bytes: bytes) -> dict[str, Any]:
    """Svar för `POST /api/risk`: beräknar kumulativ översvämningsrisk upp till T_max."""
    t_start = time.perf_counter()
    if not kropp_bytes.strip():
        raise FlodenWebbFel("Tom förfrågningskropp; JSON-objekt med 'omrade_id' krävs.")
    try:
        payload = json.loads(kropp_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}") from exc

    if not isinstance(payload, Mapping):
        raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.")

    omrade_id = payload.get("omrade_id")
    if not isinstance(omrade_id, str) or not omrade_id.strip():
        raise FlodenWebbFel("Obligatoriskt fält 'omrade_id' saknas eller är tomt.")

    if "gransdjup_m" not in payload or payload["gransdjup_m"] is None:
        raise FlodenWebbFel("Obligatoriskt fält 'gransdjup_m' saknas.")

    omrade = app.ladda_omrade(omrade_id)
    gransdjup_m = _till_andligt_tal(payload["gransdjup_m"], "gransdjup_m")
    raw_max_t = payload.get("max_aterkomsttid_ar")
    max_aterkomsttid_ar = (
        _till_andligt_tal(raw_max_t, "max_aterkomsttid_ar")
        if raw_max_t is not None
        else 100.0
    )
    raw_kf = payload.get("klimatfaktor")
    klimatfaktor = _till_andligt_tal(raw_kf, "klimatfaktor") if raw_kf is not None else 1.24
    raw_th = payload.get("tidshorisont_ar")
    tidshorisont_ar = (
        _till_andligt_tal(raw_th, "tidshorisont_ar") if raw_th is not None else 50.0
    )
    raw_vm = payload.get("varaktighet_min")
    varaktighet_min = (
        _till_andligt_tal(raw_vm, "varaktighet_min")
        if raw_vm is not None
        else STANDARD_VARAKTIGHET_MIN
    )
    raw_regntyp = payload.get("regntyp", "cds")
    if raw_regntyp is None:
        regntyp = "cds"
    elif isinstance(raw_regntyp, str):
        regntyp = raw_regntyp.strip().lower()
    else:
        raise FlodenWebbFel("Fältet 'regntyp' måste vara en textsträng.")
    jordart_val, gw_val, tjale_val, init_mm_val = _tolka_forluster(payload)
    raw_tider = payload.get("aterkomsttider_ar")
    aterkomsttider: list[float] | None = None
    if raw_tider is not None:
        if not isinstance(raw_tider, list):
            raise FlodenWebbFel("'aterkomsttider_ar' måste vara en lista av tal.")
        aterkomsttider = [_till_andligt_tal(x, "aterkomsttider_ar") for x in raw_tider]

    try:
        risk = berakna_kumulativ_oversvamningsrisk(
            omrade.bas_graf,
            gransdjup_m=gransdjup_m,
            max_aterkomsttid_ar=max_aterkomsttid_ar,
            aterkomsttider_ar=aterkomsttider,
            klimatfaktor=klimatfaktor,
            varaktighet_min=varaktighet_min,
            regntyp=regntyp,
            tidshorisont_ar=tidshorisont_ar,
            infiltration_jordart=jordart_val,
            grundvatten=gw_val,
            tjale=tjale_val,
            infiltration_initial_mm=init_mm_val,
            indata=[
                FilPost(
                    roll="bas_recept",
                    fil=f"{omrade.omrade_id}/indata/recept.json",
                    sha256=omrade.bas_recept_sha256,
                )
            ],
        )
    except (DynamikFel, RegnFel, ForlustFel, ValueError) as exc:
        raise FlodenWebbFel(f"Riskberäkningsfel: {exc}", status_kod=400) from exc

    kortid_s = time.perf_counter() - t_start
    geo = omrade.geo
    bbox_3011 = [float(geo.x_min), float(geo.y_min), float(geo.x_max), float(geo.y_max)]
    bbox_wgs84 = list(bbox_3011_till_wgs84(geo.x_min, geo.y_min, geo.x_max, geo.y_max))
    max_skala = max(0.35, float(np.max(risk.max_djup_vid_tmax_m)))
    min_t_json = (
        float(risk.min_kritisk_aterkomsttid_ar)
        if math.isfinite(risk.min_kritisk_aterkomsttid_ar)
        else None
    )

    return {
        "omrade_id": omrade.omrade_id,
        "epsg": EPSG_INTERN,
        "hojdsystem": HOJDSYSTEM,
        "bbox_3011": bbox_3011,
        "bbox_wgs84": bbox_wgs84,
        "gransdjup_m": float(risk.gransdjup_m),
        "max_aterkomsttid_ar": float(risk.max_aterkomsttid_ar),
        "aterkomsttider_ar": [float(t) for t in risk.aterkomsttider_ar],
        "klimatfaktor": float(risk.klimatfaktor),
        "tidshorisont_ar": float(risk.tidshorisont_ar),
        "varaktighet_min": float(risk.varaktighet_min),
        "regntyp": risk.regntyp,
        "statistikkalla": risk.statistikkalla,
        "kumulativ_risk_karta": rendera_risk_png_base64(risk.kumulativ_sannolikhet),
        "max_djup_vid_tmax": {
            **rendera_djup_png_base64(risk.max_djup_vid_tmax_m, max_skala_m=max_skala),
            **_raster_statistik(risk.max_djup_vid_tmax_m, geo),
        },
        "sammanfattning": {
            "area_over_grans_m2": float(risk.area_over_grans_m2),
            "andel_over_grans": float(risk.andel_over_grans),
            "max_arlig_sannolikhet": float(risk.max_arlig_sannolikhet),
            "max_kumulativ_sannolikhet": float(risk.max_kumulativ_sannolikhet),
            "min_kritisk_aterkomsttid_ar": min_t_json,
            "max_forvantat_arligt_djup_m": float(risk.max_forvantat_arligt_djup_m),
            "max_volymfel_rel": float(risk.max_volymfel_rel),
            "antal_aterkomsttider": len(risk.steg),
        },
        "steg": [
            {
                "aterkomsttid_ar": float(s.aterkomsttid_ar),
                "total_djup_mm": float(s.regn.total_djup_mm),
                "max_djup_m": float(s.max_djup_m),
                "area_over_grans_m2": float(s.area_over_grans_m2),
            }
            for s in risk.steg
        ],
        "kortid_s": float(kortid_s),
        "manifest": risk.manifest.till_dict(),
        "kallor": list(omrade.kallor),
    }


def generera_webb_rapport(app: FlodenApiApp, kropp_bytes: bytes) -> dict[str, Any]:
    """Svar för `POST /api/rapport`: kör simulering och exporterar verifierad T08-rapport."""
    t_start = time.perf_counter()
    if not kropp_bytes.strip():
        raise FlodenWebbFel("Tom förfrågningskropp; JSON-objekt med 'omrade_id' krävs.")
    try:
        payload = json.loads(kropp_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.")

    omrade_id = payload.get("omrade_id")
    if not isinstance(omrade_id, str) or not omrade_id.strip():
        raise FlodenWebbFel("Obligatoriskt fält 'omrade_id' saknas eller är tomt.")

    alias_map: dict[str, str] = {
        "skyfall_oversikt": "skyfallsutredning",
        "detaljplan_fore_efter": "planbeskrivning",
        "fastighetsagare": "alternativjamforelse",
        "raddningstjanst": "ruttanalys",
        "klimatanpassning": "grundvatten_vattenbalans",
    }
    raw_typ = str(payload.get("rapporttyp", "skyfall_oversikt")).strip().lower()
    kanonisk_typ = alias_map.get(raw_typ, raw_typ)
    if kanonisk_typ not in GILTIGA_RAPPORTTYPER:
        raise FlodenWebbFel(f"Ogiltig rapporttyp '{raw_typ}'.")

    fmt = str(payload.get("format", "html")).strip().lower()
    mime_map = {
        "html": "text/html; charset=utf-8",
        "md": "text/markdown; charset=utf-8",
        "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    }
    if fmt not in mime_map:
        raise FlodenWebbFel(f"Ogiltigt exportformat '{fmt}'. Giltiga: html, md, docx.")

    omrade = app.ladda_omrade(omrade_id)
    regn_tid, regn_int, regn_meta = _tolka_regnserie(
        payload, omrade.regn_tid_s, omrade.regn_intensitet_mm_h
    )
    jordart_val, gw_val, tjale_val, init_mm_val = _tolka_forluster(payload)
    if jordart_val is not None:
        try:
            koppl = berakna_effektivt_regn_k5(
                omrade.markslag,
                regn_tid,
                regn_int,
                jordart=jordart_val,
                grundvatten=gw_val,
                tjale=tjale_val,
                initial_mm=init_mm_val,
                pixelstorlek_m=float(omrade.geo.pixelstorlek_x),
                mark_z=omrade.mark_z,
                regn_ref=str(regn_meta.get("regn_id", "webb_regn")),
            )
        except ForlustFel as exc:
            raise FlodenWebbFel(f"Ogiltiga markförlustparametrar: {exc}") from exc
        regn_tid = koppl.effektiv_regn_tid_s
        regn_int = koppl.effektiv_regn_intensitet_mm_h

    try:
        dyn = kor_dynamik_handelsestyrd(omrade.bas_graf, regn_tid, regn_int)
    except DynamikFel as exc:
        raise FlodenWebbFel(f"Simuleringsfel: {exc}", status_kod=400) from exc
    stats = _raster_statistik(dyn.max_djup_m, omrade.geo)
    if not all(
        math.isfinite(float(v))
        for v in (
            stats["max_djup_m"],
            stats["medel_djup_m"],
            stats["oversvammad_area_m2"],
            dyn.in_m3,
            dyn.lagrat_m3,
            dyn.ut_m3,
            dyn.volymfel_rel,
        )
    ):
        raise FlodenWebbFel(
            "Simuleringsresultatet innehåller icke-ändliga numeriska värden.",
            status_kod=422,
        )
    titel = str(payload.get("titel") or f"Skyfallsrapport – {omrade.fall.namn}")

    raw_troskel = payload.get("skyfall_troskel_m")
    if raw_troskel is None and isinstance(payload.get("installningar"), Mapping):
        raw_troskel = payload["installningar"].get("skyfall_troskel_m")
    skyfall_troskel_m: float | None = None
    if raw_troskel is not None:
        t_val = _till_andligt_tal(raw_troskel, "skyfall_troskel_m")
        if t_val < VATTEN_TROSKEL_MIN_M or t_val > VATTEN_TROSKEL_MAX_M:
            raise FlodenWebbFel(
                f"Fältet 'skyfall_troskel_m' ska ligga mellan {VATTEN_TROSKEL_MIN_M:g} "
                f"och {VATTEN_TROSKEL_MAX_M:g} m (fick {t_val:g})."
            )
        skyfall_troskel_m = round(t_val, 3)

    manifest_par: dict[str, Any] = {
        "omrade_id": omrade.omrade_id,
        "rapporttyp": kanonisk_typ,
        "format": fmt,
        "epsg": EPSG_INTERN,
    }
    troskel_yta_m2: float | None = None
    tak_mask: Any = None
    if skyfall_troskel_m is not None:
        manifest_par["skyfall_troskel_m"] = skyfall_troskel_m
        djup_arr = np.asarray(dyn.max_djup_m, dtype=np.float64)
        if omrade.markslag.shape == djup_arr.shape:
            tak_mask = np.asarray(omrade.markslag) == MARKSLAG_BYGGNAD
        giltig = np.isfinite(djup_arr)
        if tak_mask is not None:
            giltig &= ~tak_mask
        cell_area = float(omrade.geo.pixelstorlek_x) * float(omrade.geo.pixelstorlek_y)
        troskel_yta_m2 = round(
            float(np.count_nonzero(giltig & (djup_arr >= skyfall_troskel_m))) * cell_area,
            2,
        )

    manifest_matvarden: dict[str, Any] = {
        "max_djup_m": round(stats["max_djup_m"], 4),
        "oversvammad_area_m2": round(stats["oversvammad_area_m2"], 2),
        "volymfel_rel": float(dyn.volymfel_rel),
    }
    if skyfall_troskel_m is not None and troskel_yta_m2 is not None:
        manifest_matvarden["skyfall_troskel_m"] = skyfall_troskel_m
        manifest_matvarden["yta_over_troskel_m2"] = troskel_yta_m2

    manifest = skapa_manifest(
        modul="webb_rapport",
        indata=[
            FilPost(
                roll="bas_recept",
                fil=f"{omrade.omrade_id}/indata/recept.json",
                sha256=omrade.bas_recept_sha256,
            )
        ],
        parametrar=manifest_par,
        utdata=[],
        matvarden=manifest_matvarden,
    )

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_rot = Path(tmp_dir)
        karta_fil = tmp_rot / "max_djup.png"
        kart_titel = f"Maxdjup - {omrade.fall.namn}".replace("\u2013", "-").replace(
            "\u2014", "-"
        )
        rendera_djupkarta_png(
            dyn.max_djup_m,
            karta_fil,
            titel=kart_titel,
            kalla=" / ".join(omrade.kallor),
        )
        tal: dict[str, float] = {
            "max_djup_m": round(stats["max_djup_m"], 4),
            "medel_djup_m": round(stats["medel_djup_m"], 4),
            "oversvammad_area_m2": round(stats["oversvammad_area_m2"], 2),
            "in_m3": round(float(dyn.in_m3), 3),
            "lagrat_m3": round(float(dyn.lagrat_m3), 3),
            "ut_m3": round(float(dyn.ut_m3), 3),
        }
        tabell_rader: list[list[str | float | int]] = [
            ["Maxdjup", round(stats["max_djup_m"], 4), "m"],
            ["Översvämmad yta", round(stats["oversvammad_area_m2"], 2), "m²"],
            ["Inkommande volym", round(float(dyn.in_m3), 3), "m³"],
            ["Lagrad volym", round(float(dyn.lagrat_m3), 3), "m³"],
            ["Utflöde", round(float(dyn.ut_m3), 3), "m³"],
        ]
        kartor: list[KartReferens] = [
            KartReferens(
                kart_id="max_djup",
                titel=f"Maximalt vattendjup – {omrade.fall.namn}",
                fil="max_djup.png",
                kalla=" / ".join(omrade.kallor),
            )
        ]
        troskel_karta_fil: Path | None = None
        if skyfall_troskel_m is not None and troskel_yta_m2 is not None:
            troskel_label = f"{skyfall_troskel_m:g}".replace(".", ",")
            tal["skyfall_troskel_m"] = skyfall_troskel_m
            tal["yta_over_troskel_m2"] = troskel_yta_m2
            tabell_rader.insert(
                2,
                [f"Översvämmad yta ≥ {troskel_label} m", troskel_yta_m2, "m²"],
            )
            troskel_karta_fil = tmp_rot / "max_djup_troskel.png"
            troskel_kart_titel = (
                f"Vattendjup ≥ {troskel_label} m - {omrade.fall.namn}"
                .replace("\u2013", "-")
                .replace("\u2014", "-")
            )
            rendera_skyfall_troskelkarta(
                dyn.max_djup_m,
                skyfall_troskel_m,
                titel=troskel_kart_titel,
                geo=omrade.geo,
                byggnad_mask=tak_mask,
                ut_fil=troskel_karta_fil,
                kalla=" / ".join(omrade.kallor),
            )
            kartor.append(
                KartReferens(
                    kart_id="max_djup_troskel",
                    titel=f"Vattendjup ≥ {troskel_label} m – {omrade.fall.namn}",
                    fil="max_djup_troskel.png",
                    kalla=" / ".join(omrade.kallor),
                )
            )
        try:
            underlag = RapportUnderlag(
                rapport_typ=kanonisk_typ,
                titel=titel,
                omrade=omrade.fall.namn,
                manifest=manifest,
                metod=(
                    "Deterministisk händelsestyrd sänkgrafmodell (T02/T03) i SWEREF 99 18 00 "
                    "(EPSG:3011) och RH 2000 med automatisk talkontroll (T08)."
                ),
                osakerhet_text=(
                    "Osäkerhet omfattar markmodellens höjdosäkerhet samt regnets "
                    "intensitets- och infiltrationsantaganden."
                ),
                kalla_angivelser=tuple(omrade.kallor),
                tal=tal,
                tabeller=[
                    TabellData(
                        titel="Sammanfattning vattenbalans och djup",
                        kolumner=["Storhet", "Värde", "Enhet"],
                        rader=tabell_rader,
                    )
                ],
                kartor=kartor,
            )
            rapp_res = generera_rapport(
                underlag,
                tmp_rot / "ut",
                kart_rot=tmp_rot,
                format_lista=(fmt,),
            )
        except (RapportUnderlagFel, RapportKontrollFel, RapportExportFel) as exc:
            raise FlodenWebbFel(f"Rapportgenerering/talkontroll stoppad: {exc}") from exc

        fil_sokvag = rapp_res.filer[fmt]
        data_bytes = fil_sokvag.read_bytes()
        if fmt == "html":
            html_text = data_bytes.decode("utf-8")
            for bild_fil in (karta_fil, troskel_karta_fil):
                if bild_fil is not None and bild_fil.is_file():
                    karta_b64 = base64.b64encode(bild_fil.read_bytes()).decode("ascii")
                    html_text = html_text.replace(
                        f'src="{bild_fil.name}"',
                        f'src="data:image/png;base64,{karta_b64}"',
                    )
            data_bytes = html_text.encode("utf-8")

    kortid_s = time.perf_counter() - t_start
    return {
        "omrade_id": omrade.omrade_id,
        "rapporttyp": kanonisk_typ,
        "format": fmt,
        "filnamn": f"floden_{omrade.fall.id.lower()}_{kanonisk_typ}.{fmt}",
        "mime_typ": mime_map[fmt],
        "innehall_base64": base64.b64encode(data_bytes).decode("ascii"),
        "storlek_bytes": len(data_bytes),
        "kontroll_godkand": bool(rapp_res.kontroll.godkand),
        "antal_kontrollerade_tal": len(rapp_res.kontroll.granskade_tal),
        "varningar": list(rapp_res.kontroll.avvikelser),
        "kortid_s": float(kortid_s),
        "manifest": manifest.till_dict(),
        "kallor": list(omrade.kallor),
    }


def kor_rutt_analys(app: FlodenApiApp, kropp_bytes: bytes) -> dict[str, Any]:
    """Svar för `POST /api/rutt`: kumulativ framkomlighetsrisk för räddningstjänst (T07)."""
    t_start = time.perf_counter()
    if not kropp_bytes.strip():
        raise FlodenWebbFel("Tom förfrågningskropp; JSON-objekt med 'omrade_id' krävs.")
    try:
        payload = json.loads(kropp_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.")

    omrade_id = payload.get("omrade_id")
    if not isinstance(omrade_id, str) or not omrade_id.strip():
        raise FlodenWebbFel("Obligatoriskt fält 'omrade_id' saknas eller är tomt.")

    tillat_test = bool(payload.get("tillat_testvarden", False))
    if not tillat_test:
        raise FlodenWebbFel(
            "Skarpa räddningstjänstgränser (K7) är inte fastställda för detta testområde. "
            "Bekräfta 'tillat_testvarden: true' för att köra med testvärden."
        )
    if "gransdjup_m" not in payload or payload["gransdjup_m"] is None:
        raise FlodenWebbFel("Obligatoriskt fält 'gransdjup_m' saknas.")

    fordon_typ = str(payload.get("fordon_typ", "slacksbil")).strip().lower()
    if fordon_typ not in ("slacksbil", "ambulans", "storskalig"):
        raise FlodenWebbFel(
            f"Ogiltig fordon_typ '{fordon_typ}'. Giltiga: slacksbil, ambulans, storskalig."
        )

    gransdjup_m = _till_andligt_tal(payload["gransdjup_m"], "gransdjup_m")
    raw_max_t = payload.get("max_aterkomsttid_ar")
    max_aterkomsttid_ar = (
        _till_andligt_tal(raw_max_t, "max_aterkomsttid_ar")
        if raw_max_t is not None
        else 100.0
    )
    raw_kf = payload.get("klimatfaktor")
    klimatfaktor = _till_andligt_tal(raw_kf, "klimatfaktor") if raw_kf is not None else 1.24
    raw_th = payload.get("tidshorisont_ar")
    tidshorisont_ar = (
        _till_andligt_tal(raw_th, "tidshorisont_ar") if raw_th is not None else 50.0
    )
    if not math.isfinite(gransdjup_m) or gransdjup_m <= 0.0:
        raise FlodenWebbFel(f"Ogiltigt gransdjup_m: {gransdjup_m} (måste vara > 0).")
    antal_insatser_raw = payload.get("antal_insatser", 0)
    if isinstance(antal_insatser_raw, bool) or not isinstance(antal_insatser_raw, int):
        raise FlodenWebbFel("Fältet 'antal_insatser' ska vara ett heltal (>= 0).")
    if antal_insatser_raw < 0 or antal_insatser_raw > 50:
        raise FlodenWebbFel("Fältet 'antal_insatser' måste vara mellan 0 och 50.")

    omrade = app.ladda_omrade(omrade_id)
    geo = omrade.geo
    # Bygg ett deterministiskt syntetiskt gatunät (3 horisontella + 3 vertikala stråk)
    # över områdets bbox så ruttanalys kan utvärderas även på syntetiska K1-områden.
    xs = [geo.x_min + (geo.x_max - geo.x_min) * f for f in (0.15, 0.50, 0.85)]
    ys = [geo.y_min + (geo.y_max - geo.y_min) * f for f in (0.20, 0.50, 0.80)]
    noder: list[VagNod] = []
    hojd_m, bredd_m = omrade.mark_z.shape
    for yi, y_val in enumerate(ys):
        for xi, x_val in enumerate(xs):
            kol = max(
                0,
                min(bredd_m - 1, int(math.floor((x_val - geo.x_min) / geo.pixelstorlek_x))),
            )
            rad = max(
                0,
                min(hojd_m - 1, int(math.floor((geo.y_max - y_val) / geo.pixelstorlek_y))),
            )
            z_val = float(omrade.mark_z[rad, kol])
            if not math.isfinite(z_val):
                z_val = 0.0
            noder.append(
                VagNod(
                    nod_id=f"n_{xi}_{yi}",
                    e_m=float(x_val),
                    n_m=float(y_val),
                    z_rh2000=z_val,
                )
            )
    kanter: list[VagKant] = []
    for yi in range(3):
        for xi in range(2):
            a = f"n_{xi}_{yi}"
            b = f"n_{xi + 1}_{yi}"
            langd = float(xs[xi + 1] - xs[xi])
            kanter.append(
                VagKant(
                    kant_id=f"gata_h_{xi}_{yi}",
                    fran_nod=a,
                    till_nod=b,
                    langd_m=langd,
                    normal_hastighet_km_h=30.0,
                    typ="mark",
                )
            )
    for xi in range(3):
        for yi in range(2):
            a = f"n_{xi}_{yi}"
            b = f"n_{xi}_{yi + 1}"
            langd = float(ys[yi + 1] - ys[yi])
            kanter.append(
                VagKant(
                    kant_id=f"gata_v_{xi}_{yi}",
                    fran_nod=a,
                    till_nod=b,
                    langd_m=langd,
                    normal_hastighet_km_h=30.0,
                    typ="mark",
                )
            )
    vagnat = VagNat(
        noder={n.nod_id: n for n in noder},
        kanter={k.kant_id: k for k in kanter},
    )

    try:
        risk = berakna_kumulativ_oversvamningsrisk(
            omrade.bas_graf,
            gransdjup_m=gransdjup_m,
            max_aterkomsttid_ar=max_aterkomsttid_ar,
            klimatfaktor=klimatfaktor,
            tidshorisont_ar=tidshorisont_ar,
        )
        kant_djup_per_t: dict[float, dict[str, float]] = {}
        for steg in risk.steg:
            djup_arr = np.asarray(steg.dynamik.max_djup_m, dtype=np.float64)
            hojd, bredd = djup_arr.shape
            steg_map: dict[str, float] = {}
            for kant in kanter:
                (e0, n0), (e1, n1) = vagnat.kant_koordinater(kant.kant_id)
                ts = np.linspace(0.0, 1.0, 15)
                es = e0 + ts * (e1 - e0)
                ns = n0 + ts * (n1 - n0)
                kols = np.clip(
                    np.floor((es - geo.x_min) / geo.pixelstorlek_x).astype(np.int64),
                    0,
                    bredd - 1,
                )
                rads = np.clip(
                    np.floor((geo.y_max - ns) / geo.pixelstorlek_y).astype(np.int64),
                    0,
                    hojd - 1,
                )
                steg_map[kant.kant_id] = float(np.max(djup_arr[rads, kols]))
            kant_djup_per_t[float(steg.aterkomsttid_ar)] = steg_map

        fordon_alias = {
            "slacksbil": "tung_raddningsbil",
            "storskalig": "tung_raddningsbil",
            "ambulans": "ambulans",
            "personbil": "personbil",
            "tung_raddningsbil": "tung_raddningsbil",
        }
        k7_fordon_typ = fordon_alias[fordon_typ]
        fordon_spec = {
            namn: FordonParametrar(
                gransdjup_m=gransdjup_m,
                hastighet_per_djup=((0.0, 1.0), (gransdjup_m * 0.5, 0.5), (gransdjup_m, 0.0)),
            )
            for namn in ("personbil", "ambulans", "tung_raddningsbil")
        }
        k7 = RuttParametrarK7(
            fordon=fordon_spec,
            entre_gransdjup_m=0.10,
            gangavstand_max_m=50.0,
            gangvag_djup_max_m=0.25,
            gangvag_fara_max_m2_s=0.5,
            insatstidsmal_min={
                "sjukhus": 10.0,
                "vardboende": 10.0,
                "skola": 10.0,
                "forskola": 10.0,
            },
            ar_testvarde=True,
        )
        vag_risk = berakna_vag_kumulativ_risk(
            vagnat,
            kant_djup_per_t,
            k7,
            k7_fordon_typ,
            max_aterkomsttid_ar=max_aterkomsttid_ar,
            tidshorisont_ar=tidshorisont_ar,
            skarp=False,
            tillat_testvarden=True,
        )
        rekommenderade_insatser: list[dict[str, Any]] | None = None
        if antal_insatser_raw > 0 and kant_djup_per_t:
            varsta_t = max(kant_djup_per_t)
            stationer = {"station_0": "n_0_0"}
            adresser = {f"adress_{nid}": nid for nid in sorted(vagnat.noder) if nid != "n_0_0"}
            valda = valj_kritisk_insats_k(
                vagnat,
                stationer,
                adresser,
                t_s=0.0,
                kant_djup=kant_djup_per_t[varsta_t],
                parametrar=k7,
                fordon_typ=k7_fordon_typ,
                k=antal_insatser_raw,
                skarp=False,
                tillat_testvarden=True,
            )
            rekommenderade_insatser = [
                {
                    "kant_id": post.kant_id,
                    "marginalvinst": float(post.marginalvinst),
                    "kumulativ_vinst": float(post.kumulativ_vinst),
                    "vinst_ensam": float(post.vinst_ensam),
                }
                for post in valda
            ]
    except (DynamikFel, RegnFel, RuttParametrarFel, VagNatFel, ValueError) as exc:
        raise FlodenWebbFel(f"Ruttanalysfel: {exc}", status_kod=400) from exc

    features: list[dict[str, Any]] = []
    kanter_ut: list[dict[str, Any]] = []
    for kid in sorted(vag_risk.kanter):
        kr = vag_risk.kanter[kid]
        krit_json = (
            float(kr.kritisk_aterkomsttid_ar)
            if math.isfinite(kr.kritisk_aterkomsttid_ar)
            else None
        )
        kanter_ut.append(
            {
                "kant_id": kr.kant_id,
                "kritisk_aterkomsttid_ar": krit_json,
                "arlig_overskridande_sannolikhet": float(kr.arlig_overskridande_sannolikhet),
                "kumulativ_sannolikhet": float(kr.kumulativ_sannolikhet),
                "max_djup_vid_tmax_m": float(kr.max_djup_vid_tmax_m),
            }
        )
        wgs_coords = [list(koordinat_3011_till_wgs84(e, n)) for e, n in kr.koordinater]
        features.append(
            {
                "type": "Feature",
                "id": kr.kant_id,
                "geometry": {"type": "LineString", "coordinates": wgs_coords},
                "properties": {
                    "kant_id": kr.kant_id,
                    "kritisk_aterkomsttid_ar": krit_json,
                    "kumulativ_sannolikhet": float(kr.kumulativ_sannolikhet),
                    "max_djup_vid_tmax_m": float(kr.max_djup_vid_tmax_m),
                },
            }
        )

    kortid_s = time.perf_counter() - t_start
    manifest = skapa_manifest(
        modul="webb_rutt",
        indata=[
            FilPost(
                roll="bas_recept",
                fil=f"{omrade.omrade_id}/indata/recept.json",
                sha256=omrade.bas_recept_sha256,
            )
        ],
        parametrar={
            "omrade_id": omrade.omrade_id,
            "fordon_typ": fordon_typ,
            "gransdjup_m": gransdjup_m,
            "max_aterkomsttid_ar": max_aterkomsttid_ar,
            "klimatfaktor": klimatfaktor,
            "tidshorisont_ar": tidshorisont_ar,
            "ar_testvarden": True,
        },
        utdata=[],
        matvarden={
            "antal_kanter_med_risk": int(vag_risk.antal_kanter_med_risk),
            "max_kumulativ_kant_sannolikhet": float(vag_risk.max_kumulativ_kant_sannolikhet),
        },
        varningar=["Testvärden och syntetiskt gatunät används (ej skarpa K7/NVDB-data)."],
    )

    svar_rutt: dict[str, Any] = {
        "omrade_id": omrade.omrade_id,
        "fordon_typ": fordon_typ,
        "gransdjup_m": float(gransdjup_m),
        "max_aterkomsttid_ar": float(max_aterkomsttid_ar),
        "klimatfaktor": float(klimatfaktor),
        "tidshorisont_ar": float(tidshorisont_ar),
        "testvarden_anvanda": True,
        "varning": (
            "Beräkningen använder användarangivna testvärden och syntetiskt rutnät "
            "(ej fastställda K7-gränser från räddningstjänst eller NVDB)."
        ),
        "antal_kanter_totalt": len(vag_risk.kanter),
        "antal_kanter_med_risk": int(vag_risk.antal_kanter_med_risk),
        "max_kumulativ_kant_sannolikhet": float(vag_risk.max_kumulativ_kant_sannolikhet),
        "kanter": kanter_ut,
        "vagnat_geojson": {"type": "FeatureCollection", "features": features},
        "kortid_s": float(kortid_s),
        "manifest": manifest.till_dict(),
        "kallor": list(omrade.kallor),
    }
    if rekommenderade_insatser is not None:
        svar_rutt["rekommenderade_insatser"] = rekommenderade_insatser
    return svar_rutt
