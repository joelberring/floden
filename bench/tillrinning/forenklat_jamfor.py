# ruff: noqa: E501
"""P1b: jämför varianternas maxdjup i projektrutan med facit B (P1:s `upp1500`, samma lösare).

Kör från repots rot:

    PYTHONPATH=src python bench/tillrinning/forenklat_jamfor.py [--facit statisk_upp1500]

Läser djupen i projektrutan: P1:s körningar (`data/resultat/<lösare>_<variant>.tif`) och P1b:s
(`data/forenklat/<variant>.npy`). Skriver mätvärden per variant till `bench/tillrinning/forenklat.json`
under nyckeln `jamforelse` (övriga nycklar i filen lämnas orörda).

Kontrollpunkter (116 st, största djup inom ±15 m runt punkten, som i P1):
- de 60 påhittade sänkornas mitt i området (`bench/verklig_storlek`), flera nära uppströmskanten;
- ett rutnät 6 x 6 jämnt över området (156 m till 1 718 m från kanten);
- 10 punkter 20 m från norra kanten och 10 punkter 20 m från västra kanten (uppströms).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

HAR = Path(__file__).resolve().parent
sys.path.insert(0, str(HAR))

import forenklat_gemensamt as g  # noqa: E402

KLASSER_M = (0.1, 0.3, 0.5)
FONSTER = 15
JSON_UT = HAR / "forenklat.json"


def kontrollpunkter(n: int) -> list[dict[str, Any]]:
    sys.path.insert(0, str(HAR.parent / "verklig_storlek"))
    import generera as vsg  # type: ignore[import-not-found]

    v = vsg.skapa_varld(vsg.FRO)
    ut: list[dict[str, Any]] = []
    for i, (sx, sy, _d, _r) in enumerate(v.sankor):
        ut.append({"punkt": f"sanka_{i:02d}", "rad": int(n - 1 - int(sy)), "kol": int(sx)})
    steg = np.linspace(156, n - 156, 6).astype(int)
    for r in steg:
        for c in steg:
            ut.append({"punkt": f"rutnat_{r}_{c}", "rad": int(r), "kol": int(c)})
    for c in np.linspace(100, n - 100, 10).astype(int):
        ut.append({"punkt": f"norra_kanten_{c}", "rad": 20, "kol": int(c)})
    for r in np.linspace(100, n - 100, 10).astype(int):
        ut.append({"punkt": f"vastra_kanten_{r}", "rad": int(r), "kol": 20})
    return ut


def _topp(a: NDArray[np.float64], r: int, c: int, cell_m: int = 1) -> float:
    """Största djup inom ±15 m (på ett grövre rutnät: ±round(15 / cell_m) celler) runt punkten."""
    r, c, w = r // cell_m, c // cell_m, max(1, round(FONSTER / cell_m)) if cell_m > 1 else FONSTER
    return float(a[max(0, r - w) : r + w + 1, max(0, c - w) : c + w + 1].max())


def _klass(d: float) -> int:
    return int(sum(d >= k for k in KLASSER_M))


def las_variant(namn: str) -> NDArray[np.float64]:
    npy = g.DATA / "forenklat" / f"{namn}.npy"
    if npy.is_file():
        return np.asarray(np.load(npy), dtype=np.float64)
    from testsvit.k1_io import las_geotiff

    z, geo = las_geotiff(g.DATA / "resultat" / f"{namn}.tif")
    return g.omrade_ur(z, geo)


def jamfor_en(d: NDArray[np.float64], f: NDArray[np.float64], punkter: list[dict[str, Any]], cell_m: int = 1) -> dict[str, Any]:
    cy = float(cell_m * cell_m)
    pf = []
    for p in punkter:
        a, b = _topp(d, p["rad"], p["kol"], cell_m), _topp(f, p["rad"], p["kol"], cell_m)
        pf.append({**p, "facit_m": round(b, 3), "variant_m": round(a, 3), "fel_m": round(a - b, 3),
                   "ratt_klass": _klass(a) == _klass(b)})  # fmt: skip
    fel = np.array([p["fel_m"] for p in pf])
    diff = d - f
    vol_d, vol_f = float(d.sum()) * cy, float(f.sum()) * cy
    # Var felen sitter: band efter avstånd från närmaste uppströmskant (norra eller västra).
    rr, cc = np.indices(d.shape)
    avst = np.minimum(rr, cc) * cell_m
    band = {}
    for lo, hi in ((0, 100), (100, 300), (300, 700), (700, 99999)):
        m = (avst >= lo) & (avst < hi)
        band[f"{lo}-{hi if hi < 99999 else 'slut'}m"] = {
            "volymfel_m3": round(float(diff[m].sum()) * cy, 1),
            "volym_facit_m3": round(float(f[m].sum()) * cy, 1),
            "celler_fel_over_10cm": int((np.abs(diff[m]) > 0.10).sum()),
        }
    sankor_kant = [p for p in pf if p["punkt"].startswith("sanka") and min(p["rad"], p["kol"]) < 300]
    return {
        "punkter": len(pf),
        "andel_inom_10cm": round(float(np.mean(np.abs(fel) <= 0.10)), 3),
        "andel_ratt_djupklass": round(float(np.mean([p["ratt_klass"] for p in pf])), 3),
        "medianfel_m": round(float(np.median(fel)), 3),
        "medelfel_m": round(float(np.mean(fel)), 3),
        "punkter_med_fel_minst_1cm": int((np.abs(fel) >= 0.01).sum()),
        "medianfel_bland_dem_m": round(float(np.median(fel[np.abs(fel) >= 0.01])), 3) if (np.abs(fel) >= 0.01).any() else 0.0,
        "storsta_underskattning_m": round(float(fel.min()), 3),
        "storsta_overskattning_m": round(float(fel.max()), 3),
        "punkter_for_lite_over_10cm": int((fel < -0.10).sum()),
        "punkter_for_mycket_over_10cm": int((fel > 0.10).sum()),
        "max_djup_m": round(float(d.max()), 3),
        "max_djup_facit_m": round(float(f.max()), 3),
        "volym_m3": round(vol_d, 1),
        "volym_facit_m3": round(vol_f, 1),
        "volymfel_procent": round(100.0 * (vol_d / vol_f - 1.0), 1),
        "celler_for_grunda_over_10cm": int((diff < -0.10).sum()),
        "celler_for_djupa_over_10cm": int((diff > 0.10).sum()),
        "fel_per_avstand_fran_uppstromskant": band,
        "sankor_inom_300m_fran_uppstromskant": [
            {k: p[k] for k in ("punkt", "rad", "kol", "facit_m", "variant_m", "fel_m")} for p in sankor_kant
        ],
        "storsta_fel_punkter": sorted(
            ({k: p[k] for k in ("punkt", "rad", "kol", "facit_m", "variant_m", "fel_m")} for p in pf),
            key=lambda p: -abs(p["fel_m"]),
        )[:8],
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    p.add_argument("--facit", default="statisk_upp1500")
    p.add_argument("--varianter", nargs="+", default=None)
    p.add_argument("--nyckel", default="jamforelse")
    p.add_argument("--cell-m", type=int, default=1)
    a = p.parse_args(argv)
    f = las_variant(a.facit)
    punkter = kontrollpunkter(int(g.SIDA_M))
    varianter = a.varianter or (
        ["statisk_0", "statisk_upp100", "statisk_upp500", "statisk_runt1500", "dynamik_upp1500"]
        + sorted(x.stem for x in (g.DATA / "forenklat").glob("*.npy"))
    )
    ut: dict[str, Any] = {"facit": a.facit, "kontrollpunkter": len(punkter), "fonster_m": FONSTER, "cell_m": a.cell_m,
                          "djupklasser_m": list(KLASSER_M), "varianter": {}}  # fmt: skip
    for v in varianter:
        try:
            d = las_variant(v)
        except (OSError, ValueError) as exc:
            ut["varianter"][v] = {"fel": str(exc)}
            continue
        ut["varianter"][v] = jamfor_en(d, f, punkter, a.cell_m)
        r = ut["varianter"][v]
        print(f"{v:28s} inom10cm={r['andel_inom_10cm']:.3f} klass={r['andel_ratt_djupklass']:.3f} "
              f"median={r['medianfel_m']:+.3f} n1cm={r['punkter_med_fel_minst_1cm']} med1cm={r['medianfel_bland_dem_m']:+.3f} vol={r['volymfel_procent']:+.1f}% "
              f"under={r['storsta_underskattning_m']:+.3f} over={r['storsta_overskattning_m']:+.3f}")  # fmt: skip
    data = json.loads(JSON_UT.read_text(encoding="utf-8")) if JSON_UT.is_file() else {}
    data[a.nyckel] = ut
    JSON_UT.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
