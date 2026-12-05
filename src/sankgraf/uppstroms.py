"""Uppströms och nedströms om projektrutan: hydrologiskt skuren ruta + förberäknad kaskad (P1c).

Metod: `docs/UPPSTROMS-METOD.md`. **Avstängd som förval**: ingen lösare använder modulen om inte
parametern `uppstroms_forberakning` anges (se `karna.inbyggda`). Formatet på förberäkningen är en
prototyp och inget kontrakt (beslut behövs, se dokumentet).

Två steg:

1. **Per geografi (en gång per geografi och regn):** `forbered` tar sänkgrafen för hela geografin
   i full upplösning och dess statiska fyllning och sparar cell → löv, höjd, vatten per cell, per
   nod (förälder, barn, tröskel, största volym, nulägets nivå, bottencell) och alla överfall
   mellan noder (`overforingar`, samma fyll-och-spill som `statisk_fyllning`).
2. **Per projekt:** `hydrologisk_ruta` utvidgar projektrutan med hela dammar som korsar dess kant
   (nulägets nivå plus en marginal, inom ett tak); `forbered_mosaik` gör cellerna utanför rutan
   till utlopp och stänger kanten i dammar som är större än taket; `inflode` ger regnet som raster
   med vattnet utifrån lagt i bottencellen på lövet det rinner till, och samma inflöde som extra
   avrinningsyta per nod för dynamiken.

Allt är deterministiskt och i geografins rutnät (EPSG:3011, samma cellstorlek som projektet).
"""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from sankgraf.typer import HAV_NOD_ID, MARKSLAG_BYGGNAD, SankGraf, SankGrafFel

FORMAT = "floden-uppstroms-forberakning/prototyp-1"
"""Inte ett kontrakt i `docs/DATAKONTRAKT.md`; se 'Beslut som behövs' i
`docs/UPPSTROMS-METOD.md`."""
STANDARD_TAK_M = 300.0
"""Utvidgningens tak (m utanför projektrutan)."""
STANDARD_MARGINAL_M = 0.3
"""Marginal (m) över nulägets vattennivå när dammar som korsar kanten tas med."""
VAGG_HOJNING_M = 100.0
"""Kanten i en damm som är större än taket stängs genom att cellerna utanför höjs så här mycket."""


class UppstromsFel(SankGrafFel):
    """Förberäkningen saknas, passar inte projektet eller är inkonsistent."""


def _djupaste_lov(graf: SankGraf, nod_id: int) -> int:
    curr = nod_id
    while graf.noder[curr].barn_id:
        curr = min(graf.noder[curr].barn_id, key=lambda b: (graf.noder[b].botten_rh2000, b))
    return curr


def cellvolym(graf: SankGraf, regn_m: float) -> NDArray[np.float32]:
    """Vatten per cell (m³) som `statisk_fyllning` lägger ut: regn på aktiv mark + takvatten."""
    yta = float(graf.geo.pixelstorlek_x) * float(graf.geo.pixelstorlek_y)
    aktiv = (graf.markslag != MARKSLAG_BYGGNAD) & np.isfinite(graf.mark_z)
    vol = np.where(aktiv, regn_m * yta, 0.0)
    tv = graf.takvatten
    if tv is not None and not tv.tom:
        tak = np.where(graf.markslag == MARKSLAG_BYGGNAD, regn_m, 0.0) * yta
        till_mark, _, _ = tv.fordela(tak)
        vol = vol + till_mark
    return np.asarray(vol, dtype=np.float32)


def overforingar(
    graf: SankGraf, lov_in_m3: NDArray[np.float64]
) -> tuple[list[tuple[int, int, float]], float]:
    """Fyll-och-spill på nodnivå med varje överfall sparat: (från nod, till nod eller -1, m³).

    Samma regler som `sankgraf.fyllning.statisk_fyllning` utan avtappning och recipient: noder
    fylls, syskon slås ihop, en full nod rinner över till sin mottagare. Returnerar också summan
    som ligger kvar i sänkorna (ska vara lika med fyllningens `lagrat_m3`).
    """
    tol = 1e-12
    noder = graf.noder
    volym = {nid: float(lov_in_m3[nid]) if n.ar_lov else 0.0 for nid, n in noder.items()}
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
        return forfader(_djupaste_lov(graf, u))

    ko: deque[int] = deque()
    i_ko: set[int] = set()

    def lagg(n: int) -> None:
        if n not in i_ko:
            i_ko.add(n)
            ko.append(n)

    def spill(nid: int, over: float) -> None:
        mt = mottagare(nid)
        ut.append((nid, -1 if mt is None else mt, over))
        if mt is not None:
            volym[mt] += over
            if volym[mt] > maxv[mt] + tol:
                lagg(mt)

    for nid in sorted(noder):
        if aktiv[nid] and volym[nid] > maxv[nid] + tol:
            lagg(nid)
    steg, max_steg = 0, max(1000, len(noder) * 50)
    while ko:
        steg += 1
        if steg > max_steg:
            raise UppstromsFel("Överfallen konvergerade inte.")
        nid = ko.popleft()
        i_ko.discard(nid)
        if not aktiv[nid]:
            continue
        nod = noder[nid]
        vm = maxv[nid]
        over = volym[nid] - vm
        if nod.forald_id is None:
            if over > tol:
                volym[nid] = vm
                spill(nid, over)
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
                if volym[p_id] > maxv[p_id] + tol or (
                    gp is not None and volym[p_id] >= maxv[p_id] - tol
                ):
                    lagg(p_id)
            elif over > tol:
                volym[nid] = vm
                volym[s_id] += over
                ut.append((nid, s_id, over))
        elif over > tol:
            volym[nid] = vm
            spill(nid, over)
    kvar = sum(v for k, v in volym.items() if aktiv[k])
    return ut, kvar


@dataclass
class Forberakning:
    """En geografis förberäkning (läses med mmap; bara utsnitt läses in)."""

    meta: dict[str, Any]
    ct: NDArray[np.int32]
    z: NDArray[np.float32]
    vol: NDArray[np.float32]
    n: dict[str, NDArray[Any]]
    _lov: dict[int, NDArray[np.int64]] = field(default_factory=dict, repr=False)

    @classmethod
    def las(cls, mapp: str | Path) -> Forberakning:
        mapp = Path(mapp)
        if not (mapp / "meta.json").is_file():
            raise UppstromsFel(f"Förberäkningen saknas: {mapp}.")
        meta = json.loads((mapp / "meta.json").read_text(encoding="utf-8"))
        if meta.get("format") != FORMAT:
            raise UppstromsFel(f"Okänt format på förberäkningen: {meta.get('format')!r}.")
        nd = np.load(mapp / "noder.npz")
        return cls(
            meta=meta,
            ct=np.load(mapp / "ct.npy", mmap_mode="r"),
            z=np.load(mapp / "z.npy", mmap_mode="r"),
            vol=np.load(mapp / "vol.npy", mmap_mode="r"),
            n={k: nd[k] for k in nd.files},
        )

    @property
    def px(self) -> float:
        return float(self.meta["px"])

    @property
    def form(self) -> tuple[int, int]:
        h, b = self.meta["form"]
        return int(h), int(b)

    def rc(self, x0: float, y0: float, x1: float, y1: float) -> tuple[int, int, int, int]:
        """(r0, r1, c0, c1) i geografins rutnät för en rektangel i EPSG:3011 (klippt)."""
        h, b = self.form
        c0 = int(round((x0 - self.meta["x_min"]) / self.px))
        c1 = int(round((x1 - self.meta["x_min"]) / self.px))
        r0 = int(round((self.meta["y_max"] - y1) / self.px))
        r1 = int(round((self.meta["y_max"] - y0) / self.px))
        return max(0, r0), min(h, r1), max(0, c0), min(b, c1)

    def xy(self, r0: int, r1: int, c0: int, c1: int) -> tuple[float, float, float, float]:
        """Rektangeln (x0, y0, x1, y1) i EPSG:3011 för ett utsnitt."""
        px = self.px
        return (self.meta["x_min"] + c0 * px, self.meta["y_max"] - r1 * px,
                self.meta["x_min"] + c1 * px, self.meta["y_max"] - r0 * px)  # fmt: skip

    def lov_under(self, nid: int) -> NDArray[np.int64]:
        if nid not in self._lov:
            barn = self.n["barn"]
            ut, stack = [], [nid]
            while stack:
                k = stack.pop()
                if barn[k, 0] < 0:
                    ut.append(k)
                else:
                    stack.extend(int(x) for x in barn[k] if x >= 0)
            self._lov[nid] = np.asarray(sorted(ut), dtype=np.int64)
        return self._lov[nid]


def forbered(
    graf: SankGraf,
    nod_niva_rh2000: dict[int, float],
    regn_m: float,
    mapp: str | Path,
    *,
    lagrat_m3: float | None = None,
) -> dict[str, Any]:
    """Sparar förberäkningen för en geografi. `graf` med takvatten, `nod_niva_rh2000` ur dess
    statiska fyllning med samma regn. Kontrollerar att överfallen ger fyllningens magasin."""
    mapp = Path(mapp)
    mapp.mkdir(parents=True, exist_ok=True)
    if not graf.noder:
        raise UppstromsFel("Sänkgrafen saknar noder.")
    vol = cellvolym(graf, regn_m)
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
        niva[nid] = nod_niva_rh2000.get(nid, nod.botten_rh2000)
        ar_lov[nid] = nod.ar_lov
        for i, b in enumerate(nod.barn_id[:2]):
            barn[nid, i] = b
    platt = ct.ravel()
    har = platt >= 0
    lov_in: NDArray[np.float64] = np.bincount(
        platt[har], weights=vol.ravel()[har].astype(np.float64), minlength=n
    ).astype(np.float64)
    over, kvar = overforingar(graf, lov_in)
    if lagrat_m3 is not None and abs(kvar - lagrat_m3) > 1e-6 * max(1.0, lagrat_m3):
        raise UppstromsFel(f"Överfallen ger {kvar:.1f} m³ i sänkorna, fyllningen {lagrat_m3:.1f}.")
    rot = np.where(forald >= 0, forald, np.arange(n))
    while True:
        ny = rot[rot]
        if np.array_equal(ny, rot):
            break
        rot = ny
    z = np.asarray(graf.mark_z, dtype=np.float32)
    idx = np.flatnonzero(har)
    ordn = np.lexsort((z.ravel()[idx], platt[idx]))
    sorterad = platt[idx][ordn]
    forsta = np.flatnonzero(np.r_[True, sorterad[1:] != sorterad[:-1]])
    botten = np.full(n, -1, dtype=np.int64)
    botten[sorterad[forsta]] = idx[ordn][forsta]
    mott_rot = np.full(n, -1, dtype=np.int64)
    rotter = (forald < 0) & (ut_lov >= 0)
    mott_rot[rotter] = rot[ut_lov[rotter]]
    np.save(mapp / "ct.npy", ct)
    np.save(mapp / "z.npy", z)
    np.save(mapp / "vol.npy", vol)
    np.savez(
        mapp / "noder.npz", forald=forald, ut_lov=ut_lov, overfall=overfall, maxvol=maxvol,
        niva=niva, ar_lov=ar_lov, barn=barn, lov_in=lov_in, botten=botten, rot=rot,
        mott_rot=mott_rot, overforingar=np.asarray(over, dtype=np.float64).reshape(-1, 3),
    )  # fmt: skip
    geo = graf.geo
    meta = {
        "format": FORMAT, "x_min": float(geo.x_min), "y_max": float(geo.y_max),
        "px": float(geo.pixelstorlek_x), "form": list(z.shape), "regn_m": float(regn_m),
        "noder": int(n), "rotsankor": int((forald < 0).sum()), "overforingar": len(over),
        "kvar_i_sankor_m3": float(kvar),
    }  # fmt: skip
    (mapp / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


@dataclass
class HydrologiskRuta:
    fonster: tuple[int, int, int, int]
    """Fönstret (r0, r1, c0, c1) = projektrutan + taket, i geografins rutnät."""
    W: NDArray[np.bool_]
    """Rutan som mask i fönstret."""
    bbox: tuple[int, int, int, int]
    """Rutans omslutande rektangel plus en cell runt om (klippt till geografin)."""
    kapade: list[int]
    flaggor: list[dict[str, Any]]
    tagna_dammar: int
    aterkommande_kedjor: int

    def mask_i(self, r0: int, r1: int, c0: int, c1: int) -> NDArray[np.bool_]:
        """Rutan som mask i ett annat utsnitt av geografins rutnät."""
        fr0, _, fc0, _ = self.fonster
        ut = np.zeros((r1 - r0, c1 - c0), dtype=bool)
        a0, a1 = max(r0, fr0), min(r1, fr0 + self.W.shape[0])
        b0, b1 = max(c0, fc0), min(c1, fc0 + self.W.shape[1])
        if a1 > a0 and b1 > b0:
            ut[a0 - r0 : a1 - r0, b0 - c0 : b1 - c0] = self.W[
                a0 - fr0 : a1 - fr0, b0 - fc0 : b1 - fc0
            ]
        return ut


def hydrologisk_ruta(
    f: Forberakning,
    projekt_rc: tuple[int, int, int, int],
    *,
    tak_m: float = STANDARD_TAK_M,
    marginal_m: float = STANDARD_MARGINAL_M,
) -> HydrologiskRuta:
    """Projektrutan utvidgad med hela dammar som korsar dess kant (och mottagare som släpper
    tillbaka).

    En damm är vattnet i en sänka vid nulägets nivå plus `marginal_m`: cellerna i delträdet under
    den nivån, där noden är den lägsta vars tröskel ligger över nivån (högst roten och aldrig över
    dess tröskel). En damm som korsar kanten tas med hel om den ryms inom `tak_m`; annars tas delen
    inom taket och noden flaggas som kapad (se `forbered_mosaik`).
    """
    h, b = f.form
    tak_c = int(round(tak_m / f.px))
    pr0, pr1, pc0, pc1 = projekt_rc
    if pr1 <= pr0 or pc1 <= pc0:
        raise UppstromsFel("Projektrutan ligger utanför förberäkningens geografi.")
    fr0, fr1 = max(0, pr0 - tak_c - 1), min(h, pr1 + tak_c + 1)
    fc0, fc1 = max(0, pc0 - tak_c - 1), min(b, pc1 + tak_c + 1)
    ct = np.asarray(f.ct[fr0:fr1, fc0:fc1])
    z = np.asarray(f.z[fr0:fr1, fc0:fc1])
    nd = f.n
    forald, overfall, niva = nd["forald"], nd["overfall"], nd["niva"]
    n = forald.size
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

    def ta_med(nid: int) -> None:
        lov = f.lov_under(nid)
        reg = np.isin(ct, lov) & (z < float(damm_niva[lov].max()))
        if not (reg & W).any() or not (reg & ~W).any():
            return
        if reg[0].any() or reg[-1].any() or reg[:, 0].any() or reg[:, -1].any():
            flaggor.append({"nod": int(nid), "fall": "damm_storre_an_taket"})
        W[reg] = True
        tagna.append(int(nid))

    def korsande() -> set[int]:
        inre = np.zeros_like(W)
        kropp = W[:-2, 1:-1] & W[2:, 1:-1] & W[1:-1, :-2] & W[1:-1, 2:]
        inre[1:-1, 1:-1] = W[1:-1, 1:-1] & ~kropp
        yttre = np.zeros_like(W)
        nara = W[:-2, 1:-1] | W[2:, 1:-1] | W[1:-1, :-2] | W[1:-1, 2:]
        yttre[1:-1, 1:-1] = ~W[1:-1, 1:-1] & nara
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
    botten, mott_rot, rot = nd["botten"], nd["mott_rot"], nd["rot"]

    def i_W(r: int) -> bool:
        lov = r
        while nd["barn"][lov, 0] >= 0:
            lov = int(nd["barn"][lov, 0])
        rr, cc = divmod(int(botten[lov]), b)
        rr, cc = rr - fr0, cc - fc0
        return 0 <= rr < W.shape[0] and 0 <= cc < W.shape[1] and bool(W[rr, cc])

    rotter_i_W = {int(x) for x in np.unique(rot[ct[W & giltig]]).tolist()}
    aterkommer: list[list[int]] = []
    for r in sorted(x for x in rotter_i_W if i_W(x)):
        kedja: list[int] = []
        m = int(mott_rot[r])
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
    bbox = (max(0, int(rr.min()) + fr0 - 1), min(h, int(rr.max()) + fr0 + 2),
            max(0, int(cc.min()) + fc0 - 1), min(b, int(cc.max()) + fc0 + 2))  # fmt: skip
    return HydrologiskRuta(
        fonster=(fr0, fr1, fc0, fc1), W=W, bbox=bbox,
        kapade=[int(x["nod"]) for x in flaggor], flaggor=flaggor,
        tagna_dammar=len(tagna), aterkommande_kedjor=len(aterkommer),
    )  # fmt: skip


def forbered_mosaik(
    f: Forberakning,
    hr: HydrologiskRuta,
    rc: tuple[int, int, int, int],
    mark_z: NDArray[np.float32],
    recipient: NDArray[np.bool_] | None,
    *,
    marginal_m: float = STANDARD_MARGINAL_M,
) -> tuple[
    NDArray[np.float32], NDArray[np.bool_], NDArray[np.bool_], dict[int, float], dict[str, Any]
]:
    """Mosaiken för utsnittet `rc` (geografins rutnät) inför sänkgrafen.

    Celler utanför rutan blir utlopp (recipient). I dammar som är större än taket stängs kanten
    (cellerna utanför i dammen upp till nulägets nivå + marginal höjs `VAGG_HOJNING_M` och är inte
    utlopp), och vattnet i den avskurna delen räknas in netto: inflödet dit minus det som ligger
    kvar där vid nulägets nivå (negativt netto sätts till 0, alltså hellre för mycket vatten).

    Returnerar (mark_z, recipient, rutan som mask, inflöde per löv i m³, info).
    """
    r0, r1, c0, c1 = rc
    if mark_z.shape != (r1 - r0, c1 - c0):
        raise UppstromsFel(f"Mosaiken {mark_z.shape} passar inte utsnittet {(r1 - r0, c1 - c0)}.")
    Wb = hr.mask_i(r0, r1, c0, c1)
    z = np.array(mark_z, dtype=np.float32, copy=True)
    rec = ~Wb if recipient is None else (np.asarray(recipient, dtype=bool) | ~Wb)
    nd = f.n
    inj: dict[int, float] = {}
    info: dict[str, Any] = {}
    if hr.kapade:
        h, b = f.form
        fr0, fr1, fc0, fc1 = hr.fonster
        WF = np.zeros((h, b), dtype=bool)
        WF[fr0:fr1, fc0:fc1] = hr.W
        ctF = np.asarray(f.ct)
        zF = np.asarray(f.z)
        volF = np.asarray(f.vol)
        zb = zF.ravel()
        for nid in hr.kapade:
            lov = f.lov_under(nid)
            lnu = float(nd["niva"][lov].max())
            mask = np.isin(ctF, lov)
            utanfor = mask & ~WF
            s_ut = float(np.maximum(0.0, lnu - zF[utanfor].astype(np.float64)).sum()) * f.px**2
            i_w = WF.ravel()[nd["botten"][lov]]
            o_lov, w_lov = lov[~i_w], lov[i_w]
            o_set = np.zeros(nd["forald"].size, dtype=bool)
            o_set[o_lov] = True
            in_o = float(volF[utanfor & o_set[np.maximum(ctF, 0)]].astype(np.float64).sum())
            i_n = np.zeros(nd["forald"].size, dtype=bool)
            i_n[lov] = True
            for src, dst, v in nd["overforingar"]:
                if dst < 0:
                    continue
                if not i_n[f.lov_under(int(src))].any() and o_set[f.lov_under(int(dst))].all():
                    in_o += float(v)
            netto = in_o - s_ut
            if w_lov.size:
                mal = int(w_lov[np.argmin(zb[nd["botten"][w_lov]])])
                inj[mal] = inj.get(mal, 0.0) + max(0.0, netto)
            sub = mask[r0:r1, c0:c1] & ~Wb & (zF[r0:r1, c0:c1] < lnu + marginal_m)
            z[sub] += np.float32(VAGG_HOJNING_M)
            rec[sub] = False
            info[str(nid)] = {
                "niva_nulage_m": round(lnu, 3), "in_avskuren_del_m3": round(in_o, 1),
                "kvar_avskuren_del_m3": round(s_ut, 1), "netto_m3": round(netto, 1),
                "vaggceller": int(sub.sum()),
            }  # fmt: skip
    return z, rec, Wb, inj, info


@dataclass
class Inflode:
    regn_m: NDArray[np.float64]
    """Regn per cell (m) med inflödet utifrån lagt i bottencellerna."""
    celler: NDArray[np.int64]
    """Platta index (i utsnittet) där inflödet ligger."""
    volym_m3: NDArray[np.float64]
    info: dict[str, Any]

    def extra_yta_m2(self, cell_till_nod: NDArray[Any], regn_m: float) -> dict[int, float]:
        """Inflödet som extra avrinningsyta per löv (för dynamiken, samma regnförlopp)."""
        ut: dict[int, float] = {}
        ct = np.asarray(cell_till_nod).ravel()[self.celler]
        for nid, v in zip(ct.tolist(), self.volym_m3.tolist(), strict=True):
            if nid >= 0:
                ut[nid] = ut.get(nid, 0.0) + v / regn_m
        return ut


def inflode(
    f: Forberakning,
    hr: HydrologiskRuta,
    rc: tuple[int, int, int, int],
    Wb: NDArray[np.bool_],
    graf_ct: NDArray[Any],
    graf_markslag: NDArray[np.uint8],
    graf_z: NDArray[Any],
    regn_m: float,
    kapade_inj: dict[int, float] | None = None,
) -> Inflode:
    """Vattnet utifrån per löv i rutan, lagt i lövets lägsta aktiva cell i rutans sänkgraf.

    (a) regn på lövets avrinningsområde utanför rutan; (b) alla överfall från noder utanför rutan
    till noder i rutan; (c) celler i rutan som i rutans graf rinner ut men i förberäkningen till ett
    löv i rutan; (d) netto ur kapade dammar (`forbered_mosaik`).
    """
    r0, r1, c0, c1 = rc
    nd = f.n
    b = f.form[1]
    ct_f = np.asarray(f.ct[r0:r1, c0:c1])
    vol_f = np.asarray(f.vol[r0:r1, c0:c1], dtype=np.float64)
    ct_w = np.asarray(graf_ct)
    i_W = Wb & (ct_f >= 0)
    lov_i = np.unique(ct_f[i_W])
    bc = nd["botten"][lov_i]
    br, bcc = np.divmod(bc, b)
    inne = (br >= r0) & (br < r1) & (bcc >= c0) & (bcc < c1)
    inne[inne] = Wb[br[inne] - r0, bcc[inne] - c0]
    lov_W = lov_i[inne]
    lov_W_set = np.zeros(nd["forald"].size, dtype=bool)
    lov_W_set[lov_W] = True
    inj = np.zeros(nd["forald"].size)
    i_rutan = np.bincount(ct_f[i_W], weights=vol_f[i_W], minlength=inj.size)
    inj[lov_W] += nd["lov_in"][lov_W] - i_rutan[lov_W]
    del_a = float(inj.sum())
    kapad_av = np.full(inj.size, -1, dtype=np.int64)
    for k in hr.kapade:
        kapad_av[f.lov_under(k)] = k
    zb = np.asarray(f.z).ravel()
    del_b = 0.0
    for src, dst, v in nd["overforingar"]:
        if dst < 0:
            continue
        ls, ld = f.lov_under(int(src)), f.lov_under(int(dst))
        if lov_W_set[ls].any() or not lov_W_set[ld].any():
            continue
        if kapad_av[ls[0]] >= 0 and kapad_av[ls[0]] == kapad_av[ld[0]]:
            continue
        ldw = ld[lov_W_set[ld]]
        inj[int(ldw[np.argmin(zb[nd["botten"][ldw]])])] += float(v)
        del_b += float(v)
    ut_men_in = Wb & (ct_w == HAV_NOD_ID) & (ct_f >= 0) & lov_W_set[np.maximum(ct_f, 0)]
    np.add.at(inj, ct_f[ut_men_in], vol_f[ut_men_in])
    del_c = float(inj.sum()) - del_a - del_b
    for lov_id, v in (kapade_inj or {}).items():
        inj[lov_id] += v
    aktiv_w = (graf_markslag != MARKSLAG_BYGGNAD) & (ct_w >= 0) & Wb
    regn = np.full(ct_w.shape, regn_m, dtype=np.float64)
    yta = f.px * f.px
    mal = np.flatnonzero(inj > 0)
    celler = np.zeros(0, dtype=np.int64)
    volym = np.zeros(0)
    ej = 0.0
    if mal.size:
        idx = np.flatnonzero(aktiv_w & np.isin(ct_f, mal))
        zz = np.asarray(graf_z).ravel()[idx]
        lov = ct_f.ravel()[idx]
        ordn = np.lexsort((zz, lov))
        ls_ = lov[ordn]
        forsta = np.flatnonzero(np.r_[True, ls_[1:] != ls_[:-1]])
        celler = idx[ordn][forsta]
        placerade = ls_[forsta]
        volym = inj[placerade]
        regn.ravel()[celler] += volym / yta
        ej = float(inj.sum() - volym.sum())
    info = {
        "a_regn_utanfor_lovens_omrade_m3": round(del_a, 1),
        "b_overfall_utifran_m3": round(del_b, 1),
        "c_rinner_ut_och_in_m3": round(del_c, 1),
        "d_kapade_dammar_m3": round(sum((kapade_inj or {}).values()), 1),
        "ej_placerat_m3": round(ej, 1),
    }  # fmt: skip
    return Inflode(regn_m=regn, celler=celler, volym_m3=volym, info=info)


def lacka_vid_kanten(
    djup: NDArray[Any], wse: NDArray[Any], z: NDArray[Any], W: NDArray[np.bool_]
) -> int:
    """Våta celler i rutan med en granne utanför som ligger under vattenytan (0 = kanten håller)."""
    d = np.nan_to_num(np.asarray(djup, dtype=np.float64)) > 1e-6
    zz, ww = np.asarray(z), np.asarray(wse)
    n = 0
    par: Sequence[tuple[tuple[slice, slice], tuple[slice, slice]]] = (
        ((slice(1, None), slice(None)), (slice(None, -1), slice(None))),
        ((slice(None, -1), slice(None)), (slice(1, None), slice(None))),
        ((slice(None), slice(1, None)), (slice(None), slice(None, -1))),
        ((slice(None), slice(None, -1)), (slice(None), slice(1, None))),
    )
    for a, bb in par:
        n += int((d[a] & W[a] & ~W[bb] & (zz[bb] < ww[a] - 1e-6)).sum())
    return n
