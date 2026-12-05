# ruff: noqa: E501
"""P1b (F): hur mycket ändrar den fria utloppskanten nedströms djupen inne i projektrutan?

Kör från repots rot:

    PYTHONPATH=src python bench/tillrinning/forenklat_nedstroms.py --variant Sned_vall

Nedströms är söder och öster. Fallet får ett påhittat hinder strax nedströms: en vall (t.ex. en
banvall utan trumma) 2,0 m hög och 10 m bred, 30–40 m söder om projektrutan, över hela bredden.
Den dämmer vattnet som rinner ut söderut.

Statisk fyllning (1 m, kärnans steg som i `forenklat_statisk.py`):
- `Sned`, `Sned_vall`: projektrutan + 500 m nedströms (söder och öster), utan och med vall. Facit
  för nedströmseffekten. Jämförs med dagens `statisk_0` (fri kant).
  Statisk fyllning har inget randvillkor för nivå: `recipient_mask` gör celler till utlopp utan nivå.

2D (8 m-världen i `forenklat_2d.py`, alla med samma nedskalning):
- `F8ned`, `F8ned_vall`: projektfönstret + 512 m nedströms, utan och med vall (facit).
- `F8niva`: bara projektfönstret, men södra randraden är recipient med fast vattennivå
  (`recipient_mask` + `recipient_vattenniva_rh2000_m`, finns i 2D-lösaren). Nivån tas ur facit
  (`F8ned_vall`: högsta vattenyta längs projektets södra kant), alltså en nivå man antas känna
  i förväg. Med recipient går 2D-lösaren alltid i Python (inte Rust).
"""

from __future__ import annotations

import argparse
import json
import os
import resource
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

HAR = Path(__file__).resolve().parent
sys.path.insert(0, str(HAR))

import forenklat_2d as f2  # noqa: E402
import forenklat_gemensamt as g  # noqa: E402

UT = g.DATA / "forenklat"
VALL_Y_M = (-40.0, -30.0)
VALL_HOJD_M = 2.0
NED_1M = (0.0, -500.0, g.SIDA_M + 500.0, g.SIDA_M)


def lagg_vall(m: dict[str, Any]) -> int:
    """Höjer marken i bandet `VALL_Y_M` (relativt projektets södra kant) med `VALL_HOJD_M`."""
    geo = m["geo"]
    h = m["mark_z"].shape[0]
    y = float(geo.y_max) - (np.arange(h) + 0.5) * float(geo.pixelstorlek_y) - g.N0_M
    rader = (y >= VALL_Y_M[0]) & (y < VALL_Y_M[1])
    m["mark_z"][rader, :] = m["mark_z"][rader, :] + np.float32(VALL_HOJD_M)
    return int(rader.sum() * m["mark_z"].shape[1])


def kor_statisk(variant: str) -> dict[str, Any]:
    t0 = time.perf_counter()
    m = g.las_mosaik_sankgraf(g.fokus_abs(NED_1M))
    info: dict[str, Any] = {"variant": variant, "fokus_relativt_m": list(NED_1M), "celler": int(m["mark_z"].size)}
    if variant.endswith("_vall"):
        info["vall_celler"] = lagg_vall(m)
    _, _, regn_mm = g.regn_serie()
    graf, res = g.statisk_fyllning_fran_mosaik(m, regn_mm / 1000.0)
    d = g.omrade_ur(res.djup_m, graf.geo).astype(np.float32)
    np.save(UT / f"{variant}.npy", d)
    ru = resource.getrusage(resource.RUSAGE_SELF)
    info.update({"tid_totalt_s": round(time.perf_counter() - t0, 1), "cpu_s": round(ru.ru_utime + ru.ru_stime, 1),
                 "maxrss_mb": round(ru.ru_maxrss / 1024.0, 1), "belastning": [round(x, 2) for x in os.getloadavg()],
                 "volym_omradet_m3": round(float(d.astype(np.float64).sum()), 1), "max_djup_omradet_m": round(float(d.max()), 3)})  # fmt: skip
    return info


def kor_2d(variant: str, f: int = 8) -> dict[str, Any]:
    from tvad.lokal_troghet import kor_2d_lokal_troghet

    t0 = time.perf_counter()
    proj, _, n = f2.fonster(f)
    ned = 512.0
    tider, mmh, _ = g.regn_serie()
    info: dict[str, Any] = {"variant": variant, "cell_m": f}
    if variant.startswith("F8ned"):
        fokus = (proj[0], proj[1] - ned, proj[2] + ned, proj[3])
        mf = g.las_mosaik_sankgraf(g.fokus_abs(fokus))
        if variant.endswith("_vall"):
            info["vall_celler_1m"] = lagg_vall(mf)
        m = _grova(mf, f)
        rec, niva = None, None
    else:
        fokus = proj
        m = f2.grov_mosaik(proj, f)
        # Den dämda sträckan längs södra kanten: där facit med vall är minst 5 cm djupare än utan.
        # Lösaren tar EN nivå, så den längsta sammanhängande sträckan väljs och nivån är medianen
        # av facits vattenyta där. Nivån är alltså känd i förväg ur facit (bästa möjliga fall).
        med = np.load(UT / "F8ned_vall.npy").astype(np.float64)[-1]
        utan = np.load(UT / "F8ned.npy").astype(np.float64)[-1]
        z_kant = np.asarray(m["mark_z"][-1], dtype=np.float64)
        dammad = (med - utan) > 0.05
        strackor: list[list[int]] = []
        for c in np.flatnonzero(dammad).tolist():
            if strackor and c == strackor[-1][-1] + 1:
                strackor[-1].append(c)
            else:
                strackor.append([c])
        langst = max(strackor, key=len)
        niva = float(np.median((z_kant + med)[langst]))
        rec = np.zeros(m["mark_z"].shape, dtype=np.bool_)
        rec[-1, langst] = True
        info["recipient"] = {
            "celler": int(rec.sum()), "niva_rh2000_m": round(niva, 3),
            "dammade_strackor": [[s_[0], s_[-1]] for s_ in strackor],
            "kalla": "F8ned_vall: median av vattenytan på den längsta dämda sträckan av södra kanten",
        }  # fmt: skip
    info["fokus_relativt_m"] = list(fokus)
    info["celler"] = int(m["mark_z"].size)
    t1 = time.perf_counter()
    res = kor_2d_lokal_troghet(m["mark_z"], m["markslag"], m["geo"], tider, mmh, oppna_rander=True,
                               recipient_mask=rec, recipient_vattenniva_rh2000_m=niva)  # fmt: skip
    info["tid_2d_s"] = round(time.perf_counter() - t1, 1)
    d = f2.projekt_ur(res.max_djup_m, m["geo"], n).astype(np.float32)
    np.save(UT / f"{variant}.npy", d)
    if variant == "F8ned_vall":
        # Högsta vattenyta längs projektets södra kant (sista raden i projektfönstret).
        px = float(m["geo"].pixelstorlek_x)
        c0 = int(round((g.E0_M - float(m["geo"].x_min)) / px))
        r0 = int(round((float(m["geo"].y_max) - (g.N0_M + g.SIDA_M)) / px))
        rad = r0 + n - 1
        z = np.asarray(m["mark_z"][rad, c0 : c0 + n], dtype=np.float64)
        h = np.asarray(res.max_djup_m[rad, c0 : c0 + n], dtype=np.float64)
        blot = h > 0.01
        info["niva_sodra_kanten_rh2000_m"] = round(float((z + h)[blot].max()), 3) if blot.any() else None
    ru = resource.getrusage(resource.RUSAGE_SELF)
    ru_b = resource.getrusage(resource.RUSAGE_CHILDREN)
    info.update({"anvande_rust": bool(res.anvande_rust), "antal_tidssteg": int(res.antal_tidssteg),
                 "tid_totalt_s": round(time.perf_counter() - t0, 1),
                 "cpu_s": round(ru.ru_utime + ru.ru_stime + ru_b.ru_utime + ru_b.ru_stime, 1),
                 "maxrss_mb": round(max(ru.ru_maxrss, ru_b.ru_maxrss) / 1024.0, 1),
                 "belastning": [round(x, 2) for x in os.getloadavg()],
                 "volymbalans": {"in_m3": round(res.in_m3, 1), "ut_m3": round(res.ut_m3, 1), "lagrat_m3": round(res.lagrat_m3, 1),
                                 "volymfel_rel": res.volymfel_rel},
                 "volym_omradet_m3": round(float(d.astype(np.float64).sum()) * f * f, 1), "max_djup_omradet_m": round(float(d.max()), 3)})  # fmt: skip
    return info


def _grova(mf: dict[str, Any], f: int) -> dict[str, Any]:
    """Som `forenklat_2d.grov_mosaik`, men för en redan inläst (och ändrad) fin mosaik."""
    orig = g.las_mosaik_sankgraf
    try:
        g.las_mosaik_sankgraf = lambda _fokus, data=g.DATA: mf  # type: ignore[assignment]
        return f2.grov_mosaik((0.0, 0.0, 0.0, 0.0), f)
    finally:
        g.las_mosaik_sankgraf = orig  # type: ignore[assignment]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    p.add_argument("--variant", required=True, choices=("Sned", "Sned_vall", "F8ned", "F8ned_vall", "F8niva"))
    a = p.parse_args(argv)
    UT.mkdir(parents=True, exist_ok=True)
    info = kor_statisk(a.variant) if a.variant.startswith("S") else kor_2d(a.variant)
    (UT / f"{a.variant}.matt.json").write_text(json.dumps(info, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(info, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
