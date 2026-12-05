# ruff: noqa: E501
"""P1b: randinflöde Q(t) uppströms projektrutan med produktens egen funktion, en gång, sparat.

Kör från repots rot (efter `generera.py`):

    PYTHONPATH=src python bench/tillrinning/forenklat_inflode.py --yttre upp1500 [--hus]

Anropar `tvad.uppstroms_inflode.extrahera_uppstroms_inflode` (metoden `tid_area_manning`) direkt,
med samma indata som `karna.inbyggda._extrahera_uppstroms_for_k21` ger den: yttre mosaik med
öppningar, takvatten som extra yta, brytlinjer, ingen avtappning och ingen infiltration (Stockholms
förval). Den yttre mosaiken byggs här av hela K1-rutor runt projektrutan utan hål (se README om
varför kärnans egen väg inte gör det i det här fallet).

Det här är "förberäkningen": den yttre delen räknas en gång och sparas som JSON
(`data/inflode/<namn>.json`, samma format som `RandInflode.till_dict`). Projektkörningen läser
bara filen. Med `--hus` läggs ett nytt hus in i projektrutan innan extraktionen, för att visa om
den yttre delen behöver räknas om när något ändras inne i rutan.

Skriver tid, toppminne (`ru_maxrss`) och volymkontrollen till `data/inflode/<namn>.matt.json`.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import resource
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

HAR = Path(__file__).resolve().parent
sys.path.insert(0, str(HAR))

import forenklat_gemensamt as g  # noqa: E402

YTTRE = {
    "upp1500": (-1500.0, 0.0, g.SIDA_M, g.SIDA_M + 1500.0),
    "upp500": (-500.0, 0.0, g.SIDA_M, g.SIDA_M + 500.0),
    "runt1500": (-1500.0, -1500.0, g.SIDA_M + 1500.0, g.SIDA_M + 1500.0),
}
# Ett påhittat nytt hus inne i projektrutan (x0, x1, y0, y1 relativt sydvästra hörnet, m): 40 x 25 m,
# 120 m från norra kanten, i den svacka där tillrinningen utifrån höjer vattnet mest (facit B minus
# dagens `0`: +0,39 m i medel över husets yta, B:s maxdjup där 1,86 m).
NYTT_HUS_REL = (1560.0, 1600.0, g.SIDA_M - 145.0, g.SIDA_M - 120.0)
NYTT_HUS_HOJD_M = 12.0


def lagg_till_hus(m: dict[str, Any]) -> int:
    """Gör cellerna i `NYTT_HUS_REL` till byggnad (markslag 9, mark + 12 m), som ett K9-hus."""
    from sankgraf.typer import MARKSLAG_BYGGNAD

    geo = m["geo"]
    x0, x1, y0, y1 = NYTT_HUS_REL
    c0 = int(round((g.E0_M + x0 - float(geo.x_min)) / geo.pixelstorlek_x))
    c1 = int(round((g.E0_M + x1 - float(geo.x_min)) / geo.pixelstorlek_x))
    r0 = int(round((float(geo.y_max) - (g.N0_M + y1)) / geo.pixelstorlek_y))
    r1 = int(round((float(geo.y_max) - (g.N0_M + y0)) / geo.pixelstorlek_y))
    m["markslag"][r0:r1, c0:c1] = MARKSLAG_BYGGNAD
    m["mark_z"][r0:r1, c0:c1] = m["mark_z"][r0:r1, c0:c1] + NYTT_HUS_HOJD_M
    return int((r1 - r0) * (c1 - c0))


def extrahera(yttre: str, hus: bool, metod: str = "tid_area_manning", grov_f: int = 4,
              slut_tid_s: float | None = None) -> tuple[Any, dict[str, Any]]:  # fmt: skip
    from sankgraf.hierarki import _applicera_oppningar
    from sankgraf.takvatten import bygg_takvatten
    from testsvit.k1_io import GeoTransformInfo
    from tvad.uppstroms_inflode import extrahera_uppstroms_inflode

    t0 = time.perf_counter()
    m = g.las_mosaik_sankgraf(g.fokus_abs(YTTRE[yttre]))
    hus_celler = lagg_till_hus(m) if hus else 0
    z, ms = m["mark_z"], m["markslag"]
    if m["oppningar"]:
        z, ms = _applicera_oppningar(z, ms, m["geo"], m["oppningar"])
    yttre_geo = m["geo"]
    tak = bygg_takvatten(z, ms, yttre_geo, byggnader=m["takpolygoner"], andel_ledning=0.0)
    px = float(yttre_geo.pixelstorlek_x)
    n = int(round(g.SIDA_M / px))
    mal_geo = GeoTransformInfo(
        bredd=n, hojd=n, x_min=g.E0_M, y_max=g.N0_M + g.SIDA_M,
        pixelstorlek_x=px, pixelstorlek_y=px, epsg=int(yttre_geo.epsg), dtype="float32",
    )  # fmt: skip
    tider, mmh, regn_mm = g.regn_serie()
    t_las = time.perf_counter() - t0
    t1 = time.perf_counter()
    inf = extrahera_uppstroms_inflode(
        z, ms, yttre_geo, mal_geo, tider, mmh,
        slut_tid_s=slut_tid_s, metod=metod, avtappning_mm_h=0.0, initialforlust_mm=None,
        takvatten_extra_area_m2=tak.extra_area_m2 if hasattr(tak, "extra_area_m2") else None,
        brytlinjer=m["brytlinjer"], dt_hydrograf_s=10.0, grov_subgrid_faktor=grov_f,
        recipient_mask=m["recipient"],
    )  # fmt: skip
    t_extr = time.perf_counter() - t1
    celler = int(z.shape[0] * z.shape[1])
    info = {
        "yttre": yttre,
        "yttre_fokus_relativt_m": list(YTTRE[yttre]),
        "yttre_celler": celler,
        "metod": metod,
        "grov_subgrid_faktor": grov_f if metod == "grov_2d" else None,
        "nytt_hus_celler": hus_celler,
        "tid_lasning_s": round(t_las, 1),
        "tid_extraktion_s": round(t_extr, 1),
        "regn_mm": regn_mm,
        "regn_slut_s": tider[-1],
    }
    return inf, info


def volymkontroll(inf: Any, regn_mm: float, t0: float, t1: float) -> dict[str, Any]:
    """Inflödad volym mot regn på den yttre ytan som rinner till rutan (inga förluster här)."""
    yta = inf.total_yttre_tillrinning_m2
    v_regn = yta * regn_mm / 1000.0
    v_in = inf.total_volym_m3(t0, t1)
    return {
        "antal_punkter": len(inf.punkter),
        "yttre_tillrinning_m2_med": round(yta, 1),
        "regn_pa_den_ytan_m3": round(v_regn, 1),
        "inflodad_volym_m3": round(v_in, 1),
        "kvot_inflode_per_regn": round(v_in / v_regn, 4) if v_regn > 0 else None,
        "per_sida_m3": {
            s: round(sum(p.volym_m3(t0, t1) for p in inf.punkter if p.sida == s), 1)
            for s in ("norr", "vast", "ost", "soder")
        },
        "max_q_m3_s": round(max((max(p.q_m3_s) for p in inf.punkter), default=0.0), 3),
        "nar_yttre_kant": bool(inf.nar_yttre_kant),
        "varningar": list(inf.varningar),
        "anmarkning": (
            "Förlusterna i metoden: ingångar med mindre än min_tillrinning_m2 (500 m²) tas inte med, "
            "och vatten som når rutan efter regnets slut (gångtid längre än återstående regntid) "
            "klipps bort. Uppströms magasin (sänkor) räknas inte: metoden fyller sänkorna "
            "(priority-flood) och skickar allt regn vidare."
        ),
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    p.add_argument("--yttre", choices=sorted(YTTRE), default="upp1500")
    p.add_argument("--hus", action="store_true")
    p.add_argument("--metod", choices=("tid_area_manning", "grov_2d"), default="tid_area_manning")
    p.add_argument("--grov-faktor", type=int, default=4)
    p.add_argument("--slut-tid-s", type=float, default=None)
    p.add_argument("--namn", default=None)
    a = p.parse_args(argv)
    namn = a.namn or f"{a.metod}_{a.yttre}{'_hus' if a.hus else ''}"
    ut = g.DATA / "inflode"
    ut.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    inf, info = extrahera(a.yttre, a.hus, a.metod, a.grov_faktor, a.slut_tid_s)
    tider, _, regn_mm = g.regn_serie()
    t_slut = a.slut_tid_s if a.slut_tid_s is not None else tider[-1]
    t_spara = time.perf_counter()
    fil = ut / f"{namn}.json"
    fil.write_text(json.dumps(inf.till_dict()) + "\n", encoding="utf-8")
    info["tid_spara_s"] = round(time.perf_counter() - t_spara, 2)
    info["fil"] = str(fil.relative_to(g.DATA))
    info["fil_mb"] = round(fil.stat().st_size / 2**20, 2)
    info["tid_totalt_s"] = round(time.perf_counter() - t0, 1)
    ru = resource.getrusage(resource.RUSAGE_SELF)
    info["maxrss_mb"] = round(ru.ru_maxrss / 1024.0, 1)
    info["cpu_s"] = round(ru.ru_utime + ru.ru_stime, 1)
    info["belastning"] = [round(x, 2) for x in os.getloadavg()]
    info["volymkontroll"] = volymkontroll(inf, regn_mm, tider[0], t_slut)
    info["volymkontroll"]["regn_mm"] = regn_mm
    (ut / f"{namn}.matt.json").write_text(
        json.dumps(info, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(json.dumps(info, indent=2, ensure_ascii=False))
    return 0 if math.isfinite(info["tid_totalt_s"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
