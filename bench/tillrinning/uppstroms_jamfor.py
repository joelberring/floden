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
              ("metoden", "huvud_facit", "huvud_metod")],
    "huvud_hus": [("i dag, med hus", "huvud_hus_facit", "huvud_hus_idag"),
                  ("metoden, med hus (förberäkningen ej omräknad)", "huvud_hus_facit", "huvud_metod_hus")],
    "vall_upp": [("i dag", "vall_upp_facit", "statisk_0"), ("500 m riktig omgivning", "vall_upp_facit", "vall_upp_upp500"),
                 ("metoden", "vall_upp_facit", "vall_upp_metod")],
    "flack": [("i dag", "flack_facit", "statisk_0"), ("500 m riktig omgivning", "flack_facit", "flack_upp500"),
              ("metoden", "flack_facit", "flack_metod")],
    "huvud_dynamik": [("i dag", "huvud_dyn_facit", "huvud_dyn_idag"), ("500 m riktig omgivning", "huvud_dyn_facit", "huvud_dyn_upp500"),
                      ("metoden", "huvud_dyn_facit", "huvud_dyn_metod")],
    "vall_ned": [("i dag", "vall_ned_facit", "statisk_0"), ("metoden", "vall_ned_facit", "vall_ned_metod")],
    "vall_ned_mur": [("i dag, med mur", "vall_ned_mur_facit", "vall_ned_mur_idag"),
                     ("metoden, med mur", "vall_ned_mur_facit", "vall_ned_metod_mur")],
    "vall_ned_fyll": [("i dag, med fyllning", "vall_ned_fyll_facit", "vall_ned_fyll_idag"),
                      ("metoden, med fyllning", "vall_ned_fyll_facit", "vall_ned_metod_fyll")],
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


def ankomst(t: np.ndarray, tf: np.ndarray, punkter: list[dict[str, Any]]) -> dict[str, Any]:
    """Tid till 0,1 m i kontrollpunkterna (tidigaste inom ±15 m) mot facit, i minuter.
    Minus = tidigare än facit (åt det säkra hållet)."""
    def topp(a: np.ndarray, r: int, c: int) -> float:
        w = fj.FONSTER
        v = a[max(0, r - w) : r + w + 1, max(0, c - w) : c + w + 1]
        v = v[np.isfinite(v)]
        return float(v.min()) if v.size else float("nan")

    fel, bara_facit, bara_variant = [], 0, 0
    for p in punkter:
        a, b = topp(t, p["rad"], p["kol"]), topp(tf, p["rad"], p["kol"])
        if np.isfinite(a) and np.isfinite(b):
            fel.append((a - b) / 60.0)
        elif np.isfinite(b):
            bara_facit += 1
        elif np.isfinite(a):
            bara_variant += 1
    f = np.asarray(fel)
    return {"punkter_vata_i_bada": int(f.size), "medianfel_min": round(float(np.median(f)), 1) if f.size else None,
            "storsta_senare_min": round(float(f.max()), 1) if f.size else None, "storsta_tidigare_min": round(float(f.min()), 1) if f.size else None,
            "andel_inom_5_min": round(float(np.mean(np.abs(f) <= 5.0)), 3) if f.size else None,
            "vat_bara_i_facit": bara_facit, "vat_bara_i_varianten": bara_variant}  # fmt: skip


def riktning(fore_f: np.ndarray, efter_f: np.ndarray, fore_v: np.ndarray, efter_v: np.ndarray) -> dict[str, Any]:
    """Gränsen för riktning: rätt tecken på ändringen (efter − före) där facit ändras mer än 0,05 m."""
    df, dv = efter_f - fore_f, efter_v - fore_v
    m = np.abs(df) > 0.05
    ratt = np.sign(df[m]) == np.sign(dv[m])
    return {"celler_dar_facit_andras_over_5cm": int(m.sum()), "andel_ratt_tecken": round(float(ratt.mean()), 4) if m.any() else None,
            "storsta_skillnad_i_andring_m": round(float(np.abs(df - dv).max()), 3)}  # fmt: skip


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
            e = d - f
            k["storsta_cellfel_m"] = round(float(np.abs(e).max()), 3)
            k["cellfel_min_m"] = round(float(e.min()), 4)
            k["cellfel_max_m"] = round(float(e.max()), 4)
            k["celler_for_laga_over_5cm"] = int((e < -0.05).sum())
            k["celler_for_hoga_over_5cm"] = int((e > 0.05).sum())
            k["celler_inom_10cm_andel"] = round(float(np.mean(np.abs(e) <= 0.10)), 4)
            k["facit"], k["variant"] = facit, variant
            ut[fall][rad] = k
            print(f"{fall:10s} {rad:48s} inom10={k['andel_inom_10cm']:.3f} klass={k['andel_ratt_djupklass']:.3f} "
                  f"med1cm={k['medianfel_bland_dem_m']:+.3f} (n={k['punkter_med_fel_minst_1cm']}) under={k['storsta_underskattning_m']:+.3f} "
                  f"over={k['storsta_overskattning_m']:+.3f} vol={k['volymfel_procent']:+.1f}% celler {k['cellfel_min_m']:+.4f}..{k['cellfel_max_m']:+.4f} <-5cm {k['celler_for_laga_over_5cm']} inom10 {k['celler_inom_10cm_andel']:.4f}")  # fmt: skip
    for rad, var in (("i dag", "huvud_dyn_idag"), ("500 m riktig omgivning", "huvud_dyn_upp500"), ("metoden", "huvud_dyn_metod")):
        try:
            r = ankomst(las(var + "_t01"), las("huvud_dyn_facit_t01"), punkter)
        except (OSError, FileNotFoundError):
            continue
        ut["huvud_dynamik"][rad]["tid_till_0_1m"] = r
        print("ankomst", rad, r)
    for fall, fore_f, efter_f, fore_i, efter_i, fore_m, efter_m in (
        ("huvud_hus", "huvud_facit", "huvud_hus_facit", "statisk_0", "huvud_hus_idag", "huvud_metod", "huvud_metod_hus"),
        ("vall_ned_mur", "vall_ned_facit", "vall_ned_mur_facit", "statisk_0", "vall_ned_mur_idag", "vall_ned_metod", "vall_ned_metod_mur"),
        ("vall_ned_fyll", "vall_ned_facit", "vall_ned_fyll_facit", "statisk_0", "vall_ned_fyll_idag", "vall_ned_metod", "vall_ned_metod_fyll"),
    ):  # fmt: skip
        try:
            ut[fall]["riktning"] = {
                "i dag": riktning(las(fore_f), las(efter_f), las(fore_i), las(efter_i)),
                "metoden": riktning(las(fore_f), las(efter_f), las(fore_m), las(efter_m)),
            }
            print("riktning", fall, ut[fall]["riktning"])
        except (OSError, FileNotFoundError):
            pass
    data["jamforelse"] = ut
    JSON_UT.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
