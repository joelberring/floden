# ruff: noqa: E501
"""P1c: Rust- och Python-kärnan i den nya vägen på ett medelstort fält (påhittat brus).

    PYTHONPATH=src python bench/tillrinning/uppstroms_rust_python.py --n 1000 --ruta 300

Bygger förberäkningen med båda kärnorna (`bygg_sankgraf(anvand_rust=...)`) och skarvar projektrutan med
båda (`skarva_med_utokning(anvand_rust=...)`), i alla fyra kombinationer, och jämför djupen i rutan cell
för cell. Skriver nyckeln `rust_python` i `uppstroms.json`.
"""

from __future__ import annotations

import argparse
import json
import tempfile
import time
from pathlib import Path

import numpy as np

HAR = Path(__file__).resolve().parent


def main(argv: list[str] | None = None) -> int:
    from scipy import ndimage

    from sankgraf.fyllning import statisk_fyllning
    from sankgraf.hierarki import bygg_sankgraf
    from sankgraf.rust_brygga import hitta_sankgraf_karna
    from sankgraf.uppstroms import Forberakning, forbered, skarva_med_utokning
    from testsvit.k1_io import GeoTransformInfo

    hitta_sankgraf_karna()
    p = argparse.ArgumentParser()
    p.add_argument("--n", type=int, default=1000)
    p.add_argument("--ruta", type=int, default=300)
    a = p.parse_args(argv)
    n, s = a.n, a.ruta
    rng = np.random.default_rng(11)
    rr, cc = np.meshgrid(np.arange(n), np.arange(n), indexing="ij")
    z = (20.0 + 0.003 * (n - rr) + 0.8 * ndimage.uniform_filter(rng.random((n, n)), 5)).astype(np.float32)
    geo = GeoTransformInfo(bredd=n, hojd=n, x_min=0.0, y_max=float(n), pixelstorlek_x=1.0, pixelstorlek_y=1.0, epsg=3011, dtype="float32")
    regn = 0.0844
    r0 = (n - s) // 2
    prc = (r0, r0 + s, r0, r0 + s)
    z1 = z.copy()
    z1[r0 : r0 + 3, r0 : r0 + s] -= 0.5  # förslag: sänkt norra kant
    z1[r0 + 100 : r0 + 130, r0 + 100 : r0 + 130] += 1.0  # och en utfyllnad
    facit = statisk_fyllning(bygg_sankgraf(z1, np.zeros_like(z1), np.ones(z1.shape, dtype=np.uint8), geo, anvand_rust=False), regn).djup_m[r0 : r0 + s, r0 : r0 + s]
    ut: dict[str, object] = {"falt": n, "ruta": s}
    djup = {}
    for forb_rust in (False, True):
        g0 = bygg_sankgraf(z, np.zeros_like(z), np.ones(z.shape, dtype=np.uint8), geo, anvand_rust=forb_rust)
        res0 = statisk_fyllning(g0, regn)
        d = Path(tempfile.mkdtemp(prefix="p1c-rp-"))
        forbered(g0, res0.nod_niva_rh2000, regn, d, lagrat_m3=res0.lagrat_m3)
        f = Forberakning.las(d)
        rc = f.bbox(prc)
        x0, _, _, y1 = f.xy(*rc)
        zz = np.ascontiguousarray(z1[rc[0] : rc[1], rc[2] : rc[3]])
        g2 = GeoTransformInfo(bredd=zz.shape[1], hojd=zz.shape[0], x_min=x0, y_max=y1, pixelstorlek_x=1.0, pixelstorlek_y=1.0, epsg=3011, dtype="float32")
        for skarv_rust in (False, True):
            t = time.perf_counter()
            sk = skarva_med_utokning(f, prc, zz, np.ones(zz.shape, dtype=np.uint8), g2, regn, anvand_rust=skarv_rust)
            res = statisk_fyllning(sk.graf, sk.regn_raster(regn), extra_lov_m3=sk.extra_lov_m3)
            namn = f"forb_{'rust' if forb_rust else 'python'}_skarv_{'rust' if skarv_rust else 'python'}"
            djup[namn] = res.djup_m[1:-1, 1:-1].astype(np.float64)
            ut[namn] = {"tid_s": round(time.perf_counter() - t, 1), "noder": len(sk.graf.noder),
                        "fel_mot_facit_min_m": round(float((djup[namn] - facit).min()), 6), "fel_mot_facit_max_m": round(float((djup[namn] - facit).max()), 6)}  # fmt: skip
    bas = djup["forb_python_skarv_python"]
    ut["storsta_skillnad_mot_python_python_m"] = {k: float(np.abs(v - bas).max()) for k, v in djup.items()}
    ut["lika_byte_for_byte"] = {k: bool(np.array_equal(v, bas)) for k, v in djup.items()}
    print(json.dumps(ut, indent=1))
    fil = HAR / "uppstroms.json"
    data = json.loads(fil.read_text(encoding="utf-8"))
    data["rust_python"] = ut
    fil.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
