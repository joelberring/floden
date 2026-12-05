# ruff: noqa: E501
"""P1c: hydrologiskt skuren ruta + förberäknad sänkgrafkaskad (prototyp, `docs/UPPSTROMS-METOD.md`).

Kör från repots rot (efter `generera.py`; P1:s och P1b:s data används):

    PYTHONPATH=src python bench/tillrinning/uppstroms_metod.py forbered --geografi huvud
    PYTHONPATH=src python bench/tillrinning/uppstroms_metod.py projekt --geografi huvud [--hus]
    PYTHONPATH=src python bench/tillrinning/uppstroms_metod.py jamforelse --geografi vall_upp --fall idag|upp500|hus_facit

Geografier (alla påhittade, P1:s värld):

- `huvud`: projektrutan + 1 500 m uppströms (norr och väster), samma yta som facit B (`upp1500`).
- `vall_upp`: som `huvud` med en 3 m hög vall 60–70 m norr om rutan (utan trumma) som stänger inne
  vatten uppströms; vallen slutar 300 m före rutans östra kant så att vattnet kan rinna runt.
- `flack`: som `huvud`, men terrängen norr om rutan (från 50 m, fullt från 150 m) görs flack:
  grundlutningen tas bort och ojämnheterna krymps till en tiondel. Vattnet kan där gå mot rutan
  eller bort mot världens kant.
- `vall_ned`: projektrutan + 500 m nedströms (söder och öster) med P1b:s vall 30–40 m söder om
  rutan (facit = P1b:s `Sned_vall`).

`forbered` är engångskostnaden per geografi: sänkgrafen i full upplösning, statisk fyllning av
nuläget (= facit för geografin) och kaskaden per rotsänka. Sparas som `.npy`-filer (läses med
mmap) och en nodtabell i `data/p1c/<geografi>/`.

`projekt` är kostnaden per projektkörning: den hydrologiska rutan ur den sparade grafen, K1-rutorna
för den, sänkgrafen och den statiska fyllningen med inflödet ur kaskaden. Med `--hus` läggs P1b:s
påhittade hus in i projektrutan (kaskaden räknas inte om).
"""

from __future__ import annotations

import argparse
import json
import os
import resource
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

HAR = Path(__file__).resolve().parent
sys.path.insert(0, str(HAR))

import forenklat_gemensamt as g  # noqa: E402
import forenklat_inflode as fi  # noqa: E402

UT = g.DATA / "p1c"
PROJEKT_REL = (0.0, 0.0, g.SIDA_M, g.SIDA_M)
GEOGRAFI_REL = {
    "huvud": (-1500.0, 0.0, g.SIDA_M, g.SIDA_M + 1500.0),
    "vall_upp": (-1500.0, 0.0, g.SIDA_M, g.SIDA_M + 1500.0),
    "flack": (-1500.0, 0.0, g.SIDA_M, g.SIDA_M + 1500.0),
    "vall_ned": (0.0, -500.0, g.SIDA_M + 500.0, g.SIDA_M),
}
UPP500_REL = (-500.0, 0.0, g.SIDA_M, g.SIDA_M + 500.0)
TAK_M = 300.0
"""Utvidgningens tak (m utanför projektrutan). Större sänkor delas vid en lägre tröskel (flaggas)."""

VALL_UPP_Y = (g.SIDA_M + 60.0, g.SIDA_M + 70.0)
VALL_UPP_X = (-1500.0, g.SIDA_M - 300.0)
VALL_UPP_HOJD_M = 3.0
FLACK_Y = (g.SIDA_M + 50.0, g.SIDA_M + 150.0)
FLACK_KRYMP = 0.1
FLACK_NIVA_M: float | None = None
"""Referensnivån för den flacka ytan (RH 2000). Sätts av `_flack_niva` första gången, ur rutorna
längs linjen y = rutans norra kant + 150 m (samma värde i alla mosaiker)."""


# ---------------------------------------------------------------- ändringar av världen


def _xy(geo: Any, form: tuple[int, int]) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    h, b = form
    x = float(geo.x_min) + (np.arange(b) + 0.5) * float(geo.pixelstorlek_x) - g.E0_M
    y = float(geo.y_max) - (np.arange(h) + 0.5) * float(geo.pixelstorlek_y) - g.N0_M
    return x, y


def _flack_niva() -> float:
    global FLACK_NIVA_M
    if FLACK_NIVA_M is None:
        fil = UT / "flack_niva.json"
        if fil.is_file():
            FLACK_NIVA_M = float(json.loads(fil.read_text())["niva_m"])
        else:
            y = FLACK_Y[1]
            m = g.las_mosaik_sankgraf(g.fokus_abs((-1500.0, y - 1.0, g.SIDA_M, y + 1.0)))
            x, _ = _xy(m["geo"], m["mark_z"].shape)
            det = m["mark_z"].astype(np.float64) - 0.004 * (y - g.SIDA_M) + 0.002 * x[None, :]
            FLACK_NIVA_M = float(np.nanmean(det))
            UT.mkdir(parents=True, exist_ok=True)
            fil.write_text(json.dumps({"niva_m": FLACK_NIVA_M}))
    return FLACK_NIVA_M


def andra_varlden(m: dict[str, Any], geografi: str) -> dict[str, Any]:
    """Lägger geografins påhittade ändring i en mosaik (samma resultat oavsett mosaikens utsnitt)."""
    z = m["mark_z"]
    x, y = _xy(m["geo"], z.shape)
    info: dict[str, Any] = {}
    if geografi == "vall_upp":
        r = (y >= VALL_UPP_Y[0]) & (y < VALL_UPP_Y[1])
        c = (x >= VALL_UPP_X[0]) & (x < VALL_UPP_X[1])
        z[np.ix_(r, c)] += np.float32(VALL_UPP_HOJD_M)
        info["vall_celler"] = int(r.sum() * c.sum())
    elif geografi == "flack":
        niva = _flack_niva()
        w = np.clip((y - FLACK_Y[0]) / (FLACK_Y[1] - FLACK_Y[0]), 0.0, 1.0)
        rader = np.flatnonzero(w > 0)
        if rader.size:
            zz = z[rader].astype(np.float64)
            det = zz - 0.004 * (y[rader, None] - g.SIDA_M) + 0.002 * x[None, :]
            ny = niva + FLACK_KRYMP * (det - niva)
            z[rader] = (zz + w[rader, None] * (ny - zz)).astype(np.float32)
        info["flack_celler"] = int(rader.size * z.shape[1])
    elif geografi == "vall_ned":
        import forenklat_nedstroms as fn

        info["vall_celler"] = fn.lagg_vall(m)
    return info


def _mosaik(rel: tuple[float, float, float, float], geografi: str, hus: bool = False) -> dict[str, Any]:
    m = g.las_mosaik_sankgraf(g.fokus_abs(rel))
    m["andring"] = andra_varlden(m, geografi)
    if hus:
        m["andring"]["nytt_hus_celler"] = fi.lagg_till_hus(m)
    return m


def _matt(t0: float) -> dict[str, Any]:
    ru = resource.getrusage(resource.RUSAGE_SELF)
    return {"tid_s": round(time.perf_counter() - t0, 1), "cpu_s": round(ru.ru_utime + ru.ru_stime, 1),
            "maxrss_mb": round(ru.ru_maxrss / 1024.0, 1), "belastning": [round(v, 2) for v in os.getloadavg()]}  # fmt: skip


# ---------------------------------------------------------------- engångskostnad per geografi


# ---------------------------------------------------------------- engångskostnad per geografi


def forbered(geografi: str) -> dict[str, Any]:
    """Sänkgrafen och fyllningen för hela geografin, sparad med `sankgraf.uppstroms.forbered`."""
    from sankgraf.uppstroms import forbered as src_forbered

    t0 = time.perf_counter()
    m = _mosaik(GEOGRAFI_REL[geografi], geografi)
    _, _, regn_mm = g.regn_serie()
    regn_m = regn_mm / 1000.0
    graf, res = g.statisk_fyllning_fran_mosaik(m, regn_m)
    t_graf = time.perf_counter() - t0
    meta = src_forbered(graf, res.nod_niva_rh2000, regn_m, UT / geografi, lagrat_m3=res.lagrat_m3)
    np.save(UT / f"{geografi}_facit.npy", g.omrade_ur(res.djup_m, graf.geo).astype(np.float32))
    info = {"steg": "forbered", "geografi": geografi, **meta, "andring": m["andring"], "celler": int(graf.mark_z.size),
            "tid_graf_och_fyllning_s": round(t_graf, 1), "kontroll": {"kvar_overforingar_m3": round(meta["kvar_i_sankor_m3"], 1),
            "lagrat_fyllning_m3": round(res.lagrat_m3, 1)}, **_matt(t0)}  # fmt: skip
    (UT / f"{geografi}_forbered.matt.json").write_text(json.dumps(info, indent=2, ensure_ascii=False))
    return info


# ---------------------------------------------------------------- kostnad per projekt


def dynamik_ur_graf(graf: Any, extra_yta_m2: dict[int, float] | None = None) -> tuple[NDArray[np.float32], NDArray[np.float32]]:
    """`vatten.dynamik` (händelsestyrd, Stockholms förvalsregn) på en färdig graf; inflödet utifrån
    som extra avrinningsyta på lövet det rinner till (samma regnförlopp, rätt volym, ingen fördröjning).
    Ger maxdjup och tid till 0,1 m i projektrutan."""
    from dynamik.handelsestyrd import kor_dynamik_handelsestyrd

    if extra_yta_m2:
        noder = dict(graf.noder)
        for nid, a in extra_yta_m2.items():
            noder[nid] = replace(noder[nid], avrinningsyta_m2=noder[nid].avrinningsyta_m2 + a)
        graf = replace(graf, noder=noder)
    tider, mm_h, _ = g.regn_serie()
    res = kor_dynamik_handelsestyrd(graf, tider, mm_h)
    d = g.omrade_ur(res.max_djup_m, graf.geo).astype(np.float32)
    t = np.asarray(res.tid_till_0_1m_s, dtype=np.float64)
    px = float(graf.geo.pixelstorlek_x)
    c0 = int(round((g.E0_M - float(graf.geo.x_min)) / px))
    r0 = int(round((float(graf.geo.y_max) - (g.N0_M + g.SIDA_M)) / px))
    n = int(round(g.SIDA_M / px))
    return d, t[r0 : r0 + n, c0 : c0 + n].astype(np.float32)


def kor_projekt(geografi: str, hus: bool = False, tak_m: float = TAK_M, utan_inflode: bool = False,
                marginal_m: float = 0.3, dynamik: bool = False) -> dict[str, Any]:  # fmt: skip
    """En projektkörning med `sankgraf.uppstroms` (samma funktioner som kärnans avstängda väg)."""
    from sankgraf.hierarki import bygg_sankgraf
    from sankgraf.uppstroms import (
        Forberakning,
        forbered_mosaik,
        hydrologisk_ruta,
        inflode,
        lacka_vid_kanten,
    )

    t0 = time.perf_counter()
    f = Forberakning.las(UT / geografi)
    prc = f.rc(*g.fokus_abs(PROJEKT_REL))
    hr = hydrologisk_ruta(f, prc, tak_m=tak_m, marginal_m=marginal_m)
    rc = hr.bbox
    x0, y0, x1, y1 = f.xy(*rc)
    m = _mosaik((x0 - g.E0_M, y0 - g.N0_M, x1 - g.E0_M, y1 - g.N0_M), geografi, hus)
    m["mark_z"], m["recipient"], Wb, kap_inj, kap_info = forbered_mosaik(f, hr, rc, m["mark_z"], m["recipient"], marginal_m=marginal_m)
    t_las = time.perf_counter() - t0
    _, _, regn_mm = g.regn_serie()
    regn_m = regn_mm / 1000.0
    t1 = time.perf_counter()
    graf_w = bygg_sankgraf(m["mark_z"], m["osak_z"], m["markslag"], m["geo"], brytlinjer=m["brytlinjer"],
                           oppningar=m["oppningar"], recipient_mask=m["recipient"])  # fmt: skip
    inf = inflode(f, hr, rc, Wb, graf_w.cell_till_nod, graf_w.markslag, graf_w.mark_z, regn_m, kap_inj)
    del graf_w
    graf, res = g.statisk_fyllning_fran_mosaik(m, regn_m if utan_inflode else inf.regn_m)
    t_fyll = time.perf_counter() - t1
    d = g.omrade_ur(res.djup_m, graf.geo).astype(np.float32)
    dyn_info: dict[str, Any] = {}
    if dynamik:
        t2 = time.perf_counter()
        extra = inf.extra_yta_m2(graf.cell_till_nod, regn_m)
        dd, tt = dynamik_ur_graf(graf, extra)
        dyn_info = {"tid_dynamik_s": round(time.perf_counter() - t2, 1), "extra_yta_m2": round(sum(extra.values()), 1)}
        sfx = "_hus" if hus else ""
        np.save(UT / f"{geografi}_dyn_metod{sfx}.npy", dd)
        np.save(UT / f"{geografi}_dyn_metod{sfx}_t01.npy", tt)
    lacka = lacka_vid_kanten(res.djup_m, res.vattenniva_rh2000, graf.mark_z, Wb)
    namn = (f"{geografi}_metod" + ("_hus" if hus else "") + (f"_tak{int(tak_m)}" if tak_m != TAK_M else "")
            + (f"_marg{marginal_m:g}" if marginal_m != 0.3 else "") + ("_utan_inflode" if utan_inflode else ""))
    np.save(UT / f"{namn}.npy", d)
    info = {"steg": "projekt", "variant": namn, "celler_ruta": int(Wb.size), "celler_W": int(Wb.sum()),
            "bbox_rel_m": [round(x0 - g.E0_M, 1), round(y0 - g.N0_M, 1), round(x1 - g.E0_M, 1), round(y1 - g.N0_M, 1)],
            "hydrologisk_ruta": {"kapade": hr.kapade, "tagna_dammar": hr.tagna_dammar, "aterkommande_kedjor": hr.aterkommande_kedjor,
                                 "tak_m": tak_m, "marginal_m": marginal_m},
            "inflode_m3": {**inf.info, "kapade_dammar": kap_info}, "lacker_vid_kanten_celler": lacka, "dynamik": dyn_info,
            "tid_las_s": round(t_las, 1), "tid_graf_och_fyllning_s": round(t_fyll, 1),
            "volymbalans": {"in_m3": round(res.in_m3, 1), "lagrat_m3": round(res.lagrat_m3, 1), "ut_m3": round(res.ut_m3, 1)},
            "andring": m["andring"], **_matt(t0)}  # fmt: skip
    (UT / f"{namn}.matt.json").write_text(json.dumps(info, indent=2, ensure_ascii=False))
    return info


def kor_jamforelse(geografi: str, fall: str) -> dict[str, Any]:
    """`idag` (bara projektrutan, fri kant), `upp500` (500 m riktig omgivning uppströms),
    `hus_facit` (hela geografin med huset), `hus_idag` (projektrutan med huset)."""
    t0 = time.perf_counter()
    dyn = fall.startswith("dyn_")
    bas = fall[4:] if dyn else fall
    rel = {"idag": PROJEKT_REL, "hus_idag": PROJEKT_REL, "upp500": UPP500_REL, "hus_facit": GEOGRAFI_REL[geografi],
           "facit": GEOGRAFI_REL[geografi]}[bas]  # fmt: skip
    m = _mosaik(rel, geografi, hus=bas.startswith("hus"))
    _, _, regn_mm = g.regn_serie()
    graf, res = g.statisk_fyllning_fran_mosaik(m, regn_mm / 1000.0)
    d = g.omrade_ur(res.djup_m, graf.geo).astype(np.float32)
    namn = f"{geografi}_{fall}"
    if dyn:
        del res
        d, t = dynamik_ur_graf(graf)
        np.save(UT / f"{namn}_t01.npy", t)
    np.save(UT / f"{namn}.npy", d)
    info = {"steg": "jamforelse", "variant": namn, "celler": int(m["mark_z"].size), "andring": m["andring"], **_matt(t0)}
    (UT / f"{namn}.matt.json").write_text(json.dumps(info, indent=2, ensure_ascii=False))
    return info


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    p.add_argument("steg", choices=("forbered", "projekt", "jamforelse"))
    p.add_argument("--geografi", choices=sorted(GEOGRAFI_REL), required=True)
    p.add_argument("--hus", action="store_true")
    p.add_argument("--tak-m", type=float, default=TAK_M)
    p.add_argument("--utan-inflode", action="store_true")
    p.add_argument("--marginal-m", type=float, default=0.3)
    p.add_argument("--dynamik", action="store_true")
    p.add_argument("--fall", default="idag")
    a = p.parse_args(argv)
    UT.mkdir(parents=True, exist_ok=True)
    if a.steg == "forbered":
        info = forbered(a.geografi)
    elif a.steg == "projekt":
        info = kor_projekt(a.geografi, a.hus, a.tak_m, a.utan_inflode, a.marginal_m, a.dynamik)
    else:
        info = kor_jamforelse(a.geografi, a.fall)
    print(json.dumps(info, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
