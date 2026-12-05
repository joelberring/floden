"""Statisk volymbevarande Fill–Spill–Merge-fyllning på sänkgraf (T02 steg 7)."""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Mapping, Sequence
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from sankgraf.flodesvagar import STANDARD_REFERENSDJUP_M
from sankgraf.hierarki import _applicera_oppningar, bygg_sankgraf, hitta_instangda_omraden
from sankgraf.persistens import filtrera_persistens
from sankgraf.typer import (
    HAV_NOD_ID,
    MARKSLAG_BYGGNAD,
    SankGraf,
    SankGrafFel,
    SlutsankaResultat,
    StatiskFyllningResultat,
    las_brytlinjer_fran_gpkg,
    las_oppningar_fran_gpkg,
)
from testsvit.k1_io import (
    BrytlinjePost,
    OppningPost,
    las_geotiff,
    las_regn_csv,
)

_VOLYM_TOL_M3 = 1e-12


def berakna_total_regn_m(tidsserie: Sequence[tuple[float, float]]) -> float:
    """Integrerar en K4-regnserie `(tid_s, intensitet_mm_h)` till total nederbörd i meter."""
    if len(tidsserie) < 2:
        raise SankGrafFel("Regntidsserien måste innehålla minst två tidpunkter.")

    total_m = 0.0
    for idx in range(len(tidsserie) - 1):
        t0, i0 = float(tidsserie[idx][0]), float(tidsserie[idx][1])
        t1, i1 = float(tidsserie[idx + 1][0]), float(tidsserie[idx + 1][1])
        if not (
            math.isfinite(t0)
            and math.isfinite(t1)
            and math.isfinite(i0)
            and math.isfinite(i1)
        ):
            raise SankGrafFel("Regntidsserien innehåller icke-ändliga värden.")
        if t1 < t0:
            raise SankGrafFel(f"Regntidsserien är inte sorterad i tid: {t1} < {t0}.")
        if i0 < 0.0 or i1 < 0.0:
            raise SankGrafFel("Regnintensitet får inte vara negativ.")
        dt_h = (t1 - t0) / 3600.0
        medel_mm_h = 0.5 * (i0 + i1)
        total_m += (medel_mm_h * dt_h) / 1000.0
    return total_m


def _djupaste_lov_i_graf(graf: SankGraf, nod_id: int) -> int:
    curr = nod_id
    while graf.noder[curr].barn_id:
        curr = min(
            graf.noder[curr].barn_id,
            key=lambda b: (graf.noder[b].botten_rh2000, b),
        )
    return curr


def statisk_fyllning(
    graf: SankGraf,
    regn_m: float | NDArray[np.float64],
    *,
    avtappning_mm_h: float | NDArray[np.float64] | None = None,
    varaktighet_s: float | None = None,
    recipient_mask: NDArray[np.bool_] | None = None,
    extra_lov_m3: Mapping[int, float] | None = None,
) -> StatiskFyllningResultat:
    """Kör exakt volymbevarande Fill–Spill–Merge-fyllning för givet regn (meter).

    Args:
        graf: Byggd (ofiltrerad eller persistensfiltrerad) `SankGraf`.
        regn_m: Total regnmängd i meter, antingen skalär eller 2D-raster med samma
            form som `graf.mark_z`.

        avtappning_mm_h: Avtappning till ledningsnätet (mm/h per cell, skalär eller raster;
            None eller 0 = ingen). Kräver `varaktighet_s`. Varje löv tappas högst
            `Σ kapacitet × cellyta × varaktighet` av sin direkta tillrinning (regn och takvatten
            i lövets celler); överfall från andra noder tappas inte (konservativt, se
            `docs/VATTEN.md`).
        varaktighet_s: Regnets varaktighet (s), bara för avtappningen.
        extra_lov_m3: Valfritt extra vatten (m³) per lövnod, utöver regnet på cellerna
            (P1c, `sankgraf.uppstroms`: vatten från noder utan celler). None = inget (förval).

    Takvattnet (`graf.takvatten`, `sankgraf.takvatten`) flyttar regnet på byggnadscellerna till
    markcellerna utanför fasaderna innan fyllningen; utan det räknas regn på tak inte.

    Returns:
        `StatiskFyllningResultat` med djup, vattennivåer, per-nod-nivåer och volymkontroll.
    """
    hojd, bredd = graf.mark_z.shape
    z64 = np.asarray(graf.mark_z, dtype=np.float64)
    nan_mark = ~np.isfinite(z64)
    aktiv = np.asarray((graf.markslag != MARKSLAG_BYGGNAD) & (~nan_mark), dtype=np.bool_)

    eff_rec_mask: NDArray[np.bool_] | None = None
    if recipient_mask is not None:
        eff_rec_mask = np.asarray(recipient_mask, dtype=np.bool_)
        if eff_rec_mask.shape != (hojd, bredd):
            raise SankGrafFel(
                f"recipient_mask har form {eff_rec_mask.shape}, förväntade {(hojd, bredd)}."
            )
    elif graf.recipient_mask is not None:
        eff_rec_mask = np.asarray(graf.recipient_mask, dtype=np.bool_)

    hav_rec_mask: NDArray[np.bool_] | None = None
    if eff_rec_mask is not None:
        if recipient_mask is None and graf.hav_till_recipient_mask is not None:
            hav_rec_mask = np.asarray(graf.hav_till_recipient_mask, dtype=np.bool_)
        else:
            hav_rec_mask = np.asarray(aktiv & eff_rec_mask, dtype=np.bool_)

    if isinstance(regn_m, np.ndarray):
        regn_arr = np.asarray(regn_m, dtype=np.float64)
        if regn_arr.shape != (hojd, bredd):
            raise SankGrafFel(
                f"Regnraster har form {regn_arr.shape}, förväntade {(hojd, bredd)}."
            )
        if not np.all(np.isfinite(regn_arr[aktiv])) or np.any(regn_arr[aktiv] < 0.0):
            raise SankGrafFel("Regnraster innehåller NaN/Inf eller negativa värden.")
    else:
        regn_val = float(regn_m)
        if not math.isfinite(regn_val) or regn_val < 0.0:
            raise SankGrafFel(f"Regnmängd måste vara ändlig och >= 0, fick {regn_val}.")
        regn_arr = np.full((hojd, bredd), regn_val, dtype=np.float64)

    cell_area_m2 = float(graf.geo.pixelstorlek_x) * float(graf.geo.pixelstorlek_y)
    cell_vol_m3 = np.where(aktiv, regn_arr * cell_area_m2, 0.0)
    in_m3 = float(np.sum(cell_vol_m3))
    regn_mark_m3 = in_m3
    tak_mask = graf.markslag == MARKSLAG_BYGGNAD
    tak_regn = np.where(tak_mask, regn_arr, 0.0)
    if not np.all(np.isfinite(tak_regn)) or np.any(tak_regn < 0.0):
        raise SankGrafFel("Regnet på taken innehåller NaN/Inf eller negativa värden.")
    regn_tak_m3 = float(np.sum(tak_regn)) * cell_area_m2
    tak_mark_m3 = tak_ut_m3 = tak_ledning_m3 = 0.0
    tv = graf.takvatten
    if tv is not None and not tv.tom:
        tv.kontrollera_mot(graf.markslag, graf.mark_z)
        till_mark, tak_ut_m3, tak_ledning_m3 = tv.fordela(tak_regn * cell_area_m2)
        tak_mark_m3 = float(np.sum(till_mark))
        cell_vol_m3 = cell_vol_m3 + till_mark
        in_m3 = regn_mark_m3 + tak_mark_m3 + tak_ut_m3
    extra = {
        "regn_mark_m3": regn_mark_m3,
        "regn_tak_m3": regn_tak_m3,
        "takvatten": tv is not None,
        "takvatten_till_mark_m3": tak_mark_m3,
        "takvatten_ut_rand_m3": tak_ut_m3,
        "takvatten_till_ledning_m3": tak_ledning_m3,
    }
    kap_m3 = _avtappning_budget_m3(graf, aktiv, avtappning_mm_h, varaktighet_s)
    tillagg: dict[int, float] = {}
    if extra_lov_m3:
        for nid_t, v_t in extra_lov_m3.items():
            v_f = float(v_t)
            if nid_t not in graf.noder or not graf.noder[nid_t].ar_lov:
                raise SankGrafFel(f"extra_lov_m3: nod {nid_t} är inte en lövnod i grafen.")
            if not math.isfinite(v_f) or v_f < 0.0:
                raise SankGrafFel(f"extra_lov_m3: ogiltig volym {v_f} för nod {nid_t}.")
            if v_f > 0.0:
                tillagg[int(nid_t)] = tillagg.get(int(nid_t), 0.0) + v_f
        in_m3 += sum(tillagg.values())

    if not graf.noder or in_m3 == 0.0:
        noll_djup = np.zeros((hojd, bredd), dtype=np.float32)
        if bool(np.any(nan_mark)):
            noll_djup[nan_mark] = np.nan
        wse = np.asarray(graf.mark_z, dtype=np.float32).copy()
        nod_niva = {nid: n.botten_rh2000 for nid, n in graf.noder.items()}
        nod_vol = {nid: 0.0 for nid in graf.noder}
        ut_val = in_m3 if not graf.noder else 0.0
        ut_rec_tom = (
            float(np.sum(cell_vol_m3[aktiv & hav_rec_mask]))
            if (not graf.noder and hav_rec_mask is not None and in_m3 > 0.0)
            else 0.0
        )
        vol_fel = abs(in_m3 - ut_val) / in_m3 if in_m3 > 0.0 else 0.0
        return StatiskFyllningResultat(
            djup_m=noll_djup,
            vattenniva_rh2000=wse,
            nod_niva_rh2000=nod_niva,
            nod_volym_m3=nod_vol,
            in_m3=in_m3,
            lagrat_m3=0.0,
            ut_m3=ut_val,
            volymfel_rel=vol_fel,
            utflodes_celler=[],
            ut_recipient_m3=ut_rec_tom,
            **extra,  # type: ignore[arg-type]
        )

    # Initiera tillrinning per lövnod samt direkt randavrinning (HAV_NOD_ID)
    ct = graf.cell_till_nod
    hav_direkt = aktiv & (ct == HAV_NOD_ID)
    ut_m3 = float(np.sum(cell_vol_m3[hav_direkt])) + tak_ut_m3
    ut_rec_m3 = (
        float(np.sum(cell_vol_m3[hav_direkt & hav_rec_mask]))
        if hav_rec_mask is not None
        else 0.0
    )

    volym: dict[int, float] = {nid: 0.0 for nid in graf.noder}
    max_volym: dict[int, float] = {nid: n.max_volym_m3 for nid, n in graf.noder.items()}
    aktiv_nod: dict[int, bool] = {nid: n.ar_lov for nid, n in graf.noder.items()}
    mergad: dict[int, bool] = {nid: False for nid in graf.noder}

    lov_mask = aktiv & (ct >= 0)
    if np.any(lov_mask):
        lov_ids = ct[lov_mask]
        lov_vols = cell_vol_m3[lov_mask]
        unika_ids, inv_idx = np.unique(lov_ids, return_inverse=True)
        summerade = np.bincount(np.asarray(inv_idx, dtype=np.intp).ravel(), weights=lov_vols)
        for nid_np, v_np in zip(unika_ids, summerade, strict=True):
            nid = int(nid_np)
            if nid in volym:
                volym[nid] = float(v_np)
            else:
                ut_m3 += float(v_np)
    for nid_t, v_t in tillagg.items():
        volym[nid_t] += v_t
    avtappat_m3 = 0.0
    if kap_m3:
        for nid, budget in kap_m3.items():
            if nid in volym and budget > 0.0:
                tappat = min(volym[nid], budget)
                volym[nid] -= tappat
                avtappat_m3 += tappat

    def _aktiv_forfader(nid: int) -> int:
        curr = nid
        while mergad[curr]:
            forald = graf.noder[curr].forald_id
            if forald is None:
                break
            curr = forald
        return curr

    def _hitta_mottagare(kalla_id: int) -> int | None:
        raw_lov = graf.ut_lov_id.get(kalla_id)
        if raw_lov is not None and raw_lov in graf.noder:
            return _aktiv_forfader(raw_lov)
        ut_id = graf.noder[kalla_id].ut_till_id
        if ut_id is None or ut_id not in graf.noder:
            return None
        if aktiv_nod[ut_id]:
            return ut_id
        if mergad[ut_id]:
            return _aktiv_forfader(ut_id)
        lov_mal = _djupaste_lov_i_graf(graf, ut_id)
        return _aktiv_forfader(lov_mal)

    def _nod_ar_till_recipient(start_id: int) -> bool:
        curr: int | None = start_id
        sedda: set[int] = set()
        while curr is not None and curr not in sedda:
            sedda.add(curr)
            if graf.ut_till_recipient.get(curr, False):
                return True
            nod_c = graf.noder.get(curr)
            if nod_c is None:
                break
            if nod_c.ut_till_id is not None and nod_c.ut_till_id in graf.noder:
                curr = nod_c.ut_till_id
            elif nod_c.forald_id is not None and nod_c.forald_id in graf.noder:
                curr = nod_c.forald_id
            else:
                break
        return False

    # Kö av noder som överstiger (eller når) sin maxvolym
    ko: deque[int] = deque()
    i_ko: set[int] = set()

    def _ko_lagg_till(nid: int) -> None:
        if nid not in i_ko:
            i_ko.add(nid)
            ko.append(nid)

    for nid in sorted(graf.noder):
        if aktiv_nod[nid] and volym[nid] > max_volym[nid] + _VOLYM_TOL_M3:
            _ko_lagg_till(nid)

    utflodes_sedda: set[tuple[int, int]] = set()
    utflodes_celler: list[tuple[int, int]] = []
    over_hinder: dict[int, float] = {}

    max_steg = max(1000, len(graf.noder) * 50)
    steg = 0
    while ko:
        steg += 1
        if steg > max_steg:
            raise SankGrafFel("Fill–Spill–Merge konvergerade inte inom förväntat antal steg.")

        nid = ko.popleft()
        i_ko.discard(nid)
        if not aktiv_nod[nid]:
            continue

        nod = graf.noder[nid]
        v_max = max_volym[nid]
        overskott = volym[nid] - v_max

        if nod.forald_id is None:
            if overskott <= _VOLYM_TOL_M3:
                continue
            # Rotnod: svämmar över till nedströms nod eller ut ur området (HAV).
            # En slutsänka (K2/v2) "svämmar över" bara när den nått sitt hinder.
            volym[nid] = v_max
            mottagare = _hitta_mottagare(nid)
            if mottagare is None:
                ut_m3 += overskott
                if _nod_ar_till_recipient(nid):
                    ut_rec_m3 += overskott
                if nod.ar_slutsanka:
                    over_hinder[nid] = over_hinder.get(nid, 0.0) + overskott
                for rc in graf.overfall_celler.get(nid, ()):
                    if rc not in utflodes_sedda:
                        utflodes_sedda.add(rc)
                        utflodes_celler.append(rc)
            else:
                volym[mottagare] += overskott
                if volym[mottagare] > max_volym[mottagare] + _VOLYM_TOL_M3:
                    _ko_lagg_till(mottagare)
        else:
            p_id = nod.forald_id
            p_nod = graf.noder[p_id]
            syskon = [c for c in p_nod.barn_id if c != nid]
            if len(syskon) != 1:
                raise SankGrafFel(f"Föräldernod {p_id} har oväntade barn: {p_nod.barn_id}.")
            s_id = syskon[0]

            if aktiv_nod[s_id]:
                kan_slas_ihop = (
                    volym[nid] >= v_max - _VOLYM_TOL_M3
                    and volym[s_id] + max(0.0, overskott) >= max_volym[s_id] - _VOLYM_TOL_M3
                )
                if kan_slas_ihop:
                    total_v = volym[nid] + volym[s_id]
                    mergad[nid] = True
                    mergad[s_id] = True
                    aktiv_nod[nid] = False
                    aktiv_nod[s_id] = False
                    volym[nid] = v_max
                    volym[s_id] = max_volym[s_id]

                    aktiv_nod[p_id] = True
                    volym[p_id] = total_v
                    gp_id = p_nod.forald_id
                    if volym[p_id] > max_volym[p_id] + _VOLYM_TOL_M3 or (
                        gp_id is not None and volym[p_id] >= max_volym[p_id] - _VOLYM_TOL_M3
                    ):
                        _ko_lagg_till(p_id)
                elif overskott > _VOLYM_TOL_M3:
                    volym[nid] = v_max
                    volym[s_id] += overskott
            elif overskott > _VOLYM_TOL_M3:
                # Systern är en sammansatt nod vars barn ännu inte slagits ihop:
                # överskottet rinner ned i mottagande löv inuti systerns delträd.
                volym[nid] = v_max
                mottagare = _hitta_mottagare(nid)
                if mottagare is None:
                    ut_m3 += overskott
                    if _nod_ar_till_recipient(nid):
                        ut_rec_m3 += overskott
                else:
                    volym[mottagare] += overskott
                    if volym[mottagare] > max_volym[mottagare] + _VOLYM_TOL_M3:
                        _ko_lagg_till(mottagare)

    # Beräkna exakt vattennivå per aktiv nod (och ärv ned till sammanslagna barn)
    aktiv_niva: dict[int, float] = {}
    for nid, ar_aktiv in aktiv_nod.items():
        if ar_aktiv:
            nod = graf.noder[nid]
            v = volym[nid]
            aktiv_niva[nid] = nod.niva_vid_volym(v) if v > 0.0 else nod.botten_rh2000

    nod_niva_rh2000: dict[int, float] = {}
    nod_volym_m3: dict[int, float] = {}
    for nid in sorted(graf.noder):
        if aktiv_nod[nid]:
            nod_niva_rh2000[nid] = aktiv_niva[nid]
            nod_volym_m3[nid] = volym[nid]
        elif mergad[nid]:
            ctrl = _aktiv_forfader(nid)
            nod_niva_rh2000[nid] = aktiv_niva[ctrl]
            nod_volym_m3[nid] = max_volym[nid]
        else:
            # Inaktiv sammansatt förälder (barn ej sammanslagna ännu)
            barn_nivaer = [
                aktiv_niva[_aktiv_forfader(b)]
                for b in graf.noder[nid].barn_id
                if _aktiv_forfader(b) in aktiv_niva
            ]
            nod_niva_rh2000[nid] = (
                max(barn_nivaer) if barn_nivaer else graf.noder[nid].botten_rh2000
            )
            nod_volym_m3[nid] = sum(
                volym[_aktiv_forfader(lid)]
                for lid in {
                    _aktiv_forfader(lov) for lov in graf.lov_under_nod(nid)
                }
            )

    # Mappa varje cell till sin styrande aktiva nods vattennivå
    max_nod_id = max(graf.noder)
    lov_till_niva = np.full(max_nod_id + 1, -math.inf, dtype=np.float64)
    for nid, nod in graf.noder.items():
        if nod.ar_lov:
            ctrl = _aktiv_forfader(nid)
            if volym[ctrl] > 0.0:
                lov_till_niva[nid] = aktiv_niva[ctrl]

    djup_f64 = np.zeros((hojd, bredd), dtype=np.float64)
    wse_f64 = z64.copy()

    if np.any(lov_mask):
        cell_niva = lov_till_niva[ct[lov_mask]]
        cell_djup = np.maximum(0.0, cell_niva - z64[lov_mask])
        djup_f64[lov_mask] = cell_djup
        wse_f64[lov_mask] = np.where(cell_djup > 0.0, cell_niva, z64[lov_mask])

    lagrat_m3 = float(np.sum(djup_f64) * cell_area_m2)
    volymfel_rel = (
        abs(in_m3 - ut_m3 - lagrat_m3 - avtappat_m3) / in_m3 if in_m3 > 0.0 else 0.0
    )
    slutsankor, slut_mask = slutsanka_sammanstallning(
        graf, djup_f64, nod_niva_rh2000, over_hinder
    )
    # Bevara strikt NaN där mark.tif saknar höjddata (aldrig falskt torr mark 0,0 m).
    if bool(np.any(nan_mark)):
        djup_f64[nan_mark] = np.nan
        wse_f64[nan_mark] = np.nan

    return StatiskFyllningResultat(
        djup_m=np.asarray(djup_f64, dtype=np.float32),
        vattenniva_rh2000=np.asarray(wse_f64, dtype=np.float32),
        nod_niva_rh2000=nod_niva_rh2000,
        nod_volym_m3=nod_volym_m3,
        in_m3=in_m3,
        lagrat_m3=lagrat_m3,
        ut_m3=ut_m3,
        volymfel_rel=volymfel_rel,
        utflodes_celler=utflodes_celler,
        slutsankor=slutsankor,
        slutsanka_mask=slut_mask,
        avtappat_m3=avtappat_m3,
        ut_recipient_m3=ut_rec_m3,
        **extra,  # type: ignore[arg-type]
    )


def _avtappning_budget_m3(
    graf: SankGraf,
    aktiv: NDArray[np.bool_],
    avtappning_mm_h: float | NDArray[np.float64] | None,
    varaktighet_s: float | None,
) -> dict[int, float]:
    """Avtappad volym som högst per löv: Σ kapacitet (mm/h) × cellyta × varaktighet."""
    if avtappning_mm_h is None:
        return {}
    kap = np.asarray(
        np.broadcast_to(np.asarray(avtappning_mm_h, dtype=np.float64), graf.mark_z.shape),
        dtype=np.float64,
    )
    kap = np.where(np.isfinite(kap), kap, 0.0)
    if np.any(kap < 0.0):
        raise SankGrafFel("avtappning_mm_h får inte vara negativ.")
    if not np.any(kap > 0.0):
        return {}
    if varaktighet_s is None or not math.isfinite(varaktighet_s) or varaktighet_s <= 0.0:
        raise SankGrafFel(
            "Avtappning i statisk fyllning kräver regnets varaktighet (varaktighet_s > 0)."
        )
    ct = graf.cell_till_nod
    mask = aktiv & (ct >= 0) & (kap > 0.0)
    if not np.any(mask):
        return {}
    cell_area_m2 = float(graf.geo.pixelstorlek_x) * float(graf.geo.pixelstorlek_y)
    per = np.bincount(
        ct[mask], weights=kap[mask] * cell_area_m2 / 3.6e6 * float(varaktighet_s),
        minlength=int(ct.max()) + 1,
    )
    return {int(n): float(per[n]) for n in np.flatnonzero(per > 0.0)}


def slutsanka_sammanstallning(
    graf: SankGraf,
    djup_m: NDArray[np.float64] | NDArray[np.float32],
    nod_niva_rh2000: dict[int, float],
    over_hinder_m3: dict[int, float],
) -> tuple[tuple[SlutsankaResultat, ...], NDArray[np.bool_] | None]:
    """Per slutsänka: area, nivå, största djup, lagrad volym och vatten över hindret.

    Returnerar också cellmasken för slutsänkorna (None om grafen saknar slutsänkor, så att
    grafer utan slutsänkor ger samma resultat som före K2/v2).
    """
    rotter = graf.slutsankor()
    if not rotter:
        return (), None
    cell_area_m2 = float(graf.geo.pixelstorlek_x) * float(graf.geo.pixelstorlek_y)
    max_id = max(graf.noder)
    lov_till_rot = np.full(max_id + 1, -1, dtype=np.int64)
    for r in rotter:
        lov_till_rot[np.asarray(graf.lov_under_nod(r.nod_id), dtype=np.int64)] = r.nod_id
    ct = graf.cell_till_nod
    rot_per_cell = np.full(ct.shape, -1, dtype=np.int64)
    giltig = ct >= 0
    rot_per_cell[giltig] = lov_till_rot[ct[giltig]]
    mask = rot_per_cell >= 0
    djup = np.asarray(djup_m, dtype=np.float64)
    djup_andlig = np.where(np.isfinite(djup), djup, 0.0)
    ids = rot_per_cell[mask]
    antal = np.bincount(ids, minlength=max_id + 1)
    volym = np.bincount(ids, weights=djup_andlig[mask], minlength=max_id + 1) * cell_area_m2
    maxdjup = np.zeros(max_id + 1, dtype=np.float64)
    np.maximum.at(maxdjup, ids, djup_andlig[mask])
    ut = tuple(
        SlutsankaResultat(
            nod_id=r.nod_id,
            cell_antal=int(antal[r.nod_id]),
            area_m2=float(antal[r.nod_id]) * cell_area_m2,
            hinder_rh2000=float(r.hinder_rh2000 if r.hinder_rh2000 is not None else math.nan),
            niva_rh2000=float(nod_niva_rh2000.get(r.nod_id, r.botten_rh2000)),
            max_djup_m=float(maxdjup[r.nod_id]),
            volym_m3=float(volym[r.nod_id]),
            over_hinder_m3=float(over_hinder_m3.get(r.nod_id, 0.0)),
        )
        for r in rotter
    )
    return ut, np.asarray(mask, dtype=np.bool_)


def instangda_omraden_i_k1_mapp(
    k1_indata_mapp: Path | str,
) -> list[tuple[int, int, int]]:
    """Instängda markområden i en K1-ruta (efter öppningar), utan att bygga sänkgrafen.

    Samma regel som `bygg_sankgraf` (se `InstangtOmradeFel`).
    Returnerar (antal celler, rad, kolumn).
    """
    mapp = Path(k1_indata_mapp)
    mark_raw, geo = las_geotiff(mapp / "mark.tif")
    slag_raw, _ = las_geotiff(mapp / "markslag.tif")
    opp_fil = mapp / "oppningar.gpkg"
    oppningar = las_oppningar_fran_gpkg(opp_fil) if opp_fil.is_file() else []
    eff_z, eff_slag = _applicera_oppningar(
        np.asarray(mark_raw, dtype=np.float32), np.asarray(slag_raw, dtype=np.uint8), geo, oppningar
    )
    aktiv = np.asarray((eff_slag != MARKSLAG_BYGGNAD) & np.isfinite(eff_z), dtype=np.bool_)
    rec_fil = mapp / "recipient.tif"
    rec_mask: NDArray[np.bool_] | None = None
    if rec_fil.is_file():
        rec_raw, _ = las_geotiff(rec_fil)
        rec_mask = np.asarray((rec_raw > 0) & (rec_raw != 255), dtype=np.bool_)
    return hitta_instangda_omraden(aktiv, recipient_mask=rec_mask)


def kor_statisk_k1_mapp(
    k1_indata_mapp: Path | str,
    regn_csv: Path | str | None = None,
    regn_m: float | None = None,
    persistens_faktor: float | None = None,
    *,
    applicera_brytlinjer: bool = True,
    applicera_oppningar: bool = True,
    referensdjup_m: float = STANDARD_REFERENSDJUP_M,
    takvatten: bool = True,
    takvatten_andel_ledning: float = 0.0,
    avtappning_mm_h: float | NDArray[np.float64] | None = None,
    varaktighet_s: float | None = None,
) -> tuple[SankGraf, StatiskFyllningResultat]:
    """Läser en K1-indatamapp + K4 `regn.csv`, bygger sänkgraf och kör statisk fyllning.

    `takvatten` (standard på, Joels beslut 2026-11-22): regn på byggnader avrinner till marken
    enligt `sankgraf.takvatten` (byggnader ur `byggnader.gpkg` om rutan är K1 v2). Den
    returnerade grafen bär fördelningen (`graf.takvatten`). Avtappning: se `statisk_fyllning`;
    utan `varaktighet_s` används regnseriens längd när regnet läses ur `regn.csv`.
    """
    mapp = Path(k1_indata_mapp)
    if not mapp.is_dir():
        raise SankGrafFel(f"K1-indatamapp saknas: {mapp}")

    mark_raw, geo = las_geotiff(mapp / "mark.tif")
    osak_raw, _ = las_geotiff(mapp / "osakerhet.tif")
    slag_raw, _ = las_geotiff(mapp / "markslag.tif")

    mark_z = np.asarray(mark_raw, dtype=np.float32)
    osakerhet_z = np.asarray(osak_raw, dtype=np.float32)
    markslag = np.asarray(slag_raw, dtype=np.uint8)

    brytlinjer: list[BrytlinjePost] = []
    bryt_fil = mapp / "brytlinjer.gpkg"
    if applicera_brytlinjer and bryt_fil.is_file():
        brytlinjer = las_brytlinjer_fran_gpkg(bryt_fil)

    oppningar: list[OppningPost] = []
    opp_fil = mapp / "oppningar.gpkg"
    if applicera_oppningar and opp_fil.is_file():
        oppningar = las_oppningar_fran_gpkg(opp_fil)

    rec_fil = mapp / "recipient.tif"
    rec_mask: NDArray[np.bool_] | None = None
    if rec_fil.is_file():
        rec_raw, _ = las_geotiff(rec_fil)
        rec_mask = np.asarray((rec_raw > 0) & (rec_raw != 255), dtype=np.bool_)

    if regn_m is not None:
        total_regn_m = float(regn_m)
    else:
        regn_fil = Path(regn_csv) if regn_csv is not None else (mapp / "regn.csv")
        tidsserie = las_regn_csv(regn_fil)
        total_regn_m = berakna_total_regn_m(tidsserie)
        if varaktighet_s is None:
            varaktighet_s = float(tidsserie[-1][0]) - float(tidsserie[0][0])

    graf = bygg_sankgraf(
        mark_z,
        osakerhet_z,
        markslag,
        geo,
        brytlinjer=brytlinjer,
        oppningar=oppningar,
        referensdjup_m=referensdjup_m,
        recipient_mask=rec_mask,
    )
    if persistens_faktor is not None:
        graf = filtrera_persistens(graf, faktor=persistens_faktor)
    if takvatten:
        from sankgraf.takvatten import med_takvatten_graf

        graf = med_takvatten_graf(graf, mapp, andel_ledning=takvatten_andel_ledning)

    resultat = statisk_fyllning(
        graf, total_regn_m, avtappning_mm_h=avtappning_mm_h, varaktighet_s=varaktighet_s
    )
    return graf, resultat
