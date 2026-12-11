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


FORSLAG = ("hus", "mur", "fyll")
"""Påhittade förslag i projektrutan: P1b:s hus; `mur` = 3 m hög mur 5–8 m innanför södra kanten,
x 600–1 200 m (vattnet måste ut någon annanstans); `fyll` = marken +1 m i ett 60 m brett band längs
södra kanten (vattnet som stod där trycks ut och höjer dammen utanför)."""


def lagg_forslag(m: dict[str, Any], forslag: str) -> dict[str, Any]:
    if forslag == "hus":
        return {"nytt_hus_celler": fi.lagg_till_hus(m)}
    z = m["mark_z"]
    x, y = _xy(m["geo"], z.shape)
    if forslag == "mur":
        r, c = (y >= 5.0) & (y < 8.0), (x >= 600.0) & (x < 1200.0)
    elif forslag == "fyll":
        r, c = (y >= 0.0) & (y < 60.0), (x >= 0.0) & (x < g.SIDA_M)
    else:
        raise ValueError(forslag)
    z[np.ix_(r, c)] += np.float32(3.0 if forslag == "mur" else 1.0)
    return {f"{forslag}_celler": int(r.sum() * c.sum())}


def _mosaik(rel: tuple[float, float, float, float], geografi: str, forslag: str = "") -> dict[str, Any]:
    m = g.las_mosaik_sankgraf(g.fokus_abs(rel))
    m["andring"] = andra_varlden(m, geografi)
    if forslag:
        m["andring"].update(lagg_forslag(m, forslag))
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
    from gemensamt.hash import sha256_fil

    k1 = {r.ruta_id: sha256_fil(Path(r.mapp) / "mark.tif") for r in m["rutor"]}
    meta = src_forbered(graf, res.nod_niva_rh2000, regn_m, UT / geografi, lagrat_m3=res.lagrat_m3,
                        brytlinjer=tuple(m["brytlinjer"]), k1_kontrollsummor=k1)
    np.save(UT / f"{geografi}_facit.npy", g.omrade_ur(res.djup_m, graf.geo).astype(np.float32))
    info = {"steg": "forbered", "geografi": geografi, **meta, "andring": m["andring"], "celler": int(graf.mark_z.size),
            "tid_graf_och_fyllning_s": round(t_graf, 1), "kontroll": {"kvar_overforingar_m3": round(meta["kvar_i_sankor_m3"], 1),
            "lagrat_fyllning_m3": round(res.lagrat_m3, 1)}, **_matt(t0)}  # fmt: skip
    (UT / f"{geografi}_forbered.matt.json").write_text(json.dumps(info, indent=2, ensure_ascii=False))
    return info


# ---------------------------------------------------------------- kostnad per projekt


def dynamik_ur_graf(graf: Any) -> tuple[NDArray[np.float32], NDArray[np.float32]]:
    """`vatten.dynamik` (händelsestyrd, Stockholms förvalsregn) på en färdig graf: maxdjup och
    tid till 0,1 m i projektrutan."""
    from dynamik.handelsestyrd import kor_dynamik_handelsestyrd

    tider, mm_h, _ = g.regn_serie()
    res = kor_dynamik_handelsestyrd(graf, tider, mm_h)
    d = g.omrade_ur(res.max_djup_m, graf.geo).astype(np.float32)
    t = np.asarray(res.tid_till_0_1m_s, dtype=np.float64)
    px = float(graf.geo.pixelstorlek_x)
    c0 = int(round((g.E0_M - float(graf.geo.x_min)) / px))
    r0 = int(round((float(graf.geo.y_max) - (g.N0_M + g.SIDA_M)) / px))
    n = int(round(g.SIDA_M / px))
    return d, t[r0 : r0 + n, c0 : c0 + n].astype(np.float32)


def kor_projekt(geografi: str, forslag: str = "", dynamik: bool = False) -> dict[str, Any]:
    """En projektkörning med `sankgraf.uppstroms.skarva` (samma funktion som kärnans avstängda väg)."""
    from sankgraf.fyllning import statisk_fyllning
    from sankgraf.uppstroms import Forberakning, skarva_med_utokning

    t0 = time.perf_counter()
    f = Forberakning.las(UT / geografi)
    prc = f.rc(*g.fokus_abs(PROJEKT_REL))
    rc = f.bbox(prc)
    x0, y0, x1, y1 = f.xy(*rc)
    m = _mosaik((x0 - g.E0_M, y0 - g.N0_M, x1 - g.E0_M, y1 - g.N0_M), geografi, forslag)
    t_las = time.perf_counter() - t0
    _, _, regn_mm = g.regn_serie()
    regn_m = regn_mm / 1000.0
    t1 = time.perf_counter()
    sk = skarva_med_utokning(
        f, prc, m["mark_z"], m["markslag"], m["geo"], regn_m,
        brytlinjer=tuple(m["brytlinjer"]), oppningar=tuple(m["oppningar"]),
        k1_rotter=[g.DATA / "k1"],
    )  # fmt: skip
    k1_info = {
        k: sk.info[k]
        for k in ("k1_rutor_kontrollerade", "k1_rutor_i_projektrutan")
        if k in sk.info
    }
    t_skarv = time.perf_counter() - t1
    sk = _med_takvatten(sk, m, regn_m)
    graf = sk.graf
    noter = f.kontrollera(regn_m=regn_m, takvatten=graf.takvatten is not None, avtappning=False, cellstorlek_m=f.px)
    res = statisk_fyllning(graf, sk.regn_raster(regn_m), extra_lov_m3=sk.extra_lov_m3)
    t_fyll = time.perf_counter() - t1
    d = g.omrade_ur(res.djup_m, graf.geo).astype(np.float32)
    ef = sk.efter_fyllning(res.nod_volym_m3, res.ut_m3)
    dyn_info: dict[str, Any] = {}
    sfx = f"_{forslag}" if forslag else ""
    if dynamik:
        t2 = time.perf_counter()
        dd, tt = dynamik_ur_graf(sk.dynamik_graf(graf, regn_m))
        dyn_info = {"tid_dynamik_s": round(time.perf_counter() - t2, 1)}
        np.save(UT / f"{geografi}_dyn_metod{sfx}.npy", dd)
        np.save(UT / f"{geografi}_dyn_metod{sfx}_t01.npy", tt)
    namn = f"{geografi}_metod{sfx}"
    np.save(UT / f"{namn}.npy", d)
    mv = {k: v for k, v in ef["matvarden"].items() if k != "virtuella_lov"}
    info = {"steg": "projekt", "variant": namn, "celler_utsnitt": int(sk.W.size), "celler_ruta": int(sk.W.sum()),
            "noder": len(graf.noder), "uppstroms": mv, "k1": k1_info, "varningar": ef["varningar"], "noter": noter, "dynamik": dyn_info,
            "tid_las_s": round(t_las, 1), "tid_skarvning_s": round(t_skarv, 1), "tid_graf_och_fyllning_s": round(t_fyll, 1),
            "volymbalans": {"in_m3": round(res.in_m3, 1), "lagrat_i_rutans_celler_m3": round(res.lagrat_m3, 1),
                            "ut_m3": round(res.ut_m3, 1)},
            "andring": m["andring"], **_matt(t0)}  # fmt: skip
    (UT / f"{namn}.matt.json").write_text(json.dumps(info, indent=2, ensure_ascii=False))
    return info


def _med_takvatten(sk: Any, m: dict[str, Any], regn_m: float) -> Any:
    """Takvatten på grafen med kantringsdeduplicering som i kärnans flerrutsväg."""
    from sankgraf.takvatten import bygg_takvatten
    from sankgraf.typer import MARKSLAG_BYGGNAD

    graf = sk.graf
    oppning_mask = np.asarray((m["markslag"] == MARKSLAG_BYGGNAD) & (graf.markslag != MARKSLAG_BYGGNAD), dtype=np.bool_)
    tv = bygg_takvatten(graf.mark_z, graf.markslag, graf.geo, byggnader=m["takpolygoner"], andel_ledning=0.0,
                        oppning_mask=oppning_mask if np.any(oppning_mask) else None)  # fmt: skip
    return sk.med_takvatten(tv, regn_m)


def kor_jamforelse(geografi: str, fall: str) -> dict[str, Any]:
    """`idag` (bara projektrutan, fri kant), `upp500` (500 m riktig omgivning uppströms),
    `hus_facit` (hela geografin med huset), `hus_idag` (projektrutan med huset)."""
    t0 = time.perf_counter()
    dyn = fall.startswith("dyn_")
    bas = fall[4:] if dyn else fall
    rel = (PROJEKT_REL if bas.endswith("idag") else UPP500_REL if bas == "upp500" else GEOGRAFI_REL[geografi])
    m = _mosaik(rel, geografi, next((x for x in FORSLAG if bas.startswith(x + "_")), ""))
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
    p.add_argument("--forslag", choices=FORSLAG, default="")
    p.add_argument("--dynamik", action="store_true")
    p.add_argument("--fall", default="idag")
    a = p.parse_args(argv)
    UT.mkdir(parents=True, exist_ok=True)
    if a.steg == "forbered":
        info = forbered(a.geografi)
    elif a.steg == "projekt":
        info = kor_projekt(a.geografi, a.forslag, a.dynamik)
    else:
        info = kor_jamforelse(a.geografi, a.fall)
    print(json.dumps(info, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
