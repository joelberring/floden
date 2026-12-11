# Copyright (C) Floden-projektet. Licens: GPL-3.0-or-later.
"""Korsvalidering av ``buller.skiss``, ``buller.vaxel`` och ``buller.nord2000.snabblage``.

Kör enstaka trådar mot egen ``Nord2000Karna`` (``lage="full"``, ``nord2000_konform=False``)
utan några RL 18-18-facitvärden:
  (a) Syntetiskt kvarter: öppen gata, gaturum, sluten gård och bullerskärm före/efter.
  (b) Öppet Göteborgsblock: ``exempel/goteborg_haga_nya_allen`` med ÅMVD-trafik och
      skärm-/kvartersscenario före/efter.

Körning:
    OMP_NUM_THREADS=1 PYTHONPATH=src .venv/bin/python tools/validera_buller_skiss.py
"""

from __future__ import annotations

import argparse
import json
import math
import os
import resource
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Tvinga en trådad BLAS/OMP innan numpy/scipy laddas om ej redan satt.
for _var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_var, "1")

import numpy as np  # noqa: E402
import shapely  # noqa: E402
from numpy.typing import NDArray  # noqa: E402

from buller.emission.modell import Trafikflode, Vagemission  # noqa: E402
from buller.losare_k21 import (  # noqa: E402
    _forbered_byggnader_for_raster,
    _klipp_vag_till_raster,
    _rensa_overlappande_byggnader,
    _skarm_till_byggnader,
    _SkarmLinje,
)
from buller.nord2000.snabblage import (  # noqa: E402
    STANDARD_VADER_SKISS,
    berakna_punkter_nord2000,
)
from buller.scen.bullerscen import Bullerscen, Vag  # noqa: E402
from buller.scen.k1v2 import _byggnader  # noqa: E402
from buller.scen.kallsegment import dela_vagar  # noqa: E402
from buller.skiss import kor_skiss, rensa_operator_cache  # noqa: E402
from buller.typer import Byggnad, Kallsegment, Mottagare  # noqa: E402
from buller.vaxel import (  # noqa: E402
    SkissFasadResultat,
    valj_kritiska_punkter,
)
from karna.geometri.fasad import fasadpunkter  # noqa: E402
from karna.geometri.lasa import las_byggnader  # noqa: E402
from karna.geometri.mosaik import bygg_ytmosaik  # noqa: E402

REPO_ROT = Path(__file__).resolve().parents[1]
PERIOD_DYGN_S = 86_400.0


@dataclass(frozen=True)
class FelMatning:
    antal: int
    rmse_db: float | None
    median_abs_db: float | None
    p95_abs_db: float | None
    bias_db: float | None


def _berakna_fel(pred: NDArray[np.float64], ref: NDArray[np.float64]) -> FelMatning:
    gilt = np.isfinite(pred) & np.isfinite(ref)
    if not bool(np.any(gilt)):
        return FelMatning(0, None, None, None, None)
    diff = pred[gilt] - ref[gilt]
    abs_d = np.abs(diff)
    return FelMatning(
        antal=int(diff.size),
        rmse_db=round(float(np.sqrt(np.mean(diff * diff))), 3),
        median_abs_db=round(float(np.median(abs_d)), 3),
        p95_abs_db=round(float(np.percentile(abs_d, 95.0)), 3),
        bias_db=round(float(np.mean(diff)), 3),
    )


def _rss_mb() -> float:
    raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return float(raw) / (1024.0 * 1024.0) if sys.platform == "darwin" else float(raw) / 1024.0


def _bygg_kallor_och_lw(
    scen: Bullerscen,
    vagsegment: Sequence[Mapping[str, Any]],
    *,
    max_langd_m: float = 25.0,
) -> tuple[list[Kallsegment], NDArray[np.float64]]:
    em = Vagemission()
    delkallhojder = em.delkallhojder_m
    vag_spec = {(str(s["id"]).strip(), int(s.get("korfalt", 0))): s for s in vagsegment}
    delar = dela_vagar(scen.vagar, max_langd_m=max_langd_m)
    kallor: list[Kallsegment] = []
    lw_rader: list[NDArray[np.float64]] = []
    for vd in delar:
        spec = vag_spec[(vd.vag_id, vd.korfalt)]
        adt = float(spec["adt_fordon_dygn"])
        if adt <= 0.0:
            continue
        hast = float(spec["hastighet_km_h"])
        tung = float(spec["andel_tung_pct"]) / 100.0
        trafik: list[Trafikflode] = []
        if adt * (1.0 - tung) > 0.0:
            trafik.append(Trafikflode(1, adt * (1.0 - tung), hast))
        if adt * tung > 0.0:
            trafik.append(Trafikflode(3, adt * tung, hast))
        lw = em.ljudeffekt_db(trafik, vd.langd_m, PERIOD_DYGN_S, delkallhojder)
        for hi, h_m in enumerate(delkallhojder):
            rad = lw[hi, :]
            if not bool(np.any(np.isfinite(rad))):
                continue
            kallor.append(
                Kallsegment(
                    id=len(kallor),
                    e_m=vd.mitt_e_m,
                    n_m=vd.mitt_n_m,
                    hojd_over_mark_m=float(h_m),
                    langd_m=vd.langd_m,
                    vag_id=vd.vag_id,
                    korfalt=vd.korfalt,
                )
            )
            lw_rader.append(rad)
    lw_arr = np.vstack(lw_rader) if lw_rader else np.zeros((0, 27), dtype=np.float64)
    return kallor, lw_arr


def _klassificera_fasad(fp: SkissFasadResultat) -> str:
    if fp.antal_omslutande_riktningar >= 3 or fp.skarmdampning_db > 15.0:
        return "skarmad_gard"
    if fp.skarmdampning_db >= 5.0:
        return "halvskarmad"
    return "exponerad"


def _vaxel_recall(
    fasad_res: Sequence[SkissFasadResultat],
    n2k_db: NDArray[np.float64],
    valda_ids: set[str],
    riktvarde_db: float,
) -> tuple[int, int, float | None]:
    """Andel punkter där Nord2000 >= riktvärde som fångas av skiss/växel."""
    tot_over = 0
    fangade = 0
    for fp, ref_v in zip(fasad_res, n2k_db.tolist(), strict=True):
        if not math.isfinite(ref_v) or ref_v < riktvarde_db:
            continue
        tot_over += 1
        # Fångad om växeln väljer punkten ELLER om skiss själv entydigt klassar den >= riktvärdet
        # (dvs L_min >= riktvarde -> säkert överskriden). Avklippta NARA_RIKTVARDE räknas INTE.
        if fp.fasadpunkt_id in valda_ids or fp.ljudniva_min_dba >= riktvarde_db:
            fangade += 1
    recall = round(100.0 * fangade / tot_over, 2) if tot_over > 0 else None
    return tot_over, fangade, recall


def _bygg_syntetiskt_kvarter(
    *, med_skarm: bool
) -> tuple[Bullerscen, list[dict[str, Any]], list[Mottagare]]:
    """Bygger syntetiskt kvarter: öppen gata, gaturum, sluten gård + ev. bullerskärm."""
    nx, ny, cell_m = 48, 48, 5.0  # 240 x 240 m
    ms = np.full((ny, nx), 4, dtype=np.uint8)  # gräs som bas
    # Hårdgjord gata (n = 45..75 m -> rad 33..39, samt tvärgata e = 180..205 m)
    ms[32:39, :] = 1
    ms[:, 36:41] = 1

    byggnader: list[Byggnad] = [
        # 1. Öppen gata: fristående hus norr om huvudgatan
        Byggnad(
            id="oppen_norr",
            e_m=np.array([25.0, 65.0, 65.0, 25.0]),
            n_m=np.array([80.0, 80.0, 96.0, 96.0]),
            tak_rh2000_m=12.0,
        ),
        # 2. Gaturum: två motstående byggnader på ömse sidor om huvudgatan
        Byggnad(
            id="gaturum_norr",
            e_m=np.array([80.0, 130.0, 130.0, 80.0]),
            n_m=np.array([74.0, 74.0, 90.0, 90.0]),
            tak_rh2000_m=15.0,
        ),
        Byggnad(
            id="gaturum_soder",
            e_m=np.array([80.0, 130.0, 130.0, 80.0]),
            n_m=np.array([30.0, 30.0, 46.0, 46.0]),
            tak_rh2000_m=15.0,
        ),
        # 3. Sluten gård (4 sammanhängande flyglar runt innegård e=150..170, n=84..104)
        Byggnad(
            id="gard_s",
            e_m=np.array([142.0, 178.0, 178.0, 142.0]),
            n_m=np.array([76.0, 76.0, 84.0, 84.0]),
            tak_rh2000_m=14.0,
        ),
        Byggnad(
            id="gard_n",
            e_m=np.array([142.0, 178.0, 178.0, 142.0]),
            n_m=np.array([104.0, 104.0, 112.0, 112.0]),
            tak_rh2000_m=14.0,
        ),
        Byggnad(
            id="gard_v",
            e_m=np.array([142.0, 150.0, 150.0, 142.0]),
            n_m=np.array([84.0, 84.0, 104.0, 104.0]),
            tak_rh2000_m=14.0,
        ),
        Byggnad(
            id="gard_o",
            e_m=np.array([170.0, 178.0, 178.0, 170.0]),
            n_m=np.array([84.0, 84.0, 104.0, 104.0]),
            tak_rh2000_m=14.0,
        ),
    ]
    if med_skarm:
        byggnader.append(
            Byggnad(
                id="bullerskarm_1",
                e_m=np.array([20.0, 72.0, 72.0, 20.0]),
                n_m=np.array([69.0, 69.0, 69.3, 69.3]),
                tak_rh2000_m=3.5,
            )
        )

    vag_dicts: list[dict[str, Any]] = [
        {
            "id": "huvudgata",
            "koordinater": [[10.0, 60.0], [230.0, 60.0]],
            "adt_fordon_dygn": 12_000.0,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 10.0,
        },
        {
            "id": "tvargata",
            "koordinater": [[192.0, 15.0], [192.0, 225.0]],
            "adt_fordon_dygn": 4_000.0,
            "hastighet_km_h": 40.0,
            "andel_tung_pct": 8.0,
        },
    ]
    vagar = tuple(
        Vag(
            id=str(v["id"]),
            e_m=np.asarray([c[0] for c in v["koordinater"]], dtype=np.float64),
            n_m=np.asarray([c[1] for c in v["koordinater"]], dtype=np.float64),
        )
        for v in vag_dicts
    )
    scen = Bullerscen(
        terrang_rh2000_m=np.zeros((ny, nx), dtype=np.float64),
        markslag=ms,
        e_min_m=0.0,
        n_max_m=float(ny * cell_m),
        cell_m=cell_m,
        byggnader=tuple(byggnader),
        vagar=vagar,
    )

    # Utvärderingspunkter längs byggnadsfasader (0.5 m ut) + gårdspunkter (1.5 m)
    mott: list[Mottagare] = []

    def _lagg_mott(
        e: float, n: float, h: float, bid: str | None, van: int | None, az: float | None
    ) -> None:
        mott.append(
            Mottagare(
                id=len(mott) + 1,
                e_m=e,
                n_m=n,
                hojd_over_mark_m=h,
                byggnad_id=bid,
                vaning=van,
                fasadnormal_deg=az,
            )
        )

    # Exponerade & skärmade punkter runt oppen_norr (även bakom bullerskärmen)
    for x in (30.0, 40.0, 50.0, 60.0):
        _lagg_mott(x, 79.5, 2.0, "oppen_norr", 1, 180.0)
        _lagg_mott(x, 96.5, 2.0, "oppen_norr", 1, 0.0)
    _lagg_mott(24.5, 88.0, 2.0, "oppen_norr", 1, 270.0)
    _lagg_mott(65.5, 88.0, 2.0, "oppen_norr", 1, 90.0)

    # Gaturum
    for x in (90.0, 105.0, 120.0):
        _lagg_mott(x, 73.5, 2.0, "gaturum_norr", 1, 180.0)
        _lagg_mott(x, 90.5, 2.0, "gaturum_norr", 1, 0.0)
        _lagg_mott(x, 46.5, 2.0, "gaturum_soder", 1, 0.0)
        _lagg_mott(x, 29.5, 2.0, "gaturum_soder", 1, 180.0)

    # Sluten gård (exponerad utsida + innegårdsfasader + gårdspunkt)
    for x in (152.0, 160.0, 168.0):
        _lagg_mott(x, 75.5, 2.0, "gard_s", 1, 180.0)
        _lagg_mott(x, 84.5, 2.0, "gard_s", 1, 0.0)
        _lagg_mott(x, 103.5, 2.0, "gard_n", 1, 180.0)
    _lagg_mott(160.0, 94.0, 1.5, None, None, None)

    return scen, vag_dicts, mott


def valdera_syntetiskt_kvarter() -> dict[str, Any]:
    rensa_operator_cache()
    scen_f, vag_dicts, mott = _bygg_syntetiskt_kvarter(med_skarm=False)
    scen_e, _, _ = _bygg_syntetiskt_kvarter(med_skarm=True)

    # Skiss före och efter
    sk_f = kor_skiss(
        scen_f, vag_dicts, fasad_mottagare=mott, raster_cell_m=10.0, anvand_cache=False
    )
    sk_e = kor_skiss(
        scen_e, vag_dicts, fasad_mottagare=mott, raster_cell_m=10.0, anvand_cache=False
    )

    # Växel + Nord2000 oktav-hybrid
    t_hyb0 = time.perf_counter()
    sk_h = kor_skiss(
        scen_f, vag_dicts, fasad_mottagare=mott, raster_cell_m=10.0, anvand_cache=False
    )
    urval = valj_kritiska_punkter(sk_h.fasadresultat, riktvarden_db=(55.0, 60.0), max_punkter=500)
    kallor_f, lw_f = _bygg_kallor_och_lw(scen_f, vag_dicts, max_langd_m=10.0)
    mott_by_id = {fp.fasadpunkt_id: m for fp, m in zip(sk_h.fasadresultat, mott, strict=True)}
    valda_mott = [mott_by_id[fid] for fid in urval.valda_ids]
    _ = berakna_punkter_nord2000(
        scen_f,
        valda_mott,
        kallor_f,
        lw_f,
        lage="oktav",
        vaderklasser=(STANDARD_VADER_SKISS,),
        steg_m=4.0,
    )
    hybrid_tid_s = round(time.perf_counter() - t_hyb0, 3)

    # Referens: full Nord2000Karna på alla mottagare före och efter
    n2k_f = berakna_punkter_nord2000(
        scen_f, mott, kallor_f, lw_f, lage="full", vaderklasser=(STANDARD_VADER_SKISS,), steg_m=4.0
    )
    kallor_e, lw_e = _bygg_kallor_och_lw(scen_e, vag_dicts, max_langd_m=10.0)
    n2k_e = berakna_punkter_nord2000(
        scen_e, mott, kallor_e, lw_e, lage="full", vaderklasser=(STANDARD_VADER_SKISS,), steg_m=4.0
    )

    pred_f = np.asarray([fp.laeq_dba for fp in sk_f.fasadresultat], dtype=np.float64)
    pred_e = np.asarray([fp.laeq_dba for fp in sk_e.fasadresultat], dtype=np.float64)
    ref_f = n2k_f.niva_a_db
    ref_e = n2k_e.niva_a_db

    klasser = [_klassificera_fasad(fp) for fp in sk_f.fasadresultat]
    per_typ: dict[str, Any] = {}
    for typ in ("exponerad", "halvskarmad", "skarmad_gard", "totalt"):
        mask = (
            np.ones(len(klasser), dtype=bool)
            if typ == "totalt"
            else np.asarray([k == typ for k in klasser])
        )
        fm = _berakna_fel(pred_f[mask], ref_f[mask])
        per_typ[typ] = fm.__dict__

    # Före/efter ΔL bakom skärmen (oppen_norr syd-fasad, index 0,2,4,6)
    bakom_idx = np.array([0, 2, 4, 6], dtype=np.int64)
    dl_pred = pred_e[bakom_idx] - pred_f[bakom_idx]
    dl_ref = ref_e[bakom_idx] - ref_f[bakom_idx]
    dl_fel = _berakna_fel(dl_pred, dl_ref)

    valda_set = set(urval.valda_ids)
    tot55, fang55, rec55 = _vaxel_recall(sk_f.fasadresultat, ref_f, valda_set, 55.0)
    tot60, fang60, rec60 = _vaxel_recall(sk_f.fasadresultat, ref_f, valda_set, 60.0)

    return {
        "scen": "syntetiskt_kvarter",
        "antal_punkter": len(mott),
        "antal_reservbanor_nord2000": n2k_f.antal_reservbanor,
        "skiss_tid_s": sk_f.kortid_s,
        "skiss_ram_mb": sk_f.topp_ram_mb,
        "hybrid_tid_s": hybrid_tid_s,
        "hybrid_valda_punkter": len(urval.valda),
        "per_fasadtyp": per_typ,
        "skarm_delta_l": dl_fel.__dict__,
        "vaxel_recall_55_dba": {"tot_over": tot55, "fangade": fang55, "recall_pct": rec55},
        "vaxel_recall_60_dba": {"tot_over": tot60, "fangade": fang60, "recall_pct": rec60},
    }


def _bygg_haga_scen(
    *, med_forslag: bool = False
) -> tuple[Bullerscen, list[dict[str, Any]], list[Mottagare]]:
    haga_rot = REPO_ROT / "exempel" / "goteborg_haga_nya_allen"
    ruta_mapp = next((haga_rot / "indata" / "k1").iterdir())
    traf_data = json.loads((haga_rot / "indata" / "trafiksegment.json").read_text(encoding="utf-8"))

    cell_m = 10.0
    mos = bygg_ytmosaik([ruta_mapp], cell_m)
    # Beskär till Hagas kärna [-209960, 6413580, -209560, 6413980]
    ux0, uy0, ux1, uy1 = -209960.0, 6413580.0, -209560.0, 6413980.0
    n_rad, n_kol = mos.form
    c0 = max(0, int(math.floor((ux0 - mos.x_min_m) / cell_m)))
    c1 = min(n_kol, int(math.ceil((ux1 - mos.x_min_m) / cell_m)))
    r0 = max(0, int(math.floor((mos.y_max_m - uy1) / cell_m)))
    r1 = min(n_rad, int(math.ceil((mos.y_max_m - uy0) / cell_m)))
    terrang = np.ascontiguousarray(mos.terrang_rh2000_m[r0:r1, c0:c1])
    markslag = np.ascontiguousarray(mos.markslag[r0:r1, c0:c1])
    e_min_m = mos.x_min_m + c0 * cell_m
    n_max_m = mos.y_max_m - r0 * cell_m
    nr_k, nk_k = terrang.shape
    e_max_m = e_min_m + nk_k * cell_m
    n_min_m = n_max_m - nr_k * cell_m

    bps = las_byggnader(ruta_mapp)
    byggs, _, _ = _byggnader(bps, "dela")
    byggs, _ = _rensa_overlappande_byggnader(byggs)
    byggs, _ = _forbered_byggnader_for_raster(byggs, terrang, e_min_m, n_max_m, cell_m)

    if med_skarm_och_nybygg := med_forslag:
        _ = med_skarm_och_nybygg
        ny_b = Byggnad(
            id="haga_ny_byggnad_1",
            e_m=np.array([-209800.0, -209780.0, -209780.0, -209800.0]),
            n_m=np.array([6413745.0, 6413745.0, 6413765.0, 6413765.0]),
            tak_rh2000_m=float(np.mean(terrang)) + 15.0,
        )
        bygg_poly = [shapely.Polygon(np.column_stack([b.e_m, b.n_m])) for b in [*byggs, ny_b]]
        skarm_h, _ = _skarm_till_byggnader(
            [
                _SkarmLinje(
                    skarm_id="haga_skarm_nya_allen",
                    koordinater=((-209850.0, 6413865.0), (-209720.0, 6413865.0)),
                    hojd_m=3.0,
                    tjocklek_m=0.2,
                    reflektionsforlust_db=1.0,
                )
            ],
            terrang,
            e_min_m,
            n_max_m,
            cell_m,
            bygg_poly,
            befintliga_idn=frozenset(b.id for b in [*byggs, ny_b]),
        )
        alla_hinder, _ = _rensa_overlappande_byggnader([*byggs, ny_b, *skarm_h])
    else:
        alla_hinder = byggs

    vag_dicts: list[dict[str, Any]] = []
    vagar: list[Vag] = []
    for seg in traf_data["segment"]:
        delar, _ = _klipp_vag_till_raster(seg["koordinater"], e_min_m, n_min_m, e_max_m, n_max_m)
        for di, (ve, vn) in enumerate(delar):
            vid = str(seg["id"]) if len(delar) == 1 else f"{seg['id']}#{di}"
            vagar.append(Vag(id=vid, e_m=ve, n_m=vn))
            vag_dicts.append(
                {
                    "id": vid,
                    "koordinater": list(zip(ve.tolist(), vn.tolist(), strict=True)),
                    "adt_fordon_dygn": float(seg["adt_fordon_dygn"]),
                    "hastighet_km_h": float(seg["hastighet_km_h"]),
                    "andel_tung_pct": float(seg["andel_tung_pct"]),
                }
            )

    scen = Bullerscen(
        terrang_rh2000_m=terrang,
        markslag=markslag,
        e_min_m=e_min_m,
        n_max_m=n_max_m,
        cell_m=cell_m,
        byggnader=tuple(alla_hinder),
        vagar=tuple(vagar),
    )

    fp = fasadpunkter([ruta_mapp], steg_m=20.0, vaningshojd_m=3.0)
    fe = fp.e_m + fp.normal_e * 0.5
    fn = fp.n_m + fp.normal_n * 0.5
    inom = scen.inom_raster(fe, fn) & (fp.vaning == 1)
    i_b = np.zeros(fe.shape, dtype=bool)
    if scen.byggnader and bool(inom.any()):
        i_b[inom] = scen.i_byggnad(fe[inom], fn[inom])
    mott: list[Mottagare] = []
    for idx in np.flatnonzero(inom & ~i_b).tolist():
        mott.append(
            Mottagare(
                id=len(mott) + 1,
                e_m=float(fe[idx]),
                n_m=float(fn[idx]),
                hojd_over_mark_m=float(fp.hojd_over_mark_m[idx]),
                byggnad_id=str(fp.byggnad_id[idx]),
                vaning=int(fp.vaning[idx]),
                fasadnormal_deg=float(fp.normal_azimut_grader[idx]),
            )
        )
    return scen, vag_dicts, mott


def valdera_goteborg_haga(*, max_ref_punkter: int = 120) -> dict[str, Any]:
    rensa_operator_cache()
    scen_f, vag_f, mott_f = _bygg_haga_scen(med_forslag=False)

    # Full skiss på hela Haga (raster 20 m / <= 400 celler + alla 700 K11-fasadpunkter)
    rss_fore = _rss_mb()
    sk_f = kor_skiss(scen_f, vag_f, fasad_mottagare=mott_f, raster_cell_m=20.0, anvand_cache=False)
    rss_skiss = _rss_mb()

    # Hybrid: skiss + växel + Nord2000 oktav
    t_hyb0 = time.perf_counter()
    urval = valj_kritiska_punkter(sk_f.fasadresultat, riktvarden_db=(55.0, 60.0), max_punkter=500)
    kallor_f, lw_f = _bygg_kallor_och_lw(scen_f, vag_f)
    mott_by_id = {fp.fasadpunkt_id: m for fp, m in zip(sk_f.fasadresultat, mott_f, strict=True)}
    valda_mott = [mott_by_id[fid] for fid in urval.valda_ids]
    n2k_okt = berakna_punkter_nord2000(
        scen_f,
        valda_mott,
        kallor_f,
        lw_f,
        lage="oktav",
        vaderklasser=(STANDARD_VADER_SKISS,),
        steg_m=4.0,
    )
    hybrid_tid_s = round(sk_f.kortid_s + (time.perf_counter() - t_hyb0), 3)
    rss_hybrid = _rss_mb()

    scen_e, vag_e, _ = _bygg_haga_scen(med_forslag=True)
    sk_e = kor_skiss(scen_e, vag_e, fasad_mottagare=mott_f, raster_cell_m=20.0, anvand_cache=False)

    # Korsvalideringsurval mot full Nord2000Karna (deterministiskt strid urval)
    steg_ref = max(1, len(mott_f) // max_ref_punkter)
    ref_indices = list(range(0, len(mott_f), steg_ref))[:max_ref_punkter]
    ref_mott = [mott_f[i] for i in ref_indices]
    ref_sk_f = [sk_f.fasadresultat[i] for i in ref_indices]
    ref_sk_e = [sk_e.fasadresultat[i] for i in ref_indices]

    n2k_full_f = berakna_punkter_nord2000(
        scen_f,
        ref_mott,
        kallor_f,
        lw_f,
        lage="full",
        vaderklasser=(STANDARD_VADER_SKISS,),
        steg_m=4.0,
    )
    kallor_e, lw_e = _bygg_kallor_och_lw(scen_e, vag_e)
    n2k_full_e = berakna_punkter_nord2000(
        scen_e,
        ref_mott,
        kallor_e,
        lw_e,
        lage="full",
        vaderklasser=(STANDARD_VADER_SKISS,),
        steg_m=4.0,
    )

    pred_f = np.asarray([fp.laeq_dba for fp in ref_sk_f], dtype=np.float64)
    pred_e = np.asarray([fp.laeq_dba for fp in ref_sk_e], dtype=np.float64)
    ref_f = n2k_full_f.niva_a_db
    ref_e = n2k_full_e.niva_a_db

    klasser = [_klassificera_fasad(fp) for fp in ref_sk_f]
    per_typ: dict[str, Any] = {}
    for typ in ("exponerad", "halvskarmad", "skarmad_gard", "totalt"):
        mask = (
            np.ones(len(klasser), dtype=bool)
            if typ == "totalt"
            else np.asarray([k == typ for k in klasser])
        )
        per_typ[typ] = _berakna_fel(pred_f[mask], ref_f[mask]).__dict__

    dl_fel = _berakna_fel(pred_e - pred_f, ref_e - ref_f)

    valda_set = set(urval.valda_ids)
    tot55, fang55, rec55 = _vaxel_recall(ref_sk_f, ref_f, valda_set, 55.0)
    tot60, fang60, rec60 = _vaxel_recall(ref_sk_f, ref_f, valda_set, 60.0)

    n_raster_giltiga = int(np.count_nonzero(np.isfinite(sk_f.ekvivalent_ljudniva_dba)))
    return {
        "scen": "goteborg_haga_nya_allen",
        "antal_fasadpunkter_totalt": len(mott_f),
        "antal_rasterceller_giltiga": n_raster_giltiga,
        "antal_ref_punkter": len(ref_mott),
        "antal_reservbanor_nord2000": n2k_full_f.antal_reservbanor,
        "skiss_tid_s": sk_f.kortid_s,
        "skiss_operator_mb": round(sk_f.operator.minnesforbrukning_bytes / (1024.0 * 1024.0), 2),
        "skiss_rss_mb": round(rss_skiss, 2),
        "hybrid_tid_s": hybrid_tid_s,
        "hybrid_valda_punkter": len(urval.valda),
        "hybrid_oktav_banor": n2k_okt.antal_banor,
        "hybrid_rss_mb": round(rss_hybrid, 2),
        "rss_fore_mb": round(rss_fore, 2),
        "per_fasadtyp": per_typ,
        "fore_efter_delta_l": dl_fel.__dict__,
        "vaxel_recall_55_dba": {"tot_over": tot55, "fangade": fang55, "recall_pct": rec55},
        "vaxel_recall_60_dba": {"tot_over": tot60, "fangade": fang60, "recall_pct": rec60},
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Korsvalidering av buller.skiss, vaxel och snabblage."
    )
    parser.add_argument("--json", type=Path, default=None, help="Skriv JSON-rapport till fil.")
    parser.add_argument(
        "--max-haga-ref",
        type=int,
        default=80,
        help="Antal Haga-punkter för Nord2000-ref.",
    )
    args = parser.parse_args(argv)

    res = {
        "syntetiskt_kvarter": valdera_syntetiskt_kvarter(),
        "goteborg_haga_nya_allen": valdera_goteborg_haga(max_ref_punkter=args.max_haga_ref),
    }
    text = json.dumps(res, indent=2, ensure_ascii=False)
    print(text)
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
