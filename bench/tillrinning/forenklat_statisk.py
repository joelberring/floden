# ruff: noqa: E501
"""P1b: statisk fyllning i projektrutan med förenklad tillrinning utifrån (en variant per körning).

Kör från repots rot (efter `generera.py` och `forenklat_inflode.py`):

    PYTHONPATH=src python bench/tillrinning/forenklat_statisk.py --variant A_rep

Varianter (alla räknar projektrutan 1 874 x 1 874 m i full upplösning, utom `B_*`):

- `A_rep`: bara projektrutan, fri kant (som P1:s `0`). Kontroll att vägen här ger samma djup som
  kärnans körning i P1.
- `C_tam`: projektrutan + randinflödets volym ur `tid_area_manning` (förberäknad fil), lagd som
  extra regn i ingångscellen. Samma volym som 2D-lösaren skulle få in före regnets slut.
- `C_tam_hela`: som `C_tam`, men med hela regnet på varje ingångs tillrinningsyta (ingen klippning
  vid regnets slut). Den statiska gränsen för metoden.
- `E_mag`: förberäknad statisk tillrinning med magasin: varje ingångs volym = regnet på dess yta
  minus vattnet som ligger kvar i den ytans sänkor i en EN gång gjord statisk fyllning av hela
  omgivningen (facit B:s djup utanför rutan, eller samma sak räknad på 4 m-celler: `E_mag4`).
- `*_hus`: samma, men med ett nytt hus i projektrutan och den SPARADE (ej omräknade) tillrinningen.
  `A_hus` och `B_hus` finns för att jämföra mot.
- `F_*`: nedströms (se `forenklat_nedstroms.py`).

Djupet i projektrutan sparas som `data/forenklat/<variant>.npy` (float32). Tid, minne och
volymbalans skrivs till `data/forenklat/<variant>.matt.json`.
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
INAT_CELLER = 3
"""Ingångscellen ligger i rutans yttersta rad/kolumn, som i sänkgrafen är fritt utlopp: vatten som
läggs där rinner direkt ut igen. Volymen läggs därför `INAT_CELLER` celler in från kanten, rakt in
från ingångscellen (2D-lösaren stänger i stället utloppet i ingångscellerna, `forbered_rand_inflode`)."""


def _inat(rad: int, kol: int, n: int, k: int) -> tuple[int, int]:
    """Flyttar en randcell `k` celler in i rutan (från den eller de sidor den ligger på)."""
    if rad <= 0:
        rad = k
    elif rad >= n - 1:
        rad = n - 1 - k
    if kol <= 0:
        kol = k
    elif kol >= n - 1:
        kol = n - 1 - k
    return rad, kol
PROJEKT = (0.0, 0.0, g.SIDA_M, g.SIDA_M)
UPP1500 = fi.YTTRE["upp1500"]


def injektion_fran_inflode(fil: Path, n: int, hela: bool, regn_mm: float) -> tuple[NDArray[np.float64], dict[str, Any]]:
    """Volym (m³) per projektcell ur en sparad `RandInflode` (förberäkningen)."""
    from tvad.uppstroms_inflode import RandInflode

    inf = RandInflode.fran_dict(json.loads(fil.read_text(encoding="utf-8")))
    vol = np.zeros((n, n), dtype=np.float64)
    tot = 0.0
    for p in inf.punkter:
        v = p.yttre_tillrinning_m2 * regn_mm / 1000.0 if hela else p.volym_m3()
        vol[_inat(p.rad, p.kol, n, INAT_CELLER)] += v
        tot += v
    return vol, {"inflode_fil": str(fil.relative_to(g.DATA)), "punkter": len(inf.punkter),
                 "injicerad_volym_m3": round(tot, 1), "hela_regnet": hela}  # fmt: skip


def injektion_med_magasin(fil: Path, n: int, regn_mm: float) -> tuple[NDArray[np.float64], dict[str, Any]]:
    """Volym per ingång = regn på ytan minus kvarliggande vatten (förberäknad, `forenklat_magasin.py`)."""
    d = json.loads(fil.read_text(encoding="utf-8"))
    vol = np.zeros((n, n), dtype=np.float64)
    tot = 0.0
    for post in d["ingangar"]:
        v = max(0.0, float(post["volym_m3"]))
        vol[_inat(int(post["rad"]), int(post["kol"]), n, INAT_CELLER)] += v
        tot += v
    return vol, {"magasin_fil": str(fil.relative_to(g.DATA)), "ingangar": len(d["ingangar"]),
                 "injicerad_volym_m3": round(tot, 1)}  # fmt: skip


STANG_HOJNING_M = 100.0
"""Stängd kant: randcellerna höjs så mycket att inget vatten kan rinna ut över dem."""


def _ingangsceller(n: int) -> list[tuple[int, int]]:
    """Randcellerna där vatten utifrån kommer in enligt flödesfältet (förberäknade filer)."""
    d = json.loads((g.DATA / "inflode" / "magasin_upp1500.json").read_text(encoding="utf-8"))
    return [(int(p["rad"]), int(p["kol"])) for p in d["ingangar"]]


def stang_kant(m: dict[str, Any], hur: str) -> int:
    """Stänger utloppet uppströms: `sida` = hela norra och västra kanten, `ing` = bara ingångscellerna."""
    z = m["mark_z"]
    n = z.shape[0]
    mask = np.zeros(z.shape, dtype=np.bool_)
    if hur == "sida":
        mask[0, :] = True
        mask[:, 0] = True
    else:
        for r, c in _ingangsceller(n):
            mask[r, c] = True
    z[mask] = z[mask] + np.float32(STANG_HOJNING_M)
    return int(mask.sum())


def kor(variant: str) -> dict[str, Any]:
    t0 = time.perf_counter()
    delar = variant.split("_")
    hus = "hus" in delar
    stang = "sida" if "sida" in delar else ("ing" if "ing" in delar else None)
    bas = "_".join(d for d in delar if d not in ("hus", "sida", "ing"))
    if bas == "A_rep":
        bas = "A"
    fokus_rel = UPP1500 if bas == "B" else PROJEKT
    m = g.las_mosaik_sankgraf(g.fokus_abs(fokus_rel))
    info: dict[str, Any] = {"variant": variant, "fokus_relativt_m": list(fokus_rel)}
    if hus:
        info["nytt_hus_celler"] = fi.lagg_till_hus(m)
    if stang is not None:
        if bas == "B":
            raise SystemExit("B räknas med hela omgivningen; ingen kant att stänga.")
        info["stangd_kant"] = {"hur": stang, "celler": stang_kant(m, stang), "hojning_m": STANG_HOJNING_M}
    _, _, regn_mm = g.regn_serie()
    regn_m = regn_mm / 1000.0
    h, b = m["mark_z"].shape
    info["celler"] = int(h * b)
    regn: float | NDArray[np.float64] = regn_m
    if bas in ("C_tam", "C_tam_hela"):
        vol, inj = injektion_fran_inflode(g.DATA / "inflode" / "tid_area_manning_upp1500.json", h, bas == "C_tam_hela", regn_mm)
    elif bas.startswith("E_mag"):
        namn = "magasin_upp1500" + ("_4m" if bas == "E_mag4" else "")
        vol, inj = injektion_med_magasin(g.DATA / "inflode" / f"{namn}.json", h, regn_mm)
    else:
        vol, inj = None, {}
    if vol is not None:
        regn = np.full((h, b), regn_m, dtype=np.float64) + vol / (
            float(m["geo"].pixelstorlek_x) * float(m["geo"].pixelstorlek_y)
        )
        info["injektion"] = inj
    t_las = time.perf_counter() - t0
    t1 = time.perf_counter()
    graf, res = g.statisk_fyllning_fran_mosaik(m, regn)
    t_fyll = time.perf_counter() - t1
    d = g.omrade_ur(res.djup_m, graf.geo).astype(np.float32)
    UT.mkdir(parents=True, exist_ok=True)
    np.save(UT / f"{variant}.npy", d)
    ru = resource.getrusage(resource.RUSAGE_SELF)
    info.update({
        "tid_las_s": round(t_las, 1),
        "tid_sankgraf_och_fyllning_s": round(t_fyll, 1),
        "tid_totalt_s": round(time.perf_counter() - t0, 1),
        "cpu_s": round(ru.ru_utime + ru.ru_stime, 1),
        "maxrss_mb": round(ru.ru_maxrss / 1024.0, 1),
        "belastning": [round(x, 2) for x in os.getloadavg()],
        "volymbalans": {"in_m3": round(res.in_m3, 1), "lagrat_m3": round(res.lagrat_m3, 1),
                        "ut_m3": round(res.ut_m3, 1), "volymfel_rel": res.volymfel_rel},
        "max_djup_omradet_m": round(float(d.max()), 3),
        "volym_omradet_m3": round(float(d.astype(np.float64).sum()), 1),
    })  # fmt: skip
    return info


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    p.add_argument("--variant", required=True)
    p.add_argument("--inat", type=int, default=INAT_CELLER)
    a = p.parse_args(argv)
    globals()["INAT_CELLER"] = a.inat
    info = kor(a.variant)
    info["inat_celler"] = a.inat
    (UT / f"{a.variant}.matt.json").write_text(json.dumps(info, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(info, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
