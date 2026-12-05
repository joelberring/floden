"""Uppströms och nedströms om projektrutan: förberäknad sänkgraf som yttre noder (P1c).

Metod: `docs/UPPSTROMS-METOD.md`. **Avstängd som förval**: ingen lösare använder modulen om inte
parametern `uppstroms_forberakning` anges (se `karna.inbyggda`). Formatet på förberäkningen är en
prototyp och inget kontrakt (beslut behövs, se dokumentet).

1. **Per geografi (en gång per geografi och regn):** `forbered` sparar sänkgrafen för hela
   geografin: cell → löv, höjd, aktiv mark och vatten per cell, per nod (förälder, barn, tröskel,
   nulägets nivå, mottagare), alla gränspar mellan lövens avrinningsområden (lägsta sadel och var
   den ligger) och alla överfall mellan noder i nulägets fyllning (`overforingar`).
2. **Per projekt:** `skarva` bygger projektrutans sänkgraf i full upplösning och kopplar in de
   yttre sänkor som rutan gränsar till (och deras mottagare nedströms så långt vattnet kan dämma
   tillbaka) som **noder utan celler** i rutans rutnät: deras del utanför rutan får volymkurva ur
   förberäkningens celler och kopplas till rutan och till varandra med samma gränspar som
   sänkgrafen själv använder. Hierarkin byggs med samma regel som `bygg_sankgraf` (gränsparen i
   stigande höjd). Vattnet utifrån läggs på lövnoderna (`extra_lov_m3`): regnet på de yttre
   lövens celler och överfallen från sänkor längre bort.

Allt är deterministiskt och i geografins rutnät (EPSG:3011, samma cellstorlek som projektet).
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from sankgraf.typer import (
    BYGGNAD_NOD_ID,
    HAV_NOD_ID,
    MARKSLAG_BYGGNAD,
    TYP_SANKA,
    TYP_SLUTSANKA,
    SankGraf,
    SankGrafFel,
    SankNod,
    VolymPunkt,
    YtPunkt,
)
from testsvit.k1_io import BrytlinjePost, GeoTransformInfo, OppningPost

FORMAT = "floden-uppstroms-forberakning/prototyp-3"
"""Inte ett kontrakt i `docs/DATAKONTRAKT.md`; se 'Beslut som behövs' i
`docs/UPPSTROMS-METOD.md`. prototyp-3: tröskelceller, kontrollsummor och antaganden."""
STANDARD_MAX_ROTTER = 5000
"""Högst så många yttre rotsänkor kopplas in; fler ger stängd kant och varning."""
STANGD_HOJD_M = 1000.0
"""En stängd nod får en lodrät vägg så här hög ovanför tröskeln (vattnet stannar, varning)."""
VARNING_UT_M3 = 0.1
STANDARD_MAX_GEOGRAFI_CELLER = 12_000_000
"""Största geografi (celler) som en projektkörning får läsa. Projektkörningen följer flödesvägarna
in i rutan över hela geografin: uppmätt ca 600 MB bas + ca 90 byte per cell (1,62 GB vid
11,4 M celler), så runt 14 M celler når den basserverns jobbgräns (2 200 MB). Ändras med
`FLODEN_MAX_UPPSTROMS_GEOGRAFI_CELLER` (0 eller tomt = förval)."""
_MAX_GEOGRAFI_ENV = "FLODEN_MAX_UPPSTROMS_GEOGRAFI_CELLER"
_BAS_MB, _MB_PER_CELL = 600.0, 90.0 / 2**20
"""Vatten (m³) som lämnar via en stängd kant innan det blir en varning."""

_OKAND = -4
"""Gränspar mot en yttre sänka som inte är inkopplad och inte är en mottagare nedströms."""
_NEDSTROMS = -3
"""Gränspar mot en mottagare nedströms vars tröskel ligger under rutans lägsta mark (kan inte dämma
tillbaka): räknas som utlopp."""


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


def _sha(a: NDArray[Any]) -> str:
    return hashlib.sha256(np.ascontiguousarray(a).tobytes()).hexdigest()


def _aktiv(z: NDArray[Any], markslag: NDArray[Any]) -> NDArray[np.bool_]:
    return np.asarray((markslag != MARKSLAG_BYGGNAD) & np.isfinite(z), dtype=np.bool_)


def _granspar(
    ct: NDArray[Any], aktiv: NDArray[np.bool_], z: NDArray[np.float32],
    kantbarriarer: dict[tuple[int, int], float], anvand_rust: bool | None,
) -> tuple[NDArray[Any], ...]:  # fmt: skip
    """Gränsparen mellan avrinningsområden, som i `bygg_sankgraf` (Rust om den finns)."""
    from sankgraf.hierarki import _bygg_granspar
    from sankgraf.rust_brygga import kor_granspar_rust, valj_sankgraf_karna

    prog = valj_sankgraf_karna(int(ct.size), anvand_rust=anvand_rust)
    if prog is not None:
        return tuple(kor_granspar_rust(ct, aktiv, z, kantbarriarer, binar=prog))
    return tuple(_bygg_granspar(ct, aktiv, z, kantbarriarer))


def _avrinning(
    z: NDArray[np.float32], aktiv: NDArray[np.bool_], kantbarriarer: dict[tuple[int, int], float],
    recipient: NDArray[np.bool_] | None, anvand_rust: bool | None,
) -> tuple[NDArray[Any], NDArray[Any], int]:  # fmt: skip
    from sankgraf.hierarki import _berakna_avrinningsomraden
    from sankgraf.rust_brygga import kor_avrinningsomraden_rust, valj_sankgraf_karna

    prog = valj_sankgraf_karna(int(z.size), anvand_rust=anvand_rust)
    if prog is not None:
        kw: dict[str, Any] = {"binar": prog}
        if recipient is not None:
            kw["recipient_mask"] = recipient
        return kor_avrinningsomraden_rust(z, aktiv, kantbarriarer, **kw)
    kw2: dict[str, Any] = {}
    if recipient is not None:
        kw2["recipient_mask"] = recipient
    return _berakna_avrinningsomraden(z, aktiv, kantbarriarer, **kw2)


@dataclass
class Forberakning:
    """En geografis förberäkning (rasterna läses med mmap; bara utsnitt läses in)."""

    meta: dict[str, Any]
    ct: NDArray[np.int32]
    z: NDArray[np.float32]
    aktiv: NDArray[np.bool_]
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
            raise UppstromsFel(
                f"Förberäkningen har formatet {meta.get('format')!r}, väntade {FORMAT!r}; "
                "den måste göras om."
            )
        nd = np.load(mapp / "noder.npz")
        return cls(
            meta=meta,
            ct=np.load(mapp / "ct.npy", mmap_mode="r"),
            z=np.load(mapp / "z.npy", mmap_mode="r"),
            aktiv=np.load(mapp / "aktiv.npy", mmap_mode="r"),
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

    def bbox(self, projekt_rc: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
        """Projektrutan plus en cell runt om (den ringen jämförs med förberäkningen)."""
        h, b = self.form
        r0, r1, c0, c1 = projekt_rc
        if r1 <= r0 or c1 <= c0:
            raise UppstromsFel("Projektrutan ligger utanför förberäkningens geografi.")
        return max(0, r0 - 1), min(h, r1 + 1), max(0, c0 - 1), min(b, c1 + 1)

    def kontrollera(
        self, *, regn_m: float, takvatten: bool, avtappning: bool, cellstorlek_m: float
    ) -> list[str]:
        """Antagandena måste stämma; det som bevisligen ger mer vatten godtas med en notering.

        Fel: annat regn, annan cellstorlek, förberäkning utan takvatten när projektet har det.
        Godtas (konservativt): projektet utan takvatten men förberäkningen med (mer vatten utifrån);
        avtappning i projektet (förberäkningen har ingen avtappning utanför rutan: mer vatten).
        """
        m = self.meta
        if abs(float(m["regn_m"]) - regn_m) > 1e-9:
            raise UppstromsFel(
                f"Förberäkningen gäller regnet {m['regn_m'] * 1000:.2f} mm, "
                f"frågan {regn_m * 1000:.2f} mm."
            )
        if abs(float(m["px"]) - cellstorlek_m) > 1e-9:
            raise UppstromsFel(
                f"Förberäkningen har cellstorleken {m['px']} m, projektet {cellstorlek_m} m."
            )
        if float(m.get("avtappning_mm_h", 0.0)) != 0.0 or m.get("forluster") not in (None, "inga"):
            raise UppstromsFel("Förberäkningen räknade med avtappning eller förluster; stöds inte.")
        noter = []
        if takvatten and not m.get("takvatten", False):
            raise UppstromsFel(
                "Förberäkningen gjordes utan takvatten men projektet räknar med takvatten: "
                "vattnet från taken utanför rutan saknas. Gör om förberäkningen med takvatten."
            )
        if not takvatten and m.get("takvatten", False):
            noter.append(
                "förberäkningen har takvatten utanför rutan, projektet inte (mer vatten in)"
            )
        if avtappning:
            noter.append("ingen avtappning utanför rutan i förberäkningen (mer vatten in)")
        return noter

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
    brytlinjer: tuple[BrytlinjePost, ...] = (),
    k1_kontrollsummor: dict[str, str] | None = None,
    anvand_rust: bool | None = None,
) -> dict[str, Any]:
    """Sparar förberäkningen för en geografi.

    `graf` ska vara byggd med `bygg_sankgraf` (utan persistensfilter), med takvatten om projekten
    ska räkna med takvatten; `nod_niva_rh2000` och `lagrat_m3` ur dess statiska fyllning med
    samma regn. `brytlinjer` som grafen byggdes med. `k1_kontrollsummor` (ruta -> sha256 av
    mark.tif) sparas för spårbarhet. Kontrollerar att överfallen ger fyllningens magasin.
    """

    mapp = Path(mapp)
    mapp.mkdir(parents=True, exist_ok=True)
    if not graf.noder:
        raise UppstromsFel("Sänkgrafen saknar noder.")
    if graf.filtrerad:
        raise UppstromsFel("Förberäkningen kräver en sänkgraf utan persistensfilter.")
    vol = cellvolym(graf, regn_m)
    ct = np.asarray(graf.cell_till_nod, dtype=np.int32)
    z = np.asarray(graf.mark_z, dtype=np.float32)
    aktiv = _aktiv(z, graf.markslag)
    n = max(graf.noder) + 1
    forald = np.full(n, -1, dtype=np.int64)
    ut_lov = np.full(n, -1, dtype=np.int64)
    overfall = np.zeros(n)
    niva = np.zeros(n)
    ar_lov = np.zeros(n, dtype=bool)
    barn = np.full((n, 2), -1, dtype=np.int64)
    for nid, nod in graf.noder.items():
        forald[nid] = -1 if nod.forald_id is None else nod.forald_id
        u = graf.ut_lov_id.get(nid)
        ut_lov[nid] = -1 if u is None else u
        overfall[nid] = nod.overfall_rh2000
        niva[nid] = nod_niva_rh2000.get(nid, nod.botten_rh2000)
        ar_lov[nid] = nod.ar_lov
        for i, b in enumerate(nod.barn_id[:2]):
            barn[nid, i] = b
    antal_lov = int(ar_lov.sum())
    if not ar_lov[:antal_lov].all():
        raise UppstromsFel(
            "Lövnoderna är inte numrerade först; grafen kommer inte från bygg_sankgraf."
        )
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
    mott_rot = np.full(n, -1, dtype=np.int64)
    rotter = (forald < 0) & (ut_lov >= 0)
    mott_rot[rotter] = rot[ut_lov[rotter]]
    if brytlinjer:
        raise UppstromsFel(
            "Brytlinjer utanför projektrutan stöds inte ännu i förberäkningen (gränserna mellan "
            "yttre sänkor räknas ur höjderna utan brytlinjer)."
        )
    ov_cell = np.full(n, -1, dtype=np.int64)
    for nid, celler in graf.overfall_celler.items():
        if celler:
            ov_cell[nid] = int(celler[0][0]) * z.shape[1] + int(celler[0][1])
    np.save(mapp / "ct.npy", ct)
    np.save(mapp / "z.npy", z)
    np.save(mapp / "aktiv.npy", aktiv)
    np.save(mapp / "vol.npy", vol)
    np.savez(
        mapp / "noder.npz", forald=forald, ut_lov=ut_lov, overfall=overfall, niva=niva,
        ar_lov=ar_lov, barn=barn, lov_in=lov_in, rot=rot, mott_rot=mott_rot,
        overforingar=np.asarray(over, dtype=np.float64).reshape(-1, 3), overfall_cell=ov_cell,
    )  # fmt: skip
    geo = graf.geo
    meta = {
        "format": FORMAT, "x_min": float(geo.x_min), "y_max": float(geo.y_max),
        "px": float(geo.pixelstorlek_x), "form": list(z.shape), "epsg": int(geo.epsg),
        "regn_m": float(regn_m), "takvatten": graf.takvatten is not None and not graf.takvatten.tom,
        "avtappning_mm_h": 0.0, "forluster": "inga", "brytlinjer": len(brytlinjer),
        "sha256_mark_z": _sha(z), "sha256_aktiv": _sha(aktiv),
        "sha256_markslag": _sha(graf.markslag),
        "k1_kontrollsummor": dict(sorted((k1_kontrollsummor or {}).items())),
        "noder": int(n), "lov": antal_lov, "rotsankor": int((forald < 0).sum()),
        "overforingar": len(over),
        "kvar_i_sankor_m3": float(kvar),
    }  # fmt: skip
    (mapp / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


@dataclass
class Skarvning:
    """Projektrutans sänkgraf med de yttre sänkorna inkopplade som noder utan celler."""

    graf: SankGraf
    """Grafen (utan takvatten; lägg på det som vanligt). Cellerna är rutan plus en ring."""
    rc: tuple[int, int, int, int]
    """Utsnittet (rutan + ringen) i geografins rutnät."""
    W: NDArray[np.bool_]
    """Projektrutan som mask i utsnittet (ringen är False)."""
    extra_lov_m3: dict[int, float]
    """Vatten utifrån per lövnod (m³) vid förberäkningens regn."""
    stangda: dict[int, dict[str, Any]]
    """Rotnoder som fått stängd kant (vattnet stannar) och varför."""
    info: dict[str, Any]

    def regn_raster(self, regn_m: float) -> NDArray[np.float64]:
        """Regnet per cell: i rutan, 0 i ringen (ringens vatten ligger i `extra_lov_m3`)."""
        return np.where(self.W, regn_m, 0.0)

    def dynamik_graf(self, graf: SankGraf, regn_m: float) -> SankGraf:
        """Grafen för `vatten.dynamik`: lövens avrinningsyta = rutans celler som rinner dit plus
        vattnet utifrån / regnet (de yttre lövens celler ligger inte i rutnätet)."""
        ct = np.asarray(graf.cell_till_nod)
        akt = self.W & _aktiv(graf.mark_z, graf.markslag) & (ct >= 0)
        yta = float(graf.geo.pixelstorlek_x) * float(graf.geo.pixelstorlek_y)
        per = np.bincount(ct[akt], minlength=max(graf.noder) + 1) * yta
        noder = dict(graf.noder)
        for nid in set(self.info["virtuella_lov"]) | set(self.extra_lov_m3):
            a_ny = float(per[nid]) + self.extra_lov_m3.get(nid, 0.0) / regn_m
            noder[nid] = replace(noder[nid], avrinningsyta_m2=a_ny)
        return replace(graf, noder=noder)

    def efter_fyllning(self, nod_volym_m3: dict[int, float], ut_m3: float) -> dict[str, Any]:
        """Mätvärden och varningar: vatten som stannat bakom en stängd kant och vatten ut."""
        stangt = {}
        for nid, s in self.stangda.items():
            over = max(0.0, float(nod_volym_m3.get(nid, 0.0)) - float(s["max_volym_m3"]))
            stangt[str(nid)] = {**s, "kvar_over_troskeln_m3": round(over, 1)}
        varningar = [
            f"Uppströmsmetoden: {v['kvar_over_troskeln_m3']:.0f} m³ stannade bakom en stängd kant "
            f"vid nod {k} ({v['orsak']}), nära ({v['x']:.0f}, {v['y']:.0f})."
            for k, v in stangt.items()
            if v["kvar_over_troskeln_m3"] > VARNING_UT_M3
        ]
        return {
            "matvarden": {"stangd_kant": stangt, "ut_m3": round(float(ut_m3), 1), **self.info},
            "varningar": varningar,
        }


def max_geografi_celler() -> int:
    import os

    raw = (os.environ.get(_MAX_GEOGRAFI_ENV) or "").strip()
    if not raw or raw == "0":
        return STANDARD_MAX_GEOGRAFI_CELLER
    try:
        val = int(raw)
    except ValueError as exc:
        raise UppstromsFel(f"Ogiltigt värde i {_MAX_GEOGRAFI_ENV}={raw!r}.") from exc
    if val < 0:
        raise UppstromsFel(f"Ogiltigt värde i {_MAX_GEOGRAFI_ENV}={raw!r}.")
    return val


def kontrollera_storlek(f: Forberakning, max_celler: int | None = None) -> None:
    """Spärr före inläsningen: väntat minne ur geografins cellantal mot gränsen (tydligt fel)."""
    h, b = f.form
    n = h * b
    grans = max_geografi_celler() if max_celler is None else max_celler
    if n > grans:
        mb = _BAS_MB + _MB_PER_CELL * n
        raise UppstromsFel(
            f"Geografin är för stor för den här servern: {n} celler (gräns {grans}, "
            f"{_MAX_GEOGRAFI_ENV}); projektkörningen väntas behöva ca {mb:.0f} MB. "
            "Flödesvägarna in i projektrutan behöver förberäknas, eller jobbet köras på arbetaren."
        )


def skarva(
    f: Forberakning,
    projekt_rc: tuple[int, int, int, int],
    mark_z: NDArray[np.float32],
    markslag: NDArray[np.uint8],
    geo: GeoTransformInfo,
    *,
    brytlinjer: tuple[BrytlinjePost, ...] = (),
    oppningar: tuple[OppningPost, ...] = (),
    max_rotter: int = STANDARD_MAX_ROTTER,
    anvand_rust: bool | None = None,
    extra_rotter: tuple[int, ...] = (),
    max_geografi: int | None = None,
) -> Skarvning:
    """Bygger projektrutans sänkgraf med yttre noder ur förberäkningen.

    `mark_z`, `markslag` och `geo` gäller utsnittet `f.bbox(projekt_rc)` (rutan plus en cell runt
    om) med projektets ändringar. Ringen måste vara identisk med förberäkningen (annars fel).
    """
    from sankgraf.hierarki import (
        _applicera_oppningar,
        _berakna_kantbarriarer,
        _bygg_nodkurvor_nedifran_upp,
        slutna_omraden,
    )

    kontrollera_storlek(f, max_geografi)
    rc = f.bbox(projekt_rc)
    r0, r1, c0, c1 = rc
    h, b = r1 - r0, c1 - c0
    if mark_z.shape != (h, b) or markslag.shape != (h, b):
        raise UppstromsFel(f"Mosaiken {mark_z.shape} passar inte utsnittet {(h, b)}.")
    x0, _, _, y1 = f.xy(*rc)
    if (abs(float(geo.x_min) - x0) > 1e-6 or abs(float(geo.y_max) - y1) > 1e-6
            or abs(float(geo.pixelstorlek_x) - f.px) > 1e-9):  # fmt: skip
        raise UppstromsFel("Mosaiken ligger inte i förberäkningens rutnät.")
    eff_z, eff_slag = _applicera_oppningar(mark_z, markslag, geo, oppningar)
    eff_z = np.asarray(eff_z, dtype=np.float32)
    aktiv = _aktiv(eff_z, eff_slag)
    pr0, pr1, pc0, pc1 = projekt_rc
    W = np.zeros((h, b), dtype=bool)
    W[pr0 - r0 : pr1 - r0, pc0 - c0 : pc1 - c0] = True
    ring = ~W
    zF = np.asarray(f.z[r0:r1, c0:c1])
    aF = np.asarray(f.aktiv[r0:r1, c0:c1])
    if not np.array_equal(aktiv[ring], aF[ring]) or not np.array_equal(  # ringkontroll
        eff_z[ring & aktiv], zF[ring & aF]
    ):
        n_fel = int(
            (aktiv[ring] != aF[ring]).sum()
            + (eff_z[ring & aktiv & aF] != zF[ring & aktiv & aF]).sum()
        )
        raise UppstromsFel(
            f"Markmodellen runt projektrutan skiljer sig från förberäkningens ({n_fel} celler i "
            "ringen runt rutan): förberäkningen gäller en annan markmodell och måste göras om."
        )
    kb = (
        _berakna_kantbarriarer(eff_z.astype(np.float64).ravel(), aktiv.ravel(), geo, brytlinjer)
        if brytlinjer
        else {}
    )
    nd = f.n
    rot, mott_rot, ut_lov_f = nd["rot"], nd["mott_rot"], nd["ut_lov"]
    n_f = rot.size

    # 1. Rutans egna löv, med ringen som utlopp.
    flow_to, ct_w, n_w = _avrinning(eff_z, aktiv, kb, ring & aktiv, anvand_rust)
    ct_w = np.asarray(ct_w, dtype=np.int64).reshape(h, b)
    flode = np.asarray(flow_to, dtype=np.int64).ravel()
    ct_f = np.asarray(f.ct[r0:r1, c0:c1], dtype=np.int64)

    # 2. Yttre rotsänkor: alla som ringen runt rutan ligger i. Deras mottagare nedströms (som
    #    inte själva ligger i ringen) är utlopp: en mottagares tröskel ligger aldrig över den
    #    tröskel som vattnet kom in över (sänkgrafens ordning), så den kan inte dämma tillbaka.
    valda: set[int] = {int(x) for x in np.unique(rot[ct_f[ring & (ct_f >= 0)]])}
    valda |= {int(x) for x in extra_rotter}
    if len(valda) > max_rotter:
        raise UppstromsFel(
            f"{len(valda)} yttre rotsänkor gränsar till rutan (högst {max_rotter}); dela rutan."
        )
    vald_rot = np.zeros(n_f, dtype=bool)
    vald_rot[sorted(valda)] = True
    nedstroms = np.zeros(n_f, dtype=bool)
    for r in valda:
        m = int(mott_rot[r])
        if m >= 0 and not vald_rot[m]:
            nedstroms[m] = True

    # 3. Virtuella löv: de valda rötternas celler utanför rutan. Celler vars flödesväg går in i
    #    rutan bildar egna delar (en per cell där vägen går in); övriga hör till sitt löv.
    #    Gränserna mellan delarna och mot omgivningen räknas ur förberäkningens höjder.
    gf_h, gf_b = f.form
    ct_alla = np.asarray(f.ct)
    vald_lov = vald_rot[rot] & nd["ar_lov"]
    # Hela geografin: också celler som i nuläget rinner ut ur geografin (utlopp) genom rutan
    # kan ett förslag fånga upp, och deras väg kan börja långt bort.
    o0, o1, q0, q1 = 0, gf_h, 0, gf_b
    oh, ob = o1 - o0, q1 - q0
    ct_o = np.asarray(ct_alla, dtype=np.int32)
    z_o = np.asarray(f.z, dtype=np.float32)
    akt_o = np.asarray(f.aktiv, dtype=bool)
    ruta_o = np.zeros((oh, ob), dtype=bool)
    ruta_o[pr0 - o0 : pr1 - o0, pc0 - q0 : pc1 - q0] = True
    kand = akt_o & ~ruta_o & ((ct_o == HAV_NOD_ID) | ((ct_o >= 0) & vald_lov[np.maximum(ct_o, 0)]))
    n_o = oh * ob
    # Brantaste fallriktning (fyra grannar, strikt lägre, ordning N S V Ö som i sänkgrafen).
    ityp = np.int32 if n_o < 2**31 - 1 else np.int64
    fall_till = np.arange(n_o, dtype=ityp)
    bast = z_o.copy()
    idx2: NDArray[Any] = np.arange(n_o, dtype=ityp).reshape(oh, ob)
    for (sa, sb) in (
        ((slice(1, None), slice(None)), (slice(None, -1), slice(None))),
        ((slice(None, -1), slice(None)), (slice(1, None), slice(None))),
        ((slice(None), slice(1, None)), (slice(None), slice(None, -1))),
        ((slice(None), slice(None, -1)), (slice(None), slice(1, None))),
    ):  # fmt: skip
        giltig = akt_o[sa] & akt_o[sb]
        lagre = giltig & (z_o[sb] < bast[sa])
        bv = bast[sa]
        bv[lagre] = z_o[sb][lagre]
        nv = fall_till.reshape(oh, ob)[sa]
        nv[lagre] = idx2[sb][lagre]
    del bast
    fall_f = fall_till
    kand_f = kand.ravel()
    ruta_f = ruta_o.ravel()
    ingang = kand_f & ruta_f[fall_f]
    fall_f[ingang] = np.flatnonzero(ingang)
    fall_f[~kand_f] = np.flatnonzero(~kand_f)
    fall_f[kand_f & ~kand_f[fall_f]] = np.flatnonzero(kand_f & ~kand_f[fall_f])
    for _ in range(int(math.ceil(math.log2(max(n_o, 2)))) + 2):
        ny = fall_f[fall_f]
        if np.array_equal(ny, fall_f):
            break
        fall_f = ny
    slut_o = fall_f
    del fall_till
    in_rutan = kand_f & ingang[slut_o]
    ct_of0 = ct_o.ravel()
    sel_f = kand_f & ((ct_of0 >= 0) | in_rutan)
    del kand, kand_f
    # Del-id: ingångscellens index för celler som rinner in i rutan, annars lövet (negativt kodat).
    nyckel = np.where(in_rutan, slut_o, -1 - ct_o.ravel())
    sel_idx = np.flatnonzero(sel_f)
    unika_n, bit_v = np.unique(nyckel[sel_idx], return_inverse=True)
    bit_v = bit_v.astype(np.int64)
    n_bit = int(unika_n.size)
    del_o: NDArray[Any] = np.full(n_o, -1, dtype=ityp)
    del_o[sel_idx] = bit_v
    bit_lov = ct_o.ravel()[np.where(unika_n >= 0, unika_n, 0)]
    bit_lov = np.where(unika_n >= 0, bit_lov, -1 - unika_n)
    z_v = z_o.ravel()[sel_idx].astype(np.float64)
    vol_v = np.asarray(f.vol[o0:o1, q0:q1], dtype=np.float64).ravel()[sel_idx]
    celler_v = sel_idx
    n_tot = n_w + n_bit
    del_id_bbox = del_o.reshape(oh, ob)[r0 - o0 : r1 - o0, c0 - q0 : c1 - q0]

    # 4. Kombinerad cell -> löv i utsnittet.
    ct = np.full(h * b, BYGGNAD_NOD_ID, dtype=np.int64)
    akt = aktiv.ravel()
    Wf, ringf = W.ravel(), ring.ravel()
    ctw_f, ctf_f = ct_w.ravel(), ct_f.ravel()
    del_f = del_id_bbox.ravel().astype(np.int64)
    egen = akt & Wf & (ctw_f >= 0)
    ct[egen] = ctw_f[egen]
    ut_celler = np.flatnonzero(akt & Wf & (ctw_f == HAV_NOD_ID))
    if ut_celler.size:
        ptr = np.arange(h * b, dtype=np.int64)
        ptr[ut_celler] = np.where(flode[ut_celler] >= 0, flode[ut_celler], ut_celler)
        for _ in range(int(math.ceil(math.log2(max(h * b, 2)))) + 2):
            ny = ptr[ptr]
            if np.array_equal(ny, ptr):
                break
            ptr = ny
        slut = ptr[ut_celler]
        ok = ringf[slut] & (del_f[slut] >= 0)
        ct[ut_celler] = np.where(ok, n_w + del_f[slut], HAV_NOD_ID)
    ring_akt = akt & ringf
    ct[ring_akt] = np.where(del_f[ring_akt] >= 0, n_w + del_f[ring_akt], HAV_NOD_ID)
    tappad = (ct[ring_akt] == -1) & (ctf_f[ring_akt] >= 0)
    if np.any(ct[ring_akt | (akt & Wf)] < -1) or np.any(tappad):
        raise UppstromsFel("Inkonsistent koppling mellan rutan och förberäkningen.")
    ct2 = ct.reshape(h, b)

    # 5. Gränspar: i utsnittet (med projektets mark) som i sänkgrafen, och utanför ur
    #    förberäkningens höjder (alla kanter där minst en cell ligger utanför utsnittet).
    #    Utsnittet får en extra ram: inaktiv inne i geografin (sambanden utåt ger
    #    förberäkningens gränspar), utlopp (HAV) där utsnittet når geografins kant.
    ct_typ = np.int32 if n_tot < 2**31 - 1 else np.int64
    ram_ct = np.full((h + 2, b + 2), BYGGNAD_NOD_ID, dtype=ct_typ)
    ram_akt = np.zeros((h + 2, b + 2), dtype=bool)
    ram_z = np.full((h + 2, b + 2), np.float32(-1e30), dtype=np.float32)
    kant = np.zeros((h + 2, b + 2), dtype=bool)
    if r0 == 0:
        kant[0, :] = True
    if r1 == gf_h:
        kant[-1, :] = True
    if c0 == 0:
        kant[:, 0] = True
    if c1 == gf_b:
        kant[:, -1] = True
    kant[1:-1, 1:-1] = False
    ram_ct[kant] = HAV_NOD_ID
    ram_akt[kant] = True
    ram_ct[1:-1, 1:-1] = ct2
    ram_akt[1:-1, 1:-1] = aktiv
    ram_z[1:-1, 1:-1] = eff_z
    kb_ram: dict[tuple[int, int], float] = {}
    for (u0, v0), hz in kb.items():
        ur0, uc0 = divmod(u0, b)
        vr0, vc0 = divmod(v0, b)
        kb_ram[((ur0 + 1) * (b + 2) + uc0 + 1, (vr0 + 1) * (b + 2) + vc0 + 1)] = hz
    gp = _granspar(ram_ct, ram_akt, ram_z, kb_ram, anvand_rust)
    w_a = [np.asarray(gp[0], dtype=np.float64)]
    a_a = [np.asarray(gp[1], dtype=np.int64)]
    b_a = [np.asarray(gp[2], dtype=np.int64)]
    m_a = [np.full(np.asarray(gp[0]).size, -1, dtype=np.int64)]
    # Kanter i omgivningen (minst en cell en yttre del, ingen cell i utsnittet).
    i_bbox = np.zeros((oh, ob), dtype=bool)
    i_bbox[r0 - o0 : r1 - o0, c0 - q0 : c1 - q0] = True
    ib_f = i_bbox.ravel()
    ct_of = ct_o.ravel()

    ov_rot = nd["overfall"]
    # Rotsänkor vars överfall (via mottagare) leder tillbaka till en inkopplad sänka.
    aterv = vald_rot.copy()
    giltig_m = mott_rot >= 0
    for _ in range(256):
        ny_a = aterv | (giltig_m & aterv[np.maximum(mott_rot, 0)])
        if np.array_equal(ny_a, aterv):
            break
        aterv = ny_a

    def koda(cell: NDArray[Any], w: NDArray[np.float64]) -> NDArray[np.int64]:
        """Del-id, eller utlopp/okänd för en cell utanför de inkopplade delarna. En sänka som inte
        är inkopplad är ett utlopp om den tar emot från en inkopplad sänka, eller om dess tröskel
        ligger högst på kantens höjd och dess överfall inte leder tillbaka till en inkopplad sänka
        (den kan då inte stiga över kanten och dämma tillbaka, och vattnet kommer inte tillbaka)."""
        d_ = del_o[cell]
        lov = ct_of[cell]
        r_ = rot[np.maximum(lov, 0)]
        utlopp = nedstroms[r_] | ((ov_rot[r_] <= w) & ~aterv[r_])
        utanfor_kod = np.where(utlopp, _NEDSTROMS, _OKAND)
        return np.where(d_ >= 0, n_w + d_, np.where(lov < 0, HAV_NOD_ID, utanfor_kod))

    akt_of = akt_o.ravel()
    for dr, dc in ((1, 0), (0, 1)):
        ua = idx2[: oh - dr, : ob - dc].ravel()
        va = idx2[dr:, dc:].ravel()
        m_ = akt_of[ua] & akt_of[va] & ~(ib_f[ua] & ib_f[va]) & ~ruta_f[ua] & ~ruta_f[va]
        m_ &= (del_o[ua] >= 0) | (del_o[va] >= 0)
        ua, va = ua[m_], va[m_]
        w_e = np.maximum(z_o.ravel()[ua], z_o.ravel()[va]).astype(np.float64)
        ka, kb2 = koda(ua, w_e), koda(va, w_e)
        olika = ka != kb2
        w_a.append(w_e[olika])
        a_a.append(ka[olika].astype(np.int64))
        b_a.append(kb2[olika].astype(np.int64))
        mot = np.where(
            ka == _OKAND, rot[np.maximum(ct_of[ua], 0)],
            np.where(kb2 == _OKAND, rot[np.maximum(ct_of[va], 0)], -1),
        )  # fmt: skip
        m_a.append(mot[olika])
    # Geografins kant: utlopp vid cellens höjd.
    kant_o = np.zeros((oh, ob), dtype=bool)
    if o0 == 0:
        kant_o[0, :] = True
    if o1 == gf_h:
        kant_o[-1, :] = True
    if q0 == 0:
        kant_o[:, 0] = True
    if q1 == gf_b:
        kant_o[:, -1] = True
    kc = np.flatnonzero(kant_o.ravel() & (del_o >= 0) & ~ib_f)
    w_a.append(z_o.ravel()[kc].astype(np.float64))
    a_a.append(n_w + del_o[kc].astype(np.int64))
    b_a.append(np.full(kc.size, HAV_NOD_ID, dtype=np.int64))
    m_a.append(np.full(kc.size, -1, dtype=np.int64))
    par_w = np.concatenate(w_a)
    par_m = np.concatenate(m_a)
    par_a = np.concatenate(a_a)
    par_b = np.concatenate(b_a)
    ordn = np.lexsort((np.maximum(par_a, par_b), np.minimum(par_a, par_b), par_w))

    # 6. Hierarkin: samma regel som `bygg_sankgraf` (lägsta gränspar först, union-find, utlopp).
    uf = list(range(n_tot + 1))
    ar_hav = [False] * (n_tot + 1)
    ar_hav[0] = True
    topp = [HAV_NOD_ID] + list(range(n_tot))
    forald: dict[int, int | None] = dict.fromkeys(range(n_tot))
    barn: dict[int, tuple[int, ...]] = {i: () for i in range(n_tot)}
    ov: dict[int, float] = {}
    ut_till: dict[int, int | None] = dict.fromkeys(range(n_tot))
    ut_lov: dict[int, int | None] = dict.fromkeys(range(n_tot))
    stang_orsak: dict[int, str] = {}
    stang_mot: dict[int, int] = {}
    nasta = n_tot

    def hitta(x: int) -> int:
        while uf[x] != x:
            uf[x] = uf[uf[x]]
            x = uf[x]
        return x

    for k in ordn.tolist():
        a, bb, w = int(par_a[k]), int(par_b[k]), float(par_w[k])
        kind = None
        if a < 0 and bb < 0:
            continue
        if a < 0 or bb < 0:
            kind = min(a, bb)
            ett = max(a, bb)
            ra, rb = hitta(ett + 1), 0
        else:
            ra, rb = hitta(a + 1), hitta(bb + 1)
        if ra == rb:
            continue
        if ar_hav[ra] or ar_hav[rb]:
            r_int = rb if ar_hav[ra] else ra
            nid = topp[r_int]
            if kind is not None:
                andra = None
            else:
                ett_a = a if hitta(a + 1) != r_int else bb
                andra = int(ett_a)
            ov[nid] = w
            forald[nid] = None
            ut_till[nid] = andra
            ut_lov[nid] = andra
            if kind == _OKAND:
                stang_orsak[nid] = "rinner till en yttre sänka som inte är inkopplad"
                stang_mot[nid] = int(par_m[k])
            uf[r_int] = 0
            ar_hav[r_int] = True
        else:
            a_id, b_id = topp[ra], topp[rb]
            lov_a, lov_b = a, bb
            if hitta(a + 1) != ra:
                lov_a, lov_b = bb, a
            if a_id > b_id:
                a_id, b_id, lov_a, lov_b, ra, rb = b_id, a_id, lov_b, lov_a, rb, ra
            p_id = nasta
            nasta += 1
            forald[p_id] = None
            barn[p_id] = (a_id, b_id)
            ut_till[p_id] = None
            ut_lov[p_id] = None
            forald[a_id] = forald[b_id] = p_id
            ov[a_id] = ov[b_id] = w
            ut_till[a_id], ut_till[b_id] = b_id, a_id
            ut_lov[a_id], ut_lov[b_id] = int(lov_b), int(lov_a)
            uf[rb] = ra
            topp[ra] = p_id

    # Komponenter utan utlopp: slutna områden (gårdar) får hindret som tröskel som i
    # `bygg_sankgraf`; annars stängs de (vattnet stannar) och flaggas.
    oupplosta = sorted({hitta(x + 1) for x in range(n_tot)} - {0})
    if oupplosta:
        etik, slutna = slutna_omraden(eff_z, aktiv)
        hinder = {o.etikett: o.hinder_rh2000 for o in slutna}
        etik_f = etik.ravel()
        for r_int in oupplosta:
            nid = topp[r_int]
            lov = nid
            while barn[lov]:
                lov = barn[lov][0]
            celler = np.flatnonzero(ct == lov)
            e = int(etik_f[celler[0]]) if celler.size else 0
            if e in hinder:
                hz = hinder[e]
                if barn[nid]:
                    hz = max(hz, ov[barn[nid][0]])
                ov[nid] = hz
                stang_orsak.setdefault(nid, "slutet område (hinder)")
            else:
                ov[nid] = (
                    max(ov.get(c, -math.inf) for c in barn[nid])
                    if barn[nid]
                    else float(eff_z.ravel()[celler].max())
                    if celler.size
                    else 0.0
                )
                stang_orsak[nid] = "inget utlopp hittat"
            forald[nid] = None

    # 7. Volymkurvor ur cellerna: rutans och de yttre lövens (utanför rutan, ur förberäkningen).
    i_w = (ct >= 0) & Wf
    lov_ids = np.concatenate([ct[i_w], n_w + bit_v])
    lov_z = np.concatenate([eff_z.ravel()[i_w].astype(np.float64), z_v])
    yta = f.px * f.px
    kurvor = _bygg_nodkurvor_nedifran_upp(range(nasta), forald, barn, ov, lov_ids, lov_z, yta)
    noder: dict[int, SankNod] = {}
    stangda: dict[int, dict[str, Any]] = {}
    for nid in range(nasta):
        vk, yk, botten, antal, avr = kurvor.pop(nid)
        typ, hinder_z = TYP_SANKA, None
        if nid in stang_orsak and stang_orsak[nid] == "slutet område (hinder)":
            typ, hinder_z = TYP_SLUTSANKA, ov[nid]
        elif nid in stang_orsak:
            a_topp = yk[-1].a_m2 if yk else yta
            v_topp = vk[-1].v_m3 if vk else 0.0
            z_topp = ov[nid]
            stangda[nid] = {"orsak": stang_orsak[nid], "mot_rotsanka": stang_mot.get(nid, -1),
                            "troskel_rh2000": round(z_topp, 3),
                            "max_volym_m3": v_topp, "x": 0.0, "y": 0.0}  # fmt: skip
            vk = (
                *vk,
                VolymPunkt(z_topp + STANGD_HOJD_M, v_topp + max(a_topp, yta) * STANGD_HOJD_M),
            )
            yk = (*yk, YtPunkt(z_topp + STANGD_HOJD_M, max(a_topp, yta)))
            ov[nid] = z_topp + STANGD_HOJD_M
        noder[nid] = SankNod(
            nod_id=nid, forald_id=forald[nid], barn_id=barn[nid], overfall_rh2000=ov[nid],
            overfall_x=0.0, overfall_y=0.0,
            ut_till_id=None if forald[nid] is None and nid in stang_orsak else ut_till[nid],
            volymkurva=vk, ytkurva=yk, avrinningsyta_m2=avr,
            persistens_m=max(0.0, ov[nid] - botten), osakerhet_m=0.0, botten_rh2000=botten,
            cell_antal=antal, typ=typ, hinder_rh2000=hinder_z,
        )  # fmt: skip
    for nid in stang_orsak:
        ut_lov[nid] = None
    for nid, s in stangda.items():
        lov = nid
        while noder[lov].barn_id:
            lov = noder[lov].barn_id[0]
        celler = np.flatnonzero(ct == lov)
        if celler.size:
            rr, cc = divmod(int(celler[0]), b)
            s["x"], s["y"] = (
                float(geo.x_min) + (cc + 0.5) * f.px,
                float(geo.y_max) - (rr + 0.5) * f.px,
            )

    # 8. Vatten utifrån: regnet på de yttre lövens celler (även ringen) och överfall från sänkor
    #    som inte är inkopplade (längre bort uppströms) till inkopplade.
    extra: dict[int, float] = {}
    if n_bit:
        per = np.bincount(bit_v, weights=vol_v, minlength=n_bit)
        for i, v in enumerate(per.tolist()):
            if v > 0.0:
                extra[n_w + i] = v
    over = nd["overforingar"]
    ov_cell = nd["overfall_cell"]
    inflode_m3 = 0.0
    ej_placerat = 0.0
    if over.size:
        src = over[:, 0].astype(np.int64)
        dst = over[:, 1].astype(np.int64)
        vol = over[:, 2]
        # Rötter med celler i rutan räknas av rutans egen graf; bara sänkor helt utanför rutan
        # (och utanför de inkopplade) ger överfall som läggs till här.
        i_rutan_rot = np.zeros(n_f, dtype=bool)
        i_rutan_rot[rot[ctf_f[Wf & (ctf_f >= 0)]]] = True
        kalla_rot = rot[src]
        ok = (
            (dst >= 0)
            & ~vald_rot[kalla_rot]
            & ~i_rutan_rot[kalla_rot]
            & vald_rot[rot[np.maximum(dst, 0)]]
        )
        for s_, d_, v_ in zip(src[ok].tolist(), dst[ok].tolist(), vol[ok].tolist(), strict=True):
            t = int(ut_lov_f[s_])
            if t < 0 or not nd["ar_lov"][t]:
                t = d_
                while nd["barn"][t, 0] >= 0:
                    t = int(nd["barn"][t, 0])
            mal_id = -1
            # Delen av lövet där överfallet kommer in: tröskelcellen eller en granne till den.
            z_of = z_o.ravel()
            oc = int(ov_cell[s_])
            if oc >= 0:
                orr, occ = divmod(oc, gf_b)
                # Vattnet rinner över tröskeln till den lägsta grannen på mottagarsidan.
                bast_z = math.inf
                for dr, dc in ((0, 0), (-1, 0), (1, 0), (0, -1), (0, 1)):
                    rr2, cc2 = orr + dr - o0, occ + dc - q0
                    if 0 <= rr2 < oh and 0 <= cc2 < ob:
                        c2 = rr2 * ob + cc2
                        if ct_of[c2] == t and del_o[c2] >= 0 and float(z_of[c2]) < bast_z:
                            bast_z = float(z_of[c2])
                            mal_id = n_w + int(del_o[c2])
            if mal_id < 0:
                kand_b = np.flatnonzero(bit_lov == t)
                if kand_b.size:
                    lag = [float(z_v[bit_v == i].min()) for i in kand_b.tolist()]
                    mal_id = n_w + int(kand_b[int(np.argmin(lag))])
                else:
                    kand = np.flatnonzero((ctf_f == t) & Wf & (ct >= 0))
                    if not kand.size:
                        ej_placerat += v_
                        continue
                    mal_id = int(ct[kand[np.argmin(eff_z.ravel()[kand])]])
            extra[mal_id] = extra.get(mal_id, 0.0) + v_
            inflode_m3 += v_
    virtuella = list(range(n_w, n_tot))
    graf = SankGraf(
        noder=noder, cell_till_nod=ct2, flodesvagar=[], geo=geo, filtrerad=False,
        persistens_faktor=None, mark_z=eff_z, markslag=np.asarray(eff_slag, dtype=np.uint8),
        ut_lov_id=ut_lov, overfall_celler={},
    )  # fmt: skip
    info = {
        "yttre_rotsankor": len(valda), "virtuella_lov": virtuella, "rutans_lov": int(n_w),
        "yttre_lovdelar": int(n_bit),
        "celler_yttre_lov": int(celler_v.size), "nedstroms_utlopp": int(nedstroms.sum()),
        "regn_pa_yttre_lov_m3": round(float(vol_v.sum()), 1),
        "overfall_fran_sankor_langre_bort_m3": round(inflode_m3, 1),
        "ej_placerat_m3": round(ej_placerat, 1),
    }  # fmt: skip
    return Skarvning(graf=graf, rc=rc, W=W, extra_lov_m3=extra, stangda=stangda, info=info)


def skarva_med_utokning(
    f: Forberakning,
    projekt_rc: tuple[int, int, int, int],
    mark_z: NDArray[np.float32],
    markslag: NDArray[np.uint8],
    geo: GeoTransformInfo,
    regn_m: float,
    *,
    brytlinjer: tuple[BrytlinjePost, ...] = (),
    oppningar: tuple[OppningPost, ...] = (),
    max_varv: int = 3,
    anvand_rust: bool | None = None,
) -> Skarvning:
    """`skarva`, och om vatten stannar bakom en stängd kant (vattnet når en yttre sänka som inte
    var inkopplad) kopplas den sänkan in och allt görs om, högst `max_varv` gånger. Det som
    återstår efter det står kvar som stängd kant med varning (konservativt).

    Valet görs med statisk fyllning utan takvatten (takvattnet läggs på efteråt av lösaren)."""
    from sankgraf.fyllning import statisk_fyllning

    extra: set[int] = set()
    sk = skarva(f, projekt_rc, mark_z, markslag, geo, brytlinjer=brytlinjer, oppningar=oppningar,
                anvand_rust=anvand_rust)  # fmt: skip
    for varv in range(max_varv):
        if not sk.stangda:
            break
        res = statisk_fyllning(sk.graf, sk.regn_raster(regn_m), extra_lov_m3=sk.extra_lov_m3)
        nya = set()
        for nid, st in sk.stangda.items():
            over = float(res.nod_volym_m3.get(nid, 0.0)) - float(st["max_volym_m3"])
            mot = int(st.get("mot_rotsanka", -1))
            if over > VARNING_UT_M3 and mot >= 0 and mot not in extra:
                nya.add(mot)
        if not nya:
            break
        extra |= nya
        sk = skarva(
            f, projekt_rc, mark_z, markslag, geo, brytlinjer=brytlinjer, oppningar=oppningar,
            anvand_rust=anvand_rust, extra_rotter=tuple(sorted(extra)),
        )  # fmt: skip
        sk.info["utokningsvarv"] = varv + 1
    sk.info["inkopplade_vid_behov"] = sorted(extra)
    return sk



def kontrollera_k1_rutor(
    f: Forberakning, k1_rotter: Sequence[Path], projekt_rc: tuple[int, int, int, int]
) -> dict[str, Any]:
    """Jämför förberäkningens K1-rutor (sha256 av `mark.tif`) med rutorna i projektets underlag.

    Regel: varje K1-ruta som förberäkningen byggdes av måste finnas i någon av `k1_rotter` och ha
    samma kontrollsumma, utom rutor som överlappar projektrutan (där får förslaget ändra marken; de
    jämförs utanför projektrutan i ringen, se `skarva`). Saknade rutor eller avvikelser ger fel.
    """
    from gemensamt.hash import sha256_fil
    from testsvit.k1_io import las_geotiff

    summor: dict[str, str] = dict(f.meta.get("k1_kontrollsummor") or {})
    if not summor:
        raise UppstromsFel(
            "Förberäkningen saknar kontrollsummor för K1-rutorna; den kan inte kontrolleras mot "
            "projektets underlag och måste göras om."
        )
    x0, y0, x1, y1 = f.xy(*projekt_rc)
    avvikande, saknade, overlappande = [], [], 0
    for ruta_id, sha in sorted(summor.items()):
        mapp = next(
            (Path(r) / ruta_id for r in k1_rotter if (Path(r) / ruta_id / "mark.tif").is_file()),
            None,
        )
        if mapp is None:
            saknade.append(ruta_id)
            continue
        _, geo = las_geotiff(mapp / "mark.tif")
        if geo.x_min < x1 and geo.x_max > x0 and geo.y_min < y1 and geo.y_max > y0:
            overlappande += 1
            continue
        if sha256_fil(mapp / "mark.tif") != sha:
            avvikande.append(ruta_id)
    if saknade or avvikande:
        raise UppstromsFel(
            "Förberäkningen gäller en annan markmodell än projektets underlag: "
            f"{len(avvikande)} K1-rutor har ändrats ({', '.join(avvikande[:5])}), "
            f"{len(saknade)} saknas ({', '.join(saknade[:5])}). Gör om förberäkningen."
        )
    return {
        "k1_rutor_kontrollerade": len(summor) - overlappande,
        "k1_rutor_i_projektrutan": overlappande,
    }
