"""Lokalt HTTP/JSON-API för Flodens webbklient (T10)."""

from __future__ import annotations

import argparse
import base64
import heapq
import json
import logging
import math
import mimetypes
import os
import tempfile
import threading
import time
import tomllib
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from numpy.typing import NDArray

from buller.optimering import (
    STANDARD_RIKTVARDE_DB,
    BullerOptimeringFel,
    detektera_akustiska_bifurkationer,
    valj_bullerskarmar_k,
)
from dagsljus.horisont import HorisontFel
from dagsljus.intervall import horisont_1d_konvext_holje, kor_monoton_svf_intervall
from dynamik.ensemble import EnsembleResultat, EnsembleScenario, kor_ensemble
from dynamik.handelsestyrd import kor_dynamik_handelsestyrd
from dynamik.intervall import kor_monoton_intervallanalys
from dynamik.nodmodell import DynamikFel, DynamikResultat, EntrePunkt
from dynamik.risk import berakna_kumulativ_oversvamningsrisk
from gemensamt.hash import sha256_bytes, sha256_fil
from gemensamt.konfig import las_konfig
from gemensamt.koordinater import EPSG_INTERN, HOJDSYSTEM
from gemensamt.manifest import KONTRAKT_K0, FilPost, RunManifest, skapa_manifest
from gemensamt.objektlagring import ObjektLagringFel
from gemensamt.regn import (
    KONTRAKT_K4,
    STANDARD_ATERKOMSTTIDER_AR,
    STANDARD_KLIMATFAKTORER,
    STANDARD_VARAKTIGHET_MIN,
    RegnFel,
    lista_regnforval,
    skapa_regn_fran_spec,
)
from geografi.forberaknad_lager import (
    ForberaknadKommunLager,
    ForberaknadLagerFel,
    forberaknad_lager_fran_miljo,
)
from geografi.modell import STANDARD_GEOROT
from karna.korplan import (
    ForhandsgranskningFel,
    ForhandsgranskningResultat,
    forhandsgranska,
)
from konto import Forfragan, KontoAdapter, KontoKonfig, las_konto_konfig
from lapp.experiment import (
    ExperimentAtgarder,
    ExperimentFel,
    ExperimentResultat,
    GrundmodellRattning,
    RattningResultat,
    tillampa_experiment,
    tillampa_grundmodell_rattning,
)
from lapp.fore_efter import ForeEfterResultat, kor_fore_efter
from lapp.kontrakt import (
    KONTRAKT_K3,
    Gatusektion,
    HojdYta,
    LappByggnad,
    LappFel,
    LappGata,
    LappMagasin,
    LappMarkslag,
    ProjektLapp,
    las_gatusektioner_fran_konfig,
)
from luft.kanslighet import kor_monoton_mkn_intervall
from luft.typer import LuftFel
from mark_forluster.koppling import berakna_effektivt_regn_k5
from mark_forluster.parametrar import ForlustFel
from rapport.export import RapportExportFel, generera_rapport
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
from rutt.vagnat import VagKant, VagNat, VagNatFel, VagNod
from sankgraf.bifurkation import (
    STANDARD_K_SIGMA,
    STANDARD_REFERENSREGN_MM,
    detektera_bifurkationer,
)
from sankgraf.fyllning import statisk_fyllning
from sankgraf.hierarki import bygg_sankgraf, sammanfoga_rutor
from sankgraf.takvatten import (
    TakPolygon,
    bygg_takvatten,
    las_takpolygoner,
    med_takvatten,
    med_takvatten_graf,
)
from sankgraf.typer import (
    MARKSLAG_BYGGNAD,
    SankGraf,
    SankGrafFel,
    las_brytlinjer_fran_gpkg,
    las_oppningar_fran_gpkg,
)
from testsvit.k1_io import (
    BrytlinjePost,
    GeoTransformInfo,
    K1FormatFel,
    OppningPost,
    las_geotiff,
    las_regn_csv,
)
from testsvit.korare import Testfall, TestsvitFel, hitta_testfall
from tvad.felindikator import berakna_2d_felindikator
from webb.fel import FlodenWebbFel
from webb.fragor import (
    STANDARD_EXEKUTOR,
    STANDARD_MAX_KO,
    FragaTjanst,
    las_exekutor_lage,
    skriv_atomiskt_text,
)
from webb.kartverktyg import LAGE_IDAG_PREFIX, STANDARD_MAX_2D_CELLER, KartverktygTjanst
from webb.moduler import lista_moduler
from webb.projekt import PROJEKT_ID as PROJEKT_ID_DEMO
from webb.projekt import ProjektTjanst
from webb.projektflytt import flytta_projekt, torrkor_projektflytt
from webb.projektinstallningar import ProjektInstallningarTjanst
from webb.projektkalla import hitta_projektmapp
from webb.projektskapa import ProjektSkapaTjanst
from webb.prov import PREFIX as PROV_PREFIX
from webb.prov import prov_svar
from webb.rapportjobb import RapportJobbTjanst
from webb.rendering import (
    DEFAULT_KALLOR,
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
    VATTEN_MASK_LAGEN,
    VATTEN_MIN_DJUP_STANDARD_M,
    VATTEN_TROSKEL_MAX_M,
    VATTEN_TROSKEL_MIN_M,
)
from webb.subproc_kor import cgroup_minne_grans_mb, disk_ledig_gb, process_rss_mb
from webb.vy3d import Vy3dTjanst

if TYPE_CHECKING:
    from webb.projektkalla import Projektkalla

API_VERSION = "0.1.0"
_ENSEMBLE_FAKTORER: tuple[tuple[str, float, float], ...] = (
    ("p10-låg", 0.85, 2.0),
    ("p25-måttlig", 0.925, 1.0),
    ("p50-median", 1.0, 0.0),
    ("p75-hög", 1.075, 0.0),
    ("p90-extrem", 1.15, 0.0),
)


@dataclass(frozen=True)
class LaddatOmrade:
    """Inläst K1-område redo för lagervisning och simulering."""

    omrade_id: str
    fall: Testfall
    mark_z: NDArray[np.float32]
    osakerhet_z: NDArray[np.float32]
    markslag: NDArray[np.uint8]
    geo: GeoTransformInfo
    brytlinjer: tuple[BrytlinjePost, ...]
    oppningar: tuple[OppningPost, ...]
    regn_tid_s: tuple[float, ...]
    regn_intensitet_mm_h: tuple[float, ...]
    bas_recept_sha256: str
    kallor: tuple[str, ...]
    bas_graf: SankGraf


@dataclass(frozen=True)
class _K1Markmodell:
    """Det analysändpunkterna behöver ur en eller flera K1-mappar: raster, geo och sänkgraf."""

    mark_z: NDArray[np.float32]
    osakerhet_z: NDArray[np.float32]
    markslag: NDArray[np.uint8]
    geo: GeoTransformInfo
    brytlinjer: tuple[BrytlinjePost, ...]
    oppningar: tuple[OppningPost, ...]
    bas_graf: SankGraf
    k1_mapp: Path | None = None
    k1_mappar: tuple[Path, ...] = ()


def _bestam_overlapp_m_rutor(
    rutor: Sequence[Path], geos: Sequence[GeoTransformInfo]
) -> float:
    """Bestämmer gemensamt rutöverlapp (m) ur `recept.json` eller rutornas överlappande ränder."""
    recept_varden: list[float] = []
    for mapp in rutor:
        recept = mapp / "recept.json"
        if not recept.is_file():
            continue
        try:
            data = json.loads(recept.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and "overlapp_m" in data:
            ov = data["overlapp_m"]
            if (
                not isinstance(ov, bool)
                and isinstance(ov, int | float)
                and math.isfinite(float(ov))
            ):
                if float(ov) < 0.0:
                    raise SankGrafFel(f"Ogiltigt overlapp_m ({ov}) i {recept}.")
                recept_varden.append(float(ov))
    if len(recept_varden) == len(rutor) and recept_varden:
        for ov in recept_varden[1:]:
            if not math.isclose(ov, recept_varden[0], rel_tol=0.0, abs_tol=1e-6):
                raise SankGrafFel(
                    f"Oförenliga overlapp_m i rutornas recept.json: {sorted(set(recept_varden))}."
                )
        return recept_varden[0]

    kandidater: list[float] = []
    tol = 1e-6
    for i in range(len(geos)):
        ga = geos[i]
        for j in range(i + 1, len(geos)):
            gb = geos[j]
            if min(ga.y_max, gb.y_max) > max(ga.y_min, gb.y_min) + tol:
                v, o = (ga, gb) if ga.x_min <= gb.x_min else (gb, ga)
                if v.x_min < o.x_min - tol and v.x_max >= o.x_min - tol and v.x_max < o.x_max - tol:
                    kandidater.append(max(0.0, 0.5 * (v.x_max - o.x_min)))
            if min(ga.x_max, gb.x_max) > max(ga.x_min, gb.x_min) + tol:
                s, n = (ga, gb) if ga.y_min <= gb.y_min else (gb, ga)
                if s.y_min < n.y_min - tol and s.y_max >= n.y_min - tol and s.y_max < n.y_max - tol:
                    kandidater.append(max(0.0, 0.5 * (s.y_max - n.y_min)))

    if not kandidater:
        return 0.0
    for ov in kandidater[1:]:
        if not math.isclose(ov, kandidater[0], rel_tol=0.0, abs_tol=1e-6):
            raise SankGrafFel(
                f"Oförenliga rutöverlapp mellan angränsande K1-rutor: {sorted(set(kandidater))}."
            )
    return kandidater[0]


def _las_k1_markmodell(indata: Path, *, takvatten_mapp: Path | None = None) -> _K1Markmodell:
    """Läser en K1-mapp (`mark.tif`, `osakerhet.tif`, `markslag.tif`, valfria gpkg) och bygger
    sänkgrafen. Med `takvatten_mapp` (K1 v2-ruta) tas byggnaderna ur rutans `byggnader.gpkg`, som i
    vattenlösaren (`sankgraf.fyllning.kor_statisk_k1_mapp`); annars ur grafens markslag."""
    mark_raw, geo = las_geotiff(indata / "mark.tif")
    osak_raw, _ = las_geotiff(indata / "osakerhet.tif")
    slag_raw, _ = las_geotiff(indata / "markslag.tif")
    mark_z = np.asarray(mark_raw, dtype=np.float32)
    osak_z = np.asarray(osak_raw, dtype=np.float32)
    markslag = np.asarray(slag_raw, dtype=np.uint8)
    bryt_fil = indata / "brytlinjer.gpkg"
    brytlinjer = tuple(las_brytlinjer_fran_gpkg(bryt_fil)) if bryt_fil.is_file() else ()
    opp_fil = indata / "oppningar.gpkg"
    oppningar = tuple(las_oppningar_fran_gpkg(opp_fil)) if opp_fil.is_file() else ()
    graf = bygg_sankgraf(mark_z, osak_z, markslag, geo, brytlinjer=brytlinjer, oppningar=oppningar)
    return _K1Markmodell(
        mark_z=mark_z,
        osakerhet_z=osak_z,
        markslag=markslag,
        geo=geo,
        brytlinjer=brytlinjer,
        oppningar=oppningar,
        bas_graf=med_takvatten_graf(graf, takvatten_mapp),
        k1_mapp=indata,
        k1_mappar=(indata,),
    )


def _las_k1_markmodell_rutor(rutor: Sequence[Path]) -> _K1Markmodell:
    """Läser en eller flera K1-rutor och sammanfogar till en gemensam sänkgraf med takvatten."""
    if not rutor:
        raise SankGrafFel("Kan inte ladda en tom lista av K1-rutor.")
    if len(rutor) == 1:
        return _las_k1_markmodell(rutor[0], takvatten_mapp=rutor[0])

    rut_data: list[
        tuple[GeoTransformInfo, NDArray[np.float32], NDArray[np.float32], NDArray[np.uint8]]
    ] = []
    geos: list[GeoTransformInfo] = []
    brytlinjer_lista: list[BrytlinjePost] = []
    oppningar_lista: list[OppningPost] = []
    sedda_bryt: set[Any] = set()
    sedda_opp: set[Any] = set()
    tak_per_id: dict[str, TakPolygon] = {}

    for mapp in rutor:
        mark_raw, geo = las_geotiff(mapp / "mark.tif")
        osak_raw, _ = las_geotiff(mapp / "osakerhet.tif")
        slag_raw, _ = las_geotiff(mapp / "markslag.tif")
        geos.append(geo)
        rut_data.append(
            (
                geo,
                np.asarray(mark_raw, dtype=np.float32),
                np.asarray(osak_raw, dtype=np.float32),
                np.asarray(slag_raw, dtype=np.uint8),
            )
        )
        bryt_fil = mapp / "brytlinjer.gpkg"
        if bryt_fil.is_file():
            for b in las_brytlinjer_fran_gpkg(bryt_fil):
                nyckel_b = (b.typ, b.hojd_m, tuple(b.koordinater), b.z_kron_rh2000)
                if nyckel_b not in sedda_bryt:
                    sedda_bryt.add(nyckel_b)
                    brytlinjer_lista.append(b)
        opp_fil = mapp / "oppningar.gpkg"
        if opp_fil.is_file():
            for o in las_oppningar_fran_gpkg(opp_fil):
                nyckel_o = (o.typ, o.bredd_m, o.botten_rh2000, tuple(o.koordinater))
                if nyckel_o not in sedda_opp:
                    sedda_opp.add(nyckel_o)
                    oppningar_lista.append(o)
        bygg_fil = mapp / "byggnader.gpkg"
        if bygg_fil.is_file():
            for tp in las_takpolygoner(bygg_fil):
                tak_per_id.setdefault(tp.byggnad_id, tp)

    overlapp_m = _bestam_overlapp_m_rutor(rutor, geos)
    glob_geo, glob_mark, glob_osak, glob_slag = sammanfoga_rutor(rut_data, overlapp_m=overlapp_m)
    brytlinjer = tuple(brytlinjer_lista)
    oppningar = tuple(oppningar_lista)
    graf = bygg_sankgraf(
        glob_mark,
        glob_osak,
        glob_slag,
        glob_geo,
        brytlinjer=brytlinjer,
        oppningar=oppningar,
    )
    oppning_mask = (
        np.asarray(
            (glob_slag == MARKSLAG_BYGGNAD) & (graf.markslag != MARKSLAG_BYGGNAD),
            dtype=np.bool_,
        )
        if oppningar
        else None
    )
    tak = bygg_takvatten(
        graf.mark_z,
        graf.markslag,
        graf.geo,
        byggnader=tuple(tak_per_id.values()),
        oppning_mask=oppning_mask,
    )
    return _K1Markmodell(
        mark_z=glob_mark,
        osakerhet_z=glob_osak,
        markslag=glob_slag,
        geo=glob_geo,
        brytlinjer=brytlinjer,
        oppningar=oppningar,
        bas_graf=med_takvatten(graf, tak),
        k1_mapp=rutor[0],
        k1_mappar=tuple(rutor),
    )


def _brann_in_byggnader_pa_geo(
    mark_z: NDArray[np.float32],
    geo: GeoTransformInfo,
    byggnader: Sequence[Any],
) -> tuple[NDArray[np.float32], NDArray[np.uint8]]:
    """Bränner in byggnader på godtyckligt rektangulärt `GeoTransformInfo`-rutnät.

    Samma cellcentrum- och takhöjdsregel som `markmodell.hinder_oppningar.brann_in_byggnader`,
    men utan krav på kvadratisk enskild K1-ruta (för flerrutsmosaiker).
    """
    from markmodell.hinder_oppningar import _punkter_i_polygon

    ny_z = np.array(mark_z, dtype=np.float32, copy=True)
    ny_slag = np.zeros(mark_z.shape, dtype=np.uint8)
    if not byggnader:
        return ny_z, ny_slag

    hojd, bredd = int(geo.hojd), int(geo.bredd)
    dx, dy = float(geo.pixelstorlek_x), float(geo.pixelstorlek_y)
    e_min_y, n_min_y = float(geo.x_min), float(geo.y_min)
    e_max_y, n_max_y = float(geo.x_max), float(geo.y_max)
    e_vektor = e_min_y + (np.arange(bredd, dtype=np.float64) + 0.5) * dx
    n_vektor = n_max_y - (np.arange(hojd, dtype=np.float64) + 0.5) * dy

    for post in byggnader:
        byggnad = post.till_byggnad()
        pe = [p[0] for p in byggnad.polygon]
        pn = [p[1] for p in byggnad.polygon]
        b_emin, b_emax = min(pe), max(pe)
        b_nmin, b_nmax = min(pn), max(pn)
        if b_emax < e_min_y or b_emin > e_max_y or b_nmax < n_min_y or b_nmin > n_max_y:
            continue
        kol0 = max(0, int(math.floor((b_emin - e_min_y) / dx)) - 1)
        kol1 = min(bredd, int(math.ceil((b_emax - e_min_y) / dx)) + 1)
        rad0 = max(0, int(math.floor((n_max_y - b_nmax) / dy)) - 1)
        rad1 = min(hojd, int(math.ceil((n_max_y - b_nmin) / dy)) + 1)
        if kol1 <= kol0 or rad1 <= rad0:
            continue
        sub_e, sub_n = np.meshgrid(e_vektor[kol0:kol1], n_vektor[rad0:rad1])
        mask = _punkter_i_polygon(sub_e, sub_n, byggnad.polygon)
        for ring in byggnad.hal:
            mask &= ~_punkter_i_polygon(sub_e, sub_n, ring)
        if not np.any(mask):
            continue
        z_sub = ny_z[rad0:rad1, kol0:kol1]
        slag_sub = ny_slag[rad0:rad1, kol0:kol1]
        nya_bygg_mask = mask & (slag_sub != MARKSLAG_BYGGNAD)
        if byggnad.takhoyd_rh2000 is not None:
            takhoyd = np.float32(byggnad.takhoyd_rh2000)
            z_sub[mask] = np.maximum(z_sub[mask], takhoyd)
        else:
            z_sub[nya_bygg_mask] = z_sub[nya_bygg_mask] + np.float32(byggnad.hinderhojd_m)
        slag_sub[mask] = np.uint8(MARKSLAG_BYGGNAD)

    return ny_z, ny_slag


def _extrakt_svf_terrang_och_byggnader(
    omrade: _K1Markmodell | LaddatOmrade,
) -> tuple[NDArray[np.float64], NDArray[np.float64], NDArray[np.bool_]]:
    """Extraherar `(mark_ren_rh2000_m, byggnadshojd_m, byggnad_mask)` för SVF-intervallanalys.

    K1 v2 (`terrang.tif` + `byggnader.gpkg`, en eller flera rutor): verklig mark utan byggnader
    ur `terrang.tif` och verklig takhöjd över terräng ur `byggnader.gpkg` (utan portar i taket).
    K1 v1 (`mark.tif` + `markslag.tif`): byggnader identifieras med `MARKSLAG_BYGGNAD` (9) och
    lokal markhöjd under byggnader tas från närmaste giltiga markcell.
    Ger tydligt 400-fel om byggnadshöjder saknas eller inte kan bestämmas (aldrig tyst 0 eller
    gissad standardhöjd).
    """
    from scipy import ndimage

    from karna.geometri import GeometriFel, las_terrang
    from karna.geometri.lasa import alla_byggnader

    mark_ra_m = np.asarray(omrade.mark_z, dtype=np.float64)
    markslag = np.asarray(omrade.markslag, dtype=np.uint8)
    slag_bygg_mask = markslag == MARKSLAG_BYGGNAD
    if isinstance(omrade, _K1Markmodell):
        k1_mappar: tuple[Path, ...] = (
            omrade.k1_mappar
            if omrade.k1_mappar
            else ((omrade.k1_mapp,) if omrade.k1_mapp is not None else ())
        )
    else:
        k1_mappar = (omrade.fall.mapp / "indata",)

    har_terr_lista = [(m / "terrang.tif").is_file() for m in k1_mappar]
    har_bygg_lista = [(m / "byggnader.gpkg").is_file() for m in k1_mappar]
    har_nagon_terr = any(har_terr_lista)
    har_alla_terr = bool(k1_mappar) and all(har_terr_lista)
    har_nagon_bygg = any(har_bygg_lista)

    if har_nagon_bygg and not har_alla_terr:
        raise FlodenWebbFel(
            "K1-rutan har byggnader.gpkg men saknar terrang.tif; "
            "byggnadshöjder kan inte bestämmas.",
            status_kod=400,
        )
    if har_nagon_terr and not har_alla_terr:
        raise FlodenWebbFel(
            "Vissa K1-rutor saknar terrang.tif; terränghöjder kan inte sammanfogas för SVF-analys.",
            status_kod=400,
        )

    if har_alla_terr:
        if len(k1_mappar) == 1:
            try:
                terrang_f32, geo_t = las_terrang(k1_mappar[0])
            except GeometriFel as exc:
                raise FlodenWebbFel(
                    f"Kunde inte läsa terrang.tif för SVF-analys: {exc}", status_kod=400
                ) from exc
        else:
            terr_rutor: list[
                tuple[GeoTransformInfo, NDArray[np.float32], NDArray[np.float32], NDArray[np.uint8]]
            ] = []
            geos_t: list[GeoTransformInfo] = []
            try:
                for mapp in k1_mappar:
                    if har_nagon_bygg:
                        t_arr, g_i = las_terrang(mapp)
                    else:
                        t_raw, g_i = las_geotiff(mapp / "terrang.tif")
                        t_arr = np.asarray(t_raw, dtype=np.float32)
                    geos_t.append(g_i)
                    terr_rutor.append(
                        (
                            g_i,
                            t_arr,
                            np.zeros(t_arr.shape, dtype=np.float32),
                            np.zeros(t_arr.shape, dtype=np.uint8),
                        )
                    )
                overlapp_m = _bestam_overlapp_m_rutor(k1_mappar, geos_t)
                geo_t, terrang_f32, _, _ = sammanfoga_rutor(terr_rutor, overlapp_m=overlapp_m)
            except (GeometriFel, K1FormatFel, SankGrafFel, OSError) as exc:
                raise FlodenWebbFel(
                    f"Kunde inte sammanfoga terrang.tif för SVF-analys: {exc}", status_kod=400
                ) from exc
        if (
            terrang_f32.shape != mark_ra_m.shape
            or not math.isclose(geo_t.x_min, omrade.geo.x_min, rel_tol=0.0, abs_tol=1e-6)
            or not math.isclose(geo_t.y_max, omrade.geo.y_max, rel_tol=0.0, abs_tol=1e-6)
        ):
            raise FlodenWebbFel(
                f"terrang.tif ({terrang_f32.shape}) matchar inte mark.tif ({mark_ra_m.shape}).",
                status_kod=400,
            )
        terrang_m = np.asarray(terrang_f32, dtype=np.float64)
        giltig_terr = np.isfinite(terrang_m)
        if not np.any(giltig_terr):
            raise FlodenWebbFel("terrang.tif saknar ändliga höjdvärden.", status_kod=400)
        if not np.all(giltig_terr):
            idx_t: Any = ndimage.distance_transform_edt(
                ~giltig_terr, return_distances=False, return_indices=True
            )
            mark_ren_m = np.asarray(terrang_m[idx_t[0], idx_t[1]], dtype=np.float64)
        else:
            mark_ren_m = terrang_m

        if har_nagon_bygg:
            try:
                byggnader = tuple(alla_byggnader(k1_mappar).values())
            except GeometriFel as exc:
                raise FlodenWebbFel(
                    f"Kunde inte läsa byggnader.gpkg för SVF-analys: {exc}", status_kod=400
                ) from exc
            if np.any(slag_bygg_mask) and not byggnader:
                raise FlodenWebbFel(
                    "Markmodellen innehåller byggnadsceller (markslag 9) men "
                    "byggnader.gpkg saknar byggnader; byggnadshöjder kan inte bestämmas.",
                    status_kod=400,
                )
            dsm_f32, dsm_slag = _brann_in_byggnader_pa_geo(
                mark_ren_m.astype(np.float32),
                geo_t,
                byggnader,
            )
            utanfor_mosaik = (~giltig_terr) & (~np.isfinite(mark_ra_m)) & (~slag_bygg_mask)
            dsm_bygg_mask = (
                np.asarray(dsm_slag, dtype=np.uint8) == MARKSLAG_BYGGNAD
            ) & (~utanfor_mosaik)
            bygg_mask = dsm_bygg_mask | slag_bygg_mask
            if np.any(bygg_mask) and not np.all(giltig_terr[bygg_mask]):
                raise FlodenWebbFel(
                    "terrang.tif saknar ändliga markhöjder under byggnader; "
                    "byggnadshöjder kan inte bestämmas.",
                    status_kod=400,
                )
            diff_m = np.asarray(dsm_f32, dtype=np.float64) - mark_ren_m
            if np.any(bygg_mask) and (
                not np.any(dsm_bygg_mask)
                or not np.all(np.isfinite(diff_m[dsm_bygg_mask]))
                or float(np.max(diff_m[dsm_bygg_mask])) <= 0.0
            ):
                raise FlodenWebbFel(
                    "Byggnadshöjder kunde inte bestämmas ur terrang.tif och byggnader.gpkg "
                    "(saknar positiv takhöjd över terräng).",
                    status_kod=400,
                )
            bygg_hojd_m = np.where(dsm_bygg_mask, np.maximum(diff_m, 0.0), 0.0)
            return mark_ren_m, bygg_hojd_m, bygg_mask

        bygg_mask = slag_bygg_mask
        if np.any(bygg_mask):
            if not np.all(np.isfinite(mark_ra_m[bygg_mask])) or not np.all(giltig_terr[bygg_mask]):
                raise FlodenWebbFel(
                    "Byggnadsceller saknar ändliga höjdvärden i mark.tif eller terrang.tif.",
                    status_kod=400,
                )
            diff_m = mark_ra_m - mark_ren_m
            if float(np.max(diff_m[bygg_mask])) <= 0.0:
                raise FlodenWebbFel(
                    "Byggnadshöjder kunde inte bestämmas ur mark.tif och terrang.tif "
                    "(saknar positiv höjd över terräng).",
                    status_kod=400,
                )
            bygg_hojd_m = np.where(bygg_mask, np.maximum(diff_m, 0.0), 0.0)
        else:
            bygg_hojd_m = np.zeros_like(mark_ren_m)
        return mark_ren_m, bygg_hojd_m, bygg_mask

    # K1 v1 (saknar `terrang.tif` och `byggnader.gpkg`): använd `MARKSLAG_BYGGNAD` (9)
    # och lokal markhöjd ur närmaste giltiga markcell.
    bygg_mask = slag_bygg_mask
    giltig_mark = np.isfinite(mark_ra_m) & (~bygg_mask)
    if not np.any(giltig_mark):
        raise FlodenWebbFel(
            "Markmodellen saknar giltiga markceller för SVF-analys.", status_kod=400
        )
    if not np.all(giltig_mark):
        idx_m: Any = ndimage.distance_transform_edt(
            ~giltig_mark, return_distances=False, return_indices=True
        )
        mark_ren_m = np.asarray(mark_ra_m[idx_m[0], idx_m[1]], dtype=np.float64)
    else:
        mark_ren_m = mark_ra_m

    if np.any(bygg_mask):
        if not np.all(np.isfinite(mark_ra_m[bygg_mask])):
            raise FlodenWebbFel(
                "Byggnadsceller i mark.tif saknar ändliga höjdvärden.", status_kod=400
            )
        diff_m = mark_ra_m - mark_ren_m
        if float(np.max(diff_m[bygg_mask])) <= 0.0:
            raise FlodenWebbFel(
                "Byggnadshöjder kunde inte bestämmas ur mark.tif: byggnadsceller "
                "(markslag 9) saknar positiv höjd över omgivande mark.",
                status_kod=400,
            )
        bygg_hojd_m = np.where(bygg_mask, np.maximum(diff_m, 0.0), 0.0)
    else:
        bygg_hojd_m = np.zeros_like(mark_ren_m)
    return mark_ren_m, bygg_hojd_m, bygg_mask


def _tolka_tal(payload: Mapping[str, Any], namn: str, standard: float) -> float:
    """Ett valfritt tal ur JSON-kroppen: ändligt och minst 0, annars 400 med ett svenskt fel.

    Text och sant/falskt godtas inte som tal (`"2"` och `true` är fel, inte 2 och 1), och
    `NaN`/`Infinity`, som Pythons JSON-läsare släpper igenom, avvisas."""
    if namn not in payload or payload[namn] is None:
        return standard
    varde = payload[namn]
    if isinstance(varde, bool) or not isinstance(varde, int | float):
        raise FlodenWebbFel(f"Fältet '{namn}' ska vara ett tal.")
    try:
        tal = float(varde)
    except OverflowError as exc:
        raise FlodenWebbFel(f"Fältet '{namn}' är för stort för att vara ett tal.") from exc
    if not math.isfinite(tal):
        raise FlodenWebbFel(f"Fältet '{namn}' ska vara ett ändligt tal, inte NaN eller oändligt.")
    if tal < 0.0:
        raise FlodenWebbFel(f"Fältet '{namn}' får inte vara negativt (fick {tal:g}).")
    return tal


def _tolka_heltal(payload: Mapping[str, Any], namn: str, standard: int, lo: int, hi: int) -> int:
    """Ett valfritt heltal i [lo, hi] ur JSON-kroppen (som `_tolka_tal`, men utan decimaler)."""
    v = _tolka_tal(payload, namn, float(standard))
    if v != int(v) or not lo <= v <= hi:
        raise FlodenWebbFel(f"Fältet '{namn}' ska vara ett heltal mellan {lo} och {hi}.")
    return int(v)


def _json_svar(status_kod: int, payload: Mapping[str, Any]) -> tuple[int, dict[str, str], bytes]:
    kropp = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": str(len(kropp)),
        "Cache-Control": "no-store",
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type",
    }
    return status_kod, headers, kropp


def _skapa_ensemble_scenarier(
    regn_tid_s: tuple[float, ...],
    regn_intensitet_mm_h: tuple[float, ...],
) -> list[EnsembleScenario]:
    scenarier: list[EnsembleScenario] = []
    for namn, faktor, initial_mm in _ENSEMBLE_FAKTORER:
        skalad = [float(v) * faktor for v in regn_intensitet_mm_h]
        scenarier.append(
            EnsembleScenario(
                scenario_id=namn,
                regn_tid_s=regn_tid_s,
                regn_intensitet_mm_h=skalad,
                avrinning_faktor=1.0,
                initial_forlust_mm=initial_mm,
            )
        )
    return scenarier


def _raster_statistik(djup_m: NDArray[np.floating[Any]], geo: GeoTransformInfo) -> dict[str, float]:
    arr = np.asarray(djup_m, dtype=np.float64)
    giltig = np.isfinite(arr)
    if not np.any(giltig):
        return {"max_djup_m": 0.0, "medel_djup_m": 0.0, "oversvammad_area_m2": 0.0}
    cell_area = float(geo.pixelstorlek_x) * float(geo.pixelstorlek_y)
    oversvammade = int(np.sum(giltig & (arr > 0.01)))
    return {
        "max_djup_m": float(np.max(arr[giltig])),
        "medel_djup_m": float(np.mean(arr[giltig])),
        "oversvammad_area_m2": float(oversvammade) * cell_area,
    }


def _tolka_regnserie(
    kropp: Mapping[str, Any],
    standard_tid: tuple[float, ...],
    standard_intensitet: tuple[float, ...],
) -> tuple[tuple[float, ...], tuple[float, ...], dict[str, Any]]:
    """Tolkar regn från förval (`regn_id`), återkomsttid, explicit serie eller blockregn."""
    raw_regn_id = kropp.get("regn_id")
    raw_aterkomst = kropp.get("aterkomsttid_ar")
    if (isinstance(raw_regn_id, str) and raw_regn_id.strip()) or raw_aterkomst is not None:
        regn_id_val = (
            raw_regn_id.strip() if isinstance(raw_regn_id, str) and raw_regn_id.strip() else None
        )
        aterkomst_val = float(raw_aterkomst) if raw_aterkomst is not None else None
        raw_kf = kropp.get("klimatfaktor")
        kf_val = float(raw_kf) if raw_kf is not None else 1.0
        raw_var_min = kropp.get("varaktighet_min")
        var_min_val = float(raw_var_min) if raw_var_min is not None else STANDARD_VARAKTIGHET_MIN
        raw_typ = kropp.get("regntyp") or kropp.get("typ")
        typ_val = str(raw_typ).strip().lower() if raw_typ is not None else "cds"
        try:
            serie = skapa_regn_fran_spec(
                regn_id=regn_id_val,
                aterkomsttid_ar=aterkomst_val,
                klimatfaktor=kf_val,
                varaktighet_min=var_min_val,
                typ=typ_val,
            )
        except RegnFel as exc:
            raise FlodenWebbFel(f"Ogiltig regnspecifikation: {exc}") from exc
        meta: dict[str, Any] = {
            "regn_id": serie.regn_id,
            "namn": serie.namn,
            "total_djup_mm": float(serie.total_djup_mm),
            "max_intensitet_mm_h": float(serie.max_intensitet_mm_h),
            "klimatfaktor": float(serie.klimatfaktor),
            "aterkomsttid_ar": (
                float(serie.aterkomsttid_ar) if serie.aterkomsttid_ar is not None else None
            ),
            "statistikkalla": serie.statistikkalla,
        }
        return serie.tid_s, serie.intensitet_mm_h, meta

    if "regn_tid_s" in kropp or "regn_intensitet_mm_h" in kropp:
        raw_t = kropp.get("regn_tid_s")
        raw_i = kropp.get("regn_intensitet_mm_h")
        if not isinstance(raw_t, list) or not isinstance(raw_i, list):
            raise FlodenWebbFel("'regn_tid_s' och 'regn_intensitet_mm_h' måste vara listor.")
        if len(raw_t) != len(raw_i) or len(raw_t) < 2:
            raise FlodenWebbFel("Regntidsserien måste ha minst 2 tidpunkter och lika längd.")
        tider = tuple(float(x) for x in raw_t)
        intensiteter = tuple(float(x) for x in raw_i)
        return tider, intensiteter, {}

    has_i = "intensitet_mm_h" in kropp and kropp["intensitet_mm_h"] is not None
    has_d = "varaktighet_s" in kropp and kropp["varaktighet_s"] is not None
    if not has_i and not has_d:
        return standard_tid, standard_intensitet, {}

    intensitet = float(kropp["intensitet_mm_h"]) if has_i else float(standard_intensitet[0])
    varaktighet = (
        float(kropp["varaktighet_s"]) if has_d else float(standard_tid[-1] - standard_tid[0])
    )
    if not math.isfinite(intensitet) or intensitet < 0.0:
        raise FlodenWebbFel(f"Ogiltig intensitet_mm_h: {intensitet!r} (måste vara >= 0).")
    if not math.isfinite(varaktighet) or varaktighet <= 0.0:
        raise FlodenWebbFel(f"Ogiltig varaktighet_s: {varaktighet!r} (måste vara > 0).")
    return (0.0, varaktighet), (intensitet, intensitet), {}


def _tolka_forluster(
    kropp: Mapping[str, Any],
) -> tuple[str | None, str, bool, float]:
    """Tolkar valfria T06 markförlustparametrar (`forluster` eller `jordart`)."""
    raw_forl = kropp.get("forluster")
    if raw_forl is None:
        raw_jord = kropp.get("jordart")
        if not isinstance(raw_jord, str) or not raw_jord.strip():
            return None, "normal", False, 2.0
        return (
            raw_jord.strip(),
            str(kropp.get("grundvatten", "normal")).strip().lower(),
            bool(kropp.get("tjale", False)),
            float(kropp.get("initial_mm", 2.0)),
        )

    if not isinstance(raw_forl, Mapping):
        raise FlodenWebbFel("'forluster' måste vara ett JSON-objekt.")
    if raw_forl.get("aktivera") is False:
        return None, "normal", False, 2.0
    raw_jord = raw_forl.get("jordart")
    if not isinstance(raw_jord, str) or not raw_jord.strip():
        return None, "normal", False, 2.0
    return (
        raw_jord.strip(),
        str(raw_forl.get("grundvatten", "normal")).strip().lower(),
        bool(raw_forl.get("tjale", False)),
        float(raw_forl.get("initial_mm", 2.0)),
    )


def _bygg_projektlapp_fran_payload(
    kropp: Mapping[str, Any],
    bas_recept_sha256: str,
) -> ProjektLapp | None:
    """Bygger en K3/v1 `ProjektLapp` från JSON-kropp, eller `None` om ingen lapp skickats."""
    raw_lapp = kropp.get("lapp")
    lapp_data: Mapping[str, Any] = raw_lapp if isinstance(raw_lapp, Mapping) else kropp

    hojdytor: list[HojdYta] = []
    landxml_raw = lapp_data.get("landxml")
    if isinstance(landxml_raw, str) and landxml_raw.strip():
        ordning = str(lapp_data.get("koordinat_ordning", "NEZ"))
        hojdytor.append(
            HojdYta(
                yta_id="webb-landxml-1",
                landxml=landxml_raw,
                koordinat_ordning=ordning,
            )
        )

    for idx, item in enumerate(lapp_data.get("hojdytor", []) or []):
        if isinstance(item, Mapping):
            kopia = dict(item)
            kopia.setdefault("yta_id", f"yta-{idx + 1}")
            hojdytor.append(HojdYta.fran_dict(kopia))
        else:
            raise FlodenWebbFel("Poster i 'hojdytor' måste vara JSON-objekt.")

    gator: list[LappGata] = []
    for idx, item in enumerate(lapp_data.get("gator", []) or []):
        if not isinstance(item, Mapping):
            raise FlodenWebbFel("Poster i 'gator' måste vara JSON-objekt.")
        kopia = dict(item)
        kopia.setdefault("gata_id", f"gata-{idx + 1}")
        kopia.setdefault("sektion", "standard-12m")
        gator.append(LappGata.fran_dict(kopia))

    byggnader: list[LappByggnad] = []
    for idx, item in enumerate(lapp_data.get("byggnader", []) or []):
        if not isinstance(item, Mapping):
            raise FlodenWebbFel("Poster i 'byggnader' måste vara JSON-objekt.")
        kopia = dict(item)
        kopia.setdefault("byggnad_id", f"byggnad-{idx + 1}")
        if (
            "entre_punkt" not in kopia
            and isinstance(kopia.get("polygon"), list)
            and kopia["polygon"]
        ):
            pts = kopia["polygon"]
            mean_e = sum(float(p[0]) for p in pts) / len(pts)
            mean_n = sum(float(p[1]) for p in pts) / len(pts)
            kopia["entre_punkt"] = [mean_e, mean_n]
        byggnader.append(LappByggnad.fran_dict(kopia))

    magasin: list[LappMagasin] = []
    for idx, item in enumerate(lapp_data.get("magasin", []) or []):
        if not isinstance(item, Mapping):
            raise FlodenWebbFel("Poster i 'magasin' måste vara JSON-objekt.")
        kopia = dict(item)
        kopia.setdefault("magasin_id", f"magasin-{idx + 1}")
        magasin.append(LappMagasin.fran_dict(kopia))

    markslag_andringar: list[LappMarkslag] = []
    for idx, item in enumerate(lapp_data.get("markslag", []) or []):
        if not isinstance(item, Mapping):
            raise FlodenWebbFel("Poster i 'markslag' måste vara JSON-objekt.")
        kopia = dict(item)
        kopia.setdefault("omrade_id", f"markslag-{idx + 1}")
        markslag_andringar.append(LappMarkslag.fran_dict(kopia))

    if not (hojdytor or gator or byggnader or magasin or markslag_andringar):
        return None

    lapp_id = str(lapp_data.get("lapp_id") or "webb-lapp-1")
    return ProjektLapp(
        lapp_id=lapp_id,
        bas_recept=(bas_recept_sha256,),
        hojdytor=tuple(hojdytor),
        byggnader=tuple(byggnader),
        gator=tuple(gator),
        magasin=tuple(magasin),
        markslag_andringar=tuple(markslag_andringar),
        beskrivning=str(lapp_data.get("beskrivning", "Skapad via Flodens webbklient")),
    )


def _kopiera_entreer_fran_payload(kropp: Mapping[str, Any]) -> list[EntrePunkt]:
    raw = kropp.get("grann_entreer")
    if not raw:
        return []
    if not isinstance(raw, list):
        raise FlodenWebbFel("'grann_entreer' måste vara en lista.")
    ut: list[EntrePunkt] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise FlodenWebbFel("Varje post i 'grann_entreer' måste vara ett JSON-objekt.")
        for falt in ("e_m", "n_m"):
            if falt not in item:
                raise FlodenWebbFel(f"grann_entreer[{idx}] saknar '{falt}'.")
        ut.append(
            EntrePunkt(
                entre_id=str(item.get("entre_id", f"grann-entre-{idx + 1}")),
                e_m=float(item["e_m"]),
                n_m=float(item["n_m"]),
                gransdjup_m=float(item.get("gransdjup_m", 0.10)),
            )
        )
    return ut


def _ensemble_payload(
    ens: EnsembleResultat,
    geo: GeoTransformInfo,
    *,
    max_skala_m: float = 0.5,
) -> dict[str, Any]:
    p10 = ens.max_djup_percentiler_m[10.0]
    p50 = ens.max_djup_percentiler_m[50.0]
    p90 = ens.max_djup_percentiler_m[90.0]
    return {
        "percentiler": [10, 50, 90],
        "antal_scenarier": len(ens.scenarier),
        "max_volymfel_rel": float(ens.max_volymfel_rel),
        "total_kortid_s": float(ens.total_kortid_s),
        "p10": {
            **rendera_djup_png_base64(p10, max_skala_m=max_skala_m),
            **_raster_statistik(p10, geo),
        },
        "p50": {
            **rendera_djup_png_base64(p50, max_skala_m=max_skala_m),
            **_raster_statistik(p50, geo),
        },
        "p90": {
            **rendera_djup_png_base64(p90, max_skala_m=max_skala_m),
            **_raster_statistik(p90, geo),
        },
    }


STANDARD_FRAGEMAPP = "exempel/fragor"
STANDARD_CACHEMAPP = "data/cache/karna"
STANDARD_KORNINGSMAPP = "data/cache/webb/korningar"
STANDARD_DEMOMAPP = "data/demo/varld"
STANDARD_KLIENTMAPP = "webb/dist"
STANDARD_KARTVERKTYGSMAPP = "data/lokal/kartverktyg"
STANDARD_DATAMAPPAR = ["data/lokal"]


STANDARD_RAPPORTMAPP = "data/lokal/rapporter"
STANDARD_PROJEKTMAPP = "data/lokal/projekt"
"""Kommunprojekten (`floden projekt skapa`); deras `fragor/` syns i frågelistan."""


def _rapportmapp(konfig_fil: Path, rapportmapp: str | Path | None) -> Path:
    """Rapportmappen: argument > `[webb] rapportmapp` > data/lokal/rapporter (från repots rot)."""
    rot = konfig_fil.resolve().parent
    if rapportmapp is None:
        webb: dict[str, Any] = {}
        if konfig_fil.is_file():
            with konfig_fil.open("rb") as fh:
                webb = dict(tomllib.load(fh).get("webb", {}))
        rapportmapp = webb.get("rapportmapp", STANDARD_RAPPORTMAPP)
    p = Path(rapportmapp)
    return p if p.is_absolute() else rot / p


def _cachemapp_sokvag(konfig_fil: Path, cachemapp: str | Path | None) -> Path:
    """Cachemappen: argument > `[webb] cachemapp` > data/cache/karna (utan att skapa katalog)."""
    rot = konfig_fil.resolve().parent
    if cachemapp is None:
        webb: dict[str, Any] = {}
        if konfig_fil.is_file():
            with konfig_fil.open("rb") as fh:
                webb = dict(tomllib.load(fh).get("webb", {}))
        cachemapp = webb.get("cachemapp", STANDARD_CACHEMAPP)
    p = Path(cachemapp)
    return p if p.is_absolute() else rot / p


def _skapa_fragetjanst(
    konfig_fil: Path,
    fragemappar: Sequence[str | Path] | None,
    cachemapp: str | Path | None,
    korningsmapp: str | Path | None,
    projektmapp: str | Path | None = None,
) -> FragaTjanst:
    """Sökvägar: argument > miljövariabeln `FLODEN_FRAGEMAPPAR` > `[webb]` i konfigurationen.

    Relativa sökvägar räknas från konfigurationsfilens katalog (repots rot).
    """
    rot = konfig_fil.resolve().parent
    webb: dict[str, Any] = {}
    if konfig_fil.is_file():
        with konfig_fil.open("rb") as fh:
            webb = dict(tomllib.load(fh).get("webb", {}))
    if fragemappar is None:
        miljo = os.environ.get("FLODEN_FRAGEMAPPAR")
        if miljo:
            fragemappar = [m for m in miljo.split(os.pathsep) if m]
        else:
            fragemappar = list(webb.get("fragemappar", [STANDARD_FRAGEMAPP]))

    def abs_(p: str | Path) -> Path:
        pp = Path(p)
        return pp if pp.is_absolute() else rot / pp

    raw_max_ko = os.environ.get("FLODEN_MAX_KO") or webb.get("max_ko", STANDARD_MAX_KO)
    try:
        max_ko = int(raw_max_ko)
    except (TypeError, ValueError):
        max_ko = STANDARD_MAX_KO
    if max_ko < 0:
        max_ko = STANDARD_MAX_KO

    return FragaTjanst(
        rot=rot,
        fragemappar=[abs_(m) for m in fragemappar],
        cachemapp=abs_(cachemapp or webb.get("cachemapp", STANDARD_CACHEMAPP)),
        korningsmapp=abs_(korningsmapp or webb.get("korningsmapp", STANDARD_KORNINGSMAPP)),
        demomapp=abs_(webb.get("demomapp", STANDARD_DEMOMAPP)),
        projektrot=abs_(projektmapp or STANDARD_PROJEKTMAPP),
        max_ko=max_ko,
    )


def _skapa_kartverktyg(
    konfig_fil: Path,
    fragor: FragaTjanst,
    mapp: str | Path | None,
    datamappar: Sequence[str | Path] | None,
    tillat_loopback: bool,
    geomapp: Path | None = None,
    kraver_registerid: bool = False,
    forberaknad_lager: ForberaknadKommunLager | None = None,
    max_2d_celler: int | None = None,
) -> KartverktygTjanst:
    """Kartverktyget: lokal mapp för scenarier och ritade frågor (inte i git) och datamappar."""
    rot = konfig_fil.resolve().parent
    webb: dict[str, Any] = {}
    if konfig_fil.is_file():
        with konfig_fil.open("rb") as fh:
            webb = dict(tomllib.load(fh).get("webb", {}))

    def abs_(p: str | Path) -> Path:
        pp = Path(p).expanduser()
        return pp if pp.is_absolute() else rot / pp

    if datamappar is None:
        miljo = os.environ.get("FLODEN_DATAMAPPAR")
        datamappar = (
            [m for m in miljo.split(os.pathsep) if m]
            if miljo
            else list(webb.get("datamappar", STANDARD_DATAMAPPAR))
        )
    eff_max_2d = (
        max_2d_celler
        if max_2d_celler is not None
        else int(webb.get("max_2d_celler", STANDARD_MAX_2D_CELLER))
    )
    return KartverktygTjanst(
        fragor,
        abs_(mapp or webb.get("kartverktygsmapp", STANDARD_KARTVERKTYGSMAPP)),
        datamappar=[abs_(m) for m in datamappar],
        tillat_loopback=tillat_loopback,
        geomapp=geomapp,
        kraver_registerid=kraver_registerid,
        forberaknad_lager=forberaknad_lager,
        max_2d_celler=eff_max_2d,
    )


def _binart_svar(
    status_kod: int, innehall: bytes, content_type: str
) -> tuple[int, dict[str, str], bytes]:
    return (
        status_kod,
        {
            "Content-Type": content_type,
            "Content-Length": str(len(innehall)),
            "Cache-Control": "no-store",
            "Access-Control-Allow-Origin": "*",
        },
        innehall,
    )


class FlodenApiApp:
    """Testbar applikationsrouter för Flodens lokala webb-API (T10)."""

    def __init__(
        self,
        *,
        testsvit_rot: str | Path | None = None,
        konfig_fil: str | Path = "config.toml",
        fragemappar: Sequence[str | Path] | None = None,
        cachemapp: str | Path | None = None,
        korningsmapp: str | Path | None = None,
        konto: KontoAdapter | None = None,
        klientmapp: str | Path | None = None,
        kartverktygsmapp: str | Path | None = None,
        datamappar: Sequence[str | Path] | None = None,
        tillat_loopback_underlag: bool = False,
        rapportmapp: str | Path | None = None,
        geomapp: str | Path | None = None,
        projektmapp: str | Path | None = None,
        forberaknad_lager: ForberaknadKommunLager | None = None,
        max_2d_celler: int | None = None,
    ) -> None:
        self.rapportmapp = _rapportmapp(Path(konfig_fil), rapportmapp)
        _rot = Path(konfig_fil).resolve().parent

        def _abs(p: str | Path) -> Path:
            return Path(p) if Path(p).is_absolute() else _rot / p

        self.geomapp = _abs(geomapp or STANDARD_GEOROT)
        self.projektmapp = _abs(projektmapp or STANDARD_PROJEKTMAPP)
        self._forberaknad_lager: ForberaknadKommunLager | None = forberaknad_lager
        self._forberaknad_lager_inlast = forberaknad_lager is not None
        self._projektskapa: ProjektSkapaTjanst | None = None
        self._projektinst: ProjektInstallningarTjanst | None = None
        self._rapportjobb: RapportJobbTjanst | None = None
        self._kartkonfig = (kartverktygsmapp, datamappar, tillat_loopback_underlag)
        self._max_2d_celler = max_2d_celler
        self._kartverktyg: KartverktygTjanst | None = None
        self._vy3d: Vy3dTjanst | None = None
        self.konfig_fil = Path(konfig_fil)
        self.testsvit_rot = _testsvitrot(self.konfig_fil, testsvit_rot)
        self.konto = konto if konto is not None else _skapa_konto(self.konfig_fil)
        self.klientmapp = _klientmapp(self.konfig_fil, klientmapp)
        self._cachemapp_sokvag = _cachemapp_sokvag(self.konfig_fil, cachemapp)
        self._fragekonfig = (fragemappar, cachemapp, korningsmapp)
        self._fragor: FragaTjanst | None = None
        self._lock = threading.Lock()
        self._sektioner_lock = threading.Lock()
        self._omrade_cache: dict[str, LaddatOmrade] = {}
        self._projektmodell_cache: dict[
            tuple[str, tuple[tuple[str, int], ...]], _K1Markmodell
        ] = {}
        self._sektioner_cache: dict[str, Gatusektion] | None = None
        self._sektioner_snapshot: list[dict[str, Any]] | None = None
        from webb.cad_buller_api import BullerLagerCache
        from webb.gyf_utci import VarmestressLagerCache

        self._varmestress_lager = VarmestressLagerCache()
        self._buller_lager = BullerLagerCache()

    def stang(self) -> None:
        """Stänger bakgrundsexekutorer i `FragaTjanst` och ev. `RapportJobbTjanst` rent."""
        with self._lock:
            fragor = self._fragor
            rapportjobb = self._rapportjobb
        if fragor is not None:
            fragor.stang()
        if rapportjobb is not None:
            stang_rj = getattr(rapportjobb, "stang", None)
            if callable(stang_rj):
                stang_rj()

    def _kartverktyg_fragedir(self) -> Path:
        """Kartverktygets egen frågemapp (`demokvarteret`), utan att initiera tjänsten."""
        if self._kartverktyg is not None:
            return self._kartverktyg.fragedir
        rot = self.konfig_fil.resolve().parent
        mapp_cfg = self._kartkonfig[0]
        if mapp_cfg is None:
            webb_cfg: dict[str, Any] = {}
            if self.konfig_fil.is_file():
                with self.konfig_fil.open("rb") as fh:
                    webb_cfg = dict(tomllib.load(fh).get("webb", {}))
            mapp_cfg = webb_cfg.get("kartverktygsmapp", STANDARD_KARTVERKTYGSMAPP)
        pp = Path(mapp_cfg).expanduser()
        bas = pp if pp.is_absolute() else rot / pp
        return bas / "fragor"

    @property
    def fragor(self) -> FragaTjanst:
        """Tjänsten för K20-frågor. Skapas vid första användning (inga kataloger vid start)."""
        with self._lock:
            if self._fragor is None:
                self._fragor = _skapa_fragetjanst(
                    self.konfig_fil, *self._fragekonfig, projektmapp=self.projektmapp
                )
            return self._fragor

    @property
    def forberaknad_lager(self) -> ForberaknadKommunLager | None:
        """Läs- och LRU-cache-klient för förberäknade kommunrutor i S3, eller None om ej aktiv."""
        with self._lock:
            if not self._forberaknad_lager_inlast:
                rot = self.konfig_fil.resolve().parent
                konfig_dict: Mapping[str, Any] | None = None
                if self.konfig_fil.is_file():
                    lokal = rot / "config.local.toml"
                    konfig_dict = las_konfig(self.konfig_fil, lokal)
                self._forberaknad_lager = forberaknad_lager_fran_miljo(
                    cache_rot=None,
                    konfig=konfig_dict,
                    bas_rot=rot,
                )
                self._forberaknad_lager_inlast = True
            return self._forberaknad_lager

    def forberaknade_geografier(self) -> dict[str, Any]:
        """Svar för `GET /api/geografi/forberaknade`: kommuner med förberäknade GPU-rutor."""
        lager = self.forberaknad_lager
        if lager is None:
            return {"s3_aktiv": False, "kommuner": []}
        try:
            kommuner = [
                {"kommun": kommun, "antal_rutor": len(lager.lista_rutor(kommun))}
                for kommun in lager.lista_kommuner()
            ]
        except (ForberaknadLagerFel, ObjektLagringFel) as exc:
            raise FlodenWebbFel(
                f"Kunde inte läsa förberäknade geografier: {exc}", status_kod=502
            ) from exc
        return {"s3_aktiv": True, "kommuner": kommuner}

    @property
    def kartverktyg(self) -> KartverktygTjanst:
        """Kartverktyget (rita planförslag). Skapas vid första användning."""
        fragor = self.fragor
        forb = self.forberaknad_lager
        with self._lock:
            if self._kartverktyg is None:
                self._kartverktyg = _skapa_kartverktyg(
                    self.konfig_fil,
                    fragor,
                    *self._kartkonfig,
                    geomapp=self.geomapp,
                    kraver_registerid=self.konto.aktiv,
                    forberaknad_lager=forb,
                    max_2d_celler=self._max_2d_celler,
                )
            return self._kartverktyg

    @property
    def vy3d(self) -> Vy3dTjanst:
        """3D-vyns buffertar (terräng, byggnader, resultat). Skapas vid första användning."""
        kv = self.kartverktyg
        fragor = self.fragor
        with self._lock:
            if self._vy3d is None:
                self._vy3d = Vy3dTjanst(fragor, kv)
            return self._vy3d

    @property
    def projekt_skapa(self) -> ProjektSkapaTjanst:
        """Geografier och nya projekt (`/api/geografier`, `POST /api/projekt`, MCP)."""
        with self._lock:
            if self._projektskapa is None:
                self._projektskapa = ProjektSkapaTjanst(
                    self, geomapp=self.geomapp, projektmapp=self.projektmapp
                )
            return self._projektskapa

    @property
    def projekt_installningar(self) -> ProjektInstallningarTjanst:
        """Byta namn på och radera ett projekt (`/api/projekt/<id>/namn` och `/radera`)."""
        with self._lock:
            if self._projektinst is None:
                self._projektinst = ProjektInstallningarTjanst(self)
            return self._projektinst

    @property
    def rapportjobb(self) -> RapportJobbTjanst:
        """Rapporter som skapas i webben, som jobb med status (K48)."""
        with self._lock:
            if self._rapportjobb is None:
                self._rapportjobb = RapportJobbTjanst(self)
            return self._rapportjobb

    def rapporter_for(self, projekt_id: str) -> list[dict[str, Any]]:
        """Projektets rapporter (R1) med kontrollens utfall och nedladdningsbara filer."""
        from rapport.skissrapport import RapportArkiv, sammanfattning

        arkiv = RapportArkiv(self.rapportmapp)
        return [sammanfattning(r, arkiv) for r in arkiv.lista(projekt_id)]

    def rapport_innehall(self, projekt_id: str, rapport_id: str) -> dict[str, Any]:
        """En rapports rubriker, påståenden och kontrollpunkter (förhandsvisning i webben)."""
        from rapport.skissrapport import RapportArkiv, RapportFel
        from webb.rapportvy import rapport_innehall

        arkiv = RapportArkiv(self.rapportmapp)
        try:
            r = arkiv.las(rapport_id)
        except RapportFel as exc:
            raise FlodenWebbFel(str(exc), status_kod=404) from exc
        if r.projekt != projekt_id:
            raise FlodenWebbFel("Rapporten hör inte till projektet.", status_kod=404)
        return rapport_innehall(r, arkiv)

    def fragekatalog(self, query: Mapping[str, list[str]]) -> dict[str, Any]:
        """Svar för `GET /api/fragekatalog`: katalogens frågor med vad Floden kan belägga (R2).

        Filter (valfria): `omrade`, `villkor` (kommaseparerat), `text`, `ids` (kommaseparerat)."""
        from rapport.fragekatalog import Fragekatalog, FragekatalogFel, fraga_med_formaga

        fil = self.konfig_fil.resolve().parent / "docs" / "utredningar-stockholm" / "fragor.json"
        try:
            katalog = Fragekatalog.las_alla(fil) if fil.is_file() else Fragekatalog.las_alla()
        except FragekatalogFel as exc:
            raise FlodenWebbFel(str(exc), status_kod=500) from exc

        def lista(namn: str) -> list[str] | None:
            v = [x.strip() for d in query.get(namn, []) for x in d.split(",") if x.strip()]
            return v or None

        text = (query.get("text") or [""])[0]
        fragor = katalog.sok(
            omrade=(query.get("omrade") or [""])[0] or None,
            villkor=lista("villkor"),
            text=text or None,
            ids=lista("ids"),
        )
        return {
            "antal": len(fragor),
            "granskningsdatum": katalog.granskningsdatum,
            "fragor": [fraga_med_formaga(f) for f in fragor],
            "anmarkning": "Katalogen är redaktionellt underlag sammanställt med AI-stöd och ska "
            "granskas; val av regel och bedömning avgörs per ärende.",
        }

    def rapportfil(
        self, projekt_id: str, rapport_id: str, fmt: str
    ) -> tuple[int, dict[str, str], bytes]:
        """Den senast exporterade Word- eller PDF-filen (oförändrad sedan exporten)."""
        from rapport.skissrapport import RapportArkiv, RapportFel

        typer = {
            "word": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "pdf": "application/pdf",
        }
        # `pdf-bilaga` och `word-bilaga` ger den tekniska bilagan, som är ett eget dokument
        bilaga = fmt.endswith("-bilaga")
        fmt = fmt.removesuffix("-bilaga")
        if fmt not in typer:
            raise FlodenWebbFel("Formatet ska vara 'word' eller 'pdf'.", status_kod=404)
        arkiv = RapportArkiv(self.rapportmapp)
        try:
            r = arkiv.las(rapport_id)
        except RapportFel as exc:
            raise FlodenWebbFel(str(exc), status_kod=404) from exc
        if r.projekt != projekt_id:
            raise FlodenWebbFel("Rapporten hör inte till projektet.", status_kod=404)
        fil = arkiv.exportfil(r, fmt, bilaga=bilaga)
        if fil is None:
            raise FlodenWebbFel(
                f"Rapporten har ingen giltig {fmt}-export{' av bilagan' if bilaga else ''} "
                "(exportera efter en godkänd kontroll).",
                status_kod=404,
            )
        status, headers, kropp = _binart_svar(200, fil.read_bytes(), typer[fmt])
        headers["Content-Disposition"] = f'attachment; filename="{fil.name}"'
        return status, headers, kropp

    @property
    def projekt(self) -> ProjektTjanst:
        """Demokvarteret och geografiprojekt (ur demokörningarna och kartverktyget)."""
        return ProjektTjanst(self.fragor, kartverktyg=lambda: self.kartverktyg)

    def _demo_moduler(self) -> set[str]:
        """Domäner (modulnamn) som är förkörda i demon, ur demons översikt och frågornas lösare."""
        demo = self.fragor.demo()
        if not demo.get("finns"):
            return set()
        ut: set[str] = set()
        for ref, del_ in demo.get("delar", {}).items():
            if not isinstance(del_, dict) or "korning_id" not in del_:
                continue
            try:
                fraga = self.fragor.hamta_fraga(ref)
            except FlodenWebbFel:
                continue
            ut.update(a["doman"] for a in fraga.get("analyser", []) if a.get("doman"))
        return ut

    def hamta_sektioner(self) -> dict[str, Gatusektion]:
        """Läser gatusektioner från `config.toml` med separat lås och låsfri snabbväg."""
        cachad = self._sektioner_cache
        if cachad is not None:
            return cachad
        with self._sektioner_lock:
            if self._sektioner_cache is None:
                if self.konfig_fil.is_file():
                    sektioner = las_gatusektioner_fran_konfig(self.konfig_fil)
                else:
                    sektioner = {}
                self._sektioner_snapshot = [
                    sek.till_dict() for _, sek in sorted(sektioner.items())
                ]
                self._sektioner_cache = sektioner
            return self._sektioner_cache

    def _upptack_omraden(self) -> dict[str, Testfall]:
        try:
            fall_lista = hitta_testfall(self.testsvit_rot)
        except TestsvitFel as exc:
            raise FlodenWebbFel(f"Kunde inte läsa testsviten: {exc}", status_kod=500) from exc

        tillgangliga: dict[str, Testfall] = {}
        for fall in fall_lista:
            mark_fil = fall.mapp / "indata" / "mark.tif"
            if mark_fil.is_file():
                tillgangliga[fall.mapp.name] = fall
        return tillgangliga

    def ladda_omrade(self, omrade_id: str) -> LaddatOmrade:
        """Läser in och cachar K1-markmodell och sänkgraf för ett område."""
        with self._lock:
            if omrade_id in self._omrade_cache:
                return self._omrade_cache[omrade_id]

        katalog = self._upptack_omraden()
        fall = katalog.get(omrade_id)
        if fall is None:
            for kandidat in katalog.values():
                if kandidat.id.upper() == omrade_id.upper():
                    fall = kandidat
                    omrade_id = kandidat.mapp.name
                    break
        if fall is None:
            raise FlodenWebbFel(
                f"Okänt område '{omrade_id}'. Tillgängliga: {', '.join(sorted(katalog))}.",
                status_kod=404,
            )

        indata = fall.mapp / "indata"
        try:
            modell = _las_k1_markmodell(indata)
            regn_rader = las_regn_csv(indata / "regn.csv")
            regn_tid = tuple(float(r[0]) for r in regn_rader)
            regn_int = tuple(float(r[1]) for r in regn_rader)

            recept_fil = indata / "recept.json"
            if recept_fil.is_file():
                bas_sha = sha256_fil(recept_fil)
            else:
                bas_sha = sha256_bytes(omrade_id.encode("utf-8"))
        except (K1FormatFel, SankGrafFel, OSError) as exc:
            raise FlodenWebbFel(
                f"Kunde inte ladda område '{omrade_id}': {exc}",
                status_kod=500,
            ) from exc

        laddat = LaddatOmrade(
            omrade_id=omrade_id,
            fall=fall,
            mark_z=modell.mark_z,
            osakerhet_z=modell.osakerhet_z,
            markslag=modell.markslag,
            geo=modell.geo,
            brytlinjer=modell.brytlinjer,
            oppningar=modell.oppningar,
            regn_tid_s=regn_tid,
            regn_intensitet_mm_h=regn_int,
            bas_recept_sha256=bas_sha,
            kallor=DEFAULT_KALLOR,
            bas_graf=modell.bas_graf,
        )
        with self._lock:
            self._omrade_cache[omrade_id] = laddat
        return laddat

    def ladda_projektmodell(self, projekt_id: str) -> _K1Markmodell:
        """Projektets egen markmodell (en eller flera K1-rutor), cachad tills någon fil ändras.

        Oberoende av testsviten. Okänt projekt eller saknad markmodell ger 404; behörigheten
        kontrolleras av anroparen (`hantera_http`)."""
        rutor = self.projekt.markmodell_rutor(projekt_id)
        nyckel: tuple[str, tuple[tuple[str, int], ...]] = (
            projekt_id,
            tuple((str(m), (m / "mark.tif").stat().st_mtime_ns) for m in rutor),
        )
        with self._lock:
            cachad = self._projektmodell_cache.get(nyckel)
        if cachad is not None:
            return cachad
        try:
            modell = _las_k1_markmodell_rutor(rutor)
        except (K1FormatFel, SankGrafFel, OSError) as exc:
            raise FlodenWebbFel(
                f"Kunde inte ladda markmodellen för projektet '{projekt_id}': {exc}",
                status_kod=500,
            ) from exc
        with self._lock:
            self._projektmodell_cache = {
                k: v for k, v in self._projektmodell_cache.items() if k[0] != projekt_id
            }
            self._projektmodell_cache[nyckel] = modell
        return modell

    def halsa(self) -> dict[str, Any]:
        """Svar för `GET /api/halsa` (låsfri mot huvudlåset + ögonblicksbild av körkön)."""
        sektioner = self._sektioner_snapshot
        if sektioner is None:
            self.hamta_sektioner()
            sektioner = self._sektioner_snapshot or []
        fragor = self._fragor
        ko_status = (
            fragor.ko_status()
            if fragor is not None
            else {"koade": 0, "pagaende": 0, "max_ko": STANDARD_MAX_KO}
        )
        cachemapp = fragor.cachemapp if fragor is not None else self._cachemapp_sokvag
        if fragor is not None:
            exekutor_lage = fragor.exekutor_lage
        else:
            try:
                exekutor_lage = las_exekutor_lage()
            except ValueError:
                exekutor_lage = STANDARD_EXEKUTOR
        return {
            "status": "ok",
            "version": API_VERSION,
            # Commiten avbildningen byggdes från (Dockerfile ARG FLODEN_COMMIT), annars null.
            "commit": os.environ.get("FLODEN_COMMIT") or None,
            "kontrakt": {
                "manifest": KONTRAKT_K0,
                "lapp": KONTRAKT_K3,
                "resultat": "K6/v1",
            },
            "epsg": EPSG_INTERN,
            "hojdsystem": HOJDSYSTEM,
            "kallor": list(DEFAULT_KALLOR),
            "gatusektioner": list(sektioner),
            "ko": ko_status,
            "minne_rss_mb": process_rss_mb(),
            "minne_grans_mb": cgroup_minne_grans_mb(),
            "disk_ledig_gb": disk_ledig_gb(cachemapp),
            "exekutor": exekutor_lage,
            "mcp_utvecklingslage": os.environ.get("FLODEN_MCP_UTVECKLINGSLAGE") == "1",
        }

    def lista_omraden(self) -> dict[str, Any]:
        """Svar för `GET /api/omraden`."""
        katalog = self._upptack_omraden()
        poster: list[dict[str, Any]] = []
        for omrade_id, fall in sorted(katalog.items()):
            indata = fall.mapp / "indata"
            _, geo = las_geotiff(indata / "mark.tif")
            regn = las_regn_csv(indata / "regn.csv")
            bbox_3011 = [
                float(geo.x_min),
                float(geo.y_min),
                float(geo.x_max),
                float(geo.y_max),
            ]
            bbox_wgs84 = list(bbox_3011_till_wgs84(geo.x_min, geo.y_min, geo.x_max, geo.y_max))
            poster.append(
                {
                    "omrade_id": omrade_id,
                    "kod": fall.id,
                    "namn": fall.namn,
                    "grupp": fall.grupp,
                    "beskrivning": fall.beskrivning,
                    "bredd_px": int(geo.bredd),
                    "hojd_px": int(geo.hojd),
                    "upplosning_m": float(geo.pixelstorlek_x),
                    "bbox_3011": bbox_3011,
                    "bbox_wgs84": bbox_wgs84,
                    "standard_regn": {
                        "intensitet_mm_h": float(regn[0][1]),
                        "varaktighet_s": float(regn[-1][0] - regn[0][0]),
                    },
                    "kallor": list(DEFAULT_KALLOR),
                }
            )
        return {
            "epsg": EPSG_INTERN,
            "hojdsystem": HOJDSYSTEM,
            "omraden": poster,
        }

    def hamta_omrade_lager(self, omrade_id: str) -> dict[str, Any]:
        """Svar för `GET /api/omraden/<omrade_id>/lager`."""
        omrade = self.ladda_omrade(omrade_id)
        geo = omrade.geo

        hillshade = rendera_hillshade_png_base64(
            omrade.mark_z,
            omrade.markslag,
            pixelstorlek_m=geo.pixelstorlek_x,
        )
        bas_dyn = kor_dynamik_handelsestyrd(
            omrade.bas_graf,
            omrade.regn_tid_s,
            omrade.regn_intensitet_mm_h,
        )
        scenarier = _skapa_ensemble_scenarier(omrade.regn_tid_s, omrade.regn_intensitet_mm_h)
        bas_ens = kor_ensemble(omrade.bas_graf, scenarier, percentiler=(10.0, 50.0, 90.0))

        osak_giltig = omrade.osakerhet_z[np.isfinite(omrade.osakerhet_z)]
        osak_medel = float(np.mean(osak_giltig)) if osak_giltig.size > 0 else 0.0
        osak_max = float(np.max(osak_giltig)) if osak_giltig.size > 0 else 0.0

        bbox_3011 = [float(geo.x_min), float(geo.y_min), float(geo.x_max), float(geo.y_max)]
        bbox_wgs84 = list(bbox_3011_till_wgs84(geo.x_min, geo.y_min, geo.x_max, geo.y_max))
        max_skala = max(0.35, float(np.max(bas_ens.max_djup_percentiler_m[90.0])))

        return {
            "omrade_id": omrade.omrade_id,
            "kod": omrade.fall.id,
            "namn": omrade.fall.namn,
            "beskrivning": omrade.fall.beskrivning,
            "epsg": EPSG_INTERN,
            "hojdsystem": HOJDSYSTEM,
            "bas_recept_sha256": omrade.bas_recept_sha256,
            "upplosning_m": float(geo.pixelstorlek_x),
            "bredd_px": int(geo.bredd),
            "hojd_px": int(geo.hojd),
            "bbox_3011": bbox_3011,
            "bbox_wgs84": bbox_wgs84,
            "standard_regn": {
                "tid_s": list(omrade.regn_tid_s),
                "intensitet_mm_h": list(omrade.regn_intensitet_mm_h),
                "intensitet_mm_h_medel": float(omrade.regn_intensitet_mm_h[0]),
                "varaktighet_s": float(omrade.regn_tid_s[-1] - omrade.regn_tid_s[0]),
            },
            "hillshade": hillshade,
            "bas_max_djup": {
                **rendera_djup_png_base64(bas_dyn.max_djup_m, max_skala_m=max_skala),
                **_raster_statistik(bas_dyn.max_djup_m, geo),
            },
            "sankor": sankgraf_noder_till_geojson(omrade.bas_graf),
            "flodesvagar": sankgraf_flodesvagar_till_geojson(omrade.bas_graf),
            "brytlinjer": brytlinjer_till_geojson(omrade.brytlinjer),
            "byggnader": byggnader_till_geojson(omrade.markslag, geo),
            "osakerhet": {
                "mark_osakerhet_medel_m": osak_medel,
                "mark_osakerhet_max_m": osak_max,
                **_ensemble_payload(bas_ens, geo, max_skala_m=max_skala),
            },
            "gatusektioner": [sek.till_dict() for _, sek in sorted(self.hamta_sektioner().items())],
            "kallor": list(omrade.kallor),
        }

    def kor_bifurkation_analys(self, kropp_bytes: bytes) -> dict[str, Any]:
        """Svar för `POST /api/analys/bifurkationer`: bifurkationspunkter + 2D-felindikator."""
        if not kropp_bytes.strip():
            raise FlodenWebbFel("Tom förfrågningskropp; JSON-objekt med 'omrade_id' krävs.")
        try:
            payload = json.loads(kropp_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
            raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}") from exc
        if not isinstance(payload, Mapping):
            raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.")
        omrade_id = payload.get("omrade_id")
        if not isinstance(omrade_id, str) or not omrade_id.strip():
            raise FlodenWebbFel("Obligatoriskt fält 'omrade_id' saknas eller är tomt.")

        k_sigma = _tolka_tal(payload, "k_sigma", STANDARD_K_SIGMA)
        referensregn_mm = _tolka_tal(payload, "referensregn_mm", STANDARD_REFERENSREGN_MM)
        # Ett projekt (t.ex. demokvarteret) läses ur sin egen markmodell; övriga id är testsviten.
        if self.projekt.ar_projekt(omrade_id):
            omrade: _K1Markmodell | LaddatOmrade = self.ladda_projektmodell(omrade_id)
        else:
            omrade = self.ladda_omrade(omrade_id)

        punkter = detektera_bifurkationer(
            omrade.bas_graf,
            osakerhet_m=omrade.osakerhet_z,
            k_sigma=k_sigma,
            referensregn_mm=referensregn_mm,
        )
        stat = statisk_fyllning(omrade.bas_graf, regn_m=referensregn_mm / 1000.0)
        ind = berakna_2d_felindikator(
            omrade.mark_z,
            omrade.markslag,
            omrade.geo,
            omrade.bas_graf,
            stat,
            topp_regn_mm_h=referensregn_mm,
        )
        return {
            "format": "floden-bifurkation-felindikator/v1",
            "omrade_id": omrade_id,
            "k_sigma": k_sigma,
            "referensregn_mm": referensregn_mm,
            "antal_instabila": len(punkter),
            "punkter": [p.till_dict() for p in punkter],
            "felindikator": {
                "andel_2d_yta": ind.andel_2d_yta,
                "antal_2d_celler": ind.antal_2d_celler,
                "antal_aktiva_celler": ind.antal_aktiva_celler,
                "antal_noder_2d": ind.antal_noder_2d,
                "antal_noder_totalt": ind.antal_noder_totalt,
            },
        }

    def _tolka_intervall(
        self,
        payload: Mapping[str, Any],
        namn: str,
        standard: tuple[float, float],
    ) -> tuple[float, float]:
        """Tolkar ett `[lo, hi]`-intervall ur JSON-kroppen (ändliga tal, 0 <= lo <= hi)."""
        if namn not in payload or payload[namn] is None:
            return standard
        ra = payload[namn]
        if not isinstance(ra, list | tuple) or len(ra) != 2:
            raise FlodenWebbFel(f"Fältet '{namn}' ska vara en lista med två tal [min, max].")
        lo_raw, hi_raw = ra[0], ra[1]
        if isinstance(lo_raw, bool) or isinstance(hi_raw, bool):
            raise FlodenWebbFel(f"Fältet '{namn}' ska innehålla tal, inte sant/falskt.")
        if not isinstance(lo_raw, int | float) or not isinstance(hi_raw, int | float):
            raise FlodenWebbFel(f"Fältet '{namn}' ska innehålla två tal [min, max].")
        lo, hi = float(lo_raw), float(hi_raw)
        if not (math.isfinite(lo) and math.isfinite(hi)):
            raise FlodenWebbFel(f"Fältet '{namn}' ska bara innehålla ändliga tal.")
        if lo < 0.0 or hi < lo:
            raise FlodenWebbFel(f"Fältet '{namn}' måste uppfylla 0 <= min <= max.")
        return (lo, hi)

    def _ladda_analys_omrade(self, omrade_id: str) -> _K1Markmodell | LaddatOmrade:
        if self.projekt.ar_projekt(omrade_id):
            return self.ladda_projektmodell(omrade_id)
        return self.ladda_omrade(omrade_id)

    def kor_intervall_analys(self, kropp_bytes: bytes) -> dict[str, Any]:
        """Svar för `POST /api/analys/intervall`: monoton vattenintervallanalys med grenunion."""
        if not kropp_bytes.strip():
            raise FlodenWebbFel("Tom förfrågningskropp; JSON-objekt med 'omrade_id' krävs.")
        try:
            payload = json.loads(kropp_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
            raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}") from exc
        if not isinstance(payload, Mapping):
            raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.")
        omrade_id = payload.get("omrade_id")
        if not isinstance(omrade_id, str) or not omrade_id.strip():
            raise FlodenWebbFel("Obligatoriskt fält 'omrade_id' saknas eller är tomt.")

        klimat_iv = self._tolka_intervall(payload, "klimatfaktor_intervall", (1.0, 1.25))
        forlust_iv = self._tolka_intervall(payload, "initial_forlust_mm_intervall", (0.0, 2.0))
        avtapp_iv = self._tolka_intervall(payload, "avtappning_mm_h_intervall", (0.0, 0.0))
        k_sigma = _tolka_tal(payload, "k_sigma", STANDARD_K_SIGMA)
        referensregn_mm = _tolka_tal(payload, "referensregn_mm", STANDARD_REFERENSREGN_MM)
        if referensregn_mm <= 0.0:
            raise FlodenWebbFel("Fältet 'referensregn_mm' måste vara > 0.")

        omrade = self._ladda_analys_omrade(omrade_id)
        if isinstance(omrade, LaddatOmrade):
            regn_tid_s = omrade.regn_tid_s
            regn_intens = omrade.regn_intensitet_mm_h
        else:
            regn_tid_s = (0.0, 3600.0)
            regn_intens = (referensregn_mm, referensregn_mm)

        punkter = detektera_bifurkationer(
            omrade.bas_graf,
            osakerhet_m=omrade.osakerhet_z,
            k_sigma=k_sigma,
            referensregn_mm=referensregn_mm,
        )
        try:
            iv = kor_monoton_intervallanalys(
                omrade.bas_graf,
                regn_tid_s,
                regn_intens,
                klimatfaktor_intervall=klimat_iv,
                initial_forlust_mm_intervall=forlust_iv,
                avtappning_mm_h_intervall=avtapp_iv,
                bifurkationer=punkter,
            )
        except DynamikFel as exc:
            raise FlodenWebbFel(f"Intervallanalysfel: {exc}", status_kod=400) from exc

        noder_ut = [
            {
                "nod_id": int(n.nod_id),
                "min_maxdjup_m": float(n.min_maxdjup_m),
                "max_maxdjup_m": float(n.max_maxdjup_m),
                "monoton_garanterad": bool(n.monoton_garanterad),
                "bifurkationspaverkad": bool(n.bifurkationspaverkad),
                "paverkande_bifurkationer": [int(b) for b in n.paverkande_bifurkationer],
            }
            for n in sorted(iv.noder.values(), key=lambda x: x.max_maxdjup_m, reverse=True)
        ]
        antal_monoton = sum(1 for n in iv.noder.values() if n.monoton_garanterad)
        antal_bif = sum(1 for n in iv.noder.values() if n.bifurkationspaverkad)
        storsta_min = max((n.min_maxdjup_m for n in iv.noder.values()), default=0.0)
        storsta_max = max((n.max_maxdjup_m for n in iv.noder.values()), default=0.0)
        return {
            "format": "floden-vatten-intervall/v1",
            "omrade_id": omrade_id,
            "klimatfaktor_intervall": list(iv.klimatfaktor_intervall),
            "initial_forlust_mm_intervall": list(iv.initial_forlust_mm_intervall),
            "avtappning_mm_h_intervall": list(iv.avtappning_mm_h_intervall),
            "antal_korningar": int(iv.antal_korningar),
            "antal_bifurkationsgrenar": int(iv.antal_bifurkationsgrenar),
            "max_volymfel_rel": float(iv.max_volymfel_rel),
            "kortid_s": float(iv.kortid_s),
            "sammanfattning": {
                "antal_noder": len(noder_ut),
                "antal_monoton_garanterad": antal_monoton,
                "antal_bifurkationspaverkade": antal_bif,
                "storsta_min_djup_m": float(storsta_min),
                "storsta_max_djup_m": float(storsta_max),
            },
            "noder": noder_ut[:50],
        }

    def kor_svf_intervall_analys(self, kropp_bytes: bytes) -> dict[str, Any]:
        """Svar för `POST /api/analys/svf-intervall`: monotont SVF-intervall + 1D-horisontprofil."""
        if not kropp_bytes.strip():
            raise FlodenWebbFel("Tom förfrågningskropp; JSON-objekt med 'omrade_id' krävs.")
        try:
            payload = json.loads(kropp_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
            raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}") from exc
        if not isinstance(payload, Mapping):
            raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.")
        omrade_id = payload.get("omrade_id")
        if not isinstance(omrade_id, str) or not omrade_id.strip():
            raise FlodenWebbFel("Obligatoriskt fält 'omrade_id' saknas eller är tomt.")

        osakerhet_m = _tolka_tal(payload, "osakerhet_byggnad_m", 1.0)
        antal_riktningar_raw = payload.get("antal_riktningar", 16)
        if isinstance(antal_riktningar_raw, bool) or not isinstance(antal_riktningar_raw, int):
            raise FlodenWebbFel("Fältet 'antal_riktningar' ska vara ett heltal (>= 4).")
        if antal_riktningar_raw < 4 or antal_riktningar_raw > 180:
            raise FlodenWebbFel("Fältet 'antal_riktningar' måste vara mellan 4 och 180.")
        troskel_raw = payload.get("svf_troskel")
        svf_troskel: float | None = None
        if troskel_raw is not None:
            svf_troskel = _tolka_tal(payload, "svf_troskel", 0.5)
            if svf_troskel > 1.0:
                raise FlodenWebbFel("Fältet 'svf_troskel' måste ligga i [0, 1].")

        omrade = self._ladda_analys_omrade(omrade_id)
        mark_ren_m, bygg_hojd_m, bygg_mask = _extrakt_svf_terrang_och_byggnader(omrade)

        cell_m = float(omrade.geo.pixelstorlek_x)
        try:
            svf_iv = kor_monoton_svf_intervall(
                mark_ren_m,
                bygg_hojd_m,
                osakerhet_m,
                cell_m=cell_m,
                x_min_m=float(omrade.geo.x_min),
                y_max_m=float(omrade.geo.y_max),
                antal_riktningar=antal_riktningar_raw,
                svf_troskel=svf_troskel,
            )
            mitt_rad = (mark_ren_m + bygg_hojd_m)[mark_ren_m.shape[0] // 2, :]
            horisont_ost = horisont_1d_konvext_holje(mitt_rad, cell_m, riktning=1)
        except HorisontFel as exc:
            raise FlodenWebbFel(f"Dagsljusintervallfel: {exc}", status_kod=400) from exc

        mark_celler = ~bygg_mask
        svf_min_medel = float(np.mean(svf_iv.svf_min[mark_celler])) if np.any(mark_celler) else 0.0
        svf_max_medel = float(np.mean(svf_iv.svf_max[mark_celler])) if np.any(mark_celler) else 0.0
        return {
            "format": "floden-dagsljus-svf-intervall/v1",
            "omrade_id": omrade_id,
            "osakerhet_byggnad_m": float(osakerhet_m),
            "antal_riktningar": int(antal_riktningar_raw),
            "svf_min_medel": svf_min_medel,
            "svf_max_medel": svf_max_medel,
            "bredd_max": float(svf_iv.bredd_max),
            "antal_osakra_celler": int(svf_iv.antal_osakra_celler),
            "mittlinje_max_horisont_rad": float(np.max(horisont_ost))
            if horisont_ost.size > 0
            else 0.0,
        }

    def hamta_ekologi_analys(self, query: Mapping[str, list[str]]) -> dict[str, Any]:
        """Läsande `GET /api/analys/ekologi` (W-B8): tillåten för `lasare` utan projektmutering.

        Skriver aldrig i projektets `fragor/` eller `kartverktyg/<projekt>/`, utan bara till en
        intern arbetskatalog under `cachemapp/_ekologi_las/`.
        """
        payload: dict[str, Any] = {}
        for namn in ("omrade_id", "natverk", "artprofil", "scenario"):
            val = (query.get(namn) or [""])[0]
            if val != "":
                payload[namn] = val
        for namn in ("max_flackar", "antal_flaskhalsar", "cellstorlek_m", "flaskhals_avstand_m"):
            raw = (query.get(namn) or [""])[0]
            if raw != "":
                try:
                    payload[namn] = float(raw)
                except ValueError as exc:
                    raise FlodenWebbFel(f"Fältet '{namn}' måste vara ett tal.") from exc
        return self.kor_ekologi_analys(
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            skrivskyddad=True,
        )

    def kor_ekologi_analys(
        self, kropp_bytes: bytes, *, skrivskyddad: bool = False
    ) -> dict[str, Any]:
        """Svar för `POST/GET /api/analys/ekologi`: ECA/PC före/efter (skiss), flaskhalsar (K45)."""
        from ekologi import STANDARD_ARTPROFILER, alla_natverk, korbara_natverk
        from webb.ekologi_analys import ekologi_svar

        if not kropp_bytes.strip():
            raise FlodenWebbFel("Tom förfrågningskropp; JSON-objekt med 'omrade_id' krävs.")
        try:
            payload = json.loads(kropp_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
            raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}") from exc
        if not isinstance(payload, Mapping):
            raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.")
        omrade_id = payload.get("omrade_id")
        if not isinstance(omrade_id, str) or not omrade_id.strip():
            raise FlodenWebbFel("Obligatoriskt fält 'omrade_id' saknas eller är tomt.")
        if not self.projekt.ar_projekt(omrade_id):
            raise FlodenWebbFel(f"Okänt projekt '{omrade_id}'.", status_kod=404)
        natverk = payload.get("natverk")
        artprofil = payload.get("artprofil")
        if natverk is not None and artprofil is not None:
            raise FlodenWebbFel("Ange bara en av fälten 'natverk' och 'artprofil'.")
        over: dict[str, Any] = {}
        extra_varning: list[str] = []
        if natverk is not None:
            alla = alla_natverk()
            if not isinstance(natverk, str) or natverk not in alla:
                raise FlodenWebbFel(
                    "Fältet 'natverk' ska vara ett av: "
                    f"{', '.join(sorted(korbara_natverk('nmd')))}."
                )
            nv = alla[natverk]
            if not nv.korbar or nv.omfattning != "nmd":
                orsak = nv.korbar_orsak or "nätverket körs bara lokalt (stadens biotopdatabas)"
                raise FlodenWebbFel(f"Nätverket {natverk} går inte att köra på servern: {orsak}.")
            over = {"natverk": natverk, "artprofil": None}
        elif artprofil is not None:
            if not isinstance(artprofil, str) or artprofil not in STANDARD_ARTPROFILER:
                raise FlodenWebbFel(
                    f"Fältet 'artprofil' ska vara en av: {', '.join(sorted(STANDARD_ARTPROFILER))}."
                )
            over = {"artprofil": artprofil, "natverk": None}
            extra_varning.append(
                "Artprofiler är föråldrade (skiss utan källor); välj ett habitatnätverk "
                "(fältet 'natverk')."
            )
        scenario = payload.get("scenario")
        if scenario is not None and (not isinstance(scenario, str) or not scenario.strip()):
            raise FlodenWebbFel("Fältet 'scenario' ska vara ett sparat scenarios id (text).")

        from karna.ekologi_losare import STANDARD_MAX_FLACKAR

        max_flackar = _tolka_heltal(payload, "max_flackar", STANDARD_MAX_FLACKAR, 2, 500)
        antal_flaskhalsar = _tolka_heltal(payload, "antal_flaskhalsar", 5, 1, 20)
        cell_m = _tolka_tal(payload, "cellstorlek_m", 4.0)
        if not 0.25 <= cell_m <= 100.0:
            raise FlodenWebbFel("Fältet 'cellstorlek_m' ska ligga mellan 0,25 och 100 m.")
        avstand_m = _tolka_tal(payload, "flaskhals_avstand_m", 20.0)
        if avstand_m < cell_m:
            raise FlodenWebbFel("Fältet 'flaskhals_avstand_m' ska vara minst cellstorleken.")
        if "cellstorlek_m" in payload or over.get("artprofil") is not None:
            over["cellstorlek_m"] = cell_m
        over["max_flackar"] = max_flackar
        kalla = self.kartverktyg.kalla(omrade_id)
        try:
            if "ekologi" in kalla.mallar:
                k = self.kartverktyg.kor_ekologi(
                    omrade_id,
                    scenario.strip() if isinstance(scenario, str) else None,
                    over,
                    skrivskyddad=skrivskyddad,
                )
            else:
                k = self._kor_ekologi_geografi(
                    kalla,
                    scenario=scenario.strip() if isinstance(scenario, str) else None,
                    over=over,
                    cell_m=cell_m,
                    max_flackar=max_flackar,
                    extra_varning=extra_varning,
                    skrivskyddad=skrivskyddad,
                )
        except FlodenWebbFel as exc:
            if exc.status_kod == 500 and "LosarFel" in str(exc):
                raise FlodenWebbFel(str(exc), status_kod=400) from exc
            raise
        return ekologi_svar(
            self.fragor,
            korning_id=k["korning_id"],
            analys=k["analys"],
            omrade_id=omrade_id,
            scenario=scenario if isinstance(scenario, str) else None,
            antal_flaskhalsar=antal_flaskhalsar,
            flaskhals_avstand_m=avstand_m,
            max_flackar=max_flackar,
            extra_varningar=extra_varning,
        )

    def _kor_ekologi_geografi(
        self,
        kalla: Projektkalla,
        *,
        scenario: str | None,
        over: Mapping[str, Any],
        cell_m: float,
        max_flackar: int,
        extra_varning: list[str],
        skrivskyddad: bool = False,
    ) -> dict[str, Any]:
        """Kör ekologisk konnektivitet (K45) synkront för ett projekt i en geografi.

        Använder projektets K1-bas (`vatten` om den finns, annars första mallen) och geografins
        NMD-lager (`indata.geografi`) när det finns; annars artprofil direkt på K1-markslag.
        """
        import hashlib

        from ekologi import kommunforval
        from geografi.modell import (
            MANIFEST_NAMN,
            GeografiFel,
            las_manifest,
            tolka_ref,
            versionsmapp,
        )
        from karna import ritlager as ritl
        from karna.geometri import las_byggnader
        from karna.scenario import Andring, Planscenario, ScenarioFel, skriv_scenario

        mall = kalla.mallar.get("vatten") or next(iter(kalla.mallar.values()), None)
        if mall is None:
            raise FlodenWebbFel(
                f"Projektet '{kalla.id}' saknar K1-bas för ekologianalys.", status_kod=404
            )

        manifest_fil: Path | None = None
        har_nmd = False
        kommun_id: str | None = None
        if kalla.geografi:
            try:
                gid, gver = tolka_ref(kalla.geografi)
                manifest, _ = las_manifest(self.geomapp, kalla.geografi, verifiera=False)
                manifest_fil = versionsmapp(self.geomapp, gid, gver) / MANIFEST_NAMN
                lager_map = manifest.get("lager")
                har_nmd = isinstance(lager_map, Mapping) and "nmd" in lager_map
                raw_k = manifest.get("kommun")
                if isinstance(raw_k, str) and raw_k.strip():
                    kommun_id = raw_k.strip()
            except GeografiFel:
                manifest_fil = None

        par: dict[str, Any] = {"max_flackar": int(max_flackar)}
        indata_filer: dict[str, Path] = {}
        if over.get("artprofil") is not None:
            par["artprofil"] = str(over["artprofil"])
            par["cellstorlek_m"] = float(cell_m)
        elif over.get("natverk") is not None:
            if not har_nmd or manifest_fil is None:
                raise FlodenWebbFel(
                    f"Geografin '{kalla.geografi}' saknar NMD-lager (lager.nmd) för nätverket "
                    f"'{over['natverk']}'. Mappa geografin med --nmd eller ange 'artprofil'.",
                    status_kod=400,
                )
            par["natverk"] = str(over["natverk"])
            if "cellstorlek_m" in over:
                par["cellstorlek_m"] = float(over["cellstorlek_m"])
            indata_filer["geografi"] = manifest_fil
        elif har_nmd and manifest_fil is not None:
            forval = kommunforval().get(kommun_id or "")
            default_nv = (
                forval.forval_server[0] if forval and forval.forval_server else "barrskog-nacka"
            )
            par["natverk"] = default_nv
            if "cellstorlek_m" in over:
                par["cellstorlek_m"] = float(over["cellstorlek_m"])
            indata_filer["geografi"] = manifest_fil
        else:
            par["artprofil"] = "pollinerare"
            par["cellstorlek_m"] = float(cell_m)
            extra_varning.append(
                "Geografin saknar NMD-lager; kör med föråldrad artprofil 'pollinerare' på "
                "K1-markslag (skiss utan källor)."
            )

        k9_fil: Path | None = None
        scen_nyckel = "nulage"
        efter_namn = "efter"

        def _las_projekt_scenarier() -> list[dict[str, Any]]:
            if kalla.mapp is None:
                return []
            sfil = kalla.mapp / "scenarier.json"
            if not sfil.is_file():
                return []
            try:
                raw = json.loads(sfil.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return []
            lista = raw.get("scenarier") if isinstance(raw, Mapping) else None
            return [s for s in lista if isinstance(s, dict)] if isinstance(lista, list) else []

        if scenario is not None:
            if self.kartverktyg.finns_scenario(kalla.id, scenario):
                sc_dok = self.kartverktyg.hamta_scenario(kalla.id, scenario)
                recept = tuple(
                    sha256_fil(r.mapp / "recept.json")
                    for r in mall.rutor
                    if (r.mapp / "recept.json").is_file()
                )
                if not recept:
                    raise FlodenWebbFel(f"Basen {mall.bas} saknar recept.json.", status_kod=422)
                ids = {b.byggnad_id for r in mall.rutor for b in las_byggnader(r.mapp)}
                med: list[Andring] = []
                for a in sc_dok.get("andringar", []):
                    if a.get("typ") in ("byggnad_hojd", "byggnad_bort"):
                        bid = str((a.get("egenskaper") or {}).get("byggnads_id", ""))
                        if bid not in ids:
                            continue
                    try:
                        med.append(Andring.fran_dict(a))
                    except ScenarioFel as exc:
                        raise FlodenWebbFel(str(exc), status_kod=400) from exc
                sc_obj = Planscenario(
                    scenario,
                    recept,
                    tuple(med),
                    beskrivning=f"Ritat i kartan: {sc_dok.get('namn', scenario)}",
                )
                stangt = ritl.har_stangt_innehall(sc_dok.get("ritlager"), kalla.oppen)
                k9_sub = "k9_stangda" if stangt else "k9"
                k9_bas = (
                    (self.fragor.cachemapp / "_ekologi_las" / kalla.id)
                    if skrivskyddad
                    else (self.kartverktyg.mapp / kalla.id)
                )
                k9_mapp = k9_bas / k9_sub
                k9_mapp.mkdir(parents=True, exist_ok=True)
                if stangt:
                    skriv_atomiskt_text(
                        k9_mapp / "oppenhet.toml",
                        'kontrakt = "floden-oppenhet/v1"\noppen = false\n'
                        'kalla = "Förslag med objekt i ett stängt ritlager (K50)"\n',
                    )
                k9_fil = k9_mapp / f"{scenario}__ekologi.json"
                skriv_scenario(sc_obj, k9_fil)
                scen_nyckel = sc_obj.nyckel
                efter_namn = "ritat"
            else:
                traff = next(
                    (s for s in _las_projekt_scenarier() if s.get("slug") == scenario), None
                )
                rel_k9 = traff.get("k9_vatten") if isinstance(traff, Mapping) else None
                if (
                    kalla.mapp is not None
                    and isinstance(rel_k9, str)
                    and (kalla.mapp / rel_k9).is_file()
                ):
                    k9_fil = kalla.mapp / rel_k9
                    scen_nyckel = sha256_fil(k9_fil)
                else:
                    raise FlodenWebbFel(
                        f"Det finns inget sparat scenario '{scenario}'.", status_kod=404
                    )
        else:
            for post in reversed(_las_projekt_scenarier()):
                rel_k9 = post.get("k9_vatten")
                if (
                    kalla.mapp is not None
                    and isinstance(rel_k9, str)
                    and (kalla.mapp / rel_k9).is_file()
                ):
                    k9_fil = kalla.mapp / rel_k9
                    scen_nyckel = sha256_fil(k9_fil)
                    break
            if k9_fil is None:
                extra_varning.append(
                    "Projektet har inget sparat förslag/scenario; före och efter visar nuläget "
                    "(ΔECA = 0)."
                )

        ekologi_fokus: list[float] | None = None
        eko_mall = kalla.mallar.get("ekologi")
        if eko_mall is not None:
            for a_eko in eko_mall.fraga.analyser:
                if a_eko.losare == "ekologi.konnektivitet" and a_eko.fokus is not None:
                    ekologi_fokus = list(a_eko.fokus)
                    break
        if ekologi_fokus is None:
            ekologi_fokus = self.kartverktyg._fallback_ekologi_fokus(kalla)

        fragedir = (
            (self.fragor.cachemapp / "_ekologi_las" / kalla.id)
            if skrivskyddad
            else (kalla.fragedir or self.kartverktyg.fragedir)
        )
        fragedir.mkdir(parents=True, exist_ok=True)
        tag = hashlib.sha256(
            json.dumps(
                {
                    "p": par,
                    "s": scen_nyckel,
                    "k": kalla.id,
                    "i": sorted(indata_filer),
                    "f": ekologi_fokus,
                },
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()[:10]
        infix = (kalla.fraga_infix or "projekt").lower()[:24]
        fraga_id = f"api-ekologi-{infix}-{tag}"
        fil = fragedir / f"{fraga_id}.json"
        fil_mapp = fil.parent.resolve()
        rel_bas = Path(os.path.relpath(mall.bas.resolve(), fil_mapp)).as_posix()
        scenarier_k20: dict[str, Any] = {
            "fore": {"bas": rel_bas},
            efter_namn: {"bas": rel_bas},
        }
        if k9_fil is not None:
            scenarier_k20[efter_namn]["k9"] = [
                Path(os.path.relpath(k9_fil.resolve(), fil_mapp)).as_posix()
            ]
        analys_post: dict[str, Any] = {
            "id": "konnektivitet",
            "losare": "ekologi.konnektivitet",
            "scenarier": ["fore", efter_namn],
            "parametrar": par,
        }
        if ekologi_fokus is not None:
            analys_post["fokus"] = list(ekologi_fokus)
        if indata_filer:
            analys_post["indata"] = {
                roll: Path(os.path.relpath(p_fil.resolve(), fil_mapp)).as_posix()
                for roll, p_fil in indata_filer.items()
            }
        innehall = {
            "kontrakt": "K20/v1",
            "fraga_id": fraga_id,
            "beskrivning": f"Ekologisk konnektivitet (skiss) för projekt '{kalla.namn}'.",
            "scenarier": scenarier_k20,
            "analyser": [analys_post],
            "jamforelser": [
                {
                    "analys": "konnektivitet",
                    "utdata": "stromtathet",
                    "fore": "fore",
                    "efter": efter_namn,
                    "troskel": 0.01,
                },
                {
                    "analys": "konnektivitet",
                    "utdata": "kansighet",
                    "fore": "fore",
                    "efter": efter_namn,
                    "troskel": 0.01,
                },
            ],
        }
        skriv_atomiskt_text(fil, json.dumps(innehall, indent=2, ensure_ascii=False) + "\n")
        korning_id = f"api-ekologi-{tag}"
        if skrivskyddad:
            status, _ = self.fragor.kor_fil_synkront(fil, korning_id, kalla.id)
            return {
                "korning_id": korning_id,
                "status": status,
                "analys": "konnektivitet",
                "ref": fraga_id,
            }
        ref = next(
            (r for r, f in self.fragor._fragefiler().items() if f.resolve() == fil.resolve()),
            None,
        )
        if ref is None:
            raise FlodenWebbFel(
                "Den skapade ekologifrågan hittades inte i frågemapparna.", status_kod=500
            )
        status, _ = self.fragor.kor_synkront(ref, korning_id, kalla.id)
        return {"korning_id": korning_id, "status": status, "analys": "konnektivitet", "ref": ref}

    def ekologi_natverk_lista(self) -> dict[str, Any]:
        """Svar för `GET /api/ekologi/natverk`: habitatnätverken (K47) och kommunernas förval."""
        from ekologi import alla_natverk, kommunforval

        return {
            "format": "floden-ekologi-natverk/v1",
            "metodstatus": "skiss",
            "metodnotering": (
                "Parametrar källbelagda (kommunala modellval), biologisk säkerhet låg."
            ),
            "natverk": [n.katalogpost() for n in alla_natverk().values()],
            "kommuner": [
                {
                    "kommun_id": k.kommun_id,
                    "namn": k.namn,
                    "forval_server": list(k.forval_server),
                    "forval_lokalt": list(k.forval_lokalt),
                    "kvalitetskallor": dict(k.kvalitetskallor),
                    "anmarkning": k.anmarkning,
                }
                for k in kommunforval().values()
            ],
        }

    def kor_buller_optimering_analys(self, kropp_bytes: bytes) -> dict[str, Any]:
        """Svar för `POST /api/analys/buller-skarmar`: CELF-skärmval + skuggzonsdetektor."""
        if not kropp_bytes.strip():
            raise FlodenWebbFel("Tom förfrågningskropp; JSON-objekt krävs.")
        try:
            payload = json.loads(kropp_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
            raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}") from exc
        if not isinstance(payload, Mapping):
            raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.")

        bas_raw = payload.get("bas_niva_db")
        if not isinstance(bas_raw, list) or not (1 <= len(bas_raw) <= 5000):
            raise FlodenWebbFel("Fältet 'bas_niva_db' ska vara en lista med 1–5000 tal.")
        if any(isinstance(v, bool) or not isinstance(v, int | float) for v in bas_raw):
            raise FlodenWebbFel("Fältet 'bas_niva_db' får bara innehålla tal.")
        bas_arr = np.asarray(bas_raw, dtype=np.float64)
        if not np.all(np.isfinite(bas_arr)):
            raise FlodenWebbFel("Fältet 'bas_niva_db' får inte innehålla NaN eller oändligt.")

        skarmar_raw = payload.get("skarm_reduktion_db")
        if not isinstance(skarmar_raw, Mapping) or len(skarmar_raw) > 200:
            raise FlodenWebbFel(
                "Fältet 'skarm_reduktion_db' ska vara ett objekt (max 200 skärmar)."
            )
        skarm_map: dict[str, NDArray[np.float64]] = {}
        for sid, lista in skarmar_raw.items():
            if not isinstance(sid, str) or not isinstance(lista, list):
                raise FlodenWebbFel("Varje post i 'skarm_reduktion_db' ska vara namn -> tal-lista.")
            if any(isinstance(v, bool) or not isinstance(v, int | float) for v in lista):
                raise FlodenWebbFel(f"Skärm '{sid}' innehåller ogiltiga värden.")
            arr = np.asarray(lista, dtype=np.float64)
            if not np.all(np.isfinite(arr)):
                raise FlodenWebbFel(f"Skärm '{sid}' innehåller NaN eller oändligt.")
            skarm_map[sid] = arr

        k_raw = payload.get("k", 5)
        if isinstance(k_raw, bool) or not isinstance(k_raw, int) or not (1 <= k_raw <= 50):
            raise FlodenWebbFel("Fältet 'k' ska vara ett heltal mellan 1 och 50.")
        riktvarde_db = _tolka_tal(payload, "riktvarde_db", STANDARD_RIKTVARDE_DB)
        mal = str(payload.get("mal", "overskridande_db"))

        try:
            valda = valj_bullerskarmar_k(
                bas_arr,
                skarm_map,
                k=k_raw,
                riktvarde_db=riktvarde_db,
                mal=mal,
            )
            bif_ut: list[dict[str, Any]] | None = None
            avstand_raw = payload.get("avstand_m")
            if avstand_raw is not None:
                if not isinstance(avstand_raw, list) or not (1 <= len(avstand_raw) <= 5000):
                    raise FlodenWebbFel("Fältet 'avstand_m' ska vara en lista med 1–5000 tal.")
                if any(isinstance(v, bool) or not isinstance(v, int | float) for v in avstand_raw):
                    raise FlodenWebbFel("Fältet 'avstand_m' får bara innehålla tal.")
                h_kalla = _tolka_tal(payload, "h_kalla_m", 0.5)
                h_mott = _tolka_tal(payload, "h_mottagare_m", 4.0)
                dc_raw = payload.get("dc_dz_intervall", [-0.05, 0.05])
                if not isinstance(dc_raw, list | tuple) or len(dc_raw) != 2:
                    raise FlodenWebbFel("Fältet 'dc_dz_intervall' ska vara [min, max].")
                if any(isinstance(v, bool) or not isinstance(v, int | float) for v in dc_raw):
                    raise FlodenWebbFel("Fältet 'dc_dz_intervall' ska innehålla två tal.")
                bifs = detektera_akustiska_bifurkationer(
                    np.asarray(avstand_raw, dtype=np.float64),
                    h_kalla,
                    h_mott,
                    dc_dz_intervall=(float(dc_raw[0]), float(dc_raw[1])),
                )
                bif_ut = [
                    {
                        "mottagare_idx": b.mottagare_idx,
                        "avstand_m": b.avstand_m,
                        "kritisk_dc_dz_per_s": b.kritisk_dc_dz_per_s,
                        "skuggzon_bifurkation": b.skuggzon_bifurkation,
                        "monoton_garanterad": b.monoton_garanterad,
                    }
                    for b in bifs
                ]
        except BullerOptimeringFel as exc:
            raise FlodenWebbFel(f"Bulleroptimeringsfel: {exc}", status_kod=400) from exc

        svar: dict[str, Any] = {
            "format": "floden-buller-optimering/v1",
            "riktvarde_db": float(riktvarde_db),
            "mal": mal,
            "valda_skarmar": [
                {
                    "skarm_id": v.skarm_id,
                    "marginal_vinst": float(v.marginal_vinst),
                    "kumulativ_vinst": float(v.kumulativ_vinst),
                    "vinst_ensam": float(v.vinst_ensam),
                    "nya_godkanda": int(v.nya_godkanda),
                }
                for v in valda
            ],
        }
        if bif_ut is not None:
            svar["akustiska_bifurkationer"] = bif_ut
        return svar

    def kor_luft_mkn_analys(self, kropp_bytes: bytes) -> dict[str, Any]:
        """Svar för `POST /api/analys/luft-mkn`: monotont MKN-dygnsintervall (PM10)."""
        if not kropp_bytes.strip():
            raise FlodenWebbFel("Tom förfrågningskropp; JSON-objekt krävs.")
        try:
            payload = json.loads(kropp_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
            raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}") from exc
        if not isinstance(payload, Mapping):
            raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.")

        serie_raw = payload.get("timvis_lokal_ug_m3")
        if not isinstance(serie_raw, list) or not (24 <= len(serie_raw) <= 8784):
            raise FlodenWebbFel(
                "Fältet 'timvis_lokal_ug_m3' ska vara en lista med 24–8784 timvärden."
            )
        if any(isinstance(v, bool) or not isinstance(v, int | float) for v in serie_raw):
            raise FlodenWebbFel("Fältet 'timvis_lokal_ug_m3' får bara innehålla tal.")
        serie_arr = np.asarray(serie_raw, dtype=np.float64)
        if not np.all(np.isfinite(serie_arr)):
            raise FlodenWebbFel("Fältet 'timvis_lokal_ug_m3' får inte innehålla NaN/oändligt.")

        bakgrund = _tolka_tal(payload, "bakgrund_ug_m3", 0.0)
        em_iv = self._tolka_intervall(payload, "emissionsfaktor_intervall", (0.8, 1.25))
        dep_iv = self._tolka_intervall(payload, "depositionsfaktor_intervall", (0.8, 1.25))
        grans = _tolka_tal(payload, "grans_dygn_ug_m3", 50.0)
        max_dygn_raw = payload.get("max_dygn_ar", 35)
        if isinstance(max_dygn_raw, bool) or not isinstance(max_dygn_raw, int) or max_dygn_raw < 0:
            raise FlodenWebbFel("Fältet 'max_dygn_ar' ska vara ett heltal >= 0.")

        try:
            iv = kor_monoton_mkn_intervall(
                serie_arr,
                bakgrund_ug_m3=bakgrund,
                emissionsfaktor_intervall=em_iv,
                depositionsfaktor_intervall=dep_iv,
                grans_dygn_ug_m3=grans,
                max_dygn_ar=max_dygn_raw,
            )
        except LuftFel as exc:
            raise FlodenWebbFel(f"MKN-intervallfel: {exc}", status_kod=400) from exc

        return {
            "format": "floden-luft-mkn-intervall/v1",
            "min_dygn_over_grans": int(iv.min_dygn_over_grans),
            "max_dygn_over_grans": int(iv.max_dygn_over_grans),
            "min_arsmedel_ug_m3": float(iv.min_arsmedel_ug_m3),
            "max_arsmedel_ug_m3": float(iv.max_arsmedel_ug_m3),
            "min_percentil_90_4_ug_m3": float(iv.min_percentil_90_4_ug_m3),
            "max_percentil_90_4_ug_m3": float(iv.max_percentil_90_4_ug_m3),
            "klarar_mkn_garanterat": bool(iv.klarar_mkn_garanterat),
            "bryter_mkn_garanterat": bool(iv.bryter_mkn_garanterat),
            "osaker_mkn_grans": bool(iv.osaker_mkn_grans),
            "emissionsfaktor_intervall": list(iv.emissionsfaktor_intervall),
            "depositionsfaktor_intervall": list(iv.depositionsfaktor_intervall),
        }

    @staticmethod
    def _tolka_och_kor_celf(
        kropp_bytes: bytes,
    ) -> tuple[int, list[dict[str, Any]], float]:
        """Validerar `{k, kandidater}` och kör deterministisk submodulär CELF (max-täckning).

        För kandidater `a` med icke-negativa bidragsvektorer `x_a >= 0` (lika långa) maximeras
        den monotona submodulära täckningsfunktionen `f(S) = sum_j max_{a in S} x_{a,j}` med
        lazy greedy (CELF), vilket ger `(1 - 1/e)`-garanti utan dubbelräkning av överlappande
        åtgärder.
        """
        if not kropp_bytes.strip():
            raise FlodenWebbFel("Tom förfrågningskropp; JSON-objekt krävs.", status_kod=400)
        try:
            payload = json.loads(kropp_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
            raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}", status_kod=400) from exc
        if not isinstance(payload, Mapping):
            raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.", status_kod=400)

        k_raw = payload.get("k")
        if isinstance(k_raw, bool) or not isinstance(k_raw, int) or not (1 <= k_raw <= 50):
            raise FlodenWebbFel("Fältet 'k' ska vara ett heltal mellan 1 och 50.", status_kod=400)

        kand_raw = payload.get("kandidater")
        if not isinstance(kand_raw, Mapping) or not (1 <= len(kand_raw) <= 100):
            raise FlodenWebbFel(
                "Fältet 'kandidater' ska vara ett objekt med 1–100 kandidater.",
                status_kod=400,
            )

        vektorer: dict[str, NDArray[np.float64]] = {}
        langd: int | None = None
        for aid in sorted(kand_raw):
            lista = kand_raw[aid]
            if not isinstance(aid, str) or not aid.strip():
                raise FlodenWebbFel(
                    "Varje kandidatnyckel i 'kandidater' måste vara en icke-tom sträng.",
                    status_kod=400,
                )
            if not isinstance(lista, list) or not (1 <= len(lista) <= 10_000):
                raise FlodenWebbFel(
                    f"Kandidat '{aid}' ska vara en lista med 1–10000 icke-negativa tal.",
                    status_kod=400,
                )
            if any(isinstance(v, bool) or not isinstance(v, int | float) for v in lista):
                raise FlodenWebbFel(
                    f"Kandidat '{aid}' får bara innehålla tal.",
                    status_kod=400,
                )
            arr = np.asarray(lista, dtype=np.float64)
            if not np.all(np.isfinite(arr)):
                raise FlodenWebbFel(
                    f"Kandidat '{aid}' får inte innehålla NaN eller oändligt.",
                    status_kod=400,
                )
            if bool(np.any(arr < 0.0)):
                raise FlodenWebbFel(
                    f"Kandidat '{aid}' får inte innehålla negativa tal.",
                    status_kod=400,
                )
            if langd is None:
                langd = int(arr.size)
            elif int(arr.size) != langd:
                raise FlodenWebbFel(
                    f"Alla kandidatvektorer måste ha samma längd ({langd}), "
                    f"men '{aid}' har längd {arr.size}.",
                    status_kod=400,
                )
            vektorer[aid] = arr

        assert langd is not None
        tackt = np.zeros(langd, dtype=np.float64)
        vinst_ensam: dict[str, float] = {}
        heap: list[tuple[float, str, int]] = []
        for aid, arr in vektorer.items():
            v0 = float(np.sum(arr))
            vinst_ensam[aid] = v0
            if v0 > 0.0:
                heapq.heappush(heap, (-v0, aid, 0))

        valda_ids: set[str] = set()
        valda_atgarder: list[dict[str, Any]] = []
        kumulativ = 0.0

        for steg in range(min(k_raw, len(vektorer))):
            if not heap:
                break
            vald_id: str | None = None
            vald_marg = 0.0
            while heap:
                neg_v, aid, utv_steg = heapq.heappop(heap)
                if aid in valda_ids:
                    continue
                if utv_steg == steg:
                    vald_id = aid
                    vald_marg = -neg_v
                    break
                ny_marg = float(np.sum(np.maximum(0.0, vektorer[aid] - tackt)))
                if ny_marg > 0.0:
                    heapq.heappush(heap, (-ny_marg, aid, steg))

            if vald_id is None or vald_marg <= 0.0:
                break

            valda_ids.add(vald_id)
            tackt = np.maximum(tackt, vektorer[vald_id])
            kumulativ += vald_marg
            valda_atgarder.append(
                {
                    "atgard_id": vald_id,
                    "marginal_vinst": float(vald_marg),
                    "kumulativ_vinst": float(kumulativ),
                    "vinst_ensam": float(vinst_ensam[vald_id]),
                }
            )

        return k_raw, valda_atgarder, float(kumulativ)

    def kor_ekologi_atgarder_celf(self, kropp_bytes: bytes) -> dict[str, Any]:
        """Svar för `POST /api/analys/ekologi-atgarder`: submodulär CELF-optimering."""
        k_val, valda, total_vinst = self._tolka_och_kor_celf(kropp_bytes)
        return {
            "kontrakt": "floden-ekologi-celf/v1",
            "k": k_val,
            "valda_atgarder": valda,
            "total_vinst": total_vinst,
            "garanti_faktor": round(1.0 - math.exp(-1.0), 4),
        }

    def kor_luft_atgarder_celf(self, kropp_bytes: bytes) -> dict[str, Any]:
        """Svar för `POST /api/analys/luft-atgarder`: submodulär CELF-optimering."""
        k_val, valda, total_vinst = self._tolka_och_kor_celf(kropp_bytes)
        return {
            "kontrakt": "floden-luft-celf/v1",
            "k": k_val,
            "valda_atgarder": valda,
            "total_vinst": total_vinst,
        }

    def hamta_gyf_analys(self, query: Mapping[str, list[str]]) -> dict[str, Any]:
        """Skrivlös `GET /api/analys/gyf`: Svensk GYF (U16, skiss) för `lasare`+."""
        from webb.gyf_utci import kor_gyf_analys, tolka_query_payload

        payload = tolka_query_payload(query, ("omrade_id", "profil", "scenario"))
        return kor_gyf_analys(self.kartverktyg, self.projekt, payload)

    def kor_gyf_analys(self, kropp_bytes: bytes) -> dict[str, Any]:
        """Svar för `POST /api/analys/gyf`: Svensk GYF (U16, skiss) med valfri före/efter."""
        from webb.gyf_utci import kor_gyf_analys, tolka_json_kropp

        return kor_gyf_analys(self.kartverktyg, self.projekt, tolka_json_kropp(kropp_bytes))

    def _validera_troskel_query(
        self, query: Mapping[str, Sequence[str]]
    ) -> tuple[str | None, str, str, float, str]:
        """Validerar parametrar till `GET /api/analys/troskel` och `/bild` (inkl. projekt-IDOR)."""
        raw_proj = (query.get("projekt") or [""])[0].strip()
        projekt = raw_proj or None
        korning_id = (query.get("korning_id") or [""])[0].strip()
        if not korning_id:
            raise FlodenWebbFel("Obligatorisk parameter 'korning_id' saknas.", status_kod=400)
        raw_scen = (query.get("scenario") or ["fore"])[0].strip() or "fore"
        if raw_scen not in ("fore", "efter"):
            raise FlodenWebbFel(
                f"Parametern 'scenario' måste vara 'fore' eller 'efter', fick {raw_scen!r}.",
                status_kod=400,
            )
        raw_min = (query.get("min_djup_m") or [""])[0].strip()
        if raw_min == "":
            min_djup_m = VATTEN_MIN_DJUP_STANDARD_M
        else:
            try:
                min_djup_m = float(raw_min)
            except ValueError as exc:
                raise FlodenWebbFel(
                    f"Parametern 'min_djup_m' måste vara ett tal, fick {raw_min!r}.",
                    status_kod=400,
                ) from exc
            if (
                not math.isfinite(min_djup_m)
                or min_djup_m < VATTEN_TROSKEL_MIN_M
                or min_djup_m > VATTEN_TROSKEL_MAX_M
            ):
                raise FlodenWebbFel(
                    f"Parametern 'min_djup_m' måste ligga mellan {VATTEN_TROSKEL_MIN_M:g} "
                    f"och {VATTEN_TROSKEL_MAX_M:g} m, fick {raw_min!r}.",
                    status_kod=400,
                )
        mask_lage = (query.get("mask_lage") or ["klasser"])[0].strip() or "klasser"
        if mask_lage not in VATTEN_MASK_LAGEN:
            giltiga = "', '".join(sorted(VATTEN_MASK_LAGEN))
            raise FlodenWebbFel(
                f"Parametern 'mask_lage' måste vara '{giltiga}', fick {mask_lage!r}.",
                status_kod=400,
            )
        if projekt is not None and self.projekt_for_korning(korning_id) != projekt:
            raise FlodenWebbFel(f"Okänd körning '{korning_id}'.", status_kod=404)
        return projekt, korning_id, raw_scen, min_djup_m, mask_lage

    def hamta_troskel_analys(self, query: Mapping[str, Sequence[str]]) -> dict[str, Any]:
        """`GET /api/analys/troskel`: deterministisk översvämningsyta och mask-URL."""
        projekt, korning_id, scenario, min_djup_m, mask_lage = self._validera_troskel_query(query)
        return self.fragor.troskel_analys(
            korning_id,
            scenario=scenario,
            min_djup_m=min_djup_m,
            mask_lage=mask_lage,
            projekt=projekt,
        )

    def hamta_troskel_bild(self, query: Mapping[str, Sequence[str]]) -> bytes:
        """`GET /api/analys/troskel/bild`: cachad transparent PNG för tröskelläget."""
        _, korning_id, scenario, min_djup_m, mask_lage = self._validera_troskel_query(query)
        return self.fragor.troskel_bild_png(
            korning_id,
            scenario=scenario,
            min_djup_m=min_djup_m,
            mask_lage=mask_lage,
        )

    def hamta_varmestress_analys(self, query: Mapping[str, list[str]]) -> dict[str, Any]:
        """Skrivlös `GET /api/analys/varmestress`: UTCI/T_mrt (U15, skiss) för `lasare`+."""
        from webb.gyf_utci import kor_varmestress_analys, tolka_query_payload

        payload = tolka_query_payload(
            query,
            (
                "omrade_id",
                "scenario",
                "forval",
                "t_luft_c",
                "relativ_fuktighet_pct",
                "vind_10m_m_s",
                "sol_direkt_w_m2",
                "sol_diffus_w_m2",
                "solhojd_grad",
                "solazimut_grad",
                "antal_riktningar",
            ),
        )
        return kor_varmestress_analys(
            self.kartverktyg,
            self.projekt,
            payload,
            lager_cache=self._varmestress_lager,
        )

    def kor_varmestress_analys(self, kropp_bytes: bytes) -> dict[str, Any]:
        """Svar för `POST /api/analys/varmestress`: UTCI/T_mrt (U15, skiss, verklig SVF)."""
        from webb.gyf_utci import kor_varmestress_analys, tolka_json_kropp

        return kor_varmestress_analys(
            self.kartverktyg,
            self.projekt,
            tolka_json_kropp(kropp_bytes),
            lager_cache=self._varmestress_lager,
        )

    def varmestress_lager_png(self, projekt: str, lager_id: str) -> tuple[bytes, dict[str, str]]:
        """Hämtar renderad PNG-förhandsvisning för ett värmestresslager (`utci_c`/`t_mrt_c`)."""
        post = self._varmestress_lager.hamta(projekt, lager_id)
        if post is None:
            raise FlodenWebbFel(
                f"Värmestresslagret '{lager_id}' finns inte (kör värmestressanalysen på nytt).",
                status_kod=404,
            )
        png, u = post
        return png, {"X-Floden-Utbredning": f"{u.x_min},{u.y_min},{u.x_max},{u.y_max}"}

    def importera_cad(
        self,
        projekt_id: str,
        kropp_bytes: bytes,
        query: Mapping[str, list[str]],
    ) -> dict[str, Any]:
        """`POST /api/projekt/<id>/cad/importera`: läser GPKG/DXF/IFC/LandXML till K50."""
        from webb.cad_buller_api import importera_cad_fil

        return importera_cad_fil(self.kartverktyg, self.projekt, projekt_id, kropp_bytes, query)

    def exportera_cad(
        self,
        projekt_id: str,
        query: Mapping[str, list[str]],
    ) -> tuple[int, dict[str, str], bytes]:
        """`GET /api/projekt/<id>/cad/exportera`: exporterar GPKG/DXF/LandXML/OBJ/GLB (skrivlös)."""
        from webb.cad_buller_api import exportera_cad_fil

        data, content_type, _, extra = exportera_cad_fil(
            self.kartverktyg, self.projekt, projekt_id, query
        )
        status, huvud, ut = _binart_svar(200, data, content_type)
        return status, {**huvud, **extra}, ut

    def kor_buller_skiss_analys(self, kropp_bytes: bytes) -> dict[str, Any]:
        """`POST /api/analys/buller`: K21-skissanalys (`buller.nord2000`, alltid skiss)."""
        from webb.cad_buller_api import kor_buller_analys
        from webb.gyf_utci import tolka_json_kropp

        return kor_buller_analys(
            self.kartverktyg,
            self.projekt,
            tolka_json_kropp(kropp_bytes),
            lager_cache=self._buller_lager,
        )

    def buller_lager_png(self, projekt: str, bild_id: str) -> tuple[bytes, dict[str, str]]:
        """Hämtar takmaskad PNG-förhandsvisning för bullerlagret (`ekvivalent_ljudniva_dba`)."""
        post = self._buller_lager.hamta(projekt, bild_id)
        if post is None:
            raise FlodenWebbFel(
                f"Bullerlagret '{bild_id}' finns inte (kör buller-skissanalysen på nytt).",
                status_kod=404,
            )
        png, u = post
        return png, {"X-Floden-Utbredning": f"{u.x_min},{u.y_min},{u.x_max},{u.y_max}"}

    def _projekt_mapp_eller_fel(
        self, projekt_id: str, *, kraver_skrivbar: bool = False
    ) -> Path | None:
        """Löser projektmappen på disk (None bara för skrivlös läsning av `demokvarteret`)."""
        pid = projekt_id.strip()
        if not pid:
            raise FlodenWebbFel("Projekt-id saknas eller är tomt.", status_kod=400)
        if pid == PROJEKT_ID_DEMO:
            if kraver_skrivbar:
                raise FlodenWebbFel(
                    "Demokvarteret är skrivskyddat och kan inte ändras.", status_kod=403
                )
            return None
        pm = self.kartverktyg.projektmapp(pid)
        if pm is None or not pm.is_dir():
            raise FlodenWebbFel(f"Okänt projekt '{pid}'.", status_kod=404)
        return pm

    def hamta_projekt_trafik_endpoint(self, projekt_id: str) -> dict[str, Any]:
        """`GET /api/projekt/<id>/trafik`: klippta väglänkar i EPSG:3011 med projektjusteringar."""
        from webb.cad_buller_api import (
            FORMAT_PROJEKT_TRAFIK_WEBB,
            KOORDINATSYSTEM_EPSG,
            hamta_projekt_trafik,
        )

        pm = self._projekt_mapp_eller_fel(projekt_id, kraver_skrivbar=False)
        if pm is None:
            return {
                "type": "FeatureCollection",
                "format": FORMAT_PROJEKT_TRAFIK_WEBB,
                "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::3011"}},
                "koordinatsystem": KOORDINATSYSTEM_EPSG,
                "projekt_id": PROJEKT_ID_DEMO,
                "har_trafiklager": False,
                "geografi": None,
                "trafik_lager_sha256": None,
                "kalla": None,
                "licens": None,
                "sammanfattning": {
                    "antal_lankar": 0,
                    "antal_med_adt": 0,
                    "antal_utan_adt": 0,
                    "antal_med_prognos": 0,
                    "antal_egna_justeringar": 0,
                    "antal_osakra": 0,
                },
                "features": [],
                "varningar": [
                    "Demokvarteret saknar trafiklager (lager.trafik); rita väg manuellt på kartan."
                ],
            }
        return hamta_projekt_trafik(pm, geo_rot=self.geomapp)

    def spara_projekt_trafik_endpoint(
        self, projekt_id: str, kropp_bytes: bytes
    ) -> dict[str, Any]:
        """`POST /api/projekt/<id>/trafik`: sparar projektets egna ÅDT-/prognosredigeringar."""
        from webb.cad_buller_api import spara_projekt_trafik

        pm = self._projekt_mapp_eller_fel(projekt_id, kraver_skrivbar=True)
        assert pm is not None
        return spara_projekt_trafik(pm, kropp_bytes, geo_rot=self.geomapp)

    def hamta_projekt_vader_luft_endpoint(self, projekt_id: str) -> dict[str, Any]:
        """`GET /api/projekt/<id>/vader_luft`: SMHI-vindros, UTCI-värmebölja och bakgrundsluft."""
        from webb.gyf_utci import hamta_projekt_vader_luft

        pm = self._projekt_mapp_eller_fel(projekt_id, kraver_skrivbar=False)
        return hamta_projekt_vader_luft(pm, geo_rot=self.geomapp)

    def kor_luft_skiss_analys_endpoint(self, kropp_bytes: bytes) -> dict[str, Any]:
        """`POST /api/analys/luft_skiss`: deterministisk Luft-skissanalys (SMHI + 3A)."""
        from webb.gyf_utci import kor_luft_skiss_analys, tolka_json_kropp

        payload = tolka_json_kropp(kropp_bytes)
        pid_ra = payload.get("omrade_id") or payload.get("projekt_id")
        pm: Path | None = None
        if isinstance(pid_ra, str) and pid_ra.strip():
            pm = self._projekt_mapp_eller_fel(pid_ra.strip(), kraver_skrivbar=False)
        return kor_luft_skiss_analys(pm, payload, geo_rot=self.geomapp)

    def hamta_projekt_ekologi_skrivbord_endpoint(self, projekt_id: str) -> dict[str, Any]:
        """`GET /api/projekt/<id>/ekologi/skrivbord`: verifierat skrivbordsunderlag + fältlager."""
        from data_inlasning.artdatabanken import OSL_VARNING
        from geografi.ekologi_skrivbord import (
            bygg_nvi_faltchecklista,
            las_ekologi_faltlager,
            las_ekologi_skrivbord,
        )
        from geografi.modell import GeografiFel
        from webb.gyf_utci import _hitta_geografi_manifest

        pm = self._projekt_mapp_eller_fel(projekt_id, kraver_skrivbar=False)
        faltlager_dict: dict[str, Any] | None = None
        avgr: tuple[float, float, float, float] | None = None
        if pm is not None:
            try:
                falt = las_ekologi_faltlager(pm)
            except GeografiFel as exc:
                raise FlodenWebbFel(str(exc), status_kod=409) from exc
            faltlager_dict = falt.som_dict() if falt is not None else None
            pfil = pm / "projekt.json"
            if pfil.is_file():
                try:
                    pdok = json.loads(pfil.read_text(encoding="utf-8"))
                    av_ra = pdok.get("avgransning_3011") if isinstance(pdok, Mapping) else None
                    if isinstance(av_ra, list) and len(av_ra) == 4:
                        vals = tuple(float(v) for v in av_ra)
                        if (
                            all(math.isfinite(v) for v in vals)
                            and vals[0] < vals[2]
                            and vals[1] < vals[3]
                        ):
                            avgr = (vals[0], vals[1], vals[2], vals[3])
                except (OSError, ValueError, TypeError):
                    avgr = None

        manifest_fil = (
            _hitta_geografi_manifest(pm, geo_rot=self.geomapp) if pm is not None else None
        )
        if manifest_fil is not None:
            try:
                underlag = las_ekologi_skrivbord(manifest_fil, karna_3011=avgr)
            except GeografiFel as exc:
                raise FlodenWebbFel(str(exc), status_kod=409) from exc
            return {
                "projekt_id": projekt_id,
                "har_skrivbord": bool(
                    underlag.skyddad_natur_sha256
                    or underlag.artfynd_sha256
                    or underlag.vmi_sha256
                    or underlag.trad_sha256
                ),
                **underlag.som_dict(),
                "faltlager": faltlager_dict,
            }

        tom_sam: dict[str, Any] = {
            "skyddad_natur_tillganglig": False,
            "artfynd_tillganglig": False,
            "vmi_tillganglig": False,
            "tradpunkter_tillganglig": False,
            "skyddade_omraden": {
                "antal": 0,
                "antal_overlappar_karna": 0,
                "overlapp_karna_m2": 0.0,
                "minsta_avstand_m": None,
                "per_skyddsform": {},
                "antal_natura2000": 0,
                "narmaste": None,
            },
            "skogliga_varden": {
                "antal": 0,
                "antal_overlappar_karna": 0,
                "overlapp_karna_m2": 0.0,
                "minsta_avstand_m": None,
                "per_kategori": {},
                "antal_nyckelbiotoper": 0,
                "antal_naturvarden": 0,
                "antal_sumpskogar": 0,
                "antal_biotopskydd": 0,
                "antal_naturvardsavtal": 0,
                "narmaste": None,
            },
            "vmi": {
                "tillganglig": False,
                "antal_polygoner": 0,
                "overlapp_karna_m2": 0.0,
                "minsta_avstand_m": None,
            },
            "artfynd_publika": None,
            "osl_varning": OSL_VARNING,
        }
        tom_fc: dict[str, Any] = {"type": "FeatureCollection", "features": []}
        return {
            "projekt_id": projekt_id,
            "har_skrivbord": False,
            "geografi": None,
            "manifest_sha256": None,
            "karna_3011": list(avgr) if avgr is not None else None,
            "lager_sha256": {
                "skyddad_natur": None,
                "artfynd_publika": None,
                "vmi": None,
                "tradpunkter": None,
            },
            "sammanfattning": tom_sam,
            "skyddade_omraden": tom_fc,
            "skogliga_varden": tom_fc,
            "publika_fynd": tom_fc,
            "artlista": None,
            "faltchecklista": list(bygg_nvi_faltchecklista(tom_sam)),
            "osl_varning": OSL_VARNING,
            "faltlager": faltlager_dict,
        }

    def importera_projekt_ekologi_faltlager_endpoint(
        self,
        projekt_id: str,
        kropp_bytes: bytes,
        query: Mapping[str, list[str]],
    ) -> dict[str, Any]:
        """`POST /api/projekt/<id>/ekologi/faltlager`: importerar NVI-/trädlager (0 PII, 10 MB)."""
        import base64
        import binascii

        from geografi.ekologi_skrivbord import MAX_FALTLAGER_BYTES, importera_ekologi_faltlager
        from geografi.modell import GeografiFel
        from webb.gyf_utci import tolka_json_kropp

        pm = self._projekt_mapp_eller_fel(projekt_id, kraver_skrivbar=True)
        assert pm is not None

        if len(kropp_bytes) > MAX_FALTLAGER_BYTES * 2:
            raise FlodenWebbFel(
                f"Uppladdningen överstiger maxgränsen ({MAX_FALTLAGER_BYTES} byte).",
                status_kod=413,
            )

        query_filnamn = (query.get("filnamn") or [""])[0].strip()
        filnamn: str
        fil_bytes: bytes

        ser_ut_som_json = kropp_bytes.lstrip().startswith(b"{")
        payload_ok: dict[str, Any] | None = None
        if not query_filnamn or ser_ut_som_json:
            try:
                cand = tolka_json_kropp(kropp_bytes)
                json_nycklar = (
                    "filnamn",
                    "innehall_base64",
                    "data_base64",
                    "fil_base64",
                    "innehall_text",
                    "text",
                )
                if any(k in cand for k in json_nycklar):
                    payload_ok = cand
            except FlodenWebbFel:
                if not query_filnamn:
                    raise

        if payload_ok is not None:
            filnamn_ra = payload_ok.get("filnamn") or query_filnamn
            if not isinstance(filnamn_ra, str) or not filnamn_ra.strip():
                raise FlodenWebbFel(
                    "Obligatoriskt fält 'filnamn' saknas (.gpkg eller .geojson).", status_kod=400
                )
            filnamn = filnamn_ra.strip()
            b64_ra = (
                payload_ok.get("innehall_base64")
                if payload_ok.get("innehall_base64") is not None
                else payload_ok.get("data_base64")
                if payload_ok.get("data_base64") is not None
                else payload_ok.get("fil_base64")
            )
            text_ra = (
                payload_ok.get("innehall_text")
                if payload_ok.get("innehall_text") is not None
                else payload_ok.get("text")
            )
            if b64_ra is not None:
                if not isinstance(b64_ra, str) or not b64_ra.strip():
                    raise FlodenWebbFel(
                        "Fältet 'innehall_base64' måste vara en base64-sträng.", status_kod=400
                    )
                if len(b64_ra) > ((MAX_FALTLAGER_BYTES * 4) // 3 + 16):
                    raise FlodenWebbFel(
                        f"Fältlagerfilen överstiger maxgränsen ({MAX_FALTLAGER_BYTES} byte).",
                        status_kod=413,
                    )
                try:
                    fil_bytes = base64.b64decode(b64_ra.strip(), validate=True)
                except (binascii.Error, ValueError) as exc:
                    raise FlodenWebbFel(f"Ogiltig base64-kodning: {exc}", status_kod=400) from exc
            elif text_ra is not None:
                if not isinstance(text_ra, str) or not text_ra:
                    raise FlodenWebbFel(
                        "Fältet 'innehall_text' måste vara en textsträng.", status_kod=400
                    )
                fil_bytes = text_ra.encode("utf-8")
            else:
                raise FlodenWebbFel(
                    "Filinnehåll saknas: ange 'innehall_base64' eller 'innehall_text' "
                    "(eller skicka rå fil med ?filnamn=...).",
                    status_kod=400,
                )
        else:
            if not query_filnamn:
                raise FlodenWebbFel(
                    "Obligatoriskt fält 'filnamn' saknas.", status_kod=400
                )
            filnamn = query_filnamn
            fil_bytes = kropp_bytes

        if len(fil_bytes) > MAX_FALTLAGER_BYTES:
            raise FlodenWebbFel(
                f"Fältlagerfilen ({len(fil_bytes)} byte) överstiger maxgränsen "
                f"({MAX_FALTLAGER_BYTES} byte).",
                status_kod=413,
            )
        try:
            post = importera_ekologi_faltlager(pm, filnamn, fil_bytes)
        except GeografiFel as exc:
            kod = 413 if "maxgränsen" in str(exc).lower() else 400
            raise FlodenWebbFel(str(exc), status_kod=kod) from exc
        return post.som_dict()

    def kor_simulering(self, kropp_bytes: bytes) -> dict[str, Any]:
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

        omrade = self.ladda_omrade(omrade_id)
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
        grann_entreer = _kopiera_entreer_fran_payload(payload)

        try:
            lapp = _bygg_projektlapp_fran_payload(payload, omrade.bas_recept_sha256)
            sektioner = self.hamta_sektioner()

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
        except (LappFel, ExperimentFel, DynamikFel, SankGrafFel, RenderingFel, ValueError) as exc:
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

    def lista_regn(self, *, region: str | None = None) -> dict[str, Any]:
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

    def kor_kumulativ_risk(self, kropp_bytes: bytes) -> dict[str, Any]:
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

        omrade = self.ladda_omrade(omrade_id)
        try:
            gransdjup_m = float(payload["gransdjup_m"])
            max_aterkomsttid_ar = float(payload.get("max_aterkomsttid_ar", 100.0))
            klimatfaktor = float(payload.get("klimatfaktor", 1.24))
            tidshorisont_ar = float(payload.get("tidshorisont_ar", 50.0))
            varaktighet_min = float(payload.get("varaktighet_min", STANDARD_VARAKTIGHET_MIN))
            regntyp = str(payload.get("regntyp", "cds")).strip().lower()
            jordart_val, gw_val, tjale_val, init_mm_val = _tolka_forluster(payload)
            raw_tider = payload.get("aterkomsttider_ar")
            aterkomsttider: list[float] | None = None
            if raw_tider is not None:
                if not isinstance(raw_tider, list):
                    raise FlodenWebbFel("'aterkomsttider_ar' måste vara en lista av tal.")
                aterkomsttider = [float(x) for x in raw_tider]
        except (TypeError, ValueError) as exc:
            raise FlodenWebbFel(f"Ogiltig riskparameter: {exc}") from exc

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

    def generera_webb_rapport(self, kropp_bytes: bytes) -> dict[str, Any]:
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

        omrade = self.ladda_omrade(omrade_id)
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

        dyn = kor_dynamik_handelsestyrd(omrade.bas_graf, regn_tid, regn_int)
        stats = _raster_statistik(dyn.max_djup_m, omrade.geo)
        titel = str(payload.get("titel") or f"Skyfallsrapport – {omrade.fall.namn}")

        raw_troskel = payload.get("skyfall_troskel_m")
        if raw_troskel is None and isinstance(payload.get("installningar"), Mapping):
            raw_troskel = payload["installningar"].get("skyfall_troskel_m")
        skyfall_troskel_m: float | None = None
        if raw_troskel is not None:
            if (
                isinstance(raw_troskel, bool)
                or not isinstance(raw_troskel, int | float)
                or not math.isfinite(float(raw_troskel))
            ):
                raise FlodenWebbFel("Fältet 'skyfall_troskel_m' ska vara ett ändligt tal.")
            t_val = float(raw_troskel)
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
        if skyfall_troskel_m is not None:
            manifest_par["skyfall_troskel_m"] = skyfall_troskel_m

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
            matvarden={
                "max_djup_m": round(stats["max_djup_m"], 4),
                "oversvammad_area_m2": round(stats["oversvammad_area_m2"], 2),
                "volymfel_rel": float(dyn.volymfel_rel),
            },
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
                tal={
                    "max_djup_m": round(stats["max_djup_m"], 4),
                    "medel_djup_m": round(stats["medel_djup_m"], 4),
                    "oversvammad_area_m2": round(stats["oversvammad_area_m2"], 2),
                    "in_m3": round(float(dyn.in_m3), 3),
                    "lagrat_m3": round(float(dyn.lagrat_m3), 3),
                    "ut_m3": round(float(dyn.ut_m3), 3),
                },
                tabeller=[
                    TabellData(
                        titel="Sammanfattning vattenbalans och djup",
                        kolumner=["Storhet", "Värde", "Enhet"],
                        rader=[
                            ["Maxdjup", round(stats["max_djup_m"], 4), "m"],
                            ["Översvämmad yta", round(stats["oversvammad_area_m2"], 2), "m²"],
                            ["Inkommande volym", round(float(dyn.in_m3), 3), "m³"],
                            ["Lagrad volym", round(float(dyn.lagrat_m3), 3), "m³"],
                            ["Utflöde", round(float(dyn.ut_m3), 3), "m³"],
                        ],
                    )
                ],
                kartor=[
                    KartReferens(
                        kart_id="max_djup",
                        titel=f"Maximalt vattendjup – {omrade.fall.namn}",
                        fil="max_djup.png",
                        kalla=" / ".join(omrade.kallor),
                    )
                ],
            )
            try:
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
            if fmt == "html" and karta_fil.is_file():
                karta_b64 = base64.b64encode(karta_fil.read_bytes()).decode("ascii")
                html_text = data_bytes.decode("utf-8").replace(
                    'src="max_djup.png"',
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

    def kor_rutt_analys(self, kropp_bytes: bytes) -> dict[str, Any]:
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

        try:
            gransdjup_m = float(payload["gransdjup_m"])
            max_aterkomsttid_ar = float(payload.get("max_aterkomsttid_ar", 100.0))
            klimatfaktor = float(payload.get("klimatfaktor", 1.24))
            tidshorisont_ar = float(payload.get("tidshorisont_ar", 50.0))
        except (TypeError, ValueError) as exc:
            raise FlodenWebbFel(f"Ogiltig ruttparameter: {exc}") from exc
        if not math.isfinite(gransdjup_m) or gransdjup_m <= 0.0:
            raise FlodenWebbFel(f"Ogiltigt gransdjup_m: {gransdjup_m} (måste vara > 0).")
        antal_insatser_raw = payload.get("antal_insatser", 0)
        if isinstance(antal_insatser_raw, bool) or not isinstance(antal_insatser_raw, int):
            raise FlodenWebbFel("Fältet 'antal_insatser' ska vara ett heltal (>= 0).")
        if antal_insatser_raw < 0 or antal_insatser_raw > 50:
            raise FlodenWebbFel("Fältet 'antal_insatser' måste vara mellan 0 och 50.")

        omrade = self.ladda_omrade(omrade_id)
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

    def projekt_for_fraga(self, ref: str, fil: Path | None = None) -> str | None:
        """Ägarprojektet för frågan `ref`, eller `None` för fristående frågor utanför projekt."""
        return self.fragor.agarprojekt_for_fil(
            ref,
            fil,
            kraver_registerid=self.konto.aktiv,
            demo_fragemapp=self._kartverktyg_fragedir(),
        )

    def konto_far_se_fraga(
        self,
        konto_id: str | None,
        ref: str,
        fil: Path | None = None,
        *,
        minst: str = "lasare",
    ) -> bool:
        """Får kontot läsa/planera/köra frågan `ref`? Inloggning av: alltid. På: minst `minst` i
        frågans ägarprojekt; fristående frågor utanför projekt bara för superadmin."""
        if not self.konto.aktiv:
            return True
        if konto_id is None:
            return False
        agarprojekt = self.projekt_for_fraga(ref, fil)
        if agarprojekt is None:
            return bool(self.konto.ar_superadmin(konto_id))
        return bool(self.konto.har_roll(konto_id, agarprojekt, minst))

    def fragor_for_konto(self, konto_id: str | None) -> dict[str, Any]:
        """`GET /api/fragor`: filtrerar projektfrågor på användarens behöriga projekt."""
        if not self.konto.aktiv:
            return self.fragor.lista_fragor()
        return self.fragor.lista_fragor(
            filtrera=lambda ref, fil: self.konto_far_se_fraga(
                konto_id, ref, fil, minst="lasare"
            )
        )

    @staticmethod
    def _begart_projekt_ur_kropp(kropp: bytes) -> str | None:
        if not kropp.strip():
            return None
        try:
            payload = json.loads(kropp.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}") from exc
        valt = payload.get("projekt_id") if isinstance(payload, Mapping) else None
        if valt is None:
            return None
        if not isinstance(valt, str) or not valt.strip():
            raise FlodenWebbFel("Fältet 'projekt_id' ska vara en text.")
        return valt

    def projekt_for_start(self, ref: str, kropp: bytes) -> str | None:
        """Projektet en körning av frågan `ref` startas i.

        Projektbundna frågor (inkl. demokvarteret) binds till sitt ägarprojekt och nekar
        motsägande `projekt_id` i kroppen (403). Fristående frågor använder begärt `projekt_id`
        eller `None`.
        """
        begart = self._begart_projekt_ur_kropp(kropp)
        agarprojekt = self.projekt_for_fraga(ref)
        if agarprojekt is not None:
            if begart is not None and begart != agarprojekt:
                raise FlodenWebbFel(
                    f"Frågan '{ref}' hör till ett annat projekt och kan inte köras i '{begart}'.",
                    status_kod=403,
                )
            return agarprojekt
        return begart

    def _forhandsgranska_fraga_ref(self, ref: str) -> ForhandsgranskningResultat:
        """Kör deterministisk förhandsgranskning (A9) mot serverns RAM- och tidsgräns."""
        _, fraga = self.fragor._las(ref)  # noqa: SLF001 - samma paket
        plan = self.fragor._planera(fraga)  # noqa: SLF001 - samma paket
        return forhandsgranska(
            plan,
            ram_grans_mb=self.fragor.jobb_max_ram_mb,
            tid_grans_s=self.fragor.jobb_max_tid_s,
        )

    def _rensa_cache_efter_flytt(self, projekt_id: str) -> None:
        """Ogiltigförklarar minnescacher för projektet efter en lyckad geografiflytt (A8)."""
        with self._lock:
            nycklar = [k for k in list(self._projektmodell_cache) if k[0] == projekt_id]
            for nyckel in nycklar:
                self._projektmodell_cache.pop(nyckel, None)
        if self._kartverktyg is not None:
            self._kartverktyg.glom_projekt(projekt_id)
        if self._vy3d is not None:
            vy_lock = getattr(self._vy3d, "_lock", None)
            if vy_lock is not None:
                with vy_lock:
                    terrang = getattr(self._vy3d, "_terrang_per_projekt", None)
                    if isinstance(terrang, dict):
                        terrang.pop(projekt_id, None)
                    minne = getattr(self._vy3d, "_minne", None)
                    if isinstance(minne, dict):
                        minne.clear()

    def flytta_projekt_endpoint(
        self,
        projekt_id: str,
        kropp: bytes,
        *,
        utford_av: str | None = None,
    ) -> dict[str, Any]:
        """`POST /api/projekt/<id>/flytta`: torrkör eller genomför projektflytt (A8)."""
        if projekt_id in (PROJEKT_ID_DEMO, self.konto.konfig.demoprojekt):
            raise FlodenWebbFel(
                "Demokvarteret kan inte flyttas till en annan geografi.", status_kod=409
            )
        try:
            payload = json.loads(kropp.decode("utf-8") or "null")
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise FlodenWebbFel("Kroppen ska vara giltig JSON.", status_kod=400) from exc
        if not isinstance(payload, Mapping):
            raise FlodenWebbFel("Kroppen ska vara ett JSON-objekt.", status_kod=400)

        tillatna = {"geografi", "ny_geografi", "till", "torrkor", "inkluder_skyfall", "regn_mm"}
        okanda = sorted(set(payload) - tillatna)
        if okanda:
            raise FlodenWebbFel(f"Okända fält: {', '.join(okanda)}.", status_kod=400)

        ny_ref = payload.get("geografi") or payload.get("ny_geografi") or payload.get("till")
        if not isinstance(ny_ref, str) or not ny_ref.strip():
            raise FlodenWebbFel(
                "Ange målgeografi i fältet 'geografi' (t.ex. goteborg-test@v2).", status_kod=400
            )
        torrkor = payload.get("torrkor", False)
        if not isinstance(torrkor, bool):
            raise FlodenWebbFel("Fältet 'torrkor' måste vara true eller false.", status_kod=400)
        inkluder_skyfall = payload.get("inkluder_skyfall", True)
        if not isinstance(inkluder_skyfall, bool):
            raise FlodenWebbFel(
                "Fältet 'inkluder_skyfall' måste vara true eller false.", status_kod=400
            )
        regn_mm = payload.get("regn_mm")
        if regn_mm is not None and (
            isinstance(regn_mm, bool) or not isinstance(regn_mm, int | float)
        ):
            raise FlodenWebbFel("Fältet 'regn_mm' måste vara ett positivt tal.", status_kod=400)

        mapp = hitta_projektmapp(
            self.projektmapp, projekt_id, tillat_projektid=not self.konto.aktiv
        )
        if mapp is None:
            raise FlodenWebbFel(f"Okänt projekt '{projekt_id}'.", status_kod=404)

        if torrkor:
            diff = torrkor_projektflytt(
                mapp,
                self.geomapp,
                ny_ref.strip(),
                inkluder_skyfall=inkluder_skyfall,
                regn_mm=float(regn_mm) if regn_mm is not None else None,
            )
            return {
                "status": "torrkort",
                "torrkor": True,
                "projekt_id": projekt_id,
                "fran_geografi": diff.fran_geografi,
                "till_geografi": diff.till_geografi,
                "fran_sha256": diff.fran_sha256,
                "till_sha256": diff.till_sha256,
                "diff": diff.till_dict(),
                "varningar": list(diff.varningar),
            }

        korningar = self.fragor.korningar_for_projekt(projekt_id)
        if any(k.status in ("ko", "kor") for k in korningar):
            raise FlodenWebbFel(
                "Projektet har en pågående körning. Vänta tills den är klar innan flytt.",
                status_kod=409,
            )

        kommun_override = None
        if self._projektskapa is not None and self._projektskapa.kommun_for is not None:
            from geografi.modell import GeografiFel, tolka_ref

            try:
                gid, _ = tolka_ref(ny_ref.strip())
                kommun_override = self._projektskapa.kommun_for(gid)
            except GeografiFel:
                pass

        res = flytta_projekt(
            mapp,
            self.geomapp,
            ny_ref.strip(),
            utford_av=utford_av,
            kommun=kommun_override,
            konfig_rot=self.konfig_fil.resolve().parent,
            inkluder_skyfall=inkluder_skyfall,
            regn_mm=float(regn_mm) if regn_mm is not None else None,
        )
        self._rensa_cache_efter_flytt(projekt_id)
        _logg.info(
            "projekt flyttat projekt=%s fran=%s till=%s",
            projekt_id,
            res["fran_geografi"],
            res["till_geografi"],
        )
        return {**res, "projekt_id": projekt_id}

    def _hantera_fragor(
        self, verb: str, sokvag: str, kropp: bytes = b""
    ) -> tuple[int, dict[str, str], bytes]:
        delar = [urllib.parse.unquote(d) for d in sokvag.split("/") if d][2:]
        if verb == "GET" and not delar:
            return _json_svar(200, self.fragor.lista_fragor())
        if verb == "GET" and len(delar) == 1:
            return _json_svar(200, self.fragor.hamta_fraga(delar[0]))
        if verb == "POST" and len(delar) == 2 and delar[1] == "plan":
            plan_svar = self.fragor.planera_fraga(delar[0])
            granskning = self._forhandsgranska_fraga_ref(delar[0])
            return _json_svar(200, {**plan_svar, "forhandsgranskning": granskning.till_dict()})
        if verb == "POST" and len(delar) == 2 and delar[1] == "kor":
            projekt_id = self.projekt_for_start(delar[0], kropp)
            self.fragor._kontrollera_diskutrymme()  # noqa: SLF001 - 507 före cachemapp skapas
            granskning = self._forhandsgranska_fraga_ref(delar[0])
            if not granskning.godkand:
                fel = ForhandsgranskningFel(granskning)
                return _json_svar(
                    422,
                    {
                        "fel": str(fel),
                        "status": 422,
                        "hinder": list(granskning.hinder),
                        "atgarder": list(granskning.atgarder),
                        "forhandsgranskning": granskning.till_dict(),
                    },
                )
            svar = self.fragor.starta_korning(delar[0], projekt_id)
            return _json_svar(202, svar)
        return _json_svar(404, {"fel": f"Okänd endpoint: {verb} {sokvag}", "status": 404})

    def _hantera_kartverktyg(
        self,
        verb: str,
        sokvag: str,
        kropp: bytes,
        query: Mapping[str, list[str]],
    ) -> tuple[int, dict[str, str], bytes]:
        """`/api/kartverktyg/...`: underlag (WMS, ortofoto) och ritade planförslag."""
        delar = [urllib.parse.unquote(d) for d in sokvag.split("/") if d][2:]
        kv = self.kartverktyg

        def json_kropp() -> dict[str, Any]:
            if not kropp:
                return {}
            try:
                d = json.loads(kropp.decode("utf-8"))
            except ValueError as exc:
                raise FlodenWebbFel("Anropet är inte giltig JSON.", status_kod=400) from exc
            if not isinstance(d, dict):
                raise FlodenWebbFel("Anropet måste vara ett JSON-objekt.", status_kod=400)
            return d

        if delar[:1] == ["wms"]:
            if verb == "POST" and delar == ["wms", "lager"]:
                return _json_svar(200, kv.wms_lager(json_kropp()))
            if verb == "GET" and delar == ["wms", "bild"]:
                data, typ = kv.wms_bild(query)
                return _binart_svar(200, data, typ)
            return _json_svar(404, {"fel": f"Okänd endpoint: {verb} {sokvag}", "status": 404})
        if not delar:
            return _json_svar(404, {"fel": f"Okänd endpoint: {verb} {sokvag}", "status": 404})
        projekt, rest = delar[0], delar[1:]
        if verb == "GET" and not rest:
            return _json_svar(200, kv.projektinfo(projekt))
        if verb == "GET" and rest == ["ortofoto.png"]:
            png, extra = kv.ortofoto_png(projekt)
            status, huvud, ut = _binart_svar(200, png, "image/png")
            return status, {**huvud, **extra}, ut
        if verb == "GET" and len(rest) == 2 and rest[0] == "geometri" and rest[1].endswith(".png"):
            png, extra = kv.geometri_png(projekt, rest[1].removesuffix(".png"))
            status, huvud, ut = _binart_svar(200, png, "image/png")
            return status, {**huvud, **extra}, ut
        if (
            verb == "GET"
            and len(rest) == 2
            and rest[0] == "varmestress"
            and rest[1].endswith(".png")
        ):
            png, extra = self.varmestress_lager_png(projekt, rest[1].removesuffix(".png"))
            status, huvud, ut = _binart_svar(200, png, "image/png")
            return status, {**huvud, **extra}, ut
        if (
            verb == "GET"
            and len(rest) == 2
            and rest[0] == "buller"
            and rest[1].endswith(".png")
        ):
            png, extra = self.buller_lager_png(projekt, rest[1].removesuffix(".png"))
            status, huvud, ut = _binart_svar(200, png, "image/png")
            return status, {**huvud, **extra}, ut
        if verb == "GET" and rest == ["hojd"]:
            # Markhöjden under pekaren (steg 2 och 4): samma behörighet som övriga projektdata.
            def _tal(namn: str) -> float:
                try:
                    return float((query.get(namn) or [""])[0])
                except ValueError:
                    return float("nan")

            return _json_svar(200, kv.markhojd(projekt, _tal("e"), _tal("n")))
        if verb == "POST" and rest == ["sektion"]:
            kropp_s = json_kropp()
            korning_id = kropp_s.get("korning_id")
            if korning_id is not None and korning_id != "":
                if not isinstance(korning_id, str):
                    raise FlodenWebbFel(
                        "Fältet 'korning_id' måste vara en text eller null.", status_kod=400
                    )
                if self.projekt_for_korning(korning_id.strip()) != projekt:
                    raise FlodenWebbFel(f"Okänd körning '{korning_id}'.", status_kod=404)
            return _json_svar(
                200,
                kv.sektion(
                    projekt,
                    kropp_s.get("punkter"),
                    korning_id=korning_id,
                    fore_lager=kropp_s.get("fore_lager"),
                    efter_lager=kropp_s.get("efter_lager"),
                    steg_m=kropp_s.get("steg_m"),
                ),
            )
        if verb == "POST" and rest == ["validera"]:
            return _json_svar(200, kv.validera(projekt, json_kropp()))
        if verb == "POST" and rest == ["skarvatgard"]:
            return _json_svar(200, kv.skarvatgard(projekt, json_kropp()))
        if rest[:1] == ["lage-idag"]:
            # Läget idag (U5a): bara `fore`, inget förslag; utredare för POST.
            kropp_l = json_kropp() if verb == "POST" else {}
            valda_l = [str(x) for x in kropp_l.get("analyser", [])]
            avt_l = kropp_l.get("avtappning_mm_h")
            regn_l = kropp_l.get("regn")
            sol_l = kropp_l.get("sol")
            metod_l = kropp_l.get("skyfall_metod")
            forlust_l = kropp_l.get("forlust_profil")
            inf_l = kropp_l.get("infiltration")
            if verb == "POST" and rest == ["lage-idag", "plan"]:
                return _json_svar(
                    200,
                    kv.planera_lage_idag(
                        projekt,
                        valda_l,
                        avt_l,
                        regn_l,
                        sol_l,
                        metod_l,
                        forlust_profil=forlust_l,
                        infiltration=inf_l,
                    ),
                )
            if verb == "POST" and rest == ["lage-idag", "kor"]:
                return _json_svar(
                    202,
                    kv.kor_lage_idag(
                        projekt,
                        valda_l,
                        avt_l,
                        regn_l,
                        sol_l,
                        metod_l,
                        forlust_profil=forlust_l,
                        infiltration=inf_l,
                    ),
                )
            if verb == "GET" and rest == ["lage-idag", "status"]:
                return _json_svar(200, kv.status_lage_idag(projekt))
            return _json_svar(404, {"fel": f"Okänd endpoint: {verb} {sokvag}", "status": 404})
        if verb == "GET" and rest == ["scenarier"]:
            return _json_svar(200, kv.lista_scenarier(projekt))
        if verb == "POST" and rest == ["scenarier"]:
            return _json_svar(200, kv.spara_scenario(projekt, None, json_kropp()))
        if len(rest) >= 2 and rest[0] == "scenarier":
            namn = rest[1]
            tail = rest[2:]
            if verb == "GET" and not tail:
                return _json_svar(200, kv.hamta_scenario(projekt, namn))
            if verb == "POST" and not tail:
                return _json_svar(200, kv.spara_scenario(projekt, namn, json_kropp()))
            if verb == "POST" and tail == ["byt-namn"]:
                nytt_namn = str(json_kropp().get("namn", ""))
                return _json_svar(200, kv.byt_namn(projekt, namn, nytt_namn))
            if verb == "POST" and tail == ["ta-bort"]:
                return _json_svar(200, kv.ta_bort_scenario(projekt, namn))
            kropp_d = json_kropp() if verb == "POST" else {}
            valda = [str(x) for x in kropp_d.get("analyser", [])]
            avt = kropp_d.get("avtappning_mm_h")
            regn = kropp_d.get("regn")
            sol = kropp_d.get("sol")
            metod_d = kropp_d.get("skyfall_metod")
            forlust_d = kropp_d.get("forlust_profil")
            inf_d = kropp_d.get("infiltration")
            if verb == "POST" and tail == ["plan"]:
                return _json_svar(
                    200,
                    kv.planera(
                        projekt,
                        namn,
                        valda,
                        avt,
                        regn,
                        sol,
                        metod_d,
                        forlust_profil=forlust_d,
                        infiltration=inf_d,
                    ),
                )
            if verb == "POST" and tail == ["kor"]:
                return _json_svar(
                    202,
                    kv.kor(
                        projekt,
                        namn,
                        valda,
                        avt,
                        regn,
                        sol,
                        metod_d,
                        forlust_profil=forlust_d,
                        infiltration=inf_d,
                    ),
                )
            if verb == "GET" and tail == ["status"]:
                return _json_svar(200, kv.status(projekt, namn))
        return _json_svar(404, {"fel": f"Okänd endpoint: {verb} {sokvag}", "status": 404})

    def _hantera_3d(
        self, verb: str, sokvag: str, query: Mapping[str, list[str]]
    ) -> tuple[int, dict[str, str], bytes]:
        """`/api/3d/<projekt>/...`: terräng, byggnader, resultat och fasadpunkter som buffertar."""
        delar = [urllib.parse.unquote(d) for d in sokvag.split("/") if d][2:]
        ej = _json_svar(404, {"fel": f"Okänd endpoint: {verb} {sokvag}", "status": 404})
        if verb != "GET" or not delar:
            return ej
        projekt, rest = delar[0], delar[1:]
        v = self.vy3d

        def heltal(text: str, namn: str) -> int:
            try:
                return int(text)
            except ValueError as exc:
                raise FlodenWebbFel(f"{namn} måste vara ett heltal.", status_kod=400) from exc

        def buffert(data: bytes) -> tuple[int, dict[str, str], bytes]:
            status, huvud, ut = _binart_svar(200, data, "application/octet-stream")
            huvud["Cache-Control"] = "private, max-age=300"
            return status, huvud, ut

        def q(namn: str) -> str | None:
            v = query.get(namn)
            return v[0] if v else None

        if not rest:
            return _json_svar(200, v.info(projekt))
        if rest[0] == "terrang" and len(rest) == 4:
            return buffert(v.terrang_ruta(projekt, *(heltal(x, "Rutindex") for x in rest[1:])))
        if rest[0] == "byggnader" and len(rest) == 1:
            return buffert(v.byggnader(projekt, q("korning"), q("scenario")))
        if rest[0] == "mark" and len(rest) == 6:
            lod, tx, ty = (heltal(x, "Rutindex") for x in rest[3:])
            return buffert(v.mark_ruta(projekt, rest[1], rest[2], lod, tx, ty))
        if rest[0] == "fasad" and len(rest) == 3:
            return buffert(v.fasad(projekt, rest[1], rest[2], q("analys") or "vsc", q("jamfor")))
        if rest[0] == "korning" and len(rest) == 2:
            return _json_svar(200, v.korningsinfo(projekt, rest[1]))
        return ej

    def _hantera_korningar(
        self, verb: str, sokvag: str, query: Mapping[str, list[str]] | None = None
    ) -> tuple[int, dict[str, str], bytes]:
        delar = [urllib.parse.unquote(d) for d in sokvag.split("/") if d][2:]
        query = query or {}
        if verb == "GET" and not delar:
            return _json_svar(200, self.fragor.lista_korningar())
        if verb == "GET" and len(delar) == 1:
            return _json_svar(200, self.fragor.korning_status(delar[0]))
        if verb == "GET" and len(delar) == 2 and delar[1] == "resultat":
            return _json_svar(200, self.fragor.resultat(delar[0]))
        if verb == "GET" and len(delar) == 2 and delar[1] == "tidsserie":
            scenario = query.get("scenario", [""])[0] or None
            return _json_svar(200, self.fragor.tidsserie(delar[0], scenario))
        if (
            verb == "GET"
            and len(delar) == 4
            and delar[1] == "tidssteg"
            and delar[3].endswith(".png")
        ):
            raw_idx = delar[3].removesuffix(".png")
            if not raw_idx.isdigit():
                raise FlodenWebbFel(f"Ogiltigt tidsstegsindex: {raw_idx!r}.", status_kod=400)
            png = self.fragor.tidssteg_png(delar[0], delar[2], int(raw_idx))
            return _binart_svar(200, png, "image/png")
        if verb == "GET" and len(delar) == 2 and delar[1] == "marksiffror":
            return _json_svar(
                200, self.projekt.marksiffror_for(delar[0], query.get("lager", [""])[0])
            )
        if verb == "GET" and len(delar) == 2 and delar[1] == "avlasning":
            try:
                e = float(query.get("e", [""])[0])
                n = float(query.get("n", [""])[0])
            except ValueError as exc:
                raise FlodenWebbFel("Parametrarna e och n måste vara tal.", status_kod=400) from exc
            if not (math.isfinite(e) and math.isfinite(n)):
                raise FlodenWebbFel("Parametrarna e och n måste vara ändliga.", status_kod=400)
            lager = query.get("lager", [""])[0]
            return _json_svar(200, self.fragor.avlasning(delar[0], lager, e, n))
        if verb == "GET" and len(delar) == 3 and delar[1] == "lager" and delar[2].endswith(".png"):
            png = self.fragor.lager_png(delar[0], delar[2].removesuffix(".png"))
            return _binart_svar(200, png, "image/png")
        if verb == "GET" and len(delar) == 4 and delar[1] == "vektor":

            def _tal(namn: str) -> float | None:
                raa = query.get(namn, [""])[0]
                if raa == "":
                    return None
                try:
                    return float(raa)
                except ValueError as exc:
                    raise FlodenWebbFel(
                        f"Parametern {namn} måste vara ett tal.", status_kod=400
                    ) from exc

            return _json_svar(
                200,
                self.fragor.vektor(
                    delar[0],
                    delar[2],
                    delar[3].removesuffix(".json"),
                    min_yta_m2=_tal("min_yta_m2"),
                    min_volym_m3=_tal("min_volym_m3"),
                    min_djup_m=_tal("min_djup_m"),
                ),
            )
        if verb == "GET" and len(delar) == 2 and delar[1] == "sanka":
            try:
                e = float(query.get("e", [""])[0])
                n = float(query.get("n", [""])[0])
            except ValueError as exc:
                raise FlodenWebbFel("Parametrarna e och n måste vara tal.", status_kod=400) from exc
            if not (math.isfinite(e) and math.isfinite(n)):
                raise FlodenWebbFel("Parametrarna e och n måste vara ändliga.", status_kod=400)
            return _json_svar(
                200, self.fragor.sanka(delar[0], e, n, query.get("scenario", [""])[0] or None)
            )
        if verb == "GET" and len(delar) >= 3 and delar[1] == "fil":
            innehall, typ = self.fragor.fil(delar[0], "/".join(delar[2:]))
            return _binart_svar(200, innehall, typ)
        if verb == "GET" and len(delar) >= 3 and delar[1] == "tabell":
            return _json_svar(200, self.fragor.tabell(delar[0], "/".join(delar[2:])))
        return _json_svar(404, {"fel": f"Okänd endpoint: {verb} {sokvag}", "status": 404})

    def projekt_for_korning(self, korning_id: str) -> str | None:
        """Projektet en körning hör till, eller None (testsvit, äldre körningar).

        Körningens eget `projekt_id` (`korning.json`) gäller först. Demokörningarna som
        `demo.json` pekar ut hör till demokvarteret. Annat finns inte att gå på: K0-manifestet
        (`run.json`) har ingen projektuppgift, och registrets projekt har inga körningar än."""
        k = self.fragor.korning_eller_none(korning_id)
        if k is not None and k.projekt_id:
            return k.projekt_id
        demo = self.fragor.demo()
        if demo.get("finns"):
            for post in demo.get("delar", {}).values():
                if isinstance(post, Mapping) and post.get("korning_id") == korning_id:
                    return PROJEKT_ID_DEMO
        return None

    def korningsunderlag(self, korning_id: str) -> dict[str, Any]:
        """Vad en körning är för slags underlag (K48, additivt).

        `slag` är `forslag` (körd för ett ritat förslag; `scenario` har då `slug` och `namn` när
        kopplingen finns kvar), `lage_idag` (befintligt läge utan förslag, U5a; projektets egen
        körning), `egen` (annan körning i projektet, till exempel via MCP), `demo`
        (demokörningen som följer med projektet, inget eget förslag) eller `okand`."""
        k = self.fragor.korning_eller_none(korning_id)
        projekt = self.projekt_for_korning(korning_id)
        if k is None or projekt is None:
            return {"slag": "okand", "scenario": None}
        sc = self.kartverktyg.scenarier_per_korning(projekt).get(korning_id)
        if sc is not None:
            return {"slag": "forslag", "scenario": sc}
        if str(k.fraga_id).startswith(LAGE_IDAG_PREFIX):
            return {"slag": "lage_idag", "scenario": None}
        if str(k.fraga_id).startswith("rita-"):
            return {"slag": "forslag", "scenario": None}
        if not k.projekt_id:
            return {"slag": "demo", "scenario": None}
        return {"slag": "egen", "scenario": None}

    def konto_far_se_korning(self, konto_id: str | None, korning_id: str) -> bool:
        """Får kontot läsa körningen? Inloggning av: alltid. På: minst `lasare` i körningens
        projekt (demokvarteret följer `demoprojekt_roll`); körning utan projekt bara för
        superadmin; utan konto aldrig. Samma regel för webben och MCP-verktygen."""
        if not self.konto.aktiv:
            return True
        if konto_id is None:
            return False
        projekt_id = self.projekt_for_korning(korning_id)
        if projekt_id is None:
            return self.konto.ar_superadmin(konto_id)
        return self.konto.har_roll(konto_id, projekt_id, "lasare")

    def korningar_for_konto(self, konto_id: str | None) -> dict[str, Any]:
        """`GET /api/korningar` och MCP `korningar_lista`: bara körningar kontot får se."""
        alla = self.fragor.lista_korningar()
        if not self.konto.aktiv:
            return alla
        return {
            "korningar": [
                k for k in alla["korningar"] if self.konto_far_se_korning(konto_id, k["korning_id"])
            ]
        }

    def projekt_lista_for(
        self, konto_id: str | None, arkiverade: bool = False
    ) -> dict[str, Any]:
        """Projekten ett konto har tillgång till (`GET /api/projekt` och MCP `projekt_lista`).

        Inloggning av (lokalt): demokvarteret om det är byggt, som förut. Inloggning på:
        demokvarteret (om `demoprojekt_roll` inte är `av`) och projekten där kontot har en
        effektiv roll (uttrycklig, eller ur organisationsrollen: `Register.effektiv_projektroll`,
        fältet `kalla` säger vilket); inget annat, och ingenting alls utan konto. Projekt ur
        registret har ännu inga beräkningar (`finns` är falskt) tills de kopplas till körningar."""
        demo: list[dict[str, Any]] = self.projekt.lista()["projekt"]
        if not self.konto.aktiv:
            return {"projekt": demo}
        if konto_id is None:
            return {"projekt": []}
        demo_roll = self.konto.demoroll()
        ut: list[dict[str, Any]] = (
            [{**p, "roll": demo_roll, "finns": True} for p in demo]
            if demo_roll and not arkiverade
            else []
        )
        for p in self.konto.projekt_for_konto(konto_id, arkiverade):
            ut.append(
                {
                    "id": p["id"],
                    "namn": p["namn"],
                    "undertitel": "Projekt",
                    "paahittat": False,
                    "beskrivning": "",
                    "roll": p["roll"],
                    "kalla": p["kalla"],
                    "organisation_synlig": p["organisation_synlig"],
                    "arkiverad": p["arkiverad"],
                    "finns": False,
                }
            )
        return {"projekt": ut}

    def _projekt_svar_for_konto(
        self, sokvag: str, konto_id: str, arkiverade: bool = False
    ) -> tuple[int, list[tuple[str, str]], bytes] | None:
        """`GET /api/projekt` (kontots projekt) och `GET /api/projekt/<id>` för ett projekt ur
        registret. Demokvarteret och allt annat lämnas åt `hantera_forfragan` (None)."""
        delar = [urllib.parse.unquote(d) for d in sokvag.split("/") if d]
        if delar[:2] != ["api", "projekt"] or len(delar) > 3:
            return None
        if len(delar) == 2:
            svar = self.projekt_lista_for(konto_id, arkiverade)
        else:
            lista = [
                *self.projekt_lista_for(konto_id)["projekt"],
                *self.projekt_lista_for(konto_id, True)["projekt"],
            ]
            rad = next((p for p in lista if p["id"] == delar[2]), None)
            if rad is None or rad.get("finns"):
                return None
            svar = {**rad, "beskrivning": "Projektet har inga beräkningar än."}
        status, headers, kropp = _json_svar(200, svar)
        ut = [(k, v) for k, v in headers.items() if not k.lower().startswith("access-control-")]
        return status, ut, kropp

    def hantera_forfragan(
        self,
        metod: str,
        sokvag: str,
        kropp: bytes = b"",
    ) -> tuple[int, dict[str, str], bytes]:
        """Hanterar en HTTP-förfrågan och returnerar `(status, headers, json_bytes)`."""
        verb = metod.upper().strip()
        if verb == "OPTIONS":
            return _json_svar(200, {"status": "ok"})

        parsed = urllib.parse.urlsplit(sokvag)
        ren_sokvag = parsed.path.rstrip("/") or "/"
        query = urllib.parse.parse_qs(parsed.query)

        try:
            if verb == "GET" and ren_sokvag == "/api/halsa":
                return _json_svar(200, self.halsa())

            if verb == "GET" and ren_sokvag == "/api/ekologi/natverk":
                return _json_svar(200, self.ekologi_natverk_lista())

            if verb == "GET" and ren_sokvag == "/api/regn":
                region_param = query.get("region", [None])[0]
                return _json_svar(200, self.lista_regn(region=region_param))

            if verb == "GET" and ren_sokvag == "/api/fragekatalog":
                return _json_svar(200, self.fragekatalog(query))

            if verb == "GET" and ren_sokvag == "/api/moduler":
                return _json_svar(200, lista_moduler(self._demo_moduler()))

            if verb == "GET" and ren_sokvag == "/api/geografi/forberaknade":
                return _json_svar(200, self.forberaknade_geografier())

            if ren_sokvag == "/api/projekt" or ren_sokvag.startswith("/api/projekt/"):
                delar_p = [urllib.parse.unquote(d) for d in ren_sokvag.split("/") if d][2:]
                if verb == "POST" and len(delar_p) == 2 and delar_p[1] == "rapporter":
                    return _json_svar(202, self.rapportjobb.starta(delar_p[0], kropp))
                if verb == "POST" and len(delar_p) == 2 and delar_p[1] == "flytta":
                    return _json_svar(200, self.flytta_projekt_endpoint(delar_p[0], kropp))
                if verb == "POST" and len(delar_p) == 2 and delar_p[1] == "trafik":
                    return _json_svar(200, self.spara_projekt_trafik_endpoint(delar_p[0], kropp))
                if (
                    verb == "POST"
                    and len(delar_p) == 3
                    and delar_p[1] == "ekologi"
                    and delar_p[2] == "faltlager"
                ):
                    return _json_svar(
                        200,
                        self.importera_projekt_ekologi_faltlager_endpoint(delar_p[0], kropp, query),
                    )
                if (
                    verb == "POST"
                    and len(delar_p) == 3
                    and delar_p[1] == "cad"
                    and delar_p[2] == "importera"
                ):
                    return _json_svar(200, self.importera_cad(delar_p[0], kropp, query))
                if verb != "GET":
                    return _json_svar(405, {"fel": "Metoden är inte tillåten.", "status": 405})
                delar = [urllib.parse.unquote(d) for d in ren_sokvag.split("/") if d][2:]
                if not delar:
                    return _json_svar(200, self.projekt.lista())
                if len(delar) == 1:
                    svar = self.projekt.hamta(delar[0])
                    svar["rapporter"] = self.rapporter_for(delar[0])
                    return _json_svar(200, svar)
                if len(delar) == 2 and delar[1] == "trafik":
                    return _json_svar(200, self.hamta_projekt_trafik_endpoint(delar[0]))
                if len(delar) == 2 and delar[1] == "vader_luft":
                    return _json_svar(200, self.hamta_projekt_vader_luft_endpoint(delar[0]))
                if len(delar) == 3 and delar[1] == "ekologi" and delar[2] == "skrivbord":
                    return _json_svar(200, self.hamta_projekt_ekologi_skrivbord_endpoint(delar[0]))
                if len(delar) == 3 and delar[1] == "cad" and delar[2] == "exportera":
                    return self.exportera_cad(delar[0], query)
                if len(delar) == 2 and delar[1] == "rapporter":
                    return _json_svar(
                        200,
                        {
                            "rapporter": self.rapporter_for(delar[0]),
                            **self.rapportjobb.mojligheter(delar[0]),
                        },
                    )
                if len(delar) == 4 and delar[1] == "rapporter" and delar[2] == "jobb":
                    return _json_svar(200, self.rapportjobb.status(delar[0], delar[3]))
                if len(delar) == 3 and delar[1] == "rapporter":
                    return _json_svar(200, self.rapport_innehall(delar[0], delar[2]))
                if len(delar) == 5 and delar[1] == "rapporter" and delar[3] == "fil":
                    return self.rapportfil(delar[0], delar[2], delar[4])

            if ren_sokvag == "/api/fragor" or ren_sokvag.startswith("/api/fragor/"):
                return self._hantera_fragor(verb, ren_sokvag, kropp)

            if ren_sokvag.startswith("/api/kartverktyg/"):
                return self._hantera_kartverktyg(verb, ren_sokvag, kropp, query)

            if ren_sokvag.startswith("/api/3d/"):
                return self._hantera_3d(verb, ren_sokvag, query)

            if verb == "GET" and ren_sokvag == "/api/demo":
                return _json_svar(200, self.fragor.demo())

            if ren_sokvag == "/api/korningar" or ren_sokvag.startswith("/api/korningar/"):
                return self._hantera_korningar(verb, ren_sokvag, query)

            if verb == "GET" and ren_sokvag == "/api/omraden":
                return _json_svar(200, self.lista_omraden())

            if verb == "GET" and ren_sokvag.startswith("/api/omraden/"):
                delar = [d for d in ren_sokvag.split("/") if d]
                if (
                    len(delar) == 4
                    and delar[0] == "api"
                    and delar[1] == "omraden"
                    and delar[3] == "lager"
                ):
                    omrade_id = urllib.parse.unquote(delar[2])
                    return _json_svar(200, self.hamta_omrade_lager(omrade_id))

            if verb == "POST" and ren_sokvag == "/api/kor":
                return _json_svar(200, self.kor_simulering(kropp))

            if verb == "POST" and ren_sokvag == "/api/risk":
                return _json_svar(200, self.kor_kumulativ_risk(kropp))

            if verb == "POST" and ren_sokvag == "/api/rapport":
                return _json_svar(200, self.generera_webb_rapport(kropp))

            if verb == "POST" and ren_sokvag == "/api/rutt":
                return _json_svar(200, self.kor_rutt_analys(kropp))

            if verb == "POST" and ren_sokvag == "/api/analys/bifurkationer":
                return _json_svar(200, self.kor_bifurkation_analys(kropp))

            if verb == "POST" and ren_sokvag == "/api/analys/intervall":
                return _json_svar(200, self.kor_intervall_analys(kropp))

            if verb == "POST" and ren_sokvag == "/api/analys/svf-intervall":
                return _json_svar(200, self.kor_svf_intervall_analys(kropp))

            if verb == "GET" and ren_sokvag == "/api/analys/ekologi":
                return _json_svar(200, self.hamta_ekologi_analys(query))

            if verb == "POST" and ren_sokvag == "/api/analys/ekologi":
                return _json_svar(200, self.kor_ekologi_analys(kropp))

            if verb == "POST" and ren_sokvag == "/api/analys/ekologi-atgarder":
                return _json_svar(200, self.kor_ekologi_atgarder_celf(kropp))

            if verb == "POST" and ren_sokvag == "/api/analys/buller":
                return _json_svar(200, self.kor_buller_skiss_analys(kropp))

            if verb == "POST" and ren_sokvag == "/api/analys/buller-skarmar":
                return _json_svar(200, self.kor_buller_optimering_analys(kropp))

            if verb == "POST" and ren_sokvag == "/api/analys/luft-mkn":
                return _json_svar(200, self.kor_luft_mkn_analys(kropp))

            if verb == "POST" and ren_sokvag == "/api/analys/luft-atgarder":
                return _json_svar(200, self.kor_luft_atgarder_celf(kropp))

            if verb == "POST" and ren_sokvag == "/api/analys/luft_skiss":
                return _json_svar(200, self.kor_luft_skiss_analys_endpoint(kropp))

            if verb == "GET" and ren_sokvag == "/api/analys/gyf":
                return _json_svar(200, self.hamta_gyf_analys(query))

            if verb == "POST" and ren_sokvag == "/api/analys/gyf":
                return _json_svar(200, self.kor_gyf_analys(kropp))

            if verb == "GET" and ren_sokvag == "/api/analys/troskel":
                return _json_svar(200, self.hamta_troskel_analys(query))

            if verb == "GET" and ren_sokvag == "/api/analys/troskel/bild":
                png = self.hamta_troskel_bild(query)
                status_t, huvud_t, ut_t = _binart_svar(200, png, "image/png")
                huvud_t["Cache-Control"] = "private, max-age=300"
                return status_t, huvud_t, ut_t

            if verb == "GET" and ren_sokvag == "/api/analys/varmestress":
                return _json_svar(200, self.hamta_varmestress_analys(query))

            if verb == "POST" and ren_sokvag == "/api/analys/varmestress":
                return _json_svar(200, self.kor_varmestress_analys(kropp))

            if ren_sokvag.startswith(PROV_PREFIX):
                status, svar = prov_svar(verb, ren_sokvag)
                return _json_svar(status, svar)

            return _json_svar(
                404,
                {
                    "fel": f"Okänd endpoint: {verb} {ren_sokvag}",
                    "status": 404,
                },
            )
        except FlodenWebbFel as exc:
            status, headers, kropp = _json_svar(
                exc.status_kod,
                {
                    "fel": str(exc),
                    "status": exc.status_kod,
                },
            )
            retry_after = getattr(exc, "retry_after_s", None)
            if retry_after is not None:
                headers["Retry-After"] = str(int(retry_after))
            elif exc.status_kod == 503:
                headers["Retry-After"] = "5"
            return status, headers, kropp
        except Exception:  # noqa: BLE001 - returnera tydligt API-fel utan tyst krasch
            _logg.exception("Oväntat fel i webb-API (%s %s)", verb, ren_sokvag)
            return _json_svar(
                500,
                {
                    "fel": "Internt serverfel.",
                    "status": 500,
                },
            )

    def hantera_http(
        self,
        metod: str,
        ra_sokvag: str,
        rubriker: Mapping[str, str],
        las_kropp: Callable[[], bytes],
    ) -> tuple[int, list[tuple[str, str]], bytes]:
        """Hela HTTP-vägen: konto, statiska klientfiler, inloggningskontroll och API.

        Ordningen följer `docs/KONTO.md` avsnitt 8: `/konto/*` först, sedan klientens statiska
        filer (de innehåller ingen data, så att inloggningssidan kan visas), sedan
        `kraver_inloggning` (och `kraver_projektbehorighet` för projekt-endpoints) **före** att
        kroppen läses, och sist API:t. Med inloggning på skickas ingen
        `Access-Control-Allow-Origin`: klient och API nås från samma ursprung. `las_kropp` anropas
        högst en gång och bara när kroppen behövs.
        """
        verb = metod.upper()
        req = Forfragan.fran_ra(verb, ra_sokvag, rubriker)
        if self.konto.ager_sokvag(req.sokvag):
            try:
                kropp_in = las_kropp() if verb in ("POST", "PUT", "PATCH", "DELETE") else b""
            except FlodenWebbFel as exc:
                svar_fel = _json_svar(
                    exc.status_kod, {"fel": str(exc), "status": exc.status_kod}
                )
                if self.konto.aktiv:
                    return _utan_cors(svar_fel)
                status, headers, kropp = svar_fel
                return status, list(headers.items()), kropp
            return self.konto.hantera_konto(verb, req.sokvag, req.query, req.headers, kropp_in)
        if verb in ("GET", "HEAD") and not req.sokvag.startswith("/api"):
            statisk = self._statisk(req.sokvag, verb == "HEAD")
            if statisk is not None:
                return statisk
        inst = _projektinstallning_krav(verb, req.sokvag) if self.konto.aktiv else None
        if inst is not None:
            # Rätten prövas av registret (ägare, organisationsadmin, superadmin).
            kontroll = self.konto.kraver_inloggning(req)
            if not kontroll.tillaten or kontroll.inloggad is None:
                assert kontroll.svar is not None
                return kontroll.svar
            return self._hantera_projektinstallning(inst, kontroll.inloggad.konto_id, las_kropp)
        flytt_pid = _ar_projektflytt_sokvag(verb, req.sokvag) if self.konto.aktiv else None
        if flytt_pid is not None:
            # RBAC + IDOR + CSRF för `POST /api/projekt/<id>/flytta`: kräver utredare/ägare/admin.
            kontroll = self.konto.kraver_inloggning(req)
            if not kontroll.tillaten or kontroll.inloggad is None:
                assert kontroll.svar is not None
                return kontroll.svar
            flytt_konto_id = kontroll.inloggad.konto_id
            if not (
                self.konto.har_roll(flytt_konto_id, flytt_pid, "utredare")
                or self.konto.ar_superadmin(flytt_konto_id)
            ):
                return _utan_cors(
                    _json_svar(
                        403,
                        {
                            "fel": "Saknar behörighet att flytta projektet "
                            "(rollen utredare, ägare eller administratör krävs).",
                            "status": 403,
                        },
                    )
                )
            return self._hantera_projektflytt_http(flytt_pid, flytt_konto_id, las_kropp)
        projekt_krav = _projekt_krav(verb, req.sokvag) if self.konto.aktiv else None
        if projekt_krav is not None:
            if _ar_cad_eller_buller_projekt_sokvag(req.sokvag):
                kontroll = self.konto.kraver_inloggning(req)
                if not kontroll.tillaten:
                    assert kontroll.svar is not None
                    return kontroll.svar
                pid_krav = projekt_krav[0].strip()
                if not pid_krav or not (
                    self.projekt.ar_projekt(pid_krav) or self._registrerat_projekt(pid_krav)
                ):
                    return _utan_cors(
                        _json_svar(
                            404,
                            {"fel": f"Okänt projekt '{projekt_krav[0]}'.", "status": 404},
                        )
                    )
                kontroll = self.konto.kraver_projektbehorighet(
                    req, pid_krav, minst=projekt_krav[1]
                )
            else:
                kontroll = self.konto.kraver_projektbehorighet(
                    req, projekt_krav[0], minst=projekt_krav[1]
                )
        else:
            kontroll = self.konto.kraver_inloggning(req)
        if not kontroll.tillaten:
            assert kontroll.svar is not None
            return kontroll.svar
        # WebGPU-provet (src/webb/prov.py) är bara för superadmin när inloggning är på.
        if (
            self.konto.aktiv
            and req.sokvag.startswith(PROV_PREFIX)
            and (kontroll.inloggad is None or not kontroll.inloggad.superadmin)
        ):
            return _utan_cors(
                _json_svar(403, {"fel": "Provsidorna är bara för superadmin.", "status": 403})
            )
        # Legacy `POST /api/rapport` (testsvitsexport) kräver superadmin när inloggning är aktiv;
        # projektrapporter skapas via `POST /api/projekt/<id>/rapporter` (kräver utredare).
        if (
            self.konto.aktiv
            and verb == "POST"
            and (req.sokvag.rstrip("/") or "/") == "/api/rapport"
            and (kontroll.inloggad is None or not kontroll.inloggad.superadmin)
        ):
            return _utan_cors(
                _json_svar(
                    403,
                    {
                        "fel": "Legacy /api/rapport är bara för superadmin när inloggning är på "
                        "(använd /api/projekt/<id>/rapporter).",
                        "status": 403,
                    },
                )
            )
        nytt = self._hantera_skapa_projekt(verb, req.sokvag, kontroll, las_kropp)
        if nytt is not None:
            return nytt
        if verb == "GET" and self.konto.aktiv and kontroll.inloggad is not None:
            eget = self._projekt_svar_for_konto(
                req.sokvag,
                kontroll.inloggad.konto_id,
                "1" in req.query.get("arkiverade", []),
            )
            if eget is not None:
                return eget
        try:
            kropp_in = las_kropp() if verb in ("POST", "PUT", "PATCH") else b""
        except FlodenWebbFel as exc:
            svar_fel = _json_svar(exc.status_kod, {"fel": str(exc), "status": exc.status_kod})
            if self.konto.aktiv:
                return _utan_cors(svar_fel)
            status, headers, kropp = svar_fel
            return status, list(headers.items()), kropp
        if self.konto.aktiv and (req.sokvag.rstrip("/") + "/").startswith("/api/korningar/"):
            delar = [urllib.parse.unquote(d) for d in req.sokvag.split("/") if d]
            konto_id = kontroll.inloggad.konto_id if kontroll.inloggad is not None else None
            if len(delar) >= 3 and not self.konto_far_se_korning(konto_id, delar[2]):
                # 404 i stället för 403: ett körnings-id får inte gå att pröva sig fram till.
                return _utan_cors(
                    _json_svar(404, {"fel": f"Okänd körning '{delar[2]}'.", "status": 404})
                )
        if (
            self.konto.aktiv
            and verb == "GET"
            and (req.sokvag.rstrip("/") or "/") == "/api/korningar"
        ):
            konto_id = kontroll.inloggad.konto_id if kontroll.inloggad is not None else None
            return _utan_cors(_json_svar(200, self.korningar_for_konto(konto_id)))
        if self.konto.aktiv and (req.sokvag.rstrip("/") + "/").startswith("/api/fragor/"):
            f_delar = [urllib.parse.unquote(d) for d in req.sokvag.split("/") if d]
            konto_id = kontroll.inloggad.konto_id if kontroll.inloggad is not None else None
            if verb == "GET" and f_delar == ["api", "fragor"]:
                return _utan_cors(_json_svar(200, self.fragor_for_konto(konto_id)))
            if (verb == "GET" and len(f_delar) == 3 and f_delar[:2] == ["api", "fragor"]) or (
                verb == "POST"
                and len(f_delar) == 4
                and f_delar[:2] == ["api", "fragor"]
                and f_delar[3] == "plan"
            ):
                ref_f = f_delar[2]
                try:
                    fil_f = self.fragor.fragefil_eller_none(ref_f)
                except FlodenWebbFel as exc:
                    return _utan_cors(
                        _json_svar(exc.status_kod, {"fel": str(exc), "status": exc.status_kod})
                    )
                if fil_f is None or not self.konto_far_se_fraga(
                    konto_id, ref_f, fil_f, minst="lasare"
                ):
                    return _utan_cors(
                        _json_svar(404, {"fel": f"Okänd fråga '{ref_f}'.", "status": 404})
                    )
            if (
                verb == "POST"
                and len(f_delar) == 4
                and f_delar[:2] == ["api", "fragor"]
                and f_delar[3] == "kor"
            ):
                ref_k = f_delar[2]
                try:
                    fil_k = self.fragor.fragefil_eller_none(ref_k)
                    begart_projekt = self._begart_projekt_ur_kropp(kropp_in)
                except FlodenWebbFel as exc:
                    return _utan_cors(
                        _json_svar(exc.status_kod, {"fel": str(exc), "status": exc.status_kod})
                    )
                agarprojekt = self.projekt_for_fraga(ref_k, fil_k)
                if fil_k is not None:
                    if agarprojekt is None:
                        # Fristående frågefil utanför projekt: endast superadmin.
                        if konto_id is None or not self.konto.ar_superadmin(konto_id):
                            return _utan_cors(
                                _json_svar(404, {"fel": f"Okänd fråga '{ref_k}'.", "status": 404})
                            )
                        if begart_projekt is not None and not self.konto.har_roll(
                            konto_id, begart_projekt, "utredare"
                        ):
                            return _utan_cors(
                                _json_svar(
                                    403,
                                    {
                                        "fel": "Saknar behörighet att starta körningar i projektet "
                                        "(rollen utredare krävs).",
                                        "status": 403,
                                    },
                                )
                            )
                    else:
                        # Projektbunden fråga: minst `lasare` för att se den (annars 404),
                        # matchande `projekt_id` om angivet och `utredare` i ägarprojektet.
                        if konto_id is None or not self.konto.har_roll(
                            konto_id, agarprojekt, "lasare"
                        ):
                            return _utan_cors(
                                _json_svar(404, {"fel": f"Okänd fråga '{ref_k}'.", "status": 404})
                            )
                        if begart_projekt is not None and begart_projekt != agarprojekt:
                            return _utan_cors(
                                _json_svar(
                                    403,
                                    {
                                        "fel": f"Frågan '{ref_k}' hör till ett annat projekt och "
                                        f"kan inte köras i '{begart_projekt}'.",
                                        "status": 403,
                                    },
                                )
                            )
                        if not self.konto.har_roll(konto_id, agarprojekt, "utredare"):
                            return _utan_cors(
                                _json_svar(
                                    403,
                                    {
                                        "fel": "Saknar behörighet att starta körningar i projektet "
                                        "(rollen utredare krävs).",
                                        "status": 403,
                                    },
                                )
                            )
                else:
                    # Frågereferens saknar fil på disk (t.ex. demo-ref eller okänd ref):
                    # kontrollera ägarprojekt/begärt projekt innan `starta_korning` ger 404.
                    if agarprojekt is not None:
                        if begart_projekt is not None and begart_projekt != agarprojekt:
                            return _utan_cors(
                                _json_svar(
                                    403,
                                    {
                                        "fel": f"Frågan '{ref_k}' hör till ett annat projekt och "
                                        f"kan inte köras i '{begart_projekt}'.",
                                        "status": 403,
                                    },
                                )
                            )
                        ok = konto_id is not None and self.konto.har_roll(
                            konto_id, agarprojekt, "utredare"
                        )
                    else:
                        ok = konto_id is not None and (
                            self.konto.har_roll(konto_id, begart_projekt, "utredare")
                            if begart_projekt is not None
                            else self.konto.ar_superadmin(konto_id)
                        )
                    if not ok:
                        return _utan_cors(
                            _json_svar(
                                403,
                                {
                                    "fel": "Saknar behörighet att starta körningar i projektet "
                                    "(ange 'projekt_id' där du är utredare).",
                                    "status": 403,
                                },
                            )
                        )
        if self.konto.aktiv and verb == "POST":
            start = [urllib.parse.unquote(d) for d in req.sokvag.split("/") if d]
            if len(start) == 4 and start[:2] == ["api", "kartverktyg"] and start[3] == "sektion":
                konto_id = kontroll.inloggad.konto_id if kontroll.inloggad is not None else None
                try:
                    sektion_payload = json.loads(kropp_in.decode("utf-8")) if kropp_in else {}
                except (UnicodeDecodeError, ValueError, RecursionError):
                    sektion_payload = {}
                kid = (
                    sektion_payload.get("korning_id")
                    if isinstance(sektion_payload, Mapping)
                    else None
                )
                if isinstance(kid, str) and kid.strip():
                    kid_ren = kid.strip()
                    if (
                        not self.konto_far_se_korning(konto_id, kid_ren)
                        or self.projekt_for_korning(kid_ren) != start[2]
                    ):
                        return _utan_cors(
                            _json_svar(404, {"fel": f"Okänd körning '{kid}'.", "status": 404})
                        )
        ren_troskel = req.sokvag.rstrip("/") or "/"
        if (
            self.konto.aktiv
            and verb == "GET"
            and ren_troskel in ("/api/analys/troskel", "/api/analys/troskel/bild")
        ):
            konto_id = kontroll.inloggad.konto_id if kontroll.inloggad is not None else None
            raw_proj_q = (req.query.get("projekt") or [""])[0].strip()
            if raw_proj_q:
                kontroll_p = self.konto.kraver_projektbehorighet(req, raw_proj_q, minst="lasare")
                if not kontroll_p.tillaten:
                    assert kontroll_p.svar is not None
                    return kontroll_p.svar
            raw_kid_q = (req.query.get("korning_id") or [""])[0].strip()
            if raw_kid_q and (
                not self.konto_far_se_korning(konto_id, raw_kid_q)
                or (raw_proj_q and self.projekt_for_korning(raw_kid_q) != raw_proj_q)
            ):
                return _utan_cors(
                    _json_svar(404, {"fel": f"Okänd körning '{raw_kid_q}'.", "status": 404})
                )
        analys_projekt = self._projekt_for_analys(verb, req.sokvag, kropp_in, req.query)
        if analys_projekt is not None and self.konto.aktiv:
            ren_analys = req.sokvag.rstrip("/") or "/"
            if ren_analys in BERAKNINGS_SOKVAGAR:
                # Beräkningarna (`/api/kor|risk|rutt`) sparar inget: läsare räcker. Saknad roll
                # ger 404, som för körningar: ett projekt-id får inte gå att pröva sig fram till.
                konto_id = kontroll.inloggad.konto_id if kontroll.inloggad is not None else None
                if konto_id is None or not self.konto.har_roll(konto_id, analys_projekt, "lasare"):
                    return _utan_cors(
                        _json_svar(404, {"fel": f"Okänt område '{analys_projekt}'.", "status": 404})
                    )
            else:
                # B13: `POST /api/analys/ekologi` och `POST /api/analys/buller` kräver `utredare`+.
                # Läsande `GET /api/analys/...` muterar aldrig projektet och tillåter `lasare`
                # (obehöriga utanför projektet får alltid 403).
                minst_roll = (
                    "utredare"
                    if verb == "POST"
                    and ren_analys
                    in ("/api/analys/ekologi", "/api/analys/buller", "/api/analys/luft_skiss")
                    else "lasare"
                )
                kontroll = self.konto.kraver_projektbehorighet(
                    req, analys_projekt, minst=minst_roll
                )
                if not kontroll.tillaten:
                    assert kontroll.svar is not None
                    return kontroll.svar
        status, headers, kropp = self.hantera_forfragan(verb, ra_sokvag, kropp_in)
        ut = list(headers.items())
        if self.konto.aktiv:
            ut = [(k, v) for k, v in ut if not k.lower().startswith("access-control-")]
        return status, ut, kropp

    def _hantera_projektflytt_http(
        self, projekt_id: str, konto_id: str, las_kropp: Callable[[], bytes]
    ) -> tuple[int, list[tuple[str, str]], bytes]:
        """`POST /api/projekt/<id>/flytta` med inloggad aktör registrerad i `flyttlogg`."""
        try:
            svar = self.flytta_projekt_endpoint(projekt_id, las_kropp(), utford_av=konto_id)
            return _utan_cors(_json_svar(200, svar))
        except FlodenWebbFel as exc:
            return _utan_cors(
                _json_svar(exc.status_kod, {"fel": str(exc), "status": exc.status_kod})
            )

    def _hantera_projektinstallning(
        self, inst: tuple[str, str], konto_id: str, las_kropp: Callable[[], bytes]
    ) -> tuple[int, list[tuple[str, str]], bytes]:
        """`PUT /api/projekt/<id>/namn` och `POST /api/projekt/<id>/radera`."""
        projekt_id, atgard = inst
        try:
            try:
                payload = json.loads(las_kropp().decode("utf-8") or "null")
            except (UnicodeDecodeError, ValueError, RecursionError) as exc:
                raise FlodenWebbFel("Kroppen ska vara JSON.", status_kod=400) from exc
            if not isinstance(payload, Mapping):
                raise FlodenWebbFel("Kroppen ska vara ett JSON-objekt.", status_kod=400)
            tjanst = self.projekt_installningar
            svar = (
                tjanst.byt_namn(konto_id, projekt_id, payload)
                if atgard == "namn"
                else tjanst.radera(konto_id, projekt_id, payload)
            )
            return _utan_cors(_json_svar(200, svar))
        except FlodenWebbFel as exc:
            svar_fel = {"fel": str(exc), "status": exc.status_kod}
            return _utan_cors(_json_svar(exc.status_kod, svar_fel))

    def _hantera_skapa_projekt(
        self, verb: str, sokvag: str, kontroll: Any, las_kropp: Callable[[], bytes]
    ) -> tuple[int, list[tuple[str, str]], bytes] | None:
        """`GET /api/geografier` och `POST /api/projekt` (rollerna avgör vem som får)."""
        ren = sokvag.rstrip("/") or "/"
        traff = (verb == "GET" and ren == "/api/geografier") or (
            verb == "POST" and ren == "/api/projekt"
        )
        if not traff:
            return None
        try:
            if not self.konto.aktiv or kontroll.inloggad is None:
                return _utan_cors(
                    _json_svar(
                        403,
                        {
                            "fel": "Att skapa projekt kräver inloggning (lokalt: floden projekt skapa).",  # noqa: E501
                            "status": 403,
                        },
                    )
                )
            konto_id = kontroll.inloggad.konto_id
            if verb == "GET":
                return _utan_cors(_json_svar(200, self.projekt_skapa.geografier(konto_id)))
            try:
                payload = json.loads(las_kropp().decode("utf-8") or "null")
            except (UnicodeDecodeError, ValueError, RecursionError) as exc:
                raise FlodenWebbFel("Kroppen ska vara JSON.", status_kod=400) from exc
            if not isinstance(payload, Mapping):
                raise FlodenWebbFel("Kroppen ska vara ett JSON-objekt.", status_kod=400)
            return _utan_cors(_json_svar(201, self.projekt_skapa.skapa(konto_id, payload)))
        except FlodenWebbFel as exc:
            svar = {"fel": str(exc), "status": exc.status_kod}
            return _utan_cors(_json_svar(exc.status_kod, svar))

    def _projekt_for_analys(
        self,
        verb: str,
        sokvag: str,
        kropp: bytes,
        query: Mapping[str, Sequence[str]] | None = None,
    ) -> str | None:
        """Projektet en analys (`POST/GET /api/analys/...`) gäller, om `omrade_id` är ett projekt.

        Analyserna har projektet i kroppen (eller query för `GET /api/analys/ekologi`), inte i
        sökvägen, så `_projekt_krav` når dem inte. Ogiltig kropp lämnas åt endpointen (400)."""
        ren = sokvag.rstrip("/") or "/"
        omrade_id: Any = None
        if verb == "GET" and ren in (
            "/api/analys/ekologi",
            "/api/analys/gyf",
            "/api/analys/varmestress",
        ):
            vals = (query or {}).get("omrade_id")
            omrade_id = vals[0] if vals else None
        elif verb == "POST" and ren in (
            "/api/analys/bifurkationer",
            "/api/analys/intervall",
            "/api/analys/svf-intervall",
            "/api/analys/ekologi",
            "/api/analys/gyf",
            "/api/analys/varmestress",
            "/api/analys/buller",
            "/api/analys/luft_skiss",
            *BERAKNINGS_SOKVAGAR,
        ):
            try:
                payload = json.loads(kropp.decode("utf-8"))
            except (UnicodeDecodeError, ValueError, RecursionError):
                return None
            if isinstance(payload, Mapping):
                omrade_id = payload.get("omrade_id")
                if (omrade_id is None or omrade_id == "") and ren in (
                    "/api/analys/buller",
                    "/api/analys/luft_skiss",
                ):
                    omrade_id = payload.get("projekt_id")
            else:
                omrade_id = None
        else:
            return None
        if isinstance(omrade_id, str):
            omrade_ren = omrade_id.strip()
            if omrade_ren and (
                self.projekt.ar_projekt(omrade_ren) or self._registrerat_projekt(omrade_ren)
            ):
                return omrade_ren
        return None

    def _registrerat_projekt(self, projekt_id: str) -> bool:
        """Finns `projekt_id` i kontoregistret? (Då har det roller, det är inget öppet område.)"""
        register = self.konto.register
        return register is not None and bool(register.projekt_finns(projekt_id))

    def _statisk(
        self, sokvag: str, bara_huvud: bool
    ) -> tuple[int, list[tuple[str, str]], bytes] | None:
        """En fil ur den byggda klienten (`webb/dist`), eller None om sökvägen inte är en."""
        rot = self.klientmapp
        if rot is None:
            return None
        rel = urllib.parse.unquote(sokvag).lstrip("/") or "index.html"
        fil = (rot / rel).resolve()
        if not fil.is_relative_to(rot.resolve()) or not fil.is_file():
            return None
        innehall = fil.read_bytes()
        typ = _FILTYPER.get(fil.suffix.lower()) or mimetypes.guess_type(fil.name)[0]
        rubriker = [
            ("Content-Type", typ or "application/octet-stream"),
            ("Content-Length", str(len(innehall))),
            ("Cache-Control", "no-cache"),
            ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", "strict-origin-when-cross-origin"),
        ]
        return 200, rubriker, b"" if bara_huvud else innehall


_logg = logging.getLogger(__name__)


BERAKNINGS_SOKVAGAR = ("/api/kor", "/api/risk", "/api/rutt")
"""Beräkningar som tar `omrade_id` i kroppen och inte sparar något: projektroll `lasare` räcker."""


def _utan_cors(
    svar: tuple[int, dict[str, str], bytes],
) -> tuple[int, list[tuple[str, str]], bytes]:
    """Svaret som rubriklista utan `Access-Control-*` (med inloggning på: samma ursprung)."""
    status, headers, kropp = svar
    ut = [(k, v) for k, v in headers.items() if not k.lower().startswith("access-control-")]
    return status, ut, kropp


def _ar_projektflytt_sokvag(verb: str, sokvag: str) -> str | None:
    """Returnerar `projekt_id` för `POST /api/projekt/<id>/flytta`, annars None."""
    delar = [urllib.parse.unquote(d) for d in sokvag.split("/") if d]
    if (
        verb == "POST"
        and len(delar) == 4
        and delar[:2] == ["api", "projekt"]
        and delar[3] == "flytta"
    ):
        return delar[2]
    return None


def _projektinstallning_krav(verb: str, sokvag: str) -> tuple[str, str] | None:
    """`(projekt_id, "namn"/"radera")` för `PUT .../namn` och `POST .../radera`."""
    delar = [urllib.parse.unquote(d) for d in sokvag.split("/") if d]
    if (
        len(delar) == 4
        and delar[:2] == ["api", "projekt"]
        and (verb, delar[3]) in (("PUT", "namn"), ("POST", "radera"))
    ):
        return delar[2], delar[3]
    return None


def _ar_cad_eller_buller_projekt_sokvag(sokvag: str) -> bool:
    """True för `/api/projekt/<id>/cad/*` och `/api/kartverktyg/<id>/buller/*.png`."""
    delar = [urllib.parse.unquote(d) for d in sokvag.split("/") if d]
    if (
        len(delar) == 5
        and delar[:2] == ["api", "projekt"]
        and delar[3] == "cad"
        and delar[4] in ("importera", "exportera")
    ):
        return True
    return (
        len(delar) == 5
        and delar[:2] == ["api", "kartverktyg"]
        and delar[3] == "buller"
        and delar[4].endswith(".png")
    )


def _projekt_krav(verb: str, sokvag: str) -> tuple[str, str] | None:
    """Returnerar `(projekt_id, minsta_roll)` för projektbundna API-sökvägar, annars None."""
    delar = [urllib.parse.unquote(d) for d in sokvag.split("/") if d]
    if len(delar) < 3 or delar[0] != "api":
        return None
    grupp, projekt_id = delar[1], delar[2]
    if grupp == "projekt":
        # Skapa rapport (POST) kräver utredare; läsa räcker med läsare.
        return projekt_id, "lasare" if verb in ("GET", "HEAD", "OPTIONS") else "utredare"
    if grupp == "3d":
        return projekt_id, "lasare"
    if grupp == "kartverktyg" and projekt_id != "wms":
        rest = delar[3:]
        minst = (
            "lasare"
            if verb in ("GET", "HEAD", "OPTIONS") or (verb == "POST" and rest == ["sektion"])
            else "utredare"
        )
        return projekt_id, minst
    return None


_FILTYPER = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".woff2": "font/woff2",
    ".map": "application/json; charset=utf-8",
}


def _skapa_konto(konfig_fil: Path) -> KontoAdapter:
    """Kontosystemet ur `[konto]` i konfigurationen. Utan konfigurationsfil: inloggning av."""
    if not konfig_fil.is_file():
        return KontoAdapter(KontoKonfig())
    lokal = konfig_fil.resolve().parent / "config.local.toml"
    konfig = las_konfig(konfig_fil, lokal)
    konto_konf = las_konto_konfig(konfig)
    if konto_konf.aktiv and not konto_konf.databas.is_absolute():
        konto_konf = replace(konto_konf, databas=konfig_fil.resolve().parent / konto_konf.databas)
    return KontoAdapter(konto_konf)


REPO_ROT = Path(__file__).resolve().parents[2]
"""Repots rot: `src/webb/api.py` ligger två nivåer ner. I Docker är det `/app`."""


def _testsvitrot(konfig_fil: Path, testsvit_rot: str | Path | None) -> Path:
    """Testsvitens rot. Utan eget val: `testsvit` bredvid konfigurationsfilen, annars i repots rot.

    Aldrig relativt arbetskatalogen, så att servern hittar sina områden oavsett var den startas
    (som `klientmapp`). Ett uttryckligt värde används som det är."""
    if testsvit_rot is not None:
        return Path(testsvit_rot)
    rot = konfig_fil.resolve().parent if konfig_fil.is_file() else REPO_ROT
    return rot / "testsvit"


def _klientmapp(konfig_fil: Path, klientmapp: str | Path | None) -> Path | None:
    """Mappen med den byggda klienten, om `index.html` finns där (annars serveras ingen klient)."""
    rot = konfig_fil.resolve().parent
    val: str | Path = klientmapp if klientmapp is not None else STANDARD_KLIENTMAPP
    if klientmapp is None and konfig_fil.is_file():
        with konfig_fil.open("rb") as fh:
            val = tomllib.load(fh).get("webb", {}).get("klientmapp", STANDARD_KLIENTMAPP)
    mapp = Path(val)
    mapp = mapp if mapp.is_absolute() else rot / mapp
    return mapp if (mapp / "index.html").is_file() else None


def skapa_http_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    testsvit_rot: str | Path | None = None,
    konfig_fil: str | Path = "config.toml",
    fragemappar: Sequence[str | Path] | None = None,
    cachemapp: str | Path | None = None,
    korningsmapp: str | Path | None = None,
    klientmapp: str | Path | None = None,
    konto: KontoAdapter | None = None,
) -> ThreadingHTTPServer:
    """Skapar en lokal `ThreadingHTTPServer` kopplad till `FlodenApiApp`.

    Klienten (`webb/dist`, om den är byggd) och API:t serveras från samma port; inloggningen styrs
    av `[konto]` i konfigurationen (standard `inloggning = "av"`, oförändrat beteende)."""
    app = FlodenApiApp(
        testsvit_rot=testsvit_rot,
        konfig_fil=konfig_fil,
        fragemappar=fragemappar,
        cachemapp=cachemapp,
        korningsmapp=korningsmapp,
        konto=konto,
        klientmapp=klientmapp,
    )

    max_bytes = 25 * 1024 * 1024

    class _FlodenHandler(BaseHTTPRequestHandler):
        def _skicka(
            self, status: int, headers: Sequence[tuple[str, str]], kropp: bytes, huvud: bool = False
        ) -> None:
            self.send_response(status)
            for nyckel, varde in headers:
                self.send_header(nyckel, varde)
            if not any(n.lower() == "content-length" for n, _ in headers):
                self.send_header("Content-Length", str(len(kropp)))
            self.end_headers()
            if not huvud:
                self.wfile.write(kropp)

        def _las_kropp(self) -> bytes:
            raw_len = self.headers.get("Content-Length", "0") or "0"
            try:
                langd = int(raw_len)
            except ValueError as exc:
                raise FlodenWebbFel(f"Ogiltig Content-Length: {raw_len!r}", status_kod=400) from exc
            if langd < 0 or langd > max_bytes:
                raise FlodenWebbFel(
                    f"Förfrågningskropp överstiger maxgränsen ({max_bytes} byte).", status_kod=413
                )
            return self.rfile.read(langd) if langd > 0 else b""

        def _hantera(self, metod: str) -> None:
            rubriker: dict[str, str] = {}
            for k, v in self.headers.items():
                kl = k.lower()
                if kl in rubriker:
                    sep = "; " if kl == "cookie" else ", "
                    rubriker[kl] = f"{rubriker[kl]}{sep}{v}"
                else:
                    rubriker[kl] = v
            status, headers, kropp = app.hantera_http(metod, self.path, rubriker, self._las_kropp)
            self._skicka(status, headers, kropp, huvud=metod == "HEAD")

        def do_OPTIONS(self) -> None:  # noqa: N802
            self._hantera("OPTIONS")

        def do_HEAD(self) -> None:  # noqa: N802
            self._hantera("HEAD")

        def do_GET(self) -> None:  # noqa: N802
            self._hantera("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._hantera("POST")

        def do_PUT(self) -> None:  # noqa: N802
            self._hantera("PUT")

        def do_DELETE(self) -> None:  # noqa: N802
            self._hantera("DELETE")

        def log_message(self, format: str, *args: Any) -> None:
            return

    class _FlodenHttpServer(ThreadingHTTPServer):
        def server_close(self) -> None:
            try:
                super().server_close()
            finally:
                app.stang()

    return _FlodenHttpServer((host, port), _FlodenHandler)


def main() -> None:
    """Startar Flodens lokala webb-API-server på http://127.0.0.1:8765 (utan inloggning)."""
    ap = argparse.ArgumentParser(prog="python -m webb.api", description=main.__doc__)
    ap.add_argument("--host", default="127.0.0.1", help="Standard 127.0.0.1 (bara den här datorn)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument(
        "--fragemapp",
        action="append",
        default=None,
        help="Mapp med K20-frågor (upprepa för flera). Standard: [webb] i config.toml.",
    )
    args = ap.parse_args()
    server = skapa_http_server(args.host, args.port, fragemappar=args.fragemapp)
    raw_host = server.server_address[0]
    host = raw_host.decode("utf-8") if isinstance(raw_host, bytes | bytearray) else str(raw_host)
    port = server.server_address[1]
    print(f"Floden API lyssnar på http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
