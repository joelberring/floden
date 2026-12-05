# ruff: noqa: E501
"""P1b: förberäknad statisk tillrinning MED uppströms magasin (variant E_mag / E_mag4).

Kör från repots rot (efter `generera.py`, och för `--kalla B` efter P1:s `matning.py`):

    PYTHONPATH=src python bench/tillrinning/forenklat_magasin.py --kalla B      # facit B:s djup
    PYTHONPATH=src python bench/tillrinning/forenklat_magasin.py --kalla grov4  # egen fyllning på 4 m

Idén: hela omgivningen fylls statiskt EN gång (som en förberäkning för geografin). För ett projekt
delas omgivningen upp efter vilken randcell i projektrutan vattnet når (samma flödesfält som
`tid_area_manning`: `sankgraf.avrinningsnat.berakna_avrinningsfalt`, priority-flood + D8). Varje
ingångs volym = regnet på dess yta minus vattnet som ligger kvar på den ytan i den förberäknade
fyllningen. Inget här ändrar någon lösare; det är en mätning av om en sådan förenkling bär.

- `--kalla B`: kvarliggande vatten ur P1:s körning `statisk_upp1500` (1 m, kärnans väg). Det är
  den dyra förberäkningen (11,4 M celler, ca 2,3 GB) och används här för att se vad metoden ger
  när förberäkningen är exakt.
- `--kalla grov4`: samma sak med en egen statisk fyllning på 4 m-celler (medelhöjd per 4 x 4
  celler), utan brytlinjer, öppningar och takvatten. Billig förberäkning.

Skriver `data/inflode/magasin_upp1500[_4m].json` (ingångar med rad, kol, volym) och `.matt.json`.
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

GROV = 4


def ingangar(z: NDArray[np.float32], ms: NDArray[np.uint8], geo: Any, bryt: list[Any], r0: int, c0: int, n: int) -> NDArray[np.int64]:
    """Index (platt, yttre rutnätet) för den ingångscell i projektrutan som varje cell rinner till, −1 annars.

    Samma regel som i `extrahera_uppstroms_inflode`: följ `flow_to` tills första cellen i rutan.
    """
    from sankgraf.avrinningsnat import berakna_avrinningsfalt
    from sankgraf.typer import MARKSLAG_BYGGNAD

    z64 = np.asarray(z, dtype=np.float64)
    aktiv = np.asarray((ms != MARKSLAG_BYGGNAD) & np.isfinite(z64), dtype=np.bool_)
    flow_to, ordning, _ = berakna_avrinningsfalt(
        z64, aktiv, None, pixel_m=float(geo.pixelstorlek_x), x_min=geo.x_min, y_max=geo.y_max, brytlinjer=bryt
    )
    h, b = z.shape
    i_mal = np.zeros((h, b), dtype=np.bool_)
    i_mal[r0 : r0 + n, c0 : c0 + n] = True
    i_mal_l = i_mal.ravel().tolist()
    ing = [-1] * (h * b)
    fl = flow_to.tolist()
    for u in ordning.tolist():
        if i_mal_l[u]:
            continue
        v = fl[u]
        if v < 0:
            continue
        if i_mal_l[v]:
            ing[u] = v
        else:
            ing[u] = ing[v]
    return np.asarray(ing, dtype=np.int64)


def grov_fyllning(m: dict[str, Any], regn_m: float) -> NDArray[np.float64]:
    """Statisk fyllning på 4 m-celler; djupet tillbaka på 1 m-rutnätet (samma djup i 4 x 4 celler)."""
    from sankgraf.fyllning import statisk_fyllning
    from sankgraf.hierarki import bygg_sankgraf
    from sankgraf.typer import MARKSLAG_BYGGNAD
    from testsvit.k1_io import GeoTransformInfo

    z = np.asarray(m["mark_z"], dtype=np.float64)
    h, b = z.shape
    hg, bg = h // GROV, b // GROV
    zz = z[: hg * GROV, : bg * GROV].reshape(hg, GROV, bg, GROV)
    bygg = (m["markslag"][: hg * GROV, : bg * GROV] == MARKSLAG_BYGGNAD).reshape(hg, GROV, bg, GROV)
    zg = zz.mean(axis=(1, 3)).astype(np.float32)
    slag_g = np.where(bygg.mean(axis=(1, 3)) >= 0.5, MARKSLAG_BYGGNAD, 1).astype(np.uint8)
    geo = m["geo"]
    geo_g = GeoTransformInfo(bredd=bg, hojd=hg, x_min=geo.x_min, y_max=geo.y_max,
                             pixelstorlek_x=geo.pixelstorlek_x * GROV, pixelstorlek_y=geo.pixelstorlek_y * GROV,
                             epsg=geo.epsg, dtype="float32")  # fmt: skip
    graf = bygg_sankgraf(zg, np.zeros_like(zg), slag_g, geo_g)
    res = statisk_fyllning(graf, regn_m)
    d = np.zeros((h, b), dtype=np.float64)
    d[: hg * GROV, : bg * GROV] = np.repeat(np.repeat(np.asarray(res.djup_m, dtype=np.float64), GROV, 0), GROV, 1)
    return d


def main(argv: list[str] | None = None) -> int:
    from sankgraf.hierarki import _applicera_oppningar
    from testsvit.k1_io import las_geotiff

    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    p.add_argument("--kalla", choices=("B", "grov4"), required=True)
    a = p.parse_args(argv)
    t0 = time.perf_counter()
    m = g.las_mosaik_sankgraf(g.fokus_abs(fi.YTTRE["upp1500"]))
    z, ms = m["mark_z"], m["markslag"]
    if m["oppningar"]:
        z, ms = _applicera_oppningar(z, ms, m["geo"], m["oppningar"])
    geo = m["geo"]
    px = float(geo.pixelstorlek_x)
    n = int(round(g.SIDA_M / px))
    c0 = int(round((g.E0_M - float(geo.x_min)) / px))
    r0 = int(round((float(geo.y_max) - (g.N0_M + g.SIDA_M)) / px))
    _, _, regn_mm = g.regn_serie()
    t_fore = time.perf_counter()
    if a.kalla == "B":
        dB, geoB = las_geotiff(g.DATA / "resultat" / "statisk_upp1500.tif")
        if (geoB.hojd, geoB.bredd) != z.shape or abs(geoB.x_min - geo.x_min) > 1e-6:
            raise SystemExit("statisk_upp1500.tif har inte samma rutnät som den yttre mosaiken.")
        djup = np.where(np.isfinite(dB), np.asarray(dB, dtype=np.float64), 0.0)
        namn = "magasin_upp1500"
    else:
        djup = grov_fyllning(m, regn_mm / 1000.0)
        namn = "magasin_upp1500_4m"
    t_forberakning = time.perf_counter() - t_fore
    t1 = time.perf_counter()
    ing = ingangar(z, ms, geo, m["brytlinjer"], r0, c0, n)
    t_falt = time.perf_counter() - t1
    from sankgraf.typer import MARKSLAG_BYGGNAD

    aktiv = (ms != MARKSLAG_BYGGNAD) & np.isfinite(z)
    regn_cell = np.where(aktiv, px * px * regn_mm / 1000.0, 0.0).ravel()
    lagrat_cell = (djup * px * px).ravel()
    sel = ing >= 0
    nyck = ing[sel]
    uniq, inv = np.unique(nyck, return_inverse=True)
    regn_k = np.bincount(inv, weights=regn_cell[sel])
    lagr_k = np.bincount(inv, weights=lagrat_cell[sel])
    yta_k = np.bincount(inv, weights=np.where(aktiv.ravel(), px * px, 0.0)[sel])
    b_y = z.shape[1]
    ut_ing = []
    for k, v in enumerate(uniq.tolist()):
        rr, cc = divmod(v, b_y)
        ut_ing.append({"rad": rr - r0, "kol": cc - c0, "yta_m2": round(float(yta_k[k]), 1),
                       "regn_m3": round(float(regn_k[k]), 3), "kvar_m3": round(float(lagr_k[k]), 3),
                       "volym_m3": round(max(0.0, float(regn_k[k] - lagr_k[k])), 3)})  # fmt: skip
    ut = g.DATA / "inflode"
    ut.mkdir(parents=True, exist_ok=True)
    (ut / f"{namn}.json").write_text(json.dumps({"kalla": a.kalla, "ingangar": ut_ing}) + "\n", encoding="utf-8")
    ru = resource.getrusage(resource.RUSAGE_SELF)
    info = {
        "kalla": a.kalla, "fil": f"inflode/{namn}.json", "ingangar": len(ut_ing),
        "yttre_celler": int(z.size),
        "tid_forberakning_s": round(t_forberakning, 1), "tid_flodesfalt_s": round(t_falt, 1),
        "tid_totalt_s": round(time.perf_counter() - t0, 1),
        "cpu_s": round(ru.ru_utime + ru.ru_stime, 1), "maxrss_mb": round(ru.ru_maxrss / 1024.0, 1),
        "belastning": [round(x, 2) for x in os.getloadavg()],
        "volymkontroll": {
            "yta_som_rinner_till_rutan_m2": round(float(yta_k.sum()), 1),
            "regn_pa_ytan_m3": round(float(regn_k.sum()), 1),
            "kvar_i_sankor_m3": round(float(lagr_k.sum()), 1),
            "inflode_m3": round(sum(i["volym_m3"] for i in ut_ing), 1),
            "ingangar_med_mer_kvar_an_regn": sum(1 for i in ut_ing if i["kvar_m3"] > i["regn_m3"]),
        },
    }  # fmt: skip
    (ut / f"{namn}.matt.json").write_text(json.dumps(info, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(info, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
