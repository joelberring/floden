# Copyright (C) Floden-projektet. Licens: GPL-3.0-or-later.
"""Deterministisk beräkning av maximal ljudnivå ``L_AFmax`` enligt SP Rapport 2006:12.

Implementerar enkel fordonspassage (SP Rapport 2006:12 avsnitt 2.6, ekv. 2.13–2.15)
med källriktning (``Kallriktning(phi, psi)``), tidsvägning FAST (``tau = 0,125 s``
enligt IEC 61672-1) och energi-till-aritmetiskt medelvärdeskorrektion:
- Ekv. (2.13): ``L_em - L_mean = 0.05 * ln(10) * s^2``
- Ekv. (2.14): ``s(tung) = 4.1`` (30–50 km/h), ``10 * exp(-0.9 * v / 50)`` (> 50 km/h)
- Ekv. (2.15): ``s(lätt) = 5.5 * exp(-0.7 * max(v, 30) / 50)``

Batchad 2D-profilextraktion och ``berakna_p2p_batch_rust`` används när Rust-kärnan
är aktiv, med Python-fallback till ``_Nord2000ForenkladKarna`` / ``BaslinjeKarna``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

import numpy as np
from numpy.typing import NDArray

from buller.akustik import BaslinjeKarna
from buller.akustik.band import a_vagning_db
from buller.emission.direktivitet import Kallriktning
from buller.emission.modell import BULLERTYPER, Trafikflode, Vagemission, Vagforhallanden
from buller.nord2000 import Nord2000Karna
from buller.nord2000.terrang_forenkling import REGLER_TC_101327, forenkla_terrang
from buller.rust_brygga import berakna_p2p_batch_rust, rust_lage, rust_tillganglig
from buller.scen.bullerscen import Bullerscen
from buller.scen.profil import profiler_batch
from buller.typer import ANTAL_BAND, BullerFel, Flyttal, Mottagare, Terrangprofil, Vader

STANDARD_PASSAGE_VINKLAR_DEG: Final[tuple[float, ...]] = (
    -70.0,
    -45.0,
    -20.0,
    0.0,
    20.0,
    45.0,
    70.0,
)
FAST_TIDSKONSTANT_S: Final[float] = 0.125
_MIN_AVSTAND_KALLA_MOTTAGARE_M: Final[float] = 0.05
_RASTER_KANT_MARGINAL_M: Final[float] = 1.0e-3
_MIN_PASSAGE_STEG_S: Final[float] = 0.025
_MAX_TIDSPUNKTER_FAST: Final[int] = 400
_MAX_PROFILER_PER_ANROP: Final[int] = 150_000
_MAX_PROFILER_STOR_BATCH: Final[int] = 35_000
_MAX_TERRANG_STEG_CHUNK: Final[int] = 300_000
_P3_TABLE_MAX_CELLS: Final[int] = 5_000_000
_LAMBDA_SKARM_MIN_M: Final[float] = 340.0 / 63.0


@dataclass(frozen=True)
class _AktivLank:
    """Förbehandlad aktiv väglänk (``adt > 0``) för snabb pass-by-urval."""

    segment_id: str
    koord_e: NDArray[np.float64]
    koord_n: NDArray[np.float64]
    seg_ae: NDArray[np.float64]
    seg_an: NDArray[np.float64]
    seg_de: NDArray[np.float64]
    seg_dn: NDArray[np.float64]
    seg_len2: NDArray[np.float64]
    seg_len: NDArray[np.float64]
    seg_ue: NDArray[np.float64]
    seg_un: NDArray[np.float64]
    seg_cum_s: NDArray[np.float64]
    total_langd_m: float
    hastighet_km_h: float
    kategorier: tuple[int, ...]
    min_kalla_hojd_m: float
    max_kalla_hojd_m: float
    max_lw_a_db: float
    max_lw_amean_db: float


def standardavvikelse_lafmax_db(kategori: int, hastighet_km_h: float) -> float:
    """Standardavvikelse ``s`` (dB) för enskilda fordon enligt SP Rapport 2006:12 ekv. 2.14–2.15."""
    if not math.isfinite(hastighet_km_h) or hastighet_km_h <= 0.0:
        raise BullerFel(f"hastighet_km_h måste vara > 0, fick {hastighet_km_h!r}.")
    if kategori == 1:
        return 5.5 * math.exp(-0.7 * max(float(hastighet_km_h), 30.0) / 50.0)
    if kategori in (2, 3):
        v = float(hastighet_km_h)
        return 4.1 if v <= 50.0 else 10.0 * math.exp(-0.9 * v / 50.0)
    raise BullerFel(f"Okänd fordonskategori {kategori!r} (förväntade 1, 2 eller 3).")


def energimedel_till_aritmetiskt_db(l_em_db: float, s_db: float) -> float:
    """Omvandlar energimedelvärde ``L_em`` till aritmetiskt medelvärde (SP 2006:12 ekv. 2.13)."""
    return float(l_em_db) - 0.05 * math.log(10.0) * (float(s_db) ** 2)


def _fast_filtrera_energi(
    t_k: NDArray[np.float64],
    e_k: NDArray[np.float64],
    tau_s: float = FAST_TIDSKONSTANT_S,
) -> float:
    """Tidsvägning FAST (IEC 61672-1, ``tau = 0,125 s``) över en fordonspassage."""
    if t_k.size == 0 or e_k.size == 0:
        return 0.0
    if t_k.size == 1 or float(t_k[-1]) <= float(t_k[0]) + 1.0e-12:
        return float(np.max(e_k))

    from scipy.signal import lfilter

    span = float(t_k[-1] - t_k[0])
    n_grid = min(_MAX_TIDSPUNKTER_FAST, max(2, int(math.ceil(span / _MIN_PASSAGE_STEG_S)) + 1))
    t_grid = np.linspace(float(t_k[0]), float(t_k[-1]), n_grid)
    e_grid = np.interp(t_grid, t_k, e_k)
    dt = float(t_grid[1] - t_grid[0])
    alpha = math.exp(-dt / tau_s)
    # IEC 61672-1 FAST från vila (noll-initialtillstånd vid ankomst) undviker artificiell
    # uppladdningsbias när passagetiden är kort (< 4 * tau) vid nära avstånd och hög hastighet.
    y, _ = lfilter([1.0 - alpha], [1.0, -alpha], e_grid, zi=[0.0])
    return float(np.max(y))


def _forbered_aktiva_lankar(
    scen: Bullerscen,
    vagsegment: Sequence[Mapping[str, Any]],
    emission: Vagemission,
    a_vagn: NDArray[np.float64],
    forhallanden: Vagforhallanden | None,
    delhojder: tuple[float, ...],
    cat_sub_idx: Mapping[int, tuple[int, ...]],
) -> list[_AktivLank]:
    import shapely

    box = shapely.box(
        scen.e_min_m + _RASTER_KANT_MARGINAL_M,
        scen.n_min_m + _RASTER_KANT_MARGINAL_M,
        scen.e_max_m - _RASTER_KANT_MARGINAL_M,
        scen.n_max_m - _RASTER_KANT_MARGINAL_M,
    )
    lankar: list[_AktivLank] = []
    for idx, seg in enumerate(vagsegment):
        adt = float(seg["adt_fordon_dygn"])
        if not math.isfinite(adt) or adt <= 0.0:
            continue
        hast = float(seg["hastighet_km_h"])
        tung_pct = float(seg["andel_tung_pct"])
        n_latt = adt * (1.0 - tung_pct / 100.0)
        n_tung = adt * (tung_pct / 100.0)
        kats_list: list[int] = []
        if n_latt > 0.0:
            kats_list.append(1)
        if n_tung > 0.0:
            kats_list.append(3)
        if not kats_list:
            continue
        kats = tuple(kats_list)

        lw_a_per_cat: list[tuple[int, float]] = []
        max_lw_a = -math.inf
        for cat in kats:
            lw_cat = emission.ljudeffekt_per_fordon_db(
                cat,
                hast,
                forhallanden=forhallanden,
                flode=Trafikflode(cat, 1.0, hast),
            )
            e_band = np.where(np.isfinite(lw_cat), 10.0 ** ((lw_cat + a_vagn) / 10.0), 0.0)
            e_tot = float(np.sum(e_band))
            if e_tot > 0.0:
                lw_cat_db = 10.0 * math.log10(e_tot)
                lw_a_per_cat.append((cat, lw_cat_db))
                max_lw_a = max(max_lw_a, lw_cat_db)
        if not math.isfinite(max_lw_a):
            continue

        koord_raw = [(float(pt[0]), float(pt[1])) for pt in seg["koordinater"]]
        if len(koord_raw) < 2:
            continue
        linje = shapely.LineString(koord_raw)
        if not box.covers(linje):
            klippt = linje.intersection(box)
            delar = [
                g
                for g in shapely.get_parts(klippt)
                if g.geom_type == "LineString" and float(g.length) > 1.0e-3
            ]
        else:
            delar = [linje]

        for del_nr, g in enumerate(delar):
            arr = np.asarray(g.coords, dtype=np.float64)
            if arr.shape[0] < 2:
                continue
            ke = arr[:, 0]
            kn = arr[:, 1]
            ae = ke[:-1]
            an = kn[:-1]
            de = ke[1:] - ae
            dn = kn[1:] - an
            len2 = de * de + dn * dn
            giltig = len2 > 1.0e-12
            if not bool(np.any(giltig)):
                continue
            ae, an, de, dn, len2 = ae[giltig], an[giltig], de[giltig], dn[giltig], len2[giltig]
            seg_len = np.sqrt(len2)
            seg_ue = de / seg_len
            seg_un = dn / seg_len
            cum_s = np.concatenate(([0.0], np.cumsum(seg_len)))
            total_langd_m = float(cum_s[-1])
            max_lw_amean = -math.inf
            for cat, lw_cat_db in lw_a_per_cat:
                l_amean = energimedel_till_aritmetiskt_db(
                    lw_cat_db, standardavvikelse_lafmax_db(cat, hast)
                )
                max_lw_amean = max(max_lw_amean, l_amean)
            sid = str(seg.get("id", f"vag_{idx + 1}"))
            if len(delar) > 1:
                sid = f"{sid}#{del_nr}"
            kalla_hojder = [delhojder[s_idx] for cat in kats for s_idx in cat_sub_idx[cat]]
            min_kh = min(kalla_hojder) if kalla_hojder else min(delhojder)
            max_kh = max(kalla_hojder) if kalla_hojder else max(delhojder)
            lankar.append(
                _AktivLank(
                    segment_id=sid,
                    koord_e=ke,
                    koord_n=kn,
                    seg_ae=ae,
                    seg_an=an,
                    seg_de=de,
                    seg_dn=dn,
                    seg_len2=len2,
                    seg_len=seg_len,
                    seg_ue=seg_ue,
                    seg_un=seg_un,
                    seg_cum_s=cum_s,
                    total_langd_m=total_langd_m,
                    hastighet_km_h=hast,
                    kategorier=kats,
                    min_kalla_hojd_m=min_kh,
                    max_kalla_hojd_m=max_kh,
                    max_lw_a_db=max_lw_a,
                    max_lw_amean_db=max_lw_amean,
                )
            )
    return lankar


def _punkt_pa_polylinje(
    lank: _AktivLank, s_m: float
) -> tuple[float, float, float, float]:
    """Returnerar ``(e_m, n_m, ue, un)`` vid båglängden ``s_m`` längs ``lank``."""
    s = min(max(s_m, 0.0), lank.total_langd_m)
    if lank.seg_len.shape[0] == 1:
        ue = float(lank.seg_ue[0])
        un = float(lank.seg_un[0])
        return (
            float(lank.seg_ae[0]) + ue * s,
            float(lank.seg_an[0]) + un * s,
            ue,
            un,
        )
    idx = int(np.searchsorted(lank.seg_cum_s[1:-1], s, side="right"))
    idx = min(max(idx, 0), len(lank.seg_len) - 1)
    lokal_s = min(max(s - float(lank.seg_cum_s[idx]), 0.0), float(lank.seg_len[idx]))
    ue = float(lank.seg_ue[idx])
    un = float(lank.seg_un[idx])
    return (
        float(lank.seg_ae[idx]) + ue * lokal_s,
        float(lank.seg_an[idx]) + un * lokal_s,
        ue,
        un,
    )


def _narmaste_pa_polylinje(
    lank: _AktivLank, re: float, rn: float
) -> tuple[float, float, float, float]:
    """Returnerar ``(d_min_m, s0_m, ke0_m, kn0_m)`` från mottagaren ``(re, rn)`` till ``lank``."""
    if lank.seg_len.shape[0] == 1:
        ae0 = float(lank.seg_ae[0])
        an0 = float(lank.seg_an[0])
        de0 = float(lank.seg_de[0])
        dn0 = float(lank.seg_dn[0])
        t0 = ((re - ae0) * de0 + (rn - an0) * dn0) / float(lank.seg_len2[0])
        t0 = 0.0 if t0 <= 0.0 else (1.0 if t0 >= 1.0 else t0)
        pe0 = ae0 + t0 * de0
        pn0 = an0 + t0 * dn0
        return math.hypot(re - pe0, rn - pn0), t0 * float(lank.seg_len[0]), pe0, pn0
    t = np.clip(
        ((re - lank.seg_ae) * lank.seg_de + (rn - lank.seg_an) * lank.seg_dn) / lank.seg_len2,
        0.0,
        1.0,
    )
    pe = lank.seg_ae + t * lank.seg_de
    pn = lank.seg_an + t * lank.seg_dn
    d2 = (re - pe) ** 2 + (rn - pn) ** 2
    best = int(np.argmin(d2))
    d_min = math.sqrt(float(d2[best]))
    s0 = float(lank.seg_cum_s[best]) + float(t[best]) * float(lank.seg_len[best])
    return d_min, s0, float(pe[best]), float(pn[best])


def _kurze_anderson_min_db_vec(
    dh: NDArray[np.float64],
    d1: NDArray[np.float64],
    d2: NDArray[np.float64],
) -> NDArray[np.float64]:
    """Vektoriserad konservativ skärmdämpning (dB) enligt Kurze–Anderson vid 63 Hz."""
    d1_s = np.maximum(d1, 1.0e-3)
    d2_s = np.maximum(d2, 1.0e-3)
    dh_s = np.maximum(dh, 0.0)
    delta = np.hypot(d1_s, dh_s) + np.hypot(d2_s, dh_s) - (d1_s + d2_s)
    n_fresnel = 2.0 * delta / _LAMBDA_SKARM_MIN_M
    arg = np.sqrt(2.0 * math.pi * np.maximum(n_fresnel, 0.0))
    safe_arg = np.maximum(arg, 1.0e-6)
    atten = 5.0 + 20.0 * np.log10(safe_arg / np.tanh(safe_arg))
    atten = np.where((dh <= 0.0) | (arg < 1.0e-6), 5.0, atten)
    return np.asarray(np.maximum(atten, 5.0), dtype=np.float64)


def _skarmade_kandidater_mask(
    scen: Bullerscen,
    ke0_arr: NDArray[np.float64],
    kn0_arr: NDArray[np.float64],
    re_arr: NDArray[np.float64],
    rn_arr: NDArray[np.float64],
    mh_arr: NDArray[np.float64],
    kalla_h_m: float,
    steg_m: float = 4.0,
) -> tuple[NDArray[np.bool_], NDArray[np.float64]]:
    """Snabb 2D/höjdkontroll av siktlinje mot byggnader/skärmar och terrängåsar.

    Mottagarens egen byggnad exkluderas vid fasadändpunkten genom krav på faktisk
    genomskärningslängd (``> 1e-3 m``) i stället för enbart ändpunktsberöring.
    Returnerar ``(skarmad, skarm_atten_db)`` där ``skarm_atten_db`` är en konservativ
    nedre gräns för skärmdämpningen (max över hinder på strålen, 0 för oskärmad stråle).
    """
    import shapely

    n_q = int(ke0_arr.shape[0])
    skarmad = np.zeros(n_q, dtype=np.bool_)
    skarm_atten_db = np.zeros(n_q, dtype=np.float64)
    if n_q == 0:
        return skarmad, skarm_atten_db

    de_all = re_arr - ke0_arr
    dn_all = rn_arr - kn0_arr
    dist_all = np.hypot(de_all, dn_all)
    aktiv_idx = np.flatnonzero(dist_all >= _MIN_AVSTAND_KALLA_MOTTAGARE_M)
    if aktiv_idx.size == 0:
        return skarmad, skarm_atten_db

    # Deduplicera 2D-sträckor över våningsplan så att STR-träd och terräng enbart söks en gång.
    ke_a = ke0_arr[aktiv_idx]
    kn_a = kn0_arr[aktiv_idx]
    re_a = re_arr[aktiv_idx]
    rn_a = rn_arr[aktiv_idx]
    mh_a = mh_arr[aktiv_idx]
    keys = np.empty((aktiv_idx.size, 4), dtype=np.int64)
    keys[:, 0] = np.rint(ke_a * 1.0e4).astype(np.int64)
    keys[:, 1] = np.rint(kn_a * 1.0e4).astype(np.int64)
    keys[:, 2] = np.rint(re_a * 1.0e4).astype(np.int64)
    keys[:, 3] = np.rint(rn_a * 1.0e4).astype(np.int64)
    keys_bytes = np.ascontiguousarray(keys).view(dtype="S32").ravel()
    _, first_idx, q_to_u = np.unique(keys_bytes, return_index=True, return_inverse=True)

    u_ke_a = ke_a[first_idx]
    u_kn_a = kn_a[first_idx]
    u_re_a = re_a[first_idx]
    u_rn_a = rn_a[first_idx]
    n_u = int(u_ke_a.shape[0])
    min_mh_u = np.full(n_u, math.inf, dtype=np.float64)
    np.minimum.at(min_mh_u, q_to_u, mh_a)
    dist_u = np.hypot(u_re_a - u_ke_a, u_rn_a - u_kn_a)
    z_s_u = (
        scen.markhojd_m(
            np.clip(u_ke_a, scen.e_min_m, scen.e_max_m),
            np.clip(u_kn_a, scen.n_min_m, scen.n_max_m),
        )
        + kalla_h_m
    )
    z_r_mark_u = scen.markhojd_m(
        np.clip(u_re_a, scen.e_min_m, scen.e_max_m),
        np.clip(u_rn_a, scen.n_min_m, scen.n_max_m),
    )
    z_r_min_u = z_r_mark_u + min_mh_u

    order_q = np.argsort(q_to_u, kind="mergesort")
    counts_u = np.bincount(q_to_u, minlength=n_u)
    u_q_starts = np.empty(n_u + 1, dtype=np.int64)
    u_q_starts[0] = 0
    np.cumsum(counts_u, out=u_q_starts[1:])
    u_q_flat = aktiv_idx[order_q]

    if scen.byggnader:
        tak_arr = scen.tak_rh2000_m
        for u_start in range(0, n_u, 50_000):
            u_end = min(n_u, u_start + 50_000)
            koord_c = np.stack(
                [
                    np.column_stack([u_ke_a[u_start:u_end], u_kn_a[u_start:u_end]]),
                    np.column_stack([u_re_a[u_start:u_end], u_rn_a[u_start:u_end]]),
                ],
                axis=1,
            )
            linjer_c = shapely.linestrings(koord_c)
            l_hit_c, b_hit_c = scen.byggnadstrad.query(linjer_c, predicate="intersects")
            if l_hit_c.size > 0:
                u_hit_c = np.asarray(l_hit_c, dtype=np.int64) + u_start
                tak_hit = tak_arr[b_hit_c]
                hojd_kand = tak_hit > np.minimum(z_s_u[u_hit_c], z_r_min_u[u_hit_c]) + 0.5
                l_hit_c = l_hit_c[hojd_kand]
                b_hit_c = b_hit_c[hojd_kand]
            if l_hit_c.size > 0:
                inter_c = shapely.intersection(linjer_c[l_hit_c], scen.polygoner[b_hit_c])
                giltig = shapely.length(inter_c) > 1.0e-3
                if bool(np.any(giltig)):
                    l_hit_c = l_hit_c[giltig]
                    b_hit_c = b_hit_c[giltig]
                    inter_c = inter_c[giltig]
                    cent = shapely.get_coordinates(shapely.centroid(inter_c))
                    u_hit_g = np.asarray(l_hit_c, dtype=np.int64) + u_start
                    de_u = u_re_a[u_hit_g] - u_ke_a[u_hit_g]
                    dn_u = u_rn_a[u_hit_g] - u_kn_a[u_hit_g]
                    len2_u = np.maximum(de_u * de_u + dn_u * dn_u, 1.0e-12)
                    t_hit = np.clip(
                        (
                            (cent[:, 0] - u_ke_a[u_hit_g]) * de_u
                            + (cent[:, 1] - u_kn_a[u_hit_g]) * dn_u
                        )
                        / len2_u,
                        0.0,
                        1.0,
                    )
                    b_hit_i = np.asarray(b_hit_c, dtype=np.int64)
                    t_hit_f = np.asarray(t_hit, dtype=np.float64)
                    counts = u_q_starts[u_hit_g + 1] - u_q_starts[u_hit_g]
                    total_hq = int(np.sum(counts))
                    if total_hq > 0:
                        h_idx = np.repeat(np.arange(u_hit_g.shape[0], dtype=np.int64), counts)
                        c_start = np.cumsum(counts) - counts
                        pos_in_hit = np.arange(total_hq, dtype=np.int64) - np.repeat(
                            c_start, counts
                        )
                        q_hit = u_q_flat[np.repeat(u_q_starts[u_hit_g], counts) + pos_in_hit]
                        u_rep = u_hit_g[h_idx]
                        b_rep = b_hit_i[h_idx]
                        t_rep = t_hit_f[h_idx]
                        zs_rep = z_s_u[u_rep]
                        zrm_rep = z_r_mark_u[u_rep]
                        tak_rep = tak_arr[b_rep]
                        z_los = zs_rep + t_rep * (zrm_rep + mh_arr[q_hit] - zs_rep)
                        traff_b = tak_rep > z_los + 0.5
                        if bool(np.any(traff_b)):
                            q_t = q_hit[traff_b]
                            d_t = dist_u[u_rep[traff_b]]
                            t_t = t_rep[traff_b]
                            atten_b = _kurze_anderson_min_db_vec(
                                tak_rep[traff_b] - z_los[traff_b],
                                t_t * d_t,
                                (1.0 - t_t) * d_t,
                            )
                            skarmad[q_t] = True
                            np.maximum.at(skarm_atten_db, q_t, atten_b)

    # Kontrollera samtliga inre stegpunkter k = 1 .. n_steg_u - 1 (samma stegpunkter som
    # profiler_batch) för strålar som har minst en mottagare utan byggnadsskärmning.
    n_steg_u = np.maximum(1, np.ceil(dist_u / steg_m)).astype(np.int64)
    oskarmad_a = ~skarmad[aktiv_idx]
    if bool(np.any(oskarmad_a)):
        min_mh_osk_u = np.full(n_u, math.inf, dtype=np.float64)
        np.minimum.at(min_mh_osk_u, q_to_u[oskarmad_a], mh_a[oskarmad_a])
        u_behov = np.flatnonzero((n_steg_u >= 2) & np.isfinite(min_mh_osk_u))
        if u_behov.size > 0:
            z_r_min_osk_u = z_r_mark_u + min_mh_osk_u
            n_inre_b = n_steg_u[u_behov] - 1
            cum_pts = np.cumsum(n_inre_b)
            start_b = 0
            n_b = int(u_behov.shape[0])
            while start_b < n_b:
                base_pts = int(cum_pts[start_b - 1]) if start_b > 0 else 0
                end_b = int(
                    np.searchsorted(cum_pts, base_pts + _MAX_TERRANG_STEG_CHUNK, side="right")
                )
                if end_b <= start_b:
                    end_b = start_b + 1
                u_c = u_behov[start_b:end_b]
                inre_c = n_inre_b[start_b:end_b]
                m_pts = int(np.sum(inre_c))
                c_starts = np.empty(inre_c.shape[0] + 1, dtype=np.int64)
                c_starts[0] = 0
                np.cumsum(inre_c, out=c_starts[1:])
                local_u = np.repeat(u_c, inre_c)
                k_pts = (
                    np.arange(m_pts, dtype=np.int64) - np.repeat(c_starts[:-1], inre_c) + 1
                )
                t_pts = k_pts / n_steg_u[local_u]
                se_pts = np.clip(
                    u_ke_a[local_u] + t_pts * (u_re_a[local_u] - u_ke_a[local_u]),
                    scen.e_min_m,
                    scen.e_max_m,
                )
                sn_pts = np.clip(
                    u_kn_a[local_u] + t_pts * (u_rn_a[local_u] - u_kn_a[local_u]),
                    scen.n_min_m,
                    scen.n_max_m,
                )
                z_mark_pts = scen.markhojd_m(se_pts, sn_pts)
                z_los_min_pts = z_s_u[local_u] + t_pts * (
                    z_r_min_osk_u[local_u] - z_s_u[local_u]
                )
                hit_mask = z_mark_pts > z_los_min_pts + 0.5
                if bool(np.any(hit_mask)):
                    hit_u = local_u[hit_mask]
                    hit_t = t_pts[hit_mask]
                    hit_zm = z_mark_pts[hit_mask]
                    counts_h = u_q_starts[hit_u + 1] - u_q_starts[hit_u]
                    total_hq = int(np.sum(counts_h))
                    if total_hq > 0:
                        h_idx = np.repeat(np.arange(hit_u.shape[0], dtype=np.int64), counts_h)
                        c_start_h = np.cumsum(counts_h) - counts_h
                        pos_in_hit = np.arange(total_hq, dtype=np.int64) - np.repeat(
                            c_start_h, counts_h
                        )
                        q_hit = u_q_flat[np.repeat(u_q_starts[hit_u], counts_h) + pos_in_hit]
                        u_rep = hit_u[h_idx]
                        t_rep = hit_t[h_idx]
                        zm_rep = hit_zm[h_idx]
                        zs_rep = z_s_u[u_rep]
                        zrm_rep = z_r_mark_u[u_rep]
                        z_los_q = zs_rep + t_rep * (zrm_rep + mh_arr[q_hit] - zs_rep)
                        traff_t = zm_rep > z_los_q + 0.5
                        if bool(np.any(traff_t)):
                            q_t = q_hit[traff_t]
                            d_t = dist_u[u_rep[traff_t]]
                            t_t = t_rep[traff_t]
                            atten_t = _kurze_anderson_min_db_vec(
                                zm_rep[traff_t] - z_los_q[traff_t],
                                t_t * d_t,
                                (1.0 - t_t) * d_t,
                            )
                            skarmad[q_t] = True
                            np.maximum.at(skarm_atten_db, q_t, atten_t)
                start_b = end_b

    return skarmad, skarm_atten_db


def _kor_p2p_python(
    profiler: Sequence[Terrangprofil],
    vader: Vader,
    karna: str,
) -> tuple[NDArray[np.float64], int]:
    """Python-fallback för Läge 1 ``overforing_db`` (Nord2000 + TC-101327 eller Baslinje)."""
    n_p = len(profiler)
    h_ut = np.full((n_p, ANTAL_BAND), -math.inf, dtype=np.float64)
    reserv = 0
    if karna == "nord2000":
        n2k = Nord2000Karna()
        bas = BaslinjeKarna()
        for i, prof in enumerate(profiler):
            p = forenkla_terrang(prof, REGLER_TC_101327) if prof.x_m.shape[0] > 12 else prof
            try:
                h_ut[i, :] = n2k.overforing_db(p, vader)
            except (BullerFel, ValueError, ZeroDivisionError):
                reserv += 1
                h_ut[i, :] = bas.overforing_db(p, vader)
    else:
        bas = BaslinjeKarna()
        for i, prof in enumerate(profiler):
            h_ut[i, :] = bas.overforing_db(prof, vader)
    return h_ut, reserv


class _VagemissionSnabb:
    """Förberäknad vektoriserad direktivitets- och emissionsutvärdering för ``Vagemission``."""

    def __init__(
        self,
        em: Vagemission,
        forhallanden: Vagforhallanden | None,
        delhojder: tuple[float, ...],
    ) -> None:
        self._em = em
        self._forh = Vagforhallanden() if forhallanden is None else forhallanden
        self._delhojder = delhojder
        self._stoder_dir = em.stoder_direktivitet
        self._delkalla_mode = em.horisontell_verkan == "delkalla"
        self._kat_cache: dict[tuple[int, float], tuple[Any, ...]] = {}
        self._dir_spec: list[tuple[Any, ...]] | None = None
        if self._stoder_dir and em.data.direktivitet is not None:
            ddata = em.data.direktivitet
            specs: list[tuple[Any, ...]] = []
            for hojd in delhojder:
                vpost = ddata.vertikal_for_hojd(hojd)
                k_sin = np.asarray(
                    [
                        k if f == "k_sin_psi" else 0.0
                        for f, k in zip(vpost.formtyp_per_band, vpost.k_db_per_band, strict=True)
                    ],
                    dtype=np.float64,
                )
                k_1mc2 = np.asarray(
                    [
                        k if f == "k_ett_minus_cos2_psi" else 0.0
                        for f, k in zip(vpost.formtyp_per_band, vpost.k_db_per_band, strict=True)
                    ],
                    dtype=np.float64,
                )
                k_1mc = np.asarray(
                    [
                        k if f == "k_ett_minus_cos_psi" else 0.0
                        for f, k in zip(vpost.formtyp_per_band, vpost.k_db_per_band, strict=True)
                    ],
                    dtype=np.float64,
                )
                hpost = ddata.horisontell_for_hojd(hojd)
                if hpost is not None:
                    h_mask = hpost.bandmask()
                    h_form = hpost.formtyp
                    h_koeffs = hpost.koefficienter_db
                    h_typ = hpost.bullertyp
                else:
                    h_mask = None
                    h_form = ""
                    h_koeffs = ()
                    h_typ = ""
                specs.append((k_sin, k_1mc2, k_1mc, h_mask, h_form, h_koeffs, h_typ))
            self._dir_spec = specs

    def _forbered_kat_v(self, cat: int, v_km_h: float) -> tuple[Any, ...]:
        key = (cat, v_km_h)
        cached = self._kat_cache.get(key)
        if cached is not None:
            return cached
        flode_obj = Trafikflode(cat, 1.0, v_km_h)
        data_cat = self._em._kategori(cat)
        tillagg = {
            "rull": self._em.rullkorrektion_db(flode_obj, self._forh),
            "drivlina": self._em.drivlinekorrektion_db(flode_obj),
        }
        effekt_base = {
            typ: tabell.fordelning
            * 10.0 ** ((tabell.ljudeffekt_per_fordon_db(v_km_h) + tillagg[typ]) / 10.0)
            for typ, tabell in data_cat.tabeller.items()
        }
        eff_sum = sum(effekt_base[typ] for typ in BULLERTYPER)
        entry = (effekt_base, eff_sum)
        self._kat_cache[key] = entry
        return entry

    def ackumulera_energi(
        self,
        cat: int,
        v_km_h: float,
        s_idx: int,
        fi_arr: NDArray[np.float64],
        psi_arr: NDArray[np.float64],
        h_lin_3d: NDArray[np.float64],
        p3_idx: NDArray[np.int64],
        ut_e: NDArray[np.float64],
    ) -> None:
        effekt_base, eff_sum = self._forbered_kat_v(cat, v_km_h)
        n_pts = int(fi_arr.shape[0])
        if n_pts == 0:
            return
        if self._dir_spec is None:
            lw_row = eff_sum[s_idx]
            ut_e += h_lin_3d[p3_idx] @ lw_row
            return

        k_sin, k_1mc2, k_1mc, h_mask, h_form, h_koeffs, h_typ = self._dir_spec[s_idx]
        eff_s_sum = eff_sum[s_idx]
        chunk = 16_384
        for start in range(0, n_pts, chunk):
            slut = min(n_pts, start + chunk)
            fi_c = np.clip(fi_arr[start:slut], 0.0, math.pi)
            psi_c = psi_arr[start:slut]
            cos_psi = np.cos(psi_c)
            vert_db = (
                np.sin(psi_c)[:, None] * k_sin[None, :]
                + (1.0 - cos_psi * cos_psi)[:, None] * k_1mc2[None, :]
                + (1.0 - cos_psi)[:, None] * k_1mc[None, :]
            )
            if h_mask is not None:
                if h_form == "k0_plus_k1_abs_cos_fi":
                    h_ang = h_koeffs[0] + h_koeffs[1] * np.abs(np.cos(fi_c))
                else:
                    x = (math.pi / 2.0) - fi_c
                    h_ang = np.zeros_like(x)
                    x_pow = np.ones_like(x)
                    for coef in h_koeffs:
                        h_ang = h_ang + coef * x_pow
                        x_pow = x_pow * x
                hor_db = (h_ang * np.sqrt(np.maximum(cos_psi, 0.0)))[:, None] * h_mask[None, :]
            else:
                hor_db = None

            h_sub = h_lin_3d[p3_idx[start:slut]]
            if hor_db is None or self._delkalla_mode:
                dir_db = vert_db if hor_db is None else (vert_db + hor_db)
                lw_lin = eff_s_sum[None, :] * (10.0 ** (dir_db / 10.0))
                ut_e[start:slut] += np.sum(lw_lin * h_sub, axis=1)
            else:
                lw_lin = np.zeros((slut - start, ANTAL_BAND), dtype=np.float64)
                for typ in BULLERTYPER:
                    dir_db = (vert_db + hor_db) if h_typ == typ else vert_db
                    lw_lin += effekt_base[typ][s_idx][None, :] * (10.0 ** (dir_db / 10.0))
                ut_e[start:slut] += np.sum(lw_lin * h_sub, axis=1)


def _fast_filtrera_energi_batch(
    t_knots: NDArray[np.float64],
    e_knots: NDArray[np.float64],
    n_knots: NDArray[np.int64],
    tau_s: float = FAST_TIDSKONSTANT_S,
) -> NDArray[np.float64]:
    """Vektoriserad FAST-tidsvägning (IEC 61672-1) för batchade passager med <= 7 punkter."""
    n_pass, max_k = t_knots.shape
    if n_pass == 0:
        return np.zeros(0, dtype=np.float64)

    ut = np.zeros(n_pass, dtype=np.float64)
    pos_nk = n_knots > 0
    if not bool(np.any(pos_nk)):
        return ut

    last_idx = np.maximum(n_knots - 1, 0)[:, None]
    t_end = np.take_along_axis(t_knots, last_idx, axis=1)[:, 0]
    e_end = np.take_along_axis(e_knots, last_idx, axis=1)[:, 0]
    span = t_end - t_knots[:, 0]
    kort = pos_nk & ((n_knots <= 1) | (span <= 1.0e-12))
    if bool(np.any(kort)):
        k_mask = np.arange(max_k)[None, :] < n_knots[kort, None]
        ut[kort] = np.max(np.where(k_mask, e_knots[kort], -np.inf), axis=1)

    aktiva = np.flatnonzero(pos_nk & ~kort)
    if aktiva.size == 0:
        return ut

    span_a = span[aktiva]
    n_grid_a = np.minimum(
        _MAX_TIDSPUNKTER_FAST,
        np.maximum(2, np.ceil(span_a / _MIN_PASSAGE_STEG_S).astype(np.int64) + 1),
    )
    ordn_pos = np.argsort(n_grid_a, kind="mergesort")
    ordning = aktiva[ordn_pos]
    n_grid_s = n_grid_a[ordn_pos]

    chunk = 8192
    n_akt = int(ordning.shape[0])
    j_full = np.arange(_MAX_TIDSPUNKTER_FAST, dtype=np.float64)[:, None]
    k_seg_idx = np.arange(max_k - 1, dtype=np.int64)[None, :]
    for c0 in range(0, n_akt, chunk):
        c1 = min(n_akt, c0 + chunk)
        b_size = c1 - c0
        idx_c = ordning[c0:c1]
        ng_c = n_grid_s[c0:c1]
        max_ng = int(ng_c[-1])
        tk_c = t_knots[idx_c]
        ek_c = e_knots[idx_c]
        nk_c = n_knots[idx_c]
        t0_c = tk_c[:, 0]
        t_end_c = t_end[idx_c]
        e_end_c = e_end[idx_c]
        dt_c = (t_end_c - t0_c) / (ng_c - 1)
        alpha_c = np.exp(-dt_c / tau_s)

        j_idx = j_full[:max_ng]
        active_col = j_idx < ng_c[None, :]
        is_last = j_idx == (ng_c[None, :] - 1)
        t_grid = t0_c[None, :] + j_idx * dt_c[None, :]
        t_grid[is_last] = np.broadcast_to(t_end_c[None, :], t_grid.shape)[is_last]

        dts_all = tk_c[:, 1:] - tk_c[:, :-1]
        ok_seg = ((k_seg_idx + 1) < nk_c[:, None]) & (dts_all > 0.0)
        slopes = np.zeros_like(dts_all)
        slopes[ok_seg] = (ek_c[:, 1:][ok_seg] - ek_c[:, :-1][ok_seg]) / dts_all[ok_seg]

        seg_idx = np.zeros((max_ng, b_size), dtype=np.intp)
        for seg in range(1, max_k - 1):
            seg_idx += ((seg + 1) < nk_c)[None, :] & (t_grid >= tk_c[:, seg][None, :])

        flat_idx = seg_idx * b_size + np.arange(b_size, dtype=np.intp)[None, :]
        ek_flat = np.ascontiguousarray(ek_c[:, :-1].T).ravel()
        tk_flat = np.ascontiguousarray(tk_c[:, :-1].T).ravel()
        sl_flat = np.ascontiguousarray(slopes.T).ravel()
        e_grid = ek_flat[flat_idx] + sl_flat[flat_idx] * (t_grid - tk_flat[flat_idx])
        end_mask = t_grid >= t_end_c[None, :]
        e_grid[end_mask] = np.broadcast_to(e_end_c[None, :], e_grid.shape)[end_mask]
        if not bool(np.all(active_col)):
            e_grid[~active_col] = 0.0

        y = np.zeros(b_size, dtype=np.float64)
        y_max = np.zeros(b_size, dtype=np.float64)
        one_m_alpha = 1.0 - alpha_c
        tmp = np.empty(b_size, dtype=np.float64)
        for col in range(max_ng):
            np.multiply(alpha_c, y, out=y)
            np.multiply(one_m_alpha, e_grid[col], out=tmp)
            y += tmp
            np.maximum(y_max, y, out=y_max)
        ut[idx_c] = y_max

    return ut


def _snabb_terrangprofil(
    x_m: Flyttal,
    z_m: Flyttal,
    flodesresistivitet_kNsm4: Flyttal,
    rahet_m: Flyttal,
    kalla_hojd_m: float,
    mottagare_hojd_m: float,
) -> Terrangprofil:
    """Konstruerar ``Terrangprofil`` för redan batch-validerad ``Profiler``-geometri."""
    obj = object.__new__(Terrangprofil)
    set_attr = object.__setattr__
    set_attr(obj, "x_m", x_m)
    set_attr(obj, "z_m", z_m)
    set_attr(obj, "flodesresistivitet_kNsm4", flodesresistivitet_kNsm4)
    set_attr(obj, "rahet_m", rahet_m)
    set_attr(obj, "kalla_hojd_m", kalla_hojd_m)
    set_attr(obj, "mottagare_hojd_m", mottagare_hojd_m)
    return obj


def _utvardera_kandidater(
    scen: Bullerscen,
    mottagare: Sequence[Mottagare],
    xy_koord: Sequence[tuple[float, float]],
    m_till_xy: Sequence[int],
    m_re_arr: NDArray[np.float64],
    m_rn_arr: NDArray[np.float64],
    m_mh_arr: NDArray[np.float64],
    m_till_mh_i: NDArray[np.int64],
    n_mh: int,
    kand_per_mottagare: Sequence[
        Sequence[tuple[_AktivLank, list[tuple[float, float, float, float, float]]]]
    ],
    *,
    em: Vagemission,
    snabb_em: _VagemissionSnabb | None,
    a_vagn: NDArray[np.float64],
    vader_obj: Vader,
    forhallanden: Vagforhallanden | None,
    delhojder: tuple[float, ...],
    cat_sub_idx: Mapping[int, tuple[int, ...]],
    steg_m: float,
    skarm_dx_m: float,
    okand_klass: str | None,
    karna: str,
    use_rust: bool,
    aritmetiskt_medelvarde: bool,
) -> tuple[NDArray[np.float64], int]:
    """Kör profilextraktion, P2P-utbredning och FAST-integration för valda länkkandidater."""
    n_m = len(mottagare)
    unik_2d: dict[tuple[float, float, float, float], int] = {}
    u_ke: list[float] = []
    u_kn: list[float] = []
    u_me: list[float] = []
    u_mn: list[float] = []
    rensade_cache: dict[tuple[int, int], list[tuple[float, float, float, float, float, int]]] = {}

    giltiga_passager: list[
        tuple[int, _AktivLank, list[tuple[float, float, float, float, float, int]]]
    ] = []
    for m_idx, kandidater in enumerate(kand_per_mottagare):
        if not kandidater:
            continue
        xy_i = m_till_xy[m_idx]
        re, rn = xy_koord[xy_i]
        for lk, giltiga_rad in kandidater:
            c_key = (xy_i, id(lk))
            rensade = rensade_cache.get(c_key)
            if rensade is None:
                rensade = []
                r_re = round(re, 4)
                r_rn = round(rn, 4)
                for sv, ke, kn, ue, un in giltiga_rad:
                    nyckel_2d = (round(ke, 4), round(kn, 4), r_re, r_rn)
                    u_idx = unik_2d.get(nyckel_2d)
                    if u_idx is None:
                        u_idx = len(u_ke)
                        unik_2d[nyckel_2d] = u_idx
                        u_ke.append(ke)
                        u_kn.append(kn)
                        u_me.append(re)
                        u_mn.append(rn)
                    rensade.append((sv, ke, kn, ue, un, u_idx))
                rensade_cache[c_key] = rensade
            giltiga_passager.append((m_idx, lk, rensade))

    if not giltiga_passager or not u_ke:
        return np.full(n_m, np.nan, dtype=np.float64), 0

    batch = profiler_batch(
        scen,
        np.asarray(u_ke, dtype=np.float64),
        np.asarray(u_kn, dtype=np.float64),
        delhojder[0],
        np.asarray(u_me, dtype=np.float64),
        np.asarray(u_mn, dtype=np.float64),
        1.5,
        steg_m=steg_m,
        skarm_dx_m=skarm_dx_m,
        okand_klass=okand_klass,
    )

    n_u = batch.antal
    if not bool(np.all(np.isfinite(batch.z_m))):
        raise BullerFel("Terrängprofilen innehåller icke-ändliga höjder.")
    if any(kh < 0.0 for kh in delhojder) or bool(np.any(m_mh_arr < 0.0)):
        raise BullerFel("Höjd över mark får inte vara negativ.")
    geom_2d: list[tuple[Flyttal, Flyttal, Flyttal, Flyttal]] = []
    z_start = np.empty(n_u, dtype=np.float64)
    z_slut = np.empty(n_u, dtype=np.float64)
    for u_idx in range(n_u):
        p0, p1 = int(batch.start[u_idx]), int(batch.start[u_idx + 1])
        x_u = batch.x_m[p0:p1]
        z_u = batch.z_m[p0:p1]
        sig_u = batch.flodesresistivitet_kNsm4[p0 - u_idx : p1 - u_idx - 1]
        rah_u = batch.rahet_m[p0 - u_idx : p1 - u_idx - 1]
        geom_2d.append((x_u, z_u, sig_u, rah_u))
        z_start[u_idx] = float(z_u[0])
        z_slut[u_idx] = float(z_u[-1])

    n_sub = len(delhojder)
    use_p3_table = n_u * n_sub * n_mh <= _P3_TABLE_MAX_CELLS
    p3_table = np.full((n_u, n_sub, n_mh), -1, dtype=np.int64) if use_p3_table else None
    unik_3d: dict[tuple[int, int, int], int] = {}
    p3_u: list[int] = []
    p3_s: list[int] = []
    p3_mh: list[float] = []
    sub_cache: dict[tuple[int, ...], tuple[int, ...]] = {}
    for m_idx, lk, rensade in giltiga_passager:
        mh = float(m_mh_arr[m_idx])
        mh_i = int(m_till_mh_i[m_idx])
        sub_sorted = sub_cache.get(lk.kategorier)
        if sub_sorted is None:
            sub_behov: set[int] = set()
            for cat in lk.kategorier:
                sub_behov.update(cat_sub_idx[cat])
            sub_sorted = tuple(sorted(sub_behov))
            sub_cache[lk.kategorier] = sub_sorted
        if p3_table is not None:
            for _, _, _, _, _, u_idx in rensade:
                for s_idx in sub_sorted:
                    if p3_table[u_idx, s_idx, mh_i] < 0:
                        p3_table[u_idx, s_idx, mh_i] = len(p3_u)
                        p3_u.append(u_idx)
                        p3_s.append(s_idx)
                        p3_mh.append(mh)
        else:
            for _, _, _, _, _, u_idx in rensade:
                for s_idx in sub_sorted:
                    n3 = (u_idx, s_idx, mh_i)
                    if n3 not in unik_3d:
                        unik_3d[n3] = len(p3_u)
                        p3_u.append(u_idx)
                        p3_s.append(s_idx)
                        p3_mh.append(mh)

    n_3d = len(p3_u)
    h_lin_3d = np.zeros((n_3d, ANTAL_BAND), dtype=np.float64)
    antal_reserv = 0
    p2p_chunk = _MAX_PROFILER_PER_ANROP if n_3d <= 150_000 else _MAX_PROFILER_STOR_BATCH
    for start_i in range(0, n_3d, p2p_chunk):
        slut_i = min(n_3d, start_i + p2p_chunk)
        del_prof = [
            _snabb_terrangprofil(*geom_2d[p3_u[idx]], delhojder[p3_s[idx]], p3_mh[idx])
            for idx in range(start_i, slut_i)
        ]
        if use_rust:
            h_del, res_del = berakna_p2p_batch_rust(
                del_prof,
                [vader_obj],
                forenkla_tc_101327=True,
                tillat_baslinje_reserv=True,
            )
            h_del_2d = h_del[:, 0, :]
            del h_del
        else:
            h_del_2d, res_del = _kor_p2p_python(del_prof, vader_obj, karna)
        del del_prof
        antal_reserv += int(res_del)
        with np.errstate(over="ignore", invalid="ignore"):
            h_lin_3d[start_i:slut_i, :] = np.where(
                np.isfinite(h_del_2d),
                10.0 ** ((h_del_2d + a_vagn[np.newaxis, :]) / 10.0),
                0.0,
            )
        del h_del_2d
    del p3_u, p3_s, p3_mh, geom_2d, batch

    if snabb_em is not None:
        n_pass = len(giltiga_passager)
        pass_m_idx = np.empty(n_pass, dtype=np.int64)
        pass_start = np.empty(n_pass, dtype=np.int64)
        pass_len = np.empty(n_pass, dtype=np.int64)
        max_k = len(STANDARD_PASSAGE_VINKLAR_DEG)
        cat_v_passages: dict[tuple[int, float], list[int]] = {}

        pt_s_l: list[float] = []
        pt_ke_l: list[float] = []
        pt_kn_l: list[float] = []
        pt_ue_l: list[float] = []
        pt_un_l: list[float] = []
        pt_u_l: list[int] = []
        pt_m_l: list[int] = []

        cur = 0
        for p_i, (m_idx, lk, rensade) in enumerate(giltiga_passager):
            nk = len(rensade)
            if nk > max_k:
                max_k = nk
            pass_m_idx[p_i] = m_idx
            pass_start[p_i] = cur
            pass_len[p_i] = nk
            v_km_h = lk.hastighet_km_h
            for cat in lk.kategorier:
                cat_v_passages.setdefault((cat, v_km_h), []).append(p_i)
            for sv, ke, kn, ue, un, u_idx in rensade:
                pt_s_l.append(sv)
                pt_ke_l.append(ke)
                pt_kn_l.append(kn)
                pt_ue_l.append(ue)
                pt_un_l.append(un)
                pt_u_l.append(u_idx)
                pt_m_l.append(m_idx)
            cur += nk

        pt_s = np.asarray(pt_s_l, dtype=np.float64)
        pt_ke = np.asarray(pt_ke_l, dtype=np.float64)
        pt_kn = np.asarray(pt_kn_l, dtype=np.float64)
        pt_ue = np.asarray(pt_ue_l, dtype=np.float64)
        pt_un = np.asarray(pt_un_l, dtype=np.float64)
        pt_u = np.asarray(pt_u_l, dtype=np.int64)
        pt_m = np.asarray(pt_m_l, dtype=np.int64)

        de = m_re_arr[pt_m] - pt_ke
        dn = m_rn_arr[pt_m] - pt_kn
        r_hor = np.hypot(de, dn)
        r_safe = np.maximum(r_hor, 1.0e-12)
        cos_fi = np.clip((de * pt_ue + dn * pt_un) / r_safe, -1.0, 1.0)
        fi_pos = np.arccos(cos_fi)
        fi_neg = math.pi - fi_pos
        z_diff_base = z_slut[pt_u] + m_mh_arr[pt_m] - z_start[pt_u]
        psi_per_sub = [np.arctan2(z_diff_base - kh, r_safe) for kh in delhojder]
        pt_mh_i = m_till_mh_i[pt_m]

        lafmax_work = np.full(n_m, -math.inf, dtype=np.float64)
        for (cat, v_km_h), p_list in cat_v_passages.items():
            p_arr = np.asarray(p_list, dtype=np.int64)
            p_st = pass_start[p_arr]
            p_ln = pass_len[p_arr]
            n_g = int(p_arr.shape[0])
            v_m_s = v_km_h / 3.6
            s_val = standardavvikelse_lafmax_db(cat, v_km_h)
            s_korr = 0.05 * math.log(10.0) * (s_val**2) if aritmetiskt_medelvarde else 0.0
            m_g = pass_m_idx[p_arr]

            if n_g == n_pass:
                pt_sel = np.arange(cur, dtype=np.int64)
                g_st = p_st
            else:
                g_st = np.cumsum(p_ln) - p_ln
                tot_sel = int(np.sum(p_ln))
                pt_sel = np.empty(tot_sel, dtype=np.int64)
                pos = 0
                for st_v, ln_v in zip(p_st.tolist(), p_ln.tolist(), strict=True):
                    pt_sel[pos : pos + ln_v] = np.arange(st_v, st_v + ln_v, dtype=np.int64)
                    pos += ln_v

            t_sel = pt_s[pt_sel] / v_m_s
            u_sel = pt_u[pt_sel]
            mh_i_sel = pt_mh_i[pt_sel]
            sub_indices = cat_sub_idx[cat]

            p3_per_s: list[NDArray[np.int64]] = []
            for s_idx in sub_indices:
                if p3_table is not None:
                    p3_per_s.append(p3_table[u_sel, s_idx, mh_i_sel])
                else:
                    p3_per_s.append(
                        np.asarray(
                            [
                                unik_3d[(u_v, s_idx, mh_iv)]
                                for u_v, mh_iv in zip(
                                    u_sel.tolist(), mh_i_sel.tolist(), strict=True
                                )
                            ],
                            dtype=np.int64,
                        )
                    )

            full_rows = p_ln == max_k
            all_full = bool(np.all(full_rows))
            t_knots_fwd = np.empty((n_g, max_k), dtype=np.float64)
            t_knots_rev = np.empty((n_g, max_k), dtype=np.float64)
            if all_full:
                t_mat = t_sel.reshape(n_g, max_k)
                t_knots_fwd[:] = t_mat
                t_knots_rev[:] = t_mat[:, -1:] - t_mat[:, ::-1]
                gather_f = None
                short_rows: list[int] = []
            else:
                if bool(np.any(full_rows)):
                    f_idx = np.flatnonzero(full_rows)
                    gather_f = g_st[f_idx, None] + np.arange(max_k, dtype=np.int64)[None, :]
                    t_mat = t_sel[gather_f]
                    t_knots_fwd[f_idx] = t_mat
                    t_knots_rev[f_idx] = t_mat[:, -1:] - t_mat[:, ::-1]
                else:
                    f_idx = np.zeros(0, dtype=np.int64)
                    gather_f = None
                short_rows = np.flatnonzero(~full_rows).tolist()
                for row_i in short_rows:
                    st_g = int(g_st[row_i])
                    ln_g = int(p_ln[row_i])
                    seg_t = t_sel[st_g : st_g + ln_g]
                    t_knots_fwd[row_i, :ln_g] = seg_t
                    if ln_g < max_k:
                        t_knots_fwd[row_i, ln_g:] = seg_t[-1]
                    rev_t = float(seg_t[-1]) - seg_t[::-1]
                    t_knots_rev[row_i, :ln_g] = rev_t
                    if ln_g < max_k:
                        t_knots_rev[row_i, ln_g:] = rev_t[-1]

            for riktning_tecken, fi_full, t_knots_dir in (
                (1.0, fi_pos, t_knots_fwd),
                (-1.0, fi_neg, t_knots_rev),
            ):
                fi_sel = fi_full[pt_sel]
                e_sel = np.zeros(pt_sel.shape[0], dtype=np.float64)
                for s_idx, p3_sel in zip(sub_indices, p3_per_s, strict=True):
                    snabb_em.ackumulera_energi(
                        cat,
                        v_km_h,
                        s_idx,
                        fi_sel,
                        psi_per_sub[s_idx][pt_sel],
                        h_lin_3d,
                        p3_sel,
                        e_sel,
                    )

                e_knots = np.empty((n_g, max_k), dtype=np.float64)
                if all_full:
                    e_mat = e_sel.reshape(n_g, max_k)
                    e_knots[:] = e_mat if riktning_tecken > 0.0 else e_mat[:, ::-1]
                else:
                    if gather_f is not None:
                        e_mat = e_sel[gather_f]
                        e_knots[f_idx] = e_mat if riktning_tecken > 0.0 else e_mat[:, ::-1]
                    if riktning_tecken > 0.0:
                        for row_i in short_rows:
                            st_g = int(g_st[row_i])
                            ln_g = int(p_ln[row_i])
                            seg_e = e_sel[st_g : st_g + ln_g]
                            e_knots[row_i, :ln_g] = seg_e
                            if ln_g < max_k:
                                e_knots[row_i, ln_g:] = seg_e[-1]
                    else:
                        for row_i in short_rows:
                            st_g = int(g_st[row_i])
                            ln_g = int(p_ln[row_i])
                            seg_e = e_sel[st_g : st_g + ln_g][::-1]
                            e_knots[row_i, :ln_g] = seg_e
                            if ln_g < max_k:
                                e_knots[row_i, ln_g:] = seg_e[-1]

                e_max_arr = _fast_filtrera_energi_batch(t_knots_dir, e_knots, p_ln)
                pos_mask = e_max_arr > 0.0
                if bool(np.any(pos_mask)):
                    l_vals = 10.0 * np.log10(e_max_arr[pos_mask]) - s_korr
                    np.maximum.at(lafmax_work, m_g[pos_mask], l_vals)

        return np.where(np.isfinite(lafmax_work), lafmax_work, np.nan), antal_reserv

    # Reservväg för specialanpassade/mockade emission-objekt.
    lafmax_ut = np.full(n_m, np.nan, dtype=np.float64)
    floden_cache: dict[tuple[int, float], Trafikflode] = {}
    s_cache: dict[tuple[int, float], float] = {}
    lw_lin_cache: dict[tuple[int, float, float, tuple[float, ...]], NDArray[np.float64]] = {}
    for m_idx, lk, rensade in giltiga_passager:
        m = mottagare[m_idx]
        re, rn, mh = float(m.e_m), float(m.n_m), float(m.hojd_over_mark_m)
        mh_i = int(m_till_mh_i[m_idx])
        v_km_h = lk.hastighet_km_h
        v_m_s = v_km_h / 3.6
        t_arr = np.asarray([pt[0] / v_m_s for pt in rensade], dtype=np.float64)

        basta_db = lafmax_ut[m_idx]
        for cat in lk.kategorier:
            flode_key = (cat, v_km_h)
            flode_obj = floden_cache.get(flode_key)
            if flode_obj is None:
                flode_obj = Trafikflode(cat, 1.0, v_km_h)
                floden_cache[flode_key] = flode_obj
            s_val_fb = s_cache.get(flode_key)
            if s_val_fb is None:
                s_val_fb = standardavvikelse_lafmax_db(cat, v_km_h)
                s_cache[flode_key] = s_val_fb

            sub_indices = cat_sub_idx[cat]
            for riktning_tecken in (1.0, -1.0):
                e_inst = np.zeros(len(rensade), dtype=np.float64)
                for k_idx, (_, ke, kn, ue, un, u_idx) in enumerate(rensade):
                    de_v = re - ke
                    dn_v = rn - kn
                    r_hor_v = math.hypot(de_v, dn_v)
                    dir_e = riktning_tecken * ue
                    dir_n = riktning_tecken * un
                    cos_fi_v = max(
                        -1.0, min(1.0, (de_v * dir_e + dn_v * dir_n) / max(r_hor_v, 1.0e-12))
                    )
                    fi = math.acos(cos_fi_v)
                    z_r_abs = float(z_slut[u_idx]) + mh
                    z_s_base = float(z_start[u_idx])
                    psi_tuple = tuple(
                        math.atan2(z_r_abs - (z_s_base + kh), max(r_hor_v, 1.0e-12))
                        for kh in delhojder
                    )
                    lw_key = (
                        cat,
                        v_km_h,
                        round(fi, 3),
                        tuple(round(p, 3) for p in psi_tuple),
                    )
                    lw_lin = lw_lin_cache.get(lw_key)
                    if lw_lin is None:
                        lw_mat = em.ljudeffekt_per_fordon_db(
                            cat,
                            v_km_h,
                            forhallanden=forhallanden,
                            flode=flode_obj,
                            riktning=Kallriktning(fi, psi_tuple),
                        )
                        with np.errstate(over="ignore", invalid="ignore"):
                            lw_lin = np.where(np.isfinite(lw_mat), 10.0 ** (lw_mat / 10.0), 0.0)
                        lw_lin_cache[lw_key] = lw_lin
                    e_pt = 0.0
                    for s_idx in sub_indices:
                        p3_idx = (
                            int(p3_table[u_idx, s_idx, mh_i])
                            if p3_table is not None
                            else unik_3d[(u_idx, s_idx, mh_i)]
                        )
                        e_pt += float(np.dot(lw_lin[s_idx], h_lin_3d[p3_idx]))
                    e_inst[k_idx] = e_pt

                if riktning_tecken < 0.0:
                    t_dir = float(t_arr[-1]) - t_arr[::-1]
                    e_dir = e_inst[::-1]
                else:
                    t_dir = t_arr
                    e_dir = e_inst

                e_max_fast = _fast_filtrera_energi(t_dir, e_dir)
                if e_max_fast <= 0.0:
                    continue
                l_em = 10.0 * math.log10(e_max_fast)
                l_val = (
                    energimedel_till_aritmetiskt_db(l_em, s_val_fb)
                    if aritmetiskt_medelvarde
                    else l_em
                )
                if not math.isfinite(basta_db) or l_val > basta_db:
                    basta_db = l_val
        lafmax_ut[m_idx] = basta_db

    return lafmax_ut, antal_reserv


def berakna_lafmax_mottagare(
    scen: Bullerscen,
    mottagare: Sequence[Mottagare],
    vagsegment: Sequence[Mapping[str, Any]],
    *,
    maxradie_m: float = 2000.0,
    steg_m: float = 4.0,
    skarm_dx_m: float = 0.01,
    okand_klass: str | None = None,
    land: str | None = None,
    karna: str = "nord2000",
    emission: Vagemission | None = None,
    a_vagning: Flyttal | None = None,
    vader: Vader | None = None,
    max_lankar_per_mottagare: int | None = 3,
    aritmetiskt_medelvarde: bool = True,
) -> tuple[NDArray[np.float64], int]:
    """Beräknar deterministiskt ``L_AFmax`` (dB(A)) per mottagare (SP Rapport 2006:12 § 2.6).

    Returnerar ``(lafmax_dba[len(mottagare)], antal_reservbanor)``. Mottagare utan aktiv
    väglänk (``adt_fordon_dygn > 0``) inom ``maxradie_m`` får ``np.nan`` (``None`` i JSON).
    """
    n_m = len(mottagare)
    if n_m == 0:
        return np.zeros(0, dtype=np.float64), 0

    em = Vagemission() if emission is None else emission
    a_vagn = np.asarray(a_vagning_db() if a_vagning is None else a_vagning, dtype=np.float64)
    vader_obj = Vader() if vader is None else vader
    forhallanden = Vagforhallanden(land=land) if land is not None else None
    delhojder = tuple(float(h) for h in em.delkallhojder_m)
    cat_sub_idx: dict[int, tuple[int, ...]] = {
        1: tuple(i for i, h in enumerate(delhojder) if h <= 0.35),
        2: tuple(i for i, h in enumerate(delhojder) if abs(h - 0.30) > 0.05),
        3: tuple(i for i, h in enumerate(delhojder) if abs(h - 0.30) > 0.05),
    }

    lankar = _forbered_aktiva_lankar(
        scen, vagsegment, em, a_vagn, forhallanden, delhojder, cat_sub_idx
    )
    if not lankar:
        return np.full(n_m, np.nan, dtype=np.float64), 0

    # Steg 1: Generera och filtrera pass-by-punkter en gång per unik 2D-mottagarposition.
    tan_vinklar = tuple(math.tan(math.radians(v)) for v in STANDARD_PASSAGE_VINKLAR_DEG)
    xy_nyckel_till_idx: dict[tuple[float, float], int] = {}
    xy_koord: list[tuple[float, float]] = []
    m_till_xy: list[int] = []
    for m in mottagare:
        nyckel_xy = (float(m.e_m), float(m.n_m))
        xy_i = xy_nyckel_till_idx.get(nyckel_xy)
        if xy_i is None:
            xy_i = len(xy_koord)
            xy_nyckel_till_idx[nyckel_xy] = xy_i
            xy_koord.append(nyckel_xy)
        m_till_xy.append(xy_i)

    alla_ke: list[float] = []
    alla_kn: list[float] = []
    raw_kandidater: list[
        tuple[int, _AktivLank, int, int, list[tuple[float, float, float, float, float]]]
    ] = []

    for xy_i, (re, rn) in enumerate(xy_koord):
        for lk in lankar:
            d_min, s0, _, _ = _narmaste_pa_polylinje(lk, re, rn)
            if d_min > maxradie_m:
                continue
            d_eff = max(d_min, 1.0)
            s_raw = [min(max(s0 + d_eff * tv, 0.0), lk.total_langd_m) for tv in tan_vinklar]
            s_sorterade = sorted(s_raw)
            s_unika: list[float] = []
            for sv in s_sorterade:
                if not s_unika or abs(sv - s_unika[-1]) > 1.0e-3:
                    s_unika.append(sv)
            punkter_rad: list[tuple[float, float, float, float, float]] = []
            p0 = len(alla_ke)
            for sv in s_unika:
                ke, kn, ue, un = _punkt_pa_polylinje(lk, sv)
                if math.hypot(re - ke, rn - kn) < _MIN_AVSTAND_KALLA_MOTTAGARE_M:
                    continue
                punkter_rad.append((sv, ke, kn, ue, un))
                alla_ke.append(ke)
                alla_kn.append(kn)
            if punkter_rad:
                p1 = len(alla_ke)
                raw_kandidater.append((xy_i, lk, p0, p1, punkter_rad))

    if not raw_kandidater or not alla_ke:
        return np.full(n_m, np.nan, dtype=np.float64), 0

    # Filtrera bort punkter i byggnad eller utanför rastret FÖRE 7-vinkel-LOS och urval.
    alla_ke_arr = np.asarray(alla_ke, dtype=np.float64)
    alla_kn_arr = np.asarray(alla_kn, dtype=np.float64)
    alla_ok = scen.inom_raster(alla_ke_arr, alla_kn_arr) & ~scen.i_byggnad(alla_ke_arr, alla_kn_arr)
    alla_z_s_mark = np.empty(alla_ke_arr.shape[0], dtype=np.float64)
    if bool(np.any(alla_ok)):
        alla_z_s_mark[alla_ok] = scen.markhojd_m(alla_ke_arr[alla_ok], alla_kn_arr[alla_ok])

    xy_e_arr = np.clip(
        np.asarray([pt[0] for pt in xy_koord], dtype=np.float64), scen.e_min_m, scen.e_max_m
    )
    xy_n_arr = np.clip(
        np.asarray([pt[1] for pt in xy_koord], dtype=np.float64), scen.n_min_m, scen.n_max_m
    )
    z_r_mark_xy = scen.markhojd_m(xy_e_arr, xy_n_arr)

    # Spara 2D-avstånd och markhöjd vid varje överlevande pass-by-punkt för per-stråle-dz.
    xy_kandidater: list[
        list[
            tuple[
                _AktivLank,
                list[tuple[float, float, float, float, float]],
                tuple[float, ...],
                tuple[float, ...],
            ]
        ]
    ] = [[] for _ in xy_koord]
    for xy_i, lk, p0, p1, punkter_rad in raw_kandidater:
        ok_slice = alla_ok[p0:p1]
        giltiga_rad = [pt for pt, ok in zip(punkter_rad, ok_slice, strict=True) if ok]
        if giltiga_rad:
            re, rn = xy_koord[xy_i]
            r2d_rad = tuple(math.hypot(re - pt[1], rn - pt[2]) for pt in giltiga_rad)
            z_s_rad = tuple(float(v) for v in alla_z_s_mark[p0:p1][ok_slice].tolist())
            xy_kandidater[xy_i].append((lk, giltiga_rad, r2d_rad, z_s_rad))
    del raw_kandidater, alla_ke, alla_kn, alla_ke_arr, alla_kn_arr, alla_ok, alla_z_s_mark

    # Kör 7-vinkel-LOS-koll över överlevande pass-by-punkter och ranka med per-stråle-3D-avstånd.
    kand_steg1: list[list[tuple[_AktivLank, list[tuple[float, float, float, float, float]]]]] = []
    kand_rest: list[
        list[tuple[float, _AktivLank, list[tuple[float, float, float, float, float]]]]
    ] = [[] for _ in range(n_m)]
    los_behov_m: list[int] = []
    los_ke: list[float] = []
    los_kn: list[float] = []
    los_re: list[float] = []
    los_rn: list[float] = []
    los_mh: list[float] = []
    los_intervall: list[list[tuple[int, int]]] = []

    begransa = max_lankar_per_mottagare is not None and max_lankar_per_mottagare > 0
    for m_idx, m in enumerate(mottagare):
        xy_i = m_till_xy[m_idx]
        re, rn = xy_koord[xy_i]
        mh = float(m.hojd_over_mark_m)
        kands = xy_kandidater[xy_i]

        if begransa and len(kands) > 1:
            kand_ray_intervall: list[tuple[int, int]] = []
            for _, giltiga_rad, _, _ in kands:
                rq0 = len(los_ke)
                for _, ke, kn, _, _ in giltiga_rad:
                    los_ke.append(ke)
                    los_kn.append(kn)
                    los_re.append(re)
                    los_rn.append(rn)
                    los_mh.append(mh)
                kand_ray_intervall.append((rq0, len(los_ke)))
            los_behov_m.append(m_idx)
            los_intervall.append(kand_ray_intervall)
            kand_steg1.append([])
        else:
            kand_steg1.append([(lk, giltiga_rad) for lk, giltiga_rad, _, _ in kands])

    if los_behov_m and begransa:
        los_ke_arr = np.asarray(los_ke, dtype=np.float64)
        los_kn_arr = np.asarray(los_kn, dtype=np.float64)
        los_re_arr = np.asarray(los_re, dtype=np.float64)
        los_rn_arr = np.asarray(los_rn, dtype=np.float64)
        los_mh_arr = np.asarray(los_mh, dtype=np.float64)
        del los_ke, los_kn, los_re, los_rn, los_mh
        skarmad_mask, skarm_atten_db = _skarmade_kandidater_mask(
            scen,
            los_ke_arr,
            los_kn_arr,
            los_re_arr,
            los_rn_arr,
            los_mh_arr,
            max(delhojder),
            steg_m=steg_m,
        )
        del los_ke_arr, los_kn_arr, los_re_arr, los_rn_arr, los_mh_arr
        har_refraktion = vader_obj.vind_m_s != 0.0 or vader_obj.dt_dz_k_m != 0.0
        for m_idx, kand_ray_intervall in zip(los_behov_m, los_intervall, strict=True):
            xy_i = m_till_xy[m_idx]
            z_r_abs = float(z_r_mark_xy[xy_i]) + float(mottagare[m_idx].hojd_over_mark_m)
            o_skarmade: list[
                tuple[float, _AktivLank, list[tuple[float, float, float, float, float]]]
            ] = []
            skarmade: list[
                tuple[float, _AktivLank, list[tuple[float, float, float, float, float]]]
            ] = []
            for (lk, giltiga_rad, r2d_rad, z_s_rad), (rq0, rq1) in zip(
                xy_kandidater[xy_i], kand_ray_intervall, strict=True
            ):
                r_skarm = skarmad_mask[rq0:rq1]
                r_atten = skarm_atten_db[rq0:rq1]
                # Matcha _fast_filtrera_energi[_batch]: vid <= 1 giltig punkt eller tidsspann
                # <= 1e-12 s uteblir FAST-laddning (0 dB), annars begränsas den av (span + dt).
                v_m_s_rad = lk.hastighet_km_h / 3.6
                t0_rad = giltiga_rad[0][0] / v_m_s_rad
                t1_rad = giltiga_rad[-1][0] / v_m_s_rad
                span_t_rad = t1_rad - t0_rad
                if len(giltiga_rad) <= 1 or span_t_rad <= 1.0e-12 or t1_rad <= t0_rad + 1.0e-12:
                    fast_korr_rad_db = 0.0
                else:
                    n_grid_rad = min(
                        _MAX_TIDSPUNKTER_FAST,
                        max(2, math.ceil(span_t_rad / _MIN_PASSAGE_STEG_S) + 1),
                    )
                    dt_rad = span_t_rad / (n_grid_rad - 1)
                    fast_laddning_rad = max(
                        1.0 - math.exp(-(span_t_rad + dt_rad) / FAST_TIDSKONSTANT_S),
                        1.0e-12,
                    )
                    fast_korr_rad_db = 10.0 * math.log10(fast_laddning_rad)
                lw_eff = (
                    (lk.max_lw_amean_db if aritmetiskt_medelvarde else lk.max_lw_a_db)
                    + fast_korr_rad_db
                )
                min_kh = lk.min_kalla_hojd_m
                max_kh = lk.max_kalla_hojd_m
                best_ray_eff = -math.inf
                for j, att_v in enumerate(r_atten.tolist()):
                    z_s_j = z_s_rad[j]
                    z_s_min = z_s_j + min_kh
                    z_s_max = z_s_j + max_kh
                    if z_r_abs > z_s_max:
                        dz_j = z_r_abs - z_s_max
                    elif z_r_abs < z_s_min:
                        dz_j = z_s_min - z_r_abs
                    else:
                        dz_j = 0.0
                    r3_ray = math.hypot(r2d_rad[j], dz_j)
                    att_ub = 0.0 if har_refraktion else max(0.0, att_v - 5.0)
                    ray_ovre = (
                        lw_eff
                        - 10.0 * math.log10(4.0 * math.pi * max(r3_ray, 0.05) ** 2)
                        + 15.0
                        - att_ub
                    )
                    if ray_ovre > best_ray_eff:
                        best_ray_eff = ray_ovre
                if bool(np.all(r_skarm)):
                    skarmade.append((best_ray_eff, lk, giltiga_rad))
                else:
                    o_skarmade.append((best_ray_eff, lk, giltiga_rad))

            o_skarmade.sort(key=lambda item: -item[0])
            skarmade.sort(key=lambda item: -item[0])
            # Steg 1 utvärderar toppankaret och steg 2 prunar kvarvarande länkar mot eff_ovre.
            valda_meta = o_skarmade + skarmade
            kand_steg1[m_idx] = [(valda_meta[0][1], valda_meta[0][2])]
            kand_rest[m_idx] = valda_meta[1:]
        del skarmad_mask, skarm_atten_db
    del los_behov_m, los_intervall, xy_kandidater, z_r_mark_xy

    # Steg 2–5: Förbered mottagararrayer och utvärdera ankare (steg 1) före eventuellt steg 2.
    mh_nyckel_till_idx: dict[float, int] = {}
    mh_unika: list[float] = []
    m_till_mh_i = np.empty(n_m, dtype=np.int64)
    m_re_arr = np.empty(n_m, dtype=np.float64)
    m_rn_arr = np.empty(n_m, dtype=np.float64)
    m_mh_arr = np.empty(n_m, dtype=np.float64)
    for m_idx, m in enumerate(mottagare):
        mh = float(m.hojd_over_mark_m)
        m_re_arr[m_idx] = float(m.e_m)
        m_rn_arr[m_idx] = float(m.n_m)
        m_mh_arr[m_idx] = mh
        mh_i = mh_nyckel_till_idx.get(mh)
        if mh_i is None:
            mh_i = len(mh_unika)
            mh_nyckel_till_idx[mh] = mh_i
            mh_unika.append(mh)
        m_till_mh_i[m_idx] = mh_i

    lage_rust = rust_lage()
    use_rust = karna == "nord2000" and (
        lage_rust == "alltid" or (lage_rust == "auto" and rust_tillganglig())
    )
    snabb_em = (
        _VagemissionSnabb(em, forhallanden, delhojder)
        if type(em) is Vagemission and em.data.fullstandig
        else None
    )

    lafmax_1, antal_reserv = _utvardera_kandidater(
        scen,
        mottagare,
        xy_koord,
        m_till_xy,
        m_re_arr,
        m_rn_arr,
        m_mh_arr,
        m_till_mh_i,
        len(mh_unika),
        kand_steg1,
        em=em,
        snabb_em=snabb_em,
        a_vagn=a_vagn,
        vader_obj=vader_obj,
        forhallanden=forhallanden,
        delhojder=delhojder,
        cat_sub_idx=cat_sub_idx,
        steg_m=steg_m,
        skarm_dx_m=skarm_dx_m,
        okand_klass=okand_klass,
        karna=karna,
        use_rust=use_rust,
        aritmetiskt_medelvarde=aritmetiskt_medelvarde,
    )

    if not begransa:
        return lafmax_1, antal_reserv

    # Pruna dominerade kvarvarande länkar mot uppmätt ankarnivå (eff_ovre har +15 dB marginal).
    kand_steg2: list[list[tuple[_AktivLank, list[tuple[float, float, float, float, float]]]]] = [
        [] for _ in range(n_m)
    ]
    har_steg2 = False
    for m_idx, rest_lista in enumerate(kand_rest):
        if not rest_lista:
            continue
        bas_v = float(lafmax_1[m_idx])
        grans = bas_v if math.isfinite(bas_v) else -math.inf
        kvar = [(lk, rad) for eff_ovre, lk, rad in rest_lista if eff_ovre >= grans]
        if kvar:
            kand_steg2[m_idx] = kvar
            har_steg2 = True

    if not har_steg2:
        return lafmax_1, antal_reserv

    lafmax_2, res_2 = _utvardera_kandidater(
        scen,
        mottagare,
        xy_koord,
        m_till_xy,
        m_re_arr,
        m_rn_arr,
        m_mh_arr,
        m_till_mh_i,
        len(mh_unika),
        kand_steg2,
        em=em,
        snabb_em=snabb_em,
        a_vagn=a_vagn,
        vader_obj=vader_obj,
        forhallanden=forhallanden,
        delhojder=delhojder,
        cat_sub_idx=cat_sub_idx,
        steg_m=steg_m,
        skarm_dx_m=skarm_dx_m,
        okand_klass=okand_klass,
        karna=karna,
        use_rust=use_rust,
        aritmetiskt_medelvarde=aritmetiskt_medelvarde,
    )
    return np.fmax(lafmax_1, lafmax_2), antal_reserv + res_2
