# ruff: noqa: E501
"""P1c: minne och tid när projektrutan ligger i kanten av en stor yttre sjö (vatten i rutan).

    PYTHONPATH=src python bench/tillrinning/uppstroms_sjo.py --n 1200 --rad 550

Sjön är en skål (3 m djup) i ett svagt lutande plan; projektrutan (100 x 100 m) ligger där sjöns strand
går genom rutan, så att sjön är en yttre nod som står i rutan. Mäter toppminne (`ru_maxrss`) före och
efter skarvningen, tid, och djupet i rutan mot facit. Skriver nyckeln `sjo` i `uppstroms.json`.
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


def mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def barn(mapp: str, prc: tuple[int, int, int, int]) -> int:
    """Bara projektkörningen, i en egen process (toppminnet gäller då bara den)."""
    from sankgraf.fyllning import statisk_fyllning
    from sankgraf.uppstroms import Forberakning, skarva_med_utokning
    from testsvit.k1_io import GeoTransformInfo

    t = time.perf_counter()
    f = Forberakning.las(mapp)
    z = np.load(Path(mapp) / "z_hela.npy", mmap_mode="r")
    rc = f.bbox(prc)
    x0, _, _, y1 = f.xy(*rc)
    zz = np.ascontiguousarray(z[rc[0] : rc[1], rc[2] : rc[3]])
    g2 = GeoTransformInfo(bredd=zz.shape[1], hojd=zz.shape[0], x_min=x0, y_max=y1, pixelstorlek_x=1.0, pixelstorlek_y=1.0, epsg=3011, dtype="float32")
    regn = float(f.meta["regn_m"])
    sk = skarva_med_utokning(f, prc, zz, np.ones(zz.shape, dtype=np.uint8), g2, regn)
    statisk_fyllning(sk.graf, sk.regn_raster(regn), extra_lov_m3=sk.extra_lov_m3)
    print(json.dumps({"tid_s": round(time.perf_counter() - t, 1), "maxrss_mb": round(mb(), 1)}))
    return 0


def main(argv: list[str] | None = None) -> int:
    import sys

    a_ = sys.argv[1:] if argv is None else argv
    if a_ and a_[0] == "--barn":
        return barn(a_[1], (int(a_[2]), int(a_[3]), int(a_[4]), int(a_[5])))
    from sankgraf.fyllning import statisk_fyllning
    from sankgraf.hierarki import bygg_sankgraf
    from sankgraf.uppstroms import Forberakning, forbered, skarva_med_utokning
    from testsvit.k1_io import GeoTransformInfo

    p = argparse.ArgumentParser()
    p.add_argument("--n", type=int, default=1200)
    p.add_argument("--rad", type=int, default=550)
    a = p.parse_args(argv)
    n, rad = a.n, a.rad
    rr, cc = np.meshgrid(np.arange(n) + 0.5, np.arange(n) + 0.5, indexing="ij")
    z = (30 - 0.001 * rr + 0.001 * np.sin(0.7 * cc + 1.3 * rr)).astype(np.float32)
    z -= (3 * np.clip(1 - (np.hypot(rr - n / 2, cc - n / 2) / rad) ** 2, 0, None)).astype(np.float32)
    geo = GeoTransformInfo(bredd=n, hojd=n, x_min=0.0, y_max=float(n), pixelstorlek_x=1.0, pixelstorlek_y=1.0, epsg=3011, dtype="float32")
    regn = 0.5
    g = bygg_sankgraf(z, np.zeros_like(z), np.ones(z.shape, dtype=np.uint8), geo)
    res0 = statisk_fyllning(g, regn)
    d = Path(tempfile.mkdtemp(prefix="p1c-sjo-"))
    forbered(g, res0.nod_niva_rh2000, regn, d, lagrat_m3=res0.lagrat_m3)
    niva = float(np.nanmax(res0.vattenniva_rh2000[res0.djup_m > 0]))
    # Strandlinjen längs mittkolumnen söderut: rutan centreras där vattnet slutar.
    vat = np.flatnonzero(res0.djup_m[:, n // 2] > 0.01)
    strand = int(vat.max())
    prc = (strand - 50, strand + 50, n // 2 - 50, n // 2 + 50)
    djup_facit = res0.djup_m[prc[0] : prc[1], prc[2] : prc[3]].astype(np.float64)
    sjo_celler = int((res0.djup_m > 0.01).sum())
    del g, res0
    np.save(d / "z_hela.npy", z)
    import subprocess
    import sys

    kor_barn = subprocess.run([sys.executable, __file__, "--barn", str(d), *map(str, prc)], capture_output=True, text=True, check=True)
    barn_ut = json.loads(kor_barn.stdout.strip().splitlines()[-1])
    fore = mb()
    f = Forberakning.las(d)
    rc = f.bbox(prc)
    x0, _, _, y1 = f.xy(*rc)
    zz = np.ascontiguousarray(z[rc[0] : rc[1], rc[2] : rc[3]])
    g2 = GeoTransformInfo(bredd=zz.shape[1], hojd=zz.shape[0], x_min=x0, y_max=y1, pixelstorlek_x=1.0, pixelstorlek_y=1.0, epsg=3011, dtype="float32")
    t = time.perf_counter()
    sk = skarva_med_utokning(f, prc, zz, np.ones(zz.shape, dtype=np.uint8), g2, regn)
    res = statisk_fyllning(sk.graf, sk.regn_raster(regn), extra_lov_m3=sk.extra_lov_m3)
    tid = time.perf_counter() - t
    dm = res.djup_m[1:-1, 1:-1].astype(np.float64)
    ut = {
        "falt_celler": n * n, "sjo_celler_med_vatten": sjo_celler, "sjons_niva_m": round(niva, 3),
        "ruta": [int(x) for x in prc], "andel_av_rutan_under_vatten": round(float((djup_facit > 0.01).mean()), 3),
        "maxrss_fore_skarvning_mb": round(fore, 1), "maxrss_efter_mb": round(mb(), 1), "okning_mb": round(mb() - fore, 1),
        "tid_skarvning_och_fyllning_s": round(tid, 1), "celler_yttre_lov": sk.info["celler_yttre_lov"],
        "cellfel_min_m": round(float((dm - djup_facit).min()), 5), "cellfel_max_m": round(float((dm - djup_facit).max()), 5),
        "max_djup_i_rutan_m": round(float(dm.max()), 3),
        "barnprocess_bara_projekt": barn_ut,
    }  # fmt: skip
    print(json.dumps(ut))
    fil = HAR / "uppstroms.json"
    data = json.loads(fil.read_text(encoding="utf-8"))
    data["sjo"] = ut
    fil.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
