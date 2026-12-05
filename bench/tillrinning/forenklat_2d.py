# ruff: noqa: E501
"""P1b: 2D-lösaren (`tvad.lokal_troghet`) med randinflöde, i en nedskalad värld (4 m-celler).

Kör från repots rot:

    PYTHONPATH=src python bench/tillrinning/forenklat_2d.py --variant A4 [--cell-m 4] [--slut-tid-s ...]

Varför nedskalad: 2D-lösaren i full upplösning (1 m) hinner inte ens de första 1 800 s av det
6 timmar långa regnet på 9,5 min för projektrutan (3,5 M celler, Rust-kärnan, se README). För att
ändå kunna jämföra randvillkoren i 2D räknas ALLA 2D-varianter här på samma grövre rutnät:
höjden är medelvärdet per 4 x 4 celler, en grov cell är byggnad om minst hälften av de fina är det,
annars det vanligaste markslaget. Inget takvatten och inga brytlinjer (samma för alla varianter).
Det är alltså en jämförelse av randvillkoren, inte av 2D-lösarens noggrannhet i 1 m.

Varianter:
Namnen slutar på cellstorleken (`A8` = 8 m). Projektfönstret är 1 856 x 1 856 m (8 m) med samma
norra kant som projektrutan; omgivningen uppströms är 1 472 m (se `fonster`).

- `A4`: bara projektrutan, öppna ränder (dagens beteende i 2D).
- `B4`: hela omgivningen uppströms (`upp1500`), facit.
- `C4`: projektrutan + randinflöde `tid_area_manning` (produktens funktion, yttre 4 m-mosaik).
- `D4f<k>`: projektrutan + randinflöde `grov_2d` med `grov_subgrid_faktor=k` (yttre körningen
  i produktens funktion är bara Python).
- `F4_*`: se `forenklat_nedstroms.py`.

Sparar maxdjupet i projektrutan som `data/forenklat/<variant>.npy` (på 4 m-rutnätet) och
mätvärden i `<variant>.matt.json`; randinflödet sparas i `data/inflode/<variant>.json`.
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
from numpy.typing import NDArray

HAR = Path(__file__).resolve().parent
sys.path.insert(0, str(HAR))

import forenklat_gemensamt as g  # noqa: E402
import forenklat_inflode as fi  # noqa: E402

UT = g.DATA / "forenklat"
KMAX = 8
"""Rutnätet väljs så att projektfönstret ligger på hela grova celler för `grov_subgrid_faktor`
1, 2, 4 och 8 (annars faller `extrahera_uppstroms_inflode` tyst tillbaka till faktor 1)."""


def fonster(f: int) -> tuple[tuple[float, float, float, float], tuple[float, float, float, float], int]:
    """(projektfönster, yttre fönster uppströms, celler per sida) relativt projektets SV-hörn.

    Projektfönstret har samma norra kant som projektrutan (uppströms), och sidan och avståndet till
    omgivningens kant är jämna multiplar av `KMAX` celler. Med 8 m: 1 856 m och 1 472 m.
    """
    n = int(g.SIDA_M // f) // KMAX * KMAX
    o = int(1500 // f) // KMAX * KMAX
    s, b = n * f, o * f
    return (0.0, g.SIDA_M - s, float(s), g.SIDA_M), (-float(b), g.SIDA_M - s, float(s), g.SIDA_M + b), n


def grov_mosaik(fokus_rel: tuple[float, float, float, float], f: int, hus: bool = False) -> dict[str, Any]:
    """Mosaiken för `fokus_rel` (öppningar tillämpade) nedskalad f gånger."""
    from sankgraf.hierarki import _applicera_oppningar
    from sankgraf.typer import MARKSLAG_BYGGNAD
    from testsvit.k1_io import GeoTransformInfo

    m = g.las_mosaik_sankgraf(g.fokus_abs(fokus_rel))
    if hus:
        fi.lagg_till_hus(m)
    z, ms = m["mark_z"], m["markslag"]
    if m["oppningar"]:
        z, ms = _applicera_oppningar(z, ms, m["geo"], m["oppningar"])
    h, b = z.shape
    hg, bg = h // f, b // f
    zz = np.asarray(z[: hg * f, : bg * f], dtype=np.float64).reshape(hg, f, bg, f)
    zg = zz.mean(axis=(1, 3)).astype(np.float32)
    msb = ms[: hg * f, : bg * f].reshape(hg, f, bg, f)
    koder = np.unique(msb)
    andel = np.stack([(msb == k).mean(axis=(1, 3)) for k in koder])
    vanligast_ej_bygg = koder[np.argmax(np.where((koder == MARKSLAG_BYGGNAD)[:, None, None], -1.0, andel), axis=0)]
    bygg_andel = (msb == MARKSLAG_BYGGNAD).mean(axis=(1, 3))
    msg = np.where(bygg_andel >= 0.5, MARKSLAG_BYGGNAD, vanligast_ej_bygg).astype(np.uint8)
    geo = m["geo"]
    geo_g = GeoTransformInfo(bredd=bg, hojd=hg, x_min=geo.x_min, y_max=geo.y_max,
                             pixelstorlek_x=geo.pixelstorlek_x * f, pixelstorlek_y=geo.pixelstorlek_y * f,
                             epsg=geo.epsg, dtype="float32")  # fmt: skip
    return {"mark_z": zg, "markslag": msg, "geo": geo_g}


def projekt_ur(a: NDArray[Any], geo: Any, n: int) -> NDArray[np.float64]:
    px = float(geo.pixelstorlek_x)
    c0 = int(round((g.E0_M - float(geo.x_min)) / px))
    r0 = int(round((float(geo.y_max) - (g.N0_M + g.SIDA_M)) / px))
    ut = np.asarray(a, dtype=np.float64)[r0 : r0 + n, c0 : c0 + n]
    return np.where(np.isfinite(ut), ut, 0.0)


def kor(variant: str, f: int, slut: float | None) -> dict[str, Any]:
    from tvad.lokal_troghet import kor_2d_lokal_troghet
    from tvad.uppstroms_inflode import extrahera_uppstroms_inflode

    t0 = time.perf_counter()
    tider, mmh, regn_mm = g.regn_serie()
    info: dict[str, Any] = {"variant": variant, "cell_m": f, "slut_tid_s": slut or tider[-1]}
    rand = None
    hus = variant.endswith("_hus")
    info["nytt_hus"] = hus
    proj, yttre, n = fonster(f)
    info["projektfonster_relativt_m"] = list(proj)
    info["yttre_fonster_relativt_m"] = list(yttre)
    if variant.startswith("B"):
        m = grov_mosaik(yttre, f, hus)
    else:
        m = grov_mosaik(proj, f, hus)
    if variant.startswith("E"):
        # Förberäkningen: läs det sparade randinflödet (ur `D<f>f4`, utan nytt hus), räkna inget utanför.
        from tvad.uppstroms_inflode import RandInflode

        t1 = time.perf_counter()
        kalla = g.DATA / "inflode" / f"D{f}f4.json"
        rand = RandInflode.fran_dict(json.loads(kalla.read_text(encoding="utf-8")))
        info["inflode"] = {"fil": str(kalla.relative_to(g.DATA)), "tid_las_s": round(time.perf_counter() - t1, 2),
                           **rand.sammanfattning(tider[0], slut or tider[-1])}  # fmt: skip
    if variant.startswith(("C", "D")):
        y = grov_mosaik(yttre, f, hus)
        metod = "tid_area_manning" if variant.startswith("C") else "grov_2d"
        kf = int(variant.removesuffix("_hus").split("f")[-1]) if variant.startswith("D") else 4
        t1 = time.perf_counter()
        rand = extrahera_uppstroms_inflode(
            y["mark_z"], y["markslag"], y["geo"], m["geo"], tider, mmh, slut_tid_s=slut, metod=metod,
            avtappning_mm_h=0.0, dt_hydrograf_s=10.0, grov_subgrid_faktor=kf,
        )  # fmt: skip
        info["inflode"] = {
            "metod": metod, "grov_subgrid_faktor": kf if metod == "grov_2d" else None,
            "tid_s": round(time.perf_counter() - t1, 1), "yttre_celler": int(y["mark_z"].size),
            **rand.sammanfattning(tider[0], slut or tider[-1]),
        }  # fmt: skip
        (g.DATA / "inflode").mkdir(parents=True, exist_ok=True)
        (g.DATA / "inflode" / f"{variant}.json").write_text(json.dumps(rand.till_dict()) + "\n", encoding="utf-8")
        del y
    info["celler"] = int(m["mark_z"].size)
    t2 = time.perf_counter()
    res = kor_2d_lokal_troghet(m["mark_z"], m["markslag"], m["geo"], tider, mmh, slut_tid_s=slut,
                               oppna_rander=True, rand_inflode=rand)  # fmt: skip
    info["tid_2d_s"] = round(time.perf_counter() - t2, 1)
    d = projekt_ur(res.max_djup_m, m["geo"], n).astype(np.float32)
    UT.mkdir(parents=True, exist_ok=True)
    np.save(UT / f"{variant}.npy", d)
    ru = resource.getrusage(resource.RUSAGE_SELF)
    ru_b = resource.getrusage(resource.RUSAGE_CHILDREN)
    info.update({
        "anvande_rust": bool(res.anvande_rust), "antal_tidssteg": int(res.antal_tidssteg),
        "tid_totalt_s": round(time.perf_counter() - t0, 1),
        "cpu_s": round(ru.ru_utime + ru.ru_stime + ru_b.ru_utime + ru_b.ru_stime, 1),
        "maxrss_mb": round(ru.ru_maxrss / 1024.0, 1), "maxrss_barn_mb": round(ru_b.ru_maxrss / 1024.0, 1),
        "belastning": [round(x, 2) for x in os.getloadavg()],
        "volymbalans": {"in_m3": round(res.in_m3, 1), "rand_in_m3": round(res.rand_in_m3, 1),
                        "ut_m3": round(res.ut_m3, 1), "lagrat_m3": round(res.lagrat_m3, 1),
                        "volymfel_rel": res.volymfel_rel},
        "max_djup_omradet_m": round(float(d.max()), 3),
        "volym_omradet_m3": round(float(d.astype(np.float64).sum()) * f * f, 1),
    })  # fmt: skip
    return info


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    p.add_argument("--variant", required=True)
    p.add_argument("--cell-m", type=int, default=4)
    p.add_argument("--slut-tid-s", type=float, default=None)
    a = p.parse_args(argv)
    info = kor(a.variant, a.cell_m, a.slut_tid_s)
    UT.mkdir(parents=True, exist_ok=True)
    (UT / f"{a.variant}.matt.json").write_text(json.dumps(info, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(info, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
