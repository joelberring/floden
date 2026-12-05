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
from collections import deque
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


def _cellvolym(graf: Any, regn_m: float) -> NDArray[np.float32]:
    """Vatten per cell (m³) som `statisk_fyllning` lägger ut: regn på aktiv mark + takvatten."""
    from sankgraf.typer import MARKSLAG_BYGGNAD

    yta = float(graf.geo.pixelstorlek_x) * float(graf.geo.pixelstorlek_y)
    aktiv = (graf.markslag != MARKSLAG_BYGGNAD) & np.isfinite(graf.mark_z)
    vol = np.where(aktiv, regn_m * yta, 0.0)
    tv = graf.takvatten
    if tv is not None and not tv.tom:
        tak = np.where(graf.markslag == MARKSLAG_BYGGNAD, regn_m, 0.0) * yta
        till_mark, _, _ = tv.fordela(tak)
        vol = vol + till_mark
    return np.asarray(vol, dtype=np.float32)


def _matt(t0: float) -> dict[str, Any]:
    ru = resource.getrusage(resource.RUSAGE_SELF)
    return {"tid_s": round(time.perf_counter() - t0, 1), "cpu_s": round(ru.ru_utime + ru.ru_stime, 1),
            "maxrss_mb": round(ru.ru_maxrss / 1024.0, 1), "belastning": [round(v, 2) for v in os.getloadavg()]}  # fmt: skip


# ---------------------------------------------------------------- engångskostnad per geografi


def kaskad(noder_forald: NDArray[np.int64], ut_lov: NDArray[np.int64], maxvol: NDArray[np.float64],
           lov_in: NDArray[np.float64]) -> dict[str, NDArray[Any]]:  # fmt: skip
    """Rot för varje nod och fyll-och-spill-kaskaden mellan rotsänkorna (m³).

    En rotsänka håller `min(in, största volym)`; resten rinner över till mottagande löv (`ut_lov`),
    vars rot får det som inflöde. Inget lämnar en rots delträd förrän roten är full, så det här är
    exakt samma vattenmängder som `statisk_fyllning` ger utan avtappning.
    """
    n = noder_forald.size
    rot = np.where(noder_forald >= 0, noder_forald, np.arange(n))
    while True:
        ny = rot[rot]
        if np.array_equal(ny, rot):
            break
        rot = ny
    ar_rot = noder_forald < 0
    direkt = np.bincount(rot, weights=lov_in, minlength=n)
    mott_rot = np.full(n, -1, dtype=np.int64)
    har = ar_rot & (ut_lov >= 0)
    mott_rot[har] = rot[ut_lov[har]]
    indeg = np.zeros(n, dtype=np.int64)
    np.add.at(indeg, mott_rot[mott_rot >= 0], 1)
    in_m3 = direkt.copy()
    ut_m3 = np.zeros(n)
    ko = deque(int(i) for i in np.flatnonzero(ar_rot & (indeg == 0)))
    sedda = 0
    while ko:
        r = ko.popleft()
        sedda += 1
        ut = max(0.0, in_m3[r] - maxvol[r])
        ut_m3[r] = ut
        m = mott_rot[r]
        if m >= 0:
            in_m3[m] += ut
            indeg[m] -= 1
            if indeg[m] == 0:
                ko.append(int(m))
    if sedda != int(ar_rot.sum()):
        raise RuntimeError(f"Kaskaden har en cykel ({sedda} av {int(ar_rot.sum())} rötter).")
    return {"rot": rot, "mott_rot": mott_rot, "in_m3": in_m3, "ut_m3": ut_m3, "kvar_m3": np.where(ar_rot, in_m3 - ut_m3, 0.0)}


def overforingar(graf: Any, lov_in: NDArray[np.float64]) -> tuple[list[tuple[int, int, float]], float]:
    """Samma fyll-och-spill som `sankgraf.fyllning.statisk_fyllning` (utan avtappning), men på
    nodnivå och med varje överfall sparat: (från nod, till nod, m³). Ger också summan i sänkorna.

    Kaskaden mellan rotsänkor (`kaskad`) räcker inte: inne i en stor sänka rinner vatten också över
    mellan syskon, och ett syskon utanför rutan kan fylla ett i rutan. Det här ger alla överfall.
    """
    from sankgraf.fyllning import _djupaste_lov_i_graf

    tol = 1e-12
    noder = graf.noder
    volym = {nid: float(lov_in[nid]) if n.ar_lov else 0.0 for nid, n in noder.items()}
    maxv = {nid: n.max_volym_m3 for nid, n in noder.items()}
    aktiv = {nid: n.ar_lov for nid, n in noder.items()}
    mergad = dict.fromkeys(noder, False)
    ut: list[tuple[int, int, float]] = []

    def forfader(nid: int) -> int:
        c = nid
        while mergad[c]:
            p = noder[c].forald_id
            if p is None:
                break
            c = p
        return c

    def mottagare(k: int) -> int | None:
        raw = graf.ut_lov_id.get(k)
        if raw is not None and raw in noder:
            return forfader(raw)
        u = noder[k].ut_till_id
        if u is None or u not in noder:
            return None
        if aktiv[u]:
            return u
        if mergad[u]:
            return forfader(u)
        return forfader(_djupaste_lov_i_graf(graf, u))

    ko: deque[int] = deque()
    i_ko: set[int] = set()

    def lagg(n: int) -> None:
        if n not in i_ko:
            i_ko.add(n)
            ko.append(n)

    for nid in sorted(noder):
        if aktiv[nid] and volym[nid] > maxv[nid] + tol:
            lagg(nid)
    while ko:
        nid = ko.popleft()
        i_ko.discard(nid)
        if not aktiv[nid]:
            continue
        nod = noder[nid]
        vm = maxv[nid]
        over = volym[nid] - vm
        if nod.forald_id is None:
            if over <= tol:
                continue
            volym[nid] = vm
            mt = mottagare(nid)
            ut.append((nid, -1 if mt is None else mt, over))
            if mt is not None:
                volym[mt] += over
                if volym[mt] > maxv[mt] + tol:
                    lagg(mt)
            continue
        p_id = nod.forald_id
        s_id = [c for c in noder[p_id].barn_id if c != nid][0]
        if aktiv[s_id]:
            if volym[nid] >= vm - tol and volym[s_id] + max(0.0, over) >= maxv[s_id] - tol:
                tot = volym[nid] + volym[s_id]
                mergad[nid] = mergad[s_id] = True
                aktiv[nid] = aktiv[s_id] = False
                volym[nid], volym[s_id] = vm, maxv[s_id]
                aktiv[p_id] = True
                volym[p_id] = tot
                gp = noder[p_id].forald_id
                if volym[p_id] > maxv[p_id] + tol or (gp is not None and volym[p_id] >= maxv[p_id] - tol):
                    lagg(p_id)
            elif over > tol:
                volym[nid] = vm
                volym[s_id] += over
                ut.append((nid, s_id, over))
        elif over > tol:
            volym[nid] = vm
            mt = mottagare(nid)
            ut.append((nid, -1 if mt is None else mt, over))
            if mt is not None:
                volym[mt] += over
                if volym[mt] > maxv[mt] + tol:
                    lagg(mt)
    kvar = sum(v for k, v in volym.items() if aktiv[k])
    return ut, kvar


def forbered(geografi: str) -> dict[str, Any]:
    t0 = time.perf_counter()
    mapp = UT / geografi
    mapp.mkdir(parents=True, exist_ok=True)
    m = _mosaik(GEOGRAFI_REL[geografi], geografi)
    _, _, regn_mm = g.regn_serie()
    regn_m = regn_mm / 1000.0
    graf, res = g.statisk_fyllning_fran_mosaik(m, regn_m)
    t_graf = time.perf_counter() - t0
    vol = _cellvolym(graf, regn_m)
    ct = np.asarray(graf.cell_till_nod, dtype=np.int32)
    n = max(graf.noder) + 1
    forald = np.full(n, -1, dtype=np.int64)
    ut_lov = np.full(n, -1, dtype=np.int64)
    overfall = np.zeros(n)
    maxvol = np.zeros(n)
    niva = np.zeros(n)
    ar_lov = np.zeros(n, dtype=bool)
    barn = np.full((n, 2), -1, dtype=np.int64)
    for nid, nod in graf.noder.items():
        forald[nid] = -1 if nod.forald_id is None else nod.forald_id
        u = graf.ut_lov_id.get(nid)
        ut_lov[nid] = -1 if u is None else u
        overfall[nid] = nod.overfall_rh2000
        maxvol[nid] = nod.max_volym_m3
        niva[nid] = res.nod_niva_rh2000.get(nid, nod.botten_rh2000)
        ar_lov[nid] = nod.ar_lov
        for i, b in enumerate(nod.barn_id[:2]):
            barn[nid, i] = b
    platt = ct.ravel()
    har = platt >= 0
    lov_in = np.bincount(platt[har], weights=vol.ravel()[har], minlength=n)
    k = kaskad(forald, ut_lov, maxvol, lov_in)
    over, kvar_over = overforingar(graf, lov_in)
    over_a = np.asarray(over, dtype=np.float64).reshape(-1, 3)
    # Bottencell per löv (lägsta cellen i lövets avrinningsområde).
    z = np.asarray(graf.mark_z, dtype=np.float32)
    idx = np.flatnonzero(har)
    ordn = np.lexsort((z.ravel()[idx], platt[idx]))
    sorterad = platt[idx][ordn]
    forsta = np.flatnonzero(np.r_[True, sorterad[1:] != sorterad[:-1]])
    botten = np.full(n, -1, dtype=np.int64)
    botten[sorterad[forsta]] = idx[ordn][forsta]
    # Kontroll mot fyllningen: kvar i rötterna = lagrat, ut ur rötter till randen + direkt = ut.
    hav_direkt = float(vol.ravel()[platt == -1].sum())
    till_rand = float(k["ut_m3"][(forald < 0) & (k["mott_rot"] < 0)].sum())
    kontroll = {"kvar_kaskad_m3": round(float(k["kvar_m3"].sum()), 1), "kvar_overforingar_m3": round(kvar_over, 1), "overforingar": len(over), "lagrat_fyllning_m3": round(res.lagrat_m3, 1),
                "ut_kaskad_m3": round(till_rand + hav_direkt, 1), "ut_fyllning_m3": round(res.ut_m3, 1)}  # fmt: skip
    for namn, a in (("ct", ct), ("z", z), ("vol", vol)):
        np.save(mapp / f"{namn}.npy", a)
    np.savez(mapp / "noder.npz", forald=forald, ut_lov=ut_lov, overfall=overfall, maxvol=maxvol, niva=niva,
             ar_lov=ar_lov, barn=barn, lov_in=lov_in, botten=botten, rot=k["rot"], mott_rot=k["mott_rot"],
             in_m3=k["in_m3"], ut_m3=k["ut_m3"], overforingar=over_a)  # fmt: skip
    geo = graf.geo
    meta = {"geografi": geografi, "x_min": float(geo.x_min), "y_max": float(geo.y_max), "px": float(geo.pixelstorlek_x),
            "form": list(z.shape), "regn_mm": regn_mm, "noder": int(n), "rotsankor": int((forald < 0).sum())}  # fmt: skip
    (mapp / "meta.json").write_text(json.dumps(meta, indent=2))
    d = g.omrade_ur(res.djup_m, geo).astype(np.float32)
    np.save(UT / f"{geografi}_facit.npy", d)
    info = {"steg": "forbered", **meta, "andring": m["andring"], "celler": int(z.size), "tid_graf_och_fyllning_s": round(t_graf, 1),
            "kontroll": kontroll, **_matt(t0)}  # fmt: skip
    (UT / f"{geografi}_forbered.matt.json").write_text(json.dumps(info, indent=2, ensure_ascii=False))
    return info


# ---------------------------------------------------------------- kostnad per projekt


class Forberakning:
    def __init__(self, geografi: str) -> None:
        mapp = UT / geografi
        self.meta = json.loads((mapp / "meta.json").read_text())
        self.ct = np.load(mapp / "ct.npy", mmap_mode="r")
        self.z = np.load(mapp / "z.npy", mmap_mode="r")
        self.vol = np.load(mapp / "vol.npy", mmap_mode="r")
        nd = np.load(mapp / "noder.npz")
        self.n = {k: nd[k] for k in nd.files}
        self.px = float(self.meta["px"])

    def rc(self, rel: tuple[float, float, float, float]) -> tuple[int, int, int, int]:
        """(r0, r1, c0, c1) i geografins rutnät för en rektangel (x0, y0, x1, y1) relativt projektet."""
        x0, y0, x1, y1 = rel
        c0 = int(round((g.E0_M + x0 - self.meta["x_min"]) / self.px))
        c1 = int(round((g.E0_M + x1 - self.meta["x_min"]) / self.px))
        r0 = int(round((self.meta["y_max"] - (g.N0_M + y1)) / self.px))
        r1 = int(round((self.meta["y_max"] - (g.N0_M + y0)) / self.px))
        h, b = self.meta["form"]
        return max(0, r0), min(h, r1), max(0, c0), min(b, c1)

    def lov_under(self, nid: int) -> list[int]:
        barn = self.n["barn"]
        ut, stack = [], [nid]
        while stack:
            k = stack.pop()
            if barn[k, 0] < 0:
                ut.append(k)
            else:
                stack.extend(int(b) for b in barn[k] if b >= 0)
        return ut


def hydrologisk_ruta(f: Forberakning, tak_m: float = TAK_M, marginal_m: float = 0.3) -> dict[str, Any]:
    """Projektrutan utvidgad med hela dammar som korsar dess kant (och mottagare som släpper tillbaka).

    En damm är vattnet i en sänka vid nulägets nivå plus `marginal_m` (för att ett förslag kan höja
    den): cellerna i sänkans delträd under den nivån, där sänkan är den lägsta nod vars tröskel ligger
    över nivån (högst roten, och aldrig över rotens tröskel). En damm som korsar kanten tas med hel,
    så länge den ryms inom `tak_m` från projektrutan; annars tas delen inom taket och det flaggas.
    """
    t0 = time.perf_counter()
    h, b = f.meta["form"]
    tak_c = int(round(tak_m / f.px))
    pr0, pr1, pc0, pc1 = f.rc(PROJEKT_REL)
    fr0, fr1, fc0, fc1 = max(0, pr0 - tak_c - 1), min(h, pr1 + tak_c + 1), max(0, pc0 - tak_c - 1), min(b, pc1 + tak_c + 1)
    ct = np.asarray(f.ct[fr0:fr1, fc0:fc1])
    z = np.asarray(f.z[fr0:fr1, fc0:fc1])
    nd = f.n
    forald, overfall, niva = nd["forald"], nd["overfall"], nd["niva"]
    n = forald.size
    # Dammens nod och nivå per löv.
    damm_nod = np.arange(n)
    damm_niva = np.full(n, -np.inf)
    for lov in np.flatnonzero(nd["ar_lov"]):
        hh = niva[lov] + marginal_m
        k = int(lov)
        while overfall[k] < hh and forald[k] >= 0:
            k = int(forald[k])
        damm_nod[lov] = k
        damm_niva[lov] = min(hh, overfall[k])
    W = np.zeros(ct.shape, dtype=bool)
    W[pr0 - fr0 : pr1 - fr0, pc0 - fc0 : pc1 - fc0] = True
    giltig = ct >= 0
    cnod = np.full(ct.shape, -1, dtype=np.int64)
    cnod[giltig] = damm_nod[ct[giltig]]
    damm = giltig & (z < np.where(giltig, damm_niva[np.maximum(ct, 0)], -np.inf))
    flaggor: list[dict[str, Any]] = []
    tagna: list[int] = []

    def region(nid: int) -> NDArray[np.bool_]:
        lov = np.asarray(f.lov_under(nid))
        return np.isin(ct, lov) & (z < float(damm_niva[lov].max()))

    def kant_ar(mask: NDArray[np.bool_]) -> bool:
        return bool(mask[0].any() or mask[-1].any() or mask[:, 0].any() or mask[:, -1].any())

    def ta_med(nid: int) -> None:
        reg = region(nid)
        if not (reg & W).any() or not (reg & ~W).any():
            return
        if kant_ar(reg):
            flaggor.append({"nod": int(nid), "fall": "damm_storre_an_taket", "celler_utanfor_taket_okant": True})
        W[reg] = True
        tagna.append(int(nid))

    def korsande() -> set[int]:
        inre = np.zeros_like(W)
        inre[1:-1, 1:-1] = W[1:-1, 1:-1] & ~(W[:-2, 1:-1] & W[2:, 1:-1] & W[1:-1, :-2] & W[1:-1, 2:])
        yttre = np.zeros_like(W)
        yttre[1:-1, 1:-1] = ~W[1:-1, 1:-1] & (W[:-2, 1:-1] | W[2:, 1:-1] | W[1:-1, :-2] | W[1:-1, 2:])
        a = set(np.unique(cnod[inre & damm]).tolist())
        bb = set(np.unique(cnod[yttre & damm]).tolist())
        return {int(r) for r in a & bb if r >= 0}

    behandlade: set[int] = set()
    for _ in range(6):
        nya = sorted(korsande() - behandlade)
        if not nya:
            break
        for r in nya:
            behandlade.add(r)
            ta_med(r)
    # Nedströms: rötter i rutan vars överfall går till en rot utanför som släpper tillbaka in.
    botten, mott_rot, rot = nd["botten"], nd["mott_rot"], nd["rot"]

    def i_W(r: int) -> bool:
        lov = r
        while nd["barn"][lov, 0] >= 0:
            lov = int(nd["barn"][lov, 0])
        rr, cc = divmod(int(botten[lov]), b)
        rr, cc = rr - fr0, cc - fc0
        return 0 <= rr < W.shape[0] and 0 <= cc < W.shape[1] and bool(W[rr, cc])

    rotter_i_W = {int(x) for x in np.unique(rot[ct[W & giltig]]).tolist()}
    aterkommer = []
    for r in sorted(x for x in rotter_i_W if i_W(x)):
        kedja, m = [], int(mott_rot[r])
        while m >= 0 and len(kedja) < 50:
            if i_W(m):
                if kedja:
                    aterkommer.append(kedja)
                break
            kedja.append(m)
            m = int(mott_rot[m])
    for kedja in aterkommer:
        for r in kedja:
            for lov in f.lov_under(r):
                k = int(damm_nod[lov])
                if k not in behandlade:
                    behandlade.add(k)
                    ta_med(k)
    rr, cc = np.nonzero(W)
    return {"fonster": (fr0, fr1, fc0, fc1), "W": W, "bbox": (int(rr.min()) + fr0, int(rr.max()) + fr0 + 1, int(cc.min()) + fc0, int(cc.max()) + fc0 + 1),
            "kapade": [int(x["nod"]) for x in flaggor if x["fall"] == "damm_storre_an_taket"], "tagna_dammar": len(tagna), "aterkommande_kedjor": len(aterkommer), "flaggor": flaggor, "marginal_m": marginal_m,
            "tak_m": tak_m, "celler_W": int(W.sum()), "tid_s": round(time.perf_counter() - t0, 2)}  # fmt: skip


def lacka_vid_kanten(djup: NDArray[Any], wse: NDArray[Any], z: NDArray[Any], W: NDArray[np.bool_]) -> int:
    """Antal våta celler i rutan med en granne utanför som ligger under vattenytan (dammen läcker
    ut genom en kant som inte är en tröskel i nuläget). Flaggas; 0 betyder att kanten håller."""
    d = np.nan_to_num(np.asarray(djup, dtype=np.float64)) > 1e-6
    n = 0
    for sl_a, sl_b in (((slice(1, None), slice(None)), (slice(None, -1), slice(None))),
                       ((slice(None, -1), slice(None)), (slice(1, None), slice(None))),
                       ((slice(None), slice(1, None)), (slice(None), slice(None, -1))),
                       ((slice(None), slice(None, -1)), (slice(None), slice(1, None)))):  # fmt: skip
        a = d[sl_a] & W[sl_a] & ~W[sl_b] & (np.asarray(z)[sl_b] < np.asarray(wse)[sl_a] - 1e-6)
        n += int(a.sum())
    return n


def kapade_dammar(f: Forberakning, hr: dict[str, Any], m: dict[str, Any], bbox: tuple[int, int, int, int],
                  Wb: NDArray[np.bool_], marginal_m: float) -> tuple[dict[int, float], dict[str, Any]]:  # fmt: skip
    """Dammar som är större än taket: kanten läggs i dammen och stängs (vägg), och vattnet i den
    avskurna delen räknas in netto: inflödet dit minus det som ligger kvar där vid nulägets nivå.

    Exakt för nuläget; när ett förslag ändrar nivån i dammen står den avskurna delens magasin kvar
    på nulägets nivå (ger lite för mycket vatten om nivån stiger). Returnerar inflöde per löv (m³).
    """
    nd = f.n
    if not hr["kapade"]:
        return {}, {}
    h, b = f.meta["form"]
    r0, r1, c0, c1 = bbox
    fr0, fr1, fc0, fc1 = hr["fonster"]
    WF = np.zeros((h, b), dtype=bool)
    WF[fr0:fr1, fc0:fc1] = hr["W"]
    ctF = np.asarray(f.ct)
    zF = np.asarray(f.z)
    volF = np.asarray(f.vol)
    ut: dict[int, float] = {}
    info: dict[str, Any] = {}
    for nid in hr["kapade"]:
        lov = np.asarray(f.lov_under(nid))
        lnu = float(nd["niva"][lov].max())
        mask = np.isin(ctF, lov)
        utanfor = mask & ~WF
        s_ut = float(np.maximum(0.0, lnu - zF[utanfor].astype(np.float64)).sum()) * f.px * f.px
        bott = nd["botten"][lov]
        i_w = WF.ravel()[bott]
        o_lov, w_lov = lov[~i_w], lov[i_w]
        o_set = np.zeros(nd["forald"].size, dtype=bool)
        o_set[o_lov] = True
        in_o = float(volF[mask & ~WF & o_set[np.maximum(ctF, 0)]].astype(np.float64).sum())
        i_n = np.zeros(nd["forald"].size, dtype=bool)
        i_n[lov] = True
        for src, dst, v in nd["overforingar"]:
            if dst < 0:
                continue
            ls, ld = f.lov_under(int(src)), f.lov_under(int(dst))
            if not i_n[ls].any() and o_set[ld].all():
                in_o += float(v)
        netto = in_o - s_ut
        if w_lov.size:
            mal = int(w_lov[np.argmin(nd["niva"][w_lov] * 0 + f.z.ravel()[nd["botten"][w_lov]])])
            ut[mal] = ut.get(mal, 0.0) + max(0.0, netto)
        # Väggen: celler utanför rutan (i bboxen) i dammen upp till nivån + marginal.
        sub = mask[r0:r1, c0:c1] & ~Wb & (zF[r0:r1, c0:c1] < lnu + marginal_m)
        m["mark_z"][sub] += np.float32(100.0)
        m["recipient"][sub] = False
        info[str(nid)] = {"niva_nulage_m": round(lnu, 3), "in_avskuren_del_m3": round(in_o, 1), "kvar_avskuren_del_m3": round(s_ut, 1),
                          "netto_m3": round(netto, 1), "vaggceller": int(sub.sum())}  # fmt: skip
    return ut, info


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
    from sankgraf.typer import HAV_NOD_ID, MARKSLAG_BYGGNAD

    t0 = time.perf_counter()
    f = Forberakning(geografi)
    hr = hydrologisk_ruta(f, tak_m, marginal_m)
    h, b = f.meta["form"]
    r0, r1, c0, c1 = hr["bbox"]
    r0, r1, c0, c1 = max(0, r0 - 1), min(h, r1 + 1), max(0, c0 - 1), min(b, c1 + 1)
    px = f.px
    rel = (f.meta["x_min"] + c0 * px - g.E0_M, f.meta["y_max"] - r1 * px - g.N0_M,
           f.meta["x_min"] + c1 * px - g.E0_M, f.meta["y_max"] - r0 * px - g.N0_M)  # fmt: skip
    m = _mosaik(rel, geografi, hus)
    if m["mark_z"].shape != (r1 - r0, c1 - c0):
        raise RuntimeError(f"Mosaiken {m['mark_z'].shape} matchar inte rutan {(r1 - r0, c1 - c0)}.")
    fr0, _, fc0, _ = hr["fonster"]
    Wb = np.zeros((r1 - r0, c1 - c0), dtype=bool)
    Wf = hr["W"]
    a0, a1 = r0 - fr0, r1 - fr0
    b0, b1 = c0 - fc0, c1 - fc0
    sub = np.zeros((a1 - a0, b1 - b0), dtype=bool)
    ka0, kb0 = max(0, a0), max(0, b0)
    ka1, kb1 = min(Wf.shape[0], a1), min(Wf.shape[1], b1)
    sub[ka0 - a0 : ka1 - a0, kb0 - b0 : kb1 - b0] = Wf[ka0:ka1, kb0:kb1]
    Wb[:] = sub
    rec = ~Wb
    m["recipient"] = rec if m["recipient"] is None else (m["recipient"] | rec)
    kap_inj, kap_info = kapade_dammar(f, hr, m, (r0, r1, c0, c1), Wb, marginal_m)
    t_las = time.perf_counter() - t0
    _, _, regn_mm = g.regn_serie()
    regn_m = regn_mm / 1000.0
    # Sänkgrafen för rutan (för att hitta inflödescellerna), sedan inflödet ur kaskaden.
    from sankgraf.hierarki import bygg_sankgraf

    t1 = time.perf_counter()
    kw: dict[str, Any] = {"brytlinjer": m["brytlinjer"], "oppningar": m["oppningar"], "recipient_mask": m["recipient"]}
    graf_w = bygg_sankgraf(m["mark_z"], m["osak_z"], m["markslag"], m["geo"], **kw)
    ct_w = np.asarray(graf_w.cell_till_nod)
    nd = f.n
    ct_f = np.asarray(f.ct[r0:r1, c0:c1])
    vol_f = np.asarray(f.vol[r0:r1, c0:c1], dtype=np.float64)
    i_W = Wb & (ct_f >= 0)
    # Löv (förberäknade) vars bottencell ligger i rutan.
    botten = nd["botten"]
    lov_i_rutan = np.unique(ct_f[i_W])
    bc = botten[lov_i_rutan]
    br, bcc = np.divmod(bc, b)
    inne = (br >= r0) & (br < r1) & (bcc >= c0) & (bcc < c1)
    inne[inne] = Wb[br[inne] - r0, bcc[inne] - c0]
    lov_W = lov_i_rutan[inne]
    lov_W_set = np.zeros(nd["forald"].size, dtype=bool)
    lov_W_set[lov_W] = True
    inj = np.zeros(nd["forald"].size)
    # (a) Regn på lövens avrinningsområde utanför rutan = lövets totala inflöde minus delen i rutan.
    i_rutan = np.bincount(ct_f[i_W], weights=vol_f[i_W], minlength=inj.size)
    inj[lov_W] += nd["lov_in"][lov_W] - i_rutan[lov_W]
    del_a = float(inj.sum())
    # (b) Överfall (alla nivåer, `overforingar`) från noder utanför rutan till noder i rutan.
    del_b = 0.0
    kapad_av = np.full(inj.size, -1, dtype=np.int64)
    for k_nod in hr["kapade"]:
        kapad_av[f.lov_under(k_nod)] = k_nod
    zb = np.asarray(f.z).ravel()
    for src, dst, v in nd["overforingar"]:
        src, dst = int(src), int(dst)
        if dst < 0:
            continue
        ls, ld = np.asarray(f.lov_under(src)), np.asarray(f.lov_under(dst))
        if lov_W_set[ls].any() or not lov_W_set[ld].any():
            continue
        if kapad_av[ls[0]] >= 0 and kapad_av[ls[0]] == kapad_av[ld[0]]:
            continue
        ldw = ld[lov_W_set[ld]]
        mal = int(ldw[np.argmin(zb[nd["botten"][ldw]])])
        inj[mal] += v
        del_b += v
    # (c) Celler i rutan som i rutans graf rinner ut men i förberäkningen till ett löv i rutan.
    ut_men_in = Wb & (ct_w == HAV_NOD_ID) & (ct_f >= 0) & lov_W_set[np.maximum(ct_f, 0)]
    np.add.at(inj, ct_f[ut_men_in], vol_f[ut_men_in])
    del_c = float(inj.sum()) - del_a - del_b
    for lov_id, v in kap_inj.items():
        inj[lov_id] += v
    # Inflödet läggs i lövets lägsta aktiva cell i rutans graf.
    aktiv_w = (graf_w.markslag != MARKSLAG_BYGGNAD) & (ct_w >= 0) & Wb
    regn = np.full(m["mark_z"].shape, regn_m, dtype=np.float64)
    yta = px * px
    mal = np.flatnonzero(inj > 0)
    ej_placerat = 0.0
    plac_celler, plac_vol = np.zeros(0, dtype=np.int64), np.zeros(0)
    if not utan_inflode and mal.size:
        kand = aktiv_w & np.isin(ct_f, mal)
        idx = np.flatnonzero(kand)
        zz = np.asarray(graf_w.mark_z).ravel()[idx]
        lov = ct_f.ravel()[idx]
        ordn = np.lexsort((zz, lov))
        ls = lov[ordn]
        forsta = np.flatnonzero(np.r_[True, ls[1:] != ls[:-1]])
        cell = idx[ordn][forsta]
        placerade = ls[forsta]
        rf = regn.ravel()
        rf[cell] += inj[placerade] / yta
        plac_celler, plac_vol = cell, inj[placerade]
        ej_placerat = float(inj.sum() - inj[placerade].sum())
    del graf_w
    graf, res = g.statisk_fyllning_fran_mosaik(m, regn if not utan_inflode else regn_m)
    t_fyll = time.perf_counter() - t1
    d = g.omrade_ur(res.djup_m, graf.geo).astype(np.float32)
    dyn_info: dict[str, Any] = {}
    if dynamik:
        t2 = time.perf_counter()
        ctg = np.asarray(graf.cell_till_nod).ravel()[plac_celler]
        extra: dict[int, float] = {}
        for nid, v in zip(ctg.tolist(), plac_vol.tolist(), strict=True):
            if nid >= 0:
                extra[nid] = extra.get(nid, 0.0) + v / regn_m
        dd, tt = dynamik_ur_graf(graf, extra)
        dyn_info = {"tid_dynamik_s": round(time.perf_counter() - t2, 1), "extra_yta_m2": round(sum(extra.values()), 1)}
        sfx = ("_hus" if hus else "")
        np.save(UT / f"{geografi}_dyn_metod{sfx}.npy", dd)
        np.save(UT / f"{geografi}_dyn_metod{sfx}_t01.npy", tt)
    lacka = lacka_vid_kanten(res.djup_m, res.vattenniva_rh2000, graf.mark_z, Wb)
    namn = (f"{geografi}_metod" + ("_hus" if hus else "") + (f"_tak{int(tak_m)}" if tak_m != TAK_M else "")
            + (f"_marg{marginal_m:g}" if marginal_m != 0.3 else "") + ("_utan_inflode" if utan_inflode else ""))
    np.save(UT / f"{namn}.npy", d)
    info = {"steg": "projekt", "variant": namn, "celler_ruta": int(Wb.size), "celler_W": int(Wb.sum()),
            "bbox_rel_m": [round(v, 1) for v in rel], "hydrologisk_ruta": {k: v for k, v in hr.items() if k not in ("W", "fonster", "bbox")},
            "inflode_m3": {"a_regn_utanfor_lovens_omrade": round(del_a, 1), "b_overfall_utifran": round(del_b, 1),
                           "c_rinner_ut_och_in": round(del_c, 1), "d_kapade_dammar": kap_info, "ej_placerat": round(ej_placerat, 1)},
            "lacker_vid_kanten_celler": lacka, "dynamik": dyn_info, "tid_las_s": round(t_las, 1), "tid_graf_och_fyllning_s": round(t_fyll, 1),
            "volymbalans": {"in_m3": round(res.in_m3, 1), "lagrat_m3": round(res.lagrat_m3, 1), "ut_m3": round(res.ut_m3, 1)},
            "andring": m["andring"], **_matt(t0)}  # fmt: skip
    (UT / f"{namn}.matt.json").write_text(json.dumps(info, indent=2, ensure_ascii=False))
    return info


# ---------------------------------------------------------------- jämförelsefall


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
