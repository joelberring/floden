# ruff: noqa: E501
"""Belägg ur Flodens körningar: en enda källa för rapportens tal (R1).

Rapporten räknar ingenting. Ett belägg hämtas med en **adress** ur samma fasad som MCP-servern och
webben använder (`floden_mcp.karna_api.FlodenTjanst`):

| Adress | Källa | Exempel |
| --- | --- | --- |
| `jamforelse.<namn>.<mått>` | `FlodenTjanst.jamfor` = `FragaTjanst.marksiffror` (mark; takmasken som webben) | `jamforelse.skyfall_max_djup_efter_minus_fore.yta_okning_m2` |
| `matvarde.<analys>.<scenario>[.<ruta>].<namn>` | jobbets K0-manifest via `resultat_sammanfattning` | `matvarde.skyfall.efter.lagrat_m3` |
| `omrade.<mottagare>.<lager_id>.<statistik>` | `FlodenTjanst.resultat_varde` med rapportens polygon (tak uteslutna) | `omrade.garden.skyfall.efter.max_djup.max` |

Mått i jämförelser: `max_okning`, `max_minskning`, `yta_okning_m2`, `yta_minskning_m2`.
Statistik i område: `min`, `medel`, `median`, `max`, `yta_okning_m2`, `yta_minskning_m2`.

Ett mått får bara användas om dess storhet, tidsdefinition och statistik är kända
(`MATTKATALOG`). Annars vägras belägget: ett maxdjup ska inte kunna läsas som en vattennivå.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Protocol

import numpy as np
from numpy.typing import NDArray

from floden_mcp.belagg import enhet_for
from floden_mcp.karna_api import FlodenFel, FlodenTjanst
from floden_mcp.korlogg import hash_av
from gemensamt.hash import sha256_fil
from rapport.pastaende import Belagg, PastaendeFel
from testsvit.k1_io import GeoTransformInfo

_LOGG = logging.getLogger(__name__)


class BelaggFel(PastaendeFel):
    """Belägget kan inte hämtas ur någon körning."""


@dataclass(frozen=True)
class Matt:
    """Vad ett mått är: storhet, tidsdefinition, statistik och upplösning (för precisionen)."""

    storhet: str
    tidsdefinition: str
    statistik: str
    upplosning: float | None = None
    """None = cellens yta (ytmått) eller ur lagret."""
    enhet: str | None = None
    """None = härleds ur måttnamnet via `enhet_for`."""


_STATISK_TID = "läget vid regnets slut (statisk fyllning, inget förlopp)"
_DYNAMIK_TID = "högsta värde per cell under hela händelsen"
_REGN = "regnets parameter (indata, ingen statistik)"
REGN_PARAMETRAR: Final[frozenset[str]] = frozenset(
    {"regn_mm", "varaktighet_min", "aterkomsttid_ar", "klimatfaktor"}
)

VATTEN_MATVARDEN: Final[dict[str, Matt]] = {
    "max_djup_m": Matt(
        "största vattendjup över markytan",
        "",
        "största värde bland beräkningsområdets celler",
        0.001,
    ),
    "lagrat_m3": Matt("stående vattenvolym i sänkor", "", "summa över beräkningsområdet", 1.0),
    "ut_m3": Matt(
        "volym som rinner ut över beräkningsområdets kant",
        "summa under regnet",
        "summa över beräkningsområdets kant",
        1.0,
    ),
    "regn_mm": Matt("regnmängd", "under regnets varaktighet", _REGN, 0.1),
    "aterkomsttid_ar": Matt("regnets återkomsttid", "", _REGN, 1.0),
    "varaktighet_min": Matt("regnets varaktighet", "", _REGN, 1.0),
    "klimatfaktor": Matt("klimatfaktor på hela regnkurvan", "", _REGN, 0.01),
    "avtappning_mm_h": Matt(
        "avtappning till ledningsnätet", "under regnet", "parameter, lika i hela området", 0.1
    ),
    "takvatten_andel_ledning": Matt(
        "andel av takvattnet som går till ledningsnätet", "", "parameter", 0.01
    ),
    "volymfel_rel": Matt(
        "volymbalansens relativa fel (regn mot lagrat, utflöde och förluster)",
        "hela körningen",
        "en siffra per körning",
        1e-16,
    ),
    "takvatten_takyta_m2": Matt(
        "takyta vars regn leds till marken", "", "summa över byggnaderna", 1.0
    ),
    "yta_over_0_1m_m2": Matt(
        "markyta med minst 0,10 m vattendjup (märkbart vatten)",
        "",
        "summa över markceller med djup ≥ 0,10 m (tak undantagna)",
        None,
        enhet="m²",
    ),
    "yta_over_0_2m_m2": Matt(
        "markyta med minst 0,20 m vattendjup (framkomlighetsgräns räddningstjänst)",
        "",
        "summa över markceller med djup ≥ 0,20 m (tak undantagna)",
        None,
        enhet="m²",
    ),
    "yta_over_0_3m_m2": Matt(
        "markyta med minst 0,30 m vattendjup (risk för byggnadsskada)",
        "",
        "summa över markceller med djup ≥ 0,30 m (tak undantagna)",
        None,
        enhet="m²",
    ),
}

SKYFALL_TROSKEL_M: Final[dict[str, float]] = {
    "yta_over_0_1m_m2": 0.10,
    "yta_over_0_2m_m2": 0.20,
    "yta_over_0_3m_m2": 0.30,
}
SCHAKT_MARKHOJD_GRANS_M: Final[float] = -1.0
"""Markhöjd i RH 2000 under vilken vattendjup på land flaggas som möjligt byggschakt eller höjdmodellartefakt."""


@dataclass(frozen=True)
class SkyfallsTroskelytor:
    """Deterministiska skyfallsmått per scenario ur takmaskat ``max_djup.tif``."""

    scenario: str
    max_djup_m: float
    yta_over_0_1m_m2: float
    yta_over_0_2m_m2: float
    yta_over_0_3m_m2: float
    cellstorlek_m: float
    fil: str
    fil_sha256: str | None


@dataclass(frozen=True)
class SchaktArtefakt:
    """Deterministisk flagga när vattendjup ligger på mark under −1,0 m RH 2000 (möjligt schakt/artefakt)."""

    antal_celler: int
    yta_m2: float
    min_markhojd_rh2000_m: float
    max_djup_m: float
    e_m: float
    n_m: float


@dataclass(frozen=True)
class TroskelMatning:
    """Deterministiskt beläggsunderlag för vald skyfallströskel (`skyfall_troskel_m`) i ett område."""

    troskel_m: float
    yta_m2: float
    antal_celler: int
    antal_byggnader: int
    byggnad_ids: tuple[str, ...]
    cellstorlek_m: float
    fil: str
    fil_sha256: str | None
    antal_giltiga_markceller: int | None = None
    antal_saknar_hojd_celler: int = 0


@dataclass(frozen=True)
class Lagpunkt:
    """Deterministiskt detekterad lågpunkt (lokalt maximum i ``max_djup.tif``)."""

    id: str
    e_m: float
    n_m: float
    djup_m: float
    rad: int
    kol: int
    markhojd_rh2000_m: float | None = None
    vattenniva_rh2000_m: float | None = None


def berakna_skyfallstrosklar(
    djup: NDArray[np.floating[Any]],
    cellstorlek_m: float,
    *,
    tak_mask: NDArray[np.bool_] | NDArray[np.integer[Any]] | None = None,
    vatten_mask: NDArray[np.bool_] | NDArray[np.integer[Any]] | None = None,
    projekt_mask: NDArray[np.bool_] | NDArray[np.integer[Any]] | None = None,
) -> dict[str, float]:
    """Beräknar deterministiska markytor (m²) med djup ≥ 0,10, 0,20 och 0,30 m (tak och vatten undantagna)."""
    arr = np.asarray(djup, dtype=np.float64)
    if arr.ndim != 2:
        raise ValueError(f"djup måste vara 2D, fick {arr.ndim}D.")
    if not (cellstorlek_m > 0.0 and math.isfinite(cellstorlek_m)):
        raise ValueError("cellstorlek_m måste vara ett positivt ändligt tal.")
    giltig = np.isfinite(arr)
    if tak_mask is not None:
        tmask = np.asarray(tak_mask, dtype=bool)
        if tmask.shape != arr.shape:
            raise ValueError(f"tak_mask har form {tmask.shape}, väntade {arr.shape}.")
        giltig &= ~tmask
    if vatten_mask is not None:
        vmask = np.asarray(vatten_mask, dtype=bool)
        if vmask.shape != arr.shape:
            raise ValueError(f"vatten_mask har form {vmask.shape}, väntade {arr.shape}.")
        giltig &= ~vmask
    if projekt_mask is not None:
        pmask = np.asarray(projekt_mask, dtype=bool)
        if pmask.shape != arr.shape:
            raise ValueError(f"projekt_mask har form {pmask.shape}, väntade {arr.shape}.")
        giltig &= pmask
    cell_m2 = float(cellstorlek_m) ** 2
    ut: dict[str, float] = {}
    for nyckel, grans_m in SKYFALL_TROSKEL_M.items():
        ut[nyckel] = float(np.count_nonzero(giltig & (arr >= grans_m))) * cell_m2
    ut["max_djup_m"] = float(np.max(arr[giltig])) if bool(np.any(giltig)) else 0.0
    return ut


def berakna_troskelyta(
    djup: NDArray[np.floating[Any]],
    cellstorlek_m: float,
    troskel_m: float,
    *,
    tak_mask: NDArray[np.bool_] | NDArray[np.integer[Any]] | None = None,
    vatten_mask: NDArray[np.bool_] | NDArray[np.integer[Any]] | None = None,
    projekt_mask: NDArray[np.bool_] | NDArray[np.integer[Any]] | None = None,
) -> tuple[float, int]:
    """Deterministisk markyta (m²) och cellantal med djup ≥ ``troskel_m`` (tak och vatten undantagna)."""
    arr = np.asarray(djup, dtype=np.float64)
    if arr.ndim != 2:
        raise ValueError(f"djup måste vara 2D, fick {arr.ndim}D.")
    if not (cellstorlek_m > 0.0 and math.isfinite(cellstorlek_m)):
        raise ValueError("cellstorlek_m måste vara ett positivt ändligt tal.")
    if not (troskel_m >= 0.0 and math.isfinite(troskel_m)):
        raise ValueError("troskel_m måste vara ett icke-negativt ändligt tal.")
    giltig = np.isfinite(arr)
    if tak_mask is not None:
        tmask = np.asarray(tak_mask, dtype=bool)
        if tmask.shape != arr.shape:
            raise ValueError(f"tak_mask har form {tmask.shape}, väntade {arr.shape}.")
        giltig &= ~tmask
    if vatten_mask is not None:
        vmask = np.asarray(vatten_mask, dtype=bool)
        if vmask.shape != arr.shape:
            raise ValueError(f"vatten_mask har form {vmask.shape}, väntade {arr.shape}.")
        giltig &= ~vmask
    if projekt_mask is not None:
        pmask = np.asarray(projekt_mask, dtype=bool)
        if pmask.shape != arr.shape:
            raise ValueError(f"projekt_mask har form {pmask.shape}, väntade {arr.shape}.")
        giltig &= pmask
    antal = int(np.count_nonzero(giltig & (arr >= float(troskel_m))))
    return float(antal) * (float(cellstorlek_m) ** 2), antal


def berakna_berorda_byggnader(
    djup: NDArray[np.floating[Any]],
    geo: GeoTransformInfo,
    troskel_m: float,
    byggnader_3011: Sequence[Mapping[str, Any]] | None,
    *,
    tak_mask: NDArray[np.bool_] | NDArray[np.integer[Any]] | None = None,
    vatten_mask: NDArray[np.bool_] | NDArray[np.integer[Any]] | None = None,
    projekt_mask: NDArray[np.bool_] | NDArray[np.integer[Any]] | None = None,
    projekt_polygon: Sequence[Sequence[float]] | None = None,
    avstand_m: float = 1.0,
) -> tuple[int, tuple[str, ...]]:
    """Antal byggnader (inom projektområdet om angivet) med vatten `≥ troskel_m` inom ``avstand_m``."""
    from shapely import contains_xy
    from shapely.geometry import Polygon

    if not byggnader_3011:
        return 0, ()
    arr = np.asarray(djup, dtype=np.float64)
    if arr.ndim != 2 or arr.size == 0:
        return 0, ()
    hojd, bredd = arr.shape
    giltig = np.isfinite(arr) & (arr >= float(troskel_m))
    if tak_mask is not None:
        giltig &= ~np.asarray(tak_mask, dtype=bool)
    if vatten_mask is not None:
        vmask = np.asarray(vatten_mask, dtype=bool)
        if vmask.shape != arr.shape:
            raise ValueError(f"vatten_mask har form {vmask.shape}, väntade {arr.shape}.")
        giltig &= ~vmask
    if projekt_mask is not None:
        giltig &= np.asarray(projekt_mask, dtype=bool)
    if not bool(np.any(giltig)):
        return 0, ()

    proj_poly: Polygon | None = None
    if projekt_polygon is not None and len(projekt_polygon) >= 3:
        cand = Polygon([(float(p[0]), float(p[1])) for p in projekt_polygon])
        if cand.is_valid and not cand.is_empty:
            proj_poly = cand

    ox = float(geo.x_min)
    oy = float(geo.y_max)
    px = float(geo.pixelstorlek_x)
    py = float(geo.pixelstorlek_y)
    avst = max(0.0, float(avstand_m))
    berorda_ids: list[str] = []
    sedda: set[str] = set()
    for idx, b in enumerate(byggnader_3011):
        ring = b.get("ring") or ()
        if len(ring) < 3:
            continue
        poly = Polygon([(float(p[0]), float(p[1])) for p in ring])
        if not poly.is_valid or poly.is_empty:
            continue
        if proj_poly is not None and not poly.intersects(proj_poly):
            continue
        buf = poly.buffer(avst) if avst > 0.0 else poly
        bx0, by0, bx1, by1 = buf.bounds
        c0 = max(0, int(math.floor((bx0 - ox) / px)))
        c1 = min(bredd, int(math.ceil((bx1 - ox) / px)))
        r0 = max(0, int(math.floor((oy - by1) / py)))
        r1 = min(hojd, int(math.ceil((oy - by0) / py)))
        if c1 <= c0 or r1 <= r0:
            continue
        sub = giltig[r0:r1, c0:c1]
        if not bool(np.any(sub)):
            continue
        rs, cs = np.nonzero(sub)
        es = ox + (c0 + cs + 0.5) * px
        ns = oy - (r0 + rs + 0.5) * py
        if bool(np.any(contains_xy(buf, es, ns))):
            bid = str(b.get("id") or f"byggnad-{idx + 1}")
            if bid not in sedda:
                sedda.add(bid)
                berorda_ids.append(bid)
    return len(berorda_ids), tuple(berorda_ids)


def detektera_schakt_artefakt(
    djup: NDArray[np.floating[Any]],
    mark_z: NDArray[np.floating[Any]] | None,
    geo: GeoTransformInfo,
    *,
    tak_mask: NDArray[np.bool_] | NDArray[np.integer[Any]] | None = None,
    vatten_mask: NDArray[np.bool_] | NDArray[np.integer[Any]] | None = None,
    projekt_mask: NDArray[np.bool_] | NDArray[np.integer[Any]] | None = None,
    mark_grans_m: float = SCHAKT_MARKHOJD_GRANS_M,
    min_djup_m: float = 0.05,
) -> SchaktArtefakt | None:
    """Flaggar vattendjup på mark under ``mark_grans_m`` RH 2000 (t.ex. öppna byggschakt)."""
    if mark_z is None:
        return None
    arr = np.asarray(djup, dtype=np.float64)
    mz = np.asarray(mark_z, dtype=np.float64)
    if arr.ndim != 2 or mz.shape != arr.shape or arr.size == 0:
        return None
    giltig = np.isfinite(arr) & np.isfinite(mz) & (mz < float(mark_grans_m)) & (arr >= float(min_djup_m))
    if tak_mask is not None:
        giltig &= ~np.asarray(tak_mask, dtype=bool)
    if vatten_mask is not None:
        giltig &= ~np.asarray(vatten_mask, dtype=bool)
    if projekt_mask is not None:
        giltig &= np.asarray(projekt_mask, dtype=bool)
    if not bool(np.any(giltig)):
        return None
    rader, kolumner = np.nonzero(giltig)
    djup_v = arr[rader, kolumner]
    i_max = int(np.argmax(djup_v))
    r_max = int(rader[i_max])
    c_max = int(kolumner[i_max])
    e = float(geo.x_min) + (c_max + 0.5) * float(geo.pixelstorlek_x)
    n = float(geo.y_max) - (r_max + 0.5) * float(geo.pixelstorlek_y)
    antal = int(rader.size)
    yta_m2 = float(antal) * float(geo.pixelstorlek_x) * float(geo.pixelstorlek_y)
    return SchaktArtefakt(
        antal_celler=antal,
        yta_m2=yta_m2,
        min_markhojd_rh2000_m=float(np.min(mz[rader, kolumner])),
        max_djup_m=float(djup_v[i_max]),
        e_m=e,
        n_m=n,
    )


def detektera_lagpunkter(
    djup: NDArray[np.floating[Any]],
    geo: GeoTransformInfo,
    *,
    tak_mask: NDArray[np.bool_] | NDArray[np.integer[Any]] | None = None,
    vatten_mask: NDArray[np.bool_] | NDArray[np.integer[Any]] | None = None,
    projekt_mask: NDArray[np.bool_] | NDArray[np.integer[Any]] | None = None,
    mark_z: NDArray[np.floating[Any]] | None = None,
    max_antal: int = 3,
    min_djup_m: float = 0.15,
    min_avstand_m: float = 30.0,
) -> list[Lagpunkt]:
    """Detekterar deterministiskt upp till ``max_antal`` lokala maxima i ``djup``.

    Krav: takmaskade (och fria från permanent vatten), inom ``projekt_mask`` om angiven,
    djup ≥ ``min_djup_m`` (standard 0,15 m) och euklidiskt avstånd ≥ ``min_avstand_m``
    (standard 30 m) mellan valda punkter. Returnerar ``P1``, ``P2``, ``P3`` i fallande djup.
    """
    arr = np.asarray(djup, dtype=np.float64)
    if arr.ndim != 2 or arr.size == 0:
        return []
    hojd, bredd = arr.shape
    if geo.hojd != hojd or geo.bredd != bredd:
        raise ValueError(
            f"GeoTransformInfo ({geo.hojd}×{geo.bredd}) matchar inte djup ({hojd}×{bredd})."
        )
    giltig = np.isfinite(arr) & (arr >= float(min_djup_m))
    if tak_mask is not None:
        giltig &= ~np.asarray(tak_mask, dtype=bool)
    if vatten_mask is not None:
        giltig &= ~np.asarray(vatten_mask, dtype=bool)
    if projekt_mask is not None:
        giltig &= np.asarray(projekt_mask, dtype=bool)
    if not bool(np.any(giltig)):
        return []

    # Lokalt maximum (icke-strikt ≥ mot 8-grannar så plana sänkbottnar inte tappas bort).
    fyll = np.where(giltig, arr, -np.inf)
    pad = np.pad(fyll, 1, mode="constant", constant_values=-np.inf)
    grann_max = np.full_like(fyll, -np.inf)
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            if dr == 0 and dc == 0:
                continue
            grann_max = np.maximum(grann_max, pad[1 + dr : 1 + dr + hojd, 1 + dc : 1 + dc + bredd])
    lokal_max = giltig & (arr >= grann_max)
    rader, kolumner = np.nonzero(lokal_max)
    if rader.size == 0:
        return []

    # Deterministisk sortering: djupast först, sedan rad och kolumn.
    djup_kand = arr[rader, kolumner]
    ordning = sorted(
        range(int(rader.size)),
        key=lambda i: (-float(djup_kand[i]), int(rader[i]), int(kolumner[i])),
    )
    mark_arr = (
        np.asarray(mark_z, dtype=np.float64)
        if mark_z is not None and np.asarray(mark_z).shape == arr.shape
        else None
    )
    valda: list[Lagpunkt] = []
    min_avst_kv = float(min_avstand_m) ** 2
    for idx in ordning:
        if len(valda) >= max_antal:
            break
        r = int(rader[idx])
        c = int(kolumner[idx])
        e = float(geo.x_min) + (c + 0.5) * float(geo.pixelstorlek_x)
        n = float(geo.y_max) - (r + 0.5) * float(geo.pixelstorlek_y)
        if any((e - p.e_m) ** 2 + (n - p.n_m) ** 2 < min_avst_kv for p in valda):
            continue
        d_m = float(arr[r, c])
        mz: float | None = None
        vn: float | None = None
        if mark_arr is not None and math.isfinite(float(mark_arr[r, c])):
            mz = float(mark_arr[r, c])
            vn = mz + d_m
        valda.append(
            Lagpunkt(
                id=f"P{len(valda) + 1}",
                e_m=e,
                n_m=n,
                djup_m=d_m,
                rad=r,
                kol=c,
                markhojd_rh2000_m=mz,
                vattenniva_rh2000_m=vn,
            )
        )
    return valda

TVAD_MATVARDEN: Final[dict[str, Matt]] = {
    **VATTEN_MATVARDEN,
    "max_hastighet_m_s": Matt(
        "största vattenhastighet över markytan",
        _DYNAMIK_TID,
        "största värde bland beräkningsområdets celler",
        0.01,
        enhet="m/s",
    ),
    "max_fara_m2_s": Matt(
        "största översvämningsfara (djup × hastighet)",
        _DYNAMIK_TID,
        "största värde bland beräkningsområdets celler",
        0.01,
        enhet="m²/s",
    ),
    "in_m3": Matt(
        "total tillförd vattenvolym (regn)",
        "summa under hela händelsen",
        "summa över beräkningsområdet",
        1.0,
    ),
    "avtappat_m3": Matt(
        "volym som avtappats till ledningsnätet",
        "summa under hela händelsen",
        "summa över beräkningsområdet",
        1.0,
    ),
    "infiltrerat_m3": Matt(
        "volym som infiltrerat i marken",
        "summa under hela händelsen",
        "summa över beräkningsområdet",
        1.0,
    ),
    "initial_forlust_m3": Matt(
        "volym i initial förlust (ytmagasinering)",
        "summa under hela händelsen",
        "summa över beräkningsområdet",
        1.0,
    ),
    "massbalans_fel": Matt(
        "volymbalansens relativa fel (regn mot lagrat, utflöde och förluster)",
        "hela körningen",
        "en siffra per körning",
        1e-16,
        enhet="andel",
    ),
    "antal_tidssteg": Matt(
        "antal beräkningstidssteg",
        "hela körningen",
        "en siffra per körning",
        1.0,
        enhet="st",
    ),
}

MATTKATALOG: Final[dict[tuple[str, str], Matt]] = {
    ("vatten.statisk_fyllning", "max_djup"): Matt(
        "vattendjup över markytan", _STATISK_TID, "per cell", 0.001
    ),
    ("vatten.dynamik", "max_djup"): Matt(
        "vattendjup över markytan", _DYNAMIK_TID, "per cell", 0.001
    ),
    ("vatten.2d", "max_djup"): Matt(
        "vattendjup över markytan", _DYNAMIK_TID, "per cell", 0.001
    ),
    ("vatten.2d", "hastighet"): Matt(
        "vattenhastighet över markytan", _DYNAMIK_TID, "per cell", 0.01
    ),
    ("vatten.2d", "ankomsttid"): Matt(
        "ankomsttid till 0,1 m vattendjup",
        "tid från regnstart till tröskeldjup",
        "per cell",
        1.0,
    ),
    **{
        ("vatten.statisk_fyllning", f"matvarde:{n}"): Matt(
            m.storhet, m.tidsdefinition or _STATISK_TID, m.statistik, m.upplosning, m.enhet
        )
        for n, m in VATTEN_MATVARDEN.items()
    },
    **{
        ("vatten.dynamik", f"matvarde:{n}"): Matt(
            m.storhet, m.tidsdefinition or _DYNAMIK_TID, m.statistik, m.upplosning, m.enhet
        )
        for n, m in VATTEN_MATVARDEN.items()
    },
    **{
        ("vatten.2d", f"matvarde:{n}"): Matt(
            m.storhet, m.tidsdefinition or _DYNAMIK_TID, m.statistik, m.upplosning, m.enhet
        )
        for n, m in TVAD_MATVARDEN.items()
    },
}

_SOL_TID = "dygnssumma (timmar per dygn), medel över de valda datumen"
DAGSLJUS_MATT: Final[dict[tuple[str, str], Matt]] = {
    # 0,1 h: tidssteget (10 min = 0,17 h) och metodens medelfel (0,02-0,08 h, DAGSLJUS.md avsnitt 6)
    ("dagsljus.soltimmar_mark", "soltimmar"): Matt(
        "direkt solljus på markytan", _SOL_TID, "per cell", 0.1
    ),
    ("dagsljus.svf_mark", "svf"): Matt(
        "himmelsandel (SVF) på markytan",
        "ingen tidsdimension (isotrop himmel, andel av hela himlen)",
        "per cell",
        0.01,
    ),
}
_SOLLAGE_TID = "ingen tidsdimension (en gång per ruta)"
_SAM_TID = "längsta sammanhängande solperiod per dygn eller angivet tidsfönster"
_FASAD_SOL_TID = "direkt sol på vertikal fasadpunkt (medel över valda datum)"
_KLOCK_TID = "ögonblicklig sol- och skuggmask vid angivna klockslag"
DAGSLJUS_MATT.update(
    {
        ("dagsljus.soltimmar_mark", "matvarde:lat_grader"): Matt(
            "latitud för solläget", _SOLLAGE_TID, "rutans mittpunkt", 0.01
        ),
        ("dagsljus.soltimmar_mark", "matvarde:lon_grader"): Matt(
            "longitud för solläget", _SOLLAGE_TID, "rutans mittpunkt", 0.01
        ),
        ("dagsljus.soltimmar_mark", "matvarde:datum"): Matt(
            "antal datum som soltimmarna är medelvärde över", _SOL_TID, "parameter (indata)", 1.0
        ),
        ("dagsljus.soltimmar_sammanhangande", "sammanhangande_soltimmar"): Matt(
            "längsta sammanhängande soltid på markytan", _SAM_TID, "per cell", 0.1, enhet="h"
        ),
        ("dagsljus.soltimmar_sammanhangande", "matvarde:sammanhangande_medel_h"): Matt(
            "längsta sammanhängande soltid på markytan", _SAM_TID, "medelvärde över markceller", 0.1, enhet="h"
        ),
        ("dagsljus.soltimmar_sammanhangande", "matvarde:sammanhangande_min_h"): Matt(
            "längsta sammanhängande soltid på markytan", _SAM_TID, "minsta värde bland markceller", 0.1, enhet="h"
        ),
        ("dagsljus.soltimmar_sammanhangande", "matvarde:sammanhangande_max_h"): Matt(
            "längsta sammanhängande soltid på markytan", _SAM_TID, "största värde bland markceller", 0.1, enhet="h"
        ),
        ("dagsljus.soltimmar_sammanhangande", "matvarde:start_timme"): Matt(
            "tidsfönstrets starttid", _SAM_TID, "parameter (indata)", 0.5, enhet="h"
        ),
        ("dagsljus.soltimmar_sammanhangande", "matvarde:slut_timme"): Matt(
            "tidsfönstrets sluttid", _SAM_TID, "parameter (indata)", 0.5, enhet="h"
        ),
        ("dagsljus.soltimmar_sammanhangande", "matvarde:datum"): Matt(
            "antal datum i solberäkningen", _SAM_TID, "parameter (indata)", 1.0, enhet="st"
        ),
        ("dagsljus.soltimmar_fasad", "matvarde:fasadpunkter"): Matt(
            "antal K11-fasadpunkter för fasadsol", _FASAD_SOL_TID, "antal", 1.0, enhet="st"
        ),
        ("dagsljus.soltimmar_fasad", "matvarde:soltimmar_medel_h"): Matt(
            "direkta soltimmar på fasadpunkter",
            _FASAD_SOL_TID,
            "medelvärde över giltiga fasadpunkter",
            0.1,
            enhet="h",
        ),
        ("dagsljus.soltimmar_fasad", "matvarde:soltimmar_min_h"): Matt(
            "direkta soltimmar på fasadpunkter",
            _FASAD_SOL_TID,
            "minsta värde bland giltiga fasadpunkter",
            0.1,
            enhet="h",
        ),
        ("dagsljus.soltimmar_fasad", "matvarde:soltimmar_max_h"): Matt(
            "direkta soltimmar på fasadpunkter",
            _FASAD_SOL_TID,
            "största värde bland giltiga fasadpunkter",
            0.1,
            enhet="h",
        ),
        ("dagsljus.skuggmask_vid_klockslag", "matvarde:solandel_medel"): Matt(
            "medelandel solbelyst markyta över angivna klockslag",
            _KLOCK_TID,
            "medelvärde över markceller och klockslag",
            0.01,
            enhet="andel",
        ),
        ("dagsljus.skuggmask_vid_klockslag", "matvarde:antal_klockslag"): Matt(
            "antal utvärderade klockslag för skuggmask",
            _KLOCK_TID,
            "parameter (indata)",
            1.0,
            enhet="st",
        ),
    }
)
MATTKATALOG.update(DAGSLJUS_MATT)

_EKO_TID = "ingen tidsdimension (statisk landskapsmodell: ett läge, inget förlopp)"
_EKO_STAT = "en siffra per körning, huvudscenariots spridningströskel"
_EKO_INT = "{} mellan nätverkets tröskelscenarier (källbaserat intervall)"
EKOLOGI_MATT: Final[dict[tuple[str, str], Matt]] = {
    ("ekologi.konnektivitet", "matvarde:eca_m2"): Matt(
        "ekvivalent sammanhängande habitatarea (ECA) för potentiell livsmiljö", _EKO_TID, _EKO_STAT, 1.0
    ),
    ("ekologi.konnektivitet", "matvarde:eca_min_m2"): Matt(
        "ekvivalent sammanhängande habitatarea (ECA) för potentiell livsmiljö, lägsta värde",
        _EKO_TID, _EKO_INT.format("lägsta värde"), 1.0,
    ),
    ("ekologi.konnektivitet", "matvarde:eca_max_m2"): Matt(
        "ekvivalent sammanhängande habitatarea (ECA) för potentiell livsmiljö, högsta värde",
        _EKO_TID, _EKO_INT.format("högsta värde"), 1.0,
    ),
    ("ekologi.konnektivitet", "matvarde:pc"): Matt(
        "konnektivitetsindex PC (sannolikhet att två slumpvis valda punkter i habitatet kan nå varandra)",
        _EKO_TID, _EKO_STAT, 1e-6,
    ),
    ("ekologi.konnektivitet", "matvarde:pc_min"): Matt(
        "konnektivitetsindex PC, lägsta värde", _EKO_TID, _EKO_INT.format("lägsta värde"), 1e-6
    ),
    ("ekologi.konnektivitet", "matvarde:pc_max"): Matt(
        "konnektivitetsindex PC, högsta värde", _EKO_TID, _EKO_INT.format("högsta värde"), 1e-6
    ),
    ("ekologi.konnektivitet", "matvarde:antal_flackar"): Matt(
        "antal habitatfläckar (minst minsta area)", _EKO_TID, _EKO_STAT, 1.0
    ),
    ("ekologi.konnektivitet", "matvarde:total_habitat_area_m2"): Matt(
        "total area potentiell livsmiljö (habitatfläckar)", _EKO_TID, _EKO_STAT, 1.0
    ),
    ("ekologi.konnektivitet", "matvarde:cellstorlek_m"): Matt(
        "rastrets cellstorlek", _EKO_TID, "parameter (indata)", 0.1
    ),
    ("ekologi.konnektivitet", "stromtathet"): Matt(
        "strömtäthet (normaliserad 0-1, flaskhalsar)", _EKO_TID, "per cell", 0.001
    ),
}
MATTKATALOG.update(EKOLOGI_MATT)

_MKN_INT = "{} i faktorintervallet för källa och deposition (känslighet, inte statistisk konfidens)"
_MKN_DYGN = "kalenderdygn (medel av 24 timmar), alla hela dygn i den givna timserien"
_MKN_ARS = "medel över alla timmar i den givna timserien (ett år om serien är ett helt år)"
LUFT_MATT: Final[dict[tuple[str, str], Matt]] = {
    ("luft.mkn", "matvarde:lagst_antal_dygn"): Matt(
        "antal dygn med PM10-halt över dygnsgränsen (halt = bakgrund + lokalt bidrag)",
        _MKN_DYGN, _MKN_INT.format("lägsta värde"), 1.0,
    ),
    ("luft.mkn", "matvarde:hogst_antal_dygn"): Matt(
        "antal dygn med PM10-halt över dygnsgränsen (halt = bakgrund + lokalt bidrag)",
        _MKN_DYGN, _MKN_INT.format("högsta värde"), 1.0,
    ),
    ("luft.mkn", "matvarde:arsmedel_lagst_ug_m3"): Matt(
        "PM10-årsmedelhalt (bakgrund + lokalt bidrag)", _MKN_ARS, _MKN_INT.format("lägsta värde"), 0.1
    ),
    ("luft.mkn", "matvarde:arsmedel_hogst_ug_m3"): Matt(
        "PM10-årsmedelhalt (bakgrund + lokalt bidrag)", _MKN_ARS, _MKN_INT.format("högsta värde"), 0.1
    ),
    ("luft.mkn", "matvarde:p90_4_lagst_ug_m3"): Matt(
        "90,4-percentilen av PM10-dygnsvärdena (motsvarar 35:e högsta dygnet i ett helt år)",
        _MKN_DYGN, _MKN_INT.format("lägsta värde"), 0.1,
    ),
    ("luft.mkn", "matvarde:p90_4_hogst_ug_m3"): Matt(
        "90,4-percentilen av PM10-dygnsvärdena (motsvarar 35:e högsta dygnet i ett helt år)",
        _MKN_DYGN, _MKN_INT.format("högsta värde"), 0.1,
    ),
    ("luft.mkn", "matvarde:bakgrund_ug_m3"): Matt(
        "PM10-bakgrundshalt som lagts till det lokala bidraget", "konstant över hela serien",
        "parameter (indata)", 0.1,
    ),
    ("luft.mkn", "matvarde:grans_dygn_ug_m3"): Matt(
        "dygnsgräns för PM10", _MKN_DYGN, "parameter (indata)", 1.0
    ),
    ("luft.mkn", "matvarde:max_dygn_ar_antal_dygn"): Matt(
        "högsta tillåtna antal dygn över dygnsgränsen per år", "ett kalenderår", "parameter (indata)", 1.0
    ),
    ("luft.mkn", "matvarde:antal_hela_dygn"): Matt(
        "antal hela dygn i timserien", "givna timserien", "antal", 1.0
    ),
    ("luft.mkn", "matvarde:emissionsfaktor_lagst"): Matt(
        "faktor på källstyrkan (lokalt bidrag), lägsta värde", "ingen tidsdimension",
        "parameter (indata)", 0.01,
    ),
    ("luft.mkn", "matvarde:emissionsfaktor_hogst"): Matt(
        "faktor på källstyrkan (lokalt bidrag), högsta värde", "ingen tidsdimension",
        "parameter (indata)", 0.01,
    ),
    ("luft.mkn", "matvarde:depositionsfaktor_lagst"): Matt(
        "faktor på deposition och utspädning, lägsta värde", "ingen tidsdimension",
        "parameter (indata)", 0.01,
    ),
    ("luft.mkn", "matvarde:depositionsfaktor_hogst"): Matt(
        "faktor på deposition och utspädning, högsta värde", "ingen tidsdimension",
        "parameter (indata)", 0.01,
    ),
}
MATTKATALOG.update(LUFT_MATT)

_LUFT_SKISS_TID = "årsmedel/percentil i 3D- eller skissmodell (metodstatus skiss)"
LUFT_HALT_MATT: Final[dict[tuple[str, str], Matt]] = {
    ("luft.halt", "matvarde:max_arsmedel_ug_m3"): Matt(
        "högsta modellerade årsmedelhalt (skiss)",
        _LUFT_SKISS_TID,
        "högsta värde bland giltiga utvärderingsceller",
        0.01,
        enhet="µg/m³",
    ),
    ("luft.halt", "matvarde:antal_linjer"): Matt(
        "antal väglinjekällor i modellen",
        "ingen tidsdimension",
        "antal",
        1.0,
        enhet="st",
    ),
    ("luft.halt", "arsmedel"): Matt(
        "modellerad årsmedelhalt på utvärderingshöjd (skiss)",
        _LUFT_SKISS_TID,
        "per cell",
        0.01,
        enhet="µg/m³",
    ),
}
MATTKATALOG.update(LUFT_HALT_MATT)

LUFT_VIND_MATT: Final[dict[tuple[str, str], Matt]] = {
    ("luft.vindkomfort", "matvarde:komfortklass_max"): Matt(
        "högsta vindkomfortklass (NEN 8100 / Lawson LDDC, skiss; ingen svensk norm)",
        _LUFT_SKISS_TID,
        "högsta klassindex bland giltiga celler",
        1.0,
        enhet="klass",
    ),
    ("luft.vindkomfort", "matvarde:forstarkning_max"): Matt(
        "största vindförstärkning U_lok/U_ref på gånghöjd (skiss)",
        _LUFT_SKISS_TID,
        "högsta värde bland giltiga celler",
        0.01,
        enhet="-",
    ),
    ("luft.vindkomfort", "matvarde:z0_markyta_m"): Matt(
        "effektiv råhetslängd z0 för markytan",
        "ingen tidsdimension",
        "parameter ur markslag",
        0.01,
        enhet="m",
    ),
    ("luft.vindkomfort", "matvarde:luftceller_rutnat"): Matt(
        "antal luftceller i 3D-LBM-rutnätet",
        "ingen tidsdimension",
        "antal",
        1.0,
        enhet="st",
    ),
    ("luft.vindkomfort", "komfortklass"): Matt(
        "vindkomfortklass på gånghöjd (NEN 8100 / Lawson LDDC, skiss)",
        _LUFT_SKISS_TID,
        "per cell",
        1.0,
        enhet="klass",
    ),
    ("luft.vindkomfort", "forstarkning"): Matt(
        "vindförstärkning U_lok/U_ref på gånghöjd (skiss)",
        _LUFT_SKISS_TID,
        "per cell",
        0.01,
        enhet="-",
    ),
}
MATTKATALOG.update(LUFT_VIND_MATT)

_BULLER_TID = "ekvivalent 24-timmarsnivå LAeq,24h (homogen atmosfär, NORD2000_KONFORM = False, skiss)"
BULLER_MATT: Final[dict[tuple[str, str], Matt]] = {
    ("buller.nord2000", "matvarde:laeq_max_dba"): Matt(
        "högsta beräknade ekvivalenta ljudnivå på mark (skiss, ej Nord2000-konform)",
        _BULLER_TID,
        "högsta värde bland giltiga markceller (byggnadstak maskade)",
        0.1,
        enhet="dBA",
    ),
    ("buller.nord2000", "matvarde:laeq_medel_dba"): Matt(
        "aritmetiskt medel av ekvivalent ljudnivå på mark (skiss)",
        _BULLER_TID,
        "medel över giltiga markceller",
        0.1,
        enhet="dBA",
    ),
    ("buller.nord2000", "matvarde:laeq_energimedel_dba"): Matt(
        "energimedelvärde av ekvivalent ljudnivå på mark (skiss)",
        _BULLER_TID,
        "energimedel över giltiga markceller",
        0.1,
        enhet="dBA",
    ),
    ("buller.nord2000", "matvarde:laeq_min_dba"): Matt(
        "lägsta beräknade ekvivalenta ljudnivå på mark (skiss)",
        _BULLER_TID,
        "lägsta värde bland giltiga markceller",
        0.1,
        enhet="dBA",
    ),
    ("buller.nord2000", "matvarde:andel_over_55_dba_pct"): Matt(
        "andel markyta över orienterande nivå 55 dBA (skiss)",
        _BULLER_TID,
        "andel av giltiga markceller",
        0.1,
        enhet="%",
    ),
    ("buller.nord2000", "matvarde:andel_over_60_dba_pct"): Matt(
        "andel markyta över orienterande nivå 60 dBA (skiss)",
        _BULLER_TID,
        "andel av giltiga markceller",
        0.1,
        enhet="%",
    ),
    ("buller.nord2000", "matvarde:antal_fasadpunkter"): Matt(
        "antal genererade fasadpunkter",
        "ingen tidsdimension",
        "antal",
        1.0,
        enhet="st",
    ),
    ("buller.nord2000", "matvarde:fasad_laeq_max_dba"): Matt(
        "högsta ekvivalenta ljudnivå vid fasad (skiss, frifältsvärde)",
        _BULLER_TID,
        "högsta värde bland fasadpunkter",
        0.1,
        enhet="dBA",
    ),
    ("buller.nord2000", "matvarde:fasad_laeq_medel_dba"): Matt(
        "aritmetiskt medel av ljudnivå vid fasad (skiss, frifältsvärde)",
        _BULLER_TID,
        "medel över fasadpunkter",
        0.1,
        enhet="dBA",
    ),
    ("buller.nord2000", "matvarde:fasad_lafmax_max_dba"): Matt(
        "högsta beräknade maximala ljudnivå LAFmax vid fasad (skiss)",
        "enskild fordonspassage, tidsvägning FAST 0,125 s (SP Rapport 2006:12)",
        "högsta värde bland fasadpunkter",
        0.1,
        enhet="dBA",
    ),
    ("buller.nord2000", "matvarde:mottagarhojd_m"): Matt(
        "beräknad mottagarhöjd över mark",
        "ingen tidsdimension",
        "parameter (indata)",
        0.1,
        enhet="m",
    ),
    ("buller.nord2000", "matvarde:raster_cell_m"): Matt(
        "rastrets cellstorlek",
        "ingen tidsdimension",
        "parameter (indata)",
        0.1,
        enhet="m",
    ),
    ("buller.nord2000", "matvarde:antal_vagsegment"): Matt(
        "antal angivna vägsegment i trafikindata",
        "ingen tidsdimension",
        "antal",
        1.0,
        enhet="st",
    ),
    ("buller.nord2000", "matvarde:antal_kallsegment"): Matt(
        "antal aktiva punktkällsegment efter uppdelning",
        "ingen tidsdimension",
        "antal",
        1.0,
        enhet="st",
    ),
    ("buller.nord2000", "matvarde:antal_byggnader"): Matt(
        "antal byggnader i beräkningsscenen",
        "ingen tidsdimension",
        "antal",
        1.0,
        enhet="st",
    ),
    ("buller.nord2000", "matvarde:antal_bullerskarmar"): Matt(
        "antal bullerskärmar och murar i beräkningsscenen",
        "ingen tidsdimension",
        "antal",
        1.0,
        enhet="st",
    ),
    ("buller.nord2000", "matvarde:antal_baslinje_reservbanor"): Matt(
        "antal baneanrop som föll tillbaka på BaslinjeKarna",
        "ingen tidsdimension",
        "antal",
        1.0,
        enhet="st",
    ),
    ("buller.nord2000", "matvarde:garanterad_klustringsfelgrans_max_db"): Matt(
        "största garanterade klustringsfelgräns",
        "ingen tidsdimension",
        "övre felgräns per mottagare",
        0.01,
        enhet="dB",
    ),
    ("buller.nord2000", "ekvivalent_ljudniva"): Matt(
        "ekvivalent ljudnivå på mark (skiss, NORD2000_KONFORM = False)",
        _BULLER_TID,
        "per cell (byggnadstak maskade)",
        0.1,
        enhet="dBA",
    ),
}
MATTKATALOG.update(BULLER_MATT)

JAMFORELSEMATT: Final[dict[str, str]] = {
    "max_okning": "största ökning i en cell på mark (efter minus före)",
    "max_minskning": "största minskning i en cell på mark (före minus efter)",
    "yta_okning_m2": "yta på mark där värdet ökat mer än tröskeln",
    "yta_minskning_m2": "yta på mark där värdet minskat mer än tröskeln",
}
_YTA_OVER_RE: Final[re.Pattern[str]] = re.compile(
    r"^yta_(minskning|okning)_over_(\d+(?:_\d+)?)h_m2$"
)
"""Jämförelsemått `yta_minskning_over_<X>h_m2`: yta på mark som förlorat (eller fått) mer än X
timmar; X som heltal eller med `_` som decimaltecken (`0_5`)."""
_OMRADE_TROSKEL_YTA_RE: Final[re.Pattern[str]] = re.compile(
    r"^yta_over_(\d+(?:_\d+)?)m_m2$"
)
_OMRADE_TROSKEL_BYGG_RE: Final[re.Pattern[str]] = re.compile(
    r"^antal_byggnader_over_(\d+(?:_\d+)?)m$"
)
OMRADESSTATISTIK: Final[tuple[str, ...]] = (
    "min",
    "medel",
    "median",
    "max",
    "yta_okning_m2",
    "yta_minskning_m2",
    "yta_m2",
)
OMRADE_EXTRA_STATISTIK: Final[tuple[str, ...]] = (
    "max_okning",
    "yta_over_troskel_m2",
    "antal_byggnader_over_troskel",
)
HELA_OMRADET_NAMN = "hela_omradet"
"""Reserverad mottagare: lagrets hela utbredning (mark, tak undantagna)."""
PROJEKTOMRADE_NAMN = "projektomrade"
"""Deterministisk mottagare ur `projekt.json` (`avgransning_polygon_3011` / `avgransning_3011`)."""
STANDARD_SKYFALL_TROSKEL_M: Final[float] = 0.20
_IGNORERA_PARAM: Final[frozenset[str]] = frozenset({"nyckel"})
HELA_OMRADET_MARK = "mark i hela beräkningsområdet; byggnadernas tak undantagna"
PROJEKTOMRADE_MARK = "markceller inom projektområdet; byggnadernas tak undantagna"
HELA_OMRADET = "hela beräkningsområdet (en siffra per körning)"
INOM_AVGRANSNINGEN = "inom projektets avgränsning (polygon)"
"""Ersätter "hela beräkningsområdet" när projektet har `avgransning_polygon_3011` (K48): talen räknas då på celler
vars mittpunkt är inne i polygonen."""
LUFT_NAMNARE = "den givna timserien (en punkt eller receptor; platsen anges inte i körningen)"
"""Nämnaren för `luft.mkn`: lösaren har ingen geometri, bara en given serie per analys."""


class Mottagare(Protocol):
    @property
    def namn(self) -> str: ...
    @property
    def polygon(self) -> Sequence[Sequence[float]]: ...
    @property
    def beskrivning(self) -> str: ...


@dataclass(frozen=True)
class _HelaOmradet:
    polygon: Sequence[Sequence[float]]
    namn: str = HELA_OMRADET_NAMN
    beskrivning: str = "hela beräkningsområdet"


@dataclass(frozen=True)
class _Projektomrade:
    polygon: Sequence[Sequence[float]]
    namn: str = PROJEKTOMRADE_NAMN
    beskrivning: str = "projektområdet"


def _rensa_ring(punkter: Sequence[Sequence[float]]) -> tuple[tuple[float, float], ...] | None:
    ring: list[tuple[float, float]] = []
    for p in punkter:
        if not isinstance(p, Sequence) or isinstance(p, str | bytes) or len(p) < 2:
            return None
        try:
            e, n = float(p[0]), float(p[1])
        except (TypeError, ValueError):
            return None
        if not (math.isfinite(e) and math.isfinite(n)):
            return None
        ring.append((e, n))
    if len(ring) >= 4 and ring[0] == ring[-1]:
        ring = ring[:-1]
    if len(ring) < 3:
        return None
    return tuple(ring)


def _polygon_ur_geojson(gj: Any) -> tuple[tuple[float, float], ...] | None:
    if isinstance(gj, Mapping):
        gtyp = gj.get("type")
        coords = gj.get("coordinates")
        if gtyp == "Polygon" and isinstance(coords, Sequence) and coords:
            return _rensa_ring(coords[0])
        if gtyp == "MultiPolygon" and isinstance(coords, Sequence) and coords:
            basta: tuple[tuple[float, float], ...] | None = None
            basta_area = -1.0
            from shapely.geometry import Polygon

            for del_poly in coords:
                if not isinstance(del_poly, Sequence) or not del_poly:
                    continue
                r = _rensa_ring(del_poly[0])
                if r is None:
                    continue
                a = float(Polygon(r).area)
                if a > basta_area:
                    basta_area = a
                    basta = r
            return basta
    elif isinstance(gj, Sequence) and not isinstance(gj, str | bytes):
        return _rensa_ring(gj)
    return None


def _polygon_ur_bbox(raw: Any) -> tuple[tuple[float, float], ...] | None:
    if not isinstance(raw, Sequence) or isinstance(raw, str | bytes) or len(raw) != 4:
        return None
    try:
        x0, y0, x1, y1 = (float(v) for v in raw)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (x0, y0, x1, y1)) or x1 <= x0 or y1 <= y0:
        return None
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


class BelaggKalla(Protocol):
    """Det rapporten behöver av Floden: belägg, körningsfakta, kartor och metodstatus."""

    def hamta(self, adress: str, korning_id: str, mottagare: Mapping[str, Mottagare]) -> Belagg: ...


def hela_omradet_text(text: str, avgransad: bool) -> str:
    """`text` oförändrad, eller med "hela beräkningsområdet" ersatt av "inom projektets avgränsning (polygon)"."""
    if not avgransad:
        return text
    return text.replace("mark i hela beräkningsområdet", f"mark {INOM_AVGRANSNINGEN}").replace(
        "hela beräkningsområdet", INOM_AVGRANSNINGEN
    )


def _sv(v: float) -> str:
    return f"{v:g}".replace(".", ",")


class FlodenBelaggKalla:
    """Belägg ur `FlodenTjanst` (samma tal som webben och MCP-servern)."""

    def __init__(self, tjanst: FlodenTjanst) -> None:
        self.tjanst = tjanst

    # ------------------------------------------------------------------ hjälp

    def utmapp(self, korning_id: str) -> Path:
        try:
            k = self.tjanst.fragor._hamta(korning_id)  # noqa: SLF001 - samma körningsregister
        except Exception as exc:  # FlodenWebbFel: okänd körning
            raise BelaggFel(f"Körningen '{korning_id}' finns inte.") from exc
        if k.status != "klar":
            raise BelaggFel(f"Körningen '{korning_id}' är inte klar (status {k.status}).")
        return Path(k.utmapp)

    def har_avgransning(self, korning_id: str) -> bool:
        """Har körningens projekt en avgränsningspolygon (`avgransning_polygon_3011`)? Då räknas mark inom den."""
        try:
            return bool(self.tjanst.fragor.projekt_avgransning(korning_id) is not None)
        except Exception:  # noqa: BLE001 - utan uppgift gäller texten som förut
            return False

    def projektomrade_polygon(
        self, korning_id: str, *, projekt: str | None = None
    ) -> tuple[tuple[float, float], ...] | None:
        """Deterministisk projektpolygon i EPSG:3011 ur `projekt.json` (`avgransning_polygon_3011` / `avgransning_3011`)."""
        fragor = getattr(self.tjanst, "fragor", None)
        if fragor is not None and hasattr(fragor, "projekt_avgransning"):
            try:
                avgr = fragor.projekt_avgransning(korning_id)
            except Exception:  # noqa: BLE001
                avgr = None
            if isinstance(avgr, Mapping):
                poly = _polygon_ur_geojson(avgr.get("polygon_3011"))
                if poly is not None:
                    return poly

        projekt_id: str | None = projekt
        if not projekt_id and fragor is not None and hasattr(fragor, "korning_eller_none"):
            try:
                k_obj = fragor.korning_eller_none(korning_id)
                if k_obj is not None and getattr(k_obj, "projekt_id", None):
                    projekt_id = str(k_obj.projekt_id)
            except Exception:  # noqa: BLE001
                projekt_id = None
        if not projekt_id:
            app = getattr(self.tjanst, "app", None)
            if app is not None and hasattr(app, "projekt_for_korning"):
                try:
                    projekt_id = app.projekt_for_korning(korning_id)
                except Exception:  # noqa: BLE001
                    projekt_id = None

        app = getattr(self.tjanst, "app", None)
        rotter: list[Path] = []
        for kand in (
            getattr(fragor, "projektrot", None) if fragor is not None else None,
            getattr(app, "projektmapp", None) if app is not None else None,
        ):
            if kand is not None:
                p = Path(kand)
                if p.is_dir() and p not in rotter:
                    rotter.append(p)
        if projekt_id and projekt_id != "demokvarteret":
            for rot in rotter:
                for fil in sorted(rot.glob("*/projekt.json")):
                    try:
                        d = json.loads(fil.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    if not isinstance(d, dict):
                        continue
                    pid = d.get("register_id") or d.get("projekt_id")
                    if pid != projekt_id and d.get("projekt_id") != projekt_id and fil.parent.name != projekt_id:
                        continue
                    poly = _polygon_ur_geojson(d.get("avgransning_polygon_3011"))
                    if poly is not None:
                        return poly
                    bbox_poly = _polygon_ur_bbox(d.get("avgransning_3011"))
                    if bbox_poly is not None:
                        return bbox_poly

        bbox_fn = getattr(self.tjanst, "_projekt_avgransning_bbox", None)
        if callable(bbox_fn):
            try:
                bbox = bbox_fn(korning_id)
            except Exception:  # noqa: BLE001
                bbox = None
            bbox_poly = _polygon_ur_bbox(bbox)
            if bbox_poly is not None:
                return bbox_poly
        return None

    @staticmethod
    def _rasterisera_polygon_mask(
        polygon: Sequence[Sequence[float]],
        la: Mapping[str, Any],
        h: int,
        b: int,
    ) -> NDArray[np.bool_] | None:
        from shapely import contains_xy
        from shapely.geometry import Polygon

        if len(polygon) < 3:
            return None
        poly = Polygon([(float(p[0]), float(p[1])) for p in polygon])
        if not poly.is_valid or poly.is_empty:
            return None
        u = la["utbredning"]
        px = float(la["pixelstorlek_m"])
        xs = float(u["x_min"]) + (np.arange(b, dtype=np.float64) + 0.5) * px
        ys = float(u["y_max"]) - (np.arange(h, dtype=np.float64) + 0.5) * px
        gx, gy = np.meshgrid(xs, ys)
        return np.asarray(contains_xy(poly, gx, gy), dtype=bool)

    def projektomrade_mask(
        self,
        korning_id: str,
        la: Mapping[str, Any],
        h: int,
        b: int,
        *,
        polygon: Sequence[Sequence[float]] | None = None,
    ) -> NDArray[np.bool_] | None:
        """Cellmask för projektområdet (`avgransning_polygon_3011` eller `avgransning_3011`), eller `None`."""
        if polygon is not None:
            return self._rasterisera_polygon_mask(polygon, la, h, b)
        fragor = getattr(self.tjanst, "fragor", None)
        if fragor is not None and hasattr(fragor, "_hamta") and hasattr(fragor, "_inne_i_projektet"):
            try:
                k_obj = fragor._hamta(korning_id)  # noqa: SLF001
                inne = fragor._inne_i_projektet(k_obj, la, h, b)  # noqa: SLF001
                if inne is not None:
                    return np.asarray(inne, dtype=bool)
            except Exception:  # noqa: BLE001
                pass
        poly = self.projektomrade_polygon(korning_id)
        if poly is None:
            return None
        return self._rasterisera_polygon_mask(poly, la, h, b)

    def _manifest(self, korning_id: str, rel: str) -> tuple[dict[str, Any], str]:
        fil = self.utmapp(korning_id) / rel
        if not fil.is_file():
            raise BelaggFel(f"K0-manifestet {rel} saknas i körningen '{korning_id}'.")
        return json.loads(fil.read_text(encoding="utf-8")), sha256_fil(fil)

    def _resultat(self, korning_id: str) -> dict[str, Any]:
        try:
            return self.tjanst._resultat(korning_id)  # noqa: SLF001
        except FlodenFel as exc:
            raise BelaggFel(str(exc)) from exc

    def _losare(self, korning_id: str, analys: str) -> str:
        res = self._resultat(korning_id)
        for t in res["tabeller"]:
            if t["analys"] == analys:
                return str(t["losare"])
        analyser = sorted({t["analys"] for t in res["tabeller"]})
        raise BelaggFel(
            f"Analysen '{analys}' finns inte i körningen '{korning_id}'. Analyser: "
            + ", ".join(analyser)
            + "."
        )

    def jobbparametrar(self, korning_id: str, analys: str, scenario: str) -> dict[str, Any]:
        """Analysens parametrar för ett scenario ur jobbets K0-manifest (utan jobbnyckeln)."""
        rel = f"{analys}/{scenario}/run.json"
        fil = self.utmapp(korning_id) / rel
        if not fil.is_file():
            # rutvisa jobb: ta första rutans manifest (alla rutor har samma parametrar)
            kandidater = sorted((self.utmapp(korning_id) / analys / scenario).glob("*/run.json"))
            if not kandidater:
                raise BelaggFel(f"Inget K0-manifest för {analys}/{scenario} i '{korning_id}'.")
            fil = kandidater[0]
        p = dict(json.loads(fil.read_text(encoding="utf-8")).get("parametrar", {}))
        return {k: v for k, v in p.items() if k not in _IGNORERA_PARAM}

    def _jamforbarhet(self, korning_id: str, analys: str, scenarier: Sequence[str]) -> str:
        hashar = [hash_av(self.jobbparametrar(korning_id, analys, s)) for s in scenarier]
        if len(set(hashar)) == 1:
            return hashar[0]
        return "EJ_JAMFORBAR:" + "/".join(
            f"{s}={h[:12]}" for s, h in zip(scenarier, hashar, strict=True)
        )

    def regn_text(self, korning_id: str, analys: str, scenario: str) -> str | None:
        p = self.jobbparametrar(korning_id, analys, scenario)
        if "aterkomsttid_ar" not in p:
            return None
        delar = [
            str(p.get("idf_rapport") or p.get("idf") or "regn"),
            f"återkomsttid {_sv(float(p['aterkomsttid_ar']))} år",
        ]
        if p.get("varaktighet_min") is not None:
            delar.append(f"varaktighet {_sv(float(p['varaktighet_min']))} min")
        if p.get("klimatfaktor") is not None:
            delar.append(f"klimatfaktor {_sv(float(p['klimatfaktor']))}")
        if p.get("regntyp"):
            delar.append(f"{p['regntyp']}regn")
        return ", ".join(delar)

    @staticmethod
    def _matt(losare: str, nyckel: str, adress: str) -> Matt:
        m = MATTKATALOG.get((losare, nyckel))
        if m is None:
            raise BelaggFel(
                f"Måttet i '{adress}' ({losare}, {nyckel}) har ingen känd tidsdefinition och "
                "statistik i rapportens måttkatalog, så det kan inte användas i en rapport "
                "(risk att t.ex. ett maxdjup läses som vattennivå)."
            )
        return m

    # ------------------------------------------------------------------ hämta

    def hamta(
        self,
        adress: str,
        korning_id: str,
        mottagare: Mapping[str, Mottagare],
        *,
        skyfall_troskel_m: float | None = None,
    ) -> Belagg:
        delar = adress.strip().split(".")
        if len(delar) < 3:
            raise BelaggFel(
                f"Adressen '{adress}' är ofullständig. Former: jamforelse.<namn>.<mått>, "
                "matvarde.<analys>.<scenario>.<namn>, omrade.<mottagare>.<lager_id>.<statistik>."
            )
        typ = delar[0]
        if typ == "jamforelse":
            return self._jamforelse(adress, korning_id, ".".join(delar[1:-1]), delar[-1])
        if typ == "matvarde":
            if len(delar) not in (4, 5):
                raise BelaggFel(
                    f"Adressen '{adress}' ska vara matvarde.<analys>.<scenario>[.<ruta>].<namn>."
                )
            ruta = delar[3] if len(delar) == 5 else None
            return self._matvarde(adress, korning_id, delar[1], delar[2], ruta, delar[-1])
        if typ == "omrade":
            if len(delar) < 5:
                raise BelaggFel(
                    f"Adressen '{adress}' ska vara omrade.<mottagare>.<lager_id>.<statistik>."
                )
            return self._omrade(
                adress,
                korning_id,
                delar[1],
                ".".join(delar[2:-1]),
                delar[-1],
                mottagare,
                skyfall_troskel_m=skyfall_troskel_m,
            )
        if typ in ("fasad", "fasadjamforelse"):
            from rapport.fasadbelagg import fasad_belagg

            return fasad_belagg(self, adress, korning_id, delar)
        if typ in ("ekojamforelse", "ekonatverk", "ekoskrivbord"):
            from rapport.ekologibelagg import ekologi_belagg

            return ekologi_belagg(self, adress, korning_id, delar)
        if typ in ("gyf", "utci"):
            from rapport.gyf_utci_belagg import gyf_utci_belagg

            return gyf_utci_belagg(self, adress, korning_id, delar)
        if typ == "luft_skiss":
            return self._luft_skiss_belagg(adress, korning_id, delar)
        raise BelaggFel(
            f"Okänd beläggstyp '{typ}' i '{adress}'. Tillåtna: jamforelse, matvarde, omrade, "
            "fasad, fasadjamforelse, ekojamforelse, ekonatverk, ekoskrivbord, gyf, utci, luft_skiss."
        )

    def _luft_skiss_belagg(
        self, adress: str, korning_id: str, delar: Sequence[str]
    ) -> Belagg:
        if len(delar) != 3:
            raise BelaggFel(f"Adressen '{adress}' ska vara luft_skiss.<scenario>.<mått>.")
        scen, matt = str(delar[1]).strip(), str(delar[2]).strip()
        mata_spec = {
            "no2_arsmedel_ug_m3": ("totalt", "no2_arsmedel_ug_m3", "µg/m³", 0.1, "NO₂ årsmedelhalt (skiss)"),
            "pm10_arsmedel_ug_m3": ("totalt", "pm10_arsmedel_ug_m3", "µg/m³", 0.1, "PM10 årsmedelhalt (skiss)"),
            "pm10_dygn_90_4_ug_m3": ("totalt", "pm10_dygn_90_4_ug_m3", "µg/m³", 0.1, "PM10 90,4-percentil dygn (skiss)"),
            "antal_segment": ("root", "antal_segment", "st", 1.0, "antal väglänkar i luft_skiss"),
        }
        if matt not in mata_spec:
            raise BelaggFel(f"Okänt luft_skiss-mått '{matt}' i '{adress}'.")
        app = getattr(self.tjanst, "app", None)
        pm: Path | None = None
        if app is not None and hasattr(app, "projekt_for_korning") and hasattr(app, "projektmapp"):
            pid = app.projekt_for_korning(korning_id)
            if pid:
                pm = Path(app.projektmapp) / pid
        if pm is None:
            raise BelaggFel(f"Kunde inte hitta projektmapp för luft_skiss i '{korning_id}'.")
        from webb.analys_lagring import las_sparad_luft_skiss

        dok = las_sparad_luft_skiss(pm, nyckel=None if scen == "standard" else scen)
        if dok is None:
            raise BelaggFel(f"Inget sparat luft_skiss-resultat hittades för '{scen}'.")
        grupp, nyckel, enhet, uppl, storhet = mata_spec[matt]
        ra = dok.get(nyckel) if grupp == "root" else (dok.get(grupp) or {}).get(nyckel)
        if ra is None or isinstance(ra, bool) or not isinstance(ra, int | float) or not math.isfinite(float(ra)):
            raise BelaggFel(f"Måttet '{matt}' saknas eller är ogiltigt i luft_skiss-resultatet.")
        rel_fil = "analys_resultat/luft_skiss/senaste.json"
        fil_p = pm / rel_fil
        fil_sha = sha256_fil(fil_p) if fil_p.is_file() else None
        manifest_sha = self._manifest(korning_id, "run.json")[1]
        return Belagg(
            adress=adress,
            korning_id=korning_id,
            fil=rel_fil,
            fil_sha256=fil_sha,
            manifest="run.json",
            manifest_sha256=manifest_sha,
            analys="luft_skiss",
            losare="luft.skiss",
            scenarier=(str(dok.get("scenario") or scen),),
            mottagare="studerade väglänkar (skiss)",
            namnare="gaturumspunkter längs studerat vägnät",
            matt=matt,
            storhet=storhet,
            enhet=enhet,
            tidsdefinition="årsmedel/percentil i gaturumsskiss (metodstatus skiss)",
            statistik="högsta/angivet värde i luft_skiss",
            varde=float(ra),
            upplosning=uppl,
            jamforbarhet=fil_sha or manifest_sha,
        )

    def _jamforelse(self, adress: str, korning_id: str, namn: str, matt: str) -> Belagg:
        yta_over = _YTA_OVER_RE.match(matt)
        if matt not in JAMFORELSEMATT and yta_over is None:
            raise BelaggFel(
                f"Okänt jämförelsemått '{matt}' i '{adress}'. Tillåtna: "
                + ", ".join(JAMFORELSEMATT)
                + ", yta_minskning_over_<X>h_m2 och yta_okning_over_<X>h_m2 (soltimmar)."
            )
        try:
            svar = self.tjanst.jamfor(korning_id)
        except FlodenFel as exc:
            raise BelaggFel(str(exc)) from exc
        post = next((j for j in svar["jamforelser"] if j["namn"] == namn), None)
        if post is None:
            namnen = ", ".join(j["namn"] for j in svar["jamforelser"])
            raise BelaggFel(
                f"Jämförelsen '{namn}' finns inte i körningen '{korning_id}'. Jämförelser: {namnen}."
            )
        if not post["yta_mark_enbart"] or not post["tak_maskat"]:
            raise BelaggFel(
                f"Jämförelsen '{namn}' saknar takmask (markraster), så talen räknar byggnadernas "
                "tak som mark. Sådana tal används inte i rapporter."
            )
        losare = self._losare(korning_id, post["analys"])
        grund = self._matt(losare, post["utdata"], adress)
        res = self._resultat(korning_id)
        avgransad = self.har_avgransning(korning_id)
        lager = next(la for la in res["lager"] if la["id"] == f"skillnad.{namn}")
        px = float(lager["pixelstorlek_m"])
        upplosning = px * px if matt.startswith("yta") else float(grund.upplosning or 0.001)
        if yta_over is not None:
            if lager["enhet"] != "h":
                raise BelaggFel(
                    f"Måttet '{matt}' gäller timmar (soltimmar); lagret '{lager['id']}' har "
                    f"enheten '{lager['enhet']}'."
                )
            x = float(yta_over.group(2).replace("_", "."))
            riktn = yta_over.group(1)
            try:
                yta = self.tjanst.fragor.markyta_over(korning_id, lager, x, riktn)
            except Exception as exc:  # FlodenWebbFel
                raise BelaggFel(str(exc)) from exc
            if yta is None:
                raise BelaggFel(f"Lagret '{lager['id']}' har inga markceller med värde.")
            varde = yta
            enhet = "m²"
            ord_ = "minskat" if riktn == "minskning" else "ökat"
            statistik = f"yta på mark där värdet {ord_} mer än {_sv(x)} {lager['enhet']}"
        else:
            varde = float(post[matt]["varde"])
            if losare.startswith("vatten."):
                fragor = getattr(self.tjanst, "fragor", None)
                if fragor is not None and hasattr(fragor, "lager_raster"):
                    try:
                        data = fragor.lager_raster(korning_id, lager["id"])
                    except Exception:  # noqa: BLE001
                        data = None
                    if data is not None:
                        raster = np.asarray(data["raster"], dtype=np.float64)
                        eff_vatten = self._hamta_vatten_mask(
                            korning_id,
                            lager,
                            (raster.shape[0], raster.shape[1]),
                            kontext="jamforelse",
                        )
                        if eff_vatten is not None and bool(np.any(eff_vatten)):
                            giltig = np.isfinite(raster) & ~eff_vatten
                            tak_raw = data.get("tak")
                            if tak_raw is not None:
                                tak_arr = np.asarray(tak_raw, dtype=bool)
                                if tak_arr.shape == raster.shape:
                                    giltig &= ~tak_arr
                            if avgransad:
                                pm = self.projektomrade_mask(
                                    korning_id, lager, raster.shape[0], raster.shape[1]
                                )
                                if pm is not None and pm.shape == raster.shape:
                                    giltig &= pm
                            if not bool(giltig.any()):
                                raise BelaggFel(
                                    f"Jämförelsen '{namn}' har inga markceller med värde."
                                )
                            vals = raster[giltig]
                            troskel_v = float(post["troskel"])
                            if matt == "yta_okning_m2":
                                varde = float(np.count_nonzero(vals > troskel_v)) * px * px
                            elif matt == "yta_minskning_m2":
                                varde = float(np.count_nonzero(vals < -troskel_v)) * px * px
                            elif matt == "max_okning":
                                varde = float(max(0.0, float(vals.max())))
                            elif matt == "max_minskning":
                                varde = float(max(0.0, float(-vals.min())))
            enhet = post[matt]["enhet"]
            tros = _sv(float(post["troskel"]))
            statistik = JAMFORELSEMATT[matt].replace(
                "tröskeln", f"tröskeln {tros} {lager['enhet']}"
            )
        manifest, msha = self._manifest(korning_id, "run.json")
        rasterfil = str(post["rasterfil"])
        fil = self.utmapp(korning_id) / rasterfil
        return Belagg(
            adress=adress,
            korning_id=korning_id,
            fil=rasterfil,
            fil_sha256=sha256_fil(fil) if fil.is_file() else None,
            manifest="run.json",
            manifest_sha256=msha,
            analys=str(post["analys"]),
            losare=losare,
            scenarier=(str(post["fore"]), str(post["efter"])),
            mottagare=hela_omradet_text("hela beräkningsområdet", avgransad),
            namnare=hela_omradet_text(HELA_OMRADET_MARK, avgransad),
            matt=f"{post['utdata']}:{matt}",
            storhet=f"skillnad i {grund.storhet}",
            enhet=enhet,
            tidsdefinition=grund.tidsdefinition,
            statistik=statistik,
            varde=varde,
            upplosning=upplosning,
            jamforbarhet=self._jamforbarhet(
                korning_id, str(post["analys"]), (str(post["fore"]), str(post["efter"]))
            ),
            regn=self.regn_text(korning_id, str(post["analys"]), str(post["efter"])),
        )

    def _matvarde(
        self,
        adress: str,
        korning_id: str,
        analys: str,
        scenario: str,
        ruta: str | None,
        namn: str,
    ) -> Belagg:
        losare = self._losare(korning_id, analys)
        grund = self._matt(losare, f"matvarde:{namn}", adress)
        try:
            svar = self.tjanst.resultat_sammanfattning(
                korning_id, analys=analys, scenario=scenario, ruta=ruta, max_rader=500
            )
        except FlodenFel as exc:
            raise BelaggFel(str(exc)) from exc
        rader = [r for t in svar["matvarden"] for r in t["rader"]]
        if not rader:
            raise BelaggFel(
                f"Scenariot '{scenario}' finns inte för analysen '{analys}' i '{korning_id}'."
            )
        if len(rader) > 1 and ruta is None:
            raise BelaggFel(
                f"Analysen '{analys}' har flera rutor i scenariot '{scenario}'; ange rutan: "
                f"matvarde.{analys}.{scenario}.<ruta>.{namn}."
            )
        rad = rader[0]
        rel = str(rad["belagg"]["fil"])
        manifest_dok, msha = self._manifest(korning_id, rel)
        raw_varde: Any = rad["varden"].get(namn)
        fil_rel = rel
        fil_sha: str | None = msha
        upplosning_override: float | None = None
        namnare_override: str | None = None
        overrida_vatten_max_djup = False
        if namn == "max_djup_m" and losare.startswith("vatten."):
            pack = self._max_djup_data(korning_id, analys, scenario)
            if pack is not None:
                raster_md, _tak_md, _pm_md, _geo_md, la_md, _fr_md, _fs_md = pack
                eff_vatten = self._hamta_vatten_mask(
                    korning_id,
                    la_md,
                    (raster_md.shape[0], raster_md.shape[1]),
                    kontext="matvarde",
                )
                if eff_vatten is not None and bool(np.any(eff_vatten)):
                    overrida_vatten_max_djup = True
        if (
            (raw_varde is None or isinstance(raw_varde, bool) or not isinstance(raw_varde, int | float))
            and namn in SKYFALL_TROSKEL_M
        ) or overrida_vatten_max_djup:
            trosklar = self.skyfall_trosklar(korning_id, analys, scenario)
            if trosklar is None:
                raise BelaggFel(
                    f"Mätvärdet '{namn}' kräver max_djup-raster för {analys}/{scenario} i '{korning_id}'."
                )
            raw_varde = getattr(trosklar, namn)
            fil_rel = trosklar.fil
            fil_sha = trosklar.fil_sha256
            upplosning_override = trosklar.cellstorlek_m ** 2
            namnare_override = hela_omradet_text(HELA_OMRADET_MARK, self.har_avgransning(korning_id))
        if (
            (raw_varde is None or isinstance(raw_varde, bool) or not isinstance(raw_varde, int | float))
            and namn in REGN_PARAMETRAR
        ):
            par = manifest_dok.get("parametrar", {})
            if isinstance(par, Mapping):
                raw_varde = par.get(namn)
        if (
            raw_varde is None
            or isinstance(raw_varde, bool)
            or not isinstance(raw_varde, int | float)
        ):
            raise BelaggFel(f"Mätvärdet '{namn}' finns inte som tal i {analys}/{scenario}.")
        return Belagg(
            adress=adress,
            korning_id=korning_id,
            fil=fil_rel,
            fil_sha256=fil_sha,
            manifest=rel,
            manifest_sha256=msha,
            analys=analys,
            losare=losare,
            scenarier=(scenario,),
            mottagare=f"scenario {scenario}" + (f", ruta {ruta}" if ruta else ""),
            namnare=(
                namnare_override
                if namnare_override is not None
                else (LUFT_NAMNARE if losare == "luft.mkn" else HELA_OMRADET)
            ),
            matt=f"matvarden:{namn}",
            storhet=grund.storhet,
            enhet=grund.enhet if grund.enhet is not None else enhet_for(namn),
            tidsdefinition=grund.tidsdefinition,
            statistik=grund.statistik,
            varde=float(raw_varde),
            upplosning=(
                upplosning_override
                if upplosning_override is not None
                else float(grund.upplosning or 0.0)
            ),
            jamforbarhet=self._jamforbarhet(korning_id, analys, (scenario,)),
            regn=self.regn_text(korning_id, analys, scenario),
        )

    def _max_djup_data(
        self,
        korning_id: str,
        analys: str,
        scenario: str,
        *,
        polygon: Sequence[Sequence[float]] | None = None,
    ) -> tuple[
        NDArray[np.float64],
        NDArray[np.bool_] | None,
        NDArray[np.bool_] | None,
        GeoTransformInfo,
        dict[str, Any],
        str,
        str | None,
    ] | None:
        """Hämtar takmaskat max_djup-raster + projektmask + GeoTransformInfo + källfil/sha256."""
        try:
            res = self._resultat(korning_id)
        except BelaggFel:
            return None
        lager_id = f"{analys}.{scenario}.max_djup"
        la = next((x for x in res.get("lager", []) if x.get("id") == lager_id), None)
        if la is None:
            return None
        fragor = getattr(self.tjanst, "fragor", None)
        if fragor is None or not hasattr(fragor, "lager_raster"):
            return None
        try:
            data = fragor.lager_raster(korning_id, lager_id)
        except Exception:  # noqa: BLE001
            return None
        raster = np.asarray(data["raster"], dtype=np.float64)
        tak_raw = data.get("tak")
        tak = None if tak_raw is None else np.asarray(tak_raw, dtype=bool)
        h, b = raster.shape
        px = float(la["pixelstorlek_m"])
        u = la["utbredning"]
        geo = GeoTransformInfo(
            bredd=int(b),
            hojd=int(h),
            x_min=float(u["x_min"]),
            y_max=float(u["y_max"]),
            pixelstorlek_x=px,
            pixelstorlek_y=px,
            epsg=3011,
            dtype="float32",
        )
        projekt_mask = self.projektomrade_mask(korning_id, la, h, b, polygon=polygon)
        utmapp = self.utmapp(korning_id)
        enkel_tif = utmapp / analys / scenario / "max_djup.tif"
        if enkel_tif.is_file():
            fil_rel = f"{analys}/{scenario}/max_djup.tif"
            fil_sha: str | None = sha256_fil(enkel_tif)
        else:
            tifs = sorted((utmapp / analys / scenario).glob("*/max_djup.tif"))
            if tifs:
                fil_rel = f"{analys}/{scenario}/*/max_djup.tif"
                fil_sha = hash_av([(p.relative_to(utmapp).as_posix(), sha256_fil(p)) for p in tifs])
            else:
                fil_rel = lager_id
                fil_sha = None
        return raster, tak, projekt_mask, geo, dict(la), fil_rel, fil_sha

    def har_max_djup_raster(self, korning_id: str, analys: str, scenario: str) -> bool:
        """Sant om körningen har ett läsbart max_djup-raster för analys/scenario."""
        return self._max_djup_data(korning_id, analys, scenario) is not None

    def _hamta_vatten_mask(
        self,
        korning_id: str,
        la: Mapping[str, Any],
        form: tuple[int, int],
        *,
        vatten_mask: NDArray[np.bool_] | NDArray[np.integer[Any]] | None = None,
        kontext: str,
    ) -> NDArray[np.bool_] | None:
        eff_vatten: NDArray[np.bool_] | None = (
            np.asarray(vatten_mask, dtype=bool) if vatten_mask is not None else None
        )
        vm_fn = getattr(self.tjanst, "_vatten_mask_for_lager", None)
        if callable(vm_fn):
            try:
                vm = vm_fn(korning_id, la, form)
                if vm is not None:
                    vm_arr = np.asarray(vm, dtype=bool)
                    eff_vatten = vm_arr if eff_vatten is None else (eff_vatten | vm_arr)
            except Exception as exc:  # noqa: BLE001
                _LOGG.warning(
                    "Kunde inte hämta vatten-/recipientmask för %s (%s): %s",
                    kontext,
                    korning_id,
                    exc,
                )
        return eff_vatten

    def skyfall_troskel_matning(
        self,
        korning_id: str,
        analys: str,
        scenario: str,
        troskel_m: float,
        *,
        vatten_mask: NDArray[np.bool_] | NDArray[np.integer[Any]] | None = None,
        polygon: Sequence[Sequence[float]] | None = None,
        anvand_projektmask: bool = True,
        avstand_m: float = 1.0,
    ) -> TroskelMatning | None:
        """Deterministisk översvämmad markyta (m²) och antal berörda byggnader (inom 1 m) vid ``troskel_m``."""
        pack = self._max_djup_data(korning_id, analys, scenario, polygon=polygon)
        if pack is None:
            return None
        raster, tak, projekt_mask, geo, la, fil_rel, fil_sha = pack
        eff_vatten = self._hamta_vatten_mask(
            korning_id,
            la,
            (raster.shape[0], raster.shape[1]),
            vatten_mask=vatten_mask,
            kontext="skyfall_troskel_matning",
        )
        mask: NDArray[np.bool_] | None
        proj_poly: Sequence[Sequence[float]] | None
        if polygon is not None:
            mask = projekt_mask
            proj_poly = polygon
        elif anvand_projektmask:
            mask = projekt_mask
            proj_poly = self.projektomrade_polygon(korning_id)
        else:
            mask = None
            proj_poly = None
        yta_m2, antal_celler = berakna_troskelyta(
            raster,
            geo.pixelstorlek_x,
            float(troskel_m),
            tak_mask=tak,
            vatten_mask=eff_vatten,
            projekt_mask=mask,
        )
        mark_omr = np.ones(raster.shape, dtype=bool)
        if mask is not None and mask.shape == raster.shape:
            mark_omr &= mask
        if tak is not None and tak.shape == raster.shape:
            mark_omr &= ~tak
        if eff_vatten is not None and eff_vatten.shape == raster.shape:
            mark_omr &= ~eff_vatten
        n_mark_tot = int(np.count_nonzero(mark_omr))
        n_giltiga = int(np.count_nonzero(mark_omr & np.isfinite(raster)))
        n_saknar_hojd = max(0, n_mark_tot - n_giltiga)
        byggnader: Sequence[Mapping[str, Any]] | None = None
        try:
            res = self._resultat(korning_id)
            if res.get("byggnader"):
                byggnader = res["byggnader"]["scenarier"].get(scenario)
        except Exception:  # noqa: BLE001
            byggnader = None
        antal_bygg, bygg_ids = berakna_berorda_byggnader(
            raster,
            geo,
            float(troskel_m),
            byggnader,
            tak_mask=tak,
            vatten_mask=eff_vatten,
            projekt_mask=mask,
            projekt_polygon=proj_poly,
            avstand_m=avstand_m,
        )
        return TroskelMatning(
            troskel_m=float(troskel_m),
            yta_m2=yta_m2,
            antal_celler=antal_celler,
            antal_byggnader=antal_bygg,
            byggnad_ids=bygg_ids,
            cellstorlek_m=geo.pixelstorlek_x,
            fil=fil_rel,
            fil_sha256=fil_sha,
            antal_giltiga_markceller=n_giltiga,
            antal_saknar_hojd_celler=n_saknar_hojd,
        )

    def skyfall_trosklar(
        self,
        korning_id: str,
        analys: str,
        scenario: str,
        *,
        vatten_mask: NDArray[np.bool_] | NDArray[np.integer[Any]] | None = None,
        polygon: Sequence[Sequence[float]] | None = None,
    ) -> SkyfallsTroskelytor | None:
        """Deterministiska tröskelytor (≥ 10, 20, 30 cm) ur tak- och vattenmaskat max_djup.tif."""
        pack = self._max_djup_data(korning_id, analys, scenario, polygon=polygon)
        if pack is None:
            return None
        raster, tak, projekt_mask, geo, la, fil_rel, fil_sha = pack
        eff_vatten = self._hamta_vatten_mask(
            korning_id,
            la,
            (raster.shape[0], raster.shape[1]),
            vatten_mask=vatten_mask,
            kontext="skyfall_trosklar",
        )
        m = berakna_skyfallstrosklar(
            raster,
            geo.pixelstorlek_x,
            tak_mask=tak,
            vatten_mask=eff_vatten,
            projekt_mask=projekt_mask,
        )
        return SkyfallsTroskelytor(
            scenario=scenario,
            max_djup_m=m["max_djup_m"],
            yta_over_0_1m_m2=m["yta_over_0_1m_m2"],
            yta_over_0_2m_m2=m["yta_over_0_2m_m2"],
            yta_over_0_3m_m2=m["yta_over_0_3m_m2"],
            cellstorlek_m=geo.pixelstorlek_x,
            fil=fil_rel,
            fil_sha256=fil_sha,
        )

    def skyfall_lagpunkter(
        self,
        korning_id: str,
        analys: str,
        scenario: str,
        *,
        mark_z: NDArray[np.floating[Any]] | None = None,
        vatten_mask: NDArray[np.bool_] | NDArray[np.integer[Any]] | None = None,
        polygon: Sequence[Sequence[float]] | None = None,
        max_antal: int = 3,
        min_djup_m: float = 0.15,
        min_avstand_m: float = 30.0,
    ) -> list[Lagpunkt]:
        """Deterministiskt detekterade lågpunkter (P1–P3) ur tak- och vattenmaskat max_djup.tif."""
        pack = self._max_djup_data(korning_id, analys, scenario, polygon=polygon)
        if pack is None:
            return []
        raster, tak, projekt_mask, geo, la, _fil_rel, _fil_sha = pack
        eff_vatten = self._hamta_vatten_mask(
            korning_id,
            la,
            (raster.shape[0], raster.shape[1]),
            vatten_mask=vatten_mask,
            kontext="skyfall_lagpunkter",
        )
        return detektera_lagpunkter(
            raster,
            geo,
            tak_mask=tak,
            vatten_mask=eff_vatten,
            projekt_mask=projekt_mask,
            mark_z=mark_z,
            max_antal=max_antal,
            min_djup_m=min_djup_m,
            min_avstand_m=min_avstand_m,
        )

    @staticmethod
    def _omrade_statistik_med_vatten_mask(
        *,
        la: Mapping[str, Any],
        data: Mapping[str, Any],
        raster: NDArray[np.float64],
        eff_vatten: NDArray[np.bool_],
        polygon: Sequence[Sequence[float]],
    ) -> dict[str, Any]:
        """Som `omradesstatistik` men utesluter även permanent vatten och öppna recipienter."""
        from shapely import contains_xy
        from shapely.geometry import Polygon

        ring = list(polygon)
        if len(ring) < 3:
            raise BelaggFel("Polygonen behöver minst tre hörn.")
        try:
            poly = Polygon([(float(p[0]), float(p[1])) for p in ring])
        except (TypeError, ValueError, IndexError) as exc:
            raise BelaggFel("Polygonens hörn ska vara [e, n]-par.") from exc
        if not poly.is_valid or poly.area <= 0.0:
            raise BelaggFel(
                "Polygonen är ogiltig (korsar sig själv eller har ingen yta)."
            )

        u = la["utbredning"]
        px = float(la["pixelstorlek_m"])
        rader, kolumner = raster.shape
        xs = float(u["x_min"]) + (np.arange(kolumner, dtype=np.float64) + 0.5) * px
        ys = float(u["y_max"]) - (np.arange(rader, dtype=np.float64) + 0.5) * px
        gx, gy = np.meshgrid(xs, ys)
        inne = np.asarray(contains_xy(poly, gx, gy), dtype=bool)
        tak_raw = data.get("tak")
        tak = None if tak_raw is None else np.asarray(tak_raw, dtype=bool)
        tak_ute = (
            inne & tak
            if (tak is not None and tak.shape == raster.shape)
            else np.zeros_like(inne)
        )
        vatten_ute = (
            inne & eff_vatten
            if eff_vatten.shape == raster.shape
            else np.zeros_like(inne)
        )
        giltig = inne & ~tak_ute & ~vatten_ute & np.isfinite(raster)
        v = raster[giltig].astype(np.float64)

        fil_bas = (
            f"jamforelser/{str(la['id']).removeprefix('skillnad.')}/"
            if la["typ"] == "skillnad"
            else f"{la['analys']}/{la['scenario']}/"
        )
        fil_ref = fil_bas + "*.tif"
        enhet = la.get("enhet") or None

        def _post(val: float, e: str | None) -> dict[str, Any]:
            return {"varde": val, "enhet": e, "belagg": {"fil": fil_ref}}

        ut: dict[str, Any] = {
            "lager_id": la["id"],
            "typ": la["typ"],
            "scenario": la["scenario"],
            "antal_celler_i_omradet": int(inne.sum()),
            "antal_celler_tak_uteslutna": int(tak_ute.sum()),
            "antal_celler_vatten_uteslutna": int((vatten_ute & ~tak_ute).sum()),
            "antal_celler_med_varde": int(v.size),
            "cellstorlek_m": px,
        }
        if v.size:
            ut.update(
                min=_post(float(v.min()), enhet),
                medel=_post(float(v.mean()), enhet),
                median=_post(float(np.median(v)), enhet),
                max=_post(float(v.max()), enhet),
            )
            if la["typ"] == "skillnad":
                tecken = la.get("teckenforklaring")
                t_raw = (
                    tecken.get("troskel", la.get("troskel", 0.0))
                    if isinstance(tecken, Mapping)
                    else la.get("troskel", 0.0)
                )
                t = float(t_raw)
                ut["troskel"] = t
                ut["yta_okning_m2"] = _post(float((v > t).sum()) * px * px, "m²")
                ut["yta_minskning_m2"] = _post(float((v < -t).sum()) * px * px, "m²")
        else:
            ut.update(min=None, medel=None, median=None, max=None)
            if la["typ"] == "skillnad":
                ut["yta_okning_m2"] = None
                ut["yta_minskning_m2"] = None
        return ut

    def _omrade(
        self,
        adress: str,
        korning_id: str,
        mottagarnamn: str,
        lager_id: str,
        stat: str,
        mottagare: Mapping[str, Mottagare],
        *,
        skyfall_troskel_m: float | None = None,
    ) -> Belagg:
        m_tr_yta = _OMRADE_TROSKEL_YTA_RE.match(stat)
        m_tr_bygg = _OMRADE_TROSKEL_BYGG_RE.match(stat)
        if (
            stat not in OMRADESSTATISTIK
            and stat not in OMRADE_EXTRA_STATISTIK
            and m_tr_yta is None
            and m_tr_bygg is None
        ):
            raise BelaggFel(
                f"Okänd statistik '{stat}' i '{adress}'. Tillåtna: "
                f"{', '.join((*OMRADESSTATISTIK, *OMRADE_EXTRA_STATISTIK))}, "
                "yta_over_<X>m_m2 och antal_byggnader_over_<X>m."
            )
        m = mottagare.get(mottagarnamn)
        hela = m is None and mottagarnamn == HELA_OMRADET_NAMN
        ar_projektomrade = mottagarnamn == PROJEKTOMRADE_NAMN
        if hela:
            res0 = self._resultat(korning_id)
            la0 = next((x for x in res0["lager"] if x["id"] == lager_id), None)
            if la0 is None:
                raise BelaggFel(f"Lagret '{lager_id}' finns inte i '{korning_id}'.")
            u = la0["utbredning"]
            x0, x1, y0, y1 = (float(u[k]) for k in ("x_min", "x_max", "y_min", "y_max"))
            m = _HelaOmradet(((x0, y0), (x1, y0), (x1, y1), (x0, y1)))
        elif m is None and ar_projektomrade:
            poly = self.projektomrade_polygon(korning_id)
            if poly is None:
                raise BelaggFel(
                    "Projektet saknar avgränsningspolygon (avgransning_polygon_3011 / avgransning_3011) "
                    "för 'omrade.projektomrade'. Använd 'hela_omradet' eller ange en mottagare."
                )
            m = _Projektomrade(poly)
        if m is None:
            raise BelaggFel(
                f"Mottagaren '{mottagarnamn}' finns inte i rapporten. Lägg till den (namn och "
                "polygon) när rapporten skapas."
            )
        res = self._resultat(korning_id)
        avgransad = hela and self.har_avgransning(korning_id)
        la = next((x for x in res["lager"] if x["id"] == lager_id), None)
        if la is None:
            raise BelaggFel(
                f"Lagret '{lager_id}' finns inte i '{korning_id}'. Lager: "
                + ", ".join(x["id"] for x in res["lager"])
                + "."
            )
        losare = self._losare(korning_id, la["analys"])
        grund = self._matt(losare, la["roll"], adress)
        scen = (la["fore"], la["efter"]) if la["typ"] == "skillnad" else (la["scenario"],)
        _m, msha = self._manifest(korning_id, "run.json")

        if ar_projektomrade:
            mottagare_txt = "projektområdet"
            namnare_txt = PROJEKTOMRADE_MARK
        elif hela:
            mottagare_txt = hela_omradet_text("hela beräkningsområdet", avgransad)
            namnare_txt = hela_omradet_text(HELA_OMRADET_MARK, avgransad)
        else:
            mottagare_txt = f"mottagare {mottagarnamn}"
            namnare_txt = f"markceller i mottagaren {mottagarnamn} ({m.beskrivning}); tak undantagna"

        # Deterministiska tröskelmått för skyfall (översvämmad yta & berörda byggnader inom 1 m)
        if stat in ("yta_over_troskel_m2", "antal_byggnader_over_troskel") or m_tr_yta or m_tr_bygg:
            if la["typ"] == "skillnad" or la["roll"] != "max_djup":
                raise BelaggFel(
                    f"Måttet '{stat}' kräver ett max_djup-lager (inte '{lager_id}')."
                )
            if m_tr_yta is not None:
                troskel_v = float(m_tr_yta.group(1).replace("_", "."))
                ar_bygg = False
            elif m_tr_bygg is not None:
                troskel_v = float(m_tr_bygg.group(1).replace("_", "."))
                ar_bygg = True
            else:
                troskel_v = (
                    float(skyfall_troskel_m)
                    if skyfall_troskel_m is not None
                    else STANDARD_SKYFALL_TROSKEL_M
                )
                ar_bygg = stat == "antal_byggnader_over_troskel"
            if not (0.02 <= troskel_v <= 5.0 and math.isfinite(troskel_v)):
                raise BelaggFel(f"Ogiltig skyfallströskel {troskel_v} m i '{adress}' (kräver 0,02–5,0 m).")
            mat = self.skyfall_troskel_matning(
                korning_id,
                str(la["analys"]),
                str(la["scenario"]),
                troskel_v,
                polygon=None if hela else m.polygon,
                anvand_projektmask=not hela,
            )
            if mat is None:
                raise BelaggFel(f"Körningen '{korning_id}' saknar läsbart max_djup-raster för '{lager_id}'.")
            if mat.antal_giltiga_markceller == 0:
                raise BelaggFel(
                    f"Mottagaren '{mottagarnamn}' har inga markceller med värde i lagret "
                    "(saknar höjddata/NaN)."
                )
            tackning_suffix = ""
            if mat.antal_saknar_hojd_celler > 0 and mat.antal_giltiga_markceller is not None:
                n_tot = mat.antal_giltiga_markceller + mat.antal_saknar_hojd_celler
                tackning_pct = 100.0 * mat.antal_giltiga_markceller / max(1, n_tot)
                tackning_suffix = (
                    f" (täckningsgrad {tackning_pct:.1f} %; "
                    f"{mat.antal_saknar_hojd_celler} markceller saknar höjddata och uteslöts)"
                )
            tr_txt = _sv(troskel_v)
            if ar_bygg:
                return Belagg(
                    adress=adress,
                    korning_id=korning_id,
                    fil=mat.fil,
                    fil_sha256=mat.fil_sha256,
                    manifest="run.json",
                    manifest_sha256=msha,
                    analys=str(la["analys"]),
                    losare=losare,
                    scenarier=tuple(str(s) for s in scen),
                    mottagare=mottagare_txt,
                    namnare=namnare_txt,
                    matt=f"{la['roll']}:{stat}",
                    storhet=f"antal berörda byggnader inom 1 m från vattendjup ≥ {tr_txt} m",
                    enhet="st",
                    tidsdefinition=grund.tidsdefinition,
                    statistik=f"antal byggnader med vattendjup ≥ {tr_txt} m inom 1 m{tackning_suffix}",
                    varde=float(mat.antal_byggnader),
                    upplosning=1.0,
                    jamforbarhet=self._jamforbarhet(korning_id, str(la["analys"]), scen),
                    regn=self.regn_text(korning_id, str(la["analys"]), scen[-1]),
                )
            return Belagg(
                adress=adress,
                korning_id=korning_id,
                fil=mat.fil,
                fil_sha256=mat.fil_sha256,
                manifest="run.json",
                manifest_sha256=msha,
                analys=str(la["analys"]),
                losare=losare,
                scenarier=tuple(str(s) for s in scen),
                mottagare=mottagare_txt,
                namnare=namnare_txt,
                matt=f"{la['roll']}:{stat}",
                storhet=f"översvämmad markyta med vattendjup ≥ {tr_txt} m",
                enhet="m²",
                tidsdefinition=grund.tidsdefinition,
                statistik=f"summa över {mat.antal_celler} markceller med vattendjup ≥ {tr_txt} m{tackning_suffix}",
                varde=float(mat.yta_m2),
                upplosning=mat.cellstorlek_m ** 2,
                jamforbarhet=self._jamforbarhet(korning_id, str(la["analys"]), scen),
                regn=self.regn_text(korning_id, str(la["analys"]), scen[-1]),
            )

        st: dict[str, Any] | None = None
        if losare.startswith("vatten."):
            fragor = getattr(self.tjanst, "fragor", None)
            if fragor is not None and hasattr(fragor, "lager_raster"):
                try:
                    data = fragor.lager_raster(korning_id, lager_id)
                except Exception:  # noqa: BLE001
                    data = None
                if data is not None:
                    raster = np.asarray(data["raster"], dtype=np.float64)
                    eff_vatten = self._hamta_vatten_mask(
                        korning_id,
                        la,
                        (raster.shape[0], raster.shape[1]),
                        kontext="omrade",
                    )
                    if eff_vatten is not None:
                        st = self._omrade_statistik_med_vatten_mask(
                            la=la,
                            data=data,
                            raster=raster,
                            eff_vatten=eff_vatten,
                            polygon=m.polygon,
                        )
        if st is None:
            try:
                svar = self.tjanst.resultat_varde(
                    korning_id,
                    analys=la["analys"],
                    roll=la["roll"],
                    omrade=[list(p) for p in m.polygon],
                )
            except FlodenFel as exc:
                raise BelaggFel(str(exc)) from exc
            st = next(s for s in svar["statistik"] if s["lager_id"] == lager_id)
        v: Any
        if stat == "yta_m2":
            n = int(st["antal_celler_med_varde"])
            v = (
                {"varde": n * float(st["cellstorlek_m"]) ** 2, "enhet": "m²", "belagg": {"fil": ""}}
                if n > 0
                else None
            )
        elif stat == "max_okning":
            if la["typ"] != "skillnad":
                raise BelaggFel(f"Måttet 'max_okning' gäller bara skillnadslager (inte '{lager_id}').")
            raw_max = st.get("max")
            v = (
                {**raw_max, "varde": max(0.0, float(raw_max["varde"]))}
                if raw_max is not None
                else None
            )
        else:
            v = st.get(stat)
        if v is None:
            raise BelaggFel(f"Mottagaren '{mottagarnamn}' har inga markceller med värde i lagret.")
        px = float(st["cellstorlek_m"])
        fil = str(v["belagg"]["fil"])
        stat_text = {
            "min": "minsta värde",
            "medel": "medelvärde",
            "median": "median",
            "max": "största värde",
            "max_okning": "största ökning i en cell på mark",
            "yta_okning_m2": "yta där värdet ökat mer än tröskeln",
            "yta_minskning_m2": "yta där värdet minskat mer än tröskeln",
            "yta_m2": "markyta med värde",
        }[stat]
        n_varde = int(st["antal_celler_med_varde"])
        n_mark_tot = max(
            0,
            int(st.get("antal_celler_i_omradet", n_varde))
            - int(st.get("antal_celler_tak_uteslutna", 0))
            - int(st.get("antal_celler_vatten_uteslutna", 0)),
        )
        n_saknar = max(0, n_mark_tot - n_varde)
        tackning_del = ""
        if n_saknar > 0 and n_mark_tot > 0 and not str(la.get("roll", "")).startswith("tid_till_"):
            tackning_pct = 100.0 * n_varde / n_mark_tot
            tackning_del = (
                f" (täckningsgrad {tackning_pct:.1f} %; "
                f"{n_saknar} markceller saknar höjddata och uteslöts)"
            )
        return Belagg(
            adress=adress,
            korning_id=korning_id,
            fil=fil or str(la["id"]),
            fil_sha256=None,
            manifest="run.json",
            manifest_sha256=msha,
            analys=str(la["analys"]),
            losare=losare,
            scenarier=tuple(str(s) for s in scen),
            mottagare=mottagare_txt,
            namnare=namnare_txt,
            matt=f"{la['roll']}:{stat}",
            storhet=("skillnad i " if la["typ"] == "skillnad" else "") + grund.storhet,
            enhet=v["enhet"],
            tidsdefinition=grund.tidsdefinition,
            statistik=f"{stat_text} över {n_varde} celler{tackning_del}",
            varde=float(v["varde"]),
            upplosning=px * px if stat.startswith("yta") else float(grund.upplosning or 0.001),
            jamforbarhet=self._jamforbarhet(korning_id, str(la["analys"]), scen),
            regn=self.regn_text(korning_id, str(la["analys"]), scen[-1]),
        )


__all__ = [
    "DAGSLJUS_MATT",
    "EKOLOGI_MATT",
    "LUFT_MATT",
    "HELA_OMRADET",
    "INOM_AVGRANSNINGEN",
    "hela_omradet_text",
    "HELA_OMRADET_NAMN",
    "HELA_OMRADET_MARK",
    "PROJEKTOMRADE_NAMN",
    "PROJEKTOMRADE_MARK",
    "SCHAKT_MARKHOJD_GRANS_M",
    "STANDARD_SKYFALL_TROSKEL_M",
    "JAMFORELSEMATT",
    "MATTKATALOG",
    "REGN_PARAMETRAR",
    "TVAD_MATVARDEN",
    "VATTEN_MATVARDEN",
    "OMRADESSTATISTIK",
    "SKYFALL_TROSKEL_M",
    "BelaggFel",
    "BelaggKalla",
    "FlodenBelaggKalla",
    "Lagpunkt",
    "Matt",
    "Mottagare",
    "SchaktArtefakt",
    "SkyfallsTroskelytor",
    "TroskelMatning",
    "berakna_berorda_byggnader",
    "berakna_skyfallstrosklar",
    "berakna_troskelyta",
    "detektera_lagpunkter",
    "detektera_schakt_artefakt",
]
