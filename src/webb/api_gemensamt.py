"""Gemensamma hjälpfunktioner, konstanter och datamodeller för Flodens webb-API."""

from __future__ import annotations

import json
import math
import os
import tomllib
import urllib.parse
from collections.abc import (
    Mapping,
    Sequence,
)
from dataclasses import (
    dataclass,
    replace,
)
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from dynamik.ensemble import (
    EnsembleResultat,
    EnsembleScenario,
)
from dynamik.nodmodell import EntrePunkt
from gemensamt.geometri_klipp import klipp_ring_till_box
from gemensamt.konfig import las_konfig
from gemensamt.regn import (
    STANDARD_VARAKTIGHET_MIN,
    RegnFel,
    skapa_regn_fran_spec,
)
from geografi.forberaknad_lager import ForberaknadKommunLager
from konto import (
    KontoAdapter,
    KontoKonfig,
    las_konto_konfig,
)
from lapp.kontrakt import (
    HojdYta,
    LappByggnad,
    LappFel,
    LappGata,
    LappMagasin,
    LappMarkslag,
    ProjektLapp,
)
from sankgraf.hierarki import (
    bygg_sankgraf,
    sammanfoga_rutor,
)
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
)
from testsvit.korare import Testfall
from webb.fel import FlodenWebbFel
from webb.fragor import (
    STANDARD_MAX_KO,
    FragaTjanst,
)
from webb.kartverktyg import (
    STANDARD_MAX_2D_CELLER,
    KartverktygTjanst,
)
from webb.rendering import rendera_djup_png_base64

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

    poly_marg = max(1000.0, 4.0 * max(e_max_y - e_min_y, n_max_y - n_min_y))
    for post in byggnader:
        byggnad = post.till_byggnad()
        pe = [p[0] for p in byggnad.polygon]
        pn = [p[1] for p in byggnad.polygon]
        b_emin, b_emax = min(pe), max(pe)
        b_nmin, b_nmax = min(pn), max(pn)
        if b_emax < e_min_y or b_emin > e_max_y or b_nmax < n_min_y or b_nmin > n_max_y:
            continue
        c_emin = max(b_emin, e_min_y - dx)
        c_emax = min(b_emax, e_max_y + dx)
        c_nmin = max(b_nmin, n_min_y - dy)
        c_nmax = min(b_nmax, n_max_y + dy)
        kol0 = max(0, int(math.floor((c_emin - e_min_y) / dx)) - 1)
        kol1 = min(bredd, int(math.ceil((c_emax - e_min_y) / dx)) + 1)
        rad0 = max(0, int(math.floor((n_max_y - c_nmax) / dy)) - 1)
        rad1 = min(hojd, int(math.ceil((n_max_y - c_nmin) / dy)) + 1)
        if kol1 <= kol0 or rad1 <= rad0:
            continue
        poly_use = byggnad.polygon
        hal_use = byggnad.hal
        if (
            b_emin < e_min_y - poly_marg
            or b_emax > e_max_y + poly_marg
            or b_nmin < n_min_y - poly_marg
            or b_nmax > n_max_y + poly_marg
        ):
            poly_use = klipp_ring_till_box(
                byggnad.polygon,
                e_min_y - poly_marg,
                n_min_y - poly_marg,
                e_max_y + poly_marg,
                n_max_y + poly_marg,
            )
            if len(poly_use) < 3:
                continue
            hal_use = tuple(
                k
                for ring in byggnad.hal
                if len(
                    k := klipp_ring_till_box(
                        ring,
                        e_min_y - poly_marg,
                        n_min_y - poly_marg,
                        e_max_y + poly_marg,
                        n_max_y + poly_marg,
                    )
                )
                >= 3
            )
        sub_e, sub_n = np.meshgrid(e_vektor[kol0:kol1], n_vektor[rad0:rad1])
        mask = _punkter_i_polygon(sub_e, sub_n, poly_use)
        for ring in hal_use:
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
        # Bevara strikt NaN på celler utan höjddata (gissa aldrig höjder med närmaste-granne).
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
            bygg_hojd_m = np.where(
                dsm_bygg_mask & np.isfinite(diff_m), np.maximum(diff_m, 0.0), 0.0
            )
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
            bygg_hojd_m = np.where(bygg_mask & np.isfinite(diff_m), np.maximum(diff_m, 0.0), 0.0)
        else:
            bygg_hojd_m = np.zeros_like(mark_ren_m)
        return mark_ren_m, bygg_hojd_m, bygg_mask

    # K1 v1 (saknar `terrang.tif` och `byggnader.gpkg`): använd `MARKSLAG_BYGGNAD` (9).
    # Saknade markceller (NaN) extrapoleras aldrig utan bevaras strikt som NaN.
    bygg_mask = slag_bygg_mask
    giltig_mark = np.isfinite(mark_ra_m) & (~bygg_mask)
    if not np.any(giltig_mark):
        raise FlodenWebbFel(
            "Markmodellen saknar giltiga markceller för SVF-analys.", status_kod=400
        )
    mark_ren_m = mark_ra_m.copy()
    if np.any(bygg_mask):
        if not np.all(np.isfinite(mark_ra_m[bygg_mask])):
            raise FlodenWebbFel(
                "Byggnadsceller i mark.tif saknar ändliga höjdvärden.", status_kod=400
            )
        # Endast byggnadsceller i K1 v1 saknar separat terrang.tif; uppskatta markfot
        # enbart på byggnadscellerna (aldrig på NaN-markceller).
        idx_b: Any = ndimage.distance_transform_edt(
            ~giltig_mark, return_distances=False, return_indices=True
        )
        mark_ren_m[bygg_mask] = mark_ra_m[idx_b[0][bygg_mask], idx_b[1][bygg_mask]]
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


def _till_andligt_tal(varde: Any, namn: str, *, tillat_str: bool = False) -> float:
    """Konverterar ett JSON-värde till ett ändligt flyttal utan `bool` eller `OverflowError`."""
    if isinstance(varde, bool):
        raise FlodenWebbFel(f"Fältet '{namn}' ska vara ett tal, inte sant/falskt.")
    if tillat_str and isinstance(varde, str):
        try:
            tal = float(varde.strip().replace(",", "."))
        except (ValueError, OverflowError) as exc:
            raise FlodenWebbFel(f"Fältet '{namn}' ska vara ett ändligt tal.") from exc
    elif isinstance(varde, int | float):
        try:
            tal = float(varde)
        except (TypeError, ValueError, OverflowError) as exc:
            raise FlodenWebbFel(
                f"Fältet '{namn}' är för stort eller ogiltigt för att vara ett tal."
            ) from exc
    else:
        raise FlodenWebbFel(f"Fältet '{namn}' ska vara ett tal.")
    if not math.isfinite(tal):
        raise FlodenWebbFel(f"Fältet '{namn}' ska vara ett ändligt tal.")
    return tal


def _till_andlig_vektor(
    varden: Sequence[Any],
    namn: str,
    *,
    minst: float | None = None,
    over: float | None = None,
) -> NDArray[np.float64]:
    """Konverterar en sekvens till `float64`-vektor med kontroll av `bool`/`OverflowError`."""
    rensade: list[float] = []
    for idx, v in enumerate(varden):
        tal = _till_andligt_tal(v, f"{namn}[{idx}]")
        if minst is not None and tal < minst:
            raise FlodenWebbFel(f"Fältet '{namn}' får inte innehålla värden < {minst:g}.")
        if over is not None and tal <= over:
            raise FlodenWebbFel(f"Fältet '{namn}' får bara innehålla värden > {over:g}.")
        rensade.append(tal)
    return np.asarray(rensade, dtype=np.float64)


def _tolka_tal(payload: Mapping[str, Any], namn: str, standard: float) -> float:
    """Ett valfritt tal ur JSON-kroppen: ändligt och minst 0, annars 400 med ett svenskt fel.

    Text och sant/falskt godtas inte som tal (`"2"` och `true` är fel, inte 2 och 1), och
    `NaN`/`Infinity`, som Pythons JSON-läsare släpper igenom, avvisas."""
    if namn not in payload or payload[namn] is None:
        return standard
    tal = _till_andligt_tal(payload[namn], namn)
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
    try:
        kropp = (
            json.dumps(
                payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            )
            + "\n"
        ).encode("utf-8")
    except ValueError as exc:
        raise FlodenWebbFel(
            "Svaret innehåller icke-ändliga numeriska värden.",
            status_kod=422,
        ) from exc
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
        aterkomst_val = (
            _till_andligt_tal(raw_aterkomst, "aterkomsttid_ar")
            if raw_aterkomst is not None
            else None
        )
        raw_kf = kropp.get("klimatfaktor")
        kf_val = _till_andligt_tal(raw_kf, "klimatfaktor") if raw_kf is not None else 1.0
        raw_var_min = kropp.get("varaktighet_min")
        var_min_val = (
            _till_andligt_tal(raw_var_min, "varaktighet_min")
            if raw_var_min is not None
            else STANDARD_VARAKTIGHET_MIN
        )
        raw_typ = kropp.get("regntyp") if kropp.get("regntyp") is not None else kropp.get("typ")
        if raw_typ is not None and not isinstance(raw_typ, str):
            raise FlodenWebbFel("Fältet 'regntyp' måste vara en textsträng.")
        typ_val = raw_typ.strip().lower() if isinstance(raw_typ, str) and raw_typ.strip() else "cds"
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
        tider = tuple(_till_andligt_tal(x, "regn_tid_s") for x in raw_t)
        intensiteter = tuple(_till_andligt_tal(x, "regn_intensitet_mm_h") for x in raw_i)
        if any(i_val < 0.0 for i_val in intensiteter):
            raise FlodenWebbFel("Intensiteter i 'regn_intensitet_mm_h' får inte vara negativa.")
        if (
            any(tider[idx] < tider[idx - 1] for idx in range(1, len(tider)))
            or tider[-1] <= tider[0]
        ):
            raise FlodenWebbFel("'regn_tid_s' måste vara stigande och ha positiv varaktighet.")
        return tider, intensiteter, {}

    has_i = "intensitet_mm_h" in kropp and kropp["intensitet_mm_h"] is not None
    has_d = "varaktighet_s" in kropp and kropp["varaktighet_s"] is not None
    if not has_i and not has_d:
        return standard_tid, standard_intensitet, {}

    intensitet = (
        _till_andligt_tal(kropp["intensitet_mm_h"], "intensitet_mm_h")
        if has_i
        else float(standard_intensitet[0])
    )
    varaktighet = (
        _till_andligt_tal(kropp["varaktighet_s"], "varaktighet_s")
        if has_d
        else float(standard_tid[-1] - standard_tid[0])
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
        raw_gw = kropp.get("grundvatten", "normal")
        if raw_gw is None:
            gw_val = "normal"
        elif isinstance(raw_gw, str):
            gw_val = raw_gw.strip().lower()
        else:
            raise FlodenWebbFel("Fältet 'grundvatten' måste vara en textsträng.")
        raw_tjale = kropp.get("tjale", False)
        if not isinstance(raw_tjale, bool):
            raise FlodenWebbFel("Fältet 'tjale' måste vara true eller false.")
        raw_init = kropp.get("initial_mm")
        init_val = (
            _till_andligt_tal(raw_init, "initial_mm") if raw_init is not None else 2.0
        )
        return raw_jord.strip(), gw_val, raw_tjale, init_val

    if not isinstance(raw_forl, Mapping):
        raise FlodenWebbFel("'forluster' måste vara ett JSON-objekt.")
    if raw_forl.get("aktivera") is False:
        return None, "normal", False, 2.0
    raw_jord = raw_forl.get("jordart")
    if not isinstance(raw_jord, str) or not raw_jord.strip():
        return None, "normal", False, 2.0
    raw_gw = raw_forl.get("grundvatten", "normal")
    if raw_gw is None:
        gw_val = "normal"
    elif isinstance(raw_gw, str):
        gw_val = raw_gw.strip().lower()
    else:
        raise FlodenWebbFel("Fältet 'forluster.grundvatten' måste vara en textsträng.")
    raw_tjale = raw_forl.get("tjale", False)
    if not isinstance(raw_tjale, bool):
        raise FlodenWebbFel("Fältet 'forluster.tjale' måste vara true eller false.")
    raw_init = raw_forl.get("initial_mm")
    init_val = (
        _till_andligt_tal(raw_init, "forluster.initial_mm") if raw_init is not None else 2.0
    )
    return raw_jord.strip(), gw_val, raw_tjale, init_val


def _las_lapp_lista(lapp_data: Mapping[str, Any], falt: str) -> list[Any]:
    raw = lapp_data.get(falt)
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise FlodenWebbFel(f"Fältet '{falt}' måste vara en lista.")
    return raw


def _validera_lapp_punktlista(raw_pts: Any, sammanhang: str) -> list[tuple[float, float]]:
    if isinstance(raw_pts, str | bytes) or not isinstance(raw_pts, Sequence):
        raise LappFel(f"{sammanhang} måste vara en lista av punkter [E, N].")
    ut: list[tuple[float, float]] = []
    for p_idx, p in enumerate(raw_pts):
        if isinstance(p, str | bytes) or not isinstance(p, Sequence) or len(p) != 2:
            raise LappFel(f"{sammanhang}[{p_idx}] måste vara en punkt [E, N].")
        raw_e, raw_n = p[0], p[1]
        if (
            isinstance(raw_e, bool)
            or isinstance(raw_n, bool)
            or not isinstance(raw_e, int | float)
            or not isinstance(raw_n, int | float)
        ):
            raise LappFel(f"{sammanhang}[{p_idx}] måste ha numeriska koordinater [E, N].")
        try:
            e_val = float(raw_e)
            n_val = float(raw_n)
        except OverflowError as exc:
            raise LappFel(f"{sammanhang}[{p_idx}] måste ha ändliga koordinater.") from exc
        if not (math.isfinite(e_val) and math.isfinite(n_val)):
            raise LappFel(f"{sammanhang}[{p_idx}] måste ha ändliga koordinater.")
        ut.append((e_val, n_val))
    return ut


def _validera_lapp_tal_falt(
    kopia: Mapping[str, Any], faltnamn: tuple[str, ...], sammanhang: str
) -> None:
    for namn in faltnamn:
        if namn not in kopia or kopia[namn] is None:
            continue
        val = kopia[namn]
        if isinstance(val, bool) or not isinstance(val, int | float):
            raise LappFel(f"{sammanhang}.{namn} måste vara ett ändligt tal, fick {val!r}.")
        try:
            fval = float(val)
        except OverflowError as exc:
            raise LappFel(f"{sammanhang}.{namn} måste vara ett ändligt tal, fick {val!r}.") from exc
        if not math.isfinite(fval):
            raise LappFel(f"{sammanhang}.{namn} måste vara ett ändligt tal, fick {val!r}.")


def _validera_lapp_heltal_falt(
    kopia: Mapping[str, Any], faltnamn: tuple[str, ...], sammanhang: str
) -> None:
    for namn in faltnamn:
        if namn not in kopia or kopia[namn] is None:
            continue
        val = kopia[namn]
        if isinstance(val, bool) or not isinstance(val, int | float):
            raise LappFel(f"{sammanhang}.{namn} måste vara ett heltal, fick {val!r}.")
        try:
            fval = float(val)
        except OverflowError as exc:
            raise LappFel(f"{sammanhang}.{namn} måste vara ett heltal, fick {val!r}.") from exc
        if not math.isfinite(fval) or not fval.is_integer():
            raise LappFel(f"{sammanhang}.{namn} måste vara ett heltal, fick {val!r}.")


def _bygg_projektlapp_fran_payload(
    kropp: Mapping[str, Any],
    bas_recept_sha256: str,
) -> ProjektLapp | None:
    """Bygger en K3/v1 `ProjektLapp` från JSON-kropp, eller `None` om ingen lapp skickats."""
    raw_lapp = kropp.get("lapp")
    if raw_lapp is not None and not isinstance(raw_lapp, Mapping):
        raise FlodenWebbFel("Fältet 'lapp' måste vara ett JSON-objekt.")
    lapp_data: Mapping[str, Any] = raw_lapp if raw_lapp is not None else kropp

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

    for idx, item in enumerate(_las_lapp_lista(lapp_data, "hojdytor")):
        if not isinstance(item, Mapping):
            raise FlodenWebbFel("Poster i 'hojdytor' måste vara JSON-objekt.")
        kopia = dict(item)
        kopia.setdefault("yta_id", f"yta-{idx + 1}")
        sammanhang = f"HojdYta '{kopia['yta_id']}'"
        if "polygon" in kopia:
            _validera_lapp_punktlista(kopia["polygon"], f"{sammanhang}.polygon")
        _validera_lapp_tal_falt(
            kopia,
            ("hojd_rh2000", "osakerhet_m", "delta_m", "slant_forhallande", "slant_bredd_m"),
            sammanhang,
        )
        _validera_lapp_heltal_falt(kopia, ("markslag", "slant_markslag"), sammanhang)
        try:
            hojdytor.append(HojdYta.fran_dict(kopia))
        except (TypeError, ValueError, IndexError) as exc:
            raise LappFel(f"Ogiltig {sammanhang}: {exc}") from exc

    gator: list[LappGata] = []
    for idx, item in enumerate(_las_lapp_lista(lapp_data, "gator")):
        if not isinstance(item, Mapping):
            raise FlodenWebbFel("Poster i 'gator' måste vara JSON-objekt.")
        kopia = dict(item)
        kopia.setdefault("gata_id", f"gata-{idx + 1}")
        kopia.setdefault("sektion", "standard-12m")
        sammanhang = f"LappGata '{kopia['gata_id']}'"
        if "mittlinje" in kopia:
            _validera_lapp_punktlista(kopia["mittlinje"], f"{sammanhang}.mittlinje")
        if kopia.get("profil_rh2000") is not None:
            raw_prof = kopia["profil_rh2000"]
            if isinstance(raw_prof, str | bytes) or not isinstance(raw_prof, Sequence):
                raise LappFel(f"{sammanhang}.profil_rh2000 måste vara en lista av tal.")
            for z_idx, z_val in enumerate(raw_prof):
                if isinstance(z_val, bool) or not isinstance(z_val, int | float):
                    raise LappFel(
                        f"{sammanhang}.profil_rh2000[{z_idx}] måste vara ett ändligt tal."
                    )
                try:
                    zf = float(z_val)
                except OverflowError as exc:
                    raise LappFel(
                        f"{sammanhang}.profil_rh2000[{z_idx}] måste vara ett ändligt tal."
                    ) from exc
                if not math.isfinite(zf):
                    raise LappFel(
                        f"{sammanhang}.profil_rh2000[{z_idx}] måste vara ett ändligt tal."
                    )
        _validera_lapp_tal_falt(kopia, ("osakerhet_m",), sammanhang)
        _validera_lapp_heltal_falt(kopia, ("markslag_korbana", "markslag_gangbana"), sammanhang)
        try:
            gator.append(LappGata.fran_dict(kopia))
        except (TypeError, ValueError, IndexError) as exc:
            raise LappFel(f"Ogiltig {sammanhang}: {exc}") from exc

    byggnader: list[LappByggnad] = []
    for idx, item in enumerate(_las_lapp_lista(lapp_data, "byggnader")):
        if not isinstance(item, Mapping):
            raise FlodenWebbFel("Poster i 'byggnader' måste vara JSON-objekt.")
        kopia = dict(item)
        kopia.setdefault("byggnad_id", f"byggnad-{idx + 1}")
        bid = kopia["byggnad_id"]
        if (
            "entre_punkt" not in kopia
            and isinstance(kopia.get("polygon"), list)
            and kopia["polygon"]
        ):
            rensade_pts = _validera_lapp_punktlista(
                kopia["polygon"], f"LappByggnad '{bid}'.polygon"
            )
            mean_e = sum(p[0] for p in rensade_pts) / len(rensade_pts)
            mean_n = sum(p[1] for p in rensade_pts) / len(rensade_pts)
            kopia["entre_punkt"] = [mean_e, mean_n]
        _validera_lapp_tal_falt(
            kopia,
            ("entre_rh2000", "hinderhojd_m", "tak_rh2000", "gransdjup_m"),
            f"LappByggnad '{bid}'",
        )
        try:
            byggnader.append(LappByggnad.fran_dict(kopia))
        except (TypeError, ValueError, IndexError) as exc:
            raise LappFel(f"Ogiltig LappByggnad '{bid}': {exc}") from exc

    magasin: list[LappMagasin] = []
    for idx, item in enumerate(_las_lapp_lista(lapp_data, "magasin")):
        if not isinstance(item, Mapping):
            raise FlodenWebbFel("Poster i 'magasin' måste vara JSON-objekt.")
        kopia = dict(item)
        kopia.setdefault("magasin_id", f"magasin-{idx + 1}")
        sammanhang = f"LappMagasin '{kopia['magasin_id']}'"
        if "polygon" in kopia:
            _validera_lapp_punktlista(kopia["polygon"], f"{sammanhang}.polygon")
        _validera_lapp_tal_falt(kopia, ("volym_m3", "botten_rh2000", "osakerhet_m"), sammanhang)
        _validera_lapp_heltal_falt(kopia, ("markslag",), sammanhang)
        try:
            magasin.append(LappMagasin.fran_dict(kopia))
        except (TypeError, ValueError, IndexError) as exc:
            raise LappFel(f"Ogiltig {sammanhang}: {exc}") from exc

    markslag_andringar: list[LappMarkslag] = []
    for idx, item in enumerate(_las_lapp_lista(lapp_data, "markslag")):
        if not isinstance(item, Mapping):
            raise FlodenWebbFel("Poster i 'markslag' måste vara JSON-objekt.")
        kopia = dict(item)
        kopia.setdefault("omrade_id", f"markslag-{idx + 1}")
        sammanhang = f"LappMarkslag '{kopia['omrade_id']}'"
        if "polygon" in kopia:
            _validera_lapp_punktlista(kopia["polygon"], f"{sammanhang}.polygon")
        _validera_lapp_heltal_falt(kopia, ("markslag",), sammanhang)
        try:
            markslag_andringar.append(LappMarkslag.fran_dict(kopia))
        except (TypeError, ValueError, IndexError) as exc:
            raise LappFel(f"Ogiltig {sammanhang}: {exc}") from exc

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
    if raw is None:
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
        e_val = _till_andligt_tal(item["e_m"], f"grann_entreer[{idx}].e_m")
        n_val = _till_andligt_tal(item["n_m"], f"grann_entreer[{idx}].n_m")
        grans_raw = item.get("gransdjup_m", 0.10)
        grans_val = _till_andligt_tal(grans_raw, f"grann_entreer[{idx}].gransdjup_m")
        if grans_val < 0.0:
            raise FlodenWebbFel(
                f"grann_entreer[{idx}].gransdjup_m måste vara ett ändligt tal >= 0."
            )
        raw_eid = item.get("entre_id")
        if raw_eid is None:
            eid = f"grann-entre-{idx + 1}"
        elif isinstance(raw_eid, str) and raw_eid.strip():
            eid = raw_eid.strip()
        else:
            raise FlodenWebbFel(
                f"grann_entreer[{idx}].entre_id måste vara en icke-tom text."
            )
        ut.append(
            EntrePunkt(
                entre_id=eid,
                e_m=e_val,
                n_m=n_val,
                gransdjup_m=grans_val,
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
    """`(projekt_id, "installningar"/"namn"/"radera")` för projektinställningar."""
    delar = [urllib.parse.unquote(d) for d in sokvag.split("/") if d]
    if (
        len(delar) == 4
        and delar[:2] == ["api", "projekt"]
        and (verb, delar[3]) in (("GET", "installningar"), ("PUT", "namn"), ("POST", "radera"))
    ):
        return delar[2], delar[3]
    return None


def _ar_cad_eller_buller_projekt_sokvag(sokvag: str) -> bool:
    """True för `/api/projekt/<id>/cad/*`, `/api/kartverktyg/<id>/buller/*.png` och snabbskiss."""
    delar = [urllib.parse.unquote(d) for d in sokvag.split("/") if d]
    if (
        len(delar) == 5
        and delar[:2] == ["api", "projekt"]
        and delar[3] == "cad"
        and delar[4] in ("importera", "exportera")
    ):
        return True
    if len(delar) in (6, 7) and delar[:2] == ["api", "projekt"] and delar[3:5] == ["cad", "3d"]:
        return True
    if (
        len(delar) == 5
        and delar[:2] == ["api", "kartverktyg"]
        and delar[2] != "wms"
        and delar[3:] == ["snabbskiss", "dagsljus"]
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
