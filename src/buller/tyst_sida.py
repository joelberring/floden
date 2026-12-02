# Copyright (C) Floden-projektet. Licens: GPL-3.0-or-later.
"""Aggregering av tyst sida per ``(byggnad_id, vaning)`` och per byggnad (SFS 2015:216).

Utvärderar riktvärden för trafikbuller vid bostadsbyggnads fasad enligt
Trafikbullerförordningen (SFS 2015:216):
- Högst ``60 dB(A)`` ekvivalent ljudnivå vid fasad, ELLER
- Om ``L_Aeq > 60 dB(A)`` vid exponerad fasad: minst en skyddad ("tyst") sida med
  ``L_Aeq <= 55,0 dB(A)`` och ``L_AFmax <= 70,0 dB(A)`` (om ``L_AFmax`` är definierat).

Utvärderingen görs på exakt samma 4-decimaliga värden som skrivs till
``fasad_buller.geojson``, så att backend och webbklientens tabell aldrig avviker
på gränsfall.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final

RIKT_LAEQ_FASAD_DBA: Final[float] = 60.0
RIKT_LAEQ_TYST_SIDA_DBA: Final[float] = 55.0
RIKT_LAFMAX_TYST_SIDA_DBA: Final[float] = 70.0


@dataclass(frozen=True)
class FasadPunktNiva:
    """En fasadmottagares beräknade ljudnivåer för våningsvis tyst-sida-analys."""

    byggnad_id: str
    vaning: int
    laeq_24h_dba: float | None
    lafmax_dba: float | None = None


def _normalisera_niva(varde: float | None) -> float | None:
    """Avrundar ändliga ljudnivåer till 4 decimaler (samma precision som GeoJSON-utdata)."""
    if varde is None:
        return None
    fv = float(varde)
    return round(fv, 4) if math.isfinite(fv) else fv


def punkt_ar_tyst_sida(
    laeq_24h_dba: float | None,
    lafmax_dba: float | None,
) -> bool:
    """Sant om en enskild fasadpunkt uppfyller tyst-sida-villkoret (<= 55 dBA, <= 70 dBA max)."""
    if laeq_24h_dba is None or not math.isfinite(float(laeq_24h_dba)):
        return False
    if float(laeq_24h_dba) > RIKT_LAEQ_TYST_SIDA_DBA:
        return False
    if lafmax_dba is None:
        return True
    if not math.isfinite(float(lafmax_dba)):
        return False
    return float(lafmax_dba) <= RIKT_LAFMAX_TYST_SIDA_DBA


def sammanstall_tyst_sida(
    punkter: Sequence[FasadPunktNiva],
) -> tuple[dict[str, Any], dict[tuple[str, int], bool]]:
    """Sammanställer ``tyst_sida`` per ``(byggnad_id, vaning)`` och per ``byggnad_id``.

    Returnerar ``(tyst_sida_dict, {(byggnad_id, vaning): har_tyst_sida})``.
    """
    grupper: dict[tuple[str, int], list[tuple[float | None, float | None]]] = defaultdict(list)
    for pt in punkter:
        bid = str(pt.byggnad_id).strip()
        if not bid or int(pt.vaning) < 1:
            continue
        grupper[(bid, int(pt.vaning))].append(
            (_normalisera_niva(pt.laeq_24h_dba), _normalisera_niva(pt.lafmax_dba))
        )

    per_byggnad_vaning: list[dict[str, Any]] = []
    tyst_per_vaning: dict[tuple[str, int], bool] = {}
    rader_per_byggnad: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for (bid, vaning) in sorted(grupper):
        pts = grupper[(bid, vaning)]
        laeq_vals = [lq for lq, _ in pts if lq is not None and math.isfinite(lq)]
        lafmax_vals = [lm for _, lm in pts if lm is not None and math.isfinite(lm)]
        laeq_min = min(laeq_vals) if laeq_vals else None
        laeq_max = max(laeq_vals) if laeq_vals else None
        lafmax_min = min(lafmax_vals) if lafmax_vals else None
        lafmax_max = max(lafmax_vals) if lafmax_vals else None

        har_tyst = any(punkt_ar_tyst_sida(lq, lm) for lq, lm in pts)
        klarar = (laeq_max is not None and laeq_max <= RIKT_LAEQ_FASAD_DBA) or har_tyst

        rad: dict[str, Any] = {
            "byggnad_id": bid,
            "vaning": vaning,
            "antal_punkter": len(pts),
            "laeq_min_dba": laeq_min,
            "laeq_max_dba": laeq_max,
            "lafmax_min_dba": lafmax_min,
            "lafmax_max_dba": lafmax_max,
            "har_tyst_sida": har_tyst,
            "klarar_2015_216": klarar,
        }
        per_byggnad_vaning.append(rad)
        tyst_per_vaning[(bid, vaning)] = har_tyst
        rader_per_byggnad[bid].append(rad)

    per_byggnad: list[dict[str, Any]] = []
    for bid in sorted(rader_per_byggnad):
        rader = rader_per_byggnad[bid]
        b_laeq_min = [r["laeq_min_dba"] for r in rader if r["laeq_min_dba"] is not None]
        b_laeq_max = [r["laeq_max_dba"] for r in rader if r["laeq_max_dba"] is not None]
        b_lafmax_max = [r["lafmax_max_dba"] for r in rader if r["lafmax_max_dba"] is not None]
        per_byggnad.append(
            {
                "byggnad_id": bid,
                "antal_vaningar": len(rader),
                "vaningar_med_tyst_sida": sum(1 for r in rader if r["har_tyst_sida"]),
                "klarar_alla_vaningar": bool(rader) and all(r["klarar_2015_216"] for r in rader),
                "laeq_min_dba": min(b_laeq_min) if b_laeq_min else None,
                "laeq_max_dba": max(b_laeq_max) if b_laeq_max else None,
                "lafmax_max_dba": max(b_lafmax_max) if b_lafmax_max else None,
            }
        )

    sammanfattning: dict[str, Any] = {
        "antal_byggnad_vaningar": len(per_byggnad_vaning),
        "antal_med_tyst_sida": sum(1 for r in per_byggnad_vaning if r["har_tyst_sida"]),
        "antal_klarar_2015_216": sum(1 for r in per_byggnad_vaning if r["klarar_2015_216"]),
        "per_byggnad_vaning": per_byggnad_vaning,
        "per_byggnad": per_byggnad,
    }
    return sammanfattning, tyst_per_vaning
