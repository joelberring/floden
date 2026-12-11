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
import os
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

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

if TYPE_CHECKING:
    from sankgraf.takvatten import TakvattenFordelning

FORMAT = "floden-uppstroms-forberakning/v1"
"""Kontrakt K52 – Förberäkning uppströms (`docs/DATAKONTRAKT.md`, `docs/UPPSTROMS-METOD.md`)."""
K1_KONTROLLFILER: tuple[str, ...] = (
    "mark.tif",
    "markslag.tif",
    "brytlinjer.gpkg",
    "oppningar.gpkg",
    "recipient.tif",
)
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


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _brytlinjer_till_json(brytlinjer: Sequence[BrytlinjePost]) -> bytes:
    poster = []
    for p in brytlinjer:
        poster.append(
            {
                "typ": str(p.typ),
                "hojd_m": float(p.hojd_m),
                "koordinater": [[float(e), float(n)] for e, n in p.koordinater],
                "z_kron_rh2000": (
                    [float(z) for z in p.z_kron_rh2000] if p.z_kron_rh2000 is not None else None
                ),
                "z_botten_rh2000": (
                    [float(z) for z in p.z_botten_rh2000]
                    if p.z_botten_rh2000 is not None
                    else None
                ),
                "tvarfall": float(p.tvarfall) if p.tvarfall is not None else None,
                "kalla": p.kalla,
                "osakerhet_m": float(p.osakerhet_m) if p.osakerhet_m is not None else None,
            }
        )
    return json.dumps(poster, ensure_ascii=False, sort_keys=True).encode("utf-8")


def _brytlinjer_fran_json(data: bytes) -> tuple[BrytlinjePost, ...]:
    poster = json.loads(data.decode("utf-8"))
    ut: list[BrytlinjePost] = []
    for d in poster:
        ut.append(
            BrytlinjePost(
                typ=str(d["typ"]),
                hojd_m=float(d["hojd_m"]),
                koordinater=tuple((float(p[0]), float(p[1])) for p in d["koordinater"]),
                z_kron_rh2000=(
                    tuple(float(z) for z in d["z_kron_rh2000"])
                    if d.get("z_kron_rh2000") is not None
                    else None
                ),
                z_botten_rh2000=(
                    tuple(float(z) for z in d["z_botten_rh2000"])
                    if d.get("z_botten_rh2000") is not None
                    else None
                ),
                tvarfall=float(d["tvarfall"]) if d.get("tvarfall") is not None else None,
                kalla=d.get("kalla"),
                osakerhet_m=float(d["osakerhet_m"]) if d.get("osakerhet_m") is not None else None,
            )
        )
    return tuple(ut)


def k1_kontrollsummor_for_mapp(
    k1_rotter: Path | Sequence[Path], ruta_ider: Sequence[str] | None = None
) -> dict[str, dict[str, str]]:
    """Beräknar K52-kontrollsummor per K1-ruta för alla närvarande K1-filer."""
    from gemensamt.hash import sha256_fil

    rot_lista = (
        [Path(k1_rotter)] if isinstance(k1_rotter, str | Path) else [Path(r) for r in k1_rotter]
    )
    if ruta_ider is None:
        id_set: set[str] = set()
        for r in rot_lista:
            if r.is_dir():
                for child in r.iterdir():
                    if child.is_dir() and (child / "mark.tif").is_file():
                        id_set.add(child.name)
        ider = sorted(id_set)
    else:
        ider = sorted({str(x) for x in ruta_ider})

    ut: dict[str, dict[str, str]] = {}
    for rid in ider:
        mapp = next(
            (r / rid for r in rot_lista if (r / rid / "mark.tif").is_file()),
            None,
        )
        if mapp is None:
            rot_txt = ", ".join(str(r) for r in rot_lista)
            raise UppstromsFel(f"K1-rutan {rid!r} saknas under {rot_txt}.")
        ut[rid] = {
            fil: sha256_fil(mapp / fil)
            for fil in K1_KONTROLLFILER
            if (mapp / fil).is_file()
        }
    return ut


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
    """En geografis förberäkning (K52; rasterna läses med mmap, bara utsnitt läses in)."""

    meta: dict[str, Any]
    ct: NDArray[np.int32]
    z: NDArray[np.float32]
    aktiv: NDArray[np.bool_]
    vol: NDArray[np.float32]
    n: dict[str, NDArray[Any]]
    recipient: NDArray[np.bool_] | None = None
    brytlinjer: tuple[BrytlinjePost, ...] = ()
    tak_per_cell: NDArray[np.float32] | None = None
    _lov: dict[int, NDArray[np.int64]] = field(default_factory=dict, repr=False)

    @classmethod
    def las(cls, mapp: str | Path) -> Forberakning:
        mapp = Path(mapp)
        if not (mapp / "meta.json").is_file():
            raise UppstromsFel(f"Förberäkningen saknas: {mapp}.")
        meta = json.loads((mapp / "meta.json").read_text(encoding="utf-8"))
        faktiskt = meta.get("kontrakt") or meta.get("format")
        if faktiskt != FORMAT:
            raise UppstromsFel(
                f"Förberäkningen har formatet {faktiskt!r}, väntade {FORMAT!r}; "
                "den måste göras om."
            )
        nd = np.load(mapp / "noder.npz")
        rec = (
            np.load(mapp / "recipient.npy", mmap_mode="r")
            if (mapp / "recipient.npy").is_file()
            else None
        )
        bryt = (
            _brytlinjer_fran_json((mapp / "brytlinjer.json").read_bytes())
            if (mapp / "brytlinjer.json").is_file()
            else ()
        )
        tak_pc = (
            np.load(mapp / "tak_per_cell.npy", mmap_mode="r")
            if (mapp / "tak_per_cell.npy").is_file()
            else None
        )
        return cls(
            meta=meta,
            ct=np.load(mapp / "ct.npy", mmap_mode="r"),
            z=np.load(mapp / "z.npy", mmap_mode="r"),
            aktiv=np.load(mapp / "aktiv.npy", mmap_mode="r"),
            vol=np.load(mapp / "vol.npy", mmap_mode="r"),
            n={k: nd[k] for k in nd.files},
            recipient=rec,
            brytlinjer=bryt,
            tak_per_cell=tak_pc,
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
        self,
        *,
        regn_m: float,
        takvatten: bool,
        avtappning: bool,
        cellstorlek_m: float,
        takvatten_andel_ledning: float | None = None,
    ) -> list[str]:
        """Antagandena måste stämma; det som bevisligen ger mer vatten godtas med en notering.

        Fel: annat regn, annan cellstorlek, förberäkning utan takvatten när projektet har det,
        eller avvikande `takvatten_andel_ledning` när takvatten används.
        Godtas (konservativt): projektet utan takvatten men förberäkningen med (mer vatten utifrån);
        avtappning i projektet (förberäkningen har ingen avtappning utanför rutan: mer vatten).
        """
        m = self.meta
        if abs(float(m["regn_m"]) - regn_m) > 1e-6:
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
                "vattnet från taken utanför rutan saknas. Gör om förberberäkningen med takvatten."
            )
        if takvatten and takvatten_andel_ledning is not None:
            meta_andel = float(m.get("takvatten_andel_ledning", 0.0))
            if abs(meta_andel - float(takvatten_andel_ledning)) > 1e-6:
                raise UppstromsFel(
                    f"Förberäkningen räknade med takvatten_andel_ledning={meta_andel:g}, "
                    f"frågan {float(takvatten_andel_ledning):g}. Gör om förberäkningen."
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
    brytlinjer: Sequence[BrytlinjePost] = (),
    recipient_mask: NDArray[np.bool_] | None = None,
    k1_kontrollsummor: Mapping[str, str | Mapping[str, str]] | None = None,
    anvand_rust: bool | None = None,
) -> dict[str, Any]:
    """Sparar K52-förberäkningen för en geografi (`floden-uppstroms-forberakning/v1`).

    `graf` ska vara byggd med `bygg_sankgraf` (utan persistensfilter), med takvatten om projekten
    ska räkna med takvatten; `nod_niva_rh2000` och `lagrat_m3` ur dess statiska fyllning med
    samma regn. `brytlinjer` och `recipient_mask` som grafen byggdes med lagras för skarvning.
    `k1_kontrollsummor` (ruta -> sha256 av `mark.tif`, eller karta fil -> sha256) sparas och
    kontrolleras automatiskt i `skarva`/`skarva_med_utokning`. Kontrollerar att överfallen ger
    fyllningens magasin.
    """
    from gemensamt.hash import sha256_fil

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
    eff_rec = recipient_mask if recipient_mask is not None else graf.recipient_mask
    rec_arr: NDArray[np.bool_] | None = None
    if eff_rec is not None:
        rec_arr = np.asarray(eff_rec, dtype=bool)
        if rec_arr.shape != z.shape:
            raise UppstromsFel(
                f"recipient_mask har form {rec_arr.shape}, förberäkningens rutnät {z.shape}."
            )
    tak_per_cell: NDArray[np.float32] | None = None
    tv = graf.takvatten
    if tv is not None and not tv.tom:
        yta = float(graf.geo.pixelstorlek_x) * float(graf.geo.pixelstorlek_y)
        tak_vol = np.where(graf.markslag == MARKSLAG_BYGGNAD, regn_m, 0.0) * yta
        till_mark_f, _, _ = tv.fordela(tak_vol)
        tak_per_cell = np.asarray(till_mark_f, dtype=np.float32)

    n = max(graf.noder) + 1
    forald = np.full(n, -1, dtype=np.int64)
    ut_lov = np.full(n, -1, dtype=np.int64)
    overfall = np.zeros(n)
    niva = np.zeros(n)
    ar_lov = np.zeros(n, dtype=bool)
    barn = np.full((n, 2), -1, dtype=np.int64)
    ut_till_rec = np.zeros(n, dtype=bool)
    for nid, nod in graf.noder.items():
        forald[nid] = -1 if nod.forald_id is None else nod.forald_id
        u = graf.ut_lov_id.get(nid)
        ut_lov[nid] = -1 if u is None else u
        overfall[nid] = nod.overfall_rh2000
        niva[nid] = nod_niva_rh2000.get(nid, nod.botten_rh2000)
        ar_lov[nid] = nod.ar_lov
        ut_till_rec[nid] = bool(graf.ut_till_recipient.get(nid, False))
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
    ov_cell = np.full(n, -1, dtype=np.int64)
    for nid, celler in graf.overfall_celler.items():
        if celler:
            ov_cell[nid] = int(celler[0][0]) * z.shape[1] + int(celler[0][1])

    ct_fil = mapp / "ct.npy"
    z_fil = mapp / "z.npy"
    akt_fil = mapp / "aktiv.npy"
    vol_fil = mapp / "vol.npy"
    noder_fil = mapp / "noder.npz"
    np.save(ct_fil, ct)
    np.save(z_fil, z)
    np.save(akt_fil, aktiv)
    np.save(vol_fil, vol)
    np.savez(
        noder_fil, forald=forald, ut_lov=ut_lov, overfall=overfall, niva=niva,
        ar_lov=ar_lov, barn=barn, lov_in=lov_in, rot=rot, mott_rot=mott_rot,
        overforingar=np.asarray(over, dtype=np.float64).reshape(-1, 3), overfall_cell=ov_cell,
        ut_till_rec=ut_till_rec,
    )  # fmt: skip
    sha_rec: str | None = None
    rec_fil = mapp / "recipient.npy"
    if rec_arr is not None:
        np.save(rec_fil, rec_arr)
        sha_rec = sha256_fil(rec_fil)
    elif rec_fil.exists():
        rec_fil.unlink()

    bryt_lista = tuple(brytlinjer)
    sha_bryt: str | None = None
    bryt_fil = mapp / "brytlinjer.json"
    if bryt_lista:
        bryt_bytes = _brytlinjer_till_json(bryt_lista)
        bryt_fil.write_bytes(bryt_bytes)
        sha_bryt = _sha_bytes(bryt_bytes)
    elif bryt_fil.exists():
        bryt_fil.unlink()

    sha_tak_pc: str | None = None
    tak_fil = mapp / "tak_per_cell.npy"
    if tak_per_cell is not None:
        np.save(tak_fil, tak_per_cell)
        sha_tak_pc = sha256_fil(tak_fil)
    elif tak_fil.exists():
        tak_fil.unlink()

    summor_ut: dict[str, Any] = {}
    for rid, post in sorted((k1_kontrollsummor or {}).items()):
        summor_ut[str(rid)] = (
            {str(k): str(v) for k, v in sorted(post.items())}
            if isinstance(post, Mapping)
            else str(post)
        )

    geo = graf.geo
    meta = {
        "kontrakt": FORMAT,
        "format": FORMAT,
        "x_min": float(geo.x_min), "y_max": float(geo.y_max),
        "px": float(geo.pixelstorlek_x), "form": list(z.shape), "epsg": int(geo.epsg),
        "regn_m": float(regn_m),
        "takvatten": tv is not None and not tv.tom,
        "takvatten_andel_ledning": float(tv.andel_ledning) if tv is not None else 0.0,
        "avtappning_mm_h": 0.0, "forluster": "inga",
        "har_recipient": rec_arr is not None,
        "brytlinjer": len(bryt_lista),
        "sha256_ct": sha256_fil(ct_fil),
        "sha256_z": sha256_fil(z_fil),
        "sha256_mark_z": _sha(z),
        "sha256_aktiv": sha256_fil(akt_fil),
        "sha256_vol": sha256_fil(vol_fil),
        "sha256_noder": sha256_fil(noder_fil),
        "sha256_recipient": sha_rec,
        "sha256_brytlinjer": sha_bryt,
        "sha256_tak_per_cell": sha_tak_pc,
        "sha256_markslag": _sha(graf.markslag),
        "k1_kontrollsummor": summor_ut,
        "noder": int(n), "lov": antal_lov, "rotsankor": int((forald < 0).sum()),
        "overforingar": len(over),
        "kvar_i_sankor_m3": float(kvar),
    }  # fmt: skip
    (mapp / "meta.json").write_text(json.dumps(meta, indent=2, sort_keys=True), encoding="utf-8")
    return meta


@dataclass
class Skarvning:
    """Projektrutans sänkgraf med de yttre sänkorna inkopplade som noder utan celler."""

    graf: SankGraf
    """Grafen (utan takvatten; lägg på det med `med_takvatten`). Cellerna är rutan plus en ring."""
    rc: tuple[int, int, int, int]
    """Utsnittet (rutan + ringen) i geografins rutnät."""
    W: NDArray[np.bool_]
    """Projektrutan som mask i utsnittet (ringen är False)."""
    extra_lov_m3: dict[int, float]
    """Vatten utifrån per lövnod (m³) vid förberäkningens regn."""
    stangda: dict[int, dict[str, Any]]
    """Rotnoder som fått stängd kant (vattnet stannar) och varför."""
    info: dict[str, Any]
    _tak_bas_bbox: NDArray[np.bool_] | None = field(default=None, repr=False)
    _z_bas_bbox: NDArray[np.float32] | None = field(default=None, repr=False)
    _f_tak_bbox_area_m2: NDArray[np.float64] | None = field(default=None, repr=False)
    _har_ut_kant: tuple[bool, bool, bool, bool] = field(
        default=(False, False, False, False), repr=False
    )
    _tv_skala_dynamik: dict[int, float] = field(default_factory=dict, repr=False)

    def regn_raster(self, regn_m: float) -> NDArray[np.float64]:
        """Regnet per cell: i rutan, 0 i ringen (ringens vatten ligger i `extra_lov_m3`)."""
        return np.where(self.W, regn_m, 0.0)

    def med_takvatten(self, tv: TakvattenFordelning, regn_m: float) -> Skarvning:
        """Kopplar på takvatten och deduplicerar kantringens / gränsbyggnaders takvatten.

        Byggnader som korsar projektrutans gräns eller ligger i ringen/utanför har redan sitt
        ring-/yttre bidrag i `extra_lov_m3` via `forbered` (`tak_per_cell.npy`). Metoden spårar
        exakt per byggnadskluster mot baslinjens `bygg_takvatten` och `tak_per_cell.npy` så att
        takvattnet på `W`, `ring` och utanför summerar utan dubbelräkning eller volymtapp.
        """
        from scipy import ndimage

        from sankgraf.takvatten import bygg_takvatten

        if tv.tom:
            return replace(self, graf=replace(self.graf, takvatten=tv))

        h, b = self.graf.mark_z.shape
        n_celler = h * b
        eff_z = np.asarray(self.graf.mark_z, dtype=np.float32)
        eff_slag = np.asarray(self.graf.markslag, dtype=np.uint8)
        eff_slag_f = eff_slag.ravel()
        tak_proj = eff_slag == MARKSLAG_BYGGNAD
        Wf = self.W.ravel()
        ring = ~self.W
        ring_f = ~Wf
        ct = np.asarray(self.graf.cell_till_nod, dtype=np.int64).ravel()
        extra = dict(self.extra_lov_m3)
        regn_f = float(regn_m)
        cell_area = float(tv.cell_area_m2)
        kvar_ledn = 1.0 - float(tv.andel_ledning)
        har_yttre_geokant = any(self._har_ut_kant)

        tak_bas = (
            self._tak_bas_bbox if self._tak_bas_bbox is not None else np.zeros((h, b), dtype=bool)
        )
        z_bas = self._z_bas_bbox if self._z_bas_bbox is not None else eff_z
        har_f_tak = self._f_tak_bbox_area_m2 is not None
        f_tak_m3 = (
            self._f_tak_bbox_area_m2 * regn_f
            if self._f_tak_bbox_area_m2 is not None
            else np.zeros((h, b), dtype=np.float64)
        )
        f_tak_m3_f = f_tak_m3.ravel()

        # 1. Analysera scenariots byggnader (inre vs gräns, oförändrad vs ändrad).
        n_g = tv.antal_byggnader
        ar_grans = np.zeros(n_g, dtype=bool)
        oforandrad_g = np.zeros(n_g, dtype=bool)
        k_W_g = np.zeros(n_g, dtype=np.int64)
        k_ring_g = np.zeros(n_g, dtype=np.int64)
        struct3 = np.ones((3, 3), dtype=bool)
        g_taks: list[NDArray[np.bool_]] = []
        g_mal_cs: list[NDArray[np.int64]] = []
        g_sels: list[NDArray[np.bool_]] = []

        for g in range(n_g):
            gt = tv.tak_grupp == g
            g_taks.append(gt)
            kw = int(np.count_nonzero(gt & self.W))
            kr = int(np.count_nonzero(gt & ring))
            k_W_g[g] = kw
            k_ring_g[g] = kr
            sel_m = tv.mal_grupp == g
            g_sels.append(sel_m)
            mal_c = tv.mal_cell[sel_m]
            g_mal_cs.append(mal_c)
            mal_i_ring = bool(np.any(ring_f[mal_c])) if mal_c.size else False
            har_ut = float(tv.ut_vikt[g]) > 0.0
            ar_grans[g] = (kr > 0) or mal_i_ring or har_ut

            halo = ndimage.binary_dilation(gt, structure=struct3) & self.W
            tak_samma = bool(np.array_equal(tak_proj[halo], tak_bas[halo]))
            z_samma = bool(np.array_equal(eff_z[halo], z_bas[halo]))
            if mal_c.size:
                tak_samma = tak_samma and bool(
                    np.array_equal(tak_proj.ravel()[mal_c], tak_bas.ravel()[mal_c])
                )
                z_samma = z_samma and bool(
                    np.array_equal(eff_z.ravel()[mal_c], z_bas.ravel()[mal_c])
                )
            oforandrad_g[g] = tak_samma and z_samma

        # 2. Spåra baslinjens byggnadskomponenter och deras andel av f_tak_m3 (om f_tak finns).
        n_bas = 0
        b_taks: list[NDArray[np.bool_]] = []
        k_W_b = np.zeros(0, dtype=np.int64)
        ar_grans_b = np.zeros(0, dtype=bool)
        oforandrad_b = np.zeros(0, dtype=bool)
        f_tak_per_b_W: list[NDArray[np.float64]] = []
        pure_outside_W = np.zeros(n_celler, dtype=np.float64)

        if har_f_tak and np.any(tak_bas):
            slag_bas = np.where(
                tak_bas,
                MARKSLAG_BYGGNAD,
                np.where(eff_slag == MARKSLAG_BYGGNAD, 1, eff_slag),
            ).astype(np.uint8)
            tv_bas = bygg_takvatten(
                z_bas, slag_bas, self.graf.geo, andel_ledning=tv.andel_ledning
            )
            n_bas = tv_bas.antal_byggnader
            k_W_b = np.zeros(n_bas, dtype=np.int64)
            ar_grans_b = np.zeros(n_bas, dtype=bool)
            oforandrad_b = np.zeros(n_bas, dtype=bool)
            tot_in_bbox_mark = np.zeros(n_celler, dtype=np.float64)
            tot_ut_bbox_mark = np.zeros(n_celler, dtype=np.float64)
            b_weights: list[tuple[bool, NDArray[np.int64], NDArray[np.float64]]] = []
            for b_idx in range(n_bas):
                bt = tv_bas.tak_grupp == b_idx
                b_taks.append(bt)
                kwb = int(np.count_nonzero(bt & self.W))
                krb = int(np.count_nonzero(bt & ring))
                k_W_b[b_idx] = kwb
                sel_mb = tv_bas.mal_grupp == b_idx
                mc_b = tv_bas.mal_cell[sel_mb]
                mal_r_b = bool(np.any(ring_f[mc_b])) if mc_b.size else False
                har_ut_b = float(tv_bas.ut_vikt[b_idx]) > 0.0
                ar_grans_b[b_idx] = (krb > 0) or mal_r_b or har_ut_b
                halo_b = ndimage.binary_dilation(bt, structure=struct3) & self.W
                ofor_b = bool(
                    np.array_equal(tak_proj[halo_b], tak_bas[halo_b])
                    and np.array_equal(eff_z[halo_b], z_bas[halo_b])
                )
                if mc_b.size and ofor_b:
                    ofor_b = bool(
                        np.array_equal(tak_proj.ravel()[mc_b], tak_bas.ravel()[mc_b])
                        and np.array_equal(eff_z.ravel()[mc_b], z_bas.ravel()[mc_b])
                    )
                oforandrad_b[b_idx] = ofor_b

                b_vol = float(kwb + krb) * cell_area * regn_f * kvar_ledn
                w_arr = b_vol * tv_bas.mal_vikt[sel_mb]
                b_weights.append((har_ut_b, mc_b, w_arr))
                if mc_b.size:
                    if har_ut_b:
                        np.add.at(tot_ut_bbox_mark, mc_b, w_arr)
                    else:
                        np.add.at(tot_in_bbox_mark, mc_b, w_arr)

            # Inre basbyggnader (`ut_vikt == 0`) har hela sin takyta inom `bbox`, så deras
            # verkliga andel av `f_tak_m3` är exakt känd; återstoden tillhör bara gränsbyggnader
            # som sträcker sig utanför `bbox` (`ut_vikt > 0`) samt rena ytterbyggnader.
            f_tak_rest = np.maximum(0.0, f_tak_m3_f - tot_in_bbox_mark)
            for har_ut_b, mc_b, w_arr in b_weights:
                fb = np.zeros(n_celler, dtype=np.float64)
                if mc_b.size:
                    if not har_ut_b:
                        den_in = tot_in_bbox_mark[mc_b]
                        skala_in = np.where(
                            den_in > f_tak_m3_f[mc_b],
                            f_tak_m3_f[mc_b] / np.maximum(den_in, 1e-30),
                            1.0,
                        )
                        np.add.at(fb, mc_b, w_arr * skala_in)
                    else:
                        den_ut = tot_ut_bbox_mark[mc_b]
                        andel_ut = np.where(den_ut > 0.0, w_arr / np.maximum(den_ut, 1e-30), 0.0)
                        np.add.at(fb, mc_b, f_tak_rest[mc_b] * andel_ut)
                f_tak_per_b_W.append(np.where(Wf, fb, 0.0))

            har_bas_kalla = (tot_in_bbox_mark > 0.0) | (tot_ut_bbox_mark > 0.0)
            pure_outside_W = np.where(Wf & ~har_bas_kalla, f_tak_m3_f, 0.0)
        elif har_f_tak:
            pure_outside_W = np.where(Wf, f_tak_m3_f, 0.0)

        # 3. Klustra överlappande scenario- och baslinjebyggnader (1-1 eller sammanslagna).
        n_tot_k = n_g + n_bas
        uf = list(range(n_tot_k))

        def _hitta(x: int) -> int:
            while uf[x] != x:
                uf[x] = uf[uf[x]]
                x = uf[x]
            return x

        def _foga(x: int, y: int) -> None:
            rx, ry = _hitta(x), _hitta(y)
            if rx != ry:
                uf[ry] = rx

        for g in range(n_g):
            gt = g_taks[g]
            for b_idx in range(n_bas):
                if bool(np.any(gt & b_taks[b_idx])):
                    _foga(g, n_g + b_idx)

        kluster: dict[int, tuple[list[int], list[int]]] = {}
        for g in range(n_g):
            r = _hitta(g)
            kluster.setdefault(r, ([], []))[0].append(g)
        for b_idx in range(n_bas):
            r = _hitta(n_g + b_idx)
            kluster.setdefault(r, ([], []))[1].append(b_idx)

        ny_mal_vikt = tv.mal_vikt.copy()
        ny_ut_vikt = tv.ut_vikt.copy()
        dyna_skala: dict[int, float] = {}
        hav_tillagg_m3 = 0.0

        def _placera_volym_i_nod_eller_hav(cell_idx: int, vol_m3: float) -> None:
            nonlocal hav_tillagg_m3
            if vol_m3 <= 0.0:
                return
            nid_c = int(ct[cell_idx])
            if nid_c >= 0:
                extra[nid_c] = extra.get(nid_c, 0.0) + vol_m3
            elif nid_c == HAV_NOD_ID:
                hav_tillagg_m3 += vol_m3

        def _yttre_grann_nod(g: int) -> int | None:
            """Hittar ansluten yttre lövnod intill byggnad `g`:s yttre ring/kant."""
            if har_yttre_geokant:
                return None
            # Närmaste aktiva ring- eller granncell utanför `g` med ct >= 0.
            gt = g_taks[g]
            grann = ndimage.binary_dilation(gt, structure=struct3) & ~gt & ring
            for c_idx in np.flatnonzero(grann.ravel()).tolist():
                nid_c = int(ct[c_idx])
                if nid_c >= 0:
                    return nid_c
            return None

        # 4. Fördela takvatten exakt per kluster (Fall A, B, C och blandade fall).
        for g_lista, b_lista in kluster.values():
            if not g_lista:
                # Helt riven baslinjebyggnad: inget takvatten i W.
                continue

            ar_oforandrad = (
                har_f_tak
                and all(bool(oforandrad_g[g]) for g in g_lista)
                and all(bool(oforandrad_b[b_idx]) for b_idx in b_lista)
            )
            har_grans = any(bool(ar_grans[g]) for g in g_lista) or any(
                bool(ar_grans_b[b_idx]) for b_idx in b_lista
            )

            if not har_grans:
                # Strikt inre byggnad (oförändrad, ändrad eller ny): tv hanterar allt på W.
                continue

            if ar_oforandrad:
                # Oförändrad gränsbyggnad:
                # - Utanför bbox (ut_vikt > 0): hämta exakt basandel `f_tak_per_b_W` på W.
                # - Helt inom bbox (ut_vikt == 0): skala W-vikten med (k_W + k_ring) / k_W.
                behov_utifrån = any(float(tv.ut_vikt[g]) > 0.0 for g in g_lista)
                if not behov_utifrån:
                    for g in g_lista:
                        sel_m = g_sels[g]
                        mal_c = g_mal_cs[g]
                        i_W = Wf[mal_c]
                        i_ring = ~i_W
                        kw = int(k_W_g[g])
                        ktot = int(kw + k_ring_g[g])
                        if kw > 0:
                            ny_mal_vikt[sel_m] = np.where(
                                i_W, ny_mal_vikt[sel_m] * (float(ktot) / float(kw)), 0.0
                            )
                        else:
                            for cc, ww in zip(
                                mal_c[i_W].tolist(), ny_mal_vikt[sel_m][i_W].tolist(), strict=True
                            ):
                                _placera_volym_i_nod_eller_hav(
                                    int(cc),
                                    float(ktot) * cell_area * regn_f * kvar_ledn * float(ww),
                                )
                            ny_mal_vikt[sel_m] = 0.0
                        ny_ut_vikt[g] = 0.0
                        if ktot > 0 and kw < ktot:
                            dyna_skala[g] = float(kw) / float(ktot)
                else:
                    for g in g_lista:
                        ny_mal_vikt[g_sels[g]] = 0.0
                        ny_ut_vikt[g] = 0.0
                    sum_fb = np.zeros(n_celler, dtype=np.float64)
                    for b_idx in b_lista:
                        sum_fb += f_tak_per_b_W[b_idx]
                    for c_idx in np.flatnonzero(sum_fb > 0.0).tolist():
                        if eff_slag_f[c_idx] != MARKSLAG_BYGGNAD:
                            _placera_volym_i_nod_eller_hav(int(c_idx), float(sum_fb[c_idx]))
                continue

            # Ändrad eller ny gränsbyggnad (Fall A: terräng ändrad vid gränsbyggnad;
            # Fall C: gränsbyggnad utvidgad in i W; eller ny byggnad vid ring).
            v_bas_W_c = float(sum(float(np.sum(f_tak_per_b_W[b_idx])) for b_idx in b_lista))
            k_W_bas_c = int(sum(int(k_W_b[b_idx]) for b_idx in b_lista))
            k_W_ny_c = int(sum(int(k_W_g[g]) for g in g_lista))
            v_target_c = (
                v_bas_W_c + float(k_W_ny_c - k_W_bas_c) * cell_area * regn_f * kvar_ledn
                if har_f_tak
                else float(k_W_ny_c) * cell_area * regn_f * kvar_ledn
            )
            v_tv_c = float(k_W_ny_c) * cell_area * regn_f * kvar_ledn
            skala_c = (v_target_c / v_tv_c) if (v_tv_c > 0.0 and v_target_c >= 0.0) else 0.0

            for g in g_lista:
                sel_m = g_sels[g]
                mal_c = g_mal_cs[g]
                i_ring = ring_f[mal_c]
                kw = int(k_W_g[g])
                ktot = int(kw + k_ring_g[g])
                vol_g_ny = float(kw) * cell_area * regn_f * kvar_ledn * skala_c

                if vol_g_ny > 0.0:
                    if np.any(i_ring):
                        w_ring = ny_mal_vikt[sel_m][i_ring]
                        for cc, ww in zip(mal_c[i_ring].tolist(), w_ring.tolist(), strict=True):
                            _placera_volym_i_nod_eller_hav(int(cc), vol_g_ny * float(ww))
                    ny_mal_vikt[sel_m] = np.where(i_ring, 0.0, ny_mal_vikt[sel_m] * skala_c)

                    ut_v = float(ny_ut_vikt[g]) * skala_c
                    if ut_v > 0.0:
                        yttre_nid = _yttre_grann_nod(g)
                        if yttre_nid is not None:
                            extra[yttre_nid] = extra.get(yttre_nid, 0.0) + vol_g_ny * float(
                                tv.ut_vikt[g]
                            )
                            ny_ut_vikt[g] = 0.0
                        else:
                            ny_ut_vikt[g] = ut_v
                else:
                    ny_mal_vikt[sel_m] = 0.0
                    ny_ut_vikt[g] = 0.0

                if ktot > 0 and kw < ktot:
                    dyna_skala[g] = float(kw) / float(ktot)

            if v_tv_c == 0.0 and v_target_c > 0.0:
                # Byggnaden ligger helt i ringen men W-målen fick ny terräng / utökning:
                # fördela v_target_c jämnt över g:s W-målceller.
                mal_w_alla = np.concatenate(
                    [g_mal_cs[g][Wf[g_mal_cs[g]]] for g in g_lista]
                )
                if mal_w_alla.size:
                    per_c = v_target_c / float(mal_w_alla.size)
                    for cc in mal_w_alla.tolist():
                        _placera_volym_i_nod_eller_hav(int(cc), per_c)

        # 5. Rena ytterbyggnader utanför bbox vars vatten faller direkt på aktiva celler i W.
        for c_idx in np.flatnonzero(pure_outside_W > 0.0).tolist():
            if eff_slag_f[c_idx] != MARKSLAG_BYGGNAD:
                _placera_volym_i_nod_eller_hav(int(c_idx), float(pure_outside_W[c_idx]))

        # Om extra takvatten från yttre byggnader föll på HAV-celler i W, skicka via `ut_vikt`.
        if hav_tillagg_m3 > 0.0 and kvar_ledn > 0.0 and regn_f > 0.0:
            for g in range(n_g):
                if k_W_g[g] > 0:
                    ny_ut_vikt[g] = float(ny_ut_vikt[g]) + hav_tillagg_m3 / (
                        float(k_W_g[g]) * cell_area * regn_f * kvar_ledn
                    )
                    break

        ny_tv = replace(tv, mal_vikt=ny_mal_vikt, ut_vikt=ny_ut_vikt)
        ny_graf = replace(self.graf, takvatten=ny_tv)
        ny_info = dict(self.info)
        ny_info["takvatten_deduplicerad"] = True
        return replace(
            self,
            graf=ny_graf,
            extra_lov_m3=extra,
            info=ny_info,
            _tv_skala_dynamik=dyna_skala,
        )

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
        ny_tv = graf.takvatten
        if ny_tv is not None and not ny_tv.tom and self._tv_skala_dynamik:
            sk_w = ny_tv.mal_vikt.copy()
            sk_u = ny_tv.ut_vikt.copy()
            for g, faktor in self._tv_skala_dynamik.items():
                sk_w[ny_tv.mal_grupp == g] *= faktor
                sk_u[g] *= faktor
            ny_tv = replace(ny_tv, mal_vikt=sk_w, ut_vikt=sk_u)
        return replace(graf, noder=noder, takvatten=ny_tv)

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
    brytlinjer: Sequence[BrytlinjePost] = (),
    oppningar: Sequence[OppningPost] = (),
    recipient_mask: NDArray[np.bool_] | None = None,
    max_rotter: int = STANDARD_MAX_ROTTER,
    anvand_rust: bool | None = None,
    extra_rotter: tuple[int, ...] = (),
    max_geografi: int | None = None,
    k1_rotter: Sequence[Path] | None = None,
    tillat_okontrollerad_k1: bool = False,
) -> Skarvning:
    """Bygger projektrutans sänkgraf med yttre noder ur förberäkningen.

    `mark_z`, `markslag` och `geo` gäller utsnittet `f.bbox(projekt_rc)` (rutan plus en cell runt
    om) med projektets ändringar. Ringen måste vara identisk med förberäkningen (annars fel).
    Om förberäkningen har `k1_kontrollsummor` körs `kontrollera_k1_rutor` direkt här (annars fel
    om `k1_rotter` saknas och `tillat_okontrollerad_k1` är falskt).
    """
    from sankgraf.hierarki import (
        _applicera_oppningar,
        _berakna_kantbarriarer,
        _bygg_nodkurvor_nedifran_upp,
        slutna_omraden,
    )

    kontrollera_storlek(f, max_geografi)
    k1_info: dict[str, Any] = {}
    if f.meta.get("k1_kontrollsummor"):
        if k1_rotter is None:
            if not tillat_okontrollerad_k1:
                raise UppstromsFel(
                    "Förberäkningen har K1-kontrollsummor: ange `k1_rotter` (eller "
                    "`tillat_okontrollerad_k1=True` för tester) vid skarvning."
                )
        else:
            k1_info = kontrollera_k1_rutor(f, k1_rotter, projekt_rc)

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

    rec_bbox: NDArray[np.bool_] | None = None
    rec_f_bbox = (
        np.asarray(f.recipient[r0:r1, c0:c1], dtype=bool) if f.recipient is not None else None
    )
    if recipient_mask is not None:
        rec_bbox = np.asarray(recipient_mask, dtype=bool)
        if rec_bbox.shape != (h, b):
            raise UppstromsFel(f"recipient_mask har form {rec_bbox.shape}, förväntade {(h, b)}.")
        if rec_f_bbox is not None:
            if not np.array_equal(rec_bbox[ring & aktiv], rec_f_bbox[ring & aF]):
                raise UppstromsFel(
                    "Öppna recipienter runt projektrutan skiljer sig från förberäkningens: "
                    "förberäkningen måste göras om."
                )
        elif bool(np.any(rec_bbox[ring & aktiv])):
            raise UppstromsFel(
                "Projektet har öppna recipienter i ringen runt rutan men förberäkningen saknar "
                "recipient.npy: gör om förberäkningen."
            )
    elif rec_f_bbox is not None:
        rec_bbox = rec_f_bbox

    kb = (
        _berakna_kantbarriarer(eff_z.astype(np.float64).ravel(), aktiv.ravel(), geo, brytlinjer)
        if brytlinjer
        else {}
    )
    nd = f.n
    rot, mott_rot, ut_lov_f = nd["rot"], nd["mott_rot"], nd["ut_lov"]
    n_f = rot.size

    # 1. Rutans egna löv, med ringen (och ev. aktiva öppna recipienter) som utlopp.
    avrinning_utlopp = ring & aktiv
    if rec_bbox is not None:
        avrinning_utlopp = avrinning_utlopp | (rec_bbox & aktiv)
    flow_to, ct_w, n_w = _avrinning(eff_z, aktiv, kb, avrinning_utlopp, anvand_rust)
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
    #    Gränserna mellan delarna och omgivningen räknas ur förberäkningens höjder och brytlinjer.
    gf_h, gf_b = f.form
    ct_alla = np.asarray(f.ct)
    vald_lov = vald_rot[rot] & nd["ar_lov"]
    o0, o1, q0, q1 = 0, gf_h, 0, gf_b
    oh, ob = o1 - o0, q1 - q0
    ct_o = np.asarray(ct_alla, dtype=np.int32)
    z_o = np.asarray(f.z, dtype=np.float32)
    akt_o = np.asarray(f.aktiv, dtype=bool)
    rec_o = (
        np.asarray(f.recipient, dtype=bool)
        if f.recipient is not None
        else np.zeros((oh, ob), dtype=bool)
    )
    ruta_o = np.zeros((oh, ob), dtype=bool)
    ruta_o[pr0 - o0 : pr1 - o0, pc0 - q0 : pc1 - q0] = True
    kand = (
        akt_o
        & ~ruta_o
        & ~rec_o
        & ((ct_o == HAV_NOD_ID) | ((ct_o >= 0) & vald_lov[np.maximum(ct_o, 0)]))
    )
    n_o = oh * ob
    geo_o = GeoTransformInfo(
        bredd=ob,
        hojd=oh,
        x_min=float(f.meta["x_min"]),
        y_max=float(f.meta["y_max"]),
        pixelstorlek_x=f.px,
        pixelstorlek_y=f.px,
        epsg=int(f.meta.get("epsg", 3011)),
        dtype="float32",
    )
    kb_outer: dict[tuple[int, int], float] = (
        _berakna_kantbarriarer(z_o.astype(np.float64).ravel(), akt_o.ravel(), geo_o, f.brytlinjer)
        if f.brytlinjer
        else {}
    )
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
        giltig = akt_o[sa] & akt_o[sb] & ~rec_o[sa]
        lagre = giltig & (z_o[sb] < bast[sa])
        bv = bast[sa]
        bv[lagre] = z_o[sb][lagre]
        nv = fall_till.reshape(oh, ob)[sa]
        nv[lagre] = idx2[sb][lagre]
    del bast
    if kb_outer:
        z_of_64 = z_o.astype(np.float64).ravel()
        akt_of_b = akt_o.ravel()
        rec_of_b = rec_o.ravel()
        ruta_of_b = ruta_o.ravel()
        berorda_o: set[int] = set()
        for u_k, v_k in kb_outer:
            berorda_o.add(u_k)
            berorda_o.add(v_k)
        for u_k in sorted(berorda_o):
            if ruta_of_b[u_k] or not akt_of_b[u_k] or rec_of_b[u_k]:
                continue
            ur, uc = divmod(u_k, ob)
            zu = float(z_of_64[u_k])
            min_z = zu
            mal_k = u_k
            for dr_k, dc_k in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                vr, vc = ur + dr_k, uc + dc_k
                if 0 <= vr < oh and 0 <= vc < ob:
                    v_k = vr * ob + vc
                    if not akt_of_b[v_k]:
                        continue
                    nyckel_k = (u_k, v_k) if u_k < v_k else (v_k, u_k)
                    if nyckel_k in kb_outer and kb_outer[nyckel_k] > zu:
                        continue
                    zv = float(z_of_64[v_k])
                    if zv < min_z:
                        min_z = zv
                        mal_k = v_k
            fall_till[u_k] = mal_k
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
    if kb_outer:
        for (uo, vo), hz_o in kb_outer.items():
            uro, uco = divmod(uo, ob)
            vro, vco = divmod(vo, ob)
            if r0 <= uro < r1 and c0 <= uco < c1 and r0 <= vro < r1 and c0 <= vco < c1:
                ub_r, ub_c = uro - r0, uco - c0
                vb_r, vb_c = vro - r0, vco - c0
                if not W[ub_r, ub_c] and not W[vb_r, vb_c]:
                    k_ram = (
                        (ub_r + 1) * (b + 2) + ub_c + 1,
                        (vb_r + 1) * (b + 2) + vb_c + 1,
                    )
                    if k_ram[0] > k_ram[1]:
                        k_ram = (k_ram[1], k_ram[0])
                    if k_ram not in kb_ram or hz_o > kb_ram[k_ram]:
                        kb_ram[k_ram] = hz_o
    gp = _granspar(ram_ct, ram_akt, ram_z, kb_ram, anvand_rust)
    rec_ram = np.zeros((h + 2, b + 2), dtype=bool)
    if rec_bbox is not None:
        rec_ram[1:-1, 1:-1] = rec_bbox & aktiv
    rec_ram_f = rec_ram.ravel()
    gp_w = np.asarray(gp[0], dtype=np.float64)
    gp_a = np.asarray(gp[1], dtype=np.int64)
    gp_b = np.asarray(gp[2], dtype=np.int64)
    gp_s = np.asarray(gp[3], dtype=np.int64)
    gp_t = np.asarray(gp[4], dtype=np.int64)
    gp_rec = ((gp_a == HAV_NOD_ID) | (gp_b == HAV_NOD_ID)) & (
        rec_ram_f[gp_s] | rec_ram_f[gp_t]
    )
    w_a = [gp_w]
    a_a = [gp_a]
    b_a = [gp_b]
    m_a = [np.full(gp_w.size, -1, dtype=np.int64)]
    r_a = [gp_rec]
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
    rec_of = rec_o.ravel()
    for dr, dc in ((1, 0), (0, 1)):
        ua = idx2[: oh - dr, : ob - dc].ravel()
        va = idx2[dr:, dc:].ravel()
        m_ = akt_of[ua] & akt_of[va] & ~(ib_f[ua] & ib_f[va]) & ~ruta_f[ua] & ~ruta_f[va]
        m_ &= (del_o[ua] >= 0) | (del_o[va] >= 0)
        ua, va = ua[m_], va[m_]
        w_e = np.maximum(z_o.ravel()[ua], z_o.ravel()[va]).astype(np.float64)
        if kb_outer:
            for idx_e, (uu, vv) in enumerate(zip(ua.tolist(), va.tolist(), strict=True)):
                key_e = (uu, vv) if uu < vv else (vv, uu)
                hz_e = kb_outer.get(key_e)
                if hz_e is not None and hz_e > w_e[idx_e]:
                    w_e[idx_e] = hz_e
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
        rec_e = ((ka == HAV_NOD_ID) & rec_of[ua]) | ((kb2 == HAV_NOD_ID) & rec_of[va])
        r_a.append(rec_e[olika])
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
    r_a.append(np.zeros(kc.size, dtype=bool))
    par_w = np.concatenate(w_a)
    par_m = np.concatenate(m_a)
    par_r = np.concatenate(r_a)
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
    ut_till_rec: dict[int, bool] = {}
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
            if kind == HAV_NOD_ID and bool(par_r[k]):
                ut_till_rec[nid] = True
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
    hav_till_rec = (aktiv & rec_bbox) if rec_bbox is not None else None
    graf = SankGraf(
        noder=noder, cell_till_nod=ct2, flodesvagar=[], geo=geo, filtrerad=False,
        persistens_faktor=None, mark_z=eff_z, markslag=np.asarray(eff_slag, dtype=np.uint8),
        ut_lov_id=ut_lov, overfall_celler={},
        recipient_mask=rec_bbox, hav_till_recipient_mask=hav_till_rec,
        ut_till_recipient=ut_till_rec,
    )  # fmt: skip
    info: dict[str, Any] = {
        "yttre_rotsankor": len(valda), "virtuella_lov": virtuella, "rutans_lov": int(n_w),
        "yttre_lovdelar": int(n_bit),
        "celler_yttre_lov": int(celler_v.size), "nedstroms_utlopp": int(nedstroms.sum()),
        "regn_pa_yttre_lov_m3": round(float(vol_v.sum()), 1),
        "overfall_fran_sankor_langre_bort_m3": round(inflode_m3, 1),
        "ej_placerat_m3": round(ej_placerat, 1),
        **k1_info,
    }  # fmt: skip
    regn_f = float(f.meta["regn_m"])
    f_tak_area: NDArray[np.float64] | None = None
    if f.tak_per_cell is not None and regn_f > 0.0:
        f_tak_area = np.asarray(f.tak_per_cell[r0:r1, c0:c1], dtype=np.float64) / regn_f
    tak_bas_bbox = (~aF) & np.isfinite(zF)
    return Skarvning(
        graf=graf, rc=rc, W=W, extra_lov_m3=extra, stangda=stangda, info=info,
        _tak_bas_bbox=tak_bas_bbox,
        _z_bas_bbox=np.asarray(zF, dtype=np.float32),
        _f_tak_bbox_area_m2=f_tak_area,
        _har_ut_kant=(pr0 == 0, pr1 == gf_h, pc0 == 0, pc1 == gf_b),
    )


def skarva_med_utokning(
    f: Forberakning,
    projekt_rc: tuple[int, int, int, int],
    mark_z: NDArray[np.float32],
    markslag: NDArray[np.uint8],
    geo: GeoTransformInfo,
    regn_m: float,
    *,
    brytlinjer: Sequence[BrytlinjePost] = (),
    oppningar: Sequence[OppningPost] = (),
    recipient_mask: NDArray[np.bool_] | None = None,
    max_varv: int = 3,
    anvand_rust: bool | None = None,
    k1_rotter: Sequence[Path] | None = None,
    tillat_okontrollerad_k1: bool = False,
) -> Skarvning:
    """`skarva`, och om vatten stannar bakom en stängd kant (vattnet når en yttre sänka som inte
    var inkopplad) kopplas den sänkan in och allt görs om, högst `max_varv` gånger. Det som
    återstår efter det står kvar som stängd kant med varning (konservativt).

    Valet görs med statisk fyllning utan takvatten (takvattnet läggs på efteråt av lösaren)."""
    from sankgraf.fyllning import statisk_fyllning

    extra: set[int] = set()
    sk = skarva(
        f, projekt_rc, mark_z, markslag, geo, brytlinjer=brytlinjer, oppningar=oppningar,
        recipient_mask=recipient_mask, anvand_rust=anvand_rust,
        k1_rotter=k1_rotter, tillat_okontrollerad_k1=tillat_okontrollerad_k1,
    )  # fmt: skip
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
            recipient_mask=recipient_mask, anvand_rust=anvand_rust,
            extra_rotter=tuple(sorted(extra)),
            k1_rotter=k1_rotter, tillat_okontrollerad_k1=tillat_okontrollerad_k1,
        )  # fmt: skip
        sk.info["utokningsvarv"] = varv + 1
    sk.info["inkopplade_vid_behov"] = sorted(extra)
    return sk


def kontrollera_k1_rutor(
    f: Forberakning, k1_rotter: Sequence[Path], projekt_rc: tuple[int, int, int, int]
) -> dict[str, Any]:
    """Jämför förberäkningens K1-rutor med rutorna i projektets underlag.

    Regel (K52): varje K1-ruta som förberäkningen byggdes av måste finnas i någon av `k1_rotter`
    och ha samma SHA-256 för `mark.tif` samt alla närvarande av `markslag.tif`, `brytlinjer.gpkg`,
    `oppningar.gpkg` och `recipient.tif`, utom rutor som överlappar projektrutan (där får förslaget
    ändra marken; de jämförs utanför projektrutan i ringen, se `skarva`). Saknade rutor eller
    avvikelser ger fel.
    """
    from gemensamt.hash import sha256_fil
    from testsvit.k1_io import las_geotiff

    summor: dict[str, Any] = dict(f.meta.get("k1_kontrollsummor") or {})
    if not summor:
        raise UppstromsFel(
            "Förberäkningen saknar kontrollsummor för K1-rutorna; den kan inte kontrolleras mot "
            "projektets underlag och måste göras om."
        )
    x0, y0, x1, y1 = f.xy(*projekt_rc)
    avvikande, saknade, overlappande = [], [], 0
    for ruta_id, post in sorted(summor.items()):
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
        if isinstance(post, Mapping):
            nu_filer = {
                fil: sha256_fil(mapp / fil)
                for fil in K1_KONTROLLFILER
                if (mapp / fil).is_file()
            }
            forv = {str(k): str(v) for k, v in post.items()}
            if (
                "mark.tif" not in forv
                or any(nu_filer.get(k) != v for k, v in forv.items())
                or any(k not in forv for k in nu_filer)
            ):
                avvikande.append(ruta_id)
        else:
            if sha256_fil(mapp / "mark.tif") != str(post):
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


def uppstroms_forberakning_kraver_arbetare(
    antal_celler: int, *, max_celler: int | None = None
) -> bool:
    """True om cellantalet överstiger basserverns gräns (`STANDARD_MAX_GEOGRAFI_CELLER`)."""
    grans = max_geografi_celler() if max_celler is None else int(max_celler)
    return int(antal_celler) > grans


def skapa_uppstroms_arbetarnyttolast(
    *,
    geografi_id: str,
    geografi_version: str,
    regn_m: float,
    takvatten: bool,
    indata_nyckel: str,
    resultat_nyckel: str,
    dataklass: str = "oppet",
    takvatten_andel_ledning: float = 0.0,
) -> dict[str, Any]:
    """Bygger nyttolasten för `JobbKo` (`typ='batch'`, `uppdrag='uppstroms_forberakning'`)."""
    return {
        "uppdrag": "uppstroms_forberakning",
        "dataklass": str(dataklass),
        "geografi_id": str(geografi_id),
        "geografi_version": str(geografi_version),
        "regn_m": float(regn_m),
        "takvatten": bool(takvatten),
        "takvatten_andel_ledning": float(takvatten_andel_ledning),
        "indata_nyckel": str(indata_nyckel),
        "resultat_nyckel": str(resultat_nyckel),
    }


def _skatta_k1_mapp_celler(k1_rot: Path) -> int:
    """Beräknar sammanslagna rutnätets cellantal utan att ladda alla raster i minne."""
    from testsvit.k1_io import las_geotiff

    geos: list[GeoTransformInfo] = []
    for child in sorted(k1_rot.iterdir()):
        mark = child / "mark.tif"
        if child.is_dir() and mark.is_file():
            _, g = las_geotiff(mark)
            geos.append(g)
    if not geos:
        raise UppstromsFel(f"Hittade inga K1-rutor (mark.tif) under {k1_rot}.")
    px = float(geos[0].pixelstorlek_x)
    py = float(geos[0].pixelstorlek_y)
    x_min = min(float(g.x_min) for g in geos)
    x_max = max(float(g.x_max) for g in geos)
    y_min = min(float(g.y_min) for g in geos)
    y_max = max(float(g.y_max) for g in geos)
    bredd = max(1, int(round((x_max - x_min) / px)))
    hojd = max(1, int(round((y_max - y_min) / py)))
    return hojd * bredd


def forbered_geografi_eller_koa(
    k1_rot: str | Path,
    utmapp: str | Path,
    *,
    regn_m: float,
    takvatten: bool = True,
    takvatten_andel_ledning: float = 0.0,
    anvand_rust: bool | None = None,
    jobbko: Any | None = None,
    lagring: Any | None = None,
    arbetare_aktiv: bool | None = None,
    org_id: str = "system",
    konto_id: str = "system",
    geografi_id: str | None = None,
    geografi_version: str = "v1",
    dataklass: str = "oppet",
    indata_nyckel: str | None = None,
    resultat_nyckel: str | None = None,
    uppskattad_kostnad_sek: float = 0.0,
    max_celler: int | None = None,
    antal_celler_overstyr: int | None = None,
) -> dict[str, Any]:
    """Kör K52-förberäkning lokalt eller köar till `JobbKo` när arbetaren är aktiv.

    Över `STANDARD_MAX_GEOGRAFI_CELLER` (`12_000_000`):
    - Om `arbetare_aktiv` (`FLODEN_ARBETARE_AKTIV=1`) och `jobbko` är angivet samt
      `dataklass == 'oppet'`: laddar upp K1-bunten om `lagring` anges och köar jobbet
      (`typ='batch'`, `uppdrag='uppstroms_forberakning'`).
    - Annars höjs `UppstromsFel` med tydlig svensk förklaring (aldrig tyst utlämning).
    """
    k1_path = Path(k1_rot)
    ut_path = Path(utmapp)
    grans = max_geografi_celler() if max_celler is None else int(max_celler)
    antal_celler = (
        int(antal_celler_overstyr)
        if antal_celler_overstyr is not None
        else _skatta_k1_mapp_celler(k1_path)
    )
    if uppstroms_forberakning_kraver_arbetare(antal_celler, max_celler=grans):
        akt = (
            os.environ.get("FLODEN_ARBETARE_AKTIV", "0").strip() == "1"
            if arbetare_aktiv is None
            else bool(arbetare_aktiv)
        )
        mb = _BAS_MB + _MB_PER_CELL * antal_celler
        if not akt or jobbko is None:
            raise UppstromsFel(
                f"Geografin har {antal_celler} celler (gräns {grans}, uppskattat minne "
                f"ca {mb:.0f} MB) och kan inte förberäknas på basservern. Aktivera "
                "beräkningsarbetaren (`FLODEN_ARBETARE_AKTIV=1` med `JobbKo`) för öppna "
                "geografier."
            )
        if str(dataklass) != "oppet":
            raise UppstromsFel(
                "Geografin är för stor för basservern och kan inte skickas till externa "
                f"beräkningsarbetare eftersom dataklassen är {dataklass!r} (kräver 'oppet')."
            )
        gid = geografi_id or k1_path.parent.name or "geografi"
        in_nyckel = indata_nyckel or f"geografier/{gid}/{geografi_version}/k1.tar.gz"
        ut_nyckel = resultat_nyckel or f"geografier/{gid}/{geografi_version}/uppstroms.tar.gz"
        nyttolast = skapa_uppstroms_arbetarnyttolast(
            geografi_id=gid,
            geografi_version=geografi_version,
            regn_m=regn_m,
            takvatten=takvatten,
            takvatten_andel_ledning=takvatten_andel_ledning,
            indata_nyckel=in_nyckel,
            resultat_nyckel=ut_nyckel,
            dataklass=dataklass,
        )
        if anvand_rust is not None:
            nyttolast["anvand_rust"] = bool(anvand_rust)
        if lagring is not None:
            import tempfile

            from drift.arbetare import skapa_deterministisk_tar_gz

            with tempfile.TemporaryDirectory(prefix="floden_upp_k1_") as tmp_str:
                arkiv = Path(tmp_str) / "k1.tar.gz"
                in_sha, in_bytes = skapa_deterministisk_tar_gz(k1_path, arkiv)
                lagring.ladda_upp_fil(arkiv, in_nyckel)
                nyttolast["indata_sha256"] = in_sha
                nyttolast["indata_storlek_byte"] = in_bytes
        post = jobbko.lagg_till(
            org_id=org_id,
            konto_id=konto_id,
            projekt_id=gid,
            typ="batch",
            nyttolast=nyttolast,
            uppskattad_kostnad_sek=uppskattad_kostnad_sek,
        )
        return {
            "status": "ko",
            "jobb_id": post.jobb_id,
            "nyttolast": nyttolast,
            "antal_celler": antal_celler,
        }

    from sankgraf.fyllning import statisk_fyllning
    from sankgraf.hierarki import bygg_sankgraf, sammanfoga_rutor
    from sankgraf.takvatten import TakPolygon, bygg_takvatten, las_takpolygoner
    from sankgraf.typer import las_brytlinjer_fran_gpkg, las_oppningar_fran_gpkg
    from testsvit.k1_io import las_geotiff

    rutor_z_osak_slag: list[
        tuple[GeoTransformInfo, NDArray[np.float32], NDArray[np.float32], NDArray[np.uint8]]
    ] = []
    rec_lista: list[NDArray[np.bool_] | None] = []
    har_recipient = False
    bryt_alla: list[BrytlinjePost] = []
    opp_alla: list[OppningPost] = []
    tak_alla: list[TakPolygon] = []
    sedda_bryt: set[Any] = set()
    sedda_opp: set[Any] = set()
    sedda_tak: set[str] = set()
    ruta_ider: list[str] = []
    for child in sorted(k1_path.iterdir()):
        if not child.is_dir() or not (child / "mark.tif").is_file():
            continue
        ruta_ider.append(child.name)
        mz, g = las_geotiff(child / "mark.tif")
        osak_f = child / "osakerhet.tif"
        osak = las_geotiff(osak_f)[0] if osak_f.is_file() else np.zeros_like(mz)
        slag_f = child / "markslag.tif"
        slag = (
            np.asarray(las_geotiff(slag_f)[0], dtype=np.uint8)
            if slag_f.is_file()
            else np.ones(mz.shape, dtype=np.uint8)
        )
        rutor_z_osak_slag.append(
            (g, np.asarray(mz, dtype=np.float32), np.asarray(osak, dtype=np.float32), slag)
        )
        rec_f = child / "recipient.tif"
        if rec_f.is_file():
            rr, _ = las_geotiff(rec_f)
            rec_lista.append(np.asarray((rr > 0) & (rr != 255), dtype=bool))
            har_recipient = True
        else:
            rec_lista.append(None)
        if (child / "brytlinjer.gpkg").is_file():
            for b in las_brytlinjer_fran_gpkg(child / "brytlinjer.gpkg"):
                nyckel_b = (
                    b.typ,
                    b.hojd_m,
                    tuple(b.koordinater),
                    b.z_kron_rh2000,
                    b.z_botten_rh2000,
                    b.tvarfall,
                )
                if nyckel_b not in sedda_bryt:
                    sedda_bryt.add(nyckel_b)
                    bryt_alla.append(b)
        if (child / "oppningar.gpkg").is_file():
            for o in las_oppningar_fran_gpkg(child / "oppningar.gpkg"):
                nyckel_o = (o.typ, o.bredd_m, o.botten_rh2000, tuple(o.koordinater))
                if nyckel_o not in sedda_opp:
                    sedda_opp.add(nyckel_o)
                    opp_alla.append(o)
        if takvatten and (child / "byggnader.gpkg").is_file():
            for tp in las_takpolygoner(child / "byggnader.gpkg"):
                if tp.byggnad_id not in sedda_tak:
                    sedda_tak.add(tp.byggnad_id)
                    tak_alla.append(tp)

    ov_varden: list[float] = []
    for rid in ruta_ider:
        rec_json = k1_path / rid / "recept.json"
        if rec_json.is_file():
            try:
                d_rec = json.loads(rec_json.read_text(encoding="utf-8"))
                if isinstance(d_rec, Mapping) and "overlapp_m" in d_rec:
                    ov_varden.append(float(d_rec["overlapp_m"]))
            except (OSError, ValueError, TypeError):
                pass
    if len(rutor_z_osak_slag) == 1:
        mos_geo, mos_z, mos_osak, mos_slag = rutor_z_osak_slag[0]
        mos_rec: NDArray[np.bool_] | None = rec_lista[0] if har_recipient else None
    else:
        ov_m = ov_varden[0] if ov_varden and all(x == ov_varden[0] for x in ov_varden) else 25.0
        mos_geo, mos_z, mos_osak, mos_slag = sammanfoga_rutor(
            rutor_z_osak_slag, overlapp_m=ov_m
        )
        mos_rec = None
        if har_recipient:
            rec_data = [
                (
                    g,
                    np.zeros_like(mz, dtype=np.float32),
                    np.zeros_like(oz, dtype=np.float32),
                    (
                        rm.astype(np.uint8)
                        if rm is not None
                        else np.zeros(mz.shape, dtype=np.uint8)
                    ),
                )
                for (g, mz, oz, _), rm in zip(rutor_z_osak_slag, rec_lista, strict=True)
            ]
            _, _, _, mos_rec_u8 = sammanfoga_rutor(rec_data, overlapp_m=ov_m)
            mos_rec = np.asarray(mos_rec_u8 > 0, dtype=bool)

    graf = bygg_sankgraf(
        mos_z,
        mos_osak,
        mos_slag,
        mos_geo,
        brytlinjer=bryt_alla,
        oppningar=opp_alla,
        recipient_mask=mos_rec,
        anvand_rust=anvand_rust,
    )
    if takvatten:
        oppning_mask = np.asarray(
            (mos_slag == MARKSLAG_BYGGNAD) & (graf.markslag != MARKSLAG_BYGGNAD),
            dtype=np.bool_,
        )
        tv = bygg_takvatten(
            graf.mark_z,
            graf.markslag,
            graf.geo,
            byggnader=tak_alla,
            andel_ledning=takvatten_andel_ledning,
            oppning_mask=oppning_mask if np.any(oppning_mask) else None,
        )
        graf = replace(graf, takvatten=tv)
    res = statisk_fyllning(graf, float(regn_m))
    summor = k1_kontrollsummor_for_mapp(k1_path, ruta_ider)
    meta = forbered(
        graf,
        res.nod_niva_rh2000,
        float(regn_m),
        ut_path,
        lagrat_m3=res.lagrat_m3,
        brytlinjer=bryt_alla,
        recipient_mask=mos_rec,
        k1_kontrollsummor=summor,
        anvand_rust=anvand_rust,
    )
    return {"status": "klar", "mapp": str(ut_path), "meta": meta, "antal_celler": antal_celler}


def installera_uppstroms_resultat(
    *,
    mal_mapp: str | Path,
    resultat_arkiv: str | Path | None = None,
    resultat_nyckel: str | None = None,
    lagring: Any | None = None,
    forvantad_sha256: str | None = None,
    manifest_fil: str | Path | None = None,
    geomapp: str | Path | None = None,
    geografi_id: str | None = None,
    geografi_version: str | None = None,
) -> dict[str, Any]:
    """Hämtar och packar upp K52-resultatbunt säkert och uppdaterar ev. K46-manifestet."""
    import secrets
    import shutil
    import tempfile

    from drift.arbetare import packa_upp_tar_gz_sakert
    from gemensamt.hash import sha256_fil

    mal_path = Path(mal_mapp).resolve()
    with tempfile.TemporaryDirectory(prefix="floden_upp_inst_") as tmp_str:
        tmp_rot = Path(tmp_str)
        if resultat_arkiv is not None:
            arkiv = Path(resultat_arkiv)
        else:
            if not resultat_nyckel or lagring is None:
                raise UppstromsFel(
                    "installera_uppstroms_resultat kräver `resultat_arkiv` eller "
                    "`resultat_nyckel` + `lagring`."
                )
            arkiv = tmp_rot / "uppstroms.tar.gz"
            lagring.ladda_ner_fil(str(resultat_nyckel), arkiv)

        staging = tmp_rot / "staging"
        packa_upp_tar_gz_sakert(arkiv, staging, forvantad_sha256=forvantad_sha256)

        kalla: Path | None = None
        for kand in (staging, staging / "uppstroms", staging / "resultat"):
            if (kand / "meta.json").is_file():
                kalla = kand
                break
        if kalla is None:
            raise UppstromsFel("Resultatbunten saknar K52-filen meta.json.")

        forb = Forberakning.las(kalla)
        mal_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_mal = mal_path.parent / f".{mal_path.name}.tmp_{secrets.token_hex(4)}"
        if tmp_mal.exists():
            shutil.rmtree(tmp_mal)
        shutil.copytree(kalla, tmp_mal)
        gammal = mal_path.parent / f".{mal_path.name}.old_{secrets.token_hex(4)}"
        if mal_path.exists():
            os.replace(mal_path, gammal)
        try:
            os.replace(tmp_mal, mal_path)
        except BaseException:
            if gammal.exists() and not mal_path.exists():
                os.replace(gammal, mal_path)
            shutil.rmtree(tmp_mal, ignore_errors=True)
            raise
        if gammal.exists():
            shutil.rmtree(gammal, ignore_errors=True)

    meta_sha = sha256_fil(mal_path / "meta.json")
    eff_manifest: Path | None = Path(manifest_fil) if manifest_fil is not None else None
    if eff_manifest is None and geomapp is not None and geografi_id and geografi_version:
        from geografi.modell import versionsmapp

        eff_manifest = versionsmapp(Path(geomapp), geografi_id, geografi_version) / "manifest.json"

    if eff_manifest is not None:
        if not eff_manifest.is_file():
            raise UppstromsFel(f"K46-manifest saknas för uppdatering: {eff_manifest}")
        m_data = json.loads(eff_manifest.read_text(encoding="utf-8"))
        forb_dict = dict(m_data.get("forberakningar") or {})
        ver_rot = eff_manifest.resolve().parent
        mapp_varde = (
            mal_path.relative_to(ver_rot).as_posix()
            if mal_path.is_relative_to(ver_rot)
            else str(mal_path)
        )
        forb_dict["uppstroms"] = {
            "kontrakt": FORMAT,
            "mapp": mapp_varde,
            "regn_m": float(forb.meta["regn_m"]),
            "px": float(forb.px),
            "takvatten": bool(forb.meta.get("takvatten", False)),
            "sha256_meta": meta_sha,
        }
        m_data["forberakningar"] = forb_dict
        eff_manifest.write_text(
            json.dumps(m_data, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    return {
        "mapp": str(mal_path),
        "meta": forb.meta,
        "sha256_meta": meta_sha,
        "manifest": str(eff_manifest) if eff_manifest is not None else None,
    }
