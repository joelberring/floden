# ruff: noqa: E501
"""P1c: jämför varianternas maxdjup i projektrutan med facit, med P1b:s mått och kontrollpunkter.

    PYTHONPATH=src python bench/tillrinning/uppstroms_jamfor.py

Facit per geografi är den statiska fyllningen av hela geografin (`data/p1c/<geografi>_facit.npy`,
för `huvud` = P1:s `upp1500`, för `vall_ned` = P1b:s `Sned_vall`). Skriver `bench/tillrinning/uppstroms.json`
(nyckeln `jamforelse`).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import numpy as np

HAR = Path(__file__).resolve().parent
sys.path.insert(0, str(HAR))

import forenklat_gemensamt as g  # noqa: E402
import forenklat_jamfor as fj  # noqa: E402

UT = g.DATA / "p1c"
JSON_UT = HAR / "uppstroms.json"

# (rad i tabellen, facit, variant). `statisk_*` är P1:s körningar, övriga ligger i data/p1c/.
FALL: dict[str, list[tuple[str, str, str]]] = {
    "huvud": [("i dag", "huvud_facit", "statisk_0"), ("500 m riktig omgivning", "huvud_facit", "statisk_upp500"),
              ("metoden", "huvud_facit", "huvud_metod"), ("metoden utan inflöde (bara hydrologisk ruta)", "huvud_facit", "huvud_metod_utan_inflode")],
    "huvud_hus": [("i dag, med hus", "huvud_hus_facit", "huvud_hus_idag"), ("metoden, med hus (kaskaden ej omräknad)", "huvud_hus_facit", "huvud_metod_hus")],
    "vall_upp": [("i dag", "vall_upp_facit", "statisk_0"), ("500 m riktig omgivning", "vall_upp_facit", "vall_upp_upp500"),
                 ("metoden", "vall_upp_facit", "vall_upp_metod")],
    "flack": [("i dag", "flack_facit", "statisk_0"), ("500 m riktig omgivning", "flack_facit", "flack_upp500"),
              ("metoden", "flack_facit", "flack_metod")],
    "vall_ned": [("i dag", "vall_ned_facit", "statisk_0"), ("metoden", "vall_ned_facit", "vall_ned_metod")],
}


def las(namn: str) -> np.ndarray:
    p = UT / f"{namn}.npy"
    if p.is_file():
        return np.asarray(np.load(p), dtype=np.float64)
    return fj.las_variant(namn)


def kort(r: dict[str, Any]) -> dict[str, Any]:
    return {k: r[k] for k in ("andel_inom_10cm", "andel_ratt_djupklass", "medianfel_m", "punkter_med_fel_minst_1cm",
                              "medianfel_bland_dem_m", "storsta_underskattning_m", "storsta_overskattning_m",
                              "volymfel_procent", "fel_per_avstand_fran_uppstromskant")}  # fmt: skip


def klass_for_lag(d: np.ndarray, f: np.ndarray, punkter: list[dict[str, Any]]) -> int:
    """Punkter mer än en djupklass för låga (gränsen: ingen)."""
    n = 0
    for p in punkter:
        a, b = fj._topp(d, p["rad"], p["kol"]), fj._topp(f, p["rad"], p["kol"])
        if fj._klass(b) - fj._klass(a) > 1:
            n += 1
    return n


def main() -> int:
    punkter = fj.kontrollpunkter(int(g.SIDA_M))
    data = json.loads(JSON_UT.read_text(encoding="utf-8")) if JSON_UT.is_file() else {}
    ut: dict[str, Any] = {}
    for fall, rader in FALL.items():
        ut[fall] = {}
        for rad, facit, variant in rader:
            try:
                f, d = las(facit), las(variant)
            except (OSError, ValueError, FileNotFoundError) as exc:
                ut[fall][rad] = {"saknas": str(exc)[:200]}
                continue
            r = fj.jamfor_en(d, f, punkter)
            k = kort(r)
            k["punkter_mer_an_en_klass_for_lag"] = klass_for_lag(d, f, punkter)
            k["storsta_cellfel_m"] = round(float(np.abs(d - f).max()), 3)
            k["facit"], k["variant"] = facit, variant
            ut[fall][rad] = k
            print(f"{fall:10s} {rad:48s} inom10={k['andel_inom_10cm']:.3f} klass={k['andel_ratt_djupklass']:.3f} "
                  f"med1cm={k['medianfel_bland_dem_m']:+.3f} (n={k['punkter_med_fel_minst_1cm']}) under={k['storsta_underskattning_m']:+.3f} "
                  f"over={k['storsta_overskattning_m']:+.3f} vol={k['volymfel_procent']:+.1f}% cellmax={k['storsta_cellfel_m']:.3f}")  # fmt: skip
    data["jamforelse"] = ut
    JSON_UT.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
