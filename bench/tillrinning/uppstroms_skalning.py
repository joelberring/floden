# ruff: noqa: E501
"""P1c: skalning med många små sänkor (påhittat brus), förberedning och projektkörning.

    PYTHONPATH=src python bench/tillrinning/uppstroms_skalning.py --n 1500 --ruta 500

Fältet: grundlutning 2 promille och brus 0–0,6 m (utjämnat över 3 celler), vilket ger tiotusentals
lövsänkor. Mäter tid och toppminne (`ru_maxrss`) för förberedningen och för en projektruta i mitten,
och jämför projektrutans djup med facit (hela fältet). Skriver nyckeln `skalning` i `uppstroms.json`.
"""

from __future__ import annotations

import argparse
import json
import resource
import tempfile
import time
from pathlib import Path

import numpy as np

HAR = Path(__file__).resolve().parent


def main(argv: list[str] | None = None) -> int:
    from scipy import ndimage

    from sankgraf.fyllning import statisk_fyllning
    from sankgraf.hierarki import bygg_sankgraf
    from sankgraf.uppstroms import Forberakning, forbered, skarva_med_utokning
    from testsvit.k1_io import GeoTransformInfo

    p = argparse.ArgumentParser()
    p.add_argument("--n", type=int, default=1500)
    p.add_argument("--ruta", type=int, default=500)
    a = p.parse_args(argv)
    n, s = a.n, a.ruta
    rng = np.random.default_rng(7)
    rr, cc = np.meshgrid(np.arange(n), np.arange(n), indexing="ij")
    z = (20.0 + 0.002 * (n - rr) + 0.6 * ndimage.uniform_filter(rng.random((n, n)), 3)).astype(np.float32)
    geo = GeoTransformInfo(bredd=n, hojd=n, x_min=0.0, y_max=float(n), pixelstorlek_x=1.0, pixelstorlek_y=1.0, epsg=3011, dtype="float32")
    regn = 0.0844
    t0 = time.perf_counter()
    g0 = bygg_sankgraf(z, np.zeros_like(z), np.ones(z.shape, dtype=np.uint8), geo)
    r0 = statisk_fyllning(g0, regn)
    t_graf = time.perf_counter() - t0
    d = Path(tempfile.mkdtemp(prefix="p1c-skal-"))
    t1 = time.perf_counter()
    meta = forbered(g0, r0.nod_niva_rh2000, regn, d, lagrat_m3=r0.lagrat_m3)
    t_forb = time.perf_counter() - t1
    m0 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    f = Forberakning.las(d)
    r_0 = (n - s) // 2
    prc = (r_0, r_0 + s, r_0, r_0 + s)
    rc = f.bbox(prc)
    x0, _, _, y1 = f.xy(*rc)
    zz = np.ascontiguousarray(z[rc[0] : rc[1], rc[2] : rc[3]])
    g2 = GeoTransformInfo(bredd=zz.shape[1], hojd=zz.shape[0], x_min=x0, y_max=y1, pixelstorlek_x=1.0, pixelstorlek_y=1.0, epsg=3011, dtype="float32")
    t2 = time.perf_counter()
    sk = skarva_med_utokning(f, prc, zz, np.ones(zz.shape, dtype=np.uint8), g2, regn)
    t_skarv = time.perf_counter() - t2
    res = statisk_fyllning(sk.graf, sk.regn_raster(regn), extra_lov_m3=sk.extra_lov_m3)
    t_proj = time.perf_counter() - t2
    a0 = rc[0]
    fel = res.djup_m[prc[0] - a0 : prc[1] - a0, prc[2] - rc[2] : prc[3] - rc[2]].astype(np.float64) - r0.djup_m[prc[0] : prc[1], prc[2] : prc[3]]
    ut = {
        "falt_celler": n * n, "noder": meta["noder"], "lov": meta["lov"], "rotsankor": meta["rotsankor"], "overforingar": meta["overforingar"],
        "tid_sankgraf_och_fyllning_hela_s": round(t_graf, 1), "tid_forbered_s": round(t_forb, 1), "maxrss_efter_forbered_mb": round(m0, 1),
        "ruta_celler": s * s, "noder_i_skarvad_graf": len(sk.graf.noder), "yttre_lovdelar": sk.info["yttre_lovdelar"],
        "tid_skarvning_s": round(t_skarv, 1), "tid_projekt_s": round(t_proj, 1),
        "maxrss_totalt_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1),
        "cellfel_min_m": round(float(fel.min()), 5), "cellfel_max_m": round(float(fel.max()), 5), "stangda": len(sk.stangda),
    }  # fmt: skip
    print(json.dumps(ut))
    fil = HAR / "uppstroms.json"
    data = json.loads(fil.read_text(encoding="utf-8"))
    data.setdefault("skalning", {})[f"n{n}_ruta{s}"] = ut
    fil.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
