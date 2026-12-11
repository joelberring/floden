# Copyright (C) Floden-projektet. Licens: GPL-3.0-or-later.
"""Snabb 3-bands 2.5D-skisskärna för vägtrafikbuller (``buller.skiss``).

Fristående fysikkärna med linjär energiformulering:

    p²(r) = Σ_{s, h, b} W_{s, h, b} · T_{s, h -> r, b}

där:
- 27 tersband från ``Vagemission`` aggregeras energimässigt A-vägt till 3 band:
  ``125 Hz`` (25–250 Hz), ``500 Hz`` (315–1000 Hz) och ``2000 Hz`` (1250–10000 Hz).
- ``OverforingsOperator`` lagrar överföringsfaktorer ``T`` för nominal, min och max,
  cachade på deterministisk SHA-256 över geometri och akustiska parametrar.
  Ny trafik beräknas med ren matris-/tensormultiplikation; lokala förslagspatchar
  räknar endast om påverkade strålar.
- Fysik: adaptiv vägsegmentering (``<= min(25 m, 0.5 R)``), sfärisk spridning
  ``10·lg(4πR²)``, ISO 9613-1 luftabsorption (10 °C / 70 % RH), deterministisk
  K1 ``markslag`` ``1..9 -> G ∈ [0, 1]`` (kod ``0`` flaggas som osäker utan gissning),
  2.5D tak-/skärmdiffraktion i K1 v2 DSM + sidodiffraktion runt byggnadshörn
  (Kurze–Anderson/Maekawa, ``N_b = 2δ/λ_b``, energisummerad, tak ``22 dB`` enkel /
  ``25 dB`` dubbel skärm) samt 1:a ordningens speglande fasadreflex inom ``50 m``
  (``1,0 dB`` förlust, inkoherent).
- Monotona intervall ``[L_min, L_max]`` på exakt samma strålgeometri med garanterat
  ``L_min <= L_skiss <= L_max``.

``NORD2000_KONFORM`` är alltid ``False``.
"""

from __future__ import annotations

import hashlib
import math
import resource
import sys
import time
import tracemalloc
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

import numpy as np
import shapely
from numpy.typing import NDArray
from scipy.spatial import cKDTree

from buller.akustik.band import a_vagning_db
from buller.akustik.baslinje import kurze_anderson_db
from buller.akustik.impedans import delany_bazley_admittans
from buller.akustik.luftabsorption import ljudhastighet_m_s, luftabsorption_db_per_m
from buller.akustik.reflektion import sfarisk_reflektion
from buller.emission.modell import Trafikflode, Vagemission, Vagforhallanden
from buller.scen.bullerscen import Bullerscen, Vag
from buller.scen.kallsegment import Vagdel, dela_vagar
from buller.typer import ANTAL_BAND, BullerFel, Flyttal, Mottagare
from buller.vaxel import (
    OSAKER_MARKSLAG,
    STANDARD_RIKTVARDEN_DB,
    KallBidrag,
    SkissFasadResultat,
    berakna_riskflaggor,
    generera_utvarderingspunkter,
)

SKISS_FORMAT: Final[str] = "floden-buller-skiss/v1"
SKISS_VERSION: Final[str] = "1.0.0"
NORD2000_KONFORM: Final[bool] = False

SKISS_BAND_HZ: Final[tuple[float, float, float]] = (125.0, 500.0, 2000.0)
SKISS_BAND_SLICES: Final[tuple[slice, slice, slice]] = (
    slice(0, 11),   # 25..250 Hz -> 125 Hz
    slice(11, 17),  # 315..1000 Hz -> 500 Hz
    slice(17, 27),  # 1250..10000 Hz -> 2000 Hz
)

# Delfrekvenser per makroband för stabil tvåstrålereflektion över mark.
_MARK_SUBFREKVENSER_HZ: Final[tuple[tuple[float, float, float], ...]] = (
    (63.0, 125.0, 200.0),
    (315.0, 500.0, 800.0),
    (1250.0, 2000.0, 3150.0),
)
_MARK_9_FREQS_HZ: Final[Flyttal] = np.array(
    [63.0, 125.0, 200.0, 315.0, 500.0, 800.0, 1250.0, 2000.0, 3150.0],
    dtype=np.float64,
)

STANDARD_TEMPERATUR_C: Final[float] = 10.0
STANDARD_RELATIV_FUKTIGHET_PCT: Final[float] = 70.0
STANDARD_LUFTTRYCK_KPA: Final[float] = 101.325
STANDARD_MAX_SEGMENT_LANGD_M: Final[float] = 25.0
STANDARD_MAXRADIE_M: Final[float] = 2000.0
STANDARD_REFLEX_MAX_AVSTAND_M: Final[float] = 50.0
STANDARD_REFLEX_FORLUST_DB: Final[float] = 1.0
STANDARD_MEDVIND_TILLAGG_DB: Final[float] = 1.5
STANDARD_MEDVIND_AVSTAND_M: Final[float] = 50.0
STANDARD_TAK_ENKEL_DB: Final[float] = 22.0
STANDARD_TAK_DUBBEL_DB: Final[float] = 25.0
STANDARD_TAK_LMAX_DB: Final[float] = 20.0
STANDARD_TAK_LMIN_DB: Final[float] = 25.0
STANDARD_AUTO_MAX_CELLER: Final[int] = 400
PERIOD_DYGN_S: Final[float] = 86_400.0

# Deterministisk översättning K1 markslag 1..9 -> markfaktor G in [0, 1].
# Kod 0 (okant) ingår INTE utan ger NaN och flaggas med OSAKER_MARKSLAG.
MARKSLAG_G_TABELL: Final[dict[int, float]] = {
    1: 0.0,  # hardgjort (impedansklass G)
    2: 0.0,  # tak (H)
    3: 0.8,  # gront_tak (D, tunt substrat)
    4: 1.0,  # gras (D)
    5: 1.0,  # skog (D)
    6: 0.0,  # berg (H)
    7: 0.4,  # grus (F)
    8: 0.0,  # vatten (H)
    9: 0.0,  # byggnad (H)
}

_MIN_AVSTAND_M: Final[float] = 0.05
_CHUNK_MOTTAGARE: Final[int] = 48
_FLOAT64_BUDGET_BYTES: Final[int] = 60_000_000
_OPERATOR_CACHE_MAX_POSTER: Final[int] = 4
_OPERATOR_CACHE_MAX_BYTES: Final[int] = 120_000_000
_MAX_MARKFAKTOR: Final[float] = 4.0
_SIDOTOLERANS_M: Final[float] = 1.0e-6
_FASADMARGINAL_M: Final[float] = 0.05
_SLUTEN_GARD_RADIE_M: Final[float] = 45.0


class BullerSkissFel(BullerFel):
    """Fel i ``buller.skiss``."""


@dataclass(frozen=True)
class SkissAkustikParametrar:
    """Fasta akustiska parametrar för ``OverforingsOperator`` (ingår i SHA-256)."""

    temperatur_c: float = STANDARD_TEMPERATUR_C
    relativ_fuktighet_procent: float = STANDARD_RELATIV_FUKTIGHET_PCT
    lufttryck_kpa: float = STANDARD_LUFTTRYCK_KPA
    max_segment_langd_m: float = STANDARD_MAX_SEGMENT_LANGD_M
    maxradie_m: float = STANDARD_MAXRADIE_M
    reflex_max_avstand_m: float = STANDARD_REFLEX_MAX_AVSTAND_M
    inkludera_markeffekt: bool = True
    inkludera_luftabsorption: bool = True
    inkludera_reflexer: bool = True
    inkludera_diffraktion: bool = True
    inkludera_sidodiffraktion: bool = True
    egen_fasad_reflex: bool = False
    delkallhojder_m: tuple[float, ...] = (0.01, 0.3, 0.75)


@dataclass(frozen=True)
class SkissResultat:
    """Samlade resultat från ``kor_skiss`` (raster + fasadpunkter + operator)."""

    ekvivalent_ljudniva_dba: NDArray[np.float32]
    ljudniva_min_dba: NDArray[np.float32]
    ljudniva_max_dba: NDArray[np.float32]
    flagga_mask: NDArray[np.uint8]
    fasadresultat: tuple[SkissFasadResultat, ...]
    operator: OverforingsOperator
    e_min_m: float
    n_max_m: float
    cell_m: float
    cache_traff: bool
    kortid_s: float
    topp_ram_mb: float
    nord2000_konform: bool = NORD2000_KONFORM
    varningar: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Grundläggande akustik och 3-bandsaggregering
# ---------------------------------------------------------------------------


def aggregera_emission_3band(
    lw_27_db: Flyttal,
    a_vagning_27_db: Flyttal | None = None,
) -> Flyttal:
    """Aggregerar 27 tersband till 3 linjära A-vägda ljudeffektband ``W_{..., 3}`` (pW).

    Band: ``125 Hz`` (25–250 Hz), ``500 Hz`` (315–1000 Hz), ``2000 Hz`` (1250–10000 Hz).
    Utan frekvensberoende dämpning är summan över de 3 banden bitvis identisk med
    summan över alla 27 A-vägda tersband (avvikelse ``< 1e-12 dB``).
    """
    lw = np.asarray(lw_27_db, dtype=np.float64)
    if lw.shape[-1] != ANTAL_BAND:
        raise BullerSkissFel(
            f"Förväntade {ANTAL_BAND} tersband i sista axeln, fick {lw.shape}."
        )
    aw = (
        a_vagning_db()
        if a_vagning_27_db is None
        else np.asarray(a_vagning_27_db, dtype=np.float64)
    )
    if aw.shape != (ANTAL_BAND,):
        raise BullerSkissFel(f"a_vagning_27_db ska ha form ({ANTAL_BAND},), fick {aw.shape}.")
    la = lw + aw
    energi = np.where(np.isfinite(la), np.power(10.0, la / 10.0), 0.0)
    out: Flyttal = np.stack([np.sum(energi[..., sl], axis=-1) for sl in SKISS_BAND_SLICES], axis=-1)
    return out


def korte_maekawa_db(fresneltal: Flyttal | float, *, cap_db: float | None = None) -> Flyttal:
    """Kurze–Anderson / Maekawa skärmdämpning (dB) för Fresneltal ``N >= 0``.

    ``ΔL = 5 + 20·lg(√(2πN) / tanh √(2πN))``, valfritt begränsad uppåt av ``cap_db``.
    """
    n_arr = np.asarray(fresneltal, dtype=np.float64)
    if bool(np.any(n_arr < 0.0)):
        raise BullerSkissFel("Fresneltalet måste vara >= 0.")
    res = kurze_anderson_db(n_arr) if cap_db is None else np.minimum(
        _kurze_anderson_obegransad_db(n_arr), float(cap_db)
    )
    return np.asarray(res, dtype=np.float64)


def _kurze_anderson_obegransad_db(fresneltal: Flyttal) -> Flyttal:
    x = np.sqrt(2.0 * math.pi * np.maximum(fresneltal, 0.0))
    liten = x < 1.0e-8
    x_saf = np.where(liten, 1.0, x)
    kvot = np.where(liten, 1.0, x_saf / np.tanh(x_saf))
    return np.asarray(5.0 + 20.0 * np.log10(kvot), dtype=np.float64)


def markslag_till_g(markslag: NDArray[np.uint8]) -> tuple[Flyttal, NDArray[np.bool_]]:
    """Översätter K1 ``markslag`` (``uint8``) till markfaktor ``G ∈ [0, 1]``.

    Kod ``0`` (okant) får ``NaN`` och markeras i ``okant_mask`` utan att gissas.
    """
    arr = np.asarray(markslag, dtype=np.uint8)
    lut = np.full(256, np.nan, dtype=np.float64)
    for kod, g_val in MARKSLAG_G_TABELL.items():
        lut[kod] = g_val
    g_arr = lut[arr]
    okant_mask = np.asarray(arr == 0, dtype=np.bool_)
    okanda_andra = np.unique(arr[np.isnan(g_arr) & ~okant_mask])
    if okanda_andra.size > 0:
        raise BullerSkissFel(
            f"Okända markslagskoder utan översättning: {okanda_andra.tolist()}."
        )
    return g_arr, okant_mask


def _g_till_sigma(g: Flyttal) -> Flyttal:
    """Kontinuerlig avbildning ``G ∈ [0, 1] -> σ ∈ [200, 20000] kNs/m⁴``."""
    return np.asarray(20_000.0 * np.power(10.0, -2.0 * np.clip(g, 0.0, 1.0)), dtype=np.float64)


def _markfaktor_fri(
    d_m: Flyttal,
    hs_m: Flyttal,
    hr_m: Flyttal,
    sigma_knsm4: Flyttal,
    c0_m_s: float,
) -> Flyttal:
    """Tvåstråle markfaktor ``|p|²/|p_fritt|²`` per 3 makroband, form ``(..., 3)``.

    Använder ``delany_bazley_admittans`` och ``sfarisk_reflektion`` över 3 delfrekvenser
    per band, begränsad uppåt till ``_MAX_MARKFAKTOR`` (4.0 = +6.02 dB).
    """
    # d_m, hs_m, hr_m, sigma_knsm4 har form (M,) eller (M, H).
    base_shape = np.broadcast_shapes(
        np.shape(d_m), np.shape(hs_m), np.shape(hr_m), np.shape(sigma_knsm4)
    )
    d = np.broadcast_to(np.asarray(d_m, dtype=np.float64), base_shape)[..., None]
    hs = np.broadcast_to(np.asarray(hs_m, dtype=np.float64), base_shape)[..., None]
    hr = np.broadcast_to(np.asarray(hr_m, dtype=np.float64), base_shape)[..., None]
    sig = np.broadcast_to(np.asarray(sigma_knsm4, dtype=np.float64), base_shape)[..., None]

    r1 = np.hypot(d, hs - hr)
    r2 = np.hypot(d, hs + hr)
    r2_saf = np.maximum(r2, 1.0e-6)
    cos_theta = (hs + hr) / r2_saf

    f_arr = _MARK_9_FREQS_HZ.reshape((1,) * len(base_shape) + (9,))
    k_arr = (2.0 * math.pi / c0_m_s) * f_arr
    beta = delany_bazley_admittans(f_arr, sig)
    q = sfarisk_reflektion(k_arr, r2_saf, cos_theta, beta)
    falt = 1.0 + q * (r1 / r2_saf) * np.exp(1j * k_arr * (r2 - r1))
    sq = np.minimum(np.square(np.abs(falt)), _MAX_MARKFAKTOR)
    return np.asarray(np.mean(sq.reshape((*base_shape, 3, 3)), axis=-1), dtype=np.float64)


# ---------------------------------------------------------------------------
# Geometriska hjälpstrukturer (väggar, byggnadskluster, 2.5D-diffraktion)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _GeometriKontext:
    """Förberäknad 2D/2.5D-geometri för snabb strålspårning i ``Bullerscen``."""

    wae: Flyttal
    wan: Flyttal
    wbe: Flyttal
    wbn: Flyttal
    wdx: Flyttal
    wdy: Flyttal
    w_xmin: Flyttal
    w_xmax: Flyttal
    w_ymin: Flyttal
    w_ymax: Flyttal
    w_ne: Flyttal
    w_nn: Flyttal
    w_langd: Flyttal
    w_tak: Flyttal
    w_reflloss: Flyttal
    w_bid: NDArray[np.int32]
    b_bounds: Flyttal  # (n_bygg, 4): xmin, ymin, xmax, ymax
    b_tak: Flyttal
    b_wall_lists: tuple[NDArray[np.int64], ...]
    b_wall_counts: NDArray[np.int64]
    b_cluster: NDArray[np.int32]
    cluster_ext_xy: tuple[Flyttal, ...]  # förenklade ytterhörn (N_c, 2)
    cluster_ext_xy_tuples: tuple[tuple[tuple[float, float], ...], ...]
    cluster_ext_polys: tuple[Any, ...]
    cluster_full_polys: tuple[Any, ...]
    cluster_holes: tuple[tuple[Any, ...], ...]
    cluster_has_holes: tuple[bool, ...]
    cluster_bounds: Flyttal  # (N_c, 4): minx, miny, maxx, maxy
    cluster_bounds_list: tuple[tuple[float, float, float, float], ...]
    cluster_ar_konvex: tuple[bool, ...]
    cluster_tree: Any | None
    vagg_mitt_tree: cKDTree | None
    max_vagg_langd_m: float
    g_raster: Flyttal
    okant_raster: NDArray[np.bool_]


def _bygg_geometrikontext(scen: Bullerscen) -> _GeometriKontext:
    g_raster, okant_raster = markslag_till_g(scen.markslag)
    vaggar = scen.vaggar
    n_bygg = len(scen.byggnader)

    if n_bygg == 0 or vaggar.antal == 0:
        tom_f = np.zeros(0, dtype=np.float64)
        tom_i32 = np.zeros(0, dtype=np.int32)
        return _GeometriKontext(
            wae=tom_f, wan=tom_f, wbe=tom_f, wbn=tom_f,
            wdx=tom_f, wdy=tom_f, w_xmin=tom_f, w_xmax=tom_f,
            w_ymin=tom_f, w_ymax=tom_f, w_ne=tom_f, w_nn=tom_f,
            w_langd=tom_f, w_tak=tom_f, w_reflloss=tom_f, w_bid=tom_i32,
            b_bounds=np.zeros((0, 4), dtype=np.float64),
            b_tak=tom_f, b_wall_lists=(), b_wall_counts=np.zeros(0, dtype=np.int64),
            b_cluster=tom_i32,
            cluster_ext_xy=(), cluster_ext_xy_tuples=(), cluster_ext_polys=(),
            cluster_full_polys=(), cluster_holes=(), cluster_has_holes=(),
            cluster_bounds=np.zeros((0, 4), dtype=np.float64),
            cluster_bounds_list=(), cluster_ar_konvex=(),
            cluster_tree=None, vagg_mitt_tree=None,
            max_vagg_langd_m=0.0, g_raster=g_raster, okant_raster=okant_raster,
        )

    wae = np.asarray(vaggar.a_e_m, dtype=np.float64)
    wan = np.asarray(vaggar.a_n_m, dtype=np.float64)
    wbe = np.asarray(vaggar.b_e_m, dtype=np.float64)
    wbn = np.asarray(vaggar.b_n_m, dtype=np.float64)
    w_bid = np.asarray(vaggar.byggnad_index, dtype=np.int32)

    b_bounds = np.zeros((n_bygg, 4), dtype=np.float64)
    b_tak = np.asarray(scen.tak_rh2000_m, dtype=np.float64)
    b_wall_lists_mut: list[NDArray[np.int64]] = []
    for bi, b in enumerate(scen.byggnader):
        be = np.asarray(b.e_m, dtype=np.float64)
        bn = np.asarray(b.n_m, dtype=np.float64)
        b_bounds[bi] = (float(be.min()), float(bn.min()), float(be.max()), float(bn.max()))
        b_wall_lists_mut.append(np.flatnonzero(w_bid == bi).astype(np.int64))

    # Slå samman angränsande byggnader till sammanhängande kvarterskluster för sidodiffraktion
    # (hindrar falskt läckage genom 0 mm brandväggar i sluten kvartersstad).
    buff_polys = [p.buffer(0.05, join_style="mitre") for p in scen.polygoner]
    union_geom = shapely.unary_union(buff_polys)
    full_polys_list: list[Any] = []
    ext_polys_list: list[Any] = []
    ext_xy_list: list[Flyttal] = []
    holes_list: list[tuple[Any, ...]] = []
    for g in shapely.get_parts(union_geom):
        if g.geom_type != "Polygon" or float(g.area) <= 0.0:
            continue
        full_polys_list.append(g)
        ext_p = shapely.Polygon(g.exterior)
        ext_polys_list.append(ext_p)
        simp = ext_p.simplify(0.6, preserve_topology=True)
        coords = np.asarray(simp.exterior.coords[:-1], dtype=np.float64)
        ext_xy_list.append(coords)
        holes_list.append(tuple(shapely.Polygon(h) for h in g.interiors))

    c_tree = shapely.STRtree(full_polys_list) if full_polys_list else None
    b_cluster = np.full(n_bygg, -1, dtype=np.int32)
    if full_polys_list:
        rep_pts = shapely.points(
            [float(p.representative_point().x) for p in scen.polygoner],
            [float(p.representative_point().y) for p in scen.polygoner],
        )
        pt_i, cl_i = c_tree.query(rep_pts, predicate="intersects")  # type: ignore[union-attr]
        for pi, ci in zip(pt_i, cl_i, strict=True):
            b_cluster[int(pi)] = int(ci)
        # Fallback om någon tunn skärm föll utanför efter förenkling
        for bi in range(n_bygg):
            if b_cluster[bi] < 0:
                dists = [float(scen.polygoner[bi].distance(cp)) for cp in full_polys_list]
                b_cluster[bi] = int(np.argmin(dists))

    vagg_mitt = np.column_stack([0.5 * (wae + wbe), 0.5 * (wan + wbn)])
    vagg_tree = cKDTree(vagg_mitt) if wae.size > 0 else None

    c_bounds_list = tuple(
        (float(p.bounds[0]), float(p.bounds[1]), float(p.bounds[2]), float(p.bounds[3]))
        for p in full_polys_list
    )
    c_bounds = (
        np.asarray(c_bounds_list, dtype=np.float64)
        if c_bounds_list
        else np.zeros((0, 4), dtype=np.float64)
    )
    c_konvex = tuple(
        len(holes) == 0 and float(ext_p.area) >= 0.999 * float(ext_p.convex_hull.area)
        for ext_p, holes in zip(ext_polys_list, holes_list, strict=True)
    )
    c_ext_tuples = tuple(
        tuple((float(row[0]), float(row[1])) for row in arr) for arr in ext_xy_list
    )
    c_has_holes = tuple(bool(holes) for holes in holes_list)
    b_wall_counts = np.asarray([len(lst) for lst in b_wall_lists_mut], dtype=np.int64)

    return _GeometriKontext(
        wae=wae,
        wan=wan,
        wbe=wbe,
        wbn=wbn,
        wdx=wbe - wae,
        wdy=wbn - wan,
        w_xmin=np.minimum(wae, wbe),
        w_xmax=np.maximum(wae, wbe),
        w_ymin=np.minimum(wan, wbn),
        w_ymax=np.maximum(wan, wbn),
        w_ne=np.asarray(vaggar.normal_e, dtype=np.float64),
        w_nn=np.asarray(vaggar.normal_n, dtype=np.float64),
        w_langd=np.asarray(vaggar.langd_m, dtype=np.float64),
        w_tak=np.asarray(vaggar.tak_rh2000_m, dtype=np.float64),
        w_reflloss=np.asarray(vaggar.reflektionsforlust_db, dtype=np.float64),
        w_bid=w_bid,
        b_bounds=b_bounds,
        b_tak=b_tak,
        b_wall_lists=tuple(b_wall_lists_mut),
        b_wall_counts=b_wall_counts,
        b_cluster=b_cluster,
        cluster_ext_xy=tuple(ext_xy_list),
        cluster_ext_xy_tuples=c_ext_tuples,
        cluster_ext_polys=tuple(ext_polys_list),
        cluster_full_polys=tuple(full_polys_list),
        cluster_holes=tuple(holes_list),
        cluster_has_holes=c_has_holes,
        cluster_bounds=c_bounds,
        cluster_bounds_list=c_bounds_list,
        cluster_ar_konvex=c_konvex,
        cluster_tree=c_tree,
        vagg_mitt_tree=vagg_tree,
        max_vagg_langd_m=float(np.max(vaggar.langd_m)) if vaggar.langd_m.size > 0 else 0.0,
        g_raster=g_raster,
        okant_raster=okant_raster,
    )


def _ovre_konvext_holje(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Övre konvext hölje (spänd tråd) för punkter sorterade med ökande ``x``."""
    hull: list[tuple[float, float]] = []
    for p in pts:
        while len(hull) >= 2:
            x1, y1 = hull[-2]
            x2, y2 = hull[-1]
            x3, y3 = p
            # Behåll endast strikt högersväng (konvex uppåt: korsprodukt < 0).
            cross = (x2 - x1) * (y3 - y1) - (y2 - y1) * (x3 - x1)
            if cross >= -1.0e-12:
                hull.pop()
            else:
                break
        hull.append(p)
    return hull


def _nedre_konvext_holje(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Nedre konvext hölje (spänd tråd på högra sidan) för punkter sorterade i ``x``."""
    hull: list[tuple[float, float]] = []
    for p in pts:
        while len(hull) >= 2:
            x1, y1 = hull[-2]
            x2, y2 = hull[-1]
            x3, y3 = p
            cross = (x2 - x1) * (y3 - y1) - (y2 - y1) * (x3 - x1)
            if cross <= 1.0e-12:
                hull.pop()
            else:
                break
        hull.append(p)
    return hull


def _punkt_i_ring(px: float, py: float, ring: tuple[tuple[float, float], ...]) -> bool:
    """Snabb ren-Python ray-casting för punkt-i-polygon utan Shapely-overhead."""
    inside = False
    x1, y1 = ring[-1]
    for x2, y2 in ring:
        if (y1 > py) != (y2 > py):
            x_int = x1 + (py - y1) * (x2 - x1) / (y2 - y1)
            if px < x_int:
                inside = not inside
        x1, y1 = x2, y2
    return inside


def _sidodiffraktion_2d(
    sx: float,
    sy: float,
    rx: float,
    ry: float,
    d_xy: float,
    kluster_id: int,
    ctx: _GeometriKontext,
) -> tuple[tuple[float, int] | None, tuple[float, int] | None, float | None]:
    """Beräknar horisontella sidobanor ``(l_xy, antal_horn)`` runt ett kluster."""
    cb = ctx.cluster_bounds_list[kluster_id]
    s_in_box = (cb[0] <= sx <= cb[2]) and (cb[1] <= sy <= cb[3])
    r_in_box = (cb[0] <= rx <= cb[2]) and (cb[1] <= ry <= cb[3])
    if s_in_box or r_in_box:
        if ctx.cluster_has_holes[kluster_id]:
            ext_poly = ctx.cluster_ext_polys[kluster_id]
            s_in = bool(shapely.contains_xy(ext_poly, sx, sy)) if s_in_box else False
            r_in = bool(shapely.contains_xy(ext_poly, rx, ry)) if r_in_box else False
        else:
            ring_k = ctx.cluster_ext_xy_tuples[kluster_id]
            s_in = _punkt_i_ring(sx, sy, ring_k) if s_in_box else False
            r_in = _punkt_i_ring(rx, ry, ring_k) if r_in_box else False
        if s_in != r_in:
            return None, None, None

    ring = ctx.cluster_ext_xy_tuples[kluster_id]
    if len(ring) < 3:
        return None, None, None

    ux = (rx - sx) / d_xy
    uy = (ry - sy) / d_xy
    v_raw: list[tuple[float, float, float, float]] = []
    h_raw: list[tuple[float, float, float, float]] = []
    has_v_pos = False
    has_h_neg = False
    min_abs_v = math.inf

    for px, py in ring:
        dx_v = px - sx
        dy_v = py - sy
        pu = dx_v * ux + dy_v * uy
        if 0.0 <= pu <= d_xy:
            pv = -dx_v * uy + dy_v * ux
            if pv > 1.0e-6:
                has_v_pos = True
                if 0.0 < pu < d_xy:
                    v_raw.append((pu, pv, px, py))
                if pv < min_abs_v:
                    min_abs_v = pv
            elif pv < -1.0e-6:
                has_h_neg = True
                if 0.0 < pu < d_xy:
                    h_raw.append((pu, pv, px, py))
                if -pv < min_abs_v:
                    min_abs_v = -pv
            else:
                min_abs_v = 0.0

    min_sidomarg = min_abs_v if (has_v_pos and has_h_neg) else None
    # Förfiltrera endast när minst en sida har hörn inom strålspannet.
    if not v_raw and not h_raw:
        return None, None, min_sidomarg

    if len(v_raw) > 1:
        v_raw.sort()
    if len(h_raw) > 1:
        h_raw.sort()

    c_bounds_list = ctx.cluster_bounds_list
    c_polys = ctx.cluster_full_polys
    skip_own = ctx.cluster_ar_konvex[kluster_id]
    ext_rings = ctx.cluster_ext_xy_tuples
    has_holes_t = ctx.cluster_has_holes

    bb_x0 = min(sx, rx, cb[0])
    bb_y0 = min(sy, ry, cb[1])
    bb_x1 = max(sx, rx, cb[2])
    bb_y1 = max(sy, ry, cb[3])
    cand_cids: list[int] = [
        cid_chk
        for cid_chk, (bx0, by0, bx1, by1) in enumerate(c_bounds_list)
        if not (skip_own and cid_chk == kluster_id)
        and bx1 >= bb_x0
        and bx0 <= bb_x1
        and by1 >= bb_y0
        and by0 <= bb_y1
    ]

    def _utvardera_sida(
        pts_raw: list[tuple[float, float, float, float]],
        ar_vanster: bool,
    ) -> tuple[float, int] | None:
        if not pts_raw:
            return None
        pts_list = [(0.0, 0.0, sx, sy), *pts_raw, (d_xy, 0.0, rx, ry)]
        hull_idx: list[int] = []
        for idx_p, p in enumerate(pts_list):
            x3, y3 = p[0], p[1]
            while len(hull_idx) >= 2:
                x1, y1, _, _ = pts_list[hull_idx[-2]]
                x2, y2, _, _ = pts_list[hull_idx[-1]]
                cross = (x2 - x1) * (y3 - y1) - (y2 - y1) * (x3 - x1)
                if (cross >= -1.0e-12) if ar_vanster else (cross <= 1.0e-12):
                    hull_idx.pop()
                else:
                    break
            hull_idx.append(idx_p)
        if len(hull_idx) <= 2:
            return None

        l_xy = 0.0
        n_legs = len(hull_idx) - 1
        mids_x: list[float] = []
        mids_y: list[float] = []
        for i_h in range(n_legs):
            _, _, ax, ay = pts_list[hull_idx[i_h]]
            _, _, bx, by = pts_list[hull_idx[i_h + 1]]
            l_xy += math.hypot(bx - ax, by - ay)
            mids_x.append(0.5 * (ax + bx))
            mids_y.append(0.5 * (ay + by))

        if cand_cids:
            leg_x0 = min(mids_x)
            leg_x1 = max(mids_x)
            leg_y0 = min(mids_y)
            leg_y1 = max(mids_y)

            # Kontrollera att sidobanans ben inte skär igenom en byggnad (ren Python ray-casting).
            for cid_chk in cand_cids:
                bx0, by0, bx1, by1 = c_bounds_list[cid_chk]
                if bx1 < leg_x0 or bx0 > leg_x1 or by1 < leg_y0 or by0 > leg_y1:
                    continue
                ring_chk = ext_rings[cid_chk]
                has_h = has_holes_t[cid_chk]
                for mx, my in zip(mids_x, mids_y, strict=True):
                    if bx0 <= mx <= bx1 and by0 <= my <= by1:
                        if has_h:
                            if bool(shapely.contains_xy(c_polys[cid_chk], mx, my)):
                                return None
                        else:
                            inside = False
                            x1_p, y1_p = ring_chk[-1]
                            for x2_p, y2_p in ring_chk:
                                if (y1_p > my) != (y2_p > my):
                                    x_int = x1_p + (my - y1_p) * (x2_p - x1_p) / (y2_p - y1_p)
                                    if mx < x_int:
                                        inside = not inside
                                x1_p, y1_p = x2_p, y2_p
                            if inside:
                                return None
        return l_xy, len(hull_idx) - 2

    return (
        _utvardera_sida(v_raw, True),
        _utvardera_sida(h_raw, False),
        min_sidomarg,
    )


def _skarm_intervall_for_stralar(
    sx: Flyttal,
    sy: Flyttal,
    rx: Flyttal,
    ry: Flyttal,
    ctx: _GeometriKontext,
    *,
    tillat_enkelsnitt: bool = False,
) -> tuple[
    list[list[tuple[float, float, float, int]]],
    list[list[tuple[float, float, float, int]]],
]:
    """Hittar alla byggnad-/skärmintervall ``(x_in, x_ut, tak_m, bid)`` längs ``M`` strålar."""
    m = int(sx.shape[0])
    intervall_per_strale: list[list[tuple[float, float, float, int]]] = [[] for _ in range(m)]
    if ctx.b_bounds.shape[0] == 0 or m == 0:
        return intervall_per_strale, intervall_per_strale

    # Chunka stora strålsatser så mellanarrayer aldrig spikar RAM
    if m > 4096:
        for s0 in range(0, m, 4096):
            s1 = min(m, s0 + 4096)
            sub_iv, _ = _skarm_intervall_for_stralar(
                sx[s0:s1],
                sy[s0:s1],
                rx[s0:s1],
                ry[s0:s1],
                ctx,
                tillat_enkelsnitt=tillat_enkelsnitt,
            )
            intervall_per_strale[s0:s1] = sub_iv
        return intervall_per_strale, intervall_per_strale

    dx = rx - sx
    dy = ry - sy
    d_xy = np.hypot(dx, dy)
    rxmin = np.minimum(sx, rx)[:, None]
    rxmax = np.maximum(sx, rx)[:, None]
    rymin = np.minimum(sy, ry)[:, None]
    rymax = np.maximum(sy, ry)[:, None]

    bcand = (
        (rxmin <= ctx.b_bounds[None, :, 2])
        & (rxmax >= ctx.b_bounds[None, :, 0])
        & (rymin <= ctx.b_bounds[None, :, 3])
        & (rymax >= ctx.b_bounds[None, :, 1])
    )
    ri_b, bi_b = np.nonzero(bcand)
    if ri_b.size == 0:
        return intervall_per_strale, intervall_per_strale

    cx0 = ctx.b_bounds[bi_b, 0]
    cy0 = ctx.b_bounds[bi_b, 1]
    cx1 = ctx.b_bounds[bi_b, 2]
    cy1 = ctx.b_bounds[bi_b, 3]
    dx_b = dx[ri_b]
    dy_b = dy[ri_b]
    sx_b = sx[ri_b]
    sy_b = sy[ri_b]
    c00 = (cx0 - sx_b) * dy_b - (cy0 - sy_b) * dx_b
    c10 = (cx1 - sx_b) * dy_b - (cy0 - sy_b) * dx_b
    c01 = (cx0 - sx_b) * dy_b - (cy1 - sy_b) * dx_b
    c11 = (cx1 - sx_b) * dy_b - (cy1 - sy_b) * dx_b
    korsar = ~(
        ((c00 > 0.0) & (c10 > 0.0) & (c01 > 0.0) & (c11 > 0.0))
        | ((c00 < 0.0) & (c10 < 0.0) & (c01 < 0.0) & (c11 < 0.0))
    )
    ri_b = ri_b[korsar]
    bi_b = bi_b[korsar]
    if ri_b.size == 0:
        return intervall_per_strale, intervall_per_strale

    counts = ctx.b_wall_counts[bi_b]
    tot_w = int(np.sum(counts))
    if tot_w == 0:
        return intervall_per_strale, intervall_per_strale

    ri_w = np.repeat(ri_b, counts)
    bi_w = np.repeat(bi_b, counts)
    wi = np.concatenate([ctx.b_wall_lists[b] for b in bi_b.tolist()])

    denom = dx[ri_w] * ctx.wdy[wi] - dy[ri_w] * ctx.wdx[wi]
    ok = np.abs(denom) > 1.0e-12
    ri_w, bi_w, wi, denom = ri_w[ok], bi_w[ok], wi[ok], denom[ok]
    qx = ctx.wae[wi] - sx[ri_w]
    qy = ctx.wan[wi] - sy[ri_w]
    t = (qx * ctx.wdy[wi] - qy * ctx.wdx[wi]) / denom
    u = (qx * dy[ri_w] - qy * dx[ri_w]) / denom
    traff = (t > 1.0e-7) & (t < 1.0 - 1.0e-7) & (u >= -1.0e-9) & (u <= 1.0 + 1.0e-9)

    if not bool(np.any(traff)):
        return intervall_per_strale, intervall_per_strale

    t_hit = t[traff] * d_xy[ri_w[traff]]
    r_hit = ri_w[traff]
    b_hit = bi_w[traff]

    # Vektoriserad gruppering per (ray, byggnad) -> (min(t), max(t))
    ord_hit = np.lexsort((t_hit, b_hit, r_hit))
    r_s = r_hit[ord_hit]
    b_s = b_hit[ord_hit]
    t_s = t_hit[ord_hit]
    if r_s.size >= (1 if tillat_enkelsnitt else 2):
        gr_ny = np.empty(r_s.size, dtype=np.bool_)
        gr_ny[0] = True
        gr_ny[1:] = (r_s[1:] != r_s[:-1]) | (b_s[1:] != b_s[:-1])
        starts = np.flatnonzero(gr_ny)
        ends = np.empty_like(starts)
        ends[:-1] = starts[1:] - 1
        ends[-1] = r_s.size - 1
        flera = (ends >= starts) if tillat_enkelsnitt else (ends > starts)
        if bool(np.any(flera)):
            s_ok = starts[flera]
            e_ok = ends[flera]
            t_ins = t_s[s_ok]
            t_uts = t_s[e_ok]
            bredd_ok = (
                ((e_ok == s_ok) | ((t_uts - t_ins) >= 1.0e-4))
                if tillat_enkelsnitt
                else ((t_uts - t_ins) >= 1.0e-4)
            )
            if bool(np.any(bredd_ok)):
                s_ok = s_ok[bredd_ok]
                t_ins = t_ins[bredd_ok]
                t_uts = t_uts[bredd_ok]
                r_arr_fin = r_s[s_ok]
                b_arr_fin = b_s[s_ok]
                taks_arr_fin = ctx.b_tak[b_arr_fin]
                if r_arr_fin.size > 1:
                    ord_tin = np.lexsort((t_ins, r_arr_fin))
                    r_arr_fin = r_arr_fin[ord_tin]
                    t_ins = t_ins[ord_tin]
                    t_uts = t_uts[ord_tin]
                    taks_arr_fin = taks_arr_fin[ord_tin]
                    b_arr_fin = b_arr_fin[ord_tin]
                for rr, t_in, t_ut, tak_m, bb in zip(
                    r_arr_fin.tolist(),
                    t_ins.tolist(),
                    t_uts.tolist(),
                    taks_arr_fin.tolist(),
                    b_arr_fin.tolist(),
                    strict=True,
                ):
                    intervall_per_strale[rr].append((t_in, t_ut, tak_m, bb))

    return intervall_per_strale, intervall_per_strale


def _sampla_terrang_och_g(
    scen: Bullerscen,
    ctx: _GeometriKontext,
    sx: Flyttal,
    sy: Flyttal,
    rx: Flyttal,
    ry: Flyttal,
    d_xy: Flyttal,
) -> tuple[Flyttal, Flyttal, Flyttal, NDArray[np.bool_], Flyttal]:
    """Samplar terränghöjd och markfaktor G längs ``M`` strålar (9 jämna punkter)."""
    n_s = 9
    fracs = np.linspace(0.0, 1.0, n_s, dtype=np.float64)[None, :]  # (1, 9)
    px = np.clip(sx[:, None] + (rx - sx)[:, None] * fracs, scen.e_min_m, scen.e_max_m)
    py = np.clip(sy[:, None] + (ry - sy)[:, None] * fracs, scen.n_min_m, scen.n_max_m)

    z_ter = scen.markhojd_m(px.ravel(), py.ravel()).reshape(sx.shape[0], n_s)
    kol = np.clip(
        np.floor((px - scen.e_min_m) / scen.cell_m).astype(np.int64),
        0,
        scen.antal_kolumner - 1,
    )
    rad = np.clip(
        np.floor((scen.n_max_m - py) / scen.cell_m).astype(np.int64),
        0,
        scen.antal_rader - 1,
    )
    g_pts = ctx.g_raster[rad, kol]
    okant_pts = ctx.okant_raster[rad, kol]
    strale_okant = np.any(okant_pts, axis=1)

    # Medelvärde över kända markceller (1..9), utan att gissa för kod 0.
    kand_mask = ~np.isnan(g_pts)
    antal_kanda = np.sum(kand_mask, axis=1)
    summa_g = np.sum(np.where(kand_mask, g_pts, 0.0), axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        g_medel = np.where(antal_kanda > 0, summa_g / np.maximum(antal_kanda, 1), np.nan)

    # Terrängens sänka under kordan S->R för effektiv höjd i markreflektion.
    z_korda = z_ter[:, :1] + (z_ter[:, -1:] - z_ter[:, :1]) * fracs
    sag = np.maximum(0.0, np.mean(np.maximum(0.0, z_korda - z_ter), axis=1))
    return z_ter, fracs[0], g_medel, strale_okant, sag


def _antal_omslutande_riktningar_batch(
    re: Flyttal,
    rn: Flyttal,
    rz: Flyttal,
    egen_bids: NDArray[np.int32],
    fasadnormal_deg: Flyttal,
    ctx: _GeometriKontext,
) -> NDArray[np.int32]:
    """Batch-beräknar antal spärrade kvadranter (0..4) för ``M`` mottagare i ett anrop."""
    m = int(re.shape[0])
    out = np.zeros(m, dtype=np.int32)
    if m == 0 or ctx.b_bounds.shape[0] == 0:
        return out

    offsets = np.array([0.0, -25.0, 25.0], dtype=np.float64)
    q_centers = np.array([0.0, 90.0, 180.0, 270.0], dtype=np.float64)
    az_deg = fasadnormal_deg[:, None, None] + q_centers[None, :, None] + offsets[None, None, :]
    az_rad = np.radians(az_deg)
    sx_b = np.broadcast_to(re[:, None, None], az_rad.shape).ravel()
    sy_b = np.broadcast_to(rn[:, None, None], az_rad.shape).ravel()
    xe_b = (re[:, None, None] + _SLUTEN_GARD_RADIE_M * np.sin(az_rad)).ravel()
    xn_b = (rn[:, None, None] + _SLUTEN_GARD_RADIE_M * np.cos(az_rad)).ravel()

    iv_all, _ = _skarm_intervall_for_stralar(
        sx_b, sy_b, xe_b, xn_b, ctx, tillat_enkelsnitt=True
    )
    for mi in range(m):
        rz_m = float(rz[mi])
        eb = int(egen_bids[mi])
        bas = mi * 12
        kv = 0
        for q in range(4):
            traff = False
            for o_i in range(3):
                for _tin, _tut, tak_m, bid in iv_all[bas + q * 3 + o_i]:
                    if bid != eb and tak_m > rz_m:
                        traff = True
                        break
                if traff:
                    break
            if traff:
                kv += 1
        out[mi] = kv
    return out


# ---------------------------------------------------------------------------
# OverforingsOperator + SHA-256-cache + lokal patchuppdatering
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _StralFysik:
    """Beräknade överföringsfaktorer och diagnostik för en mängd ``(r, s)``-par."""

    t_nom: Flyttal  # (n_par, n_h, 3)
    t_min: Flyttal  # (n_par, n_h, 3)
    t_max: Flyttal  # (n_par, n_h, 3)
    avstand_m: Flyttal  # (n_par,)
    g_medel: Flyttal  # (n_par,)
    skarmdampning_db: Flyttal  # (n_par,)
    min_los_marg_m: Flyttal  # (n_par,) NaN om ingen nära kant
    okant_mark: NDArray[np.bool_]  # (n_par,)


def _berakna_par_fysik(
    scen: Bullerscen,
    ctx: _GeometriKontext,
    re: Flyttal,
    rn: Flyttal,
    rh_over_mark: Flyttal,
    r_bid: Sequence[str | None],
    se: Flyttal,
    sn: Flyttal,
    seg_a_e: Flyttal,
    seg_a_n: Flyttal,
    seg_b_e: Flyttal,
    seg_b_n: Flyttal,
    seg_langd: Flyttal,
    params: SkissAkustikParametrar,
    *,
    par_mask: NDArray[np.bool_] | None = None,
) -> _StralFysik:
    """Beräknar 3-bands linjära överföringsfaktorer för alla ``(r, s)``-par i ``re × se``."""
    n_r = int(re.shape[0])
    n_s = int(se.shape[0])
    n_h = len(params.delkallhojder_m)
    m_tot = n_r * n_s

    t_nom = np.zeros((m_tot, n_h, 3), dtype=np.float64)
    t_min = np.zeros((m_tot, n_h, 3), dtype=np.float64)
    t_max = np.zeros((m_tot, n_h, 3), dtype=np.float64)
    avst_ut = np.zeros(m_tot, dtype=np.float64)
    g_ut = np.full(m_tot, np.nan, dtype=np.float64)
    damp_ut = np.zeros(m_tot, dtype=np.float64)
    marg_ut = np.full(m_tot, np.nan, dtype=np.float64)
    okant_ut = np.zeros(m_tot, dtype=np.bool_)

    if m_tot == 0:
        return _StralFysik(t_nom, t_min, t_max, avst_ut, g_ut, damp_ut, marg_ut, okant_ut)

    c0 = ljudhastighet_m_s(params.temperatur_c)
    f3 = np.asarray(SKISS_BAND_HZ, dtype=np.float64)
    alpha3 = (
        luftabsorption_db_per_m(
            f3,
            params.temperatur_c,
            params.relativ_fuktighet_procent,
            params.lufttryck_kpa,
        )
        if params.inkludera_luftabsorption
        else np.zeros(3, dtype=np.float64)
    )
    lam3 = c0 / f3
    hs_arr = np.asarray(params.delkallhojder_m, dtype=np.float64)  # (n_h,)

    r_mark_z = scen.markhojd_m(re, rn)
    s_mark_z = scen.markhojd_m(se, sn)

    # Vektoriserad utvärdering för en sats av sub-/bas-strålar
    def _utvardera_stralsats(
        sub_sx: Flyttal,
        sub_sy: Flyttal,
        sub_sz_mark: Flyttal,
        sub_rx: Flyttal,
        sub_ry: Flyttal,
        sub_rz_mark: Flyttal,
        sub_rh: Flyttal,
    ) -> tuple[
        Flyttal,
        Flyttal,
        Flyttal,
        Flyttal,
        Flyttal,
        Flyttal,
        NDArray[np.bool_],
        Flyttal,
    ]:
        k_cnt = int(sub_sx.shape[0])
        if k_cnt == 0:
            z0 = np.zeros((0, n_h, 3), dtype=np.float64)
            z1 = np.zeros(0, dtype=np.float64)
            return (
                z0,
                z0,
                z0,
                z1,
                z1,
                z1,
                np.zeros(0, dtype=np.bool_),
                np.full(0, np.nan, dtype=np.float64),
            )

        d_xy = np.maximum(np.hypot(sub_rx - sub_sx, sub_ry - sub_sy), _MIN_AVSTAND_M)
        z_ter, fracs, g_path, ray_okant, sag = _sampla_terrang_och_g(
            scen, ctx, sub_sx, sub_sy, sub_rx, sub_ry, d_xy
        )
        intervall, _ = (
            _skarm_intervall_for_stralar(sub_sx, sub_sy, sub_rx, sub_ry, ctx)
            if params.inkludera_diffraktion
            else ([[] for _ in range(k_cnt)], [[] for _ in range(k_cnt)])
        )

        # Grundläggande 3D-avstånd och markeffekt
        zs_3d = sub_sz_mark[:, None] + hs_arr[None, :]  # (k_cnt, n_h)
        zr_3d = (sub_rz_mark + sub_rh)[:, None]  # (k_cnt, 1)
        r1_3d = np.maximum(np.hypot(d_xy[:, None], zr_3d - zs_3d), _MIN_AVSTAND_M)  # (k_cnt, n_h)

        spread = 1.0 / (4.0 * math.pi * r1_3d * r1_3d)  # (k_cnt, n_h)
        g_nom = np.where(np.isnan(g_path), np.nan, np.clip(g_path, 0.0, 1.0))
        g_for_min = np.where(ray_okant, 1.0, np.where(np.isnan(g_nom), 1.0, g_nom))
        g_calc = np.where(np.isnan(g_nom), 0.0, g_nom)

        def _fri_markfaktorer(idxs: NDArray[np.intp]) -> tuple[Flyttal, Flyttal, Flyttal]:
            n_sel = int(idxs.shape[0])
            if not params.inkludera_markeffekt or n_sel == 0:
                ones = np.ones((n_sel, n_h, 3), dtype=np.float64)
                return ones, ones, ones
            hs_eff = np.maximum(hs_arr[None, :] + sag[idxs, None], 0.01)
            hr_eff = np.maximum(sub_rh[idxs, None] + sag[idxs, None], 0.01)
            d_sel = d_xy[idxs, None]
            gf_n = _markfaktor_fri(
                d_sel, hs_eff, hr_eff, _g_till_sigma(g_calc[idxs])[:, None], c0
            )
            nonzero_g = g_calc[idxs] > 0.0
            if bool(np.any(nonzero_g)):
                if bool(np.all(nonzero_g)):
                    gf_h = _markfaktor_fri(
                        d_sel, hs_eff, hr_eff, np.full((n_sel, 1), 20_000.0), c0
                    )
                else:
                    gf_h = gf_n.copy()
                    nz_idx = np.flatnonzero(nonzero_g)
                    gf_h[nz_idx] = _markfaktor_fri(
                        d_sel[nz_idx],
                        hs_eff[nz_idx],
                        hr_eff[nz_idx],
                        np.full((int(nz_idx.size), 1), 20_000.0),
                        c0,
                    )
            else:
                gf_h = gf_n
            ok_sel = ray_okant[idxs]
            gf_gm = (
                _markfaktor_fri(
                    d_sel, hs_eff, hr_eff, _g_till_sigma(g_for_min[idxs])[:, None], c0
                )
                if bool(np.any(ok_sel))
                else gf_n
            )
            return gf_n, np.minimum(gf_n, gf_gm), np.maximum(gf_n, gf_h)

        out_nom = np.zeros((k_cnt, n_h, 3), dtype=np.float64)
        out_min = np.zeros((k_cnt, n_h, 3), dtype=np.float64)
        out_max = np.zeros((k_cnt, n_h, 3), dtype=np.float64)
        out_damp = np.zeros(k_cnt, dtype=np.float64)
        out_marg = np.full(k_cnt, np.nan, dtype=np.float64)

        x_ter = fracs[None, :] * d_xy[:, None]  # (k_cnt, 9)
        medvind_mask = d_xy > STANDARD_MEDVIND_AVSTAND_M
        medvind_fakt = np.where(medvind_mask, 10.0 ** (STANDARD_MEDVIND_TILLAGG_DB / 10.0), 1.0)

        # Snabb vektoriserad beräkning för helt oskymda strålar (inga byggnader + fri terräng)
        har_byggnad = np.fromiter((bool(iv) for iv in intervall), dtype=np.bool_, count=k_cnt)
        zs_min = np.min(zs_3d, axis=1)  # (k_cnt,)
        z_los_min_ter = zs_min[:, None] + (zr_3d - zs_min[:, None]) * fracs[None, :]
        ter_skymd = np.any(z_ter[:, 1:-1] > z_los_min_ter[:, 1:-1] + 1.0e-7, axis=1)
        oskymd_mask = (~har_byggnad) & (~ter_skymd)

        if bool(np.any(oskymd_mask)):
            u_idx = np.flatnonzero(oskymd_mask)
            gf_nom_u, gf_min_u, gf_max_u = _fri_markfaktorer(u_idx)
            air_u = np.power(10.0, -alpha3[None, None, :] * r1_3d[u_idx, :, None] / 10.0)
            base_u = spread[u_idx, :, None] * air_u
            kanda_u = ~np.isnan(g_nom[u_idx])
            out_nom[u_idx] = np.where(kanda_u[:, None, None], base_u * gf_nom_u, np.nan)
            out_min[u_idx] = base_u * gf_min_u
            out_max[u_idx] = base_u * gf_max_u * medvind_fakt[u_idx, None, None]

        # För skymda kandidater samlas ev. oskymda (p_idx, h_idx) för batchad fri markeffekt,
        # en snabb vektoriserad sats för delade höjder (enkel_*), och övriga (scr_*).
        senare_fri_p: list[int] = []
        senare_fri_h: list[int] = []
        enkel_p: list[int] = []
        enkel_xt: list[float] = []
        enkel_zt: list[float] = []
        enkel_suf0: list[float] = []
        enkel_ctop: list[float] = []
        enkel_s1_len: list[float] = []
        enkel_s1_cap: list[float] = []
        enkel_s2_len: list[float] = []
        enkel_s2_cap: list[float] = []

        scr_p: list[int] = []
        scr_h: list[int] = []
        scr_dtop: list[float] = []
        scr_ctop: list[float] = []
        scr_ds1: list[float] = []
        scr_cs1: list[float] = []
        scr_ds2: list[float] = []
        scr_cs2: list[float] = []

        skymda_kand = np.flatnonzero(~oskymd_mask)
        if skymda_kand.size > 0:
            ter_skymd_l = ter_skymd.tolist()
            d_xy_l = d_xy.tolist()
            zr_l = zr_3d[:, 0].tolist()
            zs_l = zs_3d.tolist()
            r1_l = r1_3d.tolist()
            sub_sx_l = sub_sx.tolist()
            sub_sy_l = sub_sy.tolist()
            sub_rx_l = sub_rx.tolist()
            sub_ry_l = sub_ry.tolist()
            b_cluster_l = ctx.b_cluster.tolist()
            incl_sido = params.inkludera_sidodiffraktion
            tak_enkel = STANDARD_TAK_ENKEL_DB
            tak_dubbel = STANDARD_TAK_DUBBEL_DB
        for p_idx in skymda_kand.tolist():
            d_p = d_xy_l[p_idx]
            ivs = intervall[p_idx]
            sido_beraknad = False
            sido_v: tuple[float, int] | None = None
            sido_h: tuple[float, int] | None = None
            sido_marg_v: float | None = None
            zr_v = zr_l[p_idx]
            zs_row = zs_l[p_idx]
            r1_row = r1_l[p_idx]

            # Om all terräng ligger under lägsta siktlinjen kan marken inte påverka höljet
            ter_platt = not ter_skymd_l[p_idx]

            # Slutet snabbspår för enstaka byggnad högre än både källa och mottagare över platt mark
            if n_h > 1 and ter_platt and len(ivs) == 1:
                t_in, t_ut, tak_m, bid = ivs[0]
                zs_max = zs_row[n_h - 1]
                if tak_m > zr_v + 1.0e-6 and tak_m > zs_max + 1.0e-6:
                    slope_max = (zr_v - zs_max) / d_p
                    m_in = (zs_max + slope_max * t_in) - tak_m
                    m_ut = (zs_max + slope_max * t_ut) - tak_m
                    out_marg[p_idx] = m_in if abs(m_in) <= abs(m_ut) else m_ut
                    if incl_sido:
                        sido_v, sido_h, sido_marg_v = _sidodiffraktion_2d(
                            sub_sx_l[p_idx],
                            sub_sy_l[p_idx],
                            sub_rx_l[p_idx],
                            sub_ry_l[p_idx],
                            d_p,
                            b_cluster_l[bid],
                            ctx,
                        )
                        if sido_marg_v is not None and (
                            math.isnan(out_marg[p_idx]) or sido_marg_v < abs(out_marg[p_idx])
                        ):
                            out_marg[p_idx] = sido_marg_v
                    enkel_p.append(p_idx)
                    enkel_xt.append(t_in)
                    enkel_zt.append(tak_m)
                    enkel_suf0.append(
                        (t_ut - t_in) + math.hypot(d_p - t_ut, zr_v - tak_m)
                    )
                    enkel_ctop.append(tak_dubbel if (t_ut - t_in) > 0.5 else tak_enkel)
                    if sido_v is not None:
                        enkel_s1_len.append(sido_v[0])
                        enkel_s1_cap.append(tak_dubbel if sido_v[1] >= 2 else tak_enkel)
                    else:
                        enkel_s1_len.append(-1.0)
                        enkel_s1_cap.append(0.0)
                    if sido_h is not None:
                        enkel_s2_len.append(sido_h[0])
                        enkel_s2_cap.append(tak_dubbel if sido_h[1] >= 2 else tak_enkel)
                    else:
                        enkel_s2_len.append(-1.0)
                        enkel_s2_cap.append(0.0)
                    continue

            if ter_platt:
                bas_pts = []
                ar_sorterad = True
                prev_x = -1.0
                for t_in, t_ut, tak_m, _bid in ivs:
                    if t_in < prev_x:
                        ar_sorterad = False
                    bas_pts.append((t_in, tak_m))
                    bas_pts.append((t_ut, tak_m))
                    prev_x = t_ut
                if d_p < prev_x:
                    ar_sorterad = False
                bas_pts.append((d_p, zr_v))
            else:
                ar_sorterad = False
                x_ter_row = x_ter[p_idx].tolist()
                z_ter_row = z_ter[p_idx].tolist()
                bas_pts = [(x_ter_row[t_i], z_ter_row[t_i]) for t_i in range(1, 8)]
                for t_in, t_ut, tak_m, _bid in ivs:
                    bas_pts.append((t_in, tak_m))
                    bas_pts.append((t_ut, tak_m))
                bas_pts.append((d_p, zr_v))
            if len(bas_pts) == 3 and bas_pts[0][1] > zr_v + 1.0e-6:
                bas_hull = bas_pts
            else:
                if not ar_sorterad and len(bas_pts) > 3:
                    bas_pts.sort()
                bas_hull = _ovre_konvext_holje(bas_pts)
            n_bh = len(bas_hull)
            # Förberäkna ackumulerad båglängd från höger i bas_hull så tangent-utvärdering blir O(1)
            suffix_len = [0.0] * n_bh
            acc_l = 0.0
            for idx_b in range(n_bh - 2, -1, -1):
                ax, az = bas_hull[idx_b]
                bx, bz = bas_hull[idx_b + 1]
                acc_l += math.hypot(bx - ax, bz - az)
                suffix_len[idx_b] = acc_l

            # Snabbspår när n_h > 1 och alla höjder delar k_start == 0, skymd och kluster
            anvand_enkel = n_h > 1
            if anvand_enkel:
                zs_min = zs_row[0]
                zs_max = zs_row[n_h - 1]
                slope_min = (zr_v - zs_min) / d_p
                slope_max = (zr_v - zs_max) / d_p
                skymd_max = False
                for px_v, pz_v in bas_hull[:-1]:
                    if pz_v > zs_max + slope_max * px_v + 1.0e-7:
                        skymd_max = True
                        break
                if not skymd_max:
                    anvand_enkel = False
                elif n_bh >= 2:
                    x2, y2 = bas_hull[0]
                    x3, y3 = bas_hull[1]
                    if x2 * (y3 - zs_max) - (y2 - zs_max) * x3 >= -1.0e-12:
                        anvand_enkel = False

                if anvand_enkel:
                    cl_gem = -1
                    cl_gem_cnt = 0
                    min_m = out_marg[p_idx]
                    zs_max = zs_row[n_h - 1]
                    all_over = True
                    for _ti, _tu, tak_m, _bid in ivs:
                        if tak_m <= zr_v + 1.0e-6 or tak_m <= zs_max + 1.0e-6:
                            all_over = False
                            break
                    if all_over:
                        for t_in, t_ut, tak_m, bid in ivs:
                            in_hi = (zs_max + slope_max * t_in) - tak_m
                            ut_hi = (zs_max + slope_max * t_ut) - tak_m
                            cl_b = b_cluster_l[bid]
                            if cl_gem_cnt == 0:
                                cl_gem = cl_b
                                cl_gem_cnt = 1
                            elif cl_b != cl_gem:
                                cl_gem_cnt = 2
                            m_loc = in_hi if in_hi >= ut_hi else ut_hi
                            if math.isnan(min_m) or abs(m_loc) < abs(min_m):
                                min_m = m_loc
                        out_marg[p_idx] = min_m
                    else:
                        for t_in, t_ut, tak_m, bid in ivs:
                            in_lo = (zs_min + slope_min * t_in) - tak_m
                            in_hi = (zs_max + slope_max * t_in) - tak_m
                            ut_lo = (zs_min + slope_min * t_ut) - tak_m
                            ut_hi = (zs_max + slope_max * t_ut) - tak_m
                            if (in_lo < 0.0 <= in_hi) or (ut_lo < 0.0 <= ut_hi):
                                anvand_enkel = False
                                break
                            if in_hi < 0.0 or ut_hi < 0.0:
                                cl_b = b_cluster_l[bid]
                                if cl_gem_cnt == 0:
                                    cl_gem = cl_b
                                    cl_gem_cnt = 1
                                elif cl_b != cl_gem:
                                    cl_gem_cnt = 2
                            for cand_m in (in_lo, in_hi, ut_lo, ut_hi):
                                if math.isnan(min_m) or abs(cand_m) < abs(min_m):
                                    min_m = cand_m
                        if anvand_enkel:
                            out_marg[p_idx] = min_m

                if anvand_enkel:
                    x_t, z_t = bas_hull[0]
                    suf0 = suffix_len[0]
                    dubbel_top = False
                    if n_bh >= 3:
                        for i_e in range(0, n_bh - 2):
                            if bas_hull[i_e + 1][0] - bas_hull[i_e][0] > 0.5:
                                dubbel_top = True
                                break
                    cap_top_nom = tak_dubbel if dubbel_top else tak_enkel

                    if incl_sido and cl_gem_cnt == 1:
                        sido_v, sido_h, sido_marg_v = _sidodiffraktion_2d(
                            sub_sx_l[p_idx],
                            sub_sy_l[p_idx],
                            sub_rx_l[p_idx],
                            sub_ry_l[p_idx],
                            d_p,
                            cl_gem,
                            ctx,
                        )
                        if sido_marg_v is not None and (
                            math.isnan(out_marg[p_idx]) or sido_marg_v < abs(out_marg[p_idx])
                        ):
                            out_marg[p_idx] = sido_marg_v

                    enkel_p.append(p_idx)
                    enkel_xt.append(x_t)
                    enkel_zt.append(z_t)
                    enkel_suf0.append(suf0)
                    enkel_ctop.append(cap_top_nom)
                    if sido_v is not None:
                        enkel_s1_len.append(sido_v[0])
                        enkel_s1_cap.append(tak_dubbel if sido_v[1] >= 2 else tak_enkel)
                    else:
                        enkel_s1_len.append(-1.0)
                        enkel_s1_cap.append(0.0)
                    if sido_h is not None:
                        enkel_s2_len.append(sido_h[0])
                        enkel_s2_cap.append(tak_dubbel if sido_h[1] >= 2 else tak_enkel)
                    else:
                        enkel_s2_len.append(-1.0)
                        enkel_s2_cap.append(0.0)
                    continue

            for h_idx in range(n_h):
                zs_v = zs_row[h_idx]
                r1_v = r1_row[h_idx]
                slope = (zr_v - zs_v) / d_p

                cl_h = -1
                cl_h_cnt = 0
                for t_in, t_ut, tak_m, bid in ivs:
                    marg_in = (zs_v + slope * t_in) - tak_m
                    marg_ut = (zs_v + slope * t_ut) - tak_m
                    lok_marg = marg_in if abs(marg_in) <= abs(marg_ut) else marg_ut
                    if math.isnan(out_marg[p_idx]) or abs(lok_marg) < abs(out_marg[p_idx]):
                        out_marg[p_idx] = lok_marg
                    if marg_in < 0.0 or marg_ut < 0.0:
                        cl_b = b_cluster_l[bid]
                        if cl_h_cnt == 0:
                            cl_h = cl_b
                            cl_h_cnt = 1
                        elif cl_b != cl_h:
                            cl_h_cnt = 2

                skymd = False
                for px_v, pz_v in bas_hull[:-1]:
                    if pz_v > zs_v + slope * px_v + 1.0e-7:
                        skymd = True
                        break

                if not skymd:
                    senare_fri_p.append(p_idx)
                    senare_fri_h.append(h_idx)
                    continue

                # Hitta vänster tangent-start i bas_hull från (0.0, zs_v)
                k_start = 0
                while k_start + 1 < n_bh:
                    x2, y2 = bas_hull[k_start]
                    x3, y3 = bas_hull[k_start + 1]
                    if x2 * (y3 - zs_v) - (y2 - zs_v) * x3 >= -1.0e-12:
                        k_start += 1
                    else:
                        break
                x_t, z_t = bas_hull[k_start]
                l_top = math.hypot(x_t, z_t - zs_v) + suffix_len[k_start]
                delta_top = max(0.0, l_top - r1_v)
                # Mellanliggande kanter i hull = n_bh - k_start - 2
                n_mid_edges = (n_bh - k_start) - 2
                dubbel_top = n_mid_edges >= 1 and (
                    max(
                        (bas_hull[i + 1][0] - bas_hull[i][0] for i in range(k_start, n_bh - 2)),
                        default=0.0,
                    )
                    > 0.5
                )
                cap_top_nom = STANDARD_TAK_DUBBEL_DB if dubbel_top else STANDARD_TAK_ENKEL_DB

                ds1 = -1.0
                cs1 = 0.0
                ds2 = -1.0
                cs2 = 0.0
                if incl_sido and cl_h_cnt == 1:
                    if not sido_beraknad:
                        sido_v, sido_h, sido_marg_v = _sidodiffraktion_2d(
                            sub_sx_l[p_idx],
                            sub_sy_l[p_idx],
                            sub_rx_l[p_idx],
                            sub_ry_l[p_idx],
                            d_p,
                            cl_h,
                            ctx,
                        )
                        sido_beraknad = True
                        if sido_marg_v is not None and (
                            math.isnan(out_marg[p_idx]) or sido_marg_v < abs(out_marg[p_idx])
                        ):
                            out_marg[p_idx] = sido_marg_v

                    if sido_v is not None:
                        l_xy_s, n_corners = sido_v
                        ds1 = max(0.0, math.hypot(l_xy_s, zr_v - zs_v) - r1_v)
                        cs1 = STANDARD_TAK_DUBBEL_DB if n_corners >= 2 else STANDARD_TAK_ENKEL_DB
                    if sido_h is not None:
                        l_xy_s, n_corners = sido_h
                        ds2 = max(0.0, math.hypot(l_xy_s, zr_v - zs_v) - r1_v)
                        cs2 = STANDARD_TAK_DUBBEL_DB if n_corners >= 2 else STANDARD_TAK_ENKEL_DB

                scr_p.append(p_idx)
                scr_h.append(h_idx)
                scr_dtop.append(delta_top)
                scr_ctop.append(cap_top_nom)
                scr_ds1.append(ds1)
                scr_cs1.append(cs1)
                scr_ds2.append(ds2)
                scr_cs2.append(cs2)

        if enkel_p or scr_p:
            p_parts: list[NDArray[np.intp]] = []
            h_parts: list[NDArray[np.intp]] = []
            dtop_parts: list[Flyttal] = []
            ctop_parts: list[Flyttal] = []
            ds1_parts: list[Flyttal] = []
            cs1_parts: list[Flyttal] = []
            ds2_parts: list[Flyttal] = []
            cs2_parts: list[Flyttal] = []

            if enkel_p:
                ep_a = np.asarray(enkel_p, dtype=np.intp)
                zs_e = zs_3d[ep_a]  # (E, n_h)
                zr_e = zr_3d[ep_a]  # (E, 1)
                r1_e = r1_3d[ep_a]  # (E, n_h)
                xt_e = np.asarray(enkel_xt, dtype=np.float64)[:, None]
                zt_e = np.asarray(enkel_zt, dtype=np.float64)[:, None]
                suf_e = np.asarray(enkel_suf0, dtype=np.float64)[:, None]
                dt_e = np.maximum(0.0, np.hypot(xt_e, zt_e - zs_e) + suf_e - r1_e)
                ct_e = np.broadcast_to(
                    np.asarray(enkel_ctop, dtype=np.float64)[:, None], (ep_a.size, n_h)
                )
                s1_a = np.asarray(enkel_s1_len, dtype=np.float64)[:, None]
                ds1_e = np.where(
                    s1_a >= 0.0, np.maximum(0.0, np.hypot(s1_a, zr_e - zs_e) - r1_e), -1.0
                )
                cs1_e = np.broadcast_to(
                    np.asarray(enkel_s1_cap, dtype=np.float64)[:, None], (ep_a.size, n_h)
                )
                s2_a = np.asarray(enkel_s2_len, dtype=np.float64)[:, None]
                ds2_e = np.where(
                    s2_a >= 0.0, np.maximum(0.0, np.hypot(s2_a, zr_e - zs_e) - r1_e), -1.0
                )
                cs2_e = np.broadcast_to(
                    np.asarray(enkel_s2_cap, dtype=np.float64)[:, None], (ep_a.size, n_h)
                )

                p_parts.append(np.repeat(ep_a, n_h))
                h_parts.append(np.tile(np.arange(n_h, dtype=np.intp), ep_a.size))
                dtop_parts.append(dt_e.ravel())
                ctop_parts.append(ct_e.ravel())
                ds1_parts.append(ds1_e.ravel())
                cs1_parts.append(cs1_e.ravel())
                ds2_parts.append(ds2_e.ravel())
                cs2_parts.append(cs2_e.ravel())

            if scr_p:
                p_parts.append(np.asarray(scr_p, dtype=np.intp))
                h_parts.append(np.asarray(scr_h, dtype=np.intp))
                dtop_parts.append(np.asarray(scr_dtop, dtype=np.float64))
                ctop_parts.append(np.asarray(scr_ctop, dtype=np.float64))
                ds1_parts.append(np.asarray(scr_ds1, dtype=np.float64))
                cs1_parts.append(np.asarray(scr_cs1, dtype=np.float64))
                ds2_parts.append(np.asarray(scr_ds2, dtype=np.float64))
                cs2_parts.append(np.asarray(scr_cs2, dtype=np.float64))

            p_arr = np.concatenate(p_parts)
            h_arr = np.concatenate(h_parts)
            dtop_a = np.concatenate(dtop_parts)[:, None]
            ctop_a = np.concatenate(ctop_parts)[:, None]
            ds1_a = np.concatenate(ds1_parts)
            cs1_full = np.concatenate(cs1_parts)
            ds2_a = np.concatenate(ds2_parts)
            cs2_full = np.concatenate(cs2_parts)

            def _ka_t_vec(delta_col: Flyttal, cap_col: Flyttal) -> Flyttal:
                x = np.sqrt(4.0 * math.pi * np.maximum(delta_col, 0.0) / lam3[None, :])
                att = np.where(
                    x < 1.0e-8,
                    5.0,
                    5.0 + 20.0 * np.log10(np.maximum(x, 1.0e-8) / np.tanh(np.maximum(x, 1.0e-8))),
                )
                return np.power(10.0, -np.minimum(att, cap_col) / 10.0)

            td_top_nom = _ka_t_vec(dtop_a, ctop_a)
            td_nom = td_top_nom.copy()
            td_min = _ka_t_vec(dtop_a, np.full_like(ctop_a, STANDARD_TAK_LMIN_DB))
            td_max = _ka_t_vec(dtop_a, np.full_like(ctop_a, STANDARD_TAK_LMAX_DB))

            m_s1 = ds1_a >= 0.0
            if bool(np.any(m_s1)):
                ds1_c = ds1_a[m_s1, None]
                cs1_c = cs1_full[m_s1, None]
                td_nom[m_s1] += _ka_t_vec(ds1_c, cs1_c)
                td_min[m_s1] += _ka_t_vec(ds1_c, np.full_like(cs1_c, STANDARD_TAK_LMIN_DB))
                td_max[m_s1] += _ka_t_vec(ds1_c, np.full_like(cs1_c, STANDARD_TAK_LMAX_DB))

            m_s2 = ds2_a >= 0.0
            if bool(np.any(m_s2)):
                ds2_c = ds2_a[m_s2, None]
                cs2_c = cs2_full[m_s2, None]
                td_nom[m_s2] += _ka_t_vec(ds2_c, cs2_c)
                td_min[m_s2] += _ka_t_vec(ds2_c, np.full_like(cs2_c, STANDARD_TAK_LMIN_DB))
                td_max[m_s2] += _ka_t_vec(ds2_c, np.full_like(cs2_c, STANDARD_TAK_LMAX_DB))

            np.minimum(td_nom, 1.0, out=td_nom)
            np.minimum(td_min, 1.0, out=td_min)
            np.minimum(td_max, 1.0, out=td_max)

            rep_mask = h_arr == (1 if n_h > 1 else 0)
            if bool(np.any(rep_mask)):
                mean_t = np.mean(td_top_nom[rep_mask], axis=1)
                out_damp[p_arr[rep_mask]] = np.maximum(
                    0.0, -10.0 * np.log10(np.maximum(mean_t, 1.0e-12))
                )

            if params.inkludera_markeffekt:
                gf_sn = (2.0 - g_calc[p_arr])[:, None]
                gf_sm = (2.0 - g_for_min[p_arr])[:, None]
                gf_sx = 2.0
            else:
                gf_sn = np.ones((p_arr.size, 1), dtype=np.float64)
                gf_sm = gf_sn
                gf_sx = 1.0

            r_eff = r1_3d[p_arr, h_arr][:, None] + dtop_a
            air_s = np.power(10.0, -alpha3[None, :] * r_eff / 10.0)
            base_s = spread[p_arr, h_arr][:, None] * air_s
            mv_s = medvind_fakt[p_arr][:, None]

            kanda_s = ~np.isnan(g_nom[p_arr])
            nom_vals = np.where(kanda_s[:, None], base_s * td_nom * gf_sn, np.nan)
            out_nom[p_arr, h_arr] = nom_vals
            out_min[p_arr, h_arr] = base_s * td_min * gf_sm
            out_max[p_arr, h_arr] = base_s * td_max * gf_sx * mv_s

        if senare_fri_p:
            sp_arr = np.asarray(senare_fri_p, dtype=np.intp)
            sh_arr = np.asarray(senare_fri_h, dtype=np.intp)
            unika_p, inv_p = np.unique(sp_arr, return_inverse=True)
            gf_nom_s, gf_min_s, gf_max_s = _fri_markfaktorer(unika_p)
            r1_f = r1_3d[sp_arr, sh_arr][:, None]
            air_f = np.power(10.0, -alpha3[None, :] * r1_f / 10.0)
            base_f = spread[sp_arr, sh_arr][:, None] * air_f
            kanda_f = ~np.isnan(g_nom[sp_arr])
            out_nom[sp_arr, sh_arr] = np.where(
                kanda_f[:, None], base_f * gf_nom_s[inv_p, sh_arr], np.nan
            )
            out_min[sp_arr, sh_arr] = base_f * gf_min_s[inv_p, sh_arr]
            out_max[sp_arr, sh_arr] = (
                base_f * gf_max_s[inv_p, sh_arr] * medvind_fakt[sp_arr][:, None]
            )

        return out_nom, out_min, out_max, d_xy, g_nom, out_damp, ray_okant, out_marg

    # Punkt-till-segment-avstånd för adaptiv vägsegmentering (<= min(25 m, 0.5 R))
    seg_dx = seg_b_e - seg_a_e
    seg_dy = seg_b_n - seg_a_n
    seg_l2 = np.maximum(seg_dx * seg_dx + seg_dy * seg_dy, 1.0e-12)

    for r0 in range(0, n_r, _CHUNK_MOTTAGARE):
        r1 = min(n_r, r0 + _CHUNK_MOTTAGARE)
        rc = r1 - r0
        re_c = re[r0:r1]
        rn_c = rn[r0:r1]
        rm_c = r_mark_z[r0:r1]
        rh_c = rh_over_mark[r0:r1]

        # Par inom maxradie (och par_mask om angiven)
        rx_mat = np.repeat(re_c, n_s)
        ry_mat = np.repeat(rn_c, n_s)
        rz_mark_mat = np.repeat(rm_c, n_s)
        rh_mat = np.repeat(rh_c, n_s)
        sx_mat = np.tile(se, rc)
        sy_mat = np.tile(sn, rc)
        sz_mark_mat = np.tile(s_mark_z, rc)
        s_idx_mat = np.tile(np.arange(n_s, dtype=np.int64), rc)
        r_idx_mat = np.repeat(np.arange(r0, r1, dtype=np.int64), n_s)
        par_global = r_idx_mat * n_s + s_idx_mat

        d_mid = np.hypot(rx_mat - sx_mat, ry_mat - sy_mat)
        # Minsta avstånd till segmentet för adaptiv segmenteringskontroll
        t_proj = np.clip(
            ((rx_mat - seg_a_e[s_idx_mat]) * seg_dx[s_idx_mat]
             + (ry_mat - seg_a_n[s_idx_mat]) * seg_dy[s_idx_mat])
            / seg_l2[s_idx_mat],
            0.0,
            1.0,
        )
        cx = seg_a_e[s_idx_mat] + t_proj * seg_dx[s_idx_mat]
        cy = seg_a_n[s_idx_mat] + t_proj * seg_dy[s_idx_mat]
        d_seg_min = np.hypot(rx_mat - cx, ry_mat - cy)

        aktiv = d_seg_min <= params.maxradie_m
        if par_mask is not None:
            aktiv &= par_mask[par_global]
        if not bool(np.any(aktiv)):
            continue

        a_idx = np.flatnonzero(aktiv)
        avst_ut[par_global[a_idx]] = np.maximum(d_mid[a_idx], _MIN_AVSTAND_M)

        # Dela upp i par med tillräckligt avstånd (m = 1) vs närfälts-adaptiva par (L > 0.5 R)
        l_par = seg_langd[s_idx_mat[a_idx]]
        r_eff = np.maximum(d_seg_min[a_idx], 0.5)
        behov_delning = l_par > 0.5 * r_eff
        enkel_idx = a_idx[~behov_delning]
        delad_idx = a_idx[behov_delning]

        if enkel_idx.size > 0:
            p_nom, p_min, p_max, p_d, p_g, p_damp, p_ok, p_marg = _utvardera_stralsats(
                sx_mat[enkel_idx],
                sy_mat[enkel_idx],
                sz_mark_mat[enkel_idx],
                rx_mat[enkel_idx],
                ry_mat[enkel_idx],
                rz_mark_mat[enkel_idx],
                rh_mat[enkel_idx],
            )
            pg_idx = par_global[enkel_idx]
            t_nom[pg_idx] = p_nom
            t_min[pg_idx] = p_min
            t_max[pg_idx] = p_max
            g_ut[pg_idx] = p_g
            damp_ut[pg_idx] = p_damp
            okant_ut[pg_idx] = p_ok
            marg_ut[pg_idx] = p_marg

        if delad_idx.size > 0:
            sub_sx_l: list[float] = []
            sub_sy_l: list[float] = []
            sub_rx_l: list[float] = []
            sub_ry_l: list[float] = []
            sub_rzm_l: list[float] = []
            sub_rh_l: list[float] = []
            sub_parent: list[int] = []
            sub_counts: list[int] = []

            for di in delad_idx.tolist():
                si = int(s_idx_mat[di])
                ri_g = int(r_idx_mat[di])
                pg_i = int(par_global[di])
                r_nara = max(float(d_seg_min[di]), 1.0)
                m_sub = min(16, max(2, math.ceil(float(seg_langd[si]) / (0.5 * r_nara))))
                ae_s, an_s = float(seg_a_e[si]), float(seg_a_n[si])
                be_s, bn_s = float(seg_b_e[si]), float(seg_b_n[si])
                for j in range(m_sub):
                    f_m = (j + 0.5) / m_sub
                    sub_sx_l.append(ae_s + (be_s - ae_s) * f_m)
                    sub_sy_l.append(an_s + (bn_s - an_s) * f_m)
                    sub_rx_l.append(float(re[ri_g]))
                    sub_ry_l.append(float(rn[ri_g]))
                    sub_rzm_l.append(float(r_mark_z[ri_g]))
                    sub_rh_l.append(float(rh_over_mark[ri_g]))
                    sub_parent.append(pg_i)
                    sub_counts.append(m_sub)

            sub_sx_a = np.asarray(sub_sx_l, dtype=np.float64)
            sub_sy_a = np.asarray(sub_sy_l, dtype=np.float64)
            sub_szm_a = scen.markhojd_m(sub_sx_a, sub_sy_a)
            p_nom, p_min, p_max, _pd, p_g, p_damp, p_ok, p_marg = _utvardera_stralsats(
                sub_sx_a,
                sub_sy_a,
                sub_szm_a,
                np.asarray(sub_rx_l, dtype=np.float64),
                np.asarray(sub_ry_l, dtype=np.float64),
                np.asarray(sub_rzm_l, dtype=np.float64),
                np.asarray(sub_rh_l, dtype=np.float64),
            )
            # Medelvärde av subsegmenten per (r, s)-par
            g_acc: dict[int, list[float]] = {}
            d_acc: dict[int, list[float]] = {}
            m_acc: dict[int, list[float]] = {}
            for k_i, (pg_i, m_sub) in enumerate(zip(sub_parent, sub_counts, strict=True)):
                w_sub = 1.0 / float(m_sub)
                if not bool(np.any(np.isnan(p_nom[k_i]))):
                    t_nom[pg_i] += w_sub * p_nom[k_i]
                else:
                    t_nom[pg_i] = np.nan
                t_min[pg_i] += w_sub * p_min[k_i]
                t_max[pg_i] += w_sub * p_max[k_i]
                okant_ut[pg_i] = bool(okant_ut[pg_i] or p_ok[k_i])
                if not math.isnan(float(p_g[k_i])):
                    g_acc.setdefault(pg_i, []).append(float(p_g[k_i]))
                d_acc.setdefault(pg_i, []).append(float(p_damp[k_i]))
                if not math.isnan(float(p_marg[k_i])):
                    m_acc.setdefault(pg_i, []).append(float(p_marg[k_i]))

            for pg_i, vals in g_acc.items():
                g_ut[pg_i] = float(np.mean(vals))
            for pg_i, vals in d_acc.items():
                damp_ut[pg_i] = float(np.mean(vals))
            for pg_i, vals in m_acc.items():
                marg_ut[pg_i] = min(vals, key=abs)

        # 1:a ordningens speglande fasadreflex inom 50 m (inkoherent, 1.0 dB förlust)
        if params.inkludera_reflexer and ctx.vagg_mitt_tree is not None and ctx.wae.size > 0:
            sokradie = params.reflex_max_avstand_m + 0.5 * ctx.max_vagg_langd_m + 1.0e-6
            kand_rl: list[NDArray[np.intp]] = []
            kand_si: list[NDArray[np.intp]] = []
            kand_vi: list[NDArray[np.intp]] = []
            kand_pe: list[Flyttal] = []
            kand_pn: list[Flyttal] = []

            for rl in range(rc):
                r_idx_g = r0 + rl
                if par_mask is not None and not bool(
                    np.any(par_mask[r_idx_g * n_s : (r_idx_g + 1) * n_s])
                ):
                    continue
                vc_list = ctx.vagg_mitt_tree.query_ball_point(
                    (float(re_c[rl]), float(rn_c[rl])), r=sokradie
                )
                if not vc_list:
                    continue
                vc = np.asarray(vc_list, dtype=np.intp)
                ae_c, an_c = ctx.wae[vc], ctx.wan[vc]
                ne_c, nn_c = ctx.w_ne[vc], ctx.w_nn[vc]
                de_c = ctx.wdx[vc] / ctx.w_langd[vc]
                dn_c = ctx.wdy[vc] / ctx.w_langd[vc]
                l_c = ctx.w_langd[vc]
                avst_r_c = (re_c[rl] - ae_c) * ne_c + (rn_c[rl] - an_c) * nn_c
                langs_r = np.clip((re_c[rl] - ae_c) * de_c + (rn_c[rl] - an_c) * dn_c, 0.0, l_c)
                till_vagg = np.hypot(
                    ae_c + langs_r * de_c - re_c[rl], an_c + langs_r * dn_c - rn_c[rl]
                )
                mojlig = (avst_r_c > _SIDOTOLERANS_M) & (
                    till_vagg <= params.reflex_max_avstand_m
                )
                if not params.egen_fasad_reflex and r_bid[r_idx_g] is not None:
                    egen_bi = scen.byggnadsindex.get(str(r_bid[r_idx_g]), -1)
                    if egen_bi >= 0:
                        mojlig &= ctx.w_bid[vc] != egen_bi
                v_sel = np.flatnonzero(mojlig)
                if v_sel.size == 0:
                    continue
                vi = vc[v_sel]
                ae_v, an_v = ctx.wae[vi, None], ctx.wan[vi, None]
                ne_v, nn_v = ctx.w_ne[vi, None], ctx.w_nn[vi, None]
                d_r_v = avst_r_c[v_sel, None]
                spegel_e = re_c[rl] - 2.0 * d_r_v * ne_v
                spegel_n = rn_c[rl] - 2.0 * d_r_v * nn_v
                d_s = (se[None, :] - ae_v) * ne_v + (sn[None, :] - an_v) * nn_v
                utsida = d_s > _SIDOTOLERANS_M
                andel = np.where(utsida, d_s, 1.0) / (np.where(utsida, d_s, 1.0) + d_r_v)
                pe_v = se[None, :] + (spegel_e - se[None, :]) * andel
                pn_v = sn[None, :] + (spegel_n - sn[None, :]) * andel
                langs = (pe_v - ae_v) * (ctx.wdx[vi, None] / ctx.w_langd[vi, None]) + (
                    pn_v - an_v
                ) * (ctx.wdy[vi, None] / ctx.w_langd[vi, None])
                banlangd = np.hypot(spegel_e - se[None, :], spegel_n - sn[None, :])
                rz_abs = float(rm_c[rl] + rh_c[rl])
                sz_rep = s_mark_z[None, :] + (hs_arr[1] if n_h > 1 else hs_arr[0])
                stralhojd = sz_rep + andel * (rz_abs - sz_rep)
                godk = (
                    utsida
                    & (langs >= 0.0)
                    & (langs <= ctx.w_langd[vi, None])
                    & (banlangd <= params.maxradie_m)
                    & (ctx.w_tak[vi, None] > stralhojd)
                )
                if par_mask is not None:
                    godk &= par_mask[r_idx_g * n_s : (r_idx_g + 1) * n_s][None, :]
                v_lok, s_lok = np.nonzero(godk)
                if v_lok.size == 0:
                    continue
                kand_rl.append(np.full(v_lok.size, rl, dtype=np.intp))
                kand_si.append(s_lok)
                kand_vi.append(vi[v_lok])
                kand_pe.append(pe_v[v_lok, s_lok])
                kand_pn.append(pn_v[v_lok, s_lok])

            if kand_rl:
                all_rl = np.concatenate(kand_rl)
                all_si = np.concatenate(kand_si)
                all_vi = np.concatenate(kand_vi)
                all_pe = np.concatenate(kand_pe)
                all_pn = np.concatenate(kand_pn)

                chk_e = all_pe + _FASADMARGINAL_M * ctx.w_ne[all_vi]
                chk_n = all_pn + _FASADMARGINAL_M * ctx.w_nn[all_vi]
                if ctx.b_bounds.shape[0] > 0:
                    bb = ctx.b_bounds
                    b_hits = (
                        (chk_e[:, None] >= bb[None, :, 0])
                        & (chk_e[:, None] <= bb[None, :, 2])
                        & (chk_n[:, None] >= bb[None, :, 1])
                        & (chk_n[:, None] <= bb[None, :, 3])
                    )
                    i_bygg = np.zeros(chk_e.shape[0], dtype=np.bool_)
                    if bool(np.any(b_hits)):
                        polys = scen.polygoner
                        for bi_hit in np.flatnonzero(np.any(b_hits, axis=0)).tolist():
                            pm = b_hits[:, bi_hit]
                            i_bygg[pm] |= shapely.contains_xy(
                                polys[bi_hit], chk_e[pm], chk_n[pm]
                            )
                    fri_all = ~i_bygg
                else:
                    fri_all = np.ones(chk_e.shape[0], dtype=np.bool_)
                if bool(np.any(fri_all)):
                    all_rl = all_rl[fri_all]
                    all_si = all_si[fri_all]
                    all_vi = all_vi[fri_all]
                    all_pe = all_pe[fri_all]
                    all_pn = all_pn[fri_all]

                    iv_leg1, _ = _skarm_intervall_for_stralar(
                        se[all_si], sn[all_si], all_pe, all_pn, ctx
                    )
                    d1_all = np.hypot(all_pe - se[all_si], all_pn - sn[all_si])
                    d2_all = np.hypot(re_c[all_rl] - all_pe, rn_c[all_rl] - all_pn)
                    h_rep = hs_arr[1] if n_h > 1 else hs_arr[0]

                    leg1_ok_idx: list[int] = []
                    for refl_i in range(int(all_si.shape[0])):
                        ivs1 = iv_leg1[refl_i]
                        if ivs1:
                            si_r = int(all_si[refl_i])
                            rl_i = int(all_rl[refl_i])
                            sz_0 = float(s_mark_z[si_r] + h_rep)
                            rz_0 = float(rm_c[rl_i] + rh_c[rl_i])
                            dtot = max(float(d1_all[refl_i] + d2_all[refl_i]), _MIN_AVSTAND_M)
                            slope_r = (rz_0 - sz_0) / dtot
                            block_refl = False
                            for tin, tut, tak_m, _bid_iv in ivs1:
                                if tak_m > sz_0 + slope_r * (0.5 * (tin + tut)):
                                    block_refl = True
                                    break
                            if block_refl:
                                continue
                        leg1_ok_idx.append(refl_i)

                    gilt_idx: list[int] = []
                    if leg1_ok_idx:
                        l1_arr = np.asarray(leg1_ok_idx, dtype=np.intp)
                        iv_leg2, _ = _skarm_intervall_for_stralar(
                            all_pe[l1_arr],
                            all_pn[l1_arr],
                            re_c[all_rl[l1_arr]],
                            rn_c[all_rl[l1_arr]],
                            ctx,
                        )
                        for pos_i, refl_i in enumerate(leg1_ok_idx):
                            ivs2 = iv_leg2[pos_i]
                            if ivs2:
                                si_r = int(all_si[refl_i])
                                rl_i = int(all_rl[refl_i])
                                sz_0 = float(s_mark_z[si_r] + h_rep)
                                rz_0 = float(rm_c[rl_i] + rh_c[rl_i])
                                d1 = float(d1_all[refl_i])
                                dtot = max(d1 + float(d2_all[refl_i]), _MIN_AVSTAND_M)
                                slope_r = (rz_0 - sz_0) / dtot
                                block_refl = False
                                for tin, tut, tak_m, _bid_iv in ivs2:
                                    if tak_m > sz_0 + slope_r * (d1 + 0.5 * (tin + tut)):
                                        block_refl = True
                                        break
                                if block_refl:
                                    continue
                            gilt_idx.append(refl_i)

                    if gilt_idx:
                        gsel = np.asarray(gilt_idx, dtype=np.intp)
                        rs_arr = all_si[gsel]
                        rl_arr = all_rl[gsel]
                        rv_arr = all_vi[gsel]
                        dr_arr = np.maximum(d1_all[gsel] + d2_all[gsel], _MIN_AVSTAND_M)
                        pg_arr = (r0 + rl_arr) * n_s + rs_arr
                        rz_arr = (rm_c[rl_arr] + rh_c[rl_arr])[:, None]
                        loss_arr = np.power(10.0, -ctx.w_reflloss[rv_arr] / 10.0)[:, None, None]
                        r_refl = np.maximum(
                            np.hypot(
                                dr_arr[:, None],
                                rz_arr - (s_mark_z[rs_arr, None] + hs_arr[None, :]),
                            ),
                            _MIN_AVSTAND_M,
                        )
                        air_r = np.power(10.0, -alpha3[None, None, :] * r_refl[:, :, None] / 10.0)
                        spread_r = (1.0 / (4.0 * math.pi * r_refl * r_refl))[:, :, None]
                        if params.inkludera_markeffekt:
                            g_vals_r = np.where(np.isnan(g_ut[pg_arr]), 0.0, g_ut[pg_arr])
                            hr_arr = np.maximum(rh_c[rl_arr], 0.01)[:, None]
                            gf_r_nom = _markfaktor_fri(
                                dr_arr[:, None],
                                np.maximum(hs_arr[None, :], 0.01),
                                hr_arr,
                                _g_till_sigma(g_vals_r)[:, None],
                                c0,
                            )
                            gf_r_hard = _markfaktor_fri(
                                dr_arr[:, None],
                                np.maximum(hs_arr[None, :], 0.01),
                                hr_arr,
                                np.full((dr_arr.size, 1), 20_000.0),
                                c0,
                            )
                            gf_r_max = np.maximum(gf_r_nom, gf_r_hard)
                            gf_r_min = gf_r_nom.copy()
                            ok_mask = okant_ut[pg_arr]
                            if bool(np.any(ok_mask)):
                                gf_r_soft = _markfaktor_fri(
                                    dr_arr[ok_mask, None],
                                    np.maximum(hs_arr[None, :], 0.01),
                                    hr_arr[ok_mask],
                                    np.full((int(np.count_nonzero(ok_mask)), 1), 200.0),
                                    c0,
                                )
                                gf_r_min[ok_mask] = np.minimum(gf_r_nom[ok_mask], gf_r_soft)
                        else:
                            gf_r_nom = np.ones((dr_arr.size, n_h, 3), dtype=np.float64)
                            gf_r_max = gf_r_nom
                            gf_r_min = gf_r_nom

                        mv_r = np.where(
                            dr_arr > STANDARD_MEDVIND_AVSTAND_M,
                            10.0 ** (STANDARD_MEDVIND_TILLAGG_DB / 10.0),
                            1.0,
                        )[:, None, None]
                        refl_nom_b = loss_arr * spread_r * air_r * gf_r_nom
                        refl_min_b = loss_arr * spread_r * air_r * gf_r_min
                        refl_max_b = loss_arr * spread_r * air_r * gf_r_max * mv_r

                        for idx_r_b, pg_r in enumerate(pg_arr.tolist()):
                            if not bool(np.any(np.isnan(t_nom[pg_r]))):
                                t_nom[pg_r] += refl_nom_b[idx_r_b]
                            t_min[pg_r] += refl_min_b[idx_r_b]
                            t_max[pg_r] += refl_max_b[idx_r_b]

    return _StralFysik(t_nom, t_min, t_max, avst_ut, g_ut, damp_ut, marg_ut, okant_ut)


@dataclass(frozen=True)
class _VagBasSegment:
    """Basvägsegment (``<= max_segment_langd_m``) kopplat till ett källvag_id."""

    seg_index: int
    vag_id: str
    korfalt: int
    a_e_m: float
    a_n_m: float
    b_e_m: float
    b_n_m: float
    mitt_e_m: float
    mitt_n_m: float
    langd_m: float


@dataclass(eq=False)
class OverforingsOperator:
    """Linjär 3-bands överföringsoperator ``T_{s, h -> r, b}`` med SHA-256-identitet.

    Stöder snabb omvärdering vid trafikändring och lokal omräkning vid förslagspatch.
    """

    geometri_hash: str
    parametrar: SkissAkustikParametrar
    mottagare: tuple[Mottagare, ...]
    segment: tuple[_VagBasSegment, ...]
    t_nom: NDArray[np.float64] | NDArray[np.float32]  # (n_r, n_s, n_h, 3)
    t_min: NDArray[np.float64] | NDArray[np.float32]
    t_max: NDArray[np.float64] | NDArray[np.float32]
    par_avstand_m: NDArray[np.float32]  # (n_r, n_s)
    par_g: NDArray[np.float32]  # (n_r, n_s)
    par_skarmdampning_db: NDArray[np.float32]  # (n_r, n_s)
    par_los_marginal_m: NDArray[np.float32]  # (n_r, n_s)
    par_okant_mark: NDArray[np.bool_]  # (n_r, n_s)
    mottagare_omslutande_riktningar: NDArray[np.int32]  # (n_r,)
    mottagare_cell_okant: NDArray[np.bool_]  # (n_r,)
    lagring_dtype: str

    @property
    def minnesforbrukning_bytes(self) -> int:
        return int(
            self.t_nom.nbytes
            + self.t_min.nbytes
            + self.t_max.nbytes
            + self.par_avstand_m.nbytes
            + self.par_g.nbytes
            + self.par_skarmdampning_db.nbytes
            + self.par_los_marginal_m.nbytes
            + self.par_okant_mark.nbytes
            + self.mottagare_omslutande_riktningar.nbytes
            + self.mottagare_cell_okant.nbytes
        )

    def utvardera(
        self,
        w_shb: Flyttal,
    ) -> tuple[Flyttal, Flyttal, Flyttal, Flyttal]:
        """Utvärderar ``p²(r) = Σ_{s,h,b} W_{s,h,b} · T_{s,h->r,b}`` strömmande per block.

        Returnerar ``(laeq_dba, lmin_dba, lmax_dba, energi_per_r_och_s)``.
        """
        n_r = len(self.mottagare)
        n_s = len(self.segment)
        n_h = len(self.parametrar.delkallhojder_m)
        w = np.asarray(w_shb, dtype=np.float64)
        if w.shape != (n_s, n_h, 3):
            raise BullerSkissFel(
                f"Emissionsmatris w_shb ska ha form {(n_s, n_h, 3)}, fick {w.shape}."
            )

        e_nom = np.zeros(n_r, dtype=np.float64)
        e_min = np.zeros(n_r, dtype=np.float64)
        e_max = np.zeros(n_r, dtype=np.float64)
        e_rs = np.zeros((n_r, n_s), dtype=np.float64)

        for r0 in range(0, n_r, _CHUNK_MOTTAGARE):
            r1 = min(n_r, r0 + _CHUNK_MOTTAGARE)
            tn = np.asarray(self.t_nom[r0:r1], dtype=np.float64)
            tlo = np.asarray(self.t_min[r0:r1], dtype=np.float64)
            thi = np.asarray(self.t_max[r0:r1], dtype=np.float64)

            # Kontraktion per (r, s) över (h, b) -> e_rs blockvis
            e_rs_blk = np.einsum("rshb,shb->rs", tn, w)
            e_rs[r0:r1] = e_rs_blk
            e_nom[r0:r1] = np.sum(e_rs_blk, axis=1)
            e_min[r0:r1] = np.einsum("rshb,shb->r", tlo, w)
            e_max[r0:r1] = np.einsum("rshb,shb->r", thi, w)

        with np.errstate(divide="ignore", invalid="ignore"):
            laeq = np.where(
                np.isnan(e_nom),
                np.nan,
                np.where(e_nom > 0.0, 10.0 * np.log10(e_nom), -np.inf),
            )
            lmin = np.where(e_min > 0.0, 10.0 * np.log10(e_min), -np.inf)
            lmax = np.where(e_max > 0.0, 10.0 * np.log10(e_max), -np.inf)

        # Säkerställ monotonitet L_min <= L_skiss <= L_max (skydd mot flyttalsavrundning)
        valid = np.isfinite(laeq) & np.isfinite(lmin) & np.isfinite(lmax)
        lmin = np.where(valid, np.minimum(lmin, laeq), lmin)
        lmax = np.where(valid, np.maximum(lmax, laeq), lmax)
        return laeq, lmin, lmax, e_rs

    def uppdatera_lokalt(
        self,
        ny_scen: Bullerscen,
        patch_bbox_3011: tuple[float, float, float, float],
        *,
        marginal_m: float | None = None,
    ) -> OverforingsOperator:
        """Räknar endast om ``(r, s)``-par vars strål- eller reflexzon skär ``patch_bbox_3011``.

        Ger exakt samma resultat som full omberäkning på ``ny_scen``, utan att röra
        opåverkade strålar.
        """
        px0, py0, px1, py1 = (float(v) for v in patch_bbox_3011)
        marg = float(
            self.parametrar.reflex_max_avstand_m if marginal_m is None else marginal_m
        )
        bx0, by0, bx1, by1 = px0 - marg, py0 - marg, px1 + marg, py1 + marg

        n_r = len(self.mottagare)
        n_s = len(self.segment)
        re = np.asarray([m.e_m for m in self.mottagare], dtype=np.float64)
        rn = np.asarray([m.n_m for m in self.mottagare], dtype=np.float64)
        rh = np.asarray([m.hojd_over_mark_m for m in self.mottagare], dtype=np.float64)
        r_bid = [m.byggnad_id for m in self.mottagare]
        se = np.asarray([s.mitt_e_m for s in self.segment], dtype=np.float64)
        sn = np.asarray([s.mitt_n_m for s in self.segment], dtype=np.float64)
        sae = np.asarray([s.a_e_m for s in self.segment], dtype=np.float64)
        san = np.asarray([s.a_n_m for s in self.segment], dtype=np.float64)
        sbe = np.asarray([s.b_e_m for s in self.segment], dtype=np.float64)
        sbn = np.asarray([s.b_n_m for s in self.segment], dtype=np.float64)
        sl = np.asarray([s.langd_m for s in self.segment], dtype=np.float64)

        # Vektoriserad stråle-mot-box-kontroll för alla (r, s)
        dx = re[:, None] - se[None, :]
        dy = rn[:, None] - sn[None, :]
        rxmin = np.minimum(re[:, None], se[None, :])
        rxmax = np.maximum(re[:, None], se[None, :])
        rymin = np.minimum(rn[:, None], sn[None, :])
        rymax = np.maximum(rn[:, None], sn[None, :])
        r_in_patch = (re >= bx0) & (re <= bx1) & (rn >= by0) & (rn <= by1)
        s_in_patch = (se >= bx0) & (se <= bx1) & (sn >= by0) & (sn <= by1)
        bbox_hit = (rxmax >= bx0) & (rxmin <= bx1) & (rymax >= by0) & (rymin <= by1)

        c00 = (bx0 - se[None, :]) * dy - (by0 - sn[None, :]) * dx
        c10 = (bx1 - se[None, :]) * dy - (by0 - sn[None, :]) * dx
        c01 = (bx0 - se[None, :]) * dy - (by1 - sn[None, :]) * dx
        c11 = (bx1 - se[None, :]) * dy - (by1 - sn[None, :]) * dx
        line_hit = ~(
            ((c00 > 0.0) & (c10 > 0.0) & (c01 > 0.0) & (c11 > 0.0))
            | ((c00 < 0.0) & (c10 < 0.0) & (c01 < 0.0) & (c11 < 0.0))
        )
        par_paverkad = (r_in_patch[:, None] | s_in_patch[None, :] | (bbox_hit & line_hit))

        ny_hash = _berakna_geometri_hash(ny_scen, self.mottagare, self.segment, self.parametrar)
        ctx = _bygg_geometrikontext(ny_scen)

        # 2a: Spegelreflexbanor s -> P -> r som korsar patch_bbox_3011 även utanför direktstrålen
        if (
            self.parametrar.inkludera_reflexer
            and ctx.vagg_mitt_tree is not None
            and ctx.wae.size > 0
        ):
            rpx0, rpy0, rpx1, rpy1 = px0 - 1.0e-6, py0 - 1.0e-6, px1 + 1.0e-6, py1 + 1.0e-6
            sokradie = self.parametrar.reflex_max_avstand_m + 0.5 * ctx.max_vagg_langd_m + 1.0e-6
            dh_p = self.parametrar.delkallhojder_m
            h_rep_p = dh_p[1] if len(dh_p) > 1 else dh_p[0]
            r_mark_p = ny_scen.markhojd_m(re, rn)
            s_mark_p = ny_scen.markhojd_m(se, sn)

            def _seg_hits_patch(
                ax: Flyttal, ay: Flyttal, bx: Flyttal, by: Flyttal
            ) -> NDArray[np.bool_]:
                s_dx = bx - ax
                s_dy = by - ay
                bb = (
                    (np.maximum(ax, bx) >= rpx0)
                    & (np.minimum(ax, bx) <= rpx1)
                    & (np.maximum(ay, by) >= rpy0)
                    & (np.minimum(ay, by) <= rpy1)
                )
                sc00 = (rpx0 - ax) * s_dy - (rpy0 - ay) * s_dx
                sc10 = (rpx1 - ax) * s_dy - (rpy0 - ay) * s_dx
                sc01 = (rpx0 - ax) * s_dy - (rpy1 - ay) * s_dx
                sc11 = (rpx1 - ax) * s_dy - (rpy1 - ay) * s_dx
                lh = ~(
                    ((sc00 > 0.0) & (sc10 > 0.0) & (sc01 > 0.0) & (sc11 > 0.0))
                    | ((sc00 < 0.0) & (sc10 < 0.0) & (sc01 < 0.0) & (sc11 < 0.0))
                )
                return bb & lh

            for ri in range(n_r):
                if r_in_patch[ri]:
                    continue
                vc_list = ctx.vagg_mitt_tree.query_ball_point(
                    (float(re[ri]), float(rn[ri])), r=sokradie
                )
                if not vc_list:
                    continue
                vc = np.asarray(vc_list, dtype=np.intp)
                ae_c, an_c = ctx.wae[vc], ctx.wan[vc]
                ne_c, nn_c = ctx.w_ne[vc], ctx.w_nn[vc]
                de_c = ctx.wdx[vc] / ctx.w_langd[vc]
                dn_c = ctx.wdy[vc] / ctx.w_langd[vc]
                l_c = ctx.w_langd[vc]
                avst_r_c = (re[ri] - ae_c) * ne_c + (rn[ri] - an_c) * nn_c
                langs_r = np.clip((re[ri] - ae_c) * de_c + (rn[ri] - an_c) * dn_c, 0.0, l_c)
                till_vagg = np.hypot(
                    ae_c + langs_r * de_c - re[ri], an_c + langs_r * dn_c - rn[ri]
                )
                mojlig = (avst_r_c > _SIDOTOLERANS_M) & (
                    till_vagg <= self.parametrar.reflex_max_avstand_m
                )
                if not self.parametrar.egen_fasad_reflex and r_bid[ri] is not None:
                    egen_bi = ny_scen.byggnadsindex.get(str(r_bid[ri]), -1)
                    if egen_bi >= 0:
                        mojlig &= ctx.w_bid[vc] != egen_bi
                v_sel = np.flatnonzero(mojlig)
                if v_sel.size == 0:
                    continue
                vi = vc[v_sel]
                ae_v, an_v = ctx.wae[vi, None], ctx.wan[vi, None]
                ne_v, nn_v = ctx.w_ne[vi, None], ctx.w_nn[vi, None]
                d_r_v = avst_r_c[v_sel, None]
                spegel_e = re[ri] - 2.0 * d_r_v * ne_v
                spegel_n = rn[ri] - 2.0 * d_r_v * nn_v
                d_s = (se[None, :] - ae_v) * ne_v + (sn[None, :] - an_v) * nn_v
                utsida = d_s > _SIDOTOLERANS_M
                andel = np.where(utsida, d_s, 1.0) / (np.where(utsida, d_s, 1.0) + d_r_v)
                pe_v = se[None, :] + (spegel_e - se[None, :]) * andel
                pn_v = sn[None, :] + (spegel_n - sn[None, :]) * andel
                langs = (pe_v - ae_v) * (ctx.wdx[vi, None] / ctx.w_langd[vi, None]) + (
                    pn_v - an_v
                ) * (ctx.wdy[vi, None] / ctx.w_langd[vi, None])
                banlangd = np.hypot(spegel_e - se[None, :], spegel_n - sn[None, :])
                rz_abs = float(r_mark_p[ri] + rh[ri])
                sz_rep = s_mark_p[None, :] + h_rep_p
                stralhojd = sz_rep + andel * (rz_abs - sz_rep)
                godk = (
                    utsida
                    & (langs >= 0.0)
                    & (langs <= ctx.w_langd[vi, None])
                    & (banlangd <= self.parametrar.maxradie_m)
                    & (ctx.w_tak[vi, None] > stralhojd)
                    & (~par_paverkad[ri][None, :])
                )
                v_lok, s_lok = np.nonzero(godk)
                if v_lok.size == 0:
                    continue
                pe_h = pe_v[v_lok, s_lok]
                pn_h = pn_v[v_lok, s_lok]
                leg1_hit = _seg_hits_patch(se[s_lok], sn[s_lok], pe_h, pn_h)
                leg2_hit = _seg_hits_patch(
                    pe_h,
                    pn_h,
                    np.full(pe_h.shape, re[ri]),
                    np.full(pn_h.shape, rn[ri]),
                )
                traff_s = s_lok[leg1_hit | leg2_hit]
                if traff_s.size > 0:
                    par_paverkad[ri, traff_s] = True

        ny_tn = self.t_nom.copy()
        ny_tlo = self.t_min.copy()
        ny_thi = self.t_max.copy()
        ny_avst = self.par_avstand_m.copy()
        ny_g = self.par_g.copy()
        ny_damp = self.par_skarmdampning_db.copy()
        ny_marg = self.par_los_marginal_m.copy()
        ny_okant = self.par_okant_mark.copy()

        if bool(np.any(par_paverkad)):
            fysik = _berakna_par_fysik(
                ny_scen,
                ctx,
                re,
                rn,
                rh,
                r_bid,
                se,
                sn,
                sae,
                san,
                sbe,
                sbn,
                sl,
                self.parametrar,
                par_mask=par_paverkad.ravel(),
            )
            n_h = len(self.parametrar.delkallhojder_m)
            tn_4d = fysik.t_nom.reshape(n_r, n_s, n_h, 3)
            tlo_4d = fysik.t_min.reshape(n_r, n_s, n_h, 3)
            thi_4d = fysik.t_max.reshape(n_r, n_s, n_h, 3)
            ny_tn[par_paverkad] = tn_4d[par_paverkad].astype(ny_tn.dtype, copy=False)
            ny_tlo[par_paverkad] = tlo_4d[par_paverkad].astype(ny_tlo.dtype, copy=False)
            ny_thi[par_paverkad] = thi_4d[par_paverkad].astype(ny_thi.dtype, copy=False)
            ny_avst[par_paverkad] = fysik.avstand_m.reshape(n_r, n_s)[par_paverkad].astype(
                np.float32
            )
            ny_g[par_paverkad] = fysik.g_medel.reshape(n_r, n_s)[par_paverkad].astype(np.float32)
            ny_damp[par_paverkad] = fysik.skarmdampning_db.reshape(n_r, n_s)[par_paverkad].astype(
                np.float32
            )
            ny_marg[par_paverkad] = fysik.min_los_marg_m.reshape(n_r, n_s)[par_paverkad].astype(
                np.float32
            )
            ny_okant[par_paverkad] = fysik.okant_mark.reshape(n_r, n_s)[par_paverkad]

        ny_omsl = self.mottagare_omslutande_riktningar.copy()
        omsl_marg = max(marg, _SLUTEN_GARD_RADIE_M)
        r_in_omsl = (
            (re >= px0 - omsl_marg)
            & (re <= px1 + omsl_marg)
            & (rn >= py0 - omsl_marg)
            & (rn <= py1 + omsl_marg)
        )
        patch_r_idx = np.flatnonzero(r_in_omsl)
        if patch_r_idx.size > 0:
            rz_abs_omsl = (
                ny_scen.markhojd_m(re[patch_r_idx], rn[patch_r_idx]) + rh[patch_r_idx]
            )
            egen_p = np.array(
                [
                    ny_scen.byggnadsindex.get(str(self.mottagare[ri].byggnad_id), -1)
                    if self.mottagare[ri].byggnad_id is not None
                    else -1
                    for ri in patch_r_idx.tolist()
                ],
                dtype=np.int32,
            )
            fn_p = np.array(
                [
                    float(self.mottagare[ri].fasadnormal_deg)
                    if self.mottagare[ri].fasadnormal_deg is not None
                    else 0.0
                    for ri in patch_r_idx.tolist()
                ],
                dtype=np.float64,
            )
            ny_omsl[patch_r_idx] = _antal_omslutande_riktningar_batch(
                re[patch_r_idx], rn[patch_r_idx], rz_abs_omsl, egen_p, fn_p, ctx
            )

        cell_okant = (
            ny_scen.markslag_i(re, rn) == 0 if n_r > 0 else np.zeros(0, dtype=np.bool_)
        )
        return OverforingsOperator(
            geometri_hash=ny_hash,
            parametrar=self.parametrar,
            mottagare=self.mottagare,
            segment=self.segment,
            t_nom=ny_tn,
            t_min=ny_tlo,
            t_max=ny_thi,
            par_avstand_m=ny_avst,
            par_g=ny_g,
            par_skarmdampning_db=ny_damp,
            par_los_marginal_m=ny_marg,
            par_okant_mark=ny_okant,
            mottagare_omslutande_riktningar=ny_omsl,
            mottagare_cell_okant=cell_okant,
            lagring_dtype=self.lagring_dtype,
        )


_OPERATOR_CACHE: OrderedDict[str, OverforingsOperator] = OrderedDict()


def rensa_operator_cache() -> None:
    """Tömmer den interna SHA-256-cachen för ``OverforingsOperator``."""
    _OPERATOR_CACHE.clear()


def _berakna_geometri_hash(
    scen: Bullerscen,
    mottagare: Sequence[Mottagare],
    segment: Sequence[_VagBasSegment],
    params: SkissAkustikParametrar,
) -> str:
    h = hashlib.sha256()
    h.update(SKISS_VERSION.encode("utf-8"))
    ter = np.ascontiguousarray(scen.terrang_rh2000_m, dtype="<f8")
    ms = np.ascontiguousarray(scen.markslag, dtype=np.uint8)
    h.update(f"{ter.shape}|{scen.e_min_m:.6f}|{scen.n_max_m:.6f}|{scen.cell_m:.6f}".encode())
    h.update(ter.tobytes())
    h.update(ms.tobytes())
    for b in scen.byggnader:
        be = np.ascontiguousarray(b.e_m, dtype="<f8")
        bn = np.ascontiguousarray(b.n_m, dtype="<f8")
        h.update(f"{b.id}|{b.tak_rh2000_m:.6f}|{b.reflektionsforlust_db:.6f}|".encode())
        h.update(be.tobytes())
        h.update(bn.tobytes())
    for m in mottagare:
        h.update(
            f"m|{m.id}|{m.e_m:.6f}|{m.n_m:.6f}|{m.hojd_over_mark_m:.6f}|"
            f"{m.byggnad_id}|{m.fasadnormal_deg!r}|".encode()
        )
    for s in segment:
        h.update(
            f"s|{s.vag_id}|{s.korfalt}|{s.a_e_m:.6f}|{s.a_n_m:.6f}|{s.b_e_m:.6f}|{s.b_n_m:.6f}|".encode()
        )
    h.update(repr(params).encode("utf-8"))
    return h.hexdigest()


def _bygg_bassegment(
    vagar: Sequence[Vag],
    max_segment_langd_m: float,
) -> tuple[_VagBasSegment, ...]:
    delar: list[Vagdel] = dela_vagar(vagar, max_langd_m=max_segment_langd_m)
    return tuple(
        _VagBasSegment(
            seg_index=i,
            vag_id=d.vag_id,
            korfalt=d.korfalt,
            a_e_m=d.a_e_m,
            a_n_m=d.a_n_m,
            b_e_m=d.b_e_m,
            b_n_m=d.b_n_m,
            mitt_e_m=d.mitt_e_m,
            mitt_n_m=d.mitt_n_m,
            langd_m=d.langd_m,
        )
        for i, d in enumerate(delar)
    )


def bygg_overforingsoperator(
    scen: Bullerscen,
    mottagare: Sequence[Mottagare],
    vagar: Sequence[Vag] | None = None,
    *,
    parametrar: SkissAkustikParametrar | None = None,
    anvand_cache: bool = True,
) -> tuple[OverforingsOperator, bool]:
    """Bygger eller hämtar cachad ``OverforingsOperator`` på SHA-256-hash."""
    params = parametrar if parametrar is not None else SkissAkustikParametrar()
    vagar_t = tuple(vagar) if vagar is not None else scen.vagar
    mott_t = tuple(mottagare)
    segment = _bygg_bassegment(vagar_t, params.max_segment_langd_m)
    geo_hash = _berakna_geometri_hash(scen, mott_t, segment, params)

    if anvand_cache and geo_hash in _OPERATOR_CACHE:
        _OPERATOR_CACHE.move_to_end(geo_hash)
        return _OPERATOR_CACHE[geo_hash], True

    n_r = len(mott_t)
    n_s = len(segment)
    n_h = len(params.delkallhojder_m)
    elem_tot = n_r * n_s * n_h * 3
    use_f64 = elem_tot * 24 <= _FLOAT64_BUDGET_BYTES
    lagr_namn = "float64" if use_f64 else "float32"

    ctx = _bygg_geometrikontext(scen)
    t_nom: NDArray[np.float64] | NDArray[np.float32]
    t_min: NDArray[np.float64] | NDArray[np.float32]
    t_max: NDArray[np.float64] | NDArray[np.float32]
    if n_r > 0 and n_s > 0:
        re = np.asarray([m.e_m for m in mott_t], dtype=np.float64)
        rn = np.asarray([m.n_m for m in mott_t], dtype=np.float64)
        rh = np.asarray([m.hojd_over_mark_m for m in mott_t], dtype=np.float64)
        r_bid = [m.byggnad_id for m in mott_t]
        se = np.asarray([s.mitt_e_m for s in segment], dtype=np.float64)
        sn = np.asarray([s.mitt_n_m for s in segment], dtype=np.float64)
        sae = np.asarray([s.a_e_m for s in segment], dtype=np.float64)
        san = np.asarray([s.a_n_m for s in segment], dtype=np.float64)
        sbe = np.asarray([s.b_e_m for s in segment], dtype=np.float64)
        sbn = np.asarray([s.b_n_m for s in segment], dtype=np.float64)
        sl = np.asarray([s.langd_m for s in segment], dtype=np.float64)

        fysik = _berakna_par_fysik(
            scen, ctx, re, rn, rh, r_bid, se, sn, sae, san, sbe, sbn, sl, params
        )
        if use_f64:
            t_nom = np.asarray(fysik.t_nom.reshape(n_r, n_s, n_h, 3), dtype=np.float64)
            t_min = np.asarray(fysik.t_min.reshape(n_r, n_s, n_h, 3), dtype=np.float64)
            t_max = np.asarray(fysik.t_max.reshape(n_r, n_s, n_h, 3), dtype=np.float64)
        else:
            t_nom = fysik.t_nom.reshape(n_r, n_s, n_h, 3).astype(np.float32)
            t_min = fysik.t_min.reshape(n_r, n_s, n_h, 3).astype(np.float32)
            t_max = fysik.t_max.reshape(n_r, n_s, n_h, 3).astype(np.float32)
        par_avst = fysik.avstand_m.reshape(n_r, n_s).astype(np.float32)
        par_g = fysik.g_medel.reshape(n_r, n_s).astype(np.float32)
        par_damp = fysik.skarmdampning_db.reshape(n_r, n_s).astype(np.float32)
        par_marg = fysik.min_los_marg_m.reshape(n_r, n_s).astype(np.float32)
        par_okant = fysik.okant_mark.reshape(n_r, n_s)
    else:
        if use_f64:
            t_nom = np.zeros((n_r, n_s, n_h, 3), dtype=np.float64)
            t_min = np.zeros((n_r, n_s, n_h, 3), dtype=np.float64)
            t_max = np.zeros((n_r, n_s, n_h, 3), dtype=np.float64)
        else:
            t_nom = np.zeros((n_r, n_s, n_h, 3), dtype=np.float32)
            t_min = np.zeros((n_r, n_s, n_h, 3), dtype=np.float32)
            t_max = np.zeros((n_r, n_s, n_h, 3), dtype=np.float32)
        par_avst = np.zeros((n_r, n_s), dtype=np.float32)
        par_g = np.full((n_r, n_s), np.nan, dtype=np.float32)
        par_damp = np.zeros((n_r, n_s), dtype=np.float32)
        par_marg = np.full((n_r, n_s), np.nan, dtype=np.float32)
        par_okant = np.zeros((n_r, n_s), dtype=np.bool_)

    omsl = np.zeros(n_r, dtype=np.int32)
    if n_r > 0:
        re = np.asarray([m.e_m for m in mott_t], dtype=np.float64)
        rn = np.asarray([m.n_m for m in mott_t], dtype=np.float64)
        rh = np.asarray([m.hojd_over_mark_m for m in mott_t], dtype=np.float64)
        rz = scen.markhojd_m(re, rn) + rh
        egen_arr = np.array(
            [
                scen.byggnadsindex.get(str(m.byggnad_id), -1) if m.byggnad_id is not None else -1
                for m in mott_t
            ],
            dtype=np.int32,
        )
        fn_arr = np.array(
            [float(m.fasadnormal_deg) if m.fasadnormal_deg is not None else 0.0 for m in mott_t],
            dtype=np.float64,
        )
        omsl = _antal_omslutande_riktningar_batch(re, rn, rz, egen_arr, fn_arr, ctx)
        cell_okant = scen.markslag_i(re, rn) == 0
    else:
        cell_okant = np.zeros(0, dtype=np.bool_)

    op = OverforingsOperator(
        geometri_hash=geo_hash,
        parametrar=params,
        mottagare=mott_t,
        segment=segment,
        t_nom=t_nom,
        t_min=t_min,
        t_max=t_max,
        par_avstand_m=par_avst,
        par_g=par_g,
        par_skarmdampning_db=par_damp,
        par_los_marginal_m=par_marg,
        par_okant_mark=par_okant,
        mottagare_omslutande_riktningar=omsl,
        mottagare_cell_okant=cell_okant,
        lagring_dtype=lagr_namn,
    )

    if anvand_cache and op.minnesforbrukning_bytes <= _OPERATOR_CACHE_MAX_BYTES:
        _OPERATOR_CACHE[geo_hash] = op
        while len(_OPERATOR_CACHE) > _OPERATOR_CACHE_MAX_POSTER or (
            sum(v.minnesforbrukning_bytes for v in _OPERATOR_CACHE.values())
            > _OPERATOR_CACHE_MAX_BYTES
        ):
            if len(_OPERATOR_CACHE) <= 1:
                break
            _OPERATOR_CACHE.popitem(last=False)

    return op, False


def berakna_emission_matris(
    vagsegment: Sequence[Mapping[str, Any]],
    segment: Sequence[_VagBasSegment],
    *,
    emission: Vagemission | None = None,
    delkallhojder_m: Sequence[float] | None = None,
    land: str | None = None,
    period_s: float = PERIOD_DYGN_S,
) -> Flyttal:
    """Beräknar 3-bands linjär A-vägd emission ``W_{s, h, 3}`` (pW) för bassegmenten."""
    em = emission if emission is not None else Vagemission()
    aw = a_vagning_db()
    em_hojder = em.delkallhojder_m
    mal_hojder = (
        tuple(float(h) for h in delkallhojder_m)
        if delkallhojder_m is not None
        else em_hojder
    )
    forhallanden = Vagforhallanden(land=land) if land is not None else None
    spec_per_nyckel: dict[tuple[str, int], Mapping[str, Any]] = {
        (str(seg.get("id", f"vag_{idx + 1}")).strip(), int(seg.get("korfalt", 0))): seg
        for idx, seg in enumerate(vagsegment)
    }

    w_out = np.zeros((len(segment), len(mal_hojder), 3), dtype=np.float64)
    # Cache per (vag_id, korfalt, round(langd_m, 6)) så segment med lika längd återanvänds.
    seg_cache: dict[tuple[str, int, float], Flyttal] = {}
    for idx, bas_seg in enumerate(segment):
        nyckel = (bas_seg.vag_id, bas_seg.korfalt)
        if nyckel not in spec_per_nyckel:
            raise BullerSkissFel(f"Trafikspecifikation saknas för vägsegment {nyckel}.")
        spec = spec_per_nyckel[nyckel]
        adt = float(spec["adt_fordon_dygn"])
        if adt <= 0.0:
            continue
        c_nyckel = (bas_seg.vag_id, bas_seg.korfalt, round(bas_seg.langd_m, 6))
        if c_nyckel in seg_cache:
            w_out[idx] = seg_cache[c_nyckel]
            continue
        hast = float(spec["hastighet_km_h"])
        tung_andel = float(spec["andel_tung_pct"]) / 100.0
        trafik: list[Trafikflode] = []
        if adt * (1.0 - tung_andel) > 0.0:
            trafik.append(Trafikflode(1, adt * (1.0 - tung_andel), hast))
        if adt * tung_andel > 0.0:
            trafik.append(Trafikflode(3, adt * tung_andel, hast))
        lw_27 = em.ljudeffekt_db(trafik, bas_seg.langd_m, period_s, em_hojder, forhallanden)
        w3_em = aggregera_emission_3band(lw_27, aw)  # (len(em_hojder), 3)
        if mal_hojder == em_hojder:
            w3 = w3_em
        elif len(mal_hojder) == 1:
            w3 = np.sum(w3_em, axis=0, keepdims=True)
        else:
            w3 = np.zeros((len(mal_hojder), 3), dtype=np.float64)
            mh_arr = np.asarray(mal_hojder, dtype=np.float64)
            for ei, eh in enumerate(em_hojder):
                w3[int(np.argmin(np.abs(mh_arr - eh)))] += w3_em[ei]
        seg_cache[c_nyckel] = w3
        w_out[idx] = w3
    return w_out


def _skapa_raster_mottagare(
    scen: Bullerscen,
    mottagarhojd_m: float,
    raster_cell_m: float | None,
) -> tuple[list[Mottagare], list[tuple[int, int]], NDArray[np.bool_], int, int, float]:
    if raster_cell_m is not None:
        steg = max(1, int(math.floor(raster_cell_m / scen.cell_m + 0.5)))
    else:
        px = scen.cell_m
        if px >= 2.0 and scen.antal_rader * scen.antal_kolumner <= STANDARD_AUTO_MAX_CELLER:
            steg = 1
        else:
            f = max(1, math.ceil(4.0 / px - 1.0e-9))
            while (
                math.ceil(scen.antal_rader / f) * math.ceil(scen.antal_kolumner / f)
                > STANDARD_AUTO_MAX_CELLER
            ):
                f += 1
            steg = f
    r_idx = np.arange(0, scen.antal_rader, steg, dtype=np.int64)
    c_idx = np.arange(0, scen.antal_kolumner, steg, dtype=np.int64)
    n_rad = int(r_idx.shape[0])
    n_kol = int(c_idx.shape[0])
    cell_eff = scen.cell_m * steg

    e_kol = scen.e_min_m + (c_idx + 0.5) * scen.cell_m
    n_rad_koord = scen.n_max_m - (r_idx + 0.5) * scen.cell_m
    ge, gn = np.meshgrid(e_kol, n_rad_koord)
    ms_sub = scen.markslag[np.ix_(r_idx, c_idx)]
    bygg_mask = np.asarray(ms_sub == 9, dtype=np.bool_)
    if scen.byggnader:
        bygg_mask |= scen.i_byggnad(ge.ravel(), gn.ravel()).reshape(n_rad, n_kol)

    fri_r, fri_c = np.nonzero(~bygg_mask)
    mott: list[Mottagare] = []
    rc_list: list[tuple[int, int]] = []
    for k in range(int(fri_r.size)):
        rr, cc = int(fri_r[k]), int(fri_c[k])
        mott.append(
            Mottagare(
                id=-(rr * n_kol + cc + 1),  # negativa id för rasterceller
                e_m=float(e_kol[cc]),
                n_m=float(n_rad_koord[rr]),
                hojd_over_mark_m=float(mottagarhojd_m),
            )
        )
        rc_list.append((rr, cc))
    return mott, rc_list, bygg_mask, n_rad, n_kol, cell_eff


def _sammanstall_fasad_och_flaggor(
    op: OverforingsOperator,
    laeq: Flyttal,
    lmin: Flyttal,
    lmax: Flyttal,
    e_rs: Flyttal,
    *,
    n_raster: int,
    fasad_meta: Sequence[tuple[str, bool]],
    riktvarden_db: Sequence[float],
    aktiva_segment_mask: NDArray[np.bool_] | None = None,
) -> tuple[NDArray[np.uint8], tuple[SkissFasadResultat, ...]]:
    """Beräknar riskflaggor och källfördelning för alla mottagare."""
    n_tot = len(op.mottagare)
    flagg_arr = np.zeros(n_tot, dtype=np.uint8)
    fasad_res: list[SkissFasadResultat] = []

    # Gruppera bassegment per vag_id
    vag_grupper: dict[str, list[int]] = {}
    for seg in op.segment:
        vag_grupper.setdefault(seg.vag_id, []).append(seg.seg_index)

    for mi in range(n_tot):
        m_obj = op.mottagare[mi]
        e_rad = e_rs[mi]
        e_tot = float(np.sum(e_rad)) if not bool(np.isnan(e_rad).any()) else float("nan")
        okant = bool(op.mottagare_cell_okant[mi])

        # Källfördelning per vag_id
        bidrag_alla: list[KallBidrag] = []
        dom_vag: str | None = None
        dom_e = -1.0
        dom_avst: float | None = None
        dom_g: float | None = None

        if math.isfinite(e_tot) and e_tot > 0.0:
            for vid, seg_indices in sorted(vag_grupper.items()):
                e_v = float(np.sum(e_rad[seg_indices]))
                pct = 100.0 * (e_v / e_tot)
                niva = 10.0 * math.log10(e_v) if e_v > 0.0 else -np.inf
                bidrag_alla.append(KallBidrag(vag_id=vid, andel_pct=pct, niva_dba=niva))
                if e_v > dom_e:
                    dom_e = e_v
                    dom_vag = vid
                    # Energiviktat avstånd och markfaktor G för dominerande vägsegment
                    w_seg = e_rad[seg_indices]
                    w_sum = float(np.sum(w_seg))
                    if w_sum > 0.0:
                        dom_avst = float(
                            np.sum(w_seg * op.par_avstand_m[mi, seg_indices]) / w_sum
                        )
                        g_vals = op.par_g[mi, seg_indices].astype(np.float64)
                        g_mask = ~np.isnan(g_vals)
                        if bool(np.any(g_mask)):
                            dom_g = float(
                                np.sum(w_seg[g_mask] * g_vals[g_mask]) / np.sum(w_seg[g_mask])
                            )
            aktiva_seg = (
                aktiva_segment_mask if aktiva_segment_mask is not None else (e_rad > 0.0)
            )
            if bool(np.any(op.par_okant_mark[mi] & aktiva_seg)):
                okant = True
        elif op.segment:
            aktiva_seg = (
                aktiva_segment_mask
                if aktiva_segment_mask is not None
                else np.ones(len(op.segment), dtype=np.bool_)
            )
            okant = okant or bool(np.any(op.par_okant_mark[mi] & aktiva_seg))

        bidrag_alla.sort(key=lambda b: (-b.andel_pct, b.vag_id))
        andel_summa = sum(b.andel_pct for b in bidrag_alla) if bidrag_alla else 0.0
        topp3 = tuple(bidrag_alla[:3])

        # Energiviktad skärmdämpning & minsta siktlinjemarginal från aktiva källor
        if math.isfinite(e_tot) and e_tot > 0.0 and dom_vag is not None:
            skarm_db = float(np.sum(e_rad * op.par_skarmdampning_db[mi]) / e_tot)
            mags = op.par_los_marginal_m[mi, :]
            # Beakta strålar med minst 5% av energin eller dominerande väg
            akt_r = (e_rad >= 0.05 * e_tot) & ~np.isnan(mags)
            if bool(np.any(akt_r)):
                m_cand = mags[akt_r].tolist()
                min_marg: float | None = float(min(m_cand, key=abs))
            else:
                min_marg = None
        else:
            skarm_db = float(np.max(op.par_skarmdampning_db[mi])) if op.segment else 0.0
            mags = op.par_los_marginal_m[mi, :]
            gilt = mags[~np.isnan(mags)]
            min_marg = float(min(gilt.tolist(), key=abs)) if gilt.size > 0 else None

        is_fasad = mi >= n_raster
        if is_fasad:
            fid, ar_k11 = fasad_meta[mi - n_raster]
        else:
            fid, ar_k11 = f"raster:{mi}", False

        tmp_pt = SkissFasadResultat(
            fasadpunkt_id=fid,
            byggnad_id=str(m_obj.byggnad_id or ""),
            vaning=int(m_obj.vaning or 0),
            e_m=float(m_obj.e_m),
            n_m=float(m_obj.n_m),
            hojd_over_mark_m=float(m_obj.hojd_over_mark_m),
            fasadnormal_deg=m_obj.fasadnormal_deg,
            ar_k11=ar_k11,
            laeq_dba=float(laeq[mi]),
            ljudniva_min_dba=float(lmin[mi]),
            ljudniva_max_dba=float(lmax[mi]),
            flaggor=0,
            topp_kallor=topp3,
            alla_kallor_andel_summa_pct=andel_summa,
            min_skuggzonsmarginal_m=min_marg,
            skarmdampning_db=skarm_db,
            antal_omslutande_riktningar=int(op.mottagare_omslutande_riktningar[mi]),
            dominant_kalla_avstand_m=dom_avst,
            dominant_kalla_g=dom_g,
            okant_markslag=okant,
        )
        risk = berakna_riskflaggor(tmp_pt, riktvarden_db=riktvarden_db)
        tot_flag = int(np.uint8(risk | (OSAKER_MARKSLAG if okant else 0)))
        flagg_arr[mi] = tot_flag

        if is_fasad:
            fasad_res.append(
                SkissFasadResultat(
                    fasadpunkt_id=tmp_pt.fasadpunkt_id,
                    byggnad_id=tmp_pt.byggnad_id,
                    vaning=tmp_pt.vaning,
                    e_m=tmp_pt.e_m,
                    n_m=tmp_pt.n_m,
                    hojd_over_mark_m=tmp_pt.hojd_over_mark_m,
                    fasadnormal_deg=tmp_pt.fasadnormal_deg,
                    ar_k11=tmp_pt.ar_k11,
                    laeq_dba=tmp_pt.laeq_dba,
                    ljudniva_min_dba=tmp_pt.ljudniva_min_dba,
                    ljudniva_max_dba=tmp_pt.ljudniva_max_dba,
                    flaggor=tot_flag,
                    topp_kallor=tmp_pt.topp_kallor,
                    alla_kallor_andel_summa_pct=tmp_pt.alla_kallor_andel_summa_pct,
                    min_skuggzonsmarginal_m=tmp_pt.min_skuggzonsmarginal_m,
                    skarmdampning_db=tmp_pt.skarmdampning_db,
                    antal_omslutande_riktningar=tmp_pt.antal_omslutande_riktningar,
                    dominant_kalla_avstand_m=tmp_pt.dominant_kalla_avstand_m,
                    dominant_kalla_g=tmp_pt.dominant_kalla_g,
                    okant_markslag=tmp_pt.okant_markslag,
                )
            )

    return flagg_arr, tuple(fasad_res)


def kor_skiss(
    scen: Bullerscen,
    vagsegment: Sequence[Mapping[str, Any]],
    *,
    rutor: Sequence[Any] | None = None,
    mottagarhojd_m: float = 2.0,
    raster_cell_m: float | None = None,
    fasad_mottagare: Sequence[Mottagare] | None = None,
    k11_fasadpunkter: Any | None = None,
    fasad_steg_m: float = 5.0,
    fasad_avstand_m: float = 0.5,
    max_vaningar: int | None = None,
    inkluderar_raster: bool = True,
    riktvarden_db: Sequence[float] = STANDARD_RIKTVARDEN_DB,
    parametrar: SkissAkustikParametrar | None = None,
    land: str | None = None,
    anvand_cache: bool = True,
    operator: OverforingsOperator | None = None,
) -> SkissResultat:
    """Kör komplett 3-bands 2.5D-skiss över raster + K11/fallback-fasadpunkter."""
    t0 = time.perf_counter()
    tracing = tracemalloc.is_tracing()

    varningar: list[str] = []
    emission = Vagemission()
    params = (
        parametrar
        if parametrar is not None
        else SkissAkustikParametrar(delkallhojder_m=emission.delkallhojder_m)
    )

    # Bygg Vag-objekt ur vagsegment om scen.vagar saknas eller skiljer sig.
    vagar_lista: list[Vag] = []
    for idx, seg in enumerate(vagsegment):
        koord = np.asarray(seg["koordinater"], dtype=np.float64)
        vagar_lista.append(
            Vag(
                id=str(seg.get("id", f"vag_{idx + 1}")).strip(),
                e_m=koord[:, 0],
                n_m=koord[:, 1],
                korfalt=int(seg.get("korfalt", 0)),
            )
        )

    if inkluderar_raster:
        r_mott, rc_list, _bygg_mask, n_rad, n_kol, cell_eff = _skapa_raster_mottagare(
            scen, mottagarhojd_m, raster_cell_m
        )
    else:
        r_mott, rc_list = [], []
        n_rad, n_kol, cell_eff = scen.antal_rader, scen.antal_kolumner, scen.cell_m

    fasad_meta: list[tuple[str, bool]] = []
    if fasad_mottagare is not None:
        f_mott = list(fasad_mottagare)
        fasad_meta = [
            (f"fasad:{m.byggnad_id or 'pt'}:{m.id}", bool(m.byggnad_id is not None))
            for m in f_mott
        ]
    else:
        utv = generera_utvarderingspunkter(
            scen,
            rutor=rutor,
            k11_fasadpunkter=k11_fasadpunkter,
            fasad_steg_m=fasad_steg_m,
            fasad_avstand_m=fasad_avstand_m,
            max_vaningar=max_vaningar,
        )
        f_mott = list(utv.mottagare)
        varningar.extend(utv.varningar)
        fasad_meta = [(utv.punkt_id[m.id], utv.ar_k11[m.id]) for m in f_mott]

    alla_mottagare = [*r_mott, *f_mott]
    if operator is not None:
        op = operator
        cache_traff = True
    else:
        op, cache_traff = bygg_overforingsoperator(
            scen, alla_mottagare, vagar_lista, parametrar=params, anvand_cache=anvand_cache
        )

    w_shb = berakna_emission_matris(
        vagsegment,
        op.segment,
        emission=emission,
        delkallhojder_m=op.parametrar.delkallhojder_m,
        land=land,
    )
    laeq, lmin, lmax, e_rs = op.utvardera(w_shb)
    aktiva_seg_mask = np.any(w_shb > 0.0, axis=(1, 2))

    flagg_arr, fasad_res = _sammanstall_fasad_och_flaggor(
        op,
        laeq,
        lmin,
        lmax,
        e_rs,
        n_raster=len(r_mott),
        fasad_meta=fasad_meta,
        riktvarden_db=riktvarden_db,
        aktiva_segment_mask=aktiva_seg_mask,
    )

    r_laeq = np.full((n_rad, n_kol), np.nan, dtype=np.float32)
    r_lmin = np.full((n_rad, n_kol), np.nan, dtype=np.float32)
    r_lmax = np.full((n_rad, n_kol), np.nan, dtype=np.float32)
    r_flagg = np.zeros((n_rad, n_kol), dtype=np.uint8)
    for k, (rr, cc) in enumerate(rc_list):
        r_laeq[rr, cc] = np.float32(laeq[k])
        r_lmin[rr, cc] = np.float32(lmin[k])
        r_lmax[rr, cc] = np.float32(lmax[k])
        r_flagg[rr, cc] = flagg_arr[k]

    if bool(np.any(op.mottagare_cell_okant)) or bool(np.any(op.par_okant_mark)):
        varningar.append(
            "Osäkert markslag (K1-kod 0) upptäckt längs utbredningsvägar; flaggat utan gissning."
        )

    if tracing:
        _cur, peak_b = tracemalloc.get_traced_memory()
        topp_ram_mb = round(peak_b / (1024.0 * 1024.0), 2)
    else:
        rss_raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        rss_bytes = float(rss_raw) if sys.platform == "darwin" else float(rss_raw) * 1024.0
        topp_ram_mb = round(
            max(rss_bytes, float(op.minnesforbrukning_bytes)) / (1024.0 * 1024.0), 2
        )

    return SkissResultat(
        ekvivalent_ljudniva_dba=r_laeq,
        ljudniva_min_dba=r_lmin,
        ljudniva_max_dba=r_lmax,
        flagga_mask=r_flagg,
        fasadresultat=fasad_res,
        operator=op,
        e_min_m=scen.e_min_m,
        n_max_m=scen.n_max_m,
        cell_m=cell_eff,
        cache_traff=cache_traff,
        kortid_s=round(time.perf_counter() - t0, 4),
        topp_ram_mb=topp_ram_mb,
        nord2000_konform=NORD2000_KONFORM,
        varningar=tuple(dict.fromkeys(varningar)),
    )
